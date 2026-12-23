"""Feed pages open from the figures saved after a Feedlync import."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="saved-feed-pages-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FEEDLYNC_PASSWORD"] = "sentinel-secret-value"
os.environ["FEEDLYNC_USERNAME"] = "sentinel-user@example.com"

from services.auth import create_user, get_user_by_email  # noqa: E402
from services.database import (  # noqa: E402
    AppSetting,
    FeedDmiRecord,
    FeedOperatorRecord,
    FeedRateDayRecord,
    FeedRateRecord,
    FeedUsageRecord,
    NmlMilkResult,
    SessionLocal,
    init_db,
)
from services.feed_cost_per_litre import feed_cost_per_litre_report  # noqa: E402
from services.feed_import import (  # noqa: E402
    feed_dmi_report,
    feed_operator_report,
    feed_rate_by_day_report,
    feed_rate_report,
    feed_usage_report,
    run_requested_import,
    run_scheduled_import,
    uk_today,
)
from services.feed_pages import (  # noqa: E402
    clear_saved_feed_pages,
    save_feed_pages,
    stored_cost_per_litre_report,
    stored_dmi_report,
    stored_operator_report,
    stored_parameters_sections,
    stored_rate_by_day_report,
    stored_rate_report,
    stored_rations_report,
    stored_usage_report,
)
from services.feed_parameters import editor_sections  # noqa: E402
from services.feed_rations import feed_rations_report  # noqa: E402

import app as dashboard  # noqa: E402


WHEN = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
DAY = dt.date(2026, 12, 14)


class SavedFeedPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        if get_user_by_email("saved-feed@example.com") is None:
            create_user(
                email="saved-feed@example.com",
                password="test-pass-123",
                permissions={"perm_home": True, "perm_feed": True},
            )

    def setUp(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            db.query(FeedRateDayRecord).delete()
            db.query(FeedUsageRecord).delete()
            db.query(FeedDmiRecord).delete()
            db.query(FeedOperatorRecord).delete()
            db.query(NmlMilkResult).delete()
            clear_saved_feed_pages(db)
            db.commit()
        finally:
            db.close()

    def _login(self, client):
        response = client.post(
            "/login",
            data={"email": "saved-feed@example.com", "password": "test-pass-123"},
        )
        self.assertEqual(response.status_code, 302)

    def _seed(self, db):
        yesterday = uk_today() - dt.timedelta(days=1)
        db.add(
            FeedRateRecord(
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                ration_name="Milkers",
                group_name="ALH High milkers",
                cow_count=120,
                feed_percent=100,
                total_fresh=5000,
                total_dm=2000,
                dm_kg_per_cow=16.67,
                cost=1234.5,
                scraped_date=DAY,
                import_timestamp=WHEN,
            )
        )
        db.add(
            FeedUsageRecord(
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                period_start=dt.date(2026, 11, 1),
                period_end=dt.date(2026, 11, 30),
                ingredient_name="Rape Meal",
                as_fed_kg=522593,
                dm_kg=470000,
                cost=150000,
                import_timestamp=WHEN,
            )
        )
        db.add(
            FeedDmiRecord(
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                pen_id="alh-high",
                pen_name="ALH High milkers",
                intake_date=yesterday,
                dmi_kg_per_cow=18.5,
                cost=150.0,
                import_timestamp=WHEN,
            )
        )
        db.add(
            FeedOperatorRecord(
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                period_start=uk_today().replace(day=1),
                period_end=uk_today(),
                operator_id="nigel",
                operator_name="Nigel",
                accuracy_date=yesterday,
                error_percent=2,
                accuracy_percent=98,
                load_count=4,
                import_timestamp=WHEN,
            )
        )
        db.add(
            NmlMilkResult(
                farm="ALH",
                producer_ref="ALH",
                sample_date=yesterday,
                sample_id="alh-saved",
                litres_load=1000.0,
                source="manual",
            )
        )
        db.commit()

    def test_saved_figures_match_the_live_reports(self):
        db = SessionLocal()
        try:
            self._seed(db)
            live = {
                "cost": feed_cost_per_litre_report(db),
                "dmi": feed_dmi_report(db),
                "rations": feed_rations_report(db),
                "rate": feed_rate_report(db),
                "rate_by_day": feed_rate_by_day_report(db),
                "usage": feed_usage_report(db, month=dt.date(2026, 11, 1)),
                "operators": feed_operator_report(db, month=uk_today().replace(day=1)),
                "parameters": editor_sections(db),
            }
            save_feed_pages(db)
            saved_cost = stored_cost_per_litre_report(db)
            self.assertEqual(saved_cost["herd"]["value"], live["cost"]["herd"]["value"])
            self.assertEqual(saved_cost["herd"]["litres"], live["cost"]["herd"]["litres"])
            self.assertEqual(saved_cost["herd"]["feed_cost"], live["cost"]["herd"]["feed_cost"])
            self.assertEqual(saved_cost["chart"], live["cost"]["chart"])
            self.assertEqual(stored_dmi_report(db)["groups"], live["dmi"]["groups"])
            self.assertEqual(
                stored_dmi_report(db)["group_sections"],
                live["dmi"]["group_sections"],
            )
            self.assertEqual(stored_rations_report(db)["groups"], live["rations"]["groups"])
            self.assertEqual(stored_rate_report(db)["rations"], live["rate"]["rations"])
            self.assertEqual(
                stored_rate_by_day_report(db, today=DAY)["rations"],
                live["rate_by_day"]["rations"],
            )
            self.assertEqual(
                stored_usage_report(db, month=dt.date(2026, 11, 1))["ingredients"],
                live["usage"]["ingredients"],
            )
            self.assertEqual(
                stored_operator_report(db, month=uk_today().replace(day=1))["operators"],
                live["operators"]["operators"],
            )
            self.assertEqual(stored_parameters_sections(db), live["parameters"])
        finally:
            db.close()

    def test_opening_a_page_reads_the_saved_figures(self):
        db = SessionLocal()
        try:
            self._seed(db)
            save_feed_pages(db)
            row = db.query(FeedRateRecord).one()
            row.cow_count = 9
            row.cost = 1
            usage = db.query(FeedUsageRecord).one()
            usage.as_fed_kg = 12
            dmi = db.query(FeedDmiRecord).one()
            dmi.dmi_kg_per_cow = 3
            dmi.cost = 9
            db.commit()
        finally:
            db.close()

        client = dashboard.app.test_client()
        self._login(client)
        rate = client.get("/feed/rate").get_data(as_text=True)
        self.assertIn("120", rate)
        self.assertIn("£1,234.50", rate)
        self.assertNotIn(">9<", rate)
        usage = client.get("/feed/usage?month=2026-11").get_data(as_text=True)
        self.assertIn("522,593", usage)
        self.assertNotIn(">12<", usage)
        dmi = client.get("/feed/dmi").get_data(as_text=True)
        self.assertIn("18.50", dmi)
        rations = client.get("/feed/rations").get_data(as_text=True)
        self.assertIn("MILKERS", rations)
        self.assertIn("Table by Day", rations)
        with patch("services.feed_pages.uk_today", return_value=DAY):
            by_day = client.get("/feed/rate-by-day").get_data(as_text=True)
        self.assertIn("ALH High milkers", by_day)
        self.assertIn("100.0", by_day)
        self.assertIn("14 Dec 2026", by_day)
        parameters = client.get("/feed/parameters").get_data(as_text=True)
        self.assertIn("ALH High milkers", parameters)
        operators = client.get("/feed/operators").get_data(as_text=True)
        self.assertIn("Nigel", operators)
        cost = client.get("/feed/cost-per-l").get_data(as_text=True)
        self.assertIn("£0.150", cost)

        db = SessionLocal()
        try:
            saved = (
                db.query(AppSetting)
                .filter(AppSetting.key.like("feed.pages.%"))
                .count()
            )
            self.assertGreaterEqual(saved, 8)
        finally:
            db.close()

    def test_a_missing_page_is_calculated_once_and_saved(self):
        db = SessionLocal()
        try:
            self._seed(db)
            self.assertIsNone(
                db.query(AppSetting).filter_by(key="feed.pages.rate").one_or_none()
            )
        finally:
            db.close()

        client = dashboard.app.test_client()
        self._login(client)
        first = client.get("/feed/rate").get_data(as_text=True)
        self.assertIn("£1,234.50", first)

        db = SessionLocal()
        try:
            self.assertIsNotNone(
                db.query(AppSetting).filter_by(key="feed.pages.rate").one_or_none()
            )
            row = db.query(FeedRateRecord).one()
            row.cost = 1
            db.commit()
        finally:
            db.close()

        second = client.get("/feed/rate").get_data(as_text=True)
        self.assertIn("£1,234.50", second)
        self.assertNotIn("£1.00", second)

    def test_a_later_import_replaces_the_saved_figures(self):
        db = SessionLocal()
        try:
            self._seed(db)
            save_feed_pages(db)
            row = db.query(FeedRateRecord).one()
            row.cost = 50
            db.commit()
        finally:
            db.close()

        with patch("services.feed_import.import_feed_rate", return_value={"rows_imported": 1}):
            run_requested_import("rate")

        client = dashboard.app.test_client()
        self._login(client)
        page = client.get("/feed/rate").get_data(as_text=True)
        self.assertIn("£50.00", page)
        self.assertNotIn("£1,234.50", page)
        rations = client.get("/feed/rations").get_data(as_text=True)
        self.assertIn("MILKERS", rations)
        self.assertIn("Table by Ration", rations)
        self.assertIn("Table by Day", rations)
        with patch("services.feed_pages.uk_today", return_value=DAY):
            by_day = client.get("/feed/rate-by-day").get_data(as_text=True)
        self.assertIn("ALH High milkers", by_day)
        self.assertIn("100.0", by_day)

    def test_scheduled_import_saves_the_feed_pages(self):
        db = SessionLocal()
        try:
            self._seed(db)
            with (
                patch(
                    "services.feed_import.import_feed_rate",
                    return_value={"rows_imported": 1, "ration_names": ["Milkers"]},
                ),
                patch("services.feed_import.import_feed_usage", return_value=None),
                patch(
                    "services.feed_import.import_feed_dmi",
                    return_value={"rows_imported": 1, "month": "2026-12"},
                ),
                patch(
                    "services.feed_import.import_operator_accuracy",
                    return_value={"operators": 1, "month": "2026-12"},
                ),
            ):
                run_scheduled_import(db, today=dt.date(2026, 12, 21))
            keys = {
                row.key
                for row in db.query(AppSetting).filter(AppSetting.key.like("feed.pages.%"))
            }
        finally:
            db.close()
        for name in (
            "feed.pages.cost_per_l",
            "feed.pages.dmi",
            "feed.pages.rations",
            "feed.pages.rate",
            "feed.pages.rate_by_day",
            "feed.pages.parameters",
            "feed.pages.usage.2026-11",
        ):
            self.assertIn(name, keys)
