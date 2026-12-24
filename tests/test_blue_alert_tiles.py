"""A user setup checkbox draws Home alert tiles in blue instead of red."""

from __future__ import annotations

import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="blue-alert-tiles-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

import app as dashboard  # noqa: E402
from services.auth import create_user, get_user_by_email  # noqa: E402
from services.database import init_db  # noqa: E402

_CSS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "css", "app.css")
_DISPLAY_CSS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "static",
    "css",
    "display.css",
)


class BlueAlertTilesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
        import services.database as database

        if database._engine is not None:
            database._engine.dispose()
        database._engine = None
        database._SessionLocal = None
        init_db()
        cls.admin = create_user(
            email="blue-alert-admin@example.com",
            password="test-pass-123",
            is_admin=True,
        )
        cls.off_user = create_user(
            email="blue-alert-off@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_milk_quality": True},
        )
        cls.on_user = create_user(
            email="blue-alert-on@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_milk_quality": True},
            blue_alert_tiles=True,
        )

    def _login(self, email: str):
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        return client

    def test_new_users_keep_the_setting_off(self):
        self.assertFalse(self.off_user.blue_alert_tiles)
        self.assertFalse(self.admin.blue_alert_tiles)
        self.assertTrue(self.on_user.blue_alert_tiles)

    def test_user_setup_lists_the_checkbox_unchecked_by_default(self):
        client = self._login("blue-alert-admin@example.com")
        html = client.get("/users").get_data(as_text=True)
        create = html.split("<h2>Existing users</h2>", 1)[0]
        self.assertIn('name="blue_alert_tiles"', create)
        self.assertIn("Show alert tiles in blue", create)
        self.assertNotIn('name="blue_alert_tiles" value="1" checked', create)
        self.assertIn("Show alert tiles in blue", html.split("<h2>Existing users</h2>", 1)[1])

    def test_saving_the_checkbox_persists_for_that_user_only(self):
        client = self._login("blue-alert-admin@example.com")
        created = client.post(
            "/users/create",
            data={
                "email": "blue-alert-created@example.com",
                "password": "test-pass-123",
                "perm_home": "1",
                "perm_milk_quality": "1",
                "blue_alert_tiles": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(created.status_code, 200)
        account = get_user_by_email("blue-alert-created@example.com")
        self.assertIsNotNone(account)
        self.assertTrue(account.blue_alert_tiles)
        other = get_user_by_email("blue-alert-off@example.com")
        self.assertFalse(other.blue_alert_tiles)

        updated = client.post(
            f"/users/{account.id}/update",
            data={
                "email": "blue-alert-created@example.com",
                "is_active": "1",
                "perm_home": "1",
                "perm_milk_quality": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(updated.status_code, 200)
        account = get_user_by_email("blue-alert-created@example.com")
        self.assertFalse(account.blue_alert_tiles)

    def test_home_uses_the_blue_class_only_when_the_setting_is_on(self):
        off_html = self._login("blue-alert-off@example.com").get("/").get_data(as_text=True)
        on_html = self._login("blue-alert-on@example.com").get("/").get_data(as_text=True)
        self.assertNotIn('class="alert-tiles-blue"', off_html)
        self.assertIn('class="alert-tiles-blue"', on_html)
        self.assertIn('data-metric="bactoscan"', on_html)
        self.assertIn('data-metric="scc"', on_html)

    def test_css_draws_alert_tiles_blue_when_the_setting_is_on(self):
        with open(_CSS, encoding="utf-8") as handle:
            css = handle.read()
        self.assertIn(".home-widget.status-red {", css)
        self.assertIn("background: #fef2f2;", css.split(".home-widget.status-red {", 1)[1].split("}", 1)[0])
        blue = css.split("body.alert-tiles-blue .home-widget.status-red {", 1)[1].split("}", 1)[0]
        self.assertIn("background: #eff6ff;", blue)
        self.assertIn("border-color: #93c5fd;", blue)
        self.assertIn("body.alert-tiles-blue .home-widget.status-red .widget-title { color: #1e3a8a; }", css)
        self.assertIn("body.alert-tiles-blue .home-widget.status-red .widget-kicker { color: #1d4ed8; }", css)
        with open(_DISPLAY_CSS, encoding="utf-8") as handle:
            display = handle.read()
        self.assertIn("body.alert-tiles-blue .room-metric.status-red {", display)


if __name__ == "__main__":
    unittest.main()
