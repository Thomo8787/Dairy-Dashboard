"""Stock Accruals frozen closing and the list of changes made after month end."""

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

    def _page(self, row):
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
        return json.loads(completed.stdout)

    def _run(self, row):
        result = self._page(row)
        self.assertTrue(result["hiddenAtFirst"])
        self.assertFalse(result["opened"]["hidden"])
        self.assertTrue(result["hiddenAfterSecondClick"])
        self.assertIn("Changed after Dec-26 month end", result["opened"]["html"])
        self.assertNotIn("backfill", result["body"] + result["opened"]["html"])
        self.assertNotIn("late-badge", result["body"])
        self.assertNotIn("animals changed", result["body"])
        self.assertNotIn(" late", result["body"])
        return result["body"], result["opened"]["html"]

    def test_list_is_outside_the_sideways_scroll(self):
        table_wrap = re.search(r'<div class="table-wrap">.*?</div>', self.html, flags=re.S).group(0)
        self.assertIn('id="accruals-table"', table_wrap)
        self.assertNotIn("late-panel", table_wrap)
        self.assertIn('id="late-panel"', self.html)

    def test_unchanged_month_keeps_frozen_closing_plain(self):
        result = self._page(_frozen_row())
        self.assertTrue(result["hiddenAtFirst"])
        self.assertTrue(result["opened"]["hidden"])
        self.assertNotIn("frozen-closing-btn", result["body"])
        self.assertNotIn("late-badge", result["body"])
        self.assertRegex(result["body"], r'class="frozen-col">98<')

    def test_same_count_with_other_animals_opens_from_frozen_closing(self):
        body, panel = self._run(
            _frozen_row(
                late_events=[
                    _event("sales", -1, "UK1", reason="CULL"),
                    _event("sales", 1, "UK2", reason="CULL"),
                ]
            )
        )
        self.assertIn('class="frozen-closing-btn"', body)
        self.assertNotIn("is-diff", body)
        self.assertIn("Gone: UK1", panel)
        self.assertIn("Added: UK2", panel)

    def test_arrival_from_our_farm_is_transfer_on_and_frozen_closing_is_orange(self):
        body, panel = self._run(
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
        self.assertIn('class="frozen-closing-btn is-diff"', body)
        self.assertIn("Transfer On · Added: UK3 · arrived 23 Dec 2026 · from ALH · COF", panel)
        self.assertIn("Purchases · Added: UK4 · PURCHASE 23 Dec 2026 · outside purchase · COF", panel)

    def test_sale_to_our_farm_is_transfer_off(self):
        body, panel = self._run(
            _frozen_row(
                sales={"CULL": 2, "Dairy": 1},
                dairy_destinations={"ALH": 1},
                sales_total=3,
                closing=97,
                late_events=[_event("sales", -1, "UK5", reason="Dairy", dest="ALH", farm="COF")],
            )
        )
        self.assertIn('class="frozen-closing-btn is-diff"', body)
        self.assertIn("Transfer Off · Gone: UK5 · SOLD 23 Dec 2026 · to ALH · COF", panel)
        self.assertNotIn("Sales · Gone: UK5", panel)

    def test_animals_that_cannot_be_listed_are_counted_in_words(self):
        body, panel = self._run(_frozen_row(opening=97, closing=94, adjustment=1))
        self.assertIn('class="frozen-closing-btn is-diff"', body)
        self.assertNotIn("late-badge", body)
        self.assertIn("3 animals can't be listed here, because the change was in an earlier month.", panel)
        self.assertIn("Opening and Closing are 3 lower because of it.", panel)
        self.assertIn("1 animal can't be listed by ear tag", panel)
        self.assertIn("Closing is 1 lower because of it.", panel)

    def test_a_corrected_opening_that_leaves_closing_alone_is_one_sentence(self):
        body, panel = self._run(_frozen_row(opening=94, adjustment=-6))
        self.assertIn('class="frozen-closing-btn"', body)
        self.assertNotIn("is-diff", body)
        self.assertIn("Opening is 6 lower than the Opening saved for", panel)
        self.assertIn("This does not change Closing.", panel)
        self.assertNotIn("can't be listed", panel)


if __name__ == "__main__":
    unittest.main()
