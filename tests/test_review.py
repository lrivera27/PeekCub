"""Run with python -I -S -B tests/test_review.py. Uses only local synthetic data."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "peekcub.py"
sys.path.insert(0, str(CLI.parent))
import local_git

MARKUP = '</ScRiPt><example> "Ω"'
FLOW = {"title": "Compute via normalize", "steps": [
    {"name": "compute", "file": "math.py", "before": [2, 4], "after": [2, 5]},
    {"name": "normalize", "file": "util.py", "after": [3, 4], "parent": 0, "call": 4}
]}


class RepoCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.store = self.repo / ".git"
        self.preview = self.store / "peekcub.html"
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


class ReviewTests(RepoCase):
    def run_cli(self, *args, data=None, ok=True, env=None):
        result = subprocess.run([sys.executable, "-I", "-S", "-B", str(CLI), *args],
                                cwd=self.repo, env=env, capture_output=True,
                                input=json.dumps(data).encode() if data else b"", timeout=30)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertNotIn(b"hidden-", result.stdout + result.stderr)
        return result

    def model(self):
        html = self.preview.read_text(encoding="utf-8")
        self.assertNotIn("hidden-three", html)
        self.assertNotIn("hidden-four", html)
        self.assertNotIn("hidden-binary", html)
        self.assertNotIn(MARKUP, html)
        self.assertEqual(html.lower().count("</script>"), 2)
        self.assertIn("connect-src 'none'", html)
        js = html.split("<script>", 1)[1].split("</script>", 1)[0]
        digest = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
        self.assertIn("script-src 'sha256-" + digest + "'", html)
        return json.loads(re.search(r'id="snapshot">(.*?)</script>', html).group(1))

    def test_full_changed_files_but_only_selected_unchanged_functions_are_retained(self):
        self.run_cli("HEAD~", "HEAD", "--map", data=FLOW)
        model = self.model()
        self.assertEqual(model["context"][0]["rows"], [[3, 3, "def normalize(x):"], [4, 4, "    return abs(x)"]])
        files = {f["path"]: f for f in model["diff"]}
        self.assertEqual(files["math.py"]["rows"], [[1, 1, "# hidden-one"], [2, 2, "def compute(x):", "def compute(x, y):"],
            [3, 3, "    x += 1"], [0, 4, "    x = normalize(x+y)"], [4, 5, "    return x"], [5, 6, "# hidden-two"]])
        self.assertEqual(files["new text.txt"]["rows"], [[0, 1, MARKUP]])
        self.assertEqual(files["gone.txt"]["rows"], [[1, 0, "deleted text"]])
        self.assertEqual(self.git("status", "--porcelain"), b"")
        self.assertEqual(list(self.store.glob("peekcub*")), [self.preview])
        if os.name != "nt":
            self.assertEqual(self.preview.stat().st_mode & 0o777, 0o600)
        self.run_cli("HEAD~")
        self.assertEqual(self.model()["context"], [])
        self.assertNotIn("return abs", self.preview.read_text(encoding="utf-8"))
        self.assertIn("x += 1", self.preview.read_text(encoding="utf-8"))
        self.run_cli("--clear")
        self.run_cli("--clear")
        self.assertFalse(self.preview.exists())

    def test_failures_preserve_previous_preview(self):
        self.run_cli("HEAD~")
        old = self.preview.read_bytes()
        self.run_cli("HEAD~", "--map", data={"title": "bad", "steps": [
            {**FLOW["steps"][0], "file": "../other.py"}]}, ok=False)
        self.run_cli("1" * 40, ok=False)
        with patch("os.replace", side_effect=OSError):
            with self.assertRaises(OSError):
                local_git.publish(self.store, b"interrupted")
        self.assertEqual(self.preview.read_bytes(), old)
        self.assertEqual(list(self.store.glob("peekcub*")), [self.preview])

    def test_clear_after_interruption_keeps_unrelated_files(self):
        self.run_cli("HEAD~")
        script = """
import os, sys
sys.path.insert(0, sys.argv[1])
import local_git
os.replace = lambda *args: os._exit(42)
local_git.publish(local_git.local_repo(), b"synthetic")
"""
        stopped = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", script, str(CLI.parent)],
                                 cwd=self.repo, timeout=10)
        self.assertEqual(stopped.returncode, 42)
        leftover, = self.store.glob("peekcub-*/review")
        self.assertTrue(leftover.read_bytes().endswith(b"synthetic"))
        unrelated = self.store / "peekcub-unowned1" / "review"
        unrelated.parent.mkdir()
        unrelated.write_bytes(b"keep")
        self.run_cli("--clear")
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertFalse(leftover.parent.exists())
        self.assertFalse(self.preview.exists())

    def test_does_not_read_a_configured_diff_order_file(self):
        self.git("config", "diff.orderFile", str(self.repo.parent / "absent-order-file"))
        self.run_cli("HEAD~")
        self.assertEqual(len(self.model()["diff"]), 3)

    def test_rejects_unused_call_data_and_excessive_input(self):
        for payload in ({"private": "hidden-instructions"}, float("nan")):
            self.run_cli("HEAD~", "--map", data={**FLOW, "steps": [
                {**FLOW["steps"][0], "call": payload}]}, ok=False)
        repo = local_git.Repository(self.store)
        repo.remaining = 16
        with self.assertRaisesRegex(local_git.ReviewError, "exceeds"):
            repo.commit("HEAD")
        self.assertFalse(self.preview.exists())

    def test_unowned_or_linked_destination_is_refused(self):
        self.preview.write_bytes(b"another file")
        self.run_cli("HEAD~", ok=False)
        self.run_cli("--clear", ok=False)
        self.assertEqual(self.preview.read_bytes(), b"another file")
        self.preview.unlink()
        target = self.repo / "private"
        target.write_bytes(local_git.MARKER + b"original")
        os.link(target, self.preview)
        self.run_cli("HEAD~", ok=False)
        self.run_cli("--clear", ok=False)
        self.assertEqual(self.preview.read_bytes(), target.read_bytes())

    def test_inherited_git_settings_are_not_used(self):
        trace = self.repo / "trace"
        env = dict(os.environ, GIT_DIR=str(self.repo / "invalid"), GIT_TRACE=str(trace),
                   GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="protocol.allow",
                   GIT_CONFIG_VALUE_0="always", GIT_ALLOW_PROTOCOL="file")
        self.run_cli("HEAD~", env=env)
        self.assertFalse(trace.exists())
        self.assertEqual(local_git.git_environment()["GIT_ALLOW_PROTOCOL"], "")

    def test_alternate_stores_and_config_includes_are_rejected(self):
        alternate = self.store / "objects" / "info" / "alternates"
        alternate.parent.mkdir(exist_ok=True)
        alternate.write_bytes(b"missing")
        self.run_cli("HEAD~", ok=False)
        alternate.unlink()
        self.git("config", "include.path", "local-only")
        self.run_cli("HEAD~", ok=False)
        self.assertFalse(self.preview.exists())

    def test_wrong_root_and_invalid_map_do_not_write(self):
        self.run_cli("HEAD~", "--map", data={**FLOW, "steps": [
            FLOW["steps"][0], {**FLOW["steps"][1], "call": 3}]}, ok=False)
        self.assertFalse(self.preview.exists())
        nested = self.repo / "nested"
        nested.mkdir()
        (nested / ".git").write_text("gitdir: ../.git\n")
        with patch("pathlib.Path.cwd", return_value=nested):
            with self.assertRaises(local_git.ReviewError):
                local_git.local_repo()

    def test_transport_denied_even_for_local_remote_and_partial_clone_rejected(self):
        # Neither leg of this test names a network address.
        self.git("config", "protocol.file.allow", "always")
        repo = local_git.Repository(self.store)
        check = subprocess.run([repo.git, "ls-remote", self.repo.as_uri()], cwd=self.repo,
                               env=local_git.git_environment(), capture_output=True)
        self.assertIn(b"transport 'file' not allowed", check.stderr)
        with self.assertRaises(local_git.ReviewError):
            repo.read("ls-remote", self.repo.as_uri())
        self.git("config", "remote.origin.url", str(self.repo / "absent"))
        self.git("config", "remote.origin.promisor", "true")
        result = self.run_cli("HEAD~", ok=False)
        self.assertIn(b"Partial clones", result.stderr)
        self.assertFalse(self.preview.exists())

    def test_binary_and_empty_changes_do_not_get_fabricated_source(self):
        self.file("empty", "")
        (self.repo / "binary").write_bytes(b"\0hidden-binary")
        self.commit("More types")
        self.run_cli("HEAD~")
        self.assertTrue(all(f["note"] and not f["rows"] for f in self.model()["diff"]))


if __name__ == "__main__":
    unittest.main()
