import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from .comparison import ComparisonConfig
from .corpus import load_assignments, load_comparison_config
from .errors import AnalysisFailure
from .similarity_service import SimilarityService
from .sources import JSONLSource


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Сравнение учебных сдач ЛР 2")
    commands = parser.add_subparsers(dest="command", required=True)
    compare = commands.add_parser("compare")
    compare.add_argument("--corpus", type=Path, required=True)
    compare.add_argument("--assignments", type=Path, required=True)
    compare.add_argument("--config", type=Path)
    compare.add_argument("--submission-id", required=True)
    compare.add_argument("--top-k", type=int, default=5)
    compare.add_argument("--mode", choices=("full", "indexed"), default="indexed")
    compare.add_argument("--assignment-id")
    compare.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        config = (
            load_comparison_config(args.config) if args.config else ComparisonConfig()
        )
        service = SimilarityService(load_assignments(args.assignments), config)
        summary = service.import_source(JSONLSource(args.corpus))
        result = service.top_k(
            args.submission_id, args.top_k, args.mode, args.assignment_id
        )
        payload = {
            "import": asdict(summary),
            "search": asdict(result),
            "index_hash": service.index.fingerprint(),
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text + "\n", encoding="utf-8", newline="\n")
        else:
            print(text)
        return 0 if not summary.errors else 1
    except (AnalysisFailure, OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
