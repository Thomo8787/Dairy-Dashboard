"""Müller weighbridge: the sample number picks the load, and a re-upload repairs it.

ALH 13 Dec 2026: sample 78 (flat 28,000 ticket) showed 27,935, which is the
weighbridge of sample 79. The Müller file has 78 at 25,873.
"""

from __future__ import annotations

import datetime as dt
import json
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
from services.muller_collections_import import apply_muller_records  # noqa: E402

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
            row = session.get(NmlMilkResult, ids["78"])
            row.litres_weighbridge = 27000
            row.weighbridge_confirmed = True
            row.match_parts = json.dumps({"rows": []})

        result = self._upload()

        self.assertEqual(result["rows_inserted"], 0)
        with get_session() as session:
            self.assertEqual(session.get(NmlMilkResult, ids["78"]).litres_weighbridge, 27000)
            self.assertEqual(session.get(NmlMilkResult, ids["79"]).litres_weighbridge, 27935)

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
