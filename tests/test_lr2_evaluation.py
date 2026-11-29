import json
from itertools import product
from pathlib import Path

import pytest

from school_lab.__main__ import main
from school_lab.corpus import load_assignments, load_comparison_config
from school_lab.errors import AnalysisFailure
from school_lab.evaluation import choose_threshold, metrics
from school_lab.hashing import stable_hash
from school_lab.parser import parse_submission
from school_lab.similarity import jaccard
from school_lab.similarity_service import SimilarityService
from school_lab.sources import JSONLSource

DATA = Path(__file__).parent.parent / "data" / "lr2"


def test_corpus_provenance_split_and_labels() -> None:
    origins = json.loads((DATA / "provenance.json").read_text(encoding="utf-8"))
    pairs = json.loads((DATA / "pairs.json").read_text(encoding="utf-8"))
    records = [
        parse_submission(line)
        for line in (DATA / "submissions.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    lookup = {item["submission_id"]: item for item in origins}
    assert len(records) >= 30 and len(pairs) >= 40
    assert len(lookup) == len(records)
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    from dataclasses import asdict

    assert stable_hash([asdict(item) for item in records]) == manifest["corpus_hash"]
    assert stable_hash(origins) == manifest["provenance_hash"]
    assert stable_hash(pairs) == manifest["pairs_hash"]
    for origin in origins:
        if origin["parent_id"] is not None:
            assert lookup[origin["parent_id"]]["family_id"] == origin["family_id"]
    tuning = {item["family_id"] for item in origins if item["split"] == "tuning"}
    evaluation = {
        item["family_id"] for item in origins if item["split"] == "evaluation"
    }
    assert not tuning & evaluation
    assert sum(item["template_only"] for item in pairs) >= 5
    for pair in pairs:
        a, b = lookup[pair["left_id"]], lookup[pair["right_id"]]
        assert a["split"] == b["split"] == pair["split"]
        assert a["assignment_id"] == b["assignment_id"]
        assert pair["derivation_relation"] == (a["family_id"] == b["family_id"])


def test_metrics_include_abstentions_without_hiding_positive_cases() -> None:
    result = metrics(
        [
            (True, 1.0),
            (False, 0.8),
            (True, 0.1),
            (False, 0.0),
            (True, None),
            (False, None),
        ],
        0.5,
    )
    assert (result.tp, result.fp, result.fn, result.tn) == (1, 1, 1, 1)
    assert result.precision == result.recall == result.f1 == 0.5
    assert result.abstentions == 2 and result.positive_abstentions == 1
    assert result.operational_recall == pytest.approx(1 / 3)
    assert result.abstention_rate == pytest.approx(1 / 3)
    assert metrics([], 0.5).f1 is None
    assert choose_threshold([(True, 0.7), (False, 0.2)]) == 0.7


def test_jaccard_symmetry_and_range_exhaustively() -> None:
    universe = (("a", "=", "b"), ("b", "+", "c"), ("c", "-", "d"))
    subsets = [
        frozenset(item for bit, item in zip(bits, universe, strict=True) if bit)
        for bits in product((False, True), repeat=3)
    ]
    for left, right in product(subsets, repeat=2):
        score = jaccard(left, right)
        assert score == jaccard(right, left)
        assert score is None or 0 <= score <= 1


def test_cli_and_saved_pair_evidence(tmp_path: Path) -> None:
    target = tmp_path / "pairs.json"
    assert (
        main(
            [
                "compare",
                "--corpus",
                str(DATA / "submissions.jsonl"),
                "--assignments",
                str(DATA / "assignments.json"),
                "--submission-id",
                "family-00-base",
                "--output",
                str(target),
            ]
        )
        == 0
    )
    result = json.loads(target.read_text(encoding="utf-8"))
    assert result["import"]["accepted"] == 60
    assert result["search"]["results"][0]["score"] == 1.0
    assert result["search"]["results"][0]["evidence"]


def test_corpus_candidate_recall_against_exhaustive() -> None:
    service = SimilarityService(load_assignments(DATA / "assignments.json"))
    service.import_source(JSONLSource(DATA / "submissions.jsonl"))
    for assignment_id in service.assignments:
        for item in service.index.documents(assignment_id):
            full = service.top_k(item.submission.submission_id, 100, "full")
            indexed = service.top_k(item.submission.submission_id, 100, "indexed")
            positive = {
                pair.right_id
                for pair in full.results
                if pair.score is not None and pair.score > 0
            }
            assert positive == {pair.right_id for pair in indexed.results}


@pytest.mark.parametrize(
    "payload",
    [{"unknown": 1}, {"threshold": "bad"}, {"method": []}, {"evidence_limit": True}],
)
def test_external_config_rejected(tmp_path: Path, payload: dict[str, object]) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(AnalysisFailure):
        load_comparison_config(path)


def test_cli_error_and_partial_import(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = tmp_path / "partial.jsonl"
    first = (DATA / "submissions.jsonl").read_text(encoding="utf-8").splitlines()[0]
    corpus.write_text(first + "\n{broken\n", encoding="utf-8")
    args = [
        "compare",
        "--corpus",
        str(corpus),
        "--assignments",
        str(DATA / "assignments.json"),
        "--submission-id",
        "family-00-base",
    ]
    assert main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["import"]["errors"][0]["line_no"] == 2
    args[-1] = "missing"
    assert main(args) == 2
    assert "error" in json.loads(capsys.readouterr().err)
