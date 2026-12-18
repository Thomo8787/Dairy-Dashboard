"""A recipient already used for a flush cannot be implanted again until that use is finished or removed."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="recipient-reuse-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.ahdb_bulls import update_current_bulls  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.database import (  # noqa: E402
    AhdbBull,
    EmbryoBatch,
    EmbryoImplant,
    HerdInventory,
    get_session,
    init_db,
)
from services.embryos import (  # noqa: E402
    add_fresh_recipient,
    add_frozen_recipient,
    create_flush,
    delete_implant,
    save_flush_counts,
    save_frozen_counts,
)


def _freeze(session, batch_id: int, grade_1: int, grade_2: int = 0) -> None:
    save_flush_counts(
        session,
        batch_id,
        {"grade_1": str(grade_1), "grade_2": str(grade_2), "unfertilised": "0"},
    )
    save_frozen_counts(
        session,
        batch_id,
        {"frozen_grade_1": str(grade_1), "frozen_grade_2": str(grade_2)},
    )


class RecipientReuseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="recipient-reuse@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True, "perm_home": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "recipient-reuse@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def setUp(self):
        init_db()
        with get_session() as session:
            session.query(EmbryoImplant).delete()
            session.query(EmbryoBatch).delete()
            session.query(AhdbBull).delete()
            session.query(HerdInventory).delete()
            session.add_all(
                [
                    AhdbBull(
                        list_type="genomic",
                        hbn="HB-CHARISMA",
                        bull_name="DENOVO CHARISMA",
                        bull_name_full="DENOVO CHARISMA",
                        rank=1,
                    ),
                    AhdbBull(
                        list_type="genomic",
                        hbn="HB-DAYTRIP",
                        bull_name="BADGER SIEMERS DAY TRIP",
                        bull_name_full="BADGER SIEMERS DAY TRIP",
                        rank=2,
                    ),
                ]
            )
            session.add(HerdInventory(cow_id="34439", etag="UK161195234439", farm="ALH"))
            session.add(HerdInventory(cow_id="9102", etag="UK123456009102", farm="ALH"))
            session.flush()
            update_current_bulls(session, ["HB-CHARISMA", "HB-DAYTRIP"], [])
            flush = create_flush(
                session,
                {
                    "dam": "30833",
                    "sire_1": "DENOVO CHARISMA",
                    "sire_1_hbn": "HB-CHARISMA",
                    "sire_2": "BADGER SIEMERS DAY TRIP",
                    "sire_2_hbn": "HB-DAYTRIP",
                    "flush_date": "2026-12-01",
                },
            )
            _freeze(session, flush.id, 4)
            add_frozen_recipient(
                session,
                flush.id,
                {"recipient_id": "234439", "implant_date": "2026-12-18"},
            )
            other = create_flush(
                session,
                {
                    "dam": "4521",
                    "sire_1": "DENOVO CHARISMA",
                    "sire_1_hbn": "HB-CHARISMA",
                    "flush_date": "2026-12-10",
                },
            )
            _freeze(session, other.id, 2)
            self.flush_id = flush.id
            self.other_id = other.id
            self.implant_id = session.query(EmbryoImplant).filter_by(recipient_id="234439").one().id

    def _finish(self, *, outcome: str, pd_result: str, implant_date: dt.date) -> None:
        with get_session() as session:
            row = session.get(EmbryoImplant, self.implant_id)
            row.outcome = outcome or None
            row.pd_result = pd_result or None
            row.implant_date = implant_date

    def test_open_implant_on_the_same_flush_blocks_another_add(self):
        with get_session() as session:
            with self.assertRaisesRegex(ValueError, "already used") as caught:
                add_frozen_recipient(
                    session,
                    self.flush_id,
                    {"recipient_id": "234439", "implant_date": "2026-12-18"},
                )
        message = str(caught.exception)
        self.assertIn("flush 30833", message)
        self.assertIn("18 Dec 2026", message)
        self.assertIn("DENOVO CHARISMA or BADGER SIEMERS DAY TRIP", message)
        with get_session() as session:
            self.assertEqual(session.query(EmbryoImplant).filter_by(recipient_id="234439").count(), 1)

    def test_open_implant_on_any_flush_blocks_fresh_and_frozen(self):
        with get_session() as session:
            with self.assertRaisesRegex(ValueError, "flush 30833"):
                add_frozen_recipient(
                    session,
                    self.other_id,
                    {"recipient_id": "234439", "implant_date": "2026-12-19"},
                )
            with self.assertRaisesRegex(ValueError, "flush 30833"):
                add_fresh_recipient(session, self.other_id, {"recipient_id": "234439", "grade": "1"})

    def test_cow_id_and_ear_tag_count_as_the_same_recipient(self):
        with get_session() as session:
            with self.assertRaisesRegex(ValueError, "already used"):
                add_frozen_recipient(
                    session,
                    self.other_id,
                    {"recipient_id": "34439", "implant_date": "2026-12-19"},
                )
            with self.assertRaisesRegex(ValueError, "already used"):
                add_frozen_recipient(
                    session,
                    self.other_id,
                    {"recipient_id": "UK161195234439", "implant_date": "2026-12-19"},
                )

    def test_inventory_message_stays_when_the_recipient_is_blocked(self):
        frozen = self.client.get(
            "/genetics/api/recipient-inventory",
            query_string={"recipient_id": "234439", "implant_date": "2026-12-18"},
        )
        fresh = self.client.get(
            "/genetics/api/recipient-day",
            query_string={"batch_id": self.other_id, "recipient_id": "234439"},
        )
        self.assertEqual(frozen.status_code, 200)
        self.assertEqual(fresh.status_code, 200)
        frozen_body = frozen.get_json()
        fresh_body = fresh.get_json()
        self.assertTrue(frozen_body["blocked"])
        self.assertTrue(fresh_body["blocked"])
        self.assertTrue(frozen_body["found"])
        self.assertIn("Found in inventory by ear tag:", frozen_body["inventory"])
        self.assertIn("cow 34439", frozen_body["inventory"])
        self.assertIn("UK161195234439", frozen_body["inventory"])
        self.assertIn("Aston Lower Hall", frozen_body["inventory"])
        self.assertIn("flush 30833", frozen_body["message"])
        self.assertIn("flush 30833", fresh_body["message"])
        self.assertIn("Found in inventory by ear tag:", fresh_body["inventory"])

    def test_finished_implant_on_another_day_can_be_used_again(self):
        self._finish(outcome="empty", pd_result="negative", implant_date=dt.date(2026, 11, 1))
        with get_session() as session:
            add_frozen_recipient(
                session,
                self.other_id,
                {"recipient_id": "234439", "implant_date": "2026-12-18"},
            )
            self.assertEqual(session.query(EmbryoImplant).filter_by(recipient_id="234439").count(), 2)

    def test_in_calf_still_blocks(self):
        self._finish(outcome="in_calf", pd_result="positive", implant_date=dt.date(2026, 11, 1))
        with get_session() as session:
            with self.assertRaisesRegex(ValueError, "already used"):
                add_fresh_recipient(session, self.other_id, {"recipient_id": "34439"})

    def test_same_day_closed_implant_still_blocks(self):
        self._finish(outcome="calved", pd_result="positive", implant_date=dt.date(2026, 12, 18))
        with get_session() as session:
            with self.assertRaisesRegex(ValueError, "already used"):
                add_frozen_recipient(
                    session,
                    self.other_id,
                    {"recipient_id": "234439", "implant_date": "2026-12-18"},
                )

    def test_remove_frees_the_recipient(self):
        with get_session() as session:
            delete_implant(session, self.implant_id)
        with get_session() as session:
            add_frozen_recipient(
                session,
                self.flush_id,
                {"recipient_id": "234439", "implant_date": "2026-12-18"},
            )
            self.assertEqual(session.query(EmbryoImplant).filter_by(recipient_id="234439").count(), 1)

    def test_unused_recipient_still_adds_including_a_missing_inventory_animal(self):
        found = self.client.get(
            "/genetics/api/recipient-inventory",
            query_string={"recipient_id": "9102", "implant_date": "2026-12-18"},
        )
        missing = self.client.get(
            "/genetics/api/recipient-inventory",
            query_string={"recipient_id": "99999", "implant_date": "2026-12-18"},
        )
        self.assertFalse(found.get_json()["blocked"])
        self.assertTrue(found.get_json()["found"])
        self.assertIn("Found in inventory: cow 9102", found.get_json()["inventory"])
        self.assertFalse(missing.get_json()["blocked"])
        self.assertFalse(missing.get_json()["found"])
        self.assertEqual(
            missing.get_json()["inventory"],
            "No animal with ID or ear tag 99999 is in inventory.",
        )
        with get_session() as session:
            add_frozen_recipient(
                session,
                self.flush_id,
                {"recipient_id": "9102", "implant_date": "2026-12-18"},
            )
            add_fresh_recipient(session, self.other_id, {"recipient_id": "99999", "grade": "1"})
            recipients = {row.recipient_id for row in session.query(EmbryoImplant).all()}
        self.assertIn("9102", recipients)
        self.assertIn("99999", recipients)

    def test_server_post_rejects_the_duplicate_and_accepts_an_unused_recipient(self):
        rejected = self.client.post(
            "/genetics/frozen-stock",
            data={
                "action": "implant",
                "batch_id": str(self.flush_id),
                "recipient_id": "234439",
                "implant_date": "2026-12-18",
            },
            follow_redirects=True,
        )
        self.assertEqual(rejected.status_code, 200)
        rejected_html = rejected.get_data(as_text=True)
        self.assertIn("already used", rejected_html)
        self.assertIn("flush 30833", rejected_html)
        with get_session() as session:
            self.assertEqual(session.query(EmbryoImplant).filter_by(recipient_id="234439").count(), 1)

        accepted = self.client.post(
            "/genetics/frozen-stock",
            data={
                "action": "implant",
                "batch_id": str(self.flush_id),
                "recipient_id": "9102",
                "implant_date": "2026-12-18",
            },
            follow_redirects=True,
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertIn("9102", accepted.get_data(as_text=True))
        with get_session() as session:
            self.assertEqual(session.query(EmbryoImplant).filter_by(recipient_id="9102").count(), 1)

    def test_dialogs_can_show_the_warning_and_turn_add_off(self):
        frozen = self.client.get("/genetics/frozen-stock").get_data(as_text=True)
        fresh = self.client.get(f"/genetics/flushes/{self.other_id}").get_data(as_text=True)
        frozen_dialog = frozen.split('id="implantDialog"', 1)[1].split("</dialog>", 1)[0]
        self.assertIn('id="recipientHerd"', frozen_dialog)
        self.assertIn('id="recipientUsed"', frozen_dialog)
        self.assertIn("addButton.disabled = true", frozen)
        self.assertIn("if (addButton.disabled) event.preventDefault()", frozen)
        self.assertIn("/genetics/api/recipient-inventory", frozen)
        stylesheet = self.client.get("/static/css/embryos.css")
        self.assertEqual(stylesheet.status_code, 200)
        css = stylesheet.get_data(as_text=True)
        self.assertIn('.embryo-dialog button[type="submit"]:disabled', css)
        self.assertIn("background: #d5dbd7", css)
        self.assertIn("color: #6d7872", css)
        self.assertIn('id="recipientDay"', fresh)
        self.assertIn("addButton.disabled = true", fresh)
        self.assertIn("if (addButton.disabled) event.preventDefault()", fresh)
        self.assertIn("30833", frozen)
        self.assertIn("4521", frozen)


if __name__ == "__main__":
    unittest.main()
