"""Bundle the local worktree viewer and pin the inline script digest."""
import base64
import hashlib
import json
from pathlib import Path
import re
from typing import Callable, Final, Literal, TypeAlias, TypedDict


Reader: TypeAlias = Callable[[str], bytes]
FLAT: Final = r"[a-z][a-z0-9_]{0,63}"
MODULE: Final = rf"(?:(?:story|startup|review|updates)/(?:{FLAT}/)*(?:{FLAT}|__init__)|{FLAT})"
EXCLUDED: Final = {"tests", "docs", "benchmarks", "vendor", "libraries", "lint_rules", "lint", "server"}


class Recipe(TypedDict):
    format: int
    python: list[str]
    css: list[str]
    js: list[str]


def local_file(name: str) -> bytes:
    return (Path(__file__).resolve().parents[1] / name).read_bytes()


def _names(value: object, pattern: str) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= 128:
        raise ValueError("Invalid PeekCub file list")
    names: list[str] = []
    for name in value:
        if not isinstance(name, str) or not re.fullmatch(pattern, name) or name in names:
            raise ValueError("Invalid PeekCub file list")
        if EXCLUDED.intersection(name.split("/")) or name.split("/")[-1].startswith(("test_", "benchmark_")):
            raise ValueError("Unexpected developer file")
        names.append(name)
    return names


def manifest(read: Reader) -> Recipe:
    recipe: object = json.loads(read("assets/bundle.json"))
    if not isinstance(recipe, dict) or type(recipe.get("format")) is not int or recipe.get("format") not in (1, 2):
        raise ValueError("Unsupported PeekCub package format")
    # Historical snapshots use flat module names when identifying unstamped copies.
    version: int = recipe["format"]
    modules = _names(recipe["python"], FLAT if version == 1 else MODULE)
    for name in modules:
        parent, _, _ = name.rpartition("/")
        while parent:
            if parent + "/__init__" not in modules:
                raise ValueError("Missing PeekCub package initializer")
            parent = parent.rpartition("/")[0]
    return Recipe(format=version, python=modules, css=_names(recipe["css"], FLAT), js=_names(recipe["js"], FLAT))


def render(read: Reader = local_file, recipe: Recipe | None = None) -> bytes:
    recipe = recipe or manifest(read)

    def asset(name: str) -> str:
        return read("assets/" + name).decode("utf8").replace("\r\n", "\n")

    def bundle(kind: Literal["css", "js"]) -> str:
        return "\n".join(asset(name + "." + kind) for name in recipe[kind])

    logo = "data:image/png;base64," + base64.b64encode(read("assets/cub.png")).decode()
    html = asset("dashboard.html")
    css, js = bundle("css"), bundle("js")
    digest = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    return (html.replace("__LOGO__", logo).replace("__HASH__", digest)
            .replace("__CSS__", css).replace("__JS__", js)).encode()
