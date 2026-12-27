from dataclasses import dataclass
from pathlib import Path

from contracts import Failure, Result, Success
from local_git import ReviewError
from stories import Registration, StoryStore, checkout_at


@dataclass(frozen=True, slots=True)
class RegisterRequest:
    worktree: Path
    title: str
    label: str | None
    commit: str | None
    base: str | None


@dataclass(frozen=True, slots=True)
class RegisterUseCase:
    store: StoryStore

    def Execute(self, request: RegisterRequest) -> Result[Registration]:
        # Resolve a nested CLI path before asking the store to match existing comparisons.
        try:
            checkout = checkout_at(request.worktree)
            registration: Registration = self.store.add(
                checkout, title=request.title, name=request.label, commit=request.commit, base=request.base,
            )
        except (OSError, ReviewError, ValueError) as error:
            return Failure.from_error(error)

        return Success(registration)
