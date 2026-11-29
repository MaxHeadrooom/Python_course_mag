"""Детерминированный учебный корпус. Реальные работы студентов не используются."""

import io
import json
import tokenize
from dataclasses import asdict
from itertools import combinations
from pathlib import Path

from school_lab.hashing import stable_hash, submission_hash
from school_lab.models import AIDeclaration, Assignment, Submission

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "lr2"
TEMPLATE = "from typing import Iterable\n"
SEED = 20261129

# Каждый исходник написан отдельно для учебного корпуса; варианты имеют явного родителя.
BASES = [
    "def solve(values):\n    total = 0\n    for value in values:\n        if value >= 0:\n            total += value * value\n    return total\n",
    "def solve(values):\n    return sum(value ** 2 for value in values if value >= 0)\n",
    "def solve(values):\n    total = 0\n    index = 0\n    while index < len(values):\n        value = values[index]\n        total += value ** 2 if value >= 0 else 0\n        index += 1\n    return total\n",
    "def solve(values):\n    if not values:\n        return 0\n    first, *rest = values\n    return (first * first if first >= 0 else 0) + solve(rest)\n",
    "def solve(values):\n    squares = [value * value for value in values if value >= 0]\n    return sum(squares)\n",
    "def solve(values):\n    result = []\n    for item in values:\n        if item < 0:\n            continue\n        result.append(pow(item, 2))\n    return sum(result)\n",
    "def solve(values):\n    seen = set()\n    result = []\n    for value in values:\n        if value not in seen:\n            seen.add(value)\n            result.append(value)\n    return result\n",
    "def solve(values):\n    return list(dict.fromkeys(values))\n",
    "def solve(values):\n    result = []\n    for value in values:\n        if value not in result:\n            result.append(value)\n    return result\n",
    "def solve(values):\n    if not values:\n        return []\n    first, *rest = values\n    return [first] + solve([value for value in rest if value != first])\n",
    "def solve(values):\n    result = []\n    index = 0\n    while index < len(values):\n        current = values[index]\n        if current not in values[:index]:\n            result.append(current)\n        index += 1\n    return result\n",
    "def solve(values):\n    positions = {}\n    for index, value in enumerate(values):\n        positions.setdefault(value, index)\n    return sorted(positions, key=positions.get)\n",
]


def renamed(source: str) -> str:
    names = {
        name: f"renamed_{i}"
        for i, name in enumerate(
            (
                "solve",
                "values",
                "value",
                "total",
                "index",
                "first",
                "rest",
                "squares",
                "result",
                "item",
                "seen",
                "current",
                "positions",
            )
        )
    }
    return tokenize.untokenize(
        [
            (
                token.type,
                names.get(token.string, token.string)
                if token.type == tokenize.NAME
                else token.string,
            )
            for token in tokenize.generate_tokens(io.StringIO(source).readline)
        ]
    )


def write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def build() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    assignments = [
        Assignment("lr2-squares", TEMPLATE, ("Сумма квадратов неотрицательных чисел",)),
        Assignment(
            "lr2-unique", TEMPLATE, ("Уникальные значения в порядке первого появления",)
        ),
    ]
    records: list[Submission] = []
    origins: list[dict[str, object]] = []

    def add(
        code: str,
        family: str,
        assignment: str,
        split: str,
        variant: str,
        parent: str | None = None,
    ) -> None:
        submission_id = f"{family}-{variant}"
        record = Submission(
            1,
            submission_id,
            f"student-{len(records):03d}",
            assignment,
            "2026-11-29T12:00:00+03:00",
            "Синтетический учебный пример.",
            code,
            "lr2-template-v1" if TEMPLATE in code else None,
            AIDeclaration(False, None, None, True),
        )
        records.append(record)
        origins.append(
            {
                "submission_id": submission_id,
                "assignment_id": assignment,
                "family_id": family,
                "split": split,
                "variant": variant,
                "parent_id": parent,
                "origin": "synthetic authored example; no student data",
                "submission_hash": submission_hash(record),
            }
        )

    for i, body in enumerate(BASES):
        family = f"family-{i:02d}"
        assignment_id = assignments[i // 6].assignment_id
        split = "tuning" if i % 6 < 4 else "evaluation"
        base = TEMPLATE + "\n" + body
        parent = f"{family}-base"
        add(base, family, assignment_id, split, "base")
        add(base, family, assignment_id, split, "copy", parent)
        add(
            TEMPLATE
            + "\n# Только комментарий и форматирование\n"
            + body.replace(" = ", "="),
            family,
            assignment_id,
            split,
            "formatted",
            parent,
        )
        add(
            TEMPLATE + "\n" + renamed(body),
            family,
            assignment_id,
            split,
            "renamed",
            parent,
        )

    for assignment in assignments:
        for i, split in enumerate(("tuning", "tuning", "evaluation")):
            add(
                TEMPLATE,
                f"template-{assignment.assignment_id}-{i}",
                assignment.assignment_id,
                split,
                "template_only",
            )
        for i, code in enumerate(("", "x =\n", "x\n")):
            add(
                code,
                f"edge-{assignment.assignment_id}-{i}",
                assignment.assignment_id,
                "evaluation",
                ("empty", "invalid", "short")[i],
            )

    pairs = []
    code_by_id = {record.submission_id: record.code for record in records}
    for left, right in combinations(origins, 2):
        if (
            left["assignment_id"] != right["assignment_id"]
            or left["split"] != right["split"]
        ):
            continue
        pairs.append(
            {
                "left_id": left["submission_id"],
                "right_id": right["submission_id"],
                "split": left["split"],
                "derivation_relation": left["family_id"] == right["family_id"],
                "template_only": (
                    left["variant"] == "template_only"
                    or right["variant"] == "template_only"
                )
                and TEMPLATE in code_by_id[str(left["submission_id"])]
                and TEMPLATE in code_by_id[str(right["submission_id"])],
            }
        )

    with (OUT / "submissions.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")
    write_json(OUT / "assignments.json", [asdict(item) for item in assignments])
    write_json(OUT / "provenance.json", origins)
    write_json(OUT / "pairs.json", pairs)
    write_json(
        OUT / "manifest.json",
        {
            "seed": SEED,
            "records": len(records),
            "pairs": len(pairs),
            "corpus_hash": stable_hash([asdict(item) for item in records]),
            "provenance_hash": stable_hash(origins),
            "pairs_hash": stable_hash(pairs),
        },
    )
    write_json(
        OUT / "config.json",
        {
            "method": "token",
            "threshold": 0.5,
            "analyzer_version": "2.0",
            "template_version": "1",
            "index_version": "1",
            "evidence_limit": 5,
        },
    )
    print(f"corpus: {len(records)} submissions, {len(pairs)} labelled pairs")


if __name__ == "__main__":
    build()
