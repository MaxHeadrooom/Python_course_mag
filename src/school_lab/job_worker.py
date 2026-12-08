"""Внутренний worker доверенных анализаторов. stdin/stdout не являются внешним API."""

import os
import pickle
import struct
import sys
import threading
from contextlib import redirect_stdout

from .job_adapters import WorkerResult, validate_result
from .jobs import JobServiceError


def main() -> None:
    header = sys.stdin.buffer.read(8)
    if len(header) != 8:
        return
    size = struct.unpack("!Q", header)[0]
    payload = sys.stdin.buffer.read(size)

    def watch_parent() -> None:
        # os.read не держит lock BufferedReader при завершении интерпретатора.
        while os.read(sys.stdin.fileno(), 1):
            pass
        os._exit(86)

    threading.Thread(target=watch_parent, daemon=True, name="parent-lifeline").start()
    analyzer, submission, context = pickle.loads(payload)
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
