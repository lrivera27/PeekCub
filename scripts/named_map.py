"""Resolve an indented, ordered outline against the same source as the Git diff."""
from copy import copy
from dataclasses import dataclass
import re

from auto_map import MAX_SOURCE, apply_hunks, declarations, track_edits
from calls import BRACES, IDENT, PYTHON, VB, call_sites, extension, prepare_calls, stem
from local_git import ReviewError, safe_path
from snapshot import build_model, require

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
    file: str | None = None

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
        path, separator, token = token.rpartition(":")
        if separator:
            safe_path(path)
            require(extension(path) in SUPPORTED, label + " needs a supported source file.")
        match = STEP.fullmatch(token)
        require(match and len(token) <= 360, label + " needs a method or Owner.method.")
        site = match["site"]
        require(not site or depth, label + " cannot select a call on a root.")
        count += 1
        require(count <= 128, "Use at most 128 steps across the flows.")
        parent = stack[depth-1] if depth else -1
        stack[depth:] = [len(steps)]
        steps.append(Step(n, parent, match["new"], match["old"], int(site) if site else None, path or None))
    require(groups and groups[-1][1], "Each flow needs a starting method.")
    return groups


def split(name):
    owner, _, method = name.rpartition(".")
    return owner, method


def source_paths(repo, base):
    """Only regular files from the pinned tree can supply unchanged context."""
    entries = repo.read("ls-tree", "-rz", "--full-tree", base)
    for entry in entries.split(b"\0"):
        if not entry.startswith((b"100644 blob ", b"100755 blob ")):
            continue
        path = entry.partition(b"\t")[2].decode("utf8", "surrogateescape")
        if extension(path) in SUPPORTED:
            yield path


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
        # Unchanged context is opt-in by exact path or file stem.
        exact = {s.file for _, steps in groups for s in steps if s.file and s.file not in files}
        owners = {split(name)[0] for _, steps in groups for step in steps if not step.file
                  for name in (step.name, step.old) if name and "." in name}
        self.context = set()
        if owners or exact:
            for path in source_paths(self.repo, base):
                if path not in files and (path in exact or stem(path) in owners):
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
        if step.file:
            paths &= {step.file}
        elif not owner and parent:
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
        if not found and not step.file and parent and "." not in step.name:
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
    step.check(len(matches) == 1, "Ambiguous declaration or overload. Use path:Owner.method or JSON coordinates.")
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
    model = build_model(repo, commits, files, groups, sources=index.sources)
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
