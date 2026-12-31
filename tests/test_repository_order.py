"""Exercise favorites, custom ordering and their relationship to saved folders."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
from typing import TYPE_CHECKING, Final
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import fetch, running
from test_stories import post
from dashboard import Dashboard
from live_git import Checkout
from local_git import ReviewError
from review.repository_order import RepositoryOrder
from worktrees import project_id

if TYPE_CHECKING:
    from test_dashboard import Locator, Route

ORDER_PATH: Final = "/api/repositories/order"


class RepositoryOrderCase(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.preferences = self.home / "PeekCub" / "preferences.json"
        self.library = self.preferences.with_name("repositories.sqlite3")
        self.atlas = self._project("Atlas-Lib")
        self.birch = self._project("Birch")
        self.cedar = self._project("Cedar-Lib")
        self.dune = self._project("Dune")
        self.projects = [self.atlas, self.birch, self.cedar, self.dune]
        self.a, self.b, self.c, self.d = [project_id(root / ".git") for root in self.projects]
        self.original = [self.a, self.b, self.c, self.d]
        self.custom = [self.d, self.b, self.c, self.a]

    def _project(self, name: str) -> Path:
        return shutil.copytree(self.repo, self.home.parent / name)

    def _arranged(self) -> None:
        with Dashboard(preferences=self.preferences) as app:
            app.trees.remember([Checkout.locate(root) for root in self.projects])
            app.trees.arrange(dict(favorites=False, previous=self.original, groups=self.custom))
            app.trees.arrange(dict(group=self.c, favorite=True))
            app.trees.arrange(dict(group=self.d, favorite=True))


class RepositoryOrderTests(RepositoryOrderCase):
    def test_catalog_restores_both_orders_without_git_or_an_extra_request(self) -> None:
        # Arrange
        self._arranged()
        with running(Dashboard(preferences=self.preferences)) as app, patch("worktrees.LiveRepo") as git:
            sut = fetch

            # Act
            status, catalog = sut(app, "repositories", **{"X-PeekCub-Catalog": "1"})

            # Assert
            self.assertEqual(status, 200)
            assert isinstance(catalog, dict)
            self.assertEqual(catalog["layout"], {"favorites": [self.c, self.d], "order": self.custom})
            self.assertCountEqual(catalog["saved"], self.original)
            self.assertEqual(fetch(app, "repositories")[1], catalog["repositories"])
            git.assert_not_called()

    def test_opening_an_older_profile_preserves_saved_paths_until_the_first_edit(self) -> None:
        # Arrange
        self.library.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.library)) as db, db:
            db.execute("CREATE TABLE repositories(id TEXT PRIMARY KEY, root TEXT NOT NULL)")
            db.execute("INSERT INTO repositories VALUES(?, ?)", (self.a, str(self.atlas)))
        before = self.library.read_bytes()
        with Dashboard(preferences=self.preferences) as app:
            self.assertEqual(app.repositories()[0]["location"], str(self.atlas))
            self.assertEqual(self.library.read_bytes(), before)
            sut = app.trees.arrange

            # Act
            result = sut(dict(group=self.a, favorite=True))

            # Assert
            self.assertEqual(result, {"favorites": [self.a], "order": []})
        with Dashboard(preferences=self.preferences) as reopened:
            self.assertEqual(reopened.repositories()[0]["group"], self.a)
            self.assertEqual(reopened.trees.layout.favorites, (self.a,))

    def test_favoriting_an_automatic_project_does_not_expand_the_saved_list(self) -> None:
        # Arrange
        with running(Dashboard(roots=self.projects, preferences=self.preferences)) as app:
            app.repositories()
            sut = post

            # Act
            status, result = sut(app, dict(group=self.b, favorite=True), path=ORDER_PATH)

            # Assert
            self.assertEqual(status, 200)
            self.assertEqual(result, {"favorites": [self.b], "order": []})
            self.assertEqual(app.trees.saved(), [])
        with Dashboard(roots=[self.birch], preferences=self.preferences) as reopened:
            reopened.repositories()
            self.assertEqual(reopened.trees.layout.favorites, (self.b,))

    def test_reordering_visible_repositories_preserves_starred_and_unavailable_positions(self) -> None:
        # Arrange
        self._arranged()
        self.cedar.rename(self.home.parent / "Offline")
        with Dashboard(preferences=self.preferences) as app:
            self.assertEqual(len(app.repositories()), 4)
            sut = app.trees.arrange

            # Act
            result = sut(dict(favorites=False, previous=[self.b, self.a], groups=[self.a, self.b]))

            # Assert
            self.assertEqual(result, {"favorites": [self.c, self.d], "order": [self.d, self.a, self.c, self.b]})
        (self.home.parent / "Offline").rename(self.cedar)
        with Dashboard(preferences=self.preferences) as reopened:
            reopened.repositories()
            self.assertEqual(reopened.trees.layout, RepositoryOrder((self.c, self.d), (self.d, self.a, self.c, self.b)))

    def test_launch_with_paths_includes_all_saved_projects_and_their_preferences(self) -> None:
        # Arrange
        self._arranged()
        with running(Dashboard(roots=[self.dune, self.atlas], preferences=self.preferences)) as app:
            sut = fetch

            # Act
            _, catalog = sut(app, "repositories", **{"X-PeekCub-Catalog": "1"})

            # Assert
            assert isinstance(catalog, dict)
            self.assertEqual(catalog["layout"], {"favorites": [self.c, self.d], "order": self.custom})
            self.assertEqual(len(catalog["repositories"]), 4)
            self.assertCountEqual(catalog["saved"], self.original)

    def test_other_windows_can_add_stars_without_losing_an_existing_move(self) -> None:
        # Arrange
        self._arranged()
        with Dashboard(preferences=self.preferences) as first, Dashboard(preferences=self.preferences) as second:
            first.repositories()
            second.repositories()
            first.trees.arrange(dict(favorites=True, previous=[self.c, self.d], groups=[self.d, self.c]))
            sut = second.trees.arrange

            # Act
            result = sut(dict(group=self.b, favorite=True))

            # Assert
            self.assertEqual(result, {"favorites": [self.d, self.c, self.b], "order": self.custom})
            self.assertEqual(sut(dict(group=self.b, favorite=True)), result)

    def test_outdated_move_cannot_overwrite_a_newer_move(self) -> None:
        # Arrange
        self._arranged()
        with Dashboard(preferences=self.preferences) as app:
            app.repositories()
            app.trees.arrange(dict(favorites=True, previous=[self.c, self.d], groups=[self.d, self.c]))
            sut = app.trees.arrange

            # Act
            with self.assertRaisesRegex(ReviewError, "another window"):
                sut(dict(favorites=True, previous=[self.c, self.d], groups=[self.c, self.d]))

            # Assert
            self.assertEqual(app.trees.store.snapshot().layout.favorites, (self.d, self.c))

    def test_retrying_a_completed_move_does_not_report_a_conflict(self) -> None:
        # Arrange
        self._arranged()
        with Dashboard(preferences=self.preferences) as app:
            app.repositories()
            move = dict(favorites=True, previous=[self.c, self.d], groups=[self.d, self.c])
            app.trees.arrange(move)
            sut = app.trees.arrange

            # Act
            result = sut(move)

            # Assert
            self.assertEqual(result, {"favorites": [self.d, self.c], "order": self.custom})

    def test_forgetting_a_saved_folder_clears_only_its_star_and_position(self) -> None:
        # Arrange
        self._arranged()
        with Dashboard(preferences=self.preferences) as app:
            app.repositories()
            sut = app.trees.forget

            # Act
            sut([self.c])

            # Assert
            self.assertTrue(self.cedar.exists())
        with Dashboard(preferences=self.preferences) as reopened:
            self.assertEqual(len(reopened.repositories()), 3)
            self.assertEqual(reopened.trees.layout, RepositoryOrder((self.d,), (self.d, self.b, self.a)))

    def test_rejected_insert_rolls_back_positions_and_can_be_retried(self) -> None:
        # Arrange
        self._arranged()
        change = dict(favorites=True, previous=[self.c, self.d], groups=[self.d, self.c])
        with Dashboard(preferences=self.preferences) as app, closing(sqlite3.connect(self.library)) as db:
            app.repositories()
            db.execute("""CREATE TRIGGER simulate_failure BEFORE INSERT ON repository_order
                          WHEN NEW.position = 1 BEGIN SELECT RAISE(ABORT, 'cannot write'); END""")
            sut = app.trees.arrange

            # Act
            with self.assertRaisesRegex(ReviewError, "saved repositories"):
                sut(change)

            # Assert
            self.assertEqual(app.trees.store.snapshot().layout.favorites, (self.c, self.d))
            self.assertEqual(app.trees.layout.favorites, (self.c, self.d))
            db.execute("DROP TRIGGER simulate_failure")
            self.assertEqual(sut(change)["favorites"], [self.d, self.c])

    def test_order_endpoint_requires_known_ids_valid_permutations_and_the_current_tier(self) -> None:
        # Arrange
        self._arranged()
        with running(Dashboard(preferences=self.preferences)) as app:
            app.repositories()
            self.assertEqual(fetch(app, "repositories/order")[0], 404)
            self.assertEqual(fetch(app, "repositories/order", "POST", token="invalid")[0], 403)
            self.assertEqual(post(app, dict(group=self.b, favorite=1), path=ORDER_PATH)[0], 400)
            self.assertEqual(post(app, dict(group=str(self.atlas), favorite=True), path=ORDER_PATH)[0], 400)
            self.assertEqual(post(app, dict(group="0" * 32, favorite=True), path=ORDER_PATH)[0], 400)
            self.assertEqual(post(app, dict(group=self.b, favorite=True, root="x"), path=ORDER_PATH)[0], 400)
            mismatch = dict(favorites=False, previous=[self.b, self.a], groups=[self.b, self.c])
            self.assertEqual(post(app, mismatch, path=ORDER_PATH)[0], 400)
            duplicates = dict(favorites=False, previous=[self.b, self.a], groups=[self.b, self.a, self.a])
            self.assertEqual(post(app, duplicates, path=ORDER_PATH)[0], 400)
            mixed = dict(favorites=False, previous=[self.b, self.d], groups=[self.d, self.b])
            sut = post

            # Act
            status, _ = sut(app, mixed, path=ORDER_PATH)

            # Assert
            self.assertEqual(status, 400)
            self.assertEqual(app.trees.store.snapshot().layout, RepositoryOrder((self.c, self.d), tuple(self.custom)))


class RepositoryOrderBrowserTests(RepositoryOrderCase):
    def setUp(self) -> None:
        self.expect, playwright, binary = self.browser_tools()
        super().setUp()
        self.app = self.enterContext(running(Dashboard(roots=self.projects, preferences=self.preferences)))
        self.app.preferences.update("landing", "repos")
        pw = self.enterContext(playwright())
        browser = self.enterContext(closing(pw.chromium.launch(executable_path=binary)))
        self.page = browser.new_page(viewport={"width": 1180, "height": 790}, reduced_motion="reduce")
        self.page.set_default_timeout(8000)
        self.errors: list[str] = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.find = self.page.locator
        self.page.goto(self.app.origin + "/#" + self.app.token)
        self.expect(self.find(".repoName")).to_have_text(["Atlas-Lib", "Birch", "Cedar-Lib", "Dune"])

    def tearDown(self) -> None:
        self.assertEqual(self.errors, [])

    def _control(self, name: str, selector: str) -> Locator:
        return self.find(".repoEntry").filter(has_text=name).locator(selector)

    def _star(self, name: str) -> None:
        with self.page.expect_response("**" + ORDER_PATH) as response:
            self._control(name, ".repoFavorite").click()
        self.assertEqual(response.value.status, 200)

    def test_starring_a_card_keeps_focus_without_opening_its_worktrees(self) -> None:
        # Arrange
        sut = self._control("Dune", ".repoFavorite")

        # Act
        sut.click()

        # Assert
        self.expect(sut).to_be_focused()
        self.expect(sut).to_have_attribute("aria-pressed", "true")
        self.expect(self.find("#favoriteCards .repoName")).to_have_text(["Dune"])
        self.expect(self.find("#regularCount")).to_have_text("3")
        self.expect(self.find(".repoTitle [data-icon=bookmark]:visible")).to_have_count(0)
        self.expect(self.find("#favoriteCards .repoMove")).to_be_hidden()
        self.expect(self.find("#repoViews")).to_be_hidden()

    def test_dragged_favorites_keep_their_order_after_reload(self) -> None:
        # Arrange
        self._star("Dune")
        self._star("Birch")
        sut = self._control("Birch", ".repoMove")
        target = self._control("Dune", ".repoCard")

        # Act
        with self.page.expect_response("**" + ORDER_PATH) as response:
            sut.drag_to(target)

        # Assert
        self.assertEqual(response.value.status, 200)
        self.page.reload()
        self.expect(self.find("#favoriteCards .repoName")).to_have_text(["Birch", "Dune"])
        self.expect(self.find("#regularCards .repoName")).to_have_text(["Atlas-Lib", "Cedar-Lib"])

    def test_unstarring_returns_to_the_previous_manual_position(self) -> None:
        # Arrange
        self._control("Dune", ".repoMove").click()
        self.find("#repoFirst").click()
        self._star("Birch")
        self._control("Cedar-Lib", ".repoCard").press("Alt+ArrowUp")
        self.expect(self.find("#regularCards .repoName")).to_have_text(["Dune", "Cedar-Lib", "Atlas-Lib"])
        sut = self._control("Birch", ".repoFavorite")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#favoriteSection")).to_be_hidden()
        self.expect(self.find("#regularHeading")).to_be_hidden()
        self.expect(self.find(".repoName")).to_have_text(["Dune", "Cedar-Lib", "Birch", "Atlas-Lib"])

    def test_keyboard_move_with_a_search_preserves_hidden_slots_and_focus(self) -> None:
        # Arrange
        self.find("#searchReviews").fill("-Lib")
        self.expect(self.find(".repoCard:visible")).to_have_count(2)
        sut = self._control("Atlas-Lib", ".repoCard")

        # Act
        sut.press("Alt+ArrowDown")

        # Assert
        self.expect(sut).to_be_focused()
        self.expect(self.find(".repoCard:visible .repoName")).to_have_text(["Cedar-Lib", "Atlas-Lib"])
        self.page.keyboard.press("Escape")
        self.expect(self.find(".repoName")).to_have_text(["Cedar-Lib", "Birch", "Atlas-Lib", "Dune"])

    def test_first_manual_move_reserves_the_original_position_of_an_already_starred_card(self) -> None:
        # Arrange
        self._star("Birch")
        self._control("Dune", ".repoMove").click()
        with self.page.expect_response("**" + ORDER_PATH):
            self.find("#repoFirst").click()
        self.page.reload()
        self.expect(self.find("#regularCards .repoName")).to_have_text(["Dune", "Atlas-Lib", "Cedar-Lib"])
        sut = self._control("Birch", ".repoFavorite")

        # Act
        sut.click()

        # Assert
        self.expect(self.find(".repoName")).to_have_text(["Dune", "Birch", "Atlas-Lib", "Cedar-Lib"])

    def test_arrow_navigation_tracks_columns_across_incomplete_rows(self) -> None:
        # Arrange
        self._star("Dune")
        self.find("#searchReviews").press("ArrowDown")
        self.page.keyboard.press("ArrowDown")
        self.expect(self._control("Atlas-Lib", ".repoCard")).to_be_focused()
        self.page.keyboard.press("ArrowRight")
        self.expect(self._control("Birch", ".repoCard")).to_be_focused()
        sut = self.page.keyboard

        # Act
        sut.press("ArrowUp")

        # Assert
        self.expect(self._control("Dune", ".repoCard")).to_be_focused()

    def test_narrow_menu_can_move_and_alphabetize_just_the_selected_section(self) -> None:
        # Arrange
        self.page.set_viewport_size({"width": 320, "height": 640})
        self._star("Dune")
        grip = self._control("Atlas-Lib", ".repoMove")
        grip.click()
        self.expect(self.find("#repoMoveMenu")).to_be_in_viewport(ratio=1)
        self.expect(self.find("#repoEarlier")).to_be_disabled()
        self.find("#repoLast").click()
        self.expect(grip).to_be_focused()
        self.expect(self.find(".repoName")).to_have_text(["Dune", "Birch", "Cedar-Lib", "Atlas-Lib"])
        grip.click()
        self.expect(self.find("#repoLater")).to_be_disabled()
        sut = self.find("#repoAlphabetize")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#repoMoveMenu")).to_be_hidden()
        self.expect(self.find(".repoName")).to_have_text(["Dune", "Atlas-Lib", "Birch", "Cedar-Lib"])

    def test_story_and_graph_pickers_follow_the_dashboard_order(self) -> None:
        # Arrange
        self._star("Dune")
        self._control("Birch", ".repoCard").press("Alt+ArrowUp")
        self.find("#menuButton").click()
        self.find("#openGraph").click()
        self.expect(self.find(".graphRepo strong")).to_have_text(["Dune", "Birch", "Atlas-Lib", "Cedar-Lib"])
        self.page.keyboard.press("Escape")
        self.find("#browseStories").click()
        sut = self.find("#newStory")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#sliceRepo option:not([value=''])")).to_have_text(["Dune", "Birch", "Atlas-Lib", "Cedar-Lib"])

    def test_scrolling_a_card_into_view_then_opening_its_menu_keeps_commands_available(self) -> None:
        # Arrange
        self.page.set_viewport_size({"width": 390, "height": 600})
        self._star("Atlas-Lib")
        grip = self._control("Dune", ".repoMove")
        self.expect(grip).not_to_be_in_viewport()
        sut = self.find("#repoFirst")

        # Act
        grip.click()

        # Assert
        self.expect(sut).to_be_in_viewport(ratio=1)
        sut.click()
        self.expect(grip).to_be_focused()
        self.expect(self.find("#regularCards .repoName")).to_have_text(["Dune", "Birch", "Cedar-Lib"])

    def test_refresh_started_before_an_edit_cannot_reset_a_new_star(self) -> None:
        # Arrange
        held: list[Route] = []
        self.page.route("**/api/repositories", lambda route: held.append(route), times=1)
        with self.page.expect_request("**/api/repositories"):
            self.find("#refresh").click()
        stale = held[0].fetch()
        self._star("Dune")
        sut = held[0]

        # Act
        with self.page.expect_request("**/api/repositories"):
            sut.fulfill(response=stale)

        # Assert
        self.expect(self.find("#refresh")).to_be_enabled()
        self.expect(self.find("#favoriteCards .repoName")).to_have_text(["Dune"])
        self.expect(self.find("#watchNotice")).to_be_empty()

    def test_multiple_edits_stay_responsive_while_the_first_save_is_pending(self) -> None:
        # Arrange
        held: list[Route] = []
        self.page.route("**" + ORDER_PATH, lambda route: held.append(route), times=1)
        with self.page.expect_request("**" + ORDER_PATH):
            self._control("Cedar-Lib", ".repoFavorite").click()
        sut = self._control("Birch", ".repoFavorite")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#favoriteCards .repoName")).to_have_text(["Cedar-Lib", "Birch"])
        with self.page.expect_response(lambda r: r.url.endswith(ORDER_PATH) and self.b in (r.request.post_data or "")):
            held[0].continue_()
        self.page.reload()
        self.expect(self.find("#favoriteCards .repoName")).to_have_text(["Cedar-Lib", "Birch"])

    def test_failed_save_restores_the_last_confirmed_order_and_allows_retry(self) -> None:
        # Arrange
        self._star("Dune")
        self.page.route("**" + ORDER_PATH, lambda route: route.fulfill(status=400, json={"error": "Read only"}), times=1)
        sut = self._control("Birch", ".repoFavorite")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#watchNotice")).to_contain_text("Read only")
        self.expect(self.find("#favoriteCards .repoName")).to_have_text(["Dune"])
        self.expect(sut).to_have_attribute("aria-pressed", "false")
        self._star("Birch")
        self.expect(self.find("#watchNotice")).to_be_empty()
        self.expect(self.find("#favoriteCards .repoName")).to_have_text(["Dune", "Birch"])

    def test_conflicting_order_recovers_the_other_windows_newer_positions(self) -> None:
        # Arrange
        held: list[Route] = []
        self.page.route("**" + ORDER_PATH, lambda route: held.append(route), times=1)
        self._control("Dune", ".repoMove").click()
        with self.page.expect_request("**" + ORDER_PATH):
            self.find("#repoFirst").click()
        self.expect(self.find(".repoName")).to_have_text(["Dune", "Atlas-Lib", "Birch", "Cedar-Lib"])
        with Dashboard(roots=self.projects, preferences=self.preferences) as other:
            other.repositories()
            other.trees.arrange(dict(favorites=False, previous=self.original, groups=self.custom))
        sut = held[0]

        # Act
        with self.page.expect_response("**/api/repositories"):
            sut.continue_()

        # Assert
        self.expect(self.find("#watchNotice")).to_contain_text("another window")
        self.expect(self.find(".repoName")).to_have_text(["Dune", "Birch", "Cedar-Lib", "Atlas-Lib"])
