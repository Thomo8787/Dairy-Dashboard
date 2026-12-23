"""Boot must not reseed collections or AD history in every web worker.

Two gunicorn workers each used to read the seed files and rewrite the stored
rows on startup. That held the collections page, including Issues → ALH
BactoScan, until the proxy gave up. Home then came back with dashes because
those calls finished with no figures.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="startup-seed-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.ad_history import load_ad_history_if_empty  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.collections_seed import load_collections_seed_if_empty  # noqa: E402
from services.database import AdDailyEntry, AppSetting, NmlMilkResult, get_session  # noqa: E402


def _production_snapshot() -> dict:
    return {
        "farms": [
            {
                "farm": "ALH",
                "d7": {"milk_per_cow": 32.5, "bactoscan": 18, "ave_days_in_milk": 160, "ecm_per_cow": 33.0},
                "d30": {"milk_per_cow": 31.0, "bactoscan": 20, "ave_days_in_milk": 155, "ecm_per_cow": 31.5},
            }
        ],
        "issues": [],
        "collection_issues": "missing-weighbridge",
        "ecm_chart": {"dates": [], "series": {}},
    }


class StartupSeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Other test modules replace the shared engine. Put this file's
        # database back before creating the user.
        os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
        import services.database as database

        if database._engine is not None:
            database._engine.dispose()
        database._engine = None
        database._SessionLocal = None
        database.init_db()
        create_user(
            email="startup-seed@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True, "perm_milk_quality": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "startup-seed@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def test_existing_collection_rows_are_not_rewritten(self):
        with get_session() as session:
            session.add(
                NmlMilkResult(
                    farm="ALH",
                    producer_ref="641565",
                    sample_date=dt.date(2026, 12, 1),
                    sample_id="100",
                    load_number=1,
                    litres_load=1234,
                    source="manual",
                )
            )
        with patch("services.collections_seed.load_collections_seed") as full:
            result = load_collections_seed_if_empty()
        self.assertEqual(full.call_count, 0)
        self.assertEqual(result["present"], 1)
        self.assertEqual(result["updated"], 0)
        with get_session() as session:
            row = session.query(NmlMilkResult).one()
            self.assertEqual(row.litres_load, 1234)

    def test_empty_collections_table_still_loads_the_seed(self):
        with get_session() as session:
            session.query(NmlMilkResult).delete()
        with patch(
            "services.collections_seed.load_collections_seed",
            return_value={"inserted": 2, "updated": 0, "skipped": 0},
        ) as full:
            result = load_collections_seed_if_empty()
        self.assertEqual(full.call_count, 1)
        self.assertEqual(result["inserted"], 2)

    def test_existing_ad_days_are_not_reloaded(self):
        with get_session() as session:
            session.add(
                AdDailyEntry(
                    entry_date=dt.date(2026, 12, 1),
                    readings_json="{}",
                    feeds_json="{}",
                    updated_by="person",
                )
            )
        with patch("services.ad_history.load_ad_history_seed") as full:
            result = load_ad_history_if_empty()
        self.assertEqual(full.call_count, 0)
        self.assertEqual(result["present"], 1)
        self.assertEqual(result["inserted"], 0)

    def test_boot_checks_once_and_does_not_call_the_full_loaders(self):
        dashboard.app._db_initialized = False
        dashboard.app._collections_seed_loaded = False
        dashboard.app._ad_history_loaded = False
        with (
            patch("services.collections_seed.should_load_collections_seed", return_value=True),
            patch(
                "services.collections_seed.load_collections_seed_if_empty",
                return_value={"inserted": 0, "updated": 0, "present": 1689},
            ) as rows,
            patch("services.ad_history.should_load_ad_history", return_value=True),
            patch(
                "services.ad_history.load_ad_history_if_empty",
                return_value={"inserted": 0, "present": 3135},
            ) as days,
            patch("services.collections_seed.load_collections_seed") as full_rows,
            patch("services.ad_history.load_ad_history_seed") as full_days,
        ):
            dashboard._ensure_database()
            dashboard._ensure_database()
        self.assertEqual(rows.call_count, 1)
        self.assertEqual(days.call_count, 1)
        self.assertEqual(full_rows.call_count, 0)
        self.assertEqual(full_days.call_count, 0)

    def test_home_and_alh_bactoscan_use_saved_figures_without_reseeding(self):
        now = dt.datetime.now(dt.timezone.utc)
        with get_session() as session:
            for key, payload in (
                ("home.tiles.production", _production_snapshot()),
                (
                    "home.tiles.cows_in_milk",
                    {"farms": [{"farm": "ALH", "today": 420, "d30": 400}]},
                ),
                (
                    "home.tiles.dairy_semen",
                    {
                        "count": 86,
                        "count_90": 240,
                        "expected_heifers": 40,
                        "expected_heifers_90": 110,
                        "avg_30d_120": 21,
                        "status": "unknown",
                        "snapshot": "expected-heifers-90d",
                    },
                ),
            ):
                session.add(AppSetting(key=key, value=json.dumps(payload), updated_at=now))
        dashboard.app._db_initialized = False
        dashboard.app._collections_seed_loaded = False
        dashboard.app._ad_history_loaded = False
        with (
            patch("services.collections_seed.should_load_collections_seed", return_value=True),
            patch(
                "services.collections_seed.load_collections_seed_if_empty",
                return_value={"inserted": 0, "updated": 0, "present": 1},
            ),
            patch("services.ad_history.should_load_ad_history", return_value=True),
            patch(
                "services.ad_history.load_ad_history_if_empty",
                return_value={"inserted": 0, "present": 1},
            ),
            patch("services.collections_seed.load_collections_seed") as full_rows,
            patch("services.ad_history.load_ad_history_seed") as full_days,
        ):
            production = self.client.get("/milk-quality/api/production-summary")
            cows = self.client.get("/milk-quality/api/cows-in-milk")
            semen = self.client.get("/api/events/dairy-semen-30d")
            page = self.client.get("/milk-quality/collections?farm=ALH")
        self.assertEqual(production.status_code, 200)
        body = production.get_json()
        self.assertEqual(body["farms"][0]["farm"], "ALH")
        self.assertEqual(body["farms"][0]["d7"]["milk_per_cow"], 32.5)
        self.assertEqual(body["farms"][0]["d7"]["bactoscan"], 18)
        self.assertEqual(cows.get_json()["farms"][0]["today"], 420)
        self.assertEqual(semen.get_json()["count"], 86)
        self.assertEqual(semen.get_json()["count_90"], 240)
        self.assertEqual(semen.get_json()["expected_heifers"], 40)
        self.assertEqual(semen.get_json()["expected_heifers_90"], 110)
        self.assertEqual(semen.get_json()["avg_30d_120"], 21)
        self.assertEqual(page.status_code, 200)
        self.assertIn("BactoScan", page.get_data(as_text=True))
        self.assertEqual(full_rows.call_count, 0)
        self.assertEqual(full_days.call_count, 0)
