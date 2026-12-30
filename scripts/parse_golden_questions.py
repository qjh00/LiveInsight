"""黄金问题集 txt → 结构化 JSON 转换器。

输入：评论模拟数据/电商直播评论黄金问题集_5品类100题.txt
输出：data/golden_questions.json

解析规则：
  1. 品类 section 以 "XX直播评论黄金问题集" 开头
  2. 问题以 "问题编号：XX-NN" 开头
  3. 答案行包含关键词匹配数 "本文件该主题关键词匹配共NNN条评论"
  4. 关键评论标注格式：NN. msg-id｜主题标签｜原文评论（含反义斜杠转义 \\）
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INPUT = ROOT / "评论模拟数据" / "电商直播评论黄金问题集_5品类100题.txt"
OUTPUT = ROOT / "data" / "golden_questions.json"


def parse_text(raw: str) -> dict:
    lines = raw.splitlines()

    categories: list[dict] = []
    cur_cat: dict | None = None
    cur_q: dict | None = None
    in_key_comments = False

    def _flush_q():
        nonlocal cur_q, in_key_comments
        if cur_q and cur_cat is not None:
            cur_cat["questions"].append(cur_q)
        cur_q = None
        in_key_comments = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue

        # --- 品类开头 ---
        m = re.match(r"^(.+?)直播评论黄金问题集$", stripped)
        if m:
            # 保存上一个品类
            _flush_q()
            if cur_cat is not None:
                categories.append(cur_cat)
            cur_cat = {"category": m.group(1), "questions": []}
            continue

        # --- 来源文件 ---
        m = re.match(r"^来源文件：(.+?\.csv)$", stripped)
        if m and cur_cat is not None:
            cur_cat["source_file"] = m.group(1)
            continue

        # --- 问题数量元信息 ---
        m = re.match(r"^题目数量：(\d+)题", stripped)
        if m and cur_cat is not None:
            cur_cat["question_count"] = int(m.group(1))
            continue

        # --- 问题编号（新问题开始）---
        m = re.match(r"^问题编号：(\S+-\d+)$", stripped)
        if m and cur_cat is not None:
            _flush_q()
            cur_q = {
                "qid": m.group(1),
                "question": "",
                "answer": "",
                "matched_count": None,
                "key_comments": [],
            }
            continue

        # --- 问题正文 ---
        m = re.match(r"^问题：(.+)$", stripped)
        if m and cur_q is not None:
            cur_q["question"] = m.group(1).strip()
            continue

        # --- 答案（可能多行 + 含关键词匹配数）---
        m = re.match(r"^答案：(.+)$", stripped)
        if m and cur_q is not None:
            ans = m.group(1).strip()
            cur_q["answer"] = ans
            cm = re.search(r"关键词匹配共(\d+)条评论", ans)
            if cm:
                cur_q["matched_count"] = int(cm.group(1))
            continue

        # --- 关键评论标注标题 ---
        m = re.match(r"^关键评论标注（(\d+)条）[：:]?$", stripped)
        if m and cur_q is not None:
            in_key_comments = True
            cur_q["key_comment_count_expected"] = int(m.group(1))
            continue

        # --- 关键评论条目 ---
        if in_key_comments and cur_q is not None:
            m = re.match(
                r"^\d+\.\s*([^｜]+)｜([^｜]+)｜(.+)$", stripped
            )
            if m:
                msg_id = m.group(1).strip()
                theme_tag = m.group(2).strip()
                content = m.group(3).strip()
                # 反转义 \\ → \
                content = content.replace("\\\\", "\\")
                cur_q["key_comments"].append({
                    "msg_id": msg_id,
                    "theme_tag": theme_tag,
                    "content": content,
                })
            continue

    # 最后一个问题 + 最后一个品类
    _flush_q()
    if cur_cat is not None:
        categories.append(cur_cat)

    return {
        "version": "2026-12-07",
        "description": "电商直播评论黄金问题集（5品类 × 20题 × 40关键评论）",
        "categories": categories,
    }


def main():
    raw = INPUT.read_text(encoding="utf-8")
    data = parse_text(raw)

    # 校验
    total_cats = len(data["categories"])
    total_qs = sum(len(c["questions"]) for c in data["categories"])
    total_kcs = sum(
        len(q["key_comments"])
        for c in data["categories"]
        for q in c["questions"]
    )

    print(f"✅ 解析完成")
    print(f"   品类数: {total_cats}")
    print(f"   总问题数: {total_qs}")
    print(f"   总关键评论标注: {total_kcs}")
    print()
    for cat in data["categories"]:
        qn = len(cat["questions"])
        kcn = sum(len(q["key_comments"]) for q in cat["questions"])
        print(f"   {cat['category']}: {qn} 题, {kcn} 条关键评论")
        # 检查每题是否都有 40 条
        short = [q["qid"] for q in cat["questions"] if len(q["key_comments"]) < 40]
        if short:
            print(f"     ⚠️ 少于 40 条: {short[:5]}...")

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n📄 输出: {OUTPUT} ({OUTPUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
