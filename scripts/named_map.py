"""Resolve an indented, ordered outline against the same source as the Git diff."""
import ast
from copy import copy
from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from auto_map import (BRACES, IGNORE, MAX_SOURCE, PYTHON, VB, VB_IGNORE,
                      apply_hunks, declarations, track_edits)
from local_git import ReviewError
from snapshot import build_model, require

IDENT = r"(?:[^\W\d]|[$])[\w$]*"
SYMBOL = rf"(?:{IDENT})(?:\.(?:{IDENT}))?"
STEP = re.compile(rf"(?:(?P<old>{SYMBOL}) -> )?(?P<new>{SYMBOL})(?:\[(?P<site>[1-9]\d{{0,3}})\])?")
SUPPORTED = BRACES | PYTHON | VB


@dataclass(frozen=True)
class Step:
    line: int
    parent: int
    name: str
    old: str | None
    site: int | None

    def check(self, ok, reason):
        require(ok, f"Outline line {self.line} · {self.name} · {reason}")


def parse_outline(text):
    require(isinstance(text, str) and 0 < len(text.encode("utf8")) <= 65536,
            "Use a named outline of up to 64 KiB.")
    groups, stack, count = [], [], 0
    for n, line in enumerate(text.split("\n"), 1):
        if not line.strip(" "):
            continue
        label = f"Outline line {n}"
        require(line.isprintable(), label + " needs printable text and spaces.")
        if line.startswith("# "):
            title = line[2:]
            require(title == title.strip() and 0 < len(title) <= 180, label + " needs a short flow name.")
            require(not groups or groups[-1][1], label + " follows an empty flow.")
            groups.append((title, []))
            stack.clear()
            continue
        require(groups, label + " needs a # Flow name first.")
        steps = groups[-1][1]
        token = line.lstrip(" ")
        depth, extra = divmod(len(line)-len(token), 2)
        require(not extra and depth <= min(len(stack), 16) and (depth or not steps),
                label + " needs one root per flow and two spaces per level.")
        match = STEP.fullmatch(token)
        require(match and len(token) <= 360, label + " needs a method or Owner.method.")
        site = match["site"]
        require(not site or depth, label + " cannot select a call on a root.")
        count += 1
        require(count <= 128, "Use at most 128 steps across the flows.")
        parent = stack[depth-1] if depth else -1
        stack[depth:] = [len(steps)]
        steps.append(Step(n, parent, match["new"], match["old"], int(site) if site else None))
    require(groups and groups[-1][1], "Each flow needs a starting method.")
    return groups


def split(name):
    owner, _, method = name.rpartition(".")
    return owner, method


def stem(path):
    return PurePosixPath(path).stem


def extension(path):
    return PurePosixPath(path).suffix.lower()


class SourceIndex:
    """Read only regular Git blobs or diff hunks. Outline text is never a path to open."""
    def __init__(self, repo, base, files, groups):
        self.repo = copy(repo)
        self.repo.source_limit = MAX_SOURCE
        self.base = base
        self.files = files
        self.sources = {}
        self.functions = {}
        self.owners = {}
        self.sites = {}
        self.prepared = {}
        self.changed = {p for p, f in files.items() if extension(p) in SUPPORTED and not f["note"]}
        # Unchanged context is opt-in by file stem. Never walk the working directory.
        owners = {split(name)[0] for _, steps in groups for step in steps
                  for name in (step.name, step.old) if name and "." in name}
        self.context = set()
        if owners:
            entries = self.repo.read("ls-tree", "-rz", "--full-tree", base)
            for entry in entries.split(b"\0"):
                if not entry.startswith((b"100644 blob ", b"100755 blob ")):
                    continue
                path = entry.partition(b"\t")[2].decode("utf8", "surrogateescape")
                if path not in files and stem(path) in owners and extension(path) in SUPPORTED:
                    self.context.add(path)

    def read(self, path):
        if (1, path) in self.functions:
            return
        require(len(self.functions) < 256, "Too many candidate files. Use explicit JSON coordinates.")
        file = self.files.get(path)
        old = [] if file and file["kind"] == "A" else self.repo.source(self.base, path)
        new = apply_hunks(old, file["hunks"]) if file else old
        ext = extension(path)
        before = declarations(old, ext) if old else []
        after = before if new is old else (declarations(new, ext) if new else [])
        self.sources[0, path], self.sources[1, path] = old, new
        self.functions[0, path], self.functions[1, path] = before, after

    def matches(self, side, path, owner, name):
        self.read(path)
        return [(path, f) for f in self.functions[side, path] if f.name == name
                and (not owner or owner == (f.owner or stem(path)))]

    def lookup(self, step, side, parent=None):
        owner, name = split(step.name if side else step.old)
        paths = self.changed | self.context
        if not owner and parent:
            paths = {parent[0]}
            owner = parent[1].owner
        elif owner:
            direct = {p for p in paths if stem(p) == owner}
            paths = direct or self.changed
        else:
            paths = self.changed
        found = []
        for path in sorted(paths):
            found.extend(self.matches(side, path, owner, name))
        if not found and parent and "." not in step.name:
            # A method may directly call a free function in the same file.
            found = [(parent[0], f) for f in self.functions[side, parent[0]]
                     if not f.owner and f.name == name]
        step.check(found, "Declaration not found. Check the owner, changed files and --include.")
        return unique(step, found)

    def resolve(self, steps):
        result, resolved, changed = [], [], False
        for step in steps:
            parent = resolved[step.parent] if step.parent >= 0 else None
            path, f = self.lookup(step, 1, parent)
            self.owners[1, path, f.first] = f.owner or stem(path)
            resolved.append((path, f))
            data = dict(name=f.name, file=path, after=f.span())
            if step.old:
                old = self.lookup(step, 0)
            else:
                before = self.matches(0, path, f.owner, f.name)
                old = unique(step, before) if before else None
            if old:
                old_path, prior = old
                self.owners[0, old_path, prior.first] = prior.owner or stem(old_path)
                data["before"] = prior.span()
                if old_path != path:
                    data["beforeFile"] = old_path
                if prior.name != f.name:
                    data["beforeName"] = prior.name
                different = (old_path != path or
                             prior.content(self.sources[0, old_path]) != f.content(self.sources[1, path]))
                step.check(not different or path in self.files, "The target is outside the diff.")
                changed |= different
            else:
                changed = True
            result.append(data)
        steps[0].check(changed, "This flow needs a changed declaration or body.")
        for i, caller in enumerate(resolved):
            children = [j for j, step in enumerate(steps) if step.parent == i]
            if not children:
                continue
            path, f = caller
            key = path, f.first
            if key not in self.sites:
                if path not in self.prepared:
                    self.prepared[path] = prepare_calls(extension(path), self.sources[1, path])
                self.sites[key] = call_sites(path, f, self.prepared[path])
            choices = []
            for j in children:
                step = steps[j]
                matches = [pos for pos, site in enumerate(self.sites[key]) if site.matches(caller, resolved[j])]
                if step.site:
                    matches = matches[step.site-1:step.site]
                step.check(matches, "No matching call in the caller. Check the outline or use JSON coordinates.")
                choices.append(matches)
            positions = ordered_sites([steps[j] for j in children], choices)
            for j, pos in zip(children, positions):
                result[j].update(parent=i, call=self.sites[key][pos].line)
        return result


def unique(step, matches):
    step.check(len(matches) == 1, "Ambiguous declaration or overload. Qualify the name or use JSON coordinates.")
    path, f = matches[0]
    step.check(f.last and f.last-f.first < 1000, "Unsupported declaration. Use explicit JSON coordinates.")
    return path, f


def ordered_sites(steps, choices):
    """Only accept a unique subsequence. Earlier or later siblings can disambiguate a call."""
    selected = []
    prev = -1
    for step, sites in zip(steps, choices):
        prev = next((p for p in sites if p > prev), None)
        step.check(prev is not None, "Calls are out of order or reused.")
        selected.append(prev)
    limit = None
    for step, sites, pos in reversed(list(zip(steps, choices, selected))):
        last = next(p for p in reversed(sites) if limit is None or p < limit)
        step.check(pos == last, "Multiple call sites. Append [1] or [2] to choose the occurrence.")
        limit = last
    return selected


@dataclass(frozen=True)
class Site:
    line: int
    method: str
    receiver: str = ""

    def matches(self, caller, callee):
        path, f = callee
        if self.method != f.name:
            return False
        same_scope = caller[0] == path and (caller[1].scope, caller[1].owner) == (f.scope, f.owner)
        if self.receiver in ("self", "cls", "this", "Me"):
            return same_scope
        if self.receiver:
            return self.receiver == (f.owner or stem(path))
        return same_scope or not f.owner and not f.scope


def prepare_calls(ext, lines):
    text = "\n".join(lines)
    if ext in PYTHON:
        return ast.parse(text)
    ignore = VB_IGNORE if ext in VB else IGNORE
    return ignore.sub(lambda m: " " + "\n"*m[0].count("\n"), text).split("\n")


def python_sites(path, code, f):
    defs = (ast.FunctionDef, ast.AsyncFunctionDef)
    scope = code.body if not f.owner else [n for c in code.body if isinstance(c, ast.ClassDef)
                                          and c.name == f.owner for n in c.body]
    node = next(n for n in scope if isinstance(n, defs) and n.lineno == f.first)
    modules, imported, instances = {}, {}, {}
    for child in code.body:
        if isinstance(child, ast.Import):
            for a in child.names:
                modules[a.asname or a.name.split(".")[0]] = a.name.split(".")[-1]
        if isinstance(child, ast.ImportFrom) and child.module:
            for a in child.names:
                imported[a.asname or a.name] = child.module.split(".")[-1]
        if isinstance(child, defs):
            imported[child.name] = stem(path)
    shadowed = {a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg)}
    sites, todo = [], list(node.body)
    while todo:
        child = todo.pop()
        if isinstance(child, (*defs, ast.ClassDef)):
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
        if not receiver:
            if method in shadowed:
                continue
            receiver = imported.get(method, "")
        elif receiver in shadowed and receiver not in ("self", "cls"):
            if len(instances.get(receiver, ())) != 1:
                continue
            receiver = next(iter(instances[receiver]))
        else:
            receiver = modules.get(receiver, receiver)
        result.append(Site(line, method, receiver))
    return result


# Match whole call tokens after removing comments and strings. A receiver must
# be the type/module itself or a variable with an explicit type in this scope.
INVOKE = re.compile(rf"(?<![\w.$])(?:(?:this\.|self\.|Me\.)?({IDENT})\s*\.\s*)?"
                    rf"({IDENT})(?:<[^;{{}}()<>]{{1,120}}>)?\s*\(")
PARAM = re.compile(rf"(?<![\w$])({IDENT})(?:<[^;{{}}()<>]{{1,120}}>)?\??[ \t]+({IDENT})(?=\s*[,);=])")
TYPED = re.compile(rf"(?<![\w$])({IDENT})\s*(?:\:\s*|\s+As\s+|\s*=\s*new\s+)({IDENT})")
CALLBACK = re.compile(rf"\.\w+\(\s*({IDENT})\s*\)")


def call_sites(path, f, clean):
    ext = extension(path)
    if ext in PYTHON:
        return python_sites(path, clean, f)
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
            if receiver in types:
                if len(types[receiver]) != 1:
                    continue
                receiver = next(iter(types[receiver]))
            hits.append((m.start(2), Site(i+1, method, receiver or "")))
        if ext == ".cs":
            # Explicitly named method groups such as items.All(IsValid).
            for m in CALLBACK.finditer(line):
                if m[1] not in shadowed:
                    hits.append((m.start(1), Site(i+1, m[1], "this")))
        sites.extend(site for _, site in sorted(hits, key=lambda x: x[0]))
    return sites


def named_model(repo, commits, files, text, *, refresh=False):
    """Attach strictly. A later incomplete save can pause one flow without losing its neighbors."""
    outline = parse_outline(text)
    index = SourceIndex(repo, commits[0], files, outline)
    groups, issues = [], []
    for title, steps in outline:
        try:
            groups.append(dict(title=title, steps=index.resolve(steps)))
        except (ReviewError, SyntaxError, ValueError, RecursionError, IndexError) as exc:
            reason = str(exc) if isinstance(exc, ReviewError) else "Cannot parse this save. Check the source."
            if not refresh:
                raise ReviewError(reason) from exc
            issues.append(title + " · " + reason)
    model = build_model(index.repo, commits, files, groups, sources=index.sources)
    for ref in model["refs"].values():
        for side, version in enumerate(ref["versions"]):
            if version:
                version["owner"] = index.owners[side, version["file"], version["line"]]
        ref["owner"] = ref["versions"][1]["owner"]
    model["named"] = True
    if issues:
        model["mapIssue"] = issues[0]
    track_edits(model, index.sources)
    return model
