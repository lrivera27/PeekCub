"""Build the portable Python application with the standard library."""
from pathlib import Path
import argparse
import sys
import zipfile
from typing import Final

sys.dont_write_bytecode = True
HERE: Final = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from app_updates import Build, source_build
from updates.archive import package
from viewer import local_file


def build(path: Path) -> Build:
    version = source_build(HERE.parent)
    package(path, local_file, version)
    return version


def windows(folder: Path) -> Build:
    """Use the windowed Python archive association for an Explorer double-click."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    app = folder / "PeekCub.pyzw"
    version = build(app)
    with zipfile.ZipFile(folder / "PeekCub-Windows.zip", "w") as release:
        release.writestr(zipfile.ZipInfo(app.name), app.read_bytes())
    return version


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--windows", action="store_true", help="Build the Windows release in a folder")
    parser.add_argument("output", type=Path, help="Output Python archive or release folder with --windows")
    args = parser.parse_args()
    version = windows(args.output) if args.windows else build(args.output)
    if version is None and sys.stderr:
        print("Built without a Git revision. Use Updates > Check now to identify this copy. "
              "Build from the official PeekCub checkout for automatic checks.", file=sys.stderr)


if __name__ == "__main__":
    main()
