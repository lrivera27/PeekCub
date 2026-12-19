"""Exercise the agent workflow through the real CLI and a private local registry."""
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dashboard import DashboardCase
from test_review import CLI
from live_git import scan
from local_git import ReviewError
from proposal import proposal_view

PLAN = """# Validate totals
math.compute -> def calculate(x, y, tax):
  + def verify(x):
  util.normalize

# Print a receipt
receipt.py:+ def receipt(order):"""
IMPLEMENTED = """from util import normalize

def calculate(x, y, tax):
    verify(x)
    return normalize(x+y+tax)

def verify(value):
    return value >= 0
"""


class WorkflowTests(DashboardCase):
    def run_agent(self, *args, text="", code=0):
        result = subprocess.run([sys.executable, "-I", "-S", "-B", CLI.with_name("dashboard.py"), *args],
                                input=text.encode(), capture_output=True, cwd=self.repo, timeout=20,
                                env=dict(os.environ, PEEKCUB_HOME=str(self.home)))
        output = (result.stdout + result.stderr).decode("utf8")
        self.assertEqual(result.returncode, code, output)
        self.assertNotIn(str(self.repo), output)
        self.assertNotIn("hidden-", output)
        self.assertNotIn("def ", output)
        self.assertNotIn("http", output)
        return output

    def test_start_once_and_check_without_opening_the_browser_or_changing_the_index(self):
        self.assertIn("start", self.run_agent("check", code=1))
        self.assertEqual(self.reg.public(), [])
        self.run_agent("start", "Réviser les totaux 🐻", "receipt.py")
        row = self.reg.current_review(self.repo)
        before = next(self.home.glob("review-*.json")).read_bytes()
        self.assertIn("receipt.py", self.run_agent("check", code=1))
        self.file("receipt.py", "def receipt(order):\n    return order.id\n")
        self.file("private.py", "hidden-one\n")
        self.file("math.py", IMPLEMENTED)
        self.run_agent("start", "Réviser les totaux 🐻")
        self.assertEqual(self.reg.current_review(self.repo), row)
        status = self.run_agent("check")
        self.assertIn("Réviser les totaux 🐻", status)
        self.assertIn("2 files", status)
        self.assertIn("diff only", status)
        self.assertFalse(scan(row, detail=True)["model"]["routes"])
        self.assertNotIn("private.py", status)
        self.assertNotIn(row["id"], status)
        self.assertEqual(len(status.splitlines()), 1)
        self.assertIn("private.py", self.run_agent("check", "private.py", code=1))
        self.assertEqual(next(self.home.glob("review-*.json")).read_bytes(), before)
        self.assertEqual(self.git("diff", "--cached"), b"")

    def test_approved_plan_carries_names_paths_and_order_into_saved_changes(self):
        self.run_agent("propose", "Totals", text=PLAN)
        proposal, = self.reg.public()
        original = self.reg.get(proposal["id"])
        model = proposal_view(original, True, None)["model"]
        self.assertEqual(model["proposal"]["signatures"]["math.compute"], "def compute(x, y):")
        self.assertEqual(model["proposal"]["files"]["util.normalize"], "util.py")
        self.assertNotIn("return", json.dumps(model))
        for _ in range(2):
            self.run_agent("start", "Totals", "--proposal")
        record = self.reg.current_review(self.repo)
        self.assertEqual(record["base"], original["base"])
        self.assertEqual(record["include"], ["receipt.py"])
        self.assertEqual(len(self.reg.public()), 2)
        self.assertEqual(self.reg.public()[1]["proposalId"], proposal["id"])
        self.assertEqual(scan(record)["state"], "clean")
        self.assertNotIn("def calculate", json.dumps(record))
        self.file("math.py", IMPLEMENTED)
        self.assertIn("receipt.py", self.run_agent("check", code=1))
        self.file("receipt.py", "def receipt(order):\n    return order.id\n")
        self.assertIn("2 flows", self.run_agent("check", "math.py"))
        model = scan(record, detail=True)["model"]
        self.assertEqual([r["title"] for r in model["routes"]], ["Validate totals", "Print a receipt"])
        self.assertEqual([r["method"] for r in model["refs"].values()],
                         ["calculate", "verify", "normalize", "receipt"])
        self.assertTrue(model["refs"]["0"]["changed"])
        self.assertTrue(model["refs"]["2"]["context"])
        self.file("math.py", IMPLEMENTED.replace("verify(x)", "other(x)"))
        self.assertIn("No matching call", self.run_agent("check", code=1))
        self.file("math.py", "\n\n"+IMPLEMENTED)
        self.assertIn("2 flows", self.run_agent("check"))
        self.reg.dismiss(proposal["id"])
        self.assertNotIn("proposalId", self.reg.public()[0])
        self.assertIn("2 flows", self.run_agent("check"))

    def test_no_implicit_plan_reuse_and_no_switch_to_a_different_base(self):
        self.run_agent("propose", "Totals", text=PLAN)
        self.run_agent("start", "Totals")
        prior = self.reg.current_review(self.repo)
        self.assertNotIn("outline", prior)
        self.assertIn("No matching proposal", self.run_agent("start", "Other", "--proposal", code=1))
        self.assertEqual(self.reg.current_review(self.repo), prior)
        self.reg.dismiss(prior["id"])
        self.file("math.py", IMPLEMENTED)
        self.commit("Move the branch")
        self.assertIn("--base", self.run_agent("start", "Totals", "--proposal", code=1))
        self.run_agent("start", "Totals", "--proposal", "--base", "HEAD~")
        self.assertEqual(self.reg.current_review(self.repo)["base"], prior["base"])

    def test_exact_file_keeps_both_preview_and_map_on_the_selected_declaration(self):
        (self.repo / "other").mkdir()
        self.file("other/util.py", "def normalize(value):\n    return 1\n")
        self.commit("Two modules")
        with self.assertRaisesRegex(ReviewError, "path:method"):
            self.reg.propose(self.repo, "Use the right one", "util.normalize")
        title = "Use the right one"
        self.run_agent("propose", title, text="other/util.py:normalize -> def normalize(value, sign):")
        self.run_agent("start", title, "--proposal")
        self.file("util.py", "def normalize(value):\n    return 2\n")
        self.assertIn("changed declaration", self.run_agent("check", code=1))
        self.file("other/util.py", "def normalize(value, sign):\n    return sign\n")
        view = scan(self.reg.current_review(self.repo), detail=True)["model"]
        self.assertEqual(view["refs"]["0"]["file"], "other/util.py")
        self.assertEqual(len(view["diff"]), 2)

    def test_ranges_and_multiline_class_methods_can_both_be_reused(self):
        self.file("Costs.cs", "class Price {\n    int Total(\n        int count) {\n        return count;\n    }\n}\n")
        self.commit("Class")
        self.run_agent("propose", "Cost", text="# Cost\nCosts.cs:Price.Total -> int Total(int count, int fee)\n"
                                              "# Tax\nmath.py:2 -> def compute(x, y, tax):")
        self.run_agent("start", "Cost", "--proposal")
        self.file("Costs.cs", "class Price {\n    int Total(int count, int fee) {\n        return 0;\n    }\n}\n")
        self.file("math.py", "def compute(x, y, tax):\n    return x+y+tax\n")
        self.assertIn("2 flows", self.run_agent("check"))

    def test_unresolved_plan_never_replaces_a_live_review(self):
        initial = self.reg.register(self.repo, title="Existing")
        self.run_agent("propose", "New", text="new.py:+ undecided")
        self.assertIn("without --proposal", self.run_agent("start", "New", "--proposal", code=1))
        self.assertEqual(self.reg.current_review(self.repo), initial)
        for row in ("missing.call", "../other.py:call", "math.unknown", ".git/config:call"):
            with self.subTest(row=row), self.assertRaises(ReviewError):
                self.reg.propose(self.repo, "New", row)

    def test_paste_only_changed_lines_and_reject_stale_or_invalid_feedback(self):
        row = self.reg.propose(self.repo, "Totals", PLAN)
        header = "@revise " + proposal_view(row, True, None)["model"]["proposalKey"]
        for bad in ("", "\n3   unknown", "\n0 math.compute", "\n2 math.compute\n2 util.normalize",
                    "\n1000 never.found", " all\n  math.compute"):
            with self.subTest(bad=bad), self.assertRaises(ReviewError):
                self.reg.propose(self.repo, "Totals", header+bad)
            self.assertEqual(row, self.reg.get(row["id"]))
        update = header + "\n3   + def verify(order):"
        self.run_agent("propose", "Totals", text=update)
        latest = self.reg.get(row["id"])
        self.assertEqual(latest["proposal"], PLAN.replace("verify(x)", "verify(order)"))
        self.assertIn("changed", self.run_agent("propose", "Totals", text=update, code=1))
        self.assertEqual(self.reg.get(row["id"]), latest)
        key = proposal_view(latest, True, None)["model"]["proposalKey"]
        self.run_agent("propose", "Totals", text=f"@revise {key} all\nmath.compute\n  util.normalize")
        self.assertEqual(self.reg.get(row["id"])["proposal"], "math.compute\n  util.normalize")

    def test_revising_a_plan_does_not_relabel_or_mutate_an_existing_live_map(self):
        plan = self.reg.propose(self.repo, "Totals", PLAN)
        self.run_agent("start", "Totals", "--proposal")
        live = self.reg.current_review(self.repo)
        self.assertEqual(self.reg.public()[1]["proposalId"], plan["id"])
        self.reg.propose(self.repo, "Totals", PLAN.replace("verify(x)", "verify(order)"))
        self.assertNotIn("proposalId", self.reg.public()[1])
        self.assertEqual(self.reg.current_review(self.repo), live)

    def test_check_distinguishes_staged_and_committed_content(self):
        self.run_agent("start", "Totals")
        self.file("math.py", IMPLEMENTED)
        self.git("add", "math.py")
        self.assertIn("staged", self.run_agent("check", code=1))
        self.file("math.py", self.git("show", "HEAD:math.py").decode())
        self.assertIn("Index only", self.run_agent("check", code=1))
        branch = self.git("branch", "--show-current").decode().strip()
        self.run_agent("start", "Previous", "--base", "HEAD~", "--branch", branch)
        self.assertIn("3 files", self.run_agent("check", "--branch", branch))

    def test_dashboard_reports_pending_paths_and_offers_diff_only_for_text(self):
        self.run_agent("start", "Update docs", "notice.md")
        row = self.reg.current_review(self.repo)
        self.file("new text.txt", "Changed\n")
        summary = scan(row)
        self.assertFalse(summary["canMap"])
        self.assertEqual(summary["missing"], 1)
        self.assertNotIn("notice.md", json.dumps(summary))
        self.file("notice.md", "Documentation\n")
        self.assertEqual(scan(row)["missing"], 0)
        self.assertIn("diff only", self.run_agent("check"))
        self.file("math.py", IMPLEMENTED)
        self.assertFalse(scan(row)["canMap"])
        self.run_agent("add", "--live-map")
        self.assertTrue(scan(self.reg.current_review(self.repo))["canMap"])
