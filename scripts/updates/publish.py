from dataclasses import dataclass
from pathlib import Path
from threading import Event

from app_updates import InstallError
from contracts import Failure, Result, Success
from install_update import ArchiveId, _advance_source, _replace_archive
from updates.prepare_release import ReleaseRequest


@dataclass(frozen=True, slots=True)
class AdvanceCheckoutRequest:
    entry: Path
    release: ReleaseRequest


class AdvanceCheckoutUseCase:
    def Execute(self, request: AdvanceCheckoutRequest) -> Result[None]:
        release = request.release
        # Fast-forward only if the original checkout is still clean
        try:
            _advance_source(request.entry.parent.parent, release.directory, release.current,
                            release.latest, release.cancelled)
        except InstallError as error:
            return Failure.from_error(error)
        return Success(None)


@dataclass(frozen=True, slots=True)
class ReplacePortableRequest:
    entry: Path
    identity: ArchiveId
    candidate: Path
    restart: bool
    cancelled: Event


@dataclass(frozen=True, slots=True)
class Rollback:
    previous: bytes
    installed: ArchiveId


class ReplacePortableUseCase:
    def Execute(self, request: ReplacePortableRequest) -> Result[Rollback | None]:
        # Save the previous app only for a live window handoff
        previous = request.entry.read_bytes() if request.restart else None
        data = request.candidate.read_bytes()

        # Replace the verified file on its original volume
        try:
            installed = _replace_archive(request.entry, data, request.identity, request.cancelled)
        except InstallError as error:
            return Failure.from_error(error)

        if previous is None:
            return Success(None)
        return Success(Rollback(previous, installed))
