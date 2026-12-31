"""Repository selection, incremental membership and scoped session registrations."""
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import shutil
from threading import Event
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import fetch, running
from test_stories import post
from dashboard import Dashboard
from live_git import LiveRepo, Memo, scan
from review.preferences import Preferences
from startup.desktop import discover
from worktrees import Record, Worktrees, heads, project_id


class RepositoryTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.other = self.home.parent / "other" / self.repo.name
        shutil.copytree(self.repo, self.other)
        self.first_group = project_id(self.store)
        self.other_group = project_id(self.other / ".git")
        self.app = Dashboard(roots=[self.repo, self.other], preferences=self.home / "prefs.json")
        self.addCleanup(self.app.server_close)

    def test_default_discovery_skips_non_checkout_folders_and_keeps_linked_roots(self) -> None:
        # Arrange
        projects = self.home / "Documents" / "Codex"
        project = projects / "first"
        shutil.copytree(self.repo, project)
        (projects / "notes").mkdir()
        (projects / "notes" / "inside").mkdir()
        (projects / "notes" / "inside" / ".git").mkdir()
        (projects / "notes.txt").write_text("a file", encoding="utf-8")
        linked = self.home / ".codex" / "worktrees" / "session" / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        sut = discover
        with patch.object(Path, "home", return_value=self.home), patch.object(Path, "cwd", return_value=self.repo):

            # Act
            paths = list(sut())

            # Assert
            self.assertEqual(paths, [self.repo, project, linked])

    def test_catalog_only_reads_repository_identities(self) -> None:
        # Arrange
        linked = self.home.parent / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        blank = self.home.parent / "blank"
        (blank / ".git").mkdir(parents=True)
        trees = Worktrees([self.repo, linked, self.other, blank])
        sut = trees.repositories
        with patch("worktrees.LiveRepo") as git, patch("worktrees.siblings") as checkouts:

            # Act
            projects = sut()

            # Assert
            self.assertCountEqual(projects, [
                dict(group=self.first_group, project=self.repo.name, location=str(self.repo)),
                dict(group=self.other_group, project=self.repo.name, location=str(self.other))])
            git.assert_not_called()
            checkouts.assert_not_called()

    def test_worktree_names_do_not_wait_for_commit_titles_or_change_watches(self) -> None:
        # Arrange
        self.app.repositories()
        sut = self.app.list_trees
        with patch("worktrees.commit_titles") as history, patch.object(self.app, "watch") as watch:

            # Act
            row, = sut(group=self.first_group, compact=True)

            # Assert
            self.assertEqual(row["location"], str(self.repo))
            self.assertTrue(row["oid"])
            self.assertTrue(row["stale"])
            self.assertEqual(row["subject"], "")
            self.assertIsNone(row["committed"])
            history.assert_not_called()
            watch.assert_not_called()

    def test_selecting_one_repository_never_rediscovers_roots_or_scans_a_neighbor(self) -> None:
        # Arrange
        self.app.repositories()
        sut = self.app.list_trees
        with patch.object(self.app.trees, "roots") as roots, patch("worktrees.heads", wraps=heads) as read:

            # Act
            row, = sut(group=self.first_group, compact=True)

            # Assert
            roots.assert_not_called()
            read.assert_called_once()
            self.assertEqual(read.call_args.args[0].root, self.repo)
            self.assertEqual(row["group"], self.first_group)
            self.assertEqual(self.app.selected_checkout(row["id"]).root, self.repo)

    def test_scoped_refresh_detects_new_linked_checkout_before_the_cache_expires(self) -> None:
        # Arrange
        self.app.repositories()
        self.app.list_trees(group=self.first_group, compact=True)
        linked = self.home.parent / "new"
        self.git("worktree", "add", "-q", "-b", "new-branch", str(linked))
        sut = self.app.list_trees

        # Act
        main, added = sut(group=self.first_group, compact=True)

        # Assert
        self.assertTrue(main["primary"])
        self.assertEqual(added["label"], "new-branch")
        self.assertEqual(added["location"], str(linked))
        self.assertEqual(self.app.selected_checkout(added["id"]).root, linked)

    def test_moved_checkout_is_rediscovered_before_its_first_count(self) -> None:
        # Arrange
        original = self.home.parent / "original"
        moved = self.home.parent / "moved"
        self.git("worktree", "add", "-q", "--detach", str(original))
        self.app.repositories()
        _, old = self.app.list_trees(group=self.first_group, compact=True)
        self.git("worktree", "move", str(original), str(moved))
        sut = self.app.list_trees

        # Act
        _, new = sut(group=self.first_group, compact=True)

        # Assert
        self.assertEqual(new["location"], str(moved))
        self.assertIsNone(self.app.trees.get(old["id"]))
        self.assertEqual(self.app.selected_checkout(new["id"]).root, moved)

    def test_removal_drops_only_the_missing_checkout_and_its_watch(self) -> None:
        # Arrange
        linked = self.home.parent / "removed"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        self.app.repositories()
        _, added = self.app.list_trees(group=self.first_group)
        other, = self.app.list_trees(group=self.other_group)
        self.app.current(added["id"], False)
        self.app.current(other["id"], False)
        self.git("worktree", "remove", str(linked))
        sut = self.app.list_trees

        # Act
        main, = sut(group=self.first_group, compact=True)

        # Assert
        self.assertTrue(main["primary"])
        self.assertNotIn(added["id"], self.app.watches)
        self.assertIsNone(self.app.trees.get(added["id"]))
        self.assertIn(other["id"], self.app.watches)
        self.assertEqual(self.app.selected_checkout(other["id"]).root, self.other)

    def test_a_busy_removed_worktree_cannot_delay_its_replacement(self) -> None:
        # Arrange
        linked = self.home.parent / "outgoing"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        self.app.repositories()
        _, removed = self.app.list_trees(group=self.first_group)
        self.app.current(removed["id"], False)
        self.git("worktree", "remove", str(linked))
        new = self.home.parent / "incoming"
        self.git("worktree", "add", "-q", "-b", "incoming", str(new))
        with ThreadPoolExecutor(1) as pool, self.app.worktree_lock(removed["id"]):
            sut = self.app.list_trees

            # Act
            result = pool.submit(sut, group=self.first_group, compact=True)

            # Assert
            self.assertEqual(result.result(timeout=5)[1]["location"], str(new))
            self.assertIsNone(self.app.trees.get(removed["id"]))
        self.app.repositories()
        self.assertNotIn(removed["id"], self.app.watches)

    def _delay_count(self, entered: Event, release: Event) -> Callable[..., dict[str, object]]:
        def delayed(record: Record, *, detail: bool, memo: Memo, known: str | None,
                    scope: str, changes: set[str] | None) -> dict[str, object]:
            result = scan(record, detail=detail, memo=memo, known=known, scope=scope, changes=changes)
            if not detail:
                entered.set()
                release.wait(12)
            return result

        return delayed

    def _reserve_other_readers(self, stack: ExitStack) -> None:
        for _ in range(self.app.reader_limit - 1):
            stack.enter_context(self.app.readers)

    def test_open_diff_bypasses_busy_counts_and_keeps_the_newer_save(self) -> None:
        # Arrange
        self.app.repositories()
        row, = self.app.list_trees(group=self.first_group)
        key = row["id"]
        entered, release = Event(), Event()
        delayed = self._delay_count(entered, release)
        with patch("dashboard.scan", delayed), ThreadPoolExecutor(2) as pool, ExitStack() as readers:
            self._reserve_other_readers(readers)
            count = pool.submit(self.app.current, key, False)
            self.assertTrue(entered.wait(5))
            self.file("math.py", "saved while counting\n")
            sut = self.app.current

            # Act
            opening = pool.submit(sut, key, True)

            # Assert
            try:
                fresh = opening.result(timeout=5)
                assert fresh is not None
                self.assertIn("saved while counting", str(fresh["model"]))
            finally:
                release.set()
            old = count.result(timeout=5)
            assert old is not None
            self.assertEqual(old["state"], "clean")
            self.assertEqual(self.app.cache[key]["version"], fresh["version"])
            self.assertNotIn("model", self.app.cache[key])
            self.assertNotIn(key, self.app.in_flight)

    def test_removal_during_a_count_discards_the_late_result(self) -> None:
        # Arrange
        linked = self.home.parent / "departing"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        self.app.repositories()
        _, row = self.app.list_trees(group=self.first_group)
        key = row["id"]
        entered, release = Event(), Event()
        delayed = self._delay_count(entered, release)
        with patch("dashboard.scan", delayed), ThreadPoolExecutor(1) as pool:
            count = pool.submit(self.app.current, key, False)
            self.assertTrue(entered.wait(5))
            self.git("worktree", "remove", str(linked))
            sut = self.app.list_trees

            # Act
            main, = sut(group=self.first_group, compact=True)

            # Assert
            release.set()
            self.assertTrue(main["primary"])
            self.assertIsNone(count.result(timeout=5))
            self.assertNotIn(key, self.app.watches)
            self.assertNotIn(key, self.app.cache)
            self.assertNotIn(key, self.app.hints)
            self.assertNotIn(key, self.app.in_flight)

    def _delay_other(self, entered: Event, release: Event) -> Callable[[LiveRepo], dict[Path, str]]:
        def delay_other(repo: LiveRepo) -> dict[Path, str]:
            if repo.root == self.other:
                entered.set()
                release.wait(10)
            return heads(repo)

        return delay_other

    def test_slow_git_read_in_another_window_does_not_serialize_discovery(self) -> None:
        # Arrange
        self.app.repositories()
        entered, release = Event(), Event()
        delayed = self._delay_other(entered, release)
        with patch("worktrees.heads", delayed), ThreadPoolExecutor(2) as pool:
            other = pool.submit(self.app.trees.in_project, self.other_group)
            self.assertTrue(entered.wait(5))
            sut = self.app.trees.in_project

            # Act
            selected = pool.submit(sut, self.first_group)

            # Assert
            try:
                self.assertEqual(selected.result(timeout=5)[0]["location"], str(self.repo))
            finally:
                release.set()
            self.assertEqual(other.result()[0]["location"], str(self.other))

    def test_only_registered_repository_ids_are_accepted_by_authenticated_routes(self) -> None:
        # Arrange
        path = "repositories/" + self.first_group + "/worktrees"
        with running(self.app) as app:
            self.assertEqual(fetch(app, "repositories", token="wrong")[0], 403)
            self.assertEqual(fetch(app, path)[0], 404)
            self.assertEqual(fetch(app, "repositories")[0], 200)
            self.assertEqual(fetch(app, path, token="wrong")[0], 403)
            self.assertEqual(fetch(app, path, "POST")[0], 404)
            self.assertEqual(fetch(app, "repositories/../worktrees")[0], 404)
            sut = fetch

            # Act
            status, rows = sut(app, path)

            # Assert
            self.assertEqual(status, 200)
            assert isinstance(rows, list)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["location"], str(self.repo))

    def test_list_waits_require_a_session_and_registered_targets(self) -> None:
        # Arrange
        route = "repositories/" + self.first_group + "/wait"
        with running(self.app) as app:
            self.assertEqual(fetch(app, route, token="wrong")[0], 403)
            self.assertEqual(fetch(app, route)[0], 404)
            self.assertEqual(fetch(app, "stories/wait", "POST", token="wrong")[0], 403)
            self.assertEqual(post(app, ["../outside"], path="/api/stories/wait")[0], 400)
            self.assertEqual(post(app, ["0" * 16] * 25, path="/api/stories/wait")[0], 400)
            self.assertEqual(post(app, ["0" * 16], path="/api/stories/wait"), (200, None))
            app.repositories()
            sut = fetch

            # Act
            result = sut(app, route)

            # Assert
            self.assertEqual(result, (200, None))
            self.assertFalse(app.watches)

    def test_labels_are_batched_and_cached_for_the_selected_repository_only(self) -> None:
        # Arrange
        self.app.repositories()
        self.git("worktree", "add", "-q", "--detach", str(self.home.parent / "same-tip"))
        main, _ = self.app.list_trees(group=self.first_group)
        self.app.list_trees(group=self.other_group)
        sut = self.app.trees.titles

        # Act
        labels = sut(self.first_group)

        # Assert
        self.assertEqual(len(labels), 1)
        self.assertEqual(labels[main["oid"]][1], "Change")
        first = self.app.trees.recent(self.first_group)
        other = self.app.trees.recent(self.other_group)
        assert first is not None and other is not None
        self.assertEqual(first[1]["subject"], "Change")
        self.assertEqual(other[0]["subject"], "")
        with patch("worktrees.commit_titles") as read:
            self.assertEqual(self.app.trees.titles(self.first_group), labels)
            read.assert_not_called()

    def test_old_combined_view_restores_repositories_and_keeps_explicit_clean_filter(self) -> None:
        # Arrange
        path = self.home.parent / "old.json"
        path.write_text('{"landing":"all","sort":"repo","hideClean":true}', encoding="utf-8")
        sut = Preferences

        # Act
        settings = sut(path)

        # Assert
        self.assertEqual(settings.values, dict(landing="repos", sort="newest", hideClean=True))
