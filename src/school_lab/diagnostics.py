"""Журнал по allowlist: никакого payload и traceback произвольного анализатора."""

import json
import logging
import re
import uuid

from .jobs import JobStatus

LOGGER = logging.getLogger("school_lab.events")
SAFE_CODES = frozenset({"dependency_unavailable", "rate_limited", "analysis_error", "invalid_report",
                        "timeout", "cancelled", "interrupted", "persistence_error", "worker_error",
                        "config_incompatible", "unknown_analyzer", "retry_exhausted", "database_unavailable",
                        "schema_error", "invalid_code", "invalid_json", "unsupported_version", "invalid_request"})


def correlation_id(value: str | None = None) -> str:
    try:
        return str(uuid.UUID(value)) if value else str(uuid.uuid4())
    except ValueError:
        return str(uuid.uuid4())


def configure_events() -> None:
    LOGGER.disabled = False
    LOGGER.setLevel(logging.INFO)
    if not LOGGER.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        LOGGER.addHandler(handler)


def job_event(event: str, *, correlation: str, job_id: str, attempt_no: int,
              status: JobStatus, duration_ms: float, error_code: str | None,
              analyzer_version: str) -> None:
    LOGGER.info(json.dumps({
        "event": event, "correlation_id": correlation, "job_id": job_id,
        "attempt_no": attempt_no, "status": status, "duration_ms": round(max(0, duration_ms), 3),
        "error_code": error_code if error_code in SAFE_CODES else "analysis_error" if error_code else None,
        "analyzer_version": analyzer_version if re.fullmatch(r"[0-9][0-9A-Za-z.+_-]{0,99}", analyzer_version) else "unavailable",
    }, ensure_ascii=False))
