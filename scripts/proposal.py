"""Resolve a small proposed call tree against a pinned commit, without requiring a diff."""
from pathlib import Path
import re
import sys

from live_git import Checkout, LiveRepo, safe_path
from snapshot import require

MAX_BYTES = 16384
LOCATION = re.compile(r"([^:]+):([1-9][0-9]{0,7})(?:-([1-9][0-9]{0,7}))?(?: -> (.+))?")


def read_plan():
    data = sys.stdin.buffer.read(MAX_BYTES + 1)
    require(len(data) <= MAX_BYTES, "Keep the proposal within 16 KiB.")
    return data.decode("utf-8-sig").replace("\r\n", "\n").rstrip("\n")


def validate_title(title):
    require(isinstance(title, str) and 0 < len(title) <= 120 and title.strip() == title
            and title.isprintable(), "Use a one-line title of 1–120 characters without surrounding spaces.")


def validate_plan(title, text):
    validate_title(title)
    require(isinstance(text, str) and text and len(text.encode("utf-8")) <= MAX_BYTES,
            "Supply a proposal of up to 16 KiB on stdin.")
    count, depth, locations = 0, -1, {}
    pending_title = False
    for i, line in enumerate(text.split("\n"), 1):
        if not line:
            continue
        label = f"Proposal line {i}"
        if line.startswith("# "):
            require(not pending_title, label + " follows an empty flow.")
            validate_title(line[2:])
            pending_title = True
            depth = -1
            continue
        pending_title = False
        count += 1
        require(count <= 40, "Use at most 40 signatures per proposal.")
        row = line.lstrip(" ")
        indent = len(line) - len(row)
        require(row and row.isprintable() and row == row.strip(), label + " needs a single declaration.")
        require(indent % 2 == 0 and indent <= 24 and indent // 2 <= depth + 1
                and (depth == -1 or indent), label + " needs two spaces per level or a new # Flow title.")
        depth = indent // 2
        if row.startswith("+ "):
            require(depth, label + " needs a file for the new root. Use path:+ signature.")
            signature = row[2:]
        elif row.partition(":")[2].startswith("+ "):
            path, signature = row.split(":+ ", 1)
            safe_path(path)
        else:
            match = LOCATION.fullmatch(row)
            require(match, label + " needs path:line, path:line -> signature or + signature.")
            path, start, end, signature = match.groups()
            safe_path(path)
            first, last = int(start), int(end or start)
            require(first <= last < first + 16, label + " needs a signature range of 1–16 lines.")
            key = f"{path}:{start}" + (f"-{end}" if end else "")
            locations[key] = (path, first, last)
        if signature is not None:
            require(signature.strip() == signature and 0 < len(signature) <= 512,
                    label + " needs a short proposed signature.")
    require(depth >= 0, "Each flow needs a root signature.")
    return locations


def proposal(repo, base, title, text):
    """Only the requested declaration spans leave this function. Never read working files."""
    locations = validate_plan(title, text)
    files = {}
    signatures = {}
    for key, (path, first, last) in locations.items():
        if path not in files:
            entry = repo.read("ls-tree", "-z", "--full-tree", base, "--", path)
            require(entry.startswith((b"100644 blob ", b"100755 blob "))
                    and entry.partition(b"\t")[2] == path.encode("utf-8") + b"\0",
                    "A proposal must reference a regular file in the selected commit.")
            files[path] = repo.source(base, path)
        lines = files[path]
        require(last <= len(lines), "Declaration outside its file. Check the pinned commit.")
        code = " ".join(s.strip() for s in lines[first-1:last]).removeprefix("\ufeff").strip()
        require(code and len(code) <= 512 and code.replace("\t", " ").isprintable(),
                "Select only a short, nonempty declaration.")
        signatures[key] = code
    return dict(proposal=dict(title=title, text=text, signatures=signatures),
                labels=[base[:10], "Proposal"], diff=[], context=[])


def proposal_view(record, detail, known):
    version = record["revision"]
    checkout = Checkout.locate(Path(record["root"]))
    require(checkout.identity() == record["identity"] and str(checkout.store) == record["store"],
            "The proposal checkout moved or was replaced.")
    text = record["proposal"]
    count = sum(1 for line in text.split("\n") if line and not line.startswith("# "))
    result = dict(state="proposal", version=version, count=count)
    if detail and version != known:
        repo = LiveRepo(checkout, working=False)
        result["model"] = proposal(repo, record["base"], record["title"], text)
    return result
