"""Bounded inotify hints for local worktrees. Fall back to Git on any ambiguity."""
from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
import select
import struct
from typing import Final

from local_git import local_directory

# inotify_event from linux/inotify.h. Never subscribe to reads from Git itself.
_EVENT: Final = struct.Struct("=iIII")
_WRITE: Final = 0x002 | 0x008  # IN_MODIFY, IN_CLOSE_WRITE
_FROM: Final = 0x040
_TO: Final = 0x080
_CREATE: Final = 0x100
_FILES: Final = _WRITE | 0x004 | _FROM | _TO | _CREATE | 0x200  # attributes, moves, creates, deletes
_WATCH: Final = _FILES | 0x400 | 0x800  # deletion or move of the watched directory
_MAX_DIRECTORIES: Final = 4096
_MAX_ENTRIES: Final = 400_000


class Rewatch(OSError):
    """The set of watched directories may have changed."""


def ready(descriptors: list[int], milliseconds: int) -> int | None:
    poller = select.poll()
    for fd in descriptors:
        poller.register(fd, select.POLLIN)
    events = poller.poll(milliseconds)
    return events[0][0] if events else None


class LinuxWatch:
    def __init__(self, root: Path, identity: list[int]) -> None:
        import ctypes

        local_directory(root)
        self._libc: ctypes.CDLL = ctypes.CDLL(None, use_errno=True)
        self._directories: dict[int, str] = {}
        self._remaining: int = _MAX_ENTRIES
        self.event: int = self._libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if self.event < 0:
            raise OSError("Directory notifications unavailable.")
        try:
            self._observe(os.fspath(root), "", None, identity)
        except (OSError, AttributeError):
            self.close()
            raise

    def _observe(self, name: str, prefix: str, parent: int | None, identity: list[int] | None = None) -> None:
        if len(self._directories) >= _MAX_DIRECTORIES or prefix.count("/") >= 128:
            raise OSError("Too many directories to watch.")
        # Address the opened directory, never a path that could become a link
        # between the directory enumeration and inotify_add_watch.
        fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            entry = os.fstat(fd)
            if identity is not None and [entry.st_dev, entry.st_ino] != identity:
                raise OSError("Worktree replaced.")
            descriptor: int = self._libc.inotify_add_watch(self.event, f"/proc/self/fd/{fd}".encode(), _WATCH)
            if descriptor < 0 or descriptor in self._directories:
                raise OSError("Cannot watch this directory.")
            self._directories[descriptor] = prefix
            with os.scandir(fd) as children:
                for child in children:
                    self._remaining -= 1
                    if self._remaining < 0:
                        raise OSError("Checkout is too large to watch.")
                    if child.is_dir(follow_symlinks=False):
                        self._observe(child.name, prefix + child.name + "/", fd)
        finally:
            os.close(fd)

    def changes(self) -> set[str] | None:
        names: set[str] = set()
        # A complete editor save can create a temporary sibling and rename
        # it over the file. Match both names by the kernel's move cookie.
        created: set[str] = set()
        moving: dict[int, str] = {}
        full = False
        for mask, cookie, name in self._events():
            if mask == _CREATE and name not in created:
                created.add(name)
                continue
            if mask == _FROM and name in created and cookie and cookie not in moving:
                created.remove(name)
                moving[cookie] = name
                continue
            if mask == _TO and cookie in moving:
                source = moving.pop(cookie)
                full = full or source == name or source.rpartition("/")[0] != name.rpartition("/")[0]
                names.add(name)
                continue
            if mask & ~_WRITE:
                full = True
                continue
            if name not in created:
                names.add(name)
        return None if full or created or moving else names

    def _events(self) -> Iterator[tuple[int, int, str]]:
        for _ in range(8):
            try:
                data = os.read(self.event, 64 * 1024)
            except BlockingIOError:
                return
            offset = 0
            while offset < len(data):
                descriptor, mask, cookie, length = _EVENT.unpack_from(data, offset)
                offset += _EVENT.size
                # Overflow, lost watch, directory change or move of the root.
                if mask & ~_FILES or not length or descriptor not in self._directories:
                    raise Rewatch
                name = os.fsdecode(data[offset:offset + length].rstrip(b"\0"))
                yield mask, cookie, self._directories[descriptor] + name
                offset += length
        raise Rewatch

    def cancel(self) -> None:
        # Removing one watch wakes pollers with IN_IGNORED before close.
        self._libc.inotify_rm_watch(self.event, next(iter(self._directories)))

    def close(self) -> None:
        os.close(self.event)
