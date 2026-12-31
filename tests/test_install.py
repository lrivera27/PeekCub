"""Exercise explicit updates against a private two-version Git repository."""
from contextlib import ExitStack
from pathlib import Path
import http.client
import os
import shutil
import subprocess
import sys
import threading
from unittest.mock import Mock, patch
from zipfile import ZipFile

from test_dashboard import DashboardCase
from test_portable import running, fetch
from app_updates import AppUpdates, FetchScope, InstallError, PROJECT
from updates.archive import package
from dashboard import Dashboard
from install_update import UpdateTarget
from local_git import git_environment


class InstallTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.home.mkdir()
        self.git("config", "core.autocrlf", "false")
        self.git("branch", "-M", "main")
        self.git("remote", "add", "origin", PROJECT + ".git")
        root = Path(__file__).resolve().parents[1]
        for name in ("scripts", "assets", "peekcub"):
            shutil.copytree(root / name, self.repo / name, ignore=shutil.ignore_patterns("__pycache__"))
        self.commit("Original PeekCub")
        self.original = self.git("rev-parse", "HEAD").decode().strip()
        self.entry = self.repo / "scripts/server.py"
        self.app = self.home / "Windowed application.pyzw"
        package(self.app, lambda name: (self.repo / name).read_bytes(), (self.original, "main"))
        self.archive = self.app.read_bytes()
        self.file("assets/dashboard.html", (self.repo / "assets/dashboard.html").read_text(encoding="utf8")
                  .replace('<html lang="en"', '<html data-release="new" lang="en"'))
        self.commit("Update PeekCub window")
        self.latest = self.git("rev-parse", "HEAD").decode().strip()
        self.cancel = threading.Event()

    def download(self, directory: Path, branch: str, cancelled: threading.Event,
                 *, scope: FetchScope = FetchScope.HISTORY) -> str:
        # Only the network transfer is replaced. Use a real bare Git repository.
        self.assertEqual(branch, "main")
        env = git_environment()
        env["GIT_ALLOW_PROTOCOL"] = "file"
        # Filtered fetches reject a leading slash in the promisor remote name.
        for args in (("init", "--bare", "-q", "--template="),
                     ("fetch", "--quiet", "--no-tags", *scope.value,
                      self.repo.as_uri(), self.latest + ":refs/peekcub/latest")):
            subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, *args],
                           cwd=directory, env=env, check=True, timeout=12)
        return self.latest

    def official_history(self) -> Path:
        directory = self.home / "official.git"
        directory.mkdir()
        self.download(directory, "main", self.cancel, scope=FetchScope.COMPLETE)
        return directory

    def _assert_unchanged_builds(self, observed: dict[str, tuple[str | None, bytes, bytes]]) -> None:
        for revision, (identified, before, after) in observed.items():
            with self.subTest(revision=revision):
                self.assertEqual(identified, revision)
                self.assertEqual(after, before)

    def _identify_builds(self, directory: Path) -> dict[str, tuple[str | None, bytes, bytes]]:
        observed: dict[str, tuple[str | None, bytes, bytes]] = {}
        for revision, suffix in ((self.original, ".pyzw"), (self.latest, ".pyz")):
            with self.subTest(revision=revision):
                snapshot = self.home / "source.zip"
                self.git("archive", "--format=zip", "--output=" + str(snapshot), revision)
                path = self.app.with_suffix(suffix)
                with ZipFile(snapshot) as source:
                    package(path, source.read, None)
                before = path.read_bytes()
                identified = UpdateTarget(path).identify(directory, self.latest, self.cancel)
                observed[revision] = identified, before, path.read_bytes()
        return observed

    def test_identify_matches_only_the_complete_portable_build_without_writing(self) -> None:
        # Arrange
        directory = self.official_history()
        sut = self._identify_builds

        # Act
        observed = sut(directory)

        # Assert
        self._assert_unchanged_builds(observed)

    def test_identification_rebuilds_only_the_matching_snapshot(self) -> None:
        # Arrange
        snapshot = self.home / "original.zip"
        self.git("archive", "--format=zip", "--output=" + str(snapshot), self.original)
        with ZipFile(snapshot) as source:
            package(self.app, source.read, None)
        self.file("scripts/dashboard.py", "# Changed application\n")
        self.commit("Change a Python module after the viewer change")
        self.latest = self.git("rev-parse", "HEAD").decode().strip()
        history = self.official_history()
        sut = UpdateTarget(self.app)
        with patch("install_update.package", wraps=package) as rebuild:

            # Act
            identified = sut.identify(history, self.latest, self.cancel)

            # Assert
            self.assertEqual(identified, self.original)
            rebuild.assert_called_once()
            self.assertEqual(rebuild.call_args.args[2], (self.original, "main"))

    def _assert_unrecognized(self, results: dict[str, str | None]) -> None:
        for member, revision in results.items():
            with self.subTest(changed=member):
                self.assertIsNone(revision)

    def _identify_modified_copies(self, files: dict[str, bytes], directory: Path) -> dict[str, str | None]:
        results: dict[str, str | None] = {}
        for changed in ("viewer.html", "__main__.py", "viewer.py", "peekcub/SKILL.md",
                        "_peekcub_version.py", "extra.py"):
            with self.subTest(changed=changed):
                with ZipFile(self.app, "w") as edited:
                    for name, data in {**files, changed: files.get(changed, b"") + b" "}.items():
                        edited.writestr(name, data)
                results[changed] = UpdateTarget(self.app).identify(directory, self.latest, self.cancel)
        return results

    def test_identify_rejects_edits_to_any_part_of_the_package(self) -> None:
        # Arrange
        directory = self.official_history()
        package(self.app, lambda name: (self.repo / name).read_bytes(), None)
        with ZipFile(self.app) as source:
            files = {name: source.read(name) for name in source.namelist()}
        sut = self._identify_modified_copies

        # Act
        results = sut(files, directory)

        # Assert
        self._assert_unrecognized(results)

    def test_identify_skips_stamped_changed_unsupported_and_cancelled_targets(self) -> None:
        # Arrange
        stamped = UpdateTarget(self.app)
        unsupported = self.app.with_suffix(".zip")
        package(unsupported, lambda name: (self.repo / name).read_bytes(), None)
        with patch("install_update._local") as probe:
            self.assertIsNone(stamped.identify(self.home, self.latest, self.cancel))
            self.assertIsNone(UpdateTarget(unsupported).identify(self.home, self.latest, self.cancel))
            self.app.write_bytes(unsupported.read_bytes())
            self.assertIsNone(stamped.identify(self.home, self.latest, self.cancel))
            self.app.write_bytes(b"not a Python archive")
            self.assertIsNone(UpdateTarget(self.app).identify(self.home, self.latest, self.cancel))
            self.app.write_bytes(unsupported.read_bytes())
            self.cancel.set()
            sut = UpdateTarget(self.app)

            # Act
            revision = sut.identify(self.home, self.latest, self.cancel)

            # Assert
            self.assertIsNone(revision)
            probe.assert_not_called()

    def _windows_text(self, name: str) -> bytes:
        raw = (self.repo / name).read_bytes()
        if name.endswith(".png"):
            return raw
        return raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")

    def test_portable_install_fetches_only_the_selected_snapshot_after_a_check(self) -> None:
        # Arrange
        target = UpdateTarget(self.app)
        updates = AppUpdates((self.original, "main"), enabled=False, target=target)
        self.addCleanup(updates.close)
        self.git("config", "uploadpack.allowFilter", "true")
        with patch("app_updates._fetch", side_effect=self.download):
            updates.tick(manual=True)
            self._wait_for_install(updates)
        self.assertEqual(updates.status()["state"], "available")
        with patch("install_update._fetch", side_effect=self.download) as transfer:
            sut = updates.install

            # Act
            started = sut(self.latest)

            # Assert
            self.assertTrue(started)
            self._wait_for_install(updates)
            self.assertEqual(updates.status()["state"], "installed")
            transfer.assert_called_once()
            self.assertEqual(transfer.call_args.kwargs["scope"], FetchScope.SNAPSHOT)
            self.assertEqual(transfer.call_args.kwargs["scope"].value, ("--depth=1",))
            with ZipFile(self.app) as bundle:
                self.assertIn(self.latest.encode(), bundle.read("_peekcub_version.py"))
                self.assertIn(b'data-release="new"', bundle.read("viewer.html"))

    def test_missing_cached_ancestry_cannot_authorize_a_shallow_snapshot(self) -> None:
        # Arrange
        empty = self.home / "empty.git"
        self.git("init", "-q", "--bare", "--template=", str(empty))
        sut = UpdateTarget(self.app)
        with patch("install_update._fetch", side_effect=self.download):

            # Act
            with self.assertRaisesRegex(InstallError, "verify"):
                sut.apply(self.original, self.latest, self.cancel, history=empty)

            # Assert
            self.assertEqual(self.app.read_bytes(), self.archive)

    def test_a_moving_release_is_rejected_even_with_cached_ancestry(self) -> None:
        # Arrange
        history = self.official_history()
        self.file("next.txt", "newer release")
        self.commit("A newer version")
        clicked = self.latest
        self.latest = self.git("rev-parse", "HEAD").decode().strip()
        sut = UpdateTarget(self.app)
        with patch("install_update._fetch", side_effect=self.download):

            # Act
            with self.assertRaisesRegex(InstallError, "newer version"):
                sut.apply(self.original, clicked, self.cancel, history=history)

            # Assert
            self.assertEqual(self.app.read_bytes(), self.archive)

    def test_portable_replaces_only_requested_archive_and_preserves_data(self) -> None:
        # Arrange
        (self.home / "preferences.json").write_bytes(b"preferences")
        (self.home / "stories.sqlite3").write_bytes(b"stories")
        before = (self.store / "index").read_bytes()
        with patch("install_update._fetch", side_effect=self.download):
            sut = UpdateTarget(self.app)

            # Act
            restart = sut.apply(self.original, self.latest, self.cancel)

        # Assert
        self.assertIsNone(restart)
        self.assertNotEqual(self.app.read_bytes(), self.archive)
        expected = self.home / "Fresh.pyzw"
        package(expected, self._windows_text, (self.latest, "main"))
        self.assertEqual(self.app.read_bytes(), expected.read_bytes())
        with ZipFile(self.app) as bundle:
            self.assertIsNone(bundle.testzip())
            self.assertIn(self.latest.encode(), bundle.read("_peekcub_version.py"))
            self.assertIn(b'data-release="new"', bundle.read("viewer.html"))
        self.assertEqual((self.store / "index").read_bytes(), before)
        self.assertEqual((self.home / "preferences.json").read_bytes(), b"preferences")
        self.assertEqual((self.home / "stories.sqlite3").read_bytes(), b"stories")
        result = subprocess.run([sys.executable, "-I", "-S", "-B", str(self.app), "story", "skill"],
                                capture_output=True, cwd=self.home, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"Windowed application.pyzw", result.stdout)

    def test_portable_exports_its_only_bundled_skill(self) -> None:
        # Arrange
        with ZipFile(self.app) as bundle:
            templates = [name for name in bundle.namelist() if name.endswith("SKILL.md")]
        template = (self.repo / "peekcub" / "SKILL.md").read_text(encoding="utf8")
        location = "'" + str(self.app).replace("'", "''") + "'"
        expected = template.replace('"PeekCub.pyzw"', location)
        sut = [sys.executable, "-I", "-S", "-B", str(self.app), "story", "skill"]

        # Act
        actual = subprocess.check_output(sut, cwd=self.home, timeout=10, encoding="utf8")

        # Assert
        self.assertEqual(templates, ["peekcub/SKILL.md"])
        self.assertEqual(actual, expected)

    def test_missing_update_input_reports_extraction_failure_and_leaves_app_intact(self) -> None:
        # Arrange
        self.git("rm", "-q", "peekcub/SKILL.md")
        self.commit("Missing package input")
        self.latest = self.git("rev-parse", "HEAD").decode().strip()
        sut = UpdateTarget(self.app)

        # Act
        with patch("install_update._fetch", side_effect=self.download), \
                self.assertRaisesRegex(InstallError, "extract the app files"):
            sut.apply(self.original, self.latest, self.cancel)

        # Assert
        self.assertEqual(self.app.read_bytes(), self.archive)

    def test_failed_portable_restart_restores_the_prior_version(self) -> None:
        # Arrange
        sut = UpdateTarget(self.app, restart=True)

        # Act
        with patch("install_update._fetch", side_effect=self.download), \
                patch("install_update._handoff", return_value=None), self.assertRaisesRegex(InstallError, "restored"):
            sut.apply(self.original, self.latest, self.cancel)

        # Assert
        self.assertEqual(self.app.read_bytes(), self.archive)
        self.assertFalse(list(self.home.glob(".peekcub-*")))

    def _check_rejected_downloads(self, target: UpdateTarget) -> None:
        for response in (OSError("offline"), "f"*40):
            with patch("install_update._fetch", side_effect=[response]), self.assertRaises(InstallError):
                target.apply(self.original, self.latest, self.cancel)
            self.assertEqual(self.app.read_bytes(), self.archive)

    def test_stale_or_incomplete_downloads_never_replace_app(self) -> None:
        # Arrange
        sut = UpdateTarget(self.app)
        self._check_rejected_downloads(sut)
        self.file("scripts/server.py", "syntax error !!!")
        self.commit("Damaged release")
        self.latest = self.git("rev-parse", "HEAD").decode().strip()

        # Act
        with patch("install_update._fetch", side_effect=self.download), self.assertRaises(InstallError):
            sut.apply(self.original, self.latest, self.cancel)

        # Assert
        self.assertEqual(self.app.read_bytes(), self.archive)

    def test_another_window_and_denied_write_cannot_clobber_archive(self) -> None:
        # Arrange
        sut = UpdateTarget(self.app)

        # Act
        with patch("install_update._fetch", side_effect=self.download), \
                patch("install_update.os.replace", side_effect=PermissionError()), self.assertRaises(InstallError):
            sut.apply(self.original, self.latest, self.cancel)

        # Assert
        self.assertEqual(self.app.read_bytes(), self.archive)
        self.assertFalse(list(self.home.glob(".peekcub-*")))
        self.app.write_bytes(b"Changed after startup")
        with patch("install_update._fetch") as fetch_release, self.assertRaises(InstallError):
            sut.apply(self.original, self.latest, self.cancel)
        fetch_release.assert_not_called()
        self.assertEqual(self.app.read_bytes(), b"Changed after startup")

    def test_source_only_fast_forwards_clean_official_main(self) -> None:
        # Arrange
        # Retain the newer commit in this disposable repository, simulating
        # the origin while pointing the local branch at the previous release.
        self.git("branch", "release", self.latest)
        self.git("switch", "-q", "release")
        self.git("branch", "-f", "main", self.original)
        self.git("switch", "-q", "main")
        self.git("update-ref", "refs/remotes/origin/main", self.original)
        target = UpdateTarget(self.entry)
        self.file("unsaved.txt", "my work")
        with patch("install_update._fetch") as get, self.assertRaisesRegex(InstallError, "local changes"):
            target.apply(self.original, self.latest, self.cancel)
        get.assert_not_called()
        self.assertEqual((self.repo / "unsaved.txt").read_text(encoding="utf-8"), "my work")
        (self.repo / "unsaved.txt").unlink()
        self.git("switch", "-qc", "feature")
        with self.assertRaises(InstallError):
            target.apply(self.original, self.latest, self.cancel)
        self.git("switch", "-q", "main")
        self.git("remote", "set-url", "origin", "https://example.invalid/other.git")
        with self.assertRaises(InstallError):
            target.apply(self.original, self.latest, self.cancel)
        self.git("remote", "set-url", "origin", PROJECT + ".git")
        with patch("install_update._fetch", side_effect=self.download):
            sut = target

            # Act
            sut.apply(self.original, self.latest, self.cancel)

        # Assert
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), self.latest)
        self.assertEqual(self.git("rev-parse", "origin/main").decode().strip(), self.latest)
        self.assertEqual(self.git("status", "--porcelain"), b"")
        self.assertFalse((self.store / "FETCH_HEAD").exists())

    def _wait_for_install(self, updates: AppUpdates) -> None:
        worker = updates.worker
        if worker:
            worker.join(5)

    def test_only_authenticated_click_on_offered_version_can_install(self) -> None:
        # Arrange
        action = "updates/install/" + self.latest
        entered, unblock = threading.Event(), threading.Event()

        def wait(*args: object, history: Path | None = None) -> None:
            entered.set()
            unblock.wait(6)
        target = Mock(kind="archive", restart=False)
        target.apply.side_effect = wait
        with running(Dashboard(roots=[self.repo])) as app:
            updates = AppUpdates((self.original, "main"), enabled=False, target=target)
            app.updates = updates
            self.assertEqual(fetch(app, action, "POST")[0], 409)
            updates.result = dict(state="available", latest=self.latest, subject="New release")
            self.assertEqual(fetch(app, action)[0], 404)
            self.assertEqual(fetch(app, action, "POST", token="wrong")[0], 403)
            self.assertEqual(fetch(app, "updates/install/" + self.original, "POST")[0], 409)
            self.assertEqual(fetch(app, "updates/install/other", "POST")[0], 404)
            client = http.client.HTTPConnection(*app.server_address, timeout=6)
            try:
                client.request("POST", "/api/" + action, headers={
                    "Origin": "http://localhost", "Authorization": "Bearer " + app.token})
                self.assertEqual(client.getresponse().status, 403)
            finally:
                client.close()
            target.apply.assert_not_called()
            sut = fetch
            with ExitStack() as cleanup:
                cleanup.callback(unblock.set)

                # Act
                status, info = sut(app, action, "POST")

                # Assert
                self.assertEqual(status, 202)
                self.assertTrue(info["installing"])
                self.assertTrue(entered.wait(3))
                self.assertEqual(fetch(app, action, "POST")[0], 409)
            self._wait_for_install(updates)
            self.assertEqual(updates.status()["state"], "installed")
            self.assertEqual(fetch(app, action, "POST")[0], 409)
            target.apply.assert_called_once_with(self.original, self.latest, updates.cancelled, history=None)

    def test_browser_click_installs_restarts_and_returns_to_story(self) -> None:
        # Arrange
        sut = self._browser_update

        # Act
        errors = sut(unstamped=False)

        # Assert
        self.assertFalse(errors, errors)

    def test_unstamped_app_can_be_identified_and_updated_from_all_files(self) -> None:
        # Arrange
        snapshot = self.home / "source.zip"
        self.git("archive", "--format=zip", "--output=" + str(snapshot), self.original)
        with ZipFile(snapshot) as source:
            package(self.app, source.read, None)
        self.file("draft.txt", "saved before restart\n")
        sut = self._browser_update

        # Act
        errors = sut(unstamped=True)

        # Assert
        self.assertFalse(errors, errors)

    def _browser_update(self, *, unstamped: bool) -> list[str]:
        expect, sync_playwright, binary = self.browser_tools()
        from live_git import Checkout
        target = UpdateTarget(self.app, restart=True, roots=[self.repo])
        prefs = self.home / "PeekCub" / "preferences.json"
        # Wait for the child to release the SQLite file before removing the
        # disposable profile. The UI acknowledges Stop before server_close.
        launch_process = subprocess.Popen
        def capture(*args: list[str], **kwargs: object) -> subprocess.Popen[bytes]:
            process = launch_process(*args, **kwargs)
            if args and "--resume-window" in args[0]:
                self.addCleanup(process.wait, 12)
            return process

        with patch("install_update.subprocess.Popen", side_effect=capture), \
                patch.dict(os.environ, LOCALAPPDATA=str(self.home), XDG_CONFIG_HOME=str(self.home)), \
                patch("app_updates._fetch", side_effect=self.download) as identify, \
                patch("install_update._fetch", side_effect=self.download), \
                running(Dashboard(roots=[self.repo], preferences=prefs)) as app, sync_playwright() as pw:
            app.preferences.update("updates", "off")
            app.preferences.update("theme", "light")
            app.preferences.update("landing", "stories")
            app.stories.add(Checkout.locate(self.repo), title="Open story", commit=None if unstamped else "HEAD")
            if unstamped:
                app.updates = AppUpdates(None, target=target)
                self.assertEqual(fetch(app, "updates/on", "POST")[0], 409)
                self.assertFalse(app.updates.status()["enabled"])
            else:
                app.updates = AppUpdates((self.original, "main"), enabled=False, target=target)
                app.updates.result = dict(state="available", latest=self.latest, subject="Update PeekCub window")
            browser = pw.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page(viewport=dict(width=1200, height=820))
                page.set_default_timeout(10000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(app.origin + "/#" + app.token)
                find = page.locator
                find(".sliceOpen").click()
                expect(find(".reader")).to_be_visible()
                if unstamped:
                    find("#allFiles").click()
                    expect(find(".reader")).to_contain_text("saved before restart")
                    find("#menuButton").click()
                    find("#menuUpdate").click()
                    expect(find("#buildId")).to_contain_text("Unknown version")
                    expect(find("#autoUpdate")).to_be_hidden()
                    expect(find("#installUpdate")).to_be_hidden()
                    identify.assert_not_called()
                    find("#checkUpdate").click()
                    expect(find("#buildId")).to_contain_text(self.original[:8])
                    identify.assert_called_once()
                else:
                    find("#updateBtn").click()
                expect(find("#installUpdate")).to_have_text("Update and restart")
                expect(find("#installUpdate")).to_be_visible()
                find("#installUpdate").click()
                expect(find("html")).to_have_attribute("data-release", "new", timeout=25000)
                expect(find("#readingStory")).to_have_text("Open story")
                expect(find(".reader")).to_be_visible()
                if unstamped:
                    expect(find("#allFiles")).to_have_attribute("aria-pressed", "true")
                expect(find("html")).to_have_attribute("data-theme", "light")
                self.assertNotIn("#", page.url)
                find("#menuButton").click()
                find("#menuUpdate").click()
                expect(find("#buildId")).to_contain_text(self.latest[:8])
                expect(find("#autoUpdate")).not_to_be_checked()
                expect(find("#installUpdate")).to_be_hidden()
                page.keyboard.press("Escape")
                find("#backHome").click()
                find("#menuButton").click()
                find("#stopServer").click()
                expect(find("#stopDialog")).to_be_visible()
                find("#confirmStop").click()
                expect(find("#status")).to_have_text("Stopped")
                return errors
            finally:
                browser.close()
