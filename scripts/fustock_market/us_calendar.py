"""Official U.S. release times rendered in Beijing time."""
from datetime import date, datetime, time, timedelta
from html import unescape
import re
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
SHANGHAI = ZoneInfo("Asia/Shanghai")
BLS = "https://www.bls.gov/schedule/news_release/bls.ics"
BEA = "https://www.bea.gov/news/schedule"
BLS_TITLES = {
    "employment situation": "美国非农就业",
    "consumer price index": "美国 CPI",
    "producer price index": "美国 PPI",
    "job openings and labor turnover": "美国 JOLTS 职位空缺",
}

# Verified BLS monthly schedules. These snapshots also seed studies when the
# online calendar is blocked by the publisher. Times are Eastern.
BLS_2026 = {
    8: ((4, "job openings and labor turnover"), (7, "employment situation"),
        (12, "consumer price index"), (13, "producer price index")),
    9: ((1, "job openings and labor turnover"), (4, "employment situation"),
        (10, "producer price index"), (11, "consumer price index"), (29, "job openings and labor turnover")),
    10: ((2, "employment situation"), (14, "consumer price index"), (15, "producer price index")),
    11: ((3, "job openings and labor turnover"), (6, "employment situation"),
         (10, "consumer price index"), (13, "producer price index")),
    12: ((1, "job openings and labor turnover"), (4, "employment situation"),
         (10, "consumer price index"), (15, "producer price index")),
}



def plain(html):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", html)).split())


def release(title, instant, source):
    return {"title": title, "usDate": instant.astimezone(NY).date().isoformat(),
            "beijing": instant.astimezone(SHANGHAI).isoformat(), "source": source}


def on_review_day(item, target):
    return item["usDate"] == target.isoformat() or item["beijing"][:10] == target.isoformat()


def read_bls(text, target, all_events=False):
    if "BEGIN:VCALENDAR" not in text:
        raise ValueError("Invalid BLS calendar")
    events = []
    covered = False
    for block in re.sub(r"\r?\n[ \t]", "", text).split("BEGIN:VEVENT")[1:]:
        title = re.search(r"^SUMMARY[^:]*:(.+)", block, re.M)
        start = re.search(r"^DTSTART[^:]*:(\d{8}T\d{6}Z?)", block, re.M)
        if not title or not start:
            continue
        encoded = start[1]
        instant = datetime.strptime(encoded.rstrip("Z"), "%Y%m%dT%H%M%S").replace(
            tzinfo=ZoneInfo("UTC") if encoded.endswith("Z") else NY)
        ny_day = instant.astimezone(NY).date()
        covered |= (ny_day.year, ny_day.month) == (target.year, target.month)
        for prefix, name in BLS_TITLES.items():
            if title[1].lower().startswith(prefix):
                event = release(name, instant, BLS)
                if all_events or on_review_day(event, target):
                    events.append(event)
                break
    if not covered:
        raise ValueError("BLS feed does not cover the requested month")
    return events


def read_bls_month(text, target, source, all_events=False):
    events = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", text, re.S | re.I):
        line = plain(row)
        stamp = re.search(r"([A-Za-z]+ \d{1,2}, \d{4}) (\d{1,2}:\d{2} [AP]M) (.+)", line)
        if not stamp:
            continue
        name = next((v for k, v in BLS_TITLES.items() if stamp[3].lower().startswith(k)), None)
        if name:
            instant = datetime.strptime(f"{stamp[1]} {stamp[2]}", "%B %d, %Y %I:%M %p").replace(tzinfo=NY)
            event = release(name, instant, source)
            if all_events or on_review_day(event, target):
                events.append(event)
    if not re.search(rf"{target:%B} {target.year}", plain(text)):
        raise ValueError("Invalid BLS monthly schedule")
    return events


def read_bea(text, target, source, all_events=False):
    year = re.search(r"Year (\d{4})", plain(text))
    if not year or int(year[1]) != target.year:
        raise ValueError("BEA feed does not cover the requested year")
    events = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", text, re.S | re.I):
        title = re.search(r'<td[^>]*class="[^"]*\brelease-title\b[^"]*"[^>]*>(.*?)</td>', row, re.S | re.I)
        stamp = re.search(r"([A-Za-z]+ \d{1,2}) (\d{1,2}:\d{2} [AP]M)", plain(row))
        if not title or not stamp:
            continue
        subject = plain(title[1])
        if subject.startswith("Personal Income and Outlays"):
            name = "美国 PCE（个人收入与支出）"
        elif subject.startswith(("GDP (", "Gross Domestic Product (")):
            name = "美国 GDP"
        else:
            continue
        instant = datetime.strptime(f"{year[1]} {stamp[1]} {stamp[2]}", "%Y %B %d %I:%M %p").replace(tzinfo=NY)
        event = release(name, instant, source)
        if all_events or on_review_day(event, target):
            events.append(event)
    return events


def read_fed(text, target, source, all_events=False):
    if "Calendar" not in text and "FOMC Meetings" not in text:
        raise ValueError("Invalid Federal Reserve calendar")
    result = []
    sections = re.findall(r"<h4\b[^>]*>\s*FOMC Meetings\s*</h4>(.*?)(?=<h4\b|$)", text, re.S | re.I)
    for section in sections:
        cards = re.findall(
            r'<div class="col-xs-2">\s*<p>(.*?)</p>\s*</div>\s*<div class="col-xs-7">\s*<p>'
            r'(.*?)</p>.*?<div class="col-xs-3">\s*<p>(\d{1,2})</p>', section, re.S)
        for time_text, title, day in cards:
            name = {"FOMC Meeting": "美联储利率决议", "FOMC Press Conference": "美联储新闻发布会",
                    "FOMC Minutes": "美联储会议纪要"}.get(plain(title))
            if not name:
                continue
            hour = datetime.strptime(plain(time_text).replace(".", "").upper(), "%I:%M %p").time()
            instant = datetime.combine(target.replace(day=int(day)), hour, NY)
            event = release(name, instant, source)
            if all_events or on_review_day(event, target):
                result.append(event)
    return result


def bls_month_url(target):
    return f"https://www.bls.gov/schedule/{target:%Y}/{target:%m}_sched_list.htm"


def snapshot_events():
    events = []
    for month, items in BLS_2026.items():
        for day, key in items:
            hour = time(10) if key == "job openings and labor turnover" else time(8, 30)
            instant = datetime.combine(date(2026, month, day), hour, NY)
            events.append(release(BLS_TITLES[key], instant, bls_month_url(instant)))
    # Federal Reserve monthly calendars and the BEA release announcements.
    for month, day in ((6, 17), (7, 29), (9, 16), (10, 28), (12, 9)):
        instant = datetime(2026, month, day, 14, tzinfo=NY)
        url = fed_month_url(instant)
        events.append(release("美联储利率决议", instant, url))
        events.append(release("美联储新闻发布会", instant + timedelta(minutes=30), url))
    for month, day, preceding in ((8, 26, "july"), (9, 30, "july"), (10, 29, "august"),
                                  (11, 25, "september"), (12, 23, "october")):
        url = f"https://www.bea.gov/news/2026/personal-income-and-outlays-{preceding}-2026"
        events.append(release("美国 PCE（个人收入与支出）", datetime(2026, month, day, 8, 30, tzinfo=NY), url))
    return events


def fed_month_url(target):
    return f"https://www.federalreserve.gov/newsevents/{target:%Y-%B}.htm"


def unique_events(events):
    unique = {(event["beijing"], event["title"]): event for event in events}
    return [unique[key] for key in sorted(unique)]


def collect_events(target, fetch, previous):
    # A Friday or holiday release can affect the next mainland session.
    months = sorted({previous.replace(day=1), target.replace(day=1)})
    events = []
    unavailable = set()
    snapshots = snapshot_events()
    try:
        bls_payload = fetch(BLS)
    except (OSError, ValueError):
        bls_payload = ""
    for month in months:
        bls = bls_month_url(month)
        try:
            events.extend(read_bls(bls_payload, month, all_events=True))
        except ValueError:
            try:
                events.extend(read_bls_month(fetch(bls), month, bls, all_events=True))
            except (OSError, ValueError):
                if month.year == 2026 and month.month in BLS_2026:
                    events.extend(event for event in snapshots if event["source"] == bls)
                    unavailable.add("BLS（官方日历快照）")
                else:
                    unavailable.add("BLS")
        fed = fed_month_url(month)
        try:
            events.extend(read_fed(fetch(fed), month, fed, all_events=True))
        except (OSError, ValueError):
            events.extend(event for event in snapshots if event["source"] == fed)
            unavailable.add("Fed")
    for year in sorted({previous.year, target.year}):
        for url in (BEA, BEA + "/next-year"):
            try:
                events.extend(read_bea(fetch(url), date(year, 1, 1), url, all_events=True))
                break
            except (OSError, ValueError):
                continue
        else:
            unavailable.add("BEA")
    return unique_events(events), sorted(unavailable)


def select_events(events, previous, target):
    after_close = datetime.combine(previous, time(15), SHANGHAI)
    before_open = datetime.combine(target, time(9, 30), SHANGHAI)
    return [event for event in events if on_review_day(event, target)
            or after_close <= datetime.fromisoformat(event["beijing"]) < before_open]


def load_events(target, fetch, previous=None):
    previous = previous or target - timedelta(days=1)
    events, unavailable = collect_events(target, fetch, previous)
    return select_events(events, previous, target), unavailable
