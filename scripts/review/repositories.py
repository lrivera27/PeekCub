"""Discover a native folder selection and save only the repositories chosen from its preview."""
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import repeat
import os
from pathlib import Path
import secrets
from threading import Event
from typing import Final, TypedDict

from contracts import Failure, Result, Success
from live_git import Checkout, Identity, LiveRepo
from local_git import ReviewError, local_directory
from worktrees import RepositoryRow, Worktrees, catalog_checkout, children, project_id, repository_row


# Bound accidental drive-wide selections. Only inspect projects and one level of grouping folders.
MAX_FOLDERS: Final = 4096
VALIDATION_WORKERS: Final = 3


@dataclass(frozen=True, slots=True)
class Candidate:
    checkout: Checkout
    identity: Identity


@dataclass(frozen=True, slots=True)
class Preview:
    ticket: str
    candidates: dict[str, Candidate]


class FolderListing(TypedDict):
    ticket: str
    folder: str
    repositories: list[RepositoryRow]
    saved: list[str]
    truncated: bool


class AddedRepositories(TypedDict):
    added: list[RepositoryRow]
    skipped: list[str]


@dataclass(frozen=True, slots=True)
class AddRepositoriesRequest:
    choices: list[Candidate]
    stopping: Event


@dataclass(frozen=True, slots=True)
class CheckedRepositories:
    valid: list[Checkout]
    skipped: list[str]


@dataclass(frozen=True, slots=True)
class AddRepositoriesUseCase:
    trees: Worktrees

    def Execute(self, request: AddRepositoriesRequest) -> Result[AddedRepositories]:
        # Validate outside the catalog lock so a busy project cannot hold up navigation.
        checked = self._check_choices(request)
        if request.stopping.is_set():
            return Failure("Session stopped before repositories could be saved.")
        if not checked.valid:
            return Failure("The selected repositories are unavailable or have changed. Choose the folder again.")

        # Publish all valid roots in one transaction and report skipped folders in selection order.
        try:
            added = self.trees.remember(checked.valid)
        except ReviewError as error:
            return Failure.from_error(error)
        return Success(AddedRepositories(added=added, skipped=checked.skipped))

    def _check_choices(self, request: AddRepositoriesRequest) -> CheckedRepositories:
        with ThreadPoolExecutor(max_workers=VALIDATION_WORKERS) as workers:
            checked = list(workers.map(self._validate, request.choices, repeat(request.stopping)))
        valid = [item for item in checked if item is not None]
        skipped = [str(choice.checkout.root) for choice, item in zip(request.choices, checked) if item is None]
        return CheckedRepositories(valid, skipped)

    def _validate(self, candidate: Candidate, stopping: Event) -> Checkout | None:
        if stopping.is_set():
            return None
        try:
            checkout = catalog_checkout(candidate.checkout.root)
            if checkout != candidate.checkout or checkout.identity() != candidate.identity:
                return None
            LiveRepo(checkout).read("rev-parse", "--show-toplevel")
            return checkout
        except (OSError, ValueError, ReviewError):
            return None


class RepositoryPicker:
    """Only the latest native choice can authorize new folders. Browser requests carry IDs."""

    def __init__(self, trees: Worktrees, add_repositories: AddRepositoriesUseCase) -> None:
        self.trees = trees
        self.add_repositories = add_repositories
        self.preview: Preview | None = None

    def open(self, folder: Path) -> RepositoryRow | FolderListing:
        self.preview = None
        local_directory(folder)
        if os.path.lexists(folder / ".git"):
            return self.trees.include(folder)

        candidates: dict[str, Candidate] = {}
        truncated = False
        for index, root in enumerate(self._folders(folder)):
            if index >= MAX_FOLDERS:
                truncated = True
                break
            if not os.path.lexists(root / ".git"):
                continue
            try:
                checkout = catalog_checkout(root)
                group = project_id(checkout.common)
                if group not in candidates or root == checkout.common.parent:
                    candidates[group] = Candidate(checkout, checkout.identity())
            except (OSError, ValueError, ReviewError):
                continue
        if not candidates and truncated:
            raise ReviewError("Too many folders to search. Choose a more specific folder.")
        if not candidates:
            raise ReviewError("No Git repositories found. Choose a checkout or a folder containing repositories.")

        saved = self.trees.store.read()
        ticket = secrets.token_hex(16)
        self.preview = Preview(ticket, candidates)
        return FolderListing(ticket=ticket, folder=str(folder), truncated=truncated,
                             repositories=[repository_row(item.checkout.common) for item in candidates.values()],
                             saved=[key for key in candidates if key in saved])

    def _folders(self, folder: Path) -> Iterator[Path]:
        # Inspect direct children first. Never walk through a checkout, a link or Git internals.
        parents: list[Path] = []
        for child in children(folder):
            if child.name.casefold() == ".git":
                continue
            yield child
            if not os.path.lexists(child / ".git"):
                parents.append(child)
        for parent in parents:
            yield from children(parent)

    def add(self, ticket: object, groups: list[str], stopping: Event) -> AddedRepositories:
        preview = self.preview
        if not preview or ticket != preview.ticket or not all(key in preview.candidates for key in groups):
            raise ReviewError("This selection has expired. Choose the folder again.")
        request = AddRepositoriesRequest([preview.candidates[key] for key in groups], stopping)
        # Revalidate exactly the roots displayed in this session’s preview.
        result = self.add_repositories.Execute(request)
        if isinstance(result, Failure):
            raise ReviewError(result.reason)
        self.preview = None
        return result.value
