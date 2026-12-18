"""Synthetic Git repositories and numeric loopback listeners only."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import base64
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review import CLI, FLOW, RepoCase
from dashboard import DEFAULT_PORT, Dashboard
from live_git import scan
from local_git import ReviewError
from registrations import Registry


class DashboardCase(RepoCase):
    def setUp(self):
        super().setUp()
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.home = Path(state.name) / "state"
        isolation = patch.dict(os.environ, {"HOME": state.name, "XDG_CONFIG_HOME": state.name})
        isolation.start()
        self.addCleanup(isolation.stop)
        self.reg = Registry(self.home)


class RegistrationTests(DashboardCase):
    def test_titles_are_independent_of_the_git_binding_and_the_proposal(self):
        branch = self.git("branch", "--show-current").decode().strip()
        title = "Verify totals before saving"
        live = self.reg.register(self.repo, title=title, live_map=True)
        committed = self.reg.register(self.repo, "HEAD~", branch=branch, title="Refactor invoice taxes")
        plan = self.reg.propose(self.repo, title, "math.py:2 -> def compute(x, y, tax):")
        items = {r["id"]: r for r in Registry(self.home).public()}
        self.assertEqual(len(items), 3)
        for row, kind in ((live, "Worktree"), (committed, "Branch"), (plan, "Proposal")):
            item = items[row["id"]]
            self.assertEqual((item["label"], item["binding"], item["kind"]),
                             (row["title"], branch, kind))
        self.assertEqual(scan(committed)["state"], "changed")
        self.assertEqual(scan(live)["state"], "clean")

    def test_cli_names_an_existing_review_and_later_updates_keep_the_title(self):
        original = self.reg.register(self.repo, "HEAD~", include=["future.py"], spec=[FLOW], live_map=True)
        self.assertEqual(self.reg.public()[0]["label"], original["binding"])
        command = [sys.executable, "-I", "-S", "-B", str(CLI.with_name("dashboard.py")), "add", "--title"]
        for title in ("Fix billing", "Check tax & currency"):
            subprocess.run([*command, title], env=dict(os.environ, PEEKCUB_HOME=str(self.home)),
                           cwd=self.repo, capture_output=True, timeout=15, check=True)
            item, = self.reg.public()
            self.assertEqual(item["label"], title)
            self.assertEqual(self.reg.get(item["id"]), dict(original, title=title))
        updated = self.reg.register(self.repo, include=["another.py"])
        self.assertEqual(updated["title"], title)
        self.assertEqual(updated["include"], ["another.py", "future.py"])
        self.assertEqual(updated["id"], original["id"])
        self.assertTrue(self.reg.dismiss(original["id"]))
        self.assertEqual(self.reg.public(), [])

    def test_invalid_titles_never_replace_a_review(self):
        original = self.reg.register(self.repo, title="Restore missing totals")
        for invalid in ("", " ", " ends ", "two\nlines", "\t", "a\x00b", "\u202e", "x"*121, 42):
            with self.subTest(title=invalid), self.assertRaises(ReviewError):
                self.reg.register(self.repo, title=invalid)
        self.assertEqual(self.reg.get(original["id"]), original)

    def test_unused_old_fields_are_never_persisted(self):
        self.file("new.py", "def helper():\n    pass\n")
        spec = [{"title": "New helper", "steps": [
            {"file": "new.py", "name": "helper", "after": [1, 2],
             "beforeName": {"ignored": "hidden-data"}, "beforeFile": "hidden-file"}]}]
        row = self.reg.register(self.repo, include=["new.py"], spec=spec)
        self.assertNotIn("hidden-", json.dumps(self.reg.get(row["id"])))
        self.assertTrue(scan(row, detail=True)["model"]["routes"])

    def test_interrupted_registration_is_recovered_under_lock(self):
        prior = self.reg.register(self.repo)
        script = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from registrations import Registry
reg = Registry(Path(sys.argv[2]))
os.replace = lambda *args: os._exit(42)
reg.register(Path.cwd(), include=["upcoming.txt"])
"""
        stopped = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", script,
                                  str(CLI.parent), str(self.home)], cwd=self.repo, timeout=12)
        self.assertEqual(stopped.returncode, 42)
        pending, = self.home.glob("*.pending")
        self.assertIn(b"upcoming.txt", pending.read_bytes())
        other = self.home / (".peekcub-" + "0"*32 + ".pending")
        other.write_bytes(b"leave intact")
        restarted = Registry(self.home)
        self.assertFalse(pending.exists())
        self.assertEqual(restarted.get(prior["id"]), prior)
        self.assertTrue(restarted.dismiss(prior["id"]))
        self.assertEqual(other.read_bytes(), b"leave intact")

    def test_reject_existing_directory_without_private_permissions(self):
        inherited = self.home.parent / "shared"
        inherited.mkdir()
        if os.name != "nt":
            inherited.chmod(0o755)
        with self.assertRaises(ReviewError):
            Registry(inherited)
        self.assertFalse(list(inherited.iterdir()))

    def test_linked_parent_is_detected_before_git_reads_working_files(self):
        folder = self.repo / "src"
        folder.mkdir()
        self.file("src/file.txt", "tracked\n")
        self.commit("Tracked folder")
        row = self.reg.register(self.repo)
        memo = {}
        self.assertEqual(scan(row, memo=memo)["state"], "clean")
        outside = self.home.parent / "sibling"
        outside.mkdir()
        (outside / "file.txt").write_bytes(b"outside")
        folder.rename(self.repo / "original")
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(folder))
        else:
            folder.symlink_to(outside, target_is_directory=True)
        try:
            with patch("live_git.LiveRepo.patch") as read:
                with self.assertRaisesRegex(ReviewError, "linked"):
                    scan(row, memo=memo, detail=True)
                read.assert_not_called()
        finally:
            if os.name == "nt":
                folder.rmdir()
            else:
                folder.unlink()
        self.assertTrue((outside / "file.txt").exists())

    def test_final_newline_changes_the_review_version(self):
        row = self.reg.register(self.repo)
        self.file("math.py", "same")
        first = scan(row, detail=True)
        self.assertEqual(first["model"]["diff"][0]["noNewline"], [False, True])
        self.file("math.py", "same\n")
        self.assertNotEqual(first["version"], scan(row)["version"])

    def test_type_change_does_not_shift_the_next_file(self):
        oid = self.git("rev-parse", "HEAD:math.py").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", "120000," + oid + ",math.py")
        self.file("util.py", "new utility\n")
        self.git("add", "util.py")
        self.git("commit", "-q", "-m", "Type and body")
        name = self.git("branch", "--show-current").decode().strip()
        row = self.reg.register(self.repo, base="HEAD~", branch=name)
        changed, text = scan(row, detail=True)["model"]["diff"]
        self.assertEqual(changed["kind"], "T")
        self.assertEqual(changed["rows"], [])
        self.assertEqual(text["path"], "util.py")
        self.assertEqual(text["rows"][0][-1], "new utility")

    def test_same_path_replacement_cannot_inherit_a_registration(self):
        row = self.reg.register(self.repo, include=["later.txt"])
        relocated = self.home.parent / "relocated"
        self.repo.rename(relocated)
        shutil.copytree(relocated, self.repo)
        self.file("later.txt", "belongs to a different checkout")
        with self.assertRaisesRegex(ReviewError, "replaced"):
            scan(row, detail=True)
        with self.assertRaisesRegex(ReviewError, "replaced"):
            self.reg.register(self.repo)
        self.assertTrue(self.reg.dismiss(row["id"]))
        self.assertNotEqual(row["id"], self.reg.register(self.repo)["id"])

    def test_duplicate_project_labels_and_damaged_registration(self):
        one = self.reg.register(self.repo)
        other_root = self.home.parent / "other" / self.repo.name
        shutil.copytree(self.repo, other_root)
        other = self.reg.register(other_root)
        self.assertEqual(len({r["project"] for r in self.reg.public()}), 2)
        file = next(p for p,r in self.reg.records() if r["id"] == one["id"])
        file.write_bytes(b"{")
        broken, = [r for r in self.reg.public() if r["kind"] == "Unavailable"]
        with self.assertRaisesRegex(ReviewError, "unreadable"):
            self.reg.register(self.repo)
        self.assertTrue(self.reg.dismiss(broken["id"]))
        self.assertEqual(self.reg.get(other["id"]), other)

    def test_user_ignore_sources_and_config_overrides_fail_closed(self):
        self.file("local.txt", "private")
        row = self.reg.register(self.repo, include=["local.txt"])
        global_config = self.home.parent / ".gitconfig"
        global_config.write_text("[core]\n    excludesFile = outside\n")
        self.assertTrue(scan(row)["skipped"])
        global_config.unlink()
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(global_config)):
            self.assertTrue(scan(row)["skipped"])
        self.assertEqual(scan(row)["count"], 1)

    def test_cached_settings_do_not_hide_new_filters_or_same_size_edits(self):
        row = self.reg.register(self.repo)
        memo = {}
        self.file("math.py", "one")
        first = scan(row, memo=memo)
        self.file("math.py", "two")
        self.assertNotEqual(scan(row, memo=memo)["version"], first["version"])
        self.git("config", "filter.fixture.clean", "ignored")
        with self.assertRaisesRegex(ReviewError, "filters"):
            scan(row, memo=memo)

    def test_repeated_add_validates_explicit_base(self):
        original = self.reg.register(self.repo, "HEAD~")
        self.assertEqual(self.reg.register(self.repo, "HEAD~1"), original)
        for base in ("HEAD", "unknown-revision"):
            with self.assertRaises(ReviewError):
                self.reg.register(self.repo, base)
        self.assertEqual(self.reg.get(original["id"]), original)

    def test_index_only_edit_and_gitlink_metadata_are_visible(self):
        row = self.reg.register(self.repo)
        original = (self.repo / "math.py").read_bytes()
        self.file("math.py", "index only\n")
        self.git("add", "math.py")
        (self.repo / "math.py").write_bytes(original)
        index = (self.store / "index").read_bytes()
        view = scan(row, detail=True)
        self.assertTrue(view["indexOnly"])
        self.assertEqual(view["model"]["labels"][1], "Index")
        self.assertEqual((self.store / "index").read_bytes(), index)
        self.git("restore", "--staged", "math.py")
        self.git("update-index", "--add", "--cacheinfo", "160000," + row["base"] + ",nested")
        gitlink = scan(row, detail=True)
        self.assertEqual(gitlink["count"], 1)
        self.assertIn("Submodule", gitlink["model"]["diff"][0]["note"])

    def test_commit_comparisons_ignore_dirty_and_staged_attributes(self):
        branch = self.git("branch", "--show-current").decode().strip()
        row = self.reg.register(self.repo, "HEAD~", branch=branch)
        original = scan(row, detail=True)
        self.file(".gitattributes", "*.py -diff\n")
        self.assertEqual(scan(row, detail=True), original)
        self.git("add", ".gitattributes")
        self.assertEqual(scan(row, detail=True), original)

    def test_explicit_untracked_respects_additional_ignore_rules(self):
        self.file("custom.ignore", "private.txt\n")
        self.git("config", "core.excludesFile", "custom.ignore")
        self.file("private.txt", "never include")
        row = self.reg.register(self.repo, include=["private.txt"])
        result = scan(row, detail=True)
        self.assertTrue(result["skipped"])
        self.assertEqual(result["count"], 0)

    def test_binary_or_non_utf8_files_do_not_hide_text_changes(self):
        row = self.reg.register(self.repo, include=["blob.bin"])
        self.file("math.py", "text change\n")
        (self.repo / "util.py").write_bytes(b"\xff\n")
        (self.repo / "blob.bin").write_bytes(b"\x00private")
        result = scan(row, detail=True)
        self.assertEqual(result["count"], 3)
        self.assertEqual(sum(bool(f.get("note")) for f in result["model"]["diff"]), 2)
        self.assertNotIn("private", json.dumps(result))

    def test_unchanged_staged_content_keeps_map(self):
        self.file("math.py", "def compute(y):\n    return y + 2\n")
        spec = [{"title": "Compute", "steps": [
            {"file":"math.py", "name":"compute", "before":[2, 5], "after":[1, 2]}]}]
        row = self.reg.register(self.repo, spec=spec)
        self.git("add", "math.py")
        self.assertFalse(scan(row)["stale"])
        self.commit("Keep content")
        self.assertFalse(scan(row)["stale"])

    def test_saved_tracked_edits_stage_and_commit_stay_on_the_original_base(self):
        row = self.reg.register(self.repo)
        self.assertEqual(scan(row)["state"], "clean")
        self.file("gone.txt", "untracked\n")
        self.assertEqual(scan(row)["count"], 0)
        self.file("math.py", "def f(): return 1\n")
        a = scan(row)
        self.file("math.py", "def f(): return 2\n")
        b = scan(row, detail=True)
        self.assertEqual(a["added"], b["added"])
        self.assertNotEqual(a["version"], b["version"])
        self.assertIn("return 2", json.dumps(b))
        self.git("add", "math.py")
        self.assertEqual(scan(row)["count"], 1)
        self.commit("Next")
        self.assertEqual(self.reg.register(self.repo), row)
        self.assertEqual(scan(row)["count"], 2)
        self.assertFalse(self.preview.exists())

    def test_new_files_require_exact_names_and_respect_ignore(self):
        self.file(".gitignore", "private.txt\n")
        row = self.reg.register(self.repo, include=["new.py", "private.txt"])
        self.file("private.txt", "do not include")
        self.file("new.py", "print(1)\n")
        self.file("secret.txt", "do not include")
        snap = scan(row, detail=True)
        self.assertEqual((snap["count"], snap["added"]), (1, 1))
        self.assertNotIn("do not include", json.dumps(snap))
        self.git("add", "new.py")
        self.assertEqual(scan(row)["count"], 1)
        for unsafe in ("../target", ".git/config", "/a", "a:b", "a\\b"):
            with self.assertRaises(ReviewError):
                self.reg.register(self.repo, include=[unsafe])

    def test_clean_filters_are_not_invoked(self):
        row = self.reg.register(self.repo)
        self.file(".gitattributes", "*.py filter=fixture\n")
        self.file("math.py", "save")
        for key in ("clean", "process"):
            name = "filter.fixture." + key
            self.git("config", name, "echo invoked > filter-ran")
            with self.assertRaisesRegex(ReviewError, "filters"):
                scan(row)
            self.assertFalse((self.repo / "filter-ran").exists())
            self.git("config", "--unset", name)

    def test_distinct_targets_and_branch_drift(self):
        live = self.reg.register(self.repo)
        self.git("branch", "topic")
        named = self.reg.register(self.repo, base="HEAD~1", branch="topic")
        self.file("math.py", "this should only appear on the live row\n")
        self.assertNotIn("only appear", json.dumps(scan(named, detail=True)))
        self.assertEqual(len(self.reg.public()), 2)
        self.git("switch", "--quiet", "topic")
        with self.assertRaisesRegex(ReviewError, "Checkout changed"):
            scan(live)
        self.commit("Topic")
        self.assertIn("only appear", json.dumps(scan(named, detail=True)))
        self.git("switch", "--quiet", live["binding"])
        self.git("branch", "-D", "topic")
        with self.assertRaises(ReviewError):
            scan(named)
        self.assertEqual(scan(live)["state"], "clean")
        self.assertEqual(len(self.reg.public()), 2)

    def test_map_is_bound_to_the_selected_content(self):
        row = self.reg.register(self.repo, "HEAD~", spec=[FLOW])
        mapped = scan(row, detail=True)
        self.assertEqual(len(mapped["model"]["routes"]), 1)
        self.assertNotIn("return abs", next(self.home.glob("*.json")).read_text())
        self.file("math.py", "new content\n")
        refreshed = scan(row, detail=True)
        self.assertTrue(refreshed["stale"])
        self.assertEqual(refreshed["model"]["refs"], {})
        self.assertNotIn("return abs", json.dumps(refreshed))

    def test_concurrent_registration_restart_and_dismissal(self):
        cmd = [sys.executable, "-I", "-B", "-S", str(CLI.with_name("dashboard.py")), "add"]
        def register(_):
            return subprocess.check_output(cmd, env=dict(os.environ, PEEKCUB_HOME=str(self.home)),
                                           cwd=self.repo, timeout=20)
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(len(set(pool.map(register, range(3)))), 1)
        old, = Registry(self.home).public()
        self.assertTrue(self.reg.dismiss(old["id"]))
        self.assertEqual(Registry(self.home).public(), [])
        new = self.reg.register(self.repo)
        self.assertFalse(self.reg.dismiss(old["id"]))
        self.assertNotEqual(old["id"], new["id"])
        self.assertEqual(self.reg.get(new["id"]), new)


class ServeCliTests(DashboardCase):
    def run_dashboard(self, *args, origin=None):
        cmd = [sys.executable, "-I", "-S", "-B", str(CLI.with_name("dashboard.py")), *args]
        env = dict(os.environ, PEEKCUB_HOME=str(self.home))
        if origin is None:
            return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=10)
        with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
            try:
                self.assertIn("private link locally", proc.stdout.readline())
                address, token = proc.stdout.readline().strip().split("/#")
                if origin:
                    self.assertEqual(address, origin)
                else:
                    self.assertRegex(address, r"^http://127\.0\.0\.1:[1-9][0-9]*$")
                conn = http.client.HTTPConnection(address.removeprefix("http://"), timeout=5)
                try:
                    conn.request("POST", "/api/stop", headers={
                        "Origin": address, "Authorization": "Bearer " + token,
                    })
                    with conn.getresponse() as resp:
                        self.assertEqual(resp.status, 200)
                        resp.read()
                finally:
                    conn.close()
                self.assertEqual(proc.wait(timeout=5), 0)
                return token
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=5)

    def test_implicit_and_explicit_serve_restart_on_the_same_port_with_new_token(self):
        origin = f"http://127.0.0.1:{DEFAULT_PORT}"
        self.assertNotEqual(self.run_dashboard(origin=origin), self.run_dashboard("serve", origin=origin))

    def test_ephemeral_port_is_explicit_and_invalid_values_fail(self):
        self.assertTrue(self.run_dashboard("serve", "--port", "0", origin=""))
        for bad in ("-1", "65536", "auto"):
            result = self.run_dashboard("serve", "--port", bad)
            self.assertEqual(result.returncode, 2)
            self.assertIn("port must be an integer", result.stderr)

    def test_serve_honors_a_free_port_override(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        self.assertTrue(self.run_dashboard("serve", "--port", str(port), origin=f"http://127.0.0.1:{port}"))

    def test_occupied_override_fails_without_silently_choosing_another_port(self):
        with socket.socket() as listener:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = str(listener.getsockname()[1])
            result = self.run_dashboard("serve", "--port", port)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Cannot listen on 127.0.0.1:" + port, result.stderr)
        self.assertIn("serve --port PORT", result.stderr)
        self.assertNotIn("/#", result.stdout)


class SessionTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.row = self.reg.register(self.repo, "HEAD~")
        self.path = "/api/reviews/" + self.row["id"]
        self.server = Dashboard(self.reg, port=0)
        self.thread = Thread(target=self.server.run)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.stopping.set()
        self.thread.join(timeout=4)
        self.server.server_close()
        self.assertFalse(self.thread.is_alive())

    def fetch(self, path, method="GET", **overrides):
        headers = {"Authorization": "Bearer " + self.server.token, "Origin": self.server.origin}
        headers.update(overrides)
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=8)
        try:
            conn.request(method, path, headers=headers)
            resp = conn.getresponse()
            self.assertEqual(resp.getheader("Cache-Control"), "no-store")
            self.assertEqual(resp.getheader("Referrer-Policy"), "same-origin")
            self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))
            return resp.status, resp.read()
        finally:
            conn.close()

    def test_public_shell_is_inert_without_its_private_key(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        status, shell = self.fetch("/", Authorization="")
        self.assertEqual(status, 200)
        self.assertNotIn(self.server.token.encode(), shell)
        self.assertNotIn(self.row["id"].encode(), shell)
        self.assertNotIn(b"math.py", shell)
        js = shell.split(b"<script>", 1)[1].split(b"</script>", 1)[0]
        self.assertIn(b"sha256-" + base64.b64encode(sha256(js).digest()), shell)
        self.assertIn(b"connect-src 'self'", shell)
        for args in [dict(Authorization=""), dict(Host="localhost"), dict(Origin="null"),
                     {"Sec-Fetch-Site": "cross-site"}]:
            self.assertEqual(self.fetch(self.path, "DELETE", **args)[0], 403)
            self.assertEqual(self.fetch(self.path + "/view", **args)[0], 403)
        self.assertEqual(self.fetch("/api/reviews", "POST")[0], 404)
        self.assertEqual(self.fetch("/SKILL.md")[0], 404)
        self.assertEqual(self.fetch("/api/stop", "POST", Authorization="bad")[0], 403)
        self.assertEqual(len(self.reg.public()), 1)

    def test_rename_updates_list_without_invalidating_open_review(self):
        prior = json.loads(self.fetch(self.path+"/view")[1])
        title = "Fix <totals> & rounding"
        updated = self.reg.register(self.repo, title=title)
        entry, = json.loads(self.fetch("/api/reviews")[1])
        self.assertEqual(entry["label"], title)
        self.assertEqual(entry["id"], self.row["id"])
        self.assertEqual(entry["binding"], self.row["binding"])
        self.assertEqual(updated["revision"], self.row["revision"])
        result = json.loads(self.fetch(self.path+"/view", **{"X-PeekCub-Version":prior["version"]})[1])
        self.assertNotIn("model", result)
        self.assertNotIn(title.encode(), self.fetch("/")[1])

    def test_summary_detail_dismiss_and_stop(self):
        status, items = self.fetch("/api/reviews")
        self.assertEqual(status, 200)
        self.assertNotIn(b"math.py", items)
        self.assertNotIn(str(self.repo).encode(), items)
        status, summary = self.fetch(self.path)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(summary)["count"], 3)
        self.assertNotIn(b"math.py", summary)
        status, view = self.fetch(self.path + "/view")
        self.assertEqual(status, 200)
        self.assertIn(b"math.py", view)
        self.assertIn(b"hidden-one", view)
        self.assertNotIn(b"hidden-three", view)
        version = json.loads(view)["version"]
        self.assertNotIn("model", json.loads(self.fetch(self.path+"/view", **{"X-PeekCub-Version": version})[1]))
        self.file("math.py", "another edit\n")
        self.assertIn("model", json.loads(self.fetch(self.path+"/view", **{"X-PeekCub-Version": version})[1]))
        self.assertEqual(self.fetch(self.path, "DELETE")[0], 200)
        self.assertEqual(self.fetch(self.path + "/view")[0], 404)
        self.assertEqual(self.fetch("/api/stop", "POST")[0], 200)
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive())

    def test_proposal_and_live_review_share_a_private_session(self):
        row = self.reg.propose(self.repo, "Preview", "math.py:2\n  + def normalize(value):")
        url = "/api/reviews/" + row["id"]
        self.assertEqual(self.fetch(url + "/view", Authorization="")[0], 403)
        self.assertNotIn(b"math.py", self.fetch("/api/reviews")[1])
        summary = json.loads(self.fetch(url)[1])
        self.assertEqual((summary["state"], summary["count"]), ("proposal", 2))
        self.assertNotIn("model", summary)
        self.assertIn(b"def compute", self.fetch(url + "/view")[1])
        known = {"X-PeekCub-Version": summary["version"]}
        self.assertEqual(json.loads(self.fetch(url + "/view", **known)[1]), summary)
        self.reg.propose(self.repo, "Preview", "math.py:2 -> def check(x):")
        self.assertIn(b"def check", self.fetch(url + "/view", **known)[1])
        self.assertEqual(self.fetch(url, "DELETE")[0], 200)
        self.assertEqual(self.fetch(self.path + "/view")[0], 200)

    def test_dashboard_remains_available_after_an_hour_without_requests(self):
        monotonic = time.monotonic
        with patch("dashboard.time", wraps=time) as clock:
            clock.monotonic.side_effect = lambda: monotonic() + 3600
            self.thread.join(timeout=1.5)
            self.assertTrue(self.thread.is_alive())
            status, items = self.fetch("/api/reviews")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(items)[0]["id"], self.row["id"])

    def test_reregister_during_read_is_not_dismissal(self):
        def mutate(record, **kw):
            self.reg.register(self.repo, include=["planned.py"])
            return scan(record, **kw)
        with patch("dashboard.scan", side_effect=mutate):
            status, result = self.fetch(self.path)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(result)["state"], "updating")
        self.assertEqual(self.fetch(self.path)[0], 200)


if __name__ == "__main__":
    unittest.main()
