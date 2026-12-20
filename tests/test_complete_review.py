"""Compare the review inventory and individual changes with real Git snapshots."""
import os
import shutil
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import fetch, materialize, running
from test_stories import post
from dashboard import Dashboard
from live_git import Checkout, pinned, scan
from local_git import ReviewError
from stories import reference


class CompleteReviewTests(DashboardCase):
    def test_only_line_endings_and_mode_changes_are_identifiable(self):
        self.git("config", "core.autocrlf", "false")
        self.file("math.py", "first\nmiddle\nlast\n")
        self.commit("LF")
        self.file("math.py", "first\r\nmiddle\nlast\r\n")
        self.git("add", "math.py")
        self.git("update-index", "--chmod=+x", "util.py")
        changed, executable = scan(self.checkout(), scope="staged", detail=True)["model"]["diff"]
        self.assertEqual(changed["crlf"], [[], [1, 3]])
        self.assertEqual(executable["mode"], "100644 → 100755")

    def test_summary_counts_match_non_utf8_and_gitlink_changes(self):
        (self.repo / "math.py").write_bytes(b"\xff\n")
        self.git("add", "math.py")
        tip = self.git("rev-parse", "HEAD").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", "160000," + tip + ",nested")
        row = self.checkout()
        summary = scan(row)
        detail = scan(row, detail=True)
        self.assertEqual(summary["added"], 2)
        for key in ("count", "added", "removed"):
            self.assertEqual(detail[key], summary[key])
        link = next(f for f in detail["model"]["diff"] if f["path"] == "nested")
        self.assertIn("Subproject commit " + tip, scan(row, page=(link["version"], 0))["text"])

    def test_parent_reports_nested_edits_new_commits_and_removal_without_child_source(self):
        folder = self.repo / "child"
        storage = self.store / "modules" / "child"
        storage.parent.mkdir()
        self.git("init", "-q", "--template=", "--separate-git-dir", str(storage), "child")

        def child(*args):
            return self.git("-C", "child", *args)

        child("config", "core.worktree", os.path.relpath(folder, storage))
        self.file("child/inside", "initial\n")
        child("add", "inside")
        child("commit", "-qm", "First")
        first = child("rev-parse", "HEAD").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", "160000," + first + ",child")
        self.git("commit", "-qm", "Track submodule")
        row = self.checkout()
        self.assertEqual(scan(row, detail=True)["state"], "clean")
        self.file("child/inside", "child source stays separate\n")
        dirty = scan(row, detail=True)
        self.assertEqual(dirty["count"], 1)
        self.assertFalse(dirty["skipped"])
        self.assertIn("Uncommitted", dirty["model"]["diff"][0]["note"])
        self.assertNotIn("child source", repr(dirty))
        child("commit", "-qam", "Next")
        second = child("rev-parse", "HEAD").decode().strip()
        for scope in ("saved", "unstaged"):
            item, = scan(row, detail=True, scope=scope)["model"]["diff"]
            self.assertEqual(item["gitlink"], [first, second])
        self.assertEqual(scan(row, detail=True, scope="staged")["state"], "clean")
        # Git for Windows marks this pointer hidden. Open the existing fixture in place.
        with (folder / ".git").open("r+b") as pointer:
            pointer.write(b"gitdir: ../.git\n")
            pointer.truncate()
        blocked = scan(row, detail=True)
        self.assertEqual(blocked["blocked"], 1)
        self.assertTrue(blocked["model"]["diff"][0]["blocked"])
        folder.rename(self.home.parent / "removed")
        self.assertEqual(scan(row)["removed"], 1)
        self.assertEqual(scan(row, detail=True)["model"]["diff"][0]["kind"], "D")

    def test_all_paths_survive_count_and_size_limits_and_mixed_staging(self):
        row = self.checkout()
        original = (self.repo / "math.py").read_bytes()
        self.file("math.py", "staged only\n")
        self.git("add", "math.py")
        (self.repo / "math.py").write_bytes(original)
        self.file("util.py", "saved only\n")
        for index in range(150):
            self.file(f"draft-{index:03}.py", "one\n")
        large = "a" * 4_000_001
        self.file("large", large)
        expected = {s[3:].decode() for s in self.git("status", "--porcelain", "-z", "-uall").split(b"\0") if s}
        self.assertEqual(len(expected), 153)
        path = self.store / "index"
        original_index = path.read_bytes()
        initial = path.stat()
        summary = scan(row)
        detail = scan(row, detail=True)
        files = materialize(detail["model"])
        self.assertEqual(set(files), expected)
        for result in (summary, detail):
            self.assertEqual(result["count"], 153)
            self.assertEqual(result["untracked"], 151)
            self.assertEqual(result["staged"], 1)
            self.assertFalse(result["indexOnly"])
            self.assertFalse(result["skipped"])
        self.assertEqual(files["large"], ([], [large]))
        self.assertEqual(files["math.py"][1], ["staged only"])
        self.assertEqual(files["util.py"][1], ["saved only"])
        self.assertEqual(files["draft-149.py"], ([], ["one"]))
        self.assertEqual(summary["added"], detail["added"])
        self.assertEqual(summary["removed"], detail["removed"])
        staged = next(f for f in detail["model"]["diff"] if f["path"] == "math.py")
        self.assertEqual(staged["target"], "Index")
        self.assertEqual(path.read_bytes(), original_index)
        self.assertTrue(os.path.samestat(initial, path.stat()))
        self.assertEqual(initial.st_mtime_ns, path.stat().st_mtime_ns)

    def test_staged_deletion_with_an_untracked_replacement_keeps_both_versions(self):
        row = self.checkout()
        original = (self.repo / "math.py").read_text().splitlines()
        self.git("rm", "-q", "--cached", "math.py")
        self.file("math.py", "new after removal\n")
        for scope in ("saved", "unstaged", "staged"):
            with self.subTest(scope=scope):
                result = scan(row, scope=scope, detail=True)
                old, new = materialize(result["model"])["math.py"]
                self.assertEqual(old, [] if scope == "unstaged" else original)
                self.assertEqual(new, [] if scope == "staged" else ["new after removal"])
                self.assertEqual(result["untracked"], int(scope == "unstaged"))
        self.assertEqual(scan(row)["untracked"], 0)

    def test_recreated_file_pages_compare_against_the_original_blob(self):
        row = self.checkout()
        self.git("rm", "-q", "math.py")
        self.file("math.py", "changed\n" * 200001 + "final replacement\n")
        index = (self.store / "index").read_bytes()
        result = scan(row, detail=True)
        self.assertEqual(result["added"], 200002)
        self.assertEqual(result["added"], scan(row)["added"])
        item, = result["model"]["diff"]
        self.assertEqual(item["kind"], "M")
        first = scan(row, page=(item["version"], 0))
        self.assertIn("-def compute", first["text"])
        last = scan(row, page=(item["version"], first["pages"]-1))
        self.assertIn("+final replacement", last["text"])
        self.assertEqual(index, (self.store / "index").read_bytes())

    def test_review_detects_a_restage_even_when_saved_text_does_not_change(self):
        row = self.checkout()
        self.file("math.py", "staged one\n")
        self.git("add", "math.py")
        self.file("math.py", "same saved version\n")
        first = scan(row, detail=True)
        self.file("math.py", "staged two\n")
        self.git("add", "math.py")
        self.file("math.py", "same saved version\n")
        second = scan(row, detail=True, known=first["version"])
        self.assertNotEqual(first["version"], second["version"])
        self.assertNotEqual(first["model"]["diff"][0]["version"], second["model"]["diff"][0]["version"])

    def test_unverified_ignores_never_report_a_clean_or_complete_review(self):
        self.file("local.txt", "hidden")
        row = self.checkout()
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL="untrusted"):
            for detail in (False, True):
                result = scan(row, detail=detail)
                self.assertEqual(result["state"], "unavailable")
                self.assertIn("ignore", result["reason"])
                self.assertNotIn("local.txt", repr(result))
                self.assertNotIn("hidden", repr(result))

    def test_standard_user_ignore_file_keeps_other_new_files_visible(self):
        rules = self.home.parent / "git" / "ignore"
        rules.parent.mkdir()
        rules.write_text("private.*\n", encoding="utf8")
        self.file("private.txt", "sensitive")
        self.file("visible.txt", "review me\n")
        row = self.checkout()
        self.assertEqual(scan(row)["count"], 1)
        result = scan(row, detail=True)
        self.assertFalse(result["skipped"])
        self.assertEqual(materialize(result["model"]), {"visible.txt": ([], ["review me"])})
        self.assertNotIn("private", repr(result))

    def test_exact_inline_limit_can_still_verify_the_index_and_read_next_file(self):
        original = (self.repo / "math.py").read_bytes()
        self.file("math.py", "staged version\n")
        self.git("add", "math.py")
        (self.repo / "math.py").write_bytes(original)
        self.file("a.txt", "x\n" * 199999 + "tail")
        self.file("b.txt", "after the limit\n")
        row = self.checkout()
        detail = scan(row, detail=True)
        files = {f["path"]: f for f in detail["model"]["diff"]}
        self.assertEqual(set(files), {"a.txt", "b.txt", "math.py"})
        self.assertEqual(detail["added"], scan(row)["added"])
        self.assertEqual(files["a.txt"]["edits"][0][3][-1], "tail")
        for path, text in [("b.txt", "after the limit"), ("math.py", "+staged version")]:
            page = scan(row, page=(files[path]["version"], 0))
            self.assertIn(text, page["text"])

    def test_large_new_file_preserves_all_text_and_leaves_room_for_other_files(self):
        text = "é" * 65535 + "🐻" + "\n" * 200001 + "final line"
        self.file("big.txt", text)
        self.file("small.txt", "still here\n")
        row = self.checkout()
        view = scan(row, detail=True)
        self.assertEqual(view["added"], 200003)
        self.assertEqual(scan(row)["added"], view["added"])
        self.assertEqual(materialize(view["model"])["small.txt"], ([], ["still here"]))
        item = next(f for f in view["model"]["diff"] if f["path"] == "big.txt")
        self.assertEqual(item["view"], "text")
        self.assertEqual(item["noNewline"], [False, True])
        first = scan(row, page=(item["version"], 0))
        pages = [first["text"]]
        for index in range(1, first["pages"]):
            pages.append(scan(row, page=(item["version"], index))["text"])
        self.assertEqual("".join(pages), text)

    def test_large_patches_in_worktrees_and_commits_include_the_last_change(self):
        self.file("math.py", "start\n" + "line\n" * 200001 + "last change\n")
        self.git("add", "math.py")
        row = self.checkout()
        self.commit("Large change")
        ref, _, _ = reference(Checkout.locate(self.repo), "HEAD", None)
        self.file("math.py", "live change\n")
        for get, expected in ((lambda **kw: pinned(ref, {}, **kw), "+last change"),
                              (lambda **kw: scan(row, detail=True, **kw), "+live change")):
            with self.subTest(expected=expected):
                item, = get()["model"]["diff"]
                first = get(page=(item["version"], 0))
                self.assertGreater(first["pages"], 1)
                self.assertEqual(first["view"], "patch")
                last = get(page=(item["version"], first["pages"]-1))
                self.assertIn(expected, last["text"])

    def test_large_base_keeps_changed_lines_and_ordinary_files_visible(self):
        self.file("base.txt", ("a" * 100 + "\n") * 80000 + "old\n")
        self.commit("Large unchanged context")
        self.file("base.txt", ("a" * 100 + "\n") * 80000 + "new\n")
        self.file("math.py", "regular change\n")
        row = self.checkout()
        result = scan(row, detail=True)
        large, normal = result["model"]["diff"]
        self.assertIn("edits", normal)
        self.assertEqual(large["view"], "patch")
        self.assertIn("-old\n+new", scan(row, page=(large["version"], 0))["text"])

    def test_live_and_pinned_byte_pages_only_read_the_identified_version(self):
        binary = self.repo / "binary"
        binary.write_bytes(b"\0" + b"a" * 8300 + b"\xfe")
        self.commit("Old bytes")
        binary.write_bytes(b"\0" + b"a" * 8300 + b"\xff")
        self.commit("New bytes")
        binary.write_bytes(b"\0" + b"a" * 8300 + b"\x01")
        with running(Dashboard(roots=[self.repo])) as app:
            tree, = app.list_trees()
            worktree = "worktrees/" + tree["id"]
            item = app.stories.add(Checkout.locate(self.repo), title="Pinned", commit="HEAD")
            for url, before, after in [(worktree, "ff", "01"), ("stories/" + item["id"], "fe", "ff")]:
                with self.subTest(url=url):
                    file, = fetch(app, url + "/view")[1]["model"]["diff"]
                    self.assertEqual(file["view"], "bytes")
                    headers = {"X-PeekCub-Version": file["version"]}
                    self.assertEqual(fetch(app, url + "/page/0", token="wrong", **headers)[0], 403)
                    self.assertEqual(fetch(app, url + "/page/0", **{"X-PeekCub-Version": "binary"})[0], 400)
                    self.assertEqual(fetch(app, url + "/page/0", **headers)[1]["nextChange"], 2)
                    body = fetch(app, url + "/page/2", **headers)[1]
                    self.assertTrue(body["before"].endswith(before))
                    self.assertTrue(body["after"].endswith(after))
            old, = fetch(app, worktree + "/view")[1]["model"]["diff"]
            binary.write_bytes(b"\0" + b"a" * 8300 + b"\x02")
            stale = fetch(app, worktree + "/page/2", **{"X-PeekCub-Version": old["version"]})[1]
            self.assertIn("reason", stale)
            self.assertNotIn("after", stale)

    def test_new_binary_and_invalid_utf8_changes_clear_a_review(self):
        with Dashboard(roots=[self.repo]) as app:
            item = app.stories.add(Checkout.locate(self.repo), title="Bytes")["id"]
            for content in (b"\0abc", b"\xffabc"):
                with self.subTest(content=content):
                    (self.repo / "data").write_bytes(content)
                    first = app.story_reader.view(item, force=True)
                    app.edit_stories(dict(action="review", id=item, value=first["version"]))
                    (self.repo / "data").write_bytes(content[:-1] + b"d")
                    later = app.story_summaries.read(item, force=True)
                    self.assertFalse(later["reviewed"])
                    with self.assertRaises(ReviewError):
                        app.edit_stories(dict(action="review", id=item, value=first["version"]))
                    file, = app.story_reader.view(item, force=True)["model"]["diff"]
                    page = app.page("stories", item, "saved", (file["version"], 0))
                    self.assertEqual(bytes.fromhex(page["after"]), content[:-1] + b"d")

    def test_unsafe_new_file_is_named_but_never_read_or_marked_complete(self):
        outside = self.home.parent / "external"
        outside.write_bytes(b"keep this private")
        os.link(outside, self.repo / "linked")
        self.file("other", "reviewable\n")
        with running(Dashboard(roots=[self.repo])) as app:
            item = app.stories.add(Checkout.locate(self.repo), title="Safety")["id"]
            result = app.story_reader.view(item)
            self.assertEqual(result["count"], 2)
            self.assertEqual(result["blocked"], 1)
            self.assertNotIn("keep this private", repr(result))
            linked, other = result["model"]["diff"]
            self.assertTrue(linked["blocked"])
            self.assertEqual(linked["path"], "linked")
            self.assertEqual(other["edits"][0][-1], ["reviewable"])
            self.assertEqual(post(app, dict(action="review", id=item, value=result["version"]))[0], 400)
            self.assertIsNone(app.stories.get(item)[1])

    def test_browser_can_reach_the_last_page_and_review_index_only_edits(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Optional browser check needs Playwright")
        chrome = shutil.which("chromium") or shutil.which("google-chrome")
        if not chrome:
            self.skipTest("Chromium unavailable")
        original = (self.repo / "math.py").read_bytes()
        self.file("math.py", "staged only\n")
        self.git("add", "math.py")
        (self.repo / "math.py").write_bytes(original)
        self.file("big.txt", "one\n" * 200001 + "last page")
        (self.repo / "data.bin").write_bytes(b"\0" * 4096 + b"last bytes")
        with running(Dashboard(roots=[self.repo])) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chrome)
            try:
                page = browser.new_page()
                page.set_default_timeout(10000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(app.origin + "/#" + app.token)
                page.locator(".addToStory").click()
                page.locator("#storyName").fill("Complete review")
                page.locator("#saveSlice").click()
                page.locator(".sliceOpen").click()
                expect(page.locator(".fileItem")).to_have_count(3)
                page.locator('.fileItem[aria-label="big.txt"]').click()
                number = page.get_by_label("Page number")
                number.fill(number.get_attribute("max"))
                number.press("Enter")
                expect(page.locator(".pageBody")).to_contain_text("last page")
                page.locator('.fileItem[aria-label="data.bin"]').click()
                page.get_by_role("button", name="Next difference").click()
                expect(page.locator(".byteText")).to_have_text("last bytes")
                page.locator('.fileItem[aria-label="math.py"]').click()
                expect(page.locator("#meta")).to_contain_text("Index")
                expect(page.locator(".reader")).to_contain_text("staged only")
                page.locator("#compare").select_option("staged")
                expect(page.locator(".fileItem")).to_have_count(1)
                expect(page.locator("#reviewSlice")).to_be_disabled()
                page.locator("#compare").select_option("unstaged")
                expect(page.locator(".fileItem")).to_have_count(3)
                expect(page.locator("#reviewSlice")).to_be_disabled()
                page.locator("#compare").select_option("saved")
                expect(page.locator("#reviewSlice")).to_be_enabled()
                self.assertEqual(errors, [])
            finally:
                browser.close()
