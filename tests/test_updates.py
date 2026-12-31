"""The update checker runs independently of any repository under review."""
from __future__ import annotations
from contextlib import closing
from pathlib import Path
import os
import subprocess
import threading
from unittest.mock import Mock, patch

from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from test_dashboard import Locator, Page, Route

from test_dashboard import DashboardCase
from test_portable import running, fetch
from dashboard import Dashboard
import app_updates
from app_updates import AppUpdates, compare_build, source_build


class UpdateTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.tip = self.git("rev-parse", "HEAD").decode().strip()
        self.prior = self.git("rev-parse", "HEAD~1").decode().strip()
        self.updates = AppUpdates((self.prior, "main"))
        self.addCleanup(self.updates.close)

    def finished(self) -> dict[str, object]:
        worker = self.updates.worker
        if worker:
            worker.join(5)
        status = self.updates.status()
        self.assertFalse(status["checking"])
        return status

    def test_build_uses_only_the_application_source(self) -> None:
        # Arrange
        self.assertIsNone(source_build(self.repo))
        self.git("remote", "add", "origin", "https://example.invalid/company/repo.git")
        self.assertIsNone(source_build(self.repo))
        self.git("remote", "set-url", "origin", app_updates.PROJECT + ".git")
        sut = source_build

        # Act
        build = sut(self.repo)

        # Assert
        self.assertEqual(build, (self.tip, "main"))
        self.assertIsNone(source_build(self.home))

    def test_first_enabled_check_starts_on_the_first_session_tick(self) -> None:
        # Arrange
        sut = self.updates
        with patch("app_updates.compare_build", return_value={"state": "current"}) as compare:

            # Act
            sut.tick()

            # Assert
            self.assertEqual(self.finished()["state"], "current")
            compare.assert_called_once()
            self.assertGreater(sut.next_check, 0)

    def test_fetch_returns_when_git_exits_without_a_fixed_post_fetch_delay(self) -> None:
        # Arrange
        cancelled = threading.Event()
        self.home.mkdir()
        with patch("app_updates._local", side_effect=["", app_updates.PROJECT + ".git", self.tip]), \
                patch("app_updates.subprocess.Popen") as popen, patch.object(cancelled, "wait") as delay:
            process = popen.return_value.__enter__.return_value
            process.poll.side_effect = [None, 0]
            process.returncode = 0
            sut = app_updates._fetch

            # Act
            result = sut(self.home, "main", cancelled)

            # Assert
            self.assertEqual(result, self.tip)
            delay.assert_not_called()
            process.wait.assert_called_once()

    def test_update_requires_a_newer_descendant(self) -> None:
        # Arrange
        event = threading.Event()
        with patch("app_updates._fetch", return_value=self.tip):
            self.assertEqual(compare_build(self.repo, self.tip, "main", event)["state"], "current")
            sut = compare_build

            # Act
            newest = sut(self.repo, self.prior, "main", event)

            # Assert
            self.assertEqual(newest, dict(state="available", latest=self.tip, subject="Change"))
        with patch("app_updates._fetch", return_value=self.prior):
            self.assertEqual(compare_build(self.repo, self.tip, "main", event)["state"], "different")

    def _assert_isolated_environment(self, env: dict[str, str]) -> None:
        for variable in ("GIT_DIR", "GIT_WORK_TREE", "GIT_CONFIG_KEY_0", "GIT_TRACE"):
            self.assertNotIn(variable, env)

    def test_fetch_has_a_fixed_target_and_a_private_bare_directory(self) -> None:
        # Arrange
        temp = self.home
        temp.mkdir()
        with patch.dict(os.environ, GIT_DIR=str(self.store), GIT_WORK_TREE=str(self.repo),
                        GIT_CONFIG_KEY_0="some.key", GIT_TRACE="1"):
            env = app_updates._environment(network=True)
            self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "https")
            self._assert_isolated_environment(env)
            self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
            with patch("app_updates._local", side_effect=["", app_updates.PROJECT + ".git", self.tip]), \
                    patch("app_updates.subprocess.Popen") as popen:
                proc = popen.return_value.__enter__.return_value
                proc.poll.return_value = proc.returncode = 0
                sut = app_updates._fetch

                # Act
                sut(temp, "main", threading.Event())

                # Assert
                args = popen.call_args.args[0]
                self.assertEqual(popen.call_args.kwargs["cwd"], temp)
                self.assertIn("https://github.com/lrivera27/PeekCub.git", args)
                self.assertIn("+refs/heads/main:refs/peekcub/latest", args)
                self.assertIn("--no-recurse-submodules", args)
                self.assertIn("--filter=tree:0", args)
                self.assertNotIn(str(self.repo), repr(args))

    def test_update_wait_is_authenticated_read_only_and_does_not_start_a_check(self) -> None:
        # Arrange
        self.updates.enable(False)
        with running(Dashboard(roots=[self.repo])) as app:
            app.updates = self.updates
            self.assertEqual(fetch(app, "updates/wait", token="invalid")[0], 403)
            self.assertEqual(fetch(app, "updates/wait", "POST")[0], 404)
            sut = fetch

            # Act
            result = sut(app, "updates/wait")

            # Assert
            self.assertEqual(result, (200, self.updates.status()))
            self.assertIsNone(self.updates.worker)
            self.assertIsNone(self.updates.cache)

    def test_automatic_cadence_disable_and_offline_recovery(self) -> None:
        # Arrange
        checker = self.updates
        available = dict(state="available", latest=self.tip, subject="Change")
        with patch("app_updates.time") as clock, patch("app_updates.compare_build") as compare:
            clock.time.return_value = 1700000000
            clock.monotonic.return_value = 1000
            checker.next_check = 1000
            compare.side_effect = [OSError(), available, subprocess.TimeoutExpired("git", 20), available]
            checker.tick()
            self.assertEqual(self.finished()["state"], "unavailable")
            clock.monotonic.return_value = 1599
            checker.tick()
            self.assertEqual(compare.call_count, 1)
            clock.monotonic.return_value = 1600
            checker.tick()
            self.assertEqual(self.finished()["state"], "available")
            clock.monotonic.return_value = 2200
            checker.tick()
            self.assertTrue(self.finished()["offline"])
            self.assertEqual(checker.status()["state"], "available")
            checker.enable(False)
            clock.monotonic.return_value = 10000
            checker.tick()
            self.assertEqual(compare.call_count, 3)
            self.assertIsNone(checker.status()["due"])
            sut = checker

            # Act
            sut.tick(manual=True)

            # Assert
            self.assertEqual(self.finished()["state"], "available")
            self.assertEqual(compare.call_count, 4)
            directory = compare.call_args.args[0]
            self.assertNotEqual(directory, self.repo)
            self.assertTrue(directory.exists())
        checker.close()
        self.assertFalse(directory.exists())

    def test_no_parallel_fetch_and_close_interrupts_a_check(self) -> None:
        # Arrange
        started = threading.Event()
        def wait_for_stop(directory: Path, revision: str, branch: str, cancelled: threading.Event) -> dict[str, str]:
            started.set()
            cancelled.wait(4)
            return dict(state="current")
        with patch("app_updates.compare_build", side_effect=wait_for_stop) as compare:
            self.updates.tick(manual=True)
            self.assertTrue(started.wait(3))
            sut = self.updates

            # Act
            sut.tick(manual=True)

            # Assert
            self.assertEqual(compare.call_count, 1)
            self.updates.close()
            self.assertFalse(self.updates.status()["checking"])

    def test_check_and_preference_require_the_private_session(self) -> None:
        # Arrange
        settings = self.home / "preferences.json"
        with running(Dashboard(roots=[self.repo], preferences=settings)) as server:
            self.assertEqual(fetch(server, "updates", "POST")[0], 404)
            server.updates = self.updates
            with patch("app_updates.compare_build", return_value={"state": "current"}):
                self.assertEqual(fetch(server, "updates", "POST", token="wrong")[0], 403)
                self.assertEqual(fetch(server, "updates/on", "GET")[0], 404)
                self.assertEqual(fetch(server, "updates/anything", "POST")[0], 404)
                sut = fetch

                # Act
                status, preference = sut(server, "updates/off", "POST")

                # Assert
                self.assertFalse(preference["enabled"])
                self.assertFalse(fetch(server, "preferences")[1]["appUpdate"]["enabled"])
                self.assertEqual(fetch(server, "updates", "POST")[0], 200)
                self.assertEqual(self.finished()["state"], "current")
                self.assertEqual(fetch(server, "updates")[1]["state"], "current")
        with Dashboard(preferences=settings) as reopened:
            self.assertEqual(reopened.preferences.values["updates"], "off")

    def test_unknown_portable_never_installs_or_checks_automatically(self) -> None:
        # Arrange
        target = Mock(kind="archive", restart=False)
        target.identify.return_value = None
        self.updates = AppUpdates(None, target=target)
        self.addCleanup(self.updates.close)
        with patch("app_updates._fetch", return_value=self.tip) as download:
            self.updates.next_check = 0
            self.updates.tick()
            download.assert_not_called()
            sut = self.updates

            # Act
            sut.tick(manual=True)

            # Assert
            status = self.finished()
            download.assert_called_once()
            self.assertEqual(download.call_args.kwargs["scope"], app_updates.FetchScope.IDENTIFY)
            self.assertEqual(status["state"], "unrecognized")
            self.assertIsNone(status["version"])
            self.assertFalse(self.updates.install(self.tip))
            target.apply.assert_not_called()

    def _delay_first_status(self, page: Page) -> list[Route]:
        pending: list[Route] = []

        def delay_first_read(route: Route) -> None:
            if not pending and route.request.method == "GET":
                pending.append(route)
            else:
                route.continue_()

        page.route("**/api/updates", delay_first_read)
        return pending

    def _assert_toolbar_widths(self, page: Page, button: Locator, expect: Callable[..., object]) -> None:
        for width in (320, 390, 801, 980, 1151, 1280):
            page.set_viewport_size({"width": width, "height": 750})
            expect(button).to_be_in_viewport(ratio=1)
            self.assertTrue(page.locator("#appBar").evaluate("e=>e.scrollWidth<=e.clientWidth"), width)

    def test_toolbar_checks_on_demand_and_stays_available_across_live_views(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        self.updates.enable(False)
        self.file("draft.txt", "saved\n")
        with patch("app_updates.compare_build", side_effect=[{"state": "current"}, OSError()]) as compare, \
                running(Dashboard(roots=[self.repo])) as server, sync_playwright() as pw:
            server.updates = self.updates
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                find = page.locator
                page.goto(server.origin + "/#" + server.token)
                expect(find(".watchRow")).to_be_visible()
                button = find("#updateBtn")
                expect(button).to_be_in_viewport(ratio=1)
                expect(button.locator("span")).to_be_visible()
                expect(button).to_have_text("Updates")
                # Opening the dialog starts a status read. A quick click on
                # Check now must still work if that earlier read is delayed.
                idle = self.updates.status()
                pending = self._delay_first_status(page)

                with page.expect_request("**/api/updates"):
                    button.click()
                expect(find("#autoUpdate")).not_to_be_checked()
                compare.assert_not_called()
                sut = find("#checkUpdate")

                # Act
                sut.click()

                # Assert
                expect(find("#updateState")).to_have_text("PeekCub is up to date")
                with page.expect_response("**/api/updates"):
                    pending[0].fulfill(json=idle)
                expect(find("#updateState")).to_have_text("PeekCub is up to date")
                expect(find("#installUpdate")).to_be_hidden()
                page.keyboard.press("Escape")
                expect(button).to_be_focused()
                find(".watchRow").click()
                expect(find("#fileName")).to_have_text("draft.txt")
                expect(button).to_be_visible()
                find("#allFiles").click()
                expect(find(".reader")).to_contain_text("saved")
                self._assert_toolbar_widths(page, button, expect)
                button.click()
                find("#checkUpdate").click()
                expect(find("#updateState")).to_contain_text("GitHub")
                page.keyboard.press("Escape")
                expect(button).to_be_visible()
                expect(find("#allFiles")).to_have_attribute("aria-pressed", "true")
                self.assertEqual(compare.call_count, 2)
                self.assertFalse(self.updates.enabled)

    def _external_requests(self, page: Page, origin: str) -> list[str]:
        external: list[str] = []
        page.on("request", lambda req: external.append(req.url) if not req.url.startswith(origin) else None)
        return external

    def test_pill_and_compare_link_in_the_browser(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        available = dict(state="available", latest=self.tip, subject="Show nested folders")
        with patch("app_updates.compare_build", return_value=available), running(Dashboard(roots=[self.repo])) as server:
            server.updates = self.updates
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=binary)
                with closing(browser):
                    page = browser.new_page(viewport={"width": 1240, "height": 800})
                    external = self._external_requests(page, server.origin)
                    page.goto(server.origin + "/#" + server.token)
                    page.locator("#menuButton").click()
                    page.locator("#menuUpdate").click()
                    sut = page.locator("#checkUpdate")

                    # Act
                    sut.click()

                    # Assert
                    expect(page.locator("#updateState")).to_have_text("Update available")
                    expect(page.locator("#updateSubject")).to_have_text(available["subject"])
                    expect(page.locator("#viewUpdate")).to_have_attribute(
                        "href", app_updates.PROJECT + "/compare/" + self.prior + "..." + self.tip)
                    page.locator("#autoUpdate").uncheck()
                    expect(page.locator("#autoUpdate")).to_be_enabled()
                    self.assertFalse(self.updates.enabled)
                    page.keyboard.press("Escape")
                    expect(page.locator("#updateBtn span")).to_be_visible()
                    self.assertEqual(external, [])

    def _open_update_dialogs(self, page: Page, server: Dashboard, expect: Callable[..., object]) -> list[str]:
        requests: list[str] = []
        page.on("request", lambda r: requests.append(r.url) if "/api/updates" in r.url else None)
        find = page.locator
        for offline in (False, True):
            with self.subTest(offline=offline):
                server.offline = offline
                page.goto("about:blank")
                page.goto(server.origin + "/#" + server.token)
                expect(find("#updateBtn")).to_be_visible()
                find("#menuButton").click()
                find("#menuUpdate").click()
                expect(find("#updateHelp")).to_contain_text("--no-update-check" if offline else "main checkout")
                expect(find("#checkUpdate")).to_be_hidden()
                expect(find("#installUpdate")).to_be_hidden()
                expect(find("#autoUpdate")).to_be_hidden()
                self.assertEqual(find("#viewUpdate").is_visible(), not offline)
                page.keyboard.press("Escape")
        return requests

    def test_offline_and_local_source_explain_why_install_is_unavailable(self) -> None:
        # Arrange
        expect, sync_playwright, binary = self.browser_tools()
        with running(Dashboard(roots=[self.repo])) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            with closing(browser):
                page = browser.new_page()
                sut = self._open_update_dialogs

                # Act
                requests = sut(page, server, expect)

                # Assert
                self.assertEqual(requests, [])
