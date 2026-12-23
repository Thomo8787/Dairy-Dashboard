"""Calving Yard tiles: close-up days, colostrum, birth weight, ease, technician."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

_fd, _DB_PATH = tempfile.mkstemp(prefix="calving-yard-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.auth import create_user  # noqa: E402
from services.calving_yard import (  # noqa: E402
    apply_calving_yard,
    calving_yard_technician_sections,
    calving_yard_tiles,
    herd_summary_missing_calving_yard,
)
from services.database import AppSetting, CowEvent, HerdBirth, get_session, init_db  # noqa: E402
from services.herd_events_import import (  # noqa: E402
    _clean_events_dataframe,
    _dataframe_to_mappings,
)
from services.herd_birth_import import (  # noqa: E402
    _clean_birth_dataframe,
    _dataframe_to_mappings as _birth_mappings,
)
from services.home_tiles import stored_herd_summary  # noqa: E402

import app as dashboard  # noqa: E402

_TODAY = dt.date(2026, 12, 21)


def _event(**kwargs) -> CowEvent:
    values = {
        "farm": "ALH",
        "cow_id": "101",
        "etag": "UK101",
        "event": "FRESH",
        "event_date": _TODAY,
        "lact": 2,
    }
    values.update(kwargs)
    return CowEvent(**values)


def _stp(**kwargs) -> CowEvent:
    values = {
        "farm": "ALH",
        "cow_id": "c1",
        "etag": "UKC1",
        "event": "STP",
        "event_date": _TODAY,
        "bdat": _TODAY,
        "lact": 0,
        "remark": "6.2",
        "cbrd": 1,
        "gndr": "F",
    }
    values.update(kwargs)
    return CowEvent(**values)


def _birth(**kwargs) -> HerdBirth:
    values = {
        "cow_id": "c1",
        "farm": "ALH",
        "bdat": _TODAY,
        "cbrd": 1,
        "gndr": "F",
        "category": "Dairy",
    }
    values.update(kwargs)
    return HerdBirth(**values)


def _dairy(tiles: dict) -> dict:
    return tiles["dairy"]


def _saved_trait(metric: str, label: str, name: str, value: float, avg_30: float) -> dict:
    return {
        "metric": metric,
        "label": label,
        "rows": [
            {
                "name": name,
                "value": value,
                "avg_30": avg_30,
                "title": f"{name} {label}",
                "avg_title": f"{name} {label} 30 days",
            }
        ],
    }


def _protein_trait_group() -> dict:
    return {"metric": "tech_total_protein", "label": "Total Protein", "rows": []}


def _complete_saved_summary(*, technician_traits: list[dict] | None = None) -> dict:
    traits = list(technician_traits) if technician_traits is not None else []
    if not any(row.get("metric") == "tech_total_protein" for row in traits):
        traits.append(_protein_trait_group())
    beef = [
        {
            "farm": farm,
            "days_in_close_up_heifers": None,
            "days_in_close_up_cows": None,
            "calving_ease": None,
            "total_protein": None,
            "technicians": [],
            "technician_traits": [_protein_trait_group()],
        }
        for farm in ("ALH", "COF", "SFR", "PRK")
    ]
    return {
        "gut_upset_codes": "cof-gutups",
        "farms": [
            {
                "farm": "ALH",
                "retained_placenta_12_month": 0,
                "discharge_12_month": 0,
                "heifer_metritis_12_month": 0,
                "pregnancy_rate": 32,
                "pregnancy_rate_12_month": 31,
                "pregnancy_rate_12_month_title": "12-month pregnancy rate",
                "heat_detection": 69.33,
                "heat_detection_title": (
                    "Average of the last 3 complete 21-day heat detection rates"
                ),
                "conception_rate": 41,
                "services": 80,
                "days_to_first_service": 72,
                "days_open": 110,
                "in_calf_100": 48,
                "not_in_calf_200": 12,
                "mortality": 2,
                "mastitis": 3,
                "tai_services": 0,
                "cows": 400,
                "mastitis_per_100": 18.2,
                "mortality_pct": 0.5,
            }
        ],
        "youngstock": {
            "conception_rate": 55,
            "embryo_conception_rate": 48,
            "mortality": 1,
            "certs": 1,
            "scours": 1,
            "pneumonia": 1,
            "da": 0,
            "dlwg_6": 0.8,
            "dlwg_11": 0.7,
            "under_390": 1,
            "calved_in": 80,
            "calved_in_24_36": 75,
            "sensehub": 11,
            "animals": 30,
            "dnb_pct": 1.0,
        },
        "calves": {
            "scours": 4,
            "pneumonia": 2,
            "growth": 0.9,
            "unweighed": 0,
            "animals": 12,
            "sensehub": 11,
            "colostrum_quality": None,
        },
        "beef_calves": [
            {
                "farm": "ALH",
                "scours": 1,
                "pneumonia": 0,
                "ave_days_on_farm": 60,
                "ave_days_on_farm_prior": 70,
                "colostrum_quality": None,
            }
        ],
        "calving_yard": {
            "close_up_split": "lact-1",
            "close_up_rule": "heifer-edat",
            "technician_protein_match": "calf-dam-fresh",
            "protein_cutoff": "five-and-under",
            "dairy": {
                "days_in_close_up_heifers": None,
                "days_in_close_up_cows": None,
                "calving_ease": None,
                "total_protein": None,
                "technicians": [],
                "technician_traits": traits,
            },
            "beef": beef,
        },
        "dnb_heifers": [{"farm": "ALH", "dnb": 2, "animals": 10}],
    }


class CalvingImportTests(unittest.TestCase):
    def test_events_keep_colyd_dcol_and_pen(self):
        raw = (
            "ID,ETAG,BDAT,FDAT,LACT,GNDR,EDAT,Event,DIM,Date,Remark,Technician,PEN,COLYD,DCOL\n"
            "101,UK101,01/01/2022,19/12/2026,2,F,01/06/2024,FRESH,0,19/12/2026,,Ann,20,4.5,22\n"
            "102,UK102,01/01/2022,20/12/2026,2,F,01/06/2024,FRESH,0,20/12/2026,,Ann,20,,\n"
        )
        frame = pd.read_csv(io.StringIO(raw), encoding="windows-1252", dayfirst=True)
        frame["Farm"] = "ALH"
        cleaned = _clean_events_dataframe(frame)
        rows = _dataframe_to_mappings(
            cleaned, dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc), "ALH"
        )
        by_cow = {row["cow_id"]: row for row in rows}
        self.assertEqual(by_cow["101"]["pen"], "20")
        self.assertEqual(by_cow["101"]["colyd"], 4.5)
        self.assertEqual(by_cow["101"]["dcol"], 22.0)
        self.assertEqual(by_cow["101"]["edat"], dt.date(2024, 6, 1))
        self.assertIsNone(by_cow["102"]["colyd"])
        self.assertIsNone(by_cow["102"]["dcol"])

    def test_an_events_file_without_the_new_fields_stores_no_value(self):
        raw = (
            "ID,ETAG,BDAT,FDAT,LACT,GNDR,EDAT,Event,DIM,Date,Remark,Technician\n"
            "101,UK101,01/01/2022,19/12/2026,2,F,01/06/2024,FRESH,0,19/12/2026,,Ann\n"
        )
        frame = pd.read_csv(io.StringIO(raw), encoding="windows-1252", dayfirst=True)
        frame["Farm"] = "ALH"
        cleaned = _clean_events_dataframe(frame)
        rows = _dataframe_to_mappings(
            cleaned, dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc), "ALH"
        )
        self.assertIsNone(rows[0]["colyd"])
        self.assertIsNone(rows[0]["dcol"])
        self.assertIsNone(rows[0]["pen"])

    def test_lowercase_headers_are_kept(self):
        raw = (
            "ID,ETAG,LACT,Event,Date,pen,colyd,dcol\n"
            "101,UK101,2,FRESH,19/12/2026,20,3.2,18\n"
        )
        frame = pd.read_csv(io.StringIO(raw), encoding="windows-1252", dayfirst=True)
        frame["Farm"] = "ALH"
        cleaned = _clean_events_dataframe(frame)
        rows = _dataframe_to_mappings(
            cleaned, dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc), "ALH"
        )
        self.assertEqual(rows[0]["pen"], "20")
        self.assertEqual(rows[0]["colyd"], 3.2)
        self.assertEqual(rows[0]["dcol"], 18.0)

    def test_birth_import_keeps_ease(self):
        raw = (
            "ID,ETAG,BDAT,CBRD,GNDR,BRTHW,EASE,DREG,DID\n"
            "1,UK1,19/12/2026,1,F,40,2,UK101,101\n"
            "2,UK2,18/12/2026,1,F,41,,UK102,102\n"
        )
        frame = pd.read_csv(io.StringIO(raw), encoding="windows-1252", dayfirst=True)
        frame["Farm"] = "ALH"
        cleaned, dropped = _clean_birth_dataframe(frame)
        self.assertEqual(dropped, 0)
        rows = _birth_mappings(cleaned, dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc))
        by_calf = {row["cow_id"]: row for row in rows}
        self.assertEqual(by_calf["1"]["ease"], 2.0)
        self.assertIsNone(by_calf["2"]["ease"])

    def test_a_birth_file_without_ease_stores_no_value(self):
        raw = (
            "ID,ETAG,BDAT,CBRD,GNDR,BRTHW,DREG,DID\n"
            "1,UK1,19/12/2026,1,F,40,UK101,101\n"
        )
        frame = pd.read_csv(io.StringIO(raw), encoding="windows-1252", dayfirst=True)
        frame["Farm"] = "ALH"
        cleaned, _dropped = _clean_birth_dataframe(frame)
        rows = _birth_mappings(cleaned, dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc))
        self.assertIsNone(rows[0]["ease"])

    def test_calving_ease_header_alias_is_kept(self):
        raw = (
            "ID,ETAG,BDAT,CBRD,GNDR,Calving Ease\n"
            "1,UK1,19/12/2026,1,F,3\n"
        )
        frame = pd.read_csv(io.StringIO(raw), encoding="windows-1252", dayfirst=True)
        frame["Farm"] = "ALH"
        cleaned, _dropped = _clean_birth_dataframe(frame)
        rows = _birth_mappings(cleaned, dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc))
        self.assertEqual(rows[0]["ease"], 3.0)


class CalvingYardAverageTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            db.query(AppSetting).filter(AppSetting.key.like("home.tiles.%")).delete(
                synchronize_session=False
            )

    def test_averages_use_seven_and_thirty_day_windows(self):
        with get_session() as db:
            db.add(
                _event(
                    cow_id="101",
                    etag="UK101",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=20),
                    remark="F010T020",
                )
            )
            db.add(
                _event(
                    cow_id="101",
                    etag="UK101",
                    event_date=_TODAY - dt.timedelta(days=2),
                    technician="Ann",
                    colyd=4.0,
                    dcol=20.0,
                    pen="20",
                )
            )
            db.add(
                _event(
                    cow_id="101",
                    etag="UK101",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="F020T001",
                )
            )
            db.add(
                _event(
                    cow_id="202",
                    etag="UK202",
                    event="TOCLOSE",
                    event_date=_TODAY - dt.timedelta(days=40),
                    pen="21",
                )
            )
            db.add(
                _event(
                    cow_id="202",
                    etag="UK202",
                    event_date=_TODAY - dt.timedelta(days=20),
                    technician="Ann",
                    colyd=6.0,
                    dcol=24.0,
                    pen="21",
                )
            )
            db.add(
                _event(
                    cow_id="202",
                    etag="UK202",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=20),
                    remark="F021T001",
                )
            )
            db.add(
                _birth(
                    cow_id="c1",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=40,
                    dam_id="101",
                    dam_etag="UK101",
                )
            )
            db.add(
                _birth(
                    cow_id="c2",
                    bdat=_TODAY - dt.timedelta(days=20),
                    birth_weight_kg=44,
                    dam_id="202",
                    dam_etag="UK202",
                )
            )
            db.add(
                _birth(
                    cow_id="c3",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=None,
                    dam_id="101",
                )
            )
        with get_session() as db:
            tiles = _dairy(calving_yard_tiles(db, today=_TODAY))
        self.assertIsNone(tiles["days_in_close_up_heifers"])
        self.assertIsNone(tiles["days_in_close_up_heifers_avg_30"])
        self.assertEqual(tiles["days_in_close_up_cows"], 18.0)
        self.assertEqual(tiles["days_in_close_up_cows_avg_30"], 19.0)
        self.assertEqual(tiles["colostrum_yield"], 4.0)
        self.assertEqual(tiles["colostrum_yield_avg_30"], 5.0)
        self.assertEqual(tiles["colostrum_score"], 20.0)
        self.assertEqual(tiles["colostrum_score_avg_30"], 22.0)
        self.assertEqual(tiles["birth_weight"], 40.0)
        self.assertEqual(tiles["birth_weight_avg_30"], 42.0)
        self.assertEqual(len(tiles["technicians"]), 1)
        self.assertEqual(tiles["technicians"][0]["name"], "Ann")
        self.assertEqual(tiles["technicians"][0]["tech_birth_weight"], 40.0)
        self.assertEqual(tiles["technicians"][0]["tech_birth_weight_avg_30"], 42.0)
        self.assertEqual(tiles["technicians"][0]["tech_colostrum_yield"], 4.0)
        self.assertEqual(tiles["technicians"][0]["tech_colostrum_yield_avg_30"], 5.0)
        self.assertEqual(tiles["technicians"][0]["tech_colostrum_score"], 20.0)
        self.assertEqual(tiles["technicians"][0]["tech_colostrum_score_avg_30"], 22.0)
        traits = {row["metric"]: row for row in tiles["technician_traits"]}
        self.assertEqual(
            [row["name"] for row in traits["tech_birth_weight"]["rows"]],
            ["Ann"],
        )
        self.assertEqual(traits["tech_colostrum_yield"]["rows"][0]["value"], 4.0)
        self.assertEqual(traits["tech_colostrum_score"]["rows"][0]["avg_30"], 22.0)

    def test_technician_traits_use_the_matched_fresh_and_seven_over_thirty(self):
        with get_session() as db:
            db.add(
                _event(
                    cow_id="801",
                    etag="UK801",
                    event_date=_TODAY - dt.timedelta(days=2),
                    technician="Ann",
                    colyd=4.0,
                    dcol=20.0,
                )
            )
            db.add(
                _event(
                    cow_id="802",
                    etag="UK802",
                    event_date=_TODAY - dt.timedelta(days=3),
                    technician="Bea",
                    colyd=6.0,
                    dcol=24.0,
                )
            )
            db.add(
                _event(
                    cow_id="803",
                    etag="UK803",
                    event_date=_TODAY - dt.timedelta(days=20),
                    technician="Ann",
                    colyd=8.0,
                    dcol=28.0,
                )
            )
            db.add(
                _birth(
                    cow_id="t1",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=40,
                    ease=1,
                    dam_id="801",
                    dam_etag="UK801",
                )
            )
            db.add(
                _birth(
                    cow_id="t1b",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=42,
                    ease=1,
                    dam_id="801",
                    dam_etag="UK801",
                )
            )
            db.add(
                _birth(
                    cow_id="t2",
                    bdat=_TODAY - dt.timedelta(days=3),
                    birth_weight_kg=44,
                    ease=3,
                    dam_id="802",
                    dam_etag="UK802",
                )
            )
            db.add(
                _birth(
                    cow_id="t3",
                    bdat=_TODAY - dt.timedelta(days=20),
                    birth_weight_kg=46,
                    ease=2,
                    dam_id="803",
                    dam_etag="UK803",
                )
            )
            db.add(
                _birth(
                    cow_id="t4",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=50,
                    ease=4,
                    dam_id="999",
                    dam_etag="UK999",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
            sections = calving_yard_technician_sections({"calving_yard": tiles})
        tiles = _dairy(tiles)
        by_name = {row["name"]: row for row in tiles["technicians"]}
        self.assertEqual(sorted(by_name), ["Ann", "Bea"])
        self.assertEqual(by_name["Ann"]["tech_birth_weight"], 41.0)
        self.assertEqual(by_name["Ann"]["tech_birth_weight_avg_30"], 42.7)
        self.assertEqual(by_name["Ann"]["tech_colostrum_yield"], 4.0)
        self.assertEqual(by_name["Ann"]["tech_colostrum_yield_avg_30"], 6.0)
        self.assertEqual(by_name["Ann"]["tech_colostrum_score"], 20.0)
        self.assertEqual(by_name["Ann"]["tech_colostrum_score_avg_30"], 24.0)
        self.assertEqual(by_name["Ann"]["tech_calving_ease"], 1.0)
        self.assertEqual(by_name["Ann"]["tech_calving_ease_avg_30"], 1.3)
        self.assertEqual(by_name["Bea"]["tech_birth_weight"], 44.0)
        self.assertEqual(by_name["Bea"]["tech_calving_ease"], 3.0)
        dairy_traits = {row["metric"]: row for row in sections["dairy"]["traits"]}
        self.assertEqual(
            [row["name"] for row in dairy_traits["tech_birth_weight"]["rows"]],
            ["Ann", "Bea"],
        )
        self.assertEqual(
            [row["farm"] for row in sections["beef"]],
            ["ALH", "COF", "SFR", "PRK"],
        )

    def test_technician_total_protein_uses_stp_and_the_fresh_technician(self):
        recent_start = _TODAY - dt.timedelta(days=29)
        prior_end = recent_start - dt.timedelta(days=1)
        with get_session() as db:
            db.add(
                _event(
                    cow_id="801",
                    etag="UK801",
                    event_date=_TODAY - dt.timedelta(days=2),
                    technician="Ann",
                )
            )
            db.add(
                _event(
                    cow_id="802",
                    etag="UK802",
                    event_date=_TODAY - dt.timedelta(days=3),
                    technician="Bea",
                )
            )
            db.add(
                _event(
                    cow_id="803",
                    etag="UK803",
                    event_date=prior_end - dt.timedelta(days=10),
                    technician="Ann",
                )
            )
            db.add(
                _event(
                    cow_id="804",
                    etag="UK804",
                    event_date=prior_end - dt.timedelta(days=40),
                    technician="Ann",
                )
            )
            db.add(
                _event(
                    cow_id="805",
                    etag="UK805",
                    event_date=prior_end - dt.timedelta(days=70),
                    technician="Ann",
                )
            )
            db.add(
                _birth(
                    cow_id="p1",
                    etag="UKP1",
                    bdat=_TODAY - dt.timedelta(days=2),
                    dam_id="801",
                    dam_etag="UK801",
                )
            )
            db.add(
                _birth(
                    cow_id="p2",
                    etag="UKP2",
                    bdat=_TODAY - dt.timedelta(days=3),
                    dam_id="801",
                    dam_etag="UK801",
                )
            )
            db.add(
                _birth(
                    cow_id="p3",
                    etag="UKP3",
                    bdat=_TODAY - dt.timedelta(days=3),
                    dam_id="802",
                    dam_etag="UK802",
                )
            )
            db.add(
                _birth(
                    cow_id="p4",
                    etag="UKP4",
                    bdat=prior_end - dt.timedelta(days=10),
                    dam_id="803",
                    dam_etag="UK803",
                )
            )
            db.add(
                _birth(
                    cow_id="p5",
                    etag="UKP5",
                    bdat=prior_end - dt.timedelta(days=40),
                    dam_id="804",
                    dam_etag="UK804",
                )
            )
            db.add(
                _birth(
                    cow_id="p6",
                    etag="UKP6",
                    bdat=prior_end - dt.timedelta(days=70),
                    dam_id="805",
                    dam_etag="UK805",
                )
            )
            db.add(
                _birth(
                    cow_id="p7",
                    etag="UKP7",
                    bdat=_TODAY - dt.timedelta(days=2),
                    cbrd=110,
                    gndr="M",
                    category="Beef",
                    dam_id="801",
                    dam_etag="UK801",
                )
            )
            db.add(
                _stp(
                    cow_id="p1",
                    etag="UKP1",
                    bdat=_TODAY - dt.timedelta(days=2),
                    event_date=_TODAY - dt.timedelta(days=1),
                    remark="4.8",
                    technician="Other",
                )
            )
            db.add(
                _stp(
                    cow_id="p2",
                    etag="UKP2",
                    bdat=_TODAY - dt.timedelta(days=3),
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="5.0",
                )
            )
            db.add(
                _stp(
                    cow_id="p3",
                    etag="UKP3",
                    bdat=_TODAY - dt.timedelta(days=3),
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="4.2",
                )
            )
            db.add(
                _stp(
                    cow_id="p4",
                    etag="UKP4",
                    bdat=prior_end - dt.timedelta(days=10),
                    event_date=prior_end - dt.timedelta(days=9),
                    remark="4.1",
                )
            )
            db.add(
                _stp(
                    cow_id="p5",
                    etag="UKP5",
                    bdat=prior_end - dt.timedelta(days=40),
                    event_date=prior_end - dt.timedelta(days=39),
                    remark="6.1",
                )
            )
            db.add(
                _stp(
                    cow_id="p6",
                    etag="UKP6",
                    bdat=prior_end - dt.timedelta(days=70),
                    event_date=prior_end - dt.timedelta(days=69),
                    remark="4.9",
                )
            )
            db.add(
                _stp(
                    cow_id="p7",
                    etag="UKP7",
                    bdat=_TODAY - dt.timedelta(days=2),
                    event_date=_TODAY - dt.timedelta(days=1),
                    remark="4.0",
                    cbrd=110,
                    gndr="M",
                )
            )
            db.add(
                _stp(
                    cow_id="p2",
                    etag="UKP2",
                    bdat=_TODAY - dt.timedelta(days=3),
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="",
                    r="",
                    t="",
                )
            )
            db.add(
                _stp(
                    cow_id="old",
                    etag="UKOLD",
                    bdat=_TODAY - dt.timedelta(days=12),
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="4.0",
                    lact=0,
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
            sections = calving_yard_technician_sections({"calving_yard": tiles})
        dairy = _dairy(tiles)
        by_name = {row["name"]: row for row in dairy["technicians"]}
        self.assertEqual(by_name["Ann"]["tech_total_protein"], 100.0)
        self.assertEqual(by_name["Ann"]["tech_total_protein_avg_30"], 66.7)
        self.assertEqual(by_name["Bea"]["tech_total_protein"], 100.0)
        self.assertIsNone(by_name["Bea"]["tech_total_protein_avg_30"])
        self.assertNotIn("Other", by_name)
        dairy_traits = {row["metric"]: row for row in sections["dairy"]["traits"]}
        self.assertEqual(
            [row["name"] for row in dairy_traits["tech_total_protein"]["rows"]],
            ["Ann", "Bea"],
        )
        self.assertEqual(dairy_traits["tech_total_protein"]["rows"][0]["value"], 100.0)
        self.assertEqual(dairy_traits["tech_total_protein"]["rows"][0]["avg_30"], 66.7)
        beef = {row["farm"]: row for row in tiles["beef"]}
        beef_tech = {row["name"]: row for row in beef["ALH"]["technicians"]}
        self.assertEqual(beef_tech["Ann"]["tech_total_protein"], 100.0)
        self.assertEqual(dairy_traits["tech_total_protein"]["label"], "Total Protein")

    def test_technician_total_protein_traces_the_calf_to_the_dam_fresh(self):
        born = _TODAY - dt.timedelta(days=2)
        with get_session() as db:
            db.add(
                _event(
                    cow_id="801",
                    etag="UK801",
                    event_date=born,
                    technician="Ann",
                )
            )
            db.add(
                _birth(
                    cow_id="p1",
                    etag="UKP1",
                    bdat=born,
                    dam_id="801",
                    dam_etag="UK801",
                )
            )
            db.add(
                _stp(
                    cow_id="UKP1",
                    etag=None,
                    bdat=born + dt.timedelta(days=1),
                    event_date=born + dt.timedelta(days=2),
                    remark="4.8",
                    technician="Other",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
            sections = calving_yard_technician_sections({"calving_yard": tiles})
        dairy = _dairy(tiles)
        by_name = {row["name"]: row for row in dairy["technicians"]}
        self.assertEqual(by_name["Ann"]["tech_total_protein"], 100.0)
        self.assertNotIn("Other", by_name)
        dairy_traits = {row["metric"]: row for row in sections["dairy"]["traits"]}
        self.assertEqual(
            [row["name"] for row in dairy_traits["tech_total_protein"]["rows"]],
            ["Ann"],
        )
        self.assertEqual(tiles["technician_protein_match"], "calf-dam-fresh")

    def test_missing_colyd_and_dcol_leave_those_tiles_empty(self):
        with get_session() as db:
            db.add(
                _event(
                    event_date=_TODAY - dt.timedelta(days=1),
                    technician="Ann",
                    pen="20",
                )
            )
            db.add(
                _birth(
                    cow_id="c1",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=41,
                    dam_id="101",
                )
            )
        with get_session() as db:
            tiles = _dairy(calving_yard_tiles(db, today=_TODAY))
        self.assertIsNone(tiles["colostrum_yield"])
        self.assertIsNone(tiles["colostrum_yield_avg_30"])
        self.assertIsNone(tiles["colostrum_score"])
        self.assertIsNone(tiles["colostrum_score_avg_30"])
        self.assertIsNone(tiles["calving_ease"])
        self.assertIsNone(tiles["calving_ease_prior"])
        self.assertEqual(tiles["birth_weight"], 41.0)
        self.assertIn("No COLYD stored", tiles["colostrum_yield_title"])
        self.assertIn("No DCOL stored", tiles["colostrum_score_title"])
        self.assertIn("No EASE stored", tiles["calving_ease_title"])

    def test_calving_ease_uses_thirty_days_and_the_ninety_before(self):
        with get_session() as db:
            db.add(_birth(cow_id="e1", bdat=_TODAY - dt.timedelta(days=2), ease=1, birth_weight_kg=40))
            db.add(_birth(cow_id="e2", bdat=_TODAY - dt.timedelta(days=10), ease=3, birth_weight_kg=41))
            db.add(_birth(cow_id="e3", bdat=_TODAY - dt.timedelta(days=40), ease=4, birth_weight_kg=42))
            db.add(_birth(cow_id="e4", bdat=_TODAY - dt.timedelta(days=5), ease=None, birth_weight_kg=43))
            db.add(
                _birth(
                    cow_id="e5",
                    farm="BNK",
                    category="Beef",
                    cbrd=110,
                    gndr="M",
                    bdat=_TODAY - dt.timedelta(days=3),
                    ease=5,
                    birth_weight_kg=50,
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        dairy = tiles["dairy"]
        self.assertEqual(dairy["calving_ease"], 2.0)
        self.assertEqual(dairy["calving_ease_prior"], 4.0)
        self.assertEqual(dairy["calving_ease_count_30"], 2)
        self.assertEqual(dairy["calving_ease_count_prior"], 1)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertEqual([row["farm"] for row in tiles["beef"]], ["ALH", "COF", "SFR", "PRK"])
        self.assertEqual(beef["ALH"]["calving_ease"], 5.0)
        self.assertEqual(beef["ALH"]["birth_weight"], 50.0)
        self.assertNotIn("BNK", beef)

    def test_total_protein_counts_five_and_under_and_the_prior_seven_day_average(self):
        def stp(**kwargs):
            values = {
                "event": "STP",
                "lact": 0,
                "cbrd": 1,
                "bdat": _TODAY - dt.timedelta(days=2),
                "event_date": _TODAY,
                "remark": "4.8",
            }
            values.update(kwargs)
            if "bdat" not in kwargs:
                values["bdat"] = values["event_date"] - dt.timedelta(days=2)
            return _event(**values)

        with get_session() as db:
            db.add(stp(cow_id="p1", etag="UKP1", remark="4.9"))
            db.add(stp(cow_id="p2", etag="UKP2", remark="4.2", event_date=_TODAY - dt.timedelta(days=6)))
            db.add(stp(cow_id="p3", etag="UKP3", remark="5.0"))
            db.add(stp(cow_id="p4", etag="UKP4", remark="5.4"))
            db.add(stp(cow_id="p1", etag="UKP1", remark="4.1", event_date=_TODAY - dt.timedelta(days=1)))
            db.add(stp(cow_id="p5", etag="UKP5", remark="4.7", event_date=_TODAY - dt.timedelta(days=7)))
            db.add(stp(cow_id="p6", etag="UKP6", remark="4.6", event_date=_TODAY - dt.timedelta(days=20)))
            db.add(stp(cow_id="p7", etag="UKP7", remark="4.5", event_date=_TODAY - dt.timedelta(days=34)))
            db.add(stp(cow_id="p8", etag="UKP8", remark="4.4", event_date=_TODAY - dt.timedelta(days=35)))
            db.add(stp(cow_id="p9", etag="UKP9", remark="4.3", lact=1))
            db.add(
                stp(
                    cow_id="p10",
                    etag="UKP10",
                    remark="4.0",
                    cbrd=110,
                    farm="BNK",
                )
            )
            db.add(
                stp(
                    cow_id="p11",
                    etag="UKP11",
                    remark="STP 4.4",
                    event_date=_TODAY - dt.timedelta(days=10),
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        dairy = tiles["dairy"]
        self.assertEqual(dairy["total_protein"], 3)
        self.assertEqual(dairy["total_protein_count_prior"], 4)
        self.assertEqual(dairy["total_protein_avg_7"], 1.0)
        self.assertIn("5 and under", dairy["total_protein_title"])
        self.assertIn("5 and under", dairy["total_protein_avg_7_title"])
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertEqual(beef["ALH"]["total_protein"], 1)
        self.assertEqual(beef["ALH"]["total_protein_avg_7"], 0)
        self.assertEqual(beef["COF"]["total_protein"], 0)

    def test_sections_keep_dairy_and_each_beef_farm_apart(self):
        with get_session() as db:
            db.add(_birth(cow_id="d1", farm="COF", birth_weight_kg=38, bdat=_TODAY - dt.timedelta(days=1)))
            db.add(
                _birth(
                    cow_id="b1",
                    farm="ALH",
                    category="Beef",
                    cbrd=110,
                    gndr="F",
                    birth_weight_kg=48,
                    bdat=_TODAY - dt.timedelta(days=1),
                )
            )
            db.add(
                _birth(
                    cow_id="b2",
                    farm="BNK",
                    category="Beef",
                    cbrd=110,
                    gndr="M",
                    birth_weight_kg=52,
                    bdat=_TODAY - dt.timedelta(days=1),
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        self.assertEqual(tiles["dairy"]["birth_weight"], 38.0)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertEqual([row["farm"] for row in tiles["beef"]], ["ALH", "COF", "SFR", "PRK"])
        self.assertEqual(beef["ALH"]["birth_weight"], 50.0)
        self.assertIsNone(beef["COF"]["birth_weight"])
        self.assertNotIn("BNK", beef)

    def test_close_up_splits_heifers_from_cows(self):
        with get_session() as db:
            db.add(
                _event(
                    cow_id="301",
                    etag="UK301",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=12),
                    remark="F010T020",
                    lact=1,
                )
            )
            db.add(
                _event(
                    cow_id="301",
                    etag="UK301",
                    event_date=_TODAY - dt.timedelta(days=2),
                    lact=1,
                    pen="20",
                )
            )
            db.add(
                _event(
                    cow_id="301",
                    etag="UK301",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="F020T001",
                    lact=1,
                )
            )
            db.add(
                _event(
                    cow_id="302",
                    etag="UK302",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=22),
                    remark="F010T021",
                    lact=2,
                )
            )
            db.add(
                _event(
                    cow_id="302",
                    etag="UK302",
                    event_date=_TODAY - dt.timedelta(days=2),
                    lact=2,
                    pen="21",
                )
            )
            db.add(
                _event(
                    cow_id="302",
                    etag="UK302",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="F021T001",
                    lact=2,
                )
            )
            db.add(
                _birth(
                    cow_id="h1",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=36,
                    dam_id="301",
                    dam_etag="UK301",
                )
            )
            db.add(
                _birth(
                    cow_id="c1",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=42,
                    dam_id="302",
                    dam_etag="UK302",
                )
            )
        with get_session() as db:
            tiles = _dairy(calving_yard_tiles(db, today=_TODAY))
        self.assertEqual(tiles["days_in_close_up_heifers"], 10.0)
        self.assertEqual(tiles["days_in_close_up_heifers_avg_30"], 10.0)
        self.assertEqual(tiles["days_in_close_up_cows"], 20.0)
        self.assertEqual(tiles["days_in_close_up_cows_avg_30"], 20.0)

    def test_sfr_move_from_309_to_311_keeps_the_close_up_stay(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="SFR",
                    cow_id="801",
                    etag="UK801",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=22),
                    remark="F310T309",
                    lact=2,
                )
            )
            db.add(
                _event(
                    farm="SFR",
                    cow_id="801",
                    etag="UK801",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=6),
                    remark="F309T311",
                    lact=2,
                )
            )
            db.add(
                _event(
                    farm="SFR",
                    cow_id="801",
                    etag="UK801",
                    event_date=_TODAY - dt.timedelta(days=2),
                    lact=2,
                    pen="311",
                )
            )
            db.add(
                _event(
                    farm="SFR",
                    cow_id="801",
                    etag="UK801",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="F311T300",
                    lact=2,
                )
            )
            db.add(
                _birth(
                    cow_id="sfr-c",
                    farm="SFR",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=41,
                    dam_id="801",
                    dam_etag="UK801",
                )
            )
        with get_session() as db:
            tiles = _dairy(calving_yard_tiles(db, today=_TODAY))
        self.assertIsNone(tiles["days_in_close_up_heifers"])
        self.assertEqual(tiles["days_in_close_up_cows"], 20.0)
        self.assertEqual(tiles["days_in_close_up_cows_avg_30"], 20.0)

    def test_prk_counts_days_in_pen_207(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="PRK",
                    cow_id="802",
                    etag="UK802",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=16),
                    remark="F200T207",
                    lact=1,
                )
            )
            db.add(
                _event(
                    farm="PRK",
                    cow_id="802",
                    etag="UK802",
                    event_date=_TODAY - dt.timedelta(days=2),
                    lact=1,
                    pen="207",
                )
            )
            db.add(
                _event(
                    farm="PRK",
                    cow_id="802",
                    etag="UK802",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="F207T001",
                    lact=1,
                )
            )
            db.add(
                _birth(
                    cow_id="prk-h",
                    farm="PRK",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=36,
                    dam_id="802",
                    dam_etag="UK802",
                )
            )
        with get_session() as db:
            tiles = _dairy(calving_yard_tiles(db, today=_TODAY))
        self.assertEqual(tiles["days_in_close_up_heifers"], 14.0)
        self.assertEqual(tiles["days_in_close_up_heifers_avg_30"], 14.0)
        self.assertIsNone(tiles["days_in_close_up_cows"])

    def test_sfr_heifer_without_a_close_up_move_counts_from_edat(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="SFR",
                    cow_id="810",
                    etag="UK810",
                    event_date=_TODAY - dt.timedelta(days=2),
                    lact=1,
                    edat=_TODAY - dt.timedelta(days=16),
                    pen="300",
                )
            )
            db.add(
                _birth(
                    cow_id="sfr-h-edat",
                    farm="SFR",
                    category="Beef",
                    cbrd=110,
                    gndr="F",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=36,
                    dam_id="810",
                    dam_etag="UK810",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertEqual(beef["SFR"]["days_in_close_up_heifers"], 14.0)
        self.assertEqual(beef["SFR"]["days_in_close_up_heifers_avg_30"], 14.0)
        self.assertIsNone(beef["SFR"]["days_in_close_up_cows"])

    def test_prk_heifer_without_a_close_up_move_counts_from_edat(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="PRK",
                    cow_id="811",
                    etag="UK811",
                    event_date=_TODAY - dt.timedelta(days=2),
                    lact=1,
                    edat=_TODAY - dt.timedelta(days=16),
                    pen="200",
                )
            )
            db.add(
                _birth(
                    cow_id="prk-h-edat",
                    farm="PRK",
                    category="Beef",
                    cbrd=110,
                    gndr="F",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=36,
                    dam_id="811",
                    dam_etag="UK811",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertEqual(beef["PRK"]["days_in_close_up_heifers"], 14.0)
        self.assertEqual(beef["PRK"]["days_in_close_up_heifers_avg_30"], 14.0)
        self.assertIsNone(beef["PRK"]["days_in_close_up_cows"])

    def test_cof_counts_days_in_pen_86(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="COF",
                    cow_id="803",
                    etag="UK803",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=18),
                    remark="F080T086",
                    lact=3,
                )
            )
            db.add(
                _event(
                    farm="COF",
                    cow_id="803",
                    etag="UK803",
                    event_date=_TODAY - dt.timedelta(days=1),
                    lact=3,
                    pen="86",
                )
            )
            db.add(
                _event(
                    farm="COF",
                    cow_id="803",
                    etag="UK803",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=1),
                    remark="F086T001",
                    lact=3,
                )
            )
            db.add(
                _birth(
                    cow_id="cof-c",
                    farm="COF",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=42,
                    dam_id="803",
                    dam_etag="UK803",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        self.assertEqual(tiles["dairy"]["days_in_close_up_cows"], 17.0)
        self.assertEqual(tiles["dairy"]["days_in_close_up_cows_avg_30"], 17.0)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertIsNone(beef["COF"]["days_in_close_up_cows"])

    def test_cof_heifer_without_a_move_to_86_counts_from_edat(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="COF",
                    cow_id="805",
                    etag="UK805",
                    event_date=_TODAY - dt.timedelta(days=2),
                    lact=1,
                    edat=_TODAY - dt.timedelta(days=16),
                    pen="80",
                )
            )
            db.add(
                _birth(
                    cow_id="cof-h-edat",
                    farm="COF",
                    category="Beef",
                    cbrd=110,
                    gndr="F",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=36,
                    dam_id="805",
                    dam_etag="UK805",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertEqual(beef["COF"]["days_in_close_up_heifers"], 14.0)
        self.assertEqual(beef["COF"]["days_in_close_up_heifers_avg_30"], 14.0)
        self.assertIsNone(beef["COF"]["days_in_close_up_cows"])

    def test_cof_heifer_move_to_86_ignores_edat(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="COF",
                    cow_id="806",
                    etag="UK806",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=12),
                    remark="F080T086",
                    lact=1,
                    edat=_TODAY - dt.timedelta(days=30),
                )
            )
            db.add(
                _event(
                    farm="COF",
                    cow_id="806",
                    etag="UK806",
                    event_date=_TODAY - dt.timedelta(days=2),
                    lact=1,
                    edat=_TODAY - dt.timedelta(days=30),
                    pen="86",
                )
            )
            db.add(
                _event(
                    farm="COF",
                    cow_id="806",
                    etag="UK806",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="F086T001",
                    lact=1,
                    edat=_TODAY - dt.timedelta(days=30),
                )
            )
            db.add(
                _birth(
                    cow_id="cof-h-move",
                    farm="COF",
                    category="Beef",
                    cbrd=110,
                    gndr="M",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=40,
                    dam_id="806",
                    dam_etag="UK806",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertEqual(beef["COF"]["days_in_close_up_heifers"], 10.0)
        self.assertEqual(beef["COF"]["days_in_close_up_heifers_avg_30"], 10.0)

    def test_cof_heifer_stay_over_forty_days_is_left_out(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="COF",
                    cow_id="807",
                    etag="UK807",
                    event_date=_TODAY - dt.timedelta(days=1),
                    lact=1,
                    edat=_TODAY - dt.timedelta(days=42),
                )
            )
            db.add(
                _birth(
                    cow_id="cof-h-long-edat",
                    farm="COF",
                    category="Beef",
                    cbrd=110,
                    gndr="F",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=35,
                    dam_id="807",
                    dam_etag="UK807",
                )
            )
            db.add(
                _event(
                    farm="COF",
                    cow_id="808",
                    etag="UK808",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=43),
                    remark="F080T086",
                    lact=1,
                    edat=_TODAY - dt.timedelta(days=50),
                )
            )
            db.add(
                _event(
                    farm="COF",
                    cow_id="808",
                    etag="UK808",
                    event_date=_TODAY - dt.timedelta(days=1),
                    lact=1,
                    edat=_TODAY - dt.timedelta(days=50),
                    pen="86",
                )
            )
            db.add(
                _birth(
                    cow_id="cof-h-long-move",
                    farm="COF",
                    category="Beef",
                    cbrd=110,
                    gndr="M",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=41,
                    dam_id="808",
                    dam_etag="UK808",
                )
            )
            db.add(
                _event(
                    farm="COF",
                    cow_id="809",
                    etag="UK809",
                    event_date=_TODAY - dt.timedelta(days=1),
                    lact=1,
                    edat=_TODAY - dt.timedelta(days=41),
                )
            )
            db.add(
                _birth(
                    cow_id="cof-h-forty",
                    farm="COF",
                    category="Beef",
                    cbrd=110,
                    gndr="F",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=37,
                    dam_id="809",
                    dam_etag="UK809",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertEqual(beef["COF"]["days_in_close_up_heifers"], 40.0)
        self.assertEqual(beef["COF"]["days_in_close_up_heifers_avg_30"], 40.0)
        self.assertEqual(beef["COF"]["days_in_close_up_heifers_count_7"], 1)

    def test_alh_still_counts_only_the_last_pen(self):
        with get_session() as db:
            db.add(
                _event(
                    cow_id="804",
                    etag="UK804",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=20),
                    remark="F010T020",
                    lact=2,
                )
            )
            db.add(
                _event(
                    cow_id="804",
                    etag="UK804",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=5),
                    remark="F020T021",
                    lact=2,
                )
            )
            db.add(
                _event(
                    cow_id="804",
                    etag="UK804",
                    event_date=_TODAY - dt.timedelta(days=2),
                    lact=2,
                    pen="21",
                )
            )
            db.add(
                _event(
                    cow_id="804",
                    etag="UK804",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="F021T001",
                    lact=2,
                )
            )
            db.add(
                _birth(
                    cow_id="alh-c",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=40,
                    dam_id="804",
                    dam_etag="UK804",
                )
            )
        with get_session() as db:
            tiles = _dairy(calving_yard_tiles(db, today=_TODAY))
        self.assertEqual(tiles["days_in_close_up_cows"], 3.0)
        self.assertEqual(tiles["days_in_close_up_cows_avg_30"], 3.0)

    def test_lact_zero_is_left_out_of_both_close_up_tiles(self):
        with get_session() as db:
            db.add(
                _event(
                    cow_id="303",
                    etag="UK303",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=9),
                    remark="F010T020",
                    lact=0,
                )
            )
            db.add(
                _event(
                    cow_id="303",
                    etag="UK303",
                    event_date=_TODAY - dt.timedelta(days=1),
                    lact=0,
                    pen="20",
                )
            )
            db.add(
                _event(
                    cow_id="303",
                    etag="UK303",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=1),
                    remark="F020T001",
                    lact=0,
                )
            )
            db.add(
                _birth(
                    cow_id="z1",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=35,
                    dam_id="303",
                    dam_etag="UK303",
                )
            )
        with get_session() as db:
            tiles = _dairy(calving_yard_tiles(db, today=_TODAY))
        self.assertIsNone(tiles["days_in_close_up_heifers"])
        self.assertIsNone(tiles["days_in_close_up_cows"])

    def test_colostrum_follows_the_matched_calf_section(self):
        with get_session() as db:
            db.add(
                _event(
                    cow_id="601",
                    etag="UK601",
                    event_date=_TODAY - dt.timedelta(days=1),
                    lact=1,
                    colyd=4.5,
                    dcol=22.0,
                )
            )
            db.add(
                _event(
                    cow_id="602",
                    etag="UK602",
                    event_date=_TODAY - dt.timedelta(days=1),
                    lact=2,
                    colyd=9.0,
                    dcol=30.0,
                )
            )
            db.add(
                _birth(
                    cow_id="d601",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=38,
                    dam_id="601",
                    dam_etag="UK601",
                )
            )
            db.add(
                _birth(
                    cow_id="b602",
                    farm="ALH",
                    category="Beef",
                    cbrd=110,
                    gndr="F",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=49,
                    dam_id="602",
                    dam_etag="UK602",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        self.assertEqual(tiles["dairy"]["colostrum_yield"], 4.5)
        self.assertEqual(tiles["dairy"]["colostrum_score"], 22.0)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertEqual(beef["ALH"]["colostrum_yield"], 9.0)
        self.assertEqual(beef["ALH"]["colostrum_score"], 30.0)
        self.assertIsNone(beef["COF"]["colostrum_yield"])

    def test_bnk_birth_matches_an_alh_fresh_on_the_shared_herd(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="ALH",
                    cow_id="701",
                    etag="UK701",
                    event_date=_TODAY - dt.timedelta(days=1),
                    lact=2,
                    colyd=5.0,
                    dcol=21.0,
                )
            )
            db.add(
                _birth(
                    cow_id="bnk-d",
                    farm="BNK",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=37,
                    dam_id="701",
                    dam_etag="UK701",
                )
            )
        with get_session() as db:
            tiles = _dairy(calving_yard_tiles(db, today=_TODAY))
        self.assertEqual(tiles["colostrum_yield"], 5.0)
        self.assertEqual(tiles["colostrum_score"], 21.0)

    def test_alh_close_up_includes_bnk_heifers_and_cows(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="BNK",
                    cow_id="501",
                    etag="UK501",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=11),
                    remark="F010T030",
                    lact=1,
                )
            )
            db.add(
                _event(
                    farm="BNK",
                    cow_id="501",
                    etag="UK501",
                    event_date=_TODAY - dt.timedelta(days=1),
                    lact=1,
                    pen="30",
                )
            )
            db.add(
                _event(
                    farm="BNK",
                    cow_id="501",
                    etag="UK501",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=1),
                    remark="F030T001",
                    lact=1,
                )
            )
            db.add(
                _event(
                    farm="BNK",
                    cow_id="502",
                    etag="UK502",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=16),
                    remark="F010T031",
                    lact=3,
                )
            )
            db.add(
                _event(
                    farm="BNK",
                    cow_id="502",
                    etag="UK502",
                    event_date=_TODAY - dt.timedelta(days=1),
                    lact=3,
                    pen="31",
                )
            )
            db.add(
                _event(
                    farm="BNK",
                    cow_id="502",
                    etag="UK502",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=1),
                    remark="F031T001",
                    lact=3,
                )
            )
            db.add(
                _birth(
                    cow_id="bnk-h",
                    farm="BNK",
                    category="Beef",
                    cbrd=110,
                    gndr="F",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=46,
                    dam_id="501",
                    dam_etag="UK501",
                )
            )
            db.add(
                _birth(
                    cow_id="bnk-c",
                    farm="BNK",
                    category="Beef",
                    cbrd=110,
                    gndr="M",
                    bdat=_TODAY - dt.timedelta(days=1),
                    birth_weight_kg=50,
                    dam_id="502",
                    dam_etag="UK502",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertEqual(beef["ALH"]["days_in_close_up_heifers"], 10.0)
        self.assertEqual(beef["ALH"]["days_in_close_up_cows"], 15.0)
        self.assertNotIn("BNK", beef)

    def test_beef_close_up_and_technician_use_the_matched_fresh(self):
        with get_session() as db:
            db.add(
                _event(
                    farm="ALH",
                    cow_id="401",
                    etag="UK401",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=16),
                    remark="F010T030",
                )
            )
            db.add(
                _event(
                    farm="ALH",
                    cow_id="401",
                    etag="UK401",
                    event_date=_TODAY - dt.timedelta(days=2),
                    technician="Ann",
                    pen="30",
                )
            )
            db.add(
                _event(
                    farm="ALH",
                    cow_id="401",
                    etag="UK401",
                    event="MOVE",
                    event_date=_TODAY - dt.timedelta(days=2),
                    remark="F030T001",
                )
            )
            db.add(
                _birth(
                    cow_id="b1",
                    farm="ALH",
                    category="Beef",
                    cbrd=110,
                    gndr="F",
                    bdat=_TODAY - dt.timedelta(days=2),
                    birth_weight_kg=48,
                    dam_id="401",
                    dam_etag="UK401",
                )
            )
        with get_session() as db:
            tiles = calving_yard_tiles(db, today=_TODAY)
        beef = {row["farm"]: row for row in tiles["beef"]}
        self.assertIsNone(beef["ALH"]["days_in_close_up_heifers"])
        self.assertEqual(beef["ALH"]["days_in_close_up_cows"], 14.0)
        self.assertEqual(beef["ALH"]["days_in_close_up_cows_avg_30"], 14.0)
        self.assertEqual(beef["ALH"]["technicians"][0]["name"], "Ann")
        self.assertEqual(beef["ALH"]["technicians"][0]["tech_birth_weight"], 48.0)
        self.assertIsNone(tiles["dairy"]["days_in_close_up_heifers"])
        self.assertIsNone(tiles["dairy"]["days_in_close_up_cows"])
        self.assertEqual(tiles["dairy"]["technicians"], [])

    def test_a_saved_snapshot_without_calving_yard_is_filled_once(self):
        saved = {
            "gut_upset_codes": "cof-gutups",
            "farms": [
                {
                    "farm": "ALH",
                    "retained_placenta_12_month": 0,
                    "discharge_12_month": 0,
                    "heifer_metritis_12_month": 0,
                    "pregnancy_rate": 32,
                    "pregnancy_rate_12_month": 31,
                    "pregnancy_rate_12_month_title": "12-month pregnancy rate",
                    "heat_detection": 69.33,
                    "heat_detection_title": (
                        "Average of the last 3 complete 21-day heat detection rates"
                    ),
                    "conception_rate": 41,
                    "services": 80,
                    "days_to_first_service": 72,
                    "days_open": 110,
                    "in_calf_100": 48,
                    "not_in_calf_200": 12,
                    "mortality": 2,
                    "mastitis": 3,
                    "tai_services": 0,
                    "cows": 400,
                    "mastitis_per_100": 18.2,
                    "mortality_pct": 0.5,
                }
            ],
            "youngstock": {
                "conception_rate": 55,
                "embryo_conception_rate": 48,
                "mortality": 1,
                "certs": 1,
                "scours": 1,
                "pneumonia": 1,
                "da": 0,
                "dlwg_6": 0.8,
                "dlwg_11": 0.7,
                "under_390": 1,
                "calved_in": 80,
                "calved_in_24_36": 75,
                "sensehub": 11,
                "animals": 30,
                "dnb_pct": 1.0,
            },
            "calves": {
                "scours": 4,
                "pneumonia": 2,
                "growth": 0.9,
                "unweighed": 0,
                "animals": 12,
                "sensehub": 11,
                "colostrum_quality": None,
            },
            "beef_calves": [
                {
                    "farm": "ALH",
                    "scours": 1,
                    "pneumonia": 0,
                    "ave_days_on_farm": 60,
                    "ave_days_on_farm_prior": 70,
                    "colostrum_quality": None,
                }
            ],
            "dnb_heifers": [{"farm": "ALH", "dnb": 2, "animals": 10}],
        }
        with get_session() as db:
            db.add(
                _birth(
                    cow_id="c1",
                    bdat=dt.date.today() - dt.timedelta(days=1),
                    birth_weight_kg=40,
                )
            )
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(saved),
                    updated_at=dt.datetime.now(dt.timezone.utc),
                )
            )
        with (
            patch("services.home_tiles.build_home_herd_summary") as rebuild,
            patch(
                "services.calving_yard.calving_yard_tiles",
                wraps=calving_yard_tiles,
            ) as compute,
        ):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        rebuild.assert_not_called()
        self.assertEqual(compute.call_count, 1)
        self.assertEqual(first["calving_yard"]["dairy"]["birth_weight"], 40.0)
        self.assertEqual(second["calving_yard"]["dairy"]["birth_weight"], 40.0)
        self.assertEqual(first["calves"]["scours"], 4)

    def test_missing_check_matches_the_saved_shape(self):
        self.assertTrue(herd_summary_missing_calving_yard({"calves": {}}))
        self.assertTrue(
            herd_summary_missing_calving_yard(
                {
                    "calving_yard": {
                        "dairy": {
                            "days_in_close_up": None,
                            "calving_ease": None,
                        },
                        "beef": [
                            {"farm": "ALH"},
                            {"farm": "BNK"},
                            {"farm": "COF"},
                            {"farm": "SFR"},
                            {"farm": "PRK"},
                        ],
                    }
                }
            )
        )
        self.assertTrue(
            herd_summary_missing_calving_yard(
                {
                    "calving_yard": {
                        "dairy": {
                            "days_in_close_up_heifers": None,
                            "days_in_close_up_cows": None,
                            "calving_ease": None,
                        },
                        "beef": [
                            {"farm": "ALH"},
                            {"farm": "COF"},
                            {"farm": "SFR"},
                            {"farm": "PRK"},
                        ],
                        "close_up_split": "lact-1",
                    }
                }
            )
        )
        self.assertTrue(
            herd_summary_missing_calving_yard(
                {
                    "calving_yard": {
                        "dairy": {
                            "days_in_close_up_heifers": None,
                            "days_in_close_up_cows": None,
                            "calving_ease": None,
                        },
                        "beef": [
                            {"farm": "ALH"},
                            {"farm": "COF"},
                            {"farm": "SFR"},
                            {"farm": "PRK"},
                        ],
                        "close_up_split": "lact-1",
                        "close_up_rule": "listed-pens-stay",
                    }
                }
            )
        )
        self.assertTrue(
            herd_summary_missing_calving_yard(
                {
                    "calving_yard": {
                        "dairy": {
                            "days_in_close_up_heifers": None,
                            "days_in_close_up_cows": None,
                            "calving_ease": None,
                        },
                        "beef": [
                            {"farm": "ALH"},
                            {"farm": "COF"},
                            {"farm": "SFR"},
                            {"farm": "PRK"},
                        ],
                        "close_up_split": "lact-1",
                        "close_up_rule": "cof-heifer-edat",
                    }
                }
            )
        )
        self.assertTrue(
            herd_summary_missing_calving_yard(
                {
                    "calving_yard": {
                        "dairy": {
                            "days_in_close_up_heifers": None,
                            "days_in_close_up_cows": None,
                            "calving_ease": None,
                        },
                        "beef": [
                            {"farm": "ALH"},
                            {"farm": "COF"},
                            {"farm": "SFR"},
                            {"farm": "PRK"},
                        ],
                        "close_up_split": "lact-1",
                        "close_up_rule": "heifer-edat",
                    }
                }
            )
        )
        self.assertFalse(
            herd_summary_missing_calving_yard(
                {
                    "calving_yard": {
                        "dairy": {
                            "days_in_close_up_heifers": None,
                            "days_in_close_up_cows": None,
                            "calving_ease": None,
                            "total_protein": None,
                            "technician_traits": [
                                {
                                    "metric": "tech_total_protein",
                                    "label": "Total Protein",
                                    "rows": [],
                                }
                            ],
                        },
                        "beef": [
                            {
                                "farm": "ALH",
                                "total_protein": None,
                                "technician_traits": [
                                    {
                                        "metric": "tech_total_protein",
                                        "label": "Total Protein",
                                        "rows": [],
                                    }
                                ],
                            },
                            {
                                "farm": "COF",
                                "total_protein": None,
                                "technician_traits": [
                                    {
                                        "metric": "tech_total_protein",
                                        "label": "Total Protein",
                                        "rows": [],
                                    }
                                ],
                            },
                            {
                                "farm": "SFR",
                                "total_protein": None,
                                "technician_traits": [
                                    {
                                        "metric": "tech_total_protein",
                                        "label": "Total Protein",
                                        "rows": [],
                                    }
                                ],
                            },
                            {
                                "farm": "PRK",
                                "total_protein": None,
                                "technician_traits": [
                                    {
                                        "metric": "tech_total_protein",
                                        "label": "Total Protein",
                                        "rows": [],
                                    }
                                ],
                            },
                        ],
                        "close_up_split": "lact-1",
                        "close_up_rule": "heifer-edat",
                        "technician_protein_match": "calf-dam-fresh",
                        "protein_cutoff": "five-and-under",
                    }
                }
            )
        )
        self.assertTrue(
            herd_summary_missing_calving_yard(
                {
                    "calving_yard": {
                        "dairy": {
                            "days_in_close_up_heifers": None,
                            "days_in_close_up_cows": None,
                            "calving_ease": None,
                            "total_protein": None,
                            "technician_traits": [
                                {
                                    "metric": "tech_total_protein",
                                    "label": "Total Protein",
                                    "rows": [],
                                }
                            ],
                        },
                        "beef": [
                            {
                                "farm": farm,
                                "total_protein": None,
                                "technician_traits": [
                                    {
                                        "metric": "tech_total_protein",
                                        "label": "Total Protein",
                                        "rows": [],
                                    }
                                ],
                            }
                            for farm in ("ALH", "COF", "SFR", "PRK")
                        ],
                        "close_up_split": "lact-1",
                        "close_up_rule": "heifer-edat",
                        "technician_protein_match": "calf-dam-fresh",
                    }
                }
            )
        )
        self.assertTrue(
            herd_summary_missing_calving_yard(
                {
                    "calving_yard": {
                        "dairy": {
                            "days_in_close_up_heifers": None,
                            "days_in_close_up_cows": None,
                            "calving_ease": None,
                            "total_protein": None,
                            "technician_traits": [
                                {
                                    "metric": "tech_total_protein",
                                    "label": "Total Protein",
                                    "rows": [],
                                }
                            ],
                        },
                        "beef": [
                            {
                                "farm": farm,
                                "total_protein": None,
                                "technician_traits": [
                                    {
                                        "metric": "tech_total_protein",
                                        "label": "Total Protein",
                                        "rows": [],
                                    }
                                ],
                            }
                            for farm in ("ALH", "COF", "SFR", "PRK")
                        ],
                        "close_up_split": "lact-1",
                        "close_up_rule": "heifer-edat",
                    }
                }
            )
        )


class CalvingYardPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="calving-yard@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True, "perm_technicians": True},
        )

    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            db.query(AppSetting).filter(AppSetting.key.like("home.tiles.%")).delete(
                synchronize_session=False
            )

    def _login(self):
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": "calving-yard@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        return client

    def test_home_places_calving_yard_between_youngstock_and_issues(self):
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": "calving-yard@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        html = client.get("/").get_data(as_text=True)
        nav = html.split('class="home-screen-switch"', 1)[1].split("</div>", 1)[0]
        self.assertLess(nav.find(">Youngstock Health<"), nav.find(">Calving Yard<"))
        self.assertLess(nav.find(">Calving Yard<"), nav.find(">Issues"))
        yard = html.split('id="home-calving-yard"', 1)[1].split("</section>", 1)[0]
        self.assertIn(">Dairy calves<", yard)
        self.assertIn(">Beef<", yard)
        self.assertIn(">ALH<", yard)
        self.assertNotIn(">BNK<", yard)
        self.assertIn(">COF<", yard)
        self.assertIn(">SFR<", yard)
        self.assertIn(">PRK<", yard)
        self.assertIn("Heifers days in close up", yard)
        self.assertIn("Cows days in close up", yard)
        self.assertIn(
            "SFR, PRK, and COF heifers count a MOVE into that farm's close-up pen when they have one, otherwise EDAT until calving",
            yard,
        )
        self.assertIn("COF counts pen 86", yard)
        self.assertIn("Colostrum Yield", yard)
        self.assertIn("Colostrum Score", yard)
        self.assertIn("Average Birth Weight", yard)
        self.assertIn("Calving Ease", yard)
        self.assertIn("Total Protein", yard)
        self.assertIn('data-metric="total_protein"', yard)
        self.assertIn('href="/events/total-protein"', yard)
        self.assertNotIn(">Technicians</a>", yard)
        self.assertNotIn("calving-yard-toolbar", html)
        row = html.split('class="home-screen-row"', 1)[1].split("<section", 1)[0]
        self.assertIn('data-health-screen="calving-yard" hidden', row)
        self.assertIn('class="home-screen-btn" href="/calving-yard/technicians"', row)
        self.assertIn(">Technicians</a>", row)
        self.assertLess(row.find("Youngstock Health tile figures"), row.find(">Technicians</a>"))
        self.assertNotIn("Birth weight by Technician", yard)
        self.assertNotIn("Birth weight by Technician", html)
        self.assertNotIn("${row.name} birth weight", html)
        self.assertIn("last 7 days", yard)
        self.assertIn("last 30 days", yard)
        self.assertIn("90 days before the last 30 days", yard)
        self.assertIn('data-section="dairy"', yard)
        self.assertIn('data-farm="ALH"', yard)
        self.assertNotIn('data-farm="BNK"', yard)
        health = html.split('id="home-youngstock-health"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Dairy calves Colostrum Quality", health)
        self.assertIn('days_in_close_up_heifers: "days_in_close_up_heifers_avg_30"', html)
        self.assertIn('days_in_close_up_cows: "days_in_close_up_cows_avg_30"', html)
        self.assertIn('calving_ease: "calving_ease_prior"', html)
        self.assertIn('total_protein: "total_protein_avg_7"', html)
        self.assertIn('"calving-yard": document.getElementById("home-calving-yard")', html)

    def test_technicians_page_groups_traits_in_calving_yard_sections(self):
        client = self._login()
        page = client.get("/calving-yard/technicians")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn(">Dairy calves<", html)
        self.assertIn(">Beef<", html)
        self.assertIn(">ALH<", html)
        self.assertNotIn(">BNK<", html)
        self.assertIn(">COF<", html)
        self.assertIn(">SFR<", html)
        self.assertIn(">PRK<", html)
        self.assertIn(">Birth weight<", html)
        self.assertIn(">Colostrum yield<", html)
        self.assertIn(">Colostrum score<", html)
        self.assertIn(">Calving ease<", html)
        self.assertIn(">Total Protein<", html)
        self.assertIn("last 7 days", html)
        self.assertIn("last 30 days", html)
        self.assertIn("5 and under", html)
        self.assertIn("90 days before that", html)
        self.assertIn('href="/?screen=calving-yard"', html)
        self.assertIn("calving-yard-technicians-page", html)

    def test_technicians_page_reads_the_saved_home_snapshot(self):
        saved = _complete_saved_summary(
            technician_traits=[
                _saved_trait("tech_birth_weight", "Birth weight", "Ann", 99.1, 88.2),
                _saved_trait("tech_colostrum_yield", "Colostrum yield", "Ann", 7.7, 6.6),
                _saved_trait("tech_colostrum_score", "Colostrum score", "Ann", 33.0, 22.0),
                _saved_trait("tech_calving_ease", "Calving ease", "Ann", 4.4, 3.3),
            ]
        )
        with get_session() as db:
            db.add(
                _event(
                    event_date=dt.date.today() - dt.timedelta(days=1),
                    technician="Bea",
                    colyd=4.0,
                    dcol=20.0,
                )
            )
            db.add(
                _birth(
                    cow_id="c1",
                    bdat=dt.date.today() - dt.timedelta(days=1),
                    birth_weight_kg=40,
                    ease=1,
                    dam_id="101",
                    dam_etag="UK101",
                )
            )
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(saved),
                    updated_at=dt.datetime.now(dt.timezone.utc),
                )
            )
        client = self._login()
        with patch(
            "services.calving_yard.calving_yard_tiles",
            wraps=calving_yard_tiles,
        ) as compute:
            page = client.get("/calving-yard/technicians")
            again = client.get("/calving-yard/technicians")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(again.status_code, 200)
        compute.assert_not_called()
        html = page.get_data(as_text=True)
        self.assertIn(">Ann<", html)
        self.assertIn(">99.1<", html)
        self.assertIn(">88.2<", html)
        self.assertIn(">7.7<", html)
        self.assertIn(">6.6<", html)
        self.assertIn(">33.0<", html)
        self.assertIn(">22.0<", html)
        self.assertIn(">4.4<", html)
        self.assertIn(">3.3<", html)
        self.assertNotIn(">Bea<", html)
        self.assertNotIn(">40.0<", html)

    def test_technicians_page_fills_a_missing_snapshot_once(self):
        with get_session() as db:
            db.add(
                _event(
                    event_date=dt.date.today() - dt.timedelta(days=1),
                    technician="Ann",
                    colyd=4.0,
                    dcol=20.0,
                )
            )
            db.add(
                _birth(
                    cow_id="c1",
                    bdat=dt.date.today() - dt.timedelta(days=1),
                    birth_weight_kg=40,
                    ease=1,
                    dam_id="101",
                    dam_etag="UK101",
                )
            )
        client = self._login()
        with patch(
            "services.calving_yard.calving_yard_tiles",
            wraps=calving_yard_tiles,
        ) as compute:
            first = client.get("/calving-yard/technicians")
            second = client.get("/calving-yard/technicians")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(compute.call_count, 1)
        html = first.get_data(as_text=True)
        again = second.get_data(as_text=True)
        self.assertIn(">Ann<", html)
        self.assertIn(">40.0<", html)
        self.assertIn(">Ann<", again)
        self.assertIn(">40.0<", again)


class TechniciansPermissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="technicians-admin@example.com",
            password="test-pass-123",
            is_admin=True,
        )
        create_user(
            email="technicians-off@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )
        create_user(
            email="technicians-on@example.com",
            password="test-pass-123",
            permissions={
                "perm_home": True,
                "perm_events": True,
                "perm_technicians": True,
            },
        )

    def _login(self, email: str):
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        return client

    def test_user_setup_lists_technicians_as_a_page(self):
        client = self._login("technicians-admin@example.com")
        html = client.get("/users").get_data(as_text=True)
        create = html.split("<h2>Existing users</h2>", 1)[0]
        pages = create.split("<legend>Pages</legend>", 1)[1].split("</fieldset>", 1)[0]
        actions = create.split("<legend>Actions</legend>", 1)[1].split("</fieldset>", 1)[0]
        self.assertIn('name="perm_technicians"', pages)
        self.assertIn("Technicians", pages)
        self.assertLess(pages.index("Events"), pages.index("Technicians"))
        self.assertNotIn('name="perm_technicians" value="1" checked', pages)
        self.assertNotIn("perm_technicians", actions)

        saved = client.post(
            "/users/create",
            data={
                "email": "technicians-created@example.com",
                "password": "test-pass-123",
                "perm_home": "1",
                "perm_events": "1",
                "perm_technicians": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(saved.status_code, 200)
        from services.auth import get_user_by_email

        account = get_user_by_email("technicians-created@example.com")
        self.assertIsNotNone(account)
        self.assertTrue(account.perm_technicians)
        self.assertTrue(account.perm_events)

    def test_technicians_off_hides_the_button_and_blocks_the_page(self):
        client = self._login("technicians-off@example.com")
        html = client.get("/").get_data(as_text=True)
        row = html.split('class="home-screen-row"', 1)[1].split("<section", 1)[0]
        self.assertIn(">Calving Yard<", html)
        self.assertNotIn('href="/calving-yard/technicians"', row)
        self.assertNotIn(">Technicians</a>", row)
        page = client.get("/calving-yard/technicians", follow_redirects=True)
        self.assertEqual(page.status_code, 200)
        blocked = page.get_data(as_text=True)
        self.assertIn("You do not have permission to view that page.", blocked)
        self.assertNotIn("calving-yard-technicians-page", blocked)

    def test_technicians_on_shows_the_button_and_opens_the_page(self):
        client = self._login("technicians-on@example.com")
        html = client.get("/").get_data(as_text=True)
        row = html.split('class="home-screen-row"', 1)[1].split("<section", 1)[0]
        self.assertIn('class="home-screen-btn" href="/calving-yard/technicians"', row)
        self.assertIn(">Technicians</a>", row)
        page = client.get("/calving-yard/technicians")
        self.assertEqual(page.status_code, 200)
        self.assertIn("calving-yard-technicians-page", page.get_data(as_text=True))


class ApplyCalvingYardTests(unittest.TestCase):
    def test_apply_writes_the_saved_shape(self):
        init_db()
        summary: dict = {}
        with get_session() as db:
            apply_calving_yard(db, summary, today=_TODAY)
        self.assertIn("calving_yard", summary)
        self.assertIn("dairy", summary["calving_yard"])
        self.assertIn("technicians", summary["calving_yard"]["dairy"])
        self.assertIn("technician_traits", summary["calving_yard"]["dairy"])
        self.assertIn("total_protein", summary["calving_yard"]["dairy"])
        self.assertEqual(summary["calving_yard"]["close_up_split"], "lact-1")
        self.assertEqual(summary["calving_yard"]["close_up_rule"], "heifer-edat")
        self.assertEqual(
            summary["calving_yard"]["technician_protein_match"],
            "calf-dam-fresh",
        )
        self.assertEqual(
            summary["calving_yard"]["protein_cutoff"],
            "five-and-under",
        )
        self.assertEqual(
            [row["farm"] for row in summary["calving_yard"]["beef"]],
            ["ALH", "COF", "SFR", "PRK"],
        )
