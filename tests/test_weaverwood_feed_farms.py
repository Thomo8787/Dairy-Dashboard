"""WeaverWood is its own feed farm. Dorfold heifer rations sit with ALH."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="weaverwood-feed-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FEEDLYNC_PASSWORD"] = "sentinel-secret-value"
os.environ["FEEDLYNC_USERNAME"] = "sentinel-user@example.com"

from services.database import (  # noqa: E402
    AppSetting,
    FeedDmiRecord,
    FeedOperatorRecord,
    FeedRateRecord,
    FeedUsageRecord,
    SessionLocal,
    init_db,
)
from services.farms import HERD_FARM_OPTIONS  # noqa: E402
from services.feed_cost_per_litre import feed_cost_per_litre_report  # noqa: E402
from services.feed_import import (  # noqa: E402
    feed_dmi_report,
    feed_operator_report,
    feed_usage_report,
)
from services.feed_pages import (  # noqa: E402
    clear_saved_feed_pages,
    save_feed_pages,
    stored_dmi_report,
    stored_rations_report,
)
from services.feed_rations import (  # noqa: E402
    FEED_FARM_OPTIONS,
    classify_dmi_ration,
    farm_code_from_pen,
    feed_farm_code,
    feed_rations_report,
)
from services.feedlync_api import select_thomasson_farms  # noqa: E402

WHEN = dt.datetime(2026, 12, 21, 8, 0, tzinfo=dt.timezone.utc)
DAY = dt.date(2026, 12, 21)


class WeaverWoodFeedFarmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        init_db()
        db = SessionLocal()
        try:
            db.query(FeedRateRecord).delete()
            db.query(FeedDmiRecord).delete()
            db.query(FeedUsageRecord).delete()
            db.query(FeedOperatorRecord).delete()
            clear_saved_feed_pages(db)
            db.commit()
        finally:
            db.close()

    def test_herd_farm_list_is_unchanged(self):
        self.assertEqual(HERD_FARM_OPTIONS, ("ALH", "BNK", "SFR", "PRK", "COF"))
        self.assertEqual(FEED_FARM_OPTIONS, ("ALH", "BNK", "SFR", "PRK", "COF", "WWF"))
        self.assertIsNone(farm_code_from_pen("WeaverWood heifers"))
        self.assertIsNone(farm_code_from_pen("Dorfold heifers"))

    def test_feed_farm_mapping(self):
        self.assertEqual(feed_farm_code("ALH Calf shed", ration_name="WW1 Young calf 1mr"), "ALH")
        self.assertEqual(feed_farm_code("WeaverWood heifers"), "WWF")
        self.assertEqual(feed_farm_code("WWF bulling"), "WWF")
        self.assertEqual(feed_farm_code("WW1 Youngstock"), "WWF")
        self.assertEqual(feed_farm_code("WW bulling"), "WWF")
        self.assertEqual(
            feed_farm_code("Heifer shed", farm_name="WeaverWood Farm"),
            "WWF",
        )
        self.assertEqual(feed_farm_code("Heifer shed", farm_name="WW"), "WWF")
        self.assertEqual(
            feed_farm_code("Pregnant heifers", ration_name="WW1 Pregnant heifers"),
            "WWF",
        )
        self.assertEqual(feed_farm_code("Dorfold heifers"), "ALH")
        self.assertEqual(
            feed_farm_code("Heifer yard", farm_name="Dorfold"),
            "ALH",
        )
        self.assertEqual(feed_farm_code("Bank Heifers"), "BNK")

    def test_import_keeps_weaverwood_and_dorfold_with_thomasson(self):
        chosen = select_thomasson_farms(
            [
                {"id": "cwrt-id", "name": "Cwrt Malle"},
                {"id": "thom-id", "name": "THOMASSON Farms"},
                {"id": "ww-id", "name": "WW"},
                {"id": "dor-id", "name": "Dorfold"},
            ]
        )
        self.assertEqual(
            chosen,
            [
                {"id": "thom-id", "name": "THOMASSON Farms"},
                {"id": "ww-id", "name": "WW"},
                {"id": "dor-id", "name": "Dorfold"},
            ],
        )

    def _add_rate(self, db, *, farm_name, pen_name, ration_name, cows=10, percent=100.0):
        db.add(
            FeedRateRecord(
                farm_id=farm_name,
                farm_name=farm_name,
                ration_name=ration_name,
                group_name=pen_name,
                cow_count=cows,
                feed_percent=percent,
                scraped_date=DAY,
                import_timestamp=WHEN,
            )
        )

    def _add_dmi(self, db, *, farm_name, pen_id, pen_name, value=8.0, day=None):
        db.add(
            FeedDmiRecord(
                farm_id=farm_name,
                farm_name=farm_name,
                pen_id=pen_id,
                pen_name=pen_name,
                intake_date=day or DAY,
                dmi_kg_per_cow=value,
                import_timestamp=WHEN,
            )
        )

    def test_rations_and_dmi_show_weaverwood_and_keep_dorfold_with_alh(self):
        db = SessionLocal()
        try:
            self._add_rate(
                db,
                farm_name="ALH Farm",
                pen_name="ALH Calf shed",
                ration_name="WW1 Young calf 1mr",
            )
            self._add_rate(
                db,
                farm_name="ALH Farm",
                pen_name="Dorfold heifers",
                ration_name="Dorfold heifers",
                cows=12,
            )
            self._add_rate(
                db,
                farm_name="WeaverWood Farm",
                pen_name="WeaverWood heifers",
                ration_name="WW1 Young calf 1mr",
                cows=18,
            )
            self._add_dmi(db, farm_name="ALH Farm", pen_id="alh-calf", pen_name="ALH Calf shed")
            self._add_dmi(
                db,
                farm_name="ALH Farm",
                pen_id="dorfold",
                pen_name="Dorfold heifers",
                value=7.5,
            )
            self._add_dmi(
                db,
                farm_name="WeaverWood Farm",
                pen_id="ww-heifers",
                pen_name="WeaverWood heifers",
                value=6.5,
            )
            db.commit()
            rations = feed_rations_report(db)
            dmi = feed_dmi_report(db, today=DAY)
            cost = feed_cost_per_litre_report(db, today=DAY)
        finally:
            db.close()

        ration_farms = {farm["id"]: farm for farm in rations["farms"]}
        self.assertEqual([farm["id"] for farm in rations["farms"]], ["ALH", "WWF"])
        self.assertEqual(ration_farms["WWF"]["name"], "WeaverWood")
        self.assertNotIn("Dorfold", [farm["name"] for farm in rations["farms"]])
        alh_young = next(
            group for group in ration_farms["ALH"]["groups"] if group["id"] == "youngstock"
        )
        self.assertEqual(
            [pen["name"] for pen in alh_young["pens"]],
            ["Dorfold heifers", "ALH Calf shed"],
        )
        ww_young = next(
            group for group in ration_farms["WWF"]["groups"] if group["id"] == "youngstock"
        )
        self.assertEqual([pen["name"] for pen in ww_young["pens"]], ["WeaverWood heifers"])

        dmi_farms = {farm["id"]: farm for farm in dmi["farms"]}
        self.assertEqual([farm["id"] for farm in dmi["farms"]], ["ALH", "WWF"])
        self.assertEqual(dmi_farms["WWF"]["name"], "WeaverWood")
        alh_dmi = next(group for group in dmi_farms["ALH"]["groups"] if group["id"] == "youngstock")
        self.assertEqual(
            [pen["name"] for pen in alh_dmi["pens"]],
            ["ALH Calf shed", "Dorfold heifers"],
        )
        self.assertEqual([chart["id"] for chart in dmi["charts"]][-1], "WWF")
        self.assertEqual(dmi["charts"][-1]["title"], "WeaverWood")
        self.assertNotIn("WWF", cost["farms"])

    def test_usage_and_operators_include_weaverwood_and_group_dorfold_with_alh(self):
        db = SessionLocal()
        try:
            db.add(
                FeedUsageRecord(
                    farm_id="alh",
                    farm_name="ALH Farm",
                    period_start=dt.date(2026, 11, 1),
                    period_end=dt.date(2026, 11, 30),
                    ingredient_name="Rape Meal",
                    as_fed_kg=100,
                    dm_kg=90,
                    cost=10,
                    import_timestamp=WHEN,
                )
            )
            db.add(
                FeedUsageRecord(
                    farm_id="dorfold",
                    farm_name="Dorfold",
                    period_start=dt.date(2026, 11, 1),
                    period_end=dt.date(2026, 11, 30),
                    ingredient_name="Rape Meal",
                    as_fed_kg=20,
                    dm_kg=18,
                    cost=2,
                    import_timestamp=WHEN,
                )
            )
            db.add(
                FeedUsageRecord(
                    farm_id="ww",
                    farm_name="WeaverWood Farm",
                    period_start=dt.date(2026, 11, 1),
                    period_end=dt.date(2026, 11, 30),
                    ingredient_name="Calf pencil",
                    as_fed_kg=5,
                    dm_kg=4,
                    cost=1,
                    import_timestamp=WHEN,
                )
            )
            db.add(
                FeedOperatorRecord(
                    farm_id="alh",
                    farm_name="ALH Farm",
                    period_start=dt.date(2026, 12, 1),
                    period_end=dt.date(2026, 12, 31),
                    operator_id="nigel",
                    operator_name="Nigel",
                    accuracy_date=DAY,
                    error_percent=2,
                    accuracy_percent=98,
                    load_count=4,
                    import_timestamp=WHEN,
                )
            )
            db.add(
                FeedOperatorRecord(
                    farm_id="dorfold",
                    farm_name="Dorfold",
                    period_start=dt.date(2026, 12, 1),
                    period_end=dt.date(2026, 12, 31),
                    operator_id="dorfold-op",
                    operator_name="Dorfold feeder",
                    accuracy_date=DAY,
                    error_percent=1,
                    accuracy_percent=99,
                    load_count=2,
                    import_timestamp=WHEN,
                )
            )
            db.add(
                FeedOperatorRecord(
                    farm_id="ww",
                    farm_name="WeaverWood Farm",
                    period_start=dt.date(2026, 12, 1),
                    period_end=dt.date(2026, 12, 31),
                    operator_id="ww-op",
                    operator_name="WeaverWood feeder",
                    accuracy_date=DAY,
                    error_percent=3,
                    accuracy_percent=97,
                    load_count=3,
                    import_timestamp=WHEN,
                )
            )
            db.commit()
            usage = feed_usage_report(db, month=dt.date(2026, 11, 1))
            alh_usage = feed_usage_report(db, month=dt.date(2026, 11, 1), farm="ALH Farm")
            operators = feed_operator_report(db, month=dt.date(2026, 12, 1))
        finally:
            db.close()

        self.assertEqual(usage["farms"], ["ALH Farm", "WeaverWood"])
        self.assertNotIn("Dorfold", usage["farms"])
        rape = [row for row in usage["ingredients"] if row["ingredient_name"] == "Rape Meal"]
        self.assertEqual(len(rape), 1)
        self.assertEqual(rape[0]["farm_name"], "ALH Farm")
        self.assertEqual(rape[0]["as_fed_kg"], 120)
        self.assertEqual(alh_usage["totals"]["as_fed_kg"], 120)
        self.assertTrue(operators["show_farm"])
        names = {row["farm_name"] for row in operators["operators"]}
        self.assertEqual(names, {"ALH Farm", "WeaverWood"})
        self.assertNotIn("Dorfold", names)

    def test_saved_feed_pages_keep_weaverwood_and_dorfold_grouping(self):
        db = SessionLocal()
        try:
            self._add_rate(
                db,
                farm_name="ALH Farm",
                pen_name="Dorfold heifers",
                ration_name="Dorfold heifers",
            )
            self._add_rate(
                db,
                farm_name="WeaverWood Farm",
                pen_name="WeaverWood heifers",
                ration_name="WW1 Young calf 1mr",
            )
            self._add_dmi(
                db,
                farm_name="WeaverWood Farm",
                pen_id="ww-heifers",
                pen_name="WeaverWood heifers",
            )
            db.commit()
            save_feed_pages(db, today=DAY)
            saved_rations = stored_rations_report(db)
            saved_dmi = stored_dmi_report(db, today=DAY)
        finally:
            db.close()

        self.assertEqual([farm["id"] for farm in saved_rations["farms"]], ["ALH", "WWF"])
        self.assertEqual(saved_rations["farms"][1]["name"], "WeaverWood")
        self.assertEqual([farm["id"] for farm in saved_dmi["farms"]], ["WWF"])
        self.assertEqual(
            [section["id"] for section in saved_dmi["group_sections"]],
            ["youngstock"],
        )
        self.assertEqual(saved_dmi["group_sections"][0]["farms"][0]["name"], "WeaverWood")

    def test_saved_dmi_page_keeps_the_weaverwood_graph(self):
        db = SessionLocal()
        try:
            self._add_rate(
                db,
                farm_name="WeaverWood Farm",
                pen_name="WeaverWood heifers",
                ration_name="WW1 Young calf 1mr",
            )
            self._add_rate(
                db,
                farm_name="WeaverWood Farm",
                pen_name="WWF bulling",
                ration_name="Bulling heifer",
            )
            for day in range(1, 31):
                intake_day = dt.date(2026, 11, day)
                self._add_dmi(
                    db,
                    farm_name="WeaverWood Farm",
                    pen_id="ww-heifers",
                    pen_name="WeaverWood heifers",
                    value=6.5,
                    day=intake_day,
                )
                self._add_dmi(
                    db,
                    farm_name="WeaverWood Farm",
                    pen_id="ww-bulling",
                    pen_name="WWF bulling",
                    value=8.2,
                    day=intake_day,
                )
            db.commit()
            save_feed_pages(db, today=DAY)
            saved = stored_dmi_report(db, today=DAY)
            charts = {chart["id"]: chart for chart in saved["charts"]}
            self.assertEqual(charts["WWF"]["title"], "WeaverWood")
            self.assertEqual(
                [series["id"] for series in charts["WWF"]["series"]],
                ["bulling-heifer", "youngstock"],
            )
            self.assertEqual(
                charts["WWF"]["series"][0]["label"],
                "BULLING HEIFER (rolling avg)",
            )
            self.assertEqual(charts["WWF"]["labels"][0], "2026-11-01")
            self.assertEqual(charts["WWF"]["labels"][-1], "2026-11-30")

            row = db.query(AppSetting).filter_by(key="feed.pages.dmi").one()
            stale = json.loads(row.value)
            stale["charts"] = [chart for chart in stale["charts"] if chart["id"] != "WWF"]
            stale["farms"] = [farm for farm in stale["farms"] if farm["id"] != "WWF"]
            stale.pop("group_sections", None)
            row.value = json.dumps(stale)
            db.commit()
            refreshed = stored_dmi_report(db, today=DAY)
        finally:
            db.close()

        refreshed_charts = {chart["id"]: chart for chart in refreshed["charts"]}
        self.assertEqual(refreshed_charts["WWF"]["title"], "WeaverWood")
        self.assertEqual(
            [series["id"] for series in refreshed_charts["WWF"]["series"]],
            ["bulling-heifer", "youngstock"],
        )
        self.assertEqual([farm["id"] for farm in refreshed["farms"]], ["WWF"])
        self.assertEqual(refreshed["group_sections"][0]["farms"][0]["name"], "WeaverWood")

    def test_ww1_pens_join_weaverwood_dmi_rings_and_keep_pregnant_in_calf(self):
        self.assertEqual(
            classify_dmi_ration("WW1 Pregnant heifers", "WW1 Pregnant heifers"),
            "in-calf-heifers",
        )
        db = SessionLocal()
        try:
            self._add_rate(
                db,
                farm_name="ALH Farm",
                pen_name="ALH Pregnant heifer shed",
                ration_name="Pregnant heifers",
            )
            self._add_rate(
                db,
                farm_name="ALH Farm",
                pen_name="WW1 Pregnant heifers",
                ration_name="WW1 Pregnant heifers",
            )
            self._add_rate(
                db,
                farm_name="ALH Farm",
                pen_name="WW1 Bulling",
                ration_name="WW1 Bulling heifers",
            )
            self._add_rate(
                db,
                farm_name="ALH Farm",
                pen_name="WW1 Youngstock",
                ration_name="WW1 Young calf 1mr",
            )
            self._add_dmi(
                db,
                farm_name="ALH Farm",
                pen_id="alh-preg",
                pen_name="ALH Pregnant heifer shed",
            )
            self._add_dmi(
                db,
                farm_name="ALH Farm",
                pen_id="ww1-preg",
                pen_name="WW1 Pregnant heifers",
            )
            self._add_dmi(
                db,
                farm_name="ALH Farm",
                pen_id="ww1-bull",
                pen_name="WW1 Bulling",
            )
            self._add_dmi(
                db,
                farm_name="ALH Farm",
                pen_id="ww1-young",
                pen_name="WW1 Youngstock",
            )
            db.commit()
            dmi = feed_dmi_report(db, today=DAY)
        finally:
            db.close()

        groups = {group["id"]: group for group in dmi["groups"]}
        self.assertEqual(groups["in-calf-heifers"]["pen_count"], 2)
        self.assertNotIn("pregnant-heifer", groups)
        sections = {section["id"]: section for section in dmi["group_sections"]}
        in_calf_farms = {farm["id"]: farm for farm in sections["in-calf-heifers"]["farms"]}
        self.assertEqual(in_calf_farms["ALH"]["group"]["pen_count"], 1)
        self.assertEqual(in_calf_farms["WWF"]["name"], "WeaverWood")
        self.assertEqual(in_calf_farms["WWF"]["group"]["pen_count"], 1)
        self.assertEqual(
            [pen["name"] for pen in in_calf_farms["WWF"]["group"]["pens"]],
            ["WW1 Pregnant heifers"],
        )
        self.assertEqual(
            [farm["id"] for farm in sections["bulling-heifer"]["farms"]],
            ["WWF"],
        )
        self.assertEqual(
            [farm["id"] for farm in sections["youngstock"]["farms"]],
            ["WWF"],
        )
        self.assertTrue(dmi["ww_names_are_weaverwood"])

    def test_saved_dmi_rebuilds_when_ww_names_were_not_weaverwood(self):
        db = SessionLocal()
        try:
            self._add_rate(
                db,
                farm_name="ALH Farm",
                pen_name="WW1 Youngstock",
                ration_name="WW1 Young calf 1mr",
            )
            self._add_dmi(
                db,
                farm_name="ALH Farm",
                pen_id="ww1-young",
                pen_name="WW1 Youngstock",
            )
            db.commit()
            save_feed_pages(db, today=DAY)
            row = db.query(AppSetting).filter_by(key="feed.pages.dmi").one()
            stale = json.loads(row.value)
            stale.pop("ww_names_are_weaverwood", None)
            stale["farms"] = [farm for farm in stale["farms"] if farm["id"] != "WWF"]
            for section in stale.get("group_sections") or []:
                section["farms"] = [
                    farm for farm in section.get("farms") or [] if farm["id"] != "WWF"
                ]
            stale["group_sections"] = [
                section for section in stale["group_sections"] if section.get("farms")
            ]
            row.value = json.dumps(stale)
            db.commit()
            refreshed = stored_dmi_report(db, today=DAY)
        finally:
            db.close()

        self.assertEqual([farm["id"] for farm in refreshed["farms"]], ["WWF"])
        self.assertEqual(refreshed["group_sections"][0]["farms"][0]["name"], "WeaverWood")
        self.assertEqual(
            refreshed["group_sections"][0]["farms"][0]["group"]["pen_count"],
            1,
        )
        self.assertTrue(refreshed["ww_names_are_weaverwood"])
