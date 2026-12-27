"""Exercise the bottom scrollbars and the draggable diff overview."""
from contextlib import ExitStack

from test_dashboard import DashboardCase
from test_portable import running
from dashboard import Dashboard
from live_git import Checkout


class ScrollDragTests(DashboardCase):
    def setUp(self) -> None:
        super().setUp()
        self.expect, sync_playwright, binary = self.browser_tools()
        rows = [f"Marker {n:04d}\n" for n in range(1000)]
        self.file("rows.txt", "".join(rows))
        self.commit("Numbered rows")
        # Keep the two changes far from the intermediate drag positions.
        rows[0], rows[-1] = "Changed first\n", "Changed last\n"
        # Only After has a line wide enough for a horizontal scrollbar.
        rows[1] = "Long row " + "abcdefghij " * 30 + "far end\n"
        self.file("rows.txt", "".join(rows))
        app = Dashboard(roots=[self.repo], preferences=self.home / "PeekCub" / "preferences.json")
        app.preferences.values["landing"] = "stories"
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(running(app))
        app.stories.add(Checkout.locate(self.repo), title="Scroll through changes")
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(executable_path=binary)
        stack.callback(browser.close)
        self.page = browser.new_page()
        self.page.set_default_timeout(8000)
        self.page.goto(app.origin + "/#" + app.token)
        self.page.locator(".sliceOpen").click()
        self.panes = self.page.locator(".reader")
        self.expect(self.panes.last.get_by_text("Changed first", exact=True)).to_be_in_viewport()

    def test_either_bottom_scrollbar_moves_both_panes_and_keeps_the_column_between_rows(self) -> None:
        # Arrange
        page, panes = self.page, self.panes
        page.locator("#sideBySide").click()
        self.expect(panes).to_have_count(2)
        sut = self._scroll_both_ways

        # Act
        sut()

        # Replace the mounted window with short lines on both sides.

        # Assert
        panes.first.evaluate("r => r.scrollTop = 8000")
        self.expect(panes.last.get_by_text("Long row", exact=False)).to_have_count(0)
        self.assertEqual(panes.evaluate_all("vs => vs.map(r => [r.scrollTop, r.scrollLeft])"),
                         [[8000, 260], [8000, 260]])
        page.locator("#findBtn").click()
        page.locator("#findQuery").fill("far end")
        self.expect(panes.last.locator(".activeHit")).to_be_in_viewport()
        before, after = panes.evaluate_all("vs => vs.map(r => r.scrollLeft)")
        self.assertGreater(after, 720)
        self.assertAlmostEqual(before, after, delta=1)
        page.keyboard.press("Escape")
        page.locator("#wrapLines").click()
        self.assertEqual(panes.evaluate_all("vs => vs.map(r => r.scrollWidth - r.clientWidth)"), [0, 0])

    def test_overview_drag_paints_both_panes_before_release_without_snapping_to_a_change(self) -> None:
        # Arrange
        page, panes = self.page, self.panes
        page.locator("#sideBySide").click()
        self.expect(panes).to_have_count(2)
        rail = page.locator("#rail").bounding_box()
        thumb = page.locator("#windowThumb").bounding_box()
        x = thumb["x"] + thumb["width"] / 2
        y = thumb["y"] + thumb["height"] / 2
        travel = rail["height"] - thumb["height"]

        page.mouse.move(x, y)
        page.mouse.down()
        sut = self._drag

        # Act
        after = sut(x, y, travel)

        # Assert
        page.mouse.up()
        self._assert_release(after)

    def test_inline_drag_can_leave_the_track_and_marker_clicks_still_jump(self) -> None:
        # Arrange
        page, pane = self.page, self.panes
        page.locator("#oneSide").click()
        self.expect(pane).to_have_count(1)
        rail = page.locator("#rail").bounding_box()
        top, bottom = rail["y"], rail["y"] + rail["height"]
        x = rail["x"] + rail["width"] / 2
        page.mouse.move(x, top + rail["height"] / 3)
        page.mouse.down()
        sut = page.mouse.move

        # Act
        sut(x - 100, bottom + 12)

        # Assert
        self.expect(pane.get_by_text("Changed last", exact=True)).to_be_in_viewport()
        page.mouse.move(x - 100, top - 12)
        self.expect(pane.get_by_text("Changed first", exact=True)).to_be_in_viewport()
        page.mouse.up()
        page.mouse.click(x, bottom - 2)
        self.expect(pane.get_by_text("Changed last", exact=True)).to_be_in_viewport()
        page.mouse.click(x, top + 2)
        self.expect(pane.get_by_text("Changed first", exact=True)).to_be_in_viewport()

    def _scroll_both_ways(self) -> None:
        page, panes = self.page, self.panes
        for pane, left in [(panes.last, 720), (panes.first, 260)]:
            pane.evaluate("(r, x) => r.scrollLeft = x", left)
            page.wait_for_function("""x => [...document.querySelectorAll('.reader')]
                .every(r => Math.abs(r.scrollLeft - x) < 1)""", arg=left)

    def _drag(self, x: float, y: float, travel: float) -> float:
        page, panes = self.page, self.panes
        for fraction, marker in [(0.25, "Marker 0250"), (0.75, "Marker 0750")]:
            page.mouse.move(x, y + travel * fraction, steps=5)
            for pane in (panes.first, panes.last):
                self.expect(pane.get_by_text(marker, exact=True)).to_be_in_viewport()
            before, after = panes.evaluate_all("panes => panes.map(p => p.scrollTop)")
            self.assertAlmostEqual(before, after, delta=1)
        return after

    def _assert_release(self, after: float) -> None:
        panes = self.panes
        for pane in (panes.first, panes.last):
            self.expect(pane.get_by_text("Marker 0750", exact=True)).to_be_in_viewport()
            self.assertAlmostEqual(pane.evaluate("p => p.scrollTop"), after, delta=1)
