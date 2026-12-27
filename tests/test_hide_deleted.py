"""Exercise deleted-file filtering in the portable viewer."""
from __future__ import annotations
from contextlib import closing
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from test_dashboard import Page

from test_dashboard import DashboardCase
from dashboard import Dashboard
from test_portable import running


class HideDeletedTests(DashboardCase):
    def test_hidden_changes_survive_navigation_and_reset_together(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        (self.repo / "math.py").unlink()
        self.file("test_one.py", "one\n")
        self.file("test_two.py", "two\n")
        with running(Dashboard(roots=[self.repo])) as server, sync_playwright() as pw:
            with closing(pw.chromium.launch(executable_path=binary)) as browser:
                page = browser.new_page()
                page.goto(server.origin + "/#" + server.token)
                find = page.locator
                find(".watchRow").click()
                find('.fileItem[data-kind="D"]').click()
                expect(find("#fileName")).to_have_text("math.py")
                find("#fileQuery").fill("math")
                deleted = page.get_by_role("checkbox", name="Hide deleted")
                sut = deleted.press

                # Act
                sut("Space")

                # Assert
                expect(find("#fileQuery")).to_have_value("")
                expect(find("#fileCount")).to_have_text("2 / 3")
                expect(find('.fileItem[data-kind="D"]')).to_have_count(0)
                expect(find("#fileName")).to_have_text("test_one.py")
                find("#fileNext").press("ArrowRight")
                expect(find("#fileName")).to_have_text("test_two.py")
                page.keyboard.press("ArrowRight")
                expect(find("#fileName")).to_have_text("test_one.py")

                find("#backHome").click()
                find(".watchRow").click()
                expect(deleted).to_be_checked()
                find("#hideTests").check()
                expect(find("#fileList")).to_be_hidden()
                page.get_by_role("button", name="Show all changed files").click()
                expect(deleted).not_to_be_checked()
                expect(find("#hideTests")).not_to_be_checked()
                expect(find("#fileCount")).to_have_text("3")
                expect(find('.fileItem[data-kind="D"]')).to_be_focused()

    def test_deletion_and_restore_in_partial_saves(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        with running(Dashboard(roots=[self.repo])) as server, sync_playwright() as pw:
            with closing(pw.chromium.launch(executable_path=binary)) as browser:
                page = browser.new_page(viewport={"width": 320, "height": 740})
                page.goto(server.origin)
                find = page.locator
                page.evaluate("""() => {
                  const labels=['12345678','abcdef12'];
                  Diff.settings({},()=>{},null,(side,name)=>
                    el('button','storyCommit '+(side?'endCommit':'startCommit'),name));
                  const modified={path:'a.js',kind:'M',version:'first',added:1,removed:1,
                    base:['before'],edits:[[1,1,1,['after']]]};
                  const deleted={path:'a.js',kind:'D',version:'gone',added:0,removed:1,
                    edits:[[1,1,['before'],[]]]};
                  window.save=gone=>Diff.load({labels,partial:true,diff:[gone?deleted:modified]});
                  Diff.load({labels,diff:[modified]});
                }""")
                expect(find("#hideDeleted")).to_be_hidden()
                sut = page.evaluate

                # Act
                sut("save(true)")

                # Assert
                expect(find("#diffPanes")).to_contain_text("before")
                self._assert_controls(page, expect)

                find("#hideDeleted").check()
                expect(find("#showTests")).to_have_text("Show deleted files")
                page.evaluate("save(false)")
                expect(find("#hideDeleted")).to_be_hidden()
                expect(find("#diffPanes")).to_contain_text("after")
                page.evaluate("save(true)")
                expect(find("#showTests")).to_be_visible()
                find("#showTests").click()
                expect(find("#diffPanes")).to_contain_text("before")
                expect(find("#hideDeleted")).not_to_be_checked()

    def _assert_controls(self, page: Page, expect: Callable[..., object]) -> None:
        for control in ["#testFilter", "#deletedFilter", "#oneSide", "#sideBySide", "#wrapLines",
                        "#findBtn", "#hunkNext", ".startCommit", ".endCommit"]:
            expect(page.locator(control)).to_be_in_viewport(ratio=1)
