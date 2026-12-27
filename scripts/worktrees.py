"""Session-only worktrees, discovered through Git's reciprocal checkout pointers."""
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
import os
import re
import time
from pathlib import Path
from threading import Lock
from typing import Final, NotRequired, TypedDict, TypeAlias

from live_git import Checkout, LiveRepo, pointer
from local_git import ReviewError, local_directory

UNAVAILABLE: Final = (OSError, ValueError, ReviewError)
Titles: TypeAlias = dict[str, tuple[int, str]]
Config: TypeAlias = dict[str, object]


class Record(TypedDict):
    root: str
    store: str
    identity: list[list[int]]
    branch: NotRequired[str]
    tip: NotRequired[str | None]
    baseline: NotRequired[str]


class WorktreeRow(TypedDict):
    id: str
    group: str
    project: str
    binding: str
    created: float | None
    committed: int | None
    oid: str
    subject: str
    label: str
    location: str
    primary: bool


@dataclass(frozen=True, slots=True)
class DiscoveredTree:
    row: WorktreeRow
    record: Record
    config: Config
    alias: str | None



def digest(value: str) -> str:
    return sha256(os.fsencode(value)).hexdigest()[:32]


def worktree_id(root: str | Path, identity: list[list[int]]) -> str:
    return digest(str(root) + repr(identity))


def project_id(common: Path) -> str:
    # A repo is identified by its shared Git directory, even when the picker
    # is pointed at a linked checkout or two projects have the same name.
    return digest(os.path.normcase(common))


def siblings(common: Path) -> Iterator[Path]:
    yield common.parent
    folder = common / "worktrees"
    try:
        local_directory(folder)
        for store in sorted(folder.iterdir()):
            try:
                local_directory(store)
                dot = pointer(store / "gitdir")
                if dot.name == ".git" and Checkout.locate(dot.parent).store == store:
                    yield dot.parent
            except UNAVAILABLE:
                continue
    except UNAVAILABLE:
        return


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
    def __init__(self, roots: Iterable[Path] | Callable[[], Iterable[Path]] = ()) -> None:
        self.roots: Callable[[], Iterable[Path]] = roots if callable(roots) else lambda: roots
        self.records: dict[str, Record] = {}
        self.aliases: dict[str, str] = {}
        self.selected: set[Path] = set()
        self.inventory: tuple[float, tuple[Path, ...], list[WorktreeRow]] | None = None
        self.configs: dict[str, Config] = {}
        self.commits: Titles = {}
        self.discovery = Lock()
        self.lock = Lock()

    def include(self, root: Path) -> dict[str, str]:
        """Only the native picker supplies a path. Keep the choice in this session."""
        checkout = Checkout.locate(root)
        # Validate the Git directory without requiring an initial commit.
        LiveRepo(checkout).read("rev-parse", "--show-toplevel")
        with self.lock:
            self.selected.add(checkout.common.parent)
        return dict(group=project_id(checkout.common), project=checkout.common.parent.name)

    def locations(self) -> tuple[Path, ...]:
        return (*self.roots(), *self.selected)

    def recent(self) -> list[WorktreeRow] | None:
        # Only reuse the names when the candidate roots are unchanged. The
        # caller must also check every row's Git identity and notification.
        with self.lock:
            if self.inventory is None:
                return None
            until, locations, rows = self.inventory
            if time.monotonic() >= until or self.locations() != locations:
                return None
            return [row.copy() for row in rows]

    def projects(self, locations: Iterable[Path]) -> Iterator[Path]:
        for root in locations:
            try:
                yield Checkout.locate(root).common
            except UNAVAILABLE:
                continue

    def project_rows(self, common: Path) -> list[DiscoveredTree]:
        """All siblings share one Git worktree list and one lookup of missing subjects."""
        tips: dict[Path, str] | None = None
        config: Config = {}
        entries: list[DiscoveredTree] = []
        for root in siblings(common):
            try:
                checkout = Checkout.locate(root)
                if checkout.common != common:
                    continue
                identity = checkout.identity()
                key = worktree_id(root, identity)
                # Each instance rechecks config bytes. A linked worktree with
                # the same config can reuse the flags from the main checkout.
                config = self.configs.get(key, config).copy()
                repo = LiveRepo(checkout, memo=config)
                branch = repo.branch()
                # The worktree metadata directory is created by Git even
                # when the destination directory already existed.
                entry = checkout.store.stat()
                created = getattr(entry, "st_birthtime", entry.st_ctime if os.name == "nt" else None)
                if tips is None:
                    tips = heads(repo)
                    titles = commit_titles(repo, tips, self.commits)
                oid = tips.get(root, "")
                committed, subject = titles.get(oid, (None, ""))
            except UNAVAILABLE:
                continue
            record = Record(root=str(root), store=str(checkout.store), identity=identity)
            row = WorktreeRow(id=key, group=project_id(common), project=common.parent.name,
                       binding=branch, created=created, committed=committed,
                       oid=oid, subject=subject, label=branch or "Detached HEAD",
                       location=str(root), primary=root == common.parent)
            alternate = checkout.alternate_identity(identity)
            alias = worktree_id(root, alternate) if alternate and alternate != identity else None
            entries.append(DiscoveredTree(row, record, config, alias))
        return entries

    def public(self) -> list[WorktreeRow]:
        # Only discovery writes these caches. Keep the previous inventory
        # available to readers while independent repositories run Git.
        with self.discovery:
            with self.lock:
                locations = self.locations()
            projects = sorted(set(self.projects(locations)))
            if len(projects) > 1:
                with ThreadPoolExecutor(max_workers=3) as pool:
                    groups = list(pool.map(self.project_rows, projects))
            else:
                groups = [self.project_rows(common) for common in projects]
            rows: list[WorktreeRow] = []
            records: dict[str, Record] = {}
            configs: dict[str, Config] = {}
            aliases: dict[str, str] = {}
            for group in groups:
                for tree in group:
                    key = tree.row["id"]
                    rows.append(tree.row)
                    records[key] = tree.record
                    configs[key] = tree.config
                    if tree.alias:
                        aliases[tree.alias] = key
            with self.lock:
                self.commits = {r["oid"]: (r["committed"], r["subject"]) for r in rows if r["committed"] is not None}
                self.records, self.configs, self.aliases = records, configs, aliases
                # Recheck periodically even if a notification was lost.
                self.inventory = time.monotonic() + 15, locations, [row.copy() for row in rows]
            return rows

    def story_key(self, ref: Record) -> str:
        key = worktree_id(ref["root"], ref["identity"])
        with self.lock:
            return self.aliases.get(key, key)

    def config(self, key: str) -> Config:
        with self.lock:
            return self.configs.get(key, {}).copy()

    def get(self, key: str) -> Record | None:
        with self.lock:
            return self.records.get(key)
