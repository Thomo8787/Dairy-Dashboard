"""Youngstock Health SenseHub tile: health index of 86 or below.

The big number is the average of those animals per stored day over the last
7 days. The small number is the same average over the last 30 days.
The Home tile save writes each day's count. Opening Home only reads them.
A day with no sample is left out. Rows older than 30 days are dropped
when that save runs. Age is not used.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="sensehub-calves-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.database import (  # noqa: E402
    AppSetting,
    SenseHubCalfDailyCount,
    SenseHubReportSnapshot,
    SenseHubYoungstockHealth,
    get_session,
    init_db,
)
from services.home_tiles import refresh_home_tiles, stored_herd_summary  # noqa: E402
from services.sensehub_calf_counts import (  # noqa: E402
    remember_snapshot_count,
    sample_daily_counts,
    sensehub_calf_tile,
    sensehub_today_count,
)

import app as dashboard  # noqa: E402

_TODAY = dt.date(2026, 12, 14)


def _saved_home_summary(*, sensehub, sensehub_avg_30):
    """A Home snapshot the page can read without rebuilding the other tiles."""
    return {
        "gut_upset_codes": "cof-gutups",
        "farms": [
            {
                "farm": "ALH",
                "retained_placenta_12_month": 0,
                "discharge_12_month": 0,
                "heifer_metritis_12_month": 0,
                "tai_services": 0,
                "pregnancy_rate": 32,
                "pregnancy_rate_12_month": 31,
                "pregnancy_rate_12_month_title": "12-month pregnancy rate",
                "heat_detection": 69.33,
                "heat_detection_title": (
                    "Average of the last 3 complete 21-day heat detection rates"
                ),
                "conception_rate": 41,
                "mortality": 2,
                "mastitis": 3,
                "cows": 400,
                "mastitis_per_100": 18.2,
                "mortality_pct": 0.5,
            }
        ],
        "youngstock": _complete_youngstock(
            sensehub=sensehub,
            sensehub_avg_30=sensehub_avg_30,
            animals=30,
            dnb=1,
            dnb_pct=1.0,
            dnb_avg_30d_120=1,
            dnb_title="DNB event count",
        ),
        "calves": {
            "growth": 0.9,
            "unweighed": 0,
            "animals": 12,
            "sensehub": sensehub,
            "sensehub_avg_30": sensehub_avg_30,
            "colostrum_quality": None,
            "colostrum_quality_avg_30": None,
        },
        "beef_calves": [
            {
                "farm": "ALH",
                "ave_days_on_farm": 60,
                "ave_days_on_farm_prior": 70,
                "colostrum_quality": None,
                "colostrum_quality_avg_30": None,
            }
        ],
        "dnb_heifers": [{"farm": "ALH", "dnb": 2, "animals": 10}],
    }


def _complete_youngstock(**extra):
    row = {
        "mortality": 1,
        "certs": 0,
        "scours": 0,
        "pneumonia": 0,
        "da": 0,
        "dlwg_6": 0.8,
        "dlwg_11": 0.7,
        "under_390": 0,
        "embryo_conception_rate": 40,
        "calved_in": 80,
        "calved_in_24_36": 75,
    }
    row.update(extra)
    return row


class SenseHubCalfCountTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(SenseHubYoungstockHealth).delete()
            db.query(SenseHubCalfDailyCount).delete()
            db.query(SenseHubReportSnapshot).delete()
            db.query(AppSetting).filter(
                AppSetting.key == "home.tiles.herd_summary"
            ).delete(synchronize_session=False)

    def _sample(
        self,
        day: dt.date,
        animal_ids: list[str],
        *,
        hour: int = 12,
        health_index: float | None = 90,
        health_indexes: list[float | None] | None = None,
        age_days: int | None = 30,
        ages: list[int | None] | None = None,
    ) -> None:
        sampled = dt.datetime(day.year, day.month, day.day, hour)
        with get_session() as db:
            for index, animal_id in enumerate(animal_ids):
                value = health_index if health_indexes is None else health_indexes[index]
                age = age_days if ages is None else ages[index]
                db.add(
                    SenseHubYoungstockHealth(
                        animal_id=animal_id,
                        raw_animal_id=animal_id,
                        sampled_at=sampled,
                        slot="midday",
                        health_index=value,
                        age_days=age,
                    )
                )

    def _save(self, today: dt.date = _TODAY) -> None:
        with get_session() as db:
            remember_snapshot_count(db, today=today)

    def _snapshot(self, fetched: dt.datetime, rows: list[dict]) -> None:
        with get_session() as db:
            db.add(
                SenseHubReportSnapshot(
                    report_key=36,
                    report_name="Young Stock Health by Age All",
                    title="Young Stock Health by Age All",
                    row_count=len(rows),
                    payload={"rows": rows},
                    fetched_at=fetched,
                )
            )

    def test_no_stored_count_leaves_both_figures_empty(self):
        with get_session() as db:
            tile = sensehub_calf_tile(db, today=_TODAY)
            stored = db.query(SenseHubCalfDailyCount).count()
        self.assertIsNone(tile["sensehub"])
        self.assertIsNone(tile["sensehub_avg_30"])
        self.assertEqual(tile["sensehub_days_7"], 0)
        self.assertEqual(tile["sensehub_days_30"], 0)
        self.assertEqual(stored, 0)
        self.assertIn("last 7 days", tile["sensehub_title"])

    def test_a_snapshot_without_a_health_index_is_not_stored(self):
        self._snapshot(
            dt.datetime(2026, 12, 11, 9, 0),
            [
                {"AnimalID": "111111"},
                {"AnimalID": "222222"},
                {"AnimalID": "111111 - PT"},
                {"AnimalID": "333333"},
            ],
        )
        self._save()
        with get_session() as db:
            first = sensehub_calf_tile(db, today=_TODAY)
            second = sensehub_calf_tile(db, today=_TODAY)
            stored = db.query(SenseHubCalfDailyCount).count()
        self.assertEqual(stored, 0)
        self.assertIsNone(first["sensehub"])
        self.assertIsNone(first["sensehub_avg_30"])
        self.assertEqual(first["sensehub_days_7"], 0)
        self.assertEqual(first["sensehub_days_30"], 0)
        self.assertIsNone(second["sensehub"])
        self.assertIn("last 7 days", first["sensehub_title"])

    def test_a_snapshot_with_a_health_index_counts_86_or_below(self):
        self._snapshot(
            dt.datetime(2026, 12, 14, 9, 0),
            [
                {"AnimalID": "111111", "YoungStockHealthIndex": 86, "AgeInDays": 400},
                {"AnimalID": "222222", "YoungStockHealthIndex": 10, "AgeInDays": 10},
                {"AnimalID": "222222 - PT", "YoungStockHealthIndex": 1, "AgeInDays": 1},
                {"AnimalID": "333333", "YoungStockHealthIndex": 87, "AgeInDays": 20},
                {"AnimalID": "444444", "YoungStockHealthIndex": None, "AgeInDays": 30},
                {"AnimalID": "555555", "AgeInDays": 5},
            ],
        )
        self._save()
        with get_session() as db:
            tile = sensehub_calf_tile(db, today=_TODAY)
            stored = {
                row.day: row.calf_count
                for row in db.query(SenseHubCalfDailyCount).all()
            }
        self.assertEqual(stored, {_TODAY: 2})
        self.assertEqual(tile["sensehub"], 2.0)
        self.assertEqual(tile["sensehub_avg_30"], 2.0)
        self.assertEqual(tile["sensehub_days_7"], 1)
        self.assertEqual(tile["sensehub_days_30"], 1)

    def test_the_latest_sample_that_day_is_the_count(self):
        self._sample(
            dt.date(2026, 12, 14),
            ["1", "2", "3", "4", "5"],
            hour=6,
            health_index=40,
        )
        self._sample(dt.date(2026, 12, 14), ["1", "2"], hour=18, health_index=40)
        self._save()
        with get_session() as db:
            self.assertEqual(sample_daily_counts(db), {dt.date(2026, 12, 14): 2})
            tile = sensehub_calf_tile(db, today=_TODAY)
            stored = db.query(SenseHubCalfDailyCount).one()
        self.assertEqual(tile["sensehub"], 2.0)
        self.assertEqual(tile["sensehub_days_7"], 1)
        self.assertEqual(stored.calf_count, 2)

    def test_the_last_7_days_average_the_health_index_and_not_the_latest_day(self):
        self._sample(
            _TODAY,
            ["a", "b", "high", "blank"],
            health_indexes=[10, 86, 87, None],
            ages=[400, 400, 10, 10],
        )
        self._sample(_TODAY - dt.timedelta(days=3), ["c", "d", "e"], health_index=40)
        self._sample(_TODAY - dt.timedelta(days=6), ["f"], health_index=40)
        self._sample(
            _TODAY - dt.timedelta(days=7),
            ["g", "h", "i", "j"],
            health_index=40,
        )
        self._save()
        with get_session() as db:
            tile = sensehub_calf_tile(db, today=_TODAY)
        self.assertEqual(tile["sensehub_days_7"], 3)
        self.assertEqual(tile["sensehub"], 2.0)
        self.assertEqual(tile["sensehub_days_30"], 4)
        self.assertEqual(tile["sensehub_avg_30"], 2.5)
        self.assertIn("last 7 days", tile["sensehub_title"])
        self.assertIn("2", tile["sensehub_title"])
        self.assertIn("last 30 days", tile["sensehub_avg_30_title"])

    def test_a_latest_sample_above_the_index_counts_as_zero_that_day(self):
        self._sample(_TODAY, ["well"], hour=18, health_indexes=[90], ages=[10])
        self._sample(_TODAY, ["low"], hour=6, health_indexes=[20], ages=[400])
        self._sample(_TODAY - dt.timedelta(days=1), ["a", "b"], health_index=40)
        self._save()
        with get_session() as db:
            tile = sensehub_calf_tile(db, today=_TODAY)
        self.assertEqual(tile["sensehub_days_7"], 2)
        self.assertEqual(tile["sensehub"], 1.0)

    def test_the_last_30_days_skip_empty_days_and_drop_older_rows(self):
        self._sample(
            _TODAY - dt.timedelta(days=3),
            [str(index) for index in range(4)],
            health_index=40,
        )
        self._sample(
            _TODAY - dt.timedelta(days=10),
            [str(index) for index in range(10)],
            health_index=40,
        )
        self._sample(
            _TODAY - dt.timedelta(days=29),
            [str(index) for index in range(20)],
            health_index=40,
        )
        self._sample(
            _TODAY - dt.timedelta(days=30),
            [str(index) for index in range(100)],
            health_index=40,
        )
        with get_session() as db:
            db.add(
                SenseHubCalfDailyCount(
                    day=_TODAY - dt.timedelta(days=40),
                    calf_count=99,
                    recorded_at=dt.datetime(2026, 11, 4, 8, 0),
                )
            )
        self._save()
        with get_session() as db:
            tile = sensehub_calf_tile(db, today=_TODAY)
            stored_days = sorted(row.day for row in db.query(SenseHubCalfDailyCount).all())
        self.assertEqual(tile["sensehub_days_7"], 1)
        self.assertEqual(tile["sensehub"], 4.0)
        self.assertEqual(tile["sensehub_days_30"], 3)
        self.assertEqual(tile["sensehub_avg_30"], 11.3)
        self.assertIn("3 stored days", tile["sensehub_avg_30_title"])
        self.assertEqual(
            stored_days,
            [
                _TODAY - dt.timedelta(days=29),
                _TODAY - dt.timedelta(days=10),
                _TODAY - dt.timedelta(days=3),
            ],
        )

    def test_the_tile_read_does_not_scan_samples(self):
        self._sample(_TODAY - dt.timedelta(days=200), ["9"], health_index=40)
        self._sample(_TODAY - dt.timedelta(days=10), ["1", "2", "3"], health_index=40)
        from sqlalchemy import event

        from services.database import get_engine

        grouped: list[str] = []
        health_reads: list[str] = []

        def before(conn, cursor, statement, parameters, context, executemany):
            text = statement.lower()
            if "sensehub_youngstock_health" not in text:
                return
            health_reads.append(text)
            if "group by" in text:
                grouped.append(text)

        engine = get_engine()
        event.listen(engine, "before_cursor_execute", before)
        try:
            with get_session() as db:
                before_save = sensehub_calf_tile(db, today=_TODAY)
            self._save()
            grouped.clear()
            health_reads.clear()
            with get_session() as db:
                tile = sensehub_calf_tile(db, today=_TODAY)
        finally:
            event.remove(engine, "before_cursor_execute", before)
        self.assertIsNone(before_save["sensehub"])
        self.assertEqual(tile["sensehub_avg_30"], 3.0)
        self.assertIsNone(tile["sensehub"])
        self.assertEqual(health_reads, [])
        self.assertEqual(grouped, [])

    def test_the_daily_save_does_not_group_samples_older_than_30_days(self):
        self._sample(_TODAY - dt.timedelta(days=200), ["9"], health_index=40)
        self._sample(_TODAY - dt.timedelta(days=10), ["1", "2", "3"], health_index=40)
        from sqlalchemy import event

        from services.database import get_engine

        statements: list[str] = []

        def before(conn, cursor, statement, parameters, context, executemany):
            text = statement.lower()
            if "sensehub_youngstock_health" in text and "group by" in text:
                statements.append(text)

        engine = get_engine()
        event.listen(engine, "before_cursor_execute", before)
        try:
            self._save()
        finally:
            event.remove(engine, "before_cursor_execute", before)
        self.assertTrue(statements)
        for statement in statements:
            self.assertIn("sampled_at", statement)
            self.assertIn(">=", statement)

    def test_todays_count_does_not_group_the_whole_sample_history(self):
        self._sample(_TODAY - dt.timedelta(days=200), ["9"], health_indexes=[10])
        self._sample(_TODAY, ["1", "2"], health_indexes=[10, 99])
        from sqlalchemy import event

        from services.database import get_engine

        grouped: list[str] = []

        def before(conn, cursor, statement, parameters, context, executemany):
            text = statement.lower()
            if "sensehub_youngstock_health" in text and "group by" in text:
                grouped.append(text)

        engine = get_engine()
        event.listen(engine, "before_cursor_execute", before)
        try:
            with get_session() as db:
                today = sensehub_today_count(db, today=_TODAY)
        finally:
            event.remove(engine, "before_cursor_execute", before)
        self.assertEqual(today["count"], 1)
        self.assertEqual(grouped, [])

    def test_a_health_sample_is_kept_when_a_daily_row_disagrees(self):
        self._sample(
            _TODAY,
            ["1", "2", "3", "4", "5", "6", "7", "8"],
            health_index=40,
        )
        with get_session() as db:
            db.add(
                SenseHubCalfDailyCount(
                    day=_TODAY,
                    calf_count=99,
                    recorded_at=dt.datetime(2026, 12, 14, 8, 0),
                )
            )
        with get_session() as db:
            tile = sensehub_calf_tile(db, today=_TODAY)
            stored = db.query(SenseHubCalfDailyCount).one()
        self.assertEqual(tile["sensehub"], 99.0)
        self.assertEqual(stored.calf_count, 99)
        self._save()
        with get_session() as db:
            saved = sensehub_calf_tile(db, today=_TODAY)
            replaced = db.query(SenseHubCalfDailyCount).one()
        self.assertEqual(saved["sensehub"], 8.0)
        self.assertEqual(replaced.calf_count, 8)

    def test_stored_age_counts_are_replaced_by_the_health_index(self):
        young = [f"y{index}" for index in range(360)]
        low = [f"s{index}" for index in range(12)]
        for offset in (0, 1):
            self._sample(
                _TODAY - dt.timedelta(days=offset),
                young + low,
                ages=[20] * 360 + [200] * 12,
                health_indexes=[95.0] * 360 + [80.0] * 12,
            )
        with get_session() as db:
            for offset, count in ((0, 352), (1, 366), (2, 340)):
                db.add(
                    SenseHubCalfDailyCount(
                        day=_TODAY - dt.timedelta(days=offset),
                        calf_count=count,
                        recorded_at=dt.datetime(2026, 12, 14, 8, 0),
                    )
                )
        with get_session() as db:
            before = sensehub_calf_tile(db, today=_TODAY)
            untouched = {
                row.day: row.calf_count
                for row in db.query(SenseHubCalfDailyCount).all()
            }
        self.assertEqual(before["sensehub"], 352.7)
        self.assertEqual(untouched[_TODAY], 352)
        self._save()
        with get_session() as db:
            tile = sensehub_calf_tile(db, today=_TODAY)
            stored = {
                row.day: row.calf_count
                for row in db.query(SenseHubCalfDailyCount).all()
            }
        self.assertEqual(tile["sensehub"], 12.0)
        self.assertEqual(tile["sensehub_avg_30"], 12.0)
        self.assertEqual(tile["sensehub_basis"], "health_index")
        self.assertIn("health index of 86 or below", tile["sensehub_title"])
        self.assertEqual(
            stored,
            {
                _TODAY: 12,
                _TODAY - dt.timedelta(days=1): 12,
            },
        )

    def test_a_later_pull_the_same_day_updates_the_stored_snapshot_count(self):
        self._snapshot(
            dt.datetime(2026, 12, 14, 8, 0),
            [
                {"AnimalID": "111111", "YoungStockHealthIndex": 10, "AgeInDays": 400},
                {"AnimalID": "222222", "YoungStockHealthIndex": 20, "AgeInDays": 10},
            ],
        )
        with get_session() as db:
            remember_snapshot_count(db, today=_TODAY)
        with get_session() as db:
            db.query(SenseHubReportSnapshot).update(
                {
                    "row_count": 1,
                    "payload": {
                        "rows": [
                            {"AnimalID": "111111", "YoungStockHealthIndex": 10, "AgeInDays": 5}
                        ]
                    },
                }
            )
            remember_snapshot_count(db, today=_TODAY)
            stored = db.query(SenseHubCalfDailyCount).one()
        self.assertEqual(stored.day, _TODAY)
        self.assertEqual(stored.calf_count, 1)

    def test_opening_home_does_not_rebuild_the_daily_counts(self):
        from sqlalchemy import event

        from services.database import get_engine

        today = dt.date.today()
        self._sample(today, ["low-1", "low-2"], health_indexes=[40, 80], ages=[200, 200])
        self._sample(today, [f"y{index}" for index in range(10)], health_index=95, age_days=30)
        with get_session() as db:
            db.add(
                SenseHubCalfDailyCount(
                    day=today,
                    calf_count=352,
                    recorded_at=dt.datetime(2026, 12, 18, 8, 0),
                )
            )
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(_saved_home_summary(sensehub=352.1, sensehub_avg_30=366.4)),
                    updated_at=dt.datetime.now(dt.timezone.utc),
                )
            )
        scanned: list[str] = []

        def before(conn, cursor, statement, parameters, context, executemany):
            text = statement.lower()
            if "sensehub_youngstock_health" in text or (
                "sensehub_calf_daily_counts" in text and text.strip().startswith(("insert", "update", "delete"))
            ):
                scanned.append(text)

        engine = get_engine()
        event.listen(engine, "before_cursor_execute", before)
        try:
            with patch("services.home_tiles.build_home_herd_summary") as rebuild:
                with get_session() as db:
                    saved = stored_herd_summary(db)
                    again = stored_herd_summary(db)
                rebuild.assert_not_called()
        finally:
            event.remove(engine, "before_cursor_execute", before)
        self.assertEqual(scanned, [])
        self.assertEqual(saved["calves"]["sensehub"], 352.1)
        self.assertEqual(saved["calves"]["sensehub_avg_30"], 366.4)
        self.assertEqual(again["calves"]["sensehub"], 352.1)
        with get_session() as db:
            stored = db.query(SenseHubCalfDailyCount).one()
        self.assertEqual(stored.calf_count, 352)

    def test_the_home_tile_save_writes_the_health_index_counts(self):
        today = dt.date.today()
        for offset in range(7):
            self._sample(
                today - dt.timedelta(days=offset),
                [f"y{index}" for index in range(10)] + ["low-1", "low-2"],
                ages=[30] * 10 + [200, 200],
                health_indexes=[95.0] * 10 + [40.0, 80.0],
            )
        with get_session() as db:
            db.add(
                SenseHubCalfDailyCount(
                    day=today,
                    calf_count=352,
                    recorded_at=dt.datetime(2026, 12, 18, 8, 0),
                )
            )
        with get_session() as db:
            refresh_home_tiles(db, parts="herd")
            saved = stored_herd_summary(db)
            stored = {
                row.day: row.calf_count
                for row in db.query(SenseHubCalfDailyCount).all()
            }
        self.assertEqual(saved["calves"]["sensehub"], 2.0)
        self.assertEqual(saved["calves"]["sensehub_avg_30"], 2.0)
        self.assertEqual(saved["calves"]["sensehub_basis"], "health_index")
        self.assertEqual(saved["youngstock"]["sensehub"], 2.0)
        self.assertIn("health index of 86 or below", saved["calves"]["sensehub_title"])
        self.assertEqual(set(stored.values()), {2})
        self.assertNotIn(352, stored.values())

    def test_a_milk_save_does_not_rewrite_the_sensehub_counts(self):
        today = dt.date.today()
        with get_session() as db:
            db.add(
                SenseHubCalfDailyCount(
                    day=today,
                    calf_count=352,
                    recorded_at=dt.datetime(2026, 12, 18, 8, 0),
                )
            )
        with get_session() as db:
            refresh_home_tiles(db, parts="milk")
            stored = db.query(SenseHubCalfDailyCount).one()
        self.assertEqual(stored.calf_count, 352)

    def test_today_counts_a_health_index_of_86_or_below_on_the_latest_sample(self):
        self._sample(
            _TODAY,
            ["1", "2", "3", "4"],
            hour=6,
            health_indexes=[10, 20, 30, 40],
        )
        self._sample(
            _TODAY,
            ["1", "2", "3"],
            hour=18,
            health_indexes=[86, 86.01, None],
        )
        self._sample(
            _TODAY - dt.timedelta(days=1),
            ["9"],
            health_indexes=[1],
        )
        with get_session() as db:
            today = sensehub_today_count(db, today=_TODAY)
        self.assertEqual(today["count"], 1)
        self.assertEqual(today["subtitle"], "86 or below")
        self.assertIn("health index of 86 or below", today["title"])

    def test_an_older_day_is_not_today(self):
        self._sample(_TODAY - dt.timedelta(days=1), ["1", "2"], health_indexes=[50, 60])
        with get_session() as db:
            yesterday = sensehub_today_count(db, today=_TODAY)
        self.assertIsNone(yesterday["count"])
        self.assertIn("No SenseHub health index is stored for today", yesterday["title"])

    def test_a_snapshot_today_counts_young_stock_health_index(self):
        self._snapshot(
            dt.datetime(2026, 12, 14, 9, 0),
            [
                {"AnimalID": "111111", "YoungStockHealthIndex": 80},
                {"AnimalID": "222222", "YoungStockHealthIndex": 86},
                {"AnimalID": "222222 - PT", "YoungStockHealthIndex": 10},
                {"AnimalID": "333333", "YoungStockHealthIndex": "90"},
                {"AnimalID": "444444", "YoungStockHealthIndex": None},
            ],
        )
        with get_session() as db:
            today = sensehub_today_count(db, today=_TODAY)
        self.assertEqual(today["count"], 2)

    def test_a_snapshot_without_a_health_index_is_not_a_count(self):
        self._snapshot(
            dt.datetime(2026, 12, 14, 9, 0),
            [{"AnimalID": "111111"}, {"AnimalID": "222222"}],
        )
        with get_session() as db:
            today = sensehub_today_count(db, today=_TODAY)
        self.assertIsNone(today["count"])

    def test_a_stored_sample_wins_over_the_snapshot(self):
        self._snapshot(
            dt.datetime(2026, 12, 14, 9, 0),
            [{"AnimalID": "111111", "YoungStockHealthIndex": 40}],
        )
        self._sample(_TODAY, ["1"], health_indexes=[99])
        with get_session() as db:
            today = sensehub_today_count(db, today=_TODAY)
        self.assertEqual(today["count"], 0)


class SenseHubCalfTileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.keeper = create_user(
            email="sensehub-calf-keeper@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )
        cls.sensehub_user = create_user(
            email="sensehub-calf-reader@example.com",
            password="test-pass-123",
            permissions={
                "perm_home": True,
                "perm_events": True,
                "perm_sensehub": True,
            },
        )

    def _page(self, email: str) -> str:
        client = dashboard.app.test_client()
        self.assertEqual(
            client.post(
                "/login",
                data={"email": email, "password": "test-pass-123"},
            ).status_code,
            302,
        )
        page = client.get("/")
        self.assertEqual(page.status_code, 200)
        return page.get_data(as_text=True)

    def test_the_tile_is_in_dairy_calves(self):
        html = self._page(self.keeper.email)
        health = html.split('id="home-youngstock-health"', 1)[1].split("</section>", 1)[0]
        calves = health.split(">Dairy calves<", 1)[1].split(">Youngstock<", 1)[0]
        young = health.split(">Youngstock<", 1)[1].split(">Beef<", 1)[0]
        self.assertEqual(health.count('data-metric="sensehub"'), 1)
        self.assertNotIn('data-metric="sensehub"', young)
        self.assertIn(
            'data-scope="calves" data-metric="sensehub" aria-label="Dairy calves SenseHub"',
            calves,
        )
        self.assertNotIn('data-metric="sensehub" data-health-figures', calves)
        anchor = calves.rsplit("<a ", 1)[-1]
        self.assertIn('data-metric="sensehub"', anchor)
        self.assertTrue(anchor.startswith('href="#home-youngstock-health"'))
        block = anchor.split("</a>", 1)[0]
        self.assertIn(">SenseHub<", block)
        # The icon would make this tile taller than the rest of its row.
        # The SenseHub tile at the top of Home keeps its icon.
        self.assertNotIn("<svg", block)
        self.assertNotIn('class="widget-icon"', block)
        self.assertIn('sensehub: "sensehub_avg_30"', html)
        self.assertIn("health index of 86 or below", calves)
        self.assertIn("over the last 7 days", calves)
        self.assertIn("over the last 30 days", calves)
        self.assertNotIn("aged 86 days", calves)

    def test_today_sits_beside_dairy_semen(self):
        html = self._page(self.keeper.email)
        top = html.split('id="dairy-semen-widget"', 1)[1].split('id="home-fertility"', 1)[0]
        self.assertLess(html.index('id="dairy-semen-widget"'), html.index('id="sensehub-today-widget"'))
        self.assertIn('class="home-widgets home-top-pair"', html)
        self.assertIn('aria-label="Animals with a health index of 86 or below"', top)
        self.assertNotIn("Calves on SenseHub today", top)
        self.assertIn(">SenseHub<", top)
        self.assertIn(">86 or below<", top)
        self.assertIn('id="sensehub-today-count"', top)
        self.assertIn('id="dairy-semen-count"', top)
        self.assertIn('id="dairy-semen-heifers"', top)
        self.assertIn(">Dairy Services - 30 Days<", top)
        self.assertIn(">Dairy Services<", top)
        self.assertIn(">Expected heifers<", top)
        self.assertIn('id="dairy-semen-count-90"', top)
        self.assertIn('id="dairy-semen-heifers-90"', top)
        self.assertNotIn("Dairy Semen - 30 Days", top)
        semen = top.split('id="sensehub-today-widget"', 1)[0]
        sense = top.split('id="sensehub-today-widget"', 1)[1].split("</a>", 1)[0]
        self.assertIn('class="icon-ai-gun"', semen)
        self.assertIn('fill="#f0c31a"', semen)
        self.assertIn('class="icon-neck-collar"', sense)
        self.assertIn('fill="#1a7fd0"', sense)
        self.assertNotIn("M12.1 2.6h7.8", sense)
        self.assertNotIn('id="sensehub-today-widget"', html.split('id="home-youngstock-health"', 1)[1])
        anchor = top.split('id="sensehub-today-widget"', 1)[0].rsplit("<a ", 1)[-1]
        self.assertTrue(anchor.startswith('href="#" class='))
        pair = html.split('class="home-widgets home-top-pair"', 1)[1].split('id="home-fertility"', 1)[0]
        self.assertIn('id="dairy-semen-widget"', pair)
        self.assertIn('id="sensehub-today-widget"', pair)

    def test_phone_css_keeps_the_pair_on_one_row(self):
        css = (
            Path(__file__).resolve().parents[1] / "static" / "css" / "app.css"
        ).read_text(encoding="utf-8")
        at = css.index(".home-widgets.home-top-pair")
        self.assertIn("@media (max-width: 640px)", css[at - 80:at])
        block = css[at:css.index("#dairy-semen-widget .dairy-semen-half .widget-sub", at)]
        self.assertIn("minmax(0, 1fr) minmax(0, 1fr)", block)
        self.assertIn("min-width: 0", block)

    def test_a_sensehub_user_opens_the_youngstock_health_report(self):
        html = self._page(self.sensehub_user.email)
        health = html.split('id="home-youngstock-health"', 1)[1].split("</section>", 1)[0]
        calves = health.split(">Dairy calves<", 1)[1].split(">Youngstock<", 1)[0]
        anchor = calves.rsplit("<a ", 1)[-1]
        self.assertIn('data-metric="sensehub"', anchor)
        self.assertTrue(anchor.startswith('href="/sensehub"'))
        today = html.split('id="sensehub-today-widget"', 1)[0].rsplit("<a ", 1)[-1]
        self.assertTrue(today.startswith('href="/sensehub"'))


if __name__ == "__main__":
    unittest.main()
