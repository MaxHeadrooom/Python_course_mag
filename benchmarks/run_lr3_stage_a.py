"""ЛР 3 А: I/O и CPU, последовательный/конкурентный режим, три повтора."""

import asyncio
import json
import platform
import statistics
import subprocess
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from time import perf_counter

from school_lab.analyzers import AnalysisContext, validate_report
from school_lab.corpus import load_assignments
from school_lab.hashing import stable_hash
from school_lab.job_adapters import (
    AsyncAnalyzer,
    AsyncAnalyzerRegistry,
    ControlledAnalyzer,
    CpuTokenAnalyzer,
    ProcessAnalyzerAdapter,
)
from school_lab.job_executor import JobExecutor
from school_lab.job_service import JobService
from school_lab.jobs import ExecutorConfig
from school_lab.models import AnalysisReport, Submission
from school_lab.parser import parse_submission
from school_lab.repository import InMemorySubmissionRepository

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "lr3_stage_a"
COUNT = 20
REPEATS = 3
CPU_ROUNDS = 1000
IO_DELAY = 0.01


@dataclass(frozen=True, slots=True)
class Measurement:
    mode: str
    wall_seconds: float
    throughput: float
    errors: int
    statuses: dict[str, int]
    peak_active: int
    results_hash: str


def fingerprint(report: AnalysisReport) -> str:
    return stable_hash(
        {
            "submission_hash": report.submission_hash,
            "config_hash": report.config_hash,
            "analyzer_id": report.analyzer_id,
            "analyzer_version": report.analyzer_version,
            "findings": [asdict(item) for item in report.findings],
        }
    )


async def managed(
    submissions: list[Submission],
    context: AnalysisContext,
    analyzer: AsyncAnalyzer,
    concurrency: int,
    mode: str,
) -> Measurement:
    start = perf_counter()
    repository = InMemorySubmissionRepository()
    for submission in submissions:
        repository.add(submission)
    registry = AsyncAnalyzerRegistry()
    registry.register(analyzer.analyzer_id, lambda: analyzer)
    executor = JobExecutor(ExecutorConfig(concurrency, COUNT, 30))
    async with JobService(repository, registry, executor) as service:
        jobs = [
            service.enqueue(item.submission_id, analyzer.analyzer_id, context)
            for item in submissions
        ]
        results = await asyncio.gather(*(service.wait(job.job_id) for job in jobs))
    elapsed = perf_counter() - start
    fingerprints = [
        fingerprint(service.report(job.job_id)) if job.status == "succeeded" else None
        for job in results
    ]
    statuses = {
        str(status): count
        for status, count in Counter(job.status for job in results).items()
    }
    return Measurement(
        mode,
        elapsed,
        len(submissions) / elapsed,
        sum(job.status != "succeeded" for job in results),
        statuses,
        executor.peak_active,
        stable_hash(fingerprints),
    )


def sequential_cpu(
    submissions: list[Submission], context: AnalysisContext
) -> Measurement:
    analyzer = CpuTokenAnalyzer(CPU_ROUNDS)
    start = perf_counter()
    reports = [analyzer.analyze(item, context) for item in submissions]
    for report, submission in zip(reports, submissions, strict=True):
        validate_report(report, submission, context)
    elapsed = perf_counter() - start
    return Measurement(
        "sequential_sync",
        elapsed,
        len(submissions) / elapsed,
        0,
        {"succeeded": len(submissions)},
        1,
        stable_hash([fingerprint(report) for report in reports]),
    )


async def threaded_cpu(
    submissions: list[Submission], context: AnalysisContext
) -> Measurement:
    analyzer = CpuTokenAnalyzer(CPU_ROUNDS)
    active = peak = 0
    lock = threading.Lock()

    def analyze_one(submission: Submission) -> AnalysisReport:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            return analyzer.analyze(submission, context)
        finally:
            with lock:
                active -= 1

    start = perf_counter()
    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=3) as pool:
        reports = await asyncio.gather(
            *(loop.run_in_executor(pool, analyze_one, item) for item in submissions)
        )
    for report, submission in zip(reports, submissions, strict=True):
        validate_report(report, submission, context)
    elapsed = perf_counter() - start
    return Measurement(
        "threads_3",
        elapsed,
        len(submissions) / elapsed,
        0,
        {"succeeded": len(submissions)},
        peak,
        stable_hash([fingerprint(report) for report in reports]),
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    raw = (
        (ROOT / "data/lr2/submissions.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()[0]
    )
    base = parse_submission(raw)
    submissions = [
        replace(base, submission_id=f"batch-{i:03d}", student_id=f"student-{i:03d}")
        for i in range(COUNT)
    ]
    assignment = load_assignments(ROOT / "data/lr2/assignments.json")[
        base.assignment_id
    ]
    context = AnalysisContext(assignment)
    failure_ids = frozenset(
        {submissions[5].submission_id, submissions[15].submission_id}
    )
    scenarios: dict[str, list[dict[str, object]]] = {"io": [], "cpu": []}

    for repeat in range(REPEATS):
        for concurrency in (1, 3):
            result = asyncio.run(
                managed(
                    submissions,
                    context,
                    ControlledAnalyzer(delay_seconds=IO_DELAY, fail_ids=failure_ids),
                    concurrency,
                    f"async_io_{concurrency}",
                )
            )
            assert result.statuses == {"succeeded": 18, "failed": 2}
            scenarios["io"].append({"repeat": repeat + 1, **asdict(result)})
            print(
                f"I/O repeat={repeat + 1} mode={result.mode} wall={result.wall_seconds:.3f}s",
                flush=True,
            )
        sequential = sequential_cpu(submissions, context)
        threads = asyncio.run(threaded_cpu(submissions, context))
        cpu_results = [sequential, threads]
        for concurrency in (1, 3):
            adapter = ProcessAnalyzerAdapter(CpuTokenAnalyzer(CPU_ROUNDS))
            result = asyncio.run(
                managed(
                    submissions,
                    context,
                    adapter,
                    concurrency,
                    f"processes_{concurrency}",
                )
            )
            assert adapter.active_processes == 0
            cpu_results.append(result)
        for result in cpu_results:
            assert result.errors == 0 and result.results_hash == sequential.results_hash
            scenarios["cpu"].append({"repeat": repeat + 1, **asdict(result)})
            print(
                f"CPU repeat={repeat + 1} mode={result.mode} wall={result.wall_seconds:.3f}s",
                flush=True,
            )

    medians: dict[str, dict[str, dict[str, float]]] = {}
    for scenario, rows in scenarios.items():
        modes = sorted({str(row["mode"]) for row in rows})
        medians[scenario] = {}
        for mode in modes:
            selected = [row for row in rows if row["mode"] == mode]
            medians[scenario][mode] = {
                key: statistics.median(float(row[key]) for row in selected)  # type: ignore[arg-type]
                for key in ("wall_seconds", "throughput", "errors")
            }
        assert len({str(row["results_hash"]) for row in rows}) == 1

    sources = sorted((ROOT / "src/school_lab").glob("*.py")) + [Path(__file__)]
    result_payload = {
        "workload": {
            "jobs": COUNT,
            "io_delay_seconds": IO_DELAY,
            "io_failures": sorted(failure_ids),
            "cpu_rounds": CPU_ROUNDS,
            "repeats": REPEATS,
            "queue_limit": COUNT,
            "timeout_seconds": 30,
            "submission_hash": stable_hash([asdict(item) for item in submissions]),
        },
        "environment": {
            "python": sys.version,
            "platform": platform.platform(),
            "processor": platform.processor(),
            "base_commit": subprocess.run(
                ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
            ).stdout.strip(),
            "source_hash": stable_hash(
                {
                    str(path.relative_to(ROOT)): path.read_text(encoding="utf-8")
                    for path in sources
                }
            ),
        },
        "runs": scenarios,
        "medians": medians,
        "same_results_across_modes": True,
        "timing_scope": "wall time includes service lifecycle, worker startup, report validation and cleanup; data preparation excluded",
    }
    (OUT / "results.json").write_text(
        json.dumps(result_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(OUT / "results.json", flush=True)


if __name__ == "__main__":
    main()
