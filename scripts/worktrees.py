"""Combine saved and discovered repositories. Validate each session’s checkout registrations."""
from _thread import LockType
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from hashlib import sha256
import os
import re
import stat
import time
from pathlib import Path
from threading import Lock
from typing import Final, NotRequired, TypedDict, TypeAlias

from live_git import Checkout, LiveRepo, Memo, pointer
from local_git import ReviewError, link, local_directory
from review.repository_order import Favorite, RepositoryOrder, VisibleOrder, order_change
from review.repository_store import RepositoryStore

UNAVAILABLE: Final = (OSError, ValueError, ReviewError)
INVENTORY_SECONDS: Final = 15
Titles: TypeAlias = dict[str, tuple[int, str]]
Config: TypeAlias = dict[str, object]


class CheckoutIdentity(TypedDict):
    root: str
    identity: list[list[int]]


class Record(CheckoutIdentity):
    store: str
    branch: NotRequired[str]
    tip: NotRequired[str | None]
    baseline: NotRequired[str]


class RepositoryRow(TypedDict):
    group: str
    project: str
    location: str


class WorktreeRow(RepositoryRow):
    id: str
    binding: str
    created: float | None
    committed: int | None
    oid: str
    subject: str
    label: str
    primary: bool
    stale: NotRequired[bool]
    summary: NotRequired[dict[str, object]]


@dataclass(frozen=True, slots=True)
class DiscoveredTree:
    row: WorktreeRow
    record: Record
    config: Memo
    alias: str | None


@dataclass(slots=True)
class Project:
    common: Path
    discovery: LockType = field(default_factory=Lock)
    trees: list[DiscoveredTree] = field(default_factory=list)
    until: float = 0

    def description(self) -> RepositoryRow:
        return repository_row(self.common)

    def rows(self) -> list[WorktreeRow]:
        return [tree.row.copy() for tree in self.trees]

    def current(self) -> bool:
        if not self.trees or time.monotonic() >= self.until:
            return False
        # The new checkout may be outside all watched roots. Do not wait for
        # a source change, and retry a half-created entry on the next poll.
        known = {Path(tree.record["store"]) for tree in self.trees if not tree.row["primary"]}
        return known == set(worktree_stores(self.common))


def digest(value: str) -> str:
    return sha256(os.fsencode(value)).hexdigest()[:32]


def worktree_id(root: str | Path, identity: list[list[int]]) -> str:
    return digest(str(root) + repr(identity))


def project_id(common: Path) -> str:
    # A repo is identified by its shared Git directory, even when the picker
    # is pointed at a linked checkout or two projects have the same name.
    return digest(os.path.normcase(common))


def repository_row(common: Path) -> RepositoryRow:
    root = common.parent
    return RepositoryRow(group=project_id(common), project=root.name, location=str(root))


def children(parent: Path, *, checkouts: bool = False) -> Iterator[Path]:
    try:
        local_directory(parent)
        with os.scandir(parent) as entries:
            for entry in entries:
                try:
                    # Skip ordinary project folders before running the full
                    # checkout checks on every ancestor of every candidate.
                    if not entry.is_dir(follow_symlinks=False) or link(entry.stat(follow_symlinks=False)):
                        continue
                    folder = Path(entry.path)
                    if checkouts and not os.path.lexists(folder / ".git"):
                        continue
                    yield folder
                except OSError:
                    continue
    except (OSError, ReviewError):
        return


def check_layout(common: Path) -> None:
    """Check the local Git layout without starting Git or loading any history."""
    head = (common / "HEAD").lstat()
    if link(head) or not stat.S_ISREG(head.st_mode):
        raise ReviewError("Choose the root folder of a Git repository or worktree.")
    local_directory(common / "objects")
    local_directory(common / "refs")


def catalog_checkout(root: Path) -> Checkout:
    checkout = Checkout.locate(root)
    check_layout(checkout.common)
    return checkout


def worktree_stores(common: Path) -> Iterator[Path]:
    folder = common / "worktrees"
    try:
        local_directory(folder)
        yield from sorted(folder.iterdir())
    except UNAVAILABLE:
        return


def siblings(common: Path) -> Iterator[Checkout]:
    try:
        yield Checkout.locate(common.parent)
    except UNAVAILABLE:
        pass
    for store in worktree_stores(common):
        try:
            local_directory(store)
            dot = pointer(store / "gitdir")
            if dot.name != ".git":
                continue
            checkout = Checkout.locate(dot.parent)
            if checkout.store == store:
                yield checkout
        except UNAVAILABLE:
            continue


def heads(repo: LiveRepo, *, detached_only: bool = False) -> dict[Path, str]:
    """Read current tips together, including detached worktrees."""
    tips: dict[Path, str] = {}
    try:
        data = repo.read("worktree", "list", "--porcelain", "-z")
        for entry in data.split(b"\0\0"):
            fields = entry.split(b"\0")
            if len(fields) < 2 or not fields[0].startswith(b"worktree "):
                continue
            if detached_only and b"detached" not in fields:
                continue
            oid = fields[1].removeprefix(b"HEAD ")
            if re.fullmatch(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?", oid) and oid.strip(b"0"):
                tips[Path(os.fsdecode(fields[0][9:]))] = oid.decode()
    except UNAVAILABLE:
        if detached_only:
            raise ReviewError("Cannot read detached worktree history.")
    return tips


def commit_titles(repo: LiveRepo, tips: Mapping[Path, str], cache: Titles) -> Titles:
    # A shared HEAD is common across fresh worktrees. Read each subject once.
    titles = {oid: cache[oid] for oid in tips.values() if oid in cache}
    missing = sorted(set(tips.values()) - titles.keys())
    for start in range(0, len(missing), 128):
        try:
            raw = repo.read("log", "--no-walk=unsorted", "--no-show-signature", "--no-notes",
                            "-z", "--format=%H%x00%ct%x00%s", *missing[start:start+128], "--")
            parts = raw.split(b"\0")
            for oid, timestamp, subject in zip(parts[::3], parts[1::3], parts[2::3]):
                titles[oid.decode()] = (int(timestamp), subject.decode("utf8", "replace")[:512])
        except UNAVAILABLE:
            continue
    return titles


class Worktrees:
    def __init__(self, roots: Iterable[Path] | Callable[[], Iterable[Path]] = (), *,
                 store: RepositoryStore | None = None, restore: bool = True) -> None:
        self.roots: Callable[[], Iterable[Path]] = roots if isinstance(roots, Callable) else lambda: roots
        self.store = store or RepositoryStore(None)
        self.restore = restore
        self.selected: set[Path] = set()
        self.layout = RepositoryOrder()
        self.warning = ""
        self.projects: dict[str, Project] = {}
        self.entries: dict[str, DiscoveredTree] = {}
        self.aliases: dict[str, str] = {}
        self.locations: tuple[Path, ...] = ()
        self.discovery = Lock()
        self.lock = Lock()

    def include(self, root: Path) -> RepositoryRow:
        """Only a native folder choice can register a new repository."""
        checkout = catalog_checkout(root)
        # Validate the Git directory without requiring an initial commit.
        LiveRepo(checkout).read("rev-parse", "--show-toplevel")
        return self.remember([checkout])[0]

    def remember(self, checkouts: list[Checkout]) -> list[RepositoryRow]:
        # A linked checkout can disappear after a merge. Its primary root stays useful.
        projects = {project_id(checkout.common): checkout.common.parent for checkout in checkouts}
        with self.discovery:
            self.store.add(projects)
            self.selected.update(projects.values())
            with self.lock:
                return [self.projects.setdefault(group, Project(root / ".git")).description()
                        for group, root in projects.items()]

    def saved(self) -> list[RepositoryRow]:
        return [repository_row(root / ".git") for root in sorted(self.store.read().values())]

    def saved_groups(self) -> list[str]:
        with self.discovery:
            return [project_id(root / ".git") for root in self.selected]

    def arrange(self, data: object) -> VisibleOrder:
        change = order_change(data)
        groups = {change.group} if isinstance(change, Favorite) else set(change.groups)
        with self.discovery:
            with self.lock:
                registered = set(self.projects)
            if not groups <= registered:
                raise ReviewError("Choose repositories from the current list.")
            self.layout = self.store.arrange(change)
            return self.layout.visible(registered)

    def forget(self, groups: list[str]) -> None:
        with self.discovery:
            self.store.forget(groups)
            self.selected = {root for root in self.selected if project_id(root / ".git") not in groups}
            self.layout = self.layout.without(set(groups))

    def repositories(self) -> list[RepositoryRow]:
        """Only identify local repositories here. Opening one pays for its Git reads."""
        with self.discovery:
            locations = self._locations()
            found = sorted(self._common_directories(locations))
            with self.lock:
                projects = {project_id(path): path for path in found}
                for group in self.projects.keys() - projects.keys():
                    self._forget(self.projects.pop(group))
                self.locations = locations
                return [self.projects.setdefault(key, Project(path)).description() for key, path in projects.items()]

    def _locations(self) -> tuple[Path, ...]:
        try:
            snapshot = self.store.snapshot()
            self.layout = snapshot.layout
            if self.restore:
                self.selected = set(snapshot.folders.values())
            self.warning = ""
        except ReviewError as exc:
            # Keep the last known folders and let automatic discovery continue.
            self.warning = str(exc)
        return tuple(dict.fromkeys((*self.roots(), *sorted(self.selected))))

    def _common_directories(self, locations: Iterable[Path]) -> Iterator[Path]:
        seen: set[Path] = set()
        for root in locations:
            try:
                common = Checkout.locate(root).common
                if common in seen:
                    continue
                check_layout(common)
                seen.add(common)
                yield common
            except UNAVAILABLE:
                continue

    def contains(self, group: str) -> bool:
        with self.lock:
            return group in self.projects

    def registered_ids(self, group: str) -> list[str]:
        with self.lock:
            project = self.projects.get(group)
            if project is None:
                return []
            return [tree.row["id"] for tree in project.trees]

    def recent(self, group: str | None = None) -> list[WorktreeRow] | None:
        # A repository visit never walks the discovery roots again. The
        # caller still checks notifications before reusing a saved count.
        if group is None and not self._same_locations():
            return None
        with self.lock:
            if group is not None and group not in self.projects:
                return None
            projects = self.projects.copy() if group is None else {group: self.projects[group]}
        if not projects or any(not project.current() for project in projects.values()):
            return None
        with self.lock:
            if any(self.projects.get(key) is not project for key, project in projects.items()):
                return None
            return [row for project in projects.values() for row in project.rows()]

    def _same_locations(self) -> bool:
        with self.discovery:
            return self.locations == self._locations()

    def public(self) -> list[WorktreeRow]:
        """Keep the original full-inventory route available to existing clients."""
        repositories = self.repositories()
        groups = [repo["group"] for repo in repositories]
        if len(groups) <= 1:
            return [row for group in groups for row in self._refresh(group, True)]
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = pool.map(self._refresh, groups, [True] * len(groups))
            return [row for rows in results for row in rows]

    def in_project(self, group: str) -> list[WorktreeRow]:
        return self._refresh(group, False)

    def _refresh(self, group: str, include_titles: bool) -> list[WorktreeRow]:
        with self.lock:
            project = self.projects.get(group)
        if project is None:
            return []
        # Independent projects may load concurrently. Leave the last verified
        # registrations available to other windows during the Git read.
        with project.discovery:
            trees = self._project_rows(project, include_titles)
            with self.lock:
                if self.projects.get(group) is not project:
                    return []
                self._forget(project)
                for tree in trees:
                    key = tree.row["id"]
                    self.entries[key] = tree
                    if tree.alias:
                        self.aliases[tree.alias] = key
                project.trees = trees
                project.until = time.monotonic() + INVENTORY_SECONDS
                return project.rows()

    def _forget(self, project: Project) -> None:
        for tree in project.trees:
            self.entries.pop(tree.row["id"], None)
            if tree.alias:
                self.aliases.pop(tree.alias, None)

    def _project_rows(self, project: Project, include_titles: bool) -> list[DiscoveredTree]:
        """All siblings share one Git worktree list and one cache of immutable subjects."""
        common = project.common
        tips: dict[Path, str] | None = None
        config: Memo = {}
        entries: list[DiscoveredTree] = []
        with self.lock:
            previous = {tree.row["id"]: tree for tree in project.trees}
            titles = self._known_titles(project)
        for checkout in siblings(common):
            try:
                if checkout.common != common:
                    continue
                root = checkout.root
                identity = checkout.identity()
                key = worktree_id(root, identity)
                # Each instance rechecks config bytes. A linked worktree with
                # the same config can reuse the flags from the main checkout.
                known = previous.get(key)
                config = (known.config if known else config).copy()
                repo = LiveRepo(checkout, memo=config)
                branch = repo.branch()
                entry = checkout.store.stat()
                created = getattr(entry, "st_birthtime", entry.st_ctime if os.name == "nt" else None)
                if tips is None:
                    tips = heads(repo)
                    titles = commit_titles(repo, tips, titles) if include_titles else titles
                oid = tips.get(root, "")
                committed, subject = titles.get(oid, (None, ""))
            except UNAVAILABLE:
                continue
            record = Record(root=str(root), store=str(checkout.store), identity=identity)
            row = WorktreeRow(id=key, group=project_id(common), project=common.parent.name,
                              binding=branch, created=created, committed=committed,
                              oid=oid, subject=subject, label=branch or "Detached HEAD",
                              location=str(root), primary=root == common.parent)
            # The key includes all three directory identities. A replacement
            # must verify its alternate Windows identifiers again.
            alias = known.alias if known else self._alias(checkout, identity)
            entries.append(DiscoveredTree(row, record, config, alias))
        return entries

    def _alias(self, checkout: Checkout, identity: list[list[int]]) -> str | None:
        alternate = checkout.alternate_identity(identity)
        if not alternate or alternate == identity:
            return None
        return worktree_id(checkout.root, alternate)

    def _known_titles(self, project: Project) -> Titles:
        return {row["oid"]: (row["committed"], row["subject"]) for row in project.rows()
                if row["committed"] is not None}

    def titles(self, group: str) -> Titles:
        """Fill visible tip labels after the browser has usable worktree IDs."""
        with self.lock:
            project = self.projects.get(group)
            if project is None or not project.trees:
                return {}
            first = project.trees[0]
            tips = {Path(tree.row["location"]): tree.row["oid"] for tree in project.trees if tree.row["oid"]}
            known = self._known_titles(project)
        if set(tips.values()) <= known.keys():
            return known
        checkout = self.checkout(first.row["id"])
        titles = commit_titles(LiveRepo(checkout, memo=first.config.copy()), tips, known)
        with self.lock:
            for tree in project.trees:
                oid = tree.row["oid"]
                if oid in titles:
                    tree.row["committed"], tree.row["subject"] = titles[oid]
        return titles

    def checkout(self, key: str) -> Checkout:
        record = self.get(key)
        if not record:
            raise ReviewError("That worktree is no longer available. Refresh the list.")
        checkout = Checkout.locate(Path(record["root"]))
        if checkout.identity() != record["identity"] or str(checkout.store) != record["store"]:
            raise ReviewError("Worktree replaced. Refresh the list.")
        return checkout

    def story_key(self, ref: CheckoutIdentity) -> str:
        key = worktree_id(ref["root"], ref["identity"])
        with self.lock:
            return self.aliases.get(key, key)

    def config(self, key: str) -> Config:
        with self.lock:
            tree = self.entries.get(key)
            return dict(tree.config) if tree else {}

    def get(self, key: str) -> Record | None:
        with self.lock:
            tree = self.entries.get(key)
            return tree.record if tree else None
