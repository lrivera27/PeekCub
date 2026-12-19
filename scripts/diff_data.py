"""Diff-only transport. The browser holds source; the server retains identities only."""
from hashlib import sha256
import os
import tempfile

from local_git import ReviewError
from snapshot import parse_patch


def reconcile_untracked(repo, tracked, deleted, *, count_only=False):
    names, skipped = repo.untracked()
    # Git reports a staged deletion and a separate untracked file at the
    # same path. Compare that file to its original blob in the saved view.
    recreated = names.intersection(tracked, deleted)
    names.difference_update(tracked)
    # Leave room for tracked changes even when a checkout contains build output.
    budget = min(4_000_000, repo.remaining // 4)
    allowed = []
    for name in sorted(recreated) + sorted(names):
        if len(allowed) == 128:
            skipped = True
            break
        size = (repo.root / name).lstat().st_size
        if size > budget:
            skipped = True
            continue
        budget -= size
        allowed.append(name)
    replacements = recreated.intersection(allowed)
    if replacements:
        changes = _compare_recreated(repo, deleted, replacements, count_only)
        for name in replacements:
            del tracked[name]
        tracked.update(changes)
    return [name for name in allowed if name not in recreated], skipped


def _compare_recreated(repo, deleted, replacements, count_only):
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as entries:
        # Only the temporary index contains these baseline entries. This
        # keeps Git's normal hunk, newline and binary handling for both views.
        index = os.path.join(folder, "index")
        for name in sorted(replacements):
            mode, oid = deleted[name]
            entries.write(f"{mode} {oid}\t{name}\0".encode())
        entries.seek(0)
        repo.read("-c", "core.splitIndex=false", "update-index", "-z", "--index-info",
                  stdin=entries, index_file=index)
        if count_only:
            return _counts(repo, None, index_file=index)
        patch = repo.patch(None, index_file=index)
        return parse_patch(patch) if patch else {}


def _counts(repo, tip, staged=False, end=None, *, index_file=None):
    # Same diff options as Repository.patch. With -z a filename is always literal,
    # and --no-renames gives exactly one NUL-delimited record per path.
    refs = ("--cached", "--ignore-submodules=dirty") if staged else ("--ignore-submodules=all",)
    if tip is not None:
        refs = ("--ignore-submodules=none", tip, end) if end else (*refs, tip)
    raw = repo.read("diff", "-O" + os.devnull, "--no-ext-diff", "--no-textconv", "--submodule=short",
                    "--no-color", "--no-renames", "-z", "--numstat", *refs, "--", objects_only=bool(end),
                    index_file=index_file)
    result = {}
    for entry in raw.split(b"\0"):
        if entry:
            plus, minus, name = entry.split(b"\t", 2)
            result[name.decode("utf8")] = (0, 0) if plus == b"-" else (int(plus), int(minus))
    return result


def totals(counts):
    return dict(state="changed" if counts else "clean", count=len(counts),
                added=sum(v[0] for v in counts.values()), removed=sum(v[1] for v in counts.values()))


def commit_summary(repo, base, end):
    return totals(_counts(repo, base, end=end))


def summary(repo, tip, binding, memo):
    """Count changes without building a patch, decoding context or rendering source."""
    counts = _counts(repo, tip)
    staged, links, deleted = repo.index_status(tip, memo)
    for name in links:
        counts[name] = (0, 0)
    names, skipped = reconcile_untracked(repo, counts, deleted, count_only=True)
    included = 0
    for name in names:
        lines = repo.disk(name, count_only=True)
        if lines is not None:
            counts[name] = (lines, 0)
            included += 1
    index_only = not counts and bool(staged)
    if index_only:
        counts = _counts(repo, tip, staged=True)
    if repo.branch() != binding:
        raise ReviewError("Branch changed during refresh. Retrying.")
    # A list fingerprint must never be mistaken for a full-source version.
    stamp = sha256(repr((tip, binding, counts, index_only)).encode()).hexdigest()
    return dict(totals(counts), tip=tip[:10], version="summary-" + stamp,
                staged=staged, indexOnly=index_only, binding=binding,
                skipped=skipped, untracked=included)


def pack(repo, base, files, versions, previous, index_only, *, objects=None):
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
        old_version, has_base = prior.get(path, (None, False))
        if old_version == version:
            diff.append(dict(path=path, version=version, reuse=True))
            retained[path] = prior[path]
            continue
        hunks = change["hunks"]
        item = dict(path=path, version=version, kind=kind, note=change["note"],
                    added=sum(len(new) for _, (_, new) in hunks),
                    removed=sum(len(old) for _, (old, _) in hunks))
        if change.get("noNewline"):
            item["noNewline"] = change["noNewline"]
        modified = kind == "M" and bool(hunks) and not item["note"]
        if modified:
            if has_base and old_version[:len(base)] == version[:len(base)]:
                item["reuseBase"] = True
            else:
                need_base[path] = item
        if not item["note"]:
            # A modified file's removed text is already in its immutable base.
            # Deletions and additions are fully represented by the patch.
            item["edits"] = [[a, b, len(old) if modified else old, new]
                             for (a, b), (old, new) in hunks]
        retained[path] = (version, modified)
        diff.append(item)

    sources = repo.base_files(base, need_base, objects=objects)
    for path, item in need_base.items():
        lines = sources[path]
        if lines is None:
            item["note"] = "Non-UTF-8 content omitted"
            item.pop("edits", None)
            retained[path] = (item["version"], False)
            continue
        # Reject mismatched patches rather than synthesizing misleading full files.
        for (a, _), (old, _) in files[path]["hunks"]:
            if a-1 > len(lines) or lines[a-1:a-1+len(old)] != old:
                raise ReviewError("Source differs from Git diff.")
        item["base"] = lines
    model = dict(labels=["Index" if objects is not None else base[:10], "Index" if index_only else "Worktree"], diff=diff)
    return model, dict(base=base, files=retained)
