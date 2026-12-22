"""Session-only worktrees, discovered through Git's reciprocal checkout pointers."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
import re
import time
from pathlib import Path
from threading import Lock

from live_git import Checkout, LiveRepo, pointer
from local_git import ReviewError, local_directory

UNAVAILABLE = (OSError, ValueError, ReviewError)


def digest(value):
    return sha256(os.fsencode(value)).hexdigest()[:32]


def worktree_id(root, identity):
    return digest(str(root) + repr(identity))


def project_id(common):
    # A repo is identified by its shared Git directory, even when the picker
    # is pointed at a linked checkout or two projects have the same name.
    return digest(os.path.normcase(common))


def siblings(common):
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


def heads(repo, *, detached_only=False):
    """Read current tips together, including detached worktrees."""
    tips = {}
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
        pass
    return tips


def commit_titles(repo, tips, cache):
    # A shared HEAD is common across fresh worktrees. Read each subject once.
    missing = sorted(set(tips.values()) - cache.keys())
    for start in range(0, len(missing), 128):
        try:
            raw = repo.read("log", "--no-walk=unsorted", "--no-show-signature", "--no-notes",
                            "-z", "--format=%H%x00%ct%x00%s", *missing[start:start+128], "--")
            parts = raw.split(b"\0")
            for oid, timestamp, subject in zip(parts[::3], parts[1::3], parts[2::3]):
                cache[oid.decode()] = (int(timestamp), subject.decode("utf8", "replace")[:512])
        except UNAVAILABLE:
            continue


class Worktrees:
    def __init__(self, roots=()):
        self.roots = roots if callable(roots) else lambda: roots
        self.records = {}
        self.aliases = {}
        self.selected = set()
        self.inventory = None
        self.configs = {}
        self.commits = {}
        self.discovery = Lock()
        self.lock = Lock()

    def include(self, root):
        """Only the native picker supplies a path. Keep the choice in this session."""
        checkout = Checkout.locate(root)
        # Validate the Git directory without requiring an initial commit.
        LiveRepo(checkout).read("rev-parse", "--show-toplevel")
        with self.lock:
            self.selected.add(checkout.common.parent)
        return dict(group=project_id(checkout.common), project=checkout.common.parent.name)

    def locations(self):
        return (*self.roots(), *self.selected)

    def recent(self):
        # Only reuse the names when the candidate roots are unchanged. The
        # caller must also check every row's Git identity and notification.
        with self.lock:
            if self.inventory is not None:
                until, locations, rows = self.inventory
                if time.monotonic() < until and self.locations() == locations:
                    return [row.copy() for row in rows]
        return None

    def projects(self, locations):
        for root in locations:
            try:
                yield Checkout.locate(root).common
            except UNAVAILABLE:
                continue

    def project_rows(self, common):
        """All siblings share one Git worktree list and one lookup of missing subjects."""
        tips = None
        config = {}
        entries = []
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
                    titles = {oid: self.commits[oid] for oid in tips.values() if oid in self.commits}
                    commit_titles(repo, tips, titles)
                oid = tips.get(root, "")
                committed, subject = titles.get(oid, (None, ""))
            except UNAVAILABLE:
                continue
            record = dict(root=str(root), store=str(checkout.store), identity=identity)
            row = dict(id=key, group=project_id(common), project=common.parent.name,
                       binding=branch, created=created, committed=committed,
                       oid=oid, subject=subject, label=branch or "Detached HEAD",
                       location=str(root), primary=root == common.parent)
            alternate = checkout.alternate_identity(identity)
            alias = worktree_id(root, alternate) if alternate and alternate != identity else None
            entries.append((row, record, config, alias))
        return entries

    def public(self):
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
            rows, records, configs, aliases = [], {}, {}, {}
            for group in groups:
                for row, record, config, alias in group:
                    rows.append(row)
                    records[row["id"]] = record
                    configs[row["id"]] = config
                    if alias:
                        aliases[alias] = row["id"]
            with self.lock:
                self.commits = {r["oid"]: (r["committed"], r["subject"]) for r in rows if r["committed"] is not None}
                self.records, self.configs, self.aliases = records, configs, aliases
                # Recheck periodically even if a notification was lost.
                self.inventory = time.monotonic() + 15, locations, [row.copy() for row in rows]
            return rows

    def story_key(self, ref):
        key = worktree_id(ref["root"], ref["identity"])
        with self.lock:
            return self.aliases.get(key, key)

    def config(self, key):
        with self.lock:
            return self.configs.get(key, {}).copy()

    def get(self, key):
        with self.lock:
            return self.records.get(key)
