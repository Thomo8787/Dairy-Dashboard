"""Calves Due splits Holstein-sired calves into Holstein Heifers and Holst Bulls."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="calves-due-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.calves_due import get_calves_due_report  # noqa: E402
from services.database import HerdInventory, get_session, init_db  # noqa: E402
from services.expected_due_common import (  # noqa: E402
    holstein_bull_count,
    holstein_heifer_count,
)
from services.heifers_due import get_heifers_due_report  # noqa: E402

import app as dashboard  # noqa: E402


def _sort_key(value: dt.date) -> int:
    fiscal_year = value.year + 1 if value.month >= 4 else value.year
    month_adjusted = value.month - 3 if value.month >= 4 else value.month + 9
    return fiscal_year * 100 + month_adjusted


def _add_due(
    db,
    *,
    cow_id: str,
    farm: str,
    lsbrd: str,
    due: dt.date,
    rc: int = 5,
    category: str = "Dairy",
) -> None:
    db.add(
        HerdInventory(
            cow_id=cow_id,
            farm=farm,
            gender="Female",
            rc=rc,
            lsbrd=lsbrd,
            expected_due=due,
            expected_month=due.strftime("%b-%y"),
            sort_key=_sort_key(due),
            fiscal_year_due=due.year + 1 if due.month >= 4 else due.year,
            category=category,
            import_timestamp=dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc),
        )
    )


class HolsteinSplitMathTests(unittest.TestCase):
    def test_heifers_are_92_percent_and_bulls_are_the_rest(self):
        self.assertEqual(holstein_heifer_count(100), 92)
        self.assertEqual(holstein_bull_count(100), 8)
        self.assertEqual(holstein_heifer_count(25), 23)
        self.assertEqual(holstein_bull_count(25), 2)
        self.assertEqual(holstein_heifer_count(0), 0)
        self.assertEqual(holstein_bull_count(0), 0)


class CalvesDueReportTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(HerdInventory).delete()
            for i in range(25):
                _add_due(
                    db,
                    cow_id=f"alh-h-{i}",
                    farm="ALH",
                    lsbrd="Holstein",
                    due=dt.date(2027, 1, 15),
                )
                _add_due(
                    db,
                    cow_id=f"alh-h2-{i}",
                    farm="ALH",
                    lsbrd="Holstein",
                    due=dt.date(2027, 2, 10),
                )
                _add_due(
                    db,
                    cow_id=f"sfr-h-{i}",
                    farm="SFR",
                    lsbrd="Holstein",
                    due=dt.date(2027, 1, 20),
                )
                _add_due(
                    db,
                    cow_id=f"sfr-h2-{i}",
                    farm="SFR",
                    lsbrd="Holstein",
                    due=dt.date(2027, 3, 5),
                )
            for i in range(20):
                _add_due(
                    db,
                    cow_id=f"alh-w-{i}",
                    farm="ALH",
                    lsbrd="Wagyu",
                    due=dt.date(2027, 1, 8),
                )
            for i in range(10):
                _add_due(
                    db,
                    cow_id=f"alh-a-{i}",
                    farm="ALH",
                    lsbrd="Angus",
                    due=dt.date(2027, 3, 12),
                )
            db.commit()

    def _report(self, **kwargs):
        with get_session() as db:
            return get_calves_due_report(db, farms=["ALH", "SFR"], **kwargs)

    def test_breed_options_include_holst_bull_after_holstein(self):
        report = self._report()
        self.assertEqual(
            report["breed_options"],
            ["Angus", "Holstein Heifers", "Holst Bulls", "Wagyu"],
        )

    def test_all_breeds_keep_the_full_holstein_sired_total(self):
        report = self._report()
        self.assertEqual(report["grand_total"]["total"], 130)
        summary = {
            row["breed"]: row["total"] for row in report["farm_breed_summary"]["breeds"]
        }
        self.assertEqual(summary["Holstein Heifers"], 92)
        self.assertEqual(summary["Holst Bulls"], 8)
        self.assertNotIn("Holstein", summary)
        self.assertEqual(summary["Wagyu"], 20)
        self.assertEqual(summary["Angus"], 10)

    def test_holstein_hfrs_filter_counts_the_heifer_share(self):
        report = self._report(breeds=["Holstein Hfrs"])
        self.assertEqual(report["grand_total"]["total"], 92)
        self.assertEqual(
            report["farm_breed_summary"]["breeds"][0]["breed"],
            "Holstein Heifers",
        )

    def test_hol_heifers_filter_counts_the_heifer_share(self):
        report = self._report(breeds=["Hol Heifers"])
        self.assertEqual(report["grand_total"]["total"], 92)
        self.assertEqual(
            report["farm_breed_summary"]["breeds"][0]["breed"],
            "Holstein Heifers",
        )

    def test_hol_bulls_filter_counts_the_remaining_share(self):
        report = self._report(breeds=["Hol Bulls"])
        self.assertEqual(report["grand_total"]["total"], 8)
        self.assertEqual(report["farm_breed_summary"]["breeds"][0]["breed"], "Holst Bulls")

    def test_holstein_filter_counts_heifers_on_graph_table_and_summary(self):
        report = self._report(breeds=["Holstein Heifers"])
        self.assertEqual(report["grand_total"]["ALH"], 46)
        self.assertEqual(report["grand_total"]["SFR"], 46)
        self.assertEqual(report["grand_total"]["total"], 92)
        months = {row["expected_month"]: row for row in report["rows"]}
        self.assertEqual(months["Jan-27"]["ALH"], 23)
        self.assertEqual(months["Jan-27"]["SFR"], 23)
        self.assertEqual(months["Feb-27"]["ALH"], 23)
        farms = {
            section["farm"]: section for section in report["farm_breed_summary"]["farms"]
        }
        self.assertEqual(farms["ALH"]["breeds"], [
            {"breed": "Holstein Heifers", "total": 46, "average_per_month": 15.3},
        ])
        self.assertEqual(report["farm_breed_summary"]["total"], 92)

    def test_holst_bull_filter_counts_the_remaining_share(self):
        report = self._report(breeds=["Holst Bulls"])
        self.assertEqual(report["grand_total"]["total"], 8)
        self.assertEqual(report["farm_breed_summary"]["breeds"][0]["breed"], "Holst Bulls")
        self.assertEqual(report["farm_breed_summary"]["total"], 8)

    def test_holstein_and_holst_bull_together_match_the_sired_count(self):
        report = self._report(breeds=["Holstein Heifers", "Holst Bulls"])
        self.assertEqual(report["grand_total"]["total"], 100)
        summary = {
            row["breed"]: row["total"] for row in report["farm_breed_summary"]["breeds"]
        }
        self.assertEqual(summary["Holstein Heifers"], 92)
        self.assertEqual(summary["Holst Bulls"], 8)

    def test_other_breeds_stay_as_full_counts(self):
        report = self._report(breeds=["Wagyu", "Angus"])
        self.assertEqual(report["grand_total"]["total"], 30)
        summary = {
            row["breed"]: row["total"] for row in report["farm_breed_summary"]["breeds"]
        }
        self.assertEqual(summary, {"Angus": 10, "Wagyu": 20})

    def test_heifers_due_does_not_split_holstein(self):
        with get_session() as db:
            db.query(HerdInventory).delete()
            for i in range(10):
                _add_due(
                    db,
                    cow_id=f"ys-{i}",
                    farm="ALH",
                    lsbrd="Holstein",
                    due=dt.date(2027, 1, 15),
                    category="Youngstock",
                )
            db.commit()
            report = get_heifers_due_report(db, farms=["ALH"])
        self.assertEqual(report["grand_total"]["total"], 10)
        self.assertNotIn("breed_options", report)


class CalvesDuePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="calves-due@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_stock": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "calves-due@example.com", "password": "test-pass-123"},
        )
        assert login.status_code == 302

    def test_page_still_labels_calf_breed_sire(self):
        page = self.client.get("/stock-inventory/calves-due")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Calf breed (sire)", page.get_data(as_text=True))

    def test_page_reads_breed_and_farm_from_the_query(self):
        page = self.client.get("/stock-inventory/calves-due?breed=Holstein+Heifers")
        html = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 200)
        self.assertIn('PAGE_PARAMS.getAll("breed")', html)
        self.assertIn("applyBreedSlicersFromUrl", html)
        self.assertIn("applyFarmSlicersFromUrl", html)
        self.assertIn("REQUESTED_BREEDS.forEach(breed => params.append(\"breed\", breed))", html)

    def test_breed_buttons_use_short_heifer_label_and_stay_side_by_side(self):
        html = self.client.get("/stock-inventory/calves-due").get_data(as_text=True)
        self.assertIn('if (breed === "Holstein Heifers") return "Hol Heifers";', html)
        self.assertIn('if (breed === "Holst Bulls") return "Hol Bulls";', html)
        self.assertIn("grid-template-columns: repeat(2, 1fr);", html)
        self.assertIn('button.textContent = "Select all"', html)
        self.assertIn("selectOnlyBreed", html)
        self.assertIn("Double-click to show only this breed", html)
        self.assertIn('data-value="${escapeAttr(breed)}"', html)
