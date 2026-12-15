"""The first home snapshot must not load sold animals' whole event history."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="snapshot-compute-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import select  # noqa: E402

from services.cows_in_milk import cows_in_milk_for_dates  # noqa: E402
from services.database import CowEvent, HerdInventory, get_session, init_db  # noqa: E402
from services.events_common import (  # noqa: E402
    _build_fertility_outcomes,
    _fertility_event_floor,
    _fertility_events,
)


class SnapshotComputeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
        import services.database as database

        if database._engine is not None:
            database._engine.dispose()
        database._engine = None
        database._SessionLocal = None
        database.init_db()

    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete(synchronize_session=False)
            db.query(HerdInventory).delete(synchronize_session=False)

    def test_sold_lactations_before_the_floor_are_not_loaded(self):
        today = dt.date.today()
        floor = _fertility_event_floor(today - dt.timedelta(days=153))
        with get_session() as db:
            db.add(
                CowEvent(
                    farm="SFR",
                    cow_id="1",
                    etag="UK1",
                    event="FRESH",
                    event_date=today - dt.timedelta(days=80),
                    lact=1,
                    fdat=today - dt.timedelta(days=80),
                )
            )
            db.add(
                CowEvent(
                    farm="SFR",
                    cow_id="9",
                    etag="UK9",
                    event="FRESH",
                    event_date=floor - dt.timedelta(days=30),
                    lact=1,
                )
            )
            db.add(
                HerdInventory(
                    farm="SFR",
                    cow_id="1",
                    etag="UK1",
                    lact=1,
                    fdat=today - dt.timedelta(days=80),
                )
            )
        with get_session() as db:
            before = _build_fertility_outcomes(db, ["SFR"], today)
            loaded = _fertility_events(
                db,
                (CowEvent.cow_id,),
                farms=["SFR"],
                floor=floor,
                cows=True,
            )
        cows = {row[0] for row in loaded}
        self.assertIn("1", cows)
        self.assertNotIn("9", cows)
        with get_session() as db:
            after = _build_fertility_outcomes(db, ["SFR"], today)
        self.assertEqual(before, after)

    def test_milking_counts_match_a_full_event_history(self):
        today = dt.date.today()
        dates = [today - dt.timedelta(days=offset) for offset in range(0, 400)]
        with get_session() as db:
            db.add(
                HerdInventory(
                    farm="SFR",
                    cow_id="1",
                    etag="UK1",
                    lact=2,
                    rpro="OPEN",
                    fdat=today - dt.timedelta(days=40),
                )
            )
            for cow_id, etag, event, days_ago in (
                ("1", "UK1", "FRESH", 900),
                ("1", "UK1", "DRY", 800),
                ("1", "UK1", "FRESH", 40),
                ("1", "UK1", "DRY", 30),
                ("1", "UK1", "FRESH", 20),
                ("2", "UK2", "FRESH", 500),
                ("3", "UK3", "FRESH", 700),
                ("3", "UK3", "DRY", 700),
                ("3", "UK3", "SOLD", 600),
            ):
                db.add(
                    CowEvent(
                        farm="SFR",
                        cow_id=cow_id,
                        etag=etag,
                        event=event,
                        event_date=today - dt.timedelta(days=days_ago),
                        lact=2,
                    )
                )

        def full_history(db, farms, _date_min, date_max):
            return db.execute(
                select(
                    CowEvent.farm,
                    CowEvent.cow_id,
                    CowEvent.event,
                    CowEvent.event_date,
                    CowEvent.id,
                    CowEvent.etag,
                ).where(
                    CowEvent.farm.in_(farms),
                    CowEvent.event.in_(("FRESH", "DRY", "SOLD", "DIED")),
                    CowEvent.cow_id.isnot(None),
                    CowEvent.event_date.isnot(None),
                    CowEvent.event_date <= date_max,
                )
            ).all()

        with get_session() as db:
            scoped = cows_in_milk_for_dates(db, ["SFR"], dates)
            with patch("services.cows_in_milk._scoped_milking_events", full_history):
                full = cows_in_milk_for_dates(db, ["SFR"], dates)
        self.assertEqual(scoped, full)
        self.assertGreater(scoped[("SFR", today - dt.timedelta(days=10))], 0)


if __name__ == "__main__":
    unittest.main()
