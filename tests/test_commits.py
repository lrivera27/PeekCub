"""Exercise repository history separately from the live worktree and Git graph."""
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import running
from test_stories import post
from dashboard import Dashboard
from live_git import Checkout
from local_git import ReviewError
import graph


class CommitTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.tree = Checkout.locate(self.repo)

    def history(self, **data):
        return graph.history(self.tree, dict(overview=True, **data))

    def test_visible_totals_match_first_parent_diffs_in_one_batch(self):
        self.git("switch", "-q", "-c", "topic", "HEAD~1")
        (self.repo / "new file.bin").write_bytes(b"\0binary")
        self.commit("Binary")
        self.git("switch", "-q", "-")
        self.git("merge", "-q", "--no-ff", "-m", "Merge", "topic")
        self.git("commit", "-q", "--allow-empty", "-m", "Empty")
        self.file("uncommitted", "private\n")
        items = self.history()["commits"]
        tips = [row["oid"] for row in items]
        empty, merge = tips[:2]
        self.assertEqual(len(tips), 5)
        config = {}
        graph.history(self.tree, {}, config=config)
        with patch.object(graph.LiveRepo, "stream", autospec=True, side_effect=graph.LiveRepo.stream) as git:
            counts = graph.counts(self.tree, {"tips": [*tips, merge]}, config=config)
        self.assertEqual([call.args[1] for call in git.call_args_list], ["diff-tree"])
        self.assertEqual(counts[empty]["count"], 0)
        self.assertEqual(counts[merge]["count"], 1)
        for tip in tips:
            comparison = graph.compare(self.tree, {"tip": tip})
            with self.subTest(tip=tip):
                for key in ("count", "added", "removed"):
                    self.assertEqual(counts[tip][key], comparison[key])

    def test_search_matches_commit_details_and_changed_paths_across_pages(self):
        self.file("Øresund notes.md", "added\n")
        self.commit("Guide\n\nTravel journal")
        self.git("tag", "-a", "preview", "-m", "Ready")
        self.git("branch", "release")
        self.git("commit", "-q", "--allow-empty", "-m", "Next")
        match, = self.history(query="JOURNAL øresund release")["commits"]
        self.assertEqual(match["match"], "Øresund notes.md")
        self.assertIn("tag: preview", match["refs"])
        self.assertEqual(self.history(query=match["oid"][:8])["commits"][0]["subject"], "Guide")
        self.assertEqual(self.history(branch="refs/heads/release", query="Next")["commits"], [])
        self.assertEqual(self.history(query="gone.txt")["commits"][-1]["subject"], "Base")
        self.assertEqual(graph.history(self.tree, {"query": "gone.txt"})["commits"], [])
        with patch.object(graph, "SEARCH_BATCH", 2):
            result = self.history(query="math.py")
            self.assertEqual(result["commits"], [])
            cursor = dict(query="math.py", stamp=result["stamp"], offset=result["next"])
            older = self.history(**cursor)
            self.assertEqual([c["subject"] for c in older["commits"]], ["Change", "Base"])
            self.assertIsNone(older["next"])
            self.git("branch", "moved")
            with self.assertRaisesRegex(ReviewError, "History changed"):
                self.history(**cursor)

    def test_detached_worktree_and_aliases_share_history_without_duplicate_tips(self):
        other = self.home.parent / "side"
        self.git("branch", "alias")
        self.git("worktree", "add", "-q", "--detach", str(other))
        self.git("-C", str(other), "commit", "-q", "--allow-empty", "-m", "Detached")
        for tree in (self.tree, Checkout.locate(other)):
            history = graph.history(tree, {"overview": True})
            self.assertEqual([item["subject"] for item in history["commits"]], ["Detached", "Change", "Base"])
            self.assertIn("alias", history["commits"][1]["refs"])

    def test_shallow_tip_never_uses_the_whole_tree_as_a_diff(self):
        # Model a shallow checkout entirely locally, with no clone transport.
        head, parent = self.git("rev-list", "HEAD").decode().splitlines()
        (self.store / "shallow").write_text(head + "\n", encoding="ascii", newline="\n")
        (self.store / "objects" / parent[:2] / parent[2:]).rename(self.store / "missing-parent")
        tip, = self.history()["commits"]
        self.assertEqual(graph.counts(self.tree, {"tips": [tip["oid"]]}), {})
        with self.assertRaisesRegex(ReviewError, "shallow"):
            graph.compare(self.tree, {"tip": tip["oid"]})

    def test_count_endpoint_requires_an_open_checkout_and_a_small_list_of_full_ids(self):
        with running(Dashboard(0, [self.repo], self.home)) as server:
            row, = server.list_trees()
            request = dict(tree=row["id"], tips=[row["oid"]])
            path = "/api/graph/counts"
            code, counts = post(server, request, path=path)
            self.assertEqual(code, 200)
            self.assertEqual(counts[row["oid"]]["count"], 3)
            for invalid in (dict(tree="0"*32), dict(tips=[]), dict(tips=["--all"]), dict(tips=[{}]),
                            dict(tips=[row["oid"]]*25), dict(tips=["HEAD"]), dict(base=row["oid"])):
                with self.subTest(invalid=invalid):
                    self.assertEqual(post(server, request | invalid, path=path)[0], 400)
            self.git("config", "filter.new.clean", "must-not-run")
            self.assertIn("filters", post(server, request, path=path)[1]["error"])
            self.assertEqual(server.stories.list(), [])
