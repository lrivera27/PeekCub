"""Round trips through the real browser history, worktrees, stories and graph."""
from contextlib import ExitStack
import shutil

from test_dashboard import DashboardCase
from test_portable import running
from dashboard import Dashboard
from live_git import Checkout


class NavigationTests(DashboardCase):
    def setUp(self):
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

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_open_folder_back_returns_to_its_actual_list(self):
        self.find("#browseAll").click()
        search = self.find("#searchReviews")
        search.fill(self.repo.name)
        self.find("#openRepo").click()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.find("#backRepos").click()
        self.expect(self.find("#listTitle")).to_have_text("All worktrees")
        self.expect(search).to_have_value(self.repo.name)
        self.expect(self.find("#openRepo")).to_be_focused()
        self.page.go_forward()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.page.keyboard.press("Escape")
        self.expect(self.find("#listTitle")).to_have_text("All worktrees")
        self.page.go_back()
        self.expect(self.find("#listTitle")).to_have_text("Repositories")

    def test_folder_result_does_not_redirect_after_leaving_its_list(self):
        delayed = []
        self.page.route("**/api/open", delayed.append)
        self.find("#browseAll").click()
        with self.page.expect_request("**/api/open"):
            self.find("#openRepo").click()
        self.page.go_back()
        self.expect(self.find("#listTitle")).to_have_text("Repositories")
        delayed[0].continue_()
        self.expect(self.find("#openRepo")).to_be_enabled()
        self.expect(self.find("#listTitle")).to_have_text("Repositories")

    def test_repository_to_folder_to_graph_and_back(self):
        self.find(".repoCard").filter(has_text=self.repo.name).click()
        self.find("#searchReviews").fill("Change")
        self.find("#openRepo").click()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.find("#openGraph").click()
        self.expect(self.find("#diff")).to_be_visible()
        self.find("#backHome").click()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.find("#backRepos").click()
        self.expect(self.find("#projectPath")).to_have_text(str(self.repo))
        self.expect(self.find("#searchReviews")).to_have_value("Change")
        self.find("#backRepos").click()
        self.expect(self.find("#listTitle")).to_have_text("Repositories")

    def test_repeated_visits_have_independent_searches(self):
        search = self.find("#searchReviews")
        search.fill(self.repo.name)
        self.find("#browseAll").click()
        search.fill("Change")
        self.find("#browseRepos").click()
        search.fill(self.other.name)
        self.page.go_back()
        self.expect(search).to_have_value("Change")
        self.page.go_back()
        self.expect(search).to_have_value(self.repo.name)
        self.page.go_forward()
        self.page.go_forward()
        self.expect(search).to_have_value(self.other.name)

    def test_new_destination_after_back_does_not_inherit_the_old_forward_entry(self):
        self.find("#browseAll").click()
        self.find("#browseStories").click()
        self.find("#searchReviews").fill("discarded search")
        self.find("#backRepos").click()
        self.expect(self.find("#listTitle")).to_have_text("All worktrees")
        self.find("#openRepo").click()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.page.go_back()
        self.expect(self.find("#listTitle")).to_have_text("All worktrees")
        self.page.go_forward()
        self.expect(self.find("#projectPath")).to_have_text(str(self.other))
        self.expect(self.find("#searchReviews")).to_have_value("")

    def test_forward_restores_the_worktree_comparison_and_file_filter(self):
        self.find("#browseAll").click()
        self.find(".watchRow:visible").first.click()
        self.find("#compare").select_option("unstaged")
        self.expect(self.find("#fileName")).to_have_text("working.md")
        self.find("#fileQuery").fill("working")
        self.find("#backHome").click()
        self.expect(self.find("#listTitle")).to_be_visible()
        self.page.go_forward()
        self.expect(self.find("#compare")).to_have_value("unstaged")
        self.expect(self.find("#fileName")).to_have_text("working.md")
        self.expect(self.find("#fileQuery")).to_have_value("working")

    def test_back_after_stepping_in_a_story_returns_to_opening_slice(self):
        checkout = Checkout.locate(self.repo)
        self.app.stories.add(checkout, title="Draft", name="First", commit="HEAD~1")
        self.app.stories.add(checkout, title="Draft", name="Second", commit="HEAD")
        self.find("#browseStories").click()
        self.find(".sliceOpen").first.click()
        self.find("#nextSlice").click()
        self.expect(self.find("#sliceIndex")).to_have_text("2 / 2")
        self.find("#backHome").click()
        self.expect(self.find(".sliceOpen").first).to_be_focused()
        self.page.go_forward()
        self.expect(self.find("#sliceIndex")).to_have_text("2 / 2")

    def test_graph_remembers_file_when_revisiting_a_commit_or_clearing_search(self):
        self.find("#browseAll").click()
        self.find(".rowGraph:visible").first.click()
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
        self.expect(self.find(".rowGraph:visible").first).to_be_focused()
        self.page.go_forward()
        self.expect(self.find("#fileName")).to_have_text("util.py")
        self.expect(self.find("#graphScroll")).to_be_hidden()

    def test_return_to_a_binary_file_keeps_its_page(self):
        (self.repo / "data.bin").write_bytes(b"\0" * 4096 + b"second page")
        self.find("#browseAll").click()
        self.find(".watchRow:visible").first.click()
        self.find('.fileItem[aria-label="data.bin"]').click()
        self.page.get_by_role("button", name="Next page").click()
        self.expect(self.find(".byteText")).to_have_text("second page")
        self.find("#fileNext").click()
        self.expect(self.find("#fileName")).to_have_text("math.py")
        self.find("#fileBack").click()
        self.expect(self.page.get_by_label("Page number")).to_have_value("2")
        self.expect(self.find(".byteText")).to_have_text("second page")

    def test_graph_branch_round_trip_restores_selection_and_comparison(self):
        self.git("branch", "topic", "HEAD~1")
        self.find("#browseAll").click()
        self.find(".rowGraph:visible").first.click()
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
        self.page.go_forward()
        self.expect(self.find("#liveBranch")).to_contain_text("→")
        self.expect(self.find("#fileName")).to_have_text("math.py")

    def test_resizing_keeps_the_selected_commit_in_sight(self):
        for number in range(7):
            self.git("commit", "--allow-empty", "-qm", f"Revision {number}")
        self.find("#browseAll").click()
        self.find(".rowGraph:visible").first.click()
        rows = self.find(".graphRow:not(.graphLive)")
        rows.nth(4).click()
        self.expect(rows.nth(4)).to_have_attribute("aria-pressed", "true")
        grip = self.find("#resizeGraph")
        grip.press("Home")
        self.expect(rows.nth(4)).to_be_in_viewport(ratio=1)
        grip.press("Enter")
        self.assertEqual(self.find("#graphScroll").evaluate("e=>e.scrollTop"), 0)
        grip.press("End")
        self.page.set_viewport_size({"width": 390, "height": 600})
        self.expect(rows.nth(4)).to_be_in_viewport(ratio=1)
        self.expect(self.find("#waitingPanel")).to_be_in_viewport()
        self.expect(grip).to_be_in_viewport(ratio=1)

    def test_drag_step_and_reset_graph_divider_without_leaving_commit(self):
        self.find("#browseAll").click()
        self.find(".rowGraph:visible").first.click()
        self.expect(self.find("#diff")).to_be_visible()
        grip = self.find("#resizeGraph")

        def height():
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
        grip.dblclick()
        self.assertAlmostEqual(height(), initial, delta=1)
        self.expect(self.find("#liveBranch")).to_have_text(selected)
        self.expect(self.find("#fileName")).to_have_text(file)
