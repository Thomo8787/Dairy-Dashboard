"""Calf growth, 84-day weights, and youngstock DLWG tiles."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="health-weights-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.database import CowEvent, HerdBirth, HerdInventory, get_session, init_db  # noqa: E402
from services.events_common import build_home_herd_summary, health_issues  # noqa: E402


class WeightTileTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            db.query(HerdInventory).delete()

    def _measure(
        self,
        db,
        *,
        cow_id: str,
        days_ago: int,
        kg: str,
        born_days_ago: int,
        lact: int = 0,
        cbrd: int | None = 1,
        gndr: str = "F",
        farm: str = "ALH",
        event: str = "MEASURE",
    ) -> None:
        db.add(
            CowEvent(
                cow_id=cow_id,
                event=event,
                event_date=self.today - dt.timedelta(days=days_ago),
                bdat=self.today - dt.timedelta(days=born_days_ago),
                lact=lact,
                farm=farm,
                remark=kg,
                cbrd=cbrd,
                gndr=gndr,
            )
        )

    def _birth(
        self,
        db,
        cow_id: str,
        born_days_ago: int,
        *,
        category: str = "Dairy",
        birth_weight_kg: float | None = None,
    ) -> None:
        db.add(
            HerdBirth(
                cow_id=cow_id,
                farm="ALH",
                bdat=self.today - dt.timedelta(days=born_days_ago),
                cbrd=1 if category == "Dairy" else 200,
                gndr="F" if category == "Dairy" else "M",
                category=category,
                birth_weight_kg=birth_weight_kg,
            )
        )

    def _summary(self):
        with get_session() as db:
            return build_home_herd_summary(db)

    def test_empty_tiles_are_zero_counts_and_unknown_gains(self):
        summary = self._summary()
        calves = summary["calves"]
        young = summary["youngstock"]
        self.assertIsNone(calves["growth"])
        self.assertIsNone(calves["growth_avg_30d_120"])
        self.assertEqual(calves["growth_status"], "unknown")
        self.assertEqual(calves["unweighed"], 0)
        self.assertEqual(calves["unweighed_avg_30d_120"], 0.0)
        self.assertEqual(calves["unweighed_status"], "green")
        self.assertIsNone(young["dlwg_6"])
        self.assertIsNone(young["dlwg_11"])
        self.assertEqual(young["under_390"], 0)
        self.assertEqual(young["under_390_status"], "green")
        self.assertFalse(any("pen" in key for key in calves))
        self.assertFalse(any("pen" in key for key in young))

    def test_calf_growth_uses_birth_weight_and_the_latest_weight_by_110_days(self):
        with get_session() as db:
            # 40 kg at birth to 70 kg at 40 days is 0.75. Earlier measures, and a
            # same-day 90 kg row, are not the end weight.
            self._birth(db, "multi", 45, birth_weight_kg=40)
            self._measure(db, cow_id="multi", days_ago=5, kg="90", born_days_ago=45)
            self._measure(db, cow_id="multi", days_ago=5, kg="70", born_days_ago=45)
            self._measure(db, cow_id="multi", days_ago=15, kg="55", born_days_ago=45)
            self._measure(db, cow_id="multi", days_ago=20, kg="48", born_days_ago=45)
            # One MEASURE is enough. A later birth row replaces an earlier weight.
            self._birth(db, "single", 50, birth_weight_kg=99)
            self._birth(db, "single", 50, birth_weight_kg=40)
            self._measure(db, cow_id="single", days_ago=10, kg="80", born_days_ago=50)
            # Day 110 counts. Day 111 does not, even when it is more recent.
            # The day-100 weight is earlier, so this calf is not also in the prior window.
            self._birth(db, "age110", 140, birth_weight_kg=40)
            self._measure(db, cow_id="age110", days_ago=30, kg="95", born_days_ago=140)
            self._measure(db, cow_id="age110", days_ago=29, kg="200", born_days_ago=140)
            self._measure(db, cow_id="age110", days_ago=40, kg="80", born_days_ago=140)
            # The kilograms are the number in the remark. A BRTHW event is not the birth weight.
            self._birth(db, "remark", 42, birth_weight_kg=40)
            self._measure(db, cow_id="remark", days_ago=2, kg="80 kg", born_days_ago=42)
            self._measure(db, cow_id="remark", days_ago=12, kg="70", born_days_ago=42)
            self._measure(db, cow_id="remark", days_ago=42, kg="12", born_days_ago=42, event="BRTHW")
            # Days run from the birth-file date, not a different date on the measure.
            self._birth(db, "dated", 30, birth_weight_kg=40)
            self._measure(db, cow_id="dated", days_ago=10, kg="50", born_days_ago=10)
            # Latest weight by 110 days is in the recent window. The earlier weight stays out.
            self._birth(db, "latest", 50, birth_weight_kg=40)
            self._measure(db, cow_id="latest", days_ago=10, kg="70", born_days_ago=50)
            self._measure(db, cow_id="latest", days_ago=40, kg="100", born_days_ago=50)
            # Prior window. Day 31 is the newest day of that window. 0.5 uses the later of two.
            self._birth(db, "prior-edge", 61, birth_weight_kg=40)
            self._measure(db, cow_id="prior-edge", days_ago=31, kg="70", born_days_ago=61)
            self._birth(db, "prior-two", 100, birth_weight_kg=40)
            self._measure(db, cow_id="prior-two", days_ago=50, kg="65", born_days_ago=100)
            self._measure(db, cow_id="prior-two", days_ago=80, kg="48", born_days_ago=100)
            # A recent weight past 110 days leaves the earlier eligible weight in the prior window.
            self._birth(db, "too-old", 150, birth_weight_kg=40)
            self._measure(db, cow_id="too-old", days_ago=15, kg="200", born_days_ago=150)
            self._measure(db, cow_id="too-old", days_ago=100, kg="115", born_days_ago=150)
            self._measure(db, cow_id="too-old", days_ago=120, kg="55", born_days_ago=150)
            # Two measures without a birth weight do not count, and neither does a missing later weight.
            self._measure(db, cow_id="no-birth", days_ago=5, kg="90", born_days_ago=40)
            self._measure(db, cow_id="no-birth", days_ago=15, kg="40", born_days_ago=40)
            self._birth(db, "no-later", 30, birth_weight_kg=40)
            self._birth(db, "past-only", 130, birth_weight_kg=40)
            self._measure(db, cow_id="past-only", days_ago=19, kg="90", born_days_ago=130)
            self._birth(db, "outside", 200, birth_weight_kg=40)
            self._measure(db, cow_id="outside", days_ago=150, kg="90", born_days_ago=200)
            self._birth(db, "zero", 30, birth_weight_kg=0)
            self._measure(db, cow_id="zero", days_ago=5, kg="80", born_days_ago=30)
            self._birth(db, "negative", 30, birth_weight_kg=-4)
            self._measure(db, cow_id="negative", days_ago=5, kg="80", born_days_ago=30)
            self._birth(db, "blank", 30, birth_weight_kg=40)
            self._measure(db, cow_id="blank", days_ago=3, kg="heavy", born_days_ago=30)
            self._birth(db, "birth-day", 15, birth_weight_kg=40)
            self._measure(db, cow_id="birth-day", days_ago=15, kg="45", born_days_ago=15)
            # Beef, cows, a herd-file beef calf, and a heifer past 110 days stay off.
            self._birth(db, "beef", 40, category="Beef", birth_weight_kg=40)
            self._measure(db, cow_id="beef", days_ago=10, kg="90", born_days_ago=40, cbrd=200, gndr="M")
            self._birth(db, "cow", 40, birth_weight_kg=40)
            self._measure(db, cow_id="cow", days_ago=10, kg="90", born_days_ago=40, lact=2)
            self._birth(db, "file-beef", 40, birth_weight_kg=40)
            self._measure(db, cow_id="file-beef", days_ago=10, kg="90", born_days_ago=40)
            db.add(
                HerdInventory(
                    farm="ALH",
                    cow_id="file-beef",
                    category="Beef",
                    gender="Male",
                    lact=0,
                    bdat=self.today - dt.timedelta(days=40),
                )
            )
            self._birth(db, "dairy-ys", 200, birth_weight_kg=40)
            self._measure(db, cow_id="dairy-ys", days_ago=20, kg="250", born_days_ago=200)
            self._birth(db, "ys", 188, category="Beef", birth_weight_kg=40)
            self._measure(db, cow_id="ys", days_ago=5, kg="300", born_days_ago=188, gndr="M", cbrd=200)
            self._measure(db, cow_id="ys", days_ago=35, kg="180", born_days_ago=188, gndr="M", cbrd=200)

        calves = self._summary()["calves"]
        # Recent: 0.75, 1.0, 0.5, 1.0, 0.5, 0.75. Prior: 1.0, 0.5, 1.5.
        self.assertEqual(calves["growth"], 0.75)
        self.assertEqual(calves["growth_avg_30d_120"], 1.0)
        self.assertNotEqual(calves["growth_avg_30d_120"], round(1.0 / 3, 2))
        self.assertIn("birth", calves["growth_title"].lower())
        self.assertIn("110", calves["growth_title"])
        self.assertIn("90 days before", calves["growth_avg_30d_120_title"])
        self.assertIn("110", calves["growth_avg_30d_120_title"])
        self.assertNotIn("÷ 3", calves["growth_avg_30d_120_title"])
        self.assertNotIn("two weights", calves["growth_title"].lower())

    def test_growth_window_stays_blank_without_a_later_weight(self):
        with get_session() as db:
            self._birth(db, "prior-only", 80, birth_weight_kg=40)
            self._measure(db, cow_id="prior-only", days_ago=40, kg="60", born_days_ago=80)
        calves = self._summary()["calves"]
        self.assertIsNone(calves["growth"])
        self.assertEqual(calves["growth_avg_30d_120"], 0.5)
        self.assertEqual(calves["growth_status"], "unknown")

        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            self._birth(db, "recent-only", 30, birth_weight_kg=40)
            self._measure(db, cow_id="recent-only", days_ago=10, kg="50", born_days_ago=30)
        calves = self._summary()["calves"]
        self.assertEqual(calves["growth"], 0.5)
        self.assertIsNone(calves["growth_avg_30d_120"])
        self.assertEqual(calves["growth_status"], "unknown")

    def test_growth_colour_follows_a_lower_rate_being_worse(self):
        def pair(stem: str, recent_kg: str, prior_kg: str) -> None:
            self._birth(db, stem + "r", 50, birth_weight_kg=40)
            self._measure(db, cow_id=stem + "r", days_ago=10, kg=recent_kg, born_days_ago=50)
            self._birth(db, stem + "p", 80, birth_weight_kg=40)
            self._measure(db, cow_id=stem + "p", days_ago=40, kg=prior_kg, born_days_ago=80)

        with get_session() as db:
            pair("flat", "40", "40")
        self.assertEqual(self._summary()["calves"]["growth_status"], "green")

        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            pair("up", "60", "40")
        calves = self._summary()["calves"]
        self.assertEqual(calves["growth"], 0.5)
        self.assertEqual(calves["growth_avg_30d_120"], 0.0)
        self.assertEqual(calves["growth_status"], "green")

        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            pair("close", "76", "80")
        self.assertEqual(self._summary()["calves"]["growth_status"], "yellow")

        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            pair("down", "72", "80")
            summary_db = db
            issues = health_issues(summary_db)
        calves = self._summary()["calves"]
        self.assertEqual(calves["growth"], 0.8)
        self.assertEqual(calves["growth_avg_30d_120"], 1.0)
        self.assertEqual(calves["growth_status"], "red")
        self.assertFalse(
            any(issue["metric"] in {"growth", "unweighed", "dlwg_6", "dlwg_11", "under_390"} for issue in issues)
        )

    def test_unweighed_counts_dairy_calves_reaching_84_days(self):
        with get_session() as db:
            self._birth(db, "plain", 84)
            self._birth(db, "weighed", 84)
            self._measure(db, cow_id="weighed", days_ago=10, kg="80", born_days_ago=84)
            self._birth(db, "edge-in", 84)
            self._measure(db, cow_id="edge-in", days_ago=30, kg="70", born_days_ago=84)
            self._birth(db, "edge-out", 84)
            self._measure(db, cow_id="edge-out", days_ago=31, kg="70", born_days_ago=84)
            self._birth(db, "beef", 84, category="Beef")
            self._birth(db, "dead", 84)
            db.add(
                CowEvent(
                    cow_id="dead",
                    event="DIED",
                    event_date=self.today - dt.timedelta(days=1),
                    bdat=self.today - dt.timedelta(days=84),
                    lact=0,
                    farm="ALH",
                )
            )
            self._birth(db, "file-beef", 84)
            db.add(
                HerdInventory(
                    farm="ALH",
                    cow_id="file-beef",
                    category="Beef",
                    gender="Male",
                    lact=0,
                    pen="12",
                    bdat=self.today - dt.timedelta(days=84),
                )
            )
            self._birth(db, "prior", 144)

        calves = self._summary()["calves"]
        self.assertEqual(calves["unweighed"], 2)
        self.assertEqual(calves["unweighed_avg_30d_120"], 0.3)
        self.assertEqual(calves["unweighed_status"], "red")
        self.assertIn("84 days", calves["unweighed_title"])
        self.assertIn("÷ 3", calves["unweighed_avg_30d_120_title"])
        self.assertNotIn("pen", calves["unweighed_title"].lower())

    def test_a_measure_event_is_enough_to_know_the_birth(self):
        with get_session() as db:
            self._measure(db, cow_id="event-only", days_ago=45, kg="60", born_days_ago=84)
        self.assertEqual(self._summary()["calves"]["unweighed"], 1)

    def test_youngstock_dlwg_and_under_390(self):
        with get_session() as db:
            # Male beef-breed youngstock still count. No birth weight, so the
            # earlier weighing is the start. 180 kg to 210 kg in 30 days is 1.0.
            self._measure(db, cow_id="six", days_ago=5, kg="210", born_days_ago=188, gndr="M", cbrd=200)
            self._measure(db, cow_id="six", days_ago=35, kg="180", born_days_ago=188, gndr="M", cbrd=200)
            # Age 213 and age 214 are both inside 150-250. The old nearest-183
            # rule left age 214 out because it was 31 days away.
            self._measure(db, cow_id="near", days_ago=4, kg="200", born_days_ago=217)
            self._measure(db, cow_id="near", days_ago=117, kg="150", born_days_ago=217)
            self._measure(db, cow_id="far", days_ago=4, kg="200", born_days_ago=218)
            self._measure(db, cow_id="far", days_ago=118, kg="150", born_days_ago=218)
            # 11 months: 350 to 380 is 1.0 and under 390. Exactly 390 does not count.
            self._measure(db, cow_id="light", days_ago=6, kg="380", born_days_ago=341)
            self._measure(db, cow_id="light", days_ago=36, kg="350", born_days_ago=341)
            self._measure(db, cow_id="ready", days_ago=7, kg="390", born_days_ago=342)
            self._measure(db, cow_id="older-light", days_ago=70, kg="300", born_days_ago=405)
            self._measure(db, cow_id="too-far", days_ago=3, kg="200", born_days_ago=378)
            self._measure(db, cow_id="cow", days_ago=3, kg="200", born_days_ago=338, lact=1)
            # A calf's weights are not an 11-month or 5-8 month gain.
            self._measure(db, cow_id="calf", days_ago=2, kg="50", born_days_ago=40)
            self._measure(db, cow_id="calf", days_ago=12, kg="40", born_days_ago=40)

        young = self._summary()["youngstock"]
        # six 1.0, near 50/113, far 50/114.
        self.assertEqual(young["dlwg_6"], round((1.0 + (50 / 113) + (50 / 114)) / 3, 2))
        self.assertIn("150", young["dlwg_6_title"])
        self.assertIn("250", young["dlwg_6_title"])
        self.assertNotIn("183", young["dlwg_6_title"])
        self.assertEqual(young["dlwg_11"], 1.0)
        self.assertIsNone(young["dlwg_11_avg_30d_120"])
        self.assertEqual(young["dlwg_11_status"], "unknown")
        self.assertNotIn("÷ 3", young["dlwg_6_avg_30d_120_title"])
        self.assertEqual(young["under_390"], 1)
        self.assertEqual(young["under_390_avg_30d_120"], 0.3)
        self.assertEqual(young["under_390_status"], "red")
        self.assertNotIn("pen", young["under_390_title"].lower())
        self.assertNotIn("pen", young["dlwg_11_title"].lower())

    def test_five_to_eight_month_uses_birth_weight_or_the_earliest_weighing(self):
        with get_session() as db:
            # Birth-file date, not the date written on the measure. 40 to 220 kg
            # over 180 days is 1.0. A measure dated as if it were birth day stays in.
            self._birth(db, "dated", 190, birth_weight_kg=40)
            self._measure(db, cow_id="dated", days_ago=10, kg="220", born_days_ago=10)
            # Later birth row wins. Same-day 220 wins over 100. The age-170 weight is not the end.
            self._birth(db, "birth-multi", 190, birth_weight_kg=99)
            self._birth(db, "birth-multi", 190, birth_weight_kg=40)
            self._measure(db, cow_id="birth-multi", days_ago=20, kg="50", born_days_ago=190)
            self._measure(db, cow_id="birth-multi", days_ago=10, kg="100", born_days_ago=190)
            self._measure(db, cow_id="birth-multi", days_ago=10, kg="220", born_days_ago=190)
            # Day 150 counts. Day 149 on this animal is not the end, and birth weight is the start.
            self._birth(db, "edge150", 180, birth_weight_kg=40)
            self._measure(db, cow_id="edge150", days_ago=31, kg="50", born_days_ago=180)
            self._measure(db, cow_id="edge150", days_ago=30, kg="115", born_days_ago=180)
            # No birth weight. Earliest weighing (60 kg), not the later 200 kg, is the start.
            self._measure(db, cow_id="earliest", days_ago=80, kg="60", born_days_ago=200)
            self._measure(db, cow_id="earliest", days_ago=40, kg="200", born_days_ago=200)
            self._measure(db, cow_id="earliest", days_ago=20, kg="150", born_days_ago=200)
            # Beef youngstock still count. The kilograms are the number in the remark.
            self._birth(db, "beef", 200, category="Beef", birth_weight_kg=40)
            self._measure(
                db, cow_id="beef", days_ago=15, kg="225 kg", born_days_ago=200, gndr="M", cbrd=200
            )
            # Day 250 counts. A later weight at day 255 does not replace it.
            self._birth(db, "edge250", 260, birth_weight_kg=40)
            self._measure(db, cow_id="edge250", days_ago=10, kg="540", born_days_ago=260)
            self._measure(db, cow_id="edge250", days_ago=5, kg="900", born_days_ago=260)
            # Prior window. 40 to 130 kg over 180 days is 0.5.
            self._birth(db, "prior-birth", 220, birth_weight_kg=40)
            self._measure(db, cow_id="prior-birth", days_ago=40, kg="130", born_days_ago=220)
            # A recent weight past day 250 leaves the in-band weight in the prior window.
            self._birth(db, "stayed-prior", 300, birth_weight_kg=40)
            self._measure(db, cow_id="stayed-prior", days_ago=80, kg="150", born_days_ago=300)
            self._measure(db, cow_id="stayed-prior", days_ago=10, kg="900", born_days_ago=300)
            # Zero and negative birth weights are not stored, so the earlier weighing is the start.
            self._birth(db, "zero", 250, birth_weight_kg=0)
            self._measure(db, cow_id="zero", days_ago=120, kg="40", born_days_ago=250)
            self._measure(db, cow_id="zero", days_ago=60, kg="160", born_days_ago=250)
            self._birth(db, "negative", 240, birth_weight_kg=-4)
            self._measure(db, cow_id="negative", days_ago=100, kg="50", born_days_ago=240)
            self._measure(db, cow_id="negative", days_ago=70, kg="110", born_days_ago=240)
            # Day 149, day 251, one weight with no start, a cow, and a weight older than 120 days stay out.
            self._birth(db, "day149", 189, birth_weight_kg=40)
            self._measure(db, cow_id="day149", days_ago=40, kg="10000", born_days_ago=189)
            self._birth(db, "day251", 291, birth_weight_kg=40)
            self._measure(db, cow_id="day251", days_ago=40, kg="10000", born_days_ago=291)
            self._measure(db, cow_id="single", days_ago=40, kg="10000", born_days_ago=200)
            self._birth(db, "cow", 200, birth_weight_kg=40)
            self._measure(db, cow_id="cow", days_ago=10, kg="10000", born_days_ago=200, lact=1)
            self._birth(db, "outside", 400, birth_weight_kg=40)
            self._measure(db, cow_id="outside", days_ago=150, kg="10000", born_days_ago=400)
            self._birth(db, "no-band", 30, birth_weight_kg=40)
            self._birth(db, "blank", 180, birth_weight_kg=40)
            self._measure(db, cow_id="blank", days_ago=10, kg="heavy", born_days_ago=180)

        young = self._summary()["youngstock"]
        # Recent: dated 1.0, birth-multi 1.0, edge150 0.5, earliest 1.5, beef 1.0, edge250 2.0.
        self.assertEqual(young["dlwg_6"], round((1.0 + 1.0 + 0.5 + 1.5 + 1.0 + 2.0) / 6, 2))
        # Prior: prior-birth 0.5, stayed-prior 0.5, zero 2.0, negative 2.0.
        self.assertEqual(young["dlwg_6_avg_30d_120"], round((0.5 + 0.5 + 2.0 + 2.0) / 4, 2))
        self.assertNotEqual(young["dlwg_6_avg_30d_120"], round(1.25 / 3, 2))
        self.assertEqual(young["dlwg_6_status"], "yellow")
        self.assertIn("birth", young["dlwg_6_title"].lower())
        self.assertIn("earliest", young["dlwg_6_title"].lower())
        self.assertIn("150", young["dlwg_6_title"])
        self.assertIn("250", young["dlwg_6_title"])
        self.assertIn("90 days before", young["dlwg_6_avg_30d_120_title"])
        self.assertNotIn("183", young["dlwg_6_title"])
        self.assertNotIn("÷ 3", young["dlwg_6_avg_30d_120_title"])
        self.assertNotIn("pen", young["dlwg_6_title"].lower())
        self.assertIsNone(young["dlwg_11"])
        self.assertEqual(young["under_390"], 0)
        self.assertIsNone(self._summary()["calves"]["growth"])

    def test_five_to_eight_month_window_stays_blank_when_no_calf_qualifies(self):
        with get_session() as db:
            self._birth(db, "prior-only", 220, birth_weight_kg=40)
            self._measure(db, cow_id="prior-only", days_ago=40, kg="220", born_days_ago=220)
        young = self._summary()["youngstock"]
        self.assertIsNone(young["dlwg_6"])
        self.assertEqual(young["dlwg_6_avg_30d_120"], 1.0)
        self.assertEqual(young["dlwg_6_status"], "unknown")

        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            self._birth(db, "recent-only", 190, birth_weight_kg=40)
            self._measure(db, cow_id="recent-only", days_ago=10, kg="220", born_days_ago=190)
        young = self._summary()["youngstock"]
        self.assertEqual(young["dlwg_6"], 1.0)
        self.assertIsNone(young["dlwg_6_avg_30d_120"])
        self.assertEqual(young["dlwg_6_status"], "unknown")


class UnweighedPenIssueTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            db.query(HerdInventory).delete()

    def _calf(
        self,
        cow_id: str,
        pen: str,
        born_days_ago: int,
        *,
        lact: int = 0,
        farm: str = "ALH",
        category: str = "Dairy",
        gender: str = "Female",
        sbrd: str | None = None,
    ) -> None:
        with get_session() as db:
            db.add(
                HerdInventory(
                    farm=farm,
                    cow_id=cow_id,
                    lact=lact,
                    pen=pen,
                    bdat=self.today - dt.timedelta(days=born_days_ago),
                    category=category,
                    gender=gender,
                    sbrd=sbrd,
                )
            )

    def _weigh(self, cow_id: str, days_ago: int, *, farm: str = "ALH") -> None:
        with get_session() as db:
            db.add(
                CowEvent(
                    cow_id=cow_id,
                    event="MEASURE",
                    event_date=self.today - dt.timedelta(days=days_ago),
                    remark="80",
                    lact=0,
                    farm=farm,
                )
            )

    def _issues(self):
        with get_session() as db:
            return health_issues(db, self.today)

    def test_a_pen_raises_when_every_dairy_heifer_is_over_84_days_with_no_later_weight(self):
        self._calf("old", "100", 90)
        self._calf("older", "100", 120)
        self._calf("birth-only", "100", 100)
        self._weigh("birth-only", 100)
        self._calf("bull", "100", 30, gender="Male")
        self._weigh("bull", 1)
        self._calf("beef", "100", 20, category="Beef", gender="Female")
        self._calf("young", "101", 90)
        self._calf("still-84", "101", 84)
        self._calf("weighed", "102", 100)
        self._weigh("weighed", 10)
        self._calf("cow", "137", 400, lact=1)
        self._calf("alone", "137", 200)
        self._calf("outside-low", "99", 200)
        self._calf("outside-high", "138", 200)
        self._calf("bulls-only", "110", 200, gender="Male")

        issues = [issue for issue in self._issues() if issue["metric"] == "unweighed_pen"]
        self.assertEqual([issue["label"] for issue in issues], ["Pen 100", "Pen 137"])
        self.assertEqual(issues[0]["farm"], "ALH")
        self.assertEqual(issues[0]["value"], 3)
        self.assertEqual(
            issues[0]["comment"],
            "Every calf in pen 100 is over 84 days and has no weight after its birth weight.",
        )
        self.assertEqual(
            issues[1]["comment"],
            "Every calf in pen 137 is over 84 days and has no weight after its birth weight.",
        )

    def test_pen_57_raises_only_when_more_than_five_calves_miss_the_last_30_days(self):
        for index in range(5):
            self._calf(f"stale-{index}", "57", 40)
        issues = [issue for issue in self._issues() if issue["metric"] == "pen_57_unweighed"]
        self.assertEqual(issues, [])

        self._calf("sixth", "57", 20)
        self._calf("recent", "57", 50)
        self._weigh("recent", 30)
        self._calf("just-out", "57", 60)
        self._weigh("just-out", 31)
        self._calf("other-pen", "58", 30)

        issues = [issue for issue in self._issues() if issue["metric"] == "pen_57_unweighed"]
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(issue["farm"], "ALH")
        self.assertEqual(issue["label"], "Pen 57")
        self.assertEqual(issue["value"], 7)
        self.assertEqual(
            issue["comment"],
            "More than 5 calves in pen 57 have not had a weight in the previous 30 days.",
        )
        self.assertFalse(any(row["metric"] == "unweighed_pen" for row in self._issues()))

    def test_bnk_unweighed_pens_are_counted_as_alh(self):
        for index in range(6):
            self._calf(f"bnk-101-{index}", "101", 90, farm="BNK")
        for index in range(8):
            self._calf(f"bnk-102-{index}", "102", 100, farm="BNK")
        for index in range(5):
            self._calf(f"bnk-103-{index}", "103", 110, farm="BNK")
        self._calf("alh-101", "101", 95, farm="ALH")

        issues = [issue for issue in self._issues() if issue["metric"] == "unweighed_pen"]
        self.assertEqual(
            [(issue["farm"], issue["label"], issue["value"]) for issue in issues],
            [("ALH", "Pen 101", 7), ("ALH", "Pen 102", 8), ("ALH", "Pen 103", 5)],
        )
        self.assertFalse(any(issue["farm"] == "BNK" for issue in issues))

    def test_bnk_pen_57_calves_are_counted_as_alh(self):
        for index in range(6):
            self._calf(f"bnk-57-{index}", "57", 40, farm="BNK")

        issues = [issue for issue in self._issues() if issue["metric"] == "pen_57_unweighed"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["farm"], "ALH")
        self.assertEqual(issues[0]["value"], 6)


if __name__ == "__main__":
    unittest.main()
