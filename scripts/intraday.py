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
    stamp, price, volume, amount = rows[-1][:4]
    age = now.hour * 60 + now.minute - int(stamp[:2]) * 60 - int(stamp[2:])
    if not 0 <= age <= 3 or float(volume) <= 0:
        return None
    price = float(price)
    avg = float(amount) / (100 * float(volume))
    if avg <= 0:
        return None
    deviation = (price / avg - 1) * 100
    recent = [float(row[1]) for row in rows[-4:-1]]
    if deviation >= 2 and price <= max(recent) * 0.997:
        label = "高抛观察 · 冲高回落"
    elif deviation <= -2 and price >= min(recent) * 1.003:
        label = "低吸观察 · 低位反弹"
    else:
        return None
    name = stock["qt"][code][1]
    return (f"{label} {name} {code} {stamp[:2]}:{stamp[2:]}\n"
            f"现价 {price:.2f}  分时均价 {avg:.2f}  偏离 {deviation:+.2f}%")


def fetch(code):
    url = "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=" + code
    with urlopen(url, timeout=10) as response:
        return signal(json.load(response), code, datetime.now(TZ))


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
    msg["Subject"] = body.splitlines()[0]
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


def check(codes):
    alerts = []
    errors = 0
    with ThreadPoolExecutor(6) as pool:
        for job in [pool.submit(fetch, code) for code in codes]:
            try:
                result = job.result()
                if result:
                    alerts.append(result)
            except Exception as exc:
                print("quote error", type(exc).__name__)
                errors += 1
    print(datetime.now(TZ).isoformat(), len(codes), "checked", len(alerts), "signals")
    if alerts:
        body = datetime.now(TZ).strftime("股票盘中提醒 %m-%d %H:%M") + "\n" + "\n".join(alerts)
        for send in (ding, email):
            try:
                send(body)
            except Exception as exc:
                print(send.__name__, "failed", type(exc).__name__)
                errors += 1
    return errors


def main():
    codes = list(dict.fromkeys(("sh" if n.startswith("6") else "sz") + n
                               for n in re.findall(r"(?<!\d)[036]\d{5}(?!\d)", os.getenv("STOCK_LIST_CONFIG") or os.environ["STOCK_LIST"])))
    if not codes:
        raise SystemExit("Missing Shanghai/Shenzhen watchlist")
    if os.getenv("VERIFY_ONLY") == "true":
        for code in codes:
            fetch(code)
        print("Quote requests completed:", len(codes))
        return
    today = datetime.now(TZ)
    if today.weekday() >= 5:
        return
    errors = 0
    for hour, minute in [(9, 30), (13, 0)]:
        start = today.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
        for offset in range(0, 7200, 180):
            delay = start + offset - time.time()
            if delay < -60:
                continue
            time.sleep(max(0, delay))
            errors += check(codes)
    if errors:
        raise SystemExit(f"{errors} request or delivery errors")


if __name__ == "__main__":
    main()
