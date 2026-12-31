"""Exercise saved repositories and picker-authorized imports across real app sessions."""
from __future__ import annotations

from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import os
from pathlib import Path
import shutil
import sqlite3
from threading import Event
from typing import TYPE_CHECKING
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import fetch, running
from test_stories import post
from dashboard import Dashboard
from live_git import Checkout, LiveRepo
from local_git import ReviewError
from worktrees import project_id

if TYPE_CHECKING:
    from test_dashboard import Page


class RepositoryFolderTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.preferences = self.home / "PeekCub" / "preferences.json"
        self.library = self.preferences.with_name("repositories.sqlite3")
        self.folder = self.home.parent / "Projects"
        self.one = self.folder / "First"
        self.two = self.folder / "Team" / "Second"
        shutil.copytree(self.repo, self.one)
        shutil.copytree(self.repo, self.two)
        self.first = project_id(self.one / ".git")
        self.second = project_id(self.two / ".git")

    @contextmanager
    def _session(self, choice: Path) -> Generator[Dashboard, None, None]:
        with running(Dashboard(preferences=self.preferences)) as app:
            app.choose_checkout = lambda: choice
            yield app

    def _open(self, app: Dashboard) -> dict[str, object]:
        status, result = fetch(app, "open", "POST")
        self.assertEqual(status, 200)
        assert isinstance(result, dict)
        return result

    def _selection(self, app: Dashboard, *groups: str) -> dict[str, object]:
        preview = self._open(app)
        return dict(ticket=preview["ticket"], groups=list(groups))

    def _delay_validation(self, entered: Event, release: Event) -> Callable[[Checkout], LiveRepo]:
        def delayed(checkout: Checkout) -> LiveRepo:
            entered.set()
            release.wait(12)
            return LiveRepo(checkout)

        return delayed

    @contextmanager
    def _linked_folder(self, path: Path) -> Generator[None, None, None]:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.repo), str(path))
        else:
            path.symlink_to(self.repo, target_is_directory=True)
        try:
            yield
        finally:
            if os.name == "nt":
                path.rmdir()
            else:
                path.unlink()

    @contextmanager
    def _reject_second_insert(self) -> Generator[None, None, None]:
        with closing(sqlite3.connect(self.library)) as db:
            db.execute("""CREATE TRIGGER simulate_failure BEFORE INSERT ON repositories
                          WHEN (SELECT COUNT(*) FROM repositories) > 1
                          BEGIN SELECT RAISE(ABORT, 'cannot write'); END""")
            try:
                yield
            finally:
                db.execute("DROP TRIGGER simulate_failure")

    @contextmanager
    def _browser(self, app: Dashboard) -> Generator[Page, None, None]:
        self.expect, playwright, binary = self.browser_tools()
        app.preferences.update("landing", "repos")
        with playwright() as pw, closing(pw.chromium.launch(executable_path=binary)) as browser:
            page = browser.new_page(viewport={"width": 1080, "height": 700})
            page.set_default_timeout(8000)
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(app.origin + "/#" + app.token)
            self.expect(page.locator("#openRepo")).to_be_visible()
            yield page
            self.assertFalse(errors, errors)

    def test_parent_picker_adds_selected_matches_and_distinguishes_same_name_repositories(self) -> None:
        # Arrange
        other = self.folder / "Team" / "First"
        shutil.copytree(self.repo, other)
        with self._session(self.folder) as app, self._browser(app) as page:
            find = page.locator
            page.keyboard.press("Control+o")
            self.expect(find(".repositoryChoice")).to_have_count(3)
            find("#selectRepositories").uncheck()
            find("#filterRepositories").fill("First")
            self.expect(find(".repositoryChoice:visible")).to_have_count(2)
            find("#selectRepositories").check()
            sut = find("#applyRepositories")
            self.expect(sut).to_have_text("Add 2 repositories")

            # Act
            sut.click()

            # Assert
            self.expect(find("#repositoryDialog")).to_be_hidden()
            self.expect(find(".repoCard .repoName")).to_have_text(["First", "First"])
            self.expect(find(".repoCard .repoLocation")).to_have_text([str(self.one), str(other)])
            self.expect(find(".repoTitle [data-icon=bookmark]:visible")).to_have_count(2)
            self.expect(find(".watchRow")).to_have_count(0)
        with Dashboard(preferences=self.preferences) as reopened:
            self.assertEqual(len(reopened.repositories()), 2)

    def test_dismissing_a_parent_preview_on_a_small_screen_keeps_only_the_existing_choice(self) -> None:
        # Arrange
        with self._session(self.folder) as app:
            app.trees.include(self.one)
            with self._browser(app) as page:
                page.set_viewport_size({"width": 320, "height": 640})
                page.locator("#openRepo").click()
                saved = page.locator(".repositoryChoice").filter(has_text="First")
                self.expect(saved.locator("input")).to_be_disabled()
                self.expect(saved.locator(".alreadySaved")).to_have_text("Saved")
                self.expect(page.locator("#applyRepositories")).to_be_in_viewport(ratio=1)
                self.expect(page.locator("#applyRepositories")).to_have_text("Add 1 repository")
                sut = page.keyboard

                # Act
                sut.press("Escape")

                # Assert
                self.expect(page.locator("#repositoryDialog")).to_be_hidden()
                self.expect(page.locator("#openRepo")).to_be_focused()
                self.expect(page.locator(".repoCard .repoName")).to_have_text("First")
                self.assertEqual(len(app.trees.saved()), 1)

    def test_saved_dialog_forgets_only_the_selected_repository_and_preserves_files(self) -> None:
        # Arrange
        with self._session(self.folder) as app:
            app.trees.include(self.one)
            app.trees.include(self.two)
            with self._browser(app) as page:
                find = page.locator
                find("#savedRepos").click()
                self.expect(find("#applyRepositories")).to_be_disabled()
                find(".repositoryChoice").filter(has_text="First").click()
                sut = find("#applyRepositories")
                self.expect(sut).to_have_text("Forget 1 repository")

                # Act
                sut.click()

                # Assert
                self.expect(find("#repositoryDialog")).to_be_hidden()
                self.expect(find(".repoCard .repoName")).to_have_text("Second")
                self.assertTrue((self.one / ".git" / "HEAD").is_file())
        with Dashboard(preferences=self.preferences) as reopened:
            saved, = reopened.repositories()
            self.assertEqual(saved["group"], self.second)

    def test_picker_repository_survives_restart_and_display_settings_changes(self) -> None:
        # Arrange
        with self._session(self.one) as app:
            picked = self._open(app)
            self.assertTrue(app.preferences.update("theme", "light"))
            self.assertEqual(self._open(app), picked)
        with Dashboard(preferences=self.preferences) as reopened:
            sut = reopened.repositories

            # Act
            rows = sut()

            # Assert
            self.assertEqual(rows, [picked])
            self.assertEqual(reopened.preferences.values["theme"], "light")
            self.assertNotIn(str(self.one), self.preferences.read_text(encoding="utf-8"))
            self.assertEqual(reopened.list_trees(group=self.first)[0]["location"], str(self.one))

    def test_linked_choice_remembers_the_primary_even_after_the_linked_worktree_is_removed(self) -> None:
        # Arrange
        linked = self.home.parent / "temporary"
        self.git("-C", str(self.one), "worktree", "add", "-q", "--detach", str(linked))
        with self._session(linked) as app:
            self.assertEqual(self._open(app)["location"], str(self.one))
        self.git("-C", str(self.one), "worktree", "remove", str(linked))
        with Dashboard(preferences=self.preferences) as reopened:
            sut = reopened.repositories

            # Act
            row, = sut()

            # Assert
            self.assertEqual(row["group"], self.first)
            self.assertEqual(row["location"], str(self.one))

    def test_preview_is_metadata_only_and_does_not_save_anything(self) -> None:
        # Arrange
        (self.folder / "not a repo" / ".git").mkdir(parents=True)
        (self.folder / "notes.txt").write_text("plain text", encoding="utf-8")
        self.git("-C", str(self.one), "worktree", "add", "-q", "--detach", str(self.folder / "linked"))
        shutil.copytree(self.repo, self.one / "nested checkout")
        with self._session(self.folder) as app, patch("review.repositories.LiveRepo") as git:
            sut = self._open

            # Act
            preview = sut(app)

            # Assert
            git.assert_not_called()
            rows = preview["repositories"]
            assert isinstance(rows, list)
            self.assertCountEqual([row["group"] for row in rows], [self.first, self.second])
            self.assertEqual(app.repositories(), [])
            self.assertFalse(self.library.exists())

    def test_selected_subset_is_saved_once_and_unchecked_projects_stay_out(self) -> None:
        # Arrange
        with self._session(self.folder) as app:
            selection = self._selection(app, self.second, self.second)
            sut = post

            # Act
            status, result = sut(app, selection, path="/api/repositories/add")

            # Assert
            self.assertEqual(status, 200)
            assert isinstance(result, dict)
            self.assertEqual(result["skipped"], [])
            self.assertEqual(len(result["added"]), 1)
            self.assertEqual(self._open(app)["saved"], [self.second])
        with Dashboard(preferences=self.preferences) as reopened:
            row, = reopened.repositories()
            self.assertEqual(row["location"], str(self.two))

    def test_preview_skips_directory_links_to_external_repositories(self) -> None:
        # Arrange
        with self._linked_folder(self.folder / "external"), self._session(self.folder) as app:
            sut = self._open

            # Act
            preview = sut(app)

            # Assert
            rows = preview["repositories"]
            assert isinstance(rows, list)
            self.assertCountEqual([row["group"] for row in rows], [self.first, self.second])

    def test_failed_bulk_save_is_atomic_and_can_retry_the_same_selection(self) -> None:
        # Arrange
        with self._session(self.folder) as app:
            existing = app.trees.include(self.repo)
            selection = self._selection(app, self.first, self.second)
            path = "/api/repositories/add"
            with self._reject_second_insert():
                sut = post

                # Act
                status, response = sut(app, selection, path=path)

                # Assert
                self.assertEqual(status, 400)
                self.assertIn("saved repositories", str(response))
                self.assertEqual(app.repositories(), [existing])
                self.assertEqual(app.trees.saved(), [existing])
            self.assertEqual(post(app, selection, path=path)[0], 200)
            self.assertEqual(len(app.trees.saved()), 3)

    def test_an_existing_review_remains_available_while_importing_repositories(self) -> None:
        # Arrange
        entered, release = Event(), Event()
        delayed = self._delay_validation(entered, release)
        with self._session(self.folder) as app, ThreadPoolExecutor(2) as pool:
            known = app.trees.include(self.repo)
            tree, = app.list_trees(group=known["group"])
            selection = self._selection(app, self.first, self.second)
            with patch("review.repositories.LiveRepo", delayed):
                importing = pool.submit(post, app, selection, path="/api/repositories/add")
                self.assertTrue(entered.wait(5))
                sut = fetch

                # Act
                opening = pool.submit(sut, app, "worktrees/" + tree["id"] + "/view")

                # Assert
                try:
                    status, diff = opening.result(timeout=5)
                    self.assertEqual(status, 200)
                    assert isinstance(diff, dict)
                    self.assertEqual(diff["state"], "clean")
                    self.assertEqual(app.repositories(), [known])
                finally:
                    release.set()
                self.assertEqual(importing.result(timeout=5)[0], 200)

    def test_forgetting_an_automatic_project_removes_only_its_saved_status(self) -> None:
        # Arrange
        with running(Dashboard(roots=[self.one], preferences=self.preferences)) as app:
            row = app.trees.include(self.one)
            self.assertEqual(fetch(app, "repositories/saved", token="wrong")[0], 403)
            self.assertEqual(fetch(app, "repositories/forget", "POST", token="wrong")[0], 403)
            self.assertEqual(post(app, {"groups": [str(self.one)]}, path="/api/repositories/forget")[0], 400)
            self.assertEqual(app.trees.saved(), [row])
            sut = post

            # Act
            status, result = sut(app, {"groups": [self.first]}, path="/api/repositories/forget")

            # Assert
            self.assertEqual(status, 200)
            self.assertEqual(result, {"repositories": [row], "saved": []})
            self.assertFalse(app.trees.saved())

    def test_another_window_can_add_without_replacing_saved_folders(self) -> None:
        # Arrange
        with self._session(self.one) as first, self._session(self.two) as second:
            self.assertEqual(second.repositories(), [])
            self._open(first)
            sut = self._open

            # Act
            sut(second)

            # Assert
            self.assertCountEqual([row["group"] for row in first.repositories()], [self.first, self.second])
            self.assertEqual(first.repositories(), second.repositories())

    def test_saved_cards_stay_visible_and_reconnect_in_place(self) -> None:
        # Arrange
        with self._session(self.one) as first:
            self._open(first)
            first.trees.arrange(dict(group=self.first, favorite=True))
        moved = self.folder / "Offline"
        self.one.rename(moved)
        with self._session(self.two) as app, self._browser(app) as page:
            card = page.locator("#favoriteCards .repoCard")
            self.expect(card).to_contain_text("First")
            self.expect(card).to_contain_text("Unavailable")
            self.expect(card).to_be_disabled()
            self.assertFalse(app.trees.contains(self.first))
            sut = moved.rename

            # Act
            sut(self.one)

            # Assert
            self.expect(card).to_be_enabled(timeout=10000)
            self.expect(card).to_contain_text("Worktrees")
            self.expect(page.locator(".repoCard")).to_have_count(1)
            card.click()
            self.expect(page.locator(".watchRow")).to_be_visible()

    def test_unavailable_saved_root_can_return_without_readding_it(self) -> None:
        # Arrange
        with self._session(self.one) as app:
            self._open(app)
        moved = self.folder / "offline"
        self.one.rename(moved)
        with Dashboard(preferences=self.preferences) as reopened:
            offline, = reopened.repositories()
            self.assertTrue(offline["unavailable"])
            self.assertEqual(offline["group"], self.first)
            self.assertEqual(reopened.list_trees(), [])
            self.assertEqual(reopened.trees.saved()[0]["group"], self.first)
            moved.rename(self.one)
            sut = reopened.repositories

            # Act
            rows = sut()

            # Assert
            self.assertEqual(rows[0]["location"], str(self.one))

    def test_removed_or_replaced_preview_entry_cannot_register_a_different_checkout(self) -> None:
        # Arrange
        with self._session(self.folder) as app:
            selection = self._selection(app, self.first, self.second)
            self.one.rename(self.folder / "previous")
            shutil.copytree(self.repo, self.one)
            sut = post

            # Act
            status, response = sut(app, selection, path="/api/repositories/add")

            # Assert
            self.assertEqual(status, 200)
            assert isinstance(response, dict)
            self.assertEqual(response["skipped"], [str(self.one)])
            row, = app.repositories()
            self.assertEqual(row["group"], self.second)

    def test_add_accepts_only_opaque_ids_from_the_current_native_picker(self) -> None:
        # Arrange
        path = "/api/repositories/add"
        with self._session(self.folder) as app:
            expired = self._selection(app, self.first)
            current = self._selection(app, self.first)
            self.assertEqual(fetch(app, "repositories/add", "POST", token="invalid")[0], 403)
            self.assertEqual(fetch(app, "repositories/add")[0], 404)
            self.assertEqual(post(app, dict(current, groups=[str(self.repo)]), path=path)[0], 400)
            self.assertEqual(post(app, dict(current, groups=["0" * 32]), path=path)[0], 400)
            self.assertEqual(post(app, dict(current, root=str(self.repo)), path=path)[0], 400)
            sut = post

            # Act
            status, _ = sut(app, expired, path=path)

            # Assert
            self.assertEqual(status, 400)
            self.assertEqual(app.repositories(), [])
            self.assertFalse(self.library.exists())

    def test_forget_only_removes_saved_roots_and_keeps_repository_files_and_stories(self) -> None:
        # Arrange
        with self._session(self.folder) as app:
            selection = self._selection(app, self.first, self.second)
            self.assertEqual(post(app, selection, path="/api/repositories/add")[0], 200)
            item = app.stories.add(Checkout.locate(self.one), title="Keep this Story")
            tree = app.list_trees(group=self.first)[0]["id"]
            app.current(tree, False)
            sut = post

            # Act
            status, _ = sut(app, {"groups": [self.first]}, path="/api/repositories/forget")

            # Assert
            self.assertEqual(status, 200)
            self.assertTrue((self.one / "math.py").exists())
            self.assertIsNone(app.trees.get(tree))
            self.assertNotIn(tree, app.watches)
        with Dashboard(preferences=self.preferences) as reopened:
            self.assertIsNotNone(reopened.stories.get(item["id"]))
            row, = reopened.repositories()
            self.assertEqual(row["location"], str(self.two))

    def test_explicit_roots_include_the_saved_list_without_duplicate_projects(self) -> None:
        # Arrange
        with self._session(self.one) as app:
            self._open(app)
        with Dashboard(roots=[self.two], preferences=self.preferences) as scoped:
            sut = scoped.repositories

            # Act
            rows = sut()

            # Assert
            self.assertCountEqual([row["group"] for row in rows], [self.first, self.second])
            self.assertEqual(scoped.trees.saved()[0]["location"], str(self.one))

    def test_database_failure_does_not_hide_automatically_discovered_folders(self) -> None:
        # Arrange
        self.library.parent.mkdir(parents=True)
        self.library.write_bytes(b"malformed storage")
        with Dashboard(roots=[self.two], preferences=self.preferences) as app:
            sut = app.repositories

            # Act
            row, = sut()

            # Assert
            self.assertEqual(row["location"], str(self.two))
            self.assertIn("saved repositories", app.trees.warning)
            with self.assertRaisesRegex(ReviewError, "saved repositories"):
                app.trees.include(self.one)
            self.assertNotIn(self.one, app.trees.selected)
            self.assertEqual(self.library.read_bytes(), b"malformed storage")
