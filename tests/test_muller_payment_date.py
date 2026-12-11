"""Collections shows the Müller payment day. The load day stays the match key."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_fd, _DB_PATH = tempfile.mkstemp(prefix="muller-payment-date-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

import services.database as database  # noqa: E402

if database._engine is not None:
    database._engine.dispose()
database._engine = None
database._SessionLocal = None

from sqlalchemy import delete, select  # noqa: E402

from services.database import NmlMilkResult, get_session, init_db  # noqa: E402
from services.muller_collections_import import apply_muller_records  # noqa: E402
from services.nml_results import list_nml_results, save_collections_table  # noqa: E402


def _portal(
    sample: str,
    litres: float,
    *,
    actual: dt.date | None,
    payment: dt.date | None,
) -> dict:
    return {
        "farm": "ALH",
        "sample_id": sample,
        "litres": litres,
        "temp_c": None,
        "actual_date": actual,
        "actual_time": dt.time(11, 41),
        "payment_date": payment,
        "payment_time": None,
    }


class MullerPaymentDateTests(unittest.TestCase):
    def setUp(self) -> None:
        init_db()
        with get_session() as session:
            session.execute(delete(NmlMilkResult))

    def _load(self, day: dt.date, sample: str, litres: float) -> int:
        with get_session() as session:
            row = NmlMilkResult(
                farm="ALH",
                producer_ref="641565",
                sample_date=day,
                sample_id=sample,
                load_number=3,
                litres_load=litres,
                butterfat_pct=4.1,
                nml_matched=True,
                source="manual",
            )
            session.add(row)
            session.flush()
            return int(row.id)

    def _shown(self, day: dt.date) -> dict:
        save_collections_table()
        payload = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(len(payload["rows"]), 1)
        return payload["rows"][0]

    def test_payment_date_on_the_other_day_is_the_date_shown(self) -> None:
        load_day = dt.date(2026, 11, 21)
        payment_day = dt.date(2026, 11, 22)
        row_id = self._load(load_day, "138", 28000)

        result = apply_muller_records(
            "ALH",
            [_portal("138", 27655, actual=payment_day, payment=payment_day)],
            source_file="ALH_MULLER_collection_details_for_2026-11.csv",
        )

        self.assertEqual(result["rows_updated"], 1)
        self.assertEqual(result["rows_inserted"], 0)
        with get_session() as session:
            rows = list(session.scalars(select(NmlMilkResult)).all())
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row.id, row_id)
            self.assertEqual(row.sample_date, load_day)
            self.assertEqual(row.payment_date, payment_day)
            self.assertEqual(row.litres_weighbridge, 27655)
            self.assertEqual(row.butterfat_pct, 4.1)
            self.assertTrue(row.weighbridge_confirmed)

        shown = self._shown(payment_day)
        self.assertEqual(shown["id"], row_id)
        self.assertEqual(shown["sample_date"], "2026-11-22")
        self.assertEqual(shown["load_date"], "2026-11-21")
        empty = list_nml_results(farms=["ALH"], date_from=load_day, date_to=load_day)
        self.assertEqual(empty["rows"], [])

    def test_a_row_with_no_payment_date_keeps_the_load_date(self) -> None:
        load_day = dt.date(2026, 11, 22)
        actual_day = dt.date(2026, 11, 21)
        row_id = self._load(load_day, "140", 28000)

        result = apply_muller_records(
            "ALH",
            [_portal("140", 28323, actual=actual_day, payment=None)],
            source_file="ALH_MULLER_collection_details_for_2026-11.csv",
        )

        self.assertEqual(result["rows_updated"], 1)
        self.assertEqual(result["rows_inserted"], 0)
        with get_session() as session:
            rows = list(session.scalars(select(NmlMilkResult)).all())
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row.id, row_id)
            self.assertEqual(row.sample_date, load_day)
            self.assertIsNone(row.payment_date)
            self.assertEqual(row.litres_weighbridge, 28323)

        shown = self._shown(load_day)
        self.assertEqual(shown["id"], row_id)
        self.assertEqual(shown["sample_date"], "2026-11-22")
        self.assertEqual(shown["load_date"], "2026-11-22")
        empty = list_nml_results(
            farms=["ALH"], date_from=actual_day, date_to=actual_day
        )
        self.assertEqual(empty["rows"], [])


if __name__ == "__main__":
    unittest.main()
