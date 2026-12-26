"""List safe files in a live checkout and read pages from one selected file."""
import codecs
from hashlib import sha256
import json
import os
import re
import stat

from file_content import BYTE_PAGE, require_regular, saved_file
from live_git import LiveRepo
from local_git import ReviewError, link, local_directory, safe_path
from snapshot import require

TEXT_PAGE = 1024 * 1024
TEXT_EDGE = 4096
# A UTF-8 character can leave three continuation bytes and a CRLF at EOF.
TEXT_TRAILER = 3 + len(b"\r\n")
SAMPLE_SIZE = 65536
MAX_SCAN_ENTRIES = 400_000
MAX_EXCLUDE_LENGTH = 8192
UNTRACKED_WARNING = "Untracked files are unavailable because Git ignore rules could not be checked safely."
STALE_WARNING = "This file is no longer available."


def digest(value):
    data = json.dumps(value, separators=(",", ":")).encode("ascii")
    return sha256(data)


def tracked_paths(repo):
    raw = repo.read("ls-files", "--cached", "--stage", "-z")
    require(raw.count(b"\0") <= MAX_SCAN_ENTRIES, "Checkout is too large.")
    files, modules = set(), set()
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

    def __init__(self, root, modules):
        local_directory(root)
        self.root = root
        self.modules = modules
        self.parents = {"": True}

    def directory(self, folder):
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

    def regular(self, name):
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

    def blocked_directories(self, repo):
        blocked, pending, children = set(), [""], []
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

    def allowed_directory(self, name):
        try:
            safe_path(name)
        except ReviewError:
            return False
        return self.directory(name)


def exists(path):
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def check_ignore(path):
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return
    require_regular(entry)


def exclusion(name):
    return "--exclude=/" + re.sub(r"([\\\[\]*?])", r"\\\1", name)


def ignored_directories(repo, folders, blocked):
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


def untracked_paths(repo, guard):
    if repo.custom_excludes:
        return None
    try:
        check_ignore(repo.common / "info" / "exclude")
        blocked = guard.blocked_directories(repo)
        excludes = tuple(exclusion(name) for name in sorted(blocked))
        require(sum(len(arg) + 1 for arg in excludes) <= MAX_EXCLUDE_LENGTH,
                "Too many unsafe directories to check untracked files.")
        repo.untracked_args = (*LiveRepo.all_untracked_args, *excludes)
        return repo.untracked()
    except (OSError, ReviewError, UnicodeError):
        return None


def page_number(number, size, capacity):
    pages = max(1, (size + capacity - 1) // capacity)
    return (number if number < pages else 0), pages


def text_boundary(data, offset, eof):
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


def text_block(source, size, number, pages):
    start = number * TEXT_PAGE
    stop = size if number + 1 == pages else start + TEXT_PAGE
    origin = max(0, start - 1)
    source.seek(origin)
    count = min(size, stop + TEXT_EDGE) - origin
    data = source.read(count)
    require(len(data) == count, "File changed during refresh. Retrying.")
    eof = origin + len(data) == size
    first = text_boundary(data, start - origin, eof)
    last = text_boundary(data, stop - origin, eof)
    return data[first:last], origin + first


def hex_lines(data, offset):
    lines = []
    for index in range(0, len(data), 16):
        row = data[index:index+16]
        printable = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in row)
        lines.append(f"{offset + index:08x}  {row.hex(' '):47}  |{printable}|")
    return lines


def text_sample(data, eof):
    if b"\0" in data:
        return False
    try:
        codecs.getincrementaldecoder("utf8")().decode(data, final=eof)
    except UnicodeDecodeError:
        return False
    return True


def read_source(repo, selected, number, memo):
    with saved_file(repo, selected["path"]) as source:
        entry = os.fstat(source.fileno())
        size = entry.st_size
        stamp = (selected["id"], entry.st_dev, entry.st_ino, entry.st_mtime_ns, entry.st_ctime_ns, size)
        sample = source.read(SAMPLE_SIZE)
        binary = memo.get("browse_binary") == stamp or not text_sample(sample, len(sample) == size)
        if not binary:
            number, pages = page_number(number, size - TEXT_TRAILER, TEXT_PAGE)
            data, offset = text_block(source, size, number, pages)
            try:
                lines = repo.text_lines(data)
            except UnicodeDecodeError:
                lines = None
            if lines is None:
                binary = True
                memo["browse_binary"] = stamp
                number = offset // BYTE_PAGE
        if binary:
            number, pages = page_number(number, size, BYTE_PAGE)
            offset = number * BYTE_PAGE
            source.seek(offset)
            data = source.read(BYTE_PAGE)
            lines = hex_lines(data, offset)
        view = "bytes" if binary else "text"
        version = digest((stamp, view, number))
        version.update(data)
        result = dict(id=selected["id"], path=selected["path"], version=version.hexdigest(),
                      size=size, lines=lines, page=number, pages=pages, view=view)
        if not size:
            result["note"] = "Empty file"
        return result


def inventory(repo, identity, stamp):
    tracked, modules = tracked_paths(repo)
    guard = SafePaths(repo.root, modules)
    untracked = untracked_paths(repo, guard)
    paths = tracked | set(untracked or ())
    require(len(paths) <= MAX_SCAN_ENTRIES, "Checkout is too large.")
    files = {}
    version = digest(stamp[1])
    for name in sorted(paths):
        if not guard.regular(name):
            continue
        key = identity.copy()
        key.update(name.encode("utf8"))
        row = dict(id=key.hexdigest()[:32], path=name)
        if name not in tracked:
            row["untracked"] = True
        files[row["id"]] = row
        version.update(key.digest())
        version.update(b"T" if name in tracked else b"U")
    return dict(stamp=stamp, files=files, modules=modules, version=version.hexdigest(), incomplete=untracked is None)


def reusable(repo, catalog, stamp, known, file_id, changes):
    """A quiet native watch can save a full walk when switching files or pages."""
    if changes is None or not catalog or catalog["stamp"] != stamp or known != catalog["version"]:
        return False
    selected = catalog["files"].get(file_id)
    if not selected:
        return False
    name = selected["path"]
    if changes and (changes != {name} or name.rpartition("/")[2].casefold() == ".gitignore"):
        return False
    if not SafePaths(repo.root, catalog["modules"]).regular(name):
        return False
    if not selected.get("untracked"):
        return True
    # User ignore rules can change outside the watched checkout. Recheck
    # just this literal name with Git before returning any untracked bytes.
    try:
        check_ignore(repo.common / "info" / "exclude")
        repo.guard_selection([name])
        repo.untracked_args = (*LiveRepo.all_untracked_args, "--", name)
        return repo.untracked() == [name]
    except (OSError, ReviewError, UnicodeError):
        return False
    finally:
        repo.untracked_args = LiveRepo.untracked_args


def browse(checkout, file_id=None, page=0, *, branch=None, known="", memo=None, changes=None):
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
    identity = digest((str(checkout.root), checkout.identity()))
    index = repo.index_stamp()
    stamp = identity.digest(), binding, index
    catalog = memo.pop("catalog", None)
    if not reusable(repo, catalog, stamp, known, file_id, changes):
        catalog = inventory(repo, identity, stamp)
    modules = catalog["modules"]
    selected = catalog["files"].get(file_id)
    warnings = [UNTRACKED_WARNING] if catalog["incomplete"] else []

    source = None
    if selected is not None:
        # A nested repo may have appeared since the listing was produced.
        try:
            fresh = SafePaths(repo.root, modules)
            if fresh.regular(selected["path"]):
                source = read_source(repo, selected, page, memo)
                if not SafePaths(repo.root, modules).regular(selected["path"]):
                    source = None
        except (OSError, ReviewError):
            pass
    if file_id is not None and source is None:
        warnings.append(STALE_WARNING)

    require(repo.index_stamp() == index, "Index changed during refresh. Retrying.")
    require(repo.branch() == binding, "The checked out branch changed. Refresh the worktree list.")
    memo["catalog"] = catalog
    result = dict(version=catalog["version"], branch=binding, source=source)
    if known != catalog["version"]:
        result["pathPrefix"] = repo.path_prefix
        result["files"] = list(catalog["files"].values())
    if warnings:
        result["warning"] = " ".join(warnings)
    return result
