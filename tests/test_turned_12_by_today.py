"""Stock Accruals: the current month's Turned 12 counts birthdays reached by today."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from unittest import mock

_fd, _DB_PATH = tempfile.mkstemp(prefix="stock-turned-12-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import delete  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from services import stock_accruals  # noqa: E402
from services.database import (  # noqa: E402
    AppSetting,
    CowEvent,
    HerdBirth,
    HerdInventory,
    StockAccrualFreeze,
    StockAccrualPage,
    StockAccrualSnapshot,
    StockDcompCount,
    StockOpeningBaseline,
    StockPurchaseAnimal,
    get_engine,
    init_db,
)

NOV, DEC, JAN = "2026-11-01", "2026-12-01", "2027-01-01"
BORN = {
    "NOV": dt.date(2025, 11, 20),
    "DEC": dt.date(2025, 12, 10),
    "JAN01": dt.date(2026, 1, 1),
    "JAN05": dt.date(2026, 1, 5),
    "JAN20": dt.date(2026, 1, 20),
    "FEB01": dt.date(2026, 2, 1),
    "FEB10": dt.date(2026, 2, 10),
}


class Turned12ByTodayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.db = Session(get_engine())
        self._clear()
        for farm in ("ALH", "SFR"):
            for name, born in BORN.items():
                tag = f"UK{farm}{name}"
                self.db.add(
                    HerdInventory(
                        farm=farm, category="Youngstock", gender="Female", cow_id=name, etag=tag, bdat=born
                    )
                )
                self.db.add(
                    HerdBirth(
                        farm=farm, cow_id=name, etag=tag, bdat=born, gndr="F", cbrd=1, category="Dairy"
                    )
                )
        self.db.commit()

    def tearDown(self):
        # Other test files share this database in one run, and not all of them clear births.
        self._clear()
        self.db.commit()
        self.db.close()

    def _clear(self):
        for model in (
            AppSetting,
            CowEvent,
            HerdBirth,
            HerdInventory,
            StockAccrualFreeze,
            StockAccrualPage,
            StockAccrualSnapshot,
            StockDcompCount,
            StockOpeningBaseline,
            StockPurchaseAnimal,
        ):
            self.db.execute(delete(model))

    def _rebuild(self, today: dt.date, farm: str = "ALH") -> dict[str, dict[str, dict]]:
        """Rebuild on that day, and return each age band's page rows by month."""
        with mock.patch.object(stock_accruals, "_uk_today", return_value=today):
            stock_accruals.rebuild_stock_accrual_snapshots(self.db)
            self.db.commit()
            found = {}
            for group in ("ys_0_12", "ys_12_plus"):
                report = stock_accruals.build_stock_accruals_report(
                    self.db, farms=[farm], stock_group=group,
                    month_from=dt.date(2026, 11, 1), month_to=today,
                )
                found[group] = {row["month_start"]: row for row in report["rows"]}
        for month, older in found["ys_12_plus"].items():
            younger = found["ys_0_12"][month]
            self.assertEqual(younger["turned_12"], -older["turned_12"])
            for row in (younger, older):
                self.assertEqual(
                    row["opening"] - row["sales_total"] - row["deaths"] + row["births"]
                    + row["calvings"] + row["purchases"] + row["turned_12"],
                    row["closing"],
                )
        return found

    def test_the_current_month_counts_up_to_today_on_every_farm(self):
        for farm in ("ALH", "SFR"):
            for day, turned in ((1, 0), (4, 0), (5, 1), (19, 1), (20, 2), (30, 2)):
                with self.subTest(farm=farm, day=day):
                    rows = self._rebuild(dt.date(2027, 1, day), farm)
                    self.assertEqual(rows["ys_12_plus"][JAN]["turned_12"], turned)
                    self.assertEqual(rows["ys_12_plus"][JAN]["closing"], 3 + turned)
                    self.assertEqual(rows["ys_0_12"][JAN]["closing"], 4 - turned)

    def test_a_birthday_on_the_1st_joins_the_month_before_once_it_has_come(self):
        last_day = self._rebuild(dt.date(2027, 1, 31))
        self.assertEqual(last_day["ys_12_plus"][JAN]["turned_12"], 2)
        self.assertEqual(last_day["ys_12_plus"][JAN]["closing"], 5)

        next_day = self._rebuild(dt.date(2027, 2, 1))
        self.assertEqual(next_day["ys_12_plus"][JAN]["turned_12"], 3)
        self.assertEqual(next_day["ys_12_plus"][JAN]["closing"], 6)
        self.assertEqual(next_day["ys_12_plus"]["2027-02-01"]["turned_12"], 0)

    def test_months_that_have_ended_stay_the_same_on_every_later_day(self):
        first = self._rebuild(dt.date(2027, 1, 1))
        self.assertEqual(first["ys_12_plus"][NOV]["turned_12"], 1)
        # 10 December, and 1 January by the rule for the 1st.
        self.assertEqual(first["ys_12_plus"][DEC]["turned_12"], 2)
        for today in (dt.date(2027, 1, 20), dt.date(2027, 1, 31), dt.date(2027, 2, 1)):
            later = self._rebuild(today)
            for group in ("ys_0_12", "ys_12_plus"):
                for month in (NOV, DEC):
                    for field in ("opening", "turned_12", "closing"):
                        self.assertEqual(later[group][month][field], first[group][month][field])

    def test_today_is_the_date_in_the_uk(self):
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return dt.datetime(2027, 6, 30, 23, 30, tzinfo=dt.timezone.utc).astimezone(tz)

        with mock.patch.object(stock_accruals.dt, "datetime", Clock):
            self.assertEqual(stock_accruals._uk_today(), dt.date(2027, 7, 1))


if __name__ == "__main__":
    unittest.main()
