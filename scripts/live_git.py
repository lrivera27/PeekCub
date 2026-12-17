"""Live reviews read local objects and saved files. No Git writes or source cache."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

from auto_map import automatic_model
from local_git import Repository, ReviewError, link, local_directory
from named_map import named_model
from snapshot import build_model, parse_patch, require


def pointer(file, prefix=""):
    entry = file.lstat()
    require(stat.S_ISREG(entry.st_mode) and not link(entry) and entry.st_size < 8192,
            "Invalid worktree metadata.")
    line = file.read_text(encoding="utf-8").rstrip("\n")
    require(line.startswith(prefix) and "\n" not in line, "Invalid worktree pointer.")
    return Path(os.path.normpath(file.parent / line[len(prefix):]))


@dataclass(frozen=True)
class Checkout:
    root: Path
    store: Path
    common: Path

    def identity(self):
        result = []
        for path in (self.root, self.store, self.common):
            entry = path.stat()
            require(entry.st_ino, "The filesystem must provide stable directory identities.")
            result.append([entry.st_dev, entry.st_ino])
        return result

    @classmethod
    def locate(cls, root):
        local_directory(root)
        dot = root / ".git"
        entry = dot.lstat()
        require(not link(entry), "Linked .git paths are unsupported.")
        if stat.S_ISDIR(entry.st_mode):
            return cls(root, dot, dot)
        # Only Git's reciprocal, non-bare linked-worktree layout is supported.
        store = pointer(dot, "gitdir: ")
        common = store.parent.parent
        require(store.parent.name == "worktrees" and common.name == ".git",
                "Expected Git worktree metadata.")
        local_directory(store)
        require(pointer(store / "commondir") == common and pointer(store / "gitdir") == dot,
                "This worktree has moved or been replaced.")
        return cls(root, store, common)


def safe_path(name):
    require(isinstance(name, str) and name and len(name) <= 4096 and
            not re.search(r"[:\\\x00-\x1f]", name) and
            all(part and part.casefold() != ".git" and not part.endswith((".", " "))
                for part in name.split("/")), "Expected a repository-relative file name.")


def extra_rules_unknown(repo):
    """Never follow a path from a user's config to decide whether to disclose a new file."""
    if repo.custom_excludes or any(k in os.environ for k in
                                   ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_PARAMETERS")):
        return True
    if any(name.startswith("GIT_CONFIG_KEY_") and
           value.lower().startswith(("core.excludesfile", "include.", "includeif."))
           for name, value in os.environ.items()):
        return True
    home = Path(os.environ.get("HOME") or Path.home())
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "git"
    for path in (home / ".gitconfig", xdg / "config", xdg / "ignore"):
        try:
            local_directory(path.parent)
            entry = path.lstat()
        except FileNotFoundError:
            continue
        if link(entry) or path.name == "ignore" or not stat.S_ISREG(entry.st_mode):
            return True
        # Read names only. No values, includes, aliases or helpers.
        keys = repo.read("config", "--no-includes", "--file", str(path), "--name-only", "-z", "--list")
        if any(k.startswith((b"core.excludesfile", b"include.", b"includeif."))
               for k in keys.lower().split(b"\0")):
            return True
    return False


class LiveRepo(Repository):
    def __init__(self, checkout, working, memo=None):
        super().__init__(checkout.store, root=checkout.root, common=checkout.common, live=working, memo=memo)
        self.checkout = checkout
        self.extras = {}
        self.missing_newline = set()

    def guard_paths(self, base, include, memo):
        """Git for Windows can follow a junction during diff. Inspect parents first."""
        index = self.store / "index"
        entry = index.stat() if index.exists() else None
        stamp = base, tuple(include), entry and (entry.st_ino, entry.st_mtime_ns, entry.st_size)
        cached = memo.get("paths")
        if not cached or cached[0] != stamp or time.monotonic() >= cached[1]:
            tracked = self.read("ls-files", "--cached", "-z")
            prior = self.read("ls-tree", "-r", "-z", "--full-tree", "--name-only", base)
            require(tracked.count(b"\0")+prior.count(b"\0") <= 400_000, "Checkout is too large.")
            paths = set(include)
            paths.update(os.fsdecode(p) for p in (tracked+prior).split(b"\0") if p)
            directories = {""}
            for name in paths:
                safe_path(name)
                parent = name.rpartition("/")[0]
                while parent not in directories:
                    directories.add(parent)
                    parent = parent.rpartition("/")[0]
            for folder in directories:
                prefix = folder + "/" if folder else ""
                paths.update((prefix+".gitattributes", prefix+".gitignore"))
            # Never cache the result of a filesystem check, only the names to examine.
            cached = stamp, time.monotonic()+60, sorted(paths | (directories - {""}))
            memo["paths"] = cached
        for name in cached[2]:
            try:
                entry = (self.root / name).lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            require(not link(entry) and (stat.S_ISDIR(entry.st_mode) or
                    stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1),
                    "A tracked or selected path is linked or unsafe. Live review paused.")

    def branch(self):
        head = (self.store / "HEAD").read_text(encoding="utf-8").strip()
        if re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", head):
            return ""
        require(head.startswith("ref: refs/heads/"), "Cannot identify the checked out branch.")
        return head.removeprefix("ref: refs/heads/")

    def tip(self, name):
        ref = "refs/heads/" + name
        return self.read("show-ref", "--verify", "--hash", ref).decode("ascii").strip()

    def disk(self, name, *, extra=False):
        safe_path(name)
        if extra and self.custom_excludes:
            return None
        path = self.root / name
        try:
            local_directory(path.parent)
            entry = path.lstat()
        except FileNotFoundError:
            if extra:
                return None
            raise
        require(stat.S_ISREG(entry.st_mode) and not link(entry) and entry.st_nlink == 1,
                "A selected file is linked or not a regular file.")
        if not extra and name.encode() not in self.read("ls-files", "-z", "--cached", "--", name).split(b"\0"):
            raise ReviewError("The mapped file is no longer tracked.")
        limit = min(self.remaining, 8_000_000)
        with path.open("rb") as fp:
            blob = fp.read(limit + 1)
        self.remaining -= len(blob)
        self.lines_left -= blob.count(b"\n")
        require(len(blob) <= limit and self.lines_left >= 0, "Selected file exceeds review limits.")
        if extra and blob and not blob.endswith(b"\n"):
            self.missing_newline.add(name)
        try:
            if b"\0" not in blob:
                return [line.removesuffix(b"\r").decode("utf-8")
                        for line in blob.removesuffix(b"\n").split(b"\n")] if blob else []
        except UnicodeDecodeError:
            pass
        if extra:
            return "Binary or non-UTF-8 content omitted"
        raise ReviewError("Select text files only for the map.")

    def source(self, commit, path):
        if commit is not None:
            return super().source(commit, path)
        return self.extras[path] if path in self.extras else self.disk(path)

    def index_changes(self, base):
        # Compare Git objects only. Read gitlinks without entering submodule worktrees.
        raw = self.read("diff", "--cached", "--raw", "-z", "--no-abbrev", "--no-renames",
                        "--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty",
                        "-O" + os.devnull, base, "--")
        fields = raw.split(b"\0")
        return {name.decode("utf-8"): header[1:].decode("ascii").split()
                for header, name in zip(fields[::2], fields[1::2])}

    def index_status(self, base, tip, memo):
        index = (self.store / "index").stat() if (self.store / "index").exists() else None
        stamp = (base, tip, index and (index.st_ino, index.st_size, index.st_mtime_ns))
        cached = memo.get("index")
        if cached and cached[0] == stamp and time.monotonic() < cached[1]:
            return cached[2]
        require(not self.read("ls-files", "--unmerged", "-z"), "Resolve conflicts to resume.")
        table = self.index_changes(base)
        staged = table if base == tip else self.index_changes(tip)
        links = {path: fields for path, fields in table.items() if "160000" in fields[:2]}
        state = len(staged), links
        memo["index"] = stamp, time.monotonic() + 60, state
        return state

    def extra_names(self, names):
        if not names:
            return set(), False
        for name in names:
            safe_path(name)
        if extra_rules_unknown(self):
            return set(), True
        raw = self.read("ls-files", "-z", "--others", "--exclude-standard", "--", *names)
        eligible = set(raw.split(b"\0"))
        return {name for name in names if name.encode() in eligible}, False


def target(root, branch, *, identity=None, memo=None):
    checkout = Checkout.locate(root)
    if branch is not None:
        require(bool(branch), "Choose a local branch.")
        checkout = Checkout.locate(checkout.common.parent)
    if identity is not None:
        require(checkout.identity() == identity, "Checkout replaced. Dismiss and register again.")
    repo = LiveRepo(checkout, working=branch is None, memo=memo)
    if branch is not None and identity is None:
        repo.read("check-ref-format", "refs/heads/" + branch)
    binding = repo.branch() if branch is None else branch
    tip = repo.commit("HEAD") if branch is None else repo.tip(branch)
    return repo, binding, tip


def scan(record, *, detail=False, attach=False, memo=None, known=None):
    """A content digest detects replacements even when totals and timestamps agree."""
    branch = record["branch"]
    if memo is None:
        memo = {}
    repo, binding, tip = target(Path(record["root"]), branch, identity=record["identity"], memo=memo)
    require(str(repo.store) == record["store"] and binding == record["binding"],
            "Checkout changed. Switch back to resume.")
    working = branch is None
    head = None if working else tip
    if not working and not detail and memo.get("tip") == tip and time.monotonic() < memo["until"]:
        return dict(memo["summary"])
    base = record["base"]
    if working:
        repo.guard_paths(base, record["include"], memo)
    patch = repo.patch(base, head)
    files = parse_patch(patch) if patch else {}
    staged = 0
    index_only = False
    if working:
        staged, links = repo.index_status(base, tip, memo)
        for path, (left, right, old, new, kind) in links.items():
            files[path] = dict(path=path, kind=kind, hunks=[],
                               note=f"Submodule · {old[:10]} → {new[:10]}")
    names, skipped = repo.extra_names([n for n in record["include"] if n not in files])
    for name in sorted(names):
        lines = repo.disk(name, extra=True)
        if isinstance(lines, str):
            files[name] = dict(path=name, kind="A", hunks=[], note=lines)
        elif lines is not None:
            repo.extras[name] = lines
            files[name] = dict(path=name, kind="A", hunks=[((1, 1), ([], lines))] if lines else [],
                               note=None if lines else "Empty file")
            if name in repo.missing_newline:
                files[name]["noNewline"] = [False, True]
    if not files and staged:
        # The disk can match the base while the index contains a different edit.
        index_only = True
        base = tip
        files = parse_patch(repo.patch(tip, None, staged=True))
    # Identities come from visible change content. A new commit or staging an
    # identical edit should not invalidate a map or unmark a reviewed file.
    versions = {path: hashlib.sha256(json.dumps(f, separators=(",", ":")).encode()).hexdigest()
                for path, f in files.items()}
    digest = hashlib.sha256(b"index" if index_only else b"source")
    for key in sorted(versions):
        digest.update(versions[key].encode())
    fingerprint = digest.hexdigest()
    spec = record.get("map", [])
    stale = bool(spec) and not attach and fingerprint != record.get("mapped")
    outline = record.get("outline")
    live_map = bool(outline) or record.get("liveMap", False)
    result = dict(state="changed" if files else "clean", tip=tip[:10], count=len(files), liveMap=live_map,
                  added=0, removed=0, version=fingerprint, stale=stale, staged=staged,
                  indexOnly=index_only, skipped=skipped)
    for f in files.values():
        for _, (old, new) in f["hunks"]:
            result["added"] += len(new)
            result["removed"] += len(old)
    if attach:
        require(files, "A signature map needs changes.")
        require(not index_only, "The staged-only preview shows a diff without a map.")
    view_version = fingerprint + record.get("revision", "") + (tip[:10] if branch or index_only else "")
    if files and (detail and known != view_version or attach):
        active = [] if stale or index_only else spec
        model = None
        if outline and not index_only:
            try:
                model = named_model(repo, (base, head), files, outline, refresh=not attach)
            except (ReviewError, ValueError, RecursionError, IndexError):
                if attach:
                    raise
                model = build_model(repo, (base, head), files, [])
                model["mapIssue"] = "Could not resolve the outline for this save."
        elif live_map and not active and not index_only:
            try:
                model = automatic_model(repo, (base, head), files)
            except (ReviewError, ValueError, RecursionError, IndexError):
                # A partial save or ambiguous declaration must never hide the Git diff.
                pass
        if model is None:
            model = build_model(repo, (base, head), files, active)
        if live_map:
            model["liveMap"] = True
        for file in model["diff"]:
            file["version"] = versions[file["path"]]
        if working:
            model["labels"][1] = "Index" if index_only else "Worktree"
        if detail:
            result["model"] = model
    if working:
        require(repo.branch() == binding and (not detail and not attach or repo.commit("HEAD") == tip),
                "Checkout changed during refresh. Retrying.")
        if detail or attach:
            repo.guard_paths(record["base"], record["include"], memo)
    elif not detail:
        memo.update(tip=tip, until=time.monotonic()+60, summary=dict(result))
    return result
