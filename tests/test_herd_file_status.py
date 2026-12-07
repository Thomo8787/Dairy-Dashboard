"""Home herd-file pills need every imported file dated today, UK time."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="herd-file-status-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.database import AppSetting, get_session, init_db  # noqa: E402
from services.herd_file_status import herd_file_status_by_farm  # noqa: E402
from services.herd_import_utils import (  # noqa: E402
    FP_BIRTHS,
    FP_EVENTS,
    FP_INVENTORY,
    FP_PREG_RATES,
    fingerprint_setting_key,
)

_TODAY = dt.date(2026, 12, 7)
_FILES = (
    (FP_EVENTS, "events"),
    (FP_INVENTORY, "inventory"),
    (FP_BIRTHS, "births"),
    (FP_PREG_RATES, "pregnancy rate"),
)


def _fingerprint(stamp: str) -> str:
    return json.dumps({"last_modified": stamp, "source_file": "x"}, separators=(",", ":"))


class HerdFileStatusTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(AppSetting).filter(
                AppSetting.key.like("herd_%.source_fingerprint.%")
            ).delete(synchronize_session=False)

    def _store(self, prefix: str, farm: str, stamp: str) -> None:
        with get_session() as db:
            db.add(
                AppSetting(
                    key=fingerprint_setting_key(prefix, farm),
                    value=_fingerprint(stamp),
                )
            )

    def _status(self):
        with get_session() as db:
            return herd_file_status_by_farm(db, today=_TODAY)

    def test_green_only_when_every_file_is_today(self):
        for prefix, _label in _FILES:
            self._store(prefix, "COF", "2026-12-07T04:26:00Z")
        status = self._status()["COF"]
        self.assertTrue(status["ok"])
        self.assertEqual(status["events_on"], "7 Dec 2026")
        self.assertEqual(status["inventory_on"], "7 Dec 2026")
        self.assertEqual(status["births_on"], "7 Dec 2026")
        self.assertEqual(status["pregnancy_rate_on"], "7 Dec 2026")
        self.assertIn("events 7 Dec 2026", status["title"])
        self.assertIn("inventory 7 Dec 2026", status["title"])
        self.assertIn("births 7 Dec 2026", status["title"])
        self.assertIn("pregnancy rate 7 Dec 2026", status["title"])

    def test_old_or_missing_file_stays_red_and_names_each_date(self):
        self._store(FP_EVENTS, "SFR", "2026-12-07T05:00:00Z")
        self._store(FP_INVENTORY, "SFR", "2026-12-04T10:20:00Z")
        self._store(FP_BIRTHS, "SFR", "2026-12-07T04:26:00Z")
        status = self._status()["SFR"]
        self.assertFalse(status["ok"])
        self.assertEqual(status["inventory_on"], "4 Dec 2026")
        self.assertIsNone(status["pregnancy_rate_on"])
        title = status["title"]
        self.assertIn("events 7 Dec 2026", title)
        self.assertIn("inventory 4 Dec 2026", title)
        self.assertIn("births 7 Dec 2026", title)
        self.assertIn("pregnancy rate missing", title)
        self.assertIn("pregnancy rate missing", status["aria"])

    def test_events_and_inventory_today_are_not_enough(self):
        self._store(FP_EVENTS, "PRK", "2026-12-07T05:00:00Z")
        self._store(FP_INVENTORY, "PRK", "2026-12-07T05:01:00Z")
        status = self._status()["PRK"]
        self.assertFalse(status["ok"])
        self.assertIsNone(status["births_on"])
        self.assertIsNone(status["pregnancy_rate_on"])

    def test_bnk_shares_alh_files_but_needs_its_own_pregnancy_rate(self):
        for prefix, _label in _FILES:
            if prefix == FP_PREG_RATES:
                continue
            self._store(prefix, "ALH", "2026-12-07T05:49:00Z")
        self._store(FP_PREG_RATES, "ALH", "2026-12-07T05:50:00Z")
        alh = self._status()["ALH"]
        bnk = self._status()["BNK"]
        self.assertTrue(alh["ok"])
        self.assertFalse(bnk["ok"])
        self.assertEqual(bnk["events_on"], "7 Dec 2026")
        self.assertEqual(bnk["inventory_on"], "7 Dec 2026")
        self.assertEqual(bnk["births_on"], "7 Dec 2026")
        self.assertIsNone(bnk["pregnancy_rate_on"])
        self.assertIn("pregnancy rate missing", bnk["title"])

        self._store(FP_PREG_RATES, "BNK", "2026-12-07T05:50:00Z")
        bnk = self._status()["BNK"]
        self.assertTrue(bnk["ok"])
        self.assertIn("pregnancy rate 7 Dec 2026", bnk["title"])

    def test_bnk_does_not_borrow_alh_pregnancy_rate(self):
        for prefix, _label in _FILES:
            self._store(prefix, "ALH", "2026-12-07T05:49:00Z")
        self._store(FP_PREG_RATES, "BNK", "2026-12-04T10:20:00Z")
        bnk = self._status()["BNK"]
        self.assertFalse(bnk["ok"])
        self.assertEqual(bnk["pregnancy_rate_on"], "4 Dec 2026")
        self.assertEqual(bnk["events_on"], "7 Dec 2026")

    def test_stored_bnk_fingerprint_wins_over_the_alh_file(self):
        self._store(FP_EVENTS, "ALH", "2026-12-07T05:49:00Z")
        self._store(FP_EVENTS, "BNK", "2026-12-06T05:49:00Z")
        self._store(FP_INVENTORY, "ALH", "2026-12-07T05:47:00Z")
        self._store(FP_BIRTHS, "ALH", "2026-12-07T05:50:00Z")
        self._store(FP_PREG_RATES, "BNK", "2026-12-07T05:50:00Z")
        bnk = self._status()["BNK"]
        self.assertFalse(bnk["ok"])
        self.assertEqual(bnk["events_on"], "6 Dec 2026")

    def test_uk_calendar_date_not_utc_date(self):
        # 23:30 UTC on 6 Jul is 7 Jul in British Summer Time.
        for prefix, _label in _FILES:
            self._store(prefix, "COF", "2026-07-06T23:30:00Z")
        with get_session() as db:
            status = herd_file_status_by_farm(db, today=dt.date(2026, 7, 7))["COF"]
        self.assertTrue(status["ok"])
        self.assertEqual(status["events_on"], "7 Jul 2026")

    def test_no_fingerprints_names_every_missing_file(self):
        status = self._status()["ALH"]
        self.assertFalse(status["ok"])
        self.assertIn("No herd files imported", status["title"])
        for _prefix, label in _FILES:
            self.assertIn(f"{label} missing", status["title"])


if __name__ == "__main__":
    unittest.main()
