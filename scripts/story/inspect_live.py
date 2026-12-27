from dataclasses import dataclass

from contracts import Failure, Result, Success
from live_git import scan
from local_git import ReviewError
from stories import Registration, StoryStore


class LiveStatus(Registration):
    title: str
    label: str
    worktree: str
    branch: str
    baseline: str
    initial: bool
    tip: str | None
    head: str
    state: str
    count: int
    blocked: int


@dataclass(frozen=True, slots=True)
class InspectLiveUseCase:
    store: StoryStore

    def Execute(self, request: Registration) -> Result[LiveStatus]:
        # Reuse the persisted names and baseline even if HEAD advanced.
        try:
            title, label, ref = self.store.registration(request["id"])
        except (OSError, ReviewError, ValueError) as error:
            return Failure.from_error(error)

        # A failed scan leaves the registration intact for retry.
        try:
            current = scan(ref)
            if current["state"] == "unavailable":
                raise ReviewError(current["reason"])
        except (OSError, ReviewError) as error:
            return Failure(f'Saved slice {request["id"]} is paused. {error}', error)

        status: LiveStatus = {
            **request, "title": title, "label": label, "worktree": ref["root"], "branch": ref["branch"],
            "baseline": ref["baseline"], "initial": ref["initial"], "tip": ref["tip"],
            "head": current["head"], "state": current["state"], "count": current["count"], "blocked": current["blocked"],
        }
        return Success(status)
