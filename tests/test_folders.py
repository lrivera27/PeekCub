"""Navigate real nested Git changes in the portable viewer."""
import shutil
from pathlib import Path

from test_dashboard import DashboardCase
from dashboard import Dashboard
from test_portable import running


class FolderTreeTests(DashboardCase):
    def test_hierarchy_disclosure_search_and_refresh(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Optional browser check needs Playwright")
        binary = shutil.which("chromium") or shutil.which("google-chrome")
        if not binary:
            self.skipTest("Chromium unavailable")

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
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Optional browser check needs Playwright")
        binary = shutil.which("chromium") or shutil.which("google-chrome")
        if not binary:
            self.skipTest("Chromium unavailable")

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
