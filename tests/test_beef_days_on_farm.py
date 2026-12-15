"""Ave Days on Farm on each Beef farm line of Youngstock Health."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="beef-days-on-farm-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.beef_days_on_farm import (  # noqa: E402
    beef_days_on_farm,
    herd_summary_missing_beef_days_on_farm,
)
from services.database import CowEvent, HerdInventory, get_session, init_db  # noqa: E402
from services.events_common import BEEF_CALF_FARMS, build_home_herd_summary  # noqa: E402


class BeefDaysOnFarmTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdInventory).delete()

    def _sold(
        self,
        db,
        cow_id: str | None,
        *,
        age_days: int,
        days_ago: int,
        farm: str = "ALH",
        cbrd: int | None = 121,
        gndr: str | None = "M",
        lact: int = 0,
        event: str = "SOLD",
        etag: str | None = None,
    ) -> None:
        sold = self.today - dt.timedelta(days=days_ago)
        db.add(
            CowEvent(
                cow_id=cow_id,
                etag=etag,
                event=event,
                event_date=sold,
                bdat=sold - dt.timedelta(days=age_days),
                lact=lact,
                farm=farm,
                cbrd=cbrd,
                gndr=gndr,
            )
        )

    def _seed(self, db) -> None:
        # ALH last 30 days: 50 and 70, including BNK beef. Average 60.
        self._sold(db, "alh-1", age_days=50, days_ago=5)
        self._sold(db, "bnk-1", age_days=70, days_ago=10, farm="BNK", cbrd=105, gndr="F")
        # Day 30 is in the last 30 days, day 31 is in the 90 before.
        self._sold(db, "alh-edge", age_days=60, days_ago=30)
        # ALH 31 to 120 days ago: 90 and 110. Day 121 is out.
        self._sold(db, "alh-old-1", age_days=90, days_ago=31)
        self._sold(db, "alh-old-2", age_days=110, days_ago=120)
        self._sold(db, "alh-too-old", age_days=500, days_ago=121)
        # Not beef calves, or not a sale.
        self._sold(db, "dairy-heifer", age_days=900, days_ago=3, cbrd=1, gndr="F")
        self._sold(db, "no-breed", age_days=900, days_ago=3, cbrd=None, gndr="M")
        self._sold(db, "cow", age_days=900, days_ago=3, lact=2)
        self._sold(db, "died", age_days=900, days_ago=3, event="DIED")
        db.add(
            CowEvent(
                cow_id="no-birth",
                event="SOLD",
                event_date=self.today,
                lact=0,
                farm="ALH",
                cbrd=121,
                gndr="M",
            )
        )
        self._sold(db, "born-after-sale", age_days=-5, days_ago=2)
        # The herd file wins over the event breed, matched by cow id or ear tag.
        self._sold(db, "file-beef", age_days=40, days_ago=4, farm="COF", cbrd=1, gndr="F")
        db.add(HerdInventory(cow_id="file-beef", farm="COF", lact=0, category="Beef", sbrd="AAX", gender="Female"))
        self._sold(db, "file-dairy", age_days=900, days_ago=4, farm="COF", cbrd=121, gndr="F")
        db.add(
            HerdInventory(cow_id="file-dairy", farm="COF", lact=0, category="Youngstock", sbrd="HF", gender="Female")
        )
        self._sold(db, None, etag="UK123", age_days=82, days_ago=6, farm="COF", cbrd=1, gndr="F")
        db.add(HerdInventory(cow_id="", etag="UK123", farm="COF", lact=0, category="Youngstock", sbrd="", gender="Male"))
        # A dairy-breed bull calf is beef.
        self._sold(db, "bull", age_days=20, days_ago=40, farm="PRK", cbrd=1, gndr="M")

    def test_average_age_at_sale_per_beef_farm(self):
        with get_session() as db:
            self._seed(db)
        with get_session() as db:
            figures = beef_days_on_farm(db, BEEF_CALF_FARMS, self.today)
        alh = figures["ALH"]
        self.assertEqual(alh["ave_days_on_farm"], 60)
        self.assertEqual(alh["ave_days_on_farm_sold"], 3)
        self.assertEqual(alh["ave_days_on_farm_prior"], 100)
        self.assertEqual(alh["ave_days_on_farm_prior_sold"], 2)
        self.assertIn("3 beef calves sold in the last 30 days", alh["ave_days_on_farm_title"])
        self.assertIn("2 beef calves sold 31 to 120 days ago", alh["ave_days_on_farm_prior_title"])
        self.assertIn("sale date minus the birth date", alh["ave_days_on_farm_title"])
        self.assertNotIn("BNK", figures)

        cof = figures["COF"]
        self.assertEqual(cof["ave_days_on_farm"], 61)
        self.assertEqual(cof["ave_days_on_farm_sold"], 2)
        self.assertIsNone(cof["ave_days_on_farm_prior"])

        self.assertIsNone(figures["SFR"]["ave_days_on_farm"])
        self.assertIsNone(figures["SFR"]["ave_days_on_farm_prior"])
        self.assertIn("No beef calves sold in the last 30 days", figures["SFR"]["ave_days_on_farm_title"])

        self.assertIsNone(figures["PRK"]["ave_days_on_farm"])
        self.assertEqual(figures["PRK"]["ave_days_on_farm_prior"], 20)
        self.assertIn("the 1 beef calf sold", figures["PRK"]["ave_days_on_farm_prior_title"])

    def test_home_summary_saves_the_figures_on_each_beef_row(self):
        with get_session() as db:
            self._seed(db)
        with get_session() as db:
            summary = build_home_herd_summary(db)
        beef = {row["farm"]: row for row in summary["beef_calves"]}
        self.assertEqual(beef["ALH"]["ave_days_on_farm"], 60)
        self.assertEqual(beef["ALH"]["ave_days_on_farm_prior"], 100)
        self.assertIsNone(beef["SFR"]["ave_days_on_farm"])
        self.assertFalse(herd_summary_missing_beef_days_on_farm(summary))
        self.assertTrue(herd_summary_missing_beef_days_on_farm({"beef_calves": [{"farm": "ALH"}]}))
        self.assertFalse(herd_summary_missing_beef_days_on_farm({"beef_calves": []}))


if __name__ == "__main__":
    unittest.main()
