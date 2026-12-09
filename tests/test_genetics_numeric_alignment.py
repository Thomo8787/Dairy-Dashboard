"""Numeric Genetics columns are centred. Names and identifier text stay left."""

from __future__ import annotations

import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_BULLS = _ROOT / "templates" / "genetics" / "bull_search.html"
_FEMALES = _ROOT / "templates" / "genetics" / "females.html"
_FEMALES_JS = _ROOT / "static" / "js" / "females.js"


def _rule(text: str, selector: str) -> str:
    start = text.index(selector)
    return text[start : text.index("}", start)]


class GeneticsNumericAlignmentTests(unittest.TestCase):
    def test_bull_numeric_columns_are_centred(self):
        text = _BULLS.read_text(encoding="utf-8")
        rule = _rule(text, "#bulls-table th.num,\n    #bulls-table td.num")
        self.assertIn("text-align: center", rule)
        self.assertNotIn("text-align: right", rule)
        self.assertNotIn("#bulls-table th.num { text-align: right", text)
        name = _rule(text, "#bulls-table th.bull-name")
        self.assertNotIn("text-align", name)
        self.assertIn('{ key: "bull_name", label: "Bull Name", type: "text" }', text)
        self.assertIn('{ key: "hbn", label: "HBN", type: "text" }', text)
        self.assertIn('{ key: "sire_name", label: "Sire", type: "text" }', text)
        self.assertIn('{ key: "rank", label: "PLI Rank", type: "num", digits: 0 }', text)

    def test_female_numeric_columns_are_centred(self):
        text = _FEMALES.read_text(encoding="utf-8")
        rule = _rule(text, "#females-table td.num, #females-table th.num")
        self.assertIn("text-align: center", rule)
        self.assertNotIn("text-align: right", rule)
        script = _FEMALES_JS.read_text(encoding="utf-8")
        self.assertIn('if (col.type === "num") classes.push("num");', script)
        self.assertIn('{ key: "visual_id", label: "Visual ID", type: "text" }', script)
        self.assertIn('{ key: "eartag", label: "Eartag", type: "text" }', script)
        self.assertIn('{ key: "sire_name", label: "Sire", type: "text" }', script)
        self.assertIn('type: col.numeric ? "num" : "text"', script)


if __name__ == "__main__":
    unittest.main()
