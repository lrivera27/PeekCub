"""Loopback HTTP server for the read-only worktree viewer."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hmac
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import re
import secrets
import tempfile
import socket
from socketserver import TCPServer, ThreadingMixIn
import sys
import threading
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_git import Checkout, LiveChecks, pinned, pinned_counts, scan
from stories import StoryStore, StoryReader, StorySummaries, recent_commits, require_review, saved_checkout
from local_watch import ChangeHint, count_current
from worktrees import Worktrees
from worktree_files import browse
from local_git import ReviewError
import graph


def port_number(value):
    try:
        port = int(value)
    except ValueError:
        port = -1
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be an integer from 0 to 65535")
    return port


CHOICES = {
    "sort": ("newest", "oldest", "commit", "repo"),
    "landing": ("repos", "all", "stories"),
    "startup": ("recent", "stories"),
    "layout": ("split", "inline"),
    "theme": ("dark", "light"),
    "wrap": ("on", "off"),
    "updates": ("on", "off"),
}


class Preferences:
    """Store display settings and the update preference, never checkout contents."""
    def __init__(self, path=None):
        self.path = path
        self.lock = threading.Lock()
        self.values = dict(sort="newest", hideClean=True)
        if path is not None:
            try:
                with path.open("rb") as stream:
                    saved = json.loads(stream.read(1024))
                if isinstance(saved, dict):
                    for name, options in CHOICES.items():
                        if saved.get(name) in options:
                            self.values[name] = saved[name]
                    if isinstance(saved.get("hideClean"), bool):
                        self.values["hideClean"] = saved["hideClean"]
            except (OSError, ValueError):
                pass

    def update(self, field, value):
        if field == "hideClean" and value in ("0", "1"):
            value = value == "1"
        elif value not in CHOICES.get(field, ()):
            return False
        with self.lock:
            self.values = {**self.values, field: value}
            if self.path is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                    temp = Path(stream.name)
                try:
                    temp.write_text(json.dumps(self.values), encoding="utf8")
                    temp.replace(self.path)
                finally:
                    temp.unlink(missing_ok=True)
        return True


class FileBrowser:
    """One foreground watch. Cache only file inventory and version stamps."""
    def __init__(self, notifications, readers):
        self.notifications = notifications
        self.readers = readers
        self.lock = threading.Lock()
        self.watch = self.record = self.last = None
        self.memo = {}

    def close(self):
        if self.watch:
            self.watch.close()
        self.watch = self.record = self.last = None
        self.memo.clear()

    def read(self, record, file_id, page, known, force):
        with self.lock, self.readers:
            checkout = saved_checkout(record)
            if self.record != record:
                self.close()
                self.watch = self.notifications.submit(ChangeHint, record).result()
                self.record = record
            # Never use a quiet watch to authorize a new file or page. On
            # systems without notifications, changes() requests a fresh scan.
            changes = self.notifications.submit(self.watch.changes).result()
            if not force and changes == set() and self.last == (file_id, page, known):
                return dict(unchanged=True)
            self.last = None
            inventory, _, content = known.partition(".")
            result = browse(checkout, file_id, page, branch=record.get("branch"), known=inventory,
                            memo=self.memo, changes=None if force else changes)
            saved_checkout(record)
            source = result["source"]
            version = result["version"]
            if source:
                version += "." + source["version"]
                if source["version"] == content:
                    del result["source"]
            # A file lock can be released without a filesystem notification.
            if source or not file_id:
                self.last = file_id, page, version
            return result


class Dashboard(ThreadingMixIn, TCPServer):
    """Read Git only on authenticated demand. Cache small summaries, never source."""
    request_queue_size = 16
    reader_limit = 4
    daemon_threads = False
    timeout = 1
    # Rebind after a restart on Unix without weakening Windows exclusive binding.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def __init__(self, port=0, roots=(), preferences=None):
        self.preferences = Preferences(preferences)
        self.choose_checkout = None
        self.updates = None
        self.offline = False
        self.picker_lock = threading.Lock()
        self.trees = Worktrees(roots)
        if getattr(__loader__, "archive", None):
            self.shell = __loader__.get_data("viewer.html")
        else:
            from viewer import render
            self.shell = b"<!doctype html>\n" + render()
        self.token = secrets.token_urlsafe(32)
        self.open_ticket = None
        self.session_lock = threading.Lock()
        self.window_id = None
        self.close_at = None
        # Use the full first byte of the worktree ID. A busy checkout should
        # rarely hold up a different one or prevent sharing its Story count.
        self.lanes = [threading.Lock() for _ in range(256)]
        self.clients = threading.BoundedSemaphore(12)
        self.readers = threading.BoundedSemaphore(self.reader_limit)
        self.waiters = threading.BoundedSemaphore(3)
        self.cache = {}
        self.hints = {}
        self.watches = {}
        # Windows cancels a pending directory notification when its issuing
        # thread exits. All arms/rearms share a stable thread across HTTP calls.
        self.notifications = ThreadPoolExecutor(max_workers=1, thread_name_prefix="peekcub-changes")
        self.file_browser = FileBrowser(self.notifications, self.readers)
        self.checks = LiveChecks()
        self.stories = StoryStore(preferences.with_name("stories.sqlite3") if preferences else None,
                                  config=self.trees.config)
        self.story_summaries = StorySummaries(self.stories, self.notifications, self.story_hints,
                                              self.live_story_count)
        self.story_reader = StoryReader(self.stories, self.notifications, self.checks, self.story_summaries.open_hints)
        self.pin_reader = threading.Lock()
        self.pin_preview = None
        self.stopping = threading.Event()
        super().__init__(("127.0.0.1", port), Request)
        self.authority = "127.0.0.1:" + str(self.server_address[1])
        self.origin = "http://" + self.authority

    def server_close(self):
        super().server_close()
        if self.updates:
            self.updates.close()
        self.story_reader.close()
        self.file_browser.close()
        self.story_summaries.close()
        self.stories.close()
        for watch in self.watches.values():
            watch.close()
        self.watches.clear()
        self.notifications.shutdown(wait=True)
        self.checks.close()

    def worktree_lock(self, key):
        return self.lanes[int(key[:2], 16)]

    def watch(self, key, record):
        if key not in self.watches:
            self.watches[key] = self.notifications.submit(ChangeHint, record).result()
        return self.watches[key]

    def fill_summary(self, row):
        """Add counts if fresh. Return whether the worktree listing itself is still valid."""
        # Never block the list on a diff that is still being calculated.
        row["stale"] = True
        key = row["id"]
        lane = self.worktree_lock(key)
        if not lane.acquire(blocking=False):
            return False
        try:
            record = self.trees.get(key)
            if not record:
                return False
            watch = self.watch(key, record)
            changes = self.notifications.submit(watch.changes).result()
            cached = self.cache.get(key)
            moved = cached and "head" in cached and (
                row["oid"] != cached["head"] or row["binding"] != cached.get("binding"))
            if (changes == set() and cached and not moved and cached["state"] in ("clean", "changed")
                    and cached.get("scope", "saved") == "saved" and count_current(self.hints.get(key))):
                del row["stale"]
                row["summary"] = cached
                return True
            self.cache.pop(key, None)
            # Hidden rows need no summary yet. A source edit invalidates
            # counts, but only Git metadata can change the branch or tip.
            return (not moved and changes is not None
                    and all(path.partition("/")[0].lower() != ".git" for path in changes))
        finally:
            lane.release()

    def list_trees(self, compact=False, force=False):
        # Inventory and counts have different lifetimes. Recheck discovery
        # on metadata changes, new locations, expiry or a manual refresh.
        if compact and not force:
            recent = self.trees.recent()
            if recent and all(self.fill_summary(row) for row in recent):
                return recent
        items = self.trees.public()
        existing = {item["id"] for item in items}
        for identity in set(self.watches) - existing:
            with self.worktree_lock(identity):
                if self.trees.get(identity) is None:
                    watch = self.watches.pop(identity, None)
                    if watch:
                        watch.close()
                    self.cache.pop(identity, None)
                    self.hints.pop(identity, None)
        if compact:
            for row in items:
                self.fill_summary(row)
        return items

    def selected_checkout(self, identity):
        if not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{32}", identity):
            raise ReviewError("Choose a worktree from the list.")
        record = self.trees.get(identity)
        if not record:
            raise ReviewError("That worktree is no longer available. Refresh the list.")
        checkout = Checkout.locate(Path(record["root"]))
        if checkout.identity() != record["identity"] or str(checkout.store) != record["store"]:
            raise ReviewError("Worktree replaced. Refresh the list.")
        return checkout

    def story_hints(self, ref, *, opening=False, force=False):
        """Share checked config and inventory hints, including counts for an open.

        LiveRepo checks the config bytes, base and index stamp before reuse
        and examines the actual filesystem paths again on every scan.
        The patch reader also checks path order and line totals.
        """
        key = self.trees.story_key(ref)
        if force:
            # User ignore settings can change outside the watched checkout.
            # An earlier worktree count must not undo this manual refresh.
            self.cache.pop(key, None)
            return {}
        lane = self.worktree_lock(key)
        if not ref["tip"] and lane.acquire(blocking=False):
            try:
                memo = self.hints.get(key)
                if memo:
                    hints = {k: memo[k] for k in ("config", "excludes", "autocrlf", "filters", "paths", "index")
                             if k in memo}
                    watch = self.watches.get(key)
                    if (opening and key in self.cache and "numstat" in memo and memo["numstat"][0] == ref["baseline"]
                            and watch and watch.unchanged()):
                        hints["numstat"] = memo["numstat"]
                    return hints
            finally:
                lane.release()
        return self.trees.config(key)

    def live_story_count(self, ref):
        """A live slice starting at HEAD can share the matching All changes count."""
        if not self.cache:
            return None
        key = self.trees.story_key(ref)
        lane = self.worktree_lock(key)
        if not lane.acquire(blocking=False):
            return None
        try:
            data = self.cache.get(key)
            watch = self.watches.get(key)
            if (not data or not watch or data["state"] not in ("changed", "clean") or
                    data.get("scope", "saved") != "saved" or data.get("binding") != ref["branch"] or
                    data.get("head") != ref["baseline"]):
                return None
            checkout = saved_checkout(ref)
            if not count_current(self.hints.get(key), checkout) or not watch.unchanged():
                return None
            return {k: data[k] for k in ("state", "count", "added", "removed", "skipped", "blocked")}
        finally:
            lane.release()

    def watch_token(self, key):
        lane = self.worktree_lock(key)
        if not lane.acquire(blocking=False):
            return None
        try:
            watch = self.watches.get(key)
            if watch:
                return watch.token()
        finally:
            lane.release()

    def prepare_pins(self, visible):
        """One optional Git read for pins in a project already on screen."""
        if (not isinstance(visible, list) or not 1 <= len(visible) <= 24 or
                not all(isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key) for key in visible)):
            raise ReviewError("Choose worktrees from the list.")
        try:
            pins = self.stories.first_pins()
            projects = {key: self.trees.story_key(ref) for key, ref in pins.items()}
            tree = next((key for key in projects.values() if key in visible), None)
            if not tree or not self.trees.get(tree):
                return
            watch = self.watches.get(tree)
            # One bounded metadata read can overlap the worktree scans. Never
            # wait on those scans, or queue a second preview behind the first.
            if not watch or not watch.handles or not self.pin_reader.acquire(blocking=False):
                return
            try:
                # The worktree may be counting right now. Snapshot the generation
                # without waiting on its lane, then require a quiet watch on use.
                generation = watch.generation
                refs = {key: ref for key, ref in pins.items() if projects[key] == tree}
                counts = pinned_counts(refs, self.trees.config(tree))
                self.pin_preview = tree, generation, refs, counts
            finally:
                self.pin_reader.release()
        except (ReviewError, OSError, ValueError, KeyError, TypeError):
            return  # Read-ahead is optional. Visible rows still have a normal request.

    def prepared_counts(self, targets):
        preview = self.pin_preview
        if not preview:
            return {}
        tree, generation, refs, counts = preview
        if generation is not self.watch_token(tree):
            return {}
        try:
            saved_checkout(next(iter(refs.values())))
        except (ReviewError, OSError, ValueError, KeyError, TypeError):
            return {}
        return {key: counts[key] for key, ref in refs.items() if targets.get(key) == ref}

    def story_index(self, known="", *, counts=True):
        groups, targets, version = self.stories.index(known)
        if not counts:
            return dict(stories=groups, version=version)
        ready = self.prepared_counts(targets)
        # No Git scans here. Reuse at most one screenful of already counted
        # worktrees; everything else is requested when the row is visible.
        for key, ref in targets.items():
            if ref["tip"]:
                continue
            try:
                data = self.live_story_count(ref) or self.story_summaries.cached(key, ref)
                if data:
                    ready[key] = data
            except (ReviewError, OSError, ValueError, KeyError, TypeError):
                continue  # The ordinary single-slice request will report the reason.
        return dict(stories=groups, counts=ready, version=version)

    @contextmanager
    def pin_slot(self):
        # One metadata-only batch can overlap the live counts. Other
        # repositories share the normal pool instead of queuing behind it.
        if not self.pin_reader.acquire(blocking=False):
            with self.readers:
                yield
            return
        try:
            yield
        finally:
            self.pin_reader.release()

    def story_counts(self, items):
        ready = {}
        pins = {}
        for key, ref in self.stories.selected(items).items():
            if ref["tip"]:
                identity = self.trees.story_key(ref)
                pins.setdefault(identity, {})[key] = ref
        for identity, group in pins.items():
            try:
                with self.pin_slot():
                    ready.update(pinned_counts(group, self.trees.config(identity)))
            except (ReviewError, OSError, ValueError, KeyError, TypeError):
                continue  # Isolate missing commits and oversized batches on the normal path.
        return ready

    def edit_stories(self, data, known=""):
        if not isinstance(data, dict):
            raise ReviewError("Expected a story action.")
        action = data.get("action")
        result = {}
        changed = None
        if action == "add":
            if data.keys() - {"action", "tree", "story", "title", "name", "commit", "base", "displayed"}:
                raise ReviewError("Choose a known worktree.")
            with self.readers:
                result = self.stories.add(self.selected_checkout(data.get("tree")),
                                          title=data.get("title"), story=data.get("story"),
                                          name=data.get("name"), commit=data.get("commit"), base=data.get("base"),
                                          displayed=data.get("displayed"))
        elif action == "edit-slice":
            with self.readers:
                changed = self.stories.edit(action, data.get("id"), data.get("value"), known=known)
        else:
            if action == "review" and data.get("value") is not None:
                key, version = data.get("id"), data.get("value")
                if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{16}", key):
                    raise ReviewError("Choose an existing slice.")
                with self.readers:
                    current = self.story_reader.view(key, version, force=True)
                require_review(current, version)
            changed = self.stories.edit(action, data.get("id"), data.get("value"), known=known)
        if changed:
            return dict(changed, result=result)
        groups, _, version = self.stories.index()
        return dict(stories=groups, result=result, version=version)

    def files(self, collection, key, file_id, page, known, force):
        if collection == "stories":
            item = self.stories.get(key)
            if not item:
                return None
            record, _ = item
            if record["tip"]:
                raise ReviewError("Choose a live slice to browse saved files.")
        else:
            record = self.trees.get(key)
            if not record:
                return None
        return self.file_browser.read(record, file_id, page, known, force)

    def page(self, collection, key, scope, page):
        # Resolve a version in a fresh, authenticated comparison. Never accept
        # a file path, a Git object ID or a revision from the browser here.
        with self.readers:
            if collection == "stories":
                item = self.stories.get(key)
                if not item:
                    return None
                record, _ = item
                if record["tip"]:
                    return pinned(record, {}, page=page)
            else:
                record = self.trees.get(key)
                if not record:
                    return None
            return scan(record, scope=scope, page=page)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, address):
        if not self.clients.acquire(blocking=False):
            self.shutdown_request(request)
            return
        request.settimeout(5)
        super().process_request(request, address)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.clients.release()

    def handle_error(self, request, address):
        # Never print request paths, headers or source in a terminal traceback.
        pass

    def run(self):
        while not self.stopping.is_set():
            self.handle_request()
            if self.updates and self.close_at is None and self.window_id != "" and not self.stopping.is_set():
                self.updates.tick()
            # A navigation may be a reload. Let the replacement page attach.
            if self.close_at is not None and time.monotonic() >= self.close_at:
                self.stopping.set()
        self.stopping.set()

    def wait_for_change(self, collection, key, version):
        # Hold neither a Git reader nor a worktree lock while the browser
        # waits. A timeout or a tab change must not delay another selection.
        if collection == "stories":
            reader = self.story_reader
            with reader.lock:
                if reader.item != key:
                    return None
                watch, cached = reader.watch, reader.summary
        else:
            watch, cached = self.watches.get(key), self.cache.get(key)
        if not watch:
            return None
        if not cached or cached.get("version") != version:
            return True
        if not self.waiters.acquire(blocking=False):
            return None
        try:
            return watch.wait()
        finally:
            self.waiters.release()

    def current(self, identity, detail, known=None, *, force=False, scope="saved", partial=False):
        with self.worktree_lock(identity):
            record = self.trees.get(identity)
            if not record:
                return None
            watch = self.watch(identity, record)
            cached = self.cache.get(identity)
            active = known if detail and partial and not force else None
            changes = self.notifications.submit(self.checks.poll, watch, record, cached, active, scope).result()
            if changes == set() and cached and not count_current(self.hints.get(identity)):
                changes = None
            if not force and changes == set() and cached and cached.get("scope", "saved") == scope:
                matches = cached["state"] == "changed" and (not detail or cached["version"] == known)
                if cached["state"] == "clean" or matches:
                    return cached
            if identity not in self.hints:
                self.hints[identity] = self.trees.config(identity)
            with self.readers:
                if self.stopping.is_set():
                    return None
                try:
                    # An idle hint can reuse list counts. Sending a subset
                    # also requires an opted-in client with the exact snapshot.
                    incremental = (not force and cached and
                                   (changes == set() or partial and cached.get("version") == known))
                    result = scan(record, detail=detail, memo=self.hints[identity], known=known, scope=scope,
                                  changes=changes if incremental else None)
                except ReviewError as exc:
                    result = dict(state="unavailable", reason=str(exc))
                except (OSError, ValueError, TypeError, KeyError, IndexError):
                    result = dict(state="unavailable", reason="Checkout or revision unavailable.")
            if self.trees.get(identity) != record:
                return None
            self.cache[identity] = {k:v for k,v in result.items() if k != "model"}
            return result


class Request(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data=None, html=False):
        body = data if html else json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
        self.send_response_only(status)
        self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'; object-src 'none'")
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self.reply(code)

    def route(self):
        server = self.server
        if self.headers.get_all("Host") != [server.authority]:
            return self.reply(403)
        if self.command == "GET" and self.path == "/":
            return self.reply(200, server.shell, html=True)
        origins = self.headers.get_all("Origin") or []
        if (origins and origins != [server.origin] or self.command != "GET" and not origins
                or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
            return self.reply(403)
        auth = self.headers.get_all("Authorization") or []
        if self.command == "POST" and self.path == "/api/session":
            # App launches put a one-use ticket, never the session token, in
            # the browser command line. Retire it before sending the response.
            with server.session_lock:
                if (not server.open_ticket or len(auth) != 1 or
                        not hmac.compare_digest(auth[0].encode(), b"Bearer " + server.open_ticket.encode())):
                    return self.reply(403)
                server.open_ticket = None
                session = server.token
            return self.reply(200, dict(token=session))
        if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), b"Bearer " + server.token.encode()):
            return self.reply(403)
        if server.stopping.is_set():
            return self.reply(503)
        if self.command == "POST" and self.path in ("/api/window/open", "/api/window/close"):
            key = self.headers.get("X-PeekCub-Window", "")
            if not re.fullmatch(r"[0-9a-f]{32}", key) or server.window_id is None:
                return self.reply(400)
            with server.session_lock:
                if self.path.endswith("/open"):
                    server.window_id = key
                    server.close_at = None
                elif key == server.window_id:
                    server.close_at = time.monotonic() + 3
            return self.reply(200, True)
        if self.command == "GET" and self.path == "/api/preferences":
            settings = server.preferences.values
            if server.choose_checkout:
                settings = {**settings, "canOpen": True}
            updates = server.updates.status() if server.updates else dict(state="offline" if server.offline else "source")
            return self.reply(200, {**settings, "appUpdate": updates})
        if server.updates and self.path == "/api/updates" and self.command in ("GET", "POST"):
            if self.command == "POST":
                server.updates.tick(manual=True)
            return self.reply(200, server.updates.status())
        install = re.fullmatch(r"/api/updates/install/([a-f0-9]{40})", self.path)
        if server.updates and self.command == "POST" and install:
            if not server.updates.install(install[1]):
                return self.reply(409)
            return self.reply(202, server.updates.status())
        if server.updates and self.command == "POST" and self.path in ("/api/updates/on", "/api/updates/off"):
            value = self.path.rsplit("/", 1)[1]
            if not server.updates.enable(value == "on"):
                return self.reply(409)
            server.preferences.update("updates", value)
            return self.reply(200, server.updates.status())
        if self.command == "POST" and self.path == "/api/open" and server.choose_checkout:
            if not server.picker_lock.acquire(blocking=False):
                return self.reply(409)
            try:
                chosen = server.choose_checkout()
                if not chosen or server.stopping.is_set():
                    return self.reply(200, {})
                return self.reply(200, server.trees.include(chosen))
            except ReviewError as exc:
                return self.reply(200, dict(error=str(exc)))
            except (OSError, ValueError):
                return self.reply(200, dict(error="Choose the root folder of a local Git repository or worktree."))
            finally:
                server.picker_lock.release()
        setting = re.fullmatch(r"/api/preferences/(sort|hideClean|theme|layout|wrap|landing|startup)/([a-z0-9]+)", self.path)
        if setting and self.command == "POST":
            if server.preferences.update(*setting.groups()):
                return self.reply(200, True)
            return self.reply(400)
        if self.command == "POST" and self.path in ("/api/graph", "/api/graph/diff", "/api/graph/counts"):
            try:
                length = self.headers.get("Content-Length", "")
                if (self.headers.get_content_type() != "application/json" or not length.isdigit() or
                        not 0 < int(length) <= 8192 or self.headers.get("Transfer-Encoding")):
                    return self.reply(400, dict(error="Send a small JSON graph request."))
                data = json.loads(self.rfile.read(int(length)))
                if not isinstance(data, dict):
                    raise ReviewError("Expected a graph request.")
                checkout = server.selected_checkout(data.get("tree"))
                # These flags are a request-local copy. LiveRepo still checks
                # the actual configuration bytes on each read.
                config = server.trees.config(data["tree"])
                if self.path == "/api/graph/counts":
                    with server.pin_slot():
                        result = graph.counts(checkout, data, config=config)
                    return self.reply(200, result)
                read = graph.history if self.path == "/api/graph" else graph.compare
                with server.readers:
                    result = read(checkout, data, config=config)
                return self.reply(200, result)
            except ReviewError as exc:
                return self.reply(400, dict(error=str(exc)))
            except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
                return self.reply(400, dict(error="Cannot read local history. Refresh the graph."))
        files = re.fullmatch(r"/api/(worktrees|stories)/([0-9a-f]+)/files(?:/([0-9a-f]{32})/([0-9]{1,10}))?", self.path)
        if self.command == "GET" and files:
            collection, key, file_id, number = files.groups()
            known = self.headers.get("X-PeekCub-Version", "")
            if (len(key) != (16 if collection == "stories" else 32)
                    or known and not re.fullmatch(r"[0-9a-f]{64}(?:\.[0-9a-f]{64})?", known)):
                return self.reply(400)
            try:
                result = server.files(collection, key, file_id, int(number or 0), known,
                                      self.headers.get("X-PeekCub-Refresh") == "1")
            except ReviewError as exc:
                result = dict(reason=str(exc))
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                result = dict(reason="Cannot read this checkout. Retrying…")
            return self.reply(200 if result is not None else 404, result)
        wait = re.fullmatch(r"/api/(worktrees|stories)/([0-9a-f]+)/wait", self.path)
        if self.command == "GET" and wait:
            collection, key = wait.groups()
            version = self.headers.get("X-PeekCub-Version", "")
            if len(key) != (16 if collection == "stories" else 32) or not re.fullmatch("[0-9a-f]{64}", version):
                return self.reply(400)
            return self.reply(200, server.wait_for_change(collection, key, version))
        page = re.fullmatch(r"/api/(worktrees|stories)/([0-9a-f]+)/page/([0-9]{1,10})", self.path)
        if self.command == "GET" and page:
            collection, key, number = page.groups()
            version = self.headers.get("X-PeekCub-Version", "")
            scope = self.headers.get("X-PeekCub-Scope", "saved")
            if (len(key) != (16 if collection == "stories" else 32)
                    or not re.fullmatch(r"[0-9a-f]{104}(?:[0-9a-f]{24})?", version)
                    or scope not in ("saved", "staged", "unstaged")):
                return self.reply(400)
            try:
                result = server.page(collection, key, scope, (version, int(number)))
            except ReviewError as exc:
                result = dict(reason=str(exc))
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                result = dict(reason="File unavailable. Refresh the review.")
            return self.reply(200 if result is not None else 404, result)
        if self.path == "/api/stories" or self.path.startswith("/api/stories/"):
            return self.story_route()
        if self.command == "GET" and self.path == "/api/worktrees":
            return self.reply(200, server.list_trees(self.headers.get("X-PeekCub-Delta") == "1",
                                                     self.headers.get("X-PeekCub-Refresh") == "1"))
        tree = re.fullmatch(r"/api/worktrees/([0-9a-f]{32})(/view)?", self.path)
        if tree and self.command == "GET":
            identity, view = tree.groups()
            scope = self.headers.get("X-PeekCub-Scope", "saved")
            if scope not in ("saved", "staged", "unstaged") or (not view and scope != "saved"):
                return self.reply(400)
            result = server.current(identity, bool(view), self.headers.get("X-PeekCub-Version"),
                                    force=self.headers.get("X-PeekCub-Refresh") == "1", scope=scope,
                                    partial=self.headers.get("X-PeekCub-Delta") == "2")
            return self.reply(200 if result is not None else 404, result)
        if self.path == "/api/stop" and self.command == "POST":
            server.stopping.set()
            return self.reply(200, True)
        self.reply(404)

    def story_route(self):
        server = self.server
        try:
            if self.command == "GET" and self.path == "/api/stories/live-count":
                return self.reply(200, dict(live=server.stories.live_count()))
            if self.path == "/api/stories" or (self.command == "POST" and
                                                self.path in ("/api/stories/counts", "/api/stories/prepare")):
                if self.command == "GET":
                    mode = self.headers.get("X-PeekCub-Delta")
                    if mode in ("1", "2"):
                        known = self.headers.get("X-PeekCub-Version", "")
                        return self.reply(200, server.story_index(known, counts=mode == "1"))
                    return self.reply(200, server.stories.list())
                length = self.headers.get("Content-Length", "")
                if (self.headers.get_content_type() != "application/json" or not length.isdigit() or
                        not 0 < int(length) <= 8192 or self.headers.get("Transfer-Encoding")):
                    return self.reply(400, dict(error="Send a small JSON story action."))
                data = json.loads(self.rfile.read(int(length)))
                if self.path == "/api/stories/prepare":
                    server.prepare_pins(data)
                    return self.reply(200, True)
                if self.path == "/api/stories/counts":
                    return self.reply(200, server.story_counts(data))
                return self.reply(200, server.edit_stories(data, self.headers.get("X-PeekCub-Version", "")))
            commits = re.fullmatch(r"/api/stories/commits/([0-9a-f]{32}|[0-9a-f]{16})", self.path)
            if self.command == "GET" and commits:
                with server.readers:
                    key = commits[1]
                    if len(key) == 16:
                        items = server.stories.commits(key)
                    else:
                        items = recent_commits(server.selected_checkout(key), memo=server.trees.config(key))
                return self.reply(200, items)
            item = re.fullmatch(r"/api/stories/([0-9a-f]{16})(/view)?", self.path)
            if self.command == "GET" and item:
                key, detail = item.groups()
                force = self.headers.get("X-PeekCub-Refresh") == "1"
                try:
                    if detail:
                        scope = self.headers.get("X-PeekCub-Scope", "saved")
                        if scope not in ("saved", "staged", "unstaged"):
                            return self.reply(400)
                        # StoryReader already serializes the foreground diff.
                        # Don't make it wait behind the list's background scans.
                        data = server.story_reader.view(key, self.headers.get("X-PeekCub-Version"), force, scope,
                                                        partial=self.headers.get("X-PeekCub-Delta") == "2")
                    else:
                        with server.readers:
                            data = server.story_summaries.read(key, force)
                except ReviewError as exc:
                    data = dict(state="unavailable", reason=str(exc))
                except (OSError, ValueError, KeyError, TypeError, IndexError):
                    data = dict(state="unavailable", reason="Restore the original repository to resume this slice.")
                return self.reply(200 if data is not None else 404, data)
            return self.reply(404)
        except ReviewError as exc:
            return self.reply(400, dict(error=str(exc)))
        except (ValueError, OSError, KeyError, TypeError, RecursionError):
            return self.reply(400, dict(error="Check the story, worktree and local revision."))

    def handle_api(self):
        try:
            self.route()
        except (OSError, ReviewError, ValueError, TypeError):
            self.reply(503)

    do_GET = do_POST = handle_api
