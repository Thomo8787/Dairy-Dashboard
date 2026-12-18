"""Edit implanted embryo searches Bull Search. Flush cards stay on Current bulls."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="implant-sire-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.ahdb_bulls import update_current_bulls  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.database import AhdbBull, EmbryoBatch, EmbryoImplant, get_session, init_db  # noqa: E402
from services.embryos import update_implant  # noqa: E402
from werkzeug.datastructures import ImmutableMultiDict  # noqa: E402


def _form(**overrides: str) -> dict[str, str]:
    form = {
        "recipient_id": "33314",
        "dam": "33293",
        "sire_1": "33293 Lorenzo",
        "sire_1_hbn": "",
        "sire_2": "",
        "sire_2_hbn": "",
        "implant_type": "fresh",
        "implant_date": "2026-12-01",
        "due_date": "",
        "pd_result": "",
        "outcome": "",
        "grade": "",
    }
    form.update(overrides)
    return form


class ImplantSireSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="implant-sire@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "implant-sire@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def setUp(self):
        init_db()
        with get_session() as session:
            session.query(EmbryoImplant).delete()
            session.query(EmbryoBatch).delete()
            session.query(AhdbBull).delete()
            session.add_all(
                [
                    AhdbBull(
                        list_type="genomic",
                        hbn="HB1",
                        bull_name="PEAK ALTASPRING",
                        bull_name_full="PEAK ALTASPRING",
                        rank=1,
                    ),
                    AhdbBull(
                        list_type="proven",
                        hbn="HB9",
                        bull_name="LORENZO",
                        bull_name_full="33293 LORENZO",
                        rank=2,
                    ),
                ]
            )
            session.flush()
            update_current_bulls(session, ["HB1"], [])
            batch = EmbryoBatch(
                kind="flush",
                dam="33293",
                sire_1="33293 Lorenzo",
                event_date=dt.date(2026, 12, 1),
                frozen_grade_1=0,
                frozen_grade_2=0,
                freeze_confirmed=False,
            )
            batch.implants.append(
                EmbryoImplant(
                    recipient_id="33314",
                    implant_date=dt.date(2026, 12, 1),
                    is_fresh=True,
                    due_date=dt.date(2027, 8, 27),
                )
            )
            session.add(batch)
            session.flush()
            self.implant_id = batch.implants[0].id

    def test_edit_page_searches_bull_search_instead_of_current_bulls(self):
        page = self.client.get(f"/genetics/recipients/{self.implant_id}/edit")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('name="sire_1"', html)
        self.assertIn('value="33293 Lorenzo"', html)
        self.assertIn("data-sire-input", html)
        self.assertIn("embryo_sire_picker.js", html)
        self.assertIn("/genetics/api/bull-search", html)
        self.assertNotIn('name="sire_1_hbn" required', html)
        self.assertNotIn("<select", html.split("Sire", 1)[1].split("Type", 1)[0])
        self.assertNotIn("not on current bulls", html)
        self.assertNotIn("Choose a current bull", html)

        flushes = self.client.get("/genetics/flushes").get_data(as_text=True)
        self.assertIn('<select name="sire_1_hbn"', flushes)
        self.assertIn("Choose a current bull", flushes)

    def test_a_typed_sire_and_a_bull_search_pick_can_be_saved(self):
        with get_session() as session:
            update_implant(session, self.implant_id, _form())
        with get_session() as session:
            batch = session.get(EmbryoImplant, self.implant_id).batch
            self.assertEqual(batch.sire_1, "33293 Lorenzo")
            self.assertIsNone(batch.sire_1_hbn)
            update_implant(
                session,
                self.implant_id,
                _form(sire_1="LORENZO", sire_1_hbn="HB9", sire_2="typed only"),
            )
        with get_session() as session:
            batch = session.get(EmbryoImplant, self.implant_id).batch
            self.assertEqual(batch.sire_1, "LORENZO")
            self.assertEqual(batch.sire_1_hbn, "HB9")
            self.assertEqual(batch.sire_2, "typed only")
            self.assertIsNone(batch.sire_2_hbn)

        saved = self.client.post(
            f"/genetics/recipients/{self.implant_id}/edit",
            data=_form(sire_1="33293 Lorenzo"),
            follow_redirects=True,
        )
        self.assertEqual(saved.status_code, 200)
        self.assertIn("Implanted embryo updated.", saved.get_data(as_text=True))

    def test_a_blank_grade_on_an_old_flush_still_saves_the_sire(self):
        """The recipients filter used to be posted as grade=all ahead of the blank embryo grade."""
        with get_session() as session:
            implant = session.get(EmbryoImplant, self.implant_id)
            implant.implant_date = dt.date(2026, 9, 25)
            implant.pd_result = "positive"
            implant.outcome = "in_calf"
            implant.grade = None
        page = self.client.get(
            f"/genetics/recipients/{self.implant_id}/edit?status=all&grade=all"
        )
        html = page.get_data(as_text=True)
        self.assertIn('name="list_grade" value="all"', html)
        self.assertIn('name="grade"', html)
        self.assertNotIn('name="grade" value="all"', html)
        fields = _form(
            implant_date="2026-09-25",
            pd_result="positive",
            outcome="in_calf",
            sire_1="33293 Lorenzo",
            grade="",
        )
        posted = ImmutableMultiDict(
            [("list_grade", "all"), ("status", "all"), ("grade", "all"), ("grade", "")]
            + [(key, value) for key, value in fields.items() if key != "grade"]
        )
        saved = self.client.post(
            f"/genetics/recipients/{self.implant_id}/edit",
            data=posted,
            follow_redirects=True,
        )
        self.assertEqual(saved.status_code, 200)
        body = saved.get_data(as_text=True)
        self.assertNotIn("must be a whole number", body)
        self.assertIn("Implanted embryo updated.", body)
        with get_session() as session:
            implant = session.get(EmbryoImplant, self.implant_id)
            self.assertIsNone(implant.grade)
            self.assertEqual(implant.batch.sire_1, "33293 Lorenzo")
            self.assertEqual(implant.pd_result, "positive")
            self.assertEqual(implant.outcome, "in_calf")
        with get_session() as session:
            fields = _form(
                implant_date="2026-09-25",
                pd_result="positive",
                outcome="in_calf",
                sire_1="PEAK ALTASPRING",
            )
            update_implant(
                session,
                self.implant_id,
                ImmutableMultiDict(
                    [("grade", "all"), ("grade", "")]
                    + [(key, value) for key, value in fields.items() if key != "grade"]
                ),
            )
        with get_session() as session:
            implant = session.get(EmbryoImplant, self.implant_id)
            self.assertIsNone(implant.grade)
            self.assertEqual(implant.batch.sire_1, "PEAK ALTASPRING")
