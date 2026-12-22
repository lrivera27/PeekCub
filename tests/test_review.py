"""Local-only Git limits still apply even with application updates enabled."""
import os
import subprocess
from unittest.mock import patch

from test_dashboard import DashboardCase
from live_git import scan, target
from local_git import ReviewError, git_environment, windows_git


class ReviewTests(DashboardCase):
    def test_only_a_matching_installed_git_copy_can_replace_the_windows_launcher(self):
        home = self.home.parent / "Git"
        launcher = home / "cmd" / "git.exe"
        core = home / "mingw64" / "libexec" / "git-core" / "git.exe"
        binary = home / "mingw64" / "bin" / "git.exe"
        for path in (launcher, binary, core):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"fixture")
        # Use inert files and stub Git's directory report. No fixture is run.
        with patch("local_git.git_exec_path", return_value=core.parent):
            self.assertEqual(windows_git(launcher, [self.repo]), core)
            self.assertEqual(windows_git(launcher, [core.parent]), launcher)
            alias = self.home.parent / "alias"
            os.link(core, alias)
            self.assertEqual(windows_git(launcher, [self.repo]), launcher)
            alias.unlink()
            core.write_bytes(b"different")
            self.assertEqual(windows_git(launcher, [self.repo]), launcher)
            core.unlink()
            self.assertEqual(windows_git(launcher, [self.repo]), launcher)
        with patch("local_git.git_exec_path", return_value=self.repo):
            self.assertEqual(windows_git(launcher, [self.repo]), launcher)
        with patch("local_git.git_exec_path", side_effect=OSError):
            self.assertEqual(windows_git(launcher, [self.repo]), launcher)

    def test_concurrent_metadata_reads_share_one_budget_and_fail_as_a_unit(self):
        repo, _, head = target(self.repo)
        commands = dict(index=("ls-files", "--cached", "--stage", "-z"),
                        tree=("ls-tree", "-r", "-z", "--full-tree", "--name-only", head))
        expected = {name: repo.read(*args) for name, args in commands.items()}
        required = sum(map(len, expected.values()))
        repo.metadata_left = required
        self.assertEqual(repo.read_together(**commands), expected)
        self.assertEqual(repo.metadata_left, 0)

        repo.metadata_left = required - 1
        with self.assertRaisesRegex(ReviewError, "more metadata"):
            repo.read_together(**commands)
        for failed in commands:
            with self.subTest(failed=failed), self.assertRaises(ReviewError):
                repo.metadata_left = required
                repo.read_together(**{**commands, failed: ("rev-parse", "--verify", "missing")})
        repo.metadata_left = required
        self.assertEqual(repo.read_together(**commands), expected)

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
