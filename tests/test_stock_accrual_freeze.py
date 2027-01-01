"""Stock Accruals month-end freeze: the closed month keeps its figures once DComp is counted."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="stock-accrual-freeze-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from services.database import (  # noqa: E402
    AppSetting,
    CowEvent,
    HerdBirth,
    HerdInventory,
    StockAccrualEventAdjustment,
    StockAccrualFreeze,
    StockAccrualPage,
    StockAccrualSnapshot,
    StockDcompAnimal,
    StockDcompCopy,
    StockDcompCount,
    StockOpeningBaseline,
    StockPurchaseAnimal,
    get_engine,
    init_db,
)
from services.stock_accruals import (  # noqa: E402
    ACCRUAL_LOGIC_SETTING,
    ACCRUAL_LOGIC_VERSION,
    FREEZE_BACKFILLED,
    FREEZE_FROZEN,
    _merge_farm_rows,
    build_stock_accruals_report,
    capture_stock_dcomp,
    rebuild_stock_accrual_snapshots,
)

TODAY = dt.date.today()
THIS_MONTH = TODAY.replace(day=1)
CLOSED = (THIS_MONTH - dt.timedelta(days=1)).replace(day=1)


def _in_closed(day: int) -> dt.date:
    return CLOSED.replace(day=day)


class StockAccrualFreezeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.db = Session(get_engine())
        for model in (
            CowEvent,
            HerdBirth,
            HerdInventory,
            StockAccrualEventAdjustment,
            StockAccrualFreeze,
            StockAccrualPage,
            StockAccrualSnapshot,
            StockDcompAnimal,
            StockDcompCopy,
            StockDcompCount,
            StockOpeningBaseline,
            StockPurchaseAnimal,
        ):
            self.db.execute(delete(model))
        self.db.execute(delete(AppSetting).where(AppSetting.key == ACCRUAL_LOGIC_SETTING))
        self.db.add(AppSetting(key=ACCRUAL_LOGIC_SETTING, value=ACCRUAL_LOGIC_VERSION))
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _cows(self, farm: str, count: int, prefix: str = "C") -> None:
        self.db.add_all(
            HerdInventory(
                farm=farm,
                category="Dairy",
                gender="Female",
                cow_id=f"{prefix}{n}",
                etag=f"UK{farm}{prefix}{n:04d}",
            )
            for n in range(count)
        )
        self.db.commit()

    def _event(self, farm: str, etag: str, event: str, day: dt.date, **extra) -> CowEvent:
        values = dict(
            farm=farm,
            etag=etag,
            cow_id=etag[-4:],
            event=event,
            event_date=day,
            lact=2,
            gndr="F",
            cbrd=1,
            bdat=dt.date(2021, 1, 1),
            remark="",
        )
        values.update(extra)
        row = CowEvent(**values)
        self.db.add(row)
        self.db.commit()
        return row

    def _rebuild(self) -> None:
        rebuild_stock_accrual_snapshots(self.db)
        self.db.commit()

    def _report(self, farms: list[str]) -> dict[str, dict]:
        report = build_stock_accruals_report(
            self.db,
            farms=farms,
            stock_group="cows",
            month_from=CLOSED,
            month_to=THIS_MONTH,
        )
        return {row["month_start"]: row for row in report["rows"]}

    def _alh_closed_month(self) -> None:
        """100 cows on the 1st. The closed month: 2 culls, 1 death, 4 fresh heifers."""
        self._cows("ALH", 100)
        self._event("ALH", "UKS1", "SOLD", _in_closed(5), remark="CULL")
        self._event("ALH", "UKS2", "SOLD", _in_closed(6), remark="CULL")
        self._event("ALH", "UKD1", "DIED", _in_closed(7))
        for n in range(4):
            self._event("ALH", f"UKF{n}", "FRESH", _in_closed(10 + n), lact=1)
        self._rebuild()
        capture_stock_dcomp(self.db, ["ALH"], THIS_MONTH)
        self.db.commit()
        self._rebuild()

    def test_month_is_frozen_when_dcomp_is_counted(self):
        self._alh_closed_month()

        freeze = self.db.scalar(
            select(StockAccrualFreeze).where(
                StockAccrualFreeze.farm == "ALH",
                StockAccrualFreeze.stock_group == "cows",
                StockAccrualFreeze.month_start == CLOSED,
            )
        )
        self.assertEqual(freeze.status, FREEZE_FROZEN)
        self.assertEqual(freeze.opening_count, 99)
        self.assertEqual(freeze.sales_total, 2)
        self.assertEqual(freeze.deaths, 1)
        self.assertEqual(freeze.calvings, 4)
        self.assertEqual(freeze.closing_count, 100)
        self.assertEqual(freeze.adjustment, 0)
        self.assertEqual(len(freeze.events["sales"]), 2)
        self.assertEqual(len(freeze.events["calvings"]), 4)

        row = self._report(["ALH"])[CLOSED.isoformat()]
        self.assertTrue(row["frozen"])
        self.assertEqual(row["opening"], 99)
        self.assertEqual(row["sales_total"], 2)
        self.assertEqual(row["deaths"], 1)
        self.assertEqual(row["calvings"], 4)
        self.assertEqual(row["closing"], 100)
        self.assertEqual(row["dcomp"], 100)
        self.assertEqual(row["frozen_closing"], 100)
        self.assertEqual(row["frozen_dcomp"], 100)
        self.assertEqual(row["late_events"], [])

    def test_later_file_on_the_first_keeps_the_first_count(self):
        self._alh_closed_month()
        self.db.execute(delete(HerdInventory).where(HerdInventory.cow_id == "C0"))
        self.db.commit()

        self.assertEqual(capture_stock_dcomp(self.db, ["ALH"], THIS_MONTH), 0)
        self.db.commit()
        count = self.db.scalar(
            select(StockDcompCount.animal_count).where(
                StockDcompCount.farm == "ALH",
                StockDcompCount.stock_group == "cows",
                StockDcompCount.month_start == THIS_MONTH,
            )
        )
        self.assertEqual(count, 100)

    def test_late_events_show_on_the_live_row_and_frozen_columns_keep_the_save(self):
        self._alh_closed_month()

        # A death entered after the 1st but dated in the closed month.
        self._event("ALH", "UKD2", "DIED", _in_closed(20))
        self.db.execute(delete(HerdInventory).where(HerdInventory.cow_id == "C0"))
        # A cull re-coded as a dairy sale to Cherry Orchard.
        sale = self.db.scalar(select(CowEvent).where(CowEvent.etag == "UKS1"))
        sale.remark = "CO"
        self.db.commit()
        self._rebuild()

        rows = self._report(["ALH"])
        closed = rows[CLOSED.isoformat()]
        self.assertTrue(closed["frozen"])
        self.assertEqual(closed["opening"], 99)
        self.assertEqual(closed["deaths"], 2)
        self.assertEqual(closed["sales"]["CULL"], 1)
        self.assertEqual(closed["sales"]["Dairy"], 1)
        self.assertEqual(closed["dairy_destinations"], {"COF": 1})
        self.assertEqual(closed["closing"], 99)
        self.assertEqual(
            closed["closing"],
            closed["opening"] - closed["sales_total"] - closed["deaths"] + closed["calvings"],
        )
        self.assertEqual(closed["dcomp"], 100)
        self.assertEqual(closed["frozen_closing"], 100)
        self.assertEqual(closed["frozen_dcomp"], 100)
        self.assertEqual(closed["frozen_figures"]["deaths"], 1)
        self.assertEqual(closed["frozen_figures"]["sales"]["CULL"], 2)
        self.assertEqual(closed["frozen_figures"]["closing"], 100)

        late = {(e["column"], e["etag"], e.get("reason"), e["change"]) for e in closed["late_events"]}
        self.assertEqual(
            late,
            {
                ("deaths", "UKD2", None, 1),
                ("sales", "UKS1", "CULL", -1),
                ("sales", "UKS1", "Dairy", 1),
            },
        )

        current = rows[THIS_MONTH.isoformat()]
        self.assertFalse(current["frozen"])
        self.assertEqual(current["opening"], 99)
        self.assertEqual(current["closing"], 99)
        self.assertIsNone(current.get("frozen_closing"))
        self.assertIsNone(current.get("frozen_dcomp"))

    def test_month_counted_before_freezing_existed_is_backfilled_from_dcomp(self):
        self._cows("SFR", 50)
        self._event("SFR", "UKX1", "SOLD", _in_closed(3), remark="CULL")
        self._rebuild()
        # The 1st's count was saved before freezes existed, and four late exits
        # since then have pulled the live Closing below it.
        self.db.add(
            StockDcompCount(
                farm="SFR",
                stock_group="cows",
                month_start=THIS_MONTH,
                animal_count=53,
                captured_at=dt.datetime.now(dt.timezone.utc),
            )
        )
        self.db.commit()
        self._rebuild()

        freeze = self.db.scalar(
            select(StockAccrualFreeze).where(
                StockAccrualFreeze.farm == "SFR",
                StockAccrualFreeze.month_start == CLOSED,
                StockAccrualFreeze.stock_group == "cows",
            )
        )
        self.assertEqual(freeze.status, FREEZE_BACKFILLED)
        self.assertEqual(freeze.opening_count, 51)
        self.assertEqual(freeze.sales_total, 1)
        self.assertEqual(freeze.closing_count, 53)
        self.assertEqual(freeze.adjustment, 3)

        rows = self._report(["SFR"])
        closed = rows[CLOSED.isoformat()]
        self.assertEqual(closed["closing"], 50)
        self.assertEqual(closed["dcomp"], 53)
        self.assertEqual(closed["frozen_closing"], 53)
        self.assertEqual(closed["frozen_dcomp"], 53)
        self.assertEqual(closed["adjustment"], 3)
        self.assertEqual(rows[THIS_MONTH.isoformat()]["opening"], 50)
        self.assertIsNone(rows[THIS_MONTH.isoformat()].get("frozen_closing"))

        # Rebuilding again leaves the backfill alone.
        self._rebuild()
        self.db.expire_all()
        self.assertEqual(
            self.db.scalar(
                select(StockAccrualFreeze.closing_count).where(
                    StockAccrualFreeze.farm == "SFR",
                    StockAccrualFreeze.month_start == CLOSED,
                    StockAccrualFreeze.stock_group == "cows",
                )
            ),
            53,
        )

    def test_next_frozen_month_opens_on_previous_frozen_closing(self):
        self._alh_closed_month()
        freeze = self.db.scalar(
            select(StockAccrualFreeze).where(
                StockAccrualFreeze.farm == "ALH",
                StockAccrualFreeze.stock_group == "cows",
                StockAccrualFreeze.month_start == CLOSED,
            )
        )
        # Pretend the closed month was frozen two short; the month after must follow it.
        freeze.closing_count = 98
        self.db.add(
            StockAccrualFreeze(
                farm="ALH",
                stock_group="cows",
                month_start=THIS_MONTH,
                status="pending",
                adjustment=0,
                requested_at=dt.datetime.now(dt.timezone.utc),
            )
        )
        self.db.commit()
        self._rebuild()

        nxt = self.db.scalar(
            select(StockAccrualFreeze).where(
                StockAccrualFreeze.farm == "ALH",
                StockAccrualFreeze.stock_group == "cows",
                StockAccrualFreeze.month_start == THIS_MONTH,
            )
        )
        self.assertEqual(nxt.status, FREEZE_FROZEN)
        self.assertEqual(nxt.opening_count, 98)
        self.assertEqual(nxt.closing_count, 98)

    def test_first_frozen_month_opens_on_the_closing_before_it(self):
        before = (CLOSED - dt.timedelta(days=1)).replace(day=1)
        self._event("ALH", "UKS0", "SOLD", before.replace(day=5), remark="CULL")
        self._alh_closed_month()
        freeze = self.db.scalar(
            select(StockAccrualFreeze).where(
                StockAccrualFreeze.farm == "ALH",
                StockAccrualFreeze.stock_group == "cows",
                StockAccrualFreeze.month_start == CLOSED,
            )
        )
        # Six animals were already in the Opening when it was saved, and now count as arrivals too.
        freeze.opening_count = 105
        self.db.commit()
        self._rebuild()

        report = build_stock_accruals_report(
            self.db, farms=["ALH"], stock_group="cows", month_from=before, month_to=THIS_MONTH
        )
        rows = {row["month_start"]: row for row in report["rows"]}
        closed = rows[CLOSED.isoformat()]
        self.assertEqual(closed["opening"], rows[before.isoformat()]["closing"])
        self.assertEqual(closed["opening"], 99)
        self.assertEqual(
            closed["closing"],
            closed["opening"] - closed["sales_total"] - closed["deaths"] + closed["calvings"],
        )
        self.assertEqual(closed["closing"], 100)
        self.assertEqual(rows[THIS_MONTH.isoformat()]["opening"], 100)
        self.assertEqual(closed["frozen_closing"], 100)
        self.assertEqual(closed["frozen_dcomp"], 100)
        self.assertEqual(closed["frozen_figures"]["opening"], 105)
        self.db.expire_all()
        self.assertEqual(freeze.opening_count, 105)
        self.assertEqual(freeze.closing_count, 100)

    def test_first_frozen_month_keeps_its_saved_opening_when_no_month_is_before_it(self):
        self._alh_closed_month()
        freeze = self.db.scalar(
            select(StockAccrualFreeze).where(
                StockAccrualFreeze.farm == "ALH",
                StockAccrualFreeze.stock_group == "cows",
                StockAccrualFreeze.month_start == CLOSED,
            )
        )
        freeze.opening_count = 105
        self.db.commit()
        self._rebuild()

        rows = self._report(["ALH"])
        self.assertEqual(rows[CLOSED.isoformat()]["opening"], 105)
        self.assertEqual(rows[THIS_MONTH.isoformat()]["opening"], rows[CLOSED.isoformat()]["closing"])

    def test_two_farms_merge_frozen_and_live_figures(self):
        self._alh_closed_month()
        self._event("ALH", "UKD2", "DIED", _in_closed(20))
        self._rebuild()
        self._cows("SFR", 10)
        self._event("SFR", "UKX9", "SOLD", _in_closed(2), remark="CULL")
        self._rebuild()

        closed = self._report(["ALH", "SFR"])[CLOSED.isoformat()]
        self.assertFalse(closed["frozen"])
        self.assertEqual(closed["frozen_farms"], ["ALH"])
        self.assertEqual(closed["deaths"], 2)
        self.assertEqual(closed["closing"], 109)
        self.assertIsNone(closed.get("frozen_closing"))
        self.assertEqual([e["etag"] for e in closed["late_events"]], ["UKD2"])

    def test_every_group_has_no_late_events_straight_after_freezing(self):
        self._cows("ALH", 5)
        self.db.add_all(
            [
                HerdBirth(farm="ALH", cow_id="B1", etag="UKB1", bdat=_in_closed(4), gndr="F", cbrd=1, category="Dairy"),
                HerdBirth(farm="ALH", cow_id="B2", etag="UKB2", bdat=_in_closed(5), gndr="M", cbrd=1),
                HerdBirth(farm="ALH", cow_id="B3", etag="UKB3", bdat=_in_closed(6), gndr="M", cbrd=120, category="Beef"),
            ]
        )
        self.db.commit()
        self._event("ALH", "UKY1", "SOLD", _in_closed(8), lact=0, bdat=dt.date(2026, 1, 1), remark="CULL")
        self._event("ALH", "UKY2", "DIED", _in_closed(9), lact=0, bdat=dt.date(2025, 1, 1))
        self._event("ALH", "UKY3", "FRESH", _in_closed(11), lact=1, bdat=dt.date(2024, 9, 1))
        self._event("ALH", "UKY4", "SOLD", _in_closed(12), lact=0, gndr="M", cbrd=130, remark="BLADE")
        self._rebuild()
        capture_stock_dcomp(self.db, ["ALH"], THIS_MONTH)
        self.db.commit()
        self._rebuild()

        for group in ("cows", "youngstock", "ys_0_12", "ys_12_plus", "beef", "dairy_bull"):
            report = build_stock_accruals_report(
                self.db, farms=["ALH"], stock_group=group, month_from=CLOSED, month_to=CLOSED
            )
            for row in report["rows"]:
                if row.get("frozen"):
                    self.assertEqual(row["late_events"], [], group)
                    self.assertEqual(row["frozen_closing"], row["closing"], group)
                    self.assertEqual(row["frozen_dcomp"], row["dcomp"], group)

    def test_merge_of_unfrozen_rows_has_no_live_figures(self):
        row = {
            "month_start": CLOSED.isoformat(),
            "event_month": "x",
            "opening": 1,
            "sales": {},
            "dairy_destinations": {},
            "sales_total": 0,
            "deaths": 0,
            "births": 0,
            "calvings": 0,
            "purchases": 0,
            "turned_12": 0,
            "closing": 1,
            "warning": False,
        }
        merged = _merge_farm_rows([[dict(row)], [dict(row)]])
        self.assertEqual(merged[0]["closing"], 2)
        self.assertNotIn("frozen_figures", merged[0])
        self.assertNotIn("frozen_closing", merged[0])

    def test_page_open_keeps_saved_figures_when_logic_version_is_old(self):
        self._alh_closed_month()
        before = self._report(["ALH"])[THIS_MONTH.isoformat()]["closing"]
        setting = self.db.scalar(select(AppSetting).where(AppSetting.key == ACCRUAL_LOGIC_SETTING))
        setting.value = "month-end-freeze-v9"
        page = self.db.scalar(select(StockAccrualPage).where(StockAccrualPage.farm == "ALH"))
        page.logic_version = "month-end-freeze-v9"
        self.db.commit()
        self._cows("ALH", 3, prefix="N")
        self.db.commit()

        report = build_stock_accruals_report(
            self.db, farms=["ALH"], stock_group="cows", month_from=THIS_MONTH, month_to=THIS_MONTH
        )
        self.assertEqual(report["rows"][0]["closing"], before)
        self.assertFalse(report["logic_current"])
        self.assertEqual(
            self.db.scalar(select(AppSetting).where(AppSetting.key == ACCRUAL_LOGIC_SETTING)).value,
            "month-end-freeze-v9",
        )


if __name__ == "__main__":
    unittest.main()
