"""Health calves (0-3 months) and youngstock Scours and Pneumonia tiles."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="health-bands-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

from services.auth import create_user  # noqa: E402
from services.database import CowEvent, get_session, init_db  # noqa: E402
from services.events_common import (  # noqa: E402
    _rearing_age_band,
    build_home_herd_summary,
    youngstock_health_issues,
)


def _birthday(on: dt.date, months: int) -> dt.date:
    """Birth date whose completed age on ``on`` is exactly ``months``."""
    month_index = on.month - 1 - months
    year = on.year + month_index // 12
    month = month_index % 12 + 1
    last = (dt.date(year + (month == 12), 1 if month == 12 else month + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(year, month, min(on.day, last))


class AgeBandTests(unittest.TestCase):
    def test_boundaries_split_calves_from_youngstock(self):
        on = dt.date(2026, 6, 15)
        self.assertEqual(_rearing_age_band(_birthday(on, 0), on), "calf")
        self.assertEqual(_rearing_age_band(_birthday(on, 2), on), "calf")
        self.assertEqual(_rearing_age_band(on - dt.timedelta(days=1), on), "calf")
        self.assertEqual(_rearing_age_band(_birthday(on, 3), on), "ys_3_6")
        self.assertEqual(_rearing_age_band(_birthday(on, 5), on), "ys_3_6")
        self.assertEqual(_rearing_age_band(_birthday(on, 6), on), "ys_6_12")
        self.assertEqual(_rearing_age_band(_birthday(on, 11), on), "ys_6_12")
        self.assertEqual(_rearing_age_band(_birthday(on, 12), on), "ys_12_plus")
        self.assertEqual(_rearing_age_band(_birthday(on, 20), on), "ys_12_plus")
        self.assertIsNone(_rearing_age_band(None, on))
        self.assertIsNone(_rearing_age_band(on, None))


class HealthTileCountTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()
            self._seed(db)

    def _add(
        self,
        db,
        *,
        event: str,
        cow_id: str,
        lact: int,
        months: int | None,
        days_ago: int = 0,
        farm: str = "ALH",
        remark: str | None = None,
        dest: str | None = None,
    ) -> None:
        event_day = self.today - dt.timedelta(days=days_ago)
        born = None if months is None else _birthday(event_day, months)
        if event == "DIED" and months is None and days_ago == 0:
            born = event_day - dt.timedelta(days=2)
        db.add(
            CowEvent(
                cow_id=cow_id,
                event=event,
                event_date=event_day,
                bdat=born,
                lact=lact,
                farm=farm,
                remark=remark,
                dest=dest,
            )
        )

    def _seed(self, db) -> None:
        # Two calf scours inside one episode, plus a separate episode.
        self._add(db, event="SCOURS", cow_id="c1", lact=0, months=2, days_ago=0)
        self._add(db, event="SCOURS", cow_id="c1", lact=0, months=2, days_ago=3)
        self._add(db, event="SCOURS", cow_id="c2", lact=0, months=1, days_ago=10)
        # Inside the 120-day window only.
        self._add(db, event="SCOURS", cow_id="c3", lact=0, months=2, days_ago=50)
        # SCOUR is not the Scours code.
        self._add(db, event="SCOUR", cow_id="c4", lact=0, months=1, days_ago=1)
        # Cow scours stay off the calf and youngstock tiles.
        self._add(db, event="SCOURS", cow_id="cow-s", lact=1, months=30, days_ago=1)
        # Youngstock bands, including the birthdays that start each band.
        self._add(db, event="SCOURS", cow_id="y3", lact=0, months=3, days_ago=1)
        self._add(db, event="PNEU", cow_id="y4", lact=0, months=4, days_ago=2)
        self._add(db, event="PNEU", cow_id="y4", lact=0, months=4, days_ago=12)
        self._add(db, event="PNEU", cow_id="y6", lact=0, months=6, days_ago=1)
        self._add(db, event="SCOURS", cow_id="y8", lact=0, months=8, days_ago=4)
        self._add(db, event="PNEU", cow_id="y12", lact=0, months=12, days_ago=1)
        self._add(db, event="SCOURS", cow_id="y14", lact=0, months=14, days_ago=2)
        # Cow mastitis still counts. A heifer mastitis case does not.
        self._add(db, event="MAST", cow_id="cow-m", lact=1, months=40, days_ago=1)
        self._add(db, event="MAST", cow_id="ys-m", lact=0, months=10, days_ago=1)
        # Deaths and certs.
        self._add(db, event="DIED", cow_id="d-calf", lact=0, months=2, days_ago=1)
        self._add(db, event="DIED", cow_id="d-3", lact=0, months=3, days_ago=1)
        self._add(db, event="DIED", cow_id="d-8", lact=0, months=8, days_ago=2)
        self._add(db, event="DIED", cow_id="d-13", lact=0, months=13, days_ago=3)
        self._add(db, event="DIED", cow_id="d-cert-calf", lact=0, months=1, days_ago=1, remark="CERT")
        self._add(db, event="DIED", cow_id="d-cert-3", lact=0, months=4, days_ago=2, remark="OFS")
        self._add(db, event="DIED", cow_id="d-cert-ys", lact=0, months=9, days_ago=2, remark="OFS")
        self._add(db, event="DIED", cow_id="d-cert-12", lact=0, months=13, days_ago=3, remark="CERT")
        self._add(db, event="DIED", cow_id="d-tb", lact=0, months=2, days_ago=1, remark="TB")
        self._add(db, event="DIED", cow_id="d-young", lact=0, months=None, days_ago=0)
        self._add(db, event="DIED", cow_id="d-cow", lact=2, months=40, days_ago=1, farm="BNK")

    def test_calves_and_youngstock_bands_and_cow_mastitis(self):
        with get_session() as db:
            summary = build_home_herd_summary(db)
        calves = summary["calves"]
        young = summary["youngstock"]
        alh = next(row for row in summary["farms"] if row["farm"] == "ALH")
        bnk = next(row for row in summary["farms"] if row["farm"] == "BNK")

        self.assertEqual(calves["scours"], 2)
        self.assertEqual(calves["scours_avg_30d_120"], 0.8)
        self.assertEqual(calves["pneumonia"], 0)
        self.assertEqual(calves["mortality"], 1)
        self.assertEqual(calves["certs"], 1)

        self.assertEqual(young["mortality"], 3)
        self.assertEqual(young["certs"], 3)
        self.assertEqual(young["scours"], 3)
        self.assertEqual(young["pneumonia"], 4)
        self.assertEqual(young["mortality_status"], "red")
        for band_key in (
            "ys_3_6",
            "ys_6_12",
            "ys_12_plus",
            "ys_certs",
            "ys_scours_3_6",
            "ys_pneu_3_6",
        ):
            self.assertNotIn(band_key, young)

        self.assertNotIn("ys_0_2", young)
        self.assertNotIn("ys_2_6", young)
        every_band = (
            "The problem was in 3 to 6 months, 6 to 12 months, and 12 months and over."
        )
        with get_session() as db:
            issues = youngstock_health_issues(db)
        by_label = {issue["label"]: issue for issue in issues}
        self.assertEqual(set(by_label), {"Mortality", "Certs", "Scours", "Pneumonia"})
        for issue in issues:
            self.assertEqual(issue["farm"], "Youngstock")
            self.assertEqual(issue["comment"], every_band)
        self.assertEqual(by_label["Mortality"]["value"], 3)
        self.assertEqual(by_label["Pneumonia"]["value"], 4)
        self.assertEqual(by_label["Mortality"]["href"], "/events/deaths")
        self.assertEqual(by_label["Certs"]["href"], "/events/sales?reason=OFS")
        self.assertEqual(by_label["Scours"]["href"], "/events/disease?disease=SCOURS")
        self.assertEqual(by_label["Pneumonia"]["href"], "/events/disease?disease=PNEU")
        self.assertEqual(alh["mastitis"], 1)
        self.assertEqual(alh["mortality"], 0)
        self.assertEqual(bnk["mortality"], 1)
        self.assertEqual(alh["certs"], 0)


class YoungstockIssueCommentTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()

    def _died(self, db, cow_id: str, months: int, days_ago: int) -> None:
        event_day = self.today - dt.timedelta(days=days_ago)
        db.add(
            CowEvent(
                cow_id=cow_id,
                event="DIED",
                event_date=event_day,
                bdat=_birthday(event_day, months),
                lact=0,
                farm="ALH",
            )
        )

    def test_comment_names_only_the_red_bands(self):
        with get_session() as db:
            for index in range(8):
                self._died(db, f"a{index}", 4, index)
            for index in range(2):
                self._died(db, f"b{index}", 8, index)
            for index in range(6):
                self._died(db, f"b-old{index}", 8, 50 + index)
            for index in range(3):
                self._died(db, f"c{index}", 14, index)
            for index in range(7):
                self._died(db, f"c-old{index}", 14, 60 + index)
            # A calf death stays off the youngstock tile.
            event_day = self.today - dt.timedelta(days=1)
            db.add(
                CowEvent(
                    cow_id="calf",
                    event="DIED",
                    event_date=event_day,
                    bdat=_birthday(event_day, 1),
                    lact=0,
                    farm="ALH",
                )
            )

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = youngstock_health_issues(db)
        self.assertEqual(summary["youngstock"]["mortality"], 13)
        self.assertEqual(summary["youngstock"]["mortality_status"], "red")
        self.assertEqual(summary["calves"]["mortality"], 1)
        self.assertEqual(
            [issue["label"] for issue in issues],
            ["Mortality"],
        )
        self.assertEqual(
            issues[0]["comment"],
            "The problem was in 3 to 6 months and 12 months and over.",
        )
        self.assertNotIn("6 to 12 months", issues[0]["comment"])

    def test_a_green_tile_does_not_raise_an_issue(self):
        with get_session() as db:
            for index in range(4):
                self._died(db, f"quiet{index}", 4, 40 + index)
        with get_session() as db:
            issues = youngstock_health_issues(db)
        self.assertEqual(issues, [])


class HealthPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="health-bands@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )

    def test_health_page_shows_calves_and_the_new_tiles(self):
        import app as dashboard

        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": "health-bands@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        page = client.get("/")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        health = html.split('id="home-health"', 1)[1].split("</section>", 1)[0]

        self.assertIn(">Calves<", health)
        self.assertIn(">0-3 months<", health)
        self.assertIn('aria-label="Calves Scours"', health)
        self.assertIn('aria-label="Calves Pneumonia"', health)
        self.assertIn('href="/events/disease?disease=SCOURS"', health)
        self.assertIn('href="/events/disease?disease=PNEU"', health)
        self.assertIn(">3 months and over<", health)
        self.assertIn('aria-label="Calves Certs"', health)
        for label in ("Mortality", "Certs", "Scours", "Pneumonia"):
            self.assertEqual(health.count(f'aria-label="Youngstock {label}"'), 1)
            self.assertEqual(health.count(f'aria-label="Calves {label}"'), 1)
        for label in ("3-6 months", "6-12 months", "12+ months", "3+ months", "0-2 months", "2-6 months"):
            self.assertNotIn(label, health)

        self.assertIn(">Mastitis<", health)
        self.assertIn(">Lameness<", health)
        self.assertIn(">Metritis<", health)
        self.assertIn(">Foot trim<", health)
        for farm in ("ALH", "BNK", "SFR", "PRK", "COF"):
            self.assertIn(f'/events/disease?farm={farm}&amp;disease=MAST', health)
            self.assertIn(f'aria-label="{farm} cow Mastitis"', health)


if __name__ == "__main__":
    unittest.main()
