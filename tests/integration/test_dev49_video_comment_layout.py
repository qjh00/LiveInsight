"""DEV-49：录屏评论提取版面整理（过滤徽章/用户名分离/多行合并/颜色辅助）。

先红后绿；不访问外网。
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
# 公共辅助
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
        json={"name": "DEV49版面整理", "platform": "douyin"},
        headers=_headers(app),
    )
    assert r.status_code == 201, r.text[:300]
    return r.json()["session_id"]


def _make_video(path: Path, frames: int = 6, fps: int = 5, w: int = 640, h: int = 360) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), float(fps), (w, h))
    try:
        for i in range(frames):
            img = np.full((h, w, 3), 30, dtype=np.uint8)
            cv2.rectangle(img, (10, 15), (320, 200), (80, 80, 80), -1)
            writer.write(img)
    finally:
        writer.release()
    return path


def _dark_image(w: int = 640, h: int = 360) -> np.ndarray:
    return np.full((h, w, 3), 24, dtype=np.uint8)


# ============================================================
# IT-49-01：等级徽章数字过滤
# ============================================================

class TestDev49BadgeFilter:
    def test_IT_49_01_纯数字小框等级徽章被过滤(self):
        from liveinsight.application.video_layout import assemble_frame_comment_layout
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark_image()
        blocks = [
            TextBlock("8", 0.99, (20, 96, 18, 18)),
            TextBlock("阿琉琉: 新款薄脆", 0.95, (44, 90, 200, 34)),
            TextBlock("13", 0.99, (20, 150, 24, 18)),
            TextBlock("5", 0.99, (50, 150, 24, 18)),
            TextBlock("犯困的呆大王：小俊欧巴", 0.95, (82, 144, 190, 34)),
        ]
        res = assemble_frame_comment_layout(img, blocks)
        texts = [(c.author_name, c.content) for c in res.comments]
        assert texts == [
            ("阿琉琉", "新款薄脆"),
            ("犯困的呆大王", "小俊欧巴"),
        ]
        assert res.badge_filtered >= 3
        assert all("13" not in c.content and c.content != "5" for c in res.comments)


# ============================================================
# IT-49-02：用户名单独块与正文同行合并
# ============================================================

class TestDev49UsernameSplit:
    def test_IT_49_02_用户名冒号正文分块合并后拆字段(self):
        from liveinsight.application.video_layout import assemble_frame_comment_layout
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark_image()
        blocks = [
            TextBlock("8", 0.99, (10, 96, 16, 16)),
            TextBlock("阿琉琉", 0.96, (40, 90, 80, 32)),
            TextBlock(":", 0.99, (122, 90, 10, 32)),
            TextBlock("新款薄脆", 0.95, (136, 90, 110, 32)),
        ]
        res = assemble_frame_comment_layout(img, blocks)
        assert len(res.comments) == 1
        c = res.comments[0]
        assert c.author_name == "阿琉琉"
        assert c.content == "新款薄脆"
        assert c.content != "阿琉琉"
        assert res.badge_filtered == 1

    def test_IT_49_02_颜色辅助拆分粘连用户名(self):
        from liveinsight.application.video_layout import assemble_frame_comment_layout
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark_image(500, 120)
        # 左侧青色文字区域（模拟抖音用户名），右侧白色文字区域（正文）
        img[25:65, 30:130] = (255, 220, 80)    # BGR：青蓝色
        img[25:65, 140:320] = (240, 240, 240)  # 白色
        blocks = [TextBlock("阿琉琉 新款薄脆", 0.95, (20, 20, 320, 50))]
        res = assemble_frame_comment_layout(img, blocks)
        assert len(res.comments) == 1
        assert res.comments[0].author_name == "阿琉琉"
        assert res.comments[0].content == "新款薄脆"

    def test_IT_49_02_颜色不明确时保守不拆不误删内容(self):
        from liveinsight.application.video_layout import assemble_frame_comment_layout
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark_image(500, 120)
        img[25:65, 30:320] = (240, 240, 240)  # 全部白色，没有彩色用户名
        blocks = [TextBlock("阿琉琉 新款薄脆", 0.95, (20, 20, 320, 50))]
        res = assemble_frame_comment_layout(img, blocks)
        assert len(res.comments) == 1
        assert res.comments[0].author_name == ""
        assert res.comments[0].content == "阿琉琉 新款薄脆"


# ============================================================
# IT-49-03/04：多行评论合并与相邻评论边界
# ============================================================

class TestDev49MultiLineMerge:
    def test_IT_49_03_同气泡三行评论合并成一条(self):
        from liveinsight.application.video_layout import assemble_frame_comment_layout
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark_image()
        blocks = [
            TextBlock("13", 0.99, (10, 96, 24, 18)),
            TextBlock("犯困的呆大王：小俊欧巴，红", 0.96, (44, 90, 300, 34)),
            TextBlock("灯笼线圈本＋两本新款草地薄脆＋粉", 0.95, (14, 130, 330, 34)),
            TextBlock("蓝条纹思维笔记给我来一套！", 0.95, (14, 170, 280, 34)),
            TextBlock("29", 0.99, (10, 220, 24, 18)),
            TextBlock("小元乖乖：粉色小镇＋粉海", 0.95, (44, 214, 240, 34)),
        ]
        res = assemble_frame_comment_layout(img, blocks)
        assert len(res.comments) == 2
        first, second = res.comments
        assert first.author_name == "犯困的呆大王"
        assert first.content == "小俊欧巴，红灯笼线圈本＋两本新款草地薄脆＋粉蓝条纹思维笔记给我来一套！"
        assert second.author_name == "小元乖乖"
        assert second.content == "粉色小镇＋粉海"
        assert res.merged_line_count == 2
        assert res.badge_filtered == 2

    def test_IT_49_04_相邻评论带新徽章或新冒号不误合并(self):
        from liveinsight.application.video_layout import assemble_frame_comment_layout
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark_image()
        # 徽章存在 → 新评论（即使行距很小）
        blocks_badge = [
            TextBlock("8", 0.99, (10, 46, 16, 16)),
            TextBlock("甲：第一条", 0.95, (40, 40, 150, 32)),
            TextBlock("6", 0.99, (10, 88, 16, 16)),
            TextBlock("乙：第二条", 0.95, (40, 82, 150, 32)),
        ]
        res = assemble_frame_comment_layout(img, blocks_badge)
        assert [c.content for c in res.comments] == ["第一条", "第二条"]
        assert res.merged_line_count == 0

        # 没有徽章但下一行出现新冒号前缀 → 不合并
        blocks_colon = [
            TextBlock("甲：第一条", 0.95, (40, 40, 150, 32)),
            TextBlock("乙：第二条", 0.95, (40, 84, 150, 32)),
        ]
        res2 = assemble_frame_comment_layout(img, blocks_colon)
        assert [c.content for c in res2.comments] == ["第一条", "第二条"]

    def test_IT_49_04_新评论带彩色用户名不误合并(self):
        from liveinsight.application.video_layout import assemble_frame_comment_layout
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark_image(600, 160)
        # 第一条（含管理层级内两行）
        img[15:55, 30:130] = (255, 220, 80)   # 彩色用户名
        img[15:55, 140:300] = (240, 240, 240)
        img[65:105, 30:260] = (240, 240, 240)  # 续行白色
        # 第二条新评论：带彩色用户名
        img[108:148, 30:130] = (255, 220, 80)
        img[108:148, 140:320] = (240, 240, 240)
        blocks = [
            TextBlock("阿琉琉 新款薄脆", 0.95, (20, 10, 300, 50)),
            TextBlock("两本新款草地薄脆加粉色", 0.95, (20, 60, 240, 50)),
            TextBlock("小元乖乖 粉色小镇", 0.95, (20, 103, 300, 50)),
        ]
        res = assemble_frame_comment_layout(img, blocks)
        assert len(res.comments) == 2
        assert res.comments[0].author_name == "阿琉琉"
        assert res.comments[1].author_name == "小元乖乖"
        assert res.comments[0].content == "新款薄脆两本新款草地薄脆加粉色"


# ============================================================
# IT-49-05：界面与系统提示默认过滤
# ============================================================

class TestDev49Filters:
    def test_IT_49_05_界面文案与点赞提示默认过滤(self):
        from liveinsight.application.video_layout import assemble_frame_comment_layout
        from liveinsight.ports.video_extractor import TextBlock

        img = _dark_image()
        blocks = [
            TextBlock("直播互动", 0.99, (40, 10, 120, 30)),
            TextBlock("阿琉琉: 好看", 0.95, (40, 60, 160, 30)),
            TextBlock("西伯利亚的海 为主播点赞了", 0.95, (40, 110, 260, 30)),
            TextBlock("小元乖乖：什么面料", 0.95, (40, 160, 200, 30)),
            TextBlock("热卖x872", 0.99, (40, 210, 140, 30)),
        ]
        res = assemble_frame_comment_layout(img, blocks)
        assert [c.content for c in res.comments] == ["好看", "什么面料"]
        assert res.ui_filtered_count >= 3


# ============================================================
# IT-49-07：路由预览/确认分字段存储与新统计
# ============================================================

class TestDev49RouteAndStorage:
    def test_IT_49_07_预览返回用户名正文分离且确认后分列入库(self, app_factory, tmp_path, monkeypatch):
        from liveinsight.adapters.db.repositories import SqlCommentRepository, SqlImportBatchRepository
        from liveinsight.api import routes_video_import as rv
        from liveinsight.ports.video_extractor import TextBlock

        class _LayoutOCR:
            def detect(self, frame):
                return [
                    TextBlock("8", 0.99, (8, 50, 16, 16)),
                    TextBlock("阿琉琉: 新款薄脆", 0.95, (40, 44, 200, 32)),
                ]

        app = app_factory("route_layout")
        c = TestClient(app)
        sid = _create_session(c, app)
        video = _make_video(tmp_path / "layout.mp4")
        monkeypatch.setattr(rv, "_make_ocr_adapter", lambda: _LayoutOCR(), raising=False)

        r = c.post(
            f"/s/{sid}/video-import/preview",
            files={"video": ("layout.mp4", video.read_bytes(), "video/mp4")},
            data={
                "start_time": "1000", "region_x": "0", "region_y": "0",
                "region_w": "320", "region_h": "120", "target_fps": "2",
            },
            headers=_headers(app),
        )
        assert r.status_code == 200, r.text[:500]
        data = r.json()
        assert data["code"] == "OK"
        assert data["candidate_count"] == 1
        item = data["items"][0]
        assert item["author_name"] == "阿琉琉"
        assert item["content"] == "新款薄脆"
        assert item["text"] == "新款薄脆"
        for key in ("badge_filtered_count", "ui_filtered_count", "filtered_count",
                    "merged_line_count", "comment_count_before_dedup"):
            assert key in data, f"缺少统计字段 {key}"
        assert data["badge_filtered_count"] >= 1
        assert data["filtered_count"] >= 1

        # 预览阶段仍不写库
        comment_repo = SqlCommentRepository(app.state.engine)
        batch_repo = SqlImportBatchRepository(app.state.engine)
        assert comment_repo.count_range(sid, None, None) == 0
        assert batch_repo.list_by_session(sid) == []

        r2 = c.post(
            f"/s/{sid}/video-import/confirm",
            json={"preview_id": data["preview_id"], "selected_indices": [0]},
            headers=_headers(app),
        )
        assert r2.status_code == 200, r2.text[:500]
        rows = comment_repo.fetch_range(sid, None, None)
        assert len(rows) == 1
        row = rows[0]
        assert row["content"] == "新款薄脆"
        assert row["author_name"] == "阿琉琉"
        assert row["author_name_masked"].startswith("用户")
        assert "阿琉琉" not in row["content"]
        batch = batch_repo.get(r2.json()["batch_id"])
        assert batch.status == "done"
        assert batch.accepted_rows == 1

    def test_IT_49_07_预览页展示用户名与整理统计(self, app_factory):
        app = app_factory("page_layout_ui")
        c = TestClient(app)
        sid = _create_session(c, app)
        html = c.get(f"/s/{sid}/video-import").text
        assert "过滤等级数字/界面/系统提示" in html
        assert "合并多行" in html
        assert "preview-author" in html
        assert "it.author_name" in html
        # 只做自动整理 + 复选框：不增加手动合并/拆分操作
        assert "合并到上一条" not in html
        assert "拆成两条" not in html
