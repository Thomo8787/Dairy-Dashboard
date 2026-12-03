"""TRANSF, MOVEOFF, and MOVEON: dashboard place, and BCMS off/on legs.

Events stay on the DairyComp file they were recorded on.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from types import SimpleNamespace

_fd, _DB_PATH = tempfile.mkstemp(prefix="farm-movements-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from services.cts_movements import list_pending_movements  # noqa: E402
from services.cts_reconcile import reconcile_farm  # noqa: E402
from services.cts_submit_xml import build_reg_movs_xml  # noqa: E402
from services.database import (  # noqa: E402
    AnimalDashboardPlace,
    CowEvent,
    CtsOnHolding,
    CtsReportedMovement,
    HerdInventory,
    get_engine,
    init_db,
)
from services.farm_movements import (  # noqa: E402
    build_bcms_legs,
    build_movement_context,
    parse_destination_farm,
    replay_dashboard_places,
    sync_dashboard_places,
)

ETAG = "UK123456789012"
OTHER = "UK999000111222"


def _event(**kwargs):
    values = dict(
        id=1,
        etag=ETAG,
        event="TRANSF",
        event_date=dt.date(2026, 3, 1),
        remark="COF",
        farm="ALH",
        cow_id="42",
        gndr="F",
        cbrd=1,
        bdat=dt.date(2022, 1, 1),
    )
    values.update(kwargs)
    return SimpleNamespace(**values)


class ParseAndReplayTests(unittest.TestCase):
    def test_remark_destination_is_the_last_farm_code(self):
        self.assertEqual(parse_destination_farm("COF"), "COF")
        self.assertEqual(parse_destination_farm("to cof"), "COF")
        self.assertIsNone(parse_destination_farm("market"))
        self.assertEqual(parse_destination_farm("left ALH for COF"), "COF")

    def test_transf_sets_place_and_does_not_emit_bcms_legs(self):
        fresh = _event(id=1, event="FRESH", event_date=dt.date(2024, 1, 1), remark="", farm="ALH")
        transf = _event(id=2, event="TRANSF", event_date=dt.date(2026, 3, 1), remark="COF", farm="ALH")
        places = replay_dashboard_places([fresh, transf])
        self.assertEqual(places[ETAG].place, "COF")
        self.assertEqual(places[ETAG].left_farm, "ALH")
        self.assertEqual(places[ETAG].recorded_on, "ALH")
        self.assertEqual(build_bcms_legs([fresh, transf], places, {}), [])
        self.assertEqual(fresh.farm, "ALH")
        self.assertEqual(transf.farm, "ALH")

    def test_moveoff_from_shared_holding_queues_off_alh_and_on_destination(self):
        moveoff = _event(
            id=3,
            event="MOVEOFF",
            event_date=dt.date(2026, 4, 2),
            remark="COF",
            farm="BNK",
        )
        places = replay_dashboard_places([moveoff])
        self.assertEqual(places, {})
        already_off = build_bcms_legs([moveoff], places, {})
        self.assertEqual(
            [(leg.movement_type, leg.cts_farm) for leg in already_off],
            [("move_on", "COF")],
        )
        still_on = build_bcms_legs([moveoff], places, {ETAG: "BNK"})
        kinds = {(leg.movement_type, leg.cts_farm, leg.counterparty_farm) for leg in still_on}
        self.assertEqual(
            kinds,
            {("move_off", "ALH", "COF"), ("move_on", "COF", "ALH")},
        )
        self.assertTrue(all(leg.recorded_on == "BNK" for leg in still_on))

    def test_moveon_uses_dashboard_place_and_does_not_move_her_again(self):
        transf = _event(id=1, event="TRANSF", farm="ALH", remark="COF", event_date=dt.date(2026, 3, 1))
        moveon = _event(
            id=2,
            event="MOVEON",
            farm="COF",
            remark="SFR",
            event_date=dt.date(2026, 5, 1),
        )
        places = replay_dashboard_places([transf, moveon])
        self.assertEqual(places[ETAG].place, "COF")
        legs = build_bcms_legs([transf, moveon], places, {})
        off = next(leg for leg in legs if leg.movement_type == "move_off")
        on = next(leg for leg in legs if leg.movement_type == "move_on")
        self.assertEqual(off.cts_farm, "ALH")
        self.assertEqual(off.counterparty_farm, "COF")
        self.assertEqual(on.cts_farm, "COF")
        self.assertEqual(on.recorded_on, "COF")
        self.assertEqual(places[ETAG].place, "COF")

    def test_move_between_alh_and_bnk_is_the_same_bcms_holding(self):
        transf = _event(id=1, event="TRANSF", farm="ALH", remark="BNK")
        moveon = _event(id=2, event="MOVEON", farm="BNK", remark="BNK", event_date=dt.date(2026, 6, 1))
        places = replay_dashboard_places([transf, moveon])
        self.assertEqual(places[ETAG].place, "BNK")
        self.assertEqual(build_bcms_legs([transf, moveon], places, {}), [])

    def test_transf_recorded_on_the_new_file_still_finds_the_old_file(self):
        fresh = _event(id=1, event="FRESH", farm="ALH", event_date=dt.date(2024, 2, 1), remark="")
        transf = _event(id=2, event="TRANSF", farm="COF", remark="COF", event_date=dt.date(2026, 3, 1))
        places = replay_dashboard_places([transf], history=[fresh, transf])
        self.assertEqual(places[ETAG].place, "COF")
        self.assertEqual(places[ETAG].left_farm, "ALH")
        self.assertEqual(places[ETAG].recorded_on, "COF")
        self.assertEqual(fresh.farm, "ALH")

    def test_snapshot_is_the_current_holding(self):
        moveoff = _event(id=1, event="MOVEOFF", farm="ALH", remark="SFR", event_date=dt.date(2026, 4, 1))
        legs = build_bcms_legs([moveoff], {}, {ETAG: "COF"})
        off = next(leg for leg in legs if leg.movement_type == "move_off")
        on = next(leg for leg in legs if leg.movement_type == "move_on")
        self.assertEqual(off.cts_farm, "COF")
        self.assertEqual(on.cts_farm, "SFR")

    def test_moveoff_to_her_current_snapshot_still_queues_the_destination_on(self):
        moveoff = _event(
            id=1,
            event="MOVEOFF",
            farm="ALH",
            remark="COF",
            event_date=dt.date(2026, 4, 2),
        )
        legs = build_bcms_legs([moveoff], {}, {ETAG: "COF"})
        self.assertEqual(
            [(leg.movement_type, leg.cts_farm, leg.event_date) for leg in legs],
            [("move_on", "COF", dt.date(2026, 4, 2))],
        )


class DatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.db = Session(get_engine())
        for model in (
            CowEvent,
            HerdInventory,
            CtsOnHolding,
            CtsReportedMovement,
            AnimalDashboardPlace,
        ):
            self.db.execute(delete(model))
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _add(self, *rows):
        self.db.add_all(rows)
        self.db.commit()

    def test_sync_keeps_every_event_on_its_dairycomp_file(self):
        self._add(
            CowEvent(
                farm="ALH",
                event="FRESH",
                etag=ETAG,
                cow_id="42",
                event_date=dt.date(2024, 1, 1),
                gndr="F",
            ),
            CowEvent(
                farm="ALH",
                event="TRANSF",
                etag=ETAG,
                cow_id="42",
                event_date=dt.date(2026, 3, 1),
                remark="COF",
                gndr="F",
            ),
            CowEvent(
                farm="COF",
                event="BRED",
                etag=ETAG,
                cow_id="42",
                event_date=dt.date(2026, 4, 1),
                remark="SIRE",
                gndr="F",
            ),
        )
        sync_dashboard_places(self.db)
        rows = self.db.scalars(select(CowEvent).order_by(CowEvent.event_date, CowEvent.id)).all()
        self.assertEqual([(row.farm, row.event) for row in rows], [
            ("ALH", "FRESH"),
            ("ALH", "TRANSF"),
            ("COF", "BRED"),
        ])
        place = self.db.scalar(select(AnimalDashboardPlace))
        self.assertEqual(place.place, "COF")
        self.assertEqual(place.left_farm, "ALH")
        self.assertEqual(place.recorded_on, "ALH")

    def test_pending_queue_for_moveoff_moveon_and_sale(self):
        self._add(
            CowEvent(
                farm="BNK",
                event="MOVEOFF",
                etag=ETAG,
                cow_id="42",
                event_date=dt.date(2026, 4, 2),
                remark="COF",
                gndr="F",
                cbrd=1,
                bdat=dt.date(2022, 1, 1),
            ),
            CowEvent(
                farm="ALH",
                event="SOLD",
                etag=OTHER,
                cow_id="7",
                event_date=dt.date(2026, 8, 10),
                gndr="F",
            ),
            CtsOnHolding(farm="ALH", etag=ETAG, breed="HF", sex="F", dob=dt.date(2022, 1, 1)),
            CtsOnHolding(farm="ALH", etag=OTHER, breed="HF", sex="F", dob=dt.date(2020, 1, 1)),
        )
        alh = list_pending_movements(self.db, "ALH")
        cof = list_pending_movements(self.db, "COF")
        alh_types = {(row["movement_type"], row["etag"]) for row in alh["rows"]}
        cof_types = {(row["movement_type"], row["etag"]) for row in cof["rows"]}
        self.assertIn(("move_off", ETAG), alh_types)
        self.assertIn(("sale", OTHER), alh_types)
        self.assertIn(("move_on", ETAG), cof_types)
        off = next(row for row in alh["rows"] if row["movement_type"] == "move_off")
        self.assertEqual(off["counterparty_farm"], "COF")
        self.assertEqual(off["recorded_on"], "BNK")
        self.assertEqual(off["dashboard_place"], "")
        self.assertEqual(self.db.scalar(select(AnimalDashboardPlace)), None)

    def test_moveoff_already_off_the_cts_list_is_not_a_birth_or_on_reconcile(self):
        """19927: MOVEOFF recorded, already off ALH CTS, still in the ALH herd."""
        self._add(
            CowEvent(
                farm="ALH",
                event="MOVEOFF",
                etag=ETAG,
                cow_id="19927",
                event_date=dt.date(2026, 4, 2),
                remark="left",
                gndr="F",
                bdat=dt.date(2022, 1, 1),
            ),
            HerdInventory(
                farm="ALH",
                etag=ETAG,
                cow_id="19927",
                bdat=dt.date(2022, 1, 1),
                edat=dt.date(2022, 1, 1),
                gender="F",
            ),
        )
        recon = reconcile_farm(self.db, "ALH")
        self.assertEqual(recon["cts_only"], [])
        self.assertEqual(recon["inventory_only"], [])
        self.assertEqual(recon["inventory_only_count"], 0)
        self.assertEqual(recon["cts_only_count"], 0)
        pending = list_pending_movements(self.db, "ALH")
        self.assertEqual(pending["rows"], [])

    def test_moveoff_is_a_destination_move_on_without_waiting_for_moveon(self):
        """Remark COF is the BCMS send list. The date is the MOVEOFF, not a later MOVEON."""
        self._add(
            CowEvent(
                farm="ALH",
                event="MOVEOFF",
                etag=ETAG,
                cow_id="19927",
                event_date=dt.date(2026, 4, 2),
                remark="COF",
                gndr="F",
                bdat=dt.date(2022, 1, 1),
            ),
            HerdInventory(
                farm="ALH",
                etag=ETAG,
                cow_id="19927",
                bdat=dt.date(2022, 1, 1),
                edat=dt.date(2022, 1, 1),
                gender="F",
            ),
            CtsOnHolding(farm="COF", etag=ETAG, breed="HF", sex="F", dob=dt.date(2022, 1, 1)),
        )
        cof = list_pending_movements(self.db, "COF")
        self.assertEqual(
            [(row["movement_type"], row["event_date"], row["trigger_event"]) for row in cof["rows"]],
            [("move_on", "2026-04-02", "MOVEOFF")],
        )
        alh = list_pending_movements(self.db, "ALH")
        self.assertEqual(alh["rows"], [])
        self.assertIsNone(
            self.db.scalar(select(CowEvent).where(CowEvent.event == "MOVEON"))
        )

    def test_moveoff_still_on_cts_is_an_off_movement_and_not_a_birth(self):
        self._add(
            CowEvent(
                farm="BNK",
                event="MOVEOFF",
                etag=ETAG,
                cow_id="19927",
                event_date=dt.date(2026, 4, 2),
                remark="COF",
                gndr="F",
                bdat=dt.date(2022, 1, 1),
            ),
            HerdInventory(
                farm="BNK",
                etag=ETAG,
                cow_id="19927",
                bdat=dt.date(2022, 1, 1),
                edat=dt.date(2022, 1, 1),
                gender="F",
            ),
            CtsOnHolding(farm="ALH", etag=ETAG, breed="HF", sex="F", dob=dt.date(2022, 1, 1)),
        )
        recon = reconcile_farm(self.db, "ALH")
        self.assertEqual(recon["cts_only"], [])
        self.assertEqual(recon["inventory_only"], [])
        pending = list_pending_movements(self.db, "ALH")
        self.assertEqual([row["movement_type"] for row in pending["rows"]], ["move_off"])
        self.assertNotIn("birth", [row["movement_type"] for row in pending["rows"]])

    def test_moveoff_still_on_cts_but_missing_from_inventory_is_not_shown_as_still_there(self):
        self._add(
            CowEvent(
                farm="ALH",
                event="MOVEOFF",
                etag=ETAG,
                cow_id="19927",
                event_date=dt.date(2026, 4, 2),
                remark="COF",
            ),
            CtsOnHolding(farm="ALH", etag=ETAG, breed="HF", sex="F"),
        )
        recon = reconcile_farm(self.db, "ALH")
        self.assertEqual(recon["cts_only"], [])
        pending = list_pending_movements(self.db, "ALH")
        self.assertEqual([row["movement_type"] for row in pending["rows"]], ["move_off"])

    def test_transf_waits_for_moveon_before_a_bcms_on(self):
        self._add(
            CowEvent(
                farm="ALH",
                event="FRESH",
                etag=ETAG,
                cow_id="42",
                event_date=dt.date(2024, 1, 1),
                gndr="F",
            ),
            CowEvent(
                farm="ALH",
                event="TRANSF",
                etag=ETAG,
                cow_id="42",
                event_date=dt.date(2026, 3, 1),
                remark="COF",
                gndr="F",
            ),
            HerdInventory(
                farm="COF",
                etag=ETAG,
                cow_id="42",
                edat=dt.date(2026, 3, 1),
                bdat=dt.date(2022, 1, 1),
                gender="F",
                cbrd=1,
            ),
            CtsOnHolding(farm="ALH", etag=ETAG, breed="HF", sex="F", dob=dt.date(2022, 1, 1)),
        )
        before = list_pending_movements(self.db, "COF")
        self.assertEqual(before["rows"], [])
        fresh = self.db.scalar(select(CowEvent).where(CowEvent.event == "FRESH"))
        self.assertEqual(fresh.farm, "ALH")

        self._add(
            CowEvent(
                farm="COF",
                event="MOVEON",
                etag=ETAG,
                cow_id="42",
                event_date=dt.date(2026, 5, 1),
                remark="COF",
                gndr="F",
                cbrd=1,
                bdat=dt.date(2022, 1, 1),
            )
        )
        cof = list_pending_movements(self.db, "COF")
        alh = list_pending_movements(self.db, "ALH")
        self.assertEqual([row["movement_type"] for row in cof["rows"]], ["move_on"])
        self.assertEqual(cof["rows"][0]["event_date"], "2026-05-01")
        self.assertEqual(cof["rows"][0]["recorded_on"], "COF")
        self.assertEqual([row["movement_type"] for row in alh["rows"]], ["move_off"])
        place = self.db.scalar(select(AnimalDashboardPlace))
        self.assertEqual(place.place, "COF")
        rows = self.db.execute(
            select(CowEvent.farm, CowEvent.event).order_by(CowEvent.id)
        ).all()
        self.assertEqual(
            [(farm, event) for farm, event in rows],
            [("ALH", "FRESH"), ("ALH", "TRANSF"), ("COF", "MOVEON")],
        )

    def test_reconcile_labels_expected_transfer_mismatches(self):
        self._add(
            CowEvent(
                farm="ALH",
                event="TRANSF",
                etag=ETAG,
                cow_id="42",
                event_date=dt.date(2026, 3, 1),
                remark="COF",
            ),
            CtsOnHolding(farm="ALH", etag=ETAG, breed="HF", sex="F"),
            HerdInventory(farm="COF", etag=ETAG, cow_id="42", edat=dt.date(2026, 3, 1), bdat=dt.date(2022, 1, 1)),
        )
        alh = reconcile_farm(self.db, "ALH")
        cof = reconcile_farm(self.db, "COF")
        self.assertEqual(alh["cts_only"][0]["exit_event"], "TRANSF")
        self.assertTrue(alh["cts_only"][0]["expected_mismatch"])
        self.assertEqual(cof["inventory_only"][0]["movement_note"], "TRANSF")
        self.assertTrue(cof["inventory_only"][0]["expected_mismatch"])

    def test_reported_leg_drops_out_of_pending(self):
        self._add(
            CowEvent(
                farm="BNK",
                event="MOVEOFF",
                etag=ETAG,
                event_date=dt.date(2026, 4, 2),
                remark="COF",
                cow_id="42",
            ),
            CtsReportedMovement(
                farm="ALH",
                movement_type="move_off",
                etag=ETAG,
                event_date=dt.date(2026, 4, 2),
                status="accepted",
            ),
        )
        alh = list_pending_movements(self.db, "ALH")
        cof = list_pending_movements(self.db, "COF")
        self.assertEqual(alh["rows"], [])
        self.assertEqual([row["movement_type"] for row in cof["rows"]], ["move_on"])


class XmlTests(unittest.TestCase):
    def test_move_off_and_move_on_use_regmovs_mtype(self):
        os.environ["CTS_CTWS_USERNAME_ALH"] = "user"
        os.environ["CTS_CTWS_PASSWORD_ALH"] = "secret"
        os.environ["CTS_HOLDING_ALH"] = "12/345/6789"
        off = build_reg_movs_xml(
            [
                {
                    "id": "move_off:ALH:UK123:2026-04-02",
                    "movement_type": "move_off",
                    "etag": ETAG,
                    "event_date": "2026-04-02",
                }
            ],
            farm="ALH",
            redact_password=True,
        )
        on = build_reg_movs_xml(
            [
                {
                    "id": "move_on:ALH:UK123:2026-04-02",
                    "movement_type": "move_on",
                    "etag": ETAG,
                    "event_date": "2026-04-02",
                }
            ],
            farm="ALH",
            redact_password=True,
        )
        self.assertIn('MType="off"', off)
        self.assertIn('MType="on"', on)
        self.assertIn("***", off)
        self.assertNotIn("secret", off)


class ContextHelperTests(unittest.TestCase):
    def test_waiting_moveon_is_separate_from_a_later_official_move(self):
        transf = _event(id=1, event="TRANSF", farm="ALH", remark="COF")
        ctx = build_movement_context([transf], {})
        self.assertIn(ETAG, ctx.waiting_moveon)
        self.assertEqual(ctx.legs, [])


if __name__ == "__main__":
    unittest.main()
