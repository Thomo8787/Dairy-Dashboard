"""BactoScan above 50 counts as 50 in calculations. The day's own score stays real.

SCC is left alone.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

from services.bactoscan import cap_bactoscan
from services.nml_payments import _plain_mean
from services.nml_results import _build_trend, _weighted_avg
from services.production_issues import _bactoscan_red, build_production_issues
from services.production_summary import _build_quality_chart, _bundle_for_days

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_WINDOW_END = dt.date(2026, 12, 7)


def _point(day: int, bactoscan: float, scc: float = 100, *, month: int = 12) -> dict:
    return {
        "date": f"2026-{month:02d}-{day:02d}",
        "bactoscan": bactoscan,
        "scc": scc,
        "butterfat_pct": 4.2,
    }


def _load(bactoscan: float, scc: float, litres: float = 1000) -> dict:
    return {
        "farm": "ALH",
        "sample_date": "2026-12-01",
        "bactoscan": bactoscan,
        "scc": scc,
        "litres_weighbridge": litres,
    }


class CapTests(unittest.TestCase):
    def test_scores_above_50_count_as_50_and_50_is_unchanged(self) -> None:
        self.assertEqual(cap_bactoscan(80), 50)
        self.assertEqual(cap_bactoscan(50), 50)
        self.assertEqual(cap_bactoscan(49), 49)
        self.assertEqual(cap_bactoscan(30), 30)


class AverageTests(unittest.TestCase):
    def test_daily_score_stays_real_and_windows_count_80_as_50(self) -> None:
        trend = _build_trend(
            [
                _load(20, 100),
                _load(140, 300),
                {
                    "farm": "ALH",
                    "sample_date": "2026-12-02",
                    "bactoscan": 20,
                    "scc": 100,
                    "litres_weighbridge": 1000,
                },
                {
                    "farm": "ALH",
                    "sample_date": "2026-11-20",
                    "bactoscan": 40,
                    "scc": 100,
                    "litres_weighbridge": 1000,
                },
            ]
        )
        points = trend["ALH"]
        by_date = {point["date"]: point for point in points}
        # Two equal loads of 20 and 140 are a day of 80, not a day of 50.
        self.assertEqual(by_date["2026-12-01"]["bactoscan"], 80)
        self.assertEqual(by_date["2026-12-01"]["scc"], 200)

        week = _bundle_for_days(points, 7, window_end=dt.date(2026, 12, 2))
        month = _bundle_for_days(points, 30, window_end=dt.date(2026, 12, 2))
        # Headline days are 80 and 20. 80 counts as 50, so the mean is 35.
        self.assertEqual(week["bactoscan"], 35)
        self.assertEqual(week["windows"]["bactoscan"]["from"], "2026-11-30")
        self.assertEqual(week["windows"]["bactoscan"]["to"], "2026-12-02")
        self.assertEqual(week["scc"], 150)
        # 30-day also includes 20 Nov at 40: (40 + 50 + 20) / 3.
        self.assertEqual(month["bactoscan"], 37)
        self.assertEqual(month["scc"], 133)
        chart = _build_quality_chart(
            {"ALH": points}, window_end=dt.date(2026, 12, 2), key="bactoscan"
        )
        self.assertEqual(chart["series"]["ALH"][-2:], [80, 20])

    def test_headline_uses_the_last_three_days_not_the_week(self) -> None:
        points = [_point(day, 80) for day in range(1, 5)] + [
            _point(day, 20) for day in range(5, 8)
        ]
        week = _bundle_for_days(points, 7, window_end=_WINDOW_END)
        month = _bundle_for_days(points, 30, window_end=_WINDOW_END)
        # Last 3 days are 20, 20, 20. The four earlier 80s stay out of the headline.
        self.assertEqual(week["bactoscan"], 20)
        self.assertEqual(week["windows"]["bactoscan"]["days_with_data"], 3)
        self.assertEqual(week["scc"], 100)
        # 30-day still counts those 80s as 50: (50 * 4 + 20 * 3) / 7.
        self.assertEqual(month["bactoscan"], 37)

    def test_a_day_of_50_matches_a_day_of_80_and_49_does_not(self) -> None:
        def averaged(scores: list[float]) -> int | None:
            start = _WINDOW_END.day - len(scores) + 1
            points = [
                _point(start + offset, score) for offset, score in enumerate(scores)
            ]
            return _bundle_for_days(points, 7, window_end=_WINDOW_END)["bactoscan"]

        self.assertEqual(averaged([21, 50, 21]), 31)
        self.assertEqual(averaged([21, 80, 21]), 31)
        self.assertEqual(averaged([21, 49, 21]), 30)
        self.assertEqual(averaged([20, 80]), 35)
        self.assertEqual(averaged([20, 49]), 34)
        # Uncapped, 21, 80 and 21 would average 41. The cap keeps 80 at 50.
        self.assertNotEqual(averaged([21, 80, 21]), 41)

    def test_collections_and_payment_month_means_cap_bactoscan_only(self) -> None:
        loads = [_load(80, 400), _load(20, 100)]
        self.assertEqual(_weighted_avg(loads, "bactoscan"), 35)
        self.assertEqual(_weighted_avg(loads, "scc"), 250)
        self.assertEqual(_weighted_avg([_load(50, 100), _load(20, 100)], "bactoscan"), 35)
        self.assertEqual(_weighted_avg([_load(49, 100), _load(21, 100)], "bactoscan"), 35)

        high = SimpleNamespace(bactoscan=80, scc=400)
        low = SimpleNamespace(bactoscan=20, scc=100)
        held = SimpleNamespace(bactoscan=50, scc=100)
        under = SimpleNamespace(bactoscan=49, scc=100)
        self.assertEqual(_plain_mean([high, low], "bactoscan"), 35)
        self.assertEqual(_plain_mean([held, low], "bactoscan"), 35)
        self.assertEqual(_plain_mean([under, SimpleNamespace(bactoscan=21, scc=100)], "bactoscan"), 35)
        self.assertEqual(_plain_mean([high, low], "scc"), 250)


class IssueTests(unittest.TestCase):
    def _issues(self, scores: list[float]) -> tuple[dict, list[dict]]:
        points = [_point(day, score) for day, score in enumerate(scores, start=1)]
        bundle = _bundle_for_days(points, 7, window_end=_WINDOW_END)
        issues = build_production_issues(
            farms=[{"farm": "ALH", "d7": bundle, "d30": bundle}],
            trend={"ALH": points},
            loads=[],
            window_end=_WINDOW_END,
        )
        return bundle, [issue for issue in issues if issue["metric"] == "bactoscan"]

    def test_one_day_of_200_does_not_raise_a_bactoscan_issue(self) -> None:
        bundle, issues = self._issues([20, 20, 20, 20, 10, 10, 200])
        # Last 3 days: 10, 10, 200. 200 counts as 50, so the headline is 23.
        # Uncapped it would be 73 and the tile would go red.
        self.assertEqual(bundle["bactoscan"], 23)
        self.assertEqual(bundle["scc"], 100)
        self.assertEqual(issues, [])
        self.assertFalse(_bactoscan_red(bundle["bactoscan"], [20, 20, 20, 20, 10, 10, 200]))

    def test_a_high_run_still_flags_and_the_note_keeps_the_real_day(self) -> None:
        bundle, issues = self._issues([10, 10, 10, 10, 40, 45, 80])
        self.assertEqual(bundle["bactoscan"], 45)
        self.assertEqual(len(issues), 1)
        self.assertIn("80", issues[0]["comment"])
        self.assertNotIn("(50)", issues[0]["comment"])
        self.assertTrue(_bactoscan_red(bundle["bactoscan"], [10, 10, 10, 10, 40, 45, 80]))

    def test_a_capped_average_still_over_30_flags(self) -> None:
        bundle, issues = self._issues([10, 10, 10, 10, 40, 40, 80])
        self.assertEqual(bundle["bactoscan"], 43)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["value"], 43)
        self.assertIn("80", issues[0]["comment"])
        self.assertNotIn("(50)", issues[0]["comment"])


class PageCalculationTests(unittest.TestCase):
    def _node(self, script: str, *args: str) -> object:
        completed = subprocess.run(
            ["node", script, *args],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        return json.loads(completed.stdout)

    def test_home_tile_uses_the_capped_average_and_still_flags_a_high_run(self) -> None:
        status = self._node(
            os.path.join(os.path.dirname(__file__), "home_bactoscan_client.js"),
            os.path.join(_ROOT, "templates", "home.html"),
        )
        self.assertEqual(status["oneBadDay"], "unknown")
        self.assertEqual(status["highRun"], "red")
        self.assertEqual(status["cappedAverageStillHigh"], "red")
        self.assertEqual(status["fifty"], "red")
        self.assertEqual(status["under"], "unknown")

    def test_collections_average_and_rolling_mean_cap_bactoscan_only(self) -> None:
        loads = [
            _load(score, scc)
            for score, scc in ((10, 10), (20, 20), (30, 30), (40, 40), (50, 50), (200, 200))
        ]
        days = [
            {"date": "2026-12-01", "bactoscan": 80, "scc": 400, "litres": 1000},
            {"date": "2026-12-02", "bactoscan": 20, "scc": 100, "litres": 1000},
        ]
        plain, iqr = self._node(
            os.path.join(os.path.dirname(__file__), "collections_bactoscan_client.js"),
            os.path.join(_ROOT, "templates", "milk_quality", "collections.html"),
            _json_path([
                {"rows": [_load(80, 400), _load(20, 100)], "points": days},
                {"rows": loads, "points": days, "options": {"excludeOutliers": True}},
            ]),
        )
        self.assertEqual(plain["avgBactoscan"], 35)
        self.assertEqual(plain["avgScc"], 250)
        self.assertEqual(plain["rolling"], 35)
        self.assertEqual(plain["rollingScc"], 250)
        self.assertEqual(plain["raw"], [80, 20])
        # IQR leaves 200 at 85. BactoScan then counts as 50. SCC stays at 85.
        self.assertAlmostEqual(iqr["avgBactoscan"], 200 / 6)
        self.assertAlmostEqual(iqr["avgScc"], 235 / 6)
        self.assertNotAlmostEqual(iqr["avgScc"], iqr["avgBactoscan"])

    def test_payment_rows_keep_the_real_score_and_the_average_caps_it(self) -> None:
        def row(farm: str, day: int, bactoscan: float, scc: float) -> dict:
            return {
                "farm": farm,
                "sample_date": f"2026-12-{day:02d}",
                "sample_id": str(day),
                "vat_order": "1",
                "butterfat_pct": 4.1,
                "protein_pct": 3.3,
                "scc": scc,
                "bactoscan": bactoscan,
                "urea_pct": 0.025,
                "fpd": 520,
                "antibiotic_pass": True,
            }

        payload = {
            "rows": [
                row("ALH", 1, 80, 400),
                row("ALH", 2, 20, 100),
                row("SFR", 1, 51, 180),
                row("SFR", 2, 21, 180),
                row("COF", 1, 50, 120),
                row("COF", 2, 20, 120),
            ],
            "month_averages": [
                {"farm": "ALH", "month": "2026-12", "scc": 250, "bactoscan": 35},
                {"farm": "SFR", "month": "2026-12", "scc": 180, "bactoscan": 36},
                {"farm": "COF", "month": "2026-12", "scc": 120, "bactoscan": 35},
            ],
        }
        rendered = self._node(
            os.path.join(os.path.dirname(__file__), "payments_bactoscan_client.js"),
            _script_path("templates/milk_quality/payments.html"),
            _json_path(payload),
        )
        tables = {table["title"]: table for table in rendered["tables"]}
        alh = next(table for title, table in tables.items() if title.endswith("ALH"))
        self.assertEqual(alh["body"][0][7], "80")
        self.assertEqual(alh["body"][1][7], "20")
        self.assertEqual(alh["body"][0][6], "400")
        payments = next(cells for cells in alh["foot"] if cells[1] == "Average for the payments")
        month = next(cells for cells in alh["foot"] if cells[1] == "Average for the month")
        self.assertEqual(payments[7], "35")
        self.assertEqual(payments[6], "250")
        self.assertEqual(month[7], "35")

        sfr = next(table for title, table in tables.items() if title.endswith("SFR"))
        self.assertEqual(sfr["body"][0][7], "51")
        sfr_average = next(cells for cells in sfr["foot"] if cells[1] == "Average for the payments")
        self.assertEqual(sfr_average[7], "36")
        cof = next(table for title, table in tables.items() if title.endswith("COF"))
        cof_average = next(cells for cells in cof["foot"] if cells[1] == "Average for the payments")
        self.assertEqual(cof["body"][0][7], "50")
        self.assertEqual(cof_average[7], "35")


def _json_path(payload: object) -> str:
    handle, path = tempfile.mkstemp(prefix="bactoscan-", suffix=".json")
    with os.fdopen(handle, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    return path


def _script_path(relative: str) -> str:
    page = os.path.join(_ROOT, relative)
    with open(page, encoding="utf-8") as fh:
        text = fh.read()
    start = text.index("<script>") + len("<script>")
    end = text.index("</script>", start)
    handle, path = tempfile.mkstemp(prefix="bactoscan-page-", suffix=".js")
    with os.fdopen(handle, "w", encoding="utf-8") as fh:
        fh.write(text[start:end])
    return path


if __name__ == "__main__":
    unittest.main()
