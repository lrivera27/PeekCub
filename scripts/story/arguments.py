"""Local story commands run without starting the viewer or checking for updates."""
import argparse
from pathlib import Path


class Arguments(argparse.Namespace):
    action: str
    json: bool = False
    id: str
    title: str
    label: str | None
    worktree: Path
    commit: str | None = None
    base: str | None = None
    first_parent: bool
    position: int | None
    version: str | None
    scope: str
    file: str | None
    shell: str
    output: Path | None


def arguments(argv: list[str]) -> Arguments:
    cli = argparse.ArgumentParser(prog="PeekCub story", description=__doc__, allow_abbrev=False)
    actions = cli.add_subparsers(dest="action", required=True)

    def command(name: str, help_text: str, key: str | None = None) -> argparse.ArgumentParser:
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
    return cli.parse_args(argv, namespace=Arguments())
