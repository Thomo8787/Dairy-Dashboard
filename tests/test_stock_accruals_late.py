"""Stock Accruals late badges and the list they open under the table."""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="stock-accruals-late-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.auth import create_user  # noqa: E402

_CLIENT_JS = os.path.join(os.path.dirname(__file__), "stock_accruals_late_client.js")
MONTH = "2026-12-01"


def _frozen_row(**live):
    saved = {
        "month_start": MONTH,
        "event_month": "Dec-26",
        "opening": 100,
        "sales": {"CULL": 2},
        "dairy_destinations": {},
        "purchase_sources": {},
        "sales_total": 2,
        "deaths": 0,
        "births": 0,
        "calvings": 0,
        "purchases": 0,
        "turned_12": 0,
        "closing": 98,
        "warning": False,
    }
    row = {
        **copy.deepcopy(saved),
        "farm": "COF",
        "frozen": True,
        "frozen_status": "frozen",
        "frozen_at": None,
        "adjustment": 0,
        "frozen_closing": saved["closing"],
        "frozen_figures": saved,
        "late_events": [],
        "dcomp": saved["closing"],
        "frozen_dcomp": saved["closing"],
    }
    row.update(live)
    return row


def _event(column, change, etag, **extra):
    return {
        "cow_id": None,
        "etag": etag,
        "event": "PURCHASE" if column == "purchases" else "SOLD",
        "date": "2026-12-23",
        "column": column,
        "change": change,
        "farm": "COF",
        **extra,
    }


class StockAccrualsLateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        create_user(
            email="stock-accruals-late@example.com",
            password="test-pass-123",
            permissions={"perm_stock": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "stock-accruals-late@example.com", "password": "test-pass-123"},
        )
        assert login.status_code == 302
        cls.html = cls.client.get("/stock-inventory/stock-accruals").get_data(as_text=True)

    def _run(self, row):
        scripts = re.findall(r"<script>(.*?)</script>", self.html, flags=re.S)
        page_script = next(s for s in scripts if "/stock-inventory/api/stock-accruals" in s)
        data = {"rows": [row], "stock_group": "cows", "updated_at": "2027-01-01T06:00+00:00"}
        with tempfile.TemporaryDirectory() as tmp:
            script_path = os.path.join(tmp, "page.js")
            rows_path = os.path.join(tmp, "rows.json")
            with open(script_path, "w", encoding="utf-8") as fh:
                fh.write(page_script)
            with open(rows_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            completed = subprocess.run(
                ["node", _CLIENT_JS, script_path, rows_path, MONTH],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        result = json.loads(completed.stdout)
        self.assertTrue(result["hiddenAtFirst"])
        self.assertFalse(result["opened"]["hidden"])
        self.assertTrue(result["hiddenAfterSecondClick"])
        self.assertIn("Dec-26", result["opened"]["html"])
        self.assertNotIn("backfill", result["body"] + result["opened"]["html"])
        badges = re.findall(r'class="(late-badge|frozen-late)"[^>]*>([^<]*)<', result["body"])
        return badges, result["opened"]["html"]

    def test_list_is_outside_the_sideways_scroll(self):
        table_wrap = re.search(r'<div class="table-wrap">.*?</div>', self.html, flags=re.S).group(0)
        self.assertIn('id="accruals-table"', table_wrap)
        self.assertNotIn("late-panel", table_wrap)
        self.assertIn('id="late-panel"', self.html)

    def test_same_count_with_other_animals_says_animals_changed(self):
        badges, panel = self._run(
            _frozen_row(
                late_events=[
                    _event("sales", -1, "UK1", reason="CULL"),
                    _event("sales", 1, "UK2", reason="CULL"),
                ]
            )
        )
        self.assertEqual(
            badges,
            [
                ("late-badge", "animals changed"),
                ("late-badge", "animals changed"),
                ("frozen-late", "animals changed"),
            ],
        )
        self.assertIn("Gone: UK1", panel)
        self.assertIn("Added: UK2", panel)

    def test_arrival_from_our_farm_is_transfer_on_and_frozen_closing_matches_closing(self):
        badges, panel = self._run(
            _frozen_row(
                purchases=2,
                purchase_sources={"ALH": 1, "OUTSIDE": 1},
                closing=100,
                late_events=[
                    _event("purchases", 1, "UK3", source="ALH"),
                    _event("purchases", 1, "UK4", source="OUTSIDE"),
                ],
            )
        )
        self.assertEqual(badges[-2:], [("late-badge", "+2 late"), ("frozen-late", "+2 late")])
        self.assertIn("Transfer On · Added: UK3 · arrived 23 Dec 2026 · from ALH · COF", panel)
        self.assertIn("Purchases · Added: UK4 · PURCHASE 23 Dec 2026 · outside purchase · COF", panel)

    def test_animals_that_cannot_be_listed_are_counted_in_words(self):
        badges, panel = self._run(_frozen_row(opening=97, closing=94, adjustment=1))
        self.assertEqual(
            badges,
            [("late-badge", "−3 late"), ("late-badge", "−4 late"), ("frozen-late", "−4 late")],
        )
        self.assertIn("3 animals can't be listed here, because the change was in an earlier month.", panel)
        self.assertIn("Opening and Closing are 3 lower because of it.", panel)
        self.assertIn("1 animal can't be listed by ear tag", panel)
        self.assertIn("Closing is 1 lower because of it.", panel)


if __name__ == "__main__":
    unittest.main()
