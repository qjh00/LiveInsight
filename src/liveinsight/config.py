"""应用配置：白名单环境变量 + 本地 .env，路径解析相对项目根，密钥不落日志。

设计原则（架构 AM-19）：
- 只认白名单键，extra 键被忽略（extra="ignore"）。
- .env 从项目根读取，不覆盖已存在的真实环境变量。
- 数据/备份/日志目录默认在项目工作区下，不写 C 盘。
- 密钥（MODEL_API_KEY）用 SecretStr，__repr__ 自动掩码。
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

# 视为回环（loopback，仅本机可访问）的地址
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _default_project_root() -> Path:
    # src/liveinsight/config.py -> 上两级为项目根
    return Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,  # 不默认从 CWD 读；由 get_settings 显式指定 project_root/.env
        env_file_encoding="utf-8",
        extra="ignore",  # 白名单：仅声明字段被接受
        case_sensitive=False,
        populate_by_name=True,  # 测试可按字段名传参
    )

    # ---- 路径与基础 ----
    project_root: Path = Field(default_factory=_default_project_root, validation_alias="LIVEINSIGHT_PROJECT_ROOT")
    host: str = Field(default=DEFAULT_HOST, validation_alias="LIVEINSIGHT_HOST")
    port: int = Field(default=DEFAULT_PORT, validation_alias="LIVEINSIGHT_PORT")
    env: Literal["dev", "test", "prod"] = Field(default="dev", validation_alias="LIVEINSIGHT_ENV")
    log_level: str = Field(default="INFO", validation_alias="LIVEINSIGHT_LOG_LEVEL")

    # ---- 目录（相对路径会被解析到 project_root 下）----
    data_dir: Path = Field(default=Path("data"), validation_alias="LIVEINSIGHT_DATA_DIR")
    backup_dir: Path = Field(default=Path("backup"), validation_alias="LIVEINSIGHT_BACKUP_DIR")
    log_dir: Path = Field(default=Path("data/logs"), validation_alias="LIVEINSIGHT_LOG_DIR")
    db_path: Path = Field(default=Path("data/liveinsight.db"), validation_alias="LIVEINSIGHT_DB_PATH")
    # DEV-35 ENT-T5：非空时优先用此 URL（支持 postgresql:// / mysql://），否则回退 SQLite db_path
    db_url: str | None = Field(default=None, validation_alias="DB_URL")

    # ---- 模型（可选；缺省时应用可启动但分析不可用）----
    model_base_url: str | None = Field(default=None, validation_alias="MODEL_BASE_URL")
    model_api_key: SecretStr | None = Field(default=None, validation_alias="MODEL_API_KEY")
    model_name: str | None = Field(default=None, validation_alias="MODEL_NAME")
    model_provider: str | None = Field(default=None, validation_alias="MODEL_PROVIDER")
    model_timeout: float = Field(default=60.0, validation_alias="MODEL_TIMEOUT")
    model_temperature: float = Field(default=0.3, validation_alias="MODEL_TEMPERATURE")
    model_max_output_tokens: int = Field(default=2048, validation_alias="MODEL_MAX_OUTPUT_TOKENS")

    # ---- 飞书 IM 渠道（DEV-29 S2/S3）----
    lark_app_id: str = Field(default="", validation_alias="LARK_APP_ID")
    lark_app_secret: SecretStr | None = Field(default=None, validation_alias="LARK_APP_SECRET")
    # 逗号分隔 open_id 原文；解析在 lark_allowed_user_ids()。
    # 不能声明成 list[str]：pydantic-settings 对复杂类型环境变量先做 JSON 解码，
    # 逗号分隔写法会 SettingsError 直接让应用启动失败（实测验证）。
    lark_allowed_users: str = Field(default="", validation_alias="LARK_ALLOWED_USERS")

    # ---- 渠道启用选择（DEV-29 S4 REQ-29-04）----
    # 逗号分隔渠道名（lark/terminal）；未配置默认 lark（保持现状）；none = 不启动任何 IM 渠道。
    im_channels: str = Field(default="lark", validation_alias="IM_CHANNELS")

    # 分块参数（DEV-11 分块规划）
    analysis_chunk_target: int = Field(default=1000, validation_alias="ANALYSIS_CHUNK_TARGET")
    analysis_chunk_cap: int = Field(default=1200, validation_alias="ANALYSIS_CHUNK_CAP")
    analysis_chunk_max_count: int = Field(default=20, validation_alias="ANALYSIS_CHUNK_MAX_COUNT")
    analysis_map_concurrency: int = Field(default=3, validation_alias="ANALYSIS_MAP_CONCURRENCY")

    # ---- 安全 ----
    allow_non_loopback: bool = Field(default=False, validation_alias="LIVEINSIGHT_ALLOW_NON_LOOPBACK")

    # ---- P1 真实采集合规开关（FR-COL-001）----
    # 合规前置：平台条款/风控/隐私风险未确认时，默认关闭。
    # 关闭时采集路由全部返回 403 COLLECTION_DISABLED。
    allow_real_collection: bool = Field(default=False, validation_alias="LIVEINSIGHT_ALLOW_REAL_COLLECTION")

    # ---- P1 真实采集器配置（FR-COL-002）----
    # collector_room_url：采集的目标直播间 URL（B站/Bilibili 先实现）
    collector_room_url: str = Field(default="", validation_alias="LIVEINSIGHT_COLLECTOR_ROOM_URL")
    # collector_platform：平台标识（bilibili / douyin / kuaishou）——决定 WS 协议解析分支
    collector_platform: str = Field(default="bilibili", validation_alias="LIVEINSIGHT_COLLECTOR_PLATFORM")
    # collector_headless：是否无头浏览器运行；默认 False（有头便于调试、降低风控）
    collector_headless: bool = Field(default=False, validation_alias="LIVEINSIGHT_COLLECTOR_HEADLESS")
    # collector_user_data_dir：Playwright 持久化 profile 目录（留空则临时 profile；用于复用登录态）
    collector_user_data_dir: str = Field(default="", validation_alias="LIVEINSIGHT_COLLECTOR_USER_DATA_DIR")
    # collector_browser_channel：浏览器渠道（chromium / msedge / chrome）；默认空=自动选（Playwright 自带或系统 Edge 兜底）
    collector_browser_channel: str = Field(default="", validation_alias="LIVEINSIGHT_COLLECTOR_BROWSER_CHANNEL")
    # collector_provider：采集器提供者选择。
    #   "auto"        合规 on + room_url 非空 → Playwright，否则 Fake（安全默认，零回归破坏）
    #   "fake"        强制 FakeCollector（测试/骨架）
    #   "playwright"  强制 PlaywrightCollector（即使 room_url 空也启动——由 start_collection 动态传入）
    collector_provider: str = Field(default="auto", validation_alias="LIVEINSIGHT_COLLECTOR_PROVIDER")
    allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:8765",
            "http://localhost:8765",
        ],
        validation_alias="LIVEINSIGHT_ALLOWED_ORIGINS",
    )

    def effective_allowed_origins(self) -> frozenset[str]:
        """把 allowed_origins 规范化为 frozenset，补上当前 host:port 的回环变体。"""
        base = set(self.allowed_origins or [])
        extra = {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}
        return frozenset(base | extra)

    @field_validator("port")
    @classmethod
    def _validate_port(cls, v: int) -> int:
        if not (1 <= v <= 65535):
            raise ValueError("端口必须在 1-65535 之间")
        return v

    @model_validator(mode="after")
    def _resolve_paths(self) -> "Settings":
        root = self.project_root.resolve()
        self.project_root = root
        for name in ("data_dir", "backup_dir", "log_dir"):
            p: Path = getattr(self, name)
            if not p.is_absolute():
                setattr(self, name, (root / p).resolve())
        if not self.db_path.is_absolute():
            self.db_path = (root / self.db_path).resolve()
        return self

    def binding_is_loopback(self) -> bool:
        return self.host.strip().lower() in _LOOPBACK_HOSTS

    def model_is_configured(self) -> bool:
        return bool(self.model_base_url) and bool(self.model_api_key)

    def lark_allowed_user_ids(self) -> frozenset[str]:
        """LARK_ALLOWED_USERS（逗号分隔 open_id）解析为白名单集合；空/全空白 → 空集（fail-closed）。"""
        return frozenset(x.strip() for x in self.lark_allowed_users.split(",") if x.strip())

    def im_channel_names(self) -> list[str]:
        """IM_CHANNELS 解析为渠道名列表；未配置/空 → 默认 ["lark"]（保持现状）。"""
        raw = (self.im_channels or "").strip()
        if not raw:
            return ["lark"]
        return [x.strip().lower() for x in raw.split(",") if x.strip()]


def get_settings(project_root: Path | None = None) -> Settings:
    """加载配置：优先真实环境变量，其次 project_root/.env，最后默认值。"""
    root = (project_root or _default_project_root()).resolve()
    env_file = root / ".env"
    return Settings(
        _env_file=str(env_file) if env_file.exists() else None,
        project_root=root,
    )
