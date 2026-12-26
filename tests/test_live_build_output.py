"""Keep untracked build directories out of live reviews without changing Git."""
from test_dashboard import DashboardCase
from test_portable import running
from dashboard import Dashboard
from live_git import Checkout, scan
from worktrees import Worktrees


class LiveBuildOutputTests(DashboardCase):
    def write(self, name, content="generated\n"):
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        self.file(name, content)

    def test_first_build_preserves_staged_files_and_ordinary_new_files(self):
        project = self.home.parent / "new project"
        self.git("init", "-q", "--template=", str(project))
        (project / "bin").mkdir()
        (project / "bin/run.cmd").write_bytes(b"echo starting\n")
        (project / "bin/output.dll").write_bytes(b"\0generated")
        (project / "Program.cs").write_bytes(b"// First save\n")
        self.git("-C", str(project), "add", "--", "bin/run.cmd")
        trees = Worktrees([project])
        entry, = trees.public()
        row = trees.get(entry["id"])
        for scope, expected in (("saved", {"Program.cs", "bin/run.cmd"}),
                                ("staged", {"bin/run.cmd"}), ("unstaged", {"Program.cs"})):
            with self.subTest(scope=scope):
                review = scan(row, scope=scope, detail=True)
                self.assertEqual(review["count"], len(expected))
                self.assertEqual({f["path"] for f in review["model"]["diff"]}, expected)

    def test_builds_do_not_affect_counts_versions_or_incremental_edits(self):
        self.git("config", "core.ignorecase", "false")
        row = self.checkout()
        for folder in ("bin", "obj", "src/Lib/Bin", "test/Lib.Tests/OBJ/Debug/net10.0"):
            self.write(folder + "/output.dll")
        for detail in (False, True):
            result = scan(row, detail=detail)
            self.assertEqual((result["state"], result["count"], result["untracked"]), ("clean", 0, 0))
            self.assertNotIn("model", result)

        visible = {"Program.cs", "lib/binary/main.cs", "src/object/test.cs", "test/output.bin",
                   "tools/bin", "tools/obj", "src/Lib.Tests/ExampleTests.cs"}
        for path in visible:
            self.write(path, "source\n")
        self.file("math.py", "tracked edit\n")
        memo = {}
        summary = scan(row, memo=memo)
        first = scan(row, detail=True, memo=memo, changes=set())
        unstaged = scan(row, detail=True, scope="unstaged")
        for result in (summary, first, unstaged):
            self.assertEqual((result["count"], result["untracked"]), (len(visible) + 1, len(visible)))
            self.assertEqual((result["added"], result["removed"]), (len(visible) + 1, 6))
        for result in (first, unstaged):
            self.assertEqual({f["path"] for f in result["model"]["diff"]}, visible | {"math.py"})

        self.write("obj/second.g.cs")
        self.assertEqual(scan(row, verify=True)["version"], first["version"])
        self.file("Program.cs", "source\nnext line\n")
        update = scan(row, detail=True, memo=memo, known=first["version"], changes={"Program.cs"})
        self.assertTrue(update["model"]["partial"])
        self.assertEqual(update["count"], first["count"])
        self.assertEqual(update["added"], first["added"] + 1)

    def test_sidebar_and_live_story_ignore_284_build_files_without_gitignore(self):
        expect, playwright, binary = self.browser_tools()
        for folder in ("bin", "obj", "tests/Store.Tests/bin", "tests/Store.Tests/obj"):
            for i in range(71):
                self.write(f"{folder}/Debug/net10.0/output{i}.dll")
        self.write("Program.cs", "source\n")
        self.write("tests/Store.Tests/StoreTests.cs", "test\nsecond line\n")
        self.assertFalse((self.repo / ".gitignore").exists())
        app = Dashboard(roots=[self.repo], preferences=self.home / "PeekCub" / "preferences.json")
        app.preferences.values["landing"] = "stories"
        with running(app), playwright() as pw:
            app.stories.add(Checkout.locate(self.repo), title="Build and test")
            browser = pw.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page()
                page.set_default_timeout(8000)
                page.goto(app.origin + "/#" + app.token)
                find = page.locator
                expect(find(".sliceCount")).to_have_text("2 files")
                find(".sliceOpen").click()
                expect(find("#fileCount")).to_have_text("2")
                expect(find("#overallStats .added")).to_have_text("+3")
                expect(find(".fileItem .baseName")).to_have_text(["StoreTests.cs", "Program.cs"])
                find("#backHome").click()
                find("#browseAll").click()
                expect(find(".watchRow .fileTotal")).to_have_text("2 files")
                find(".watchRow").click()
                expect(find("#liveDetail")).to_contain_text("2 new")
                expect(find("#filePosition")).to_have_text("1 / 2 files")
                find("#hideTests").check()
                expect(find("#fileCount")).to_have_text("1 / 2")
                expect(find("#fileName")).to_have_text("Program.cs")
                find("#allFiles").click()
                find("#fileQuery").fill("output70.dll")
                expect(find(".fileItem")).to_have_count(4)
                find('.fileItem[aria-label="tests/Store.Tests/obj/Debug/net10.0/output70.dll"]').click()
                expect(find(".reader")).to_contain_text("generated")
                find("#changesView").click()
                expect(find("#fileCount")).to_have_text("1 / 2")
                self.write("tests/Store.Tests/obj/another.g.cs")
                self.write("src/Payment.cs", "new source\n")
                expect(find("#fileCount")).to_have_text("2 / 3", timeout=10000)
                expect(find(".fileItem .baseName")).to_have_text(["Payment.cs", "Program.cs"])
                expect(find("#overallStats .added")).to_have_text("+2")
            finally:
                browser.close()
