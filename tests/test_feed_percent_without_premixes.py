"""Feed %'s, Table by Ration, and Table by Day leave Pre-Mixes off."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="feed-percent-no-premix-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FEEDLYNC_PASSWORD"] = "sentinel-secret-value"
os.environ["FEEDLYNC_USERNAME"] = "sentinel-user@example.com"

from services.auth import create_user, get_user_by_email  # noqa: E402
from services.database import (  # noqa: E402
    AppSetting,
    FeedRateDayRecord,
    FeedRateRecord,
    SessionLocal,
    init_db,
)
from services.feed_import import (  # noqa: E402
    feed_rate_by_day_report,
    feed_rate_report,
    run_requested_import,
)
from services.feed_pages import (  # noqa: E402
    clear_saved_feed_pages,
    save_feed_pages,
    stored_parameters_sections,
    stored_rate_by_day_report,
    stored_rate_report,
    stored_rations_report,
)
from services.feed_rations import classify_ration, feed_rations_report  # noqa: E402

import app as dashboard  # noqa: E402


WHEN = dt.datetime(2026, 12, 23, 8, 0, tzinfo=dt.timezone.utc)
DAY = dt.date(2026, 12, 23)
OLDER = dt.date(2026, 12, 22)


class FeedPercentWithoutPremixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        if get_user_by_email("no-premix@example.com") is None:
            create_user(
                email="no-premix@example.com",
                password="test-pass-123",
                permissions={"perm_home": True, "perm_feed": True},
            )

    def setUp(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            db.query(FeedRateDayRecord).delete()
            clear_saved_feed_pages(db)
            db.commit()
        finally:
            db.close()

    def _login(self, client):
        response = client.post(
            "/login",
            data={"email": "no-premix@example.com", "password": "test-pass-123"},
        )
        self.assertEqual(response.status_code, 302)

    def _add_rate(self, db, pen_name, ration_name, cows=10, percent=100.0):
        db.add(
            FeedRateRecord(
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                ration_name=ration_name,
                group_name=pen_name,
                cow_count=cows,
                feed_percent=percent,
                total_fresh=1000,
                total_dm=400,
                dm_kg_per_cow=16.0,
                cost=100.0,
                scraped_date=DAY,
                import_timestamp=WHEN,
            )
        )

    def _add_day(self, db, pen_name, ration_name, day, cows=10, percent=100.0):
        db.add(
            FeedRateDayRecord(
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                ration_name=ration_name,
                group_name=pen_name,
                cow_count=cows,
                feed_percent=percent,
                scraped_date=day,
                import_timestamp=WHEN,
            )
        )

    def _seed(self, db):
        self._add_rate(db, "ALH High milkers", "Milkers", cows=120, percent=101.5)
        self._add_rate(db, "ALH Premix", "Mix", cows=4, percent=100.0)
        self._add_rate(db, "SFR Premix Heifer", "SFR Premix Heifer", cows=80, percent=100.0)
        self._add_rate(db, "Caustic Wheat SFR", "Caustic wheat SFR", cows=4, percent=100.0)
        self._add_day(db, "ALH High milkers", "Milkers", OLDER, cows=120, percent=99.0)
        self._add_day(db, "ALH Premix", "Mix", OLDER, cows=4, percent=98.0)
        self._add_day(db, "SFR Premix Heifer", "SFR Premix Heifer", OLDER, cows=80, percent=100.0)
        db.commit()

    def test_classify_still_files_premix_pens_as_pre_mixes(self):
        self.assertEqual(classify_ration("Mix", "ALH Premix"), "pre-mixes")
        self.assertEqual(classify_ration("SFR Premix Heifer", "SFR Premix Heifer"), "pre-mixes")
        self.assertEqual(classify_ration("Caustic wheat SFR", "Caustic Wheat SFR"), "pre-mixes")

    def test_feed_percent_pages_drop_the_group_and_the_pens(self):
        db = SessionLocal()
        try:
            self._seed(db)
            rations = feed_rations_report(db)
            rate = feed_rate_report(db)
            by_day = feed_rate_by_day_report(db)
        finally:
            db.close()

        self.assertNotIn("pre-mixes", [group["id"] for group in rations["groups"]])
        shown = [pen["name"] for group in rations["groups"] for pen in group["pens"]]
        self.assertEqual(shown, ["ALH High milkers"])
        ration_names = [ration["ration_name"] for ration in rate["rations"]]
        self.assertEqual(ration_names, ["Milkers"])
        pens = [
            row["group_name"]
            for ration in rate["rations"]
            for row in ration["rows"]
            if not row["is_total"]
        ]
        self.assertEqual(pens, ["ALH High milkers"])
        day_rations = [ration["ration_name"] for ration in by_day["rations"]]
        self.assertEqual(day_rations, ["Milkers"])
        day_pens = [
            row["group_name"]
            for ration in by_day["rations"]
            for row in ration["rows"]
            if not row["is_total"]
        ]
        self.assertEqual(day_pens, ["ALH High milkers"])

        client = dashboard.app.test_client()
        self._login(client)
        rings = client.get("/feed/rations").get_data(as_text=True)
        table = client.get("/feed/rate").get_data(as_text=True)
        with patch("services.feed_pages.uk_today", return_value=DAY):
            days = client.get("/feed/rate-by-day").get_data(as_text=True)
        parameters = client.get("/feed/parameters").get_data(as_text=True)
        self.assertNotIn("PRE-MIXES", rings)
        self.assertNotIn('data-group="pre-mixes"', rings)
        self.assertNotIn("ALH Premix", rings)
        self.assertNotIn("SFR Premix Heifer", rings)
        self.assertIn("MILKERS", rings)
        self.assertNotIn("PRE-MIXES", table)
        self.assertNotIn("ALH Premix", table)
        self.assertNotIn(">Mix</h2>", table)
        self.assertIn("ALH High milkers", table)
        self.assertNotIn("PRE-MIXES", days)
        self.assertNotIn("ALH Premix", days)
        self.assertNotIn("SFR Premix Heifer", days)
        self.assertIn("ALH High milkers", days)
        self.assertIn(">PRE-MIXES</th>", parameters)
        self.assertIn("ALH Premix", parameters)

    def test_saved_pages_rebuild_without_premixes_after_import(self):
        db = SessionLocal()
        try:
            self._seed(db)
            stale_rations = {
                "groups": [{"id": "pre-mixes", "label": "PRE-MIXES", "pens": []}],
                "farms": [],
                "row_count": 4,
            }
            stale_rate = {
                "rations": [
                    {
                        "farm_name": "Thomasson Farms",
                        "ration_name": "Mix",
                        "rows": [
                            {"group_name": "ALH Premix", "is_total": False},
                            {"group_name": "Total", "is_total": True},
                        ],
                    }
                ],
                "row_count": 1,
            }
            db.add(AppSetting(key="feed.pages.rations", value=json.dumps(stale_rations)))
            db.add(AppSetting(key="feed.pages.rate", value=json.dumps(stale_rate)))
            db.add(AppSetting(key="feed.pages.rate_by_day", value=json.dumps(stale_rate)))
            db.commit()
        finally:
            db.close()

        with patch("services.feed_import.import_feed_rate", return_value={"rows_imported": 4}):
            run_requested_import("rate")

        db = SessionLocal()
        try:
            saved_rations = stored_rations_report(db)
            saved_rate = stored_rate_report(db)
            saved_days = stored_rate_by_day_report(db, today=DAY)
            parameters = stored_parameters_sections(db)
        finally:
            db.close()

        self.assertNotIn("pre-mixes", [group["id"] for group in saved_rations["groups"]])
        self.assertEqual(
            [ration["ration_name"] for ration in saved_rate["rations"]],
            ["Milkers"],
        )
        self.assertEqual(
            [ration["ration_name"] for ration in saved_days["rations"]],
            ["Milkers"],
        )
        parameter_labels = [
            group.get("label")
            for section in parameters
            for group in section.get("groups") or []
        ]
        parameter_pens = [
            pen.get("name")
            for section in parameters
            for group in section.get("groups") or []
            for pen in group.get("pens") or []
        ]
        self.assertIn("PRE-MIXES", parameter_labels)
        self.assertIn("ALH Premix", parameter_pens)
