"""Missing weighbridge tile: last upload date, exact litres, near-miss note.

Rows are plain dicts, the same shape collection issues already take. The
collections seed is read as a file. Nothing here opens a database.
"""

from __future__ import annotations

import datetime as dt
import json
import unittest
from pathlib import Path

from services.production_issues import collection_issues

SEED = Path(__file__).resolve().parent.parent / "seeds" / "nml_collections.json"
TODAY = dt.date(2026, 8, 26)


def _row(farm, day, litres, bridge=None, load=1, manual=False):
    return {
        "farm": farm,
        "sample_date": day,
        "load_number": load,
        "litres_load": litres,
        "litres_weighbridge": bridge,
        "manual_match": manual,
    }


def _orphan(farm, day, litres, load=9):
    return _row(farm, day, None, bridge=litres, load=load)


def _issues(rows, today=TODAY):
    return collection_issues(rows, today=today)


def _one(rows, farm, metric, today=TODAY):
    found = [
        issue
        for issue in _issues(rows, today)
        if issue["farm"] == farm and issue["metric"] == metric
    ]
    return found[0] if found else None


class MissingWeighbridgeTests(unittest.TestCase):
    def test_upload_day_and_later_are_not_flagged(self):
        rows = [
            _row("ALH", dt.date(2026, 8, 24), 28000, 28000, load=1),
            _row("BNK", dt.date(2026, 8, 23), 12000, load=1),
            _row("BNK", dt.date(2026, 8, 24), 12000, load=1),
            _row("BNK", dt.date(2026, 8, 25), 12000, load=1),
        ]
        issue = _one(rows, "BNK", "missing_weighbridge")
        self.assertIsNotNone(issue)
        self.assertEqual(issue["value"], 1)
        self.assertIn("Sun 23 Aug load 1 (12,000 L)", issue["comment"])
        self.assertNotIn("24 Aug load", issue["comment"])
        self.assertNotIn("25 Aug load", issue["comment"])
        self.assertIn("last upload (Mon 24 Aug)", issue["comment"])
        self.assertEqual(issue["label"], "Missing weighbridge")
        self.assertEqual(issue["href"], "/milk-quality/collections?farm=BNK")

    def test_exact_litres_on_the_load_are_a_match(self):
        rows = [
            _row("ALH", dt.date(2026, 8, 24), 28000, 28100),
            _row("BNK", dt.date(2026, 8, 23), 12000, 12000),
        ]
        self.assertIsNone(_one(rows, "BNK", "missing_weighbridge"))

    def test_exact_unassigned_weighbridge_is_a_match(self):
        rows = [
            _row("ALH", dt.date(2026, 8, 24), 28000, 28000),
            _row("BNK", dt.date(2026, 8, 23), 12000, load=1),
            _orphan("BNK", dt.date(2026, 8, 24), 12000),
        ]
        self.assertIsNone(_one(rows, "BNK", "missing_weighbridge"))

    def test_near_miss_is_a_note_and_still_an_issue(self):
        rows = [
            _row("ALH", dt.date(2026, 8, 24), 28000, 28000),
            _row("BNK", dt.date(2026, 8, 24), 15000, 15000, load=1),
            _row("BNK", dt.date(2026, 8, 23), 12000, load=2),
            _orphan("BNK", dt.date(2026, 8, 23), 12040),
        ]
        issue = _one(rows, "BNK", "missing_weighbridge")
        self.assertEqual(issue["value"], 1)
        self.assertIn(
            "Sun 23 Aug load 2 (12,000 L) looks like it could match "
            "an unassigned weighbridge of 12,040 L but is not the exact litres.",
            issue["comment"],
        )

    def test_near_miss_on_the_next_day_names_that_day(self):
        rows = [
            _row("ALH", dt.date(2026, 8, 24), 28000, 28000),
            _row("COF", dt.date(2026, 8, 22), 8000, load=1),
            _orphan("COF", dt.date(2026, 8, 23), 8100),
        ]
        issue = _one(rows, "COF", "missing_weighbridge")
        self.assertIn("unassigned weighbridge of 8,100 L on Sun 23 Aug", issue["comment"])
        self.assertIn("but is not the exact litres.", issue["comment"])

    def test_a_different_size_is_not_called_a_near_miss(self):
        rows = [
            _row("ALH", dt.date(2026, 8, 24), 28000, 28000),
            _row("BNK", dt.date(2026, 8, 24), 15000, 15000, load=1),
            _row("BNK", dt.date(2026, 8, 23), 900, load=4),
            _orphan("BNK", dt.date(2026, 8, 23), 28000),
        ]
        issue = _one(rows, "BNK", "missing_weighbridge")
        self.assertNotIn("looks like it could match", issue["comment"])
        self.assertIn("Sun 23 Aug load 4 (900 L)", issue["comment"])

    def test_two_loads_cannot_share_one_exact_weighbridge(self):
        rows = [
            _row("ALH", dt.date(2026, 8, 24), 28000, 28000),
            _row("SFR", dt.date(2026, 8, 24), 18000, 18000, load=3),
            _row("SFR", dt.date(2026, 8, 22), 15000, load=1),
            _row("SFR", dt.date(2026, 8, 22), 15000, load=2),
            _orphan("SFR", dt.date(2026, 8, 22), 15000),
        ]
        issue = _one(rows, "SFR", "missing_weighbridge")
        self.assertEqual(issue["value"], 2)
        self.assertNotIn("looks like it could match", issue["comment"])

    def test_a_hand_match_is_left_alone(self):
        rows = [
            _row("ALH", dt.date(2026, 8, 24), 28000, 28000),
            _row("BNK", dt.date(2026, 8, 23), 12000, manual=True),
        ]
        self.assertIsNone(_one(rows, "BNK", "missing_weighbridge"))

    def test_parkes_and_a_weighbridge_already_on_the_load_stay_off_this_tile(self):
        # 1 August is old enough for the existing gap tile, and it is the upload day.
        rows = [
            _row("ALH", dt.date(2026, 8, 1), 28000, 28187),
            _row("PRK", dt.date(2026, 8, 1), 5000),
            _row("BNK", dt.date(2026, 8, 1), 11000, 11050),
        ]
        issues = _issues(rows)
        self.assertFalse(any(issue["metric"] == "missing_weighbridge" for issue in issues))
        # ALH within 1,000 L is still not a weighbridge-gap tile.
        self.assertFalse(
            any(issue["farm"] == "ALH" and issue["metric"] == "weighbridge" for issue in issues)
        )
        # Another farm still has to match exactly. That rule is unchanged.
        gap = _one(rows, "BNK", "weighbridge")
        self.assertIsNotNone(gap)
        self.assertIn("11,050", gap["comment"])

    def test_each_farm_uses_its_own_upload_day(self):
        rows = [
            _row("ALH", dt.date(2026, 8, 10), 28000, 28000),
            _row("ALH", dt.date(2026, 8, 15), 28000),
            _row("BNK", dt.date(2026, 8, 20), 10000, 10000),
            _row("BNK", dt.date(2026, 8, 15), 10000),
            _row("BNK", dt.date(2026, 8, 20), 10000, load=2),
        ]
        self.assertIsNone(_one(rows, "ALH", "missing_weighbridge"))
        issue = _one(rows, "BNK", "missing_weighbridge")
        self.assertEqual(issue["value"], 1)
        self.assertIn("Sat 15 Aug", issue["comment"])
        self.assertNotIn("20 Aug load", issue["comment"])

    def test_a_farm_with_no_upload_uses_the_latest_one(self):
        rows = [
            _row("ALH", dt.date(2026, 8, 20), 28000, 28000),
            _row("COF", dt.date(2026, 8, 19), 9000),
            _row("COF", dt.date(2026, 8, 20), 9000),
        ]
        issue = _one(rows, "COF", "missing_weighbridge")
        self.assertEqual(issue["value"], 1)
        self.assertIn("Wed 19 Aug", issue["comment"])
        self.assertIn("last upload (Thu 20 Aug)", issue["comment"])

    def test_no_upload_anywhere_shows_nothing(self):
        rows = [
            _row("BNK", dt.date(2026, 8, 10), 10000),
            _row("PRK", dt.date(2026, 8, 24), 4000, 4000),
        ]
        self.assertFalse(
            any(issue["metric"] == "missing_weighbridge" for issue in _issues(rows))
        )

    def test_seed_flags_loads_before_the_upload_and_not_the_upload_day(self):
        raw = json.loads(SEED.read_text(encoding="utf-8"))
        rows = [
            {
                "farm": row.get("farm"),
                "sample_date": row.get("sample_date"),
                "load_number": row.get("load_number"),
                "litres_load": row.get("litres_load"),
                "litres_weighbridge": row.get("litres_weighbridge"),
                "manual_match": False,
            }
            for row in raw
        ]
        issues = _issues(rows, TODAY)
        missing = {
            issue["farm"]: issue
            for issue in issues
            if issue["metric"] == "missing_weighbridge"
        }
        self.assertNotIn("ALH", missing)
        self.assertNotIn("PRK", missing)
        for farm in ("BNK", "SFR", "COF"):
            self.assertGreater(missing[farm]["value"], 0)
            self.assertNotIn("24 Aug load", missing[farm]["comment"])
            self.assertNotIn("25 Aug", missing[farm]["comment"])
            self.assertIn("last upload (Mon 24 Aug)", missing[farm]["comment"])
            self.assertNotIn("looks like it could match", missing[farm]["comment"])
        # August is outside November and December, so the same file shows nothing now.
        later = _issues(rows, dt.date(2026, 12, 4))
        self.assertFalse(any(issue["metric"] == "missing_weighbridge" for issue in later))


if __name__ == "__main__":
    unittest.main()
