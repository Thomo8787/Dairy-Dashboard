"""Calf pen table: last group and historical gain, scours, pneumonia and deaths."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="pen-gain-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.database import CowEvent, HerdBirth, HerdInventory, get_session, init_db  # noqa: E402
from services.pen_gain_table import LAST_GROUP_SIZE, build_pen_gain_table  # noqa: E402


class PenGainTableTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.born = dt.date(2026, 1, 1)
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            db.query(HerdInventory).delete()

    def _birth(
        self,
        db,
        cow_id: str,
        kg: float | None,
        *,
        born: dt.date | None = None,
        farm: str = "ALH",
    ) -> None:
        db.add(
            HerdBirth(
                cow_id=cow_id,
                farm=farm,
                bdat=self.born if born is None else born,
                birth_weight_kg=kg,
                gndr="F",
            )
        )

    def _event(
        self,
        db,
        cow_id: str,
        event: str,
        on: dt.date,
        *,
        remark: str | None = None,
        dest: str | None = None,
        born: dt.date | None = None,
        farm: str = "ALH",
        lact: int | None = 0,
        gndr: str = "F",
    ) -> None:
        db.add(
            CowEvent(
                cow_id=cow_id,
                event=event,
                event_date=on,
                bdat=self.born if born is None else born,
                lact=lact,
                farm=farm,
                remark=remark,
                dest=dest,
                gndr=gndr,
            )
        )

    def _inventory(self, db, cow_id: str, pen: str, *, farm: str = "ALH") -> None:
        db.add(HerdInventory(cow_id=cow_id, farm=farm, pen=pen, lact=0))

    def _table(self, farms: list[str] | None = None) -> list[dict]:
        with get_session() as db:
            return build_pen_gain_table(db, farms=farms)

    def _pen(self, number: int, farms: list[str] | None = None) -> dict:
        return next(row for row in self._table(farms) if row["pen"] == number)

    def test_a_pen_with_no_calves_and_no_cases_is_left_out(self):
        self.assertEqual(self._table(), [])

    def test_gain_uses_birth_weight_and_the_latest_weight_by_day_120(self):
        with get_session() as db:
            self._birth(db, "a", 40)
            self._event(db, "a", "MEASURE", self.born + dt.timedelta(days=40), remark="70")
            self._event(db, "a", "MEASURE", self.born + dt.timedelta(days=100), remark="82.5 kg")
            self._event(db, "a", "MEASURE", self.born + dt.timedelta(days=121), remark="200")
            self._event(db, "a", "MEASURE", self.born, remark="55")
            self._event(db, "edge", "MEASURE", self.born + dt.timedelta(days=120), remark="160")
            self._birth(db, "edge", 40)
            self._inventory(db, "a", "100")
            self._inventory(db, "edge", "136")
        last = self._pen(100)["last"]
        self.assertEqual(last["calves"], 1)
        self.assertEqual(last["daily_gain"], 0.43)
        self.assertEqual(self._pen(100)["historical"]["calves"], 0)
        self.assertIsNone(self._pen(100)["historical"]["daily_gain"])
        self.assertEqual(self._pen(136)["last"]["calves"], 1)
        self.assertEqual(self._pen(136)["last"]["daily_gain"], 1.0)
        self.assertEqual([row["pen"] for row in self._table()], [100, 136])

    def test_same_day_weights_keep_the_later_one_and_round_half_up(self):
        with get_session() as db:
            self._birth(db, "same", 40)
            self._event(db, "same", "MEASURE", self.born + dt.timedelta(days=40), remark="70")
            self._event(db, "same", "MEASURE", self.born + dt.timedelta(days=40), remark="90")
            self._birth(db, "round", 40)
            self._event(db, "round", "MEASURE", self.born + dt.timedelta(days=8), remark="41")
            self._inventory(db, "same", "101")
            self._inventory(db, "round", "102")
        self.assertEqual(self._pen(101)["last"]["daily_gain"], 1.25)
        self.assertEqual(self._pen(102)["last"]["daily_gain"], 0.13)

    def test_a_calf_without_a_usable_birth_weight_or_early_weight_does_not_count(self):
        with get_session() as db:
            self._birth(db, "blank", None)
            self._event(db, "blank", "MEASURE", self.born + dt.timedelta(days=40), remark="80")
            self._birth(db, "zero", 0)
            self._event(db, "zero", "MEASURE", self.born + dt.timedelta(days=40), remark="80")
            self._birth(db, "negative", -4)
            self._event(db, "negative", "MEASURE", self.born + dt.timedelta(days=40), remark="80")
            self._birth(db, "late", 40)
            self._event(db, "late", "MEASURE", self.born + dt.timedelta(days=121), remark="80")
            self._birth(db, "text", 40)
            self._event(db, "text", "MEASURE", self.born + dt.timedelta(days=40), remark="-40")
            self._event(db, "text", "FRESH", self.born + dt.timedelta(days=40), remark="80")
            self._inventory(db, "blank", "103")
            self._inventory(db, "zero", "103")
            self._inventory(db, "negative", "103")
            self._inventory(db, "late", "103")
            self._inventory(db, "text", "103")
        self.assertTrue(all(row["pen"] != 103 for row in self._table()))

    def test_a_later_birth_row_replaces_the_weight(self):
        with get_session() as db:
            self._birth(db, "h", 30)
            self._birth(db, "h", 46)
            self._event(db, "h", "MEASURE", self.born + dt.timedelta(days=20), remark="66")
            self._inventory(db, "h", "104")
            self._birth(db, "cleared", 40)
            self._birth(db, "cleared", None)
            self._event(db, "cleared", "MEASURE", self.born + dt.timedelta(days=20), remark="80")
            self._inventory(db, "cleared", "105")
        self.assertEqual(self._pen(104)["last"]["daily_gain"], 1.0)
        self.assertTrue(all(row["pen"] != 105 for row in self._table()))

    def test_the_pen_comes_from_moves_at_the_later_weight(self):
        with get_session() as db:
            self._birth(db, "moved", 40)
            self._event(db, "moved", "MEASURE", self.born + dt.timedelta(days=10), remark="50")
            self._event(db, "moved", "MOVE", self.born + dt.timedelta(days=20), remark="f100t110")
            self._event(db, "moved", "MEASURE", self.born + dt.timedelta(days=30), remark="70")
            self._event(db, "moved", "MOVE", self.born + dt.timedelta(days=40), remark="F110T120")
            self._event(db, "moved", "MEASURE", self.born + dt.timedelta(days=130), remark="200")
            self._inventory(db, "moved", "136")
        self.assertEqual([row["pen"] for row in self._table()], [110])
        self.assertEqual(self._pen(110)["last"]["calves"], 1)
        self.assertEqual(self._pen(110)["last"]["daily_gain"], 1.0)

    def test_a_weight_on_the_move_day_uses_the_new_pen(self):
        with get_session() as db:
            self._birth(db, "day", 40)
            self._event(db, "day", "MOVE", self.born + dt.timedelta(days=15), remark="F100T108")
            self._event(db, "day", "MEASURE", self.born + dt.timedelta(days=15), remark="55")
        self.assertEqual([row["pen"] for row in self._table()], [108])
        self.assertEqual(self._pen(108)["last"]["calves"], 1)
        self.assertEqual(self._pen(108)["last"]["daily_gain"], 1.0)

    def test_same_day_moves_are_chained_back_to_the_pen_they_left(self):
        moved = self.born + dt.timedelta(days=10)
        with get_session() as db:
            for cow_id in ("early", "late"):
                self._birth(db, cow_id, 40)
                self._event(db, cow_id, "MOVE", moved, remark="F101T102")
                self._event(db, cow_id, "MOVE", moved, remark="F100T101")
            self._event(db, "early", "MEASURE", moved - dt.timedelta(days=1), remark="49")
            self._event(db, "late", "MEASURE", moved, remark="52")
        self.assertEqual(self._pen(100)["last"]["calves"], 1)
        self.assertEqual(self._pen(100)["last"]["daily_gain"], 1.0)
        self.assertEqual(self._pen(102)["last"]["calves"], 1)
        self.assertEqual(self._pen(102)["last"]["daily_gain"], 1.2)
        self.assertTrue(all(row["pen"] != 101 for row in self._table()))

    def test_no_moves_uses_the_herd_file_pen(self):
        with get_session() as db:
            self._birth(db, "here", 40)
            self._event(db, "here", "MEASURE", self.born + dt.timedelta(days=10), remark="50")
            self._inventory(db, "here", "112.0")
            self._birth(db, "lost", 40)
            self._event(db, "lost", "MEASURE", self.born + dt.timedelta(days=10), remark="50")
            self._birth(db, "other", 40)
            self._event(db, "other", "MEASURE", self.born + dt.timedelta(days=10), remark="50")
            self._inventory(db, "other", "99")
        self.assertEqual([row["pen"] for row in self._table()], [112])
        self.assertEqual(self._pen(112)["last"]["calves"], 1)
        self.assertEqual(self._pen(112)["last"]["daily_gain"], 1.0)

    def test_two_calves_are_averaged_in_the_last_group(self):
        with get_session() as db:
            self._birth(db, "low", 40)
            self._event(db, "low", "MEASURE", self.born + dt.timedelta(days=40), remark="50")
            self._inventory(db, "low", "120")
            self._birth(db, "mid-a", 40)
            self._event(db, "mid-a", "MEASURE", self.born + dt.timedelta(days=40), remark="80")
            self._inventory(db, "mid-a", "110")
            self._birth(db, "mid-b", 40)
            self._event(db, "mid-b", "MEASURE", self.born + dt.timedelta(days=20), remark="50")
            self._inventory(db, "mid-b", "110")
            self._birth(db, "tie", 40)
            self._event(db, "tie", "MEASURE", self.born + dt.timedelta(days=40), remark="60")
            self._inventory(db, "tie", "115")
            self._birth(db, "bull", 40)
            self._event(db, "bull", "MEASURE", self.born + dt.timedelta(days=40), remark="80", gndr="M", lact=1)
            self._inventory(db, "bull", "118")
        self.assertEqual([row["pen"] for row in self._table()], [110, 115, 118, 120])
        self.assertEqual(self._pen(110)["last"]["calves"], 2)
        self.assertEqual(self._pen(110)["last"]["daily_gain"], 0.75)
        self.assertEqual(self._pen(110)["historical"]["calves"], 0)
        self.assertEqual(self._pen(120)["last"]["daily_gain"], 0.25)
        self.assertEqual(self._pen(115)["last"]["daily_gain"], 0.5)
        self.assertEqual(self._pen(118)["last"]["calves"], 1)

    def test_a_cow_weighing_is_left_out_of_the_calf_pens(self) -> None:
        with get_session() as db:
            self._birth(db, "cow", 40)
            self._event(
                db,
                "cow",
                "MEASURE",
                self.born + dt.timedelta(days=40),
                remark="80",
                lact=2,
            )
            self._inventory(db, "cow", "118")
        self.assertEqual(self._table(), [])

    def test_cases_follow_the_pen_and_stop_after_day_120(self):
        with get_session() as db:
            self._birth(db, "ill", 40)
            self._event(db, "ill", "SCOURS", self.born + dt.timedelta(days=9), remark="1")
            self._event(db, "ill", "SCOUR", self.born + dt.timedelta(days=12), remark="2")
            self._event(db, "ill", "MOVE", self.born + dt.timedelta(days=20), remark="F100T130")
            self._event(db, "ill", "PNEU", self.born + dt.timedelta(days=40))
            self._event(db, "ill", "PNEU", self.born + dt.timedelta(days=120))
            self._event(db, "ill", "SCOURS", self.born + dt.timedelta(days=121))
            self._event(db, "ill", "RESP", self.born + dt.timedelta(days=30))
            self._event(db, "ill", "PNEU", self.born - dt.timedelta(days=1))
        early = self._pen(100)
        later = self._pen(130)
        self.assertEqual(early["historical"]["scours"], 2)
        self.assertEqual(early["historical"]["pneumonia"], 0)
        self.assertEqual(early["last"]["scours"], 0)
        self.assertIsNone(early["last"]["daily_gain"])
        self.assertEqual(early["last"]["calves"], 0)
        self.assertEqual(later["historical"]["pneumonia"], 2)
        self.assertEqual(later["historical"]["scours"], 0)
        self.assertEqual(later["last"]["pneumonia"], 0)

    def test_age_uses_the_birth_file_when_the_event_date_disagrees(self):
        real_born = self.born
        fake_born = self.born + dt.timedelta(days=190)
        weighed = real_born + dt.timedelta(days=200)
        with get_session() as db:
            self._birth(db, "aged", 40, born=real_born)
            self._event(db, "aged", "MEASURE", weighed, remark="80", born=fake_born)
            self._event(db, "aged", "PNEU", weighed, born=fake_born)
            self._inventory(db, "aged", "109")
        self.assertEqual(self._table(), [])

    def test_farm_filter_keeps_each_farm_separate(self):
        with get_session() as db:
            self._birth(db, "a", 40, farm="ALH")
            self._event(db, "a", "MEASURE", self.born + dt.timedelta(days=40), remark="80", farm="ALH")
            self._inventory(db, "a", "100", farm="ALH")
            self._birth(db, "a", 40, farm="COF")
            self._event(db, "a", "MEASURE", self.born + dt.timedelta(days=40), remark="60", farm="COF")
            self._inventory(db, "a", "100", farm="COF")
        self.assertEqual(self._pen(100)["last"]["calves"], 2)
        self.assertEqual(self._pen(100)["last"]["daily_gain"], 0.75)
        self.assertEqual(self._pen(100, ["ALH"])["last"]["daily_gain"], 1.0)
        self.assertEqual(self._pen(100, ["ALH"])["last"]["calves"], 1)
        self.assertEqual(self._pen(100, ["COF"])["last"]["daily_gain"], 0.5)

    def test_last_group_is_the_latest_20_and_historical_excludes_them(self):
        with get_session() as db:
            for index in range(LAST_GROUP_SIZE + 1):
                cow_id = f"c{index:02d}"
                self._birth(db, cow_id, 40)
                age = 10 + index
                kg = 42 if index == 0 else 40 + age
                self._event(db, cow_id, "MEASURE", self.born + dt.timedelta(days=age), remark=str(kg))
                self._inventory(db, cow_id, "110")
            self._event(db, "c00", "SCOURS", self.born + dt.timedelta(days=12))
            self._event(db, "c00", "DIED", self.born + dt.timedelta(days=20))
            self._event(db, "c20", "PNEU", self.born + dt.timedelta(days=25))
            self._event(db, "c20", "DIED", self.born + dt.timedelta(days=31))
            self._birth(db, "loose", 40)
            self._event(db, "loose", "SCOURS", self.born + dt.timedelta(days=8))
            self._event(db, "loose", "DIED", self.born + dt.timedelta(days=15))
            self._inventory(db, "loose", "110")
            self._event(db, "c00", "DIED", self.born + dt.timedelta(days=16), remark="TB")
        row = self._pen(110)
        self.assertEqual(row["last"]["calves"], LAST_GROUP_SIZE)
        self.assertEqual(row["last"]["daily_gain"], 1.0)
        self.assertEqual(row["last"]["scours"], 0)
        self.assertEqual(row["last"]["pneumonia"], 1)
        self.assertEqual(row["last"]["deaths"], 1)
        self.assertEqual(row["historical"]["calves"], 1)
        self.assertEqual(row["historical"]["daily_gain"], 0.2)
        self.assertEqual(row["historical"]["scours"], 2)
        self.assertEqual(row["historical"]["pneumonia"], 0)
        self.assertEqual(row["historical"]["deaths"], 2)
        self.assertTrue(row["historical"]["alerts"]["daily_gain"])
        self.assertFalse(row["last"]["alerts"]["daily_gain"])
        self.assertTrue(row["historical"]["alerts"]["scours"])
        self.assertFalse(row["last"]["alerts"]["scours"])
        self.assertFalse(row["last"]["alerts"]["pneumonia"])
        self.assertTrue(row["historical"]["alerts"]["deaths"])
        self.assertFalse(row["last"]["alerts"]["deaths"])

    def test_same_day_tie_keeps_the_later_recorded_weight_in_the_last_group(self):
        weighed = self.born + dt.timedelta(days=40)
        with get_session() as db:
            for index in range(LAST_GROUP_SIZE + 1):
                cow_id = f"s{index:02d}"
                self._birth(db, cow_id, 40)
                self._event(db, cow_id, "MEASURE", weighed, remark="80")
                self._inventory(db, cow_id, "111")
        row = self._pen(111)
        self.assertEqual(row["last"]["calves"], LAST_GROUP_SIZE)
        self.assertEqual(row["historical"]["calves"], 1)
        self.assertEqual(row["last"]["daily_gain"], 1.0)
        self.assertEqual(row["historical"]["daily_gain"], 1.0)

    def test_deaths_follow_the_pen_and_the_dashboard_rules(self):
        with get_session() as db:
            self._birth(db, "kept", 40)
            self._event(db, "kept", "DIED", self.born + dt.timedelta(days=1))
            self._event(db, "kept", "DIED", self.born + dt.timedelta(days=120))
            self._inventory(db, "kept", "100")
            self._birth(db, "still", 40)
            self._event(db, "still", "DIED", self.born)
            self._inventory(db, "still", "100")
            for cow_id, remark, dest in (
                ("tb", "TB", None),
                ("car", "CAR11", None),
                ("ofs", "OFS", None),
                ("cert", "CERT BL", None),
                ("collector", None, "Cneild"),
                ("other", "OTHER", None),
                ("small", "SMALL", None),
                ("bvd", "BVD", None),
            ):
                self._birth(db, cow_id, 40)
                self._event(
                    db,
                    cow_id,
                    "DIED",
                    self.born + dt.timedelta(days=10),
                    remark=remark,
                    dest=dest,
                )
                self._inventory(db, cow_id, "100")
            self._birth(db, "late", 40)
            self._event(db, "late", "DIED", self.born + dt.timedelta(days=121))
            self._inventory(db, "late", "100")
            self._birth(db, "sold", 40)
            self._event(db, "sold", "SOLD", self.born + dt.timedelta(days=10))
            self._inventory(db, "sold", "100")
            self._birth(db, "moved", 40)
            self._event(db, "moved", "MOVE", self.born + dt.timedelta(days=12), remark="F100T120")
            self._event(db, "moved", "DIED", self.born + dt.timedelta(days=12))
            self._event(db, "moved", "DIED", self.born + dt.timedelta(days=11))
        early = self._pen(100)
        self.assertEqual(early["last"]["deaths"], 0)
        self.assertEqual(early["last"]["calves"], 0)
        self.assertEqual(early["historical"]["deaths"], 3)
        self.assertEqual(self._pen(120)["historical"]["deaths"], 1)

    def test_a_low_gain_and_a_high_case_rate_are_marked(self):
        with get_session() as db:
            self._birth(db, "fast", 40)
            self._event(db, "fast", "MEASURE", self.born + dt.timedelta(days=10), remark="50")
            self._inventory(db, "fast", "100")
            for _ in range(3):
                self._event(db, "fast", "SCOURS", self.born + dt.timedelta(days=6))
            self._birth(db, "slow", 40)
            self._event(db, "slow", "MEASURE", self.born + dt.timedelta(days=10), remark="46")
            self._inventory(db, "slow", "101")
            for _ in range(5):
                self._event(db, "slow", "SCOURS", self.born + dt.timedelta(days=6))
            self._event(db, "slow", "DIED", self.born + dt.timedelta(days=40))
            self._event(db, "slow", "PNEU", self.born + dt.timedelta(days=8))
            self._event(db, "slow", "PNEU", self.born + dt.timedelta(days=9))
        fast = self._pen(100)["last"]
        slow = self._pen(101)["last"]
        self.assertEqual(fast["daily_gain"], 1.0)
        self.assertEqual(slow["daily_gain"], 0.6)
        self.assertFalse(fast["alerts"]["daily_gain"])
        self.assertTrue(slow["alerts"]["daily_gain"])
        self.assertFalse(fast["alerts"]["scours"])
        self.assertTrue(slow["alerts"]["scours"])
        self.assertFalse(fast["alerts"]["pneumonia"])
        self.assertTrue(slow["alerts"]["pneumonia"])
        self.assertFalse(fast["alerts"]["deaths"])
        self.assertTrue(slow["alerts"]["deaths"])
        self.assertFalse(self._pen(100)["historical"]["alerts"]["scours"])
        self.assertFalse(self._pen(101)["historical"]["alerts"]["deaths"])


class PenGainPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as dashboard

        init_db()
        cls.client = dashboard.app.test_client()
        create_user(
            email="pen-gain@example.com",
            password="test-pass-123",
            permissions={"perm_events": True},
        )
        login = cls.client.post(
            "/login",
            data={"email": "pen-gain@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def test_weights_page_keeps_the_dot_chart_and_adds_the_pen_table(self):
        page = self.client.get("/events/weights")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        scatter = html.index('id="weights-scatter"')
        pens = html.index('id="pen-panel"')
        self.assertLess(scatter, pens)
        self.assertIn("Calf pens", html)
        self.assertIn(">DLWG<", html)
        self.assertIn(">Scours<", html)
        self.assertIn(">Pneumonia<", html)
        self.assertIn(">Deaths<", html)
        self.assertIn('data-sort="last_deaths"', html)
        self.assertIn('data-sort="historical_scours"', html)
        self.assertIn("is-alert", html)
        self.assertIn("latest 20", html)
        self.assertIn("Every weight", html)

    def test_weights_api_returns_the_pen_table(self):
        born = dt.date(2026, 3, 1)
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            db.query(HerdInventory).delete()
            db.add(HerdBirth(cow_id="api", farm="ALH", bdat=born, birth_weight_kg=40))
            db.add(
                CowEvent(
                    cow_id="api",
                    event="MEASURE",
                    event_date=born + dt.timedelta(days=40),
                    bdat=born,
                    farm="ALH",
                    remark="80",
                    lact=0,
                )
            )
            db.add(HerdInventory(cow_id="api", farm="ALH", pen="100", lact=0))
        response = self.client.get("/events/api/weights?farm=ALH")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertIn("ages", payload)
        self.assertIn("points", payload)
        pens = payload["pens"]
        self.assertEqual(len(pens), 1)
        first = pens[0]
        self.assertEqual(first["pen"], 100)
        self.assertEqual(first["last"]["calves"], 1)
        self.assertEqual(first["last"]["daily_gain"], 1.0)
        self.assertEqual(first["last"]["scours"], 0)
        self.assertEqual(first["last"]["pneumonia"], 0)
        self.assertEqual(first["last"]["deaths"], 0)
        self.assertEqual(first["historical"]["calves"], 0)
        self.assertIsNone(first["historical"]["daily_gain"])
        self.assertEqual(first["historical"]["deaths"], 0)
        self.assertFalse(first["last"]["alerts"]["daily_gain"])
