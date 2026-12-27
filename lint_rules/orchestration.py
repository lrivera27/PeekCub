"""Allowed statements and result handoffs in PeekCub workflows."""
import ast
from typing import Iterator

from .calls import CallGraph
from .source import EXITS, Finding, Function, Source, flag, name


def _named(value: ast.expr) -> bool:
    while isinstance(value, ast.Attribute):
        value = value.value
    if isinstance(value, ast.Subscript) and isinstance(value.slice, ast.Constant):
        return isinstance(value.slice.value, str) and _named(value.value)
    return isinstance(value, ast.Name)


def _arguments(call: ast.Call) -> list[ast.expr]:
    return [*call.args, *(item.value for item in call.keywords)]


def _check_value(source: Source, graph: CallGraph, stmt: ast.Return | ast.Assign | ast.AnnAssign) -> Iterator[Finding]:
    value = stmt.value
    if isinstance(stmt, ast.Return) and isinstance(value, ast.Name):
        return
    if not isinstance(value, ast.Call):
        yield flag(stmt, "ARCH-24", "Keep only Execute steps, named request construction and result returns.")
        return

    action = name(value.func)
    args = _arguments(value)
    execute = action == "Execute" and isinstance(value.func, ast.Attribute)
    if execute and (not _named(value.func) or len(args) != 1 or not _named(args[0])):
        yield flag(value, "ARCH-24", "Call Execute with one named input or property.")
        return
    if execute:
        return
    if graph.record(source, value.func) and not isinstance(stmt, ast.Return) and all(map(_named, args)):
        return
    if action in ("Failure", "Success") and args and all(_named(arg) or isinstance(arg, ast.Constant) for arg in args):
        return
    yield flag(value, "ARCH-24", "Move this transformation or call to the operation that owns it.")


def _route(test: ast.expr) -> bool:
    if _named(test) or isinstance(test, ast.Constant):
        return True
    if isinstance(test, ast.Call):
        return name(test.func) == "isinstance" and len(test.args) == 2 and all(map(_named, test.args))
    if isinstance(test, ast.UnaryOp):
        return isinstance(test.op, ast.Not) and _route(test.operand)
    if isinstance(test, ast.BoolOp):
        return all(map(_route, test.values))
    if isinstance(test, ast.Compare):
        return all(isinstance(op, (ast.Is, ast.IsNot, ast.Eq, ast.NotEq)) for op in test.ops) and all(
            map(_route, [test.left, *test.comparators]))
    return False


def _assignment(source: Source, graph: CallGraph, stmt: ast.Assign | ast.AnnAssign) -> Iterator[Finding]:
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    variable = targets[0]
    if len(targets) != 1 or not isinstance(variable, ast.Name) or variable.id == "_":
        yield flag(stmt, "ARCH-24", "Name the intermediate result.")
        return
    yield from _check_value(source, graph, stmt)


def flow(source: Source, graph: CallGraph, method: Function) -> Iterator[Finding]:
    steps: set[str] = set()
    for stmt in ast.walk(method):
        if isinstance(stmt, ast.Call) and name(stmt.func) == "Execute" and isinstance(stmt.func, ast.Attribute):
            steps.add(source.reference(stmt.func.value))
        if stmt is method or not isinstance(stmt, ast.stmt):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt is method.body[0]:
            continue
        if isinstance(stmt, ast.If) and _route(stmt.test):
            continue
        if isinstance(stmt, ast.Return):
            yield from _check_value(source, graph, stmt)
            continue
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            yield from _assignment(source, graph, stmt)
            continue
        yield flag(stmt, "ARCH-24", "Keep only named steps, routing guards and returns in Orchestrate.")
    if len(steps) < 2:
        yield flag(method, "ARCH-05", "Check whether the caller can invoke the lone operation directly.", "review")


def _next(source: Source, stmt: ast.stmt) -> ast.stmt | None:
    block = source.parents[stmt]
    for _, value in ast.iter_fields(block):
        if not isinstance(value, list):
            continue
        for current, following in zip(value, value[1:]):
            if current is stmt and isinstance(following, ast.stmt):
                return following
    # Optional steps and a command's final try may share one guard or reporter
    if isinstance(block, (ast.If, ast.Try)):
        return _next(source, block)
    return None


def _checked(source: Source, test: ast.expr, variable: str) -> bool:
    if isinstance(test, ast.UnaryOp) and not isinstance(test.op, ast.Not):
        return False
    negative = isinstance(test, ast.UnaryOp)
    condition = test.operand if isinstance(test, ast.UnaryOp) else test
    if not isinstance(condition, ast.Call) or name(condition.func) != "isinstance" or len(condition.args) != 2:
        return False
    value, kind = condition.args
    expected = "Success" if negative else "Failure"
    return isinstance(value, ast.Name) and value.id == variable and source.reference(kind).split(".")[-1] == expected


def _failure_exit(source: Source, stmt: ast.If, variable: str, boundary: bool) -> bool:
    if not _checked(source, stmt.test, variable):
        return False
    exit_step = stmt.body[-1]
    if isinstance(exit_step, ast.Return) and isinstance(exit_step.value, ast.Call) and (
            source.reference(exit_step.value.func).split(".")[-1] == "Success"):
        return False
    if boundary:
        return isinstance(exit_step, EXITS)
    if not isinstance(exit_step, ast.Return):
        return False
    value = exit_step.value
    if isinstance(value, ast.Name):
        return value.id == variable
    return isinstance(value, ast.Call) and name(value.func) == "Failure"


def _consumed(source: Source, stmt: ast.stmt | None, variable: str, boundary: bool) -> bool:
    if isinstance(stmt, ast.If):
        return _failure_exit(source, stmt, variable, boundary)
    if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Name):
        return stmt.value.id == variable
    if boundary and isinstance(stmt, (ast.Return, ast.Expr)) and isinstance(stmt.value, ast.Call):
        return name(stmt.value.func).startswith("_report") and any(
            isinstance(arg, ast.Name) and arg.id == variable for arg in _arguments(stmt.value))
    return False


def result(source: Source, call: ast.Call, boundary: bool) -> Iterator[Finding]:
    parent = source.parents[call]
    if isinstance(parent, ast.Await):
        parent = source.parents[parent]
    if isinstance(parent, ast.Return):
        return
    if not isinstance(parent, (ast.Assign, ast.AnnAssign)):
        yield flag(call, "ARCH-21", "Check or return the delegated result before using it.")
        return
    targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
    if len(targets) != 1 or not isinstance(targets[0], ast.Name) or targets[0].id == "_":
        yield flag(call, "ARCH-21", "Give the delegated result a name and check it immediately.")
        return
    variable = targets[0].id
    if not _consumed(source, _next(source, parent), variable, boundary):
        yield flag(call, "ARCH-21", f"Return {variable} or guard against its failure immediately.")
