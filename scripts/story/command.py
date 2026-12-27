from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import TypeVar

from contracts import Failure, Result, Success
from local_git import ReviewError
from stories import Commit, Story, StoryStore
from .arguments import Arguments, arguments
from .edit import EditRequest, EditUseCase
from .export_skill import ExportSkillRequest, ExportSkillUseCase
from .inspect_live import InspectLiveUseCase, LiveStatus
from .register import RegisterRequest, RegisterUseCase
from .review import ReviewRequest, ReviewUseCase
from .show import ShowRequest, ShowUseCase, SliceDetails
from .watch_orchestrator import WatchOrchestrator


_Payload = TypeVar("_Payload")


@dataclass(frozen=True, slots=True)
class StoryCommand:
    store: StoryStore
    register: RegisterUseCase
    watch_orchestrator: WatchOrchestrator
    show: ShowUseCase
    edit: EditUseCase
    review: ReviewUseCase
    export_skill: ExportSkillUseCase

    @classmethod
    def create(cls, path: Path) -> "StoryCommand":
        store = StoryStore(path)
        register = RegisterUseCase(store)
        return cls(store, register, WatchOrchestrator(register, InspectLiveUseCase(store)),
                   ShowUseCase(store), EditUseCase(store), ReviewUseCase(store), ExportSkillUseCase())

    def run(self, argv: list[str]) -> int:
        args = arguments(argv)
        if sys.stdout:
            sys.stdout.reconfigure(encoding="utf-8")
        try:
            result = self._dispatch(args)
        except (OSError, ReviewError, ValueError) as error:
            result = Failure.from_error(error)
        finally:
            self.store.close()

        if isinstance(result, Failure):
            return self._report_failure(args, result)
        return 0

    def _dispatch(self, args: Arguments) -> Result[None]:
        if args.action == "skill":
            request = ExportSkillRequest(args.shell, args.output)
            # Generate the skill for this exact app or checkout.
            exported = self.export_skill.Execute(request)
            return self._report(args, exported, print_skill)

        if args.action == "list":
            return self._report(args, Success(self.store.list()), print_list)
        if args.action == "commits":
            return self._report(args, Success(self.store.commits(args.id)), print_commits)
        if args.action == "show":
            selection = ShowRequest(args.id, args.scope, args.file)
            # Disclose only the selected portion of this comparison.
            shown = self.show.Execute(selection)
            return self._report(args, shown, print_slice)

        if args.action in ("watch", "add"):
            return self._register(args)

        changed = self._change(args)
        if isinstance(changed, Failure):
            return changed
        if args.json:
            print(json.dumps(dict(action=args.action, id=args.id)))
            return Success(None)
        print("Updated Stories.")
        return Success(None)

    def _register(self, args: Arguments) -> Result[None]:
        request = RegisterRequest(args.worktree, args.title, args.label, args.commit, args.base)
        if args.action == "watch":
            # Check the live state after registration so paused tracking stays visible.
            watched = self.watch_orchestrator.Orchestrate(request)
            return self._report(args, watched, print_watch)

        # Add a comparison without starting a worktree scan.
        registered = self.register.Execute(request)
        if isinstance(registered, Failure):
            return registered
        if args.json:
            print(json.dumps(registered.value))
            return Success(None)
        print("Added" if registered.value["added"] else "Already tracking", registered.value["id"], "in", args.title)
        return Success(None)

    def _change(self, args: Arguments) -> Result[None]:
        if args.action == "edit":
            change = EditRequest(args.id, args.label, args.position, args.base, args.commit, args.first_parent)
            # Apply the selected fields in place.
            return self.edit.Execute(change)

        if args.action == "review" and args.version is not None:
            mark = ReviewRequest(args.id, args.version)
            # Verify the comparison before accepting the reviewed mark.
            return self.review.Execute(mark)

        if args.action == "rename" and not self.store.get(args.id):
            return Failure("Slice ID not found. Use rename-story STORY_ID for a whole story.")
        if args.action == "move":
            self.store.edit("move", args.id, args.position)
            return Success(None)
        if args.action in ("rename", "rename-story"):
            self.store.edit(args.action, args.id, args.title)
            return Success(None)

        self.store.edit(args.action, args.id)
        return Success(None)

    def _report(self, args: Arguments, result: Result[_Payload], display: Callable[[_Payload], None]) -> Result[None]:
        if isinstance(result, Failure):
            return result
        if args.json:
            print(json.dumps(result.value))
            return Success(None)
        display(result.value)
        return Success(None)

    def _report_failure(self, args: Arguments, result: Failure) -> int:
        message = result.reason
        if isinstance(result.cause, (FileNotFoundError, NotADirectoryError)) and args.action in (
                "show", "commits", "edit", "review"):
            message = ("A path in the saved checkout is unavailable. Check the original folder and try again. "
                       "If it moved, restore it or use story add with --worktree at the new location.")
        if args.json:
            print(json.dumps(dict(error=message)), file=sys.stderr)
            return 1
        print("PeekCub:", message, file=sys.stderr)
        return 1


def print_skill(result: str | Path) -> None:
    if isinstance(result, Path):
        print("Verified", result)
        return
    print(result, end="")


def print_commits(commits: list[Commit]) -> None:
    for commit in commits:
        print(commit["oid"], json.dumps(commit["subject"], ensure_ascii=False))


def print_watch(result: LiveStatus) -> None:
    print("Stories →", result["title"], "→", result["label"], "| Live", result["id"])
    start = "Empty tree" if result["initial"] else result["baseline"][:10]
    print("Watching from", start, "·", result["count"],
          "changed file" if result["count"] == 1 else "changed files")
    if result["blocked"]:
        print("Incomplete review. Check the blocked files in PeekCub.")


def print_list(stories: list[Story]) -> None:
    if not stories:
        print("No stories yet.")
    for story in stories:
        print(story["title"], "| Story", story["id"])
        for number, row in enumerate(story["slices"], 1):
            target = row["tip"][:10] if row["tip"] else row["branch"] or "Detached HEAD"
            start = "Empty tree" if row["initial"] else row["baseline"][:10]
            print(f'  {number}. {row["title"]}  |  {row["project"]} · {start} → {target}  |  {row["id"]}')


def print_slice(data: SliceDetails) -> None:
    start = "Empty tree" if data["initial"] else data["baseline"][:10]
    end = data["tip"][:10] if data["tip"] else "Worktree"
    if data["scope"] == "unstaged":
        start = "Index"
    elif data["indexOnly"]:
        end = "Index"
    print(start, "→", end)
    print(data["project"], "·", data["scope"], "·", data["count"], "file" if data["count"] == 1 else "files",
          "+" + str(data["added"]), "-" + str(data["removed"]))
    if data["skipped"]:
        print("Incomplete review. Check the blocked files in PeekCub.")
    for file in data["files"]:
        print(file["kind"], json.dumps(file["path"], ensure_ascii=False),
              "+" + str(file["added"]), "-" + str(file["removed"]), file.get("target", ""))
        if file.get("note"):
            print(" ", file["note"])
        for hunk in file.get("hunks", []):
            print(f'@@ -{hunk["before"]},{len(hunk["removed"])} +{hunk["after"]},{len(hunk["added"])} @@')
            for sign, lines in (("-", hunk["removed"]), ("+", hunk["added"])):
                for line in lines:
                    # Do not send control sequences from repository text to the terminal.
                    print(sign + "".join(c if c.isprintable() or c == "\t" else ascii(c)[1:-1] for c in line))
    if "reviewed" in data:
        print("Reviewed" if data["reviewed"] else "Not reviewed")
    if "version" in data:
        print("Version", data["version"])
