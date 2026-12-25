"""Install a user-selected official PeekCub revision. Never use the project being reviewed."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from threading import Timer
import time
from zipfile import BadZipFile, ZipFile
import zlib

from app_updates import InstallError, WINDOW, _command, _environment, _fetch, _local, source_build
from build_app import package
from local_git import ReviewError, link, local_directory


def _require(condition, reason):
    if not condition:
        raise InstallError(reason)


def _fetch_release(directory, current, latest, cancelled):
    """Use a new private object store. Check both the clicked ID and its ancestry again."""
    try:
        tip = _fetch(directory, "main", cancelled, full=True)
        _require(tip == latest, "A newer version appeared. Check again to review it before updating.")
        _local(directory, "merge-base", "--is-ancestor", current, latest)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError("Couldn’t verify the update from GitHub. Check your connection and try again.") from exc


def _candidate(directory, latest, path):
    """Build from commit data with the running app's packer. No checkout or downloaded build scripts."""
    source = directory / "snapshot.zip"
    try:
        _local(directory, "archive", "--format=zip", "-0", "--output=" + str(source), latest, "--",
               "scripts", "assets", "peekcub/SKILL.md")
    except subprocess.CalledProcessError as exc:
        raise InstallError("Couldn’t extract the app files for this version. "
                           "Check for a newer update or download a fresh PeekCub build.") from exc
    try:
        with ZipFile(source) as archive:
            _require(sum(i.file_size for i in archive.infolist()) <= 16 * 1024 * 1024,
                     "This update exceeds the portable app’s size limit.")
            def read(name):
                obj = archive.getinfo(name)
                mode = obj.external_attr >> 16
                if obj.is_dir() or (mode and not stat.S_ISREG(mode)):
                    raise ValueError("Expected a regular Git file")
                return archive.read(obj)

            package(path, read, (latest, "main"))
        with ZipFile(path) as app:
            _require(app.testzip() is None and b'id="diffPanes"' in app.read("viewer.html"),
                     "The new viewer is incomplete. Your current copy is unchanged.")
    except (BadZipFile, SyntaxError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise InstallError("This update needs a newer package format. Download a fresh PeekCub build.") from exc


def _clean_main(root, revision):
    _require((root / ".git").is_dir() and not link((root / ".git").lstat())
             and source_build(root) == (revision, "main")
             and _local(root, "symbolic-ref", "--quiet", "--short", "HEAD") == "main",
             "Update from the original PeekCub main checkout. This copy has moved or changed.")
    pending = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-apply", "rebase-merge",
               "BISECT_LOG", "sequencer", "index.lock")
    _require(not any((root / ".git" / name).exists() for name in pending)
             and not _local(root, "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=normal"),
             "The PeekCub checkout has local changes or a Git operation in progress. Finish it before updating.")


def _advance_source(root, directory, current, latest, cancelled):
    # Copy the verified objects from the temporary bare repo without using
    # an origin URL from the checkout, invoking hooks or writing FETCH_HEAD.
    env = _environment()
    env["GIT_ALLOW_PROTOCOL"] = "file"
    subprocess.run(_command("fetch", "--quiet", "--no-auto-gc", "--no-write-fetch-head", "--no-tags",
                            "--no-recurse-submodules", str(directory), "refs/peekcub/latest"),
                   cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=True, timeout=25, creationflags=WINDOW)
    _clean_main(root, current)
    _require(not cancelled.is_set(), "Update cancelled.")
    _local(root, "merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", "--no-edit", latest)
    _require(_local(root, "rev-parse", "--verify", "HEAD") == latest, "Couldn’t confirm the new checkout.")
    # Keep Git's ahead/behind display correct if origin/main was at the old
    # version. Do not overwrite a different value fetched by another client.
    try:
        _local(root, "update-ref", "refs/remotes/origin/main", latest, current)
    except (OSError, subprocess.SubprocessError):
        pass


def _archive_id(path):
    entry = path.lstat()
    _require(stat.S_ISREG(entry.st_mode) and not link(entry) and entry.st_nlink == 1
             and 0 < entry.st_size <= 16 * 1024 * 1024, "Use an ordinary, writable local PeekCub archive.")
    return entry.st_dev, entry.st_ino, entry.st_mtime_ns, sha256(path.read_bytes()).digest()


def _replace_archive(path, data, identity, cancelled):
    # Keep staging on the destination volume. Windows can reject replacement
    # of a file in use, in which case the original remains in place.
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".peekcub-", ignore_cleanup_errors=True) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(data)
        staged.chmod(stat.S_IMODE(path.stat().st_mode))
        installed = _archive_id(staged)
        _require(_archive_id(path) == identity, "This copy changed on disk. Reopen PeekCub before updating.")
        _require(not cancelled.is_set(), "Update cancelled.")
        os.replace(staged, path)
        return installed


def _handoff(entry, latest, roots):
    """Wait for a replacement server before sending a one-use local link to the existing window."""
    args = [sys.executable, "-I", "-S", "-B", str(entry), "--resume-window", latest, "--", *map(str, roots)]
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=WINDOW)
    deadline = Timer(15, proc.kill)
    deadline.start()
    try:
        with proc.stdout:
            address = proc.stdout.readline(256).strip()
        if (proc.poll() is None and
                re.fullmatch(rb"http://127\.0\.0\.1:\d{1,5}/#open\.[A-Za-z0-9_-]{43}", address)):
            return address.decode("ascii")
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        return None
    finally:
        deadline.cancel()


class UpdateTarget:
    """Only server startup chooses the target and launch arguments."""

    def __init__(self, entry, *, restart=False, roots=()):
        self.entry = Path(entry).absolute()
        self.restart = restart
        self.roots = roots
        self.kind = "archive" if self.entry.suffix.lower() in (".pyz", ".pyzw") else "source"
        self.identity = None
        if self.kind == "archive":
            try:
                local_directory(self.entry.parent)
                self.identity = _archive_id(self.entry)
            except (OSError, ValueError, InstallError, ReviewError):
                pass

    def identify(self, directory, latest, cancelled):
        """Match an unstamped portable build against recent snapshots of verified main."""
        if (self.kind != "archive" or not self.identity or cancelled.is_set()
                or not re.fullmatch("[0-9a-f]{40}", latest)):
            return None
        try:
            local_directory(self.entry.parent)
            if _archive_id(self.entry) != self.identity:
                return None
            with ZipFile(self.entry) as app:
                names = set(app.namelist())
                marker = "_peekcub_version.py"
                if (len(names) != len(app.infolist()) or any(i.orig_filename != i.filename for i in app.infolist())
                        or sum(i.file_size for i in app.infolist()) > 16 * 1024 * 1024
                        or app.read(marker) != b"BUILD = None\n"):
                    return None
                files = {name: app.read(name) for name in names if name != marker}

            # Work newest first so a build identical to the tip is already current.
            deadline = time.monotonic() + 5
            history = _local(directory, "rev-list", "--first-parent", "--max-count=32", latest)
            for revision in history.splitlines():
                if cancelled.is_set() or time.monotonic() >= deadline:
                    break
                candidate = BytesIO()
                try:
                    _candidate(directory, revision, candidate)
                except InstallError:
                    continue  # Older commits can predate the current package format.
                with ZipFile(candidate) as expected:
                    if names != set(expected.namelist()) or any(
                            expected.read(name) != data for name, data in files.items()):
                        continue
                local_directory(self.entry.parent)
                if not cancelled.is_set() and _archive_id(self.entry) == self.identity:
                    return revision
                break
        except (OSError, ValueError, ReviewError, InstallError, BadZipFile, KeyError,
                EOFError, zlib.error, RuntimeError, subprocess.SubprocessError):
            pass
        return None

    def apply(self, current, latest, cancelled):
        _require(current != latest and all(re.fullmatch("[0-9a-f]{40}", oid) for oid in (current, latest)),
                 "Check for updates again.")
        try:
            local_directory(self.entry.parent)
            if self.kind == "archive":
                _require(self.identity and _archive_id(self.entry) == self.identity,
                         "This archive changed or is unavailable. Reopen the original copy.")
            else:
                root = self.entry.parent.parent
                _require(self.entry == root / "scripts" / "server.py", "Use the official PeekCub app.")
                _clean_main(root, current)
            with tempfile.TemporaryDirectory(prefix="peekcub-release-", ignore_cleanup_errors=True) as tmp:
                directory = Path(tmp)
                _fetch_release(directory, current, latest, cancelled)
                candidate = directory / "PeekCub.pyzw"
                _candidate(directory, latest, candidate)
                _require(not cancelled.is_set(), "Update cancelled.")
                if self.kind == "archive":
                    previous = self.entry.read_bytes() if self.restart else None
                    installed = _replace_archive(self.entry, candidate.read_bytes(), self.identity, cancelled)
                else:
                    _advance_source(root, directory, current, latest, cancelled)
        except ReviewError as exc:
            raise InstallError("Move PeekCub to a local folder without links to update it.") from exc
        except PermissionError as exc:
            raise InstallError("PeekCub couldn’t write the update. Check folder permissions and close other copies.") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise InstallError("Couldn’t apply the update. Check the app folder and try again.") from exc
        if not self.restart or cancelled.is_set():
            return None
        try:
            address = _handoff(self.entry, latest, self.roots)
        except (OSError, subprocess.SubprocessError):
            address = None
        if address is None and self.kind == "archive" and not cancelled.is_set():
            # Only restore the exact file we just installed. Keep the original
            # process running, and never reset or roll back a Git checkout.
            self.identity = _replace_archive(self.entry, previous, installed, cancelled)
            raise InstallError("The new window couldn’t start. PeekCub restored your previous version.")
        return address
