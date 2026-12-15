"""A litres row and a quality-only row join when the lab figures agree.

The lab row keeps the sample number. The ticket is stored under a repeated
sample id (``84#4``) so both rows can exist, and the ticket shows the same
sample. Quality is already on both. The weighbridge tick is left as it was.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_fd, _DB_PATH = tempfile.mkstemp(prefix="collection-quality-match-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

import services.database as database  # noqa: E402

if database._engine is not None:
    database._engine.dispose()
database._engine = None
database._SessionLocal = None

from sqlalchemy import delete, select  # noqa: E402

from services.database import NmlMilkResult, get_session, init_db  # noqa: E402
from services.nml_manual import match_collection_rows  # noqa: E402
from services.nml_results import (  # noqa: E402
    _write_collections_table,
    list_nml_results,
    repair_split_collections,
    save_collections_table,
)

ALH = "641565"

# SCC, BactoScan, urea. Butterfat and protein are the other two lab figures.
_PAIRS = (
    {
        "day": dt.date(2026, 12, 14),
        "load": 4,
        "sample": "84",
        "litres": 5521,
        "bridge": 5521,
        "confirmed": True,
        "temp": 2.25,
        "butterfat_pct": 4.36,
        "protein_pct": 3.73,
        "scc": 169,
        "bactoscan": 67,
        "urea_pct": 0.022,
    },
    {
        "day": dt.date(2026, 12, 12),
        "load": 4,
        "sample": "76",
        "litres": 3577,
        "bridge": 3577,
        "confirmed": True,
        "temp": 2.25,
        "butterfat_pct": 4.38,
        "protein_pct": 3.79,
        "scc": 119,
        "bactoscan": 60,
        "urea_pct": 0.025,
    },
    {
        "day": dt.date(2026, 12, 11),
        "load": 2,
        "sample": "70",
        "litres": 28000,
        "bridge": 27868,
        "confirmed": False,
        "temp": 3.80,
        "butterfat_pct": 4.29,
        "protein_pct": 3.59,
        "scc": 403,
        "bactoscan": 32,
        "urea_pct": 0.018,
    },
    {
        "day": dt.date(2026, 12, 11),
        "load": 1,
        "sample": "69",
        "litres": 28000,
        "bridge": 28148,
        "confirmed": False,
        "temp": 4.00,
        "butterfat_pct": 4.46,
        "protein_pct": 3.67,
        "scc": 233,
        "bactoscan": 29,
        "urea_pct": 0.023,
    },
    {
        "day": dt.date(2026, 12, 10),
        "load": 4,
        "sample": "68",
        "litres": 5641,
        "bridge": 5641,
        "confirmed": True,
        "temp": 2.50,
        "butterfat_pct": 4.07,
        "protein_pct": 3.54,
        "scc": 142,
        "bactoscan": 44,
        "urea_pct": 0.022,
    },
)


def _quality(case: dict) -> dict:
    return {
        "butterfat_pct": case["butterfat_pct"],
        "protein_pct": case["protein_pct"],
        "scc": case["scc"],
        "bactoscan": case["bactoscan"],
        "urea_pct": case["urea_pct"],
    }


def _add_pair(session, case: dict) -> None:
    """Litres ticket plus the lab row that still holds the plain sample id."""
    quality = _quality(case)
    session.add(
        NmlMilkResult(
            farm="ALH",
            producer_ref=ALH,
            sample_date=case["day"],
            sample_id=f"{case['sample']}#{case['load']}",
            shown_sample_id=case["sample"],
            load_number=case["load"],
            litres_load=case["litres"],
            litres_weighbridge=case["bridge"],
            weighbridge_confirmed=case["confirmed"],
            temp_c=case["temp"],
            nml_matched=True,
            source="manual",
            **quality,
        )
    )
    session.add(
        NmlMilkResult(
            farm="ALH",
            producer_ref=ALH,
            sample_date=case["day"],
            sample_id=case["sample"],
            load_number=None,
            litres_load=None,
            litres_weighbridge=None,
            weighbridge_confirmed=False,
            nml_matched=False,
            source="nml",
            **quality,
        )
    )


class AgreedQualityMatchTests(unittest.TestCase):
    def setUp(self) -> None:
        init_db()
        with get_session() as session:
            session.execute(delete(NmlMilkResult))

    def test_december_litres_and_quality_rows_become_one(self) -> None:
        with get_session() as session:
            for case in _PAIRS:
                _add_pair(session, case)

        save_collections_table()

        with get_session() as session:
            stored = list(session.scalars(select(NmlMilkResult)).all())
        self.assertEqual(len(stored), len(_PAIRS))

        for case in _PAIRS:
            shown = list_nml_results(
                farms=["ALH"], date_from=case["day"], date_to=case["day"]
            )
            row = next(
                item
                for item in shown["rows"]
                if item["load_number"] == case["load"]
            )
            self.assertEqual(row["sample_id"], case["sample"])
            self.assertEqual(row["litres_load"], case["litres"])
            self.assertEqual(row["litres_weighbridge"], case["bridge"])
            self.assertEqual(row["weighbridge_confirmed"], case["confirmed"])
            self.assertFalse(row["manual_match"])
            self.assertTrue(row["matched"])
            self.assertEqual(row["butterfat_pct"], case["butterfat_pct"])
            self.assertEqual(row["protein_pct"], case["protein_pct"])
            self.assertEqual(row["scc"], case["scc"])
            self.assertEqual(row["bactoscan"], case["bactoscan"])
            self.assertEqual(row["urea_pct"], case["urea_pct"])
            self.assertEqual(row["temp_c"], case["temp"])
            same_day = [item for item in shown["rows"] if item["sample_id"] == case["sample"]]
            self.assertEqual(len(same_day), 1)

        mismatched = [
            row
            for row in stored
            if row.sample_date == dt.date(2026, 12, 11)
        ]
        self.assertEqual(len(mismatched), 2)
        for row in mismatched:
            self.assertFalse(row.weighbridge_confirmed)
            self.assertIsNone(row.match_parts)
            self.assertNotEqual(row.litres_load, row.litres_weighbridge)

    def test_quality_only_row_is_not_given_litres(self) -> None:
        day = dt.date(2026, 12, 14)
        with get_session() as session:
            session.add(
                NmlMilkResult(
                    farm="ALH",
                    producer_ref=ALH,
                    sample_date=day,
                    sample_id="84",
                    litres_load=None,
                    butterfat_pct=4.36,
                    protein_pct=3.73,
                    scc=169,
                    bactoscan=67,
                    urea_pct=0.022,
                    nml_matched=False,
                    source="nml",
                )
            )

        save_collections_table()

        shown = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(len(shown["rows"]), 1)
        self.assertIsNone(shown["rows"][0]["litres_load"])
        self.assertIsNone(shown["rows"][0]["litres_weighbridge"])
        self.assertEqual(shown["rows"][0]["sample_id"], "84")

    def test_different_quality_on_the_same_day_stays_split(self) -> None:
        day = dt.date(2026, 12, 14)
        case = dict(_PAIRS[0])
        with get_session() as session:
            _add_pair(session, case)
            session.flush()
            lab = session.scalar(
                select(NmlMilkResult).where(NmlMilkResult.sample_id == "84")
            )
            assert lab is not None
            lab.butterfat_pct = 4.10

        save_collections_table()

        shown = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(len(shown["rows"]), 2)
        litres = [row for row in shown["rows"] if row["litres_load"]]
        quality = [row for row in shown["rows"] if not row["litres_load"]]
        self.assertEqual(len(litres), 1)
        self.assertEqual(len(quality), 1)
        self.assertEqual(quality[0]["litres_load"], None)

    def test_repair_joins_rows_whose_figures_only_agree_on_screen(self) -> None:
        """4.384 and 4.381 both print as 4.38. Fetch NML's exact compare left them split."""
        day = dt.date(2026, 12, 11)
        with get_session() as session:
            session.add(
                NmlMilkResult(
                    farm="ALH",
                    producer_ref=ALH,
                    sample_date=day,
                    sample_id="72#4",
                    shown_sample_id="72",
                    load_number=4,
                    litres_load=5221,
                    litres_weighbridge=5221,
                    weighbridge_confirmed=True,
                    temp_c=2.25,
                    butterfat_pct=4.384,
                    protein_pct=3.73,
                    scc=169,
                    bactoscan=67,
                    nml_matched=True,
                    source="manual",
                )
            )
            session.add(
                NmlMilkResult(
                    farm="ALH",
                    producer_ref=ALH,
                    sample_date=day,
                    sample_id="72",
                    butterfat_pct=4.381,
                    protein_pct=3.73,
                    scc=169,
                    bactoscan=67,
                    urea_pct=0.022,
                    nml_matched=False,
                    source="nml",
                )
            )

        first = repair_split_collections()
        self.assertEqual(first["rows_joined"], 1)
        shown = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(len(shown["rows"]), 1)
        row = shown["rows"][0]
        self.assertEqual(row["sample_id"], "72")
        self.assertEqual(row["load_number"], 4)
        self.assertEqual(row["litres_load"], 5221)
        self.assertEqual(row["litres_weighbridge"], 5221)
        self.assertTrue(row["weighbridge_confirmed"])
        self.assertFalse(row["manual_match"])
        self.assertEqual(row["urea_pct"], 0.022)

        second = repair_split_collections()
        self.assertEqual(second["rows_joined"], 0)
        again = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(len(again["rows"]), 1)

    def test_manual_match_joins_repeat_sample_ticket_and_quality_row(self) -> None:
        day = dt.date(2026, 12, 12)
        with get_session() as session:
            _add_pair(session, _PAIRS[1])
            session.flush()
            ticket = session.scalar(
                select(NmlMilkResult).where(NmlMilkResult.sample_id == "76#4")
            )
            lab = session.scalar(select(NmlMilkResult).where(NmlMilkResult.sample_id == "76"))
            assert ticket is not None and lab is not None
            ticket_id, lab_id = int(ticket.id), int(lab.id)

        saved = match_collection_rows([ticket_id, lab_id])
        self.assertEqual(saved["sample_id"], "76")
        self.assertEqual(saved["rows_matched"], 2)
        shown = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(len(shown["rows"]), 1)
        self.assertEqual(shown["rows"][0]["litres_load"], 3577)
        self.assertEqual(shown["rows"][0]["litres_weighbridge"], 3577)
        self.assertTrue(shown["rows"][0]["weighbridge_confirmed"])
        self.assertEqual(shown["rows"][0]["load_number"], 4)

    def test_manual_match_finds_a_row_whose_saved_id_has_gone(self) -> None:
        day = dt.date(2026, 12, 12)
        with get_session() as session:
            _add_pair(session, _PAIRS[1])
            session.flush()
            lab = session.scalar(select(NmlMilkResult).where(NmlMilkResult.sample_id == "76"))
            assert lab is not None
            lab_id = int(lab.id)
        _write_collections_table(
            [
                {
                    "id": 999999,
                    "farm": "ALH",
                    "sample_date": day.isoformat(),
                    "sample_id": "76",
                    "load_number": 4,
                    "litres_load": 3577,
                }
            ]
        )

        saved = match_collection_rows([999999, lab_id])
        self.assertEqual(saved["rows_matched"], 2)
        shown = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(len(shown["rows"]), 1)
        self.assertEqual(shown["rows"][0]["litres_load"], 3577)

    def test_repair_button_is_not_run_on_startup(self) -> None:
        app_source = (ROOT / "app.py").read_text(encoding="utf-8")
        startup = app_source.split("def _ensure_database", 1)[1].split("\ndef ", 1)[0]
        self.assertNotIn("repair_split_collections", startup)
        page = (ROOT / "templates" / "milk_quality" / "collections.html").read_text(encoding="utf-8")
        self.assertIn('id="repair-split-btn"', page)
        self.assertIn("/milk-quality/api/collections/repair", page)


if __name__ == "__main__":
    unittest.main()
