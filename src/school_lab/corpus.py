import json
from pathlib import Path

from .comparison import ComparisonConfig
from .errors import AnalysisFailure
from .models import Assignment


def load_assignments(path: Path) -> dict[str, Assignment]:
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise AnalysisFailure("assignments must be a list")
    result = {}
    for item in data:
        if not isinstance(item, dict) or set(item) != {
            "assignment_id",
            "allowed_template",
            "requirements",
        }:
            raise AnalysisFailure("invalid assignment fields")
        assignment_id = item["assignment_id"]
        template = item["allowed_template"]
        requirements = item["requirements"]
        if not isinstance(assignment_id, str) or not assignment_id.strip():
            raise AnalysisFailure("assignment_id must be nonempty")
        if not isinstance(template, str) or not isinstance(requirements, list):
            raise AnalysisFailure("invalid template or requirements")
        if not all(isinstance(value, str) and value.strip() for value in requirements):
            raise AnalysisFailure("requirements must be nonempty strings")
        if assignment_id in result:
            raise AnalysisFailure("duplicate assignment_id")
        result[assignment_id] = Assignment(assignment_id, template, tuple(requirements))
    if not result:
        raise AnalysisFailure("assignments must not be empty")
    return result


def load_comparison_config(path: Path) -> ComparisonConfig:
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise AnalysisFailure("config must be an object")
    allowed = {
        "method",
        "threshold",
        "analyzer_version",
        "template_version",
        "index_version",
        "evidence_limit",
    }
    if set(data) - allowed:
        raise AnalysisFailure("unknown comparison config fields")
    try:
        return ComparisonConfig(**data)
    except TypeError as exc:
        raise AnalysisFailure("invalid comparison config") from exc
