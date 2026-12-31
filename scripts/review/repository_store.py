"""Remember chosen folders, favorites and positions independently of display settings."""
from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import stat
from threading import Lock
from typing import TYPE_CHECKING

from local_git import ReviewError, link
from .repository_order import OrderChange, RepositoryOrder

if TYPE_CHECKING:
    import sqlite3


@dataclass(frozen=True, slots=True)
class RepositorySnapshot:
    folders: dict[str, Path]
    layout: RepositoryOrder


class RepositoryStore:
    """Each edit affects only its own IDs, including when a second window is open."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.lock = Lock()
        self.temporary: dict[str, Path] = {}
        self.temporary_order = RepositoryOrder()

    def read(self) -> dict[str, Path]:
        return self.snapshot().folders

    def snapshot(self) -> RepositorySnapshot:
        with self.lock:
            if self.path is None:
                return RepositorySnapshot(self.temporary.copy(), self.temporary_order)
            if not self.path.exists():
                return RepositorySnapshot({}, RepositoryOrder())
            with self._database(self.path, initialize=False) as db:
                db.execute("BEGIN")
                # Opening a pre-favorites profile must work on read-only storage.
                tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "repositories" not in tables:
                    return RepositorySnapshot({}, RepositoryOrder())
                folders = {key: Path(root) for key, root in db.execute("SELECT id, root FROM repositories")
                           if isinstance(key, str) and isinstance(root, str) and Path(root).is_absolute()}
                layout = self._order(db) if "repository_order" in tables else RepositoryOrder()
                return RepositorySnapshot(folders, layout)

    def _order(self, db: sqlite3.Connection) -> RepositoryOrder:
        rows = db.execute("SELECT favorite, id FROM repository_order ORDER BY position").fetchall()
        return RepositoryOrder(tuple(key for favorite, key in rows if favorite),
                               tuple(key for favorite, key in rows if not favorite))

    def arrange(self, change: OrderChange) -> RepositoryOrder:
        with self.lock:
            if self.path is None:
                self.temporary_order = self.temporary_order.changed(change)
                return self.temporary_order
            with self._database(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                current = self._order(db)
                updated = current.changed(change)
                self._save_positions(db, True, current.favorites, updated.favorites)
                self._save_positions(db, False, current.order, updated.order)
                return updated

    def _save_positions(self, db: sqlite3.Connection, favorite: bool, before: tuple[str, ...],
                        after: tuple[str, ...]) -> None:
        if before == after:
            return
        db.execute("DELETE FROM repository_order WHERE favorite=?", (favorite,))
        db.executemany("INSERT INTO repository_order(favorite, id, position) VALUES(?, ?, ?)",
                       [(favorite, key, position) for position, key in enumerate(after)])

    def add(self, projects: Mapping[str, Path]) -> None:
        with self.lock:
            if self.path is None:
                self.temporary.update(projects)
                return
            with self._database(self.path) as db:
                db.executemany("INSERT INTO repositories(id, root) VALUES(?, ?) "
                               "ON CONFLICT(id) DO UPDATE SET root=excluded.root",
                               [(key, str(root)) for key, root in projects.items()])

    def forget(self, groups: list[str]) -> None:
        with self.lock:
            if self.path is None:
                self.temporary = {key: root for key, root in self.temporary.items() if key not in groups}
                self.temporary_order = self.temporary_order.without(set(groups))
                return
            with self._database(self.path) as db:
                db.executemany("DELETE FROM repositories WHERE id=?", [(key,) for key in groups])
                db.executemany("DELETE FROM repository_order WHERE id=?", [(key,) for key in groups])

    @contextmanager
    def _database(self, path: Path, *, initialize: bool = True) -> Generator[sqlite3.Connection, None, None]:
        try:
            import sqlite3
        except ImportError as exc:
            raise ReviewError("Saving repositories requires Python’s standard sqlite3 module.") from exc

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                entry = path.lstat()
            except FileNotFoundError:
                entry = None
            if entry and (link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1):
                raise ReviewError("Use an ordinary file for PeekCub’s saved repositories.")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("PRAGMA trusted_schema=OFF")
                if initialize:
                    db.execute("CREATE TABLE IF NOT EXISTS repositories (id TEXT PRIMARY KEY, root TEXT NOT NULL)")
                    db.execute("""CREATE TABLE IF NOT EXISTS repository_order (
                        favorite INTEGER NOT NULL, id TEXT NOT NULL, position INTEGER NOT NULL,
                        PRIMARY KEY(favorite, id))""")
                yield db
        except (OSError, sqlite3.Error) as exc:
            raise ReviewError("Could not access saved repositories. Check the PeekCub settings folder and try again.") from exc
