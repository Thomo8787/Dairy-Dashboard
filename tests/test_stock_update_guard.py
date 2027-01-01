"""Update on Stock Accruals: a second click joins the rebuild that is running, whichever worker answers."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from unittest import mock

_fd, _DB_PATH = tempfile.mkstemp(prefix="stock-update-guard-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import delete, select  # noqa: E402

from services import stock_accruals  # noqa: E402
from services.database import StockAccrualUpdate, get_session, init_db  # noqa: E402


class StockUpdateGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_session() as db:
            db.execute(delete(StockAccrualUpdate))
        patcher = mock.patch.object(stock_accruals.threading, "Thread")
        self.thread = patcher.start()
        self.addCleanup(patcher.stop)

    def _newest(self) -> int:
        with get_session() as db:
            return max(db.scalars(select(StockAccrualUpdate.id)))

    def _age(self, age: dt.timedelta) -> None:
        with get_session() as db:
            db.get(StockAccrualUpdate, self._newest()).started_at = dt.datetime.now(dt.timezone.utc) - age

    def _rebuilding(self, answer: bool):
        return mock.patch.object(stock_accruals, "stock_rebuild_in_progress", return_value=answer)

    def test_a_second_click_joins_the_running_update(self):
        started, first = stock_accruals.start_stock_accrual_update()
        again, second = stock_accruals.start_stock_accrual_update()
        self.assertTrue(started)
        self.assertFalse(again)
        self.assertTrue(second["running"])
        self.assertEqual(second["started_at"], first["started_at"])
        self.assertEqual(self.thread.call_count, 1)

    def test_a_click_after_the_end_starts_a_new_update(self):
        stock_accruals.start_stock_accrual_update()
        with get_session() as db:
            stock_accruals.finish_stock_accrual_update(db, self._newest())
        status = stock_accruals.stock_accrual_update_status()
        self.assertFalse(status["running"])
        self.assertIsNone(status["error"])
        self.assertTrue(stock_accruals.start_stock_accrual_update()[0])

    def test_the_first_recorded_end_stands(self):
        stock_accruals.start_stock_accrual_update()
        with get_session() as db:
            stock_accruals.finish_stock_accrual_update(db, self._newest(), "the reason")
            stock_accruals.finish_stock_accrual_update(db, self._newest(), "Rebuild process ended with code 1")
        self.assertEqual(stock_accruals.stock_accrual_update_status()["error"], "the reason")

    def test_a_rebuild_that_was_killed_does_not_block_the_next_click(self):
        stock_accruals.start_stock_accrual_update()
        self._age(dt.timedelta(minutes=2))
        with self._rebuilding(True):
            self.assertFalse(stock_accruals.start_stock_accrual_update()[0])
        with self._rebuilding(False):
            self.assertEqual(stock_accruals.stock_accrual_update_status()["error"], "The rebuild stopped before it finished.")
            self.assertTrue(stock_accruals.start_stock_accrual_update()[0])

    def test_an_update_past_its_limit_does_not_block_the_next_click(self):
        stock_accruals.start_stock_accrual_update()
        self._age(dt.timedelta(minutes=11))
        self.assertTrue(stock_accruals.start_stock_accrual_update()[0])


if __name__ == "__main__":
    unittest.main()
