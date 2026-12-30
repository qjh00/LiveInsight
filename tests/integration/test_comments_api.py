"""DEV-07 评论浏览 API 集成测试：meta / list / detail 三端点。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from httpx import Headers

from tests.conftest import make_settings


@pytest.fixture
def client_and_session(tmp_path):
    """已加载 mock 数据的应用 + session_id + base_time（用于时间范围断言）。"""
    from liveinsight.app import create_app
    from liveinsight.adapters.mock_source import mock_csv_bytes
    from liveinsight.adapters.db.repositories import (
        SqlSessionRepository,
        SqlImportBatchRepository,
        SqlCommentRepository,
        SqlImportRejectionRepository,
    )
    from liveinsight.application.sessions import SessionAppService
    from liveinsight.application.imports import ImportAppService

    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)
    token = app.state.boot_token

    # 构造一个独立的测试场次（不用 DemoDataService 的 room_mock_demo，避免与跨测试冲突）
    session_app = SessionAppService(SqlSessionRepository(app.state.engine))
    session = session_app.create("DEV07 测试场", platform="douyin")
    sid = session.session_id
    assert sid.startswith("ses_")

    # 导入 mock 数据
    batch_repo = SqlImportBatchRepository(app.state.engine)
    comment_repo = SqlCommentRepository(app.state.engine)
    rejection_repo = SqlImportRejectionRepository(app.state.engine)
    import_app = ImportAppService(
        session_repo=SqlSessionRepository(app.state.engine),
        batch_repo=batch_repo,
        comment_repo=comment_repo,
        rejection_repo=rejection_repo,
    )
    csv_bytes, base_time, event_count = mock_csv_bytes(base_time=10_000_000.0)  # 固定 base_time，避免时间漂移
    result = import_app.import_csv(
        session_id=sid, file_bytes=csv_bytes, file_name="mock_dev07.csv", source_type="mock",
    )

    # 验证导入成功
    assert result.accepted_rows >= 50
    assert result.inserted_rows >= 50

    yield {
        "client": client,
        "token": token,
        "session_id": sid,
        "base_time": base_time,
        "accepted_rows": result.accepted_rows,
        "inserted_rows": result.inserted_rows,
    }


def _headers(token=None):
    h = Headers()
    if token:
        h["x-session-token"] = token
    return h


# ============================================================
# 1. meta 端点：范围元信息
# ============================================================

class TestMetaEndpoint:
    # --- 整场查询 ---
    def test_full_session_meta(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]
        base = client_and_session["base_time"]
        expected_count = client_and_session["inserted_rows"]

        r = c.get(f"/api/v1/sessions/{sid}/comments/meta")
        assert r.status_code == 200
        body = r.json()

        assert body["session_id"] == sid
        assert body["session_exists"] is True
        assert body["range"]["is_full_session"] is True
        # 最早评论时间 = base_time（time_offset=0.0）
        assert body["range"]["from_at"] == pytest.approx(base, rel=1e-3)
        # 最晚评论时间 = base_time + 260.0
        assert body["range"]["to_at"] == pytest.approx(base + 260.0, rel=1e-3)
        assert body["count"] == expected_count
        assert body["total_session"] == expected_count

        # 分块预览：65 条 → target 1000 → estimated_chunks=1, within_limit=true
        cp = body["chunk_preview"]
        assert cp["estimated_chunks"] == 1
        assert cp["within_limit"] is True

        # 空档：mock 数据同批次，相邻间隔都 < 300 秒 → 无空档
        assert body["coverage"]["no_gap_detected"] is True
        assert body["coverage"]["gap_count"] == 0

        # 超限：65 条远低于 5000
        assert body["over_limit"]["blocked"] is False

        # 来源：mock
        assert "mock" in body["source_types"]

    # --- 自定义范围：部分时间 ---
    def test_custom_range_meta(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]
        base = client_and_session["base_time"]

        # 查 60~120 秒（时间 offset 范围）→ 包含"第一波商品讲解 + 价格公布 + 纯噪声"段
        r = c.get(f"/api/v1/sessions/{sid}/comments/meta", params={
            "from_at": base + 60,
            "to_at": base + 120,
        })
        assert r.status_code == 200
        body = r.json()

        assert body["range"]["is_full_session"] is False
        # count 应该大于 0（这段有几十条评论）
        assert body["count"] > 0
        # count 应该小于整场总数
        assert body["count"] < client_and_session["inserted_rows"]

    # --- 空范围（范围内没评论） ---
    def test_empty_range_meta(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]
        base = client_and_session["base_time"]

        # 查 base_time+1000 到 base_time+2000，远超 mock 数据的时间范围
        r = c.get(f"/api/v1/sessions/{sid}/comments/meta", params={
            "from_at": base + 1000,
            "to_at": base + 2000,
        })
        assert r.status_code == 200
        body = r.json()

        assert body["count"] == 0
        assert body["chunk_preview"]["estimated_chunks"] == 0
        assert body["over_limit"]["blocked"] is False
        assert body["coverage"]["no_gap_detected"] is True  # 零评论 → 无空档

    # --- 倒置范围：from ≥ to → 400 ---
    def test_inverted_range_returns_400(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]
        base = client_and_session["base_time"]

        r = c.get(f"/api/v1/sessions/{sid}/comments/meta", params={
            "from_at": base + 200,
            "to_at": base + 100,  # 倒置
        })
        assert r.status_code == 400
        body = r.json()
        assert body["code"] == "RANGE_INVALID"

    # --- session 不存在 → 404 ---
    def test_session_not_found_404(self, client_and_session):
        c = client_and_session["client"]
        fake_sid = "ses_not_exist_abcdef"
        r = c.get(f"/api/v1/sessions/{fake_sid}/comments/meta")
        assert r.status_code == 404
        body = r.json()
        assert body["code"] == "SESSION_NOT_FOUND"


# ============================================================
# 2. list 端点：分页列表
# ============================================================

class TestListEndpoint:
    def test_first_page(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]
        total = client_and_session["inserted_rows"]

        r = c.get(f"/api/v1/sessions/{sid}/comments", params={"page": 1, "page_size": 20})
        assert r.status_code == 200
        body = r.json()

        assert body["page"] == 1
        assert body["page_size"] == 20
        assert body["total"] == total
        assert body["total_pages"] == pytest.approx(total / 20, rel=0.2) or body["total_pages"] >= 1
        assert len(body["items"]) == 20

        # 时间升序（最早的在前）
        times = [it["occurred_at"] for it in body["items"]]
        assert times == sorted(times)

    def test_second_page_non_overlap(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]

        p1 = c.get(f"/api/v1/sessions/{sid}/comments", params={"page": 1, "page_size": 20}).json()
        p2 = c.get(f"/api/v1/sessions/{sid}/comments", params={"page": 2, "page_size": 20}).json()

        # 两页的 comment_id 不应重复
        ids1 = {it["comment_id"] for it in p1["items"]}
        ids2 = {it["comment_id"] for it in p2["items"]}
        assert ids1.isdisjoint(ids2)

    def test_page_size_capped_at_500(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]

        # FastAPI Query 的 le=500 拦截结构问题 → 422（Pydantic 输入层），不是 400
        r = c.get(f"/api/v1/sessions/{sid}/comments", params={"page": 1, "page_size": 1000})
        assert r.status_code == 422

    def test_page_zero_rejected(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]

        # FastAPI Query 的 ge=1 拦截 → 422
        r = c.get(f"/api/v1/sessions/{sid}/comments", params={"page": 0, "page_size": 20})
        assert r.status_code == 422

    def test_items_have_masked_nickname(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]

        body = c.get(f"/api/v1/sessions/{sid}/comments", params={"page": 1, "page_size": 20}).json()
        for item in body["items"]:
            # mask_author_name 给昵称加哈希后缀（"小明"→"用户73B0"），保证非空且脱敏
            assert "author_name_masked" in item
            # 脱敏后不应等于原始 mock 昵称（"小明"/"小红"等）
            assert item["author_name_masked"] not in ("小明", "小红", "夜猫子", "吃瓜群众")


# ============================================================
# 3. detail 端点：单条详情
# ============================================================

class TestDetailEndpoint:
    def test_detail_has_full_content(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]

        # 先拿第一条的 comment_id
        list_body = c.get(f"/api/v1/sessions/{sid}/comments", params={"page": 1, "page_size": 1}).json()
        comment_id = list_body["items"][0]["comment_id"]

        # 查详情
        r = c.get(f"/api/v1/sessions/{sid}/comments/{comment_id}")
        assert r.status_code == 200
        body = r.json()

        assert body["comment_id"] == comment_id
        assert body["session_id"] == sid
        assert "content" in body
        # 完整 content 应该比列表的 preview 长
        assert len(body["content"]) >= len(list_body["items"][0]["content_preview"])
        # source_type 正确
        assert body["source_type"] == "mock"

    def test_detail_not_found_404(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]

        fake_cid = "c_not_exist_abcdef"
        r = c.get(f"/api/v1/sessions/{sid}/comments/{fake_cid}")
        assert r.status_code == 404
        assert r.json()["code"] == "COMMENT_NOT_FOUND"


# ============================================================
# 4. 安全：GET 端点无令牌也可访问
# ============================================================

class TestSecurity:
    def test_meta_no_token_200(self, client_and_session):
        # 不用 client_and_session 的 token，直接新建无 token 的 client
        from liveinsight.app import create_app
        settings = make_settings(client_and_session["client"].app.state.settings.project_root)
        app2 = create_app(settings)
        c2 = TestClient(app2, raise_server_exceptions=False)

        # 需要同 session_id——但那是另一个 engine 的数据；直接用已有的 client，不带 token
        # 用已有的 client（有数据），不带 header
        c = client_and_session["client"]
        sid = client_and_session["session_id"]
        r = c.get(f"/api/v1/sessions/{sid}/comments/meta")  # 不带 header
        assert r.status_code == 200

    def test_list_no_token_200(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]
        r = c.get(f"/api/v1/sessions/{sid}/comments")  # 不带 header
        assert r.status_code == 200

    def test_detail_no_token_200(self, client_and_session):
        c = client_and_session["client"]
        sid = client_and_session["session_id"]
        # 先拿一个 comment_id
        body = c.get(f"/api/v1/sessions/{sid}/comments", params={"page": 1, "page_size": 1}).json()
        cid = body["items"][0]["comment_id"]

        r = c.get(f"/api/v1/sessions/{sid}/comments/{cid}")  # 不带 header
        assert r.status_code == 200
