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

from services.database import CowEvent, HerdInventory, HerdPregRate, HerdPregRateTotal, get_session, init_db  # noqa: E402
from services.events_common import build_home_herd_summary  # noqa: E402
from services.herd_onedrive import (  # noqa: E402
    KIND_BIRTHS,
    KIND_EVENTS,
    KIND_INVENTORY,
    KIND_PREG_RATE,
    classify_csv_kind,
    files_for_kind,
)
from services.preg_rate_import import import_preg_rates, parse_preg_rate_csv, parse_preg_rate_file  # noqa: E402
from services.preg_rate_report import pregnancy_rate_tables, preg_rate_tile_sources  # noqa: E402

_SAMPLE = Path(__file__).resolve().parent / "fixtures" / "COFPREGRATE.CSV"
_FILE_TOTAL = {
    "breed_eligible": 2143,
    "bred": 1397,
    "heat_detection_pct": 65,
    "preg_eligible": 2124,
    "pregnant": 654,
    "pregnancy_pct": 31,
    "aborts": 46,
}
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
        parsed = parse_preg_rate_file(_SAMPLE.read_bytes())
        rows = parsed["rows"]
        self.assertEqual(rows, parse_preg_rate_csv(_SAMPLE.read_bytes()))
        self.assertEqual(len(rows), 18)
        self.assertTrue(all(row["window_date"] != "Total" for row in rows))
        self.assertEqual(rows[-3]["window_date"], dt.date(2026, 10, 2))
        self.assertEqual(rows[-3]["pregnancy_pct"], 32)
        self.assertEqual(rows[-1]["window_date"], dt.date(2026, 11, 13))
        self.assertEqual(rows[-1]["heat_detection_pct"], 67)
        self.assertEqual(rows[-1]["preg_eligible"], 0)
        self.assertEqual(rows[-1]["pregnancy_pct"], 0)
        self.assertEqual(parsed["total"], _FILE_TOTAL)
        self.assertEqual(sum(row["breed_eligible"] for row in rows), 2357)
        self.assertNotEqual(sum(row["breed_eligible"] for row in rows), parsed["total"]["breed_eligible"])

    def test_a_real_zero_pregnancy_rate_counts_and_an_unchecked_window_does_not(self):
        parsed = parse_preg_rate_file(_REAL_ZERO.encode())
        rows = parsed["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(parsed["total"]["breed_eligible"], 20)
        self.assertEqual(parsed["total"]["bred"], 13)
        self.assertEqual(parsed["total"]["heat_detection_pct"], 65)
        init_db()
        with get_session() as db:
            db.query(HerdPregRate).delete()
            for row in rows:
                db.add(HerdPregRate(farm="COF", **row))
        with get_session() as db:
            summary = build_home_herd_summary(db)
        cof = next(row for row in summary["farms"] if row["farm"] == "COF")
        self.assertEqual(cof["pregnancy_rate"], 0)
        self.assertEqual(cof["heat_detection"], 65)
        self.assertIn("01 Jan 2026", cof["pregnancy_rate_title"])
        self.assertIn("last complete 21-day pregnancy rate", cof["pregnancy_rate_title"])
        self.assertEqual(
            cof["heat_detection_title"],
            "Average of the last 2 complete 21-day heat detection rates, "
            "windows ending 01 Jan 2026 to 22 Jan 2026",
        )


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
        with get_session() as db:
            totals = {row.farm: row for row in db.scalars(select(HerdPregRateTotal)).all()}
        self.assertEqual(sorted(totals), ["ALH", "BNK", "COF", "PRK", "SFR"])
        self.assertEqual(totals["COF"].breed_eligible, 2143)
        self.assertEqual(totals["COF"].bred, 1397)
        self.assertEqual(totals["COF"].heat_detection_pct, 65)
        self.assertEqual(totals["COF"].preg_eligible, 2124)
        self.assertEqual(totals["COF"].pregnant, 654)
        self.assertEqual(totals["COF"].pregnancy_pct, 31)
        self.assertEqual(totals["COF"].aborts, 46)

    def test_tiles_use_the_sample_windows(self):
        as_of = dt.date.today()
        with get_session() as db:
            summary = build_home_herd_summary(db)
            tiles = preg_rate_tile_sources(db, [row["farm"] for row in summary["farms"]], as_of=as_of)
        for row in summary["farms"]:
            tile = tiles[row["farm"]]
            self.assertEqual(row["pregnancy_rate"], _shown_rate(tile["pregnancy_rate"]))
            self.assertEqual(row["pregnancy_rate_avg_120"], _shown_rate(tile["pregnancy_baseline"]))
            self.assertEqual(row["pregnancy_rate_title"], tile["pregnancy_title"])
            self.assertEqual(row["pregnancy_rate_avg_120_title"], tile["pregnancy_baseline_title"])
            self.assertIn("complete 21-day pregnancy", row["pregnancy_rate_title"])
            self.assertIn("last 6 months", row["pregnancy_rate_avg_120_title"])
            self.assertEqual(row["heat_detection"], _shown_rate(tile["heat_detection"]))
            self.assertEqual(row["heat_detection_avg_120"], _shown_rate(tile["heat_baseline"]))
            self.assertEqual(row["heat_detection_title"], tile["heat_title"])
            self.assertEqual(row["heat_detection_avg_120_title"], tile["heat_baseline_title"])
            self.assertIn("complete 21-day heat detection", row["heat_detection_title"])
            self.assertIn("last 6 months", row["heat_detection_avg_120_title"])

    def test_sample_pregnancy_windows_on_11_december_2026(self):
        with get_session() as db:
            tile = preg_rate_tile_sources(db, ["SFR"], as_of=dt.date(2026, 12, 11))["SFR"]
        # Last 3 complete windows: 21 Aug 36, 11 Sep 36, 02 Oct 32.
        # Complete windows ending 11 Jun–11 Dec: 19 Jun 29, 10 Jul 26, 31 Jul 40,
        # 21 Aug 36, 11 Sep 36, 02 Oct 32. 23 Oct and 13 Nov are not pregnancy-checked.
        self.assertAlmostEqual(tile["pregnancy_rate"], (36 + 36 + 32) / 3)
        self.assertAlmostEqual(tile["pregnancy_baseline"], (29 + 26 + 40 + 36 + 36 + 32) / 6)
        self.assertEqual(round(tile["pregnancy_rate"], 2), 34.67)
        self.assertEqual(round(tile["pregnancy_baseline"], 2), 33.17)
        self.assertEqual(
            tile["pregnancy_title"],
            "Recent pregnancy rate (big number): average of the last 3 complete 21-day pregnancy rates, "
            "windows ending 21 Aug 2026 to 02 Oct 2026",
        )
        self.assertEqual(
            tile["pregnancy_baseline_title"],
            "6-month pregnancy rate: average of the 6 complete 21-day pregnancy rates "
            "ending in the last 6 months (11 Jun 2026 to 11 Dec 2026), "
            "windows ending 19 Jun 2026 to 02 Oct 2026",
        )

    def test_sample_heat_detection_windows_on_11_december_2026(self):
        with get_session() as db:
            tile = preg_rate_tile_sources(db, ["SFR"], as_of=dt.date(2026, 12, 11))["SFR"]
        # Last 3 heat windows: 02 Oct 72, 23 Oct 69, 13 Nov 67. Heat is known
        # for the newest windows even though they are not pregnancy-checked.
        # Windows ending 11 Jun–11 Dec: 19 Jun 66, 10 Jul 56, 31 Jul 76,
        # 21 Aug 67, 11 Sep 75, 02 Oct 72, 23 Oct 69, 13 Nov 67.
        self.assertAlmostEqual(tile["heat_detection"], (72 + 69 + 67) / 3)
        self.assertAlmostEqual(tile["heat_baseline"], (66 + 56 + 76 + 67 + 75 + 72 + 69 + 67) / 8)
        self.assertEqual(round(tile["heat_detection"], 2), 69.33)
        self.assertEqual(round(tile["heat_baseline"], 2), 68.5)
        self.assertEqual(
            tile["heat_title"],
            "Average of the last 3 complete 21-day heat detection rates, "
            "windows ending 02 Oct 2026 to 13 Nov 2026",
        )
        self.assertEqual(
            tile["heat_baseline_title"],
            "Average of the 8 complete 21-day heat detection rates "
            "ending in the last 6 months (11 Jun 2026 to 11 Dec 2026), "
            "windows ending 19 Jun 2026 to 13 Nov 2026",
        )

    def test_twelve_month_figure_matches_the_table_total_for_every_farm(self):
        with get_session() as db:
            tables = pregnancy_rate_tables(db, None)["tables"]
            tiles = preg_rate_tile_sources(db, [table["farm"] for table in tables])
            summary = build_home_herd_summary(db)
        for table in tables:
            tile = tiles[table["farm"]]
            total = table["total"]
            self.assertEqual(tile["pregnancy_12_month"], total["pregnancy_pct"])
            self.assertEqual(tile["pregnancy_12_month"], 31)
            checked = [row for row in table["rows"] if row["preg_eligible"]]
            pregnant = sum(row["pregnant"] for row in checked)
            eligible = sum(row["preg_eligible"] for row in checked)
            self.assertEqual((pregnant, eligible), (total["pregnant"], total["preg_eligible"]))
            self.assertEqual(round(100 * pregnant / eligible), tile["pregnancy_12_month"])
            title = tile["pregnancy_12_month_title"]
            self.assertTrue(title.startswith("12-month pregnancy rate: "))
            self.assertIn("654 pregnant of 2,124 pregnancy eligible", title)
            self.assertIn("windows ending 21 Nov 2025 to 02 Oct 2026", title)
            self.assertIn("Total row's Pct Preg", title)
        for row in summary["farms"]:
            self.assertEqual(row["pregnancy_rate_12_month"], 31)
            self.assertEqual(
                row["pregnancy_rate_12_month_title"], tiles[row["farm"]]["pregnancy_12_month_title"]
            )
            self.assertNotIn("heat_detection_12_month", row)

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
            self.assertEqual(table["total"], _FILE_TOTAL)
            self.assertNotEqual(
                sum(row["breed_eligible"] for row in table["rows"]),
                table["total"]["breed_eligible"],
            )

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
        total_row = (
            ">Total</td>\n                  <td>2143</td>\n                  <td>1397</td>\n"
            "                  <td>65%</td>\n                  <td>2124</td>\n                  <td>654</td>\n"
            "                  <td>31%</td>\n                  <td>46</td>"
        )
        self.assertEqual(html.count(total_row), 5)
        self.assertEqual(html.count('<tr class="is-total">\n                  <td>Total</td>'), 5)
        self.assertIn("background: #c9d8ea", html)
        self.assertNotIn(">2357<", html)
        self.assertNotIn(">1543<", html)

        home = client.get("/")
        self.assertEqual(home.status_code, 200)
        home_html = home.get_data(as_text=True)
        self.assertIn(">Preg rate<", home_html)
        self.assertIn("Average of the last 3 complete 21-day pregnancy rates", home_html)
        self.assertIn("ending in the last 6 months", home_html)
        self.assertNotIn("Average of the 6 pregnancy rates in the windows before that", home_html)
        self.assertIn("Average of the last 3 complete 21-day heat detection rates", home_html)
        self.assertIn("complete 21-day heat detection rates ending in the last 6 months", home_html)
        self.assertNotIn("Latest 21-day heat detection rate", home_html)
        self.assertNotIn("Average of the 6 heat detection rates in the windows before that", home_html)
        self.assertNotIn("Youngstock pregnancy rate", home_html)
        self.assertLess(
            home_html.find(">Preg rate<"),
            home_html.find(">Heat detection<"),
        )
        self.assertEqual(home_html.count(">Preg rate<"), 5)
        self.assertEqual(home_html.count('data-sub-key="pregnancy_rate_12_month"'), 5)
        self.assertEqual(home_html.count('class="widget-sub-pair"'), 5)
        self.assertIn('title="Recent pregnancy rate (big number):', home_html)
        self.assertIn('title="6-month pregnancy rate:', home_html)
        self.assertIn('title="12-month pregnancy rate:', home_html)
        self.assertEqual(home_html.count(">Heat detection<"), 5)

        one = client.get("/fertility/pregnancy-rates?farm=COF")
        one_html = one.get_data(as_text=True)
        self.assertEqual(one_html.count(">02/10/26<"), 1)
        self.assertEqual(one_html.count("<h2>COF</h2>"), 1)
        self.assertEqual(one_html.count(">Total</td>\n                  <td>2143</td>"), 1)
        self.assertNotIn("<h2>ALH</h2>", one_html)

        from services.home_tiles import refresh_home_tiles

        with get_session() as db:
            refresh_home_tiles(db, parts="herd")
        api = client.get("/api/events/home-herd-summary")
        body = api.get_json()
        cof = next(row for row in body["farms"] if row["farm"] == "COF")
        with get_session() as db:
            tile = preg_rate_tile_sources(db, ["COF"], as_of=dt.date.today())["COF"]
        self.assertEqual(cof["pregnancy_rate"], _shown_rate(tile["pregnancy_rate"]))
        self.assertEqual(cof["pregnancy_rate_avg_120"], _shown_rate(tile["pregnancy_baseline"]))
        self.assertEqual(cof["pregnancy_rate_title"], tile["pregnancy_title"])
        self.assertEqual(cof["pregnancy_rate_avg_120_title"], tile["pregnancy_baseline_title"])
        self.assertEqual(cof["pregnancy_rate_12_month"], tile["pregnancy_12_month"])
        self.assertEqual(cof["pregnancy_rate_12_month"], next(t for t in payload["tables"] if t["farm"] == "COF")["total"]["pregnancy_pct"])
        self.assertEqual(cof["pregnancy_rate_12_month_title"], tile["pregnancy_12_month_title"])
        self.assertEqual(cof["heat_detection"], _shown_rate(tile["heat_detection"]))
        self.assertEqual(cof["heat_detection_avg_120"], _shown_rate(tile["heat_baseline"]))
        self.assertEqual(cof["heat_detection_title"], tile["heat_title"])
        self.assertEqual(cof["heat_detection_avg_120_title"], tile["heat_baseline_title"])

    def test_sample_fixture_is_a_point_or_two_and_not_an_issue(self):
        from services.fertility_rate_issues import fertility_rate_issues

        with get_session() as db:
            rows = list(
                db.scalars(
                    select(HerdPregRate)
                    .where(HerdPregRate.farm == "COF")
                    .order_by(HerdPregRate.window_date)
                ).all()
            )
            issues = fertility_rate_issues(db)
        known = [row for row in rows if row.preg_eligible and row.preg_eligible > 0]
        preg_gap = sum(row.pregnancy_pct for row in known[-7:-1]) / 6 - known[-1].pregnancy_pct
        heat = [row for row in rows if row.heat_detection_pct is not None]
        heat_gap = sum(row.heat_detection_pct for row in heat[-7:-1]) / 6 - heat[-1].heat_detection_pct
        self.assertAlmostEqual(preg_gap, 0.5, places=2)
        self.assertAlmostEqual(heat_gap, 2.17, places=2)
        self.assertLess(preg_gap, 5)
        self.assertLess(heat_gap, 5)
        self.assertEqual(known[-1].window_date, dt.date(2026, 10, 2))
        self.assertEqual(heat[-1].window_date, dt.date(2026, 11, 13))
        self.assertEqual(heat[-1].preg_eligible, 0)
        self.assertEqual(issues, [])


def _rate_row(day: dt.date, **overrides) -> dict:
    row = {
        "window_date": day,
        "breed_eligible": 100,
        "bred": 50,
        "heat_detection_pct": 70,
        "preg_eligible": 100,
        "pregnant": 30,
        "pregnancy_pct": 30,
        "aborts": 0,
    }
    row.update(overrides)
    return row


class TotalRowTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(HerdPregRate).delete()
            db.query(HerdPregRateTotal).delete()

    def _save(self, farm: str, rows: list[dict]) -> None:
        with get_session() as db:
            for row in rows:
                db.add(HerdPregRate(farm=farm, **row))

    def _tables(self, farms: list[str]):
        with get_session() as db:
            return pregnancy_rate_tables(db, farms)["tables"]

    def test_the_table_copies_the_file_total_and_does_not_sum_the_cycles(self):
        self._save(
            "COF",
            [
                _rate_row(dt.date(2026, 10, 2), breed_eligible=120, bred=87, preg_eligible=118, pregnant=38, aborts=1),
                _rate_row(
                    dt.date(2026, 11, 13),
                    breed_eligible=98,
                    bred=66,
                    preg_eligible=0,
                    pregnant=0,
                    pregnancy_pct=0,
                    aborts=0,
                ),
            ],
        )
        self._save("ALH", [_rate_row(dt.date(2026, 1, 1), breed_eligible=100, bred=40)])
        with get_session() as db:
            db.add(HerdPregRateTotal(farm="COF", **_FILE_TOTAL))
            db.add(
                HerdPregRateTotal(
                    farm="ALH",
                    breed_eligible=10,
                    bred=5,
                    heat_detection_pct=50,
                    preg_eligible=8,
                    pregnant=2,
                    pregnancy_pct=25,
                    aborts=0,
                )
            )
        tables = {table["farm"]: table for table in self._tables(["COF", "ALH"])}
        self.assertEqual(list(tables), ["ALH", "COF"])
        self.assertEqual(tables["COF"]["total"], _FILE_TOTAL)
        self.assertEqual(sum(row["breed_eligible"] for row in tables["COF"]["rows"]), 218)
        self.assertNotEqual(sum(row["breed_eligible"] for row in tables["COF"]["rows"]), 2143)
        self.assertEqual(tables["ALH"]["total"]["breed_eligible"], 10)
        self.assertEqual(tables["ALH"]["rows"][0]["breed_eligible"], 100)
        self.assertEqual(len(tables["COF"]["rows"]), 2)

    def test_twelve_month_figure_is_the_file_total_not_the_cycle_sum(self):
        self._save(
            "COF",
            [
                _rate_row(dt.date(2026, 9, 1), preg_eligible=100, pregnant=50, pregnancy_pct=50),
                _rate_row(dt.date(2026, 11, 13), preg_eligible=0, pregnant=0, pregnancy_pct=0),
            ],
        )
        with get_session() as db:
            db.add(HerdPregRateTotal(farm="COF", **_FILE_TOTAL))
        table = self._tables(["COF"])[0]
        with get_session() as db:
            tile = preg_rate_tile_sources(db, ["COF"], as_of=dt.date(2026, 12, 11))["COF"]
        self.assertEqual(tile["pregnancy_12_month"], table["total"]["pregnancy_pct"])
        self.assertEqual(tile["pregnancy_12_month"], 31)
        self.assertIn("654 pregnant of 2,124 pregnancy eligible", tile["pregnancy_12_month_title"])

    def test_twelve_month_figure_rounds_like_the_total(self):
        self._save("ALH", [_rate_row(dt.date(2026, 9, 1), preg_eligible=8, pregnant=2, pregnancy_pct=25)])
        with get_session() as db:
            db.add(
                HerdPregRateTotal(
                    farm="ALH", breed_eligible=10, bred=5, heat_detection_pct=50,
                    preg_eligible=200, pregnant=61, pregnancy_pct=None, aborts=0,
                )
            )
        with get_session() as db:
            tile = preg_rate_tile_sources(db, ["ALH"], as_of=dt.date(2026, 12, 11))["ALH"]
        self.assertEqual(tile["pregnancy_12_month"], 31)

    def test_twelve_month_without_a_file_total_adds_up_the_checked_windows(self):
        self._save(
            "SFR",
            [
                _rate_row(dt.date(2026, 8, 1), preg_eligible=100, pregnant=30, pregnancy_pct=30),
                _rate_row(dt.date(2026, 8, 22), preg_eligible=50, pregnant=20, pregnancy_pct=40),
                _rate_row(dt.date(2026, 11, 13), preg_eligible=0, pregnant=0, pregnancy_pct=0),
            ],
        )
        with get_session() as db:
            tile = preg_rate_tile_sources(db, ["SFR"], as_of=dt.date(2026, 12, 11))["SFR"]
        self.assertEqual(tile["pregnancy_12_month"], 33)
        self.assertIn("no Total row", tile["pregnancy_12_month_title"])
        self.assertIn("windows ending 01 Aug 2026 to 22 Aug 2026", tile["pregnancy_12_month_title"])

    def test_cycles_without_a_file_total_have_no_total_row(self):
        self._save("SFR", [_rate_row(dt.date(2026, 4, 1), breed_eligible=40, bred=20)])
        table = self._tables(["SFR"])[0]
        self.assertEqual(len(table["rows"]), 1)
        self.assertIsNone(table["total"])


def _shown_rate(value: float | None) -> float | None:
    if value is None:
        return None
    return round(value, 2)


class PregnancyWindowTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(HerdPregRate).delete()

    def _save(self, farm: str, rows: list[dict]) -> None:
        with get_session() as db:
            for row in rows:
                db.add(HerdPregRate(farm=farm, **row))

    def _tile(self, farm: str, as_of: dt.date) -> dict:
        with get_session() as db:
            return preg_rate_tile_sources(db, [farm], as_of=as_of)[farm]

    def test_six_month_window_includes_the_start_day_and_skips_unchecked_cycles(self):
        self._save(
            "SFR",
            [
                _rate_row(dt.date(2026, 6, 10), pregnancy_pct=10),
                _rate_row(dt.date(2026, 6, 11), pregnancy_pct=20),
                _rate_row(dt.date(2026, 8, 1), pregnancy_pct=30),
                _rate_row(dt.date(2026, 9, 1), pregnancy_pct=40),
                _rate_row(dt.date(2026, 10, 1), pregnancy_pct=50),
                _rate_row(
                    dt.date(2026, 10, 22),
                    heat_detection_pct=80,
                    preg_eligible=0,
                    pregnant=0,
                    pregnancy_pct=0,
                ),
                _rate_row(
                    dt.date(2026, 11, 12),
                    heat_detection_pct=90,
                    preg_eligible=0,
                    pregnant=0,
                    pregnancy_pct=0,
                ),
                _rate_row(dt.date(2026, 12, 20), pregnancy_pct=99, heat_detection_pct=99),
            ],
        )
        tile = self._tile("SFR", dt.date(2026, 12, 11))
        self.assertAlmostEqual(tile["pregnancy_rate"], (30 + 40 + 50) / 3)
        self.assertAlmostEqual(tile["pregnancy_baseline"], (20 + 30 + 40 + 50) / 4)
        self.assertIn("01 Aug 2026 to 01 Oct 2026", tile["pregnancy_title"])
        self.assertIn("11 Jun 2026 to 11 Dec 2026", tile["pregnancy_baseline_title"])
        self.assertIn("11 Jun 2026 to 01 Oct 2026", tile["pregnancy_baseline_title"])
        self.assertNotIn("10 Jun 2026", tile["pregnancy_baseline_title"])
        self.assertNotIn("20 Dec 2026", tile["pregnancy_title"])
        self.assertAlmostEqual(tile["heat_detection"], (70 + 80 + 90) / 3)
        self.assertIn("01 Oct 2026 to 12 Nov 2026", tile["heat_title"])
        self.assertNotIn("20 Dec 2026", tile["heat_title"])

    def test_a_real_zero_counts_and_a_cycle_on_the_as_of_day_counts(self):
        self._save(
            "COF",
            [
                _rate_row(dt.date(2026, 10, 1), pregnancy_pct=30),
                _rate_row(dt.date(2026, 10, 22), pregnancy_pct=0, preg_eligible=10, pregnant=0),
                _rate_row(dt.date(2026, 11, 12), pregnancy_pct=40),
            ],
        )
        tile = self._tile("COF", dt.date(2026, 11, 12))
        self.assertAlmostEqual(tile["pregnancy_rate"], (30 + 0 + 40) / 3)
        self.assertIn("01 Oct 2026 to 12 Nov 2026", tile["pregnancy_title"])
        self.assertAlmostEqual(tile["pregnancy_baseline"], (30 + 0 + 40) / 3)

    def test_fewer_than_three_cycles_uses_the_ones_that_exist(self):
        self._save(
            "PRK",
            [
                _rate_row(dt.date(2026, 1, 1), pregnancy_pct=0, preg_eligible=10, pregnant=0),
                _rate_row(dt.date(2026, 1, 22), heat_detection_pct=80, preg_eligible=0, pregnant=0, pregnancy_pct=0),
            ],
        )
        tile = self._tile("PRK", dt.date(2026, 12, 11))
        self.assertEqual(tile["pregnancy_rate"], 0)
        self.assertIsNone(tile["pregnancy_baseline"])
        self.assertEqual(
            tile["pregnancy_title"],
            "Recent pregnancy rate (big number): average of the last complete 21-day pregnancy rate, "
            "window ending 01 Jan 2026",
        )
        self.assertEqual(
            tile["pregnancy_baseline_title"],
            "6-month pregnancy rate: no complete 21-day pregnancy rate in the last 6 months "
            "(11 Jun 2026 to 11 Dec 2026)",
        )
        self.assertAlmostEqual(tile["heat_detection"], (70 + 80) / 2)

    def test_six_months_before_a_short_month_uses_the_last_day(self):
        self._save(
            "ALH",
            [
                _rate_row(dt.date(2025, 2, 27), pregnancy_pct=10),
                _rate_row(dt.date(2025, 2, 28), pregnancy_pct=20),
                _rate_row(dt.date(2024, 2, 28), pregnancy_pct=30),
                _rate_row(dt.date(2024, 2, 29), pregnancy_pct=40),
            ],
        )
        ordinary = self._tile("ALH", dt.date(2025, 8, 31))
        self.assertAlmostEqual(ordinary["pregnancy_baseline"], 20)
        self.assertNotIn("27 Feb 2025", ordinary["pregnancy_baseline_title"])
        self.assertIn("28 Feb 2025", ordinary["pregnancy_baseline_title"])
        leap = self._tile("ALH", dt.date(2024, 8, 31))
        self.assertAlmostEqual(leap["pregnancy_baseline"], 40)
        self.assertNotIn("28 Feb 2024", leap["pregnancy_baseline_title"])
        self.assertIn("29 Feb 2024", leap["pregnancy_baseline_title"])

    def test_no_windows_says_so(self):
        with get_session() as db:
            db.query(HerdPregRateTotal).delete()
        tile = self._tile("BNK", dt.date(2026, 12, 11))
        self.assertIsNone(tile["pregnancy_rate"])
        self.assertIsNone(tile["pregnancy_baseline"])
        self.assertEqual(
            tile["pregnancy_title"],
            "Recent pregnancy rate (big number): no complete 21-day pregnancy rate imported",
        )
        self.assertIsNone(tile["pregnancy_12_month"])
        self.assertIn("11 Jun 2026 to 11 Dec 2026", tile["pregnancy_baseline_title"])
        self.assertIsNone(tile["heat_detection"])
        self.assertIsNone(tile["heat_baseline"])
        self.assertEqual(tile["heat_title"], "No complete 21-day heat detection rate imported")
        self.assertEqual(
            tile["heat_baseline_title"],
            "No complete 21-day heat detection rate in the last 6 months (11 Jun 2026 to 11 Dec 2026)",
        )


class HeatDetectionWindowTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(HerdPregRate).delete()

    def _save(self, farm: str, rows: list[dict]) -> None:
        with get_session() as db:
            for row in rows:
                db.add(HerdPregRate(farm=farm, **row))

    def _tile(self, farm: str, as_of: dt.date) -> dict:
        with get_session() as db:
            return preg_rate_tile_sources(db, [farm], as_of=as_of)[farm]

    def test_last_three_and_six_months_skip_a_missing_heat_and_a_future_window(self):
        self._save(
            "COF",
            [
                _rate_row(dt.date(2026, 6, 10), heat_detection_pct=10),
                _rate_row(dt.date(2026, 6, 11), heat_detection_pct=60),
                _rate_row(dt.date(2026, 8, 1), heat_detection_pct=64),
                _rate_row(dt.date(2026, 9, 1), heat_detection_pct=None),
                _rate_row(dt.date(2026, 10, 1), heat_detection_pct=0),
                _rate_row(
                    dt.date(2026, 11, 12),
                    heat_detection_pct=75,
                    preg_eligible=0,
                    pregnant=0,
                    pregnancy_pct=0,
                ),
                _rate_row(dt.date(2026, 12, 20), heat_detection_pct=99),
            ],
        )
        tile = self._tile("COF", dt.date(2026, 12, 11))
        self.assertAlmostEqual(tile["heat_detection"], (64 + 0 + 75) / 3)
        self.assertAlmostEqual(tile["heat_baseline"], (60 + 64 + 0 + 75) / 4)
        self.assertEqual(
            tile["heat_title"],
            "Average of the last 3 complete 21-day heat detection rates, "
            "windows ending 01 Aug 2026 to 12 Nov 2026",
        )
        self.assertEqual(
            tile["heat_baseline_title"],
            "Average of the 4 complete 21-day heat detection rates "
            "ending in the last 6 months (11 Jun 2026 to 11 Dec 2026), "
            "windows ending 11 Jun 2026 to 12 Nov 2026",
        )

    def test_one_heat_window_uses_just_that_window(self):
        self._save("PRK", [_rate_row(dt.date(2026, 11, 12), heat_detection_pct=58)])
        tile = self._tile("PRK", dt.date(2026, 12, 11))
        self.assertEqual(tile["heat_detection"], 58)
        self.assertEqual(tile["heat_baseline"], 58)
        self.assertEqual(
            tile["heat_title"],
            "Average of the last complete 21-day heat detection rate, window ending 12 Nov 2026",
        )
        self.assertEqual(
            tile["heat_baseline_title"],
            "Average of the 1 complete 21-day heat detection rate "
            "ending in the last 6 months (11 Jun 2026 to 11 Dec 2026), "
            "window ending 12 Nov 2026",
        )

    def test_two_old_heat_windows_fill_the_big_figure_but_not_the_six_months(self):
        self._save(
            "ALH",
            [
                _rate_row(dt.date(2026, 1, 1), heat_detection_pct=50),
                _rate_row(dt.date(2026, 1, 22), heat_detection_pct=61),
            ],
        )
        tile = self._tile("ALH", dt.date(2026, 12, 11))
        self.assertAlmostEqual(tile["heat_detection"], (50 + 61) / 2)
        self.assertIsNone(tile["heat_baseline"])
        self.assertEqual(
            tile["heat_title"],
            "Average of the last 2 complete 21-day heat detection rates, "
            "windows ending 01 Jan 2026 to 22 Jan 2026",
        )
        self.assertEqual(
            tile["heat_baseline_title"],
            "No complete 21-day heat detection rate in the last 6 months (11 Jun 2026 to 11 Dec 2026)",
        )


def _every_21_days(end: dt.date, count: int, **overrides) -> list[dict]:
    rows = []
    for index in range(count):
        day = end - dt.timedelta(days=21 * (count - 1 - index))
        rows.append(_rate_row(day, **overrides))
    return rows


class FertilityIssueTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(HerdPregRate).delete()
            db.query(CowEvent).delete()
            db.query(HerdInventory).delete()

    def _save(self, farm: str, rows: list[dict]) -> None:
        with get_session() as db:
            for row in rows:
                db.add(HerdPregRate(farm=farm, **row))

    def _issues(self):
        from services.fertility_rate_issues import fertility_rate_issues

        with get_session() as db:
            return fertility_rate_issues(db)

    def test_a_point_or_two_is_not_an_issue(self):
        rows = _every_21_days(dt.date(2026, 10, 2), 7, pregnancy_pct=30, heat_detection_pct=70)
        rows[-1]["pregnancy_pct"] = 28
        rows[-1]["heat_detection_pct"] = 68
        self._save("COF", rows)
        self.assertEqual(self._issues(), [])

    def test_five_points_flags_pregnancy_and_ignores_an_unchecked_zero(self):
        rows = _every_21_days(dt.date(2026, 10, 2), 7, pregnancy_pct=30, heat_detection_pct=70)
        rows[-1].update(
            pregnancy_pct=20,
            pregnant=38,
            bred=87,
            heat_detection_pct=72,
        )
        rows.extend(
            [
                _rate_row(
                    dt.date(2026, 10, 23),
                    heat_detection_pct=70,
                    preg_eligible=0,
                    pregnant=0,
                    pregnancy_pct=0,
                    bred=10,
                ),
                _rate_row(
                    dt.date(2026, 11, 13),
                    heat_detection_pct=70,
                    preg_eligible=0,
                    pregnant=0,
                    pregnancy_pct=0,
                    bred=9,
                ),
            ]
        )
        self._save("COF", rows)
        issues = self._issues()
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(issue["farm"], "COF")
        self.assertEqual(issue["metric"], "pregnancy_rate")
        self.assertEqual(issue["label"], "Pregnancy rate")
        self.assertEqual(issue["value_text"], "20%")
        self.assertEqual(issue["baseline_text"], "30%")
        self.assertEqual(issue["href"], "/fertility/pregnancy-rates?farm=COF")
        self.assertNotIn("lines", issue)
        self.assertIn("02 Oct 2026", issue["comment"])
        self.assertIn("10 points under", issue["comment"])
        self.assertIn("Heat detection in that window was 72%", issue["comment"])
        self.assertIn("conception was 44% (38 of 87 bred)", issue["comment"])
        self.assertNotIn("13 Nov 2026", issue["comment"])
        self.assertNotIn("0 of 10", issue["comment"])
        self.assertNotIn("0 of 9", issue["comment"])

    def test_just_under_five_points_is_not_an_issue(self):
        rows = _every_21_days(dt.date(2026, 10, 2), 7, pregnancy_pct=30)
        rows[-2]["pregnancy_pct"] = 29
        rows[-1]["pregnancy_pct"] = 25
        self._save("ALH", rows)
        self.assertEqual(self._issues(), [])

    def test_five_and_a_half_points_is_an_issue(self):
        rows = _every_21_days(dt.date(2026, 10, 2), 7)
        for index, pct in enumerate((31, 30, 31, 30, 31, 30)):
            rows[index]["pregnancy_pct"] = pct
        rows[-1]["pregnancy_pct"] = 25
        self._save("BNK", rows)
        issue = self._issues()[0]
        self.assertEqual(issue["farm"], "BNK")
        self.assertIn("5.5 points under", issue["comment"])
        self.assertIn("30.5%", issue["comment"])
        self.assertEqual(issue["baseline_text"], "30.5%")

    def test_a_real_zero_pregnancy_rate_is_an_issue_and_an_unchecked_zero_is_not(self):
        real = _every_21_days(dt.date(2026, 6, 19), 7, pregnancy_pct=30)
        real[-1].update(pregnancy_pct=0, preg_eligible=10, pregnant=0, bred=10, heat_detection_pct=70)
        self._save("SFR", real)
        issue = self._issues()[0]
        self.assertEqual(issue["farm"], "SFR")
        self.assertIn("is 0%", issue["comment"])
        self.assertIn("conception was 0% (0 of 10 bred)", issue["comment"])

        with get_session() as db:
            db.query(HerdPregRate).delete()
        quiet = _every_21_days(dt.date(2026, 10, 2), 7, pregnancy_pct=30)
        quiet[-1]["pregnancy_pct"] = 29
        quiet.extend(
            [
                _rate_row(dt.date(2026, 10, 23), preg_eligible=0, pregnant=0, pregnancy_pct=0),
                _rate_row(dt.date(2026, 11, 13), preg_eligible=0, pregnant=0, pregnancy_pct=0),
            ]
        )
        self._save("SFR", quiet)
        self.assertEqual(self._issues(), [])

    def test_fewer_than_six_previous_windows_is_not_an_issue(self):
        rows = _every_21_days(dt.date(2026, 10, 2), 6, pregnancy_pct=40)
        rows[-1]["pregnancy_pct"] = 10
        self._save("PRK", rows)
        self.assertEqual(self._issues(), [])

    def test_two_farms_are_one_issue_with_a_line_each(self):
        from types import SimpleNamespace

        from services.auth import filter_issues_for_user

        for farm in ("BNK", "COF"):
            rows = _every_21_days(dt.date(2026, 10, 2), 7, pregnancy_pct=30)
            rows[-1]["pregnancy_pct"] = 20
            self._save(farm, rows)
        flat = _every_21_days(dt.date(2026, 10, 2), 7, pregnancy_pct=30)
        self._save("ALH", flat)
        issues = self._issues()
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(issue["farm"], "Farms")
        self.assertEqual(issue["metric"], "21_day_rates")
        self.assertEqual(issue["value_text"], "2")
        self.assertEqual(issue["baseline_text"], "farms")
        self.assertEqual([line["farm"] for line in issue["lines"]], ["BNK", "COF"])
        self.assertEqual(issue["comment"], "\n".join(line["line_text"] for line in issue["lines"]))
        self.assertTrue(issue["comment"].startswith("BNK pregnancy rate"))
        self.assertIn("\nCOF pregnancy rate", issue["comment"])

        cof_only = filter_issues_for_user(SimpleNamespace(visible_farms="COF"), issues)
        self.assertEqual(len(cof_only), 1)
        self.assertEqual(cof_only[0]["farm"], "COF")
        self.assertNotIn("lines", cof_only[0])
        self.assertNotIn("BNK", cof_only[0]["comment"])

        both = filter_issues_for_user(SimpleNamespace(visible_farms="COF,BNK"), issues)
        self.assertEqual(both[0]["value_text"], "2")
        self.assertEqual(filter_issues_for_user(SimpleNamespace(visible_farms="ALH"), issues), [])
        self.assertEqual(filter_issues_for_user(SimpleNamespace(visible_farms="NONE"), issues), [])

    def test_heat_drop_without_a_lactation_split_says_so(self):
        rows = _every_21_days(dt.date(2026, 11, 13), 7, heat_detection_pct=70, pregnancy_pct=30)
        rows[-1]["heat_detection_pct"] = 50
        self._save("COF", rows)
        issue = self._issues()[0]
        self.assertEqual(issue["metric"], "heat_detection")
        self.assertEqual(issue["value_text"], "50%")
        self.assertEqual(issue["baseline_text"], "70%")
        self.assertIn("13 Nov 2026", issue["comment"])
        self.assertIn("20 points under", issue["comment"])
        self.assertIn("cannot split this window by lactation", issue["comment"])
        self.assertNotIn("Lactation 1", issue["comment"])

    def test_heat_drop_names_the_lactation_group_and_the_counts(self):
        end = dt.date(2026, 11, 13)
        dates = [end - dt.timedelta(days=21 * (6 - index)) for index in range(7)]
        plan = [(day, 15, 20) for day in dates[:-1]] + [(dates[-1], 5, 20)]
        self._save_heat("COF", plan, latest_heat=50)
        self._seed_bred("COF", plan, event_lact=True)
        issue = self._issues()[0]
        self.assertEqual(issue["farm"], "COF")
        self.assertEqual(issue["metric"], "heat_detection")
        self.assertIn(
            "Lactation 1 dropped: 5 cows bred, against an average of 15 in the previous six windows.",
            issue["comment"],
        )
        self.assertIn(
            "Lactation greater than 3: 20 cows bred, against an average of 20 in the previous six windows.",
            issue["comment"],
        )
        self.assertNotIn("cannot split", issue["comment"])
        self.assertNotIn("Neither group dropped", issue["comment"])

    def test_both_lactation_groups_and_neither_group(self):
        end = dt.date(2026, 11, 13)
        dates = [end - dt.timedelta(days=21 * (6 - index)) for index in range(7)]
        both = [(day, 15, 20) for day in dates[:-1]] + [(dates[-1], 5, 10)]
        self._save_heat("ALH", both, latest_heat=40)
        self._seed_bred("ALH", both, event_lact=True)
        both_issue = self._issues()[0]
        self.assertIn("Lactation 1 dropped: 5 cows bred", both_issue["comment"])
        self.assertIn("Lactation greater than 3 dropped: 10 cows bred", both_issue["comment"])

        with get_session() as db:
            db.query(HerdPregRate).delete()
            db.query(CowEvent).delete()
        steady = [(day, 15, 20) for day in dates]
        self._save_heat("ALH", steady, latest_heat=50)
        self._seed_bred("ALH", steady, event_lact=True)
        steady_issue = self._issues()[0]
        self.assertIn("Lactation 1: 15 cows bred, against an average of 15", steady_issue["comment"])
        self.assertIn("Lactation greater than 3: 20 cows bred, against an average of 20", steady_issue["comment"])
        self.assertIn("Neither group dropped.", steady_issue["comment"])

    def test_inventory_can_supply_lactation_and_a_later_lactation_cannot(self):
        end = dt.date(2026, 11, 13)
        dates = [end - dt.timedelta(days=21 * (6 - index)) for index in range(7)]
        plan = [(day, 15, 20) for day in dates[:-1]] + [(dates[-1], 5, 20)]
        self._save_heat("PRK", plan, latest_heat=50)
        self._seed_bred("PRK", plan, event_lact=False, fresh_on=dt.date(2026, 1, 1))
        issue = self._issues()[0]
        self.assertIn("Lactation 1 dropped: 5 cows bred", issue["comment"])

        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdInventory).delete()
        self._seed_bred("PRK", plan, event_lact=False, fresh_on=dt.date(2026, 12, 1))
        late = self._issues()[0]
        self.assertIn("cannot split this window by lactation", late["comment"])
        self.assertNotIn("Lactation 1 dropped", late["comment"])

    def test_a_partial_event_file_is_not_used_as_a_split(self):
        rows = _every_21_days(dt.date(2026, 11, 13), 7, heat_detection_pct=70, bred=25)
        rows[-1]["heat_detection_pct"] = 50
        self._save("COF", rows)
        with get_session() as db:
            db.add(CowEvent(farm="COF", cow_id="1", event="BRED", event_date=dt.date(2026, 11, 13), lact=1))
            db.add(CowEvent(farm="COF", cow_id="2", event="BRED", event_date=dt.date(2026, 11, 13), lact=4))
        issue = self._issues()[0]
        self.assertIn("cannot split this window by lactation", issue["comment"])
        self.assertNotIn("Lactation 1", issue["comment"])

    def test_both_rates_on_one_farm_stay_one_line(self):
        rows = _every_21_days(dt.date(2026, 10, 2), 7, pregnancy_pct=30, heat_detection_pct=70, bred=87, pregnant=30)
        rows[-1].update(pregnancy_pct=20, heat_detection_pct=50, pregnant=38, bred=87)
        self._save("COF", rows)
        issues = self._issues()
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(issue["farm"], "COF")
        self.assertEqual(issue["metric"], "21_day_rates")
        self.assertEqual(issue["label"], "21-day rates")
        self.assertEqual(issue["value_text"], "20% · 50%")
        self.assertEqual(issue["baseline_text"], "30% · 70%")
        self.assertNotIn("lines", issue)
        self.assertIn("conception was 44% (38 of 87 bred)", issue["comment"])
        self.assertIn("Heat detection for the window ending 02 Oct 2026 is 50%", issue["comment"])
        self.assertIn("cannot split this window by lactation", issue["comment"])

    def test_conception_issues_include_the_rate_drop(self):
        from services.conception_report import conception_issues

        rows = _every_21_days(dt.date(2026, 10, 2), 7, pregnancy_pct=30)
        rows[-1]["pregnancy_pct"] = 20
        self._save("COF", rows)
        with get_session() as db:
            issues = [issue for issue in conception_issues(db) if issue.get("metric") == "pregnancy_rate"]
        self.assertEqual([issue["farm"] for issue in issues], ["COF"])

    def _save_heat(self, farm: str, plan: list[tuple[dt.date, int, int]], *, latest_heat: int) -> None:
        rows = []
        for index, (day, first, older) in enumerate(plan):
            heat = latest_heat if index == len(plan) - 1 else 70
            rows.append(
                _rate_row(
                    day,
                    bred=first + older,
                    heat_detection_pct=heat,
                    pregnancy_pct=30,
                    pregnant=30,
                    preg_eligible=100,
                )
            )
        self._save(farm, rows)

    def _seed_bred(self, farm: str, plan: list[tuple[dt.date, int, int]], *, event_lact: bool, fresh_on: dt.date | None = None) -> None:
        events = []
        inventory = []
        for day, first, older in plan:
            groups = ((1, first), (4, older))
            for lact, count in groups:
                for number in range(count):
                    cow_id = f"{farm}-{day.isoformat()}-{lact}-{number}"
                    events.append(
                        {
                            "farm": farm,
                            "cow_id": cow_id,
                            "event": "BRED",
                            "event_date": day,
                            "lact": lact if event_lact else None,
                        }
                    )
                    if not event_lact:
                        inventory.append({"farm": farm, "cow_id": cow_id, "lact": lact, "fdat": fresh_on})
        with get_session() as db:
            if events:
                db.bulk_insert_mappings(CowEvent, events)
            if inventory:
                db.bulk_insert_mappings(HerdInventory, inventory)


if __name__ == "__main__":
    unittest.main()
