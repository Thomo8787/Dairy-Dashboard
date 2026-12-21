"""Milk / cow tiles show energy-corrected milk from the same 7-day and 30-day windows."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="milk-ecm-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.database import init_db  # noqa: E402
from services.production_summary import (  # noqa: E402
    _build_ecm_chart,
    _bundle_for_days,
    energy_corrected_milk,
    get_production_summary,
)

_ROOT = Path(__file__).resolve().parents[1]
_WINDOW_END = dt.date(2026, 12, 20)


def _ecm(milk, fat, protein):
    return round(milk * (0.383 * fat + 0.242 * protein + 0.7832) / 3.1138, 1)


def _point(day: dt.date, *, milk=32.0, fat=4.10, protein=3.30, cows=400, collections=1):
    litres = None if milk is None else milk * cows
    return {
        "date": day.isoformat(),
        "volume_litres": litres,
        "litres": litres,
        "litres_per_cow": milk,
        "cows_in_milk": cows,
        "collection_count": collections,
        "butterfat_pct": fat,
        "protein_pct": protein,
        "bactoscan": 20,
        "scc": 120,
        "temp_c": 3.5,
    }


class EnergyCorrectedMilkTests(unittest.TestCase):
    def test_formula_matches_the_given_ecm_equation(self):
        self.assertEqual(energy_corrected_milk(32.5, 4.10, 3.30), _ecm(32.5, 4.10, 3.30))
        self.assertEqual(energy_corrected_milk(32.5, 4.0, 3.3), 32.5)

    def test_missing_fat_or_protein_leaves_ecm_empty(self):
        self.assertIsNone(energy_corrected_milk(32.5, None, 3.30))
        self.assertIsNone(energy_corrected_milk(32.5, 4.10, None))
        self.assertIsNone(energy_corrected_milk(None, 4.10, 3.30))
        self.assertIsNone(energy_corrected_milk(32.5, "x", 3.30))

    def test_seven_and_thirty_day_bundles_use_the_same_windows_as_milk(self):
        points = [
            _point(_WINDOW_END - dt.timedelta(days=offset), milk=30.0 + offset * 0.1)
            for offset in range(30)
        ]
        week = _bundle_for_days(points, 7, window_end=_WINDOW_END)
        month = _bundle_for_days(points, 30, window_end=_WINDOW_END)
        self.assertEqual(week["windows"]["ecm_per_cow"]["from"], week["windows"]["milk_per_cow"]["from"])
        self.assertEqual(week["windows"]["ecm_per_cow"]["to"], week["windows"]["milk_per_cow"]["to"])
        self.assertEqual(month["windows"]["ecm_per_cow"]["from"], month["windows"]["milk_per_cow"]["from"])
        self.assertEqual(
            week["ecm_per_cow"],
            _ecm(week["milk_per_cow"], week["butterfat_pct"], week["protein_pct"]),
        )
        self.assertEqual(
            month["ecm_per_cow"],
            _ecm(month["milk_per_cow"], month["butterfat_pct"], month["protein_pct"]),
        )

    def test_bundle_leaves_ecm_empty_when_fat_is_missing(self):
        points = [
            _point(_WINDOW_END - dt.timedelta(days=offset), fat=None)
            for offset in range(7)
        ]
        week = _bundle_for_days(points, 7, window_end=_WINDOW_END)
        self.assertIsNotNone(week["milk_per_cow"])
        self.assertIsNone(week["butterfat_pct"])
        self.assertIsNone(week["ecm_per_cow"])

    @patch("services.production_summary.average_days_in_milk_for_dates")
    @patch("services.production_summary.list_nml_results")
    def test_bnk_ecm_uses_the_two_collection_milk_figure(self, mock_nml, mock_ave):
        init_db()
        as_of = _WINDOW_END + dt.timedelta(days=1)
        points = [
            _point(_WINDOW_END - dt.timedelta(days=offset), milk=32.0, collections=2)
            for offset in range(30)
        ]
        # A short single load would pull milk per cow down if it counted.
        points[0] = _point(_WINDOW_END, milk=20.0, collections=1)
        mock_nml.return_value = {"trend": {"BNK": points}, "rows": []}
        mock_ave.return_value = {}
        payload = get_production_summary(as_of=as_of)
        bnk = next(row for row in payload["farms"] if row["farm"] == "BNK")
        self.assertEqual(bnk["d7"]["milk_per_cow"], 32.0)
        self.assertEqual(
            bnk["d7"]["ecm_per_cow"],
            _ecm(bnk["d7"]["milk_per_cow"], bnk["d7"]["butterfat_pct"], bnk["d7"]["protein_pct"]),
        )
        self.assertEqual(
            bnk["d30"]["ecm_per_cow"],
            _ecm(bnk["d30"]["milk_per_cow"], bnk["d30"]["butterfat_pct"], bnk["d30"]["protein_pct"]),
        )

    def test_daily_chart_uses_that_day_milk_fat_and_protein(self):
        points = [
            _point(_WINDOW_END - dt.timedelta(days=offset), milk=30.0 + offset * 0.1)
            for offset in range(3)
        ]
        chart = _build_ecm_chart({"ALH": points}, window_end=_WINDOW_END, days=3)
        self.assertEqual(chart["dates"][-1], _WINDOW_END.isoformat())
        self.assertEqual(chart["default_days"], 30)
        self.assertEqual(
            chart["series"]["ALH"],
            [
                _ecm(30.2, 4.10, 3.30),
                _ecm(30.1, 4.10, 3.30),
                _ecm(30.0, 4.10, 3.30),
            ],
        )

    def test_daily_chart_leaves_ecm_empty_when_fat_is_missing(self):
        points = [_point(_WINDOW_END, fat=None)]
        chart = _build_ecm_chart({"ALH": points}, window_end=_WINDOW_END, days=1)
        self.assertEqual(chart["series"]["ALH"], [None])

    def test_bnk_daily_ecm_skips_a_short_single_collection(self):
        points = [
            _point(_WINDOW_END - dt.timedelta(days=offset), milk=32.0, collections=2)
            for offset in range(7)
        ]
        points[0] = _point(_WINDOW_END, milk=20.0, collections=1, cows=400)
        chart = _build_ecm_chart({"BNK": points}, window_end=_WINDOW_END, days=7)
        self.assertIsNone(chart["series"]["BNK"][-1])
        self.assertEqual(chart["series"]["BNK"][-2], _ecm(32.0, 4.10, 3.30))


class MilkEcmHomeTileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        create_user(
            email="milk-ecm@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_milk_quality": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "milk-ecm@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def test_milk_tiles_put_milk_and_ecm_side_by_side(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertEqual(html.count('data-metric="milk_per_cow"'), 5)
        self.assertEqual(html.count('class="home-widget status-loading is-milk-ecm"'), 5)
        self.assertEqual(html.count('class="milk-ecm-pair"'), 10)
        self.assertEqual(html.count('class="milk-ecm-tag"'), 5)
        self.assertIn("d7.ecm_per_cow", html)
        self.assertIn("d30.ecm_per_cow", html)
        template = (_ROOT / "templates" / "home.html").read_text(encoding="utf-8")
        milk = template.split('data-metric="milk_per_cow"', 1)[1].split('data-metric="cows_in_milk"', 1)[0]
        self.assertIn('class="widget-kicker">Milk / cow</p>', milk)
        self.assertIn('class="widget-title"', milk)
        self.assertIn('class="widget-sub"', milk)
        self.assertEqual(milk.count('class="milk-ecm-half"'), 4)
        self.assertNotIn('class="milk-ecm-labels"', milk)
        self.assertNotIn(">Milk</span>", milk)
        self.assertIn('class="milk-ecm-tag"', milk)
        self.assertIn(">ECM</span>", milk)
        self.assertNotIn('class="widget-ecm"', milk)
        title = milk.split('class="widget-title"', 1)[1].split('class="widget-sub"', 1)[0]
        self.assertEqual(title.count('class="milk-ecm-half"'), 2)
        tag = milk.split('class="milk-ecm-tag"', 1)[1]
        self.assertIn(">ECM</span>", tag)
        self.assertNotIn(">Milk</span>", tag)
        self.assertIn('class="milk-ecm-hit milk-ecm-hit-milk"', milk)
        self.assertIn('class="milk-ecm-hit milk-ecm-hit-ecm"', milk)
        self.assertIn('href="#home-ecm-chart-card"', milk)
        self.assertIn('href="/milk-quality/milk-per-cow?farm=', html)
        styles = (_ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
        self.assertIn(
            ".home-production .home-widget.is-milk-ecm {\n"
            "  position: relative;\n"
            "  padding-left: 0;\n"
            "  padding-right: 0;\n"
            "}",
            styles,
        )
        self.assertIn(".home-production .milk-ecm-hit-milk", styles)
        self.assertIn(".home-production .milk-ecm-hit-ecm", styles)
        tag_css = styles.split(".home-production .milk-ecm-tag {\n  flex: 0 0 auto;", 1)[1].split("}", 1)[0]
        self.assertNotIn("position: absolute;", tag_css)
        self.assertIn("font-size: 0.72rem;", tag_css)
        self.assertNotIn("font-size: 0.8rem;", tag_css)
        self.assertIn("letter-spacing: 0.04em;", tag_css)
        self.assertIn("height: 1.05rem;", tag_css)
        self.assertIn(".home-production .home-widget {\n  justify-content: flex-start;\n}", styles)
        self.assertIn(".home-production .milk-ecm-half,\n.home-production .milk-ecm-tag span {", styles)
        self.assertNotIn(".home-production .milk-ecm-labels", styles)
        sub_css = styles.split(".home-production .home-widget .widget-sub,", 1)[1].split("}", 1)[0]
        self.assertIn("height: 1.05rem;", sub_css)
        kicker_css = styles.split(".home-widget .widget-kicker {", 1)[1].split("}", 1)[0]
        self.assertIn("letter-spacing: 0.04em;", kicker_css)
        self.assertIn("font-weight: 700;", kicker_css)

    def test_production_page_has_ecm_by_day_under_bactoscan(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("BactoScan last 7 days", html)
        self.assertIn(">ECM by day</h3>", html)
        self.assertLess(html.index('id="home-bactoscan-chart"'), html.index('id="home-ecm-chart"'))
        self.assertIn('id="home-ecm-from"', html)
        self.assertIn('id="home-ecm-to"', html)
        self.assertIn('type="range" id="home-ecm-from"', html)
        self.assertIn('type="range" id="home-ecm-to"', html)
        self.assertIn('id="home-ecm-chart-key"', html)
        self.assertIn("data.ecm_chart", html)
        self.assertNotIn('type="date" id="home-ecm-from"', html)
        self.assertIn("chartjs-plugin-zoom@2.2.0", html)
        template = (_ROOT / "templates" / "home.html").read_text(encoding="utf-8")
        self.assertIn('box.type = "checkbox"', template)
        self.assertIn("default_days", template)
        self.assertIn("pointRadius: 0", template)
        self.assertIn("formatEcmDateLabel", template)
        styles = (_ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
        self.assertIn(".home-ecm-chart-key-item", styles)
        self.assertIn(".home-ecm-date input[type=\"range\"]", styles)
        self.assertIn(".home-ecm-chart-wrap {\n  position: relative;\n  height: 240px;\n}", styles)

    def test_collections_page_puts_ecm_after_protein_and_urea_last(self):
        html = self.client.get("/milk-quality/collections").get_data(as_text=True)
        self.assertEqual(html.count('class="chart-card"'), 8)
        titles = [
            "Milk / cow (L)",
            "Butterfat (%)",
            "Protein (%)",
            "ECM / cow",
            "SCC (x1000/ml)",
            "BactoScan (x1000/ml)",
            "Milk temp (°C)",
            "Urea",
        ]
        positions = [html.index(f"<h3>{title}</h3>") for title in titles]
        self.assertEqual(positions, sorted(positions))
        self.assertLess(html.index('id="chart-protein"'), html.index('id="chart-ecm"'))
        self.assertLess(html.index('id="chart-temp"'), html.index('id="chart-urea"'))
        self.assertIn('["chart-ecm", "ecm_per_cow", "ECM / cow", "ECM / cow"]', html)
        self.assertIn("function energyCorrectedMilk", html)
        self.assertIn("0.383 * fatN + 0.242 * proteinN + 0.7832", html)
        self.assertIn('metric === "ecm_per_cow" ? ecmPoints(farm)', html)


if __name__ == "__main__":
    unittest.main()
