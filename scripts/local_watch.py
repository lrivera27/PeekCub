"""Small invalidation hints for the local dashboard. Correctness never requires a file watcher."""
import os
from pathlib import Path
import time

from local_git import ReviewError, local_directory

# These are notifications, not a journal. No path or source contents are sent by Windows.
_kernel = None
if os.name == "nt":
    try:
        import ctypes
        from ctypes import wintypes
        lib = ctypes.WinDLL("kernel32", use_last_error=True)
        lib.FindFirstChangeNotificationW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL, wintypes.DWORD]
        lib.FindFirstChangeNotificationW.restype = wintypes.HANDLE
        lib.FindNextChangeNotification.argtypes = [wintypes.HANDLE]
        lib.FindNextChangeNotification.restype = wintypes.BOOL
        lib.FindCloseChangeNotification.argtypes = [wintypes.HANDLE]
        lib.FindCloseChangeNotification.restype = wintypes.BOOL
        lib.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        lib.WaitForSingleObject.restype = wintypes.DWORD
        _kernel = lib
    except (OSError, AttributeError, ImportError):
        pass


class ChangeHint:
    """Per-tree handles. Use the normal scan if watches are unavailable or unhealthy."""
    def __init__(self, record):
        self.handles = []
        self.deadline = 0
        if not _kernel:
            return
        root, store = Path(record["root"]), Path(record["store"])
        # Linked worktrees keep their index and refs outside the source directory.
        paths = [root]
        if store.parent.name == "worktrees":
            paths.append(store.parent.parent)
        try:
            for directory in paths:
                local_directory(directory)
                # File/dir name, attributes, size, last write, creation.
                handle = _kernel.FindFirstChangeNotificationW(str(directory), True, 0x5F)
                if handle in (None, ctypes.c_void_p(-1).value):
                    self.close()
                    break
                self.handles.append(handle)
        except (OSError, ReviewError):
            self.close()

    def changed(self):
        if not self.handles:
            return True
        dirty = time.monotonic() >= self.deadline
        for handle in self.handles:
            state = _kernel.WaitForSingleObject(handle, 0)
            if state == 258:  # WAIT_TIMEOUT
                continue
            if state != 0 or not _kernel.FindNextChangeNotification(handle):
                self.close()
                return True
            dirty = True
        if dirty:
            # Periodic authoritative checks also cover external ignore/config changes.
            self.deadline = time.monotonic() + 15
        return dirty

    def close(self):
        for handle in self.handles:
            _kernel.FindCloseChangeNotification(handle)
        self.handles.clear()
