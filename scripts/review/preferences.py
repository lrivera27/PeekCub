"""Persist only display settings and the update preference."""
import json
from pathlib import Path
import tempfile
from threading import Lock
from typing import Final

CHOICES: Final = {
    "sort": ("newest", "oldest", "commit", "branch"),
    "landing": ("repos", "stories"),
    "startup": ("recent", "stories"),
    "layout": ("split", "inline"),
    "theme": ("dark", "light"),
    "wrap": ("on", "off"),
    "updates": ("on", "off"),
}


class Preferences:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.lock = Lock()
        self.values: dict[str, str | bool] = dict(sort="newest", hideClean=False)
        if path is None:
            return
        try:
            with path.open("rb") as stream:
                saved: object = json.loads(stream.read(1024))
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict):
            return
        # Retire the combined list without dropping the user's other choices.
        if saved.get("landing") == "all":
            self.values["landing"] = "repos"
        for name, options in CHOICES.items():
            if saved.get(name) in options:
                self.values[name] = saved[name]
        if isinstance(saved.get("hideClean"), bool):
            self.values["hideClean"] = saved["hideClean"]

    def update(self, field: str, value: str) -> bool:
        if field == "hideClean" and value in ("0", "1"):
            setting: str | bool = value == "1"
        elif value in CHOICES.get(field, ()):
            setting = value
        else:
            return False
        with self.lock:
            self.values = {**self.values, field: setting}
            if self.path is None:
                return True
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                temp = Path(stream.name)
            try:
                temp.write_text(json.dumps(self.values), encoding="utf8")
                temp.replace(self.path)
            finally:
                temp.unlink(missing_ok=True)
        return True
