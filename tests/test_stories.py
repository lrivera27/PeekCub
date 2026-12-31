"""Check story tracking with real, disposable checkouts and the packaged CLI."""
from __future__ import annotations
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from test_dashboard import Locator, Page

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import subprocess
import sys
from unittest.mock import patch

from test_dashboard import DashboardCase, MARKUP
from test_portable import fetch, materialize, running
from build_app import build
from dashboard import Dashboard
from live_git import Checkout
from local_git import ReviewError
from stories import Registration, Story, StoryStore, checkout_at, recent_commits


def post(app: Dashboard, data: object, *, origin: str | None = None, content_type: str = "application/json", path: str = "/api/stories", version: str | None = None) -> tuple[int, object]:
    client = http.client.HTTPConnection(*app.server_address, timeout=12)
    headers = {"Authorization": "Bearer " + app.token, "Origin": origin or app.origin,
               "Content-Type": content_type}
    if version:
        headers["X-PeekCub-Version"] = version
    try:
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        client.request("POST", path, body, headers)
        response = client.getresponse()
        return response.status, json.loads(response.read())
    finally:
        client.close()


class StoryTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.home / "PeekCub" / "stories.sqlite3"
        self.app = Dashboard(roots=[self.repo], preferences=self.path.with_name("preferences.json"))
        self.addCleanup(self.app.server_close)
        self.stories = self.app.stories
        self.tree = Checkout.locate(self.repo)
        self.view = self.app.story_reader.view
        self.summary = self.app.story_summaries.read
        self.head = self.git("rev-parse", "HEAD").decode().strip()

    def add(self, **options: str | None) -> str:
        return self.stories.add(self.tree, title="Checkout", **options)["id"]

    def edit_range(self, item: str, base: str | None, commit: str | None = None, **changes: object) -> None:
        ref, _ = self.stories.get(item)
        comparison = dict(base=base, commit=commit, original=[ref["baseline"], ref["tip"]])
        value = dict(title="Updated", position=1, comparison=comparison)
        value.update(changes)
        self.stories.edit("edit-slice", item, value)

    def test_changing_a_live_base_refreshes_cached_counts_and_review_without_a_save(self) -> None:
        # Arrange
        item = self.add()
        self.assertEqual(self.summary(item)["count"], 0)
        before = self.view(item)
        self.assertEqual(before["state"], "clean")
        sut = self.edit_range

        # Act
        sut(item, "HEAD~1")

        # Assert
        self.assertEqual(self.summary(item)["count"], 3)
        after = self.view(item, before["version"])
        self.assertEqual(materialize(after["model"])["new text.txt"], ([], [MARKUP]))
        self.stories.edit("review", item, after["version"])
        self.edit_range(item, "HEAD^")
        self.assertTrue(self.view(item, after["version"])["reviewed"])
        self.edit_range(item, "HEAD")
        self.assertIsNone(self.stories.get(item)[1])
        self.assertEqual(self.view(item, after["version"])["state"], "clean")

    def test_edited_live_range_keeps_tracking_and_cannot_duplicate_another_base(self) -> None:
        # Arrange
        live = self.add()
        older = self.add(base="HEAD^")
        with self.assertRaisesRegex(ReviewError, "already contains"):
            self.edit_range(older, "HEAD")
        with self.assertRaisesRegex(ReviewError, "already contains"):
            self.edit_range(live, "HEAD^")
        self.stories.edit("remove", older)
        sut = self.edit_range

        # Act
        sut(live, "HEAD^")

        # Assert
        self.assertEqual(self.add(base="HEAD^"), live)
        self.file("math.py", "next change\n")
        self.commit("Next")
        self.assertEqual(self.add(), live)
        self.assertEqual(self.stories.get(live)[0]["baseline"], self.git("rev-parse", "HEAD~2").decode().strip())

    def test_live_edit_checks_the_original_branch_and_ancestry(self) -> None:
        # Arrange
        item = self.add()
        self.git("switch", "-qc", "other")
        self.file("math.py", "separate change\n")
        self.commit("Unrelated")
        with self.assertRaisesRegex(ReviewError, "branch changed"):
            self.edit_range(item, "HEAD~1")
        self.git("switch", "-q", "-")
        sut = self.edit_range

        # Act
        with self.assertRaisesRegex(ReviewError, "ancestors"):
            sut(item, "other")

        # Assert
        self.assertEqual(self.stories.get(item)[0]["baseline"], self.head)

    def test_comparison_only_edit_preserves_concurrent_rename_and_move(self) -> None:
        # Arrange
        item = self.add(commit="HEAD")
        other = self.add()
        ref, _ = self.stories.get(item)
        comparison = dict(base=None, commit="HEAD^", original=[ref["baseline"], ref["tip"]])
        self.stories.edit("edit-slice", item, dict(title="New name", position=2))
        sut = self.stories.edit

        # Act
        sut("edit-slice", item, dict(comparison=comparison))

        # Assert
        first, second = self.stories.list()[0]["slices"]
        self.assertEqual((first["id"], second["id"], second["title"]), (other, item, "New name"))
        self.assertTrue(second["initial"])
        with self.assertRaisesRegex(ReviewError, "comparison changed"):
            self.stories.edit("edit-slice", item, dict(comparison=comparison))

    def test_changing_pinned_endpoints_keeps_the_slice_and_replaces_its_old_target(self) -> None:
        # Arrange
        live = self.add()
        item = self.add(commit="HEAD")
        before = self.view(item)
        self.stories.edit("review", item, before["version"])
        self.file("math.py", "third version\n")
        self.commit("Third")
        sut = self.edit_range

        # Act
        sut(item, "HEAD~2", "HEAD")

        # Assert
        updated, other = self.stories.list()[0]["slices"]
        self.assertEqual((updated["id"], updated["title"], other["id"]), (item, "Updated", live))
        self.assertFalse(updated["reviewed"])
        self.assertEqual(self.add(base="HEAD~2", commit="HEAD"), item)
        self.assertNotEqual(self.add(commit=self.head), item)
        after = self.view(item, before["version"])
        self.assertEqual(materialize(after["model"])["math.py"][1], ["third version"])
        self.edit_range(item, None, "HEAD~2")
        self.assertEqual(self.view(item, after["version"])["model"]["labels"][0], "Empty tree")

    def test_picked_commit_ids_require_real_commits_and_current_config(self) -> None:
        # Arrange
        self.app.list_trees(compact=True)
        start = self.git("rev-parse", "HEAD^").decode().strip()
        tree = self.git("rev-parse", "HEAD^{tree}").decode().strip()
        pin = self.add(commit=self.head, base=start)
        self.assertEqual(self.stories.list()[0]["slices"][0]["title"], "Change")
        self.assertEqual(self.stories.commits(pin)[0]["oid"], self.head)
        original = self.stories.list()
        missing = "f" * len(self.head)
        self._check_non_commits(pin, start, tree, missing, original)

        self.git("tag", "-a", "initial", "-m", "First checkpoint", start)
        tag = self.git("rev-parse", "initial").decode().strip()
        sut = self.edit_range

        # Act
        sut(pin, self.head, tag)

        # Assert
        ref, _ = self.stories.get(pin)
        self.assertEqual((ref["baseline"], ref["tip"]), (self.head, start))
        self.git("config", "filter.local.clean", "unsupported")
        with self.assertRaises(ReviewError):
            self.stories.commits(pin)
        with self.assertRaises(ReviewError):
            self.edit_range(pin, start, self.head)
        self.assertEqual(self.stories.get(pin)[0], ref)

    def test_invalid_duplicate_and_stale_edits_leave_the_whole_slice_unchanged(self) -> None:
        # Arrange
        self.add(commit="HEAD~1")
        item = self.add(commit="HEAD")
        self.stories.edit("review", item, self.view(item)["version"])
        original = self.stories.list()
        self._check_invalid_comparisons(item, original)
        self.file("math.py", "third version\n")
        self.commit("Third")
        sut = self.edit_range

        # Act
        with self.assertRaises(ReviewError):
            sut(item, self.head, "HEAD", position=0)

        # Assert
        with self.assertRaises(ReviewError):
            self.edit_range(item, self.head, "HEAD", comparison=dict(base=self.head, commit="HEAD",
                                                                    original=[self.head, "HEAD"]))
        self.assertEqual(self.stories.list(), original)

    def test_work_committed_during_selection_is_included_and_branch_is_checked(self) -> None:
        # Arrange
        branch = self.git("branch", "--show-current").decode().strip()
        displayed = dict(head=self.head, branch=branch)
        self.file("math.py", "saved during selection\n")
        self.commit("Finish work")
        sut = self.add

        # Act
        item = sut(displayed=displayed)

        # Assert
        self.assertEqual(self.stories.get(item)[0]["baseline"], self.head)
        self.assertEqual(self.summary(item)["count"], 1)
        self.assertEqual(materialize(self.view(item)["model"])["math.py"][1], ["saved during selection"])
        self.git("switch", "-qc", "other")
        with self.assertRaisesRegex(ReviewError, "branch changed"):
            self.add(displayed=displayed)

    def test_live_changes_survive_commit_and_pause_on_another_branch(self) -> None:
        # Arrange
        item = self.add()
        self.assertEqual(self.view(item)["state"], "clean")
        self.file("math.py", "first edit\n")
        self.git("add", "math.py")
        self.file("math.py", "saved edit\n")
        self.file("extra.txt", "also new\n")
        self.file(".gitignore", "ignored\n")
        self.file("ignored", "secret text\n")
        original_index = (self.store / "index").read_bytes()
        first = self.view(item, force=True)
        files = materialize(first["model"])
        self.assertEqual(files["math.py"][1], ["saved edit"])
        self.assertEqual(files["extra.txt"], ([], ["also new"]))
        self.assertNotIn("ignored", files)
        self.assertEqual((self.store / "index").read_bytes(), original_index)
        self.assertNotIn("model", self.view(item, first["version"]))
        self.commit("Member discount")
        sut = self.add

        # Act
        resumed = sut()

        # Assert
        self.assertEqual(resumed, item)
        self.assertEqual(self.stories.get(item)[0]["baseline"], self.head)
        committed = self.view(item, force=True)
        self.assertEqual(materialize(committed["model"]), files)
        self.assertNotEqual(first["tip"], committed["tip"])
        self.assertEqual(self.summary(item)["count"], len(files))
        self.git("switch", "-qc", "other")
        with self.assertRaisesRegex(ReviewError, "switched branches"):
            self.view(item, force=True)
        self.git("switch", "-q", "-")
        self.assertEqual(materialize(self.view(item, force=True)["model"]), files)

    def test_pinned_commit_range_and_initial_commit_use_immutable_files(self) -> None:
        # Arrange
        original = self.add(commit="HEAD~1")
        first = self.view(original)
        self.assertEqual(first["model"]["labels"][0], "Empty tree")
        self.assertEqual(materialize(first["model"])["gone.txt"], ([], ["deleted text"]))
        item = self.add(commit="HEAD")
        self.assertEqual(self.add(commit=self.head, base="HEAD^"), item)
        before = self.view(item)
        self.assertEqual(materialize(before["model"])["new text.txt"], ([], [MARKUP]))
        self.file("math.py", "edited after pin\n")
        self.commit("Update checkout")
        self.file("math.py", "unrelated change\n")
        self.assertEqual(self.view(item, force=True), before)
        self.assertNotIn("model", self.view(item, before["version"]))
        span = self.add(commit="HEAD", base="HEAD~2")
        sut = self.view

        # Act
        diff = sut(span)

        # Assert
        self.assertEqual(materialize(diff["model"])["math.py"][1], ["edited after pin"])
        self._check_summary_counts(span, diff)
        self.assertEqual(recent_commits(self.tree)[0]["subject"], "Update checkout")

    def test_cli_story_rechecks_recreated_file_against_original_baseline(self) -> None:
        # Arrange
        self.cli("add", "Checkout")
        item = json.loads(self.cli("list", "--json"))[0]["slices"][0]["id"]
        original = (self.repo / "util.py").read_text(encoding="utf-8").splitlines()
        self.git("rm", "-q", "util.py")
        self.file("util.py", "first version\n")
        before = self.view(item)
        self.stories.edit("review", item, before["version"])
        self.assertTrue(self.summary(item, force=True)["reviewed"])
        self.file("util.py", "other version\n")
        self.assertFalse(self.summary(item, force=True)["reviewed"])
        after = self.view(item, force=True)
        self.assertNotEqual(before["version"], after["version"])
        self.git("commit", "-qm", "Remove utility")
        sut = self.view

        # Act
        after = sut(item, force=True)

        # Assert
        self.assertEqual(materialize(after["model"])["util.py"], (original, ["other version"]))

    def test_review_checks_contents_even_when_counts_match(self) -> None:
        # Arrange
        item = self.add()
        self.file("util.py", "same length 1\n")
        before = self.view(item)
        self.stories.edit("review", item, before["version"])
        self.assertTrue(self.view(item, before["version"])["reviewed"])
        old = self.summary(item)
        self.file("util.py", "same length 2\n")
        with patch("diff_data.pack", side_effect=AssertionError("List must not load full files")):
            sut = self.summary

            # Act
            new = sut(item, force=True)

        # Assert
        self.assertEqual(new["added"], old["added"])
        self.assertEqual(new["removed"], old["removed"])
        self.assertTrue(old["reviewed"])
        self.assertFalse(new["reviewed"])
        self.assertIsNone(self.stories.get(item)[1])
        self._check_no_retained_text()
        self.assertNotIn(b"same length", self.path.read_bytes())
        self.assertNotIn(b"hidden-one", self.path.read_bytes())

    def test_local_story_database_is_shared_and_edits_are_atomic(self) -> None:
        # Arrange
        self.assertEqual(self.stories.list(), [])
        self.assertFalse(self.path.exists())
        sut = self._save_concurrently

        # Act
        saved = sut()

        # Assert
        self.assertEqual(sum(r["added"] for r in saved), 1)
        first, = {r["id"] for r in saved}
        second = self.add(name="Slice two")
        with self.assertRaises(ReviewError):
            self.stories.edit("edit-slice", second, dict(title="Rolled back", position=99))
        self.assertEqual(self.stories.list()[0]["slices"][1]["title"], "Slice two")
        self.stories.edit("edit-slice", second, dict(title="Otro cambio", position=1))
        story, = self.stories.list()
        self.assertEqual([s["id"] for s in story["slices"]], [second, first])
        self.stories.edit("rename-story", story["id"], "Revisión")
        self.stories.close()
        reopened, = self.stories.list()
        self.assertEqual(reopened["title"], "Revisión")
        self.assertEqual(reopened["slices"][0]["title"], "Otro cambio")
        self.stories.edit("remove", second)
        self.assertIsNone(self.view(second))
        self.stories.edit("delete-story", story["id"])
        self.assertIsNone(self.stories.get(first))
        self.assertEqual(self.stories.list(), [])

    def test_only_local_commits_and_valid_names_are_saved(self) -> None:
        # Arrange
        sub = self.repo / "nested"
        sub.mkdir()
        self.assertEqual(checkout_at(sub), self.tree)
        sut = self._try_invalid_revisions_and_names

        # Act
        sut()

        # Assert
        self.assertEqual(self.stories.list(), [])

    def test_story_routes_session_bound_and_limited_to_selected_checkouts(self) -> None:
        # Arrange
        with running(self.app) as app:
            status, (tree,) = fetch(app, "worktrees")
            self.assertEqual(status, 200)
            data = dict(action="add", tree=tree["id"], title="Group one", name=MARKUP)
            self.assertEqual(fetch(app, "stories", token="wrong")[0], 403)
            self.assertEqual(post(app, data, origin="http://localhost")[0], 403)
            self.assertEqual(post(app, data, content_type="text/plain")[0], 400)
            self._check_invalid_requests(app, data)
            self.assertEqual(fetch(app, "stories"), (200, []))
            self.assertEqual(fetch(app, "stories/commits/" + tree["id"])[1][0]["oid"], self.head)
            sut = post

            # Act
            status, value = sut(app, data)

            # Assert
            self.assertEqual(status, 200)
            item = value["result"]["id"]
            self.assertEqual(value["stories"][0]["slices"][0]["title"], MARKUP)
            self.assertNotIn("root", value["stories"][0]["slices"][0])
            self.assertEqual(fetch(app, "stories/commits/" + item)[1][0]["oid"], self.head)
            self.assertEqual(fetch(app, "stories/commits/" + item, token="wrong")[0], 403)
            comparison = dict(base="HEAD^", commit=None, original=[self.head, None], root=str(self.repo))
            self.assertEqual(post(app, dict(action="edit-slice", id=item, value=dict(comparison=comparison)))[0], 400)
            self.assertEqual(post(app, dict(action="move", id=item, value=True))[0], 400)
            path = "stories/" + item
            self.assertEqual(fetch(app, path)[1]["state"], "clean")
            self.file("util.py", "review me\n")
            _, diff = fetch(app, path+"/view", **{"X-PeekCub-Refresh": "1"})
            self.assertEqual(materialize(diff["model"])["util.py"][1], ["review me"])
            self.assertEqual(post(app, dict(action="review", id=item, value=diff["version"]))[0], 200)
            self.assertTrue(fetch(app, "stories")[1][0]["slices"][0]["reviewed"])
            self.assertEqual(post(app, dict(action="remove", id=item))[0], 200)
            self.assertEqual(fetch(app, path+"/view")[0], 404)

    def cli(self, *args: str, success: bool = True) -> str:
        env = dict(os.environ, LOCALAPPDATA=str(self.home), XDG_CONFIG_HOME=str(self.home))
        archive = self.home / "PeekCub's viewer.pyz"
        if not archive.exists():
            self.home.mkdir(exist_ok=True)
            build(archive)
        process = subprocess.run([sys.executable, "-I", "-S", "-B", str(archive), "story", *args],
                                 cwd=self.repo, env=env, capture_output=True, text=True,
                                 encoding="utf8", timeout=20)
        self.assertEqual(process.returncode, 0 if success else 1, process.stderr)
        return process.stdout

    def test_packaged_commands_share_the_ui_index_without_a_server(self) -> None:
        # Arrange
        skill = self.cli("skill")
        self.assertIn("name: peekcub", skill.splitlines())
        self.assertIn("PeekCub''s viewer.pyz' story watch", skill)
        self.assertNotIn('"PeekCub.pyzw"', skill)
        self.assertEqual(self.cli("list", "--json").strip(), "[]")
        self.assertFalse(self.path.exists())
        self.cli("add", "Checkout", "--label", "Pending work")
        self.cli("add", "Checkout", "--worktree", str(self.repo), "--commit", "HEAD")
        self.cli("add", "Checkout", "--commit", "unknown", success=False)
        story, = self.stories.list()
        live, pin = story["slices"]
        self.cli("move", pin["id"], "1")
        sut = self.cli

        # Act
        sut("rename", pin["id"], "Revisión")

        # Assert
        self.assertIn("1. Revisión", self.cli("list"))
        self.assertEqual(json.loads(self.cli("list", "--json")), self.stories.list())
        self.cli("remove", live["id"])
        self.assertEqual(self.stories.list()[0]["slices"][0]["id"], pin["id"])

    def test_browser_can_choose_a_base_when_adding_a_slice_and_cancel_an_edit(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        root = self.git("rev-parse", "HEAD^").decode().strip()
        self.file("math.py", "new amount\n")
        self.commit("Third")
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page(viewport={"width": 360, "height": 720})
            page.set_default_timeout(8000)
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            find("#browseStories").click()
            find("#newStory").click()
            find("#storyName").fill("Checkout")
            find("#useCommit").click()
            find("#baseChoice summary").click()
            find("#baseSelect").select_option(root)
            sut = find("#saveSlice").click

            # Act
            sut()

            # Assert
            expect(find(".sliceSource")).to_contain_text(root[:8])
            find(".sliceOpen").press("Tab")
            expect(find(".startCommit").first).to_be_focused()
            page.keyboard.press("Enter")
            find("#editBase").select_option(self.head)
            page.keyboard.press("Escape")
            expect(find(".sliceSource")).to_contain_text(root[:8])
            find(".sliceSource .endCommit").click()
            expect(find("#editCommit")).to_be_focused()
            expect(find("#editBase")).to_have_value(root)
            self.assertEqual(self.stories.list()[0]["slices"][0]["baseline"], root)
            browser.close()

    def test_browser_changes_commits_from_story_list_and_open_diff(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        root = self.git("rev-parse", "HEAD^").decode().strip()
        self.file("math.py", "new amount\n")
        self.commit("Third")
        pin = self.add(name="Amounts", commit="HEAD")
        live = self.add(name="Draft")
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page()
            page.set_default_timeout(8000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            find("#browseStories").click()
            find(".sliceSource").first.get_by_role("button", name="Change starting commit").click()
            expect(find("#editBase")).to_be_focused()
            expect(find("#editBase")).to_have_value(self.head)
            find("#editBase").select_option(root)
            find("#saveStoryEdit").click()
            expect(find(".sliceStats").first).to_contain_text("3 files")
            find(".sliceOpen").first.click()
            expect(find("#meta")).to_contain_text(root[:10])
            find("#reviewSlice").click()
            expect(find("#reviewSlice")).to_have_attribute("aria-pressed", "true")
            find("#meta").get_by_role("button", name="Change ending commit").click()
            expect(find("#editCommit")).to_be_focused()
            find("#editCommit").select_option(root)
            find("#saveStoryEdit").click()
            expect(find("#editStoryError")).to_contain_text("different commits")
            find("#editCommit").select_option(self.head)
            find("#saveStoryEdit").click()
            expect(find("#meta")).to_contain_text(self.head[:10])
            expect(find("#liveBranch")).to_contain_text(self.head[:10])
            expect(find("#reviewSlice")).to_have_attribute("aria-pressed", "false")
            expect(find("#storyJump")).to_have_value(pin)
            find("#nextSlice").click()
            expect(find("#storyJump")).to_have_value(live)
            expect(find("#waitingPanel")).to_contain_text("No changes")
            find("#sliceKind").click()
            expect(find("#editCommit")).to_be_hidden()
            find("#editBase").select_option("other")
            find("#editBaseRevision").fill("HEAD~1")
            sut = find("#saveStoryEdit").click

            # Act
            sut()

            # Assert
            expect(find(".reader")).to_contain_text("new amount")
            expect(find("#meta")).to_contain_text(self.head[:10])
            page.reload()
            expect(find("#storyJump")).to_have_value(live)
            expect(find("#meta")).to_contain_text(self.head[:10])
            self.assertEqual(errors, [])
            browser.close()

    def test_header_edits_the_selected_range_when_two_slices_share_a_tip(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        self.file("math.py", "third revision\n")
        self.commit("Third")
        first = self.add(name="One commit", commit="HEAD")
        second = self.add(name="Two commits", base="HEAD~2", commit="HEAD")
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page()
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            find("#browseStories").click()
            find(".sliceOpen").first.click()
            expect(find("#storyJump")).to_have_value(first)
            find("#nextSlice").click()
            expect(find("#storyJump")).to_have_value(second)
            find("#liveBranch .endCommit").click()
            expect(find("#editStoryTitle")).to_have_value("Two commits")
            find("#editCommit").select_option(self.head)
            sut = find("#saveStoryEdit").click

            # Act
            sut()

            # Assert
            expect(find("#meta .endCommit")).to_have_text(self.head[:10])
            self.assertEqual(self.stories.get(second)[0]["tip"], self.head)
            self.assertNotEqual(self.stories.get(first)[0]["tip"], self.head)
            browser.close()

    def test_unchanged_story_polls_still_observe_other_connections_and_current_counts(self) -> None:
        # Arrange
        live = self.add(name="Initial title")
        with running(self.app) as app:
            def poll(version: str = "", mode: str = "1") -> dict[str, object]:
                status, body = fetch(app, "stories", **{"X-PeekCub-Delta": mode, "X-PeekCub-Version": version})
                self.assertEqual(status, 200)
                return body

            first = poll()
            self.assertEqual(first["stories"], self.stories.list())
            quiet = poll(first["version"], "2")
            self.assertIsNone(quiet["stories"])
            self.assertNotIn("counts", quiet)
            self.assertEqual(quiet["version"], first["version"])

            self.cli("rename", live, "Updated by CLI")
            external = poll(first["version"])
            self.assertNotEqual(external["version"], first["version"])
            self.assertEqual(external["stories"][0]["slices"][0]["title"], "Updated by CLI")
            self.stories.edit("rename", live, "Updated here")
            local = poll(external["version"])
            self.assertNotEqual(local["version"], external["version"])
            self.assertEqual(local["stories"][0]["slices"][0]["title"], "Updated here")

            row, = app.list_trees(compact=True)
            self.file("math.py", "changed file\n")
            app.current(row["id"], False)
            with patch("local_watch.ChangeHint.unchanged", return_value=True):
                update = poll(local["version"])
                self.assertIsNone(update["stories"])
                self.assertEqual(update["counts"][live]["count"], 1)
            with patch("local_watch.ChangeHint.unchanged", return_value=False):
                self.assertEqual(poll(local["version"])["counts"], {})
            self.cli("remove", live)
            sut = poll

            # Act
            changed = sut(local["version"])

            # Assert
            self.assertEqual(changed["stories"][0]["slices"], [])
            self.assertEqual(changed["counts"], {})
            self.assertEqual(fetch(app, "stories")[1], self.stories.list())

    def test_only_a_current_story_index_gets_a_single_story_after_an_edit(self) -> None:
        # Arrange
        live = self.add()
        pin = self.add(commit="HEAD")
        other = self.stories.add(self.tree, title="Related", commit="HEAD")["id"]
        with running(self.app) as app:
            first = app.story_index()
            action = dict(action="edit-slice", id=pin, value=dict(title="First", position=1))
            status, moved = post(app, action, version=first["version"])
            self.assertEqual(status, 200)
            self.assertNotIn("stories", moved)
            self.assertNotIn("source", json.dumps(moved))
            self.assertEqual([s["id"] for s in moved["story"]["slices"]], [pin, live])
            self.assertNotEqual(first["version"], moved["version"])
            self.assertIsNone(app.story_index(moved["version"])["stories"])

            action = dict(action="edit-slice", id=pin, value=dict(title="Checkpoint"))
            status, changed = post(app, action, version=moved["version"])
            self.assertEqual(status, 200)
            self.assertEqual(set(changed), {"slice", "version", "result"})
            self.assertEqual(changed["slice"], dict(moved["story"]["slices"][0], title="Checkpoint"))
            self.assertIsNone(app.story_index(changed["version"])["stories"])

            # A CLI edit to another story must survive the browser's next save.
            self.cli("rename", other, "Changed externally")
            action = dict(action="edit-slice", id=live, value=dict(title="Current"))
            sut = post

            # Act
            status, merged = sut(app, action, version=changed["version"])

            # Assert
            self.assertEqual(status, 200)
            self.assertEqual(merged["stories"], self.stories.list())
            self.assertEqual(merged["stories"][0]["slices"][0]["title"], "Changed externally")
            self.assertEqual(merged["stories"][1]["slices"][1]["title"], "Current")

            # The new count targets must reflect a deletion even when the
            # next poll can omit the public rows.
            status, removed = post(app, dict(action="remove", id=live), version=merged["version"])
            self.assertEqual(status, 200)
            self.assertEqual(removed["story"]["slices"], merged["stories"][1]["slices"][:1])
            with patch.object(app, "live_story_count", side_effect=AssertionError("Removed target")):
                self.assertIsNone(app.story_index(removed["version"])["stories"])
            stale = app.story_index(merged["version"])
            self.assertEqual(stale["stories"], self.stories.list())
            status, deleted = post(app, dict(action="delete-story", id=removed["story"]["id"]),
                                   version=stale["version"])
            self.assertEqual(status, 200)
            self.assertEqual(deleted["stories"], stale["stories"][:1])

    def test_linked_worktree_saves_commits_and_repinning_update_the_same_story(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        draft = self.home.parent / "draft"
        self.git("worktree", "add", "-q", "-b", "draft", str(draft))
        source = draft / "math.py"
        source.write_bytes(b"first draft\n")
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page(reduced_motion="no-preference")
            page.set_default_timeout(10000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            find(".worktreeEntry:visible").filter(has_text="draft").locator(".addToStory").click()
            find("#storyName").fill("Linked review")
            find("#sliceLabel").fill("Live edits")
            find("#saveSlice").click()
            expect(find(".sliceStats")).to_contain_text("1 file")
            find(".appendSlice").click()
            find("#useCommit").click()
            find("#sliceLabel").fill("Checkpoint")
            find("#saveSlice").click()
            expect(find(".sliceCount")).to_have_text(["1 file", "3 files"])
            group, = json.loads(self.cli("list", "--json"))
            live, pin = group["slices"]
            self.assertEqual((live["branch"], live["baseline"], pin["tip"]), ("draft", self.head, self.head))

            # The other process refreshes metadata while the user is on a
            # commit button. Keep both focus and the already counted row.
            target = find(".sliceSource .endCommit")
            target.focus()
            original = target.element_handle()
            self.cli("rename", live["id"], "Revised draft")
            expect(find(".sliceTitle").first).to_have_text("Revised draft", timeout=9500)
            self.assertTrue(original.evaluate("button=>button.isConnected && button===document.activeElement"))
            (draft / "second.txt").write_bytes(b"also new\n")
            expect(find(".sliceCount")).to_have_text(["2 files", "3 files"], timeout=10000)
            find(".sliceOpen").first.click()
            expect(find(".reader")).to_contain_text("first draft")
            find("#reviewSlice").click()
            expect(find("#reviewSlice")).to_have_attribute("aria-pressed", "true")
            base = find("#meta .startCommit")
            base.focus()
            source.write_bytes(b"other draft\n")
            expect(find(".reader")).to_contain_text("other draft", timeout=10000)
            expect(find("#reviewSlice")).to_have_attribute("aria-pressed", "false")
            expect(base).to_be_focused()
            base.press("Enter")
            expect(find("#editBase")).to_be_focused()
            page.keyboard.press("Escape")
            self.git("-C", str(draft), "add", "-A")
            self.git("-C", str(draft), "commit", "-qm", "Save draft")
            newer = self.git("-C", str(draft), "rev-parse", "HEAD").decode().strip()
            find("#backHome").click()
            find("#refresh").click()
            expect(find(".sliceCount")).to_have_text(["2 files", "3 files"], timeout=9500)

            target.click()
            find("#editBase").select_option(self.head)
            find("#editCommit").select_option(newer)
            sut = find("#saveStoryEdit").click

            # Act
            sut()

            # Assert
            expect(target).to_have_text(newer[:8])
            expect(find(".sliceCount")).to_have_text(["2 files", "2 files"])
            find(".sliceOpen").last.click()
            expect(find(".reader")).to_contain_text("other draft")
            source.write_bytes(b"only in the live slice\n")
            jump = find("#storyJump option").last.element_handle()
            find("#prevSlice").click()
            expect(find(".reader")).to_contain_text("only in the live slice", timeout=10000)
            find("#nextSlice").click()
            expect(find(".reader")).to_contain_text("other draft")
            self.assertTrue(jump.evaluate("option=>option.isConnected"))
            page.reload()
            expect(find("#meta .endCommit")).to_have_text(newer[:10])
            saved, = json.loads(self.cli("list", "--json"))
            self.assertEqual([item["id"] for item in saved["slices"]], [live["id"], pin["id"]])
            self.assertEqual([item["baseline"] for item in saved["slices"]], [self.head, self.head])
            self.assertEqual(saved["slices"][1]["tip"], newer)
            self.assertFalse(saved["slices"][0]["reviewed"])
            self.assertEqual(errors, [])
            browser.close()

    def test_a_delayed_count_cannot_replace_the_edited_comparison(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        pin = self.add(commit="HEAD")
        root = self.git("rev-parse", "HEAD^").decode().strip()
        self.app.preferences.values["landing"] = "stories"
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page()
            page.set_default_timeout(8000)
            held = []
            page.route("**/api/stories/counts", lambda route: held.append(route), times=1)
            with page.expect_request("**/api/stories/counts"):
                page.goto(app.origin + "/#" + app.token)
            find = page.locator
            find(".sliceSource .endCommit").click()
            find("#editBase").select_option(value="")
            find("#editCommit").select_option(root)
            find("#saveStoryEdit").click()
            expect(find(".sliceSource .endCommit")).to_have_text(root[:8])
            expect(find(".sliceSource .startCommit")).to_have_text("Empty tree")
            page.evaluate("""()=>{
              window.counts=[];
              const stats=document.querySelector('.sliceStats');
              new MutationObserver(()=>counts.push(stats.textContent)).observe(stats,{childList:true});
            }""")
            sut = held[0].fulfill

            # Act
            sut(json={pin: dict(state="changed", count=77, added=80, removed=4)})

            # Assert
            expect(find(".sliceCount")).to_have_text("3 files")
            expect(find(".sliceStats .removed")).to_have_text("−0")
            self.assertFalse(any("77 files" in entry for entry in page.evaluate("counts")))
            self.assertEqual(self.stories.get(pin)[0]["tip"], root)
            browser.close()

    def test_narrow_story_diff_keeps_both_commit_points_tappable(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        self.file("math.py", "limit = 5\n")
        self.commit("Update limit")
        self.add(name="Payment limits", commit="HEAD")
        self.app.preferences.values["landing"] = "stories"
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page(viewport={"width": 320, "height": 740}, has_touch=True)
            page.set_default_timeout(6500)
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            sut = find(".reviewNext").tap

            # Act
            sut()

            # Assert
            self._check_commit_controls(page, find, expect)
            browser.close()

    def test_review_next_skips_a_clean_live_slice_until_a_save(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        self.add(name="Draft")
        self.add(name="Checkpoint", commit="HEAD")
        self.app.preferences.values["landing"] = "stories"
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page()
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            action = find(".reviewNext")
            expect(find(".sliceCount").first).to_have_text("Watching")
            expect(action).to_have_accessible_name("Review next · Checkout · Checkpoint")
            find("#searchReviews").fill("Draft")
            expect(action).to_be_hidden()
            self.file("draft.md", "Ready to review\n")
            sut = find("#refresh").click

            # Act
            sut()

            # Assert
            expect(action).to_have_accessible_name("Review next · Checkout · Draft")
            action.click()
            expect(find(".reader")).to_contain_text("Ready to review")
            browser.close()

    def test_review_next_respects_story_order_search_and_collapsed_groups(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        first = self.add(name="First", commit="HEAD^")
        self.add(name="Second", commit="HEAD")
        self.file("working.md", "Live draft\n")
        self.add(name="Third")
        self.stories.edit("review", first, self.view(first)["version"])
        self.app.preferences.values["landing"] = "stories"
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page(viewport={"width": 390, "height": 740})
            page.set_default_timeout(6500)
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            action = find(".reviewNext")
            search = find("#searchReviews")
            expect(action).to_have_accessible_name("Review next · Checkout · Second")
            search.fill("First")
            expect(action).to_be_hidden()
            search.fill("Third")
            expect(action).to_have_accessible_name("Review next · Checkout · Third")
            action.click()
            expect(find("#sliceIndex")).to_have_text("3 / 3")
            find("#backHome").click()
            expect(search).to_have_value("Third")
            expect(action).to_be_focused()
            search.fill("")
            find(".storyTitle").click()
            expect(find(".storyRows")).to_be_hidden()
            sut = action.press

            # Act
            sut("Enter")

            # Assert
            expect(find("#sliceIndex")).to_have_text("2 / 3")
            find("#reviewSlice").click()
            expect(find("#reviewSlice")).to_have_attribute("aria-pressed", "true")
            find("#backHome").click()
            expect(find(".storyRows")).to_be_hidden()
            expect(action).to_have_accessible_name("Review next · Checkout · Third")
            expect(action).to_be_focused()
            action.press("Enter")
            find("#reviewSlice").click()
            expect(find("#reviewSlice")).to_have_attribute("aria-pressed", "true")
            find("#backHome").click()
            expect(action).to_be_hidden()
            expect(find(".storyTitle")).to_be_focused()
            expect(find(".storyProgress")).to_have_text("3 / 3 reviewed")
            browser.close()

    def test_story_changes_preserve_focus_and_filtering_across_reorders(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        latest = self.add(name="Latest", commit="HEAD")
        self.add(name="Root", commit="HEAD^")
        current = self.add(name="Current")
        self.app.preferences.values["landing"] = "stories"
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page()
            page.set_default_timeout(9000)
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            rows = find(".sliceOpen")
            expect(rows).to_have_text(["Latest", "Root", "Current"])
            original = rows.last.element_handle()
            find(".editSlice").first.click()
            find("#slicePosition").select_option("3")
            find("#saveStoryEdit").click()
            expect(rows).to_have_text(["Root", "Current", "Latest"])
            expect(rows.last).to_be_focused()
            expect(find(".sliceNumber")).to_have_text(["01", "02", "03"])
            self.assertTrue(original.evaluate("button=>button.isConnected"))
            find(".editStory").click()
            find("#editStoryTitle").fill("Shipping")
            find("#saveStoryEdit").click()
            expect(find(".storyTitle")).to_have_text("Shipping")
            expect(find(".appendSlice")).to_have_attribute("aria-label", "Add slice to Shipping")
            search = find("#searchReviews")
            search.fill("Shipping Current")
            expect(find(".sliceOpen:visible")).to_have_text("Current")
            search.press("Escape")
            expect(find(".sliceOpen:visible")).to_have_count(3)
            self.assertTrue(original.evaluate("button=>button.isConnected"))
            rows.first.click()
            expect(find("#storyJump option")).to_have_text(["1. Root", "2. Current", "3. Latest"])
            find("#backHome").click()
            find(".storyTitle").click()
            expect(rows.first).to_be_hidden()
            search.fill("Latest")
            expect(find(".sliceOpen:visible")).to_have_text("Latest")
            search.press("Escape")
            expect(rows.first).to_be_hidden()
            # Two moves between polls swap the outer rows but leave the
            # middle slice at the same index in the final snapshot.
            find(".storyTitle").click()
            find(".editStory").click()
            self.cli("move", latest, "1")
            self.cli("move", current, "2")
            page.keyboard.press("Escape")
            sut = find("#refresh").click

            # Act
            sut()

            # Assert
            expect(rows).to_have_text(["Latest", "Current", "Root"])
            expect(find(".sliceNumber")).to_have_text(["01", "02", "03"])
            self.assertTrue(original.evaluate("button=>button.isConnected"))
            rows.nth(1).click()
            expect(find("#storyJump option")).to_have_text(["1. Latest", "2. Current", "3. Root"])
            browser.close()

    def test_browser_cli_and_worktree_review_round_trip(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        self.file("math.py", "a live edit\n")
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page()
            page.set_default_timeout(8000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            find(".addToStory").click()
            find("#storyName").fill("Checkout")
            find("#sliceLabel").fill("Live draft")
            find("#saveSlice").click()
            expect(find(".sliceOpen")).to_have_count(1)
            find(".appendSlice").click()
            find("#useCommit").click()
            find("#saveSlice").click()
            expect(find(".sliceTitle")).to_have_text(["Live draft", "Change"])
            self.cli("add", "Another story", "--commit", "HEAD~1")
            expect(find(".storyCard")).to_have_count(2, timeout=9500)
            find("#searchReviews").fill("live draft")
            expect(find(".sliceLine:visible")).to_have_count(1)
            find("#searchReviews").press("Enter")
            expect(find(".reader")).to_contain_text("a live edit")
            sut = find("#reviewSlice").click

            # Act
            sut()

            # Assert
            expect(find("#reviewSlice")).to_have_attribute("aria-pressed", "true")
            self.file("math.py", "another edit\n")
            expect(find(".reader")).to_contain_text("another edit", timeout=10000)
            expect(find("#reviewSlice")).to_have_attribute("aria-pressed", "false")
            page.keyboard.press("Shift+ArrowRight")
            expect(find("#sliceIndex")).to_have_text("2 / 2")
            expect(find("#nextSlice")).to_be_disabled()
            expect(find("#status")).to_have_text("Pinned")
            expect(find("#storyJump optgroup")).to_have_count(2)
            find("#storyJump").select_option(index=0)
            expect(find("#readingStory")).to_have_text("Another story")
            expect(find(".reader")).to_be_visible()
            page.reload()
            expect(find("#readingStory")).to_have_text("Another story")
            find("#backHome").click()
            expect(find("#listTitle")).to_be_visible()
            expect(find("#listTitle")).to_have_text("Stories")
            page.set_viewport_size(dict(width=360, height=740))
            expect(find(".storyCard")).to_have_count(2)
            self.assertTrue(page.evaluate("document.querySelector('#dashboard').scrollWidth <= innerWidth"))
            self.assertEqual(errors, [])
            browser.close()

    def _check_non_commits(self, pin: str, start: str, tree: str, missing: str, original: list[Story]) -> None:
        for base, end in [(start, tree), (tree, self.head), (missing, self.head), (start, missing)]:
            with self.subTest(base=base, end=end), self.assertRaises(ReviewError):
                self.edit_range(pin, base, end)
            self.assertEqual(self.stories.list(), original)

    def _check_invalid_comparisons(self, item: str, original: list[Story]) -> None:
        for base, commit in [("missing", "HEAD"), (None, "HEAD~1"), ("HEAD", "HEAD"),
                             ("HEAD^", None), ([], "HEAD"), ("HEAD", "-x")]:
            with self.subTest(base=base, commit=commit), self.assertRaises(ReviewError):
                self.edit_range(item, base, commit)
            self.assertEqual(self.stories.list(), original)

    def _check_summary_counts(self, span: str, diff: dict[str, object]) -> None:
        for field in ("added", "removed", "count"):
            self.assertEqual(self.summary(span)[field], diff[field])

    def _check_no_retained_text(self) -> None:
        for memory in (self.app.story_reader.memo, self.app.story_summaries.recent, self.stories.list()):
            self.assertNotIn("same length", repr(memory))

    def _save_concurrently(self) -> list[Registration]:
        def save(n: int) -> Registration:
            db = StoryStore(self.path)
            try:
                return db.add(self.tree, title="CHECKOUT" if n % 2 else "Checkout", commit="HEAD")
            finally:
                db.close()

        with ThreadPoolExecutor(max_workers=4) as workers:
            saved = list(workers.map(save, range(6)))
        return saved

    def _try_invalid_revisions_and_names(self) -> None:
        for kwargs in (dict(commit="missing-branch"), dict(commit="-x"), dict(commit=""), dict(commit="HEAD:path"),
                       dict(commit="HEAD", base="HEAD"), dict(name="   "), dict(name="two\nlines"),
                       dict(base="missing"), dict(commit=["HEAD"])):
            with self.subTest(options=kwargs), self.assertRaises(ReviewError):
                self.add(**kwargs)

    def _check_invalid_requests(self, app: Dashboard, data: dict[str, str]) -> None:
        for bad in (dict(data, root=str(self.repo)), dict(data, tree=str(self.repo)),
                    dict(data, tree="0"*32), b"not json", b"x"*8193, None):
            self.assertEqual(post(app, bad)[0], 400)

    def _check_commit_controls(self, page: Page, find: Callable[[str], Locator], expect: Callable[..., object]) -> None:
        for layout, labels in [("#oneSide", "#meta"), ("#sideBySide", "#sideNames")]:
            find(layout).tap()
            for point, selector in [(".startCommit", "#editBase"), (".endCommit", "#editCommit")]:
                find(labels + " " + point).tap()
                expect(find(selector)).to_be_focused()
                page.keyboard.press("Escape")
