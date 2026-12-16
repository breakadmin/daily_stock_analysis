"""FuStock A-share money flow calendar attachments. No IDE or browser required."""
import calendar
import io
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

LOG = logging.getLogger(__name__)
URL = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
       "MoneyFlow.ssl_qsfx_lscjfb?page=1&num=45&sort=opendate&asc=0&daima=")


def ticker(raw):
    match = re.fullmatch(r"(sh|sz|bj)?(\d{6})(?:\.(sh|sz|bj))?", str(raw).lower().strip())
    if not match:
        return None
    prefix, code, suffix = match.groups()
    market = "bj" if code.startswith(("4", "8", "92")) else "sh" if code.startswith(("5", "6")) else "sz"
    return (prefix or suffix or market) + code


def number(value):
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except InvalidOperation:
        return None


def amount(n):
    if n is None:
        return "—"
    divisor, unit = (100000000, "亿") if abs(n) >= 100000000 else (10000, "万")
    value = (n / divisor).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return f"{value:+.2f}{unit}"


def render(code, rows, cutoff, name=""):
    from PIL import Image, ImageDraw, ImageFont
    values = {}
    for row in rows:
        day = date.fromisoformat(row["opendate"])
        if day <= cutoff:
            values[day] = tuple(number(row.get(k)) for k in ("trade", "changeratio", "r0_net", "netamount"))
    if not values:
        return None
    last = max(values)
    data = {d.day: v for d, v in values.items() if d.replace(day=1) == last.replace(day=1)}
    weeks = calendar.monthcalendar(last.year, last.month)
    fontfile = next(p for p in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                                "/System/Library/Fonts/STHeiti Light.ttc") if Path(p).exists())
    fonts = {s: ImageFont.truetype(fontfile, s, index=2 if "Noto" in fontfile else 0) for s in (19, 21, 23, 26, 34)}
    bg, ink, muted = "#14171e", "#f2f5fb", "#b2bdce"
    image = Image.new("RGB", (1490, 238 + len(weeks)*163), bg)
    draw = ImageDraw.Draw(image)

    def text(x, y, label, size=21, color=ink):
        draw.text((x, y), label, font=fonts[size], fill=color, anchor="lm")

    def color(n):
        return muted if not n else "#ff8882" if n > 0 else "#5dd9aa"

    text(28, 40, f"{name[:16]}  {code.upper()}    资金流向月历", 34)
    text(1260, 40, f"{last:%Y 年 %m 月}", 26)
    for index, label in ((2, "主力净额"), (3, "总资金净额")):
        x = 405 + (index-2)*510
        nums = [v[index] for v in data.values() if v[index] is not None]
        total = sum(nums) if nums else None
        for y, n in ((90, data[last.day][index]), (126, total)):
            text(x, y, label, 23, muted)
            text(x+150, y, amount(n), 26, color(n))
    text(29, 90, f"{last}  单日", 23)
    text(29, 126, f"月累计 · {len(data)} 个交易日", 23)
    for col, title in enumerate("一二三四五六日"):
        text(99+col*207, 173, "周"+title, 21, muted)
    for r, week in enumerate(weeks):
        for c, day in enumerate(week):
            if not day:
                continue
            x, y = 24+c*207, 198+r*163
            draw.rounded_rectangle((x, y, x+198, y+154), radius=9,
                                   fill="#232933" if day in data else "#1a1f27",
                                   outline="#77aaff" if day == last.day else "#303642", width=2)
            text(x+12, y+21, f"{day}日", 21, ink if day in data else "#758197")
            if day not in data:
                continue
            price, change, main, total = data[day]
            text(x+12, y+54, "—" if price is None else f"{price:.2f}", 19)
            text(x+97, y+54, "—" if change is None else f"{change:+.2%}", 19, color(change))
            for dy, label, n in ((91, "主力", main), (128, "总额", total)):
                text(x+12, y+dy, label, 19, muted)
                text(x+61, y+dy, amount(n), 19, color(n))
    text(28, image.height-23, "新浪财经  ·  红色净流入，绿色净流出  ·  总额含主力  ·  空白日未计入合计", 19, muted)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def attach(msg, codes, names=None):
    if not codes or os.getenv("FUSTOCK_FLOW_CALENDAR") != "1":
        return msg
    if isinstance(codes, dict):
        names = {ticker(k): v or "" for k, v in codes.items()}
    cutoff = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    unique = list(dict.fromkeys(filter(None, map(ticker, codes))))
    deadline = time.monotonic() + 45

    def generate(code):
        if time.monotonic() > deadline:
            return None
        try:
            req = Request(URL + code, headers={"User-Agent": "Mozilla/5.0"})
            with urlopen(req, timeout=7) as response:
                rows = json.loads(response.read(1024*1024))
            return render(code, rows, cutoff, (names or {}).get(code, ""))
        except Exception as exc:
            LOG.warning("资金月历生成失败 %s (%s)", code, type(exc).__name__)
            return None

    mixed = MIMEMultipart("mixed")
    size = 0
    skipped = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for code, png in zip(unique, pool.map(generate, unique)):
            if not png or size + len(png) > 10 * 1024 * 1024:
                skipped.append(code)
                continue
            if not size:
                from copy import copy
                msg = copy(msg)
                for key in ("Subject", "From", "To"):
                    mixed[key] = msg[key]
                    del msg[key]
                mixed.attach(msg)
            part = MIMEImage(png, _subtype="png")
            part.add_header("Content-Disposition", "attachment", filename=f"{code}-flow-{cutoff}.png")
            mixed.attach(part)
            size += len(png)
    if skipped:
        LOG.warning("资金月历缺失或超过附件限制 %s", skipped)
    return mixed if size else msg
