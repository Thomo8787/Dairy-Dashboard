"""Save AD daily readings and feeds, the meter photo prompt, and photo export."""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import unittest
import zipfile
from datetime import date, timedelta

_fd, _DB_PATH = tempfile.mkstemp(prefix="ad-daily-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.ad_plant import (  # noqa: E402
    FEED_FIELDS,
    PARAMETER_SEEDS,
    READING_FIELDS,
    AdDailyError,
    calc_kind,
    calculated_figure,
    _export_filename_stem,
    _photo_export_stem,
    export_photos_zip,
    feed_sheet_columns,
    limit_colour,
    limit_tone,
    load_day,
    load_reading_parameters,
    ensure_feed_prices,
    ensure_reading_parameters,
    feed_price_editor_rows,
    heat_balance_chart,
    heat_balance_unmapped,
    load_sheet,
    reading_dashboard,
    meters_due_for_photo,
    photo_schedule,
    reading_sheet_rows,
    replace_photo_schedule,
    resolve_sheet_window,
    round_half_away_from_zero,
    save_day,
    save_photo,
    save_reading_parameters,
    yesterday_total_dry,
)
from services.database import (  # noqa: E402
    AdDailyEntry,
    AdFeedPrice,
    AdMeterPhoto,
    AdPhotoSchedule,
    AdReadingParameter,
    get_session,
    init_db,
)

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

    def test_pre_and_post_sulphur_gas_meters_keep_existing_readings(self):
        gas = [field for field in READING_FIELDS if field.group == "Gas quality"]
        self.assertEqual(
            [(field.key, field.label, field.unit) for field in gas],
            [
                ("ch4", "CH4 pre sulphur plant", "%"),
                ("ch4_post", "CH4 post sulphur plant", "%"),
                ("h2s", "H2S pre sulphur", "ppm"),
                ("h2s_post", "H2S post sulphur", "ppm"),
                ("o2", "O2 pre sulphur plant", "%"),
                ("o2_post", "O2 post sulphur plant", "%"),
            ],
        )
        with get_session() as db:
            save_day(db, THU, readings={"ch4": "57.29", "h2s": "1570", "o2": "1.2"})

        import app as dashboard
        from services.auth import create_user, get_user_by_email

        email = "ad-gas-meters@example.com"
        if get_user_by_email(email) is None:
            create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)

        page = client.get("/ad?date=2026-12-10&view=readings")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)

        def field_html(key, following):
            start = html.index(f'id="field-{key}"')
            end = html.index(f'id="field-{following}"')
            return html[start:end]

        ch4 = field_html("ch4", "ch4_post")
        ch4_post = field_html("ch4_post", "h2s")
        self.assertIn("CH4 pre sulphur plant", ch4)
        self.assertIn('class="ad-unit">%</span>', ch4)
        self.assertIn('name="ch4"', ch4)
        self.assertIn('value="57.29"', ch4)
        self.assertIn("CH4 post sulphur plant", ch4_post)
        self.assertIn('class="ad-unit">%</span>', ch4_post)
        self.assertIn('name="ch4_post"', ch4_post)
        self.assertIn('value=""', ch4_post)
        h2s = field_html("h2s", "h2s_post")
        h2s_post = field_html("h2s_post", "o2")
        o2 = field_html("o2", "o2_post")
        o2_post_start = html.index('id="field-o2_post"')
        o2_post = html[o2_post_start:html.index('id="field-tt1"')]
        self.assertIn("H2S pre sulphur", h2s)
        self.assertIn('class="ad-unit">ppm</span>', h2s)
        self.assertIn('name="h2s"', h2s)
        self.assertIn('value="1570"', h2s)
        self.assertIn("H2S post sulphur", h2s_post)
        self.assertIn('name="h2s_post"', h2s_post)
        self.assertIn('value=""', h2s_post)
        self.assertIn("O2 pre sulphur plant", o2)
        self.assertIn('class="ad-unit">%</span>', o2)
        self.assertIn('name="o2"', o2)
        self.assertIn('value="1.2"', o2)
        self.assertIn("O2 post sulphur plant", o2_post)
        self.assertIn('name="o2_post"', o2_post)
        self.assertIn('value=""', o2_post)

        saved = client.post(
            "/ad",
            data={
                "action": "save-day",
                "entry_date": THU.isoformat(),
                "view": "readings",
                "ch4": "57.29",
                "ch4_post": "52.01",
                "h2s": "1570",
                "h2s_post": "40",
                "o2": "1.2",
                "o2_post": "0.8",
            },
            follow_redirects=True,
        )
        self.assertEqual(saved.status_code, 200)
        saved_html = saved.get_data(as_text=True)
        self.assertIn("Saved 10 Dec 2026.", saved_html)
        self.assertLess(saved_html.index('name="ch4"'), saved_html.index('name="ch4_post"'))
        self.assertLess(saved_html.index('name="ch4_post"'), saved_html.index('name="h2s"'))
        self.assertLess(saved_html.index('name="h2s"'), saved_html.index('name="h2s_post"'))
        self.assertLess(saved_html.index('name="h2s_post"'), saved_html.index('name="o2"'))
        self.assertLess(saved_html.index('name="o2"'), saved_html.index('name="o2_post"'))
        with get_session() as db:
            loaded = load_day(db, THU)
        self.assertEqual(loaded["readings"]["ch4"], 57.29)
        self.assertEqual(loaded["readings"]["ch4_post"], 52.01)
        self.assertEqual(loaded["readings"]["h2s"], 1570)
        self.assertEqual(loaded["readings"]["h2s_post"], 40)
        self.assertEqual(loaded["readings"]["o2"], 1.2)
        self.assertEqual(loaded["readings"]["o2_post"], 0.8)
        self.assertEqual(loaded["reading_inputs"]["ch4"], "57.29")
        self.assertEqual(loaded["reading_inputs"]["ch4_post"], "52.01")
        self.assertEqual(loaded["reading_inputs"]["h2s"], "1570")
        self.assertEqual(loaded["reading_inputs"]["h2s_post"], "40")
        self.assertEqual(loaded["reading_inputs"]["o2"], "1.2")
        self.assertEqual(loaded["reading_inputs"]["o2_post"], "0.8")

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
        with get_session() as db:
            self.assertEqual(yesterday_total_dry(db, WED), "")
            self.assertEqual(yesterday_total_dry(db, THU), "34360")
            self.assertEqual(yesterday_total_dry(db, TUE), "")
            save_day(db, THU, feeds={"maize": "0", "bread": "0"})
            self.assertEqual(yesterday_total_dry(db, THU + timedelta(days=1)), "0")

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

    def test_photo_prompt_sits_on_the_reading_until_the_photo_is_saved(self):
        import app as dashboard
        from services.auth import create_user, get_user_by_email

        email = "ad-photo-tile@example.com"
        if get_user_by_email(email) is None:
            create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)

        with get_session() as db:
            replace_photo_schedule(db, {"ch4": [WED.weekday()], "m101": [WED.weekday()]})
            save_photo(db, WED, "m101", JPEG, content_type="image/jpeg", filename="m101.jpg")

        page = client.get("/ad?date=2026-12-09&view=readings")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertNotIn('aria-label="Photos needed today"', html)
        self.assertNotIn("ad-photo-card", html)
        self.assertNotIn("ad-photo-chosen", html)
        self.assertNotIn(">Photo needed<", html)
        self.assertIn("Take them on Readings.", html)

        def field_html(key, following):
            start = html.index(f'id="field-{key}"')
            end = html.index(f'id="field-{following}"')
            return html[start:end]

        ch4 = field_html("ch4", "ch4_post")
        self.assertIn('data-photo-required="1"', ch4)
        self.assertIn(">Take Photo<", ch4)
        self.assertIn('id="photo-input-ch4"', ch4)
        self.assertIn('name="photo_ch4"', ch4)
        self.assertIn('data-photo-prompt', ch4)
        self.assertRegex(ch4, r'data-photo-warn[^>]*hidden[^>]*>Photo required today<')
        self.assertNotIn("ad-photo-chosen", ch4)

        ch4_post = field_html("ch4_post", "h2s")
        self.assertNotIn("data-photo-required", ch4_post)
        self.assertNotIn("Take Photo", ch4_post)
        self.assertNotIn('name="photo_ch4_post"', ch4_post)

        h2s = field_html("h2s", "o2")
        self.assertNotIn("data-photo-required", h2s)
        self.assertNotIn("Take Photo", h2s)
        self.assertNotIn('name="photo_h2s"', h2s)

        m101 = field_html("m101", "m102")
        self.assertNotIn("data-photo-required", m101)
        self.assertNotIn("Take Photo", m101)
        self.assertNotIn('name="photo_m101"', m101)

        save_at = html.index('id="ad-entry-readings"')
        save_html = html[save_at:html.index('id="ad-entry-feeds"')]
        self.assertIn(">Save Wednesday 9 Dec 2026<", save_html)
        self.assertNotIn("disabled", save_html[save_html.index("ad-save"):])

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
                "2026-12-07/CH4 pre sulphur plant.jpg",
                "2026-12-07/CH4 pre sulphur plant-2.jpg",
                "2026-12-07/CHP 1 Export (733) Meter.png",
            },
        )
        self.assertEqual(contents["2026-12-07/CH4 pre sulphur plant.jpg"], JPEG)
        self.assertEqual(contents["2026-12-07/CH4 pre sulphur plant-2.jpg"], JPEG + b"2")
        self.assertEqual(contents["2026-12-07/CHP 1 Export (733) Meter.png"], PNG)
        self.assertTrue(all(not name.startswith("2026-12-09/") for name in names))

        with get_session() as db:
            stored = sorted(
                photo.filename
                for photo in db.query(AdMeterPhoto).filter(AdMeterPhoto.meter_key == "ch4")
            )
        self.assertEqual(stored, ["ch4.jpg", "later.jpg", "second.jpg"])

        with get_session() as db:
            payload, filename, count = export_photos_zip(db, meter_key="ch4")
        self.assertEqual(filename, "ad-photos-ch4.zip")
        self.assertEqual(count, 3)
        names, contents = _zip_contents(payload)
        self.assertEqual(
            names,
            {
                "2026-12-07/CH4 pre sulphur plant.jpg",
                "2026-12-07/CH4 pre sulphur plant-2.jpg",
                "2026-12-09/CH4 pre sulphur plant.jpg",
            },
        )
        self.assertEqual(contents["2026-12-09/CH4 pre sulphur plant.jpg"], JPEG_OTHER_DAY)
        self.assertTrue(all("CHP 1 Export" not in name for name in names))

        with get_session() as db:
            payload, filename, count = export_photos_zip(
                db,
                meter_key="ch4",
                start=WED,
                end=WED,
            )
        names, contents = _zip_contents(payload)
        self.assertEqual(count, 1)
        self.assertEqual(names, {"2026-12-09/CH4 pre sulphur plant.jpg"})
        self.assertEqual(contents["2026-12-09/CH4 pre sulphur plant.jpg"], JPEG_OTHER_DAY)

        with get_session() as db:
            _payload, _filename, count = export_photos_zip(db, on_date=THU)
        self.assertEqual(count, 0)

    def test_export_names_use_the_meter_name_on_the_form(self):
        with get_session() as db:
            save_photo(db, MON, "tt1", JPEG, content_type="image/jpeg", filename="IMG_1001.jpg")
            save_photo(db, MON, "tt1", JPEG + b"b", content_type="image/jpeg", filename="IMG_1002.jpg")
            save_photo(db, MON, "m351", PNG, content_type="image/png", filename="fan-a.png")
            save_photo(db, MON, "m451", PNG + b"b", content_type="image/png", filename="fan-b.png")
            save_photo(db, WED, "tt1", JPEG_OTHER_DAY, content_type="image/jpeg", filename="IMG_1003.jpg")

        with get_session() as db:
            payload, _filename, count = export_photos_zip(db, on_date=MON)
            rows = db.query(AdMeterPhoto).order_by(AdMeterPhoto.id).all()
            stored = [(row.meter_key, row.filename) for row in rows]
        self.assertEqual(count, 4)
        self.assertEqual(
            stored,
            [
                ("tt1", "IMG_1001.jpg"),
                ("tt1", "IMG_1002.jpg"),
                ("m351", "fan-a.png"),
                ("m451", "fan-b.png"),
                ("tt1", "IMG_1003.jpg"),
            ],
        )
        names, contents = _zip_contents(payload)
        self.assertEqual(
            names,
            {
                "2026-12-07/Digester Temperature No.1.jpg",
                "2026-12-07/Digester Temperature No.1-2.jpg",
                "2026-12-07/Gas Holder Air Fan.png",
                "2026-12-07/Gas Holder Air Fan-2.png",
            },
        )
        self.assertEqual(contents["2026-12-07/Digester Temperature No.1.jpg"], JPEG)
        self.assertEqual(contents["2026-12-07/Digester Temperature No.1-2.jpg"], JPEG + b"b")
        self.assertEqual(contents["2026-12-07/Gas Holder Air Fan.png"], PNG)
        self.assertEqual(contents["2026-12-07/Gas Holder Air Fan-2.png"], PNG + b"b")

        with get_session() as db:
            payload, _filename, count = export_photos_zip(db, meter_key="tt1")
        self.assertEqual(count, 3)
        names, contents = _zip_contents(payload)
        self.assertEqual(
            names,
            {
                "2026-12-07/Digester Temperature No.1.jpg",
                "2026-12-07/Digester Temperature No.1-2.jpg",
                "2026-12-09/Digester Temperature No.1.jpg",
            },
        )
        self.assertEqual(contents["2026-12-09/Digester Temperature No.1.jpg"], JPEG_OTHER_DAY)

    def test_export_stem_keeps_the_form_name_and_drops_broken_characters(self):
        self.assertEqual(_photo_export_stem("ch4"), "CH4 pre sulphur plant")
        self.assertEqual(_photo_export_stem("tt1"), "Digester Temperature No.1")
        self.assertEqual(_export_filename_stem("CHP 1 Export (733) Meter"), "CHP 1 Export (733) Meter")
        self.assertEqual(_export_filename_stem('bad/name: "x" <y>?'), "bad name x y")
        self.assertEqual(_export_filename_stem("trailing."), "trailing")
        self.assertEqual(_export_filename_stem("  spaced  "), "spaced")
        self.assertEqual(_export_filename_stem("CON"), "CON photo")
        self.assertEqual(_export_filename_stem("aux.txt"), "AUX photo txt")
        self.assertEqual(_export_filename_stem("a\x00b*c|d"), "a b c d")
        self.assertEqual(_export_filename_stem("???"), "")
        self.assertEqual(_photo_export_stem("not-a-meter"), "not-a-meter")
        long_stem = _export_filename_stem("word " * 80)
        self.assertLessEqual(len(long_stem), 120)
        self.assertGreater(len(long_stem), 80)
        self.assertFalse(long_stem.endswith(" ") or long_stem.endswith("."))
        self.assertTrue(long_stem.startswith("word word"))

    def test_photo_must_be_an_image_of_a_known_meter(self):
        with get_session() as db:
            with self.assertRaises(AdDailyError):
                save_photo(db, MON, "ch4", b"not-a-photo", content_type="text/plain", filename="notes.txt")
            with self.assertRaises(AdDailyError):
                save_photo(db, MON, "not-a-meter", JPEG, content_type="image/jpeg")
        with get_session() as db:
            _payload, _filename, count = export_photos_zip(db, on_date=MON)
        self.assertEqual(count, 0)

    def test_sheet_rows_follow_the_readings_and_feeds_sheets(self):
        fields = [row["field"].key for row in reading_sheet_rows() if row["kind"] == "field"]
        groups = [row["name"] for row in reading_sheet_rows() if row["kind"] == "group"]
        self.assertEqual(
            fields[:9],
            ["weather", "time", "initials", "ch4", "ch4_post", "h2s", "h2s_post", "o2", "o2_post"],
        )
        self.assertEqual(
            groups[:5],
            ["Gas quality", "Temperatures", "Tank levels", "Feedrate", "A2 meter hours"],
        )
        self.assertIn("m101", fields)
        self.assertIn("m574", fields)
        self.assertLess(fields.index("m101"), fields.index("fit_meter"))
        self.assertEqual(
            fields[fields.index("m101") : fields.index("m201")],
            [
                "m101",
                "m102",
                "m103",
                "m107",
                "m146",
                "m147",
                "m148",
                "m149",
                "m151",
            ],
        )
        self.assertNotIn("m104", fields)
        self.assertNotIn("m106", fields)
        self.assertEqual(
            fields[fields.index("m201") : fields.index("fit_meter")],
            [
                "m201",
                "m202",
                "m211",
                "m231",
                "m232",
                "m261",
                "m262",
                "m311",
                "m312",
                "m313",
                "m314",
                "m315",
                "m316",
                "m317",
                "m318",
                "m319",
                "m320",
                "m321",
                "m322",
                "m301",
                "m337",
                "m341",
                "m351",
                "m352",
                "m401",
                "m402",
                "m451",
                "m562",
                "m563",
                "m565",
                "m566",
                "m567",
                "m571",
                "m573",
                "m574",
            ],
        )
        labels = {
            row["field"].key: row["field"].label
            for row in reading_sheet_rows()
            if row["kind"] == "field"
        }
        self.assertEqual(labels["m202"], "Discharge Macerator")
        self.assertNotIn("m105", labels)
        self.assertNotIn("m251", labels)
        self.assertEqual(labels["m322"], "Rotary Valve 12")
        self.assertEqual(labels["m401"], "Digester Discharge Pump")
        self.assertEqual(labels["m402"], "Separator 1")
        self.assertEqual(labels["m567"], "Digester Heating Pump 3")
        self.assertIn("A3 meter hours", groups)
        self.assertIn("A4 meter hours", groups)
        self.assertIn("A5 meter hours", groups)
        self.assertIn("A6 meter hours", groups)
        self.assertIn("A7 meter hours", groups)
        self.assertIn("Meter output readings", groups)
        self.assertNotIn("FiTs", groups)
        self.assertNotIn("RHI", groups)
        self.assertEqual(
            fields[fields.index("m574") + 1 :],
            [
                "fit_meter",
                "chp_2_export",
                "chp_parasitic",
                "export_mpan",
                "import_mpan",
                "ad_site",
                "alh_farm_use_1",
                "alh_farm_use_2",
                "dryer_use",
                "chp_heat",
                "boiler_heat",
                "drier_heat",
                "digester_1_heat",
                "digester_2_heat",
                "digester_3_heat",
                "pasteurisation_heat",
                "biogas_boiler_1_gas",
                "biogas_boiler_2_gas",
                "chp_gas_flow",
            ],
        )
        self.assertEqual(
            fields[fields.index("pre_treatment_3") + 1 : fields.index("m101")],
            [
                "digestate_temp_1",
                "digestate_temp_2",
                "digestate_temp_3",
                "lt2",
                "pt6",
                "lt10",
                "separated_digestate",
                "pre_treatment_tank",
                "digestate_level",
                "digestate_gas_holder",
                "lt8",
                "feedrate_hmi",
            ],
        )

        keys = [column["key"] for column in feed_sheet_columns()]
        self.assertEqual(
            keys[:7],
            [
                "ferric_chloride",
                "ferric_hydroxide",
                "slurry_m3",
                "cattle_slurry",
                "residue_triolet_kg",
                "total_dry",
                "left_over_tmr",
            ],
        )
        self.assertEqual(keys[-1], "crisps")
        self.assertNotIn("total_feed_cost", keys)

    def test_sheet_puts_each_day_in_a_column_and_works_out_the_feed_totals(self):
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
            save_day(
                db,
                TUE,
                readings={"weather": "Dry 8°c", "time": "07:40", "initials": "MJ", "ch4": "54"},
                feeds={"slurry_m3": "26823", "ferric_hydroxide": "200kgs"},
            )
            save_day(
                db,
                WED,
                readings={"weather": "Wet 9.5°c", "ch4": "57.29", "m101": "5112"},
                feeds={"slurry_m3": "27052", **solids},
            )
        with get_session() as db:
            sheet = load_sheet(db, WED, days=3, today=THU)
        self.assertEqual([column["iso"] for column in sheet["columns"]], ["2026-12-07", "2026-12-08", "2026-12-09"])
        self.assertEqual(sheet["range_label"], "7–9 Dec 2026")
        self.assertEqual(sheet["prev_end"], "2026-12-06")
        self.assertEqual(sheet["next_end"], "2026-12-12")
        self.assertTrue(sheet["can_later"])
        monday, tuesday, wednesday = sheet["columns"]
        self.assertEqual(monday["reading_cells"]["weather"], "")
        self.assertFalse(monday["has_entry"])
        self.assertEqual(tuesday["reading_cells"]["weather"], "Dry 8°c")
        self.assertEqual(tuesday["reading_cells"]["time"], "07:40")
        self.assertEqual(tuesday["reading_cells"]["initials"], "MJ")
        self.assertEqual(wednesday["reading_cells"]["weather"], "Wet 9.5°c")
        self.assertEqual(wednesday["reading_cells"]["ch4"], "57.29")
        self.assertEqual(wednesday["reading_cells"]["m101"], "5112")
        self.assertEqual(tuesday["feed_cells"]["ferric_hydroxide"], "200kgs")
        self.assertEqual(wednesday["feed_cells"]["slurry_m3"], "27052")
        self.assertEqual(wednesday["feed_cells"]["cattle_slurry"], "229")
        self.assertEqual(wednesday["feed_cells"]["maize"], "2000")
        self.assertEqual(wednesday["feed_cells"]["total_dry"], "34360")
        self.assertTrue(wednesday["is_selected"])
        self.assertFalse(tuesday["is_selected"])

        with get_session() as db:
            narrow = load_sheet(db, WED, days=1, today=WED)
        self.assertEqual(narrow["columns"][0]["feed_cells"]["cattle_slurry"], "229")
        self.assertFalse(narrow["can_later"])

    def test_month_slider_defaults_to_last_month_and_this_month(self):
        with get_session() as db:
            window = resolve_sheet_window(db, None, None, today=date(2026, 12, 10))
        self.assertEqual(window["from"], "2026-11")
        self.assertEqual(window["to"], "2026-12")
        self.assertEqual(window["start"], date(2026, 11, 1))
        self.assertEqual(window["end"], date(2026, 12, 10))

        with get_session() as db:
            january = resolve_sheet_window(db, None, None, today=date(2026, 1, 4))
        self.assertEqual(january["from"], "2025-12")
        self.assertEqual(january["to"], "2026-01")
        self.assertEqual(january["start"], date(2025, 12, 1))
        self.assertEqual(january["end"], date(2026, 1, 4))

        with get_session() as db:
            save_day(db, date(2026, 3, 2), readings={"weather": "Dry"})
            march = resolve_sheet_window(db, "2026-05", "2026-03", today=date(2026, 12, 10))
        self.assertEqual(march["from"], "2026-03")
        self.assertEqual(march["to"], "2026-05")
        self.assertEqual(march["start"], date(2026, 3, 1))
        self.assertEqual(march["end"], date(2026, 5, 31))
        self.assertEqual(march["months"][0]["iso"], "2026-03")
        self.assertEqual(march["months"][-1]["iso"], "2026-12")

    def test_ad_menu_has_the_readings_feeds_and_parameters(self):
        from services.navigation import NAV_ITEMS

        ad = next(item for item in NAV_ITEMS if item["id"] == "ad")
        self.assertEqual(
            [(child["label"], child["endpoint"]) for child in ad["children"]],
            [
                ("Dashboard", "ad_dashboard"),
                ("Enter Meter Readings", "ad_daily"),
                ("Enter Daily Feeds", "ad_enter_feeds"),
                ("Daily Readings", "ad_readings"),
                ("Daily Feeds", "ad_feeds"),
                ("Costs", "ad_costs"),
                ("Parameters", "ad_parameters"),
            ],
        )

    def test_enter_daily_feeds_page_saves_amounts_and_calculates_slurry(self):
        import app as dashboard
        from services.auth import create_user, get_user_by_email

        email = "ad-enter-feeds@example.com"
        if get_user_by_email(email) is None:
            create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)

        solids = {
            "left_over_tmr": "10000",
            "maize": "2000",
            "bread": "1800",
            "bedding": "12000",
            "box_manure": "8560",
        }
        with get_session() as db:
            save_day(db, TUE, feeds={"slurry_m3": "26823"})
            save_day(
                db,
                WED,
                readings={"ch4": "57.29", "weather": "Wet"},
                feeds={"slurry_m3": "27052", "ferric_hydroxide": "200kgs", **solids},
            )

        page = client.get("/ad/enter-feeds?date=2026-12-09")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Enter Daily Feeds", html)
        self.assertIn('id="ad-enter-daily-feeds"', html)
        self.assertRegex(
            html,
            r'class="nav-sub-link is-active"\s+href="/ad/enter-feeds"\s*>\s*Enter Daily Feeds',
        )
        nav = html[html.index('aria-label="Main"'):html.index('class="sidebar-foot"')]
        meter = nav.index("Enter Meter Readings")
        enter_feeds = nav.index("Enter Daily Feeds")
        daily_readings = nav.index("Daily Readings", enter_feeds)
        self.assertLess(meter, enter_feeds)
        self.assertLess(enter_feeds, daily_readings)
        self.assertIn('href="/ad/enter-feeds?date=2026-12-08"', html)
        self.assertIn('name="entry_date" value="2026-12-09"', html)
        self.assertIn("Save Wednesday 9 Dec 2026", html)
        self.assertIn("These feeds are saved.", html)
        self.assertNotIn('name="cattle_slurry"', html)
        self.assertNotIn('name="total_dry"', html)
        slurry = html[html.index('id="cattle-slurry-calc"'):html.index('id="total-dry-calc"')]
        self.assertNotIn("<input", slurry)
        self.assertIn("Calculated", slurry)
        self.assertIn('id="cattle-slurry-value" aria-labelledby="cattle-slurry-label">229 m³</p>', slurry)
        self.assertIn('id="total-dry-value" aria-labelledby="total-dry-label">34360 kg</p>', html)
        total = html[html.index('id="total-dry-calc"'):html.index('id="field-slurry_m3"')]
        self.assertIn('<span class="ad-yesterday-caption">Yesterday</span>', total)
        self.assertIn('id="yesterday-total_dry"></span>', total)
        self.assertNotIn('id="yesterday-total_dry"></span><span class="ad-yesterday-unit">', total)
        self.assertIn('class="ad-yesterday" aria-readonly="true"', total)
        self.assertRegex(
            html,
            r'id="input-slurry_m3"[^>]*data-calc="delta"[^>]*data-yesterday="26823"[^>]*data-has-previous="1"',
        )
        self.assertIn("/static/js/ad-queue.js", html)
        for field in FEED_FIELDS:
            self.assertIn(f'name="{field.key}"', html)
            self.assertIn(field.label, html)
            if field.unit:
                self.assertIn(f'<span class="ad-unit">{field.unit}</span>', html)
            self.assertNotIn("cattle slurry", field.label.lower())

        missing = client.get("/ad/enter-feeds?date=2026-12-07")
        missing_html = missing.get_data(as_text=True)
        self.assertIn('id="cattle-slurry-value" aria-labelledby="cattle-slurry-label"></p>', missing_html)
        self.assertIn("Calculated", missing_html)
        self.assertIn("Enter today's slurry meter and yesterday's.", missing_html)
        self.assertNotIn('name="cattle_slurry"', missing_html)
        self.assertIn('id="yesterday-total_dry"></span>', missing_html)
        self.assertRegex(
            missing_html,
            r'id="input-slurry_m3"[^>]*data-yesterday=""[^>]*data-has-previous="0"',
        )

        waiting = client.get("/ad/enter-feeds?date=2026-12-10")
        waiting_html = waiting.get_data(as_text=True)
        self.assertIn('id="cattle-slurry-value" aria-labelledby="cattle-slurry-label"></p>', waiting_html)
        self.assertIn("Enter today's slurry meter.", waiting_html)
        self.assertIn(
            'id="yesterday-total_dry">34360</span><span class="ad-yesterday-unit">kg</span>',
            waiting_html,
        )
        self.assertRegex(
            waiting_html,
            r'id="input-slurry_m3"[^>]*data-yesterday="27052"[^>]*data-has-previous="1"',
        )
        self.assertNotIn('name="cattle_slurry"', waiting_html)

        form = {field.key: "" for field in FEED_FIELDS}
        form["entry_date"] = WED.isoformat()
        form["slurry_m3"] = "27080"
        form["maize"] = "1500"
        form["ferric_hydroxide"] = "200kgs"
        saved = client.post("/ad/enter-feeds", data=form, follow_redirects=True)
        saved_html = saved.get_data(as_text=True)
        self.assertIn("Saved 9 Dec 2026.", saved_html)
        self.assertIn('id="cattle-slurry-value" aria-labelledby="cattle-slurry-label">257 m³</p>', saved_html)
        self.assertIn('id="total-dry-value" aria-labelledby="total-dry-label">1500 kg</p>', saved_html)
        self.assertIn("Calculated", saved_html)
        with get_session() as db:
            loaded = load_day(db, WED)
        self.assertEqual(loaded["readings"]["ch4"], 57.29)
        self.assertEqual(loaded["readings"]["weather"], "Wet")
        self.assertEqual(loaded["feeds"]["slurry_m3"], 27080)
        self.assertEqual(loaded["feeds"]["maize"], 1500)
        self.assertEqual(loaded["feeds"]["ferric_hydroxide"], "200kgs")
        self.assertNotIn("left_over_tmr", loaded["feeds"])
        self.assertNotIn("cattle_slurry", loaded["feeds"])
        self.assertEqual(loaded["cattle_slurry_m3"], 257)

        rejected = client.post(
            "/ad/enter-feeds",
            data={**form, "maize": "lots"},
            follow_redirects=True,
        )
        rejected_html = rejected.get_data(as_text=True)
        self.assertIn("Maize needs a number.", rejected_html)
        self.assertIn('name="maize"', rejected_html)
        self.assertIn('value="lots"', rejected_html)
        self.assertNotIn('name="cattle_slurry"', rejected_html)
        with get_session() as db:
            kept = load_day(db, WED)
        self.assertEqual(kept["feeds"]["maize"], 1500)
        self.assertEqual(kept["readings"]["ch4"], 57.29)

    def test_ad_page_shows_the_sheets_and_keeps_the_day_form(self):
        import app as dashboard
        from services.auth import create_user, get_user_by_email

        email = "ad-sheet@example.com"
        if get_user_by_email(email) is None:
            create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)

        solids = {
            "left_over_tmr": "10000",
            "maize": "2000",
            "bread": "1800",
            "bedding": "12000",
            "box_manure": "8560",
        }
        with get_session() as db:
            save_day(db, TUE, feeds={"slurry_m3": "26823"})
            save_day(
                db,
                WED,
                readings={"weather": "Wet 9.5°c", "time": "07:45", "initials": "Craig", "ch4": "57.29", "m101": "5112"},
                feeds={"slurry_m3": "27052", "ferric_hydroxide": "200kgs", **solids},
            )

        entry = client.get("/ad?date=2026-12-09&view=readings")
        self.assertEqual(entry.status_code, 200)
        entry_html = entry.get_data(as_text=True)
        self.assertIn('id="ad-entry-readings"', entry_html)
        self.assertNotIn('id="ad-readings-sheet"', entry_html)
        self.assertNotIn('id="ad-feeds-sheet"', entry_html)
        self.assertIn("Enter Meter Readings", entry_html)
        self.assertIn("Daily Readings", entry_html)
        self.assertIn("Daily Feeds", entry_html)
        self.assertRegex(
            entry_html,
            r'class="nav-sub-link is-active"\s+href="/ad"\s*>\s*Enter Meter Readings',
        )
        self.assertIn('class="nav-sub is-open"', entry_html)
        self.assertIn('href="/ad/readings"', entry_html)
        self.assertIn('href="/ad/feeds"', entry_html)

        readings = client.get("/ad/readings?from=2026-11&to=2026-12")
        self.assertEqual(readings.status_code, 200)
        html = readings.get_data(as_text=True)
        self.assertIn('id="ad-readings-sheet"', html)
        self.assertNotIn('id="ad-entry-readings"', html)
        self.assertNotIn('name="weather"', html)
        self.assertRegex(
            html,
            r'class="nav-sub-link is-active"\s+href="/ad/readings"\s*>\s*Daily Readings',
        )
        self.assertLess(html.index('data-ad-field="weather"'), html.index('data-ad-field="time"'))
        self.assertLess(html.index('data-ad-field="time"'), html.index('data-ad-field="initials"'))
        self.assertLess(html.index('data-ad-field="initials"'), html.index(">Gas quality<"))
        self.assertLess(html.index(">Gas quality<"), html.index('data-ad-field="ch4"'))
        self.assertLess(html.index(">Gas quality<"), html.index(">Temperatures<"))
        self.assertLess(html.index(">Temperatures<"), html.index(">Tank levels<"))
        self.assertLess(html.index(">Tank levels<"), html.index(">A2 meter hours<"))
        self.assertIn("Liquid Macerator", html)
        self.assertIn("Stationary Mixer 3", html)
        self.assertIn('name="m103"', entry_html)
        self.assertIn('name="m149"', entry_html)
        self.assertNotIn("Hydraulic Pack", html)
        self.assertNotIn("Solids Feeder", html)
        self.assertLess(html.index('data-ad-field="m102"'), html.index('data-ad-field="m103"'))
        self.assertLess(html.index('data-ad-field="m103"'), html.index('data-ad-field="m107"'))
        self.assertNotIn('data-ad-field="m105"', html)
        self.assertNotIn('data-ad-field="m251"', html)
        self.assertNotIn('name="m105"', entry_html)
        self.assertNotIn('name="m251"', entry_html)
        self.assertLess(html.index('data-ad-field="m148"'), html.index('data-ad-field="m149"'))
        self.assertLess(html.index('data-ad-field="m149"'), html.index('data-ad-field="m151"'))
        self.assertIn("Pre Treatment Discharge Pump", html)
        self.assertIn("Discharge Macerator", html)
        self.assertIn("Rotary Valve 12", html)
        self.assertIn("Pasteuriser Heating Recirculation Pump", html)
        self.assertNotIn(">Spare<", html)
        self.assertNotIn("Digestate Recirculation Pump", html)
        self.assertIn("Separator 1", html)
        self.assertIn("CHP 1 Hot Water Pump", html)
        self.assertIn("Digester Heating Pump 3", html)
        self.assertNotIn("M203", html)
        self.assertNotIn("Rotary Valve No.1", html)
        self.assertNotIn("Condensate Sump Pump", html)
        self.assertNotIn("CHP Uni Hot Water Pump", html)
        self.assertLess(html.index(">A3 meter hours<"), html.index(">A4 meter hours<"))
        self.assertLess(html.index(">A6 meter hours<"), html.index(">A7 meter hours<"))
        self.assertLess(html.index(">A7 meter hours<"), html.index(">Meter output readings<"))
        self.assertIn("Wet 9.5°c", html)
        self.assertIn("57.29", html)
        self.assertIn("5112", html)
        self.assertIn("ad-sheet-scroll", html)
        self.assertIn('id="from-slider"', html)
        self.assertIn('id="to-slider"', html)
        self.assertIn('aria-label="From month"', html)
        self.assertIn('aria-label="To month"', html)
        self.assertIn('name="from" id="from-value" value="2026-11"', html)
        self.assertIn('name="to" id="to-value" value="2026-12"', html)
        self.assertIn('name="ch4"', entry_html)
        self.assertIn("Save Wednesday 9 Dec 2026", entry_html)
        with get_session() as db:
            window = resolve_sheet_window(db, "2026-11", "2026-12", today=date.today())
        newest = window["end"].isoformat()
        self.assertLess(html.index(f'data-ad-day="{newest}"'), html.index('data-ad-day="2026-12-09"'))
        self.assertLess(html.index('data-ad-day="2026-12-09"'), html.index('data-ad-day="2026-12-08"'))
        self.assertLess(html.index('data-ad-day="2026-12-08"'), html.index('data-ad-day="2026-11-01"'))
        self.assertIn("Digester Temperature No.1", html)
        self.assertIn("Digester Temperature No.2", html)
        self.assertIn("Digester Temperature No.3", html)
        self.assertIn("Pre-Treatment No.1 Temperature", html)
        self.assertIn("Pre-Treatment No.2 Temperature", html)
        self.assertIn("Pre-Treatment No.3 Temperature", html)
        self.assertIn('data-ad-field="pre_treatment_1"', html)
        self.assertIn('name="pre_treatment_1"', entry_html)
        self.assertNotIn("Hydrolysis Tank", html)
        self.assertLess(html.index('data-ad-field="tt3"'), html.index('data-ad-field="tt5"'))
        self.assertLess(html.index('data-ad-field="tt6"'), html.index('data-ad-field="pre_treatment_1"'))
        self.assertIn("Buffer Tank Level", html)
        self.assertIn("Primary Digester Level", html)
        self.assertIn("Digestate Storage Level", html)
        self.assertIn("Separated Digestate Level", html)
        self.assertIn("Pre-Treatment Tank Level", html)
        self.assertIn("Digestate Gas Holder Level", html)
        self.assertIn("Combined Gas Holder Level", html)
        self.assertIn('name="separated_digestate"', entry_html)
        self.assertNotIn("Digestate Tank Level", html)
        self.assertLess(html.index('data-ad-field="lt2"'), html.index('data-ad-field="pt6"'))
        self.assertLess(html.index('data-ad-field="pt6"'), html.index('data-ad-field="lt10"'))
        self.assertLess(html.index('data-ad-field="lt10"'), html.index('data-ad-field="separated_digestate"'))
        self.assertLess(html.index('data-ad-field="separated_digestate"'), html.index('data-ad-field="pre_treatment_tank"'))
        self.assertLess(html.index('data-ad-field="pre_treatment_tank"'), html.index('data-ad-field="digestate_level"'))
        self.assertLess(html.index('data-ad-field="digestate_level"'), html.index('data-ad-field="digestate_gas_holder"'))
        self.assertLess(html.index('data-ad-field="digestate_gas_holder"'), html.index('data-ad-field="lt8"'))
        self.assertLess(html.index('data-ad-field="pre_treatment_3"'), html.index('data-ad-field="digestate_temp_1"'))
        self.assertLess(html.index('data-ad-field="digestate_temp_1"'), html.index('data-ad-field="digestate_temp_2"'))
        self.assertLess(html.index('data-ad-field="digestate_temp_3"'), html.index('data-ad-field="lt2"'))
        self.assertIn("Digestate temp 1", html)
        self.assertIn("Digestate temp 2", html)
        self.assertIn("Digestate temp 3", html)
        self.assertIn("Feedrate from HMI", html)
        self.assertIn('name="digestate_temp_1"', entry_html)
        self.assertIn('name="feedrate_hmi"', entry_html)
        self.assertLess(html.index('data-ad-field="lt8"'), html.index('data-ad-field="feedrate_hmi"'))
        self.assertLess(html.index('data-ad-field="feedrate_hmi"'), html.index('data-ad-field="m101"'))
        self.assertIn("Meter output readings", html)
        self.assertIn("CHP 1 Export (733) Meter", html)
        self.assertIn("CHP 2 Export KW", html)
        self.assertIn("CHP1 Import (306) Meter", html)
        self.assertIn("Export MPAN", html)
        self.assertIn("Import MPAN", html)
        self.assertIn("AD Site", html)
        self.assertNotIn("CT1200", html)
        self.assertNotIn("CT1250", html)
        self.assertIn("ALH FARM Use 1", html)
        self.assertIn("ALH FARM Use 2", html)
        self.assertIn("Dryer Use", html)
        self.assertIn("Digester 3 (446)", html)
        self.assertIn("Pasteurisation Heat Meter (452)", html)
        self.assertNotIn("Pasteursation", html)
        named = {
            row["field"].key: row["field"].label
            for row in reading_sheet_rows()
            if row["kind"] == "field"
        }
        self.assertEqual(
            [named[key] for key in (
                "chp_heat",
                "drier_heat",
                "digester_1_heat",
                "digester_2_heat",
                "digester_3_heat",
                "pasteurisation_heat",
                "biogas_boiler_1_gas",
                "biogas_boiler_2_gas",
                "chp_gas_flow",
            )],
            [
                "CHP Heat Meter (772)",
                "Dryer Heat Meter (475)",
                "Digester 1 (218)",
                "Digester 2 (451)",
                "Digester 3 (446)",
                "Pasteurisation Heat Meter (452)",
                "Biogas Boiler 1 Gas Flow",
                "Biogas Boiler 2 Gas Flow chp2",
                "CHP Gas flow meter",
            ],
        )
        self.assertIn("CHP Gas flow meter", html)
        self.assertIn('name="chp_2_export"', entry_html)
        self.assertNotIn("FiT Meter", html)
        self.assertNotIn("CHP Parasitic", html)
        self.assertNotIn(">Hydrolysis<", html)
        self.assertLess(html.index('data-ad-field="m574"'), html.index(">Meter output readings<"))
        self.assertLess(html.index(">Meter output readings<"), html.index('data-ad-field="fit_meter"'))
        self.assertLess(html.index('data-ad-field="fit_meter"'), html.index('data-ad-field="chp_gas_flow"'))
        self.assertNotIn("Drying floor", html)
        self.assertNotIn("CHP Efficiency", html)
        self.assertNotIn("feed cost", html.lower())
        for field in READING_FIELDS:
            self.assertIn(f'name="{field.key}"', entry_html)
            self.assertIn(field.label, entry_html)
            self.assertIn(f'data-ad-field="{field.key}"', html)

        feeds = client.get("/ad/feeds?from=2026-11&to=2026-12")
        self.assertEqual(feeds.status_code, 200)
        feed_html = feeds.get_data(as_text=True)
        self.assertIn('id="ad-feeds-sheet"', feed_html)
        self.assertNotIn('id="ad-entry-feeds"', feed_html)
        self.assertNotIn('name="slurry_m3"', feed_html)
        self.assertRegex(
            feed_html,
            r'class="nav-sub-link is-active"\s+href="/ad/feeds"\s*>\s*Daily Feeds',
        )
        self.assertIn('data-ad-feed="slurry_m3"', feed_html)
        self.assertIn('data-ad-feed="cattle_slurry"', feed_html)
        self.assertIn('data-ad-feed="maize"', feed_html)
        self.assertRegex(feed_html, r'data-ad-day="2026-12-09"[^>]*>\s*27052\s*<')
        self.assertRegex(feed_html, r'data-ad-feed="cattle_slurry" data-ad-day="2026-12-09">\s*229\s*<')
        self.assertRegex(feed_html, r'data-ad-feed="total_dry" data-ad-day="2026-12-09">\s*34360\s*<')
        self.assertRegex(feed_html, r'data-ad-feed="maize" data-ad-day="2026-12-09">\s*2000\s*<')
        self.assertIn("200kgs", feed_html)
        self.assertIn('id="from-slider"', feed_html)
        self.assertIn('id="to-slider"', feed_html)
        self.assertLess(
            feed_html.index(f'data-ad-day="{newest}"'),
            feed_html.index('data-ad-feed="slurry_m3" data-ad-day="2026-12-09"'),
        )
        self.assertLess(
            feed_html.index('data-ad-feed="slurry_m3" data-ad-day="2026-12-09"'),
            feed_html.index('data-ad-feed="slurry_m3" data-ad-day="2026-11-01"'),
        )

        feed_entry = client.get("/ad?date=2026-12-09&view=feeds")
        self.assertEqual(feed_entry.status_code, 200)
        feed_entry_html = feed_entry.get_data(as_text=True)
        self.assertIn('id="ad-entry-feeds"', feed_entry_html)
        self.assertNotIn('id="ad-feeds-sheet"', feed_entry_html)
        self.assertIn("Cattle slurry today", feed_entry_html)
        self.assertIn("Total dry feed", feed_entry_html)
        for field in FEED_FIELDS:
            self.assertIn(f'name="{field.key}"', feed_entry_html)
            self.assertIn(field.label, feed_entry_html)
            self.assertIn(f'data-ad-feed="{field.key}"', feed_html)

        photos = client.get("/ad?date=2026-12-09&view=photos")
        self.assertEqual(photos.status_code, 200)
        photos_html = photos.get_data(as_text=True)
        self.assertIn("Which meters need a photo", photos_html)
        self.assertIn('name="days_m101"', photos_html)
        self.assertIn("Download photos", photos_html)
        self.assertLess(
            photos_html.index("Download photos"),
            photos_html.index("Which meters need a photo"),
        )

    def test_rounding_matches_excel_integer_format(self):
        self.assertEqual(round_half_away_from_zero("49.08"), 49)
        self.assertEqual(round_half_away_from_zero(49.5), 50)
        self.assertEqual(round_half_away_from_zero(48.5), 49)
        self.assertEqual(round_half_away_from_zero(2.5), 3)
        self.assertEqual(round_half_away_from_zero(-1.5), -2)
        self.assertEqual(round_half_away_from_zero(-2.5), -3)
        tt1 = next(field for field in READING_FIELDS if field.key == "tt1")
        self.assertIsNone(calculated_figure(tt1, None, None, False))
        self.assertIsNone(calculated_figure(tt1, "", None, True))
        self.assertEqual(calculated_figure(tt1, 40.51, None, False), 41)
        self.assertEqual(calculated_figure(tt1, 40.49, None, False), 40)

    def test_meter_difference_uses_yesterday_and_treats_zero_today_as_zero(self):
        m101 = next(field for field in READING_FIELDS if field.key == "m101")
        fit = next(field for field in READING_FIELDS if field.key == "fit_meter")
        self.assertEqual(calculated_figure(m101, 5116, 5112, True), 4)
        self.assertEqual(calculated_figure(fit, 100.6, 90.1, True), 11)
        self.assertEqual(calculated_figure(m101, 80, None, True), 80)
        self.assertEqual(calculated_figure(m101, 0, 5112, True), 0)
        self.assertEqual(calculated_figure(m101, 0, 5112, False), 0)
        self.assertEqual(calculated_figure(m101, None, 5112, True), 0)
        self.assertEqual(calculated_figure(m101, "", None, False), 0)
        self.assertIsNone(calculated_figure(m101, 5116, None, False))
        self.assertIsNone(calculated_figure(fit, 12.4, None, False))

    def test_colour_uses_saved_limits_and_ignores_equals(self):
        tt1 = next(field for field in READING_FIELDS if field.key == "tt1")
        m101 = next(field for field in READING_FIELDS if field.key == "m101")
        self.assertEqual(limit_tone(41, 35, 40), "above")
        self.assertEqual(limit_tone(40, 35, 40), "")
        self.assertEqual(limit_tone(34, 35, 40), "below")
        self.assertEqual(limit_tone(35, 35, 40), "")
        self.assertEqual(limit_tone(0, None, 5), "")
        self.assertEqual(limit_tone(6, None, 5), "above")
        self.assertEqual(limit_tone(None, 35, 40), "")
        self.assertEqual(limit_colour(tt1, "below"), "blue")
        self.assertEqual(limit_colour(tt1, "above"), "red")
        self.assertEqual(limit_colour(tt1, ""), "")
        self.assertEqual(limit_colour(m101, "below"), "red")
        self.assertEqual(limit_colour(m101, "above"), "red")

        with get_session() as db:
            save_day(db, WED, readings={"tt1": "49.08", "m101": "100", "fit_meter": "250"})
            sheet = load_sheet(db, WED, days=2, today=THU)
        tuesday, wednesday = sheet["columns"]
        self.assertEqual(tuesday["iso"], "2026-12-08")
        self.assertFalse(tuesday["has_entry"])
        self.assertEqual(wednesday["reading_cells"]["tt1"], "49.08")
        self.assertEqual(wednesday["calculated_cells"]["tt1"], "49")
        self.assertEqual(wednesday["calculated_cells"]["m101"], "")
        self.assertEqual(wednesday["calculated_tones"]["m101"], "")
        self.assertEqual(wednesday["calculated_cells"]["fit_meter"], "")
        self.assertEqual(tuesday["calculated_cells"]["m101"], "0")
        self.assertEqual(tuesday["calculated_cells"]["fit_meter"], "0")
        self.assertEqual(tuesday["calculated_tones"]["m101"], "")

        with get_session() as db:
            save_day(db, TUE, readings={"m101": "90"})
            save_day(db, WED, readings={"tt1": "49.08", "m101": "0", "fit_meter": "250"})
            zero_today = load_sheet(db, WED, days=1, today=THU)
        self.assertEqual(zero_today["columns"][0]["calculated_cells"]["m101"], "0")

        with get_session() as db:
            save_day(db, WED, readings={"tt1": "49.08", "m101": "100", "fit_meter": "250"})
            save_reading_parameters(db, {"high_tt1": "49", "low_tt1": "35"})
            equal = load_sheet(db, WED, days=1, today=THU)
        self.assertEqual(equal["columns"][0]["calculated_cells"]["tt1"], "49")
        self.assertEqual(equal["columns"][0]["calculated_tones"]["tt1"], "")
        self.assertEqual(equal["columns"][0]["calculated_cells"]["m101"], "10")
        self.assertEqual(equal["columns"][0]["reading_cells"]["tt1"], "49.08")

        with get_session() as db:
            save_reading_parameters(
                db,
                {"high_tt1": "40", "low_tt1": "35", "low_m101": "12", "high_m101": "20"},
            )
            coloured = load_sheet(db, WED, days=1, today=THU)
        self.assertEqual(coloured["columns"][0]["calculated_tones"]["tt1"], "above")
        self.assertEqual(coloured["columns"][0]["calculated_colours"]["tt1"], "red")
        self.assertEqual(coloured["columns"][0]["calculated_tones"]["m101"], "below")
        self.assertEqual(coloured["columns"][0]["calculated_colours"]["m101"], "red")
        self.assertEqual(coloured["columns"][0]["calculated_colours"]["fit_meter"], "")
        self.assertEqual(coloured["parameters"]["tt1"]["high_label"], "40")
        self.assertEqual(coloured["parameters"]["tt1"]["low_label"], "35")

        digestate = next(field for field in READING_FIELDS if field.key == "digestate_temp_1")
        feedrate = next(field for field in READING_FIELDS if field.key == "feedrate_hmi")
        self.assertEqual(calc_kind(digestate), "round")
        self.assertEqual(calc_kind(feedrate), "round")
        self.assertIsNone(calculated_figure(digestate, "", None, True))
        with get_session() as db:
            save_day(
                db,
                WED,
                readings={
                    "digestate_temp_1": "46.6",
                    "digestate_temp_2": "48.5",
                    "digestate_temp_3": "34.2",
                    "feedrate_hmi": "11999.4",
                    "lt2": "29.2",
                },
            )
            extra = load_sheet(db, WED, days=1, today=THU)
        column = extra["columns"][0]
        self.assertEqual(column["reading_cells"]["digestate_temp_1"], "46.6")
        self.assertEqual(column["calculated_cells"]["digestate_temp_1"], "47")
        self.assertEqual(column["calculated_tones"]["digestate_temp_1"], "")
        self.assertEqual(column["calculated_colours"]["digestate_temp_1"], "")
        self.assertEqual(column["calculated_cells"]["digestate_temp_2"], "49")
        self.assertEqual(column["calculated_tones"]["digestate_temp_2"], "above")
        self.assertEqual(column["calculated_colours"]["digestate_temp_2"], "red")
        self.assertEqual(column["calculated_cells"]["digestate_temp_3"], "34")
        self.assertEqual(column["calculated_tones"]["digestate_temp_3"], "below")
        self.assertEqual(column["calculated_colours"]["digestate_temp_3"], "blue")
        self.assertEqual(column["calculated_cells"]["feedrate_hmi"], "11999")
        self.assertEqual(column["calculated_tones"]["feedrate_hmi"], "below")
        self.assertEqual(column["calculated_colours"]["feedrate_hmi"], "red")
        self.assertEqual(column["calculated_cells"]["lt2"], "29")
        self.assertEqual(column["calculated_tones"]["lt2"], "below")
        self.assertEqual(column["calculated_colours"]["lt2"], "red")

    def test_sheet_parameters_match_the_spreadsheet_and_a_save_does_not_touch_readings(self):
        both = [key for key, low, high in PARAMETER_SEEDS if low is not None and high is not None]
        high_only = [key for key, low, high in PARAMETER_SEEDS if low is None and high is not None]
        low_only = [key for key, low, high in PARAMETER_SEEDS if low is not None and high is None]
        self.assertEqual(len(both), 20)
        self.assertEqual(len(high_only), 60)
        self.assertEqual(low_only, [])
        seeds = {key: (low, high) for key, low, high in PARAMETER_SEEDS}
        self.assertNotIn("m105", seeds)
        self.assertNotIn("m251", seeds)
        self.assertEqual(seeds["tt1"], (35, 40))
        self.assertEqual(seeds["tt5"], (45, 80))
        self.assertEqual(seeds["tt6"], (40, 75))
        self.assertEqual(seeds["separated_digestate"], (6, 85))
        self.assertEqual(seeds["digestate_level"], (80, 112))
        self.assertEqual(seeds["digestate_temp_1"], (35, 47))
        self.assertEqual(seeds["digestate_temp_2"], (35, 48))
        self.assertEqual(seeds["digestate_temp_3"], (35, 48))
        self.assertEqual(seeds["lt8"], (85, 120))
        self.assertEqual(seeds["feedrate_hmi"], (12000, 25000))
        self.assertEqual(seeds["m101"], (None, 5))
        self.assertEqual(seeds["m102"], (None, 12))
        self.assertEqual(seeds["m301"], (None, 10))
        self.assertEqual(seeds["m574"], (None, 25))
        self.assertEqual(seeds["fit_meter"], (None, 12000))
        self.assertEqual(seeds["import_mpan"], (None, 1))
        self.assertEqual(seeds["ad_site"], (None, 2000))
        self.assertEqual(seeds["dryer_use"], (None, 750))
        self.assertEqual(seeds["chp_heat"], (None, 12))
        self.assertNotIn("ch4", seeds)
        self.assertNotIn("ch4_post", seeds)
        self.assertNotIn("h2s", seeds)
        self.assertNotIn("h2s_post", seeds)
        self.assertNotIn("o2", seeds)
        self.assertNotIn("o2_post", seeds)
        self.assertNotIn("chp_2_export", seeds)
        self.assertNotIn("alh_farm_use_1", seeds)
        self.assertNotIn("alh_farm_use_2", seeds)
        self.assertNotIn("m104", seeds)
        self.assertNotIn("m106", seeds)
        self.assertNotIn("m203", seeds)

        with get_session() as db:
            db.query(AdReadingParameter).delete(synchronize_session=False)
        init_db()
        with get_session() as db:
            stored = load_reading_parameters(db)
        self.assertEqual(stored["tt1"]["low"], 35)
        self.assertEqual(stored["tt1"]["high"], 40)
        self.assertEqual(stored["digestate_temp_1"]["low"], 35)
        self.assertEqual(stored["digestate_temp_1"]["high"], 47)
        self.assertEqual(stored["feedrate_hmi"]["low"], 12000)
        self.assertEqual(stored["feedrate_hmi"]["high"], 25000)
        self.assertIsNone(stored["m101"]["low"])
        self.assertEqual(stored["m101"]["high"], 5)
        self.assertEqual(stored["import_mpan"]["high"], 1)

        with get_session() as db:
            save_day(db, WED, readings={"ch4": "57.29", "tt1": "39.34", "m101": "5112"})
            before = db.query(AdDailyEntry).filter_by(entry_date=WED).one()
            readings_json = before.readings_json
            feeds_json = before.feeds_json
            save_reading_parameters(
                db,
                {"low_tt1": "30", "high_tt1": "48", "low_m101": "", "high_m101": "8"},
                updated_by="tester@example.com",
            )
            after = db.query(AdDailyEntry).filter_by(entry_date=WED).one()
        self.assertEqual(after.readings_json, readings_json)
        self.assertEqual(after.feeds_json, feeds_json)
        with get_session() as db:
            stored = load_reading_parameters(db)
        self.assertEqual(stored["tt1"]["low"], 30)
        self.assertEqual(stored["tt1"]["high"], 48)
        self.assertIsNone(stored["m101"]["low"])
        self.assertEqual(stored["m101"]["high"], 8)

        init_db()
        with get_session() as db:
            stored = load_reading_parameters(db)
            loaded = load_day(db, WED)
        self.assertEqual(stored["tt1"]["high"], 48)
        self.assertEqual(loaded["readings"]["ch4"], 57.29)
        self.assertEqual(loaded["readings"]["tt1"], 39.34)
        self.assertEqual(loaded["readings"]["m101"], 5112)

        with self.assertRaises(AdDailyError):
            with get_session() as db:
                save_reading_parameters(db, {"high_tt1": "hot", "low_tt1": "30"})
        with get_session() as db:
            stored = load_reading_parameters(db)
        self.assertEqual(stored["tt1"]["high"], 48)

    def test_parameters_page_saves_for_an_ad_user_and_colours_the_calculated_table(self):
        import app as dashboard
        from services.auth import create_user, get_user_by_email

        email = "ad-params@example.com"
        if get_user_by_email(email) is None:
            create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
        with get_session() as db:
            db.query(AdReadingParameter).delete(synchronize_session=False)
        init_db()
        with get_session() as db:
            save_day(db, TUE, readings={"m101": "1000", "tt1": "40"})
            save_day(
                db,
                WED,
                readings={"m101": "1008", "tt1": "49.08", "tt2": "34.2", "lt2": "20", "ch4": "57.29"},
            )

        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)

        page = client.get("/ad/parameters")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertRegex(
            html,
            r'class="nav-sub-link is-active"\s+href="/ad/parameters"\s*>\s*Parameters',
        )
        self.assertIn('name="low_tt1"', html)
        self.assertIn('name="high_tt1"', html)
        self.assertIn('value="35"', html)
        self.assertIn('value="40"', html)
        self.assertIn('name="high_m101"', html)
        self.assertIn('name="low_m101"', html)
        self.assertNotIn('name="low_ch4"', html)
        self.assertNotIn('name="high_chp_2_export"', html)
        self.assertNotIn("Hydraulic Pack", html)
        self.assertNotIn("M104", html)
        self.assertNotIn("M203", html)
        self.assertIn("Digester Temperature No.1", html)
        self.assertIn("Sump Pump", html)

        saved = client.post(
            "/ad/parameters",
            data={"low_tt1": "36", "high_tt1": "42", "high_m101": "6", "low_m101": ""},
            follow_redirects=True,
        )
        self.assertEqual(saved.status_code, 200)
        saved_html = saved.get_data(as_text=True)
        self.assertIn("Parameters saved.", saved_html)
        self.assertRegex(saved_html, r'name="low_tt1"[^>]*value="36"')
        self.assertRegex(saved_html, r'name="high_tt1"[^>]*value="42"')
        self.assertRegex(saved_html, r'name="high_m101"[^>]*value="6"')
        self.assertRegex(saved_html, r'name="low_m101"[^>]*value=""')

        with get_session() as db:
            loaded = load_day(db, WED)
        self.assertEqual(loaded["readings"]["tt1"], 49.08)
        self.assertEqual(loaded["readings"]["m101"], 1008)
        self.assertEqual(loaded["readings"]["ch4"], 57.29)

        calculated = client.get("/ad/readings?from=2026-12&to=2026-12")
        self.assertEqual(calculated.status_code, 200)
        calculated_html = calculated.get_data(as_text=True)
        self.assertIn('data-readings-mode="calculated"', calculated_html)
        self.assertIn(">Calculated<", calculated_html)
        self.assertIn("Actual readings", calculated_html)
        self.assertIn("Low 36", calculated_html)
        self.assertIn("High 42", calculated_html)
        self.assertIn("High 6", calculated_html)
        self.assertRegex(
            calculated_html,
            r'data-ad-field="tt1"[\s\S]*?class="[^"]*is-red[^"]*"[^>]*data-ad-day="2026-12-09"[^>]*>\s*49\s*<',
        )
        self.assertRegex(
            calculated_html,
            r'data-ad-field="tt2"[\s\S]*?class="[^"]*is-blue[^"]*"[^>]*data-ad-day="2026-12-09"[^>]*>\s*34\s*<',
        )
        self.assertRegex(
            calculated_html,
            r'data-ad-field="lt2"[\s\S]*?class="[^"]*is-red[^"]*"[^>]*data-ad-day="2026-12-09"[^>]*>\s*20\s*<',
        )
        self.assertRegex(
            calculated_html,
            r'data-ad-field="m101"[\s\S]*?class="[^"]*is-red[^"]*"[^>]*data-ad-day="2026-12-09"[^>]*>\s*8\s*<',
        )
        self.assertRegex(
            calculated_html,
            r'data-ad-field="tt1"[\s\S]*?class="(?![^"]*\bis-(?:red|blue)\b)[^"]*"[^>]*data-ad-day="2026-12-08"[^>]*>\s*40\s*<',
        )
        self.assertIn("57.29", calculated_html)
        gas = calculated_html[calculated_html.index('data-ad-field="ch4"'):calculated_html.index('data-ad-field="h2s"')]
        self.assertNotIn("is-red", gas)
        self.assertNotIn("is-blue", gas)

        actual = client.get("/ad/readings?from=2026-12&to=2026-12&mode=actual")
        actual_html = actual.get_data(as_text=True)
        self.assertIn('data-readings-mode="actual"', actual_html)
        self.assertIn("49.08", actual_html)
        self.assertNotIn("is-red", actual_html)
        self.assertNotIn("is-blue", actual_html)
        self.assertNotIn("Low 36", actual_html)
        self.assertIn('name="mode" value="actual"', actual_html)

        rejected = client.post(
            "/ad/parameters",
            data={"low_tt1": "nope", "high_tt1": "42"},
            follow_redirects=True,
        )
        self.assertIn("needs a number", rejected.get_data(as_text=True))
        with get_session() as db:
            stored = load_reading_parameters(db)
        self.assertEqual(stored["tt1"]["low"], 36)
        self.assertEqual(stored["tt1"]["high"], 42)

    def test_removed_meters_stay_in_stored_history(self):
        with get_session() as db:
            db.add(
                AdDailyEntry(
                    entry_date=THU,
                    readings_json='{"ch4": 50, "m105": 1200, "m251": 40}',
                    feeds_json="{}",
                    updated_by="",
                )
            )
        with get_session() as db:
            save_day(db, THU, readings={"ch4": "51", "m101": "8"})
        with get_session() as db:
            loaded = load_day(db, THU)
        self.assertEqual(loaded["readings"]["ch4"], 51)
        self.assertEqual(loaded["readings"]["m101"], 8)
        self.assertEqual(loaded["readings"]["m105"], 1200)
        self.assertEqual(loaded["readings"]["m251"], 40)
        self.assertNotIn("m105", [field.key for field in READING_FIELDS])
        self.assertNotIn("m251", [field.key for field in READING_FIELDS])

    def test_failed_save_is_queued_then_posted(self):
        script = os.path.join(os.path.dirname(__file__), "ad_queue_client.js")
        completed = subprocess.run(
            ["node", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_photo_ok_moves_to_the_next_empty_reading(self):
        script = os.path.join(os.path.dirname(__file__), "ad_photo_advance_client.js")
        completed = subprocess.run(
            ["node", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_queued_post_saves_and_an_older_copy_does_not_overwrite(self):
        import app as dashboard
        from services.auth import create_user, get_user_by_email

        email = "ad-queue@example.com"
        if get_user_by_email(email) is None:
            create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)

        with get_session() as db:
            save_day(db, THU, readings={"ch4": "54.1"})
            stamp = load_day(db, THU)["updated_at"]
        self.assertTrue(stamp)

        accepted = client.post(
            "/ad",
            data={
                "action": "save-day",
                "client_save": "1",
                "entry_date": THU.isoformat(),
                "view": "readings",
                "base_updated_at": stamp,
                "queued_at": "2026-12-11T09:00:00.000Z",
                "ch4": "61",
                "photo_ch4": (io.BytesIO(JPEG), "ch4.jpg"),
            },
        )
        self.assertEqual(accepted.status_code, 200)
        accepted_body = accepted.get_json()
        self.assertEqual(accepted_body["status"], "saved")
        self.assertTrue(accepted_body["saved"])
        self.assertEqual(accepted_body["message"], "These readings are saved.")
        with get_session() as db:
            loaded = load_day(db, THU)
            photos = db.query(AdMeterPhoto).filter_by(entry_date=THU).all()
        self.assertEqual(loaded["readings"]["ch4"], 61)
        self.assertEqual(len(photos), 1)
        self.assertEqual(photos[0].meter_key, "ch4")

        stale = client.post(
            "/ad",
            data={
                "action": "save-day",
                "client_save": "1",
                "entry_date": THU.isoformat(),
                "view": "readings",
                "base_updated_at": stamp,
                "queued_at": "2026-12-11T08:00:00.000Z",
                "ch4": "99",
            },
        )
        stale_body = stale.get_json()
        self.assertEqual(stale.status_code, 200)
        self.assertEqual(stale_body["status"], "stale")
        self.assertFalse(stale_body["saved"])
        self.assertNotEqual(stale_body["message"], "These readings are saved.")
        with get_session() as db:
            loaded = load_day(db, THU)
            photos = db.query(AdMeterPhoto).filter_by(entry_date=THU).all()
        self.assertEqual(loaded["readings"]["ch4"], 61)
        self.assertEqual(len(photos), 1)

    def test_reading_form_embeds_yesterday_and_saved_limits(self):
        import app as dashboard
        from services.auth import create_user, get_user_by_email

        email = "ad-limits@example.com"
        if get_user_by_email(email) is None:
            create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)

        with get_session() as db:
            save_day(db, TUE, readings={"ch4": "54.1", "tt1": "36"})
            save_reading_parameters(
                db,
                {"low_tt1": "35", "high_tt1": "40", "low_m101": "", "high_m101": "5"},
            )

        page = client.get("/ad?date=2026-12-09&view=readings")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("These readings are not saved yet.", html)
        self.assertNotIn(">✓<", html)
        self.assertIn('id="yesterday-ch4">54.1</span><span class="ad-yesterday-unit">%</span>', html)
        self.assertIn('id="yesterday-tt1">36</span><span class="ad-yesterday-unit">°C</span>', html)
        self.assertIn('id="yesterday-m101"></span>', html)
        self.assertNotIn('id="yesterday-m101"></span><span class="ad-yesterday-unit">', html)
        self.assertRegex(
            html,
            r'id="input-tt1"[^>]*data-calc="round"[^>]*data-yesterday="36"[^>]*data-has-previous="1"[^>]*data-low="35"[^>]*data-high="40"',
        )
        self.assertRegex(
            html,
            r'id="input-m101"[^>]*data-calc="delta"[^>]*data-yesterday=""[^>]*data-has-previous="1"[^>]*data-low=""[^>]*data-high="5"',
        )
        self.assertIn("/static/js/ad-queue.js", html)

        with get_session() as db:
            save_day(db, WED, readings={"ch4": "55", "tt1": "37"})
        saved = client.get("/ad?date=2026-12-09&view=readings")
        saved_html = saved.get_data(as_text=True)
        self.assertIn("These readings are saved.", saved_html)
        self.assertIn('id="adSaveStatus"', saved_html)
        status = saved_html[saved_html.index('id="adSaveStatus"'):saved_html.index('id="adSaveStatus"') + 220]
        self.assertIn("These readings are saved.", status)
        self.assertNotIn("✓", status)
        self.assertNotIn("✔", status)

    def test_dashboard_tiles_are_readings_outside_limits_on_the_latest_day(self):
        import re

        import app as dashboard
        from services.auth import create_user, get_user_by_email

        with get_session() as db:
            db.query(AdReadingParameter).delete(synchronize_session=False)
        init_db()
        with get_session() as db:
            save_reading_parameters(db, {"low_tt3": "35", "high_tt3": ""})
            save_day(db, TUE, readings={"m101": "100"})
            save_day(
                db,
                WED,
                readings={
                    "tt1": "40.49",
                    "tt2": "34.2",
                    "tt3": "90",
                    "digestate_temp_1": "46.6",
                    "feedrate_hmi": "11999.4",
                    "m101": "112",
                    "m102": "0",
                    "ch4": "57.29",
                },
            )
            save_day(db, THU, feeds={"slurry_m3": "27052"})
            board = reading_dashboard(db)
        self.assertEqual(board["iso"], "2026-12-09")
        self.assertEqual(board["label"], "Wednesday 9 Dec 2026")
        self.assertEqual(
            [(tile["key"], tile["figure"], tile["tone"], tile["note"]) for tile in board["tiles"]],
            [
                ("tt2", "34", "below", "Below the low of 35"),
                ("feedrate_hmi", "11999", "below", "Below the low of 12000"),
                ("m101", "12", "above", "Above the high of 5"),
            ],
        )

        email = "ad-dashboard@example.com"
        if get_user_by_email(email) is None:
            create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)

        page = client.get("/ad/dashboard")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        nav = html[html.index('aria-label="Main"'):html.index('class="sidebar-foot"')]
        self.assertLess(nav.index('href="/ad/dashboard"'), nav.index("Enter Meter Readings"))
        meter = nav.index("Enter Meter Readings")
        enter_feeds = nav.index("Enter Daily Feeds")
        daily_readings = nav.index("Daily Readings", enter_feeds)
        daily_feeds = nav.index("Daily Feeds", daily_readings)
        parameters = nav.index("Parameters", daily_feeds)
        self.assertLess(meter, enter_feeds)
        self.assertLess(enter_feeds, daily_readings)
        self.assertLess(daily_readings, daily_feeds)
        self.assertLess(daily_feeds, parameters)
        self.assertRegex(
            html,
            r'class="nav-sub-link is-active"\s+href="/ad/dashboard"\s*>\s*Dashboard',
        )
        self.assertEqual(
            re.findall(r'data-ad-alert="([^"]+)"', html),
            ["tt2", "feedrate_hmi", "m101"],
        )
        self.assertIn("Digester Temperature No.2", html)
        self.assertIn("Feedrate from HMI", html)
        self.assertIn("Sump Pump", html)
        self.assertRegex(
            html,
            r'class="ad-alert-tile is-blue"[^>]*data-ad-alert="tt2"[\s\S]*?'
            r'class="ad-alert-name">[\s\S]*?Digester Temperature No\.2[\s\S]*?</p>[\s\S]*?'
            r'class="ad-alert-figure">34<span class="ad-unit">°C</span></p>[\s\S]*?'
            r'Below the low of 35',
        )
        self.assertNotRegex(
            html,
            r'data-ad-alert="tt2"(?:(?!</li>)[\s\S])*?<p class="ad-alert-name">(?:(?!</p>)[\s\S])*ad-unit',
        )
        self.assertRegex(
            html,
            r'class="ad-alert-tile is-red"[^>]*data-ad-alert="feedrate_hmi"[\s\S]*?'
            r'class="ad-alert-name">[\s\S]*?Feedrate from HMI[\s\S]*?</p>[\s\S]*?'
            r'class="ad-alert-figure">11999<span class="ad-unit">kg/day</span></p>[\s\S]*?'
            r'Below the low of 12000',
        )
        self.assertNotRegex(
            html,
            r'data-ad-alert="feedrate_hmi"(?:(?!</li>)[\s\S])*?<p class="ad-alert-name">(?:(?!</p>)[\s\S])*ad-unit',
        )
        self.assertRegex(
            html,
            r'class="ad-alert-tile is-red"[^>]*data-ad-alert="m101"[\s\S]*?'
            r'class="ad-alert-figure">12<span class="ad-unit">hrs</span></p>[\s\S]*?'
            r'Above the high of 5',
        )
        self.assertIn("Wednesday 9 Dec 2026", html)
        self.assertNotIn("Thursday 10 Dec 2026", html)
        self.assertNotIn("Nothing is outside its limits.", html)
        self.assertNotIn("57.29", html)
        self.assertIn("ad-alert-tiles", html)
        self.assertIn("/static/css/ad.css", html)

        later = date(2026, 12, 15)
        with get_session() as db:
            save_day(db, later, readings={"tt1": "41.2", "m101": "80"})
        gap = client.get("/ad/dashboard")
        gap_html = gap.get_data(as_text=True)
        self.assertEqual(re.findall(r'data-ad-alert="([^"]+)"', gap_html), ["tt1"])
        self.assertIn("Tuesday 15 Dec 2026", gap_html)
        self.assertRegex(
            gap_html,
            r'class="ad-alert-tile is-red"[^>]*data-ad-alert="tt1"[\s\S]*?'
            r'class="ad-alert-figure">41<span class="ad-unit">°C</span></p>[\s\S]*?Above the high of 40',
        )
        self.assertNotIn("Wednesday 9 Dec 2026", gap_html)

        with get_session() as db:
            save_day(db, later, readings={"tt1": "40", "m101": "80"})
        clear = client.get("/ad/dashboard")
        clear_html = clear.get_data(as_text=True)
        self.assertIn("Nothing is outside its limits.", clear_html)
        self.assertIn("Tuesday 15 Dec 2026", clear_html)
        self.assertNotIn("data-ad-alert=", clear_html)

        with get_session() as db:
            db.query(AdDailyEntry).delete(synchronize_session=False)
        empty = client.get("/ad/dashboard")
        empty_html = empty.get_data(as_text=True)
        self.assertIn("Nothing is outside its limits.", empty_html)
        self.assertNotIn("Tuesday 15 Dec 2026", empty_html)
        self.assertNotIn("data-ad-alert=", empty_html)
        self.assertIn("No heat meter readings in this period.", empty_html)

    def test_heat_balance_matches_the_sheet_day(self):
        # 30 Nov and 1 Dec 2026 meter readings. The sheet's calculated row for
        # 1 Dec is CHP 12.20, boiler 0.00, dryer 9.40, digesters 0.00, 1.26
        # and 1.27, pasteuriser 5.77, Produced 12.20, Used 11.93, % Used 97.79.
        with get_session() as db:
            save_day(
                db,
                date(2026, 11, 30),
                readings={
                    "chp_heat": "3267.6",
                    "drier_heat": "2793",
                    "digester_1_heat": "0",
                    "digester_2_heat": "219.92",
                    "digester_3_heat": "224.47",
                    "pasteurisation_heat": "3362.253",
                },
            )
            save_day(
                db,
                date(2026, 12, 1),
                readings={
                    "chp_heat": "3279.8",
                    "drier_heat": "2802.4",
                    "digester_1_heat": "0",
                    "digester_2_heat": "221.18",
                    "digester_3_heat": "225.74",
                    "pasteurisation_heat": "3368.025",
                },
            )
            chart = heat_balance_chart(db, today=date(2026, 12, 11))
        self.assertEqual(heat_balance_unmapped(), [])
        self.assertEqual(chart["unmapped"], [])
        self.assertEqual(chart["range_label"], "30 Nov – 11 Dec 2026")
        self.assertEqual(chart["slider"]["earliest"], "2026-11-30")
        self.assertEqual(chart["slider"]["latest"], "2026-12-11")
        self.assertEqual(chart["slider"]["from"], "2026-11-30")
        self.assertEqual(chart["slider"]["to"], "2026-12-11")
        by_day = {point["iso"]: point for point in chart["points"]}
        self.assertEqual(list(by_day), [day.isoformat() for day in _days(date(2026, 11, 30), date(2026, 12, 11))])
        opening = by_day["2026-11-30"]
        self.assertIsNone(opening["produced"])
        self.assertIsNone(opening["used"])
        self.assertIsNone(opening["percent_used"])
        worked = by_day["2026-12-01"]
        self.assertEqual(worked["produced"], "12.20")
        self.assertEqual(worked["used"], "11.93")
        self.assertEqual(worked["percent_used"], "97.79")
        self.assertNotEqual(worked["used"], "17.70")
        blank = by_day["2026-12-02"]
        self.assertIsNone(blank["produced"])
        self.assertIsNone(blank["used"])
        self.assertIsNone(blank["percent_used"])

    def test_heat_balance_adds_boiler_and_rounds_percent(self):
        with get_session() as db:
            save_day(
                db,
                TUE,
                readings={
                    "chp_heat": "100",
                    "boiler_heat": "10",
                    "drier_heat": "0",
                    "digester_1_heat": "0",
                    "digester_2_heat": "0",
                    "digester_3_heat": "0",
                    "pasteurisation_heat": "40",
                },
            )
            save_day(
                db,
                WED,
                readings={
                    "chp_heat": "103",
                    "boiler_heat": "11.5",
                    "drier_heat": "0",
                    "digester_1_heat": "0",
                    "digester_2_heat": "0.5",
                    "digester_3_heat": "0",
                    "pasteurisation_heat": "90",
                },
            )
            chart = heat_balance_chart(db, today=date(2026, 12, 11))
        worked = {point["iso"]: point for point in chart["points"]}["2026-12-09"]
        self.assertEqual(worked["produced"], "3.00")
        self.assertEqual(worked["used"], "2.00")
        self.assertEqual(worked["percent_used"], "66.67")

    def test_heat_graph_averages_the_previous_two_reading_days(self):
        # Daily movements, then the trailing average. A gap is left out rather
        # than counted as zero. % Used is recalculated from the averages, so
        # it is not the average of 10 and 90. An explicit zero movement stays
        # in the average. Plant Efficiency keeps the day's own percentage.
        def meters(chp, dryer, **extra):
            readings = {
                "chp_heat": str(chp),
                "boiler_heat": "0",
                "drier_heat": str(dryer),
                "digester_1_heat": "0",
                "digester_2_heat": "0",
                "digester_3_heat": "0",
            }
            readings.update(extra)
            return readings

        with get_session() as db:
            save_day(db, date(2026, 11, 30), readings=meters(1000, 500, tt1="36"))
            save_day(db, date(2026, 12, 1), readings=meters(1010, 501, tt1="37.2"))
            save_day(db, date(2026, 12, 2), readings={"tt1": "38.4"})
            save_day(db, date(2026, 12, 3), readings=meters(30, 27, tt1="39.1"))
            save_day(db, date(2026, 12, 4), readings=meters(42, 33, tt1="39.6", chp_gas_flow="1000"))
            save_day(
                db,
                date(2026, 12, 5),
                readings=meters(42, 33, tt1="39.2", chp_gas_flow="1100"),
            )
            chart = heat_balance_chart(db, today=date(2026, 12, 5))
            narrowed = heat_balance_chart(db, "2026-12-04", "2026-12-04", today=date(2026, 12, 5))
        by_day = {point["iso"]: point for point in chart["points"]}
        self.assertEqual(by_day["2026-12-01"]["produced"], "10.00")
        self.assertEqual(by_day["2026-12-01"]["used"], "1.00")
        self.assertEqual(by_day["2026-12-01"]["percent_used"], "10.00")
        gap = by_day["2026-12-02"]
        self.assertIsNone(gap["produced"])
        self.assertIsNone(gap["used"])
        self.assertIsNone(gap["percent_used"])
        self.assertEqual(gap["tt1"], "38")
        self.assertEqual(by_day["2026-12-03"]["produced"], "20.00")
        self.assertEqual(by_day["2026-12-03"]["used"], "14.00")
        self.assertEqual(by_day["2026-12-03"]["percent_used"], "70.00")
        self.assertNotEqual(by_day["2026-12-03"]["percent_used"], "50.00")
        levelled = by_day["2026-12-04"]
        self.assertEqual(levelled["produced"], "17.33")
        self.assertEqual(levelled["used"], "11.33")
        self.assertEqual(levelled["percent_used"], "65.38")
        self.assertEqual(levelled["tt1"], "40")
        self.assertNotEqual(levelled["percent_used"], "50.00")
        zero_day = by_day["2026-12-05"]
        self.assertEqual(zero_day["produced"], "14.00")
        self.assertEqual(zero_day["used"], "11.00")
        self.assertEqual(zero_day["percent_used"], "78.57")
        self.assertEqual(chart["summary"]["plant_efficiency"]["value"], "50.00")
        self.assertEqual(chart["summary"]["plant_efficiency"]["iso"], "2026-12-04")
        self.assertEqual(narrowed["points"][0]["produced"], "17.33")
        self.assertEqual(narrowed["points"][0]["used"], "11.33")
        self.assertEqual(narrowed["points"][0]["percent_used"], "65.38")
        self.assertEqual([point["iso"] for point in narrowed["points"]], ["2026-12-04"])

    def test_heat_graph_opens_on_the_last_thirty_days_and_the_slider_moves_it(self):
        today = date(2026, 12, 11)
        older = today - timedelta(days=40)
        with get_session() as db:
            save_day(db, older, readings={"chp_heat": "10", "drier_heat": "4"})
            save_day(db, older + timedelta(days=1), readings={"chp_heat": "12", "drier_heat": "5"})
            save_day(db, today - timedelta(days=1), readings={"chp_heat": "20", "drier_heat": "8"})
            save_day(db, today, readings={"chp_heat": "23", "drier_heat": "9"})
            chart = heat_balance_chart(db, today=today)
            chosen = heat_balance_chart(
                db,
                older.isoformat(),
                (older + timedelta(days=1)).isoformat(),
                today=today,
            )
            swapped = heat_balance_chart(db, "2099-01-01", "2000-01-01", today=today)
        self.assertEqual(len(chart["points"]), 30)
        self.assertEqual(chart["points"][0]["iso"], (today - timedelta(days=29)).isoformat())
        self.assertEqual(chart["points"][-1]["iso"], today.isoformat())
        self.assertEqual(chart["slider"]["earliest"], older.isoformat())
        self.assertEqual(chart["slider"]["latest"], today.isoformat())
        self.assertNotIn(older.isoformat(), {point["iso"] for point in chart["points"]})
        self.assertEqual([point["iso"] for point in chosen["points"]], [
            older.isoformat(),
            (older + timedelta(days=1)).isoformat(),
        ])
        self.assertEqual(chosen["points"][1]["produced"], "2.00")
        self.assertEqual(chosen["points"][1]["used"], "1.00")
        self.assertEqual(swapped["slider"]["from"], older.isoformat())
        self.assertEqual(swapped["slider"]["to"], today.isoformat())

    def test_kw_per_hour_is_chp1_plus_chp2_divided_by_twenty_four(self):
        # 9 and 10 Dec 2026 are the stored CHP 1 export (fit_meter) and
        # CHP 2 export readings. 12,046 + 9,675 = 21,721 kWh, / 24 = 905.0.
        import app as dashboard
        from services.auth import create_user, get_user_by_email

        with get_session() as db:
            save_day(
                db,
                date(2026, 12, 9),
                readings={"chp_heat": "10", "fit_meter": "44453217", "chp_2_export": "9069979"},
            )
            save_day(
                db,
                date(2026, 12, 10),
                readings={"chp_heat": "22", "fit_meter": "44465263", "chp_2_export": "9079654"},
            )
            chart = heat_balance_chart(db, today=date(2026, 12, 16))
        by_day = {point["iso"]: point for point in chart["points"]}
        self.assertEqual(by_day["2026-12-10"]["kw_per_hour"], "905.0")
        tile = chart["summary"]["kw_per_hour"]
        self.assertEqual(tile["value"], "905.0")
        self.assertEqual(tile["tone"], "amber")
        self.assertEqual(tile["fill"], 90.5)
        self.assertEqual(tile["day"], "10 Dec 2026")
        self.assertEqual(tile["note"], "CHP 1 and CHP 2 export, today minus yesterday, divided by 24.")

        email = "ad-kw@example.com"
        if get_user_by_email(email) is None:
            create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        page = client.get("/ad/dashboard")
        html = page.get_data(as_text=True)
        self.assertIn('data-ad-summary="kw-per-hour"', html)
        self.assertIn("tone-amber", html)
        self.assertIn("--fill: 90.50", html)
        self.assertIn(">905.0<", html)
        self.assertLess(html.index("KW per Hour Produced"), html.index("Gas Yield"))
        kw_card = html[html.index('data-ad-summary="kw-per-hour"'):html.index('data-ad-summary="gas-yield"')]
        self.assertLess(kw_card.index("ad-kw-gauge-ring"), kw_card.index("KW per Hour Produced"))
        self.assertLess(kw_card.index("KW per Hour Produced"), kw_card.index('class="ad-summary-figure"'))
        self.assertIn('class="ad-summary-figure">905.0</p>', kw_card)
        self.assertIn('class="ad-summary-label">kW</p>', kw_card)
        self.assertIn('class="ad-kw-gauge-hole"></div>', kw_card)

        with get_session() as db:
            # 12,000 + 10,824 = 22,824 kWh / 24 = 951.0, above 950.
            save_day(
                db,
                date(2026, 12, 11),
                readings={"chp_heat": "24", "fit_meter": "44477263", "chp_2_export": "9090478"},
            )
            # 22,800 kWh / 24 = 950.0. Equal to 950 stays amber.
            save_day(
                db,
                date(2026, 12, 12),
                readings={"chp_heat": "26", "fit_meter": "44500063", "chp_2_export": "9090478"},
            )
            # 21,600 kWh / 24 = 900.0. Equal to 900 is red.
            save_day(
                db,
                date(2026, 12, 13),
                readings={"chp_heat": "28", "fit_meter": "44521663", "chp_2_export": "9090478"},
            )
            # 21,602 kWh / 24 = 900.1, the first tenth above 900.
            save_day(
                db,
                date(2026, 12, 14),
                readings={"chp_heat": "30", "fit_meter": "44543265", "chp_2_export": "9090478"},
            )
            # CHP 2 left blank counts as no movement: 2,400 / 24 = 100.0.
            save_day(
                db,
                date(2026, 12, 15),
                readings={"chp_heat": "32", "fit_meter": "44545665"},
            )
            green = heat_balance_chart(db, "2026-12-11", "2026-12-11", today=date(2026, 12, 16))
            exact = heat_balance_chart(db, "2026-12-12", "2026-12-12", today=date(2026, 12, 16))
            red = heat_balance_chart(db, "2026-12-13", "2026-12-13", today=date(2026, 12, 16))
            just_over = heat_balance_chart(db, "2026-12-14", "2026-12-14", today=date(2026, 12, 16))
            blank_chp2 = heat_balance_chart(db, "2026-12-15", "2026-12-15", today=date(2026, 12, 16))
            opening = heat_balance_chart(db, "2026-12-09", "2026-12-09", today=date(2026, 12, 16))
        self.assertEqual(green["summary"]["kw_per_hour"]["value"], "951.0")
        self.assertEqual(green["summary"]["kw_per_hour"]["tone"], "green")
        self.assertEqual(green["summary"]["kw_per_hour"]["fill"], 95.1)
        self.assertEqual(exact["summary"]["kw_per_hour"]["value"], "950.0")
        self.assertEqual(exact["summary"]["kw_per_hour"]["tone"], "amber")
        self.assertEqual(exact["summary"]["kw_per_hour"]["fill"], 95.0)
        self.assertEqual(red["summary"]["kw_per_hour"]["value"], "900.0")
        self.assertEqual(red["summary"]["kw_per_hour"]["tone"], "red")
        self.assertEqual(red["summary"]["kw_per_hour"]["fill"], 90.0)
        self.assertEqual(just_over["summary"]["kw_per_hour"]["value"], "900.1")
        self.assertEqual(just_over["summary"]["kw_per_hour"]["tone"], "amber")
        self.assertEqual(just_over["summary"]["kw_per_hour"]["fill"], 90.01)
        self.assertEqual(blank_chp2["summary"]["kw_per_hour"]["value"], "100.0")
        self.assertEqual(blank_chp2["summary"]["kw_per_hour"]["tone"], "red")
        self.assertIsNone(opening["points"][0]["kw_per_hour"])
        self.assertTrue(opening["points"][0]["kw_present"])
        self.assertIsNone(opening["summary"]["kw_per_hour"]["value"])
        self.assertEqual(opening["summary"]["kw_per_hour"]["tone"], "unknown")

        green_page = client.get("/ad/dashboard?from=2026-12-11&to=2026-12-11")
        green_html = green_page.get_data(as_text=True)
        self.assertIn("tone-green", green_html)
        self.assertIn(">951.0<", green_html)
        self.assertIn("--fill: 95.10", green_html)

    def test_dashboard_graphs_produced_used_and_percent(self):
        import app as dashboard
        from services.auth import create_user, get_user_by_email

        today = date.today()
        yesterday = today - timedelta(days=1)
        with get_session() as db:
            save_day(
                db,
                yesterday,
                readings={
                    "chp_heat": "3267.6",
                    "drier_heat": "2793",
                    "digester_1_heat": "0",
                    "digester_2_heat": "219.92",
                    "digester_3_heat": "224.47",
                    "pasteurisation_heat": "3362.253",
                },
            )
            save_day(
                db,
                today,
                readings={
                    "chp_heat": "3279.8",
                    "drier_heat": "2802.4",
                    "digester_1_heat": "0",
                    "digester_2_heat": "221.18",
                    "digester_3_heat": "225.74",
                    "pasteurisation_heat": "3368.025",
                },
            )

        email = "ad-heat-graph@example.com"
        if get_user_by_email(email) is None:
            create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        page = client.get("/ad/dashboard")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('id="ad-heat-chart"', html)
        self.assertIn("Produced and Used", html)
        self.assertIn('text: "% Used"', html)
        self.assertIn('position: "left"', html)
        self.assertIn('position: "right"', html)
        self.assertIn("beginAtZero: true", html)
        self.assertIn("min: 60", html)
        self.assertIn("max: 200", html)
        self.assertIn("previous two days that have readings", html)
        self.assertIn('title: { display: true, text: "Date"', html)
        self.assertIn("chart.js@4.4.7", html)
        self.assertIn('id="heat-from-slider"', html)
        self.assertIn('id="heat-to-slider"', html)
        self.assertIn('type="range"', html)
        self.assertIn(f'value="{yesterday.isoformat()}"', html)
        self.assertIn(f'value="{today.isoformat()}"', html)
        narrow = client.get(f"/ad/dashboard?from={today.isoformat()}&to={today.isoformat()}")
        narrow_html = narrow.get_data(as_text=True)
        self.assertIn(f'data-ad-heat-day="{today.isoformat()}"', narrow_html)
        self.assertNotIn(f'data-ad-heat-day="{yesterday.isoformat()}"', narrow_html)
        row = html[html.index(f'data-ad-heat-day="{today.isoformat()}"'):]
        row = row[:row.index("</tr>")]
        self.assertIn("12.20", row)
        self.assertIn("11.93", row)
        self.assertIn("97.79", row)
        self.assertNotIn("17.70", row)
        self.assertIn("KW per Hour Produced", html)
        self.assertIn("Gas Yield", html)
        self.assertIn("Plant Efficiency", html)
        self.assertIn("Cost Analysis", html)
        self.assertLess(html.index("KW per Hour Produced"), html.index("Gas Yield"))
        self.assertLess(html.index("Gas Yield"), html.index("Plant Efficiency"))
        self.assertLess(html.index("Plant Efficiency"), html.index("Cost Analysis"))
        self.assertEqual(html.count('class="ad-summary-icon"'), 3)
        self.assertEqual(html.count("ad-kw-gauge-ring"), 1)
        self.assertIn('data-ad-summary="kw-per-hour"', html)
        self.assertLess(html.index('data-ad-summary="kw-per-hour"'), html.index('data-ad-summary="gas-yield"'))
        self.assertIn('data-ad-summary="gas-yield"', html)
        self.assertIn('data-ad-summary="plant-efficiency"', html)
        self.assertIn('data-ad-summary="feed-cost"', html)
        self.assertIn('id="ad-temp-chart"', html)
        self.assertIn('id="ad-gas-holder-chart"', html)
        self.assertIn('id="ad-feedrate-chart"', html)
        self.assertIn('"label": "Low"', html)
        self.assertIn('"label": "High"', html)

    def test_dated_feed_prices_cost_the_day_they_are_in_force(self):
        import app as dashboard
        from services.auth import create_user, get_user_by_email

        def reset_prices():
            with get_session() as db:
                db.query(AdFeedPrice).delete(synchronize_session=False)
                ensure_feed_prices(db)

        reset_prices()
        try:
            with get_session() as db:
                db.query(AdReadingParameter).delete(synchronize_session=False)
                ensure_reading_parameters(db)
            yesterday = date(2026, 12, 10)
            today = date(2026, 12, 11)
            with get_session() as db:
                save_day(
                    db,
                    yesterday,
                    readings={"chp_heat": "10", "drier_heat": "0", "chp_gas_flow": "1000", "tt1": "39.34"},
                    feeds={"maize": "1000", "ferric_chloride": "3", "milk": "5000", "crisps": "100"},
                )
                save_day(
                    db,
                    today,
                    readings={
                        "chp_heat": "12",
                        "drier_heat": "1",
                        "chp_gas_flow": "1500.4",
                        "tt1": "39.5",
                        "tt2": "39.6",
                        "tt3": "40.2",
                        "digestate_gas_holder": "97.5",
                        "lt8": "111.2",
                        "feedrate_hmi": "32100.4",
                    },
                    feeds={
                        "left_over_tmr": "10000",
                        "maize": "2000",
                        "grass_silage": "0",
                        "bread": "1800",
                        "bedding": "12000",
                        "box_manure": "8560",
                        "ferric_hydroxide": "200kgs",
                        "residue_triolet_kg": "4740",
                        "slurry_m3": "27052",
                    },
                )
                chart = heat_balance_chart(db, today=today)
            by_day = {point["iso"]: point for point in chart["points"]}
            self.assertEqual(by_day["2026-12-10"]["feed_cost"], "52.10")
            self.assertEqual(by_day["2026-12-11"]["feed_cost"], "991.68")
            self.assertEqual(by_day["2026-12-11"]["gas_yield"], "500")
            self.assertEqual(by_day["2026-12-11"]["percent_used"], "50.00")
            self.assertEqual(by_day["2026-12-11"]["tt1"], "40")
            self.assertEqual(by_day["2026-12-11"]["tt2"], "40")
            self.assertEqual(by_day["2026-12-11"]["tt3"], "40")
            self.assertEqual(by_day["2026-12-10"]["tt1"], "39")
            self.assertEqual(by_day["2026-12-11"]["digestate_gas_holder"], "98")
            self.assertEqual(by_day["2026-12-11"]["lt8"], "111")
            self.assertEqual(by_day["2026-12-11"]["feedrate_hmi"], "32100")
            self.assertEqual(
                [(line["label"], line["value"]) for line in chart["charts"][0]["limits"]],
                [("Low", 35), ("High", 40)],
            )
            self.assertEqual(chart["summary"]["feed_cost"]["value"], "991.68")
            self.assertEqual(chart["summary"]["feed_cost"]["day"], "11 Dec 2026")
            self.assertEqual(chart["summary"]["gas_yield"]["value"], "500")
            self.assertEqual(chart["summary"]["plant_efficiency"]["value"], "50.00")

            email = "ad-costs@example.com"
            if get_user_by_email(email) is None:
                create_user(email=email, password="test-pass-123", permissions={"perm_ad": True})
            client = dashboard.app.test_client()
            login = client.post(
                "/login",
                data={"email": email, "password": "test-pass-123"},
                follow_redirects=False,
            )
            self.assertEqual(login.status_code, 302)
            page = client.get("/ad/costs")
            html = page.get_data(as_text=True)
            self.assertRegex(
                html,
                r'class="nav-sub-link is-active"\s+href="/ad/costs"\s*>\s*Costs',
            )
            self.assertIn("Iron", html)
            self.assertIn("TMR", html)
            self.assertIn('value="0.70"', html)
            self.assertIn('value="50"', html)
            self.assertIn('value="2000-01-01"', html)
            self.assertNotIn("Milk", html)
            self.assertNotIn("Crisps", html)
            with get_session() as db:
                editor = feed_price_editor_rows(db)
            form = {}
            for feed in editor:
                for period in feed["periods"]:
                    form[f"price_{feed['key']}_{period['id']}"] = period["price"]
                    form[f"starts_{feed['key']}_{period['id']}"] = period["starts"]
            form["price_maize_new"] = "80"
            form["starts_maize_new"] = "2026-12-11"
            saved = client.post("/ad/costs", data=form, follow_redirects=True)
            saved_html = saved.get_data(as_text=True)
            self.assertIn("Prices saved.", saved_html)
            self.assertIn('value="80"', saved_html)
            self.assertIn('value="2000-01-01"', saved_html)
            self.assertIn('value="2026-12-11"', saved_html)
            with get_session() as db:
                chart = heat_balance_chart(db, today=today)
                opening = (
                    db.query(AdFeedPrice)
                    .filter_by(feed_key="maize", effective_date=date(2000, 1, 1))
                    .one()
                )
            self.assertEqual(opening.price_pence, 5000)
            by_day = {point["iso"]: point for point in chart["points"]}
            self.assertEqual(by_day["2026-12-10"]["feed_cost"], "52.10")
            self.assertEqual(by_day["2026-12-11"]["feed_cost"], "1051.68")

            rejected = client.post(
                "/ad/costs",
                data={**form, "price_maize_new": "hot", "starts_maize_new": "2026-12-12"},
                follow_redirects=True,
            )
            self.assertIn("needs a price", rejected.get_data(as_text=True))
            with get_session() as db:
                chart = heat_balance_chart(db, today=today)
            self.assertEqual(
                {point["iso"]: point["feed_cost"] for point in chart["points"]}["2026-12-11"],
                "1051.68",
            )
        finally:
            reset_prices()


def _days(start, end):
    days = []
    day = start
    while day <= end:
        days.append(day)
        day += timedelta(days=1)
    return days


def _zip_contents(payload: bytes):
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = set(archive.namelist())
        contents = {name: archive.read(name) for name in names}
    return names, contents


if __name__ == "__main__":
    unittest.main()
