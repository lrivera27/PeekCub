"""Read a worktree with local Git, bounded input and no checkout writes."""
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
import filecmp
from functools import lru_cache
import os
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from threading import Lock, Timer
from typing import BinaryIO, Final, TypedDict

# Bound both text and line counts before expanding a patch into Python and DOM objects.
MAX_INPUT: Final = 32 * 1024 * 1024
MAX_LINES: Final = 200_000


class ReviewError(Exception):
    pass


class ReviewLimit(ReviewError):
    """Switch to a bounded view without losing the list of changed paths."""


def read_bounded(stream: BinaryIO, limit: int) -> bytes:
    """Read through the first excess byte without allocating the entire budget."""
    # Windows can touch all pages of a requested pipe buffer, even for a
    # 40-byte object ID. Keep the temporary read to a conventional 64 KiB.
    output = BytesIO()
    while output.tell() <= limit:
        part = stream.read(min(64 * 1024, limit + 1 - output.tell()))
        if not part:
            break
        output.write(part)
    return output.getvalue()


def safe_path(name: object) -> None:
    if not (isinstance(name, str) and name and len(name) <= 4096
            and not re.search(r"[:\\\x00-\x1f]", name)
            and all(part and part.casefold() != ".git" and not part.endswith((".", " "))
                    for part in name.split("/"))):
        raise ReviewError("Expected a repository-relative file name.")


def link(entry: os.stat_result) -> bool:
    return stat.S_ISLNK(entry.st_mode) or bool(
        getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def local_directory(root: Path) -> None:
    """Reject remote drives and links before following any supplied directory."""
    if not root.is_absolute() or ".." in root.parts:
        raise ReviewError("Use an absolute local directory.")
    if os.name == "nt":
        _check_fixed_drive(root)
    # Check from the anchor down without rebuilding every Path ancestor
    # twice per new file. Never cache the result of a filesystem check.
    prefix = ""
    for part in root.parts:
        prefix = os.path.join(prefix, part)
        entry = os.lstat(prefix)
        if link(entry) or not stat.S_ISDIR(entry.st_mode):
            raise ReviewError("Use a local directory without links.")


def _check_fixed_drive(root: Path) -> None:
    import ctypes
    if (root.drive.startswith("\\\\") or any(":" in s or s.endswith((" ", ".")) for s in root.parts[1:])
            or ctypes.windll.kernel32.GetDriveTypeW(root.anchor) != 3):
        raise ReviewError("Use a local fixed drive.")


def git_environment() -> dict[str, str]:
    # In particular, discard inherited GIT_CONFIG_*, GIT_TRACE*, GIT_DIR and proxies.
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    env.update(GIT_ALLOW_PROTOCOL="", GIT_PROTOCOL_FROM_USER="0",
               GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1", LC_ALL="C")
    return env


_probe_lock: Final = Lock()


@lru_cache(maxsize=4)
def git_exec_path(launcher: Path) -> Path:
    raw = subprocess.check_output([launcher, "--exec-path"], cwd=launcher.parent, env=git_environment(),
                                  stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return Path(raw.decode("utf8").strip())


def windows_git(launcher: Path, checkouts: Iterable[Path]) -> Path:
    """Skip the extra launcher process only for a matching Git for Windows installation."""
    home = launcher.parent.parent
    if (launcher.name.lower() != "git.exe" or launcher.parent.name.lower() not in ("cmd", "bin") or
            home.name.lower() != "git" or any(folder.is_relative_to(home) for folder in checkouts)):
        return launcher
    try:
        with _probe_lock:
            core = git_exec_path(launcher)
        if not any(core == home / arch / "libexec" / "git-core" for arch in ("mingw64", "mingw32", "clangarm64")):
            return launcher
        # The bin copy can have hard-linked aliases. Run only the independent
        # copy in Git's own reported directory, after comparing their bytes.
        binary = core.parent.parent / "bin" / "git.exe"
        candidate = core / "git.exe"
        for path in (candidate, binary):
            local_directory(path.parent)
            entry = path.lstat()
            if link(entry) or not stat.S_ISREG(entry.st_mode) or (path == candidate and entry.st_nlink != 1):
                return launcher
        if filecmp.cmp(candidate, binary, shallow=False):
            return candidate
    except (OSError, ValueError, ReviewError, subprocess.SubprocessError):
        pass
    return launcher


class Configuration(TypedDict, total=False):
    config: bytes
    excludes: bool
    autocrlf: bool
    filters: bool


class Repository:
    source_limit: int = 8_000_000

    def __init__(self, store: Path, *, root: Path, common: Path, memo: Configuration | None = None) -> None:
        self.store = store
        self.root = root
        self.remaining = MAX_INPUT
        self.lines_left = MAX_LINES
        self.metadata_left = MAX_INPUT
        self.options: list[str] = []
        installed = shutil.which("git")
        launcher = Path(installed).resolve() if installed else None
        checkouts = self.root, common.parent
        if not launcher or any(launcher.is_relative_to(p) for p in checkouts):
            raise ReviewError("Use an installed Git outside the checkout.")
        if os.name == "nt" and launcher.suffix.lower() != ".exe":
            raise ReviewError("Use the installed Git executable.")
        for directory in {store, common}:
            for name in ("objects", "objects/info", "objects/pack", "refs", "HEAD", "config",
                         "config.worktree", "packed-refs", "info", "info/attributes",
                         "info/exclude", "commondir", "index"):
                path = directory / name
                if os.path.lexists(path) and link(path.lstat()):
                    raise ReviewError("Linked Git metadata is unsupported.")
        # Refuse alternate object stores and config includes before running Git.
        for name in ("commondir", "objects/info/alternates", "objects/info/http-alternates"):
            if os.path.lexists(common / name):
                raise ReviewError("Use a self-contained checkout.")
        # Flag validation is scoped to the common repository and the exact
        # configuration layers. Sibling checkouts often have byte-identical
        # config.worktree files; their absolute paths are not configuration.
        config_id = sha256(os.fsencode(common))
        layers = dict.fromkeys((common / "config", common / "config.worktree", store / "config.worktree"))
        for layer, path in enumerate(layers):
            if not path.exists():
                continue
            config = path.read_bytes().removeprefix(b"\xef\xbb\xbf")
            config_id.update(bytes([layer]) + len(config).to_bytes(8, "big") + config)
            if re.search(rb"(?im)^\s*\[\s*include(?:if)?\b", config):
                raise ReviewError("A checkout with Git config includes is unsupported.")
            if re.search(rb"(?im)^\s*(?:partialclone(?:filter)?|promisor)\b", config):
                raise ReviewError("A complete local checkout is required. Partial clones are unsupported.")
        self.git = str(windows_git(launcher, checkouts) if os.name == "nt" else launcher)
        # Amortize config parsing across live refreshes. Recheck actual config bytes
        # every time and retain only validation flags, never config values or names.
        if memo is None:
            memo = {}
        if memo.get("config") != config_id.digest():
            flags = self._configuration(config_id.digest())
            memo.clear()
            memo.update(flags)
        self.custom_excludes = bool(memo["excludes"])
        self.options.extend(("-c", "core.excludesFile=" + os.devnull))
        if os.name == "nt" and not memo["autocrlf"]:
            # Global config is isolated. Keep Windows checkouts from reporting every CRLF as an edit.
            self.options.extend(("-c", "core.autocrlf=true"))
        if any((common / "objects/pack").glob("*.promisor")):
            raise ReviewError("A complete local checkout is required. Partial clones are unsupported.")
        # Git can execute clean filters even when external diffs and textconv are off.
        if memo["filters"]:
            raise ReviewError("Live review unavailable with Git clean or process filters.")

    def _configuration(self, digest: bytes) -> Configuration:
        keys = self.read("config", "--no-includes", "--name-only", "-z", "--list").lower().split(b"\0")
        if any(k.endswith((b".partialclone", b".promisor", b".partialclonefilter")) for k in keys):
            raise ReviewError("A complete local checkout is required. Partial clones are unsupported.")
        return Configuration(config=digest, excludes=b"core.excludesfile" in keys, autocrlf=b"core.autocrlf" in keys,
                    filters=any(k.startswith(b"filter.") and k.endswith((b".clean", b".process")) for k in keys))

    @contextmanager
    def stream(self, *args: str, stdin: int | BinaryIO = subprocess.DEVNULL, objects_only: bool = False,
               index_file: str | None = None) -> Iterator[BinaryIO]:
        cmd = [self.git, "--no-pager", "--no-replace-objects", "--git-dir=" + str(self.store),
               "--bare" if objects_only else "--work-tree=" + str(self.root), "--literal-pathspecs",
               "-c", "protocol.allow=never", "-c", "core.fsmonitor=false",
               # Git diff can refresh and replace the index even when optional locks are off.
               "-c", "core.untrackedCache=false", "-c", "diff.autoRefreshIndex=false",
               "-c", "core.hooksPath=" + os.devnull, "-c", "core.attributesFile=" + os.devnull,
               *self.options, *args]
        env = git_environment()
        if index_file is not None:
            env["GIT_INDEX_FILE"] = str(index_file)
        with subprocess.Popen(cmd, stdin=stdin, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env, cwd=self.store if objects_only else self.root,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
            deadline = Timer(30, child.kill)
            deadline.start()
            try:
                assert child.stdout is not None
                yield child.stdout
                if child.wait():
                    raise ReviewError("Cannot read the requested local Git data. Check both revisions and the checkout.")
            finally:
                deadline.cancel()
                if child.poll() is None:
                    child.kill()

    def metadata(self, stream: BinaryIO) -> bytes:
        data = read_bounded(stream, self.metadata_left)
        if len(data) > self.metadata_left:
            raise ReviewError("Git returned more metadata than can be verified in one scan.")
        self.metadata_left -= len(data)
        return data

    def read_together(self, *, objects_only: bool = False, **commands: Sequence[str]) -> dict[str, bytes]:
        # Independent, read-only Git queries can start together. Each writes
        # to its own bounded pipe. Drain in order against one shared budget
        # and check every exit code before the caller sees any results.
        with ExitStack() as stack:
            outputs = {name: stack.enter_context(self.stream(*args, objects_only=objects_only))
                       for name, args in commands.items()}
            return {name: self.metadata(stream) for name, stream in outputs.items()}

    def read(self, *args: str, stdin: int | BinaryIO = subprocess.DEVNULL, objects_only: bool = False,
             content: bool = False, index_file: str | None = None) -> bytes:
        # Filling the inline view must never consume the space needed to list
        # paths, read staged metadata, or verify HEAD at the end of a scan.
        with self.stream(*args, stdin=stdin, objects_only=objects_only, index_file=index_file) as output:
            if not content:
                return self.metadata(output)
            data = read_bounded(output, self.remaining)
            self._charge(len(data), data.count(b"\n"))
        return data

    def _charge(self, size: int, lines: int) -> None:
        if size > self.remaining or lines > self.lines_left:
            raise ReviewLimit("This content needs a paged view.")
        self.remaining -= size
        self.lines_left -= lines

    def head(self) -> str:
        value = self.read("rev-parse", "--verify", "--end-of-options", "HEAD^{commit}").strip()
        return self._commit_id(value)

    def resolve_commit(self, ref: object) -> str:
        if (not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./@+~^\-]{0,199}", ref)
                or ".." in ref):
            raise ReviewError("Enter a local commit ID, branch, tag, or HEAD revision.")
        try:
            value = self.read("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
        except ReviewError as exc:
            raise ReviewError("Cannot find that commit locally. Check the revision and worktree.") from exc
        return self._commit_id(value)

    @staticmethod
    def _commit_id(value: bytes) -> str:
        if not re.fullmatch(b"[a-f0-9]{40}(?:[a-f0-9]{24})?", value):
            raise ReviewError("Cannot resolve a local commit.")
        return value.decode("ascii")

    def diff_options(self) -> tuple[str, ...]:
        # Cancel diff.orderFile, which can otherwise name an unrelated path or share.
        return ("-O" + os.devnull, "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                "--no-abbrev", "--full-index", "--no-relative", "--submodule=short")

    def diff_args(self, base: str | None, *options: str, staged: bool = False,
                  end: str | None = None) -> tuple[str, ...]:
        if base is None and (end is not None or staged):
            raise ReviewError("Choose a starting revision for this comparison.")
        refs: tuple[str, ...]
        if base is None:
            refs = ("--ignore-submodules=all",)
        elif end is not None:
            refs = ("--ignore-submodules=none", base, end)
        elif staged:
            refs = ("--cached", "--ignore-submodules=dirty", base)
        else:
            refs = ("--ignore-submodules=all", base)
        return ("diff", *self.diff_options(), *options, *refs, "--")

    @contextmanager
    def recreated_index(self, replacements: Mapping[str, tuple[str, str]]) -> Iterator[str | None]:
        """Restore deleted baseline entries only in a disposable index, including for later pages."""
        if not replacements:
            yield None
            return
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as entries:
            index = os.path.join(folder, "index")
            for name, (mode, oid) in sorted(replacements.items()):
                safe_path(name)
                entries.write(f"{mode} {oid}\t{name}\0".encode())
            entries.seek(0)
            self.read("-c", "core.splitIndex=false", "update-index", "-z", "--index-info",
                      stdin=entries, index_file=index)
            yield index

    def patch(self, base: str | None, *, staged: bool = False, end: str | None = None,
              index_file: str | None = None, paths: Iterable[str] = (), numstat: bool = True) -> bytes:
        counts = ("--numstat",) if numstat else ()
        args = self.diff_args(base, "--raw", *counts, "-z", "--unified=0", "--inter-hunk-context=0",
                              staged=staged, end=end)
        return self.read(*args, *paths, objects_only=end is not None, content=True, index_file=index_file)

    def base_files(self, objects: Mapping[str, str]) -> dict[str, list[str] | None]:
        """Read immutable text in one bounded Git process per worktree refresh."""
        for path in objects:
            safe_path(path)
        blobs: dict[str, list[str] | None] = {}
        for oid, data in self.blobs(objects.values()):
            try:
                blobs[oid] = self.text_lines(data) if data is not None else None
            except UnicodeDecodeError:
                blobs[oid] = None
        return {path: blobs[oid] for path, oid in objects.items()}

    def blobs(self, objects: Iterable[str]) -> Iterator[tuple[str, bytes | None]]:
        """Read a bounded batch of exact blob IDs, once per distinct object."""
        # --raw already resolved the exact source blob on both tree and index
        # comparisons. Never walk the tree again for every path or reread a
        # moving index. A seekable input also avoids blocking on two full pipes.
        copies: dict[str, int] = {}
        for oid in objects:
            if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", oid):
                raise ReviewError("Invalid base object in Git diff.")
            copies[oid] = copies.get(oid, 0) + 1
        if not copies:
            return
        with tempfile.TemporaryFile() as names:
            for oid in copies:
                names.write((oid + "\n").encode("ascii"))
            names.seek(0)
            data = self.read("cat-file", "--batch", "--buffer", stdin=names, content=True, objects_only=True)
        offset = 0
        for oid, count in copies.items():
            start = data.index(b"\n", offset) + 1
            header = data[offset:start-1].split()
            if (len(header) != 3 or header[0] != oid.encode("ascii")
                    or header[1] != b"blob" or not header[2].isdigit()):
                raise ReviewError("Cannot read the base file.")
            end = start + int(header[2])
            if data[end:end+1] != b"\n":
                raise ReviewError("Incomplete base file.")
            # Git only needs to read a shared blob once. The browser still
            # receives one copy per path, so charge the full expanded size.
            if count > 1:
                extra = (count - 1) * (end + 1 - offset)
                lines = (count - 1) * data.count(b"\n", offset, end + 1)
                self._charge(extra, lines)
            yield oid, data[start:end] if end-start <= self.source_limit else None
            offset = end+1
        if offset != len(data):
            raise ReviewError("Unexpected base file output.")

    @staticmethod
    def text_lines(blob: bytes) -> list[str] | None:
        if b"\0" in blob:
            return None
        if not blob:
            return []
        return [line.removesuffix(b"\r").decode("utf-8")
                for line in blob.removesuffix(b"\n").split(b"\n")]
