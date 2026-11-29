import ast
import io
import tokenize
from dataclasses import dataclass

from .errors import AnalysisFailure
from .templates import template_line_numbers

Trigram = tuple[str, str, str]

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


@dataclass(frozen=True, slots=True)
class TrigramOccurrence:
    feature: Trigram
    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class CodeFeatures:
    occurrences: tuple[TrigramOccurrence, ...]
    template_lines: frozenset[int]
    error: str | None = None

    @property
    def values(self) -> frozenset[Trigram]:
        return frozenset(item.feature for item in self.occurrences)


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


def token_trigrams(
    tokens: tuple[CodeToken, ...],
) -> frozenset[tuple[str, str, str]]:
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


def trigram_occurrences(tokens: tuple[CodeToken, ...]) -> tuple[TrigramOccurrence, ...]:
    result = []
    for i in range(len(tokens) - 2):
        a, b, c = tokens[i : i + 3]
        result.append(TrigramOccurrence((a.text, b.text, c.text), a.line, c.end_line))
    return tuple(result)


class NameNormalizer(ast.NodeTransformer):
    """Одно имя получает один номер в порядке обхода дерева, без scope analysis."""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}

    def normalized(self, name: str) -> str:
        if name not in self.names:
            self.names[name] = f"name_{len(self.names)}"
        return self.names[name]

    def visit_Name(self, node: ast.Name) -> ast.Name:
        node.id = self.normalized(node.id)
        return node

    def visit_arg(self, node: ast.arg) -> ast.arg:
        node.arg = self.normalized(node.arg)
        self.generic_visit(node)
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
        node.name = self.normalized(node.name)
        self.generic_visit(node)
        return node

    def visit_AsyncFunctionDef(
        self, node: ast.AsyncFunctionDef
    ) -> ast.AsyncFunctionDef:
        node.name = self.normalized(node.name)
        self.generic_visit(node)
        return node


def ast_occurrences(code: str) -> tuple[TrigramOccurrence, ...]:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise AnalysisFailure(f"Некорректный Python: {exc}") from exc

    tree = NameNormalizer().visit(tree)
    result = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.stmt, ast.expr, ast.arg)):
            start = node.lineno
            end = node.end_lineno or start
            feature = (
                "ast",
                type(node).__name__,
                ast.dump(node, include_attributes=False),
            )
            result.append(TrigramOccurrence(feature, start, end))
    return tuple(result)


def extract_features(
    code: str, template: str = "", method: str = "token"
) -> CodeFeatures:
    if method not in {"token", "ast"}:
        raise AnalysisFailure(f"unknown similarity method: {method}")

    excluded = template_line_numbers(code, template)
    try:
        if method == "token":
            occurrences = trigram_occurrences(code_tokens(code))
        else:
            occurrences = ast_occurrences(code)
    except AnalysisFailure as exc:
        return CodeFeatures((), excluded, str(exc))

    # Сначала строим окна, затем исключаем пересекающие шаблон.
    # Иначе после удаления шаблона появились бы ложные соседние токены.
    result = tuple(
        item
        for item in occurrences
        if not any(
            line in excluded for line in range(item.start_line, item.end_line + 1)
        )
    )
    return CodeFeatures(result, excluded)
