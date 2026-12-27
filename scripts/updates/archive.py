"""Create a verified portable app from local files or a Git snapshot."""
import ast
from importlib.util import resolve_name
from pathlib import Path
import sys
from typing import BinaryIO, Iterator
import zipfile

from app_updates import Build
from viewer import Reader, manifest, render


def _imports(name: str, files: dict[str, bytes]) -> Iterator[str]:
    parent = name.rpartition("/")[0].replace("/", ".")
    for node in ast.walk(ast.parse(files[name], filename=name)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        if not isinstance(node, ast.ImportFrom):
            continue
        module = resolve_name("." * node.level + (node.module or ""), parent)
        yield module
        for alias in node.names:
            child = module + "." + alias.name
            path = child.replace(".", "/")
            if path in files or path + "/__init__" in files:
                yield child


def _production(read: Reader, modules: list[str]) -> dict[str, bytes]:
    # Inspect candidate code as data. Missing imports must fail before replacing a working app.
    files = {"__main__": read("scripts/server.py")}
    files.update((name, read("scripts/" + name + ".py")) for name in modules)
    pending = ["__main__"]
    reached: set[str] = set()
    while pending:
        name = pending.pop()
        if name in reached:
            continue
        if name not in files:
            raise ValueError(f"Missing PeekCub module {name}")
        reached.add(name)
        parent = name.rpartition("/")[0]
        while parent:
            pending.append(parent + "/__init__")
            parent = parent.rpartition("/")[0]
        for dependency in _imports(name, files):
            if dependency.partition(".")[0] in sys.stdlib_module_names or dependency == "_peekcub_version":
                continue
            module = dependency.replace(".", "/")
            pending.append(module + "/__init__" if module + "/__init__" in files else module)

    if reached != files.keys():
        raise ValueError("Unreferenced PeekCub modules")
    return files


def package(path: Path | BinaryIO, read: Reader, version: Build) -> None:
    """Both local builds and updates use this packer. Treat incoming files as data."""
    recipe = manifest(read)
    packer = "build_app" if recipe["format"] == 1 else "updates/archive"
    if not {"app_updates", "install_update", packer, "viewer", "dashboard"} <= set(recipe["python"]):
        raise ValueError("Missing PeekCub modules")
    files = _production(read, recipe["python"])
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        def write(name: str, data: bytes) -> None:
            # Existing Windows checkouts can still contain mixed line endings.
            data = data.replace(b"\r\n", b"\n")
            if name.endswith(".py"):
                compile(data, name, "exec", dont_inherit=True)
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data, compresslevel=9)
        write("__main__.py", files["__main__"])
        write("_peekcub_version.py", ("BUILD = " + repr(version) + "\n").encode())
        write("peekcub/SKILL.md", read("peekcub/SKILL.md"))
        for name in recipe["python"]:
            write(name + ".py", files[name])
        write("viewer.html", b"<!doctype html>\n" + render(read, recipe))
