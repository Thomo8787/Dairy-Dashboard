"""Parity, semen and insemination protocol filters on the conception reports.

TAi is a BRED whose DairyComp breeding code, events column B
(cow_events.b), is O. SFR records TAi as V. Every other service is a heat.
Monthly, Sire and Technician Conception all filter on parity, semen and
protocol.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="conception-filters-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services import conception_report  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.conception_report import conception_tables, lactation_services  # noqa: E402
from services.database import BreedingSireClassification, CowEvent, get_session, init_db  # noqa: E402
from services.events_common import is_timed_ai_service  # noqa: E402

import app as dashboard  # noqa: E402

MONTH = "2026-03"


def _served(db, farm, cow_id, day, *, lact, b=None, remark=None, technician=None, outcome="preg"):
    common = {"cow_id": cow_id, "farm": farm, "lact": lact}
    db.add(CowEvent(event="BRED", event_date=day, remark=remark, technician=technician, b=b, **common))
    result = "PREG" if outcome == "preg" else "OPEN"
    db.add(CowEvent(event=result, event_date=day + dt.timedelta(days=35), **common))


def _seed():
    day = dt.date(2026, 3, 5)
    with get_session() as db:
        db.query(CowEvent).delete()
        db.query(BreedingSireClassification).delete()
        _served(db, "ALH", "1", day, lact=2, b="O", remark="ANGUS.b", technician="Ann")
        _served(db, "ALH", "2", day, lact=2, b=None, remark="VOGUE.s", technician="Bob", outcome="open")
        _served(db, "SFR", "3", day, lact=1, b="V", remark="VOGUE.s", technician="Ann")
        _served(db, "SFR", "4", day, lact=1, b="O", remark="ANGUS.b", technician="Bob", outcome="open")
        _served(db, "ALH", "5", day, lact=0, b="o", remark="ANGUS.b", technician="Ann")
    conception_report._CACHE.update({"stamp": None, "cube": None})


def _tables(**kwargs):
    with get_session() as db:
        return conception_tables(db, kwargs.pop("farms", None), MONTH, MONTH, **kwargs)


def _month_totals(data):
    return {
        table["farm"]: (table["total"]["preg"], table["total"]["open"])
        for table in data["month_tables"]
    }


def _rows(table):
    return {row["label"]: (row["preg"], row["open"]) for row in table["rows"]}


class TimedAiHelperTests(unittest.TestCase):
    def test_code_o_is_timed_ai_except_on_sfr(self):
        self.assertTrue(is_timed_ai_service("ALH", "O"))
        self.assertTrue(is_timed_ai_service("BNK", " o "))
        self.assertFalse(is_timed_ai_service("SFR", "O"))
        self.assertFalse(is_timed_ai_service("ALH", "V"))

    def test_sfr_uses_v(self):
        self.assertTrue(is_timed_ai_service("SFR", "V"))
        self.assertTrue(is_timed_ai_service("SFR", "v"))

    def test_blank_or_other_codes_are_heats(self):
        for code in (None, "", "  ", "T", "X"):
            self.assertFalse(is_timed_ai_service("ALH", code))

    def test_a_same_day_tai_bred_makes_the_service_tai(self):
        day = dt.date(2026, 3, 5)
        services = lactation_services(
            [
                (day, "BRED", "VOGUE.s", "Ann", None),
                (day, "BRED", None, None, "O"),
                (day + dt.timedelta(days=35), "PREG", None, None, None),
            ],
            None,
            "ALH",
        )
        self.assertEqual(services, [(day, "VOGUE", "Ann", "preg", "dairy", "tai")])


class ConceptionFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        _seed()

    def test_no_filters_keep_the_old_monthly_tables(self):
        data = _tables()
        self.assertEqual(_month_totals(data)["ALH"], (1, 1))
        self.assertEqual(_month_totals(data)["SFR"], (1, 1))
        self.assertEqual(_month_totals(data)["WWF"], (1, 0))

    def test_monthly_parity_picks_the_cow_or_heifer_tables(self):
        cows = _month_totals(_tables(parities=["cows"]))
        self.assertNotIn("WWF", cows)
        self.assertIn("ALH", cows)
        young = _month_totals(_tables(parities=["youngstock"]))
        self.assertEqual(list(young), ["WWF"])

    def test_monthly_semen_filter(self):
        beef = _month_totals(_tables(semen=["beef"]))
        self.assertEqual(beef["ALH"], (1, 0))
        self.assertEqual(beef["SFR"], (0, 1))
        self.assertEqual(beef["WWF"], (1, 0))
        dairy = _month_totals(_tables(semen=["dairy"]))
        self.assertEqual(dairy["ALH"], (0, 1))
        self.assertEqual(dairy["SFR"], (1, 0))
        self.assertEqual(dairy["WWF"], (0, 0))

    def test_monthly_protocol_uses_v_on_sfr(self):
        tai = _month_totals(_tables(protocols=["tai"]))
        self.assertEqual(tai["ALH"], (1, 0))
        self.assertEqual(tai["SFR"], (1, 0))
        self.assertEqual(tai["WWF"], (1, 0))
        heat = _month_totals(_tables(protocols=["heat"]))
        self.assertEqual(heat["ALH"], (0, 1))
        self.assertEqual(heat["SFR"], (0, 1))
        self.assertEqual(heat["WWF"], (0, 0))

    def test_sire_protocol_filter(self):
        data = _tables(protocols=["tai"])
        self.assertEqual(_rows(data["sire"]), {"ANGUS": (2, 0), "VOGUE": (1, 0)})

    def test_technician_semen_and_protocol_filters(self):
        self.assertEqual(_rows(_tables()["technician"]), {"Ann": (3, 0), "Bob": (0, 2)})
        self.assertEqual(_rows(_tables(semen=["beef"])["technician"]), {"Ann": (2, 0), "Bob": (0, 1)})
        self.assertEqual(_rows(_tables(semen=["dairy"])["technician"]), {"Ann": (1, 0), "Bob": (0, 1)})
        self.assertEqual(_rows(_tables(protocols=["heat"])["technician"]), {"Bob": (0, 2)})
        self.assertEqual(
            _rows(_tables(protocols=["tai"], semen=["dairy"], parities=["cows"])["technician"]),
            {"Ann": (1, 0)},
        )

    def test_unknown_values_fall_back_to_both(self):
        self.assertEqual(_month_totals(_tables(protocols=["nope"])), _month_totals(_tables()))


class ConceptionPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        _seed()
        cls.user = create_user(
            email="conception-filters@example.com",
            password="test-pass-123",
            permissions={"perm_events": True},
        )

    def _client(self):
        client = dashboard.app.test_client()
        response = client.post("/login", data={"email": self.user.email, "password": "test-pass-123"})
        self.assertEqual(response.status_code, 302)
        return client

    def test_every_view_shows_parity_semen_and_protocol(self):
        client = self._client()
        for path in ("/fertility/monthly", "/fertility/sire", "/fertility/technician"):
            html = client.get(path).get_data(as_text=True)
            for slicer in ('id="parity-slicer"', 'id="semen-slicer"', 'id="protocol-slicer"'):
                self.assertEqual(html.count(slicer), 1, (path, slicer))
            self.assertIn(">Insemination Protocol<", html)
            self.assertIn('data-value="tai"', html)
            self.assertIn('data-value="heat"', html)
            self.assertIn('params.append("protocol", value)', html)

    def test_api_reads_the_protocol_parameter(self):
        client = self._client()
        data = client.get(
            f"/fertility/api/conception?from={MONTH}&to={MONTH}&protocol=heat"
        ).get_json()
        self.assertEqual(_rows(data["technician"]), {"Bob": (0, 2)})


if __name__ == "__main__":
    unittest.main()
