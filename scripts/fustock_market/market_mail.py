"""Email published forecasts and record successful SMTP submissions."""
import argparse
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sys
from types import SimpleNamespace

from market_review import SHANGHAI, preview_monday


def pending_forecast(root, phase, now):
    now = now.astimezone(SHANGHAI)
    if phase == "weekly":
        monday = now.date() if now.weekday() == 0 else preview_monday(now)
        if monday is None:
            return None
        key = monday.isoformat()
        source = root / "weeks" / f"{key}.json"
    else:
        phase = "forecast"
        key = now.date().isoformat()
        source = root / "days" / f"{key}.json"
    receipt = root / "delivered" / f"{phase}-{key}"
    if receipt.exists() or not source.exists():
        return None
    document = json.loads(source.read_text())
    forecast = document if phase == "weekly" else document.get("forecast")
    return (phase, key, receipt, document, forecast) if forecast else None


def notify(root, phase, now, deliver):
    pending = pending_forecast(root, phase, now)
    if pending is None:
        return False
    phase, key, receipt, document, forecast = pending

    def direction(item):
        label = {"up": "预涨", "down": "预跌", "flat": "预平"}[item["direction"]]
        return label + (" · 信号偏弱" if item.get("weak") else "")

    def when(iso):
        return datetime.fromisoformat(iso).astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")

    subject = f"FuStock {key} " + ("一周展望" if phase == "weekly" else "盘前预测")
    lines = [f"上证指数  {direction(forecast)}", f"发布 {when(forecast['asOf'])} 北京时间"]
    for quote in forecast.get("overseas", []):
        lines.append(f"{quote['name']}  {quote['changePct']:+.2f}%  ·  {when(quote['asOf'])}")
    for day in document.get("days", []) if phase == "weekly" else [document]:
        lines.append("")
        if phase == "weekly":
            lines.append(f"{day['date']}  {direction(day)}")
        for event in day.get("events", []):
            lines.append(f"{when(event['beijing'])} {event['title']}")
        studies = day.get("eventStudies", []) if phase == "weekly" else forecast.get("eventStudies", [])
        for study in studies:
            window = "公布后首个交易日" if study["window"] == "after" else "公布前交易日"
            lines.append(f"{study['title']} · {window} · {study['samples']} 次，{study['up']} 次上涨")
        if day.get("unavailableCalendars"):
            lines.append("官方日历实时更新受限 · " + "、".join(day["unavailableCalendars"]))
    lines.extend(["", "在 FuStock 的「大盘复盘」查看分时与事后核对。"])
    deliver(subject, "\n".join(lines))
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(now.isoformat(timespec="seconds") + "\n")
    return True


def smtp_send(subject, body):
    from src.notification_sender.email_sender import EmailSender

    # Reuse the repository's SMTP provider discovery and default recipients.
    # Its general-purpose logger can emit addresses or raw server replies.
    logging.getLogger("src.notification_sender.email_sender").disabled = True
    config = SimpleNamespace(
        email_sender=os.environ.get("EMAIL_SENDER", "").strip(),
        email_password=os.environ.get("EMAIL_PASSWORD", ""),
        email_sender_name=os.environ.get("EMAIL_SENDER_NAME", ""),
        email_receivers=[address.strip() for address in os.environ.get("EMAIL_RECEIVERS", "").split(",")
                         if address.strip()],
    )
    if not EmailSender(config).send_to_email(body, subject=subject, timeout_seconds=15):
        raise OSError("SMTP submission failed")
    if os.getenv("WXPUSHER_SPT"):
        from scripts.wx_reports import send
        send(subject, body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--phase", choices=("weekly", "forecast", "close"), required=True)
    parser.add_argument("--pending", action="store_true")
    args = parser.parse_args()
    now = datetime.now(SHANGHAI)
    if args.pending:
        print("true" if pending_forecast(args.out, args.phase, now) else "false")
        return 0
    if not os.environ.get("EMAIL_SENDER") and not os.environ.get("EMAIL_PASSWORD"):
        print("未配置邮件通知，已跳过")
        return 0
    try:
        sent = notify(args.out, args.phase, now, smtp_send)
    except (OSError, ValueError):
        # SMTP replies may include addresses and other account details.
        print("::error::预测邮件发送失败，请检查 GitHub Secrets 中的 SMTP 配置和服务状态")
        return 1
    print("预测邮件已提交给 SMTP" if sent else "当前没有待发送的预测邮件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
