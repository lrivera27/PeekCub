"""Check story tracking with real, disposable checkouts and the packaged CLI."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import shutil
import subprocess
import sys
from unittest.mock import patch

from test_dashboard import DashboardCase, MARKUP
from test_portable import fetch, materialize, running
from build_app import build
from dashboard import Dashboard
from live_git import Checkout
from local_git import ReviewError
from stories import StoryStore, checkout_at, recent_commits


def post(app, data, *, origin=None, content_type="application/json"):
    client = http.client.HTTPConnection(*app.server_address, timeout=12)
    headers = {"Authorization": "Bearer " + app.token, "Origin": origin or app.origin,
               "Content-Type": content_type}
    try:
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        client.request("POST", "/api/stories", body, headers)
        response = client.getresponse()
        return response.status, json.loads(response.read())
    finally:
        client.close()


class StoryTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.path = self.home / "PeekCub" / "stories.sqlite3"
        self.app = Dashboard(roots=[self.repo], preferences=self.path.with_name("preferences.json"))
        self.addCleanup(self.app.server_close)
        self.stories = self.app.stories
        self.tree = Checkout.locate(self.repo)
        self.view = self.app.story_reader.view
        self.summary = self.app.story_summaries.read
        self.head = self.git("rev-parse", "HEAD").decode().strip()

    def add(self, **options):
        return self.stories.add(self.tree, title="Checkout", **options)["id"]

    def test_work_committed_during_selection_is_included_and_branch_is_checked(self):
        branch = self.git("branch", "--show-current").decode().strip()
        displayed = dict(head=self.head, branch=branch)
        self.file("math.py", "saved during selection\n")
        self.commit("Finish work")
        item = self.add(displayed=displayed)
        self.assertEqual(self.stories.get(item)[0]["baseline"], self.head)
        self.assertEqual(self.summary(item)["count"], 1)
        self.assertEqual(materialize(self.view(item)["model"])["math.py"][1], ["saved during selection"])
        self.git("switch", "-qc", "other")
        with self.assertRaisesRegex(ReviewError, "branch changed"):
            self.add(displayed=displayed)

    def test_live_changes_survive_commit_and_pause_on_another_branch(self):
        item = self.add()
        self.assertEqual(self.view(item)["state"], "clean")
        self.file("math.py", "first edit\n")
        self.git("add", "math.py")
        self.file("math.py", "saved edit\n")
        self.file("extra.txt", "also new\n")
        self.file(".gitignore", "ignored\n")
        self.file("ignored", "secret text\n")
        original_index = (self.store / "index").read_bytes()
        first = self.view(item, force=True)
        files = materialize(first["model"])
        self.assertEqual(files["math.py"][1], ["saved edit"])
        self.assertEqual(files["extra.txt"], ([], ["also new"]))
        self.assertNotIn("ignored", files)
        self.assertEqual((self.store / "index").read_bytes(), original_index)
        self.assertNotIn("model", self.view(item, first["version"]))
        self.commit("Member discount")
        self.assertEqual(self.add(), item)
        self.assertEqual(self.stories.get(item)[0]["baseline"], self.head)
        committed = self.view(item, force=True)
        self.assertEqual(materialize(committed["model"]), files)
        self.assertNotEqual(first["tip"], committed["tip"])
        self.assertEqual(self.summary(item)["count"], len(files))
        self.git("switch", "-qc", "other")
        with self.assertRaisesRegex(ReviewError, "switched branches"):
            self.view(item, force=True)
        self.git("switch", "-q", "-")
        self.assertEqual(materialize(self.view(item, force=True)["model"]), files)

    def test_pinned_commit_range_and_initial_commit_use_immutable_files(self):
        original = self.add(commit="HEAD~1")
        first = self.view(original)
        self.assertEqual(first["model"]["labels"][0], "Empty tree")
        self.assertEqual(materialize(first["model"])["gone.txt"], ([], ["deleted text"]))
        item = self.add(commit="HEAD")
        self.assertEqual(self.add(commit=self.head, base="HEAD^"), item)
        before = self.view(item)
        self.assertEqual(materialize(before["model"])["new text.txt"], ([], [MARKUP]))
        self.file("math.py", "edited after pin\n")
        self.commit("Update checkout")
        self.file("math.py", "unrelated change\n")
        self.assertEqual(self.view(item, force=True), before)
        self.assertNotIn("model", self.view(item, before["version"]))
        span = self.add(commit="HEAD", base="HEAD~2")
        diff = self.view(span)
        self.assertEqual(materialize(diff["model"])["math.py"][1], ["edited after pin"])
        for field in ("added", "removed", "count"):
            self.assertEqual(self.summary(span)[field], diff[field])
        self.assertEqual(recent_commits(self.tree)[0]["subject"], "Update checkout")

    def test_cli_story_rechecks_recreated_file_against_original_baseline(self):
        self.cli("add", "Checkout")
        item = json.loads(self.cli("list", "--json"))[0]["slices"][0]["id"]
        original = (self.repo / "util.py").read_text().splitlines()
        self.git("rm", "-q", "util.py")
        self.file("util.py", "first version\n")
        before = self.view(item)
        self.stories.edit("review", item, before["version"])
        self.assertTrue(self.summary(item, force=True)["reviewed"])
        self.file("util.py", "other version\n")
        self.assertFalse(self.summary(item, force=True)["reviewed"])
        after = self.view(item, force=True)
        self.assertNotEqual(before["version"], after["version"])
        self.git("commit", "-qm", "Remove utility")
        after = self.view(item, force=True)
        self.assertEqual(materialize(after["model"])["util.py"], (original, ["other version"]))

    def test_review_checks_contents_even_when_counts_match(self):
        item = self.add()
        self.file("util.py", "same length 1\n")
        before = self.view(item)
        self.stories.edit("review", item, before["version"])
        self.assertTrue(self.view(item, before["version"])["reviewed"])
        old = self.summary(item)
        self.file("util.py", "same length 2\n")
        with patch("diff_data.pack", side_effect=AssertionError("List must not load full files")):
            new = self.summary(item, force=True)
        self.assertEqual(new["added"], old["added"])
        self.assertEqual(new["removed"], old["removed"])
        self.assertTrue(old["reviewed"])
        self.assertFalse(new["reviewed"])
        self.assertIsNone(self.stories.get(item)[1])
        for memory in (self.app.story_reader.memo, self.app.story_summaries.recent, self.stories.list()):
            self.assertNotIn("same length", repr(memory))
        self.assertNotIn(b"same length", self.path.read_bytes())
        self.assertNotIn(b"hidden-one", self.path.read_bytes())

    def test_local_story_database_is_shared_and_edits_are_atomic(self):
        self.assertEqual(self.stories.list(), [])
        self.assertFalse(self.path.exists())
        def save(n):
            db = StoryStore(self.path)
            try:
                return db.add(self.tree, title="CHECKOUT" if n % 2 else "Checkout", commit="HEAD")
            finally:
                db.close()

        with ThreadPoolExecutor(max_workers=4) as workers:
            saved = list(workers.map(save, range(6)))
        self.assertEqual(sum(r["added"] for r in saved), 1)
        first, = {r["id"] for r in saved}
        second = self.add(name="Slice two")
        with self.assertRaises(ReviewError):
            self.stories.edit("edit-slice", second, dict(title="Rolled back", position=99))
        self.assertEqual(self.stories.list()[0]["slices"][1]["title"], "Slice two")
        self.stories.edit("edit-slice", second, dict(title="Otro cambio", position=1))
        story, = self.stories.list()
        self.assertEqual([s["id"] for s in story["slices"]], [second, first])
        self.stories.edit("rename-story", story["id"], "Revisión")
        self.stories.close()
        reopened, = self.stories.list()
        self.assertEqual(reopened["title"], "Revisión")
        self.assertEqual(reopened["slices"][0]["title"], "Otro cambio")
        self.stories.edit("remove", second)
        self.assertIsNone(self.view(second))
        self.stories.edit("delete-story", story["id"])
        self.assertIsNone(self.stories.get(first))
        self.assertEqual(self.stories.list(), [])

    def test_only_local_commits_and_valid_names_are_saved(self):
        sub = self.repo / "nested"
        sub.mkdir()
        self.assertEqual(checkout_at(sub), self.tree)
        for kwargs in (dict(commit="missing-branch"), dict(commit="-x"), dict(commit=""), dict(commit="HEAD:path"),
                       dict(commit="HEAD", base="HEAD"), dict(name="   "), dict(name="two\nlines"),
                       dict(base="missing"), dict(commit=["HEAD"])):
            with self.subTest(options=kwargs), self.assertRaises(ReviewError):
                self.add(**kwargs)
        self.assertEqual(self.stories.list(), [])

    def test_story_routes_session_bound_and_limited_to_selected_checkouts(self):
        with running(self.app) as app:
            status, (tree,) = fetch(app, "worktrees")
            self.assertEqual(status, 200)
            data = dict(action="add", tree=tree["id"], title="Group one", name=MARKUP)
            self.assertEqual(fetch(app, "stories", token="wrong")[0], 403)
            self.assertEqual(post(app, data, origin="http://localhost")[0], 403)
            self.assertEqual(post(app, data, content_type="text/plain")[0], 400)
            for bad in (dict(data, root=str(self.repo)), dict(data, tree=str(self.repo)),
                        dict(data, tree="0"*32), b"not json", b"x"*8193, None):
                self.assertEqual(post(app, bad)[0], 400)
            self.assertEqual(fetch(app, "stories"), (200, []))
            self.assertEqual(fetch(app, "stories/commits/" + tree["id"])[1][0]["oid"], self.head)
            status, value = post(app, data)
            self.assertEqual(status, 200)
            item = value["result"]["id"]
            self.assertEqual(value["stories"][0]["slices"][0]["title"], MARKUP)
            self.assertNotIn("root", value["stories"][0]["slices"][0])
            self.assertEqual(post(app, dict(action="move", id=item, value=True))[0], 400)
            path = "stories/" + item
            self.assertEqual(fetch(app, path)[1]["state"], "clean")
            self.file("util.py", "review me\n")
            _, diff = fetch(app, path+"/view", **{"X-PeekCub-Refresh": "1"})
            self.assertEqual(materialize(diff["model"])["util.py"][1], ["review me"])
            self.assertEqual(post(app, dict(action="review", id=item, value=diff["version"]))[0], 200)
            self.assertTrue(fetch(app, "stories")[1][0]["slices"][0]["reviewed"])
            self.assertEqual(post(app, dict(action="remove", id=item))[0], 200)
            self.assertEqual(fetch(app, path+"/view")[0], 404)

    def cli(self, *args, success=True):
        env = dict(os.environ, LOCALAPPDATA=str(self.home), XDG_CONFIG_HOME=str(self.home))
        archive = self.home / "PeekCub's viewer.pyz"
        if not archive.exists():
            self.home.mkdir(exist_ok=True)
            build(archive)
        process = subprocess.run([sys.executable, "-I", "-S", "-B", str(archive), "story", *args],
                                 cwd=self.repo, env=env, capture_output=True, text=True,
                                 encoding="utf8", timeout=20)
        self.assertEqual(process.returncode, 0 if success else 1, process.stderr)
        return process.stdout

    def test_packaged_commands_share_the_ui_index_without_a_server(self):
        skill = self.cli("skill")
        self.assertIn("name: peekcub", skill.splitlines())
        self.assertIn("PeekCub''s viewer.pyz' story add", skill)
        self.assertNotIn('"PeekCub.pyzw"', skill)
        self.assertEqual(self.cli("list", "--json").strip(), "[]")
        self.assertFalse(self.path.exists())
        self.cli("add", "Checkout", "--label", "Pending work")
        self.cli("add", "Checkout", "--worktree", str(self.repo), "--commit", "HEAD")
        self.cli("add", "Checkout", "--commit", "unknown", success=False)
        story, = self.stories.list()
        live, pin = story["slices"]
        self.cli("move", pin["id"], "1")
        self.cli("rename", pin["id"], "Revisión")
        self.assertIn("1. Revisión", self.cli("list"))
        self.assertEqual(json.loads(self.cli("list", "--json")), self.stories.list())
        self.cli("remove", live["id"])
        self.assertEqual(self.stories.list()[0]["slices"][0]["id"], pin["id"])

    def test_browser_cli_and_worktree_review_round_trip(self):
        try:
            from playwright.sync_api import sync_playwright, expect
        except ImportError:
            self.skipTest("Playwright unavailable")
        binary = shutil.which("chromium") or shutil.which("google-chrome")
        if not binary:
            self.skipTest("Chromium unavailable")
        self.file("math.py", "a live edit\n")
        with running(self.app) as app, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=binary)
            page = browser.new_page()
            page.set_default_timeout(8000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(app.origin + "/#" + app.token)
            find = page.locator
            find(".addToStory").click()
            find("#storyName").fill("Checkout")
            find("#sliceLabel").fill("Live draft")
            find("#saveSlice").click()
            expect(find(".sliceOpen")).to_have_count(1)
            find(".appendSlice").click()
            find("#useCommit").click()
            find("#saveSlice").click()
            expect(find(".sliceTitle")).to_have_text(["Live draft", "Change"])
            self.cli("add", "Another story", "--commit", "HEAD~1")
            expect(find(".storyCard")).to_have_count(2, timeout=9500)
            find("#searchReviews").fill("live draft")
            find("#searchReviews").press("Enter")
            expect(find(".reader")).to_contain_text("a live edit")
            find("#reviewSlice").click()
            expect(find("#reviewSlice")).to_have_attribute("aria-pressed", "true")
            self.file("math.py", "another edit\n")
            expect(find(".reader")).to_contain_text("another edit", timeout=10000)
            expect(find("#reviewSlice")).to_have_attribute("aria-pressed", "false")
            page.keyboard.press("Shift+ArrowRight")
            expect(find("#sliceIndex")).to_have_text("2 / 2")
            expect(find("#nextSlice")).to_be_disabled()
            expect(find("#status")).to_have_text("Pinned")
            expect(find("#storyJump optgroup")).to_have_count(2)
            find("#storyJump").select_option(index=0)
            expect(find("#readingStory")).to_have_text("Another story")
            expect(find(".reader")).to_be_visible()
            page.reload()
            expect(find("#readingStory")).to_have_text("Another story")
            find("#backHome").click()
            expect(find("#listTitle")).to_be_visible()
            expect(find("#listTitle")).to_have_text("Stories")
            page.set_viewport_size(dict(width=360, height=740))
            expect(find(".storyCard")).to_have_count(2)
            self.assertTrue(page.evaluate("document.querySelector('#dashboard').scrollWidth <= innerWidth"))
            self.assertEqual(errors, [])
            browser.close()
