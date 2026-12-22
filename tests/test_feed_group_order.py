"""Feed %'s and Dry Matter Intake group order, with one In Calf Heifers group."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="feed-group-order-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FEEDLYNC_PASSWORD"] = "sentinel-secret-value"
os.environ["FEEDLYNC_USERNAME"] = "sentinel-user@example.com"

from services.auth import create_user, get_user_by_email  # noqa: E402
from services.database import (  # noqa: E402
    FeedDmiRecord,
    FeedRateRecord,
    SessionLocal,
    init_db,
)
from services.feed_import import feed_dmi_report  # noqa: E402
from services.feed_pages import (  # noqa: E402
    clear_saved_feed_pages,
    save_feed_pages,
    stored_dmi_report,
    stored_rations_report,
)
from services.feed_rations import (  # noqa: E402
    DISPLAY_ORDER,
    classify_ration,
    feed_rations_report,
)

import app as dashboard  # noqa: E402

WHEN = dt.datetime(2026, 12, 21, 8, 0, tzinfo=dt.timezone.utc)
DAY = dt.date(2026, 12, 21)

WANTED = [
    "milkers",
    "dry-cows",
    "in-calf-heifers",
    "bulling-heifer",
    "youngstock",
    "pre-mixes",
    "other",
]


class FeedGroupOrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        if get_user_by_email("group-order@example.com") is None:
            create_user(
                email="group-order@example.com",
                password="test-pass-123",
                permissions={"perm_home": True, "perm_feed": True},
            )

    def setUp(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            db.query(FeedDmiRecord).delete()
            clear_saved_feed_pages(db)
            db.commit()
        finally:
            db.close()

    def _seed(self, db):
        pens = (
            ("ALH High milkers", "ALH High milkers", 100),
            ("ALH Far Dome", "Hospital", 20),
            ("ALH Pregnant heifer shed", "Heifers", 12),
            ("ALH Near Yokee", "ALH Close Dry Heifers", 14),
            ("ALH Bulling shed", "Bulling Heifer", 15),
            ("ALH Calf shed", "WW1 Young calf 1mr", 25),
            ("ALH Premix Close Dry Heifers", "ALH Premix Close Dry Heifers", 8),
            ("ALH Sick pen", "Hospital", 4),
            ("BNK High milkers", "Milkers", 40),
            ("BNK Dry cows", "Dry cows", 10),
            ("BNK Pregnant heifers", "Pregnant heifers", 9),
            ("BNK In calf heifers", "In calf heifers", 11),
            ("BNK Bulling heifers", "Bulling Heifer", 7),
            ("BNK Calves", "Youngstock", 6),
            ("BNK Premix Heifer", "BNK Premix Heifer", 5),
            ("BNK Hospital", "Hospital", 2),
        )
        for pen_name, ration_name, cows in pens:
            db.add(
                FeedRateRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    ration_name=ration_name,
                    group_name=pen_name,
                    cow_count=cows,
                    feed_percent=100.0,
                    scraped_date=DAY,
                    import_timestamp=WHEN,
                )
            )
            db.add(
                FeedDmiRecord(
                    farm_id="thom-id",
                    farm_name="Thomasson Farms",
                    pen_id=pen_name,
                    pen_name=pen_name,
                    intake_date=DAY,
                    dmi_kg_per_cow=10.0,
                    import_timestamp=WHEN,
                )
            )
        db.commit()

    def test_pregnant_heifers_join_in_calf_heifers(self):
        self.assertEqual(classify_ration("Heifers", "Pregnant heifer shed"), "in-calf-heifers")
        self.assertEqual(classify_ration("In calf heifers", "Pen 8"), "in-calf-heifers")
        self.assertEqual(
            classify_ration("ALH Close Dry Heifers", "ALH Near Yokee"),
            "in-calf-heifers",
        )
        self.assertNotIn("pregnant-heifer", DISPLAY_ORDER)
        self.assertEqual(
            [group_id for group_id in DISPLAY_ORDER if group_id in WANTED],
            WANTED,
        )

    def test_feed_percent_and_dmi_use_the_same_order_on_every_farm(self):
        db = SessionLocal()
        try:
            self._seed(db)
            rations = feed_rations_report(db)
            dmi = feed_dmi_report(db, today=DAY)
        finally:
            db.close()

        self.assertEqual(
            [group["id"] for group in rations["groups"]],
            WANTED,
        )
        self.assertNotIn("pregnant-heifer", [group["id"] for group in rations["groups"]])
        in_calf = next(group for group in rations["groups"] if group["id"] == "in-calf-heifers")
        self.assertEqual(in_calf["label"], "IN CALF HEIFERS")
        self.assertEqual(
            sorted(pen["name"] for pen in in_calf["pens"]),
            [
                "ALH Near Yokee",
                "ALH Pregnant heifer shed",
                "BNK In calf heifers",
                "BNK Pregnant heifers",
            ],
        )
        by_farm = {farm["id"]: farm for farm in rations["farms"]}
        self.assertEqual(
            [group["id"] for group in by_farm["ALH"]["groups"]],
            WANTED,
        )
        self.assertEqual(
            [group["id"] for group in by_farm["BNK"]["groups"]],
            WANTED,
        )
        alh_in_calf = next(
            group for group in by_farm["ALH"]["groups"] if group["id"] == "in-calf-heifers"
        )
        self.assertEqual(
            sorted(pen["name"] for pen in alh_in_calf["pens"]),
            ["ALH Near Yokee", "ALH Pregnant heifer shed"],
        )

        dmi_wanted = [group_id for group_id in WANTED if group_id != "pre-mixes"]
        self.assertEqual([group["id"] for group in dmi["groups"]], dmi_wanted)
        self.assertNotIn("pre-mixes", [group["id"] for group in dmi["groups"]])
        self.assertNotIn("pregnant-heifer", [group["id"] for group in dmi["groups"]])
        dmi_farms = {farm["id"]: farm for farm in dmi["farms"]}
        self.assertEqual([group["id"] for group in dmi_farms["ALH"]["groups"]], dmi_wanted)
        # Premix pens stay in the heading they would have without Pre-Mixes.
        bnk_dmi = [group["id"] for group in dmi_farms["BNK"]["groups"]]
        self.assertEqual(bnk_dmi, [group_id for group_id in dmi_wanted if group_id != "other" or "other" in bnk_dmi])
        self.assertNotIn("pre-mixes", bnk_dmi)

    def test_pages_and_saved_figures_show_one_in_calf_heifers_group(self):
        db = SessionLocal()
        try:
            self._seed(db)
            save_feed_pages(db, today=DAY)
            saved = stored_rations_report(db)
            saved_dmi = stored_dmi_report(db, today=DAY)
        finally:
            db.close()

        self.assertEqual([group["id"] for group in saved["groups"]], WANTED)
        self.assertEqual(
            [group["id"] for group in saved_dmi["groups"]],
            [group_id for group_id in WANTED if group_id != "pre-mixes"],
        )
        self.assertEqual(
            [section["id"] for section in saved_dmi["group_sections"]],
            [group_id for group_id in WANTED if group_id != "pre-mixes"],
        )
        milkers = next(
            section for section in saved_dmi["group_sections"] if section["id"] == "milkers"
        )
        self.assertEqual([farm["name"] for farm in milkers["farms"]], ["ALH", "BNK"])

        client = dashboard.app.test_client()
        client.post(
            "/login",
            data={"email": "group-order@example.com", "password": "test-pass-123"},
        )
        rations = client.get("/feed/rations").get_data(as_text=True)
        dmi = client.get("/feed/dmi").get_data(as_text=True)
        self.assertNotIn("PREGNANT HEIFER", rations)
        self.assertNotIn("PREGNANT HEIFER", dmi)
        self.assertIn("IN CALF HEIFERS", rations)
        self.assertIn("IN CALF HEIFERS", dmi)
        ration_positions = [rations.index(f'data-group="{group_id}"') for group_id in WANTED]
        self.assertEqual(ration_positions, sorted(ration_positions))
        dmi_wanted = [group_id for group_id in WANTED if group_id != "pre-mixes"]
        dmi_positions = [dmi.index(f'data-group="{group_id}"') for group_id in dmi_wanted]
        self.assertEqual(dmi_positions, sorted(dmi_positions))
        self.assertNotIn('data-group="pre-mixes"', dmi)
