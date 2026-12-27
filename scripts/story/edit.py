from dataclasses import dataclass

from contracts import Failure, Result, Success
from local_git import ReviewError
from stories import StoryStore
from .saved_slice import saved_slice


@dataclass(frozen=True, slots=True)
class EditRequest:
    item: str
    label: str | None
    position: int | None
    base: str | None
    commit: str | None
    first_parent: bool


@dataclass(frozen=True, slots=True)
class EditUseCase:
    store: StoryStore

    def Execute(self, request: EditRequest) -> Result[None]:
        # Preserve omitted fields, including the original comparison on a label-only edit.
        try:
            value = self._changes(request)
            if not value:
                return Failure("Choose --base, --first-parent, --commit, --label or --position.")

            # Apply all requested edits in one transaction.
            self.store.edit("edit-slice", request.item, value)
        except (ReviewError, OSError, ValueError) as error:
            return Failure.from_error(error)

        return Success(None)

    def _changes(self, request: EditRequest) -> dict[str, object]:
        value: dict[str, object] = {}
        if request.label is not None:
            value["title"] = request.label
        if request.position is not None:
            value["position"] = request.position
        if request.base is None and request.commit is None and not request.first_parent:
            return value

        ref, _ = saved_slice(self.store, request.item)
        if not ref["tip"] and (request.commit is not None or request.first_parent):
            raise ReviewError("A live slice follows its worktree. Use --base or add a separate pinned commit.")

        # A root has no starting commit to reuse. Follow the new tip's first parent.
        base = request.base
        if base is None and not request.first_parent and not ref["initial"]:
            base = ref["baseline"]
        value["comparison"] = dict(base=base, commit=ref["tip"] if request.commit is None else request.commit,
                                   original=[ref["baseline"], ref["tip"]])
        return value
