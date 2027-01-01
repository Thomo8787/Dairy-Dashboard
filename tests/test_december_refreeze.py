"""Dec-26 is frozen again once, so it holds the arrivals the corrected rules count."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="december-refreeze-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from services import stock_accruals  # noqa: E402
from services.database import (  # noqa: E402
    AppSetting,
    CowEvent,
    HerdInventory,
    StockAccrualFreeze,
    StockAccrualFreezeCopy,
    StockAccrualPage,
    StockAccrualSnapshot,
    StockDcompCount,
    StockOpeningBaseline,
    StockPurchaseAnimal,
    get_engine,
    init_db,
)
from services.stock_accruals import (  # noqa: E402
    REFREEZE_SETTING,
    build_stock_accruals_report,
    capture_stock_dcomp,
    rebuild_stock_accrual_snapshots,
    rebuild_stock_purchases,
    undo_december_refreeze,
)

NOV = dt.date(2026, 11, 1)
DEC = dt.date(2026, 12, 1)
JAN = dt.date(2027, 1, 1)


class DecemberRefreezeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.db = Session(get_engine())
        for model in (
            AppSetting,
            CowEvent,
            HerdInventory,
            StockAccrualFreeze,
            StockAccrualFreezeCopy,
            StockAccrualPage,
            StockAccrualSnapshot,
            StockDcompCount,
            StockOpeningBaseline,
            StockPurchaseAnimal,
        ):
            self.db.execute(delete(model))
        self.db.commit()
        for farm in ("COF", "SFR"):
            self._freeze_november_and_december(farm)

    def tearDown(self):
        self.db.close()

    def _event(self, farm: str, etag: str, event: str, day: dt.date, **extra) -> None:
        values = dict(
            farm=farm,
            etag=f"{farm}{etag}",
            cow_id=etag,
            event=event,
            event_date=day,
            lact=2,
            gndr="F",
            cbrd=1,
            bdat=dt.date(2021, 1, 1),
            edat=dt.date(2021, 1, 1),
            remark="",
        )
        values.update(extra)
        self.db.add(CowEvent(**values))
        self.db.commit()

    def _rebuild(self) -> dict:
        rebuild_stock_purchases(self.db)
        result = rebuild_stock_accrual_snapshots(self.db)
        self.db.commit()
        return result

    def _freeze_november_and_december(self, farm: str) -> None:
        """Freeze both months as production did, then find missed arrivals in each."""
        self.db.add_all(
            HerdInventory(
                farm=farm, category="Dairy", gender="Female", cow_id=f"C{n}", etag=f"{farm}C{n}"
            )
            for n in range(50)
        )
        self._event(farm, "S1", "SOLD", dt.date(2026, 11, 5), remark="CULL")
        self._event(farm, "S2", "SOLD", dt.date(2026, 12, 5), remark="CULL")
        with patch.object(stock_accruals, "_refreeze_december_once", return_value={}):
            capture_stock_dcomp(self.db, [farm], DEC)
            self._rebuild()
            capture_stock_dcomp(self.db, [farm], JAN)
            self._rebuild()
        self._event(farm, "A1", "MOVE", dt.date(2026, 11, 20), edat=dt.date(2026, 11, 20))
        self._event(farm, "A2", "MOVE", dt.date(2026, 12, 20), edat=dt.date(2026, 12, 20))

    def _rows(self, farm: str) -> dict[dt.date, dict]:
        report = build_stock_accruals_report(self.db, farms=[farm], stock_group="cows")
        return {dt.date.fromisoformat(row["month_start"]): row for row in report["rows"]}

    def _freeze(self, farm: str, month: dt.date, group: str = "cows") -> dict:
        freeze = self.db.scalars(
            select(StockAccrualFreeze)
            .where(StockAccrualFreeze.farm == farm)
            .where(StockAccrualFreeze.stock_group == group)
            .where(StockAccrualFreeze.month_start == month)
        ).one()
        self.db.refresh(freeze)
        return {
            column.name: getattr(freeze, column.name) for column in StockAccrualFreeze.__table__.columns
        }

    def _rebuild_without_refreeze(self) -> dict[str, dict[dt.date, dict]]:
        with patch.object(stock_accruals, "_refreeze_december_once", return_value={}):
            self._rebuild()
        return {farm: self._rows(farm) for farm in ("COF", "SFR")}

    def test_december_takes_the_recount_and_nothing_else_changes(self):
        before = self._rebuild_without_refreeze()["COF"]
        november = self._freeze("COF", NOV)
        self.assertEqual(before[DEC]["closing"] - before[DEC]["frozen_closing"], 2)

        self._rebuild()
        after = self._rows("COF")
        december = after[DEC]
        self.assertEqual(december["late_events"], [])
        self.assertEqual(december["adjustment"], 0)
        self.assertEqual(december["frozen_closing"], december["closing"])
        for field in ("opening", "sales_total", "purchases", "purchase_sources", "closing", "sales"):
            self.assertEqual(december["frozen_figures"][field], december[field], field)
            self.assertEqual(december[field], before[DEC][field], field)
        self.assertEqual(december["frozen_dcomp"], before[DEC]["frozen_dcomp"])
        self.assertEqual(after[JAN]["opening"], before[JAN]["opening"])
        self.assertEqual(after[JAN]["closing"], before[JAN]["closing"])
        self.assertEqual(self._freeze("COF", NOV), november)
        self.assertEqual(after[NOV], before[NOV])
        self.assertEqual(len(after[NOV]["late_events"]), 1)

    def test_december_opens_on_the_corrected_november_not_its_saved_opening(self):
        self._event("COF", "S0", "SOLD", dt.date(2026, 10, 5), remark="CULL")
        november = self.db.scalars(
            select(StockAccrualFreeze)
            .where(StockAccrualFreeze.farm == "COF")
            .where(StockAccrualFreeze.stock_group == "cows")
            .where(StockAccrualFreeze.month_start == NOV)
        ).one()
        # Six animals were already in November's Opening when it was saved.
        november.opening_count += 6
        self.db.commit()
        self._rebuild()

        rows = self._rows("COF")
        self.assertEqual(rows[NOV]["opening"], rows[dt.date(2026, 10, 1)]["closing"])
        self.assertEqual(rows[DEC]["frozen_figures"]["opening"], rows[NOV]["closing"])
        self.assertEqual(rows[DEC]["frozen_closing"], rows[DEC]["closing"])
        self.assertEqual(rows[DEC]["closing"], rows[DEC]["dcomp"])
        self.assertEqual(rows[DEC]["adjustment"], 0)

    def test_a_later_december_change_is_late_and_is_not_absorbed(self):
        self._rebuild()
        frozen = self._rows("COF")[DEC]["frozen_closing"]
        self._event("COF", "S3", "SOLD", dt.date(2026, 12, 28), remark="CULL")
        self.assertEqual(self._rebuild()["refreeze"], {"done": [], "failed": []})
        december = self._rows("COF")[DEC]
        self.assertEqual(december["frozen_closing"], frozen)
        self.assertEqual(december["closing"], frozen - 1)
        self.assertEqual([e["cow_id"] for e in december["late_events"]], ["S3"])

    def test_a_failure_partway_keeps_that_farms_old_freeze_and_is_tried_again(self):
        groups = list(stock_accruals.STOCK_GROUP_OPTIONS)
        before = self._rebuild_without_refreeze()
        old = [self._freeze("COF", DEC, group) for group in groups]
        fill = stock_accruals._fill_freeze

        def fail_on_last_cof_group(freeze, **kwargs):
            if freeze.farm == "COF" and freeze.stock_group == groups[-1]:
                raise RuntimeError("stopped partway")
            fill(freeze, **kwargs)

        with (
            patch.object(stock_accruals, "_fill_freeze", fail_on_last_cof_group),
            self.assertLogs(stock_accruals.logger, "ERROR"),
        ):
            result = self._rebuild()["refreeze"]
        self.assertEqual(result["failed"], ["COF"])
        self.assertIn("SFR", result["done"])
        self.assertEqual([self._freeze("COF", DEC, group) for group in groups], old)
        self.assertEqual(self._rows("COF"), before["COF"])
        self.assertEqual(self._rows("SFR")[DEC]["late_events"], [])
        copied = self.db.scalars(select(StockAccrualFreezeCopy.farm).distinct()).all()
        self.assertEqual(copied, ["SFR"])
        self.assertIsNone(
            self.db.scalar(select(AppSetting).where(AppSetting.key == f"{REFREEZE_SETTING}.COF"))
        )

        self.assertEqual(self._rebuild()["refreeze"], {"done": ["COF"], "failed": []})
        self.assertEqual(self._rows("COF")[DEC]["late_events"], [])

    def test_undo_puts_december_back_and_it_is_not_refrozen(self):
        before = self._rebuild_without_refreeze()["COF"]
        old = self._freeze("COF", DEC)
        self._rebuild()
        self.assertNotEqual(self._freeze("COF", DEC), old)
        restored = undo_december_refreeze(self.db)
        self.db.commit()
        self.assertEqual(restored, 2 * len(stock_accruals.STOCK_GROUP_OPTIONS))
        self.assertEqual(self._freeze("COF", DEC), old)
        self.assertEqual(self._rows("COF"), before)
        self._rebuild()
        self.assertEqual(self._freeze("COF", DEC), old)


if __name__ == "__main__":
    unittest.main()
