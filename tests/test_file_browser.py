"""Exercise live source browsing alongside the existing Git comparisons."""
from __future__ import annotations
from contextlib import ExitStack
from pathlib import Path
import os
import subprocess
import sys
from unittest.mock import patch

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from test_dashboard import Locator, Route

from test_dashboard import CLI, DashboardCase
from test_portable import running
from dashboard import Dashboard
from live_git import Checkout


class FileBrowserTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.expect, playwright, binary = self.browser_tools()
        stack = ExitStack()
        self.addCleanup(stack.close)
        app = Dashboard(roots=[self.repo], preferences=self.home / "PeekCub" / "preferences.json")
        self.app = stack.enter_context(running(app))
        pw = stack.enter_context(playwright())
        browser = pw.chromium.launch(executable_path=binary)
        self.addCleanup(browser.close)
        self.page = browser.new_page()
        self.page.set_default_timeout(10000)
        self.find = self.page.locator
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def tearDown(self) -> None:
        self.assertEqual(self.errors, [])

    def start(self, landing: str) -> None:
        self.app.preferences.values["landing"] = landing
        self.page.goto(self.app.origin + "/#" + self.app.token)

    def file_item(self, name: str) -> Locator:
        return self.find(f'#changedFiles .fileItem[aria-label="{name}"]')

    def expect_source(self, text: str) -> None:
        self.expect(self.find(".reader")).to_contain_text(text, timeout=10000)
        self.expect(self.find(".reader .sourceLine.change")).to_have_count(0)
        self.expect(self.find("#sideNames")).to_be_hidden()

    def capture_clipboard(self) -> None:
        # Exercise the copy commands without changing the user's clipboard.
        self.page.add_init_script("""window.copies = [];
            Object.defineProperty(navigator, 'clipboard', {value: {
                writeText: async value => window.copies.push(value)
            }});""")

    def _create_duplicate_names(self, worktree: Path) -> None:
        for folder in ("first", "second folder"):
            parent = worktree / folder
            parent.mkdir()
            (parent / "café #1.py").write_text("draft\n", encoding="utf8")

    def test_context_menu_copies_the_clicked_row_in_the_story_worktree_without_opening_it(self) -> None:
        # Arrange
        worktree = self.home.parent / "linked checkout"
        self.git("worktree", "add", "-q", "-b", "draft", str(worktree))
        self.app.stories.add(Checkout.locate(worktree), title="Linked changes")
        self.capture_clipboard()
        self._create_duplicate_names(worktree)
        self.start("stories")
        self.find(".sliceOpen").click()
        name = self.find("#fileName")
        self.expect(name).to_have_text("first/café #1.py")
        target = "second folder/café #1.py"
        other = self.file_item(target)
        other.locator(".baseName").click(button="right")
        copy = self.page.get_by_role("menuitem", name="Copy full path")
        self.expect(copy).to_be_focused()
        self.assertEqual(self.page.evaluate("copies"), [])
        sut = copy

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#toast")).to_have_text("Full path copied")
        self.expect(other).to_be_focused()
        self.expect(name).to_have_text("first/café #1.py")
        self.assertEqual(self.page.evaluate("copies"), [str(worktree / target)])
        self.find("#allFiles").click()
        self.expect(self.file_item("util.py")).to_be_visible()
        self.find("#groupFiles").click()
        other.press("Shift+F10")
        self.expect(copy).to_be_focused()
        self.page.keyboard.press("Enter")
        name.click(button="right")
        self.page.keyboard.press("ArrowDown")
        self.expect(self.find("#copyRelativePath")).to_be_focused()
        self.page.keyboard.press("Enter")
        self.assertEqual(self.page.evaluate("copies"), [
            str(worktree / target), str(worktree / target), name.inner_text()
        ])
        other.click(button="right")
        (worktree / target).unlink()
        self.expect(other).to_have_count(0)
        self.expect(self.find("#fileMenu")).to_be_hidden()
        self.assertEqual(len(self.page.evaluate("copies")), 3)

    def test_file_menu_dismissal_and_manual_copy_for_an_unavailable_clipboard(self) -> None:
        # Arrange
        self.page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: undefined})")
        self.page.set_viewport_size(dict(width=360, height=540))
        self.start("repos")
        self.find(".repoCard").click()
        self.find("#hideClean").uncheck()
        self.find(".browseFiles:visible").click()
        self.expect(self.find("#fileName")).to_have_text("math.py")
        other = self.file_item("util.py")
        other.click(button="right")
        menu = self.find("#fileMenu")
        self.expect(menu).to_be_in_viewport(ratio=1)
        self.page.keyboard.press("Escape")
        self.expect(menu).to_be_hidden()
        self.expect(other).to_be_focused()
        other.click(button="right")
        self.find("#fileQuery").click()
        self.expect(menu).to_be_hidden()
        other.click(button="right")
        sut = self.find("#copyFullPath")

        # Act
        sut.click()

        # Assert
        field = self.find("#pathText")
        self.expect(field).to_have_value(str(self.repo / "util.py"))
        self.assertTrue(field.evaluate("e => e.selectionStart === 0 && e.selectionEnd === e.value.length"))
        self.page.keyboard.press("Escape")
        self.expect(self.find("#fileName")).to_have_text("math.py")

    def test_live_story_shows_first_save_and_later_edits_before_any_commit(self) -> None:
        # Arrange
        folder = self.home.parent / "new project"
        self.git("init", "-q", "--template=", "-b", "draft", str(folder))
        info = folder / ".git" / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").write_bytes(b"*.tmp\n")
        (folder / "ignored.tmp").write_bytes(b"private draft\n")
        self.page.set_viewport_size(dict(width=360, height=740))
        self.start("stories")
        self.expect(self.find("#storyEmpty")).to_be_visible()
        env = dict(os.environ, LOCALAPPDATA=str(self.home), XDG_CONFIG_HOME=str(self.home))
        subprocess.run([sys.executable, "-I", "-S", "-B", str(CLI), "story", "watch", "First draft"],
                       cwd=folder, env=env, check=True, capture_output=True, timeout=25)
        self.find(".sliceOpen").click()
        self.expect(self.find("#waitingPanel")).to_be_visible()
        self.expect(self.find("#allFiles")).to_be_in_viewport(ratio=1)
        self.find("#allFiles").click()
        self.expect(self.find("#allFiles")).to_have_attribute("aria-pressed", "true")
        self.expect(self.find("#waitingPanel")).to_be_visible()

        source = folder / "draft.py"
        source.write_bytes(b"limit = 3\n")
        self.expect(self.find("#fileName")).to_have_text(source.name, timeout=10000)
        self.expect(self.find("#changedFiles .fileItem")).to_have_count(1)
        self.file_item(source.name).click()
        self.expect_source("limit = 3")
        sut = source

        # Act
        sut.write_bytes(b"limit = 7\n")

        # Assert
        self.expect_source("limit = 7")
        self.expect(self.find("#reviewSlice:enabled")).to_be_hidden()
        self.expect(self.find("#changesView")).to_be_in_viewport(ratio=1)
        self.find("#changesView").click()
        self.expect(self.find(".sourceLine.change")).to_contain_text("limit = 7")
        self.expect(self.find("#reviewSlice")).to_have_attribute("aria-pressed", "false")
        self.find("#backHome").click()
        self.expect(self.find(".storyProgress")).to_have_text("0 / 1 reviewed")

    def test_clean_worktree_opens_source_directly_and_drops_deleted_file(self) -> None:
        # Arrange
        self.start("repos")
        self.find(".repoCard").click()
        self.find("#hideClean").uncheck()
        self.find(".browseFiles:visible").click()
        self.expect(self.find("#allFiles")).to_have_attribute("aria-pressed", "true")
        self.expect(self.find("#changedFiles .fileItem")).to_have_count(3)
        self.file_item("util.py").click()
        self.expect_source("return abs(x)")
        sut = (self.repo / "util.py")

        # Act
        sut.unlink()

        # Assert
        self.expect(self.file_item("util.py")).to_have_count(0, timeout=10000)
        self.expect(self.find("#fileName")).not_to_have_text("util.py")
        self.find("#changesView").click()
        self.expect(self.file_item("util.py")).to_have_attribute("data-kind", "D")
        self.expect(self.find(".reader")).to_contain_text("return abs(x)")

    def test_selecting_a_file_supersedes_an_unfinished_read(self) -> None:
        # Arrange
        self.start("repos")
        self.find(".repoCard").click()
        self.find(".browseFiles:visible").click()
        self.expect_source("def compute")
        held: list[Route] = []
        path = "**/api/worktrees/*/files/*/0"
        self.page.route(path, lambda route: held.append(route), times=1)
        with self.page.expect_request(path):
            self.file_item("new text.txt").click()
        sut = self.file_item("util.py")

        # Act
        sut.click()

        # Assert
        self.expect_source("return abs(x)")
        self.expect(self.find("#fileName")).to_have_text("util.py")
        self.assertEqual(len(held), 1)

    def test_temporary_read_failure_recovers_without_another_save(self) -> None:
        # Arrange
        self.start("repos")
        self.find(".repoCard").click()
        self.find("#hideClean").uncheck()
        self.find(".browseFiles:visible").click()
        self.file_item("util.py").click()
        self.expect_source("return abs(x)")

        # The selected file is busy while a different file joins the tree.
        with patch("worktree_files.read_source", side_effect=PermissionError):
            sut = self.file

            # Act
            sut("draft.md", "new draft\n")

            # Assert
            self.expect(self.file_item("draft.md")).to_be_visible(timeout=10000)
            self.expect(self.find("#meta")).to_contain_text("unavailable")
            self.expect(self.find(".reader")).to_have_count(0)

        self.expect_source("return abs(x)")
        self.expect(self.find("#fileName")).to_have_text("util.py")

    def test_all_files_reads_saved_content_and_keeps_the_staged_comparison(self) -> None:
        # Arrange
        self.file("another.md", "also staged\n")
        self.file("math.py", "staged value\n")
        self.git("add", "another.md", "math.py")
        self.file("math.py", "saved value\n")
        self.file("draft.md", "new draft\n")
        self.start("repos")
        self.find(".repoCard").click()
        self.find(".watchRow:visible").click()
        self.find("#compare").select_option("staged")
        self.expect(self.find("#changedFiles .fileItem")).to_have_count(2)
        self.file_item("math.py").click()
        self.find("#fileQuery").fill("math")
        self.find("#allFiles").click()
        self.expect(self.find("#compare")).to_be_hidden()
        self.expect(self.find("#changedFiles .fileItem")).to_have_count(5)
        self.file_item("math.py").click()
        self.expect_source("saved value")
        self.file_item("draft.md").click()
        self.expect_source("new draft")
        self.find("#fileQuery").fill("util")
        self.expect(self.find("#changedFiles .fileItem")).to_have_count(1)
        self.file_item("util.py").click()
        self.expect_source("return abs(x)")

        sut = self.find("#changesView")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#compare")).to_have_value("staged")
        self.expect(self.find("#fileQuery")).to_have_value("math")
        self.expect(self.find("#fileName")).to_have_text("math.py")
        self.expect(self.find(".sourceLine.change.after code")).to_contain_text("staged value")
        self.expect(self.file_item("math.py")).to_have_attribute("aria-current", "true")

    def test_pinned_slices_and_commits_do_not_offer_live_files(self) -> None:
        # Arrange
        self.app.stories.add(Checkout.locate(self.repo), title="Checkpoint", commit="HEAD")
        self.capture_clipboard()
        self.start("repos")
        self.find(".repoCommits").click()
        self.find(".commitRow").first.click()
        self.expect(self.find("#status")).to_have_text("Commit")
        self.file_item("gone.txt").click(button="right")
        self.find("#copyFullPath").click()
        self.assertEqual(self.page.evaluate("copies"), [str(self.repo / "gone.txt")])
        self.expect(self.find("#allFiles")).to_be_hidden()
        self.expect(self.find("#changesView")).to_be_hidden()
        self.find("#backHome").click()
        self.find("#browseStories").click()
        sut = self.find(".sliceOpen")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#status")).to_have_text("Pinned")
        self.find("#fileName").click(button="right")
        self.find("#copyFullPath").click()
        self.assertEqual(self.page.evaluate("copies.at(-1)"), str(self.repo / self.find("#fileName").inner_text()))
        self.expect(self.find("#allFiles")).to_be_hidden()
        self.expect(self.find("#changesView")).to_be_hidden()

    def test_repository_shortcut_search_paging_and_browser_history(self) -> None:
        # Arrange
        self.start("repos")
        self.find(".repoCard").click()
        self.find("#filesTab").click()
        self.find("#fileQuery").fill("util")
        self.find("#fileQuery").press("Enter")
        self.expect_source("return abs(x)")
        self.expect(self.find(".reader")).to_be_focused()
        self.page.keyboard.press("Control+f")
        self.find("#findQuery").fill("normalize")
        self.expect(self.find(".activeHit")).to_have_text("normalize")
        self.page.keyboard.press("Escape")
        self.page.keyboard.press("Control+g")
        self.expect(self.find("#jumpSide")).to_be_hidden()
        self.find("#jumpNumber").fill("4")
        self.find("#jumpNumber").press("Enter")
        self.expect(self.find("#fileRange")).to_have_text("Ln 4")

        self.page.go_back()
        self.expect(self.find("#filesTab")).to_be_focused()
        self.page.go_forward()
        self.expect(self.find("#fileQuery")).to_have_value("util")
        self.expect_source("return abs(x)")
        self.expect(self.find("#fileRange")).to_have_text("Ln 4")
        self.find("#fileQuery").fill("preview")
        (self.repo / "preview.dat").write_bytes(b"\0" * 4096 + b"end")
        self.file_item("preview.dat").click()
        self.expect(self.find("#meta")).to_contain_text("Hex preview")
        self.find("#sourceNext").click()
        self.expect_source("00001000  65 6e 64")
        self.find("#sourcePage").fill("1")
        self.find("#sourcePage").press("Enter")
        self.expect_source("00000000  00")
        sut = self.file

        # Act
        sut("preview.dat", "plain text\n")

        # Assert
        self.expect_source("plain text")
        self.expect(self.find("#sourcePages")).to_be_hidden()
