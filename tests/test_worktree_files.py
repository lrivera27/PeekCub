"""Check that the saved-file browser reads only selected paths from a live checkout."""
from pathlib import Path
import os
import unittest
from unittest.mock import patch

from test_dashboard import DashboardCase
from file_content import BYTE_PAGE, saved_file
from live_git import Checkout, LiveRepo
from local_git import ReviewError
from worktree_files import FileListing, FileRow, TEXT_PAGE, browse


def rows(result: FileListing) -> dict[str, FileRow]:
    return {row["path"]: row for row in result["files"]}


class WorktreeFilesTests(DashboardCase):
    def selected(self) -> Checkout:
        return Checkout.locate(self.repo)

    def test_lists_tracked_and_nonignored_paths_without_opening_any_source(self) -> None:
        # Arrange
        self.file(".gitignore", "ignored.log\nignored-folder/\n")
        self.file("ignored.log", "hidden\n")
        (self.repo / "ignored-folder").mkdir()
        self.file("ignored-folder/private.txt", "hidden\n")
        self.file("new.txt", "new\n")
        (self.repo / "math.py").unlink()
        with patch("worktree_files.saved_file", wraps=saved_file) as opening:
            sut = browse

            # Act
            result = sut(self.selected())

            # Assert
            paths = rows(result)
            self.assertEqual(set(paths), {".gitignore", "new text.txt", "new.txt", "util.py"})
            self.assertTrue(paths["new.txt"]["untracked"])
            self.assertNotIn("untracked", paths["util.py"])
            self.assertRegex(paths["util.py"]["id"], r"^[0-9a-f]{32}$")
            self.assertRegex(result["version"], r"^[0-9a-f]{64}$")
            self.assertIsNone(result["source"])
            opening.assert_not_called()

            self.file("util.py", "\tone\r\n\r\n\ttwo")
            selected = browse(self.selected(), paths["util.py"]["id"], known=result["version"])
            opening.assert_called_once()
            self.assertEqual(opening.call_args.args[1], "util.py")
        source = selected["source"]
        self.assertNotIn("files", selected)
        self.assertEqual(source["lines"], ["\tone", "", "\ttwo"])
        self.assertEqual(source["size"], len(b"\tone\r\n\r\n\ttwo"))
        self.assertEqual((source["page"], source["pages"], source["view"]), (0, 1, "text"))

        old_version = source["version"]
        self.file("util.py", "current saved text")
        current = browse(self.selected(), paths["util.py"]["id"], known=result["version"])
        self.assertNotIn("files", current)
        self.assertNotEqual(current["source"]["version"], old_version)
        self.assertEqual(current["source"]["lines"], ["current saved text"])

    def test_unborn_worktree_includes_staged_and_untracked_files(self) -> None:
        # Arrange
        root = self.home.parent / "unborn"
        self.git("init", "-q", "--template=", "-b", "first-branch", str(root))
        (root / "staged.txt").write_bytes(b"staged")
        self.git("-C", str(root), "add", "staged.txt")
        (root / "other.txt").write_bytes(b"other")
        sut = browse

        # Act
        result = sut(Checkout.locate(root), branch="first-branch")

        # Assert
        paths = rows(result)
        self.assertEqual(result["branch"], "first-branch")
        self.assertNotIn("untracked", paths["staged.txt"])
        self.assertTrue(paths["other.txt"]["untracked"])

    def test_linked_checkout_uses_local_files_and_its_own_ids(self) -> None:
        # Arrange
        other = self.home.parent / "detached"
        self.git("worktree", "add", "-q", "--detach", str(other), "HEAD")
        self.addCleanup(self.git, "worktree", "remove", "--force", str(other))
        checkout = Checkout.locate(other)
        (other / "util.py").write_bytes(b"linked only")
        main = rows(browse(self.selected()))["util.py"]["id"]
        sut = browse

        # Act
        linked = rows(sut(checkout, branch=""))["util.py"]["id"]

        # Assert
        self.assertNotEqual(main, linked)
        self.assertIsNone(browse(checkout, main, branch="")["source"])
        self.assertEqual(browse(checkout, linked, branch="")["source"]["lines"], ["linked only"])
        with self.assertRaisesRegex(ReviewError, "branch changed"):
            browse(checkout, branch="elsewhere")

    def _assert_rejected_selections(self, checkout: Checkout, file_id: str) -> None:
        for invalid in ("../util.py", "g" * 32, "a" * 31, ""):
            with self.subTest(file_id=invalid), self.assertRaisesRegex(ReviewError, "selection"):
                browse(checkout, invalid)
        for invalid in (-1, "3", True):
            with self.subTest(page=invalid), self.assertRaisesRegex(ReviewError, "page"):
                browse(checkout, file_id, invalid)

    def test_stale_and_malformed_selections_cannot_open_source(self) -> None:
        # Arrange
        self.file("temporary.txt", "first")
        checkout = self.selected()
        first = browse(checkout)
        file_id = rows(first)["temporary.txt"]["id"]
        (self.repo / "temporary.txt").unlink()
        with patch("worktree_files.saved_file") as opening:
            sut = browse

            # Act
            updated = sut(checkout, file_id, known=first["version"])

            # Assert
            self.assertIsNone(updated["source"])
            self.assertIn("no longer available", updated["warning"])
            self.assertNotIn("temporary.txt", rows(updated))
            self._assert_rejected_selections(checkout, file_id)
            opening.assert_not_called()

    def test_normal_file_with_ten_thousand_lines_and_empty_file(self) -> None:
        # Arrange
        text = ("\t" + "w" * 78 + "\n") * 10_000
        self.file("normal.txt", text)
        self.file("empty.txt", "")
        checkout = self.selected()
        available = rows(browse(checkout))
        sut = browse

        # Act
        normal = sut(checkout, available["normal.txt"]["id"])["source"]

        # Assert
        self.assertEqual(normal["pages"], 1)
        self.assertEqual(normal["lines"], text.splitlines())
        empty = browse(checkout, available["empty.txt"]["id"])["source"]
        self.assertEqual(empty["pages"], 1)
        self.assertEqual(empty["lines"], [])
        self.assertEqual(empty["note"], "Empty file")

    def test_text_pages_keep_utf8_and_crlf_at_boundaries(self) -> None:
        # Arrange
        checkout = self.selected()
        content = "a" * (TEXT_PAGE - 2) + "🐻\r\n\tsecond\n"
        self.file("large.txt", content)
        key = rows(browse(checkout))["large.txt"]["id"]
        first = browse(checkout, key)["source"]
        sut = browse

        # Act
        second = sut(checkout, key, 1)["source"]

        # Assert
        self.assertEqual(first["pages"], 2)
        self.assertEqual(first["lines"], ["a" * (TEXT_PAGE - 2) + "🐻"])
        self.assertEqual(second["lines"], ["\tsecond"])
        self.assertEqual(second["page"], 1)
        self.assertNotEqual(first["version"], second["version"])

        content = "a" * (TEXT_PAGE - 1) + "🐻" + "b" * 10_000
        self.file("large.txt", content)
        first = browse(checkout, key)["source"]
        second = browse(checkout, key, 1)["source"]
        self.assertEqual(first["lines"][0] + second["lines"][0], content)

        self.file("large.txt", "short")
        shrunk = browse(checkout, key, 1)["source"]
        self.assertEqual(shrunk["page"], 0)
        self.assertEqual(shrunk["lines"], ["short"])

    def test_binary_has_bounded_pages_and_hex_offsets(self) -> None:
        # Arrange
        content = b"\0" + b"z" * (BYTE_PAGE - 1) + b"\xff<>&"
        (self.repo / "asset.bin").write_bytes(content)
        checkout = self.selected()
        key = rows(browse(checkout))["asset.bin"]["id"]
        first = browse(checkout, key)["source"]
        sut = browse

        # Act
        second = sut(checkout, key, 1)["source"]

        # Assert
        self.assertEqual(first["view"], second["view"])
        self.assertEqual(first["view"], "bytes")
        self.assertEqual(first["size"], len(content))
        self.assertEqual(first["pages"], 2)
        self.assertEqual(len(first["lines"]), BYTE_PAGE // 16)
        self.assertTrue(second["lines"][0].startswith(f"{BYTE_PAGE:08x}  ff 3c 3e 26 "))
        self.assertTrue(second["lines"][0].endswith("|.<>&|"))

    def test_character_or_crlf_ending_on_page_boundary_leaves_no_empty_page(self) -> None:
        # Arrange
        checkout = self.selected()
        key = rows(browse(checkout))["util.py"]["id"]
        endings = ("🐻", "🐻\r\n", "\r\n")
        sut = self._read_endings

        # Act
        samples = sut(checkout, key, endings)

        # Assert
        self._assert_single_pages(samples)

    def _read_endings(self, checkout: Checkout, key: str,
                      endings: tuple[str, ...]) -> list[tuple[str, FileListing]]:
        samples: list[tuple[str, FileListing]] = []
        for ending in endings:
            self.file("util.py", "a" * (TEXT_PAGE - 1) + ending)
            samples.append((ending, browse(checkout, key)))
        return samples

    def _assert_single_pages(self, samples: list[tuple[str, FileListing]]) -> None:
        for ending, result in samples:
            with self.subTest(ending=ending):
                text = "a" * (TEXT_PAGE - 1) + ending
                source = result["source"]
                self.assertIsNotNone(source)
                self.assertEqual(source["pages"], 1)
                self.assertEqual(source["lines"], [text.rstrip("\r\n")])

    def test_quiet_inventory_skips_whole_checkout_scans_but_rechecks_ignore_rules(self) -> None:
        # Arrange
        self.file("fresh.py", "new\n")
        checkout = self.selected()
        memo = {}
        first = browse(checkout, memo=memo)
        paths = rows(first)
        tracked = paths["util.py"]["id"]
        new = paths["fresh.py"]["id"]
        options = dict(known=first["version"], memo=memo)
        with patch("worktree_files.tracked_paths", side_effect=AssertionError("unexpected full scan")):
            self.assertIn("    return abs(x)", browse(checkout, tracked, changes=set(), **options)["source"]["lines"])
            self.assertEqual(browse(checkout, new, changes=set(), **options)["source"]["lines"], ["new"])
            self.file("fresh.py", "updated\n")
            saved = browse(checkout, new, changes={"fresh.py"}, **options)
            self.assertEqual(saved["source"]["lines"], ["updated"])

        # This user-level file is outside the worktree's native watch.
        ignore = self.home.parent / "git" / "ignore"
        ignore.parent.mkdir()
        ignore.write_bytes(b"fresh.py\n")
        sut = browse

        # Act
        hidden = sut(checkout, new, changes=set(), **options)

        # Assert
        self.assertIsNone(hidden["source"])
        self.assertNotIn("fresh.py", rows(hidden))

    def test_cached_id_rechecks_index_membership_before_reading(self) -> None:
        # Arrange
        checkout = self.selected()
        memo = {}
        first = browse(checkout, memo=memo)
        key = rows(first)["util.py"]["id"]
        self.git("rm", "--cached", "-q", "util.py")
        self.file(".gitignore", "util.py\n")
        with patch("worktree_files.saved_file") as source:
            sut = browse

            # Act
            result = sut(checkout, key, known=first["version"], memo=memo, changes=set())

            # Assert
            self.assertIsNone(result["source"])
            source.assert_not_called()

    def _create_ignored_trees(self) -> None:
        for folder in ("node_modules", "src/project/bin", "src/bin"):
            (self.repo / folder).mkdir(parents=True)
        for folder in ("node_modules", "src/project/bin"):
            for index in range(20):
                self.file(f"{folder}/{index}.js", "ignored")

    def test_ignored_trees_do_not_consume_the_untracked_scan_budget(self) -> None:
        # Arrange
        self.file(".gitignore", "node_modules/\nbin/\n!src/bin/\n")
        self._create_ignored_trees()
        self.git("add", "-f", "node_modules/0.js")
        self.file("src/bin/visible.js", "re-included")
        self.file("src/project/code.py", "draft")
        with patch("worktree_files.MAX_SCAN_ENTRIES", 16):
            sut = browse

            # Act
            result = sut(self.selected())

        # Assert
        self.assertNotIn("warning", result)
        self.assertEqual(set(rows(result)), {"math.py", "new text.txt", "util.py", ".gitignore",
                                             "node_modules/0.js", "src/bin/visible.js", "src/project/code.py"})

    def test_custom_ignores_only_disable_untracked_files(self) -> None:
        # Arrange
        self.file("unknown.txt", "potentially ignored")
        self.git("config", "core.excludesFile", str(self.home.parent / "user-ignore"))
        checkout = self.selected()
        sut = browse

        # Act
        result = sut(checkout)

        # Assert
        self.assertEqual(set(rows(result)), {"math.py", "new text.txt", "util.py"})
        self.assertIn("ignore rules", result["warning"])
        tracked = rows(result)["util.py"]["id"]
        self.assertIsNotNone(browse(checkout, tracked)["source"])

    def test_nested_and_bare_repositories_and_gitlinks_are_excluded(self) -> None:
        # Arrange
        (self.repo / "nested").mkdir()
        self.file("nested/old.txt", "tracked before a nested repository was initialized")
        self.git("add", "--", "nested")
        self.git("init", "-q", "--template=", str(self.repo / "nested"))
        self.file("nested/visible.txt", "outside the selected repository")
        self.git("init", "-q", "--template=", "--bare", str(self.repo / "bare"))
        (self.repo / "module").mkdir()
        self.file("module/saved.txt", "not a root worktree file")
        head = self.git("rev-parse", "HEAD").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", f"160000,{head},module")
        self.file("allowed.txt", "safe")
        sut = browse

        # Act
        listing = sut(self.selected())

        # Assert
        self.assertEqual(set(rows(listing)), {"allowed.txt", "math.py", "new text.txt", "util.py"})

    def test_hardlinks_are_hidden_and_a_linked_ignore_is_never_read(self) -> None:
        # Arrange
        outside = self.home.parent / "outside.txt"
        outside.write_bytes(b"secret")
        (self.repo / "math.py").unlink()
        try:
            os.link(outside, self.repo / "math.py")
            os.link(outside, self.repo / "untracked.txt")
        except OSError as exc:
            self.skipTest(f"Hardlinks unavailable: {exc}")
        paths = rows(browse(self.selected()))
        self.assertNotIn("math.py", paths)
        self.assertNotIn("untracked.txt", paths)

        os.link(outside, self.repo / ".gitignore")
        sut = browse

        # Act
        result = sut(self.selected())

        # Assert
        self.assertIn("ignore rules", result["warning"])
        self.assertIsNotNone(browse(self.selected(), paths["util.py"]["id"])["source"])

    def _link_outside(self, outside: Path, folder: Path) -> None:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(folder))
            self.addCleanup(folder.rmdir)
        else:
            folder.symlink_to(outside, target_is_directory=True)
            self.addCleanup(folder.unlink)

    def test_git_does_not_descend_a_link_even_if_its_old_contents_were_tracked(self) -> None:
        # Arrange
        name = "linked[old]"
        folder = self.repo / name
        folder.mkdir()
        self.file(name + "/old.txt", "in index")
        self.git("add", "--", name)
        (folder / "old.txt").unlink()
        folder.rmdir()

        outside = self.home.parent / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_bytes(b"not part of this checkout")
        self._link_outside(outside, folder)

        self.file("allowed.txt", "safe")
        untracked = LiveRepo.untracked

        def checked(repo: LiveRepo) -> list[str] | None:
            raw = repo.read(*repo.untracked_args)
            self.assertNotIn(b"secret.txt", raw)
            return untracked(repo, raw)

        with patch("worktree_files.LiveRepo.untracked", checked):
            sut = browse

            # Act
            result = sut(self.selected())

        # Assert
        self.assertEqual(set(rows(result)), {"allowed.txt", "math.py", "new text.txt", "util.py"})


if __name__ == "__main__":
    unittest.main()
