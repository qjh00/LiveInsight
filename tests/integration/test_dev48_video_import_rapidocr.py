"""DEV-48：录屏评论提取可视化向导 + RapidOCR 本地识别 + 预览确认入库。

先红后绿；不访问外网；路由测试使用注入的假 OCR，不依赖模型推理结果。
"""
from __future__ import annotations

import inspect
import time
import uuid
from pathlib import Path

import cv2
import numpy as np
import pytest
import sqlalchemy as sa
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
        settings = make_settings(d, **overrides)
        app = create_app(settings=settings)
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
        json={"name": "DEV48录屏测试", "platform": "douyin"},
        headers=_headers(app),
    )
    assert r.status_code == 201, r.text[:300]
    return r.json()["session_id"]


def _make_video(path: Path, frames: int = 6, fps: int = 5, w: int = 240, h: int = 120) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), float(fps), (w, h))
    try:
        for i in range(frames):
            img = np.full((h, w, 3), 30, dtype=np.uint8)
            cv2.rectangle(img, (10, 15), (120, 100), (220, 220, 220), -1)
            cv2.putText(img, f"f{i}", (15, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (20, 20, 20), 2)
            writer.write(img)
    finally:
        writer.release()
    assert path.exists() and path.stat().st_size > 0
    return path


class _LinesOCR:
    def __init__(self, lines):
        self._lines = list(lines)
        self.calls = 0

    def detect(self, frame):
        from liveinsight.ports.video_extractor import TextBlock
        self.calls += 1
        return [TextBlock(text=t, confidence=0.93) for t in self._lines]


class _SequentialOCR:
    def __init__(self):
        self.calls = 0

    def detect(self, frame):
        from liveinsight.ports.video_extractor import TextBlock
        idx = self.calls
        self.calls += 1
        return [TextBlock(text=f"评论{idx}", confidence=0.9)]


def _preview_post(c: TestClient, app, sid: str, video: Path, **data):
    payload = {
        "start_time": "1000",
        "region_x": "0",
        "region_y": "0",
        "region_w": "240",
        "region_h": "120",
        "target_fps": "2",
    }
    payload.update({k: str(v) for k, v in data.items()})
    return c.post(
        f"/s/{sid}/video-import/preview",
        files={"video": (video.name, video.read_bytes(), "video/mp4")},
        data=payload,
        headers=_headers(app),
    )


# ============================================================
# IT-48-01：入口、普通浏览器访问与页面交互契约
# ============================================================

class TestDev48EntryAndPage:
    def test_IT_48_01_data页有录屏提取入口(self, app_factory):
        app = app_factory("entry")
        c = TestClient(app)
        sid = _create_session(c, app)
        html = c.get(f"/data?session_id={sid}").text
        assert f'href="/s/{sid}/video-import"' in html
        assert "从录屏提取评论" in html
        assert 'id="video-entry-card"' in html

    def test_IT_48_01_页面普通浏览器可访问且未知场次404(self, app_factory):
        app = app_factory("pageaccess")
        c = TestClient(app, raise_server_exceptions=False)
        sid = _create_session(c, app)
        r = c.get(f"/s/{sid}/video-import")
        assert r.status_code == 200, r.text[:300]
        assert "录屏评论提取" in r.text
        missing = c.get("/s/ses_not_exist/video-import")
        assert missing.status_code == 404

    def test_IT_48_01_页面可视化交互契约(self, app_factory):
        app = app_factory("pageui")
        c = TestClient(app)
        sid = _create_session(c, app)
        html = c.get(f"/s/{sid}/video-import").text
        for marker in (
            'id="video-file"', 'name="video"',
            'id="frame-canvas"', 'id="region-box"',
            'id="preset-douyin-right"', 'id="preset-full"',
            'id="start-time-local"', 'type="datetime-local"',
            'name="region_x"', 'name="region_y"', 'name="region_w"', 'name="region_h"',
            'name="start_time"', 'id="advanced-settings"',
            'id="submit-btn"', '开始提取评论',
            'id="preview-section"', 'id="preview-list"',
            'id="confirm-btn"', '确认导入选中评论',
            "RapidOCR", "本地",
            f"/s/{sid}/video-import/preview",
            f"/s/{sid}/video-import/confirm",
        ):
            assert marker in html, f"缺少页面契约: {marker}"
        # 不再展示旧 MockOCR 说明
        assert "当前后端使用模拟 OCR" not in html
        # 不再要求用户手工填写 epoch 秒
        assert "视频开始时间（epoch 秒）" not in html
        # 保留旧导航断言
        assert f'href="/?session_id={sid}"' in html
        assert "/analysis?session_id=" in html


# ============================================================
# IT-48-02：接口令牌保护与大小/时长/格式校验
# ============================================================

class TestDev48Validation:
    def test_IT_48_02_写接口必须带令牌(self, app_factory, tmp_path, monkeypatch):
        from liveinsight.api import routes_video_import as rv

        app = app_factory("auth")
        c = TestClient(app)
        sid = _create_session(c, app)
        video = _make_video(tmp_path / "v.mp4")
        monkeypatch.setattr(rv, "_make_ocr_adapter", lambda: _LinesOCR(["求链接"]), raising=False)
        r = c.post(
            f"/s/{sid}/video-import/preview",
            files={"video": ("v.mp4", video.read_bytes(), "video/mp4")},
            data={"start_time": "1000", "region_x": "0", "region_y": "0",
                  "region_w": "240", "region_h": "120", "target_fps": "2"},
        )
        assert r.status_code == 403
        r2 = c.post(
            f"/s/{sid}/video-import/confirm",
            json={"preview_id": "pv_000000000000", "selected_indices": [0]},
        )
        assert r2.status_code == 403

    def test_IT_48_02_格式大小时长与可打开校验(self, app_factory, tmp_path, monkeypatch):
        from liveinsight.api import routes_video_import as rv

        app = app_factory("limits")
        c = TestClient(app)
        sid = _create_session(c, app)
        video = _make_video(tmp_path / "v.mp4")
        monkeypatch.setattr(rv, "_make_ocr_adapter", lambda: _LinesOCR(["求链接"]), raising=False)

        # 格式不支持
        r = c.post(
            f"/s/{sid}/video-import/preview",
            files={"video": ("v.txt", b"hello", "text/plain")},
            data={"start_time": "1000"},
            headers=_headers(app),
        )
        assert r.status_code == 400
        assert r.json()["code"] == "VIDEO_FORMAT_INVALID"

        # 超过大小上限（临时调小常量）
        monkeypatch.setattr(rv, "_MAX_VIDEO_SIZE", 100)
        r = c.post(
            f"/s/{sid}/video-import/preview",
            files={"video": ("v.mp4", video.read_bytes(), "video/mp4")},
            data={"start_time": "1000"},
            headers=_headers(app),
        )
        assert r.status_code == 413
        assert r.json()["code"] == "VIDEO_TOO_LARGE"
        monkeypatch.setattr(rv, "_MAX_VIDEO_SIZE", 500 * 1024 * 1024)

        # 超过时长上限（临时调小常量）
        monkeypatch.setattr(rv, "_MAX_VIDEO_SEC", 0.2)
        r = _preview_post(c, app, sid, video)
        assert r.status_code == 400
        assert r.json()["code"] == "VIDEO_TOO_LONG"
        monkeypatch.setattr(rv, "_MAX_VIDEO_SEC", 600)

        # 无法打开
        bad = tmp_path / "bad.mp4"
        bad.write_bytes(b"not a real video")
        r = _preview_post(c, app, sid, bad)
        assert r.status_code == 400
        assert r.json()["code"] == "VIDEO_NOT_OPENABLE"

    def test_IT_48_02_产品限制为500MB与10分钟(self):
        from liveinsight.api import routes_video_import as rv

        assert rv._MAX_VIDEO_SIZE == 500 * 1024 * 1024
        assert rv._MAX_VIDEO_SEC == 10 * 60
        assert rv._ALLOWED_EXTS == {".mp4", ".mov", ".flv", ".mkv", ".webm"}


# ============================================================
# IT-48-03：RapidOCR 适配器
# ============================================================

class TestDev48RapidOCR:
    def test_IT_48_03_结果映射为TextBlock并跳过空文本(self, monkeypatch):
        from liveinsight.adapters.extractor import rapidocr_adapter as ra
        from liveinsight.ports.video_extractor import TextBlock

        class _FakeEngine:
            def __call__(self, frame):
                return ([
                    [[[2, 4], [82, 4], [82, 24], [2, 24]], "显瘦吗", 0.91],
                    [[[5, 30], [60, 30], [60, 50], [5, 50]], "   ", 0.99],
                ], [0.01])

        monkeypatch.setattr(ra, "_create_engine", lambda: _FakeEngine())
        adapter = ra.RapidOCRAdapter()
        blocks = adapter.detect(np.zeros((60, 100, 3), dtype=np.uint8))
        assert len(blocks) == 1
        assert isinstance(blocks[0], TextBlock)
        assert blocks[0].text == "显瘦吗"
        assert 0.9 <= blocks[0].confidence <= 1.0
        assert blocks[0].bbox == (2, 4, 80, 20)

    def test_IT_48_03_无结果返回空列表(self, monkeypatch):
        from liveinsight.adapters.extractor import rapidocr_adapter as ra

        class _EmptyEngine:
            def __call__(self, frame):
                return (None, [0.0])

        monkeypatch.setattr(ra, "_create_engine", lambda: _EmptyEngine())
        assert ra.RapidOCRAdapter().detect(np.zeros((10, 10, 3), dtype=np.uint8)) == []

    def test_IT_48_03_缺少依赖给出清晰错误(self, monkeypatch):
        import builtins

        from liveinsight.adapters.extractor import rapidocr_adapter as ra

        real_import = builtins.__import__

        def _fake_import(name, *args, **kwargs):
            if name == "rapidocr_onnxruntime":
                raise ImportError("No module named 'rapidocr_onnxruntime'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _fake_import)
        with pytest.raises(RuntimeError, match="RapidOCR"):
            ra.RapidOCRAdapter()


# ============================================================
# IT-48-04：预览不入库、确认只导入选中项
# ============================================================

class TestDev48PreviewConfirm:
    def test_IT_48_04_预览不写库确认只导入选中项(self, app_factory, tmp_path, monkeypatch):
        from liveinsight.adapters.db.repositories import (
            SqlCommentRepository,
            SqlImportBatchRepository,
        )
        from liveinsight.api import routes_video_import as rv

        app = app_factory("preview_confirm")
        c = TestClient(app)
        sid = _create_session(c, app)
        video = _make_video(tmp_path / "live.mp4")
        monkeypatch.setattr(rv, "_make_ocr_adapter", lambda: _LinesOCR(["求链接", "显瘦吗"]), raising=False)

        comment_repo = SqlCommentRepository(app.state.engine)
        batch_repo = SqlImportBatchRepository(app.state.engine)
        before_comments = comment_repo.count_range(sid, None, None)
        before_batches = len(batch_repo.list_by_session(sid))

        r = _preview_post(c, app, sid, video)
        assert r.status_code == 200, r.text[:500]
        data = r.json()
        assert data["code"] == "OK"
        assert data["preview_id"].startswith("pv_")
        assert data["candidate_count"] == 2
        assert [it["text"] for it in data["items"]] == ["求链接", "显瘦吗"]
        assert data["raw_text_count"] == 6  # 3 帧 × 2 行（fps 5 / target_fps 2 -> 帧 0,2,4）
        assert data["dedup_removed"] == 4
        assert all(it["confidence"] > 0.9 for it in data["items"])

        # 预览阶段不写评论、不建批次
        assert comment_repo.count_range(sid, None, None) == before_comments
        assert len(batch_repo.list_by_session(sid)) == before_batches

        # 只选中第 2 条（索引 1）
        r2 = c.post(
            f"/s/{sid}/video-import/confirm",
            json={"preview_id": data["preview_id"], "selected_indices": [1]},
            headers=_headers(app),
        )
        assert r2.status_code == 200, r2.text[:500]
        cdata = r2.json()
        assert cdata["code"] == "OK"
        assert cdata["selected_count"] == 1
        assert cdata["imported_count"] == 1
        assert cdata["source_type"] == "video_extract"
        batch = batch_repo.get(cdata["batch_id"])
        assert batch is not None
        assert batch.status == "done"
        assert batch.source_type == "video_extract"
        assert batch.accepted_rows == 1
        rows = comment_repo.fetch_range(sid, None, None)
        assert len(rows) == 1
        assert rows[0]["content"] == "显瘦吗"
        assert rows[0]["source"] == "video"
        assert rows[0]["source_type"] == "video_extract"

        # 同一预览确认后删除，不能重复导入
        r3 = c.post(
            f"/s/{sid}/video-import/confirm",
            json={"preview_id": data["preview_id"], "selected_indices": [0]},
            headers=_headers(app),
        )
        assert r3.status_code == 404
        assert r3.json()["code"] == "PREVIEW_NOT_FOUND"

    def test_IT_48_04_空选择越界与不存在预览(self, app_factory, tmp_path, monkeypatch):
        from liveinsight.api import routes_video_import as rv

        app = app_factory("confirm_errors")
        c = TestClient(app)
        sid = _create_session(c, app)
        video = _make_video(tmp_path / "live2.mp4")
        monkeypatch.setattr(rv, "_make_ocr_adapter", lambda: _LinesOCR(["求链接"]), raising=False)
        p = _preview_post(c, app, sid, video).json()
        pid = p["preview_id"]

        r = c.post(f"/s/{sid}/video-import/confirm",
                   json={"preview_id": pid, "selected_indices": []}, headers=_headers(app))
        assert r.status_code == 400
        assert r.json()["code"] == "NO_COMMENTS_SELECTED"

        r = c.post(f"/s/{sid}/video-import/confirm",
                   json={"preview_id": pid, "selected_indices": [99]}, headers=_headers(app))
        assert r.status_code == 400
        assert r.json()["code"] == "INVALID_SELECTION"

        r = c.post(f"/s/{sid}/video-import/confirm",
                   json={"preview_id": "pv_ffffffffffff", "selected_indices": [0]}, headers=_headers(app))
        assert r.status_code == 404
        assert r.json()["code"] == "PREVIEW_NOT_FOUND"

    def test_IT_48_04_本地日期时间与数值开始时间均可解析(self, app_factory, tmp_path, monkeypatch):
        from liveinsight.api import routes_video_import as rv

        app = app_factory("starttime")
        c = TestClient(app)
        sid = _create_session(c, app)
        video = _make_video(tmp_path / "live3.mp4")
        monkeypatch.setattr(rv, "_make_ocr_adapter", lambda: _LinesOCR(["好看"]), raising=False)

        r = _preview_post(c, app, sid, video, start_time="2026-12-28T19:30")
        assert r.status_code == 200, r.text[:400]
        expected = time.mktime(time.strptime("2026-12-28 19:30", "%Y-%m-%d %H:%M"))
        assert abs(r.json()["items"][0]["occurred_at"] - expected) < 2.0

        r_num = _preview_post(c, app, sid, video, start_time="1234.5")
        assert r_num.status_code == 200
        assert abs(r_num.json()["items"][0]["occurred_at"] - 1234.5) < 0.01

        r_bad = _preview_post(c, app, sid, video, start_time="不是时间")
        assert r_bad.status_code == 400
        assert r_bad.json()["code"] == "START_TIME_INVALID"

    def test_IT_48_04_OCR不可用返回503(self, app_factory, tmp_path, monkeypatch):
        from liveinsight.api import routes_video_import as rv

        app = app_factory("ocr_unavailable")
        c = TestClient(app)
        sid = _create_session(c, app)
        video = _make_video(tmp_path / "live4.mp4")

        def _boom():
            raise RuntimeError("RapidOCR 未安装，请执行 pip install rapidocr-onnxruntime")

        monkeypatch.setattr(rv, "_make_ocr_adapter", _boom, raising=False)
        r = _preview_post(c, app, sid, video)
        assert r.status_code == 503
        assert r.json()["code"] == "OCR_UNAVAILABLE"
        assert "RapidOCR" in r.json()["message"]


# ============================================================
# IT-48-05：服务层时间戳与去重
# ============================================================

class TestDev48Service:
    def test_IT_48_05_服务层预览时间戳与去重不落库(self, tmp_path):
        from liveinsight.adapters.db.engine import create_engine
        from liveinsight.adapters.db.migrations import upgrade_to_head
        from liveinsight.adapters.db.repositories import (
            SqlCommentRepository, SqlImportBatchRepository, SqlSessionRepository,
        )
        from liveinsight.adapters.extractor.frame_extractor import OpenCVFrameExtractor
        from liveinsight.adapters.extractor.region_detector import ManualRegionDetector
        from liveinsight.application.video_import import VideoImportService
        from liveinsight.domain.models import Session

        settings = make_settings(tmp_path)
        upgrade_to_head(settings)
        engine = create_engine(settings)
        session_repo = SqlSessionRepository(engine)
        comment_repo = SqlCommentRepository(engine)
        batch_repo = SqlImportBatchRepository(engine)
        sid = "ses_dev48_service"
        session_repo.create(Session(
            session_id=sid, name="录制服务测试", platform="douyin", room_id="r",
            created_at=1.0, updated_at=1.0,
        ))
        video = _make_video(tmp_path / "svc.mp4", frames=6, fps=5)
        svc = VideoImportService(
            frame_extractor=OpenCVFrameExtractor(),
            region_detector=ManualRegionDetector(x=0, y=0, w=240, h=120),
            ocr=_SequentialOCR(),
            comment_repo=comment_repo,
            session_repo=session_repo,
            batch_repo=batch_repo,
        )
        preview = svc.preview_video(
            session_id=sid, video_path=str(video), video_start_time=500.0, target_fps=2.0,
        )
        assert [it["text"] for it in preview.items] == ["评论0", "评论1", "评论2"]
        assert [round(it["occurred_at"], 2) for it in preview.items] == [500.0, 500.4, 500.8]
        assert comment_repo.count_range(sid, None, None) == 0
        assert batch_repo.list_by_session(sid) == []

        result = svc.confirm_preview(session_id=sid, items=preview.items[:2], file_name="svc.mp4")
        assert result.final_count == 2
        rows = comment_repo.fetch_range(sid, None, None)
        assert {r["content"] for r in rows} == {"评论0", "评论1"}
        assert batch_repo.get(result.batch_id).status == "done"
