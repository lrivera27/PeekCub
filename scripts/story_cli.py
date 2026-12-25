"""Local story commands run without starting the viewer or checking for updates."""
import argparse
import json
from pathlib import Path
import shlex
import sys
from textwrap import dedent

from live_git import pinned, scan
from local_git import ReviewError
from stories import StoryStore, checkout_at, require_review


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


def skill(shell="powershell"):
    archive = getattr(__loader__, "archive", None)
    if archive:
        source = packaged_skill()
        app = Path(archive).absolute()
    else:
        app = Path(__file__).resolve().with_name("server.py")
        source = (app.parents[1] / "peekcub" / "SKILL.md").read_text(encoding="utf8")
    if shell == "bash":
        literal = shlex.quote(app.as_posix())
        return source.replace("```powershell", "```bash").replace('"PeekCub.pyzw"', literal)
    # A single-quoted PowerShell literal keeps spaces and dollar signs intact.
    literal = "'" + str(app).replace("'", "''") + "'"
    return source.replace('"PeekCub.pyzw"', literal)


def arguments(argv):
    cli = argparse.ArgumentParser(prog="PeekCub story", description=__doc__, allow_abbrev=False)
    actions = cli.add_subparsers(dest="action", required=True)

    def command(name, help_text, key=None):
        parser = actions.add_parser(name, help=help_text, description=help_text, allow_abbrev=False)
        parser.add_argument("--json", action="store_true", help="Return structured output")
        if key:
            parser.add_argument("id", metavar=key, help="Use the ID shown by story list")
        return parser

    command("list", "Show local stories, comparison points and IDs")
    watch = command("watch", "Register this worktree before editing, check the live comparison and exit")
    add = command("add", "Create or extend a story with a live worktree or pinned commit")
    for parser in (watch, add):
        parser.add_argument("title", help="Story name")
        parser.add_argument("--worktree", type=Path, default=Path.cwd(),
                            help="Checkout folder, defaulting to this directory")
        parser.add_argument("--label", help="Slice title, defaulting to the branch or commit subject")
    add.add_argument("--commit", help="Pin this local commit, otherwise follow the worktree")
    add.add_argument("--base", help="Compare from this local revision, resolved once")
    command("commits", "List recent local revisions for a slice", "SLICE_ID")
    show = command("show", "Check current file and line totals for a slice", "SLICE_ID")
    show.add_argument("--scope", choices=("saved", "staged", "unstaged"), default="saved",
                      help="Use staged or unstaged to inspect each side of a partial stage")
    show.add_argument("--file", help="Include changes for one exact relative path from the file list")
    review = command("review", "Update a slice's reviewed mark", "SLICE_ID")
    mark = review.add_mutually_exclusive_group(required=True)
    mark.add_argument("--version", help="Exact version from story show after reviewing the whole slice")
    mark.add_argument("--clear", action="store_true", help="Clear the reviewed mark")
    edit = command("edit", "Update a slice in place, keeping omitted fields", "SLICE_ID")
    start = edit.add_mutually_exclusive_group()
    start.add_argument("--base", help="New starting revision for a live or pinned slice")
    start.add_argument("--first-parent", action="store_true", help="Compare a pinned commit with its first parent")
    edit.add_argument("--commit", help="New ending revision for a pinned slice")
    edit.add_argument("--label", help="New slice title")
    edit.add_argument("--position", type=int, help="New position in the story, starting at 1")
    move = command("move", "Move a slice to a position in its story, starting at 1", "SLICE_ID")
    move.add_argument("position", type=int)
    command("rename", "Change the title of a slice", "SLICE_ID").add_argument("title")
    command("rename-story", "Change the title of a whole story", "STORY_ID").add_argument("title")
    command("remove", "Stop tracking one slice without changing Git", "SLICE_ID")
    delete = command("delete-story", "Remove a story and all its tracking entries without changing Git", "STORY_ID")
    delete.add_argument("--confirm", action="store_true", required=True, help="Confirm removal of the whole story")
    template = actions.add_parser("skill", help="Print a skill with this app's path", allow_abbrev=False)
    template.add_argument("--shell", choices=("powershell", "bash"), default="powershell")
    template.add_argument("--output", type=Path, help="Write a new UTF-8 skill file without replacing an existing one")
    return cli.parse_args(argv)


def export_skill(args):
    content = skill(args.shell)
    if args.output is None:
        print(content, end="")
        return
    # Avoid shell-dependent output encodings. Keep any existing agent instructions intact.
    data = content.encode("utf8")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with args.output.open("xb") as target:
            target.write(data)
    except FileExistsError:
        if not args.output.is_file() or args.output.stat().st_size != len(data) or args.output.read_bytes() != data:
            raise ReviewError("This skill file already exists. Choose a new path or merge your changes manually.")
    if args.output.read_bytes() != data:
        raise ReviewError("Could not verify the generated skill file.")
    print("Verified", args.output)


def saved_slice(store, item):
    row = store.get(item)
    if not row:
        raise ReviewError("Slice not found. Use a slice ID from story list.")
    return row


def watch_worktree(store, args):
    checkout = checkout_at(args.worktree)
    registration = store.add(checkout, title=args.title, name=args.label)
    # A retry can find a renamed slice that predates today's HEAD. Report
    # what the viewer will actually open, including any pre-existing edits.
    title, label, ref = store.registration(registration["id"])
    try:
        current = scan(ref)
        if current["state"] == "unavailable":
            raise ReviewError(current["reason"])
    except (OSError, ReviewError) as exc:
        raise ReviewError(f'Saved slice {registration["id"]} is paused. {exc}') from exc
    return dict(registration, title=title, label=label, worktree=ref["root"], branch=ref["branch"],
                baseline=ref["baseline"], initial=ref["initial"], tip=ref["tip"],
                head=current["head"], state=current["state"], count=current["count"], blocked=current["blocked"])


def edit_slice(store, args):
    value = {}
    if args.label is not None:
        value["title"] = args.label
    if args.position is not None:
        value["position"] = args.position
    if args.base is not None or args.commit is not None or args.first_parent:
        ref, _ = saved_slice(store, args.id)
        if not ref["tip"] and (args.commit is not None or args.first_parent):
            raise ReviewError("A live slice follows its worktree. Use --base or add a separate pinned commit.")
        # Match the picker. A root has no commit to keep as its starting
        # point, so selecting a new tip defaults to that tip's first parent.
        base = args.base
        if base is None and not args.first_parent and not ref["initial"]:
            base = ref["baseline"]
        value["comparison"] = dict(base=base, commit=ref["tip"] if args.commit is None else args.commit,
                                   original=[ref["baseline"], ref["tip"]])
    if not value:
        raise ReviewError("Choose --base, --first-parent, --commit, --label or --position.")
    store.edit("edit-slice", args.id, value)


def show_slice(store, args):
    ref, reviewed = saved_slice(store, args.id)
    if ref["tip"] and args.scope != "saved":
        raise ReviewError("Pinned commits have no live index.")
    current = pinned(ref, {}) if ref["tip"] else scan(ref, detail=True, scope=args.scope)
    if current["state"] == "unavailable":
        raise ReviewError(current["reason"])

    # Only look up an exact entry in the checked viewer inventory. The
    # requested filename is never used to open a file or as a Git pathspec.
    files = []
    for file in current.get("model", {}).get("diff", []):
        if args.file is not None and file["path"] != args.file:
            continue
        entry = {key: file[key] for key in ("path", "kind", "added", "removed", "target", "note", "blocked",
                                          "mode", "view", "gitlink", "noNewline") if key in file}
        if args.file is not None and "edits" in file:
            entry["hunks"] = []
            for before, after, removed, added in file["edits"]:
                if isinstance(removed, int):
                    removed = file["base"][before-1:before-1+removed]
                entry["hunks"].append(dict(before=before, after=after, removed=removed, added=added))
        files.append(entry)
    if args.file is not None and not files:
        raise ReviewError("Path not found in this comparison. Use a path from story show for the same scope.")

    result = {key: ref[key] for key in ("project", "branch", "baseline", "tip", "initial")}
    result.update({key: current[key] for key in ("state", "scope", "count", "added", "removed", "staged",
                                                 "untracked", "indexOnly", "blocked", "skipped")})
    result.update(id=args.id, files=files)
    if not ref["tip"]:
        result["head"] = current["head"]
    if args.scope == "saved":
        result["reviewed"] = bool(not current["skipped"] and reviewed == current["version"])
        if current["state"] == "changed" and not current["skipped"] and args.file is None:
            result["version"] = current["version"]
    return result


def print_slice(data):
    start = "Empty tree" if data["initial"] else data["baseline"][:10]
    end = data["tip"][:10] if data["tip"] else "Worktree"
    if data["scope"] == "unstaged":
        start = "Index"
    elif data["indexOnly"]:
        end = "Index"
    print(start, "→", end)
    print(data["project"], "·", data["scope"], "·", data["count"], "file" if data["count"] == 1 else "files",
          "+" + str(data["added"]), "-" + str(data["removed"]))
    if data["skipped"]:
        print("Incomplete review. Check the blocked files in PeekCub.")
    for file in data["files"]:
        print(file["kind"], json.dumps(file["path"], ensure_ascii=False),
              "+" + str(file["added"]), "-" + str(file["removed"]), file.get("target", ""))
        if file.get("note"):
            print(" ", file["note"])
        for hunk in file.get("hunks", []):
            print(f'@@ -{hunk["before"]},{len(hunk["removed"])} +{hunk["after"]},{len(hunk["added"])} @@')
            for sign, lines in (("-", hunk["removed"]), ("+", hunk["added"])):
                for line in lines:
                    # Do not send control sequences from repository text to the terminal.
                    print(sign + "".join(c if c.isprintable() or c == "\t" else ascii(c)[1:-1] for c in line))
    if "reviewed" in data:
        print("Reviewed" if data["reviewed"] else "Not reviewed")
    if "version" in data:
        print("Version", data["version"])


def review_slice(store, args):
    if args.clear:
        store.edit("review", args.id)
        return
    ref, _ = saved_slice(store, args.id)
    # Recompute the fingerprint from Git and disk. Counts alone cannot
    # distinguish a same-size save or a new stage of the same file.
    current = pinned(ref, {}, known=args.version) if ref["tip"] else scan(ref, verify=True)
    require_review(current, args.version)
    store.edit("review", args.id, args.version, reviewed_source=ref)


def execute(store, args):
    if args.action == "list":
        return store.list()
    if args.action == "watch":
        return watch_worktree(store, args)
    if args.action == "show":
        return show_slice(store, args)
    if args.action == "commits":
        return store.commits(args.id)
    if args.action == "add":
        return store.add(checkout_at(args.worktree), title=args.title, name=args.label,
                         commit=args.commit, base=args.base)
    if args.action == "edit":
        edit_slice(store, args)
    elif args.action == "review":
        review_slice(store, args)
    elif args.action == "move":
        store.edit("move", args.id, args.position)
    elif args.action in ("rename", "rename-story"):
        if args.action == "rename" and not store.get(args.id):
            raise ReviewError("Slice ID not found. Use rename-story STORY_ID for a whole story.")
        store.edit(args.action, args.id, args.title)
    else:
        store.edit(args.action, args.id)
    return dict(action=args.action, id=args.id)


def print_list(stories):
    if not stories:
        print("No stories yet.")
    for story in stories:
        print(story["title"], "| Story", story["id"])
        for number, row in enumerate(story["slices"], 1):
            target = row["tip"][:10] if row["tip"] else row["branch"] or "Detached HEAD"
            start = "Empty tree" if row["initial"] else row["baseline"][:10]
            print(f'  {number}. {row["title"]}  |  {row["project"]} · {start} → {target}  |  {row["id"]}')


def report(args, result):
    if args.json:
        print(json.dumps(result))
    elif args.action == "list":
        print_list(result)
    elif args.action == "show":
        print_slice(result)
    elif args.action == "commits":
        for commit in result:
            print(commit["oid"], json.dumps(commit["subject"], ensure_ascii=False))
    elif args.action == "watch":
        print("Stories →", result["title"], "→", result["label"], "| Live", result["id"])
        start = "Empty tree" if result["initial"] else result["baseline"][:10]
        print("Watching from", start, "·", result["count"],
              "changed file" if result["count"] == 1 else "changed files")
        if result["blocked"]:
            print("Incomplete review. Check the blocked files in PeekCub.")
    elif args.action == "add":
        print("Added" if result["added"] else "Already tracking", result["id"], "in", args.title)
    else:
        print("Updated Stories.")


def run(argv, path):
    args = arguments(argv)
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    store = StoryStore(path)
    try:
        if args.action == "skill":
            export_skill(args)
        else:
            result = execute(store, args)
            report(args, result)
    except (OSError, ReviewError, ValueError) as exc:
        message = str(exc)
        if isinstance(exc, (FileNotFoundError, NotADirectoryError)) and args.action in (
                "show", "commits", "edit", "review"):
            message = ("A path in the saved checkout is unavailable. Check the original folder and try again. "
                       "If it moved, restore it or use story add with --worktree at the new location.")
        if getattr(args, "json", False):
            print(json.dumps(dict(error=message)), file=sys.stderr)
        else:
            print("PeekCub:", message, file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0
