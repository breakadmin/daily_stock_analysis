"""Generate FuStock's public, read-only market data in a dedicated Git branch."""
import argparse
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
import json
import math
from pathlib import Path
import re
from statistics import mean, median
from time import sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from us_calendar import NY, SHANGHAI, collect_events, load_events, plain, select_events, snapshot_events, unique_events

BENCHMARK = "sh000001"
SSE = "https://www.sse.com.cn/disclosure/dealinstruc/closed/"
TENCENT = "https://web.ifzq.gtimg.cn/appstock/app/"
DAILY = TENCENT + "fqkline/get?param=sh000001,day,,,240,qfq"
MINUTE = TENCENT + "minute/query?code=sh000001"
OVERSEAS = "https://qt.gtimg.cn/q=us.INX,us.IXIC,hkHSI"
MARKETS = {
    "us.INX": ("标普500", NY, time(16)),
    "us.IXIC": ("纳斯达克综合", NY, time(16)),
    "hkHSI": ("恒生指数", SHANGHAI, time(16)),
}
MIN_EVENT_SAMPLES = 4
CLOSED_2026 = ((1, 1, 1, 3), (2, 15, 2, 23), (4, 4, 4, 6), (5, 1, 5, 5),
               (6, 19, 6, 21), (9, 25, 9, 27), (10, 1, 10, 7))


def fetch(url, encoding="utf-8-sig"):
    req = Request(url, headers={"User-Agent": "FuStock Market Review/1.0", "Accept": "*/*"})
    for attempt in range(2):
        try:
            with urlopen(req, timeout=9) as response:
                content = response.read(2_000_001)
            break
        except HTTPError as error:
            if attempt or (error.code != 429 and error.code < 500):
                raise
        except OSError:
            if attempt:
                raise
        sleep(.5)
    if len(content) > 2_000_000:
        raise OSError("Market response exceeds the size limit")
    return content.decode(encoding)


def holidays(year):
    ranges = CLOSED_2026 if year == 2026 else None
    if ranges is None:
        calendar = plain(fetch(SSE))
        marker = f"{year}年休市安排"
        if marker not in calendar:
            raise ValueError(f"{year}年上交所休市安排尚不可用")
        section = calendar.split(marker, 1)[1].split("相关公告", 1)[0]
        pattern = r"(\d+)月(\d+)日(?:（[^）]+）)?(?:至(\d+)月(\d+)日(?:（[^）]+）)?)?休市"
        ranges = [(int(m), int(d), int(em or m), int(ed or d)) for m,d,em,ed in re.findall(pattern, section)]
        if len(ranges) < 6:
            raise ValueError(f"{year}年上交所休市日期解析不完整")
    closed = set()
    for month, day, end_month, end_day in ranges:
        cursor = date(year, month, day)
        end = date(year, end_month, end_day)
        while cursor <= end:
            closed.add(cursor)
            cursor += timedelta(days=1)
    return closed


def is_trading_day(day, closed):
    return day.weekday() < 5 and day not in closed


def previous_trading_day(day, closed):
    previous = day - timedelta(days=1)
    while not is_trading_day(previous, closed):
        previous -= timedelta(days=1)
    return previous


def can_publish_forecast(day, now):
    local = now.astimezone(SHANGHAI)
    return local.date() == day and time(8, 0) <= local.time() < time(9, 30)


def read_bars(payload):
    data = json.loads(payload)["data"][BENCHMARK]
    result = {}
    for row in data.get("day", data.get("qfqday", [])):
        day = date.fromisoformat(row[0])
        opening, close, high, low = map(float, row[1:5])
        if all(math.isfinite(x) and x > 0 for x in (opening, close, high, low)) and low <= min(opening, close) <= max(opening, close) <= high:
            result[day] = [opening, close, high, low]
    return result


def read_minutes(payload, day):
    data = json.loads(payload)["data"][BENCHMARK]["data"]
    if data["date"] != day.strftime("%Y%m%d"):
        return []
    points = {}
    for row in data["data"]:
        hhmm, raw, *_ = row.split()
        timestamp = datetime.strptime(hhmm, "%H%M").strftime("%H:%M")
        price = float(raw)
        if ("09:30" <= timestamp <= "11:30" or "13:00" <= timestamp <= "15:00") and math.isfinite(price) and price > 0:
            points[timestamp] = price
    return [[stamp, points[stamp]] for stamp in sorted(points)]


def pct(value, baseline):
    return round(100 * (value / baseline - 1), 4)


def read_overseas(payload, now):
    signals = []
    for code, raw in re.findall(r'v_([.a-zA-Z]+)="([^"]*)"', payload):
        if code not in MARKETS:
            continue
        name, zone, earliest = MARKETS[code]
        values = raw.split("~")
        try:
            quote_time = datetime.fromisoformat(values[30].replace("/", "-")).replace(tzinfo=zone)
            close, prior = float(values[3]), float(values[4])
        except (IndexError, ValueError):
            continue
        if not timedelta(0) < now - quote_time < timedelta(days=4) or quote_time.time() < earliest:
            continue
        if quote_time.weekday() >= 5 or not all(math.isfinite(value) and value > 0 for value in (close, prior)):
            continue
        signals.append({"name": name, "changePct": pct(close, prior), "market": "US" if zone == NY else "HK",
                        "asOf": quote_time.astimezone(SHANGHAI).isoformat(), "source": OVERSEAS})
    return signals


def study_events(events, archived, bars, previous, now, target=None):
    sessions = sorted(day for day in bars if day <= previous)
    opens = [datetime.combine(day, time(9, 30), SHANGHAI) for day in sessions]
    closes = [datetime.combine(day, time(15), SHANGHAI) for day in sessions]
    current_open = datetime.combine(target or now.date(), time(9, 30), SHANGHAI)
    studies = []
    seen = set()
    for event in events:
        title = event["title"]
        if title == "美联储新闻发布会":  # 同次会议的利率决议已经计入。
            continue
        window = "after" if datetime.fromisoformat(event["beijing"]) < current_open else "before"
        if (title, window) in seen:
            continue
        seen.add((title, window))
        observations = {}
        for past in archived:
            release = datetime.fromisoformat(past["beijing"])
            if past["title"] != title or release >= now:
                continue
            index = bisect_left(closes, release) - 1 if window == "before" else bisect_right(opens, release)
            if 0 < index < len(sessions):
                day = sessions[index]
                observations[day] = pct(bars[day][1], bars[sessions[index - 1]][1])
        sample = sorted(observations.items(), reverse=True)[:12]
        changes = [change for _, change in sample]
        studies.append({"title": title, "window": window, "samples": len(sample),
                        "up": sum(change > 0 for change in changes),
                        "medianPct": round(median(changes), 4) if changes else None,
                        "used": len(sample) >= MIN_EVENT_SAMPLES,
                        "observations": [{"date": day.isoformat(), "changePct": change} for day, change in sample]})
    return studies


def make_forecast(bars, previous, now, overseas=(), studies=()):
    dates = sorted(day for day in bars if day <= previous)
    if len(dates) < 6 or dates[-1] != previous:
        raise ValueError("上一交易日或近五个交易日的收盘数据不完整")
    last = bars[previous][1]
    one_day = pct(last, bars[dates[-2]][1])
    five_days = pct(last, bars[dates[-6]][1])
    signals = [(one_day * .4 + five_days * .6, .45)]
    # 美股两个指数先合成一项，避免重复计算同一市场。
    us = [item["changePct"] for item in overseas if item["market"] == "US"]
    hk = [item["changePct"] for item in overseas if item["market"] == "HK"]
    regions = [mean(group) for group in (us, hk) if group]
    if regions:
        signals.append((mean(regions), .4))
    historical = [study["medianPct"] for study in studies if study["used"]]
    if historical:
        signals.append((mean(historical), .15))
    score = round(sum(value * weight for value, weight in signals) / sum(weight for _, weight in signals), 4)
    return {"direction": direction_for(score), "asOf": now.astimezone(SHANGHAI).isoformat(timespec="seconds"),
            "basedOn": previous.isoformat(), "lastDayPct": one_day, "fiveDayPct": five_days,
            "score": score, "weak": abs(score) < .2, "model": "momentum-global-events-v2",
            "overseas": list(overseas), "eventStudies": list(studies),
            "unavailableOverseas": [name for name, _, _ in MARKETS.values()
                                    if not any(item["name"] == name for item in overseas)]}


def direction_for(score):
    return "up" if score > 0 else "down" if score < 0 else "flat"


def preview_monday(now):
    local = now.astimezone(SHANGHAI)
    if local.weekday() == 6 or (local.weekday() == 5 and local.time() >= time(12)):
        return local.date() + timedelta(days=7 - local.weekday())
    if local.weekday() == 0 and local.time() < time(9, 30):
        return local.date()
    return None


def make_week(bars, previous, now, sessions, overseas, events, archived, unavailable):
    base = make_forecast(bars, previous, now, overseas)
    days = []
    scores = []
    previous_session = previous
    for i, day in enumerate(sessions):
        daily_events = select_events(events, previous_session, day)
        studies = study_events(daily_events, archived, bars, previous, now, day)
        historical = [study["medianPct"] for study in studies if study["used"]]
        # Friday's inputs matter less for distant sessions. There are no
        # assumed prices or simulated overseas quotes for next week.
        score = base["score"] / (1 + .35 * i)
        if historical:
            score = .8 * score + .2 * mean(historical)
        score = round(score, 4)
        scores.append(score)
        days.append({"date": day.isoformat(), "direction": direction_for(score), "weak": abs(score) < .2,
                     "events": daily_events, "eventStudies": studies, "unavailableCalendars": unavailable})
        previous_session = day
    score = round(mean(scores), 4)
    return {"start": sessions[0].isoformat(), "end": sessions[-1].isoformat(), "asOf": base["asOf"],
            "basedOn": previous.isoformat(), "baselineClose": bars[previous][1],
            "direction": direction_for(score), "weak": abs(score) < .2,
            "overseas": list(overseas), "days": days}


def past_events(root):
    history = snapshot_events()
    for path in sorted((root / "days").glob("????-??-??.json"))[-120:]:
        history.extend(json.loads(path.read_text()).get("events", []))
    return unique_events(history)


def run_weekly(root, now):
    monday = preview_monday(now)
    if monday is None:
        print("一周展望仅在周六中午至周一开盘前发布")
        return
    if (root / "weeks" / f"{monday}.json").exists():
        print("本周展望已记录")
        return
    weekdays = [monday + timedelta(days=i) for i in range(5)]
    closed = set().union(*(holidays(year) for year in {day.year for day in weekdays + [monday - timedelta(days=7)]}))
    sessions = [day for day in weekdays if is_trading_day(day, closed)]
    if not sessions:
        print("下周无交易日")
        return
    previous = previous_trading_day(monday, closed)
    with ThreadPoolExecutor(max_workers=3) as pool:
        price_task = pool.submit(fetch, DAILY)
        events_task = pool.submit(collect_events, sessions[-1], fetch, previous)
        overseas_task = pool.submit(fetch, OVERSEAS, "gb18030")
        bars = read_bars(price_task.result())
        events, unavailable = events_task.result()
        overseas_payload = overseas_task.result()
    generated = datetime.now(SHANGHAI)
    if preview_monday(generated) != monday:
        print("已过一周展望截止时间，跳过")
        return
    overseas = read_overseas(overseas_payload, generated)
    if not overseas:
        raise ValueError("外围行情缺失或过期，等待重试")
    data = make_week(bars, previous, generated, sessions, overseas, events, past_events(root), unavailable)
    write_data(root, "weeks", monday.isoformat(), data)
    print(f"{monday} 一周展望: {len(sessions)} 个交易日")


def rolling_sessions(now):
    local = now.astimezone(SHANGHAI)
    first = local.date() + timedelta(days=local.time() >= time(9, 30))
    sessions, calendars = [], {}
    for offset in range(35):
        day = first + timedelta(days=offset)
        if day.year not in calendars:
            calendars[day.year] = holidays(day.year)
        if is_trading_day(day, calendars[day.year]):
            sessions.append(day)
            if len(sessions) == 5:
                return sessions
    raise ValueError("未找到完整的未来五个交易日")


def run_rolling(root, requested):
    if requested.tzinfo is None:
        raise ValueError("手动预测请求时间必须带时区")
    now = datetime.now(SHANGHAI)
    if requested > now + timedelta(minutes=1):
        raise ValueError("手动预测请求时间晚于服务器时间")
    horizon = rolling_sessions(max(requested, now))[-1] + timedelta(days=7)
    with ThreadPoolExecutor(max_workers=3) as pool:
        price_task = pool.submit(fetch, DAILY)
        events_task = pool.submit(collect_events, horizon, fetch, now.date() - timedelta(days=7))
        overseas_task = pool.submit(fetch, OVERSEAS, "gb18030")
        bars = read_bars(price_task.result())
        events, unavailable = events_task.result()
        try:
            overseas_payload = overseas_task.result()
        except OSError:
            overseas_payload = ""
    generated = datetime.now(SHANGHAI)
    sessions = rolling_sessions(max(requested, generated))
    cutoff = generated.date() - timedelta(days=generated.time() < time(15, 5))
    completed = [day for day in bars if day <= cutoff and day < sessions[0]]
    if not completed:
        raise ValueError("缺少已完成的上证指数收盘数据")
    previous = max(completed)
    overseas = read_overseas(overseas_payload, generated)
    data = make_week(bars, previous, generated, sessions, overseas, events, past_events(root), unavailable)
    data.update(rolling=True, requestedAt=requested.astimezone(SHANGHAI).isoformat(timespec="seconds"))
    write_data(root, "weeks", generated.strftime("%Y-%m-%dT%H%M%S%f"), data)
    print(f"{sessions[0]} 至 {sessions[-1]} 手动行情预测")


def describe(opening, close, high, low, previous, minutes):
    gap = pct(opening, previous)
    start = "微高开" if 0 < gap <= .1 else "高开" if gap > .1 else "微低开" if -.1 <= gap < 0 else "低开" if gap < -.1 else "平开"
    if not minutes:
        return f"{start} → 收盘较开盘{'上行' if close > opening else '回落' if close < opening else '持平'}"
    high_point = max(minutes, key=lambda x: x[1])
    low_point = min(minutes, key=lambda x: x[1])
    if high == opening and close < opening and close <= low + (high - low) * .3:
        return f"{start} → 单边下行"
    if opening < previous < high and close < previous:
        return f"{start} → 盘中翻红 → 回落收跌"
    if low_point[0] < high_point[0] and close > low_point[1] and low < opening and high > opening:
        tail = " → 收盘回吐" if high > close and pct(high, close) >= .2 else ""
        return f"{start} → 探底回升{tail}"
    if high_point[0] < low_point[0] and close < opening:
        return f"{start} → 冲高回落"
    if opening < previous and opening < close < previous:
        return f"{start} → 震荡收窄跌幅"
    return f"{start} → 震荡{'走高' if close > opening else '走低' if close < opening else '收平'}"


def make_close(bars, day, previous, minutes):
    if day not in bars or previous not in bars:
        raise ValueError("当日收盘数据尚未更新")
    opening, close, high, low = bars[day]
    baseline = bars[previous][1]
    if not minutes or minutes[0][0] != "09:30" or minutes[-1][0] != "15:00" or abs(minutes[-1][1] - close) > .05:
        minutes = []
    return {"open": opening, "close": close, "high": high, "low": low, "previousClose": baseline,
            "changePct": pct(close, baseline), "gapPct": pct(opening, baseline),
            "trend": describe(opening, close, high, low, baseline, minutes), "minutes": minutes}


def merge(entry, phase, data):
    result = dict(entry)
    if phase == "forecast":
        result.setdefault("forecast", data)
    else:
        result["close"] = data
        forecast = result.get("forecast")
        actual = "up" if data["changePct"] > 0 else "down" if data["changePct"] < 0 else "flat"
        if forecast:
            result["outcome"] = "hit" if actual == forecast["direction"] else "miss"
    return result


def write_data(root, folder, key, entry):
    directory = root / folder
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{key}.json").write_text(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
    index = {"schema": 1, "benchmark": BENCHMARK}
    for name, limit, pattern in (("days", 60, "????-??-??.json"), ("weeks", 12, "????-??-??*.json")):
        paths = sorted((root / name).glob(pattern), reverse=True)[:limit]
        index[name] = [json.loads(path.read_text()) for path in paths]
    (root / "index.json").write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("weekly", "rolling", "forecast", "close"), required=True)
    parser.add_argument("--date", type=date.fromisoformat, help="date for a close-only backfill")
    parser.add_argument("--requested-at", type=datetime.fromisoformat)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    now = datetime.now(SHANGHAI)
    if args.date and args.phase != "close":
        parser.error("--date can only backfill close data")
    if args.phase == "rolling":
        run_rolling(args.out, args.requested_at or now)
        return
    if args.phase == "weekly":
        run_weekly(args.out, now)
        return
    day = args.date or now.date()
    closed = holidays(day.year)
    if not is_trading_day(day, closed):
        print(f"{day} 休市，跳过")
        return
    old = args.out / "days" / f"{day}.json"
    entry = json.loads(old.read_text()) if old.exists() else {"date": day.isoformat()}
    if args.phase == "forecast":
        if entry.get("forecast") or not can_publish_forecast(day, now):
            print("盘前预测已记录或当前不在北京时间 08:00–09:29")
            return
    elif day > now.date() or (day == now.date() and now.time() < time(15, 5)):
        print("收盘数据尚未完成，跳过")
        return
    if day.month == 1 and day.day <= 10:
        closed |= holidays(day.year - 1)
    previous = previous_trading_day(day, closed)
    with ThreadPoolExecutor(max_workers=3) as pool:
        price_task = pool.submit(fetch, DAILY)
        events_task = pool.submit(load_events, day, fetch, previous)
        if args.phase == "forecast":
            overseas_task = pool.submit(fetch, OVERSEAS, "gb18030")
        bars = read_bars(price_task.result())
        events, unavailable = events_task.result()
    if unavailable:
        events = unique_events(entry.get("events", []) + events)
    if args.phase == "forecast":
        now = datetime.now(SHANGHAI)
        if not can_publish_forecast(day, now):
            print("已过盘前截止时间，跳过")
            return
        overseas = read_overseas(overseas_task.result(), now)
        if not overseas:
            raise ValueError("外围行情缺失或过期，等待盘前重试")
        studies = study_events(events, past_events(args.out), bars, previous, now)
        data = make_forecast(bars, previous, now, overseas, studies)
    else:
        try:
            minutes = read_minutes(fetch(MINUTE), day)
        except (OSError, ValueError, KeyError):
            minutes = []
        data = make_close(bars, day, previous, minutes or entry.get("close", {}).get("minutes", []))
    updated = merge(entry, args.phase, data)
    updated.update(events=events, unavailableCalendars=unavailable)
    write_data(args.out, "days", day.isoformat(), updated)
    print(f"{day} {args.phase}: {len(events)} US events")


if __name__ == "__main__":
    main()
