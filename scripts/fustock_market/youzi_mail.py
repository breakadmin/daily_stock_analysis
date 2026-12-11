"""Fetch iyouzi's latest leaderboard and prepare its daily mail."""
import argparse
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo


SOURCE = "https://iyouzi.com.cn/review.html#funds"


def countertrend_rows(items):
    rows = {}
    for stock in items:
        pct = stock.get("pct")
        if not isinstance(pct, (int, float)) or pct >= 0:
            continue
        for seat in stock.get("seats", []):
            branch, net = seat.get("name"), seat.get("net")
            if (not branch or seat.get("inst") or "机构专用" in branch or "股通专用" in branch
                    or seat.get("btn") != "dr" or not isinstance(net, (int, float)) or net < 0.01):
                continue
            rows.setdefault((stock["code"], branch), (stock["name"], pct, branch, net))
    return sorted(rows.values(), key=lambda row: row[3], reverse=True)


def prepare(output, source, require_today):
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    data = json.loads(source.read_text(encoding="utf-8"))
    if not data.get("ok"):
        raise ValueError("来源返回的数据格式异常")
    day = datetime.strptime(data["trade_date"], "%Y%m%d").date()
    if require_today and day != now.date():
        print("来源尚无当日数据，跳过。")
        return
    board = data.get("lhb")
    if board is None:
        print("当日龙虎榜尚未发布，跳过。")
        return
    rows = countertrend_rows(board["items"])
    lines = [
        f"交易日 {day} · 来源更新 {data.get('updated_at') or '—'}",
        f"上榜 {board['count']} 家 · 龙虎榜合计净额 {board.get('net_yi', 0):+.2f} 亿元",
        "",
        f"逆势净买入 {len(rows)} 笔（当日股价下跌、营业部当日榜净买入，按金额排序）",
    ]
    for name, pct, branch, net in rows[:20]:
        lines.append(f"{name}  {pct:+.2f}%  |  {branch}  |  净买入 {net * 10000:,.0f} 万元")
    if len(rows) > 20:
        lines.append("以上为净买入金额前 20 笔，完整席位见 FuStock。")
    lines.extend(["", "数据来源 柚子公社", SOURCE])
    output.write_text(json.dumps({"day": day.isoformat(), "subject": f"FuStock {day} 游资龙虎",
                                  "body": "\n".join(lines)}, ensure_ascii=False), encoding="utf-8")
    print(f"已生成 {day} 摘要，逆势净买入 {len(rows)} 笔。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "send"))
    parser.add_argument("file", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--require-today", action="store_true")
    args = parser.parse_args()
    if args.mode == "prepare":
        if args.source is None:
            parser.error("prepare requires --source")
        prepare(args.file, args.source, args.require_today)
    else:
        from market_mail import smtp_send

        report = json.loads(args.file.read_text(encoding="utf-8"))
        try:
            smtp_send(report["subject"], report["body"])
        except (OSError, ValueError):
            parser.exit(1, "::error::龙虎榜邮件提交失败，请检查 SMTP 配置和服务状态\n")
        print("龙虎榜邮件已提交给 SMTP。")


if __name__ == "__main__":
    main()
