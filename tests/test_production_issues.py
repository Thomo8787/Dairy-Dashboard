"""BactoScan and SCC issue notes name the sample, not only the day."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import unittest
from pathlib import Path

from services.production_issues import (
    _bactoscan_comment,
    _milk_per_cow_red,
    _scc_comment,
    _scc_red,
    build_production_issues,
)
from services.production_summary import _build_quality_chart
from services.room_display import _production_status

_WINDOW_END = dt.date(2026, 12, 3)


def _points(start: dt.date, bactoscan: list[float | None], scc: list[float | None]) -> list[dict]:
    rows = []
    for offset, (bacto, cell) in enumerate(zip(bactoscan, scc)):
        rows.append(
            {
                "date": (start + dt.timedelta(days=offset)).isoformat(),
                "bactoscan": bacto,
                "scc": cell,
            }
        )
    return rows


def _load(
    day: str,
    load: int,
    sample: int,
    *,
    bactoscan: float,
    scc: float,
    litres: float = 12000,
) -> dict:
    return {
        "sample_date": day,
        "load_number": load,
        "sample_id": str(sample),
        "bactoscan": bactoscan,
        "scc": scc,
        "litres_load": litres,
        "litres_weighbridge": litres,
    }


class AlhSampleNotesTests(unittest.TestCase):
    """The day figures Mark already sees, plus the sample those figures hide."""

    def setUp(self) -> None:
        # Window ends Thu 3 Dec, with no result yet. The high days are
        # Mon 30 Nov (72), Tue 1 Dec (32) and Wed 2 Dec (48).
        self.points = _points(
            dt.date(2026, 11, 27),
            [10, 12, 8, 72, 32, 48, None],
            [140, 200, 210, 240, 230, 160, None],
        )
        self.loads = [
            _load("2026-11-30", 1, 20, bactoscan=70, scc=160),
            _load("2026-11-30", 2, 21, bactoscan=74, scc=170),
            _load("2026-12-01", 1, 28, bactoscan=28, scc=220),
            _load("2026-12-01", 2, 29, bactoscan=12, scc=250),
            _load("2026-12-02", 1, 31, bactoscan=16, scc=190),
            _load("2026-12-02", 2, 32, bactoscan=20, scc=160),
            _load("2026-12-02", 3, 33, bactoscan=19, scc=142),
            _load("2026-12-02", 4, 34, bactoscan=438, scc=134),
        ]

    def test_bactoscan_keeps_the_day_run_and_names_the_high_sample(self) -> None:
        comment = _bactoscan_comment(
            self.points, self.loads, window_end=_WINDOW_END, average=40
        )

        self.assertIn(
            "BactoScan was 30 or higher on Mon 30 Nov (72), Tue 1 Dec (32) and Wed 2 Dec (48), "
            "so this is a run of high results rather than one bad load.",
            comment,
        )
        self.assertIn("Wed 2 Dec load 4, sample 34, was 438.", comment)
        self.assertNotIn("sample problem", comment)
        self.assertNotIn("was 70", comment)
        self.assertNotIn("was 74", comment)

    def test_scc_says_the_last_four_samples_were_under_200(self) -> None:
        comment = _scc_comment(
            self.points,
            self.loads,
            window_end=_WINDOW_END,
            recent=220,
            baseline=150,
        )

        self.assertIn("SCC was above 180 on 4 of the 6 days in this figure.", comment)
        self.assertIn("The week is 47% above the 30-day average of 150.", comment)
        self.assertIn("The last 4 samples were under 200.", comment)
        self.assertNotIn("sample 34", comment)
        self.assertNotIn("sample problem", comment)


class SampleProblemTests(unittest.TestCase):
    def test_both_high_on_one_sample_points_at_the_sample(self) -> None:
        points = _points(
            dt.date(2026, 11, 27),
            [8, 9, 10, 11, 12, 35, None],
            [100, 110, 120, 130, 140, 160, None],
        )
        loads = [
            _load("2026-12-02", 1, 10, bactoscan=36, scc=250),
            _load("2026-12-02", 2, 11, bactoscan=34, scc=90),
        ]

        bactoscan = _bactoscan_comment(points, loads, window_end=_WINDOW_END, average=20)
        scc = _scc_comment(points, loads, window_end=_WINDOW_END, recent=160, baseline=120)

        expected = (
            "Wed 2 Dec load 1, sample 10, was high on both BactoScan (36) and SCC (250). "
            "That can point to a sample problem rather than the milk."
        )
        self.assertIn(expected, bactoscan)
        self.assertIn("BactoScan was 35 on Wed 2 Dec.", bactoscan)
        self.assertIn(expected, scc)

    def test_one_high_load_is_named_with_its_sample_number(self) -> None:
        points = _points(
            dt.date(2026, 11, 27),
            [8, 9, 10, 11, 12, 40, 14],
            [80, 90, 100, 110, 120, 130, 140],
        )
        loads = [
            _load("2026-11-30", 1, 20, bactoscan=11, scc=100),
            _load("2026-12-01", 1, 21, bactoscan=12, scc=110),
            _load("2026-12-02", 1, 31, bactoscan=8, scc=40),
            _load("2026-12-02", 4, 34, bactoscan=200, scc=40),
        ]

        comment = _bactoscan_comment(points, loads, window_end=_WINDOW_END, average=18)

        self.assertIn("Wed 2 Dec load 4, sample 34, scored 200.", comment)
        self.assertIn("so the 3-day figure is a single high score.", comment)
        self.assertNotIn("was 200", comment)
        self.assertNotIn("sample problem", comment)

    def test_three_quiet_scc_samples_are_not_called_a_run(self) -> None:
        points = _points(
            dt.date(2026, 11, 27),
            [8, 9, 10, 11, 12, 14, None],
            [140, 200, 210, 240, 230, 160, None],
        )
        loads = [
            _load("2026-12-01", 1, 28, bactoscan=10, scc=250),
            _load("2026-12-02", 1, 31, bactoscan=12, scc=180),
            _load("2026-12-02", 2, 32, bactoscan=11, scc=150),
            _load("2026-12-02", 3, 33, bactoscan=13, scc=140),
        ]

        comment = _scc_comment(
            points, loads, window_end=_WINDOW_END, recent=220, baseline=150
        )

        self.assertNotIn("under 200", comment)

    def test_five_quiet_scc_samples_use_the_longer_run(self) -> None:
        points = _points(
            dt.date(2026, 11, 27),
            [8, 9, 10, 11, 12, 14, None],
            [140, 200, 210, 240, 230, 160, None],
        )
        loads = [
            _load("2026-12-01", 1, 28, bactoscan=10, scc=260),
            _load("2026-12-01", 2, 29, bactoscan=11, scc=190),
            _load("2026-12-02", 1, 31, bactoscan=12, scc=180),
            _load("2026-12-02", 2, 32, bactoscan=11, scc=150),
            _load("2026-12-02", 3, 33, bactoscan=13, scc=140),
            _load("2026-12-02", 4, 34, bactoscan=14, scc=134),
        ]

        comment = _scc_comment(
            points, loads, window_end=_WINDOW_END, recent=220, baseline=150
        )

        self.assertIn("The last 5 samples were under 200.", comment)


_WINDOW_END_SCC = dt.date(2026, 12, 9)


def _scc_points(window_end: dt.date, values: list[float | None]) -> list[dict]:
    """Daily SCC aligned to the calendar window. None leaves that day out."""
    start = window_end - dt.timedelta(days=len(values) - 1)
    points = []
    for offset, value in enumerate(values):
        if value is None:
            continue
        points.append(
            {
                "date": (start + dt.timedelta(days=offset)).isoformat(),
                "scc": value,
            }
        )
    return points


def _scc_issues(values: list[float | None], recent, baseline) -> list[dict]:
    issues = build_production_issues(
        farms=[{"farm": "ALH", "d7": {"scc": recent}, "d30": {"scc": baseline}}],
        trend={"ALH": _scc_points(_WINDOW_END_SCC, values)},
        loads=[],
        window_end=_WINDOW_END_SCC,
    )
    return [issue for issue in issues if issue["metric"] == "scc"]


def _home_scc_status(recent, baseline, days) -> str:
    """The Home tile function, taken from the template."""
    template = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(
        encoding="utf-8"
    )
    start = template.index("function sccRun")
    end = template.index("function fatStatus")
    script = (
        "const recent = JSON.parse(process.argv[1]);\n"
        "const baseline = JSON.parse(process.argv[2]);\n"
        "const days = JSON.parse(process.argv[3]);\n"
        f"{template[start:end]}\n"
        "process.stdout.write(sccStatus(recent, baseline, days));\n"
    )
    completed = subprocess.run(
        ["node", "-e", script, json.dumps(recent), json.dumps(baseline), json.dumps(days)],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout


class SccRedRuleTests(unittest.TestCase):
    """7-day average over 200, above 180 and 30% up, or seven days each strictly over 200."""

    def test_average_rule_still_needs_both_parts(self) -> None:
        quiet = [160, 170, 180, 190, 200, 210, 220]
        self.assertTrue(_scc_red(196, 150, quiet))
        self.assertFalse(_scc_red(180, 100, [180] * 7))
        self.assertFalse(_scc_red(195, 150, quiet))
        self.assertTrue(_scc_red(200, 150, quiet))
        self.assertFalse(_scc_red(190, None, quiet))
        self.assertFalse(_scc_red(None, 150, quiet))

    def test_seven_day_average_over_200_is_red(self) -> None:
        quiet = [160, 170, 180, 190, 200, 210, 220]
        self.assertTrue(_scc_red(201, 200, quiet))
        self.assertTrue(_scc_red(278, 248, quiet))
        self.assertTrue(_scc_red(201, None, quiet))
        self.assertFalse(_scc_red(200, 200, quiet))
        self.assertFalse(_scc_red(200, None, quiet))
        raised = _scc_issues(quiet, 278, 248)
        self.assertEqual(len(raised), 1)
        self.assertNotIn("over 200 on each of the last 7 days", raised[0]["comment"])
        self.assertEqual(_scc_issues(quiet, 200, 200), [])

    def test_seven_days_over_200_raises_without_the_30_day_average(self) -> None:
        days = [201, 210, 220, 230, 240, 250, 260]
        self.assertTrue(_scc_red(220, 210, days))
        self.assertTrue(_scc_red(None, None, days))
        raised = _scc_issues(days, 220, 210)
        self.assertEqual(len(raised), 1)
        self.assertIn("SCC was over 200 on each of the last 7 days.", raised[0]["comment"])
        self.assertEqual(len(_scc_issues(days, None, None)), 1)

    def test_one_high_day_does_not_raise_the_run(self) -> None:
        days = [120, 130, 140, 150, 160, 170, 900]
        self.assertFalse(_scc_red(190, 180, days))
        self.assertEqual(_scc_issues(days, 190, 180), [])
        self.assertTrue(_scc_red(196, 150, days))
        raised = _scc_issues(days, 196, 150)
        self.assertEqual(len(raised), 1)
        self.assertNotIn("over 200 on each of the last 7 days", raised[0]["comment"])

    def test_a_day_at_200_or_a_gap_breaks_the_run(self) -> None:
        at_200 = [201, 210, 220, 230, 240, 250, 200]
        gap = [201, 210, 220, None, 240, 250, 260]
        short = [201, 210, 220, 230, 240, 250]
        self.assertFalse(_scc_red(200, 200, at_200))
        self.assertFalse(_scc_red(200, 200, gap))
        self.assertFalse(_scc_red(200, 200, short))
        self.assertEqual(_scc_issues(at_200, 200, 200), [])
        self.assertEqual(_scc_issues(gap, 200, 200), [])

    def test_the_run_is_the_seven_days_ending_yesterday(self) -> None:
        older_low = [100, 210, 220, 230, 240, 250, 260, 270]
        yesterday_low = [210, 220, 230, 240, 250, 260, 270, 200]
        self.assertTrue(_scc_red(200, 200, older_low))
        self.assertFalse(_scc_red(200, 200, yesterday_low))

    def test_rounded_daily_scc_uses_the_same_figure_as_the_tile(self) -> None:
        values = [200.4, 201, 202, 203, 204, 205, 206]
        chart = _build_quality_chart(
            {"ALH": _scc_points(_WINDOW_END_SCC, values)},
            window_end=_WINDOW_END_SCC,
            key="scc",
        )
        self.assertEqual(chart["dates"][-1], "2026-12-09")
        self.assertEqual(chart["series"]["ALH"], [200, 201, 202, 203, 204, 205, 206])
        self.assertEqual(_scc_issues(values, 200, 200), [])
        raised = _scc_issues(values, 203, 200)
        self.assertEqual(len(raised), 1)
        self.assertNotIn("over 200 on each of the last 7 days", raised[0]["comment"])
        over = [200.6] * 7
        self.assertEqual(len(_scc_issues(over, 201, 200)), 1)

    def test_home_tile_matches_the_issue_rule(self) -> None:
        over = [201, 210, 220, 230, 240, 250, 260]
        spike = [120, 130, 140, 150, 160, 170, 900]
        quiet = [160, 170, 180, 190, 200, 210, 220]
        self.assertEqual(_home_scc_status(220, 210, over), "red")
        self.assertEqual(_home_scc_status(None, None, over), "red")
        self.assertEqual(_home_scc_status(190, 180, spike), "unknown")
        self.assertEqual(_home_scc_status(196, 150, spike), "red")
        self.assertEqual(_home_scc_status(180, 100, [180] * 7), "unknown")
        self.assertEqual(_home_scc_status(200, 200, quiet), "unknown")
        self.assertEqual(_home_scc_status(201, 200, quiet), "red")
        self.assertEqual(_home_scc_status(278, 248, quiet), "red")
        self.assertEqual(_home_scc_status(201, None, quiet), "red")
        self.assertEqual(_home_scc_status(250, 150, quiet), "red")
        self.assertEqual(_home_scc_status(200, 200, [201, 210, 220, None, 240, 250, 260]), "unknown")
        self.assertEqual(_home_scc_status(200, 200, [201, 210, 220, "", 240, 250, 260]), "unknown")
        self.assertEqual(_home_scc_status(200, 200, [100, 210, 220, 230, 240, 250, 260, 270]), "red")
        self.assertEqual(_home_scc_status(200, 200, [210, 220, 230, 240, 250, 260, 270, 200]), "unknown")

    def test_room_board_uses_the_same_scc_rule(self) -> None:
        over = [201, 210, 220, 230, 240, 250, 260]
        quiet = [160, 170, 180, 190, 200, 210, 220]
        self.assertEqual(_production_status("scc", 220, 210, [], [], over), "red")
        self.assertEqual(_production_status("scc", 190, 180, [], [], [120, 900]), "unknown")
        self.assertEqual(_production_status("scc", 196, 150, [], [], [160] * 7), "red")
        self.assertEqual(_production_status("scc", 201, 200, [], [], quiet), "red")
        self.assertEqual(_production_status("scc", 200, 200, [], [], quiet), "unknown")

    def test_milk_per_cow_red_is_still_only_the_drop(self) -> None:
        self.assertFalse(_milk_per_cow_red(200, 200))
        self.assertTrue(_milk_per_cow_red(30, 32))
        self.assertEqual(
            _production_status("milk_per_cow", 200, 200, [], [], [250] * 7),
            "unknown",
        )
