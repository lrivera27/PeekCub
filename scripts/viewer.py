"""Bundle the local worktree viewer and pin the inline script digest."""
import base64
import hashlib
from pathlib import Path


def render():
    assets = Path(__file__).resolve().parents[1] / "assets"

    def bundle(*names):
        return "\n".join((assets / name).read_text(encoding="utf-8") for name in names)
    logo = "data:image/svg+xml;base64," + base64.b64encode((assets / "cub.svg").read_bytes()).decode()
    html = bundle("dashboard.html")
    css = bundle("dashboard.css", "repositories.css", "diff.css", "stories.css")
    js = bundle("ui.js", "diff_model.js", "paint.js", "file_tree.js", "diff.js", "repositories.js", "updates.js", "stories.js", "dashboard.js")
    digest = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    return (html.replace("__LOGO__", logo).replace("__HASH__", digest)
            .replace("__CSS__", css).replace("__JS__", js)).encode()
