"""Daily dual-source leaderboard notifications, Beijing time."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from datetime import datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from youzi_mail import prepare, countertrend_rows
from scripts.intraday import ding, email, wxpusher


def fetch(url):
    return subprocess.check_output(["curl", "-fsSL", "--retry", "2", "--max-time", "30",
                                    "-A", "Mozilla/5.0", url])


def east_rows(day, report, columns):
    rows = []
    for page in range(1, 51):
        query = urlencode(dict(reportName=report, columns=columns, filter=f"(TRADE_DATE='{day}')",
                               sortColumns="TRADE_ID", sortTypes=1, pageSize=500, pageNumber=page))
        obj = json.loads(fetch("https://datacenter-web.eastmoney.com/api/data/v1/get?" + query))
        if page == 1 and obj.get("code") == 9201:
            return []
        data = obj["result"]
        rows.extend(data["data"])
        if page >= data["pages"]:
            if len(rows) != data["count"] or any(r["TRADE_DATE"][:10] != day for r in rows):
                raise ValueError("inconsistent Eastmoney pages")
            return rows
    raise ValueError("too many pages")


def east_report(day):
    names = {r["SECURITY_CODE"]: r["SECURITY_NAME_ABBR"] for r in east_rows(
        day, "RPT_DAILYBILLBOARD_DETAILSNEW", "SECURITY_CODE,TRADE_DATE,SECURITY_NAME_ABBR")}
    if not names:
        return None
    seats = {}
    for side in ("BUY", "SELL"):
        rows = east_rows(day, "RPT_BILLBOARD_DAILYDETAILS" + side,
                         "SECURITY_CODE,TRADE_DATE,OPERATEDEPT_NAME,EXPLANATION,CHANGE_RATE,BUY,SELL,TRADE_ID")
        if not rows:
            return None
        for row in rows:
            code, branch = row["SECURITY_CODE"], row["OPERATEDEPT_NAME"]
            if not branch or code not in names or code[0] not in "034689":
                continue
            if any(k in (row["EXPLANATION"] or "") for k in ("累计", "连续", "期间")):
                continue
            seat = seats.setdefault((code, branch), [0, 0, row["CHANGE_RATE"]])
            for i, field in enumerate(("BUY", "SELL")):
                seat[i] = max(seat[i], float(row[field] or 0))
    items = [dict(code=c, name=names[c], pct=p, seats=[dict(name=b, btn="dr", net=(buy-sell)/1e8)])
             for (c, b), (buy, sell, p) in seats.items()]
    ranked = countertrend_rows(items)
    lines = [f"逆势净买入 {len(ranked)} 笔 · 金额前 20"]
    for name, pct, branch, net in ranked[:20]:
        lines.append(f"{name} {pct:+.2f}% | {branch} | 净买入 {net * 10000:,.0f} 万元")
    lines.append("https://data.eastmoney.com/Stock/TradeDetail.html")
    return dict(day=day, body="\n".join(lines))


def collect(source, path):
    from market_review import holidays, is_trading_day
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    if not is_trading_day(day, holidays(day.year)):
        print("休市，跳过")
        return
    for attempt in range(3):
        if source == "east":
            report = east_report(day.isoformat())
            if report:
                path.write_text(json.dumps(report))
        else:
            raw = path.with_suffix(".source")
            raw.write_bytes(fetch(f"https://iyouzi.com.cn/data/review.json?t={int(time.time())}"))
            prepare(path, raw, True)
        if path.exists():
            with open(os.environ["GITHUB_OUTPUT"], "a") as out:
                print("day=" + day.isoformat(), file=out)
            return
        if os.getenv("GITHUB_EVENT_NAME") != "schedule":
            break
        if attempt < 2:
            time.sleep(300)
    print("::warning::今日榜单尚未发布，未发送历史数据")


def send(source, path, channel):
    report = json.loads(path.read_text())
    name = {"east": "东方财富", "youzi": "柚子公社"}[source]
    body = f"GPT_Flow 龙虎榜\n{report['day']} {name} · 逆势净买入\n{report['body']}"
    try:
        {"mail": email, "wechat": wxpusher, "ding": ding}[channel](body)
    except Exception as exc:
        raise SystemExit(f"{channel} delivery failed ({type(exc).__name__})") from None


if __name__ == "__main__":
    action, source, filename = sys.argv[1:]
    if action == "collect":
        collect(source, Path(filename))
    else:
        send(source, Path(filename), action)
