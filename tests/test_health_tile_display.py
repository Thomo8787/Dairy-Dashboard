"""Cow Health tiles can show a count, a percentage of the farm's cows, or both."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="health-display-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.database import AppSetting, CowEvent, HerdInventory, User, get_session, init_db  # noqa: E402
from services.events_common import build_home_herd_summary, health_tile_percent  # noqa: E402
from services.health_tile_display import health_tile_display, save_health_tile_display  # noqa: E402
from services.home_tiles import stored_herd_summary  # noqa: E402

import app as dashboard  # noqa: E402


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

    def test_a_saved_count_still_becomes_a_percentage(self):
        payload = {
            "farms": [
                {
                    "farm": "ALH",
                    "mortality": 2,
                    "mortality_avg_30d_120": 1.3,
                    "mortality_status": "red",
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
            },
            "calves": {"growth": 0, "unweighed": 0},
            "beef_calves": [],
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
        health = page.get_data(as_text=True).split('id="home-health"', 1)[1].split("</section>", 1)[0]
        self.assertIn(">COUNT<", health)
        self.assertIn(">%</button>", health)
        self.assertIn(">BOTH<", health)
        self.assertIn('data-health-display="both" aria-checked="true"', health)
        self.assertIn('data-health-figures="1"', health)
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
