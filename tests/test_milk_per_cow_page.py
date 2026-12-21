"""Milk per Cow: a table per farm and month, centred red SCC/Bactoscan, home tiles, and the Milk Collection entry."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="milk-per-cow-page-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.auth import create_user  # noqa: E402

FARMS = ("ALH", "BNK", "SFR", "PRK", "COF")
_CLIENT_JS = os.path.join(os.path.dirname(__file__), "milk_per_cow_client.js")

SCC = 8
BACTOSCAN = 9


def _row(farm, day, scc, bactoscan, litres=1000, month=12):
    return {
        "farm": farm,
        "sample_date": f"2026-{month:02d}-{day:02d}",
        "total_milk": litres,
        "four_day_avg": litres,
        "total_cows": 100,
        "milk_per_cow": litres / 100,
        "butterfat_pct": 4.1,
        "protein_pct": 3.3,
        "scc": scc,
        "bactoscan": bactoscan,
        "urea_pct": 0.025,
    }


class MilkPerCowPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        create_user(
            email="milk-per-cow-page@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_milk_quality": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "milk-per-cow-page@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def _page(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def _run_table(self, rows):
        html = self._page("/milk-quality/milk-per-cow")
        scripts = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
        page_script = next(s for s in scripts if "/milk-quality/api/milk-per-cow" in s)
        with tempfile.TemporaryDirectory() as tmp:
            script_path = os.path.join(tmp, "page.js")
            rows_path = os.path.join(tmp, "rows.json")
            with open(script_path, "w", encoding="utf-8") as fh:
                fh.write(page_script)
            with open(rows_path, "w", encoding="utf-8") as fh:
                json.dump(rows, fh)
            completed = subprocess.run(
                ["node", _CLIENT_JS, script_path, rows_path],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        return json.loads(completed.stdout)

    def test_scc_and_bactoscan_at_or_over_the_limit_are_red(self):
        result = self._run_table(
            [
                _row("ALH", 1, scc=200, bactoscan=29),
                _row("ALH", 2, scc=199, bactoscan=30),
                _row("SFR", 1, scc=150, bactoscan=10),
                _row("SFR", 2, scc=250, bactoscan=50),
                _row("COF", 1, scc=100, bactoscan=10),
                _row("COF", 2, scc=150, bactoscan=20),
            ]
        )
        body = {
            (cells[0]["text"], cells[1]["text"]): cells
            for cells in result["rows"]
            if cells and cells[1]["text"] != "Total" and cells[0]["text"] != "Farm"
        }
        self.assertEqual(body[("ALH", "2026-12-01")][SCC]["cls"], "over-limit")
        self.assertEqual(body[("ALH", "2026-12-01")][BACTOSCAN]["cls"], "")
        self.assertEqual(body[("ALH", "2026-12-02")][SCC]["cls"], "")
        self.assertEqual(body[("ALH", "2026-12-02")][BACTOSCAN]["cls"], "over-limit")
        self.assertEqual(body[("SFR", "2026-12-01")][SCC]["cls"], "")
        self.assertEqual(body[("SFR", "2026-12-01")][BACTOSCAN]["cls"], "")
        self.assertEqual(body[("SFR", "2026-12-02")][SCC]["cls"], "over-limit")
        self.assertEqual(body[("SFR", "2026-12-02")][BACTOSCAN]["cls"], "over-limit")
        for cells in body.values():
            for index, cell in enumerate(cells):
                if index not in (SCC, BACTOSCAN):
                    self.assertEqual(cell["cls"], "")

        totals = {cells[0]["text"]: cells for cells in result["tfoot"]}
        self.assertEqual(totals["SFR"][SCC]["text"], "200")
        self.assertEqual(totals["SFR"][SCC]["cls"], "over-limit")
        self.assertEqual(totals["SFR"][BACTOSCAN]["text"], "30")
        self.assertEqual(totals["SFR"][BACTOSCAN]["cls"], "over-limit")
        self.assertEqual(totals["COF"][SCC]["text"], "125")
        self.assertEqual(totals["COF"][SCC]["cls"], "")
        self.assertEqual(totals["COF"][BACTOSCAN]["text"], "15")
        self.assertEqual(totals["COF"][BACTOSCAN]["cls"], "")
        # A total that shows as 200 / 30 after rounding is red too.
        self.assertEqual(totals["ALH"][SCC]["text"], "200")
        self.assertEqual(totals["ALH"][SCC]["cls"], "over-limit")
        self.assertEqual(totals["ALH"][BACTOSCAN]["text"], "30")
        self.assertEqual(totals["ALH"][BACTOSCAN]["cls"], "over-limit")

    def test_bactoscan_over_50_counts_as_50_in_the_month_total_only(self):
        result = self._run_table(
            [
                _row("ALH", 1, scc=100, bactoscan=80),
                _row("ALH", 2, scc=400, bactoscan=20),
                _row("SFR", 1, scc=100, bactoscan=50),
                _row("SFR", 2, scc=100, bactoscan=20),
                _row("COF", 1, scc=100, bactoscan=49),
                _row("COF", 2, scc=100, bactoscan=21),
                _row("BNK", 1, scc=100, bactoscan=51),
                _row("BNK", 2, scc=100, bactoscan=21),
            ]
        )
        body = {
            (cells[0]["text"], cells[1]["text"]): cells
            for cells in result["rows"]
            if cells and cells[1]["text"] != "Total" and cells[0]["text"] != "Farm"
        }
        self.assertEqual(body[("ALH", "2026-12-01")][BACTOSCAN]["text"], "80")
        self.assertEqual(body[("ALH", "2026-12-01")][BACTOSCAN]["cls"], "over-limit")
        self.assertEqual(body[("ALH", "2026-12-02")][BACTOSCAN]["text"], "20")
        self.assertEqual(body[("ALH", "2026-12-02")][BACTOSCAN]["cls"], "")
        self.assertEqual(body[("BNK", "2026-12-01")][BACTOSCAN]["text"], "51")
        self.assertEqual(body[("BNK", "2026-12-01")][BACTOSCAN]["cls"], "over-limit")

        totals = {cells[0]["text"]: cells for cells in result["tfoot"]}
        # 80 counts as 50, so the total matches a day that really was 50.
        self.assertEqual(totals["ALH"][BACTOSCAN]["text"], "35")
        self.assertEqual(totals["SFR"][BACTOSCAN]["text"], "35")
        self.assertEqual(totals["ALH"][BACTOSCAN]["cls"], "over-limit")
        # 49 stays 49. 51 counts as 50, so that total is one higher.
        self.assertEqual(totals["COF"][BACTOSCAN]["text"], "35")
        self.assertEqual(totals["BNK"][BACTOSCAN]["text"], "36")
        # SCC is not capped.
        self.assertEqual(totals["ALH"][SCC]["text"], "250")
        self.assertEqual(body[("ALH", "2026-12-02")][SCC]["text"], "400")

    def test_one_table_per_farm_and_month_in_farm_order_newest_month_first(self):
        rows = []
        for month in (11, 12):
            for farm in ("COF", "SFR", "BNK", "ALH"):
                for day in (3, 1, 2):
                    rows.append(
                        _row(farm, day, scc=100, bactoscan=10, litres=1000 + day, month=month)
                    )
        result = self._run_table(rows)
        tables = result["tables"]
        self.assertEqual(
            [(table["month"], table["farm"]) for table in tables],
            [
                ("2026-12", "ALH"), ("2026-12", "BNK"), ("2026-12", "SFR"), ("2026-12", "COF"),
                ("2026-11", "ALH"), ("2026-11", "BNK"), ("2026-11", "SFR"), ("2026-11", "COF"),
            ],
        )
        for table in tables:
            self.assertEqual(table["heading"], table["farm"])
            self.assertEqual(len(table["head"]), 1)
            self.assertEqual(table["head"][0][SCC]["text"], "SCC")
            self.assertEqual({cells[0]["text"] for cells in table["rows"]}, {table["farm"]})
            month = table["month"]
            self.assertEqual(
                [cells[1]["text"] for cells in table["rows"]],
                [f"{month}-01", f"{month}-02", f"{month}-03"],
            )
            self.assertEqual(len(table["foot"]), 1)
            total = table["foot"][0]
            self.assertEqual(total[0]["text"], table["farm"])
            self.assertEqual(total[1]["text"], "Total")
            self.assertEqual(total[2]["text"], "3,006")

    def test_farm_without_rows_in_a_month_has_no_table(self):
        result = self._run_table(
            [
                _row("ALH", 1, scc=100, bactoscan=10, month=12),
                _row("SFR", 1, scc=100, bactoscan=10, month=12),
                _row("SFR", 1, scc=100, bactoscan=10, month=11),
            ]
        )
        self.assertEqual(
            [(table["month"], table["farm"]) for table in result["tables"]],
            [("2026-12", "ALH"), ("2026-12", "SFR"), ("2026-11", "SFR")],
        )

    def test_values_and_headers_are_centred(self):
        html = self._page("/milk-quality/milk-per-cow")
        start = html.index("    .mpc-table th, .mpc-table td {")
        rule = html[start : html.index("}", start)]
        self.assertIn("text-align: center;", rule)
        self.assertNotIn("text-align: left", html[html.index(".mpc-table {") : html.index(".empty-state")])
        self.assertNotIn("text-align: right", html[html.index(".mpc-table {") : html.index(".empty-state")])

    def test_red_cells_have_a_light_red_fill_and_red_bold_text(self):
        html = self._page("/milk-quality/milk-per-cow")
        start = html.index(".mpc-table td.over-limit {")
        rule = html[start : html.index("}", start)]
        self.assertIn("background: #fee2e2;", rule)
        self.assertIn("--row-keep: #fee2e2;", rule)
        self.assertIn("color: #b91c1c;", rule)
        self.assertIn("font-weight: 700;", rule)

    def test_home_quality_tiles_open_milk_per_cow_for_that_farm(self):
        html = self._page("/")
        for farm in FARMS:
            self.assertIn(
                f'<div class="home-widget status-loading is-milk-ecm" data-metric="milk_per_cow"',
                html,
            )
            self.assertIn(
                f'class="milk-ecm-hit milk-ecm-hit-milk" href="/milk-quality/milk-per-cow?farm={farm}"',
                html,
            )
            self.assertIn(
                'class="milk-ecm-hit milk-ecm-hit-ecm" href="#home-ecm-chart-card"',
                html,
            )
            for metric in ("cows_in_milk", "butterfat_pct", "protein_pct", "bactoscan", "scc"):
                self.assertIn(
                    f'<a href="/milk-quality/milk-per-cow?farm={farm}" class="home-widget status-loading" data-metric="{metric}"',
                    html,
                )
            for metric in ("milk_per_day", "ave_days_in_milk", "milk_temp"):
                self.assertIn(
                    f'<a href="/milk-quality/collections?farm={farm}" class="home-widget status-loading" data-metric="{metric}"',
                    html,
                )
        # The tile script keeps those links after the figures load.
        self.assertIn('const MILK_PER_COW_HREF = "/milk-quality/milk-per-cow";', html)
        self.assertIn(
            '"milk_per_cow", "cows_in_milk", "butterfat_pct", "protein_pct", "bactoscan", "scc",',
            html,
        )
        self.assertIn("MILK_PER_COW_METRICS.has(metric) ? perCowHref : farmHref", html)
        self.assertIn("const href = MILK_PER_COW_HREF;", html)

    def test_milk_per_cow_page_reads_the_farm_from_the_link(self):
        html = self._page("/milk-quality/milk-per-cow?farm=SFR")
        self.assertIn('class="farm-slicer" id="farm-slicer"', html)
        self.assertIn("js/filter-persist.js", html)

    def test_milk_collection_entry_is_on_both_pages(self):
        for path in ("/milk-quality/milk-per-cow", "/milk-quality/collections"):
            html = self._page(path)
            self.assertEqual(html.count('id="add-collection-btn">Milk Collection</button>'), 1, path)
            self.assertEqual(html.count('id="add-collection-modal"'), 1, path)
            self.assertEqual(html.count('id="add-collection-form"'), 1, path)
            for farm in FARMS:
                self.assertIn(f'class="slicer-btn" data-value="{farm}"', html)
            self.assertEqual(html.count("js/collection-entry.js"), 1, path)
            self.assertEqual(html.count("CollectionEntry.init("), 1, path)
            self.assertIn('document.addEventListener("milk-collection:saved"', html)

    def _milk_quality_menu(self, html):
        start = html.index('<span class="nav-sub-label">Collections</span>')
        group = html[start : html.index("</div>", start)]
        after = html[html.index("</div>", start) : html.index("</div>", html.index("</div>", start) + 1)]
        return group, after

    def test_sidebar_lists_milk_per_cow_above_collections(self):
        from services.navigation import NAV_ITEMS, parent_nav_id

        milk = next(item for item in NAV_ITEMS if item["id"] == "milk_quality")
        self.assertEqual(
            [(child["id"], child["label"]) for child in milk["children"]],
            [
                ("milk_quality_milk_per_cow", "Milk per Cow"),
                ("milk_quality_collections_group", "Collections"),
                ("milk_quality_statements", "Statements"),
            ],
        )
        self.assertNotIn("children", milk["children"][0])
        group_item = milk["children"][1]
        self.assertEqual(
            [(child["id"], child["label"]) for child in group_item["children"]],
            [
                ("milk_quality_collections", "Collections"),
                ("milk_quality_alh_reconcile", "ALH Reconcile"),
                ("milk_quality_payments", "Payments"),
            ],
        )
        self.assertEqual(parent_nav_id("milk_quality_milk_per_cow"), "milk_quality")

        html = self._page("/milk-quality/milk-per-cow")
        group, after = self._milk_quality_menu(html)
        before = html[: html.index('<span class="nav-sub-label">Collections</span>')]
        labels = re.findall(
            r'class="nav-sub-link nav-sub-nested[^"]*"\s+href="([^"]+)"\s*>\s*([^<]+?)\s*</a>',
            group,
        )
        self.assertEqual(
            labels,
            [
                ("/milk-quality/collections", "Collections"),
                ("/milk-quality/collections/alh-reconcile", "ALH Reconcile"),
                ("/milk-quality/collections/payments", "Payments"),
            ],
        )
        self.assertNotIn("Milk per Cow", group)
        self.assertNotIn("Milk per Cow", after)
        self.assertIn('href="/milk-quality/statements"', after)
        self.assertLess(
            before.index('href="/milk-quality/milk-per-cow"'),
            before.index('<div class="nav-sub-group">'),
        )
        self.assertIn(
            'class="nav-sub-link is-active"\n'
            '                      href="/milk-quality/milk-per-cow"',
            before,
        )
        self.assertNotIn("nav-sub-nested", before[before.rindex("<a") : before.index(">\n                      Milk per Cow\n")])
        self.assertEqual(html.count(">\n                      Milk per Cow\n"), 1)
        self.assertEqual(group.count("is-active"), 0)
        self.assertIn('class="nav-sub is-open"', before[-800:])

    def test_sidebar_highlights_collections_not_milk_per_cow_on_collections(self):
        html = self._page("/milk-quality/collections")
        group, _ = self._milk_quality_menu(html)
        before = html[: html.index('<span class="nav-sub-label">Collections</span>')]
        self.assertIn(
            'class="nav-sub-link "\n                      href="/milk-quality/milk-per-cow"',
            before,
        )
        self.assertNotIn("Milk per Cow", group)
        self.assertIn(
            'class="nav-sub-link nav-sub-nested is-active"\n'
            '                          href="/milk-quality/collections"',
            group,
        )
        self.assertEqual(group.count("is-active"), 1)

    def test_saving_a_collection_reloads_the_milk_per_cow_table(self):
        result = self._run_table([_row("ALH", 1, scc=100, bactoscan=10)])
        self.assertTrue(result["reloadedAfterSave"])
        self.assertEqual(result["statusMessage"], "Saved 2 loads for Park Hall Farm.")
        self.assertEqual(result["statusClass"], "message ok")


if __name__ == "__main__":
    unittest.main()
