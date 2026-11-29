import ast
import io
import tokenize
from dataclasses import dataclass

from .errors import AnalysisFailure

SKIPPED_TOKEN_TYPES = frozenset(
    {
        tokenize.COMMENT,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENCODING,
        tokenize.ENDMARKER,
    }
)


@dataclass(frozen=True, slots=True)
class CodeToken:
    text: str
    line: int
    end_line: int


def code_tokens(code: str) -> tuple[CodeToken, ...]:
    result = []

    try:
        ast.parse(code)

        for tok in tokenize.generate_tokens(io.StringIO(code).readline):
            if tok.type not in SKIPPED_TOKEN_TYPES:
                result.append(CodeToken(tok.string, tok.start[0], tok.end[0]))
    except (SyntaxError, tokenize.TokenError) as exc:
        raise AnalysisFailure(f"Некорректный Python: {exc}") from exc

    return tuple(result)

def token_trigrams(tokens: tuple[CodeToken, ...],) -> frozenset[tuple[str, str, str]]:
    if len(tokens) < 3:
        return frozenset()

    res: set[tuple[str, str, str]] = set()

    a = tokens[0].text
    b = tokens[1].text

    for idx in range(2, len(tokens)):
        c = tokens[idx].text

        res.add((a, b, c))

        a = b
        b = c

    return frozenset(res)