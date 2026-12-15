"""Youngstock Health counts dairy heifers who are do not breed."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="dnb-heifers-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.database import AppSetting, HerdInventory, get_session, init_db  # noqa: E402
from services.dnb_heifers import is_dairy_heifer, is_dnb, is_over_500_days  # noqa: E402
from services.events_common import build_home_herd_summary  # noqa: E402
from services.home_tiles import stored_herd_summary  # noqa: E402

import app as dashboard  # noqa: E402


class DnbRuleTests(unittest.TestCase):
    def test_dairy_heifer_is_lactation_0_female_dairy_sire(self):
        for breed in ("", "H", "HF", "HO", "HOLSTEIN", "J", "hf"):
            self.assertTrue(is_dairy_heifer(0, breed, 1, "Female"), breed)
        self.assertTrue(is_dairy_heifer(0.0, None, None, None))
        self.assertFalse(is_dairy_heifer(1, "HF", 1, "Female"))
        self.assertFalse(is_dairy_heifer(None, "HF", 1, "Female"))
        self.assertFalse(is_dairy_heifer(0, "HF", 8, "Male"))
        self.assertFalse(is_dairy_heifer(0, "HF", 1, "Male"))
        for breed in ("AA", "AAX", "HEX", "HE", "BEEF"):
            self.assertFalse(is_dairy_heifer(0, breed, 1, "Female"), breed)

    def test_dnb_is_no_bred_or_reproductive_code_1(self):
        self.assertTrue(is_dnb("NO BRED", 1))
        self.assertTrue(is_dnb(" no bred ", 4))
        self.assertTrue(is_dnb(None, 1))
        self.assertTrue(is_dnb(None, 1.0))
        self.assertFalse(is_dnb("BRED", 4))
        self.assertFalse(is_dnb("OPEN", 3))
        self.assertFalse(is_dnb("", None))

    def test_dnb_age_is_over_500_days(self):
        self.assertTrue(is_over_500_days(501))
        self.assertTrue(is_over_500_days(2000))
        self.assertTrue(is_over_500_days("501"))
        self.assertFalse(is_over_500_days(500))
        self.assertFalse(is_over_500_days(499))
        self.assertFalse(is_over_500_days(0))
        self.assertFalse(is_over_500_days(None))
        self.assertFalse(is_over_500_days(""))


class DnbCountTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(HerdInventory).delete()

    def _add(
        self,
        cow_id: str,
        farm: str,
        *,
        lact: float = 0,
        sbrd: str | None = "HF",
        rc: float | None = 1,
        gender: str = "Female",
        rpro: str | None = "NO BRED",
        aged: int | None = None,
    ) -> None:
        with get_session() as db:
            db.add(
                HerdInventory(
                    cow_id=cow_id,
                    farm=farm,
                    lact=lact,
                    sbrd=sbrd,
                    rc=rc,
                    gender=gender,
                    rpro=rpro,
                    aged=aged,
                )
            )

    def test_one_count_covers_the_youngstock_farms_and_bnk_is_with_alh(self):
        self._add("alh-1", "ALH", aged=501)
        self._add("alh-2", "ALH", sbrd="J", rpro="open", rc=1, aged=800)
        self._add("bnk-1", "BNK", sbrd="", aged=501)
        self._add("cof-1", "COF", sbrd="HOLSTEIN", aged=600)
        self._add("sfr-open", "SFR", rpro="BRED", rc=4, aged=200)
        self._add("cow", "ALH", lact=2, aged=2000)
        self._add("bull", "ALH", rc=8, gender="Male", aged=700)
        self._add("beef", "ALH", sbrd="AAX", aged=900)
        self._add("blank-not-dnb", "PRK", sbrd=None, rpro="OPEN", rc=3, aged=40)

        with get_session() as db:
            summary = build_home_herd_summary(db)
        young = summary["youngstock"]

        # ALH 3 (including BNK), COF 1, SFR 0 of 1, PRK 0 of 1.
        self.assertEqual(young["dnb"], 4)
        self.assertEqual(young["dnb_animals"], 6)
        self.assertEqual(young["dnb_pct"], 66.7)
        self.assertNotIn("dnb_avg_30d_120", young)
        self.assertNotIn("dnb_avg_30d_120_pct", young)
        self.assertNotIn("dnb_heifers", summary)
        self.assertIn("current herd file", young["dnb_title"])
        self.assertIn("over 500 days", young["dnb_title"])
        self.assertIn("Youngstock covers", young["dnb_title"])

    def test_only_heifers_over_500_days_are_counted(self):
        self._add("old", "ALH", aged=501)
        self._add("exact", "ALH", aged=500)
        self._add("young", "COF", aged=120)
        self._add("missing-age", "SFR")
        self._add("open-old", "PRK", rpro="OPEN", rc=3, aged=900)
        self._add("open-young", "BNK", rpro="BRED", rc=4, aged=40)
        self._add("old-cow", "ALH", lact=3, aged=1800)

        with get_session() as db:
            summary = build_home_herd_summary(db)
        young = summary["youngstock"]

        # One DNB heifer over 500 days. The other five dairy heifers stay in
        # the percentage base: DNB at 500 days, DNB under 500, DNB with no
        # age, and two who are not DNB.
        self.assertEqual(young["dnb"], 1)
        self.assertEqual(young["dnb_animals"], 6)
        self.assertEqual(young["dnb_pct"], 16.7)

    def test_a_snapshot_without_dnb_tiles_is_rebuilt_once(self):
        old = {
            "farms": [{"farm": "ALH", "mastitis": 1, "retained_placenta_12_month": 0}],
            "youngstock": {
                "mortality": 1,
                "certs": 0,
                "scours": 0,
                "pneumonia": 0,
                "da": 0,
                "dlwg_6": 0.8,
                "dlwg_11": 0.7,
                "under_390": 0,
            },
            "calves": {"growth": 0.9, "unweighed": 0},
            "beef_calves": [],
        }
        rebuilt = {
            **old,
            "youngstock": {
                **old["youngstock"],
                "embryo_conception_rate": 48,
                "calved_in": 80,
                "calved_in_24_36": 75,
                "sensehub": None,
            },
            "dnb_heifers": [{"farm": "ALH", "dnb": 22, "animals": 40}],
        }
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        mock = Mock(return_value=rebuilt)
        with patch("services.home_tiles.build_home_herd_summary", mock):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        self.assertEqual(mock.call_count, 1)
        self.assertEqual(first["dnb_heifers"][0]["dnb"], 22)
        self.assertEqual(first["dnb_heifers"][0]["dnb_pct"], 55.0)
        self.assertEqual(first["youngstock"]["dnb"], 22)
        self.assertEqual(first["youngstock"]["dnb_animals"], 40)
        self.assertEqual(first["youngstock"]["dnb_pct"], 55.0)
        self.assertNotIn("dnb_avg_30d_120", first["youngstock"])
        self.assertEqual(second["youngstock"]["dnb"], 22)

    def test_a_dnb_count_from_before_the_age_rule_is_rebuilt_once(self):
        old = {
            "farms": [{"farm": "ALH", "mastitis": 1, "retained_placenta_12_month": 0}],
            "youngstock": {
                "mortality": 1,
                "certs": 0,
                "scours": 0,
                "pneumonia": 0,
                "da": 0,
                "dlwg_6": 0.8,
                "dlwg_11": 0.7,
                "under_390": 0,
                "embryo_conception_rate": 48,
                "dnb": 9,
                "dnb_animals": 10,
                "dnb_title": (
                    "Dairy heifers in the current herd file who are do not breed: "
                    "lactation 0, female, dairy sire."
                ),
            },
            "calves": {"growth": 0.9, "unweighed": 0},
            "beef_calves": [],
            "dnb_heifers": [],
        }
        rebuilt = {
            **old,
            "youngstock": {
                **old["youngstock"],
                "dnb": 3,
                "dnb_animals": 10,
                "dnb_title": (
                    "Dairy heifers in the current herd file who are do not breed "
                    "and over 500 days of age."
                ),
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
                    updated_at=datetime.now(timezone.utc),
                )
            )
        mock = Mock(return_value=rebuilt)
        try:
            with patch("services.home_tiles.build_home_herd_summary", mock):
                with get_session() as db:
                    first = stored_herd_summary(db)
                    second = stored_herd_summary(db)
            self.assertEqual(mock.call_count, 1)
            self.assertEqual(first["youngstock"]["dnb"], 3)
            self.assertEqual(second["youngstock"]["dnb"], 3)
            self.assertIn("500", second["youngstock"]["dnb_title"])
        finally:
            with get_session() as db:
                db.query(AppSetting).filter(AppSetting.key == "home.tiles.herd_summary").delete()


class DnbTileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.keeper = create_user(
            email="dnb-heifer-keeper@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )

    def test_youngstock_health_has_one_dnb_tile(self):
        client = dashboard.app.test_client()
        self.assertEqual(
            client.post(
                "/login",
                data={"email": self.keeper.email, "password": "test-pass-123"},
            ).status_code,
            302,
        )
        html = client.get("/").get_data(as_text=True)
        health = html.split('id="home-youngstock-health"', 1)[1].split("</section>", 1)[0]
        young = health.split(">Youngstock<", 1)[1].split(">Beef<", 1)[0]
        self.assertEqual(health.count('data-metric="dnb"'), 1)
        self.assertIn(
            'data-scope="youngstock" data-metric="dnb" data-health-figures="1" aria-label="Youngstock DNB heifers"',
            young,
        )
        self.assertIn(">DNB heifers<", young)
        self.assertIn("over 500 days of age", young)
        self.assertIn("not a 3-month average", young)
        self.assertIn(">Current herd<", young)
        self.assertIn('aria-label="Youngstock Mortality"', young)
        self.assertIn('aria-label="Youngstock Under 390 kg"', young)
        self.assertNotIn('data-scope="dnb-heifers"', health)
        self.assertNotIn("dnbByFarm", html)
        self.assertNotIn("dnb_avg_30d_120", html)
        for code in ("ALH", "COF", "SFR", "PRK"):
            self.assertNotIn(f'aria-label="{code} dairy heifers DNB"', health)
            self.assertNotIn(f">{code} - DNB<", health)
