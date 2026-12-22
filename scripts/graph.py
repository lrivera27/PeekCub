"""Read bounded pages of local history without registering a Story."""
from hashlib import sha256
import os
import re

from diff_data import first_parent_counts
from live_git import LiveRepo, pinned, require
from local_git import ReviewError
from worktrees import heads

PAGE = 150
SEARCH_BATCH = 1500
OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def commit_id(value):
    require(isinstance(value, str) and OID.fullmatch(value), "Select a commit in the graph.")
    return value


def counts(checkout, data, *, config=None):
    """Count a visible page of immutable comparisons without loading their patches."""
    tips = data.get("tips")
    require(isinstance(tips, list) and 1 <= len(tips) <= 24 and set(data) <= {"tree", "tips"},
            "Choose up to 24 commits.")
    tips = list(dict.fromkeys(commit_id(tip) for tip in tips))
    repo = LiveRepo(checkout, memo=config)
    if os.path.lexists(checkout.common / "shallow"):
        # At a shallow boundary Git can label a non-root commit as a root.
        # Never show an entire tree as additions when the real parent is missing.
        roots = repo.read("rev-list", "--no-walk", "--max-parents=0", *tips, "--", objects_only=True)
        for candidate in roots.decode("ascii").splitlines():
            try:
                _, initial = repo.comparison_base(candidate)
            except ReviewError:
                initial = False
            if not initial and candidate in tips:
                tips.remove(candidate)
    return first_parent_counts(repo, tips) if tips else {}


def compare(checkout, data, *, config=None):
    memo = {} if config is None else config.copy()
    repo = LiveRepo(checkout, memo=memo)
    tip = commit_id(data.get("tip"))
    base = data.get("base")
    initial = False
    if base is None:
        base, initial = repo.comparison_base(tip)
    else:
        base = commit_id(base)
    require(tip != base, "Choose two different commits.")
    record = dict(root=str(checkout.root), identity=checkout.identity(), branch="",
                  baseline=base, tip=tip, initial=initial)
    page = None
    if "page" in data:
        version, number = data.get("version"), data["page"]
        require(isinstance(version, str) and re.fullmatch(r"[0-9a-f]{104}(?:[0-9a-f]{24})?", version)
                and type(number) is int and 0 <= number < 10**10, "Invalid file page.")
        page = version, number
    return pinned(record, memo, page=page)


def references(repo):
    raw = repo.read("for-each-ref", "--format=%(objectname) %(*objectname) %(refname)")
    tips = heads(repo)
    stamp = sha256(raw + repr(tips).encode("utf8", "replace")).hexdigest()
    return raw, stamp


def log_entries(repo, revisions, offset, limit, search, paths):
    # Prefix each header with an empty field. Git paths cannot be empty, and
    # -z keeps tabs and newlines inside names distinct from record boundaries.
    body = "%b" if search else ""
    options = ("--no-patch",)
    if paths:
        options = ("--name-only", "--root", "--diff-merges=first-parent", *repo.diff_options(),
                   "--ignore-submodules=none")
    raw = repo.read("log", "--date-order", "--no-show-signature", "--no-notes", *options,
                    "-z", "--format=%x00%H%x00%P%x00%ct%x00%an%x00%s%x00" + body, f"--skip={offset}",
                    f"--max-count={limit+1}", *revisions, "--", objects_only=True)
    fields = raw.split(b"\0")
    require(not fields.pop(), "Incomplete Git history.")
    i = 0
    while i < len(fields):
        require(not fields[i] and i+7 <= len(fields), "Unexpected Git history.")
        header = [s.decode("utf8", "replace") for s in fields[i+1:i+7]]
        i += 7
        start = i
        while paths and i < len(fields) and fields[i]:
            i += 1
        names = fields[start:i]
        if names:
            names[0] = names[0].removeprefix(b"\n")
        yield header, names


def history(checkout, data, *, config=None):
    repo = LiveRepo(checkout, memo=config)
    offset, query = data.get("offset", 0), data.get("query", "")
    require(type(offset) is int and 0 <= offset <= 2**31-1 and isinstance(query, str)
            and len(query) <= 200, "Invalid history page.")
    raw, stamp = references(repo)
    require(not offset or stamp == data.get("stamp"), "History changed. Refresh the graph.")
    branches, labels = [], {}
    for line in raw.splitlines():
        oid, peeled, ref = line.decode("utf8", "replace").split(" ", 2)
        if ref.startswith(("refs/heads/", "refs/remotes/")):
            name = ref.removeprefix("refs/heads/").removeprefix("refs/remotes/")
            branches.append(dict(name=name, ref=ref, oid=oid))
        elif ref.startswith("refs/tags/"):
            name = "tag: " + ref[10:]
        else:
            continue
        labels.setdefault(peeled or oid, []).append(name)

    branch = data.get("branch")
    tip = next((b["oid"] for b in branches if b["ref"] == branch), None)
    require(branch is None or tip, "Branch unavailable. Choose All branches.")
    needle = query.strip().casefold()
    overview = data.get("overview") is True
    paths = overview and bool(needle)
    page_size = min(PAGE, 60) if overview else PAGE
    limit = (min(SEARCH_BATCH, 300) if paths else SEARCH_BATCH) if needle else page_size
    revisions = [tip] if tip else ["--exclude=refs/stash", "--exclude=refs/notes/*", "--all"]
    commits = []
    count = 0
    next_offset = None
    for header, names in log_entries(repo, revisions, offset, limit, needle, paths):
        if count == limit or len(commits) == page_size:
            next_offset = offset + count
            break
        count += 1
        oid, parents, date, author, subject, message = header
        refs = labels.get(oid, [])
        metadata = " ".join([oid, author, subject, message, *refs]).casefold()
        words = needle.split() if overview else [needle]
        missing = [word for word in words if word not in metadata]
        match = None
        if missing:
            paths_here = (s.decode("utf8", "replace") for s in names)
            match = next((path for path in paths_here if all(w in path.casefold() for w in missing)), None)
        if missing and not match:
            continue
        entry = dict(oid=commit_id(oid), parents=parents.split(), date=int(date),
                     author=author[:160], subject=subject[:512], refs=refs)
        if match:
            entry["match"] = match[:512]
        commits.append(entry)
    require(references(repo)[1] == stamp, "History changed. Refresh the graph.")
    return dict(commits=commits, stamp=stamp, branches=branches if not offset else [],
                next=next_offset)
