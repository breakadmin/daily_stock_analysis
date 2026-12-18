"""Send short WeChat summaries without interrupting other notification channels."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from .intraday import wxpusher
else:
    from intraday import wxpusher


def send(title, body):
    if not os.getenv("WXPUSHER_SPT", "").strip() or not body.strip():
        return
    try:
        text = body.strip()
        if len(text) > 1500:
            text = text[:1480] + "…\n完整内容请查看报告。"
        wxpusher(f"GPT_Flow\n{title}\n{text}")
        print("WxPusher accepted report")
    except Exception as exc:
        print(f"::warning::WeChat delivery failed ({type(exc).__name__})")


def analysis(root):
    for prefix, title in (("report_", "AI 个股分析"), ("market_review_", "大盘分析")):
        files = sorted(root.glob(prefix + "*.md"))
        if files:
            body = files[-1].read_text(encoding="utf-8")
            send(title, re.sub(r"(?m)^#+ +|\*\*", "", body))


def market(root, phase):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True)

    changes = git("diff-tree", "--root", "-r", "--no-commit-id", "--name-only",
                  "--diff-filter=AM", "HEAD", "--", "days", "weeks")
    for path in changes.splitlines():
        if not re.fullmatch(r"(days|weeks)/[0-9T-]+\.json", path):
            continue
        doc = json.loads((root / path).read_text())
        if phase == "rolling" and doc.get("rolling"):
            labels = {"up": "预涨", "down": "预跌", "flat": "预平"}
            send("上证指数 · 行情预测", "\n".join(
                f"{day['date']} {labels[day['direction']]}" for day in doc["days"]))
        elif phase == "close" and path.startswith("days/") and doc.get("close"):
            close = doc["close"]
            if len(git("rev-list", "--parents", "-1", "HEAD").split()) > 1 and git("ls-tree", "--name-only", "HEAD^", "--", path).strip():
                old = json.loads(git("show", "HEAD^:" + path))
                if (old.get("close", {}).get("close"), old.get("outcome")) == (close["close"], doc.get("outcome")):
                    continue
            result = {"hit": "预测正确", "miss": "预测错误"}.get(doc.get("outcome"), "无预测可核对")
            send(f"{Path(path).stem} 大盘复盘",
                 f"上证指数 {close['close']:.2f}（{close['changePct']:+.2f}%）\n{close['trend']}\n{result}")


if __name__ == "__main__":
    if sys.argv[1] == "analysis":
        analysis(Path("reports"))
    else:
        market(Path(sys.argv[2]), sys.argv[1])
