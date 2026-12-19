"""Bundle the local worktree viewer and pin the inline script digest."""
import base64
import hashlib
import json
from pathlib import Path
import re


def local_file(name):
    return (Path(__file__).resolve().parents[1] / name).read_bytes()


def manifest(read):
    recipe = json.loads(read("assets/bundle.json"))
    if recipe.get("format") != 1:
        raise ValueError("Unsupported PeekCub package format")
    for key in ("python", "css", "js"):
        names = recipe[key]
        if (not isinstance(names, list) or not 1 <= len(names) <= 128
                or not all(isinstance(name, str) and re.fullmatch("[a-z][a-z0-9_]{0,63}", name) for name in names)
                or len(names) != len(set(names))):
            raise ValueError("Invalid PeekCub file list")
    return recipe


def render(read=local_file, recipe=None):
    recipe = recipe or manifest(read)

    def asset(name):
        return read("assets/" + name).decode("utf8").replace("\r\n", "\n")

    def bundle(kind):
        return "\n".join(asset(name + "." + kind) for name in recipe[kind])

    logo = "data:image/svg+xml;base64," + base64.b64encode(asset("cub.svg").encode("utf8")).decode()
    html = asset("dashboard.html")
    css, js = bundle("css"), bundle("js")
    digest = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    return (html.replace("__LOGO__", logo).replace("__HASH__", digest)
            .replace("__CSS__", css).replace("__JS__", js)).encode()
