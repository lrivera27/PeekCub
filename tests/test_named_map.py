"""Named outlines resolve from one pinned diff, without storing bodies or line numbers."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dashboard import DashboardCase
from test_review import CLI, FLOW
from snapshot import build_model
from live_git import LiveRepo, scan
from local_git import ReviewError
from named_map import parse_outline

SIMPLE = """# Compute via normalize
math.compute
  util.normalize"""
MATH = """# hidden-one
def compute(x, y):
    x += 1
    x = normalize(x+y)
    return x
# hidden-two
"""
CALLER = """class Checkout(Price prices, Audit audit)
{
    public int Submit(int order)
    {
        if (order < 0)
        {
            return audit.Record(order);
        }
        var total = prices.Record(order);
        return audit.Record(total);
    }
}
"""
PRICE = """class Price
{
    public int Record(int order)
    {
        Check(order);
        return AddTax(order);
    }

    private void Check(int order)
    {
        Log(order);
    }

    private int AddTax(int order)
    {
        return order + 1;
    }
}
"""
AUDIT = """class Audit
{
    public int Record<T>(
        T value) where T : Order
    {
        return 1;
    }
}
"""
ORDER = """# Submit an order
Checkout.Submit
  Price.Record
    Check
    AddTax
  Audit.Record

# Reject an invalid order
Checkout.Submit
  Audit.Record[1]"""


class NamedMapTests(DashboardCase):
    def command(self, script, args, text, *, ok=True):
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", str(CLI.with_name(script)), *args],
                                cwd=self.repo, env=dict(os.environ, PEEKCUB_HOME=str(self.home)),
                                input=text.encode(), capture_output=True, timeout=20)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertNotIn(b"hidden-", result.stdout + result.stderr)
        return result.stderr.decode()

    def order(self):
        self.file("Checkout.cs", CALLER.replace("Submit(int order)", "Submit(int order, bool test)"))
        self.file("Audit.cs", AUDIT)
        self.commit("Order entry")
        self.file("Checkout.cs", CALLER)
        self.file("Price.cs", PRICE)
        return self.reg.register(self.repo, spec=ORDER, include=["Price.cs"])

    def test_same_input_for_cli_dashboard_and_standalone_matches_coordinates(self):
        text = "\ufeff" + SIMPLE.replace("\n", "\r\n") + "\r\n"
        self.command("dashboard.py", ["add", "HEAD~", "--map"], text)
        item, = self.reg.public()
        record = self.reg.get(item["id"])
        self.assertEqual(record["outline"], SIMPLE)
        self.assertNotIn("map", record)
        self.assertNotIn("mapped", record)
        self.assertNotIn("return abs", json.dumps(record))
        self.assertNotIn("def compute", json.dumps(record))
        view = scan(record, detail=True)
        self.assertTrue(view["liveMap"])
        first = view["model"]
        self.assertTrue(first["named"])
        self.assertEqual(first["routes"][0]["title"], "Compute via normalize")
        self.command("peekcub.py", ["HEAD~", "HEAD", "--map"], text)
        html = self.preview.read_text("utf-8")
        self.assertNotIn("hidden-three", html)
        standalone = json.loads(html.split('id="snapshot">')[1].split("</script>")[0])
        self.assertEqual(json.loads(json.dumps(first["refs"])), standalone["refs"])
        self.assertEqual(first["routes"], standalone["routes"])
        old = self.reg.register(self.repo, spec=[FLOW])
        self.assertNotIn("outline", old)
        explicit = scan(old, detail=True)["model"]
        for key in ("routes", "context", "diff"):
            self.assertEqual(first[key], explicit[key])
        for k, ref in first["refs"].items():
            self.assertEqual({f:v for f,v in ref.items() if f not in ("stamp", "key")}, explicit["refs"][k])
        self.assertEqual(self.reg.register(self.repo, spec=SIMPLE)["id"], item["id"])

    def test_constructor_receivers_repeated_calls_and_generic_context(self):
        record = self.order()
        with patch("named_map.build_model", wraps=build_model) as build:
            model = scan(record, detail=True)["model"]
        groups = build.call_args.args[3]
        self.assertEqual([[s.get("call") for s in g["steps"]] for g in groups],
                         [[None, 9, 5, 6, 10], [None, 7]])
        self.assertEqual([g["title"] for g in model["routes"]], ["Submit an order", "Reject an invalid order"])
        self.assertEqual(model["routes"][0]["steps"], [[-1,"0"], [0,"1"], [1,"2"], [1,"3"], [0,"4"]])
        self.assertTrue(model["refs"]["0"]["changed"])
        self.assertTrue(model["refs"]["1"]["helper"])
        self.assertTrue(model["refs"]["4"]["context"])
        self.assertEqual(model["refs"]["4"]["versions"][1]["sigEnd"], 4)
        self.assertNotEqual(model["refs"]["4"]["key"], model["refs"]["6"]["key"])

    def test_line_shifts_preserve_names_and_refresh_declarations_and_call(self):
        record = self.order()
        old = scan(record, detail=True)["model"]
        self.file("Price.cs", PRICE.replace("        return AddTax(order);", "\n\n\n        return AddTax(order);"))
        with patch("named_map.build_model", wraps=build_model) as build:
            new = scan(record, detail=True)["model"]
        self.assertEqual(build.call_args.args[3][0]["steps"][3]["call"], 9)
        self.assertEqual(old["routes"], new["routes"])
        for k in ["1", "2", "3"]:
            before, after = old["refs"][k], new["refs"][k]
            self.assertEqual(after["key"], before["key"])
            self.assertEqual(after["versions"][1]["end"], before["versions"][1]["end"]+3)
            self.assertEqual(after["stamp"] == before["stamp"], k != "1")
        self.assertEqual(self.reg.get(record["id"]), record)
        self.assertEqual(self.reg.register(self.repo, spec=ORDER), record)

    def test_ambiguous_save_preserves_other_flows_then_recovers(self):
        record = self.order()
        self.file("Price.cs", PRICE.replace("    private int AddTax", "    public int AddTax() => 0;\n    private int AddTax"))
        paused = scan(record, detail=True)["model"]
        self.assertIn("Ambiguous", paused["mapIssue"])
        self.assertEqual([r["title"] for r in paused["routes"]], ["Reject an invalid order"])
        self.assertIn("Price.cs", [f["path"] for f in paused["diff"]])
        self.file("Price.cs", PRICE)
        restored = scan(record, detail=True)["model"]
        self.assertNotIn("mapIssue", restored)
        self.assertEqual(len(restored["routes"]), 2)
        self.file("Checkout.cs", CALLER.replace("audit.Record", "missing.Record"))
        partial = scan(record, detail=True)["model"]
        self.assertFalse(partial["routes"])
        self.assertTrue(partial["diff"])
        self.assertIn("No matching call", partial["mapIssue"])

    def test_refuse_non_calls_bad_order_and_overloads_without_replacing_record(self):
        record = self.order()
        for text, error in [
            ("# A\nCheckout.Submit\n  Audit.Record", "Multiple call sites"),
            ("# A\nCheckout.Submit\n  Price.Record[2]", "No matching call"),
            ("# A\nCheckout.Submit\n  Audit.Record[2]\n  Price.Record", "out of order"),
            ("# A\nCheckout.Submit\n  Price.Record\n  Price.Record", "out of order"),
            ("# A\nCheckout.Submit\n  Price.Unavailable", "Declaration not found"),
            ("# A\nCheckout.Submit\n  Price.Check", "No matching call"),
        ]:
            with self.subTest(text=text), self.assertRaisesRegex(ReviewError, error):
                self.reg.register(self.repo, spec=text)
        for replacement in ["// return AddTax(order);", 'Log("AddTax(order)");', "return other.AddTax(order);"]:
            self.file("Price.cs", PRICE.replace("return AddTax(order);", replacement))
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ReviewError, "No matching call"):
                self.reg.register(self.repo, spec=ORDER)
        self.assertEqual(self.reg.get(record["id"]), record)

    def test_rechecking_a_known_version_skips_the_outline(self):
        record = self.reg.register(self.repo, "HEAD~", spec=SIMPLE)
        with patch("live_git.named_model", side_effect=AssertionError("Unexpected map resolution")):
            version = scan(record)["version"] + record["revision"]
            self.assertNotIn("model", scan(record, detail=True, known=version))

    def test_parse_errors_report_the_outline_line_and_never_publish(self):
        for text in ["# Empty", "# Empty\n# Next\nmath.compute", "# First\n  orphan", "# X\nRun\nNext",
                     "# X\nRun\n    Child", "# X\nRun\n\tChild", "# X\nRun[1]", "# X\nRun\n  Call[0]",
                     "# X\nRun\n  ../target", "# X\nRun\n  Run()", "# X\nRun\n  file:20", "# X\nRun\n  x\u202e",
                     "# X\nRun\n  \x00x", "# X\nRun" + "\n  Call"*128, "# " + "a"*181 + "\nRun"]:
            with self.subTest(text=text[:40]), self.assertRaises(ReviewError):
                parse_outline(text)
        self.command("dashboard.py", ["add", "HEAD~", "--map"], "# "+"x"*65536, ok=False)
        self.assertFalse(self.reg.public())
        self.command("peekcub.py", ["HEAD~", "--map"], SIMPLE)
        prior = self.preview.read_bytes()
        err = self.command("peekcub.py", ["HEAD~", "--map"], "# A\nmath.noSuchMethod", ok=False)
        self.assertIn("line 2", err)
        self.assertEqual(self.preview.read_bytes(), prior)

    def test_explicit_move_and_rename_use_both_whole_functions(self):
        row = self.reg.register(self.repo, include=["total.py"])
        self.file("total.py", MATH.replace("compute", "total"))
        (self.repo / "math.py").unlink()
        spec = "# Move the calculation\nmath.compute -> total.total\n  util.normalize"
        record = self.reg.register(self.repo, spec=spec)
        self.assertEqual(record["id"], row["id"])
        model = scan(record, detail=True)["model"]
        old, new = model["refs"]["0"]["versions"]
        self.assertEqual((old["file"], old["line"], old["end"]), ("math.py", 2, 5))
        self.assertEqual((new["file"], new["line"], new["end"]), ("total.py", 2, 5))
        self.assertTrue(model["refs"]["0"]["changed"])
        self.assertNotIn("hidden-", json.dumps(model["context"]))
        self.assertEqual([f["kind"] for f in model["diff"]], ["D", "A"])

    def test_branch_ignores_disk_including_unchanged_context(self):
        name = self.git("branch", "--show-current").decode().strip()
        self.file("math.py", "def compute():\n    return 0\n")
        self.file("util.py", "def normalize():\n    return 'hidden-value'\n")
        record = self.reg.register(self.repo, "HEAD~", branch=name, spec=SIMPLE)
        model = scan(record, detail=True)["model"]
        self.assertEqual(model["refs"]["0"]["versions"][1]["line"], 2)
        self.assertNotIn("hidden-value", json.dumps(model))
        self.assertEqual(model["context"][0]["rows"][-1][-1], "    return abs(x)")

    def test_named_context_cannot_read_untracked_or_ignored_files_by_guessing(self):
        self.file("secret.py", "def other():\n    return 12\n")
        self.file("math.py", MATH.replace("normalize", "other"))
        outline = "# Check\nmath.compute\n  secret.other"
        with self.assertRaisesRegex(ReviewError, "Declaration not found"):
            self.reg.register(self.repo, spec=outline)
        self.file(".gitignore", "secret.py\n")
        with self.assertRaisesRegex(ReviewError, "Declaration not found"):
            self.reg.register(self.repo, include=["secret.py"], spec=outline)
        self.assertFalse(self.reg.public())

    def test_index_only_does_not_attempt_to_resolve_a_worktree_map(self):
        self.file("math.py", MATH.replace("x += 1", "x += 500"))
        record = self.reg.register(self.repo, spec=SIMPLE)
        self.git("add", "math.py")
        self.file("math.py", MATH)
        with patch("live_git.named_model", side_effect=AssertionError("No worktree map of staged data")):
            view = scan(record, detail=True)
        self.assertTrue(view["indexOnly"])
        self.assertFalse(view["model"]["routes"])

    def test_racing_save_uses_the_patch_that_was_actually_read(self):
        record = self.reg.register(self.repo, base="HEAD~", spec=SIMPLE)
        old = LiveRepo.patch
        def changed(repo, *args, **kw):
            patch_bytes = old(repo, *args, **kw)
            self.file("math.py", "def compute(newer):\n    pass\n")
            return patch_bytes
        with patch.object(LiveRepo, "patch", changed):
            first = scan(record, detail=True)["model"]
        self.assertEqual(len(first["refs"]), 2)
        self.assertIn("No matching call", scan(record, detail=True)["model"]["mapIssue"])

    def test_multiple_languages_no_special_method_or_class_names(self):
        self.file("render.ts", "export function render(x: number) {\n  return size(x);\n}\n"
                  "function size(x: number) {\n  return x*2;\n}\n")
        self.file("checkout.vb", "Public Class Basket\n  Public Function Total() As Integer\n"
                  "    Return Me.Tax()\n  End Function\n  Private Function Tax() As Integer\n"
                  "    Return 0\n  End Function\nEnd Class\n")
        self.file("shape.py", "class Drawing:\n    def draw(self):\n        return self.paint()\n"
                  "    def paint(self):\n        return 8\n")
        spec = ("# Render a shape\nrender.render\n  size\n# Price items\nBasket.Total\n  Tax\n"
                "# Draw\nDrawing.draw\n  paint")
        row = self.reg.register(self.repo, include=["render.ts", "checkout.vb", "shape.py"], spec=spec)
        model = scan(row, detail=True)["model"]
        self.assertEqual([ref["method"] for ref in model["refs"].values()],
                         ["render", "size", "Total", "Tax", "draw", "paint"])
        self.assertEqual(model["refs"]["2"]["owner"], "Basket")
        self.assertEqual(model["refs"]["4"]["owner"], "Drawing")

    def test_python_non_calls_and_duplicate_module_names_do_not_bind(self):
        self.file("math.py", MATH.replace("x = normalize(x+y)", "x = 'normalize(x+y)'"))
        with self.assertRaisesRegex(ReviewError, "No matching call"):
            self.reg.register(self.repo, spec=SIMPLE)
        self.file("math.py", MATH.replace("x = normalize(x+y)", "normalize = y\n    x = normalize(x+y)"))
        with self.assertRaisesRegex(ReviewError, "No matching call"):
            self.reg.register(self.repo, spec=SIMPLE)
        (self.repo / "other").mkdir()
        self.file("other/util.py", "def normalize(n):\n    return n\n")
        with self.assertRaisesRegex(ReviewError, "Ambiguous"):
            self.reg.register(self.repo, include=["other/util.py"], spec=SIMPLE)

    def test_static_python_imports_and_same_file_helpers(self):
        self.reg.register(self.repo, base="HEAD~")
        for prefix, expression in [("from util import normalize\n", "normalize"),
                                   ("import util as tools\n", "tools.normalize")]:
            self.file("math.py", prefix + MATH.replace("normalize", expression))
            row = self.reg.register(self.repo, spec=SIMPLE)
            self.assertEqual(scan(row, detail=True)["model"]["refs"]["1"]["file"], "util.py")
        for prefix in ["from elsewhere import normalize\n", "def normalize(value):\n    return 7\n"]:
            self.file("math.py", prefix + MATH)
            with self.assertRaisesRegex(ReviewError, "No matching call"):
                self.reg.register(self.repo, spec=SIMPLE)
        source = ("class Order:\n    def save(self):\n        return validate()\n"
                  "def validate():\n    return True\n"
                  "def create():\n    order = Order()\n    return order.save()\n")
        self.file("math.py", source)
        row = self.reg.register(self.repo, spec="# Save\nmath.create\n  Order.save\n    validate")
        model = scan(row, detail=True)["model"]
        self.assertEqual([ref["owner"] for ref in model["refs"].values()], ["math", "Order", "math"])

    def test_static_method_group_must_be_real_and_unshadowed(self):
        source = ("class Parser\n{\n    public bool Parse(string[] paths)\n    {\n"
                  "        return paths.All(IsValid);\n    }\n"
                  "    private bool IsValid(string path)\n    {\n        return true;\n    }\n}\n")
        self.file("Parser.cs", source)
        outline = "# Validate paths\nParser.Parse\n  IsValid"
        row = self.reg.register(self.repo, include=["Parser.cs"], spec=outline)
        self.assertEqual(len(scan(row, detail=True)["model"]["refs"]), 2)
        self.file("Parser.cs", source.replace("string[] paths", "string[] paths, Func<string, bool> IsValid"))
        view = scan(row, detail=True)["model"]
        self.assertFalse(view["routes"])
        self.assertIn("Validate paths", view["mapIssue"])
        self.assertIn("No matching call", view["mapIssue"])

    def test_save_then_commit_and_unrelated_edits_keep_a_named_flow(self):
        row = self.reg.register(self.repo, "HEAD~", spec=SIMPLE)
        old = scan(row, detail=True)["model"]
        self.file("math.py", "\n\n" + MATH)
        self.file("guide.txt", "Separate documentation edit\n")
        self.commit("Move source lines and add documentation")
        new = scan(row, detail=True)["model"]
        self.assertEqual(new["routes"], old["routes"])
        self.assertEqual(new["refs"]["0"]["versions"][1]["line"], 4)
        self.assertEqual(new["refs"]["0"]["stamp"], old["refs"]["0"]["stamp"])
        self.assertIn("guide.txt", [file["path"] for file in new["diff"]])
        self.assertEqual(self.reg.get(row["id"]), row)

    def test_previous_outline_survives_a_failed_revision(self):
        row = self.reg.register(self.repo, base="HEAD~", spec=SIMPLE)
        invalid = SIMPLE.replace("util.normalize", "util.wrong")
        with self.assertRaisesRegex(ReviewError, "line 3"):
            self.reg.register(self.repo, spec=invalid)
        self.assertEqual(self.reg.get(row["id"]), row)
        self.assertFalse(scan(row, detail=True)["stale"])
