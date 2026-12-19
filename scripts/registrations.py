"""A private local directory with one small, atomic registration per review."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
import time

from live_git import Checkout, LiveRepo, scan, target
from local_git import ReviewError, link, local_directory, safe_path
from named_map import parse_outline
from proposal import follow_plan, proposal, revise_plan, validate_plan, validate_title
from snapshot import require

RECORD_PREFIX = b'{"peekcub":"registration","format":1,'


def windows_permissions(path):
    """Read only the owner and DACL. Do not change existing Windows permissions."""
    import ctypes
    size = ctypes.c_ulong()
    data = ctypes.create_string_buffer(65536)
    # OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    ok = ctypes.windll.advapi32.GetFileSecurityW(str(path), 5, data, len(data), ctypes.byref(size))
    if not ok:
        raise ReviewError("Cannot verify private dashboard access.")
    return data.raw[:size.value]


def default_directory():
    if os.environ.get("PEEKCUB_HOME"):
        return Path(os.environ["PEEKCUB_HOME"])
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "PeekCub"
    return Path.home() / ".peekcub"


def regular(path):
    if os.path.lexists(path):
        entry = path.lstat()
        require(not link(entry) and stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1,
                "Unsafe dashboard metadata.")


def map_fields(spec):
    # The registry stores coordinates and labels, never arbitrary extra agent fields.
    paths = []
    for group in spec:
        fields = ("file", "name", "after", "before", "parent", "call", "beforeFile", "beforeName")
        require(isinstance(group["title"], str) and len(group["title"]) <= 180
                and group["title"].isprintable(), "Use a short one-line map title.")
        steps = []
        for source in group["steps"]:
            step = {k: source[k] for k in fields if k in source}
            if not step.get("before"):
                step.pop("beforeFile", None)
                step.pop("beforeName", None)
            for field in ("name", "beforeName"):
                if field in step:
                    name = step[field]
                    require(isinstance(name, str) and 0 < len(name) <= 180 and name.isprintable(),
                            "Use a short function name.")
            steps.append(step)
        paths.append(dict(title=group["title"], steps=steps))
    return paths


class Registry:
    def __init__(self, home=None):
        if os.name == "nt" and sys.version_info < (3, 13):
            raise ReviewError("Private Windows registrations require Python 3.13 or newer.")
        self.home = home or default_directory()
        local_directory(self.home.parent)
        self.home.mkdir(mode=0o700, exist_ok=True)
        local_directory(self.home)
        if os.name == "nt":
            # Compare to Python's own 0700 descriptor on this machine. Reject a
            # pre-existing or inherited ACL rather than modifying the folder.
            with tempfile.TemporaryDirectory(dir=self.home) as reference:
                self.private_acl = windows_permissions(reference)
            # SE_DACL_PROTECTED on the self-relative descriptor.
            require(int.from_bytes(self.private_acl[2:4], "little") & 0x1000,
                    "The dashboard needs a filesystem with private Windows permissions.")
        with self.locked():
            self.recover()

    def verify_home(self):
        local_directory(self.home)
        if os.name == "nt":
            require(windows_permissions(self.home) == self.private_acl,
                    "Choose a new PEEKCUB_HOME so PeekCub can create it privately.")
        else:
            entry = self.home.stat()
            require(entry.st_uid == os.getuid() and not entry.st_mode & 0o077,
                    "Use a private dashboard directory.")

    def recover(self):
        # A writer can be killed between writing and publishing its record.
        # Under the writer lock, remove only our own marked temporary files.
        for item in self.home.glob(".peekcub-*.pending"):
            if not re.fullmatch(r"\.peekcub-[a-f0-9]{32}\.pending", item.name):
                continue
            regular(item)
            with item.open("rb") as file:
                header = file.read(len(RECORD_PREFIX))
            if header == RECORD_PREFIX:
                item.unlink()

    @contextmanager
    def locked(self):
        # OS locks are released on process exit. Hold only for the metadata mutation.
        self.verify_home()
        path = self.home / "registry.lock"
        regular(path)
        with path.open("a+b") as file:
            if os.name == "nt":
                import msvcrt
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX)
            yield

    def read(self, path):
        regular(path)
        with path.open("rb") as fp:
            data = fp.read(131073)
        require(len(data) <= 131072, "Registration is too large.")
        record = json.loads(data)
        require(record["peekcub"] == "registration" and record["format"] == 1 and isinstance(record["identity"], list)
                and re.fullmatch("[0-9a-f]{32}", record["id"])
                and re.fullmatch("[0-9a-f]{16}", record["revision"])
                and re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", record["base"])
                and isinstance(record["root"], str) and isinstance(record["store"], str)
                and isinstance(record["project"], str) and isinstance(record["binding"], str)
                and type(record["created"]) is int and isinstance(record["include"], list)
                and type(record.get("liveMap", False)) is bool
                and (record["branch"] is None or isinstance(record["branch"], str)
                     and not record["include"]), "Invalid dashboard registration.")
        if path.name.startswith("proposal-"):
            validate_plan(record["title"], record["proposal"])
            require(record["branch"] is None and not record["include"], "Invalid proposal.")
        else:
            require("proposal" not in record, "Invalid review.")
            if "follows" in record or "planRevision" in record:
                require("outline" in record and re.fullmatch("[0-9a-f]{32}", record["follows"])
                        and re.fullmatch("[0-9a-f]{16}", record["planRevision"]), "Invalid proposal link.")
            if "outline" in record:
                require("map" not in record and "mapped" not in record, "Conflicting map formats.")
                parse_outline(record["outline"])
            if "title" in record:
                validate_title(record["title"])
        return record

    def records(self):
        self.verify_home()
        for path in self.home.glob("*.json"):
            if not re.fullmatch(r"(?:review|proposal)-[0-9a-f]{64}\.json", path.name):
                continue
            try:
                yield path, self.read(path)
            except (OSError, ReviewError, ValueError, KeyError, TypeError, RecursionError):
                try:
                    regular(path)
                    entry = path.lstat()
                except (OSError, ReviewError):
                    continue
                # Never follow paths from a damaged record. Allow dropping only
                # this precise file via its own fresh, non-reusable identity.
                stamp = str((path.name, entry.st_ino, entry.st_size, entry.st_mtime_ns))
                yield path, dict(id=sha256(stamp.encode()).hexdigest()[:32], damaged=True,
                                 project="Needs attention", created=entry.st_mtime_ns)

    def public(self):
        result = []
        records = sorted(self.records(), key=lambda pair: pair[1]["created"])
        roots = {}
        proposals = {r["id"]: r["revision"] for _, r in records if "proposal" in r}
        for _, r in records:
            if not r.get("damaged"):
                project = Path(r["store"])
                if project.parent.name == "worktrees":
                    project = project.parent.parent
                roots.setdefault(r["project"], set()).add(project.parent)
                r["project_root"] = project.parent
        for _, r in records:
            if r.get("damaged"):
                result.append(dict(id=r["id"], project=r["project"], group="broken", label="Unreadable registration",
                                   kind="Unavailable", folder="", base="", included=0))
                continue
            project = r["project"]
            others = roots[project] - {r["project_root"]}
            if others:
                parts = r["project_root"].parts
                depth = 2
                while depth < len(parts) and any(p.parts[-depth:] == parts[-depth:] for p in others):
                    depth += 1
                project = "/".join(parts[-depth:])
            group = sha256(os.fsencode(r["project_root"])).hexdigest()[:16]
            binding = r["binding"] or "Detached HEAD"
            item = dict(id=r["id"], project=project, group=group, base=r["base"][:10],
                        label=r.get("title", binding), binding=binding, folder=Path(r["root"]).name,
                        kind="Branch" if r["branch"] else "Worktree", included=len(r["include"]))
            if "proposal" in r:
                item["kind"] = "Proposal"
            elif r.get("follows") and proposals.get(r["follows"]) == r.get("planRevision"):
                item["proposalId"] = r["follows"]
            result.append(item)
        return result

    def get(self, identity):
        return next((r for _, r in self.records() if r["id"] == identity), None)

    def dismiss(self, identity):
        with self.locked():
            self.recover()
            for path, r in self.records():
                if r["id"] == identity:
                    path.unlink()
                    return True
        return False

    def proposal_path(self, root, binding, pin, title):
        key = json.dumps([os.path.normcase(root), binding, pin, title]).encode()
        return self.home / ("proposal-" + sha256(key).hexdigest() + ".json")

    def propose(self, root, title, text, base=None):
        repo = LiveRepo(Checkout.locate(root), working=False)
        binding = repo.branch()
        pin = repo.commit(base or "HEAD")
        path = self.proposal_path(root, binding, pin, title)
        self.verify_home()
        prior = self.read(path) if path.exists() else None
        if text.startswith("@revise "):
            text = revise_plan(prior, text)
        # Validate against Git now, then discard the resolved source.
        proposal(repo, pin, title, text)
        if prior:
            require(prior["identity"] == repo.checkout.identity() and prior["store"] == str(repo.store),
                    "Dismiss the replaced proposal checkout before trying again.")
            if prior["proposal"] == text:
                return prior
            record = dict(prior, proposal=text)
        else:
            record = dict(peekcub="registration", format=1, id=secrets.token_hex(16), created=time.time_ns(),
                          project=repo.checkout.common.parent.name, root=str(root), store=str(repo.store),
                          identity=repo.checkout.identity(), branch=None, binding=binding, base=pin,
                          include=[], title=title, proposal=text)
        return self.publish(path, record, prior)

    def review_path(self, root, branch, binding):
        key = json.dumps([os.path.normcase(root), branch, binding]).encode()
        return self.home / ("review-" + sha256(key).hexdigest() + ".json")

    def current_review(self, root, branch=None):
        repo, binding, _ = target(root, branch)
        path = self.review_path(repo.root, branch, binding)
        self.verify_home()
        require(path.exists(), 'No review here. Run start "Task" first.')
        return self.read(path)

    def register(self, root, base=None, branch=None, include=(), spec=None, *, live_map=False, title=None,
                 from_proposal=False):
        if title is not None:
            validate_title(title)
        require(not branch or not include, "A branch follows commits. Register a worktree for new files.")
        for path in include:
            safe_path(path)
        repo, binding, tip = target(root, branch)
        path = self.review_path(repo.root, branch, binding)
        require(len(include) <= 64, "Select up to 64 new files.")
        self.verify_home()
        try:
            prior = self.read(path) if path.exists() else None
        except (ReviewError, ValueError, KeyError, TypeError, RecursionError):
            raise ReviewError("Dismiss the unreadable dashboard registration before registering again.")
        if prior:
            require(prior["store"] == str(repo.store) and prior["identity"] == repo.checkout.identity(),
                    "Dismiss the moved or replaced checkout before registering it again.")
            if base:
                require(repo.commit(base) == prior["base"], "Base already pinned. Dismiss to change it.")
            record = dict(prior)
        else:
            record = dict(peekcub="registration", format=1, id=secrets.token_hex(16), created=time.time_ns(),
                          project=repo.checkout.common.parent.name, root=str(repo.root),
                          store=str(repo.store), identity=repo.checkout.identity(), branch=branch, binding=binding,
                          base=repo.commit(base) if base else tip, include=[])
        plan = None
        if from_proposal:
            require(title and not branch and not spec, "Choose a titled worktree proposal.")
            path_plan = self.proposal_path(repo.root, binding, record["base"], title)
            require(path_plan.exists(), "No matching proposal. Check the title, checkout and --base.")
            plan = self.read(path_plan)
            require(plan["identity"] == record["identity"] and plan["store"] == record["store"]
                    and plan["base"] == record["base"] and plan["binding"] == binding and plan["title"] == title,
                    "The proposal no longer matches this checkout.")
            spec, new_files = follow_plan(repo, record["base"], title, plan["proposal"])
            include = set(include).union(new_files)
            record.update(follows=plan["id"], planRevision=plan["revision"])
        elif spec:
            record.pop("follows", None)
            record.pop("planRevision", None)
        record["include"] = sorted(set(record["include"]).union(include))
        if title is not None:
            record["title"] = title
        if live_map:
            record["liveMap"] = True
        require(len(record["include"]) <= 64, "Select up to 64 new files.")
        if isinstance(spec, str):
            parse_outline(spec)
            record.pop("map", None)
            record.pop("mapped", None)
            record["outline"] = spec
            if not from_proposal:
                scan(record, attach=True)
        elif spec:
            record.pop("outline", None)
            record["map"] = map_fields(spec)
            record["mapped"] = scan(record, attach=True)["version"]
        if prior == record:
            return prior
        return self.publish(path, record, prior, plan=plan,
                            reuse=not spec and not include and not live_map and title is None)

    def publish(self, path, record, prior, *, reuse=False, plan=None):
        # A title-only edit is visible in the list. Keep the open map and diff intact.
        if not (prior and "title" in record and record == dict(prior, title=record["title"])):
            record["revision"] = secrets.token_hex(8)
        data = json.dumps(record, allow_nan=False, separators=(",", ":")).encode()
        require(len(data) <= 131072, "Registration is too large.")
        with self.locked():
            self.recover()
            if plan:
                plan_path = self.proposal_path(plan["root"], plan["binding"], plan["base"], plan["title"])
                require(plan_path.exists() and self.read(plan_path) == plan,
                        "Proposal changed. Review it again before starting.")
            current = self.read(path) if path.exists() else None
            if current != prior:
                if current and not prior and reuse:
                    return current
                raise ReviewError("Registration changed concurrently. Check the dashboard.")
            item = self.home / (".peekcub-" + secrets.token_hex(16) + ".pending")
            stage = item.open("xb")
            try:
                with stage:
                    stage.write(data)
                    stage.flush()
                    os.fsync(stage.fileno())
                os.replace(item, path)
            finally:
                item.unlink(missing_ok=True)
        return record
