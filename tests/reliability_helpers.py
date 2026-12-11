from collections.abc import Sequence

from school_lab.analyzers import AnalysisContext, make_report
from school_lab.jobs import JobServiceError
from school_lab.models import AnalysisReport, Submission
from school_lab.reliability import TransientAnalysisError


class FlakyAnalyzer:
    analyzer_id = "flaky"
    analyzer_version = "1.0"
    recovery_safe = True  # тестовый анализатор не имеет внешних побочных эффектов

    def __init__(self, failures: Sequence[str] = ()) -> None:
        self.failures = tuple(failures)
        self.calls = 0

    async def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        self.calls += 1
        if self.calls <= len(self.failures):
            code = self.failures[self.calls - 1]
            if code == "dependency_unavailable":
                raise TransientAnalysisError("PRIVATE_TOKEN and full submitted code must never be logged")
            raise JobServiceError(code, "PRIVATE_TOKEN and full submitted code must never be logged")
        return make_report(submission, context, self.analyzer_id, self.analyzer_version, ())
