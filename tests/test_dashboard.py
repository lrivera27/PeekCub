"""Exercise the local HTTP boundary and Git checks in disposable repositories."""
import base64
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

CLI = Path(__file__).resolve().parents[1] / "scripts" / "server.py"
sys.path.insert(0, str(CLI.parent))
import local_git
from dashboard import Dashboard
from live_git import scan
from local_git import ReviewError
from worktrees import Worktrees

MARKUP = '</ScRiPt><example> "Ω"'


class RepoCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.store = self.repo / ".git"
        self.git("init", "-q", "--template=")
        self.file("math.py", "# hidden-one\ndef compute(x):\n    x += 1\n    return x\n# hidden-two\n")
        self.file("util.py", "# hidden-three\n\ndef normalize(x):\n    return abs(x)\n# hidden-four\n")
        self.file("gone.txt", "deleted text\n")
        self.commit("Base")
        self.file("math.py", "# hidden-one\ndef compute(x, y):\n    x += 1\n    x = normalize(x+y)\n    return x\n# hidden-two\n")
        self.file("new text.txt", MARKUP)
        (self.repo / "gone.txt").unlink()
        self.commit("Change")

    def file(self, name, text):
        (self.repo / name).write_bytes(text.encode())

    def git(self, *args):
        env = local_git.git_environment()
        for role in ("AUTHOR", "COMMITTER"):
            for key, default in (("NAME", "Local fixture"), ("EMAIL", "fixture@example.invalid")):
                variable = "GIT_" + role + "_" + key
                env[variable] = os.environ.get(variable, default)
        return subprocess.check_output(["git", "-c", "core.autocrlf=false",
                                        "-c", "core.hooksPath="+os.devnull, *args],
                                       cwd=self.repo, env=env)

    def commit(self, subject):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)


class DashboardCase(RepoCase):
    def setUp(self):
        super().setUp()
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.home = Path(state.name) / "state"
        isolation = patch.dict(os.environ, {"HOME": state.name, "XDG_CONFIG_HOME": state.name})
        isolation.start()
        self.addCleanup(isolation.stop)

    def browser_tools(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Optional browser check needs Playwright")
        binary = shutil.which("chromium") or shutil.which("google-chrome")
        edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
        if not binary and not edge.exists():
            self.skipTest("Chromium unavailable")
        return expect, sync_playwright, binary or str(edge)

    def checkout(self):
        trees = Worktrees([self.repo])
        row, = trees.public()
        return trees.get(row["id"])


class GitSafetyTests(DashboardCase):
    def test_linked_parent_is_detected_before_git_reads_working_files(self):
        folder = self.repo / "src"
        folder.mkdir()
        self.file("src/file.txt", "tracked\n")
        self.commit("Tracked folder")
        row = self.checkout()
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
        row = self.checkout()
        self.file("math.py", "same")
        first = scan(row, detail=True)
        self.assertEqual(first["model"]["diff"][0]["noNewline"], [False, True])
        self.file("math.py", "same\n")
        self.assertNotEqual(first["version"], scan(row, detail=True)["version"])

    def test_type_change_does_not_shift_the_next_file(self):
        oid = self.git("rev-parse", "HEAD:math.py").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", "120000," + oid + ",math.py")
        self.file("util.py", "new utility\n")
        self.git("add", "util.py")
        row = self.checkout()
        changed, text = scan(row, detail=True, scope="staged")["model"]["diff"]
        self.assertEqual(changed["kind"], "T")
        self.assertTrue(changed["note"])
        self.assertEqual(text["path"], "util.py")
        self.assertEqual(text["edits"][0][-1][0], "new utility")

    def test_same_path_replacement_cannot_inherit_a_worktree_id(self):
        row = self.checkout()
        relocated = self.home.parent / "relocated"
        self.repo.rename(relocated)
        shutil.copytree(relocated, self.repo)
        self.file("later.txt", "belongs to a different checkout")
        with self.assertRaisesRegex(ReviewError, "replaced"):
            scan(row, detail=True)
        self.assertNotEqual(row["identity"], self.checkout()["identity"])

    def test_user_ignore_sources_and_config_overrides_fail_closed(self):
        self.file("local.txt", "private")
        row = self.checkout()
        global_config = self.home.parent / ".gitconfig"
        global_config.write_text("[core]\n    excludesFile = outside\n")
        self.assertTrue(scan(row)["skipped"])
        global_config.unlink()
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(global_config)):
            self.assertTrue(scan(row)["skipped"])
        self.assertEqual(scan(row)["count"], 1)

    def test_cached_settings_do_not_hide_new_filters_or_same_size_edits(self):
        row = self.checkout()
        memo = {}
        self.file("math.py", "one")
        first = scan(row, memo=memo, detail=True)
        self.file("math.py", "two")
        self.assertNotEqual(scan(row, memo=memo, detail=True)["version"], first["version"])
        self.git("config", "filter.fixture.clean", "ignored")
        with self.assertRaisesRegex(ReviewError, "filters"):
            scan(row, memo=memo)

    def test_index_only_edit_and_gitlink_metadata_are_visible(self):
        row = self.checkout()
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
        self.git("update-index", "--add", "--cacheinfo", "160000," + self.git("rev-parse", "HEAD").decode().strip() + ",nested")
        gitlink = scan(row, detail=True)
        self.assertEqual(gitlink["count"], 1)
        self.assertIn("Submodule", gitlink["model"]["diff"][0]["note"])

    def test_binary_or_non_utf8_files_do_not_hide_text_changes(self):
        row = self.checkout()
        self.file("math.py", "text change\n")
        (self.repo / "util.py").write_bytes(b"\xff\n")
        (self.repo / "blob.bin").write_bytes(b"\x00private")
        result = scan(row, detail=True)
        self.assertEqual(result["count"], 3)
        self.assertEqual(sum(bool(f.get("note")) for f in result["model"]["diff"]), 2)
        self.assertNotIn("private", json.dumps(result))

    def test_clean_filters_are_not_invoked(self):
        row = self.checkout()
        self.file(".gitattributes", "*.py filter=fixture\n")
        self.file("math.py", "save")
        for key in ("clean", "process"):
            name = "filter.fixture." + key
            self.git("config", name, "echo invoked > filter-ran")
            with self.assertRaisesRegex(ReviewError, "filters"):
                scan(row)
            self.assertFalse((self.repo / "filter-ran").exists())
            self.git("config", "--unset", name)


class ServeCliTests(DashboardCase):
    def run_dashboard(self, *args, origin=None):
        cmd = [sys.executable, "-I", "-S", "-B", str(CLI), "--no-browser", "--no-update-check", *args]
        env = dict(os.environ, LOCALAPPDATA=str(self.home), XDG_CONFIG_HOME=str(self.home))
        if origin is None:
            return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=10)
        with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
            try:
                self.assertIn("Private local session", proc.stdout.readline())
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

    def test_default_port_and_new_token_on_restart(self):
        self.assertNotEqual(self.run_dashboard(origin=""), self.run_dashboard(origin=""))

    def test_ephemeral_port_is_explicit_and_invalid_values_fail(self):
        self.assertTrue(self.run_dashboard("--port", "0", origin=""))
        for bad in ("-1", "65536", "auto"):
            result = self.run_dashboard("--port", bad)
            self.assertEqual(result.returncode, 2)
            self.assertIn("port must be an integer", result.stderr)

    def test_serve_honors_a_free_port_override(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        self.assertTrue(self.run_dashboard("--port", str(port), origin=f"http://127.0.0.1:{port}"))

    def test_occupied_override_fails_without_silently_choosing_another_port(self):
        with socket.socket() as listener:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = str(listener.getsockname()[1])
            result = self.run_dashboard("--port", port)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Could not start the local PeekCub session", result.stdout)
        self.assertNotIn("/#", result.stdout)


class SessionTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.server = Dashboard(roots=[self.repo])
        self.row, = self.server.list_trees()
        self.path = "/api/worktrees/" + self.row["id"]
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
            self.assertEqual(self.fetch("/api/updates", "POST", **args)[0], 403)
            self.assertEqual(self.fetch(self.path + "/view", **args)[0], 403)
        self.assertEqual(self.fetch("/api/unknown", "POST")[0], 404)
        self.assertEqual(self.fetch("/math.py")[0], 404)
        self.assertEqual(self.fetch("/api/stop", "POST", Authorization="bad")[0], 403)
        self.assertEqual(len(self.server.list_trees()), 1)
