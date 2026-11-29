import pytest

from school_lab.errors import AnalysisFailure
from school_lab.features import CodeToken, code_tokens, token_trigrams


def test_tokenize_comments() -> None:
    code = "x = 1  # note\n"

    res = code_tokens(code)

    assert res == (
        CodeToken("x", 1, 1),
        CodeToken("=", 1, 1),
        CodeToken("1", 1, 1),
    )


def test_comment_only_code_gives_no_tokens() -> None:
    code = "#afjhsodfi \n # note\n"

    res = code_tokens(code)

    assert res == ()


def test_service_tokens_removed() -> None:
    code = "if x:\n    y = 1\n"

    res = code_tokens(code)

    assert res == (
        CodeToken("if", 1, 1),
        CodeToken("x", 1, 1),
        CodeToken(":", 1, 1),
        CodeToken("y", 2, 2),
        CodeToken("=", 2, 2),
        CodeToken("1", 2, 2),
    )


def test_tokenize_lines() -> None:
    code = "a = 1\n\nb = 2\n"

    res = code_tokens(code)

    assert res == (
        CodeToken("a", 1, 1),
        CodeToken("=", 1, 1),
        CodeToken("1", 1, 1),
        CodeToken("b", 3, 3),
        CodeToken("=", 3, 3),
        CodeToken("2", 3, 3),
    )


def test_formatting_does_not_change_tokens() -> None:
    code = "x=1+2"
    code2 = "x  =  1 + 2"

    res = code_tokens(code)
    res2 = code_tokens(code2)

    assert res == res2


def test_tokenize_empty() -> None:
    code = ""

    res = code_tokens(code)

    assert res == ()


def test_wrong_syntax() -> None:
    code = "x =\n"

    with pytest.raises(AnalysisFailure, match="Некорректный Python"):
        code_tokens(code)


def test_wrong_syntax_list() -> None:
    code = "values = [1, 2\n"

    with pytest.raises(AnalysisFailure, match="Некорректный Python"):
        code_tokens(code)


def test_trigrams_normal() -> None:
    tokens = (
        CodeToken("a", 1, 1),
        CodeToken("=", 1, 1),
        CodeToken("b", 1, 1),
        CodeToken("+", 1, 1),
        CodeToken("c", 1, 1)
    )

    res = token_trigrams(tokens)

    assert len(res) == 3
    assert res == frozenset({
        ("a", "=", "b"),
        ("=", "b", "+"),
        ("b", "+", "c")
    })


def test_equally_3() -> None:
    tokens = (
        CodeToken("a", 1, 1),
        CodeToken("+", 1, 1),
        CodeToken("b", 1, 1),
    )

    res = token_trigrams(tokens)

    assert len(res) == 1
    assert res == frozenset({
        ("a", "+", "b")
    })


def test_different_lines() -> None:
    tokens = (
        CodeToken("a", 1, 1),
        CodeToken("+", 2, 2),
        CodeToken("b", 3, 3),
    )

    res = token_trigrams(tokens)

    assert len(res) == 1
    assert res == frozenset({
        ("a", "+", "b")
    })


def test_empty_result() -> None:
    tokens: tuple[CodeToken, ...] = (
        CodeToken("a", 1, 1),
        CodeToken("+", 2, 2)
    )

    res = token_trigrams(tokens)

    assert len(res) == 0
    assert res == frozenset({
    })

    tokens = (
        CodeToken("a", 1, 1),
    )

    res = token_trigrams(tokens)

    assert len(res) == 0
    assert res == frozenset({
    })

    tokens = (
    )

    res = token_trigrams(tokens)

    assert len(res) == 0
    assert res == frozenset({
    })


def test_all_elements_are_unique() -> None:
    tokens = (
        CodeToken("a", 1, 1),
        CodeToken("+", 1, 1),
        CodeToken("b", 1, 1),
        CodeToken("+", 1, 1),
        CodeToken("b", 1, 1),
        CodeToken("+", 1, 1),
        CodeToken("b", 1, 1)
    )

    res = token_trigrams(tokens)

    assert len(res) == 3
    assert res == frozenset({
        ("a", "+", "b"),
        ("+", "b", "+"),
        ("b", "+", "b"),
    })


def test_lines_mean_none() -> None:
    tokens = (
        CodeToken("a", 1, 1),
        CodeToken("+", 1, 1),
        CodeToken("b", 1, 1),
    )

    res = token_trigrams(tokens)

    tokens = (
        CodeToken("a", 1, 1),
        CodeToken("+", 2, 2),
        CodeToken("b", 3, 3),
    )

    res2 = token_trigrams(tokens)

    assert res == res2


def test_end() -> None:
    code = 'text = """hello\nworld"""\n'

    res = code_tokens(code)

    assert res == (
        CodeToken("text", 1, 1),
        CodeToken("=", 1, 1),
        CodeToken('"""hello\nworld"""', 1, 2),
    )
