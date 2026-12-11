"""Average days in milk for Home production tiles."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="ave-dim-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.cows_in_milk import average_days_in_milk_for_dates  # noqa: E402
from services.database import CowEvent, HerdInventory, get_session, init_db  # noqa: E402
from services.production_summary import (  # noqa: E402
    _mean_calendar_days,
    get_production_summary,
)


class MeanCalendarDaysTests(unittest.TestCase):
    def test_skips_missing_days(self):
        daily = {
            dt.date(2020, 6, 8): 100,
            dt.date(2020, 6, 9): 110,
            dt.date(2020, 6, 10): None,
            dt.date(2020, 6, 11): 130,
            dt.date(2020, 6, 12): 140,
            dt.date(2020, 6, 13): 150,
            dt.date(2020, 6, 14): 160,
        }
        value = _mean_calendar_days(
            daily, days=7, window_end=dt.date(2020, 6, 14)
        )
        self.assertEqual(value, round((100 + 110 + 130 + 140 + 150 + 160) / 6))


class AverageDaysInMilkTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(HerdInventory).delete(synchronize_session=False)
            db.add(
                HerdInventory(
                    farm="SFR",
                    cow_id="101",
                    lact=2,
                    rpro="OPEN",
                    fdat=dt.date(2020, 1, 1),
                    dim=165,
                )
            )
            db.add(
                HerdInventory(
                    farm="SFR",
                    cow_id="102",
                    lact=3,
                    rpro="OPEN",
                    fdat=dt.date(2020, 3, 1),
                    dim=106,
                )
            )

    def test_daily_average_from_fresh_dates(self):
        day = dt.date(2020, 6, 15)
        with get_session() as db:
            found = average_days_in_milk_for_dates(db, ["SFR"], [day])
        expected = round(((day - dt.date(2020, 1, 1)).days + (day - dt.date(2020, 3, 1)).days) / 2)
        self.assertEqual(found[("SFR", day)], expected)

    def test_shared_herd_uses_imported_dim_when_moves_have_nobody(self):
        """ALH and BNK past days were blank even with DIM and FDAT on the file."""
        today = dt.date.today()
        day = today - dt.timedelta(days=1)
        with get_session() as db:
            db.query(CowEvent).delete(synchronize_session=False)
            db.query(HerdInventory).delete(synchronize_session=False)
            db.add(
                HerdInventory(
                    farm="ALH",
                    cow_id="1",
                    etag="UK1",
                    lact=2,
                    rpro="OPEN",
                    pen="10",
                    fdat=dt.date(2026, 6, 1),
                    dim=192,
                )
            )
            db.add(
                HerdInventory(
                    farm="BNK",
                    cow_id="2",
                    etag="UK2",
                    lact=3,
                    rpro="BRED",
                    pen="90",
                    fdat=dt.date(2026, 7, 1),
                    dim=162,
                )
            )
        with get_session() as db:
            found = average_days_in_milk_for_dates(db, ["ALH", "BNK"], [day, today])
        shift = (day - today).days
        self.assertEqual(found[("ALH", day)], 192 + shift)
        self.assertEqual(found[("BNK", day)], 162 + shift)
        self.assertEqual(found[("ALH", today)], 192)
        self.assertEqual(found[("BNK", today)], 162)

    def test_shared_herd_keeps_the_fresh_date_when_moves_cover_the_day(self):
        today = dt.date.today()
        day = today - dt.timedelta(days=1)
        fresh = day - dt.timedelta(days=192)
        with get_session() as db:
            db.query(CowEvent).delete(synchronize_session=False)
            db.query(HerdInventory).delete(synchronize_session=False)
            db.add(
                HerdInventory(
                    farm="ALH",
                    cow_id="1",
                    etag="UK1",
                    lact=2,
                    rpro="OPEN",
                    pen="10",
                    fdat=fresh,
                    dim=192,
                )
            )
            db.add(
                CowEvent(
                    farm="ALH",
                    cow_id="1",
                    etag="UK1",
                    event="FRESH",
                    event_date=fresh,
                    fdat=fresh,
                    lact=2,
                    dim=0,
                    remark="",
                )
            )
            db.add(
                CowEvent(
                    farm="ALH",
                    cow_id="1",
                    etag="UK1",
                    event="MOVE",
                    event_date=fresh + dt.timedelta(days=1),
                    fdat=fresh,
                    lact=2,
                    dim=1,
                    remark="F001T010",
                )
            )
        with get_session() as db:
            found = average_days_in_milk_for_dates(db, ["ALH"], [day])
        self.assertEqual(found[("ALH", day)], (day - fresh).days)

    def test_production_row_puts_ave_days_between_milk_and_fat(self):
        template = (
            Path(__file__).resolve().parents[1] / "templates" / "home.html"
        ).read_text(encoding="utf-8")
        production = template.split('id="home-production"', 1)[1].split('id="home-issues"', 1)[0]
        milk = production.index('data-metric="milk_per_day"')
        ave = production.index('data-metric="ave_days_in_milk"')
        fat = production.index('data-metric="butterfat_pct"')
        self.assertLess(milk, ave)
        self.assertLess(ave, fat)


class ProductionSummaryAveDimTests(unittest.TestCase):
    @patch("services.production_summary.average_days_in_milk_for_dates")
    @patch("services.production_summary.list_nml_results")
    def test_farm_bundles_include_ave_days_in_milk(self, mock_nml, mock_ave):
        as_of = dt.date(2020, 6, 20)
        completed = as_of - dt.timedelta(days=1)
        start = completed - dt.timedelta(days=29)
        mock_nml.return_value = {"trend": {"SFR": []}, "rows": []}

        def _ave_dim(_db, farms, dates, *, min_dim=None):
            del farms, min_dim
            return {
                ("SFR", day): 200 + offset
                for offset, day in enumerate(dates)
            }

        mock_ave.side_effect = _ave_dim
        payload = get_production_summary(as_of=as_of)
        sfr = next(row for row in payload["farms"] if row["farm"] == "SFR")
        d7_days = [
            completed - dt.timedelta(days=offset) for offset in range(6, -1, -1)
        ]
        d7_values = [200 + (day - start).days for day in d7_days]
        self.assertEqual(sfr["d7"]["ave_days_in_milk"], round(sum(d7_values) / len(d7_values)))
        d30_values = [200 + offset for offset in range(30)]
        self.assertEqual(
            sfr["d30"]["ave_days_in_milk"], round(sum(d30_values) / len(d30_values))
        )
        mock_ave.assert_called_once()


if __name__ == "__main__":
    unittest.main()