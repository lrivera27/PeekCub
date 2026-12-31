"""Local invalidation hints. Missing or ambiguous evidence always requests a full scan."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import Future
from contextlib import ExitStack
from itertools import chain, islice
import os
from pathlib import Path
import stat
import struct
import sys
from threading import Lock
import time
from typing import TYPE_CHECKING, Final, NamedTuple, TypeAlias, TypedDict

from linux_watch import LinuxWatch, Rewatch, ready
from local_git import ReviewError, link, local_directory, safe_path

if TYPE_CHECKING:
    from live_git import Checkout


FileStamp: TypeAlias = tuple[int, int, int, int, int]
IndexStamp: TypeAlias = tuple[int, int, int, int]
Snapshot: TypeAlias = tuple[str, str]
Notification: TypeAlias = tuple[int, str]
MAX_WAIT_HANDLES: Final = 64  # Windows MAXIMUM_WAIT_OBJECTS
WAIT_MILLISECONDS: Final = 2000  # Bound abandoned requests after a tab change
WAIT_TIMEOUT: Final = 258
VERIFICATION_SECONDS: Final = 15


class PathInventory(NamedTuple):
    stamp: tuple[str, IndexStamp | None]
    expires: float
    paths: list[str]
    gitlinks: dict[str, str]
    indexed_attributes: bool


class ListActivity(TypedDict):
    changed: str | None


class WatchTarget(TypedDict):
    root: str
    store: str
    identity: list[list[int]]


_kernel: ctypes.WinDLL | None = None
if os.name == "nt":
    try:
        import ctypes
        from ctypes import wintypes

        class Overlapped(ctypes.Structure):
            _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                        ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                        ("hEvent", wintypes.HANDLE)]

        class FileInformation(ctypes.Structure):
            _fields_ = [("attributes", wintypes.DWORD), ("times", wintypes.FILETIME * 3),
                        ("volume", wintypes.DWORD), ("size", wintypes.DWORD * 2),
                        ("links", wintypes.DWORD), ("high", wintypes.DWORD), ("low", wintypes.DWORD)]

        class FileIdInformation(ctypes.Structure):
            _fields_ = [("volume", ctypes.c_uint64), ("file_id", ctypes.c_ubyte * 16)]

        lib: ctypes.WinDLL = ctypes.WinDLL("kernel32", use_last_error=True)
        lib.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        lib.CreateFileW.restype = wintypes.HANDLE
        lib.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(FileInformation)]
        lib.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                     ctypes.POINTER(FileIdInformation), wintypes.DWORD]
        lib.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        lib.CreateEventW.restype = wintypes.HANDLE
        lib.ReadDirectoryChangesW.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.BOOL,
                                              wintypes.DWORD, wintypes.LPDWORD, ctypes.POINTER(Overlapped),
                                              wintypes.LPVOID]
        lib.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(Overlapped),
                                            wintypes.LPDWORD, wintypes.BOOL]
        lib.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(Overlapped)]
        lib.CloseHandle.argtypes = [wintypes.HANDLE]
        lib.WaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
                                               wintypes.BOOL, wintypes.DWORD]
        lib.WaitForMultipleObjects.restype = wintypes.DWORD
        _kernel = lib
    except (OSError, AttributeError, ImportError):
        pass


ADDED: Final = 1
REMOVED: Final = 2
MODIFIED: Final = 3
RENAMED_FROM: Final = 4
RENAMED_TO: Final = 5


def user_git_files() -> tuple[Path, Path, Path]:
    home = Path(os.environ.get("HOME") or Path.home())
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "git"
    return home / ".gitconfig", xdg / "config", xdg / "ignore"


def _ignore_stamp() -> list[FileStamp | None] | None:
    # The default ignore file and the config keys that allow its use live
    # outside the watched tree. A new file there can also reveal old paths.
    result: list[FileStamp | None] = []
    for path in user_git_files():
        try:
            local_directory(path.parent)
            entry = path.lstat()
        except FileNotFoundError:
            result.append(None)
            continue
        except (OSError, ReviewError):
            return None
        result.append((entry.st_ino, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns, entry.st_nlink))
    return result


class CountStamp:
    """A second reason to discard a count when a Windows notification is still pending."""

    max_files: Final = 32
    max_entries: Final = 64

    def __init__(self, root: Path, names: Iterable[str], inventory: PathInventory | None) -> None:
        self.root = root
        # Keep list reuse cheap even on very large worktrees. Native watches
        # and periodic scans still cover every file, including newly added ones.
        # Small checkouts can also cover the first save of a clean tracked file.
        if inventory and len(inventory.paths) <= self.max_files:
            names = chain(names, inventory.paths)
        selected = {""}
        for name in islice(names, self.max_files):
            safe_path(name)
            # Never include a descendant if its whole parent chain won't fit.
            if len(selected) + name.count("/") + 1 > self.max_entries:
                break
            while name not in selected:
                selected.add(name)
                name = name.rpartition("/")[0]
        self.paths = sorted(selected)
        self.before = self.read()

    def read(self, checkout: Checkout | None = None) -> list[FileStamp | None] | None:
        # Check parents before descendants and never follow a newly linked
        # directory. Keep metadata only, including absence for deletions.
        try:
            # Story reuse has just validated the checkout and its ancestors.
            if checkout is None:
                local_directory(self.root)
            elif checkout.root != self.root:
                return None
            prefix = str(self.root) + os.sep
            result: list[FileStamp | None] = []
            for name in self.paths:
                try:
                    entry = os.lstat(prefix + name if name else self.root)
                except (FileNotFoundError, NotADirectoryError):
                    result.append(None)
                    continue
                if link(entry):
                    return None
                result.append((entry.st_ino, entry.st_size, entry.st_mtime_ns, entry.st_mode, entry.st_nlink))
            return result
        except (OSError, ReviewError):
            return None


def count_current(memo: Mapping[str, object] | None, checkout: Checkout | None = None) -> bool:
    """A stamp can veto reuse, never override a notification or a forced check."""
    stamp = memo.get("count_stamp") if memo else None
    if stamp is None:
        return True
    return isinstance(stamp, CountStamp) and stamp.before is not None and stamp.read(checkout) == stamp.before


def metadata_handle(path: Path) -> int | None:
    """Open just the directory itself, without data access or following a reparse point."""
    backup_semantics, open_reparse_point = 0x02000000, 0x00200000
    if not _kernel:
        return None
    handle: int | None = _kernel.CreateFileW(str(path), 0, 7, None, 3, backup_semantics | open_reparse_point, None)
    return None if handle in (None, ctypes.c_void_p(-1).value) else handle


def directory_ids(path: Path) -> tuple[list[int], list[int]] | None:
    """Windows Python versions use two different volume and file ID formats."""
    if not _kernel:
        return None
    # Ask both APIs about this same handle so no identifier ever needs to be truncated.
    handle = metadata_handle(path)
    if handle is None:
        return None
    try:
        info, extended = FileInformation(), FileIdInformation()
        file_id_info = 18
        if (not _kernel.GetFileInformationByHandle(handle, ctypes.byref(info))
                or not info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY
                or info.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not _kernel.GetFileInformationByHandleEx(handle, file_id_info, ctypes.byref(extended),
                                                             ctypes.sizeof(extended))):
            return None
        index = info.high << 32 | info.low
        file_id = int.from_bytes(extended.file_id, "little")
        if index and file_id:
            return [info.volume, index], [extended.volume, file_id]
    finally:
        _kernel.CloseHandle(handle)
    return None


def prepare_directories(root: Path, common: Path) -> None:
    # On Windows a directory's first access can signal LAST_WRITE even when
    # only its access time changed. Let that happen before the watch starts,
    # never dismiss a notification once Git can be reading the checkout.
    def visit(path: Path) -> None:
        handle = metadata_handle(path)
        if handle is not None and _kernel:
            _kernel.CloseHandle(handle)

    try:
        heads = common / "refs" / "heads"
        local_directory(heads)
        visit(heads)
    except (OSError, ReviewError):
        pass

    def folders(parent: Path) -> Iterator[Path]:
        try:
            local_directory(parent)
            with os.scandir(parent) as entries:
                for entry in islice(entries, 32):
                    if entry.name.casefold() == ".git" or not entry.is_dir(follow_symlinks=False):
                        continue
                    if not link(entry.stat(follow_symlinks=False)):
                        yield Path(entry.path)
        except (OSError, ReviewError):
            return

    # Fresh linked checkouts can also signal an untouched folder under
    # src/. Spend the same 32 directory handles across the first two levels.
    top = list(folders(root))
    for folder in top:
        visit(folder)
    nested = (child for folder in top for child in folders(folder))
    for folder in islice(nested, 32 - len(top)):
        visit(folder)


def notifications(data: bytes) -> list[Notification] | None:
    """Decode one FILE_NOTIFY_INFORMATION buffer. Zero bytes means overflow."""
    events: list[Notification] = []
    offset = 0
    while offset + 12 <= len(data):
        step, action, length = struct.unpack_from("<III", data, offset)
        start = offset + 12
        if not length or start + length > len(data):
            return None
        try:
            name = data[start:start+length].decode("utf-16-le")
        except UnicodeError:
            return None
        events.append((action, name.replace("\\", "/")))
        if not step:
            return events
        if step < 12 + length or step % 4:
            return None
        offset += step
    return None


def modified_paths(*batches: bytes) -> set[str] | None:
    """Recognize writes and complete sibling replacements, never partial renames."""
    events: list[Notification] = []
    for data in batches:
        batch = notifications(data)
        if not batch:
            return None
        events.extend(batch)
    names: set[str] = set()
    i = 0
    while i < len(events):
        action, path = events[i]
        i += 1
        if action == MODIFIED:
            names.add(path)
            continue
        if action != ADDED:
            return None
        # Editors can create a temporary, write it, then rename it over
        # the destination. Windows often splits this sequence across reads.
        # A nested save also updates the parent directory's write time.
        # Only fold those events inside this exact sibling replacement.
        parent = path.rpartition("/")[0]
        while i < len(events) and events[i] in ((MODIFIED, path), (MODIFIED, parent)):
            i += 1
        if i + 3 > len(events):
            return None
        removal, target = events[i]
        if (removal != REMOVED or events[i+1] != (RENAMED_FROM, path)
                or events[i+2] != (RENAMED_TO, target) or path == target
                or parent != target.rpartition("/")[0]):
            return None
        names.add(target)
        i += 3
        while i < len(events) and events[i] == (MODIFIED, parent):
            i += 1
    return names


class DirectoryWatch:
    """One pending read per handle. The OS queues later writes until the next read."""
    def __init__(self, directory: Path) -> None:
        local_directory(directory)
        if not _kernel:
            raise OSError("Directory notifications unavailable.")
        self.kernel = _kernel
        self.buffer = ctypes.create_string_buffer(16 * 1024)
        # FILE_LIST_DIRECTORY, share read/write/delete, OPEN_EXISTING,
        # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED
        handle: int | None = self.kernel.CreateFileW(str(directory), 1, 7, None, 3, 0x42000000, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle = handle
        self.event: int | None = self.kernel.CreateEventW(None, True, False, None)
        self.pending: Overlapped | None = None
        try:
            if not self.event:
                raise ctypes.WinError(ctypes.get_last_error())
            self.arm()
        except OSError:
            self.close()
            raise

    def arm(self) -> None:
        request = Overlapped(hEvent=self.event)
        # File/dir names, attributes, size, last write, creation and permissions
        if not self.kernel.ReadDirectoryChangesW(self.handle, self.buffer, len(self.buffer), True, 0x15F,
                                                 None, ctypes.byref(request), None):
            raise ctypes.WinError(ctypes.get_last_error())
        self.pending = request

    def changes(self) -> set[str] | None:
        batches: list[bytes] = []
        # Drain bursts without monopolizing the notification thread.
        for _ in range(8):
            batch = self._completed_read()
            if batch is None:
                return modified_paths(*batches)
            batches.append(batch)
            self.arm()
        return None

    def _completed_read(self) -> bytes | None:
        # An empty completed read signals overflow, distinct from pending I/O.
        if self.pending is None:
            raise OSError("Directory watch is not armed.")
        size = wintypes.DWORD()
        if self.kernel.GetOverlappedResult(self.handle, ctypes.byref(self.pending), ctypes.byref(size), False):
            self.pending = None
            return self.buffer[:size.value]
        error = ctypes.get_last_error()
        if error == 996:  # ERROR_IO_INCOMPLETE
            return None
        raise ctypes.WinError(error)

    def cancel(self) -> None:
        if self.pending:
            # Cancellation is asynchronous. Keep both the buffer and the
            # OVERLAPPED alive until Windows has finished with them.
            request = ctypes.byref(self.pending)
            self.kernel.CancelIoEx(self.handle, request)
            self.kernel.GetOverlappedResult(self.handle, request, ctypes.byref(wintypes.DWORD()), True)
            self.pending = None

    def close(self) -> None:
        self.cancel()
        if self.event:
            self.kernel.CloseHandle(self.event)
        self.kernel.CloseHandle(self.handle)


class ChangeHint:
    """Per-tree handles. Use the normal scan if watches are unavailable or unhealthy."""
    def __init__(self, record: WatchTarget, *, worktree: bool = False) -> None:
        self.handles: list[DirectoryWatch | LinuxWatch] = []
        self._roots: list[tuple[Path, list[int]]] = []
        self._watch_ignores = worktree
        self._ignore = _ignore_stamp() if worktree else None
        self.waiting = Lock()
        self.listening = Lock()
        self.deadline = 0.0
        self.generation = object()
        self.verification: Future[Snapshot | None] | None = None
        self.versions: set[Snapshot | None] = set()
        if not _kernel and not (worktree and sys.platform == "linux"):
            return
        root, store = Path(record["root"]), Path(record["store"])
        # Linked worktrees keep their index and refs outside the source directory.
        linked = store.parent.name == "worktrees"
        common = store.parent.parent if linked else store
        if not _kernel and len(record["identity"]) != 3:
            return
        if not _kernel:
            locations = [(root, record["identity"][0]), (common, record["identity"][2])]
            self._roots = locations if linked else locations[:1]
            self._watch_linux()
            return
        prepare_directories(root, common)
        paths = [root, common] if linked else [root]
        try:
            for directory in paths:
                self.handles.append(DirectoryWatch(directory))
        except (OSError, ReviewError):
            self.close()

    def _watch_linux(self) -> None:
        try:
            for directory, identity in self._roots:
                self.handles.append(LinuxWatch(directory, identity))
        except (ImportError, AttributeError, OSError, ReviewError):
            self.close()

    def changes(self, version: Snapshot | None = None,
                verify: Callable[[], Future[Snapshot | None] | None] | None = None) -> set[str] | None:
        """An empty set is idle. None means we must rediscover all changes."""
        if not self.handles:
            return None
        try:
            names = self.handles[0].changes()
            if len(self.handles) > 1 and self.handles[1].changes() != set():
                names = None
        except Rewatch:
            self.close()
            self._watch_linux()
            self.generation = object()
            return None
        except OSError:
            self.close()
            return None
        before = self._ignore
        self._ignore = _ignore_stamp() if self._watch_ignores else None
        if self._watch_ignores and (before is None or before != self._ignore):
            names = None
        if not self._matches_verification(version):
            names = None
        fresh = time.monotonic() < self.deadline
        if names != set() or not fresh:
            self.generation = object()
        if names is not None and fresh:
            return names

        # A lost notification, ambiguous event, unavailable worker or
        # overdue verification requires an authoritative foreground scan.
        self.schedule_check(time.monotonic())
        self.versions.clear()
        if names is None or not verify or self.verification:
            self.verification = None
            return None
        self.verification = verify()
        if not self.verification:
            return None
        self.versions.add(version)
        return names

    def schedule_check(self, started: float) -> None:
        self.deadline = started + VERIFICATION_SECONDS

    def _matches_verification(self, version: Snapshot | None) -> bool:
        # A full scan can overlap several saves. It must match one of
        # the actual snapshots observed while it was running.
        if self.verification is None:
            return True
        if version is not None:
            self.versions.add(version)
        if not self.verification.done():
            return version is not None
        matched = self.verification.result() in self.versions
        self.verification = None
        self.versions.clear()
        return version is not None and matched

    def changed(self) -> bool:
        return self.changes() != set()

    def unchanged(self) -> bool:
        """Check a shared count without taking events away from the worktree reader."""
        if not self.handles or self.verification or time.monotonic() >= self.deadline:
            return False
        if self._watch_ignores and (self._ignore is None or self._ignore != _ignore_stamp()):
            return False
        if not _kernel:
            return ready([watch.event for watch in self.handles if watch.event is not None], 0) is None
        events = (wintypes.HANDLE * len(self.handles))(*(watch.event for watch in self.handles))
        return _kernel.WaitForMultipleObjects(len(events), events, False, 0) == WAIT_TIMEOUT

    def token(self) -> object | None:
        # A different reader may consume events between two checks.
        return self.generation if self.unchanged() else None

    def wait(self) -> bool | None:
        """Wake a visible reader without consuming the events needed by its next scan."""
        if not self.waiting.acquire(blocking=False):
            return None
        try:
            if not self.handles:
                return None
            delay = self.deadline - time.monotonic()
            if delay <= 0:
                return True
            timeout = min(WAIT_MILLISECONDS, int(delay * 1000))
            if not _kernel:
                return ready([watch.event for watch in self.handles if watch.event is not None], timeout) is not None
            events = (wintypes.HANDLE * len(self.handles))(*(watch.event for watch in self.handles))
            state = _kernel.WaitForMultipleObjects(len(events), events, False, timeout)
            if state == WAIT_TIMEOUT:
                return time.monotonic() >= self.deadline
            return True if state < len(events) else None
        finally:
            self.waiting.release()

    def close(self) -> None:
        for handle in self.handles:
            handle.cancel()
        # Cancellation wakes any waiter. Keep its event handles valid until it exits.
        with self.waiting, self.listening:
            for handle in self.handles:
                handle.close()
            self.handles.clear()


def _initial_event(directory: Path | None, held: ExitStack) -> dict[int, str]:
    if directory is None:
        return {}
    # This one-shot read starts and closes on this request's thread.
    # It can't consume the events the worktree counts still need.
    try:
        watch = DirectoryWatch(directory)
    except (OSError, ReviewError):
        return {}
    held.callback(watch.close)
    if watch.event is None:
        return {}
    return {watch.event: "inventory"}


def wait_for_activity(watches: Mapping[str, ChangeHint], early: Path | None = None) -> ListActivity | None:
    """Wake a list on its first save. Leave the event batches for the normal readers."""
    with ExitStack() as held:
        owners = _initial_event(early, held) if _kernel else {}
        for key, watch in watches.items():
            # A list can still be waiting when the user opens a diff. Never
            # borrow the foreground wait slot or consume a change notification.
            if not watch.listening.acquire(blocking=False):
                continue
            held.callback(watch.listening.release)
            for handle in watch.handles:
                if handle.event is not None:
                    owners[handle.event] = key
            if len(owners) >= MAX_WAIT_HANDLES:
                break
        if not owners:
            return None
        selected = list(owners)[:MAX_WAIT_HANDLES]
        if not _kernel:
            descriptor = ready(selected, WAIT_MILLISECONDS)
            return ListActivity(changed=owners[descriptor] if descriptor is not None else None)
        events = (wintypes.HANDLE * len(selected))(*selected)
        index = _kernel.WaitForMultipleObjects(len(events), events, False, WAIT_MILLISECONDS)
        if index == WAIT_TIMEOUT:
            return ListActivity(changed=None)
        if index >= len(events):
            return None
        return ListActivity(changed=owners[selected[index]])
