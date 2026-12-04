"""A low sire conception rate is one issue per bull, across every farm.

The same bull must not be raised as ALH · VOGUE and again as SIRE · VOGUE.
A farm conception rate, a technician, and a 21-day rate stay on their farm.
"""

from __future__ import annotations

import datetime as dt
import unittest
from types import SimpleNamespace

from services.auth import filter_issues_for_user
from services.conception_report import _low_conception_issues
from services.issue_archive import _notes_from_stored, apply_archive, present_sire_issues

TODAY = dt.date(2026, 12, 4)


def _counts(pregnancies: int, opens: int) -> tuple[int, int, int, int]:
    return (pregnancies, opens, 0, 0)


class SireIssueTests(unittest.TestCase):
    def test_one_sire_issue_uses_services_from_every_farm(self):
        # Vogue: 149 pregnancies out of 439 diagnosed is 34%. ALH has more of
        # those services than BNK, which used to put the row under ALH.
        # Colter-P: 78 of 206 is 38%. Ross: 200 of 715 is 28%, mostly at BNK.
        year = {
            ("ALH", "cows", "2026-06", "dairy", "VOGUE"): _counts(100, 200),
            ("BNK", "cows", "2026-07", "dairy", "VOGUE"): _counts(49, 90),
            ("ALH", "cows", "2026-05", "beef", "COLTERP"): _counts(40, 80),
            ("SFR", "cows", "2026-05", "beef", "COLTERP"): _counts(38, 48),
            ("BNK", "cows", "2026-04", "beef", "ROSS"): _counts(150, 400),
            ("ALH", "cows", "2026-04", "beef", "ROSS"): _counts(50, 115),
            ("ALH", "cows", "2026-03", "", ""): _counts(0, 80),
        }
        recent = {
            ("ALH", "cows", "dairy", "VOGUE"): _counts(3, 2),
            ("BNK", "cows", "dairy", "VOGUE"): _counts(1, 2),
        }
        issues = _low_conception_issues("sire", year, recent, [])
        self.assertEqual(
            [(row["farm"], row["label"], row["value"], row["baseline"]) for row in issues],
            [
                ("Sire", "ROSS", 28, 715),
                ("Sire", "VOGUE", 34, 439),
                ("Sire", "COLTERP", 38, 206),
            ],
        )
        vogue = issues[1]
        self.assertEqual(vogue["metric"], "sire_conception")
        self.assertEqual(vogue["href"], "/fertility/sire")
        self.assertEqual(
            vogue["comment"],
            "34% across 439 services in the last 12 months. "
            "The last 60 days are 50% across 8 services, so this has picked up.",
        )
        farms = {row["farm"] for row in issues}
        self.assertNotIn("ALH", farms)
        self.assertNotIn("BNK", farms)

    def test_a_weak_farm_does_not_raise_a_sire_when_the_bull_is_fine_overall(self):
        # ALH alone is 20% on 50 services. With BNK the bull is 55% on 100.
        year = {
            ("ALH", "cows", "2026-06", "", "FINE"): _counts(10, 40),
            ("BNK", "cows", "2026-06", "", "FINE"): _counts(45, 5),
        }
        self.assertEqual(_low_conception_issues("sire", year, {}, []), [])

    def test_farms_below_50_services_still_count_once_they_are_added(self):
        year = {
            ("ALH", "cows", "2026-06", "", "SMALL"): _counts(10, 20),
            ("BNK", "cows", "2026-06", "", "SMALL"): _counts(8, 22),
        }
        issues = _low_conception_issues("sire", year, {}, [])
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["farm"], "Sire")
        self.assertEqual(issues[0]["label"], "SMALL")
        self.assertEqual(issues[0]["baseline"], 60)
        self.assertEqual(issues[0]["value"], 30)

    def test_matched_spellings_are_one_sire(self):
        year = {
            ("ALH", "cows", "2026-05", "beef", "COLTER-P"): _counts(40, 80),
            ("SFR", "cows", "2026-05", "beef", "COLTERP"): _counts(38, 48),
        }
        issues = _low_conception_issues(
            "sire",
            year,
            {},
            [("COLTER-P", "COLTERP"), ("COLTERP", "COLTERP")],
        )
        self.assertEqual(
            [(row["farm"], row["label"], row["value"], row["baseline"]) for row in issues],
            [("Sire", "COLTERP", 38, 206)],
        )

    def test_a_technician_stays_on_the_farm_with_the_most_services(self):
        year = {
            ("ALH", "cows", "2026-06", "Ann"): _counts(10, 30),
            ("BNK", "cows", "2026-06", "Ann"): _counts(20, 60),
        }
        issues = _low_conception_issues("technician", year, {}, [])
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["farm"], "BNK")
        self.assertEqual(issues[0]["metric"], "technician_conception")
        self.assertEqual(issues[0]["label"], "Ann")
        self.assertEqual(issues[0]["baseline"], 120)

    def test_a_farm_limit_still_shows_the_sire_issue(self):
        user = SimpleNamespace(visible_farms="BNK")
        kept = filter_issues_for_user(
            user,
            [
                {"farm": "Sire", "metric": "sire_conception", "label": "VOGUE"},
                {"farm": "ALH", "metric": "farm_conception", "label": "Conception rate"},
                {"farm": "BNK", "metric": "technician_conception", "label": "Ann"},
            ],
        )
        self.assertEqual(
            [(row["farm"], row["label"]) for row in kept],
            [("Sire", "VOGUE"), ("BNK", "Ann")],
        )


class SireArchiveTests(unittest.TestCase):
    def test_farm_sire_notes_collapse_to_one_sire(self):
        notes, rewrite = _notes_from_stored(
            [
                {"key": "Sire|sire_conception|COLTERP", "since": "2026-11-10"},
                {"key": "ALH|sire_conception|COLTERP", "since": "2026-12-01"},
                {"key": "BNK|sire_conception|ROSS", "since": "2026-12-02"},
                {"key": "ALH|farm_conception|Conception rate", "since": "2026-12-01"},
                {"key": "COF|technician_conception|Vet", "since": "2026-12-01"},
                {"key": "Farms|21_day_rates|21-day rates", "since": "2026-12-03"},
                {"key": "ALH|pregnancy_rate|Pregnancy rate", "since": "2026-12-01"},
            ],
            TODAY,
        )
        self.assertTrue(rewrite)
        self.assertEqual(
            notes,
            [
                {"key": "Sire|sire_conception|COLTERP", "since": "2026-12-01"},
                {"key": "Sire|sire_conception|ROSS", "since": "2026-12-02"},
                {"key": "ALH|farm_conception|Conception rate", "since": "2026-12-01"},
                {"key": "COF|technician_conception|Vet", "since": "2026-12-01"},
                {"key": "Farms|21_day_rates|21-day rates", "since": "2026-12-03"},
                {"key": "ALH|pregnancy_rate|Pregnancy rate", "since": "2026-12-01"},
            ],
        )

    def test_archiving_a_farm_sire_joins_the_existing_sire_note(self):
        updated = apply_archive(
            [{"key": "Sire|sire_conception|VOGUE", "since": "2026-12-01"}],
            today=TODAY,
            key="ALH|sire_conception|VOGUE",
            archived=True,
        )
        self.assertEqual(updated, [{"key": "Sire|sire_conception|VOGUE", "since": "2026-12-01"}])

    def test_a_new_farm_sire_is_stored_as_sire(self):
        updated = apply_archive(
            [],
            today=TODAY,
            key="BNK|sire_conception|ROSS",
            archived=True,
        )
        self.assertEqual(updated, [{"key": "Sire|sire_conception|ROSS", "since": "2026-12-04"}])

    def test_restoring_the_farm_name_restores_the_sire(self):
        updated = apply_archive(
            [{"key": "Sire|sire_conception|VOGUE", "since": "2026-12-01"}],
            today=TODAY,
            key="ALH|sire_conception|VOGUE",
            archived=False,
        )
        self.assertEqual(updated, [])

    def test_saved_list_shows_each_bull_once(self):
        shown = present_sire_issues(
            [
                {"farm": "ALH", "metric": "sire_conception", "label": "VOGUE", "value": 34, "baseline": 439},
                {"farm": "Sire", "metric": "sire_conception", "label": "VOGUE", "value": 1},
                {"farm": "ALH", "metric": "farm_conception", "label": "Conception rate", "value": 28},
                {"farm": "BNK", "metric": "sire_conception", "label": "ROSS", "value": 28, "baseline": 715},
            ]
        )
        self.assertEqual(
            [(row["farm"], row["label"], row.get("baseline")) for row in shown],
            [("Sire", "VOGUE", 439), ("ALH", "Conception rate", None), ("Sire", "ROSS", 715)],
        )


if __name__ == "__main__":
    unittest.main()
