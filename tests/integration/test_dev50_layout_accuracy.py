# -*- coding: utf-8 -*-
"""DEV-50：录屏 OCR 版面识别可信度加固。

样本全部来自产品负责人 2026-12-29 真实录屏预览
data/uploads/video_previews/pv_b318cd54b835.json（377 条）与三张核对截图。
先红后绿；不访问外网、不调用模型。
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from httpx import Headers

from tests.conftest import make_settings


# ============================================================
# 辅助
# ============================================================

@pytest.fixture
def app_factory(tmp_path):
    from liveinsight.app import create_app

    apps = []

    def _make(sub: str = "a", **overrides):
        d = tmp_path / sub
        d.mkdir(parents=True, exist_ok=True)
        app = create_app(settings=make_settings(d, **overrides))
        apps.append(app)
        return app

    yield _make
    for app in apps:
        try:
            app.state.collector_pool.stop_all()
        except Exception:
            pass


def _headers(app) -> Headers:
    return Headers({"x-session-token": app.state.boot_token})


def _create_session(c: TestClient, app) -> str:
    r = c.post(
        "/api/v1/sessions",
        json={"name": "DEV50版面加固", "platform": "douyin"},
        headers=_headers(app),
    )
    assert r.status_code == 201, r.text[:300]
    return r.json()["session_id"]


def _make_video(path: Path, frames: int = 6, fps: int = 5, w: int = 640, h: int = 360) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), float(fps), (w, h))
    try:
        for _ in range(frames):
            writer.write(np.full((h, w, 3), 30, dtype=np.uint8))
    finally:
        writer.release()
    return path


def _dark(w: int = 960, h: int = 220) -> np.ndarray:
    return np.full((h, w, 3), 24, dtype=np.uint8)


def _paint_blue_text(img, x, y, w, h) -> None:
    """模拟抖音蓝色用户名：深色底 + 青色/蓝色高饱和细笔画（约 25% 面积）。"""
    img[y:y + h, x:x + w] = (24, 24, 24)
    for cx in range(x + 2, x + w - 1, 4):
        img[y + 3:y + h - 3, cx:cx + 2] = (255, 180, 60)


def _paint_white_text(img, x, y, w, h) -> None:
    img[y:y + h, x:x + w] = (24, 24, 24)
    for cy in range(y + 6, y + h - 4, 7):
        img[cy:cy + 2, x + 3:x + w - 3] = (238, 238, 238)


def _paint_pill(img, x, y, w, h, color=(42, 196, 255)) -> None:
    """模拟粉丝团/等级药丸：高饱和彩色底 + 白色数字笔画。"""
    img[y:y + h, x:x + w] = color
    img[y + 6:y + h - 6, x + 4:x + 9] = (245, 245, 245)
    img[y + 6:y + h - 6, x + w - 10:x + w - 5] = (245, 245, 245)


def _assemble(img, blocks):
    from liveinsight.application.video_layout import assemble_frame_comment_layout
    return assemble_frame_comment_layout(img, blocks)


def _kept_pairs(res):
    return [(c.author_name, c.content) for c in res.comments]


def _filtered_texts(res):
    return [(c.author_name, c.content, c.filter_reason) for c in res.filtered]


# ============================================================
# IT-50-01：等级数字 / 粉丝团牌牌名称加固过滤
# ============================================================

class TestDev50BadgeHardening:
    def test_IT_50_01_药丸底数字与粉丝团名在块阶段过滤(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark()
        # 真实录屏中徽章 bbox 可能偏高偏宽，旧几何判定（高<=0.86行高、窄框、左侧）会同时失效
        _paint_pill(img, 560, 58, 44, 28)   # 粉丝团名称「粉海」
        _paint_pill(img, 610, 58, 80, 28)   # 等级「13」，故意给宽 bbox
        _paint_blue_text(img, 700, 58, 90, 28)
        _paint_white_text(img, 796, 58, 110, 28)
        blocks = [
            TextBlock("粉海", 0.99, (560, 58, 44, 28)),
            TextBlock("13", 0.9956, (610, 58, 80, 28)),
            TextBlock("小元乖乖", 0.97, (700, 58, 90, 28)),
            TextBlock("粉色小镇", 0.97, (796, 58, 110, 28)),
        ]
        res = _assemble(img, blocks)
        assert _kept_pairs(res) == [("小元乖乖", "粉色小镇")]
        assert res.badge_filtered >= 2
        assert all(c.content != "13" for c in res.comments)

    def test_IT_50_01_无bbox纯数字走兜底过滤项(self):
        from liveinsight.ports.video_extractor import TextBlock

        res = _assemble(None, [TextBlock("13", 0.99, None)])
        assert res.comments == []
        assert len(res.filtered) == 1
        assert res.filtered[0].filter_reason == "suspect_badge_number"


class TestDev50GluedBadgePrefix:
    """真实录屏帧中 RapidOCR 把药丸徽章数字与用户名/正文粘成一个文本块。"""

    def test_IT_50_01b_药丸像素证据下剥离粘连的等级数字前缀(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark()
        # 同一 OCR 块「23Perleta.」：左侧 23 位于蓝紫药丸底上，右侧是青色用户名
        _paint_pill(img, 60, 60, 54, 34, color=(225, 110, 70))
        _paint_blue_text(img, 116, 60, 118, 34)
        # 第二个同排块「7全阻尼」：左侧 7 位于蓝色等级药丸上
        _paint_pill(img, 250, 60, 34, 34, color=(225, 110, 70))
        _paint_white_text(img, 286, 60, 120, 34)
        blocks = [
            TextBlock("23Perleta.", 0.97, (60, 60, 174, 34)),
            TextBlock("7全阻尼", 0.95, (250, 60, 156, 34)),
        ]
        res = _assemble(img, blocks)
        assert len(res.comments) == 1, [(c.author_name, c.content, c.filter_reason) for c in res.comments]
        c = res.comments[0]
        assert c.author_name == "Perleta."
        assert c.content == "全阻尼"
        # 原始 OCR 文本仍保留在证据行中，便于追溯
        assert any("23Perleta." in line for line in c.raw_lines)

    def test_IT_50_01b_无药丸像素证据时不剥离真实数字开头用户名(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(760, 160)
        # 只有深色气泡底 + 青色文字笔画，没有高饱和药丸底色
        _paint_blue_text(img, 60, 60, 300, 36)
        blocks = [TextBlock("3WoW：会炸孤品吗", 0.97, (60, 60, 300, 36))]
        res = _assemble(img, blocks)
        assert len(res.comments) == 1
        assert res.comments[0].author_name == "3WoW"
        assert res.comments[0].content == "会炸孤品吗"

    def test_IT_50_01b_无bbox时保守不剥离前缀(self):
        from liveinsight.ports.video_extractor import TextBlock

        res = _assemble(None, [TextBlock("2竹铃：玻璃海还有么", 0.97, None)])
        assert len(res.comments) == 1
        assert res.comments[0].author_name == "2竹铃"


# ============================================================
# IT-50-02：真实系统消息样本全部识别
# ============================================================

class TestDev50SystemMessages:
    @pytest.mark.parametrize("author,content", [
        ("潘潘", "来了"),
        ("", "来了"),
        ("", "休恋逝水来了"),
        ("", "烟漁来了"),
        ("", "瑶瑶来了"),
        ("", "Rr来了"),
        ("", "user55145654565来了"),
        ("", "不想起床。来了"),
        ("", "亲亲你脸颊兔牙印分享了直播"),
        ("", "糖酯辣板酱加入门直推"),
        ("", "发圣嘉子加入丁直播间"),
        ("", "发圣嘉于加入直播间"),
        ("", "我谁都骂不过送出粉丝团灯牌 粉丝园 X1"),
        ("", "小姜姜来辣通过分享来了"),
        ("", "张三点赞了"),
        ("", "李四赞了"),
        ("", "王五来了。"),
        ("", "赵六来啦"),
    ])
    def test_IT_50_02_真实漏网系统消息进入过滤列表(self, author, content):
        from liveinsight.application.video_layout import _classify_system_message

        reason = _classify_system_message(author, content)
        assert isinstance(reason, str) and reason, f"未识别为系统消息: {author!r} {content!r}"

    @pytest.mark.parametrize("content", [
        "山茶花阻尼纸有吗",
        "玻璃海大线圈求求",
        "是哪款",
        "德码下单",
        "其他主播都不知道春游",
        "春樱和入梦线圈还会返厂吗",
    ])
    def test_IT_50_02_正常评论不被系统规则误伤(self, content):
        from liveinsight.application.video_layout import _classify_system_message

        assert _classify_system_message("", content) is None

    def test_IT_50_02_评论尾部粘连入场小句被剥离保留正文(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(700, 120)
        blocks = [TextBlock("栗子 有玻璃海彩脆吗？来了", 0.95, (40, 40, 420, 30))]
        res = _assemble(img, blocks)
        assert len(res.comments) == 1
        assert res.filtered == []
        assert "有玻璃海彩脆吗？" in res.comments[0].content
        assert not res.comments[0].content.endswith("来了")

    def test_IT_50_02_入场句式权衡样本进入可恢复过滤(self):
        """已知权衡：「主播来了」无法与入场消息区分，按产品决策进过滤折叠区而非删除。"""
        from liveinsight.application.video_layout import _classify_system_message

        assert _classify_system_message("", "主播来了") == "entry_message"


# ============================================================
# IT-50-03：块级用户名角色 + 孤儿行配对
# ============================================================

class TestDev50AuthorAssociation:
    def test_IT_50_03_孤儿用户名与来了配对后按入场过滤(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(400, 140)
        _paint_blue_text(img, 40, 40, 70, 28)
        _paint_white_text(img, 40, 74, 60, 28)
        blocks = [
            TextBlock("潘潘", 0.99, (40, 40, 70, 28)),
            TextBlock("来了", 0.99, (40, 74, 60, 28)),
        ]
        res = _assemble(img, blocks)
        assert res.comments == []
        assert len(res.filtered) == 1
        f = res.filtered[0]
        assert (f.author_name, f.content) == ("潘潘", "来了")
        assert f.filter_reason == "entry_message"
        assert f.author_source == "orphan_pair"

    def test_IT_50_03_孤儿用户名与真实正文配对成一条(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(500, 140)
        _paint_blue_text(img, 40, 40, 120, 28)
        _paint_white_text(img, 40, 74, 240, 28)
        blocks = [
            TextBlock("甜瓜大王", 1.0, (40, 40, 120, 28)),
            TextBlock("玻璃海大线圈求求", 0.99, (40, 74, 240, 28)),
        ]
        res = _assemble(img, blocks)
        assert _kept_pairs(res) == [("甜瓜大王", "玻璃海大线圈求求")]
        assert res.filtered == []
        assert res.comments[0].author_source == "orphan_pair"

    def test_IT_50_03_孤立用户名行进入过滤而不是冒充评论(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(300, 100)
        _paint_blue_text(img, 40, 40, 120, 28)
        res = _assemble(img, [TextBlock("甜瓜大王", 1.0, (40, 40, 120, 28))])
        assert res.comments == []
        assert len(res.filtered) == 1
        assert res.filtered[0].filter_reason == "username_only_fragment"

    def test_IT_50_03_同行分离的蓝色用户名块直接定作者(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(500, 110)
        _paint_blue_text(img, 40, 40, 34, 28)
        _paint_white_text(img, 80, 40, 260, 28)
        blocks = [
            TextBlock("绘", 0.98, (40, 40, 34, 28)),
            TextBlock("小俊哥有玻璃海彩脆嘛", 0.98, (80, 40, 260, 28)),
        ]
        res = _assemble(img, blocks)
        assert _kept_pairs(res) == [("绘", "小俊哥有玻璃海彩脆嘛")]
        assert res.comments[0].author_source == "block_color"

    def test_IT_50_03_配对不跨越新评论的彩色用户名行(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(600, 180)
        _paint_blue_text(img, 40, 30, 90, 28)    # 孤儿用户名
        _paint_blue_text(img, 40, 90, 90, 28)    # 下一条评论的用户名（同行带正文）
        _paint_white_text(img, 136, 90, 200, 28)
        blocks = [
            TextBlock("潘潘", 0.99, (40, 30, 90, 28)),
            TextBlock("爱吃白灼菜", 0.97, (40, 90, 90, 28)),
            TextBlock("山茶花阻尼纸有吗", 0.97, (136, 90, 200, 28)),
        ]
        res = _assemble(img, blocks)
        # 潘潘没有可配对的正文 → 用户名片段过滤；第二条正常成评论
        assert _kept_pairs(res) == [("爱吃白灼菜", "山茶花阻尼纸有吗")]
        assert any(f.filter_reason == "username_only_fragment" and f.author_name == "潘潘"
                   for f in res.filtered)


# ============================================================
# IT-50-03b：真实回放第二轮残留（空冒号残片 / 前导冒号 / 关注消息）
# 证据：backup/dev-50/replay_result_tight.json #17 #53 #263 #306
# ============================================================

class TestDev50ResidualFragments:
    def test_IT_50_03b_只有用户名加冒号的空残片进入可恢复过滤(self):
        """真实帧 #53：OCR 只识别出「Caroline.：」，冒号后正文丢失。

        旧行为：_split_by_colon 因正文为空返回 None，整条以无作者评论进主列表。
        新行为：作为 username_only_fragment 进折叠区，避免污染评价；用户可恢复。
        """
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(500, 100)
        res = _assemble(img, [TextBlock("Caroline.：", 0.95, (127, 39, 200, 40))])
        assert res.comments == []
        assert len(res.filtered) == 1
        f = res.filtered[0]
        assert f.filter_reason == "username_only_fragment"
        assert f.author_name == "Caroline."
        assert f.content == ""

    def test_IT_50_03b_无作者正文残留前导冒号被清理(self):
        """真实帧 #17：「：玻璃海大线圈求求」应显示为干净正文 + 未识别用户。"""
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(500, 100)
        res = _assemble(img, [TextBlock("：玻璃海大线圈求求", 0.95, (60, 40, 320, 36))])
        assert len(res.comments) == 1
        c = res.comments[0]
        assert c.author_name == ""
        assert c.content == "玻璃海大线圈求求"
        assert not c.content.startswith(("：", ":"))

    def test_IT_50_03b_无bbox回退路径同样清理前导冒号(self):
        from liveinsight.ports.video_extractor import TextBlock

        res = _assemble(None, [TextBlock("：玻璃海大线圈求求", 0.95, None)])
        assert len(res.comments) == 1
        assert res.comments[0].content == "玻璃海大线圈求求"

    def test_IT_50_03b_彩色孤儿关注消息标记为follow而非用户名残片(self):
        """真实帧 #263/#306：蓝色用户名块「关注了主播」「圆周绿关注了主播」。

        旧行为：孤儿用户名分支先于系统消息分类，原因码被错标成 username_only_fragment。
        新行为：折叠区展示中文「关注消息」原因。
        """
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(500, 100)
        _paint_blue_text(img, 40, 40, 220, 28)
        res = _assemble(img, [TextBlock("圆周绿关注了主播", 0.97, (40, 40, 220, 28))])
        assert res.comments == []
        assert len(res.filtered) == 1
        assert res.filtered[0].filter_reason == "follow_message"

    @pytest.mark.parametrize("text", [
        "关注了主播",
        "圆周绿关注了主播",
        "夏夏xiaxia关注了主播",
        "关注了王播",  # 真实 OCR 错别字（主播→王播），t=6.0s 诊断帧证据
    ])
    def test_IT_50_03b_关注类句式分类器覆盖真实变体(self, text):
        from liveinsight.application.video_layout import _classify_system_message

        assert _classify_system_message("", text) == "follow_message"

    def test_IT_50_03b_含关注了主播子串的真实提问不被误伤(self):
        """防止 end-anchor 收紧前的子串匹配误杀正常提问。"""
        from liveinsight.application.video_layout import _classify_system_message

        assert _classify_system_message("张三", "关注了主播在哪里看回放") is None


# ============================================================
# IT-50-03d：整行彩色入场消息被颜色切分误拆后的整行复查
# 真实证据：backup/dev-50/replay_result_tight.json #52/#85/#144/#218/#229/#239 等
# 「Echo来了」「ohyeah来了」整行是蓝色系统入场消息，颜色比例切分从名字中间
# 切成 Ech+o来了，带残片作者的分类绕开了仅无作者时执行的后缀句式判定。
# ============================================================

class TestDev50ColorSplitWholeRecheck:
    @pytest.mark.parametrize("text", [
        "Rr来了",
        "把全世界种满荒菜+来了",
        "xixilouts来了",
        "itszen_来了",
        "Cucky.拾安来了",
        "Zora·Dawn来了",
        "2020来了",
        "Echo来了",
        "（见过河堤版）来了",
        "何而来了",
        "Fatalism来了",
        "peaceary来了",
        "ASDFG来了",
        "ohyeah来了",
        "ShhwindU来了",
    ])
    def test_IT_50_03d_被误拆的真实入场整行复查为entry(self, text):
        from liveinsight.application.video_layout import classify_color_split_whole

        assert classify_color_split_whole(text) == "entry_message"

    @pytest.mark.parametrize("text", [
        "这个面料怎么样",
        "3盒还有吗",
        "玻璃海大线圈求求",
        "主播讲解得很清楚",
    ])
    def test_IT_50_03d_正常评论整行复查不误伤(self, text):
        from liveinsight.application.video_layout import classify_color_split_whole

        assert classify_color_split_whole(text) is None

    def test_IT_50_03d_含冒号强证据的文本不走整行复查(self):
        from liveinsight.application.video_layout import classify_color_split_whole

        # 冒号是作者/正文强分隔证据，即使尾部是「来了」也留给 colon 路径，
        # 避免覆盖「张三：有玻璃海彩脆吗？来了」这类已由句读剥离处理的真实评论
        assert classify_color_split_whole("张三：春天来了") is None

    def test_IT_50_03d_assemble整行蓝色Echo来了进入过滤区(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(500, 100)
        _paint_blue_text(img, 40, 40, 200, 36)
        res = _assemble(img, [TextBlock("Echo来了", 0.96, (40, 40, 200, 36))])
        assert res.comments == []
        assert len(res.filtered) == 1
        assert res.filtered[0].filter_reason == "entry_message"
        assert "Echo来了" in " ".join(res.filtered[0].raw_lines)


# ============================================================
# IT-50-03c：跨帧共识识别冒号后 OCR 幽灵数字
# 真实证据：backup/dev-50/replay_result_tight.json #31/#33
# 同一条评论在 t=5.002 为「Perleta.：全阻尼」(conf .947)，
# t=6.002 被 RapidOCR 误识为「Perleta.:7全阻尼」(conf .868)，
# 放大裁剪图确认画面中不存在数字 7（frames/dirty_block_zoom.png）。
# 本地文本/像素规则无法区分幽灵数字与真实数量词（如「3盒还有吗」），
# 因此用相邻帧同作者去数字版本做共识，命中后降级到可恢复过滤区而非删除。
# ============================================================

class TestDev50GluedDigitConsensus:
    def test_IT_50_03c_相邻帧高置信干净版本存在时标记幽灵数字(self):
        from liveinsight.application.video_import import flag_ocr_digit_variants

        entries = [
            {"author_name": "Perleta.", "content": "全阻尼",
             "ts": 100.0, "timestamp_sec": 5.002, "confidence": 0.9473},
            {"author_name": "Perleta.", "content": "7全阻尼",
             "ts": 101.0, "timestamp_sec": 6.002, "confidence": 0.8678},
        ]
        flags = flag_ocr_digit_variants(entries)
        assert flags == {1}

    def test_IT_50_03c_幽灵条目置信度更高时不降级(self):
        from liveinsight.application.video_import import flag_ocr_digit_variants

        entries = [
            {"author_name": "Perleta.", "content": "全阻尼",
             "ts": 100.0, "confidence": 0.80},
            {"author_name": "Perleta.", "content": "7全阻尼",
             "ts": 101.0, "confidence": 0.95},
        ]
        assert flag_ocr_digit_variants(entries) == set()

    def test_IT_50_03c_无相邻干净版本的真实数量评论不标记(self):
        from liveinsight.application.video_import import flag_ocr_digit_variants

        entries = [
            {"author_name": "张三", "content": "3盒还有吗",
             "ts": 100.0, "confidence": 0.96},
        ]
        assert flag_ocr_digit_variants(entries) == set()

    def test_IT_50_03c_作者不同或时间窗超出不标记(self):
        from liveinsight.application.video_import import flag_ocr_digit_variants

        entries = [
            {"author_name": "李四", "content": "全阻尼",
             "ts": 100.0, "confidence": 0.97},
            {"author_name": "Perleta.", "content": "7全阻尼",
             "ts": 100.0, "confidence": 0.86},
            {"author_name": "Perleta.", "content": "玻璃海",
             "ts": 80.0, "confidence": 0.97},
            {"author_name": "Perleta.", "content": "7玻璃海",
             "ts": 100.0, "confidence": 0.86},
        ]
        assert flag_ocr_digit_variants(entries) == set()

    def test_IT_50_03c_预览链路降级条目进入折叠区且可恢复导入(
        self, app_factory, tmp_path, monkeypatch
    ):
        from liveinsight.adapters.db.repositories import SqlCommentRepository
        from liveinsight.api import routes_video_import as rv
        from liveinsight.ports.video_extractor import TextBlock

        class _AlternatingOCR:
            """模拟真实抽帧：干净帧与幽灵数字帧交替出现。"""

            def __init__(self):
                self.calls = 0

            def detect(self, frame):
                self.calls += 1
                if self.calls % 2 == 1:
                    return [TextBlock("Perleta.：全阻尼", 0.95, (123, 20, 320, 37))]
                return [TextBlock("Perleta.:7全阻尼", 0.87, (123, 20, 340, 37))]

        app = app_factory("route_dev50_digit")
        c = TestClient(app)
        sid = _create_session(c, app)
        video = _make_video(tmp_path / "dev50digit.mp4", frames=30, fps=10)
        monkeypatch.setattr(rv, "_make_ocr_adapter", lambda: _AlternatingOCR(), raising=False)

        r = c.post(
            f"/s/{sid}/video-import/preview",
            files={"video": ("dev50digit.mp4", video.read_bytes(), "video/mp4")},
            data={"start_time": "1000", "target_fps": "2"},
            headers=_headers(app),
        )
        assert r.status_code == 200, r.text[:600]
        data = r.json()
        assert data["kept_count"] == 1
        assert data["filtered_item_count"] == 1
        dirty = data["items"][1]
        assert dirty["filtered"] is True
        assert dirty["filter_reason"] == "ocr_digit_artifact"
        assert dirty["author_name"] == "Perleta."
        assert dirty["content"] == "7全阻尼"

        # 用户可手动勾选恢复该条目
        r2 = c.post(
            f"/s/{sid}/video-import/confirm",
            json={"preview_id": data["preview_id"], "selected_indices": [0, 1]},
            headers=_headers(app),
        )
        assert r2.status_code == 200, r2.text[:500]
        rows = SqlCommentRepository(app.state.engine).fetch_range(sid, None, None)
        contents = {row["content"] for row in rows}
        assert "全阻尼" in contents and "7全阻尼" in contents


# ============================================================
# IT-50-04：路由预览字段 / 过滤项恢复 / 诊断证据
# ============================================================

class TestDev50RouteAndRecovery:
    def test_IT_50_04_预览含占位作者_过滤项_诊断帧_可恢复导入(
        self, app_factory, tmp_path, monkeypatch
    ):
        from liveinsight.adapters.db.repositories import SqlCommentRepository
        from liveinsight.api import routes_video_import as rv
        from liveinsight.ports.video_extractor import TextBlock

        class _MixedOCR:
            def detect(self, frame):
                return [
                    TextBlock("休恋逝水来了", 0.95, (40, 40, 220, 30)),
                    TextBlock("是哪款", 0.95, (40, 90, 120, 30)),
                ]

        app = app_factory("route_dev50")
        c = TestClient(app)
        sid = _create_session(c, app)
        video = _make_video(tmp_path / "dev50.mp4")
        monkeypatch.setattr(rv, "_make_ocr_adapter", lambda: _MixedOCR(), raising=False)

        r = c.post(
            f"/s/{sid}/video-import/preview",
            files={"video": ("dev50.mp4", video.read_bytes(), "video/mp4")},
            data={
                "start_time": "1000", "region_x": "0", "region_y": "0",
                "region_w": "320", "region_h": "120", "target_fps": "2",
            },
            headers=_headers(app),
        )
        assert r.status_code == 200, r.text[:600]
        data = r.json()
        assert data["code"] == "OK"
        assert data["kept_count"] == 1
        assert data["filtered_item_count"] == 1
        assert data["candidate_count"] == 1

        by_content = {it["content"]: it for it in data["items"]}
        normal = by_content["是哪款"]
        assert normal["filtered"] is False
        assert normal["author_name"] == ""
        assert normal["author_display"] == "未识别用户"
        assert normal["bbox"] == [40, 90, 120, 30]
        assert normal["raw_lines"]

        sys_item = by_content["休恋逝水来了"]
        assert sys_item["filtered"] is True
        assert sys_item["filter_reason"] == "entry_message"
        assert sys_item["index"] == 1  # 正常项在前，过滤项在尾部

        # 预览 JSON 落盘含 debug_frames 原始证据，但 HTTP 响应不携带
        assert "debug_frames" not in data
        preview_files = list((Path(app.state.settings.data_dir) / "uploads"
                              / "video_previews").glob("pv_*.json"))
        assert len(preview_files) == 1
        import json
        saved = json.loads(preview_files[0].read_text(encoding="utf-8"))
        assert saved["debug_frames"]
        first = saved["debug_frames"][0]
        assert {"t", "crop_w", "crop_h", "blocks"} <= set(first.keys())
        assert first["blocks"] and {"text", "confidence", "bbox"} <= set(first["blocks"][0].keys())

        # 默认口径：只导入正常项
        r2 = c.post(
            f"/s/{sid}/video-import/confirm",
            json={"preview_id": data["preview_id"], "selected_indices": [0]},
            headers=_headers(app),
        )
        assert r2.status_code == 200, r2.text[:500]
        repo = SqlCommentRepository(app.state.engine)
        rows = repo.fetch_range(sid, None, None)
        assert len(rows) == 1
        assert rows[0]["content"] == "是哪款"
        assert rows[0]["author_name"] == "video_extract"

    def test_IT_50_04_勾选恢复过滤项可一并导入(self, app_factory, tmp_path, monkeypatch):
        from liveinsight.adapters.db.repositories import SqlCommentRepository
        from liveinsight.api import routes_video_import as rv
        from liveinsight.ports.video_extractor import TextBlock

        class _SysOCR:
            def detect(self, frame):
                return [TextBlock("亲亲你脸颊兔牙印分享了直播", 0.95, (40, 40, 360, 30))]

        app = app_factory("route_dev50_recover")
        c = TestClient(app)
        sid = _create_session(c, app)
        video = _make_video(tmp_path / "dev50r.mp4")
        monkeypatch.setattr(rv, "_make_ocr_adapter", lambda: _SysOCR(), raising=False)

        r = c.post(
            f"/s/{sid}/video-import/preview",
            files={"video": ("dev50r.mp4", video.read_bytes(), "video/mp4")},
            data={"start_time": "1000", "target_fps": "2"},
            headers=_headers(app),
        )
        data = r.json()
        assert data["kept_count"] == 0
        assert data["filtered_item_count"] == 1
        assert data["items"][0]["filtered"] is True

        r2 = c.post(
            f"/s/{sid}/video-import/confirm",
            json={"preview_id": data["preview_id"], "selected_indices": [0]},
            headers=_headers(app),
        )
        assert r2.status_code == 200, r2.text[:500]
        rows = SqlCommentRepository(app.state.engine).fetch_range(sid, None, None)
        assert len(rows) == 1
        assert "分享了直播" in rows[0]["content"]


# ============================================================
# IT-50-05：页面占位 chip 与过滤折叠区
# ============================================================

class TestDev50PageUi:
    def test_IT_50_05_页面含统一占位与过滤恢复区元素(self, app_factory):
        app = app_factory("page_dev50")
        c = TestClient(app)
        sid = _create_session(c, app)
        html = c.get(f"/s/{sid}/video-import").text
        assert "未识别用户" in html
        assert "preview-author-unknown" in html
        assert "filtered-list" in html
        assert "filtered-panel" in html
        assert "toggleAllFiltered" in html
        # DEV-49 既有文案与无手动合并/拆分约束保持
        assert "过滤等级数字/界面/系统提示" in html
        assert "合并到上一条" not in html
        assert "拆成两条" not in html


# ============================================================
# IT-50-10：彩色孤儿块中的真实评价保护 + 大间隙前导冒号同行配对
# 真实证据：backup/dev-50/audit_orphans.py 对 replay_result_tight.json
# 全部 30 条 username_only_fragment 的审计，以及 probe_orphan_long2.py
# 的帧级像素/bbox 取证（t=2.01/32.01/50.02/68.02/90.03）。
# 问题：正文块被 _block_style 误判为 colored_text，或用户名块与带前导冒号
# 的正文块水平间隙超过 _same_row 阈值而拆行，导致完整评价落入默认不勾选的
# 折叠区、用户名丢失。口径：疑似正文的孤儿块升级为 author="" 主列表项
# （前端统一显示「未识别用户」），短昵称/残片/匿名模板仍留在可恢复折叠区。
# ============================================================

class TestDev50OrphanContentProtection:
    @pytest.mark.parametrize("text", [
        "玻璃海还有吗",            # t=90.03 真实提问（疑问助词）
        "套！我拿大平层跟你换嘿嘿嘿",  # t=32.51 真实评价（成句感叹标点）
        "大本十周计划棒棒糖组一个嘛",  # t=29.51（疑问/语气词）
        "春樱和入梦线圈还会返厂吗",    # t=10.003
        "其他主播都不知道春游",       # t=3.001（10 字中文整句）
        "两本新款草地薄脆",          # t=32.01 顶部裁切残留的无作者正文
        "红灯笼+彩脆+48k格子100g",   # t=68.02 商品规格串
        "薄脆+新款薄脆",            # t=90.03/68.02 商品短语
        "砖+秘密花园的奶砖和车线本",   # t=33.51
        "贸本粉鸽和燕子，粉鸽和燕子，粉鸽和燕子，粉合",  # t=94.03 重复长句
    ])
    def test_IT_50_10_正文特征孤儿块被识别为内容而非用户名(self, text):
        from liveinsight.application.video_layout import orphan_text_content_signal

        assert orphan_text_content_signal(text) is not None

    @pytest.mark.parametrize("text", [
        "甜瓜大王",        # 4 字蓝色用户名（t=2.01 帧）
        "玻璃海",          # 3 字 pill 彩色标签块（t=50.02）
        "一口大啵啵",      # 5 字昵称/商品歧义短词（t=68.02 同时是用户名）
        "思维笔记",        # 4 字短词
        "mimosa",         # 纯英文用户名（t=90.03）
        "Caroline.",      # 带点英文用户名
        "+",              # OCR 碎片
        "本",             # 单字残片
        "致***下单1号商品",  # 电商匿名/订单模板，不得当普通评价升级
    ])
    def test_IT_50_10_短昵称残片匿名模板不被识别为正文(self, text):
        from liveinsight.application.video_layout import orphan_text_content_signal

        assert orphan_text_content_signal(text) is None

    def test_IT_50_10_疑问长句孤儿块升级为无作者主列表评论(self):
        """真实帧 t=90.03：「玻璃海还有吗」整块被误判 colored，旧逻辑折叠。"""
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(700, 120)
        _paint_blue_text(img, 122, 40, 245, 37)
        res = _assemble(img, [TextBlock("玻璃海还有吗", 0.991, (122, 40, 245, 37))])
        assert len(res.comments) == 1
        c = res.comments[0]
        assert c.author_name == ""
        assert c.content == "玻璃海还有吗"
        assert c.author_source == "orphan_content"
        assert res.filtered == []

    def test_IT_50_10_感叹长句孤儿块升级且不伪造作者(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(800, 110)
        _paint_blue_text(img, 22, 30, 696, 41)
        res = _assemble(img, [TextBlock("套！我拿大平层跟你换嘿嘿嘿", 0.99, (22, 30, 696, 41))])
        assert len(res.comments) == 1
        assert res.comments[0].author_name == ""
        assert res.comments[0].content == "套！我拿大平层跟你换嘿嘿嘿"
        assert res.filtered == []

    def test_IT_50_10_商品规格孤儿块升级(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(700, 110)
        _paint_blue_text(img, 21, 29, 553, 42)
        res = _assemble(img, [TextBlock("红灯笼+彩脆+48k格子100g", 0.978, (21, 29, 553, 42))])
        assert len(res.comments) == 1
        assert res.comments[0].author_name == ""
        assert "48k格子100g" in res.comments[0].content
        assert res.filtered == []

    def test_IT_50_10_短蓝色用户名仍进入可恢复折叠区(self):
        """防止长句保护把「甜瓜大王」这类短昵称灌进评价主列表。"""
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(300, 100)
        _paint_blue_text(img, 129, 40, 164, 40)
        res = _assemble(img, [TextBlock("甜瓜大王", 0.998, (129, 40, 164, 40))])
        assert res.comments == []
        assert len(res.filtered) == 1
        assert res.filtered[0].filter_reason == "username_only_fragment"
        assert res.filtered[0].author_name == "甜瓜大王"

    def test_IT_50_10_匿名订单模板仍折叠不升级(self):
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(500, 100)
        _paint_blue_text(img, 40, 40, 260, 36)
        res = _assemble(img, [TextBlock("致***下单1号商品", 0.9, (40, 40, 260, 36))])
        assert res.comments == []
        assert len(res.filtered) == 1
        assert res.filtered[0].filter_reason == "username_only_fragment"


class TestDev50ColonLedBlockPairing:
    def test_IT_50_10_大间隙前导冒号正文仍与左侧蓝色用户名配对(self):
        """真实帧 t=2.01：甜瓜大王(129,313,164x40) 与「：玻璃海大线圈求求」
        (354,316,368x35) 垂直同排、水平间隙 61px，超过 _same_row 的
        body_h*1.05(~40px) 被拆行。块首冒号是作者/正文关系的确定性证据。
        """
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(760, 120)
        _paint_blue_text(img, 129, 40, 164, 40)
        _paint_white_text(img, 354, 43, 300, 36)
        blocks = [
            TextBlock("甜瓜大王", 0.998, (129, 40, 164, 40)),
            TextBlock("：玻璃海大线圈求求", 0.989, (354, 43, 300, 36)),
        ]
        res = _assemble(img, blocks)
        assert len(res.comments) == 1
        c = res.comments[0]
        assert c.author_name == "甜瓜大王"
        assert c.content == "玻璃海大线圈求求"
        assert not c.content.startswith(("：", ":"))
        assert res.filtered == []

    def test_IT_50_10_前导冒号块不跨越超大水平间隙合并(self):
        """反例：间隙超过宽松上限（约 240px / 6 倍行高）时不强行配对，
        避免把选区右侧水印/商品卡的冒号片段与左侧用户名错误粘连。"""
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(700, 120)
        _paint_blue_text(img, 40, 40, 80, 36)
        _paint_white_text(img, 430, 42, 220, 34)
        blocks = [
            TextBlock("甜瓜大王", 0.99, (40, 40, 80, 36)),
            TextBlock("：远处的正文内容", 0.98, (430, 42, 220, 34)),
        ]
        res = _assemble(img, blocks)
        # 左侧短用户名仍折叠；右侧冒号正文以无作者形式保留，但二者不配对
        assert not any(c.author_name == "甜瓜大王" for c in res.comments)
        assert any(c.content == "远处的正文内容" and c.author_name == "" for c in res.comments)
        assert any(f.author_name == "甜瓜大王" for f in res.filtered)


# ============================================================
# IT-50-11：color_ratio 假作者切分守卫
# 真实证据：backup/dev-50/audit_color_split.py 对 replay_result_r5010.json
# 全部 33 条 kept color_ratio 条目的逐条审计。像素前缀判定在「整行正文被同色
# 渲染 / OCR 块内无空格」时，会按字符比例把整句硬切成假作者，例如
# 「今天有新阻尼吗」-> 今/天有新阻尼吗、「发货吗」-> 发/货吗、
# 「Moonlight山茶花还有吗」-> Moonlig/ht...。这正是产品负责人复测反馈的
# 「有些评价有用户名、有些没有」的深层来源。
# 口径：切分缺少强用户名证据，且（整行/作者段命中正文特征 | 硬切切断连续
# ASCII 词 | 单字作者硬切）时拒绝颜色切分，降级为 author="" 的完整正文
# （前端统一显示「未识别用户」），不伪造用户名、不丢失评论；冒号/空格边界、
# 完整 ASCII 句柄等可信切分必须保留，不得为迎合现状弱化断言。
# ============================================================

class TestDev50ColorRatioFalseAuthorGuard:
    @pytest.mark.parametrize(("author", "content", "full", "hard_cut"), [
        # 以下 13 组全部来自 r5010 真实回放的 color_ratio 条目（#52/#234/#217/
        # #90/#70/#120/#122/#231/#89/#30/#101/#170/#143）
        ("今", "天有新阻尼吗", "今天有新阻尼吗", True),
        ("发", "货吗", "发货吗", True),
        ("玻璃海还", "有吗", "玻璃海还有吗", True),
        ("大本十周", "计划棒棒糖组一个嘛", "大本十周计划棒棒糖组一个嘛", True),
        ("红灯笼+彩脆+48k格子100", "g）可不可以组？",
         "红灯笼+彩脆+48k格子100g）可不可以组？", True),
        ("左边一", "棵树有粉花的那个", "左边一棵树有粉花的那个", True),
        ("红灯笼+68粉豹纹+绿", "色白花薄脆", "红灯笼+68粉豹纹+绿色白花薄脆", True),
        ("Moonlig", "ht山茶花还有吗", "Moonlight山茶花还有吗", True),
        ("geige", "i可以豹纹a4", "geigei可以豹纹a4", True),
        ("具", "他王播都不知道春游", "具他王播都不知道春游", True),
        ("玻璃海大", "我圈水水", "玻璃海大我圈水水", True),
        ("两本新款草地薄脆十", "粉蓝条纹思维笔记给我来",
         "两本新款草地薄脆十粉蓝条纹思维笔记给我来", True),
        # #143：空格被像素比例误选为切分点，但作者段本身就是商品规格长句
        ("砖+秘密花园的奶砖和车线本", "QQQ", "砖+秘密花园的奶砖和车线本 QQQ", False),
        # r5011 帧级复核的 3 条极短残片（backup/dev-50/frames/tiny_*.png）：
        # 商品卡背景大字 / 礼物特效浮层 / 表情拆碎的评论残片，颜色切分均不可信
        ("杨码机", "瓶", "杨码机瓶", True),
        ("哈哦", "尚", "哈哦尚", True),
        ("鸟", "有", "鸟有", True),
    ])
    def test_IT_50_11_真实假作者切分被拒绝(self, author, content, full, hard_cut):
        from liveinsight.application.video_layout import color_ratio_split_guard

        reason = color_ratio_split_guard(
            author, content, full, hard_cut=hard_cut
        )
        assert reason, f"应当拒绝假作者切分 {author!r}/{content!r}"

    @pytest.mark.parametrize(("author", "content", "full", "hard_cut"), [
        # #0：短中文昵称 + 间隔号商品短语，整行无正文句式信号
        ("阿玩玩", "·新款薄脆", "阿玩玩·新款薄脆", True),
        # #95：冒号是确定性边界，ASCII 句柄完整（前导冒号在调用处清理）
        ("Zer0.33", "（红灯笼+彩脆", "：Zer0.33：（红灯笼+彩脆", False),
        # 空格 + 常见中文昵称/正文
        ("小元乖乖", "粉色小镇", "小元乖乖 粉色小镇", False),
        # 硬切但 ASCII 句柄边界完整，后接中文提问：像素切分仍可信
        ("Moonlight", "山茶花还有吗", "Moonlight山茶花还有吗", True),
        # 即使整句很短，只要存在空格分隔边界（hard_cut=False）就保留像素+空格互证
        ("小元", "好", "小元 好", False),
    ])
    def test_IT_50_11_可信颜色切分保留(self, author, content, full, hard_cut):
        from liveinsight.application.video_layout import color_ratio_split_guard

        assert color_ratio_split_guard(
            author, content, full, hard_cut=hard_cut
        ) is None

    def test_IT_50_11_混合像素块整句提问端到端不产生假作者(self):
        """同一 OCR 块内左青右白：旧逻辑按 ratio 硬切成 今/天有新阻尼吗。"""
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(700, 120)
        _paint_blue_text(img, 42, 40, 148, 40)
        _paint_white_text(img, 214, 40, 222, 40)
        res = _assemble(img, [TextBlock("今天有新阻尼吗", 0.99, (40, 40, 400, 40))])
        assert len(res.comments) == 1, [
            (c.author_name, c.content, c.author_source) for c in res.comments
        ]
        c = res.comments[0]
        assert c.author_name == ""
        assert c.content == "今天有新阻尼吗"
        assert c.author_source == "color_ratio_rejected"
        assert res.filtered == []

    def test_IT_50_11_空格边界加ASCII句柄端到端保留作者(self):
        """反例保护：像素边界与空格互证、ASCII 句柄完整时不得降级为未识别用户。"""
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark(700, 120)
        _paint_blue_text(img, 42, 40, 148, 40)
        _paint_white_text(img, 214, 40, 222, 40)
        res = _assemble(img, [
            TextBlock("Zer0.33 红灯笼+彩脆", 0.99, (40, 40, 400, 40))
        ])
        assert len(res.comments) == 1, [
            (c.author_name, c.content, c.author_source) for c in res.comments
        ]
        c = res.comments[0]
        assert c.author_name == "Zer0.33"
        assert "红灯笼+彩脆" in c.content
        assert c.author_source == "color_ratio"
