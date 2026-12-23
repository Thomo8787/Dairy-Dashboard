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
    backfill_feed_rate_days_from_changes,
    feed_rate_by_day_report,
    import_feed_rate,
    two_full_months_plus_current_bounds,
)
from services.feedlync_api import (  # noqa: E402
    feed_plan_pens_from_ration,
    parse_feed_plan_factor_events,
    reconstruct_feed_percent_days,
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
IN_WINDOW = dt.date(2026, 11, 10)
OUTSIDE = dt.date(2026, 9, 30)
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
            report = feed_rate_by_day_report(db, today=TODAY)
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
                patch("services.feed_import.backfill_feed_rate_days_from_changes"),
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
            report = feed_rate_by_day_report(db, today=NEWER)
            self.assertEqual(
                [day["value"] for day in report["dates"]],
                ["2026-12-14", "2026-12-12"],
            )
        finally:
            db.close()

    def test_window_is_the_last_two_full_months_plus_the_current_month(self):
        self.assertEqual(
            two_full_months_plus_current_bounds(TODAY),
            (dt.date(2026, 10, 1), TODAY),
        )
        self.assertEqual(
            two_full_months_plus_current_bounds(dt.date(2027, 1, 1)),
            (dt.date(2026, 11, 1), dt.date(2027, 1, 1)),
        )

    def test_default_range_is_the_saved_window_and_skips_missing_days(self):
        db = SessionLocal()
        try:
            self._seed_days(db)
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        feed_percent=90.0,
                        scraped_date=IN_WINDOW,
                        import_timestamp=dt.datetime(
                            2026, 11, 10, 8, 0, tzinfo=dt.timezone.utc
                        ),
                    )
                )
            )
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        feed_percent=80.0,
                        scraped_date=OUTSIDE,
                        import_timestamp=dt.datetime(
                            2026, 9, 30, 8, 0, tzinfo=dt.timezone.utc
                        ),
                    )
                )
            )
            db.commit()
            save_feed_pages(db, today=TODAY)
            stored_days = {
                row.scraped_date for row in db.query(FeedRateDayRecord).all()
            }
            self.assertNotIn(OUTSIDE, stored_days)
            self.assertIn(IN_WINDOW, stored_days)
            report = stored_rate_by_day_report(db, today=TODAY)
            self.assertEqual(report["date_from"], "2026-10-01")
            self.assertEqual(report["date_to"], "2026-12-23")
            self.assertEqual(
                [day["value"] for day in report["dates"]],
                ["2026-12-14", "2026-12-12", "2026-11-10"],
            )
            self.assertNotIn("2026-09-30", [day["value"] for day in report["dates"]])
            self.assertNotIn(GAP.isoformat(), [day["value"] for day in report["dates"]])
            high = next(
                row
                for row in report["rations"][0]["rows"]
                if row["group_name"] == "ALH High milkers"
            )
            self.assertEqual(high["feed_percents"], [101.5, 98.0, 90.0])
            self.assertEqual(report["slider"]["from"], "2026-10-01")
            self.assertEqual(report["slider"]["to"], "2026-12-23")
            self.assertEqual(report["slider"]["days"][0]["value"], "2026-10-01")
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
            clamped = client.get(
                "/feed/rate-by-day?from=2026-09-01&to=2026-12-23"
            ).get_data(as_text=True)
        header = page.split("<thead>", 1)[1].split("</thead>", 1)[0]
        self.assertIn("14 Dec 2026", header)
        self.assertIn("10 Nov 2026", header)
        self.assertNotIn("30 Sep 2026", header)
        self.assertIn('id="from-label">01 Oct 2026</span>', page)
        self.assertIn('id="to-label">23 Dec 2026</span>', page)
        ranged_header = ranged.split("<thead>", 1)[1].split("</thead>", 1)[0]
        self.assertIn("12 Dec 2026", ranged_header)
        self.assertIn("10 Nov 2026", ranged_header)
        self.assertNotIn("14 Dec 2026", ranged_header)
        self.assertLess(ranged_header.index("12 Dec 2026"), ranged_header.index("10 Nov 2026"))
        self.assertNotIn("13 Dec 2026", ranged_header)
        self.assertIn('id="from-label">01 Oct 2026</span>', clamped)
        self.assertNotIn("30 Sep 2026", clamped.split("<thead>", 1)[1].split("</thead>", 1)[0])

    def test_range_keeps_the_most_recent_stored_date_on_the_left(self):
        report = apply_feed_rate_by_day_range(
            {
                "dates": [
                    {"value": "2026-12-14", "label": "14 Dec 2026"},
                    {"value": "2026-12-12", "label": "12 Dec 2026"},
                    {"value": "2026-11-10", "label": "10 Nov 2026"},
                    {"value": "2026-09-30", "label": "30 Sep 2026"},
                ],
                "rations": [
                    {
                        "farm_name": "Thomasson Farms",
                        "ration_name": "Milkers",
                        "rows": [
                            {
                                "group_name": "ALH High milkers",
                                "feed_percents": [101.5, 98.0, 90.0, 80.0],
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

    def test_twice_fed_pen_shows_the_combined_load_total(self):
        db = SessionLocal()
        try:
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        group_name="ALH HIGH 1",
                        cow_count=289,
                        feed_percent=87.0,
                        scraped_date=TODAY,
                    )
                )
            )
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        group_name="ALH HIGH 1",
                        cow_count=289,
                        feed_percent=20.0,
                        scraped_date=TODAY,
                    )
                )
            )
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        group_name="ALH HIGH 1",
                        cow_count=None,
                        feed_percent=86.0,
                        scraped_date=OLDER,
                    )
                )
            )
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        group_name="ALH HIGH 1",
                        cow_count=None,
                        feed_percent=20.0,
                        scraped_date=OLDER,
                    )
                )
            )
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        ration_name="ALH Low milkers",
                        group_name="ALH SHED 10",
                        cow_count=270,
                        feed_percent=89.0,
                        scraped_date=TODAY,
                    )
                )
            )
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        ration_name="ALH High milkers",
                        group_name="ALH SHED 10",
                        cow_count=270,
                        feed_percent=13.0,
                        scraped_date=TODAY,
                    )
                )
            )
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        ration_name="ALH High milkers",
                        group_name="ALH HIGH 2",
                        cow_count=285,
                        feed_percent=89.0,
                        scraped_date=TODAY,
                    )
                )
            )
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        ration_name="ALH High milkers",
                        group_name="ALH HIGH 2",
                        cow_count=285,
                        feed_percent=20.0,
                        scraped_date=TODAY,
                    )
                )
            )
            db.commit()
            report = feed_rate_by_day_report(db)
            by_ration = {ration["ration_name"]: ration for ration in report["rations"]}
            milkers = by_ration["Milkers"]
            high = next(row for row in milkers["rows"] if row["group_name"] == "ALH HIGH 1")
            self.assertEqual(high["feed_percents"], [107.0, 106.0])
            high_milkers = by_ration["ALH High milkers"]
            shed = next(
                row for row in high_milkers["rows"] if row["group_name"] == "ALH SHED 10"
            )
            self.assertEqual(shed["feed_percents"][0], 13.0)
            high2 = next(
                row for row in high_milkers["rows"] if row["group_name"] == "ALH HIGH 2"
            )
            self.assertEqual(high2["feed_percents"][0], 109.0)
            total = high_milkers["rows"][-1]
            self.assertTrue(total["is_total"])
            self.assertAlmostEqual(
                total["feed_percents"][0],
                (109.0 * 285 + 13.0 * 270) / (285 + 270),
            )
            low = by_ration["ALH Low milkers"]
            low_shed = next(row for row in low["rows"] if row["group_name"] == "ALH SHED 10")
            self.assertEqual(low_shed["feed_percents"][0], 89.0)
        finally:
            db.close()


_FACTOR_CHANGE = (
    "Ration factor for Pen {{property}} has changed from "
    "{{previousValue}} to {{currentValue}}"
)
_PEN_ADDED = "Pen {{property}} has been added"


def _change_row(*, when, plan, pen, previous, current):
    return {
        "entity": "FeedPlan",
        "entityName": plan,
        "changeDateTime": when,
        "changeLogMessage": [
            {
                "changeLog": _FACTOR_CHANGE,
                "values": {
                    "property": pen,
                    "previousValue": previous,
                    "currentValue": current,
                },
            }
        ],
    }


class FeedPercentHistoryTests(unittest.TestCase):
    def test_reconstructs_end_of_day_percent_from_changes_and_current_plans(self):
        pens = feed_plan_pens_from_ration(
            {
                "name": "Milkers",
                "isHidden": False,
                "feedPlans": [
                    {
                        "name": "Milkers 1",
                        "isHidden": False,
                        "feedPlanPens": [
                            {
                                "rationsfactor": 1.04,
                                "pen": {"name": "High group"},
                            },
                            {
                                "rationsfactor": 1.0,
                                "pen": {"name": "Low group"},
                            },
                            {
                                "rationsfactor": 0,
                                "pen": {"name": "Empty"},
                            },
                        ],
                    }
                ],
            },
            farm_id="thom-id",
            farm_name="ALH Farm",
        )
        events = parse_feed_plan_factor_events(
            [
                _change_row(
                    when="2026-12-10T08:00:00Z",
                    plan="Milkers 1",
                    pen="High group",
                    previous=100,
                    current=102,
                ),
                _change_row(
                    when="2026-12-12T08:00:00Z",
                    plan="Milkers 1",
                    pen="High group",
                    previous=102,
                    current=104,
                ),
                {
                    "entity": "FeedPlan",
                    "entityName": "Milkers 1",
                    "changeDateTime": "2026-12-11T07:00:00Z",
                    "changeLogMessage": [
                        {
                            "changeLog": _PEN_ADDED,
                            "values": {"property": "Low group"},
                        }
                    ],
                },
                _change_row(
                    when="2026-12-23T08:00:00Z",
                    plan="Milkers 1",
                    pen="High group",
                    previous=104,
                    current=104,
                ),
            ]
        )
        rows = reconstruct_feed_percent_days(
            pens,
            events,
            start=dt.date(2026, 12, 9),
            end=dt.date(2026, 12, 12),
        )
        by_pen_day = {
            (row["group_name"], row["scraped_date"]): row["feed_percent"] for row in rows
        }
        self.assertEqual(by_pen_day[("High group", dt.date(2026, 12, 9))], 100)
        self.assertEqual(by_pen_day[("High group", dt.date(2026, 12, 10))], 102)
        self.assertEqual(by_pen_day[("High group", dt.date(2026, 12, 11))], 102)
        self.assertEqual(by_pen_day[("High group", dt.date(2026, 12, 12))], 104)
        self.assertNotIn(("Low group", dt.date(2026, 12, 9)), by_pen_day)
        self.assertNotIn(("Low group", dt.date(2026, 12, 10)), by_pen_day)
        self.assertEqual(by_pen_day[("Low group", dt.date(2026, 12, 11))], 100)
        self.assertEqual(by_pen_day[("Low group", dt.date(2026, 12, 12))], 100)
        self.assertNotIn(("Empty", dt.date(2026, 12, 12)), by_pen_day)
        self.assertNotIn(dt.date(2026, 12, 8), {row["scraped_date"] for row in rows})
        self.assertNotIn(dt.date(2026, 12, 23), {row["scraped_date"] for row in rows})

    def test_unmatched_change_chain_is_left_empty(self):
        pens = [
            {
                "farm_id": "thom-id",
                "farm_name": "ALH Farm",
                "ration_name": "Milkers",
                "plan_name": "Milkers 1",
                "group_name": "High group",
                "feed_percent": 110,
            }
        ]
        events = parse_feed_plan_factor_events(
            [
                _change_row(
                    when="2026-12-10T08:00:00Z",
                    plan="Milkers 1",
                    pen="High group",
                    previous=100,
                    current=102,
                )
            ]
        )
        rows = reconstruct_feed_percent_days(
            pens,
            events,
            start=dt.date(2026, 12, 9),
            end=dt.date(2026, 12, 10),
        )
        self.assertEqual(rows, [])

    def test_backfill_writes_history_days_and_keeps_23_dec(self):
        init_db()
        db = SessionLocal()
        kept = dt.datetime(2026, 12, 23, 8, 0, tzinfo=dt.timezone.utc)
        try:
            db.query(FeedRateDayRecord).delete()
            db.add(
                FeedRateDayRecord(
                    **_rate_row(
                        feed_percent=101.5,
                        scraped_date=TODAY,
                        import_timestamp=kept,
                    )
                )
            )
            db.commit()
            reconstructed = [
                {
                    "farm_id": "thom-id",
                    "farm_name": "Thomasson Farms",
                    "ration_name": "Milkers",
                    "group_name": "ALH High milkers",
                    "feed_percent": 98.0,
                    "scraped_date": dt.date(2026, 12, 9),
                },
                {
                    "farm_id": "thom-id",
                    "farm_name": "Thomasson Farms",
                    "ration_name": "Milkers",
                    "group_name": "ALH High milkers",
                    "feed_percent": 99.0,
                    "scraped_date": dt.date(2026, 12, 22),
                },
                {
                    "farm_id": "thom-id",
                    "farm_name": "Thomasson Farms",
                    "ration_name": "Milkers",
                    "group_name": "ALH High milkers",
                    "feed_percent": 50.0,
                    "scraped_date": dt.date(2026, 12, 8),
                },
                {
                    "farm_id": "thom-id",
                    "farm_name": "Thomasson Farms",
                    "ration_name": "Milkers",
                    "group_name": "ALH High milkers",
                    "feed_percent": 12.0,
                    "scraped_date": TODAY,
                },
            ]
            with patch(
                "services.feed_import.fetch_reconstructed_feed_percent_days",
                return_value=reconstructed,
            ):
                result = backfill_feed_rate_days_from_changes(db, today=TODAY)
            self.assertEqual(result["days"], ["2026-12-09", "2026-12-22"])
            stored = {
                row.scraped_date: row.feed_percent
                for row in db.query(FeedRateDayRecord).all()
            }
            self.assertEqual(stored[dt.date(2026, 12, 9)], 98.0)
            self.assertEqual(stored[dt.date(2026, 12, 22)], 99.0)
            self.assertEqual(stored[TODAY], 101.5)
            self.assertNotIn(dt.date(2026, 12, 8), stored)
            report = feed_rate_by_day_report(db, today=TODAY)
            self.assertEqual(
                [day["value"] for day in report["dates"]],
                ["2026-12-23", "2026-12-22", "2026-12-09"],
            )
        finally:
            db.close()

    def test_fill_skips_history_days_outside_the_saved_window(self):
        init_db()
        db = SessionLocal()
        later = dt.date(2027, 3, 15)
        try:
            db.query(FeedRateDayRecord).delete()
            db.commit()
            with patch(
                "services.feed_import.fetch_reconstructed_feed_percent_days",
                return_value=[
                    {
                        "farm_id": "thom-id",
                        "farm_name": "Thomasson Farms",
                        "ration_name": "Milkers",
                        "group_name": "ALH High milkers",
                        "feed_percent": 98.0,
                        "scraped_date": dt.date(2026, 12, 9),
                    }
                ],
            ) as fetch:
                result = backfill_feed_rate_days_from_changes(db, today=later)
            fetch.assert_not_called()
            self.assertEqual(result["days"], [])
            self.assertEqual(db.query(FeedRateDayRecord).count(), 0)
        finally:
            db.close()

