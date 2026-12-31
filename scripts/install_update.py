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
from threading import Event, Timer
from typing import Sequence, TypeAlias
import time
from zipfile import BadZipFile, ZipFile
import zlib

from app_updates import (FetchScope, IDENTIFY_REVISIONS, InstallError, WINDOW, _command, _environment,
                         _fetch, _local, source_build)
from updates.archive import matching_inputs, package
from contracts import Failure
from local_git import ReviewError, link, local_directory


ArchiveId: TypeAlias = tuple[int, int, int, bytes]


def _require(condition: object, reason: str) -> None:
    if not condition:
        raise InstallError(reason)


def _fetch_release(directory: Path, current: str, latest: str, cancelled: Event, history: Path | None) -> None:
    """Check the clicked ID against a fresh fetch and recheck its ancestry."""
    try:
        # Portable installs already have the commit graph from this session's
        # check. Only the files at the announced tip are needed for packaging.
        scope = FetchScope.SNAPSHOT if history is not None else FetchScope.COMPLETE
        tip = _fetch(directory, "main", cancelled, scope=scope)
        _require(tip == latest, "A newer version appeared. Check again to review it before updating.")
        _require(not cancelled.is_set(), "Update cancelled.")
        _local(history or directory, "merge-base", "--is-ancestor", current, latest)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError("Couldn’t verify the update from GitHub. Check your connection and try again.") from exc


def _candidate(directory: Path, latest: str, path: Path | BytesIO, *, installed: dict[str, bytes] | None = None) -> None:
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
            def read(name: str) -> bytes:
                obj = archive.getinfo(name)
                mode = obj.external_attr >> 16
                if obj.is_dir() or (mode and not stat.S_ISREG(mode)):
                    raise ValueError("Expected a regular Git file")
                return archive.read(obj)

            # An input mismatch can only rule out a revision. A possible
            # match still needs the full packer and archive comparison.
            if installed is not None:
                _require(matching_inputs(read, installed), "Different portable build.")
            package(path, read, (latest, "main"))
        with ZipFile(path) as app:
            _require(app.testzip() is None and b'id="diffPanes"' in app.read("viewer.html"),
                     "The new viewer is incomplete. Your current copy is unchanged.")
    except (BadZipFile, ImportError, SyntaxError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise InstallError("This update needs a newer package format. Download a fresh PeekCub build.") from exc


def _clean_main(root: Path, revision: str) -> None:
    _require((root / ".git").is_dir() and not link((root / ".git").lstat())
             and source_build(root) == (revision, "main")
             and _local(root, "symbolic-ref", "--quiet", "--short", "HEAD") == "main",
             "Update from the original PeekCub main checkout. This copy has moved or changed.")
    pending = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-apply", "rebase-merge",
               "BISECT_LOG", "sequencer", "index.lock")
    _require(not any((root / ".git" / name).exists() for name in pending)
             and not _local(root, "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=normal"),
             "The PeekCub checkout has local changes or a Git operation in progress. Finish it before updating.")


def _advance_source(root: Path, directory: Path, current: str, latest: str, cancelled: Event) -> None:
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


def _archive_id(path: Path) -> ArchiveId:
    entry = path.lstat()
    _require(stat.S_ISREG(entry.st_mode) and not link(entry) and entry.st_nlink == 1
             and 0 < entry.st_size <= 16 * 1024 * 1024, "Use an ordinary, writable local PeekCub archive.")
    return entry.st_dev, entry.st_ino, entry.st_mtime_ns, sha256(path.read_bytes()).digest()


def _replace_archive(path: Path, data: bytes, identity: ArchiveId, cancelled: Event) -> ArchiveId:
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


def _handoff(entry: Path, latest: str, roots: Sequence[Path]) -> str | None:
    """Wait for a replacement server before sending a one-use local link to the existing window."""
    args = [sys.executable, "-I", "-S", "-B", str(entry), "--resume-window", latest, "--", *map(str, roots)]
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=WINDOW)
    deadline = Timer(15, proc.kill)
    deadline.start()
    try:
        assert proc.stdout is not None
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

    def __init__(self, entry: Path | str, *, restart: bool = False, roots: Sequence[Path] = ()) -> None:
        self.entry = Path(entry).absolute()
        self.restart = restart
        self.roots = roots
        self.kind = "archive" if self.entry.suffix.lower() in (".pyz", ".pyzw") else "source"
        self.identity: ArchiveId | None = None
        if self.kind == "archive":
            try:
                local_directory(self.entry.parent)
                self.identity = _archive_id(self.entry)
            except (OSError, ValueError, InstallError, ReviewError):
                pass

    def identify(self, directory: Path, latest: str, cancelled: Event) -> str | None:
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
            history = _local(directory, "rev-list", "--first-parent", f"--max-count={IDENTIFY_REVISIONS}", latest)
            for revision in history.splitlines():
                if cancelled.is_set() or time.monotonic() >= deadline:
                    break
                candidate = BytesIO()
                try:
                    _candidate(directory, revision, candidate, installed=files)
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

    def apply(self, current: str, latest: str, cancelled: Event, *, history: Path | None = None) -> str | None:
        from updates.install_orchestrator import InstallRequest, InstallUpdateOrchestrator
        from updates.prepare_release import PrepareReleaseUseCase, ReleaseRequest
        from updates.publish import AdvanceCheckoutUseCase, ReplacePortableUseCase

        _require(current != latest and all(re.fullmatch("[0-9a-f]{40}", oid) for oid in (current, latest)),
                 "Check for updates again.")
        install_update_orchestrator = InstallUpdateOrchestrator(
            PrepareReleaseUseCase(), AdvanceCheckoutUseCase(), ReplacePortableUseCase(),
        )
        try:
            local_directory(self.entry.parent)
            self._validate(current)
            with tempfile.TemporaryDirectory(prefix="peekcub-release-", ignore_cleanup_errors=True) as tmp:
                archive_history = history if self.kind == "archive" else None
                release = ReleaseRequest(Path(tmp), current, latest, cancelled, archive_history)
                request = InstallRequest(release, self.entry, self.identity, self.restart)
                # Recheck ancestry and package integrity before touching the selected installation
                outcome = install_update_orchestrator.Orchestrate(request)
                if isinstance(outcome, Failure):
                    raise InstallError(outcome.reason) from outcome.cause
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
        replacement = outcome.value
        if address is None and replacement is not None and not cancelled.is_set():
            # Never roll back a checkout or overwrite an archive another process has changed.
            self.identity = _replace_archive(self.entry, replacement.previous, replacement.installed, cancelled)
            raise InstallError("The new window couldn’t start. PeekCub restored your previous version.")
        return address

    def _validate(self, current: str) -> None:
        if self.kind == "archive":
            _require(self.identity and _archive_id(self.entry) == self.identity,
                     "This archive changed or is unavailable. Reopen the original copy.")
            return

        root = self.entry.parent.parent
        _require(self.entry == root / "scripts" / "server.py", "Use the official PeekCub app.")
        _clean_main(root, current)
