import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from pydantic import TypeAdapter

from .jobs import JobServiceError
from .models import Submission


@dataclass(frozen=True, slots=True)
class Principal:
    principal_id: str
    role: Literal["student", "teacher"]
    student_id: str | None = None
    assignment_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.principal_id.strip():
            raise ValueError("principal_id must be nonempty")
        if self.role == "student" and (not self.student_id or not self.student_id.strip()):
            raise ValueError("student requires student_id")
        if self.role == "teacher" and (self.student_id is not None or not self.assignment_ids):
            raise ValueError("teacher requires assignments and no student_id")
        if any(not value.strip() for value in self.assignment_ids):
            raise ValueError("assignment ids must be nonempty")

    @property
    def scope(self) -> str:
        return f"{self.role}:{self.principal_id}"

    def can_access(self, submission: Submission) -> bool:
        if self.role == "student":
            return self.student_id == submission.student_id
        return submission.assignment_id in self.assignment_ids


class TestAuthAdapter:
    """Учебные фиксированные токены из локальной конфигурации, не account management."""

    __test__ = False

    def __init__(self, tokens: Mapping[str, Principal]) -> None:
        if not tokens or any(not token or token.strip() != token for token in tokens):
            raise JobServiceError("invalid_config", "auth tokens must be nonempty")
        self._tokens = MappingProxyType(dict(tokens))

    def authenticate(self, token: str) -> Principal:
        principal = self._tokens.get(token)
        if principal is None:
            raise JobServiceError("unauthorized", "Authentication required")
        return principal

    @classmethod
    def load(cls, path: Path) -> "TestAuthAdapter":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or set(data) != {"tokens"}:
                raise ValueError("invalid auth shape")
            tokens = TypeAdapter(dict[str, Principal]).validate_python(data["tokens"])
            return cls(tokens)
        except (OSError, ValueError, TypeError):
            # Не включать токены и вход ValidationError в сообщение/traceback API.
            raise JobServiceError("invalid_config", "Cannot load local auth configuration") from None
