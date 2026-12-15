"""A Milk Collection save is stored once, even when it is sent again.

Farms re-entered loads because a save looked like it had failed: the
confirmation was cleared, a retry hit a repeated-sample error, or a table
rebuild running at the same time stored an older copy without the new load.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="collection-entry-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

import services.database as database  # noqa: E402

if database._engine is not None:
    database._engine.dispose()
database._engine = None
database._SessionLocal = None

from sqlalchemy import delete, func, select  # noqa: E402

from services.database import AppSetting, NmlMilkResult, get_session, init_db  # noqa: E402
from services.nml_manual import (  # noqa: E402
    ENTRY_RECEIPT_PREFIX,
    clean_entry_id,
    save_collection_day,
)
from services.nml_results import (  # noqa: E402
    COLLECTIONS_TABLE_KEY,
    _read_collections_table,
    _write_collections_table,
    list_nml_results,
)

ENTRY = "3f9c1d2e-0b7a-4c55-9e1f-1234567890ab"


def _row_count() -> int:
    with get_session() as session:
        return int(session.scalar(select(func.count()).select_from(NmlMilkResult)) or 0)


class _Clean(unittest.TestCase):
    def setUp(self) -> None:
        init_db()
        with get_session() as session:
            session.execute(delete(NmlMilkResult))
            session.execute(delete(AppSetting))
        self.day = dt.date.today()


class EntryIdTests(_Clean):
    def test_the_same_save_sent_twice_is_stored_once(self) -> None:
        loads = [
            {"volume_litres": 1800, "temp_c": 3.5, "sample_id": "100"},
            {"volume_litres": 2100, "temp_c": 3.8, "sample_id": "101"},
        ]
        first = save_collection_day(farm="ALH", sample_date=self.day, loads=loads, entry_id=ENTRY)
        second = save_collection_day(farm="ALH", sample_date=self.day, loads=loads, entry_id=ENTRY)

        self.assertEqual(first["loads_saved"], 2)
        self.assertFalse(first.get("already_saved"))
        self.assertTrue(second["already_saved"])
        self.assertEqual(second["loads_saved"], 2)
        self.assertEqual(_row_count(), 2)
        shown = list_nml_results(farms=["ALH"], date_from=self.day, date_to=self.day)
        self.assertEqual(shown["total"], 2)

    def test_a_retry_after_a_lost_table_rebuild_rebuilds_it(self) -> None:
        loads = [{"volume_litres": 1800, "temp_c": 3.5, "sample_id": "100"}]
        with patch("services.nml_results.save_collections_table", side_effect=RuntimeError("killed")):
            save_collection_day(farm="ALH", sample_date=self.day, loads=loads, entry_id=ENTRY)
        _write_collections_table([], built_from=dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc))

        again = save_collection_day(farm="ALH", sample_date=self.day, loads=loads, entry_id=ENTRY)

        self.assertTrue(again["already_saved"])
        shown = list_nml_results(farms=["ALH"], date_from=self.day, date_to=self.day)
        self.assertEqual(shown["total"], 1)

    def test_a_rejected_save_leaves_no_receipt(self) -> None:
        with self.assertRaises(ValueError):
            save_collection_day(farm="ALH", sample_date=self.day, loads=[], entry_id=ENTRY)
        with get_session() as session:
            receipts = session.scalars(
                select(AppSetting).where(AppSetting.key.like(ENTRY_RECEIPT_PREFIX + "%"))
            ).all()
        self.assertEqual(receipts, [])

    def test_old_receipts_are_dropped(self) -> None:
        old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)
        with get_session() as session:
            session.add(AppSetting(key=ENTRY_RECEIPT_PREFIX + "old-entry-0001", value="{}", updated_at=old))
        save_collection_day(
            farm="ALH",
            sample_date=self.day,
            loads=[{"volume_litres": 1800, "sample_id": "100"}],
            entry_id=ENTRY,
        )
        with get_session() as session:
            keys = set(
                session.scalars(
                    select(AppSetting.key).where(AppSetting.key.like(ENTRY_RECEIPT_PREFIX + "%"))
                ).all()
            )
        self.assertEqual(keys, {ENTRY_RECEIPT_PREFIX + ENTRY})

    def test_entry_id_must_be_a_plain_token(self) -> None:
        self.assertIsNone(clean_entry_id(None))
        self.assertIsNone(clean_entry_id(""))
        self.assertEqual(clean_entry_id(ENTRY), ENTRY)
        for bad in ("short", "has space in it!", "x" * 65, "a%b_c-d1234"):
            with self.assertRaises(ValueError):
                clean_entry_id(bad)


class ResubmitTests(_Clean):
    def _muller_line(self, sample: str = "4521", load_number: int | None = None) -> None:
        with get_session() as session:
            session.add(
                NmlMilkResult(
                    farm="ALH",
                    producer_ref="641565",
                    sample_date=self.day,
                    sample_id=sample,
                    load_number=load_number,
                    litres_weighbridge=5221,
                    source="muller",
                )
            )

    def test_saving_the_same_ticket_again_does_not_repeat_the_sample(self) -> None:
        self._muller_line()
        loads = [{"volume_litres": 5200, "temp_c": 3.6, "sample_id": "4521"}]

        save_collection_day(farm="ALH", sample_date=self.day, loads=loads)
        save_collection_day(farm="ALH", sample_date=self.day, loads=loads)

        with get_session() as session:
            rows = session.scalars(select(NmlMilkResult)).all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(float(rows[0].litres_load), 5200.0)
            self.assertEqual(float(rows[0].litres_weighbridge), 5221.0)
            self.assertEqual(rows[0].load_number, 1)

    def test_a_changed_volume_on_resubmit_updates_the_same_row(self) -> None:
        self._muller_line()
        save_collection_day(
            farm="ALH", sample_date=self.day, loads=[{"volume_litres": 5200, "sample_id": "4521"}]
        )
        save_collection_day(
            farm="ALH", sample_date=self.day, loads=[{"volume_litres": 5250, "sample_id": "4521"}]
        )
        with get_session() as session:
            rows = session.scalars(select(NmlMilkResult)).all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(float(rows[0].litres_load), 5250.0)

    def test_adding_the_sample_later_does_not_leave_a_second_load(self) -> None:
        save_collection_day(farm="ALH", sample_date=self.day, loads=[{"volume_litres": 5200}])
        self._muller_line()
        save_collection_day(
            farm="ALH", sample_date=self.day, loads=[{"volume_litres": 5200, "sample_id": "4521"}]
        )
        with get_session() as session:
            rows = session.scalars(select(NmlMilkResult)).all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].source, "muller")
            self.assertEqual(float(rows[0].litres_load), 5200.0)


class TableRaceTests(_Clean):
    def test_an_older_build_does_not_replace_a_newer_table(self) -> None:
        early = dt.datetime(2026, 12, 15, 9, 0, tzinfo=dt.timezone.utc)
        late = early + dt.timedelta(seconds=5)
        self.assertTrue(_write_collections_table([{"id": 2, "farm": "ALH"}], built_from=late))
        self.assertFalse(_write_collections_table([{"id": 1, "farm": "ALH"}], built_from=early))
        self.assertEqual(_read_collections_table(), [{"id": 2, "farm": "ALH"}])

    def test_a_failed_rebuild_still_reports_the_save_and_the_next_open_shows_it(self) -> None:
        _write_collections_table([])
        with patch("services.nml_results.save_collections_table", side_effect=RuntimeError("boom")):
            result = save_collection_day(
                farm="ALH",
                sample_date=self.day,
                loads=[{"volume_litres": 1800, "sample_id": "100"}],
            )
        self.assertEqual(result["loads_saved"], 1)
        with get_session() as session:
            self.assertIsNone(
                session.scalar(select(AppSetting).where(AppSetting.key == COLLECTIONS_TABLE_KEY))
            )
        shown = list_nml_results(farms=["ALH"], date_from=self.day, date_to=self.day)
        self.assertEqual(shown["total"], 1)


class RouteTests(_Clean):
    @classmethod
    def setUpClass(cls) -> None:
        import app as dashboard

        cls.dashboard = dashboard
        cls.client = dashboard.app.test_client()

    def _post(self, body: dict):
        with (
            patch.object(self.dashboard, "current_user", return_value=object()),
            patch.object(self.dashboard, "user_has_permission", return_value=True),
        ):
            return self.client.post("/milk-quality/api/collections", json=body)

    def test_route_passes_the_entry_id_and_a_resend_is_stored_once(self) -> None:
        body = {
            "farm": "ALH",
            "date": self.day.isoformat(),
            "loads": [{"volume_litres": 1800, "sample_id": "100"}],
            "entry_id": ENTRY,
        }
        first = self._post(body)
        second = self._post(body)
        self.assertEqual(first.status_code, 200, first.get_data(as_text=True))
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.get_json()["already_saved"])
        self.assertEqual(_row_count(), 1)

    def test_signed_out_save_answers_json_401(self) -> None:
        with patch.object(self.dashboard, "current_user", return_value=None):
            response = self.client.post("/milk-quality/api/collections", json={})
        self.assertEqual(response.status_code, 401)
        self.assertIn("error", response.get_json())

    def test_unexpected_failure_answers_json_with_a_clear_message(self) -> None:
        with patch.object(self.dashboard, "save_collection_day", side_effect=RuntimeError("db gone")):
            response = self._post(
                {"farm": "ALH", "date": self.day.isoformat(), "loads": [{"volume_litres": 1}]}
            )
        self.assertEqual(response.status_code, 500)
        self.assertIn("Nothing was saved", response.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
