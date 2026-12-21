"""Live worktree discovery and full-file browsing in disposable Git checkouts."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Event, Thread
from unittest.mock import patch

from test_dashboard import DashboardCase
from dashboard import Dashboard
from local_git import ReviewError, ReviewLimit
from worktrees import heads


class WorktreeTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.server = Dashboard(port=0, roots=[self.repo])
        self.addCleanup(self.server.server_close)

    def test_refresh_keeps_the_previous_inventory_available_to_readers(self):
        trees = self.server.trees
        row, = trees.public()
        key = row["id"]
        expected = trees.get(key)
        reading, resume = Event(), Event()

        def delayed(repo):
            reading.set()
            resume.wait(5)
            return heads(repo)

        with patch("worktrees.heads", delayed), ThreadPoolExecutor(2) as pool:
            refresh = pool.submit(trees.public)
            try:
                self.assertTrue(reading.wait(3))
                self.assertEqual(pool.submit(trees.get, key).result(timeout=2), expected)
            finally:
                resume.set()
            self.assertEqual(refresh.result(), [row])

    def test_discover_and_remove_linked_checkout(self):
        trees = self.server.trees
        main, = trees.public()
        self.assertTrue(main["primary"])
        self.assertEqual(main["oid"], self.git("rev-parse", "HEAD").decode().strip())
        self.assertEqual(main["subject"], self.git("log", "-1", "--format=%s").decode().strip())
        self.assertEqual(main["committed"], int(self.git("log", "-1", "--format=%ct")))
        with tempfile.TemporaryDirectory() as folder:
            linked = Path(folder)/"other"
            self.git("worktree", "add", "-q", "--detach", str(linked), "HEAD")
            _, row = trees.public()
            self.assertEqual(row["label"], "Detached HEAD")
            self.assertEqual(row["group"], main["group"])
            self.assertEqual(trees.include(linked)["group"], main["group"])
            self.assertNotEqual(row["id"], main["id"])
            self.assertEqual(main["subject"], row["subject"])
            if main["created"] and row["created"]:
                self.assertGreaterEqual(row["created"], main["created"])
            (linked/"math.py").write_text("linked edit\n")
            model = self.server.current(row["id"], True)["model"]
            self.assertEqual(model["diff"][0]["path"], "math.py")
            self.assertEqual(self.server.current(main["id"], False)["state"], "clean")
            (linked/"math.py").write_bytes((self.repo/"math.py").read_bytes())
            checkout = self.server.selected_checkout(row["id"])
            pin = self.server.stories.add(checkout, title="Stack", commit="HEAD")
            live = self.server.stories.add(checkout, title="Stack")
            self.git("worktree", "remove", str(linked))
            self.assertEqual(self.server.story_reader.view(pin["id"])["state"], "changed")
            self.assertEqual(self.server.story_reader.view(pin["id"])["count"], 3)
            with self.assertRaisesRegex(ReviewError, "unavailable"):
                self.server.story_reader.view(live["id"])
            self.assertEqual(trees.public(), [main])
            self.assertIsNone(trees.get(row["id"]))

    def test_tracks_head_and_respects_ignores(self):
        self.file(".gitignore", "ignored.log\n")
        self.commit("Exclude generated log")
        self.file("ignored.log", "not visible")
        self.file("draft.py", "print(42)\n")
        self.file("math.py", "def answer(): return 42\n")
        row, = self.server.trees.public()
        key = row["id"]
        first = self.server.current(key, True)
        self.assertEqual(first["count"], 2)
        self.assertEqual(first["untracked"], 1)
        same = self.server.current(key, True, first["version"])
        self.assertNotIn("model", same)
        self.assertEqual({f["path"] for f in first["model"]["diff"]}, {"draft.py", "math.py"})
        self.file(".gitignore", "ignored.log\ndraft.py\n")
        snapshot = self.server.current(key, True)["model"]
        self.assertNotIn("draft.py", [f["path"] for f in snapshot["diff"]])
        self.file(".gitignore", "ignored.log\n")
        self.commit("Implement answer")
        updated, = self.server.trees.public()
        self.assertEqual(updated["subject"], "Implement answer")
        self.assertEqual(updated["created"], row["created"])
        self.assertEqual(self.server.current(key, True)["state"], "clean")
        self.git("switch", "-qc", "next-branch")
        self.assertEqual(self.server.current(key, True)["binding"], "next-branch")

    def test_batch_matches_individual_git_blobs(self):
        from live_git import target
        self.file("new text.txt", "updated\n")
        self.file("math.py", "def answer(): return 42\n")
        repo, _, commit = target(self.repo)
        paths = ["math.py", "new text.txt"]
        objects = {p: self.git("rev-parse", commit + ":" + p).decode().strip() for p in paths}
        self.assertEqual(repo.base_files(objects),
                         {p: self.git("show", commit + ":" + p).decode().splitlines() for p in paths})
        row, = self.server.trees.public()
        result = self.server.current(row["id"], True)
        self.assertEqual(result["count"], 2)
        self.assertEqual({f["path"] for f in result["model"]["diff"]}, set(paths))

    def test_shared_blobs_still_count_each_copy_against_the_inline_limits(self):
        from live_git import target
        repo, _, _ = target(self.repo)
        oid = self.git("rev-parse", "HEAD:math.py").decode().strip()
        paths = {"one.py": oid, "two.py": oid}
        before = repo.remaining, repo.lines_left
        expected = repo.base_files({"one.py": oid})["one.py"]
        size, lines = before[0] - repo.remaining, before[1] - repo.lines_left
        for byte_limit, line_limit in ((size*2-1, lines*2), (size*2, lines*2-1)):
            repo.remaining, repo.lines_left = byte_limit, line_limit
            with self.assertRaises(ReviewLimit):
                repo.base_files(paths)
        repo.remaining, repo.lines_left = size*2, lines*2
        self.assertEqual(repo.base_files(paths), dict.fromkeys(paths, expected))
        self.assertEqual((repo.remaining, repo.lines_left), (0, 0))

    def test_preferences_survive_restart_and_ignore_invalid_settings(self):
        path = self.home / "viewer" / "preferences.json"
        with Dashboard(port=0, preferences=path) as first:
            self.assertEqual(first.preferences.values, dict(sort="newest", hideClean=True))
            first.preferences.update("sort", "commit")
            first.preferences.update("hideClean", "0")
            self.assertFalse(first.preferences.update("sort", "invalid"))
        with Dashboard(port=0, preferences=path) as second:
            self.assertEqual(second.preferences.values, dict(sort="commit", hideClean=False))
        path.write_text("invalid", encoding="utf8")
        with Dashboard(port=0, preferences=path) as third:
            self.assertEqual(third.preferences.values, dict(sort="newest", hideClean=True))

    def test_browser_click_worktree_to_watch_diff(self):
        expect, sync_playwright, binary = self.browser_tools()
        thread = Thread(target=self.server.run)
        thread.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=binary)
                page = browser.new_page()
                page.set_default_timeout(7000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(self.server.origin + "/#" + self.server.token)
                expect(page.locator(".watchIssue")).to_have_text("Clean")
                toggle = page.locator("#hideClean")
                expect(toggle).to_be_checked()
                expect(page.locator(".watchRow")).to_be_hidden()
                expect(page.locator("#total")).to_have_text("0 / 1")
                expect(page.locator("#emptyReason")).to_have_text("All worktrees are clean.")
                page.reload()
                expect(toggle).to_be_checked()
                expect(page.locator("#showClean")).to_be_visible()
                page.locator("#showClean").click()
                expect(toggle).not_to_be_checked()
                expect(page.locator(".watchRow")).to_be_visible()
                toggle.check()
                self.file("util.py", "changed while reading\n")
                expect(page.locator(".watchRow")).to_be_visible(timeout=10000)
                expect(page.locator("#total")).to_have_text("1 / 1")
                page.locator(".watchRow").click()
                expect(page.locator("#diffPanes")).to_contain_text("changed while reading")
                self.file("fresh.py", "new source\n")
                expect(page.locator(".fileItem")).to_have_count(2, timeout=8500)
                page.locator('.fileItem[aria-label="fresh.py"]').click()
                expect(page.locator("#diffPanes")).to_contain_text("new source")
                self.commit("Save work")
                expect(page.locator("#waitingPanel")).to_be_visible(timeout=8500)
                page.locator("#backHome").click()
                expect(toggle).to_be_checked()
                expect(page.locator(".watchRow")).to_be_hidden()
                expect(page.locator("#searchReviews")).to_be_focused()
                page.locator("#searchReviews").fill("Save work")
                expect(page.locator("#emptyReason")).to_have_text("All matching worktrees are clean.", timeout=10000)
                self.file("util.py", "another change\n")
                expect(page.locator(".watchRow")).to_be_visible(timeout=10000)
                page.locator(".watchRow").click()
                expect(page.locator("#diffPanes")).to_contain_text("another change", timeout=8500)
                page.locator("#backHome").click()
                expect(page.locator(".watchRow")).to_have_count(1)
                expect(page.locator(".watchLabel")).to_have_text("Save work")
                short = self.git("rev-parse", "HEAD").decode()[:8]
                page.locator("#searchReviews").fill("save " + short)
                expect(page.locator(".watchRow")).to_be_visible()
                page.locator("#searchReviews").fill("not-a-match")
                expect(page.locator("#noResults")).to_be_visible()
                page.locator("#clearSearch").click()
                page.keyboard.press("Enter")
                expect(page.locator("#diff")).to_be_visible()
                # A failed check must never be mistaken for a clean worktree.
                page.locator("#backHome").click()
                page.locator("#searchReviews").fill("")
                rows = [dict(id=str(n)*32, project="Demo", label=label, location="/"+label,
                             subject="", oid="", created=n, committed=n)
                        for n, label in enumerate(("clean", "edited", "unavailable"), 1)]
                page.route("**/api/worktrees", lambda route: route.fulfill(json=rows))
                for item, status in zip(rows, ("clean", "changed", "unavailable")):
                    page.route("**/api/worktrees/"+item["id"],
                               lambda route, request, state=status: route.fulfill(json=dict(
                                   state=state, count=int(state=="changed"), added=1, removed=0,
                                   reason="Check failed" if state=="unavailable" else "")))
                page.reload()
                expect(page.locator("#total")).to_have_text("2 / 3")
                expect(page.locator(".watchRow:visible .treeBranch")).to_have_text(["unavailable", "edited"])
                page.locator("#searchReviews").fill("clean")
                expect(page.locator("#emptyReason")).to_have_text("All matching worktrees are clean.")
                page.route("**/api/worktrees", lambda route: route.abort())
                expect(page.locator("#emptyReason")).to_have_text("Unable to check for changes.")
                self.assertEqual(errors, [])
                browser.close()
        finally:
            self.server.stopping.set()
            thread.join(timeout=4)
