"""Cost per litre from milkers and dry cow feed, divided by milk litres."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
import unittest.mock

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
from services.feed_pages import clear_saved_feed_pages  # noqa: E402
from services.feed_cost_per_litre import (  # noqa: E402
    cost_per_litre,
    day_change_is_out,
    feed_cost_per_litre_report,
)
from services.feed_import import import_feed_dmi, uk_today  # noqa: E402
from services.feedlync_api import summary_to_dmi_rows  # noqa: E402
from services.navigation import NAV_ITEMS  # noqa: E402

import app as dashboard  # noqa: E402


WHEN = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
DAY = dt.date(2026, 12, 14)
EARLIER = dt.date(2026, 12, 13)
TODAY = dt.date(2026, 12, 15)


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
            clear_saved_feed_pages(db)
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

    def _dmi(self, db, pen_name, day, cost, dmi=18.0, cows=None, fresh=None, dm=None):
        db.add(
            FeedDmiRecord(
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                pen_id=pen_name,
                pen_name=pen_name,
                intake_date=day,
                dmi_kg_per_cow=dmi,
                cost=cost,
                cow_count=cows,
                total_fresh=fresh,
                total_dm=dm,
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

    def test_day_change_turns_red_only_when_more_than_ten_percent_out(self):
        self.assertTrue(day_change_is_out(0.221, 0.200))
        self.assertTrue(day_change_is_out(0.179, 0.200))
        self.assertFalse(day_change_is_out(0.220, 0.200))
        self.assertFalse(day_change_is_out(0.180, 0.200))
        self.assertFalse(day_change_is_out(0.200, None))
        self.assertFalse(day_change_is_out(None, 0.200))

    def test_feed_menu_lists_cost_per_l_first(self):
        feed = next(item for item in NAV_ITEMS if item["id"] == "feed")
        self.assertEqual(feed["children"][0]["label"], "Cost per L")
        self.assertEqual(feed["children"][0]["endpoint"], "feed_cost_per_l")

    def test_summary_keeps_pen_cost_with_intake(self):
        rows = summary_to_dmi_rows(
            [
                {
                    "penId": "high",
                    "penName": "ALH High milkers",
                    "date": "2026-12-14T00:00:00",
                    "drymatterQuantityPerAnimal": 18.5,
                    "cost": 123.45,
                    "maxNumberOfAnimals": 42,
                    "quantity": 980,
                    "drymatterQuantity": 410,
                }
            ],
            farm_id="thom-id",
            farm_name="Thomasson Farms",
            period_start=dt.date(2026, 12, 1),
            period_end=dt.date(2026, 12, 31),
        )
        self.assertEqual(rows[0]["cost"], 123.45)
        self.assertEqual(rows[0]["cow_count"], 42)
        self.assertEqual(rows[0]["total_fresh"], 980)
        self.assertEqual(rows[0]["total_dm"], 410)

    def test_summary_leaves_missing_pen_figures_blank(self):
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
        self.assertIsNone(rows[0]["cow_count"])
        self.assertIsNone(rows[0]["total_fresh"])
        self.assertIsNone(rows[0]["total_dm"])

    def test_dmi_import_saves_yesterday_pen_figures(self):
        fetched = [
            {
                "farm_id": "thom-id",
                "farm_name": "Thomasson Farms",
                "pen_id": "high",
                "pen_name": "ALH High milkers",
                "intake_date": DAY,
                "dmi_kg_per_cow": 18.5,
                "cost": 150.0,
                "cow_count": 120,
                "total_fresh": 3000,
                "total_dm": 1400,
            }
        ]
        db = SessionLocal()
        try:
            with unittest.mock.patch(
                "services.feed_import.fetch_dmi_rows", return_value=fetched
            ):
                import_feed_dmi(db, month=dt.date(2026, 12, 1))
            saved = db.query(FeedDmiRecord).filter_by(pen_name="ALH High milkers").one()
            self.assertEqual(saved.cow_count, 120)
            self.assertEqual(saved.total_fresh, 3000)
            self.assertEqual(saved.total_dm, 1400)
        finally:
            db.close()

    def test_yesterday_uses_milkers_and_dry_cows_only(self):
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._ration(db, "ALH Far Yokes", "ALH Close Drys")
            self._ration(db, "ALH Close up", "Close up")
            self._ration(db, "ALH Calf shed", "Youngstock")
            self._ration(db, "ALH Near Yokee", "In calf")
            self._ration(db, "BNK Low milkers", "Milkers")
            self._dmi(db, "ALH High milkers", EARLIER, 50.0)
            self._dmi(db, "ALH High milkers", DAY, 100.0)
            self._dmi(db, "ALH Far Yokes", DAY, 40.0)
            self._dmi(db, "ALH Close up", DAY, 10.0)
            self._dmi(db, "ALH Calf shed", DAY, 999.0)
            self._dmi(db, "ALH Near Yokee", DAY, 888.0)
            self._dmi(db, "BNK Low milkers", DAY, 80.0)
            self._milk(db, "ALH", DAY, 1000.0, "alh-14")
            # Later milk day has no feed cost. Tiles stay on yesterday, 14 Dec.
            self._milk(db, "ALH", TODAY, 1100.0, "alh-15")
            self._milk(db, "BNK", DAY, 400.0, "bnk-14")
            db.commit()
            report = feed_cost_per_litre_report(db, today=TODAY)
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
        self.assertEqual(report["through_label"], "14 December 2026")
        self.assertIsNone(herd["cows"])
        self.assertIsNone(herd["fresh_kg"])
        self.assertIsNone(herd["dm_kg"])

    def test_yesterday_pen_figures_use_milkers_and_dry_cows_only(self):
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._ration(db, "ALH Far Yokes", "ALH Close Drys")
            self._ration(db, "ALH Close up", "Close up")
            self._ration(db, "ALH Calf shed", "Youngstock")
            self._ration(db, "ALH Near Yokee", "In calf")
            self._ration(db, "BNK Low milkers", "Milkers")
            self._dmi(db, "ALH High milkers", EARLIER, 50.0, cows=80, fresh=2000, dm=900)
            self._dmi(db, "ALH High milkers", DAY, 100.0, cows=100, fresh=2500, dm=1100)
            self._dmi(db, "ALH Far Yokes", DAY, 40.0, cows=20, fresh=400, dm=180)
            self._dmi(db, "ALH Close up", DAY, 10.0, cows=8, fresh=160, dm=70)
            self._dmi(db, "ALH Calf shed", DAY, 999.0, cows=50, fresh=900, dm=300)
            self._dmi(db, "ALH Near Yokee", DAY, 888.0, cows=40, fresh=800, dm=280)
            self._dmi(db, "BNK Low milkers", DAY, 80.0, cows=60, fresh=1500, dm=700)
            self._milk(db, "ALH", DAY, 1000.0, "alh-14")
            self._milk(db, "BNK", DAY, 400.0, "bnk-14")
            db.commit()
            report = feed_cost_per_litre_report(db, today=TODAY)
        finally:
            db.close()

        herd = report["herd"]
        farms = {farm["id"]: farm for farm in report["farms"]}
        # ALH milkers + dry cows: 100+20+8 cows, 2500+400+160 fresh, 1100+180+70 DM.
        self.assertEqual(farms["ALH"]["cows"], 128)
        self.assertEqual(farms["ALH"]["fresh_kg"], 3060)
        self.assertEqual(farms["ALH"]["dm_kg"], 1350)
        self.assertEqual(farms["BNK"]["cows"], 60)
        self.assertEqual(farms["BNK"]["fresh_kg"], 1500)
        self.assertEqual(farms["BNK"]["dm_kg"], 700)
        self.assertEqual(herd["cows"], 188)
        self.assertEqual(herd["fresh_kg"], 4560)
        self.assertEqual(herd["dm_kg"], 2050)
        self.assertIsNone(farms["SFR"]["cows"])
        self.assertIsNone(farms["PRK"]["fresh_kg"])
        self.assertIsNone(farms["COF"]["dm_kg"])

    def test_missing_yesterday_pen_figures_stay_blank(self):
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._ration(db, "PRK High milkers", "Milkers")
            self._dmi(db, "ALH High milkers", EARLIER, 100.0, cows=90, fresh=2200, dm=980)
            self._dmi(db, "ALH High milkers", DAY, 110.0)
            self._dmi(db, "PRK High milkers", DAY, 80.0, cows=40, fresh=900, dm=400)
            self._milk(db, "ALH", DAY, 1000.0, "alh-14")
            self._milk(db, "PRK", DAY, 400.0, "prk-14")
            db.commit()
            report = feed_cost_per_litre_report(db, today=TODAY)
        finally:
            db.close()
        farms = {farm["id"]: farm for farm in report["farms"]}
        self.assertIsNone(farms["ALH"]["cows"])
        self.assertIsNone(farms["ALH"]["fresh_kg"])
        self.assertIsNone(farms["ALH"]["dm_kg"])
        self.assertEqual(farms["PRK"]["cows"], 40)
        self.assertEqual(farms["PRK"]["fresh_kg"], 900)
        self.assertEqual(farms["PRK"]["dm_kg"], 400)
        self.assertIsNone(report["herd"]["cows"])
        self.assertIsNone(report["herd"]["fresh_kg"])
        self.assertIsNone(report["herd"]["dm_kg"])

    def test_missing_yesterday_stays_blank_and_does_not_fall_back(self):
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._ration(db, "PRK High milkers", "Milkers")
            self._dmi(db, "ALH High milkers", EARLIER, 100.0)
            self._dmi(db, "PRK High milkers", DAY, 80.0)
            self._milk(db, "ALH", EARLIER, 1000.0, "alh-13")
            self._milk(db, "PRK", DAY, 400.0, "prk-14")
            db.commit()
            report = feed_cost_per_litre_report(db, today=TODAY)
        finally:
            db.close()
        farms = {farm["id"]: farm for farm in report["farms"]}
        self.assertIsNone(farms["ALH"]["value"])
        self.assertIsNone(farms["ALH"]["latest_date"])
        self.assertAlmostEqual(farms["PRK"]["value"], 0.200)
        self.assertEqual(farms["PRK"]["latest_date"], DAY)
        self.assertEqual(farms["ALH"]["tone"], "unknown")

    def test_tile_turns_red_when_yesterday_is_more_than_ten_percent_out(self):
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._ration(db, "BNK Low milkers", "Milkers")
            self._ration(db, "SFR High milkers", "Milkers")
            self._dmi(db, "ALH High milkers", EARLIER, 200.0)
            self._dmi(db, "ALH High milkers", DAY, 230.0)
            self._dmi(db, "BNK Low milkers", EARLIER, 100.0)
            self._dmi(db, "BNK Low milkers", DAY, 110.0)
            self._dmi(db, "SFR High milkers", DAY, 90.0)
            self._milk(db, "ALH", EARLIER, 1000.0, "alh-13")
            self._milk(db, "ALH", DAY, 1000.0, "alh-14")
            self._milk(db, "BNK", EARLIER, 500.0, "bnk-13")
            self._milk(db, "BNK", DAY, 500.0, "bnk-14")
            self._milk(db, "SFR", DAY, 450.0, "sfr-14")
            db.commit()
            report = feed_cost_per_litre_report(db, today=TODAY)
        finally:
            db.close()
        farms = {farm["id"]: farm for farm in report["farms"]}
        # ALH 0.230 vs 0.200 is 15% out. BNK 0.220 vs 0.200 is exactly 10%.
        self.assertAlmostEqual(farms["ALH"]["value"], 0.230)
        self.assertEqual(farms["ALH"]["tone"], "red")
        self.assertAlmostEqual(farms["BNK"]["value"], 0.220)
        self.assertEqual(farms["BNK"]["tone"], "unknown")
        self.assertAlmostEqual(farms["SFR"]["value"], 0.200)
        self.assertEqual(farms["SFR"]["tone"], "unknown")
        self.assertIsNone(farms["SFR"]["previous_value"])

    def test_tile_turns_red_when_litres_are_more_than_ten_percent_out(self):
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._ration(db, "BNK Low milkers", "Milkers")
            # Cost per L stays 0.200. ALH litres move 15%. BNK litres move 10%.
            self._dmi(db, "ALH High milkers", EARLIER, 200.0)
            self._dmi(db, "ALH High milkers", DAY, 230.0)
            self._dmi(db, "BNK Low milkers", EARLIER, 100.0)
            self._dmi(db, "BNK Low milkers", DAY, 110.0)
            self._milk(db, "ALH", EARLIER, 1000.0, "alh-13")
            self._milk(db, "ALH", DAY, 1150.0, "alh-14")
            self._milk(db, "BNK", EARLIER, 500.0, "bnk-13")
            self._milk(db, "BNK", DAY, 550.0, "bnk-14")
            db.commit()
            report = feed_cost_per_litre_report(db, today=TODAY)
        finally:
            db.close()
        farms = {farm["id"]: farm for farm in report["farms"]}
        self.assertAlmostEqual(farms["ALH"]["value"], 0.200)
        self.assertEqual(farms["ALH"]["tone"], "red")
        self.assertAlmostEqual(farms["BNK"]["value"], 0.200)
        self.assertEqual(farms["BNK"]["tone"], "unknown")

    def test_chart_covers_the_last_month_ending_yesterday(self):
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._dmi(db, "ALH High milkers", DAY, 150.0)
            self._milk(db, "ALH", DAY, 1000.0, "alh-14")
            self._milk(db, "ALH", TODAY, 1100.0, "alh-15")
            db.commit()
            report = feed_cost_per_litre_report(db, today=TODAY)
        finally:
            db.close()
        chart = report["chart"]
        self.assertEqual(chart["end"], DAY.isoformat())
        self.assertEqual(chart["start"], (DAY - dt.timedelta(days=29)).isoformat())
        self.assertEqual(chart["dates"][0], chart["start"])
        self.assertEqual(chart["dates"][-1], DAY.isoformat())
        self.assertEqual(len(chart["dates"]), 30)
        self.assertNotIn("total", chart["farms"])
        self.assertEqual(list(chart["farms"]), ["ALH", "BNK", "SFR", "PRK", "COF"])
        alh_yesterday = next(point for point in chart["farms"]["ALH"] if point["date"] == DAY.isoformat())
        self.assertAlmostEqual(alh_yesterday["cost_per_l"], 0.15)
        self.assertFalse(any(point["date"] == TODAY.isoformat() for point in chart["farms"]["ALH"]))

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
            report = feed_cost_per_litre_report(db, today=TODAY)
        finally:
            db.close()
        farms = {farm["id"]: farm for farm in report["farms"]}
        self.assertIsNone(farms["ALH"]["value"])
        self.assertIsNone(farms["SFR"]["value"])
        self.assertFalse(farms["SFR"]["has_milkers"])

    def test_page_shows_total_then_each_farm(self):
        yesterday = uk_today() - dt.timedelta(days=1)
        db = SessionLocal()
        try:
            self._ration(db, "ALH High milkers", "Milkers")
            self._dmi(db, "ALH High milkers", yesterday, 150.0, cows=120, fresh=3000, dm=1400)
            self._milk(db, "ALH", yesterday, 1000.0, "alh-yesterday")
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
        self.assertIn("Cows", html)
        self.assertIn("Fresh kg", html)
        self.assertIn("DM kg", html)
        self.assertIn("Litres", html)
        self.assertIn("1,000 L", html)
        self.assertIn("cost-tiles", html)
        self.assertIn("cost-per-l-chart", html)
        self.assertIn("Reset zoom", html)
        self.assertIn("Close", html)
        self.assertIn("(rolling avg)", html)
        self.assertNotIn("TOTAL MILKERS Cost per L", html)
        self.assertNotIn("sentinel-secret-value", html)
        herd = html.split('data-tile="total"', 1)[1].split('data-tile="ALH"', 1)[0]
        self.assertIn("£0.150", herd)
        self.assertIn("1,000 L", herd)
        self.assertIn("Cows", herd)
        self.assertIn("120", herd)
        self.assertIn("3,000", herd)
        self.assertIn("1,400", herd)
        alh = html.split('data-tile="ALH"', 1)[1].split('data-tile="BNK"', 1)[0]
        self.assertIn("120", alh)
        self.assertIn("3,000", alh)
        self.assertIn("1,400", alh)
        bnk = html.split('data-tile="BNK"', 1)[1].split('data-tile="SFR"', 1)[0]
        self.assertIn("Cows", bnk)
        self.assertIn("—", bnk)
