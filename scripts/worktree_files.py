"""List safe files in a live checkout and read pages from one selected file."""
import codecs
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from typing import BinaryIO, Final, NotRequired, TypeAlias, TypedDict

from file_content import BYTE_PAGE, require_regular, saved_file
from live_git import Checkout, LiveRepo
from local_git import ReviewError, link, local_directory, safe_path
from local_watch import IndexStamp
from snapshot import require
from encoded_text import encoding_name, decode_text, structured_file, wide_encoding

TEXT_PAGE: Final = 1024 * 1024
TEXT_EDGE: Final = 4096
# A UTF-8 character can leave three continuation bytes and a CRLF at EOF.
TEXT_TRAILER: Final = 3 + len(b"\r\n")
WIDE_TRAILER: Final = 2 + len("\r\n".encode("utf-16-le"))
SAMPLE_SIZE: Final = 65536
MAX_SCAN_ENTRIES: Final = 400_000
MAX_EXCLUDE_LENGTH: Final = 8192
UNTRACKED_WARNING: Final = "Untracked files are unavailable because Git ignore rules could not be checked safely."
STALE_WARNING: Final = "This file is no longer available."


InventoryStamp: TypeAlias = tuple[bytes, str, IndexStamp | None]
SourceStamp: TypeAlias = tuple[str, int, int, int, int, int]


class FileRow(TypedDict):
    id: str
    path: str
    untracked: NotRequired[bool]


class FileSource(TypedDict):
    id: str
    path: str
    version: str
    size: int
    lines: list[str]
    page: int
    pages: int
    view: str
    revision: NotRequired[str]
    encoding: NotRequired[str]
    note: NotRequired[str]


class FileListing(TypedDict):
    version: str
    branch: str
    source: FileSource | None
    pathPrefix: NotRequired[str]
    files: NotRequired[list[FileRow]]
    warning: NotRequired[str]


@dataclass(frozen=True, slots=True)
class Catalog:
    stamp: InventoryStamp
    files: dict[str, FileRow]
    modules: set[str]
    version: str
    incomplete: bool


def _encoded(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode("ascii")


def tracked_paths(repo: LiveRepo) -> tuple[set[str], set[str]]:
    raw = repo.read("ls-files", "--cached", "--stage", "-z")
    require(raw.count(b"\0") <= MAX_SCAN_ENTRIES, "Checkout is too large.")
    files: set[str] = set()
    modules: set[str] = set()
    for row in raw.split(b"\0"):
        meta, _, path = row.partition(b"\t")
        mode = meta.partition(b" ")[0]
        try:
            name = path.decode("utf8")
        except UnicodeDecodeError:
            continue
        if mode == b"160000":
            modules.add(os.path.normcase(name))
        elif mode in (b"100644", b"100755"):
            files.add(name)
    return files, modules


class SafePaths:
    """Validate parents before inspecting descendants, including directories Git would traverse."""

    def __init__(self, root: Path, modules: set[str]) -> None:
        local_directory(root)
        self.root = root
        self.modules = modules
        self.parents: dict[str, bool] = {"": True}

    def directory(self, folder: str) -> bool:
        if os.path.normcase(folder) in self.modules:
            return False
        path = self.root / folder
        try:
            entry = path.lstat()
            if link(entry) or not stat.S_ISDIR(entry.st_mode):
                return False
            # A bare nested repository also contains Git metadata at its root.
            if exists(path / ".git"):
                return False
            bare = all(exists(path / name) for name in ("HEAD", "objects", "refs"))
            return not bare
        except OSError:
            return False

    def regular(self, name: str) -> bool:
        try:
            safe_path(name)
            parent = ""
            for part in name.split("/")[:-1]:
                parent = parent + "/" + part if parent else part
                if parent not in self.parents:
                    self.parents[parent] = self.directory(parent)
                if not self.parents[parent]:
                    return False
            require_regular((self.root / name).lstat())
        except (OSError, ReviewError):
            return False
        return True

    def blocked_directories(self, repo: LiveRepo) -> set[str]:
        blocked: set[str] = set()
        pending = [""]
        children: list[str] = []
        remaining = MAX_SCAN_ENTRIES
        # Batch the first three levels (e.g. node_modules or src/project/bin).
        batches = 3
        while pending or children:
            if not pending:
                pending, children = children, []
                candidates = [name for name in pending if self.allowed_directory(name)]
                blocked.update(ignored_directories(repo, candidates, blocked))
                batches -= 1
            folder = pending.pop()
            if folder in blocked:
                continue
            # Recheck just before descending, even after a successful Git probe.
            if folder and not self.allowed_directory(folder):
                blocked.add(folder)
                continue
            path = self.root / folder
            try:
                check_ignore(path / ".gitignore")
                with os.scandir(path) as entries:
                    for entry in entries:
                        remaining -= 1
                        require(remaining >= 0, "Checkout is too large to check untracked files.")
                        if entry.name.casefold() == ".git":
                            continue
                        name = folder + "/" + entry.name if folder else entry.name
                        if entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                            (children if batches else pending).append(name)
            except (OSError, ReviewError):
                if not folder or remaining < 0:
                    raise
                blocked.add(folder)
        return blocked

    def allowed_directory(self, name: str) -> bool:
        try:
            safe_path(name)
        except ReviewError:
            return False
        return self.directory(name)


def exists(path: Path) -> bool:
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def check_ignore(path: Path) -> None:
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return
    require_regular(entry)


def exclusion(name: str) -> str:
    return "--exclude=/" + re.sub(r"([\\\[\]*?])", r"\\\1", name)


def ignored_directories(repo: LiveRepo, folders: list[str], blocked: set[str]) -> set[str]:
    # Keep skipped directories out of the later ls-files walk even if an
    # ignore rule changes. Fall back if the literal exclusions might not fit.
    if not folders or sum(len(exclusion(name)) + 1 for name in (*blocked, *folders)) > MAX_EXCLUDE_LENGTH:
        return set()
    # check-ignore rejects Git's global literal pathspec flag. The names are
    # validated (no colons or newlines) and ./ prevents option interpretation.
    names = ["./" + name for name in folders]
    try:
        raw = repo.read("--no-literal-pathspecs", "-c", "core.quotePath=false",
                        "check-ignore", "--no-index", "--", *names)
        matches = set(raw.decode("utf8").split("\n"))
    except (OSError, ReviewError, UnicodeError):
        return set()  # A batch without ignored directories also exits nonzero.
    return {name for name in folders if "./" + name in matches}


def untracked_paths(repo: LiveRepo, guard: SafePaths) -> list[str] | None:
    if repo.custom_excludes:
        return None
    try:
        check_ignore(repo.common / "info" / "exclude")
        blocked = guard.blocked_directories(repo)
        excludes = tuple(exclusion(name) for name in sorted(blocked))
        require(sum(len(arg) + 1 for arg in excludes) <= MAX_EXCLUDE_LENGTH,
                "Too many unsafe directories to check untracked files.")
        return _untracked(repo, excludes)
    except (OSError, ReviewError, UnicodeError):
        return None


def _untracked(repo: LiveRepo, options: tuple[str, ...]) -> list[str] | None:
    # Keep Git's second pass for user excludes on the same literal selection.
    original = repo.untracked_args
    try:
        repo.untracked_args = (*LiveRepo.all_untracked_args, *options)
        return repo.untracked()
    finally:
        repo.untracked_args = original


def page_number(number: int, size: int, capacity: int) -> tuple[int, int]:
    pages = max(1, (size + capacity - 1) // capacity)
    return (number if number < pages else 0), pages


def text_boundary(data: bytes, offset: int, eof: bool) -> int:
    """Prefer complete lines and always leave multibyte characters intact."""
    if offset == 0 or offset == len(data) or data[offset - 1] == 10:
        return offset
    newline = data.find(b"\n", offset, offset + TEXT_EDGE)
    if newline >= 0 and (not eof or newline + 1 < len(data)):
        return newline + 1
    search_end = min(len(data), offset + 3)
    while offset < search_end and data[offset] & 0xc0 == 0x80:
        offset += 1
    return offset


def wide_boundary(data: bytes, offset: int, eof: bool, codec: str) -> int:
    """A UTF-16 page must start on a complete code point, preferably after a newline."""
    if offset == 0 or offset == len(data):
        return offset
    newline = "\n".encode(codec)
    if data[offset-2:offset] == newline:
        return offset
    for at in range(offset, min(len(data), offset + TEXT_EDGE) - 1, 2):
        if data[at:at+2] == newline and (not eof or at+2 < len(data)):
            return at+2
    order = "little" if codec == "utf-16-le" else "big"
    previous = int.from_bytes(data[offset-2:offset], order)
    return offset+2 if 0xd800 <= previous <= 0xdbff else offset


def text_block(source: BinaryIO, size: int, number: int, pages: int,
               codec: str | None = None) -> tuple[bytes, int]:
    start = number * TEXT_PAGE
    stop = size if number + 1 == pages else start + TEXT_PAGE
    origin = max(0, start - (2 if codec else 1))
    source.seek(origin)
    count = min(size, stop + TEXT_EDGE) - origin
    data = source.read(count)
    require(len(data) == count, "File changed during refresh. Retrying.")
    eof = origin + len(data) == size
    if codec:
        first = wide_boundary(data, start - origin, eof, codec)
        last = wide_boundary(data, stop - origin, eof, codec)
        return data[first:last], origin + first
    first = text_boundary(data, start - origin, eof)
    last = text_boundary(data, stop - origin, eof)
    return data[first:last], origin + first


def hex_lines(data: bytes, offset: int) -> list[str]:
    lines = []
    for index in range(0, len(data), 16):
        row = data[index:index+16]
        printable = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in row)
        lines.append(f"{offset + index:08x}  {row.hex(' '):47}  |{printable}|")
    return lines


def text_sample(data: bytes, eof: bool) -> bool:
    if b"\0" in data:
        return False
    try:
        codecs.getincrementaldecoder("utf8")().decode(data, final=eof)
    except UnicodeDecodeError:
        return False
    return True


def read_source(repo: LiveRepo, selected: FileRow, number: int, binary_hint: object) -> tuple[FileSource,
                SourceStamp | None]:
    with saved_file(repo, selected["path"]) as source:
        entry = os.fstat(source.fileno())
        size = entry.st_size
        stamp = (selected["id"], entry.st_dev, entry.st_ino, entry.st_mtime_ns, entry.st_ctime_ns, size)
        sample = source.read(SAMPLE_SIZE)
        codec = wide_encoding(sample) if structured_file(selected["path"]) else None
        binary = binary_hint == stamp or not codec and not text_sample(sample, len(sample) == size)
        discovered: SourceStamp | None = None
        lines: list[str] | None = None
        if not binary:
            trailer = WIDE_TRAILER if codec else TEXT_TRAILER
            number, pages = page_number(number, size - trailer, TEXT_PAGE)
            data, offset = text_block(source, size, number, pages, codec)
            try:
                text = decode_text(data, codec, first=offset == 0).encode("utf8") if codec else data
                lines = repo.text_lines(text)
            except UnicodeError:
                lines = None
        if not binary and lines is None:
            discovered = stamp
            number = offset // BYTE_PAGE
        if lines is None:
            number, pages = page_number(number, size, BYTE_PAGE)
            offset = number * BYTE_PAGE
            source.seek(offset)
            data = source.read(BYTE_PAGE)
            lines = hex_lines(data, offset)
            view = "bytes"
        else:
            view = "text"
        version = sha256(_encoded((stamp, view, number)))
        version.update(data)
        result = FileSource(id=selected["id"], path=selected["path"], version=version.hexdigest(),
                            size=size, lines=lines, page=number, pages=pages, view=view)
        # Adjacent text pages share a revision, but keep distinct content versions.
        if view == "text" and pages > 1:
            result["revision"] = sha256(_encoded(stamp)).hexdigest()
        if view == "text" and codec:
            result["encoding"] = encoding_name(codec)
        if not size:
            result["note"] = "Empty file"
        return result, discovered


def inventory(repo: LiveRepo, identity_data: bytes, stamp: InventoryStamp) -> Catalog:
    tracked, modules = tracked_paths(repo)
    guard = SafePaths(repo.root, modules)
    untracked = untracked_paths(repo, guard)
    paths = tracked | set(untracked or ())
    require(len(paths) <= MAX_SCAN_ENTRIES, "Checkout is too large.")
    files: dict[str, FileRow] = {}
    identity = sha256(identity_data)
    version = sha256(_encoded(stamp[1]))
    for name in sorted(paths):
        if not guard.regular(name):
            continue
        key = identity.copy()
        key.update(name.encode("utf8"))
        row = FileRow(id=key.hexdigest()[:32], path=name)
        if name not in tracked:
            row["untracked"] = True
        files[row["id"]] = row
        version.update(key.digest())
        version.update(b"T" if name in tracked else b"U")
    return Catalog(stamp, files, modules, version.hexdigest(), untracked is None)


def reusable(repo: LiveRepo, catalog: Catalog, stamp: InventoryStamp, known: str,
             file_id: str | None, changes: set[str] | None) -> bool:
    """A quiet native watch can save a full walk when switching files or pages."""
    if changes is None or file_id is None or catalog.stamp != stamp or known != catalog.version:
        return False
    selected = catalog.files.get(file_id)
    if not selected:
        return False
    name = selected["path"]
    if changes and (changes != {name} or name.rpartition("/")[2].casefold() == ".gitignore"):
        return False
    if not SafePaths(repo.root, catalog.modules).regular(name):
        return False
    if not selected.get("untracked"):
        return True
    # User ignore rules can change outside the watched checkout. Recheck
    # just this literal name with Git before returning any untracked bytes.
    try:
        check_ignore(repo.common / "info" / "exclude")
        repo.guard_selection([name])
        return _untracked(repo, ("--", name)) == [name]
    except (OSError, ReviewError, UnicodeError):
        return False


def browse(checkout: Checkout, file_id: str | None = None, page: int = 0, *, branch: str | None = None,
           known: str = "", memo: dict[str, object] | None = None, changes: set[str] | None = None) -> FileListing:
    """Return fresh file metadata and optional source for a worktree-bound ID."""
    require(file_id is None or isinstance(file_id, str) and re.fullmatch(r"[0-9a-f]{32}", file_id),
            "Invalid file selection.")
    require(type(page) is int and page >= 0, "Invalid file page.")
    require(isinstance(known, str) and (not known or re.fullmatch(r"[0-9a-f]{64}", known)),
            "Invalid file inventory version.")
    if memo is None:
        memo = {}
    repo = LiveRepo(checkout, memo=memo)
    binding = repo.branch()
    require(branch is None or binding == branch, "The checked out branch changed. Refresh the worktree list.")
    identity = _encoded((str(checkout.root), checkout.identity()))
    index = repo.index_stamp()
    stamp = sha256(identity).digest(), binding, index
    catalog = memo.pop("catalog", None)
    if not isinstance(catalog, Catalog) or not reusable(repo, catalog, stamp, known, file_id, changes):
        catalog = inventory(repo, identity, stamp)
    selected = catalog.files.get(file_id) if file_id is not None else None
    warnings = [UNTRACKED_WARNING] if catalog.incomplete else []

    source, discovered = _selected_source(repo, selected, catalog.modules, page, memo.get("browse_binary"))
    if discovered is not None:
        memo["browse_binary"] = discovered
    if file_id is not None and source is None:
        warnings.append(STALE_WARNING)

    require(repo.index_stamp() == index, "Index changed during refresh. Retrying.")
    require(repo.branch() == binding, "The checked out branch changed. Refresh the worktree list.")
    memo["catalog"] = catalog
    result = FileListing(version=catalog.version, branch=binding, source=source)
    if known != catalog.version:
        result["pathPrefix"] = repo.path_prefix
        result["files"] = list(catalog.files.values())
    if warnings:
        result["warning"] = " ".join(warnings)
    return result


def _selected_source(repo: LiveRepo, selected: FileRow | None, modules: set[str], page: int,
                     binary_hint: object) -> tuple[FileSource | None, SourceStamp | None]:
    if selected is None:
        return None, None
    # A nested repo may appear after discovery or during a read.
    try:
        if not SafePaths(repo.root, modules).regular(selected["path"]):
            return None, None
        source, discovered = read_source(repo, selected, page, binary_hint)
        if not SafePaths(repo.root, modules).regular(selected["path"]):
            return None, discovered
        return source, discovered
    except (OSError, ReviewError):
        return None, None
