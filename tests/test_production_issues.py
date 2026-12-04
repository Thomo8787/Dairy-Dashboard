"""BactoScan and SCC issue notes name the sample, not only the day."""

from __future__ import annotations

import datetime as dt
import unittest

from services.production_issues import _bactoscan_comment, _scc_comment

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
        self.assertIn("so the 7-day figure is a single high score.", comment)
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
