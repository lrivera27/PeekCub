from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict

from contracts import Failure, Result, Success
from live_git import pinned, scan
from local_git import ReviewError
from stories import StoryStore
from .saved_slice import saved_slice


@dataclass(frozen=True, slots=True)
class ShowRequest:
    item: str
    scope: str
    file: str | None


class Hunk(TypedDict):
    before: int
    after: int
    removed: list[str]
    added: list[str]


class FileSummary(TypedDict):
    path: str
    kind: str
    added: int
    removed: int
    target: NotRequired[str]
    note: NotRequired[str | None]
    blocked: NotRequired[bool]
    mode: NotRequired[str]
    view: NotRequired[str]
    gitlink: NotRequired[list[str]]
    noNewline: NotRequired[list[bool]]


class ViewerFile(FileSummary):
    base: NotRequired[list[str]]
    edits: NotRequired[list[list[int | list[str]]]]


class ShownFile(FileSummary):
    hunks: NotRequired[list[Hunk]]


class ViewerModel(TypedDict):
    diff: list[ViewerFile]


class Unavailable(TypedDict):
    state: Literal["unavailable"]
    reason: str


class Counts(TypedDict):
    state: Literal["clean", "changed"]
    scope: str
    count: int
    added: int
    removed: int
    staged: int
    untracked: int
    indexOnly: bool
    blocked: int
    skipped: bool


class SliceDetails(Counts):
    project: str
    branch: str
    baseline: str
    tip: str | None
    initial: bool
    id: str
    files: list[ShownFile]
    head: NotRequired[str]
    reviewed: NotRequired[bool]
    version: NotRequired[str]


class Comparison(Counts):
    version: str
    head: NotRequired[str]
    model: NotRequired[ViewerModel]


@dataclass(frozen=True, slots=True)
class ShowUseCase:
    store: StoryStore

    def Execute(self, request: ShowRequest) -> Result[SliceDetails]:
        # Compare the same saved reference and scope the viewer uses.
        try:
            ref, reviewed = saved_slice(self.store, request.item)
            if ref["tip"] and request.scope != "saved":
                return Failure("Pinned commits have no live index.")
            current: Comparison | Unavailable = (
                pinned(ref, {}) if ref["tip"] else scan(ref, detail=True, scope=request.scope)
            )
            if current["state"] == "unavailable":
                return Failure(current["reason"])

            # Reveal hunks only for an exact match in the checked inventory.
            files = self._files(current, request.file)
        except (OSError, ReviewError, ValueError) as error:
            return Failure.from_error(error)

        if request.file is not None and not files:
            return Failure("Path not found in this comparison. Use a path from story show for the same scope.")

        # Only a complete saved comparison can grant a new review mark.
        result = SliceDetails(
            project=ref["project"], branch=ref["branch"], baseline=ref["baseline"], tip=ref["tip"],
            initial=ref["initial"], state=current["state"], scope=current["scope"], count=current["count"],
            added=current["added"], removed=current["removed"], staged=current["staged"],
            untracked=current["untracked"], indexOnly=current["indexOnly"], blocked=current["blocked"],
            skipped=current["skipped"], id=request.item, files=files,
        )
        if not ref["tip"]:
            result["head"] = current["head"]
        if request.scope != "saved":
            return Success(result)

        result["reviewed"] = not current["skipped"] and reviewed == current["version"]
        if current["state"] == "changed" and not current["skipped"] and request.file is None:
            result["version"] = current["version"]
        return Success(result)

    def _files(self, current: Comparison, path: str | None) -> list[ShownFile]:
        files: list[ShownFile] = []
        if "model" not in current:
            return files
        for file in current["model"]["diff"]:
            if path is not None and file["path"] != path:
                continue
            entry = self._summary(file)
            if path is not None and "edits" in file:
                entry["hunks"] = self._hunks(file)
            files.append(entry)
        return files

    def _summary(self, file: ViewerFile) -> ShownFile:
        entry = ShownFile(path=file["path"], kind=file["kind"], added=file["added"], removed=file["removed"])
        if "target" in file:
            entry["target"] = file["target"]
        if "note" in file:
            entry["note"] = file["note"]
        if "blocked" in file:
            entry["blocked"] = file["blocked"]
        if "mode" in file:
            entry["mode"] = file["mode"]
        if "view" in file:
            entry["view"] = file["view"]
        if "gitlink" in file:
            entry["gitlink"] = file["gitlink"]
        if "noNewline" in file:
            entry["noNewline"] = file["noNewline"]
        return entry

    def _hunks(self, file: ViewerFile) -> list[Hunk]:
        hunks: list[Hunk] = []
        for before, after, removed, added in file["edits"]:
            # The viewer packs line coordinates and text into the same JSON array.
            if not isinstance(before, int) or not isinstance(after, int) or not isinstance(added, list):
                raise ReviewError("Unexpected Git hunk.")
            if isinstance(removed, int):
                removed = file["base"][before-1:before-1+removed]
            hunks.append(Hunk(before=before, after=after, removed=removed, added=added))
        return hunks
