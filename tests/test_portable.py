"""The standalone app can be built and exercised with the standard library and Git."""
from contextlib import contextmanager
import http.client
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from test_dashboard import DashboardCase
from dashboard import Dashboard
from build_app import build, windows
from local_git import read_bounded
from server import launch


@contextmanager
def running(dashboard):
    thread = threading.Thread(target=dashboard.run)
    thread.start()
    try:
        yield dashboard
    finally:
        dashboard.stopping.set()
        thread.join(timeout=6)
        dashboard.server_close()


def fetch(dashboard, suffix, method="GET", token=None, **headers):
    conn = http.client.HTTPConnection(*dashboard.server_address, timeout=10)
    headers.update(Authorization="Bearer " + (token or dashboard.token), Origin=dashboard.origin)
    try:
        conn.request(method, "/api/" + suffix, headers=headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


def materialize(model, previous=None):
    """Independent protocol consumer. Only keep the immediately preceding version."""
    result = {}
    for file in model["diff"]:
        path = file["path"]
        if file.get("reuse"):
            result[path] = previous[path]
            continue
        if file.get("note"):
            result[path] = (None, None)
            continue
        old = previous[path][0] if file.get("reuseBase") else file.get("base", [])
        if file["kind"] == "D":
            old = [line for _, _, removed, _ in file["edits"] for line in removed]
        new = []
        start = 0
        for a, b, removed, added in file["edits"]:
            new.extend(old[start:a-1])
            assert b == len(new)+1
            new.extend(added)
            start = a-1 + (removed if isinstance(removed, int) else len(removed))
        new.extend(old[start:])
        result[path] = old, new
    return result


class Portable(DashboardCase):
    def dashboard(self):
        app = Dashboard(port=0, roots=[self.repo], preferences=self.home / "prefs.json")
        self.addCleanup(app.server_close)
        return app

    def test_git_pipe_is_bounded_and_detects_the_first_excess_byte(self):
        class ShortPipe(BytesIO):
            def read(self, size=-1):
                if not 0 < size <= 65536:
                    raise AssertionError("Unexpected temporary buffer")
                return super().read(min(size, 5101))
        data = bytes(range(256)) * 600
        for limit in (0, 31, 65535, 65536, 65537, len(data)-1, len(data), 32*1024*1024):
            with self.subTest(limit=limit):
                source = ShortPipe(data)
                self.assertEqual(read_bounded(source, limit), data[:limit+1])
                self.assertEqual(source.tell(), min(limit+1, len(data)))

    def test_windows_release_matches_the_portable_app(self):
        with tempfile.TemporaryDirectory() as output:
            folder = Path(output) / "Path with spaces"
            windows(folder)
            with ZipFile(folder / "PeekCub-Windows.zip") as bundle:
                self.assertIsNone(bundle.testzip())
                self.assertEqual(set(bundle.namelist()), {"PeekCub.pyzw", "Readme.txt"})
                app = folder / "PeekCub.pyzw"
                self.assertEqual(bundle.read(app.name), app.read_bytes())
                self.assertIn(b"Double-click PeekCub.pyzw", bundle.read("Readme.txt"))
                self.assertFalse(any(folder.glob("*.cmd")))
            # A windowed archive still supports explicit CLI commands and the
            # generated skill must point to the file the user actually has.
            result = subprocess.run([sys.executable, "-I", "-S", "-B", str(app), "story", "skill"],
                                    cwd=folder, capture_output=True, timeout=10, encoding="utf8")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(str(app).replace("'", "''") + "' story watch", result.stdout)

    def test_build_without_git_reports_manual_checks_and_serves_the_updater(self):
        source = self.home.parent / "download"
        root = Path(__file__).resolve().parents[1]
        for name in ("scripts", "assets", "peekcub", "portable"):
            shutil.copytree(root / name, source / name, ignore=shutil.ignore_patterns("__pycache__"))
        python = [sys.executable, "-I", "-S", "-B"]
        result = subprocess.run([*python, "scripts/build_app.py", "--windows", "dist"], cwd=source,
                                check=True, capture_output=True, timeout=15)
        self.assertIn(b"Updates > Check now", result.stderr)
        env = dict(os.environ, LOCALAPPDATA=str(self.home), XDG_CONFIG_HOME=str(self.home))
        args = [*python, "dist/PeekCub.pyzw", "--no-browser", str(self.repo)]
        with subprocess.Popen(args, cwd=source, env=env, stdout=subprocess.PIPE, text=True) as process:
            try:
                self.assertIn("Private local session", process.stdout.readline())
                origin, token = process.stdout.readline().strip().split("/#")
                headers = {"Origin": origin, "Authorization": "Bearer " + token}
                conn = http.client.HTTPConnection(origin.removeprefix("http://"), timeout=5)
                try:
                    conn.request("GET", "/api/preferences", headers=headers)
                    with conn.getresponse() as response:
                        status = json.loads(response.read())["appUpdate"]
                    self.assertTrue(status["manualOnly"])
                    self.assertIsNone(status["version"])
                    self.assertEqual(status["target"], "archive")
                    self.assertFalse(status["enabled"])
                    conn.request("POST", "/api/stop", headers=headers)
                    with conn.getresponse() as response:
                        self.assertEqual(response.status, 200)
                    self.assertEqual(process.wait(timeout=5), 0)
                finally:
                    conn.close()
            finally:
                if process.poll() is None:
                    process.terminate()

    def test_same_file_edit_keeps_base_and_other_files(self):
        server = self.dashboard()
        key = server.list_trees()[0]["id"]
        self.file("math.py", "def compute(x):\n    return x**2\n")
        self.file("new text.txt", "changed\n")
        self.file("added with spaces.py", "new = 3\n")
        (self.repo / "util.py").unlink()

        def view(known=None):
            return server.current(key, True, known=known, force=True)

        first = view()
        initial = materialize(first["model"])
        self.assertEqual(initial["math.py"][1], ["def compute(x):", "    return x**2"])
        self.assertEqual(initial["added with spaces.py"], ([], ["new = 3"]))
        self.assertEqual(initial["util.py"][1], [])
        self.assertNotIn("model", view(first["version"]))
        self.file("math.py", "def compute(x):\n    return x**3\n")
        second = view(first["version"])
        items = {entry["path"]: entry for entry in second["model"]["diff"]}
        self.assertTrue(items["new text.txt"]["reuse"])
        self.assertTrue(items["math.py"]["reuseBase"])
        self.assertNotIn("base", items["math.py"])
        updated = materialize(second["model"], initial)
        self.assertEqual(updated["math.py"][1][-1], "    return x**3")
        # A tab far behind the current state gets a self-contained recovery.
        self.assertEqual(materialize(view("stale")["model"]), updated)
        self.assertEqual(materialize(view(first["version"])["model"]), updated)
        self.assertNotIn("return x**3", repr(server.cache))
        self.assertNotIn("return x**3", repr(server.hints))

        self.commit("Change the immutable base")
        self.file("math.py", "def different():\n    return 44\n")
        moved = view(second["version"])
        self.assertIn("base", moved["model"]["diff"][0])
        self.assertEqual(materialize(moved["model"])["math.py"][0], updated["math.py"][1])

    def test_counts_match_patch_and_staged_only(self):
        server = self.dashboard()
        key = server.list_trees()[0]["id"]
        original = (self.repo/"math.py").read_bytes()
        self.file("math.py", "one\ntwo\nthree\n")
        self.git("add", "math.py")
        (self.repo/"math.py").write_bytes(original)
        for mix in (False, True):
            if mix:
                self.file("math.py", "mixed\n")
                self.file("added.md", "new\nno newline")
                self.file("binary.bin", "\0not text")
                (self.repo/"util.py").unlink()
            summary = server.current(key, False)
            detail = server.current(key, True, force=True)
            self.assertEqual(summary["indexOnly"], not mix)
            for field in ("added", "removed", "count", "untracked", "staged", "state", "indexOnly"):
                self.assertEqual(summary[field], detail[field], field)
            visible = materialize(detail["model"])
            self.assertEqual(visible["math.py"][1], ["mixed"] if mix else ["one", "two", "three"])
            if mix:
                self.assertEqual(visible["binary.bin"], (None, None))

    def test_saved_recreation_preserves_deletions_and_untracked_files(self):
        server = self.dashboard()
        key = server.list_trees()[0]["id"]
        original = (self.repo / "util.py").read_text().splitlines()
        self.git("rm", "-q", "util.py", "math.py")
        self.file("util.py", "\n".join(original[:-1] + ["replacement"]) + "\n")
        self.file("draft.txt", "new\n")
        index = (self.store / "index").read_bytes()
        summary = server.current(key, False)
        saved = server.current(key, True, force=True)
        files = materialize(saved["model"])
        self.assertEqual(files["util.py"], (original, original[:-1] + ["replacement"]))
        self.assertEqual(files["math.py"][1], [])
        self.assertEqual(files["draft.txt"], ([], ["new"]))
        for result in (summary, saved):
            self.assertEqual((result["count"], result["added"], result["untracked"]), (3, 2, 1))
            self.assertEqual(result["removed"], saved["removed"])
        staged = server.current(key, True, force=True, scope="staged")
        self.assertEqual(materialize(staged["model"])["util.py"], (original, []))
        unstaged = server.current(key, True, force=True, scope="unstaged")
        self.assertEqual(materialize(unstaged["model"])["util.py"], ([], files["util.py"][1]))
        self.assertEqual((self.store / "index").read_bytes(), index)

    def test_read_only_staged_unstaged_and_partial_stage(self):
        server = self.dashboard()
        key = server.list_trees()[0]["id"]
        original = (self.repo/"math.py").read_text().splitlines()
        self.file("math.py", "STAGED\ncommon\nline one\n")
        self.git("add", "math.py")
        self.file("math.py", "STAGED\ncommon\nline two\n")
        self.file("draft.py", "fresh\n")
        index = (self.store/"index").read_bytes()
        def view(scope, known=None):
            return server.current(key, True, known=known, force=True, scope=scope)
        saved = materialize(view("saved")["model"])
        staged = materialize(view("staged")["model"])
        current = view("unstaged")
        unstaged = materialize(current["model"])
        self.assertIn("draft.py", saved)
        self.assertNotIn("draft.py", staged)
        self.assertIn("draft.py", unstaged)
        self.assertEqual(staged["math.py"][0], original)
        self.assertEqual(staged["math.py"][1], unstaged["math.py"][0])
        self.assertEqual(unstaged["math.py"][1], saved["math.py"][1])
        self.assertEqual((self.store/"index").read_bytes(), index)
        # Restaging a change outside the hunk must invalidate the cached index base.
        self.file("math.py", "NEW BASE\ncommon\nline one\n")
        self.git("add", "math.py")
        self.file("math.py", "NEW BASE\ncommon\nline two\n")
        updated = view("unstaged", current["version"])
        actual = materialize(updated["model"], unstaged)
        self.assertEqual(actual["math.py"][0], ["NEW BASE", "common", "line one"])
        self.assertEqual(actual["math.py"][1][-1], "line two")

    def test_notification_on_new_thread_or_no_native_notifications(self):
        server = self.dashboard()
        with running(server):
            key = server.list_trees()[0]["id"]
            url = "worktrees/"+key+"/view"
            options = {"X-PeekCub-Delta": "1"}
            status, initial = fetch(server, url, **options)
            self.assertEqual((status, initial["state"]), (200, "clean"))
            if server.watches[key].handles:
                with patch("dashboard.scan", side_effect=AssertionError("An idle tab should not start Git")):
                    self.assertEqual(fetch(server, url, **options)[1]["state"], "clean")
            self.file("math.py", "new value\n")
            self.assertEqual(fetch(server, url, **options)[1]["state"], "changed")
            # No notification support is a performance difference only.
            server.watches[key].close()
            self.file("math.py", "another value\n")
            self.assertEqual(materialize(fetch(server, url, **options)[1]["model"])["math.py"][1], ["another value"])
            self.assertEqual(fetch(server, "unknown")[0], 404)
            self.assertEqual(fetch(server, "worktrees", token="wrong")[0], 403)
            files = "worktrees/"+key+"/files"
            self.assertEqual(fetch(server, files, token="wrong")[0], 403)
            self.assertEqual(fetch(server, files+"/math.py")[0], 404)
            status, listing = fetch(server, files)
            self.assertEqual(status, 200)
            self.assertIsNone(listing["source"])
            self.assertIn("math.py", [row["path"] for row in listing["files"]])

    def test_idle_inventory_does_not_spawn_git_or_hide_a_save(self):
        server = self.dashboard()
        row, = server.list_trees(compact=True)
        key = row["id"]
        self.assertEqual(server.current(key, False)["state"], "clean")
        if server.watches[key].handles:
            with patch.object(server.trees, "public", side_effect=AssertionError("Unexpected Git discovery")):
                self.assertEqual(server.list_trees(compact=True)[0]["summary"]["state"], "clean")
        self.file("math.py", "notice this save\n")
        self.assertTrue(server.list_trees(compact=True)[0]["stale"])
        self.assertEqual(server.current(key, False)["state"], "changed")
        with patch.object(server.trees, "public", wraps=server.trees.public) as refresh:
            server.list_trees(compact=True, force=True)
            refresh.assert_called_once()
        self.git("switch", "-qc", "feature-branch")
        row, = server.list_trees(compact=True)
        self.assertEqual(row["label"], "feature-branch")
        self.assertTrue(row["stale"])

    def test_one_time_launch_and_reload(self):
        server = self.dashboard()
        with running(server), patch("server.open_default", return_value=True) as browser:
            timer = launch(server, True)
            self.addCleanup(timer.cancel)
            key = server.open_ticket
            self.assertNotIn(server.token, browser.call_args.args[0])
            self.assertEqual(fetch(server, "session", "POST", token="wrong")[0], 403)
            status, data = fetch(server, "session", "POST", token=key)
            self.assertEqual(status, 200)
            self.assertTrue(data["token"] == server.token)
            self.assertEqual(fetch(server, "session", "POST", token=key)[0], 403)

            def send(window, action):
                return fetch(server, "window/"+action, "POST", **{"X-PeekCub-Window": window})[0]
            old, new = secrets.token_hex(16), secrets.token_hex(16)
            self.assertEqual(send(old, "open"), 200)
            self.assertEqual(send(old, "close"), 200)
            self.assertIsNotNone(server.close_at)
            self.assertEqual(send(new, "open"), 200)
            self.assertIsNone(server.close_at)
            self.assertEqual(send(old, "close"), 200)
            self.assertIsNone(server.close_at)
            self.assertEqual(send(new, "close"), 200)
            self.assertIsNotNone(server.close_at)

    def test_folder_access_uses_native_choice_and_only_lasts_one_session(self):
        with running(Dashboard(port=0)) as server:
            self.assertEqual(fetch(server, "open", "POST")[0], 404)
            def choose():
                return self.repo
            server.choose_checkout = choose
            self.assertTrue(fetch(server, "preferences")[1]["canOpen"])
            self.assertEqual(fetch(server, "open", "POST", token="wrong")[0], 403)
            self.assertEqual(fetch(server, "open?path=anything", "POST")[0], 404)
            self.assertEqual(fetch(server, "open")[0], 404)
            self.assertEqual(fetch(server, "worktrees")[1], [])
            server.choose_checkout = lambda: None
            self.assertEqual(fetch(server, "open", "POST"), (200, {}))
            server.choose_checkout = lambda: self.repo.parent
            self.assertIn("error", fetch(server, "open", "POST")[1])
            self.assertEqual(fetch(server, "worktrees")[1], [])
            server.choose_checkout = choose
            for _ in range(2):
                status, picked = fetch(server, "open", "POST")
                self.assertEqual((status, picked["project"]), (200, self.repo.name))
            tree, = fetch(server, "worktrees")[1]
            self.assertEqual(tree["group"], picked["group"])
            self.assertEqual(tree["location"], str(self.repo))
        with Dashboard(port=0) as other:
            self.assertEqual(other.list_trees(), [])

    def test_picker_rejects_empty_git_directory(self):
        with tempfile.TemporaryDirectory() as folder, running(Dashboard(0)) as server:
            root = Path(folder)
            (root / ".git").mkdir()
            server.choose_checkout = lambda: root
            self.assertIn("error", fetch(server, "open", "POST")[1])
            self.assertNotIn(root, server.trees.selected)

    def test_repository_identity_and_landing_preference(self):
        with tempfile.TemporaryDirectory() as folder:
            # Identical name, HEAD and files, with independent Git directories.
            other = Path(folder) / self.repo.name
            shutil.copytree(self.repo, other)
            preferences = self.home / "settings.json"
            with running(Dashboard(0, [self.repo, other], preferences)) as server:
                rows = fetch(server, "worktrees")[1]
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0]["project"], rows[1]["project"])
                self.assertNotEqual(rows[0]["group"], rows[1]["group"])
                server.choose_checkout = lambda: other
                picked = fetch(server, "open", "POST")[1]
                self.assertEqual(picked["group"], next(r["group"] for r in rows if r["location"] == str(other)))
                self.assertEqual(fetch(server, "preferences/landing/all", "POST")[0], 200)
                self.assertEqual(fetch(server, "preferences/landing/invalid", "POST")[0], 400)
                self.assertEqual(fetch(server, "preferences/startup/stories", "POST")[0], 200)
                self.assertEqual(fetch(server, "preferences/startup/invalid", "POST")[0], 400)
                self.assertEqual(fetch(server, "preferences/sort/commit", "POST")[0], 200)
            with Dashboard(0, preferences=preferences) as reopened:
                self.assertEqual(reopened.preferences.values, {
                    "landing": "all", "startup": "stories", "sort": "commit", "hideClean": True})
            self.assertNotIn(str(other), preferences.read_text())

    def test_browser_repository_drilldown_and_history(self):
        expect, sync_playwright, binary = self.browser_tools()
        with tempfile.TemporaryDirectory() as folder, sync_playwright() as pw:
            other = Path(folder) / "second-location" / self.repo.name
            shutil.copytree(self.repo, other)
            self.file("math.py", "updated in the first repository\n")
            browser = pw.chromium.launch(executable_path=binary)
            try:
                with running(Dashboard(0, [self.repo, other])) as server:
                    server.choose_checkout = lambda: other
                    page = browser.new_page(viewport={"width": 1180, "height": 760})
                    errors = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    page.goto(server.origin + "/#" + server.token)
                    cards = page.locator(".repoCard:visible")
                    expect(cards).to_have_count(2)
                    expect(page.locator("#listTitle")).to_have_text("Repositories")
                    expect(page.locator("#cleanFilter")).to_be_hidden()
                    expect(cards.filter(has_text="second-location").locator(".repoStatus")).to_have_text("Clean")
                    search = page.locator("#searchReviews")
                    search.fill("second-location")
                    expect(cards).to_have_count(1)
                    search.press("Enter")
                    expect(page.locator("#projectPath")).to_have_text(str(other))
                    expect(search).to_have_value("")
                    expect(page.locator("#emptyReason")).to_have_text("All worktrees are clean.")
                    (other / "math.py").write_text("edit in the second repository\n")
                    changes = page.locator(".watchRow:visible")
                    expect(changes).to_have_count(1, timeout=10000)
                    expect(changes.locator(".watchHint")).to_have_text(str(other))
                    search.fill("Change")
                    changes.click()
                    expect(page.locator("#diffPanes")).to_contain_text("edit in the second repository")
                    page.locator("#backHome").click()
                    expect(search).to_have_value("Change")
                    expect(page.locator("#projectPath")).to_have_text(str(other))
                    page.locator("#backRepos").click()
                    expect(search).to_have_value("second-location")
                    expect(cards).to_have_count(1)
                    expect(cards).to_be_focused()
                    search.fill("")
                    expect(cards).to_have_count(2)
                    page.locator("#browseAll").click()
                    expect(changes).to_have_count(2)
                    page.locator("#openRepo").click()
                    expect(page.locator("#projectPath")).to_have_text(str(other))
                    expect(changes).to_have_count(1)
                    page.go_back()
                    expect(changes).to_have_count(2)
                    page.go_forward()
                    expect(changes).to_have_count(1)
                    expect(page.locator("#projectPath")).to_have_text(str(other))
                    self.assertEqual(errors, [])
                    page.close()
            finally:
                browser.close()

    def test_app_has_no_runtime_packages(self):
        with tempfile.TemporaryDirectory() as output:
            artifact = Path(output) / "PeekCub.pyz"
            build(artifact)
            with ZipFile(artifact) as package:
                self.assertTrue(all(name.endswith((".py", ".html")) or name == "peekcub/SKILL.md"
                                    for name in package.namelist()))
                self.assertIn("app_updates.py", package.namelist())
                self.assertIn("_peekcub_version.py", package.namelist())
                shell = package.read("viewer.html")
                self.assertIn(b'id="diffPanes"', shell)
                self.assertNotIn(b'__JS__', shell)
            result = subprocess.run([sys.executable, "-I", "-S", "-B", str(artifact), "--help"],
                                    cwd=output, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0)
            self.assertIn(b"--browser", result.stdout)

    def test_split_diff_pairs_the_first_equal_match_and_preserves_syntax_and_search(self):
        expect, sync_playwright, binary = self.browser_tools()
        self.file("RetryPolicy.cs", "private const int DelayMs = 200;\nreturn true;\n")
        self.commit("Retry policy")
        self.file("RetryPolicy.cs", "private const int BaseDelayMs = 250;\n"
                                    "private const int MaxDelayMs = 4000;\nreturn true;\n")
        with running(self.dashboard()) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.goto(server.origin + "/#" + server.token)
                find = page.locator
                find(".watchRow").click()
                find("#sideBySide").click()
                before = find(".sourceLine.before").filter(has_text="DelayMs")
                after = find(".sourceLine.after").filter(has_text="BaseDelayMs")
                expect(after).to_be_visible()
                self.assertEqual(before.get_attribute("data-line"), after.get_attribute("data-line"))
                expect(after.locator(".delta .type")).to_have_text("Base")
                expect(after.locator(".delta .literal")).to_have_text("250")
                expect(find(".sourceLine.after .control")).to_have_text("return")
                find("#findBtn").click()
                find("#findQuery").fill("250")
                expect(after.locator(".activeHit")).to_have_text("250")
                find("#findQuery").press("Escape")
                expect(after.locator(".delta .literal")).to_have_text("250")
            finally:
                browser.close()

    def test_split_search_stays_aligned_through_resizing_and_scrolling(self):
        expect, sync_playwright, binary = self.browser_tools()
        lines = ["\t" * 5 + f"const cost{i} = calculate(price, tax, quantity);" for i in range(1500)]
        lines[2:4] = ["left marker", "markermarker"]
        self.file("billing.ts", "\n".join(lines) + "\n")
        self.commit("Billing")
        lines[2] = "right marker"
        for i in range(6, len(lines), 2):
            lines[i] += " // changed"
        self.file("billing.ts", "\n".join(lines) + "\n")
        with running(self.dashboard()) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#" + server.token)
                find = page.locator
                find(".watchRow").click()
                find("#sideBySide").click()
                find("#wrapLines").click()
                left, right = find(".reader").all()
                find("#findBtn").click()
                query = find("#findQuery")
                query.fill("marker")
                expect(find("#matchCount")).to_have_text("1 / 4")
                expect(left.locator(".activeHit")).to_have_text("marker")
                expect(right.locator(".activeHit")).to_have_count(0)
                query.press("Enter")
                expect(left.locator(".activeHit")).to_have_count(0)
                expect(right.locator(".activeHit")).to_have_text("marker")
                query.press("Enter")
                expect(find(".activeHit")).to_have_count(2)
                first = right.locator(".activeHit").bounding_box()["x"]
                query.press("Enter")
                self.assertGreater(right.locator(".activeHit").bounding_box()["x"], first)
                expect(find("#matchCount")).to_have_text("4 / 4")
                query.press("Enter")
                expect(find("#matchCount")).to_have_text("1 / 4")
                query.press("Shift+Enter")
                expect(find("#matchCount")).to_have_text("4 / 4")
                query.press("Escape")
                expect(find(".hit")).to_have_count(0)

                page.keyboard.press("Control+g")
                find("#jumpNumber").fill("808")
                find("#jumpNumber").press("Enter")
                current = right.locator(".current")
                expect(current).to_contain_text("cost807")
                line = current.element_handle()
                grip = find("#resizeFiles").bounding_box()
                x, y = grip["x"] + grip["width"] / 2, grip["y"] + 20
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x + 150, y, steps=12)
                page.mouse.up()
                expect(current).to_be_in_viewport(ratio=1)
                self.assertTrue(line.evaluate("e=>e.isConnected"))
                self.assertAlmostEqual(current.bounding_box()["y"], left.locator(".current").bounding_box()["y"], delta=1)
                for side, other, offset in [(left, right, 800), (right, left, -550)]:
                    side.evaluate("(e,by)=>e.scrollTop+=by", offset)
                    page.wait_for_function("""() => {
                      const [a,b]=document.querySelectorAll('.reader');
                      return Math.abs(a.scrollTop-b.scrollTop)<=1;
                    }""")
                    self.assertAlmostEqual(side.evaluate("e=>e.scrollTop"), other.evaluate("e=>e.scrollTop"), delta=1)
                page.keyboard.press("End")
                expect(right.locator("code").filter(has_text="cost1499")).to_be_in_viewport()
                page.keyboard.press("Home")
                expect(left.locator("code").filter(has_text="cost0 ")).to_be_in_viewport()
                self.assertEqual(errors, [])
            finally:
                browser.close()

    def test_browser_reading_and_switching_comparisons(self):
        expect, sync_playwright, binary = self.browser_tools()
        path = "Service.cs"
        lines = ["class Service {"] + [f"    int value{i} = {i};" for i in range(2, 20000)] + ["}"]
        self.file(path, "\n".join(lines)+"\n")
        self.commit("Full service")
        lines[19] = "    int total = 17;"
        self.file(path, "\n".join(lines)+"\n")
        self.git("add", path)
        lines[19:20] = ["    // Calculate the total before saving",
                        "    int total = 18;", "    " + "/* long comment */ " * 10]
        lines[8000] = "    int middle = 8000;"
        lines[12000] = "// needle" + "\tword" * 900 + " needle"
        self.file(path, "\n".join(lines)+"\n")
        self.file("util.py", "print(7)\n")
        index = (self.store / "index").read_bytes()
        with running(self.dashboard()) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 790})
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(server.origin+"/#"+server.token)
                page.locator(".watchRow").click()
                expect(page.locator("#fileName")).to_have_text(path)
                page.locator("#sideBySide").click()
                page.locator("#wrapLines").click()
                page.locator("#compare").select_option("staged")
                expect(page.locator("#diffPanes")).to_contain_text("total = 17;")
                expect(page.locator(".fileItem")).to_have_count(1)
                page.locator("#compare").select_option("unstaged")
                expect(page.locator("#diffPanes")).to_contain_text("total = 18;")
                expect(page.locator("#meta")).to_contain_text("Index")
                left, right = page.locator(".reader").all()
                a = left.locator("code").filter(has_text="total = 17;")
                b = right.locator("code").filter(has_text="total = 18;")
                self.assertAlmostEqual(a.bounding_box()["y"], b.bounding_box()["y"], delta=1)
                expect(a.locator(".delta")).to_have_text("17")
                expect(b.locator(".delta")).to_have_text("18")
                page.keyboard.press("Control+g")
                page.locator("#jumpNumber").fill("16000")
                page.keyboard.press("Enter")
                expect(right.locator(".current")).to_contain_text("value15998")
                top = right.evaluate("v=>v.scrollTop")
                page.locator('.fileItem[aria-label="util.py"]').click()
                page.locator('.fileItem[aria-label="Service.cs"]').click()
                self.assertAlmostEqual(right.evaluate("v=>v.scrollTop"), top, delta=1)
                page.keyboard.press("Control+f")
                page.locator("#findQuery").fill("value1")
                expect(page.locator("#matchCount")).to_contain_text(" / ")
                self.assertGreater(int(page.locator("#matchCount").inner_text().split("/")[-1].replace(",", "")), 40)
                query = page.locator("#findQuery")
                query.fill("needle")
                expect(page.locator("#matchCount")).to_have_text("1 / 2")
                query.press("Enter")
                expect(page.locator("#matchCount")).to_have_text("2 / 2")
                expect(right.locator(".activeHit")).to_be_in_viewport(ratio=1)
                self.assertAlmostEqual(left.evaluate("v=>v.scrollTop"), right.evaluate("v=>v.scrollTop"), delta=1)
                query.press("Shift+Enter")
                expect(page.locator("#matchCount")).to_have_text("1 / 2")
                expect(right.locator(".activeHit")).to_be_in_viewport(ratio=1)
                query.fill("middle")
                expect(right.locator(".activeHit")).to_have_text("middle")
                page.keyboard.press("Escape")
                original = right.element_handle()
                self.file("util.py", "print(12345)\nprint(67890)\n")
                expect(page.locator('.fileItem[aria-label="util.py"] .added')).to_have_text("+2", timeout=8000)
                self.assertTrue(original.evaluate("e=>e.isConnected"))
                lines[8000] = "    int revised = 9000;"
                self.file(path, "\n".join(lines)+"\n")
                expect(page.locator("#diffPanes")).to_contain_text("revised = 9000;", timeout=8000)
                expect(page.locator("#fileName")).to_have_text(path)
                self.assertLess(page.locator(".sourceLine").count(), 180)
                page.locator("#menuButton").click()
                page.locator("#theme").click()
                expect(page.locator("html")).to_have_attribute("data-theme", "light")
                page.locator("#backHome").click()
                expect(page.locator(".watchRow")).to_be_visible()
                self.assertEqual((self.store/"index").read_bytes(), index)
                self.assertEqual(errors, [])
            finally:
                browser.close()
