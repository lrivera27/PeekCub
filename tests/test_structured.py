"""Read SQL, JSON and TOML changes through Git, paging and review interfaces."""
from __future__ import annotations

import codecs
from contextlib import closing
from typing import TYPE_CHECKING, Final
from unittest.mock import patch

from test_dashboard import DashboardCase
from test_portable import running
from test_worktree_files import rows
from dashboard import Dashboard
from diff_data import Payload
from file_content import BYTE_PAGE, TEXT_PAGE as CHANGE_PAGE
import graph
from live_git import Checkout, LiveRepo, Memo, scan
from worktree_files import TEXT_PAGE, browse

if TYPE_CHECKING:
    from test_dashboard import Locator


SCRIPT: Final = "Stored Procedures/Orders.SQL"


def only_file(result: Payload) -> Payload:
    model = result["model"]
    assert isinstance(model, dict)
    item, = model["diff"]
    assert isinstance(item, dict)
    return item


class SqlCase(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.git("config", "core.autocrlf", "false")
        self.path = self.repo / SCRIPT
        self.path.parent.mkdir()
        self.tree = Checkout.locate(self.repo)

    def _save(self, text: str, encoding: str = "utf-16") -> None:
        self.path.write_bytes(text.encode(encoding))

    def _original(self) -> None:
        self._save("CREATE PROCEDURE [sales].[Orders]\r\nAS\r\nSELECT 1;\r\nGO\r\n")
        self.commit("Add procedure")


class SqlReviewTests(SqlCase):
    def test_a_saved_procedure_has_a_full_base_and_only_the_actual_edit(self) -> None:
        # Arrange
        self._original()
        self._save("CREATE PROCEDURE [sales].[Orders]\r\nAS\r\nSELECT N'café';\r\nGO\r\n")
        record = self.checkout()
        count = scan(record)
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        item = only_file(result)
        self.assertIsNone(item["note"])
        self.assertEqual(item["base"], ["CREATE PROCEDURE [sales].[Orders]", "AS", "SELECT 1;", "GO"])
        self.assertEqual(item["edits"], [[3, 3, 1, ["SELECT N'café';"]]])
        self.assertEqual(count["added"], 1)
        self.assertEqual(count["removed"], 1)
        self.assertEqual(result["added"], count["added"])
        self.assertEqual(result["removed"], count["removed"])

    def test_big_endian_migration_counts_real_lines_without_a_final_newline(self) -> None:
        # Arrange
        text = "-- España\r\nSELECT N'🐻';\r\nGO"
        self.path.write_bytes(codecs.BOM_UTF16_BE + text.encode("utf-16-be"))
        record = self.checkout()
        count = scan(record)
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        item = only_file(result)
        self.assertEqual(item["encoding"], "UTF-16 BE")
        self.assertEqual(item["noNewline"], [False, True])
        self.assertEqual(item["edits"], [[1, 1, [], ["-- España", "SELECT N'🐻';", "GO"]]])
        self.assertEqual(count["added"], 3)
        self.assertEqual(result["added"], 3)
        self.assertEqual(result["untracked"], 1)

    def test_partially_staged_script_compares_the_correct_versions(self) -> None:
        # Arrange
        self._save("SELECT 1;\n")
        self.commit("Starting query")
        self._save("SELECT 2;\n")
        self.git("add", SCRIPT)
        self._save("SELECT 3;\n")
        record = self.checkout()
        staged = only_file(scan(record, detail=True, scope="staged"))
        sut = scan

        # Act
        unstaged = only_file(sut(record, detail=True, scope="unstaged"))

        # Assert
        self.assertEqual(staged["base"], ["SELECT 1;"])
        self.assertEqual(staged["edits"], [[1, 1, 1, ["SELECT 2;"]]])
        self.assertEqual(unstaged["base"], ["SELECT 2;"])
        self.assertEqual(unstaged["edits"], [[1, 1, 1, ["SELECT 3;"]]])

    def test_a_deleted_script_keeps_every_removed_line(self) -> None:
        # Arrange
        self._original()
        self.path.unlink()
        record = self.checkout()
        count = scan(record)
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        item = only_file(result)
        self.assertEqual(item["kind"], "D")
        self.assertEqual(item["edits"], [[1, 1, ["CREATE PROCEDURE [sales].[Orders]", "AS", "SELECT 1;", "GO"], []]])
        self.assertEqual(count["removed"], 4)
        self.assertEqual(result["removed"], 4)

    def test_commit_counts_and_comparisons_read_git_objects_even_if_the_worktree_changed(self) -> None:
        # Arrange
        self._original()
        original = self.git("rev-parse", "HEAD").decode().strip()
        self._save("CREATE PROCEDURE [sales].[Orders]\r\nAS\r\nSELECT 2;\r\n-- added\r\nGO\r\n")
        self.commit("Extend procedure")
        latest = self.git("rev-parse", "HEAD").decode().strip()
        self._save("SELECT 'only on disk';")
        counts = graph.counts(self.tree, {"tips": [latest, original]})
        sut = graph.compare

        # Act
        result = sut(self.tree, {"tip": latest})

        # Assert
        self.assertEqual(counts[original]["added"], 4)
        self.assertEqual(counts[latest]["added"], 2)
        self.assertEqual(counts[latest]["removed"], 1)
        self.assertEqual(only_file(result)["edits"], [[3, 3, 1, ["SELECT 2;", "-- added"]]])
        self.assertNotIn("only on disk", str(result))

    def test_subsequent_saves_reuse_the_decoded_base_without_caching_source(self) -> None:
        # Arrange
        self._original()
        self._save("SELECT 'first draft';\n")
        record = self.checkout()
        memo: Memo = {}
        first = scan(record, detail=True, memo=memo)
        self._save("SELECT 'second draft';\n")
        sut = scan

        # Act
        result = sut(record, detail=True, memo=memo, known=str(first["version"]), changes={SCRIPT})

        # Assert
        item = only_file(result)
        self.assertNotEqual(result["version"], first["version"])
        self.assertTrue(item["reuseBase"])
        self.assertNotIn("base", item)
        self.assertEqual(item["edits"], [[1, 1, 4, ["SELECT 'second draft';"]]])
        self.assertNotIn("first draft", str(memo))
        self.assertNotIn("second draft", str(memo))
        self.assertNotIn("CREATE PROCEDURE", str(memo))

    def test_forced_text_attribute_keeps_the_same_line_totals_as_the_diff(self) -> None:
        # Arrange
        self.file(".gitattributes", "*.SQL diff\n")
        self.commit("Force text diffs")
        self._save("SELECT 2;\nGO\n")
        self.git("add", SCRIPT)
        record = self.checkout()
        counts = scan(record)
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        self.assertEqual(counts["added"], 2)
        self.assertEqual(result["added"], 2)
        self.assertEqual(only_file(result)["edits"], [[1, 1, [], ["SELECT 2;", "GO"]]])

    def test_repeated_batch_separators_stay_out_of_the_line_totals(self) -> None:
        # Arrange
        separators = "GO\n" * 250
        self._save("SELECT 1;\n" + separators + "SELECT 2;\n")
        self.commit("Repeat batches")
        self._save("SELECT 3;\n" + separators + "SELECT 4;\n")
        record = self.checkout()
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        self.assertEqual(only_file(result)["edits"], [
            [1, 1, 1, ["SELECT 3;"]], [252, 252, 1, ["SELECT 4;"]]
        ])

    def test_generated_script_aligns_repeated_lines_after_an_insertion(self) -> None:
        # Arrange
        middle = "INSERT INTO t VALUES (1);\n" * 4096
        self._save("BEGIN;\n" + middle + "COMMIT;\n")
        self.commit("Generated data")
        self._save("BEGIN;\n-- data\n" + middle + "ROLLBACK;\n")
        record = self.checkout()
        count = scan(record)
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        self.assertEqual(count["added"], 2)
        self.assertEqual(count["removed"], 1)
        self.assertEqual(only_file(result)["edits"], [
            [2, 2, 0, ["-- data"]], [4098, 4099, 1, ["ROLLBACK;"]]
        ])

    def test_mixed_utf8_and_wide_changes_preserve_line_ending_edits(self) -> None:
        # Arrange
        self._save("SELECT 1;\r\nGO\r\n")
        self.commit("Windows script")
        self._save("SELECT 1;\nGO\n", "utf-8")
        record = self.checkout()
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        item = only_file(result)
        self.assertEqual(item["crlf"], [[1, 2], []])
        self.assertEqual(item["encoding"], "UTF-16 LE → UTF-8")
        self.assertEqual(item["edits"], [[1, 1, 2, ["SELECT 1;", "GO"]]])

    def test_an_encoding_only_save_remains_reviewable(self) -> None:
        # Arrange
        self._save("SELECT 1;\n", "utf-8")
        self.commit("Original encoding")
        self._save("SELECT 1;\n")
        record = self.checkout()
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        self.assertEqual(result["count"], 1)
        self.assertEqual(only_file(result)["note"], "Encoding changed")
        self.assertEqual(only_file(result)["encoding"], "UTF-8 → UTF-16 LE")
        self.assertEqual(result["added"], 0)
        self.assertEqual(result["removed"], 0)

    def test_pinned_story_keeps_the_committed_migration_after_a_live_save(self) -> None:
        # Arrange
        self._original()
        app = Dashboard(roots=[self.repo], preferences=self.home / "prefs.json")
        self.addCleanup(app.server_close)
        item = app.stories.add(self.tree, title="Create procedure", commit="HEAD")["id"]
        self._save("SELECT 'pending review';\n")
        count = app.story_summaries.read(item)
        sut = app.story_reader.view

        # Act
        result = sut(item)

        # Assert
        assert count is not None and result is not None
        self.assertEqual(count["added"], 4)
        self.assertEqual(result["added"], 4)
        self.assertEqual(only_file(result)["edits"], [
            [1, 1, [], ["CREATE PROCEDURE [sales].[Orders]", "AS", "SELECT 1;", "GO"]]
        ])

    def test_staged_addition_stays_visible_if_the_disk_copy_is_deleted(self) -> None:
        # Arrange
        self._save("SELECT 123;\n")
        self.git("add", SCRIPT)
        self.path.unlink()
        record = self.checkout()
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        item = only_file(result)
        self.assertEqual(item["target"], "Index")
        self.assertEqual(item["edits"], [[1, 1, [], ["SELECT 123;"]]])

    def test_malformed_script_keeps_original_bytes_on_both_sides(self) -> None:
        # Arrange
        self._original()
        before = self.path.read_bytes()
        after = before + b"\xff"
        self.path.write_bytes(after)
        record = self.checkout()
        item = only_file(scan(record, detail=True))
        sut = scan

        # Act
        result = sut(record, page=(str(item["version"]), 0))

        # Assert
        self.assertEqual(item["view"], "bytes")
        self.assertEqual(result["before"], before.hex())
        self.assertEqual(result["after"], after.hex())

    def test_untracked_binary_payload_with_a_bom_is_not_sql_text(self) -> None:
        # Arrange
        self._save("SELECT 1;\n\0data")
        record = self.checkout()
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        self.assertEqual(only_file(result)["view"], "bytes")
        self.assertEqual(result["added"], 0)

    def test_wide_data_in_an_unrelated_file_keeps_the_byte_viewer(self) -> None:
        # Arrange
        (self.repo / "payload.bin").write_bytes("SELECT 1;\n".encode("utf-16"))
        record = self.checkout()
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        self.assertEqual(only_file(result)["view"], "bytes")

    def test_paged_tracked_script_preserves_both_versions_and_their_bytes(self) -> None:
        # Arrange
        first_line = "-" * (BYTE_PAGE // 2 - 2) + "🐻\r\n"
        before = first_line + "SELECT 1;\n"
        after = first_line + "SELECT 2;\n"
        self._save(before)
        self.commit("Wide script")
        self._save(after)
        self.enterContext(patch.object(LiveRepo, "source_limit", 100))
        record = self.checkout()
        key = str(only_file(scan(record, detail=True))["version"])
        first = scan(record, page=(key, 0))
        sut = scan

        # Act
        second = sut(record, page=(key, 1))

        # Assert
        self.assertEqual(first["nextChange"], 1)
        self.assertEqual(second["preview"], [
            {"text": "🐻\r\nSELECT 1;\n", "encoding": "UTF-16 LE"},
            {"text": "🐻\r\nSELECT 2;\n", "encoding": "UTF-16 LE"}
        ])
        self.assertEqual(second["before"], before.encode("utf-16")[BYTE_PAGE:].hex())
        self.assertEqual(second["after"], after.encode("utf-16")[BYTE_PAGE:].hex())

    def test_malformed_later_page_disables_the_entire_text_preview(self) -> None:
        # Arrange
        self._original()
        self.path.write_bytes(("x" * BYTE_PAGE).encode("utf-16") + b"\xff")
        self.enterContext(patch.object(LiveRepo, "source_limit", 100))
        record = self.checkout()
        key = str(only_file(scan(record, detail=True))["version"])
        sut = scan

        # Act
        result = sut(record, page=(key, 0))

        # Assert
        self.assertEqual(result["view"], "bytes")
        self.assertNotIn("preview", result)

    def test_large_untracked_script_pages_by_character_including_surrogate_pairs(self) -> None:
        # Arrange
        self._save("x" * (CHANGE_PAGE - 1) + "🐻\nGO\n")
        record = self.checkout()
        self.enterContext(patch.object(LiveRepo, "source_limit", 100))
        item = only_file(scan(record, detail=True))
        key = str(item["version"])
        first = scan(record, page=(key, 0))
        sut = scan

        # Act
        second = sut(record, page=(key, 1))

        # Assert
        self.assertEqual(item["view"], "text")
        self.assertEqual(first["pages"], 2)
        self.assertEqual(first["text"], "x" * (CHANGE_PAGE - 1) + "🐻")
        self.assertEqual(second["text"], "\nGO\n")


class SqlBatchTests(SqlCase):
    def _batch(self, value: int) -> None:
        for number in range(6):
            path = self.path.parent / f"select {number}.sql"
            path.write_bytes(f"SELECT {number}, {value};\n".encode("utf-16"))

    def test_all_visible_sql_revisions_share_one_object_read(self) -> None:
        # Arrange
        self._batch(1)
        self.commit("Six queries")
        original = self.git("rev-parse", "HEAD").decode().strip()
        self._batch(2)
        self.commit("Update all queries")
        after = self.git("rev-parse", "HEAD").decode().strip()
        self._batch(3)
        config = {}
        graph.history(self.tree, {}, config=config)
        git = self.enterContext(patch.object(LiveRepo, "stream", autospec=True, side_effect=LiveRepo.stream))
        sut = graph.counts

        # Act
        result = sut(self.tree, {"tips": [after, original]}, config=config)

        # Assert
        self.assertEqual(result[original], dict(state="changed", count=6, added=6, removed=0))
        self.assertEqual(result[after], dict(state="changed", count=6, added=6, removed=6))
        self.assertEqual([call.args[1] for call in git.call_args_list], ["diff-tree", "diff-tree", "cat-file"])

    def test_a_live_batch_reads_all_bases_at_once(self) -> None:
        # Arrange
        self._batch(1)
        self.commit("Six queries")
        self._batch(2)
        record = self.checkout()
        git = self.enterContext(patch.object(LiveRepo, "stream", autospec=True, side_effect=LiveRepo.stream))
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        self.assertEqual(result["added"], 6)
        self.assertEqual(result["removed"], 6)
        self.assertEqual([call.args[1] for call in git.call_args_list].count("cat-file"), 1)

    def test_utf8_scripts_share_a_single_attribute_check_without_reading_blobs(self) -> None:
        # Arrange
        self._save("select 1;\n", "utf-8")
        self.commit("Plain query")
        tip = self.git("rev-parse", "HEAD").decode().strip()
        config = {}
        graph.history(self.tree, {}, config=config)
        git = self.enterContext(patch.object(LiveRepo, "stream", autospec=True, side_effect=LiveRepo.stream))
        sut = graph.counts

        # Act
        result = sut(self.tree, {"tips": [tip]}, config=config)

        # Assert
        self.assertEqual(result[tip], dict(state="changed", count=1, added=1, removed=0))
        self.assertEqual([call.args[1] for call in git.call_args_list], ["diff-tree", "check-attr"])


class SqlFileTests(SqlCase):
    def test_all_files_recognizes_an_unmarked_utf16_script(self) -> None:
        # Arrange
        self._save("SELECT N'café';\r\nGO\r\n", "utf-16-le")
        key = rows(browse(self.tree))[SCRIPT]["id"]
        sut = browse

        # Act
        source = sut(self.tree, key)["source"]

        # Assert
        assert source is not None
        self.assertEqual(source["view"], "text")
        self.assertEqual(source["encoding"], "UTF-16 LE")
        self.assertEqual(source["lines"], ["SELECT N'café';", "GO"])

    def test_all_files_keeps_a_surrogate_pair_together_across_pages(self) -> None:
        # Arrange
        text = "x" * (TEXT_PAGE // 2 - 2) + "🐻" + "y" * 5000
        self._save(text)
        key = rows(browse(self.tree))[SCRIPT]["id"]
        first = browse(self.tree, key)["source"]
        sut = browse

        # Act
        second = sut(self.tree, key, 1)["source"]

        # Assert
        assert first is not None and second is not None
        self.assertEqual(first["pages"], 2)
        self.assertEqual(first["lines"][0] + second["lines"][0], text)
        self.assertEqual(second["page"], 1)

    def test_all_files_keeps_a_big_endian_crlf_at_a_page_boundary(self) -> None:
        # Arrange
        line = "x" * (TEXT_PAGE // 2 - 2)
        text = line + "\r\nSELECT 3;\r\n"
        self.path.write_bytes(codecs.BOM_UTF16_BE + text.encode("utf-16-be"))
        key = rows(browse(self.tree))[SCRIPT]["id"]
        first = browse(self.tree, key)["source"]
        sut = browse

        # Act
        second = sut(self.tree, key, 1)["source"]

        # Assert
        assert first is not None and second is not None
        self.assertEqual(first["lines"], [line])
        self.assertEqual(second["lines"], ["SELECT 3;"])


class StructuredBrowserCase(DashboardCase):
    def setUp(self) -> None:
        self.expect, playwright, binary = self.browser_tools()
        super().setUp()
        self.app = self.enterContext(running(Dashboard(roots=[self.repo], preferences=self.home / "prefs.json")))
        pw = self.enterContext(playwright())
        browser = self.enterContext(closing(pw.chromium.launch(executable_path=binary)))
        self.page = browser.new_page(viewport={"width": 1450, "height": 800})
        self.page.set_default_timeout(10000)
        self.find = self.page.locator
        self.errors: list[str] = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def tearDown(self) -> None:
        self.assertEqual(self.errors, [])

    def _checkout(self) -> Locator:
        self.page.goto(self.app.origin + "/#" + self.app.token)
        return self.find(".watchRow")

    def _expect_green(self, comments: Locator) -> None:
        self.expect(comments.first).to_be_visible()
        other_colors: list[str] = comments.evaluate_all("""nodes=>nodes.filter(node=>{
            const [red,green,blue]=getComputedStyle(node).color.match(/[0-9]+/g).map(Number);
            return green<=red||green<=blue;
        }).map(node=>node.textContent)""")
        self.assertEqual(other_colors, [])


class SqlBrowserTests(SqlCase, StructuredBrowserCase):
    def _open_changes(self) -> None:
        self._checkout().click()
        self.expect(self.find("#fileName")).to_contain_text("Orders.SQL")

    def test_sql_tokens_preserve_quoted_source_and_inert_markup(self) -> None:
        # Arrange
        query = "sElEcT COUNT(*), N'O''Brien -- <img>', [Order]]Id], @p, 42 FROM #temp; -- literal"
        self._save("DECLARE @p int;\n" + query + "\nGO\n", "utf-8")
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        rows = self.find(".sourceLine.after code")
        self.expect(rows).to_have_text(["DECLARE @p int;", query, "GO"])
        self.expect(rows.locator(".keyword")).to_have_text(["DECLARE", "sElEcT", "FROM", "GO"])
        self.expect(rows.locator(".method")).to_have_text("COUNT")
        self.expect(rows.locator(".type")).to_have_text("int")
        self.expect(rows.locator(".literal")).to_have_text("42")
        self.expect(rows.locator(".property")).to_have_text(["@p", "[Order]]Id]", "@p", "#temp"])
        self.expect(rows.locator(".string")).to_have_text("N'O''Brien -- <img>'")
        self.expect(rows.locator(".comment")).to_have_text("-- literal")
        self.expect(rows.locator("img")).to_have_count(0)

    def test_comments_stay_green_in_both_themes_including_changed_words(self) -> None:
        # Arrange
        self._save("/*\r\nSELECT 1;\r\n*/ SELECT 2; -- active\r\n")
        self.commit("Old note")
        self._save("/*\r\nSELECT 3;\r\n*/ SELECT 2; -- active\r\n")
        self._open_changes()
        self.find("#sideBySide").click()
        comments = self.find(".sourceLine .comment")
        self.expect(self.find(".delta .comment")).to_have_text(["1", "3"])
        self._expect_green(comments)
        self.find("#menuButton").click()
        sut = self.find("#theme")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("html")).to_have_attribute("data-theme", "light")
        self.expect(self.find(".sourceLine.after .comment")).to_have_text([
            "/*", "SELECT ", "3", ";", "*/", "-- active"
        ])
        self._expect_green(comments)
        self.expect(self.find(".sourceLine.after .keyword")).to_have_text("SELECT")

    def test_sql_routine_highlights_inner_comments_but_keeps_dollar_literals_intact(self) -> None:
        # Arrange
        self._save(
            "CREATE FUNCTION report() RETURNS int AS\n"
            "$body$\nBEGIN\n/* inactive\nRETURN 2;\n*/\nRETURN 1; -- current\nEND;\n"
            "$body$ LANGUAGE plpgsql;\n"
            "DO $$ /* anonymous */ BEGIN NULL; END; $$;\n"
            "DELIMITER $$\nCREATE PROCEDURE work() BEGIN /* note */ SELECT 1; END$$\nDELIMITER ;\n"
            "SELECT $$/* literal */$$, '/* text */';\n", "utf-8"
        )
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        comments = self.find(".sourceLine .comment")
        self.expect(comments).to_have_text([
            "/* inactive", "RETURN 2;", "*/", "-- current", "/* anonymous */", "/* note */"
        ])
        self._expect_green(comments)
        self.expect(self.find(".sourceLine .string").filter(has_text="literal")).to_have_text("$$/* literal */$$")
        self.expect(self.find(".sourceLine .string").filter(has_text="text")).to_have_text("'/* text */'")

    def test_long_sql_rows_preserve_the_entire_block_and_trailing_comments(self) -> None:
        # Arrange
        body = "disabled " * 600
        code = "SELECT " + "1," * 2000 + "2; "
        self._save("/*\n" + body + "\n*/\n" + code + "-- result\n", "utf-8")
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        comments = self.find(".sourceLine .comment")
        self.expect(comments).to_have_text(["/*", body, "*/", "-- result"])
        self._expect_green(comments)
        self.expect(self.find(".sourceLine code").last).to_have_text(code + "-- result")

    def test_all_files_jump_into_an_offscreen_block_keeps_its_comment_color(self) -> None:
        # Arrange
        self._save("SELECT 1;\n" * 300 + "/* disabled\n" + "SELECT 2;\n" * 400 + "*/\nSELECT 3;\n")
        self._open_changes()
        self.find("#allFiles").click()
        self.find(f'#changedFiles .fileItem[aria-label="{SCRIPT}"]').click()
        self.expect(self.find(".reader .keyword").first).to_have_text("SELECT")
        self.page.keyboard.press("Control+g")
        sut = self.find("#jumpNumber")
        sut.fill("500")

        # Act
        sut.press("Enter")

        # Assert
        selected = self.find(".sourceLine.current .comment")
        self.expect(selected).to_have_text("SELECT 2;")
        self._expect_green(selected)

    def test_large_sql_preview_carries_block_state_for_each_side_separately(self) -> None:
        # Arrange
        padding = "x" * (BYTE_PAGE // 2 - 4) + "\n"
        self._save("--" + padding + "SELECT 1;\n--\nGO\n")
        self.commit("Line comment before page break")
        self._save("/*" + padding + "SELECT 1;\n*/\nGO\n")
        self.enterContext(patch.object(LiveRepo, "source_limit", 500))
        self._open_changes()
        sut = self.page.get_by_role("button", name="Next page")

        # Act
        sut.click()

        # Assert
        self.expect(self.find(".previewPages .before .keyword")).to_have_text(["SELECT", "GO"])
        self.expect(self.find(".previewPages .after .keyword")).to_have_text("GO")
        self.expect(self.find(".previewPages .after .comment").first).to_have_text("SELECT 1;")
        self._expect_green(self.find(".previewPages .after .comment"))

    def test_all_files_keeps_a_comment_across_pages_until_the_script_changes(self) -> None:
        # Arrange
        padding = "Repeating text.\n" * (TEXT_PAGE // 32)
        self._save("/*\n" + padding + "\nSELECT 2;\n*/\nGO\n")
        self._open_changes()
        self.find("#allFiles").click()
        self.find(f'#changedFiles .fileItem[aria-label="{SCRIPT}"]').click()
        sut = self.find("#sourceNext")

        # Act
        sut.click()

        # Assert
        row = self.find(".sourceLine code").filter(has_text="SELECT 2;")
        self.expect(row.locator(".comment")).to_have_text("SELECT 2;")
        self._expect_green(row.locator(".comment"))
        self._save("--\n" + padding + "\nSELECT 3;\n--\nGO\n")
        updated = self.find(".sourceLine code").filter(has_text="SELECT 3;")
        self.expect(updated.locator(".keyword")).to_have_text("SELECT", timeout=10000)

    def test_multiline_comments_have_independent_state_in_each_pane(self) -> None:
        # Arrange
        self._save("/* disabled /* nested */\nSELECT 10;\n*/\nGO\n")
        self.commit("Commented query")
        self._save("-- enabled\nSELECT 10;\n-- end\nGO\n")
        self._open_changes()
        sut = self.find("#sideBySide")

        # Act
        sut.click()

        # Assert
        before = self.find(".sourceLine.before").filter(has_text="SELECT 10;")
        after = self.find(".sourceLine.after").filter(has_text="SELECT 10;")
        self.expect(before.locator(".comment")).to_have_text("SELECT 10;")
        self.expect(after.locator(".keyword")).to_have_text("SELECT")
        self.expect(self.find(".sourceLine.before .keyword")).to_have_text("GO")
        self.expect(self.find("#meta")).to_contain_text("UTF-16 LE")

    def test_find_highlights_a_changed_value_and_restores_word_highlighting(self) -> None:
        # Arrange
        self._original()
        self._save("CREATE PROCEDURE [sales].[Orders]\r\nAS\r\nSELECT 256;\r\nGO\r\n")
        self._open_changes()
        edited = self.find(".sourceLine.change.after")
        self.expect(edited.locator(".delta .literal")).to_have_text("256")
        self.find("#findBtn").click()
        sut = self.find("#findQuery")

        # Act
        sut.fill("256")

        # Assert
        self.expect(edited.locator(".activeHit")).to_have_text("256")
        sut.press("Escape")
        self.expect(edited.locator(".delta .literal")).to_have_text("256")

    def test_new_save_updates_the_open_procedure(self) -> None:
        # Arrange
        self._original()
        self._save("SELECT 'first';\r\nGO\r\n")
        self._open_changes()
        string = self.find(".sourceLine.after .string")
        self.expect(string).to_have_text("'first'")
        sut = self._save

        # Act
        sut("SELECT N'último';\r\nGO\r\n")

        # Assert
        self.expect(string).to_have_text("N'último'", timeout=10000)
        self.expect(self.find("#meta")).to_contain_text("UTF-16 LE")

    def test_large_script_can_switch_between_both_sql_previews_and_exact_bytes(self) -> None:
        # Arrange
        self._original()
        self._save("SELECT 42;\r\nGO\r\n")
        self.enterContext(patch.object(LiveRepo, "source_limit", 20))
        self._open_changes()
        self.expect(self.find(".previewPages .before code")).to_contain_text("SELECT 1;")
        self.expect(self.find(".previewPages .after .keyword")).to_have_text(["SELECT", "GO"])
        self.expect(self.find("#fileStats")).to_have_text("Paged")
        self.expect(self.find("#overallStats")).to_have_text("Paged")
        self.expect(self.find(".previewPages .after .delta")).to_have_text("42")
        sut = self.page.get_by_role("button", name="Show hex")

        # Act
        sut.click()

        # Assert
        self.expect(self.find(".byteLines")).to_contain_text("ff fe")
        self.page.get_by_role("button", name="Show SQL").click()
        self.expect(self.find(".previewPages .after code")).to_contain_text("SELECT 42;")

    def test_all_files_shows_current_script_as_read_only_text(self) -> None:
        # Arrange
        self._original()
        self._save("SELECT $tag$-- not a comment\ninside$tag$, \"name\", \x60value\x60, E'it\\'s';\n")
        self._open_changes()
        self.find("#allFiles").click()
        sut = self.find(f'#changedFiles .fileItem[aria-label="{SCRIPT}"]')

        # Act
        sut.click()

        # Assert
        self.expect(self.find("#meta")).to_contain_text("UTF-16 LE")
        self.expect(self.find(".reader .sourceLine.change")).to_have_count(0)
        self.expect(self.find(".reader .string")).to_have_text(["$tag$-- not a comment", "inside$tag$", "E'it\\'s'"])
        self.expect(self.find(".reader .property")).to_have_text(['"name"', "\x60value\x60"])


class ConfigReviewTests(DashboardCase):
    def test_plain_utf8_config_summary_needs_no_attribute_query_or_blob_read(self) -> None:
        # Arrange
        self.file("config.json", '{"enabled":false}\n')
        self.file("settings.toml", "enabled = false\n")
        self.commit("Baseline settings")
        self.file("config.json", '{"enabled":true}\n')
        self.file("settings.toml", "enabled = true\n")
        record = self.checkout()
        git = self.enterContext(patch.object(LiveRepo, "stream", autospec=True, side_effect=LiveRepo.stream))
        sut = scan

        # Act
        result = sut(record)

        # Assert
        self.assertEqual(result["added"], 2)
        self.assertEqual(result["removed"], 2)
        commands = [call.args[1] for call in git.call_args_list]
        self.assertNotIn("check-attr", commands)
        self.assertNotIn("cat-file", commands)

    def test_wide_json_and_toml_share_the_worktree_summary(self) -> None:
        # Arrange
        self.git("config", "core.autocrlf", "false")
        config = self.repo / "config.json"
        settings = self.repo / "settings.TOML"
        config.write_bytes('{\r\n  "enabled": false\r\n}\r\n'.encode("utf-16"))
        self.commit("Initial configuration")
        config.write_bytes('{\r\n  "enabled": true\r\n}\r\n'.encode("utf-16"))
        settings.write_bytes("[project]\nname = 'café'\n".encode("utf-16-be"))
        record = self.checkout()
        summary = scan(record)
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        self.assertEqual(summary["count"], 2)
        self.assertEqual(summary["added"], 3)
        self.assertEqual(summary["removed"], 1)
        self.assertEqual(result["added"], summary["added"])
        self.assertEqual(result["removed"], summary["removed"])
        model = result["model"]
        assert isinstance(model, dict)
        first, second = model["diff"]
        self.assertEqual(first["edits"], [[2, 2, 1, ['  "enabled": true']]])
        self.assertEqual(second["edits"], [[1, 1, [], ["[project]", "name = 'café'"]]])

    def test_git_binary_override_keeps_readable_json_as_text(self) -> None:
        # Arrange
        self.file(".gitattributes", "*.json -diff\n")
        self.file("settings.json", '{"key": 1}\n')
        self.commit("Force binary diffs")
        self.file("settings.json", '{"key": 2}\n')
        record = self.checkout()
        summary = scan(record)
        sut = scan

        # Act
        result = sut(record, detail=True)

        # Assert
        self.assertEqual(summary["added"], 1)
        self.assertEqual(summary["removed"], 1)
        self.assertEqual(only_file(result)["edits"], [[1, 1, 1, ['{"key": 2}']]])


class ConfigBrowserTests(StructuredBrowserCase):
    def test_json_keys_escapes_numbers_and_duplicate_keys_preserve_the_source(self) -> None:
        # Arrange
        query = r'{"a":"no // comment \"#\"","a":[-2.5e-3,true,false,null], "path": "<img>"}'
        self.file("settings.JSON", query + "\n")
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        code = self.find(".sourceLine.after code")
        self.expect(code).to_have_text(query)
        self.expect(code.locator(".property")).to_have_text(['"a"', '"a"', '"path"'])
        self.expect(code.locator(".string")).to_have_text([r'"no // comment \"#\""', '"<img>"'])
        self.expect(code.locator(".literal")).to_have_text(["-2.5e-3", "true", "false", "null"])
        self.expect(code.locator(".comment, img")).to_have_count(0)

    def test_json_with_comments_keeps_a_multiline_note_out_of_the_keys(self) -> None:
        # Arrange
        self.file("settings.jsonc", '{\n  /* inactive\n  "old": 42 */\n  "current": 3 // limit\n}\n')
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        rows = self.find(".sourceLine.after code")
        self.expect(rows.locator(".comment")).to_have_text(["/* inactive", '  "old": 42 */', "// limit"])
        self.expect(rows.locator(".property")).to_have_text('"current"')
        self.expect(rows.locator(".literal")).to_have_text("3")

    def test_minified_json_keeps_the_changed_value_visible_in_split_mode(self) -> None:
        # Arrange
        prefix = '{"data":"' + "x" * 7500 + '","limit":'
        self.file("cache.json", prefix + "125}\n")
        self.commit("Original limit")
        self.file("cache.json", prefix + "625}\n")
        self._checkout().click()
        sut = self.find("#sideBySide")

        # Act
        sut.click()

        # Assert
        self.expect(self.find(".sourceLine.before .delta")).to_have_text("1")
        self.expect(self.find(".sourceLine.after .delta")).to_have_text("6")
        self.expect(self.find(".sourceLine.after code")).to_have_text(prefix + "625}")
        self.expect(self.find(".sourceLine.after .property")).to_have_text(['"data"', '"limit"'])

    def test_toml_distinguishes_tables_keys_numeric_values_timestamps_and_comments(self) -> None:
        # Arrange
        self.file("pyproject.toml", (
            '[[tool."build.conf".targets]]\n'
            'cache.max-size = 1_024 # size\n'
            'time = 2026-12-30T14:23:05-04:00\n'
            'options = { enabled = true, value = 0.25 }\n'
            'names = ["one #1", \'path\\dir\']\n'
        ))
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        code = self.find(".sourceLine.after code")
        self.expect(code.locator(".type")).to_have_text(["tool", '"build.conf"', "targets"])
        self.expect(code.locator(".property")).to_have_text([
            "cache", "max-size", "time", "options", "enabled", "value", "names"
        ])
        self.expect(code.locator(".literal")).to_have_text(["1_024", "2026-12-30T14:23:05-04:00", "true", "0.25"])
        self.expect(code.locator(".string")).to_have_text(['"one #1"', "'path\\dir'"])
        self.expect(code.locator(".comment")).to_have_text("# size")

    def test_toml_multiline_values_keep_hashes_and_quotes_in_all_files(self) -> None:
        # Arrange
        self.file("settings.toml", 'note = """start\n# body\nend""" # real\n' + "path = '''literal\n# folder'''\n")
        self._checkout().click()
        self.find("#allFiles").click()
        sut = self.find('#changedFiles .fileItem[aria-label="settings.toml"]')

        # Act
        sut.click()

        # Assert
        rows = self.find(".sourceLine code")
        self.expect(rows.locator(".comment")).to_have_text("# real")
        self.expect(rows.locator(".string")).to_have_text(['"""start', "# body", 'end"""', "'''literal", "# folder'''"])
        self.expect(rows.locator(".property")).to_have_text(["note", "path"])
