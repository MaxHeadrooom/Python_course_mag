
from school_lab.similarity import jaccard


def test_not_empty_sets_and_equal() -> None:
    set1 = frozenset({
        ("a", "+", "b"),
        ("+", "b", "+"),
        ("b", "+", "b"),
    })

    set2 = frozenset({
        ("a", "+", "b"),
        ("+", "b", "+"),
        ("b", "+", "b"),
    })

    assert jaccard(set1, set2) == 1.0


def test_not_common_elements() -> None:
    set1 = frozenset({
        ("a", "+", "b"),
        ("+", "b", "+"),
        ("b", "+", "b"),
    })

    set2 = frozenset({
        ("c", "b", "c"),
        ("l", "g", "j"),
        ("a", "d", "b"),
    })

    assert jaccard(set1, set2) == 0.0


def test_match_elements() -> None:
    set1 = frozenset({
        ("a", "+", "b"),
        ("+", "b", "+"),
        ("b", "+", "b"),
    })

    set2 = frozenset({
        ("c", "b", "c"),
        ("l", "g", "j"),
        ("a", "+", "b"),
    })

    assert jaccard(set1, set2) == 1/5


def test_match_elements_diff_size() -> None:
    set1 = frozenset({
        ("a", "+", "b"),
        ("+", "b", "+"),
        ("b", "+", "b"),
        ("b", "c", "g"),
        ("h", "l", "m")
    })

    set2 = frozenset({
        ("c", "b", "c"),
        ("l", "g", "j"),
        ("a", "+", "b"),
    })

    assert jaccard(set1, set2) == 1/7


def test_empty_sets() -> None:
    set1: frozenset[tuple[str, str, str]] = frozenset()
    set2: frozenset[tuple[str, str, str]] = frozenset()

    assert jaccard(set1, set2) is None


def test_only_one_empty_set() -> None:
    set1 = frozenset({
        ("a", "+", "b"),
        ("+", "b", "+"),
        ("b", "+", "b"),
    })

    set2: frozenset[tuple[str, str, str]] = frozenset()

    assert jaccard(set1, set2) == 0.0
    assert jaccard(set2, set1) == 0.0
