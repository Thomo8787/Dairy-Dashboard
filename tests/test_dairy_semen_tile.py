"""Dairy Semen tile: 30-day services, split cows and heifers, expected heifers."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from decimal import Decimal, ROUND_HALF_UP

_fd, _DB_PATH = tempfile.mkstemp(prefix="dairy-semen-tile-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.conception_report import (  # noqa: E402
    conception_fraction,
    last_months_conception_counts,
)
from services.database import AppSetting, CowEvent, get_session, init_db  # noqa: E402
from services.events_common import _expected_heifers, build_dairy_semen_30d  # noqa: E402
from services.home_tiles import stored_dairy_semen  # noqa: E402
from unittest.mock import Mock, patch  # noqa: E402

import app as dashboard  # noqa: E402
import services.conception_report as conception_report  # noqa: E402

_TODAY = dt.date.today()


def _add_event(db, *, cow_id, lact, event, day, remark=None, farm="ALH"):
    db.add(
        CowEvent(
            cow_id=cow_id,
            farm=farm,
            lact=lact,
            event=event,
            event_date=day,
            remark=remark,
        )
    )


def _service_with_result(db, *, cow_id, lact, day, remark, outcome, farm="ALH"):
    _add_event(db, cow_id=cow_id, lact=lact, event="BRED", day=day, remark=remark, farm=farm)
    result = "PREG" if outcome == "preg" else "OPEN"
    _add_event(
        db,
        cow_id=cow_id,
        lact=lact,
        event=result,
        day=day + dt.timedelta(days=35),
        farm=farm,
    )


class ExpectedHeiferMathTests(unittest.TestCase):
    def test_formula_uses_cow_and_heifer_rates_then_92_percent(self):
        # 10 cow services at 50% and 10 heifer services at 40%:
        # (10*0.5 + 10*0.4) * 0.92 = 8.28, which rounds to 8.
        self.assertEqual(_expected_heifers(10, 10, 0.5, 0.4), 8)
        raw = (Decimal(10) * Decimal("0.5") + Decimal(10) * Decimal("0.4")) * Decimal("0.92")
        self.assertEqual(int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP)), 8)

    def test_missing_rate_is_blank_when_that_group_has_services(self):
        self.assertIsNone(_expected_heifers(4, 0, None, 0.5))
        self.assertIsNone(_expected_heifers(0, 4, 0.5, None))
        self.assertEqual(_expected_heifers(0, 0, None, None), 0)


class DairySemenBuildTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(AppSetting).filter(AppSetting.key.like("home.tiles.%")).delete(
                synchronize_session=False
            )
        conception_report._CACHE.update({"stamp": None, "cube": None})

    def test_count_splits_cows_and_lactation_zero_heifers(self):
        recent = _TODAY - dt.timedelta(days=5)
        older = _TODAY - dt.timedelta(days=50)
        with get_session() as db:
            _add_event(db, cow_id="C1", lact=2, event="BRED", day=recent, remark="VOGUE.s")
            _add_event(db, cow_id="C2", lact=1, event="BRED", day=recent, remark="VOGUE.s")
            _add_event(db, cow_id="H1", lact=0, event="BRED", day=recent, remark="VOGUE.s")
            _add_event(db, cow_id="B1", lact=2, event="BRED", day=recent, remark="ANGUS.b")
            # Diagnosed cow dairy services: 2 preg, 2 open → 50%.
            for index, outcome in enumerate(("preg", "preg", "open", "open")):
                _service_with_result(
                    db,
                    cow_id=f"CR{index}",
                    lact=2,
                    day=older,
                    remark="VOGUE.s",
                    outcome=outcome,
                )
            # Beef cow services must not enter the dairy-semen cow rate.
            _service_with_result(
                db, cow_id="CB", lact=2, day=older, remark="ANGUS.b", outcome="preg"
            )
            # Heifer conception: 3 preg, 1 open → 75%, including a beef service.
            for index, outcome in enumerate(("preg", "preg", "preg", "open")):
                remark = "ANGUS.b" if index == 3 else "VOGUE.s"
                _service_with_result(
                    db,
                    cow_id=f"HR{index}",
                    lact=0,
                    day=older,
                    remark=remark,
                    outcome=outcome,
                )
        conception_report._CACHE.update({"stamp": None, "cube": None})
        with get_session() as db:
            payload = build_dairy_semen_30d(db)
            cow_counts = last_months_conception_counts(
                db, month_count=3, parities=["cows"], semen=["dairy"]
            )
            heifer_counts = last_months_conception_counts(
                db, month_count=3, parities=["youngstock"]
            )
        self.assertEqual(payload["count"], 3)
        self.assertEqual(payload["cow_services"], 2)
        self.assertEqual(payload["heifer_services"], 1)
        # Previous 90 days: 4 diagnosed cow dairy services and 3 diagnosed
        # heifer dairy services. The beef cow and beef heifer stay out of
        # the dairy-semen counts, matching the 30-day split.
        self.assertEqual(payload["count_90"], 7)
        self.assertEqual(payload["cow_services_90"], 4)
        self.assertEqual(payload["heifer_services_90"], 3)
        self.assertEqual(cow_counts[0], 2)
        self.assertEqual(cow_counts[1], 2)
        self.assertEqual(heifer_counts[0], 3)
        self.assertEqual(heifer_counts[1], 1)
        cow_rate = conception_fraction(cow_counts)
        heifer_rate = conception_fraction(heifer_counts)
        self.assertEqual(cow_rate, 0.5)
        self.assertEqual(heifer_rate, 0.75)
        self.assertEqual(
            payload["expected_heifers"],
            _expected_heifers(2, 1, cow_rate, heifer_rate),
        )
        # (2*0.5 + 1*0.75) * 0.92 = 1.61, rounds to 2.
        self.assertEqual(payload["expected_heifers"], 2)
        self.assertEqual(
            payload["expected_heifers_90"],
            _expected_heifers(4, 3, cow_rate, heifer_rate),
        )
        # (4*0.5 + 3*0.75) * 0.92 = 3.91, rounds to 4.
        self.assertEqual(payload["expected_heifers_90"], 4)
        self.assertEqual(payload["snapshot"], "expected-heifers-90d")

    def test_herd_save_stores_expected_heifers_and_home_reads_them(self):
        recent = _TODAY - dt.timedelta(days=3)
        older = _TODAY - dt.timedelta(days=45)
        with get_session() as db:
            _add_event(db, cow_id="C1", lact=3, event="BRED", day=recent, remark="JEDI.s")
            _service_with_result(
                db, cow_id="CR1", lact=3, day=older, remark="JEDI.s", outcome="preg"
            )
            _service_with_result(
                db, cow_id="HR1", lact=0, day=older, remark="JEDI.s", outcome="preg"
            )
        conception_report._CACHE.update({"stamp": None, "cube": None})
        with get_session() as db:
            with patch.multiple(
                "services.home_tiles",
                get_home_cows_in_milk=Mock(return_value={"farms": []}),
                build_home_herd_summary=Mock(return_value={"farms": [], "youngstock": {}}),
                conception_issues=Mock(return_value=[]),
                health_issues=Mock(return_value=[]),
                remember_snapshot_count=Mock(),
            ):
                from services.home_tiles import refresh_home_tiles

                refresh_home_tiles(db, parts="herd")
            saved = stored_dairy_semen(db)
            row = db.query(AppSetting).filter(AppSetting.key == "home.tiles.dairy_semen").one()
            stored = json.loads(row.value)
        self.assertEqual(saved["count"], 1)
        self.assertIn("expected_heifers", saved)
        self.assertIn("count_90", saved)
        self.assertIn("expected_heifers_90", saved)
        self.assertIn("avg_30d_120", saved)
        self.assertEqual(stored["expected_heifers"], saved["expected_heifers"])
        self.assertEqual(stored["count_90"], saved["count_90"])
        self.assertEqual(stored["expected_heifers_90"], saved["expected_heifers_90"])
        self.assertEqual(stored["avg_30d_120"], saved["avg_30d_120"])
        self.assertEqual(stored["snapshot"], "expected-heifers-90d")

        with get_session() as db:
            again = stored_dairy_semen(db)
        self.assertEqual(again["count"], saved["count"])
        self.assertEqual(again["expected_heifers"], saved["expected_heifers"])
        self.assertEqual(again["count_90"], saved["count_90"])
        self.assertEqual(again["expected_heifers_90"], saved["expected_heifers_90"])
        self.assertEqual(again["avg_30d_120"], saved["avg_30d_120"])

    def test_old_snapshot_without_heifers_is_rebuilt_once(self):
        recent = _TODAY - dt.timedelta(days=2)
        with get_session() as db:
            _add_event(db, cow_id="C1", lact=2, event="BRED", day=recent, remark="VOGUE.s")
            db.add(
                AppSetting(
                    key="home.tiles.dairy_semen",
                    value=json.dumps({"count": 86, "avg_30d_120": 21, "status": "unknown"}),
                    updated_at=dt.datetime.now(dt.timezone.utc),
                )
            )
        conception_report._CACHE.update({"stamp": None, "cube": None})
        with get_session() as db:
            payload = stored_dairy_semen(db)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["snapshot"], "expected-heifers-90d")
        self.assertIn("expected_heifers", payload)
        self.assertIn("count_90", payload)
        self.assertIn("expected_heifers_90", payload)

    def test_snapshot_without_90_day_figures_is_rebuilt_once(self):
        recent = _TODAY - dt.timedelta(days=2)
        prior = _TODAY - dt.timedelta(days=50)
        with get_session() as db:
            _add_event(db, cow_id="C1", lact=2, event="BRED", day=recent, remark="VOGUE.s")
            _add_event(db, cow_id="C2", lact=2, event="BRED", day=prior, remark="VOGUE.s")
            db.add(
                AppSetting(
                    key="home.tiles.dairy_semen",
                    value=json.dumps(
                        {
                            "count": 86,
                            "expected_heifers": 40,
                            "avg_30d_120": 21,
                            "status": "unknown",
                            "snapshot": "expected-heifers",
                        }
                    ),
                    updated_at=dt.datetime.now(dt.timezone.utc),
                )
            )
        conception_report._CACHE.update({"stamp": None, "cube": None})
        with get_session() as db:
            payload = stored_dairy_semen(db)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["count_90"], 1)
        self.assertEqual(payload["snapshot"], "expected-heifers-90d")
        self.assertIn("expected_heifers_90", payload)


class DairySemenHomePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.user = create_user(
            email="dairy-semen@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True, "perm_stock": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "dairy-semen@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def test_home_tile_is_split_into_services_and_expected_heifers(self):
        html = self.client.get("/").get_data(as_text=True)
        tile = html.split('id="dairy-semen-widget"', 1)[1].split('id="sensehub-today-widget"', 1)[0]
        self.assertIn('class="dairy-semen-split"', tile)
        self.assertIn('id="dairy-semen-count"', tile)
        self.assertIn('id="dairy-semen-heifers"', tile)
        self.assertIn('id="dairy-semen-count-90"', tile)
        self.assertIn('id="dairy-semen-heifers-90"', tile)
        self.assertIn('id="dairy-semen-services-link"', tile)
        self.assertIn('id="dairy-semen-heifers-link"', tile)
        self.assertIn('href="/events/breedings?semen=dairy"', tile)
        self.assertIn("breed=Holstein", tile)
        self.assertIn("/stock-inventory/calves-due", tile)
        self.assertIn("÷ 3 (average per 30 days)", tile)
        self.assertLess(tile.index(">Dairy Services - 30 Days<"), tile.index(">Dairy Services<"))
        self.assertLess(tile.index(">Dairy Services<"), tile.index('id="dairy-semen-count"'))
        self.assertLess(tile.index('id="dairy-semen-count"'), tile.index('id="dairy-semen-count-90"'))
        self.assertLess(tile.index(">Expected heifers<"), tile.index('id="dairy-semen-heifers"'))
        self.assertLess(tile.index('id="dairy-semen-heifers"'), tile.index('id="dairy-semen-heifers-90"'))
        self.assertLess(tile.index('id="dairy-semen-count-90"'), tile.index('id="dairy-semen-heifers"'))
        self.assertIn(">Dairy Services - 30 Days<", tile)
        self.assertIn(">Dairy Services<", tile)
        self.assertIn(">Expected heifers<", tile)
        self.assertNotIn("Dairy Semen - 30 Days", tile)
        self.assertNotIn(">Services<", tile)
        self.assertNotIn('id="dairy-semen-avg"', tile)
        self.assertIn("formatPriorAverage(data.count_90)", html)
        self.assertIn("formatPriorAverage(data.expected_heifers_90)", html)


if __name__ == "__main__":
    unittest.main()
