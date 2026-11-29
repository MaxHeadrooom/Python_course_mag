"""ЛР 2: фиксированный split, два метода, индекс/full, три повтора замеров.

Запуск: python benchmarks/run_lr2.py
Данные нагрузки служат только для производительности, а не для метрик качества.
"""

import cProfile
import io
import json
import platform
import pstats
import random
import statistics
import subprocess
import sys
import tempfile
import tracemalloc
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from time import perf_counter

from school_lab.comparison import ComparisonConfig
from school_lab.corpus import load_assignments
from school_lab.evaluation import choose_threshold, metrics_dict
from school_lab.features import extract_features
from school_lab.hashing import stable_hash
from school_lab.models import AIDeclaration, Assignment, Submission
from school_lab.parser import parse_submission
from school_lab.similarity import jaccard
from school_lab.similarity_service import SimilarityService
from school_lab.sources import JSONLSource

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "lr2"
OUT = ROOT / "docs" / "lr2"
SEED = 20261129
REPEATS = 3
SIZES = (100, 1000, 5000)


def write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def quality() -> dict[str, object]:
    assignments = load_assignments(DATA / "assignments.json")
    pairs = json.loads((DATA / "pairs.json").read_text(encoding="utf-8"))
    methods = {}
    all_reports: list[dict[str, object]] = []
    errors: list[dict[str, object]] = []
    index_manifests = {}
    for method in ("token", "ast"):
        service = SimilarityService(assignments, ComparisonConfig(method=method))
        imported = service.import_source(JSONLSource(DATA / "submissions.jsonl"))
        tuning = [
            (
                bool(pair["derivation_relation"]),
                service.compare(pair["left_id"], pair["right_id"]).score,
            )
            for pair in pairs
            if pair["split"] == "tuning"
        ]
        threshold = choose_threshold(tuning)
        # Порог выбран только на tuning, затем заморожен до чтения evaluation.
        service.config = replace(service.config, threshold=threshold)
        service = SimilarityService(assignments, service.config)
        service.import_source(JSONLSource(DATA / "submissions.jsonl"))
        config_payload = asdict(service.config)
        write_json(DATA / f"config_{method}.json", config_payload)
        evaluation = []
        for pair in pairs:
            report = service.compare(pair["left_id"], pair["right_id"])
            payload: dict[str, object] = {**pair, **asdict(report)}
            all_reports.append(payload)
            if pair["split"] != "evaluation":
                continue
            label = bool(pair["derivation_relation"])
            evaluation.append((label, report.score))
            if report.score is not None and report.review_required != label:
                errors.append(
                    {
                        "method": method,
                        "left_id": report.left_id,
                        "right_id": report.right_id,
                        "label": label,
                        "score": report.score,
                        "threshold": threshold,
                        "kind": "false_positive"
                        if report.review_required
                        else "false_negative",
                        "explanation": "Нормализация/локальные признаки не равны происхождению решения; требуется ручной разбор.",
                    }
                )

        # Полнота индекса считается для всех положительных score, а не для нулевых мест top-k.
        possible = found = full_comparisons = indexed_comparisons = 0
        for assignment_id in assignments:
            for item in service.index.documents(assignment_id):
                full = service.top_k(item.submission.submission_id, 1000, "full")
                indexed = service.top_k(item.submission.submission_id, 1000, "indexed")
                positives = {
                    report.right_id
                    for report in full.results
                    if report.score is not None and report.score > 0
                }
                candidates = {report.right_id for report in indexed.results}
                possible += len(positives)
                found += len(positives & candidates)
                full_comparisons += full.comparisons
                indexed_comparisons += indexed.comparisons

        methods[method] = {
            "config": config_payload,
            "tuning_pairs": len(tuning),
            "evaluation_pairs": len(evaluation),
            "tuning": metrics_dict(tuning, threshold),
            "evaluation": metrics_dict(evaluation, threshold),
            "candidate_recall_positive": found / possible if possible else None,
            "positive_candidates": possible,
            "retained_positive_candidates": found,
            "full_comparisons": full_comparisons,
            "indexed_comparisons": indexed_comparisons,
            "import": asdict(imported),
        }
        index_manifests[method] = {
            "index_version": service.config.index_version,
            "analyzer_version": service.config.analyzer_version,
            "generation": service.index.generation,
            "fingerprint": service.index.fingerprint(),
            "config_hashes": {
                key: service.config.config_hash(value)
                for key, value in assignments.items()
            },
        }

    # Контрольная ошибка наивного метода: независимые записи с одним разрешённым шаблоном.
    template = next(iter(assignments.values())).allowed_template
    raw = extract_features(template).values
    corrected = extract_features(template, template).values
    template_case = {
        "method": "naive token without template exclusion",
        "kind": "template_false_positive",
        "left_id": "template-lr2-squares-0-template_only",
        "right_id": "template-lr2-squares-1-template_only",
        "label": False,
        "score_before": jaccard(raw, raw),
        "score_after": jaccard(corrected, corrected),
        "explanation": "Наивное сравнение даёт 1.0 на двух независимых сдачах с одним разрешённым шаблоном. После исключения шаблона данных недостаточно, score=null.",
    }
    write_json(OUT / "index_manifest.json", index_manifests)
    write_json(OUT / "pair_reports.json", all_reports)
    write_json(
        OUT / "error_analysis.json",
        {"evaluation_errors": errors, "template_diagnostic": template_case},
    )
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    return {
        "corpus": manifest,
        "methods": methods,
        "error_count": len(errors),
        "template_diagnostic": template_case,
    }


def timed[T](action: Callable[[], T]) -> tuple[T, float]:
    start = perf_counter()
    result = action()
    return result, (perf_counter() - start) * 1000


def load_record(i: int, dense: bool = False) -> Submission:
    group = 0 if dense else i % 100
    code = f"unique_{i} = value_{group} + other_{group}\n"
    return Submission(
        1,
        f"load-{i:05d}",
        f"student-{i:05d}",
        "load",
        "2026-11-29T12:00:00+03:00",
        "Synthetic load only",
        code,
        None,
        AIDeclaration(False, None, None, True),
    )


def build_load_file(path: Path, size: int, dense: bool = False) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for i in range(size):
            handle.write(json.dumps(asdict(load_record(i, dense))) + "\n")


def run_queries(
    service: SimilarityService,
    query_ids: list[int],
    size: int,
    mode: str,
) -> tuple[int, set[tuple[str, str]]]:
    count = 0
    selected: set[tuple[str, str]] = set()
    for i in query_ids:
        response = service.top_k(f"load-{i:05d}", size, mode)
        count += response.comparisons
        selected.update(
            (response.query_id, pair.right_id)
            for pair in response.results
            if pair.score is not None and pair.score > 0
        )
    return count, selected


def performance() -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    assignment = Assignment("load", "", ())
    with tempfile.TemporaryDirectory(prefix="lr2-load-") as tmp:
        for size, dense in [(n, False) for n in SIZES] + [(1000, True)]:
            path = Path(tmp) / f"load-{size}-{dense}.jsonl"
            build_load_file(path, size, dense)
            repeats = []
            for repeat in range(REPEATS):
                tracemalloc.start()
                start = perf_counter()
                service = SimilarityService({"load": assignment})
                service.import_source(JSONLSource(path))
                build_ms = (perf_counter() - start) * 1000
                peak_mib = tracemalloc.get_traced_memory()[1] / 1024**2
                tracemalloc.stop()

                query_ids = random.Random(SEED).sample(range(size), min(20, size))
                timings = {}
                comparisons = {}
                positives: dict[str, set[tuple[str, str]]] = {}
                for mode in ("full", "indexed"):
                    start_query = perf_counter()
                    count, selected = run_queries(service, query_ids, size, mode)
                    elapsed = (perf_counter() - start_query) * 1000
                    timings[mode] = elapsed
                    comparisons[mode] = count
                    positives[mode] = selected

                full = positives["full"]
                recall = len(full & positives["indexed"]) / len(full) if full else None
                repeats.append(
                    {
                        "repeat": repeat,
                        "build_ms_tracemalloc": build_ms,
                        "peak_mib": peak_mib,
                        "full_ms": timings["full"],
                        "indexed_ms": timings["indexed"],
                        "full_comparisons": comparisons["full"],
                        "indexed_comparisons": comparisons["indexed"],
                        "candidate_recall_positive": recall,
                    }
                )
                print(
                    f"load size={size} dense={dense} repeat={repeat + 1}/{REPEATS}",
                    flush=True,
                )

            medians = {
                key: statistics.median(float(row[key] or 0.0) for row in repeats)
                for key in ("build_ms_tracemalloc", "peak_mib", "full_ms", "indexed_ms")
            }
            result.append(
                {
                    "size": size,
                    "kind": "dense" if dense else "100 token families",
                    "queries": 20,
                    "repeats": repeats,
                    "median": medians,
                    "speedup": medians["full_ms"] / medians["indexed_ms"],
                    "candidate_recall_positive": repeats[0][
                        "candidate_recall_positive"
                    ],
                    "full_comparisons": repeats[0]["full_comparisons"],
                    "indexed_comparisons": repeats[0]["indexed_comparisons"],
                    "all_pairs_count": size * (size - 1) // 2,
                }
            )
    return result


def profile_comparison() -> dict[str, object]:
    lines = (DATA / "submissions.jsonl").read_text(encoding="utf-8").splitlines()[:20]
    records = [parse_submission(line) for line in lines]
    template = load_assignments(DATA / "assignments.json")[
        "lr2-squares"
    ].allowed_template

    def slow() -> list[float | None]:
        return [
            jaccard(
                extract_features(a.code, template).values,
                extract_features(b.code, template).values,
            )
            for i, a in enumerate(records)
            for b in records[i + 1 :]
        ]

    def cached() -> list[float | None]:
        features = [extract_features(item.code, template).values for item in records]
        return [
            jaccard(a, b) for i, a in enumerate(features) for b in features[i + 1 :]
        ]

    slow_times = []
    cached_times = []
    for _ in range(REPEATS):
        a, elapsed = timed(slow)
        slow_times.append(elapsed)
        b, elapsed = timed(cached)
        cached_times.append(elapsed)
        assert a == b
    profiler = cProfile.Profile()
    profiler.runcall(slow)
    stream = io.StringIO()
    pstats.Stats(profiler, stream=stream).sort_stats("cumulative").print_stats(25)
    (OUT / "profile.txt").write_text(
        stream.getvalue().rstrip() + "\n", encoding="utf-8", newline="\n"
    )
    return {
        "documents": len(records),
        "pairs": len(a),
        "slow_ms": slow_times,
        "cached_ms": cached_times,
        "slow_median_ms": statistics.median(slow_times),
        "cached_median_ms": statistics.median(cached_times),
        "speedup": statistics.median(slow_times) / statistics.median(cached_times),
        "scores_equal": True,
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    data = quality()
    print("quality completed", flush=True)
    data["performance"] = performance()
    data["profile"] = profile_comparison()
    tracked = sorted((ROOT / "src" / "school_lab").glob("*.py")) + [Path(__file__)]
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    data["reproducibility"] = {
        "seed": SEED,
        "repeats": REPEATS,
        "python": sys.version,
        "platform": platform.platform(),
        "processor": platform.processor(),
        "base_commit": revision,
        "source_hash": stable_hash(
            {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8") for p in tracked}
        ),
        "timing": "perf_counter wall time; build is timed under tracemalloc; query timing without tracemalloc",
        "memory": "tracemalloc peak during source -> validate -> features -> full index; Python allocations, not RSS",
        "dependencies": subprocess.run(
            [sys.executable, "-m", "pip", "freeze"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines(),
    }
    write_json(OUT / "results.json", data)
    print(f"results: {OUT / 'results.json'}", flush=True)


if __name__ == "__main__":
    main()
