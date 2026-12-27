"""Portable, read-only Git worktree viewer. Python standard library plus local Git."""
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
if not getattr(__loader__, "archive", None):
    sys.path.insert(0, str(Path(__file__).resolve().parent))


def main() -> int:
    if sys.version_info < (3, 11):
        sys.exit("PeekCub needs Python 3.11 or newer.")
    config = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CONFIG_HOME")
    directory = Path(config) if config and Path(config).is_absolute() else Path.home() / ".config"
    settings = directory / "PeekCub"
    if sys.argv[1:2] == ["story"]:
        from story.command import StoryCommand

        # Use the same local store without starting a browser or update worker
        return StoryCommand.create(settings / "stories.sqlite3").run(sys.argv[2:])

    from startup.command import ViewerCommand

    entry = Path(getattr(__loader__, "archive", None) or __file__)
    # Start the local viewer with the selected entry for optional updates
    return ViewerCommand(entry, settings / "preferences.json").run(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
