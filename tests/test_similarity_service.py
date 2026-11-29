import json
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from school_lab.comparison import ComparisonConfig, FeatureCache
from school_lab.errors import AnalysisFailure
from school_lab.feature_index import InMemoryFeatureIndex
from school_lab.models import Assignment, Submission
from school_lab.pipeline import InputIssue, read_features
from school_lab.similarity_service import SimilarityService
from school_lab.sources import InMemorySource, JSONLSource


@pytest.fixture
def assignments() -> dict[str, Assignment]:
    return {
        key: Assignment(key, "import os\n", ()) for key in ("assignment-01", "other")
    }


def other(submission: Submission, code: str | None = None) -> Submission:
    return replace(
        submission,
        submission_id="sub-002",
        student_id="student-002",
        code=submission.code if code is None else code,
    )


@pytest.mark.parametrize("method", ["token", "ast"])
def test_same_analyzer_contract(
    method: str, submission: Submission, assignments: dict[str, Assignment]
) -> None:
    service = SimilarityService(assignments, ComparisonConfig(method=method))
    before = asdict(submission)
    second = other(submission, code="\n# comment\n" + submission.code)
    service.upsert(submission)
    service.upsert(second)
    report = service.compare(submission.submission_id, second.submission_id)
    assert report.score == 1.0
    assert report.review_required
    assert report.status == "ok"
    assert report.evidence
    assert asdict(submission) == before
    assert service.compare(submission.submission_id, second.submission_id) == report
    for item in report.evidence:
        assert item.left.submission_id == submission.submission_id
        assert item.right.submission_id == second.submission_id
        assert (
            1
            <= item.left.start_line
            <= item.left.end_line
            <= len(submission.code.splitlines())
        )
        assert (
            1
            <= item.right.start_line
            <= item.right.end_line
            <= len(second.code.splitlines())
        )


@pytest.mark.parametrize("method", ["token", "ast"])
def test_template_is_explained_without_accusation(
    method: str, submission: Submission, assignments: dict[str, Assignment]
) -> None:
    service = SimilarityService(assignments, ComparisonConfig(method=method))
    first = replace(submission, code="import os\n")
    second = other(first)
    service.upsert(first)
    service.upsert(second)
    report = service.compare(first.submission_id, second.submission_id)
    assert report.score is None
    assert report.status == "insufficient_data"
    assert not report.review_required
    assert report.left_template_lines == (1,)
    assert report.right_template_lines == (1,)


@pytest.mark.parametrize("mode", ["full", "indexed"])
def test_top_k_filters_self_student_and_assignment(
    mode: str, submission: Submission, assignments: dict[str, Assignment]
) -> None:
    service = SimilarityService(assignments)
    for item in (
        submission,
        other(submission),
        replace(submission, submission_id="version-2"),
        replace(
            submission,
            submission_id="other-assignment",
            assignment_id="other",
            student_id="third",
        ),
    ):
        service.upsert(item)
    result = service.top_k(submission.submission_id, 10, mode, "assignment-01")
    assert [item.right_id for item in result.results] == ["sub-002"]
    assert result.comparisons == 1
    assert service.top_k(submission.submission_id, 0, mode).results == ()


def test_top_k_order_and_candidate_recall(
    submission: Submission, assignments: dict[str, Assignment]
) -> None:
    service = SimilarityService(assignments)
    service.upsert(submission)
    for i in range(5):
        service.upsert(
            replace(submission, submission_id=f"copy-{i}", student_id=f"other-{i}")
        )
    service.upsert(
        replace(
            submission,
            submission_id="unrelated",
            student_id="unrelated",
            code="unrelated_name = other_name + last_name\n",
        )
    )
    full = service.top_k(submission.submission_id, 3, "full")
    indexed = service.top_k(submission.submission_id, 3, "indexed")
    assert full.results == indexed.results
    assert [item.right_id for item in indexed.results] == ["copy-0", "copy-1", "copy-2"]
    assert indexed.comparisons < full.comparisons


def test_invalid_and_empty_are_distinct(
    submission: Submission, assignments: dict[str, Assignment]
) -> None:
    service = SimilarityService(assignments)
    service.upsert(submission)
    invalid = other(submission, code="x =\n")
    service.upsert(invalid)
    report = service.compare(submission.submission_id, invalid.submission_id)
    assert report.status == "processing_error"
    assert report.score is None
    assert not report.review_required
    assert service.top_k(invalid.submission_id).results == ()
    service.upsert(replace(invalid, code=""))
    report = service.compare(submission.submission_id, invalid.submission_id)
    assert report.status == "ok" and report.score == 0.0
    service.upsert(replace(submission, code=""))
    assert (
        service.compare(submission.submission_id, invalid.submission_id).status
        == "insufficient_data"
    )


def test_evidence_excludes_template(
    submission: Submission, assignments: dict[str, Assignment]
) -> None:
    service = SimilarityService(assignments)
    first = replace(submission, code="import os\n\nx = 1 + 2\n")
    second = other(first)
    service.upsert(first)
    service.upsert(second)
    report = service.compare(first.submission_id, second.submission_id)
    assert report.evidence
    assert all(
        item.left.start_line == 3 and item.left.end_line == 3
        for item in report.evidence
    )


def test_cache_content_config_and_index_invalidation(
    submission: Submission, assignments: dict[str, Assignment]
) -> None:
    cache = FeatureCache()
    index = InMemoryFeatureIndex()
    service = SimilarityService(assignments, index=index, cache=cache)
    service.upsert(submission)
    service.upsert(other(submission))
    first = service.top_k(submission.submission_id)
    old_fingerprint = index.fingerprint()
    service.upsert(other(submission, code="different = names + elsewhere\n"))
    second = service.top_k(submission.submission_id)
    assert first.results and not second.results
    assert second.index_generation > first.index_generation
    assert index.fingerprint() != old_fingerprint
    service.upsert(submission)
    assert cache.hits == 1

    template = replace(
        assignments[submission.assignment_id], allowed_template=submission.code
    )
    rebuilt = SimilarityService({submission.assignment_id: template}, cache=cache)
    rebuilt.upsert(submission)
    prepared = rebuilt.index.get(submission.submission_id)
    assert prepared is not None and not prepared.values
    assert cache.misses == 4


def test_index_removes_old_postings_on_assignment_change(
    submission: Submission, assignments: dict[str, Assignment]
) -> None:
    service = SimilarityService(assignments)
    service.upsert(submission)
    service.upsert(other(submission))
    service.upsert(replace(other(submission), assignment_id="other"))
    assert service.top_k(submission.submission_id).results == ()


def test_changed_config_requires_rebuild(
    submission: Submission, assignments: dict[str, Assignment]
) -> None:
    service = SimilarityService(assignments)
    service.upsert(submission)
    service.config = replace(service.config, template_version="2")
    with pytest.raises(AnalysisFailure, match="rebuild"):
        service.top_k(submission.submission_id)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"threshold": 0},
        {"threshold": float("nan")},
        {"threshold": True},
        {"method": "bad"},
        {"evidence_limit": -1},
        {"index_version": ""},
    ],
)
def test_bad_config_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(AnalysisFailure):
        ComparisonConfig(**kwargs)  # type: ignore[arg-type]


def test_search_rejects_bad_input(
    submission: Submission, assignments: dict[str, Assignment]
) -> None:
    service = SimilarityService(assignments)
    service.upsert(submission)
    with pytest.raises(AnalysisFailure):
        service.top_k("missing")
    with pytest.raises(AnalysisFailure):
        service.top_k(submission.submission_id, -1)
    with pytest.raises(AnalysisFailure):
        service.top_k(submission.submission_id, mode="bad")
    with pytest.raises(AnalysisFailure):
        service.top_k(submission.submission_id, assignment_id="other")
    with pytest.raises(AnalysisFailure):
        service.compare(submission.submission_id, submission.submission_id)


def test_streaming_partial_import_and_conflict_line(
    submission: Submission, assignments: dict[str, Assignment]
) -> None:
    service = SimilarityService(assignments)
    raw = json.dumps(asdict(submission))
    changed = json.dumps(asdict(replace(submission, code="x = 1")))
    result = service.import_source(InMemorySource([raw, "{broken", raw, changed]))
    assert result.accepted == result.duplicate == 1
    assert [item.line_no for item in result.errors] == [2, 4]
    assert [item.code for item in result.errors] == ["invalid_json", "conflict"]


def test_pipeline_is_lazy_and_closes_early(
    tmp_path: Path, submission: Submission, assignments: dict[str, Assignment]
) -> None:
    path = tmp_path / "data.jsonl"
    path.write_text(json.dumps(asdict(submission)) + "\n{broken\n", encoding="utf-8")
    source = JSONLSource(path)
    cache = FeatureCache()
    iterator = read_features(source, assignments, ComparisonConfig(), cache)
    assert cache.misses == 0 and source.last_closed is None
    with closing(iterator):
        first = next(iterator)
        assert not isinstance(first, InputIssue)
        assert cache.misses == 1
        assert first.line_no == 1
    assert source.last_closed is True


def test_pipeline_closes_after_consumer_error(
    tmp_path: Path, submission: Submission, assignments: dict[str, Assignment]
) -> None:
    path = tmp_path / "data.jsonl"
    path.write_text(json.dumps(asdict(submission)) + "\n", encoding="utf-8")
    source = JSONLSource(path)
    with (
        pytest.raises(RuntimeError),
        closing(
            read_features(source, assignments, ComparisonConfig(), FeatureCache())
        ) as iterator,
    ):
        next(iterator)
        raise RuntimeError("consumer failed")
    assert source.last_closed is True


def test_same_content_is_noop_even_after_source_import(
    submission: Submission, assignments: dict[str, Assignment]
) -> None:
    index = InMemoryFeatureIndex()
    service = SimilarityService(assignments, index=index)
    service.import_source(InMemorySource([json.dumps(asdict(submission))]))
    generation = index.generation
    fingerprint = index.fingerprint()
    service.upsert(submission)
    assert index.generation == generation
    assert index.fingerprint() == fingerprint


def test_bad_assignment_mapping_rejected_at_build() -> None:
    with pytest.raises(AnalysisFailure):
        SimilarityService({"wrong": Assignment("actual", "", ())})
