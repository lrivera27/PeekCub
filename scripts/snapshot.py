"""Parse Git's zero-context diff into file changes and line coordinates."""
from hashlib import sha256
import re
from typing import TypeAlias, TypedDict

from local_git import ReviewError


Hunk: TypeAlias = tuple[tuple[int, int], tuple[list[str], list[str]]]


class Change(TypedDict, total=False):
    path: str
    kind: str
    note: str | None
    objects: list[str]
    mode: str
    encoding: str
    decodedBase: list[str]
    view: str
    counts: tuple[int, int]
    hunks: list[Hunk]
    patch: str
    digest: str
    target: str
    blocked: bool
    gitlink: list[str]
    noNewline: list[bool]
    crlf: list[list[int]]
    size: int
    untracked: bool
    recreated: tuple[str, str]
    index: list[str]


Changes: TypeAlias = dict[str, Change]


def require(condition: object, message: str) -> None:
    if not condition:
        raise ReviewError(message)


def change_record(header: bytes, path: bytes) -> Change:
    old_mode, new_mode, old_id, new_id, kind = header[1:].decode("ascii").split()
    name = path.decode("utf8")
    change = Change(path=name, kind=kind, objects=[old_id, new_id], hunks=[], note=None)
    if old_mode != new_mode and "000000" not in (old_mode, new_mode):
        change["mode"] = f"{old_mode} → {new_mode}"
    elif "100755" in (old_mode, new_mode):
        change["mode"] = "Executable"
    if "160000" in (old_mode, new_mode):
        change["note"] = f"Submodule · {old_id[:12]} → {new_id[:12]}"
        change["view"] = "patch"
    elif kind == "T":
        change["note"] = "File type changed · " + change["mode"]
        change["view"] = "patch"
    elif "120000" in (old_mode, new_mode):
        change["mode"] = "Symbolic link"
    return change


def parse_inventory(raw: bytes, *, paged: bool = False) -> Changes:
    """Git writes all raw entries followed by numstat in the same invocation."""
    fields = iter(raw.split(b"\0"))
    candidates, files = {}, {}
    for entry in fields:
        if entry.startswith(b":"):
            change = change_record(entry, next(fields, b""))
            candidates[change["path"]] = change
            continue
        if not entry:
            continue
        plus, minus, path = entry.split(b"\t", 2)
        change = candidates.pop(path.decode("utf8"))
        files[change["path"]] = change
        binary = plus == b"-"
        change["counts"] = (0, 0) if binary else (int(plus), int(minus))
        if not change["note"] and (binary or paged):
            change["note"] = "Binary file" if binary else "Large diff"
            change["view"] = "bytes" if binary else "patch"
    # With index refresh disabled, --raw also reports timestamp changes.
    # Only numstat and the patch compare actual contents in that case.
    require(all(f["kind"] == "M" and not f["objects"][1].strip("0") for f in candidates.values()),
            "Incomplete Git change inventory.")
    return files


def parse_patch(raw: bytes, *, numstat: bytes | None = None, identity_only: bool = False) -> Changes:
    require(raw, "The two commits have no differences.")
    metadata, sep, patch = raw.partition(b"\0\0")
    if numstat:
        # A summary must match the current raw path order before it can
        # associate any text with a file. Fall back even on timestamp noise.
        paths = metadata.split(b"\0")[1::2]
        counted = [entry.split(b"\t", 2)[-1] for entry in numstat.split(b"\0") if entry]
        require(paths == counted, "The worktree changed after counting lines.")
        metadata += b"\0" + numstat
    files = parse_inventory(metadata)
    parts = re.split(rb"(?m)^diff --git ", patch)[1:]
    # A type change is one raw record but Git renders a deletion and an addition.
    require(sep and len(parts) == len(files) + sum(f["kind"] == "T" for f in files.values()),
            "Unexpected Git patch format.")
    patches = iter(parts)
    for change in files.values():
        part = next(patches)
        if change["kind"] == "T":
            part += next(patches)
        # A live raw record can have a zero destination ID. The full-index
        # patch also fingerprints binary content, mode and line-ending edits.
        change["patch"] = sha256(part).hexdigest()
        if change["note"]:
            continue
        if b"\0" in part:
            change.update(note="Binary file", view="bytes")
            continue
        try:
            part.decode("utf-8")
        except UnicodeDecodeError:
            change.update(note="Non-UTF-8 file", view="bytes")
            continue
        # A page reader checks the full patch digest against an already
        # validated version. Only a missing final newline adds identity
        # metadata inside a text hunk. Leave mode-only records to parse_text.
        if identity_only and b"\n@@ " in part and b"\n\\ " not in part:
            continue
        files[change["path"]] = parse_text(change, part)
    return files


def parse_text(change: Change, part: bytes) -> Change:
    change = change.copy()
    hunks: list[Hunk] = []
    change["hunks"] = hunks
    missing_newline = [False, False]
    carriage_returns: list[list[int]] = [[], []]
    counts = [0, 0]
    for chunk in re.split(rb"(?m)^@@ ", part)[1:]:
        label, _, body = chunk.partition(b"\n")
        match = re.match(rb"-(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", label)
        if not match:
            raise ReviewError("Unsupported Git hunk.")
        a, removed, b, added = (int(n or b"1") for n in match.groups())
        # Git numbers empty ranges by the preceding line.
        start = (a + (removed == 0), b + (added == 0))
        rows: tuple[list[str], list[str]] = ([], [])
        side = None
        for line in body.split(b"\n"):
            if line.startswith(b"\\ ") and side is not None:
                missing_newline[side] = True
                continue
            if not line.startswith((b"+", b"-")):
                continue
            side = 1 if line.startswith(b"+") else 0
            if line.endswith(b"\r"):
                carriage_returns[side].append(start[side] + len(rows[side]))
            rows[side].append(line[1:].removesuffix(b"\r").decode("utf-8"))
        require([len(x) for x in rows] == [removed, added], "Git hunk size mismatch.")
        counts[0] += added
        counts[1] += removed
        change["hunks"].append((start, rows))
    require(tuple(counts) == change["counts"], "Git change totals do not match the patch.")
    if not change["hunks"]:
        change["note"] = "Mode " + change["mode"] if change.get("mode") else "Empty file"
    if any(missing_newline):
        change["noNewline"] = missing_newline
    # Normalizing line endings for display must not hide a CRLF/LF edit.
    if 0 < sum(map(len, carriage_returns)) < sum(counts):
        change["crlf"] = carriage_returns
    return change
