"""Local invalidation hints. Missing or ambiguous evidence always requests a full scan."""
from itertools import chain, islice
import os
from pathlib import Path
import stat
import struct
from threading import Lock
import time

from local_git import ReviewError, link, local_directory, safe_path

_kernel = None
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

        lib = ctypes.WinDLL("kernel32", use_last_error=True)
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


ADDED, REMOVED, MODIFIED, RENAMED_FROM, RENAMED_TO = range(1, 6)


class CountStamp:
    """A second reason to discard a count when a Windows notification is still pending."""

    max_files = 32
    max_entries = 64

    def __init__(self, root, names, inventory):
        self.root = root
        # Keep list reuse cheap even on very large worktrees. Native watches
        # and periodic scans still cover every file, including newly added ones.
        # Small checkouts can also cover the first save of a clean tracked file.
        if inventory and len(inventory[2]) <= self.max_files:
            names = chain(names, inventory[2])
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

    def read(self, checkout=None):
        # Check parents before descendants and never follow a newly linked
        # directory. Keep metadata only, including absence for deletions.
        try:
            # Story reuse has just validated the checkout and its ancestors.
            if checkout is None:
                local_directory(self.root)
            elif checkout.root != self.root:
                return None
            prefix = str(self.root) + os.sep
            result = []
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


def count_current(memo, checkout=None):
    """A stamp can veto reuse, never override a notification or a forced check."""
    stamp = memo.get("count_stamp") if memo else None
    return stamp is None or stamp.before is not None and stamp.read(checkout) == stamp.before


def metadata_handle(path):
    """Open just the directory itself, without data access or following a reparse point."""
    backup_semantics, open_reparse_point = 0x02000000, 0x00200000
    handle = _kernel.CreateFileW(str(path), 0, 7, None, 3, backup_semantics | open_reparse_point, None)
    return None if handle in (None, ctypes.c_void_p(-1).value) else handle


def directory_ids(path):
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


def prepare_directories(root, common):
    # On Windows a directory's first access can signal LAST_WRITE even when
    # only its access time changed. Let that happen before the watch starts,
    # never dismiss a notification once Git can be reading the checkout.
    def visit(path):
        handle = metadata_handle(path)
        if handle is not None:
            _kernel.CloseHandle(handle)

    try:
        heads = common / "refs" / "heads"
        local_directory(heads)
        visit(heads)
    except (OSError, ReviewError):
        pass

    def folders(parent):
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


def notifications(data):
    """Decode one FILE_NOTIFY_INFORMATION buffer. Zero bytes means overflow."""
    events = []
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


def modified_paths(*batches):
    """Recognize writes and complete sibling replacements, never partial renames."""
    events = []
    for data in batches:
        batch = notifications(data)
        if not batch:
            return None
        events.extend(batch)
    names = set()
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
    def __init__(self, directory):
        local_directory(directory)
        self.buffer = ctypes.create_string_buffer(16 * 1024)
        # FILE_LIST_DIRECTORY, share read/write/delete, OPEN_EXISTING,
        # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED
        self.handle = _kernel.CreateFileW(str(directory), 1, 7, None, 3, 0x42000000, None)
        if self.handle in (None, ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        self.event = _kernel.CreateEventW(None, True, False, None)
        self.pending = None
        try:
            if not self.event:
                raise ctypes.WinError(ctypes.get_last_error())
            self.arm()
        except OSError:
            self.close()
            raise

    def arm(self):
        request = Overlapped(hEvent=self.event)
        # File/dir names, attributes, size, last write, creation and permissions
        if not _kernel.ReadDirectoryChangesW(self.handle, self.buffer, len(self.buffer), True, 0x15F,
                                             None, ctypes.byref(request), None):
            raise ctypes.WinError(ctypes.get_last_error())
        self.pending = request

    def changes(self):
        batches = []
        size = wintypes.DWORD()
        # Drain bursts before scanning. Never monopolize the notification
        # thread when a build keeps writing to the same directory.
        for _ in range(8):
            if not _kernel.GetOverlappedResult(self.handle, ctypes.byref(self.pending), ctypes.byref(size), False):
                error = ctypes.get_last_error()
                if error == 996:  # ERROR_IO_INCOMPLETE
                    return modified_paths(*batches)
                raise ctypes.WinError(error)
            self.pending = None
            batches.append(self.buffer[:size.value])
            self.arm()
        return None

    def cancel(self):
        if self.pending:
            # Cancellation is asynchronous. Keep both the buffer and the
            # OVERLAPPED alive until Windows has finished with them.
            request = ctypes.byref(self.pending)
            _kernel.CancelIoEx(self.handle, request)
            _kernel.GetOverlappedResult(self.handle, request, ctypes.byref(wintypes.DWORD()), True)
            self.pending = None

    def close(self):
        self.cancel()
        if self.event:
            _kernel.CloseHandle(self.event)
        _kernel.CloseHandle(self.handle)


class ChangeHint:
    """Per-tree handles. Use the normal scan if watches are unavailable or unhealthy."""
    def __init__(self, record):
        self.handles = []
        self.waiting = Lock()
        self.deadline = 0
        self.generation = object()
        self.verification = None
        self.versions = set()
        if not _kernel:
            return
        root, store = Path(record["root"]), Path(record["store"])
        # Linked worktrees keep their index and refs outside the source directory.
        linked = store.parent.name == "worktrees"
        common = store.parent.parent if linked else store
        prepare_directories(root, common)
        paths = [root, common] if linked else [root]
        try:
            for directory in paths:
                self.handles.append(DirectoryWatch(directory))
        except (OSError, ReviewError):
            self.close()

    def changes(self, version=None, verify=None):
        """An empty set is idle. None means we must rediscover all changes."""
        if not self.handles:
            return None
        try:
            names = self.handles[0].changes()
            if len(self.handles) > 1 and self.handles[1].changes() != set():
                names = None
        except OSError:
            self.close()
            return None
        if self.verification:
            # A full scan can overlap several saves. It must match one of
            # the actual snapshots observed while it was running.
            if version is None:
                names = None
            else:
                self.versions.add(version)
            if self.verification.done():
                if self.verification.result() not in self.versions:
                    names = None
                self.verification = None
                self.versions.clear()
        fresh = time.monotonic() < self.deadline
        if names != set() or not fresh:
            self.generation = object()
        if names is not None and fresh:
            return names

        # A lost notification, ambiguous event, unavailable worker or
        # overdue verification requires an authoritative foreground scan.
        self.deadline = time.monotonic() + 15
        self.versions.clear()
        if names is None or not verify or self.verification:
            self.verification = None
            return None
        self.verification = verify()
        if not self.verification:
            return None
        self.versions.add(version)
        return names

    def changed(self):
        return self.changes() != set()

    def unchanged(self):
        """Check a shared count without taking events away from the worktree reader."""
        if not self.handles or self.verification or time.monotonic() >= self.deadline:
            return False
        events = (wintypes.HANDLE * len(self.handles))(*(watch.event for watch in self.handles))
        return _kernel.WaitForMultipleObjects(len(events), events, False, 0) == 258  # WAIT_TIMEOUT

    def token(self):
        # A different reader may consume events between two checks.
        return self.generation if self.unchanged() else None

    def wait(self):
        """Wake a visible reader without consuming the events needed by its next scan."""
        if not self.waiting.acquire(blocking=False):
            return None
        try:
            if not self.handles:
                return None
            delay = self.deadline - time.monotonic()
            if delay <= 0:
                return True
            events = (wintypes.HANDLE * len(self.handles))(*(watch.event for watch in self.handles))
            # Bound abandoned requests when a tab closes or changes worktrees.
            state = _kernel.WaitForMultipleObjects(len(events), events, False, min(2000, int(delay * 1000)))
            if state == 258:  # WAIT_TIMEOUT
                return time.monotonic() >= self.deadline
            return True if state < len(events) else None
        finally:
            self.waiting.release()

    def close(self):
        for handle in self.handles:
            handle.cancel()
        # Cancellation wakes any waiter. Keep its event handles valid until it exits.
        with self.waiting:
            for handle in self.handles:
                handle.close()
            self.handles.clear()
