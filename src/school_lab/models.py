from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class AIDeclaration:
    used: bool
    tool: str | None
    purpose: str | None
    verified_by_student: bool


@dataclass(frozen=True, slots=True)
class Submission:
    schema_version: int
    submission_id: str
    student_id: str
    assignment_id: str
    submitted_at: str
    text: str
    code: str
    template_id: str | None
    ai_declaration: AIDeclaration


@dataclass(frozen=True, slots=True)
class Assignment:
    assignment_id: str
    allowed_template: str
    requirements: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Evidence:
    submission_id: str
    field: Literal["text", "code"]
    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class Finding:
    kind: Literal["similarity", "rubric_feedback", "processing_error"]
    score: float | None
    evidence: tuple[Evidence, ...]
    explanation: str


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    report_id: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    analyzer_version: str
    config_hash: str
    findings: tuple[Finding, ...]
    created_at: str
    review_required: bool


DecisionOutcome = Literal["no_issue", "needs_clarification", "policy_violation"]


@dataclass(frozen=True, slots=True)
class TeacherDecision:
    decision_id: str
    report_id: str
    teacher_id: str
    outcome: DecisionOutcome
    rationale: str
    created_at: str
    feedback: str = ""  # явно опубликованный студенту текст; rationale остаётся внутренним

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.decision_id, self.report_id, self.teacher_id, self.created_at)):
            raise ValueError("decision identity must be nonempty")
        if self.outcome not in {"no_issue", "needs_clarification", "policy_violation"}:
            raise ValueError("unknown decision outcome")
        if self.outcome == "policy_violation" and not self.rationale.strip():
            raise ValueError("policy_violation requires rationale")


@dataclass(frozen=True, slots=True)
class StudentFeedback:
    decision_id: str
    report_id: str
    outcome: DecisionOutcome
    feedback: str
    created_at: str
