"""Build the portable Python application with the standard library."""
from pathlib import Path
import argparse
import sys
import zipfile

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if not getattr(__loader__, "archive", None):
    sys.path.insert(0, str(HERE))

from app_updates import source_build
from viewer import local_file, manifest, render


def build(path):
    version = source_build(HERE.parent)
    package(path, local_file, version)
    return version


def package(path, read, version):
    """Both local builds and updates use this packer. Treat incoming files as data."""
    recipe = manifest(read)
    if not {"app_updates", "install_update", "build_app", "viewer", "dashboard"} <= set(recipe["python"]):
        raise ValueError("Missing PeekCub modules")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        def write(name, data):
            # Existing Windows checkouts can still contain mixed line endings.
            data = data.replace(b"\r\n", b"\n")
            if name.endswith(".py"):
                compile(data, name, "exec", dont_inherit=True)
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data, compresslevel=9)
        write("__main__.py", read("scripts/server.py"))
        write("_peekcub_version.py", ("BUILD = " + repr(version) + "\n").encode())
        write("peekcub/SKILL.md", read("peekcub/SKILL.md"))
        for name in recipe["python"]:
            write(name + ".py", read("scripts/" + name + ".py"))
        write("viewer.html", b"<!doctype html>\n" + render(read, recipe))


def windows(folder):
    """Use the windowed Python archive association for an Explorer double-click."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    source = HERE.parent / "portable"
    app = folder / "PeekCub.pyzw"
    version = build(app)
    with zipfile.ZipFile(folder / "PeekCub-Windows.zip", "w") as package:
        for file in (app, source / "Readme.txt"):
            info = zipfile.ZipInfo(file.name)
            info.compress_type = zipfile.ZIP_STORED if file == app else zipfile.ZIP_DEFLATED
            package.writestr(info, file.read_bytes())
    return version


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--windows", action="store_true", help="Build the Windows release in a folder")
    parser.add_argument("output", type=Path, help="Output Python archive or release folder with --windows")
    args = parser.parse_args()
    version = windows(args.output) if args.windows else build(args.output)
    if version is None and sys.stderr:
        print("Built without a Git revision. Use Updates > Check now to identify this copy. "
              "Build from the official PeekCub checkout for automatic checks.", file=sys.stderr)
