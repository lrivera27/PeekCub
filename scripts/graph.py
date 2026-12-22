"""Read bounded pages of local history without registering a Story."""
from hashlib import sha256
import os
import re
import tempfile

from diff_data import first_parent_counts
from live_git import LiveRepo, pinned, require
from local_git import ReviewError
from worktrees import heads

PAGE = 150
SEARCH_BATCH = 1500
OVERVIEW_PAGE = 60
PATH_SEARCH_BATCH = 300
MIN_ABBREVIATION = 4
OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def commit_id(value):
    require(isinstance(value, str) and OID.fullmatch(value), "Select a commit in the graph.")
    return value


def counts(checkout, data, *, config=None):
    """Count a visible page of immutable comparisons without loading their patches."""
    tips = data.get("tips")
    require(isinstance(tips, list) and 1 <= len(tips) <= 24 and set(data) <= {"tree", "tips"},
            "Choose up to 24 commits.")
    bases = dict.fromkeys(commit_id(tip) for tip in tips)
    repo = LiveRepo(checkout, memo=config)
    if os.path.lexists(checkout.common / "shallow"):
        # At a shallow boundary Git can label a non-root commit as a root.
        # Never show an entire tree as additions when the real parent is missing.
        roots = repo.read("rev-list", "--no-walk", "--max-parents=0", *bases, "--", objects_only=True)
        for candidate in roots.decode("ascii").splitlines():
            if candidate not in bases:
                continue
            try:
                base, initial = repo.comparison_base(candidate)
            except ReviewError:
                del bases[candidate]
                continue
            if not initial:
                bases[candidate] = base
    return first_parent_counts(repo, bases) if bases else {}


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
    # Branch tips are already in the ref inventory. Only a detached checkout
    # can contribute another start point to the history walk.
    tips = {}
    if os.path.lexists(repo.common / "worktrees") or not repo.branch():
        tips = heads(repo, detached_only=True)
    stamp = sha256(raw + repr(tips).encode("utf8", "replace")).hexdigest()
    return raw, tips.values(), stamp


def log_entries(repo, revisions, offset, limit, search, paths):
    if not revisions:
        return
    # Prefix each header with an empty field. Git paths cannot be empty, and
    # -z keeps tabs and newlines inside names distinct from record boundaries.
    body = "%b" if search else ""
    options = ("--no-patch",)
    if paths:
        root = () if os.path.lexists(repo.common / "shallow") else ("--root",)
        options = ("--name-only", *root, "--diff-merges=first-parent", *repo.diff_options(),
                   "--ignore-submodules=none")
    # Walk the IDs in this snapshot. Re-resolving --all could mix a newer
    # branch with older labels and would require reading every ref twice.
    # stdin also accommodates repositories with thousands of branches.
    with tempfile.TemporaryFile() as tips:
        for revision in revisions:
            tips.write(commit_id(revision).encode("ascii") + b"\n")
        tips.seek(0)
        raw = repo.read("log", "--date-order", "--no-show-signature", "--no-notes", *options,
                        "-z", "--format=%x00%H%x00%P%x00%ct%x00%an%x00%s%x00" + body, f"--skip={offset}",
                        f"--max-count={limit+1}", "--stdin", "--", objects_only=True, stdin=tips)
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


def matching_path(repo, names, words, oid, parents):
    if not parents and os.path.lexists(repo.common / "shallow"):
        # Git log cannot distinguish a shallow boundary from an initial commit.
        # Only search files we could also show in the selected comparison.
        try:
            base, _ = repo.comparison_base(oid)
        except ReviewError:
            return None
        args = repo.diff_args(base, "-z", "--name-only", end=oid)
        names = repo.read(*args, objects_only=True).split(b"\0")
    for raw in names:
        path = raw.decode("utf8", "replace")
        folded = path.casefold()
        if all(word in folded for word in words):
            return path
    return None


def history(checkout, data, *, config=None):
    repo = LiveRepo(checkout, memo=config)
    offset, query = data.get("offset", 0), data.get("query", "")
    require(type(offset) is int and 0 <= offset <= 2**31-1 and isinstance(query, str)
            and len(query) <= 200, "Invalid history page.")
    raw, detached, stamp = references(repo)
    require(not offset or stamp == data.get("stamp"), "History changed. Refresh the graph.")
    branches, labels, tips = [], {}, {}
    for line in raw.splitlines():
        oid, peeled, ref = line.decode("utf8", "replace").split(" ", 2)
        if ref == "refs/stash" or ref.startswith("refs/notes/"):
            continue
        tips[oid] = None
        if ref.startswith(("refs/heads/", "refs/remotes/")):
            name = ref.removeprefix("refs/heads/").removeprefix("refs/remotes/")
            branches.append(dict(name=name, ref=ref, oid=oid))
        elif ref.startswith("refs/tags/"):
            name = "tag: " + ref[10:]
        else:
            continue
        labels.setdefault(peeled or oid, []).append(name)
    tips.update(dict.fromkeys(detached))

    branch = data.get("branch")
    tip = next((b["oid"] for b in branches if b["ref"] == branch), None)
    require(branch is None or tip, "Branch unavailable. Choose All branches.")
    needle = query.strip().casefold()
    overview = data.get("overview") is True
    paths = overview and bool(needle)
    page_size = min(PAGE, OVERVIEW_PAGE) if overview else PAGE
    limit = min(SEARCH_BATCH, PATH_SEARCH_BATCH) if paths else SEARCH_BATCH
    if not needle:
        limit = page_size
    revisions = [tip] if tip else tips
    words = needle.split() if overview else [needle]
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
        match = None
        if needle:
            # A short issue number in a title should not match random digits
            # in an object ID. Use Git's minimum abbreviation for list searches.
            metadata = " ".join([author, subject, message, *refs]).casefold()
            missing = [w for w in words if w not in metadata and
                       (w not in oid or overview and len(w) < MIN_ABBREVIATION)]
            if missing:
                match = matching_path(repo, names, missing, oid, parents) if paths else None
                if not match:
                    continue
        entry = dict(oid=commit_id(oid), parents=parents.split(), date=int(date),
                     author=author[:160], subject=subject[:512], refs=refs)
        if match:
            entry["match"] = match[:512]
        commits.append(entry)
    return dict(commits=commits, stamp=stamp, branches=branches if not offset else [],
                next=next_offset)
