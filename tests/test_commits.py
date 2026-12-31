"""Exercise repository history separately from the live worktree and Git graph."""
from __future__ import annotations

from typing import TYPE_CHECKING, ValuesView

if TYPE_CHECKING:
    from test_dashboard import Locator, Request, Route
from pathlib import Path
from contextlib import ExitStack
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import running
from test_stories import post
from dashboard import Dashboard
from live_git import Checkout
from local_git import ReviewError
from worktrees import WorktreeRow
import graph


class CommitTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.tree = Checkout.locate(self.repo)

    def history(self, **data: object) -> graph.History:
        return graph.history(self.tree, dict(overview=True, **data))

    def _assert_first_parent_counts(self, tips: list[str], counts: dict[str, graph.Counts]) -> None:
        for tip in tips:
            comparison = graph.compare(self.tree, {"tip": tip})
            with self.subTest(tip=tip):
                for key in ("count", "added", "removed"):
                    self.assertEqual(counts[tip][key], comparison[key])

    def test_visible_totals_match_first_parent_diffs_in_one_batch(self) -> None:
        # Arrange
        self.git("switch", "-q", "-c", "topic", "HEAD~1")
        (self.repo / "new file.bin").write_bytes(b"\0binary")
        self.commit("Binary")
        self.git("switch", "-q", "-")
        self.git("merge", "-q", "--no-ff", "-m", "Merge", "topic")
        self.git("commit", "-q", "--allow-empty", "-m", "Empty")
        self.file("uncommitted", "private\n")
        items = self.history()["commits"]
        tips = [row["oid"] for row in items]
        empty, merge = tips[:2]
        self.assertEqual(len(tips), 5)
        config = {}
        graph.history(self.tree, {}, config=config)
        with patch.object(graph.LiveRepo, "stream", autospec=True, side_effect=graph.LiveRepo.stream) as git:
            sut = graph.counts

            # Act
            counts = sut(self.tree, {"tips": [*tips, merge]}, config=config)

        # Assert
        self.assertEqual([call.args[1] for call in git.call_args_list], ["diff-tree"])
        self.assertEqual(counts[empty]["count"], 0)
        self.assertEqual(counts[merge]["count"], 1)
        self._assert_first_parent_counts(tips, counts)

    def test_search_matches_commit_details_and_changed_paths_across_pages(self) -> None:
        # Arrange
        self.file("Øresund notes.md", "added\n")
        self.commit("Guide\n\nTravel journal")
        self.git("tag", "-a", "preview", "-m", "Ready")
        self.git("branch", "release")
        self.git("commit", "-q", "--allow-empty", "-m", "Next")
        sut = self.history

        # Act
        match, = sut(query="JOURNAL øresund release")["commits"]

        # Assert
        self.assertEqual(match["match"], "Øresund notes.md")
        self.assertIn("tag: preview", match["refs"])
        self.assertEqual(self.history(query=match["oid"][:8])["commits"][0]["subject"], "Guide")
        self.assertEqual(self.history(branch="refs/heads/release", query="Next")["commits"], [])
        self.assertEqual(self.history(query="gone.txt")["commits"][-1]["subject"], "Base")
        self.assertEqual(graph.history(self.tree, {"query": "gone.txt"})["commits"], [])
        with patch.object(graph, "SEARCH_BATCH", 2):
            result = self.history(query="math.py")
            self.assertEqual(result["commits"], [])
            cursor = dict(query="math.py", stamp=result["stamp"], offset=result["next"])
            older = self.history(**cursor)
            self.assertEqual([c["subject"] for c in older["commits"]], ["Change", "Base"])
            self.assertIsNone(older["next"])
            self.git("branch", "moved")
            with self.assertRaisesRegex(ReviewError, "History changed"):
                self.history(**cursor)

    def test_detached_worktree_and_aliases_share_history_without_duplicate_tips(self) -> None:
        # Arrange
        other = self.home.parent / "side"
        self.git("branch", "alias")
        self.git("worktree", "add", "-q", "--detach", str(other))
        self.git("-C", str(other), "commit", "-q", "--allow-empty", "-m", "Detached")
        sut = graph.history

        # Act
        history = sut(self.tree, {"overview": True})

        # Assert
        self._assert_shared_tips(history)
        self._assert_shared_tips(graph.history(Checkout.locate(other), {"overview": True}))

    def _assert_shared_tips(self, history: graph.History) -> None:
        self.assertEqual([item["subject"] for item in history["commits"]], ["Detached", "Change", "Base"])
        self.assertIn("alias", history["commits"][1]["refs"])

    def test_history_walk_uses_the_same_tip_as_the_branch_labels(self) -> None:
        # Arrange
        # A commit made between ref discovery and log must not move a label
        # onto an unrelated result or produce an unstable page cursor.
        original = graph.references

        def advance(repo: graph.LiveRepo) -> tuple[bytes, ValuesView[str], str]:
            snapshot = original(repo)
            self.git("commit", "-q", "--allow-empty", "-m", "Advance")
            return snapshot

        with patch.object(graph, "references", advance), patch.object(graph, "PAGE", 1):
            sut = self.history

            # Act
            before = sut()

        # Assert
        self.assertEqual(before["commits"][0]["subject"], "Change")
        self.assertEqual(before["branches"][0]["oid"], before["commits"][0]["oid"])
        with self.assertRaisesRegex(ReviewError, "History changed"):
            self.history(offset=before["next"], stamp=before["stamp"])
        self.assertEqual(self.history()["commits"][0]["subject"], "Advance")

    def test_empty_history_and_non_commit_tags(self) -> None:
        # Arrange
        self.git("tag", "a-file", "HEAD:math.py")
        self.git("tag", "a-folder", "HEAD^{tree}")
        self.assertEqual(len(self.history()["commits"]), 2)
        empty = self.home.parent / "empty"
        self.git("init", "-q", "--template=", str(empty))
        sut = graph.history

        # Act
        data = sut(Checkout.locate(empty), {"overview": True})

        # Assert
        self.assertEqual(data["commits"], [])
        self.assertIsNone(data["next"])

    def test_shallow_tip_never_uses_the_whole_tree_as_a_diff(self) -> None:
        # Arrange
        # Model a shallow checkout entirely locally, with no clone transport.
        head, parent = self.git("rev-list", "HEAD").decode().splitlines()
        (self.store / "shallow").write_text(head + "\n", encoding="utf-8", newline="\n")
        self.assertEqual(graph.counts(self.tree, {"tips": [head]})[head]["count"], 3)
        self.assertEqual(self.history(query="util.py")["commits"], [])
        self.assertEqual(self.history(query="gone.txt")["commits"][0]["match"], "gone.txt")
        (self.store / "objects" / parent[:2] / parent[2:]).rename(self.store / "missing-parent")
        sut = self.history

        # Act
        tip, = sut()["commits"]

        # Assert
        self.assertEqual(graph.counts(self.tree, {"tips": [tip["oid"]]}), {})
        self.assertEqual(self.history(query="math.py")["commits"], [])
        with self.assertRaisesRegex(ReviewError, "shallow"):
            graph.compare(self.tree, {"tip": tip["oid"]})

    def _assert_invalid_count_requests(self, server: Dashboard, request: dict[str, object], path: str, row: WorktreeRow) -> None:
        for invalid in (dict(tree="0"*32), dict(tips=[]), dict(tips=["--all"]), dict(tips=[{}]),
                        dict(tips=[row["oid"]]*25), dict(tips=["HEAD"]), dict(base=row["oid"])):
            with self.subTest(invalid=invalid):
                self.assertEqual(post(server, request | invalid, path=path)[0], 400)

    def test_count_endpoint_requires_an_open_checkout_and_a_small_list_of_full_ids(self) -> None:
        # Arrange
        with running(Dashboard(0, [self.repo], self.home)) as server:
            row, = server.list_trees()
            request: dict[str, object] = dict(tree=row["id"], tips=[row["oid"]])
            path = "/api/graph/counts"
            sut = post

            # Act
            code, counts = sut(server, request, path=path)

            # Assert
            self.assertEqual(code, 200)
            self.assertEqual(counts[row["oid"]]["count"], 3)
            self._assert_invalid_count_requests(server, request, path, row)
            self.git("config", "filter.new.clean", "must-not-run")
            self.assertIn("filters", post(server, request, path=path)[1]["error"])
            self.assertEqual(server.stories.list(), [])


class CommitNavigation(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.expect, playwright, binary = self.browser_tools()
        self.file("working.md", "a staged change\n")
        self.git("add", "working.md")
        self.file("draft.md", "only in my checkout\n")
        self.head, self.parent = self.git("rev-list", "HEAD").decode().splitlines()
        self.git("branch", "earlier", self.parent)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.app = stack.enter_context(running(Dashboard(0, [self.repo], self.home)))
        pw = stack.enter_context(playwright())
        browser = pw.chromium.launch(executable_path=binary)
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 1280, "height": 800})
        self.page.set_default_timeout(6000)
        self.errors = []
        self.page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        self.find = self.page.locator

    def tearDown(self) -> None:
        self.assertEqual(self.errors, [])

    def start(self) -> None:
        self.page.goto(self.app.origin + "/#" + self.app.token)
        self.find("#commitsTab").click()
        self.expect(self.find("#commitsTab")).to_have_attribute("aria-pressed", "true")
        self.expect(self.find(".watchRow")).to_be_visible()
        self.expect(self.find(".commitFiles").first).to_have_text("3 files")

    def _assert_private_route(self, route: str) -> None:
        for private in (self.head, self.parent, str(self.repo), "Change"):
            self.assertNotIn(private, route)

    def _step_between_worktree_and_commits(self, search: Locator, rows: Locator) -> None:
        search.press("ArrowDown")
        self.expect(self.find(".watchRow")).to_be_focused()
        self.page.keyboard.press("ArrowDown")
        self.expect(rows.first).to_be_focused()
        self.page.keyboard.press("Enter")
        self.expect(self.find("#resultPosition")).to_have_text("2 / 3")
        self.find('.fileItem[aria-label="math.py"]').click()
        self.page.keyboard.press("Shift+ArrowDown")
        self.expect(self.find("#meta")).to_contain_text("Empty tree")
        self.expect(self.find("#nextResult")).to_be_disabled()
        self.find("#previousResult").click()
        self.expect(self.find("#fileName")).to_contain_text("math.py")
        self.page.keyboard.press("Shift+ArrowUp")
        self.expect(self.find("#compare")).to_be_visible()
        self.expect(self.find(".fileItem")).to_have_count(2)
        self.find("#nextResult").click()
        self.find("#nextResult").click()
        self.expect(self.find("#liveBranch")).to_contain_text(self.parent[:8])
        self.expect(self.find("#meta")).to_contain_text("Empty tree")

    def _search_and_dismiss_commit(self) -> tuple[Locator, Locator]:
        search = self.find("#searchReviews")
        rows = self.find(".commitRow")
        # The live worktree has the same latest subject. Enter while the
        # search is still loading should open the matching commit.
        search.fill("Change")
        search.press("Enter")
        self.expect(self.find("#liveBranch")).to_contain_text(self.head[:8])
        self.expect(self.find(".fileItem")).to_have_count(3)
        self.expect(self.find("#compare")).to_be_hidden()
        self.page.keyboard.press("Escape")
        self.expect(search).to_have_value("Change")
        self.expect(rows.first).to_be_focused()
        self.page.keyboard.press("Escape")
        self.expect(rows).to_have_count(2)
        return search, rows

    def test_next_commit_opens_while_the_previous_diff_is_still_pending(self) -> None:
        # Arrange
        self.start()
        held: list[Route] = []
        self.page.route("**/api/graph/diff", lambda route: held.append(route), times=1)
        with self.page.expect_request("**/api/graph/diff"):
            self.find(".commitRow").first.click()
        self.expect(self.find("#resultPosition")).to_have_text("2 / 3")
        sut = self.find("#nextResult")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#liveBranch")).to_contain_text(self.parent[:8])
        self.expect(self.find("#meta")).to_contain_text("Empty tree")
        self.assertEqual(len(held), 1)

    def test_immediate_search_and_result_steps_restore_the_selected_comparison(self) -> None:
        # Arrange
        self.start()
        search, rows = self._search_and_dismiss_commit()
        self._step_between_worktree_and_commits(search, rows)
        self.page.go_back()
        self.expect(rows.last).to_be_focused()
        sut = self.page

        # Act
        sut.go_forward()

        # Assert
        self.expect(self.find("#meta")).to_contain_text("Empty tree")
        self.expect(self.find("#resultPosition")).to_have_text("3 / 3")
        route = str(self.page.evaluate("history.state.route"))
        self._assert_private_route(route)
        self.assertEqual(self.page.url, self.app.origin + "/")

    @patch.object(graph, "PAGE", 1)
    def test_page_filter_and_pin_the_exact_older_commit(self) -> None:
        # Arrange
        self.start()
        rows = self.find(".commitRow")
        self.expect(rows).to_have_count(1)
        self.find("#moreCommits").press("Enter")
        self.expect(rows.last).to_be_focused()
        self.expect(rows).to_have_count(2)
        self.find("#commitBranch").select_option(label="earlier")
        self.expect(rows).to_have_count(1)
        self.expect(rows).to_contain_text("Base")
        search = self.find("#searchReviews")
        search.fill("gone.txt")
        self.expect(rows).to_contain_text("gone.txt")
        self.expect(self.find("#watchTable")).to_be_hidden()
        self.find("#treesTab").click()
        self.expect(search).to_have_value("")
        search.fill("Change")
        self.find("#commitsTab").click()
        self.expect(search).to_have_value("gone.txt")
        self.expect(self.find("#commitBranch")).to_have_value("refs/heads/earlier")
        self.find(".pinCommit").click()
        self.expect(self.find("#useCommit")).to_have_attribute("aria-pressed", "true")
        self.expect(self.find("#commitSelect")).to_have_value(self.parent)
        self.find("#storyName").fill("Review the beginning")
        sut = self.find("#saveSlice")

        # Act
        sut.click()

        # Assert
        self.expect(self.find(".sliceOpen")).to_be_visible()
        self.assertEqual(self.app.stories.list()[0]["slices"][0]["tip"], self.parent)
        self.page.go_back()
        self.expect(self.find(".pinCommit")).to_be_focused()
        self.expect(search).to_have_value("gone.txt")
        self.find("#treesTab").click()
        self.expect(search).to_have_value("Change")

    def _visit_commit_and_worktree(self) -> None:
        self.find("#treesTab").click()
        latest = self.find(".treeCommit")
        self.expect(latest).to_contain_text(self.head[:8])
        latest.click()
        self.expect(self.find("#liveBranch")).to_contain_text("Change")
        self.expect(self.find(".fileItem")).to_have_count(3)
        self.expect(self.find("#resultSteps")).to_be_hidden()
        self.find("#backHome").click()
        self.expect(latest).to_be_focused()
        self.find(".watchRow").click()
        self.expect(self.find(".fileItem")).to_have_count(2)
        self.expect(self.find("#compare")).to_be_visible()
        self.page.keyboard.press("Escape")
        self.expect(self.find(".watchRow")).to_be_focused()

    def _assert_controls_fit_narrow_screens(self) -> None:
        for target in ("#compare", "#liveBranch"):
            if target == "#liveBranch":
                self.find("#nextResult").click()
                self.expect(self.find("#liveBranch")).to_contain_text("Change")
            for width in (320, 390, 520, 521, 800, 881, 1024, 1280):
                self.page.set_viewport_size({"width": width, "height": 740})
                self.expect(self.find(target)).to_be_in_viewport()
                self.expect(self.find("#nextResult")).to_be_in_viewport()
                for element in ("#liveBar", "#appBar"):
                    self.assertTrue(self.find(element).evaluate("e=>e.scrollWidth<=e.clientWidth"), (width, element))

    def test_worktree_and_latest_commit_are_independent_even_on_narrow_screens(self) -> None:
        # Arrange
        self.start()
        self.find("#updateBtn").evaluate("e=>{e.hidden=false;e.classList.add('available')}")
        self._visit_commit_and_worktree()
        self.find("#commitsTab").click()
        sut = self.find(".watchRow")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#compare")).to_be_visible()
        self._assert_controls_fit_narrow_screens()

    def _assert_row_widths(self, row: Locator) -> None:
        for width in (320, 676, 820, 1280):
            self.page.set_viewport_size({"width": width, "height": 800})
            self.assertTrue(row.evaluate("e=>e.scrollWidth<=e.clientWidth"), width)

    def test_long_latest_commit_keeps_worktree_actions_clickable(self) -> None:
        # Arrange
        self.git("commit", "-qm", "A long title for the working file " * 15)
        self.page.goto(self.app.origin + "/#" + self.app.token)
        self.find("#treesTab").click()
        row = self.find(".worktreeEntry")
        self.expect(row).to_be_visible()
        self._assert_row_widths(row)
        sut = row.locator(".addToStory")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#sliceDialog")).to_be_visible()
        self.expect(self.find("#useLive")).to_have_attribute("aria-pressed", "true")
        self.page.keyboard.press("Escape")
        self.expect(self.find("#sliceDialog")).to_be_hidden()
        row.locator(".treeCommit").click()
        self.expect(self.find("#fileName")).to_contain_text("working.md")

    def test_unmerged_commit_keeps_its_title_and_id_when_the_picker_loads(self) -> None:
        # Arrange
        side = self.git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "Side review").decode().strip()
        self.git("branch", "topic", side)
        self.page.goto(self.app.origin + "/#" + self.app.token)
        self.find("#commitsTab").click()
        search = self.find("#searchReviews")
        search.fill("does-not-exist")
        self.expect(self.find("#commitStatus")).to_have_text("No matching commits.")
        self.find("#clearCommitSearch").click()
        self.expect(search).to_be_focused()
        self.expect(search).to_have_value("")
        with self.page.expect_response("**/api/stories/commits/*"):
            self.find(".commitEntry").filter(has_text="Side review").locator(".pinCommit").click()
        self.expect(self.find("#commitSelect")).to_have_value(side)
        self.expect(self.find("#commitSelect option:checked")).to_contain_text("Side review")
        self.find("#storyName").fill("Review side branch")
        sut = self.find("#saveSlice")

        # Act
        sut.click()

        # Assert
        self.expect(self.find(".sliceOpen")).to_be_visible()
        self.assertEqual(self.app.stories.list()[0]["slices"][0]["tip"], side)
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), self.head)

    def test_delayed_pin_does_not_open_over_another_view(self) -> None:
        # Arrange
        self.start()
        held = []
        self.page.route("**/api/stories", lambda route: held.append(route), times=1)
        with self.page.expect_request("**/api/stories"):
            self.find(".pinCommit").first.click()
        self.find("#treesTab").click()
        with self.page.expect_response("**/api/stories") as response:
            held[0].continue_()
        response.value.finished()
        sut = self.find(".treeCommit")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#sliceDialog")).to_be_hidden()
        self.expect(self.find("#liveBranch")).to_contain_text("Change")

    def _record_graph_requests(self) -> list[Request]:
        requests: list[Request] = []

        def record(request: Request) -> None:
            if request.url.endswith("/api/graph"):
                requests.append(request)

        self.page.on("request", record)
        return requests

    def test_late_search_cannot_replace_results_and_refresh_picks_up_new_commits(self) -> None:
        # Arrange
        requests = self._record_graph_requests()
        self.start()
        search = self.find("#searchReviews")
        rows = self.find(".commitTitle")
        delayed = []
        self.page.route("**/api/graph", lambda route: delayed.append(route), times=1)
        with self.page.expect_request("**/api/graph"):
            search.fill("math.py")
        search.fill("Base")
        self.expect(rows).to_have_text(["Base"])
        with self.page.expect_response("**/api/graph"):
            delayed[0].continue_()
        self.expect(rows).to_have_text(["Base"])
        search.press("Escape")
        self.expect(rows).to_have_text(["Change", "Base"])
        self.assertEqual(len(requests), 3)

        self.git("commit", "-qm", "Publish working file")
        sut = self.find("#refresh")

        # Act
        sut.click()

        # Assert
        self.expect(rows).to_have_text(["Publish working file", "Change", "Base"])
        self.expect(self.find(".commitFiles").first).to_have_text("1 file")
        search.fill("Base")
        self.expect(rows).to_have_text(["Base"])
        search.press("Escape")
        self.expect(rows).to_have_text(["Publish working file", "Change", "Base"])

    def _create_linked_worktrees(self) -> None:
        for n in range(4):
            root = self.home.parent / f"session-{n}" / "project"
            self.git("worktree", "add", "-q", "-b", f"feature-{n}", str(root), "HEAD")
            (root/"new.txt").write_text("fresh\n", encoding="utf-8")

    def test_busy_repository_keeps_history_accessible_and_all_worktrees_reachable(self) -> None:
        # Arrange
        self._create_linked_worktrees()
        self.page.goto(self.app.origin + "/#" + self.app.token)
        self.find("#commitsTab").click()
        rows = self.find(".watchRow:visible")
        more = self.find("#expandLive")
        self.expect(more).to_have_text("Show all 5", timeout=10000)
        self.expect(rows).to_have_count(3)
        self.expect(self.find(".commitRow").first).to_be_in_viewport()
        sut = more

        # Act
        sut.click()

        # Assert
        self.expect(rows).to_have_count(5)
        labels = self.find(".watchRow:visible .watchHint").all_inner_texts()
        self.assertEqual(len(set(labels)), 5)
        self.assertTrue(any("session-3" in path for path in labels))
        self.expect(more).to_have_attribute("aria-expanded", "true")
        rows.last.click()
        self.expect(self.find(".fileItem").first).to_be_visible()
        self.page.go_back()
        self.expect(rows.last).to_be_focused()
        more.click()
        self.expect(rows).to_have_count(3)
        self.find("#treesTab").click()
        self.expect(rows).to_have_count(5)
        self.expect(more).to_be_hidden()

    def _record_count_batches(self) -> list[list[str]]:
        batches: list[list[str]] = []

        def record(request: Request) -> None:
            if request.url.endswith("/api/graph/counts"):
                batches.append(request.post_data_json["tips"])

        self.page.on("request", record)
        return batches

    def _create_commit_pages(self) -> None:
        for n in range(14):
            self.git("commit", "-q", "--allow-empty", "-m", f"Step {n}")

    def test_only_visible_rows_request_counts_and_search_can_restore_an_older_page(self) -> None:
        # Arrange
        self._create_commit_pages()
        batches = self._record_count_batches()
        self.page.set_viewport_size({"width": 1200, "height": 650})
        with patch.object(graph, "PAGE", 10):
            self.page.goto(self.app.origin + "/#" + self.app.token)
            self.find("#commitsTab").click()
            rows = self.find(".commitRow")
            self.expect(rows).to_have_count(10)
            self.expect(self.find(".commitFiles").first).to_be_visible()
            self.assertLess(sum(map(len, batches)), 10)
            self.find("#moreCommits").click()
            self.expect(rows).to_have_count(16)
            rows.last.scroll_into_view_if_needed()
            self.expect(rows.last.locator(".commitFiles")).to_have_text("3 files")
            self.find("#searchReviews").fill("Step 13")
            self.expect(rows).to_have_count(1)
            sut = self.find("#searchReviews")

            # Act
            sut.press("Escape")

            # Assert
            self.expect(rows).to_have_count(16)
            self.expect(rows.last.locator(".commitFiles")).to_have_text("3 files")
            rows.last.click()
            self.expect(self.find("#liveBranch")).to_contain_text("Base")
            self.page.go_back()
            self.expect(rows.last).to_be_focused()
            self.expect(rows.last).to_be_in_viewport()
