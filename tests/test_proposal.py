"""Test the proposal and review commands on disposable local Git checkouts."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dashboard import DashboardCase
from test_review import CLI
from local_git import ReviewError
from proposal import proposal_view
from registrations import Registry

PLAN = """math.py:2 -> def compute(x, y, mode):
  + def verify(x):
  util.py:3"""


class ProposalTests(DashboardCase):
    def command(self, script, *args, data=PLAN, ok=True):
        result = subprocess.run([sys.executable, "-I", "-S", "-B", str(CLI.with_name(script)), *args],
                                input=data.encode(), capture_output=True, cwd=self.repo, timeout=20,
                                env=dict(os.environ, PEEKCUB_HOME=str(self.home)))
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertNotIn(b"hidden-", result.stdout + result.stderr)
        return result.stdout

    def test_before_any_edits_and_after_the_branch_moves(self):
        initial = self.git("rev-parse", "HEAD").decode().strip()
        self.command("dashboard.py", "propose", "Verify inputs", data="\ufeff" + PLAN.replace("\n", "\r\n") + "\r\n")
        item, = self.reg.public()
        self.assertEqual((item["kind"], item["label"], item["base"]), ("Proposal", "Verify inputs", initial[:10]))
        self.assertEqual(self.git("status", "--porcelain"), b"")
        self.assertFalse(self.preview.exists())
        registered = self.reg.get(item["id"])
        self.assertEqual(registered["proposal"], PLAN)
        self.assertNotIn("def normalize", next(self.home.glob("proposal-*.json")).read_text())
        self.file("math.py", "def replacement():\n    pass\n")
        self.commit("Different signature")
        self.file("util.py", "unrelated working content\n")
        view = proposal_view(registered, True, None)
        self.assertEqual(view["model"]["proposal"]["signatures"],
                         {"math.py:2": "def compute(x, y):", "util.py:3": "def normalize(x):"})
        self.assertNotIn("return abs", json.dumps(view))
        self.assertNotIn("hidden-", json.dumps(view))
        self.assertEqual(view["model"]["diff"], [])
        actual = self.reg.register(self.repo, initial)
        self.assertEqual(len(self.reg.public()), 2)
        self.assertTrue(self.reg.dismiss(item["id"]))
        self.assertEqual(self.reg.get(actual["id"]), actual)

    def test_revising_a_title_is_atomic_and_keeps_other_rows(self):
        base = self.git("rev-parse", "HEAD").decode().strip()
        row = self.reg.propose(self.repo, "Check", PLAN)
        other = self.reg.propose(self.repo, "Alternate", PLAN)
        self.assertEqual(self.reg.propose(self.repo, "Check", PLAN, base), row)
        with self.assertRaises(ReviewError):
            self.reg.propose(self.repo, "Check", "math.py:900")
        self.assertEqual(self.reg.get(row["id"]), row)
        revised = self.reg.propose(self.repo, "Check", PLAN.replace("verify", "validate"), base)
        self.assertEqual(revised["id"], row["id"])
        self.assertNotEqual(revised["revision"], row["revision"])
        self.assertEqual(self.reg.get(other["id"]), other)
        self.assertTrue(self.reg.dismiss(row["id"]))
        self.assertNotEqual(self.reg.propose(self.repo, "Check", PLAN)["id"], row["id"])

    def test_no_git_reads_on_unchanged_proposal_polls(self):
        row = self.reg.propose(self.repo, "Try", PLAN)
        with patch("proposal.LiveRepo", side_effect=AssertionError("unnecessary Git access")):
            summary = proposal_view(row, False, None)
            self.assertEqual(summary["count"], 3)
            self.assertEqual(proposal_view(row, True, summary["version"]), summary)

    def test_named_flows_share_one_proposal_and_count_only_signatures(self):
        text = ("# Check inputs\nmath.py:2\n  + def verify(x):\n\n"
                "# Save the total\nmath.py:2\n  util.py:3 -> def normalize(value):\n"
                "# Report failures\nreport.py:+ def fail(message):")
        self.command("dashboard.py", "propose", "Handle totals", data=text)
        item, = self.reg.public()
        row = self.reg.get(item["id"])
        summary = proposal_view(row, False, None)
        self.assertEqual(summary["count"], 5)
        plan = proposal_view(row, True, None)["model"]["proposal"]
        self.assertEqual(plan["text"], text)
        self.assertEqual(set(plan["signatures"]), {"math.py:2", "util.py:3"})
        self.command("peekcub.py", "HEAD", "--propose", "Handle totals", data=text)
        html = self.preview.read_text("utf-8")
        model = json.loads(html.split('id="snapshot">')[1].split("</script>")[0])
        self.assertEqual(model["proposal"], plan)

    def test_new_flow_needs_a_title_and_a_fresh_root(self):
        for invalid in ("# One\n# Two\nmath.py:2", "# Only a heading", "math.py:2\n# Empty",
                        "# Missing caller\n  util.py:3", "math.py:2\n# Two\n  + def orphan():",
                        "# \nmath.py:2", "# " + "a" * 121 + "\nmath.py:2"):
            with self.subTest(invalid=invalid), self.assertRaises(ReviewError):
                self.reg.propose(self.repo, "Invalid", invalid)
        self.assertEqual(self.reg.public(), [])

    def test_empty_lines_around_a_declaration_cannot_break_the_viewer(self):
        self.file("edge.py", "\n\n   def save(item):\n\n    pass\n")
        self.commit("Spaced declaration")
        row = self.reg.propose(self.repo, "Save", "edge.py:2-4 -> def save(item, name):")
        plan = proposal_view(row, True, None)["model"]["proposal"]
        self.assertEqual(plan["signatures"], {"edge.py:2-4": "def save(item):"})
        with self.assertRaises(ReviewError):
            self.reg.propose(self.repo, "Save", "edge.py:1-2")
        self.assertEqual(self.reg.get(row["id"]), row)

    def test_all_new_tree_and_multiline_declaration(self):
        text = "new file.py:+ def new():\n  + def check():\n  src/next.py:+ def next_():"
        item = self.reg.propose(self.repo, "New files", text)
        self.assertEqual(proposal_view(item, True, None)["model"]["proposal"]["signatures"], {})
        self.assertFalse((self.repo / "new file.py").exists())
        self.file("new file.py", "def calculate(\n    value,\n    key):\n    return key(value)\n")
        self.commit("Multiple lines")
        item = self.reg.propose(self.repo, "Reuse", "new file.py:1-3\n  util.py:3")
        self.assertEqual(proposal_view(item, True, None)["model"]["proposal"]["signatures"]["new file.py:1-3"],
                         "def calculate( value, key):")

    def test_reject_unsafe_missing_oversize_or_malformed_plans(self):
        for text in ("", "+ new()", "math.py:0", "not-tracked.py:1", "util.py:4-2", "math.py:1-17",
                     "math.py:2\nutil.py:3", "math.py:2\n   + bad()", "math.py:2\n    + bad()",
                     "math.py:2\n\t+ bad()", "math.py:2 -> ", "math.py:2\n  + " + "a"*513,
                     "../bad:1", ".git/config:1", "/absolute:+ test()", "x:y:1", "math.py:2\n  + a\x00b",
                     "math.py:2" + "\n  + ok()"*40):
            with self.subTest(text=text[:30]), self.assertRaises(ReviewError):
                self.reg.propose(self.repo, "Invalid", text)
        self.command("dashboard.py", "propose", "Too big", data="a"*16385, ok=False)
        self.assertEqual(self.reg.public(), [])

    def test_reject_non_regular_git_objects(self):
        blob = self.git("rev-parse", "HEAD:util.py").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", "120000," + blob + ",link.py")
        self.git("commit", "-q", "-m", "Git link")
        with self.assertRaises(ReviewError):
            self.reg.propose(self.repo, "No links", "link.py:3")

    def test_standalone_safe_embedding_and_cleanup(self):
        text = PLAN + "\n  + def literal(x='</ScRiPt>'):"
        self.command("peekcub.py", "HEAD", "--propose", "Inputs", data=text)
        html = self.preview.read_text("utf-8")
        self.assertIn("connect-src 'none'", html)
        self.assertEqual(html.lower().count("</script>"), 2)
        self.assertNotIn("hidden-", html)
        self.assertNotIn("return abs", html)
        data = json.loads(html.split('id="snapshot">')[1].split("</script>")[0])
        self.assertEqual(data["proposal"]["text"], text)
        self.assertEqual(self.reg.public(), [])
        self.command("peekcub.py", "HEAD", "--propose", "Inputs", data="bad", ok=False)
        self.assertEqual(self.preview.read_text("utf-8"), html)
        self.command("peekcub.py", "--clear")
        self.assertFalse(self.preview.exists())

    def test_damaged_proposal_can_be_dismissed(self):
        self.reg.propose(self.repo, "Try", PLAN)
        file, = self.home.glob("proposal-*.json")
        file.write_bytes(b"{")
        item, = Registry(self.home).public()
        self.assertEqual(item["kind"], "Unavailable")
        self.assertTrue(self.reg.dismiss(item["id"]))
