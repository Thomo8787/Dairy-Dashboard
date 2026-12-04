"""21-day DairyComp pregnancy rates: file choice, import, tiles, and the page."""

from __future__ import annotations

import datetime as dt
import os
import shutil
import tempfile
import unittest
from pathlib import Path

_fd, _DB_PATH = tempfile.mkstemp(prefix="preg-rates-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

_EXPORT = Path(tempfile.mkdtemp(prefix="preg-rates-export-"))
os.environ["LOCAL_HERD_EXPORT_DIR"] = str(_EXPORT)

from sqlalchemy import func, select  # noqa: E402

from services.database import HerdPregRate, get_session, init_db  # noqa: E402
from services.events_common import build_home_herd_summary  # noqa: E402
from services.herd_onedrive import (  # noqa: E402
    KIND_BIRTHS,
    KIND_EVENTS,
    KIND_INVENTORY,
    KIND_PREG_RATE,
    classify_csv_kind,
    files_for_kind,
)
from services.preg_rate_import import import_preg_rates, parse_preg_rate_csv  # noqa: E402
from services.preg_rate_report import pregnancy_rate_tables  # noqa: E402

_SAMPLE = Path(__file__).resolve().parent / "fixtures" / "COFPREGRATE.CSV"
_DECOY = (
    '"Date","Br Elig","Bred","Pct","Pg Elig","Preg","Pct","Aborts"\n'
    "01/01/20,1,1,99,1,1,99,0\n"
)
_BNK_OTHER_FOLDER = (
    '"Date","Br Elig","Bred","Pct","Pg Elig","Preg","Pct","Aborts"\n'
    "01/02/20,1,1,11,1,1,11,0\n"
)
_REAL_ZERO = (
    '"Date","Br Elig","Bred","Pct","Pg Elig","Preg","Pct","Aborts"\n'
    "01/01/26,10,5,50,10,0,0,0\n"
    "22/01/26,10,8,80,0,0,0,0\n"
    "   Total ,20,13,65,10,0,0,0\n"
)


def _write_export() -> None:
    if _EXPORT.exists():
        shutil.rmtree(_EXPORT)
    sample = _SAMPLE.read_bytes()
    folders = {
        "DCEXPORTALH": {
            "ALHPREGRATE.CSV": sample,
            "BNKPREGRATE.CSV": sample,
            "PREGRATE.CSV": _DECOY.encode(),
            "ALHINV.CSV": b"ID\n1\n",
            "ALHEVENTS.CSV": b"ID\n1\n",
            "ALHBORN.CSV": b"ID\n1\n",
        },
        "DCEXPORTCOF": {"COFPREGRATE.CSV": sample},
        "DCEXPORTSFR": {"SFRPREGRATE.CSV": sample},
        "DCEXPORTPRK": {"PRKPREGRATE.CSV": sample},
        "DCEXPORTBNK": {"BNKPREGRATE.CSV": _BNK_OTHER_FOLDER.encode()},
    }
    for folder, files in folders.items():
        path = _EXPORT / folder
        path.mkdir(parents=True)
        for name, payload in files.items():
            (path / name).write_bytes(payload)


class ClassifyTests(unittest.TestCase):
    def test_farm_named_files_are_pregnancy_rates_and_the_bare_file_is_not(self):
        self.assertEqual(classify_csv_kind("ALHPREGRATE.CSV"), KIND_PREG_RATE)
        self.assertEqual(classify_csv_kind("BNKPREGRATE.csv"), KIND_PREG_RATE)
        self.assertEqual(classify_csv_kind("COFPREGRATE.CSV"), KIND_PREG_RATE)
        self.assertEqual(classify_csv_kind("SFRPREGRATE.CSV"), KIND_PREG_RATE)
        self.assertEqual(classify_csv_kind("PRKPREGRATE.CSV"), KIND_PREG_RATE)
        self.assertIsNone(classify_csv_kind("PREGRATE.CSV"))
        self.assertIsNone(classify_csv_kind("PREGRATE.csv"))
        self.assertEqual(classify_csv_kind("ALHEVENTS.CSV"), KIND_EVENTS)
        self.assertEqual(classify_csv_kind("ALHBORN.CSV"), KIND_BIRTHS)
        self.assertEqual(classify_csv_kind("ALHINV.CSV"), KIND_INVENTORY)

    def test_discovery_keeps_bnk_in_the_alh_folder_and_ignores_the_bare_file(self):
        _write_export()
        chosen = {entry["farm"]: entry["relative_path"] for entry in files_for_kind(KIND_PREG_RATE)}
        self.assertEqual(
            chosen,
            {
                "ALH": "DCEXPORTALH/ALHPREGRATE.CSV",
                "BNK": "DCEXPORTALH/BNKPREGRATE.CSV",
                "SFR": "DCEXPORTSFR/SFRPREGRATE.CSV",
                "PRK": "DCEXPORTPRK/PRKPREGRATE.CSV",
                "COF": "DCEXPORTCOF/COFPREGRATE.CSV",
            },
        )
        joined = " ".join(chosen.values())
        self.assertNotIn("PREGRATE.CSV", joined.replace("ALHPREGRATE", "").replace("BNKPREGRATE", "").replace("COFPREGRATE", "").replace("SFRPREGRATE", "").replace("PRKPREGRATE", ""))


class ParseAndTileTests(unittest.TestCase):
    def test_sample_skips_the_total_row_and_matches_the_tile_windows(self):
        rows = parse_preg_rate_csv(_SAMPLE.read_bytes())
        self.assertEqual(len(rows), 18)
        self.assertTrue(all(row["window_date"] != "Total" for row in rows))
        self.assertEqual(rows[-3]["window_date"], dt.date(2026, 10, 2))
        self.assertEqual(rows[-3]["pregnancy_pct"], 32)
        self.assertEqual(rows[-1]["window_date"], dt.date(2026, 11, 13))
        self.assertEqual(rows[-1]["heat_detection_pct"], 67)
        self.assertEqual(rows[-1]["preg_eligible"], 0)
        self.assertEqual(rows[-1]["pregnancy_pct"], 0)

    def test_a_real_zero_pregnancy_rate_counts_and_an_unchecked_window_does_not(self):
        rows = parse_preg_rate_csv(_REAL_ZERO.encode())
        self.assertEqual(len(rows), 2)
        init_db()
        with get_session() as db:
            db.query(HerdPregRate).delete()
            for row in rows:
                db.add(HerdPregRate(farm="COF", **row))
        with get_session() as db:
            summary = build_home_herd_summary(db)
        cof = next(row for row in summary["farms"] if row["farm"] == "COF")
        self.assertEqual(cof["pregnancy_rate"], 0)
        self.assertEqual(cof["heat_detection"], 80)
        self.assertIn("01 Jan 2026", cof["pregnancy_rate_title"])
        self.assertIn("22 Jan 2026", cof["heat_detection_title"])


class ImportAndPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _write_export()
        init_db()
        with get_session() as db:
            db.query(HerdPregRate).delete()
        with get_session() as db:
            cls.imported = import_preg_rates(db, force=True)

    def test_import_loads_five_farms_and_skips_the_decoy_files(self):
        self.assertEqual(sorted(self.imported["farms_imported"]), ["ALH", "BNK", "COF", "PRK", "SFR"])
        self.assertFalse(self.imported["failed"])
        with get_session() as db:
            counts = dict(db.execute(select(HerdPregRate.farm, func.count()).group_by(HerdPregRate.farm)).all())
        self.assertEqual(counts, {"ALH": 18, "BNK": 18, "COF": 18, "PRK": 18, "SFR": 18})
        with get_session() as db:
            odd = db.scalar(select(func.count()).select_from(HerdPregRate).where(HerdPregRate.pregnancy_pct == 99))
            other = db.scalar(
                select(func.count()).select_from(HerdPregRate).where(HerdPregRate.window_date == dt.date(2020, 2, 1))
            )
        self.assertEqual(odd, 0)
        self.assertEqual(other, 0)

    def test_tiles_use_the_sample_windows(self):
        with get_session() as db:
            summary = build_home_herd_summary(db)
        for row in summary["farms"]:
            self.assertEqual(row["pregnancy_rate"], 32)
            self.assertEqual(row["pregnancy_rate_avg_120"], 32.5)
            self.assertEqual(row["heat_detection"], 67)
            self.assertEqual(row["heat_detection_avg_120"], 69.17)
            self.assertIn("02 Oct 2026", row["pregnancy_rate_title"])
            self.assertIn("29 May 2026 to 11 Sep 2026", row["pregnancy_rate_avg_120_title"])
            self.assertIn("13 Nov 2026", row["heat_detection_title"])
            self.assertIn("10 Jul 2026 to 23 Oct 2026", row["heat_detection_avg_120_title"])

    def test_page_shows_one_table_per_farm_and_the_sample_numbers(self):
        with get_session() as db:
            payload = pregnancy_rate_tables(db, None)
        self.assertEqual([table["farm"] for table in payload["tables"]], ["ALH", "BNK", "SFR", "PRK", "COF"])
        self.assertEqual(len(payload["tables"]), 5)
        for table in payload["tables"]:
            self.assertEqual(len(table["rows"]), 18)
            latest_preg = next(row for row in table["rows"] if row["date"] == "2026-10-02")
            latest_heat = table["rows"][-1]
            self.assertEqual(latest_preg["pregnancy_pct"], 32)
            self.assertEqual(latest_preg["date_label"], "02/10/26")
            self.assertEqual(latest_heat["date_label"], "13/11/26")
            self.assertEqual(latest_heat["heat_detection_pct"], 67)
            self.assertEqual(latest_heat["pregnancy_pct"], 0)
            self.assertFalse(latest_heat["pregnancy_known"])

        from services.auth import create_user

        create_user(
            email="preg-rates@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )
        import app as dashboard

        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": "preg-rates@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        page = client.get("/fertility/pregnancy-rates")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        for farm in ("ALH", "BNK", "SFR", "PRK", "COF"):
            self.assertEqual(html.count(f"<h2>{farm}</h2>"), 1)
        self.assertEqual(html.count(">02/10/26<"), 5)
        self.assertEqual(html.count(">32%<"), 5)
        self.assertEqual(html.count(">13/11/26<"), 5)
        self.assertEqual(html.count(">67%<"), 20)
        self.assertIn(">02/10/26</td>\n                  <td>120</td>\n                  <td>87</td>\n                  <td>72%</td>", html)
        self.assertIn(">13/11/26</td>\n                  <td>98</td>\n                  <td>66</td>\n                  <td>67%</td>", html)
        self.assertIn("<td class=\"preg-cell\">32%</td>", html)
        self.assertIn("<td class=\"preg-cell\">0%</td>", html)
        self.assertNotIn("01/01/20", html)
        self.assertNotIn(">99%<", html)
        self.assertNotIn("01/02/20", html)
        self.assertNotIn(">11%<", html)
        self.assertNotIn(">Total<", html)

        home = client.get("/")
        self.assertEqual(home.status_code, 200)
        home_html = home.get_data(as_text=True)
        self.assertIn(">Preg rate<", home_html)
        self.assertNotIn("Youngstock pregnancy rate", home_html)
        self.assertLess(
            home_html.find(">Preg rate<"),
            home_html.find(">Heat detection<"),
        )
        self.assertEqual(home_html.count(">Preg rate<"), 5)
        self.assertEqual(home_html.count(">Heat detection<"), 5)

        one = client.get("/fertility/pregnancy-rates?farm=COF")
        one_html = one.get_data(as_text=True)
        self.assertEqual(one_html.count(">02/10/26<"), 1)
        self.assertEqual(one_html.count("<h2>COF</h2>"), 1)
        self.assertNotIn("<h2>ALH</h2>", one_html)

        from services.home_tiles import refresh_home_tiles

        with get_session() as db:
            refresh_home_tiles(db, parts="herd")
        api = client.get("/api/events/home-herd-summary")
        body = api.get_json()
        cof = next(row for row in body["farms"] if row["farm"] == "COF")
        self.assertEqual(cof["pregnancy_rate"], 32)
        self.assertEqual(cof["pregnancy_rate_avg_120"], 32.5)
        self.assertEqual(cof["heat_detection"], 67)
        self.assertEqual(cof["heat_detection_avg_120"], 69.17)


if __name__ == "__main__":
    unittest.main()
