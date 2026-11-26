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
    blob_root: Path = Path("./data/blobs")
    model_endpoint_concurrency: int = Field(default=8, ge=1, le=128)
    trace_jsonl: bool = True  # DbTracer 之外是否同时写 runs/<run_id>.jsonl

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
