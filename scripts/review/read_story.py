"""Keep foreground Story reads independent of background counts."""
from dataclasses import dataclass
from threading import BoundedSemaphore

from contracts import Failure, Result, Success
from local_git import ReviewError
from stories import StoryReader, StorySummaries


@dataclass(frozen=True, slots=True)
class StoryView:
    key: str
    detail: bool
    force: bool
    known: str | None
    scope: str
    partial: bool


@dataclass(frozen=True, slots=True)
class ReadStoryUseCase:
    reader: StoryReader
    summaries: StorySummaries
    readers: BoundedSemaphore
    foreground: BoundedSemaphore

    def Execute(self, request: StoryView) -> Result[dict[str, object] | None]:
        # The foreground reader has its own lane, while visible rows share a pool.
        try:
            if request.detail:
                with self.foreground:
                    return Success(self.reader.view(request.key, request.known, request.force, request.scope,
                                                    partial=request.partial))
            with self.readers:
                return Success(self.summaries.read(request.key, request.force))
        except ReviewError as error:
            return Failure.from_error(error)
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return Failure("Restore the original repository to resume this slice.")
