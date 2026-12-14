"""Weighbridge Unmatched uses the normal colour at zero, and red only above zero."""

from __future__ import annotations

import unittest
from pathlib import Path

_TEMPLATE = (
    Path(__file__).resolve().parents[1] / "templates" / "milk_quality" / "collections.html"
)


def _rule(text: str, selector: str) -> str:
    start = text.index(selector)
    return text[start : text.index("}", start)]


class WeighbridgeUnmatchedColourTests(unittest.TestCase):
    def test_zero_is_the_normal_colour_and_a_count_above_zero_is_red(self):
        text = _TEMPLATE.read_text(encoding="utf-8")
        tile = next(
            line.strip()
            for line in text.splitlines()
            if 'label: "Weighbridge Unmatched"' in line
        )
        self.assertEqual(
            tile,
            '{ label: "Weighbridge Unmatched", value: String(summary.weighbridge_unmatched || 0), '
            "warn: (summary.weighbridge_unmatched || 0) > 0 },",
        )
        self.assertNotIn("warn: true", text)
        self.assertIn('const tone = c.ok ? " ok" : c.warn ? " warn" : "";', text)
        marker = ".summary-card .value {"
        colour = text.index(marker, text.index(marker) + len(marker))
        self.assertIn("color: #1e3a5f;", text[colour : text.index("}", colour)])
        self.assertIn("color: #b91c1c;", _rule(text, ".summary-card .value.warn {"))
        self.assertIn(
            '{ label: "Weighbridge Matched", value: (summary.weighbridge_matched || 0) + " / " + (summary.count || 0) },',
            text,
        )
        self.assertIn(
            '{ label: "NML unmatched", value: String(summary.nml_unmatched_count || 0), warn: (summary.nml_unmatched_count || 0) > 0 },',
            text,
        )
        self.assertIn(
            '{ label: "Estimated Weighbridge", value: estimated != null ? intFmt(estimated) : "—", warn: estimatedDiffers },',
            text,
        )


if __name__ == "__main__":
    unittest.main()
