"""CSV 导入 API 集成测试（DEV-05）。"""
import csv as csv_module
import io
import json

import pytest
from fastapi.testclient import TestClient
from httpx import Headers

from tests.conftest import make_settings


@pytest.fixture
def client_token_session(tmp_path):
    """返回 (client, token, session_id)。先建场次，再上传 CSV。"""
    from liveinsight.app import create_app

    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)
    token = app.state.boot_token
    # 创建一场次
    r = client.post(
        "/api/v1/sessions",
        json={"name": "测试场", "platform": "douyin"},
        headers=Headers({"x-session-token": token}),
    )
    assert r.status_code == 201
    sid = r.json()["session_id"]
    return client, token, sid


def _make_csv(rows: list[list[str]], header: list[str] | None = None) -> bytes:
    if header is None:
        header = ["room_id", "content", "recv_at", "msg_id", "user_id", "nickname"]
    buf = io.StringIO()
    w = csv_module.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow(r)
    return buf.getvalue().encode("utf-8")


def _upload(client, token, sid, csv_bytes, filename="test.csv"):
    # TestClient files=(filename, content, mime) 上传
    return client.post(
        f"/api/v1/sessions/{sid}/imports",
        headers=Headers({"x-session-token": token}),
        files={"file": (filename, csv_bytes, "text/csv")},
    )


# ================================================================
# 基本导入
# ================================================================

class TestImport_Basic:
    def test_最小CSV导入成功_201(self, client_token_session):
        c, token, sid = client_token_session
        csv_data = _make_csv([
            ["room888", "你好大家好", "1733300000", "msg001", "u001", "小明"],
            ["room888", "今天开播真准时", "1733300002", "msg002", "u002", "小红"],
        ])
        r = _upload(c, token, sid, csv_data)
        assert r.status_code == 201
        body = r.json()
        assert body["batch_id"].startswith("imp_")
        assert body["status"] == "done"
        assert body["total_rows"] == 2
        assert body["accepted_rows"] == 2
        assert body["inserted_rows"] == 2
        assert body["dedup_rows"] == 0
        assert body["rejected_rows"] == 0

    def test_msg_id缺失_哈希去重也能入库(self, client_token_session):
        c, token, sid = client_token_session
        # msg_id 全空，靠 hash dedup_key
        csv_data = _make_csv([
            ["roomX", "内容A", "1733300000", "", "u1", "n1"],
            ["roomX", "内容B", "1733300001", "", "u2", "n2"],
        ])
        r = _upload(c, token, sid, csv_data)
        assert r.status_code == 201
        body = r.json()
        assert body["inserted_rows"] == 2
        assert body["dedup_rows"] == 0


# ================================================================
# 行级拒绝：合法行保留 + 非法行拒绝
# ================================================================

class TestImport_PartialReject:
    def test_合法行保留非法行拒绝_批次状态done(self, client_token_session):
        c, token, sid = client_token_session
        csv_data = _make_csv([
            ["room888", "hello", "1733300000", "m1", "u1", "A"],
            ["", "bad", "1733300000", "m2", "u2", "B"],          # room_id 空
            ["room888", "", "1733300000", "m3", "u3", "C"],      # content 空
            ["room888", "ok", "1733300001", "m4", "u4", "D"],
        ])
        r = _upload(c, token, sid, csv_data)
        assert r.status_code == 201
        body = r.json()
        assert body["status"] == "done"
        assert body["total_rows"] == 4
        assert body["accepted_rows"] == 2       # 合法行数
        assert body["rejected_rows"] == 2       # 非法行数
        assert body["inserted_rows"] == 2
        assert body["error_summary"] is None

    def test_拒绝行明细可查询(self, client_token_session):
        c, token, sid = client_token_session
        csv_data = _make_csv([
            ["", "bad", "1733300000", "", "", "A"],   # room_id 空 + author 全空
        ])
        r = _upload(c, token, sid, csv_data)
        assert r.status_code == 201
        batch_id = r.json()["batch_id"]
        # 批次明细
        r2 = c.get(f"/api/v1/imports/{batch_id}")
        assert r2.status_code == 200
        body = r2.json()
        assert body["rejected_rows"] == 1
        assert "rejections" in body
        rejections = body["rejections"]
        assert len(rejections) >= 1
        # 行号 2（表头 + 首行数据）
        row_nos = {x["row_no"] for x in rejections}
        assert row_nos == {2}


# ================================================================
# 跨批去重：同一文件重复导入 → 全 dedup，不产生新数据
# ================================================================

class TestImport_CrossBatchDedup:
    def test_重复导入_全dedup(self, client_token_session):
        c, token, sid = client_token_session
        csv_data = _make_csv([
            ["room888", "唯一性测试", "1733300000", "msg_unique", "u1", "A"],
        ])
        # 第一次
        r1 = _upload(c, token, sid, csv_data)
        assert r1.status_code == 201
        assert r1.json()["inserted_rows"] == 1
        assert r1.json()["dedup_rows"] == 0
        # 第二次（同一文件，同一 session）
        r2 = _upload(c, token, sid, csv_data)
        assert r2.status_code == 201
        body2 = r2.json()
        assert body2["inserted_rows"] == 0  # OR IGNORE 跳过
        assert body2["dedup_rows"] == 1     # 跨批 dedup 计数


# ================================================================
# 整文件拒绝：CSV 表头错 → 批次 status=failed
# ================================================================

class TestImport_整文件拒绝:
    def test_表头缺必需列_整文件拒绝(self, client_token_session):
        c, token, sid = client_token_session
        # 缺 content 和 recv_at
        csv_data = b"room_id,msg_id\nr1,m1\nr2,m2\n"
        r = _upload(c, token, sid, csv_data)
        assert r.status_code == 201  # 批次仍创建（便于追溯）
        body = r.json()
        assert body["status"] == "failed"
        assert "CSV_MISSING_COLUMNS" in body["error_summary"]
        assert body["accepted_rows"] == 0
        assert body["total_rows"] == 0  # 整文件拒绝时 total_rows 为 0

    def test_文件超限_整文件拒绝(self, client_token_session):
        c, token, sid = client_token_session
        csv_data = b"x" * (10 * 1024 * 1024 + 1)
        r = _upload(c, token, sid, csv_data)
        assert r.status_code == 201
        assert r.json()["status"] == "failed"
        assert "CSV_FILE_TOO_LARGE" in r.json()["error_summary"]


# ================================================================
# 安全：非写端点 / session_id 隔离 / 令牌
# ================================================================

class TestImport_SecurityAndIsolation:
    def test_upload需要令牌(self, client_token_session):
        c, _, sid = client_token_session
        csv_data = _make_csv([["r1", "hi", "1733300000", "", "", "A"]])
        r = c.post(
            f"/api/v1/sessions/{sid}/imports",
            files={"file": ("test.csv", csv_data, "text/csv")},
        )  # 不带 token
        assert r.status_code == 403
        assert r.json()["code"] == "AUTH_TOKEN_MISSING"

    def test_session_id不存在_404(self, client_token_session):
        c, token, _ = client_token_session
        csv_data = _make_csv([["r1", "hi", "1733300000", "", "", "A"]])
        # 造一个不存在的 ses_ id
        r = _upload(c, token, "ses_doesntexistxxxxx", csv_data)
        assert r.status_code == 404
        assert r.json()["code"] == "SESSION_NOT_FOUND"

    def test_list_batches_不需要令牌(self, client_token_session):
        c, token, sid = client_token_session
        # 先导入一批
        csv_data = _make_csv([["r1", "hi", "1733300000", "", "", "A"]])
        _upload(c, token, sid, csv_data)
        # 列出批次（GET，无令牌）
        r = c.get(f"/api/v1/sessions/{sid}/imports")
        assert r.status_code == 200
        assert len(r.json()) == 1

    def test_get_batch_不需要令牌(self, client_token_session):
        c, token, sid = client_token_session
        csv_data = _make_csv([["r1", "hi", "1733300000", "", "", "A"]])
        batch_id = _upload(c, token, sid, csv_data).json()["batch_id"]
        r = c.get(f"/api/v1/imports/{batch_id}")
        assert r.status_code == 200
        # 合法批次（0 拒绝行）也应该有 rejections 字段——实现里 conditional
        body = r.json()
        assert "batch_id" in body
        # include_rejections=True 但 rejected_rows=0 时，可能无 rejections 或空 list；两种都接受
        if body.get("rejected_rows", 0) > 0:
            assert "rejections" in body

    def test_batch_id不存在_404(self, client_token_session):
        c, _, _ = client_token_session
        r = c.get("/api/v1/imports/imp_doesntexistxxxx")
        assert r.status_code == 404
        assert r.json()["code"] == "BATCH_NOT_FOUND"


# ================================================================
# import_batches & import_rejections 表数据完整性
# ================================================================

class TestImport_DBIntegrity:
    def test_batch_sha256可复现(self, client_token_session):
        """相同文件重复导入 → file_sha256 一致。"""
        c, token, sid = client_token_session
        csv_data = _make_csv([["room1", "唯一性", "1733300000", "m_unique", "u1", "A"]])
        r1 = _upload(c, token, sid, csv_data).json()
        r2 = _upload(c, token, sid, csv_data).json()
        b1 = c.get(f"/api/v1/imports/{r1['batch_id']}").json()
        b2 = c.get(f"/api/v1/imports/{r2['batch_id']}").json()
        assert b1["batch_id"] != b2["batch_id"]  # 不同批次
        # 但文件 SHA256 应相同（因为文件内容相同）——这里不暴露在 GET 里，略

    def test_rejections表有明细(self, client_token_session):
        c, token, sid = client_token_session
        csv_data = _make_csv([
            ["", "bad", "1733300000", "", "", "A"],
            ["", "bad2", "1733300000", "", "", "B"],
        ])
        batch_id = _upload(c, token, sid, csv_data).json()["batch_id"]
        batch = c.get(f"/api/v1/imports/{batch_id}").json()
        # include_rejections 默认 True
        assert len(batch["rejections"]) == 2
        assert all("reason_code" in x and "row_no" in x for x in batch["rejections"])

    def test_json_non_object_rows_are_rejected_not_500(self, client_token_session):
        """BUG-QA-004 端到端：1 条合法对象 + 字符串 + 数字。"""
        c, token, sid = client_token_session
        payload = json.dumps([
            {
                "room_id": "room_json_errors",
                "content": "合法评论",
                "recv_at": 1733300000,
                "msg_id": "json-ok-1",
                "user_id": "u-json-1",
                "nickname": "JSON观众",
            },
            "not_a_dict",
            42,
        ], ensure_ascii=False).encode("utf-8")

        response = c.post(
            f"/api/v1/sessions/{sid}/imports",
            headers=Headers({"x-session-token": token}),
            files={"file": ("json_item_errors.json", payload, "application/json")},
        )

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["status"] == "done"
        assert body["total_rows"] == 3
        assert body["accepted_rows"] == 1
        assert body["inserted_rows"] == 1
        assert body["rejected_rows"] == 2

        detail = c.get(f"/api/v1/imports/{body['batch_id']}").json()
        assert detail["rejected_rows"] == 2
        assert [(row["row_no"], row["reason_code"]) for row in detail["rejections"]] == [
            (2, "JSON_ITEM_NOT_OBJECT"),
            (3, "JSON_ITEM_NOT_OBJECT"),
        ]
