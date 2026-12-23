"""Graph traversal and the actual comparison opened by a graph selection."""
import shutil
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import running
from dashboard import Dashboard
from live_git import Checkout
from local_git import ReviewError
import graph


class GraphTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.checkout = Checkout.locate(self.repo)

    def test_branches_merges_search_and_comparison(self):
        self.git("branch", "topic", "HEAD~1")
        self.git("switch", "-q", "topic")
        self.file("topic.md", "topic\n")
        self.commit("Side work")
        self.git("switch", "-q", "-")
        self.git("merge", "--no-ff", "-q", "-m", "Merge", "topic")
        self.file("local.txt", "do not include")
        result = graph.history(self.checkout, {})
        merge, *rest = result["commits"]
        self.assertEqual(len(merge["parents"]), 2)
        topic = next(b for b in result["branches"] if b["name"] == "topic")
        branch = graph.history(self.checkout, {"branch": topic["ref"]})
        self.assertEqual([c["subject"] for c in branch["commits"]], ["Side work", "Base"])
        for query in ("sIDE work", topic["oid"][:10], "topic"):
            self.assertEqual(graph.history(self.checkout, {"query": query})["commits"], branch["commits"][:1])
        first = graph.compare(self.checkout, {"tip": merge["oid"]})["model"]
        self.assertEqual([f["path"] for f in first["diff"]], ["topic.md"])
        root = rest[-1]["oid"]
        changes = graph.compare(self.checkout, {"base": root, "tip": merge["oid"]})
        self.assertEqual(changes["count"], 4)
        self.assertEqual(graph.compare(self.checkout, {"tip": root})["model"]["labels"][0], "Empty tree")

    def test_binary_pages_read_the_selected_revision_after_later_edits(self):
        path = self.repo / "file.bin"
        path.write_bytes(b"\0initial")
        self.commit("Add binary")
        tip = self.git("rev-parse", "HEAD").decode().strip()
        path.write_bytes(b"\0replacement")
        self.commit("Replace binary")
        file, = graph.compare(self.checkout, {"tip": tip})["model"]["diff"]
        page = graph.compare(self.checkout, {"tip": tip, "page": 0, "version": file["version"]})
        self.assertEqual(bytes.fromhex(page["after"]), b"\0initial")

    def test_message_body_matches_and_stash_is_not_a_branch(self):
        self.git("commit", "--allow-empty", "-qm", "Subject", "-m", "Additional context")
        self.file("math.py", "stash this")
        self.git("stash", "push", "-q")
        self.git("notes", "add", "-m", "local note")
        results = graph.history(self.checkout, {"query": "additional context"})
        self.assertEqual([c["subject"] for c in results["commits"]], ["Subject"])
        self.assertEqual(len(graph.history(self.checkout, {})["commits"]), 3)

    def test_branch_refresh_follows_the_selected_name_even_when_an_alias_stays_behind(self):
        self.git("branch", "alias")
        ref = self.git("symbolic-ref", "HEAD").decode().strip()
        self.file("new.md", "new")
        self.commit("Advance")
        for name, subject in [(ref, "Advance"), ("refs/heads/alias", "Change")]:
            self.assertEqual(graph.history(self.checkout, {"branch": name})["commits"][0]["subject"], subject)

    def test_page_continuity_and_moved_refs(self):
        with patch.object(graph, "PAGE", 1):
            first = graph.history(self.checkout, {})
            cursor = dict(stamp=first["stamp"], offset=first["next"])
            second = graph.history(self.checkout, cursor)
            self.assertIsNone(second["next"])
            self.assertEqual(second["commits"][0]["oid"], first["commits"][0]["parents"][0])
            self.git("branch", "new")
            with self.assertRaises(ReviewError):
                graph.history(self.checkout, cursor)

    def test_reject_invalid_arguments(self):
        for data in ({"offset": -1}, {"branch": "--all"}, {"query": []}):
            with self.assertRaises(ReviewError):
                graph.history(self.checkout, data)
        for tip in ("HEAD", "--help", [], "abc"):
            with self.assertRaises(ReviewError):
                graph.compare(self.checkout, {"tip": tip})

    def test_history_and_comparison_recheck_config_after_discovery(self):
        with Dashboard(roots=[self.repo]) as server:
            row, = server.list_trees()
            config = server.trees.config(row["id"])
            self.git("config", "filter.new.clean", "must-not-run")
            for read in (graph.history, graph.compare):
                with self.subTest(read=read), self.assertRaisesRegex(ReviewError, "filters"):
                    read(self.checkout, {"tip": row["oid"]}, config=config.copy())

    def test_graph_from_all_worktrees_and_repository_picker(self):
        expect, sync_playwright, binary = self.browser_tools()
        second = self.home.parent / "other-project"
        shutil.copytree(self.repo, second)
        self.file("working.md", "new\n")
        with running(Dashboard(0, [self.repo, second], self.home)) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page()
                page.set_default_timeout(7000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#" + server.token)
                page.locator("#browseAll").click()
                page.locator("#updateBtn").evaluate("e=>{e.hidden=false;e.classList.add('available')}")
                for width in (320, 390, 768, 911, 920, 1031, 1050, 1280):
                    page.set_viewport_size({"width": width, "height": 800})
                    expect(page.locator("#browseStories")).to_be_in_viewport()
                    expect(page.locator("#openGraph")).to_be_hidden()
                    page.locator("#menuButton").click()
                    expect(page.locator("#openGraph")).to_be_in_viewport()
                    page.keyboard.press("Escape")
                    self.assertTrue(page.locator("#appBar").evaluate("e=>e.scrollWidth<=e.clientWidth"), width)
                page.locator("#menuButton").press("ArrowDown")
                page.keyboard.press("g")
                expect(page.locator("#openGraph")).to_be_focused()
                page.keyboard.press("Enter")
                page.locator(".graphRepo").filter(has_text=self.repo.name).click()
                expect(page.locator("#liveName")).to_have_text(self.repo.name)
                expect(page.locator("#diff")).to_be_visible()
                page.locator("#backHome").click()
                expect(page.locator("#listTitle")).to_have_text("All worktrees")
                page.locator("#menuButton").click()
                page.locator("#openGraph").click()
                expect(page.locator(".graphRepo")).to_have_count(2)
                page.locator("#graphFilter").press("ArrowDown")
                expect(page.locator(".graphRepo").first).to_be_focused()
                page.keyboard.press("End")
                expect(page.locator(".graphRepo").last).to_be_focused()
                page.keyboard.press("ArrowDown")
                expect(page.locator("#graphFilter")).to_be_focused()
                page.locator("#graphFilter").fill("no-result")
                expect(page.locator("#graphNoMatch")).to_be_visible()
                page.locator("#graphFilter").fill("other-project")
                page.locator("#graphFilter").press("Enter")
                expect(page.locator("#liveName")).to_have_text(second.name)
                expect(page.locator("#diff")).to_be_visible()
                page.reload()
                expect(page.locator("#liveName")).to_have_text(second.name)
                page.locator(".graphRow:not(.graphLive)").last.click()
                expect(page.locator("#liveBranch")).to_contain_text("Base")
                page.go_back()
                expect(page.locator("#listTitle")).to_have_text("All worktrees")
                page.locator("#menuButton").click()
                page.locator("#openGraph").click()
                expect(page.locator("#graphPicker")).to_be_visible()
                page.go_forward()
                expect(page.locator("#graphPicker")).not_to_be_visible()
                expect(page.locator("#liveName")).to_have_text(second.name)
                expect(page.locator("#liveBranch")).to_contain_text("Base")
                self.assertEqual(errors, [])
            finally:
                browser.close()

    @patch.object(graph, "PAGE", 2)
    def test_graph_viewer(self):
        expect, sync_playwright, binary = self.browser_tools()
        self.file("working.md", "new\n")
        with running(Dashboard(0, [self.repo], self.home)) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page(viewport={"width": 1300, "height": 800})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#" + server.token)

                def open_shortcuts(route):
                    page.locator("#menuButton").click()
                    page.locator("#aboutBtn").click()
                    route.continue_()

                page.route("**/api/graph/diff", open_shortcuts, times=1)
                expect(page.locator("#projectPath")).to_have_text(str(self.repo))
                page.locator("#menuButton").click()
                page.locator("#openGraph").click(timeout=5000)
                expect(page.locator("#about")).to_be_visible()
                page.keyboard.press("Escape")
                rows = page.locator(".graphRow:not(.graphLive)")
                expect(rows).to_have_count(2)
                expect(page.locator('.graphRow[tabindex="0"]')).to_have_count(1)
                expect(page.locator(".fileItem")).to_have_count(3)
                page.locator(".fileItem").first.press("Shift+ArrowDown")
                expect(page.locator("#liveBranch")).to_contain_text("Base")
                expect(page.locator("#meta")).to_contain_text("Empty tree")
                page.locator("#graphBase").click()
                rows.first.click()
                expect(page.locator("#liveBranch")).to_contain_text("→")
                page.locator(".graphLive").click()
                expect(page.locator("#fileName")).to_contain_text("working.md")
                page.route("**/view", lambda route: route.abort(), times=1)
                expect(page.locator("#waitingPanel h1")).to_have_text("Diff unavailable")
                expect(page.locator("#diff")).to_be_visible()
                self.git("switch", "-q", "-c", "different", "HEAD~1")
                expect(page.locator("#waitingPanel h1")).to_have_text("Worktree moved", timeout=10000)
                page.locator("#refresh").click()
                expect(page.locator("#liveBranch")).to_contain_text("different")
                page.locator("#graphSearch").fill("base")
                expect(rows).to_have_count(1)
                page.locator("#graphSearch").press("Escape")
                expect(rows).to_have_count(2)
                rows.last.click()
                self.git("switch", "-q", "-")
                self.git("commit", "--allow-empty", "-qm", "Newest")
                page.locator("#refresh").click()
                expect(rows).to_have_count(3)
                expect(page.locator(".graphRow[aria-pressed=true]")).to_contain_text("Base")
                page.locator("#graphSearch").fill("Newest")
                expect(rows).to_have_count(1)
                page.locator("#graphSearch").press("Escape")
                expect(rows).to_have_count(3)
                expect(rows.last).to_have_attribute("aria-pressed", "true")

                # A new graph starts on page one. Check keyboard paging independently.
                page.locator("#backHome").click()
                page.locator("#menuButton").click()
                page.locator("#openGraph").click()
                expect(rows).to_have_count(2)
                page.locator("#graphMore").press("Enter")
                expect(rows).to_have_count(3)
                expect(rows.last).to_be_focused()
                page.locator("#backHome").click()
                expect(page.locator("#menuButton")).to_be_focused()
                self.assertEqual(errors, [])
                self.assertEqual(server.stories.list(), [])
            finally:
                browser.close()
