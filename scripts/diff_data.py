"""Diff-only transport. The browser holds source; the server retains identities only."""
from hashlib import sha256
from typing import NamedTuple

from file_content import fingerprint, new_file
from local_git import ReviewError, ReviewLimit
from snapshot import parse_inventory, parse_patch


def open_saved(repo, base, numstat):
    """Avoid a second Git line count when opening an unchanged worktree from the list."""
    if not numstat:
        return tracked(repo, base)
    # Only the NUL-delimited counts came from the list. Git supplies every
    # path, object and hunk afresh. Validate their totals as on a cold open.
    budget = repo.remaining, repo.lines_left
    try:
        patch = repo.patch(base, numstat=False)
    except ReviewLimit:
        patch = None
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


def tracked(repo, base, *, staged=False, end=None, index_file=None, paths=()):
    """Keep all paths when a patch is too large to send as a single response."""
    try:
        patch = repo.patch(base, staged=staged, end=end, index_file=index_file, paths=paths)
    except ReviewLimit:
        if paths:
            raise  # Recompute the whole review's inline budget before paging.
        args = repo.diff_args(base, "--raw", "-z", "--numstat", staged=staged, end=end)
        raw = repo.read(*args, objects_only=end is not None, index_file=index_file)
        changes = parse_inventory(raw, paged=True)
    else:
        changes = parse_patch(patch) if patch else {}
    # Raw live changes have no destination blob. A digest covers a paged
    # patch and verifies the file read by a later byte comparison.
    for path, change in changes.items():
        needs_disk = "patch" not in change or change.get("view") == "bytes"
        if needs_disk and change["kind"] != "D" and not change["objects"][1].strip("0"):
            change["digest"] = fingerprint(repo, path)
    return changes


def line_counts(change):
    if "counts" in change:
        return change["counts"]
    hunks = change["hunks"]
    return sum(len(new) for _, (_, new) in hunks), sum(len(old) for _, (old, _) in hunks)


def reconcile_untracked(repo, files, index, names, *, count_only=False):
    # Git reports a staged deletion and a separate untracked file at the
    # same path. Compare that file to its original blob in the saved view.
    restored = {}
    for name in names:
        if name in files and name in index:
            mode, _, oid, _, kind = index[name]
            if kind == "D" and mode in ("100644", "100755"):
                restored[name] = mode, oid
    if not restored:
        return names
    with repo.recreated_index(restored) as index_file:
        if count_only:
            changes = _counts(repo, None, index_file=index_file)
        else:
            changes = tracked(repo, None, index_file=index_file)
            for name, change in changes.items():
                change["recreated"] = restored[name]
    for name in restored:
        del files[name]
    files.update(changes)
    return [name for name in names if name not in restored]


def _counts(repo, tip, staged=False, end=None, *, index_file=None, memo=None):
    # Same diff options as Repository.patch. With -z a filename is always literal,
    # and --no-renames gives exactly one NUL-delimited record per path.
    args = repo.diff_args(tip, "-z", "--numstat", staged=staged, end=end)
    raw = repo.read(*args, objects_only=bool(end), index_file=index_file)
    result = {}
    for entry in raw.split(b"\0"):
        if entry:
            plus, minus, name = entry.split(b"\t", 2)
            result[name.decode("utf8")] = (0, 0) if plus == b"-" else (int(plus), int(minus))
    if (memo is not None and result and all(plus or minus for plus, minus in result.values())
            and sum(plus + minus for plus, minus in result.values()) < repo.lines_left):
        memo["numstat"] = tip, raw
    return result


def totals(counts):
    return dict(state="changed" if counts else "clean", count=len(counts),
                added=sum(v[0] for v in counts.values()), removed=sum(v[1] for v in counts.values()))


def commit_summary(repo, base, end):
    return totals(_counts(repo, base, end=end))


def summary(repo, tip, binding, index, names, links, memo=None):
    """Count changes without building a patch, decoding context or rendering source."""
    counts = _counts(repo, tip, memo=memo)
    names = reconcile_untracked(repo, counts, index, names, count_only=True)
    counts.update((name, line_counts(change)) for name, change in links.items())
    blocked = sum(bool(change.get("blocked")) for change in links.values())
    for name in names:
        change = new_file(repo, name, detail=False)
        blocked += bool(change.get("blocked"))
        counts[change["path"]] = line_counts(change)
    index_only = not counts and bool(index)
    missing = index.keys() - counts.keys()
    if missing:
        staged = _counts(repo, tip, staged=True)
        for path in missing:
            if path not in staged:
                raise ReviewError("Index changed during refresh. Retrying.")
            counts[path] = staged[path]
    if repo.branch() != binding:
        raise ReviewError("Branch changed during refresh. Retrying.")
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


def pack(repo, base, files, versions, previous, index_only, *, unstaged=False):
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
        item = dict(path=path, version=version, kind=kind, note=change["note"], added=added, removed=removed)
        for key in ("noNewline", "crlf", "target", "mode", "size", "view", "blocked", "gitlink"):
            if key in change:
                item[key] = change[key]
        modified = kind == "M" and bool(hunks) and not item["note"]
        if modified:
            if old and old.has_base and old.version[:len(base)] == version[:len(base)]:
                item["reuseBase"] = True
            else:
                need_base[path] = item
        if not item["note"]:
            # A modified file's removed text is already in its immutable base.
            # Deletions and additions are fully represented by the patch.
            item["edits"] = [[a, b, len(old) if modified else old, new]
                             for (a, b), (old, new) in hunks]
        retained[path] = FileState(version, modified, added, removed, bool(change.get("untracked")))
        diff.append(item)

    try:
        sources = repo.base_files({path: files[path]["objects"][0] for path in need_base})
    except ReviewLimit:
        sources = dict.fromkeys(need_base)
    for path, item in need_base.items():
        lines = sources[path]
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
    model = dict(labels=["Index" if unstaged else base[:10], "Index" if index_only else "Worktree"], diff=diff)
    return model, dict(base=base, files=retained)
