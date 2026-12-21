"""A-share intraday reversal alerts. All times are Shanghai local time."""
import json
import os
import re
import smtplib
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.message import EmailMessage
from urllib.request import urlopen
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")


def signal(payload, code, now):
    stock = payload["data"][code]
    data = stock["data"]
    if data["date"] != now.strftime("%Y%m%d"):
        return None
    rows = [line.split() for line in data["data"]]
    if len(rows) < 4:
        return None
    stamp, price, volume = rows[-1][:3]
    age = now.hour * 60 + now.minute - int(stamp[:2]) * 60 - int(stamp[2:])
    if not 0 <= age <= 3 or float(volume) <= 0:
        return None
    price = float(price)
    estimated = len(rows[-1]) < 4
    if estimated:
        turnover = previous = 0.0
        for row in rows:
            current = float(row[2])
            turnover += max(0, current - previous) * float(row[1])
            previous = current
        avg = turnover / float(volume)
    else:
        avg = float(rows[-1][3]) / (100 * float(volume))
    if avg <= 0:
        return None
    deviation = (price / avg - 1) * 100
    recent = [float(row[1]) for row in rows[-4:-1]]
    if deviation >= 2 and price <= max(recent) * 0.997:
        label = "高抛观察"
        reason = f"高于均价 {deviation:.2f}%，从 {max(recent):.2f} 元回落 {(1-price/max(recent))*100:.2f}%"
    elif deviation <= -2 and price >= min(recent) * 1.003:
        label = "低吸观察"
        reason = f"低于均价 {-deviation:.2f}%，从 {min(recent):.2f} 元反弹 {(price/min(recent)-1)*100:.2f}%"
    else:
        return None
    if estimated:
        reason = reason.replace("均价", "估算均价")
    name = stock["qt"][code][1]
    return f"【{label}】{name} {code[2:]} · {stamp[:2]}:{stamp[2:]} · {price:.2f} 元\n{reason}"


def bars(session, period, cutoff=900):
    """Right-closed trading bars. Exclude lunch and after-hours prints."""
    points = {}
    for line in session["data"]:
        stamp, price, volume, *_ = line.split()
        minute = int(stamp[:2]) * 60 + int(stamp[2:])
        points[minute] = (float(price), int(volume))
    for start in (570, 780):
        for end in range(start + period, min(start + 120, cutoff) + 1, period):
            if end not in points or end - period not in points:
                continue
            close, total = points[end]
            volume = total - points[end - period][1]
            if close > 0 and volume >= 0:
                yield end, close, volume


def macd(closes):
    fast = slow = closes[0]
    dea = 0.0
    result = []
    for close in closes:
        fast += (close - fast) * 2 / 13
        slow += (close - slow) * 2 / 27
        dif = fast - slow
        dea += (dif - dea) * 2 / 10
        result.append((dif, dea))
    return result


def classify(series):
    if len(series) < 35 or series[-1][2] <= 0:
        return []
    closes = [row[1] for row in series]
    (prev, trigger), (dif, dea) = macd(closes)[-2:]
    events = []
    if prev <= trigger and dif > dea:
        events.append("买入观察 · MACD 金叉")
    elif prev >= trigger and dif < dea:
        events.append("卖出观察 · MACD 死叉")
    # Compare with the preceding ten completed bars, not cumulative volume.
    window = series[-11:-1]
    price, volume = series[-1][1:]
    high = max(window, key=lambda row: row[1])
    low = min(window, key=lambda row: row[1])
    if price > high[1] and volume <= high[2] * 0.7:
        events.append("卖出观察 · 价创新高量缩")
    if price < low[1] and volume <= low[2] * 0.7:
        events.append("止跌观察 · 价创新低量缩")
    if price < closes[-2] and volume >= 1.5 * sum(row[2] for row in window) / len(window):
        events.append("风险观察 · 放量下跌")
    return events


def technical(stock, code, now, period):
    today = now.strftime("%Y%m%d")
    minute = now.hour * 60 + now.minute
    sessions = sorted(stock["data"], key=lambda s: s["date"])
    if minute < 570 or not sessions or sessions[-1]["date"] != today:
        return []
    # Wait for the next timestamp, except at the two session closes.
    cutoff = minute if minute in (690, 900) else minute - 1
    active = list(bars(sessions[-1], period, cutoff))
    if not active or not 0 <= minute - active[-1][0] <= 2:
        return []
    series = [bar for day in sessions[:-1] for bar in bars(day, period)] + active
    end, price, volume = active[-1]
    events = classify(series)
    if not events:
        return []
    name = stock["qt"][code][1]
    title = f"{name} {code[2:]} · {end // 60:02}:{end % 60:02} · {price:.2f} 元 · {period}分钟"
    return [(f"{code}-{today}-{end}-{period}", title + "\n" + "，".join(events))]


_history = {}


def fetch(code, period):
    today = datetime.now(TZ).strftime("%Y%m%d")
    previous = _history.get((code, today))
    endpoint = "day" if previous is None else "minute"
    url = f"https://web.ifzq.gtimg.cn/appstock/app/{endpoint}/query?code={code}"
    with urlopen(url, timeout=10) as response:
        stock = json.load(response)["data"][code]
    now = datetime.now(TZ)
    if previous is None:
        _history[code, today] = [s for s in stock["data"] if s["date"] < today]
    else:
        stock["data"] = previous + [stock["data"]]
    alerts = technical(stock, code, now, period)
    if not stock["data"]:
        return alerts
    latest = max(stock["data"], key=lambda row: row["date"])
    legacy = signal({"data": {code: {**stock, "data": latest}}}, code, now)
    if legacy and (now.hour, now.minute) >= (9, 30):
        alerts.append((code + legacy.split("】")[0], legacy))
    return alerts


def ding(body):
    data = json.dumps({"msgtype": "text", "text": {"content": body}}).encode()
    from urllib.request import Request
    import base64, hashlib, hmac
    from urllib.parse import quote_plus
    url = os.environ["DINGTALK_WEBHOOK_URL"]
    secret = os.getenv("DINGTALK_SECRET")
    if secret:
        stamp = str(int(time.time() * 1000))
        digest = hmac.new(secret.encode(), (stamp + "\n" + secret).encode(), hashlib.sha256).digest()
        url += "&timestamp=" + stamp + "&sign=" + quote_plus(base64.b64encode(digest))
    request = Request(url, data, {"Content-Type": "application/json"})
    with urlopen(request, timeout=12) as response:
        if json.load(response).get("errcode") != 0:
            raise ValueError("robot rejected message")


def email(body):
    sender = os.environ["EMAIL_SENDER"].strip()
    domain = sender.split("@")[-1].lower()
    server = {"foxmail.com": "smtp.qq.com", "outlook.com": "smtp-mail.outlook.com",
              "hotmail.com": "smtp-mail.outlook.com", "live.com": "smtp-mail.outlook.com"}.get(domain, "smtp." + domain)
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = ", ".join(re.split(r"[,，;\s]+", os.environ["EMAIL_RECEIVERS"].strip() or sender))
    msg["Subject"] = body.splitlines()[0] + " " + body.splitlines()[1] if "\n" in body else body
    msg.set_content(body)
    ctx = ssl.create_default_context()
    starttls = server in ("smtp.gmail.com", "smtp-mail.outlook.com")
    with (smtplib.SMTP(server, 587, timeout=15) if starttls else
          smtplib.SMTP_SSL(server, 465, timeout=15, context=ctx)) as smtp:
        if starttls:
            smtp.starttls(context=ctx)
        smtp.login(sender, os.environ["EMAIL_PASSWORD"])
        if smtp.send_message(msg):
            raise RuntimeError("partial delivery")


def wxpusher(body):
    from urllib.request import Request
    token = os.getenv("WXPUSHER_SPT", "").strip()
    if not token.startswith("SPT_") or len(token) <= 4 or any(c.isspace() for c in token):
        raise ValueError("Configure WXPUSHER_SPT in Actions secrets")
    lines = body.splitlines()
    summary = lines[1] if len(lines) > 1 else lines[0]
    payload = {"spt": token, "content": body, "summary": summary[:100], "contentType": 1}
    request = Request("https://wxpusher.zjiecode.com/api/send/message/simple-push",
                      json.dumps(payload).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=12) as response:
        result = json.load(response)
    targets = result.get("data")
    if (result.get("code") != 1000 or result.get("success") is False
            or not isinstance(targets, list) or not targets
            or any(target.get("code") != 1000 for target in targets)):
        raise RuntimeError("WxPusher rejected delivery")


def check(codes, period, sent):
    alerts = []
    errors = 0
    with ThreadPoolExecutor(6) as pool:
        for job in [pool.submit(fetch, code, period) for code in codes]:
            try:
                alerts.extend(job.result())
            except Exception as exc:
                print("quote error", type(exc).__name__)
                errors += 1
    now = time.time()
    channels = [ding, email]
    if os.getenv("WXPUSHER_SPT", "").strip():
        channels.append(wxpusher)
    for send in channels:
        pending = [(key, body) for key, body in alerts
                   if (send is not wxpusher or body.startswith(("【高抛观察】", "【低吸观察】")))
                   and now - sent.get((send, key), 0) >= 600]
        for start in range(0, len(pending), 12):
            batch = pending[start:start + 12]
            title = "股票盘中提醒 · GPT_Flow"
            try:
                send(title + "\n" + "\n\n".join(body for _, body in batch))
                for key, _ in batch:
                    sent[send, key] = now
                print(send.__name__, "accepted", len(batch))
            except Exception as exc:
                print(send.__name__, "failed", type(exc).__name__)
                errors += 1
    return errors


def select_codes(raw, selection):
    numbers = re.findall(r"(?<!\d)(?:[03648]\d{5}|92\d{4})(?!\d)", raw)
    codes = list(dict.fromkeys(
        ("sh" if n.startswith("6") else "bj" if n.startswith(("4", "8", "92")) else "sz") + n
        for n in numbers
    ))
    if not selection:
        if not codes:
            raise SystemExit("Missing A-share watchlist")
        return codes
    if not re.fullmatch(r"(inherit|only)\|[0-9,]*\|[0-9,]*", selection):
        raise SystemExit("Invalid selection")
    mode, added, removed = selection.split("|")
    result = set(codes if mode == "inherit" else [])
    for values, add in ((added, True), (removed, False)):
        for n in values.split(",") if values else []:
            if not re.fullmatch(r"(?:[03648]\d{5}|92\d{4})", n):
                raise SystemExit("Invalid A-share symbol")
            code = ("sh" if n.startswith("6") else "bj" if n.startswith(("4", "8", "92")) else "sz") + n
            if add:
                result.add(code)
            else:
                result.discard(code)
    return sorted(result)


def main():
    if os.getenv("WXPUSHER_TEST") == "true":
        if not os.getenv("WXPUSHER_SPT", "").strip():
            raise SystemExit("Missing Actions secret WXPUSHER_SPT")
        try:
            wxpusher("GPT_Flow · 微信通道测试\n【测试】微信推送已接通，非交易信号。")
        except Exception as exc:
            raise SystemExit(f"WxPusher test failed: {type(exc).__name__}") from None
        print("WxPusher accepted the test. Check WeChat ClawBot for delivery.")
        return
    raw = os.getenv("STOCK_LIST_CONFIG") or os.getenv("STOCK_LIST", "")
    codes = select_codes(raw, os.getenv("INTRADAY_SELECTION", ""))
    if not codes:
        print("No symbols selected")
        return
    period = int(os.getenv("BAR_MINUTES") or "5")
    if period not in (1, 5, 15):
        raise SystemExit("Invalid bar period")
    if os.getenv("VERIFY_ONLY") == "true":
        for code in codes:
            fetch(code, period)
        print("Quote requests completed:", len(codes))
        return
    today = datetime.now(TZ)
    if today.weekday() >= 5:
        return
    if today.hour < 9 or (today.hour == 9 and today.minute < 15):
        if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
            print("Outside monitoring window")
            return
    sent = {}
    failures = 0
    for hour, minutes in ((9, 135), (13, 120)):
        start = today.replace(hour=hour, minute=15 if hour == 9 else 0, second=0, microsecond=0).timestamp()
        for offset in range(0, minutes * 60 + 1, 15):
            delay = start + offset - time.time()
            if delay < -14:
                continue
            time.sleep(max(0, delay))
            failures += check(codes, period, sent)
            if offset % 900 == 0:
                print(datetime.now(TZ).isoformat(), "monitor active", period, "min")
    if failures:
        raise SystemExit(f"{failures} request or delivery errors")


if __name__ == "__main__":
    main()
