"""Historical AD readings and feeds land in the daily store, except a day already saved."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path

_fd, _DB_PATH = tempfile.mkstemp(prefix="ad-history-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from openpyxl import Workbook  # noqa: E402

from services.ad_history import (  # noqa: E402
    correct_imported_temperatures,
    fill_imported_gas,
    import_ad_days,
    load_ad_history_records,
    parse_ad_workbook,
)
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
        self.assertEqual(sample["readings"]["ch4_post"], 52.01)
        self.assertEqual(sample["readings"]["h2s"], 1570)
        self.assertEqual(sample["readings"]["h2s_post"], 283)
        self.assertEqual(sample["readings"]["o2"], 0.02)
        self.assertEqual(sample["readings"]["o2_post"], 1.81)
        self.assertEqual(sample["readings"]["tt1"], 39.34)
        self.assertEqual(sample["readings"]["tt2"], 39.19)
        self.assertEqual(sample["readings"]["tt3"], 39.17)
        self.assertEqual(sample["readings"]["pre_treatment_1"], 37.4)
        self.assertEqual(sample["readings"]["pre_treatment_2"], 41.5)
        self.assertEqual(sample["readings"]["pre_treatment_3"], 37.89)
        self.assertNotIn("digestate_temp_1", sample["readings"])
        self.assertNotIn("digestate_temp_2", sample["readings"])
        self.assertNotIn("digestate_temp_3", sample["readings"])
        self.assertEqual(sample["readings"]["feedrate_hmi"], 32100)
        self.assertEqual(sample["readings"]["lt2"], 88.81)
        self.assertEqual(sample["readings"]["pt6"], 97)
        self.assertEqual(sample["readings"]["lt10"], 92.02)
        self.assertEqual(sample["readings"]["separated_digestate"], 0)
        self.assertEqual(sample["readings"]["pre_treatment_tank"], 60.27)
        self.assertEqual(sample["readings"]["digestate_level"], 111.28)
        self.assertEqual(sample["readings"]["digestate_gas_holder"], 97.5)
        self.assertEqual(sample["readings"]["lt8"], 111.2)
        self.assertEqual(sample["readings"]["m101"], 5112)
        self.assertEqual(sample["readings"]["m103"], 22982)
        self.assertEqual(sample["readings"]["m149"], 13719)
        self.assertEqual(sample["readings"]["m201"], 22230)
        self.assertEqual(sample["readings"]["m202"], 22820)
        self.assertEqual(sample["readings"]["m322"], 41968)
        self.assertEqual(sample["readings"]["m337"], 53713)
        self.assertEqual(sample["readings"]["m451"], 87133)
        self.assertNotIn("m251", sample["readings"])
        self.assertNotIn("m104", sample["readings"])
        self.assertNotIn("m106", sample["readings"])
        self.assertEqual(sample["readings"]["fit_meter"], 44453217)
        self.assertEqual(sample["readings"]["chp_2_export"], 9069979)
        self.assertEqual(sample["readings"]["chp_parasitic"], 1603146)
        self.assertEqual(sample["readings"]["export_mpan"], 9545820)
        self.assertEqual(sample["readings"]["import_mpan"], 2840160)
        self.assertEqual(sample["readings"]["ad_site"], 7767128.4)
        self.assertEqual(sample["readings"]["alh_farm_use_1"], 3802736)
        self.assertEqual(sample["readings"]["alh_farm_use_2"], 3647777.1)
        self.assertEqual(sample["readings"]["dryer_use"], 768356.2)
        self.assertEqual(sample["readings"]["chp_heat"], 3378.4)
        self.assertEqual(sample["readings"]["drier_heat"], 2882.5)
        self.assertEqual(sample["readings"]["digester_1_heat"], 0)
        self.assertEqual(sample["readings"]["digester_2_heat"], 229.6)
        self.assertEqual(sample["readings"]["digester_3_heat"], 234.26)
        self.assertEqual(sample["readings"]["pasteurisation_heat"], 3424.261)
        self.assertEqual(sample["readings"]["chp_gas_flow"], 11666517.1)
        self.assertNotIn("boiler_heat", sample["readings"])
        self.assertNotIn("biogas_boiler_1_gas", sample["readings"])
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
        self.assertEqual(loaded["readings"]["feedrate_hmi"], 32100)
        earlier = by_date[date(2026, 11, 12)]
        self.assertEqual(earlier["readings"]["digestate_temp_1"], 40.88)
        copied = by_date[date(2023, 1, 28)]
        self.assertEqual(copied["readings"]["h2s"], 23)
        self.assertEqual(copied["readings"]["o2"], 4.63)
        self.assertNotIn("ch4_post", copied["readings"])
        self.assertNotIn("h2s_post", copied["readings"])
        self.assertNotIn("o2_post", copied["readings"])
        typed = by_date[date(2024, 12, 14)]
        self.assertEqual(typed["readings"]["ch4_post"], 52.39)
        self.assertEqual(typed["readings"]["h2s_post"], 277)
        self.assertEqual(typed["readings"]["o2_post"], 1.14)
        self.assertEqual(earlier["readings"]["digestate_temp_2"], 40.85)
        self.assertEqual(earlier["readings"]["digestate_temp_3"], 40.79)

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
        readings["E8"] = 52.4
        readings["C9"] = "H2S pre sulphur"
        readings["E9"] = 1570
        readings["C10"] = "H2S post sulphur"
        readings["E10"] = 42
        readings["C11"] = "O2 pre sulphur plant"
        readings["E11"] = 1.2
        readings["C12"] = "O2 post sulphur plant"
        readings["E12"] = 0.8
        readings["B14"] = "TT1"
        readings["C14"] = "Digester Temperature No.1"
        readings["E14"] = 39.3
        readings["B16"] = "TT2"
        readings["C16"] = "Digester Temperature No.2"
        readings["E16"] = 39.1
        readings["B18"] = "TT3"
        readings["C18"] = "Digester Temperature No.3"
        readings["E18"] = 39.0
        readings["C15"] = "HIGH PARMETER ="
        readings["E15"] = 39.3
        readings["C25"] = "Pre-Treatment No.1 Temperature"
        readings["E25"] = 37.4
        readings["C27"] = "Pre-Treatment No.2 Temperature"
        readings["E27"] = 38.2
        readings["C29"] = "Pre-Treatment No.3 Temperature"
        readings["E29"] = 38.8
        readings["C32"] = "Digestate temp 1"
        readings["E32"] = 38.4
        readings["C33"] = "HIGH PARMETER ="
        readings["E33"] = 99
        readings["C34"] = "Digestate temp 2"
        readings["E34"] = 42.3
        readings["C36"] = "Digestate temp 3"
        readings["E36"] = 38.1
        readings["C56"] = "Feedrate from HMI"
        readings["E56"] = 18000
        readings["B59"] = "M101"
        readings["C59"] = "Sump Pump"
        readings["E59"] = 1200
        readings["B197"] = "CT1200"
        readings["C197"] = "CHP 1 Export (733) Meter"
        readings["E197"] = 44453217
        readings["C200"] = "CHP 2 Export KW"
        readings["E200"] = 9069979
        readings["C203"] = "Total kw produced"
        readings["E203"] = 999
        readings["C233"] = "Digester 3 (446)"
        readings["E233"] = 234.26
        readings["C241"] = "CHP Gas flow meter"
        readings["E241"] = 11666517.1
        readings["C258"] = "% USED"
        readings["E258"] = 50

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
        self.assertEqual(eighth["readings"]["ch4_post"], 52.4)
        self.assertEqual(eighth["readings"]["h2s"], 1570)
        self.assertEqual(eighth["readings"]["h2s_post"], 42)
        self.assertEqual(eighth["readings"]["o2"], 1.2)
        self.assertEqual(eighth["readings"]["o2_post"], 0.8)
        self.assertNotEqual(eighth["readings"].get("h2s"), 42)
        self.assertEqual(eighth["readings"]["tt1"], 39.3)
        self.assertEqual(eighth["readings"]["tt2"], 39.1)
        self.assertEqual(eighth["readings"]["tt3"], 39.0)
        self.assertEqual(eighth["readings"]["pre_treatment_1"], 37.4)
        self.assertEqual(eighth["readings"]["pre_treatment_2"], 38.2)
        self.assertEqual(eighth["readings"]["pre_treatment_3"], 38.8)
        self.assertEqual(eighth["readings"]["digestate_temp_1"], 38.4)
        self.assertEqual(eighth["readings"]["digestate_temp_2"], 42.3)
        self.assertEqual(eighth["readings"]["digestate_temp_3"], 38.1)
        self.assertEqual(eighth["readings"]["feedrate_hmi"], 18000)
        self.assertNotIn(99, eighth["readings"].values())
        self.assertEqual(eighth["readings"]["m101"], 1200)
        self.assertEqual(eighth["readings"]["fit_meter"], 44453217)
        self.assertEqual(eighth["readings"]["chp_2_export"], 9069979)
        self.assertEqual(eighth["readings"]["digester_3_heat"], 234.26)
        self.assertEqual(eighth["readings"]["chp_gas_flow"], 11666517.1)
        self.assertNotIn(999, eighth["readings"].values())
        self.assertNotIn(50, eighth["readings"].values())
        self.assertEqual(eighth["feeds"]["slurry_m3"], 26823)
        self.assertEqual(eighth["feeds"]["maize"], 2000)
        self.assertEqual(eighth["feeds"]["grass_silage"], 0)
        self.assertNotIn(9999, eighth["feeds"].values())
        self.assertNotIn(94874302, eighth["feeds"].values())
        ninth = days[date(2026, 12, 9)]
        self.assertEqual(ninth["readings"]["weather"], "Wet 9°c")
        self.assertNotIn(date(2026, 12, 10), days)

    def test_old_import_temperatures_are_renamed_and_a_saved_day_is_kept(self):
        with get_session() as db:
            db.add(
                AdDailyEntry(
                    entry_date=SAMPLE,
                    readings_json=json.dumps({"tt1": 37.4, "tt2": 41.5, "tt3": 39.34, "ch4": 57.29}),
                    feeds_json="{}",
                    updated_by="spreadsheet",
                )
            )
            db.add(
                AdDailyEntry(
                    entry_date=PREVIOUS,
                    readings_json=json.dumps({"tt1": 1, "ch4": 2}),
                    feeds_json="{}",
                    updated_by="mj@example.com",
                )
            )
        corrected_day = {
            "date": SAMPLE,
            "readings": {
                "tt1": 39.34,
                "tt2": 39.1,
                "tt3": 39.0,
                "pre_treatment_1": 37.4,
                "pre_treatment_2": 41.5,
                "separated_digestate": 12.5,
                "digestate_temp_1": 38.4,
                "feedrate_hmi": 18000,
                "ch4": 57.29,
            },
        }
        with get_session() as db:
            corrected = correct_imported_temperatures(db, [corrected_day])
        self.assertEqual(corrected, 1)
        with get_session() as db:
            loaded = load_day(db, SAMPLE)
            kept = load_day(db, PREVIOUS)
        self.assertEqual(loaded["readings"]["tt1"], 39.34)
        self.assertEqual(loaded["readings"]["tt2"], 39.1)
        self.assertEqual(loaded["readings"]["tt3"], 39.0)
        self.assertEqual(loaded["readings"]["pre_treatment_1"], 37.4)
        self.assertEqual(loaded["readings"]["pre_treatment_2"], 41.5)
        self.assertEqual(loaded["readings"]["separated_digestate"], 12.5)
        self.assertEqual(loaded["readings"]["digestate_temp_1"], 38.4)
        self.assertEqual(loaded["readings"]["feedrate_hmi"], 18000)
        self.assertNotIn("pre_treatment_3", loaded["readings"])
        self.assertEqual(loaded["readings"]["ch4"], 57.29)
        self.assertEqual(kept["readings"], {"tt1": 1, "ch4": 2})
        with get_session() as db:
            again = correct_imported_temperatures(db, [corrected_day])
        self.assertEqual(again, 0)

    def test_a_formula_copy_of_pre_is_not_stored_as_post(self):
        path = Path(tempfile.mkstemp(prefix="ad-gas-", suffix=".xlsx")[1])
        book = Workbook()
        readings = book.active
        readings.title = "Daily Readings "
        readings["B1"] = "Date"
        readings["E1"] = date(2024, 12, 13)
        readings["F1"] = date(2024, 12, 14)
        readings["C7"] = "CH4 pre sulphur plant"
        readings["E7"] = 52.73
        readings["F7"] = 55.1
        readings["C8"] = "CH4 post sulphur plant"
        readings["E8"] = "=SUM(F7-E7)"
        readings["F8"] = 52.39
        readings["C9"] = "H2S pre sulphur"
        readings["E9"] = 23
        readings["F9"] = 277
        readings["C10"] = "H2S post sulphur"
        readings["E10"] = "=SUM(E9)"
        readings["F10"] = 40
        readings["C11"] = "O2 pre sulphur plant"
        readings["E11"] = 4.63
        readings["F11"] = 1.14
        readings["C12"] = "O2 post sulphur plant"
        readings["E12"] = "=SUM(E11)"
        readings["F12"] = 0.8
        book.save(path)
        book.close()
        _cache_formula_results(
            path,
            {
                "<f>SUM(F7-E7)</f><v />": "<f>SUM(F7-E7)</f><v>2.37</v>",
                "<f>SUM(E9)</f><v />": "<f>SUM(E9)</f><v>23</v>",
                "<f>SUM(E11)</f><v />": "<f>SUM(E11)</f><v>4.63</v>",
            },
        )

        days = {day["date"]: day for day in parse_ad_workbook(path)}
        copied = days[date(2024, 12, 13)]
        self.assertEqual(copied["readings"]["ch4"], 52.73)
        self.assertEqual(copied["readings"]["h2s"], 23)
        self.assertEqual(copied["readings"]["o2"], 4.63)
        self.assertNotIn("ch4_post", copied["readings"])
        self.assertNotIn("h2s_post", copied["readings"])
        self.assertNotIn("o2_post", copied["readings"])
        typed = days[date(2024, 12, 14)]
        self.assertEqual(typed["readings"]["ch4"], 55.1)
        self.assertEqual(typed["readings"]["ch4_post"], 52.39)
        self.assertEqual(typed["readings"]["h2s"], 277)
        self.assertEqual(typed["readings"]["h2s_post"], 40)
        self.assertEqual(typed["readings"]["o2"], 1.14)
        self.assertEqual(typed["readings"]["o2_post"], 0.8)

    def test_post_history_fills_spreadsheet_days_without_replacing_pre(self):
        gap = date(2026, 12, 7)
        with get_session() as db:
            db.add(
                AdDailyEntry(
                    entry_date=SAMPLE,
                    readings_json=json.dumps({"h2s": 1570, "o2": 0.02, "ch4": 57.29}),
                    feeds_json="{}",
                    updated_by="spreadsheet",
                )
            )
            db.add(
                AdDailyEntry(
                    entry_date=PREVIOUS,
                    readings_json=json.dumps({"h2s": 80, "o2": 1, "h2s_post": 10}),
                    feeds_json="{}",
                    updated_by="mj@example.com",
                )
            )
            db.add(
                AdDailyEntry(
                    entry_date=gap,
                    readings_json=json.dumps({"ch4": 50, "h2s_post": 1}),
                    feeds_json="{}",
                    updated_by="spreadsheet",
                )
            )
        days = [
            {
                "date": SAMPLE,
                "readings": {
                    "ch4": 1,
                    "ch4_post": 52.01,
                    "h2s": 9999,
                    "h2s_post": 283,
                    "o2": 9.9,
                    "o2_post": 1.81,
                },
            },
            {
                "date": PREVIOUS,
                "readings": {
                    "ch4": 9,
                    "ch4_post": 40,
                    "h2s": 1,
                    "h2s_post": 209,
                    "o2": 0,
                    "o2_post": 1.93,
                },
            },
            {
                "date": gap,
                "readings": {
                    "ch4": 70,
                    "ch4_post": 51.2,
                    "h2s": 995,
                    "h2s_post": 113,
                    "o2": 0.42,
                    "o2_post": 2.23,
                },
            },
        ]
        with get_session() as db:
            changed = fill_imported_gas(db, days)
        self.assertEqual(changed, 2)
        with get_session() as db:
            kept = load_day(db, SAMPLE)
            person = load_day(db, PREVIOUS)
            filled = load_day(db, gap)
        self.assertEqual(kept["readings"]["h2s"], 1570)
        self.assertEqual(kept["readings"]["o2"], 0.02)
        self.assertEqual(kept["readings"]["h2s_post"], 283)
        self.assertEqual(kept["readings"]["o2_post"], 1.81)
        self.assertEqual(kept["readings"]["ch4"], 57.29)
        self.assertEqual(kept["readings"]["ch4_post"], 52.01)
        self.assertEqual(person["readings"], {"h2s": 80, "o2": 1, "h2s_post": 10})
        self.assertEqual(filled["readings"]["h2s"], 995)
        self.assertEqual(filled["readings"]["o2"], 0.42)
        self.assertEqual(filled["readings"]["h2s_post"], 1)
        self.assertEqual(filled["readings"]["o2_post"], 2.23)
        self.assertEqual(filled["readings"]["ch4"], 50)
        self.assertEqual(filled["readings"]["ch4_post"], 51.2)
        with get_session() as db:
            again = fill_imported_gas(db, days)
        self.assertEqual(again, 0)


def _cache_formula_results(path: Path, replacements: dict[str, str]) -> None:
    """Give formula cells the cached numbers Excel would have stored."""
    buffer = BytesIO()
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(buffer, "w") as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename.startswith("xl/worksheets/"):
                text = data.decode()
                for old, new in replacements.items():
                    text = text.replace(old, new)
                data = text.encode()
            target.writestr(item, data)
    path.write_bytes(buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
