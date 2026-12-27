"""Check the authenticated file browser boundary and its live invalidation."""
from test_dashboard import DashboardCase
from test_portable import fetch, running
from dashboard import Dashboard
from live_git import Checkout


class FileRouteTests(DashboardCase):
    def test_only_registered_live_targets_and_opaque_ids_can_open_files(self) -> None:
        # Arrange
        with running(Dashboard(roots=[self.repo])) as app:
            tree = app.list_trees()[0]["id"]
            route = "worktrees/" + tree + "/files"
            self.assertEqual(fetch(app, route, token="invalid")[0], 403)
            self.assertEqual(fetch(app, route, "POST")[0], 404)
            self.assertEqual(fetch(app, route + "/../../util.py")[0], 404)
            self.assertEqual(fetch(app, route + "/util.py/0")[0], 404)
            self.assertEqual(fetch(app, route, **{"X-PeekCub-Version": "../util.py"})[0], 400)
            self.assertEqual(fetch(app, "worktrees/" + "0"*32 + "/files")[0], 404)
            sut = fetch

            # Act
            status, listing = sut(app, route)

            # Assert
            self.assertEqual(status, 200)
            self.assertIsNone(listing["source"])
            self.assertNotIn("return abs(x)", str(listing))
            file = next(entry for entry in listing["files"] if entry["path"] == "util.py")
            selected = route + "/" + file["id"] + "/0"
            status, response = fetch(app, selected, **{"X-PeekCub-Version": listing["version"]})
            self.assertEqual(status, 200)
            self.assertNotIn("files", response)
            self.assertIn("    return abs(x)", response["source"]["lines"])
            known = listing["version"] + "." + response["source"]["version"]
            unchanged = fetch(app, selected, **{"X-PeekCub-Version": known})[1]
            self.assertNotIn("source", unchanged)
            self.assertNotIn("files", unchanged)
            self.file("util.py", "latest save\n")
            current = fetch(app, selected, **{"X-PeekCub-Version": known, "X-PeekCub-Refresh": "1"})[1]
            self.assertEqual(current["source"]["lines"], ["latest save"])

    def test_story_outside_discovery_enforces_the_original_branch_and_rejects_pins(self) -> None:
        # Arrange
        with running(Dashboard(roots=[])) as app:
            checkout = Checkout.locate(self.repo)
            live = app.stories.add(checkout, title="Draft")
            pin = app.stories.add(checkout, title="Checkpoint", commit="HEAD")
            self.assertEqual(app.list_trees(), [])
            route = "stories/" + live["id"] + "/files"
            status, listing = fetch(app, route)
            self.assertEqual(status, 200)
            self.assertEqual(len(listing["files"]), 3)
            pinned = fetch(app, "stories/" + pin["id"] + "/files")[1]
            self.assertIn("live slice", pinned["reason"])
            self.git("switch", "-q", "-c", "replacement")
            self.file("different.txt", "another project\n")
            sut = fetch

            # Act
            paused = sut(app, route + "/" + listing["files"][0]["id"] + "/0")[1]

            # Assert
            self.assertIn("branch changed", paused["reason"])
            self.assertNotIn("source", paused)
            self.assertNotIn("files", paused)
