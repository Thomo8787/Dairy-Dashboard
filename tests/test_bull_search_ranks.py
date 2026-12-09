"""Bull search ranks £PLI and Custom Index with the same order and ties."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

_fd, _DB_PATH = tempfile.mkstemp(prefix="bull-ranks-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.ahdb_bulls import _recalculate_ranks, list_bulls  # noqa: E402
from services.bull_upload import BULL_UPLOAD_KEY  # noqa: E402
from services.database import AhdbBull, AppSetting, get_session, init_db  # noqa: E402

_TEMPLATE = (
    Path(__file__).resolve().parents[1] / "templates" / "genetics" / "bull_search.html"
)


def _bull(hbn: str, name: str, pli: float | None) -> AhdbBull:
    return AhdbBull(
        list_type="genomic",
        hbn=hbn,
        bull_name=name,
        pli=pli,
    )


class BullSearchRankTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_session() as session:
            session.query(AhdbBull).delete()
            session.query(AppSetting).filter(AppSetting.key == BULL_UPLOAD_KEY).delete()

    def _store(self, bulls: list[AhdbBull], indexes: dict[str, float] | None) -> dict[str, dict]:
        _recalculate_ranks(bulls)
        with get_session() as session:
            session.add_all(bulls)
            if indexes is not None:
                session.add(
                    AppSetting(
                        key=BULL_UPLOAD_KEY,
                        value=json.dumps(
                            {
                                "filename": "bulls.xlsx",
                                "uploaded_at": "2026-12-09T12:00:00+00:00",
                                "indexes": indexes,
                                "extras": {},
                            }
                        ),
                    )
                )
        with get_session() as session:
            rows = list_bulls(session)["rows"]
        return {row["hbn"]: row for row in rows}

    def test_custom_index_rank_matches_pli_rank_rules(self):
        bulls = [
            _bull("20", "Mango", 10),
            _bull("100", "Mango", 10),
            _bull("300", "apple", 10),
            _bull("400", "Apple", 10),
            _bull("600", "Berry", 0),
            _bull("700", "Citrus", -5),
            _bull("500", "Yak", None),
            _bull("800", "Zebra", None),
        ]
        indexes = {
            "20": 10,
            "100": 10,
            "300": 10,
            "400": 10,
            "600": 0,
            "700": -5,
        }
        by_hbn = self._store(bulls, indexes)
        for hbn, row in by_hbn.items():
            self.assertEqual(row["ci_rank"], row["rank"], hbn)
        self.assertEqual(
            [row["hbn"] for row in sorted(by_hbn.values(), key=lambda row: row["ci_rank"])],
            ["400", "100", "20", "300", "600", "700", "500", "800"],
        )

    def test_missing_custom_index_still_gets_a_rank(self):
        by_hbn = self._store(
            [_bull("1", "Zebra", 999), _bull("2", "Apple", 1)],
            {},
        )
        self.assertEqual(by_hbn["1"]["rank"], 1)
        self.assertEqual(by_hbn["2"]["rank"], 2)
        self.assertIsNone(by_hbn["1"]["custom_index"])
        self.assertIsNone(by_hbn["2"]["custom_index"])
        self.assertEqual(by_hbn["2"]["ci_rank"], 1)
        self.assertEqual(by_hbn["1"]["ci_rank"], 2)

    def test_custom_index_rank_ignores_pli(self):
        by_hbn = self._store(
            [_bull("1", "High PLI", 500), _bull("2", "High CI", 5)],
            {"1": 5, "2": 500},
        )
        self.assertEqual(by_hbn["1"]["rank"], 1)
        self.assertEqual(by_hbn["2"]["rank"], 2)
        self.assertEqual(by_hbn["2"]["ci_rank"], 1)
        self.assertEqual(by_hbn["1"]["ci_rank"], 2)

    def test_column_labels(self):
        text = _TEMPLATE.read_text(encoding="utf-8")
        self.assertIn('{ key: "rank", label: "PLI Rank", type: "num", digits: 0 }', text)
        self.assertIn('{ key: "ci_rank", label: "CI Rank", type: "num", digits: 0 }', text)
        self.assertNotIn('label: "Rank"', text)
        self.assertIn(
            '"supplier_gb", "rank", "pli", "ci_rank", "custom_index"',
            text,
        )


if __name__ == "__main__":
    unittest.main()
