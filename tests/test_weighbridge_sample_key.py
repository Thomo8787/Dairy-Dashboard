"""Müller weighbridge: the sample number picks the load, and a re-upload repairs it.

ALH 13 Dec 2026: sample 78 (flat 28,000 ticket) showed 27,935, which is the
weighbridge of sample 79. The Müller file has 78 at 25,873.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="weighbridge-sample-key-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

import services.database as database  # noqa: E402

if database._engine is not None:
    database._engine.dispose()
database._engine = None
database._SessionLocal = None

from sqlalchemy import delete, select  # noqa: E402

from services.database import NmlMilkResult, get_session, init_db  # noqa: E402
from services.muller_collections_import import (  # noqa: E402
    apply_muller_records,
    import_muller_uploads,
)
from services.nml_manual import match_collection_rows  # noqa: E402
from services.nml_results import list_nml_results, save_collections_table  # noqa: E402

REAL_FILE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "ALH_MULLER_collection_details_for_2026-12.csv"
)

D12 = dt.date(2026, 12, 12)
D13 = dt.date(2026, 12, 13)
D14 = dt.date(2026, 12, 14)


def _portal(sample, litres, payment, pay_time, actual, act_time):
    return {
        "farm": "ALH",
        "sample_id": sample,
        "litres": litres,
        "temp_c": 3.0,
        "payment_date": payment,
        "payment_time": dt.time(*pay_time),
        "actual_date": actual,
        "actual_time": dt.time(*act_time),
    }


# The December Müller file around 13 Dec. 77 and 81 were collected just after
# midnight and carry the previous day as their Payment Date.
MULLER_13_DEC = [
    _portal("77", 27916, D12, (23, 50), D13, (0, 3)),
    _portal("78", 25873, D13, (13, 21), D13, (13, 21)),
    _portal("80", 5971, D13, (14, 49), D13, (14, 49)),
    _portal("79", 27935, D13, (21, 1), D13, (21, 1)),
    _portal("81", 28313, D13, (23, 50), D14, (0, 3)),
]


class WeighbridgeSampleKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        init_db()
        with get_session() as session:
            session.execute(delete(NmlMilkResult))

    def _add(self, day, load, sample, litres, **extra) -> int:
        with get_session() as session:
            row = NmlMilkResult(
                farm="ALH",
                producer_ref="641565",
                sample_date=day,
                sample_id=sample,
                load_number=load,
                litres_load=litres,
                source="manual",
                **extra,
            )
            session.add(row)
            session.flush()
            return int(row.id)

    def _tickets(self) -> dict[str, int]:
        return {
            "77": self._add(D12, 3, "77", 28000),
            "78": self._add(D13, 1, "78", 28000, butterfat_pct=4.95, nml_matched=True),
            "79": self._add(D13, 2, "79", 29270),
            "81": self._add(D13, 3, "81", 28000),
            "80": self._add(D13, 4, "80", 5971, butterfat_pct=4.26, nml_matched=True),
        }

    def _bridges(self) -> dict[str, float | None]:
        with get_session() as session:
            rows = session.scalars(select(NmlMilkResult)).all()
            return {
                (row.shown_sample_id or row.sample_id): row.litres_weighbridge
                for row in rows
            }

    def _upload(self):
        return apply_muller_records(
            "ALH",
            [dict(record) for record in MULLER_13_DEC],
            source_file="ALH_MULLER_collection_details_for_2026-12.csv",
        )

    def test_sample_number_beats_a_flat_ticket_estimate(self) -> None:
        self._tickets()
        result = self._upload()

        self.assertEqual(result["rows_inserted"], 0)
        self.assertEqual(
            self._bridges(),
            {"77": 27916, "78": 25873, "79": 27935, "81": 28313, "80": 5971},
        )

    def test_reupload_corrects_the_13_dec_mismatch(self) -> None:
        ids = self._tickets()
        # State on the live site: 78 holds 79's figure, and 78's real volume
        # was parked on a spare row by an earlier upload.
        with get_session() as session:
            session.get(NmlMilkResult, ids["78"]).litres_weighbridge = 27935
            session.get(NmlMilkResult, ids["78"]).weighbridge_confirmed = True
            session.get(NmlMilkResult, ids["79"]).litres_weighbridge = 27935
            session.get(NmlMilkResult, ids["79"]).weighbridge_confirmed = True
            session.add(
                NmlMilkResult(
                    farm="ALH",
                    producer_ref="641565",
                    sample_date=D13,
                    sample_id="78#2",
                    shown_sample_id="78",
                    load_number=5,
                    litres_weighbridge=25873,
                    weighbridge_confirmed=True,
                    payment_date=D13,
                    source="muller",
                )
            )

        self._upload()

        with get_session() as session:
            rows = session.scalars(
                select(NmlMilkResult).where(NmlMilkResult.sample_date == D13)
            ).all()
            self.assertEqual(len(rows), 4, "the spare 78 row folds into load 1")
            by_id = {row.id: row for row in rows}
            load1 = by_id[ids["78"]]
            self.assertEqual(load1.litres_weighbridge, 25873)
            self.assertTrue(load1.weighbridge_confirmed)
            self.assertEqual(load1.butterfat_pct, 4.95)
            self.assertEqual(by_id[ids["79"]].litres_weighbridge, 27935)

    def test_reupload_clears_a_stale_copy_when_the_sample_owner_takes_it(self) -> None:
        ids = self._tickets()
        # 79's figure sits on load 3 as well (no sample 81 row in this file).
        with get_session() as session:
            session.get(NmlMilkResult, ids["81"]).litres_weighbridge = 27935
            session.get(NmlMilkResult, ids["81"]).weighbridge_confirmed = False

        records = [r for r in MULLER_13_DEC if r["sample_id"] != "81"]
        result = apply_muller_records("ALH", records, source_file="ALH_partial.csv")

        self.assertGreaterEqual(result["rows_cleared"], 1)
        bridges = self._bridges()
        self.assertEqual(bridges["79"], 27935)
        self.assertIsNone(bridges["81"])

    def test_portal_sample_without_a_ticket_does_not_take_another_load(self) -> None:
        ids = self._tickets()
        with get_session() as session:
            session.delete(session.get(NmlMilkResult, ids["79"]))

        self._upload()

        with get_session() as session:
            load1 = session.get(NmlMilkResult, ids["78"])
            self.assertEqual(load1.sample_id, "78")
            self.assertEqual(load1.litres_weighbridge, 25873)
            spare = session.scalars(
                select(NmlMilkResult).where(
                    NmlMilkResult.sample_date == D13,
                    NmlMilkResult.litres_load.is_(None),
                )
            ).all()
            self.assertEqual([(r.sample_id, r.litres_weighbridge) for r in spare], [("79", 27935)])

    def test_load_with_blank_sample_still_gets_a_volume_match(self) -> None:
        ids = self._tickets()
        with get_session() as session:
            row = session.get(NmlMilkResult, ids["79"])
            row.sample_id = "L2"
            row.sample_missing = True

        self._upload()

        with get_session() as session:
            self.assertEqual(session.get(NmlMilkResult, ids["78"]).litres_weighbridge, 25873)
            load2 = session.get(NmlMilkResult, ids["79"])
            self.assertEqual(load2.litres_weighbridge, 27935)
            self.assertEqual(load2.sample_id, "79")

    def test_hand_matched_weighbridge_is_kept(self) -> None:
        ids = self._tickets()
        with get_session() as session:
            bridge = NmlMilkResult(
                farm="ALH",
                producer_ref="641565",
                sample_date=D13,
                sample_id="WB1",
                sample_missing=True,
                litres_weighbridge=27000,
                source="muller",
            )
            session.add(bridge)
            session.flush()
            bridge_id = bridge.id
        match_collection_rows([ids["78"], bridge_id])

        result = self._upload()

        self.assertEqual(result["rows_inserted"], 0)
        with get_session() as session:
            self.assertEqual(session.get(NmlMilkResult, ids["78"]).litres_weighbridge, 27000)
            self.assertEqual(session.get(NmlMilkResult, ids["79"]).litres_weighbridge, 27935)
        self.assertTrue(self._saved_row("78")["weighbridge_by_hand"])

    def _saved_row(self, sample: str) -> dict:
        save_collections_table()
        rows = list_nml_results(farms=["ALH"], date_from=D13, date_to=D13)["rows"]
        hits = [row for row in rows if row["sample_id"] == sample and row["litres_load"]]
        self.assertEqual(len(hits), 1)
        return hits[0]

    def _upload_real_file(self) -> dict:
        return import_muller_uploads([(REAL_FILE.name, REAL_FILE.read_bytes())])

    def _live_13_dec(self) -> dict[str, int]:
        """Live state before the fix: load 1 holds 79's figure, then a spare 78 row."""
        ids = self._tickets()
        with get_session() as session:
            for sample in ("78", "79"):
                row = session.get(NmlMilkResult, ids[sample])
                row.litres_weighbridge = 27935
                row.weighbridge_confirmed = True
                row.payment_date = D13
        return ids

    def test_upload_button_corrects_a_load_matched_to_its_lab_row(self) -> None:
        ids = self._live_13_dec()
        with get_session() as session:
            load = session.get(NmlMilkResult, ids["78"])
            load.butterfat_pct = None
            load.nml_matched = False
            lab = NmlMilkResult(
                farm="ALH",
                producer_ref="641565",
                sample_date=D13,
                sample_id="78-lab",
                shown_sample_id="78",
                butterfat_pct=4.95,
                protein_pct=3.53,
                source="nml",
            )
            session.add(lab)
            session.flush()
            lab_id = lab.id
        match_collection_rows([ids["78"], lab_id])
        self.assertFalse(self._saved_row("78")["weighbridge_by_hand"])

        result = self._upload_real_file()

        self.assertEqual(result["errors"], [])
        with get_session() as session:
            load1 = session.get(NmlMilkResult, ids["78"])
            self.assertEqual(load1.litres_weighbridge, 25873)
            self.assertEqual(load1.butterfat_pct, 4.95)
            self.assertTrue(load1.match_parts)
            self.assertEqual(session.get(NmlMilkResult, ids["79"]).litres_weighbridge, 27935)
        shown = self._saved_row("78")
        self.assertEqual(shown["litres_weighbridge"], 25873)
        self.assertTrue(shown["manual_match"])
        self.assertFalse(shown["weighbridge_by_hand"])

    def test_upload_button_ignores_a_lab_only_row_beside_the_load(self) -> None:
        ids = self._live_13_dec()
        with get_session() as session:
            session.add(
                NmlMilkResult(
                    farm="ALH",
                    producer_ref="641565",
                    sample_date=D13,
                    sample_id="78#9",
                    shown_sample_id="78",
                    butterfat_pct=4.95,
                    source="nml",
                )
            )

        result = self._upload_real_file()

        self.assertEqual(result["rows_ambiguous"], 0)
        with get_session() as session:
            self.assertEqual(session.get(NmlMilkResult, ids["78"]).litres_weighbridge, 25873)
            spare = session.scalars(
                select(NmlMilkResult).where(
                    NmlMilkResult.sample_date == D13,
                    NmlMilkResult.litres_load.is_(None),
                    NmlMilkResult.litres_weighbridge.is_not(None),
                )
            ).all()
            self.assertEqual(spare, [])

    def test_sample_match_still_rejects_a_different_size_load(self) -> None:
        ids = self._tickets()
        records = [dict(r) for r in MULLER_13_DEC]
        for record in records:
            if record["sample_id"] == "80":
                record["litres"] = 27500

        apply_muller_records("ALH", records, source_file="ALH_size.csv")

        with get_session() as session:
            self.assertIsNone(session.get(NmlMilkResult, ids["80"]).litres_weighbridge)

    def test_sample_confirmed_value_survives_a_ticket_edit_check(self) -> None:
        from services.muller_collections_import import clear_unfit_weighbridges

        self._tickets()
        self._upload()
        with get_session() as session:
            rows = list(session.scalars(select(NmlMilkResult)).all())
            self.assertEqual(clear_unfit_weighbridges(rows), 0)


if __name__ == "__main__":
    unittest.main()
