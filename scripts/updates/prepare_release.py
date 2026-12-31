from dataclasses import dataclass
from pathlib import Path
from threading import Event

from app_updates import InstallError
from contracts import Failure, Result, Success
from install_update import _candidate, _fetch_release


@dataclass(frozen=True, slots=True)
class ReleaseRequest:
    directory: Path
    current: str
    latest: str
    cancelled: Event
    history: Path | None


class PrepareReleaseUseCase:
    def Execute(self, request: ReleaseRequest) -> Result[Path]:
        # Fetch the selected descendant into the private repository
        try:
            _fetch_release(request.directory, request.current, request.latest, request.cancelled, request.history)

            # Validate the new app while the running copy is still intact
            candidate = request.directory / "PeekCub.pyzw"
            _candidate(request.directory, request.latest, candidate)
        except InstallError as error:
            return Failure.from_error(error)

        if request.cancelled.is_set():
            return Failure("Update cancelled.")
        return Success(candidate)
