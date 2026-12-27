"""Resolve opaque handles against this session's registered worktrees and Stories."""
from dataclasses import dataclass

from contracts import Failure, Result, Success
from local_git import ReviewError
from stories import StoryStore
from worktrees import Record, Worktrees


@dataclass(frozen=True, slots=True)
class Target:
    collection: str
    key: str


@dataclass(frozen=True, slots=True)
class ResolveTargetUseCase:
    trees: Worktrees
    stories: StoryStore

    def Execute(self, request: Target) -> Result[Record | None]:
        # Only resolve handles supplied by an authenticated inventory.
        if request.collection == "worktrees":
            return Success(self.trees.get(request.key))

        # A saved Story can outlive discovery of its checkout.
        try:
            item = self.stories.get(request.key)
        except ReviewError as error:
            return Failure.from_error(error)
        except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
            return Failure("Cannot read this checkout. Retrying…", error)
        if item is None:
            return Success(None)

        # A damaged Story must never accidentally grant access to live files.
        record, _ = item
        if not isinstance(record, dict) or "tip" not in record:
            return Failure("Cannot read this checkout. Retrying…", ValueError("Invalid Story source."))
        return Success(record)
