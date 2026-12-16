"""Youngstock Health counts heifers assigned DNB over 15 months of age."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="dnb-heifers-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.database import AppSetting, CowEvent, get_session, init_db  # noqa: E402
from services.dnb_heifers import (  # noqa: E402
    DNB_MIN_AGE_DAYS,
    dnb_event_counts,
    herd_summary_dnb_heifers_need_events,
    is_dairy_heifer,
)
from services.events_common import build_home_herd_summary  # noqa: E402
from services.home_tiles import stored_herd_summary  # noqa: E402

import app as dashboard  # noqa: E402


class DairyHeiferRuleTests(unittest.TestCase):
    def test_dairy_heifer_is_lactation_0_female_dairy_sire(self):
        for breed in ("", "H", "HF", "HO", "HOLSTEIN", "J", "hf"):
            self.assertTrue(is_dairy_heifer(0, breed, 1, "Female"), breed)
        self.assertTrue(is_dairy_heifer(0.0, None, None, None))
        self.assertFalse(is_dairy_heifer(1, "HF", 1, "Female"))
        self.assertFalse(is_dairy_heifer(0, "HF", 8, "Male"))
        for breed in ("AA", "AAX", "HEX", "HE", "BEEF"):
            self.assertFalse(is_dairy_heifer(0, breed, 1, "Female"), breed)

    def test_15_months_is_457_days(self):
        self.assertEqual(DNB_MIN_AGE_DAYS, 457)
        self.assertLess(456, 15 * 365.25 / 12)
        self.assertGreater(457, 15 * 365.25 / 12)


class DnbEventCountTests(unittest.TestCase):
    today = dt.date(2026, 12, 15)

    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()

    def _dnb(
        self,
        cow_id: str | None,
        farm: str,
        *,
        days_ago: int,
        age_days: int | None = 500,
        lact: int = 0,
        gndr: str | None = "F",
        cbrd: int | None = 1,
        event: str = "DNB",
        etag: str | None = None,
    ) -> None:
        on = self.today - dt.timedelta(days=days_ago)
        born = None if age_days is None else on - dt.timedelta(days=age_days)
        with get_session() as db:
            db.add(
                CowEvent(
                    cow_id=cow_id,
                    etag=etag,
                    farm=farm,
                    event=event,
                    event_date=on,
                    bdat=born,
                    lact=lact,
                    gndr=gndr,
                    cbrd=cbrd,
                )
            )

    def _counts(self) -> tuple[int, int]:
        with get_session() as db:
            return dnb_event_counts(db, self.today)

    def test_last_30_days_and_the_90_before(self):
        self._dnb("today", "ALH", days_ago=0)
        self._dnb("day-30", "COF", days_ago=30)
        self._dnb("day-31", "SFR", days_ago=31)
        self._dnb("day-120", "PRK", days_ago=120)
        self._dnb("day-121", "PRK", days_ago=121)
        self._dnb("future", "ALH", days_ago=-1)
        self.assertEqual(self._counts(), (2, 2))

    def test_age_on_the_event_day_must_be_over_15_months(self):
        self._dnb("457", "ALH", days_ago=5, age_days=457)
        self._dnb("456", "ALH", days_ago=5, age_days=456)
        self._dnb("flush", "ALH", days_ago=5, age_days=300)
        self._dnb("no-birth", "ALH", days_ago=5, age_days=None)
        self._dnb("prior-old", "COF", days_ago=60, age_days=700)
        self._dnb("prior-young", "COF", days_ago=60, age_days=400)
        self.assertEqual(self._counts(), (1, 1))

    def test_only_heifers_on_youngstock_farms(self):
        self._dnb("alh", "ALH", days_ago=1)
        self._dnb("bnk", "BNK", days_ago=1)
        self._dnb("blank-breed", "PRK", days_ago=1, cbrd=None, gndr=None)
        self._dnb("cow", "ALH", days_ago=1, lact=2)
        self._dnb("bull", "ALH", days_ago=1, gndr="M")
        self._dnb("beef", "ALH", days_ago=1, cbrd=110)
        self._dnb("bred", "ALH", days_ago=1, event="BRED")
        self._dnb("other-farm", "XYZ", days_ago=1)
        self.assertEqual(self._counts(), (3, 0))

    def test_one_heifer_counts_once_per_window(self):
        self._dnb("twice", "ALH", days_ago=1)
        self._dnb("twice", "ALH", days_ago=10)
        self._dnb("twice", "ALH", days_ago=50)
        self._dnb("twice", "ALH", days_ago=70)
        self._dnb("same-id", "COF", days_ago=1)
        self._dnb(None, "SFR", days_ago=2, etag="UK123")
        self.assertEqual(self._counts(), (3, 1))

    def test_home_summary_compares_like_the_other_youngstock_counts(self):
        today = dt.date.today()
        self.today = today
        self._dnb("recent", "ALH", days_ago=3)
        self._dnb("recent-2", "COF", days_ago=20)
        for n in range(6):
            self._dnb(f"prior-{n}", "SFR", days_ago=40 + n)
        with get_session() as db:
            summary = build_home_herd_summary(db)
        young = summary["youngstock"]
        self.assertEqual(young["dnb"], 2)
        self.assertEqual(young["dnb_avg_30d_120"], 2.0)
        self.assertEqual(young["dnb_status"], "green")
        self.assertIn("dnb_pct", young)
        self.assertIn("dnb_avg_30d_120_pct", young)
        self.assertNotIn("dnb_animals", young)
        self.assertNotIn("dnb_heifers", summary)
        self.assertIn("DNB event", young["dnb_title"])
        self.assertIn("over 15 months", young["dnb_title"])
        self.assertIn("÷ 3", young["dnb_avg_30d_120_title"])
        self.assertFalse(herd_summary_dnb_heifers_need_events(summary))


class DnbSnapshotTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(AppSetting).filter(AppSetting.key == "home.tiles.herd_summary").delete()

    tearDown = setUp

    def test_a_herd_file_dnb_snapshot_is_rebuilt_once(self):
        old = {
            "farms": [{"farm": "ALH", "mastitis": 1, "retained_placenta_12_month": 0, "discharge_12_month": 0}],
            "youngstock": {
                "mortality": 1,
                "certs": 0,
                "scours": 0,
                "pneumonia": 0,
                "da": 0,
                "dlwg_6": 0.8,
                "dlwg_11": 0.7,
                "under_390": 0,
                "embryo_conception_rate": 48,
                "calved_in": 80,
                "calved_in_24_36": 75,
                "sensehub": None,
                "dnb": 9,
                "dnb_animals": 10,
                "dnb_title": (
                    "Dairy heifers in the current herd file who are do not breed "
                    "and over 500 days of age."
                ),
            },
            "calves": {"growth": 0.9, "unweighed": 0},
            "beef_calves": [],
            "dnb_heifers": [],
        }
        self.assertTrue(herd_summary_dnb_heifers_need_events(old))
        rebuilt = {
            **old,
            "youngstock": {
                **old["youngstock"],
                "dnb": 3,
                "dnb_avg_30d_120": 1.7,
                "dnb_status": "red",
                "dnb_title": "Heifers assigned DNB ... the DNB event ...",
            },
        }
        rebuilt["youngstock"].pop("dnb_animals")
        rebuilt.pop("dnb_heifers")
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        mock = Mock(return_value=rebuilt)
        with patch("services.home_tiles.build_home_herd_summary", mock):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        self.assertEqual(mock.call_count, 1)
        self.assertEqual(first["youngstock"]["dnb"], 3)
        self.assertEqual(second["youngstock"]["dnb"], 3)
        self.assertEqual(second["youngstock"]["dnb_avg_30d_120"], 1.7)


class DnbTileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.keeper = create_user(
            email="dnb-heifer-keeper@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )

    def test_youngstock_health_has_one_dnb_tile_with_a_comparison(self):
        client = dashboard.app.test_client()
        self.assertEqual(
            client.post(
                "/login",
                data={"email": self.keeper.email, "password": "test-pass-123"},
            ).status_code,
            302,
        )
        html = client.get("/").get_data(as_text=True)
        health = html.split('id="home-youngstock-health"', 1)[1].split("</section>", 1)[0]
        young = health.split(">Youngstock<", 1)[1].split(">Beef<", 1)[0]
        self.assertEqual(health.count('data-metric="dnb"'), 1)
        self.assertIn(
            'data-scope="youngstock" data-metric="dnb" data-health-figures="1" aria-label="Youngstock DNB heifers"',
            young,
        )
        self.assertIn(">DNB heifers<", young)
        self.assertIn("Heifers assigned DNB (do not breed) in the last 30 days", young)
        self.assertIn("over 15 months old", young)
        self.assertNotIn(">Current herd<", young)
        self.assertIn('dnb: "dnb_avg_30d_120"', html)


if __name__ == "__main__":
    unittest.main()
