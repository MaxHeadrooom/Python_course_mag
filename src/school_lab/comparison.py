import math
from dataclasses import asdict, dataclass

from .errors import AnalysisFailure
from .features import CodeFeatures, Trigram, TrigramOccurrence, extract_features
from .hashing import stable_hash, submission_hash
from .models import Assignment, Evidence, Submission
from .similarity import jaccard


@dataclass(frozen=True, slots=True)
class ComparisonConfig:
    method: str = "token"
    threshold: float = 0.5
    analyzer_version: str = "2.0"
    template_version: str = "1"
    index_version: str = "1"
    evidence_limit: int = 5

    def __post_init__(self) -> None:
        if self.method not in {"token", "ast"}:
            raise AnalysisFailure("method must be token or ast")
        if type(self.threshold) not in (int, float):
            raise AnalysisFailure("threshold must be a number")
        if not math.isfinite(self.threshold) or not 0 < self.threshold <= 1:
            raise AnalysisFailure("threshold must be finite and in (0, 1]")
        if type(self.evidence_limit) is not int or self.evidence_limit < 0:
            raise AnalysisFailure("evidence_limit must be a nonnegative integer")
        for value in (self.analyzer_version, self.template_version, self.index_version):
            if not isinstance(value, str) or not value.strip():
                raise AnalysisFailure("version must be a nonempty string")

    def config_hash(self, assignment: Assignment) -> str:
        return stable_hash(
            {"config": asdict(self), "assignment": asdict(assignment), "n": 3}
        )


@dataclass(frozen=True, slots=True)
class PreparedSubmission:
    submission: Submission
    content_hash: str
    config_hash: str
    features: CodeFeatures
    values: frozenset[Trigram]
    line_no: int = 0


@dataclass(frozen=True, slots=True)
class PairEvidence:
    feature: Trigram
    left: Evidence
    right: Evidence


@dataclass(frozen=True, slots=True)
class PairReport:
    left_id: str
    right_id: str
    left_hash: str
    right_hash: str
    method: str
    analyzer_version: str
    template_version: str
    index_version: str
    config_hash: str
    score: float | None
    status: str
    evidence: tuple[PairEvidence, ...]
    left_template_lines: tuple[int, ...]
    right_template_lines: tuple[int, ...]
    review_required: bool
    explanation: str


class FeatureCache:
    def __init__(self) -> None:
        self._items: dict[tuple[str, str], CodeFeatures] = {}
        self.hits = 0
        self.misses = 0

    def prepare(
        self, submission: Submission, assignment: Assignment, config: ComparisonConfig
    ) -> PreparedSubmission:
        content_hash = submission_hash(submission)
        config_hash = config.config_hash(assignment)
        key = (content_hash, config_hash)
        features = self._items.get(key)
        if features is None:
            self.misses += 1
            features = extract_features(
                submission.code, assignment.allowed_template, config.method
            )
            self._items[key] = features
        else:
            self.hits += 1
        return PreparedSubmission(
            submission, content_hash, config_hash, features, features.values
        )


def eligible(left: Submission, right: Submission) -> bool:
    return (
        left.submission_id != right.submission_id
        and left.assignment_id == right.assignment_id
        and left.student_id != right.student_id
    )


def pair_evidence(
    left: PreparedSubmission, right: PreparedSubmission, limit: int
) -> tuple[PairEvidence, ...]:
    if limit == 0:
        return ()
    right_items: dict[Trigram, TrigramOccurrence] = {}
    for item in right.features.occurrences:
        right_items.setdefault(item.feature, item)
    result = []
    seen: set[Trigram] = set()
    for item in left.features.occurrences:
        other = right_items.get(item.feature)
        if other is None or item.feature in seen:
            continue
        seen.add(item.feature)
        result.append(
            PairEvidence(
                item.feature,
                Evidence(
                    left.submission.submission_id,
                    "code",
                    item.start_line,
                    item.end_line,
                ),
                Evidence(
                    right.submission.submission_id,
                    "code",
                    other.start_line,
                    other.end_line,
                ),
            )
        )
        if len(result) == limit:
            break
    return tuple(result)


def compare_prepared(
    left: PreparedSubmission, right: PreparedSubmission, config: ComparisonConfig
) -> PairReport:
    if not eligible(left.submission, right.submission):
        raise AnalysisFailure(
            "compare requires one assignment and different students/submissions"
        )
    if left.config_hash != right.config_hash:
        raise AnalysisFailure("features belong to different configurations")

    error = left.features.error or right.features.error
    score = None if error else jaccard(left.values, right.values)
    if error:
        status = "processing_error"
        explanation = error
    elif score is None:
        status = "insufficient_data"
        explanation = "Недостаточно данных после исключения разрешённого шаблона."
    else:
        status = "ok"
        explanation = (
            "Сходство представлений кода. Разрешённый шаблон исключён. "
            "Сигнал требует ручного разбора и не доказывает нарушение."
        )

    return PairReport(
        left.submission.submission_id,
        right.submission.submission_id,
        left.content_hash,
        right.content_hash,
        config.method,
        config.analyzer_version,
        config.template_version,
        config.index_version,
        left.config_hash,
        score,
        status,
        pair_evidence(left, right, config.evidence_limit)
        if score is not None and score > 0
        else (),
        tuple(sorted(left.features.template_lines)),
        tuple(sorted(right.features.template_lines)),
        score is not None and score >= config.threshold,
        explanation,
    )
