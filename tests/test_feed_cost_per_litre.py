"""Cost per litre from milkers and dry cow feed, divided by milk litres."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="feed-cost-per-l-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FEEDLYNC_PASSWORD"] = "sentinel-secret-value"
os.environ["FEEDLYNC_USERNAME"] = "sentinel-user@example.com"

from services.auth import create_user, get_user_by_email  # noqa: E402
from services.database import (  # noqa: E402
    FeedDmiRecord,
    FeedRateRecord,
    NmlMilkResult,
    SessionLocal,
    init_db,
)
from services.feed_cost_per_litre import (  # noqa: E402
    cost_per_litre,
    feed_cost_per_litre_report,
)
from services.feedlync_api import summary_to_dmi_rows  # noqa: E402
from services.navigation import NAV_ITEMS  # noqa: E402

import app as dashboard  # noqa: E402


WHEN = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
DAY = dt.date(2026, 12, 14)
EARLIER = dt.date(2026, 12, 13)


class FeedCostPerLitreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        if get_user_by_email("cost-per-l@example.com") is None:
            create_user(
                email="cost-per-l@example.com",
                password="test-pass-123",
                permissions={"perm_home": True, "perm_feed": True},
            )

    def setUp(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedDmiRecord).delete()
            db.query(FeedRateRecord).delete()
            db.query(NmlMilkResult).delete()
            db.commit()
        finally:
            db.close()

    def _login(self, client):
        response = client.post(
            "/login",
            data={"email": "cost-per-l@example.com", "password": "test-pass-123"},
        )
        self.assertEqual(response.status_code, 302)

    def _ration(self, db, pen_name, ration_name):
        db.add(
            FeedRateRecord(
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                ration_name=ration_name,
                group_name=pen_name,
                cow_count=10,
                feed_percent=100.0,
                scraped_date=DAY,
                import_timestamp=WHEN,
            )
        )

    def _dmi(self, db, pen_name, day, cost, dmi=18.0):
        db.add(
            FeedDmiRecord(
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                pen_id=pen_name,
                pen_name=pen_name,
                intake_date=day,
                dmi_kg_per_cow=dmi,
                cost=cost,
                import_timestamp=WHEN,
            )
        )

    def _milk(self, db, farm, day, litres, sample):
        db.add(
            NmlMilkResult(
                farm=farm,
                producer_ref=farm,
                sample_date=day,
                sample_id=sample,
                litres_load=litres,
                source="manual",
            )
        )

    def test_formula_is_cost_divided_by_litres(self):
        self.assertEqual(cost_per_litre(200.0, 1000.0), 0.2)
        self.assertNotEqual(cost_per_litre(200.0, 1000.0), 1000.0 / 200.0)
        self.assertIsNone(cost_per_litre(200.0, 0.0))
        self.assertIsNone(cost_per_litre(200.0, None))

    def test_feed_menu_lists_cost_per_l_after_dry_matter_intake(self):
        feed = next(item for item in NAV_ITEMS if item["id"] == "feed")
        self.assertEqual(feed["children"][-1]["label"], "Cost per L")
        self.assertEqual(feed["children"][-1]["endpoint"], "feed_cost_per_l")

    def test_summary_keeps_pen_cost_with_intake(self):
        rows = summary_to_dmi_rows(
            [
                {
                    "penId": "high",
                    "penName": "ALH High milkers",
                    "date": "2026-12-14T00:00:00",
                    "drymatterQuantityPerAnimal": 18.5,
                    "cost": 123.45,
                }
            ],
            farm_id="thom-id",
            farm_name="Thomasson Farms",
            period_start=dt.date(2026, 12, 1),
            period_end=dt.date(2026, 12, 31),
        )
        self.assertEqual(rows[0]["cost"], 123.45)

    def test_latest_shared_day_uses_milkers_and_dry_cows_only(self):
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._ration(db, "ALH Far Yokes", "ALH Close Drys")
            self._ration(db, "ALH Close up", "Close up")
            self._ration(db, "ALH Calf shed", "Youngstock")
            self._ration(db, "ALH Near Yokee", "In calf")
            self._ration(db, "BNK Low milkers", "Milkers")
            # Later milk day has no feed cost, so the tiles use 14 Dec.
            self._dmi(db, "ALH High milkers", EARLIER, 50.0)
            self._dmi(db, "ALH High milkers", DAY, 100.0)
            self._dmi(db, "ALH Far Yokes", DAY, 40.0)
            self._dmi(db, "ALH Close up", DAY, 10.0)
            self._dmi(db, "ALH Calf shed", DAY, 999.0)
            self._dmi(db, "ALH Near Yokee", DAY, 888.0)
            self._dmi(db, "BNK Low milkers", DAY, 80.0)
            self._milk(db, "ALH", DAY, 1000.0, "alh-14")
            self._milk(db, "ALH", dt.date(2026, 12, 15), 1100.0, "alh-15")
            self._milk(db, "BNK", DAY, 400.0, "bnk-14")
            db.commit()
            report = feed_cost_per_litre_report(db, today=dt.date(2026, 12, 16))
        finally:
            db.close()

        herd = report["herd"]
        farms = {farm["id"]: farm for farm in report["farms"]}
        # ALH 100+40+10 = 150; BNK 80; herd 230 / 1400 L
        self.assertEqual(herd["latest_date"], DAY)
        self.assertAlmostEqual(herd["feed_cost"], 230.0)
        self.assertAlmostEqual(herd["litres"], 1400.0)
        self.assertAlmostEqual(herd["value"], 0.164)
        self.assertAlmostEqual(farms["ALH"]["value"], 0.150)
        self.assertAlmostEqual(farms["BNK"]["value"], 0.200)
        self.assertIsNone(farms["SFR"]["value"])
        self.assertIsNone(farms["PRK"]["value"])
        self.assertIsNone(farms["COF"]["value"])
        self.assertEqual([tile["id"] for tile in report["tiles"]], ["total", "ALH", "BNK", "SFR", "PRK", "COF"])

    def test_zero_litres_or_no_milkers_leaves_the_circle_blank(self):
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._ration(db, "SFR Calf shed", "Youngstock")
            self._dmi(db, "ALH High milkers", DAY, 100.0)
            self._dmi(db, "SFR Calf shed", DAY, 20.0)
            self._milk(db, "ALH", DAY, 0.0, "alh-zero")
            self._milk(db, "SFR", DAY, 500.0, "sfr-14")
            db.commit()
            report = feed_cost_per_litre_report(db, today=DAY)
        finally:
            db.close()
        farms = {farm["id"]: farm for farm in report["farms"]}
        self.assertIsNone(farms["ALH"]["value"])
        self.assertIsNone(farms["SFR"]["value"])
        self.assertFalse(farms["SFR"]["has_milkers"])

    def test_page_shows_total_then_each_farm(self):
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._dmi(db, "ALH High milkers", DAY, 150.0)
            self._milk(db, "ALH", DAY, 1000.0, "alh-14")
            db.commit()
        finally:
            db.close()
        client = dashboard.app.test_client()
        self._login(client)
        page = client.get("/feed/cost-per-l")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Cost per L", html)
        self.assertIn("TOTAL MILKERS", html)
        self.assertIn("£0.150", html)
        self.assertIn(">ALH<", html)
        self.assertIn(">BNK<", html)
        self.assertIn(">SFR<", html)
        self.assertIn(">PRK<", html)
        self.assertIn(">COF<", html)
        self.assertIn("ration-gauge", html)
        self.assertNotIn("sentinel-secret-value", html)
        herd = html.split('data-tile="total"', 1)[1].split('data-tile="ALH"', 1)[0]
        self.assertIn("£0.150", herd)
