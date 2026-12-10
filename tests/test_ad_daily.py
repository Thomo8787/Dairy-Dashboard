"""Save AD daily readings and feeds, the meter photo prompt, and photo export."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
import zipfile
from datetime import date

_fd, _DB_PATH = tempfile.mkstemp(prefix="ad-daily-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.ad_plant import (  # noqa: E402
    AdDailyError,
    export_photos_zip,
    load_day,
    meters_due_for_photo,
    photo_schedule,
    replace_photo_schedule,
    save_day,
    save_photo,
)
from services.database import AdDailyEntry, AdMeterPhoto, AdPhotoSchedule, get_session, init_db  # noqa: E402

MON = date(2026, 12, 7)  # Monday
TUE = date(2026, 12, 8)
WED = date(2026, 12, 9)
THU = date(2026, 12, 10)

JPEG = b"\xff\xd8\xff\x00ch4-monday"
JPEG_OTHER_DAY = b"\xff\xd8\xff\x00ch4-wednesday"
PNG = b"\x89PNG\r\n\x1a\nfit-monday"


class AdDailyTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(AdMeterPhoto).delete(synchronize_session=False)
            db.query(AdPhotoSchedule).delete(synchronize_session=False)
            db.query(AdDailyEntry).delete(synchronize_session=False)

    def test_save_keeps_readings_and_feeds_on_the_same_day(self):
        with get_session() as db:
            save_day(
                db,
                THU,
                readings={
                    "time": "07:40 hrs",
                    "initials": "MJ",
                    "weather": "Dry 8°c",
                    "ch4": "54.1",
                    "m101": "1200",
                },
            )
        with get_session() as db:
            save_day(
                db,
                THU,
                feeds={
                    "slurry_m3": "27807",
                    "ferric_hydroxide": "200kgs",
                    "maize": "3400",
                    "grass_silage": "0",
                },
            )
        with get_session() as db:
            loaded = load_day(db, THU)
        self.assertEqual(loaded["readings"]["time"], "07:40")
        self.assertEqual(loaded["readings"]["initials"], "MJ")
        self.assertEqual(loaded["readings"]["weather"], "Dry 8°c")
        self.assertEqual(loaded["readings"]["ch4"], 54.1)
        self.assertEqual(loaded["readings"]["m101"], 1200)
        self.assertEqual(loaded["feeds"]["slurry_m3"], 27807)
        self.assertEqual(loaded["feeds"]["ferric_hydroxide"], "200kgs")
        self.assertEqual(loaded["feeds"]["maize"], 3400)
        self.assertEqual(loaded["feeds"]["grass_silage"], 0)
        self.assertEqual(loaded["reading_inputs"]["ch4"], "54.1")

        with get_session() as db:
            save_day(db, THU, readings={"ch4": "55"})
        with get_session() as db:
            loaded = load_day(db, THU)
        self.assertEqual(loaded["readings"], {"ch4": 55})
        self.assertEqual(loaded["feeds"]["maize"], 3400)
        self.assertEqual(loaded["feeds"]["ferric_hydroxide"], "200kgs")

    def test_bad_number_does_not_replace_a_saved_day(self):
        with get_session() as db:
            save_day(db, THU, readings={"ch4": "54.1", "h2s": "120"})
        with self.assertRaises(AdDailyError):
            with get_session() as db:
                save_day(db, THU, readings={"ch4": "high", "h2s": "121"})
        with get_session() as db:
            loaded = load_day(db, THU)
        self.assertEqual(loaded["readings"]["ch4"], 54.1)
        self.assertEqual(loaded["readings"]["h2s"], 120)

    def test_feed_totals_follow_the_sheet(self):
        """9 Dec 2026 on Daily Feeds: slurry meter 27052, previous 26823, solids sum 34360."""
        solids = {
            "left_over_tmr": "10000",
            "maize": "2000",
            "grass_silage": "0",
            "wholecrop_rye": "0",
            "bread": "1800",
            "crumb": "0",
            "milled_maize": "0",
            "barley_wheat": "0",
            "bedding": "12000",
            "box_manure": "8560",
            "whey": "0",
            "milk": "0",
            "limestone": "0",
            "trafford_gold": "0",
        }
        with get_session() as db:
            save_day(db, TUE, feeds={"slurry_m3": "26823"})
            save_day(db, WED, feeds={"slurry_m3": "27052", **solids})
        with get_session() as db:
            loaded = load_day(db, WED)
        self.assertEqual(loaded["cattle_slurry_m3"], 229)
        self.assertEqual(loaded["total_dry_feed_kg"], 34360)
        self.assertEqual(loaded["cattle_slurry_display"], "229")
        self.assertEqual(loaded["total_dry_display"], "34360")

    def test_photo_prompt_uses_the_reading_weekday(self):
        schedule = {
            "m574": [0],
            "fit_meter": [0, 2],
            "ch4": [0],
            "not-a-meter": [0],
        }
        self.assertEqual(MON.weekday(), 0)
        self.assertEqual(WED.weekday(), 2)
        self.assertEqual(
            meters_due_for_photo(schedule, MON),
            ["ch4", "m574", "fit_meter"],
        )
        self.assertEqual(meters_due_for_photo(schedule, TUE), [])
        self.assertEqual(meters_due_for_photo(schedule, WED), ["fit_meter"])
        self.assertEqual(meters_due_for_photo({}, THU), [])

        with get_session() as db:
            saved = replace_photo_schedule(
                db,
                {"ch4": [0, 0, 7, -1], "fit_meter": [2], "nope": [1]},
            )
        self.assertEqual(saved["ch4"], [0])
        self.assertEqual(saved["fit_meter"], [2])
        self.assertNotIn("nope", saved)
        with get_session() as db:
            stored = photo_schedule(db)
        self.assertEqual(meters_due_for_photo(stored, MON), ["ch4"])
        self.assertEqual(meters_due_for_photo(stored, WED), ["fit_meter"])
        self.assertEqual(meters_due_for_photo(stored, TUE), [])

    def test_export_day_and_meter_zips_contain_only_the_requested_photos(self):
        with get_session() as db:
            save_photo(db, MON, "ch4", JPEG, content_type="application/octet-stream", filename="ch4.jpg")
            save_photo(db, MON, "fit_meter", PNG, content_type="image/png", filename="fit.png")
            save_photo(
                db,
                WED,
                "ch4",
                JPEG_OTHER_DAY,
                content_type="image/jpeg",
                filename="later.jpg",
            )
            save_photo(db, MON, "ch4", JPEG + b"2", content_type="image/jpeg", filename="second.jpg")

        with get_session() as db:
            payload, filename, count = export_photos_zip(db, on_date=MON)
        self.assertEqual(filename, "ad-photos-2026-12-07.zip")
        self.assertEqual(count, 3)
        names, contents = _zip_contents(payload)
        self.assertEqual(
            names,
            {
                "2026-12-07/ch4-1.jpg",
                "2026-12-07/ch4-2.jpg",
                "2026-12-07/fit_meter-1.png",
            },
        )
        self.assertEqual(contents["2026-12-07/ch4-1.jpg"], JPEG)
        self.assertEqual(contents["2026-12-07/fit_meter-1.png"], PNG)
        self.assertTrue(all(not name.startswith("2026-12-09/") for name in names))

        with get_session() as db:
            payload, filename, count = export_photos_zip(db, meter_key="ch4")
        self.assertEqual(filename, "ad-photos-ch4.zip")
        self.assertEqual(count, 3)
        names, contents = _zip_contents(payload)
        self.assertEqual(
            names,
            {
                "2026-12-07/ch4-1.jpg",
                "2026-12-07/ch4-2.jpg",
                "2026-12-09/ch4-1.jpg",
            },
        )
        self.assertEqual(contents["2026-12-09/ch4-1.jpg"], JPEG_OTHER_DAY)
        self.assertTrue(all("fit_meter" not in name for name in names))

        with get_session() as db:
            payload, filename, count = export_photos_zip(
                db,
                meter_key="ch4",
                start=WED,
                end=WED,
            )
        names, contents = _zip_contents(payload)
        self.assertEqual(count, 1)
        self.assertEqual(names, {"2026-12-09/ch4-1.jpg"})
        self.assertEqual(contents["2026-12-09/ch4-1.jpg"], JPEG_OTHER_DAY)

        with get_session() as db:
            _payload, _filename, count = export_photos_zip(db, on_date=THU)
        self.assertEqual(count, 0)

    def test_photo_must_be_an_image_of_a_known_meter(self):
        with get_session() as db:
            with self.assertRaises(AdDailyError):
                save_photo(db, MON, "ch4", b"not-a-photo", content_type="text/plain", filename="notes.txt")
            with self.assertRaises(AdDailyError):
                save_photo(db, MON, "not-a-meter", JPEG, content_type="image/jpeg")
        with get_session() as db:
            _payload, _filename, count = export_photos_zip(db, on_date=MON)
        self.assertEqual(count, 0)


def _zip_contents(payload: bytes):
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = set(archive.namelist())
        contents = {name: archive.read(name) for name in names}
    return names, contents


if __name__ == "__main__":
    unittest.main()
