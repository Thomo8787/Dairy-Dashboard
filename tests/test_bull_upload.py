"""Uploaded bulls stay on the list when an AHDB refresh drops them."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="bull-upload-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import select  # noqa: E402

from services.ahdb_bulls import AhdbReport, import_reports, list_bulls  # noqa: E402
from services.animal_proof import load_animal_proof  # noqa: E402
from services.bull_upload import (  # noqa: E402
    BULL_UPLOAD_KEY,
    import_bull_workbook,
    load_bull_upload,
)
from services.database import AhdbBull, AppSetting, get_session, init_db  # noqa: E402

RADIX_HBN = "3299014672"
RADIX_NAME = "ABS 8469 RADIX-ET"
RADIX_SIRE = "WILRA S-S-I F ROSEMARY-ET"
RADIX_MGS = "OCD TROOPER SHEEPSTER-ET"


def _workbook(*rows: str) -> bytes:
    header = "HBN,Name,CI,Supplier,Sire Name,MGS Name,PLI,Comment"
    return ("\n".join((header, *rows)) + "\n").encode("utf-8")


def _radix_row(*, hbn: str = RADIX_HBN, ci: str = "765") -> str:
    return ",".join(
        (
            hbn,
            RADIX_NAME,
            ci,
            "GEN",
            RADIX_SIRE,
            RADIX_MGS,
            "410",
            "First SXL Jan 27",
        )
    )


def _report(key: str, rows: list[dict]) -> AhdbReport:
    return AhdbReport(
        key=key,
        table=key,
        label=key,
        rows=rows,
        columns=[],
        fetched_at=dt.datetime(2026, 12, 11, 11, 25, tzinfo=dt.timezone.utc),
    )


def _rebuild(session, genomic_rows: list[dict]) -> dict:
    return import_reports(
        session,
        [_report("genomic", genomic_rows), _report("proven", [])],
    )


def _ahdb_row(hbn: str, name: str, **extra) -> dict:
    row = {"bull_hbn_emn": hbn, "bull_name": name}
    row.update(extra)
    return row


class BullUploadKeepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_session() as session:
            session.query(AhdbBull).delete()
            session.query(AppSetting).filter(AppSetting.key == BULL_UPLOAD_KEY).delete()

    def _seed_listed_bull(self, hbn: str, name: str) -> None:
        with get_session() as session:
            session.add(
                AhdbBull(
                    list_type="genomic",
                    hbn=hbn,
                    bull_name=name,
                    bull_name_full=name,
                    supplier_gb="OLD",
                    genomic_indicator="G",
                    fetched_at=dt.datetime(2026, 12, 9, 12, 0, 0),
                )
            )

    def _bull(self, session, hbn: str) -> AhdbBull | None:
        return session.scalar(select(AhdbBull).where(AhdbBull.hbn == hbn))

    def _custom_index(self, session, hbn: str):
        for row in list_bulls(session)["rows"]:
            if row["hbn"] == hbn:
                return row["custom_index"]
        return None

    def test_matched_bull_is_restored_after_ahdb_drops_him(self):
        self._seed_listed_bull(RADIX_HBN, "STALE NAME")
        workbook = _workbook(
            _radix_row(),
            ",NO BOOK,100,GEN,SIRE,MGS,1,blank herd book",
            "111,UPLOAD ONLY,500,ABS,SIRE TWO,MGS TWO,20,",
        )
        with get_session() as session:
            summary = import_bull_workbook(session, workbook, "thomasson-bulls.csv")
            self.assertEqual(summary["matched"], 1)
            self.assertEqual(summary["added"], 1)
            self.assertEqual(summary["skipped"], 1)
            stale = self._bull(session, RADIX_HBN)
            self.assertIsNotNone(stale)
            self.assertEqual(stale.bull_name, "STALE NAME")
            self.assertIsNone(self._bull(session, ""))
            upload = load_bull_upload(session)
            kept = upload["extras"][RADIX_HBN]
            self.assertEqual(kept["bull_name"], RADIX_NAME)
            self.assertEqual(kept["supplier_gb"], "GEN")
            self.assertEqual(kept["sire_name"], RADIX_SIRE)
            self.assertEqual(kept["grandsire_name"], RADIX_MGS)
            self.assertEqual(kept["pli"], 410.0)
            self.assertEqual(kept["custom_index"], 765.0)
            self.assertNotIn("comment", kept)
            self.assertEqual(upload["indexes"][RADIX_HBN], 765.0)
            self.assertIn("111", upload["extras"])

        with get_session() as session:
            result = _rebuild(session, [_ahdb_row("999", "KEEPER")])
            self.assertEqual(result["upload_kept"], 2)
            restored = self._bull(session, RADIX_HBN)
            self.assertIsNotNone(restored)
            self.assertEqual(restored.bull_name, RADIX_NAME)
            self.assertEqual(restored.bull_name_full, RADIX_NAME)
            self.assertEqual(restored.supplier_gb, "GEN")
            self.assertEqual(restored.sire_name, RADIX_SIRE)
            self.assertEqual(restored.grandsire_name, RADIX_MGS)
            self.assertEqual(restored.pli, 410.0)
            self.assertEqual(self._custom_index(session, RADIX_HBN), 765.0)
            self.assertEqual(self._bull(session, "111").bull_name, "UPLOAD ONLY")
            self.assertEqual(self._bull(session, "999").bull_name, "KEEPER")
            names = list(session.scalars(select(AhdbBull.bull_name)))
            self.assertNotIn("NO BOOK", names)
            self.assertEqual(
                list(session.scalars(select(AhdbBull.hbn).where(AhdbBull.hbn == RADIX_HBN))),
                [RADIX_HBN],
            )
            self.assertIn(RADIX_HBN, load_bull_upload(session)["extras"])

    def test_keep_set_survives_a_refresh_that_still_lists_him(self):
        self._seed_listed_bull(RADIX_HBN, "STALE NAME")
        with get_session() as session:
            import_bull_workbook(session, _workbook(_radix_row()), "thomasson-bulls.csv")

        with get_session() as session:
            _rebuild(
                session,
                [_ahdb_row(RADIX_HBN, "MARKETED RADIX", pli=999, straicompany="AHDB")],
            )
            marketed = self._bull(session, RADIX_HBN)
            self.assertEqual(marketed.bull_name, "MARKETED RADIX")
            self.assertEqual(marketed.pli, 999.0)
            self.assertEqual(marketed.supplier_gb, "AHDB")
            rows = list(session.scalars(select(AhdbBull).where(AhdbBull.hbn == RADIX_HBN)))
            self.assertEqual(len(rows), 1)
            kept = load_bull_upload(session)["extras"][RADIX_HBN]
            self.assertEqual(kept["bull_name"], RADIX_NAME)
            self.assertEqual(kept["custom_index"], 765.0)
            self.assertEqual(self._custom_index(session, RADIX_HBN), 765.0)

        with get_session() as session:
            _rebuild(session, [_ahdb_row("999", "KEEPER")])
            restored = self._bull(session, RADIX_HBN)
            self.assertEqual(restored.bull_name, RADIX_NAME)
            self.assertEqual(restored.supplier_gb, "GEN")
            self.assertEqual(restored.sire_name, RADIX_SIRE)
            self.assertEqual(restored.grandsire_name, RADIX_MGS)
            self.assertEqual(restored.pli, 410.0)
            self.assertEqual(self._custom_index(session, RADIX_HBN), 765.0)

    def test_snapshot_custom_index_restores_the_index_map(self):
        self._seed_listed_bull(RADIX_HBN, "STALE NAME")
        with get_session() as session:
            import_bull_workbook(session, _workbook(_radix_row()), "thomasson-bulls.csv")
            row = session.scalar(select(AppSetting).where(AppSetting.key == BULL_UPLOAD_KEY))
            stored = json.loads(row.value)
            stored["indexes"] = {}
            row.value = json.dumps(stored)

        with get_session() as session:
            _rebuild(session, [_ahdb_row("999", "KEEPER")])
            restored = self._bull(session, RADIX_HBN)
            self.assertEqual(restored.bull_name, RADIX_NAME)
            self.assertEqual(restored.supplier_gb, "GEN")
            self.assertEqual(load_bull_upload(session)["indexes"][RADIX_HBN], 765.0)
            self.assertEqual(self._custom_index(session, RADIX_HBN), 765.0)

    def test_formatted_herd_book_number_matches_the_stored_bull(self):
        self._seed_listed_bull(RADIX_HBN, "STALE NAME")
        with get_session() as session:
            summary = import_bull_workbook(
                session,
                _workbook(_radix_row(hbn="3299 014672")),
                "thomasson-bulls.csv",
            )
            self.assertEqual(summary["matched"], 1)
            self.assertEqual(summary["added"], 0)
            self.assertIn(RADIX_HBN, load_bull_upload(session)["extras"])
            self.assertEqual(len(list(session.scalars(select(AhdbBull)))), 1)

    def test_missing_herd_book_number_is_skipped(self):
        with get_session() as session:
            summary = import_bull_workbook(
                session,
                _workbook(
                    ",NO BOOK,100,GEN,SIRE,MGS,1,blank",
                    "222,KEPT,300,ABS,SIRE,MGS,2,",
                ),
                "thomasson-bulls.csv",
            )
            self.assertEqual(summary["skipped"], 1)
            self.assertEqual(summary["added"], 1)
            self.assertIsNone(self._bull(session, ""))
            names = list(session.scalars(select(AhdbBull.bull_name)))
            self.assertEqual(names, ["KEPT"])

    def test_matched_bull_without_custom_index_is_still_kept(self):
        self._seed_listed_bull("555", "STALE")
        with get_session() as session:
            summary = import_bull_workbook(
                session,
                _workbook("555,NO INDEX,,GEN,SIRE,MGS,,"),
                "thomasson-bulls.csv",
            )
            self.assertEqual(summary["matched"], 1)
            self.assertEqual(summary["indexes"], 0)
            kept = load_bull_upload(session)["extras"]["555"]
            self.assertEqual(kept["bull_name"], "NO INDEX")
            self.assertNotIn("custom_index", kept)
        with get_session() as session:
            _rebuild(session, [])
            restored = self._bull(session, "555")
            self.assertEqual(restored.bull_name, "NO INDEX")
            self.assertEqual(restored.supplier_gb, "GEN")
            self.assertIsNone(self._custom_index(session, "555"))

    def test_index_only_setting_cannot_restore_a_dropped_bull(self):
        """The 9 Dec upload stored Radix's index and not his name."""
        self._seed_listed_bull(RADIX_HBN, RADIX_NAME)
        payload = {
            "filename": "thomasson-bulls.csv",
            "uploaded_at": "2026-12-09T00:00:00+00:00",
            "indexes": {RADIX_HBN: 765},
            "extras": {},
        }
        with get_session() as session:
            session.add(AppSetting(key=BULL_UPLOAD_KEY, value=json.dumps(payload)))

        with get_session() as session:
            _rebuild(session, [_ahdb_row("999", "KEEPER")])
            self.assertIsNone(self._bull(session, RADIX_HBN))
            upload = load_bull_upload(session)
            self.assertEqual(upload["indexes"][RADIX_HBN], 765.0)
            self.assertEqual(upload["extras"], {})

    def test_file_traits_are_kept_and_a_blank_cell_is_not_stored(self):
        headers = [
            "HBN",
            "Name",
            "CI",
            "STA",
            "CW",
            "BD",
            "ANG",
            "RA",
            "RW",
            "RLS",
            "FA",
            "FUA",
            "RUH",
            "US",
            "UD",
            "FTP",
            "TL",
            "RTP",
            "LOC",
            "Temp",
            "MSP",
            "Condition Score",
            "L&F",
            "Mammary",
            "TM",
            "dCE",
            "Comment",
            "Extra",
        ]
        filled = [
            "111",
            "UPLOAD ONLY",
            "500",
            "1.25",
            "-0.4",
            "0.8",
            "1.1",
            "-0.3",
            "",
            "0.6",
            "-0.5",
            "-0.2",
            "1.1",
            "-0.7",
            "0.4",
            "0.9",
            "1.3",
            "-0.8",
            "0.4",
            "-0.6",
            "1.2",
            "0.3",
            "-0.2",
            "0.2",
            "-0.4",
            "1.4",
            "note",
            "99",
        ]
        zero = ["222", "ZERO", "1", "0"] + [""] * (len(headers) - 4)
        workbook = ("\n".join((",".join(headers), ",".join(filled), ",".join(zero))) + "\n").encode()
        with get_session() as session:
            summary = import_bull_workbook(session, workbook, "thomasson-bulls.csv")
            self.assertEqual(summary["added"], 2)
            kept = load_bull_upload(session)["extras"]["111"]
            self.assertEqual(kept["stature"], 1.25)
            self.assertEqual(kept["chest_width"], -0.4)
            self.assertEqual(kept["body_depth"], 0.8)
            self.assertEqual(kept["angularity"], 1.1)
            self.assertEqual(kept["rump_angle"], -0.3)
            self.assertNotIn("rump_width", kept)
            self.assertEqual(kept["rear_legs"], 0.6)
            self.assertEqual(kept["foot_angle"], -0.5)
            self.assertEqual(kept["fore_udder"], -0.2)
            self.assertEqual(kept["rear_udder"], 1.1)
            self.assertEqual(kept["udder_support"], -0.7)
            self.assertEqual(kept["udder_depth"], 0.4)
            self.assertEqual(kept["front_teat_pl"], 0.9)
            self.assertEqual(kept["teat_length"], 1.3)
            self.assertEqual(kept["rear_teat_pl"], -0.8)
            self.assertEqual(kept["locomotion"], 0.4)
            self.assertEqual(kept["temperament"], -0.6)
            self.assertEqual(kept["milking_speed"], 1.2)
            self.assertEqual(kept["bcs"], 0.3)
            self.assertEqual(kept["legs"], -0.2)
            self.assertEqual(kept["udder"], 0.2)
            self.assertEqual(kept["type_merit"], -0.4)
            self.assertEqual(kept["direct_ce"], 1.4)
            self.assertNotIn("comment", kept)
            self.assertNotIn("extra", kept)
            self.assertEqual(load_bull_upload(session)["extras"]["222"]["stature"], 0.0)
            proof = load_animal_proof(session, "bull", "111")

        self.assertEqual(proof["title"], "UPLOAD ONLY")
        rows = {row["label"]: row for row in proof["conformation"]["rows"]}
        self.assertEqual(rows["Stature"]["value"], "+1.25")
        self.assertIsNone(rows["Rump Width"]["value"])
        self.assertIsNone(rows["Rump Width"]["word"])
        management = {row["label"]: row for row in proof["management"]["rows"]}
        self.assertEqual(management["Locomotion"]["value"], "+0.4")
        self.assertEqual(management["Temperament"]["word"], "Below Ave")
        self.assertEqual(management["Milk Spd"]["value"], "+1.2")
        self.assertEqual(management["Condition Score"]["word"], "Above Ave")
        self.assertEqual(management["Direct CE"]["value"], "+1.4")
        shown = [row["value"] for row in proof["management"]["rows"] + proof["conformation"]["rows"]]
        self.assertNotIn("+99", shown)

        with get_session() as session:
            _rebuild(session, [_ahdb_row("999", "KEEPER")])
            restored = load_animal_proof(session, "bull", "111")
            zero_proof = load_animal_proof(session, "bull", "222")
        self.assertEqual(
            next(row for row in restored["conformation"]["rows"] if row["label"] == "Stature")["value"],
            "+1.25",
        )
        zero_stature = next(row for row in zero_proof["conformation"]["rows"] if row["label"] == "Stature")
        self.assertEqual(zero_stature["value"], "0")
        self.assertIsNone(zero_stature["word"])
