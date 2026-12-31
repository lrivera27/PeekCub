"""Run agent commands against a disposable Stories database and real Git checkouts."""
from contextlib import closing
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

from test_dashboard import DashboardCase
from build_app import build
from dashboard import Dashboard
from local_git import ReviewError
from stories import Story, StoryStore
from test_portable import running


class StoryCommandTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.archive = self.home.parent / "Reader's $tools" / "PeekCub.pyzw"
        self.archive.parent.mkdir()
        build(self.archive)
        self.env = dict(os.environ, LOCALAPPDATA=str(self.home), XDG_CONFIG_HOME=str(self.home))
        self.store = StoryStore(self.home / "PeekCub" / "stories.sqlite3")
        self.addCleanup(self.store.close)

    def run_story(self, *args: str, code: int = 0, source: bool = False, cwd: Path | None = None) -> str:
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

    def command(self, *args: str, **options: object) -> dict[str, object] | list[dict[str, object]]:
        return json.loads(self.run_story(*args, "--json", **options))

    def test_watch_registers_the_editing_checkout_and_keeps_its_original_start(self) -> None:
        # Arrange
        folder = self.home.parent / "separate checkout"
        self.git("worktree", "add", "-qb", "retry", str(folder))
        nested = folder / "src"
        nested.mkdir()
        head = self.git("rev-parse", "HEAD").decode().strip()
        index = Path(self.git("-C", str(folder), "rev-parse", "--absolute-git-dir").decode().strip()) / "index"
        before = index.read_bytes()
        pin = self.command("add", "Checkout", "--commit", "HEAD")
        live = self.command("watch", "Checkout", "--label", "Retries", source=True, cwd=nested)
        self.assertTrue(live["added"])
        self.assertEqual(live["story"], pin["story"])
        self.assertNotEqual(live["id"], pin["id"])
        self.assertEqual(Path(live["worktree"]), folder)
        self.assertEqual((live["branch"], live["baseline"], live["tip"]), ("retry", head, None))
        self.assertEqual((live["state"], live["count"]), ("clean", 0))
        self.assertEqual(index.read_bytes(), before)

        (nested / "new.py").write_bytes(b"limit = 3\n")
        saved = self.command("show", live["id"])
        self.assertEqual([f["path"] for f in saved["files"]], ["src/new.py"])
        self.assertEqual(saved["head"], head)
        self.assertEqual(index.read_bytes(), before)
        self.git("-C", str(folder), "add", "src/new.py")
        self.git("-C", str(folder), "commit", "-qm", "Set limit")
        (nested / "new.py").write_bytes(b"limit = 5\n")
        sut = self.command

        # Act
        again = sut("watch", "checkout", "--worktree", str(folder), "--label", "Another label")

        # Assert
        self.assertFalse(again["added"])
        self.assertEqual((again["title"], again["label"]), ("Checkout", "Retries"))
        self.assertEqual((again["id"], again["baseline"]), (live["id"], head))
        self.assertEqual((again["state"], again["count"]), ("changed", 1))
        self.assertNotEqual(again["head"], head)
        self.assertNotIn("limit = ", str(again))
        self.assertEqual(len(self.command("list")[0]["slices"]), 2)
        self.assertIn("Retries", self.run_story("watch", "Checkout", cwd=folder))

    def test_watch_resumes_an_equivalent_explicit_base_after_head_advances(self) -> None:
        # Arrange
        original = self.command("add", "Changes", "--base", "HEAD", "--label", "Existing")
        live = self.command("watch", "Changes")
        self.assertEqual(live["id"], original["id"])
        self.file("new.txt", "first edit\n")
        self.commit("Progress")
        sut = self.command

        # Act
        resumed = sut("watch", "Changes")

        # Assert
        self.assertEqual(resumed["id"], original["id"])
        self.assertEqual(resumed["baseline"], live["baseline"])
        self.assertEqual((resumed["label"], resumed["count"]), ("Existing", 1))

    def test_exported_first_command_registers_the_current_checkout_without_pinning(self) -> None:
        # Arrange
        instructions = self.run_story("skill", "--shell", "bash")
        command = next(shlex.split(line) for line in instructions.splitlines() if line.startswith("python "))
        self.file("draft.txt", "already here\n")
        sut = subprocess.check_output

        # Act
        live = json.loads(sut([sys.executable, *command[1:]], cwd=self.repo, env=self.env,
                                                  timeout=25, encoding="utf8"))

        # Assert
        self.assertEqual((Path(live["worktree"]), live["tip"], live["count"]), (self.repo, None, 1))
        self.file("draft.txt", "saved again\n")
        now = self.command("show", live["id"], "--file", "draft.txt")
        self.assertEqual(now["files"][0]["hunks"][0]["added"], ["saved again"])
        self.assertEqual(now["head"], live["baseline"])

    def test_watch_keeps_the_empty_tree_through_staging_and_the_first_commit(self) -> None:
        # Arrange
        self.git("switch", "--orphan", "draft", "-q")
        live = self.command("watch", "First draft")
        key = live["id"]
        empty_tree = self.git("hash-object", "-t", "tree", os.devnull).decode().strip()
        self.assertEqual((live["baseline"], live["tip"], live["initial"], live["head"]),
                         (empty_tree, None, True, ""))
        self.assertEqual(self.command("commits", key), [])
        self.file("draft.txt", "first save\n")
        self.git("add", "draft.txt")
        self.file("draft.txt", "later save\n")
        index = self.repo / ".git" / "index"
        before = index.read_bytes()
        self._check_unborn_scopes(key)
        self.assertEqual(index.read_bytes(), before)
        self.git("commit", "-qm", "First draft")
        head = self.git("rev-parse", "HEAD").decode().strip()
        sut = self.command

        # Act
        again = sut("watch", "First draft")

        # Assert
        self.assertFalse(again["added"])
        self.assertEqual((again["id"], again["baseline"], again["head"]), (key, empty_tree, head))
        self.assertEqual(len(self.command("list")[0]["slices"]), 1)

    def test_watch_rejects_an_existing_branch_with_a_missing_commit(self) -> None:
        # Arrange
        # A damaged checkout must never present its entire contents as new.
        ref = self.git("symbolic-ref", "HEAD").decode().strip()
        missing = b"f" * len(self.git("rev-parse", "HEAD").strip())
        (self.repo / ".git" / ref).write_bytes(missing + b"\n")
        sut = self.command

        # Act
        result = sut("watch", "Damaged", code=1)

        # Assert
        self.assertIn("error", result)
        self.assertFalse(self.store.path.exists())

    def test_watch_reports_a_paused_slice_and_reuses_it_when_the_checkout_recovers(self) -> None:
        # Arrange
        self.file("untracked.txt", "not for CLI output\n")
        self.git("config", "core.excludesFile", "custom")
        error = self.command("watch", "Draft", code=1)["error"]
        self.assertIn("paused", error)
        self.assertNotIn("not for CLI output", error)
        self.git("config", "--unset", "core.excludesFile")
        sut = self.command

        # Act
        live = sut("watch", "Draft")

        # Assert
        self.assertIn(live["id"], error)
        self.assertFalse(live["added"])
        self.assertEqual(live["count"], 1)

    def test_watch_follows_first_saves_and_commit_in_an_open_browser(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        folder = self.home.parent / "first checkout"
        self.git("init", "-q", "--template=", "-b", "draft", str(folder))
        git_dir = folder / ".git"
        head = (git_dir / "HEAD").read_bytes()
        path = folder / "draft.txt"
        app = Dashboard(roots=[self.repo], preferences=self.home / "PeekCub" / "preferences.json")
        app.preferences.values["landing"] = "stories"
        with running(app), sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page()
                page.goto(app.origin + "/#" + app.token)
                find = page.locator
                expect(find("#storyEmpty")).to_be_visible()
                live = self.command("watch", "First draft", cwd=folder, source=True)
                key = live["id"]
                self.assertEqual((live["branch"], live["state"], live["count"]), ("draft", "clean", 0))
                expect(find(".storyTitle")).to_have_text("First draft", timeout=10000)
                expect(find(".sliceCount")).to_have_text("Watching")
                expect(find(".sliceSource .startCommit")).to_have_text("Empty tree")
                find(".sliceOpen").click()
                expect(find("#waitingPanel")).to_be_visible()
                expect(find("#status")).to_have_text("Live")
                path.write_bytes(b"first save\n")
                expect(find("#fileName")).to_have_text(path.name, timeout=10000)
                expect(find("#meta")).to_contain_text("Empty tree")
                self.assertFalse((git_dir / "index").exists())
                self.assertEqual((git_dir / "HEAD").read_bytes(), head)
                self.assertFalse((git_dir / "refs" / "heads" / "draft").exists())
                self.assertFalse(any(entry.is_file() for entry in (git_dir / "objects").rglob("*")))

                find("#sliceKind").click()
                expect(find("#editBase option:checked")).to_have_text("Empty tree")
                find("#editStoryTitle").fill("My first changes")
                find("#saveStoryEdit").click()
                expect(find("#storyJump option:checked")).to_contain_text("My first changes")
                self.git("-C", str(folder), "add", path.name)
                self.git("-C", str(folder), "commit", "-qm", "First draft")
                sut = path.write_bytes

                # Act
                sut(b"after commit\n")

                # Assert
                expect(find("#diff")).to_contain_text("after commit", timeout=10000)
                expect(find("#storyJump")).to_have_value(key)
                expect(find("#meta")).to_contain_text("Empty tree")
                saved = self.command("show", key)
                self.assertTrue(saved["head"])
                self.assertEqual(saved["baseline"], live["baseline"])

    def test_external_live_registration_updates_badge_without_opening_stories(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        outside = self.home.parent / "outside discovery"
        shutil.copytree(self.repo, outside)
        app = Dashboard(roots=[self.repo], preferences=self.home / "PeekCub" / "preferences.json")
        app.preferences.values["landing"] = "repos"
        with running(app), sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page(viewport=dict(width=1100, height=600))
                requests = []
                page.on("request", lambda request: requests.append(request))
                page.goto(app.origin + "/#" + app.token)
                repos_tab = page.locator("#browseRepos")
                stories_tab = page.get_by_role("button", name="Stories", exact=True)
                badge = page.locator("#storyLiveBadge")
                expect(repos_tab).to_have_attribute("aria-pressed", "true")
                expect(badge).to_be_hidden()
                search = page.locator("#searchReviews")
                search.fill("keep this filter")
                url = page.url

                self.command("add", "CLI work", "--commit", "HEAD", cwd=outside)
                sut = self.command

                # Act
                live = sut("watch", "CLI work", "--label", "Off-dashboard work", cwd=outside, source=True)

                # Assert
                self.assertEqual((live["tip"], live["state"]), (None, "clean"))
                expect(badge).to_have_attribute("data-count", "1 live")
                expect(badge).to_be_visible()
                expect(stories_tab).to_have_accessible_description("1 live slice")
                expect(page.locator(".sliceLine")).to_have_count(0)
                expect(repos_tab).to_have_attribute("aria-pressed", "true")
                expect(search).to_be_focused()
                expect(search).to_have_value("keep this filter")
                self.assertEqual(page.url, url)

                page.set_viewport_size(dict(width=320, height=780))
                expect(badge).to_be_in_viewport()
                expect(badge).to_have_css("width", "6px")
                expect(stories_tab).to_have_accessible_description("1 live slice")
                self.command("remove", live["id"])
                expect(badge).to_be_hidden()
                expect(stories_tab).to_have_accessible_description("")
                story_paths = [r.url for r in requests if r.method == "GET" and "/api/stories" in r.url]
                self.assertTrue(story_paths)
                self.assertEqual(set(story_paths), {app.origin + "/api/stories/live-count"})

    def test_watch_cannot_pin_a_commit_or_guess_an_unrelated_checkout(self) -> None:
        # Arrange
        self.assertIn("--commit", self.run_story("watch", "Draft", "--commit", "HEAD", code=2))
        self.home.mkdir()
        sut = self.command

        # Act
        result = sut("watch", "Draft", cwd=self.home, code=1)

        # Assert
        self.assertIn("checkout", result["error"])
        self.assertFalse(self.store.path.exists())

    def test_edit_changes_only_supplied_fields_and_preserves_the_slice(self) -> None:
        # Arrange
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
        sut = self.command

        # Act
        sut("edit", key, "--commit", tip, "--position", "1", source=True, cwd=self.home)

        # Assert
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

    def test_invalid_edit_cannot_change_a_label_position_or_review(self) -> None:
        # Arrange
        pin = self.command("add", "Checkout", "--commit", "HEAD")["id"]
        self.command("add", "Checkout", "--commit", "HEAD^")
        version = self.command("show", pin)["version"]
        self.command("review", pin, "--version", version)
        before = self.store.list()
        self.assertTrue(before[0]["slices"][0]["reviewed"])
        sut = self._attempt_invalid_edits

        # Act
        sut(pin, before)

        # Assert
        self.assertEqual(self.store.list(), before)
        self.command("edit", pin, "--label", "Updated")
        self.assertTrue(self.command("show", pin)["reviewed"])
        self.command("review", pin, "--clear")
        self.assertFalse(self.command("show", pin)["reviewed"])

    def test_live_show_observes_each_stage_and_only_prints_requested_changed_lines(self) -> None:
        # Arrange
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
        sut = self.command

        # Act
        data = sut("show", key, cwd=self.home)

        # Assert
        self.assertEqual((data["count"], data["added"], data["removed"], data["staged"]), (2, 2, 1, 1))
        self.assertEqual({f["path"] for f in data["files"]}, {"limit.py", "new.txt"})
        self.assertNotIn("limit = ", str(data))
        self._check_scope_hunks(key)
        self._check_unlisted_paths(key)
        self.assertEqual(index.read_bytes(), original)

    def test_blocked_file_keeps_the_review_incomplete_without_showing_its_contents(self) -> None:
        # Arrange
        self.file("other", "reviewable\n")
        key = self.command("add", "Limits")["id"]
        before = self.command("show", key)["version"]
        outside = self.home.parent / "external"
        outside.write_bytes(b"keep this private")
        os.link(outside, self.repo / "linked")
        sut = self.command

        # Act
        data = sut("show", key, "--file", "linked")

        # Assert
        self.assertEqual(data["blocked"], 1)
        self.assertNotIn("version", data)
        self.assertNotIn("keep this private", str(data))
        report = self.run_story("show", key)
        self.assertIn("Incomplete review", report)
        self.assertNotIn("keep this private", report)
        self.assertIn("incomplete", self.command("review", key, "--version", before, code=1)["error"])
        self.assertIsNone(self.store.get(key)[1])

    def test_live_review_requires_the_current_complete_version(self) -> None:
        # Arrange
        key = self.command("add", "Live")["id"]
        self.assertNotIn("version", self.command("show", key))
        self.file("amount.txt", "5\n")
        first = self.command("show", key)["version"]
        self.file("amount.txt", "7\n")
        self.assertIn("changed", self.command("review", key, "--version", first, code=1)["error"])
        current = self.command("show", key)
        self.assertFalse(current["reviewed"])
        sut = self.command

        # Act
        sut("review", key, "--version", current["version"])

        # Assert
        self.assertTrue(self.command("show", key)["reviewed"])
        ref, _ = self.store.get(key)
        self.command("edit", key, "--base", "HEAD^", "--label", "New base")
        self.assertFalse(self.command("show", key)["reviewed"])
        with self.assertRaisesRegex(ReviewError, "comparison changed"):
            self.store.edit("review", key, current["version"], reviewed_source=ref)
        self.assertIn("live slice", self.command("edit", key, "--commit", "HEAD", code=1)["error"])
        self.assertEqual(self.command("add", "Live")["id"], key)

    def test_whole_story_actions_are_distinct_from_slice_actions(self) -> None:
        # Arrange
        item = self.command("add", "Payments", "--label", "Current")
        story = item["story"]
        self.assertIn(story, self.run_story("list"))
        self.assertIn("rename-story", self.command("rename", story, "New", code=1)["error"])
        self.command("rename-story", story, "New")
        self.assertEqual(self.store.list()[0]["title"], "New")
        self.assertIn("--confirm", self.run_story("delete-story", story, code=2))
        self.assertIsNotNone(self.store.get(item["id"]))
        sut = self.command

        # Act
        sut("delete-story", story, "--confirm")

        # Assert
        self.assertEqual(self.store.list(), [])
        self.assertTrue((self.repo / "math.py").is_file())

    def test_moved_worktree_keeps_the_pin_and_reports_how_to_restore_the_live_slice(self) -> None:
        # Arrange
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
        self._check_moved_checkout_errors(live, draft)
        sut = self.command

        # Act
        pinned = sut("show", pin)

        # Assert
        self.assertEqual(pinned["count"], 3)
        self.assertEqual(self.store.list(), original)

    def test_export_uses_shell_quoting_and_preserves_an_existing_skill(self) -> None:
        # Arrange
        path = self.home / ".claude" / "skills" / "peekcub" / "SKILL.md"
        original = self.run_story("skill", "--shell", "bash")
        commands = [shlex.split(line) for line in original.splitlines() if line.startswith("python ")]
        self.assertEqual([c[4:7] for c in commands], [[self.archive.as_posix(), "story", "watch"]])
        self.assertIn("story edit", self.run_story("edit", "--help"))
        self._verify_repeated_export(path, original)
        path.write_bytes(b"User's customized skill")
        sut = self.run_story

        # Act
        error = sut("skill", "--output", str(path), code=1)

        # Assert
        self.assertIn("already exists", error)
        self.assertEqual(path.read_bytes(), b"User's customized skill")
        self.assertFalse(self.store.path.exists())

    def test_source_and_packaged_edits_reach_an_open_browser(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        self.file("math.py", "limit = 7\n")
        self.commit("Third")
        item = self.command("add", "Checkout", "--commit", "HEAD")
        key = item["id"]
        app = Dashboard(roots=[self.repo], preferences=self.home / "PeekCub" / "preferences.json")
        app.preferences.values["landing"] = "stories"
        with running(app), sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page()
                page.goto(app.origin + "/#" + app.token)
                find = page.locator
                expect(find(".sliceCount")).to_have_text("1 file")
                version = self.command("show", key)["version"]
                self.command("review", key, "--version", version)
                expect(find(".storyProgress")).to_have_text("1 / 1 reviewed", timeout=10000)
                self.command("edit", key, "--base", "HEAD~2", "--label", "Revised", source=True)
                sut = self.command

                # Act
                sut("rename-story", item["story"], "Ready for review")

                # Assert
                expect(find(".storyTitle")).to_have_text("Ready for review", timeout=10000)
                expect(find(".sliceTitle")).to_have_text("Revised")
                expect(find(".sliceCount")).to_have_text("3 files")
                expect(find(".storyProgress")).to_have_text("0 / 1 reviewed")
                find(".sliceOpen").click()
                expect(find("#storyJump")).to_have_value(key)
                expect(find("#meta")).to_contain_text(self.store.get(key)[0]["baseline"][:10])

    def _check_unborn_scopes(self, key: str) -> None:
        for scope, removed, added in [("staged", [], ["first save"]), ("unstaged", ["first save"], ["later save"])]:
            with self.subTest(scope=scope):
                changed = self.command("show", key, "--scope", scope, "--file", "draft.txt")
                self.assertEqual(changed["head"], "")
                self.assertEqual(changed["files"][0]["hunks"], [dict(before=1, after=1, removed=removed, added=added)])

    def _attempt_invalid_edits(self, pin: str, before: list[Story]) -> None:
        for options in [("--commit", "HEAD^", "--first-parent"), ("--base", "HEAD"),
                        ("--position", "10"), ("--commit", "unknown")]:
            with self.subTest(options=options):
                self.assertIn("error", self.command("edit", pin, "--label", "Not saved", *options, code=1))
                self.assertEqual(self.store.list(), before)

    def _check_scope_hunks(self, key: str) -> None:
        for scope, old, new in [("saved", 3, 5), ("staged", 3, 4), ("unstaged", 4, 5)]:
            with self.subTest(scope=scope):
                result = self.command("show", key, "--scope", scope, "--file", "limit.py")
                self.assertNotIn("version", result)
                self.assertNotIn("private context", str(result))
                self.assertNotIn("new content", str(result))
                self.assertEqual(result["files"][0]["hunks"], [
                    dict(before=2, after=2, removed=[f"limit = {old}"], added=[f"limit = {new}"])])

    def _check_unlisted_paths(self, key: str) -> None:
        for name in ("ignored.txt", "../limit.py", ".git/config"):
            error = self.command("show", key, "--file", name, code=1)
            self.assertIn("Path not found", error["error"])
            self.assertNotIn("never print", str(error))

    def _check_moved_checkout_errors(self, live: str, draft: Path) -> None:
        for action in [("show", live), ("commits", live), ("edit", live, "--base", "HEAD^")]:
            with self.subTest(command=action[0]):
                error = self.command(*action, code=1)["error"]
                self.assertIn("saved checkout", error)
                self.assertIn("--worktree", error)
                self.assertNotIn(str(draft), error)

    def _verify_repeated_export(self, path: Path, original: str) -> None:
        for _ in range(2):
            self.run_story("skill", "--shell", "bash", "--output", str(path))
            self.assertEqual(path.read_bytes(), original.encode("utf8"))
