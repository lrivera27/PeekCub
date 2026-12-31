"""Round trips through the real browser history, worktrees, stories and graph."""
from __future__ import annotations
from contextlib import ExitStack
import os
import sys
import shutil
import unittest
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from test_dashboard import Locator, Request, Route

from test_dashboard import DashboardCase
from test_portable import running
from dashboard import Dashboard
from live_git import Checkout
from worktrees import project_id


class NavigationTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.expect, playwright, binary = self.browser_tools()
        self.other = self.home.parent / "second-project"
        shutil.copytree(self.repo, self.other)
        self.file("math.py", "staged change\n")
        self.git("add", "math.py")
        self.file("working.md", "saved change\n")
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.app = stack.enter_context(running(Dashboard(0, [self.repo, self.other], self.home)))
        self.app.choose_checkout = lambda: self.other
        pw = stack.enter_context(playwright())
        browser = pw.chromium.launch(executable_path=binary)
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 1280, "height": 800})
        self.page.set_default_timeout(6000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.find = self.page.locator
        self.page.goto(self.app.origin + "/#" + self.app.token)
        self.expect(self.find(".repoCard")).to_have_count(2)

    def tearDown(self) -> None:
        self.assertEqual(self.errors, [])

    def open_worktrees(self) -> None:
        self.find(".repoCard").filter(has_text=self.repo.name).click()
        self.expect(self.find("#projectPath")).to_have_text(str(self.repo))

    def open_graph(self) -> None:
        self.find("#menuButton").click()
        self.find("#openGraph").click()
        self.find(".graphRepo").filter(has_text=self.repo.name).click()

    def _record_graph_requests(self) -> list[Request]:
        requests: list[Request] = []

        def record_graph(request: Request) -> None:
            if request.url.endswith("/api/graph"):
                requests.append(request)

        self.page.on("request", record_graph)
        return requests

    def _without_periodic_checks(self) -> None:
        self.page.add_init_script("window.setInterval=()=>0")
        self.page.reload()
        self.expect(self.find(".repoCard")).to_have_count(2)

    @unittest.skipUnless(os.name == "nt" or sys.platform == "linux", "Requires native directory notifications")
    def test_successive_saves_refresh_the_worktree_list_without_polling(self) -> None:
        # Arrange
        self._without_periodic_checks()
        wait = "**/api/repositories/*/wait"
        with self.page.expect_request(wait):
            self.open_worktrees()
        with self.page.expect_request(wait):
            self.file("working.md", "one\ntwo\n")
        self.expect(self.find("#treeDelta .added")).to_have_text("+3")
        sut = self.file

        # Act
        sut("working.md", "one\ntwo\nthree\n")

        # Assert
        self.expect(self.find("#treeDelta .added")).to_have_text("+4")
        self.expect(self.find(".watchRow .added")).to_have_text("+4")

    @unittest.skipUnless(os.name == "nt" or sys.platform == "linux", "Requires native directory notifications")
    def test_new_linked_worktree_appears_without_polling(self) -> None:
        # Arrange
        self._without_periodic_checks()
        with self.page.expect_request("**/api/repositories/*/wait"):
            self.open_worktrees()
        linked = self.home.parent / "linked"
        sut = self.git

        # Act
        sut("worktree", "add", "-q", "-b", "live-checkout", str(linked))

        # Assert
        branch = self.find(".watchRow").filter(has_text="live-checkout")
        self.expect(branch).to_be_visible()
        self.expect(branch.locator(".watchHint")).to_have_text(str(linked))
        branch.click()
        self.expect(self.find("#liveBranch")).to_have_text("live-checkout")
        self.expect(self.find("#waitingPanel")).to_contain_text("No changes")

    @unittest.skipUnless(os.name == "nt" or sys.platform == "linux", "Requires native directory notifications")
    def test_new_commit_refreshes_history_without_polling(self) -> None:
        # Arrange
        self._without_periodic_checks()
        with self.page.expect_request("**/api/repositories/*/wait"):
            self.find(".repoEntry").filter(has_text=self.repo.name).locator(".repoCommits").click()
        self.expect(self.find(".commitTitle").first).to_have_text("Change")
        sut = self.commit

        # Act
        sut("Newly published work")

        # Assert
        self.expect(self.find(".commitTitle").first).to_have_text("Newly published work")
        self.expect(self.find(".watchRow:visible")).to_have_count(0)

    @unittest.skipUnless(os.name == "nt", "Native directory notifications require Windows")
    def test_visible_story_recounts_a_save_without_polling(self) -> None:
        # Arrange
        self.app.stories.add(Checkout.locate(self.repo), title="Live edits")
        self._without_periodic_checks()
        with self.page.expect_request("**/api/stories/wait"):
            self.find("#browseStories").click()
        self.expect(self.find(".sliceCount")).to_have_text("2 files")
        sut = self.file

        # Act
        sut("new.txt", "new file\n")

        # Assert
        self.expect(self.find(".sliceCount")).to_have_text("3 files")

    @unittest.skipUnless(os.name == "nt", "Native directory notifications require Windows")
    def test_all_files_shows_a_save_without_polling(self) -> None:
        # Arrange
        self._without_periodic_checks()
        self.open_worktrees()
        with self.page.expect_request("**/api/worktrees/*/files/wait"):
            self.find("#filesTab").click()
        self.expect(self.find("#fileName")).to_have_text("math.py")
        sut = self.file

        # Act
        sut("math.py", "fresh source\n")

        # Assert
        self.expect(self.find(".reader")).to_contain_text("fresh source")

    def test_spawned_checkout_opens_while_titles_and_counts_are_pending(self) -> None:
        # Arrange
        held: list[Route] = []
        self.page.route("**/api/repositories/*/titles", lambda route: held.append(route))
        self.page.route("**/api/worktrees/*", lambda route: held.append(route))
        with self.page.expect_request("**/api/worktrees/*"), self.page.expect_request("**/api/repositories/*/titles"):
            self.open_worktrees()
        self.expect(self.find(".watchIssue")).to_have_text("Checking…")
        linked = self.home.parent / "fresh"
        sut = self.git

        # Act
        sut("worktree", "add", "-q", "-b", "fresh-branch", str(linked))

        # Assert
        branch = self.find(".watchRow").filter(has_text="fresh-branch")
        self.expect(branch).to_be_visible()
        self.expect(branch.locator(".watchHint")).to_have_text(str(linked))
        self.expect(self.find(".commitRow")).to_have_count(0)
        branch.click()
        self.expect(self.find("#liveBranch")).to_have_text("fresh-branch")
        self.expect(self.find("#waitingPanel")).to_contain_text("No changes")
        self.assertGreaterEqual(len(held), 2)

    def test_pending_counts_from_the_previous_repo_do_not_occupy_the_new_list(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "--detach", str(self.home.parent / "one"))
        self.git("worktree", "add", "-q", "--detach", str(self.home.parent / "two"))
        main, first, second = self.app.list_trees(group=project_id(self.store))
        held: list[Route] = []
        path = "**/api/worktrees/"
        self.page.route(path + "*", lambda route: held.append(route), times=3)
        with (self.page.expect_request(path + main["id"]), self.page.expect_request(path + first["id"]),
              self.page.expect_request(path + second["id"])):
            self.open_worktrees()
        self.find("#backRepos").click()
        sut = self.find(".repoCard").filter(has_text=self.other.name)

        # Act
        sut.click()

        # Assert
        self.expect(self.find(".watchIssue")).to_have_text("Clean")
        self.expect(self.find(".watchHint")).to_have_text(str(self.other))
        self.assertEqual(len(held), 3)

    def test_worktree_totals_follow_the_selected_repository(self) -> None:
        # Arrange
        self.open_worktrees()
        self.expect(self.find("#changedTrees")).to_have_text("1 changed")
        self.expect(self.find("#treeDelta .added")).to_have_text("+2")
        self.expect(self.find("#treeDelta .removed")).to_have_text("−6")
        self.find("#backRepos").click()
        sut = self.find(".repoCard").filter(has_text=self.other.name)

        # Act
        sut.click()

        # Assert
        self.expect(self.find(".watchIssue")).to_have_text("Clean")
        self.expect(self.find("#worktreeTotals")).to_be_hidden()

    def test_late_inventory_cannot_replace_the_repository_selected_next(self) -> None:
        # Arrange
        held: list[Route] = []
        self.page.route("**/api/repositories/*/worktrees", lambda route: held.append(route), times=1)
        with self.page.expect_request("**/api/repositories/*/worktrees"):
            self.open_worktrees()
        self.find("#backRepos").click()
        self.find(".repoCard").filter(has_text=self.other.name).click()
        self.expect(self.find(".watchHint")).to_have_text(str(self.other))
        sut = held[0]

        # Act
        with self.page.expect_response(sut.request.url) as reply:
            sut.continue_()

        # Assert
        reply.value.finished()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.expect(self.find(".watchHint")).to_have_text(str(self.other))

    def test_history_shortcut_opens_only_its_repository_and_restores_focus(self) -> None:
        # Arrange
        self.commit("Only in the first project")
        requests = self._record_graph_requests()
        shortcut = self.find(".repoEntry").filter(has_text=self.other.name).locator(".repoCommits")
        sut = shortcut

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.expect(self.find("#commitsTab")).to_have_attribute("aria-pressed", "true")
        self.expect(self.find(".commitTitle")).to_have_text(["Change", "Base"])
        self.assertEqual(len(requests), 1)
        self.find("#backRepos").click()
        self.expect(shortcut).to_be_focused()
        self.open_worktrees()
        self.expect(self.find(".watchHint")).to_have_text(str(self.repo))
        self.expect(self.find("#commits")).to_be_hidden()
        self.assertEqual(len(requests), 1)

    def test_new_story_lists_only_worktrees_in_the_chosen_repository(self) -> None:
        # Arrange
        self.find("#browseStories").click()
        self.find("#newStory").click()
        self.expect(self.find("#sliceTree")).to_be_disabled()
        self.expect(self.find("#saveSlice")).to_be_disabled()
        sut = self.find("#sliceRepo")

        # Act
        sut.select_option(label=self.other.name)

        # Assert
        self.expect(self.find("#sliceTree")).to_be_enabled()
        self.expect(self.find("#sliceTree option")).to_have_count(1)
        self.expect(self.find("#sliceLocation")).to_have_text(str(self.other))
        self.find("#storyName").fill("Only this one")
        self.find("#saveSlice").click()
        self.expect(self.find(".sliceMeta strong")).to_have_text(self.other.name)
        self.assertEqual(self.app.stories.list()[0]["slices"][0]["project"], self.other.name)

    def test_start_in_stories_keeps_explicit_visits_and_can_return_to_last_tab(self) -> None:
        # Arrange
        self.app.stories.add(Checkout.locate(self.repo), title="Draft", name="Retry policy")
        self.expect(self.find("#browseNav button")).to_have_text(["Stories", "Repositories"])
        menu = self.find("#menuButton")
        pin = self.find("#startStories")
        menu.click()
        self.expect(pin).to_have_attribute("aria-checked", "false")
        with self.page.expect_response("**/api/preferences/startup/stories"):
            pin.click()
        self.expect(menu).to_be_focused()
        with self.page.expect_response("**/api/preferences/landing/repos"):
            self.find("#browseRepos").click()
        self.page.reload()
        self.expect(self.find("#listTitle")).to_have_text("Repositories")

        # A new window has no history to restore. Opening the menu must
        # not change the tab or trigger a Git graph request.
        requests = self._record_graph_requests()
        self.page.goto("about:blank")
        self.page.goto(self.app.origin + "/#" + self.app.token)
        self.expect(self.find(".sliceTitle")).to_have_text("Retry policy")
        menu.click()
        self.expect(pin).to_have_attribute("aria-checked", "true")
        with self.page.expect_response("**/api/preferences/startup/recent"):
            pin.click()
        self.page.goto("about:blank")
        sut = self.page

        # Act
        sut.goto(self.app.origin + "/#" + self.app.token)

        # Assert
        self.expect(self.find("#listTitle")).to_have_text("Repositories")
        self.assertEqual(requests, [])

    def test_failed_startup_preference_does_not_confirm_a_pin(self) -> None:
        # Arrange
        self.page.route("**/api/preferences/startup/stories", lambda route: route.fulfill(status=503))
        self.find("#menuButton").click()
        sut = self.find("#startStories")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#preferenceNotice")).to_be_visible()
        self.expect(self.find("#toast")).to_be_hidden()
        self.find("#menuButton").click()
        self.expect(self.find("#startStories")).to_have_attribute("aria-checked", "false")

    def test_graph_from_stories_keeps_filter_and_returns_focus_to_menu(self) -> None:
        # Arrange
        self.app.stories.add(Checkout.locate(self.repo), title="Gateway", name="Retry policy")
        self.find("#browseStories").click()
        self.find("#searchReviews").fill("Retry")
        self.expect(self.find(".sliceTitle")).to_have_text("Retry policy")
        self.open_graph()
        self.expect(self.find("#graph")).to_be_visible()
        self.expect(self.find("#backHome")).to_contain_text("Stories")
        self.find("#menuButton").click()
        self.expect(self.find("#openGraph")).to_be_hidden()
        self.expect(self.find("#startStories")).to_be_hidden()
        self.page.keyboard.press("Escape")
        sut = self.find("#backHome")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#listTitle")).to_have_text("Stories")
        self.expect(self.find("#searchReviews")).to_have_value("Retry")
        self.expect(self.find("#menuButton")).to_be_focused()

    def _dismiss_menu_and_cancel_stop(self, menu: Locator) -> None:
        menu.press("ArrowDown")
        self.expect(menu).to_have_attribute("aria-expanded", "true")
        self.expect(self.find("#menuOpen")).to_be_focused()
        self.page.keyboard.press("End")
        self.expect(self.find("#stopServer")).to_be_focused()
        self.page.keyboard.press("ArrowDown")
        self.expect(self.find("#menuOpen")).to_be_focused()
        self.page.keyboard.press("u")
        self.expect(self.find("#theme")).to_be_focused()
        self.page.keyboard.press("Enter")
        self.expect(self.find("html")).to_have_attribute("data-theme", "light")
        self.expect(menu).to_be_focused()
        menu.press("ArrowUp")
        self.page.keyboard.press("Enter")
        self.expect(self.find("#stopDialog")).to_be_visible()
        self.expect(self.page.get_by_role("button", name="Cancel")).to_be_focused()
        self.page.keyboard.press("Escape")
        self.expect(menu).to_be_focused()
        self.assertFalse(self.app.stopping.is_set())
        menu.click()
        self.find("#searchReviews").click()
        self.expect(menu).to_have_attribute("aria-expanded", "false")
        self.expect(self.find("#searchReviews")).to_be_focused()

    def test_menu_navigation_dismissal_and_session_guard(self) -> None:
        # Arrange
        menu = self.find("#menuButton")
        self._dismiss_menu_and_cancel_stop(menu)
        menu.click()
        self.find("#aboutBtn").click()
        self.expect(self.find("#about")).to_be_visible()
        sut = self.page.keyboard

        # Act
        sut.press("Escape")

        # Assert
        self.expect(menu).to_be_focused()

    def _navigate_from_cards_to_worktrees(self) -> Locator:
        cards = self.find(".repoCard")
        self.find("#searchReviews").press("ArrowDown")
        self.expect(cards.first).to_be_focused()
        self.page.keyboard.press("ArrowRight")
        self.expect(cards.last).to_be_focused()
        self.page.keyboard.press("ArrowUp")
        self.expect(self.find("#searchReviews")).to_be_focused()
        self.git("worktree", "add", "-q", "-b", "second-branch", str(self.home.parent / "linked"))
        self.open_worktrees()
        rows = self.find(".watchRow:visible")
        self.expect(rows).to_have_count(2)
        self.find("#searchReviews").press("ArrowDown")
        self.expect(rows.first).to_be_focused()
        self.page.keyboard.press("ArrowDown")
        self.expect(rows.last).to_be_focused()
        self.page.keyboard.press("Home")
        self.expect(rows.first).to_be_focused()
        return rows

    def test_result_navigation_skips_hidden_worktrees_and_secondary_actions(self) -> None:
        # Arrange
        rows = self._navigate_from_cards_to_worktrees()
        self.find("#searchReviews").fill("second-branch")
        self.find("#searchReviews").press("ArrowDown")
        self.expect(rows).to_have_count(1)
        self.expect(rows).to_be_focused()
        sut = self.page.keyboard

        # Act
        sut.press("Tab")

        # Assert
        self.expect(self.find(".addToStory:visible")).to_be_focused()

    def _visit_find_and_jump_menus(self) -> None:
        menu = self.find("#menuButton")
        menu.click()
        self.expect(self.find("#stopServer")).to_be_hidden()
        self.expect(self.find("#appMenu")).to_be_in_viewport(ratio=1)
        self.assertEqual(self.find("#appMenu").evaluate("e=>e.getAnimations().length"), 0)
        self.page.keyboard.press("Escape")
        self.expect(menu).to_be_focused()
        self.expect(self.find("#fileName")).to_have_text("math.py")
        menu.click()
        self.find("#menuFind").click()
        self.expect(self.find("#findQuery")).to_be_focused()
        self.page.keyboard.press("Escape")
        menu.click()
        self.find("#menuJump").click()
        self.expect(self.find("#jumpNumber")).to_be_focused()
        self.page.keyboard.press("Escape")
        self.expect(menu).to_be_focused()

    def test_menu_commands_on_a_narrow_diff_keep_the_selection(self) -> None:
        # Arrange
        self.page.set_viewport_size({"width": 360, "height": 620})
        self.page.emulate_media(reduced_motion="reduce")
        self.open_worktrees()
        self.find(".watchRow:visible").first.click()
        self.expect(self.find("#diff")).to_be_visible()
        self.expect(self.find("#liveName")).to_be_visible()
        self._visit_find_and_jump_menus()
        self.find("#fileNext").click()
        self.expect(self.find("#fileName")).to_have_text("working.md")
        self.find("#toggleList").click()
        self.expect(self.find('.fileItem[aria-current="true"]')).to_be_focused()
        sut = self.page.keyboard

        # Act
        sut.press("Escape")

        # Assert
        self.expect(self.find("#toggleList")).to_be_focused()
        self.expect(self.find("#fileList")).to_be_hidden()

    def test_setting_a_graph_base_keeps_the_current_file_and_reader(self) -> None:
        # Arrange
        self.open_graph()
        self.expect(self.find(".reader")).to_be_visible()
        path = self.find("#fileName").inner_text()
        original = self.find(".reader").element_handle()
        sut = self.find("#graphBase")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#graphBase")).to_have_attribute("aria-pressed", "true")
        self.assertTrue(original.evaluate("e=>e.isConnected"))
        self.find("#graphBase").click()
        self.assertTrue(original.evaluate("e=>e.isConnected"))
        self.expect(self.find("#fileName")).to_have_text(path)

    def test_open_folder_back_returns_to_its_actual_list(self) -> None:
        # Arrange
        self.open_worktrees()
        search = self.find("#searchReviews")
        search.fill(self.repo.name)
        self.find("#openRepo").click()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        sut = self.find("#backRepos")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#listTitle")).to_have_text(self.repo.name)
        self.expect(search).to_have_value(self.repo.name)
        self.expect(self.find("#openRepo")).to_be_focused()
        self.page.go_forward()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.page.keyboard.press("Escape")
        self.expect(self.find("#listTitle")).to_have_text(self.repo.name)
        self.page.go_back()
        self.expect(self.find("#listTitle")).to_have_text("Repositories")

    def test_folder_result_does_not_redirect_after_leaving_its_list(self) -> None:
        # Arrange
        delayed = []
        self.page.route("**/api/open", lambda route: delayed.append(route))
        self.open_worktrees()
        with self.page.expect_request("**/api/open"):
            self.find("#openRepo").click()
        self.page.go_back()
        self.expect(self.find("#listTitle")).to_have_text("Repositories")
        sut = delayed[0]

        # Act
        sut.continue_()

        # Assert
        self.expect(self.find("#openRepo")).to_be_enabled()
        self.expect(self.find("#listTitle")).to_have_text("Repositories")

    def test_repository_to_folder_to_graph_and_back(self) -> None:
        # Arrange
        self.find(".repoCard").filter(has_text=self.repo.name).click()
        self.find("#searchReviews").fill("Change")
        self.find("#openRepo").click()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.find("#menuButton").click()
        self.find("#openGraph").click()
        self.expect(self.find("#diff")).to_be_visible()
        self.find("#backHome").click()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        sut = self.find("#backRepos")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#projectPath")).to_have_text(str(self.repo))
        self.expect(self.find("#searchReviews")).to_have_value("Change")
        self.find("#backRepos").click()
        self.expect(self.find("#listTitle")).to_have_text("Repositories")

    def test_repeated_visits_have_independent_searches(self) -> None:
        # Arrange
        search = self.find("#searchReviews")
        search.fill(self.repo.name)
        self.open_worktrees()
        search.fill("Change")
        self.find("#browseRepos").click()
        search.fill(self.other.name)
        sut = self.page

        # Act
        sut.go_back()

        # Assert
        self.expect(search).to_have_value("Change")
        self.page.go_back()
        self.expect(search).to_have_value(self.repo.name)
        self.page.go_forward()
        self.page.go_forward()
        self.expect(search).to_have_value(self.other.name)

    def test_new_destination_after_back_does_not_inherit_the_old_forward_entry(self) -> None:
        # Arrange
        self.open_worktrees()
        self.find("#browseStories").click()
        self.find("#searchReviews").fill("discarded search")
        self.find("#backRepos").click()
        self.expect(self.find("#listTitle")).to_have_text(self.repo.name)
        self.find("#openRepo").click()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.page.go_back()
        self.expect(self.find("#listTitle")).to_have_text(self.repo.name)
        sut = self.page

        # Act
        sut.go_forward()

        # Assert
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.expect(self.find("#searchReviews")).to_have_value("")

    def test_forward_restores_the_worktree_comparison_and_file_filter(self) -> None:
        # Arrange
        self.open_worktrees()
        self.find(".watchRow:visible").first.click()
        self.find("#compare").select_option("unstaged")
        self.expect(self.find("#fileName")).to_have_text("working.md")
        self.find("#fileQuery").fill("working")
        self.find("#backHome").click()
        self.expect(self.find("#listTitle")).to_be_visible()
        sut = self.page

        # Act
        sut.go_forward()

        # Assert
        self.expect(self.find("#compare")).to_have_value("unstaged")
        self.expect(self.find("#fileName")).to_have_text("working.md")
        self.expect(self.find("#fileQuery")).to_have_value("working")

    def test_back_after_stepping_in_a_story_returns_to_opening_slice(self) -> None:
        # Arrange
        checkout = Checkout.locate(self.repo)
        self.app.stories.add(checkout, title="Draft", name="First", commit="HEAD~1")
        self.app.stories.add(checkout, title="Draft", name="Second", commit="HEAD")
        self.find("#browseStories").click()
        self.find(".sliceOpen").first.click()
        self.find("#nextSlice").click()
        self.expect(self.find("#sliceIndex")).to_have_text("2 / 2")
        self.find("#backHome").click()
        self.expect(self.find(".sliceOpen").first).to_be_focused()
        sut = self.page

        # Act
        sut.go_forward()

        # Assert
        self.expect(self.find("#sliceIndex")).to_have_text("2 / 2")

    def test_graph_remembers_file_when_revisiting_a_commit_or_clearing_search(self) -> None:
        # Arrange
        self.open_graph()
        rows = self.find(".graphRow:not(.graphLive)")
        rows.last.click()
        self.find('.fileItem[aria-label="util.py"]').click()
        rows.first.click()
        self.expect(self.find("#liveBranch")).to_contain_text("Change")
        rows.last.click()
        self.expect(self.find("#fileName")).to_have_text("util.py")
        self.find("#graphSearch").fill("Change")
        self.expect(rows).to_have_count(1)
        self.find("#graphSearch").press("Escape")
        self.expect(rows).to_have_count(2)
        self.expect(self.find("#liveBranch")).to_contain_text("Base")
        self.expect(self.find("#fileName")).to_have_text("util.py")
        self.find("#foldGraph").click()
        self.find("#backHome").click()
        self.expect(self.find("#menuButton")).to_be_focused()
        sut = self.page

        # Act
        sut.go_forward()

        # Assert
        self.expect(self.find("#fileName")).to_have_text("util.py")
        self.expect(self.find("#graphScroll")).to_be_hidden()

    def test_return_to_a_binary_file_keeps_its_page(self) -> None:
        # Arrange
        (self.repo / "data.bin").write_bytes(b"\0" * 4096 + b"second page")
        self.open_worktrees()
        self.find(".watchRow:visible").first.click()
        self.find('.fileItem[aria-label="data.bin"]').click()
        self.page.get_by_role("button", name="Next page").click()
        self.expect(self.find(".byteText")).to_have_text("second page")
        self.find("#fileNext").click()
        self.expect(self.find("#fileName")).to_have_text("math.py")
        sut = self.find("#fileBack")

        # Act
        sut.click()

        # Assert
        self.expect(self.page.get_by_label("Page number")).to_have_value("2")
        self.expect(self.find(".byteText")).to_have_text("second page")

    def test_graph_branch_round_trip_restores_selection_and_comparison(self) -> None:
        # Arrange
        self.git("branch", "topic", "HEAD~1")
        self.open_graph()
        rows = self.find(".graphRow:not(.graphLive)")
        rows.last.click()
        self.find("#graphBase").click()
        rows.first.click()
        self.expect(self.find("#liveBranch")).to_contain_text("→")
        self.find('.fileItem[aria-label="math.py"]').click()
        self.find("#graphBranch").select_option(label="topic")
        self.expect(rows).to_have_count(1)
        self.expect(self.find("#liveBranch")).to_contain_text("Base")
        self.find("#graphBranch").select_option(label="All branches")
        self.expect(self.find("#liveBranch")).to_contain_text("→")
        self.expect(self.find("#fileName")).to_have_text("math.py")
        self.find("#backHome").click()
        self.expect(self.find("#dashboard")).to_be_visible()
        sut = self.page

        # Act
        sut.go_forward()

        # Assert
        self.expect(self.find("#liveBranch")).to_contain_text("→")
        self.expect(self.find("#fileName")).to_have_text("math.py")

    def _create_revisions(self) -> None:
        for number in range(7):
            self.git("commit", "--allow-empty", "-qm", f"Revision {number}")

    def test_resizing_keeps_the_selected_commit_in_sight(self) -> None:
        # Arrange
        self._create_revisions()
        self.open_graph()
        rows = self.find(".graphRow:not(.graphLive)")
        rows.nth(4).click()
        self.expect(rows.nth(4)).to_have_attribute("aria-pressed", "true")
        grip = self.find("#resizeGraph")
        grip.press("Home")
        self.expect(rows.nth(4)).to_be_in_viewport(ratio=1)
        grip.press("Enter")
        self.assertEqual(self.find("#graphScroll").evaluate("e=>e.scrollTop"), 0)
        grip.press("End")
        sut = self.page

        # Act
        sut.set_viewport_size({"width": 390, "height": 600})

        # Assert
        self.expect(rows.nth(4)).to_be_in_viewport(ratio=1)
        self.expect(self.find("#waitingPanel")).to_be_in_viewport()
        self.expect(grip).to_be_in_viewport(ratio=1)

    def test_drag_step_and_reset_graph_divider_without_leaving_commit(self) -> None:
        # Arrange
        self.open_graph()
        self.expect(self.find("#diff")).to_be_visible()
        grip = self.find("#resizeGraph")

        def height() -> float:
            return self.find("#graphScroll").bounding_box()["height"]

        initial = height()
        selected = self.find("#liveBranch").inner_text()
        file = self.find("#fileName").inner_text()
        rect = grip.bounding_box()
        x, y = rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        self.page.mouse.move(x, y + 96, steps=5)
        self.page.mouse.up()
        self.assertAlmostEqual(height(), initial + 96, delta=1)
        self.find("#shrinkGraph").click()
        self.assertLess(height(), initial + 96)
        self.find("#growGraph").click()
        self.assertAlmostEqual(height(), initial + 96, delta=1)
        grip.press("ArrowUp")
        self.assertLess(height(), initial + 96)
        grip.press("ArrowDown")
        self.assertAlmostEqual(height(), initial + 96, delta=1)
        self.find("#foldGraph").click()
        self.expect(grip).to_be_hidden()
        self.find("#foldGraph").click()
        self.assertAlmostEqual(height(), initial + 96, delta=1)
        grip.press("End")
        self.assertGreater(self.find("#sheet").bounding_box()["height"], 40)
        grip.press("Home")
        self.assertGreaterEqual(height(), 32)
        self.expect(self.find('.graphRow[aria-pressed="true"]')).to_be_in_viewport(ratio=1)
        sut = grip

        # Act
        sut.dblclick()

        # Assert
        self.assertAlmostEqual(height(), initial, delta=1)
        self.expect(self.find("#liveBranch")).to_have_text(selected)
        self.expect(self.find("#fileName")).to_have_text(file)
