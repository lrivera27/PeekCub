"""Resolve a small proposed call tree against a pinned commit, without requiring a diff."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
import sys

from auto_map import ARROW, HEAD, VB_HEAD, declarations
from calls import IDENT, PYTHON, VB, extension, stem
from live_git import Checkout, LiveRepo
from local_git import ReviewError, safe_path
from named_map import SUPPORTED, SYMBOL, source_paths, split
from snapshot import require

MAX_BYTES = 16384
REVISION_BYTES = 64
RANGE = re.compile(r"([1-9][0-9]{0,7})(?:-([1-9][0-9]{0,7}))?")
PY_HEAD = re.compile(rf"(?:async\s+)?def\s+({IDENT})\s*\(")


@dataclass
class Entry:
    line: int
    depth: int
    flow: str
    path: str
    source: str | None
    signature: str | None
    first: int = 0
    last: int = 0
    method: str = ""
    owner: str = ""

    def check(self, ok, message):
        require(ok, f"Proposal line {self.line} · {message}")


def read_plan():
    data = sys.stdin.buffer.read(MAX_BYTES + REVISION_BYTES + 1)
    require(len(data) <= MAX_BYTES + REVISION_BYTES, "Keep the proposal within 16 KiB.")
    return data.decode("utf-8-sig").replace("\r\n", "\n").rstrip("\n")


def plan_key(base, title, text):
    return sha256("\0".join((base, title, text)).encode()).hexdigest()[:16]


def revise_plan(prior, changes):
    """Only update the exact version the reviewer saw. Revalidate before publishing."""
    header, *edits = changes.split("\n")
    require(prior and header.removesuffix(" all") == "@revise " + plan_key(prior["base"], prior["title"], prior["proposal"]),
            "Proposal changed or missing. Reopen it and copy changes again.")
    if header.endswith(" all"):
        return "\n".join(edits)
    lines = prior["proposal"].split("\n")
    last = 0
    for edit in edits:
        number, space, replacement = edit.partition(" ")
        require(space and re.fullmatch("[1-9][0-9]{0,4}", number) and last < int(number) <= len(lines),
                "Use the numbered lines from Copy changes in order.")
        last = int(number)
        lines[last-1] = replacement
    require(last, "Include the changed lines.")
    return "\n".join(lines)


def validate_title(title):
    require(isinstance(title, str) and 0 < len(title) <= 120 and title.strip() == title
            and title.isprintable(), "Use a one-line title of 1–120 characters without surrounding spaces.")


def validate_plan(title, text):
    validate_title(title)
    require(isinstance(text, str) and text and len(text.encode("utf-8")) <= MAX_BYTES,
            "Supply a proposal of up to 16 KiB on stdin.")
    depth, entries, flow = -1, [], title
    pending_title = False
    for i, line in enumerate(text.split("\n"), 1):
        if not line:
            continue
        label = f"Proposal line {i}"
        if line.startswith("# "):
            require(not pending_title, label + " follows an empty flow.")
            pending_title = True
            flow = line[2:]
            validate_title(flow)
            depth = -1
            continue
        pending_title = False
        require(len(entries) < 40, "Use at most 40 signatures per proposal.")
        row = line.lstrip(" ")
        indent = len(line) - len(row)
        require(row and row.isprintable() and row == row.strip(), label + " needs a single declaration.")
        require(indent % 2 == 0 and indent <= 24 and indent // 2 <= depth + 1
                and (depth == -1 or indent), label + " needs two spaces per level or a new # Flow title.")
        depth = indent // 2
        path, sep, declaration = row.partition(":")
        if row.startswith("+ "):
            require(depth, label + " needs a file for the new root. Use path:+ signature.")
            entry = Entry(i, depth, flow, "", None, row[2:])
        elif sep and declaration.startswith("+ "):
            safe_path(path)
            entry = Entry(i, depth, flow, path, None, declaration[2:])
        else:
            source, arrow, signature = row.partition(" -> ")
            path, sep, selector = source.rpartition(":")
            if sep:
                safe_path(path)
            entry = Entry(i, depth, flow, path, source, signature if arrow else None)
            span = RANGE.fullmatch(selector)
            if span and sep:
                entry.first, entry.last = int(span[1]), int(span[2] or span[1])
                entry.check(entry.first <= entry.last < entry.first + 16, "Use a signature range of 1–16 lines.")
            else:
                entry.check(re.fullmatch(SYMBOL, selector) and (sep or "." in selector)
                            and (not sep or extension(path) in SUPPORTED),
                            "Use fileStem.method, path:method, path:line or + signature.")
                entry.owner, entry.method = split(selector)
        if entry.signature is not None:
            entry.check(entry.signature.strip() == entry.signature and 0 < len(entry.signature) <= 512,
                        "Use a short proposed signature.")
        entries.append(entry)
    require(depth >= 0, "Each flow needs a root signature.")
    return entries


def resolve_plan(repo, base, title, text, *, follow=False):
    """Resolve only pinned declarations. Keep bodies out of the preview and registry."""
    entries = validate_plan(title, text)
    wanted = {e.owner for e in entries if e.source and not e.path}
    candidates = {name: [] for name in wanted}
    if wanted:
        for path in source_paths(repo, base):
            name = stem(path)
            if name in wanted:
                candidates[name].append(path)
    files, methods, signatures = {}, {}, {}
    parents = []
    for entry in entries:
        if not entry.path and entry.source:
            choices = candidates[entry.owner]
            entry.check(len(choices) == 1, "Need one matching file. Use path:method.")
            entry.path = choices[0]
            entry.owner = ""
        if not entry.path:
            parent = parents[entry.depth-1]
            entry.path, entry.owner = parent.path, parent.owner
        parents[entry.depth:] = [entry]
        if not entry.source:
            continue
        path = entry.path
        if path not in files:
            item = repo.read("ls-tree", "-z", "--full-tree", base, "--", path)
            entry.check(item.startswith((b"100644 blob ", b"100755 blob "))
                        and item.partition(b"\t")[2] == path.encode("utf-8") + b"\0",
                        "Choose a regular file in the selected commit.")
            files[path] = repo.source(base, path)
        lines = files[path]
        if entry.method or follow:
            if path not in methods:
                entry.check(extension(path) in SUPPORTED, "Unsupported language. Start without --proposal.")
                try:
                    methods[path] = declarations(lines, extension(path))
                except (SyntaxError, RecursionError, ValueError) as exc:
                    raise ReviewError(f"Proposal line {entry.line} · Cannot parse declarations. Check the base.") from exc
            if entry.method:
                matches = [f for f in methods[path] if f.name == entry.method and
                           (not entry.owner or f.owner == entry.owner)]
            else:
                matches = [f for f in methods[path] if (f.first, f.signature) == (entry.first, entry.last)]
            entry.check(len(matches) == 1 and matches[0].last,
                        "Need one declaration. Check path:Owner.method or use an exact line range for preview.")
            f = matches[0]
            entry.first, entry.last = f.first, f.signature
            entry.owner, entry.method = f.owner, f.name
        entry.check(entry.last <= len(lines), "Declaration outside its file. Check the pinned commit.")
        code = " ".join(s.strip() for s in lines[entry.first-1:entry.last]).removeprefix("\ufeff").strip()
        entry.check(code and len(code) <= 512 and code.replace("\t", " ").isprintable(),
                    "Select only a short, nonempty declaration.")
        signatures[entry.source] = code
    return entries, signatures


def proposal(repo, base, title, text):
    entries, signatures = resolve_plan(repo, base, title, text)
    locations = {e.source: e.path for e in entries if e.source and e.method}
    plan = dict(title=title, text=text, signatures=signatures)
    if locations:
        plan["files"] = locations
    return dict(proposal=plan, labels=[base[:10], "Proposal"], diff=[], context=[])


def proposed_name(entry):
    if not entry.signature:
        return entry.method
    ext = extension(entry.path)
    if ext in PYTHON:
        match = PY_HEAD.match(entry.signature)
    elif ext in VB:
        match = VB_HEAD.match(entry.signature)
        return match[2] if match else None
    else:
        match = ARROW.match(entry.signature) or HEAD.search(entry.signature)
    return match[1] if match else None


def follow_plan(repo, base, title, text):
    """Convert a selected proposal once. Each save still verifies the actual calls."""
    entries, _ = resolve_plan(repo, base, title, text, follow=True)
    outline, includes = [], set()
    for entry in entries:
        if not entry.depth:
            outline.append("# " + entry.flow)
        name = proposed_name(entry)
        entry.check(name and extension(entry.path) in SUPPORTED,
                    "Cannot identify the proposed method. Start without --proposal and use add --map.")
        owner = entry.owner + "." if entry.owner else ""
        old = owner + entry.method + " -> " if entry.method and entry.method != name else ""
        outline.append("  " * entry.depth + entry.path + ":" + old + owner + name)
        if not entry.source:
            includes.add(entry.path)
    includes.difference_update(e.path for e in entries if e.source)
    if includes:
        tracked = repo.read("ls-tree", "-z", "--name-only", "--full-tree", base, "--", *sorted(includes))
        includes.difference_update(path.decode("utf8") for path in tracked.split(b"\0") if path)
    return "\n".join(outline), includes


def proposal_view(record, detail, known):
    version = record["revision"]
    checkout = Checkout.locate(Path(record["root"]))
    require(checkout.identity() == record["identity"] and str(checkout.store) == record["store"],
            "The proposal checkout moved or was replaced.")
    text = record["proposal"]
    count = sum(1 for line in text.split("\n") if line and not line.startswith("# "))
    result = dict(state="proposal", version=version, count=count)
    if detail and version != known:
        repo = LiveRepo(checkout, working=False)
        result["model"] = proposal(repo, record["base"], record["title"], text)
        result["model"]["proposalKey"] = plan_key(record["base"], record["title"], text)
    return result
