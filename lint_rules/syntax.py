"""Python language, isolation and behavior-test checks."""
import ast
import re
import sys
from typing import Final, Iterator

from .calls import command_calls
from .source import EXITS, Finding, Function, Source, annotation, flag, name, parameters


PROCESSES: Final = {"subprocess." + method for method in (
    "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput", "run"
)}
IMPLICIT_SHELL: Final = {"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput"}
TEST_STAGES: Final = ("Arrange", "Act", "Assert")


def _optional_browser(source: Source, node: ast.Import | ast.ImportFrom) -> bool:
    # Preserve the optional test harness only where isolated Python can safely skip it.
    if not source.tests or not isinstance(node, ast.ImportFrom) or node.module != "playwright.sync_api":
        return False
    owner = source.parents[node]
    if isinstance(owner, ast.If) and source.reference(owner.test) == "typing.TYPE_CHECKING":
        return node in owner.body
    if not isinstance(owner, ast.Try) or node not in owner.body:
        return False
    return any(name(handler.type) == "ImportError" and isinstance(step, ast.Expr)
               and isinstance(step.value, ast.Call) and name(step.value.func) == "skipTest"
               for handler in owner.handlers for step in handler.body)


def _imports(source: Source, node: ast.Import | ast.ImportFrom, local: set[str]) -> Iterator[Finding]:
    if isinstance(node, ast.ImportFrom) and node.level:
        return
    modules = [node.module or ""] if isinstance(node, ast.ImportFrom) else [item.name for item in node.names]
    for module in modules:
        root = module.partition(".")[0]
        if module == "_peekcub_version":
            # Generated at packaging time for the installed build
            continue
        if _optional_browser(source, node):
            continue
        product = "scripts" in source.path.parts
        if product and (root in {"build_app", "benchmarks", "tests", "lint", "lint_rules"} or root.startswith("test_")):
            yield flag(node, "PY-02", "Do not import developer files from the standalone application.")
            continue
        if root not in sys.stdlib_module_names and root not in local:
            yield flag(node, "PY-02", f"{root} is not a standard library or local module.")


def _typing(source: Source, method: Function) -> Iterator[Finding]:
    if method.returns is None:
        yield flag(method, "PY-04", f"Annotate the return type of {method.name}.")
    for index, arg in enumerate(parameters(method)):
        if index == 0 and arg.arg in {"self", "cls"} and isinstance(source.parents[method], ast.ClassDef):
            continue
        if arg.annotation is None:
            yield flag(arg, "PY-04", f"Annotate {arg.arg} in {method.name}.")


def _data_type(source: Source, node: ast.arg | Function | ast.AnnAssign) -> Iterator[Finding]:
    declared = annotation(node.returns if isinstance(node, Function) else node.annotation)
    if declared is None:
        return
    for part in ast.walk(declared):
        if isinstance(part, (ast.Name, ast.Attribute)) and source.reference(part) in ("typing.Any", "Any"):
            yield flag(node, "PY-07", "Use a precise type, or object with validation at an untyped boundary.")
            return


def _assignment(source: Source, node: ast.Assign) -> Iterator[Finding]:
    if not isinstance(source.parents[node], ast.Module):
        return
    if isinstance(node.value, ast.Call) and name(node.value.func) in {"TypeVar", "NewType", "ParamSpec"}:
        return
    if isinstance(node.value, ast.BinOp) and isinstance(node.value.op, ast.BitOr):
        return
    for target in node.targets:
        if isinstance(target, ast.Name) and target.id != "__all__":
            yield flag(target, "PY-04", f"Annotate module data {target.id}.")


def _mutable_default(source: Source, node: ast.AnnAssign) -> bool:
    owner = source.parents[node]
    if not isinstance(owner, ast.ClassDef):
        return False
    decorators = (d.func if isinstance(d, ast.Call) else d for d in owner.decorator_list)
    if not any(source.reference(d) in ("dataclass", "dataclasses.dataclass") for d in decorators):
        return False
    if isinstance(node.value, ast.Call):
        return name(node.value.func) in {"dict", "set", "list", "bytearray"}
    return isinstance(node.value, (ast.List, ast.Set, ast.Dict))


def _text_files(call: ast.Call) -> Iterator[Finding]:
    index = 1 if name(call.func) == "write_text" else 0
    encoding = next((kw.value for kw in call.keywords if kw.arg == "encoding"), None)
    if len(call.args) > index:
        encoding = call.args[index]
    if encoding is None:
        yield flag(call, "PY-05", "Specify encoding='utf-8' for text files.")
        return
    if isinstance(encoding, ast.Constant) and str(encoding.value).lower() not in {"utf8", "utf-8", "utf-8-sig"}:
        yield flag(call, "PY-05", "Read and write text files as UTF-8.")


def _calls(source: Source, call: ast.Call) -> Iterator[Finding]:
    target = source.reference(call.func)
    if target in {"eval", "exec", "builtins.eval", "builtins.exec"}:
        yield flag(call, "PY-03", "Do not execute supplied text.")
    if target in IMPLICIT_SHELL:
        yield flag(call, "PY-03", "Launch a trusted executable with a list of arguments.")
    if target in PROCESSES and target not in IMPLICIT_SHELL:
        yield from _process(source, call)
    if name(call.func) in ("read_text", "write_text"):
        yield from _text_files(call)
    if target in ("urllib.request.urlopen", "urllib.request.urlretrieve"):
        yield flag(call, "PY-02", "Keep application workflows offline.")


def _process(source: Source, call: ast.Call) -> Iterator[Finding]:
    for kw in call.keywords:
        off = isinstance(kw.value, ast.Constant) and kw.value.value is False
        if kw.arg == "shell" and not off:
            yield flag(call, "PY-03", "Use an argument list and keep shell=False.")

    args = call.args[0] if call.args else next((kw.value for kw in call.keywords if kw.arg == "args"), None)
    if isinstance(args, (ast.JoinedStr, ast.Constant)):
        yield flag(call, "PY-03", "Use an argument list instead of a command string.")
    if not isinstance(args, (ast.List, ast.Tuple)) or not args.elts:
        return
    program = args.elts[0]
    if source.reference(program) == "sys.executable" and any(
            isinstance(arg, ast.Constant) and arg.value == "-c" for arg in args.elts[1:]):
        yield flag(call, "PY-03", "Launch a trusted Python file.")
    if not isinstance(program, ast.Constant) or not isinstance(program.value, str):
        return
    if re.fullmatch(r"(?:pythonw?[\d.]*|py)(?:\.exe)?", program.value, re.I):
        yield flag(call, "PY-05", "Start Python with sys.executable.")
    if program.value.lower() in {"node", "npm", "npx", "pip", "pip3", "curl", "wget"}:
        yield flag(call, "PY-02", "Keep the operation offline using only the standard library.")


def _condition(source: Source, node: ast.If) -> Iterator[Finding]:
    for outer in source.ancestors(node):
        if isinstance(outer, (Function, ast.ClassDef)):
            break
        if not isinstance(outer, ast.If):
            continue
        if outer.col_offset != node.col_offset:
            yield flag(node, "EF-06", "Move nested conditions into guards or a helper.")
        break
    if node.orelse and isinstance(node.body[-1], EXITS):
        yield flag(node.orelse[0], "EF-06", "Remove else or elif after an exit.")


def _test(source: Source, method: Function) -> Iterator[Finding]:
    end = method.end_lineno or method.lineno
    markers = [(i, text) for i, text in source.comments.items()
               if method.lineno < i <= end and text in TEST_STAGES and source.lines[i - 1].lstrip().startswith("#")]
    if tuple(text for _, text in markers) != TEST_STAGES:
        yield flag(method, "TEST-03", "Label the test stages with # Arrange, # Act and # Assert in order.", "review")
    else:
        yield from _action(source, method, markers[1][0], markers[2][0])
    for item in ast.walk(method):
        if isinstance(item, (ast.If, ast.IfExp, ast.Match, ast.For, ast.AsyncFor, ast.While)):
            yield flag(item, "TEST-03", "Keep branching and iteration outside the test body.", "review")


def _stage(body: list[ast.stmt], start: int, end: int) -> Iterator[ast.stmt]:
    for stmt in body:
        if start < stmt.lineno < end:
            yield stmt
            continue
        if isinstance(stmt, (ast.With, ast.AsyncWith)) and stmt.lineno < start:
            yield from _stage(stmt.body, start, end)


def _action(source: Source, method: Function, act: int, check: int) -> Iterator[Finding]:
    if source.lines[act - 2].strip() or source.lines[check - 2].strip():
        yield flag(method, "TEST-03", "Separate the three test stages with a blank line.", "review")
    actions = list(_stage(method.body, act, check))
    if len(actions) != 1 or isinstance(actions[0], ast.Pass):
        yield flag(method, "TEST-03", "Check that Act exercises one behavior.", "review")
    assertions = _stage(method.body, check, (method.end_lineno or method.lineno) + 1)
    if not any(isinstance(node, (ast.Assert, ast.Call)) for stmt in assertions for node in ast.walk(stmt)):
        yield flag(method, "TEST-03", "Include an assertion in Assert.", "review")
    commands = command_calls(source, method)
    for statement in actions:
        for expr in ast.walk(statement):
            if isinstance(expr, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)) and any(
                    isinstance(n, ast.Call) and (n in commands or name(n.func) in ("Execute", "Orchestrate", "Process", "sut"))
                    for n in ast.walk(expr)):
                yield flag(expr, "TEST-03", "Check that the Act comprehension exercises one operation.", "review")
            if not isinstance(expr, ast.Call) or not isinstance(expr.func, ast.Attribute):
                continue
            if expr not in commands and expr.func.attr not in {"Execute", "Orchestrate", "Process"}:
                continue
            if name(expr.func.value) != "sut":
                yield flag(expr, "TEST-03", "Use sut for the operation under test.", "review")


def inspect(source: Source, local: set[str]) -> Iterator[Finding]:
    for line, comment in source.comments.items():
        if re.match(r"type:\s*ignore\b(?!\[)", comment):
            yield Finding(line, "PY-07", "Remove the blanket type ignore.")
    for node in ast.walk(source.tree):
        if isinstance(node, (ast.ImportFrom, ast.Import)):
            yield from _imports(source, node, local)
        if isinstance(node, Function):
            yield from _typing(source, node)
        if isinstance(node, (Function, ast.arg, ast.AnnAssign)):
            yield from _data_type(source, node)
        if isinstance(node, ast.Assign):
            yield from _assignment(source, node)
        if isinstance(node, ast.AnnAssign) and _mutable_default(source, node):
            yield flag(node, "PY-06", "Use field(default_factory=...) for mutable data.")
        if isinstance(node, ast.Call):
            yield from _calls(source, node)
        if isinstance(node, ast.If):
            yield from _condition(source, node)
        if source.tests and isinstance(node, Function) and node.name.startswith("test_"):
            yield from _test(source, node)
