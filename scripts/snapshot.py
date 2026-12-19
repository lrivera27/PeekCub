"""Parse Git's zero-context diff into file changes and line coordinates."""
import re

from local_git import ReviewError


def require(condition, message):
    if not condition:
        raise ReviewError(message)


def parse_patch(raw, *, base_objects=None):
    require(raw, "The two commits have no differences.")
    metadata, sep, patch = raw.partition(b"\0\0")
    fields = metadata.split(b"\0")
    parts = re.split(rb"(?m)^diff --git ", patch)[1:]
    # A type change is one raw record but Git renders a deletion and an addition.
    require(sep and len(fields) % 2 == 0 and
            len(parts) == len(fields)//2 + sum(h.endswith(b" T") for h in fields[::2]),
            "Unexpected Git patch format.")
    files = {}
    patches = iter(parts)
    for header, path in zip(fields[::2], fields[1::2]):
        part = next(patches)
        path = path.decode("utf-8")
        old_mode, new_mode, old_id, _, status = header[1:].split()
        if base_objects is not None:
            base_objects[path] = old_id.decode("ascii")
        if status == b"T":
            next(patches)
        hunks = []
        note = None
        missing_newline = [False, False]
        if {old_mode, new_mode} - {b"100644", b"100755", b"000000"}:
            note = "Link or submodule · content omitted"
        elif b"\0" in part:
            note = "Binary content omitted"
        else:
            try:
                part.decode("utf-8")
            except UnicodeDecodeError:
                files[path] = dict(path=path, kind=status.decode("ascii"),
                                   hunks=[], note="Non-UTF-8 content omitted")
                continue
            for chunk in re.split(rb"(?m)^@@ ", part)[1:]:
                label, _, body = chunk.partition(b"\n")
                match = re.match(rb"-(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", label)
                require(match, "Unsupported Git hunk.")
                a, removed, b, added = (int(n or b"1") for n in match.groups())
                # Git numbers empty ranges by the preceding line.
                start = (a + (removed == 0), b + (added == 0))
                rows = [[], []]
                side = None
                for line in body.split(b"\n"):
                    if line.startswith((b"+", b"-")):
                        side = 1 if line.startswith(b"+") else 0
                        rows[side].append(line[1:].removesuffix(b"\r").decode("utf-8"))
                    elif line.startswith(b"\\ ") and side is not None:
                        missing_newline[side] = True
                require([len(x) for x in rows] == [removed, added], "Git hunk size mismatch.")
                hunks.append((start, rows))
            if not hunks:
                note = "Binary content omitted" if b"Binary files " in part else "Empty file or mode change"
        files[path] = dict(path=path, kind=status.decode("ascii"), hunks=hunks, note=note)
        if any(missing_newline):
            files[path]["noNewline"] = missing_newline
    return files
