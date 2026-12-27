from dataclasses import dataclass

from contracts import Failure, Result, Success
from .open_files import FileSelection, OpenFilesRequest, OpenFilesUseCase
from .resolve_target import ResolveTargetUseCase, Target


@dataclass(frozen=True, slots=True)
class FilesRequest:
    target: Target
    selection: FileSelection


@dataclass(frozen=True, slots=True)
class FilesOrchestrator:
    resolve_target: ResolveTargetUseCase
    open_files: OpenFilesUseCase

    def Orchestrate(self, request: FilesRequest) -> Result[dict[str, object] | None]:
        # Find the registered worktree or Story before accessing the filesystem.
        resolved = self.resolve_target.Execute(request.target)
        if isinstance(resolved, Failure):
            return resolved

        if resolved.value is None:
            return Success(None)

        selection = OpenFilesRequest(resolved.value, request.selection)
        # Read only the requested inventory or source page.
        return self.open_files.Execute(selection)
