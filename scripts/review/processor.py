"""Route authenticated review requests and report the browser's established wire format."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import TYPE_CHECKING, Final

from contracts import Failure
import graph
from local_git import ReviewError
from stories import recent_commits
from .files_orchestrator import FilesOrchestrator, FilesRequest
from .open_files import FileSelection
from .read_story import ReadStoryUseCase, StoryView
from .resolve_target import Target

if TYPE_CHECKING:
    from dashboard import Request


MAX_ACTION_BYTES: Final = 8192
MAX_FOLDER_ACTION_BYTES: Final = 256 * 1024  # A full folder preview sends one opaque ID per selection.
MAX_ORDER_BYTES: Final = 2 * MAX_FOLDER_ACTION_BYTES  # Current and proposed repository IDs.
SCOPES: Final = ("saved", "staged", "unstaged")
FILE_VERSION: Final = re.compile(r"[0-9a-f]{64}(?:\.[0-9a-f]{64})?")
PAGE_VERSION: Final = re.compile(r"[0-9a-f]{104}(?:[0-9a-f]{24})?")


def _action(request: Request, operation: str, limit: int = MAX_ACTION_BYTES) -> object:
    length = request.headers.get("Content-Length", "")
    if (request.headers.get_content_type() != "application/json" or not length.isdigit() or
            not 0 < int(length) <= limit or request.headers.get("Transfer-Encoding")):
        raise ReviewError(f"Send a small JSON {operation}.")
    return json.loads(request.rfile.read(int(length)))


@dataclass(frozen=True, slots=True)
class ReviewProcessor:
    files_orchestrator: FilesOrchestrator
    read_story: ReadStoryUseCase

    def Process(self, request: Request) -> None:
        path = request.path
        if request.command == "POST" and path in ("/api/graph", "/api/graph/diff", "/api/graph/counts"):
            return self._graph(request)

        route = re.fullmatch(r"/api/(worktrees|stories)/([0-9a-f]+)/(files(?:/[0-9a-f]{32}/[0-9]{1,10})?"
                             r"|files/wait|wait|page/[0-9]{1,10})", path)
        if request.command == "GET" and route:
            collection, key, action = route.groups()
            return self._target(request, Target(collection, key), action)

        if path == "/api/stories" or path.startswith("/api/stories/"):
            return self._stories(request)

        if request.command == "GET" and path == "/api/repositories":
            return self._repositories(request)

        if request.command == "POST" and path == "/api/repositories/order":
            return self._arrange(request)

        if request.command == "GET" and path == "/api/repositories/saved":
            try:
                return request.reply(200, request.server.trees.saved())
            except ReviewError as error:
                return request.reply(400, dict(error=str(error)))

        if request.command == "POST" and path in ("/api/repositories/add", "/api/repositories/forget"):
            return self._folders(request)

        project = re.fullmatch(r"/api/repositories/([0-9a-f]{32})/(worktrees|titles|wait)", path)
        if project and not request.server.trees.contains(project[1]):
            return request.reply(404)
        if request.command == "GET" and project and project[2] == "wait":
            return request.reply(200, request.server.wait_for_project(project[1]))
        if request.command == "GET" and project and project[2] == "titles":
            with request.server.readers:
                trees = request.server.trees
                by_checkout = request.headers.get("X-PeekCub-Delta") == "2"
                titles = trees.labels(project[1]) if by_checkout else trees.titles(project[1])
            return request.reply(200, titles)

        if request.command == "GET" and (project or path == "/api/worktrees"):
            mode = request.headers.get("X-PeekCub-Delta")
            names_only = project is not None and mode == "2"
            compact = mode == "1" or names_only
            force = request.headers.get("X-PeekCub-Refresh") == "1"
            group = project[1] if project else None
            return request.reply(200, request.server.list_trees(compact, force, group, names_only=names_only))

        tree = re.fullmatch(r"/api/worktrees/([0-9a-f]{32})(/view)?", path)
        if request.command == "GET" and tree:
            return self._worktree(request, tree[1], bool(tree[2]))
        request.reply(404)

    def _repositories(self, request: Request) -> None:
        projects = request.server.repositories()
        if request.headers.get("X-PeekCub-Catalog") == "1":
            trees = request.server.trees
            projects = trees.catalog(projects)
            layout = trees.layout.visible({project["group"] for project in projects})
            return request.reply(200, dict(repositories=projects, saved=trees.saved_groups(),
                                           layout=layout, warning=trees.warning))
        return request.reply(200, projects)

    def _arrange(self, request: Request) -> None:
        try:
            data = _action(request, "repository order", MAX_ORDER_BYTES)
            return request.reply(200, request.server.trees.arrange(data))
        except ReviewError as error:
            return request.reply(400, dict(error=str(error)))
        except (ValueError, RecursionError):
            return request.reply(400, dict(error="Choose repositories from the list."))

    def _folders(self, request: Request) -> None:
        server = request.server
        if not server.picker_lock.acquire(blocking=False):
            return request.reply(409)
        try:
            data = _action(request, "repository selection", MAX_FOLDER_ACTION_BYTES)
            adding = request.path == "/api/repositories/add"
            fields = {"ticket", "groups"} if adding else {"groups"}
            if not isinstance(data, dict) or data.keys() != fields:
                raise ReviewError("Choose repositories from the list.")
            groups = data["groups"]
            if (not isinstance(groups, list) or not groups or
                    not all(isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key) for key in groups)):
                raise ReviewError("Choose repositories from the list.")
            selected = list(dict.fromkeys(groups))
            if adding:
                result = server.picker.add(data["ticket"], selected, server.stopping)
                return request.reply(200, result)

            server.trees.forget(selected)
            # Reconcile existing registrations with automatically discovered roots.
            projects = server.trees.catalog(server.repositories())
            return request.reply(200, dict(repositories=projects, saved=server.trees.saved_groups()))
        except ReviewError as error:
            return request.reply(400, dict(error=str(error)))
        except (ValueError, RecursionError):
            return request.reply(400, dict(error="Choose repositories from the list."))
        finally:
            server.picker_lock.release()

    def _graph(self, request: Request) -> None:
        server = request.server
        try:
            data = _action(request, "graph request")
            if not isinstance(data, dict):
                raise ReviewError("Expected a graph request.")
            checkout = server.selected_checkout(data.get("tree"))
            # Local flag hints are revalidated against configuration bytes by LiveRepo.
            config = server.trees.config(data["tree"])
            if request.path == "/api/graph/counts":
                with server.pin_slot():
                    result = graph.counts(checkout, data, config=config)
                return request.reply(200, result)
            read = graph.history if request.path == "/api/graph" else graph.compare
            with server.foreground:
                result = read(checkout, data, config=config)
            return request.reply(200, result)
        except ReviewError as error:
            return request.reply(400, dict(error=str(error)))
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
            return request.reply(400, dict(error="Cannot read local history. Refresh the graph."))

    def _target(self, request: Request, target: Target, action: str) -> None:
        if len(target.key) != (16 if target.collection == "stories" else 32):
            return request.reply(400)
        version = request.headers.get("X-PeekCub-Version", "")
        if action == "wait" and not re.fullmatch("[0-9a-f]{64}", version):
            return request.reply(400)
        if action == "wait":
            return request.reply(200, request.server.wait_for_change(target.collection, target.key, version))
        if action.startswith("page/"):
            return self._page(request, target, version, int(action[5:]))
        if version and not FILE_VERSION.fullmatch(version):
            return request.reply(400)
        if action == "files/wait" and not version:
            return request.reply(400)
        if action == "files/wait":
            return request.reply(200, request.server.wait_for_file(target, version))

        _, _, selected = action.partition("/")
        file_id, _, number = selected.partition("/")
        selection = FileSelection(file_id or None, int(number or 0), version,
                                  request.headers.get("X-PeekCub-Refresh") == "1")
        query = FilesRequest(target, selection)
        try:
            # Bind the opaque file selection to a live checkout before browsing it.
            files = self.files_orchestrator.Orchestrate(query)
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            return request.reply(200, dict(reason="Cannot read this checkout. Retrying…"))
        if isinstance(files, Failure):
            return request.reply(200, dict(reason=files.reason))
        return request.reply(200 if files.value is not None else 404, files.value)

    def _page(self, request: Request, target: Target, version: str, number: int) -> None:
        scope = request.headers.get("X-PeekCub-Scope", "saved")
        if not PAGE_VERSION.fullmatch(version) or scope not in SCOPES:
            return request.reply(400)
        try:
            result = request.server.page(target.collection, target.key, scope, (version, number))
        except ReviewError as error:
            return request.reply(200, dict(reason=str(error)))
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            return request.reply(200, dict(reason="File unavailable. Refresh the review."))
        return request.reply(200 if result is not None else 404, result)

    def _worktree(self, request: Request, key: str, detail: bool) -> None:
        headers = request.headers
        scope = headers.get("X-PeekCub-Scope", "saved")
        if scope not in SCOPES or (not detail and scope != "saved"):
            return request.reply(400)
        result = request.server.current(key, detail, headers.get("X-PeekCub-Version"),
                                        force=headers.get("X-PeekCub-Refresh") == "1", scope=scope,
                                        partial=headers.get("X-PeekCub-Delta") == "2")
        return request.reply(200 if result is not None else 404, result)

    def _stories(self, request: Request) -> None:
        server = request.server
        try:
            if request.command == "POST":
                return self._change(request)
            if request.path == "/api/stories/live-count":
                return request.reply(200, dict(live=server.stories.live_count()))
            if request.path == "/api/stories":
                return self._index(request)
            commits = re.fullmatch(r"/api/stories/commits/([0-9a-f]{32}|[0-9a-f]{16})", request.path)
            if commits:
                return self._commits(request, commits[1])
            item = re.fullmatch(r"/api/stories/([0-9a-f]{16})(/view)?", request.path)
            if item:
                return self._story(request, item[1], bool(item[2]))
            return request.reply(404)
        except ReviewError as error:
            return request.reply(400, dict(error=str(error)))
        except (ValueError, OSError, KeyError, TypeError, RecursionError):
            return request.reply(400, dict(error="Check the story, worktree and local revision."))

    def _index(self, request: Request) -> None:
        mode = request.headers.get("X-PeekCub-Delta")
        if mode in ("1", "2"):
            known = request.headers.get("X-PeekCub-Version", "")
            return request.reply(200, request.server.story_index(known, counts=mode == "1"))
        return request.reply(200, request.server.stories.list())

    def _change(self, request: Request) -> None:
        if request.path not in ("/api/stories", "/api/stories/counts", "/api/stories/prepare", "/api/stories/wait"):
            return request.reply(404)
        data = _action(request, "story action")
        if request.path == "/api/stories/wait":
            return request.reply(200, request.server.wait_for_stories(data))
        if request.path == "/api/stories/prepare":
            request.server.prepare_pins(data)
            return request.reply(200, True)
        if request.path == "/api/stories/counts":
            return request.reply(200, request.server.story_counts(data))
        return request.reply(200, request.server.edit_stories(data, request.headers.get("X-PeekCub-Version", "")))

    def _commits(self, request: Request, key: str) -> None:
        server = request.server
        with server.foreground:
            if len(key) == 16:
                items = server.stories.commits(key)
            else:
                items = recent_commits(server.selected_checkout(key), memo=server.trees.config(key))
        return request.reply(200, items)

    def _story(self, request: Request, key: str, detail: bool) -> None:
        headers = request.headers
        scope = headers.get("X-PeekCub-Scope", "saved")
        if detail and scope not in SCOPES:
            return request.reply(400)
        query = StoryView(key, detail, headers.get("X-PeekCub-Refresh") == "1",
                          headers.get("X-PeekCub-Version"), scope, headers.get("X-PeekCub-Delta") == "2")
        # Keep the open diff independent of background summary reads.
        story = self.read_story.Execute(query)
        if isinstance(story, Failure):
            return request.reply(200, dict(state="unavailable", reason=story.reason))
        return request.reply(200 if story.value is not None else 404, story.value)
