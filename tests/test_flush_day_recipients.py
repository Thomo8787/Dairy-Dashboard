"""Flush day shows Recipients only after counts with a grade 1 or grade 2 embryo."""

from __future__ import annotations

import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="flush-day-recipients-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.ahdb_bulls import update_current_bulls  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.database import AhdbBull, EmbryoBatch, EmbryoImplant, get_session, init_db  # noqa: E402
from services.embryos import create_flush  # noqa: E402


def _page(html: str) -> str:
    return html.split('<div class="embryo-page">', 1)[1]


class FlushDayRecipientsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="flush-day-recipients@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True, "perm_home": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "flush-day-recipients@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def setUp(self):
        init_db()
        with get_session() as session:
            session.query(EmbryoImplant).delete()
            session.query(EmbryoBatch).delete()
            session.query(AhdbBull).delete()
            session.add(
                AhdbBull(
                    list_type="genomic",
                    hbn="HB1",
                    bull_name="PEAK ALTASPRING",
                    bull_name_full="PEAK ALTASPRING",
                    rank=1,
                )
            )
            session.flush()
            update_current_bulls(session, ["HB1"], [])
            batch = create_flush(
                session,
                {
                    "dam": "1856",
                    "sire_1": "PEAK ALTASPRING",
                    "sire_1_hbn": "HB1",
                    "flush_date": "2026-12-18",
                },
            )
            self.batch_id = batch.id

    def _get_day(self, query: str = "") -> str:
        response = self.client.get(f"/genetics/flushes/{self.batch_id}{query}")
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def _save_counts(self, grade_1: str, grade_2: str, unfertilised: str) -> str:
        response = self.client.post(
            f"/genetics/flushes/{self.batch_id}",
            data={
                "action": "counts",
                "grade_1": grade_1,
                "grade_2": grade_2,
                "unfertilised": unfertilised,
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def _add_recipient(self, recipient_id: str, grade: str = "1"):
        return self.client.post(
            f"/genetics/flushes/{self.batch_id}",
            data={
                "action": "recipient",
                "recipient_id": recipient_id,
                "grade": grade,
            },
            follow_redirects=False,
        )

    def test_recipients_hidden_before_counts_are_saved(self):
        html = _page(self._get_day())
        self.assertIn("Save counts", html)
        self.assertNotIn("<h2>Recipients</h2>", html)
        self.assertNotIn("Add recipient", html)
        self.assertNotIn("All embryos Implanted", html)

    def test_recipients_hidden_when_no_grade_1_or_grade_2(self):
        html = _page(self._save_counts("0", "0", "5"))
        self.assertIn('name="grade_1"', html)
        self.assertIn('value="0"', html)
        self.assertIn('value="5"', html)
        self.assertNotIn("<h2>Recipients</h2>", html)
        self.assertNotIn("Add recipient", html)
        self.assertNotIn("No recipients yet.", html)
        self.assertNotIn("All embryos Implanted", html)

    def test_recipients_shown_after_save_counts_with_grade_1_or_2(self):
        html = _page(self._save_counts("1", "1", "0"))
        self.assertIn("<h2>Recipients</h2>", html)
        self.assertIn("Add recipient", html)
        self.assertIn("No recipients yet.", html)
        self.assertIn("0 implanted fresh of 2 grade 1 and grade 2", html)
        self.assertNotIn('id="implantedDialog"', html.split("<h2>Recipients</h2>", 1)[0])
        dialog = self._get_day()
        self.assertIn('id="implantedDialog"', dialog)
        self.assertNotRegex(dialog, r'id="implantedDialog"[^>]*\sopen')

    def test_popup_opens_when_all_embryos_are_implanted(self):
        self._save_counts("1", "1", "0")
        first = self._add_recipient("9001", "1")
        self.assertEqual(first.status_code, 302)
        self.assertIn("add=1", first.headers["Location"])
        mid = self._get_day("?add=1")
        self.assertIn("<h2>Recipients</h2>", mid)
        self.assertIn("9001", mid)
        self.assertRegex(mid, r'id="recipDialog"[^>]*\sopen')
        self.assertNotRegex(mid, r'id="implantedDialog"[^>]*\sopen')

        last = self._add_recipient("9002", "2")
        self.assertEqual(last.status_code, 302)
        self.assertIn("add=1", last.headers["Location"])
        done = self.client.get(last.headers["Location"])
        self.assertEqual(done.status_code, 200)
        html = done.get_data(as_text=True)
        self.assertIn("<h2>Recipients</h2>", html)
        self.assertIn("2 implanted fresh of 2 grade 1 and grade 2", html)
        self.assertRegex(html, r'id="implantedDialog"[^>]*\sopen')
        self.assertIn("All embryos Implanted", html)
        self.assertIn(">Save</a>", html)
        self.assertIn(">Back</button>", html)
        self.assertNotRegex(html, r'id="recipDialog"[^>]*\sopen')
        self.assertIn('href="/genetics/flushes"', html)


if __name__ == "__main__":
    unittest.main()
