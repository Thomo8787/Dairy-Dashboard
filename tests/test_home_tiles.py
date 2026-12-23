"""Home reads cows in milk, Fertility, Health, and Issues from the herd-import save."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="home-tiles-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.database import AppSetting, get_session, init_db  # noqa: E402
from services.home_tiles import (  # noqa: E402
    _HERD_ISSUES_VERSION,
    refresh_home_tiles,
    stored_cows_in_milk,
    stored_herd_issues,
    stored_herd_summary,
    stored_production_summary,
)

_COWS = {"as_of": "2026-12-04", "farms": [{"farm": "ALH", "today": 420, "d30": 410}]}
_HERD = {
    "gut_upset_codes": "cof-gutups",
    "farms": [
        {
            "farm": "ALH",
            "retained_placenta_12_month": 0, "discharge_12_month": 0,
            "pregnancy_rate": 32,
            "pregnancy_rate_12_month": 31,
            "pregnancy_rate_12_month_title": "12-month pregnancy rate",
            "conception_rate": 41,
            "mortality": 2,
            "mastitis": 3,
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
        "sensehub": None,
    },
    "calves": {
        "scours": 4,
        "pneumonia": 2,
        "growth": 0.9,
        "unweighed": 0,
        "colostrum_quality": None,
        "colostrum_quality_avg_30": None,
    },
    "beef_calves": [
        {
            "farm": "ALH",
            "scours": 1,
            "pneumonia": 0,
            "ave_days_on_farm": 60,
            "ave_days_on_farm_prior": 70,
            "colostrum_quality": None,
            "colostrum_quality_avg_30": None,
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
            "colostrum_yield": None,
            "colostrum_score": None,
            "birth_weight": None,
            "calving_ease": None,
            "total_protein": None,
            "technicians": [],
            "technician_traits": [
                {"metric": "tech_total_protein", "label": "Total Protein", "rows": []}
            ],
        },
        "beef": [
            {"farm": "ALH", "calving_ease": None, "days_in_close_up_heifers": None, "days_in_close_up_cows": None, "total_protein": None, "technicians": [], "technician_traits": [{"metric": "tech_total_protein", "label": "Total Protein", "rows": []}]},
            {"farm": "COF", "calving_ease": None, "days_in_close_up_heifers": None, "days_in_close_up_cows": None, "total_protein": None, "technicians": [], "technician_traits": [{"metric": "tech_total_protein", "label": "Total Protein", "rows": []}]},
            {"farm": "SFR", "calving_ease": None, "days_in_close_up_heifers": None, "days_in_close_up_cows": None, "total_protein": None, "technicians": [], "technician_traits": [{"metric": "tech_total_protein", "label": "Total Protein", "rows": []}]},
            {"farm": "PRK", "calving_ease": None, "days_in_close_up_heifers": None, "days_in_close_up_cows": None, "total_protein": None, "technicians": [], "technician_traits": [{"metric": "tech_total_protein", "label": "Total Protein", "rows": []}]},
        ],
    },
    "dnb_heifers": [{"farm": "ALH", "dnb": 2, "animals": 10}],
}
_ISSUES = [
    {
        "farm": "ALH",
        "metric": "farm_conception",
        "label": "Conception rate",
        "value": 28,
    }
]
_SEMEN = {"count": 12, "status": "unknown"}
_MILK = {
    "farms": [],
    "issues": [],
    "collection_issues": "missing-weighbridge",
    "ecm_chart": {"dates": [], "series": {}},
}


class StoredHerdTilesTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(AppSetting).filter(AppSetting.key.like("home.tiles.%")).delete(synchronize_session=False)

    def test_concurrent_first_loads_share_one_compute(self):
        import threading
        import time

        state = {"inside": 0, "overlap": 0}

        def slow(_db):
            state["inside"] += 1
            if state["inside"] > 1:
                state["overlap"] += 1
            time.sleep(0.2)
            state["inside"] -= 1
            return json.loads(json.dumps(_HERD))

        mocks = self._mocks()
        mocks["build_home_herd_summary"] = Mock(side_effect=slow)
        errors = []

        def work():
            try:
                with get_session() as db:
                    stored_herd_summary(db)
            except Exception as exc:  # noqa: BLE001 - the assertion reports it
                errors.append(exc)

        with self._patched(mocks):
            threads = [threading.Thread(target=work) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(state["overlap"], 0)
        self.assertEqual(mocks["build_home_herd_summary"].call_count, 1)

    def test_a_missing_herd_summary_is_computed_once_and_then_read(self):
        mocks = self._mocks()
        with self._patched(mocks):
            with get_session() as db:
                self.assertEqual(stored_cows_in_milk(db), {"farms": []})
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
                self.assertEqual(stored_herd_issues(db), [])
        self.assertEqual(mocks["build_home_herd_summary"].call_count, 1)
        self.assertEqual(mocks["get_home_cows_in_milk"].call_count, 0)
        self.assertEqual(mocks["conception_issues"].call_count, 0)
        self.assertEqual(mocks["get_production_summary"].call_count, 0)
        self.assertEqual(first["farms"][0]["pregnancy_rate"], 32)
        self.assertEqual(second["farms"][0]["pregnancy_rate"], 32)
        self.assertEqual(second["farms"][0]["conception_rate"], 41)

    def test_herd_update_saves_cows_fertility_health_and_issues(self):
        with self._patched(self._mocks()):
            with get_session() as db:
                refresh_home_tiles(db, parts="herd")
        mocks = self._mocks()
        with self._patched(mocks):
            with get_session() as db:
                cows = stored_cows_in_milk(db)
                herd = stored_herd_summary(db)
                issues = stored_herd_issues(db)
        for mock in mocks.values():
            self.assertEqual(mock.call_count, 0)
        self.assertEqual(cows["farms"], _COWS["farms"])
        self.assertEqual(herd["farms"][0]["pregnancy_rate"], 32)
        self.assertEqual(herd["farms"][0]["conception_rate"], 41)
        self.assertEqual(herd["farms"][0]["mortality"], 2)
        self.assertEqual(herd["farms"][0]["mastitis"], 3)
        self.assertEqual(herd["youngstock"]["mortality"], 1)
        self.assertEqual(herd["calves"]["scours"], 4)
        self.assertEqual(herd["calves"]["pneumonia"], 2)
        self.assertEqual(issues, _ISSUES)
        self.assertNotIn("saved_at", cows)
        self.assertNotIn("saved_at", herd)

    def test_milk_save_leaves_the_herd_snapshots_alone(self):
        with self._patched(self._mocks()):
            with get_session() as db:
                refresh_home_tiles(db, parts="herd")
        mocks = self._mocks()
        mocks["conception_issues"].return_value = [
            {"farm": "ALH", "metric": "farm_conception", "value": 1}
        ]
        mocks["get_home_cows_in_milk"].return_value = {
            "farms": [{"farm": "ALH", "today": 1, "d30": 1}]
        }
        with self._patched(mocks):
            with get_session() as db:
                refresh_home_tiles(db, parts="milk")
                self.assertEqual(stored_cows_in_milk(db)["farms"], _COWS["farms"])
                self.assertEqual(stored_herd_issues(db), _ISSUES)
                self.assertEqual(stored_herd_summary(db)["farms"][0]["mortality"], 2)
        self.assertEqual(mocks["get_home_cows_in_milk"].call_count, 0)
        self.assertEqual(mocks["build_home_herd_summary"].call_count, 0)
        self.assertEqual(mocks["conception_issues"].call_count, 0)
        self.assertEqual(mocks["get_production_summary"].call_count, 1)

    def test_production_snapshot_without_ave_days_is_rebuilt_once(self):
        from datetime import datetime, timezone

        old = {
            "farms": [
                {
                    "farm": "ALH",
                    "d7": {"milk_per_day": 1000},
                    "d30": {"milk_per_day": 900},
                }
            ],
            "issues": [],
            "collection_issues": "missing-weighbridge",
        }
        rebuilt = {
            "farms": [
                {
                    "farm": "ALH",
                    "d7": {"milk_per_day": 1000, "ave_days_in_milk": 180, "ecm_per_cow": 32.1},
                    "d30": {"milk_per_day": 900, "ave_days_in_milk": 175, "ecm_per_cow": 31.4},
                }
            ],
            "issues": [],
            "collection_issues": "missing-weighbridge",
            "ecm_chart": {"dates": [], "series": {}},
        }
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.production",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        mocks = self._mocks()
        mocks["get_production_summary"].return_value = rebuilt
        with self._patched(mocks):
            with get_session() as db:
                first = stored_production_summary(db)
                second = stored_production_summary(db)
        self.assertEqual(mocks["get_production_summary"].call_count, 1)
        self.assertEqual(first["farms"][0]["d7"]["ave_days_in_milk"], 180)
        self.assertEqual(second["farms"][0]["d30"]["ave_days_in_milk"], 175)
        self.assertNotIn("saved_at", first)

    def test_saved_sire_issue_is_shown_once_across_farms(self):
        payload = {
            "issues_version": _HERD_ISSUES_VERSION,
            "issues": [
                {
                    "farm": "ALH",
                    "metric": "sire_conception",
                    "label": "VOGUE",
                    "value": 34,
                    "baseline": 439,
                },
                {"farm": "Sire", "metric": "sire_conception", "label": "VOGUE", "value": 1},
                {"farm": "ALH", "metric": "farm_conception", "label": "Conception rate", "value": 28},
                {"farm": "BNK", "metric": "technician_conception", "label": "Ann", "value": 30},
                {
                    "farm": "Farms",
                    "metric": "21_day_rates",
                    "label": "21-day rates",
                    "lines": [{"farm": "ALH"}],
                },
            ]
        }
        with get_session() as db:
            db.add(AppSetting(key="home.tiles.herd_issues", value=json.dumps(payload)))
            db.flush()
            issues = stored_herd_issues(db)
        self.assertEqual(
            [(row["farm"], row["metric"], row["label"]) for row in issues],
            [
                ("Sire", "sire_conception", "VOGUE"),
                ("ALH", "farm_conception", "Conception rate"),
                ("BNK", "technician_conception", "Ann"),
                ("Farms", "21_day_rates", "21-day rates"),
            ],
        )
        self.assertEqual(issues[0]["baseline"], 439)
        self.assertEqual(issues[3]["lines"], [{"farm": "ALH"}])

    def test_a_snapshot_from_before_calves_is_rebuilt_once(self):
        from datetime import datetime, timezone

        old = {"farms": [{"farm": "ALH", "mastitis": 9, "retained_placenta_12_month": 0, "discharge_12_month": 0}], "youngstock": {"ys_0_2": 3}}
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        rebuilt = {
            "farms": [{"farm": "ALH", "mastitis": 1, "retained_placenta_12_month": 0, "discharge_12_month": 0}],
            "youngstock": {
                "mortality": 2,
                "certs": 0,
                "scours": 1,
                "pneumonia": 1,
                "da": 0,
                "dlwg_6": 0.8,
                "dlwg_11": 0.7,
                "under_390": 1,
                "embryo_conception_rate": 48,
                "calved_in": 80,
                "calved_in_24_36": 75,
                "sensehub": None,
            },
            "calves": {"scours": 5, "pneumonia": 1, "growth": 0.9, "unweighed": 0},
            "beef_calves": [],
            "dnb_heifers": [],
        }
        mocks = self._mocks()
        mocks["build_home_herd_summary"].return_value = rebuilt
        with self._patched(mocks):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        self.assertEqual(mocks["build_home_herd_summary"].call_count, 1)
        self.assertEqual(first["calves"]["scours"], 5)
        self.assertEqual(first["youngstock"]["mortality"], 2)
        self.assertEqual(first["farms"][0]["mastitis"], 1)
        self.assertEqual(second["calves"]["pneumonia"], 1)
        self.assertNotIn("ys_0_2", second["youngstock"])
        self.assertNotIn("ys_3_6", second["youngstock"])

    def test_a_split_youngstock_snapshot_is_rebuilt_once(self):
        from datetime import datetime, timezone

        old = {
            "farms": [{"farm": "ALH", "mastitis": 4, "retained_placenta_12_month": 0, "discharge_12_month": 0}],
            "youngstock": {"ys_3_6": 1, "ys_certs": 2, "conception_rate": 40},
            "calves": {"mortality": 1},
        }
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        rebuilt = {
            "farms": [{"farm": "ALH", "mastitis": 4, "retained_placenta_12_month": 0, "discharge_12_month": 0}],
            "youngstock": {
                "mortality": 3,
                "certs": 2,
                "scours": 0,
                "pneumonia": 0,
                "da": 0,
                "conception_rate": 40,
                "embryo_conception_rate": 48,
                "dlwg_6": 0.8,
                "dlwg_11": 0.7,
                "under_390": 1,
                "calved_in": 80,
                "calved_in_24_36": 75,
                "sensehub": None,
            },
            "calves": {"mortality": 1, "growth": 0.9, "unweighed": 0},
            "beef_calves": [],
            "dnb_heifers": [],
        }
        mocks = self._mocks()
        mocks["build_home_herd_summary"].return_value = rebuilt
        with self._patched(mocks):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        self.assertEqual(mocks["build_home_herd_summary"].call_count, 1)
        self.assertEqual(first["youngstock"]["mortality"], 3)
        self.assertNotIn("ys_3_6", second["youngstock"])
        self.assertEqual(second["youngstock"]["certs"], 2)

    def test_a_snapshot_without_weight_tiles_is_rebuilt_once(self):
        from datetime import datetime, timezone

        old = {
            "farms": [{"farm": "ALH", "mastitis": 1, "retained_placenta_12_month": 0, "discharge_12_month": 0}],
            "youngstock": {"mortality": 1, "certs": 0, "scours": 0, "pneumonia": 0, "da": 0},
            "calves": {"scours": 1, "pneumonia": 0},
            "beef_calves": [],
        }
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        rebuilt = {
            "farms": [{"farm": "ALH", "mastitis": 1, "retained_placenta_12_month": 0, "discharge_12_month": 0}],
            "youngstock": {
                "mortality": 1,
                "certs": 0,
                "scours": 0,
                "pneumonia": 0,
                "da": 0,
                "dlwg_6": 0.8,
                "dlwg_11": 0.7,
                "under_390": 1,
                "embryo_conception_rate": 48,
                "calved_in": 80,
                "calved_in_24_36": 75,
                "sensehub": None,
            },
            "calves": {"scours": 1, "pneumonia": 0, "growth": 0.9, "unweighed": 2},
            "beef_calves": [],
            "dnb_heifers": [],
        }
        mocks = self._mocks()
        mocks["build_home_herd_summary"].return_value = rebuilt
        with self._patched(mocks):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        self.assertEqual(mocks["build_home_herd_summary"].call_count, 1)
        self.assertEqual(first["calves"]["growth"], 0.9)
        self.assertEqual(first["calves"]["unweighed"], 2)
        self.assertEqual(second["youngstock"]["dlwg_6"], 0.8)
        self.assertEqual(second["youngstock"]["under_390"], 1)

    def test_a_saved_summary_does_not_recalculate_on_the_next_view(self):
        from datetime import datetime, timezone

        saved = {
            "gut_upset_codes": "cof-gutups",
            "farms": [
                {
                    "farm": "ALH",
                    "retained_placenta_12_month": 0, "discharge_12_month": 0,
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
                    "cows": 400,
                    "mastitis_per_100": 18.2,
                    "mortality_pct": 0.5,
                }
            ],
            "youngstock": {
                **_HERD["youngstock"],
                "animals": 30,
                "sensehub": 11,
            },
            "calves": {**_HERD["calves"], "animals": 12, "sensehub": 11},
            "beef_calves": _HERD["beef_calves"],
            "dnb_heifers": _HERD["dnb_heifers"],
        }
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(saved),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        with (
            patch("services.home_tiles.build_home_herd_summary") as rebuild,
            patch("services.home_tiles.attach_health_tile_percents") as percents,
            patch("services.home_tiles.apply_sensehub_calf_tile") as sensehub,
        ):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        rebuild.assert_not_called()
        percents.assert_not_called()
        sensehub.assert_not_called()
        self.assertEqual(first["farms"][0]["heat_detection"], 69.33)
        self.assertEqual(first["farms"][0]["pregnancy_rate"], 32)
        self.assertEqual(first["farms"][0]["mastitis_per_100"], 18.2)
        self.assertEqual(first["calves"]["sensehub"], 11)
        self.assertEqual(second["farms"][0]["conception_rate"], 41)
        self.assertEqual(second["youngstock"]["sensehub"], 11)

    def test_a_snapshot_without_beef_ave_days_on_farm_is_filled_once(self):
        from datetime import datetime, timezone

        saved = json.loads(json.dumps(_HERD))
        saved["farms"][0].update({"tai_services": 0, "cows": 400, "mastitis_per_100": 1.0})
        saved["calves"]["animals"] = 12
        saved["youngstock"]["dnb_pct"] = 1.0
        for row in saved["beef_calves"]:
            row.pop("ave_days_on_farm")
            row.pop("ave_days_on_farm_prior")
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(saved),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        figures = {
            "ave_days_on_farm": 55,
            "ave_days_on_farm_prior": 61,
            "ave_days_on_farm_title": "last 30",
            "ave_days_on_farm_prior_title": "31 to 120",
        }
        with (
            patch("services.home_tiles.build_home_herd_summary") as rebuild,
            patch(
                "services.beef_days_on_farm.beef_days_on_farm",
                return_value={"ALH": figures},
            ) as compute,
        ):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        rebuild.assert_not_called()
        self.assertEqual(compute.call_count, 1)
        for summary in (first, second):
            beef = summary["beef_calves"][0]
            self.assertEqual(beef["ave_days_on_farm"], 55)
            self.assertEqual(beef["ave_days_on_farm_prior"], 61)
            self.assertEqual(beef["scours"], 1)

    def test_old_heat_detection_is_rebuilt_once_with_the_shared_windows(self):
        from datetime import datetime, timezone

        old = {
            "gut_upset_codes": "cof-gutups",
            "farms": [
                {
                    "farm": "ALH",
                    "retained_placenta_12_month": 0, "discharge_12_month": 0,
                    "pregnancy_rate": 21,
                    "heat_detection": 67,
                    "heat_detection_title": "Heat detection rate for the window ending 01 Dec 2026",
                    "conception_rate": 40,
                    "mortality": 1,
                    "mastitis": 2,
                }
            ],
            "youngstock": _HERD["youngstock"],
            "calves": _HERD["calves"],
            "beef_calves": [],
            "dnb_heifers": [],
        }
        tile = {
            "pregnancy_rate": 28.5,
            "pregnancy_baseline": 30,
            "pregnancy_title": "Average of the last 3 complete 21-day pregnancy rates",
            "pregnancy_baseline_title": "Average of the last 6 months",
            "pregnancy_12_month": 31,
            "pregnancy_12_month_title": "12-month pregnancy rate",
            "heat_detection": 69.333,
            "heat_baseline": 64,
            "heat_title": "Average of the last 3 complete 21-day heat detection rates",
            "heat_baseline_title": (
                "Average of the complete 21-day heat detection rates ending in the last 6 months"
            ),
        }
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        with (
            patch("services.home_tiles.build_home_herd_summary") as rebuild,
            patch(
                "services.preg_rate_report.preg_rate_tile_sources",
                return_value={"ALH": tile},
            ) as rates,
        ):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        rebuild.assert_not_called()
        self.assertEqual(rates.call_count, 1)
        self.assertEqual(first["farms"][0]["heat_detection"], 69.33)
        self.assertEqual(first["farms"][0]["pregnancy_rate"], 28.5)
        self.assertEqual(first["farms"][0]["pregnancy_rate_12_month"], 31)
        self.assertEqual(first["farms"][0]["pregnancy_rate_12_month_title"], "12-month pregnancy rate")
        self.assertEqual(first["farms"][0]["conception_rate"], 40)
        self.assertIn("complete 21-day heat detection", first["farms"][0]["heat_detection_title"])
        self.assertEqual(second["farms"][0]["heat_detection"], 69.33)

    def test_a_saved_preg_rate_without_the_12_month_figure_is_refreshed_once(self):
        from datetime import datetime, timezone

        old = {
            "gut_upset_codes": "cof-gutups",
            "farms": [
                {
                    "farm": "ALH",
                    "retained_placenta_12_month": 0, "discharge_12_month": 0,
                    "pregnancy_rate": 21,
                    "heat_detection": 67,
                    "heat_detection_title": (
                        "Average of the last 3 complete 21-day heat detection rates"
                    ),
                    "conception_rate": 40,
                    "mortality": 1,
                    "mastitis": 2,
                }
            ],
            "youngstock": _HERD["youngstock"],
            "calves": _HERD["calves"],
            "beef_calves": [],
            "dnb_heifers": [],
        }
        tile = {
            "pregnancy_rate": 21,
            "pregnancy_baseline": 30,
            "pregnancy_title": "Recent pregnancy rate (big number)",
            "pregnancy_baseline_title": "6-month pregnancy rate",
            "pregnancy_12_month": 29,
            "pregnancy_12_month_title": "12-month pregnancy rate",
            "heat_detection": 67,
            "heat_baseline": 64,
            "heat_title": "Average of the last 3 complete 21-day heat detection rates",
            "heat_baseline_title": "6 months",
        }
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        with (
            patch("services.home_tiles.build_home_herd_summary") as rebuild,
            patch(
                "services.preg_rate_report.preg_rate_tile_sources",
                return_value={"ALH": tile},
            ) as rates,
        ):
            with get_session() as db:
                first = stored_herd_summary(db)
                second = stored_herd_summary(db)
        rebuild.assert_not_called()
        self.assertEqual(rates.call_count, 1)
        self.assertEqual(first["farms"][0]["pregnancy_rate_12_month"], 29)
        self.assertEqual(second["farms"][0]["pregnancy_rate_12_month_title"], "12-month pregnancy rate")

    def test_an_issues_snapshot_without_mastitis_is_rebuilt_once(self):
        from datetime import datetime, timezone

        old = {
            "issues": [
                {"farm": "Youngstock", "metric": "ys_scours", "label": "Scours", "value": 1}
            ]
        }
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_issues",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        mocks = self._mocks()
        mocks["health_issues"] = Mock(
            return_value=[{"farm": "ALH", "metric": "mastitis", "label": "Mastitis", "value": 4}]
        )
        with self._patched(mocks):
            with get_session() as db:
                first = stored_herd_issues(db)
                second = stored_herd_issues(db)
        self.assertEqual(mocks["conception_issues"].call_count, 1)
        self.assertEqual(mocks["health_issues"].call_count, 1)
        self.assertEqual(
            [(row["farm"], row["metric"]) for row in first],
            [("ALH", "farm_conception"), ("ALH", "mastitis")],
        )
        self.assertEqual(second, first)

    def test_an_issues_snapshot_from_the_previous_note_version_is_rebuilt_once(self):
        from datetime import datetime, timezone

        old = {
            "issues_version": "health-notes",
            "issues": [
                {
                    "farm": "COF",
                    "metric": "mastitis",
                    "label": "Mastitis",
                    "value": 29,
                    "comment": "20 Uddermint and 9 Abx.",
                }
            ],
        }
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_issues",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        mocks = self._mocks()
        mocks["health_issues"] = Mock(
            return_value=[
                {
                    "farm": "COF",
                    "metric": "mastitis",
                    "label": "Mastitis",
                    "value": 29,
                    "comment": "20 were treated with Uddermint and 9 with Antibiotics.",
                }
            ]
        )
        with self._patched(mocks):
            with get_session() as db:
                first = stored_herd_issues(db)
                second = stored_herd_issues(db)
        self.assertEqual(mocks["health_issues"].call_count, 1)
        self.assertEqual(
            first[1]["comment"],
            "20 were treated with Uddermint and 9 with Antibiotics.",
        )
        self.assertEqual(second, first)

    def _mocks(self):
        return {
            "get_home_cows_in_milk": Mock(return_value=_COWS),
            "build_dairy_semen_30d": Mock(return_value=_SEMEN),
            "build_home_herd_summary": Mock(return_value=_HERD),
            "conception_issues": Mock(return_value=list(_ISSUES)),
            "get_production_summary": Mock(return_value=_MILK),
        }

    def _patched(self, mocks):
        return patch.multiple("services.home_tiles", **mocks)


if __name__ == "__main__":
    unittest.main()
