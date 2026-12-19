"""Local-only Git limits still apply even with application updates enabled."""
import os
import subprocess
from unittest.mock import patch

from test_dashboard import DashboardCase
from live_git import scan, target
from local_git import ReviewError, git_environment


class ReviewTests(DashboardCase):
    def test_does_not_read_a_configured_diff_order_file(self):
        self.git("config", "diff.orderFile", str(self.repo.parent / "absent-order-file"))
        self.file("util.py", "hello\n")
        self.assertEqual(scan(self.checkout(), detail=True)["count"], 1)

    def test_inherited_git_settings_are_not_used(self):
        trace = self.repo / "trace"
        with patch.dict(os.environ, GIT_DIR=str(self.repo / "invalid"), GIT_TRACE=str(trace),
                        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="protocol.allow",
                        GIT_CONFIG_VALUE_0="always", GIT_ALLOW_PROTOCOL="file"):
            self.assertEqual(scan(self.checkout())["state"], "clean")
            self.assertFalse(trace.exists())
            self.assertEqual(git_environment()["GIT_ALLOW_PROTOCOL"], "")

    def test_alternate_stores_and_config_includes_are_rejected(self):
        alternate = self.store / "objects" / "info" / "alternates"
        alternate.parent.mkdir(exist_ok=True)
        alternate.write_bytes(b"missing")
        with self.assertRaises(ReviewError):
            target(self.repo)
        alternate.unlink()
        self.git("config", "include.path", "local-only")
        with self.assertRaises(ReviewError):
            target(self.repo)

    def test_transport_denied_even_for_local_remote_and_partial_clone_rejected(self):
        self.git("config", "protocol.file.allow", "always")
        repo, _, _ = target(self.repo)
        check = subprocess.run([repo.git, "ls-remote", self.repo.as_uri()], cwd=self.repo,
                               env=git_environment(), capture_output=True)
        self.assertIn(b"transport 'file' not allowed", check.stderr)
        with self.assertRaises(ReviewError):
            repo.read("ls-remote", self.repo.as_uri())
        self.git("config", "remote.origin.url", str(self.repo / "absent"))
        self.git("config", "remote.origin.promisor", "true")
        with self.assertRaisesRegex(ReviewError, "Partial clones"):
            target(self.repo)

    def test_binary_and_empty_changes_do_not_get_fabricated_source(self):
        self.file("empty", "")
        (self.repo / "binary").write_bytes(b"\0hidden-binary")
        result = scan(self.checkout(), detail=True)
        self.assertEqual(result["count"], 2)
        self.assertTrue(all(f["note"] and "edits" not in f for f in result["model"]["diff"]))
