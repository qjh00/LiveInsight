r"""把「评论模拟数据」的带标签 CSV 转成 LiveInsight 可导入的评论 CSV。

源数据（评论模拟数据/主意图高置信度_按20种直播分类/*.csv）列很多：
  msg_id, room_id, user_id, live_type, primary_intent, ..., user_need, is_noise, ...

LiveInsight 导入要求（必需列）：
  room_id, content, recv_at；可选：msg_id, user_id, nickname

转换规则：
  - 只保留 user_need 非空、primary_intent 不是「纯噪声」的行（否则 content 为空或纯噪声）
  - content  = user_need 原文（观众真正说的话）
  - room_id  = 统一房间（默认 room_real_live，两场同房间才能做多场对比）
  - recv_at  = 生成在「最近 1 小时」窗口内、按出现顺序递增的 epoch 秒（让趋势图有正常分桶）
  - msg_id / user_id 保留源值；nickname = 「观众」+ user_id 后四位

输出：backup/real-data/<品类>_真实评论.csv

用法：
    .\.venv\Scripts\python.exe scripts\prepare_real_data.py
    .\.venv\Scripts\python.exe scripts\prepare_real_data.py --limit 800
"""
from __future__ import annotations

import argparse
import csv
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "评论模拟数据" / "主意图高置信度_按20种直播分类"
OUT_DIR = ROOT / "backup" / "real-data"

# 默认转换两个品类（同房间，可直接做多场对比）
DEFAULT_SOURCES = [
    ("女装", "01_女装_主意图高置信度_3059条.csv"),
    ("美妆护肤", "08_美妆护肤_主意图高置信度_3184条.csv"),
]

DEFAULT_ROOM_ID = "room_real_live"


def convert_one(
    src_name: str,
    out_path: Path,
    *,
    room_id: str,
    limit: int = 0,
    window_end: int | None = None,
    window_seconds: int = 3600,
) -> dict:
    """转换一个品类文件；返回统计信息。"""
    src = SRC_DIR / src_name
    if not src.exists():
        raise FileNotFoundError(f"源文件不存在: {src}")

    with src.open("r", encoding="utf-8-sig", newline="") as fp:
        rows = list(csv.DictReader(fp))

    picked = []
    for r in rows:
        content = (r.get("user_need") or "").strip()
        intent = (r.get("primary_intent") or "").strip()
        if not content or intent == "纯噪声":
            continue
        picked.append((r, content))
        if limit and len(picked) >= limit:
            break

    if not picked:
        raise RuntimeError(f"{src_name} 没有可转换的行（user_need 全为空？）")

    end = int(window_end if window_end is not None else time.time())
    start = end - window_seconds
    n = len(picked)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(
            fp, fieldnames=["room_id", "content", "recv_at", "msg_id", "user_id", "nickname"]
        )
        writer.writeheader()
        for i, (r, content) in enumerate(picked):
            recv_at = start + int(i * window_seconds / n)
            user_id = (r.get("user_id") or "").strip() or f"u{i + 1:04d}"
            writer.writerow({
                "room_id": room_id,
                "content": content,
                "recv_at": recv_at,
                "msg_id": (r.get("msg_id") or "").strip() or f"m-{i + 1:06d}",
                "user_id": user_id,
                "nickname": "观众" + user_id[-4:],
            })

    return {
        "source": src_name,
        "total_rows": len(rows),
        "converted": n,
        "skipped_empty_or_noise": len(rows) - n,
        "output": str(out_path),
        "window": (start, end),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="评论模拟数据 → LiveInsight 可导入 CSV")
    ap.add_argument("--limit", type=int, default=0, help="每个品类最多取多少行（0=全部）")
    ap.add_argument("--room-id", default=DEFAULT_ROOM_ID)
    ap.add_argument("--out-dir", default=str(OUT_DIR))
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir)
    print(f"源目录: {SRC_DIR}")
    print(f"输出目录: {out_dir}")
    print()

    results = []
    for label, fname in DEFAULT_SOURCES:
        out = out_dir / f"{label}_真实评论.csv"
        info = convert_one(
            fname, out, room_id=args.room_id, limit=args.limit
        )
        results.append((label, out, info))
        print(f"[{label}] {info['source']}")
        print(f"   源 {info['total_rows']} 行 → 转换 {info['converted']} 行"
              f"（跳过 {info['skipped_empty_or_noise']} 行空/噪声）")
        print(f"   → {info['output']}")

    print()
    print("完成。接下来可以用 scripts\\quick_demo_real.py 导入这两份 CSV 并跑真实模型分析。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
