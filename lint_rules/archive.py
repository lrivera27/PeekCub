"""Check zipapp membership against production imports, without extraction or execution."""
import ast
from io import BytesIO
from pathlib import Path
import stat
from typing import Final, Iterator
from zipfile import ZipFile, ZipInfo

from .source import Finding, imported_names, read


APP_FILES: Final = {"__main__.py", "_peekcub_version.py", "peekcub/SKILL.md", "viewer.html"}
MAX_APP_BYTES: Final = 16 * 1024 * 1024


def _dependencies(root: Path, path: Path) -> Iterator[Path]:
    source = read(path)
    if isinstance(source, Finding):
        raise ValueError(f"Cannot determine the application's imports from {path}: {source.message}")
    package = source.module if path.name == "__init__.py" else source.module.rpartition(".")[0]
    for _, symbol in imported_names(ast.walk(source.tree), package):
        # Each parent package and any actual module in a from-import is required
        while symbol:
            base = root.joinpath(*symbol.split("."))
            file = base / "__init__.py" if base.is_dir() else base.with_suffix(".py")
            if file.is_file() and file.resolve() == file:
                yield file
            symbol = symbol.rpartition(".")[0]


def _current_modules(root: Path) -> set[str]:
    root = root / "scripts"
    launcher = root / "server.py"
    pending = {launcher}
    selected: set[Path] = set()
    while pending:
        file = pending.pop()
        selected.add(file)
        pending.update(dep for dep in _dependencies(root, file) if dep not in selected)
    selected.remove(launcher)
    return {path.relative_to(root).as_posix() for path in selected}


def _regular(member: ZipInfo) -> bool:
    kind = stat.S_IFMT(member.external_attr >> 16)
    encrypted = bool(member.flag_bits & 1)
    return kind in (0, stat.S_IFREG) and not encrypted and (
        member.file_size > 0 or member.orig_filename.endswith("/__init__.py"))


def archive_findings(root: Path, path: Path) -> Iterator[Finding]:
    with ZipFile(path) as archive:
        if path.suffix.lower() != ".zip":
            yield from _application(root, archive)
            return

        entries = archive.infolist()
        if len(entries) != 1 or entries[0].orig_filename != "PeekCub.pyzw" or not _regular(entries[0]):
            yield Finding(1, "PY-02", "Windows ZIP must contain only a regular PeekCub.pyzw.")
            return
        if entries[0].file_size > MAX_APP_BYTES:
            yield Finding(1, "PY-02", "The portable app exceeds 16 MiB.")
            return
        with ZipFile(BytesIO(archive.read(entries[0]))) as app:
            yield from _application(root, app)


def _application(root: Path, archive: ZipFile) -> Iterator[Finding]:
    entries = archive.infolist()
    if sum(member.file_size for member in entries) > MAX_APP_BYTES:
        yield Finding(1, "PY-02", "The uncompressed application exceeds 16 MiB.")
        return

    required = APP_FILES | _current_modules(root)
    seen: set[str] = set()
    for member in entries:
        name = member.orig_filename
        if name in seen or not _regular(member) or name not in required:
            yield Finding(1, "PY-02", f"Unexpected, duplicate, empty or unsafe archive file {name!r}.")
        seen.add(name)

    missing = sorted(required - seen)
    if missing:
        yield Finding(1, "PY-02", "Missing required archive files: " + ", ".join(missing))
