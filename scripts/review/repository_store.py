"""Remember only explicitly chosen primary checkout folders, independently of display settings."""
from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
import stat
from threading import Lock
from typing import TYPE_CHECKING

from local_git import ReviewError, link

if TYPE_CHECKING:
    import sqlite3


class RepositoryStore:
    """Each edit affects only its own IDs, including when a second window is open."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.lock = Lock()
        self.temporary: dict[str, Path] = {}

    def read(self) -> dict[str, Path]:
        with self.lock:
            if self.path is None:
                return self.temporary.copy()
            if not self.path.exists():
                return {}
            with self._database(self.path) as db:
                return {key: Path(root) for key, root in db.execute("SELECT id, root FROM repositories")
                        if isinstance(key, str) and isinstance(root, str) and Path(root).is_absolute()}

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
                return
            with self._database(self.path) as db:
                db.executemany("DELETE FROM repositories WHERE id=?", [(key,) for key in groups])

    @contextmanager
    def _database(self, path: Path) -> Generator[sqlite3.Connection, None, None]:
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
                db.execute("CREATE TABLE IF NOT EXISTS repositories (id TEXT PRIMARY KEY, root TEXT NOT NULL)")
                yield db
        except (OSError, sqlite3.Error) as exc:
            raise ReviewError("Could not access saved repositories. Check the PeekCub settings folder and try again.") from exc
