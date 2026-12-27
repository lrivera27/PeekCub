from dataclasses import dataclass

from contracts import Failure, Result
from .inspect_live import InspectLiveUseCase, LiveStatus
from .register import RegisterRequest, RegisterUseCase


@dataclass(frozen=True, slots=True)
class WatchOrchestrator:
    register: RegisterUseCase
    inspect_live: InspectLiveUseCase

    def Orchestrate(self, request: RegisterRequest) -> Result[LiveStatus]:
        # Save or resume tracking before the first edit.
        registered = self.register.Execute(request)
        if isinstance(registered, Failure):
            return registered

        # Check the saved comparison, including edits made before this retry.
        return self.inspect_live.Execute(registered.value)
