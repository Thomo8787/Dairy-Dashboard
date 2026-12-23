"""Feedlync feed rate and monthly usage import."""

from __future__ import annotations

import datetime as dt
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx

_fd, _DB_PATH = tempfile.mkstemp(prefix="feedlync-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FEEDLYNC_PASSWORD"] = "sentinel-secret-value"
os.environ["FEEDLYNC_USERNAME"] = "sentinel-user@example.com"

from services.auth import create_user  # noqa: E402
from services.database import (  # noqa: E402
    FeedDmiRecord,
    FeedImportStatus,
    FeedOperatorLoadIngredientRecord,
    FeedOperatorLoadRecord,
    FeedOperatorRecord,
    FeedRateRecord,
    FeedUsageRecord,
    SessionLocal,
    init_db,
)
from services.feed_pages import clear_saved_feed_pages  # noqa: E402
from services.feed_import import (  # noqa: E402
    _dmi_records_for_gauges,
    _dmi_status,
    _operator_status,
    _rate_status,
    _usage_status,
    accuracy_tone,
    dmi_gauge_figures,
    dmi_chart_window,
    dmi_rolling_average,
    feed_dmi_report,
    feed_operator_report,
    feed_rate_report,
    feed_usage_report,
    get_dmi_import_status,
    import_feed_dmi,
    import_feed_rate,
    import_recent_feed_dmi,
    import_feed_usage,
    import_operator_accuracy,
    import_previous_month_usage_if_due,
    previous_month_usage_import_month,
    resolve_operator_month,
    resolve_usage_month,
    run_requested_import,
    run_scheduled_import,
    start_feed_dmi_import,
    start_feed_rate_import,
    start_feed_usage_import,
    start_operator_accuracy_import,
)
from services.feed_rations import (  # noqa: E402
    classify_ration,
    combined_feed_percent,
    farm_code_from_pen,
    feed_rations_report,
    gauge_tone,
)
from services.feedlync_api import (  # noqa: E402
    farm_local_range,
    fetch_dmi_rows,
    fetch_feed_rate_rows,
    fetch_operator_accuracy_rows,
    fetch_operator_load_rows,
    fetch_usage_rows,
    inclusive_london_range,
    merge_usage_ingredients,
    month_bounds,
    load_accuracy_from_weights,
    operator_accuracy_rows,
    operator_load_row,
    previous_calendar_month,
    ration_to_rows,
    select_thomasson_farms,
    summary_to_dmi_rows,
    utc_month_range,
)
from services.feedlync_auth import (  # noqa: E402
    _extract_code,
    public_error,
    save_refresh_token,
)

import app as dashboard  # noqa: E402


_ROOT = Path(__file__).resolve().parents[1]
_SENTINEL_PASSWORD = "sentinel-secret-value"


def _ration_detail() -> dict:
    return {
        "name": "Milkers",
        "isHidden": False,
        "rationIngredients": [
            {
                "amountField": 10,
                "ingredient": {"drymatter": 40, "price": 200},
            }
        ],
        "feedPlans": [
            {
                "isHidden": False,
                "feedPlanPens": [
                    {
                        "rationsfactor": 1,
                        "pen": {"name": "High group", "numberOfAnimals": 50},
                    },
                    {
                        "rationsfactor": 0,
                        "pen": {"name": "Empty", "numberOfAnimals": 10},
                    },
                    {
                        "rationsfactor": 1,
                        "pen": {"name": "N/A", "numberOfAnimals": 4},
                    },
                ],
            }
        ],
    }


class SelectionAndParsingTests(unittest.TestCase):
    def test_thomasson_farm_is_chosen_and_other_farms_are_left_out(self):
        chosen = select_thomasson_farms(
            [
                {"id": "cwrt-id", "name": "Cwrt Malle"},
                {"id": "gad-id", "name": "Green Acre"},
                {"id": "thom-id", "name": "THOMASSON Farms"},
            ]
        )
        self.assertEqual(chosen, [{"id": "thom-id", "name": "THOMASSON Farms"}])

    def test_only_visible_farm_is_used_when_the_name_omits_thomasson(self):
        chosen = select_thomasson_farms([{"id": "only", "name": "Home farm"}])
        self.assertEqual(chosen[0]["id"], "only")

    def test_several_unnamed_farms_need_a_thomasson_match(self):
        with self.assertRaises(ValueError):
            select_thomasson_farms(
                [
                    {"id": "a", "name": "Cwrt Malle"},
                    {"id": "b", "name": "Green Acre"},
                ]
            )

    def test_recipe_row_uses_pen_count_fresh_dm_and_cost(self):
        rows = ration_to_rows(
            _ration_detail(),
            scraped_date=dt.date(2026, 12, 14),
            farm_id="thom-id",
            farm_name="Thomasson Farms",
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["ration_name"], "Milkers")
        self.assertEqual(row["group_name"], "High group")
        self.assertEqual(row["cow_count"], 50)
        self.assertEqual(row["feed_percent"], 100)
        self.assertEqual(row["total_fresh"], 500)
        self.assertEqual(row["total_dm"], 200)
        self.assertEqual(row["dm_kg_per_cow"], 4)
        self.assertEqual(row["cost"], 100)

    def test_hidden_ration_is_skipped(self):
        detail = _ration_detail()
        detail["isHidden"] = True
        self.assertEqual(
            ration_to_rows(
                detail,
                scraped_date=dt.date(2026, 12, 14),
                farm_id="thom-id",
                farm_name="Thomasson",
            ),
            [],
        )

    def test_usage_keeps_mixer_totals_and_adds_hand_added_ingredients(self):
        rows = merge_usage_ingredients(
            [
                {
                    "ingredientName": "Rape Meal",
                    "quantity": 200,
                    "drymatterQuantity": 180,
                    "cost": 50,
                },
                {
                    "ingredientName": "Rape Meal",
                    "quantity": 100,
                    "drymatterQuantity": 90,
                    "cost": 25,
                },
                {
                    "ingredientName": "Grass Silage",
                    "quantity": 10,
                    "drymatterQuantity": 3,
                    "cost": 1,
                },
            ],
            {
                "2026-08-01": [
                    {
                        "ingredientName": "Rape Meal",
                        "quantity": 999,
                        "drymatterQuantity": 1,
                        "cost": 1,
                    },
                    {
                        "ingredientName": "Ammonium Chloride",
                        "quantity": 4,
                        "drymatterQuantity": 4,
                        "cost": 2,
                    },
                ],
                "2026-08-02": [
                    {
                        "ingredientName": "Ammonium Chloride",
                        "quantity": 6,
                        "drymatterQuantity": 6,
                        "cost": 3,
                    }
                ],
            },
            farm_id="thom-id",
            farm_name="Thomasson Farms",
        )
        by_name = {row["ingredient_name"]: row for row in rows}
        self.assertEqual(by_name["Rape Meal"]["as_fed_kg"], 300)
        self.assertEqual(by_name["Rape Meal"]["dm_kg"], 270)
        self.assertEqual(by_name["Rape Meal"]["cost"], 75)
        self.assertEqual(by_name["Grass Silage"]["as_fed_kg"], 10)
        self.assertEqual(by_name["Ammonium Chloride"]["as_fed_kg"], 10)
        self.assertEqual(by_name["Ammonium Chloride"]["dm_kg"], 10)
        self.assertEqual(by_name["Ammonium Chloride"]["cost"], 5)

    def test_previous_month_usage_runs_only_on_the_second(self):
        self.assertIsNone(previous_month_usage_import_month(dt.date(2026, 9, 1)))
        self.assertEqual(
            previous_month_usage_import_month(dt.date(2026, 9, 2)),
            dt.date(2026, 8, 1),
        )
        self.assertIsNone(previous_month_usage_import_month(dt.date(2026, 9, 3)))
        self.assertEqual(
            previous_month_usage_import_month(dt.date(2026, 1, 2)),
            dt.date(2025, 12, 1),
        )

    def test_month_window_matches_feedlync_last_month_encoding(self):
        start, end = month_bounds(2026, 8)
        self.assertEqual((start, end), (dt.date(2026, 8, 1), dt.date(2026, 8, 31)))
        self.assertEqual(previous_calendar_month(dt.date(2026, 9, 7)), start)
        encoded_start, encoded_end = utc_month_range(start, end)
        self.assertEqual(encoded_start, "2026-08-01T00:00:00.000Z")
        self.assertEqual(encoded_end, "2026-09-01T00:00:00.000Z")
        self.assertEqual(resolve_usage_month("2026-08", today=dt.date(2026, 9, 7)), start)
        self.assertEqual(
            farm_local_range(start, end),
            ("2026-08-01T00:00:00", "2026-08-31T23:59:59.999"),
        )
        self.assertEqual(
            inclusive_london_range(start, end),
            ("2026-07-31T23:00:00.000Z", "2026-08-31T22:59:59.999Z"),
        )
        self.assertEqual(
            resolve_operator_month(None, today=dt.date(2026, 12, 14)),
            dt.date(2026, 12, 1),
        )
        self.assertEqual(
            resolve_operator_month("2026-11", today=dt.date(2026, 12, 14)),
            dt.date(2026, 11, 1),
        )

    def test_operator_accuracy_uses_mix_error_and_skips_hidden_operators(self):
        rows = operator_accuracy_rows(
            [
                {"id": "sam", "name": "Sam Jones", "isHidden": False},
                {"id": "quiet", "name": "Quiet Lane"},
                {"id": "hidden", "name": "Hidden Hand", "isHidden": True},
            ],
            [
                {
                    "id": "sam",
                    "name": "Sam Jones",
                    "dateAccuarcies": [
                        {"date": "2026-12-01T00:00:00", "error": 2},
                        {"date": "2026-12-02T00:00:00", "error": -4},
                        {"date": "2026-12-03T00:00:00", "error": None},
                        {"date": "2026-11-30T00:00:00", "error": 50},
                    ],
                },
                {
                    "id": "hidden",
                    "name": "Hidden Hand",
                    "dateAccuarcies": [{"date": "2026-12-04T00:00:00", "error": 20}],
                },
                {
                    "operatorId": "relief",
                    "operatorName": "Relief Cover",
                    "dateAccuracies": [{"date": "2026-12-05", "accuracy": 88}],
                },
            ],
            farm_id="thom-id",
            farm_name="Thomasson Farms",
            period_start=dt.date(2026, 12, 1),
            period_end=dt.date(2026, 12, 31),
        )
        by_name: dict[str, list[dict]] = {}
        for row in rows:
            by_name.setdefault(row["operator_name"], []).append(row)
        self.assertEqual(set(by_name), {"Sam Jones", "Quiet Lane", "Relief Cover"})
        sam = by_name["Sam Jones"]
        self.assertEqual(len(sam), 2)
        self.assertEqual(sam[0]["accuracy_date"], dt.date(2026, 12, 1))
        self.assertEqual(sam[0]["error_percent"], 2)
        self.assertEqual(sam[0]["accuracy_percent"], 98)
        self.assertEqual(sam[1]["error_percent"], -4)
        self.assertEqual(sam[1]["accuracy_percent"], 96)
        quiet = by_name["Quiet Lane"][0]
        self.assertIsNone(quiet["accuracy_date"])
        self.assertIsNone(quiet["accuracy_percent"])
        relief = by_name["Relief Cover"][0]
        self.assertEqual(relief["operator_id"], "relief")
        self.assertEqual(relief["accuracy_percent"], 88)
        self.assertIsNone(relief["error_percent"])
        self.assertNotIn("Hidden Hand", by_name)

    def test_load_accuracy_is_loaded_weight_against_planned(self):
        accuracy, error = load_accuracy_from_weights(1000, 940)
        self.assertEqual(accuracy, 94)
        self.assertEqual(error, -6)
        row = operator_load_row(
            {
                "id": "load-1",
                "operatorId": "chris",
                "operatorName": "Chris W",
                "utcDate": "2026-12-12T08:15:00Z",
                "feedPlanName": "ALH High milkers",
                "plannedQuantity": 1000,
                "quantity": 940,
                "loadIngredients": [
                    {
                        "ingredientName": "Grass Silage",
                        "plannedQuantity": 600,
                        "quantity": 540,
                    },
                    {
                        "ingredientName": "Blend",
                        "plannedQuantity": 400,
                        "quantity": 400,
                    },
                ],
            },
            farm_id="thom-id",
            farm_name="Thomasson Farms",
            period_start=dt.date(2026, 12, 1),
            period_end=dt.date(2026, 12, 31),
        )
        self.assertIsNotNone(row)
        self.assertEqual(row["load_date"], dt.date(2026, 12, 12))
        self.assertEqual(row["accuracy_percent"], 94)
        self.assertEqual(row["ingredients"][0]["ingredient_name"], "Grass Silage")
        self.assertEqual(row["ingredients"][0]["accuracy_percent"], 90)
        nested = operator_load_row(
            {
                "id": "load-nested",
                "operatorId": "nigel",
                "loadOperator": {"id": "nigel", "name": "Nigel"},
                "utcDate": "2026-12-05T08:15:00Z",
                "feedPlan": {"name": "ALH High milkers"},
                "plannedQuantity": 1000,
                "quantity": 917,
            },
            farm_id="thom-id",
            farm_name="Thomasson Farms",
            period_start=dt.date(2026, 12, 1),
            period_end=dt.date(2026, 12, 31),
        )
        self.assertIsNotNone(nested)
        self.assertEqual(nested["operator_name"], "Nigel")
        self.assertEqual(nested["feed_plan_name"], "ALH High milkers")
        concentrate = operator_load_row(
            {
                "id": "load-conc",
                "operatorId": "nigel",
                "operatorName": "Nigel",
                "utcDate": "2026-12-05T09:00:00Z",
                "concentrate": True,
                "plannedQuantity": 200,
                "quantity": 180,
                "loadIngredients": [
                    {
                        "ingredientName": "Blend",
                        "plannedQuantity": 200,
                        "quantity": 180,
                    }
                ],
            },
            farm_id="thom-id",
            farm_name="Thomasson Farms",
            period_start=dt.date(2026, 12, 1),
            period_end=dt.date(2026, 12, 31),
        )
        self.assertEqual(concentrate["feed_plan_name"], "Blend")
        hidden = operator_load_row(
            {
                "id": "load-2",
                "operatorId": "hidden",
                "operatorName": "Hidden Hand",
                "utcDate": "2026-12-12T08:15:00Z",
                "plannedQuantity": 1000,
                "quantity": 900,
            },
            farm_id="thom-id",
            farm_name="Thomasson Farms",
            period_start=dt.date(2026, 12, 1),
            period_end=dt.date(2026, 12, 31),
            hidden_ids={"hidden"},
            hidden_names={"hidden hand"},
        )
        self.assertIsNone(hidden)

    def test_public_errors_do_not_repeat_the_login(self):
        text = public_error(
            f"Login failed for sentinel-user@example.com / {_SENTINEL_PASSWORD}"
        )
        self.assertNotIn(_SENTINEL_PASSWORD, text)
        self.assertNotIn("sentinel-user@example.com", text)
        self.assertIn("[redacted]", text)

    def test_authorization_code_can_come_from_the_redirect(self):
        self.assertEqual(
            _extract_code("https://app.feedlync.com/redirect.html?code=abc123&state=1"),
            "abc123",
        )

    def test_import_code_does_not_list_other_farms_rations(self):
        for name in (
            "services/feedlync_api.py",
            "services/feedlync_auth.py",
            "services/feed_import.py",
            "services/feed_routes.py",
            "scripts/import_feed_data.py",
        ):
            text = (_ROOT / name).read_text(encoding="utf-8")
            for banned in ("Cwrt", "Coomb", "GAD"):
                self.assertNotIn(banned, text, name)


class ImportStorageTests(unittest.TestCase):
    def setUp(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            db.query(FeedUsageRecord).delete()
            db.query(FeedDmiRecord).delete()
            db.query(FeedOperatorLoadIngredientRecord).delete()
            db.query(FeedOperatorLoadRecord).delete()
            db.query(FeedOperatorRecord).delete()
            db.query(FeedImportStatus).delete()
            db.commit()
        finally:
            db.close()
        _rate_status.update(status="idle", message="", rows_imported=0, latest_import=None)
        _usage_status.update(
            status="idle", message="", rows_imported=0, latest_import=None, month=None
        )
        _dmi_status.update(
            status="idle", message="", rows_imported=0, latest_import=None, month=None
        )
        _operator_status.update(
            status="idle", message="", rows_imported=0, latest_import=None, month=None
        )

    def test_feed_rate_import_replaces_the_snapshot(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path, request.headers.get("farm")))
            if request.method == "POST":
                return httpx.Response(
                    200, json={"access_token": "access-token", "refresh_token": "next-token"}
                )
            if request.url.path.endswith("/farms/summary"):
                return httpx.Response(
                    200,
                    json=[
                        {"id": "cwrt-id", "name": "Cwrt Malle"},
                        {"id": "thom-id", "name": "Thomasson Farms"},
                    ],
                )
            if request.url.path.endswith("/rations"):
                return httpx.Response(200, json=[{"id": "r1", "name": "Milkers"}])
            if request.url.path.endswith("/rations/r1"):
                return httpx.Response(200, json=_ration_detail())
            return httpx.Response(404)

        db = SessionLocal()
        try:
            save_refresh_token(db, "stored-token")
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                rows = fetch_feed_rate_rows(
                    db, client=client, scraped_date=dt.date(2026, 12, 14)
                )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["farm_id"], "thom-id")
            farm_headers = [farm for _method, path, farm in calls if path.endswith("/rations")]
            self.assertEqual(farm_headers, ["thom-id"])
            self.assertNotIn("cwrt-id", farm_headers)

            with (
                patch(
                    "services.feed_import.fetch_feed_rate_rows",
                    return_value=rows,
                ),
                patch("services.feed_import.backfill_feed_rate_days_from_changes"),
            ):
                result = import_feed_rate(db)
            self.assertEqual(result["rows_imported"], 1)
            report = feed_rate_report(db)
            self.assertEqual(report["farm_label"], "Thomasson Farms")
            self.assertEqual(report["rations"][0]["ration_name"], "Milkers")
            total = report["rations"][0]["rows"][-1]
            self.assertTrue(total["is_total"])
            self.assertEqual(total["cow_count"], 50)
            self.assertEqual(total["total_fresh"], 500)
            self.assertEqual(total["total_dm"], 200)
            self.assertEqual(total["cost"], 100)
        finally:
            db.close()

    def test_usage_import_replaces_only_the_selected_month(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(200, json={"access_token": "access-token"})
            if request.url.path.endswith("/farms/summary"):
                return httpx.Response(200, json=[{"id": "thom-id", "name": "Thomasson Farms"}])
            if request.url.path.endswith("/IngredientSpends") or request.url.path.endswith(
                "/ingredientspends"
            ):
                return httpx.Response(
                    200,
                    json=[
                        {
                            "ingredientName": "Rape Meal",
                            "quantity": 522593,
                            "drymatterQuantity": 470000,
                            "cost": 150000,
                        }
                    ],
                )
            if "FeedPlanLoadIngredientSpendsByDate" in request.url.path:
                return httpx.Response(
                    200,
                    json={
                        "2026-08-01": [
                            {
                                "ingredientName": "Ammonium Chloride",
                                "quantity": 12,
                                "drymatterQuantity": 12,
                                "cost": 8,
                            }
                        ]
                    },
                )
            return httpx.Response(404)

        db = SessionLocal()
        try:
            save_refresh_token(db, "stored-token")
            db.add(
                FeedUsageRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    period_start=dt.date(2026, 7, 1),
                    period_end=dt.date(2026, 7, 31),
                    ingredient_name="Keep Me",
                    as_fed_kg=1,
                    dm_kg=1,
                    cost=1,
                    import_timestamp=dt.datetime.now(dt.timezone.utc),
                )
            )
            db.commit()
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                fetched = fetch_usage_rows(
                    db,
                    period_start=dt.date(2026, 8, 1),
                    period_end=dt.date(2026, 8, 31),
                    client=client,
                )
            self.assertEqual(
                {row["ingredient_name"] for row in fetched},
                {"Rape Meal", "Ammonium Chloride"},
            )
            with patch("services.feed_import.fetch_usage_rows", return_value=fetched):
                imported = import_feed_usage(db, month=dt.date(2026, 8, 1))
            self.assertEqual(imported["rows_imported"], 2)
            report = feed_usage_report(db, month=dt.date(2026, 8, 1))
            self.assertEqual(report["totals"]["as_fed_kg"], 522593 + 12)
            self.assertEqual(report["totals"]["dm_kg"], 470000 + 12)
            self.assertEqual(report["totals"]["cost"], 150008)
            kept = db.query(FeedUsageRecord).filter_by(ingredient_name="Keep Me").one()
            self.assertEqual(kept.period_start, dt.date(2026, 7, 1))
        finally:
            db.close()

    def test_operator_accuracy_import_uses_the_public_client_and_keeps_other_months(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(
                (
                    request.url.path,
                    request.headers.get("farm"),
                    request.url.params.get("from"),
                    request.url.params.get("to"),
                    request.url.params.get("operators"),
                )
            )
            if request.method == "POST":
                return httpx.Response(200, json={"access_token": "access-token"})
            if request.url.path.endswith("/farms/summary"):
                return httpx.Response(
                    200,
                    json=[
                        {"id": "other-id", "name": "Other Farm"},
                        {"id": "thom-id", "name": "Thomasson Farms"},
                    ],
                )
            if request.url.path.endswith("/Operators"):
                return httpx.Response(
                    200,
                    json=[
                        {"id": "sam", "name": "Sam Jones"},
                        {"id": "hidden", "name": "Hidden Hand", "isHidden": True},
                    ],
                )
            if request.url.path.endswith("/OperatorAccuracy"):
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": "sam",
                            "name": "Sam Jones",
                            "dateAccuarcies": [
                                {"date": "2026-12-01T00:00:00", "error": 2.5}
                            ],
                        }
                    ],
                )
            if request.url.path.endswith("/LoadsWithPagination"):
                return httpx.Response(200, json={"items": [], "totalCount": 6, "pageIndex": 0})
            return httpx.Response(404)

        db = SessionLocal()
        try:
            save_refresh_token(db, "stored-token")
            db.add(
                FeedOperatorRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    period_start=dt.date(2026, 11, 1),
                    period_end=dt.date(2026, 11, 30),
                    operator_id="keep",
                    operator_name="Keep Me",
                    accuracy_date=dt.date(2026, 11, 2),
                    error_percent=1,
                    accuracy_percent=99,
                    import_timestamp=dt.datetime.now(dt.timezone.utc),
                )
            )
            db.commit()
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                fetched = fetch_operator_accuracy_rows(
                    db,
                    period_start=dt.date(2026, 12, 1),
                    period_end=dt.date(2026, 12, 31),
                    client=client,
                )
            accuracy_calls = [call for call in calls if call[0].endswith("/OperatorAccuracy")]
            operator_calls = [call for call in calls if call[0].endswith("/Operators")]
            self.assertEqual(accuracy_calls[0][1], "thom-id")
            self.assertEqual(operator_calls[0][1], "thom-id")
            self.assertNotIn("other-id", [call[1] for call in accuracy_calls + operator_calls])
            self.assertEqual(accuracy_calls[0][2], "2026-12-01T00:00:00")
            self.assertEqual(accuracy_calls[0][3], "2026-12-31T23:59:59.999")
            load_calls = [call for call in calls if call[0].endswith("/LoadsWithPagination")]
            self.assertEqual(len(load_calls), 1)
            self.assertEqual(load_calls[0][1], "thom-id")
            self.assertEqual(load_calls[0][2], "2026-12-01T00:00:00.000Z")
            self.assertEqual(load_calls[0][3], "2026-12-31T23:59:59.999Z")
            self.assertEqual(load_calls[0][4], "sam")
            self.assertNotIn("other-id", [call[1] for call in load_calls])
            self.assertEqual(fetched[0]["operator_name"], "Sam Jones")
            self.assertEqual(fetched[0]["accuracy_percent"], 97.5)
            self.assertEqual(fetched[0]["load_count"], 6)
            self.assertNotIn("Hidden Hand", {row["operator_name"] for row in fetched})
            with (
                patch(
                    "services.feed_import.fetch_operator_accuracy_rows",
                    return_value=fetched,
                ),
                patch(
                    "services.feed_import.fetch_operator_load_rows",
                    return_value=[],
                ),
            ):
                imported = import_operator_accuracy(db, month=dt.date(2026, 12, 1))
            self.assertEqual(imported["operators"], 1)
            report = feed_operator_report(db, month=dt.date(2026, 12, 1))
            self.assertEqual(report["operators"][0]["load_accuracy"], 97.5)
            self.assertEqual(report["operators"][0]["load_error"], 2.5)
            self.assertEqual(report["operators"][0]["load_count"], 6)
            self.assertEqual(report["operators"][0]["fill"], 97.5)
            self.assertEqual(report["operators"][0]["tone"], "green")
            self.assertEqual(report["source"], "Feedlync mixes")
            kept = db.query(FeedOperatorRecord).filter_by(operator_name="Keep Me").one()
            self.assertEqual(kept.period_start, dt.date(2026, 11, 1))
            self.assertNotIn(_SENTINEL_PASSWORD, report["source"])
        finally:
            db.close()

    def test_operator_load_import_stores_dates_and_ingredients(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(200, json={"access_token": "access-token"})
            if request.url.path.endswith("/farms/summary"):
                return httpx.Response(
                    200, json=[{"id": "thom-id", "name": "Thomasson Farms"}]
                )
            if request.url.path.endswith("/Operators"):
                return httpx.Response(
                    200,
                    json=[
                        {"id": "chris", "name": "Chris W"},
                        {"id": "hidden", "name": "Hidden Hand", "isHidden": True},
                    ],
                )
            if request.url.path.endswith("/OperatorAccuracy"):
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": "chris",
                            "name": "Chris W",
                            "dateAccuarcies": [
                                {"date": "2026-12-12T00:00:00", "error": 10.1}
                            ],
                        }
                    ],
                )
            if request.url.path.endswith("/LoadsWithPagination"):
                if request.url.params.get("pageSize") == "1":
                    return httpx.Response(
                        200, json={"items": [], "totalCount": 2, "pageIndex": 0}
                    )
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": "low-1",
                                "operatorId": "chris",
                                "operatorName": "Chris W",
                                "utcDate": "2026-12-12T08:15:00Z",
                                "feedPlanName": "ALH High milkers",
                                "plannedQuantity": 1000,
                                "quantity": 940,
                            },
                            {
                                "id": "hidden-1",
                                "operatorId": "hidden",
                                "operatorName": "Hidden Hand",
                                "utcDate": "2026-12-12T09:00:00Z",
                                "plannedQuantity": 1000,
                                "quantity": 800,
                                "loadIngredients": [
                                    {
                                        "ingredientName": "Straw",
                                        "plannedQuantity": 100,
                                        "quantity": 80,
                                    }
                                ],
                            },
                        ],
                        "totalCount": 2,
                    },
                )
            if request.url.path.endswith("/Loads/low-1"):
                return httpx.Response(
                    200,
                    json={
                        "id": "low-1",
                        "operatorId": "chris",
                        "operatorName": "Chris W",
                        "utcDate": "2026-12-12T08:15:00Z",
                        "feedPlanName": "ALH High milkers",
                        "plannedQuantity": 1000,
                        "quantity": 940,
                        "loadIngredients": [
                            {
                                "ingredientName": "Grass Silage",
                                "plannedQuantity": 600,
                                "quantity": 540,
                            }
                        ],
                    },
                )
            return httpx.Response(404)

        db = SessionLocal()
        try:
            save_refresh_token(db, "stored-token")
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                fetched = fetch_operator_accuracy_rows(
                    db,
                    period_start=dt.date(2026, 12, 1),
                    period_end=dt.date(2026, 12, 31),
                    client=client,
                )
                loads = fetch_operator_load_rows(
                    db,
                    period_start=dt.date(2026, 12, 1),
                    period_end=dt.date(2026, 12, 31),
                    client=client,
                )
            self.assertEqual(fetched[0]["load_count"], 2)
            self.assertEqual(len(loads), 1)
            self.assertEqual(loads[0]["load_id"], "low-1")
            self.assertEqual(loads[0]["load_date"], dt.date(2026, 12, 12))
            self.assertEqual(loads[0]["accuracy_percent"], 94)
            self.assertEqual(loads[0]["ingredients"][0]["ingredient_name"], "Grass Silage")
            with (
                patch(
                    "services.feed_import.fetch_operator_accuracy_rows",
                    return_value=fetched,
                ),
                patch(
                    "services.feed_import.fetch_operator_load_rows",
                    return_value=loads,
                ),
            ):
                import_operator_accuracy(db, month=dt.date(2026, 12, 1))
            stored = db.query(FeedOperatorLoadRecord).filter_by(load_id="low-1").one()
            self.assertEqual(stored.accuracy_percent, 94)
            ingredient = (
                db.query(FeedOperatorLoadIngredientRecord).filter_by(load_id="low-1").one()
            )
            self.assertEqual(ingredient.ingredient_name, "Grass Silage")
        finally:
            db.close()

    def test_operator_load_import_fills_names_the_list_omits(self):
        detail_calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(200, json={"access_token": "access-token"})
            if request.url.path.endswith("/farms/summary"):
                return httpx.Response(
                    200, json=[{"id": "thom-id", "name": "Thomasson Farms"}]
                )
            if request.url.path.endswith("/Operators"):
                return httpx.Response(
                    200, json=[{"id": "nigel", "name": "Nigel"}]
                )
            if request.url.path.endswith("/LoadsWithPagination"):
                self.assertEqual(request.url.params.get("feedPlan"), "true")
                self.assertEqual(request.url.params.get("loadOperator"), "true")
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": "nigel-low-1",
                                "operatorId": "nigel",
                                "utcDate": "2026-12-05T08:15:00Z",
                                "plannedQuantity": 1000,
                                "quantity": 917,
                            }
                        ],
                        "totalCount": 1,
                    },
                )
            if request.url.path.endswith("/Loads/nigel-low-1"):
                detail_calls.append(str(request.url))
                return httpx.Response(
                    200,
                    json={
                        "id": "nigel-low-1",
                        "operatorId": "nigel",
                        "utcDate": "2026-12-05T08:15:00Z",
                        "feedPlan": {"name": "ALH High milkers"},
                        "plannedQuantity": 1000,
                        "quantity": 917,
                        "loadIngredients": [
                            {
                                "ingredientName": "Grass Silage",
                                "plannedQuantity": 600,
                                "quantity": 540,
                            },
                            {
                                "ingredientName": "Blend",
                                "plannedQuantity": 400,
                                "quantity": 400,
                            },
                        ],
                    },
                )
            return httpx.Response(404)

        db = SessionLocal()
        try:
            save_refresh_token(db, "stored-token")
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                loads = fetch_operator_load_rows(
                    db,
                    period_start=dt.date(2026, 12, 1),
                    period_end=dt.date(2026, 12, 31),
                    client=client,
                )
            self.assertEqual(len(loads), 1)
            self.assertEqual(loads[0]["operator_name"], "Nigel")
            self.assertEqual(loads[0]["feed_plan_name"], "ALH High milkers")
            self.assertEqual(
                [row["ingredient_name"] for row in loads[0]["ingredients"]],
                ["Grass Silage", "Blend"],
            )
            self.assertEqual(loads[0]["ingredients"][1]["accuracy_percent"], 100)
            self.assertEqual(len(detail_calls), 1)
        finally:
            db.close()

    def test_scheduled_run_refreshes_rate_and_usage_only_on_the_second(self):
        db = SessionLocal()
        try:
            with (
                patch(
                    "services.feed_import.import_feed_rate",
                    return_value={"rows_imported": 3, "ration_names": ["Milkers"]},
                ) as rate,
                patch(
                    "services.feed_import.import_feed_usage",
                    return_value={"rows_imported": 4, "month": "2026-08"},
                ) as usage,
                patch(
                    "services.feed_import.import_feed_dmi",
                    return_value={"rows_imported": 5, "month": "2026-09"},
                ) as dmi,
                patch(
                    "services.feed_import.import_operator_accuracy",
                    return_value={"operators": 2, "month": "2026-09"},
                ) as operators,
            ):
                skipped = run_scheduled_import(db, today=dt.date(2026, 9, 1))
                due = run_scheduled_import(db, today=dt.date(2026, 9, 2))
            self.assertEqual(rate.call_count, 2)
            usage.assert_called_once()
            daily_months = [
                dt.date(2026, 9, 1),
                dt.date(2026, 9, 1),
                dt.date(2026, 8, 1),
            ]
            self.assertEqual(
                [call.kwargs["month"] for call in dmi.call_args_list],
                daily_months,
            )
            self.assertEqual(
                [call.kwargs["month"] for call in operators.call_args_list],
                daily_months,
            )
            self.assertIsNone(skipped["usage"])
            self.assertEqual(len(skipped["dmi"]), 1)
            self.assertEqual(len(skipped["operators"]), 1)
            self.assertFalse(skipped["failed"])
            self.assertEqual(due["usage"]["month"], "2026-08")
            self.assertEqual(len(due["dmi"]), 2)
            self.assertEqual(len(due["operators"]), 2)
            self.assertFalse(due["failed"])
            self.assertIsNone(
                import_previous_month_usage_if_due(db, today=dt.date(2026, 9, 1))
            )
        finally:
            db.close()

    def test_scheduled_run_keeps_going_when_dry_matter_intake_fails(self):
        db = SessionLocal()
        try:
            with (
                patch(
                    "services.feed_import.import_feed_rate",
                    return_value={"rows_imported": 1, "ration_names": ["Milkers"]},
                ),
                patch(
                    "services.feed_import.import_feed_usage",
                    return_value={"rows_imported": 1, "month": "2026-08"},
                ),
                patch(
                    "services.feed_import.import_feed_dmi",
                    side_effect=ValueError("no intake"),
                ),
                patch(
                    "services.feed_import.import_operator_accuracy",
                    return_value={"operators": 1, "month": "2026-09"},
                ) as operators,
            ):
                result = run_scheduled_import(db, today=dt.date(2026, 9, 2))
            self.assertEqual(operators.call_count, 2)
            self.assertEqual(result["dmi"], [])
            self.assertIn("no intake", result["dmi_error"])
            self.assertIsNone(result["feed_rate_error"])
            self.assertIsNone(result["operators_error"])
            self.assertTrue(result["failed"])
        finally:
            db.close()

    def test_button_import_runs_outside_the_web_process(self):
        proc = Mock()
        proc.wait.return_value = 0
        today = dt.date(2026, 12, 14)
        with (
            patch("services.feed_import.subprocess.Popen", return_value=proc) as popen,
            patch("services.feed_import.fetch_dmi_rows") as dmi,
            patch("services.feed_import.fetch_feed_rate_rows") as rate,
            patch("services.feed_import.fetch_usage_rows") as usage,
            patch("services.feed_import.fetch_operator_accuracy_rows") as operators,
        ):
            started = start_feed_dmi_import(today=today)
            again = start_feed_dmi_import(today=today)
            start_feed_rate_import()
            start_feed_usage_import(dt.date(2026, 11, 1))
            start_operator_accuracy_import(dt.date(2026, 12, 1))
        self.assertEqual(started["status"], "running")
        self.assertEqual(again["status"], "running")
        self.assertIn("December 2026", started["message"])
        commands = [call.args[0] for call in popen.call_args_list]
        self.assertEqual(len(commands), 4)
        dmi_command = commands[0]
        self.assertTrue(dmi_command[1].endswith("scripts/import_feed_data.py"))
        self.assertEqual(dmi_command[2:6], ["--job", "dmi", "--today", "2026-12-14"])
        self.assertEqual(commands[1][2:4], ["--job", "rate"])
        self.assertEqual(commands[2][2:6], ["--job", "usage", "--month", "2026-11"])
        self.assertEqual(commands[3][2:6], ["--job", "operators", "--month", "2026-12"])
        for command in commands:
            text = " ".join(command)
            self.assertNotIn(_SENTINEL_PASSWORD, text)
            self.assertNotIn("sentinel-user@example.com", text)
        self.assertTrue(popen.call_args_list[0].kwargs["start_new_session"])
        dmi.assert_not_called()
        rate.assert_not_called()
        usage.assert_not_called()
        operators.assert_not_called()

    def test_separate_import_process_stores_status_the_page_can_read(self):
        fetched = [
            {
                "farm_id": "thom-id",
                "farm_name": "Thomasson Farms",
                "pen_id": "high",
                "pen_name": "ALH High milkers",
                "intake_date": dt.date(2026, 12, 14),
                "dmi_kg_per_cow": 22,
            }
        ]
        with patch("services.feed_import.fetch_dmi_rows", return_value=fetched):
            result = run_requested_import("dmi", today=dt.date(2026, 12, 14))
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["rows_imported"], 1)
        self.assertEqual(get_dmi_import_status()["status"], "complete")
        self.assertNotIn(_SENTINEL_PASSWORD, result["message"])
        self.assertNotIn("sentinel-user@example.com", result["message"])


class FeedPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.keeper = create_user(
            email="feed-keeper@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_feed": True},
        )
        cls.other = create_user(
            email="feed-other@example.com",
            password="test-pass-123",
            permissions={"perm_home": True},
        )

    def setUp(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            db.query(FeedUsageRecord).delete()
            db.query(FeedDmiRecord).delete()
            db.query(FeedOperatorLoadIngredientRecord).delete()
            db.query(FeedOperatorLoadRecord).delete()
            db.query(FeedOperatorRecord).delete()
            db.query(FeedImportStatus).delete()
            clear_saved_feed_pages(db)
            imported = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
            db.add(
                FeedRateRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    ration_name="Milkers",
                    group_name="High group",
                    cow_count=120,
                    feed_percent=100,
                    total_fresh=5000,
                    total_dm=2000,
                    dm_kg_per_cow=16.67,
                    cost=1234.5,
                    scraped_date=dt.date(2026, 12, 14),
                    import_timestamp=imported,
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
                    import_timestamp=imported,
                )
            )
            db.commit()
        finally:
            db.close()

    def _login(self, client, email):
        response = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
        )
        self.assertEqual(response.status_code, 302)

    def test_feed_pages_show_the_snapshot_and_import_action(self):
        client = dashboard.app.test_client()
        self._login(client, self.keeper.email)
        rate = client.get("/feed/rate").get_data(as_text=True)
        self.assertIn("Milkers", rate)
        self.assertIn("High group", rate)
        self.assertIn("120", rate)
        self.assertIn("100.0", rate)
        self.assertIn("5,000", rate)
        self.assertIn("2,000", rate)
        self.assertIn("16.67", rate)
        self.assertIn("£1,234.50", rate)
        self.assertIn("Import from Feedlync", rate)
        self.assertIn("Thomasson Farms", rate)
        self.assertIn("table-layout: fixed", rate)
        self.assertIn('class="col-pen"', rate)
        self.assertIn('class="col-cost"', rate)
        self.assertNotIn(_SENTINEL_PASSWORD, rate)
        self.assertNotIn("sentinel-user@example.com", rate)

        rations = client.get("/feed/rations").get_data(as_text=True)
        self.assertIn("Table by Ration", rations)
        self.assertIn('href="/feed/rate"', rations)
        self.assertIn("Table by Day", rations)
        self.assertIn('href="/feed/rate-by-day"', rations)
        rations_nav = rations.split("<nav", 1)[1].split("</nav>", 1)[0]
        self.assertNotIn("Feed Rate", rations_nav)

        usage = client.get("/feed/usage?month=2026-11").get_data(as_text=True)
        self.assertIn("Rape Meal", usage)
        self.assertIn("522,593", usage)
        self.assertIn("470,000", usage)
        self.assertIn("£150,000.00", usage)
        self.assertIn("Import from Feedlync", usage)
        self.assertIn("feed-usage-table", usage)
        self.assertNotIn('name="farm"', usage)
        self.assertNotIn("All farms", usage)
        self.assertNotIn(_SENTINEL_PASSWORD, usage)
        nav = usage.split("<nav", 1)[1].split("</nav>", 1)[0]
        self.assertNotIn("Feed Rate", nav)
        feed_sub_hrefs = [
            href
            for href in re.findall(r'class="nav-sub-link[^"]*"\s+href="(/feed/[^"]+)"', nav)
        ]
        self.assertEqual(
            feed_sub_hrefs,
            [
                "/feed/cost-per-l",
                "/feed/dmi",
                "/feed/rations",
                "/feed/operators",
                "/feed/usage",
                "/feed/parameters",
            ],
        )
        self.assertNotIn('href="/feed/rate"', nav)

    def test_usage_page_filters_imported_rows_by_farm(self):
        db = SessionLocal()
        try:
            db.add(
                FeedUsageRecord(
                    farm_id="cwrt-id",
                    farm_name="Cwrt Malle",
                    period_start=dt.date(2026, 11, 1),
                    period_end=dt.date(2026, 11, 30),
                    ingredient_name="Grass Silage",
                    as_fed_kg=1000,
                    dm_kg=350,
                    cost=80,
                    import_timestamp=dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc),
                )
            )
            db.commit()
            report = feed_usage_report(db, month=dt.date(2026, 11, 1))
            filtered = feed_usage_report(
                db, month=dt.date(2026, 11, 1), farm="cwrt malle"
            )
            unknown = feed_usage_report(
                db, month=dt.date(2026, 11, 1), farm="Missing Farm"
            )
        finally:
            db.close()

        self.assertEqual(report["farms"], ["Cwrt Malle", "Thomasson Farms"])
        self.assertEqual(report["selected_farm"], "")
        self.assertTrue(report["show_farm"])
        self.assertEqual(report["totals"]["as_fed_kg"], 522593 + 1000)
        self.assertEqual(filtered["selected_farm"], "Cwrt Malle")
        self.assertFalse(filtered["show_farm"])
        self.assertEqual(filtered["farms"], ["Cwrt Malle", "Thomasson Farms"])
        self.assertEqual(
            [row["ingredient_name"] for row in filtered["ingredients"]],
            ["Grass Silage"],
        )
        self.assertEqual(filtered["totals"]["as_fed_kg"], 1000)
        self.assertEqual(filtered["totals"]["cost"], 80)
        self.assertEqual(unknown["selected_farm"], "")
        self.assertEqual(len(unknown["ingredients"]), 2)

        client = dashboard.app.test_client()
        self._login(client, self.keeper.email)
        page = client.get("/feed/usage?month=2026-11").get_data(as_text=True)
        self.assertIn(">All farms</option>", page)
        self.assertIn('name="farm"', page)
        self.assertIn("Cwrt Malle", page)
        self.assertIn("Grass Silage", page)
        self.assertIn("Rape Meal", page)
        self.assertIn("<th>Farm</th>", page)
        self.assertNotIn("checkbox", page)
        rate = client.get("/feed/rate").get_data(as_text=True)
        self.assertNotIn('name="farm"', rate)
        self.assertNotIn("feed-usage-table", rate)

        one = client.get("/feed/usage?month=2026-11&farm=Cwrt+Malle").get_data(as_text=True)
        self.assertIn('value="Cwrt Malle" selected', one)
        self.assertIn("Grass Silage", one)
        self.assertIn("1,000", one)
        self.assertIn("£80.00", one)
        self.assertNotIn("Rape Meal", one)
        self.assertNotIn("<th>Farm</th>", one)
        self.assertNotIn("checkbox", one)

    def test_import_action_starts_without_calling_feedlync_in_the_request(self):
        client = dashboard.app.test_client()
        self._login(client, self.keeper.email)
        with patch("services.feed_routes.start_feed_rate_import", return_value={"status": "running"}) as started:
            response = client.post("/feed/rate/import")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/feed/rate", response.headers["Location"])
        started.assert_called_once()
        with patch("services.feed_routes.start_feed_usage_import", return_value={"status": "running"}) as usage:
            response = client.post(
                "/feed/usage/import",
                data={"month": "2026-11", "farm": "Cwrt Malle"},
            )
        self.assertEqual(response.status_code, 302)
        usage.assert_called_once()
        self.assertEqual(usage.call_args.args[0], dt.date(2026, 11, 1))
        location = response.headers["Location"].replace("+", " ").replace("%20", " ")
        self.assertIn("month=2026-11", location)
        self.assertIn("farm=Cwrt Malle", location)
        with patch("services.feed_routes.start_feed_dmi_import", return_value={"status": "running"}) as dmi:
            response = client.post("/feed/dmi/import", data={"group": "milkers", "farm": "ALH"})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/feed/dmi", response.headers["Location"])
        self.assertIn("group=milkers", response.headers["Location"])
        self.assertIn("farm=ALH", response.headers["Location"])
        self.assertNotIn("month=", response.headers["Location"])
        dmi.assert_called_once()
        self.assertEqual(dmi.call_args.args, ())

    def test_opening_a_page_does_not_call_feedlync_or_start_the_import(self):
        client = dashboard.app.test_client()
        self._login(client, self.keeper.email)
        pages = (
            "/",
            "/feed/rate",
            "/feed/rations",
            "/feed/parameters",
            "/feed/usage",
            "/feed/operators",
            "/feed/dmi",
            "/milk-quality/collections?farm=ALH",
        )
        with (
            patch("services.feed_import.fetch_feed_rate_rows") as rate,
            patch("services.feed_import.fetch_usage_rows") as usage,
            patch("services.feed_import.fetch_dmi_rows") as dmi,
            patch("services.feed_import.fetch_operator_accuracy_rows") as operators,
            patch("services.feed_import.subprocess.Popen") as spawned,
            patch("services.feed_routes.start_feed_rate_import") as start_rate,
            patch("services.feed_routes.start_feed_usage_import") as start_usage,
            patch("services.feed_routes.start_feed_dmi_import") as start_dmi,
            patch("services.feed_routes.start_operator_accuracy_import") as start_ops,
        ):
            for path in pages:
                response = client.get(path)
                self.assertIn(response.status_code, (200, 302), path)
        for called in (
            rate,
            usage,
            dmi,
            operators,
            spawned,
            start_rate,
            start_usage,
            start_dmi,
            start_ops,
        ):
            called.assert_not_called()

    def test_feedlync_cron_runs_at_4am_utc(self):
        text = (_ROOT / "render.yaml").read_text(encoding="utf-8")
        block = text.split("name: fetch-feedlync-feed", 1)[1].split("envVars:", 1)[0]
        self.assertIn('schedule: "0 4 * * *"', block)
        self.assertNotIn("15 6 * * *", block)
        web = text.split("name: dairy-dashboard", 1)[1].split("healthCheckPath:", 1)[0]
        self.assertIn(
            "startCommand: gunicorn app:app --bind 0.0.0.0:$PORT --timeout 180 --workers 1 --worker-class gthread --threads 4 --max-requests 200 --max-requests-jitter 40",
            web,
        )

    def test_feed_pages_require_the_feed_permission(self):
        client = dashboard.app.test_client()
        self._login(client, self.other.email)
        self.assertEqual(client.get("/feed/rate").status_code, 302)
        self.assertEqual(client.get("/feed/rations").status_code, 302)
        self.assertEqual(client.get("/feed/usage").status_code, 302)
        self.assertEqual(client.get("/feed/operators").status_code, 302)
        self.assertEqual(client.get("/feed/dmi").status_code, 302)
        self.assertEqual(client.post("/feed/rate/import").status_code, 302)
        self.assertEqual(client.post("/feed/rations/refresh").status_code, 302)
        self.assertEqual(client.post("/feed/operators/import").status_code, 302)
        self.assertEqual(client.post("/feed/dmi/import").status_code, 302)
        anon = dashboard.app.test_client()
        self.assertEqual(anon.get("/feed/rate").status_code, 302)
        self.assertIn("/login", anon.get("/feed/usage").headers["Location"])
        self.assertIn("/login", anon.get("/feed/operators").headers["Location"])

    def test_operators_page_shows_each_operators_load_accuracy(self):
        imported = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
        db = SessionLocal()
        try:
            db.add_all(
                [
                    FeedOperatorRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        period_start=dt.date(2026, 12, 1),
                        period_end=dt.date(2026, 12, 31),
                        operator_id="alex",
                        operator_name="Alex Stone",
                        accuracy_date=dt.date(2026, 12, 10),
                        error_percent=20,
                        accuracy_percent=80,
                        load_count=4,
                        import_timestamp=imported,
                    ),
                    FeedOperatorRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        period_start=dt.date(2026, 12, 1),
                        period_end=dt.date(2026, 12, 31),
                        operator_id="quiet",
                        operator_name="Quiet Lane",
                        accuracy_date=None,
                        error_percent=None,
                        accuracy_percent=None,
                        import_timestamp=imported,
                    ),
                    FeedOperatorRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        period_start=dt.date(2026, 12, 1),
                        period_end=dt.date(2026, 12, 31),
                        operator_id="relief",
                        operator_name="Relief Cover",
                        accuracy_date=dt.date(2026, 12, 5),
                        error_percent=12,
                        accuracy_percent=88,
                        load_count=1,
                        import_timestamp=imported,
                    ),
                    FeedOperatorRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        period_start=dt.date(2026, 12, 1),
                        period_end=dt.date(2026, 12, 31),
                        operator_id="zero",
                        operator_name="Zero Loads",
                        accuracy_date=dt.date(2026, 12, 8),
                        error_percent=1,
                        accuracy_percent=99,
                        load_count=0,
                        import_timestamp=imported,
                    ),
                    FeedOperatorRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        period_start=dt.date(2026, 12, 1),
                        period_end=dt.date(2026, 12, 31),
                        operator_id="pat",
                        operator_name="Pat Green",
                        accuracy_date=dt.date(2026, 12, 3),
                        error_percent=1.5,
                        accuracy_percent=98.5,
                        load_count=8,
                        import_timestamp=imported,
                    ),
                    FeedOperatorRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        period_start=dt.date(2026, 12, 1),
                        period_end=dt.date(2026, 12, 31),
                        operator_id="sam",
                        operator_name="Sam Jones",
                        accuracy_date=dt.date(2026, 12, 1),
                        error_percent=2,
                        accuracy_percent=98,
                        load_count=6,
                        import_timestamp=imported,
                    ),
                    FeedOperatorRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        period_start=dt.date(2026, 12, 1),
                        period_end=dt.date(2026, 12, 31),
                        operator_id="sam",
                        operator_name="Sam Jones",
                        accuracy_date=dt.date(2026, 12, 2),
                        error_percent=-4,
                        accuracy_percent=96,
                        load_count=6,
                        import_timestamp=imported,
                    ),
                ]
            )
            db.commit()
        finally:
            db.close()

        client = dashboard.app.test_client()
        self._login(client, self.keeper.email)
        page = client.get("/feed/operators?month=2026-12").get_data(as_text=True)
        self.assertIn("Load accuracy", page)
        self.assertIn("Feedlync mixes", page)
        self.assertIn("Thomasson Farms", page)
        self.assertIn("December 2026", page)
        self.assertIn("Import from Feedlync", page)
        self.assertIn('type="range"', page)
        self.assertIn('id="month-slider"', page)
        self.assertNotIn("<select", page)
        self.assertIn("Accuracy greater than 97.4 is green, greater than 94.9 is amber, and 94.9 or below is red.", page)
        self.assertNotIn("Under 10% error is green", page)
        for name in ("Alex Stone", "Relief Cover", "Sam Jones", "Pat Green"):
            self.assertIn(name, page)
        self.assertNotIn("Quiet Lane", page)
        self.assertNotIn("Zero Loads", page)
        self.assertIn('data-section="green"', page)
        self.assertIn('data-section="amber"', page)
        self.assertIn('data-section="red"', page)
        self.assertLess(page.index('data-section="green"'), page.index('data-section="amber"'))
        self.assertLess(page.index('data-section="amber"'), page.index('data-section="red"'))
        self.assertLess(page.index("Pat Green"), page.index("Sam Jones"))
        self.assertLess(page.index("Sam Jones"), page.index("Relief Cover"))
        self.assertLess(page.index("Relief Cover"), page.index("Alex Stone"))
        self.assertIn('data-tone="red"', page)
        self.assertNotIn('data-tone="unknown"', page)
        self.assertIn('data-tone="amber"', page)
        self.assertIn('data-tone="green"', page)
        self.assertNotIn('data-tone="orange"', page)
        self.assertIn("80.0%", page)
        self.assertIn("88.0%", page)
        self.assertIn("97.0%", page)
        self.assertIn("98.5%", page)
        self.assertIn("4 loads", page)
        self.assertIn("1 load", page)
        self.assertIn("6 loads", page)
        self.assertIn("8 loads", page)
        self.assertNotIn("3.0%", page)
        self.assertNotIn("12.0%", page)
        self.assertNotIn("20.0%", page)
        self.assertNotIn("96.0%", page)
        self.assertNotIn("No loads", page)
        self.assertNotIn("2 Dec", page)
        self.assertNotIn("Load error", page)
        self.assertNotIn(_SENTINEL_PASSWORD, page)
        self.assertNotIn("sentinel-user@example.com", page)
        self.assertNotIn("Hidden Hand", page)

        with patch(
            "services.feed_routes.start_operator_accuracy_import",
            return_value={"status": "running"},
        ) as started:
            response = client.post("/feed/operators/import", data={"month": "2026-12"})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/feed/operators", response.headers["Location"])
        self.assertIn("month=2026-12", response.headers["Location"])
        started.assert_called_once()
        self.assertEqual(started.call_args.args[0], dt.date(2026, 12, 1))

        empty = client.get("/feed/operators?month=2026-10").get_data(as_text=True)
        self.assertIn("No operator load accuracy imported for October 2026.", empty)
        self.assertIn('type="range"', empty)
        self.assertNotIn("Alex Stone", empty)

    def test_operator_accuracy_tone_uses_the_new_thresholds(self):
        self.assertEqual(accuracy_tone(97.5), "green")
        self.assertEqual(accuracy_tone(97.4), "amber")
        self.assertEqual(accuracy_tone(95.0), "amber")
        self.assertEqual(accuracy_tone(94.9), "red")
        self.assertEqual(accuracy_tone(None), "unknown")

    def test_clicking_an_operator_shows_dated_loads_below_95_and_ingredients(self):
        imported = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
        db = SessionLocal()
        try:
            db.add(
                FeedOperatorRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    period_start=dt.date(2026, 12, 1),
                    period_end=dt.date(2026, 12, 31),
                    operator_id="chris",
                    operator_name="Chris W",
                    accuracy_date=dt.date(2026, 12, 12),
                    error_percent=10.1,
                    accuracy_percent=89.9,
                    load_count=3,
                    import_timestamp=imported,
                )
            )
            db.add_all(
                [
                    FeedOperatorLoadRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        period_start=dt.date(2026, 12, 1),
                        period_end=dt.date(2026, 12, 31),
                        operator_id="chris",
                        operator_name="Chris W",
                        load_id="low-1",
                        load_date=dt.date(2026, 12, 12),
                        load_started_at=dt.datetime(2026, 12, 12, 8, 15, tzinfo=dt.timezone.utc),
                        feed_plan_name="ALH High milkers",
                        planned_kg=1000,
                        loaded_kg=940,
                        error_percent=-6,
                        accuracy_percent=94,
                        import_timestamp=imported,
                    ),
                    FeedOperatorLoadRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        period_start=dt.date(2026, 12, 1),
                        period_end=dt.date(2026, 12, 31),
                        operator_id="chris",
                        operator_name="Chris W",
                        load_id="ok-1",
                        load_date=dt.date(2026, 12, 13),
                        load_started_at=dt.datetime(2026, 12, 13, 9, 0, tzinfo=dt.timezone.utc),
                        feed_plan_name="ALH High milkers",
                        planned_kg=1000,
                        loaded_kg=980,
                        error_percent=-2,
                        accuracy_percent=98,
                        import_timestamp=imported,
                    ),
                    FeedOperatorLoadIngredientRecord(
                        farm_id="thom-id",
                        period_start=dt.date(2026, 12, 1),
                        load_id="low-1",
                        ingredient_name="Grass Silage",
                        planned_kg=600,
                        loaded_kg=540,
                        accuracy_percent=90,
                        sort_order=0,
                        import_timestamp=imported,
                    ),
                    FeedOperatorLoadIngredientRecord(
                        farm_id="thom-id",
                        period_start=dt.date(2026, 12, 1),
                        load_id="low-1",
                        ingredient_name="Blend",
                        planned_kg=400,
                        loaded_kg=400,
                        accuracy_percent=100,
                        sort_order=1,
                        import_timestamp=imported,
                    ),
                ]
            )
            db.commit()
        finally:
            db.close()

        client = dashboard.app.test_client()
        self._login(client, self.keeper.email)
        overview = client.get("/feed/operators?month=2026-12").get_data(as_text=True)
        self.assertIn('data-section="red"', overview)
        self.assertIn("Chris W", overview)
        self.assertIn("Import from Feedlync", overview)
        self.assertIn('id="month-slider"', overview)
        self.assertIn("operator=chris", overview)
        self.assertNotIn("loads below 95%", overview)

        loads_page = client.get(
            "/feed/operators?month=2026-12&operator=chris"
        ).get_data(as_text=True)
        self.assertIn("Chris W · loads below 95%", loads_page)
        self.assertIn("12 Dec 2026", loads_page)
        self.assertIn("ALH High milkers", loads_page)
        self.assertIn("94.0%", loads_page)
        self.assertIn("load=low-1", loads_page)
        self.assertIn("#operator-loads", loads_page)
        self.assertNotIn("13 Dec 2026", loads_page)
        self.assertNotIn("load=ok-1", loads_page)
        self.assertIn('data-section="red"', loads_page)

        detail = client.get(
            "/feed/operators?month=2026-12&operator=chris&load=low-1"
        ).get_data(as_text=True)
        self.assertIn("12 Dec 2026 · ingredients", detail)
        self.assertIn("Grass Silage", detail)
        self.assertIn("Blend", detail)
        self.assertIn("540.0", detail)
        self.assertIn("90.0%", detail)
        self.assertIn("100.0%", detail)
        self.assertIn("#operator-loads", detail)
        self.assertIn('id="operator-loads"', detail)

    def test_clicking_nigel_uses_the_tile_name_when_loads_were_stored_unnamed(self):
        imported = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
        db = SessionLocal()
        try:
            db.add(
                FeedOperatorRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    period_start=dt.date(2026, 12, 1),
                    period_end=dt.date(2026, 12, 31),
                    operator_id="nigel",
                    operator_name="Nigel",
                    accuracy_date=dt.date(2026, 12, 5),
                    error_percent=5.4,
                    accuracy_percent=94.6,
                    load_count=21,
                    import_timestamp=imported,
                )
            )
            db.add(
                FeedOperatorLoadRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    period_start=dt.date(2026, 12, 1),
                    period_end=dt.date(2026, 12, 31),
                    operator_id="nigel",
                    operator_name="Unnamed operator",
                    load_id="nigel-low-1",
                    load_date=dt.date(2026, 12, 5),
                    load_started_at=dt.datetime(2026, 12, 5, 8, 15, tzinfo=dt.timezone.utc),
                    feed_plan_name="ALH High milkers",
                    planned_kg=1000,
                    loaded_kg=917,
                    error_percent=-8.3,
                    accuracy_percent=91.7,
                    import_timestamp=imported,
                )
            )
            db.add_all(
                [
                    FeedOperatorLoadIngredientRecord(
                        farm_id="thom-id",
                        period_start=dt.date(2026, 12, 1),
                        load_id="nigel-low-1",
                        ingredient_name="Grass Silage",
                        planned_kg=600,
                        loaded_kg=540,
                        accuracy_percent=90,
                        sort_order=0,
                        import_timestamp=imported,
                    ),
                    FeedOperatorLoadIngredientRecord(
                        farm_id="thom-id",
                        period_start=dt.date(2026, 12, 1),
                        load_id="nigel-low-1",
                        ingredient_name="Blend",
                        planned_kg=400,
                        loaded_kg=400,
                        accuracy_percent=100,
                        sort_order=1,
                        import_timestamp=imported,
                    ),
                ]
            )
            db.commit()
        finally:
            db.close()

        client = dashboard.app.test_client()
        self._login(client, self.keeper.email)
        loads_page = client.get(
            "/feed/operators?month=2026-12&operator=nigel"
        ).get_data(as_text=True)
        self.assertIn("Nigel · loads below 95%", loads_page)
        self.assertNotIn("Unnamed operator · loads below 95%", loads_page)
        self.assertIn("5 Dec 2026", loads_page)
        self.assertIn("ALH High milkers", loads_page)
        self.assertIn("91.7%", loads_page)

        detail = client.get(
            "/feed/operators?month=2026-12&operator=nigel&load=nigel-low-1"
        ).get_data(as_text=True)
        self.assertIn("Nigel", detail)
        self.assertNotIn("Unnamed operator", detail)
        self.assertIn("Grass Silage", detail)
        self.assertIn("Blend", detail)
        self.assertIn("100.0%", detail)
        self.assertIn('id="operator-loads"', detail)

    def test_refresh_from_feedlync_reuses_the_feed_rate_import(self):
        client = dashboard.app.test_client()
        self._login(client, self.keeper.email)
        with patch("services.feed_routes.start_feed_rate_import", return_value={"status": "running"}) as started:
            response = client.post(
                "/feed/rations/refresh",
                data={"group": "milkers", "farm": "ALH"},
            )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/feed/rations", response.headers["Location"])
        self.assertIn("group=milkers", response.headers["Location"])
        self.assertIn("farm=ALH", response.headers["Location"])
        started.assert_called_once()

    def _add_ration(
        self,
        db,
        *,
        ration_name,
        pen_name,
        feed_percent,
        cows=10,
        farm_id="thom-id",
        farm_name="Thomasson Farms",
    ):
        db.add(
            FeedRateRecord(
                farm_id=farm_id,
                farm_name=farm_name,
                ration_name=ration_name,
                group_name=pen_name,
                cow_count=cows,
                feed_percent=feed_percent,
                total_fresh=1000,
                total_dm=400,
                dm_kg_per_cow=12.5,
                cost=80,
                scraped_date=dt.date(2026, 12, 14),
                import_timestamp=dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc),
            )
        )

    def test_ration_gauges_group_imported_pens_and_open_on_click(self):
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            self._add_ration(db, ration_name="Milkers", pen_name="ALH High group", feed_percent=97.5, cows=100)
            self._add_ration(db, ration_name="Milkers", pen_name="ALH Low group", feed_percent=100.0, cows=80)
            self._add_ration(
                db,
                ration_name="Milkers",
                pen_name="ALH Brand new cubicle shed",
                feed_percent=100.0,
                cows=20,
            )
            self._add_ration(db, ration_name="Hospital", pen_name="ALH Far Dome", feed_percent=100.0, cows=18)
            self._add_ration(db, ration_name="Dry cows", pen_name="ALH Close-up", feed_percent=100.0, cows=30)
            self._add_ration(db, ration_name="Dry cows", pen_name="ALH Far off", feed_percent=102.7, cows=40)
            self._add_ration(db, ration_name="Bulling Heifer", pen_name="ALH Bulling shed", feed_percent=97.5, cows=15)
            self._add_ration(
                db,
                ration_name="Heifers",
                pen_name="ALH Pregnant heifer shed",
                feed_percent=100.0,
                cows=12,
            )
            self._add_ration(db, ration_name="Youngstock", pen_name="ALH Calf shed", feed_percent=12.3, cows=25)
            self._add_ration(db, ration_name="Hospital", pen_name="ALH Sick pen", feed_percent=100.0, cows=4)
            db.commit()
        finally:
            db.close()

        client = dashboard.app.test_client()
        self._login(client, self.keeper.email)
        page = client.get("/feed/rations").get_data(as_text=True)
        for heading in (
            "MILKERS",
            "DRY COWS",
            "CLOSE UP",
            "FAR OFF",
            "IN CALF HEIFERS",
            "BULLING HEIFER",
            "YOUNGSTOCK",
            "OTHER",
        ):
            self.assertIn(heading, page)
        self.assertNotIn("PREGNANT HEIFER", page)
        group_order = [
            "milkers",
            "dry-cows",
            "close-up",
            "far-off",
            "in-calf-heifers",
            "bulling-heifer",
            "youngstock",
            "other",
        ]
        positions = [page.index(f'data-group="{group_id}"') for group_id in group_order]
        self.assertEqual(positions, sorted(positions))
        herd = page.split('class="ration-groups ration-herd"', 1)[1].split('class="ration-farm"', 1)[0]
        self.assertNotIn("Show pens", herd)
        self.assertNotIn("Hide pens", herd)
        self.assertNotIn("ration-group-action", herd)
        self.assertIn("98.8", herd)
        self.assertIn("3 pens", herd)
        self.assertIn("200 cows", herd)
        self.assertIn('class="btn ration-group-action"', page)
        self.assertIn("Show pens", page)
        self.assertIn(">ALH</h2>", page)
        self.assertIn("Feed %&#39;s", page)
        self.assertIn('class="page-title">Feed %&#39;s</h1>', page)
        self.assertNotIn("Feed Rations", page)
        self.assertIn("Refresh from Feedlync", page)
        self.assertIn("Latest import", page)
        self.assertIn("Thomasson Farms", page)
        self.assertIn("Target 100", page)
        self.assertIn('data-group="youngstock"', page)
        self.assertIn('data-tone="red"', page)
        self.assertIn("12.3", page)
        self.assertIn('data-group="far-off"', page)
        self.assertIn('data-tone="orange"', page)
        self.assertIn("102.7", page)
        self.assertIn("97.5", page)
        self.assertNotIn("Cwrt", page)
        self.assertNotIn("High group", page)
        self.assertNotIn("Calf shed", page)
        self.assertNotIn("Brand new cubicle shed", page)
        self.assertNotIn("Sick pen", page)

        group_only = client.get("/feed/rations?group=milkers").get_data(as_text=True)
        self.assertNotIn('data-pen=', group_only)
        self.assertNotIn("Hide pens", group_only)

        milkers = client.get("/feed/rations?farm=ALH&group=milkers").get_data(as_text=True)
        self.assertIn("MILKERS pens", milkers)
        self.assertIn('class="ration-line"', milkers)
        self.assertIn("Hide pens", milkers)
        self.assertIn('class="btn ration-group-action"', milkers)
        self.assertIn("High group", milkers)
        self.assertIn("Low group", milkers)
        self.assertIn("Brand new cubicle shed", milkers)
        self.assertIn("97.5", milkers)
        self.assertNotIn("Calf shed", milkers)
        self.assertNotIn("Sick pen", milkers)
        self.assertNotIn("Cwrt", milkers)

        youngstock = client.get("/feed/rations?farm=ALH&group=youngstock").get_data(as_text=True)
        self.assertIn("Calf shed", youngstock)
        self.assertIn('data-pen="ALH Calf shed"', youngstock)
        self.assertIn('data-tone="red"', youngstock)
        self.assertIn("12.3", youngstock)

        close_up = client.get("/feed/rations?farm=ALH&group=close-up").get_data(as_text=True)
        self.assertIn('data-pen="ALH Close-up"', close_up)
        self.assertIn("100.0", close_up)

        pregnant = client.get("/feed/rations?farm=ALH&group=in-calf-heifers").get_data(as_text=True)
        self.assertIn("Pregnant heifer shed", pregnant)
        self.assertIn("IN CALF HEIFERS pens", pregnant)

        other = client.get("/feed/rations?farm=ALH&group=other").get_data(as_text=True)
        self.assertIn("Sick pen", other)
        self.assertIn("Hospital", other)

    def test_opening_a_farm_card_lists_only_that_farms_pens(self):
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            self._add_ration(
                db,
                ration_name="Milkers",
                pen_name="ALH High group",
                feed_percent=97.5,
                cows=100,
                farm_name="ALH Farm",
            )
            self._add_ration(
                db,
                ration_name="Milkers",
                pen_name="BNK Low group",
                feed_percent=50.0,
                cows=10,
                farm_id="thom-id",
                farm_name="ALH Farm",
            )
            db.commit()
        finally:
            db.close()

        client = dashboard.app.test_client()
        self._login(client, self.keeper.email)
        page = client.get("/feed/rations").get_data(as_text=True)
        self.assertLess(page.index(">ALH</h2>"), page.index(">BNK</h2>"))
        self.assertNotIn('data-pen=', page)
        alh = page.split('data-farm="ALH"', 1)[1].split('data-farm="BNK"', 1)[0]
        bnk = page.split('data-farm="BNK"', 1)[1]
        self.assertIn("97.5", alh)
        self.assertIn("1 pen", alh)
        self.assertIn("100 cows", alh)
        self.assertIn('class="btn ration-group-action"', alh)
        self.assertIn("Show pens", alh)
        self.assertIn("50.0", bnk)
        self.assertIn("10 cows", bnk)
        herd = page.split('data-scope="herd"', 1)[1].split('class="ration-farm"', 1)[0]
        self.assertIn("93.2", herd)
        self.assertIn("2 pens", herd)
        self.assertIn("110 cows", herd)
        self.assertNotIn("Show pens", herd)
        self.assertNotIn(">ALH Farm</h2>", page)

        opened = client.get("/feed/rations?farm=BNK&group=milkers").get_data(as_text=True)
        self.assertIn('data-pen="BNK Low group"', opened)
        self.assertIn('data-farm="BNK"', opened)
        self.assertNotIn('data-pen="ALH High group"', opened)
        self.assertIn("Hide pens", opened.split('data-farm="BNK"', 1)[1])
        self.assertIn('id="farm-BNK"', opened)
        self.assertIn("/feed/rations?farm=ALH&amp;group=milkers#farm-ALH", page)
        self.assertNotIn("#pens", page)
        self.assertIn("/feed/rations#farm-BNK", opened)
        self.assertNotIn("#pens", opened)


class FeedRationGroupingTests(unittest.TestCase):
    def setUp(self):
        init_db()
        db = SessionLocal()
        try:
            clear_saved_feed_pages(db)
            db.commit()
        finally:
            db.close()

    def test_headings_come_from_the_ration_or_pen_name(self):
        self.assertEqual(classify_ration("Milkers", "High group"), "milkers")
        self.assertEqual(classify_ration("Dry cows", "Close-up"), "close-up")
        self.assertEqual(classify_ration("Dry cows", "Far off"), "far-off")
        self.assertEqual(classify_ration("Bulling Heifer", "Pen 4"), "bulling-heifer")
        self.assertEqual(classify_ration("Heifers", "Pregnant heifer shed"), "in-calf-heifers")
        self.assertEqual(classify_ration("In calf heifers", "Pen 8"), "in-calf-heifers")
        self.assertEqual(classify_ration("Youngstock", "Calf shed"), "youngstock")
        self.assertEqual(classify_ration("Hospital", "Sick pen"), "other")

    def test_gauge_colours_match_the_target(self):
        self.assertEqual(gauge_tone(12.3), "red")
        self.assertEqual(gauge_tone(97.5), "green")
        self.assertEqual(gauge_tone(100.0), "green")
        self.assertEqual(gauge_tone(102.7), "orange")

    def test_group_percent_is_weighted_by_cows(self):
        rows = [
            SimpleNamespace(feed_percent=97.5, cow_count=100),
            SimpleNamespace(feed_percent=100.0, cow_count=80),
        ]
        self.assertAlmostEqual(combined_feed_percent(rows), (97.5 * 100 + 100 * 80) / 180)

    def test_report_keeps_each_imported_pen_under_its_heading(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            db.add(
                FeedRateRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    ration_name="Milkers",
                    group_name="ALH High group",
                    cow_count=50,
                    feed_percent=97.5,
                    scraped_date=dt.date(2026, 12, 14),
                    import_timestamp=dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc),
                )
            )
            db.commit()
            report = feed_rations_report(db, selected_group="milkers", selected_farm="ALH")
            cleared = feed_rations_report(db, selected_group="not-a-group", selected_farm="ALH")
            herd_only = feed_rations_report(db, selected_group="milkers")
        finally:
            db.close()
        self.assertEqual(report["farm_label"], "Thomasson Farms")
        self.assertEqual(report["selected_group"], "milkers")
        self.assertEqual(report["selected_farm"], "ALH")
        self.assertEqual(report["groups"][0]["label"], "MILKERS")
        self.assertEqual(report["groups"][0]["pens"][0]["name"], "ALH High group")
        self.assertEqual(report["groups"][0]["pens"][0]["tone"], "green")
        self.assertEqual(report["farms"][0]["name"], "ALH")
        self.assertEqual(report["farms"][0]["groups"][0]["pens"][0]["name"], "ALH High group")
        self.assertIsNone(cleared["selected_group"])
        self.assertIsNone(cleared["selected_farm"])
        self.assertIsNone(herd_only["selected_group"])
        self.assertIsNone(herd_only["selected_farm"])

    def test_each_farm_gauge_uses_only_that_farms_pens(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            db.add(
                FeedRateRecord(
                    farm_id="thom-id",
                    farm_name="ALH Farm",
                    ration_name="Milkers",
                    group_name="ALH High group",
                    cow_count=100,
                    feed_percent=97.5,
                    scraped_date=dt.date(2026, 12, 14),
                    import_timestamp=dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc),
                )
            )
            db.add(
                FeedRateRecord(
                    farm_id="thom-id",
                    farm_name="ALH Farm",
                    ration_name="Milkers",
                    group_name="BNK Low group",
                    cow_count=10,
                    feed_percent=50.0,
                    scraped_date=dt.date(2026, 12, 14),
                    import_timestamp=dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc),
                )
            )
            db.add(
                FeedRateRecord(
                    farm_id="thom-id",
                    farm_name="ALH Farm",
                    ration_name="Youngstock",
                    group_name="ALH Calf shed",
                    cow_count=25,
                    feed_percent=12.3,
                    scraped_date=dt.date(2026, 12, 14),
                    import_timestamp=dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc),
                )
            )
            db.commit()
            report = feed_rations_report(db, selected_group="milkers", selected_farm="BNK")
        finally:
            db.close()

        self.assertAlmostEqual(report["groups"][0]["feed_percent"], (97.5 * 100 + 50.0 * 10) / 110)
        self.assertEqual(report["groups"][0]["pen_count"], 2)
        self.assertEqual(report["groups"][0]["cow_count"], 110)
        self.assertEqual([farm["name"] for farm in report["farms"]], ["ALH", "BNK"])
        alh, bnk = report["farms"]
        self.assertEqual([group["id"] for group in bnk["groups"]], ["milkers"])
        self.assertEqual(bnk["groups"][0]["pens"][0]["name"], "BNK Low group")
        self.assertEqual(bnk["groups"][0]["pen_count"], 1)
        self.assertEqual(bnk["groups"][0]["cow_count"], 10)
        self.assertAlmostEqual(bnk["groups"][0]["feed_percent"], 50.0)
        self.assertEqual([group["id"] for group in alh["groups"]], ["milkers", "youngstock"])
        self.assertEqual(alh["groups"][0]["pens"][0]["name"], "ALH High group")
        self.assertEqual(alh["groups"][0]["cow_count"], 100)
        self.assertNotEqual(alh["groups"][0]["cow_count"], report["groups"][0]["cow_count"])
        self.assertEqual(report["selected_farm"], "BNK")
        self.assertEqual(report["selected_group"], "milkers")

    def test_pen_name_picks_the_farm_and_the_header_does_not(self):
        self.assertEqual(farm_code_from_pen("Bank Heifers"), "BNK")
        self.assertEqual(farm_code_from_pen("CO FRESH"), "COF")
        self.assertEqual(farm_code_from_pen("CO Heifers"), "COF")
        self.assertEqual(farm_code_from_pen("co-fresh"), "COF")
        self.assertEqual(farm_code_from_pen("Parkes Fresh right"), "PRK")
        self.assertEqual(farm_code_from_pen("Parkes Highs"), "PRK")
        self.assertEqual(farm_code_from_pen("SFR Sand pen"), "SFR")
        self.assertEqual(farm_code_from_pen("ALH Low milkers"), "ALH")
        self.assertEqual(farm_code_from_pen("BNK shed"), "BNK")
        self.assertIsNone(farm_code_from_pen("High group"))
        self.assertIsNone(farm_code_from_pen("Close-up"))
        self.assertIsNone(farm_code_from_pen("Cows"))
        self.assertIsNone(farm_code_from_pen("Cubicle shed"))
        self.assertIsNone(farm_code_from_pen("Park"))

        init_db()
        db = SessionLocal()
        pens = (
            ("ALH Low milkers", "Milkers", 10, 80.0),
            ("Bank Heifers", "Heifers", 4, 100.0),
            ("CO FRESH", "Milkers", 3, 100.0),
            ("CO Heifers", "Heifers", 2, 100.0),
            ("Parkes Fresh right", "Milkers", 5, 100.0),
            ("Parkes Highs", "Milkers", 6, 102.0),
            ("SFR Sand pen", "Milkers", 7, 99.0),
            ("Plain group", "Milkers", 1000, 50.0),
        )
        try:
            db.query(FeedRateRecord).delete()
            for pen_name, ration_name, cows, percent in pens:
                db.add(
                    FeedRateRecord(
                        farm_id="alh-header",
                        farm_name="ALH Farm",
                        ration_name=ration_name,
                        group_name=pen_name,
                        cow_count=cows,
                        feed_percent=percent,
                        scraped_date=dt.date(2026, 12, 14),
                        import_timestamp=dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc),
                    )
                )
            db.commit()
            report = feed_rations_report(db)
        finally:
            db.close()

        self.assertEqual([farm["id"] for farm in report["farms"]], ["ALH", "BNK", "SFR", "PRK", "COF"])
        by_farm = {farm["id"]: farm for farm in report["farms"]}
        alh_milkers = by_farm["ALH"]["groups"][0]
        self.assertEqual(alh_milkers["pens"][0]["name"], "ALH Low milkers")
        self.assertEqual(alh_milkers["pen_count"], 1)
        self.assertEqual(alh_milkers["cow_count"], 10)
        self.assertEqual(by_farm["BNK"]["groups"][0]["pens"][0]["name"], "Bank Heifers")
        self.assertEqual(
            [pen["name"] for pen in by_farm["COF"]["groups"][0]["pens"]],
            ["CO FRESH"],
        )
        self.assertEqual(by_farm["COF"]["groups"][1]["pens"][0]["name"], "CO Heifers")
        self.assertEqual(
            [pen["name"] for pen in by_farm["PRK"]["groups"][0]["pens"]],
            ["Parkes Fresh right", "Parkes Highs"],
        )
        self.assertEqual(by_farm["SFR"]["groups"][0]["pens"][0]["name"], "SFR Sand pen")
        herd_milkers = next(group for group in report["groups"] if group["id"] == "milkers")
        self.assertEqual(herd_milkers["cow_count"], 10 + 3 + 5 + 6 + 7 + 1000)
        self.assertIn("Plain group", [pen["name"] for pen in herd_milkers["pens"]])
        self.assertNotIn("Plain group", [pen["name"] for pen in alh_milkers["pens"]])

    def test_other_pens_split_into_dry_cows_and_premixes(self):
        self.assertEqual(classify_ration("Hospital", "Far Dome"), "dry-cows")
        self.assertEqual(classify_ration("Hospital", "Close Drys"), "dry-cows")
        self.assertEqual(classify_ration("Hospital", "ALH Close-Drys"), "dry-cows")
        self.assertEqual(classify_ration("Hospital", "Premix"), "pre-mixes")
        self.assertEqual(classify_ration("Hospital", "Pre-mix"), "pre-mixes")
        self.assertEqual(classify_ration("ALH Fresh", "ALH Premix Fresh"), "pre-mixes")
        self.assertEqual(classify_ration("Fresh pen", "ALH Premix Fresh"), "pre-mixes")
        self.assertEqual(classify_ration("Hospital", "ALH Pre-mix Fresh"), "pre-mixes")
        self.assertEqual(classify_ration("Hospital", "ALH FRESH"), "milkers")
        self.assertEqual(classify_ration("Fresh pen", "ALH FRESH"), "milkers")
        self.assertEqual(classify_ration("ALH Fresh", "ALH FRESH"), "milkers")
        self.assertEqual(classify_ration("ALH Fresh", "ALH EAST 1"), "milkers")
        self.assertEqual(classify_ration("ALH Fresh", "ALH straw yard"), "milkers")
        self.assertEqual(classify_ration("Yard", "ALH straw yard"), "other")
        self.assertEqual(classify_ration("ALH Close Drys", "ALH Far Yokes"), "dry-cows")
        self.assertEqual(classify_ration("ALH Close Drys", "ALH Near Dome"), "dry-cows")
        self.assertEqual(classify_ration("Close-Drys", "Shed"), "dry-cows")
        self.assertEqual(classify_ration("Caustic wheat SFR", "Caustic Wheat SFR"), "pre-mixes")
        self.assertEqual(classify_ration("Hospital", "FRESH"), "other")
        self.assertEqual(classify_ration("Fresh pen", "BNK FRESH"), "other")
        self.assertEqual(classify_ration("Hospital", "straw yard"), "other")
        self.assertEqual(classify_ration("Milkers", "Parkes Fresh right"), "milkers")
        self.assertEqual(classify_ration("Dry cows", "Close-up"), "close-up")
        self.assertEqual(classify_ration("Dry cows", "Far off"), "far-off")

        init_db()
        db = SessionLocal()
        pens = (
            ("ALH Far Dome", "Dry", 10, 100.0),
            ("ALH Close Drys", "Dry", 8, 98.0),
            ("ALH Premix", "Mix", 4, 100.0),
            ("ALH Pre-mix", "Mix", 1000, 50.0),
            ("ALH FRESH", "Fresh pen", 20, 97.0),
            ("ALH straw yard", "Yard", 3, 90.0),
            ("ALH Low milkers", "Milkers", 50, 80.0),
            ("BNK FRESH", "Fresh pen", 5, 101.0),
        )
        try:
            db.query(FeedRateRecord).delete()
            for pen_name, ration_name, cows, percent in pens:
                db.add(
                    FeedRateRecord(
                        farm_id="alh-header",
                        farm_name="ALH Farm",
                        ration_name=ration_name,
                        group_name=pen_name,
                        cow_count=cows,
                        feed_percent=percent,
                        scraped_date=dt.date(2026, 12, 14),
                        import_timestamp=dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc),
                    )
                )
            db.commit()
            report = feed_rations_report(db, selected_group="milkers", selected_farm="ALH")
        finally:
            db.close()

        herd = {group["id"]: group for group in report["groups"]}
        self.assertEqual(
            [group["id"] for group in report["groups"]],
            ["milkers", "dry-cows", "pre-mixes", "other"],
        )
        self.assertNotIn("fresh", herd)
        self.assertEqual(herd["dry-cows"]["label"], "DRY COWS")
        self.assertEqual(
            [pen["name"] for pen in herd["dry-cows"]["pens"]],
            ["ALH Close Drys", "ALH Far Dome"],
        )
        self.assertEqual(herd["dry-cows"]["pen_count"], 2)
        self.assertEqual(herd["dry-cows"]["cow_count"], 18)
        self.assertEqual(
            [pen["name"] for pen in herd["pre-mixes"]["pens"]],
            ["ALH Premix", "ALH Pre-mix"],
        )
        self.assertEqual(herd["pre-mixes"]["label"], "PRE-MIXES")
        self.assertEqual(herd["pre-mixes"]["pen_count"], 2)
        self.assertEqual(herd["pre-mixes"]["cow_count"], 0)
        self.assertAlmostEqual(herd["pre-mixes"]["feed_percent"], (4 * 100.0 + 1000 * 50.0) / 1004)
        self.assertEqual(
            sum(group["cow_count"] for group in report["groups"]),
            70 + 18 + 8,
        )
        self.assertEqual(
            [pen["name"] for pen in herd["milkers"]["pens"]],
            ["ALH FRESH", "ALH Low milkers"],
        )
        self.assertEqual(herd["milkers"]["cow_count"], 70)
        self.assertAlmostEqual(herd["milkers"]["feed_percent"], (50 * 80.0 + 20 * 97.0) / 70)
        self.assertEqual(
            [pen["name"] for pen in herd["other"]["pens"]],
            ["BNK FRESH", "ALH straw yard"],
        )

        by_farm = {farm["id"]: farm for farm in report["farms"]}
        alh = {group["id"]: group for group in by_farm["ALH"]["groups"]}
        bnk = {group["id"]: group for group in by_farm["BNK"]["groups"]}
        self.assertEqual(
            [pen["name"] for pen in alh["dry-cows"]["pens"]],
            ["ALH Close Drys", "ALH Far Dome"],
        )
        self.assertEqual(
            [pen["name"] for pen in alh["pre-mixes"]["pens"]],
            ["ALH Premix", "ALH Pre-mix"],
        )
        self.assertEqual(alh["pre-mixes"]["cow_count"], 0)
        self.assertAlmostEqual(alh["pre-mixes"]["feed_percent"], (4 * 100.0 + 1000 * 50.0) / 1004)
        self.assertEqual(
            [pen["name"] for pen in alh["milkers"]["pens"]],
            ["ALH FRESH", "ALH Low milkers"],
        )
        self.assertEqual([pen["name"] for pen in alh["other"]["pens"]], ["ALH straw yard"])
        self.assertNotIn("fresh", alh)
        self.assertEqual(list(bnk), ["other"])
        self.assertEqual([pen["name"] for pen in bnk["other"]["pens"]], ["BNK FRESH"])
        self.assertEqual(report["selected_farm"], "ALH")
        self.assertEqual(report["selected_group"], "milkers")

    def test_fresh_close_drys_and_caustic_wheat_land_in_their_groups(self):
        init_db()
        db = SessionLocal()
        pens = (
            ("ALH Premix Fresh", "ALH Fresh", 12, 100.0),
            ("ALH FRESH", "ALH Fresh", 20, 97.0),
            ("ALH EAST 1", "ALH Fresh", 30, 99.0),
            ("ALH straw yard", "ALH Fresh", 6, 90.0),
            ("ALH Far Yokes", "ALH Close Drys", 9, 100.0),
            ("ALH Near Dome", "ALH Close Drys", 7, 98.0),
            ("Caustic Wheat SFR", "Caustic wheat SFR", 4, 100.0),
            ("ALH straw yard", "Yard", 3, 80.0),
        )
        try:
            db.query(FeedRateRecord).delete()
            for pen_name, ration_name, cows, percent in pens:
                db.add(
                    FeedRateRecord(
                        farm_id="alh-header",
                        farm_name="ALH Farm",
                        ration_name=ration_name,
                        group_name=pen_name,
                        cow_count=cows,
                        feed_percent=percent,
                        scraped_date=dt.date(2026, 12, 14),
                        import_timestamp=dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc),
                    )
                )
            db.commit()
            report = feed_rations_report(db, selected_group="pre-mixes", selected_farm="ALH")
        finally:
            db.close()

        herd = {group["id"]: group for group in report["groups"]}
        self.assertEqual(
            [pen["name"] for pen in herd["milkers"]["pens"]],
            ["ALH EAST 1", "ALH FRESH", "ALH straw yard"],
        )
        self.assertNotIn("ALH Premix Fresh", [pen["name"] for pen in herd["milkers"]["pens"]])
        self.assertEqual(herd["milkers"]["cow_count"], 20 + 30 + 6)
        self.assertEqual(
            [pen["name"] for pen in herd["dry-cows"]["pens"]],
            ["ALH Far Yokes", "ALH Near Dome"],
        )
        self.assertEqual(herd["dry-cows"]["cow_count"], 16)
        self.assertEqual(
            [pen["name"] for pen in herd["pre-mixes"]["pens"]],
            ["ALH Premix Fresh", "Caustic Wheat SFR"],
        )
        self.assertEqual(herd["pre-mixes"]["cow_count"], 0)
        self.assertEqual(
            [pen["name"] for pen in herd["other"]["pens"]],
            ["ALH straw yard"],
        )
        self.assertEqual(herd["other"]["cow_count"], 3)

        by_farm = {farm["id"]: farm for farm in report["farms"]}
        alh = {group["id"]: group for group in by_farm["ALH"]["groups"]}
        sfr = {group["id"]: group for group in by_farm["SFR"]["groups"]}
        self.assertEqual(
            [pen["name"] for pen in alh["milkers"]["pens"]],
            ["ALH EAST 1", "ALH FRESH", "ALH straw yard"],
        )
        self.assertEqual(
            [pen["name"] for pen in alh["pre-mixes"]["pens"]],
            ["ALH Premix Fresh"],
        )
        self.assertEqual(alh["pre-mixes"]["cow_count"], 0)
        self.assertEqual(
            [pen["name"] for pen in alh["dry-cows"]["pens"]],
            ["ALH Far Yokes", "ALH Near Dome"],
        )
        self.assertEqual([pen["name"] for pen in alh["other"]["pens"]], ["ALH straw yard"])
        self.assertEqual(list(sfr), ["pre-mixes"])
        self.assertEqual([pen["name"] for pen in sfr["pre-mixes"]["pens"]], ["Caustic Wheat SFR"])
        self.assertEqual(sfr["pre-mixes"]["cow_count"], 0)
        self.assertEqual(report["selected_farm"], "ALH")
        self.assertEqual(report["selected_group"], "pre-mixes")

    def test_two_feeds_for_one_pen_become_one_output(self):
        init_db()
        db = SessionLocal()
        when = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
        day = dt.date(2026, 12, 14)
        rows = (
            ("ALH HIGH 1", "Milkers", 40, 86.0, 860, 400, 10, 30),
            ("alh high 1", "Milking cows", 40, 20.0, 200, 80, 2, 8),
            ("ALH HIGH 2", "Milkers", 30, 70.0, 300, 150, 5, 12),
            ("ALH HIGH 2", "Milkers", 30, 30.0, 100, 60, 2, 4),
            ("ALH SHED 10", "Milkers", 22, 55.0, 220, 110, 5, 9),
            ("ALH SHED 10", "Milkers", 22, 45.0, 180, 90, 4, 7),
            ("ALH SHED 9", "Milkers", 18, 60.0, 180, 90, 5, 6),
            ("ALH SHED 9", "Milkers", 18, 40.0, 120, 60, 3, 4),
            ("ALH LOW 1", "Milkers", 15, 99.0, 150, 75, 5, 5),
            ("ALH Premix", "Mix", 100, 60.0, 500, 200, 2, 20),
            ("ALH Premix", "Mix", 100, 40.0, 300, 100, 1, 10),
        )
        try:
            db.query(FeedRateRecord).delete()
            for pen_name, ration_name, cows, percent, fresh, dm, dm_cow, cost in rows:
                db.add(
                    FeedRateRecord(
                        farm_id="alh-header",
                        farm_name="ALH Farm",
                        ration_name=ration_name,
                        group_name=pen_name,
                        cow_count=cows,
                        feed_percent=percent,
                        total_fresh=fresh,
                        total_dm=dm,
                        dm_kg_per_cow=dm_cow,
                        cost=cost,
                        scraped_date=day,
                        import_timestamp=when,
                    )
                )
            db.commit()
            report = feed_rations_report(db, selected_group="milkers", selected_farm="ALH")
        finally:
            db.close()

        herd = {group["id"]: group for group in report["groups"]}
        milkers = herd["milkers"]
        by_name = {pen["name"]: pen for pen in milkers["pens"]}
        self.assertEqual(
            list(by_name),
            ["ALH HIGH 2", "ALH LOW 1", "ALH SHED 10", "ALH SHED 9", "ALH HIGH 1"],
        )
        self.assertEqual(milkers["pen_count"], 5)
        self.assertEqual(milkers["cow_count"], 40 + 30 + 22 + 18 + 15)
        high = by_name["ALH HIGH 1"]
        self.assertAlmostEqual(high["feed_percent"], 106.0)
        self.assertEqual(high["tone"], "orange")
        self.assertEqual(high["fill"], 100.0)
        self.assertEqual(high["cow_count"], 40)
        self.assertEqual(high["total_fresh"], 1060)
        self.assertEqual(high["total_dm"], 480)
        self.assertAlmostEqual(high["dm_kg_per_cow"], 12)
        self.assertEqual(high["cost"], 38)
        self.assertEqual(high["ration_name"], "Milkers · Milking cows")
        self.assertAlmostEqual(by_name["ALH HIGH 2"]["feed_percent"], 100.0)
        self.assertEqual(by_name["ALH HIGH 2"]["cow_count"], 30)
        self.assertEqual(by_name["ALH HIGH 2"]["ration_name"], "Milkers")
        self.assertAlmostEqual(by_name["ALH SHED 10"]["feed_percent"], 100.0)
        self.assertAlmostEqual(by_name["ALH SHED 9"]["feed_percent"], 100.0)
        self.assertEqual(by_name["ALH LOW 1"]["feed_percent"], 99.0)
        self.assertEqual(by_name["ALH LOW 1"]["cow_count"], 15)
        self.assertEqual(by_name["ALH LOW 1"]["total_fresh"], 150)
        self.assertAlmostEqual(
            milkers["feed_percent"],
            (106 * 40 + 100 * 30 + 100 * 22 + 100 * 18 + 99 * 15) / (40 + 30 + 22 + 18 + 15),
        )

        premix = herd["pre-mixes"]
        self.assertEqual(premix["pen_count"], 1)
        self.assertEqual(premix["cow_count"], 0)
        self.assertEqual(len(premix["pens"]), 1)
        self.assertEqual(premix["pens"][0]["name"], "ALH Premix")
        self.assertEqual(premix["pens"][0]["cow_count"], 100)
        self.assertAlmostEqual(premix["pens"][0]["feed_percent"], 100.0)
        self.assertAlmostEqual(premix["feed_percent"], 100.0)

        alh = {group["id"]: group for group in report["farms"][0]["groups"]}
        self.assertEqual(alh["milkers"]["pen_count"], 5)
        self.assertEqual(alh["milkers"]["cow_count"], milkers["cow_count"])
        self.assertEqual(
            [pen["name"] for pen in alh["milkers"]["pens"]],
            list(by_name),
        )

    def test_premix_and_close_dry_heifers_leave_youngstock(self):
        self.assertEqual(classify_ration("SFR Premix Heifer", "SFR Premix Heifer"), "pre-mixes")
        self.assertEqual(classify_ration("Heifers", "SFR Premix Heifer"), "pre-mixes")
        self.assertEqual(
            classify_ration("ALH Premix Close Dry Heifers", "ALH Premix Close Dry Heifers"),
            "pre-mixes",
        )
        self.assertEqual(
            classify_ration("BNK Premix Heifer", "Bank Premix Heifer"),
            "pre-mixes",
        )
        self.assertEqual(
            classify_ration("ALH Close Dry Heifers", "ALH Near Yokee"),
            "in-calf-heifers",
        )
        self.assertEqual(
            classify_ration("ALH Close Dry Heifers", "ALH Pen 15"),
            "in-calf-heifers",
        )
        self.assertEqual(
            classify_ration("SFR Close Dry Heifers", "SFR Heifer shed"),
            "in-calf-heifers",
        )
        self.assertEqual(classify_ration("WW1 Young calf 1mr", "ALH Calf shed"), "youngstock")
        self.assertEqual(classify_ration("ALH Close Drys", "ALH Far Yokes"), "dry-cows")
        self.assertEqual(classify_ration("Youngstock", "Calf shed"), "youngstock")

        init_db()
        db = SessionLocal()
        pens = (
            ("SFR Premix Heifer", "SFR Premix Heifer", 500, 100.0),
            ("SFR Sand pen", "Milkers", 40, 99.0),
            ("ALH Premix Close Dry Heifers", "ALH Premix Close Dry Heifers", 12, 100.0),
            ("ALH Near Yokee", "ALH Close Dry Heifers", 14, 100.0),
            ("ALH Pen 15", "ALH Close Dry Heifers", 6, 99.0),
            ("ALH Pen 14", "ALH Close Dry Heifers", 13, 99.0),
            ("ALH Sawdust Shed", "ALH Close Dry Heifers", 28, 103.0),
            ("ALH Calf shed", "WW1 Young calf 1mr", 0, 100.0),
            ("ALH Far Yokes", "ALH Close Drys", 9, 100.0),
            ("BNK Premix Heifer", "BNK Premix Heifer", 80, 100.0),
            ("BNK Close pen", "BNK Close Dry Heifers", 11, 98.0),
        )
        try:
            db.query(FeedRateRecord).delete()
            for pen_name, ration_name, cows, percent in pens:
                db.add(
                    FeedRateRecord(
                        farm_id="alh-header",
                        farm_name="ALH Farm",
                        ration_name=ration_name,
                        group_name=pen_name,
                        cow_count=cows,
                        feed_percent=percent,
                        scraped_date=dt.date(2026, 12, 21),
                        import_timestamp=dt.datetime(2026, 12, 21, 8, 0, tzinfo=dt.timezone.utc),
                    )
                )
            db.commit()
            report = feed_rations_report(db)
        finally:
            db.close()

        by_farm = {farm["id"]: farm for farm in report["farms"]}
        sfr = {group["id"]: group for group in by_farm["SFR"]["groups"]}
        alh = {group["id"]: group for group in by_farm["ALH"]["groups"]}
        bnk = {group["id"]: group for group in by_farm["BNK"]["groups"]}
        self.assertEqual([pen["name"] for pen in sfr["pre-mixes"]["pens"]], ["SFR Premix Heifer"])
        self.assertNotIn("youngstock", sfr)
        self.assertEqual(
            [pen["name"] for pen in alh["pre-mixes"]["pens"]],
            ["ALH Premix Close Dry Heifers"],
        )
        self.assertEqual(alh["in-calf-heifers"]["label"], "IN CALF HEIFERS")
        self.assertEqual(
            [pen["name"] for pen in alh["in-calf-heifers"]["pens"]],
            ["ALH Near Yokee", "ALH Pen 14", "ALH Pen 15", "ALH Sawdust Shed"],
        )
        self.assertEqual([pen["name"] for pen in alh["youngstock"]["pens"]], ["ALH Calf shed"])
        self.assertEqual([pen["name"] for pen in alh["dry-cows"]["pens"]], ["ALH Far Yokes"])
        self.assertEqual([pen["name"] for pen in bnk["pre-mixes"]["pens"]], ["BNK Premix Heifer"])
        self.assertEqual(
            [pen["name"] for pen in bnk["in-calf-heifers"]["pens"]],
            ["BNK Close pen"],
        )

    def test_opened_pens_follow_ration_then_gauge_colour(self):
        init_db()
        db = SessionLocal()
        pens = (
            ("ALH Back shed", "ALH High milkers", 20, 84.0),
            ("ALH EAST 1", "ALH Fresh", 172, 108.0),
            ("ALH EAST 2", "ALH High milkers", 229, 88.0),
            ("ALH Sand Pen", "ALH High milkers", 6, 94.0),
            ("ALH HIGH 1", "ALH High milkers", 291, 105.0),
            ("ALH FRESH", "ALH Fresh", 54, 86.0),
            ("ALH SHED 11", "ALH Low milkers", 230, 94.0),
            ("ALH straw yard", "ALH Fresh", 348, 84.0),
        )
        try:
            db.query(FeedRateRecord).delete()
            for pen_name, ration_name, cows, percent in pens:
                db.add(
                    FeedRateRecord(
                        farm_id="alh-header",
                        farm_name="ALH Farm",
                        ration_name=ration_name,
                        group_name=pen_name,
                        cow_count=cows,
                        feed_percent=percent,
                        scraped_date=dt.date(2026, 12, 21),
                        import_timestamp=dt.datetime(2026, 12, 21, 8, 0, tzinfo=dt.timezone.utc),
                    )
                )
            db.commit()
            report = feed_rations_report(db, selected_group="milkers", selected_farm="ALH")
        finally:
            db.close()

        milkers = next(
            group
            for farm in report["farms"]
            if farm["id"] == "ALH"
            for group in farm["groups"]
            if group["id"] == "milkers"
        )
        self.assertEqual(
            [line["ration_name"] for line in milkers["ration_lines"]],
            ["ALH Fresh", "ALH High milkers", "ALH Low milkers"],
        )
        self.assertEqual(
            [pen["name"] for pen in milkers["ration_lines"][0]["pens"]],
            ["ALH EAST 1", "ALH FRESH", "ALH straw yard"],
        )
        self.assertEqual(
            [pen["tone"] for pen in milkers["ration_lines"][0]["pens"]],
            ["orange", "red", "red"],
        )
        self.assertEqual(
            [pen["name"] for pen in milkers["ration_lines"][1]["pens"]],
            ["ALH Sand Pen", "ALH HIGH 1", "ALH Back shed", "ALH EAST 2"],
        )
        self.assertEqual(
            [pen["tone"] for pen in milkers["ration_lines"][1]["pens"]],
            ["green", "orange", "red", "red"],
        )
        self.assertEqual(
            [pen["name"] for pen in milkers["ration_lines"][2]["pens"]],
            ["ALH SHED 11"],
        )


class DryMatterIntakeTests(unittest.TestCase):
    def setUp(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedDmiRecord).delete()
            db.query(FeedRateRecord).delete()
            db.query(FeedImportStatus).delete()
            clear_saved_feed_pages(db)
            db.commit()
        finally:
            db.close()
        _dmi_status.update(
            status="idle", message="", rows_imported=0, latest_import=None, month=None
        )

    def test_london_window_includes_the_whole_local_month(self):
        winter_from, winter_to = inclusive_london_range(dt.date(2026, 12, 1), dt.date(2026, 12, 31))
        self.assertEqual(winter_from, "2026-12-01T00:00:00.000Z")
        self.assertEqual(winter_to, "2026-12-31T23:59:59.999Z")
        summer_from, summer_to = inclusive_london_range(dt.date(2026, 7, 1), dt.date(2026, 7, 31))
        self.assertEqual(summer_from, "2026-06-30T23:00:00.000Z")
        self.assertEqual(summer_to, "2026-07-31T22:59:59.999Z")

    def test_summary_keeps_intake_per_cow_and_ignores_other_dry_matter(self):
        rows = summary_to_dmi_rows(
            [
                {
                    "penId": "high",
                    "penName": "High group",
                    "date": "2026-11-01T00:00:00",
                    "drymatterQuantityPerAnimal": 18.5,
                    "drymatterQuantity": 999,
                    "maxNumberOfAnimals": 10,
                },
                {
                    "penId": "low",
                    "data": [
                        {"date": "2026-11-02T22:00:00Z", "drymatterQuantityPerAnimal": 12.25},
                        {"date": "2026-11-03", "drymatterQuantity": 40},
                    ],
                },
            ],
            farm_id="thom-id",
            farm_name="Thomasson Farms",
            period_start=dt.date(2026, 11, 1),
            period_end=dt.date(2026, 11, 30),
            pen_names={"low": "Low group"},
        )
        by_pen = {row["pen_name"]: row for row in rows}
        self.assertEqual(set(by_pen), {"High group", "Low group"})
        self.assertEqual(by_pen["High group"]["dmi_kg_per_cow"], 18.5)
        self.assertEqual(by_pen["High group"]["cow_count"], 10)
        self.assertEqual(by_pen["High group"]["total_dm"], 999)
        self.assertIsNone(by_pen["High group"]["total_fresh"])
        self.assertEqual(by_pen["Low group"]["dmi_kg_per_cow"], 12.25)
        self.assertEqual(by_pen["Low group"]["intake_date"], dt.date(2026, 11, 2))

    def test_summary_without_the_intake_field_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            summary_to_dmi_rows(
                [
                    {
                        "penName": "High group",
                        "date": "2026-11-01",
                        "drymatterQuantity": 500,
                        "maxNumberOfAnimals": 25,
                    }
                ],
                farm_id="thom-id",
                farm_name="Thomasson Farms",
                period_start=dt.date(2026, 11, 1),
                period_end=dt.date(2026, 11, 30),
            )
        self.assertIn("dry matter intake", str(caught.exception))

    def test_fetch_reads_summary_by_pen_for_the_thomasson_farm(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.url.path, str(request.url.params), request.headers.get("farm")))
            if request.method == "POST":
                return httpx.Response(200, json={"access_token": "access-token"})
            if request.url.path.endswith("/farms/summary"):
                return httpx.Response(
                    200,
                    json=[
                        {"id": "other-id", "name": "Other Farm"},
                        {"id": "thom-id", "name": "Thomasson Farms"},
                    ],
                )
            if request.url.path.endswith("/Pens"):
                return httpx.Response(200, json=[{"id": "high", "name": "High group"}])
            if request.url.path.endswith("/SummaryLoadsByPen"):
                return httpx.Response(
                    200,
                    json=[
                        {
                            "penId": "high",
                            "date": "2026-11-01T00:00:00.000Z",
                            "drymatterQuantityPerAnimal": 18.5,
                        }
                    ],
                )
            return httpx.Response(404)

        db = SessionLocal()
        try:
            save_refresh_token(db, "stored-token")
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                rows = fetch_dmi_rows(
                    db,
                    period_start=dt.date(2026, 11, 1),
                    period_end=dt.date(2026, 11, 30),
                    client=client,
                )
        finally:
            db.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["farm_id"], "thom-id")
        self.assertEqual(rows[0]["pen_name"], "High group")
        self.assertEqual(rows[0]["dmi_kg_per_cow"], 18.5)
        summary_calls = [call for call in calls if call[0].endswith("/SummaryLoadsByPen")]
        self.assertEqual(len(summary_calls), 1)
        self.assertEqual(summary_calls[0][2], "thom-id")
        self.assertIn("rollingAverage=1", summary_calls[0][1])
        self.assertNotIn("other-id", [call[2] for call in summary_calls])

    def test_import_replaces_only_the_selected_month(self):
        db = SessionLocal()
        try:
            db.add(
                FeedDmiRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    pen_id="keep",
                    pen_name="Keep",
                    intake_date=dt.date(2026, 10, 4),
                    dmi_kg_per_cow=9,
                    import_timestamp=dt.datetime(2026, 11, 2, tzinfo=dt.timezone.utc),
                )
            )
            db.commit()
            fetched = [
                {
                    "farm_id": "thom-id",
                    "farm_name": "Thomasson Farms",
                    "pen_id": "high",
                    "pen_name": "High group",
                    "intake_date": dt.date(2026, 11, 1),
                    "dmi_kg_per_cow": 18.5,
                },
                {
                    "farm_id": "young-id",
                    "farm_name": "Thomasson Youngstock",
                    "pen_id": "calves",
                    "pen_name": "Calves",
                    "intake_date": dt.date(2026, 11, 3),
                    "dmi_kg_per_cow": 8,
                },
            ]
            with patch("services.feed_import.fetch_dmi_rows", return_value=fetched):
                imported = import_feed_dmi(db, month=dt.date(2026, 11, 1))
            self.assertEqual(imported["rows_imported"], 2)
            kept = db.query(FeedDmiRecord).filter_by(pen_name="Keep").one()
            self.assertEqual(kept.intake_date, dt.date(2026, 10, 4))
            report = feed_dmi_report(db, today=dt.date(2026, 12, 14))
            groups = {group["id"]: group for group in report["groups"]}
            high = next(pen for pen in groups["other"]["pens"] if pen["name"] == "High group")
            self.assertEqual(high["latest"], 18.5)
            self.assertEqual(high["average"], 18.5)
            self.assertEqual(groups["youngstock"]["pens"][0]["name"], "Calves")
            self.assertEqual(groups["youngstock"]["latest"], 8)
            self.assertEqual(report["farms"], [])
        finally:
            db.close()

    def test_latest_day_can_be_in_december_and_older_days_drop_out_of_the_average(self):
        end = dt.date(2026, 12, 14)
        daily = {}
        for offset in range(31):
            day = end - dt.timedelta(days=30 - offset)
            daily[day] = 100 if offset == 0 else 10
        daily[end] = 40
        figures = dmi_gauge_figures(daily)
        self.assertEqual(figures["latest_date"], end)
        self.assertEqual(figures["latest"], 40)
        self.assertEqual(figures["day_count"], 30)
        self.assertEqual(figures["average"], 11)

    def test_recent_import_includes_december_and_keeps_october(self):
        db = SessionLocal()
        try:
            db.add(
                FeedDmiRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    pen_id="keep",
                    pen_name="Keep",
                    intake_date=dt.date(2026, 10, 4),
                    dmi_kg_per_cow=9,
                    import_timestamp=dt.datetime(2026, 11, 2, tzinfo=dt.timezone.utc),
                )
            )
            db.add(
                FeedDmiRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    pen_id="old-dec",
                    pen_name="ALH Milkers",
                    intake_date=dt.date(2026, 12, 1),
                    dmi_kg_per_cow=1,
                    import_timestamp=dt.datetime(2026, 12, 2, tzinfo=dt.timezone.utc),
                )
            )
            db.commit()
            fetched = [
                {
                    "farm_id": "thom-id",
                    "farm_name": "Thomasson Farms",
                    "pen_id": "high",
                    "pen_name": "ALH Milkers",
                    "intake_date": dt.date(2026, 11, 20),
                    "dmi_kg_per_cow": 18,
                },
                {
                    "farm_id": "thom-id",
                    "farm_name": "Thomasson Farms",
                    "pen_id": "high",
                    "pen_name": "ALH Milkers",
                    "intake_date": dt.date(2026, 12, 14),
                    "dmi_kg_per_cow": 22,
                },
            ]
            with patch("services.feed_import.fetch_dmi_rows", return_value=fetched) as fetch:
                imported = import_recent_feed_dmi(db, today=dt.date(2026, 12, 14))
            self.assertEqual(fetch.call_args.kwargs["period_start"], dt.date(2026, 11, 1))
            self.assertEqual(fetch.call_args.kwargs["period_end"], dt.date(2026, 12, 31))
            self.assertEqual(imported["rows_imported"], 2)
            self.assertEqual(imported["month"], "2026-11/2026-12")
            kept = db.query(FeedDmiRecord).filter_by(pen_name="Keep").one()
            self.assertEqual(kept.dmi_kg_per_cow, 9)
            replaced = db.query(FeedDmiRecord).filter_by(intake_date=dt.date(2026, 12, 1)).one_or_none()
            self.assertIsNone(replaced)
            latest = db.query(FeedDmiRecord).filter_by(intake_date=dt.date(2026, 12, 14)).one()
            self.assertEqual(latest.dmi_kg_per_cow, 22)
        finally:
            db.close()

    def test_page_shows_december_gauges_split_by_pen_farm(self):
        db = SessionLocal()
        try:
            imported = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)

            def add(pen_id, pen_name, day, value):
                db.add(
                    FeedDmiRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        pen_id=pen_id,
                        pen_name=pen_name,
                        intake_date=day,
                        dmi_kg_per_cow=value,
                        import_timestamp=imported,
                    )
                )

            add("high", "ALH High milkers", dt.date(2026, 11, 1), 10)
            add("high", "ALH High milkers", dt.date(2026, 12, 14), 22)
            add("low", "BNK Low milkers", dt.date(2026, 12, 14), 18)
            add("calves", "CO Calves", dt.date(2026, 12, 1), 8.5)
            add("parkes", "Parkes Highs", dt.date(2026, 12, 14), 16)
            add("sand", "SFR Sand pen", dt.date(2026, 12, 14), 7)
            db.commit()
            report = feed_dmi_report(db, today=dt.date(2026, 12, 14))
            groups = {group["id"]: group for group in report["groups"]}
            self.assertEqual(groups["milkers"]["latest"], 20)
            self.assertEqual(groups["milkers"]["latest_label"], "14 Dec")
            self.assertEqual([farm["id"] for farm in report["farms"]], ["ALH", "BNK", "SFR", "PRK", "COF"])
            alh = next(farm for farm in report["farms"] if farm["id"] == "ALH")
            alh_milkers = next(group for group in alh["groups"] if group["id"] == "milkers")
            self.assertEqual(alh_milkers["latest"], 22)
            self.assertEqual(alh_milkers["average"], 16)
            self.assertEqual(report["through_label"], "14 December 2026")
            self.assertEqual(
                [section["id"] for section in report["group_sections"]],
                ["milkers", "youngstock", "other"],
            )
            milkers = next(section for section in report["group_sections"] if section["id"] == "milkers")
            self.assertEqual(milkers["label"], "MILKERS")
            self.assertEqual([farm["id"] for farm in milkers["farms"]], ["ALH", "BNK"])
            self.assertEqual(milkers["farms"][0]["name"], "ALH")
            self.assertEqual(milkers["farms"][0]["group"]["latest"], 22)
        finally:
            db.close()

        try:
            create_user(
                email="dmi-keeper@example.com",
                password="test-pass-123",
                permissions={"perm_home": True, "perm_feed": True},
            )
        except ValueError as exc:
            if "already exists" not in str(exc):
                raise
        client = dashboard.app.test_client()
        client.post(
            "/login",
            data={"email": "dmi-keeper@example.com", "password": "test-pass-123"},
        )
        page = client.get("/feed/dmi").get_data(as_text=True)
        self.assertIn("Dry Matter Intake", page)
        self.assertIn("ration-gauge", page)
        self.assertIn("14 December 2026", page)
        self.assertIn("The centre is that day. Under it is the average of the last 30 days with a figure.", page)
        self.assertIn(
            "The centre is the latest day. The figure under it is the average of the last 30 days with a figure.",
            page,
        )
        self.assertIn("MILKERS", page)
        self.assertIn("YOUNGSTOCK", page)
        self.assertIn(">MILKERS</h2>", page)
        self.assertIn(">YOUNGSTOCK</h2>", page)
        self.assertNotIn(">ALH</h2>", page)
        self.assertNotIn(">BNK</h2>", page)
        self.assertNotIn(">COF</h2>", page)
        milkers = page.split('id="group-milkers"', 1)[1].split('id="group-', 1)[0]
        self.assertIn(">ALH</span>", milkers)
        self.assertIn(">BNK</span>", milkers)
        self.assertLess(milkers.index(">ALH</span>"), milkers.index(">BNK</span>"))
        other = page.split('id="group-other"', 1)[1].split('id="dmi-charts"', 1)[0]
        self.assertIn(">SFR</span>", other)
        self.assertIn(">PRK</span>", other)
        self.assertLess(other.index(">SFR</span>"), other.index(">PRK</span>"))
        self.assertIn("Show pens", page)
        self.assertIn("20.00", page)
        self.assertIn(">15.00</span>", page)
        self.assertNotIn("30-day 15.00", page)
        self.assertNotIn(">30-day ", page)
        self.assertIn("Import from Feedlync", page)
        self.assertNotIn("dmi-table", page)
        self.assertNotIn("Target", page)
        self.assertNotIn("ALH High milkers", page)
        self.assertNotIn(_SENTINEL_PASSWORD, page)
        self.assertNotIn("sentinel-user@example.com", page)
        herd = page.split('class="ration-groups ration-herd"', 1)[1].split('class="ration-farm"', 1)[0]
        self.assertNotIn("Show pens", herd)
        self.assertNotIn("All farms", herd)
        self.assertIn('id="dmi-charts"', page)
        self.assertIn(">All farms</h3>", page)
        self.assertIn(">ALH</h3>", page)
        self.assertIn(">BNK</h3>", page)
        self.assertIn(">SFR</h3>", page)
        self.assertIn(">PRK</h3>", page)
        self.assertIn(">COF</h3>", page)
        self.assertIn("Reset zoom", page)
        self.assertIn("View larger", page)
        self.assertIn("MILKERS (rolling avg)", page)
        self.assertIn("November 2026", page)
        opened = client.get("/feed/dmi?farm=ALH&group=milkers").get_data(as_text=True)
        self.assertIn("ALH High milkers", opened)
        self.assertIn("22.00", opened)
        self.assertIn(">16.00</span>", opened)
        self.assertNotIn("30-day 16.00", opened)
        self.assertIn(
            "The centre is the latest day. The figure under it is the average of the last 30 days with a figure.",
            opened,
        )
        self.assertIn("14 Dec", opened)
        self.assertNotIn("BNK Low milkers", opened)
        self.assertNotIn("CO Calves", opened)
        self.assertIn('id="group-milkers"', opened)
        self.assertIn("/feed/dmi?farm=ALH&amp;group=milkers#group-milkers", page)
        self.assertIn("/feed/dmi?farm=BNK&amp;group=milkers#group-milkers", page)
        self.assertNotIn("#pens", page)
        self.assertIn("/feed/dmi#group-milkers", opened)
        self.assertNotIn("#pens", opened)
        self.assertIn("Cows", opened)
        self.assertIn("Fresh kg", opened)
        self.assertNotIn("Target 100", opened)
        db = SessionLocal()
        try:
            db.query(FeedDmiRecord).delete()
            clear_saved_feed_pages(db)
            db.commit()
        finally:
            db.close()
        empty = client.get("/feed/dmi").get_data(as_text=True)
        self.assertIn("No dry matter intake imported yet.", empty)
        self.assertNotIn('id="dmi-charts"', empty)

    def test_page_groups_pens_like_feed_percent_without_premixes(self):
        from services.feed_rations import classify_dmi_ration, classify_ration

        self.assertEqual(classify_ration("SFR Premix Heifer", "SFR Premix Heifer"), "pre-mixes")
        self.assertEqual(classify_dmi_ration("SFR Premix Heifer", "SFR Premix Heifer"), "youngstock")
        self.assertEqual(
            classify_dmi_ration("ALH Premix Close Dry Heifers", "ALH Premix Close Dry Heifers"),
            "in-calf-heifers",
        )
        self.assertEqual(
            classify_dmi_ration("ALH Close Dry Heifers", "ALH Near Yokee"),
            "in-calf-heifers",
        )
        self.assertEqual(classify_dmi_ration("WW1 Young calf 1mr", "ALH Calf shed"), "youngstock")
        self.assertEqual(classify_dmi_ration("ALH Close Drys", "ALH Far Yokes"), "dry-cows")
        self.assertEqual(classify_dmi_ration("Caustic wheat SFR", "Caustic Wheat SFR"), "other")

        db = SessionLocal()
        try:
            imported = dt.datetime(2026, 12, 21, 8, 0, tzinfo=dt.timezone.utc)
            pens = (
                ("sfr-premix", "SFR Premix Heifer", "SFR Premix Heifer", 8.0),
                ("alh-premix", "ALH Premix Close Dry Heifers", "ALH Premix Close Dry Heifers", 9.0),
                ("alh-yokee", "ALH Near Yokee", "ALH Close Dry Heifers", 10.0),
                ("alh-pen15", "ALH Pen 15", "ALH Close Dry Heifers", 11.0),
                ("alh-calf", "ALH Calf shed", "WW1 Young calf 1mr", 6.0),
                ("alh-yokes", "ALH Far Yokes", "ALH Close Drys", 12.0),
                ("alh-milker", "ALH High milkers", "ALH High milkers", 20.0),
            )
            for pen_id, pen_name, ration_name, value in pens:
                db.add(
                    FeedDmiRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        pen_id=pen_id,
                        pen_name=pen_name,
                        intake_date=dt.date(2026, 12, 21),
                        dmi_kg_per_cow=value,
                        import_timestamp=imported,
                    )
                )
                db.add(
                    FeedRateRecord(
                        farm_id="alh-header",
                        farm_name="ALH Farm",
                        ration_name=ration_name,
                        group_name=pen_name,
                        cow_count=10,
                        feed_percent=100.0,
                        scraped_date=dt.date(2026, 12, 21),
                        import_timestamp=imported,
                    )
                )
            db.commit()
            report = feed_dmi_report(db, today=dt.date(2026, 12, 21))
        finally:
            db.close()

        groups = {group["id"]: group for group in report["groups"]}
        self.assertNotIn("pre-mixes", groups)
        self.assertEqual(
            [pen["name"] for pen in groups["in-calf-heifers"]["pens"]],
            ["ALH Near Yokee", "ALH Pen 15", "ALH Premix Close Dry Heifers"],
        )
        self.assertEqual(groups["in-calf-heifers"]["label"], "IN CALF HEIFERS")
        self.assertEqual(
            [pen["name"] for pen in groups["youngstock"]["pens"]],
            ["ALH Calf shed", "SFR Premix Heifer"],
        )
        self.assertEqual([pen["name"] for pen in groups["dry-cows"]["pens"]], ["ALH Far Yokes"])
        self.assertEqual([pen["name"] for pen in groups["milkers"]["pens"]], ["ALH High milkers"])
        self.assertEqual(groups["milkers"]["pens"][0]["cow_count"], 10)
        self.assertEqual(groups["youngstock"]["pens"][1]["cow_count"], 10)

        try:
            create_user(
                email="dmi-keeper@example.com",
                password="test-pass-123",
                permissions={"perm_home": True, "perm_feed": True},
            )
        except ValueError as exc:
            if "already exists" not in str(exc):
                raise
        client = dashboard.app.test_client()
        client.post(
            "/login",
            data={"email": "dmi-keeper@example.com", "password": "test-pass-123"},
        )
        page = client.get("/feed/dmi").get_data(as_text=True)
        self.assertIn("IN CALF HEIFERS", page)
        self.assertIn("YOUNGSTOCK", page)
        self.assertNotIn("PRE-MIXES", page)
        self.assertNotIn("Pre-Mixes", page)
        opened = client.get("/feed/dmi?farm=ALH&group=in-calf-heifers").get_data(as_text=True)
        self.assertIn("ALH Near Yokee", opened)
        self.assertIn("ALH Premix Close Dry Heifers", opened)
        self.assertNotIn("ALH Calf shed", opened)
        youngstock = client.get("/feed/dmi?farm=SFR&group=youngstock").get_data(as_text=True)
        self.assertIn("SFR Premix Heifer", youngstock)
        self.assertNotIn("PRE-MIXES", youngstock)
        self.assertIn("Cows", youngstock)
        self.assertIn("Fresh kg", youngstock)
        self.assertIn("DM kg", youngstock)
        self.assertIn("DM kg/cow", youngstock)
        self.assertIn("Cost", youngstock)
        self.assertIn(">10</dd>", youngstock)
        self.assertNotIn("Target 100", youngstock)
        self.assertNotIn("Target", youngstock)

    def test_page_shows_the_feed_percent_cow_count_on_each_pen(self):
        db = SessionLocal()
        try:
            imported = dt.datetime(2026, 12, 21, 8, 0, tzinfo=dt.timezone.utc)

            def add_dmi(pen_id, pen_name, value):
                db.add(
                    FeedDmiRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        pen_id=pen_id,
                        pen_name=pen_name,
                        intake_date=dt.date(2026, 12, 21),
                        dmi_kg_per_cow=value,
                        import_timestamp=imported,
                    )
                )

            def add_rate(pen_name, ration_name, cows, fresh=None, dm=None, dm_cow=None, cost=None):
                db.add(
                    FeedRateRecord(
                        farm_id="alh-header",
                        farm_name="ALH Farm",
                        ration_name=ration_name,
                        group_name=pen_name,
                        cow_count=cows,
                        feed_percent=100.0,
                        total_fresh=fresh,
                        total_dm=dm,
                        dm_kg_per_cow=dm_cow,
                        cost=cost,
                        scraped_date=dt.date(2026, 12, 21),
                        import_timestamp=imported,
                    )
                )

            add_dmi("east", "ALH EAST 1", 25.67)
            add_dmi("fresh", "ALH FRESH", 20.54)
            add_dmi("low", "ALH Low milkers", 18.0)
            add_rate("ALH EAST 1", "ALH Fresh", 172, 9619, 4391, 25.53, 1100.04)
            add_rate("ALH FRESH", "ALH Fresh", 54, 2405, 1098, 20.33, 275.05)
            db.commit()
            report = feed_dmi_report(db, today=dt.date(2026, 12, 21), selected_farm="ALH", selected_group="milkers")
        finally:
            db.close()

        alh = next(farm for farm in report["farms"] if farm["id"] == "ALH")
        milkers = next(group for group in alh["groups"] if group["id"] == "milkers")
        by_name = {pen["name"]: pen for pen in milkers["pens"]}
        self.assertEqual(by_name["ALH EAST 1"]["cow_count"], 172)
        self.assertEqual(by_name["ALH EAST 1"]["ration_name"], "ALH Fresh")
        self.assertEqual(by_name["ALH EAST 1"]["total_fresh"], 9619)
        self.assertEqual(by_name["ALH EAST 1"]["total_dm"], 4391)
        self.assertEqual(by_name["ALH EAST 1"]["dm_kg_per_cow"], 25.53)
        self.assertEqual(by_name["ALH EAST 1"]["cost"], 1100.04)
        self.assertEqual(by_name["ALH EAST 1"]["latest"], 25.67)
        self.assertEqual(by_name["ALH FRESH"]["cow_count"], 54)
        self.assertIsNone(by_name["ALH Low milkers"]["cow_count"])
        self.assertIsNone(by_name["ALH Low milkers"]["total_fresh"])
        self.assertIsNone(by_name["ALH Low milkers"]["cost"])
        self.assertEqual(by_name["ALH Low milkers"]["ration_name"], "")

        try:
            create_user(
                email="dmi-keeper@example.com",
                password="test-pass-123",
                permissions={"perm_home": True, "perm_feed": True},
            )
        except ValueError as exc:
            if "already exists" not in str(exc):
                raise
        client = dashboard.app.test_client()
        client.post(
            "/login",
            data={"email": "dmi-keeper@example.com", "password": "test-pass-123"},
        )
        opened = client.get("/feed/dmi?farm=ALH&group=milkers").get_data(as_text=True)
        self.assertIn("ALH EAST 1", opened)
        self.assertIn("ALH FRESH", opened)
        self.assertIn("Cows", opened)
        self.assertIn("Fresh kg", opened)
        self.assertIn("DM kg/cow", opened)
        self.assertIn(">172</dd>", opened)
        self.assertIn(">54</dd>", opened)
        self.assertIn(">9,619</dd>", opened)
        self.assertIn(">4,391</dd>", opened)
        self.assertIn(">25.53</dd>", opened)
        self.assertIn("£1,100.04", opened)
        self.assertIn("ALH Fresh", opened)
        self.assertIn("25.67", opened)
        self.assertIn("ALH Low milkers", opened)
        self.assertNotIn("Target 100", opened)
        self.assertNotIn("Target", opened)
        herd = opened.split('class="ration-groups ration-herd"', 1)[1].split('class="ration-farm"', 1)[0]
        self.assertNotIn("Cows", herd)
        self.assertNotIn("PRE-MIXES", opened)

    def test_page_keeps_the_last_30_figures_and_leaves_older_days_in_the_database(self):
        db = SessionLocal()
        try:
            end = dt.date(2026, 12, 14)
            imported = dt.datetime(2026, 12, 14, 8, tzinfo=dt.timezone.utc)
            oldest = end - dt.timedelta(days=40)

            def add(pen_id, pen_name, day, value):
                db.add(
                    FeedDmiRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        pen_id=pen_id,
                        pen_name=pen_name,
                        intake_date=day,
                        dmi_kg_per_cow=value,
                        import_timestamp=imported,
                    )
                )

            for offset in range(41):
                day = oldest + dt.timedelta(days=offset)
                if day == oldest:
                    value = 100
                elif day == end:
                    value = 40
                else:
                    value = 10
                add("high", "ALH High milkers", day, value)
            sparse_old = end - dt.timedelta(days=80)
            add("calves", "BNK Calves", sparse_old, 7)
            add("calves", "BNK Calves", end, 9)
            db.commit()

            loaded = _dmi_records_for_gauges(db, today=end)
            high_days = {row.intake_date for row in loaded if row.pen_id == "high"}
            calf_days = {row.intake_date for row in loaded if row.pen_id == "calves"}
            self.assertEqual(len(high_days), 30)
            self.assertNotIn(oldest, high_days)
            self.assertIn(end, high_days)
            self.assertEqual(calf_days, {sparse_old, end})
            self.assertLess(len(loaded), 43)

            report = feed_dmi_report(db, today=end)
            groups = {group["id"]: group for group in report["groups"]}
            self.assertEqual(groups["milkers"]["latest"], 40)
            self.assertEqual(groups["milkers"]["average"], 11)
            calves = next(pen for pen in groups["youngstock"]["pens"] if pen["name"] == "BNK Calves")
            self.assertEqual(calves["latest"], 9)
            self.assertEqual(calves["average"], 8)
        finally:
            db.close()

    def test_dry_cows_load_and_premix_pens_stay_without_a_premix_group(self):
        db = SessionLocal()
        try:
            imported = dt.datetime(2026, 12, 14, 8, tzinfo=dt.timezone.utc)
            db.add(
                FeedDmiRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    pen_id="dry",
                    pen_name="ALH Dry Cows",
                    intake_date=dt.date(2026, 12, 14),
                    dmi_kg_per_cow=12,
                    import_timestamp=imported,
                )
            )
            db.add(
                FeedDmiRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    pen_id="premix",
                    pen_name="BNK Premix",
                    intake_date=dt.date(2026, 12, 14),
                    dmi_kg_per_cow=4,
                    import_timestamp=imported,
                )
            )
            db.commit()
            report = feed_dmi_report(db, today=dt.date(2026, 12, 14))
            groups = {group["id"]: group for group in report["groups"]}
            self.assertEqual(groups["dry-cows"]["label"], "DRY COWS")
            self.assertNotIn("pre-mixes", groups)
            self.assertEqual([pen["name"] for pen in groups["other"]["pens"]], ["BNK Premix"])
        finally:
            db.close()

        try:
            create_user(
                email="dmi-dry@example.com",
                password="test-pass-123",
                permissions={"perm_home": True, "perm_feed": True},
            )
        except ValueError as exc:
            if "already exists" not in str(exc):
                raise
        client = dashboard.app.test_client()
        client.post(
            "/login",
            data={"email": "dmi-dry@example.com", "password": "test-pass-123"},
        )
        response = client.get("/feed/dmi")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("DRY COWS", page)
        self.assertIn("OTHER", page)
        self.assertNotIn("PRE-MIXES", page)
        self.assertNotIn("Internal Server Error", page)
        opened = client.get("/feed/dmi?farm=BNK&group=other").get_data(as_text=True)
        self.assertIn("BNK Premix", opened)

    def test_charts_use_last_month_group_means_and_the_collections_rolling_average(self):
        self.assertEqual(
            dmi_chart_window(dt.date(2026, 12, 21)),
            (dt.date(2026, 11, 1), dt.date(2026, 11, 30)),
        )
        daily = {
            dt.date(2026, 11, 1): 10,
            dt.date(2026, 11, 2): 20,
            dt.date(2026, 11, 3): 30,
        }
        rolled = dmi_rolling_average(daily)
        self.assertEqual(rolled[dt.date(2026, 11, 1)], 10)
        self.assertEqual(rolled[dt.date(2026, 11, 2)], 15)
        self.assertEqual(rolled[dt.date(2026, 11, 3)], 20)

        db = SessionLocal()
        try:
            imported = dt.datetime(2026, 12, 21, 8, 0, tzinfo=dt.timezone.utc)

            def add(pen_id, pen_name, day, value):
                db.add(
                    FeedDmiRecord(
                        farm_id="thom-id",
                        farm_name="Thomasson Farms",
                        pen_id=pen_id,
                        pen_name=pen_name,
                        intake_date=day,
                        dmi_kg_per_cow=value,
                        import_timestamp=imported,
                    )
                )

            add("alh-high", "ALH High milkers", dt.date(2026, 10, 30), 8)
            add("alh-high", "ALH High milkers", dt.date(2026, 11, 1), 10)
            add("alh-low", "ALH Low milkers", dt.date(2026, 11, 1), 14)
            add("bnk-low", "BNK Low milkers", dt.date(2026, 11, 1), 18)
            add("alh-dry", "ALH Dry Cows", dt.date(2026, 11, 2), 12)
            add("alh-high", "ALH High milkers", dt.date(2026, 12, 14), 22)
            add("cof-calves", "CO Calves", dt.date(2026, 11, 3), 8.5)
            db.commit()
            report = feed_dmi_report(db, today=dt.date(2026, 12, 21))
        finally:
            db.close()

        charts = {chart["id"]: chart for chart in report["charts"]}
        self.assertEqual(
            [chart["id"] for chart in report["charts"]],
            ["all", "ALH", "BNK", "SFR", "PRK", "COF", "WWF"],
        )
        self.assertEqual(report["chart_month_label"], "November 2026")
        all_series = {series["id"]: series for series in charts["all"]["series"]}
        self.assertEqual(
            [series["id"] for series in charts["all"]["series"]],
            ["milkers", "dry-cows", "youngstock"],
        )
        self.assertEqual(all_series["milkers"]["label"], "MILKERS (rolling avg)")
        self.assertNotIn("ALH", all_series["milkers"]["label"])
        # 1 Nov milkers: mean of 10, 14, and 18 is 14. The rolling average
        # also uses 30 Oct, when only ALH High milkers has a figure (8).
        self.assertEqual(charts["all"]["labels"][0], "2026-11-01")
        self.assertNotIn("2026-12-14", charts["all"]["labels"])
        milkers_by_day = dict(zip(charts["all"]["labels"], all_series["milkers"]["values"]))
        self.assertEqual(milkers_by_day["2026-11-01"], 11)
        alh_series = {series["id"]: series for series in charts["ALH"]["series"]}
        alh_milkers = dict(zip(charts["ALH"]["labels"], alh_series["milkers"]["values"]))
        # ALH milkers on 1 Nov is the mean of 10 and 14. The rolling average
        # also uses 30 Oct (8).
        self.assertEqual(alh_milkers["2026-11-01"], 10)
        self.assertEqual(
            [series["id"] for series in charts["BNK"]["series"]],
            ["milkers"],
        )
        self.assertEqual(charts["SFR"]["series"], [])
        self.assertEqual(charts["PRK"]["series"], [])
        self.assertEqual(
            [series["id"] for series in charts["COF"]["series"]],
            ["youngstock"],
        )


if __name__ == "__main__":
    unittest.main()
