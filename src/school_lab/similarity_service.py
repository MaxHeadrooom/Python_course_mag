from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from types import MappingProxyType

from .comparison import (
    ComparisonConfig,
    FeatureCache,
    PairReport,
    compare_prepared,
    eligible,
)
from .errors import AnalysisFailure
from .feature_index import InMemoryFeatureIndex, SimilarityIndex
from .models import Assignment, Submission
from .pipeline import InputIssue, read_features
from .sources import SubmissionSource


@dataclass(frozen=True, slots=True)
class SearchResult:
    query_id: str
    mode: str
    comparisons: int
    index_generation: int
    results: tuple[PairReport, ...]


@dataclass(frozen=True, slots=True)
class ImportResult:
    accepted: int
    duplicate: int
    processing_errors: int
    errors: tuple[InputIssue, ...]


class SimilarityService:
    def __init__(
        self,
        assignments: Mapping[str, Assignment],
        config: ComparisonConfig | None = None,
        index: SimilarityIndex | None = None,
        cache: FeatureCache | None = None,
    ) -> None:
        if not assignments or any(
            key != value.assignment_id for key, value in assignments.items()
        ):
            raise AnalysisFailure(
                "assignments must be nonempty and keyed by assignment_id"
            )
        self.assignments = MappingProxyType(dict(assignments))
        self.config = config or ComparisonConfig()
        self.index: SimilarityIndex = (
            index if index is not None else InMemoryFeatureIndex()
        )
        self.cache = cache if cache is not None else FeatureCache()

    def upsert(self, submission: Submission) -> None:
        assignment = self.assignments.get(submission.assignment_id)
        if assignment is None:
            raise AnalysisFailure("unknown assignment")
        self.index.put(self.cache.prepare(submission, assignment, self.config))

    def import_source(self, source: SubmissionSource) -> ImportResult:
        accepted = duplicate = processing_errors = 0
        errors = []
        with closing(
            read_features(source, self.assignments, self.config, self.cache)
        ) as records:
            for item in records:
                if isinstance(item, InputIssue):
                    errors.append(item)
                    continue
                old = self.index.get(item.submission.submission_id)
                if old is not None:
                    if old.content_hash == item.content_hash:
                        duplicate += 1
                    else:
                        errors.append(
                            InputIssue(
                                item.line_no,
                                "conflict",
                                "submission_id",
                                item.submission.submission_id,
                            )
                        )
                    continue
                self.index.put(item)
                accepted += 1
                processing_errors += item.features.error is not None
        return ImportResult(accepted, duplicate, processing_errors, tuple(errors))

    def compare(self, left_id: str, right_id: str) -> PairReport:
        left = self.index.get(left_id)
        right = self.index.get(right_id)
        if left is None or right is None:
            raise AnalysisFailure("submission not found")
        self._check_current(left.config_hash, left.submission.assignment_id)
        self._check_current(right.config_hash, right.submission.assignment_id)
        return compare_prepared(left, right, self.config)

    def _check_current(self, config_hash: str, assignment_id: str) -> None:
        assignment = self.assignments.get(assignment_id)
        if assignment is None or config_hash != self.config.config_hash(assignment):
            raise AnalysisFailure(
                "index configuration changed; rebuild the service/index"
            )

    def top_k(
        self,
        submission_id: str,
        k: int = 5,
        mode: str = "indexed",
        assignment_id: str | None = None,
    ) -> SearchResult:
        if type(k) is not int or k < 0:
            raise AnalysisFailure("k must be a nonnegative integer")
        if mode not in {"full", "indexed"}:
            raise AnalysisFailure("mode must be full or indexed")
        query = self.index.get(submission_id)
        if query is None:
            raise AnalysisFailure("submission not found")
        self._check_current(query.config_hash, query.submission.assignment_id)
        if (
            assignment_id is not None
            and assignment_id != query.submission.assignment_id
        ):
            raise AnalysisFailure("query belongs to another assignment")
        if k == 0 or query.features.error is not None or not query.values:
            return SearchResult(submission_id, mode, 0, self.index.generation, ())

        if mode == "full":
            candidates = self.index.documents(query.submission.assignment_id)
        else:
            candidates = (
                item
                for key in sorted(self.index.candidate_ids(query))
                if (item := self.index.get(key)) is not None
            )
        reports = []
        comparisons = 0
        for item in candidates:
            if not eligible(query.submission, item.submission):
                continue
            self._check_current(item.config_hash, item.submission.assignment_id)
            report = compare_prepared(query, item, self.config)
            comparisons += 1
            if report.score is not None:
                reports.append(report)
        reports.sort(key=lambda report: (-float(report.score or 0), report.right_id))
        return SearchResult(
            submission_id, mode, comparisons, self.index.generation, tuple(reports[:k])
        )
