"""Calf growth, 100-day weights, and youngstock DLWG tiles."""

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

    def _birth(self, db, cow_id: str, born_days_ago: int, *, category: str = "Dairy") -> None:
        db.add(
            HerdBirth(
                cow_id=cow_id,
                farm="ALH",
                bdat=self.today - dt.timedelta(days=born_days_ago),
                cbrd=1 if category == "Dairy" else 200,
                gndr="F" if category == "Dairy" else "M",
                category=category,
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

    def test_calf_growth_uses_weights_inside_each_window(self):
        with get_session() as db:
            # 40 kg to 60 kg across 15 days is 1.33, not the mean of the segments.
            self._measure(db, cow_id="span", days_ago=5, kg="60", born_days_ago=45)
            self._measure(db, cow_id="span", days_ago=15, kg="50", born_days_ago=45)
            self._measure(db, cow_id="span", days_ago=20, kg="40", born_days_ago=45)
            # Two animals average to 0.75 in the recent window.
            self._measure(db, cow_id="fast", days_ago=4, kg="50", born_days_ago=50)
            self._measure(db, cow_id="fast", days_ago=14, kg="40", born_days_ago=50)
            self._measure(db, cow_id="slow", days_ago=6, kg="45", born_days_ago=50)
            self._measure(db, cow_id="slow", days_ago=16, kg="40", born_days_ago=50)
            # Earlier window stays a daily rate. 0.9 is not divided by 3.
            self._measure(db, cow_id="prior", days_ago=40, kg="49", born_days_ago=80)
            self._measure(db, cow_id="prior", days_ago=50, kg="40", born_days_ago=80)
            # One weight in each window is left out, and so is a single weight.
            self._measure(db, cow_id="cross", days_ago=10, kg="80", born_days_ago=60)
            self._measure(db, cow_id="cross", days_ago=45, kg="40", born_days_ago=60)
            self._measure(db, cow_id="once", days_ago=3, kg="70", born_days_ago=40)
            self._measure(db, cow_id="blank", days_ago=3, kg="heavy", born_days_ago=40)
            self._measure(db, cow_id="blank", days_ago=12, kg="40", born_days_ago=40)
            # The kilograms are the number in the remark. BRTHW is not a weight.
            self._measure(db, cow_id="remark", days_ago=2, kg="95.5 kg", born_days_ago=48)
            self._measure(db, cow_id="remark", days_ago=12, kg="85.5", born_days_ago=48)
            self._measure(
                db, cow_id="remark", days_ago=30, kg="10", born_days_ago=48, event="BRTHW"
            )
            # Beef, cows, and a herd-file beef calf stay off the dairy tile.
            self._measure(db, cow_id="beef", days_ago=2, kg="90", born_days_ago=40, cbrd=200, gndr="M")
            self._measure(db, cow_id="beef", days_ago=12, kg="40", born_days_ago=40, cbrd=200, gndr="M")
            self._measure(db, cow_id="cow", days_ago=2, kg="90", born_days_ago=40, lact=2)
            self._measure(db, cow_id="cow", days_ago=12, kg="40", born_days_ago=40, lact=2)
            self._measure(db, cow_id="file-beef", days_ago=2, kg="90", born_days_ago=40)
            self._measure(db, cow_id="file-beef", days_ago=12, kg="40", born_days_ago=40)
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
            # A 6-month gain does not join the calf average.
            self._measure(db, cow_id="ys", days_ago=5, kg="300", born_days_ago=188, gndr="M", cbrd=200)
            self._measure(db, cow_id="ys", days_ago=35, kg="180", born_days_ago=188, gndr="M", cbrd=200)

        calves = self._summary()["calves"]
        # span 1.33, fast 1.0, slow 0.5, remark 1.0. Mean 0.958 → 0.96.
        self.assertEqual(calves["growth"], 0.96)
        self.assertEqual(calves["growth_avg_30d_120"], 0.9)
        self.assertNotEqual(calves["growth_avg_30d_120"], round(0.9 / 3, 2))
        self.assertIn("90 days before", calves["growth_avg_30d_120_title"])
        self.assertNotIn("÷ 3", calves["growth_avg_30d_120_title"])

    def test_growth_colour_follows_a_lower_rate_being_worse(self):
        def pair(cow_id: str, recent_kg: str, prior_kg: str) -> None:
            self._measure(db, cow_id=cow_id, days_ago=5, kg=recent_kg, born_days_ago=50)
            self._measure(db, cow_id=cow_id, days_ago=15, kg="40", born_days_ago=50)
            self._measure(db, cow_id=cow_id, days_ago=40, kg=prior_kg, born_days_ago=80)
            self._measure(db, cow_id=cow_id, days_ago=50, kg="40", born_days_ago=80)

        with get_session() as db:
            pair("flat", "40", "40")
        self.assertEqual(self._summary()["calves"]["growth_status"], "green")

        with get_session() as db:
            db.query(CowEvent).delete()
            pair("up", "45", "40")
        calves = self._summary()["calves"]
        self.assertEqual(calves["growth"], 0.5)
        self.assertEqual(calves["growth_avg_30d_120"], 0.0)
        self.assertEqual(calves["growth_status"], "green")

        with get_session() as db:
            db.query(CowEvent).delete()
            pair("close", "49", "50")
        self.assertEqual(self._summary()["calves"]["growth_status"], "yellow")

        with get_session() as db:
            db.query(CowEvent).delete()
            pair("down", "48", "50")
            summary_db = db
            issues = health_issues(summary_db)
        calves = self._summary()["calves"]
        self.assertEqual(calves["growth"], 0.8)
        self.assertEqual(calves["growth_avg_30d_120"], 1.0)
        self.assertEqual(calves["growth_status"], "red")
        self.assertFalse(
            any(issue["metric"] in {"growth", "unweighed", "dlwg_6", "dlwg_11", "under_390"} for issue in issues)
        )

    def test_unweighed_counts_dairy_calves_reaching_100_days(self):
        with get_session() as db:
            self._birth(db, "plain", 100)
            self._birth(db, "weighed", 100)
            self._measure(db, cow_id="weighed", days_ago=10, kg="80", born_days_ago=100)
            self._birth(db, "edge-in", 100)
            self._measure(db, cow_id="edge-in", days_ago=30, kg="70", born_days_ago=100)
            self._birth(db, "edge-out", 100)
            self._measure(db, cow_id="edge-out", days_ago=31, kg="70", born_days_ago=100)
            self._birth(db, "beef", 100, category="Beef")
            self._birth(db, "dead", 100)
            db.add(
                CowEvent(
                    cow_id="dead",
                    event="DIED",
                    event_date=self.today - dt.timedelta(days=1),
                    bdat=self.today - dt.timedelta(days=100),
                    lact=0,
                    farm="ALH",
                )
            )
            self._birth(db, "file-beef", 100)
            db.add(
                HerdInventory(
                    farm="ALH",
                    cow_id="file-beef",
                    category="Beef",
                    gender="Male",
                    lact=0,
                    bdat=self.today - dt.timedelta(days=100),
                )
            )
            self._birth(db, "prior", 160)

        calves = self._summary()["calves"]
        self.assertEqual(calves["unweighed"], 2)
        self.assertEqual(calves["unweighed_avg_30d_120"], 0.3)
        self.assertEqual(calves["unweighed_status"], "red")
        self.assertIn("÷ 3", calves["unweighed_avg_30d_120_title"])
        self.assertNotIn("pen", calves["unweighed_title"].lower())

    def test_a_measure_event_is_enough_to_know_the_birth(self):
        with get_session() as db:
            self._measure(db, cow_id="event-only", days_ago=45, kg="60", born_days_ago=100)
        self.assertEqual(self._summary()["calves"]["unweighed"], 1)

    def test_youngstock_dlwg_and_under_390(self):
        with get_session() as db:
            # Male beef-breed youngstock still count. 180 kg to 210 kg in 30 days is 1.0.
            self._measure(db, cow_id="six", days_ago=5, kg="210", born_days_ago=188, gndr="M", cbrd=200)
            self._measure(db, cow_id="six", days_ago=35, kg="180", born_days_ago=188, gndr="M", cbrd=200)
            # 30 days off 183 still counts. 31 days off does not.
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
            # A calf's weights are not an 11-month or 6-month gain.
            self._measure(db, cow_id="calf", days_ago=2, kg="50", born_days_ago=40)
            self._measure(db, cow_id="calf", days_ago=12, kg="40", born_days_ago=40)

        young = self._summary()["youngstock"]
        # six 1.0 and near 50/113. far is 31 days off 183 and stays out.
        self.assertEqual(young["dlwg_6"], round((1.0 + (50 / 113)) / 2, 2))
        self.assertEqual(young["dlwg_11"], 1.0)
        self.assertIsNone(young["dlwg_11_avg_30d_120"])
        self.assertEqual(young["dlwg_11_status"], "unknown")
        self.assertNotIn("÷ 3", young["dlwg_6_avg_30d_120_title"])
        self.assertEqual(young["under_390"], 1)
        self.assertEqual(young["under_390_avg_30d_120"], 0.3)
        self.assertEqual(young["under_390_status"], "red")
        self.assertNotIn("pen", young["under_390_title"].lower())
        self.assertNotIn("pen", young["dlwg_11_title"].lower())


if __name__ == "__main__":
    unittest.main()
