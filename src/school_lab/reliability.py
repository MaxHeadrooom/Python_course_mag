"""Явные безопасные отказы и конечная политика повторов."""

import math
import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from .jobs import JobServiceError

TRANSIENT_CODES = frozenset({"dependency_unavailable", "rate_limited"})


class TransientAnalysisError(JobServiceError):
    """Адаптер гарантирует, что повтор безопасен (или внешняя операция идемпотентна)."""

    def __init__(self, message: str = "Dependency unavailable", *, code: str = "dependency_unavailable") -> None:
        if code not in TRANSIENT_CODES:
            raise ValueError("unsupported transient code")
        super().__init__(code, message)


def error_kind(code: str | None) -> Literal["transient", "permanent"]:
    return "transient" if code in TRANSIENT_CODES else "permanent"


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3  # включая первый вызов
    base_seconds: float = 0.1
    cap_seconds: float = 5.0
    jitter: float = 0.2

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20")
        for value in (self.base_seconds, self.cap_seconds, self.jitter):
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("retry parameters must be finite and nonnegative")
        if self.cap_seconds < self.base_seconds or self.cap_seconds > 3600 or self.jitter > 1:
            raise ValueError("invalid retry cap or jitter")

    def delay(self, attempt_no: int, random_value: Callable[[], float] = random.random) -> float:
        if type(attempt_no) is not int or not 1 <= attempt_no < self.max_attempts:
            raise ValueError("no retry available")
        sample = random_value()
        if not math.isfinite(sample) or not 0 <= sample <= 1:
            raise ValueError("random value must be in [0, 1]")
        backoff = min(self.cap_seconds, self.base_seconds * 2 ** (attempt_no - 1))
        # Ограниченный симметричный jitter; cap соблюдается и после него.
        return float(min(self.cap_seconds, backoff * (1 - self.jitter + 2 * self.jitter * sample)))
