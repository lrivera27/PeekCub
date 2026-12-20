"""Local story commands run without starting the viewer or checking for updates."""
import argparse
import json
from pathlib import Path
import sys
from textwrap import dedent

from local_git import ReviewError
from stories import StoryStore, checkout_at


def packaged_skill():
    try:
        return __loader__.get_data("peekcub/SKILL.md").decode("utf8")
    except OSError:
        # The pre-rename updater packs the new modules under their current
        # names but can only include the template at the historical path.
        legacy = __loader__.get_data("peekclub/SKILL.md").decode("utf8")
        template = dedent(legacy.partition("\n\n")[2])
        if not template.startswith("---\nname: peekcub\n"):
            raise ReviewError("This app is missing its PeekCub skill. Install the latest update.")
        return template


def skill():
    archive = getattr(__loader__, "archive", None)
    if archive:
        source = packaged_skill()
        app = Path(archive).absolute()
    else:
        app = Path(__file__).resolve().with_name("server.py")
        source = (app.parents[1] / "peekcub" / "SKILL.md").read_text(encoding="utf8")
    # A single-quoted PowerShell literal keeps spaces and dollar signs intact.
    literal = "'" + str(app).replace("'", "''") + "'"
    return source.replace('"PeekCub.pyzw"', literal)


def run(argv, path):
    cli = argparse.ArgumentParser(prog="PeekCub story", description=__doc__, allow_abbrev=False)
    actions = cli.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="Show local stories and slice IDs")
    listing.add_argument("--json", action="store_true", help="Return structured output")
    add = actions.add_parser("add", help="Create or extend a story with a live worktree or pinned commit")
    add.add_argument("title", help="Story name")
    add.add_argument("--worktree", type=Path, default=Path.cwd(), help="Checkout folder, defaulting to this directory")
    add.add_argument("--label", help="Slice title, defaulting to the branch or commit subject")
    add.add_argument("--commit", help="Pin this local commit, otherwise follow the worktree")
    add.add_argument("--base", help="Compare from this local revision, resolved once")
    move = actions.add_parser("move", help="Move a slice to a position in its story, starting at 1")
    move.add_argument("id")
    move.add_argument("position", type=int)
    rename = actions.add_parser("rename", help="Change the title of a slice")
    rename.add_argument("id")
    rename.add_argument("title")
    actions.add_parser("remove", help="Stop tracking a slice without changing Git").add_argument("id")
    actions.add_parser("skill", help="Print the optional peekcub command list with this app's path")
    args = cli.parse_args(argv)
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    store = StoryStore(path)
    try:
        if args.action == "skill":
            print(skill(), end="")
        elif args.action == "list":
            stories = store.list()
            if args.json:
                print(json.dumps(stories))
            elif not stories:
                print("No stories yet.")
            else:
                for story in stories:
                    print(story["title"])
                    for number, row in enumerate(story["slices"], 1):
                        target = row["tip"][:10] if row["tip"] else row["branch"] or "Detached HEAD"
                        print(f'  {number}. {row["title"]}  |  {row["project"]} · {target}  |  {row["id"]}')
        elif args.action == "add":
            result = store.add(checkout_at(args.worktree), title=args.title, name=args.label,
                               commit=args.commit, base=args.base)
            print("Added" if result["added"] else "Already tracking", result["id"], "in", args.title)
        else:
            store.edit(args.action, args.id, getattr(args, "position", getattr(args, "title", None)))
            print("Updated Stories.")
    except (OSError, ReviewError, ValueError) as exc:
        print("PeekCub:", str(exc), file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0
