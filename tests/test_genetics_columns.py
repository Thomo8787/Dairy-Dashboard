"""Genetics column choices are one shared row per table, not a browser setting."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from sqlalchemy import select

_fd, _DB_PATH = tempfile.mkstemp(prefix="genetics-columns-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.ahdb_bulls import list_bulls  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.database import AhdbBull, AppSetting, get_session, init_db  # noqa: E402
from services.female_genomics import list_females  # noqa: E402
from services.genetics_columns import (  # noqa: E402
    BULL_COLUMNS_KEY,
    FEMALE_COLUMNS_KEY,
    claim_column_keys,
    load_column_keys,
    normalise_column_keys,
    save_column_keys,
)


def _clear_columns() -> None:
    with get_session() as session:
        session.query(AppSetting).filter(
            AppSetting.key.in_([BULL_COLUMNS_KEY, FEMALE_COLUMNS_KEY])
        ).delete(synchronize_session=False)


def _seed_bulls() -> None:
    with get_session() as session:
        if session.query(AhdbBull).count():
            return
        session.add_all(
            [
                AhdbBull(list_type="genomic", hbn="100", bull_name="Genomic bull", pli=100),
                AhdbBull(list_type="proven", hbn="200", bull_name="Proven bull", pli=200),
            ]
        )


class ColumnKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="columns@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True, "perm_home": True},
        )
        create_user(
            email="columns-other@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True, "perm_home": True},
        )
        create_user(
            email="columns-home@example.com",
            password="test-pass-123",
            permissions={"perm_home": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "columns@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302
        cls.other_client = dashboard.app.test_client()
        other_login = cls.other_client.post(
            "/login",
            data={"email": "columns-other@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert other_login.status_code == 302
        cls.home_client = dashboard.app.test_client()
        home_login = cls.home_client.post(
            "/login",
            data={"email": "columns-home@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert home_login.status_code == 302

    def setUp(self):
        _clear_columns()
        _seed_bulls()

    def test_missing_row_leaves_columns_unset(self):
        with get_session() as session:
            self.assertIsNone(load_column_keys(session, BULL_COLUMNS_KEY))
            self.assertIsNone(load_column_keys(session, FEMALE_COLUMNS_KEY))
            self.assertIsNone(list_bulls(session)["column_keys"])
            self.assertIsNone(list_females(session)["column_keys"])
            self.assertIsNone(list_females(session, embryo_only=True)["column_keys"])

    def test_blank_and_invalid_keys_are_dropped(self):
        keys = normalise_column_keys(
            ["pli", "", "fat%", "bad key", "pli", 12, "scc", "milk_kg"]
        )
        self.assertEqual(keys, ["pli", "fat%", "scc", "milk_kg"])

    def test_corrupt_row_leaves_columns_unset(self):
        with get_session() as session:
            session.add(AppSetting(key=BULL_COLUMNS_KEY, value="not-json"))
        with get_session() as session:
            self.assertIsNone(load_column_keys(session, BULL_COLUMNS_KEY))

    def test_bull_and_female_rows_stay_separate(self):
        bull = ["pli", "milk_kg"]
        female = ["fat%", "scc"]
        with get_session() as session:
            save_column_keys(session, BULL_COLUMNS_KEY, bull)
        with get_session() as session:
            save_column_keys(session, FEMALE_COLUMNS_KEY, female)
        with get_session() as session:
            self.assertEqual(load_column_keys(session, BULL_COLUMNS_KEY), bull)
            self.assertEqual(load_column_keys(session, FEMALE_COLUMNS_KEY), female)
            self.assertEqual(list_bulls(session)["column_keys"], bull)
            self.assertEqual(list_females(session)["column_keys"], female)
            self.assertEqual(list_females(session, embryo_only=True)["column_keys"], female)

    def test_put_saves_one_row_each_and_a_second_login_reads_it(self):
        bull = self.client.put(
            "/genetics/api/bull-search/columns",
            json=["pli", "custom_index", "milk_kg"],
        )
        self.assertEqual(bull.status_code, 200)
        self.assertEqual(
            bull.get_json()["column_keys"],
            ["pli", "custom_index", "milk_kg"],
        )
        saved = self.client.put(
            "/genetics/api/females/columns",
            json=["milk_kg", "scc", "fat%"],
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.get_json()["column_keys"], ["milk_kg", "scc", "fat%"])

        other_bulls = self.other_client.get("/genetics/api/bull-search")
        other_females = self.other_client.get("/genetics/api/females")
        other_calves = self.other_client.get("/genetics/api/embryo-calves")
        self.assertEqual(other_bulls.status_code, 200)
        self.assertEqual(other_females.status_code, 200)
        self.assertEqual(other_calves.status_code, 200)
        self.assertEqual(
            other_bulls.get_json()["column_keys"],
            ["pli", "custom_index", "milk_kg"],
        )
        self.assertEqual(other_females.get_json()["column_keys"], ["milk_kg", "scc", "fat%"])
        self.assertEqual(other_calves.get_json()["column_keys"], ["milk_kg", "scc", "fat%"])
        with get_session() as session:
            stored = session.scalars(
                select(AppSetting).where(
                    AppSetting.key.in_([BULL_COLUMNS_KEY, FEMALE_COLUMNS_KEY])
                )
            ).all()
        self.assertEqual({row.key for row in stored}, {BULL_COLUMNS_KEY, FEMALE_COLUMNS_KEY})

    def test_empty_female_list_is_kept(self):
        saved = self.client.put("/genetics/api/females/columns", json=[])
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.get_json()["column_keys"], [])
        with get_session() as session:
            self.assertEqual(load_column_keys(session, FEMALE_COLUMNS_KEY), [])
            self.assertEqual(list_females(session)["column_keys"], [])

    def test_bad_body_does_not_wipe_saved_columns(self):
        kept = ["pli", "rank"]
        with get_session() as session:
            save_column_keys(session, BULL_COLUMNS_KEY, kept)
        rejected = self.client.put(
            "/genetics/api/bull-search/columns",
            data=json.dumps({"pli": True}),
            content_type="application/json",
        )
        self.assertEqual(rejected.status_code, 400)
        with get_session() as session:
            self.assertEqual(load_column_keys(session, BULL_COLUMNS_KEY), kept)

    def test_post_uses_the_first_browser_as_the_shared_default(self):
        bull = self.client.post(
            "/genetics/api/bull-search/columns",
            json=["scc", "milk_kg", "not a key"],
        )
        self.assertEqual(bull.status_code, 200)
        self.assertEqual(bull.get_json()["column_keys"], ["scc", "milk_kg"])
        females = self.client.post(
            "/genetics/api/females/columns",
            json=["fat%", "scc"],
        )
        self.assertEqual(females.status_code, 200)
        self.assertEqual(females.get_json()["column_keys"], ["fat%", "scc"])
        later_bull = self.other_client.post(
            "/genetics/api/bull-search/columns",
            json=["rank", "pli"],
        )
        later_females = self.other_client.post(
            "/genetics/api/females/columns",
            json=["milk_kg"],
        )
        self.assertEqual(later_bull.get_json()["column_keys"], ["scc", "milk_kg"])
        self.assertEqual(later_females.get_json()["column_keys"], ["fat%", "scc"])
        seen_bulls = self.other_client.get("/genetics/api/bull-search")
        seen_females = self.other_client.get("/genetics/api/females")
        seen_calves = self.other_client.get("/genetics/api/embryo-calves")
        self.assertEqual(seen_bulls.get_json()["column_keys"], ["scc", "milk_kg"])
        self.assertEqual(seen_females.get_json()["column_keys"], ["fat%", "scc"])
        self.assertEqual(seen_calves.get_json()["column_keys"], ["fat%", "scc"])

    def test_post_leaves_an_existing_set_in_place(self):
        with get_session() as session:
            save_column_keys(session, BULL_COLUMNS_KEY, ["pli", "rank"])
        posted = self.client.post("/genetics/api/bull-search/columns", json=["scc"])
        self.assertEqual(posted.status_code, 200)
        self.assertEqual(posted.get_json()["column_keys"], ["pli", "rank"])
        with get_session() as session:
            self.assertEqual(load_column_keys(session, BULL_COLUMNS_KEY), ["pli", "rank"])
            self.assertEqual(
                claim_column_keys(session, FEMALE_COLUMNS_KEY, ["fat%"]),
                ["fat%"],
            )
            self.assertEqual(
                claim_column_keys(session, FEMALE_COLUMNS_KEY, ["scc"]),
                ["fat%"],
            )

    def test_put_still_replaces_the_shared_set(self):
        self.client.post("/genetics/api/bull-search/columns", json=["scc"])
        replaced = self.other_client.put(
            "/genetics/api/bull-search/columns",
            json=["milk_kg", "pli"],
        )
        self.assertEqual(replaced.status_code, 200)
        self.assertEqual(replaced.get_json()["column_keys"], ["milk_kg", "pli"])
        with get_session() as session:
            self.assertEqual(load_column_keys(session, BULL_COLUMNS_KEY), ["milk_kg", "pli"])

    def test_column_routes_require_genetics_permission(self):
        anon = dashboard.app.test_client()
        denied = anon.put("/genetics/api/females/columns", json=["scc"])
        self.assertEqual(denied.status_code, 401)
        denied_post = anon.post("/genetics/api/bull-search/columns", json=["pli"])
        self.assertEqual(denied_post.status_code, 401)
        forbidden = self.home_client.put("/genetics/api/bull-search/columns", json=["pli"])
        self.assertEqual(forbidden.status_code, 403)
        forbidden_post = self.home_client.post("/genetics/api/females/columns", json=["scc"])
        self.assertEqual(forbidden_post.status_code, 403)

    def test_pages_post_saved_browser_columns_when_the_server_has_none(self):
        bull = self.client.get("/genetics/bull-search").get_data(as_text=True)
        females = self.client.get("/genetics/females").get_data(as_text=True)
        calves = self.client.get("/genetics/embryo-calves").get_data(as_text=True)
        script_response = self.client.get("/static/js/females.js")
        script = script_response.get_data(as_text=True)
        script_response.close()
        self.assertIn('id="columns-btn"', bull)
        self.assertIn('id="columns-btn"', females)
        self.assertIn('id="columns-btn"', calves)
        self.assertIn("/genetics/api/bull-search/columns", bull)
        self.assertIn("/genetics/api/females/columns", females)
        self.assertIn("/genetics/api/females/columns", calves)
        self.assertIn('localStorage.getItem("genetics-bull-columns")', bull)
        self.assertIn('method: "POST"', bull)
        self.assertIn('localStorage.getItem("genetics-female-columns")', script)
        self.assertIn('method: "POST"', script)
        self.assertIn('method: "PUT"', script)
        self.assertNotIn("localStorage.setItem", script)
        self.assertIn("PAGE.columnsUrl", script)
        self.assertIn("column_keys", script)
        self.assertIn("Array.isArray(data.column_keys)", bull)
        self.assertIn("Array.isArray(data.column_keys)", script)
