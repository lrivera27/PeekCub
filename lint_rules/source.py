"""Source facts shared by the offline checks."""
import ast
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
import tokenize
from typing import Final, Iterable, Iterator, Literal, TypeAlias


Function: TypeAlias = ast.FunctionDef | ast.AsyncFunctionDef
Site: TypeAlias = ast.stmt | ast.expr | ast.arg | ast.alias | ast.ExceptHandler
Severity: TypeAlias = Literal["error", "review"]
LOOPS: Final = (ast.For, ast.AsyncFor, ast.While, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
EXITS: Final = (ast.Return, ast.Raise, ast.Continue, ast.Break)


@dataclass(frozen=True, order=True)
class Finding:
    line: int
    rule: str
    message: str
    column: int = 1
    severity: Severity = "error"


def flag(node: Site, rule: str, message: str, severity: Severity = "error") -> Finding:
    return Finding(node.lineno, rule, message, node.col_offset + 1, severity)


def name(node: ast.expr | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def annotation(node: ast.expr | None) -> ast.expr | None:
    """Parse forward references as syntax only."""
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        return node
    try:
        return ast.parse(node.value, mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        return None


def parameters(method: Function) -> list[ast.arg]:
    args = method.args
    other = [p for p in (args.vararg, args.kwarg) if p is not None]
    return [*args.posonlyargs, *args.args, *args.kwonlyargs, *other]


def _module(path: Path) -> str:
    parts = [] if path.stem == "__init__" else [path.stem]
    for folder in path.parents:
        if not (folder / "__init__.py").is_file():
            break
        parts.insert(0, folder.name)
    return ".".join(parts)


def imported_names(statements: Iterable[ast.AST], package: str) -> Iterator[tuple[str, str]]:
    for statement in statements:
        if isinstance(statement, ast.Import):
            for item in statement.names:
                yield item.asname or item.name, item.name
            continue
        if not isinstance(statement, ast.ImportFrom):
            continue
        parents = package.split(".") if statement.level else []
        prefix = parents[:max(0, len(parents) + 1 - statement.level)]
        for item in statement.names:
            parts = [*prefix, statement.module or "", item.name]
            yield item.asname or item.name, ".".join(filter(None, parts))


def _bindings(statements: Iterable[ast.AST], package: str) -> dict[str, str]:
    return {key.partition(".")[0]: symbol.partition(".")[0] if "." in key else symbol
            for key, symbol in imported_names(statements, package)}


def _local_imports(parents: dict[ast.AST, ast.AST], package: str) -> dict[Function, dict[str, str]]:
    local: dict[Function, dict[str, str]] = {}
    for node, owner in parents.items():
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        while not isinstance(owner, (Function, ast.Module, ast.ClassDef)):
            owner = parents[owner]
        if isinstance(owner, Function):
            local.setdefault(owner, {}).update(_bindings([node], package))
    return local


@dataclass(frozen=True)
class Source:
    path: Path
    module: str
    tree: ast.Module
    imports: dict[str, str]
    local_imports: dict[Function, dict[str, str]]
    parents: dict[ast.AST, ast.AST]
    comments: dict[int, str]
    lines: list[str]

    @property
    def tests(self) -> bool:
        return (self.path.stem.startswith("test_") or self.path.parent.name == "tests"
                or "tests" in self.module.split("."))

    def ancestors(self, node: ast.AST) -> Iterator[ast.AST]:
        while node in self.parents:
            node = self.parents[node]
            yield node

    def label(self, statement: ast.stmt) -> str:
        line = statement.lineno - 1
        if line not in self.comments:
            return ""
        if not self.lines[line - 1].lstrip().startswith("#"):
            return ""
        return self.comments[line]

    def imported(self, node: ast.Name) -> str | None:
        for scope in self.ancestors(node):
            if not isinstance(scope, Function):
                continue
            if node.id in self.local_imports.get(scope, {}):
                return self.local_imports[scope][node.id]
            if any(arg.arg == node.id for arg in parameters(scope)):
                return None
        return self.imports.get(node.id)

    def reference(self, node: ast.expr | None) -> str:
        if isinstance(node, ast.Name):
            return self.imported(node) or node.id
        if isinstance(node, ast.Attribute):
            return self.reference(node.value) + "." + node.attr
        return ""


def read(path: Path) -> Source | Finding:
    try:
        text = path.read_text(encoding="utf-8-sig")
        tree = ast.parse(text, filename=str(path), feature_version=(3, 11))
        # Verify scopes, including illegal top-level statements, without running inspected code.
        compile(tree, str(path), "exec", dont_inherit=True)
        comments = {token.start[0]: token.string.lstrip("#").strip()
                    for token in tokenize.generate_tokens(StringIO(text).readline)
                    if token.type == tokenize.COMMENT}
    except SyntaxError as error:
        return Finding(error.lineno or 1, "SyntaxError", error.msg, error.offset or 1)
    except (OSError, UnicodeError) as error:
        return Finding(1, "ReadError", str(error))
    except (tokenize.TokenError, RecursionError, ValueError) as error:
        return Finding(1, "SyntaxError", str(error))

    module = _module(path)
    package = module if path.stem == "__init__" else module.rpartition(".")[0]
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    imports = _bindings(tree.body, package)
    local = _local_imports(parents, package)
    return Source(path, module, tree, imports, local, parents, comments, text.split("\n"))
