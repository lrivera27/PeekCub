"""An ordered, local index of Git references shared by the app and the story CLI."""
from collections import OrderedDict
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
from threading import Lock
import unicodedata

from live_git import Checkout, LiveRepo, pinned, scan
from local_watch import ChangeHint
from local_git import ReviewError, local_directory
from snapshot import require
from worktrees import digest, project_id


def label(value):
    require(isinstance(value, str), "Enter a name.")
    value = value.strip()
    require(1 <= len(value) <= 120 and not any(unicodedata.category(c) in ("Cc", "Cs") for c in value),
            "Use a name between 1 and 120 characters on one line.")
    return value


def checkout_at(folder):
    """Only the CLI takes paths. The web UI submits an existing worktree ID."""
    root = Path(os.path.abspath(folder))
    local_directory(root)
    for candidate in [root, *root.parents]:
        if os.path.lexists(candidate / ".git"):
            return Checkout.locate(candidate)
    raise ReviewError("Run in a local checkout or use --worktree with its path.")


def recent_commits(checkout):
    repo = LiveRepo(checkout)
    raw = repo.read("log", "-30", "--first-parent", "--no-show-signature", "--no-notes",
                    "-z", "--format=%H%x00%s", "HEAD", "--")
    parts = raw.split(b"\0")
    return [dict(oid=oid.decode("ascii"), subject=subject.decode("utf8", "replace")[:240])
            for oid, subject in zip(parts[::2], parts[1::2])]


def reference(checkout, commit=None, base=None, displayed=None):
    """Resolve moving names once. Live slices retain their starting point across commits."""
    repo = LiveRepo(checkout)
    folder = checkout.common.parent
    branch = repo.branch()
    head = repo.head()
    start = repo.resolve_commit(base) if base is not None else None
    initial = False
    if commit is not None:
        end = repo.resolve_commit(commit)
        if not start:
            raw = repo.read("cat-file", "commit", end)
            parents = [line[7:] for line in raw.partition(b"\n\n")[0].splitlines() if line.startswith(b"parent ")]
            if parents:
                start = repo.resolve_commit(parents[0].decode("ascii"))
            else:
                # hash-object without -w computes Git's empty tree ID without writing it.
                start = repo.read("hash-object", "-t", "tree", "--stdin").decode("ascii").strip()
                initial = True
        subject = repo.read("log", "-1", "--no-notes", "--no-show-signature", "--format=%s", end, "--")
        default = subject.decode("utf8", "replace").strip() or end[:10]
        # A pinned comparison survives removal of a temporary linked worktree.
        checkout = Checkout.locate(folder)
        require(start != end, "Choose different commits for the start and end.")
    else:
        end = None
        if displayed is not None:
            require(isinstance(displayed, dict) and displayed.get("branch") == branch,
                    "The branch changed. Refresh the worktree list and choose it again.")
            # Include work committed while the dialog was open. Never silently
            # drop a change by advancing the base beyond the displayed HEAD.
            shown = displayed.get("head")
            if start is None and shown:
                require(isinstance(shown, str) and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", shown),
                        "Choose a commit from the worktree.")
                start = shown
        start = start or head
        default = branch or checkout.root.name
        if start != head:
            try:
                repo.read("merge-base", "--is-ancestor", start, head)
            except ReviewError as exc:
                raise ReviewError("A live slice must start at HEAD or one of its ancestors.") from exc
    require(repo.head() == head and repo.branch() == branch, "Worktree changed while adding. Try again.")
    identity = checkout.identity()
    item = dict(root=str(checkout.root), store=str(checkout.store), identity=identity, branch=branch,
                baseline=start, tip=end, initial=initial, project=folder.name, group=project_id(checkout.common))
    key = [os.path.normcase(checkout.root), identity, start, end] if end else [
        os.path.normcase(checkout.root), identity, branch, start if base else None]
    return item, digest(json.dumps(key)), " ".join(default.split())[:120]


class StoryStore:
    """One atomic transaction per edit. Separate CLI and app processes can safely share the file."""

    def __init__(self, path=None):
        self.path = path
        self.lock = Lock()
        self.db = None

    @contextmanager
    def transaction(self, write=False):
        try:
            import sqlite3
        except ImportError as exc:
            raise ReviewError("Stories needs Python's standard sqlite3 module. Worktree review is still available.") from exc
        with self.lock:
            try:
                if self.db is None:
                    if self.path is not None:
                        self.path.parent.mkdir(parents=True, exist_ok=True)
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

    def close(self):
        with self.lock:
            if self.db is not None:
                self.db.close()
                self.db = None

    def list(self):
        if self.path is not None and not self.path.exists() and self.db is None:
            return []
        with self.transaction() as db:
            groups = {row["id"]: dict(id=row["id"], title=row["title"], slices=[])
                      for row in db.execute("SELECT * FROM stories ORDER BY rowid DESC")}
            for row in db.execute("SELECT * FROM slices ORDER BY position"):
                ref = json.loads(row["source"])
                public = {key: ref[key] for key in ("project", "group", "branch", "baseline", "tip", "initial")}
                groups[row["story"]]["slices"].append(dict(public, id=row["id"], title=row["title"],
                                                          reviewed=bool(row["reviewed"])))
            return list(groups.values())

    def get(self, item):
        with self.transaction() as db:
            row = db.execute("SELECT source, reviewed FROM slices WHERE id=?", (item,)).fetchone()
            if row is not None:
                return json.loads(row["source"]), row["reviewed"]

    def add(self, checkout, *, title=None, story=None, name=None, commit=None, base=None, displayed=None):
        require(all(v is None or isinstance(v, str) for v in (title, story, name, commit, base)),
                "Use text for story names, labels and revisions.")
        require(bool(title) != bool(story), "Select a story or enter a new story name.")
        if title:
            title = label(title)
        ref, key, default = reference(checkout, commit, base, displayed)
        name = label(name or default)
        with self.transaction(True) as db:
            if title:
                existing = db.execute("SELECT id FROM stories WHERE name_key=?", (title.casefold(),)).fetchone()
                if existing:
                    story = existing[0]
                else:
                    story = secrets.token_hex(8)
                    db.execute("INSERT INTO stories VALUES (?,?,?)", (story, title, title.casefold()))
            require(db.execute("SELECT 1 FROM stories WHERE id=?", (story,)).fetchone(), "Story no longer exists.")
            previous = db.execute("SELECT id FROM slices WHERE story=? AND target_key=?", (story, key)).fetchone()
            if previous:
                return dict(story=story, id=previous[0], added=False)
            position = db.execute("SELECT COALESCE(MAX(position),0)+1 FROM slices WHERE story=?", (story,)).fetchone()[0]
            item = secrets.token_hex(8)
            db.execute("INSERT INTO slices (id,story,position,title,source,target_key) VALUES (?,?,?,?,?,?)",
                       (item, story, position, name, json.dumps(ref), key))
            return dict(story=story, id=item, added=True)

    def edit(self, action, item, value=None):
        require(isinstance(item, str) and re.fullmatch("[a-f0-9]{16}", item), "Choose an existing story or slice.")
        with self.transaction(True) as db:
            if action == "rename-story":
                title = label(value)
                require(not db.execute("SELECT 1 FROM stories WHERE id<>? AND name_key=?",
                                       (item, title.casefold())).fetchone(), "That story name is in use.")
                result = db.execute("UPDATE stories SET title=?,name_key=? WHERE id=?", (title, title.casefold(), item))
            elif action == "delete-story":
                result = db.execute("DELETE FROM stories WHERE id=?", (item,))
            elif action == "rename":
                result = db.execute("UPDATE slices SET title=? WHERE id=?", (label(value), item))
            elif action == "remove":
                result = db.execute("DELETE FROM slices WHERE id=?", (item,))
            elif action == "review":
                require(value is None or isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value),
                        "Review a diff before marking this slice.")
                result = db.execute("UPDATE slices SET reviewed=? WHERE id=?", (value, item))
            elif action in ("move", "edit-slice"):
                # Renaming and moving in one dialog is a single atomic edit.
                if action == "edit-slice":
                    require(isinstance(value, dict), "Choose a slice title and position.")
                    db.execute("UPDATE slices SET title=? WHERE id=?", (label(value.get("title")), item))
                    value = value.get("position")
                ids = [r[0] for r in db.execute(
                    "SELECT id FROM slices WHERE story=(SELECT story FROM slices WHERE id=?) ORDER BY position", (item,))]
                require(item in ids and type(value) is int and 1 <= value <= len(ids), "Choose a valid slice position.")
                ids.remove(item)
                ids.insert(value - 1, item)
                db.executemany("UPDATE slices SET position=? WHERE id=?", enumerate(ids, 1))
                return
            else:
                raise ReviewError("Unknown story action.")
            require(result.rowcount, "This story or slice no longer exists.")

    def clear_stale_review(self, item, version):
        with self.transaction(True) as db:
            db.execute("UPDATE slices SET reviewed=NULL WHERE id=? AND reviewed=?", (item, version))


class StoryReader:
    """Only keep invalidation hints for the currently open slice, never source."""
    def __init__(self, store, notifications):
        self.store = store
        self.notifications = notifications
        self.lock = Lock()
        self.item = self.watch = self.summary = None
        self.memo = {}

    def close(self):
        if self.watch:
            self.watch.close()
        self.item = self.watch = self.summary = None
        self.memo = {}

    def view(self, item, known=None, force=False, scope="saved"):
        with self.lock:
            row = self.store.get(item)
            if row is None:
                self.close()
                return None
            ref, reviewed = row
            require(not ref["tip"] or scope == "saved", "Pinned commits have no live index.")
            if item != self.item:
                self.close()
                if not ref["tip"]:
                    self.watch = self.notifications.submit(ChangeHint, ref).result()
                self.item = item
            dirty = self.watch and self.notifications.submit(self.watch.changed).result()
            cached = self.summary
            if (not (force or dirty) and cached and cached["scope"] == ("commit" if ref["tip"] else scope)
                    and (known == cached["version"] or cached["state"] == "clean")):
                result = cached
            else:
                self.summary = None
                try:
                    result = pinned(ref, self.memo, known) if ref["tip"] else scan(
                        ref, detail=True, memo=self.memo, known=known, scope=scope)
                except OSError as exc:
                    raise ReviewError("The original checkout is unavailable. Restore the folder or remove this slice.") from exc
                if result["state"] == "unavailable":
                    if reviewed:
                        self.store.clear_stale_review(item, reviewed)
                    return dict(result, reviewed=False)
                self.summary = {k: v for k, v in result.items() if k != "model"}
            if reviewed and scope == "saved" and (result["skipped"] or reviewed != result["version"]):
                self.store.clear_stale_review(item, reviewed)
                reviewed = None
            return dict(result, reviewed=bool(reviewed))


class StorySummaries:
    """Read list counts independently of the open diff. Keep only a screenful of watches."""

    def __init__(self, store, notifications):
        self.store = store
        self.notifications = notifications
        self.lock = Lock()
        self.recent = OrderedDict()

    def close(self):
        with self.lock:
            for watch, _, _ in self.recent.values():
                watch.close()
            self.recent.clear()

    def read(self, item, force=False):
        with self.lock:
            row = self.store.get(item)
            if not row:
                return None
            ref, reviewed = row
            if ref["tip"]:
                return pinned(ref, {}, detail=False)
            if item not in self.recent:
                if len(self.recent) >= 24:
                    _, (old, _, _) = self.recent.popitem(last=False)
                    old.close()
                fresh = self.notifications.submit(ChangeHint, ref).result()
                self.recent[item] = fresh, None, None
            self.recent.move_to_end(item)
            watch, saved, summary = self.recent[item]
            dirty = self.notifications.submit(watch.changed).result()
            if not force and not dirty and summary and saved == reviewed:
                return summary
            # An edit can change the content without changing line counts. Check
            # the patch fingerprint only for reviewed slices, never read the base
            # file contents or send source to the list.
            self.recent[item] = watch, None, None
            data = scan(ref, verify=bool(reviewed))
            if data["state"] == "unavailable":
                if reviewed:
                    self.store.clear_stale_review(item, reviewed)
                return dict(data, reviewed=False)
            if reviewed and (data["skipped"] or data["version"] != reviewed):
                self.store.clear_stale_review(item, reviewed)
                reviewed = None
            summary = {key: data[key] for key in ("state", "count", "added", "removed", "skipped", "blocked")}
            summary["reviewed"] = bool(reviewed)
            self.recent[item] = watch, reviewed, summary
            return summary
