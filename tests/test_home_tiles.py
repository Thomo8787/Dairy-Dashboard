"""Home reads cows in milk, Fertility, Health, and Issues from the herd-import save."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import Mock, patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="home-tiles-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.database import AppSetting, get_session, init_db  # noqa: E402
from services.home_tiles import (  # noqa: E402
    refresh_home_tiles,
    stored_cows_in_milk,
    stored_herd_issues,
    stored_herd_summary,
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
    "youngstock": {"conception_rate": 55, "ys_0_2": 1},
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
                self.assertEqual(stored_herd_summary(db), {"farms": [], "youngstock": {}})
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
        self.assertEqual(herd["youngstock"]["ys_0_2"], 1)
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
