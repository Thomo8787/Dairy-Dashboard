"""Genomic Progress: Custom Index, the In herd / All animals toggle, and ET animals."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="genomic-progress-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.database import (  # noqa: E402
    AppSetting,
    EmbryoBatch,
    EmbryoImplant,
    GenomicResult,
    HerdBirth,
    HerdInventory,
    get_session,
    init_db,
)
from services.genomic_import import GENOMIC_COLUMNS_SETTING_KEY  # noqa: E402
from services.genomic_progress import (  # noqa: E402
    build_genomic_progress,
    build_genomic_scatter,
    list_traits,
)

IN_HERD_ET = "111111111111"
IN_HERD = "222222222222"
LEFT = "333333333333"
NO_INDEX = "444444444444"
LEFT_NO_BIRTH = "555555555555"
LEFT_ET = "666666666666"


def _genomic(hbn: str, visual: str, pli: float, index: float | None) -> GenomicResult:
    traits = {"pli": pli}
    if index is not None:
        traits["col9"] = index
    return GenomicResult(hbn=hbn, eartag=f"UK{hbn}", visual_id=visual, pli=pli, traits=json.dumps(traits))


def _all_points(payload: dict) -> list[dict]:
    return [point for values in payload["points"].values() for point in values]


def _by_cow(payload: dict) -> dict[str, dict]:
    return {point["cow_id"]: point for point in _all_points(payload)}


class GenomicProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="progress@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True, "perm_home": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "progress@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def setUp(self):
        with get_session() as session:
            for model in (EmbryoImplant, EmbryoBatch, GenomicResult, HerdBirth, HerdInventory):
                session.query(model).delete()
            session.query(AppSetting).filter(AppSetting.key == GENOMIC_COLUMNS_SETTING_KEY).delete()
            session.add(
                AppSetting(
                    key=GENOMIC_COLUMNS_SETTING_KEY,
                    value=json.dumps([{"key": "pli", "label": "PLI"}, {"key": "col9", "label": "Custom Index"}]),
                )
            )
            session.add_all(
                [
                    _genomic(IN_HERD_ET, "101", 300, 400),
                    _genomic(IN_HERD, "102", 100, 200),
                    _genomic(LEFT, "103", 500, 600),
                    _genomic(NO_INDEX, "104", 50, None),
                    _genomic(LEFT_NO_BIRTH, "105", 70, 700),
                    _genomic(LEFT_ET, "106", 80, 90),
                    HerdInventory(farm="ALH", cow_id="101", etag=f"UK{IN_HERD_ET}", bdat=dt.date(2024, 1, 1)),
                    HerdInventory(farm="BNK", cow_id="102", etag=f"UK {IN_HERD}", bdat=dt.date(2023, 1, 1)),
                    HerdInventory(farm="ALH", cow_id="104", etag=f"UK{NO_INDEX}", bdat=dt.date(2024, 6, 1)),
                    HerdBirth(farm="ALH", cow_id="101", etag=f"UK{IN_HERD_ET}", bdat=dt.date(2024, 1, 1)),
                    HerdBirth(farm="ALH", cow_id="103", etag=f"UK{LEFT}", bdat=dt.date(2022, 6, 1)),
                    HerdBirth(farm="SFR", cow_id="106", etag=f"UK{LEFT_ET}", bdat=dt.date(2021, 4, 1)),
                ]
            )
            batch = EmbryoBatch(kind="flush", dam="DONOR", sire_1="SIRE")
            batch.implants.append(
                EmbryoImplant(
                    recipient_id="900",
                    implant_date=dt.date(2023, 3, 1),
                    outcome="live_heifer",
                    calf_id="101",
                    calf_sex="F",
                )
            )
            batch.implants.append(
                EmbryoImplant(
                    recipient_id="901",
                    implant_date=dt.date(2023, 3, 1),
                    outcome="bull",
                    calf_id="102",
                    calf_sex="M",
                )
            )
            batch.implants.append(
                EmbryoImplant(
                    recipient_id="902",
                    implant_date=dt.date(2021, 1, 1),
                    outcome="live_heifer",
                    calf_id="106",
                    calf_sex="F",
                )
            )
            session.add(batch)
            session.commit()

    def test_custom_index_is_offered_for_both_axes(self):
        self.assertIn({"key": "custom_index", "label": "Custom Index"}, list_traits())
        data = self.client.get("/genetics/api/genomic-progress/traits").get_json()
        self.assertIn("custom_index", [t["key"] for t in data["traits"]])

    def test_age_graph_reads_the_females_file_custom_index(self):
        with get_session() as session:
            payload = build_genomic_progress(session, trait="custom_index")
        self.assertEqual(payload["trait_label"], "Custom Index")
        self.assertEqual(payload["herd"], "in_herd")
        points = _by_cow(payload)
        self.assertEqual(set(points), {IN_HERD_ET, IN_HERD})
        self.assertEqual(points[IN_HERD_ET]["y"], 400.0)
        self.assertEqual(points[IN_HERD]["y"], 200.0)
        self.assertEqual(points[IN_HERD_ET]["x"], (dt.date.today() - dt.date(2024, 1, 1)).days)
        self.assertEqual((payload["y_min"], payload["y_max"]), (200.0, 400.0))
        self.assertEqual(payload["count"], 2)

    def test_trait_graph_uses_custom_index_on_either_axis(self):
        with get_session() as session:
            x_index = build_genomic_scatter(session, x_trait="custom_index", y_trait="pli")
            y_index = build_genomic_scatter(session, x_trait="pli", y_trait="custom_index")
        self.assertEqual(x_index["x_label"], "Custom Index")
        self.assertEqual(
            sorted((p["x"], p["y"]) for p in _all_points(x_index)),
            [(200.0, 100.0), (400.0, 300.0)],
        )
        self.assertEqual((x_index["x_min"], x_index["x_max"]), (200.0, 400.0))
        self.assertEqual(
            sorted((p["x"], p["y"]) for p in _all_points(y_index)),
            [(100.0, 200.0), (300.0, 400.0)],
        )
        with get_session() as session:
            pli_only = build_genomic_scatter(session, x_trait="milk_kg", y_trait="pli")
        self.assertEqual(pli_only["count"], 0)

    def test_all_animals_adds_leavers_from_the_births_file(self):
        with get_session() as session:
            in_herd = build_genomic_progress(session, trait="pli", herd="in_herd")
            everyone = build_genomic_progress(session, trait="pli", herd="all")
            scatter = build_genomic_scatter(session, x_trait="custom_index", y_trait="pli", herd="all")
            bnk_only = build_genomic_progress(session, trait="pli", farms=["BNK"], herd="all")
        self.assertEqual(set(_by_cow(in_herd)), {IN_HERD_ET, IN_HERD, NO_INDEX})
        self.assertEqual(set(_by_cow(everyone)), {IN_HERD_ET, IN_HERD, NO_INDEX, LEFT, LEFT_ET})
        points = _by_cow(everyone)
        left = points[LEFT]
        self.assertIn(left, everyone["points"]["ALH"])
        self.assertEqual(left["x"], (dt.date.today() - dt.date(2022, 6, 1)).days)
        self.assertFalse(left["in_herd"])
        self.assertFalse(left["et"])
        self.assertTrue(points[IN_HERD]["in_herd"])
        self.assertTrue(points[IN_HERD_ET]["in_herd"])
        left_et = points[LEFT_ET]
        self.assertFalse(left_et["in_herd"])
        self.assertTrue(left_et["et"])
        self.assertEqual(everyone["count"], 5)
        self.assertEqual(scatter["count"], 4)
        self.assertEqual(set(_by_cow(bnk_only)), {IN_HERD})

    def test_et_animals_come_from_the_embryos_register(self):
        with get_session() as session:
            age = build_genomic_progress(session, trait="custom_index", herd="all")
            scatter = build_genomic_scatter(session, x_trait="custom_index", y_trait="pli")
        age_points = _by_cow(age)
        self.assertTrue(age_points[IN_HERD_ET]["et"])
        self.assertTrue(age_points[LEFT_ET]["et"])
        self.assertFalse(age_points[LEFT_ET]["in_herd"])
        self.assertFalse(age_points[IN_HERD]["et"])
        self.assertEqual(age["et_count"], 2)
        scatter_points = _by_cow(scatter)
        self.assertTrue(scatter_points[IN_HERD_ET]["et"])
        self.assertFalse(scatter_points[IN_HERD]["et"])
        self.assertNotIn(LEFT_ET, scatter_points)
        self.assertEqual(scatter["et_count"], 1)

    def test_api_passes_the_herd_toggle_and_defaults_to_in_herd(self):
        everyone = self.client.get("/genetics/api/genomic-progress?trait=custom_index&herd=all").get_json()
        default = self.client.get("/genetics/api/genomic-progress?trait=custom_index").get_json()
        unknown = self.client.get("/genetics/api/genomic-progress?trait=custom_index&herd=nope").get_json()
        scatter = self.client.get(
            "/genetics/api/genomic-scatter?x_trait=custom_index&y_trait=pli&herd=all"
        ).get_json()
        self.assertEqual((everyone["herd"], everyone["count"]), ("all", 4))
        self.assertEqual((default["herd"], default["count"]), ("in_herd", 2))
        self.assertEqual(unknown["herd"], "in_herd")
        self.assertEqual((scatter["count"], scatter["et_count"]), (4, 2))
        omitted = self.client.get("/genetics/api/genomic-progress").get_json()
        omitted_scatter = self.client.get("/genetics/api/genomic-scatter").get_json()
        self.assertEqual(omitted["trait"], "custom_index")
        self.assertEqual(omitted_scatter["y_trait"], "custom_index")
        self.assertEqual(omitted_scatter["x_trait"], "milk_kg")

    def test_page_has_the_herd_toggle_and_et_legend(self):
        html = self.client.get("/genetics/genomic-progress").get_data(as_text=True)
        self.assertIn('class="slicer-group herd-slicer"', html)
        self.assertIn('data-value="in_herd"', html)
        self.assertIn("All animals", html)
        self.assertIn('const DEFAULT_Y_TRAIT = "custom_index";', html)
        self.assertIn('const DEFAULT_X_TRAIT = "milk_kg";', html)
        self.assertIn('scatterSeries("In herd"', html)
        self.assertIn('scatterSeries("Left herd"', html)
        self.assertIn('scatterSeries("ET"', html)
        self.assertIn('const IN_HERD_COLOR = "#16a34a";', html)
        self.assertIn('const LEFT_HERD_COLOR = "#dc2626";', html)
        self.assertIn('const ET_COLOR = "#1e90ff";', html)
        self.assertIn("if (p.et) etPoints.push(pt);", html)
        self.assertNotIn("FARM_COLORS", html)
        self.assertIn('params.set("herd", currentHerd)', html)


if __name__ == "__main__":
    unittest.main()
