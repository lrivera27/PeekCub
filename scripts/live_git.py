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

from file_content import new_file, read_page
from local_git import Repository, ReviewError, link, local_directory, safe_path
from snapshot import require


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


def standard_excludes(repo):
    """Use Git's default user ignore file only after checking the local path.

    Never follow a path supplied by config. None means we cannot safely decide
    which additional files the user's Git would ignore.
    """
    if repo.custom_excludes or any(k in os.environ for k in
                                   ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_PARAMETERS")):
        return None
    if any(name.startswith("GIT_CONFIG_KEY_") and
           value.lower().startswith(("core.excludesfile", "include.", "includeif."))
           for name, value in os.environ.items()):
        return None
    home = Path(os.environ.get("HOME") or Path.home())
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "git"
    for path in (home / ".gitconfig", xdg / "config", xdg / "ignore"):
        try:
            local_directory(path.parent)
            entry = path.lstat()
        except FileNotFoundError:
            continue
        if link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            return None
        if path.name == "ignore":
            return str(path)
        # Read names only. No values, includes, aliases or helpers.
        keys = repo.read("config", "--no-includes", "--file", str(path), "--name-only", "-z", "--list")
        if any(k.startswith((b"core.excludesfile", b"include.", b"includeif."))
               for k in keys.lower().split(b"\0")):
            return None
    return os.devnull


class LiveRepo(Repository):
    def __init__(self, checkout, memo=None):
        super().__init__(checkout.store, root=checkout.root, common=checkout.common, memo=memo)
        self.common = checkout.common
        self.gitlinks = {}

    def index_stamp(self):
        try:
            entry = (self.store / "index").stat()
        except FileNotFoundError:
            return None
        return entry.st_ino, entry.st_mtime_ns, entry.st_size

    def guard_paths(self, base, memo):
        """Git for Windows can follow a junction during diff. Inspect parents first."""
        stamp = base, self.index_stamp()
        cached = memo.get("paths")
        if not cached or cached[0] != stamp or time.monotonic() >= cached[1]:
            tracked = self.read("ls-files", "--cached", "--stage", "-z")
            prior = self.read("ls-tree", "-r", "-z", "--full-tree", "--name-only", base)
            require(tracked.count(b"\0")+prior.count(b"\0") <= 400_000, "Checkout is too large.")
            paths = set()
            gitlinks = {}
            for item in tracked.split(b"\0"):
                if not item:
                    continue
                stage, _, path = item.partition(b"\t")
                require(stage.endswith(b" 0"), "Resolve conflicts to resume.")
                paths.add(os.fsdecode(path))
                if stage.startswith(b"160000 "):
                    gitlinks[path.decode("utf8")] = stage.split()[1].decode("ascii")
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
            cached = stamp, time.monotonic()+60, sorted(paths | (directories - {""})), gitlinks
            memo["paths"] = cached
        self.gitlinks = cached[3]
        for name in cached[2]:
            try:
                entry = (self.root / name).lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            require(not link(entry) and (stat.S_ISDIR(entry.st_mode) or
                    stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1),
                    "A tracked or selected path is linked or unsafe. Live review paused.")
        return stamp[1]

    def comparison_base(self, tip):
        # Read the real parent even at a shallow boundary. Git log can hide it.
        raw = self.read("cat-file", "commit", tip)
        for line in raw.partition(b"\n\n")[0].splitlines():
            if line.startswith(b"parent "):
                try:
                    return self.resolve_commit(line[7:].decode("ascii")), False
                except ReviewError as exc:
                    raise ReviewError("First parent unavailable locally. History may be shallow.") from exc
        # Without -w, hash-object computes the empty tree ID without writing it.
        return self.read("hash-object", "-t", "tree", "--stdin").decode("ascii").strip(), True

    def branch(self):
        head = (self.store / "HEAD").read_text(encoding="utf-8").strip()
        if re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", head):
            return ""
        require(head.startswith("ref: refs/heads/"), "Cannot identify the checked out branch.")
        return head.removeprefix("ref: refs/heads/")

    def index_changes(self, base):
        # Compare Git objects only. Read gitlinks without entering submodule worktrees.
        args = self.diff_args(base, "--raw", "-z", staged=True)
        raw = self.read(*args)
        fields = raw.split(b"\0")
        return {name.decode("utf-8"): header[1:].decode("ascii").split()
                for header, name in zip(fields[::2], fields[1::2])}

    def index_status(self, base, index_stamp, memo):
        stamp = (base, index_stamp)
        require(self.index_stamp() == index_stamp, "Index changed during refresh. Retrying.")
        cached = memo.get("index")
        if cached and cached[0] == stamp and time.monotonic() < cached[1]:
            return cached[2]
        table = self.index_changes(base)
        memo["index"] = stamp, time.monotonic() + 60, table
        return table

    def untracked(self):
        args = ("ls-files", "--others", "--exclude-standard", "-z")
        raw = self.read(*args)
        if not raw:
            return []
        excludes = standard_excludes(self)
        if excludes is None:
            return None
        if excludes != os.devnull:
            raw = self.read("-c", "core.excludesFile=" + excludes, *args)
        return [value.decode("utf8") for value in raw.split(b"\0") if value]

    def module_head(self, root, indexed):
        """Inspect only a local Git checkout. Never let the parent diff run a nested Git command."""
        try:
            root.lstat()
        except FileNotFoundError:
            return None, False
        local_directory(root)
        dot = root / ".git"
        if not os.path.lexists(dot):
            return indexed, False  # An uninitialized submodule is an empty directory.
        if stat.S_ISDIR(dot.lstat().st_mode):
            child = LiveRepo(Checkout.locate(root))
        else:
            store = pointer(dot, "gitdir: ")
            require(any(store.is_relative_to(base / "modules") for base in (self.common, self.store)),
                    "Submodule metadata is outside this checkout.")
            local_directory(store)
            child = LiveRepo(Checkout(root, store, store))
            back = child.read("config", "--no-includes", "--local", "--get", "core.worktree").decode().rstrip("\n")
            require(Path(os.path.normpath(store / back)) == root, "Submodule checkout moved.")
        head = child.head()
        stamp = child.guard_paths(head, {})
        args = child.diff_args(head, "--numstat", "-z")
        names = child.untracked()
        require(names is not None, "Cannot verify submodule ignore rules.")
        nested = child.module_changes({})
        require(not any(f.get("blocked") for f in nested.values()), "Nested submodule unavailable.")
        dirty = bool(names or nested or child.index_changes(head) or child.read(*args))
        require(child.index_stamp() == stamp and child.head() == head, "Submodule changed during refresh.")
        return head, dirty

    def module_changes(self, index):
        changes = {}
        for name, indexed in self.gitlinks.items():
            before = indexed
            if name in index:
                before = None if index[name][0] == "000000" else index[name][2]
            try:
                after, dirty = self.module_head(self.root / name, indexed)
            except (OSError, ValueError, ReviewError):
                changes[name] = dict(path=name, kind="M", hunks=[], blocked=True,
                                     note="Submodule unavailable · Check its local checkout and ignore rules")
                continue
            if not dirty and after in (indexed, before):
                continue
            note = "Submodule · Uncommitted changes in the nested checkout" if dirty else "Submodule"
            kind = "D" if not after else "M" if before else "A"
            counts = (int(bool(after)), int(bool(before))) if before != after else (0, 0)
            changes[name] = dict(path=name, kind=kind, hunks=[], note=note, counts=counts,
                                 gitlink=[before or "Added", after or "Removed"])
        return changes


def target(root, *, identity=None, memo=None):
    checkout = Checkout.locate(root)
    if identity is not None:
        require(checkout.identity() == identity, "Checkout replaced. Refresh the worktree list.")
    repo = LiveRepo(checkout, memo=memo)
    return repo, repo.branch(), repo.head()


def scan(record, *, detail=False, memo=None, known=None, scope="saved", verify=False, page=None):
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
    index_stamp = repo.guard_paths(base, memo)
    names = [] if scope == "staged" else repo.untracked()
    if names is None:
        return dict(state="unavailable", skipped=True,
                    reason="Cannot verify Git ignore rules for new files. Check custom excludes and config includes.")
    index = repo.index_status(base, index_stamp, memo)
    links = {} if scope == "staged" else repo.module_changes(index if scope == "saved" else {})
    if scope == "saved" and not detail and not verify and page is None:
        result = diff_data.summary(repo, base, binding, index, names, links)
        result["head"] = tip
        require(repo.index_stamp() == index_stamp, "Index changed during refresh. Retrying.")
        return result

    index_only = scope == "staged"
    objects = {} if scope == "unstaged" else None
    files = diff_data.tracked(repo, None if objects is not None else base, staged=index_only, objects=objects)
    if scope == "saved":
        names = diff_data.reconcile_untracked(repo, files, index, names)
    files.update(links)
    for name in names:
        change = new_file(repo, name, detail=True)
        files[change["path"]] = change
    if scope == "saved":
        # Saved files can match the base for just one of several staged edits.
        index_only = not files and bool(index)
        missing = index.keys() - files.keys()
        if missing:
            staged = diff_data.tracked(repo, base, staged=True)
            require(missing <= staged.keys(), "Index changed during refresh. Retrying.")
            for path, change in staged.items():
                if path in missing:
                    files[path] = dict(change, target="Index")
        for path in index.keys() & files.keys():
            # A restage may change only the index, leaving the saved patch identical.
            files[path]["index"] = index[path]

    result, retained = comparison(repo, files, base, tip, binding, memo, known, scope,
                                  index_only=index_only, objects=objects, staged=len(index),
                                  included=len(names), send=detail, page=page)
    if page is None:
        result["head"] = tip
    require(repo.branch() == binding and repo.head() == tip, "Checkout changed during refresh. Retrying.")
    require(repo.guard_paths(base, memo) == index_stamp, "Index changed during refresh. Retrying.")
    if "model" in result:
        memo["sent"] = result["version"], retained
    return result


def comparison(repo, files, base, tip, binding, memo, known, scope, *, index_only=False, objects=None,
               staged=0, included=0, end=None, send=True, page=None):
    """Share the same full-file representation for live and immutable comparisons."""
    # The unchanged context can change even when the patch stays identical.
    versions = {}
    added = removed = blocked = 0
    for name, change in files.items():
        source = base if objects is None else objects.get(name, base)
        # Raw patch and new-file digests already cover all source bytes.
        # Avoid serializing the same potentially large text a second time.
        identity = change
        if "patch" in change or "digest" in change:
            identity = {k: v for k, v in change.items() if k not in ("hunks", "crlf")}
        versions[name] = source + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
        if page is not None and versions[name] == page[0]:
            start = None if objects is not None else base
            return read_page(repo, change, page[1], start, staged=index_only, end=end), None
        plus, minus = diff_data.line_counts(change)
        added += plus
        removed += minus
        blocked += bool(change.get("blocked"))
    require(page is None, "File changed. Refresh the review.")
    digest = hashlib.sha256(b"index" if index_only else b"source")
    for name in sorted(versions):
        digest.update(versions[name].encode())
    for value in (scope, base, binding, end or ""):
        digest.update(value.encode())
    version = digest.hexdigest()
    result = dict(state="changed" if files else "clean", tip=tip[:10], count=len(files), binding=binding,
                  added=added, removed=removed, version=version, staged=staged, indexOnly=index_only,
                  untracked=included, scope=scope, skipped=bool(blocked), blocked=blocked)

    retained = None
    if send and files and known != version:
        token, prior = memo.get("sent", (None, {}))
        result["model"], retained = diff_data.pack(
            repo, base, files, versions, prior if token == known else {}, index_only, objects=objects)
        if end:
            result["model"]["labels"][1] = end[:10]
    return result, retained


def pinned(record, memo, known=None, *, detail=True, page=None):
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
    files = diff_data.tracked(repo, base, end=tip)
    result, retained = comparison(repo, files, base, tip, record["branch"], memo, known, "commit", end=tip, page=page)
    if "model" in result:
        if record.get("initial"):
            result["model"]["labels"][0] = "Empty tree"
        memo["sent"] = result["version"], retained
    return result
