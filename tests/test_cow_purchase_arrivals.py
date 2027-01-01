"""Cow purchases for arrivals who are cows now and did not freshen after entry."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="cow-purchase-arrivals-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from services.database import (  # noqa: E402
    STOCK_GROUP_COWS,
    STOCK_GROUP_YOUNGSTOCK,
    CowEvent,
    StockPurchaseAnimal,
    get_engine,
    init_db,
)
from services.herd_events_import import _import_events_from_path  # noqa: E402
from services.stock_purchase_derivation import (  # noqa: E402
    classify_purchase_stock_group,
    rebuild_stock_purchases,
)


class CowPurchaseClassifyTests(unittest.TestCase):
    def test_cow_now_with_fresh_before_entry_is_a_cow_purchase(self):
        group = classify_purchase_stock_group(
            0,
            1,
            "F",
            edat=dt.date(2026, 12, 2),
            fdat=dt.date(2026, 11, 11),
            min_lact=0,
            max_lact=1,
            fresh_on_or_after_entry=False,
        )
        self.assertEqual(group, STOCK_GROUP_COWS)

    def test_heifer_who_calves_after_entry_stays_youngstock(self):
        group = classify_purchase_stock_group(
            0,
            1,
            "F",
            edat=dt.date(2026, 12, 2),
            fdat=dt.date(2026, 12, 20),
            min_lact=0,
            max_lact=1,
            fresh_on_or_after_entry=True,
        )
        self.assertEqual(group, STOCK_GROUP_YOUNGSTOCK)

    def test_cow_who_calves_again_after_entry_stays_a_cow_purchase(self):
        group = classify_purchase_stock_group(
            2,
            1,
            "F",
            edat=dt.date(2026, 12, 2),
            fdat=dt.date(2026, 6, 1),
            min_lact=2,
            max_lact=3,
            fresh_on_or_after_entry=True,
        )
        self.assertEqual(group, STOCK_GROUP_COWS)


class CowPurchaseImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.db = Session(get_engine())
        self.db.execute(delete(CowEvent))
        self.db.execute(delete(StockPurchaseAnimal))
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _write_events(self, body: str) -> str:
        handle = tempfile.NamedTemporaryFile(
            prefix="sfr-events-", suffix=".csv", delete=False, mode="w", encoding="windows-1252"
        )
        handle.write(
            "ID,ETAG,BDAT,FDAT,LACT,CBRD,GNDR,EDAT,Event,Date,Remark\n" + body
        )
        handle.close()
        self.addCleanup(lambda: os.path.exists(handle.name) and os.unlink(handle.name))
        return handle.name

    def test_pre_entry_move_is_kept_when_no_later_event_remains(self):
        path = self._write_events(
            "3287,UK181100603287,01/01/2023,03/12/2026,1,1,F,23/12/2026,MOVE,17/12/2026,PEN\n"
            "914,UK000000000914,01/01/2024,,0,1,F,02/12/2026,MOVE,20/11/2026,PEN\n"
            "914,UK000000000914,01/01/2024,20/12/2026,1,1,F,02/12/2026,FRESH,20/12/2026,\n"
            "100,UK000000000100,01/01/2022,01/06/2026,2,1,F,01/01/2022,FRESH,10/11/2026,\n"
        )
        _import_events_from_path(
            self.db, path, "SFR", dt.datetime(2027, 1, 1, tzinfo=dt.timezone.utc)
        )
        self.db.commit()
        events = list(self.db.scalars(select(CowEvent).order_by(CowEvent.cow_id, CowEvent.event_date)))
        by_cow = {}
        for row in events:
            by_cow.setdefault(row.cow_id, []).append(row.event)
        self.assertEqual(by_cow.get("3287"), ["MOVE"])
        self.assertEqual(by_cow.get("914"), ["FRESH"])
        self.assertEqual(by_cow.get("100"), ["FRESH"])

        rebuild_stock_purchases(self.db)
        self.db.commit()
        purchases = {
            row.etag: row.stock_group
            for row in self.db.scalars(select(StockPurchaseAnimal))
        }
        self.assertEqual(purchases["UK181100603287"], STOCK_GROUP_COWS)
        self.assertEqual(purchases["UK000000000914"], STOCK_GROUP_YOUNGSTOCK)
        self.assertNotIn("UK000000000100", purchases)
