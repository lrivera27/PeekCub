"""Structural use-case contracts, workflow ownership and step comments."""
import ast
import re
from typing import Final, Iterator

from .calls import ROLES, CallGraph, role
from .orchestration import flow, result
from .source import EXITS, LOOPS, Finding, Function, Source, annotation, flag, name, parameters


MUTATORS: Final = {
    "add", "append", "clear", "discard", "extend", "insert", "pop", "popitem", "remove", "reverse",
    "setdefault", "sort", "update",
}


def _mutated_input(node: ast.AST) -> str:
    target: ast.expr
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in MUTATORS:
        target = node.func.value
    elif isinstance(node, (ast.Subscript, ast.Attribute)) and isinstance(node.ctx, (ast.Store, ast.Del)):
        target = node.value
    else:
        return ""
    while isinstance(target, (ast.Attribute, ast.Subscript)):
        target = target.value
    return name(target)


def _ownership(method: Function) -> Iterator[Finding]:
    inputs = {arg.arg for arg in parameters(method)} - {"self", "cls"}
    for node in ast.walk(method):
        if isinstance(node, (ast.Call, ast.Subscript, ast.Attribute)) and _mutated_input(node) in inputs:
            yield flag(node, "EF-07", "Return a fresh value instead of mutating caller-owned input.")
        if not isinstance(node, ast.ExceptHandler):
            continue
        caught = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
        if any(err is None or name(err) in ("Exception", "BaseException") for err in caught):
            yield flag(node, "EF-08", "Catch specific expected errors and let the reporting boundary handle surprises.")


def _contract(source: Source, method: Function) -> Iterator[Finding]:
    args = parameters(method)
    instance = bool(args) and args[0].arg == "self"
    variadic = method.args.kwarg or method.args.vararg or method.args.kwonlyargs
    static = any(name(decorator) in ("staticmethod", "classmethod") for decorator in method.decorator_list)
    if static or not instance or len(args) != 2 or args[1].annotation is None or variadic or method.args.defaults:
        yield flag(method, "ARCH-23", "Execute takes exactly one required, typed request after self.")
    if isinstance(method, ast.AsyncFunctionDef):
        yield flag(method, "ARCH-23", "Execute must return a synchronous Result.")
    returns = annotation(method.returns)
    if not isinstance(returns, ast.Subscript) or source.reference(returns.value).split(".")[-1] != "Result":
        yield flag(method, "ARCH-23", "Use Result[Response] for the Execute return type.")
        return
    if isinstance(returns.slice, ast.Tuple):
        yield flag(method, "ARCH-23", "Return one named response in Result[Response].")
    statements = [node for node in ast.walk(method) if isinstance(node, ast.Return)
                  and next(p for p in source.ancestors(node) if isinstance(p, Function)) is method]
    if not statements:
        yield flag(method, "ARCH-23", "Execute must return a result.")
    for stmt in statements:
        if _invalid_response(source, stmt.value, args):
            yield flag(stmt, "ARCH-23", "Wrap the returned value in Success or return a Failure.")


def _invalid_response(source: Source, value: ast.expr | None, args: list[ast.arg]) -> bool:
    if isinstance(value, ast.Attribute) and value.attr == "value":
        return True
    if value is None or isinstance(value, (ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.Compare, ast.JoinedStr)):
        return True
    if isinstance(value, ast.Name) and len(args) == 2 and value.id == args[1].arg:
        request_type = annotation(args[1].annotation)
        return not isinstance(request_type, ast.Subscript) or name(request_type.value) != "Result"
    if not isinstance(value, ast.Call):
        return False
    constructor = source.reference(value.func).split(".")[-1]
    return constructor in {"Success", "Failure"} and not value.args and not value.keywords


def _stages(source: Source, method: Function) -> Iterator[Finding]:
    calls = [stmt for stmt in method.body if any(isinstance(n, ast.Call) for n in ast.walk(stmt))]
    if not calls:
        return
    if not any(source.label(stmt) for stmt in calls):
        yield flag(method, "ARCH-25", "Label the main steps inside Execute with a preceding comment.")
        return
    previous = 0
    for stmt in calls:
        group = stmt.lineno == previous + 1
        previous = stmt.end_lineno or stmt.lineno
        if source.label(stmt) or not isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.Return, ast.Expr)):
            continue
        if group and not isinstance(stmt, ast.Expr):
            continue
        if isinstance(stmt.value, ast.Call) and name(stmt.value.func).startswith("_"):
            yield flag(stmt, "ARCH-25", "Check whether this helper starts a new step and label it if so.", "review")


def _helper_results(source: Source, method: Function, helpers: list[Function]) -> Iterator[Finding]:
    checked: set[str] = set()
    for helper in helpers:
        returned = annotation(helper.returns)
        if isinstance(returned, ast.Subscript) and source.reference(returned.value).split(".")[-1] == "Result":
            checked.add(helper.name)
    for call in ast.walk(method):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        if name(call.func.value) == "self" and call.func.attr in checked:
            yield from result(source, call, boundary=False)


def _mode_selector(part: ast.AST) -> bool:
    if isinstance(part, (ast.Name, ast.Attribute)):
        return name(part) == "mode"
    return isinstance(part, ast.Subscript) and isinstance(part.slice, ast.Constant) and part.slice.value == "mode"


def _composition(method: Function) -> Iterator[Finding]:
    for node in ast.walk(method):
        if isinstance(node, (*LOOPS, ast.Match)):
            yield flag(node, "ARCH-17", "Move iteration or dispatch into a helper.")
        if not isinstance(node, ast.If):
            continue
        if node.orelse and not isinstance(node.body[-1], EXITS):
            yield flag(node, "ARCH-17", "Move branching out of the entry method.")
        if method.name != "Execute" or not isinstance(node.body[0], ast.Return):
            continue
        if any(_mode_selector(part) for part in ast.walk(node.test)):
            yield flag(node, "ARCH-22", "Select the applicable operation before invoking the use case.")


def _collaborators(source: Source, cls: ast.ClassDef) -> Iterator[Finding]:
    fields: list[ast.AnnAssign | ast.arg] = [field for field in cls.body if isinstance(field, ast.AnnAssign)]
    for method in cls.body:
        if isinstance(method, Function) and method.name == "__init__":
            fields.extend(parameters(method))
    for field in fields:
        hint = annotation(field.annotation)
        base = hint.value if isinstance(hint, ast.Subscript) else hint
        if source.reference(base).split(".")[-1] == "UseCase":
            yield flag(field, "ARCH-13", "Inject the concrete operation instead of the generic UseCase protocol.")


def _methods(source: Source, graph: CallGraph, cls: ast.ClassDef, action: str) -> Iterator[Finding]:
    methods = [m for m in cls.body if isinstance(m, Function)]
    public = [method for method in methods if not method.name.startswith("_")]
    if action == "run":
        public = [m for m in public if m.name != "create" or not any(
            name(d) in ("classmethod", "staticmethod") for d in m.decorator_list)]
    if [m.name for m in public] != [action]:
        yield flag(cls, "ARCH-04", f"{cls.name} must expose only {action}().")
    if not cls.name.endswith(tuple(ROLES)):
        yield flag(cls, "ARCH-26", f"Use the role suffix for {action}().")
    if "shared" in source.module.split(".")[:-1] or source.path.parent.name == "shared":
        yield flag(cls, "ARCH-07", "Keep workflow roles in their owning feature, outside shared/.")
    if action in ("run", "Process") and "scripts" in source.path.parts and source.module.count(".") > 1:
        yield flag(cls, "ARCH-07", "Check whether this entry point belongs at the feature root.", "review")

    helpers = [m for m in methods if m.name.startswith("_") and m.name != "__init__"]
    if action == "Orchestrate" and helpers:
        yield flag(helpers[0], "ARCH-24", "An orchestrator must keep all routing visible in Orchestrate.")
    for method in public:
        if method.name != action:
            continue
        if helpers and helpers[0].lineno < method.lineno:
            yield flag(helpers[0], "ARCH-26", "Place the public operation above its private steps.", "review")
        if action == "Execute":
            yield from _contract(source, method)
            yield from _stages(source, method)
            yield from _helper_results(source, method, helpers)
        if action == "Orchestrate":
            yield from flow(source, graph, method)
        yield from _composition(method)
    if action == "Execute":
        for operation in methods:
            yield from _ownership(operation)


def _name_check(node: ast.arg | ast.AnnAssign | ast.Assign) -> Iterator[Finding]:
    if isinstance(node, ast.Assign):
        variable = name(node.targets[0])
        class_name = name(node.value.func) if isinstance(node.value, ast.Call) else ""
    else:
        variable = node.arg if isinstance(node, ast.arg) else name(node.target)
        class_name = name(annotation(node.annotation))
    if not class_name.endswith("Orchestrator"):
        return
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", class_name)
    expected = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", words).lower()
    if variable.lstrip("_") != expected:
        yield flag(node, "ARCH-20", f"Name this orchestrator {expected}.")


def _callback(source: Source, node: ast.Call) -> bool:
    count = 0
    for parent in source.ancestors(node):
        if isinstance(parent, ast.ClassDef):
            break
        if isinstance(parent, (ast.Lambda, *LOOPS)):
            return True
        if isinstance(parent, Function):
            count += 1
    return count > 1


def _calls(source: Source, call: ast.Call) -> Iterator[Finding]:
    action = name(call.func)
    if action == "Execute" and _callback(source, call):
        yield flag(call, "ARCH-19", "Call Execute directly and pass the whole batch.")
    owner = next((parent for parent in source.ancestors(call) if isinstance(parent, ast.ClassDef)), None)
    caller = role(source, owner) if owner else ""
    if caller in ("Execute", "Orchestrate") and action.endswith(tuple(ROLES)):
        yield flag(call, "ARCH-13", "Inject workflow collaborators at construction.")
    if caller in ("Execute", "Orchestrate") and source.reference(call.func) in (
            "print", "input", "sys.exit", "sys.stdout.write", "sys.stderr.write"):
        yield flag(call, "ARCH-16", "Keep console input and reporting in the outer boundary.")
    if not isinstance(call.func, ast.Attribute) or action not in ("Execute", "Orchestrate"):
        return
    if source.path.name in ("__main__.py", "server.py"):
        yield flag(call, "ARCH-06", "Dispatch to the selected command from the entry point.")
    if caller == "Execute":
        return
    statement = next(parent for parent in source.ancestors(call) if isinstance(parent, ast.stmt))
    if not source.label(statement):
        yield flag(statement, "ARCH-25", f"Describe this {action} step on the line immediately above it.")
    yield from result(source, call, caller != "Orchestrate")


def inspect(source: Source, graph: CallGraph) -> Iterator[Finding]:
    if source.tests:
        return
    for node in ast.walk(source.tree):
        if isinstance(node, ast.ClassDef) and (action := role(source, node)):
            yield from _collaborators(source, node)
            yield from _methods(source, graph, node, action)
            yield from graph.boundaries(node, action)
        if isinstance(node, (ast.arg, ast.AnnAssign, ast.Assign)):
            yield from _name_check(node)
        parent = source.parents.get(node)
        if (isinstance(node, ast.Attribute) and node.attr == "Execute" and isinstance(node.ctx, ast.Load)
                and not (isinstance(parent, ast.Call) and parent.func is node)):
            yield flag(node, "ARCH-19", "Do not pass or alias Execute as a callback.")
        if isinstance(node, ast.Call):
            yield from _calls(source, node)
