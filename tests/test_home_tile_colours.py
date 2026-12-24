"""Home tab tiles use the Production pale fill, border, and state colours."""

from __future__ import annotations

import os
import unittest

_CSS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "css", "app.css")


class HomeTileColourTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(_CSS, encoding="utf-8") as handle:
            cls.css = handle.read()

    def test_green_and_amber_tiles_use_the_production_pale_fill_and_border(self):
        green = self.css.split(".home-widget.status-green {", 1)[1].split("}", 1)[0]
        amber = self.css.split(".home-widget.status-yellow {", 1)[1].split("}", 1)[0]
        unknown = self.css.split(".home-widget.status-unknown,", 1)[1].split("}", 1)[0]
        self.assertIn("background: #f8fafc;", green)
        self.assertIn("border-color: var(--line);", green)
        self.assertIn("background: #f8fafc;", amber)
        self.assertIn("border-color: var(--line);", amber)
        self.assertIn("background: #f8fafc;", unknown)
        self.assertIn("border-color: var(--line);", unknown)
        self.assertNotIn("#ecfdf5", green)
        self.assertNotIn("#6ee7b7", green)
        self.assertNotIn("#fffbeb", amber)
        self.assertNotIn("#fcd34d", amber)

    def test_green_amber_and_red_states_keep_their_text_colours(self):
        self.assertIn(".home-widget.status-green .widget-title { color: #166534; }", self.css)
        self.assertIn(".home-widget.status-green .widget-kicker { color: #15803d; }", self.css)
        self.assertIn(".home-widget.status-yellow .widget-title { color: #92400e; }", self.css)
        self.assertIn(".home-widget.status-yellow .widget-kicker { color: #a16207; }", self.css)
        red = self.css.split(".home-widget.status-red {", 1)[1].split("}", 1)[0]
        self.assertIn("background: #fef2f2;", red)
        self.assertIn("border-color: #fca5a5;", red)
        self.assertIn(".home-widget.status-red .widget-title { color: #991b1b; }", self.css)
        self.assertIn(".home-widget.status-red .widget-kicker { color: #b91c1c; }", self.css)

    def test_issues_tiles_use_the_same_green_and_red_as_production(self):
        self.assertNotIn("#home-issues .home-widget.status-green {\n  background: #d1fae5;", self.css)
        self.assertNotIn("#home-issues .home-widget.status-red {\n  background: #fecaca;", self.css)
        self.assertNotIn("#d1fae5", self.css)
        self.assertNotIn("#34d399", self.css)
        self.assertIn("#home-issues .home-widget.status-green .widget-sub {\n  color: #15803d;\n}", self.css)
        self.assertIn("#home-issues .home-widget.status-red .widget-sub {\n  color: #991b1b;\n}", self.css)
        card = self.css.split(".home-issue {", 1)[1].split("}", 1)[0]
        self.assertIn("background: #fef2f2;", card)
        self.assertIn("border: 1px solid #fca5a5;", card)
        self.assertNotIn("#fee2e2", card)
        self.assertNotIn("#f87171", card)

    def test_tiles_that_are_not_red_or_yellow_use_mortality_text_colours(self):
        kicker = self.css.split(".home-widget .widget-kicker {", 1)[1].split("}", 1)[0]
        title = self.css.split(".home-widget .widget-title {", 1)[1].split("}", 1)[0]
        sub = self.css.split(".home-widget .widget-sub {", 1)[1].split("}", 1)[0]
        self.assertIn("color: #15803d;", kicker)
        self.assertIn("color: #166534;", title)
        self.assertIn("color: #15803d;", sub)
        self.assertIn(".home-widget.status-unknown .widget-title,\n.home-widget.status-error .widget-title {\n  color: #166534;\n}", self.css)
        self.assertIn(".home-widget.status-green .widget-sub { color: #15803d; }", self.css)
        self.assertNotIn(".home-widget.status-unknown .widget-title,\n.home-widget.status-error .widget-title {\n  color: var(--muted);\n}", self.css)

    def test_red_and_yellow_tiles_keep_their_text_colours(self):
        self.assertIn(".home-widget.status-yellow .widget-title { color: #92400e; }", self.css)
        self.assertIn(".home-widget.status-yellow .widget-kicker { color: #a16207; }", self.css)
        self.assertIn(".home-widget.status-yellow .widget-sub { color: var(--muted); }", self.css)
        self.assertIn(".home-widget.status-yellow .widget-sub.tone-yellow { color: #a16207; }", self.css)
        self.assertIn(".home-widget.status-red .widget-title { color: #991b1b; }", self.css)
        self.assertIn(".home-widget.status-red .widget-kicker { color: #b91c1c; }", self.css)
        self.assertIn(".home-widget.status-red .widget-sub { color: var(--muted); }", self.css)
        self.assertIn(".home-widget.status-red .widget-sub.tone-red { color: #b91c1c; }", self.css)

    def test_blue_alert_tiles_setting_recolours_red_tiles(self):
        self.assertIn("body.alert-tiles-blue .home-widget.status-red {", self.css)
        blue = self.css.split("body.alert-tiles-blue .home-widget.status-red {", 1)[1].split("}", 1)[0]
        self.assertIn("background: #eff6ff;", blue)
        self.assertIn("border-color: #93c5fd;", blue)

    def test_neutral_tab_tiles_use_the_production_pale_fill_and_border(self):
        block = self.css.split(
            "#home-fertility .home-widget:not(.status-green):not(.status-yellow):not(.status-red):not(.status-purple),",
            1,
        )[1].split("}", 1)[0]
        self.assertIn("#home-health .home-widget:not(.status-green)", block)
        self.assertIn("#home-youngstock-health .home-widget:not(.status-green)", block)
        self.assertIn("#home-calving-yard .home-widget:not(.status-green)", block)
        self.assertIn(".calving-yard-technicians-page .home-widget:not(.status-green)", block)
        self.assertIn("background: #f8fafc;", block)
        self.assertIn("border-color: var(--line);", block)


if __name__ == "__main__":
    unittest.main()
