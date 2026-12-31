"""Verify fast Story counts against independent comparisons in real checkouts."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from itertools import permutations
import os
from pathlib import Path
import shutil
from threading import Event
from typing import TYPE_CHECKING, BinaryIO, Callable, Iterator
import unittest
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import fetch, running
from test_stories import post
from worktrees import RepositoryRow, WorktreeRow
from stories import Payload, SliceReference, Targets, reference, saved_checkout
from dashboard import Dashboard
import diff_data
import graph
from live_git import Checkout, pinned_counts, scan
from local_git import Repository, ReviewError, ReviewLimit
from local_watch import ChangeHint

if TYPE_CHECKING:
    from test_dashboard import Locator, Page


class StoryLoadTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = Dashboard(roots=[self.repo])
        self.addCleanup(self.app.server_close)
        self.tree = Checkout.locate(self.repo)
        self.stories = self.app.stories

    def add(self, **options: str | None) -> str:
        return self.stories.add(self.tree, title="Changes", **options)["id"]

    @contextmanager
    def busy_readers(self) -> Iterator[None]:
        with ExitStack() as stack:
            for _ in range(self.app.reader_limit):
                stack.enter_context(self.app.readers)
            yield

    def test_one_git_read_matches_distinct_ranges_empty_and_binary_counts(self) -> None:
        # Arrange
        root = self.add(commit="HEAD^")
        first = self.add(commit="HEAD")
        self.file("binary.dat", "\0binary\n")
        self.file("math.py", "third version\n")
        self.commit("Third")
        span = self.add(commit="HEAD", base="HEAD~2")
        last = self.add(commit="HEAD")
        backwards = self.add(commit="HEAD^", base="HEAD")
        self.git("commit", "--allow-empty", "-qm", "Empty")
        empty = self.add(commit="HEAD")
        keys = [first, span, root, last, empty, backwards]
        expected = {key: self.app.story_summaries.read(key) for key in keys}
        self.app.list_trees()
        calls = []
        start = Repository.stream

        @contextmanager
        def count(repo: Repository, *args: str, **kwargs: object) -> Iterator[BinaryIO]:
            calls.append(args[0])
            with start(repo, *args, **kwargs) as stream:
                yield stream

        with patch.object(Repository, "stream", count):
            sut = self.app.story_counts

            # Act
            actual = sut(keys)

        # Assert
        self.assertEqual(actual, expected)
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(expected[empty]["count"], 0)
        self.assertEqual(expected[last]["count"], 2)

    def test_batch_accepts_only_bounded_slice_ids_and_no_live_sources(self) -> None:
        # Arrange
        pin = self.add(commit="HEAD")
        live = self.add()
        path = "/api/stories/counts"
        with running(self.app) as app:
            self._check_bad_batches(app, pin, live, path)
            sut = post

            # Act
            result = sut(app, [pin, live, "0" * 16], path=path)

            # Assert
            self.assertEqual(result, (200, {pin: app.story_summaries.read(pin)}))
            self.assertEqual(fetch(app, "stories/counts")[0], 404)

    def test_backward_range_cannot_change_a_root_in_the_same_batch(self) -> None:
        # Arrange
        keys = [self.add(commit="HEAD^"), self.add(commit="HEAD"), self.add(commit="HEAD^", base="HEAD")]
        refs = self.stories.selected(keys)
        expected = {key: self.app.story_summaries.read(key) for key in keys}
        sut = self._read_pin_permutations

        # Act
        batches = sut(keys, refs)

        # Assert
        self._check_pin_permutations(batches, expected)

    def test_batch_rechecks_changed_config_and_discards_incomplete_output(self) -> None:
        # Arrange
        pin = self.add(commit="HEAD")
        self.app.list_trees()
        tip = self.stories.get(pin)[0]["tip"].encode()
        self._check_incomplete_batches(tip, pin)
        self.assertEqual(self.app.story_counts([pin])[pin]["count"], 3)
        self.git("config", "filter.local.clean", "unsupported")
        sut = self.app.story_counts

        # Act
        counts = sut([pin])

        # Assert
        self.assertEqual(counts, {})
        with self.assertRaises(ReviewError):
            self.app.story_summaries.read(pin)

    @unittest.skipUnless(os.name == "nt", "Windows has two native directory ID formats")
    def test_open_count_edit_and_deduplicate_stories_saved_by_another_windows_python(self) -> None:
        # Arrange
        alternate = self._alternate_identity(self.tree.identity(), distinct=True)
        with patch.object(Checkout, "identity", return_value=alternate):
            pin = self.add(commit="HEAD")
            live = self.add()
        other = self.add(commit="HEAD^")
        self.file("math.py", "mixed versions\n")
        row, = self.app.list_trees(compact=True)
        self.app.current(row["id"], False)
        with patch.object(ChangeHint, "unchanged", return_value=True):
            self.assertEqual(self.app.story_index()["counts"][live]["count"], 1)
        self.assertEqual(self.app.story_counts([pin, other])[pin]["count"], 3)
        self.assertEqual(self.app.story_reader.view(pin)["count"], 3)
        self.assertEqual(self.app.story_reader.view(live)["count"], 1)
        self.assertEqual(self.add(commit="HEAD"), pin)
        self.assertEqual(self.add(), live)
        ref, _ = self.stories.get(live)
        comparison = dict(base="HEAD^", commit=None, original=[ref["baseline"], None])
        sut = self.stories.edit

        # Act
        sut("edit-slice", live, dict(comparison=comparison))

        # Assert
        self.assertEqual(self.stories.get(live)[0]["identity"], alternate)
        self.assertEqual(self.add(), live)
        self.assertEqual(self.add(base="HEAD^"), live)
        self.assertEqual(self.app.story_reader.view(live)["count"], 3)

    @unittest.skipUnless(os.name == "nt", "Windows has two native directory ID formats")
    def test_an_alternate_directory_id_cannot_rebind_a_replaced_repository(self) -> None:
        # Arrange
        original = self.tree.identity()
        alternate = self._alternate_identity(original)
        with patch.object(Checkout, "identity", return_value=alternate):
            pin = self.add(commit="HEAD")
            live = self.add()
        moved = self.home.parent / "relocated"
        self.repo.rename(moved)
        shutil.copytree(moved, self.repo)
        sut = self.tree.matches

        # Act
        rebound = sut(original)

        # Assert
        self.assertFalse(rebound)
        self.assertFalse(self.tree.matches(alternate))
        self.assertEqual(self.app.story_counts([pin]), {})
        self._check_replaced_sources(live, pin)

    def test_live_reuse_requires_the_matching_branch_base_scope_watch_and_review_state(self) -> None:
        # Arrange
        key = self.add()
        older = self.add(base="HEAD^")
        self.file("math.py", "edited\n")
        row, = self.app.list_trees(compact=True)
        tree = row["id"]
        current = self.app.current(tree, False)
        watch = self.app.watches[tree]
        with patch.object(watch, "unchanged", return_value=True), patch.object(
                Repository, "stream", side_effect=AssertionError("Repeated Git scan")):
            sut = self.app.story_index

            # Act
            result = sut()

            # Assert
            self.assertEqual(result["stories"], self.stories.list())
            self.assertEqual(list(result["counts"]), [key])
            self.assertEqual(result["counts"][key]["count"], current["count"])
            self.assertNotIn(older, result["counts"])
            self.assertNotIn("root", result["stories"][0]["slices"][0])
            self._check_mismatched_counts(tree)
            self.stories.edit("review", key, "1"*64)
            self.assertEqual(self.app.story_index()["counts"], {})
            self.stories.edit("review", key, None)
        with patch.object(watch, "unchanged", return_value=False):
            self.assertEqual(self.app.story_index()["counts"], {})

    def test_opening_while_worktrees_load_can_use_a_late_count_unless_forced(self) -> None:
        # Arrange
        key = self.add()
        self.file("math.py", "draft\n")
        row, = self.app.list_trees(compact=True)
        self.assertEqual(self.app.story_index()["counts"], {})
        count = self.app.current(row["id"], False)
        watch = self.app.watches[row["id"]]
        with patch.object(watch, "unchanged", return_value=True), patch("stories.scan", wraps=scan) as read:
            sut = self.app.story_summaries.read

            # Act
            ready = sut(key)

            # Assert
            self.assertEqual(ready["count"], count["count"])
            self.assertFalse(ready["reviewed"])
            read.assert_not_called()
            self.assertEqual(self.app.story_summaries.read(key, force=True), ready)
            read.assert_called_once()

    def test_a_worktree_count_cannot_overwrite_a_manual_story_refresh_after_an_external_ignore_change(self) -> None:
        # Arrange
        key = self.add()
        self.file("draft.txt", "temporary\n")
        row, = self.app.list_trees(compact=True)
        self.assertEqual(self.app.current(row["id"], False)["count"], 1)
        ignore = self.home.parent / "git" / "ignore"
        ignore.parent.mkdir()
        ignore.write_text("draft.txt\n", encoding="utf8")
        with patch.object(ChangeHint, "unchanged", return_value=True):
            sut = self.app.story_summaries.read

            # Act
            refreshed = sut(key, force=True)

            # Assert
            self.assertEqual(refreshed["count"], 0)
            self.app.list_trees(compact=True, force=True)
            self.assertEqual(self.app.story_index()["counts"][key], refreshed)
            self.assertEqual(self.app.story_summaries.read(key), refreshed)
            self.assertEqual(self.app.current(row["id"], False)["count"], 0)

    def test_save_during_checkout_validation_invalidates_the_list_count(self) -> None:
        # Arrange
        key = self.add()
        self.file("math.py", "one edit\n")
        self.assertEqual(self.app.story_summaries.read(key)["count"], 1)
        saved = Event()

        def validate(ref: SliceReference) -> Checkout:
            checkout = saved_checkout(ref)
            self.file("extra.txt", "another edit\n")
            saved.set()
            return checkout

        with patch("stories.saved_checkout", validate), patch.object(ChangeHint, "unchanged", lambda _: not saved.is_set()):
            sut = self.app.story_index

            # Act
            index = sut()

        # Assert
        self.assertEqual(index["counts"], {})
        self.assertTrue(saved.is_set())
        self.assertEqual(self.app.story_summaries.read(key, force=True)["count"], 2)

    @unittest.skipUnless(os.name == "nt", "Native directory notifications require Windows")
    def test_direct_story_polls_reuse_quiet_counts_until_a_save_or_range_edit(self) -> None:
        # Arrange
        key = self.add()
        self.file("math.py", "edited\n")
        summary = self.app.story_summaries.read(key)
        self._require_watch(self.app.story_summaries.recent[key][0])
        self.assertEqual(self.app.cache, {})
        with patch.object(Repository, "stream", side_effect=AssertionError("Repeated Git scan")):
            self.assertEqual(self.app.story_index()["counts"], {key: summary})
            self.file("extra.txt", "new\n")
            self.assertEqual(self.app.story_index()["counts"], {})
        sut = self.app.story_summaries.read

        # Act
        refreshed = sut(key)

        # Assert
        self.assertEqual(refreshed["count"], 2)
        self.assertEqual(self.app.story_index()["counts"], {key: refreshed})
        ref, _ = self.stories.get(key)
        comparison = dict(base="HEAD^", commit=None, original=[ref["baseline"], None])
        self.stories.edit("edit-slice", key, dict(comparison=comparison))
        self.assertEqual(self.app.story_index()["counts"], {})

    def test_a_delayed_notification_cannot_reuse_a_changed_nested_count(self) -> None:
        # Arrange
        (self.repo / "src").mkdir()
        self.file("src/total.py", "base\n")
        self.commit("Initial total")
        self.file("src/total.py", "first\n")
        key = self.add()
        tree = self.app.list_trees(compact=True)[0]["id"]
        with patch.object(ChangeHint, "unchanged", return_value=True), patch.object(
                ChangeHint, "changes", return_value=set()):
            self.assertEqual(self.app.current(tree, False)["added"], 1)
            self.assertEqual(self.app.story_index()["counts"][key]["added"], 1)
            self.file("src/total.py", "second\nanother line\n")
            sut = self.app.story_index

            # Act
            index = sut()

            # Assert
            self.assertEqual(index["counts"], {})
            self.assertEqual(self.app.current(tree, False)["added"], 2)
            self.assertEqual(self.app.story_index()["counts"][key]["added"], 2)
            self.assertEqual(self.app.story_summaries.read(key, force=True)["added"], 2)
            self.assertEqual(self.app.story_index()["counts"][key]["added"], 2)
            self.file("src/total.py", "third\n")
            self.assertEqual(self.app.story_index()["counts"], {})
            self.assertEqual(self.app.story_summaries.read(key)["added"], 1)

    def test_delayed_first_save_and_a_followup_save_after_opening_both_readers(self) -> None:
        # Arrange
        key = self.add()
        tree = self.app.list_trees(compact=True)[0]["id"]
        with patch.object(ChangeHint, "unchanged", return_value=True), patch.object(
                ChangeHint, "changes", return_value=set()):
            self.assertEqual(self.app.current(tree, False)["state"], "clean")
            self.assertEqual(self.app.story_index()["counts"][key]["count"], 0)
            self.file("math.py", "one\n")
            self.assertEqual(self.app.story_index()["counts"], {})
            diff = self.app.current(tree, True)
            self.assertEqual(diff["added"], 1)
            self.assertEqual(self.app.story_index()["counts"][key]["added"], 1)
            story = self.app.story_reader.view(key)
            self.assertEqual(story["added"], 1)
            self.file("math.py", "two\nmore\n")
            sut = self.app.story_index

            # Act
            index = sut()

            # Assert
            self.assertEqual(index["counts"], {})
            self.assertEqual(self.app.story_reader.view(key, story["version"])["added"], 2)
            self.assertEqual(self.app.current(tree, True, diff["version"])["added"], 2)

    @unittest.skipUnless(os.name == "nt", "Native directory notifications require Windows")
    def test_first_history_read_keeps_fresh_linked_counts_until_a_source_or_ref_write(self) -> None:
        # Arrange
        (self.repo / "src" / "module").mkdir(parents=True)
        self.file("src/module/model.py", "initial\n")
        (self.repo / "src" / "other").mkdir()
        self.file("src/other/quiet.py", "untouched in the new checkout\n")
        self.commit("Nested file")
        other = self.home.parent / "draft"
        self.git("worktree", "add", "-q", "-b", "draft", str(other))
        source = other / "src" / "module" / "model.py"
        source.write_bytes(b"first\n")
        key = self.stories.add(Checkout.locate(other), title="Changes")["id"]
        rows = self.app.list_trees(compact=True)
        tree = next(row["id"] for row in rows if row["binding"] == "draft")
        self._require_watch(self.app.watches[tree])
        self.assertEqual(self.app.current(tree, False)["added"], 1)
        sut = graph.history

        # Act
        sut(self.tree, {"overview": True})

        # Assert
        self.assertEqual(self.app.story_index()["counts"][key]["added"], 1)
        source.write_bytes(b"second\nanother line\n")
        self.assertEqual(self.app.story_index()["counts"], {})
        self.assertEqual(self.app.current(tree, False)["added"], 2)
        self.assertEqual(self.app.story_index()["counts"][key]["added"], 2)
        self.git("branch", "other-name")
        self.assertEqual(self.app.story_index()["counts"], {})

    @unittest.skipUnless(os.name == "nt", "Native directory notifications require Windows")
    def test_checking_story_counts_never_consumes_worktree_saves(self) -> None:
        # Arrange
        key = self.add()
        row, = self.app.list_trees(compact=True)
        tree = row["id"]
        self._require_watch(self.app.watches[tree])
        self.app.current(tree, False)
        self.assertEqual(self.app.story_index()["counts"][key]["state"], "clean")
        self.file("math.py", "changed\n")
        sut = self.app.story_index

        # Act
        index = sut()

        # Assert
        self.assertEqual(index["counts"], {})
        self.assertEqual(self.app.current(tree, False)["count"], 1)
        self.git("add", "math.py")
        self.assertEqual(self.app.story_index()["counts"], {})
        self.assertEqual(self.app.current(tree, False)["staged"], 1)
        self.commit("Done")
        self.assertEqual(self.app.current(tree, False)["count"], 0)
        self.assertEqual(self.app.story_index()["counts"], {})
        self.assertEqual(self.app.story_summaries.read(key)["count"], 1)

    def test_busy_neighbor_does_not_hide_a_ready_worktree_count(self) -> None:
        # Arrange
        key = self.add()
        row, = self.app.list_trees(compact=True)
        tree = row["id"]
        self.app.current(tree, False)
        # These two IDs used to share a lock even though their first bytes differ.
        other = f"{int(tree[:2], 16) ^ 128:02x}" + tree[2:]
        with patch.object(ChangeHint, "unchanged", return_value=True):
            with self.app.worktree_lock(other):
                sut = self.app.story_index

                # Act
                index = sut()

            # Assert
            self.assertEqual(index["counts"][key]["state"], "clean")
            with self.app.worktree_lock(tree):
                self.assertEqual(self.app.story_index()["counts"], {})

    def test_a_slow_open_cannot_block_or_replace_the_next_slice(self) -> None:
        # Arrange
        first = self.add()
        second = self.add(base="HEAD^")
        entered, release = Event(), Event()
        saved = self.stories.get(first)
        assert saved is not None
        delayed = self._delay_scan(saved[0]["baseline"], entered, release)
        reader = self.app.story_reader
        with patch("stories.scan", delayed), ThreadPoolExecutor(2) as workers:
            slow = workers.submit(reader.view, first)
            self.assertTrue(entered.wait(5))
            sut = reader.view

            # Act
            fast = workers.submit(sut, second)

            # Assert
            try:
                current = fast.result(timeout=5)
                assert current is not None
                self.assertEqual(current["count"], 3)
            finally:
                release.set()
            old = slow.result(timeout=5)
            assert old is not None and reader.summary is not None
            self.assertEqual(old["state"], "clean")
            self.assertEqual(reader.item, second)
            self.assertEqual(reader.summary["version"], current["version"])
            self.assertNotIn("model", reader.summary)

    def test_unrelated_slices_can_finish_while_one_scan_is_busy(self) -> None:
        # Arrange
        first = self.add()
        second = self.add(base="HEAD^")
        entered, release = Event(), Event()
        baseline = self.stories.get(first)[0]["baseline"]

        delayed = self._delay_scan(baseline, entered, release)

        with patch("stories.scan", delayed), ThreadPoolExecutor(2) as workers:
            slow = workers.submit(self.app.story_summaries.read, first)
            with ExitStack() as cleanup:
                cleanup.callback(release.set)
                self.assertTrue(entered.wait(3))
                sut = self.app.story_summaries.read

                # Act
                fast = workers.submit(sut, second)

                # Assert
                self.assertEqual(fast.result(timeout=5)["count"], 3)
                self.assertFalse(slow.done())
            self.assertEqual(slow.result()["state"], "clean")

    def test_open_reuses_line_counts_from_either_list_and_checks_the_actual_patch(self) -> None:
        # Arrange
        key = self.add()
        ref, _ = self.stories.get(key)
        row, = self.app.list_trees(compact=True)
        sut = self._open_after_counting

        # Act
        opened = sut(key, ref, row)

        # Assert
        self._check_opened_diffs(opened)

    def test_direct_story_open_reuses_inventory_but_checks_new_index_and_live_paths(self) -> None:
        # Arrange
        key = self.add()
        self.file("math.py", "direct save\n")
        ref, _ = self.stories.get(key)
        summary = self.app.story_summaries.read(key)
        self.assertEqual(summary["count"], 1)
        reader = self.app.story_reader
        start = Repository.stream
        calls = []

        @contextmanager
        def observe(repo: Repository, *args: str, **options: object) -> Iterator[BinaryIO]:
            calls.append(args)
            with start(repo, *args, **options) as stream:
                yield stream

        with patch.object(Repository, "stream", observe):
            sut = reader.view

            # Act
            first = sut(key)

        # Assert
        self.assertEqual(first, dict(scan(ref, detail=True), reviewed=False))
        self.assertFalse(any(cmd[0] == "ls-tree" or "--cached" in cmd for cmd in calls))
        reader.close()
        self.file("new.py", "added in the index\n")
        self.git("add", "new.py")
        self.file("new.py", "revised after staging\n")
        with patch.object(ChangeHint, "unchanged", return_value=True):
            updated = reader.view(key)
        self.assertEqual(updated["staged"], 1)
        self.assertEqual(updated, dict(scan(ref, detail=True), reviewed=False))
        reader.close()
        os.link(self.repo / "math.py", self.home.parent / "hardlink")
        with self.assertRaisesRegex(ReviewError, "linked or unsafe"):
            reader.view(key)

    def test_large_scan_preserves_git_order_and_retries_partial_or_overlapping_results(self) -> None:
        # Arrange
        paths = self._create_grouped_files()
        self.commit("Many files")
        key = self.add()
        ref, _ = self.stories.get(key)
        index_time = (self.store / "index").stat().st_mtime_ns
        self._write_grouped_edits(paths, index_time)
        paths[-1].unlink()
        self.file("new.txt", "untracked\n")
        serial = {}
        expected = scan(ref, memo=serial)
        self._exercise_grouped_counts(ref, serial, expected)

        # A modified file with an old timestamp outside every group must
        # still be counted, even though it was missing from the hints.
        self.file("util.py", "edited but backdated\n")
        os.utime(self.repo / "util.py", ns=(index_time, index_time - 2_000_000_000))
        expected = scan(ref)
        with patch.object(diff_data, "MIN_PARALLEL_PATHS", 8):
            sut = scan

            # Act
            result = sut(ref, memo={})

        # Assert
        self.assertEqual(result, expected)

    def test_large_patch_rechecks_inventory_and_falls_back_without_losing_any_files(self) -> None:
        # Arrange
        paths = self._create_patch_files()
        self.commit("Grouped patch inputs")
        key = self.add()
        ref, _ = self.stories.get(key)
        self._write_grouped_patch(paths)
        self.git("add", paths[0])
        counted = {}
        scan(ref, memo=counted)
        expected = scan(ref, detail=True)
        self._check_patch_retries(ref, counted, expected)

        # Model a delayed directory notification. All counted paths still
        # have the same hunks, but another tracked file and a draft changed.
        self.file("util.py", "outside every group\n")
        self.file("draft.txt", "untracked after the count\n")
        with patch.object(diff_data, "MIN_PARALLEL_PATHS", 8):
            sut = scan

            # Act
            result = sut(ref, detail=True, memo=counted.copy(), changes=set())

        # Assert
        self.assertEqual(result["count"], len(paths) + 2)
        self.assertEqual(result, scan(ref, detail=True))

    def test_manual_refresh_dirty_watch_and_different_base_skip_the_saved_counts(self) -> None:
        # Arrange
        key = self.add()
        earlier = self.add(base="HEAD^")
        self.file("math.py", "an edit\n")
        row, = self.app.list_trees(compact=True)
        self.app.current(row["id"], False)
        sut = self._open_without_reuse

        # Act
        selections = sut(key, earlier)

        # Assert
        self._check_opened_diffs(selections)

    def test_pinned_batch_and_open_diff_do_not_queue_behind_background_counts(self) -> None:
        # Arrange
        pin = self.add(commit="HEAD")
        with running(self.app) as app, ThreadPoolExecutor(1) as worker:
            with self.busy_readers():
                sut = post

                # Act
                counts = worker.submit(sut, app, [pin], path="/api/stories/counts")

                # Assert
                status, result = counts.result(timeout=5)
                self.assertEqual(status, 200)
                self.assertEqual(result[pin]["count"], 3)
                task = worker.submit(fetch, app, "stories/" + pin + "/view")
                status, diff = task.result(timeout=5)
                self.assertEqual(status, 200)
                self.assertEqual(len(diff["model"]["diff"]), 3)

    @unittest.skipUnless(os.name == "nt", "Native directory notifications require Windows")
    def test_preview_rejects_edited_pins_and_events_consumed_by_the_worktree(self) -> None:
        # Arrange
        item = self.add(commit="HEAD")
        row, = self.app.list_trees(compact=True)
        tree = row["id"]
        self._require_watch(self.app.watches[tree])
        self.app.prepare_pins(["0"*32])
        self.assertEqual(self.app.story_index()["counts"], {})
        with self.busy_readers():
            self.app.prepare_pins([tree])
        expected = self.app.story_summaries.read(item)
        self.assertEqual(self.app.story_index()["counts"], {item: expected})
        ref, _ = self.stories.get(item)
        edit = dict(base=None, commit="HEAD^", original=[ref["baseline"], ref["tip"]])
        sut = self.stories.edit

        # Act
        sut("edit-slice", item, dict(comparison=edit))

        # Assert
        self.assertEqual(self.app.story_index()["counts"], {})
        self.app.prepare_pins([tree])
        self.assertIn(item, self.app.story_index()["counts"])
        self.file("math.py", "save\n")
        self.app.current(tree, False)
        self.assertEqual(self.app.story_index()["counts"], {})

    def test_scrolling_requests_counts_for_newly_visible_pins(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        self._add_pins_for_scrolling()
        self.app.preferences.values["landing"] = "stories"
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page(viewport=dict(width=1100, height=600), reduced_motion="reduce")
            page.goto(app.origin + "/#" + app.token)
            counts = page.locator(".sliceStats")
            expect(counts).to_have_count(8)
            expect(counts.first).to_contain_text("3 files")
            last = page.locator(".sliceLine").last
            expect(last).not_to_be_in_viewport()
            expect(counts.last).to_be_empty()
            sut = last.scroll_into_view_if_needed

            # Act
            sut()

            # Assert
            expect(counts.last).to_contain_text("3 files")
            browser.close()

    def test_keyboard_and_filter_reach_distant_commit_controls_before_scrolling(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        # Reuse one real commit across different stories without repeatedly
        # resolving the same Git revision during setup.
        with patch("stories.reference", return_value=reference(self.tree, "HEAD")):
            self._add_named_pins()
        self.app.preferences.values["landing"] = "stories"
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page(viewport=dict(width=1100, height=600))
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(app.origin + "/#" + app.token)
                find = page.locator
                rows = find(".sliceLine")
                expect(rows).to_have_count(40)
                expect(rows.first.locator(".sliceCount")).to_have_text("3 files")
                sut = rows.first.locator(".sliceOpen").press

                # Act
                sut("End")

                # Assert
                expect(rows.last.locator(".sliceOpen")).to_be_focused()
                page.keyboard.press("Tab")
                expect(rows.last.locator(".startCommit")).to_be_focused()
                expect(rows.last.locator(".sliceCount")).to_have_text("3 files")
                page.keyboard.press("Tab")
                page.keyboard.press("Enter")
                expect(find("#editCommit")).to_be_focused()
                page.keyboard.press("Escape")
                rows.last.locator(".sliceOpen").press("Home")
                expect(rows.first.locator(".sliceOpen")).to_be_focused()
                find("#searchReviews").fill("Change-8")
                match = find(".sliceLine:visible")
                expect(match.locator(".sliceTitle")).to_have_text("Change-8")
                expect(match.locator(".sliceCount")).to_have_text("3 files")
                match.locator(".endCommit").click()
                expect(find("#editCommit")).to_be_focused()
                page.keyboard.press("Escape")
                self.assertEqual(errors, [])

    def test_slice_counts_and_commit_buttons_remain_visible_in_a_narrow_window(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        self.add(commit="HEAD")
        self.add()
        self.file("math.py", "draft\n")
        self.app.preferences.values["landing"] = "stories"
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page(viewport=dict(width=360, height=780))
            sut = page.goto

            # Act
            sut(app.origin + "/#" + app.token)

            # Assert
            rows = page.locator(".sliceLine")
            expect(rows.first.locator(".sliceCount")).to_have_text("3 files")
            expect(rows.last.locator(".sliceCount")).to_have_text("1 file")
            self._check_narrow_widths(page, rows, expect)
            browser.close()

    def test_stories_can_open_before_discovery_and_recover_one_missing_group(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        pin = self.add(commit="HEAD")
        self.app.preferences.values["landing"] = "stories"
        entered, release = Event(), Event()
        discover = self.app.trees.repositories

        def delayed() -> list[RepositoryRow]:
            entered.set()
            release.wait(15)
            return discover()

        with running(self.app) as app, sync_playwright() as pw, patch.object(app.trees, "repositories", delayed):
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page(viewport=dict(width=1280, height=800))
            with closing(browser), ExitStack() as cleanup:
                cleanup.callback(release.set)
                with patch.object(app, "story_counts", return_value={}):
                    page.goto(app.origin + "/#" + app.token)
                    self.assertTrue(entered.wait(5))
                    expect(page.locator(".sliceStats")).to_contain_text("3 files")
                    self.assertEqual(page.locator(".sliceLine").get_attribute("data-key"), pin)
                    sut = page.locator(".sliceOpen").click

                    # Act
                    sut()

                    # Assert
                    expect(page.locator(".reader")).to_be_visible()

    def _check_bad_batches(self, app: Dashboard, pin: str, live: str, path: str) -> None:
        for invalid in ([], [pin] * 25, [live, str(self.repo)], [None], {"root": str(self.repo)}):
            with self.subTest(value=invalid):
                self.assertEqual(post(app, invalid, path=path)[0], 400)

    def _read_pin_permutations(self, keys: list[str], refs: Targets) -> list[tuple[tuple[str, ...], dict[str, Payload]]]:
        batches = []
        for order in permutations(keys):
            with self.subTest(order=order):
                batch = {key: refs[key] for key in order}
                batches.append((order, pinned_counts(batch, {})))
        return batches

    def _check_incomplete_batches(self, tip: bytes, pin: str) -> None:
        for output in (b"", tip+b"\0missing", b"0"*40+b"\0", tip+b"\0"+tip+b"\0"):
            with self.subTest(output=output), patch.object(Repository, "read", return_value=output):
                self.assertEqual(self.app.story_counts([pin]), {})

    def _alternate_identity(self, original: list[list[int]], *, distinct: bool = False) -> list[list[int]]:
        alternate = self.tree.alternate_identity(original)
        if distinct and (not alternate or original == alternate):
            self.skipTest("Filesystem uses only one directory ID format")
        if not alternate:
            self.skipTest("Alternate directory ID unavailable")
        return alternate

    def _check_replaced_sources(self, live: str, pin: str) -> None:
        for key in (live, pin):
            with self.subTest(key=key), self.assertRaisesRegex(ReviewError, "replaced"):
                self.app.story_reader.view(key)

    def _check_mismatched_counts(self, tree: str) -> None:
        for change in ({"scope": "staged"}, {"binding": "other"}, {"head": "0"*40}, {"state": "unavailable"}):
            with patch.dict(self.app.cache[tree], change):
                self.assertEqual(self.app.story_index()["counts"], {})

    def _delay_scan(self, baseline: str, entered: Event, release: Event) -> Callable[..., Payload]:
        def delayed(ref: SliceReference, **options: object) -> dict[str, object]:
            if ref["baseline"] == baseline:
                entered.set()
                release.wait(10)
            return scan(ref, **options)
        return delayed

    def _open_after_counting(self, key: str, ref: SliceReference, row: WorktreeRow) -> list[tuple[str, Payload | None, Payload]]:
        opened = []
        for source in ("stories", "worktrees"):
            for change in ("unchanged", "same totals", "extra lines", "binary"):
                with self.subTest(source=source, change=change):
                    self.app.story_reader.close()
                    self.file("math.py", "counted\n")
                    if source == "stories":
                        self.app.story_summaries.read(key, force=True)
                    else:
                        self.app.current(row["id"], False, force=True)
                    if change == "same totals":
                        self.file("math.py", "saved after counting\n")
                    elif change == "extra lines":
                        self.file("math.py", "one\ntwo\nthree\n")
                    elif change == "binary":
                        self.file("math.py", "\0binary")
                    # Simulate a late notification. The actual diff must still
                    # match a full read, including the review fingerprint.
                    with patch.object(ChangeHint, "unchanged", return_value=True), patch.object(
                            diff_data, "open_saved", wraps=diff_data.open_saved) as reuse:
                        result = self.app.story_reader.view(key)
                        reuse.assert_called_once()
                    expected = dict(scan(ref, detail=True), reviewed=False)
                    opened.append((f"{source}: {change}", result, expected))
        return opened

    def _check_opened_diffs(self, comparisons: list[tuple[str, Payload | None, Payload]]) -> None:
        self.assertTrue(comparisons)
        for label, actual, expected in comparisons:
            with self.subTest(case=label):
                self.assertEqual(actual, expected)

    def _create_grouped_files(self) -> list[Path]:
        paths = []
        for folder in ("a", "a/sub", "two words", "unicode-Ω"):
            directory = self.repo / folder
            directory.mkdir()
            for n in range(7):
                path = directory / f"item [{n}].txt"
                path.write_bytes(b"before\n")
                paths.append(path)
        return paths

    def _write_grouped_edits(self, paths: list[Path], index_time: int) -> None:
        for n, path in enumerate(paths):
            path.write_bytes(b"after\n" * (n+1))
            os.utime(path, ns=(index_time, index_time + 2_000_000_000))

    def _exercise_grouped_counts(self, ref: SliceReference, serial: Payload, expected: Payload) -> None:
        read = Repository.read

        def simulate(repo: Repository, *args: str, **options: object) -> bytes:
            data = read(repo, *args, **options)
            if "--numstat" not in args:
                return data
            jobs.append(args)
            if args[-1] == "--" or not data:
                return data
            if fault == "missing":
                return data.partition(b"\0")[2]
            if fault == "repeated":
                return data + data
            if fault == "error":
                raise ReviewError("Group failed")
            return data

        for fault in (None, "missing", "repeated", "error"):
            with self.subTest(fault=fault), patch.object(diff_data, "MIN_PARALLEL_PATHS", 8), patch.object(
                    Repository, "read", simulate):
                memo, jobs = {}, []
                self.assertEqual(scan(ref, memo=memo), expected)
                self.assertEqual(memo["numstat"], serial["numstat"])
                self.assertGreater(len(jobs), 1)
                self.assertEqual(sum(args[-1] == "--" for args in jobs), int(bool(fault)))

    def _create_patch_files(self) -> list[str]:
        paths = []
        for folder in ("a", "b", "c", "d", "e", "nested/src", "two words", "unicode-Ω"):
            (self.repo / folder).mkdir(parents=True)
            for number in range(8):
                name = f"{folder}/file [{number}].py"
                self.file(name, f"line {number}\nkeep\n")
                paths.append(name)
        return paths

    def _write_grouped_patch(self, paths: list[str]) -> None:
        for number, name in enumerate(paths):
            self.file(name, f"updated {number}\nkeep\nextra")

    def _check_patch_retries(self, ref: SliceReference, counted: Payload, expected: Payload) -> None:
        direct = Repository.patch

        def simulate(repo: Repository, *args: str, **options: object) -> bytes:
            names = options.get("paths")
            calls.append(bool(names))
            if not names or names[0] != "a":
                return direct(repo, *args, **options)
            if fault == "missing":
                return b""
            if fault == "overlap":
                options["paths"] = names + ["nested/src"]
            if fault == "limit":
                raise ReviewLimit("Retrying in one read")
            return direct(repo, *args, **options)

        for fault in (None, "missing", "overlap", "limit"):
            calls = []
            with self.subTest(fault=fault), patch.object(diff_data, "MIN_PARALLEL_PATHS", 8), patch.object(
                    Repository, "patch", simulate):
                result = scan(ref, detail=True, memo=counted.copy(), changes=set())
                self.assertEqual(result, expected)
                self.assertGreater(calls.count(True), 1)
                self.assertEqual(calls.count(False), int(bool(fault)))

    def _open_without_reuse(self, key: str, earlier: str) -> list[tuple[str, Payload | None, Payload]]:
        selections = []
        for item, force, quiet in [(key, True, True), (key, False, False), (earlier, False, True)]:
            with self.subTest(item=item, force=force, quiet=quiet):
                self.app.story_reader.close()
                ref, _ = self.stories.get(item)
                with patch.object(ChangeHint, "unchanged", return_value=quiet), patch.object(
                        diff_data, "open_saved", side_effect=AssertionError("Reused stale counts")):
                    result = self.app.story_reader.view(item, force=force)
                expected = dict(scan(ref, detail=True), reviewed=False)
                selections.append((f"{item}, force={force}, quiet={quiet}", result, expected))
        return selections

    def _add_pins_for_scrolling(self) -> None:
        for number in range(8):
            self.stories.add(self.tree, title=f"Story {number}", commit="HEAD")

    def _add_named_pins(self) -> None:
        for number in range(40):
            self.stories.add(self.tree, title=f"Story {number}", commit="HEAD", name=f"Change-{number}")

    def _check_narrow_widths(self, page: Page, rows: Locator, expect: Callable[..., object]) -> None:
        for width in (320, 360, 675, 676):
            with self.subTest(width=width):
                page.set_viewport_size(dict(width=width, height=780))
                for row in (rows.first, rows.last):
                    for selector in (".sliceCount", ".added", ".removed"):
                        expect(row.locator(selector)).to_be_in_viewport()
                self.assertTrue(page.evaluate("document.querySelector('#dashboard').scrollWidth <= innerWidth"))
                rows.first.locator(".endCommit").click()
                expect(page.locator("#editCommit")).to_be_focused()
                page.keyboard.press("Escape")
                rows.last.locator(".startCommit").click()
                expect(page.locator("#editBase")).to_be_focused()
                page.keyboard.press("Escape")

    def _require_watch(self, watch: ChangeHint) -> None:
        if not watch.handles:
            self.skipTest("Directory notifications unavailable")

    def _check_pin_permutations(self, batches: list[tuple[tuple[str, ...], dict[str, Payload]]],
                                expected: dict[str, Payload]) -> None:
        for order, actual in batches:
            with self.subTest(order=order):
                self.assertEqual(actual, expected)
