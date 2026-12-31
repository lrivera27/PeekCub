"""An ordered, local index of Git references shared by the app and the story CLI."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import sys
from threading import Lock
from typing import TYPE_CHECKING, Final, Protocol, TypeAlias, TypedDict
import unicodedata

if TYPE_CHECKING:
    import sqlite3

from live_git import Checkout, LiveChecks, LiveRepo, pinned, scan
from local_watch import ChangeHint, PathInventory, count_current
from local_git import MAX_INPUT, ReviewError, local_directory
from snapshot import require
from worktrees import Record, digest, project_id, worktree_id


class ComparisonPoint(TypedDict):
    project: str
    group: str
    branch: str
    baseline: str
    tip: str | None
    initial: bool


class SliceReference(ComparisonPoint):
    root: str
    store: str
    identity: list[list[int]]


class ListedSlice(ComparisonPoint):
    id: str
    title: str
    reviewed: bool


class Story(TypedDict):
    id: str
    title: str
    slices: list[ListedSlice]


class Registration(TypedDict):
    story: str
    id: str
    added: bool


class Commit(TypedDict):
    oid: str
    subject: str


Payload: TypeAlias = dict[str, object]
Targets: TypeAlias = dict[str, SliceReference]
Saved: TypeAlias = tuple[SliceReference, str | None]
Stamp: TypeAlias = tuple[int, int]
Comparison: TypeAlias = tuple[SliceReference, SliceReference, str]
WatchEntry: TypeAlias = tuple[ChangeHint, Saved | None, Payload | None, Payload | None]


class StoryHints(Protocol):
    def __call__(self, ref: SliceReference, *, opening: bool = False, force: bool = False) -> Payload: ...


LIST_COUNTS: Final = 24
ORDERED_SLICES: Final = """SELECT slices.* FROM slices JOIN stories ON stories.id=slices.story
                    ORDER BY stories.rowid DESC, slices.position"""


def revision(db: sqlite3.Connection) -> Stamp:
    # data_version sees commits by other connections, including the CLI.
    # total_changes covers our own edits. Read both inside the transaction.
    return db.total_changes, db.execute("PRAGMA data_version").fetchone()[0]


def public_slice(row: sqlite3.Row, ref: SliceReference) -> ListedSlice:
    return ListedSlice(project=ref["project"], group=ref["group"], branch=ref["branch"], baseline=ref["baseline"],
                       tip=ref["tip"], initial=ref["initial"], id=row["id"], title=row["title"],
                       reviewed=bool(row["reviewed"]))


def count_targets(db: sqlite3.Connection) -> Targets:
    targets: Targets = {}
    for row in db.execute(ORDERED_SLICES):
        ref: SliceReference = json.loads(row["source"])
        if ref["tip"] or not row["reviewed"]:
            targets[row["id"]] = ref
        if len(targets) == LIST_COUNTS:
            break
    return targets


def label(value: object) -> str:
    if not isinstance(value, str):
        raise ReviewError("Enter a name.")
    value = value.strip()
    require(1 <= len(value) <= 120 and not any(unicodedata.category(c) in ("Cc", "Cs") for c in value),
            "Use a name between 1 and 120 characters on one line.")
    return value


def checkout_at(folder: Path) -> Checkout:
    """Only the CLI takes paths. The web UI submits an existing worktree ID."""
    root = Path(os.path.abspath(folder))
    local_directory(root)
    for candidate in [root, *root.parents]:
        if os.path.lexists(candidate / ".git"):
            return Checkout.locate(candidate)
    raise ReviewError("Run in a local checkout or use --worktree with its path.")


def full_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value) is not None


def require_review(current: Mapping[str, object] | None, version: object) -> None:
    require(current and current["state"] == "changed" and not current.get("skipped")
            and current["scope"] in ("saved", "commit") and current["version"] == version,
            "The review changed or is incomplete. Refresh the slice before marking it.")


def recent_commits(checkout: Checkout, tip: str | None = None, *, memo: Payload | None = None) -> list[Commit]:
    repo = LiveRepo(checkout, memo=memo)
    # Pinned slices can belong to a branch without a remaining worktree.
    revisions = ["HEAD"]
    if tip:
        pinned = tip + "^{commit}" if full_id(tip) else repo.resolve_commit(tip)
        revisions.extend(("--branches", pinned))
    try:
        raw = repo.read("log", "-30", "--first-parent", "--no-show-signature", "--no-notes",
                        "-z", "--format=%H%x00%s", *revisions, "--")
    except ReviewError:
        if not tip and not repo.live_head():
            return []
        raise
    parts = raw.split(b"\0")
    return [Commit(oid=oid.decode("ascii"), subject=subject.decode("utf8", "replace")[:240])
            for oid, subject in zip(parts[::2], parts[1::2])]


def saved_checkout(ref: Record | SliceReference) -> Checkout:
    checkout = Checkout.locate(Path(ref["root"]))
    require(checkout.matches(ref["identity"]) and str(checkout.store) == ref["store"],
            "The original checkout has been replaced.")
    return checkout


def target_key(ref: SliceReference, automatic: bool = False) -> str:
    if ref["tip"]:
        endpoints = [ref["baseline"], ref["tip"]]
    else:
        endpoints = [ref["branch"], None if automatic else ref["baseline"]]
    return digest(json.dumps([os.path.normcase(ref["root"]), ref["identity"], *endpoints]))


def matching_slice(db: sqlite3.Connection, story: str, ref: SliceReference, key: str,
                   exclude: str = "") -> sqlite3.Row | None:
    # A live slice added without --base keeps its identity across commits.
    # An explicit base can also describe that exact same comparison.
    def find(target: str) -> sqlite3.Row | None:
        return db.execute("SELECT id, source, target_key FROM slices WHERE story=? AND target_key=? AND id<>?",
                          (story, target, exclude)).fetchone()

    def match(source: SliceReference, target: str) -> sqlite3.Row | None:
        exact = find(target)
        if exact or source["tip"]:
            return exact
        automatic = target_key(source, automatic=True)
        other = find(automatic if target != automatic else target_key(source))
        if other and json.loads(other["source"])["baseline"] == source["baseline"]:
            return other
        return None

    existing = match(ref, key)
    if existing or os.name != "nt":
        return existing
    # A different local Python may have added the same slice to this story.
    checkout = Checkout.locate(Path(ref["root"]))
    alternate = checkout.alternate_identity(ref["identity"])
    if alternate and alternate != ref["identity"]:
        alias: SliceReference = {**ref, "identity": alternate}
        automatic = key == target_key(ref, automatic=True)
        return match(alias, target_key(alias, automatic=automatic))
    return None


def endpoints(repo: LiveRepo, base: str | None, commit: str | None) -> tuple[str, str | None, str | None]:
    # The picker sends full object IDs. Ask Git to verify their types and
    # resolve HEAD in one process. Anything ambiguous uses the single-revision
    # reader, including names, tags and incomplete or missing objects.
    selected = [value for value in (base, commit) if value is not None]
    resolved: list[str] = []
    if selected and all(map(full_id, selected)):
        objects = [value + "^{commit}" for value in selected]
        raw = repo.read("rev-parse", "--revs-only", "--end-of-options", "HEAD^{commit}", *objects)
        resolved = raw.decode("ascii").splitlines()
    if resolved and resolved[1:] == selected and full_id(resolved[0]):
        return resolved[0], base, commit

    head = repo.live_head()
    start = repo.resolve_commit(base) if base is not None else None
    end = repo.resolve_commit(commit) if commit is not None else None
    return head, start, end


def _live_start(repo: LiveRepo, branch: str, head: str, start: str | None, displayed: object) -> tuple[str, bool]:
    if displayed is not None and (not isinstance(displayed, dict) or displayed.get("branch") != branch):
        raise ReviewError("The branch changed. Refresh the worktree list and choose it again.")

    # Include work committed while the picker was open, including the first commit.
    shown = displayed.get("head") if isinstance(displayed, dict) else None
    if start is None and shown:
        require(full_id(shown), "Choose a commit from the worktree.")
        start = shown
    if start is None:
        initial = not head or shown == ""
        return repo.empty_tree() if initial else head, initial

    if start != head:
        try:
            repo.read("merge-base", "--is-ancestor", start, head)
        except ReviewError as exc:
            raise ReviewError("A live slice must start at HEAD or one of its ancestors.") from exc
    return start, False


def _commit_title(repo: LiveRepo, end: str) -> str:
    subject = repo.read("log", "-1", "--no-notes", "--no-show-signature", "--format=%s", end, "--")
    return subject.decode("utf8", "replace").strip() or end[:10]


def reference(checkout: Checkout, commit: str | None = None, base: str | None = None,
              displayed: object = None, *, memo: Payload | None = None,
              need_title: bool = True) -> tuple[SliceReference, str, str]:
    """Resolve moving names once. Live slices retain their starting point across commits."""
    repo = LiveRepo(checkout, memo=memo)
    folder = checkout.common.parent
    branch = repo.branch()
    head, start, end = endpoints(repo, base, commit)
    if end is not None:
        start, initial = (start, False) if start else repo.comparison_base(end)
        default = _commit_title(repo, end) if need_title else end[:10]
        # A pinned comparison survives removal of a temporary linked worktree.
        checkout = Checkout.locate(folder)
        require(start != end, "Choose different commits for the start and end.")
    else:
        start, initial = _live_start(repo, branch, head, start, displayed)
        default = branch or checkout.root.name

    if not repo.same_head(branch, head):
        require(repo.live_head() == head and repo.branch() == branch, "Worktree changed while saving. Try again.")
    identity = checkout.identity()
    item = SliceReference(root=str(checkout.root), store=str(checkout.store), identity=identity, branch=branch,
                          baseline=start, tip=end, initial=initial, project=folder.name, group=project_id(checkout.common))
    return item, target_key(item, automatic=base is None), " ".join(default.split())[:120]


class StoryStore:
    """One atomic transaction per edit. Separate CLI and app processes can safely share the file."""

    def __init__(self, path: Path | None = None, *, config: Callable[[str], Payload] | None = None) -> None:
        self.path = path
        self.config = config
        self.lock = Lock()
        self.db: sqlite3.Connection | None = None
        self.revision: Stamp | None = None
        self.version = ""
        self.targets: Targets | None = {}
        self.live_count_cache: tuple[Stamp, int] | None = None

    @contextmanager
    def transaction(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            import sqlite3
        except ImportError as exc:
            raise ReviewError("Stories needs Python's standard sqlite3 module. Worktree review is still available.") from exc
        with self.lock:
            try:
                if self.db is None and self.path is not None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                if self.db is None:
                    db = sqlite3.connect(self.path or ":memory:", timeout=4, check_same_thread=False)
                    db.row_factory = sqlite3.Row
                    try:
                        db.executescript("""
                            PRAGMA foreign_keys=ON;
                            PRAGMA trusted_schema=OFF;
                            CREATE TABLE IF NOT EXISTS stories (
                                id TEXT PRIMARY KEY, title TEXT NOT NULL, name_key TEXT UNIQUE NOT NULL
                            );
                            CREATE TABLE IF NOT EXISTS slices (
                                id TEXT PRIMARY KEY, story TEXT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
                                position INTEGER NOT NULL, title TEXT NOT NULL, source TEXT NOT NULL,
                                target_key TEXT NOT NULL, reviewed TEXT, UNIQUE(story, target_key)
                            );
                        """)
                    except Exception:
                        db.close()
                        raise
                    self.db = db
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield self.db
            except (OSError, sqlite3.Error) as exc:
                raise ReviewError("Could not access the local Stories database. Check permissions and try again.") from exc

    def close(self) -> None:
        with self.lock:
            if self.db is not None:
                self.db.close()
                self.db = None
                self.revision = None
                self.version = ""
                self.targets = {}
                self.live_count_cache = None

    def live_count(self) -> int:
        """Count saved live registrations without resolving any checkout."""
        if self.db is None and (self.path is None or not self.path.exists()):
            return 0
        with self.transaction() as db:
            stamp = revision(db)
            if self.live_count_cache is None or self.live_count_cache[0] != stamp:
                count = sum(json.loads(row["source"])["tip"] is None
                            for row in db.execute("SELECT source FROM slices"))
                self.live_count_cache = stamp, count
            return self.live_count_cache[1]

    def list(self) -> list[Story]:
        return self.index()[0] or []

    def index(self, known: str = "") -> tuple[list[Story] | None, Targets, str]:
        """Read public rows and the targets for the first screen in one snapshot."""
        if self.path is not None and not self.path.exists() and self.db is None:
            return [], {}, ""
        targets: Targets = {}
        with self.transaction() as db:
            stamp = revision(db)
            if stamp == self.revision and known == self.version:
                self.targets = count_targets(db) if self.targets is None else self.targets
                return None, self.targets, self.version
            groups = {row["id"]: Story(id=row["id"], title=row["title"], slices=[])
                      for row in db.execute("SELECT * FROM stories ORDER BY rowid DESC")}
            live = 0
            for row in db.execute(ORDERED_SLICES):
                ref: SliceReference = json.loads(row["source"])
                live += ref["tip"] is None
                groups[row["story"]]["slices"].append(public_slice(row, ref))
                if len(targets) < LIST_COUNTS and (ref["tip"] or not row["reviewed"]):
                    targets[row["id"]] = ref
            if stamp != self.revision:
                self.revision = stamp
                self.version = secrets.token_hex(16)
            self.targets = targets
            self.live_count_cache = stamp, live
            return list(groups.values()), targets, self.version

    def first_pins(self) -> Targets:
        """Consider only the first screen of the newest story for read-ahead."""
        if self.db is None and (self.path is None or not self.path.exists()):
            return {}
        with self.transaction() as db:
            rows = db.execute("""SELECT id, source FROM slices
                                 WHERE story=(SELECT id FROM stories ORDER BY rowid DESC LIMIT 1)
                                 ORDER BY position LIMIT 12""")
            refs = {row["id"]: json.loads(row["source"]) for row in rows}
        return {key: ref for key, ref in refs.items() if ref["tip"]}

    def get(self, item: str) -> Saved | None:
        with self.transaction() as db:
            row = db.execute("SELECT source, reviewed FROM slices WHERE id=?", (item,)).fetchone()
            if row is not None:
                return json.loads(row["source"]), row["reviewed"]
        return None

    def registration(self, item: str) -> tuple[str, str, SliceReference]:
        with self.transaction() as db:
            row = db.execute("""SELECT stories.title, slices.title AS label, slices.source
                                FROM slices JOIN stories ON stories.id=slices.story
                                WHERE slices.id=?""", (item,)).fetchone()
            require(row, "The live slice was removed. Register the worktree again.")
            return row["title"], row["label"], json.loads(row["source"])

    def selected(self, items: object) -> Targets:
        """Resolve only the visible slice IDs. No client-supplied paths or revisions."""
        if (not isinstance(items, list) or not 1 <= len(items) <= LIST_COUNTS or
                not all(isinstance(key, str) and re.fullmatch("[a-f0-9]{16}", key) for key in items)):
            raise ReviewError("Choose up to 24 slices.")
        params = ",".join("?" for _ in items)
        with self.transaction() as db:
            rows = db.execute(f"SELECT id, source FROM slices WHERE id IN ({params})", items)
            return {row["id"]: json.loads(row["source"]) for row in rows}

    def config_hint(self, checkout: Checkout) -> Payload | None:
        # LiveRepo checks the current configuration bytes before using
        # discovery's copy of the validation flags.
        if self.config:
            return self.config(worktree_id(checkout.root, checkout.identity()))
        return None

    def commits(self, item: str) -> list[Commit]:
        row = self.get(item)
        if not row:
            raise ReviewError("This slice no longer exists.")
        ref, _ = row
        checkout = saved_checkout(ref)
        return recent_commits(checkout, ref["tip"], memo=self.config_hint(checkout))

    def _story_id(self, db: sqlite3.Connection, title: str) -> str:
        existing = db.execute("SELECT id FROM stories WHERE name_key=?", (title.casefold(),)).fetchone()
        if existing:
            return existing[0]
        story = secrets.token_hex(8)
        db.execute("INSERT INTO stories VALUES (?,?,?)", (story, title, title.casefold()))
        return story

    def _resume(self, db: sqlite3.Connection, previous: sqlite3.Row, automatic: bool) -> None:
        # A matching explicit base must stay discoverable after HEAD advances.
        if not automatic:
            return
        key = target_key(json.loads(previous["source"]), automatic=True)
        if key != previous["target_key"]:
            db.execute("UPDATE slices SET target_key=? WHERE id=?", (key, previous["id"]))

    def add(self, checkout: Checkout, *, title: str | None = None, story: str | None = None,
            name: str | None = None, commit: str | None = None, base: str | None = None,
            displayed: object = None) -> Registration:
        require(all(v is None or isinstance(v, str) for v in (title, story, name, commit, base)),
                "Use text for story names, labels and revisions.")
        require(bool(title) != bool(story), "Select a story or enter a new story name.")
        if title:
            title = label(title)
        ref, key, default = reference(checkout, commit, base, displayed, memo=self.config_hint(checkout),
                                      need_title=not name)
        name = label(name or default)
        with self.transaction(True) as db:
            if title:
                story = self._story_id(db, title)
            if not story or not db.execute("SELECT 1 FROM stories WHERE id=?", (story,)).fetchone():
                raise ReviewError("Story no longer exists.")
            previous = matching_slice(db, story, ref, key)
            if previous:
                self._resume(db, previous, base is None and commit is None)
                return Registration(story=story, id=previous["id"], added=False)
            position = db.execute("SELECT COALESCE(MAX(position),0)+1 FROM slices WHERE story=?", (story,)).fetchone()[0]
            item = secrets.token_hex(8)
            db.execute("INSERT INTO slices (id,story,position,title,source,target_key) VALUES (?,?,?,?,?,?)",
                       (item, story, position, name, json.dumps(ref), key))
            return Registration(story=story, id=item, added=True)

    def prepare_comparison(self, item: str, comparison: object) -> Comparison:
        if not isinstance(comparison, dict) or comparison.keys() != {"base", "commit", "original"}:
            raise ReviewError("Choose a starting and ending revision.")
        row = self.get(item)
        if not row:
            raise ReviewError("This slice no longer exists.")
        previous, _ = row
        require(comparison["original"] == [previous["baseline"], previous["tip"]],
                "This comparison changed. Reopen the slice and try again.")
        base, commit = comparison["base"], comparison["commit"]
        if previous["tip"]:
            require(isinstance(commit, str), "Choose an ending commit for this pinned slice.")
        else:
            require(commit is None and isinstance(base, str), "Choose a starting commit for this live slice.")
        checkout = saved_checkout(previous)
        updated, key, _ = reference(checkout, commit, base, displayed={"branch": previous["branch"]},
                                    memo=self.config_hint(checkout), need_title=False)
        if updated["identity"] != previous["identity"]:
            require(checkout.alternate_identity(updated["identity"]) == previous["identity"],
                    "The original checkout has been replaced.")
            # Keep the stored ID format and automatic tracking key across Python upgrades.
            updated["identity"] = previous["identity"]
            key = target_key(updated)
        # The branch recorded when pinning may be different from the main checkout's branch.
        updated["branch"] = previous["branch"]
        return previous, updated, key

    def save_comparison(self, db: sqlite3.Connection, item: str, comparison: Comparison) -> None:
        previous, updated, key = comparison
        current = db.execute("SELECT story, source, target_key FROM slices WHERE id=?", (item,)).fetchone()
        require(current and json.loads(current["source"]) == previous,
                "This comparison changed. Reopen the slice and try again.")
        if updated == previous:
            return
        if not updated["tip"] and current["target_key"] == target_key(previous, automatic=True):
            key = current["target_key"]
        duplicate = matching_slice(db, current["story"], updated, key, exclude=item)
        require(not duplicate, "This story already contains that comparison.")
        db.execute("UPDATE slices SET source=?, target_key=?, reviewed=NULL WHERE id=?",
                   (json.dumps(updated), key, item))

    def _owner(self, db: sqlite3.Connection, action: str, item: str) -> str | None:
        if action == "rename-story":
            return item
        row = db.execute("SELECT story FROM slices WHERE id=?", (item,)).fetchone()
        return row["story"] if row else None

    def edit(self, action: str, item: str, value: object = None, *, known: str = "",
             reviewed_source: SliceReference | None = None) -> Payload | None:
        require(isinstance(item, str) and re.fullmatch("[a-f0-9]{16}", item), "Choose an existing story or slice.")
        # Resolve Git names outside the write transaction. Check the saved source
        # again before committing the comparison, name and order together.
        comparison = None
        if action == "edit-slice" and (not isinstance(value, dict) or not value
                                       or value.keys() - {"title", "position", "comparison"}):
            raise ReviewError("Choose a slice name, position or comparison.")
        if action == "edit-slice" and isinstance(value, dict) and "comparison" in value:
            comparison = self.prepare_comparison(item, value["comparison"])
        with self.transaction(True) as db:
            # Another window can change the endpoints while Git is checking the review.
            if reviewed_source is not None:
                current = db.execute("SELECT source FROM slices WHERE id=?", (item,)).fetchone()
                require(current and json.loads(current["source"]) == reviewed_source,
                        "This comparison changed. Reopen the slice and try again.")
            # Only a browser with this exact pre-edit index can replace just
            # one story. A concurrent edit or a changed story list needs all rows.
            owner = None
            if known and known == self.version and action != "delete-story" and revision(db) == self.revision:
                owner = self._owner(db, action, item)
            self.apply_edit(db, action, item, value, comparison)
            if not owner:
                return
            one_slice = action == "edit-slice" and isinstance(value, dict) and "position" not in value
            if action in ("rename", "review") or one_slice:
                row = db.execute("SELECT * FROM slices WHERE id=?", (item,)).fetchone()
                update: Payload = dict(slice=public_slice(row, json.loads(row["source"])))
            else:
                title = db.execute("SELECT title FROM stories WHERE id=?", (owner,)).fetchone()["title"]
                rows = db.execute("SELECT * FROM slices WHERE story=? ORDER BY position", (owner,))
                slices = [public_slice(row, json.loads(row["source"])) for row in rows]
                update = dict(story=dict(id=owner, title=title, slices=slices))
            stamp = revision(db)

        # Publish the new token only after the write commits. If a different
        # request already advanced the index, return the latest complete list.
        with self.lock:
            if known != self.version:
                return
            self.version = secrets.token_hex(16)
            self.revision = stamp
            self.targets = None
            return dict(update, version=self.version)

    def _check_deletion(self, db: sqlite3.Connection, item: str, value: object) -> None:
        if value is None:
            return
        # Another session can register a slice while confirmation is open.
        story = db.execute("""SELECT title, (SELECT COUNT(*) FROM slices WHERE story=stories.id) AS count
                              FROM stories WHERE id=?""", (item,)).fetchone()
        require(story and value == dict(story), "This story changed. Close this dialog and check the updated list.")

    def _move(self, db: sqlite3.Connection, item: str, position: object) -> None:
        ids = [r[0] for r in db.execute(
            "SELECT id FROM slices WHERE story=(SELECT story FROM slices WHERE id=?) ORDER BY position", (item,))]
        if item not in ids or type(position) is not int or not 1 <= position <= len(ids):
            raise ReviewError("Choose a valid slice position.")
        ids.remove(item)
        ids.insert(position - 1, item)
        db.executemany("UPDATE slices SET position=? WHERE id=?", enumerate(ids, 1))

    def _edit_slice(self, db: sqlite3.Connection, item: str, fields: Payload, comparison: Comparison | None) -> None:
        if comparison:
            self.save_comparison(db, item, comparison)
        if "title" in fields:
            result = db.execute("UPDATE slices SET title=? WHERE id=?", (label(fields["title"]), item))
            require(result.rowcount, "This slice no longer exists.")
        if "position" in fields:
            self._move(db, item, fields["position"])

    def apply_edit(self, db: sqlite3.Connection, action: str, item: str, value: object,
                   comparison: Comparison | None) -> None:
        if action == "move":
            return self._move(db, item, value)
        if action == "edit-slice" and isinstance(value, dict):
            return self._edit_slice(db, item, value, comparison)

        if action == "rename-story":
            title = label(value)
            require(not db.execute("SELECT 1 FROM stories WHERE id<>? AND name_key=?",
                                   (item, title.casefold())).fetchone(), "That story name is in use.")
            result = db.execute("UPDATE stories SET title=?,name_key=? WHERE id=?", (title, title.casefold(), item))
        elif action == "delete-story":
            self._check_deletion(db, item, value)
            result = db.execute("DELETE FROM stories WHERE id=?", (item,))
        elif action == "rename":
            result = db.execute("UPDATE slices SET title=? WHERE id=?", (label(value), item))
        elif action == "remove":
            result = db.execute("DELETE FROM slices WHERE id=?", (item,))
        elif action == "review":
            require(value is None or isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value),
                    "Review a diff before marking this slice.")
            result = db.execute("UPDATE slices SET reviewed=? WHERE id=?", (value, item))
        else:
            raise ReviewError("Unknown story action.")
        require(result.rowcount, "This story or slice no longer exists.")

    def clear_stale_review(self, item: str, version: str) -> None:
        with self.transaction(True) as db:
            db.execute("UPDATE slices SET reviewed=NULL WHERE id=? AND reviewed=?", (item, version))


class StoryReader:
    """Only keep invalidation hints for the currently open slice, never source."""
    def __init__(self, store: StoryStore, notifications: ThreadPoolExecutor, checks: LiveChecks,
                 hints: Callable[[str, SliceReference], Payload]) -> None:
        self.store = store
        self.notifications = notifications
        self.checks = checks
        self.hints = hints
        self.lock = Lock()
        self.item: str | None = None
        self.source: SliceReference | None = None
        self.watch: ChangeHint | None = None
        self.summary: Payload | None = None
        self.memo: Payload = {}

    def close(self) -> None:
        if self.watch:
            self.watch.close()
        self.item = self.source = self.watch = self.summary = None
        self.memo = {}

    def _select(self, item: str, ref: SliceReference) -> None:
        self.close()
        if not ref["tip"]:
            self.watch = self.notifications.submit(ChangeHint, ref, worktree=True).result()
        self.memo = self.hints(item, ref)
        self.item = item
        self.source = ref

    def _read(self, ref: SliceReference, memo: Payload, known: str | None, scope: str, force: bool,
              changes: set[str] | None, delta: set[str] | None) -> Payload:
        # A quiet list watch vouched for these counts before we copied them.
        if not changes and "numstat" in memo:
            delta = set()
        try:
            result: Payload = pinned(ref, memo, known) if ref["tip"] else scan(
                ref, detail=True, memo=memo, known=known, scope=scope, changes=None if force else delta)
        except OSError as exc:
            raise ReviewError("The original checkout is unavailable. Restore the folder or remove this slice.") from exc
        with self.lock:
            if self.memo is memo and result["state"] != "unavailable":
                self.summary = {k: v for k, v in result.items() if k != "model"}
        return result

    def view(self, item: str, known: str | None = None, force: bool = False, scope: str = "saved", *,
             partial: bool = False) -> Payload | None:
        with self.lock:
            row = self.store.get(item)
            if row is None:
                self.close()
                return None
            ref, reviewed = row
            require(not ref["tip"] or scope == "saved", "Pinned commits have no live index.")
            if item != self.item or ref != self.source:
                self._select(item, ref)
            elif self.summary is None:
                # A failed or still-running read cannot lend hints to its successor.
                self.memo = {}
            cached = self.summary
            changes: set[str] | None = set()
            if self.watch:
                active = known if partial and not force else None
                changes = self.notifications.submit(self.checks.poll, self.watch, ref, cached, active, scope).result()
            memo = self.memo
            reusable = (not force and changes == set() and cached and cached["scope"] == ("commit" if ref["tip"] else scope)
                        and (known == cached["version"] or cached["state"] == "clean") and count_current(memo))
            if not reusable:
                self.summary = None

        # Git never holds the selection lock. Only the latest reader may publish hints.
        if reusable and cached:
            result = cached
        else:
            delta = changes if partial and cached and cached["version"] == known else None
            result = self._read(ref, memo, known, scope, force, changes, delta)
        unavailable = result["state"] == "unavailable"
        if reviewed and (unavailable or scope == "saved" and (result["skipped"] or reviewed != result["version"])):
            self.store.clear_stale_review(item, reviewed)
            reviewed = None
        return dict(result, reviewed=bool(reviewed))


class StorySummaries:
    """Read list counts independently of the open diff. Keep only a screenful of watches."""
    capacity: int = LIST_COUNTS

    def __init__(self, store: StoryStore, notifications: ThreadPoolExecutor, hints: StoryHints,
                 live_count: Callable[[SliceReference], Payload | None]) -> None:
        self.store = store
        self.notifications = notifications
        self.hints = hints
        self.live_count = live_count
        self.lock = Lock()
        self.recent: OrderedDict[str, WatchEntry] = OrderedDict()

    def close(self) -> None:
        with self.lock:
            for watch, _, _, _ in self.recent.values():
                watch.close()
            self.recent.clear()

    def retain(self, memo: Payload) -> Payload:
        # Split one input budget among the live slices. Keep validated flags,
        # small path inventories and counts, never patches or file contents.
        result = {key: memo[key] for key in ("config", "excludes", "autocrlf", "filters", "count_stamp") if key in memo}
        budget = MAX_INPUT // self.capacity
        counts = memo.get("numstat")
        if isinstance(counts, tuple) and len(counts[1]) <= budget:
            result["numstat"] = counts
            budget -= len(counts[1])
        paths = memo.get("paths")
        if isinstance(paths, PathInventory) and not paths.gitlinks and self._fits(paths.paths, budget):
            result["paths"] = paths
        index = memo.get("index")
        if isinstance(index, tuple) and not index[2]:
            result["index"] = index
        return result

    def _fits(self, names: list[str], budget: int) -> bool:
        return sys.getsizeof(names) + sum(map(sys.getsizeof, names)) <= budget

    def open_hints(self, item: str, ref: SliceReference) -> Payload:
        """Reuse counts from either list. The patch reader checks every path and hunk."""
        hints = self.hints(ref, opening=True)
        if ref["tip"] or "numstat" in hints:
            return hints
        with self.lock:
            entry = self.recent.get(item)
            if not entry:
                return hints
            watch, saved, _, retained = entry
            if not retained or not saved or saved[0] != ref:
                return hints
            if "paths" not in hints:
                hints = retained.copy()
                hints.pop("numstat", None)
            if "numstat" in retained and watch.unchanged():
                return {**hints, "numstat": retained["numstat"]}
        return hints

    def cached(self, item: str, ref: SliceReference) -> Payload | None:
        """Return a verified unreviewed count on the next list poll without another request."""
        with self.lock:
            entry = self.recent.get(item)
            if not entry:
                return None
            watch, saved, summary, retained = entry
            if not summary or saved != (ref, None):
                return None
        checkout = saved_checkout(ref)
        if not count_current(retained, checkout):
            return None
        # Checkout validation can overlap a save, eviction or another read.
        # Check the live notification and the exact entry just before reuse.
        with self.lock:
            if self.recent.get(item) is entry and watch.unchanged():
                return summary
        return None

    def _candidate(self, item: str, row: Saved) -> WatchEntry | None:
        with self.lock:
            candidate = self.recent.get(item)
        if not candidate:
            return None
        _, saved, summary, retained = candidate
        if not summary or saved != row or not count_current(retained):
            return None
        return candidate

    def _start_watch(self, item: str, ref: SliceReference) -> None:
        if len(self.recent) >= self.capacity:
            _, (old, _, _, _) = self.recent.popitem(last=False)
            old.close()
        fresh = self.notifications.submit(ChangeHint, ref).result()
        self.recent[item] = fresh, None, None, None

    def read(self, item: str, force: bool = False) -> Payload | None:
        row = self.store.get(item)
        if not row:
            return None
        ref, reviewed = row
        if ref["tip"]:
            return pinned(ref, self.hints(ref), detail=False)
        # When Stories opened during discovery, the worktree may have
        # finished its count while this row waited for a reader.
        ready = self.live_count(ref) if not force and not reviewed else None
        if ready:
            return dict(ready, reviewed=False)

        # Check slow metadata outside the lock, then confirm the exact entry.
        candidate = None if force else self._candidate(item, row)
        with self.lock:
            if item not in self.recent:
                self._start_watch(item, ref)
            self.recent.move_to_end(item)
            watch, saved, summary, retained = self.recent[item]
            dirty = self.notifications.submit(watch.changed).result()
            if not dirty and self.recent[item] is candidate:
                return summary
            # Only publish if a newer read or eviction hasn't replaced this entry.
            reading = watch, None, None, None
            self.recent[item] = reading

        # Git runs outside the watch lock. A reviewed slice still needs its
        # patch fingerprint because an edit can preserve all the line counts.
        memo = self.hints(ref, force=force)
        if not force and retained and saved and saved[0] == ref and "paths" not in memo:
            # A save invalidates totals. The path and empty-index hints have
            # independent base, index and expiry checks in LiveRepo.
            memo = retained.copy()
            memo.pop("numstat", None)
        data = scan(ref, verify=bool(reviewed), memo=memo)
        unavailable = data["state"] == "unavailable"
        if reviewed and (unavailable or data["skipped"] or data["version"] != reviewed):
            self.store.clear_stale_review(item, reviewed)
            reviewed = None
        if unavailable:
            return dict(data, reviewed=False)
        summary = {key: data[key] for key in ("state", "count", "added", "removed", "skipped", "blocked")}
        summary["reviewed"] = bool(reviewed)
        retained = self.retain(memo)
        with self.lock:
            if self.recent.get(item) is reading:
                self.recent[item] = watch, (ref, reviewed), summary, retained
        return summary
