"""Navigate real nested Git changes in the portable viewer."""
from pathlib import Path

from test_dashboard import DashboardCase
from dashboard import Dashboard
from test_portable import running


class FolderTreeTests(DashboardCase):
    def test_large_tree_can_reach_the_last_file_without_mounting_every_row(self):
        expect, sync_playwright, binary = self.browser_tools()
        with running(Dashboard(roots=[self.repo])) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            try:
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
                find("#viewFlag").click()
                find("#fileName").click()
                cursor.press("ArrowLeft")
                expect(cursor).to_have_attribute("aria-label", "src/group49")
                cursor.press("ArrowLeft")
                expect(cursor).to_have_attribute("aria-expanded", "false")
                find("#fileName").click()
                expect(cursor).to_have_class("fileItem viewed")
                cursor.press("PageUp")
                expect(cursor).to_be_in_viewport(ratio=1)
                cursor.press("Home")
                expect(cursor).to_have_attribute("aria-label", "src")
                tree.evaluate("e=>e.scrollTop=e.scrollHeight")
                expect(tree.locator(".viewed")).to_be_in_viewport(ratio=1)
                expect(cursor).to_be_focused()
                self.assertLess(rows.count(), 60)
                query = find("#fileQuery")
                query.fill("group49 item4999")
                expect(find("#fileCount")).to_have_text("1 / 5000")
                query.press("Enter")
                expect(find("#fileName")).to_have_text("src/group49/item4999.js")
                query.fill("")
                find("#fileName").click()
                page.evaluate("""() => {
                  const diff=sample.diff.map(({path,version})=>({path,version,reuse:true}));
                  diff[0]={...sample.diff[0],version:'updated',added:2,
                           edits:[[1,1,[],['updated line','extra line']]]};
                  Diff.load({...sample,diff});
                }""")
                expect(cursor).to_be_focused()
                expect(cursor).to_be_in_viewport(ratio=1)
                expect(find("#viewCount")).to_have_text("1 of 5000 viewed")
                page.evaluate("""() => {
                  const edit={...sample.diff[0],version:'second',added:2,
                              edits:[[1,1,[],['second update','extra line']]]};
                  Diff.load({labels:sample.labels,partial:true,diff:[edit]});
                }""")
                expect(cursor).to_be_focused()
                expect(find("#viewCount")).to_have_text("1 of 5000 viewed")
                find("#fileNext").click()
                expect(find("#fileName")).to_have_text("src/group0/item0.js")
                expect(find("#diffPanes")).to_contain_text("second update")
                expect(find("#overallStats .added")).to_have_text("+5001")
                expect(cursor.locator(".added")).to_have_text("+2")
                # The path count stays the same but the viewed file disappears
                # and Git now returns the selected file at a different index.
                page.evaluate("""() => {
                  const diff=sample.diff.slice(0,-1).map(({path,version},i)=>({
                    path,version:i?version:'second',reuse:true
                  })).reverse();
                  diff.push({...sample.diff.at(-1),path:'replacement.txt',version:'new'});
                  Diff.load({...sample,diff});
                }""")
                expect(find("#viewCount")).to_have_text("0 of 5000 viewed")
                expect(find("#diffPanes")).to_contain_text("second update")
                cursor.press("End")
                expect(cursor).to_have_attribute("aria-label", "replacement.txt")
                expect(cursor).to_be_in_viewport(ratio=1)
                self.assertEqual(errors, [])
            finally:
                browser.close()

    def test_hierarchy_disclosure_search_and_refresh(self):
        expect, sync_playwright, binary = self.browser_tools()

        paths = ["src/ui/menu/Entry2.cs", "src/ui/menu/Entry10.cs", "src/ui/View.cs",
                 "src/api/menu/Entry2.cs", "tests/ui/ViewTests.cs", "root.md"]
        for path in paths:
            (self.repo / Path(path).parent).mkdir(parents=True, exist_ok=True)
            self.file(path, "Text for " + path + "\n")
        with running(Dashboard(0, [self.repo])) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page(viewport={"width": 1300, "height": 800})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#" + server.token)
                page.locator(".watchRow").click()

                def folder(path):
                    return page.locator(f'.folder[data-path="{path}"]')

                def item(path):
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
                page.locator("#viewFlag").click()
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
                page.locator("#hideTests").check()
                expect(folder("tests")).to_have_count(0)
                expect(page.locator("#viewCount")).to_have_text("1 of 6 viewed")
                self.assertEqual(errors, [])
            finally:
                browser.close()

    def test_hide_all_tests_preserves_sidebar_choice(self):
        expect, sync_playwright, binary = self.browser_tools()

        self.file("ViewTests.cs", "test change\n")
        with running(Dashboard(0, [self.repo])) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            try:
                for width, opened in [(1300, False), (800, True)]:
                    with self.subTest(width=width):
                        page = browser.new_page(viewport={"width": width, "height": 800})
                        page.goto(server.origin + "/#" + server.token)
                        page.locator(".watchRow").click()
                        toggle = page.locator("#toggleList")
                        toggle.click()
                        expect(toggle).to_have_attribute("aria-expanded", str(opened).lower())
                        page.locator("#hideTests").check()
                        expect(page.locator("#fileList")).to_be_hidden()
                        page.locator("#showTests").click()
                        expect(toggle).to_have_attribute("aria-expanded", str(opened).lower())
                        page.close()
            finally:
                browser.close()
