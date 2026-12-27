from dataclasses import dataclass
from pathlib import Path

from contracts import Failure, Result
from install_update import ArchiveId
from updates.prepare_release import PrepareReleaseUseCase, ReleaseRequest
from updates.publish import (
    AdvanceCheckoutRequest, AdvanceCheckoutUseCase, ReplacePortableRequest, ReplacePortableUseCase, Rollback,
)


@dataclass(frozen=True, slots=True)
class InstallRequest:
    release: ReleaseRequest
    entry: Path
    identity: ArchiveId | None
    restart: bool


@dataclass(frozen=True, slots=True)
class InstallUpdateOrchestrator:
    prepare_release: PrepareReleaseUseCase
    advance_checkout: AdvanceCheckoutUseCase
    replace_portable: ReplacePortableUseCase

    def Orchestrate(self, request: InstallRequest) -> Result[Rollback | None]:
        # Verify the selected release before either installation path
        candidate = self.prepare_release.Execute(request.release)

        if isinstance(candidate, Failure):
            return candidate

        if request.identity is None:
            checkout = AdvanceCheckoutRequest(request.entry, request.release)

            # Advance the verified source checkout
            return self.advance_checkout.Execute(checkout)

        portable = ReplacePortableRequest(
            request.entry, request.identity, candidate.value, request.restart, request.release.cancelled,
        )

        # Replace the portable archive and retain any rollback data
        return self.replace_portable.Execute(portable)
