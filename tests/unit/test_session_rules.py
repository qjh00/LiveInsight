"""场次输入校验单元测试（纯函数，零 DB）。"""
import pytest

from liveinsight.domain.session_rules import (
    ALIAS_MAX_LENGTH,
    ALLOWED_PLATFORMS,
    MAX_NAME_LENGTH,
    SessionValidationError,
    validate_alias,
    validate_create_input,
    validate_update_input,
)


class TestAliasRules:
    """REQ-30-01 §三.1 别名格式与归一（纯函数，零 DB）。"""

    def test_合法别名_归一为小写(self):
        assert validate_alias("D12") == "d12"

    def test_中文别名合法(self):
        assert validate_alias("双十二") == "双十二"

    def test_两端空白剥离(self):
        assert validate_alias("  d12-test_01  ") == "d12-test_01"

    def test_空与纯空白_视为未设置(self):
        assert validate_alias("") is None
        assert validate_alias("   ") is None
        assert validate_alias(None) is None

    def test_内部空格非法(self):
        with pytest.raises(SessionValidationError) as e:
            validate_alias("d 12")
        assert e.value.error_code == "SESSION_ALIAS_INVALID"

    def test_标点非法(self):
        for bad in ("d12!", "a.b", "a/b", "a，b"):
            with pytest.raises(SessionValidationError) as e:
                validate_alias(bad)
            assert e.value.error_code == "SESSION_ALIAS_INVALID", bad

    def test_ses_前缀非法(self):
        with pytest.raises(SessionValidationError) as e:
            validate_alias("ses_abc123")
        assert e.value.error_code == "SESSION_ALIAS_INVALID"

    def test_长度边界(self):
        assert validate_alias("x" * ALIAS_MAX_LENGTH) == "x" * ALIAS_MAX_LENGTH
        with pytest.raises(SessionValidationError) as e:
            validate_alias("x" * (ALIAS_MAX_LENGTH + 1))
        assert e.value.error_code == "SESSION_ALIAS_INVALID"

    def test_update_patch_含非法别名被拒(self):
        with pytest.raises(SessionValidationError) as e:
            validate_update_input({"alias": "d 12"})
        assert e.value.error_code == "SESSION_ALIAS_INVALID"

    def test_update_patch_别名置空合法(self):
        validate_update_input({"alias": None})  # 清空别名（置空）不算非法


class TestValidateCreateInput:
    # ---- 正常路径 ----
    def test_最小合法输入(self):
        validate_create_input(name="a", platform="douyin")

    def test_最大合法输入(self):
        validate_create_input(
            name="x" * MAX_NAME_LENGTH,
            platform="custom",
            room_id="room1",
            started_at=1733300000.0,
            ended_at=1733303600.0,
        )

    def test_所有允许平台都过(self):
        for p in sorted(ALLOWED_PLATFORMS):
            validate_create_input(name="ok", platform=p)

    def test_ended_at早于started_at_非法(self):
        with pytest.raises(SessionValidationError) as excinfo:
            validate_create_input(
                name="ok", platform="douyin",
                started_at=1733303600.0, ended_at=1733300000.0,
            )
        assert excinfo.value.error_code == "SESSION_TIME_INVALID"

    # ---- 名称校验 ----
    def test_名称空串(self):
        with pytest.raises(SessionValidationError) as e:
            validate_create_input(name="", platform="douyin")
        assert e.value.error_code == "SESSION_NAME_EMPTY"

    def test_名称纯空白(self):
        with pytest.raises(SessionValidationError) as e:
            validate_create_input(name="   \t\n  ", platform="douyin")
        assert e.value.error_code == "SESSION_NAME_EMPTY"

    def test_名称超长(self):
        with pytest.raises(SessionValidationError) as e:
            validate_create_input(name="x" * (MAX_NAME_LENGTH + 1), platform="douyin")
        assert e.value.error_code == "SESSION_NAME_TOO_LONG"

    # ---- 平台校验 ----
    def test_平台不在白名单(self):
        with pytest.raises(SessionValidationError) as e:
            validate_create_input(name="ok", platform="tiktok")
        assert e.value.error_code == "SESSION_PLATFORM_INVALID"

    def test_平台空串(self):
        with pytest.raises(SessionValidationError) as e:
            validate_create_input(name="ok", platform="")
        assert e.value.error_code == "SESSION_PLATFORM_INVALID"

    def test_平台大小写不敏感(self):
        validate_create_input(name="ok", platform="Douyin")  # 正常通过（lower() 后匹配）

    # ---- 时间校验 ----
    def test_时间为负(self):
        with pytest.raises(SessionValidationError) as e:
            validate_create_input(name="ok", platform="douyin", started_at=-1.0)
        assert e.value.error_code == "SESSION_TIME_INVALID"

    def test_时间远未来(self):
        with pytest.raises(SessionValidationError) as e:
            validate_create_input(name="ok", platform="douyin", started_at=99999999999.0)
        assert e.value.error_code == "SESSION_TIME_INVALID"


class TestValidateUpdateInput:
    def test_空patch不报错(self):
        validate_update_input({})

    def test_合法patch过(self):
        validate_update_input({"name": "new", "platform": "bilibili"})

    def test_只提供started_at_ended_at不校验先后(self):
        # 只给一个时间点，不需要先后
        validate_update_input({"started_at": 100.0})

    def test_两者都给_ended早于started_非法(self):
        with pytest.raises(SessionValidationError) as e:
            validate_update_input({"started_at": 100.0, "ended_at": 50.0})
        assert e.value.error_code == "SESSION_TIME_INVALID"

    def test_patch非dict(self):
        with pytest.raises(SessionValidationError) as e:
            validate_update_input(["not", "a", "dict"])  # type: ignore[arg-type]
        assert e.value.error_code == "SESSION_BAD_PATCH"

    def test_更新空名非法(self):
        with pytest.raises(SessionValidationError) as e:
            validate_update_input({"name": ""})
        assert e.value.error_code == "SESSION_NAME_EMPTY"
