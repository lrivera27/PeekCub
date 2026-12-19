"""Read two local commits and publish one private preview in the same checkout."""
import os
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from threading import Timer

MARKER = b'<!doctype html>\n<!-- PeekCub review -->\n'
# Bound both text and line counts before expanding a patch into Python and DOM objects.
MAX_INPUT = 32 * 1024 * 1024
MAX_LINES = 200_000


class ReviewError(Exception):
    pass


def read_bounded(stream, limit):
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


def safe_path(name):
    if not (isinstance(name, str) and name and len(name) <= 4096
            and not re.search(r"[:\\\x00-\x1f]", name)
            and all(part and part.casefold() != ".git" and not part.endswith((".", " "))
                    for part in name.split("/"))):
        raise ReviewError("Expected a repository-relative file name.")


def link(entry):
    return stat.S_ISLNK(entry.st_mode) or (
        getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def local_directory(root):
    """Reject remote drives and links before following any supplied directory."""
    if not root.is_absolute() or ".." in root.parts:
        raise ReviewError("Use an absolute local directory.")
    if os.name == "nt":
        import ctypes
        if (root.drive.startswith("\\\\") or any(":" in s or s.endswith((" ", ".")) for s in root.parts[1:])
                or ctypes.windll.kernel32.GetDriveTypeW(root.anchor) != 3):
            raise ReviewError("Use a local fixed drive.")
    for path in [*reversed(root.parents), root]:
        entry = path.lstat()
        if link(entry) or not stat.S_ISDIR(entry.st_mode):
            raise ReviewError("Use a local directory without links.")


def local_repo():
    store = Path.cwd() / ".git"
    local_directory(store)
    return store


def git_environment():
    # In particular, discard inherited GIT_CONFIG_*, GIT_TRACE*, GIT_DIR and proxies.
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    env.update(GIT_ALLOW_PROTOCOL="", GIT_PROTOCOL_FROM_USER="0",
               GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1", LC_ALL="C")
    return env


class Repository:
    source_limit = 8_000_000

    def __init__(self, store, *, root=None, common=None, live=False, memo=None):
        self.store = store
        self.root = root or store.parent
        common = common or store
        self.remaining = MAX_INPUT
        self.lines_left = MAX_LINES
        self.options = []
        self.working = live
        self.git = shutil.which("git")
        if not self.git or any(Path(self.git).resolve().is_relative_to(p)
                               for p in (self.root, common.parent)):
            raise ReviewError("Use an installed Git outside the checkout.")
        self.git = str(Path(self.git).resolve())
        if os.name == "nt" and Path(self.git).suffix.lower() != ".exe":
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
        # Amortize config parsing across live refreshes. Recheck actual config bytes
        # every time and retain only validation flags, never config values or names.
        if memo is None:
            memo = {}
        if memo.get("config") != config_id.digest():
            keys = self.read("config", "--no-includes", "--name-only", "-z", "--list").lower().split(b"\0")
            if any(k.endswith((b".partialclone", b".promisor", b".partialclonefilter")) for k in keys):
                raise ReviewError("A complete local checkout is required. Partial clones are unsupported.")
            memo.clear()
            memo.update(config=config_id.digest(), excludes=b"core.excludesfile" in keys,
                        autocrlf=b"core.autocrlf" in keys,
                        filters=any(k.startswith(b"filter.") and k.endswith((b".clean", b".process"))
                                    for k in keys))
        self.custom_excludes = memo["excludes"]
        self.options.extend(("-c", "core.excludesFile=" + os.devnull))
        if live and os.name == "nt" and not memo["autocrlf"]:
            # Global config is isolated. Keep Windows checkouts from reporting every CRLF as an edit.
            self.options.extend(("-c", "core.autocrlf=true"))
        if any((common / "objects/pack").glob("*.promisor")):
            raise ReviewError("A complete local checkout is required. Partial clones are unsupported.")
        # Git can execute clean filters even when external diffs and textconv are off.
        if live and memo["filters"]:
            raise ReviewError("Live review unavailable with Git clean or process filters.")

    def read(self, *args, stdin=subprocess.DEVNULL):
        # Keep commit-only diffs independent of unstaged and indexed .gitattributes.
        cwd = self.root if self.working else self.store
        cmd = [self.git, "--no-pager", "--no-replace-objects", "--git-dir=" + str(self.store),
               "--work-tree=" + str(self.root) if self.working else "--bare", "--literal-pathspecs",
               "-c", "protocol.allow=never", "-c", "core.fsmonitor=false",
               "-c", "core.untrackedCache=false",
               "-c", "core.hooksPath=" + os.devnull, "-c", "core.attributesFile=" + os.devnull,
               *self.options, *args]
        with subprocess.Popen(cmd, stdin=stdin, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=git_environment(), cwd=cwd,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
            deadline = Timer(30, child.kill)
            deadline.start()
            try:
                data = read_bounded(child.stdout, self.remaining)
                self.remaining -= len(data)
                self.lines_left -= data.count(b"\n")
                if self.remaining < 0 or self.lines_left < 0:
                    child.kill()
                    raise ReviewError("Review exceeds 32 MiB or 200,000 input lines. Compare smaller changes.")
                if child.wait():
                    raise ReviewError("Cannot read the requested local Git data. Check both revisions and the checkout.")
            finally:
                deadline.cancel()
        return data

    def commit(self, ref):
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./~^+-]*", ref) or ".." in ref:
            raise ReviewError("Expected a local revision such as main, HEAD~1 or a commit ID.")
        value = self.read("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
        if not re.fullmatch(b"[a-f0-9]{40}(?:[a-f0-9]{24})?", value):
            raise ReviewError("Cannot resolve a local commit.")
        return value.decode("ascii")

    def patch(self, base, head, *, staged=False):
        if staged:
            refs = ("--cached", "--ignore-submodules=dirty", base)
        elif head is None:
            refs = ("--ignore-submodules=all",) if base is None else ("--ignore-submodules=all", base)
        else:
            refs = ("--ignore-submodules=none", base, head)
        # Cancel diff.orderFile, which can otherwise name an unrelated path or share.
        return self.read("diff", "-O" + os.devnull, "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                         "--no-abbrev", "--raw", "-z", "--unified=0", "--inter-hunk-context=0",
                         "--submodule=short", *refs, "--")

    def base_files(self, commit, paths, *, objects=None):
        """Read immutable text in one bounded Git process per worktree refresh."""
        if not paths:
            return {}
        # A seekable list of object names avoids blocking on two full pipes.
        # Source content only travels through the bounded stdout reader.
        with tempfile.TemporaryFile() as names:
            for path in paths:
                safe_path(path)
                if objects is None:
                    target = commit + ":" + path
                else:
                    # git diff --raw supplies the exact index blob observed when
                    # the patch was read. Never resolve a moving index again.
                    target = objects.get(path, "")
                    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", target):
                        raise ReviewError("Invalid base object in the index.")
                names.write((target + "\n").encode("utf-8"))
            names.seek(0)
            data = self.read("cat-file", "--batch", stdin=names)
        result = {}
        offset = 0
        for path in paths:
            start = data.index(b"\n", offset) + 1
            header = data[offset:start-1].split()
            if len(header) != 3 or header[1] != b"blob" or not header[2].isdigit():
                raise ReviewError("Cannot read the base file.")
            end = start + int(header[2])
            if end-start > self.source_limit or data[end:end+1] != b"\n":
                raise ReviewError("A base file exceeds the review limit.")
            try:
                result[0, path] = self.text_lines(data[start:end])
            except UnicodeDecodeError:
                result[0, path] = None
            offset = end+1
        if offset != len(data):
            raise ReviewError("Unexpected base file output.")
        return result

    def source(self, commit, path):
        target = commit + ":" + path
        if int(self.read("cat-file", "-s", target)) > self.source_limit:
            raise ReviewError("The mapped file is too large.")
        return self.text_lines(self.read("cat-file", "blob", target))

    @staticmethod
    def text_lines(blob):
        if b"\0" in blob:
            raise ReviewError("Map entries must refer to text.")
        if not blob:
            return []
        return [line.removesuffix(b"\r").decode("utf-8")
                for line in blob.removesuffix(b"\n").split(b"\n")]


def check_destination(file):
    if not os.path.lexists(file):
        return
    entry = file.lstat()
    if link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
        raise ReviewError("Refusing an unsafe preview destination.")
    with file.open("rb") as existing:
        if existing.read(len(MARKER)) != MARKER:
            raise ReviewError("The preview filename is occupied by another file.")


def clear(store):
    target = store / "peekcub.html"
    check_destination(target)
    target.unlink(missing_ok=True)
    # A killed writer cannot run finally. Only remove a marked, single-file stage.
    for stage in store.glob("peekcub-????????"):
        entry = stage.lstat()
        if link(entry) or not stat.S_ISDIR(entry.st_mode):
            continue
        item = stage / "review"
        if list(stage.iterdir()) != [item]:
            continue
        try:
            check_destination(item)
        except ReviewError:
            continue
        item.unlink()
        stage.rmdir()


def publish(store, html):
    if os.name == "nt" and sys.version_info < (3, 13):
        raise ReviewError("Private Windows previews require Python 3.13 or newer.")
    target = store / "peekcub.html"
    check_destination(target)
    # Python 3.13+ creates 0700 directories with a private Windows ACL too.
    # Rename on the same volume so the staged file keeps its access rules.
    stage = Path(tempfile.mkdtemp(prefix="peekcub-", dir=store))
    item = stage / "review"
    try:
        with open(item, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as fp:
            fp.write(MARKER + html)
            fp.flush()
            os.fsync(fp.fileno())
        check_destination(target)
        os.replace(item, target)
    finally:
        item.unlink(missing_ok=True)
        stage.rmdir()
    return target
