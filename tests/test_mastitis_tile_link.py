"""Health mastitis tiles open Disease with that farm and Mastitis (all)."""

from __future__ import annotations

import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="mastitis-tile-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.auth import create_user  # noqa: E402

FARMS = ("ALH", "BNK", "SFR", "PRK", "COF")


class MastitisTileLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        create_user(
            email="mastitis-tile@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "mastitis-tile@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def test_each_farm_mastitis_tile_links_to_mastitis_all(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        html = home.get_data(as_text=True)
        for farm in FARMS:
            self.assertIn(
                f'/events/disease?farm={farm}&amp;disease=MAST',
                html,
            )
            self.assertIn(f'aria-label="{farm} cow Mastitis"', html)

    def test_disease_page_selects_mastitis_all_and_keeps_other_defaults(self):
        page = self.client.get("/events/disease?farm=SFR&disease=MAST")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('<option value="MAST" selected>Mastitis (all)</option>', html)
        self.assertIn('<option value="">All diseases</option>', html)
        self.assertIn('<option value="LAME">Lameness</option>', html)
        self.assertIn('<option value="MAST_ABX">Mastitis - Abx</option>', html)
        self.assertNotIn('<option value="MAST_ABX" selected>', html)
        # Stock group stays on the disease page default: Dairy on, the others off.
        self.assertIn(">Stock group<", html)
        self.assertIn('data-value="dairy"\n              aria-pressed="true"', html)
        self.assertIn('data-value="calves"\n              aria-pressed="false"', html)
        self.assertIn('data-value="youngstock"\n              aria-pressed="false"', html)
        self.assertIn('data-value="beef"\n              aria-pressed="false"', html)
        self.assertIn('<option value="">Any</option>', html)

    def test_lowercase_disease_code_still_selects_mastitis_all(self):
        page = self.client.get("/events/disease?farm=ALH&disease=mast")
        html = page.get_data(as_text=True)
        self.assertIn('<option value="MAST" selected>Mastitis (all)</option>', html)

    def test_mastitis_all_chart_labels_uddermint_and_abx(self):
        page = self.client.get("/events/disease?farm=COF&disease=MAST&stock=dairy")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("const splitMastitis = Boolean(data.mastitis_split);", html)
        self.assertIn('label: "Mastitis - Uddermint"', html)
        self.assertIn('label: "Mastitis - Abx"', html)
        # Other diseases keep the single farm-coloured series.
        self.assertIn("backgroundColor: FARM_COLORS[farm] || \"#888\"", html)

    def test_missing_or_unknown_disease_stays_on_all_diseases(self):
        for path in (
            "/events/disease",
            "/events/disease?farm=BNK",
            "/events/disease?farm=BNK&disease=NOT_A_DISEASE",
        ):
            html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn('selected>Mastitis (all)', html)
            self.assertIn('<option value="MAST">Mastitis (all)</option>', html)


if __name__ == "__main__":
    unittest.main()
