"""Calf pen table: gain to day 120, and scours and pneumonia by pen."""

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
from services.pen_gain_table import build_pen_gain_table  # noqa: E402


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

    def test_every_pen_from_100_to_136_is_listed_with_a_blank_gain(self):
        table = self._table()
        self.assertEqual([row["pen"] for row in table], list(range(100, 137)))
        for row in table:
            self.assertEqual(row["calves"], 0)
            self.assertIsNone(row["daily_gain"])
            self.assertEqual(row["scours"], 0)
            self.assertEqual(row["pneumonia"], 0)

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
        self.assertEqual(self._pen(100)["calves"], 1)
        self.assertEqual(self._pen(100)["daily_gain"], 0.43)
        self.assertEqual(self._pen(136)["calves"], 1)
        self.assertEqual(self._pen(136)["daily_gain"], 1.0)
        self.assertTrue(all(row["pen"] <= 136 for row in self._table()))

    def test_same_day_weights_keep_the_later_one_and_round_half_up(self):
        with get_session() as db:
            self._birth(db, "same", 40)
            self._event(db, "same", "MEASURE", self.born + dt.timedelta(days=40), remark="70")
            self._event(db, "same", "MEASURE", self.born + dt.timedelta(days=40), remark="90")
            self._birth(db, "round", 40)
            self._event(db, "round", "MEASURE", self.born + dt.timedelta(days=8), remark="41")
            self._inventory(db, "same", "101")
            self._inventory(db, "round", "102")
        self.assertEqual(self._pen(101)["daily_gain"], 1.25)
        self.assertEqual(self._pen(102)["daily_gain"], 0.13)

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
        row = self._pen(103)
        self.assertEqual(row["calves"], 0)
        self.assertIsNone(row["daily_gain"])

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
        self.assertEqual(self._pen(104)["daily_gain"], 1.0)
        self.assertIsNone(self._pen(105)["daily_gain"])

    def test_the_pen_comes_from_moves_at_the_later_weight(self):
        with get_session() as db:
            self._birth(db, "moved", 40)
            self._event(db, "moved", "MEASURE", self.born + dt.timedelta(days=10), remark="50")
            self._event(db, "moved", "MOVE", self.born + dt.timedelta(days=20), remark="f100t110")
            self._event(db, "moved", "MEASURE", self.born + dt.timedelta(days=30), remark="70")
            self._event(db, "moved", "MOVE", self.born + dt.timedelta(days=40), remark="F110T120")
            self._event(db, "moved", "MEASURE", self.born + dt.timedelta(days=130), remark="200")
            self._inventory(db, "moved", "136")
        self.assertEqual(self._pen(100)["calves"], 0)
        self.assertEqual(self._pen(110)["calves"], 1)
        self.assertEqual(self._pen(110)["daily_gain"], 1.0)
        self.assertEqual(self._pen(120)["calves"], 0)
        self.assertEqual(self._pen(136)["calves"], 0)

    def test_a_weight_on_the_move_day_uses_the_new_pen(self):
        with get_session() as db:
            self._birth(db, "day", 40)
            self._event(db, "day", "MOVE", self.born + dt.timedelta(days=15), remark="F100T108")
            self._event(db, "day", "MEASURE", self.born + dt.timedelta(days=15), remark="55")
        self.assertEqual(self._pen(108)["calves"], 1)
        self.assertEqual(self._pen(108)["daily_gain"], 1.0)
        self.assertEqual(self._pen(100)["calves"], 0)

    def test_same_day_moves_are_chained_back_to_the_pen_they_left(self):
        moved = self.born + dt.timedelta(days=10)
        with get_session() as db:
            for cow_id in ("early", "late"):
                self._birth(db, cow_id, 40)
                self._event(db, cow_id, "MOVE", moved, remark="F101T102")
                self._event(db, cow_id, "MOVE", moved, remark="F100T101")
            self._event(db, "early", "MEASURE", moved - dt.timedelta(days=1), remark="49")
            self._event(db, "late", "MEASURE", moved, remark="52")
        self.assertEqual(self._pen(100)["calves"], 1)
        self.assertEqual(self._pen(100)["daily_gain"], 1.0)
        self.assertEqual(self._pen(102)["calves"], 1)
        self.assertEqual(self._pen(102)["daily_gain"], 1.2)
        self.assertEqual(self._pen(101)["calves"], 0)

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
        self.assertEqual(self._pen(112)["calves"], 1)
        self.assertEqual(self._pen(112)["daily_gain"], 1.0)
        self.assertTrue(all(row["calves"] == 0 for row in self._table() if row["pen"] != 112))

    def test_two_calves_are_averaged_and_sorted_lowest_gain_first(self):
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
        table = self._table()
        ranked = [row["pen"] for row in table if row["daily_gain"] is not None]
        blanks = [row["pen"] for row in table if row["daily_gain"] is None]
        self.assertEqual(ranked, [120, 115, 110, 118])
        self.assertEqual(blanks, sorted(blanks))
        self.assertLess(table.index(self._pen_row(table, 118)), table.index(self._pen_row(table, blanks[0])))
        self.assertEqual(self._pen(110)["calves"], 2)
        self.assertEqual(self._pen(110)["daily_gain"], 0.75)
        self.assertEqual(self._pen(120)["daily_gain"], 0.25)
        self.assertEqual(self._pen(115)["daily_gain"], 0.5)
        self.assertEqual(self._pen(118)["calves"], 1)

    def _pen_row(self, table: list[dict], pen: int) -> dict:
        return next(row for row in table if row["pen"] == pen)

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
        self.assertEqual(early["scours"], 2)
        self.assertEqual(early["pneumonia"], 0)
        self.assertIsNone(early["daily_gain"])
        self.assertEqual(early["calves"], 0)
        self.assertEqual(later["pneumonia"], 2)
        self.assertEqual(later["scours"], 0)

    def test_age_uses_the_birth_file_when_the_event_date_disagrees(self):
        real_born = self.born
        fake_born = self.born + dt.timedelta(days=190)
        weighed = real_born + dt.timedelta(days=200)
        with get_session() as db:
            self._birth(db, "aged", 40, born=real_born)
            self._event(db, "aged", "MEASURE", weighed, remark="80", born=fake_born)
            self._event(db, "aged", "PNEU", weighed, born=fake_born)
            self._inventory(db, "aged", "109")
        row = self._pen(109)
        self.assertEqual(row["calves"], 0)
        self.assertIsNone(row["daily_gain"])
        self.assertEqual(row["pneumonia"], 0)

    def test_farm_filter_keeps_each_farm_separate(self):
        with get_session() as db:
            self._birth(db, "a", 40, farm="ALH")
            self._event(db, "a", "MEASURE", self.born + dt.timedelta(days=40), remark="80", farm="ALH")
            self._inventory(db, "a", "100", farm="ALH")
            self._birth(db, "a", 40, farm="COF")
            self._event(db, "a", "MEASURE", self.born + dt.timedelta(days=40), remark="60", farm="COF")
            self._inventory(db, "a", "100", farm="COF")
        self.assertEqual(self._pen(100)["calves"], 2)
        self.assertEqual(self._pen(100)["daily_gain"], 0.75)
        self.assertEqual(self._pen(100, ["ALH"])["daily_gain"], 1.0)
        self.assertEqual(self._pen(100, ["ALH"])["calves"], 1)
        self.assertEqual(self._pen(100, ["COF"])["daily_gain"], 0.5)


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
        self.assertIn("Daily gain", html)
        self.assertIn(">Scours<", html)
        self.assertIn(">Pneumonia<", html)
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
        self.assertEqual(len(pens), 37)
        first = pens[0]
        self.assertEqual(first["pen"], 100)
        self.assertEqual(first["calves"], 1)
        self.assertEqual(first["daily_gain"], 1.0)
        self.assertEqual(first["scours"], 0)
        self.assertEqual(first["pneumonia"], 0)
        self.assertIsNone(pens[1]["daily_gain"])
