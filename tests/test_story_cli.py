"""Run agent commands against a disposable Stories database and real Git checkouts."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

from build_app import build
from dashboard import Dashboard
from local_git import ReviewError
from stories import StoryStore
from test_dashboard import DashboardCase
from test_portable import running


class StoryCommandTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.archive = self.home.parent / "Reader's $tools" / "PeekCub.pyzw"
        self.archive.parent.mkdir()
        build(self.archive)
        self.env = dict(os.environ, LOCALAPPDATA=str(self.home), XDG_CONFIG_HOME=str(self.home))
        self.store = StoryStore(self.home / "PeekCub" / "stories.sqlite3")
        self.addCleanup(self.store.close)

    def run_story(self, *args, code=0, source=False, cwd=None):
        app = Path(__file__).resolve().parents[1] / "scripts" / "server.py" if source else self.archive
        process = subprocess.run([sys.executable, "-I", "-S", "-B", str(app), "story", *args],
                                 cwd=cwd or self.repo, env=self.env, capture_output=True,
                                 encoding="utf8", timeout=25)
        self.assertEqual(process.returncode, code, process.stderr)
        self.assertNotIn("Traceback", process.stderr)
        if code:
            self.assertEqual(process.stdout, "")
            return process.stderr
        self.assertEqual(process.stderr, "")
        return process.stdout

    def command(self, *args, **options):
        return json.loads(self.run_story(*args, "--json", **options))

    def test_edit_changes_only_supplied_fields_and_preserves_the_slice(self):
        self.file("math.py", "limit = 7\n")
        self.commit("Third")
        root = self.git("rev-parse", "HEAD~2").decode().strip()
        parent = self.git("rev-parse", "HEAD^").decode().strip()
        tip = self.git("rev-parse", "HEAD").decode().strip()
        self.command("add", "Checkout", "--label", "Draft")
        item = self.command("add", "Checkout", "--commit", parent, "--label", "Retry")
        key = item["id"]
        recent = self.command("commits", key, cwd=self.home)
        self.assertIn(tip, [entry["oid"] for entry in recent])
        self.command("edit", key, "--commit", tip, "--position", "1", source=True, cwd=self.home)
        row = self.command("list")[0]["slices"][0]
        self.assertEqual((row["baseline"], row["tip"], row["id"], row["title"]), (root, tip, key, "Retry"))
        self.command("edit", key, "--first-parent", "--label", "Revisión")
        self.assertEqual(self.command("add", "Checkout", "--commit", tip), dict(item, added=False))
        row = self.store.list()[0]["slices"][0]
        self.assertEqual((row["baseline"], row["tip"], row["title"]), (parent, tip, "Revisión"))
        self.command("edit", key, "--first-parent", "--commit", root)
        self.assertTrue(self.store.list()[0]["slices"][0]["initial"])
        self.command("edit", key, "--commit", tip)
        self.assertEqual(self.store.get(key)[0]["baseline"], parent)

    def test_invalid_edit_cannot_change_a_label_position_or_review(self):
        pin = self.command("add", "Checkout", "--commit", "HEAD")["id"]
        self.command("add", "Checkout", "--commit", "HEAD^")
        version = self.command("show", pin)["version"]
        self.command("review", pin, "--version", version)
        before = self.store.list()
        self.assertTrue(before[0]["slices"][0]["reviewed"])
        for options in [("--commit", "HEAD^", "--first-parent"), ("--base", "HEAD"),
                        ("--position", "10"), ("--commit", "unknown")]:
            with self.subTest(options=options):
                self.assertIn("error", self.command("edit", pin, "--label", "Not saved", *options, code=1))
                self.assertEqual(self.store.list(), before)
        self.command("edit", pin, "--label", "Updated")
        self.assertTrue(self.command("show", pin)["reviewed"])
        self.command("review", pin, "--clear")
        self.assertFalse(self.command("show", pin)["reviewed"])

    def test_live_show_observes_each_stage_and_only_prints_requested_changed_lines(self):
        self.file(".gitignore", "ignored.txt\n")
        self.file("limit.py", "# private context\nlimit = 3\n")
        self.commit("Limits")
        folder = self.home.parent / "draft checkout"
        self.git("worktree", "add", "-qb", "draft", str(folder))
        (folder / "nested").mkdir()
        key = self.command("add", "Retry", "--worktree", str(folder / "nested"))["id"]
        path = folder / "limit.py"
        path.write_bytes(b"# private context\nlimit = 4\n")
        self.git("-C", str(folder), "add", "limit.py")
        path.write_bytes(b"# private context\nlimit = 5\n")
        (folder / "ignored.txt").write_bytes(b"never print this\n")
        (folder / "new.txt").write_bytes(b"new content\n")
        index = Path(self.git("-C", str(folder), "rev-parse", "--absolute-git-dir").decode().strip()) / "index"
        original = index.read_bytes()
        data = self.command("show", key, cwd=self.home)
        self.assertEqual((data["count"], data["added"], data["removed"], data["staged"]), (2, 2, 1, 1))
        self.assertEqual({f["path"] for f in data["files"]}, {"limit.py", "new.txt"})
        self.assertNotIn("limit = ", str(data))
        for scope, old, new in [("saved", 3, 5), ("staged", 3, 4), ("unstaged", 4, 5)]:
            with self.subTest(scope=scope):
                result = self.command("show", key, "--scope", scope, "--file", "limit.py")
                self.assertNotIn("version", result)
                self.assertNotIn("private context", str(result))
                self.assertNotIn("new content", str(result))
                self.assertEqual(result["files"][0]["hunks"], [
                    dict(before=2, after=2, removed=[f"limit = {old}"], added=[f"limit = {new}"])])
        for name in ("ignored.txt", "../limit.py", ".git/config"):
            error = self.command("show", key, "--file", name, code=1)
            self.assertIn("Path not found", error["error"])
            self.assertNotIn("never print", str(error))
        self.assertEqual(index.read_bytes(), original)

    def test_blocked_file_keeps_the_review_incomplete_without_showing_its_contents(self):
        self.file("other", "reviewable\n")
        key = self.command("add", "Limits")["id"]
        before = self.command("show", key)["version"]
        outside = self.home.parent / "external"
        outside.write_bytes(b"keep this private")
        os.link(outside, self.repo / "linked")
        data = self.command("show", key, "--file", "linked")
        self.assertEqual(data["blocked"], 1)
        self.assertNotIn("version", data)
        self.assertNotIn("keep this private", str(data))
        report = self.run_story("show", key)
        self.assertIn("Incomplete review", report)
        self.assertNotIn("keep this private", report)
        self.assertIn("incomplete", self.command("review", key, "--version", before, code=1)["error"])
        self.assertIsNone(self.store.get(key)[1])

    def test_live_review_requires_the_current_complete_version(self):
        key = self.command("add", "Live")["id"]
        self.assertNotIn("version", self.command("show", key))
        self.file("amount.txt", "5\n")
        first = self.command("show", key)["version"]
        self.file("amount.txt", "7\n")
        self.assertIn("changed", self.command("review", key, "--version", first, code=1)["error"])
        current = self.command("show", key)
        self.assertFalse(current["reviewed"])
        self.command("review", key, "--version", current["version"])
        self.assertTrue(self.command("show", key)["reviewed"])
        ref, _ = self.store.get(key)
        self.command("edit", key, "--base", "HEAD^", "--label", "New base")
        self.assertFalse(self.command("show", key)["reviewed"])
        with self.assertRaisesRegex(ReviewError, "comparison changed"):
            self.store.edit("review", key, current["version"], reviewed_source=ref)
        self.assertIn("live slice", self.command("edit", key, "--commit", "HEAD", code=1)["error"])
        self.assertEqual(self.command("add", "Live")["id"], key)

    def test_whole_story_actions_are_distinct_from_slice_actions(self):
        item = self.command("add", "Payments", "--label", "Current")
        story = item["story"]
        self.assertIn(story, self.run_story("list"))
        self.assertIn("rename-story", self.command("rename", story, "New", code=1)["error"])
        self.command("rename-story", story, "New")
        self.assertEqual(self.store.list()[0]["title"], "New")
        self.assertIn("--confirm", self.run_story("delete-story", story, code=2))
        self.assertIsNotNone(self.store.get(item["id"]))
        self.command("delete-story", story, "--confirm")
        self.assertEqual(self.store.list(), [])
        self.assertTrue((self.repo / "math.py").is_file())

    def test_moved_worktree_keeps_the_pin_and_reports_how_to_restore_the_live_slice(self):
        parent = self.home.parent.resolve()
        draft = parent / "draft"
        moved = parent / "moved"
        self.git("worktree", "add", "-qb", "draft", str(draft))
        live = self.command("add", "Checkout", "--worktree", str(draft))["id"]
        pin = self.command("add", "Checkout", "--worktree", str(draft), "--commit", "HEAD")["id"]
        original = self.store.list()
        self.assertEqual(draft.resolve().parent, parent)
        self.assertEqual(moved.resolve().parent, parent)
        self.git("worktree", "move", str(draft), str(moved))
        for action in [("show", live), ("commits", live), ("edit", live, "--base", "HEAD^")]:
            with self.subTest(command=action[0]):
                error = self.command(*action, code=1)["error"]
                self.assertIn("saved checkout", error)
                self.assertIn("--worktree", error)
                self.assertNotIn(str(draft), error)
        self.assertEqual(self.command("show", pin)["count"], 3)
        self.assertEqual(self.store.list(), original)

    def test_export_uses_shell_quoting_and_preserves_an_existing_skill(self):
        path = self.home / ".claude" / "skills" / "peekcub" / "SKILL.md"
        original = self.run_story("skill", "--shell", "bash")
        commands = [shlex.split(line) for line in original.splitlines() if line.startswith("python ")]
        self.assertGreaterEqual(len(commands), 4)
        self.assertTrue(all(c[4] == self.archive.as_posix() for c in commands))
        self.assertIn("story edit", self.run_story("edit", "--help"))
        for _ in range(2):
            self.run_story("skill", "--shell", "bash", "--output", str(path))
            self.assertEqual(path.read_bytes(), original.encode("utf8"))
        path.write_bytes(b"User's customized skill")
        self.assertIn("already exists", self.run_story("skill", "--output", str(path), code=1))
        self.assertEqual(path.read_bytes(), b"User's customized skill")
        self.assertFalse(self.store.path.exists())

    def test_source_and_packaged_edits_reach_an_open_browser(self):
        expect, sync_playwright, binary = self.browser_tools()
        self.file("math.py", "limit = 7\n")
        self.commit("Third")
        item = self.command("add", "Checkout", "--commit", "HEAD")
        key = item["id"]
        app = Dashboard(roots=[self.repo], preferences=self.home / "PeekCub" / "preferences.json")
        app.preferences.values["landing"] = "stories"
        with running(app), sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page()
                page.goto(app.origin + "/#" + app.token)
                find = page.locator
                expect(find(".sliceCount")).to_have_text("1 file")
                version = self.command("show", key)["version"]
                self.command("review", key, "--version", version)
                expect(find(".storyProgress")).to_have_text("1 / 1 reviewed", timeout=10000)
                self.command("edit", key, "--base", "HEAD~2", "--label", "Revised", source=True)
                self.command("rename-story", item["story"], "Ready for review")
                expect(find(".storyTitle")).to_have_text("Ready for review", timeout=10000)
                expect(find(".sliceTitle")).to_have_text("Revised")
                expect(find(".sliceCount")).to_have_text("3 files")
                expect(find(".storyProgress")).to_have_text("0 / 1 reviewed")
                find(".sliceOpen").click()
                expect(find("#storyJump")).to_have_value(key)
                expect(find("#meta")).to_contain_text(self.store.get(key)[0]["baseline"][:10])
            finally:
                browser.close()
