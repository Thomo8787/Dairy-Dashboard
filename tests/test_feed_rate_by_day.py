"""Table by Day shows Feed % with the most recent recipe date on the left."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="feed-rate-by-day-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FEEDLYNC_PASSWORD"] = "sentinel-secret-value"
os.environ["FEEDLYNC_USERNAME"] = "sentinel-user@example.com"

from services.auth import create_user, get_user_by_email  # noqa: E402
from services.database import (  # noqa: E402
    FeedRateDayRecord,
    FeedRateRecord,
    SessionLocal,
    init_db,
)
from services.feed_import import (  # noqa: E402
    apply_feed_rate_by_day_range,
    feed_rate_by_day_report,
    import_feed_rate,
)
from services.feed_pages import (  # noqa: E402
    clear_saved_feed_pages,
    save_feed_pages,
    stored_rate_by_day_report,
)

import app as dashboard  # noqa: E402


WHEN = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
TODAY = dt.date(2026, 12, 23)
OLDER = dt.date(2026, 12, 12)
NEWER = dt.date(2026, 12, 14)
OUTSIDE = dt.date(2026, 11, 10)
GAP = dt.date(2026, 12, 13)


def _rate_row(**overrides):
    row = {
        "farm_id": "thom-id",
        "farm_name": "Thomasson Farms",
        "ration_name": "Milkers",
        "group_name": "ALH High milkers",
        "cow_count": 120,
        "feed_percent": 100,
        "total_fresh": 5000,
        "total_dm": 2000,
        "dm_kg_per_cow": 16.67,
        "cost": 1234.5,
        "scraped_date": NEWER,
        "import_timestamp": WHEN,
    }
    row.update(overrides)
    return row


class FeedRateByDayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        if get_user_by_email("feed-by-day@example.com") is None:
            create_user(
                email="feed-by-day@example.com",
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
            data={"email": "feed-by-day@example.com", "password": "test-pass-123"},
        )
        self.assertEqual(response.status_code, 302)

    def _seed_days(self, db):
        db.add(FeedRateRecord(**_rate_row(feed_percent=101.5)))
        db.add(
            FeedRateDayRecord(
                **_rate_row(
                    feed_percent=98.0,
                    scraped_date=OLDER,
                    import_timestamp=dt.datetime(2026, 12, 12, 8, 0, tzinfo=dt.timezone.utc),
                )
            )
        )
        db.add(
            FeedRateDayRecord(
                **_rate_row(
                    group_name="ALH Low milkers",
                    cow_count=80,
                    feed_percent=99.0,
                    scraped_date=OLDER,
                    import_timestamp=dt.datetime(2026, 12, 12, 8, 0, tzinfo=dt.timezone.utc),
                )
            )
        )
        db.commit()

    def test_report_puts_the_most_recent_date_first_and_keeps_feed_percent(self):
        db = SessionLocal()
        try:
            self._seed_days(db)
            report = feed_rate_by_day_report(db)
            self.assertEqual(
                [day["label"] for day in report["dates"]],
                ["14 Dec 2026", "12 Dec 2026"],
            )
            ration = report["rations"][0]
            self.assertEqual(ration["ration_name"], "Milkers")
            high = next(row for row in ration["rows"] if row["group_name"] == "ALH High milkers")
            self.assertEqual(high["feed_percents"], [101.5, 98.0])
            low = next(row for row in ration["rows"] if row["group_name"] == "ALH Low milkers")
            self.assertEqual(low["feed_percents"], [None, 99.0])
            total = ration["rows"][-1]
            self.assertTrue(total["is_total"])
            self.assertAlmostEqual(total["feed_percents"][0], 101.5)
            self.assertAlmostEqual(total["feed_percents"][1], (98.0 * 120 + 99.0 * 80) / 200)
        finally:
            db.close()

    def test_page_shows_dates_across_the_top_and_feed_percent_in_the_cells(self):
        db = SessionLocal()
        try:
            self._seed_days(db)
            save_feed_pages(db)
        finally:
            db.close()

        client = dashboard.app.test_client()
        self._login(client)
        rations = client.get("/feed/rations").get_data(as_text=True)
        self.assertIn("Table by Day", rations)
        self.assertIn('href="/feed/rate-by-day"', rations)
        self.assertIn("Table by Ration", rations)

        with patch("services.feed_pages.uk_today", return_value=TODAY):
            page = client.get("/feed/rate-by-day").get_data(as_text=True)
        self.assertIn('class="page-title">Table by Day</h1>', page)
        self.assertIn("Milkers", page)
        self.assertIn("ALH High milkers", page)
        self.assertIn('id="from-slider"', page)
        self.assertIn('id="to-slider"', page)
        self.assertIn('aria-label="From date"', page)
        self.assertIn('aria-label="To date"', page)
        header = page.split("<thead>", 1)[1].split("</thead>", 1)[0]
        self.assertLess(header.index("14 Dec 2026"), header.index("12 Dec 2026"))
        self.assertIn("101.5", page)
        self.assertIn("98.0", page)
        self.assertNotIn("Fresh kg", page)
        self.assertNotIn("DM kg/cow", page)
        self.assertNotIn("£1,234.50", page)

        ration_page = client.get("/feed/rate").get_data(as_text=True)
        self.assertIn("Fresh kg", ration_page)
        self.assertIn("£1,234.50", ration_page)

    def test_import_keeps_the_previous_recipe_date(self):
        db = SessionLocal()
        try:
            db.add(
                FeedRateRecord(
                    **_rate_row(
                        feed_percent=98.0,
                        scraped_date=OLDER,
                        import_timestamp=dt.datetime(
                            2026, 12, 12, 8, 0, tzinfo=dt.timezone.utc
                        ),
                    )
                )
            )
            db.commit()
            with (
                patch("services.feed_import.uk_today", return_value=NEWER),
                patch(
                    "services.feed_import.fetch_feed_rate_rows",
                    return_value=[
                        {
                            "farm_id": "thom-id",
                            "farm_name": "Thomasson Farms",
                            "ration_name": "Milkers",
                            "group_name": "ALH High milkers",
                            "cow_count": 120,
                            "feed_percent": 101.5,
                            "total_fresh": 5000,
                            "total_dm": 2000,
                            "dm_kg_per_cow": 16.67,
                            "cost": 1234.5,
                            "scraped_date": NEWER,
                        }
                    ],
                ),
            ):
                import_feed_rate(db)
            current = db.query(FeedRateRecord).one()
            self.assertEqual(current.scraped_date, NEWER)
            self.assertEqual(current.feed_percent, 101.5)
            days = {
                row.scraped_date: row.feed_percent
                for row in db.query(FeedRateDayRecord).all()
            }
            self.assertEqual(days[OLDER], 98.0)
            self.assertEqual(days[NEWER], 101.5)
            report = feed_rate_by_day_report(db)
            self.assertEqual(
                [day["value"] for day in report["dates"]],
                ["2026-12-14", "2026-12-12"],
            )
        finally:
            db.close()

    def test_default_range_is_the_last_thirty_days_and_skips_missing_days(self):
        db = SessionLocal()
        try:
            self._seed_days(db)
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        feed_percent=90.0,
                        scraped_date=OUTSIDE,
                        import_timestamp=dt.datetime(
                            2026, 11, 10, 8, 0, tzinfo=dt.timezone.utc
                        ),
                    )
                )
            )
            db.commit()
            save_feed_pages(db)
            report = stored_rate_by_day_report(db, today=TODAY)
            self.assertEqual(report["date_from"], "2026-11-24")
            self.assertEqual(report["date_to"], "2026-12-23")
            self.assertEqual(
                [day["value"] for day in report["dates"]],
                ["2026-12-14", "2026-12-12"],
            )
            self.assertNotIn("2026-11-10", [day["value"] for day in report["dates"]])
            self.assertNotIn(GAP.isoformat(), [day["value"] for day in report["dates"]])
            high = next(
                row
                for row in report["rations"][0]["rows"]
                if row["group_name"] == "ALH High milkers"
            )
            self.assertEqual(high["feed_percents"], [101.5, 98.0])
            self.assertEqual(report["slider"]["from"], "2026-11-24")
            self.assertEqual(report["slider"]["to"], "2026-12-23")
            self.assertEqual(report["slider"]["days"][0]["value"], "2026-11-10")
            self.assertEqual(report["slider"]["days"][-1]["value"], "2026-12-23")
        finally:
            db.close()

        client = dashboard.app.test_client()
        self._login(client)
        with patch("services.feed_pages.uk_today", return_value=TODAY):
            page = client.get("/feed/rate-by-day").get_data(as_text=True)
            ranged = client.get(
                "/feed/rate-by-day?from=2026-11-10&to=2026-12-12"
            ).get_data(as_text=True)
        self.assertIn("14 Dec 2026", page)
        self.assertNotIn("10 Nov 2026", page.split("<thead>", 1)[1].split("</thead>", 1)[0])
        header = ranged.split("<thead>", 1)[1].split("</thead>", 1)[0]
        self.assertIn("12 Dec 2026", header)
        self.assertIn("10 Nov 2026", header)
        self.assertNotIn("14 Dec 2026", header)
        self.assertLess(header.index("12 Dec 2026"), header.index("10 Nov 2026"))
        self.assertNotIn("13 Dec 2026", header)

    def test_range_keeps_the_most_recent_stored_date_on_the_left(self):
        report = apply_feed_rate_by_day_range(
            {
                "dates": [
                    {"value": "2026-12-14", "label": "14 Dec 2026"},
                    {"value": "2026-12-12", "label": "12 Dec 2026"},
                    {"value": "2026-11-10", "label": "10 Nov 2026"},
                ],
                "rations": [
                    {
                        "farm_name": "Thomasson Farms",
                        "ration_name": "Milkers",
                        "rows": [
                            {
                                "group_name": "ALH High milkers",
                                "feed_percents": [101.5, 98.0, 90.0],
                                "is_total": False,
                            }
                        ],
                    }
                ],
                "row_count": 3,
            },
            date_from="2026-12-12",
            date_to="2026-12-14",
            today=TODAY,
        )
        self.assertEqual(
            [day["label"] for day in report["dates"]],
            ["14 Dec 2026", "12 Dec 2026"],
        )
        self.assertEqual(report["rations"][0]["rows"][0]["feed_percents"], [101.5, 98.0])

