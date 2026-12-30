"""Mock Source Adapter — 读取项目内置的模拟评论 CSV，直接构造 bytes 喂给 ImportAppService。

硬编码的虚构数据：50-80 条评论，来自固定虚构 room_id `room_mock_demo`，
所有 source="mock", source_type="mock"，零磁盘/零网络依赖。

这个适配器被 DemoDataService 调用，复用 DEV-05 的 ImportAppService 全链路入库。
"""
from __future__ import annotations

import csv as csv_module
import io
import os
import random
import time
import uuid
from dataclasses import dataclass


# ==================================================================
# 模拟数据定义（硬编码在 Python 源码里，零磁盘/零网络读取）
# ==================================================================

MOCK_ROOM_ID = "room_mock_demo"
# 固定基准时间（epoch 秒，2001-09-09）：demo 加载必须用确定性时间戳，
# 否则无 msg_id 行的去重键（含时间秒桶）跨批对不上，幂等承诺变概率事件（DEV-26 T8）
MOCK_DEMO_BASE_TIME = 1_000_000_000.0
MOCK_AUTHORS = [
    ("小明", "user_a1b2c3"),
    ("小红", "user_d4e5f6"),
    ("系统播报", "user_system_0"),
    ("技术宅阿杰", "user_tech_9"),
    ("吃瓜群众", "user_watch_2"),
    ("夜猫子", "user_night_1"),
    ("早起的鸟", "user_morning_7"),
    ("第一次来的新粉", "user_new_8"),
]

# 每条: (nickname, user_id, content, time_offset_seconds_from_start, message_id_offset)
# time_offset 以 base_time 为 0 起点（base_time 通常是当前时间戳往前推 1 小时）
# message_id 留空则自动用 dedup_key 的 h: 前缀
_MOCK_COMMENTS: list[tuple[str, str, str, float, str | None]] = [
    # 开播暖场阶段
    ("系统播报", "user_system_0", "直播开始啦！欢迎来到 LiveInsight 模拟场", 0.0, "sys_open_1"),
    ("小明", "user_a1b2c3", "哈喽哈喽，大家好！", 3.0, "hi_a1b2c3_1"),
    ("小红", "user_d4e5f6", "今天讲什么主题呀", 5.0, "q_d4e5f6_1"),
    ("吃瓜群众", "user_watch_2", "前排围观", 8.0, "front_watch_1"),
    ("技术宅阿杰", "user_tech_9", "期待代码部分！", 10.0, "expect_code_1"),
    # 陆续进场
    ("夜猫子", "user_night_1", "刚下班，赶过来", 30.0, "night_arrive_1"),
    ("早起的鸟", "user_morning_7", "早上好主播", 32.0, "morning_hi_1"),
    ("第一次来的新粉", "user_new_8", "第一次来，先看看", 35.0, "new_first_1"),
    ("小明", "user_a1b2c3", "主播声音好好听", 38.0, "voice_praise_1"),
    ("小红", "user_d4e5f6", "小红来啦！", 40.0, "xhr_enter_1"),
    # 商品介绍开始（模拟女装场景）
    ("系统播报", "user_system_0", "现在讲解第一款商品：针织开衫外套", 60.0, "sys_intro_2"),
    ("吃瓜群众", "user_watch_2", "主播帮看看尺码，160 120 穿啥码？", 75.0, "size_q_watch_1"),
    ("技术宅阿杰", "user_tech_9", "面料成分是什么？会不会起球？", 78.0, "fabric_q_tech_1"),
    ("小明", "user_a1b2c3", "这个显瘦吗？梨形身材求推荐", 80.0, "fit_a1_1"),
    ("小红", "user_d4e5f6", "多少钱？有优惠券吗？", 82.0, "price_q_d4_1"),
    # 价格公布
    ("系统播报", "user_system_0", "这件针织开衫今天直播间专属价：129 元，有 20 元优惠券，到手 109 元！", 100.0, "sys_price_3"),
    ("吃瓜群众", "user_watch_2", "哇好划算啊，已经下单了！", 103.0, "ordered_watch_1"),
    ("夜猫子", "user_night_1", "链接链接！", 105.0, "link_q_night_1"),
    ("小明", "user_a1b2c3", "109 入手一件", 107.0, "ordered_a1_2"),
    ("小红", "user_d4e5f6", "券是在小黄车吗？怎么领", 110.0, "coupon_q_d4_1"),
    ("早起的鸟", "user_morning_7", "已拍已拍，坐等发货", 112.0, "ordered_morning_1"),
    ("系统播报", "user_system_0", "下单的朋友扣 1 打个卡～", 115.0, "sys_checkin_4"),
    # 纯噪声 + 低价值互动
    ("吃瓜群众", "user_watch_2", "11111", 117.0, None),
    ("小明", "user_a1b2c3", "1", 118.0, None),
    ("小红", "user_d4e5f6", "收到收到", 119.0, None),
    ("夜猫子", "user_night_1", "666", 120.0, None),
    ("技术宅阿杰", "user_tech_9", "666666", 121.0, None),
    ("吃瓜群众", "user_watch_2", "😂😂😂", 122.0, None),
    ("小明", "user_a1b2c3", "打卡", 123.0, None),
    ("小红", "user_d4e5f6", "来了来了", 124.0, None),
    # 第二波商品讲解
    ("系统播报", "user_system_0", "接下来讲解第二款：高腰阔腿牛仔裤", 150.0, "sys_intro_5"),
    ("技术宅阿杰", "user_tech_9", "身高 178 体重 140 穿多大码？", 160.0, "size_q_tech_2"),
    ("小明", "user_a1b2c3", "阔腿裤对小个子友好吗？", 162.0, "fit_a1_3"),
    ("第一次来的新粉", "user_new_8", "牛仔裤掉色吗？", 165.0, "fade_q_new_1"),
    ("小红", "user_d4e5f6", "有弹力吗？坐久了会不会勒？", 167.0, "elastic_q_d4_1"),
    # 价格公布
    ("系统播报", "user_system_0", "牛仔裤直播间价 159 元，满 200 减 30！", 180.0, "sys_price_6"),
    ("夜猫子", "user_night_1", "我买了开衫再加这个，够满减", 183.0, "plan_night_1"),
    ("吃瓜群众", "user_watch_2", "一起买划算！", 185.0, "comment_watch_2"),
    ("早起的鸟", "user_morning_7", "有没有运费险？", 187.0, "freight_q_morning_1"),
    # 异常/干扰（重复刷屏）
    ("小明", "user_a1b2c3", "666", 190.0, None),
    ("小红", "user_d4e5f6", "6666", 191.0, None),
    ("夜猫子", "user_night_1", "66666", 192.0, None),
    ("小明", "user_a1b2c3", "666", 193.0, None),  # 重复刷屏
    ("小红", "user_d4e5f6", "6666", 194.0, None),  # 重复刷屏
    ("吃瓜群众", "user_watch_2", "哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈哈", 195.0, None),  # 超长文本
    # 福袋阶段
    ("系统播报", "user_system_0", '现在抽福袋！参与方式：关注主播 + 扣"想要"！', 210.0, "sys_lottery_7"),
    ("吃瓜群众", "user_watch_2", "想要！", 212.0, None),
    ("小明", "user_a1b2c3", "想要想要！", 213.0, None),
    ("小红", "user_d4e5f6", "想要想要想要！", 214.0, None),
    ("夜猫子", "user_night_1", "冲冲冲！！！", 215.0, None),
    ("早起的鸟", "user_morning_7", "接好运！", 216.0, None),
    # 售前售后问题
    ("技术宅阿杰", "user_tech_9", "开衫和牛仔裤有现货吗？会不会预售？", 230.0, "stock_q_tech_1"),
    ("第一次来的新粉", "user_new_8", "售后保障怎么样？7 天无理由吗？", 232.0, "return_q_new_1"),
    ("小明", "user_a1b2c3", "可以开发票吗？", 234.0, "invoice_q_a1_1"),
    ("小红", "user_d4e5f6", "发货用什么快递？多久到？", 236.0, "express_q_d4_1"),
    # 临近下播
    ("系统播报", "user_system_0", "今天讲解就到这里啦，感谢大家的支持！", 250.0, "sys_close_8"),
    ("吃瓜群众", "user_watch_2", "主播辛苦啦！", 252.0, "thanks_watch_1"),
    ("夜猫子", "user_night_1", "下次直播什么时候？", 253.0, "next_live_q_night_1"),
    ("小明", "user_a1b2c3", "走了走了，下次见～", 254.0, "bye_a1_1"),
    ("小红", "user_d4e5f6", "早点休息主播！", 255.0, "care_d4_1"),
    ("第一次来的新粉", "user_new_8", "已关注，下次再来！", 256.0, "follow_new_1"),
    ("早起的鸟", "user_morning_7", "打卡下班～", 257.0, "bye_morning_1"),
    # 边界异常（短时间内集中爆发 + 同一秒多条）
    ("小明", "user_a1b2c3", "1", 260.0, None),
    ("小红", "user_d4e5f6", "1", 260.0, None),
    ("夜猫子", "user_night_1", "1", 260.0, None),
    ("吃瓜群众", "user_watch_2", "1", 260.0, None),
    ("技术宅阿杰", "user_tech_9", "1", 260.0, None),
]

# 故意安排两条完全重复（测试 dedup 功能）
_DUPLICATE_MESSAGES = [
    ("小明", "user_a1b2c3", "尺码 160 120 穿什么码？求推荐求推荐", 42.0, "dup_q_a1_1"),
    ("小明", "user_a1b2c3", "尺码 160 120 穿什么码？求推荐求推荐", 45.0, "dup_q_a1_2"),  # 同 user 同内容不同时间
]


# ==================================================================
# 公共接口
# ==================================================================

def mock_csv_bytes(base_time: float | None = None) -> tuple[bytes, float, int]:
    """生成一份合法的 CSV bytes，符合 DEV-05 导入契约。

    返回: (csv_bytes, base_time, event_count)
    - base_time: 评论时间基准（epoch 秒）；None 表示用当前时间戳往前推 300 秒
    - event_count: 包含的评论总数（含重复）

    零磁盘读取、零网络访问——所有数据是硬编码的虚构值。
    """
    if base_time is None:
        base_time = time.time() - 300  # 往前推 5 分钟，避免未来时间异常

    # 合并基础评论 + 故意重复的两条
    all_rows: list[tuple[str, str, str, float, str | None]] = list(_MOCK_COMMENTS) + list(_DUPLICATE_MESSAGES)

    buf = io.StringIO()
    w = csv_module.writer(buf, lineterminator="\n")
    w.writerow(["room_id", "content", "recv_at", "msg_id", "user_id", "nickname"])
    for nickname, user_id, content, time_offset, msg_id in all_rows:
        w.writerow([
            MOCK_ROOM_ID,
            content,
            f"{base_time + time_offset:.3f}",
            msg_id or "",
            user_id,
            nickname,
        ])

    return buf.getvalue().encode("utf-8"), base_time, len(all_rows)


def mock_metadata() -> dict:
    """返回 mock 元数据（测试断言用）。"""
    return {
        "room_id": MOCK_ROOM_ID,
        "author_count": len(MOCK_AUTHORS),
        "unique_content_count": len({r[2] for r in _MOCK_COMMENTS}),
        "duplicate_messages": len(_DUPLICATE_MESSAGES),
        "source": "mock",
        "source_type": "mock",
    }
