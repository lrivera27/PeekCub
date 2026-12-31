"""Loopback HTTP server for the read-only worktree viewer."""
from __future__ import annotations

from _thread import LockType
import argparse
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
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
from typing import TYPE_CHECKING, TypeAlias

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_git import Checkout, LiveChecks, Memo, branch_name, pinned, pinned_counts, scan
from stories import StoryStore, StoryReader, StorySummaries, require_review, saved_checkout
from local_watch import ChangeHint, ListActivity, count_current, wait_for_activity
from worktrees import Record, RepositoryRow, WorktreeRow, Worktrees
from local_git import ReviewError
from contracts import Failure
from review.files_orchestrator import FilesOrchestrator
from review.open_files import FileBrowser, OpenFilesUseCase
from review.preferences import Preferences
from review.processor import ReviewProcessor
from review.read_story import ReadStoryUseCase
from review.repositories import AddRepositoriesUseCase, RepositoryPicker
from review.repository_store import RepositoryStore
from review.resolve_target import ResolveTargetUseCase, Target

if TYPE_CHECKING:
    from app_updates import AppUpdates


Payload: TypeAlias = dict[str, object]
Counts: TypeAlias = dict[str, Payload]
Address: TypeAlias = tuple[str, int]


@dataclass(frozen=True, slots=True)
class Summary:
    row: WorktreeRow
    valid: bool


@dataclass(frozen=True, slots=True)
class PinPreview:
    tree: str
    generation: object
    refs: dict[str, Record]
    counts: Counts


def port_number(value: str) -> int:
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
    reader_limit = 4
    daemon_threads = False
    timeout = 1
    # Rebind after a restart on Unix without weakening Windows exclusive binding.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def __init__(self, port: int = 0, roots: Iterable[Path] | Callable[[], Iterable[Path]] = (),
                 preferences: Path | None = None) -> None:
        self.preferences = Preferences(preferences)
        self.choose_checkout: Callable[[], Path | None] | None = None
        self.updates: AppUpdates | None = None
        self.offline = False
        self.picker_lock = threading.Lock()
        store = RepositoryStore(preferences.with_name("repositories.sqlite3") if preferences else None)
        self.trees = Worktrees(roots, store=store)
        self.picker = RepositoryPicker(self.trees, AddRepositoriesUseCase(self.trees))
        if getattr(__loader__, "archive", None):
            self.shell = __loader__.get_data("viewer.html")
        else:
            from viewer import render
            self.shell = b"<!doctype html>\n" + render()
        self.token = secrets.token_urlsafe(32)
        self.open_ticket: str | None = None
        self.session_lock = threading.Lock()
        self.window_id: str | None = None
        self.close_at: float | None = None
        # Use the full first byte of the worktree ID. A busy checkout should
        # rarely hold up a different one or prevent sharing its Story count.
        self.lanes = [threading.Lock() for _ in range(256)]
        self.clients = threading.BoundedSemaphore(12)
        self.readers = threading.BoundedSemaphore(self.reader_limit)
        # A foreground read and its successor can run while counts fill the background pool.
        self.foreground = threading.BoundedSemaphore(2)
        self.waiters = threading.BoundedSemaphore(3)
        self.background_waiters = threading.BoundedSemaphore(2)
        self.cache: Counts = {}
        self.hints: dict[str, Memo] = {}
        self.in_flight: dict[str, Memo] = {}
        self.watches: dict[str, ChangeHint] = {}
        # Windows cancels a pending directory notification when its issuing
        # thread exits. All arms/rearms share a stable thread across HTTP calls.
        self.notifications = ThreadPoolExecutor(max_workers=1, thread_name_prefix="peekcub-changes")
        self.file_browser = FileBrowser(self.notifications)
        self.checks = LiveChecks()
        self.stories = StoryStore(preferences.with_name("stories.sqlite3") if preferences else None,
                                  config=self.trees.config)
        self.story_summaries = StorySummaries(self.stories, self.notifications, self.story_hints,
                                              self.live_story_count)
        self.story_reader = StoryReader(self.stories, self.notifications, self.checks, self.story_summaries.open_hints)
        self.resolve_target = ResolveTargetUseCase(self.trees, self.stories)
        files_orchestrator = FilesOrchestrator(self.resolve_target, OpenFilesUseCase(self.file_browser, self.foreground))
        self.reviews = ReviewProcessor(files_orchestrator, ReadStoryUseCase(
            self.story_reader, self.story_summaries, self.readers, self.foreground))
        self.pin_reader = threading.Lock()
        self.pin_preview: PinPreview | None = None
        self.stopping = threading.Event()
        super().__init__(("127.0.0.1", port), Request)
        self.authority = "127.0.0.1:" + str(self.server_address[1])
        self.origin = "http://" + self.authority

    def server_close(self) -> None:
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

    def worktree_lock(self, key: str) -> LockType:
        return self.lanes[int(key[:2], 16)]

    def watch(self, key: str, record: Record) -> ChangeHint:
        if key not in self.watches:
            self.watches[key] = self.notifications.submit(ChangeHint, record, worktree=True).result()
        return self.watches[key]

    def _summary(self, row: WorktreeRow, *, start_watch: bool = True) -> Summary:
        # Never block discovery on a diff still being calculated.
        stale = row.copy()
        stale["stale"] = True
        key = row["id"]
        # A scoped list can be opened immediately. Only start the potentially
        # expensive directory watch when its first count or diff is requested.
        if not start_watch and key not in self.watches:
            return Summary(stale, True)
        # A periodic poll without a directory watch isn't evidence of a
        # new save. Let a busy list finish checking the other rows first.
        watch = self.watches.get(key)
        if watch is not None and not watch.handles:
            stale["polling"] = True
        lane = self.worktree_lock(key)
        if not lane.acquire(blocking=False):
            return Summary(stale, not start_watch)
        try:
            if key in self.in_flight:
                return Summary(stale, True)
            record = self.trees.get(key)
            if not record:
                return Summary(stale, False)
            watch = self.watch(key, record)
            changes = self.notifications.submit(watch.changes).result()
            cached = self.cache.get(key)
            moved = cached and "head" in cached and (
                row["oid"] != cached["head"] or row["binding"] != cached.get("binding"))
            if (changes == set() and cached and not moved and cached["state"] in ("clean", "changed")
                    and cached.get("scope", "saved") == "saved" and count_current(self.hints.get(key))):
                current = row.copy()
                current["summary"] = cached
                return Summary(current, True)

            self.cache.pop(key, None)
            # Discovery consumes notifications before the count request.
            # Carry exact save names across that gap or discard the tally.
            memo = self.hints.get(key)
            if memo and (changes is None or moved or cached and not changes):
                memo.pop("counted", None)
            elif memo and changes and "counted" in memo:
                memo["counted"].saved.update(changes)
            # Only Git metadata can invalidate the branch or tip.
            valid = (not moved and changes is not None
                     and all(path.partition("/")[0].lower() != ".git" for path in changes))
            return Summary(stale, valid)
        finally:
            lane.release()

    def _recent(self, group: str | None, names_only: bool) -> list[WorktreeRow] | None:
        recent = self.trees.recent(group)
        if not recent:
            return None
        rows: list[WorktreeRow] = []
        for row in recent:
            if row.get("pendingTip") and not names_only:
                return None
            # A new checkout can finish linking its branch while the first
            # count is pending. No completed watch can invalidate that label.
            pending = row["id"] not in self.watches or row["id"] in self.in_flight
            if group is not None and pending and not self._current_checkout(row):
                return None
            summary = self._summary(row, start_watch=group is None)
            if not summary.valid:
                return None
            rows.append(summary.row)
        return rows

    def _current_checkout(self, row: WorktreeRow) -> bool:
        try:
            checkout = self.trees.checkout(row["id"])
            return branch_name(checkout.store) == row["binding"]
        except (OSError, ValueError, ReviewError):
            return False

    def repositories(self) -> list[RepositoryRow]:
        projects = self.trees.repositories()
        self._close_removed()
        return projects

    def list_trees(self, compact: bool = False, force: bool = False,
                   group: str | None = None, *, names_only: bool = False) -> list[WorktreeRow]:
        # Inventory and counts have different lifetimes.
        recent = self._recent(group, names_only) if compact and not force else None
        if recent is not None:
            return recent
        items = self.trees.public() if group is None else self.trees.in_project(group, names_only=names_only)
        self._close_removed()
        if compact:
            return [self._summary(row, start_watch=group is None).row for row in items]
        return items

    def _close_removed(self) -> None:
        for identity in list(self.watches):
            if self.trees.get(identity) is not None:
                continue
            # A departing checkout may still have a reader. Retry cleanup on
            # the next discovery instead of delaying newly arrived worktrees.
            lane = self.worktree_lock(identity)
            if not lane.acquire(blocking=False):
                continue
            try:
                if self.trees.get(identity) is not None:
                    continue
                watch = self.watches.pop(identity, None)
                if watch:
                    watch.close()
                self.cache.pop(identity, None)
                self.hints.pop(identity, None)
                self.in_flight.pop(identity, None)
            finally:
                lane.release()

    def selected_checkout(self, identity: object) -> Checkout:
        if not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{32}", identity):
            raise ReviewError("Choose a worktree from the list.")
        return self.trees.checkout(identity)

    def story_hints(self, ref: Record, *, opening: bool = False, force: bool = False) -> Payload:
        """Share checked config and inventory hints, including counts for an open.

        LiveRepo checks the config bytes, base and index stamp before reuse
        and examines the actual filesystem paths again on every scan.
        The patch reader also checks path order and line totals.
        """
        key = self.trees.story_key(ref)
        if force:
            # User ignore settings can change outside the watched checkout.
            # An earlier worktree count must not undo this manual refresh.
            with self.worktree_lock(key):
                self.cache.pop(key, None)
                self.in_flight.pop(key, None)
            return {}
        lane = self.worktree_lock(key)
        if ref["tip"] or not lane.acquire(blocking=False):
            return self.trees.config(key)
        try:
            memo = self.hints.get(key)
            if not memo:
                return self.trees.config(key)
            hints = {k: memo[k] for k in ("config", "excludes", "autocrlf", "filters", "paths", "index")
                     if k in memo}
            watch = self.watches.get(key)
            numstat = memo.get("numstat")
            if (opening and key in self.cache and isinstance(numstat, tuple) and numstat[0] == ref["baseline"]
                    and watch and watch.unchanged()):
                hints["numstat"] = numstat
            return hints
        finally:
            lane.release()

    def live_story_count(self, ref: Record) -> Payload | None:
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

    def watch_token(self, key: str) -> object | None:
        lane = self.worktree_lock(key)
        if not lane.acquire(blocking=False):
            return None
        try:
            watch = self.watches.get(key)
            if watch:
                return watch.token()
        finally:
            lane.release()

    def prepare_pins(self, visible: object) -> None:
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
                self.pin_preview = PinPreview(tree, generation, refs, counts)
            finally:
                self.pin_reader.release()
        except (ReviewError, OSError, ValueError, KeyError, TypeError):
            return  # Read-ahead is optional. Visible rows still have a normal request.

    def prepared_counts(self, targets: dict[str, Record]) -> Counts:
        preview = self.pin_preview
        if not preview:
            return {}
        if preview.generation is not self.watch_token(preview.tree):
            return {}
        try:
            saved_checkout(next(iter(preview.refs.values())))
        except (ReviewError, OSError, ValueError, KeyError, TypeError):
            return {}
        return {key: preview.counts[key] for key, ref in preview.refs.items() if targets.get(key) == ref}

    def story_index(self, known: str = "", *, counts: bool = True) -> Payload:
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
    def pin_slot(self) -> Iterator[None]:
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

    def story_counts(self, items: object) -> Counts:
        ready: Counts = {}
        pins: dict[str, dict[str, Record]] = {}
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

    def edit_stories(self, data: object, known: str = "") -> Payload:
        if not isinstance(data, dict):
            raise ReviewError("Expected a story action.")
        action = data.get("action")
        if action == "add":
            return self._add_story(data)

        key, value = data.get("id"), data.get("value")
        if action == "review" and value is not None:
            self._verify_review(key, value)

        if action == "edit-slice":
            with self.foreground:
                changed = self.stories.edit(action, key, value, known=known)
        else:
            changed = self.stories.edit(action, key, value, known=known)
        if changed:
            return dict(changed, result={})
        return self._story_snapshot({})

    def _verify_review(self, key: object, version: object) -> None:
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{16}", key):
            raise ReviewError("Choose an existing slice.")
        with self.foreground:
            current = self.story_reader.view(key, version, force=True)
        require_review(current, version)

    def _add_story(self, data: Payload) -> Payload:
        if data.keys() - {"action", "tree", "story", "title", "name", "commit", "base", "displayed"}:
            raise ReviewError("Choose a known worktree.")
        with self.foreground:
            result = self.stories.add(self.selected_checkout(data.get("tree")),
                                      title=data.get("title"), story=data.get("story"),
                                      name=data.get("name"), commit=data.get("commit"), base=data.get("base"),
                                      displayed=data.get("displayed"))
        return self._story_snapshot(result)

    def _story_snapshot(self, result: Payload) -> Payload:
        groups, _, version = self.stories.index()
        return dict(stories=groups, result=result, version=version)

    def page(self, collection: str, key: str, scope: str, page: tuple[str, int]) -> Payload | None:
        # Resolve a version in a fresh comparison, never a client-provided path or revision.
        with self.foreground:
            target = Target(collection, key)
            # Require the same registration used by the foreground file browser.
            resolved = self.resolve_target.Execute(target)
            if isinstance(resolved, Failure):
                raise resolved.cause or ReviewError(resolved.reason)
            if resolved.value is None:
                return None
            if resolved.value.get("tip"):
                return pinned(resolved.value, {}, page=page)
            if collection == "stories":
                return scan(resolved.value, scope=scope, page=page)
            # The previous model supplies an opaque version-to-path lookup.
            # A concurrent poll owns its memo, so take only a shallow snapshot.
            with self.worktree_lock(key):
                hints = self.hints.get(key) or self.in_flight.get(key) or {}
                memo = hints.copy()
            return scan(resolved.value, scope=scope, page=page, memo=memo)

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request: socket.socket, address: Address) -> None:
        if not self.clients.acquire(blocking=False):
            self.shutdown_request(request)
            return
        request.settimeout(5)
        super().process_request(request, address)

    def process_request_thread(self, request: socket.socket, address: Address) -> None:
        try:
            super().process_request_thread(request, address)
        finally:
            self.clients.release()

    def handle_error(self, request: socket.socket, address: Address) -> None:
        # Never print request paths, headers or source in a terminal traceback.
        pass

    def run(self) -> None:
        while not self.stopping.is_set():
            self.handle_request()
            if self.updates and self.close_at is None and self.window_id != "" and not self.stopping.is_set():
                self.updates.tick()
            # A navigation may be a reload. Let the replacement page attach.
            if self.close_at is not None and time.monotonic() >= self.close_at:
                self.stopping.set()
        self.stopping.set()

    def wait_for_project(self, group: str) -> ListActivity | None:
        keys = self.trees.registered_ids(group)
        watches = {key: watch for key in keys
                   if key not in self.in_flight and (watch := self.watches.get(key)) is not None}
        if keys and not watches and sys.platform == "linux":
            # Reuse the first tree's recursive watch while counts are pending.
            # A second temporary watch would walk the same directories twice.
            key = keys[0]
            with self.worktree_lock(key):
                record = self.trees.get(key)
                watches = {key: self.watch(key, record)} if record else {}
        # While the first counts run, no completed tree may own an available
        # watch. A new linked checkout should still wake the selected list.
        early = self.trees.watch_directory(group) if keys and not watches else None
        return self._wait_for_list(watches, early)

    def wait_for_stories(self, items: object) -> ListActivity | None:
        targets = self.stories.selected(items)
        watches: dict[str, ChangeHint] = {}
        with self.story_summaries.lock:
            for key, ref in targets.items():
                if ref["tip"]:
                    continue
                entry = self.story_summaries.recent.get(key)
                # A live slice at HEAD may be sharing a worktree count.
                same = entry and entry[1] and entry[1][0] == ref
                watch = entry[0] if entry and same else self.watches.get(self.trees.story_key(ref))
                if watch:
                    watches[key] = watch
        return self._wait_for_list(watches)

    def _wait_for_list(self, watches: dict[str, ChangeHint], early: Path | None = None) -> ListActivity | None:
        if not watches and early is None:
            return None
        if not self.background_waiters.acquire(blocking=False):
            return None
        try:
            return wait_for_activity(watches, early)
        finally:
            self.background_waiters.release()

    def wait_for_file(self, target: Target, version: str) -> bool | None:
        # Only the registered checkout and last successful file read own this watch.
        resolved = self.resolve_target.Execute(target)
        if isinstance(resolved, Failure):
            return None
        if resolved.value is None:
            return None
        with self.file_browser.lock:
            last = self.file_browser.last
            if self.file_browser.record != resolved.value or not last or last[2] != version:
                return None
            watch = self.file_browser.watch
        return self._wait_for_watch(watch)

    def wait_for_change(self, collection: str, key: str, version: str) -> bool | None:
        # Hold neither a Git reader nor a worktree lock while the browser
        # waits. A timeout or a tab change must not delay another selection.
        if collection == "stories":
            reader = self.story_reader
            with reader.lock:
                watch = reader.watch if reader.item == key else None
                cached = reader.summary
        else:
            watch, cached = self.watches.get(key), self.cache.get(key)
        if not watch:
            return None
        if not cached or cached.get("version") != version:
            return True
        return self._wait_for_watch(watch)

    def _wait_for_watch(self, watch: ChangeHint | None) -> bool | None:
        if not watch or not self.waiters.acquire(blocking=False):
            return None
        try:
            return watch.wait()
        finally:
            self.waiters.release()

    def current(self, identity: str, detail: bool, known: str | None = None, *, force: bool = False,
                scope: str = "saved", partial: bool = False) -> Payload | None:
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
            if not force and changes == set() and cached and self._matches(cached, detail, known, scope):
                return cached
            # Give this scan exclusive use of the old hints. A newer request
            # starts independently and owns publication even if it finishes first.
            memo = self.hints.pop(identity, None)
            if memo is None:
                memo = self.trees.config(identity)
            self.in_flight[identity] = memo
            self.cache.pop(identity, None)

        reusable = cached and (changes == set() or partial and cached.get("version") == known)
        incremental = not force and (not detail or reusable)
        full_read = detail and scope == "saved" and (force or not known)
        started = time.monotonic() if full_read else None
        result: Payload | None = None
        try:
            with self.foreground if detail else self.readers:
                if self.stopping.is_set() or self.trees.get(identity) != record:
                    return None
                result = scan(record, detail=detail, memo=memo, known=known, scope=scope,
                              changes=changes if incremental else None)
        except ReviewError as exc:
            result = dict(state="unavailable", reason=str(exc))
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            result = dict(state="unavailable", reason="Checkout or revision unavailable.")
        finally:
            self._finish_read(identity, memo, result, started)
        if self.trees.get(identity) != record:
            return None
        return result

    def _finish_read(self, identity: str, memo: Memo, result: Payload | None, started: float | None) -> None:
        with self.worktree_lock(identity):
            if self.in_flight.get(identity) is not memo:
                return
            del self.in_flight[identity]
            if result is None or self.trees.get(identity) is None:
                return
            self.hints[identity] = memo
            self.cache[identity] = {key: value for key, value in result.items() if key != "model"}

            # Opening a saved diff or forcing it to refresh checks every file.
            # Schedule verification from the start of that read. A long scan
            # must not extend the interval or consume saves that arrived during it.
            if started is None or result.get("skipped") or result.get("state") not in ("clean", "changed"):
                return
            watch = self.watches.get(identity)
            if watch is not None:
                watch.schedule_check(started)

    @staticmethod
    def _matches(cached: Payload, detail: bool, known: str | None, scope: str) -> bool:
        if cached.get("scope", "saved") != scope:
            return False
        if cached["state"] == "clean":
            return True
        return cached["state"] == "changed" and (not detail or cached["version"] == known)


class Request(BaseHTTPRequestHandler):
    server: Dashboard

    def log_message(self, *args: object) -> None:
        pass

    def reply(self, status: int, data: object = None, html: bool = False) -> None:
        body = data if html and isinstance(data, bytes) else json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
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

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self.reply(code)

    def route(self) -> None:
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
            return self._redeem(auth)
        if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), b"Bearer " + server.token.encode()):
            return self.reply(403)
        if server.stopping.is_set():
            return self.reply(503)
        if self.command == "POST" and self.path in ("/api/window/open", "/api/window/close"):
            return self._window()
        if self.command == "GET" and self.path == "/api/preferences":
            settings = server.preferences.values
            extra = {"canOpen": True} if server.choose_checkout else {}
            updates = server.updates.status() if server.updates else dict(state="offline" if server.offline else "source")
            return self.reply(200, {**settings, **extra, "appUpdate": updates})
        if server.updates and self.path.startswith("/api/updates"):
            return self._updates(server.updates)
        if self.command == "POST" and self.path == "/api/open" and server.choose_checkout:
            return self._open(server.choose_checkout)
        setting = re.fullmatch(r"/api/preferences/(sort|hideClean|theme|layout|wrap|landing|startup)/([a-z0-9]+)", self.path)
        if setting and self.command == "POST":
            saved = server.preferences.update(*setting.groups())
            return self.reply(200 if saved else 400, True if saved else None)
        if self.path == "/api/stop" and self.command == "POST":
            server.stopping.set()
            return self.reply(200, True)

        # Review requests may access local files only after session checks.
        server.reviews.Process(self)

    def _redeem(self, auth: list[str]) -> None:
        # Retire the one-use launch ticket before sending the token.
        server = self.server
        with server.session_lock:
            if (not server.open_ticket or len(auth) != 1 or
                    not hmac.compare_digest(auth[0].encode(), b"Bearer " + server.open_ticket.encode())):
                return self.reply(403)
            server.open_ticket = None
            session = server.token
        return self.reply(200, dict(token=session))

    def _window(self) -> None:
        server = self.server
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

    def _updates(self, updates: AppUpdates) -> None:
        if self.path == "/api/updates/wait" and self.command == "GET":
            return self._wait_for_update(updates)
        if self.path == "/api/updates" and self.command == "POST":
            updates.tick(manual=True)
        if self.path == "/api/updates":
            return self.reply(200, updates.status())
        if self.command != "POST":
            return self.reply(404)
        install = re.fullmatch(r"/api/updates/install/([a-f0-9]{40})", self.path)
        if install and not updates.install(install[1]):
            return self.reply(409)
        if install:
            return self.reply(202, updates.status())
        if self.path not in ("/api/updates/on", "/api/updates/off"):
            return self.reply(404)
        value = self.path.rsplit("/", 1)[1]
        if not updates.enable(value == "on"):
            return self.reply(409)
        self.server.preferences.update("updates", value)
        return self.reply(200, updates.status())

    def _wait_for_update(self, updates: AppUpdates) -> None:
        if not self.server.background_waiters.acquire(blocking=False):
            return self.reply(200, updates.status())
        try:
            result = updates.wait_for_result()
        finally:
            self.server.background_waiters.release()
        return self.reply(200, result)

    def _open(self, choose_checkout: Callable[[], Path | None]) -> None:
        server = self.server
        if not server.picker_lock.acquire(blocking=False):
            return self.reply(409)
        try:
            server.picker.preview = None
            chosen = choose_checkout()
            if not chosen or server.stopping.is_set():
                return self.reply(200, {})
            return self.reply(200, server.picker.open(chosen))
        except ReviewError as exc:
            return self.reply(200, dict(error=str(exc)))
        except (OSError, ValueError):
            return self.reply(200, dict(error="Choose a local Git repository or a folder containing repositories."))
        finally:
            server.picker_lock.release()

    def handle_api(self) -> None:
        try:
            self.route()
        except (OSError, ReviewError, ValueError, TypeError):
            self.reply(503)

    do_GET = do_POST = handle_api
