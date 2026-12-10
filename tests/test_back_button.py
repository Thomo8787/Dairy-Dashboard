"""The top bar Back button sits beside Refresh and starts hidden."""

from __future__ import annotations

import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="back-button-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.auth import create_user  # noqa: E402


class BackButtonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        create_user(
            email="back-button@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True, "perm_milk_quality": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "back-button@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def test_back_is_hidden_beside_refresh_until_there_is_history(self):
        for path in ("/", "/events/disease?farm=ALH&disease=MAST"):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200, path)
            html = page.get_data(as_text=True)
            back = html.find('id="topbarBack"')
            refresh = html.find('id="pwaRefresh"')
            self.assertGreater(back, 0, path)
            self.assertGreater(refresh, back, path)
            self.assertIn("nav-back.js", html)
            button = html[html.rfind("<button", 0, back) : html.find("</button>", back)]
            self.assertIn('class="topbar-back"', button)
            self.assertIn("hidden", button)
            self.assertIn(">Back<", button)

    def test_home_keeps_the_open_screen_on_the_address(self):
        home = self.client.get("/")
        html = home.get_data(as_text=True)
        self.assertIn('const SCREEN_PARAM = "screen"', html)
        self.assertIn("applyScreen(opening)", html)
        self.assertIn('data-home-screen="health"', html)
