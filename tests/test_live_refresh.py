"""Exercise the live save protocol against fresh comparisons in real checkouts."""
from concurrent.futures import Future, ThreadPoolExecutor
import os
import shutil
import struct
from threading import Event
import unittest
from unittest.mock import Mock, patch

from test_dashboard import DashboardCase
from test_portable import Versions, fetch, materialize, running
from dashboard import Dashboard
from live_git import Checkout, scan, target
from local_git import ReviewError
from local_watch import modified_paths


class Notifications(unittest.TestCase):
    def test_sibling_replacement_must_be_complete_and_in_order(self) -> None:
        # Arrange
        def event(action: int, name: str) -> bytes:
            data = name.encode("utf-16-le")
            return struct.pack("<III", 0, action, len(data)) + data

        events = [event(1, "temp"), event(3, "temp"), event(2, "out"), event(4, "temp"), event(5, "out")]
        sut = modified_paths

        # Act
        paths = sut(*events)

        # Assert
        self.assertEqual(paths, {"out"})
        self.assertIsNone(modified_paths(*events[:-1]))
        self.assertIsNone(modified_paths(*events[:-1], event(5, "other")))
        self.assertIsNone(modified_paths(*events[1:]))
        nested = [event(1, "src/temp"), event(3, "src/temp"), event(3, "src"),
                  event(2, "src/out"), event(4, "src/temp"), event(5, "src/out"), event(3, "src")]
        self.assertEqual(modified_paths(*nested), {"src/out"})
        self.assertEqual(modified_paths(*nested, event(3, "other")), {"src/out", "other"})
        self.assertIsNone(modified_paths(*nested[:2], event(3, "other"), *nested[3:]))

    def test_only_complete_modification_batches_can_narrow_a_scan(self) -> None:
        # Arrange
        first = "src\\unit.py".encode("utf-16-le")
        second = "src\\☃.py".encode("utf-16-le")
        record = struct.pack("<III", 0, 3, len(second)) + second
        step = 12 + len(first) + 2
        batch = struct.pack("<III", step, 3, len(first)) + first + b"\0\0" + record
        sut = modified_paths

        # Act
        paths = sut(batch)

        # Assert
        self.assertEqual(paths, {"src/unit.py", "src/☃.py"})
        incomplete = (b"", batch[:-1], batch[:step], struct.pack("<III", 4, 3, 2) + b"A\0")
        self.assertTrue(all(modified_paths(data) is None for data in incomplete))

        self._assert_unsafe_actions(batch, step, first)

    def _assert_unsafe_actions(self, batch: bytes, step: int, first: bytes) -> None:
        for action in (1, 2, 4, 5, 99):
            with self.subTest(action=action):
                self.assertIsNone(modified_paths(batch[:step] + struct.pack("<III", 0, action, len(first)) + first))


class LiveRefresh(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.record = self.checkout()
        self.memo = {}
        self.file("math.py", "first version\n")
        self.file("util.py", "untouched edit\n")

    def view(self, previous: dict[str, object] | None = None, changes: set[str] | None = None, scope: str = "saved") -> dict[str, object]:
        return scan(self.record, detail=True, memo=self.memo, scope=scope,
                    known=previous and previous["version"], changes=changes)

    def complete(self, update: dict[str, object], previous: Versions) -> Versions:
        current = scan(self.record, detail=True, scope=update["scope"])
        self.assertEqual({k: v for k, v in update.items() if k != "model"},
                         {k: v for k, v in current.items() if k != "model"})
        self.assertEqual(update["model"]["labels"], current["model"]["labels"])
        files = previous.copy() if update["model"].get("partial") else {}
        files.update(materialize(update["model"], previous))
        self.assertEqual(files, materialize(current["model"]))
        return files

    def test_open_after_list_matches_a_cold_read_even_if_the_hint_missed_a_save(self) -> None:
        # Arrange
        actions = ("unchanged", "longer", "added", "binary", "reverted")
        sut = self._listed_comparisons

        # Act
        comparisons = sut(actions)

        # Assert
        self.assertEqual([warm for warm, _ in comparisons], [cold for _, cold in comparisons])

    def test_multiple_saves_match_full_reviews_without_resending_other_files(self) -> None:
        # Arrange
        self.file("new draft.py", "draft\n")
        first = self.view()
        files = materialize(first["model"])
        self.file("math.py", "first rewrite\n")
        self.file("new draft.py", "updated draft\nextra")
        paths = {"math.py", "new draft.py"}
        sut = self.view

        # Act
        update = sut(first, paths)

        # Assert
        self.assertTrue(update["model"]["partial"])
        self.assertEqual({f["path"] for f in update["model"]["diff"]}, paths)
        files = self.complete(update, files)
        self.file("math.py", "first rewrite\n")
        self.assertNotIn("model", self.view(update, {"math.py"}))
        self.file("util.py", "two lines\nfor utility\n")
        latest = self.view(update, {"util.py"})
        self.assertTrue(latest["model"]["partial"])
        file, = latest["model"]["diff"]
        self.assertTrue(file["reuseBase"])
        self.complete(latest, files)
        self._assert_source_not_retained()

        # A second tab missed the last update. It needs a complete comparison.
        self.assertEqual(self.view(first, {"util.py"}), scan(self.record, detail=True))

    def test_revert_and_new_path_rebuild_the_inventory(self) -> None:
        # Arrange
        first = self.view()
        files = materialize(first["model"])
        self.git("restore", "math.py")
        sut = self.view

        # Act
        after = sut(first, {"math.py"})

        # Assert
        self.assertNotIn("partial", after["model"])
        files = self.complete(after, files)
        self.assertEqual(set(files), {"util.py"})
        self.file("added.py", "added\n")
        last = self.view(after, {"added.py"})
        self.assertNotIn("partial", last["model"])
        self.complete(last, files)

    def test_index_and_head_movement_override_a_narrow_hint(self) -> None:
        # Arrange
        first = self.view()
        files = materialize(first["model"])
        self.git("add", "util.py")
        self.file("math.py", "same line count\n")
        sut = self.view

        # Act
        staged = sut(first, {"math.py"})

        # Assert
        self.assertNotIn("partial", staged["model"])
        self.assertEqual(staged["staged"], 1)
        files = self.complete(staged, files)
        self.git("commit", "-qm", "Staged edit")
        self.file("math.py", "another change\n")
        moved = self.view(staged, {"math.py"})
        self.assertNotIn("partial", moved["model"])
        self.complete(moved, files)

    def test_packed_branch_and_a_later_loose_ref(self) -> None:
        # Arrange
        self.git("pack-refs", "--all")
        first = self.view()
        self.file("math.py", "another version\n")
        sut = self.view

        # Act
        update = sut(first, {"math.py"})

        # Assert
        self.assertTrue(update["model"]["partial"])
        files = self.complete(update, materialize(first["model"]))
        self.git("commit", "--allow-empty", "-qm", "Advance HEAD")
        self.file("math.py", "after new commit\n")
        moved = self.view(update, {"math.py"})
        self.assertNotEqual(moved["head"], update["head"])
        self.assertNotIn("partial", moved["model"])
        self.complete(moved, files)

    def test_index_comparison_keeps_the_index_base(self) -> None:
        # Arrange
        self.git("add", "util.py")
        self.file("util.py", "also unstaged\n")
        first = self.view(scope="unstaged")
        self.file("math.py", "unstaged\n")
        sut = self.view

        # Act
        update = sut(first, {"math.py"}, "unstaged")

        # Assert
        self.assertTrue(update["model"]["partial"])
        self.complete(update, materialize(first["model"]))

    def test_saves_on_a_partially_staged_path_keep_the_right_base(self) -> None:
        # Arrange
        self.git("add", "math.py")
        sut = self._save_again

        # Act
        saved, saved_files = sut("saved")

        # Assert
        self.assertTrue(saved["model"]["partial"])
        self.complete(saved, saved_files)
        unstaged, unstaged_files = self._save_again("unstaged")
        self.assertTrue(unstaged["model"]["partial"])
        self.complete(unstaged, unstaged_files)

    def test_changed_ignore_rules_and_config_are_rechecked(self) -> None:
        # Arrange
        self.file("new.py", "draft\n")
        first = self.view()
        rules = self.home.parent / "git" / "ignore"
        rules.parent.mkdir()
        rules.write_bytes(b"new.py\n")
        self.file("new.py", "private text\n")
        sut = self.view

        # Act
        after = sut(first, {"new.py"})

        # Assert
        self.assertNotIn("new.py", repr(after))
        self.assertNotIn("private text", repr(after))
        self.complete(after, materialize(first["model"]))
        self.git("config", "filter.invalid.clean", "must-not-run")
        self.file("math.py", "change\n")
        with self.assertRaisesRegex(ReviewError, "filters"):
            self.view(after, {"math.py"})

    def test_a_tracked_save_does_not_keep_a_newly_ignored_file(self) -> None:
        # Arrange
        self.file("draft.py", "draft\n")
        first = self.view()
        rules = self.home.parent / "git" / "ignore"
        rules.parent.mkdir()
        rules.write_bytes(b"draft.py\n")
        self.file("math.py", "changed\n")
        sut = self.view

        # Act
        update = sut(first, {"math.py"})

        # Assert
        self.assertNotIn("draft.py", repr(update))
        self.complete(update, materialize(first["model"]))

    def test_replaced_file_is_checked_before_a_scoped_diff(self) -> None:
        # Arrange
        first = self.view()
        outside = self.home.parent / "outside"
        outside.write_bytes(b"private")
        (self.repo / "math.py").unlink()
        os.link(outside, self.repo / "math.py")
        with patch("live_git.LiveRepo.patch") as read:
            sut = self.view

            # Act
            with self.assertRaisesRegex(ReviewError, "linked"):
                sut(first, {"math.py"})

            # Assert
            read.assert_not_called()

    def test_expanding_past_the_line_limit_uses_normal_paging(self) -> None:
        # Arrange
        with patch("local_git.MAX_LINES", 100):
            first = self.view()
            self.file("math.py", "more\n" * 110)
            sut = self.view

            # Act
            large = sut(first, {"math.py"})

            # Assert
            self.assertNotIn("partial", large["model"])
            self.complete(large, materialize(first["model"]))

    def test_first_save_does_not_pay_for_bases_already_sent_at_the_line_limit(self) -> None:
        # Arrange
        repo, _, base = target(self.repo)
        # cat-file --batch has a header and separator for each base blob.
        lines = repo.patch(base).count(b"\n")
        lines += sum(self.git("show", "HEAD:" + name).count(b"\n") + 2 for name in ("math.py", "util.py"))

        with patch("local_git.MAX_LINES", lines):
            first = self.view()
            self.assertTrue(all("base" in f for f in first["model"]["diff"]))
            self.file("math.py", "next version\n")
            sut = self.view

            # Act
            update = sut(first, {"math.py"})

            # Assert
            self.assertTrue(update["model"]["partial"])
            self.complete(update, materialize(first["model"]))

    def test_saves_continue_while_a_periodic_check_verifies_an_intermediate_version(self) -> None:
        # Arrange
        with Dashboard(roots=[self.repo]) as app:
            key = app.list_trees()[0]["id"]
            first = app.current(key, True)
            watch = app.watches[key]
            pending = Future()
            directory = Mock()
            directory.changes.return_value = {"math.py"}
            with patch.object(watch, "handles", [directory]), patch.object(app.checks, "start", return_value=pending):
                watch.deadline = 0
                self.file("math.py", "intermediate version\n")
                sut = app.current

                # Act
                middle = sut(key, True, first["version"], partial=True)

                # Assert
                self.assertTrue(middle["model"]["partial"])
                self.file("math.py", "later version\n")
                latest = app.current(key, True, middle["version"], partial=True)
                self.assertTrue(latest["model"]["partial"])
                pending.set_result((middle["head"], middle["version"]))
                directory.changes.return_value = set()
                with patch("dashboard.scan", side_effect=AssertionError("Unexpected repeat scan")):
                    same = app.current(key, True, latest["version"], partial=True)
                self.assertEqual(same["version"], latest["version"])
                self.assertNotIn("model", same)

    def test_periodic_check_recovers_a_missed_save(self) -> None:
        # Arrange
        with Dashboard(roots=[self.repo]) as app:
            key = app.list_trees()[0]["id"]
            first = app.current(key, True)
            watch = app.watches[key]
            directory = Mock()
            directory.changes.return_value = set()
            with patch.object(watch, "handles", [directory]):
                watch.deadline = 0
                self.file("util.py", "missed edit\n")
                app.current(key, True, first["version"], partial=True)
                app.checks.running.result(timeout=8)
                sut = app.current

                # Act
                updated = sut(key, True, first["version"], partial=True)

                # Assert
                self.assertNotIn("partial", updated["model"])
                files = self.complete(updated, materialize(first["model"]))
                self.assertEqual(files["util.py"][1], ["missed edit"])

    def test_live_slice_invalidates_review_and_manual_refresh_checks_every_file(self) -> None:
        # Arrange
        with Dashboard(roots=[self.repo]) as app:
            key = app.stories.add(Checkout.locate(self.repo), title="Performance")["id"]
            view = app.story_reader.view
            first = view(key)
            app.edit_stories(dict(action="review", id=key, value=first["version"]))
            self.file("math.py", "updated\n")
            with patch.object(app.story_reader.watch, "changes", return_value={"math.py"}):
                sut = view

                # Act
                update = sut(key, first["version"], partial=True)

                # Assert
                self.assertTrue(update["model"]["partial"])
                self.assertFalse(update["reviewed"])
                self.assertIsNone(app.stories.get(key)[1])
                self.file("util.py", "also updated\n")
                fresh = view(key, update["version"], force=True, partial=True)
                self.assertNotIn("partial", fresh["model"])
                self.assertIn("also updated", repr(fresh["model"]))

    def test_wait_is_authenticated_and_does_not_block_other_requests(self) -> None:
        # Arrange
        with running(Dashboard(roots=[self.repo])) as app:
            row, = app.list_trees()
            route = "worktrees/" + row["id"]
            view = fetch(app, route + "/view")[1]
            headers = {"X-PeekCub-Version": view["version"]}
            wait = route + "/wait"
            self.assertEqual(fetch(app, wait, token="invalid", **headers)[0], 403)
            self.assertEqual(fetch(app, wait)[0], 400)
            entered, finish = Event(), Event()

            def waiting() -> bool:
                entered.set()
                return finish.wait(5)

            with patch.object(app.watches[row["id"]], "wait", waiting), ThreadPoolExecutor(1) as worker:
                sut = fetch

                # Act
                result = worker.submit(sut, app, wait, **headers)

                # Assert
                try:
                    self.assertTrue(entered.wait(3))
                    self.assertEqual(fetch(app, route + "/view", **headers)[1]["version"], view["version"])
                finally:
                    finish.set()
                self.assertEqual(result.result(), (200, True))

    @unittest.skipUnless(os.name == "nt", "Native directory notifications require Windows")
    def test_hidden_worktree_needs_no_counts_but_still_notices_a_branch_switch(self) -> None:
        # Arrange
        other = self.home.parent / "second"
        shutil.copytree(self.repo, other)
        with Dashboard(roots=[self.repo, other]) as app:
            items = app.list_trees(compact=True)
            visible = next(item["id"] for item in items if item["location"] == str(self.repo))
            self._require_notifications(all(watch.handles for watch in app.watches.values()))

            app.current(visible, False)
            with patch.object(app.trees, "public", side_effect=AssertionError("Unexpected rediscovery")):
                rows = app.list_trees(compact=True)
                self.assertEqual([r["id"] for r in rows if "summary" in r], [visible])
                self.file("math.py", "another update\n")
                self.assertTrue(all(row["stale"] for row in app.list_trees(compact=True)))
            self.git("-C", str(other), "switch", "-qc", "hidden-change")
            sut = app.list_trees

            # Act
            rows = sut(compact=True)

            # Assert
            hidden, = [r for r in rows if r["id"] != visible]
            self.assertEqual(hidden["binding"], "hidden-change")
            self.assertTrue(hidden["stale"])

    @unittest.skipUnless(os.name == "nt", "Native directory notifications require Windows")
    def test_windows_save_over_http_and_recovery_without_a_watcher(self) -> None:
        # Arrange
        (self.repo / "src").mkdir()
        self.file("src/nested.py", "original\n")
        self.git("add", "src")
        self.git("commit", "-qm", "Nested file")
        self.file("src/nested.py", "nested edit\n")
        with running(Dashboard(roots=[self.repo])) as app:
            row, = app.list_trees()
            route = "worktrees/" + row["id"] + "/view"
            headers = {"X-PeekCub-Delta": "2"}
            first = fetch(app, route, **headers)[1]
            watch = app.watches[row["id"]]
            self._require_notifications(bool(watch.handles))

            headers["X-PeekCub-Version"] = first["version"]
            wait = "worktrees/" + row["id"] + "/wait"
            with ThreadPoolExecutor(1) as worker:
                ready = worker.submit(fetch, app, wait, **headers)
                self.file("math.py", "edited\n")
                self.assertEqual(ready.result(), (200, True))
            sut = fetch

            # Act
            update = sut(app, route, **headers)[1]

            # Assert
            self.assertTrue(update["model"]["partial"])
            files = self.complete(update, materialize(first["model"]))
            self.file("src/sibling.tmp", "atomic save\n")
            (self.repo / "src/sibling.tmp").replace(self.repo / "src/nested.py")
            headers["X-PeekCub-Version"] = update["version"]
            replaced = fetch(app, route, **headers)[1]
            self.assertTrue(replaced["model"]["partial"])
            self.assertEqual([f["path"] for f in replaced["model"]["diff"]], ["src/nested.py"])
            files = self.complete(replaced, files)
            watch.close()
            self.file("util.py", "updated\n")
            headers["X-PeekCub-Version"] = replaced["version"]
            self.assertEqual(fetch(app, wait, **headers), (200, None))
            fresh = fetch(app, route, **headers)[1]
            self.assertNotIn("partial", fresh["model"])
            self.complete(fresh, files)

    def _listed_comparisons(self, actions: tuple[str, ...]) -> list[tuple[dict[str, object], dict[str, object]]]:
        return [self._open_listed(action) for action in actions]

    def _open_listed(self, action: str) -> tuple[dict[str, object], dict[str, object]]:
        self.file("math.py", "listed\n")
        (self.repo / "another.py").unlink(missing_ok=True)
        scan(self.record, memo=self.memo)
        if action == "longer":
            self.file("math.py", "extra\nline\n")
        elif action == "added":
            self.file("another.py", "one more\n")
            self.git("add", "another.py")
        elif action == "binary":
            self.file("math.py", "\0data")
        elif action == "reverted":
            self.git("restore", "math.py")
        try:
            return self.view(changes=set()), scan(self.record, detail=True)
        finally:
            if action == "added":
                self.git("restore", "--staged", "another.py")

    def _assert_source_not_retained(self) -> None:
        for content in ("untouched edit", "first rewrite", "updated draft", "for utility"):
            self.assertNotIn(content, repr(self.memo))

    def _save_again(self, scope: str) -> tuple[dict[str, object], Versions]:
        self.file("math.py", "unsaved in the index\n")
        first = self.view(scope=scope)
        self.file("math.py", "more work\n")
        return self.view(first, {"math.py"}, scope), materialize(first["model"])

    def _require_notifications(self, available: bool) -> None:
        if not available:
            self.skipTest("Directory notifications unavailable")


class LiveStoryBrowser(DashboardCase):
    def test_clean_slice_watches_first_save_and_resumes_after_revert(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        original = (self.repo / "math.py").read_text(encoding="utf-8")
        head = self.git("rev-parse", "HEAD")
        index = (self.store / "index").read_bytes()
        with running(Dashboard(roots=[self.repo])) as app, sync_playwright() as pw:
            key = app.stories.add(Checkout.locate(self.repo), title="Live saves")["id"]
            wait = "**/api/stories/" + key + "/wait"
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page()
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            find("#browseStories").click()
            with page.expect_request(wait) as first_wait:
                find(".sliceOpen").click()
            self.assertRegex(first_wait.value.headers["x-peekcub-version"], r"^[0-9a-f]{64}$")
            expect(find("#waitingPanel")).to_contain_text("No commit needed")
            expect(find("#reviewSlice")).to_be_disabled()
            sut = self.file

            # Act
            sut("math.py", "first uncommitted save\n")

            # Assert
            expect(find(".reader")).to_contain_text("first uncommitted save")

            with page.expect_request(lambda request: request.url.endswith("/stories/" + key + "/wait")
                                     and request.headers.get("x-peekcub-version") ==
                                     first_wait.value.headers["x-peekcub-version"]):
                self.file("math.py", original)
                expect(find("#waitingPanel")).to_contain_text("No changes in this slice")
            expect(find("#reviewSlice")).to_be_disabled()

            self.file("math.py", "another uncommitted save\n")
            expect(find(".reader")).to_contain_text("another uncommitted save")
            self.assertEqual(self.git("rev-parse", "HEAD"), head)
            self.assertEqual((self.store / "index").read_bytes(), index)
            browser.close()
