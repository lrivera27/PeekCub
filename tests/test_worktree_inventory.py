"""Prove the interactive list can open real checkouts independently of Git's label reads."""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import os
import sys
from pathlib import Path
import shutil
from threading import Event, Lock
from typing import TYPE_CHECKING, Final
import unittest
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import fetch, running
from dashboard import Dashboard
from live_git import Checkout, LiveRepo
from local_git import ReviewError
from worktrees import WorktreeRow, heads, project_id

if TYPE_CHECKING:
    from test_dashboard import Route


NAMES: Final = {"X-PeekCub-Delta": "2"}


class InventoryCase(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.other = self.home.parent / "other"
        self.linked = self.home.parent / "linked"
        shutil.copytree(self.repo, self.other)
        self.group = project_id(self.store)
        self.project = "repositories/" + self.group
        self.app = self.enterContext(running(Dashboard(
            roots=[self.repo, self.other], preferences=self.home / "preferences.json")))
        self.app.repositories()

    def _names(self) -> list[WorktreeRow]:
        return self.app.list_trees(group=self.group, compact=True, names_only=True)

    def _hold_tips(self, reading: Event, release: Event) -> Callable[[LiveRepo], dict[Path, str]]:
        def delayed(repo: LiveRepo) -> dict[Path, str]:
            reading.set()
            release.wait(12)
            return heads(repo)

        return delayed


class InventoryTests(InventoryCase):
    def test_branch_attached_before_the_first_count_replaces_the_detached_label(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "--detach", str(self.linked))
        _, prior = self._names()
        self.assertEqual(prior["label"], "Detached HEAD")
        self.git("-C", str(self.linked), "switch", "-q", "-c", "fresh-branch")
        git = self.enterContext(patch("worktrees.LiveRepo"))
        sut = self._names

        # Act
        _, current = sut()

        # Assert
        self.assertEqual(current["id"], prior["id"])
        self.assertEqual(current["label"], "fresh-branch")
        self.assertEqual(current["binding"], "fresh-branch")
        self.assertFalse(self.app.watches)
        git.assert_not_called()

    def test_initial_head_placeholder_is_not_a_detached_checkout(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "-b", "fresh-branch", str(self.linked))
        head = Checkout.locate(self.linked).store / "HEAD"
        ready = head.read_bytes()
        self.addCleanup(head.write_bytes, ready)
        head.write_bytes(b"0" * 40 + b"\n")
        sut = self._names

        # Act
        rows = sut()

        # Assert
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["primary"])

    def test_names_only_request_registers_actionable_ids_without_git_or_watches(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "-b", "next", str(self.linked))
        path = self.project + "/worktrees"
        self.assertEqual(fetch(self.app, path, token="wrong", **NAMES)[0], 403)
        with (patch("worktrees.LiveRepo") as git, patch.object(Checkout, "alternate_identity") as alternate,
              patch.object(self.app.trees, "roots") as roots):
            sut = fetch

            # Act
            status, rows = sut(self.app, path, **NAMES)

            # Assert
            self.assertEqual(status, 200)
            assert isinstance(rows, list)
            main, linked = rows
            self.assertTrue(main["primary"])
            self.assertTrue(linked["pendingTip"])
            self.assertEqual(linked["label"], "next")
            self.assertEqual(linked["oid"], "")
            self.assertEqual(self.app.selected_checkout(linked["id"]).root, self.linked)
            self.assertFalse(self.app.watches)
            self.assertEqual(self.app.trees.registered_ids(project_id(self.other / ".git")), [])
            roots.assert_not_called()
            git.assert_not_called()
            alternate.assert_not_called()

    def test_detached_and_primary_tips_share_a_single_git_read_and_keep_their_own_ids(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "--detach", str(self.linked))
        primary, linked = self._names()
        oid = self.git("rev-parse", "HEAD").decode().strip()
        self.assertEqual(linked["label"], "Detached HEAD")
        with patch("worktrees.heads", wraps=heads) as read:
            sut = fetch

            # Act
            status, labels = sut(self.app, self.project + "/titles", **NAMES)

            # Assert
            self.assertEqual(status, 200)
            assert isinstance(labels, dict)
            self.assertEqual(labels[primary["id"]], labels[linked["id"]])
            self.assertEqual(labels[primary["id"]]["oid"], oid)
            self.assertEqual(labels[linked["id"]]["subject"], "Change")
            self.assertEqual(self.app.trees.labels(self.group), labels)
            read.assert_called_once()
            self.assertNotIn("pendingTip", self._names()[0])

    def test_older_clients_get_resolved_tips_even_after_a_names_only_request(self) -> None:
        # Arrange
        self._names()
        oid = self.git("rev-parse", "HEAD").decode().strip()
        sut = fetch

        # Act
        _, rows = sut(self.app, self.project + "/worktrees", **{"X-PeekCub-Delta": "1"})

        # Assert
        assert isinstance(rows, list)
        self.assertEqual(rows[0]["oid"], oid)
        self.assertNotIn("pendingTip", rows[0])
        self.assertEqual(self.app.trees.titles(self.group)[oid][1], "Change")

    def test_an_unborn_branch_finishes_resolving_without_an_invented_commit(self) -> None:
        # Arrange
        empty = self.home.parent / "empty"
        self.git("init", "--template=", "-q", "-b", "new-project", str(empty))
        group = self.app.trees.include(empty)["group"]
        row, = self.app.list_trees(group=group, compact=True, names_only=True)
        sut = self.app.trees.labels

        # Act
        labels = sut(group)

        # Assert
        self.assertEqual(row["label"], "new-project")
        self.assertEqual(labels[row["id"]], {"oid": "", "subject": "", "committed": None})
        self.assertNotIn("pendingTip", self.app.list_trees(group=group, compact=True, names_only=True)[0])

    def test_old_git_read_cannot_delay_or_relabel_a_new_inventory(self) -> None:
        # Arrange
        self._names()
        reading, release = Event(), Event()
        with patch("worktrees.heads", self._hold_tips(reading, release)), ThreadPoolExecutor(2) as pool:
            stale = pool.submit(self.app.trees.labels, self.group)
            self.assertTrue(reading.wait(5))
            self.git("worktree", "add", "-q", "-b", "appeared", str(self.linked))
            sut = self._names

            # Act
            current = pool.submit(sut)

            # Assert
            try:
                _, linked = current.result(timeout=5)
                self.assertEqual(linked["label"], "appeared")
                self.assertEqual(self.app.selected_checkout(linked["id"]).root, self.linked)
            finally:
                release.set()
            self.assertEqual(stale.result(timeout=5), {})
            self.assertEqual(self.app.trees.labels(self.group)[linked["id"]]["subject"], "Change")

    def test_moved_worktree_loses_its_earlier_registration_before_the_first_count(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "--detach", str(self.linked))
        _, original = self._names()
        moved = self.home.parent / "moved"
        self.git("worktree", "move", str(self.linked), str(moved))
        sut = self._names

        # Act
        _, current = sut()

        # Assert
        self.assertEqual(current["location"], str(moved))
        self.assertIsNone(self.app.trees.get(original["id"]))
        self.assertEqual(self.app.selected_checkout(current["id"]).root, moved)

    def test_graph_in_another_window_cannot_block_or_overwrite_a_newer_branch(self) -> None:
        # Arrange
        reading, release = Event(), Event()
        with patch("worktrees.heads", self._hold_tips(reading, release)), ThreadPoolExecutor(2) as pool:
            graph = pool.submit(self.app.trees.in_project, self.group)
            self.assertTrue(reading.wait(5))
            self.git("switch", "-q", "-c", "switched")
            sut = self._names

            # Act
            current = pool.submit(sut)

            # Assert
            try:
                row, = current.result(timeout=5)
                self.assertEqual(row["binding"], "switched")
            finally:
                release.set()
            self.assertEqual(graph.result(timeout=5)[0]["id"], row["id"])
            recent = self.app.trees.recent(self.group)
            assert recent is not None
            self.assertEqual(recent[0]["binding"], "switched")

    def test_a_replacement_directory_cannot_be_opened_by_a_prepared_id(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "--detach", str(self.linked))
        _, original = self._names()
        previous = self.home.parent / "original"
        self.linked.rename(previous)
        shutil.copytree(previous, self.linked)
        sut = self.app.selected_checkout

        # Act
        with self.assertRaisesRegex(ReviewError, "replaced"):
            sut(original["id"])

        # Assert
        _, replacement = self._names()
        self.assertNotEqual(original["id"], replacement["id"])

    def test_discovery_requires_reciprocal_pointers_even_when_git_is_deferred(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "--detach", str(self.linked))
        store = Checkout.locate(self.linked).store
        wrong = self.home.parent / "wrong"
        wrong.mkdir()
        (wrong / ".git").write_text("gitdir: " + str(self.other / ".git"), encoding="utf-8")
        (store / "gitdir").write_text(str(wrong / ".git"), encoding="utf-8")
        sut = self._names

        # Act
        primary, = sut()

        # Assert
        self.assertTrue(primary["primary"])
        self.assertEqual(primary["location"], str(self.repo))

    def test_linked_head_file_is_rejected_before_reading_its_label(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "--detach", str(self.linked))
        os.link(Checkout.locate(self.linked).store / "HEAD", self.home.parent / "second-name")
        sut = self._names

        # Act
        primary, = sut()

        # Assert
        self.assertTrue(primary["primary"])
        self.assertEqual(self.app.trees.registered_ids(self.group), [primary["id"]])

    def test_a_prepared_id_still_checks_git_settings_before_reading_content(self) -> None:
        # Arrange
        row, = self._names()
        self.file(".gitattributes", "*.py filter=unsafe\n")
        self.file("math.py", "edited\n")
        self.git("config", "filter.unsafe.clean", "echo invoked > unexpected-filter")
        sut = self.app.current

        # Act
        result = sut(row["id"], True)

        # Assert
        assert result is not None
        self.assertEqual(result["state"], "unavailable")
        self.assertIn("filter", str(result["reason"]))
        self.assertNotIn("model", result)
        self.assertFalse((self.repo / "unexpected-filter").exists())


class InventoryBrowserTests(InventoryCase):
    def setUp(self) -> None:
        self.expect, playwright, binary = self.browser_tools()
        super().setUp()
        self.app.preferences.update("landing", "repos")
        pw = self.enterContext(playwright())
        browser = self.enterContext(closing(pw.chromium.launch(executable_path=binary)))
        self.page = browser.new_page(viewport={"width": 1160, "height": 720}, reduced_motion="reduce")
        self.page.set_default_timeout(8000)
        self.errors: list[str] = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto(self.app.origin + "/#" + self.app.token)
        self.find = self.page.locator
        self.card = self.find(".repoCard").filter(has_text=self.repo.name)
        self.expect(self.card).to_be_visible()

    def tearDown(self) -> None:
        self.assertEqual(self.errors, [])

    def _slow_counts(self, requests: list[str], started: list[Event], release: list[Event]) -> None:
        for number in range(4):
            self.git("worktree", "add", "-q", "-b", f"feature-{number}", str(self.home.parent / f"tree-{number}"))
        self.page.add_init_script("window.setInterval=()=>0")
        self.page.reload()
        current, lock = self.app.current, Lock()

        def delayed(identity: str, detail: bool, known: str | None = None, *, force: bool = False,
                    scope: str = "saved", partial: bool = False) -> dict[str, object] | None:
            with lock:
                index = len(requests)
                requests.append(identity)
            if index < len(started):
                started[index].set()
                release[index].wait(10)
            return current(identity, detail, known, force=force, scope=scope, partial=partial)

        self.enterContext(patch.object(self.app, "current", delayed))
        for event in release:
            self.addCleanup(event.set)
        self.card.click()
        self.assertTrue(started[2].wait(5))
        release[0].set()
        self.assertTrue(started[3].wait(5))

    def test_discovery_during_a_slow_poll_does_not_starve_unchecked_branches(self) -> None:
        # Arrange
        requests: list[str] = []
        started = [Event(), Event(), Event(), Event(), Event()]
        release = [Event(), Event(), Event(), Event(), Event()]
        with patch("local_watch._kernel", None), patch("local_watch.LinuxWatch", side_effect=OSError):
            self._slow_counts(requests, started, release)
            with self.page.expect_response("**/api/repositories/*/worktrees") as refreshed:
                self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            refreshed.value.json()
            sut = release[1].set

            # Act
            sut()

            # Assert
            self.assertTrue(started[4].wait(5))
            self.assertEqual(len(set(requests)), 5)
            release[2].set()
            release[3].set()
            release[4].set()
            self.expect(self.find(".watchRow[data-state=clean]")).to_have_count(5)

    def test_branch_appears_when_git_finishes_attaching_a_visible_checkout(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "--detach", str(self.linked))
        held: list[Route] = []
        self.page.route("**/api/repositories/*/titles", lambda route: held.append(route))
        self.page.route("**/api/worktrees/*", lambda route: held.append(route))
        self.card.click()
        self.expect(self.find(".watchRow").filter(has_text="Detached HEAD")).to_be_visible()
        sut = self.git

        # Act
        sut("-C", str(self.linked), "switch", "-q", "-c", "attached")

        # Assert
        row = self.find(".watchRow").filter(has_text="attached")
        self.expect(row).to_be_visible()
        self.expect(row.locator(".watchHint")).to_have_text(str(self.linked))
        self.expect(self.find(".watchRow")).to_have_count(2)
        self.assertGreaterEqual(len(held), 2)
        row.click()
        self.expect(self.find("#liveBranch")).to_have_text("attached")

    def test_direct_click_can_open_the_diff_before_git_lists_the_tips(self) -> None:
        # Arrange
        self.file("math.py", "ready to review\n")
        reading, release = Event(), Event()
        with patch("worktrees.heads", self._hold_tips(reading, release)), ExitStack() as cleanup:
            cleanup.callback(release.set)
            self.card.evaluate("card=>card.click()")
            self.assertTrue(reading.wait(5))
            sut = self.find(".watchRow")

            # Act
            sut.click()

            # Assert
            self.expect(self.find("#diffPanes")).to_contain_text("ready to review")

    def test_prepared_card_shows_its_rows_during_the_click_without_a_second_request(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "-b", "first", str(self.linked))
        requests: list[Route] = []
        self.page.route("**/api/repositories/*/worktrees", lambda route: self._record(route, requests))
        with self.page.expect_response("**/api/repositories/*/worktrees") as response:
            self.card.hover()
        response.value.finished()
        self.assertFalse(self.app.watches)
        self.assertEqual(self.app.trees.registered_ids(project_id(self.other / ".git")), [])
        self.expect(self.find(".watchRow")).to_have_count(0)
        sut = self.card

        # Act
        visible: int = sut.evaluate("""async card=>{
            await new Promise(requestAnimationFrame);
            card.click();
            return Array.from(document.querySelectorAll('.watchRow')).filter(row=>row.getClientRects().length).length;
        }""")

        # Assert
        self.assertEqual(visible, 2)
        self.assertEqual(len(requests), 1)
        self.expect(self.find(".watchRow").filter(has_text="first")).to_be_visible()

    def _record(self, route: Route, requests: list[Route]) -> None:
        requests.append(route)
        route.continue_()

    def test_focusing_a_card_prepares_only_names_without_background_git_reads(self) -> None:
        # Arrange
        with patch("worktrees.LiveRepo") as git:
            sut = self.card

            # Act
            with self.page.expect_response("**/api/repositories/*/worktrees"):
                sut.focus()

            # Assert
            git.assert_not_called()
            self.assertFalse(self.app.watches)
            self.expect(self.find("#repoList")).to_be_visible()
            self.assertEqual(len(self.app.trees.registered_ids(self.group)), 1)
            self.assertEqual(self.app.trees.registered_ids(project_id(self.other / ".git")), [])

    def test_a_late_commit_title_does_not_move_the_next_branch_under_the_pointer(self) -> None:
        # Arrange
        self.git("worktree", "add", "-q", "-b", "second", str(self.linked))
        held: list[Route] = []
        self.page.route("**/api/repositories/*/titles", lambda route: held.append(route))
        with self.page.expect_request("**/api/repositories/*/titles"):
            self.card.click()
        second = self.find(".watchRow").nth(1)
        self.expect(second).to_be_visible()
        self.expect(self.find(".treeCommit:visible")).to_have_count(0)
        top: int = second.evaluate("row=>row.getBoundingClientRect().top")
        sut = held[0]

        # Act
        sut.continue_()

        # Assert
        self.expect(self.find(".treeCommit:visible")).to_have_count(2)
        self.assertEqual(second.evaluate("row=>row.getBoundingClientRect().top"), top)

    @unittest.skipUnless(os.name == "nt" or sys.platform == "linux", "Requires native directory notifications")
    def test_spawn_is_visible_without_polling_while_every_title_and_count_is_pending(self) -> None:
        # Arrange
        self.page.add_init_script("window.setInterval=()=>0")
        self.page.reload()
        held: list[Route] = []
        self.page.route("**/api/repositories/*/titles", lambda route: held.append(route))
        self.page.route("**/api/worktrees/*", lambda route: held.append(route))
        with (self.page.expect_request("**/api/repositories/*/wait"),
              self.page.expect_request("**/api/repositories/*/titles"),
              self.page.expect_request("**/api/worktrees/*")):
            self.card.click()
        self.expect(self.find(".watchIssue")).to_have_text("Checking…")
        sut = self.git

        # Act
        sut("worktree", "add", "-q", "-b", "fresh", str(self.linked))

        # Assert
        new = self.find(".watchRow").filter(has_text="fresh")
        self.expect(new).to_be_visible()
        self.expect(new.locator(".watchHint")).to_have_text(str(self.linked))
        new.click()
        self.expect(self.find("#liveBranch")).to_have_text("fresh")
        self.expect(self.find("#waitingPanel")).to_contain_text("No changes")
        self.assertGreaterEqual(len(held), 2)

    def test_adding_a_story_before_labels_arrive_uses_the_actual_commit(self) -> None:
        # Arrange
        held: list[Route] = []
        self.page.route("**/api/repositories/*/titles", lambda route: held.append(route))
        oid = self.git("rev-parse", "HEAD").decode().strip()
        with self.page.expect_request("**/api/repositories/*/titles"):
            self.card.click()
        sut = self.find(".addToStory")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#sliceHint")).to_contain_text(oid[:8])
        self.expect(self.find("#saveSlice")).to_be_enabled()
        self.find("#storyName").fill("While loading")
        self.find("#saveSlice").click()
        self.expect(self.find(".sliceMeta strong")).to_have_text(self.repo.name)

    def test_initial_labels_do_not_reload_commit_history(self) -> None:
        # Arrange
        self.page.add_init_script("window.setInterval=()=>0")
        self.page.reload()
        self.file("draft.md", "working\n")
        held: list[Route] = []
        graphs: list[Route] = []
        self.page.route("**/api/repositories/*/titles", lambda route: held.append(route))
        self.page.route("**/api/repositories/*/wait", lambda route: route.fulfill(body="null"))
        self.page.route("**/api/graph", lambda route: self._record(route, graphs))
        with self.page.expect_request("**/api/repositories/*/titles"):
            self.card.click()
        self.find("#commitsTab").click()
        self.expect(self.find(".commitTitle")).to_have_text(["Change", "Base"])
        self.expect(self.find(".watchRow")).to_be_visible()
        sut = held[0]

        # Act
        sut.continue_()

        # Assert
        self.expect(self.find(".treeCommit .watchLabel")).to_have_text("Change")
        self.expect(self.find(".commitTitle")).to_have_text(["Change", "Base"])
        self.assertEqual(len(graphs), 1)
