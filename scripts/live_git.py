"""Live reviews read local objects and saved files. No Git writes or source cache."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Collection, Mapping, TypeAlias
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
from local_git import Configuration, Repository, ReviewError, ReviewLimit, link, local_directory, safe_path
from local_watch import ChangeHint, CountStamp, IndexStamp, PathInventory, Snapshot, directory_ids
from snapshot import Changes, require
from diff_data import Index, Payload, Retained

if TYPE_CHECKING:
    from worktrees import Record
    from stories import SliceReference


Identity: TypeAlias = list[list[int]]
PageRequest: TypeAlias = tuple[str, int]


class Memo(Configuration, total=False):
    paths: PathInventory
    index: tuple[tuple[str, IndexStamp | None], float, Index]
    sent: tuple[str, Retained]
    ancestor: tuple[str, str]
    count_stamp: CountStamp
    numstat: tuple[str | None, bytes]



def pointer(file: Path, prefix: str = "") -> Path:
    entry = file.lstat()
    require(stat.S_ISREG(entry.st_mode) and not link(entry) and entry.st_size < 8192,
            "Invalid worktree metadata.")
    line = file.read_text(encoding="utf-8").rstrip("\n")
    require(line.startswith(prefix) and "\n" not in line, "Invalid worktree pointer.")
    return Path(os.path.normpath(file.parent / line[len(prefix):]))


def branch_name(store: Path) -> str:
    """Read the checkout label without starting Git. Only Git resolves commits."""
    path = store / "HEAD"
    entry = path.lstat()
    require(stat.S_ISREG(entry.st_mode) and not link(entry) and entry.st_nlink == 1 and entry.st_size < 8192,
            "Invalid checkout HEAD.")
    head = path.read_text(encoding="utf-8").strip()
    if re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", head):
        require(head.strip("0"), "Checkout HEAD is still being initialized.")
        return ""
    require(head.startswith("ref: refs/heads/") and "\n" not in head, "Cannot identify the checked out branch.")
    return head.removeprefix("ref: refs/heads/")


@dataclass(frozen=True)
class Checkout:
    root: Path
    store: Path
    common: Path

    def identity(self) -> Identity:
        result = []
        for path in (self.root, self.store, self.common):
            entry = path.stat()
            require(entry.st_ino, "The filesystem must provide stable directory identities.")
            result.append([entry.st_dev, entry.st_ino])
        return result

    def alternate_identity(self, known: Identity) -> Identity | None:
        """Accept another Python's ID format only if all three directories agree."""
        if os.name != "nt":
            return None
        pairs = [directory_ids(path) for path in (self.root, self.store, self.common)]
        verified = [pair for pair in pairs if pair is not None]
        if len(verified) != len(pairs):
            return None
        legacy, extended = map(list, zip(*verified))
        if known == legacy:
            return extended
        return legacy if known == extended else None

    def matches(self, identity: Identity) -> bool:
        current = self.identity()
        return current == identity or (bool(identity) and self.alternate_identity(current) == identity)

    @classmethod
    def locate(cls, root: Path) -> Checkout:
        local_directory(root)
        dot = root / ".git"
        entry = dot.lstat()
        require(not link(entry), "Linked .git paths are unsupported.")
        if stat.S_ISDIR(entry.st_mode):
            return cls(root, dot, dot)
        linked = cls._registration(pointer(dot, "gitdir: "))
        require(linked.root == root, "This worktree has moved or been replaced.")
        return cls(root, linked.store, linked.common)

    @classmethod
    def from_store(cls, store: Path) -> Checkout:
        """Verify the same reciprocal pointers when discovery starts inside .git/worktrees."""
        linked = cls._registration(store)
        local_directory(linked.root)
        require(pointer(linked.root / ".git", "gitdir: ") == store, "This worktree has moved or been replaced.")
        return linked

    @classmethod
    def _registration(cls, store: Path) -> Checkout:
        common = store.parent.parent
        require(store.parent.name == "worktrees" and common.name == ".git",
                "Expected Git worktree metadata.")
        local_directory(store)
        require(pointer(store / "commondir") == common, "This worktree has moved or been replaced.")
        dot = pointer(store / "gitdir")
        require(dot.name == ".git", "Expected Git worktree metadata.")
        return cls(dot.parent, store, common)


def standard_excludes(repo: LiveRepo) -> str | None:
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
    all_untracked_args = ("ls-files", "--others", "--exclude-standard", "-z")
    # Changes skips build directories at any depth before counting or reading
    # untracked files. Git still reports edits to tracked or staged paths.
    untracked_args = (*all_untracked_args, "--exclude=[Bb][Ii][Nn]/", "--exclude=[Oo][Bb][Jj]/")

    def __init__(self, checkout: Checkout, memo: Memo | None = None) -> None:
        super().__init__(checkout.store, root=checkout.root, common=checkout.common, memo=memo)
        self.common = checkout.common
        self.gitlinks: dict[str, str] = {}
        self.has_attributes: bool | None = None
        self.recent_writes: list[str] = []

    @property
    def path_prefix(self) -> str:
        # Include the host separator, even when the checkout is a drive root.
        return os.path.join(self.root, "")

    def index_stamp(self) -> IndexStamp | None:
        try:
            entry = (self.store / "index").stat()
        except FileNotFoundError:
            return None
        return entry.st_ino, entry.st_mtime_ns, entry.st_size

    def guard_paths(self, base: str, memo: Memo) -> IndexStamp | None:
        """Git for Windows can follow a junction during diff. Inspect parents first."""
        index_stamp = self.index_stamp()
        stamp = base, index_stamp
        cached = memo.get("paths")
        if not cached or cached.stamp != stamp or time.monotonic() >= cached.expires:
            cached = self._inventory_paths(base, stamp)
            memo["paths"] = cached
        self.gitlinks = cached.gitlinks
        self.has_attributes = cached.indexed_attributes
        index_time = index_stamp[1] if index_stamp else None
        self.recent_writes = self.check_paths(cached.paths, index_time)
        return index_stamp

    def _inventory_paths(self, base: str, stamp: tuple[str, IndexStamp | None]) -> PathInventory:
        raw = self.read_together(tracked=("ls-files", "--cached", "--stage", "-z"),
                                 prior=("ls-tree", "-r", "-z", "--full-tree", "--name-only", base))
        tracked, prior = raw["tracked"], raw["prior"]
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
        names = sorted(paths | (directories - {""}))
        return PathInventory(stamp, time.monotonic()+60, names, gitlinks, b".gitattributes\0" in tracked)

    def check_paths(self, paths: Collection[str], index_time: int | None = None) -> list[str]:
        # Paths are validated and sorted so a linked parent is rejected
        # before inspecting anything below it. Recheck on every read.
        prefix = str(self.root) + os.sep
        recent = []
        for name in paths:
            try:
                entry = os.lstat(prefix + name)
            except (FileNotFoundError, NotADirectoryError):
                continue
            require(not link(entry) and (stat.S_ISDIR(entry.st_mode) or
                    stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1),
                    "A tracked or selected path is linked or unsafe. Live review paused.")
            # The guard already visits possible attribute files in each parent.
            if not self.has_attributes and name.endswith(".gitattributes"):
                self.has_attributes = True
            # A scheduling hint only. Git still determines every changed path.
            if index_time and entry.st_mtime_ns > index_time and stat.S_ISREG(entry.st_mode):
                recent.append(name)
        return recent

    def guard_selection(self, paths: Collection[str]) -> None:
        selected = set(paths)
        for name in paths:
            safe_path(name)
            while True:
                directory, slash, _ = name.rpartition("/")
                selected.update((directory + slash + ".gitattributes", directory + slash + ".gitignore"))
                if not directory:
                    break
                selected.add(directory)
                name = directory
        self.check_paths(sorted(selected))

    def comparison_base(self, tip: str) -> tuple[str, bool]:
        # Read the real parent even at a shallow boundary. Git log can hide it.
        raw = self.read("cat-file", "commit", tip)
        for line in raw.partition(b"\n\n")[0].splitlines():
            if line.startswith(b"parent "):
                try:
                    return self.resolve_commit(line[7:].decode("ascii")), False
                except ReviewError as exc:
                    raise ReviewError("First parent unavailable locally. History may be shallow.") from exc
        return self.empty_tree(), True

    def empty_tree(self) -> str:
        # Without -w, hash-object computes the empty tree ID without writing it.
        return self.read("hash-object", "-t", "tree", "--stdin").decode("ascii").strip()

    def live_head(self) -> str:
        """An unborn branch has a name but no loose or packed ref yet."""
        try:
            return self.head()
        except ReviewError:
            branch = self.branch()
            if not branch:
                raise
            safe_path(branch)
            ref = "refs/heads/" + branch
            self.read("check-ref-format", ref)
            # A broken ref or a missing object must pause the comparison.
            if os.path.lexists(self.common / ref) or self.read("for-each-ref", "--count=1", "--", ref):
                raise
            return ""

    def branch(self) -> str:
        return branch_name(self.store)

    def same_head(self, binding: str, tip: str) -> bool:
        """Confirm a previously resolved tip. Never choose a revision from these files."""
        if self.branch() != binding:
            return False
        if not tip:
            return not self.live_head()
        path = self.store / "HEAD"
        if binding:
            safe_path(binding)
            path = self.common / "refs" / "heads" / binding
        try:
            local_directory(path.parent)
            entry = path.lstat()
        except FileNotFoundError:
            return self.same_packed_head(binding, tip)
        if link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            return False
        with path.open("rb") as source:
            return source.read(len(tip) + 3).rstrip(b"\r\n") == tip.encode("ascii")

    def same_packed_head(self, binding: str, tip: str) -> bool:
        # A loose ref always takes precedence. Only accept an unambiguous
        # exact line in a bounded packed-refs file, otherwise defer to Git.
        path = self.common / "packed-refs"
        try:
            entry = path.lstat()
        except FileNotFoundError:
            return self.head() == tip
        if link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            return False
        limit = 1024 * 1024
        with path.open("rb") as source:
            data = source.read(limit + 1)
        suffix = b" refs/heads/" + binding.encode("utf8") + b"\n"
        if len(data) > limit or data.count(suffix) != 1:
            return self.head() == tip
        return b"\n" + tip.encode("ascii") + suffix in b"\n" + data

    def index_changes(self, base: str, raw: bytes | None = None) -> Index:
        # Compare Git objects only. Read gitlinks without entering submodule worktrees.
        if raw is None:
            raw = self.read(*self.diff_args(base, "--raw", "-z", staged=True))
        fields = raw.split(b"\0")
        return {name.decode("utf-8"): header[1:].decode("ascii").split()
                for header, name in zip(fields[::2], fields[1::2])}

    def inventory(self, base: str, index_stamp: IndexStamp | None, memo: Memo, scope: str,
                  count_only: bool) -> tuple[list[str] | None, Index, bytes | None]:
        # Only start worktree reads after guard_paths has checked every
        # tracked parent. Large counts use their own bounded path groups.
        stamp = (base, index_stamp)
        require(self.index_stamp() == index_stamp, "Index changed during refresh. Retrying.")
        cached = memo.get("index")
        queries = {}
        if scope != "staged":
            queries["names"] = self.untracked_args
        if not cached or cached[0] != stamp or time.monotonic() >= cached[1]:
            queries["index"] = self.diff_args(base, "--raw", "-z", staged=True)
        if count_only and len(self.recent_writes) < diff_data.MIN_PARALLEL_PATHS:
            queries["counts"] = self.diff_args(base, "-z", "--numstat")
        raw = self.read_together(**queries)
        names = self.untracked(raw["names"]) if "names" in raw else []
        require(self.index_stamp() == index_stamp, "Index changed during refresh. Retrying.")
        if "index" in raw:
            table = self.index_changes(base, raw["index"])
            memo["index"] = stamp, time.monotonic() + 60, table
        return names, memo["index"][2], raw.get("counts")

    def untracked(self, raw: bytes | None = None) -> list[str] | None:
        if raw is None:
            raw = self.read(*self.untracked_args)
        if not raw:
            return []
        excludes = standard_excludes(self)
        if excludes is None:
            return None
        if excludes != os.devnull:
            raw = self.read("-c", "core.excludesFile=" + excludes, *self.untracked_args)
        return [value.decode("utf8") for value in raw.split(b"\0") if value]

    def module_head(self, root: Path, indexed: str) -> tuple[str | None, bool]:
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

    def module_changes(self, index: Index) -> Changes:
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


def open_repo(root: Path, identity: Identity | None, memo: Memo | None) -> LiveRepo:
    checkout = Checkout.locate(root)
    if identity is not None:
        require(checkout.matches(identity), "Checkout replaced. Refresh the worktree list.")
    return LiveRepo(checkout, memo=memo)


def target(root: Path, *, identity: Identity | None = None, memo: Memo | None = None,
           expected: str | None = None) -> tuple[LiveRepo, str, str]:
    repo = open_repo(root, identity, memo)
    binding = repo.branch()
    # A saved starting commit was already resolved by Git. Confirm it against
    # the current ref; let Git resolve HEAD whenever it has moved.
    if expected and repo.same_head(binding, expected):
        return repo, binding, expected
    return repo, binding, repo.live_head()


class LiveChecks:
    """Keep one periodic verification off the foreground Git and notification threads."""
    def __init__(self) -> None:
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="peekcub-verify")
        self.running: Future[Snapshot | None] | None = None

    def close(self) -> None:
        self.worker.shutdown(wait=True)

    def poll(self, watch: ChangeHint, record: Record | SliceReference, cached: Payload | None,
             known: str | None, scope: str) -> set[str] | None:
        # Only the notification thread schedules work. Never queue a backlog
        # when multiple windows are open. Manual checks always run in full.
        if (not known or not cached or cached.get("version") != known
                or cached.get("scope") != scope or cached.get("skipped")):
            return watch.changes()
        return watch.changes((cached["head"], known), lambda: self.start(record, scope))

    def start(self, record: Record | SliceReference, scope: str) -> Future[Snapshot | None] | None:
        if self.running and not self.running.done():
            return None
        self.running = self.worker.submit(self.verify, record, scope)
        return self.running

    @staticmethod
    def verify(record: Record | SliceReference, scope: str) -> Snapshot | None:
        # Use a fresh memo. Retain no source, never publish a background
        # model and never replace a newer edit with a late result.
        try:
            result = scan(record, verify=True, scope=scope)
            return result["head"], result["version"]
        except (OSError, ReviewError, ValueError, TypeError, KeyError, IndexError):
            return None


def refresh_files(record: Record | SliceReference, memo: Memo, known: str, scope: str,
                  paths: set[str]) -> Payload | None:
    """Update ordinary edits only within an exact, previously sent inventory."""
    token, prior = memo.get("sent", (None, {}))
    summary = prior.get("summary")
    if not summary or token != known or scope != summary["scope"]:
        return None
    # Limit the literal Git pathspec on Windows. Unknown names, including
    # metadata, editor temporaries and short-name aliases, need discovery.
    if len(paths) > 64 or sum(map(len, paths)) > 4096:
        return None
    index = memo["index"][2]
    tracked, new = [], []
    for path in paths:
        old = prior["files"].get(path)
        if not old or path.rpartition("/")[2].lower() in (".gitignore", ".gitattributes", ".gitmodules"):
            return None
        if old.untracked:
            new.append(path)
        elif old.has_base and (path not in index or index[path][-1] == "M"):
            tracked.append(path)
        else:
            return None

    repo = open_repo(Path(record["root"]), record["identity"], memo)
    # Opening the repository invalidates the memo on any local config change.
    if "sent" not in memo or str(repo.store) != record["store"]:
        return None
    binding, tip, base = summary["binding"], summary["head"], prior["base"]
    if record.get("baseline", tip) != base or record.get("branch", binding) != binding:
        return None
    if repo.index_stamp() != prior["index"] or not repo.same_head(binding, tip):
        return None
    repo.guard_selection(paths)
    # User ignores can change outside the watched checkout.
    if summary["untracked"] and repo.guard_paths(base, memo) != prior["index"]:
        return None
    names = repo.untracked() if summary["untracked"] else []
    if names is None:
        return None
    if summary["untracked"] and set(names) != {path for path, item in prior["files"].items() if item.untracked}:
        return None

    # Debit the remaining inline allowance conservatively. On exhaustion
    # replan the combined patch with the normal limits and page selection.
    repo.remaining, repo.lines_left = prior["budget"]
    files = {}
    if tracked:
        try:
            files = diff_data.tracked(repo, None if scope == "unstaged" else base, paths=tracked)
        except ReviewLimit:
            return None
    for path in new:
        files[path] = new_file(repo, path, detail=True)
    if files.keys() != paths or any(f["note"] for f in files.values()):
        return None
    if scope == "saved":
        for path in paths & index.keys():
            files[path]["index"] = index[path]
    result, retained = comparison(repo, files, base, tip, binding, memo, known, scope,
                                  staged=summary["staged"], included=summary["untracked"], partial=prior,
                                  initial=record.get("initial", False))
    repo.guard_selection(paths)
    if repo.index_stamp() != prior["index"] or not repo.same_head(binding, tip):
        return None
    result["head"] = tip
    if retained:
        remember(memo, result, retained, repo, prior["index"], files)
    return result


def remember(memo: Memo, result: Payload, retained: Retained, repo: LiveRepo,
             index_stamp: IndexStamp | None, files: Changes) -> None:
    retained = retained.copy()
    # A shorter patch can bring a later new file back into the inline budget.
    paged = any(change.get("view") == "text" for change in files.values())
    if not (result["skipped"] or result["indexOnly"] or repo.gitlinks or paged):
        retained["summary"] = {key: value for key, value in result.items() if key != "model"}
        retained["index"] = index_stamp
    memo["sent"] = result["version"], retained


def _validate_base(repo: LiveRepo, base: str, tip: str, initial: bool, memo: Memo) -> None:
    if initial:
        require(base == repo.empty_tree(), "Invalid empty tree comparison.")
    elif base != tip and memo.get("ancestor") != (base, tip):
        try:
            repo.read("merge-base", "--is-ancestor", base, tip)
        except ReviewError as exc:
            raise ReviewError("History changed. Choose a different base or remove this slice and add it again.") from exc
        memo["ancestor"] = (base, tip)


def _include_staged(repo: LiveRepo, base: str, files: Changes, index: Index) -> Changes:
    # Saved files can match the base for just one of several staged edits.
    missing = index.keys() - files.keys()
    staged = diff_data.tracked(repo, base, staged=True) if missing else {}
    require(missing <= staged.keys(), "Index changed during refresh. Retrying.")
    combined = files.copy()
    for path, change in staged.items():
        if path in missing:
            combined[path] = {**change, "target": "Index"}
    # A restage may change only the index, leaving the saved patch identical.
    for path in index.keys() & combined.keys():
        combined[path] = {**combined[path], "index": index[path]}
    return combined


def scan(record: Record | SliceReference, *, detail: bool = False, memo: Memo | None = None,
         known: str | None = None, scope: str = "saved", verify: bool = False,
         page: PageRequest | None = None, changes: set[str] | None = None) -> Payload:
    """Return one worktree's summary or a versioned full-file comparison."""
    require(scope in ("saved", "staged", "unstaged"), "Unknown diff comparison.")
    if memo is None:
        memo = {}
    memo.pop("count_stamp", None)
    updated = None
    if changes and detail and known and scope != "staged" and not verify and page is None:
        updated = refresh_files(record, memo, known, scope, changes)
    if updated is not None:
        return updated
    base = record.get("baseline")
    if "baseline" in record:
        require(isinstance(base, str) and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", base),
                "Invalid starting commit.")
    initial = record.get("initial", False)
    repo, binding, tip = target(Path(record["root"]), identity=record["identity"], memo=memo,
                                expected=None if initial else base)
    require(str(repo.store) == record["store"], "Checkout changed. Refresh the worktree list.")
    counted, numstat = memo.pop("numstat", (None, None))
    if base is None:
        initial = not tip
        base = tip or repo.empty_tree()
    else:
        require(binding == record["branch"], "This worktree switched branches. Switch back to resume this slice.")
        _validate_base(repo, base, tip, initial, memo)
    index_stamp = repo.guard_paths(base, memo)
    count_only = scope == "saved" and not detail and not verify and page is None
    names, index, counts = repo.inventory(base, index_stamp, memo, scope, count_only)
    if names is None:
        return dict(state="unavailable", skipped=True,
                    reason="Cannot verify Git ignore rules for new files. Check custom excludes and config includes.")
    links = {} if scope == "staged" else repo.module_changes(index if scope == "saved" else {})
    if count_only:
        result = diff_data.summary(repo, base, binding, index, names, links, memo, counts)
        result["head"] = tip
        require(repo.index_stamp() == index_stamp, "Index changed during refresh. Retrying.")
        return result

    index_only = scope == "staged"
    if scope == "saved" and counted == base and changes == set() and detail and not verify and page is None:
        files = diff_data.open_saved(repo, base, numstat)
    else:
        files = diff_data.tracked(repo, None if scope == "unstaged" else base, staged=index_only)
    if scope == "saved":
        files, names = diff_data.reconcile_untracked(repo, files, index, names)
    files.update(links)
    for name in names:
        change = new_file(repo, name, detail=True)
        files[change["path"]] = change
    if scope == "saved":
        index_only = not files and bool(index)
        files = _include_staged(repo, base, files, index)

    result, retained = comparison(repo, files, base, tip, binding, memo, known, scope,
                                  index_only=index_only, staged=len(index),
                                  included=len(names), send=detail, page=page, initial=initial)
    if page is None:
        result["head"] = tip
    if not repo.same_head(binding, tip):
        require(repo.branch() == binding and repo.live_head() == tip, "Checkout changed during refresh. Retrying.")
    require(repo.guard_paths(base, memo) == index_stamp, "Index changed during refresh. Retrying.")
    if retained is not None:
        remember(memo, result, retained, repo, index_stamp, files)
    return result


def comparison(repo: LiveRepo, files: Changes, base: str, tip: str, binding: str, memo: Memo,
               known: str | None, scope: str, *, index_only: bool = False, staged: int = 0,
               included: int = 0, end: str | None = None, send: bool = True,
               page: PageRequest | None = None, partial: Retained | None = None,
               initial: bool = False) -> tuple[Payload, Retained | None]:
    """Share the same full-file representation for live and immutable comparisons."""
    # The unchanged context can change even when the patch stays identical.
    versions = {}
    added = removed = blocked = 0
    if partial:
        versions = {name: item.version for name, item in partial["files"].items()}
        added, removed = partial["summary"]["added"], partial["summary"]["removed"]
        for name in files:
            old = partial["files"][name]
            added -= old.added
            removed -= old.removed
    for name, change in files.items():
        source = change["objects"][0] if scope == "unstaged" and "objects" in change else base
        # Raw patch and new-file digests already cover all source bytes.
        # Avoid serializing the same potentially large text a second time.
        identity = change
        if "patch" in change or "digest" in change or "encoding" in change:
            identity = {k: v for k, v in change.items() if k not in ("hunks", "crlf", "decodedBase")}
        versions[name] = source + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
        if page is not None and versions[name] == page[0]:
            start = None if scope == "unstaged" else base
            return read_page(repo, change, page[1], start, staged=index_only, end=end), None
        plus, minus = diff_data.line_counts(change)
        added += plus
        removed += minus
        blocked += bool(change.get("blocked"))
    require(page is None, "File changed. Refresh the review.")
    if scope == "saved" and not blocked:
        # A full or incremental comparison can supply the next list count.
        memo["count_stamp"] = CountStamp(repo.root, versions, memo.get("paths"))
    digest = hashlib.sha256(b"index" if index_only else b"source")
    for name in sorted(versions):
        digest.update(versions[name].encode())
    for value in (scope, base, binding, end or ""):
        digest.update(value.encode())
    version = digest.hexdigest()
    result: Payload = dict(state="changed" if files else "clean", tip=tip[:10], count=len(versions), binding=binding,
                  added=added, removed=removed, version=version, staged=staged, indexOnly=index_only,
                  untracked=included, scope=scope, skipped=bool(blocked), blocked=blocked)

    if not send or not files or known == version:
        return result, None

    token, prior = memo.get("sent", (None, {}))
    # Bases sent on this request are already in the browser at the next
    # save. Reserve space for all patches and new files, not those bases.
    budget = repo.remaining, repo.lines_left
    model, retained = diff_data.pack(
        repo, base, files, versions, prior if token == known else {}, index_only, unstaged=scope == "unstaged")
    result["model"] = model
    model["pathPrefix"] = repo.path_prefix
    retained["budget"] = budget
    if partial:
        model["partial"] = True
        retained["files"] = {**partial["files"], **retained["files"]}
    if initial and scope != "unstaged":
        model["labels"][0] = "Empty tree"
    if end:
        model["labels"][1] = end[:10]
    return result, retained


def validate_commit_pair(record: SliceReference) -> None:
    require(all(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", record[key]) for key in ("baseline", "tip")),
            "Invalid commit ID.")


def pinned_counts(records: Mapping[str, SliceReference], memo: Memo) -> dict[str, Payload]:
    if not records:
        return {}
    first = next(iter(records.values()))
    checkout = Checkout.locate(Path(first["root"]))
    require(checkout.matches(first["identity"]) and str(checkout.store) == first["store"],
            "The original repository has been replaced.")
    for record in records.values():
        require(record["root"] == first["root"] and record["store"] == first["store"]
                and (record["identity"] == first["identity"] or checkout.matches(record["identity"])),
                "Choose comparisons in one repository.")
        validate_commit_pair(record)
    repo = LiveRepo(checkout, memo=memo)
    return diff_data.commit_summaries(repo, records)


def pinned(record: SliceReference, memo: Memo, known: str | None = None, *, detail: bool = True,
           page: PageRequest | None = None) -> Payload:
    """Read two immutable trees. Never combine a commit with current working files."""
    root = Path(record["root"])
    checkout = Checkout.locate(root)
    require(checkout.matches(record["identity"]), "The original repository has been replaced.")
    repo = LiveRepo(checkout, memo=memo)
    base, tip = record["baseline"], record["tip"]
    validate_commit_pair(record)
    if not detail:
        return diff_data.commit_summary(repo, base, tip)
    files = diff_data.tracked(repo, base, end=tip)
    result, retained = comparison(repo, files, base, tip, record["branch"], memo, known, "commit",
                                  end=tip, page=page, initial=record.get("initial", False))
    if retained is not None:
        memo["sent"] = result["version"], retained
    return result
