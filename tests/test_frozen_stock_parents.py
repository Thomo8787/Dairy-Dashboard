"""Frozen stock sires must be Bull Search bulls. A missing dam is still saved."""

from __future__ import annotations

import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="frozen-stock-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import select  # noqa: E402

from services.database import (  # noqa: E402
    AhdbBull,
    EmbryoBatch,
    EmbryoImplant,
    GenomicResult,
    HerdInventory,
    get_session,
    init_db,
)
from services.ahdb_bulls import update_current_bulls  # noqa: E402
from services.embryos import create_flush, create_stock, stock_parent_check  # noqa: E402


def _form(**overrides: str) -> dict[str, str]:
    form = {
        "kind": "existing",
        "dam": "4521",
        "sire_1": "PEAK ALTASPRING",
        "sire_1_hbn": "",
        "sire_2": "",
        "sire_2_hbn": "",
        "grade_1": "2",
        "grade_2": "1",
        "event_date": "2026-12-01",
        "note": "",
    }
    form.update(overrides)
    return form


class FrozenStockParentTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as session:
            session.query(EmbryoImplant).delete()
            session.query(EmbryoBatch).delete()
            session.query(AhdbBull).delete()
            session.query(GenomicResult).delete()
            session.query(HerdInventory).delete()
            session.add_all(
                [
                    AhdbBull(
                        list_type="genomic",
                        hbn="HB1",
                        bull_name="PEAK ALTASPRING A2A2",
                        bull_name_full="PEAK ALTASPRING",
                        rank=1,
                    ),
                    AhdbBull(
                        list_type="proven",
                        hbn="HB2",
                        bull_name="RIVER BOY",
                        bull_name_full="RIVER BOY",
                        rank=2,
                    ),
                    AhdbBull(
                        list_type="genomic",
                        hbn="T1",
                        bull_name="TWINS",
                        bull_name_full="TWINS",
                        rank=3,
                    ),
                    AhdbBull(
                        list_type="proven",
                        hbn="T2",
                        bull_name="TWINS",
                        bull_name_full="TWINS",
                        rank=4,
                    ),
                ]
            )
            session.add(
                GenomicResult(
                    hbn="123456789012",
                    visual_id="4521",
                    animal_name="Willow",
                    eartag="UK123456789012",
                )
            )
            session.add(HerdInventory(cow_id="7788", etag="UK7788", farm="ALH"))
            session.flush()
            update_current_bulls(session, ["HB1", "HB2"], [])

    def _batches(self) -> list[EmbryoBatch]:
        with get_session() as session:
            return list(session.scalars(select(EmbryoBatch)).all())

    def test_known_sire_and_known_dam_are_saved(self):
        with get_session() as session:
            notice = create_stock(session, _form())
        self.assertIn("Dam 4521 found: 4521, Willow.", notice)
        self.assertIn("Frozen embryos added.", notice)
        batches = self._batches()
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0].sire_1, "PEAK ALTASPRING")
        self.assertEqual(batches[0].sire_1_hbn, "HB1")
        self.assertIsNone(batches[0].sire_2)
        self.assertEqual(batches[0].dam, "4521")

    def test_picked_herd_book_number_uses_the_bull_search_name(self):
        with get_session() as session:
            create_stock(session, _form(sire_1="peak", sire_1_hbn="HB1", sire_2="RIVER BOY"))
        batch = self._batches()[0]
        self.assertEqual(batch.sire_1, "PEAK ALTASPRING")
        self.assertEqual(batch.sire_1_hbn, "HB1")
        self.assertEqual(batch.sire_2, "RIVER BOY")
        self.assertEqual(batch.sire_2_hbn, "HB2")

    def test_unknown_sire_is_blocked(self):
        with self.assertRaises(ValueError) as caught:
            with get_session() as session:
                create_stock(session, _form(sire_1="NOTABULL"))
        self.assertEqual(str(caught.exception), "Sire NOTABULL is not on Bull Search.")
        self.assertEqual(self._batches(), [])

    def test_unknown_second_sire_is_blocked(self):
        with self.assertRaises(ValueError) as caught:
            with get_session() as session:
                create_stock(session, _form(sire_2="NOTABULL"))
        self.assertIn("Second sire NOTABULL is not on Bull Search.", str(caught.exception))
        self.assertEqual(self._batches(), [])

    def test_unknown_dam_is_still_saved(self):
        with get_session() as session:
            notice = create_stock(session, _form(dam="PURCHASED-OUTSIDE", kind="purchased"))
        self.assertIn("Dam PURCHASED-OUTSIDE was not found.", notice)
        self.assertIn("can still be saved", notice)
        batches = self._batches()
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0].dam, "PURCHASED-OUTSIDE")
        self.assertEqual(batches[0].kind, "purchased")
        self.assertEqual(batches[0].sire_1_hbn, "HB1")

    def test_dam_found_only_in_inventory_is_saved(self):
        with get_session() as session:
            notice = create_stock(session, _form(dam="7788"))
        self.assertIn("Dam 7788 found.", notice)
        self.assertIn("cow 7788", notice)
        self.assertEqual(self._batches()[0].dam, "7788")

    def test_dam_found_by_name(self):
        with get_session() as session:
            notice = create_stock(session, _form(dam="willow"))
        self.assertIn("Dam willow found: 4521, Willow.", notice)

    def test_shared_sire_name_must_be_picked(self):
        with self.assertRaises(ValueError) as caught:
            with get_session() as session:
                create_stock(session, _form(sire_1="TWINS"))
        self.assertIn("matches more than one bull", str(caught.exception))
        self.assertEqual(self._batches(), [])
        with get_session() as session:
            create_stock(session, _form(sire_1="TWINS", sire_1_hbn="T2"))
        self.assertEqual(self._batches()[0].sire_1_hbn, "T2")

    def test_live_check_blocks_only_an_unknown_sire(self):
        with get_session() as session:
            unknown = stock_parent_check(session, _form(sire_1="NOTABULL", dam="4521"))
            missing_dam = stock_parent_check(session, _form(dam="PURCHASED-OUTSIDE"))
            second = stock_parent_check(session, _form(sire_2="NOTABULL"))
        self.assertTrue(unknown["blocked"])
        self.assertFalse(unknown["sire_1"]["known"])
        self.assertTrue(unknown["dam"]["found"])
        self.assertFalse(missing_dam["blocked"])
        self.assertFalse(missing_dam["dam"]["found"])
        self.assertIn("can still be saved", missing_dam["dam"]["message"])
        self.assertTrue(second["blocked"])
        self.assertTrue(second["sire_1"]["known"])
        self.assertFalse(second["sire_2"]["known"])

    def test_flush_setup_only_accepts_a_current_bull(self):
        with get_session() as session:
            with self.assertRaises(ValueError) as raised:
                create_flush(
                    session,
                    {"dam": "4521", "sire_1": "NOT ON THE LIST", "flush_date": "2026-12-01"},
                )
            self.assertIn("Current bulls", str(raised.exception))
            batch = create_flush(
                session,
                {"dam": "4521", "sire_1_hbn": "HB1", "flush_date": "2026-12-01"},
            )
            self.assertEqual(batch.sire_1, "PEAK ALTASPRING")
            self.assertEqual(batch.sire_1_hbn, "HB1")
        batches = self._batches()
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0].kind, "flush")
