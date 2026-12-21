"""Parameters page for Feed Rations pen gauges."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="feed-parameters-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FEEDLYNC_PASSWORD"] = "sentinel-secret-value"
os.environ["FEEDLYNC_USERNAME"] = "sentinel-user@example.com"

from services.auth import create_user, get_user_by_email  # noqa: E402
from services.database import (  # noqa: E402
    FeedRateRecord,
    FeedRationParameter,
    SessionLocal,
    init_db,
)
from services.feed_pages import clear_saved_feed_pages  # noqa: E402
from services.feed_parameters import load_pen_bands  # noqa: E402
from services.navigation import NAV_ITEMS  # noqa: E402

import app as dashboard  # noqa: E402


WHEN = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
DAY = dt.date(2026, 12, 14)


class FeedRationParameterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        if get_user_by_email("ration-params@example.com") is None:
            create_user(
                email="ration-params@example.com",
                password="test-pass-123",
                permissions={"perm_home": True, "perm_feed": True},
            )
        if get_user_by_email("ration-params-other@example.com") is None:
            create_user(
                email="ration-params-other@example.com",
                password="test-pass-123",
                permissions={"perm_home": True},
            )

    def setUp(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            db.query(FeedRationParameter).delete()
            clear_saved_feed_pages(db)
            db.commit()
        finally:
            db.close()

    def _login(self, client, email="ration-params@example.com"):
        response = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
        )
        self.assertEqual(response.status_code, 302)

    def _add(self, db, pen_name, ration_name, cows=10, percent=100.0):
        db.add(
            FeedRateRecord(
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                ration_name=ration_name,
                group_name=pen_name,
                cow_count=cows,
                feed_percent=percent,
                scraped_date=DAY,
                import_timestamp=WHEN,
            )
        )

    def _seed(self):
        db = SessionLocal()
        try:
            self._add(db, "ALH HIGH 1", "Milkers", cows=40, percent=86.0)
            self._add(db, "alh high 1", "Milking cows", cows=40, percent=20.0)
            self._add(db, "ALH Calf shed", "Youngstock", cows=12, percent=70.0)
            self._add(db, "ALH Premix", "Mix", cows=4, percent=100.0)
            self._add(db, "BNK Low group", "Milkers", cows=8, percent=50.0)
            self._add(db, "Plain group", "Milkers", cows=3, percent=99.0)
            self._add(db, "   ", "Milkers", cows=1, percent=10.0)
            db.commit()
        finally:
            db.close()

    def test_feed_menu_lists_pages_in_the_requested_order(self):
        feed = next(item for item in NAV_ITEMS if item["id"] == "feed")
        self.assertEqual(
            [(child["label"], child["endpoint"]) for child in feed["children"]],
            [
                ("Cost per L", "feed_cost_per_l"),
                ("Dry Matter Intake", "feed_dmi"),
                ("Feed %'s", "feed_rations"),
                ("Operators", "feed_operators"),
                ("Feed Usage", "feed_usage"),
                ("Parameters", "feed_parameters"),
            ],
        )

    def test_page_lists_every_pen_with_boxes_in_order(self):
        self._seed()
        client = dashboard.app.test_client()
        self._login(client)
        page = client.get("/feed/parameters")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertRegex(
            html,
            r'class="nav-sub-link is-active"\s+href="/feed/parameters"\s*>\s*Parameters',
        )
        self.assertIn("so they can colour that pen's gauge", html)
        for earlier, later in (
            (">Low Red<", ">Low Amber<"),
            (">Low Amber<", ">Target<"),
            (">Target<", ">High Amber<"),
            (">High Amber<", ">High Red<"),
        ):
            self.assertLess(html.index(earlier), html.index(later))
        self.assertLess(html.index(">ALH</th>"), html.index('data-pen="ALH HIGH 1"'))
        self.assertLess(html.index('data-pen="ALH HIGH 1"'), html.index('data-pen="ALH Calf shed"'))
        self.assertLess(html.index('data-pen="ALH Calf shed"'), html.index('data-pen="ALH Premix"'))
        self.assertLess(html.index('data-pen="ALH Premix"'), html.index(">BNK</th>"))
        self.assertLess(html.index(">BNK</th>"), html.index('data-pen="BNK Low group"'))
        self.assertLess(html.index('data-pen="BNK Low group"'), html.index('data-pen="Plain group"'))
        self.assertEqual(html.count('data-pen="ALH HIGH 1"'), 1)
        self.assertNotIn('data-pen="alh high 1"', html)
        self.assertEqual(html.count("Milkers · Milking cows"), 1)
        self.assertIn(">MILKERS</th>", html)
        self.assertIn(">YOUNGSTOCK</th>", html)
        self.assertIn(">PRE-MIXES</th>", html)
        row = html.split('data-pen="ALH HIGH 1"', 1)[1].split("</tr>", 1)[0]
        for earlier, later in (
            ('name="low_red_', 'name="low_amber_'),
            ('name="low_amber_', 'name="target_'),
            ('name="target_', 'name="high_amber_'),
            ('name="high_amber_', 'name="high_red_'),
        ):
            self.assertLess(row.index(earlier), row.index(later))
        self.assertIn('aria-label="Low Red for ALH HIGH 1"', row)
        self.assertIn('aria-label="High Red for ALH HIGH 1"', row)
        self.assertEqual(html.count('aria-label="Target for ALH HIGH 1"'), 1)
        self.assertNotIn('data-pen=""', html)

    def test_save_keeps_the_bands_for_that_pen(self):
        self._seed()
        client = dashboard.app.test_client()
        self._login(client)
        saved = client.post(
            "/feed/parameters",
            data={
                "pen_0": "ALH HIGH 1",
                "low_red_0": "80",
                "low_amber_0": "90",
                "target_0": "100",
                "high_amber_0": "110",
                "high_red_0": "120",
                "pen_1": "ALH Calf shed",
                "low_red_1": "",
                "low_amber_1": "",
                "target_1": "",
                "high_amber_1": "",
                "high_red_1": "",
                "pen_2": "ALH Premix",
                "target_2": "",
                "pen_3": "BNK Low group",
                "target_3": "",
                "pen_4": "Plain group",
                "low_red_4": "",
                "low_amber_4": "70",
                "target_4": "97,5",
                "high_amber_4": "",
                "high_red_4": "130",
                "pen_5": "Not a pen",
                "target_5": "15",
            },
            follow_redirects=True,
        )
        html = saved.get_data(as_text=True)
        self.assertIn("Parameters saved.", html)
        high = html.split('data-pen="ALH HIGH 1"', 1)[1].split("</tr>", 1)[0]
        plain = html.split('data-pen="Plain group"', 1)[1].split("</tr>", 1)[0]
        self.assertRegex(high, r'name="low_red_0"\s+value="80"')
        self.assertRegex(high, r'name="target_0"\s+value="100"')
        self.assertRegex(high, r'name="high_red_0"\s+value="120"')
        self.assertRegex(plain, r'name="low_amber_4"\s+value="70"')
        self.assertRegex(plain, r'name="target_4"\s+value="97.5"')
        self.assertRegex(plain, r'name="high_red_4"\s+value="130"')
        self.assertNotIn("Not a pen", html)
        db = SessionLocal()
        try:
            stored = load_pen_bands(db)
            rows = db.query(FeedRationParameter).all()
        finally:
            db.close()
        self.assertEqual({row.pen_key for row in rows}, {"alh high 1", "plain group"})
        self.assertEqual(stored["alh high 1"]["low_red"], 80)
        self.assertEqual(stored["alh high 1"]["low_amber"], 90)
        self.assertEqual(stored["alh high 1"]["target"], 100)
        self.assertEqual(stored["alh high 1"]["high_amber"], 110)
        self.assertEqual(stored["alh high 1"]["high_red"], 120)
        self.assertEqual(stored["alh high 1"]["name"], "ALH HIGH 1")
        self.assertIsNone(stored["plain group"]["low_red"])
        self.assertEqual(stored["plain group"]["low_amber"], 70)
        self.assertEqual(stored["plain group"]["target"], 97.5)
        self.assertIsNone(stored["plain group"]["high_amber"])
        self.assertEqual(stored["plain group"]["high_red"], 130)
        self.assertTrue(all(row.updated_by == "ration-params@example.com" for row in rows))

        cleared = client.post(
            "/feed/parameters",
            data={
                "pen_0": "ALH HIGH 1",
                "low_red_0": "",
                "low_amber_0": "90",
                "target_0": "100",
                "high_amber_0": "110",
                "high_red_0": "120",
                "pen_1": "ALH Calf shed",
                "pen_2": "ALH Premix",
                "pen_3": "BNK Low group",
                "pen_4": "Plain group",
                "low_red_4": "",
                "low_amber_4": "70",
                "target_4": "97.5",
                "high_amber_4": "",
                "high_red_4": "130",
            },
            follow_redirects=True,
        )
        self.assertIn("Parameters saved.", cleared.get_data(as_text=True))
        db = SessionLocal()
        try:
            stored = load_pen_bands(db)
        finally:
            db.close()
        self.assertIsNone(stored["alh high 1"]["low_red"])
        self.assertEqual(stored["alh high 1"]["target"], 100)
        self.assertEqual(stored["plain group"]["target"], 97.5)

    def test_bad_numbers_and_order_are_kept_on_the_page(self):
        self._seed()
        client = dashboard.app.test_client()
        self._login(client)
        client.post(
            "/feed/parameters",
            data={
                "pen_0": "ALH HIGH 1",
                "low_red_0": "80",
                "low_amber_0": "90",
                "target_0": "100",
                "high_amber_0": "110",
                "high_red_0": "120",
            },
            follow_redirects=True,
        )
        rejected = client.post(
            "/feed/parameters",
            data={
                "pen_0": "ALH HIGH 1",
                "low_red_0": "lots",
                "low_amber_0": "90",
                "target_0": "70",
                "high_amber_0": "110",
                "high_red_0": "120",
                "pen_1": "ALH Calf shed",
                "pen_2": "ALH Premix",
                "pen_3": "BNK Low group",
                "pen_4": "Plain group",
                "low_red_4": "40",
                "target_4": "30",
            },
        )
        html = rejected.get_data(as_text=True)
        self.assertIn("Low Red for ALH HIGH 1 needs a number.", html)
        self.assertIn(
            "Plain group needs Low Red, Low Amber, Target, High Amber, then High Red, "
            "each at or above the one before.",
            html,
        )
        self.assertIn('value="lots"', html)
        self.assertIn('value="70"', html)
        self.assertIn('value="30"', html)
        db = SessionLocal()
        try:
            stored = load_pen_bands(db)
        finally:
            db.close()
        self.assertEqual(stored["alh high 1"]["low_red"], 80)
        self.assertEqual(stored["alh high 1"]["target"], 100)
        self.assertNotIn("plain group", stored)

    def test_empty_recipe_has_no_boxes(self):
        client = dashboard.app.test_client()
        self._login(client)
        html = client.get("/feed/parameters").get_data(as_text=True)
        self.assertIn("No pens imported yet.", html)
        self.assertNotIn('name="pen_', html)
        self.assertNotIn("<input", html)

    def test_parameters_require_feed_permission(self):
        client = dashboard.app.test_client()
        anon = client.get("/feed/parameters")
        self.assertEqual(anon.status_code, 302)
        self.assertIn("/login", anon.headers["Location"])

        self._login(client, "ration-params-other@example.com")
        denied = client.get("/feed/parameters", follow_redirects=True)
        self.assertIn("You do not have permission to view that page.", denied.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
