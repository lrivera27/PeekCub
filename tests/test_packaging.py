"""Validate local and update inputs before any app is published."""
from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from updates.archive import package
from viewer import Recipe, local_file, manifest


class PackagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.recipe: Recipe = manifest(local_file)
        self.archive = BytesIO()

    def _read(self, name: str) -> bytes:
        if name == "assets/bundle.json":
            return json.dumps(self.recipe).encode("utf-8")
        return local_file(name)

    def _reject(self) -> None:
        with self.assertRaises(ValueError):
            package(self.archive, self._read, None)

    def test_missing_nested_operation_preserves_existing_build(self) -> None:
        # Arrange
        self.recipe["python"].remove("story/register")
        self.archive.write(b"working archive")

        # Act
        self._reject()

        # Assert
        self.assertEqual(self.archive.getvalue(), b"working archive")

    def test_rejects_parent_traversal_in_update(self) -> None:
        # Arrange
        self.recipe["python"].append("story/../../private")

        # Act
        self._reject()

        # Assert
        self.assertEqual(self.archive.getvalue(), b"")

    def test_historical_flat_manifest_is_readable(self) -> None:
        # Arrange
        self.recipe["format"] = 1
        self.recipe["python"] = ["dashboard", "story_cli"]

        # Act
        recipe = manifest(self._read)

        # Assert
        self.assertEqual(recipe["python"], ["dashboard", "story_cli"])

    def test_old_format_cannot_silently_omit_feature_packages(self) -> None:
        # Arrange
        self.recipe["format"] = 1

        # Act
        self._reject()

        # Assert
        self.assertEqual(self.archive.getvalue(), b"")

    def test_current_build_includes_story_and_viewer_commands(self) -> None:
        # Arrange
        sut = package

        # Act
        sut(self.archive, self._read, None)

        # Assert
        with ZipFile(self.archive) as app:
            self.assertIsNone(app.testzip())
            self.assertIn("story/command.py", app.namelist())
            self.assertIn("startup/command.py", app.namelist())
            self.assertNotIn("story_cli.py", app.namelist())
            self.assertNotIn("build_app.py", app.namelist())
