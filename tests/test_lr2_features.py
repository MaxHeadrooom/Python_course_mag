from dataclasses import FrozenInstanceError

import pytest

from school_lab.features import (
    CodeToken,
    TrigramOccurrence,
    code_tokens,
    extract_features,
    trigram_occurrences,
)
from school_lab.templates import template_line_numbers


def test_occurrences_have_original_lines() -> None:
    tokens = (
        CodeToken("a", 1, 1),
        CodeToken("=", 1, 1),
        CodeToken("b", 3, 3),
        CodeToken("+", 3, 3),
        CodeToken("c", 4, 4),
    )
    assert trigram_occurrences(tokens) == (
        TrigramOccurrence(("a", "=", "b"), 1, 3),
        TrigramOccurrence(("=", "b", "+"), 1, 3),
        TrigramOccurrence(("b", "+", "c"), 3, 4),
    )


@pytest.mark.parametrize("count", [0, 1, 2])
def test_short_occurrences(count: int) -> None:
    assert trigram_occurrences(tuple(CodeToken("x", 1, 1) for _ in range(count))) == ()


def test_repeated_occurrences_are_kept() -> None:
    result = trigram_occurrences(code_tokens("x + x + x\n"))
    assert len(result) == 3
    assert result[0] == result[2]


def test_occurrence_has_multiline_end() -> None:
    result = trigram_occurrences(code_tokens('text = """hello\nworld"""\n'))
    assert result == (TrigramOccurrence(("text", "=", '"""hello\nworld"""'), 1, 2),)


def test_occurrence_is_frozen() -> None:
    item = TrigramOccurrence(("a", "=", "b"), 1, 1)
    with pytest.raises(FrozenInstanceError):
        item.start_line = 2  # type: ignore[misc]


def test_template_lines_include_all_exact_blocks() -> None:
    assert template_line_numbers("a\nb\na\nb\n", "a\nb\n") == frozenset({1, 2, 3, 4})
    assert template_line_numbers("a\n", "   \n") == frozenset()
    assert template_line_numbers(" a\n", "a\n") == frozenset()


def test_template_removed_after_windows_without_false_neighbours() -> None:
    features = extract_features("a\nimport os\nb + c\n", "import os\n")
    assert features.template_lines == frozenset({2})
    assert features.values == frozenset({("b", "+", "c")})
    assert ("a", "b", "+") not in features.values


@pytest.mark.parametrize("method", ["token", "ast"])
def test_allowed_template_only_has_no_features(method: str) -> None:
    features = extract_features(
        "from typing import Iterable\n", "from typing import Iterable\n", method
    )
    assert features.values == frozenset()
    assert features.error is None


@pytest.mark.parametrize("method", ["token", "ast"])
def test_invalid_source_is_explicit(method: str) -> None:
    features = extract_features("x =\n", method=method)
    assert features.error is not None
    assert "Некорректный Python" in features.error
    assert features.values == frozenset()


def test_renaming_changes_token_but_preserves_ast() -> None:
    left = "def solve(values):\n    return sum(values)\n"
    right = "def renamed(items):\n    return sum(items)\n"
    assert extract_features(left).values != extract_features(right).values
    assert (
        extract_features(left, method="ast").values
        == extract_features(right, method="ast").values
    )


@pytest.mark.parametrize("method", ["token", "ast"])
def test_features_ignore_formatting_and_preserve_source_bounds(method: str) -> None:
    a = extract_features("x=1+2\n", method=method)
    b = extract_features("\n# comment\nx = 1 + 2\n", method=method)
    assert a.values == b.values
    assert all(1 <= item.start_line <= item.end_line <= 3 for item in b.occurrences)


def test_multiline_template_overlap_is_excluded() -> None:
    features = extract_features('x = """hello\nworld"""\n', 'world"""\n')
    assert features.values == frozenset()


def test_unknown_method_is_configuration_error() -> None:
    from school_lab.errors import AnalysisFailure

    with pytest.raises(AnalysisFailure):
        extract_features("x = 1", method="unknown")
