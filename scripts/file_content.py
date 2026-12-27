"""Read new files and large changes without keeping source in the server cache."""
import codecs
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from itertools import zip_longest
import os
import stat
from pathlib import Path
from typing import BinaryIO, ContextManager, Final, Iterator, TypedDict

from local_git import Repository, ReviewError, link, local_directory, safe_path
from snapshot import Change, require


class Page(TypedDict, total=False):
    view: str
    pages: int
    text: str
    sizes: list[int]
    offset: int
    before: str
    after: str
    previousChange: int
    nextChange: int
    number: int


# Text is paged by decoded characters, so a multibyte character is never split.
TEXT_PAGE: Final = 65536
BYTE_PAGE: Final = 4096


def file_entry(path: Path) -> os.stat_result:
    local_directory(path.parent)
    return path.lstat()


def require_regular(entry: os.stat_result) -> None:
    require(stat.S_ISREG(entry.st_mode) and not link(entry) and entry.st_nlink == 1,
            "The file is linked or not a regular file.")


def saved_file(repo: Repository, name: str) -> ContextManager[BinaryIO]:
    safe_path(name)
    path = repo.root / name
    return open_checked(path, file_entry(path))


@contextmanager
def open_checked(path: Path, entry: os.stat_result) -> Iterator[BinaryIO]:
    require_regular(entry)
    with path.open("rb") as source:
        require(os.path.samestat(entry, os.fstat(source.fileno())), "File replaced. Refresh the review.")
        yield source
        after = file_entry(path)
        require_regular(after)
        require(os.path.samestat(entry, after) and entry.st_size == after.st_size
                and entry.st_mtime_ns == after.st_mtime_ns, "File changed during refresh. Retrying.")


def new_file(repo: Repository, name: str, *, detail: bool) -> Change:
    """Count and fingerprint the entire file even when the inline buffer fills up."""
    change = Change(path=name, kind="A", hunks=[], note=None, untracked=True)
    if name.endswith("/"):
        return dict(change, path=name[:-1], note="Embedded repository · Open its worktree to review it", blocked=True)
    try:
        safe_path(name)
        path = repo.root / name
        entry = file_entry(path)
        if stat.S_ISLNK(entry.st_mode):
            # Only the link text is part of Git's change. Never open its destination.
            target = os.readlink(path)
            return dict(change, mode="Symbolic link", hunks=[((1, 1), ([], [target]))],
                        noNewline=[False, True])
        with open_checked(path, entry) as source:
            return read_added(repo, source, change, detail)
    except FileNotFoundError as exc:
        raise ReviewError("A new file moved during refresh. Retrying.") from exc
    except PermissionError:
        return dict(change, note="Access denied · Check file permissions", blocked=True)
    except ReviewError as exc:
        return dict(change, note=str(exc), blocked=True)


def read_added(repo: Repository, source: BinaryIO, change: Change, detail: bool) -> Change:
    change = change.copy()
    digest = sha256() if detail else None
    decoder = codecs.getincrementaldecoder("utf8")()
    size = lines = 0
    last = b""
    note = None
    capacity = min(repo.source_limit, repo.remaining)
    content = bytearray() if detail else None
    for block in iter(lambda: source.read(65536), b""):
        if digest is not None:
            digest.update(block)
        size += len(block)
        lines += block.count(b"\n")
        last = block[-1:]
        if b"\0" in block:
            note = "Binary file"
        if not note:
            try:
                decoder.decode(block)
            except UnicodeDecodeError:
                note = "Non-UTF-8 file"
        if note or size > capacity or lines > repo.lines_left:
            content = None
        if content is not None:
            content.extend(block)
    if not note and decoder.getstate()[0]:
        note = "Non-UTF-8 file"
    change["size"] = size
    if digest is not None:
        change["digest"] = digest.hexdigest()
    if note:
        return dict(change, note=note, view="bytes")
    if not size:
        return dict(change, note="Empty file")
    if last != b"\n":
        lines += 1
        change["noNewline"] = [False, True]
    if not detail:
        return dict(change, counts=(lines, 0))
    if content is None or lines > repo.lines_left:
        return dict(change, counts=(lines, 0), note="Large text file", view="text")
    repo.remaining -= size
    repo.lines_left -= lines
    change["hunks"] = [((1, 1), ([], repo.text_lines(bytes(content))))]
    return change


def fingerprint(repo: Repository, name: str) -> str:
    digest = sha256()
    with saved_file(repo, name) as source:
        for block in iter(lambda: source.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def text_page(stream: BinaryIO, number: int, view: str, expected: str | None = None) -> Page:
    start = number * TEXT_PAGE
    stop = start + TEXT_PAGE
    offset = 0
    pieces = []
    digest = sha256()
    decoder = codecs.getincrementaldecoder("utf8")(errors="backslashreplace")
    while True:
        block = stream.read(65536)
        if expected:
            digest.update(block)
        decoded = decoder.decode(block, final=not block)
        end = offset + len(decoded)
        if end > start and offset < stop:
            pieces.append(decoded[max(0, start-offset):stop-offset])
        offset = end
        if not block:
            break
    require(not expected or digest.hexdigest() == expected, "File changed. Refresh the review.")
    return dict(view=view, text="".join(pieces), pages=max(1, (offset + TEXT_PAGE - 1) // TEXT_PAGE))


@contextmanager
def side(repo: Repository, change: Change, after: bool) -> Iterator[BinaryIO]:
    """Only read objects identified by Git or a guarded file in the current review."""
    oid = change.get("objects", ("", ""))[int(after)]
    if oid.strip("0"):
        with repo.stream("cat-file", "blob", oid, objects_only=True) as source:
            yield source
    elif after and change["kind"] != "D":
        with saved_file(repo, change["path"]) as source:
            yield source
    else:
        yield BytesIO()


def byte_page(repo: Repository, change: Change, number: int) -> Page:
    result = Page(view="bytes", pages=0, sizes=[0, 0], offset=number*BYTE_PAGE)
    digest = sha256()
    with side(repo, change, False) as before, side(repo, change, True) as after:
        pairs = zip_longest(iter(lambda: before.read(BYTE_PAGE), b""),
                            iter(lambda: after.read(BYTE_PAGE), b""), fillvalue=b"")
        for index, (old, new) in enumerate(pairs):
            result["pages"] += 1
            result["sizes"][0] += len(old)
            result["sizes"][1] += len(new)
            if "digest" in change:
                digest.update(new)
            if index == number:
                result.update(before=old.hex(), after=new.hex())
            elif old != new and index < number:
                result["previousChange"] = index
            elif old != new:
                result.setdefault("nextChange", index)
    require("digest" not in change or digest.hexdigest() == change["digest"],
            "File changed. Refresh the review.")
    return result


def read_page(repo: Repository, change: Change, number: int, base: str | None, *, staged: bool,
              end: str | None) -> Page:
    view = change.get("view", "patch")
    require(not change.get("blocked"), "Cannot open this file safely.")
    if view == "bytes":
        result = byte_page(repo, change, number)
    elif view == "text":
        with saved_file(repo, change["path"]) as source:
            result = text_page(source, number, view, change["digest"])
    else:
        require(not change.get("untracked"), "Open this file in the full review.")
        restored = {change["path"]: change["recreated"]} if "recreated" in change else {}
        args = repo.diff_args(None if restored else base, "--unified=3", "--inter-hunk-context=0", "--text",
                              staged=staged or change.get("target") == "Index", end=end)
        with repo.recreated_index(restored) as index_file:
            with repo.stream(*args, change["path"], objects_only=end is not None, index_file=index_file) as source:
                result = text_page(source, number, view)
        require(result["text"], "Change no longer available. Refresh the review.")
    require(0 <= number < result["pages"], "Page unavailable. Refresh the review.")
    return dict(result, number=number)
