"""Conservative local outlines for live reviews. Git remains the source of the diff."""
import ast
from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import PurePosixPath
import re

from calls import BRACES, IGNORE, JAVASCRIPT, PYTHON, VB, VB_IGNORE, call_sites, extension, prepare_calls, stem
from local_git import ReviewError
from snapshot import build_model

# Keep the optional scan small enough to repeat after saves. Never truncate a function.
MAX_FILES = 20
MAX_STEPS = 64
MAX_PATH = 8
MAX_SOURCE = 512 * 1024


@dataclass
class Function:
    name: str
    first: int
    signature: int
    last: int
    calls: list
    scope: int = 0
    owner: str = ""

    def span(self):
        return [self.first, self.signature, self.last]

    def content(self, lines):
        return lines[self.first-1:self.last]


def python_functions(text, lines):
    # Parse only. Skip nested scopes and inline bodies with no separate signature.
    root = ast.parse(text)
    defs = (ast.FunctionDef, ast.AsyncFunctionDef)
    module_names = {f.name for f in root.body if isinstance(f, defs)}
    for scope in [root] + [n for n in root.body if isinstance(n, ast.ClassDef)]:
        methods = {f.name for f in scope.body if isinstance(f, defs)} if scope is not root else set()
        for node in scope.body:
            if not isinstance(node, defs):
                continue
            end = node.body[0].lineno - 1
            while end >= node.lineno and not lines[end-1].rstrip().endswith(":"):
                end -= 1
            if end < node.lineno:
                continue
            calls = []
            local = {a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg)}
            todo = list(node.body)
            while todo:
                child = todo.pop()
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    local.add(child.name)
                    continue
                if isinstance(child, ast.Lambda):
                    continue
                if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                    local.add(child.id)
                elif isinstance(child, ast.alias):
                    local.add(child.asname or child.name.split(".")[0])
                elif isinstance(child, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
                    local.add(child.name)
                if isinstance(child, ast.Call):
                    name = child.func
                    if isinstance(name, ast.Name) and name.id in module_names:
                        calls.append((name.lineno, name.col_offset, name.id))
                    elif (isinstance(name, ast.Attribute) and name.attr in methods and
                          isinstance(name.value, ast.Name) and name.value.id in ("self", "cls")):
                        calls.append((name.end_lineno, name.col_offset, name.attr))
                todo.extend(ast.iter_child_nodes(child))
            yield Function(node.name, node.lineno, end, node.end_lineno,
                           [(line, name) for line, _, name in sorted(calls) if name not in local],
                           owner=scope.name if scope is not root else "")


VB_HEAD = re.compile(r"^\s*(?:(?:Public|Private|Protected|Friend|Shared|Overloads|Overrides|Overridable|"
                     r"MustOverride|NotOverridable|Shadows|Partial|Async|Iterator|Static)\s+)*"
                     r"(Sub|Function)\s+(\w+)\s*\(", re.I)
VB_END = re.compile(r"^\s*End\s+(Sub|Function)\b", re.I)
CALL = re.compile(r"(?<![\w.$])(?:(?:this|self|Me)\.)?([a-zA-Z_$][\w$]*)\s*\(")


def calls(lines, first, begin, end, *, ignore_case=False):
    # If a parameter or local can shadow a file-level declaration, omit the
    # bare call. Explicit receivers such as this.Save() remain distinguishable.
    key = str.casefold if ignore_case else str
    shadowed = set(re.findall(r"[\w$]+", key(" ".join(lines[first-1:begin]))))
    for line in lines[begin:end]:
        shadowed.update(re.findall(r"(?<![\w$])([\w$]+)\s*=(?![=>])", key(line)))
    return [(i+1, m[1]) for i in range(begin, end) for m in CALL.finditer(lines[i])
            if m.start(1) != m.start() or key(m[1]) not in shadowed]


def vb_functions(text):
    clean = VB_IGNORE.sub("", text).split("\n")
    pending, scope, owner = None, 0, ""
    for i, line in enumerate(clean, 1):
        if re.search(r"^\s*(?:(?:Public|Private|Friend|Partial|Protected|End)\s+)*(?:Class|Module|Structure)\b", line, re.I):
            scope = i
            match = re.search(r"\b(?:Class|Module|Structure)\s+(\w+)", line, re.I)
            owner = match[1] if match else ""
            pending = None
            continue
        head = VB_HEAD.match(line)
        if head:
            pending = head[1].lower(), head[2], i
            depth = 0
            sig = None
        if not pending:
            continue
        if sig is None:
            depth += line.count("(") - line.count(")")
            if not depth and not line.rstrip().endswith("_"):
                sig = i
        end = VB_END.match(line)
        if end:
            kind, name, start = pending
            if sig and sig < i and end[1].lower() == kind:
                yield Function(name, start, sig, i, calls(clean, start, sig, i-1, ignore_case=True), scope, owner)
            pending = None


CONTROL = {"if", "catch", "for", "foreach", "while", "switch", "lock", "using", "when", "with",
           "try", "synchronized", "return", "new", "do", "else", "match", "throw",
           "class", "record", "struct", "interface", "enum", "namespace"}
HEAD = re.compile(r"(?<![\w$])([a-zA-Z_$][\w$]*)(?:<[^;{}()]{1,120}>)?\s*\(")
ARROW = re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([\w$]+)\s*=\s*(?:async\s+)?\(")
BLOCK = re.compile(r"\s*+(?:(?:(?:->|:)\s*+[^;{}=\n]{1,160}|=>|where\s+\w+\s*:[^;{}=]{1,240})\s*+)?\{")
TYPE = re.compile(r"\b(?:class|struct|interface|record(?:\s+(?:class|struct))?)\s+([\w$]+)")


def brace_functions(text):
    from bisect import bisect_right

    clean = IGNORE.sub(lambda m: "\n"*m[0].count("\n"), text)
    pairs, scopes, stack, owners = {}, {}, [], {}
    for mark in re.finditer(r"[{}()]", clean):
        if mark[0] in "({":
            stack.append((mark[0], mark.start()))
        else:
            if not stack:
                return
            symbol, index = stack.pop()
            if symbol + mark[0] not in ("()", "{}"):
                return
            pairs[index] = mark.start()
            if symbol == "{" and stack:
                scopes[index] = stack[-1][1]+1
    if stack:
        return
    lines = clean.split("\n")
    starts = [0] + [m.end() for m in re.finditer("\n", clean)]
    last = 0
    for number, line in enumerate(lines, 1):
        if number <= last or "(" not in line:
            continue
        arrow = ARROW.match(line)
        match = arrow or HEAD.search(line)
        if not match or match[1] in CONTROL:
            continue
        prefix = line[:match.start()].strip()
        if not arrow and (prefix.endswith(".") or re.search(r"[=;{}():]", prefix) or set(prefix.split()) & CONTROL):
            continue
        close = pairs.get(starts[number-1] + match.end()-1)
        if close is None:
            continue
        block = BLOCK.match(clean, close+1)
        if not block or arrow and "=>" not in block[0]:
            if (prefix or arrow) and re.match(r"\s*=>", clean[close+1:close+24]):
                # An expression-bodied overload still makes the name ambiguous.
                yield Function(match[1], number, number, 0, [])
            continue
        left = block.end()-1
        sig = bisect_right(starts, left)
        last = bisect_right(starts, pairs[left])
        if sig == last or sig-number >= 16 or lines[sig-1].split("{", 1)[1].strip():
            yield Function(match[1], number, number, 0, [])
            continue
        if lines[sig-1].strip() == "{":
            sig -= 1
        scope = scopes.get(left, 0)
        if scope and scope not in owners:
            header = clean[max(0, scope-4097):scope-1]
            start = max(header.rfind(c) for c in ";{}")
            owner = TYPE.search(header, start+1)
            owners[scope] = owner[1] if owner else ""
        yield Function(match[1], number, sig, last, calls(lines, number, sig, last-1), scope, owners.get(scope, ""))


def declarations(lines, ext):
    if len(lines) > 15000 or any(len(line) > 4096 for line in lines):
        raise ValueError("Large source")
    text = "\n".join(lines)
    if len(text) > MAX_SOURCE or not text.strip():
        raise ValueError("Large or empty source")
    if ext in PYTHON:
        return sorted(python_functions(text, lines), key=lambda f: f.first)
    return list(vb_functions(text) if ext in VB else brace_functions(text))


def paths(path, ext, old, new, hunks, available):
    """Use only unique names in the same file. Never infer an overload or another file."""
    key = str.casefold if ext in VB else str
    before = declarations(old, ext) if old else []
    after = declarations(new, ext)
    counts = Counter(key(f.name) for f in before)
    counts2 = Counter(key(f.name) for f in after)
    previous = {key(f.name): f for f in before if counts[key(f.name)] == 1 and f.last}
    current = {key(f.name): f for f in after if counts2[key(f.name)] == 1 and counts[key(f.name)] <= 1
               and f.last and f.last-f.first < 1000}
    # Pair a rename only across a single, directly replaced declaration line.
    by_line = {f.first: f for f in previous.values()}
    now = {f.first: f for f in current.values()}
    for (left, right), (removed, added) in hunks:
        prior, next_ = by_line.get(left), now.get(right)
        if prior and next_ and len(removed) == len(added) == 1 and key(next_.name) not in previous:
            if not counts2[key(prior.name)] and counts[key(prior.name)] == 1:
                previous[key(next_.name)] = prior
    changed = {k for k, f in current.items() if k in previous and f.content(new) != previous[k].content(old)}
    # A newly recognized declaration must actually occur in an added hunk.
    # Incomplete syntax elsewhere must not surface unrelated functions as new.
    intervals = [(right, right+len(added)) for (_, right), (_, added) in hunks if added]
    index = 0
    for k, f in current.items():
        if k in previous:
            continue
        while index < len(intervals) and intervals[index][1] <= f.first:
            index += 1
        if index < len(intervals) and intervals[index][0] <= f.signature:
            changed.add(k)
    if not changed:
        return
    edges = {}
    callers = {k: set() for k in current}
    for name, method in current.items():
        edges[name] = {}
        for line, call in method.calls:
            child = key(call)
            if (child in current and child != name and method.scope == current[child].scope
                    and current[child].name in new[line-1]):
                edges[name].setdefault(child, line)
                callers[child].add(name)

    covered = set()
    roots = [k for k in current if k in changed and not (callers[k] & changed)]
    for start in roots + list(current):
        if start not in changed or start in covered or not available:
            continue
        group, seen = [], set()

        def add(k, parent=None, call=None):
            if k in seen or len(group) >= min(MAX_PATH, available) or k not in previous and k not in changed:
                return
            if k not in changed and len(seen - changed) >= 2:
                return
            seen.add(k)
            f = current[k]
            step = dict(name=f.name, file=path, after=f.span(), declaration=f, changed=k in changed)
            if k in previous:
                step["before"] = previous[k].span()
                if previous[k].name != f.name:
                    step["beforeName"] = previous[k].name
            if parent is not None:
                step.update(parent=parent, call=call)
            index = len(group)
            group.append(step)
            # Keep the incoming edge to a shared helper without repeating its subtree.
            if k in changed and k not in covered:
                for child, line in edges[k].items():
                    add(child, index, line)

        if len(callers[start]) == 1 and available >= 2 and callers[start] <= previous.keys() and not (callers[start] & changed):
            caller = next(iter(callers[start]))
            add(caller)
            add(start, 0, edges[caller][start])
        else:
            add(start)
        covered.update(seen & changed)
        available -= len(group)
        yield dict(title=PurePosixPath(path).name+" · "+current[start].name, steps=group)


def join_paths(groups, sources, files):
    """Link existing trees only. Never open another file or expose more source."""
    if len(groups) < 2 or len({group["steps"][0]["file"] for group in groups}) < 2:
        return groups
    def language(path):
        ext = extension(path)
        return ".js" if ext in JAVASCRIPT else ext

    modules = Counter(stem(path) for path in files if extension(path) in PYTHON)
    roots = defaultdict(list)
    for i, group in enumerate(groups):
        root = group["steps"][0]
        path, f = root["file"], root["declaration"]
        if extension(path) in PYTHON:
            if f.owner or modules[stem(path)] != 1:
                continue
            owner = stem(path)
        elif extension(path) in JAVASCRIPT and not f.owner:
            owner = stem(path)
        else:
            owner = f.owner
        if root["changed"] and owner:
            roots[language(path), owner, f.name].append((i, path, f))
    if not roots:
        return groups

    # A second possible parent or a repeated call needs a deliberate outline.
    prepared, incoming, positions = {}, defaultdict(list), {}
    for i, group in enumerate(groups):
        for j, step in enumerate(group["steps"]):
            if not step["changed"]:
                continue
            path = step["file"]
            ext = extension(path)
            if path not in prepared:
                prepared[path] = prepare_calls(ext, sources[1, path])
            caller = path, step["declaration"]
            sites = call_sites(path, step["declaration"], prepared[path])
            for position, site in enumerate(sites):
                if not site.external:
                    positions.setdefault((i, j, site.line, site.method), position)
                    continue
                candidates = roots.get((language(path), site.receiver, site.method), ())
                targets = [n for n, file, f in candidates if file != path and
                           (f.owner or site.module or ext in PYTHON) and site.matches(caller, (file, f))]
                if len(targets) == 1:
                    incoming[targets[0]].append((i, j, site.line, position))

    children, nested = defaultdict(list), set()
    for target, matches in incoming.items():
        if len(matches) == 1:
            caller, index, line, position = matches[0]
            children[caller, index].append((line, position, target, 0))
            nested.add(target)
    if not nested:
        return groups
    for i, group in enumerate(groups):
        for j, step in enumerate(group["steps"][1:], 1):
            position = positions.get((i, step["parent"], step["call"], step["name"]), 0)
            children[i, step["parent"]].append((step["call"], position, i, j))

    # Keep each original tree intact. Cycles and oversized subtrees start a new path.
    covered = set()
    result = []
    for root in sorted(range(len(groups)), key=lambda index: index in nested):
        if root in covered:
            continue
        steps = []
        size = 0

        def append(i, j, parent=None, line=None):
            nonlocal size
            if not j:
                if i in covered or size + len(groups[i]["steps"]) > MAX_PATH:
                    return
                covered.add(i)
                size += len(groups[i]["steps"])
            step = dict(groups[i]["steps"][j])
            if parent is not None:
                step.update(parent=parent, call=line)
            index = len(steps)
            steps.append(step)
            for call, _, group, n in sorted(children[i, j]):
                append(group, n, index, call)

        append(root, 0)
        result.append(dict(title=groups[root]["title"], steps=steps))
    return result


def spread_paths(batches):
    """Give smaller files their full trees, then share the remaining steps evenly."""
    sizes = [sum(len(g["steps"]) for g in batch) for batch in batches]
    remaining = MAX_STEPS
    limits = {}
    for n, i in enumerate(sorted(range(len(sizes)), key=sizes.__getitem__)):
        limits[i] = min(sizes[i], remaining // (len(sizes) - n))
        remaining -= limits[i]
    result = []
    for i, batch in enumerate(batches):
        room = limits[i]
        for group in batch:
            if not room:
                break
            steps = group["steps"][:room]
            if len(steps) == 1 and not steps[0]["changed"]:
                # There is space for the change but not its unchanged caller.
                steps = [dict(group["steps"][1])]
                steps[0].pop("parent")
                steps[0].pop("call")
            result.append(dict(group, steps=steps))
            room -= len(steps)
    return result, sum(sizes) > MAX_STEPS


def apply_hunks(old, hunks):
    """Use the same bytes as the diff even if the editor saves again mid-scan."""
    result, cursor = [], 0
    for (left, right), (removed, added) in hunks:
        start = left - 1
        if start < cursor or old[start:start+len(removed)] != removed:
            raise ValueError("Inconsistent base")
        result.extend(old[cursor:start])
        if len(result) != right-1:
            raise ValueError("Inconsistent hunk offset")
        result.extend(added)
        cursor = start+len(removed)
    result.extend(old[cursor:])
    return result


def map_candidate(file):
    return (file["kind"] in ("A", "M") and not file["note"]
            and extension(file["path"]) in BRACES | PYTHON | VB)


def automatic_model(repo, commits, files):
    # Keep the optional reads independent of the final checkout consistency check.
    reader = copy(repo)
    reader.source_limit = MAX_SOURCE
    sources, batches = {}, []
    candidates = [f for f in files.values() if map_candidate(f)]
    for f in candidates[:MAX_FILES]:
        if reader.remaining <= 0 or reader.lines_left <= 0:
            break
        path = f["path"]
        try:
            old = reader.source(commits[0], path) if f["kind"] == "M" else []
            new = apply_hunks(old, f["hunks"])
            selected = list(paths(path, extension(path), old, new, f["hunks"], MAX_STEPS+1))
        except (SyntaxError, RecursionError, UnicodeError, ValueError, ReviewError, OSError):
            continue
        if selected:
            sources[0, path], sources[1, path] = old, new
            batches.append(selected)
    groups, limited = spread_paths(batches)
    groups = join_paths(groups, sources, files)
    titles = Counter(group["title"] for group in groups)
    for group in groups:
        if titles[group["title"]] > 1:
            group["title"] = group["steps"][0]["file"]+" · "+group["title"].rsplit(" · ", 1)[1]
    model = build_model(repo, commits, files, groups, sources=sources)
    if groups:
        model["automatic"] = True
        if limited or len(candidates) > MAX_FILES:
            model["limited"] = True
        track_edits(model, sources)
    return model


def track_edits(model, sources):
    """Identify a visible declaration independently of its line numbers."""
    for route in model["routes"]:
        for i, (_, key) in enumerate(route["steps"]):
            ref = model["refs"][key]
            identity = ref["file"]+"\0"+ref["method"]
            if model.get("named"):
                identity += "\0"+route["title"]+"\0"+str(i)
            ref["key"] = sha256(identity.encode()).hexdigest()[:24]
            v = ref["versions"][1]
            lines = sources[1, ref["file"]][v["line"]-1:v["end"]]
            ref["stamp"] = sha256("\n".join(lines).encode()).hexdigest()[:24]
