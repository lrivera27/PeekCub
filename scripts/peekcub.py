"""Generate a local Git review or a signature proposal at a single revision."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import sys

SCRIPTS = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPTS))

from local_git import Repository, ReviewError, clear, local_repo, publish
from snapshot import require, snapshot


def workspace(assets):
    """Assemble only the worktree viewer, with no proposal or map assets."""
    def bundle(*names):
        return "\n".join((assets / name).read_text(encoding="utf-8") for name in names)
    logo = "data:image/svg+xml;base64," + base64.b64encode((assets / "cub.svg").read_bytes()).decode()
    html = bundle("dashboard.html")
    css = bundle("dashboard.css", "repositories.css", "diff.css")
    js = bundle("ui.js", "diff_model.js", "paint.js", "file_tree.js", "diff.js", "repositories.js", "dashboard.js")
    digest = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    return (html.replace("__LOGO__", logo).replace("__HASH__", digest)
            .replace("__CSS__", css).replace("__JS__", js)).encode()


def render(model, *, dashboard=False):
    assets = SCRIPTS.parent / "assets"
    if dashboard:
        return workspace(assets)
    html = (assets / "viewer.html").read_text(encoding="utf-8")
    css = (assets / "viewer.css").read_text(encoding="utf-8")
    js = (assets / "viewer.js").read_text(encoding="utf-8")
    if model and "proposal" in model:
        js += (assets / "proposal.js").read_text(encoding="utf-8")
    digest = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    # Insert untrusted text last, as inert JSON. No source may end the script element.
    data = json.dumps(model, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    return (html.replace("__HASH__", digest).replace("__CSS__", css)
            .replace("__JS__", js).replace("__DATA__", data)).encode()


def read_map():
    data = sys.stdin.buffer.read(65537)
    require(len(data) <= 65536, "Map instructions exceed 64 KiB.")
    text = data.decode("utf-8-sig").replace("\r\n", "\n").strip("\n")
    if text.lstrip().startswith("#"):
        return text
    spec = json.loads(text)
    groups = [spec] if isinstance(spec, dict) else spec
    require(isinstance(groups, list) and groups and
            all(isinstance(g, dict) and isinstance(g.get("steps"), list) for g in groups) and
            sum(len(g["steps"]) for g in groups) <= 128, "Expected a map with up to 128 steps.")
    return groups


def main():
    from proposal import proposal, read_plan
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("base", nargs="?", help="Local base revision")
    parser.add_argument("head", nargs="?", help="Local head revision (default HEAD)")
    parser.add_argument("--map", action="store_true", help="Read a named outline or JSON call paths from stdin")
    parser.add_argument("--propose", metavar="TITLE", help="Preview proposed signatures from stdin at BASE")
    parser.add_argument("--clear", action="store_true", help="Remove this checkout's preview and interrupted writes")
    args = parser.parse_args()
    if args.propose is not None and (args.clear or args.map or args.head):
        parser.error("Use BASE --propose TITLE without a head revision, --map or --clear.")
    if args.clear and (args.base or args.head or args.map) or not args.clear and not args.base:
        parser.error("Use BASE [HEAD] [--map] or --clear.")
    try:
        store = local_repo()
        if args.clear:
            clear(store)
            return 0
        repo = Repository(store)
        if args.propose is not None:
            model = proposal(repo, repo.commit(args.base), args.propose, read_plan())
        else:
            model = snapshot(repo, args.base, args.head or "HEAD", read_map() if args.map else [])
        publish(store, render(model))
        print(".git/peekcub.html")
        return 0
    except ReviewError as exc:
        reason = str(exc)
    except OSError:
        reason = "Check the repository root, installed tools and local permissions."
    except (KeyError, TypeError, ValueError, IndexError, RecursionError):
        reason = "Check the map format and UTF-8 source text."
    print("PeekCub stopped. " + reason, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
