"""Dairy heifer weight chart: ages, closest weights, and stage DLWG."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="weights-report-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.database import CowEvent, HerdBirth, get_session, init_db  # noqa: E402
from services.navigation import NAV_ITEMS  # noqa: E402
from services.weights_report import build_weights_report, weight_window  # noqa: E402


class WeightsReportTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date(2026, 6, 15)
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()

    def _birth(
        self,
        db,
        cow_id: str,
        born: dt.date,
        kg: float | None,
        *,
        cbrd: int | None = 1,
        gndr: str = "F",
        farm: str = "ALH",
    ) -> None:
        db.add(
            HerdBirth(
                cow_id=cow_id,
                farm=farm,
                bdat=born,
                cbrd=cbrd,
                gndr=gndr,
                birth_weight_kg=kg,
            )
        )

    def _measure(
        self,
        db,
        cow_id: str,
        on: dt.date,
        kg: float | None,
        born: dt.date,
        *,
        lact: int | None = 0,
        cbrd: int | None = 1,
        gndr: str = "F",
        farm: str = "ALH",
        event: str = "MEASURE",
        remark: str | None = None,
    ) -> None:
        db.add(
            CowEvent(
                cow_id=cow_id,
                event=event,
                event_date=on,
                bdat=born,
                lact=lact,
                farm=farm,
                remark=remark if remark is not None else (None if kg is None else str(kg)),
                cbrd=cbrd,
                gndr=gndr,
            )
        )

    def _report(self, farms: list[str] | None = None):
        with get_session() as db:
            return build_weights_report(db, farms=farms, today=self.today)

    def _age(self, age_id: str, farms: list[str] | None = None):
        report = self._report(farms)
        return next(row for row in report["ages"] if row["id"] == age_id)

    def test_weights_is_on_the_events_menu(self):
        events = next(item for item in NAV_ITEMS if item["id"] == "events")
        labels = [child["label"] for child in events["children"]]
        self.assertIn("Weights", labels)
        self.assertIn("Urine PH", labels)
        weights = next(child for child in events["children"] if child["id"] == "events_weights")
        self.assertEqual(weights["label"], "Weights")
        self.assertEqual(weights["endpoint"], "events_weights")
        self.assertEqual(weights["permission"], "perm_events")

    def test_window_is_twelve_calendar_months(self):
        self.assertEqual(
            weight_window(dt.date(2026, 6, 15)),
            (dt.date(2025, 6, 15), dt.date(2026, 6, 15)),
        )
        self.assertEqual(
            weight_window(dt.date(2024, 2, 29)),
            (dt.date(2023, 2, 28), dt.date(2024, 2, 29)),
        )

    def test_empty_report_keeps_the_matching_holstein_targets(self):
        report = self._report()
        self.assertEqual(report["mature_weight_kg"], 685)
        self.assertEqual(report["weight_from"], "2025-06-15")
        self.assertEqual(report["weight_to"], "2026-06-15")
        self.assertEqual(
            [row["label"] for row in report["ages"]],
            ["Birth", "3 mo", "8 mo", "9 mo", "12 mo", "14 mo"],
        )
        self.assertEqual(
            [row["id"] for row in report["ages"]],
            ["birth", "3", "8", "9", "12", "14"],
        )
        self.assertEqual(
            [row["target_kg"] for row in report["ages"]],
            [41, 116, None, 274, 343, 377],
        )
        self.assertEqual(
            [row["target_dlwg"] for row in report["ages"]],
            [None, 1.0, None, 0.97, 0.76, 0.56],
        )
        for row in report["ages"]:
            self.assertIsNone(row["herd_kg"])
            self.assertEqual(row["count"], 0)
            self.assertTrue(row["low_count"])
            self.assertIsNone(row["herd_dlwg"])

    def test_birth_average_is_dairy_heifers_born_in_the_window(self):
        start, end = weight_window(self.today)
        with get_session() as db:
            self._birth(db, "a", self.today - dt.timedelta(days=10), 40)
            self._birth(db, "b", self.today - dt.timedelta(days=20), 44)
            self._birth(db, "bull", self.today - dt.timedelta(days=10), 90, gndr="M")
            self._birth(db, "beef", self.today - dt.timedelta(days=10), 90, cbrd=121)
            self._birth(db, "old", start - dt.timedelta(days=1), 90)
            self._birth(db, "today", end, 42)
            self._birth(db, "zero", self.today - dt.timedelta(days=10), 0)
            self._birth(db, "blank", self.today - dt.timedelta(days=10), None)
        row = self._age("birth")
        self.assertEqual(row["count"], 3)
        self.assertEqual(row["herd_kg"], 42.0)
        self.assertTrue(row["low_count"])
        self.assertIsNone(row["herd_dlwg"])

    def test_averages_round_half_up(self):
        born = self.today - dt.timedelta(days=8)
        with get_session() as db:
            self._birth(db, "low", born, 40.2)
            self._birth(db, "high", born, 40.3)
        self.assertEqual(self._age("birth")["herd_kg"], 40.3)

    def test_one_heifer_keeps_the_later_birth_weight(self):
        born = self.today - dt.timedelta(days=5)
        with get_session() as db:
            self._birth(db, "h", born, 30)
            self._birth(db, "h", born, 46)
        row = self._age("birth")
        self.assertEqual(row["count"], 1)
        self.assertEqual(row["herd_kg"], 46.0)

    def test_birth_weight_comes_from_the_birth_file(self):
        born = self.today - dt.timedelta(days=20)
        with get_session() as db:
            self._birth(db, "h", born, 42)
            self._measure(db, "h", born, 80, born)
        self.assertEqual(self._age("birth")["herd_kg"], 42.0)
        self.assertEqual(self._age("birth")["count"], 1)
        self.assertEqual(self._age("3")["count"], 0)

    def test_closest_weight_within_30_days_counts_a_heifer_once(self):
        born = self.today - dt.timedelta(days=200)
        with get_session() as db:
            self._measure(db, "keep", born + dt.timedelta(days=80), 90, born)
            self._measure(db, "keep", born + dt.timedelta(days=91), 130, born)
            self._measure(db, "edge", born + dt.timedelta(days=121), 150, born)
            self._measure(db, "outside", born + dt.timedelta(days=122), 999, born)
            self._measure(db, "tie", born + dt.timedelta(days=81), 70, born)
            self._measure(db, "tie", born + dt.timedelta(days=101), 110, born)
            self._measure(db, "same", born + dt.timedelta(days=91), 111, born)
            self._measure(db, "same", born + dt.timedelta(days=91), 133, born)
            self._measure(db, "cow", born + dt.timedelta(days=91), 500, born, lact=1)
            self._measure(db, "bull", born + dt.timedelta(days=91), 500, born, gndr="M")
            self._measure(db, "beef", born + dt.timedelta(days=91), 500, born, cbrd=105)
            self._measure(db, "fresh", born + dt.timedelta(days=91), 500, born, event="FRESH")
            self._measure(db, "text", born + dt.timedelta(days=91), None, born, remark="182.5 kg")
            self._measure(db, "zero", born + dt.timedelta(days=91), None, born, remark="0")
            self._measure(db, "negative", born + dt.timedelta(days=91), None, born, remark="-40")
            old_born = self.today - dt.timedelta(days=500)
            self._measure(db, "stale", old_born + dt.timedelta(days=91), 500, old_born)
        row = self._age("3")
        self.assertEqual(row["count"], 5)
        self.assertEqual(row["herd_kg"], 141.1)
        self.assertEqual(
            [self._age(age_id)["count"] for age_id in ("birth", "8", "9", "12", "14")],
            [0, 0, 0, 0, 0],
        )

    def test_breed_and_sex_boundaries(self):
        born = self.today - dt.timedelta(days=100)
        on = born + dt.timedelta(days=91)
        with get_session() as db:
            self._measure(db, "under", on, 100, born, cbrd=104)
            self._measure(db, "zero-code", on, 100, born, cbrd=0)
            self._measure(db, "lower", on, 100, born, gndr="f")
            self._measure(db, "beef", on, 400, born, cbrd=105)
            self._measure(db, "missing-breed", on, 400, born, cbrd=None)
            self._measure(db, "blank-sex", on, 400, born, gndr="")
        row = self._age("3")
        self.assertEqual(row["count"], 3)
        self.assertEqual(row["herd_kg"], 100.0)

    def test_eight_months_uses_the_closest_weight_from_day_214_to_259(self):
        born = self.today - dt.timedelta(days=300)
        with get_session() as db:
            self._measure(db, "near", born + dt.timedelta(days=230), 180, born)
            self._measure(db, "near", born + dt.timedelta(days=250), 300, born)
            self._measure(db, "low", born + dt.timedelta(days=214), 170, born)
            self._measure(db, "high", born + dt.timedelta(days=259), 190, born)
            self._measure(db, "before", born + dt.timedelta(days=213), 999, born)
            self._measure(db, "after", born + dt.timedelta(days=260), 999, born)
            self._measure(db, "tie", born + dt.timedelta(days=226), 160, born)
            self._measure(db, "tie", born + dt.timedelta(days=247), 210, born)
        row = self._age("8")
        self.assertEqual(row["count"], 4)
        self.assertEqual(row["herd_kg"], 187.5)
        self.assertNotIn("6", [age["id"] for age in self._report()["ages"]])

    def test_a_shared_edge_weight_can_count_at_eight_and_nine_months(self):
        born = self.today - dt.timedelta(days=300)
        on = born + dt.timedelta(days=244)
        with get_session() as db:
            self._measure(db, "h", on, 210, born)
        self.assertEqual(self._age("8")["herd_kg"], 210.0)
        self.assertEqual(self._age("9")["herd_kg"], 210.0)
        self.assertEqual(self._age("9")["count"], 1)
        self.assertIsNone(self._age("9")["herd_dlwg"])
        self.assertEqual(self._age("9")["dlwg_count"], 0)

    def test_six_month_weight_is_not_an_age(self):
        born = self.today - dt.timedelta(days=250)
        with get_session() as db:
            self._measure(db, "h", born + dt.timedelta(days=183), 185, born)
            self._measure(db, "h2", born + dt.timedelta(days=30), 55, born)
        for row in self._report()["ages"]:
            self.assertEqual(row["count"], 0, row["id"])

    def test_stage_dlwg_uses_heifers_with_both_weights(self):
        both = self.today - dt.timedelta(days=150)
        only_birth = self.today - dt.timedelta(days=40)
        only_weigh = self.today - dt.timedelta(days=160)
        with get_session() as db:
            self._birth(db, "both", both, 40)
            self._measure(db, "both", both + dt.timedelta(days=70), 80, both)
            self._measure(db, "both", both + dt.timedelta(days=100), 140, both)
            self._birth(db, "birth-only", only_birth, 50)
            self._measure(db, "weigh-only", only_weigh + dt.timedelta(days=91), 200, only_weigh)
        birth = self._age("birth")
        three = self._age("3")
        self.assertEqual(birth["count"], 2)
        self.assertEqual(birth["herd_kg"], 45.0)
        self.assertEqual(three["count"], 2)
        self.assertEqual(three["herd_kg"], 170.0)
        self.assertEqual(three["herd_dlwg"], 1.0)
        self.assertEqual(three["dlwg_count"], 1)

    def test_nine_month_gain_comes_from_eight_months(self):
        born = self.today - dt.timedelta(days=320)
        with get_session() as db:
            self._measure(db, "h", born + dt.timedelta(days=91), 100, born)
            self._measure(db, "h", born + dt.timedelta(days=236), 200, born)
            self._measure(db, "h", born + dt.timedelta(days=274), 250, born)
        self.assertEqual(self._age("8")["herd_dlwg"], 0.69)
        self.assertEqual(self._age("8")["dlwg_count"], 1)
        self.assertEqual(self._age("9")["herd_kg"], 250.0)
        self.assertEqual(self._age("9")["herd_dlwg"], 1.32)
        self.assertEqual(self._age("9")["dlwg_count"], 1)

    def test_age_uses_the_birth_file_date(self):
        real_born = self.today - dt.timedelta(days=200)
        fake_born = self.today - dt.timedelta(days=40)
        with get_session() as db:
            self._birth(db, "h", real_born, None)
            self._measure(db, "h", real_born + dt.timedelta(days=91), 125, fake_born)
        self.assertEqual(self._age("3")["herd_kg"], 125.0)
        self.assertEqual(self._age("3")["count"], 1)
        self.assertEqual(self._age("birth")["count"], 0)

    def test_farm_filter_keeps_each_farm_separate(self):
        born = self.today - dt.timedelta(days=30)
        with get_session() as db:
            self._birth(db, "a", born, 40, farm="ALH")
            self._birth(db, "a", born, 60, farm="BNK")
        self.assertEqual(self._age("birth")["herd_kg"], 50.0)
        self.assertEqual(self._age("birth")["count"], 2)
        alh = self._age("birth", ["ALH"])
        self.assertEqual(alh["herd_kg"], 40.0)
        self.assertEqual(alh["count"], 1)
        self.assertEqual(self._age("birth", ["BNK"])["herd_kg"], 60.0)

    def test_an_age_under_20_heifers_is_still_plotted(self):
        born = self.today - dt.timedelta(days=10)
        with get_session() as db:
            for index in range(19):
                self._birth(db, f"h{index}", born, 40)
        row = self._age("birth")
        self.assertEqual(row["count"], 19)
        self.assertEqual(row["herd_kg"], 40.0)
        self.assertTrue(row["low_count"])
        with get_session() as db:
            self._birth(db, "h19", born, 40)
        row = self._age("birth")
        self.assertEqual(row["count"], 20)
        self.assertFalse(row["low_count"])

    def test_twelve_month_weight_can_be_older_than_the_birth_window(self):
        start, _end = weight_window(self.today)
        born = start - dt.timedelta(days=365)
        with get_session() as db:
            self._birth(db, "h", born, 41)
            self._measure(db, "h", born + dt.timedelta(days=365), 340, born)
        self.assertEqual(self._age("birth")["count"], 0)
        row = self._age("12")
        self.assertEqual(row["count"], 1)
        self.assertEqual(row["herd_kg"], 340.0)
        self.assertTrue(row["low_count"])
