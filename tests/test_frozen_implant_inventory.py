"""Frozen implants look the recipient up in herd inventory, the same way a fresh implant does."""

from __future__ import annotations

import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="frozen-implant-inventory-", suffix=".sqlite")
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
    create_stock,
    recipient_inventory_status,
    save_flush_counts,
    save_frozen_counts,
)


class FrozenImplantInventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="frozen-implant-inventory@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True, "perm_home": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "frozen-implant-inventory@example.com", "password": "test-pass-123"},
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
            session.add(
                AhdbBull(
                    list_type="genomic",
                    hbn="HB1",
                    bull_name="PEAK ALTASPRING",
                    bull_name_full="PEAK ALTASPRING",
                    rank=1,
                )
            )
            session.add(HerdInventory(cow_id="34472", etag="UK12345634472", farm="ALH"))
            session.flush()
            update_current_bulls(session, ["HB1"], [])
            flush = create_flush(
                session,
                {
                    "dam": "1856",
                    "sire_1": "PEAK ALTASPRING",
                    "sire_1_hbn": "HB1",
                    "flush_date": "2026-12-18",
                },
            )
            save_flush_counts(
                session,
                flush.id,
                {"grade_1": "2", "grade_2": "0", "unfertilised": "0"},
            )
            save_frozen_counts(
                session,
                flush.id,
                {"frozen_grade_1": "2", "frozen_grade_2": "0"},
            )
            create_stock(
                session,
                {
                    "kind": "purchased",
                    "dam": "33390",
                    "sire_1": "PEAK ALTASPRING",
                    "sire_1_hbn": "HB1",
                    "sire_2": "",
                    "sire_2_hbn": "",
                    "grade_1": "1",
                    "grade_2": "0",
                    "event_date": "2026-12-01",
                    "note": "",
                },
            )
            self.flush_id = flush.id
            batch = session.query(EmbryoBatch).filter_by(kind="purchased", dam="33390").one()
            self.stock_id = batch.id

    def test_inventory_lookup_matches_fresh_and_frozen_the_same_way(self):
        with get_session() as session:
            found = recipient_inventory_status(session, "34472")
            by_tag = recipient_inventory_status(session, "UK12345634472")
            missing = recipient_inventory_status(session, "99999")
        self.assertTrue(found["found"])
        self.assertIn("Found in inventory: cow 34472", found["message"])
        self.assertIn("ear tag UK12345634472", found["message"])
        self.assertTrue(by_tag["found"])
        self.assertIn("Found in inventory by ear tag:", by_tag["message"])
        self.assertFalse(missing["found"])
        self.assertEqual(missing["message"], "No animal with ID or ear tag 99999 is in inventory.")

    def test_fresh_and_frozen_lookups_use_the_same_inventory_messages(self):
        fresh = self.client.get(
            "/genetics/api/recipient-day",
            query_string={"batch_id": self.flush_id, "recipient_id": "34472"},
        )
        frozen = self.client.get(
            "/genetics/api/recipient-inventory",
            query_string={"recipient_id": "34472"},
        )
        missing_fresh = self.client.get(
            "/genetics/api/recipient-day",
            query_string={"batch_id": self.flush_id, "recipient_id": "99999"},
        )
        missing_frozen = self.client.get(
            "/genetics/api/recipient-inventory",
            query_string={"recipient_id": "99999"},
        )
        self.assertEqual(fresh.status_code, 200)
        self.assertEqual(frozen.status_code, 200)
        self.assertEqual(fresh.get_json()["found"], frozen.get_json()["found"])
        self.assertEqual(fresh.get_json()["inventory"], frozen.get_json()["inventory"])
        self.assertTrue(frozen.get_json()["found"])
        self.assertFalse(missing_frozen.get_json()["found"])
        self.assertEqual(missing_fresh.get_json()["inventory"], missing_frozen.get_json()["inventory"])
        self.assertFalse(missing_fresh.get_json()["blocked"])
        self.assertFalse(fresh.get_json()["blocked"])

    def test_missing_inventory_does_not_block_fresh_or_frozen_add(self):
        with get_session() as session:
            add_fresh_recipient(session, self.flush_id, {"recipient_id": "99999", "grade": "1"})
            add_frozen_recipient(
                session,
                self.stock_id,
                {"recipient_id": "88888", "implant_date": "2026-12-18"},
            )
            implants = session.query(EmbryoImplant).all()
        recipients = {(row.recipient_id, bool(row.is_fresh)) for row in implants}
        self.assertIn(("99999", True), recipients)
        self.assertIn(("88888", False), recipients)

    def test_frozen_implant_dialog_checks_inventory_like_flush_day(self):
        frozen_page = self.client.get("/genetics/frozen-stock")
        flush_page = self.client.get(f"/genetics/flushes/{self.flush_id}")
        self.assertEqual(frozen_page.status_code, 200)
        self.assertEqual(flush_page.status_code, 200)
        frozen_html = frozen_page.get_data(as_text=True)
        flush_html = flush_page.get_data(as_text=True)
        self.assertIn('id="recipientHerd"', flush_html)
        self.assertIn('id="recipientHerd"', frozen_html)
        self.assertIn("/genetics/api/recipient-day", flush_html)
        self.assertIn("/genetics/api/recipient-inventory", frozen_html)
        self.assertIn("recipient-herd is-found", frozen_html)
        self.assertIn("recipient-herd is-missing", frozen_html)
        dialog = frozen_html.split('id="implantDialog"', 1)[1].split("</dialog>", 1)[0]
        self.assertIn("Recipient ID", dialog)
        self.assertIn('id="recipientHerd"', dialog)
        self.assertIn(">Add</button>", dialog)
        self.assertIn(">Close</button>", dialog)
        self.assertNotIn("autofocus", dialog)

    def test_after_add_the_frozen_dialog_focuses_recipient_id(self):
        added = self.client.post(
            "/genetics/frozen-stock",
            data={
                "action": "implant",
                "batch_id": str(self.stock_id),
                "recipient_id": "34472",
                "implant_date": "2026-12-18",
            },
            follow_redirects=False,
        )
        self.assertEqual(added.status_code, 302)
        self.assertIn(f"implant={self.stock_id}", added.headers["Location"])
        page = self.client.get(added.headers["Location"])
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        dialog = html.split('id="implantDialog"', 1)[1].split("</dialog>", 1)[0]
        self.assertRegex(dialog, r'name="recipient_id"[^>]*autofocus')
        self.assertNotRegex(dialog, r'name="implant_date"[^>]*autofocus')
        self.assertIn("recipientInput.focus()", html)
        self.assertIn("openImplant(wanted, button.dataset.label, true)", html)


if __name__ == "__main__":
    unittest.main()
