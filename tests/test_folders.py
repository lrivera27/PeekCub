"""Navigate real nested Git changes in the portable viewer."""
from __future__ import annotations
from contextlib import closing
from pathlib import Path

from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from test_dashboard import Locator, Page

from test_dashboard import DashboardCase
from dashboard import Dashboard
from test_portable import running


class FolderTreeTests(DashboardCase):
    def _refresh_selected_virtual_row(self, page: Page, expect: Callable[..., object], cursor: Locator) -> None:
        find = page.locator
        focused = cursor.element_handle()
        page.evaluate("""() => {
          const diff=sample.diff.map(({path,version})=>({path,version,reuse:true}));
          diff[0]={...sample.diff[0],version:'updated',added:2,
                   edits:[[1,1,[],['updated line','extra line']]]};
          Diff.load({...sample,diff});
        }""")
        expect(cursor).to_be_focused()
        expect(cursor).to_be_in_viewport(ratio=1)
        expect(cursor).to_have_attribute("aria-current", "true")
        page.evaluate("""() => {
          const edit={...sample.diff[0],version:'second',added:2,
                      edits:[[1,1,[],['second update','extra line']]]};
          Diff.load({labels:sample.labels,partial:true,diff:[edit]});
        }""")
        self.assertTrue(focused.evaluate("el=>el===document.activeElement"))
        expect(cursor).to_be_focused()
        expect(cursor).to_have_attribute("aria-label", "src/group49/item4999.js")
        find("#fileNext").click()
        expect(find("#fileName")).to_have_text("src/group0/item0.js")
        expect(find("#diffPanes")).to_contain_text("second update")
        expect(find("#overallStats .added")).to_have_text("+5001")
        expect(cursor.locator(".added")).to_have_text("+2")

    def _select_last_virtual_row(self, page: Page, expect: Callable[..., object]) -> Locator:
        find = page.locator
        tree = find("#changedFiles")
        rows = tree.get_by_role("treeitem")
        cursor = tree.locator('[tabindex="0"]')
        expect(find("#fileCount")).to_have_text("5000")
        self.assertLess(rows.count(), 60)
        cursor.press("End")
        expect(cursor).to_be_focused()
        expect(cursor).to_be_in_viewport(ratio=1)
        expect(cursor).to_have_attribute("aria-posinset", "100")
        expect(cursor).to_have_attribute("aria-setsize", "100")
        expect(cursor).to_have_attribute("aria-level", "3")
        cursor.press("Enter")
        expect(find("#diffPanes")).to_contain_text("const n = 4999")
        find("#fileName").click()
        cursor.press("ArrowLeft")
        expect(cursor).to_have_attribute("aria-label", "src/group49")
        cursor.press("ArrowLeft")
        expect(cursor).to_have_attribute("aria-expanded", "false")
        find("#fileName").click()
        expect(cursor).to_have_attribute("aria-current", "true")
        cursor.press("PageUp")
        expect(cursor).to_be_in_viewport(ratio=1)
        cursor.press("Home")
        expect(cursor).to_have_attribute("aria-label", "src")
        tree.evaluate("e=>e.scrollTop=e.scrollHeight")
        expect(tree.locator('[aria-current=true]')).to_be_in_viewport(ratio=1)
        expect(cursor).to_be_focused()
        self.assertLess(rows.count(), 60)
        query = find("#fileQuery")
        query.fill("group49 item4999")
        expect(find("#fileCount")).to_have_text("1 / 5000")
        query.press("Enter")
        expect(find("#fileName")).to_have_text("src/group49/item4999.js")
        query.fill("")
        find("#fileName").click()
        return cursor

    def test_large_tree_can_reach_the_last_file_without_mounting_every_row(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        with running(Dashboard(roots=[self.repo])) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page(viewport={"width": 1280, "height": 670})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                # Keep Git timing out of a test of the browser's tree model.
                page.goto(server.origin)
                page.evaluate("""() => {
                  const diff=Array.from({length:5000},(_,i)=>({
                    path:'src/group'+Math.floor(i/100)+'/item'+i+'.js',version:String(i),
                    kind:'A',added:1,removed:0,edits:[[1,1,[],['const n = '+i]]]
                  }));
                  window.sample={labels:['HEAD','Worktree'],diff};
                  Diff.load(sample);
                }""")
                find = page.locator
                cursor = self._select_last_virtual_row(page, expect)
                self._refresh_selected_virtual_row(page, expect, cursor)
                # The path count stays the same but the last file disappears
                # and Git now returns the selected file at a different index.
                page.evaluate("""() => {
                  const diff=sample.diff.slice(0,-1).map(({path,version},i)=>({
                    path,version:i?version:'second',reuse:true
                  })).reverse();
                  diff.push({...sample.diff.at(-1),path:'replacement.txt',version:'new'});
                  Diff.load({...sample,diff});
                }""")
                expect(find("#fileName")).to_have_text("src/group0/item0.js")
                expect(find("#diffPanes")).to_contain_text("second update")
                sut = cursor

                # Act
                sut.press("End")

                # Assert
                expect(cursor).to_have_attribute("aria-label", "replacement.txt")
                expect(cursor).to_be_in_viewport(ratio=1)
                self.assertEqual(errors, [])

    def test_live_save_preserves_the_visible_part_of_a_long_path(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        path = "src/checkout/payments/policies/RetryPolicy.ts"
        (self.repo / path).parent.mkdir(parents=True)
        self.file(path, "export const limit = 3;\n")
        with running(Dashboard(roots=[self.repo])) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page(viewport={"width": 390, "height": 740})
                page.goto(server.origin + "/#" + server.token)
                page.locator(".watchRow").click()
                name = page.locator("#fileName")
                expect(name).to_have_text(path)
                self.assertGreater(name.evaluate("node => node.scrollLeft"), 0)
                name.evaluate("node => node.scrollLeft = 0")
                sut = self.file

                # Act
                sut(path, "export const limit = 5;\n")

                # Assert
                expect(page.locator(".reader")).to_contain_text("limit = 5", timeout=10000)
                expect(name).to_have_text(path)
                self.assertEqual(name.evaluate("node => node.scrollLeft"), 0)

    def _assert_rejected_batches(self, page: Page, invalid: list[object]) -> None:
        for bad in invalid:
            rejected = page.evaluate("""bad => {
              try{save(file('src/a.js','wrong',10),bad)}
              catch{return true}
              return false;
            }""", bad)
            self.assertTrue(rejected)

    def test_partial_saves_update_filtered_files_and_reject_invalid_batches(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        with running(Dashboard(roots=[self.repo])) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page(viewport={"width": 1280, "height": 720})
                page.goto(server.origin)
                find = page.locator
                page.evaluate("""() => {
                  const labels=['HEAD','Worktree'];
                  window.file=(path,version,added=1)=>({path,version,added,kind:'A',removed:0,
                    edits:[[1,1,[],Array.from({length:added},(_,i)=>version+' line '+i)]]});
                  window.save=(...diff)=>Diff.load({labels,diff,partial:true});
                  Diff.load({labels,diff:[file('tests/b.js','test'),file('src/a.js','first'),file('src/z.js','last')]});
                }""")
                find('[aria-label="tests/b.js"]').click()
                expect(find("#diffPanes")).to_contain_text("test line 0")
                find("#hideTests").check()
                find("#groupFiles").click()
                find("#fileQuery").fill("a.js")
                find("#fileQuery").press("Enter")
                find("#fileName").click()
                selected = find('.fileItem[aria-current="true"]')
                expect(selected).to_be_focused()
                # Nothing from a rejected batch can leak into the inventory,
                # including the good update preceding a bad reference.
                invalid = page.evaluate("""() => [file('missing.js','new'),file('src/a.js','duplicate'),
                    {path:'src/z.js',reuse:true,version:'stale'}]""")
                self._assert_rejected_batches(page, invalid)
                sut = page

                # Act
                sut.evaluate("""() => save({path:'src/a.js',version:'first',reuse:true},
                  file('tests/b.js','revised test',4),file('src/z.js','revised last',3))""")

                # Assert
                expect(find("#overallStats .added")).to_have_text("+4")
                expect(selected).to_be_focused()
                expect(find("#diffPanes")).to_contain_text("first line 0")
                page.evaluate("""() => save({...file('src/a.js','revised first',2),target:'Index'})""")
                expect(selected).to_be_focused()
                expect(selected).to_have_attribute("aria-description", "Added, Staged, 2 additions, 0 deletions")
                expect(selected.locator(".added")).to_have_text("+2")
                expect(selected.locator(".statusGlyph")).to_have_text("A")
                expect(find("#diffPanes")).to_contain_text("revised first line 1")
                find("#fileQuery").fill("")
                find("#hideTests").uncheck()
                expect(find("#overallStats .added")).to_have_text("+9")
                expect(find("#fileCount")).to_have_text("3")
                find('[aria-label="tests/b.js"]').click()
                expect(find("#diffPanes")).to_contain_text("revised test line 3")
                find('[aria-label="src/z.js"]').click()
                expect(find("#diffPanes")).to_contain_text("revised last line 2")

    def _create_tree(self, paths: list[str]) -> None:
        for path in paths:
            (self.repo / Path(path).parent).mkdir(parents=True, exist_ok=True)
            self.file(path, "Text for " + path + "\n")

    def _search_and_regroup_files(self, page: Page, expect: Callable[..., object], paths: list[str]) -> None:
        def folder(path: str) -> Locator:
            return page.locator(f'.folder[data-path="{path}"]')

        def item(path: str) -> Locator:
            return page.locator(f'.fileItem[aria-label="{path}"]')

        query = page.locator("#fileQuery")
        master = page.locator("#foldFiles")
        expect(folder("src")).to_have_count(1)
        expect(folder("src").locator(".folderCount")).to_have_text("4")
        expect(folder("src/ui/menu")).to_have_attribute("aria-level", "3")
        expect(item(paths[0])).to_have_attribute("aria-level", "4")
        expect(page.locator(".fileItem .baseName")).to_have_text(
            ["Entry2.cs", "Entry2.cs", "Entry10.cs", "View.cs", "ViewTests.cs", "root.md"])
        item(paths[0]).click()
        folder("src/api/menu").click()
        folder("src").click()
        expect(folder("src/ui")).to_have_count(0)
        expect(page.locator("#fileName")).to_have_text(paths[0])
        expect(page.locator("#diffPanes")).to_contain_text(paths[0])
        page.keyboard.press("ArrowRight")
        expect(folder("src/api/menu")).to_have_attribute("aria-expanded", "false")
        page.keyboard.press("ArrowRight")
        expect(folder("src/api")).to_be_focused()
        page.keyboard.press("ArrowLeft")
        expect(folder("src/api")).to_have_attribute("aria-expanded", "false")
        page.keyboard.press("ArrowLeft")
        expect(folder("src")).to_be_focused()
        self.file("src/api/menu/Added.cs", "extra\n")
        expect(folder("src").locator(".folderCount")).to_have_text("5", timeout=8000)
        expect(folder("src/api")).to_have_attribute("aria-expanded", "false")
        expect(folder("src")).to_be_focused()
        query.fill("api added")
        expect(page.locator(".fileItem")).to_have_count(1)
        expect(folder("src").locator(".folderCount")).to_have_text("1")
        query.press("Escape")
        expect(folder("src/api")).to_have_attribute("aria-expanded", "false")
        master.click()
        expect(page.locator(".folder")).to_have_count(2)
        expect(page.locator(".fileItem")).to_have_count(1)
        expect(master).to_have_attribute("aria-label", "Expand all folders")
        page.keyboard.press("/")
        expect(query).to_be_focused()
        query.fill("ui entry2")
        query.press("Escape")
        expect(folder("src")).to_have_attribute("aria-expanded", "false")
        query.fill("ui entry2")
        query.press("Enter")
        expect(query).not_to_be_focused()
        page.keyboard.press("Escape")
        expect(query).to_have_value("")
        expect(folder("src")).to_have_attribute("aria-expanded", "false")
        page.locator("#fileName").click()
        expect(item(paths[0])).to_be_focused()
        expect(folder("src/api")).to_have_attribute("aria-expanded", "false")
        expect(folder("tests")).to_have_attribute("aria-expanded", "false")
        folder("src/api").click(modifiers=["Alt"])
        expect(folder("src/api/menu")).to_have_attribute("aria-expanded", "true")
        master.click()
        master.click()
        expect(page.locator(".fileItem")).to_have_count(7)
        page.locator("#groupFiles").click()
        expect(master).to_be_hidden()
        expect(page.locator(".folder")).to_have_count(0)
        expect(item(paths[0])).to_have_attribute("aria-current", "true")
        page.locator("#groupFiles").click()

    def test_hierarchy_disclosure_search_and_refresh(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()

        paths = ["src/ui/menu/Entry2.cs", "src/ui/menu/Entry10.cs", "src/ui/View.cs",
                 "src/api/menu/Entry2.cs", "tests/ui/ViewTests.cs", "root.md"]
        self._create_tree(paths)
        with running(Dashboard(0, [self.repo])) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page(viewport={"width": 1300, "height": 800})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#" + server.token)
                page.locator(".watchRow").click()

                self._search_and_regroup_files(page, expect, paths)
                sut = page.locator("#hideTests")

                # Act
                sut.check()

                # Assert
                expect(page.locator('.folder[data-path="tests"]')).to_have_count(0)
                expect(page.locator("#fileCount")).to_have_text("6 / 7")
                self.assertEqual(errors, [])

    def test_hide_all_tests_preserves_sidebar_choice(self) -> None:
        # Arrange
        self.expect, sync_playwright, binary = self.browser_tools()

        self.file("ViewTests.cs", "test change\n")
        with running(Dashboard(0, [self.repo])) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                self._check_sidebar(browser.new_page(viewport={"width": 1300, "height": 800}), server, 1300, False)
                page = browser.new_page(viewport={"width": 800, "height": 800})
                with self.subTest(width=800), closing(page):
                    self._hide_tests(page, server, True)
                    sut = page.locator("#showTests")

                    # Act
                    sut.click()

                    # Assert
                    self.expect(page.locator("#toggleList")).to_have_attribute("aria-expanded", "true")

    def _hide_tests(self, page: Page, server: Dashboard, opened: bool) -> None:
        expect = self.expect
        page.goto(server.origin + "/#" + server.token)
        page.locator(".watchRow").click()
        toggle = page.locator("#toggleList")
        toggle.click()
        expect(toggle).to_have_attribute("aria-expanded", str(opened).lower())
        page.locator("#hideTests").check()
        expect(page.locator("#fileList")).to_be_hidden()

    def _check_sidebar(self, page: Page, server: Dashboard, width: int, opened: bool) -> None:
        expect = self.expect
        with self.subTest(width=width), closing(page):
            self._hide_tests(page, server, opened)
            page.locator("#showTests").click()
            expect(page.locator("#toggleList")).to_have_attribute("aria-expanded", str(opened).lower())
