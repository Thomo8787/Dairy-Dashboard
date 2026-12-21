"""Cow Health 12-month totals, the retained placenta tile, and the period toggle.

Set TEST_DATABASE_URL to run these against Postgres. SQLite is the default.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import random
import tempfile
import unittest

if os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
else:
    _fd, _DB_PATH = tempfile.mkstemp(prefix="cow-health-12-month-", suffix=".sqlite")
    os.close(_fd)
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.database import AppSetting, CowEvent, HerdInventory, User, get_session, init_db  # noqa: E402
from services.events_common import (  # noqa: E402
    EVENT_PAGE_TYPES,
    _clinical_mastitis_cases,
    _fetch_disease_event_records,
    _sql_disease_episodes,
    build_home_herd_summary,
    cow_health_12_month_counts,
    filter_disease_episode_records,
    health_issues,
)
from services.health_tile_display import health_tile_period, save_health_tile_period  # noqa: E402
from services.home_tiles import stored_herd_summary  # noqa: E402

import app as dashboard  # noqa: E402


def _clear(db) -> None:
    db.query(CowEvent).delete()
    db.query(HerdInventory).delete()
    db.query(AppSetting).filter(AppSetting.key.like("home.tiles.%")).delete(
        synchronize_session=False
    )


class TwelveMonthCountTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            _clear(db)

    def _event(self, db, cow_id, event, days_ago, *, farm="ALH", lact=2, remark=None, dest=None, etag=None):
        db.add(
            CowEvent(
                cow_id=cow_id,
                etag=etag,
                event=event,
                event_date=self.today - dt.timedelta(days=days_ago),
                lact=lact,
                farm=farm,
                remark=remark,
                dest=dest,
            )
        )

    def test_sql_episodes_match_the_python_episode_rule(self):
        rng = random.Random(8)
        records = []
        with get_session() as db:
            for index in range(400):
                cow = f"cow-{rng.randrange(40)}"
                event = rng.choice(("MAST", "LAME", "RP", "METR", "PNEU", "DA", "MF"))
                days_ago = rng.randrange(0, 390)
                lact = rng.choice((0, 1, 2, 3))
                farm = rng.choice(("ALH", "SFR"))
                self._event(db, cow, event, days_ago, farm=farm, lact=lact)
                records.append(
                    {
                        "cow_id": cow,
                        "etag": None,
                        "event": event,
                        "event_date": self.today - dt.timedelta(days=days_ago),
                        "farm": farm,
                        "lact": lact,
                    }
                )
            # Every 5 days: day 0 counts, day 5 does not, day 10 counts again
            # because the gap is from the last row that counted.
            for days_ago in (100, 95, 90, 85):
                self._event(db, "chain", "LAME", days_ago, farm="ALH")
                records.append(
                    {
                        "cow_id": "chain",
                        "etag": None,
                        "event": "LAME",
                        "event_date": self.today - dt.timedelta(days=days_ago),
                        "farm": "ALH",
                        "lact": 2,
                    }
                )
            # No cow number and no tag: every row counts.
            for _ in range(2):
                self._event(db, None, "RP", 20, farm="SFR")
                records.append(
                    {
                        "cow_id": None,
                        "etag": None,
                        "event": "RP",
                        "event_date": self.today - dt.timedelta(days=20),
                        "farm": "SFR",
                        "lact": 2,
                    }
                )

        start = self.today - dt.timedelta(days=365)
        expected: dict[str, dict[str, int]] = {"ALH": {}, "SFR": {}}
        for record in filter_disease_episode_records(records):
            if record["lact"] < 1 or record["event_date"] < start:
                continue
            by_code = expected[record["farm"]]
            by_code[record["event"]] = by_code.get(record["event"], 0) + 1

        with get_session() as db:
            found = _sql_disease_episodes(db, ["ALH", "SFR"], start, self.today)
            python_mastitis = _clinical_mastitis_cases(db, ["ALH", "SFR"], start, self.today)
        self.assertEqual(found, expected)
        self.assertEqual(
            {farm: found[farm].get("MAST", 0) for farm in found},
            python_mastitis,
        )

    def test_each_tile_totals_the_last_12_months(self):
        with get_session() as db:
            self._event(db, "d1", "DIED", 10)
            self._event(db, "d2", "DIED", 200, remark="  bvd ")
            self._event(db, "tb", "DIED", 50, remark="TB")
            self._event(db, "old", "DIED", 370)
            self._event(db, "heifer", "DIED", 40, lact=0)
            self._event(db, "c1", "DIED", 30, remark="cert 4")
            self._event(db, "c2", "DIED", 300, dest="CNIELD")
            self._event(db, "c3", "DIED", 100, remark="OFS")
            self._event(db, "rp1", "RP", 5)
            self._event(db, "rp1", "RP", 9)
            self._event(db, "rp2", "RP", 250)
            self._event(db, "rp3", "RP", 60, lact=0)
            self._event(db, "rp4", "RP", 400)
            self._event(db, "m1", "MAST", 45)
            self._event(db, "m1", "MAST", 80)
            self._event(db, "mf", "MF", 120)
            self._event(db, "t1", "FOOTRIM", 20)
            self._event(db, "t1", "FOOTRIM", 200)
            self._event(db, "t2", "LAME", 300)
            self._event(db, None, "FOOTRIM", 100, etag="UK123")
            self._event(db, "t3", "FOOTRIM", 10, lact=0)
            self._event(db, "x", "MAST", 10, farm="COF")
            for index in range(40):
                db.add(HerdInventory(cow_id=f"alh-{index}", farm="ALH", lact=2))

        with get_session() as db:
            counts = cow_health_12_month_counts(db, ["ALH", "COF"], self.today)
            summary = build_home_herd_summary(db)
        alh = counts["ALH"]
        self.assertEqual(alh["mortality"], 2)
        self.assertEqual(alh["certs"], 3)
        self.assertEqual(alh["retained_placenta"], 2)
        self.assertEqual(alh["mastitis"], 2)
        self.assertEqual(alh["milk_fever"], 1)
        self.assertEqual(alh["lameness"], 1)
        self.assertEqual(alh["foot_trim"], 3)
        self.assertEqual(alh["metritis"], 0)
        self.assertEqual(alh["heifer_metritis"], 0)
        self.assertEqual(counts["COF"]["mastitis"], 1)

        row = next(item for item in summary["farms"] if item["farm"] == "ALH")
        self.assertEqual(row["retained_placenta"], 1)
        self.assertEqual(row["retained_placenta_title"], "Count in the last 30 days")
        self.assertEqual(row["heifer_metritis_title"], "Count in the last 30 days")
        self.assertEqual(row["discharge_title"], "Count in the last 30 days")
        self.assertEqual(row["gut_upset_title"], "Count in the last 30 days")
        self.assertEqual(row["fresh_rumination_title"], "Count in the last 30 days")
        self.assertEqual(row["misc_illness_title"], "Count in the last 30 days")
        self.assertIn(row["retained_placenta_status"], ("green", "yellow", "red"))
        self.assertEqual(row["retained_placenta_12_month"], 2)
        self.assertEqual(row["retained_placenta_12_month_pct"], 5.0)
        self.assertEqual(row["mortality_12_month"], 2)
        self.assertEqual(row["mortality_12_month_pct"], 5.0)
        self.assertEqual(row["certs_12_month"], 3)
        self.assertEqual(row["foot_trim_12_month"], 3)
        self.assertEqual(row["foot_trim_12_month_pct"], 7.5)
        self.assertEqual(row["discharge_12_month"], 0)
        self.assertEqual(row["gut_upset_12_month"], 0)
        self.assertNotIn("transition_fail", row)
        self.assertEqual(row["mastitis_12_month"], 2)
        self.assertIn("mastitis_per_100", row)
        self.assertIn("12 months", row["health_12_month_title"])
        sfr = next(item for item in summary["farms"] if item["farm"] == "SFR")
        self.assertEqual(sfr["mortality_12_month"], 0)
        self.assertIsNone(sfr["mortality_12_month_pct"])

    def test_heifer_metritis_counts_lactation_1_only_and_stays_green(self):
        with get_session() as db:
            self._event(db, "h1", "METR", 5, lact=1)
            self._event(db, "h1", "METR", 8, lact=1)
            self._event(db, "h2", "METR", 12, lact=1)
            self._event(db, "cow", "METR", 6, lact=2)
            self._event(db, "older", "METR", 40, lact=3)
            self._event(db, "calf", "METR", 4, lact=0)
            self._event(db, "year", "METR", 200, lact=1)
            self._event(db, "old-cow", "METR", 180, lact=4)
            for index in range(10):
                db.add(HerdInventory(cow_id=f"herd-{index}", farm="ALH", lact=2))

        with get_session() as db:
            counts = cow_health_12_month_counts(db, ["ALH"], self.today)
            summary = build_home_herd_summary(db)
        self.assertEqual(counts["ALH"]["heifer_metritis"], 3)
        self.assertEqual(counts["ALH"]["metritis"], 6)
        row = next(item for item in summary["farms"] if item["farm"] == "ALH")
        self.assertEqual(row["heifer_metritis"], 2)
        self.assertEqual(row["metritis"], 3)
        self.assertEqual(row["heifer_metritis_avg_30d_120"], 0.0)
        self.assertEqual(row["heifer_metritis_12_month"], 3)
        self.assertEqual(row["heifer_metritis_pct"], 20.0)
        self.assertEqual(row["heifer_metritis_12_month_pct"], 30.0)
        self.assertEqual(row["heifer_metritis_status"], "green")
        self.assertNotEqual(row["metritis_status"], "green")

    def test_a_snapshot_without_the_12_month_figures_is_rebuilt_once(self):
        old = {
            "farms": [{"farm": "ALH", "mastitis": 1, "cows": 0, "mastitis_per_100": None}],
            "youngstock": {},
            "calves": {},
            "beef_calves": [],
            "dnb_heifers": [],
        }
        with get_session() as db:
            self._event(db, "rp1", "RP", 100)
            db.add(AppSetting(key="home.tiles.herd_summary", value=json.dumps(old)))
        with get_session() as db:
            summary = stored_herd_summary(db)
        alh = next(item for item in summary["farms"] if item["farm"] == "ALH")
        self.assertEqual(alh["retained_placenta_12_month"], 1)
        with get_session() as db:
            saved = json.loads(
                db.query(AppSetting).filter(AppSetting.key == "home.tiles.herd_summary").one().value
            )
        self.assertIn("retained_placenta_12_month", saved["farms"][0])
        self.assertIn("discharge_12_month", saved["farms"][0])
        self.assertNotIn("transition_fail_12_month", saved["farms"][0])
        self.assertEqual(saved.get("gut_upset_codes"), "cof-gutups")

    def test_the_four_tiles_count_like_retained_placenta_and_stay_green(self):
        with get_session() as db:
            # Three days apart is one episode. Nine days apart is two.
            self._event(db, "a", "DISCHAR", 2)
            self._event(db, "a", "DISCHAR", 5)
            self._event(db, "b", "DISCHAR", 1)
            self._event(db, "b", "DISCHAR", 10)
            self._event(db, "c", "DISCHAR", 50)
            self._event(db, "heifer", "DISCHAR", 3, lact=0)
            self._event(db, "old", "DISCHAR", 400)
            for index in range(6):
                self._event(db, f"gut-{index}", "GUTUP", 1)
            self._event(db, "rum", "FRHRUM", 8)
            self._event(db, "misc", "ILLMISC", 12)
            self._event(db, "fail", "TRANSF", 4)
            self._event(db, "other", "DISCHAR", 6, farm="SFR")
            for index in range(40):
                db.add(HerdInventory(cow_id=f"alh-{index}", farm="ALH", lact=2))

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = health_issues(db)
        row = next(item for item in summary["farms"] if item["farm"] == "ALH")
        self.assertEqual(row["discharge"], 3)
        self.assertEqual(row["discharge_avg_30d_120"], 0.3)
        self.assertEqual(row["discharge_12_month"], 4)
        self.assertEqual(row["discharge_pct"], 7.5)
        self.assertEqual(row["discharge_12_month_pct"], 10.0)
        self.assertEqual(row["gut_upset"], 6)
        self.assertEqual(row["gut_upset_12_month"], 6)
        self.assertEqual(row["fresh_rumination"], 1)
        self.assertEqual(row["misc_illness"], 1)
        self.assertNotIn("transition_fail", row)
        for metric in (
            "discharge",
            "gut_upset",
            "fresh_rumination",
            "misc_illness",
        ):
            self.assertEqual(row[f"{metric}_status"], "green", metric)
        sfr = next(item for item in summary["farms"] if item["farm"] == "SFR")
        self.assertEqual(sfr["discharge"], 1)
        self.assertEqual(sfr["discharge_status"], "green")
        self.assertEqual(sfr["gut_upset"], 0)
        self.assertEqual(sfr["gut_upset_status"], "green")
        self.assertNotIn("discharge", summary["youngstock"])
        self.assertNotIn("discharge", summary["calves"])
        self.assertFalse(any(issue["metric"] in {
            "discharge",
            "gut_upset",
            "fresh_rumination",
            "misc_illness",
        } for issue in issues))
        self.assertNotIn("transition_fail", {issue["metric"] for issue in issues})

    def test_cof_gut_upset_counts_gutups_and_the_other_farms_count_gutup(self):
        with get_session() as db:
            # Two GUTUPS inside 7 days are one episode. A GUTUP on COF does not count.
            self._event(db, "cof-new", "GUTUPS", 2, farm="COF")
            self._event(db, "cof-new", "GUTUPS", 4, farm="COF")
            self._event(db, "cof-old-code", "GUTUP", 3, farm="COF")
            self._event(db, "cof-year", "GUTUPS", 40, farm="COF")
            self._event(db, "alh-code", "GUTUP", 1, farm="ALH")
            self._event(db, "alh-other", "GUTUPS", 1, farm="ALH")
            self._event(db, "bnk", "GUTUP", 6, farm="BNK")
            self._event(db, "sfr", "GUTUP", 8, farm="SFR")
            self._event(db, "prk", "GUTUP", 9, farm="PRK")
            for index in range(10):
                db.add(HerdInventory(cow_id=f"cof-{index}", farm="COF", lact=2))

        with get_session() as db:
            summary = build_home_herd_summary(db)
            filtered = _fetch_disease_event_records(
                db,
                event_types=("GUTUP",),
                selected_farms=["COF", "ALH"],
                effective_from=self.today - dt.timedelta(days=30),
                effective_to=self.today,
                selected_parity_groups=None,
                fiscal_year=None,
                selected_stock_groups=["dairy"],
            )
            everything = _fetch_disease_event_records(
                db,
                event_types=EVENT_PAGE_TYPES["disease"],
                selected_farms=["COF"],
                effective_from=self.today - dt.timedelta(days=365),
                effective_to=self.today,
                selected_parity_groups=None,
                fiscal_year=None,
                selected_stock_groups=["dairy"],
            )
        by_farm = {row["farm"]: row for row in summary["farms"]}
        self.assertEqual(summary["gut_upset_codes"], "cof-gutups")
        self.assertEqual(by_farm["COF"]["gut_upset"], 1)
        self.assertEqual(by_farm["COF"]["gut_upset_12_month"], 2)
        self.assertEqual(by_farm["COF"]["gut_upset_status"], "green")
        self.assertEqual(by_farm["ALH"]["gut_upset"], 1)
        self.assertEqual(by_farm["ALH"]["gut_upset_12_month"], 1)
        self.assertEqual(by_farm["ALH"]["gut_upset_status"], "green")
        self.assertEqual(by_farm["BNK"]["gut_upset"], 1)
        self.assertEqual(by_farm["SFR"]["gut_upset"], 1)
        self.assertEqual(by_farm["PRK"]["gut_upset"], 1)
        codes = {(row["farm"], row["event"]) for row in filtered}
        self.assertIn(("COF", "GUTUPS"), codes)
        self.assertNotIn(("COF", "GUTUP"), codes)
        self.assertIn(("ALH", "GUTUP"), codes)
        self.assertNotIn(("ALH", "GUTUPS"), codes)
        self.assertTrue(any(row["event"] == "GUTUPS" for row in everything))
        self.assertFalse(any(row["event"] == "GUTUP" for row in everything))


class TwelveMonthToggleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        with get_session() as db:
            _clear(db)
            db.query(AppSetting).filter(AppSetting.key.like("health_tile_%")).delete(
                synchronize_session=False
            )
            db.query(User).filter(User.email.like("cow-12-month-%")).delete(synchronize_session=False)
        cls.keeper = create_user(
            email="cow-12-month-keeper@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )
        cls.other = create_user(
            email="cow-12-month-other@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )

    def _client(self, user):
        client = dashboard.app.test_client()
        login = client.post("/login", data={"email": user.email, "password": "test-pass-123"})
        self.assertEqual(login.status_code, 302)
        return client

    def test_the_period_is_saved_for_that_user(self):
        with get_session() as db:
            self.assertEqual(health_tile_period(db, self.keeper.id), "30_days")
            save_health_tile_period(db, self.keeper.id, "12_month")
        with get_session() as db:
            self.assertEqual(health_tile_period(db, self.keeper.id), "12_month")
            self.assertEqual(health_tile_period(db, self.other.id), "30_days")
        with self.assertRaises(ValueError):
            with get_session() as db:
                save_health_tile_period(db, self.keeper.id, "6_month")

        client = self._client(self.keeper)
        other = self._client(self.other)
        self.assertEqual(client.get("/api/events/health-tile-period").get_json()["period"], "12_month")
        saved = other.post("/api/events/health-tile-period", json={"period": "12_month"})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(other.get("/api/events/health-tile-period").get_json()["period"], "12_month")
        back = other.post("/api/events/health-tile-period", json={"period": "30_days"})
        self.assertEqual(back.get_json()["period"], "30_days")
        self.assertEqual(client.get("/api/events/health-tile-period").get_json()["period"], "12_month")
        self.assertEqual(
            client.post("/api/events/health-tile-period", json={"period": "week"}).status_code,
            400,
        )
        anon = dashboard.app.test_client()
        self.assertEqual(anon.get("/api/events/health-tile-period").status_code, 401)

        html = client.get("/").get_data(as_text=True)
        row = html.split('class="home-screen-row"', 1)[1].split("<section", 1)[0]
        period = row.split('aria-label="Cow Health tile period"', 1)[1].split("</div>", 1)[0]
        self.assertIn('data-health-screen="health" hidden', period)
        self.assertIn(">30 Days<", period)
        self.assertIn(">12 Month<", period)
        self.assertIn('data-health-period="12_month" aria-checked="true"', period)
        self.assertIn('data-health-period="30_days" aria-checked="false"', period)
        # 30 Days and 12 Month sit in the gap. Count / % / Both stays after
        # them, on the right as on Youngstock Health.
        self.assertLess(row.find("Cow Health tile period"), row.find("Cow Health tile figures"))
        self.assertLess(row.find("Cow Health tile figures"), row.find("Youngstock Health tile figures"))
        self.assertNotIn("health-controls", row)
        with open(os.path.join(os.path.dirname(__file__), "..", "static", "css", "app.css")) as css:
            styles = css.read()
        self.assertIn(
            ".home-screen-row:has(> .health-period:not([hidden])) > .health-period {\n"
            "  flex: 1 0 auto;\n"
            "  justify-content: center;\n"
            "  margin-left: 0;\n"
            "}",
            styles,
        )
        self.assertIn(
            ".home-screen-row:has(> .health-period:not([hidden])) > .health-display:not(.health-period):not([hidden]) {\n"
            "  margin-left: 0;\n"
            "}",
            styles,
        )
        self.assertNotIn(".health-controls {", styles)
        self.assertNotIn(".health-display.health-period {", styles)
        # Tiles size to their content, so a row's label area is its longest label.
        self.assertNotIn("min-height: 7.15rem", styles)
        self.assertNotIn("max-height: 7.15rem", styles)
        self.assertEqual(row.count("data-health-period="), 2)
        self.assertIn('fetch("/api/events/health-tile-period"', html)
        self.assertIn('tile.closest("#home-health")', html)
        self.assertIn("`${metric}_12_month_pct`", html)

        other_html = other.get("/").get_data(as_text=True)
        self.assertIn('data-health-period="30_days" aria-checked="true"', other_html)

    def test_cow_tiles_are_in_the_new_order_with_retained_placenta(self):
        html = self._client(self.keeper).get("/").get_data(as_text=True)
        cow = html.split('id="home-health"', 1)[1].split("</section>", 1)[0]
        young = html.split('id="home-youngstock-health"', 1)[1].split("</section>", 1)[0]
        order = [
            "mortality",
            "certs",
            "mastitis",
            "lameness",
            "retained_placenta",
            "metritis",
            "heifer_metritis",
            "discharge",
            "gut_upset",
            "fresh_rumination",
            "misc_illness",
            "milk_fever",
            "pneumonia",
            "da",
            "foot_trim",
        ]
        first_farm = cow.split('class="home-farm-block"')[1]
        lines = first_farm.split('class="home-widgets"')
        self.assertEqual(len(lines), 3)
        first_line, second_line = lines[1], lines[2]
        self.assertEqual(
            [metric for metric in order if f'data-metric="{metric}"' in first_line],
            [
                "mortality",
                "certs",
                "mastitis",
                "lameness",
                "retained_placenta",
                "metritis",
                "heifer_metritis",
                "discharge",
            ],
        )
        self.assertEqual(
            [metric for metric in order if f'data-metric="{metric}"' in second_line],
            [
                "gut_upset",
                "fresh_rumination",
                "misc_illness",
                "milk_fever",
                "pneumonia",
                "da",
                "foot_trim",
            ],
        )
        self.assertEqual(cow.count('class="home-widgets"'), 10)
        with open(os.path.join(os.path.dirname(__file__), "..", "static", "css", "app.css")) as css:
            styles = css.read()
        health_grid = styles.split("#home-health .home-widgets {", 1)[1].split("}", 1)[0]
        self.assertIn("repeat(8, minmax(0, var(--home-tile-w)))", health_grid)
        self.assertIn(
            "width: min(100%, calc(8 * var(--home-tile-w) + 7 * var(--home-tile-gap)))",
            health_grid,
        )
        self.assertIn("gap: var(--home-tile-gap);", health_grid)
        self.assertIn("--home-tile-w: 9.5rem;", styles)
        self.assertIn("--home-tile-h: 7.55rem;", styles)
        self.assertIn("#home-health .home-widgets + .home-widgets {\n  margin-top: var(--home-tile-gap);", styles)
        phone = styles.split("@media (max-width: 560px) {\n  .home-production .home-widget {", 1)[1]
        self.assertIn("#home-health .home-widgets {\n    display: flex;\n    flex-wrap: wrap;", phone)
        self.assertIn("#home-fertility .home-widget,\n  #home-health .home-widget,\n  #home-youngstock-health .home-widget,\n  #home-calving-yard .home-widget,\n  .calving-yard-technicians-page .home-widget {", phone)
        self.assertIn("flex: 1 1 6.75rem;", phone)
        positions = [first_farm.find(f'data-metric="{metric}"') for metric in order]
        self.assertNotIn(-1, positions)
        self.assertEqual(positions, sorted(positions))
        self.assertIn(">Retained placenta<", first_farm)
        self.assertIn('data-metric="retained_placenta"', first_farm)
        self.assertIn('data-metric="heifer_metritis"', first_farm)
        self.assertIn('data-metric="discharge"', first_farm)
        self.assertIn('data-metric="gut_upset"', cow)
        self.assertIn('data-metric="fresh_rumination"', cow)
        self.assertIn('data-metric="misc_illness"', cow)
        # Each cow Health value uses the same native title hover as Fertility.
        for metric in order:
            tile = first_farm.split(f'data-metric="{metric}"', 1)[1].split("</a>", 1)[0]
            self.assertIn(
                '<p class="widget-title" title="Count in the last 30 days">',
                tile,
                metric,
            )
        self.assertIn(">Discharge<", first_farm)
        self.assertIn(">Gut Upset<", first_farm)
        self.assertIn(">Fresh Rumination<", first_farm)
        self.assertIn(">Misc Illness<", first_farm)
        self.assertNotIn(">Transition Fail<", cow)
        self.assertNotIn('data-metric="transition_fail"', cow)
        self.assertLess(first_farm.find(">Metritis<"), first_farm.find(">Heifer Metritis<"))
        self.assertLess(first_farm.find(">Heifer Metritis<"), first_farm.find(">Discharge<"))
        self.assertIn("disease=METR", first_farm)
        self.assertIn("lact=1", first_farm)
        self.assertLess(first_farm.find(">Misc Illness<"), first_farm.find(">Milk fever<"))
        self.assertIn("disease=RP", cow)
        self.assertIn("disease=DISCHAR", cow)
        self.assertIn("disease=GUTUP", cow)
        self.assertIn("disease=FRHRUM", cow)
        self.assertIn("disease=ILLMISC", cow)
        self.assertNotIn("disease=TRANSF", cow)
        self.assertIn("stock=dairy", cow)
        self.assertIn('discharge: "discharge_avg_30d_120"', html)
        self.assertNotIn('transition_fail: "transition_fail_avg_30d_120"', html)
        self.assertNotIn("retained_placenta", young)
        self.assertNotIn('data-metric="discharge"', young)
        self.assertNotIn("data-health-period", young)
        disease = self._client(self.keeper).get("/events/disease?farm=ALH&disease=FRHRUM&stock=dairy")
        disease_html = disease.get_data(as_text=True)
        self.assertIn(
            '<option value="FRHRUM" selected>Fresh Rumination</option>',
            disease_html,
        )
        self.assertNotIn("Transition Fail", disease_html)
        self.assertNotIn('value="TRANSF"', disease_html)


if __name__ == "__main__":
    unittest.main()
