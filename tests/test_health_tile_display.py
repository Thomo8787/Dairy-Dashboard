"""Health tiles can show a count, a percentage of that tile's group, or both."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from decimal import Decimal
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="health-display-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.database import AppSetting, CowEvent, HerdInventory, User, get_session, init_db  # noqa: E402
from services.events_common import (  # noqa: E402
    build_home_herd_summary,
    cases_per_100_cows,
    health_tile_percent,
)
from services.health_tile_display import health_tile_display, save_health_tile_display  # noqa: E402
from services.home_tiles import stored_herd_summary  # noqa: E402

import app as dashboard  # noqa: E402


def _birthday(on: dt.date, months: int) -> dt.date:
    """Birth date whose completed age on ``on`` is exactly ``months``."""
    month_index = on.month - 1 - months
    year = on.year + month_index // 12
    month = month_index % 12 + 1
    last = (dt.date(year + (month == 12), 1 if month == 12 else month + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(year, month, min(on.day, last))


class HealthTilePercentTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdInventory).delete()
            db.query(AppSetting).filter(AppSetting.key.like("home.tiles.%")).delete(
                synchronize_session=False
            )

    def _died(self, db, cow_id: str, days_ago: int, farm: str = "ALH") -> None:
        db.add(
            CowEvent(
                cow_id=cow_id,
                event="DIED",
                event_date=self.today - dt.timedelta(days=days_ago),
                lact=2,
                farm=farm,
            )
        )

    def _cows(self, db, farm: str, count: int, lact: float) -> None:
        for index in range(count):
            db.add(
                HerdInventory(
                    cow_id=f"{farm}-{lact}-{index}",
                    farm=farm,
                    lact=lact,
                )
            )

    def test_cases_per_100_cows_uses_the_annual_formula(self):
        self.assertEqual(cases_per_100_cows(60, Decimal(200)), 30.0)
        self.assertEqual(cases_per_100_cows(1, 3), 33.3)
        self.assertEqual(cases_per_100_cows(0, 200), 0.0)
        self.assertIsNone(cases_per_100_cows(60, 0))
        self.assertIsNone(cases_per_100_cows(60, None))
        self.assertIsNone(cases_per_100_cows(None, 200))

    def test_mastitis_rate_is_12_month_cases_over_average_milking_cows(self):
        start = self.today - dt.timedelta(days=365)
        with get_session() as db:
            for index in range(200):
                db.add(
                    HerdInventory(
                        cow_id=f"milk-{index}",
                        farm="SFR",
                        lact=2,
                        rpro="PREG",
                        fdat=start - dt.timedelta(days=30),
                    )
                )
            db.add(
                HerdInventory(
                    cow_id="dry",
                    farm="SFR",
                    lact=3,
                    rpro="DRY",
                    fdat=start - dt.timedelta(days=80),
                )
            )
            db.add(
                CowEvent(
                    cow_id="dry",
                    event="DRY",
                    event_date=start - dt.timedelta(days=40),
                    lact=3,
                    farm="SFR",
                )
            )
            db.add(
                CowEvent(
                    cow_id="heifer",
                    event="MAST",
                    event_date=self.today - dt.timedelta(days=10),
                    lact=0,
                    farm="SFR",
                )
            )
            db.add(
                CowEvent(
                    cow_id="old",
                    event="MAST",
                    event_date=start - dt.timedelta(days=2),
                    lact=2,
                    farm="SFR",
                )
            )
            for index in range(60):
                db.add(
                    CowEvent(
                        cow_id=f"case-{index}",
                        event="MAST",
                        event_date=self.today - dt.timedelta(days=20 + index),
                        lact=2,
                        farm="SFR",
                    )
                )
            db.add(
                CowEvent(
                    cow_id="case-0",
                    event="MAST",
                    event_date=self.today - dt.timedelta(days=18),
                    lact=2,
                    farm="SFR",
                )
            )

        with get_session() as db:
            summary = build_home_herd_summary(db)
        sfr = next(row for row in summary["farms"] if row["farm"] == "SFR")
        cof = next(row for row in summary["farms"] if row["farm"] == "COF")

        self.assertEqual(sfr["mastitis_per_100"], 30.0)
        self.assertEqual(sfr["mastitis"], 11)
        self.assertEqual(sfr["mastitis_pct"], 5.5)
        self.assertEqual(sfr["lameness_pct"], 0.0)
        self.assertIn("cases per 100 cows", sfr["mastitis_per_100_title"].lower())
        self.assertIsNone(cof["mastitis_per_100"])

    def test_percentage_uses_the_farm_cow_herd(self):
        self.assertIsNone(health_tile_percent(1, 0))
        self.assertIsNone(health_tile_percent(1, None))
        self.assertEqual(health_tile_percent(0, 10), 0.0)
        self.assertEqual(health_tile_percent(1, 3), 33.3)
        self.assertEqual(health_tile_percent(1.3, 50), 2.6)

        with get_session() as db:
            self._died(db, "recent-a", 2)
            self._died(db, "recent-b", 8)
            for index, days in enumerate((40, 55, 70, 90)):
                self._died(db, f"prior-{index}", days)
            db.add(
                CowEvent(
                    cow_id="trim",
                    event="FOOTRIM",
                    event_date=self.today - dt.timedelta(days=3),
                    lact=1,
                    farm="ALH",
                )
            )
            # Heifers and another farm's cows are not this tile's herd.
            self._cows(db, "ALH", 50, 1)
            self._cows(db, "ALH", 8, 0)
            self._cows(db, "BNK", 4, 3)
            db.add(HerdInventory(cow_id="no-lact", farm="ALH", lact=None))

        with get_session() as db:
            summary = build_home_herd_summary(db)
        alh = next(row for row in summary["farms"] if row["farm"] == "ALH")
        cof = next(row for row in summary["farms"] if row["farm"] == "COF")

        self.assertEqual(alh["cows"], 50)
        self.assertEqual(alh["mortality"], 2)
        self.assertEqual(alh["mortality_avg_30d_120"], 1.3)
        self.assertEqual(alh["mortality_pct"], 4.0)
        self.assertEqual(alh["mortality_avg_30d_120_pct"], 2.6)
        self.assertEqual(alh["mortality_status"], "red")
        self.assertEqual(alh["foot_trim"], 1)
        self.assertEqual(alh["foot_trim_pct"], 2.0)
        self.assertEqual(alh["foot_trim_avg_30d_120_pct"], 0.0)
        self.assertEqual(alh["lameness_pct"], 0.0)
        self.assertEqual(cof["cows"], 0)
        self.assertIsNone(cof["mortality_pct"])
        self.assertIsNone(cof["foot_trim_pct"])

    def _animal(
        self,
        db,
        cow_id: str,
        farm: str,
        *,
        lact: float,
        months: int | None,
        category: str,
        gender: str,
        sbrd: str = "HO",
    ) -> None:
        db.add(
            HerdInventory(
                cow_id=cow_id,
                farm=farm,
                lact=lact,
                category=category,
                gender=gender,
                sbrd=sbrd,
                bdat=None if months is None else _birthday(self.today, months),
            )
        )

    def test_each_rearing_tile_uses_its_own_group(self):
        with get_session() as db:
            for index in range(10):
                self._animal(db, f"calf-{index}", "ALH", lact=0, months=1, category="Youngstock", gender="Female")
            for index in range(5):
                self._animal(db, f"ys-{index}", "SFR", lact=0, months=8, category="Youngstock", gender="Female")
            for index in range(4):
                self._animal(db, f"beef-alh-{index}", "ALH", lact=0, months=2, category="Beef", gender="Male")
            for index in range(2):
                self._animal(db, f"beef-bnk-{index}", "BNK", lact=0, months=4, category="Beef", gender="Male")
            for index in range(3):
                self._animal(db, f"bull-{index}", "COF", lact=0, months=1, category="Dairy", gender="Male")
            self._animal(db, "cow", "ALH", lact=2, months=40, category="Dairy", gender="Female")
            self._animal(db, "no-age", "ALH", lact=0, months=None, category="Youngstock", gender="Female")

        with get_session() as db:
            live = build_home_herd_summary(db)
        self.assertEqual(live["calves"]["animals"], 10)
        self.assertEqual(live["calves"]["mortality_pct"], 0.0)
        self.assertNotIn("growth_pct", live["calves"])
        self.assertEqual(live["youngstock"]["animals"], 5)
        self.assertNotIn("dlwg_6_pct", live["youngstock"])
        self.assertNotIn("dlwg_11_pct", live["youngstock"])
        beef = {row["farm"]: row for row in live["beef_calves"]}
        self.assertEqual(beef["ALH"]["animals"], 6)
        self.assertEqual(beef["COF"]["animals"], 3)
        self.assertEqual(beef["SFR"]["animals"], 0)
        self.assertIsNone(beef["SFR"]["mortality_pct"])

        payload = {
            "gut_upset_codes": "cof-gutups",
            "farms": [
                {
                    "farm": "ALH",
                    "mortality": 0,
                    "mortality_avg_30d_120": 0,
                    "mortality_status": "green",
                    "retained_placenta_12_month": 0, "discharge_12_month": 0,
                }
            ],
            "youngstock": {
                "mortality": 2,
                "mortality_avg_30d_120": 1.0,
                "mortality_status": "red",
                "certs": 0,
                "scours": 0,
                "pneumonia": 0,
                "da": 0,
                "dlwg_6": 0.85,
                "dlwg_11": 0.7,
                "under_390": 1,
                "under_390_avg_30d_120": 0.3,
                "embryo_conception_rate": 48,
                "calved_in": 80,
                "calved_in_24_36": 75,
                "sensehub": None,
            },
            "calves": {
                "mortality": 1,
                "mortality_avg_30d_120": 0.3,
                "mortality_status": "red",
                "certs": 0,
                "scours": 2,
                "pneumonia": 0,
                "growth": 0.91,
                "unweighed": 4,
                "unweighed_avg_30d_120": 1.0,
            },
            "beef_calves": [
                {
                    "farm": "ALH",
                    "mortality": 3,
                    "mortality_avg_30d_120": 1.0,
                    "mortality_status": "red",
                    "certs": 0,
                    "scours": 0,
                    "pneumonia": 0,
                },
                {
                    "farm": "COF",
                    "mortality": 0,
                    "certs": 0,
                    "scours": 0,
                    "pneumonia": 1,
                    "pneumonia_avg_30d_120": 0.3,
                    "pneumonia_status": "yellow",
                },
                {"farm": "SFR", "mortality": 0, "certs": 0, "scours": 0, "pneumonia": 0},
                {"farm": "PRK", "mortality": 0, "certs": 0, "scours": 0, "pneumonia": 0},
            ],
            "dnb_heifers": [{"farm": "ALH", "dnb": 1, "animals": 5}],
        }
        with get_session() as db:
            db.add(AppSetting(key="home.tiles.herd_summary", value=json.dumps(payload)))
            db.flush()
            summary = stored_herd_summary(db)
        calves = summary["calves"]
        self.assertEqual(calves["animals"], 10)
        self.assertEqual(calves["mortality"], 1)
        self.assertEqual(calves["mortality_pct"], 10.0)
        self.assertEqual(calves["mortality_avg_30d_120_pct"], 3.0)
        self.assertEqual(calves["mortality_status"], "red")
        self.assertEqual(calves["scours_pct"], 20.0)
        self.assertEqual(calves["unweighed_pct"], 40.0)
        self.assertEqual(calves["unweighed_avg_30d_120_pct"], 10.0)
        self.assertEqual(calves["growth"], 0.91)
        self.assertNotIn("growth_pct", calves)
        young = summary["youngstock"]
        self.assertEqual(young["animals"], 5)
        self.assertEqual(young["mortality_pct"], 40.0)
        self.assertEqual(young["mortality_avg_30d_120_pct"], 20.0)
        self.assertEqual(young["mortality_status"], "red")
        self.assertEqual(young["under_390_pct"], 20.0)
        self.assertEqual(young["under_390_avg_30d_120_pct"], 6.0)
        self.assertEqual(young["dlwg_6"], 0.85)
        self.assertEqual(young["dlwg_11"], 0.7)
        self.assertNotIn("dlwg_6_pct", young)
        self.assertNotIn("dlwg_11_pct", young)
        saved_beef = {row["farm"]: row for row in summary["beef_calves"]}
        self.assertEqual(saved_beef["ALH"]["animals"], 6)
        self.assertEqual(saved_beef["ALH"]["mortality_pct"], 50.0)
        self.assertEqual(saved_beef["ALH"]["mortality_avg_30d_120_pct"], 16.7)
        self.assertEqual(saved_beef["ALH"]["mortality_status"], "red")
        self.assertEqual(saved_beef["COF"]["animals"], 3)
        self.assertEqual(saved_beef["COF"]["pneumonia_pct"], 33.3)
        self.assertEqual(saved_beef["COF"]["pneumonia_avg_30d_120_pct"], 10.0)
        self.assertEqual(saved_beef["COF"]["pneumonia_status"], "yellow")
        self.assertEqual(saved_beef["SFR"]["animals"], 0)
        self.assertIsNone(saved_beef["SFR"]["mortality_pct"])

    def test_a_saved_count_still_becomes_a_percentage(self):
        payload = {
            "gut_upset_codes": "cof-gutups",
            "farms": [
                {
                    "farm": "ALH",
                    "mortality": 2,
                    "mortality_avg_30d_120": 1.3,
                    "mortality_status": "red",
                    "retained_placenta_12_month": 2, "discharge_12_month": 0,
                }
            ],
            "youngstock": {
                "mortality": 0,
                "certs": 0,
                "scours": 0,
                "pneumonia": 0,
                "da": 0,
                "dlwg_6": 0,
                "dlwg_11": 0,
                "under_390": 0,
                "embryo_conception_rate": 48,
                "calved_in": 80,
                "calved_in_24_36": 75,
                "sensehub": None,
            },
            "calves": {"growth": 0, "unweighed": 0},
            "beef_calves": [],
            "dnb_heifers": [],
        }
        with get_session() as db:
            db.add(AppSetting(key="home.tiles.herd_summary", value=json.dumps(payload)))
            self._cows(db, "ALH", 40, 2)
            db.flush()
            summary = stored_herd_summary(db)
        alh = summary["farms"][0]
        self.assertEqual(alh["mortality"], 2)
        self.assertEqual(alh["cows"], 40)
        self.assertEqual(alh["mortality_pct"], 5.0)
        self.assertEqual(alh["mortality_avg_30d_120_pct"], 3.3)
        self.assertEqual(alh["mortality_status"], "red")


class HealthTileChoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        with get_session() as db:
            db.query(User).delete()
        cls.keeper = create_user(
            email="health-display-keeper@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )
        cls.other = create_user(
            email="health-display-other@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )

    def test_the_choice_is_saved_for_that_user(self):
        with get_session() as db:
            self.assertEqual(health_tile_display(db, self.keeper.id), "count")
            save_health_tile_display(db, self.keeper.id, "both")
            save_health_tile_display(db, self.other.id, "percent")
        with get_session() as db:
            self.assertEqual(health_tile_display(db, self.keeper.id), "both")
            self.assertEqual(health_tile_display(db, self.other.id), "percent")
        with self.assertRaises(ValueError):
            with get_session() as db:
                save_health_tile_display(db, self.keeper.id, "tiles")
        with get_session() as db:
            self.assertEqual(health_tile_display(db, self.keeper.id), "both")

        client = dashboard.app.test_client()
        other = dashboard.app.test_client()
        self.assertEqual(
            client.post(
                "/login",
                data={"email": self.keeper.email, "password": "test-pass-123"},
            ).status_code,
            302,
        )
        self.assertEqual(
            other.post(
                "/login",
                data={"email": self.other.email, "password": "test-pass-123"},
            ).status_code,
            302,
        )
        page = client.get("/")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        row = html.split('class="home-screen-row"', 1)[1].split("<section", 1)[0]
        cow = html.split('id="home-health"', 1)[1].split("</section>", 1)[0]
        young = html.split('id="home-youngstock-health"', 1)[1].split("</section>", 1)[0]
        self.assertIn(">Count<", row)
        self.assertIn(">%</button>", row)
        self.assertIn(">Both<", row)
        self.assertIn('data-health-display="both" aria-checked="true"', row)
        self.assertIn('class="home-screen-btn is-selected"', row)
        self.assertIn('aria-label="Cow Health tile figures" data-health-screen="health" hidden', row)
        self.assertIn(
            'aria-label="Youngstock Health tile figures" data-health-screen="youngstock-health" hidden',
            row,
        )
        self.assertIn(
            'group.hidden = (group.dataset.healthScreen || "health") !== name',
            html,
        )
        self.assertEqual(row.count('role="radiogroup"'), 3)
        self.assertEqual(row.count(">Count<"), 2)
        self.assertEqual(row.count(">Both<"), 2)
        self.assertNotIn("health-display-btn", html)
        self.assertNotIn('role="radiogroup"', cow)
        self.assertNotIn('role="radiogroup"', young)
        self.assertIn('data-health-figures="1"', cow)
        self.assertIn('data-metric="foot_trim" data-health-figures="1"', cow)
        self.assertNotIn('data-metric="foot_trim"', young)
        render = html.split("function renderHerd(data)", 1)[1].split("async function chooseMode", 1)[0]
        self.assertIn(
            'const alwaysGreen = [\n'
            '        "foot_trim",\n'
            '        "heifer_metritis",\n'
            '        "discharge",\n'
            '        "gut_upset",\n'
            '        "fresh_rumination",\n'
            '        "misc_illness",\n'
            "      ].includes(metric)",
            render,
        )
        self.assertIn('const status = alwaysGreen\n        ? "green"', render)
        self.assertLess(render.find("const alwaysGreen"), render.find("const mode = healthTile"))
        self.assertLess(
            render.find("`home-widget status-${status}`"),
            render.find('if (mode === "both")'),
        )
        self.assertLess(render.find("`home-widget status-${status}`"), render.find("if (yearly)"))
        self.assertIn("subKey && row && !yearly", render)
        self.assertNotIn(
            'data-metric="scours" data-health-figures="1" aria-label="Dairy calves Scours"',
            cow,
        )
        self.assertIn(
            'data-metric="scours" data-health-figures="1" aria-label="Dairy calves Scours"',
            young,
        )
        self.assertIn('data-metric="unweighed" data-health-figures="1"', young)
        self.assertIn(
            'data-metric="mortality" data-health-figures="1" aria-label="Beef ALH - Mortality"',
            young,
        )
        self.assertIn(
            'data-metric="pneumonia" data-health-figures="1" aria-label="Youngstock Pneumonia"',
            young,
        )
        self.assertIn('data-metric="under_390" data-health-figures="1"', young)
        self.assertIn('data-metric="growth" data-decimals="2" aria-label="Dairy calves DLWG"', young)
        self.assertIn("cases per 100 cows", html)
        self.assertIn("row.mastitis_per_100", html)
        self.assertIn('metric === "mastitis"', html)
        with open(os.path.join(os.path.dirname(__file__), "..", "static", "css", "app.css")) as css:
            styles = css.read()
        # Both figures use the tile width. A one-line heading must not shrink that column.
        self.assertIn(
            "#home-health .home-widget.is-both,\n"
            "#home-youngstock-health .home-widget.is-both {\n"
            "  grid-template-columns: minmax(0, 1fr);\n"
            "  justify-content: stretch;\n",
            styles,
        )
        self.assertNotIn('data-health-figures="1" aria-label="Dairy calves DLWG"', young)
        self.assertNotIn('data-health-figures="1" aria-label="Youngstock 5-8 month DLWG"', young)
        self.assertNotIn('data-health-figures="1" aria-label="Youngstock 11 month DLWG"', young)
        self.assertEqual(client.get("/api/events/health-tile-display").get_json()["mode"], "both")
        self.assertEqual(other.get("/api/events/health-tile-display").get_json()["mode"], "percent")

        saved = client.post(
            "/api/events/health-tile-display",
            json={"mode": "percent"},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.get_json()["mode"], "percent")
        self.assertEqual(other.get("/api/events/health-tile-display").get_json()["mode"], "percent")
        rejected = client.post("/api/events/health-tile-display", json={"mode": "tiles"})
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(client.get("/api/events/health-tile-display").get_json()["mode"], "percent")
        anon = dashboard.app.test_client()
        self.assertEqual(anon.get("/api/events/health-tile-display").status_code, 401)


class FootTrimAlwaysGreenTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(AppSetting).filter(AppSetting.key.like("home.tiles.%")).delete(
                synchronize_session=False
            )

    def test_a_saved_red_or_amber_foot_trim_is_served_green_with_the_same_numbers(self):
        old = {
            "farms": [
                {
                    "farm": "ALH",
                    "foot_trim": 9,
                    "foot_trim_avg_30d_120": 1.3,
                    "foot_trim_status": "red",
                    "foot_trim_pct": 4.5,
                    "foot_trim_avg_30d_120_pct": 0.7,
                    "foot_trim_12_month": 40,
                    "foot_trim_12_month_pct": 20.0,
                    "mastitis": 3,
                    "mastitis_status": "red",
                    "services_status": "red",
                    "cows": 200,
                    "mastitis_per_100": 12.0,
                    "retained_placenta_12_month": 1,
                    "tai_services": 2,
                },
                {
                    "farm": "BNK",
                    "foot_trim": 2,
                    "foot_trim_avg_30d_120": 2.0,
                    "foot_trim_status": "yellow",
                    "foot_trim_pct": 1.0,
                    "foot_trim_12_month": 8,
                    "foot_trim_12_month_pct": 4.0,
                    "mastitis_status": "yellow",
                    "cows": 100,
                    "mastitis_per_100": 1.0,
                    "retained_placenta_12_month": 0,
                    "tai_services": 0,
                },
            ],
            "youngstock": {},
            "calves": {},
            "beef_calves": [],
        }
        with get_session() as db:
            db.add(AppSetting(key="home.tiles.herd_summary", value=json.dumps(old)))
        with (
            patch("services.home_tiles._snapshot_needs_rebuild", return_value=False),
            patch("services.home_tiles._herd_summary_needs_heat_windows", return_value=False),
            patch("services.home_tiles.herd_summary_missing_tai_services", return_value=False),
            patch("services.home_tiles.herd_summary_missing_beef_days_on_farm", return_value=False),
            patch("services.home_tiles._derived_health_saved", return_value=True),
            patch("services.home_tiles.build_home_herd_summary") as rebuild,
        ):
            with get_session() as db:
                summary = stored_herd_summary(db)
        rebuild.assert_not_called()
        alh, bnk = summary["farms"]
        self.assertEqual(alh["foot_trim"], 9)
        self.assertEqual(alh["foot_trim_avg_30d_120"], 1.3)
        self.assertEqual(alh["foot_trim_pct"], 4.5)
        self.assertEqual(alh["foot_trim_avg_30d_120_pct"], 0.7)
        self.assertEqual(alh["foot_trim_12_month"], 40)
        self.assertEqual(alh["foot_trim_12_month_pct"], 20.0)
        self.assertEqual(alh["foot_trim_status"], "green")
        self.assertEqual(bnk["foot_trim"], 2)
        self.assertEqual(bnk["foot_trim_avg_30d_120"], 2.0)
        self.assertEqual(bnk["foot_trim_12_month"], 8)
        self.assertEqual(bnk["foot_trim_12_month_pct"], 4.0)
        self.assertEqual(bnk["foot_trim_status"], "green")
        self.assertEqual(alh["mastitis"], 3)
        self.assertEqual(alh["mastitis_status"], "red")
        self.assertEqual(bnk["mastitis_status"], "yellow")
        self.assertEqual(alh["services_status"], "green")
