"""Check for PeekCub revisions and serialize explicit installs independently of review Git."""
from enum import Enum
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Final, TypeAlias

if TYPE_CHECKING:
    from install_update import UpdateTarget

Build: TypeAlias = tuple[str, str] | None

PROJECT: Final = "https://github.com/lrivera27/PeekCub"
INTERVAL: Final = 10 * 60
IDENTIFY_REVISIONS: Final = 32
FETCH_TIMEOUT_SECONDS: Final = 20
CANCEL_POLL_SECONDS: Final = 0.2
STATUS_WAIT_SECONDS: Final = 2
WINDOW: Final = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class FetchScope(Enum):
    HISTORY = ("--filter=tree:0",)
    SNAPSHOT = ("--depth=1",)
    IDENTIFY = (f"--depth={IDENTIFY_REVISIONS}",)
    COMPLETE = ()


def _command(*args: str) -> list[str]:
    git = shutil.which("git")
    if not git or not os.path.isabs(git) or (os.name == "nt" and not git.lower().endswith(".exe")):
        raise OSError("Installed Git unavailable")
    return [git, "--no-pager", "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull,
            "-c", "credential.interactive=false", "-c", "core.askPass=", "-c", "core.fsmonitor=false",
            "-c", "http.followRedirects=false", *args]


def _environment(network: bool = False) -> dict[str, str]:
    # Retain the machine's normal HTTPS trust, proxy and credential configuration.
    # Never inherit a caller's repository, worktree, alternate object store or trace.
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("GIT_") or k in ("GIT_SSL_CAINFO", "GIT_SSL_CAPATH")}
    env.update(GIT_ALLOW_PROTOCOL="https" if network else "", GIT_PROTOCOL_FROM_USER="0",
               GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never", GIT_NO_LAZY_FETCH="1",
               GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    return env


def _local(directory: Path, *args: str) -> str:
    return subprocess.run(_command(*args), cwd=directory, env=_environment(),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=WINDOW, timeout=5, check=True).stdout.decode("utf8", "replace").strip()


def source_build(root: Path) -> Build:
    """Stamp published builds from the app's own checkout, never the launch folder."""
    if not (root / ".git").exists():
        return None
    try:
        url = _local(root, "config", "--local", "--get", "remote.origin.url")
        if url.lower().removesuffix(".git") not in (PROJECT.lower(), "git@github.com:lrivera27/peekcub"):
            return None
        revision = _local(root, "rev-parse", "--verify", "HEAD")
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            return None
        return revision, "main"
    except (OSError, subprocess.SubprocessError):
        return None


def installed_build() -> Build:
    if getattr(__loader__, "archive", None):
        from _peekcub_version import BUILD
        return BUILD
    return source_build(Path(__file__).resolve().parent.parent)


def _fetch(directory: Path, branch: str, cancelled: threading.Event,
           *, scope: FetchScope = FetchScope.HISTORY) -> str:
    # A disposable bare repository shares no refs, objects or config with a checkout.
    if cancelled.is_set():
        raise InterruptedError()
    if not (directory / "HEAD").exists():
        _local(directory, "init", "--bare", "--quiet", "--template=")
    if cancelled.is_set():
        raise InterruptedError()
    if branch != "main" or _local(directory, "ls-remote", "--get-url", PROJECT + ".git") != PROJECT + ".git":
        raise OSError("The official update URL is unavailable")
    if cancelled.is_set():
        raise InterruptedError()
    command = _command("-c", "http.sslVerify=true", "-c", "fetch.fsckObjects=true",
                       "fetch", "--quiet", "--no-write-fetch-head", "--no-auto-gc",
                       "--no-recurse-submodules", "--no-tags", *scope.value,
                       PROJECT + ".git", "+refs/heads/main:refs/peekcub/latest")
    with subprocess.Popen(command, cwd=directory, env=_environment(network=True), creationflags=WINDOW,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        deadline = time.monotonic() + FETCH_TIMEOUT_SECONDS
        while proc.poll() is None:
            remaining = deadline - time.monotonic()
            if cancelled.is_set() or remaining <= 0:
                proc.kill()
                raise TimeoutError()
            # Return as soon as Git exits while still checking for cancellation.
            try:
                proc.wait(timeout=min(CANCEL_POLL_SECONDS, remaining))
            except subprocess.TimeoutExpired:
                continue
        if proc.returncode:
            raise OSError("Unable to check PeekCub")
    return _local(directory, "rev-parse", "--verify", "refs/peekcub/latest")


def compare_build(directory: Path, revision: str, branch: str, cancelled: threading.Event) -> dict[str, object]:
    latest = _fetch(directory, branch, cancelled)
    return compare_revision(directory, revision, latest)


def compare_revision(directory: Path, revision: str, latest: str) -> dict[str, object]:
    if latest == revision:
        return {"state": "current", "latest": latest}
    # A local build may be ahead of the remote, or on a divergent branch.
    # Only a proven descendant can be offered as an update.
    try:
        _local(directory, "merge-base", "--is-ancestor", revision, latest)
    except subprocess.CalledProcessError:
        return {"state": "different"}
    subject = _local(directory, "log", "-1", "--no-notes", "--no-show-signature", "--format=%s", latest)
    return {"state": "available", "latest": latest, "subject": subject[:240]}


class InstallError(Exception):
    """An actionable message safe to show in the update dialog."""


class AppUpdates:
    """Schedule only while the app is running. One worker at most per session."""

    def __init__(self, build: Build, enabled: bool = True, target: "UpdateTarget | None" = None) -> None:
        self.revision, self.branch = build or (None, "main")
        # A portable build made without Git metadata only contacts GitHub
        # when the user explicitly asks to identify it.
        self.manual_only = build is None
        self.enabled = enabled and not self.manual_only
        self.next_check = 0.0
        self.result: dict[str, object] = {"state": "idle"}
        self.lock = threading.Lock()
        self.cancelled = threading.Event()
        self.worker: threading.Thread | None = None
        self.cache: tempfile.TemporaryDirectory[str] | None = None
        self.closed = False
        self.target = target
        self.installing = False
        self.failure = ""

    def status(self) -> dict[str, object]:
        with self.lock:
            checking = self.worker is not None
            due = max(0, self.next_check - time.monotonic()) if self.enabled else None
            return dict(self.result, version=self.revision, branch=self.branch, enabled=self.enabled,
                        manualOnly=self.manual_only,
                        checking=checking and not self.installing, due=due,
                        target=self.target.kind if self.target else None,
                        canRestart=bool(self.target and self.target.restart), installing=self.installing,
                        installError=self.failure)

    def wait_for_result(self) -> dict[str, object]:
        # Never hold the lock the worker needs to publish its result.
        with self.lock:
            worker = self.worker
        if worker is not None:
            worker.join(STATUS_WAIT_SECONDS)
        return self.status()

    def enable(self, enabled: bool) -> bool:
        with self.lock:
            if self.manual_only:
                return False
            self.enabled = enabled
            if enabled:
                self.next_check = 0
            elif not self.installing:
                self.cancelled.set()
            return True

    def tick(self, manual: bool = False) -> None:
        with self.lock:
            if self.closed or self.worker is not None or self.result["state"] == "installed":
                return
            if not manual and (not self.enabled or time.monotonic() < self.next_check):
                return
            self.cancelled.clear()
            self.next_check = time.monotonic() + INTERVAL
            self.worker = threading.Thread(target=self._check, name="peekcub-update")
            self.worker.start()

    def install(self, revision: str) -> bool:
        # An authenticated click can authorize exactly the displayed version.
        # No URL, command, executable path or repository comes from the browser.
        with self.lock:
            if (not self.target or not self.revision or self.closed or self.worker or self.result["state"] != "available"
                    or not re.fullmatch("[0-9a-f]{40}", revision) or revision != self.result["latest"]):
                return False
            self.cancelled.clear()
            self.installing = True
            self.failure = ""
            self.worker = threading.Thread(target=self._install, args=(revision,), name="peekcub-install")
            self.worker.start()
            return True

    def _install(self, revision: str) -> None:
        failure, reopen = "", None
        try:
            if not self.target or not self.revision:
                raise InstallError("Check for updates again.")
            history = Path(self.cache.name) if self.cache is not None else None
            reopen = self.target.apply(self.revision, revision, self.cancelled, history=history)
        except InstallError as exc:
            failure = str(exc)
        except Exception:
            import logging
            logging.exception("Unexpected update failure")
            # Do not expose a path, URL, or subprocess diagnostics through HTTP.
            failure = "Update failed. Check your network and write access, then try again."
        with self.lock:
            if failure:
                self.failure = failure
            else:
                self.result = dict(state="installed", latest=revision, checked=int(time.time()), reopen=reopen)
            self.installing = False
            self.worker = None

    def _check(self) -> None:
        result: dict[str, object] = {"state": "unavailable"}
        revision = self.revision
        try:
            if self.cache is None:
                self.cache = tempfile.TemporaryDirectory(prefix="peekcub-updates-", ignore_cleanup_errors=True)
            directory = Path(self.cache.name)
            if revision:
                result = compare_build(directory, revision, self.branch, self.cancelled)
            elif self.target is not None:
                latest = _fetch(directory, self.branch, self.cancelled, scope=FetchScope.IDENTIFY)
                revision = self.target.identify(directory, latest, self.cancelled)
                result = compare_revision(directory, revision, latest) if revision else {"state": "unrecognized"}
        except InstallError:
            result = {"state": "unrecognized"}
        except (OSError, ValueError, subprocess.SubprocessError):
            # Failed or blocked checks must never interrupt the viewer or
            # discard a previously confirmed update.
            if self.result["state"] == "available":
                result = dict(self.result, offline=True)
        finally:
            with self.lock:
                if not self.cancelled.is_set():
                    self.revision = revision
                    self.result = {**result, "checked": int(time.time())}
                    self.failure = ""
                self.worker = None

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self.cancelled.set()
            worker = self.worker
        if worker:
            worker.join()
        if self.cache:
            self.cache.cleanup()
