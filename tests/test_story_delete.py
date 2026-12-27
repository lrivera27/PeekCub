"""Exercise direct Story deletion in an isolated dashboard and checkout."""
from __future__ import annotations
from contextlib import contextmanager

from typing import TYPE_CHECKING, Callable, Iterator

if TYPE_CHECKING:
    from test_dashboard import Page

from test_dashboard import DashboardCase
from test_portable import running
from dashboard import Dashboard
from live_git import Checkout


class StoryDeleteTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = Dashboard(roots=[self.repo], preferences=self.home / "PeekCub" / "preferences.json")
        self.addCleanup(self.app.server_close)
        self.app.preferences.values["landing"] = "stories"
        self.tree = Checkout.locate(self.repo)
        self.stories = self.app.stories
        self.stories.add(self.tree, title="Shipping", name="Delivery", commit="HEAD^")
        self.keep = self.stories.list()
        self.stories.add(self.tree, title="Checkout", name="Draft")

    @contextmanager
    def dashboard(self, **options: object) -> Iterator[tuple[Page, Callable[..., object]]]:
        expect, sync_playwright, binary = self.browser_tools()
        with running(self.app), sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page(**options)
                page.set_default_timeout(8000)
                page.goto(self.app.origin + "/#" + self.app.token)
                yield page, expect
            finally:
                browser.close()

    def test_folded_story_can_be_deleted_after_rename_on_a_narrow_screen(self) -> None:
        # Arrange
        with self.dashboard(viewport=dict(width=320, height=740), has_touch=True) as (page, expect):
            find = page.locator
            heading = find(".storyHeading").first
            delete = heading.locator(".deleteStory")
            expect(delete).to_have_accessible_name("Delete story Checkout")
            heading.locator(".editStory").tap()
            title = "Checkout for international customers"
            find("#editStoryTitle").fill(title)
            find("#saveStoryEdit").tap()
            expect(delete).to_have_accessible_name("Delete story " + title)
            expect(delete).to_have_attribute("title", "Delete story " + title)
            heading.locator(".storyTitle").tap()
            expect(find(".storyRows").first).to_be_hidden()
            expect(delete).to_be_in_viewport(ratio=1)
            delete.tap()
            dialog = find("#deleteStoryDialog")
            expect(dialog).to_contain_text(title)
            expect(dialog).to_contain_text("1 slice")
            expect(find("#cancelDeleteStory")).to_be_focused()
            expect(find("#confirmDeleteStory")).to_be_in_viewport(ratio=1)
            self.assertTrue(dialog.evaluate("d => d.scrollWidth <= d.clientWidth"))
            page.keyboard.press("Escape")
            expect(dialog).to_be_hidden()
            expect(delete).to_be_focused()
            delete.press("Enter")
            find("#cancelDeleteStory").tap()
            expect(delete).to_be_focused()
            expect(find(".storyRows").first).to_be_hidden()
            self.assertEqual([s["title"] for s in self.stories.list()], [title, "Shipping"])

            delete.tap()
            sut = find("#confirmDeleteStory").tap

            # Act
            sut()

            # Assert
            expect(dialog).to_be_hidden()
            expect(find(".storyTitle")).to_have_text(["Shipping"])
            expect(find(".storyTitle")).to_be_focused()
            self.assertEqual(self.stories.list(), self.keep)

    def test_filtered_deletion_counts_all_slices_and_preserves_the_checkout(self) -> None:
        # Arrange
        self.stories.add(self.tree, title="Checkout", name="Checkpoint", commit="HEAD")
        self.file("math.py", "staged change\n")
        self.git("add", "math.py")
        self.file("math.py", "working change\n")
        head = self.git("rev-parse", "HEAD")
        index = (self.store / "index").read_bytes()
        with self.dashboard() as (page, expect):
            find = page.locator
            badge = find("#storyLiveBadge")
            expect(badge).to_have_attribute("data-count", "1 live")
            search = find("#searchReviews")
            search.fill("Checkpoint")
            expect(find(".sliceOpen:visible")).to_have_text(["Checkpoint"])
            find(".storyHeading:visible .deleteStory").click()
            dialog = find("#deleteStoryDialog")
            expect(dialog).to_contain_text("Checkout")
            expect(dialog).to_contain_text("2 slices")
            expect(find("#cancelDeleteStory")).to_be_focused()
            sut = find("#confirmDeleteStory").click

            # Act
            sut()

            # Assert
            expect(dialog).to_be_hidden()
            expect(search).to_be_focused()
            expect(search).to_have_value("Checkpoint")
            expect(find("#total")).to_have_text("0 / 1")
            expect(badge).to_be_hidden()
            expect(find("#storyLiveDescription")).to_have_text("")
            search.press("Escape")
            expect(find(".storyTitle")).to_have_text(["Shipping"])
            expect(find(".sliceOpen")).to_have_text(["Delivery"])
            self.assertEqual(self.stories.list(), self.keep)
            self.assertEqual(self.git("rev-parse", "HEAD"), head)
            self.assertEqual((self.store / "index").read_bytes(), index)
            self.assertEqual((self.repo / "math.py").read_bytes(), b"working change\n")

    def test_delete_key_defaults_to_cancel_and_rechecks_concurrent_registration(self) -> None:
        # Arrange
        with self.dashboard() as (page, expect):
            find = page.locator
            title = find(".storyTitle").first
            title.press("Delete")
            expect(find("#cancelDeleteStory")).to_be_focused()
            page.keyboard.press("Enter")
            expect(title).to_be_focused()
            expect(find(".storyTitle")).to_have_text(["Checkout", "Shipping"])

            title.press("Delete")
            expect(find("#deleteStoryHint")).to_contain_text("1 slice")
            self.stories.add(self.tree, title="Checkout", name="Added while open", commit="HEAD")
            sut = find("#confirmDeleteStory").click

            # Act
            sut()

            # Assert
            expect(find("#deleteStoryError")).to_contain_text("This story changed")
            self.assertEqual(len(self.stories.list()[0]["slices"]), 2)
            page.keyboard.press("Escape")
            find("#refresh").click()
            expect(find(".storyProgress").first).to_have_text("0 / 2 reviewed")
            title.press("Delete")
            expect(find("#deleteStoryHint")).to_contain_text("2 slices")
            find("#confirmDeleteStory").click()
            expect(find(".storyTitle")).to_have_text(["Shipping"])
            self.assertEqual(self.stories.list(), self.keep)

    def test_cancel_returns_to_editor_and_removing_last_story_focuses_new_story(self) -> None:
        # Arrange
        with self.dashboard() as (page, expect):
            find = page.locator
            find(".editStory").first.click()
            find("#editStoryTitle").fill("Unsaved name")
            find("#removeStoryItem").click()
            expect(find("#deleteStoryTitle")).to_contain_text("Checkout")
            find("#cancelDeleteStory").click()
            expect(find("#editStoryTitle")).to_have_value("Unsaved name")
            expect(find("#removeStoryItem")).to_be_focused()
            find("#removeStoryItem").click()
            find("#confirmDeleteStory").click()
            expect(find("#storyEditor")).to_be_hidden()
            expect(find(".storyTitle")).to_be_focused()
            find(".deleteStory").click()
            sut = find("#confirmDeleteStory").click

            # Act
            sut()

            # Assert
            expect(find("#newStory")).to_be_focused()
            expect(find("#storyStart")).to_have_text("Create your first story")
            expect(find("#total")).to_have_text("0")
            self.assertEqual(self.stories.list(), [])
