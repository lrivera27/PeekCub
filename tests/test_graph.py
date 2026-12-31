"""Graph traversal and the actual comparison opened by a graph selection."""
from __future__ import annotations
from contextlib import closing
from pathlib import Path
import shutil
from unittest.mock import patch

from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from test_dashboard import Locator, Page, Route

from test_dashboard import DashboardCase
from test_portable import running
from dashboard import Dashboard
from live_git import Checkout
from local_git import ReviewError
import graph


class GraphTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.checkout = Checkout.locate(self.repo)

    def _assert_query_aliases(self, topic: graph.Branch, branch: graph.History) -> None:
        for query in ("sIDE work", topic["oid"][:10], "topic"):
            self.assertEqual(graph.history(self.checkout, {"query": query})["commits"], branch["commits"][:1])

    def test_branches_merges_search_and_comparison(self) -> None:
        # Arrange
        self.git("branch", "topic", "HEAD~1")
        self.git("switch", "-q", "topic")
        self.file("topic.md", "topic\n")
        self.commit("Side work")
        self.git("switch", "-q", "-")
        self.git("merge", "--no-ff", "-q", "-m", "Merge", "topic")
        self.file("local.txt", "do not include")
        sut = graph.history

        # Act
        result = sut(self.checkout, {})

        # Assert
        merge, *rest = result["commits"]
        self.assertEqual(len(merge["parents"]), 2)
        topic = next(b for b in result["branches"] if b["name"] == "topic")
        branch = graph.history(self.checkout, {"branch": topic["ref"]})
        self.assertEqual([c["subject"] for c in branch["commits"]], ["Side work", "Base"])
        self._assert_query_aliases(topic, branch)
        first = graph.compare(self.checkout, {"tip": merge["oid"]})["model"]
        self.assertEqual([f["path"] for f in first["diff"]], ["topic.md"])
        root = rest[-1]["oid"]
        changes = graph.compare(self.checkout, {"base": root, "tip": merge["oid"]})
        self.assertEqual(changes["count"], 4)
        self.assertEqual(graph.compare(self.checkout, {"tip": root})["model"]["labels"][0], "Empty tree")

    def test_binary_pages_read_the_selected_revision_after_later_edits(self) -> None:
        # Arrange
        path = self.repo / "file.bin"
        path.write_bytes(b"\0initial")
        self.commit("Add binary")
        tip = self.git("rev-parse", "HEAD").decode().strip()
        path.write_bytes(b"\0replacement")
        self.commit("Replace binary")
        file, = graph.compare(self.checkout, {"tip": tip})["model"]["diff"]
        sut = graph.compare

        # Act
        page = sut(self.checkout, {"tip": tip, "page": 0, "version": file["version"]})

        # Assert
        self.assertEqual(bytes.fromhex(page["after"]), b"\0initial")

    def test_message_body_matches_and_stash_is_not_a_branch(self) -> None:
        # Arrange
        self.git("commit", "--allow-empty", "-qm", "Subject", "-m", "Additional context")
        self.file("math.py", "stash this")
        self.git("stash", "push", "-q")
        self.git("notes", "add", "-m", "local note")
        sut = graph.history

        # Act
        results = sut(self.checkout, {"query": "additional context"})

        # Assert
        self.assertEqual([c["subject"] for c in results["commits"]], ["Subject"])
        self.assertEqual(len(graph.history(self.checkout, {})["commits"]), 3)

    def test_branch_refresh_follows_the_selected_name_even_when_an_alias_stays_behind(self) -> None:
        # Arrange
        self.git("branch", "alias")
        ref = self.git("symbolic-ref", "HEAD").decode().strip()
        self.file("new.md", "new")
        self.commit("Advance")
        sut = graph.history

        # Act
        selected = sut(self.checkout, {"branch": ref})

        # Assert
        self.assertEqual(selected["commits"][0]["subject"], "Advance")
        self.assertEqual(graph.history(self.checkout, {"branch": "refs/heads/alias"})["commits"][0]["subject"], "Change")

    def test_page_continuity_and_moved_refs(self) -> None:
        # Arrange
        with patch.object(graph, "PAGE", 1):
            first = graph.history(self.checkout, {})
            cursor = dict(stamp=first["stamp"], offset=first["next"])
            sut = graph.history

            # Act
            second = sut(self.checkout, cursor)

            # Assert
            self.assertIsNone(second["next"])
            self.assertEqual(second["commits"][0]["oid"], first["commits"][0]["parents"][0])
            self.git("branch", "new")
            with self.assertRaises(ReviewError):
                graph.history(self.checkout, cursor)

    def test_reject_invalid_arguments(self) -> None:
        # Arrange
        sut = graph.history

        # Act
        with self.assertRaises(ReviewError) as rejected:
            sut(self.checkout, {"offset": -1})

        # Assert
        self.assertEqual(str(rejected.exception), "Invalid history page.")
        self._assert_rejected_filters_and_tips()

    def _assert_rejected_filters_and_tips(self) -> None:
        for data in ({"branch": "--all"}, {"query": []}):
            with self.assertRaises(ReviewError):
                graph.history(self.checkout, data)
        for tip in ("HEAD", "--help", [], "abc"):
            with self.assertRaises(ReviewError):
                graph.compare(self.checkout, {"tip": tip})

    def test_history_and_comparison_recheck_config_after_discovery(self) -> None:
        # Arrange
        with Dashboard(roots=[self.repo]) as server:
            row, = server.list_trees()
            config = server.trees.config(row["id"])
            self.git("config", "filter.new.clean", "must-not-run")
            sut = graph.history

            # Act
            with self.subTest(read=sut), self.assertRaisesRegex(ReviewError, "filters") as blocked:
                sut(self.checkout, {"tip": row["oid"]}, config=config.copy())

            # Assert
            self.assertIn("filters", str(blocked.exception))
            with self.subTest(read=graph.compare), self.assertRaisesRegex(ReviewError, "filters"):
                graph.compare(self.checkout, {"tip": row["oid"]}, config=config.copy())

    def _check_picker_widths(self, page: Page, expect: Callable[..., object]) -> None:
        for width in (320, 390, 768, 911, 920, 1031, 1050, 1280):
            page.set_viewport_size({"width": width, "height": 800})
            expect(page.locator("#browseStories")).to_be_in_viewport()
            expect(page.locator("#openGraph")).to_be_hidden()
            page.locator("#menuButton").click()
            expect(page.locator("#openGraph")).to_be_in_viewport()
            page.keyboard.press("Escape")
            self.assertTrue(page.locator("#appBar").evaluate("e=>e.scrollWidth<=e.clientWidth"), width)

    def _select_other_repository_by_keyboard(self, page: Page, expect: Callable[..., object], second: Path) -> None:
        page.locator("#menuButton").press("ArrowDown")
        page.keyboard.press("g")
        expect(page.locator("#openGraph")).to_be_focused()
        page.keyboard.press("Enter")
        page.locator(".graphRepo").filter(has_text=self.repo.name).click()
        expect(page.locator("#liveName")).to_have_text(self.repo.name)
        expect(page.locator("#diff")).to_be_visible()
        page.locator("#backHome").click()
        expect(page.locator("#listTitle")).to_have_text("Repositories")
        page.locator("#menuButton").click()
        page.locator("#openGraph").click()
        expect(page.locator(".graphRepo")).to_have_count(2)
        page.locator("#graphFilter").press("ArrowDown")
        expect(page.locator(".graphRepo").first).to_be_focused()
        page.keyboard.press("End")
        expect(page.locator(".graphRepo").last).to_be_focused()
        page.keyboard.press("ArrowDown")
        expect(page.locator("#graphFilter")).to_be_focused()
        page.locator("#graphFilter").fill("no-result")
        expect(page.locator("#graphNoMatch")).to_be_visible()
        page.locator("#graphFilter").fill("other-project")
        page.locator("#graphFilter").press("Enter")
        expect(page.locator("#liveName")).to_have_text(second.name)
        expect(page.locator("#diff")).to_be_visible()

    def test_graph_from_repositories_and_repository_picker(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        second = self.home.parent / "other-project"
        shutil.copytree(self.repo, second)
        self.file("working.md", "new\n")
        with running(Dashboard(0, [self.repo, second], self.home)) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page()
                page.set_default_timeout(7000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#" + server.token)
                expect(page.locator(".repoCard")).to_have_count(2)
                page.locator("#updateBtn").evaluate("e=>{e.hidden=false;e.classList.add('available')}")
                self._check_picker_widths(page, expect)
                self._select_other_repository_by_keyboard(page, expect, second)
                page.reload()
                expect(page.locator("#liveName")).to_have_text(second.name)
                page.locator(".graphRow:not(.graphLive)").last.click()
                expect(page.locator("#liveBranch")).to_contain_text("Base")
                page.go_back()
                expect(page.locator("#listTitle")).to_have_text("Repositories")
                page.locator("#menuButton").click()
                page.locator("#openGraph").click()
                expect(page.locator("#graphPicker")).to_be_visible()
                sut = page

                # Act
                sut.go_forward()

                # Assert
                expect(page.locator("#graphPicker")).not_to_be_visible()
                expect(page.locator("#liveName")).to_have_text(second.name)
                expect(page.locator("#liveBranch")).to_contain_text("Base")
                self.assertEqual(errors, [])

    def _recover_live_diff_and_refresh_history(self, page: Page, expect: Callable[..., object], rows: Locator) -> None:
        page.locator(".graphLive").click()
        expect(page.locator("#fileName")).to_contain_text("working.md")
        page.route("**/view", lambda route: route.abort(), times=1)
        expect(page.locator("#waitingPanel h1")).to_have_text("Diff unavailable")
        expect(page.locator("#diff")).to_be_visible()
        self.git("switch", "-q", "-c", "different", "HEAD~1")
        expect(page.locator("#waitingPanel h1")).to_have_text("Worktree moved", timeout=10000)
        page.locator("#refresh").click()
        expect(page.locator("#liveBranch")).to_contain_text("different")
        page.locator("#graphSearch").fill("base")
        expect(rows).to_have_count(1)
        page.locator("#graphSearch").press("Escape")
        expect(rows).to_have_count(2)
        rows.last.click()
        self.git("switch", "-q", "-")
        self.git("commit", "--allow-empty", "-qm", "Newest")
        page.locator("#refresh").click()
        expect(rows).to_have_count(3)
        expect(page.locator(".graphRow[aria-pressed=true]")).to_contain_text("Base")
        page.locator("#graphSearch").fill("Newest")
        expect(rows).to_have_count(1)
        page.locator("#graphSearch").press("Escape")
        expect(rows).to_have_count(3)
        expect(rows.last).to_have_attribute("aria-pressed", "true")

    @patch.object(graph, "PAGE", 2)
    def test_graph_viewer(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        self.file("working.md", "new\n")
        with running(Dashboard(0, [self.repo], self.home)) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page(viewport={"width": 1300, "height": 800})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#" + server.token)

                def open_shortcuts(route: Route) -> None:
                    page.locator("#menuButton").click()
                    page.locator("#aboutBtn").click()
                    route.continue_()

                page.route("**/api/graph/diff", open_shortcuts, times=1)
                expect(page.locator("#projectPath")).to_have_text(str(self.repo))
                page.locator("#menuButton").click()
                page.locator("#openGraph").click(timeout=5000)
                expect(page.locator("#about")).to_be_visible()
                page.keyboard.press("Escape")
                rows = page.locator(".graphRow:not(.graphLive)")
                expect(rows).to_have_count(2)
                expect(page.locator('.graphRow[tabindex="0"]')).to_have_count(1)
                expect(page.locator(".fileItem")).to_have_count(3)
                page.locator(".fileItem").first.press("Shift+ArrowDown")
                expect(page.locator("#liveBranch")).to_contain_text("Base")
                expect(page.locator("#meta")).to_contain_text("Empty tree")
                page.locator("#graphBase").click()
                rows.first.click()
                expect(page.locator("#liveBranch")).to_contain_text("→")
                self._recover_live_diff_and_refresh_history(page, expect, rows)

                # A new graph starts on page one. Check keyboard paging independently.
                page.locator("#backHome").click()
                page.locator("#menuButton").click()
                page.locator("#openGraph").click()
                expect(rows).to_have_count(2)
                sut = page.locator("#graphMore")

                # Act
                sut.press("Enter")

                # Assert
                expect(rows).to_have_count(3)
                expect(rows.last).to_be_focused()
                page.locator("#backHome").click()
                expect(page.locator("#menuButton")).to_be_focused()
                self.assertEqual(errors, [])
                self.assertEqual(server.stories.list(), [])
