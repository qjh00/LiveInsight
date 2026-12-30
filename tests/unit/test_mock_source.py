"""mock_source 单元测试（纯 Python，零 DB、零磁盘、零网络）。"""
from liveinsight.adapters import mock_source as ms


def test_csv_bytes_返回合法CSV():
    data, base_time, count = ms.mock_csv_bytes()
    assert len(data) > 0
    assert count >= 50
    # CSV 必须能被 DEV-05 的 parse_csv_bytes 正常解析
    from liveinsight.adapters.csv_adapter import parse_csv_bytes
    result = parse_csv_bytes(data)
    assert len(result.events) == result.total_rows == count
    assert len(result.rejections) == 0


def test_source_type_硬编码为mock():
    data, _, count = ms.mock_csv_bytes()
    from liveinsight.adapters.csv_adapter import parse_csv_bytes
    # source / source_type 由调用方注入（CSV bytes 本身不带这个字段）
    result = parse_csv_bytes(data, source="mock", source_type="mock")
    assert all(ev.source == "mock" for ev in result.events)
    assert all(ev.source_type == "mock" for ev in result.events)


def test_room_id是固定虚构值():
    data, _, _ = ms.mock_csv_bytes()
    from liveinsight.adapters.csv_adapter import parse_csv_bytes
    result = parse_csv_bytes(data)
    room_ids = {ev.channel_id for ev in result.events}
    assert room_ids == {ms.MOCK_ROOM_ID}
    assert ms.MOCK_ROOM_ID.startswith("room_")


def test_base_time是合理epoch():
    data, base_time, _ = ms.mock_csv_bytes()
    assert base_time > 1_700_000_000  # 2023-11 之后
    assert base_time < 4_102_444_800  # 2100-01-01 之前
    # 评论时间 = base_time + offset（最大 260 秒），float 解析有浮点精度误差
    from liveinsight.adapters.csv_adapter import parse_csv_bytes
    result = parse_csv_bytes(data, source="mock", source_type="mock")
    occs = [ev.occurred_at for ev in result.events]
    assert all(t >= base_time - 0.01 for t in occs)  # 允许 10ms 浮点误差
    assert all(t < base_time + 600 for t in occs)


def test_metadata():
    meta = ms.mock_metadata()
    assert meta["room_id"] == ms.MOCK_ROOM_ID
    assert meta["source"] == "mock"
    assert meta["source_type"] == "mock"
    assert meta["author_count"] >= 5
    assert meta["unique_content_count"] > 10


def test_mock_source零外部依赖():
    """mock_source.py 必须不读写任何磁盘文件、不访问网络。"""
    import ast
    import pathlib as pl

    src_path = pl.Path(__file__).resolve().parents[2] / "src/liveinsight/adapters/mock_source.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    bad_calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("open", "read", "read_text", "read_bytes"):
                bad_calls.append(node.func.attr)
    # mock_source.py 允许 read_text 读自己（路径常量），但禁止读任何动态路径
    assert bad_calls == [], f"mock_source.py 中发现不允许的磁盘调用: {bad_calls}"

    # import 里禁止 requests / urllib / http / pathlib / os.path
    forbidden = {"requests", "urllib", "http", "pathlib", "os.path"}
    imports = {
        alias.name if alias.asname else alias.name
        for alias in ast.walk(tree)
        if isinstance(alias, (ast.Import, ast.ImportFrom))
        for alias in alias.names
    }
    assert not (imports & forbidden), f"mock_source.py 禁止的库: {imports & forbidden}"
