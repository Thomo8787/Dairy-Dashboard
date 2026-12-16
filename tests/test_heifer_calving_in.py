"""Youngstock Health shows one calved-in percent for dairy heifer calves.

The main figure is calves born 24 to 27 months ago. The figure underneath
is calves born 24 to 36 months ago. Both are the percent who have calved
into the herd, are in calf now, or are served and not yet scanned. The
tile is always a percent.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="calved-in-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.database import (  # noqa: E402
    AppSetting,
    CowEvent,
    HerdBirth,
    HerdInventory,
    get_session,
    init_db,
)
from services.events_common import build_home_herd_summary  # noqa: E402
from services.heifer_calving_in import (  # noqa: E402
    calved_in_tile,
    calved_in_windows,
    subtract_months,
)
from services.home_tiles import stored_herd_summary  # noqa: E402

import app as dashboard  # noqa: E402

TODAY = dt.date(2026, 12, 14)
# 24 to 27 months before 14 Dec 2026: 14 Sep 2024 to 14 Dec 2024.
# 24 to 36 months before 14 Dec 2026: 14 Dec 2023 to 14 Dec 2024.


class WindowTests(unittest.TestCase):
    def test_calendar_months_include_both_ends_and_clamp_the_day(self):
        self.assertEqual(subtract_months(dt.date(2024, 3, 31), 1), dt.date(2024, 2, 29))
        self.assertEqual(subtract_months(dt.date(2025, 3, 31), 1), dt.date(2025, 2, 28))
        self.assertEqual(subtract_months(TODAY, 24), dt.date(2024, 12, 14))
        self.assertEqual(subtract_months(TODAY, 27), dt.date(2024, 9, 14))
        self.assertEqual(subtract_months(TODAY, 36), dt.date(2023, 12, 14))

        windows = calved_in_windows(TODAY)
        self.assertEqual(windows["recent_from"], dt.date(2024, 9, 14))
        self.assertEqual(windows["recent_to"], dt.date(2024, 12, 14))
        self.assertEqual(windows["wide_from"], dt.date(2023, 12, 14))
        self.assertEqual(windows["wide_to"], dt.date(2024, 12, 14))
        self.assertLessEqual(windows["wide_from"], windows["recent_from"])
        self.assertEqual(windows["recent_to"], windows["wide_to"])


class CalvedInCountTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(HerdBirth).delete()
            db.query(CowEvent).delete()
            db.query(HerdInventory).delete()

    def _birth(
        self,
        cow_id: str,
        born: dt.date,
        *,
        farm: str = "ALH",
        etag: str | None = None,
        cbrd: int = 1,
        gndr: str = "F",
    ) -> None:
        with get_session() as db:
            db.add(
                HerdBirth(
                    cow_id=cow_id,
                    etag=etag,
                    bdat=born,
                    cbrd=cbrd,
                    gndr=gndr,
                    farm=farm,
                )
            )

    def _fresh(
        self,
        cow_id: str,
        day: dt.date,
        *,
        farm: str = "ALH",
        etag: str | None = None,
        lact: int = 1,
        remark: str = "OK",
        fdat: dt.date | None = None,
        event: str = "FRESH",
        bdat: dt.date | None = None,
    ) -> None:
        with get_session() as db:
            db.add(
                CowEvent(
                    cow_id=cow_id,
                    etag=etag,
                    bdat=bdat,
                    event=event,
                    event_date=day,
                    fdat=day if fdat is None else fdat,
                    lact=lact,
                    remark=remark,
                    farm=farm,
                )
            )

    def _inventory(
        self,
        cow_id: str,
        born: dt.date,
        *,
        farm: str = "ALH",
        etag: str | None = None,
        lact: float = 0,
        sbrd: str | None = "HF",
        rc: float | None = 3,
        gender: str = "Female",
        fdat: dt.date | None = None,
    ) -> None:
        with get_session() as db:
            db.add(
                HerdInventory(
                    cow_id=cow_id,
                    etag=etag,
                    bdat=born,
                    farm=farm,
                    lact=lact,
                    sbrd=sbrd,
                    rc=rc,
                    gender=gender,
                    fdat=fdat,
                )
            )

    def test_percent_uses_calved_or_in_calf_and_keeps_leavers(self):
        # Both windows. Real first calving, now lactation 1.
        self._birth("1", dt.date(2024, 12, 14), etag="UK1")
        self._birth("1b", dt.date(2024, 12, 14), etag="UK1", farm="BNK")
        self._fresh("1", dt.date(2026, 6, 1), etag="UK1")
        self._inventory("1", dt.date(2024, 12, 14), etag="UK1", lact=1, rc=2, fdat=dt.date(2026, 6, 1))

        # Both windows. In calf, has not calved. Exact 27-month edge.
        self._birth("2", dt.date(2024, 9, 14), etag="UK2")
        self._inventory("2", dt.date(2024, 9, 14), etag="UK2", lact=0, rc=5)

        # Both windows. Left before calving. Not a success, still counted.
        self._birth("3", dt.date(2024, 10, 1), etag="UK3")

        # Wide only. One day older than 27 months, and she calved.
        self._birth("4", dt.date(2024, 9, 13), etag="UK4")
        self._fresh("4", dt.date(2026, 5, 1), etag="UK4")

        # Wide only. Exact 36-month edge. Left, not in calf.
        self._birth("5", dt.date(2023, 12, 14), etag="UK5")

        # Outside both windows.
        self._birth("old", dt.date(2023, 12, 13), etag="UKOLD")
        self._fresh("old", dt.date(2026, 1, 1), etag="UKOLD")
        self._birth("young", dt.date(2024, 12, 15), etag="UKYOUNG")
        self._fresh("young", dt.date(2026, 8, 1), etag="UKYOUNG")

        # Not a dairy heifer calf.
        self._birth("bull", dt.date(2024, 11, 1), etag="UKBULL", gndr="M")
        self._birth("beef", dt.date(2024, 11, 2), etag="UKBEEF", cbrd=105)
        self._birth("beefsire", dt.date(2024, 11, 3), etag="UKAA")
        self._inventory("beefsire", dt.date(2024, 11, 3), etag="UKAA", sbrd="AAX", rc=5)
        self._birth("coded-bull", dt.date(2024, 10, 24), etag="UKRC8")
        self._inventory("coded-bull", dt.date(2024, 10, 24), etag="UKRC8", rc=8, gender="Male")

        # An abort that started lactation 1 is a calving.
        self._birth("abort", dt.date(2024, 11, 4), etag="UKABORT")
        self._fresh("abort", dt.date(2025, 6, 1), etag="UKABORT", remark="200 DAYS")
        self._inventory(
            "abort",
            dt.date(2024, 11, 4),
            etag="UKABORT",
            lact=1,
            rc=4,
            fdat=dt.date(2025, 6, 1),
        )

        # Abort, then in calf now. Success because she is in calf.
        self._birth("abort-preg", dt.date(2024, 11, 5), etag="UKAP")
        self._fresh("abort-preg", dt.date(2025, 7, 1), etag="UKAP", remark="180 DAYS")
        self._inventory(
            "abort-preg",
            dt.date(2024, 11, 5),
            etag="UKAP",
            lact=1,
            rc=5,
            fdat=dt.date(2025, 7, 1),
        )

        # Born on BNK, calved on ALH. One animal. Ear tag spaces still match.
        self._birth("50", dt.date(2024, 10, 15), farm="BNK", etag="UKX")
        self._fresh("99", dt.date(2026, 4, 1), farm="ALH", etag="UK X")

        # Jersey, still open. Counted, not a success.
        self._birth("jersey", dt.date(2024, 10, 20), etag="UKJ")
        self._inventory("jersey", dt.date(2024, 10, 20), etag="UKJ", sbrd="J", rc=3)

        # Blank sire breed is dairy. Reproductive code 6 is in calf.
        self._birth("blank", dt.date(2024, 10, 21), etag="UKBLANK")
        self._inventory("blank", dt.date(2024, 10, 21), etag="UKBLANK", sbrd=None, rc=6)

        # Calved, then left the herd.
        self._birth("sold", dt.date(2024, 10, 22), etag="UKSOLD")
        self._fresh("sold", dt.date(2026, 3, 1), etag="UKSOLD")

        # Fresh date on the herd file, no fresh line (she calved on another farm).
        self._birth("moved", dt.date(2024, 10, 23), etag="UKMOVE")
        self._inventory(
            "moved",
            dt.date(2024, 10, 23),
            etag="UKMOVE",
            lact=2,
            rc=2,
            fdat=dt.date(2026, 2, 1),
        )

        with get_session() as db:
            tile = calved_in_tile(db, TODAY)

        # Recent: 8 successes of 10. Wide adds the 13 Sep 2024 calving and
        # the 14 Dec 2023 leaver: 9 of 12.
        self.assertEqual(tile["calved_in_born"], 10)
        self.assertEqual(tile["calved_in_ok"], 8)
        self.assertEqual(tile["calved_in"], 80.0)
        self.assertEqual(tile["calved_in_24_36_born"], 12)
        self.assertEqual(tile["calved_in_24_36_ok"], 9)
        self.assertEqual(tile["calved_in_24_36"], 75.0)
        self.assertEqual(tile["calved_in_from"], "2024-09-14")
        self.assertEqual(tile["calved_in_to"], "2024-12-14")
        self.assertEqual(tile["calved_in_24_36_from"], "2023-12-14")
        self.assertEqual(tile["calved_in_24_36_to"], "2024-12-14")
        self.assertIn("14 Sep 2024 to 14 Dec 2024", tile["calved_in_title"])
        self.assertIn("24 to 27 months before 14 Dec 2026", tile["calved_in_title"])
        self.assertIn("8 of 10", tile["calved_in_title"])
        self.assertIn("served and not yet scanned", tile["calved_in_title"])
        self.assertIn("abort that started her first lactation", tile["calved_in_title"])
        self.assertIn("14 Dec 2023 to 14 Dec 2024", tile["calved_in_24_36_title"])
        self.assertIn("24 to 36 months before 14 Dec 2026", tile["calved_in_24_36_title"])
        self.assertIn("9 of 12", tile["calved_in_24_36_title"])
        self.assertNotIn("calved_in_status", tile)
        self.assertNotIn("calved_in_avg_30d_120", tile)

    def test_a_calving_on_any_farm_counts_once(self):
        # Reared at COF. Her birth row has no ear tag; COF's sale line does.
        # She calved at ALH under a new cow ID. BNK also holds her birth.
        cof = dt.date(2024, 10, 2)
        self._birth("4255", cof, farm="COF")
        self._fresh("4255", dt.date(2025, 9, 1), farm="COF", etag="UK123456704255",
                    event="SOLD", lact=0, bdat=cof)
        self._birth("6120", cof, farm="BNK", etag="UK123456704255")
        self._fresh("6120", dt.date(2026, 8, 3), farm="ALH", etag="UK123456704255", bdat=cof)

        # Reared at SFR with a digits-only tag. Calved at BNK as UK....
        self._birth("812", dt.date(2024, 10, 9), farm="SFR", etag="123456700812")
        self._fresh("9812", dt.date(2026, 9, 1), farm="BNK", etag="UK123456700812")

        # Reared at PRK with zeros after the country letters.
        self._birth("77", dt.date(2024, 11, 1), farm="PRK", etag="UK0012345 600077")
        self._fresh("6177", dt.date(2026, 9, 9), farm="ALH", etag="UK12345600077")

        # Untagged on both farms of the same DairyComp: the ALH herd file
        # gives the tag for her BNK cow ID and birth date.
        prk = dt.date(2024, 11, 2)
        self._birth("55", prk, farm="BNK")
        self._inventory("55", prk, farm="BNK", etag="UK555", lact=1, rc=2,
                        fdat=dt.date(2026, 10, 1))

        with get_session() as db:
            tile = calved_in_tile(db, TODAY)
        self.assertEqual(tile["calved_in_born"], 4)
        self.assertEqual(tile["calved_in_ok"], 4)

    def test_served_and_not_yet_scanned_is_a_success(self):
        born = dt.date(2024, 11, 10)
        # Served, no check since. Success.
        self._birth("s1", born, etag="UKS1")
        self._inventory("s1", born, etag="UKS1", rc=4)
        self._fresh("s1", dt.date(2026, 11, 20), etag="UKS1", event="BRED", lact=0)

        # Checked open, served again, not checked since. Success.
        self._birth("s2", born, etag="UKS2")
        self._inventory("s2", born, etag="UKS2", rc=4)
        self._fresh("s2", dt.date(2026, 9, 1), etag="UKS2", event="BRED", lact=0)
        self._fresh("s2", dt.date(2026, 10, 5), etag="UKS2", event="OPEN", lact=0)
        self._fresh("s2", dt.date(2026, 10, 5), etag="UKS2", event="BRED", lact=0)

        # Served, then checked open. Not a success.
        self._birth("s3", born, etag="UKS3")
        self._inventory("s3", born, etag="UKS3", rc=3)
        self._fresh("s3", dt.date(2026, 9, 1), etag="UKS3", event="BRED", lact=0)
        self._fresh("s3", dt.date(2026, 10, 5), etag="UKS3", event="OPEN", lact=0)

        # Served on another farm under another ID, still unscanned. Success.
        self._birth("s4", born, farm="COF", etag="UKS4")
        self._inventory("8004", born, farm="ALH", etag="UK S4", rc=4)
        self._fresh("8004", dt.date(2026, 11, 1), farm="ALH", etag="UKS4", event="BRED", lact=0)

        # Served, unscanned, then sold. Leavers stay not a success.
        self._birth("s5", born, etag="UKS5")
        self._fresh("s5", dt.date(2026, 10, 1), etag="UKS5", event="BRED", lact=0)

        # Never served. Not a success.
        self._birth("s6", born, etag="UKS6")
        self._inventory("s6", born, etag="UKS6", rc=0)

        # An early abort in lactation 0 is not a calving.
        self._birth("s7", born, etag="UKS7")
        self._inventory("s7", born, etag="UKS7", rc=3)
        self._fresh("s7", dt.date(2026, 6, 1), etag="UKS7", event="ABORT", lact=0,
                    fdat=None)

        with get_session() as db:
            tile = calved_in_tile(db, TODAY)
        self.assertEqual(tile["calved_in_born"], 7)
        self.assertEqual(tile["calved_in_ok"], 3)

    def test_a_reused_cow_id_is_not_the_calf(self):
        # Both left unbred. ALH gave 300 to a beef-sired heifer and 301 to an
        # older cow who calved. Neither changes the calf's result.
        self._birth("300", dt.date(2024, 11, 5), etag="UK100000000300")
        self._inventory("300", dt.date(2026, 6, 1), etag="UK999999990300", sbrd="AAX", rc=0)
        self._birth("301", dt.date(2024, 11, 6), etag="UK100000000301")
        self._fresh("301", dt.date(2026, 2, 2), etag="UK888888880301", lact=3,
                    bdat=dt.date(2021, 3, 3))
        # Untagged birth, untagged later animal on the same ID, other birth date.
        self._birth("302", dt.date(2024, 11, 7))
        self._fresh("302", dt.date(2026, 3, 3), lact=2, bdat=dt.date(2022, 1, 1))

        with get_session() as db:
            tile = calved_in_tile(db, TODAY)
        self.assertEqual(tile["calved_in_born"], 3)
        self.assertEqual(tile["calved_in_ok"], 0)

    def test_no_calves_has_no_percent(self):
        with get_session() as db:
            tile = calved_in_tile(db, TODAY)
        self.assertIsNone(tile["calved_in"])
        self.assertIsNone(tile["calved_in_24_36"])
        self.assertEqual(tile["calved_in_born"], 0)
        self.assertEqual(tile["calved_in_24_36_born"], 0)
        self.assertIn("No dairy heifer calves", tile["calved_in_title"])

    def test_home_summary_keeps_one_herd_wide_percent(self):
        today = dt.date.today()
        windows = calved_in_windows(today)
        self._birth("edge", windows["recent_to"], etag="UKEDGE")
        self._fresh("edge", today - dt.timedelta(days=30), etag="UKEDGE")
        with get_session() as db:
            young = build_home_herd_summary(db)["youngstock"]
        self.assertEqual(young["calved_in"], 100.0)
        self.assertEqual(young["calved_in_24_36"], 100.0)
        self.assertEqual(young["calved_in_from"], windows["recent_from"].isoformat())
        self.assertEqual(young["calved_in_to"], windows["recent_to"].isoformat())
        self.assertEqual(young["calved_in_24_36_from"], windows["wide_from"].isoformat())
        self.assertEqual(young["calved_in_24_36_to"], windows["wide_to"].isoformat())
        self.assertNotIn("calved_in_pct", young)
        self.assertNotIn("calved_in_status", young)


class CalvedInSnapshotTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(AppSetting).filter(AppSetting.key == "home.tiles.herd_summary").delete()

    def test_a_snapshot_without_the_percent_is_rebuilt_once(self):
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
                "embryo_conception_rate": 48,
                "dnb": 1,
                "dnb_avg_30d_120": 0.3,
                "dnb_title": "Heifers assigned DNB ... the DNB event",
            },
            "calves": {"growth": 0.9, "unweighed": 0},
            "beef_calves": [],
            "dnb_heifers": [],
        }
        rebuilt = {
            **old,
            "youngstock": {
                **old["youngstock"],
                "calved_in": 70.0,
                "calved_in_24_36": 66.7,
                "sensehub": None,
            },
        }
        with get_session() as db:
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
        self.assertEqual(first["youngstock"]["calved_in"], 70.0)
        self.assertEqual(first["youngstock"]["calved_in_24_36"], 66.7)
        self.assertEqual(second["youngstock"]["calved_in"], 70.0)


class CalvedInTileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.keeper = create_user(
            email="calved-in-keeper@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )

    def test_youngstock_health_has_one_always_percent_tile(self):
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
        self.assertEqual(health.count('data-metric="calved_in"'), 1)
        self.assertEqual(young.count('data-metric="calved_in"'), 1)
        self.assertIn(
            'data-scope="youngstock" data-metric="calved_in" data-always-percent="1" '
            'data-suffix="%" data-decimals="1" aria-label="Youngstock calved into the herd"',
            young,
        )
        self.assertNotIn('data-metric="calved_in" data-health-figures="1"', young)
        self.assertNotIn("data-health-figures", young.split('data-metric="calved_in"', 1)[1].split("</a>", 1)[0])
        self.assertIn(">Calved in<", young)
        self.assertIn("24 to 27 months ago", young)
        self.assertIn("24 to 36 months ago", young)
        self.assertIn('calved_in: "calved_in_24_36"', html)
        self.assertIn('tile.dataset.alwaysPercent === "1"', html)
        for code in ("ALH", "COF", "SFR", "PRK", "BNK"):
            self.assertNotIn(f'aria-label="{code} calved into the herd"', health)
            self.assertNotIn(f">{code} - Calved in<", health)


if __name__ == "__main__":
    unittest.main()
