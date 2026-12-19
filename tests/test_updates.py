"""The update checker runs independently of any repository under review."""
import os
import shutil
import subprocess
import threading
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import running, fetch
from dashboard import Dashboard
import app_updates
from app_updates import AppUpdates, compare_build, source_build


class UpdateTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.tip = self.git("rev-parse", "HEAD").decode().strip()
        self.prior = self.git("rev-parse", "HEAD~1").decode().strip()
        self.updates = AppUpdates((self.prior, "main"))
        self.addCleanup(self.updates.close)

    def finished(self):
        worker = self.updates.worker
        if worker:
            worker.join(5)
        status = self.updates.status()
        self.assertFalse(status["checking"])
        return status

    def test_build_uses_only_the_application_source(self):
        self.assertIsNone(source_build(self.repo))
        self.git("remote", "add", "origin", "https://example.invalid/company/repo.git")
        self.assertIsNone(source_build(self.repo))
        self.git("remote", "set-url", "origin", app_updates.PROJECT + ".git")
        self.assertEqual(source_build(self.repo), (self.tip, "main"))
        self.assertIsNone(source_build(self.home))

    def test_update_requires_a_newer_descendant(self):
        event = threading.Event()
        with patch("app_updates._fetch", return_value=self.tip):
            self.assertEqual(compare_build(self.repo, self.tip, "main", event)["state"], "current")
            newest = compare_build(self.repo, self.prior, "main", event)
            self.assertEqual(newest, dict(state="available", latest=self.tip, subject="Change"))
        with patch("app_updates._fetch", return_value=self.prior):
            self.assertEqual(compare_build(self.repo, self.tip, "main", event)["state"], "different")

    def test_fetch_has_a_fixed_target_and_a_private_bare_directory(self):
        temp = self.home
        temp.mkdir()
        with patch.dict(os.environ, GIT_DIR=str(self.store), GIT_WORK_TREE=str(self.repo),
                        GIT_CONFIG_KEY_0="some.key", GIT_TRACE="1"):
            env = app_updates._environment(network=True)
            self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "https")
            for variable in ("GIT_DIR", "GIT_WORK_TREE", "GIT_CONFIG_KEY_0", "GIT_TRACE"):
                self.assertNotIn(variable, env)
            self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
            with patch("app_updates._local", side_effect=["", app_updates.PROJECT + ".git", self.tip]), \
                    patch("app_updates.subprocess.Popen") as popen:
                proc = popen.return_value.__enter__.return_value
                proc.poll.return_value = proc.returncode = 0
                app_updates._fetch(temp, "main", threading.Event())
                args = popen.call_args.args[0]
                self.assertEqual(popen.call_args.kwargs["cwd"], temp)
                self.assertIn("https://github.com/lrivera27/PeekCub.git", args)
                self.assertIn("+refs/heads/main:refs/peekcub/latest", args)
                self.assertIn("--no-recurse-submodules", args)
                self.assertNotIn(str(self.repo), repr(args))

    def test_automatic_cadence_disable_and_offline_recovery(self):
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
            checker.tick(manual=True)
            self.assertEqual(self.finished()["state"], "available")
            self.assertEqual(compare.call_count, 4)
            directory = compare.call_args.args[0]
            self.assertNotEqual(directory, self.repo)
            self.assertTrue(directory.exists())
        checker.close()
        self.assertFalse(directory.exists())

    def test_no_parallel_fetch_and_close_interrupts_a_check(self):
        started = threading.Event()
        def wait_for_stop(directory, revision, branch, cancelled):
            started.set()
            cancelled.wait(4)
            return dict(state="current")
        with patch("app_updates.compare_build", side_effect=wait_for_stop) as compare:
            self.updates.tick(manual=True)
            self.assertTrue(started.wait(3))
            self.updates.tick(manual=True)
            self.assertEqual(compare.call_count, 1)
            self.updates.close()
            self.assertFalse(self.updates.status()["checking"])

    def test_check_and_preference_require_the_private_session(self):
        settings = self.home / "preferences.json"
        with running(Dashboard(roots=[self.repo], preferences=settings)) as server:
            self.assertEqual(fetch(server, "updates", "POST")[0], 404)
            server.updates = self.updates
            with patch("app_updates.compare_build", return_value={"state": "current"}):
                self.assertEqual(fetch(server, "updates", "POST", token="wrong")[0], 403)
                self.assertEqual(fetch(server, "updates/on", "GET")[0], 404)
                self.assertEqual(fetch(server, "updates/anything", "POST")[0], 404)
                self.assertFalse(fetch(server, "updates/off", "POST")[1]["enabled"])
                self.assertFalse(fetch(server, "preferences")[1]["appUpdate"]["enabled"])
                self.assertEqual(fetch(server, "updates", "POST")[0], 200)
                self.assertEqual(self.finished()["state"], "current")
                self.assertEqual(fetch(server, "updates")[1]["state"], "current")
        with Dashboard(preferences=settings) as reopened:
            self.assertEqual(reopened.preferences.values["updates"], "off")

    def test_pill_and_compare_link_in_the_browser(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Optional browser check needs Playwright")
        binary = shutil.which("chromium") or shutil.which("google-chrome")
        if not binary:
            self.skipTest("Chromium unavailable")
        available = dict(state="available", latest=self.tip, subject="Show nested folders")
        with patch("app_updates.compare_build", return_value=available), running(Dashboard(roots=[self.repo])) as server:
            server.updates = self.updates
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=binary)
                try:
                    page = browser.new_page(viewport={"width": 1240, "height": 800})
                    external = []
                    page.on("request", lambda req: external.append(req.url) if not req.url.startswith(server.origin) else None)
                    page.goto(server.origin + "/#" + server.token)
                    page.locator("#updateBtn").click()
                    page.locator("#checkUpdate").click()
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
                finally:
                    browser.close()
