"""服务端配置。

设计约束（沿用旧项目经验，写入新项目基线）：
- 读取配置**不连接数据库、不执行任何初始化**；连接与建表由显式命令触发。
- 密钥一律用 ``SecretStr``，不落日志、不进错误信息。
- 开发期允许 HTTP 回环来源；生产期强制 HTTPS 与安全 Cookie。
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_ROOT.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    environment: Literal["development", "production"] = "development"

    # ---- MySQL（业务库）----
    mysql_host: str = "127.0.0.1"
    mysql_port: int = Field(default=3306, ge=1, le=65535)
    mysql_database: str = "grid_insight"
    mysql_username: str = "grid_insight"
    mysql_password: SecretStr = Field(default_factory=lambda: SecretStr(""))
    mysql_connect_timeout_seconds: int = Field(default=5, ge=1, le=30)
    pool_size: int = Field(default=5, ge=1, le=20)

    # ---- Neo4j（图谱投影）----
    neo4j_uri: str = "bolt://127.0.0.1:17687"
    neo4j_username: str = "neo4j"
    neo4j_password: SecretStr = Field(default_factory=lambda: SecretStr(""))
    neo4j_database: str = "neo4j"
    neo4j_timeout_seconds: float = Field(default=10, gt=0, le=120)

    # ---- 会话与安全 ----
    session_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    session_cookie_name: str = Field(
        default="grid_session", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"
    )
    cookie_secure: bool = False
    # 显式的临时开关：允许“明文 HTTP + 非回环来源”（如直接用公网 IP:端口访问）。
    # 默认关闭；仅用于临时验收，生产环境不得开启。
    allow_insecure_remote_origins: bool = False
    graph_cursor_secret: SecretStr = Field(default_factory=lambda: SecretStr(""))
    allowed_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    login_max_attempts: int = Field(default=5, ge=1, le=100)
    login_window_seconds: int = Field(default=60, ge=1, le=3600)
    docs_enabled: bool | None = None

    # ---- 运行时路径 ----
    runtime_root: Path = PROJECT_ROOT / "runtime"
    schema_root: Path = PROJECT_ROOT / "data" / "schema"
    acquisition_root: Path = PROJECT_ROOT / "data" / "acquisition"

    # ---- 外部服务（问答 / 向量 / 视觉）----
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    llm_timeout_seconds: float = Field(default=60, gt=0, le=300)
    embedding_base_url: str = ""
    embedding_model: str = ""
    embedding_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    embedding_timeout_seconds: float = Field(default=30, gt=0, le=180)
    vision_base_url: str = ""
    vision_model: str = ""
    vision_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    vision_timeout_seconds: float = Field(default=25, gt=0, le=120)
    # ---- 多模态向量（图文同空间检索，未配置时回退文本向量+词面）----
    multimodal_base_url: str = ""
    multimodal_model: str = ""
    multimodal_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    multimodal_timeout_seconds: float = Field(default=60, gt=0, le=300)
    multimodal_similarity_threshold: float = Field(default=0.35, ge=-1.0, le=1.0)

    image_max_count: int = Field(default=4, ge=1, le=16)
    image_max_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)
    qa_context_max_chars: int = Field(default=24000, ge=2000, le=120000)

    # ---- 文档与抽取 ----
    upload_max_bytes: int = Field(default=50 * 1024 * 1024, ge=1024, le=200 * 1024 * 1024)
    upload_max_pages: int = Field(default=200, ge=1, le=1000)
    document_max_text_chars: int = Field(default=120000, ge=100, le=500000)
    document_parse_timeout_seconds: float = Field(default=45, gt=0, le=300)
    extraction_timeout_seconds: float = Field(default=120, gt=0, le=600)
    worker_lease_seconds: int = Field(default=300, ge=30, le=1800)

    # ---- 采集管线 ----
    collection_quarantine_root: Path = PROJECT_ROOT / "runtime" / "collection" / "quarantine"
    collection_manifest_root: Path = PROJECT_ROOT / "runtime" / "collection" / "manifests"
    collection_user_agent: str = "grid-insight-research/0.1 (+academic prototype; contact: local operator)"
    collection_max_bytes: int = Field(default=64 * 1024 * 1024, ge=1024, le=512 * 1024 * 1024)
    collection_same_host_delay_seconds: float = Field(default=3.0, ge=0.0, le=300.0)
    collection_robots_enabled: bool = True

    # ---- 诊断 Agent ----
    agent_enabled: bool = False
    agent_max_rounds: int = Field(default=8, ge=1, le=20)
    agent_max_tool_calls: int = Field(default=12, ge=1, le=40)

    # ---------------- 校验 ----------------

    @field_validator("neo4j_uri")
    @classmethod
    def _graph_uri(cls, value: str) -> str:
        try:
            parts = urlsplit(value)
            port = parts.port
        except ValueError as exc:
            raise ValueError("invalid Neo4j URI") from exc
        if (
            value != value.strip()
            or any(ord(c) < 32 for c in value)
            or parts.scheme not in {"bolt", "bolt+s", "bolt+ssc", "neo4j", "neo4j+s", "neo4j+ssc"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.path
            or parts.query
            or parts.fragment
            or port == 0
        ):
            raise ValueError("Neo4j URI must contain only scheme, host and optional port")
        return value

    @field_validator(
        "neo4j_username", "neo4j_database", "mysql_host", "mysql_database", "mysql_username"
    )
    @classmethod
    def _identifier(cls, value: str) -> str:
        if not value or value != value.strip() or "\x00" in value:
            raise ValueError("database identifier must be nonempty without surrounding whitespace")
        if re.search(r"[\s`\"';]", value):
            raise ValueError("database identifier must not contain whitespace or quote characters")
        return value

    @field_validator("llm_base_url", "embedding_base_url", "vision_base_url", "multimodal_base_url")
    @classmethod
    def _service_endpoint(cls, value: str) -> str:
        if not value:
            return value
        try:
            parts = urlsplit(value)
            port = parts.port
        except ValueError as exc:
            raise ValueError("invalid service URL") from exc
        if (
            value != value.strip()
            or parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or port == 0
            or (parts.scheme == "http" and parts.hostname not in {"localhost", "127.0.0.1", "::1"})
        ):
            raise ValueError(
                "external service requires HTTPS or an explicit loopback HTTP address without credentials"
            )
        return value.rstrip("/")

    @field_validator("llm_model", "embedding_model", "vision_model", "multimodal_model")
    @classmethod
    def _model_name(cls, value: str) -> str:
        if value != value.strip() or len(value) > 256 or any(ord(c) < 32 for c in value):
            raise ValueError("invalid model identifier")
        return value

    @field_validator("allowed_origins")
    @classmethod
    def _explicit_origins(cls, origins: list[str]) -> list[str]:
        if not origins:
            raise ValueError("at least one explicit origin is required")
        normalized: list[str] = []
        for origin in origins:
            try:
                parts = urlsplit(origin)
                port = parts.port
            except (TypeError, ValueError) as exc:
                raise ValueError("invalid origin") from exc
            if (
                origin != origin.strip()
                or parts.scheme not in {"http", "https"}
                or not parts.hostname
                or "*" in origin
                or parts.username is not None
                or parts.password is not None
                or parts.path
                or parts.query
                or parts.fragment
            ):
                raise ValueError("origin must contain an explicit http(s) scheme, host and optional port")
            if port is not None and port <= 0:
                raise ValueError("invalid origin port")
            normalized.append(origin)
        if len(set(normalized)) != len(normalized):
            raise ValueError("duplicate origins")
        return normalized

    @model_validator(mode="after")
    def _deployment_boundary(self):
        if self.environment == "production":
            if not self.cookie_secure:
                raise ValueError("production requires secure cookies")
            if self.allow_insecure_remote_origins:
                raise ValueError("production does not allow insecure remote origins")
            if any(urlsplit(origin).scheme != "https" for origin in self.allowed_origins):
                raise ValueError("production requires HTTPS origins")
        elif not self.cookie_secure:
            if any(
                urlsplit(origin).hostname not in {"localhost", "127.0.0.1", "::1"}
                for origin in self.allowed_origins
            ) and not self.allow_insecure_remote_origins:
                raise ValueError(
                    "insecure development cookies are allowed only for loopback origins"
                    " (set ALLOW_INSECURE_REMOTE_ORIGINS=true for a temporary plain-HTTP deployment)"
                )
        if self.docs_enabled is None:
            self.docs_enabled = self.environment == "development"
        return self

    # ---------------- 派生属性 ----------------

    @property
    def mysql_configured(self) -> bool:
        return bool(self.mysql_password.get_secret_value())

    @property
    def neo4j_configured(self) -> bool:
        return bool(self.neo4j_password.get_secret_value())

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_model and self.llm_api_key.get_secret_value())

    @property
    def embedding_configured(self) -> bool:
        return bool(
            self.embedding_base_url
            and self.embedding_model
            and self.embedding_api_key.get_secret_value()
        )

    @property
    def multimodal_configured(self) -> bool:
        return bool(
            self.multimodal_base_url
            and self.multimodal_model
            and self.multimodal_api_key.get_secret_value()
        )

    @property
    def vision_configured(self) -> bool:
        return bool(
            self.vision_base_url
            and self.vision_model
            and self.vision_api_key.get_secret_value()
        )


_settings: Settings | None = None


def get_settings() -> Settings:
    """返回进程内单例配置。首次调用读取 .env；不连接任何外部服务。"""

    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reload_settings() -> Settings:
    """重新读取配置（测试用）。"""

    global _settings
    _settings = Settings()
    return _settings
