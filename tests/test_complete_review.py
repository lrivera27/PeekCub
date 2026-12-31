"""Compare the review inventory and individual changes with real Git snapshots."""
from contextlib import closing
from typing import Callable
import os
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import fetch, materialize, running
from test_stories import post
from dashboard import Dashboard
from file_content import Page, read_page
from live_git import Checkout, LiveRepo, Memo, pinned, scan
from local_git import ReviewError
from snapshot import Change
from stories import Registration, reference
from worktrees import Record


class CompleteReviewTests(DashboardCase):
    def test_a_patch_page_verifies_content_without_decoding_the_hunks_twice(self) -> None:
        # Arrange
        memo: Memo = {}
        rows = "unchanged\n" * 500
        self.file("rows.csv", "old\n" + rows + "end\n")
        self.commit("Long base")
        self.file("rows.csv", "new\n" + rows + "last\n")
        record = self.checkout()
        with patch("local_git.MAX_LINES", 50):
            item, = scan(record, detail=True, memo=memo)["model"]["diff"]
            page = item["version"], 0
            expected = scan(record, page=page)
            sut = scan

            # Act
            with patch("snapshot.parse_text", side_effect=AssertionError("Repeated hunk decoding")):
                result = sut(record, memo=memo, page=page)

            # Assert
            self.assertEqual(item["view"], "patch")
            self.assertEqual(result, expected)
            self.assertIn("+last", result["text"])
            self.file("rows.csv", "new\n" + rows + "next\n")
            with self.assertRaisesRegex(ReviewError, "File changed"):
                sut(record, memo=memo, page=page)

    def test_a_patch_page_keeps_the_missing_newline_in_its_file_version(self) -> None:
        # Arrange
        memo: Memo = {}
        rows = "unchanged\n" * 500
        self.file("rows.csv", rows + "end\n")
        self.commit("Long base with a final newline")
        self.file("rows.csv", rows + "last")
        record = self.checkout()
        with patch("local_git.MAX_LINES", 50):
            item, = scan(record, detail=True, memo=memo)["model"]["diff"]
            page = item["version"], 0
            expected = scan(record, page=page)
            sut = scan

            # Act
            with patch.object(LiveRepo, "guard_paths", side_effect=AssertionError("Repeated inventory")):
                result = sut(record, memo=memo, page=page)

            # Assert
            self.assertEqual(item["noNewline"], [False, True])
            self.assertEqual(result, expected)
            self.assertIn("No newline at end of file", result["text"])

    def test_a_save_between_version_validation_and_page_publication_is_rejected(self) -> None:
        # Arrange
        memo: Memo = {}
        self.file("math.py", "first version\n" * 15)
        record = self.checkout()

        def read_then_save(repo: LiveRepo, change: Change, number: int, base: str | None, *,
                           staged: bool, end: str | None) -> Page:
            result = read_page(repo, change, number, base, staged=staged, end=end)
            self.file("math.py", "next version\n" * 15)
            return result

        with patch("local_git.MAX_LINES", 10):
            item, = scan(record, detail=True, memo=memo)["model"]["diff"]
            sut = scan

            # Act
            with patch("live_git.read_page", read_then_save), self.assertRaises(ReviewError) as failure:
                sut(record, memo=memo, page=(item["version"], 0))

            # Assert
            self.assertIn("File changed", str(failure.exception))

    def test_paged_staged_addition_reads_only_the_requested_git_patch(self) -> None:
        # Arrange
        self.file("added.py", "original\n" * 32)
        self.git("add", "added.py")
        self.file("added.py", "saved\n" * 32)
        with Dashboard(roots=[self.repo]) as app, patch("local_git.MAX_LINES", 10):
            key = app.list_trees()[0]["id"]
            first = app.current(key, True)
            assert first is not None
            added, = first["model"]["diff"]
            page = added["version"], 0
            expected = scan(self.checkout(), page=page)
            sut = app.page

            # Act
            with patch.object(LiveRepo, "guard_paths", side_effect=AssertionError("Repeated inventory")):
                result = sut("worktrees", key, "saved", page)

            # Assert
            self.assertEqual(result, expected)
            self.assertIn("+saved", expected["text"])
            self.assertNotIn("+original", expected["text"])

    def test_paged_new_file_requires_current_contents_and_ignore_rules(self) -> None:
        # Arrange
        memo: Memo = {}
        self.file("new[1].txt", "original\n" * 15)
        record = self.checkout()
        with patch("local_git.MAX_LINES", 10):
            item, = scan(record, detail=True, memo=memo)["model"]["diff"]
            page = item["version"], 0
            sut = scan

            # Act
            with (patch.object(LiveRepo, "guard_paths", side_effect=AssertionError("Repeated inventory")),
                  patch("live_git.new_file", side_effect=AssertionError("Repeated file read"))):
                result = sut(record, memo=memo, page=page)

            # Assert
            self.assertEqual(result["text"], "original\n" * 15)
            self.file("new[1].txt", "modified\n" * 15)
            with self.assertRaisesRegex(ReviewError, "File changed"):
                sut(record, memo=memo, page=page)
            self.file("new[1].txt", "original\n" * 15)
            self.file(".gitignore", "new*.txt\n")
            with self.assertRaisesRegex(ReviewError, "File changed"):
                sut(record, memo=memo, page=page)

    def test_a_byte_page_checks_the_entire_new_file_even_for_changes_on_another_page(self) -> None:
        # Arrange
        memo: Memo = {}
        file = self.repo / "image.bin"
        file.write_bytes(b"\0" * 8192)
        record = self.checkout()
        item, = scan(record, detail=True, memo=memo)["model"]["diff"]
        page = item["version"], 0
        sut = scan

        # Act
        with patch("live_git.new_file", side_effect=AssertionError("Repeated file read")):
            result = sut(record, memo=memo, page=page)

        # Assert
        self.assertEqual(result["after"], "00" * 4096)
        file.write_bytes(b"\0" * 8191 + b"1")
        with self.assertRaisesRegex(ReviewError, "File changed"):
            sut(record, memo=memo, page=page)

    def test_only_line_endings_and_mode_changes_are_identifiable(self) -> None:
        # Arrange
        self.git("config", "core.autocrlf", "false")
        self.file("math.py", "first\nmiddle\nlast\n")
        self.commit("LF")
        self.file("math.py", "first\r\nmiddle\nlast\r\n")
        self.git("add", "math.py")
        self.git("update-index", "--chmod=+x", "util.py")
        sut = scan

        # Act
        changed, executable = sut(self.checkout(), scope="staged", detail=True)["model"]["diff"]

        # Assert
        self.assertEqual(changed["crlf"], [[], [1, 3]])
        self.assertEqual(executable["mode"], "100644 → 100755")

    def test_summary_counts_match_non_utf8_and_gitlink_changes(self) -> None:
        # Arrange
        (self.repo / "math.py").write_bytes(b"\xff\n")
        self.git("add", "math.py")
        tip = self.git("rev-parse", "HEAD").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", "160000," + tip + ",nested")
        row = self.checkout()
        summary = scan(row)
        sut = scan

        # Act
        detail = sut(row, detail=True)

        # Assert
        self.assertEqual(summary["added"], 2)
        self.assertEqual(detail["count"], summary["count"])
        self.assertEqual(detail["added"], summary["added"])
        self.assertEqual(detail["removed"], summary["removed"])

        link = next(f for f in detail["model"]["diff"] if f["path"] == "nested")
        self.assertIn("Subproject commit " + tip, scan(row, page=(link["version"], 0))["text"])

    def test_parent_reports_nested_edits_new_commits_and_removal_without_child_source(self) -> None:
        # Arrange
        folder = self.repo / "child"
        storage = self.store / "modules" / "child"
        storage.parent.mkdir()
        self.git("init", "-q", "--template=", "--separate-git-dir", str(storage), "child")

        def child(*args: str) -> bytes:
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
        sut = scan

        # Act
        dirty = sut(row, detail=True)

        # Assert
        self.assertEqual(dirty["count"], 1)
        self.assertFalse(dirty["skipped"])
        self.assertIn("Uncommitted", dirty["model"]["diff"][0]["note"])
        self.assertNotIn("child source", repr(dirty))
        child("commit", "-qam", "Next")
        second = child("rev-parse", "HEAD").decode().strip()
        self._assert_gitlink(row, first, second)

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

    def test_all_paths_survive_count_and_size_limits_and_mixed_staging(self) -> None:
        # Arrange
        row = self.checkout()
        original = (self.repo / "math.py").read_bytes()
        self.file("math.py", "staged only\n")
        self.git("add", "math.py")
        (self.repo / "math.py").write_bytes(original)
        self.file("util.py", "saved only\n")
        self._write_drafts()

        large = "a" * 4_000_001
        self.file("large", large)
        expected = {s[3:].decode() for s in self.git("status", "--porcelain", "-z", "-uall").split(b"\0") if s}
        self.assertEqual(len(expected), 153)
        path = self.store / "index"
        original_index = path.read_bytes()
        initial = path.stat()
        summary = scan(row)
        sut = scan

        # Act
        detail = sut(row, detail=True)

        # Assert
        files = materialize(detail["model"])
        self.assertEqual(set(files), expected)
        self._assert_inventory(summary, detail)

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

    def test_staged_deletion_with_an_untracked_replacement_keeps_both_versions(self) -> None:
        # Arrange
        row = self.checkout()
        original = (self.repo / "math.py").read_text(encoding="utf-8").splitlines()
        self.git("rm", "-q", "--cached", "math.py")
        self.file("math.py", "new after removal\n")
        sut = scan

        # Act
        saved = sut(row, scope="saved", detail=True)

        # Assert
        self._assert_versions(saved, original, ["new after removal"], 0)
        self._assert_versions(scan(row, scope="unstaged", detail=True), [], ["new after removal"], 1)
        self._assert_versions(scan(row, scope="staged", detail=True), original, [], 0)
        self.assertEqual(scan(row)["untracked"], 0)

    def test_recreated_file_pages_compare_against_the_original_blob(self) -> None:
        # Arrange
        row = self.checkout()
        self.git("rm", "-q", "math.py")
        self.file("math.py", "changed\n" * 200001 + "final replacement\n")
        index = (self.store / "index").read_bytes()
        sut = scan

        # Act
        result = sut(row, detail=True)

        # Assert
        self.assertEqual(result["added"], 200002)
        self.assertEqual(result["added"], scan(row)["added"])
        item, = result["model"]["diff"]
        self.assertEqual(item["kind"], "M")
        first = scan(row, page=(item["version"], 0))
        self.assertIn("-def compute", first["text"])
        last = scan(row, page=(item["version"], first["pages"]-1))
        self.assertIn("+final replacement", last["text"])
        self.assertEqual(index, (self.store / "index").read_bytes())

    def test_review_detects_a_restage_even_when_saved_text_does_not_change(self) -> None:
        # Arrange
        row = self.checkout()
        self.file("math.py", "staged one\n")
        self.git("add", "math.py")
        self.file("math.py", "same saved version\n")
        first = scan(row, detail=True)
        self.file("math.py", "staged two\n")
        self.git("add", "math.py")
        self.file("math.py", "same saved version\n")
        sut = scan

        # Act
        second = sut(row, detail=True, known=first["version"])

        # Assert
        self.assertNotEqual(first["version"], second["version"])
        self.assertNotEqual(first["model"]["diff"][0]["version"], second["model"]["diff"][0]["version"])

    def test_unverified_ignores_never_report_a_clean_or_complete_review(self) -> None:
        # Arrange
        self.file("local.txt", "hidden")
        row = self.checkout()
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL="untrusted"):
            sut = scan

            # Act
            summary = sut(row)

            # Assert
            self._assert_unverified(summary)
            self._assert_unverified(scan(row, detail=True))

    def test_standard_user_ignore_file_keeps_other_new_files_visible(self) -> None:
        # Arrange
        rules = self.home.parent / "git" / "ignore"
        rules.parent.mkdir()
        rules.write_text("private.*\n", encoding="utf8")
        self.file("private.txt", "sensitive")
        self.file("visible.txt", "review me\n")
        row = self.checkout()
        self.assertEqual(scan(row)["count"], 1)
        sut = scan

        # Act
        result = sut(row, detail=True)

        # Assert
        self.assertFalse(result["skipped"])
        self.assertEqual(materialize(result["model"]), {"visible.txt": ([], ["review me"])})
        self.assertNotIn("private", repr(result))

    def test_exact_inline_limit_can_still_verify_the_index_and_read_next_file(self) -> None:
        # Arrange
        original = (self.repo / "math.py").read_bytes()
        self.file("math.py", "staged version\n")
        self.git("add", "math.py")
        (self.repo / "math.py").write_bytes(original)
        self.file("a.txt", "x\n" * 199999 + "tail")
        self.file("b.txt", "after the limit\n")
        row = self.checkout()
        sut = scan

        # Act
        detail = sut(row, detail=True)

        # Assert
        files = {f["path"]: f for f in detail["model"]["diff"]}
        self.assertEqual(set(files), {"a.txt", "b.txt", "math.py"})
        self.assertEqual(detail["added"], scan(row)["added"])
        self.assertEqual(files["a.txt"]["edits"][0][3][-1], "tail")
        self.assertIn("after the limit", scan(row, page=(files["b.txt"]["version"], 0))["text"])
        self.assertIn("+staged version", scan(row, page=(files["math.py"]["version"], 0))["text"])

    def test_large_new_file_preserves_all_text_and_leaves_room_for_other_files(self) -> None:
        # Arrange
        text = "é" * 65535 + "🐻" + "\n" * 200001 + "final line"
        self.file("big.txt", text)
        self.file("small.txt", "still here\n")
        row = self.checkout()
        sut = scan

        # Act
        view = sut(row, detail=True)

        # Assert
        self.assertEqual(view["added"], 200003)
        self.assertEqual(scan(row)["added"], view["added"])
        self.assertEqual(materialize(view["model"])["small.txt"], ([], ["still here"]))
        item = next(f for f in view["model"]["diff"] if f["path"] == "big.txt")
        self.assertEqual(item["view"], "text")
        self.assertEqual(item["noNewline"], [False, True])
        first = scan(row, page=(item["version"], 0))
        pages = [first["text"], *(scan(row, page=(item["version"], index))["text"]
                                   for index in range(1, first["pages"]))]

        self.assertEqual("".join(pages), text)

    def test_large_patches_in_worktrees_and_commits_include_the_last_change(self) -> None:
        # Arrange
        self.file("math.py", "start\n" + "line\n" * 200001 + "last change\n")
        self.git("add", "math.py")
        row = self.checkout()
        self.commit("Large change")
        ref, _, _ = reference(Checkout.locate(self.repo), "HEAD", None)
        self.file("math.py", "live change\n")
        sut = pinned

        # Act
        commit = sut(ref, {})

        # Assert
        self._assert_last_patch(commit, lambda page: pinned(ref, {}, page=page), "+last change")
        live = scan(row, detail=True)
        self._assert_last_patch(live, lambda page: scan(row, detail=True, page=page), "+live change")

    def test_large_base_keeps_changed_lines_and_ordinary_files_visible(self) -> None:
        # Arrange
        self.file("base.txt", ("a" * 100 + "\n") * 80000 + "old\n")
        self.commit("Large unchanged context")
        self.file("base.txt", ("a" * 100 + "\n") * 80000 + "new\n")
        self.file("math.py", "regular change\n")
        row = self.checkout()
        sut = scan

        # Act
        result = sut(row, detail=True)

        # Assert
        large, normal = result["model"]["diff"]
        self.assertIn("edits", normal)
        self.assertEqual(large["view"], "patch")
        self.assertIn("-old\n+new", scan(row, page=(large["version"], 0))["text"])

    def test_live_and_pinned_byte_pages_only_read_the_identified_version(self) -> None:
        # Arrange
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
            self._assert_byte_pages(app, worktree, item)

            old, = fetch(app, worktree + "/view")[1]["model"]["diff"]
            binary.write_bytes(b"\0" + b"a" * 8300 + b"\x02")
            sut = fetch

            # Act
            stale = sut(app, worktree + "/page/2", **{"X-PeekCub-Version": old["version"]})[1]

            # Assert
            self.assertIn("reason", stale)
            self.assertNotIn("after", stale)

    def test_new_binary_and_invalid_utf8_changes_clear_a_review(self) -> None:
        # Arrange
        with Dashboard(roots=[self.repo]) as app:
            item = app.stories.add(Checkout.locate(self.repo), title="Bytes")["id"]

            inputs = (b"\0abc", b"\xffabc")
            sut = self._changed_pages

            # Act
            pages = sut(app, item, inputs)

            # Assert
            self.assertEqual(pages, [content[:-1] + b"d" for content in inputs])

    def test_unsafe_new_file_is_named_but_never_read_or_marked_complete(self) -> None:
        # Arrange
        outside = self.home.parent / "external"
        outside.write_bytes(b"keep this private")
        os.link(outside, self.repo / "linked")
        self.file("other", "reviewable\n")
        with running(Dashboard(roots=[self.repo])) as app:
            item = app.stories.add(Checkout.locate(self.repo), title="Safety")["id"]
            sut = app.story_reader.view

            # Act
            result = sut(item)

            # Assert
            self.assertEqual(result["count"], 2)
            self.assertEqual(result["blocked"], 1)
            self.assertNotIn("keep this private", repr(result))
            linked, other = result["model"]["diff"]
            self.assertTrue(linked["blocked"])
            self.assertEqual(linked["path"], "linked")
            self.assertEqual(other["edits"][0][-1], ["reviewable"])
            self.assertEqual(post(app, dict(action="review", id=item, value=result["version"]))[0], 400)
            self.assertIsNone(app.stories.get(item)[1])

    def test_browser_can_reach_the_last_page_and_review_index_only_edits(self) -> None:
        # Arrange
        expect, sync_playwright, chrome = self.browser_tools()
        original = (self.repo / "math.py").read_bytes()
        self.file("math.py", "staged only\n")
        self.git("add", "math.py")
        (self.repo / "math.py").write_bytes(original)
        self.file("big.txt", "one\n" * 200001 + "last page")
        (self.repo / "data.bin").write_bytes(b"\0" * 4096 + b"last bytes")
        with running(Dashboard(roots=[self.repo])) as app, sync_playwright() as pw:
            with closing(pw.chromium.launch(executable_path=chrome)) as browser:
                page = browser.new_page()
                page.set_default_timeout(10000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(app.origin + "/#" + app.token)
                page.locator(".addToStory").click()
                page.locator("#storyName").fill("Complete review")
                page.locator("#saveSlice").click()
                sut = page.locator(".sliceOpen").click

                # Act
                sut()

                # Assert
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

    def _assert_gitlink(self, row: Record, first: str, second: str) -> None:
        for scope in ("saved", "unstaged"):
            item, = scan(row, detail=True, scope=scope)["model"]["diff"]
            self.assertEqual(item["gitlink"], [first, second])

    def _write_drafts(self) -> None:
        for index in range(150):
            self.file(f"draft-{index:03}.py", "one\n")

    def _assert_inventory(self, summary: dict[str, object], detail: dict[str, object]) -> None:
        for result in (summary, detail):
            self.assertEqual(result["count"], 153)
            self.assertEqual(result["untracked"], 151)
            self.assertEqual(result["staged"], 1)
            self.assertFalse(result["indexOnly"])
            self.assertFalse(result["skipped"])

    def _assert_versions(self, result: dict[str, object], before: list[str], after: list[str], untracked: int) -> None:
        old, new = materialize(result["model"])["math.py"]
        self.assertEqual(old, before)
        self.assertEqual(new, after)
        self.assertEqual(result["untracked"], untracked)

    def _assert_unverified(self, result: dict[str, object]) -> None:
        self.assertEqual(result["state"], "unavailable")
        self.assertIn("ignore", result["reason"])
        self.assertNotIn("local.txt", repr(result))
        self.assertNotIn("hidden", repr(result))

    def _assert_last_patch(self, result: dict[str, object], read: Callable[[tuple[str, int]], dict[str, object]],
                           expected: str) -> None:
        with self.subTest(expected=expected):
            item, = result["model"]["diff"]
            first = read((item["version"], 0))
            self.assertGreater(first["pages"], 1)
            self.assertEqual(first["view"], "patch")
            last = read((item["version"], first["pages"] - 1))
            self.assertIn(expected, last["text"])

    def _assert_byte_pages(self, app: Dashboard, worktree: str, item: Registration) -> None:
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

    def _changed_pages(self, app: Dashboard, item: str, inputs: tuple[bytes, ...]) -> list[bytes]:
        return [self._change_reviewed_bytes(app, item, content) for content in inputs]

    def _change_reviewed_bytes(self, app: Dashboard, item: str, content: bytes) -> bytes:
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
        return bytes.fromhex(page["after"])
