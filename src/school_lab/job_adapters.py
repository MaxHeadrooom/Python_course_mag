import asyncio
import os
import pickle
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .analyzers import AnalysisContext, Analyzer, make_report, validate_report
from .errors import AnalysisFailure
from .features import code_tokens
from .jobs import JobServiceError
from .models import AnalysisReport, Finding, Submission


class AsyncAnalyzer(Protocol):
    @property
    def analyzer_id(self) -> str: ...
    @property
    def analyzer_version(self) -> str: ...
    async def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport: ...


class AsyncAnalyzerRegistry:
    def __init__(self) -> None:
        self._factories: dict[str, Callable[[], AsyncAnalyzer]] = {}

    def register(self, name: str, factory: Callable[[], AsyncAnalyzer]) -> None:
        if not name.strip() or name in self._factories:
            raise JobServiceError(
                "invalid_config", "analyzer name is empty or already registered"
            )
        self._factories[name] = factory

    def create(self, name: str) -> AsyncAnalyzer:
        if name not in self._factories:
            raise JobServiceError("unknown_analyzer", f"unknown analyzer: {name}")
        analyzer = self._factories[name]()
        if analyzer.analyzer_id != name or not analyzer.analyzer_version.strip():
            raise JobServiceError(
                "invalid_config", "analyzer identity does not match registration"
            )
        return analyzer


def validate_result(
    report: AnalysisReport,
    submission: Submission,
    context: AnalysisContext,
    analyzer_id: str,
    analyzer_version: str,
) -> None:
    try:
        validate_report(report, submission, context)
        if (
            report.analyzer_id != analyzer_id
            or report.analyzer_version != analyzer_version
        ):
            raise AnalysisFailure("report does not match the called analyzer")
    except Exception as exc:
        raise JobServiceError("invalid_report", str(exc)) from exc


async def finish_cleanup[T](task: asyncio.Task[T]) -> T:
    """Дождаться принадлежащего нам ресурса и затем передать отмену вызывающему коду."""
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            interrupted = True
    result = task.result()
    if interrupted:
        raise asyncio.CancelledError
    return result


@dataclass(frozen=True, slots=True)
class WorkerResult:
    report: AnalysisReport | None = None
    error_code: str | None = None
    error_message: str | None = None


class ProcessAnalyzerAdapter:
    """Один управляемый процесс на sync analyze. Тайм-аут действительно останавливает CPU."""

    def __init__(self, analyzer: Analyzer) -> None:
        self.analyzer = analyzer
        self.analyzer_id = analyzer.analyzer_id
        self.analyzer_version = analyzer.analyzer_version
        self.started = asyncio.Event()
        self._processes: set[asyncio.subprocess.Process] = set()
        self.last_pid: int | None = None
        self.last_returncode: int | None = None

    @property
    def active_processes(self) -> int:
        return len(self._processes)

    async def _spawn(self) -> asyncio.subprocess.Process:
        env = os.environ.copy()
        # Как у spawn: worker должен видеть установленные модули и модули фабрик родителя.
        env["PYTHONPATH"] = os.pathsep.join(str(value) for value in sys.path if value)
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "school_lab.job_worker",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        self._processes.add(process)
        self.last_pid = process.pid
        return process

    async def _exchange(
        self, process: asyncio.subprocess.Process, payload: bytes
    ) -> WorkerResult:
        assert (
            process.stdin is not None
            and process.stdout is not None
            and process.stderr is not None
        )
        writer, reader, errors = process.stdin, process.stdout, process.stderr

        async def send() -> None:
            try:
                writer.write(payload)
                await writer.drain()
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except (BrokenPipeError, ConnectionResetError):
                    pass

        async def receive() -> bytes:
            if await reader.readline() != b"READY\n":
                raise JobServiceError("worker_error", "worker did not start analysis")
            self.started.set()
            return await reader.read()

        sending = asyncio.create_task(send())
        receiving = asyncio.create_task(receive())
        error_reading = asyncio.create_task(errors.read())
        waiting = asyncio.create_task(process.wait())
        tasks = (sending, receiving, error_reading, waiting)
        try:
            _, data, stderr, returncode = await asyncio.gather(*tasks)
            if returncode != 0:
                raise JobServiceError(
                    "worker_error",
                    f"worker exited with {returncode}: {stderr.decode(errors='replace')[:1000]}",
                )
            try:
                result = pickle.loads(data)
            except Exception as exc:
                raise JobServiceError(
                    "worker_error", "invalid worker response"
                ) from exc
            if not isinstance(result, WorkerResult):
                raise JobServiceError("worker_error", "unexpected worker response")
            return result
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _cleanup(
        self,
        startup: asyncio.Task[asyncio.subprocess.Process],
        exchange: asyncio.Task[WorkerResult] | None,
    ) -> None:
        try:
            process = await startup
        except Exception:  # noqa: BLE001 -- startup уже передал ошибку, процесса нет
            return
        try:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            if exchange is not None:
                await asyncio.gather(exchange, return_exceptions=True)
            # Дочитать каналы даже при ранней ошибке протокола/большом stderr.
            await process.communicate()
            await process.wait()
        finally:
            self.last_returncode = process.returncode
            self._processes.discard(process)

    async def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        try:
            payload = pickle.dumps((self.analyzer, submission, context))
        except Exception as exc:
            raise JobServiceError(
                "worker_error", "sync analyzer must be importable and picklable"
            ) from exc
        startup = asyncio.create_task(self._spawn())
        exchange: asyncio.Task[WorkerResult] | None = None
        try:
            process = await asyncio.shield(startup)
            exchange = asyncio.create_task(self._exchange(process, payload))
            result = await asyncio.shield(exchange)
            if result.error_code is not None:
                raise JobServiceError(
                    result.error_code, result.error_message or "worker failed"
                )
            if result.report is None:
                raise JobServiceError("invalid_report", "worker returned no report")
            return result.report
        except OSError as exc:
            raise JobServiceError("worker_error", str(exc)) from exc
        finally:
            await finish_cleanup(asyncio.create_task(self._cleanup(startup, exchange)))


class ActivityProbe:
    def __init__(self) -> None:
        self.active = 0
        self.peak = 0
        self.started = 0
        self.condition = asyncio.Condition()

    async def enter(self) -> None:
        async with self.condition:
            self.active += 1
            self.started += 1
            self.peak = max(self.peak, self.active)
            self.condition.notify_all()

    async def leave(self) -> None:
        async with self.condition:
            self.active -= 1
            self.condition.notify_all()

    async def wait_started(self, count: int) -> None:
        async with self.condition:
            await self.condition.wait_for(lambda: self.started >= count)


class ControlledAnalyzer:
    """Управляемый I/O-адаптер: barrier, задержка, ошибка или ожидание до отмены."""

    analyzer_id = "controlled"
    analyzer_version = "1.0"

    def __init__(
        self,
        *,
        release: asyncio.Event | None = None,
        probe: ActivityProbe | None = None,
        delay_seconds: float = 0.0,
        fail_ids: frozenset[str] = frozenset(),
        hang: bool = False,
    ) -> None:
        if delay_seconds < 0:
            raise JobServiceError("invalid_config", "delay must be nonnegative")
        self.release = release
        self.probe = probe or ActivityProbe()
        self.delay_seconds = delay_seconds
        self.fail_ids = fail_ids
        self.hang = hang
        self.cancelled = asyncio.Event()

    async def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        await self.probe.enter()
        try:
            if self.release is not None:
                await self.release.wait()
            if self.hang:
                await asyncio.Event().wait()
            if self.delay_seconds:
                await asyncio.sleep(self.delay_seconds)
            if submission.submission_id in self.fail_ids:
                raise AnalysisFailure("controlled adapter failure")
            return make_report(
                submission,
                context,
                self.analyzer_id,
                self.analyzer_version,
                (Finding("rubric_feedback", None, (), "Controlled I/O completed"),),
            )
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        finally:
            await self.probe.leave()


class CpuTokenAnalyzer:
    """CPU-нагрузка замеров: повторная токенизация, без исполнения принятого кода."""

    analyzer_id = "cpu_tokens"
    analyzer_version = "1.0"

    def __init__(self, rounds: int = 1000) -> None:
        if type(rounds) is not int or rounds < 1:
            raise JobServiceError("invalid_config", "rounds must be positive")
        self.rounds = rounds

    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        count = 0
        for _ in range(self.rounds):
            count += len(code_tokens(submission.code))
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (
                Finding(
                    "rubric_feedback",
                    None,
                    (),
                    f"Token count over {self.rounds} rounds: {count}",
                ),
            ),
        )
