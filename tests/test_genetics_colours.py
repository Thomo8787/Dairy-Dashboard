"""Genetics colour palettes are one shared row per table, not a browser setting."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from sqlalchemy import select

_fd, _DB_PATH = tempfile.mkstemp(prefix="genetics-colours-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.ahdb_bulls import list_bulls  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.database import AppSetting, get_session, init_db  # noqa: E402
from services.female_genomics import list_females  # noqa: E402
from services.genetics_colours import (  # noqa: E402
    BULL_COLOURS_KEY,
    FEMALE_COLOURS_KEY,
    load_colour_rules,
    normalise_colour_rules,
    save_colour_rules,
)


def _clear_colours() -> None:
    with get_session() as session:
        session.query(AppSetting).filter(
            AppSetting.key.in_([BULL_COLOURS_KEY, FEMALE_COLOURS_KEY])
        ).delete(synchronize_session=False)


class ColourRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="colours@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True, "perm_home": True},
        )
        create_user(
            email="colours-home@example.com",
            password="test-pass-123",
            permissions={"perm_home": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "colours@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302
        cls.home_client = dashboard.app.test_client()
        home_login = cls.home_client.post(
            "/login",
            data={"email": "colours-home@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert home_login.status_code == 302

    def setUp(self):
        _clear_colours()

    def test_missing_row_colours_nothing(self):
        with get_session() as session:
            self.assertEqual(load_colour_rules(session, BULL_COLOURS_KEY), {})
            self.assertEqual(load_colour_rules(session, FEMALE_COLOURS_KEY), {})
            self.assertEqual(list_bulls(session)["colour_rules"], {})
            self.assertEqual(list_females(session)["colour_rules"], {})
            self.assertEqual(list_females(session, embryo_only=True)["colour_rules"], {})

    def test_blank_and_invalid_rules_are_dropped(self):
        rules = normalise_colour_rules(
            {
                "milk_kg": {"direction": "high", "green": "", "red": ""},
                "pli": {"direction": "high", "green": "not-a-number", "red": "10"},
                "scc": {"direction": "low", "green": "", "red": ""},
                "fat%": {"direction": "low", "green": 1.5, "red": "0"},
                "bad key": {"direction": "high", "green": "1", "red": "2"},
                "rank": "high",
            }
        )
        self.assertEqual(
            rules,
            {
                "scc": {"direction": "low", "green": "", "red": ""},
                "fat%": {"direction": "low", "green": "1.5", "red": "0"},
            },
        )

    def test_corrupt_row_colours_nothing(self):
        with get_session() as session:
            session.add(AppSetting(key=BULL_COLOURS_KEY, value="not-json"))
        with get_session() as session:
            self.assertEqual(load_colour_rules(session, BULL_COLOURS_KEY), {})

    def test_bull_and_female_rows_stay_separate(self):
        bull = {"pli": {"direction": "high", "green": "200", "red": "0"}}
        female = {"fat%": {"direction": "low", "green": "1", "red": "3"}}
        with get_session() as session:
            save_colour_rules(session, BULL_COLOURS_KEY, bull)
        with get_session() as session:
            save_colour_rules(session, FEMALE_COLOURS_KEY, female)
        with get_session() as session:
            self.assertEqual(load_colour_rules(session, BULL_COLOURS_KEY), bull)
            self.assertEqual(load_colour_rules(session, FEMALE_COLOURS_KEY), female)
            self.assertEqual(list_bulls(session)["colour_rules"], bull)
            self.assertEqual(list_females(session)["colour_rules"], female)
            self.assertEqual(list_females(session, embryo_only=True)["colour_rules"], female)

    def test_put_saves_one_row_each_and_both_female_lists_read_it(self):
        bull = self.client.put(
            "/genetics/api/bull-search/colours",
            json={"pli": {"direction": "high", "green": "200", "red": "0"}},
        )
        self.assertEqual(bull.status_code, 200)
        self.assertEqual(
            bull.get_json()["colour_rules"],
            {"pli": {"direction": "high", "green": "200", "red": "0"}},
        )
        saved = self.client.put(
            "/genetics/api/females/colours",
            json={
                "milk_kg": {"direction": "high", "green": "", "red": ""},
                "scc": {"direction": "low", "green": "0", "red": "-10"},
            },
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(
            saved.get_json()["colour_rules"],
            {"scc": {"direction": "low", "green": "0", "red": "-10"}},
        )
        females = self.client.get("/genetics/api/females")
        calves = self.client.get("/genetics/api/embryo-calves")
        self.assertEqual(females.status_code, 200)
        self.assertEqual(calves.status_code, 200)
        self.assertEqual(females.get_json()["colour_rules"], saved.get_json()["colour_rules"])
        self.assertEqual(calves.get_json()["colour_rules"], saved.get_json()["colour_rules"])
        with get_session() as session:
            self.assertEqual(
                list_bulls(session)["colour_rules"],
                {"pli": {"direction": "high", "green": "200", "red": "0"}},
            )
            stored = session.scalars(
                select(AppSetting).where(
                    AppSetting.key.in_([BULL_COLOURS_KEY, FEMALE_COLOURS_KEY])
                )
            ).all()
        self.assertEqual({row.key for row in stored}, {BULL_COLOURS_KEY, FEMALE_COLOURS_KEY})

    def test_bad_body_does_not_wipe_a_saved_palette(self):
        kept = {"pli": {"direction": "high", "green": "5", "red": ""}}
        with get_session() as session:
            save_colour_rules(session, BULL_COLOURS_KEY, kept)
        rejected = self.client.put(
            "/genetics/api/bull-search/colours",
            data=json.dumps(["pli"]),
            content_type="application/json",
        )
        self.assertEqual(rejected.status_code, 400)
        with get_session() as session:
            self.assertEqual(load_colour_rules(session, BULL_COLOURS_KEY), kept)

    def test_colour_routes_require_genetics_permission(self):
        anon = dashboard.app.test_client()
        denied = anon.put("/genetics/api/females/colours", json={})
        self.assertEqual(denied.status_code, 401)
        forbidden = self.home_client.put("/genetics/api/bull-search/colours", json={})
        self.assertEqual(forbidden.status_code, 403)

    def test_pages_keep_the_colours_button_and_stop_using_local_storage(self):
        bull = self.client.get("/genetics/bull-search").get_data(as_text=True)
        females = self.client.get("/genetics/females").get_data(as_text=True)
        calves = self.client.get("/genetics/embryo-calves").get_data(as_text=True)
        script_response = self.client.get("/static/js/females.js")
        script = script_response.get_data(as_text=True)
        script_response.close()
        self.assertIn('id="colours-btn"', bull)
        self.assertIn('id="colours-btn"', females)
        self.assertIn('id="colours-btn"', calves)
        self.assertIn("/genetics/api/bull-search/colours", bull)
        self.assertIn("/genetics/api/females/colours", females)
        self.assertIn("/genetics/api/females/colours", calves)
        self.assertNotIn("genetics-bull-colours", bull)
        self.assertNotIn("genetics-female-colours", script)
        self.assertNotIn("COLOUR_STORAGE_KEY", script)
        self.assertIn("PAGE.coloursUrl", script)
        self.assertIn("localStorage.setItem(PAGE.storageKey", script)
