"""Resolve calls through named local helpers without importing their code."""
import ast
from collections import deque
from dataclasses import dataclass
import sys
from typing import Final, Iterable, Iterator

from .source import Finding, Function, Source, annotation, flag, name, parameters


ROLES: Final = {"UseCase": "Execute", "Orchestrator": "Orchestrate", "Processor": "Process", "Command": "run"}


def role(source: Source, cls: ast.ClassDef) -> str:
    bases = (base.value if isinstance(base, ast.Subscript) else base for base in cls.bases)
    if any(source.reference(base) in {"Protocol", "typing.Protocol"} for base in bases):
        return ""
    for suffix, entry in ROLES.items():
        if cls.name.endswith(suffix):
            return entry

    # Check misnamed implementations, but don't mistake a server's run() for a CLI command
    methods = {method.name.casefold() for method in cls.body if isinstance(method, Function)}
    return next((n for n in ("Execute", "Orchestrate", "Process") if n.casefold() in methods), "")


def _qualified(source: Source, target: ast.expr | None) -> str:
    symbol = source.reference(target)
    while isinstance(target, ast.Attribute):
        target = target.value
    if isinstance(target, ast.Name) and source.imported(target):
        return symbol
    return f"{source.module}.{symbol}"


def _fields(source: Source, cls: ast.ClassDef) -> dict[str, str]:
    fields = {"self": f"{source.module}.{cls.name}"}
    for stmt in cls.body:
        if isinstance(stmt, ast.AnnAssign):
            fields["self." + name(stmt.target)] = _qualified(source, annotation(stmt.annotation))
        if not isinstance(stmt, Function) or stmt.name != "__init__":
            continue
        hints = {arg.arg: _qualified(source, annotation(arg.annotation)) for arg in parameters(stmt)}
        for line in stmt.body:
            if isinstance(line, ast.AnnAssign):
                fields[source.reference(line.target)] = _qualified(source, annotation(line.annotation))
            if not isinstance(line, ast.Assign) or not isinstance(line.value, ast.Name):
                continue
            if line.value.id in hints:
                fields[source.reference(line.targets[0])] = hints[line.value.id]
    return fields


def _constructed_type(source: Source, call: ast.Call) -> str:
    if isinstance(call.func, ast.Attribute) and call.func.attr == "create":
        return _qualified(source, call.func.value)
    return _qualified(source, call.func)


def _target(source: Source, expr: ast.expr, types: dict[str, str]) -> str:
    if not isinstance(expr, ast.Attribute):
        return _qualified(source, expr)
    receiver = source.reference(expr.value)
    if isinstance(expr.value, ast.Call):
        return _constructed_type(source, expr.value) + "." + expr.attr
    if receiver in types:
        return types[receiver] + "." + expr.attr
    return _qualified(source, expr)


def _entry(expr: ast.expr, target: str) -> str:
    if target.partition(".")[0] in sys.stdlib_module_names:
        return ""
    action = target.rpartition(".")[2]
    owner = target.rpartition(".")[0].rpartition(".")[2]
    if action == "run" and owner.lower().endswith("command"):
        return action
    if isinstance(expr, ast.Attribute) and action in {"Execute", "Orchestrate", "Process"}:
        return action
    return ""


def _forbidden(caller: str, step: str) -> bool:
    if caller == "Execute":
        return True
    if caller == "Orchestrate":
        return step != "Execute"
    return step in ("Process", "run")


@dataclass(frozen=True)
class Edge:
    site: ast.Call
    target: str
    step: str


def _edges(source: Source, method: Function, fields: dict[str, str]) -> Iterator[Edge]:
    types = {arg.arg: _qualified(source, annotation(arg.annotation)) for arg in parameters(method) if arg.annotation}
    types.update(fields)
    aliases: dict[str, ast.Attribute] = {}
    for stmt in ast.walk(method):
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            types[stmt.target.id] = _qualified(source, annotation(stmt.annotation))
        if isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name) and isinstance(stmt.value, ast.Call):
            types.setdefault(stmt.targets[0].id, _constructed_type(source, stmt.value))
        if not isinstance(stmt, (ast.Assign, ast.AnnAssign)) or not isinstance(stmt.value, ast.Attribute):
            continue
        variable = stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
        if isinstance(variable, ast.Name) and stmt.value.attr in ROLES.values():
            aliases[variable.id] = stmt.value
    for call in ast.walk(method):
        if not isinstance(call, ast.Call):
            continue
        alias = aliases.get(call.func.id) if isinstance(call.func, ast.Name) else None
        expr = alias if alias is not None and alias.lineno < call.lineno else call.func
        target = _target(source, expr, types)
        yield Edge(call, target, _entry(expr, target))


def command_calls(source: Source, method: Function) -> set[ast.Call]:
    return {edge.site for edge in _edges(source, method, {}) if edge.step == "run" and edge.target.endswith("Command.run")}


def _record_constructors(source: Source, cls: ast.ClassDef) -> Iterator[str]:
    decorators = (d.func if isinstance(d, ast.Call) else d for d in cls.decorator_list)
    if not any(source.reference(d) in ("dataclass", "dataclasses.dataclass") for d in decorators):
        return
    symbol = f"{source.module}.{cls.name}"
    yield symbol
    for method in cls.body:
        if not isinstance(method, ast.FunctionDef) or not method.name.startswith("from_"):
            continue
        if not any(name(d) in ("classmethod", "staticmethod") for d in method.decorator_list):
            continue
        returned = annotation(method.returns)
        if _qualified(source, returned) == symbol or source.reference(returned) in ("Self", "typing.Self"):
            yield f"{symbol}.{method.name}"


class CallGraph:
    def __init__(self, sources: Iterable[Source]) -> None:
        self._edges: dict[str, list[Edge]] = {}
        self._methods: dict[Function, str] = {}
        self._records: set[str] = set()
        for source in sources:
            if not source.tests:
                self._index(source)

    def _index(self, source: Source) -> None:
        for stmt in source.tree.body:
            if isinstance(stmt, Function):
                self._edges[f"{source.module}.{stmt.name}"] = list(_edges(source, stmt, {}))
            if not isinstance(stmt, ast.ClassDef):
                continue
            self._records.update(_record_constructors(source, stmt))
            fields = _fields(source, stmt)
            for method in stmt.body:
                if not isinstance(method, Function):
                    continue
                symbol = f"{source.module}.{stmt.name}.{method.name}"
                self._methods[method] = symbol
                self._edges[symbol] = list(_edges(source, method, fields))

    def record(self, source: Source, target: ast.expr) -> bool:
        return _qualified(source, target) in self._records

    def _trace(self, caller: str, first: Edge) -> str:
        queue = deque([(first, first.target)])
        visited: set[str] = set()
        while queue:
            edge, path = queue.popleft()
            if edge.target in visited:
                continue
            visited.add(edge.target)
            if edge.step and _forbidden(caller, edge.step):
                return path
            if edge.step:
                continue
            for item in self._edges.get(edge.target, []):
                queue.append((item, f"{path} -> {item.target}"))
        return ""

    def boundaries(self, cls: ast.ClassDef, caller: str) -> Iterator[Finding]:
        rule = "ARCH-15" if caller == "Execute" else "ARCH-03"
        for method in cls.body:
            if not isinstance(method, Function) or method not in self._methods:
                continue
            owner = self._methods[method]
            for edge in self._edges[owner]:
                # Calls inside private methods already belong to their enclosing role
                if edge.target.startswith(owner.rpartition(".")[0] + ".") and not edge.step:
                    continue
                path = self._trace(caller, edge)
                if path:
                    yield flag(edge.site, rule, f"Forbidden workflow call from {cls.name} through {path}.")
