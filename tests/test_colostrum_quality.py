"""Colostrum Quality on Youngstock Health for ALH dairy calves and ALH beef."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

_fd, _DB_PATH = tempfile.mkstemp(prefix="colostrum-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.auth import create_user  # noqa: E402
from services.colostrum_quality import (  # noqa: E402
    apply_colostrum_quality,
    colostrum_quality_tiles,
    herd_summary_missing_colostrum_quality,
)
from services.database import AppSetting, HerdBirth, get_session, init_db  # noqa: E402
from services.events_common import build_home_herd_summary  # noqa: E402
from services.herd_birth_import import _clean_birth_dataframe, _dataframe_to_mappings  # noqa: E402
from services.home_tiles import stored_herd_summary  # noqa: E402

import app as dashboard  # noqa: E402

_TODAY = dt.date(2026, 12, 21)


class ColostrumImportTests(unittest.TestCase):
    def test_alhbourn_keeps_colbx_and_a_blank_stays_empty(self):
        raw = (
            "id,etag,bdat,cbrd,gndr,brthw,colbx,dreg,did,sid\n"
            "1,UK1,18/12/2026,1,F,40,22.5,UKD1,101,S1\n"
            "2,UK2,19/12/2026,1,F,41,,UKD2,102,S2\n"
            "3,UK3,20/12/2026,121,M,45,18,UKD3,103,S3\n"
        )
        frame = pd.read_csv(io.StringIO(raw), encoding="windows-1252", dayfirst=True)
        frame["Farm"] = "ALH"
        cleaned, dropped = _clean_birth_dataframe(frame)
        self.assertEqual(dropped, 0)
        self.assertIn("COLBX", cleaned.columns)
        rows = _dataframe_to_mappings(cleaned, dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc))
        by_calf = {row["cow_id"]: row for row in rows}
        self.assertEqual(by_calf["1"]["colbx"], 22.5)
        self.assertIsNone(by_calf["2"]["colbx"])
        self.assertEqual(by_calf["3"]["colbx"], 18.0)

    def test_a_birth_file_without_colbx_stores_no_value(self):
        raw = "id,etag,bdat,cbrd,gndr\n1,UK1,18/12/2026,1,F\n"
        frame = pd.read_csv(io.StringIO(raw), encoding="windows-1252", dayfirst=True)
        frame["Farm"] = "COF"
        cleaned, _dropped = _clean_birth_dataframe(frame)
        rows = _dataframe_to_mappings(cleaned, dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc))
        self.assertIsNone(rows[0]["colbx"])


class ColostrumAverageTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(HerdBirth).delete()
            db.query(AppSetting).filter(AppSetting.key.like("home.tiles.%")).delete(
                synchronize_session=False
            )

    def _birth(
        self,
        db,
        cow_id: str,
        days_ago: int,
        colbx: float | None,
        *,
        farm: str = "ALH",
        category: str = "Dairy",
        cbrd: int = 1,
        gndr: str = "F",
    ) -> None:
        db.add(
            HerdBirth(
                cow_id=cow_id,
                farm=farm,
                bdat=_TODAY - dt.timedelta(days=days_ago),
                colbx=colbx,
                category=category,
                cbrd=cbrd,
                gndr=gndr,
            )
        )

    def test_averages_colbx_over_7_days_and_30_days(self):
        with get_session() as db:
            self._birth(db, "d7a", 0, 20)
            self._birth(db, "d7b", 6, 24)
            self._birth(db, "d30", 7, 30)
            self._birth(db, "edge30", 29, 10)
            self._birth(db, "too-old", 30, 99)
            self._birth(db, "blank", 1, None)
            self._birth(db, "bnk-dairy", 2, 22, farm="BNK")
            self._birth(db, "beef", 1, 16, category="Beef", cbrd=121, gndr="M")
            self._birth(db, "bnk-beef", 3, 18, farm="BNK", category="Beef", cbrd=121, gndr="M")
            self._birth(db, "cof-dairy", 1, 40, farm="COF")
            db.flush()
            tiles = colostrum_quality_tiles(db, today=_TODAY)
        # Dairy 7-day: 20, 24, 22. 30-day also includes 30 and 10.
        self.assertEqual(tiles["calves"]["colostrum_quality"], 22.0)
        self.assertEqual(tiles["calves"]["colostrum_quality_avg_30"], 21.2)
        self.assertEqual(tiles["calves"]["colostrum_quality_count_7"], 3)
        self.assertEqual(tiles["calves"]["colostrum_quality_count_30"], 5)
        # Beef 7-day: 16 and 18. No older beef COLBX.
        self.assertEqual(tiles["beef"]["colostrum_quality"], 17.0)
        self.assertEqual(tiles["beef"]["colostrum_quality_avg_30"], 17.0)

    def test_no_stored_colbx_leaves_the_tile_empty(self):
        with get_session() as db:
            self._birth(db, "blank", 1, None)
            db.flush()
            tiles = colostrum_quality_tiles(db, today=_TODAY)
        self.assertIsNone(tiles["calves"]["colostrum_quality"])
        self.assertIsNone(tiles["calves"]["colostrum_quality_avg_30"])
        self.assertIsNone(tiles["beef"]["colostrum_quality"])
        self.assertIsNone(tiles["beef"]["colostrum_quality_avg_30"])
        self.assertIn("No COLBX stored", tiles["calves"]["colostrum_quality_title"])

    def test_home_summary_puts_the_tile_on_dairy_calves_and_alh_beef_only(self):
        today = dt.date.today()
        with get_session() as db:
            db.add(
                HerdBirth(
                    cow_id="dairy",
                    farm="ALH",
                    bdat=today - dt.timedelta(days=1),
                    colbx=21,
                    category="Dairy",
                    cbrd=1,
                    gndr="F",
                )
            )
            db.add(
                HerdBirth(
                    cow_id="beef",
                    farm="ALH",
                    bdat=today - dt.timedelta(days=1),
                    colbx=19,
                    category="Beef",
                    cbrd=121,
                    gndr="M",
                )
            )
            db.flush()
            summary = build_home_herd_summary(db)
        self.assertEqual(summary["calves"]["colostrum_quality"], 21.0)
        beef = {row["farm"]: row for row in summary["beef_calves"]}
        self.assertEqual(beef["ALH"]["colostrum_quality"], 19.0)
        for farm in ("COF", "SFR", "PRK"):
            self.assertNotIn("colostrum_quality", beef[farm])

    def test_a_saved_snapshot_without_colostrum_is_filled_once(self):
        saved = {
            "gut_upset_codes": "cof-gutups",
            "farms": [
                {
                    "farm": "ALH",
                    "retained_placenta_12_month": 0,
                    "discharge_12_month": 0,
                    "heifer_metritis_12_month": 0,
                    "pregnancy_rate": 32,
                    "pregnancy_rate_12_month": 31,
                    "pregnancy_rate_12_month_title": "12-month pregnancy rate",
                    "heat_detection": 69.33,
                    "heat_detection_title": (
                        "Average of the last 3 complete 21-day heat detection rates"
                    ),
                    "conception_rate": 41,
                    "services": 80,
                    "days_to_first_service": 72,
                    "days_open": 110,
                    "in_calf_100": 48,
                    "not_in_calf_200": 12,
                    "mortality": 2,
                    "mastitis": 3,
                    "tai_services": 0,
                    "cows": 400,
                    "mastitis_per_100": 18.2,
                    "mortality_pct": 0.5,
                }
            ],
            "youngstock": {
                "conception_rate": 55,
                "embryo_conception_rate": 48,
                "mortality": 1,
                "certs": 1,
                "scours": 1,
                "pneumonia": 1,
                "da": 0,
                "dlwg_6": 0.8,
                "dlwg_11": 0.7,
                "under_390": 1,
                "calved_in": 80,
                "calved_in_24_36": 75,
                "sensehub": 11,
                "animals": 30,
                "dnb_pct": 1.0,
            },
            "calves": {
                "scours": 4,
                "pneumonia": 2,
                "growth": 0.9,
                "unweighed": 0,
                "animals": 12,
                "sensehub": 11,
            },
            "beef_calves": [
                {
                    "farm": "ALH",
                    "scours": 1,
                    "pneumonia": 0,
                    "ave_days_on_farm": 60,
                    "ave_days_on_farm_prior": 70,
                }
            ],
            "dnb_heifers": [{"farm": "ALH", "dnb": 2, "animals": 10}],
        }
        with get_session() as db:
            db.add(
                HerdBirth(
                    cow_id="dairy",
                    farm="ALH",
                    bdat=dt.date.today() - dt.timedelta(days=1),
                    colbx=22,
                    category="Dairy",
                    cbrd=1,
                    gndr="F",
                )
            )
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(saved),
                    updated_at=dt.datetime.now(dt.timezone.utc),
                )
            )
        with (
            patch("services.home_tiles.build_home_herd_summary") as rebuild,
            patch(
                "services.colostrum_quality.colostrum_quality_tiles",
                wraps=colostrum_quality_tiles,
            ) as compute,
        ):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        rebuild.assert_not_called()
        self.assertEqual(compute.call_count, 1)
        self.assertEqual(first["calves"]["colostrum_quality"], 22.0)
        self.assertEqual(second["calves"]["colostrum_quality"], 22.0)
        self.assertEqual(first["calves"]["scours"], 4)

    def test_missing_check_matches_the_saved_shape(self):
        self.assertTrue(
            herd_summary_missing_colostrum_quality(
                {"calves": {"scours": 1}, "beef_calves": [{"farm": "ALH"}]}
            )
        )
        self.assertFalse(
            herd_summary_missing_colostrum_quality(
                {
                    "calves": {"colostrum_quality": None},
                    "beef_calves": [{"farm": "ALH", "colostrum_quality": None}],
                }
            )
        )


class ColostrumPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="colostrum@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )

    def test_youngstock_health_places_the_tile_after_mortality(self):
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": "colostrum@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        html = client.get("/").get_data(as_text=True)
        health = html.split('id="home-youngstock-health"', 1)[1].split("</section>", 1)[0]
        calves = health.split(">Dairy calves<", 1)[1].split(">Youngstock<", 1)[0]
        self.assertLess(
            calves.find('aria-label="Dairy calves Mortality"'),
            calves.find('aria-label="Dairy calves Colostrum Quality"'),
        )
        self.assertLess(
            calves.find('aria-label="Dairy calves Colostrum Quality"'),
            calves.find('aria-label="Dairy calves Scours"'),
        )
        self.assertIn("last 7 days", calves)
        self.assertIn("last 30 days", calves)
        self.assertIn('colostrum_quality: "colostrum_quality_avg_30"', html)
        beef = health.split(">Beef<", 1)[1]
        alh_title = beef.find('class="home-farm-label">ALH</h3>')
        alh_line = beef.rfind('class="home-farm-line"', 0, alh_title)
        cof_title = beef.find('class="home-farm-label">COF</h3>')
        alh = beef[alh_line:cof_title]
        self.assertLess(alh.find(">ALH - Mortality<"), alh.find(">ALH - Colostrum Quality<"))
        self.assertLess(alh.find(">ALH - Colostrum Quality<"), alh.find(">ALH - Scours<"))
        for code in ("COF", "SFR", "PRK"):
            self.assertNotIn(f"{code} - Colostrum Quality", health)
        young = health.split(">Youngstock<", 1)[1].split(">Beef<", 1)[0]
        self.assertNotIn("Colostrum Quality", young)


class ApplyColostrumTests(unittest.TestCase):
    def test_apply_does_not_add_the_tile_to_other_beef_farms(self):
        init_db()
        summary = {
            "calves": {},
            "beef_calves": [{"farm": "ALH"}, {"farm": "COF"}],
        }
        with get_session() as db:
            apply_colostrum_quality(db, summary, today=_TODAY)
        self.assertIn("colostrum_quality", summary["calves"])
        self.assertIn("colostrum_quality", summary["beef_calves"][0])
        self.assertNotIn("colostrum_quality", summary["beef_calves"][1])
