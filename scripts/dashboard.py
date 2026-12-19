"""Start a live review from a Git root, or run the private dashboard with no arguments."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import errno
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
from live_git import scan
from local_watch import ChangeHint
from worktrees import Worktrees
from local_git import ReviewError, safe_path

DEFAULT_PORT = 17643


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
    "landing": ("repos", "all"),
    "layout": ("split", "inline"),
    "theme": ("dark", "light"),
    "wrap": ("on", "off"),
}


class Preferences:
    """Only explicitly chosen display settings survive a local session."""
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


class Dashboard(ThreadingMixIn, TCPServer):
    """Read Git only on authenticated demand. Cache small summaries, never source."""
    request_queue_size = 16
    daemon_threads = False
    timeout = 1
    # Rebind after a restart on Unix without weakening Windows exclusive binding.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def __init__(self, registry, port=DEFAULT_PORT, roots=(), preferences=None):
        self.preferences = Preferences(preferences)
        self.choose_checkout = None
        self.picker_lock = threading.Lock()
        self.trees = Worktrees(registry, roots)
        self.registry = registry
        if getattr(__loader__, "archive", None):
            self.shell = __loader__.get_data("viewer.html")
        else:
            from peekcub import render
            self.shell = b"<!doctype html>\n" + render(None, dashboard=True)
        self.token = secrets.token_urlsafe(32)
        self.open_ticket = None
        self.session_lock = threading.Lock()
        self.window_id = None
        self.close_at = None
        self.lanes = [threading.Lock() for _ in range(8)]
        self.clients = threading.BoundedSemaphore(12)
        self.readers = threading.BoundedSemaphore(3)
        self.cache = {}
        self.hints = {}
        self.watches = {}
        # Windows cancels a pending directory notification when its issuing
        # thread exits. All arms/rearms share a stable thread across HTTP calls.
        self.notifications = ThreadPoolExecutor(max_workers=1, thread_name_prefix="peekcub-changes")
        self.stopping = threading.Event()
        super().__init__(("127.0.0.1", port), Request)
        self.authority = "127.0.0.1:" + str(self.server_address[1])
        self.origin = "http://" + self.authority

    def server_close(self):
        super().server_close()
        self.notifications.shutdown(wait=True)
        for watch in self.watches.values():
            watch.close()
        self.watches.clear()

    def recent_summary(self, row):
        # Never block the list on a diff that is still being calculated.
        key = row["id"]
        lane = self.lanes[int(key[:2], 16) % len(self.lanes)]
        if not lane.acquire(blocking=False):
            return None
        try:
            watch = self.watches.get(key)
            cached = self.cache.get(key)
            if not watch or not cached:
                return None
            summary = cached[2]
            if (self.notifications.submit(watch.changed).result()
                    or summary.get("state") not in ("clean", "changed")
                    or summary.get("scope", "saved") != "saved"
                    or row["oid"][:10] != summary.get("tip")
                    or row["binding"] != summary.get("binding")):
                self.cache.pop(key, None)
                return None
            return summary
        finally:
            lane.release()

    def list_trees(self, compact=False, force=False):
        # On an idle Windows desktop the list does not need to run Git at all.
        # Any changed row, new checkout, unavailable watch, or manual refresh
        # takes the normal discovery path instead.
        if compact and not force:
            recent = self.trees.recent()
            if recent:
                for row in recent:
                    summary = self.recent_summary(row)
                    if summary is None:
                        break
                    row["summary"] = summary
                else:
                    return recent
        items = self.trees.public()
        existing = {item["id"] for item in items}
        for identity in set(self.watches) - existing:
            with self.lanes[int(identity[:2], 16) % len(self.lanes)]:
                if self.trees.get(identity) is None:
                    watch = self.watches.pop(identity, None)
                    if watch:
                        watch.close()
                    self.cache.pop(identity, None)
                    self.hints.pop(identity, None)
        if compact:
            for row in items:
                summary = self.recent_summary(row)
                if summary is not None:
                    row["summary"] = summary
                else:
                    row["stale"] = True
        return items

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
            # A navigation may be a reload. Let the replacement page attach.
            if self.close_at is not None and time.monotonic() >= self.close_at:
                self.stopping.set()
        self.stopping.set()

    def current(self, identity, detail, known=None, *, tree=False, compact=False, force=False, scope="saved"):
        source = self.trees if tree else self.registry
        with self.lanes[int(identity[:2], 16) % len(self.lanes)]:
            record = source.get(identity)
            if not record:
                return None
            if record.get("damaged"):
                return dict(state="unavailable", reason="Damaged record · Dismiss and register again")
            stamp = "" if tree else record["revision"]
            cached = self.cache.get(identity)
            if tree and compact:
                if identity not in self.watches:
                    self.watches[identity] = self.notifications.submit(ChangeHint, record).result()
                dirty = self.notifications.submit(self.watches[identity].changed).result()
                if not force and cached and not dirty and cached[0] == stamp:
                    summary = cached[2]
                    if summary.get("scope", "saved") == scope and summary["state"] in ("clean", "changed") and (
                            not detail or summary["state"] == "clean" or summary["version"] == known):
                        return summary
            if not tree and not detail and cached and cached[0] == stamp and time.monotonic() < cached[1]:
                return cached[2]
            if identity not in self.hints or self.hints[identity][0] != stamp:
                self.hints[identity] = stamp, self.trees.config(identity) if tree else {}
            memo = self.hints[identity][1]
            with self.readers:
                if self.stopping.is_set():
                    return None
                try:
                    if "proposal" in record:
                        from proposal import proposal_view
                        result = proposal_view(record, detail, known)
                    else:
                        if tree:
                            result = scan(record, detail=detail, memo=memo, known=known, follow=True, compact=compact, scope=scope)
                        else:
                            result = scan(record, detail=detail, memo=memo, known=known)
                        result["version"] += stamp
                        if record["branch"] or result["indexOnly"]:
                            result["version"] += result["tip"]
                except ReviewError as exc:
                    result = dict(state="unavailable", reason=str(exc))
                except (OSError, ValueError, TypeError, KeyError, IndexError):
                    result = dict(state="unavailable", reason="Checkout or revision unavailable.")
            latest = source.get(identity)
            if not latest:
                return None
            if latest != record:
                return dict(state="updating", reason="Registration updated. Refreshing…")
            summary = {k:v for k,v in result.items() if k != "model"}
            self.cache[identity] = (stamp, time.monotonic() + 2, summary)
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
            return self.reply(200, settings)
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
        setting = re.fullmatch(r"/api/preferences/(sort|hideClean|theme|layout|wrap|landing)/([a-z0-9]+)", self.path)
        if setting and self.command == "POST":
            if server.preferences.update(*setting.groups()):
                return self.reply(200, True)
            return self.reply(400)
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
                                    tree=True, compact=self.headers.get("X-PeekCub-Delta") == "1",
                                    force=self.headers.get("X-PeekCub-Refresh") == "1", scope=scope)
            return self.reply(200 if result is not None else 404, result)
        if server.registry is not None and self.path == "/api/reviews" and self.command == "GET":
            return self.reply(200, server.registry.public())
        if self.path == "/api/stop" and self.command == "POST":
            server.stopping.set()
            return self.reply(200, True)
        match = re.fullmatch(r"/api/reviews/([0-9a-f]{32})(/view)?", self.path)
        if match and server.registry is not None:
            identity, view = match.groups()
            if self.command == "DELETE" and not view:
                removed = server.registry.dismiss(identity)
                server.cache.pop(identity, None)
                server.hints.pop(identity, None)
                return self.reply(200 if removed else 404, removed)
            if self.command == "GET":
                result = server.current(identity, bool(view), self.headers.get("X-PeekCub-Version"))
                return self.reply(200 if result else 404, result)
        self.reply(404)

    def handle_api(self):
        try:
            self.route()
        except (OSError, ReviewError, ValueError, TypeError):
            self.reply(503)

    do_GET = do_POST = do_DELETE = handle_api


def count(n, label):
    return f"{n} {label}" + ("" if n == 1 else "s")


def check_review(registry, root, branch, expected):
    """Use the viewer's scan without printing source, IDs or unnamed paths."""
    for path in expected:
        safe_path(path)
    record = registry.current_review(root, branch)
    result = scan(record, detail=True)
    if registry.get(record["id"]) != record:
        raise ReviewError("Registration changed. Run check again.")
    model = result.get("model", {})
    visible = {f["path"] for f in model.get("diff", [])}
    missing = sorted(set(record["include"]).union(expected) - visible)
    parts = [record.get("title") or record["binding"] or "Detached HEAD"]
    parts.append(f"{count(result['count'], 'file')} +{result['added']} -{result['removed']}")
    if model.get("routes"):
        parts.append(count(len(model["routes"]), "flow") + (" inferred" if model.get("automatic") else ""))
        if model.get("limited"):
            parts.append("partial map")
    elif visible:
        parts.append("diff only")
    issues = []
    if not visible:
        issues.append("No saved changes yet.")
    if missing:
        paths = ", ".join(missing[:3]) + (f" and {len(missing)-3} more" if len(missing) > 3 else "")
        issues.append("Missing from Diff: " + paths + ". Check saved paths, ignores or add --include.")
    if result["skipped"]:
        issues.append("Custom ignores blocked named files.")
    if result["staged"]:
        issues.append("Index only." if result["indexOnly"] else "Showing saved files. Check staged edits.")
    if model.get("mapIssue"):
        issues.append(model["mapIssue"])
    elif result["stale"]:
        issues.append("Explicit map outdated. Refresh with add --map.")
    print(" · ".join(parts + issues))
    return 1 if issues else 0


def main():
    from peekcub import read_map
    from proposal import read_plan
    from registrations import Registry
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = cli.add_subparsers(dest="action")
    serve = actions.add_parser("serve", help="Show the private URL and run in this terminal", allow_abbrev=False)
    serve.add_argument("--port", type=port_number, default=DEFAULT_PORT,
                       help=f"Local port (default {DEFAULT_PORT}; 0 chooses a free port)")
    serve.add_argument("--open", action="store_true", help="Open the local dashboard in your browser")
    serve.add_argument("--repo", type=Path, action="append", help="Discover worktrees of this trusted local checkout")
    start = actions.add_parser("start", help="Track saved changes before editing", allow_abbrev=False)
    start.add_argument("title", help="Short task title")
    start.add_argument("files", nargs="*", help="Exact new files to include on save")
    start.add_argument("--base", help="Starting revision if work has already begun")
    kind = start.add_mutually_exclusive_group()
    kind.add_argument("--branch", help="Follow local branch commits only")
    kind.add_argument("--proposal", action="store_true", help="Follow this approved proposal and its named new files")
    check = actions.add_parser("check", help="Check Diff coverage and map warnings without source", allow_abbrev=False)
    check.add_argument("files", nargs="*", help="Additional paths expected in Diff (read-only)")
    check.add_argument("--branch", help="Check a commits-only review")
    plan = actions.add_parser("propose", help="Register a proposed signature tree from stdin")
    plan.add_argument("title", help="Reuse checkout, branch, base and title to revise a proposal")
    plan.add_argument("--base", help="Local commit for existing signatures (default HEAD)")
    add = actions.add_parser("add", help="Update a review or attach an explicit map")
    add.add_argument("base", nargs="?", help="Pin the comparison base once (default current tip)")
    add.add_argument("--title", help="Name or rename this review without changing its Git target")
    add.add_argument("--branch", help="Follow local branch commits instead of working files")
    add.add_argument("--include", action="append", default=[], help="An exact, non-ignored new file")
    add.add_argument("--map", action="store_true", help="Read a named outline or JSON call paths from stdin")
    add.add_argument("--live-map", action="store_true",
                     help="Infer calls in changed files on save. Includes whole functions and nearby callers.")
    args = cli.parse_args()
    try:
        registry = Registry()
        if args.action == "start":
            record = registry.register(Path.cwd(), args.base, args.branch, args.files,
                                       title=args.title, from_proposal=args.proposal)
            kind = "Branch" if args.branch else "Worktree"
            mode = "proposal flows" if record.get("follows") else "live map" if record.get("liveMap") else ""
            print(f"{kind} · {record['title']} · Live diff" + (f" + {mode}" if mode else ""))
        elif args.action == "check":
            return check_review(registry, Path.cwd(), args.branch, args.files)
        elif args.action == "propose":
            record = registry.propose(Path.cwd(), args.title, read_plan(), args.base)
            print("Proposal ·", record["title"])
        elif args.action == "add":
            record = registry.register(Path.cwd(), args.base, args.branch, args.include,
                                       read_map() if args.map else None, live_map=args.live_map, title=args.title)
            print("Registered", record["id"][:8], "from", record["base"][:10])
        else:
            port = getattr(args, "port", DEFAULT_PORT)
            try:
                roots = [p.absolute() for p in (getattr(args, "repo", None) or [Path.cwd()])]
                server = Dashboard(registry, port, roots=roots)
            except OSError as exc:
                if exc.errno not in (errno.EADDRINUSE, errno.EACCES,
                                     getattr(errno, "WSAEADDRINUSE", 10048),
                                     getattr(errno, "WSAEACCES", 10013)):
                    raise
                raise ReviewError(
                    f"Cannot listen on 127.0.0.1:{port}. If PeekCub is already running, "
                    "use its private link or stop it first. For a separate instance, use serve --port PORT."
                ) from exc
            with server:
                print("PeekCub - Open this private link locally", flush=True)
                url = server.origin + "/#" + server.token
                print(url, flush=True)
                if getattr(args, "open", False):
                    import webbrowser
                    webbrowser.open(url)
                print("The dashboard stays running until you select Stop or press Ctrl+C.", flush=True)
                try:
                    server.run()
                except KeyboardInterrupt:
                    server.stopping.set()
            print("PeekCub stopped.")
        return 0
    except ReviewError as exc:
        reason = str(exc)
    except (OSError, KeyError, ValueError, IndexError, TypeError, RecursionError):
        reason = "Check the local checkout, map and dashboard folder."
    print("PeekCub stopped. " + reason, file=sys.stderr)
    return 1


if __name__ == "__main__":
    # Keep redirected summaries and diagnostics readable for agents on Windows.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
