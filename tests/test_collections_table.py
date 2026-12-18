"""Collections reads a saved table instead of rebuilding it on every open."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent

_fd, _DB_PATH = tempfile.mkstemp(prefix="collections-table-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

import services.database as database  # noqa: E402

if database._engine is not None:
    database._engine.dispose()
database._engine = None
database._SessionLocal = None

from sqlalchemy import delete, event, select  # noqa: E402

from services.database import AppSetting, NmlMilkResult, get_engine, get_session, init_db  # noqa: E402
from services.nml_manual import (  # noqa: E402
    delete_collection_load,
    save_collection_day,
    update_collection_load,
)
from services.nml_results import (  # noqa: E402
    COLLECTIONS_TABLE_KEY,
    _write_collections_table,
    list_nml_results,
    save_collections_table,
)

_SOURCE_TABLES = (
    "nml_milk_results",
    "nml_payment_loads",
    "herd_inventory",
    "cow_events",
)


class CollectionsTableTests(unittest.TestCase):
    def setUp(self) -> None:
        init_db()
        with get_session() as session:
            session.execute(delete(NmlMilkResult))
            session.execute(delete(AppSetting).where(AppSetting.key == COLLECTIONS_TABLE_KEY))

    def test_open_reads_the_saved_table_and_not_every_source_row(self) -> None:
        day = dt.date.today()
        with get_session() as session:
            session.add(
                NmlMilkResult(
                    farm="ALH",
                    producer_ref="641565",
                    sample_date=day,
                    sample_id="100",
                    load_number=1,
                    litres_load=1111,
                    source="manual",
                )
            )
        _write_collections_table(
            [
                {
                    "id": 1,
                    "farm": "ALH",
                    "sample_date": day.isoformat(),
                    "sample_id": "100",
                    "load_number": 1,
                    "litres_load": 2222,
                    "matched": False,
                    "nml_status": "unmatched",
                    "payment_selected": False,
                    "sample_missing": False,
                }
            ]
        )

        statements: list[str] = []

        def before_cursor(conn, cursor, statement, parameters, context, executemany) -> None:
            statements.append(statement)

        engine = get_engine()
        event.listen(engine, "before_cursor_execute", before_cursor)
        try:
            payload = list_nml_results(
                farms=["ALH"],
                date_from=day,
                date_to=day,
            )
            other_day = list_nml_results(
                farms=["BNK"],
                date_from=day,
                date_to=day,
            )
        finally:
            event.remove(engine, "before_cursor_execute", before_cursor)

        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["rows"][0]["litres_load"], 2222)
        self.assertEqual(payload["summary"]["count"], 1)
        self.assertEqual(other_day["rows"], [])
        queried = "\n".join(statements).lower()
        for table in _SOURCE_TABLES:
            self.assertNotIn(table, queried, msg=queried)
        self.assertIn("app_settings", queried)

    def test_hand_save_and_edit_store_the_table_the_page_reads(self) -> None:
        day = dt.date.today()
        save_collection_day(
            farm="ALH",
            sample_date=day,
            loads=[{"volume_litres": 1800, "temp_c": 4, "sample_id": "100"}],
        )
        opened = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(len(opened["rows"]), 1)
        self.assertEqual(float(opened["rows"][0]["litres_load"]), 1800.0)
        row_id = int(opened["rows"][0]["id"])

        with get_session() as session:
            stored = session.get(NmlMilkResult, row_id)
            assert stored is not None
            stored.litres_load = 1
        still_saved = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(float(still_saved["rows"][0]["litres_load"]), 1800.0)

        update_collection_load(
            row_id,
            sample_date=day,
            litres_load=2500,
            temp_c=3.5,
            sample_id="100",
        )
        edited = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(float(edited["rows"][0]["litres_load"]), 2500.0)

        delete_collection_load(row_id)
        self.assertEqual(list_nml_results(farms=["ALH"], date_from=day, date_to=day)["rows"], [])

    def test_a_litres_load_can_take_a_same_day_sample_with_no_litres(self) -> None:
        day = dt.date(2026, 12, 16)
        with get_session() as session:
            session.add_all(
                [
                    NmlMilkResult(
                        farm="ALH",
                        producer_ref="641565",
                        sample_date=day,
                        sample_id="90",
                        load_number=1,
                        litres_load=None,
                        litres_weighbridge=27000,
                        butterfat_pct=4.1,
                        source="nml",
                    ),
                    NmlMilkResult(
                        farm="ALH",
                        producer_ref="641565",
                        sample_date=day,
                        sample_id="10",
                        load_number=1,
                        litres_load=27673,
                        temp_c=4,
                        source="manual",
                    ),
                ]
            )
            session.flush()
            target_id = session.scalars(
                select(NmlMilkResult).where(NmlMilkResult.sample_id == "10")
            ).one().id

        saved = update_collection_load(
            target_id,
            sample_date=day,
            litres_load=27673,
            temp_c=4,
            sample_id="90",
            load_number=1,
        )

        self.assertEqual(saved["sample_id"], "90")
        self.assertEqual(saved["load_number"], 1)
        self.assertEqual(saved["litres_load"], 27673)
        with get_session() as session:
            rows = session.scalars(select(NmlMilkResult)).all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].sample_id, "90")
            self.assertEqual(rows[0].load_number, 1)
            self.assertEqual(float(rows[0].litres_load), 27673)
            self.assertEqual(float(rows[0].litres_weighbridge), 27000)
            self.assertEqual(rows[0].butterfat_pct, 4.1)

    def test_a_no_litre_row_does_not_block_a_load_number_edit(self) -> None:
        day = dt.date(2026, 12, 16)
        with get_session() as session:
            session.add_all(
                [
                    NmlMilkResult(
                        farm="ALH",
                        producer_ref="641565",
                        sample_date=day,
                        sample_id="90",
                        load_number=2,
                        litres_load=None,
                        source="nml",
                    ),
                    NmlMilkResult(
                        farm="ALH",
                        producer_ref="641565",
                        sample_date=day,
                        sample_id="10",
                        load_number=1,
                        litres_load=27673,
                        temp_c=4,
                        source="manual",
                    ),
                ]
            )
            session.flush()
            target_id = session.scalars(
                select(NmlMilkResult).where(NmlMilkResult.sample_id == "10")
            ).one().id

        saved = update_collection_load(
            target_id,
            sample_date=day,
            litres_load=27673,
            temp_c=4,
            sample_id="10",
            load_number=2,
        )

        self.assertEqual(saved["load_number"], 2)
        self.assertEqual(saved["sample_id"], "10")
        with get_session() as session:
            rows = session.scalars(select(NmlMilkResult).order_by(NmlMilkResult.sample_id)).all()
            self.assertEqual([row.sample_id for row in rows], ["10", "90"])
            self.assertEqual(rows[0].load_number, 2)
            self.assertEqual(float(rows[0].litres_load), 27673)

    def test_a_sample_that_already_has_litres_is_still_refused(self) -> None:
        day = dt.date(2026, 12, 16)
        with get_session() as session:
            session.add_all(
                [
                    NmlMilkResult(
                        farm="ALH",
                        producer_ref="641565",
                        sample_date=day,
                        sample_id="90",
                        load_number=2,
                        litres_load=1000,
                        source="manual",
                    ),
                    NmlMilkResult(
                        farm="ALH",
                        producer_ref="641565",
                        sample_date=day,
                        sample_id="10",
                        load_number=1,
                        litres_load=27673,
                        temp_c=4,
                        source="manual",
                    ),
                ]
            )
            session.flush()
            target_id = session.scalars(
                select(NmlMilkResult).where(NmlMilkResult.sample_id == "10")
            ).one().id

        with self.assertRaisesRegex(ValueError, "Sample 90 has already been used on that day"):
            update_collection_load(
                target_id,
                sample_date=day,
                litres_load=27673,
                temp_c=4,
                sample_id="90",
                load_number=1,
            )

    def test_another_litres_load_still_reserves_its_load_number(self) -> None:
        day = dt.date(2026, 12, 16)
        with get_session() as session:
            session.add_all(
                [
                    NmlMilkResult(
                        farm="ALH",
                        producer_ref="641565",
                        sample_date=day,
                        sample_id="11",
                        load_number=2,
                        litres_load=1500,
                        source="manual",
                    ),
                    NmlMilkResult(
                        farm="ALH",
                        producer_ref="641565",
                        sample_date=day,
                        sample_id="10",
                        load_number=1,
                        litres_load=27673,
                        temp_c=4,
                        source="manual",
                    ),
                ]
            )
            session.flush()
            target_id = session.scalars(
                select(NmlMilkResult).where(NmlMilkResult.sample_id == "10")
            ).one().id

        with self.assertRaisesRegex(ValueError, "Load 2 is already used on that date"):
            update_collection_load(
                target_id,
                sample_date=day,
                litres_load=27673,
                temp_c=4,
                sample_id="10",
                load_number=2,
            )

    def test_nml_import_saves_the_table_when_it_finishes(self) -> None:
        from services.nml_import import _import_sources

        with patch("services.nml_results.save_collections_table", return_value=0) as save:
            _import_sources([])
        save.assert_called_once()

    def test_muller_job_saves_the_table_when_it_finishes(self) -> None:
        from scripts.muller_download import _save_collections_table

        with (
            patch("services.database.init_db"),
            patch("services.nml_results.save_collections_table", return_value=4) as save,
        ):
            _save_collections_table()
        save.assert_called_once()

        source = (ROOT / "scripts" / "muller_download.py").read_text(encoding="utf-8")
        finish = source.split("if imported:", 1)[1].split("return saved", 1)[0]
        self.assertLess(
            finish.index("_save_collections_table()"),
            finish.index("_save_milk_tiles()"),
        )


class SaveRebuildTests(unittest.TestCase):
    def setUp(self) -> None:
        init_db()
        with get_session() as session:
            session.execute(delete(NmlMilkResult))
            session.execute(delete(AppSetting).where(AppSetting.key == COLLECTIONS_TABLE_KEY))

    def test_save_rebuilds_from_the_source_rows(self) -> None:
        day = dt.date.today()
        with get_session() as session:
            session.add(
                NmlMilkResult(
                    farm="ALH",
                    producer_ref="641565",
                    sample_date=day,
                    sample_id="55",
                    load_number=1,
                    litres_load=3333,
                    source="manual",
                )
            )
        count = save_collections_table()
        self.assertGreaterEqual(count, 1)
        payload = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(float(payload["rows"][0]["litres_load"]), 3333.0)
        with get_session() as session:
            row = session.scalar(select(NmlMilkResult))
            assert row is not None
            row.litres_load = 9
        unchanged = list_nml_results(farms=["ALH"], date_from=day, date_to=day)
        self.assertEqual(float(unchanged["rows"][0]["litres_load"]), 3333.0)


if __name__ == "__main__":
    unittest.main()
