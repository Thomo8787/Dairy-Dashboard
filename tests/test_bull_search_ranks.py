"""Bull search ranks £PLI and Custom Index with the same order and ties."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path

_fd, _DB_PATH = tempfile.mkstemp(prefix="bull-ranks-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.ahdb_bulls import (  # noqa: E402
    AhdbReport,
    _recalculate_ranks,
    import_reports,
    list_bulls,
)
from services.bull_upload import BULL_UPLOAD_KEY, import_bull_workbook  # noqa: E402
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

    def _insert(self, bulls: list[AhdbBull]) -> dict[str, dict]:
        with get_session() as session:
            session.add_all(bulls)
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

    def test_pli_rank_uses_the_full_list_not_the_stored_rank(self):
        """Stored rank is the AHDB subset or the upload file. The column is neither."""
        by_hbn = self._insert(
            [
                AhdbBull(
                    list_type="genomic",
                    hbn="1",
                    bull_name="AURORA GS WOODFORD",
                    pli=955,
                    rank=1,
                ),
                AhdbBull(
                    list_type="genomic",
                    hbn="30",
                    bull_name="DENOVO 169 ALFRED-ET",
                    pli=877,
                    rank=30,
                ),
                AhdbBull(
                    list_type="genomic",
                    hbn="100",
                    bull_name="Mango",
                    pli=874,
                    rank=5,
                ),
                AhdbBull(
                    list_type="genomic",
                    hbn="20",
                    bull_name="Mango",
                    pli=874,
                    rank=1,
                ),
                AhdbBull(
                    list_type="genomic",
                    hbn="10",
                    bull_name="GENOSOURCE LINGO",
                    pli=874,
                    rank=10,
                ),
                AhdbBull(
                    list_type="genomic",
                    hbn="208",
                    bull_name="WINSTAR HADDOCK-ET",
                    pli=864,
                    rank=208,
                ),
                AhdbBull(
                    list_type="proven",
                    hbn="4",
                    bull_name="BOMAZ DIADEM-ET",
                    pli=857,
                    rank=4,
                ),
                AhdbBull(
                    list_type="genomic",
                    hbn="9",
                    bull_name="NO PLI",
                    pli=None,
                    rank=1,
                ),
            ]
        )
        self.assertEqual(
            [row["hbn"] for row in sorted(by_hbn.values(), key=lambda row: row["rank"])],
            ["1", "30", "10", "100", "20", "208", "4", "9"],
        )
        self.assertEqual(by_hbn["9"]["rank"], 8)
        self.assertIsNone(by_hbn["9"]["pli"])

    def test_uploaded_workbook_rank_is_not_pli_rank(self):
        fetched_at = dt.datetime(2026, 12, 9, 12, 0, tzinfo=dt.timezone.utc)
        with get_session() as session:
            import_reports(
                session,
                [
                    AhdbReport(
                        key="genomic",
                        table="genomic",
                        label="genomic",
                        rows=[
                            {
                                "bull_hbn_emn": "1",
                                "bull_name": "AURORA GS WOODFORD",
                                "pli": 955,
                                "rank": 50,
                            },
                            {
                                "bull_hbn_emn": "3",
                                "bull_name": "GENOSOURCE LINGO",
                                "pli": 874,
                                "rank": 80,
                            },
                        ],
                        columns=[],
                        fetched_at=fetched_at,
                    ),
                    AhdbReport(
                        key="proven",
                        table="proven",
                        label="proven",
                        rows=[],
                        columns=[],
                        fetched_at=fetched_at,
                    ),
                ],
            )
        workbook = (
            "HBN,Name,CI,PLI,Rank\n"
            "2,DENOVO 169 ALFRED-ET,1,877,30\n"
        ).encode("utf-8")
        with get_session() as session:
            import_bull_workbook(session, workbook, "bulls.csv")
        with get_session() as session:
            by_hbn = {row["hbn"]: row for row in list_bulls(session)["rows"]}
        self.assertEqual(by_hbn["1"]["rank"], 1)
        self.assertEqual(by_hbn["2"]["rank"], 2)
        self.assertEqual(by_hbn["3"]["rank"], 3)
        self.assertEqual(by_hbn["2"]["pli"], 877)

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
