"""ЛР 3 А: постановка 20 заданий и опрос результатов без HTTP и постоянной БД."""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

from school_lab.analyzers import AnalysisContext
from school_lab.app import build_application, build_job_service, load_assignment
from school_lab.errors import AnalysisFailure
from school_lab.importer import import_file
from school_lab.jobs import ExecutorConfig

ROOT = Path(__file__).resolve().parent.parent


async def run(
    count: int, concurrency: int, queue_limit: int, timeout: float
) -> dict[str, object]:
    if count < 1:
        raise AnalysisFailure("jobs must be positive")
    app = build_application()
    summary = import_file(ROOT / "data/submissions.jsonl", app.submission_service)
    context = AnalysisContext(load_assignment(ROOT / "data/assignments.json"))
    async with build_job_service(
        app, ExecutorConfig(concurrency, queue_limit, timeout)
    ) as service:
        jobs = [
            service.enqueue(
                summary.accepted[i % len(summary.accepted)],
                "length" if i % 2 == 0 else "template",
                context,
            )
            for i in range(count)
        ]
        completed = await asyncio.gather(*(service.wait(job.job_id) for job in jobs))
        successful = next((job for job in completed if job.status == "succeeded"), None)
        return {
            "durable": False,
            "errors": sum(job.status != "succeeded" for job in completed),
            "jobs": [asdict(job) for job in completed],
            "peak_active": service.executor.peak_active,
            "example_report": asdict(service.report(successful.job_id))
            if successful
            else None,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--queue-limit", type=int, default=20)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        payload = asyncio.run(
            run(args.jobs, args.concurrency, args.queue_limit, args.timeout)
        )
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text + "\n", encoding="utf-8", newline="\n")
        else:
            print(text)
        return 0 if payload["errors"] == 0 else 1
    except (AnalysisFailure, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
