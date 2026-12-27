from dataclasses import dataclass

from contracts import Failure, Result, Success
from live_git import pinned, scan
from local_git import ReviewError
from stories import StoryStore, require_review
from .saved_slice import saved_slice


@dataclass(frozen=True, slots=True)
class ReviewRequest:
    item: str
    version: str


@dataclass(frozen=True, slots=True)
class ReviewUseCase:
    store: StoryStore

    def Execute(self, request: ReviewRequest) -> Result[None]:
        # Recompute the fingerprint to detect same-size edits and index changes.
        try:
            ref, _ = saved_slice(self.store, request.item)
            current = pinned(ref, {}, known=request.version) if ref["tip"] else scan(ref, verify=True)
            require_review(current, request.version)

            # Reject a concurrent comparison edit at the point of writing.
            self.store.edit("review", request.item, request.version, reviewed_source=ref)
        except (ReviewError, OSError, ValueError) as error:
            return Failure.from_error(error)

        return Success(None)
