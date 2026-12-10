"""Historical AD readings and feeds land in the daily store, except a day already saved."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

_fd, _DB_PATH = tempfile.mkstemp(prefix="ad-history-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from openpyxl import Workbook  # noqa: E402

from services.ad_history import import_ad_days, load_ad_history_records, parse_ad_workbook  # noqa: E402
from services.ad_plant import load_day, save_day  # noqa: E402
from services.database import AdDailyEntry, get_session, init_db  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "seeds" / "ad_daily.json"
SAMPLE = date(2026, 12, 9)
PREVIOUS = date(2026, 12, 8)


class AdHistoryTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(AdDailyEntry).delete(synchronize_session=False)

    def test_sample_day_from_the_sheet_lands_in_the_store(self):
        records = load_ad_history_records(SEED)
        by_date = {day["date"]: day for day in records}
        self.assertIn(SAMPLE, by_date)
        sample = by_date[SAMPLE]
        self.assertEqual(sample["readings"]["weather"], "Wet 9.5°c")
        self.assertEqual(sample["readings"]["time"], "07:45")
        self.assertEqual(sample["readings"]["initials"], "Craig")
        self.assertEqual(sample["readings"]["ch4"], 57.29)
        self.assertEqual(sample["readings"]["h2s"], 1570)
        self.assertEqual(sample["readings"]["tt1"], 37.4)
        self.assertEqual(sample["readings"]["tt3"], 39.34)
        self.assertEqual(sample["readings"]["m101"], 5112)
        self.assertEqual(sample["feeds"]["slurry_m3"], 27052)
        self.assertEqual(sample["feeds"]["ferric_hydroxide"], "200kgs")
        self.assertEqual(sample["feeds"]["residue_triolet_kg"], 4740)
        self.assertEqual(sample["feeds"]["left_over_tmr"], 10000)
        self.assertEqual(sample["feeds"]["maize"], 2000)
        self.assertEqual(sample["feeds"]["bread"], 1800)
        self.assertEqual(sample["feeds"]["bedding"], 12000)
        self.assertEqual(sample["feeds"]["box_manure"], 8560)
        self.assertEqual(sample["feeds"]["grass_silage"], 0)
        self.assertNotIn(94874302, sample["readings"].values())
        self.assertNotIn(94874302, sample["feeds"].values())

        with get_session() as db:
            import_ad_days(db, [by_date[PREVIOUS], sample])
        with get_session() as db:
            loaded = load_day(db, SAMPLE)
        self.assertEqual(loaded["readings"]["weather"], "Wet 9.5°c")
        self.assertEqual(loaded["readings"]["ch4"], 57.29)
        self.assertEqual(loaded["feeds"]["slurry_m3"], 27052)
        self.assertEqual(loaded["feeds"]["maize"], 2000)
        self.assertEqual(loaded["cattle_slurry_m3"], 229)
        self.assertEqual(loaded["total_dry_feed_kg"], 34360)
        self.assertEqual(loaded["updated_by"], "spreadsheet")

    def test_a_saved_day_is_not_replaced(self):
        with get_session() as db:
            save_day(db, SAMPLE, readings={"ch4": "1", "weather": "Kept"}, feeds={"maize": "5"})
        records = [day for day in load_ad_history_records(SEED) if day["date"] == SAMPLE]
        with get_session() as db:
            result = import_ad_days(db, records)
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["skipped"], 1)
        with get_session() as db:
            loaded = load_day(db, SAMPLE)
        self.assertEqual(loaded["readings"]["ch4"], 1)
        self.assertEqual(loaded["readings"]["weather"], "Kept")
        self.assertEqual(loaded["feeds"]["maize"], 5)
        self.assertNotIn("slurry_m3", loaded["feeds"])

    def test_parser_uses_readings_and_feeds_and_skips_the_other_sheets(self):
        path = Path(tempfile.mkstemp(prefix="ad-sheet-", suffix=".xlsx")[1])
        book = Workbook()
        readings = book.active
        readings.title = "Daily Readings "
        readings["B1"] = "Date"
        readings["E1"] = date(2026, 12, 8)
        readings["F1"] = "03/02/222"
        readings["G1"] = date(2026, 12, 10)
        readings["B2"] = "Weather"
        readings["E2"] = "Dry 8°c"
        readings["F2"] = "Wet 9°c"
        readings["G2"] = "°c"
        readings["B3"] = "time"
        readings["E3"] = "07:40 hrs"
        readings["C7"] = "CH4 pre sulphur plant"
        readings["E7"] = 54.1
        readings["C8"] = "CH4 post sulphur plant"
        readings["E8"] = 99
        readings["B14"] = "TT1"
        readings["C14"] = "Digester Temperature No.1"
        readings["E14"] = 39.3
        readings["C15"] = "HIGH PARMETER ="
        readings["E15"] = 39.3
        readings["C25"] = "Pre-Treatment No.1 Temperature"
        readings["E25"] = 37.4
        readings["B59"] = "M101"
        readings["C59"] = "Sump Pump"
        readings["E59"] = 1200

        feeds = book.create_sheet("Daily Feeds")
        feeds["C3"] = "FERRIC CHLORIDE"
        feeds["E3"] = "SLURRY TOTAL M3"
        feeds["G3"] = "slurry m3"
        feeds["H3"] = "CATTLE SLURRY"
        feeds["I3"] = "Date"
        feeds["T3"] = "Maize"
        feeds["U3"] = "Grass silage"
        feeds["AM3"] = "TOTAL FEED COSTS"
        feeds["AP3"] = "Maize"
        feeds["E4"] = 94874302
        feeds["G4"] = 26823
        feeds["H4"] = 90
        feeds["I4"] = date(2026, 12, 8)
        feeds["T4"] = 2000
        feeds["U4"] = 0
        feeds["AP4"] = 9999

        drying = book.create_sheet("Drying floors")
        drying["B1"] = "Date"
        drying["E1"] = date(2026, 12, 8)
        drying["E2"] = 12345
        chp = book.create_sheet("CHP Efficiency Calculator")
        chp["A1"] = "CHP"
        chp["B1"] = 50
        book.save(path)
        book.close()

        days = {day["date"]: day for day in parse_ad_workbook(path)}
        self.assertEqual(set(days), {date(2026, 12, 8), date(2026, 12, 9)})
        eighth = days[date(2026, 12, 8)]
        self.assertEqual(eighth["readings"]["weather"], "Dry 8°c")
        self.assertEqual(eighth["readings"]["time"], "07:40")
        self.assertEqual(eighth["readings"]["ch4"], 54.1)
        self.assertNotEqual(eighth["readings"].get("ch4"), 99)
        self.assertEqual(eighth["readings"]["tt3"], 39.3)
        self.assertEqual(eighth["readings"]["tt1"], 37.4)
        self.assertEqual(eighth["readings"]["m101"], 1200)
        self.assertEqual(eighth["feeds"]["slurry_m3"], 26823)
        self.assertEqual(eighth["feeds"]["maize"], 2000)
        self.assertEqual(eighth["feeds"]["grass_silage"], 0)
        self.assertNotIn(9999, eighth["feeds"].values())
        self.assertNotIn(94874302, eighth["feeds"].values())
        ninth = days[date(2026, 12, 9)]
        self.assertEqual(ninth["readings"]["weather"], "Wet 9°c")
        self.assertNotIn(date(2026, 12, 10), days)


if __name__ == "__main__":
    unittest.main()
