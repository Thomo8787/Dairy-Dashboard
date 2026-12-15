"""TAi Services: Timed AI cow services on the home Fertility tab."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="tai-services-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.database import AppSetting, CowEvent, get_session, init_db  # noqa: E402
from services.events_common import (  # noqa: E402
    FARM_FERTILITY_ALWAYS_GREEN,
    build_home_herd_summary,
    fill_tai_services,
    herd_summary_missing_tai_services,
    is_timed_ai_service,
)
from services.home_tiles import stored_herd_summary  # noqa: E402

_HOME = Path(__file__).resolve().parent.parent / "templates" / "home.html"


def _bred(farm: str, cow: str, days_ago: int, code: str | None, lact: int = 2) -> CowEvent:
    return CowEvent(
        farm=farm,
        cow_id=cow,
        lact=lact,
        dim=80,
        event="BRED",
        event_date=dt.date.today() - dt.timedelta(days=days_ago),
        b=code,
    )


class TimedAiCodeTests(unittest.TestCase):
    def test_o_is_timed_ai_except_at_sfr_where_v_is(self):
        self.assertTrue(is_timed_ai_service("ALH", "O"))
        self.assertTrue(is_timed_ai_service("COF", " o "))
        self.assertFalse(is_timed_ai_service("ALH", "V"))
        self.assertTrue(is_timed_ai_service("SFR", "V"))
        self.assertFalse(is_timed_ai_service("SFR", "O"))
        self.assertFalse(is_timed_ai_service("ALH", None))
        self.assertFalse(is_timed_ai_service("ALH", ""))


class TaiServicesSummaryTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(AppSetting).filter(AppSetting.key.like("home.tiles.%")).delete(
                synchronize_session=False
            )

    def _farm(self, summary, code):
        return next(row for row in summary["farms"] if row["farm"] == code)

    def test_counts_last_30_days_and_120_day_average_and_is_always_green(self):
        with get_session() as db:
            db.add_all(
                [
                    _bred("ALH", "1", 5, "O"),
                    _bred("ALH", "2", 10, "O"),
                    _bred("ALH", "3", 12, "V"),
                    _bred("ALH", "4", 15, None),
                    _bred("ALH", "5", 60, "O"),
                    _bred("ALH", "6", 90, "O"),
                    _bred("ALH", "7", 100, "O"),
                    _bred("ALH", "8", 110, "O"),
                    _bred("ALH", "9", 115, "O"),
                    _bred("ALH", "10", 200, "O"),
                    _bred("ALH", "11", 5, "O", lact=0),
                    _bred("SFR", "1", 3, "V"),
                    _bred("SFR", "2", 4, "O"),
                    _bred("SFR", "3", 50, "V"),
                ]
            )
        with get_session() as db:
            summary = build_home_herd_summary(db)
        alh = self._farm(summary, "ALH")
        self.assertEqual(alh["services"], 4)
        self.assertEqual(alh["tai_services"], 2)
        self.assertEqual(alh["tai_services_avg_30d_120"], 1.8)
        self.assertEqual(alh["tai_services_status"], "green")
        sfr = self._farm(summary, "SFR")
        self.assertEqual(sfr["tai_services"], 1)
        self.assertEqual(sfr["tai_services_avg_30d_120"], 0.5)
        self.assertEqual(sfr["tai_services_status"], "green")
        cof = self._farm(summary, "COF")
        self.assertEqual(cof["tai_services"], 0)
        self.assertEqual(cof["tai_services_avg_30d_120"], 0.0)
        self.assertEqual(cof["tai_services_status"], "green")

    def test_listed_farm_tiles_are_green_and_rate_tiles_keep_their_bands(self):
        with get_session() as db:
            # 4 services in the last 30 days against a 120-day average of 8
            # would be red under the old Services band.
            db.add_all([_bred("ALH", str(n), 5, "O") for n in range(4)])
            db.add_all([_bred("ALH", str(n), 60, None) for n in range(4, 32)])
        with get_session() as db:
            summary = build_home_herd_summary(db)
        for row in summary["farms"]:
            for metric in FARM_FERTILITY_ALWAYS_GREEN:
                self.assertEqual(row[f"{metric}_status"], "green", (row["farm"], metric))
        self.assertEqual(
            set(FARM_FERTILITY_ALWAYS_GREEN),
            {"services", "tai_services", "days_to_first_service", "days_open", "in_calf_100", "not_in_calf_200"},
        )
        alh = self._farm(summary, "ALH")
        self.assertEqual(alh["services"], 4)
        self.assertEqual(alh["services_avg_30d_120"], 8.0)
        for metric in ("pregnancy_rate", "heat_detection", "conception_rate"):
            self.assertNotIn(metric, FARM_FERTILITY_ALWAYS_GREEN)
        self.assertEqual(alh["conception_rate_status"], "unknown")
        self.assertEqual(summary["youngstock"]["services_status"], "unknown")

    def test_saved_snapshot_gets_tai_services_added_without_a_rebuild(self):
        with get_session() as db:
            db.add_all([_bred("ALH", "1", 5, "O"), _bred("ALH", "2", 70, "O")])
        old = {
            "farms": [
                {
                    "farm": "ALH",
                    "services": 80,
                    "services_status": "red",
                    "days_open_status": "yellow",
                    "conception_rate": 41,
                    "conception_rate_status": "red",
                    "cows": 400,
                    "mastitis_per_100": 1.0,
                }
            ],
            "youngstock": {},
            "calves": {},
            "beef_calves": [],
            "dnb_heifers": [],
        }
        self.assertTrue(herd_summary_missing_tai_services(old))
        with get_session() as db:
            db.add(AppSetting(key="home.tiles.herd_summary", value=json.dumps(old)))
        with (
            patch("services.home_tiles._snapshot_needs_rebuild", return_value=False),
            patch("services.home_tiles._herd_summary_needs_heat_windows", return_value=False),
            patch("services.home_tiles.build_home_herd_summary") as rebuild,
            patch("services.home_tiles.fill_tai_services", wraps=fill_tai_services) as fill,
        ):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        rebuild.assert_not_called()
        self.assertEqual(fill.call_count, 1)
        alh = first["farms"][0]
        self.assertEqual(alh["services"], 80)
        self.assertEqual(alh["tai_services"], 1)
        self.assertEqual(alh["tai_services_avg_30d_120"], 0.5)
        for metric in FARM_FERTILITY_ALWAYS_GREEN:
            self.assertEqual(alh[f"{metric}_status"], "green", metric)
        self.assertEqual(alh["conception_rate_status"], "red")
        self.assertEqual(second["farms"][0]["tai_services"], 1)
        with get_session() as db:
            saved = json.loads(
                db.query(AppSetting).filter(AppSetting.key == "home.tiles.herd_summary").one().value
            )
        self.assertEqual(saved["farms"][0]["tai_services"], 1)


class TaiServicesTileTests(unittest.TestCase):
    def test_tile_sits_right_after_services_and_uses_the_comparison_figure(self):
        html = _HOME.read_text(encoding="utf-8")
        services = html.index('data-farm="{{ farm.code }}" data-metric="services"')
        tai = html.index('data-farm="{{ farm.code }}" data-metric="tai_services"')
        first_service = html.index('data-farm="{{ farm.code }}" data-metric="days_to_first_service"')
        self.assertLess(services, tai)
        self.assertLess(tai, first_service)
        self.assertIn('<p class="widget-kicker">TAi Services</p>', html[tai:first_service])
        self.assertIn('tai_services: "tai_services_avg_30d_120"', html)


if __name__ == "__main__":
    unittest.main()
