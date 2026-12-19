"""The automatic map is local, optional, and derived from each saved diff."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dashboard import DashboardCase
from test_review import CLI
from auto_map import declarations, paths
from live_git import LiveRepo, scan
from registrations import Registry

OLD = """def submit(item):
    return save(item)

def save(item):
    return item
"""
NEW = """def submit(item):
    return save(item)

def save(item, check=True):
    if check:
        validate(item)
    return item

def validate(item):
    return bool(item)
"""


def names(model):
    return [ref["method"] for ref in model["refs"].values()]


class LiveMapTests(DashboardCase):
    def test_cross_file_calls_follow_imports_in_source_order_without_an_outline(self):
        self.file("orders.py", "def checkout():\n    pass\n\ndef cancel():\n    pass\n")
        self.file("ledger.py", "def write():\n    pass\n\ndef refund():\n    pass\n")
        self.file("pricing.py", "def total():\n    pass\n")
        self.commit("Before checkout")
        row = self.reg.register(self.repo, live_map=True)
        self.file("orders.py", "from pricing import total\nimport ledger as store\n"
                  "def checkout():\n    validate()\n    amount = total()\n    store.write(amount)\n"
                  "def validate():\n    return True\ndef cancel():\n    store.refund(1)\n")
        self.file("ledger.py", "def write(amount):\n    return amount\ndef refund(n):\n    return -n\n")
        self.file("pricing.py", "def total():\n    return 10\n")
        view = scan(row, detail=True)["model"]
        self.assertEqual(names(view), ["checkout", "validate", "total", "write", "cancel", "refund"])
        self.assertEqual([route["steps"] for route in view["routes"]],
                         [[[-1,"0"], [0,"1"], [0,"2"], [0,"3"]], [[-1,"4"], [0,"5"]]])
        self.assertEqual(view["context"], [])
        self.assertTrue(view["automatic"])

    def test_cross_file_receivers_need_unambiguous_evidence(self):
        row = self.reg.register(self.repo, live_map=True)
        self.file("util.py", "def normalize(x):\n    return x\n")
        for source in ("def run():\n    normalize(1)", "def run():\n    util.normalize(1)",
                       "import util\ndef run(util):\n    util.normalize(1)",
                       "from util import normalize\nnormalize = custom\ndef run():\n    normalize(1)",
                       "import util\ndef run():\n    util.normalize(1)\n    util.normalize(2)",
                       "import util\ndef run():\n    return 'util.normalize(1)'"):
            with self.subTest(source=source):
                self.file("math.py", source+"\n")
                view = scan(row, detail=True)["model"]
                self.assertEqual(len(view["routes"]), 2)
        self.file("math.py", "import util\ndef run():\n    util.normalize(1)\n")
        self.assertEqual(len(scan(row, detail=True)["model"]["routes"]), 1)
        (self.repo / "other").mkdir()
        self.file("other/util.py", "def normalize(x):\n    return 0\n")
        row = self.reg.register(self.repo, include=["other/util.py"])
        self.assertEqual(len(scan(row, detail=True)["model"]["routes"]), 3)

    def test_cross_file_typed_receiver_and_cycle_are_bounded(self):
        self.file("Order.cs", "class Order(Audit audit) {\n    void Save() {\n        audit.Log();\n    }\n}\n")
        self.file("Audit.cs", "class Audit {\n    void Log() {\n        Write();\n    }\n}\n")
        row = self.reg.register(self.repo, live_map=True, include=["Order.cs","Audit.cs"])
        model = scan(row, detail=True)["model"]
        self.assertEqual(names(model), ["Save", "Log"])
        self.assertEqual(len(model["routes"]), 1)
        self.file("Audit.cs", "class Audit(Order order) {\n    void Log() {\n        order.Save();\n    }\n}\n")
        model = scan(row, detail=True)["model"]
        self.assertCountEqual(names(model), ["Save", "Log"])
        self.assertEqual(len(model["routes"]), 1)

    def test_static_module_imports_match_the_exact_changed_file(self):
        (self.repo / "lib").mkdir()
        self.file("lib/price.ts", "export function total() {\n    return 10;\n}\n")
        self.file("price.ts", "export function total() {\n    return 20;\n}\n")
        row = self.reg.register(self.repo, live_map=True, include=["app.ts", "price.ts", "lib/price.ts"])
        for prefix, arg, call, linked in [
            ('import { total } from "./lib/price";', '', 'total()', True),
            ("import * as prices from './lib/price.ts';", '', 'prices.total()', True),
            ("import * as prices from './lib/price.ts';", 'prices', 'prices.total()', False),
            ('import { total } from "other/price";', '', 'total()', False),
            ('import { total } from "./missing/price";', '', 'total()', False),
            ('import { total } from "./lib/price";', 'total', 'total()', False),
            ('/*\nimport { total } from "./lib/price";\n*/', '', 'total()', False),
        ]:
            with self.subTest(prefix=prefix, arg=arg):
                self.file("app.ts", prefix+"\nfunction run("+arg+") {\n    return "+call+";\n}\n")
                view = scan(row, detail=True)["model"]
                self.assertEqual(len(view["routes"]), 2 if linked else 3)
                if linked:
                    self.assertEqual(view["refs"]["1"]["file"], "lib/price.ts")

    def test_local_and_imported_calls_on_one_line_keep_source_order(self):
        self.file("view.tsx", "import { write } from './store';\nimport { total } from './bill';\n"
                  "function save() {\n  write(); verify(); total();\n}\nfunction verify() {\n  return true;\n}\n")
        self.file("store.ts", "export function write() {\n  return true;\n}\n")
        self.file("bill.ts", "export function total() {\n  return 1;\n}\n")
        row = self.reg.register(self.repo, live_map=True, include=["view.tsx", "store.ts", "bill.ts"])
        view = scan(row, detail=True)["model"]
        self.assertEqual(names(view), ["save", "write", "verify", "total"])
        self.assertEqual(len(view["routes"]), 1)

    def test_busy_first_file_does_not_spend_the_entire_map_budget(self):
        self.file("math.py", "".join(f"def f{i}():\n    return {i}\n" for i in range(70)))
        self.file("util.py", "def normalize(x):\n    return x\n")
        row = self.reg.register(self.repo, live_map=True)
        model = scan(row, detail=True)["model"]
        self.assertEqual(len(model["refs"]), 64)
        self.assertIn("normalize", names(model))
        self.assertTrue(model["limited"])
        self.assertEqual(len(model["diff"]), 2)

    def test_limited_tree_always_keeps_the_changed_method_before_context(self):
        paths = [f"group{i}.py" for i in range(20)]
        for path in paths:
            self.file(path, "def caller():\n    return child()\n\ndef child():\n    return 1\n")
        self.commit("Shared context")
        for path in paths:
            self.file(path, "def run():\n    pass\n\ndef more():\n    pass\n"
                      "def caller():\n    return child()\n\ndef child():\n    return 2\n")
        row = self.reg.register(self.repo, live_map=True)
        model = scan(row, detail=True)["model"]
        self.assertEqual({r["file"] for r in model["refs"].values() if not r["context"]}, set(paths))
        self.assertEqual(names(model).count("child"), 20)
        self.assertEqual(len(model["refs"]), 64)

    def begin(self):
        self.file("math.py", OLD)
        self.commit("Starting point")
        return self.reg.register(self.repo, live_map=True)

    def test_start_clean_follow_edits_and_drop_removed_calls(self):
        row = self.begin()
        waiting = scan(row, detail=True)
        self.assertTrue(waiting["liveMap"])
        self.assertEqual(waiting["state"], "clean")
        before = next(self.home.glob("review-*.json")).read_bytes()
        self.file("math.py", NEW)
        first = scan(row, detail=True)
        model = first["model"]
        self.assertTrue(model["automatic"])
        self.assertEqual(names(model), ["submit", "save", "validate"])
        self.assertEqual(model["routes"][0]["steps"], [[-1, "0"], [0, "1"], [1, "2"]])
        self.assertTrue(model["refs"]["0"]["context"])
        self.assertTrue(model["refs"]["1"]["changed"])
        self.assertTrue(model["refs"]["2"]["helper"])
        self.file("math.py", "\n"+NEW.replace("        validate(item)", "        print(item)"))
        updated = scan(row, detail=True)["model"]
        self.assertEqual(len(updated["routes"]), 2)
        self.assertEqual(len(updated["routes"][0]["steps"]), 2)
        self.assertEqual(updated["refs"]["1"]["key"], model["refs"]["1"]["key"])
        self.assertEqual(updated["refs"]["1"]["versions"][1]["line"], 5)
        self.assertEqual(next(self.home.glob("review-*.json")).read_bytes(), before)
        self.file("math.py", OLD)
        self.assertEqual(scan(row)["state"], "clean")

    def test_cli_enables_live_maps_once_without_changing_the_base(self):
        original = self.reg.register(self.repo)
        self.file("math.py", NEW)
        args = [sys.executable, "-I", "-S", "-B", str(CLI.with_name("dashboard.py")), "add", "--live-map"]
        for _ in range(2):
            subprocess.run(args, cwd=self.repo, env=dict(os.environ, PEEKCUB_HOME=str(self.home)),
                           check=True, capture_output=True, timeout=20)
        reg = Registry(self.home)
        self.assertEqual(len(reg.public()), 1)
        row = reg.get(original["id"])
        self.assertEqual(row["base"], original["base"])
        self.assertIn("save", names(scan(row, detail=True)["model"]))
        self.assertNotIn("def save", next(self.home.glob("*.json")).read_text())

    def test_manual_map_wins_and_stale_locations_revert_to_inference(self):
        self.begin()
        self.file("math.py", NEW)
        spec = [{"title":"Deliberate selection", "steps":[
            {"name":"save","file":"math.py","before":[4,5],"after":[4,7]}]}]
        row = self.reg.register(self.repo, spec=spec)
        first = scan(row, detail=True)["model"]
        self.assertEqual(names(first), ["save"])
        self.assertEqual(first["routes"][0]["title"], "Deliberate selection")
        self.file("math.py", "\n"+NEW)
        second = scan(row, detail=True)["model"]
        self.assertTrue(second["automatic"])
        self.assertEqual(names(second), ["submit", "save", "validate"])

    def test_incomplete_save_keeps_diff_and_recovers_without_an_agent(self):
        row = self.begin()
        self.file("math.py", "def save(name,\n")
        partial = scan(row, detail=True)
        self.assertEqual(partial["model"]["routes"], [])
        self.assertTrue(partial["model"]["diff"][0]["rows"])
        self.file("math.py", NEW)
        result = scan(row, detail=True)
        self.assertTrue(result["model"]["routes"])
        with patch("live_git.automatic_model", side_effect=AssertionError("Already visible")):
            next_view = scan(row, detail=True, known=result["version"]+row["revision"])
            self.assertNotIn("model", next_view)

    def test_untracked_file_must_be_named_and_the_default_stays_diff_only(self):
        plain = self.reg.register(self.repo)
        self.file("other.py", NEW)
        self.file("private.py", OLD)
        self.assertEqual(scan(plain)["state"], "clean")
        diff = self.reg.register(self.repo, include=["other.py"])
        self.assertEqual(scan(diff, detail=True)["model"]["routes"], [])
        live = self.reg.register(self.repo, live_map=True)
        model = scan(live, detail=True)["model"]
        self.assertEqual(names(model), ["submit", "save", "validate"])
        self.assertEqual([f["path"] for f in model["diff"]], ["other.py"])

    def test_branch_reads_committed_source_and_only_when_requested(self):
        row = self.begin()
        self.file("math.py", NEW)
        self.commit("Changed save")
        branch = self.git("branch", "--show-current").decode().strip()
        branch_row = self.reg.register(self.repo, base=row["base"], branch=branch, live_map=True)
        self.file("math.py", "def different():\n    return 8\n")
        with patch("live_git.automatic_model", side_effect=AssertionError("No summary scan")):
            self.assertEqual(scan(branch_row)["state"], "changed")
        model = scan(branch_row, detail=True)["model"]
        self.assertEqual(names(model), ["submit", "save", "validate"])

    def test_renamed_declaration_keeps_the_previous_name(self):
        row = self.begin()
        self.file("math.py", OLD.replace("save", "persist"))
        view = scan(row, detail=True)["model"]
        self.assertEqual(names(view), ["submit", "persist"])
        self.assertTrue(view["refs"]["1"]["changed"])
        self.assertEqual(view["refs"]["1"]["versions"][0]["line"], 4)

    def test_large_file_cannot_exhaust_the_diffs_final_head_check(self):
        self.file("math.py", "#\n"*101000 + "value = 1\n")
        self.commit("Large source")
        row = self.reg.register(self.repo, live_map=True)
        self.file("math.py", "#\n"*101000 + "value = 2\n")
        view = scan(row, detail=True)
        self.assertEqual((view["added"], view["removed"]), (1, 1))
        self.assertEqual(view["model"]["routes"], [])

    def test_save_between_patch_and_map_never_mixes_two_versions(self):
        row = self.begin()
        self.file("math.py", NEW)
        original = LiveRepo.patch

        def save_again(repo, *args, **kwargs):
            patch_bytes = original(repo, *args, **kwargs)
            self.file("math.py", OLD)
            return patch_bytes

        with patch.object(LiveRepo, "patch", save_again):
            view = scan(row, detail=True)
        self.assertEqual(names(view["model"]), ["submit", "save", "validate"])
        self.assertEqual(scan(row)["state"], "clean")

    def test_disambiguate_paths_and_include_class_methods_in_source_order(self):
        self.file("part.py", "class Part:\n    pass\n\nvalue = 1\n")
        self.commit("Class")
        row = self.reg.register(self.repo, live_map=True)
        self.file("part.py", "class Part:\n    def fresh(self):\n        return 1\n\nvalue = 1\n\ndef second():\n    return 2\n")
        self.assertEqual(names(scan(row, detail=True)["model"]), ["fresh", "second"])

    def test_unrelated_methods_are_not_inferred_as_calls(self):
        text = ("class A:\n    def call(self):\n        return self.secret()\n\n"
                "class B:\n    def secret(self):\n        return 'unrelated'\n")
        self.file("math.py", text)
        self.commit("Two classes")
        row = self.reg.register(self.repo, live_map=True)
        self.file("math.py", text.replace("call(self)", "call(self, arg)"))
        result = scan(row, detail=True)["model"]
        self.assertEqual(names(result), ["call"])
        self.assertNotIn("unrelated", str(result["refs"]))
        self.assertIn("unrelated", str(result["diff"]))


class OutlineTests(unittest.TestCase):
    def test_callback_resolution_respects_language_case_rules(self):
        csharp = ["decimal Total() {", "    var subtotal = Subtotal();", "    return subtotal;", "}"]
        vb = ["Function Total(subtotal As Callback)", "    Return Subtotal()", "End Function"]
        self.assertEqual(declarations(csharp, ".cs")[0].calls, [(2, "Subtotal")])
        self.assertEqual(declarations(vb, ".vb")[0].calls, [])

    def test_callback_parameters_do_not_link_to_an_unrelated_function(self):
        cases = {
            ".py": ["def invoke(save):", "    return save(1)", "def save(n):", "    return 2"],
            ".cs": ["int invoke(Func<int, int> save) {", "    return save(1);", "}",
                    "int save(int n) {", "    return 2;", "}"],
            ".ts": ["function invoke(save: Callback) {", "    return save(1);", "}",
                    "function save(n: number) {", "    return 2;", "}"],
            ".vb": ["Function invoke(save As Callback)", "    Return save(1)", "End Function",
                    "Function save(n As Integer)", "    Return 2", "End Function"],
        }
        for ext, lines in cases.items():
            with self.subTest(ext=ext):
                first, second = declarations(lines, ext)
                self.assertEqual((first.name, second.name), ("invoke", "save"))
                self.assertEqual(first.calls, [])

    def test_python_local_binding_does_not_call_a_file_level_function(self):
        source = ["def invoke(handler):", "    save = handler", "    return save(1)",
                  "def save(n):", "    return n"]
        self.assertEqual(declarations(source, ".py")[0].calls, [])

    def test_dotted_return_type_does_not_hide_an_overload(self):
        lines = ["int Run() {", "  return Get(1);", "}", "int Get() {", "  return 2;", "}",
                 "System.Int32 Get(int x) {", "  return x;", "}"]
        groups = list(paths("x.cs", ".cs", [], lines, [((1, 1), ([], lines))], 64))
        self.assertEqual([[s["name"] for s in g["steps"]] for g in groups], [["Run"]])

    def test_expression_bodied_overload_does_not_point_to_another_method(self):
        lines = ["int Load() {", "    return Save(1);", "}",
                 "int Save() {", "    return 0;", "}", "int Save(int x) => x;"]
        groups = list(paths("x.cs", ".cs", [], lines, [((1, 1), ([], lines))], 64))
        self.assertEqual([[s["name"] for s in g["steps"]] for g in groups], [["Load"]])

    def test_scope_of_a_braced_method(self):
        lines = ["class A {", "  int Run() {", "    return this.Other();", "  }", "}",
                 "class B {", "  int Other() {", "    return 1;", "  }", "}"]
        groups = list(paths("x.cs", ".cs", [], lines, [((1, 1), ([], lines))], 64))
        self.assertEqual([[s["name"] for s in g["steps"]] for g in groups], [["Run"], ["Other"]])

    def test_braces_multiline_uses_calls_but_ignores_strings_and_comments(self):
        for ext, header, child in [
                (".cs", "public int Run(", "private int Save()"),
                (".ts", "export function Run(", "function Save()"),
                (".js", "const Run = (", "const Save = () =>")]:
            with self.subTest(ext=ext):
                lines = ["class Entry() {", header, "    value", ")"+(" =>" if ext == ".js" else ""),
                         "{", '  log("Save() {"); // Save()', '  /* Save() */', "  return Save();",
                         "}", child+" {", "  return 2;", "}", "}"]
                methods = declarations(lines, ext)
                self.assertEqual([m.name for m in methods], ["Run", "Save"])
                self.assertEqual(methods[0].span(), [2,4,9])
                self.assertEqual(methods[0].calls, [(6, "log"), (8, "Save")])
                self.assertEqual(methods[1].span(), [10,10,12])

    def test_vb_blocks_keep_the_entire_function(self):
        lines = ["Public Async Function Load(", " name As String) As Task", "  ' Save()",
                 '  Log("Save()")', "  Me.Save()", "End Function", "Private Sub Save()", "End Sub"]
        methods = declarations(lines, ".vb")
        self.assertEqual(methods[0].span(), [1,2,6])
        self.assertEqual(methods[0].calls, [(4,"Log"),(5,"Save")])
        self.assertEqual(methods[1].span(), [7,7,8])

    def test_no_guessed_calls_for_overloads_or_unrelated_receivers(self):
        lines = ["int Run(){", "  outside.Save();", "  Check();", "}",
                 "int Save(){","  return 4;","}",
                 "int Check(){","  return 1;","}",
                 "int Check(int id){","  return id;","}"]
        groups = list(paths("safe.cs",".cs",[],lines,[((1,1),([],lines))],64))
        self.assertEqual([[s["name"] for s in g["steps"]] for g in groups], [["Run"],["Save"]])
