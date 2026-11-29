from collections.abc import Generator, Mapping
from dataclasses import dataclass, replace

from .comparison import ComparisonConfig, FeatureCache, PreparedSubmission
from .errors import SubmissionError
from .models import Assignment
from .parser import parse_submission
from .sources import SubmissionSource


@dataclass(frozen=True, slots=True)
class InputIssue:
    line_no: int
    code: str
    field: str
    message: str


def read_features(
    source: SubmissionSource,
    assignments: Mapping[str, Assignment],
    config: ComparisonConfig,
    cache: FeatureCache,
) -> Generator[PreparedSubmission | InputIssue, None, None]:
    """Ленивый read -> validate -> features. Потребитель закрывает генератор при выходе."""
    with source.open() as records:
        for record in records:
            try:
                submission = parse_submission(record.raw)
                assignment = assignments.get(submission.assignment_id)
                if assignment is None:
                    raise SubmissionError(
                        "schema_error", "assignment_id", "unknown assignment"
                    )
            except SubmissionError as exc:
                yield InputIssue(record.line_no, exc.code, exc.field, exc.message)
                continue
            yield replace(
                cache.prepare(submission, assignment, config), line_no=record.line_no
            )
