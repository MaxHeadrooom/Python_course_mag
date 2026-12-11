import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import make_url

from .jobs import ExecutorConfig, JobServiceError
from .reliability import RetryPolicy


@dataclass(frozen=True, slots=True)
class BackendSettings:
    database_url: str = field(repr=False)
    auth_file: Path = Path("data/local/auth.json")
    assignments_file: Path = Path("data/lr2/assignments.json")
    database_schema: str = "public"
    executor: ExecutorConfig = field(default_factory=ExecutorConfig)
    poll_interval: float = 0.1
    retry: RetryPolicy = field(default_factory=RetryPolicy)

    def __post_init__(self) -> None:
        try:
            url = make_url(self.database_url)
        except Exception as exc:
            raise JobServiceError("invalid_config", "Invalid database URL") from exc
        if url.drivername != "postgresql+asyncpg":
            raise JobServiceError("invalid_config", "Backend requires postgresql+asyncpg")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", self.database_schema):
            raise JobServiceError("invalid_config", "Invalid database schema")
        if not math.isfinite(self.poll_interval) or self.poll_interval <= 0:
            raise JobServiceError("invalid_config", "poll_interval must be finite and positive")

    @classmethod
    def from_env(cls) -> "BackendSettings":
        load_dotenv(Path("data/local/backend.env"), override=False)
        url = os.environ.get("SCHOOL_LAB_DATABASE_URL")
        if not url:
            raise JobServiceError("invalid_config", "Set SCHOOL_LAB_DATABASE_URL")
        return cls(
            database_url=url,
            auth_file=Path(os.environ.get("SCHOOL_LAB_AUTH_FILE", "data/local/auth.json")),
            assignments_file=Path(os.environ.get("SCHOOL_LAB_ASSIGNMENTS_FILE", "data/lr2/assignments.json")),
            database_schema=os.environ.get("SCHOOL_LAB_DB_SCHEMA", "public"),
            executor=ExecutorConfig(
                int(os.environ.get("SCHOOL_LAB_CONCURRENCY", "3")),
                int(os.environ.get("SCHOOL_LAB_QUEUE_LIMIT", "20")),
                float(os.environ.get("SCHOOL_LAB_TIMEOUT", "30")),
            ),
            retry=RetryPolicy(
                int(os.environ.get("SCHOOL_LAB_MAX_ATTEMPTS", "3")),
                float(os.environ.get("SCHOOL_LAB_BACKOFF", "0.1")),
                float(os.environ.get("SCHOOL_LAB_BACKOFF_CAP", "5")),
                float(os.environ.get("SCHOOL_LAB_JITTER", "0.2")),
            ),
        )
