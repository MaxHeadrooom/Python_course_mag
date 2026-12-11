import hashlib
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .backend_settings import BackendSettings
from .jobs import JobServiceError


class Base(DeclarativeBase):
    pass


class SubmissionRow(Base):
    __tablename__ = "submissions"

    submission_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    student_id: Mapped[str] = mapped_column(String(200), index=True)
    assignment_id: Mapped[str] = mapped_column(String(200), index=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)


class JobRow(Base):
    __tablename__ = "analysis_jobs"
    __table_args__ = (
        UniqueConstraint("idempotency_scope", "idempotency_key", name="uq_jobs_idempotency"),
        UniqueConstraint("submission_hash", "analyzer_id", "config_hash", "attempt_no", name="uq_jobs_attempt"),
        CheckConstraint("status IN ('pending','running','succeeded','failed','cancelled','timed_out')", name="ck_jobs_status"),
        CheckConstraint("attempt_no > 0", name="ck_jobs_attempt"),
        CheckConstraint("timeout_seconds > 0 AND timeout_seconds < 'Infinity'::double precision", name="ck_jobs_timeout"),
        CheckConstraint("(status = 'succeeded') = (report_id IS NOT NULL)", name="ck_jobs_success_report"),
        CheckConstraint("(status IN ('pending','running')) = (finished_at IS NULL)", name="ck_jobs_finished"),
        CheckConstraint("status != 'pending' OR started_at IS NULL", name="ck_jobs_pending_start"),
        CheckConstraint("status NOT IN ('running','succeeded','failed','timed_out') OR started_at IS NOT NULL", name="ck_jobs_started"),
    )

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.submission_id"), index=True)
    submission_hash: Mapped[str] = mapped_column(String(64))
    analyzer_id: Mapped[str] = mapped_column(String(100))
    analyzer_version: Mapped[str] = mapped_column(String(100))
    config_hash: Mapped[str] = mapped_column(String(64))
    context_payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    idempotency_scope: Mapped[str] = mapped_column(String(300))
    idempotency_key: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), index=True)
    attempt_no: Mapped[int] = mapped_column(Integer)
    timeout_seconds: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    report_id: Mapped[str | None] = mapped_column(
        ForeignKey("analysis_reports.report_id", use_alter=True, name="fk_jobs_report")
    )
    error_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    correlation_id: Mapped[str] = mapped_column(String(36), server_default=text("'00000000-0000-0000-0000-000000000000'"))
    retry_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{\"max_attempts\": 1,\"base_seconds\": 0.1,\"cap_seconds\": 5.0,\"jitter\": 0.2}'::jsonb"))
    recovery_safe: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class AttemptRow(Base):
    __tablename__ = "execution_attempts"
    __table_args__ = (
        CheckConstraint("attempt_no > 0", name="ck_execution_attempt_no"),
        CheckConstraint("status IN ('running','succeeded','failed','cancelled','timed_out','interrupted')", name="ck_execution_status"),
        CheckConstraint("(status = 'running') = (finished_at IS NULL)", name="ck_execution_finished"),
        CheckConstraint("duration_ms >= 0", name="ck_execution_duration"),
    )

    job_id: Mapped[str] = mapped_column(ForeignKey("analysis_jobs.job_id"), primary_key=True)
    attempt_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(20))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[float] = mapped_column(Float, default=0)
    error_code: Mapped[str | None] = mapped_column(String(100))
    retryable: Mapped[bool] = mapped_column(Boolean, default=False)


class ReportRow(Base):
    __tablename__ = "analysis_reports"

    report_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("analysis_jobs.job_id"), unique=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)


class DecisionRow(Base):
    __tablename__ = "teacher_decisions"
    __table_args__ = (
        CheckConstraint("outcome IN ('no_issue','needs_clarification','policy_violation')", name="ck_decision_outcome"),
        CheckConstraint("outcome != 'policy_violation' OR length(btrim(rationale, E' \\t\\n\\r')) > 0", name="ck_decision_rationale"),
    )

    decision_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    report_id: Mapped[str] = mapped_column(ForeignKey("analysis_reports.report_id"), index=True)
    teacher_id: Mapped[str] = mapped_column(String(200))
    outcome: Mapped[str] = mapped_column(String(30))
    rationale: Mapped[str] = mapped_column(String(10000))
    feedback: Mapped[str] = mapped_column(String(10000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Database:
    def __init__(self, settings: BackendSettings) -> None:
        self.settings = settings
        self.engine = create_async_engine(
            settings.database_url, pool_pre_ping=True, hide_parameters=True,
            pool_size=settings.executor.concurrency_limit + 5,
            connect_args={"server_settings": {"search_path": settings.database_schema}, "timeout": 5, "command_timeout": 15},
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    def lock_key(self, name: str) -> int:
        raw = f"school-lab:{self.settings.database_schema}:{name}".encode()
        return int.from_bytes(hashlib.sha256(raw).digest()[:8], "big", signed=True)

    async def acquire_owner(self) -> AsyncConnection:
        connection = await self.engine.connect()
        try:
            acquired = await connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": self.lock_key("owner")})
            await connection.commit()
            if not acquired:
                raise JobServiceError("already_running", "One backend process per database schema is supported")
            return connection
        except BaseException:
            await connection.close()
            raise

    async def release_owner(self, connection: AsyncConnection) -> None:
        try:
            await connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": self.lock_key("owner")})
            await connection.commit()
        finally:
            await connection.close()
