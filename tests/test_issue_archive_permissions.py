"""Archived Issues follow the same type permissions as the live list.

Milk Quality sees production keys. Events sees conception keys. A person
who can open both sees both. Farm limits are not applied here.
"""

from __future__ import annotations

import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="issue-archive-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.auth import create_user  # noqa: E402
from services.database import get_session, init_db  # noqa: E402
from services.issue_archive import (  # noqa: E402
    load_issue_archive,
    update_issue_archive,
    visible_archive_keys,
)

MILK_ALH = "ALH|scc|SCC"
MILK_BNK = "BNK|bactoscan|BactoScan"
FERTILITY_ALH = "ALH|farm_conception|Conception rate"
FERTILITY_SFR = "SFR|sire_conception|Bull"
# A sire archived under a farm is stored once, across all farms.
FERTILITY_SIRE = "Sire|sire_conception|Bull"
STORED = [MILK_ALH, MILK_BNK, FERTILITY_ALH, FERTILITY_SFR]


class VisibleArchiveKeyTests(unittest.TestCase):
    def test_each_permission_keeps_its_own_type(self):
        self.assertEqual(
            visible_archive_keys(STORED, milk=True, fertility=False),
            [MILK_ALH, MILK_BNK],
        )
        self.assertEqual(
            visible_archive_keys(STORED, milk=False, fertility=True),
            [FERTILITY_ALH, FERTILITY_SFR],
        )
        self.assertEqual(
            visible_archive_keys(STORED, milk=True, fertility=True),
            STORED,
        )
        self.assertEqual(
            visible_archive_keys(STORED, milk=False, fertility=False),
            [],
        )

    def test_technician_conception_is_a_fertility_issue(self):
        key = "COF|technician_conception|Vet"
        self.assertEqual(
            visible_archive_keys([key, MILK_ALH], milk=False, fertility=True),
            [key],
        )

    def test_health_issues_follow_events(self):
        scours = "Youngstock|ys_scours|Scours"
        mastitis = "ALH|mastitis|Mastitis"
        pneumonia = "Dairy calves|calf_pneumonia|Pneumonia"
        keys = [scours, mastitis, pneumonia, MILK_ALH]
        self.assertEqual(
            visible_archive_keys(keys, milk=False, fertility=True),
            [scours, mastitis, pneumonia],
        )
        self.assertEqual(
            visible_archive_keys(keys, milk=True, fertility=False),
            [MILK_ALH],
        )


class ArchiveApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="milk-issues@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_milk_quality": True},
            visible_farms="ALH",
        )
        create_user(
            email="fertility-issues@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
            visible_farms="SFR",
        )
        create_user(
            email="both-issues@example.com",
            password="test-pass-123",
            permissions={
                "perm_home": True,
                "perm_milk_quality": True,
                "perm_events": True,
            },
        )
        create_user(
            email="no-issues@example.com",
            password="test-pass-123",
            permissions={"perm_home": True},
        )
        with get_session() as db:
            update_issue_archive(db, key=MILK_ALH, archived=True)
            update_issue_archive(db, key=MILK_BNK, archived=True)
            update_issue_archive(db, key=FERTILITY_ALH, archived=True)
            update_issue_archive(db, key=FERTILITY_SFR, archived=True)

    def setUp(self):
        import app as dashboard

        self.dashboard = dashboard

    def _client(self, email: str):
        client = self.dashboard.app.test_client()
        response = client.post(
            "/login",
            data={"email": email, "password": "test-pass-123"},
        )
        self.assertEqual(response.status_code, 302)
        return client

    def test_archive_returns_only_the_allowed_issue_types(self):
        milk = self._client("milk-issues@example.com")
        fertility = self._client("fertility-issues@example.com")
        both = self._client("both-issues@example.com")

        self.assertEqual(milk.get("/home/api/issues-archive").get_json()["keys"], [MILK_ALH, MILK_BNK])
        self.assertEqual(
            fertility.get("/home/api/issues-archive").get_json()["keys"],
            [FERTILITY_ALH, FERTILITY_SIRE],
        )
        self.assertEqual(
            both.get("/home/api/issues-archive").get_json()["keys"],
            [MILK_ALH, MILK_BNK, FERTILITY_ALH, FERTILITY_SIRE],
        )

    def test_archive_response_does_not_apply_the_farm_limit(self):
        milk = self._client("milk-issues@example.com")
        keys = milk.get("/home/api/issues-archive").get_json()["keys"]
        self.assertIn(MILK_BNK, keys)

    def test_saving_returns_the_same_filtered_list_and_keeps_hidden_keys(self):
        milk = self._client("milk-issues@example.com")
        added = "ALH|collection|Collection"
        response = milk.post(
            "/home/api/issues-archive",
            json={"key": added, "archived": True},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["keys"], [MILK_ALH, MILK_BNK, added])
        with get_session() as db:
            stored = load_issue_archive(db)
        self.assertIn(FERTILITY_ALH, stored)
        self.assertIn(added, stored)

    def test_home_marks_the_issue_types_the_viewer_can_open(self):
        milk = self._client("milk-issues@example.com")
        page = milk.get("/")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('data-milk="1"', html)
        self.assertIn('data-fertility="0"', html)
        self.assertIn("if (herd ? !needs.fertility : !needs.milk) return;", html)

        fertility = self._client("fertility-issues@example.com")
        fertility_html = fertility.get("/").get_data(as_text=True)
        self.assertIn('data-milk="0"', fertility_html)
        self.assertIn('data-fertility="1"', fertility_html)

    def test_home_without_either_issue_permission_cannot_read_the_archive(self):
        client = self._client("no-issues@example.com")
        response = client.get("/home/api/issues-archive")
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
