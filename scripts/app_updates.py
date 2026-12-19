"""Optional update notifications for PeekCub itself, independent of review Git."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time

PROJECT = "https://github.com/lrivera27/PeekCub"
INTERVAL = 10 * 60
FIRST_CHECK = 10
WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _command(*args):
    git = shutil.which("git")
    if not git or not os.path.isabs(git) or (os.name == "nt" and not git.lower().endswith(".exe")):
        raise OSError("Installed Git unavailable")
    return [git, "--no-pager", "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull,
            "-c", "credential.interactive=false", "-c", "core.askPass=", "-c", "core.fsmonitor=false",
            "-c", "http.followRedirects=false", *args]


def _environment(network=False):
    # Retain the machine's normal HTTPS trust, proxy and credential configuration.
    # Never inherit a caller's repository, worktree, alternate object store or trace.
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("GIT_") or k in ("GIT_SSL_CAINFO", "GIT_SSL_CAPATH")}
    env.update(GIT_ALLOW_PROTOCOL="https" if network else "", GIT_PROTOCOL_FROM_USER="0",
               GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never", GIT_NO_LAZY_FETCH="1",
               GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    return env


def _local(directory, *args):
    return subprocess.run(_command(*args), cwd=directory, env=_environment(),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=WINDOW, timeout=5, check=True).stdout.decode("utf8", "replace").strip()


def source_build(root):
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


def installed_build():
    if getattr(__loader__, "archive", None):
        from _peekcub_version import BUILD
        return BUILD
    return source_build(Path(__file__).resolve().parent.parent)


def _fetch(directory, branch, cancelled):
    # A disposable bare repository shares no refs, objects or config with a
    # checkout. Request only the commit graph. Nothing is checked out or run.
    if not (directory / "HEAD").exists():
        _local(directory, "init", "--bare", "--quiet", "--template=")
    if cancelled.is_set():
        raise InterruptedError()
    command = _command("fetch", "--quiet", "--no-write-fetch-head", "--no-auto-gc",
                       "--no-recurse-submodules", "--no-tags", "--filter=tree:0",
                       PROJECT + ".git", "+refs/heads/" + branch + ":refs/peekcub/latest")
    with subprocess.Popen(command, cwd=directory, env=_environment(network=True), creationflags=WINDOW,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        deadline = time.monotonic() + 20
        while proc.poll() is None:
            if cancelled.wait(0.2) or time.monotonic() >= deadline:
                proc.kill()
                raise TimeoutError()
        if proc.returncode:
            raise OSError("Unable to check PeekCub")
    return _local(directory, "rev-parse", "--verify", "refs/peekcub/latest")


def compare_build(directory, revision, branch, cancelled):
    latest = _fetch(directory, branch, cancelled)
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


class AppUpdates:
    """Schedule only while the app is running. One worker at most per session."""

    def __init__(self, build, enabled=True):
        self.revision, self.branch = build
        self.enabled = enabled
        self.next_check = time.monotonic() + FIRST_CHECK
        self.result = {"state": "idle"}
        self.lock = threading.Lock()
        self.cancelled = threading.Event()
        self.worker = self.cache = None
        self.closed = False

    def status(self):
        with self.lock:
            checking = self.worker is not None
            due = max(0, self.next_check - time.monotonic()) if self.enabled else None
            return dict(self.result, version=self.revision, branch=self.branch, enabled=self.enabled,
                        checking=checking, due=due)

    def enable(self, enabled):
        with self.lock:
            self.enabled = enabled
            if enabled:
                self.next_check = 0
            else:
                self.cancelled.set()

    def tick(self, manual=False):
        with self.lock:
            if self.closed or self.worker is not None:
                return
            if not manual and (not self.enabled or time.monotonic() < self.next_check):
                return
            self.cancelled.clear()
            self.next_check = time.monotonic() + INTERVAL
            self.worker = threading.Thread(target=self._check, name="peekcub-update")
            self.worker.start()

    def _check(self):
        result = {"state": "unavailable"}
        try:
            if self.cache is None:
                self.cache = tempfile.TemporaryDirectory(prefix="peekcub-updates-", ignore_cleanup_errors=True)
            result = compare_build(Path(self.cache.name), self.revision, self.branch, self.cancelled)
        except (OSError, ValueError, subprocess.SubprocessError):
            # Failed or blocked checks must never interrupt the viewer or
            # discard a previously confirmed update.
            if self.result["state"] == "available":
                result = dict(self.result, offline=True)
        finally:
            with self.lock:
                if not self.cancelled.is_set():
                    self.result = {**result, "checked": int(time.time())}
                self.worker = None

    def close(self):
        with self.lock:
            self.closed = True
            self.cancelled.set()
            worker = self.worker
        if worker:
            worker.join()
        if self.cache:
            self.cache.cleanup()
