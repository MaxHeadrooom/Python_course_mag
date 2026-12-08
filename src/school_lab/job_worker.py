"""Внутренний worker доверенных анализаторов. stdin/stdout не являются внешним API."""

import pickle
import sys
from contextlib import redirect_stdout

from .job_adapters import WorkerResult, validate_result
from .jobs import JobServiceError


def main() -> None:
    analyzer, submission, context = pickle.loads(sys.stdin.buffer.read())
    sys.stdout.buffer.write(b"READY\n")
    sys.stdout.buffer.flush()
    try:
        with redirect_stdout(sys.stderr):
            report = analyzer.analyze(submission, context)
        validate_result(
            report, submission, context, analyzer.analyzer_id, analyzer.analyzer_version
        )
        result = WorkerResult(report=report)
    except JobServiceError as exc:
        result = WorkerResult(error_code=exc.code, error_message=exc.message)
    except Exception as exc:  # noqa: BLE001 -- ошибки плагина становятся результатом задания
        result = WorkerResult(error_code="analysis_error", error_message=str(exc))
    sys.stdout.buffer.write(pickle.dumps(result))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
