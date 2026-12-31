"""Diff-only transport. The browser holds source; the server retains identities only."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass, field
from hashlib import sha256
import os
import tempfile
from threading import Lock
from typing import TYPE_CHECKING, Final, Iterable, Mapping, NamedTuple, Sequence, TypeAlias, TypedDict

from encoded_text import structured_file
from file_content import encoded_changes, fingerprint, new_file
from local_git import ReviewError, ReviewLimit, safe_path
from local_watch import CountStamp, IndexStamp
from snapshot import Change, Changes, parse_inventory, parse_patch

if TYPE_CHECKING:
    from live_git import LiveRepo, Memo
    from stories import SliceReference

Index: TypeAlias = dict[str, list[str]]
Counts: TypeAlias = dict[str, tuple[int, int]]
Payload: TypeAlias = dict[str, object]


def open_saved(repo: LiveRepo, base: str, numstat: bytes | None, previous: Counted | None = None,
               sent: tuple[str, Retained] | None = None) -> Changes:
    """Avoid a second Git line count when opening an unchanged worktree from the list."""
    large = (previous and not previous.untracked
             and sum(plus + minus for plus, minus in previous.files.values()) > repo.lines_left)
    if large or sent and sent[1].get("large_patch"):
        return _open_large(repo, base)
    if not numstat:
        return tracked(repo, base)
    # Only the NUL-delimited counts came from the list. Git supplies every
    # path, object and hunk afresh. Validate their totals as on a cold open.
    budget = repo.remaining, repo.lines_left
    try:
        patch = saved_patch(repo, base, numstat)
    except ReviewLimit:
        patch = None
    files = None
    if patch and len(numstat) <= repo.remaining:
        try:
            files = parse_patch(patch, numstat=numstat)
        except (ReviewError, KeyError, ValueError):
            files = None
    if files and all(change["hunks"] for change in files.values()):
        repo.remaining -= len(numstat)
        return files
    # A race, non-text entry or changed size budget needs the complete query.
    repo.remaining, repo.lines_left = budget
    return tracked(repo, base)


def _plain_pages(files: Changes) -> bool:
    return all(change.get("view") == "patch" and "patch" not in change
               and "target" not in change and change["kind"] in ("A", "M", "D") for change in files.values())


def _open_large(repo: LiveRepo, base: str) -> Changes:
    # The last count is only a hint. Ask Git for a fresh complete inventory.
    # Every changed text line requires at least one line in a unified patch.
    probe = copy(repo)
    raw = probe.read(*repo.diff_args(base, "--raw", "-z", "--numstat"))
    files = parse_inventory(raw, paged=True)
    lines = sum(sum(line_counts(change)) for change in files.values())
    if lines <= repo.lines_left or not _plain_pages(files):
        return tracked(repo, base)
    repo.metadata_left = probe.metadata_left
    return _tracked_content(repo, files)


def tracked(repo: LiveRepo, base: str | None, *, staged: bool = False, end: str | None = None,
            index_file: str | None = None, paths: Iterable[str] = (), paged: bool = False) -> Changes:
    """Keep all paths when a patch is too large to send as a single response."""
    try:
        patch = None if paged else repo.patch(base, staged=staged, end=end, index_file=index_file, paths=paths)
    except ReviewLimit:
        if paths:
            raise  # Recompute the whole review's inline budget before paging.
        patch = None
    if patch is None:
        args = repo.diff_args(base, "--raw", "-z", "--numstat", staged=staged, end=end)
        raw = repo.read(*args, *paths, objects_only=end is not None, index_file=index_file)
        changes = parse_inventory(raw, paged=True)
    else:
        changes = parse_patch(patch) if patch else {}
    return _tracked_content(repo, changes)


def _tracked_content(repo: LiveRepo, changes: Changes) -> Changes:
    # Raw live changes have no destination blob. A digest covers a paged
    # patch and verifies the file read by a later byte comparison.
    candidates = [item for name, item in changes.items() if item.get("view") == "bytes" and structured_file(name)]
    for change in encoded_changes(repo, candidates, detail=True):
        changes[change["path"]] = change
    for path, change in changes.items():
        needs_disk = "patch" not in change or change.get("view") in ("bytes", "encoded")
        if needs_disk and "digest" not in change and change["kind"] != "D" and not change["objects"][1].strip("0"):
            change["digest"] = fingerprint(repo, path)
    return changes


def line_counts(change: Change) -> tuple[int, int]:
    if "counts" in change:
        return change["counts"]
    hunks = change["hunks"]
    return sum(len(new) for _, (_, new) in hunks), sum(len(old) for _, (old, _) in hunks)


def _restored(files: Mapping[str, object], index: Index, names: list[str]) -> dict[str, tuple[str, str]]:
    # A staged deletion can coexist with a new file at the same path.
    restored = {}
    for name in names:
        if name not in files or name not in index:
            continue
        mode, _, oid, _, kind = index[name]
        if kind == "D" and mode in ("100644", "100755"):
            restored[name] = mode, oid
    return restored


def reconcile_untracked(repo: LiveRepo, files: Changes, index: Index, names: list[str]) -> tuple[Changes, list[str]]:
    restored = _restored(files, index, names)
    if not restored:
        return files, names

    with repo.recreated_index(restored) as index_file:
        changes = tracked(repo, None, index_file=index_file)
    for name, change in changes.items():
        change["recreated"] = restored[name]
    saved = {name: change for name, change in files.items() if name not in restored}
    return saved | changes, [name for name in names if name not in restored]


@dataclass(frozen=True, slots=True)
class Numstat:
    files: Counts
    candidates: set[str]
    text_paths: set[str]


def numstat(entries: Iterable[bytes]) -> Numstat:
    # Git reports dashes for binary files, including UTF-16. Explicit
    # attributes can also force Git to count encoded bytes as lines.
    result: Counts = {}
    candidates: set[str] = set()
    text_paths: set[str] = set()
    for entry in entries:
        if not entry:
            continue
        plus, minus, raw = entry.split(b"\t", 2)
        name = raw.decode("utf8")
        result[name] = (0, 0) if plus == b"-" else (int(plus), int(minus))
        if structured_file(name):
            (candidates if plus == b"-" else text_paths).add(name)
    return Numstat(result, candidates, text_paths)


# The extra inventory read pays off only for many edits. Allow one large
# worktree at a time to use extra Git processes across all dashboard readers.
MAX_PATH_ARGS: Final = 12_000
MIN_PARALLEL_PATHS: Final = 1024
READ_JOBS: Final = 4
MAX_READ_JOBS: Final = 8
_large_read: Final = Lock()


def path_groups(paths: list[bytes]) -> list[list[str]]:
    """Keep Git order and use a directory only when it fits in one group."""
    jobs = READ_JOBS
    # Double the pool only when each group has at least one full batch
    # and the pool size is at most half the logical processor count.
    if len(paths) >= MAX_READ_JOBS * MIN_PARALLEL_PATHS and (os.cpu_count() or 0) >= 2 * MAX_READ_JOBS:
        jobs = MAX_READ_JOBS
    width = (len(paths) + jobs - 1) // jobs
    groups = []
    for start in range(0, len(paths), width):
        stop = start + width
        before = paths[start-1] if start else b""
        after = paths[stop] if stop < len(paths) else b""
        filters = {}
        for path in paths[start:stop]:
            folder = path.rpartition(b"/")[0]
            if folder and not before.startswith(folder+b"/") and not after.startswith(folder+b"/"):
                path = folder
            filters[path] = None
        # Leave room for Git's own options and quoting on Windows.
        if sum(len(name)+3 for name in filters) > MAX_PATH_ARGS:
            return []
        names = [name.decode("utf8") for name in filters]
        for name in names:
            safe_path(name)
        groups.append(names)
    return groups


def saved_patch(repo: LiveRepo, base: str, counts: bytes) -> bytes | None:
    """Read the saved comparison in groups, validating against a fresh unfiltered inventory."""
    if counts.count(b"\0") < MIN_PARALLEL_PATHS or not _large_read.acquire(blocking=False):
        return repo.patch(base, numstat=False)
    try:
        paths = [entry.split(b"\t", 2)[-1] for entry in counts.split(b"\0") if entry]
        groups = path_groups(paths)
        if not groups:
            return repo.patch(base, numstat=False)

        def read(names: list[str]) -> tuple[bytes, bytes, bytes]:
            reader = copy(repo)
            reader.remaining //= len(groups)
            reader.lines_left //= len(groups)
            return reader.patch(base, paths=names, numstat=False).partition(b"\0\0")

        with ThreadPoolExecutor(max_workers=len(groups), thread_name_prefix="peekcub-patch") as pool:
            pending = pool.map(read, groups)
            probe = copy(repo)
            expected = probe.read(*repo.diff_args(base, "--raw", "-z"))
            sections = list(pending)
        # A new change can be outside all of the counted paths. Require the
        # complete raw records, including modes and blob IDs, in Git order.
        if any(not sep or not body for _, sep, body in sections):
            return None
        if b"".join(header + b"\0" for header, _, _ in sections) != expected:
            return None
        patch = expected + b"\0" + b"".join(body for _, _, body in sections)
        repo.remaining -= len(patch)
        repo.lines_left -= patch.count(b"\n")
        return patch
    except (OSError, ReviewError, ValueError):
        return None
    finally:
        _large_read.release()


def large_counts(repo: LiveRepo, base: str | None, args: Sequence[str]) -> bytes | None:
    if len(repo.recent_writes) < MIN_PARALLEL_PATHS or not _large_read.acquire(blocking=False):
        return None
    try:
        # Use the paths already visited for link checks to start the groups
        # alongside Git's authoritative path list. Timestamps are hints only.
        groups = path_groups([name.encode("utf8") for name in repo.recent_writes])
        if not groups:
            return None

        def count(names: list[str]) -> bytes:
            reader = copy(repo)
            reader.metadata_left //= 2 * len(groups)
            return reader.read(*args, *names)

        with ThreadPoolExecutor(max_workers=len(groups), thread_name_prefix="peekcub-count") as pool:
            pending = pool.map(count, groups)
            probe = copy(repo)
            probe.metadata_left //= 2
            paths = probe.read(*repo.diff_args(base, "--name-only", "-z")).split(b"\0")
            if paths.pop() or len(paths) < MIN_PARALLEL_PATHS:
                return None
            raw = b"".join(pending)
        # A save, timestamp noise, overlapping pathspecs or a missing record
        # must never produce a partial count or seed an incorrect patch.
        entries = raw.split(b"\0")
        if entries.pop() or [entry.split(b"\t", 2)[-1] for entry in entries] != paths:
            return None
        repo.metadata_left -= len(raw)
        return raw
    except (OSError, ReviewError, ValueError):
        return None
    finally:
        _large_read.release()


def _forced_text(repo: LiveRepo, names: Iterable[str], *, historical: bool) -> set[str]:
    """Git can report byte-oriented line totals if a diff attribute forces UTF-16 into text mode."""
    paths = dict.fromkeys(names)
    if not paths:
        return set()
    if not historical and repo.has_attributes is False and not os.path.lexists(repo.common / "info" / "attributes"):
        return set()
    # A single lookup for every selected revision. Historical comparisons
    # use committed attributes, independently of edits in the worktree.
    options = ("--source=HEAD",) if historical else ()
    with tempfile.TemporaryFile() as source:
        for path in paths:
            safe_path(path)
            source.write(path.encode("utf8") + b"\0")
        source.seek(0)
        try:
            attributes = repo.read("check-attr", *options, "--stdin", "-z", "diff", stdin=source.fileno())
        except ReviewError:
            # Older Git versions lack --source. Keep Git's original counts
            # when we cannot check historical attributes in isolation.
            if historical:
                return set()
            raise
    fields = attributes.split(b"\0")
    if len(fields) != 3 * len(paths) + 1 or fields[-1]:
        raise ReviewError("Incomplete Git attribute lookup.")
    forced: set[str] = set()
    for i, name in enumerate(paths):
        if fields[3*i] != name.encode("utf8") or fields[3*i+1] != b"diff":
            raise ReviewError("Unexpected Git attribute order.")
        if fields[3*i+2] not in (b"unspecified", b"unset"):
            forced.add(name)
    return forced


def _selected_paths(names: Iterable[str]) -> list[str]:
    # Leave room for quoting on Windows. With no pathspec, select the
    # exact names from the complete inventory returned by Git instead.
    paths = list(dict.fromkeys(names))
    for path in paths:
        safe_path(path)
    return paths if sum(len(name.encode("utf8")) + 3 for name in paths) <= MAX_PATH_ARGS else []


def _encoded_records(entries: list[bytes], paths: set[str]) -> list[Change]:
    files = parse_inventory(b"\0".join(entries))
    if paths - files.keys():
        raise ReviewError("File changed while counting. Retrying.")
    return [change for name, change in files.items() if name in paths and change.get("view") in (None, "bytes")]


def _counts(repo: LiveRepo, tip: str | None, staged: bool = False, end: str | None = None, *,
            index_file: str | None = None, memo: Memo | None = None, raw: bytes | None = None) -> Counts:
    args = repo.diff_args(tip, "-z", "--numstat", staged=staged, end=end)
    if raw is None and memo is not None:
        raw = large_counts(repo, tip, args)
    if raw is None:
        raw = repo.read(*args, objects_only=bool(end), index_file=index_file)
    counts = numstat(raw.split(b"\0"))
    counts.candidates.update(_forced_text(repo, counts.text_paths, historical=end is not None))
    if counts.candidates:
        args = repo.diff_args(tip, "--raw", "-z", "--numstat", staged=staged, end=end)
        records = repo.read(*args, *_selected_paths(counts.candidates), objects_only=bool(end), index_file=index_file)
        candidates = _encoded_records(records.split(b"\0"), counts.candidates)
        for change in encoded_changes(repo, candidates, detail=False):
            counts.files[change["path"]] = line_counts(change)
        return counts.files
    result = counts.files
    if (memo is not None and result and all(plus or minus for plus, minus in result.values())
            and sum(plus + minus for plus, minus in result.values()) < repo.lines_left):
        memo["numstat"] = tip, raw
    return result


def totals(counts: Counts) -> Payload:
    return dict(state="changed" if counts else "clean", count=len(counts),
                added=sum(v[0] for v in counts.values()), removed=sum(v[1] for v in counts.values()))


def commit_summary(repo: LiveRepo, base: str, end: str) -> Payload:
    return totals(_counts(repo, base, end=end))


def commit_summaries(repo: LiveRepo, records: Mapping[str, SliceReference]) -> dict[str, Payload]:
    """Compare explicit parents in one Git invocation, including empty comparisons."""
    # diff-tree --stdin remembers a substituted parent on the commit object.
    # Read roots before a backward range can assign them a temporary parent.
    ordered = sorted(records.items(), key=lambda item: not item[1]["initial"])
    pairs = [(key, ref["tip"], None if ref["initial"] else ref["baseline"]) for key, ref in ordered]
    return _tree_counts(repo, pairs)


def first_parent_counts(repo: LiveRepo, bases: Mapping[str, str | None]) -> dict[str, Payload]:
    # Without an explicit merge mode diff-tree silently skips merge diffs.
    pairs = [(tip, tip, base) for tip, base in bases.items()]
    return _tree_counts(repo, pairs, "--diff-merges=first-parent")


Comparison: TypeAlias = tuple[str, str, str | None]


def _tree_entries(repo: LiveRepo, pairs: Sequence[Comparison], options: Sequence[str],
                  candidates: Iterable[str] | None = None) -> dict[str, list[bytes]]:
    paths = _selected_paths(candidates) if candidates is not None else []
    identifiers = ("--raw",) if candidates is not None else ()
    with tempfile.TemporaryFile() as requests:
        for _, tip, base in pairs:
            # A root has no parent commit. --root compares it to the empty tree.
            parent = " " + base if base else ""
            requests.write((tip + parent + "\n").encode("ascii"))
        requests.seek(0)
        raw = repo.read("diff-tree", "--stdin", "--always", "--root", "-r", *options, *repo.diff_options(),
                        "--ignore-submodules=none", *identifiers, "--numstat", "-z", "--", *paths,
                        objects_only=True, stdin=requests)

    # Each commit ID precedes optional raw header/path pairs, then the
    # tab-delimited numstat entries. Verify the entire ordered selection.
    fields = raw.split(b"\0")
    results = {}
    pos = 0
    for key, tip, _ in pairs:
        if pos >= len(fields) or fields[pos] != tip.encode("ascii"):
            raise ReviewError("Unexpected commit order in Git summary.")
        pos += 1
        start = pos
        while identifiers and pos < len(fields) and fields[pos].startswith(b":"):
            pos += 2
        while pos < len(fields) and b"\t" in fields[pos]:
            pos += 1
        results[key] = fields[start:pos]
    if pos != len(fields) - 1 or fields[pos]:
        raise ReviewError("Incomplete Git summary.")
    return results


def _tree_counts(repo: LiveRepo, pairs: Sequence[Comparison], *options: str) -> dict[str, Payload]:
    rows = _tree_entries(repo, pairs, options)
    counts = {key: numstat(entries) for key, entries in rows.items()}
    text_paths = (path for row in counts.values() for path in row.text_paths)
    forced = _forced_text(repo, text_paths, historical=True)
    for row in counts.values():
        row.candidates.update(forced & row.text_paths)
    # Only files with unreliable counts need IDs. Batch all visible revisions
    # together, including repeated occurrences of a file in different commits.
    selected = [pair for pair in pairs if counts[pair[0]].candidates]
    if selected:
        names = (path for key, _, _ in selected for path in counts[key].candidates)
        raw = _tree_entries(repo, selected, options, names)
        pending = [(key, change) for key, entries in raw.items()
                   for change in _encoded_records(entries, counts[key].candidates)]
        candidates = encoded_changes(repo, [change for _, change in pending], detail=False)
        for (key, _), change in zip(pending, candidates, strict=True):
            counts[key].files[change["path"]] = line_counts(change)
    return {key: totals(row.files) for key, row in counts.items()}


@dataclass
class Counted:
    binding: str
    files: Counts
    untracked: list[str]
    saved: set[str] = field(default_factory=set)


def update_counts(repo: LiveRepo, tip: str, index: Index, memo: Memo, prior: Counted,
                  paths: set[str]) -> Payload | None:
    """Update known file totals only. Any change in membership needs the normal inventory."""
    if not paths <= prior.files.keys() or paths & index.keys():
        return None
    repo.guard_selection(paths)
    new = paths.intersection(prior.untracked)
    if not repo.same_additions(tip, memo, prior.untracked, recheck=bool(new)):
        return None
    tracked = paths - new
    updated: Counts = {}
    if tracked:
        args = repo.diff_args(tip, "-z", "--numstat")
        updated = _counts(repo, tip, raw=repo.read(*args, *sorted(tracked)))
    if updated.keys() != tracked:
        return None
    files = prior.files | updated
    for name in new:
        change = new_file(repo, name, detail=False)
        if change.get("blocked"):
            return None
        files[name] = line_counts(change)
    repo.guard_selection(paths)
    if not repo.same_head(prior.binding, tip):
        return None
    return _total_files(repo, tip, prior.binding, index, prior.untracked, memo, files, False, 0)


def summary(repo: LiveRepo, tip: str, binding: str, index: Index, names: list[str], links: Changes,
            memo: Memo | None = None, raw: bytes | None = None) -> Payload:
    """Count changes without building a patch, decoding context or rendering source."""
    counts = _counts(repo, tip, memo=memo, raw=raw)
    restored = _restored(counts, index, names)
    if restored:
        with repo.recreated_index(restored) as index_file:
            updates = _counts(repo, None, index_file=index_file)
        counts = {name: count for name, count in counts.items() if name not in restored} | updates
        names = [name for name in names if name not in restored]
    counts.update((name, line_counts(change)) for name, change in links.items())
    blocked = sum(bool(change.get("blocked")) for change in links.values())
    for name in names:
        change = new_file(repo, name, detail=False)
        blocked += bool(change.get("blocked"))
        counts[change["path"]] = line_counts(change)
    index_only = not counts and bool(index)
    missing = index.keys() - counts.keys()
    staged = _counts(repo, tip, staged=True) if missing else {}
    for path in missing:
        if path not in staged:
            raise ReviewError("Index changed during refresh. Retrying.")
        counts[path] = staged[path]
    if repo.branch() != binding:
        raise ReviewError("Branch changed during refresh. Retrying.")
    return _total_files(repo, tip, binding, index, names, memo, counts, index_only, blocked)


def _total_files(repo: LiveRepo, tip: str, binding: str, index: Index, names: list[str], memo: Memo | None,
                 counts: Counts, index_only: bool, blocked: int) -> Payload:
    if memo is not None and not blocked:
        memo["count_stamp"] = CountStamp(repo.root, counts, memo.get("paths"))
    if memo is not None and counts and not (blocked or repo.gitlinks or index_only):
        memo["counted"] = Counted(binding, counts, names)
    # A list fingerprint must never be mistaken for a full-source version.
    stamp = sha256(repr((tip, binding, counts, index, index_only, names)).encode()).hexdigest()
    return dict(totals(counts), tip=tip[:10], version="summary-" + stamp,
                staged=len(index), indexOnly=index_only, binding=binding,
                skipped=bool(blocked), blocked=blocked, untracked=len(names))


class FileState(NamedTuple):
    version: str
    has_base: bool
    added: int
    removed: int
    untracked: bool
    paged: bool
    text_size: int | None
    page_digest: str | None


class Model(TypedDict, total=False):
    labels: list[str]
    diff: list[Payload]
    partial: bool
    pathPrefix: str


class Retained(TypedDict, total=False):
    base: str
    files: dict[str, FileState]
    budget: tuple[int, int]
    index: IndexStamp | None
    summary: Payload
    paged_text: bool
    large_patch: bool


def pack(repo: LiveRepo, base: str, files: Changes, versions: dict[str, str], previous: Retained,
         index_only: bool, *, unstaged: bool = False) -> tuple[Model, Retained]:
    """Transmit a base once per path and HEAD, and only changed hunks on later saves.

    Reuse is allowed only if the caller supplied the exact previous version.
    No source, hunks, or browser-supplied filenames are stored in the cache.
    """
    same_base = previous.get("base") == base
    prior = previous.get("files", {}) if same_base else {}
    diff, need_base, retained = [], {}, {}
    for path, change in files.items():
        version = versions[path]
        kind = change["kind"]
        old = prior.get(path)
        if old and old.version == version:
            diff.append(dict(path=path, version=version, reuse=True))
            retained[path] = old
            continue
        hunks = change["hunks"]
        added, removed = line_counts(change)
        item: Payload = dict(path=path, version=version, kind=kind, note=change["note"], added=added, removed=removed)
        for key in ("noNewline", "crlf", "target", "mode", "encoding", "size", "view", "blocked", "gitlink"):
            if key in change:
                item[key] = change[key]
        modified = kind == "M" and bool(hunks) and not item["note"]
        if modified and old and old.has_base and old.version[:len(base)] == version[:len(base)]:
            item["reuseBase"] = True
        elif modified:
            need_base[path] = item
        if not item["note"]:
            # A modified file's removed text is already in its immutable base.
            # Deletions and additions are fully represented by the patch.
            item["edits"] = [[a, b, len(old) if modified else old, new]
                             for (a, b), (old, new) in hunks]
        untracked = bool(change.get("untracked"))
        # Only text additions can move across the inline budget. Binary
        # additions always use the byte viewer, regardless of patch size.
        paged = change.get("view") == "text" if untracked else "view" in change and "patch" not in change
        # For ordinary UTF-8 additions, Git order, bytes and lines determine
        # exactly which files fit inline. Other encodings need a fresh read.
        text = untracked and "encoding" not in change and (not change["note"] or change.get("view") == "text")
        digest = change.get("digest") if untracked and "view" in change else None
        retained[path] = FileState(version, modified, added, removed, untracked, paged,
                                   change.get("size") if text else None, digest)
        diff.append(item)

    try:
        sources = repo.base_files({path: files[path]["objects"][0] for path in need_base
                                   if "decodedBase" not in files[path]})
    except ReviewLimit:
        sources = dict.fromkeys(need_base)
    for path, item in need_base.items():
        lines = files[path]["decodedBase"] if "decodedBase" in files[path] else sources[path]
        if lines is None:
            item.update(note="Git patch", view="patch")
            item.pop("edits", None)
            retained[path] = retained[path]._replace(has_base=False)
            continue
        # Reject mismatched patches rather than synthesizing misleading full files.
        for (a, _), (old, _) in files[path]["hunks"]:
            if a-1 > len(lines) or lines[a-1:a-1+len(old)] != old:
                raise ReviewError("Source differs from Git diff.")
        item["base"] = lines
    model = Model(labels=["Index" if unstaged else base[:10], "Index" if index_only else "Worktree"], diff=diff)
    # Only plain Git text records give a lower bound on the combined patch.
    return model, Retained(base=base, files=retained, large_patch=_plain_pages(files))
