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
from typing import Final, Literal, NotRequired, TypedDict, TypeAlias

from live_git import Checkout, LiveRepo, Memo, branch_name
from local_git import ReviewError, link, local_directory
from review.repository_order import Favorite, RepositoryOrder, VisibleOrder, order_change
from review.repository_store import RepositoryStore

UNAVAILABLE: Final = (OSError, ValueError, ReviewError)
INVENTORY_SECONDS: Final = 15
Titles: TypeAlias = dict[str, tuple[int, str]]
Config: TypeAlias = dict[str, object]
Inventory: TypeAlias = Literal["names", "tips", "titles"]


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
    unavailable: NotRequired[bool]


class CommitLabel(TypedDict):
    committed: int | None
    oid: str
    subject: str


class WorktreeRow(RepositoryRow, CommitLabel):
    id: str
    binding: str
    created: float | None
    label: str
    primary: bool
    pendingTip: NotRequired[bool]
    stale: NotRequired[bool]
    summary: NotRequired[dict[str, object]]


@dataclass(slots=True)
class DiscoveredTree:
    row: WorktreeRow
    record: Record
    config: Memo
    alias: str | None = None


@dataclass(slots=True)
class Project:
    common: Path
    discovery: LockType = field(default_factory=Lock)
    history: LockType = field(default_factory=Lock)
    trees: list[DiscoveredTree] = field(default_factory=list)
    until: float = 0

    def description(self) -> RepositoryRow:
        return repository_row(self.common)

    def rows(self) -> list[WorktreeRow]:
        return [tree.row.copy() for tree in self.trees]

    def labels(self) -> dict[str, CommitLabel]:
        labels: dict[str, CommitLabel] = {}
        for tree in self.trees:
            row = tree.row
            labels[row["id"]] = CommitLabel(oid=row["oid"], committed=row["committed"], subject=row["subject"])
        return labels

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
            yield Checkout.from_store(store)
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
        self.by_root: dict[str, DiscoveredTree] = {}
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

    def catalog(self, available: list[RepositoryRow]) -> list[RepositoryRow]:
        """Keep saved folders visible without registering an unverified checkout."""
        present = {row["group"] for row in available}
        with self.discovery:
            saved = [repository_row(root / ".git") for root in sorted(self.selected)]
        missing: list[RepositoryRow] = [{**row, "unavailable": True} for row in saved if row["group"] not in present]
        return [*available, *missing]

    def arrange(self, data: object) -> VisibleOrder:
        change = order_change(data)
        groups = {change.group} if isinstance(change, Favorite) else set(change.groups)
        with self.discovery:
            with self.lock:
                registered = set(self.projects)
            registered.update(project_id(root / ".git") for root in self.selected)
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

    def watch_directory(self, group: str) -> Path | None:
        with self.lock:
            project = self.projects.get(group)
            if project is None or not project.trees:
                return None
            return project.common.parent if project.trees[0].row["primary"] else project.common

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
            return [row for group in groups for row in self._refresh(group, "titles")]
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = pool.map(self._refresh, groups, ["titles"] * len(groups))
            return [row for rows in results for row in rows]

    def in_project(self, group: str, *, names_only: bool = False) -> list[WorktreeRow]:
        return self._refresh(group, "names" if names_only else "tips")

    def _refresh(self, group: str, inventory: Inventory) -> list[WorktreeRow]:
        with self.lock:
            project = self.projects.get(group)
        if project is None:
            return []
        # Story and graph callers need resolved commits. A slow Git process
        # in another window must not queue the interactive list behind it.
        with project.discovery if inventory == "names" else project.history:
            with self.lock:
                previous = project.trees
            trees = self._project_rows(project, inventory)
            with self.lock:
                if self.projects.get(group) is not project:
                    return []
                if inventory != "names" and project.trees is not previous:
                    # Return only still-registered IDs to the history caller.
                    # Never publish older branch names over a fresh list.
                    return [tree.row.copy() for tree in trees if tree.row["id"] in self.entries]
                self._forget(project)
                for tree in trees:
                    self.entries[tree.row["id"]] = tree
                    self.by_root[tree.record["root"]] = tree
                project.trees = trees
                project.until = time.monotonic() + INVENTORY_SECONDS
                return project.rows()

    def _forget(self, project: Project) -> None:
        for tree in project.trees:
            self.entries.pop(tree.row["id"], None)
            if self.by_root.get(tree.record["root"]) is tree:
                self.by_root.pop(tree.record["root"])

    def _project_rows(self, project: Project, inventory: Inventory) -> list[DiscoveredTree]:
        """Register real checkouts first. The interactive list defers Git to its labels request."""
        common = project.common
        group = project_id(common)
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
                branch = branch_name(checkout.store)
                entry = checkout.store.stat()
                created = getattr(entry, "st_birthtime", entry.st_ctime if os.name == "nt" else None)
                repo = None if inventory == "names" else LiveRepo(checkout, memo=config)
                if repo is not None and tips is None:
                    tips = heads(repo)
                    titles = commit_titles(repo, tips, titles) if inventory == "titles" else titles
                previous_oid = known.row["oid"] if known and known.row["binding"] == branch else ""
                oid = tips.get(root, "") if tips is not None else previous_oid
                committed, subject = titles.get(oid, (None, ""))
            except UNAVAILABLE:
                continue
            record = Record(root=str(root), store=str(checkout.store), identity=identity)
            row = WorktreeRow(id=key, group=group, project=common.parent.name,
                              binding=branch, created=created, committed=committed,
                              oid=oid, subject=subject, label=branch or "Detached HEAD",
                              location=str(root), primary=root == common.parent)
            if tips is None:
                row["pendingTip"] = True
            # The key includes all three directory identities. A replacement
            # must verify its alternate Windows identifiers again.
            alias = known.alias if known else None
            entries.append(DiscoveredTree(row, record, config, alias))
        return entries

    def _known_titles(self, project: Project) -> Titles:
        return {row["oid"]: (row["committed"], row["subject"]) for row in project.rows()
                if row["committed"] is not None}

    def titles(self, group: str) -> Titles:
        """Keep the original commit-keyed response for clients that already have tips."""
        labels = self.labels(group)
        return {item["oid"]: (item["committed"], item["subject"]) for item in labels.values()
                if item["committed"] is not None}

    def labels(self, group: str) -> dict[str, CommitLabel]:
        """Resolve tips together after the browser has usable worktree IDs."""
        with self.lock:
            project = self.projects.get(group)
            if project is None or not project.trees:
                return {}
            trees = project.trees
            first = trees[0]
            pending = any(tree.row.get("pendingTip") for tree in trees)
            tips = {Path(tree.record["root"]): tree.row["oid"] for tree in trees if tree.row["oid"]}
            known = self._known_titles(project)
            if not pending and set(tips.values()) <= known.keys():
                return project.labels()
            memo = first.config.copy()

        # Never hold a discovery lock across Git. A new checkout can appear
        # while the old labels are still being read.
        checkout = self.checkout(first.row["id"])
        repo = LiveRepo(checkout, memo=memo)
        if pending:
            tips = heads(repo)
            registered = {Path(tree.record["root"]) for tree in trees}
            tips = {root: oid for root, oid in tips.items() if root in registered}
        titles = commit_titles(repo, tips, known)
        with self.lock:
            if self.projects.get(group) is not project or project.trees is not trees:
                return {}
            for tree in trees:
                oid = tips.get(Path(tree.record["root"]), "")
                tree.row["oid"] = oid
                tree.row["committed"], tree.row["subject"] = titles.get(oid, (None, ""))
                tree.row.pop("pendingTip", None)
                # LiveRepo checks the exact config bytes before using flags.
                if not tree.config:
                    tree.config.update(memo)
            return project.labels()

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
            tree = self.by_root.get(ref["root"])
            if tree is None or key in self.entries:
                return key
            registered = tree.row["id"]
            if tree.alias is not None:
                return registered if tree.alias == key else key

        # Only a Story from a different Windows Python can need the other
        # directory ID format. A path match alone must never grant access.
        if os.name != "nt":
            return key
        try:
            checkout = self.checkout(registered)
            alternate = checkout.alternate_identity(tree.record["identity"])
        except UNAVAILABLE:
            return key
        if alternate != ref["identity"]:
            return key
        with self.lock:
            if self.entries.get(registered) is not tree:
                return key
            tree.alias = key
            return registered

    def config(self, key: str) -> Config:
        with self.lock:
            tree = self.entries.get(key)
            return dict(tree.config) if tree else {}

    def get(self, key: str) -> Record | None:
        with self.lock:
            tree = self.entries.get(key)
            return tree.record if tree else None
