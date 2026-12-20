"""Read bounded pages of local history without registering a Story."""
from hashlib import sha256
import re

from live_git import LiveRepo, pinned, require
from worktrees import heads

PAGE = 150
SEARCH_BATCH = 1500
OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def commit_id(value):
    require(isinstance(value, str) and OID.fullmatch(value), "Select a commit in the graph.")
    return value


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
    limit = SEARCH_BATCH if needle else PAGE
    revisions = [tip] if tip else ["--exclude=refs/stash", "--exclude=refs/notes/*", "--all"]
    body = "%b" if needle else ""
    raw = repo.read("log", "--date-order", "--no-show-signature", "--no-notes", "--no-patch",
                    "-z", "--format=%H%x00%P%x00%ct%x00%an%x00%s%x00" + body, f"--skip={offset}",
                    f"--max-count={limit+1}", *revisions, "--")
    fields = raw.split(b"\0")[:-1]
    require(len(fields) % 6 == 0, "Unexpected Git history.")
    commits = []
    count = 0
    for i in range(0, len(fields), 6):
        if count == limit or len(commits) == PAGE:
            break
        count += 1
        oid, parents, date, author, subject, message = (s.decode("utf8", "replace") for s in fields[i:i+6])
        refs = labels.get(oid, [])
        if needle and needle not in " ".join([oid, author, subject, message, *refs]).casefold():
            continue
        commits.append(dict(oid=commit_id(oid), parents=parents.split(), date=int(date),
                            author=author[:160], subject=subject[:512], refs=refs))
    require(references(repo)[1] == stamp, "History changed. Refresh the graph.")
    return dict(commits=commits, stamp=stamp, branches=branches if not offset else [],
                next=offset+count if count*6 < len(fields) else None)
