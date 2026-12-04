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

from services.database import CowEvent, HerdInventory, HerdPregRate, get_session, init_db  # noqa: E402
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
            # The two unchecked windows (Pg Elig 0) are in the sums.
            # Heat and preg percentages are the sums, not an average of the column.
            self.assertEqual(
                table["total"],
                {
                    "breed_eligible": 2357,
                    "bred": 1543,
                    "heat_detection_pct": 65,
                    "preg_eligible": 2124,
                    "pregnant": 654,
                    "pregnancy_pct": 31,
                    "aborts": 46,
                },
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
            ">Total</td>\n                  <td>2357</td>\n                  <td>1543</td>\n"
            "                  <td>65%</td>\n                  <td>2124</td>\n                  <td>654</td>\n"
            "                  <td>31%</td>\n                  <td>46</td>"
        )
        self.assertEqual(html.count(total_row), 5)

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
        self.assertEqual(one_html.count(">Total</td>\n                  <td>2357</td>"), 1)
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

    def _save(self, farm: str, rows: list[dict]) -> None:
        with get_session() as db:
            for row in rows:
                db.add(HerdPregRate(farm=farm, **row))

    def _tables(self, farms: list[str]):
        with get_session() as db:
            return pregnancy_rate_tables(db, farms)["tables"]

    def test_unchecked_cycles_are_in_the_sum_and_percents_are_not_averaged(self):
        self._save(
            "COF",
            [
                _rate_row(
                    dt.date(2026, 1, 1),
                    breed_eligible=10,
                    bred=5,
                    heat_detection_pct=50,
                    preg_eligible=10,
                    pregnant=4,
                    pregnancy_pct=40,
                    aborts=1,
                ),
                _rate_row(
                    dt.date(2026, 1, 22),
                    breed_eligible=8,
                    bred=6,
                    heat_detection_pct=75,
                    preg_eligible=0,
                    pregnant=0,
                    pregnancy_pct=0,
                    aborts=2,
                ),
            ],
        )
        # A second farm must not be added into COF.
        self._save(
            "ALH",
            [
                _rate_row(
                    dt.date(2026, 1, 1),
                    breed_eligible=2,
                    bred=1,
                    heat_detection_pct=50,
                    preg_eligible=100,
                    pregnant=1,
                    pregnancy_pct=1,
                    aborts=0,
                ),
            ],
        )
        tables = {table["farm"]: table for table in self._tables(["COF", "ALH"])}
        self.assertEqual(list(tables), ["ALH", "COF"])
        # Heat percents on the rows average to 62.5; the sum is 11/18 = 61%.
        # Preg percents average to 20; the sum is 4/10 = 40%.
        self.assertEqual(
            tables["COF"]["total"],
            {
                "breed_eligible": 18,
                "bred": 11,
                "heat_detection_pct": 61,
                "preg_eligible": 10,
                "pregnant": 4,
                "pregnancy_pct": 40,
                "aborts": 3,
            },
        )
        self.assertEqual(tables["ALH"]["total"]["breed_eligible"], 2)
        self.assertEqual(tables["ALH"]["total"]["preg_eligible"], 100)
        self.assertEqual(len(tables["COF"]["rows"]), 2)

    def test_a_half_percent_rounds_half_to_even_like_a_cycle_row(self):
        # 1/8 is 12.5%. The file stores 87/120 (72.5%) as 72, half to even.
        self._save(
            "BNK",
            [_rate_row(dt.date(2026, 3, 1), breed_eligible=8, bred=1, preg_eligible=8, pregnant=3)],
        )
        total = self._tables(["BNK"])[0]["total"]
        self.assertEqual(total["heat_detection_pct"], 12)
        self.assertEqual(total["pregnancy_pct"], 38)

    def test_a_zero_denominator_shows_zero_percent(self):
        self._save(
            "SFR",
            [
                _rate_row(
                    dt.date(2026, 4, 1),
                    breed_eligible=0,
                    bred=0,
                    heat_detection_pct=0,
                    preg_eligible=0,
                    pregnant=0,
                    pregnancy_pct=0,
                    aborts=0,
                )
            ],
        )
        total = self._tables(["SFR"])[0]["total"]
        self.assertEqual(total["heat_detection_pct"], 0)
        self.assertEqual(total["pregnancy_pct"], 0)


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
