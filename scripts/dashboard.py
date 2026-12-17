"""Run the private dashboard, or register this worktree once with 'add'."""
import argparse
import errno
import hmac
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import re
import secrets
import socket
from socketserver import TCPServer, ThreadingMixIn
import sys
import threading
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from peekcub import read_map, render
from proposal import proposal_view, read_plan
from registrations import Registry
from live_git import scan
from local_git import ReviewError

IDLE_SECONDS = 300
DEFAULT_PORT = 17643


def port_number(value):
    try:
        port = int(value)
    except ValueError:
        port = -1
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be an integer from 0 to 65535")
    return port


class Dashboard(ThreadingMixIn, TCPServer):
    """Read Git only on authenticated demand. Cache small summaries, never source."""
    request_queue_size = 16
    daemon_threads = False
    timeout = 1
    # Rebind after a restart on Unix without weakening Windows exclusive binding.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def __init__(self, registry, port=DEFAULT_PORT):
        self.registry = registry
        self.shell = b"<!doctype html>\n" + render(None, dashboard=True)
        self.token = secrets.token_urlsafe(32)
        self.active = time.monotonic()
        self.lanes = [threading.Lock() for _ in range(8)]
        self.clients = threading.BoundedSemaphore(12)
        self.readers = threading.BoundedSemaphore(3)
        self.cache = {}
        self.hints = {}
        self.stopping = threading.Event()
        super().__init__(("127.0.0.1", port), Request)
        self.authority = "127.0.0.1:" + str(self.server_address[1])
        self.origin = "http://" + self.authority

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
        while not self.stopping.is_set() and time.monotonic() - self.active < IDLE_SECONDS:
            self.handle_request()
        self.stopping.set()

    def current(self, identity, detail, known=None):
        with self.lanes[int(identity[:2], 16) % len(self.lanes)]:
            record = self.registry.get(identity)
            if not record:
                return None
            if record.get("damaged"):
                return dict(state="unavailable", reason="Damaged record · Dismiss and register again")
            stamp = record["revision"]
            cached = self.cache.get(identity)
            if not detail and cached and cached[0] == stamp and time.monotonic() < cached[1]:
                return cached[2]
            if identity not in self.hints or self.hints[identity][0] != stamp:
                self.hints[identity] = stamp, {}
            memo = self.hints[identity][1]
            with self.readers:
                if self.stopping.is_set():
                    return None
                try:
                    if "proposal" in record:
                        result = proposal_view(record, detail, known)
                    else:
                        result = scan(record, detail=detail, memo=memo, known=known)
                        result["version"] += stamp
                        if record["branch"] or result["indexOnly"]:
                            result["version"] += result["tip"]
                except ReviewError as exc:
                    result = dict(state="unavailable", reason=str(exc))
                except (OSError, ValueError, TypeError, KeyError, IndexError):
                    result = dict(state="unavailable", reason="Checkout or revision unavailable.")
            latest = self.registry.get(identity)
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
        if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), b"Bearer " + server.token.encode()):
            return self.reply(403)
        if server.stopping.is_set():
            return self.reply(503)
        server.active = time.monotonic()
        if self.path == "/api/reviews" and self.command == "GET":
            return self.reply(200, server.registry.public())
        if self.path == "/api/stop" and self.command == "POST":
            server.stopping.set()
            return self.reply(200, True)
        match = re.fullmatch(r"/api/reviews/([0-9a-f]{32})(/view)?", self.path)
        if match:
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


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = cli.add_subparsers(dest="action")
    serve = actions.add_parser("serve", help="Show the private URL and run in this terminal", allow_abbrev=False)
    serve.add_argument("--port", type=port_number, default=DEFAULT_PORT,
                       help=f"Local port (default {DEFAULT_PORT}; 0 chooses a free port)")
    plan = actions.add_parser("propose", help="Register a proposed signature tree from stdin")
    plan.add_argument("title", help="Reuse checkout, branch, base and title to revise a proposal")
    plan.add_argument("--base", help="Local commit for existing signatures (default HEAD)")
    add = actions.add_parser("add", help="Register this saved worktree or one local branch")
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
        if args.action == "propose":
            record = registry.propose(Path.cwd(), args.title, read_plan(), args.base)
            print("Proposed", record["id"][:8], "from", record["base"][:10])
        elif args.action == "add":
            record = registry.register(Path.cwd(), args.base, args.branch, args.include,
                                       read_map() if args.map else None, live_map=args.live_map, title=args.title)
            print("Registered", record["id"][:8], "from", record["base"][:10])
        else:
            port = getattr(args, "port", DEFAULT_PORT)
            try:
                server = Dashboard(registry, port)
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
                print(server.origin + "/#" + server.token, flush=True)
                print("Ctrl+C stops the dashboard. It closes after five minutes without a client.", flush=True)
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
    raise SystemExit(main())
