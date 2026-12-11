"""进程级配置：从环境变量和 .env 读取。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./data/drugpaper.db"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="", extra="ignore")

    env: str = Field(default="dev", validation_alias=AliasChoices("DRUGPAPER_ENV", "env"))
    # 生产：postgresql+asyncpg://user:pass@host:5432/db；本地无数据库时默认用 SQLite
    database_url: str = DEFAULT_DATABASE_URL
    redis_url: str = ""
    runs_dir: Path = Path("./runs")
    models_config_path: Path = Path("config/models.yaml")
    skills_root: Path = Path("./skills")
    skills_watch_enabled: bool = True
    skills_admin_token: str = ""
    # 宿主项目的公共 prompt 片段目录（Skill manifest prompts.includes 的解析根）；
    # 目录不存在时 includes 解析会显式报错，热加载监听自动跳过。
    prompts_root: Path = Path("./prompts")
    blob_root: Path = Path("./data/blobs")
    json_file_max_bytes: int = Field(default=5 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    json_patch_max_bytes: int = Field(default=256 * 1024, ge=128, le=10 * 1024 * 1024)
    json_patch_max_operations: int = Field(default=128, ge=1, le=1024)
    json_file_max_depth: int = Field(default=64, ge=1, le=128)
    json_patch_max_changed_bytes: int = Field(default=256 * 1024, ge=128, le=100 * 1024 * 1024)
    figure_classification_auto: bool = False
    figure_classification_concurrency: int = Field(default=2, ge=1, le=8)
    figure_classification_timeout_s: float = Field(default=180, ge=1, le=180)
    figure_classification_revision: str = "1"
    # S3 兼容对象存储（MinIO）。endpoint 非空时 BlobStore 与文档目录视图都走对象存储，
    # blob_root 仅供 Skill 快照等进程内文件使用。
    s3_endpoint_url: str = Field(default="", validation_alias="S3_ENDPOINT_URL")
    s3_bucket: str = Field(default="drugpaper", validation_alias="S3_BUCKET")
    s3_access_key_id: str = Field(default="", validation_alias="S3_ACCESS_KEY_ID")
    s3_secret_access_key: str = Field(default="", validation_alias="S3_SECRET_ACCESS_KEY")
    s3_region: str = Field(default="us-east-1", validation_alias="S3_REGION")
    # 目录视图落本地时用的根目录；配置了 S3 时目录视图走对象存储，此项被忽略。
    documents_root: Path | None = None
    model_endpoint_concurrency: int = Field(default=8, ge=1, le=128)
    trace_jsonl: bool = True  # DbTracer 之外是否同时写 runs/<run_id>.jsonl
    # 远程文档解析服务（MinerU 兼容）地址；留空时 mineru_parse 工具不注册。
    # 环境变量沿用 MINERU_URL；其余 MINERU_* 为协议各阶段超时（秒）。
    mineru_base_url: str = Field(default="", validation_alias="MINERU_URL")
    mineru_poll_interval_s: float = Field(
        default=5.0, ge=0.1, le=60.0, validation_alias="MINERU_POLL_INTERVAL_S"
    )
    mineru_timeout_s: float = Field(default=1200.0, ge=1.0, le=7200.0, validation_alias="MINERU_TIMEOUT_S")
    mineru_submit_timeout_s: float = Field(default=60.0, gt=0, validation_alias="MINERU_SUBMIT_TIMEOUT_S")
    mineru_status_timeout_s: float = Field(default=30.0, gt=0, validation_alias="MINERU_STATUS_TIMEOUT_S")
    mineru_result_timeout_s: float = Field(default=120.0, gt=0, validation_alias="MINERU_RESULT_TIMEOUT_S")
    # 远程分子检测服务（YOLO 兼容，单步 POST /detect）；留空时 detect_molecules 工具不注册。
    # 环境变量沿用服务自身的 YOLO_URL / YOLO_API_KEY；YOLO_TIMEOUT_S 为单次检测的 HTTP 超时（秒）。
    yolo_base_url: str = Field(default="", validation_alias="YOLO_URL")
    yolo_api_key: str = Field(default="", validation_alias="YOLO_API_KEY")
    yolo_timeout_s: float = Field(default=120.0, gt=0, validation_alias="YOLO_TIMEOUT_S")
    # 远程分子识别服务（MolParser 兼容单步 POST /recognize）；留空时 recognize_molecules
    # 工具不注册。环境变量 MOLPARSER_URL 为规范名；历史部署曾用 MOLPARSER_BASE_URL
    # （如 .env 遗留旧名），两种命名均可读入。
    molparser_base_url: str = Field(
        default="", validation_alias=AliasChoices("MOLPARSER_URL", "MOLPARSER_BASE_URL")
    )
    molparser_timeout_s: float = Field(default=60.0, gt=0, validation_alias="MOLPARSER_TIMEOUT_S")

    @field_validator("database_url", mode="before")
    @classmethod
    def _db_default(cls, v: object) -> object:
        # `.env` 里留空的 `DATABASE_URL=` 视为未配置
        return DEFAULT_DATABASE_URL if v is None or (isinstance(v, str) and not v.strip()) else v

    @field_validator("blob_root", "runs_dir", mode="before")
    @classmethod
    def _path_default(cls, v: object, info: ValidationInfo) -> object:
        if v is None or (isinstance(v, str) and not v.strip()):
            return {"blob_root": Path("./data/blobs"), "runs_dir": Path("./runs")}[
                info.field_name or "blob_root"
            ]
        return v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
