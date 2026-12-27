"""Select the Python files in a scan, including changes since HEAD."""
import os
from pathlib import Path
import subprocess
import sys
from typing import Final, Iterator

from .source import Source


SKIP: Final = {".git", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "benchmarks"}
PYTHON: Final = {".py", ".pyw"}


def _raise(error: OSError) -> None:
    raise error


def local_imports(source: Source) -> Iterator[Path]:
    # Outside the project, follow named imports only. Unrelated neighbors may be private
    base = source.path.parent
    while base.parent != base and (base / "__init__.py").is_file():
        base = base.parent
    for symbol in source.imports.values():
        parts = symbol.split(".")
        if parts[0] in sys.stdlib_module_names:
            continue
        for prefix in (parts, parts[:-1]):
            if not prefix or not all(p.isidentifier() for p in prefix):
                continue
            module = base.joinpath(*prefix)
            path = module / "__init__.py" if module.is_dir() else module.with_suffix(".py")
            if path.is_file() and path.resolve() == path:
                yield path
                break


def _sources(path: Path) -> Iterator[Path]:
    if path.is_file() and path.suffix in PYTHON:
        yield path
        return
    if not path.is_dir():
        return
    for base, folders, files in os.walk(path, onerror=_raise):
        folders[:] = [f for f in folders if f not in SKIP]
        for filename in files:
            file = Path(base) / filename
            if file.suffix in PYTHON and not file.is_symlink():
                yield file


def _git(root: Path, *args: str) -> set[Path]:
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args], cwd=root, env=env,
        capture_output=True, encoding="utf-8", timeout=30,
    )
    if result.returncode:
        raise ValueError(f"Cannot list changed files in {root}. Check the Git worktree and HEAD.")
    return {root / path for path in result.stdout.split("\0") if path}


def select(root: Path, paths: list[Path], changed: bool) -> set[Path]:
    selected: set[Path] = set()
    for path in paths or [root]:
        resolved = path.resolve(strict=True)
        matches = set(_sources(resolved))
        if not matches:
            raise ValueError(f"No Python sources in {resolved}.")
        selected.update(matches)

    if not changed:
        return selected
    if any(not path.is_relative_to(root) for path in selected):
        raise ValueError("--changed can only inspect paths in the current checkout.")
    modified = _git(root, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "--diff-filter=ACMRT",
                    "-z", "HEAD", "--")
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    return selected.intersection(modified | untracked)
