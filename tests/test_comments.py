"""Exercise comment highlighting on the original lines in the local viewer."""
from __future__ import annotations

from typing import Final
from unittest.mock import patch

from test_structured import StructuredBrowserCase
from file_content import TEXT_PAGE
from live_git import LiveRepo


CSHARP: Final = "Orders.CS"


class CSharpCommentTests(StructuredBrowserCase):
    def test_block_and_documentation_comments_are_green_including_edited_words(self) -> None:
        # Arrange
        self.file(CSHARP, "/// <summary>Stock</summary>\n/** old rule\n * return 12;\n */ return 5; // active\n")
        self.commit("Original note")
        self.file(CSHARP, "/// <summary>Stock</summary>\n/** old rule\n * return 34;\n */ return 5; // active\n")
        self._checkout().click()
        self.find("#sideBySide").click()
        comments = self.find(".sourceLine .comment")
        self.expect(self.find(".delta .comment")).to_have_text(["12", "34"])
        self._expect_green(comments)
        self.find("#menuButton").click()
        sut = self.find("#theme")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("html")).to_have_attribute("data-theme", "light")
        self.expect(self.find(".sourceLine.after .comment")).to_have_text([
            "/// <summary>Stock</summary>", "/** old rule", " * return ", "34", ";", " */", "// active"
        ])
        self._expect_green(comments)
        self.expect(self.find(".sourceLine.after .control")).to_have_text("return")
        self.expect(self.find(".sourceLine.after .literal")).to_have_text("5")

    def test_block_open_in_only_one_pane_leaves_identical_code_live_in_the_other(self) -> None:
        # Arrange
        self.file(CSHARP, "/* disabled\nreturn true;\n*/\n")
        self.commit("Disabled check")
        self.file(CSHARP, "// enabled\nreturn true;\n// end\n")
        self._checkout().click()
        sut = self.find("#sideBySide")

        # Act
        sut.click()

        # Assert
        before = self.find(".sourceLine.before").filter(has_text="return true;")
        after = self.find(".sourceLine.after").filter(has_text="return true;")
        self.expect(before.locator(".comment")).to_have_text("return true;")
        self._expect_green(before.locator(".comment"))
        self.expect(after.locator(".control")).to_have_text("return")
        self.expect(after.locator(".comment")).to_have_count(0)

    def test_comment_markers_in_escaped_verbatim_and_raw_strings_stay_literal(self) -> None:
        # Arrange
        self.file("Demo.csx", (
            '#if DEBUG // enabled\n'
            'var s = "escaped \\" /*"; /* first */ var c = \'/\'; /* second */\n'
            'var path = $@"folder ""name""\\\n/* inside */\n// text"; // end\n'
            'var raw = $$"""\n/* inside */\n// text\n"""; /* final */ return 1;\n'
            '#endif\n'
        ))
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        rows = self.find(".sourceLine.after code")
        self.expect(rows.locator(".comment")).to_have_text([
            "// enabled", "/* first */", "/* second */", "// end", "/* final */"
        ])
        self.expect(rows.locator(".string").filter(has_text="/* inside */")).to_have_count(2)
        self.expect(rows.filter(has_text="/* final */").locator(".control")).to_have_text("return")
        self._expect_green(rows.locator(".comment"))

    def test_all_files_jump_into_a_block_does_not_require_scrolling_past_the_opener(self) -> None:
        # Arrange
        self.file(CSHARP, "var a = 1;\n" * 300 + "/*\n" + "return false;\n" * 400 + "*/\nreturn true;\n")
        self._checkout().click()
        self.find("#allFiles").click()
        self.find(f'#changedFiles .fileItem[aria-label="{CSHARP}"]').click()
        self.expect(self.find(".reader .keyword").first).to_have_text("var")
        self.page.keyboard.press("Control+g")
        sut = self.find("#jumpNumber")
        sut.fill("500")

        # Act
        sut.press("Enter")

        # Assert
        selected = self.find(".sourceLine.current .comment")
        self.expect(selected).to_have_text("return false;")
        self._expect_green(selected)

    def test_comments_inside_interpolated_expressions_are_separate_from_string_text(self) -> None:
        # Arrange
        self.file(CSHARP, (
            'var message = $"{{ /* text */ }} {Format("/* data */", /* explain\n'
            'the argument */ value)}"; // done\n'
            'var raw = $$"""\n{ /* text */ } {{ new Item { Name = "/* data */" } /* item */ }}\n""";\n'
        ))
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        comments = self.find(".sourceLine .comment")
        self.expect(comments).to_have_text(["/* explain", "the argument */", "// done", "/* item */"])
        self._expect_green(comments)
        self.expect(self.find(".sourceLine .string").filter(has_text="/* data */")).to_have_count(2)

    def test_long_block_and_trailing_comments_survive_the_line_budget(self) -> None:
        # Arrange
        disabled = "return 42; " * 400
        active = "x += 2; " * 500
        self.file(CSHARP, "/*\n" + disabled + "\n*/\n" + active + "// current\n")
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        comments = self.find(".sourceLine .comment")
        self.expect(comments).to_have_text(["/*", disabled, "*/", "// current"])
        self._expect_green(comments)
        self.expect(self.find(".sourceLine code").last).to_have_text(active + "// current")

    def test_dismissing_find_restores_comment_color(self) -> None:
        # Arrange
        self.file(CSHARP, "/* disabled\nreturn value;\n*/\n")
        self._checkout().click()
        self.find("#findBtn").click()
        sut = self.find("#findQuery")
        sut.fill("value")
        self.expect(self.find(".activeHit")).to_have_text("value")

        # Act
        sut.press("Escape")

        # Assert
        comments = self.find(".sourceLine .comment")
        self.expect(comments).to_have_text(["/* disabled", "return value;", "*/"])
        self._expect_green(comments)

    def test_saving_a_new_opener_recolors_unchanged_lines(self) -> None:
        # Arrange
        self.file(CSHARP, "// enabled\nreturn 1;\n// end\nreturn 2;\n")
        self._checkout().click()
        self.expect(self.find(".sourceLine .control")).to_have_count(2)
        sut = self.file

        # Act
        sut(CSHARP, "/* disabled\nreturn 1;\n*/\nreturn 2;\n")

        # Assert
        comments = self.find(".sourceLine .comment")
        self.expect(comments).to_have_text(["/* disabled", "return 1;", "*/"], timeout=10000)
        self._expect_green(comments)
        self.expect(self.find(".sourceLine .control")).to_have_text("return")

    def test_paged_new_file_keeps_the_block_open_on_the_following_page(self) -> None:
        # Arrange
        padding = "x" * (TEXT_PAGE - 4)
        self.file(CSHARP, "/*\n" + padding + "\nreturn 1;\n*/ return 2;\n")
        self.enterContext(patch.object(LiveRepo, "source_limit", 500))
        self._checkout().click()
        sut = self.page.get_by_role("button", name="Next page")

        # Act
        sut.click()

        # Assert
        comments = self.find(".previewPage .comment")
        self.expect(comments).to_have_text(["return 1;", "*/"])
        self._expect_green(comments)
        self.expect(self.find(".previewPage .control")).to_have_text("return")

    def test_new_file_keeps_comments_after_a_dense_page_of_tokens(self) -> None:
        # Arrange
        text = "return 1;\n" * 2000 + "/* last\nreturn 2;\n*/\n"
        self.file(CSHARP, text)
        self.enterContext(patch.object(LiveRepo, "source_limit", 500))
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        preview = self.find(".previewPage")
        self.expect(preview).to_have_text(text)
        self._expect_green(preview.locator(".comment"))
        self.assertEqual("".join(preview.locator(".comment").all_text_contents()).split(), ["/*", "last", "return", "2;", "*/"])

    def test_git_patch_distinguishes_removed_and_added_blocks(self) -> None:
        # Arrange
        self.file(CSHARP, "/* before\nreturn 1;\n*/\nrun();\n")
        self.commit("Commented code")
        self.file(CSHARP, "// after\nreturn 2;\n/* end */\nrun();\n")
        self.enterContext(patch.object(LiveRepo, "source_limit", 10))
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        body = self.find(".pageBody")
        self.expect(body).to_contain_text("-/* before\n-return 1;\n-*/\n+// after\n+return 2;\n+/* end */")
        self.expect(body.locator(".removed .comment")).to_have_text(["/* before", "return 1;", "*/"])
        self.expect(body.locator(".added .comment")).to_have_text(["// after", "/* end */"])
        self._expect_green(body.locator(".comment"))


class CommentSyntaxTests(StructuredBrowserCase):
    def _expect_files(self, expected: dict[str, list[str]]) -> None:
        for path, comments in expected.items():
            with self.subTest(path=path):
                self.find(f'#changedFiles .fileItem[aria-label="{path}"]').click()
                self.expect(self.find("#fileName")).to_contain_text(path)
                tokens = self.find(".sourceLine.after .comment")
                self.expect(tokens).to_have_text(comments)
                self._expect_green(tokens)

    def _slash_files(self, paths: list[str]) -> None:
        for path in paths:
            self.file(path, 'value = "/* literal */"; /* first\n * return 1;\n */ run(); /* last */\n')

    def test_slash_blocks_end_before_same_line_code_across_languages(self) -> None:
        # Arrange
        paths = ["a.c", "b.cpp", "c.h", "d.java", "e.js", "f.ts", "g.tsx", "h.go", "i.kt",
                 "j.rs", "k.swift", "l.css", "m.scss", "n.less", "o.cs"]
        self._slash_files(paths)
        self._checkout().click()
        self.find("#menuButton").click()
        sut = self.find("#theme")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("html")).to_have_attribute("data-theme", "light")
        self._expect_files(dict.fromkeys(paths, ["/* first", " * return 1;", " */", "/* last */"]))

    def test_script_and_config_comments_respect_quoted_text_and_operators(self) -> None:
        # Arrange
        self.file("a.py", 'value = 10 // 2 # floor\ns = """\n# inside\n""" # end\n')
        self.file("b.rb", '=begin\n# note\n=end\ns = "# literal" # end\n')
        self.file("c.ps1", "<# first\nWrite-Host 'text'\n#> $s = '<#' # end\n")
        self.file("d.sh", 'echo "# literal" # end\n')
        self.file("e.yaml", 'name: "# literal" # end\n')
        self.file("f.ini", '; first\nname = "# literal" # end\n')
        self.file("g.jsonc", '{/* first\nbody */ "k": "// literal" // end\n}\n')
        self.file("h.toml", 'name = """\n# literal\n""" # end\n')
        self.file("i.sql", "/* first\nbody */ SELECT '-- literal'; -- end\n")
        self._checkout().click()
        self.find("#menuButton").click()
        sut = self.find("#theme")

        # Act
        sut.click()

        # Assert
        self.expect(self.find("html")).to_have_attribute("data-theme", "light")
        self._expect_files({
            "a.py": ["# floor", "# end"],
            "b.rb": ["=begin", "# note", "=end", "# end"],
            "c.ps1": ["<# first", "Write-Host 'text'", "#>", "# end"],
            "d.sh": ["# end"],
            "e.yaml": ["# end"],
            "f.ini": ["; first", "# end"],
            "g.jsonc": ["/* first", "body */", "// end"],
            "h.toml": ["# end"],
            "i.sql": ["/* first", "body */", "-- end"],
        })

    def test_nested_and_markup_blocks_follow_the_file_language(self) -> None:
        # Arrange
        self.file("a.rs", "/* outer /* inner\n*/ let n = 1;\n*/ run(); // done\n")
        self.file("b.csproj", '<Project><!-- old\n<ItemGroup />\n--></Project>\n')
        self.file("c.html", '<a href="https://example.org"><!-- first\nend --></a>\n')
        self.file("d.razor", '@* heading\n@value *@ <div><!-- note --></div>\n')
        self.file("e.xml", '<x><![CDATA[<!-- literal -->]]><!-- note --></x>\n')
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        self._expect_files({
            "a.rs": ["/* outer /* inner", "*/ let n = 1;", "*/", "// done"],
            "b.csproj": ["<!-- old", "<ItemGroup />", "-->"],
            "c.html": ["<!-- first", "end -->"],
            "d.razor": ["@* heading", "@value *@", "<!-- note -->"],
            "e.xml": ["<!-- note -->"],
        })

    def test_minified_config_preserves_comments_past_the_normal_token_limit(self) -> None:
        # Arrange
        self.file("a.jsonc", "[" + "0," * 3000 + "1] /* note\nbody */\n")
        self.file("b.json5", '["' + "x" * 66000 + '/* text */"] // end\n')
        self.file("c.toml", 'name = "' + "x" * 4000 + '# text" # end\n')
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        self._expect_files({"a.jsonc": ["/* note", "body */"], "b.json5": ["// end"], "c.toml": ["# end"]})

    def test_plain_text_keeps_comment_markers_unstyled(self) -> None:
        # Arrange
        self.file("notes.txt", "/* first\nbody */\n# label\n// example\n")
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        self.expect(self.find(".sourceLine code")).to_have_text(["/* first", "body */", "# label", "// example"])
        self.expect(self.find(".sourceLine .comment")).to_have_count(0)

    def test_comment_delimiters_inside_language_literals_do_not_open_blocks(self) -> None:
        # Arrange
        self.file("a.ts", 'const pattern = /[/*]/; /* real */\nconst s = `/* text */ ${/* expr */ count}`;\n')
        self.file("b.cpp", 'auto s = R"tag(\n/* text */\n)tag"; auto n = 1\'000; // count\n')
        self.file("c.rs", 'let s = r#"\n/* text */\n"#;\nfn read<\'a>() { /* real */ }\n')
        self.file("d.java", 'String text = """\n/* text */\n"""; // end\n')
        self.file("e.sh", 'echo "$#" ${#args[@]} # size\n')
        self.file("f.yml", 'url: https://example.org/#path # end\n')
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        self._expect_files({
            "a.ts": ["/* real */", "/* expr */"],
            "b.cpp": ["// count"],
            "c.rs": ["/* real */"],
            "d.java": ["// end"],
            "e.sh": ["# size"],
            "f.yml": ["# end"],
        })

    def test_comments_after_tags_urls_and_apostrophes_are_still_visible(self) -> None:
        # Arrange
        self.file("a.tsx", "const element = <div>Example</div>; /* note\ninside */\n")
        self.file("b.html", "<p>Don't forget</p> <!-- note\ninside -->\n")
        self.file("c.scss", ".logo { background: url(https://example.org/icon.png); /* note\ninside */ }\n")
        self.file("d.sh", "echo 'C:\\' # note\n# next\n")
        self.file("e.razor", "<div>It's ready</div> @* note\ninside *@\n")
        self.file("f.less", ".logo { background: url(//example.org/icon.png); } // note\n")
        sut = self._checkout()

        # Act
        sut.click()

        # Assert
        self._expect_files({
            "a.tsx": ["/* note", "inside */"],
            "b.html": ["<!-- note", "inside -->"],
            "c.scss": ["/* note", "inside */"],
            "d.sh": ["# note", "# next"],
            "e.razor": ["@* note", "inside *@"],
            "f.less": ["// note"],
        })
