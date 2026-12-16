"""Youngstock embryo conception uses the heifer conception-rate rule.

A service counts when the BRED technician is 12 or the breeding code is T.
Breed code is DairyComp's one-letter breeding code, events column B
(cow_events.b). Technician is the events Technician column
(cow_events.technician). The top figure is the last 30 days of the heifer
PD window. The figure underneath is the 90 days before that.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="embryo-conception-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.database import AppSetting, CowEvent, HerdInventory, get_session, init_db  # noqa: E402
from services.events_common import _build_fertility_outcomes, _build_youngstock_fertility  # noqa: E402
from services.home_tiles import stored_herd_summary  # noqa: E402

import app as dashboard  # noqa: E402

TODAY = dt.date(2026, 6, 15)
# No main heifer PD, so the window ends 33 days before today.
# Recent: 13 Apr 2026–13 May 2026. Prior: 13 Jan 2026–12 Apr 2026.


def _event(db, cow_id: str, event: str, day: dt.date, **kwargs) -> None:
    db.add(
        CowEvent(
            cow_id=cow_id,
            event=event,
            event_date=day,
            lact=kwargs.get("lact", 0),
            farm="ALH",
            technician=kwargs.get("technician"),
            b=kwargs.get("breed_code"),
        )
    )


def _served(db, cow_id: str, day: dt.date, *, technician=None, breed_code=None, outcome=None, lact=0) -> None:
    _event(db, cow_id, "BRED", day, technician=technician, breed_code=breed_code, lact=lact)
    if outcome == "preg":
        _event(db, cow_id, "PREG", day + dt.timedelta(days=21), lact=lact)
    elif outcome == "open":
        _event(db, cow_id, "OPEN", day + dt.timedelta(days=21), lact=lact)
    elif outcome == "abort":
        _event(db, cow_id, "PREG", day + dt.timedelta(days=21), lact=lact)
        _event(db, cow_id, "ABORT", day + dt.timedelta(days=40), lact=lact)


class EmbryoConceptionTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdInventory).delete()

    def _young(self, today: dt.date = TODAY):
        with get_session() as db:
            return _build_youngstock_fertility(db, ["ALH"], today)

    def test_same_windows_and_pregnancy_rule_for_technician_12_or_breed_code_t(self):
        with get_session() as db:
            _served(db, "edge-start", dt.date(2026, 4, 13), technician="12", outcome="preg")
            _served(db, "edge-end", dt.date(2026, 5, 13), technician="5", breed_code="t", outcome="preg")
            _served(db, "both", dt.date(2026, 4, 20), technician=" 12 ", breed_code="T", outcome="preg")
            _served(db, "open", dt.date(2026, 4, 25), technician="12", outcome="open")
            _served(db, "unchecked", dt.date(2026, 5, 1), breed_code="T")
            _served(db, "ai", dt.date(2026, 4, 28), technician="11", breed_code="S", outcome="preg")
            _served(db, "et-word", dt.date(2026, 4, 22), breed_code="ET", outcome="preg")
            _served(db, "tech-120", dt.date(2026, 4, 23), technician="120", outcome="preg")
            _served(db, "same-day", dt.date(2026, 5, 5), technician="3", breed_code="S", outcome="preg")
            _event(db, "same-day", "BRED", dt.date(2026, 5, 5), breed_code="T")
            _served(db, "aborted", dt.date(2026, 4, 18), technician="12", outcome="abort")
            _served(db, "prior-hit", dt.date(2026, 1, 13), technician="12", outcome="preg")
            _served(db, "prior-miss", dt.date(2026, 4, 12), breed_code="T", outcome="open")
            _served(db, "prior-ai", dt.date(2026, 2, 1), technician="1", breed_code="A", outcome="preg")
            _served(db, "too-old", dt.date(2026, 1, 12), technician="12", outcome="preg")
            _served(db, "too-new", dt.date(2026, 5, 14), technician="12", outcome="preg")
            _served(db, "cow", dt.date(2026, 4, 20), technician="12", outcome="preg", lact=1)

        young = self._young()
        # Embryo recent: 5 pregnancies / 7 services. Prior: 1 / 2.
        self.assertEqual(young["embryo_conception_rate"], 71)
        self.assertEqual(young["embryo_conception_rate_avg_120"], 50)
        self.assertEqual(young["embryo_conception_rate_status"], "green")
        # The heifer conception tile still counts every service in those windows.
        self.assertEqual(young["conception_rate"], 80)
        self.assertEqual(young["conception_rate_avg_120"], 67)
        self.assertIn("13 Apr 2026", young["embryo_conception_rate_title"])
        self.assertIn("13 May 2026", young["embryo_conception_rate_title"])
        self.assertIn("technician 12 or breed code T", young["embryo_conception_rate_title"])
        self.assertIn("13 Jan 2026", young["embryo_conception_rate_avg_120_title"])
        self.assertIn("12 Apr 2026", young["embryo_conception_rate_avg_120_title"])
        with get_session() as db:
            cows = _build_fertility_outcomes(db, ["ALH"], TODAY)
        self.assertNotIn("embryo_conception_rate", cows["ALH"])

    def test_days_carried_calf_counts_as_a_pregnancy_for_an_embryo_service(self):
        with get_session() as db:
            _served(db, "embryo", dt.date(2026, 4, 20), technician="12")
            _served(db, "ai", dt.date(2026, 4, 22), technician="4")
            db.add(
                HerdInventory(
                    cow_id="embryo",
                    farm="ALH",
                    lact=0,
                    rc=5,
                    dcc=(TODAY - dt.date(2026, 4, 20)).days,
                )
            )
        young = self._young()
        self.assertEqual(young["conception_rate"], 50)
        self.assertEqual(young["embryo_conception_rate"], 100)
        self.assertIsNone(young["embryo_conception_rate_avg_120"])
        self.assertEqual(young["embryo_conception_rate_status"], "unknown")

    def test_the_last_main_heifer_pd_sets_both_tiles_windows(self):
        with get_session() as db:
            for index in range(11):
                _event(db, f"pd-{index}", "OPEN", dt.date(2026, 5, 20))
            # Inside the no-PD window, after the PD window.
            _served(db, "late", dt.date(2026, 5, 1), technician="12", outcome="preg")
            # Inside the PD window.
            _served(db, "kept", dt.date(2026, 4, 1), breed_code="T", outcome="preg")
        young = self._young()
        self.assertEqual(young["embryo_conception_rate"], 100)
        self.assertEqual(young["conception_rate"], 100)
        self.assertIsNone(young["embryo_conception_rate_avg_120"])
        self.assertIn("18 Mar 2026", young["embryo_conception_rate_title"])
        self.assertIn("17 Apr 2026", young["embryo_conception_rate_title"])
        self.assertIn("20 May 2026", young["embryo_conception_rate_title"])
        self.assertIn("18 Mar 2026", young["conception_rate_title"])
        self.assertIn("17 Apr 2026", young["conception_rate_title"])


class EmbryoTileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.keeper = create_user(
            email="embryo-conception@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )

    def test_the_tile_is_in_the_youngstock_fertility_row(self):
        client = dashboard.app.test_client()
        self.assertEqual(
            client.post(
                "/login",
                data={"email": self.keeper.email, "password": "test-pass-123"},
            ).status_code,
            302,
        )
        html = client.get("/").get_data(as_text=True)
        self.assertEqual(html.count('data-metric="embryo_conception_rate"'), 1)
        fertility = html.split('id="home-fertility"', 1)[1].split('id="home-health"', 1)[0]
        cows, young = fertility.split(">Youngstock<", 1)
        self.assertNotIn("embryo_conception_rate", cows)
        self.assertEqual(young.count('data-metric="embryo_conception_rate"'), 1)
        tile = young.split('data-metric="embryo_conception_rate"', 1)[1].split("</a>", 1)[0]
        self.assertIn('data-scope="youngstock"', young.split('data-metric="embryo_conception_rate"', 1)[0][-80:])
        self.assertIn('data-suffix="%"', tile)
        self.assertIn("Embryo conception rate", tile)
        self.assertIn("widget-title", tile)
        self.assertIn("widget-sub", tile)
        self.assertIn('aria-label="Youngstock embryo conception rate"', young)
        self.assertIn('embryo_conception_rate: "embryo_conception_rate_avg_120"', html)

    def test_a_snapshot_without_the_rate_is_rebuilt_once(self):
        old = {
            "farms": [{"farm": "ALH", "mastitis": 1, "retained_placenta_12_month": 0, "discharge_12_month": 0}],
            "youngstock": {
                "mortality": 1,
                "certs": 0,
                "scours": 0,
                "pneumonia": 0,
                "da": 0,
                "dlwg_6": 0.8,
                "dlwg_11": 0.7,
                "under_390": 0,
                "dnb": 1,
                "conception_rate": 40,
            },
            "calves": {"growth": 0.9, "unweighed": 0},
            "beef_calves": [],
            "dnb_heifers": [],
        }
        rebuilt = {
            **old,
            "youngstock": {
                **old["youngstock"],
                "embryo_conception_rate": 61,
                "dnb_avg_30d_120": 0.3,
                "dnb_title": "Heifers assigned DNB ... the DNB event",
                "calved_in": 80,
                "calved_in_24_36": 75,
                "sensehub": None,
            },
        }
        with get_session() as db:
            db.query(AppSetting).filter(AppSetting.key == "home.tiles.herd_summary").delete()
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(old),
                    updated_at=dt.datetime.now(dt.timezone.utc),
                )
            )
        mock = Mock(return_value=rebuilt)
        with patch("services.home_tiles.build_home_herd_summary", mock):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        self.assertEqual(mock.call_count, 1)
        self.assertEqual(first["youngstock"]["embryo_conception_rate"], 61)
        self.assertEqual(second["youngstock"]["embryo_conception_rate"], 61)
        self.assertEqual(second["youngstock"]["conception_rate"], 40)


if __name__ == "__main__":
    unittest.main()
