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
    "farms": [
        {
            "farm": "ALH",
            "pregnancy_rate": 32,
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
    "calves": {"scours": 4, "pneumonia": 2, "growth": 0.9, "unweighed": 0},
    "beef_calves": [{"farm": "ALH", "scours": 1, "pneumonia": 0}],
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
_MILK = {"farms": [], "issues": [], "collection_issues": "missing-weighbridge"}


class StoredHerdTilesTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(AppSetting).filter(AppSetting.key.like("home.tiles.%")).delete(synchronize_session=False)

    def test_opening_home_does_not_rebuild_when_nothing_is_saved(self):
        mocks = self._mocks()
        with self._patched(mocks):
            with get_session() as db:
                self.assertEqual(stored_cows_in_milk(db), {"farms": []})
                self.assertEqual(
                    stored_herd_summary(db),
                    {
                        "farms": [],
                        "youngstock": {},
                        "calves": {},
                        "beef_calves": [],
                        "dnb_heifers": [],
                    },
                )
                self.assertEqual(stored_herd_issues(db), [])
        for mock in mocks.values():
            self.assertEqual(mock.call_count, 0)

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
                    "d7": {"milk_per_day": 1000, "ave_days_in_milk": 180},
                    "d30": {"milk_per_day": 900, "ave_days_in_milk": 175},
                }
            ],
            "issues": [],
            "collection_issues": "missing-weighbridge",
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

        old = {"farms": [{"farm": "ALH", "mastitis": 9}], "youngstock": {"ys_0_2": 3}}
        with get_session() as db:
            db.add(
                AppSetting(
                    key="home.tiles.herd_summary",
                    value=json.dumps(old),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        rebuilt = {
            "farms": [{"farm": "ALH", "mastitis": 1}],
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
            "farms": [{"farm": "ALH", "mastitis": 4}],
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
            "farms": [{"farm": "ALH", "mastitis": 4}],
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
            "farms": [{"farm": "ALH", "mastitis": 1}],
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
            "farms": [{"farm": "ALH", "mastitis": 1}],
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
