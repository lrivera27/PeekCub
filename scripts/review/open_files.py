"""A single foreground watch. Keep inventory and version stamps, never source."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import BoundedSemaphore, Lock

from contracts import Failure, Result, Success
from local_git import ReviewError
from local_watch import ChangeHint
from stories import saved_checkout
from worktree_files import browse
from worktrees import Record


@dataclass(frozen=True, slots=True)
class FileSelection:
    file_id: str | None
    page: int
    known: str
    force: bool


@dataclass(frozen=True, slots=True)
class OpenFilesRequest:
    record: Record
    selection: FileSelection


class FileBrowser:
    def __init__(self, notifications: ThreadPoolExecutor) -> None:
        self.notifications = notifications
        self.lock = Lock()
        self.watch: ChangeHint | None = None
        self.record: Record | None = None
        self.last: tuple[str | None, int, str] | None = None
        self.memo: dict[str, object] = {}

    def close(self) -> None:
        if self.watch:
            self.watch.close()
        self.watch = self.record = self.last = None
        self.memo = {}

    def changes(self, record: Record) -> set[str] | None:
        if self.record != record or self.watch is None:
            self.close()
            self.watch = self.notifications.submit(ChangeHint, record).result()
            self.record = record
        return self.notifications.submit(self.watch.changes).result()


@dataclass(frozen=True, slots=True)
class OpenFilesUseCase:
    browser: FileBrowser
    readers: BoundedSemaphore

    def Execute(self, request: OpenFilesRequest) -> Result[dict[str, object]]:
        # Pinned commits do not authorize browsing the current checkout.
        if request.record.get("tip"):
            return Failure("Choose a live slice to browse saved files.")

        # Bound foreground work while allowing a new selection to overtake a slow read.
        try:
            with self.readers:
                return Success(self._read(request.record, request.selection))
        except ReviewError as error:
            return Failure.from_error(error)

    def _read(self, record: Record, selection: FileSelection) -> dict[str, object]:
        with self.browser.lock:
            checkout = saved_checkout(record)
            changes = self.browser.changes(record)
            # A quiet watch only vouches for the previous file and page.
            previous = selection.file_id, selection.page, selection.known
            if not selection.force and changes == set() and self.browser.last == previous:
                return dict(unchanged=True)

            # An unfinished read owns its inventory. A successor starts fresh.
            if self.browser.last is None:
                self.browser.memo = {}
            memo = self.browser.memo
            self.browser.last = None

        inventory, _, content = selection.known.partition(".")
        result = browse(checkout, selection.file_id, selection.page, branch=record.get("branch"),
                        known=inventory, memo=memo, changes=None if selection.force else changes)
        saved_checkout(record)
        source = result["source"]
        version = result["version"]
        if source:
            version += "." + source["version"]
        # A file lock can be released without a filesystem notification.
        with self.browser.lock:
            if self.browser.memo is memo and (source or not selection.file_id):
                self.browser.last = selection.file_id, selection.page, version
        if source and source["version"] == content:
            return {key: value for key, value in result.items() if key != "source"}
        return result
