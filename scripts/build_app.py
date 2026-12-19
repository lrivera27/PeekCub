"""Build the portable Python application with the standard library."""
from pathlib import Path
import argparse
import sys
import zipfile

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from app_updates import source_build
from viewer import render


def build(path):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        def write(name, data):
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data, compresslevel=9)
        write("__main__.py", (HERE / "server.py").read_bytes())
        write("_peekcub_version.py", ("BUILD = " + repr(source_build(HERE.parent)) + "\n").encode())
        for name in ("app_updates", "dashboard", "worktrees", "live_git", "diff_data", "local_git", "local_watch", "snapshot"):
            write(name + ".py", (HERE / (name + ".py")).read_bytes())
        write("viewer.html", b"<!doctype html>\n" + render())


def windows(folder):
    """Publish a portable ZIP plus its double-click launcher and Python app."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    source = HERE.parent / "portable"
    app = folder / "PeekCub.pyz"
    launcher = folder / "PeekCub Worktrees.cmd"
    build(app)
    launcher.write_bytes((source / launcher.name).read_bytes())
    with zipfile.ZipFile(folder / "PeekCub-Windows.zip", "w") as package:
        for file in (app, launcher, source / "Readme.txt"):
            info = zipfile.ZipInfo(file.name)
            info.compress_type = zipfile.ZIP_STORED if file == app else zipfile.ZIP_DEFLATED
            package.writestr(info, file.read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--windows", action="store_true", help="Build the Windows release in a folder")
    parser.add_argument("output", type=Path, help="Output .pyz file or release folder with --windows")
    args = parser.parse_args()
    if args.windows:
        windows(args.output)
    else:
        build(args.output)
