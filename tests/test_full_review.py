"""Whole-file and optional real Chromium checks; the standard suite needs only Git and Python."""
import json
import shutil
import subprocess
import sys
from threading import Thread
import unittest

from test_dashboard import DashboardCase
from test_review import CLI
from dashboard import Dashboard


class FullReviewTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.old = ["class Big {"] + [f"    int value{i} = {i};" for i in range(2, 20000)] + ["}"]
        self.new = self.old.copy()
        self.new[49] += " // near start"
        self.new[9999:10000] = ["    // middle insertion", "    int mid = 10000;"]
        self.new[-12:-10] = ["    // late replacement"]
        self.file("Big.cs", "\n".join(self.old) + "\n")
        for name in ("OrderTests.cs", "Contest.cs"):
            self.file(name, "class Thing {}\n")
        self.commit("Pre-change fixture")
        self.file("Big.cs", "\n".join(self.new) + "\n")
        for name in ("OrderTests.cs", "Contest.cs"):
            self.file(name, "class OtherThing {}\n")
        self.commit("Change three distant sections")

    def generate(self):
        subprocess.run([sys.executable, "-I", "-S", "-B", str(CLI), "HEAD~", "HEAD"],
                       cwd=self.repo, capture_output=True, timeout=25, check=True)
        return json.loads(self.preview.read_text("utf8").split('id="snapshot">')[1].split("</script>")[0])

    def test_whole_20000_line_versions_reconstruct_exactly(self):
        model = self.generate()
        file = next(f for f in model["diff"] if f["path"] == "Big.cs")
        before = [row[2] for row in file["rows"] if row[0]]
        after = [row[-1] for row in file["rows"] if row[1]]
        self.assertEqual(before, self.old)
        self.assertEqual(after, self.new)
        self.assertEqual(len(file["sections"]), 3)
        self.assertEqual([file["rows"][i][0] for i, _, _ in file["sections"]], [50, 10000, 19989])

    def test_browser_scroll_filter_and_navigate(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Optional browser check needs Playwright and Chromium")
        browser_path = shutil.which("chromium") or shutil.which("google-chrome")
        if not browser_path:
            self.skipTest("Chromium executable unavailable")
        self.generate()
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=browser_path)
            page = browser.new_page(viewport={"width": 1380, "height": 800})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(self.preview.as_uri())
            expect(page.locator("#fileList")).to_be_visible()
            expect(page.locator("#toggleList")).to_have_attribute("aria-expanded", "true")
            # Reuse the visible lines on a small scroll, even deep in an unchanged gap.
            reader = page.locator(".reader").first
            reader.evaluate("v=>v.scrollTop=19*5000+3")
            anchor = page.locator('.sourceLine[data-line="5005"]').first
            expect(anchor).to_be_visible()
            original = anchor.element_handle()
            first = reader.locator(".sourceLine").first.get_attribute("data-line")
            reader.evaluate("v=>v.scrollTop+=19")
            expect(reader.locator(".sourceLine").first).not_to_have_attribute("data-line", first)
            self.assertTrue(original.evaluate("node=>node.isConnected"))
            anchor_y = anchor.bounding_box()["y"]
            for layout in ("sideBySide", "oneSide"):
                page.locator("#"+layout).click()
                self.assertAlmostEqual(anchor.bounding_box()["y"], anchor_y, delta=1)
                expect(anchor).to_be_visible()
            for query, text in (("value17321", "value17321"), ("value19989", "value19989"),
                                ("middle insertion", "middle insertion")):
                page.keyboard.press("Control+f")
                page.locator("#findQuery").fill(query)
                page.keyboard.press("Enter")
                expect(reader.locator(".current")).to_contain_text(text)
            page.locator(".fileItem").first.click()
            page.locator("#hideTests").check()
            self.assertEqual(page.locator(".fileItem").count(), 2)
            self.assertFalse(page.get_by_role("button", name="OrderTests.cs", exact=True).count())
            self.assertTrue(page.locator('.fileItem[aria-label="Contest.cs"]').count())
            for mode in ("oneSide", "sideBySide"):
                page.locator("#"+mode).click()
                page.locator(".reader").first.evaluate("v=>v.scrollTop=0")
                expect(page.locator(".reader .sourceLine code").first).to_have_text("class Big {")
                page.locator("#hunkNext").click()
                expect(page.locator("#hunkPosition")).to_have_text("Section 2 / 3")
                expect(page.locator("#diffPanes")).to_contain_text("middle insertion")
                page.locator("#hunkNext").click()
                expect(page.locator("#diffPanes")).to_contain_text("late replacement")
                page.locator(".reader").first.evaluate("v=>v.scrollTop=v.scrollHeight")
                for reader in page.locator(".reader").all():
                    expect(reader.locator(".sourceLine:last-child code")).to_have_text("}")
                self.assertLess(page.locator(".sourceLine").count(), 200)
                if mode == "oneSide":
                    page.locator("#hunkBack").click()
                    page.locator("#hunkBack").click()
            page.locator("#hideTests").uncheck()
            self.assertTrue(page.locator('.fileItem[aria-label="OrderTests.cs"]').count())
            self.assertEqual(errors, [])
            # Exercise the actual live dashboard as well as the standalone file.
            self.reg.register(self.repo, "HEAD~", live_map=True)
            self.file("Big.cs", "\n".join(self.old) + "\n")
            server = Dashboard(self.reg, port=0)
            thread = Thread(target=server.run)
            thread.start()
            try:
                page.goto(server.origin + "/#" + server.token)
                page.locator(".watchOpen").click()
                expect(page.locator("#fileName")).to_have_text("Big.cs")
                page.locator("#hunkNext").click()
                expect(page.locator("#diffPanes")).to_contain_text("middle insertion")
                self.assertLess(page.locator(".sourceLine").count(), 120)
            finally:
                server.stopping.set()
                thread.join(timeout=4)
                server.server_close()

            self.file("Big.cs", "\n".join(self.new) + "\n")
            # Test-only changes have a recoverable empty state in the viewer.
            self.file("OrderTests.cs", "class FinalTest {}\n")
            self.commit("Only unit tests")
            self.generate()
            page.goto(self.preview.as_uri())
            page.locator("#viewFlag").click()
            page.locator("#hideTests").check()
            expect(page.locator("#emptyDiff")).to_be_visible()
            page.locator("#hideTests").uncheck()
            expect(page.locator("#fileName")).to_have_text("OrderTests.cs")
            expect(page.locator("#viewFlag")).to_have_attribute("aria-pressed", "true")
            # Hiding a test caller keeps its real production callee as a root.
            root = "class OrderTests { int Check() { return new Contest().Compute(); } }"
            leaf = "class Contest { public int Compute() { return 1; } }"
            self.file("OrderTests.cs", root+"\n")
            self.file("Contest.cs", leaf+"\n")
            self.commit("Test calls production code")
            self.file("OrderTests.cs", root.replace("Check()", "Check(int n)")+"\n")
            self.file("Contest.cs", leaf.replace("return 1", "return 2")+"\n")
            self.commit("Change caller and callee")
            outline = {"title": "Verify calculation", "steps": [
                {"file": "OrderTests.cs", "name": "Check", "before": [1, 1], "after": [1, 1]},
                {"file": "Contest.cs", "name": "Compute", "parent": 0, "call": 1,
                 "before": [1, 1], "after": [1, 1]}]}
            subprocess.run([sys.executable, "-I", "-S", "-B", str(CLI), "HEAD~", "--map"],
                           cwd=self.repo, input=json.dumps(outline).encode(), capture_output=True, check=True)
            page.reload()
            expect(page.locator("#diff")).to_be_visible()
            page.locator("#mapMode").click()
            expect(page.locator(".plot")).to_have_count(2)
            page.locator("#hideTests").check()
            expect(page.locator(".plot")).to_have_count(1)
            expect(page.locator(".plot")).to_contain_text("Compute")
            page.locator("#diffMode").click()
            expect(page.locator("#fileName")).to_have_text("Contest.cs")
            self.assertEqual(errors, [])
            browser.close()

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
        self.commit("Two tall trees with long signatures")
        self.reg.register(self.repo, live_map=True)
        changed = source.replace(": str", ": bytes")
        self.file("wide.py", changed)
        server = Dashboard(self.reg, port=0)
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
                expect(page.locator("#mapMode")).to_be_hidden()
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
