"""BNAME changes between ALH and BNK count once, and earlier events stay put."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="stock-bname-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import delete, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from services.database import (  # noqa: E402
    AppSetting,
    CowEvent,
    HerdInventory,
    StockBnameFarm,
    StockBnameTransfer,
    get_engine,
    init_db,
)
from services.stock_accruals import (  # noqa: E402
    _fetch_event_count_by_month,
    _fetch_purchase_sources_by_month,
    _fetch_purchases_by_month,
    _fetch_sales_by_month,
    _inventory_count,
    build_stock_accruals_report,
    rebuild_stock_accrual_snapshots,
)
from services.stock_bname_transfers import (  # noqa: E402
    DECEMBER_CORRECTION_SETTING,
    DECEMBER_CORRECTION_TAGS,
    record_bname_transfers,
)

IMPORT_DAY = dt.date(2027, 1, 1)
MOVE_DAY = dt.date(2026, 12, 29)
FRESH_DAY = dt.date(2026, 12, 10)


class StockBnameTransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.db = Session(get_engine())
        for model in (CowEvent, HerdInventory, StockBnameFarm, StockBnameTransfer):
            self.db.execute(delete(model))
        self.db.execute(delete(AppSetting).where(AppSetting.key == DECEMBER_CORRECTION_SETTING))
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _animal(self, farm: str, etag: str, *, lact: float = 0, bdat: dt.date | None = None) -> None:
        self.db.add(
            HerdInventory(
                farm=farm,
                category="Youngstock" if lact == 0 else "Dairy",
                gender="Female",
                cow_id=etag[-4:],
                etag=etag,
                lact=lact,
                bdat=bdat or dt.date(2024, 6, 1),
                cbrd=1,
            )
        )
        self.db.commit()

    def _event(self, farm: str, etag: str, event: str, day: dt.date, *, lact: int = 0) -> None:
        self.db.add(
            CowEvent(
                farm=farm,
                etag=etag,
                cow_id=etag[-4:],
                event=event,
                event_date=day,
                lact=lact,
                gndr="F",
                cbrd=1,
                bdat=dt.date(2024, 6, 1),
            )
        )
        self.db.commit()

    def _transfers(self) -> list[StockBnameTransfer]:
        return list(self.db.scalars(select(StockBnameTransfer)).all())

    def test_first_import_saves_farms_and_does_not_invent_a_transfer(self):
        etag = "UK161195130735"
        self._animal("BNK", etag, lact=1)
        self._event("ALH", etag, "BRED", dt.date(2026, 6, 1))
        self._event("BNK", etag, "FRESH", FRESH_DAY, lact=1)
        self._event("BNK", etag, "MOVE", MOVE_DAY, lact=1)
        result = record_bname_transfers(self.db, import_day=IMPORT_DAY)
        self.db.commit()
        self.assertTrue(result["first_import"])
        self.assertEqual(result["recorded"], 0)
        self.assertEqual(self._transfers(), [])

    def test_ordinary_bnk_fresh_is_not_a_late_transfer(self):
        etag = "UK000000000001"
        self._animal("BNK", etag, lact=1)
        self._event("ALH", etag, "BRED", dt.date(2026, 5, 1))
        self._event("BNK", etag, "FRESH", dt.date(2026, 11, 4), lact=1)
        self._event("BNK", etag, "MOVE", dt.date(2026, 11, 6), lact=1)
        record_bname_transfers(self.db, import_day=dt.date(2026, 12, 21))
        self.db.commit()
        record_bname_transfers(self.db, import_day=IMPORT_DAY)
        self.db.commit()
        self.assertEqual(self._transfers(), [])

    def test_bname_change_with_no_move_counts_once_on_the_import_date(self):
        etag = "UK000000000002"
        self._animal("ALH", etag)
        record_bname_transfers(self.db, import_day=dt.date(2026, 12, 21))
        self.db.commit()

        animal = self.db.scalar(select(HerdInventory).where(HerdInventory.etag == etag))
        animal.farm = "BNK"
        self.db.commit()
        record_bname_transfers(self.db, import_day=IMPORT_DAY)
        self.db.commit()
        record_bname_transfers(self.db, import_day=IMPORT_DAY)
        self.db.commit()

        rows = self._transfers()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].from_farm, "ALH")
        self.assertEqual(rows[0].to_farm, "BNK")
        self.assertEqual(rows[0].transfer_date, IMPORT_DAY)
        self.assertEqual(rows[0].dated_by, "import")
        self.assertEqual(rows[0].stock_group, "ys_12_plus")

        sales = _fetch_sales_by_month(
            self.db,
            farm="ALH",
            stock_group="ys_12_plus",
            month_from=dt.date(2027, 1, 1),
            month_to=dt.date(2027, 1, 31),
        )
        purchases = _fetch_purchases_by_month(
            self.db,
            farm="BNK",
            stock_group="ys_12_plus",
            month_from=dt.date(2027, 1, 1),
            month_to=dt.date(2027, 1, 31),
        )
        sources = _fetch_purchase_sources_by_month(
            self.db,
            farms=["BNK"],
            stock_group="ys_12_plus",
            month_from=dt.date(2027, 1, 1),
            month_to=dt.date(2027, 1, 31),
        )
        self.assertEqual(sales[(2027, 1)]["Transfer"], 1)
        self.assertEqual(purchases[(2027, 1)], 1)
        self.assertEqual(sources[(2027, 1)]["ALH"], 1)

    def test_move_dates_the_transfer_and_the_return_counts_the_other_way(self):
        etag = "UK000000000003"
        self._animal("ALH", etag, lact=1)
        record_bname_transfers(self.db, import_day=dt.date(2026, 12, 21))
        self.db.commit()

        animal = self.db.scalar(select(HerdInventory).where(HerdInventory.etag == etag))
        animal.farm = "BNK"
        self._event("BNK", etag, "MOVE", MOVE_DAY, lact=1)
        self.db.commit()
        record_bname_transfers(self.db, import_day=IMPORT_DAY)
        self.db.commit()

        animal = self.db.scalar(select(HerdInventory).where(HerdInventory.etag == etag))
        animal.farm = "ALH"
        self._event("ALH", etag, "MOVE", dt.date(2027, 1, 8), lact=1)
        self.db.commit()
        record_bname_transfers(self.db, import_day=dt.date(2027, 1, 9))
        self.db.commit()

        rows = sorted(self._transfers(), key=lambda row: row.transfer_date)
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0].from_farm, rows[0].to_farm, rows[0].transfer_date), ("ALH", "BNK", MOVE_DAY))
        self.assertEqual(rows[0].dated_by, "move")
        self.assertEqual(rows[0].stock_group, "cows")
        self.assertEqual((rows[1].from_farm, rows[1].to_farm, rows[1].transfer_date), ("BNK", "ALH", dt.date(2027, 1, 8)))

    def test_earlier_event_stays_on_the_farm_she_was_on(self):
        etag = "UK000000000004"
        self._animal("ALH", etag)
        self._event("ALH", etag, "FRESH", FRESH_DAY, lact=1)
        record_bname_transfers(self.db, import_day=dt.date(2026, 12, 21))
        self.db.commit()

        animal = self.db.scalar(select(HerdInventory).where(HerdInventory.etag == etag))
        animal.farm = "BNK"
        fresh = self.db.scalar(select(CowEvent).where(CowEvent.etag == etag))
        fresh.farm = "BNK"
        self._event("BNK", etag, "MOVE", MOVE_DAY, lact=1)
        self.db.commit()
        record_bname_transfers(self.db, import_day=IMPORT_DAY)
        self.db.commit()

        alh = _fetch_event_count_by_month(
            self.db,
            farm="ALH",
            stock_group="ys_12_plus",
            event_type="FRESH",
            month_from=dt.date(2026, 12, 1),
            month_to=dt.date(2026, 12, 31),
            lact_filter="fresh_heifers",
        )
        bnk = _fetch_event_count_by_month(
            self.db,
            farm="BNK",
            stock_group="ys_12_plus",
            event_type="FRESH",
            month_from=dt.date(2026, 12, 1),
            month_to=dt.date(2026, 12, 31),
            lact_filter="fresh_heifers",
        )
        self.assertEqual(alh.get((2026, 12)), 1)
        self.assertIsNone(bnk.get((2026, 12)))
        stored = self.db.scalar(select(CowEvent.farm).where(CowEvent.event == "FRESH"))
        self.assertEqual(stored, "BNK")
        self.assertEqual(self.db.scalar(select(func.count()).select_from(StockBnameTransfer)), 1)

    def _known_animal(self, tag: str, *, farm: str = "BNK", move: bool = True) -> None:
        self.db.add(
            HerdInventory(
                farm=farm,
                category="Dairy",
                gender="Female",
                cow_id=tag[-4:],
                etag=tag,
                lact=1,
                bdat=dt.date(2024, 6, 1),
                cbrd=1,
            )
        )
        self.db.add(
            CowEvent(
                farm="ALH",
                etag=tag,
                cow_id=tag[-4:],
                event="BRED",
                event_date=dt.date(2026, 6, 1),
                lact=0,
                gndr="F",
                cbrd=1,
                bdat=dt.date(2024, 6, 1),
            )
        )
        self.db.add(
            CowEvent(
                farm="BNK",
                etag=tag,
                cow_id=tag[-4:],
                event="FRESH",
                event_date=FRESH_DAY,
                lact=1,
                gndr="F",
                cbrd=1,
                bdat=dt.date(2024, 6, 1),
            )
        )
        if move:
            self.db.add(
                CowEvent(
                    farm="BNK",
                    etag=tag,
                    cow_id=tag[-4:],
                    event="MOVE",
                    event_date=MOVE_DAY,
                    lact=1,
                    gndr="F",
                    cbrd=1,
                    bdat=dt.date(2024, 6, 1),
                    remark="F001T090",
                )
            )
        self.db.commit()

    def test_known_december_animals_are_corrected_once(self):
        tag = DECEMBER_CORRECTION_TAGS[0]
        self._known_animal(tag)
        record_bname_transfers(self.db, import_day=IMPORT_DAY)
        self.db.commit()
        record_bname_transfers(self.db, import_day=IMPORT_DAY)
        self.db.commit()

        rows = self._transfers()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].etag, tag)
        self.assertEqual(rows[0].from_farm, "ALH")
        self.assertEqual(rows[0].to_farm, "BNK")
        self.assertEqual(rows[0].transfer_date, MOVE_DAY)
        self.assertEqual(rows[0].stock_group, "cows")
        self.assertEqual(rows[0].dated_by, "known")

        fresh_alh = _fetch_event_count_by_month(
            self.db,
            farm="ALH",
            stock_group="ys_12_plus",
            event_type="FRESH",
            month_from=dt.date(2026, 12, 1),
            month_to=dt.date(2026, 12, 31),
            lact_filter="fresh_heifers",
        )
        fresh_bnk = _fetch_event_count_by_month(
            self.db,
            farm="BNK",
            stock_group="ys_12_plus",
            event_type="FRESH",
            month_from=dt.date(2026, 12, 1),
            month_to=dt.date(2026, 12, 31),
            lact_filter="fresh_heifers",
        )
        sources = _fetch_purchase_sources_by_month(
            self.db,
            farms=["BNK"],
            stock_group="cows",
            month_from=dt.date(2026, 12, 1),
            month_to=dt.date(2026, 12, 31),
        )
        self.assertEqual(fresh_alh.get((2026, 12)), 1)
        self.assertIsNone(fresh_bnk.get((2026, 12)))
        self.assertEqual(sources[(2026, 12)]["ALH"], 1)

    def test_first_rebuild_closes_on_the_corrected_farm(self):
        tag = DECEMBER_CORRECTION_TAGS[2]
        self._known_animal(tag)
        animal = self.db.scalar(select(HerdInventory).where(HerdInventory.etag == tag))
        animal.import_timestamp = dt.datetime(2027, 1, 1, 6, 0, tzinfo=dt.timezone.utc)
        self.db.commit()
        rebuild_stock_accrual_snapshots(self.db)
        self.db.commit()
        report = build_stock_accruals_report(
            self.db,
            farms=["BNK"],
            stock_group="ys_12_plus",
            month_from=dt.date(2026, 12, 1),
            month_to=dt.date(2026, 12, 1),
        )
        december = next(row for row in report["rows"] if row["month_start"].startswith("2026-12"))
        self.assertEqual(december["calvings"], 0)
        self.assertEqual(december["closing"], _inventory_count(self.db, "BNK", "ys_12_plus"))

    def test_known_correction_skips_an_animal_whose_records_do_not_fit(self):
        tag = DECEMBER_CORRECTION_TAGS[1]
        self._known_animal(tag, move=False)
        with self.assertLogs("services.stock_bname_transfers", level="INFO") as logged:
            record_bname_transfers(self.db, import_day=IMPORT_DAY)
            self.db.commit()
        self.assertEqual(self._transfers(), [])
        self.assertTrue(any(tag in line and "skipped" in line for line in logged.output))
        record_bname_transfers(self.db, import_day=IMPORT_DAY)
        self.db.commit()
        self.assertEqual(self._transfers(), [])
