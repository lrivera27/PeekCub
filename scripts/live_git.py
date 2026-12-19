"""Live reviews read local objects and saved files. No Git writes or source cache."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

import diff_data

from local_git import Repository, ReviewError, link, local_directory, read_bounded, safe_path
from snapshot import parse_patch, require


def pointer(file, prefix=""):
    entry = file.lstat()
    require(stat.S_ISREG(entry.st_mode) and not link(entry) and entry.st_size < 8192,
            "Invalid worktree metadata.")
    line = file.read_text(encoding="utf-8").rstrip("\n")
    require(line.startswith(prefix) and "\n" not in line, "Invalid worktree pointer.")
    return Path(os.path.normpath(file.parent / line[len(prefix):]))


@dataclass(frozen=True)
class Checkout:
    root: Path
    store: Path
    common: Path

    def identity(self):
        result = []
        for path in (self.root, self.store, self.common):
            entry = path.stat()
            require(entry.st_ino, "The filesystem must provide stable directory identities.")
            result.append([entry.st_dev, entry.st_ino])
        return result

    @classmethod
    def locate(cls, root):
        local_directory(root)
        dot = root / ".git"
        entry = dot.lstat()
        require(not link(entry), "Linked .git paths are unsupported.")
        if stat.S_ISDIR(entry.st_mode):
            return cls(root, dot, dot)
        # Only Git's reciprocal, non-bare linked-worktree layout is supported.
        store = pointer(dot, "gitdir: ")
        common = store.parent.parent
        require(store.parent.name == "worktrees" and common.name == ".git",
                "Expected Git worktree metadata.")
        local_directory(store)
        require(pointer(store / "commondir") == common and pointer(store / "gitdir") == dot,
                "This worktree has moved or been replaced.")
        return cls(root, store, common)


def extra_rules_unknown(repo):
    """Never follow a path from a user's config to decide whether to disclose a new file."""
    if repo.custom_excludes or any(k in os.environ for k in
                                   ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_PARAMETERS")):
        return True
    if any(name.startswith("GIT_CONFIG_KEY_") and
           value.lower().startswith(("core.excludesfile", "include.", "includeif."))
           for name, value in os.environ.items()):
        return True
    home = Path(os.environ.get("HOME") or Path.home())
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "git"
    for path in (home / ".gitconfig", xdg / "config", xdg / "ignore"):
        try:
            local_directory(path.parent)
            entry = path.lstat()
        except FileNotFoundError:
            continue
        if link(entry) or path.name == "ignore" or not stat.S_ISREG(entry.st_mode):
            return True
        # Read names only. No values, includes, aliases or helpers.
        keys = repo.read("config", "--no-includes", "--file", str(path), "--name-only", "-z", "--list")
        if any(k.startswith((b"core.excludesfile", b"include.", b"includeif."))
               for k in keys.lower().split(b"\0")):
            return True
    return False


class LiveRepo(Repository):
    def __init__(self, checkout, memo=None):
        super().__init__(checkout.store, root=checkout.root, common=checkout.common, memo=memo)
        self.missing_newline = set()

    def guard_paths(self, base, memo):
        """Git for Windows can follow a junction during diff. Inspect parents first."""
        index = self.store / "index"
        entry = index.stat() if index.exists() else None
        stamp = base, entry and (entry.st_ino, entry.st_mtime_ns, entry.st_size)
        cached = memo.get("paths")
        if not cached or cached[0] != stamp or time.monotonic() >= cached[1]:
            tracked = self.read("ls-files", "--cached", "--stage", "-z")
            prior = self.read("ls-tree", "-r", "-z", "--full-tree", "--name-only", base)
            require(tracked.count(b"\0")+prior.count(b"\0") <= 400_000, "Checkout is too large.")
            paths = set()
            for item in tracked.split(b"\0"):
                if not item:
                    continue
                stage, _, path = item.partition(b"\t")
                require(stage.endswith(b" 0"), "Resolve conflicts to resume.")
                paths.add(os.fsdecode(path))
            paths.update(os.fsdecode(p) for p in prior.split(b"\0") if p)
            directories = {""}
            for name in paths:
                safe_path(name)
                parent = name.rpartition("/")[0]
                while parent not in directories:
                    directories.add(parent)
                    parent = parent.rpartition("/")[0]
            for folder in directories:
                prefix = folder + "/" if folder else ""
                paths.update((prefix+".gitattributes", prefix+".gitignore"))
            # Never cache the result of a filesystem check, only the names to examine.
            cached = stamp, time.monotonic()+60, sorted(paths | (directories - {""}))
            memo["paths"] = cached
        for name in cached[2]:
            try:
                entry = (self.root / name).lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            require(not link(entry) and (stat.S_ISDIR(entry.st_mode) or
                    stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1),
                    "A tracked or selected path is linked or unsafe. Live review paused.")

    def branch(self):
        head = (self.store / "HEAD").read_text(encoding="utf-8").strip()
        if re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", head):
            return ""
        require(head.startswith("ref: refs/heads/"), "Cannot identify the checked out branch.")
        return head.removeprefix("ref: refs/heads/")

    def disk(self, name, *, count_only=False):
        safe_path(name)
        if self.custom_excludes:
            return None
        path = self.root / name
        try:
            local_directory(path.parent)
            entry = path.lstat()
        except FileNotFoundError:
            return None
        require(stat.S_ISREG(entry.st_mode) and not link(entry) and entry.st_nlink == 1,
                "A selected file is linked or not a regular file.")
        limit = min(self.remaining, 8_000_000)
        with path.open("rb") as fp:
            blob = read_bounded(fp, limit)
        self.remaining -= len(blob)
        self.lines_left -= blob.count(b"\n")
        require(len(blob) <= limit and self.lines_left >= 0, "Selected file exceeds review limits.")
        if blob and not blob.endswith(b"\n"):
            self.missing_newline.add(name)
        try:
            if b"\0" not in blob:
                if count_only:
                    blob.decode("utf8")
                    return blob.count(b"\n") + int(bool(blob) and not blob.endswith(b"\n"))
                return [line.removesuffix(b"\r").decode("utf-8")
                        for line in blob.removesuffix(b"\n").split(b"\n")] if blob else []
        except UnicodeDecodeError:
            pass
        if count_only:
            return 0
        return "Binary or non-UTF-8 content omitted"

    def index_changes(self, base):
        # Compare Git objects only. Read gitlinks without entering submodule worktrees.
        raw = self.read("diff", "--cached", "--raw", "-z", "--no-abbrev", "--no-renames",
                        "--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty",
                        "-O" + os.devnull, base, "--")
        fields = raw.split(b"\0")
        return {name.decode("utf-8"): header[1:].decode("ascii").split()
                for header, name in zip(fields[::2], fields[1::2])}

    def index_status(self, tip, memo):
        index = (self.store / "index").stat() if (self.store / "index").exists() else None
        stamp = (tip, index and (index.st_ino, index.st_size, index.st_mtime_ns))
        cached = memo.get("index")
        if cached and cached[0] == stamp and time.monotonic() < cached[1]:
            return cached[2]
        # guard_paths already examined the stages of this index. If the index
        # changed in the meantime, retry instead of mixing the two versions.
        guarded = memo.get("paths")
        if guarded is None or guarded[0][1] != (index and (index.st_ino, index.st_mtime_ns, index.st_size)):
            require(not self.read("ls-files", "--unmerged", "-z"), "Resolve conflicts to resume.")
        table = self.index_changes(tip)
        links = {path: fields for path, fields in table.items() if "160000" in fields[:2]}
        deleted = {path: (mode, oid) for path, (mode, _, oid, _, kind) in table.items()
                   if kind == "D" and mode in ("100644", "100755")}
        state = len(table), links, deleted
        memo["index"] = stamp, time.monotonic() + 60, state
        return state

    def untracked(self):
        raw = self.read("ls-files", "--others", "--exclude-standard", "-z")
        if not raw:
            return set(), False
        if extra_rules_unknown(self):
            return set(), True
        names, skipped = set(), False
        for value in raw.split(b"\0"):
            if not value:
                continue
            try:
                name = value.decode("utf8")
                safe_path(name)
                local_directory((self.root / name).parent)
                entry = (self.root / name).lstat()
                if link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
                    skipped = True
                    continue
                names.add(name)
            except (OSError, ValueError, ReviewError):
                skipped = True
        return names, skipped


def target(root, *, identity=None, memo=None):
    checkout = Checkout.locate(root)
    if identity is not None:
        require(checkout.identity() == identity, "Checkout replaced. Refresh the worktree list.")
    repo = LiveRepo(checkout, memo=memo)
    return repo, repo.branch(), repo.head()


def scan(record, *, detail=False, memo=None, known=None, scope="saved", verify=False):
    """Return one worktree's summary or a versioned full-file comparison."""
    require(scope in ("saved", "staged", "unstaged"), "Unknown diff comparison.")
    if memo is None:
        memo = {}
    repo, binding, tip = target(Path(record["root"]), identity=record["identity"], memo=memo)
    require(str(repo.store) == record["store"], "Checkout changed. Refresh the worktree list.")
    base = record.get("baseline", tip)
    if "baseline" in record:
        require(isinstance(base, str) and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", base),
                "Invalid starting commit.")
        require(binding == record["branch"], "This worktree switched branches. Switch back to resume this slice.")
        if base != tip and memo.get("ancestor") != (base, tip):
            try:
                repo.read("merge-base", "--is-ancestor", base, tip)
            except ReviewError as exc:
                raise ReviewError("History changed. Choose a different base or remove this slice and add it again.") from exc
            memo["ancestor"] = (base, tip)
    repo.guard_paths(base, memo)
    if not detail and not verify:
        return diff_data.summary(repo, base, binding, memo)

    index_only = scope == "staged"
    objects = {} if scope == "unstaged" else None
    patch = repo.patch(None if objects is not None else base, staged=index_only)
    files = parse_patch(patch, base_objects=objects) if patch else {}
    staged, links, deleted = repo.index_status(base, memo)
    if objects is None:
        for path, (_, _, old, new, kind) in links.items():
            files[path] = dict(path=path, kind=kind, hunks=[], note=f"Submodule · {old[:10]} → {new[:10]}")
    names, skipped = ([], False) if index_only else diff_data.reconcile_untracked(
        repo, files, deleted if scope == "saved" else {})
    included = 0
    for name in names:
        lines = repo.disk(name)
        if lines is None:
            continue
        included += 1
        if isinstance(lines, str):
            files[name] = dict(path=name, kind="A", hunks=[], note=lines)
        else:
            files[name] = dict(path=name, kind="A", hunks=[((1, 1), ([], lines))] if lines else [],
                               note=None if lines else "Empty file")
            if name in repo.missing_newline:
                files[name]["noNewline"] = [False, True]
    if not files and staged and scope == "saved":
        # The disk can match HEAD while the index contains a different edit.
        index_only = True
        fallback = repo.patch(base, staged=True)
        files = parse_patch(fallback) if fallback else {}

    result, retained = comparison(repo, files, base, tip, binding, memo, known, scope,
                                  index_only=index_only, objects=objects, staged=staged,
                                  included=included, skipped=skipped, send=detail)
    require(repo.branch() == binding and repo.head() == tip, "Checkout changed during refresh. Retrying.")
    repo.guard_paths(base, memo)
    if "model" in result:
        memo["sent"] = result["version"], retained
    return result


def comparison(repo, files, base, tip, binding, memo, known, scope, *, index_only=False, objects=None,
               staged=0, included=0, skipped=False, end=None, send=True):
    """Share the same full-file representation for live and immutable comparisons."""
    # The unchanged context can change even when the patch stays identical.
    versions = {}
    added = removed = 0
    for name, change in files.items():
        source = base if objects is None else objects.get(name, base)
        versions[name] = source + hashlib.sha256(json.dumps(change, separators=(",", ":")).encode()).hexdigest()
        for _, (old, new) in change["hunks"]:
            added += len(new)
            removed += len(old)
    digest = hashlib.sha256(b"index" if index_only else b"source")
    for name in sorted(versions):
        digest.update(versions[name].encode())
    for value in (scope, base, binding, end or ""):
        digest.update(value.encode())
    version = digest.hexdigest()
    result = dict(state="changed" if files else "clean", tip=tip[:10], count=len(files), binding=binding,
                  added=added, removed=removed, version=version, staged=staged, indexOnly=index_only,
                  untracked=included, scope=scope, skipped=skipped)

    retained = None
    if send and files and known != version:
        token, prior = memo.get("sent", (None, {}))
        result["model"], retained = diff_data.pack(
            repo, base, files, versions, prior if token == known else {}, index_only, objects=objects)
        if end:
            result["model"]["labels"][1] = end[:10]
    return result, retained


def pinned(record, memo, known=None, *, detail=True):
    """Read two immutable trees. Never combine a commit with current working files."""
    root = Path(record["root"])
    checkout = Checkout.locate(root)
    require(checkout.identity() == record["identity"], "The original repository has been replaced.")
    repo = LiveRepo(checkout, memo=memo)
    base, tip = record["baseline"], record["tip"]
    require(all(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value) for value in (base, tip)),
            "Invalid commit ID.")
    if not detail:
        return diff_data.commit_summary(repo, base, tip)
    patch = repo.patch(base, end=tip)
    files = parse_patch(patch) if patch else {}
    result, retained = comparison(repo, files, base, tip, record["branch"], memo, known, "commit", end=tip)
    if "model" in result:
        if record.get("initial"):
            result["model"]["labels"][0] = "Empty tree"
        memo["sent"] = result["version"], retained
    return result
