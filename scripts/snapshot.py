"""Project Git's zero-context patch and selected function ranges into a single line table."""
from collections import defaultdict
from difflib import SequenceMatcher
from itertools import zip_longest
from pathlib import PurePosixPath
import re

from local_git import MAX_LINES, ReviewError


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


def version(span, file, lines, name):
    require(isinstance(span, list) and len(span) in (2, 3) and all(type(x) is int for x in span),
            "Use [first, last] or [first, signature end, last] for each function.")
    start, sig_end, end = span[0], span[-2], span[-1]
    require(1 <= start <= sig_end <= end <= len(lines), "Function range outside its file.")
    require(any(name in line for line in lines[start-1:sig_end]), "Function name absent from signature.")
    return dict(file=file, owner=PurePosixPath(file).stem, line=start, sigEnd=sig_end, end=end)


def body_rows(old, new, offsets):
    """Point into the shared table, aligning a moved method independently of its file."""
    result = []
    for op, i, j, k, l in SequenceMatcher(None, old, new).get_opcodes():
        before = range(offsets[0] + i, offsets[0] + j)
        after = range(offsets[1] + k, offsets[1] + l)
        if op == "equal":
            result.extend(zip(before, after))
        else:
            pairs = dict(zip(before, after))
            inverse = {b: a for a, b in pairs.items()}
            result.extend([0, b, inverse.get(b)] for b in after)
            result.extend([a, 0, pairs.get(a)] for a in before)
    return result


def add_maps(spec, files, repo, commits, selected, sources):
    refs, routes = {}, []
    mapped_lines = 0

    def source(side, path):
        require(isinstance(path, str) and path and not path.startswith("/") and
                not any(p in ("", ".", "..") for p in path.split("/")) and
                not re.search(r"[:\\\x00-\x1f]", path), "Use a repository-relative Git path.")
        key = side, path
        if key not in sources:
            sources[key] = repo.source(commits[side], path)
        return sources[key]

    def function(step):
        nonlocal mapped_lines
        path, name = step["file"], step["name"]
        require(isinstance(name, str) and name.strip(), "A function needs a name.")
        old_path = step.get("beforeFile", path)
        old_span = step.get("before", step["after"] if path not in files else None)
        versions, signatures = [None, None], [[], []]
        bodies, offsets = [[], []], [0, 0]
        for side, (file, span) in enumerate(((old_path, old_span), (path, step["after"]))):
            if span is None and not side:
                continue
            lines = source(side, file)
            v = versions[side] = version(span, file, lines, step.get("beforeName", name) if not side else name)
            lo, sig, hi = v["line"], v["sigEnd"], v["end"]
            mapped_lines += hi - lo + 1
            require(mapped_lines <= MAX_LINES, "Select fewer or smaller functions for the map.")
            signatures[side] = lines[lo-1:sig]
            bodies[side] = lines[sig:hi]
            offsets[side] = sig + 1
            selected[file][side].update((n, lines[n-1]) for n in range(lo, hi+1))
        changed = bool(old_span and (signatures[0] != signatures[1] or path != old_path))
        context = not changed and bool(old_span) and bodies[0] == bodies[1]
        require(context or path in files, "A changed function must have a matching diff.")
        return dict(file=path, method=name, owner=versions[1]["owner"], versions=versions,
                    helper=not old_span, changed=changed, context=context,
                    edited=bool(old_span and not changed and not context),
                    bodyRows=body_rows(*bodies, offsets))

    for group in spec:
        require(isinstance(group["title"], str) and group["title"].strip(), "Give the map a title.")
        steps, last_call = [], {}
        for n, step in enumerate(group["steps"]):
            ref = function(step)
            key = str(len(refs))
            refs[key] = ref
            parent, call = step.get("parent", -1), step.get("call", 0)
            if n:
                require(type(parent) is int and 0 <= parent < n, "A caller must precede its callee.")
                caller = refs[steps[parent][1]]["versions"][1]
                require(type(call) is int and caller["line"] <= call <= caller["end"] and
                        call >= last_call.get(parent, 0) and
                        ref["method"] in source(1, caller["file"])[call-1],
                        "Check the call site and source order.")
                last_call[parent] = call
            else:
                require(type(parent) is int and parent == -1 and type(call) is int and call == 0,
                        "The root function has no parent or call site.")
            steps.append([parent, key])
        focus = next((i for i, (_, k) in enumerate(steps) if not refs[k]["context"]), None)
        require(focus is not None, "Include a changed function on each path.")
        routes.append(dict(name=group["title"], title=group["title"], steps=steps, focus=focus))
    return refs, routes


def project(file, kept):
    """Store [old line, new line, text] once. A fourth field holds replacement text."""
    rows, sections, cursor = [], [], [1, 1]
    added = removed = 0
    if file["note"]:
        require(not any(kept), "Cannot map non-text changes.")
        return dict(path=file["path"], kind=file["kind"], note=file["note"],
                    rows=[], sections=[], added=0, removed=0)
    pending = [iter(sorted(side)) for side in kept]
    upcoming = [next(it, None) for it in pending]

    def extend(lines, gap):
        if not lines:
            return
        if gap or not sections:
            sections.append([len(rows), len(rows), "Line " + str(lines[0][1] or lines[0][0])])
        rows.extend(lines)
        sections[-1][1] = len(rows) - 1

    def context(stop=None):
        distance = stop[0] - cursor[0] if stop else None
        require(not stop or distance == stop[1] - cursor[1] >= 0, "Inconsistent Git ranges.")
        last = -1
        while any(upcoming):
            delta = min(n - cursor[i] for i, n in enumerate(upcoming) if n)
            if distance is not None and delta >= distance:
                break
            a, b = cursor[0] + delta, cursor[1] + delta
            text = kept[0].get(a, kept[1].get(b))
            require(text is not None and kept[1].get(b, text) == text, "Source differs from Git context.")
            extend([[a, b, text]], delta != last + 1)
            last = delta
            for side, n in enumerate((a, b)):
                if upcoming[side] == n:
                    upcoming[side] = next(pending[side], None)
        return distance != last + 1

    for start, (old, new) in file["hunks"]:
        gap = context(start)
        block = []
        for i, (before, after) in enumerate(zip_longest(old, new)):
            a = start[0] + i if before is not None else 0
            b = start[1] + i if after is not None else 0
            block.append([a, b, before, after] if a and b else [a, b, before if a else after])
        extend(block, gap)
        added += len(new)
        removed += len(old)
        cursor = [start[0] + len(old), start[1] + len(new)]
        for side in (0, 1):
            while upcoming[side] and upcoming[side] < cursor[side]:
                upcoming[side] = next(pending[side], None)
    context()
    return dict(path=file["path"], kind=file["kind"], rows=rows, sections=sections,
                added=added, removed=removed)


def full_file(file, old):
    """Fill gaps from the immutable base; never re-read a moving worktree or index."""
    rows, positions = [], []
    a = b = 1
    for row in file["rows"]:
        x, y = row[:2]
        gap = x - a if x else y - b
        require(gap >= 0 and a + gap <= len(old) + 1, "Invalid diff coordinates.")
        rows.extend([a+i, b+i, old[a+i-1]] for i in range(gap))
        a += gap
        b += gap
        positions.append(len(rows))
        if x:
            require(a == x and a <= len(old) and old[a-1] == row[2], "Source differs from Git diff.")
            a += 1
        if y:
            require(b == y, "Invalid diff coordinates.")
            b += 1
        rows.append(row)
    rows.extend([i, b+i-a, old[i-1]] for i in range(a, len(old)+1))
    file["rows"] = rows
    file["sections"] = [[positions[start], positions[end], title]
                        for start, end, title in file["sections"]]
    return file


def snapshot(repo, base, head, spec):
    commits = (repo.commit(base), repo.commit(head))
    files = parse_patch(repo.patch(*commits))
    if isinstance(spec, str):
        from named_map import named_model
        return named_model(repo, commits, files, spec)
    return build_model(repo, commits, files, spec)


def build_model(repo, commits, files, spec, *, sources=None):
    selected = defaultdict(lambda: [{}, {}])
    sources = sources if sources is not None else {}
    refs, routes = add_maps(spec, files, repo, commits, selected, sources)
    diff = []
    for path, change in files.items():
        file = project(change, selected[path])
        if change["kind"] == "M" and file["rows"]:
            old = sources.get((0, path))
            if old is None and (0, path) in sources:
                file.update(rows=[], sections=[], note="Non-UTF-8 content omitted")
            elif old is None:
                try:
                    old = repo.source(commits[0], path)
                except UnicodeDecodeError:
                    file.update(rows=[], sections=[], note="Non-UTF-8 content omitted")
            if old is not None:
                full_file(file, old)
        diff.append(file)
    for file in diff:
        if "noNewline" in files[file["path"]]:
            file["noNewline"] = files[file["path"]]["noNewline"]
    context = [project(dict(path=p, hunks=[], kind="=", note=None), spans)
               for p, spans in selected.items() if p not in files]
    return dict(labels=[x[:10] if x else "Working tree" for x in commits], diff=diff, context=context,
                refs=refs, routes=routes)
