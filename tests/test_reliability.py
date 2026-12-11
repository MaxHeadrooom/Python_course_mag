import json
import logging

import pytest

from school_lab.diagnostics import correlation_id, job_event
from school_lab.reliability import RetryPolicy, TransientAnalysisError, error_kind


@pytest.mark.parametrize("code", ["schema_error", "invalid_json", "invalid_code", "invalid_report", "timeout", "worker_error", "interrupted", "unknown", None])
def test_unknown_and_permanent_errors_are_not_retryable(code: str | None) -> None:
    assert error_kind(code) == "permanent"


@pytest.mark.parametrize("code", ["dependency_unavailable", "rate_limited"])
def test_only_explicit_transient_contract_is_retryable(code: str) -> None:
    assert error_kind(TransientAnalysisError(code=code).code) == "transient"


def test_backoff_jitter_and_cap_are_deterministic() -> None:
    policy = RetryPolicy(5, 1, 3, 0.2)
    assert policy.delay(1, lambda: 0) == 0.8
    assert policy.delay(1, lambda: 1) == pytest.approx(1.2)
    assert policy.delay(2, lambda: 0.5) == 2
    assert policy.delay(3, lambda: 1) == 3
    with pytest.raises(ValueError, match="no retry"):
        policy.delay(5)
    with pytest.raises(ValueError, match="random value"):
        policy.delay(1, lambda: 2)


@pytest.mark.parametrize("max_attempts,base,cap,jitter", [(0, 1, 2, 0), (21, 1, 2, 0), (True, 1, 2, 0),
                                                        (3, -1, 2, 0), (3, 2, 1, 0), (3, 1, 2, 2),
                                                        (3, float("nan"), 2, 0), (3, 1, float("inf"), 0)])
def test_invalid_retry_configuration(max_attempts: int, base: float, cap: float, jitter: float) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts, base, cap, jitter)


def test_structured_event_has_only_safe_fields(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="school_lab.events"):
        job_event("attempt_finished", correlation=correlation_id("invalid-SECRET-TOKEN"), job_id="job-001",
                  attempt_no=1, status="failed", duration_ms=3.12,
                  error_code="SECRET-TOKEN", analyzer_version="secret://credential")
    data = json.loads(caplog.records[-1].message)
    assert set(data) == {"event", "correlation_id", "job_id", "attempt_no", "status", "duration_ms", "error_code", "analyzer_version"}
    assert data["error_code"] == "analysis_error" and data["analyzer_version"] == "unavailable"
    assert "SECRET" not in caplog.text and "credential" not in caplog.text
