"""Full-file reviews using the same data path as the portable app."""
import shutil
from threading import Thread

from test_dashboard import DashboardCase
from test_portable import materialize
from dashboard import Dashboard
from live_git import scan


class FullReviewTests(DashboardCase):
    def test_whole_20000_line_versions_reconstruct_exactly(self):
        old = ["class Big {"] + [f"    int value{i} = {i};" for i in range(2, 20000)] + ["}"]
        new = old.copy()
        new[49] += " // near start"
        new[9999:10000] = ["    // middle insertion", "    int mid = 10000;"]
        new[-12:-10] = ["    // late replacement"]
        self.file("Big.cs", "\n".join(old) + "\n")
        self.commit("Pre-change fixture")
        self.file("Big.cs", "\n".join(new) + "\n")
        model = scan(self.checkout(), detail=True)["model"]
        self.assertEqual(materialize(model)["Big.cs"], (old, new))
        self.assertEqual([edit[0] for edit in model["diff"][0]["edits"]], [50, 10000, 19989])

    def test_browser_opens_live_diff_and_open_file_list(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Optional browser check needs Playwright and Chromium")
        browser_path = shutil.which("chromium") or shutil.which("google-chrome")
        if not browser_path:
            self.skipTest("Chromium executable unavailable")
        functions = [
            f"def flow_{start}_step_{i}(large_argument_name: str):\n"
            f"    return flow_{start}_step_{i+1}(large_argument_name)\n"
            if i < 5 else f"def flow_{start}_step_{i}(large_argument_name: str):\n"
                          "    return large_argument_name\n"
            for start in range(2) for i in range(6)
        ]
        source = "\n".join(functions)
        self.file("wide.py", source)
        self.commit("Exercise long lines and repeated changes")
        changed = source.replace(": str", ": bytes")
        self.file("wide.py", changed)
        server = Dashboard(roots=[self.repo])
        thread = Thread(target=server.run)
        thread.start()
        try:
            with sync_playwright() as driver:
                browser = driver.chromium.launch(executable_path=browser_path)
                page = browser.new_page(viewport={"width": 1100, "height": 730})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#" + server.token)
                page.locator(".watchOpen").click()
                expect(page.locator("#diff")).to_be_visible()
                expect(page.locator("#fileList")).to_be_visible()
                page.locator("#toggleList").click()
                expect(page.locator("#fileList")).to_be_hidden()
                self.file("wide.py", changed.replace(": bytes", ": bool"))
                expect(page.locator("#diffPanes")).to_contain_text("bool", timeout=12000)
                expect(page.locator("#fileList")).to_be_hidden()
                page.locator("#toggleList").click()
                expect(page.locator("#fileList")).to_be_visible()
                self.assertEqual(errors, [])
        finally:
            server.stopping.set()
            thread.join(timeout=4)
            server.server_close()
