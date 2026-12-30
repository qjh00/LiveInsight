"""DEV-35 VID-T4：视频导入编排端到端测试。

用 OpenCV 合成小视频 + MockOCR（返回预设文字）验证：
  视频 → 抽帧 → MockOCR → SimHash 去重 → CommentEvent → 入库
"""
from __future__ import annotations

import time

import cv2
import numpy as np
import pytest

from tests.conftest import make_settings


def _make_test_video(path, frames=10, fps=5):
    """合成视频，每帧有递增文字（用于区分帧）。"""
    h, w = 100, 200
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, float(fps), (w, h))
    try:
        for i in range(frames):
            img = np.full((h, w, 3), 40, dtype=np.uint8)
            cv2.putText(img, f"hello world frame {i}", (10, 60),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
            writer.write(img)
    finally:
        writer.release()
    assert path.exists() and path.stat().st_size > 0


@pytest.fixture
def video_import_svc(tmp_path):
    """完整装配 VideoImportService。"""
    from liveinsight.adapters.db.engine import create_engine
    from liveinsight.adapters.db.migrations import upgrade_to_head
    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository, SqlSessionRepository, SqlImportBatchRepository,
    )
    from liveinsight.adapters.extractor.frame_extractor import OpenCVFrameExtractor
    from liveinsight.adapters.extractor.region_detector import ManualRegionDetector
    from liveinsight.application.video_import import VideoImportService
    from liveinsight.adapters.extractor.mock_ocr import MockOCRAdapter

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    engine = create_engine(settings)

    ext = OpenCVFrameExtractor()
    det = ManualRegionDetector(x=0, y=0, w=200, h=100)
    ocr = MockOCRAdapter(confidence=0.9)

    svc = VideoImportService(
        frame_extractor=ext,
        region_detector=det,
        ocr=ocr,
        comment_repo=SqlCommentRepository(engine),
        session_repo=SqlSessionRepository(engine),
        batch_repo=SqlImportBatchRepository(engine),
    )
    return svc, settings, engine


def test_video_import_basic_flow(tmp_path, video_import_svc):
    """端到端：视频 → CommentEvent → 入库 → 统计正确。"""
    svc, settings, engine = video_import_svc

    from liveinsight.adapters.db.repositories import SqlSessionRepository, SqlCommentRepository
    from liveinsight.domain.models import Session

    session_repo = SqlSessionRepository(engine)
    comment_repo = SqlCommentRepository(engine)

    # 1. 创建 Session
    session_id = "ses_vid_test"
    session_repo.create(Session(
        session_id=session_id, name="Video Test",
        platform="douyin", room_id="room_vid",
        created_at=1.0, updated_at=1.0,
    ))

    # 2. 生成小视频
    video = tmp_path / "sample.mp4"
    _make_test_video(video, frames=10, fps=5)

    # 3. 执行导入
    video_start = 1000.0
    result = svc.import_video(
        session_id=session_id,
        video_path=str(video),
        video_start_time=video_start,
    )

    # 4. 验证统计
    assert result.total_frames > 0
    assert result.ocr_success_frames > 0
    assert result.final_count > 0
    assert result.source_type == "video_extract"

    # 5. 验证入库
    comments = comment_repo.fetch_range(
        session_id, from_at=video_start, to_at=video_start + 100.0,
        limit=100,
    )
    assert len(comments) > 0
    for c in comments:
        assert c.get("source") == "video"
        assert c.get("source_type") == "video_extract"


def test_video_import_nonexistent_session(tmp_path, video_import_svc):
    svc, _, _ = video_import_svc
    video = tmp_path / "x.mp4"
    _make_test_video(video, frames=3, fps=5)
    with pytest.raises(ValueError, match="Session 不存在"):
        svc.import_video(
            session_id="ses_nope",
            video_path=str(video),
            video_start_time=1000.0,
        )


def test_video_import_file_not_found(tmp_path, video_import_svc):
    svc, _, _ = video_import_svc
    from liveinsight.adapters.db.repositories import SqlSessionRepository
    from liveinsight.domain.models import Session

    _, _, engine = video_import_svc
    session_repo = SqlSessionRepository(engine)
    session_repo.create(Session(
        session_id="ses_nf", name="nf",
        platform="douyin", room_id="r",
        created_at=1.0, updated_at=1.0,
    ))

    with pytest.raises((FileNotFoundError, RuntimeError)):
        svc.import_video(
            session_id="ses_nf",
            video_path=str(tmp_path / "nope.mp4"),
            video_start_time=1000.0,
        )


def test_video_import_page_renders_and_carries_token(tmp_path):
    """BUG-QA-005：有效令牌应得到完整 HTML，而不是继承缺失模板导致 500。"""
    from fastapi.testclient import TestClient
    from httpx import Headers

    from liveinsight.app import create_app

    app = create_app(make_settings(tmp_path))
    client = TestClient(app, raise_server_exceptions=False)
    token = app.state.boot_token
    created = client.post(
        "/api/v1/sessions",
        json={"name": "视频页面测试", "platform": "douyin", "room_id": "room_video_page"},
        headers=Headers({"x-session-token": token}),
    )
    assert created.status_code == 201
    session_id = created.json()["session_id"]
    path = f"/s/{session_id}/video-import"

    # DEV-48：页面与 /data 同为本地只读页面，普通浏览器可打开；写接口仍校验令牌
    anonymous = client.get(path)
    assert anonymous.status_code == 200, anonymous.text[:500]

    response = client.get(path, headers=Headers({"x-session-token": token}))
    assert response.status_code == 200, response.text[:1000]
    assert "录屏评论提取" in response.text
    assert f"/s/{session_id}/video-import/preview" in response.text
    assert f"/s/{session_id}/video-import/confirm" in response.text
    assert 'name="video"' in response.text
    assert 'name="start_time"' in response.text
    assert "X-Session-Token" in response.text
    assert token in response.text
    # 成功后的分析入口必须使用真实存在的工作台路由（DEV-37：分析工作台迁至 /analysis）。
    assert "/analysis?session_id=" in response.text
    assert "/s/${data.session_id}/analysis" not in response.text
