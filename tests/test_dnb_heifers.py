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
from services.dnb_heifers import is_dairy_heifer, is_dnb  # noqa: E402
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
                )
            )

    def test_counts_are_per_farm_and_bnk_is_with_alh(self):
        self._add("alh-1", "ALH")
        self._add("alh-2", "ALH", sbrd="J", rpro="open", rc=1)
        self._add("bnk-1", "BNK", sbrd="")
        self._add("cof-1", "COF", sbrd="HOLSTEIN")
        self._add("sfr-open", "SFR", rpro="BRED", rc=4)
        self._add("cow", "ALH", lact=2)
        self._add("bull", "ALH", rc=8, gender="Male")
        self._add("beef", "ALH", sbrd="AAX")
        self._add("blank-not-dnb", "PRK", sbrd=None, rpro="OPEN", rc=3)

        with get_session() as db:
            summary = build_home_herd_summary(db)
        rows = {row["farm"]: row for row in summary["dnb_heifers"]}

        self.assertEqual([row["farm"] for row in summary["dnb_heifers"]], ["ALH", "COF", "SFR", "PRK"])
        self.assertEqual(rows["ALH"]["dnb"], 3)
        self.assertEqual(rows["ALH"]["animals"], 3)
        self.assertEqual(rows["ALH"]["dnb_pct"], 100.0)
        self.assertNotIn("dnb_avg_30d_120", rows["ALH"])
        self.assertEqual(rows["COF"]["dnb"], 1)
        self.assertEqual(rows["COF"]["animals"], 1)
        self.assertEqual(rows["SFR"]["dnb"], 0)
        self.assertEqual(rows["SFR"]["animals"], 1)
        self.assertEqual(rows["SFR"]["dnb_pct"], 0.0)
        self.assertEqual(rows["PRK"]["dnb"], 0)
        self.assertEqual(rows["PRK"]["animals"], 1)
        self.assertEqual(rows["PRK"]["dnb_pct"], 0.0)
        self.assertIn("current herd file", rows["ALH"]["dnb_title"])

    def test_a_snapshot_without_dnb_tiles_is_rebuilt_once(self):
        old = {
            "farms": [{"farm": "ALH", "mastitis": 1}],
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
        self.assertEqual(second["dnb_heifers"][0]["dnb"], 22)


class DnbTileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.keeper = create_user(
            email="dnb-heifer-keeper@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )

    def test_youngstock_health_has_a_dnb_tile_per_farm(self):
        client = dashboard.app.test_client()
        self.assertEqual(
            client.post(
                "/login",
                data={"email": self.keeper.email, "password": "test-pass-123"},
            ).status_code,
            302,
        )
        html = client.get("/").get_data(as_text=True)
        young = html.split('id="home-youngstock-health"', 1)[1].split("</section>", 1)[0]
        self.assertIn(">DNB heifers<", young)
        self.assertIn("not a 3-month average", young)
        self.assertIn(">Current herd<", young)
        for code in ("ALH", "COF", "SFR", "PRK"):
            self.assertIn(
                f'data-scope="dnb-heifers" data-farm="{code}" data-metric="dnb"',
                young,
            )
            self.assertIn(f'aria-label="{code} dairy heifers DNB"', young)
            self.assertIn(f">{code} - DNB<", young)
        self.assertIn("dnbByFarm", html)
        self.assertNotIn("dnb_avg_30d_120", html)
