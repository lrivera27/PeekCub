"""Recognize source call sites for both inferred and explicitly named paths."""
import ast
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath
import posixpath
import re

BRACES = {".cs", ".java", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".c", ".cpp", ".cc"}
PYTHON = {".py", ".pyw"}
JAVASCRIPT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}
VB = {".vb", ".vbs"}
IDENT = r"(?:[^\W\d]|[$])[\w$]*"

VB_IGNORE = re.compile(r"""' [^\n]* | " (?: [^"\n] | "" )* " """, re.X)
# Discard comments and quoted text before looking for structure or call names.
IGNORE = re.compile(r"""//[^\n]* | /\* .*? (?:\*/|\Z) | "{3} .*? (?:"{3}|\Z) |
                     @"(?:[^"]|"")*" | "(?:[^"\\\n]|\\.)*" | '(?:[^'\\\n]|\\.)*' |
                     \x60(?:[^\x60\\]|\\.)*\x60 """, re.X | re.S)


def stem(path):
    return PurePosixPath(path).stem


def extension(path):
    return PurePosixPath(path).suffix.lower()


@dataclass(frozen=True)
class Site:
    line: int
    method: str
    receiver: str = ""
    external: bool = False
    module: str = ""

    def matches(self, caller, callee):
        path, f = callee
        if self.method != f.name:
            return False
        if self.module:
            # Compare only against a candidate from Git. Never open an import path.
            target = posixpath.normpath(posixpath.join(posixpath.dirname(caller[0]), self.module))
            return not f.owner and target in (path, posixpath.splitext(path)[0])
        same_scope = caller[0] == path and (caller[1].scope, caller[1].owner) == (f.scope, f.owner)
        if self.receiver in ("self", "cls", "this", "Me"):
            return same_scope
        if self.receiver:
            return self.receiver == (f.owner or stem(path))
        return same_scope or not f.owner and not f.scope


DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


class PythonSource:
    """Index module bindings once per file, independently of each function's locals."""
    def __init__(self, text):
        self.nodes, self.modules, self.imported = {}, {}, {}
        self.bindings = Counter()
        self.functions = set()
        for child in ast.parse(text).body:
            if isinstance(child, (*DEFS, ast.ClassDef)):
                self.bindings[child.name] += 1
                if isinstance(child, ast.ClassDef):
                    self.nodes.update((n.lineno, n) for n in child.body if isinstance(n, DEFS))
                else:
                    self.nodes[child.lineno] = child
                    self.functions.add(child.name)
                continue
            if isinstance(child, ast.Import):
                for alias in child.names:
                    name = alias.asname or alias.name.split(".")[0]
                    self.bindings[name] += 1
                    if alias.asname or "." not in alias.name:
                        self.modules[name] = alias.name.split(".")[-1]
                continue
            if isinstance(child, ast.ImportFrom):
                for alias in child.names:
                    name = alias.asname or alias.name
                    self.bindings[name] += 1
                    if child.module and not alias.asname:
                        self.imported[name] = child.module.split(".")[-1]
                continue
            for target in ast.walk(child):
                if isinstance(target, ast.Name) and isinstance(target.ctx, (ast.Store, ast.Del)):
                    self.bindings[target.id] += 1


# A static relative import can identify a changed module even when stems repeat.
# Ignore default exports, re-exports, dynamic imports and aliases of named functions.
ES_IMPORT = re.compile(rf"""\s*import\s+(?:\{{([^}}]+)\}}|\*\s+as\s+({IDENT}))\s*from\s*
                           (["'])(\.\.?/[^"'\\]+)\3\s*;?\s*""", re.X)


class BlockSource:
    def __init__(self, ext, lines, text):
        ignore = VB_IGNORE if ext in VB else IGNORE
        self.lines = ignore.sub(lambda m: " " + "\n"*m[0].count("\n"), text).split("\n")
        self.modules, self.imported = {}, {}
        if ext not in JAVASCRIPT:
            return
        for line, clean in zip(lines, self.lines):
            if not clean.lstrip().startswith("import "):
                continue
            match = ES_IMPORT.fullmatch(line)
            if not match:
                continue
            if match[2]:
                self.modules[match[2]] = match[4]
                continue
            for name in match[1].split(","):
                if re.fullmatch(IDENT, name.strip()):
                    self.imported[name.strip()] = match[4]


def prepare_calls(ext, lines):
    text = "\n".join(lines)
    return PythonSource(text) if ext in PYTHON else BlockSource(ext, lines, text)


def python_sites(path, code, f):
    node = code.nodes[f.first]
    instances = {}
    shadowed = {a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg)}
    sites, todo = [], list(node.body)
    while todo:
        child = todo.pop()
        if isinstance(child, (*DEFS, ast.ClassDef)):
            shadowed.add(child.name)
            continue
        if isinstance(child, ast.Lambda):
            continue
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
            shadowed.add(child.id)
        if isinstance(child, ast.Assign) and len(child.targets) == 1 and isinstance(child.targets[0], ast.Name):
            value = child.value
            if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
                instances.setdefault(child.targets[0].id, set()).add(value.func.id)
        if isinstance(child, ast.alias):
            shadowed.add(child.asname or child.name.split(".")[0])
        if isinstance(child, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            shadowed.add(child.name)
        if isinstance(child, ast.Call):
            name = child.func
            if isinstance(name, ast.Name):
                sites.append((name.lineno, name.col_offset, name.id, ""))
            elif isinstance(name, ast.Attribute) and isinstance(name.value, ast.Name):
                sites.append((name.end_lineno, name.col_offset, name.attr, name.value.id))
        todo.extend(ast.iter_child_nodes(child))
    result = []
    for line, _, method, receiver in sorted(sites):
        external = False
        if not receiver:
            if method in shadowed or code.bindings[method] > 1:
                continue
            external = method in code.imported
            receiver = code.imported.get(method, "")
            if not receiver and method in code.functions:
                receiver = stem(path)
        elif receiver in shadowed and receiver not in ("self", "cls"):
            if len(instances.get(receiver, ())) != 1:
                continue
            receiver = next(iter(instances[receiver]))
        else:
            if code.bindings[receiver] > 1:
                continue
            external = receiver in code.modules
            receiver = code.modules.get(receiver, receiver)
        result.append(Site(line, method, receiver, external))
    return result


# Match whole call tokens after removing comments and strings. A receiver must
# be the type/module itself or a variable with an explicit type in this scope.
INVOKE = re.compile(rf"(?<![\w.$])(?:(?:this\.|self\.|Me\.)?({IDENT})\s*\.\s*)?"
                    rf"({IDENT})(?:<[^;{{}}()<>]{{1,120}}>)?\s*\(")
PARAM = re.compile(rf"(?<![\w$])({IDENT})(?:<[^;{{}}()<>]{{1,120}}>)?\??[ \t]+({IDENT})(?=\s*[,);=])")
TYPED = re.compile(rf"(?<![\w$])({IDENT})\s*(?:\:\s*|\s+As\s+|\s*=\s*new\s+)({IDENT})")
CALLBACK = re.compile(rf"\.\w+\(\s*({IDENT})\s*\)")


def call_sites(path, f, source):
    ext = extension(path)
    if ext in PYTHON:
        return python_sites(path, source, f)
    clean = source.lines
    # Include the enclosing type's constructor parameters for injected receivers.
    start = f.first-1
    if f.owner:
        pattern = re.compile(r"\b(?:class|struct|record|Class|Module|Structure)\s+" + re.escape(f.owner) + r"\b")
        start = next((i for i in range(start-1, -1, -1) if pattern.search(clean[i])), start)
    scope = "\n".join(clean[start:f.last])
    types = {}
    for typename, var in PARAM.findall(scope):
        if typename not in ("return", "throw", "new", "var", "let", "const", "yield"):
            types.setdefault(var, set()).add(typename)
    for var, typename in TYPED.findall(scope):
        types.setdefault(var, set()).add(typename)
    sites = []
    local = set(f.calls)
    shadowed = set(re.findall(r"[\w$]+", " ".join(clean[f.first-1:f.signature])))
    for line in clean[f.signature:f.last-1]:
        shadowed.update(re.findall(r"(?<![\w$])([\w$]+)\s*=(?![=>])", line))
    for i in range(f.signature, f.last-1):
        line = clean[i]
        hits = []
        for m in INVOKE.finditer(line):
            receiver, method = m.groups()
            if not receiver and (i+1, method) not in local:
                continue
            module = source.modules.get(receiver) if receiver else source.imported.get(method)
            if module:
                if (receiver or method) not in shadowed:
                    name = stem(module) if extension(module) in JAVASCRIPT else PurePosixPath(module).name
                    hits.append((m.start(2), Site(i+1, method, name, True, module)))
                continue
            external = bool(receiver and receiver not in shadowed and receiver[0].isupper()
                            and ext in (".cs", ".java", ".vb"))
            if receiver in types:
                if len(types[receiver]) != 1:
                    continue
                receiver = next(iter(types[receiver]))
                external = ext in (".cs", ".java", ".vb", ".ts", ".tsx")
            hits.append((m.start(2), Site(i+1, method, receiver or "", external)))
        if ext == ".cs":
            # Explicitly named method groups such as items.All(IsValid).
            for m in CALLBACK.finditer(line):
                if m[1] not in shadowed:
                    hits.append((m.start(1), Site(i+1, m[1], "this")))
        sites.extend(site for _, site in sorted(hits, key=lambda x: x[0]))
    return sites
