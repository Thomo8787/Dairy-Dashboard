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
from services.database import CowEvent, HerdInventory, get_session, init_db  # noqa: E402
from services.events_common import (  # noqa: E402
    DISEASE_FILTER_OPTIONS,
    FARM_HEALTH_ALWAYS_GREEN,
    _lower_is_better_band,
    _rearing_age_band,
    _short_day,
    build_events_page_report,
    build_home_herd_summary,
    disease_db_event_types,
    disease_episode_code,
    filter_disease_episode_records,
    health_issues,
    youngstock_health_issues,
    youngstock_health_by_farm,
)
from services.farms import HERD_FARM_OPTIONS  # noqa: E402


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
        cbrd: int | None = 1,
        gndr: str | None = "F",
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
                cbrd=cbrd,
                gndr=gndr,
            )
        )

    def _seed(self, db) -> None:
        # Two calf scours inside one episode, plus a separate episode.
        self._add(db, event="SCOURS", cow_id="c1", lact=0, months=2, days_ago=0)
        self._add(db, event="SCOURS", cow_id="c1", lact=0, months=2, days_ago=3)
        self._add(db, event="SCOURS", cow_id="c2", lact=0, months=1, days_ago=10)
        # In the 90 days before the last 30. The last 30 days stay out of the baseline.
        self._add(db, event="SCOURS", cow_id="c3", lact=0, months=2, days_ago=50)
        # SCOUR is the same disease as SCOURS.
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
        # Two days old. Calf mortality counts from day 1, so this is included.
        self._add(db, event="DIED", cow_id="d-young", lact=0, months=None, days_ago=0)
        self._add(db, event="DIED", cow_id="d-cow", lact=2, months=40, days_ago=1, farm="BNK")

    def test_calves_and_youngstock_bands_and_cow_mastitis(self):
        with get_session() as db:
            summary = build_home_herd_summary(db)
        calves = summary["calves"]
        young = summary["youngstock"]
        alh = next(row for row in summary["farms"] if row["farm"] == "ALH")
        bnk = next(row for row in summary["farms"] if row["farm"] == "BNK")

        self.assertEqual(calves["scours"], 3)
        self.assertEqual(calves["scours_avg_30d_120"], 0.3)
        self.assertEqual(calves["pneumonia"], 0)
        self.assertEqual(calves["mortality"], 2)
        self.assertEqual(calves["certs"], 1)
        self.assertEqual(calves["mortality_title"], "Count in the last 30 days")
        self.assertEqual(calves["scours_title"], "Count in the last 30 days")

        self.assertEqual(young["mortality"], 3)
        self.assertEqual(young["certs"], 3)
        self.assertEqual(young["scours"], 3)
        self.assertEqual(young["pneumonia"], 4)
        self.assertEqual(young["mortality_title"], "Count in the last 30 days")
        self.assertEqual(young["certs_title"], "Count in the last 30 days")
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
            if issue["label"] == "Pneumonia":
                self.assertTrue(issue["comment"].startswith(every_band + " "))
            else:
                self.assertEqual(issue["comment"], every_band)
        self.assertEqual(by_label["Mortality"]["value"], 3)
        self.assertEqual(by_label["Pneumonia"]["value"], 4)
        self.assertEqual(by_label["Mortality"]["href"], "/events/deaths?stock=youngstock")
        self.assertEqual(by_label["Certs"]["href"], "/events/sales?reason=OFS")
        self.assertEqual(
            by_label["Scours"]["href"],
            "/events/disease?disease=SCOURS&stock=youngstock",
        )
        self.assertEqual(
            by_label["Pneumonia"]["href"],
            "/events/disease?disease=PNEU&stock=youngstock",
        )
        self.assertEqual(alh["mastitis"], 1)
        self.assertEqual(alh["mortality"], 0)
        self.assertEqual(bnk["mortality"], 1)
        self.assertEqual(alh["certs"], 0)
        self.assertEqual(alh["pneumonia"], 0)
        self.assertEqual(alh["da"], 0)
        self.assertEqual(alh["milk_fever"], 0)
        self.assertNotIn("da", calves)
        self.assertNotIn("milk_fever", calves)
        self.assertNotIn("milk_fever", young)
        self.assertEqual(young["da"], 0)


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
                cbrd=1,
                gndr="F",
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
                    cbrd=1,
                    gndr="F",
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


class MastitisAndCalfIssueTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()

    def _add(
        self,
        db,
        *,
        event: str,
        cow_id: str,
        lact: int,
        months: int,
        days_ago: int,
        farm: str = "ALH",
        remark: str | None = None,
        cbrd: int | None = 1,
        gndr: str | None = "F",
    ) -> None:
        event_day = self.today - dt.timedelta(days=days_ago)
        db.add(
            CowEvent(
                cow_id=cow_id,
                event=event,
                event_date=event_day,
                bdat=_birthday(event_day, months),
                lact=lact,
                farm=farm,
                remark=remark,
                cbrd=cbrd,
                gndr=gndr,
            )
        )

    def test_mastitis_is_one_issue_per_red_farm_and_is_not_split(self):
        with get_session() as db:
            # Two treatments inside one episode, one Uddermint and one antibiotic.
            self._add(db, event="MAST", cow_id="m1", lact=2, months=40, days_ago=1, remark="UDD")
            self._add(db, event="MAST", cow_id="m1", lact=2, months=40, days_ago=4, remark="PEN")
            # A later episode on another cow.
            self._add(db, event="MAST", cow_id="m2", lact=3, months=50, days_ago=12, remark="UDMINT")
            # A heifer case stays off the cow tile.
            self._add(db, event="MAST", cow_id="h1", lact=0, months=8, days_ago=1)
            # Enough older cases that this farm stays under the red band.
            for index in range(20):
                self._add(
                    db,
                    event="MAST",
                    cow_id=f"quiet{index}",
                    lact=1,
                    months=30,
                    days_ago=40 + index,
                    farm="BNK",
                )
            self._add(db, event="MAST", cow_id="bnk-now", lact=1, months=30, days_ago=2, farm="BNK")

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = health_issues(db)
        alh = next(row for row in summary["farms"] if row["farm"] == "ALH")
        bnk = next(row for row in summary["farms"] if row["farm"] == "BNK")
        mastitis = [issue for issue in issues if issue["label"] == "Mastitis"]
        self.assertEqual(alh["mastitis"], 2)
        self.assertEqual(alh["mastitis_status"], "red")
        self.assertEqual(bnk["mastitis_status"], "green")
        self.assertEqual(
            [(issue["farm"], issue["metric"], issue["value"], issue["href"]) for issue in mastitis],
            [("ALH", "mastitis", 2, "/events/disease?farm=ALH&disease=MAST&stock=dairy")],
        )
        # The earlier treatment in the first episode is PEN, so that episode is Abx.
        self.assertEqual(
            mastitis[0]["comment"],
            "1 was treated with Uddermint and 1 with Antibiotics. None were repeat cases.",
        )
        self.assertEqual(len(mastitis), 1)

    def test_a_yellow_mastitis_tile_is_not_an_issue(self):
        with get_session() as db:
            # 11 against 30 episodes in the prior 90 days is 1.1 times the average: yellow.
            for index in range(11):
                self._add(db, event="MAST", cow_id=f"now{index}", lact=1, months=40, days_ago=index % 20)
            for index in range(30):
                self._add(
                    db,
                    event="MAST",
                    cow_id=f"old{index}",
                    lact=1,
                    months=40,
                    days_ago=40 + index,
                )
        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = [issue for issue in health_issues(db) if issue["metric"] == "mastitis"]
        alh = next(row for row in summary["farms"] if row["farm"] == "ALH")
        self.assertEqual(alh["mastitis"], 11)
        self.assertEqual(alh["mastitis_status"], "yellow")
        self.assertEqual(issues, [])

    def test_calf_scours_and_pneumonia_follow_the_tiles(self):
        with get_session() as db:
            # Two scours inside 7 days are one episode. A later one is another.
            self._add(db, event="SCOURS", cow_id="c1", lact=0, months=1, days_ago=1)
            self._add(db, event="SCOURS", cow_id="c1", lact=0, months=1, days_ago=6)
            self._add(db, event="SCOURS", cow_id="c2", lact=0, months=2, days_ago=8)
            # SCOUR is the same tile code. A cow case stays off the calf tile.
            self._add(db, event="SCOUR", cow_id="c3", lact=0, months=1, days_ago=1)
            self._add(db, event="SCOURS", cow_id="cow", lact=2, months=40, days_ago=1)
            # Pneumonia repeats inside 7 days count once. An older case is the baseline.
            self._add(db, event="PNEU", cow_id="p1", lact=0, months=2, days_ago=2)
            self._add(db, event="PNEU", cow_id="p1", lact=0, months=2, days_ago=5)
            for index in range(8):
                self._add(db, event="PNEU", cow_id=f"p-old{index}", lact=0, months=1, days_ago=50 + index)

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = health_issues(db)
        calves = summary["calves"]
        by_metric = {issue["metric"]: issue for issue in issues}
        self.assertEqual(calves["scours"], 3)
        self.assertEqual(calves["scours_status"], "red")
        self.assertEqual(calves["pneumonia"], 1)
        self.assertEqual(calves["pneumonia_status"], "green")
        self.assertEqual(by_metric["calf_scours"]["farm"], "Dairy calves")
        self.assertEqual(by_metric["calf_scours"]["label"], "Scours")
        self.assertEqual(by_metric["calf_scours"]["value"], calves["scours"])
        self.assertEqual(by_metric["calf_scours"]["value_text"], "3")
        self.assertEqual(
            by_metric["calf_scours"]["href"],
            "/events/disease?disease=SCOURS&stock=calves",
        )
        self.assertEqual(by_metric["calf_scours"]["comment"], "")
        self.assertNotIn("calf_pneumonia", by_metric)

    def test_youngstock_scours_comment_names_only_the_red_bands(self):
        with get_session() as db:
            for index in range(6):
                self._add(db, event="SCOURS", cow_id=f"a{index}", lact=0, months=4, days_ago=index)
            for index in range(2):
                self._add(db, event="SCOURS", cow_id=f"b{index}", lact=0, months=8, days_ago=index)
            for index in range(8):
                self._add(db, event="SCOURS", cow_id=f"b-old{index}", lact=0, months=8, days_ago=40 + index)
            for index in range(4):
                self._add(db, event="SCOURS", cow_id=f"c{index}", lact=0, months=14, days_ago=index)
            # A calf case stays off the youngstock issue.
            self._add(db, event="SCOURS", cow_id="calf", lact=0, months=1, days_ago=1)

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = [issue for issue in health_issues(db) if issue["metric"] == "ys_scours"]
        self.assertEqual(summary["youngstock"]["scours_status"], "red")
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["farm"], "Youngstock")
        self.assertEqual(issues[0]["label"], "Scours")
        self.assertEqual(issues[0]["value"], summary["youngstock"]["scours"])
        self.assertEqual(
            issues[0]["comment"],
            "The problem was in 3 to 6 months and 12 months and over.",
        )
        self.assertNotIn("6 to 12 months", issues[0]["comment"])


class DisplacedAbomasumAndMilkFeverTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()

    def _add(
        self,
        db,
        *,
        event: str,
        cow_id: str,
        lact: int,
        months: int,
        days_ago: int,
        farm: str = "ALH",
        cbrd: int | None = 1,
        gndr: str | None = "F",
    ) -> None:
        event_day = self.today - dt.timedelta(days=days_ago)
        db.add(
            CowEvent(
                cow_id=cow_id,
                event=event,
                event_date=event_day,
                bdat=_birthday(event_day, months),
                lact=lact,
                farm=farm,
                cbrd=cbrd,
                gndr=gndr,
            )
        )

    def test_episodes_by_group_and_the_seven_day_gap(self):
        with get_session() as db:
            # Two cow DAs seven days apart are one episode. Eight days is two.
            self._add(db, event="DA", cow_id="cow-gap", lact=2, months=40, days_ago=0)
            self._add(db, event="DA", cow_id="cow-gap", lact=2, months=40, days_ago=7)
            self._add(db, event="DA", cow_id="cow-new", lact=3, months=50, days_ago=0)
            self._add(db, event="DA", cow_id="cow-new", lact=3, months=50, days_ago=8)
            # The same animal on another farm is a separate episode.
            self._add(db, event="DA", cow_id="cow-gap", lact=2, months=40, days_ago=1, farm="BNK")
            # A DA in the 90 days before the last 30.
            self._add(db, event="DA", cow_id="cow-old", lact=1, months=36, days_ago=60, farm="SFR")
            # Calf DA is not a tile. Youngstock DA is one tile across the bands.
            self._add(db, event="DA", cow_id="calf-da", lact=0, months=2, days_ago=1)
            self._add(db, event="DA", cow_id="ys-3", lact=0, months=3, days_ago=1)
            self._add(db, event="DA", cow_id="ys-3", lact=0, months=3, days_ago=4)
            self._add(db, event="DA", cow_id="ys-8", lact=0, months=8, days_ago=2)
            self._add(db, event="DA", cow_id="ys-14", lact=0, months=14, days_ago=3)
            self._add(db, event="DA", cow_id="ys-old", lact=0, months=10, days_ago=70)
            # Milk fever is cows only.
            self._add(db, event="MF", cow_id="cow-mf", lact=4, months=60, days_ago=2, farm="COF")
            self._add(db, event="MF", cow_id="cow-mf", lact=4, months=60, days_ago=5, farm="COF")
            self._add(db, event="MF", cow_id="ys-mf", lact=0, months=9, days_ago=1)
            self._add(db, event="MF", cow_id="calf-mf", lact=0, months=1, days_ago=1)
            # Cow pneumonia uses the same episode gap and stays off the rearing tiles.
            self._add(db, event="PNEU", cow_id="cow-p", lact=1, months=30, days_ago=1, farm="PRK")
            self._add(db, event="PNEU", cow_id="cow-p", lact=1, months=30, days_ago=6, farm="PRK")
            self._add(db, event="PNEU", cow_id="calf-p", lact=0, months=1, days_ago=1)
            self._add(db, event="PNEU", cow_id="ys-p", lact=0, months=5, days_ago=1)

        with get_session() as db:
            summary = build_home_herd_summary(db)
        farms = {row["farm"]: row for row in summary["farms"]}
        self.assertEqual(farms["ALH"]["da"], 3)
        self.assertEqual(farms["ALH"]["da_avg_30d_120"], 0.0)
        self.assertEqual(farms["BNK"]["da"], 1)
        self.assertEqual(farms["SFR"]["da"], 0)
        self.assertEqual(farms["SFR"]["da_avg_30d_120"], 0.3)
        self.assertEqual(farms["COF"]["milk_fever"], 1)
        self.assertEqual(farms["ALH"]["milk_fever"], 0)
        self.assertEqual(farms["PRK"]["pneumonia"], 1)
        self.assertEqual(farms["ALH"]["pneumonia"], 0)
        self.assertEqual(summary["calves"]["pneumonia"], 1)
        self.assertEqual(summary["youngstock"]["pneumonia"], 1)
        self.assertEqual(summary["youngstock"]["da"], 3)
        self.assertEqual(summary["youngstock"]["da_avg_30d_120"], 0.3)
        self.assertNotIn("da", summary["calves"])
        self.assertNotIn("milk_fever", summary["calves"])
        self.assertNotIn("milk_fever", summary["youngstock"])
        for band_key in ("ys_da_3_6", "ys_da_6_12", "ys_da_12_plus"):
            self.assertNotIn(band_key, summary["youngstock"])

    def test_a_red_youngstock_da_tile_names_the_age_band(self):
        with get_session() as db:
            for index in range(5):
                self._add(db, event="DA", cow_id=f"mid-{index}", lact=0, months=8, days_ago=index)
            self._add(db, event="DA", cow_id="older", lact=0, months=14, days_ago=40)
            self._add(db, event="DA", cow_id="calf", lact=0, months=2, days_ago=1)
            self._add(db, event="MF", cow_id="heifer-mf", lact=0, months=8, days_ago=1)

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = health_issues(db)
        da_issues = [issue for issue in issues if issue["metric"] == "ys_da"]
        self.assertEqual(summary["youngstock"]["da"], 5)
        self.assertEqual(summary["youngstock"]["da_status"], "red")
        self.assertNotIn("da", summary["calves"])
        self.assertEqual(len(da_issues), 1)
        issue = da_issues[0]
        self.assertEqual(issue["farm"], "Youngstock")
        self.assertEqual(issue["label"], "Displaced abomasum")
        self.assertEqual(issue["comment"], "The problem was in 6 to 12 months.")
        self.assertNotIn("3 to 6 months", issue["comment"])
        self.assertNotIn("12 months and over", issue["comment"])
        self.assertEqual(
            issue["href"],
            "/events/disease?disease=DA&stock=youngstock",
        )
        self.assertEqual(issue["value"], 5)
        self.assertFalse(any(issue["label"] == "Milk fever" for issue in issues))
        self.assertFalse(
            any(
                issue["farm"] in {"Calves", "Dairy calves"} and issue["label"] == "Displaced abomasum"
                for issue in issues
            )
        )




class HealthBaselineWindowTests(unittest.TestCase):
    """The Health bottom number is the 90 days before the last 30, divided by 3."""

    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()

    def _add(
        self,
        db,
        *,
        event: str,
        cow_id: str,
        days_ago: int,
        lact: int = 2,
        farm: str = "ALH",
        months: int = 40,
    ) -> None:
        event_day = self.today - dt.timedelta(days=days_ago)
        db.add(
            CowEvent(
                cow_id=cow_id,
                event=event,
                event_date=event_day,
                bdat=_birthday(event_day, months),
                lact=lact,
                farm=farm,
            )
        )

    def test_recent_episodes_stay_out_of_the_baseline(self):
        with get_session() as db:
            # Day 30 is still in the top number. Days 31 and 120 are the baseline.
            # Day 121 is outside both.
            for days_ago, cow_id in ((0, "now-0"), (10, "now-10"), (30, "now-30")):
                self._add(db, event="MAST", cow_id=cow_id, days_ago=days_ago)
            for days_ago, cow_id in ((31, "old-31"), (60, "old-60"), (120, "old-120")):
                self._add(db, event="MAST", cow_id=cow_id, days_ago=days_ago)
            self._add(db, event="MAST", cow_id="too-old", days_ago=121)

        with get_session() as db:
            summary = build_home_herd_summary(db)
        alh = next(row for row in summary["farms"] if row["farm"] == "ALH")
        self.assertEqual(alh["mastitis"], 3)
        self.assertEqual(alh["mastitis_avg_30d_120"], 1.0)
        self.assertEqual(alh["mastitis_status"], "red")
        self.assertEqual(alh["mastitis_title"], "Count in the last 30 days")
        self.assertEqual(
            alh["mastitis_avg_30d_120_title"],
            "90 days before the last 30 ÷ 3 (average per 30 days)",
        )

    def test_colour_uses_the_unrounded_average(self):
        with get_session() as db:
            # At the average: 3 against 9/3.
            for index in range(3):
                self._add(db, event="MAST", cow_id=f"green-now{index}", days_ago=index, farm="SFR")
            for index in range(9):
                self._add(db, event="MAST", cow_id=f"green-old{index}", days_ago=40 + index, farm="SFR")
            # Just over 10%: 4 against 9/3 is 1.33 times the average.
            for index in range(4):
                self._add(db, event="PNEU", cow_id=f"red-now{index}", days_ago=index, farm="COF")
            for index in range(9):
                self._add(db, event="PNEU", cow_id=f"red-old{index}", days_ago=40 + index, farm="COF")
            # 1 against 2/3. The shown average rounds to 1, which would be green.
            self._add(db, event="MAST", cow_id="edge-now", days_ago=1, farm="BNK")
            self._add(db, event="MAST", cow_id="edge-old-a", days_ago=40, farm="BNK")
            self._add(db, event="MAST", cow_id="edge-old-b", days_ago=50, farm="BNK")

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = [issue for issue in health_issues(db) if issue["metric"] == "mastitis"]
        farms = {row["farm"]: row for row in summary["farms"]}
        self.assertEqual(farms["SFR"]["mastitis"], 3)
        self.assertEqual(farms["SFR"]["mastitis_avg_30d_120"], 3.0)
        self.assertEqual(farms["SFR"]["mastitis_status"], "green")
        self.assertEqual(farms["COF"]["pneumonia"], 4)
        self.assertEqual(farms["COF"]["pneumonia_avg_30d_120"], 3.0)
        self.assertEqual(farms["COF"]["pneumonia_status"], "red")
        self.assertEqual(farms["BNK"]["mastitis"], 1)
        self.assertEqual(farms["BNK"]["mastitis_avg_30d_120"], 0.7)
        self.assertEqual(farms["BNK"]["mastitis_status"], "red")
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["value"], 1)
        self.assertEqual(issues[0]["baseline"], 0.7)
        self.assertEqual(issues[0]["baseline_text"], "1")
        self.assertEqual(
            issues[0]["baseline_title"],
            "90 days before the last 30 ÷ 3 (average per 30 days)",
        )

    def test_foot_trim_uses_the_same_prior_window(self):
        with get_session() as db:
            self._add(db, event="FOOTRIM", cow_id="recent-a", days_ago=2)
            self._add(db, event="FOOTRIM", cow_id="recent-b", days_ago=8)
            self._add(db, event="LAME", cow_id="recent-lame", days_ago=4)
            for index, cow_id in enumerate(("prior-a", "prior-b")):
                self._add(db, event="FOOTRIM", cow_id=cow_id, days_ago=40 + index)
            self._add(db, event="LAME", cow_id="prior-lame", days_ago=55)
            # Trimmed in both windows, so she counts in each.
            self._add(db, event="FOOTRIM", cow_id="both", days_ago=6)
            self._add(db, event="FOOTRIM", cow_id="both", days_ago=70)
            self._add(db, event="FOOTRIM", cow_id="too-old", days_ago=121)

        with get_session() as db:
            summary = build_home_herd_summary(db)
        alh = next(row for row in summary["farms"] if row["farm"] == "ALH")
        self.assertEqual(alh["foot_trim"], 4)
        self.assertEqual(alh["foot_trim_avg_30d_120"], 1.3)
        # 4 against 1.3 would be red. Foot trim has no target colour.
        self.assertEqual(_lower_is_better_band(4, 1.3), "red")
        self.assertEqual(alh["foot_trim_status"], "green")
        self.assertEqual(
            FARM_HEALTH_ALWAYS_GREEN,
            (
                "foot_trim",
                "heifer_metritis",
                "discharge",
                "gut_upset",
                "fresh_rumination",
                "misc_illness",
            ),
        )
        self.assertNotIn("lameness", FARM_HEALTH_ALWAYS_GREEN)
        self.assertNotIn("mastitis", FARM_HEALTH_ALWAYS_GREEN)
        self.assertEqual({row["farm"] for row in summary["farms"]}, set(HERD_FARM_OPTIONS))
        for row in summary["farms"]:
            self.assertEqual(row["foot_trim_status"], "green", row["farm"])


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
        nav = html.split('class="home-screen-switch"', 1)[1].split("</div>", 1)[0]
        self.assertLess(nav.find(">Cow Health<"), nav.find(">Youngstock Health<"))
        self.assertLess(nav.find(">Youngstock Health<"), nav.find(">Calving Yard<"))
        self.assertLess(nav.find(">Calving Yard<"), nav.find(">Issues"))
        self.assertNotIn(">Health<", nav)
        row = html.split('class="home-screen-row"', 1)[1].split("<section", 1)[0]
        self.assertIn(">Count<", row)
        self.assertIn(">%</button>", row)
        self.assertIn(">Both<", row)
        self.assertIn('aria-label="Cow Health tile figures" data-health-screen="health" hidden', row)
        self.assertIn(
            'aria-label="Youngstock Health tile figures" data-health-screen="youngstock-health" hidden',
            row,
        )
        self.assertIn(
            'group.hidden = (group.dataset.healthScreen || "health") !== name',
            html,
        )
        self.assertEqual(row.count('role="radiogroup"'), 3)
        cow = html.split('id="home-health"', 1)[1].split("</section>", 1)[0]
        health = html.split('id="home-youngstock-health"', 1)[1].split("</section>", 1)[0]
        self.assertNotIn(">Dairy calves<", cow)
        self.assertNotIn('data-scope="calves"', cow)
        self.assertNotIn('data-scope="youngstock"', cow)
        self.assertNotIn('data-scope="beef-calves"', cow)
        self.assertNotIn('role="radiogroup"', cow)
        self.assertNotIn('role="radiogroup"', health)
        self.assertNotIn(">Cows<", cow)
        self.assertIn(">Mastitis<", cow)
        self.assertIn(">Lameness<", cow)
        self.assertIn(">Metritis<", cow)
        self.assertIn(">Foot trim<", cow)

        self.assertIn(">Dairy calves<", health)
        self.assertNotIn(">Calves<", health)
        self.assertIn(">0-3 months<", health)
        self.assertIn('aria-label="Dairy calves Scours"', health)
        self.assertIn('aria-label="Dairy calves Pneumonia"', health)
        for label in ("Mortality", "Scours", "Pneumonia"):
            tile = health.split(f'aria-label="Dairy calves {label}"', 1)[1].split("</a>", 1)[0]
            self.assertIn('<p class="widget-title" title="Count in the last 30 days">', tile)
        for label in ("Mortality", "Certs", "Scours", "Pneumonia"):
            tile = health.split(f'aria-label="Youngstock {label}"', 1)[1].split("</a>", 1)[0]
            self.assertIn('<p class="widget-title" title="Count in the last 30 days">', tile)
        self.assertIn(
            '<p class="widget-title" title="Average daily gain (kg/day) from birth weight to the latest weight by 110 days of age, weighed in the last 30 days">',
            health,
        )
        self.assertIn(
            'href="/events/disease?disease=SCOURS&amp;stock=calves"',
            health,
        )
        self.assertIn(
            'href="/events/disease?disease=PNEU&amp;stock=calves"',
            health,
        )
        self.assertIn(">3 months and over<", health)
        for label in ("Mortality", "Certs", "Scours", "Pneumonia"):
            self.assertEqual(health.count(f'aria-label="Youngstock {label}"'), 1)
        for label in ("Mortality", "Colostrum Quality", "Scours", "Pneumonia"):
            self.assertEqual(health.count(f'aria-label="Dairy calves {label}"'), 1)
        self.assertLess(
            health.find('aria-label="Dairy calves Mortality"'),
            health.find('aria-label="Dairy calves Colostrum Quality"'),
        )
        self.assertLess(
            health.find('aria-label="Dairy calves Colostrum Quality"'),
            health.find('aria-label="Dairy calves Scours"'),
        )
        self.assertNotIn('aria-label="Dairy calves Certs"', health)
        self.assertNotIn('data-scope="calves" data-metric="certs"', health)
        self.assertNotIn('data-scope="beef-calves" data-metric="certs"', health)
        self.assertIn(">Beef<", health)
        self.assertIn(">All ages<", health)
        self.assertEqual(health.count(">0-3 months<"), 1)
        beef_labels = []
        for code in ("ALH", "COF", "SFR", "PRK"):
            self.assertNotIn(f">{code} beef calves<", health)
            labels = ["Mortality", "Scours", "Pneumonia", "Ave Days on Farm"]
            if code == "ALH":
                labels = ["Mortality", "Colostrum Quality", "Scours", "Pneumonia", "Ave Days on Farm"]
            for label in labels:
                beef_labels.append(f"{code} - {label}")
                self.assertEqual(health.count(f'aria-label="Beef {code} - {label}"'), 1)
                self.assertEqual(health.count(f">{code} - {label}<"), 1)
            if code != "ALH":
                self.assertNotIn(f'aria-label="Beef {code} - Colostrum Quality"', health)
            self.assertNotIn(f'aria-label="Beef {code} - Certs"', health)
            self.assertNotIn(f">{code} - Certs<", health)
        self.assertNotIn(">BNK beef calves<", health)
        self.assertNotIn(">BNK -", health)
        self.assertIn('href="/events/deaths?farm=ALH&amp;farm=BNK&amp;stock=beef"', health)
        self.assertNotIn('href="/events/sales?farm=ALH&amp;farm=BNK&amp;reason=OFS"', health)
        self.assertIn(
            'href="/events/disease?farm=ALH&amp;farm=BNK&amp;disease=SCOURS&amp;stock=beef"',
            health,
        )
        self.assertIn(
            'href="/events/disease?farm=COF&amp;disease=PNEU&amp;stock=beef"',
            health,
        )
        for label in ("3-6 months", "6-12 months", "12+ months", "3+ months", "0-2 months", "2-6 months"):
            self.assertNotIn(label, health)

        self.assertIn("90 days before the last 30 ÷ 3 (average per 30 days)", health)
        self.assertNotIn("120-day count ÷ 4", health)
        self.assertLess(health.find(">Dairy calves<"), health.find(">Youngstock<"))
        self.assertLess(health.find(">Youngstock<"), health.find(">Beef<"))
        self.assertNotIn('class="home-beef-row"', health)
        self.assertNotIn('class="home-beef-gap"', health)
        self.assertNotIn("home-widgets-beef", health)
        calves = health.split(">Dairy calves<", 1)[1].split(">Youngstock<", 1)[0]
        young = health.split(">Youngstock<", 1)[1].split(">Beef<", 1)[0]
        beef = health.split(">Beef<", 1)[1]
        beef_kickers = [
            part.split("<", 1)[0]
            for part in beef.split('class="widget-kicker">')[1:]
        ]
        self.assertEqual(beef_kickers, beef_labels)
        farm_codes = ("ALH", "COF", "SFR", "PRK")
        for code in farm_codes:
            title = beef.find(f'class="home-farm-label">{code}</h3>')
            line = beef.rfind('class="home-farm-line"', 0, title)
            self.assertGreater(line, -1, code)
            next_line = beef.find('class="home-farm-line"', title)
            block = beef[line: next_line if next_line != -1 else len(beef)]
            self.assertEqual(block.count('class="home-farm-line"'), 1)
            labels = ["Mortality", "Scours", "Pneumonia", "Ave Days on Farm"]
            if code == "ALH":
                labels = ["Mortality", "Colostrum Quality", "Scours", "Pneumonia", "Ave Days on Farm"]
                self.assertLess(
                    block.find(f">{code} - Mortality<"),
                    block.find(">ALH - Colostrum Quality<"),
                )
                self.assertLess(
                    block.find(">ALH - Colostrum Quality<"),
                    block.find(f">{code} - Scours<"),
                )
            else:
                self.assertNotIn("Colostrum Quality", block)
            for label in labels:
                self.assertEqual(block.count(f">{code} - {label}<"), 1)
            for label in ("Mortality", "Scours", "Pneumonia"):
                tile = block.split(f'aria-label="Beef {code} - {label}"', 1)[1].split("</a>", 1)[0]
                self.assertIn('<p class="widget-title" title="Count in the last 30 days">', tile)
            self.assertIn(
                f'data-scope="beef-calves" data-farm="{code}" data-metric="ave_days_on_farm" data-neutral="1"',
                block,
            )
            for other in farm_codes:
                if other == code:
                    continue
                self.assertNotIn(f">{other} -", block)
                self.assertNotIn(f'class="home-farm-label">{other}</h3>', block)
        cows = cow
        self.assertNotIn("Displaced abomasum", calves)
        self.assertNotIn("Milk fever", calves)
        self.assertNotIn("disease=DA", calves)
        self.assertNotIn("disease=MF", calves)
        self.assertIn('aria-label="Dairy calves Pneumonia"', calves)
        self.assertIn('aria-label="Dairy calves DLWG"', calves)
        self.assertIn(">DLWG<", calves)
        self.assertNotIn(">Growth<", calves)
        self.assertIn('aria-label="Dairy calves Not weighed"', calves)
        self.assertIn(
            'href="/events/weights" class="home-widget status-loading" data-scope="calves" data-metric="growth" data-decimals="2" aria-label="Dairy calves DLWG"',
            calves,
        )
        self.assertIn('data-metric="growth" data-decimals="2"', calves)
        self.assertNotIn("6 month DLWG", calves)
        self.assertNotIn("5-8 month", calves)
        self.assertNotIn("Under 390 kg", calves)
        self.assertNotIn("Displaced abomasum", beef)
        self.assertIn(
            'title="Average age in days at sale of beef calves sold in the last 30 days.',
            beef,
        )
        self.assertIn('title="Same average for beef calves sold 31 to 120 days ago"', beef)
        self.assertIn('ave_days_on_farm: "ave_days_on_farm_prior"', html)
        self.assertNotIn("Growth", beef)
        self.assertNotIn("6 month DLWG", beef)
        self.assertNotIn("5-8 month", beef)
        self.assertNotIn("Under 390 kg", beef)
        self.assertNotIn("Milk fever", beef)
        self.assertNotIn(">BNK<", beef)
        self.assertNotIn("Milk fever", young)
        self.assertNotIn("disease=MF", young)
        self.assertNotIn("Displaced abomasum", young)
        self.assertNotIn("disease=DA", young)
        self.assertNotIn('data-scope="youngstock" data-metric="da"', health)
        self.assertIn('aria-label="Youngstock 5-8 month DLWG"', young)
        self.assertIn(">5-8 month DLWG<", young)
        self.assertNotIn(">5-8 month<", young)
        self.assertNotIn("6 month DLWG", young)
        self.assertNotIn('aria-label="Youngstock 6 month DLWG"', health)
        self.assertIn('aria-label="Youngstock 11 month DLWG"', young)
        self.assertIn(">11 month DLWG<", young)
        self.assertIn('aria-label="Youngstock Under 390 kg"', young)
        self.assertIn(
            'href="/events/weights" class="home-widget status-loading" data-scope="youngstock" data-metric="dlwg_6" data-decimals="2" aria-label="Youngstock 5-8 month DLWG"',
            young,
        )
        self.assertIn(
            'href="/events/weights" class="home-widget status-loading" data-scope="youngstock" data-metric="dlwg_11" data-decimals="2" aria-label="Youngstock 11 month DLWG"',
            young,
        )
        self.assertIn('data-metric="dlwg_6" data-decimals="2"', young)
        self.assertIn('data-metric="dlwg_11" data-decimals="2"', young)
        self.assertNotIn('aria-label="Dairy calves 6 month DLWG"', health)
        self.assertNotIn('aria-label="Youngstock Growth"', health)
        self.assertIn(
            'href="/events/disease?disease=SCOURS&amp;stock=calves"',
            calves,
        )
        self.assertIn('aria-label="Youngstock Pneumonia"', young)
        for farm in ("ALH", "BNK", "SFR", "PRK", "COF"):
            self.assertIn(
                f'/events/disease?farm={farm}&amp;disease=MAST&amp;stock=dairy',
                cows,
            )
            self.assertIn(f'/events/disease?farm={farm}&amp;disease=PNEU', cows)
            self.assertIn(f'/events/disease?farm={farm}&amp;disease=DA', cows)
            self.assertIn(f'/events/disease?farm={farm}&amp;disease=MF', cows)
            self.assertIn(f'aria-label="{farm} cow Mastitis"', cows)
            self.assertIn(f'aria-label="{farm} cow Pneumonia"', cows)
            self.assertIn(f'aria-label="{farm} cow Displaced abomasum"', cows)
            self.assertIn(f'aria-label="{farm} cow Milk fever"', cows)

        issues = html.split('id="home-issues"', 1)[1].split("</section>", 1)[0]
        self.assertIn("home-issues-archived-toggle", issues)
        self.assertIn('["Health", "health"]', html)
        self.assertIn(
            '"mastitis",\n    "pneumonia",\n    "calf_scours",\n    "calf_pneumonia",\n    "beef_calf_scours",\n    "beef_calf_pneumonia",\n    "ys_mortality"',
            html,
        )
        self.assertIn('"ys_da"', html)

    def test_disease_page_selects_da_and_milk_fever(self):
        import app as dashboard

        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": "health-bands@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        da_page = client.get("/events/disease?farm=SFR&disease=DA")
        mf_page = client.get("/events/disease?farm=ALH&disease=MF")
        pneu_page = client.get("/events/disease?farm=BNK&disease=PNEU")
        self.assertIn(
            '<option value="DA" selected>Displaced Abomasum</option>',
            da_page.get_data(as_text=True),
        )
        self.assertIn(
            '<option value="MF" selected>Milk Fever</option>',
            mf_page.get_data(as_text=True),
        )
        self.assertIn(
            '<option value="PNEU" selected>Pneumonia</option>',
            pneu_page.get_data(as_text=True),
        )

    def test_health_links_open_disease_on_the_matching_stock_group(self):
        import app as dashboard

        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": "health-bands@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)

        def pressed(html: str, group: str, on: bool) -> None:
            state = "true" if on else "false"
            self.assertIn(f'data-value="{group}"\n              aria-pressed="{state}"', html)

        calf = client.get(
            "/events/disease?disease=SCOURS&stock=calves"
        ).get_data(as_text=True)
        self.assertIn(">Stock group<", calf)
        self.assertNotIn(">Parity<", calf)
        pressed(calf, "calves", True)
        pressed(calf, "youngstock", False)
        pressed(calf, "dairy", False)
        pressed(calf, "beef", False)
        self.assertIn('id="y-range-label">Age (days) range', calf)
        self.assertIn('id="min-y-input" min="0" max="20000" value=""', calf)
        self.assertIn('id="max-y-input" min="0" max="20000" value=""', calf)
        self.assertNotIn("data-open-ended", calf)
        self.assertIn('<option value="SCOURS" selected>', calf)

        young = client.get(
            "/events/disease?disease=PNEU&stock=youngstock"
        ).get_data(as_text=True)
        pressed(young, "youngstock", True)
        pressed(young, "calves", False)
        pressed(young, "dairy", False)
        pressed(young, "beef", False)
        self.assertIn('id="y-range-label">Age (days) range', young)
        self.assertIn('id="min-y-input" min="0" max="20000" value=""', young)
        self.assertIn('id="max-y-input" min="0" max="20000" value=""', young)

        cows = client.get(
            "/events/disease?farm=ALH&disease=MAST&stock=dairy"
        ).get_data(as_text=True)
        pressed(cows, "dairy", True)
        pressed(cows, "calves", False)
        pressed(cows, "youngstock", False)
        pressed(cows, "beef", False)
        self.assertIn('id="y-range-label">DIM range', cows)
        self.assertIn('id="min-y-input" min="0" max="20000" value=""', cows)
        self.assertIn('id="max-y-input" min="0" max="20000" value=""', cows)
        self.assertIn('<option value="MAST" selected>Mastitis (all)</option>', cows)

        beef = client.get(
            "/events/disease?farm=COF&disease=PNEU&stock=beef"
        ).get_data(as_text=True)
        pressed(beef, "beef", True)
        pressed(beef, "calves", False)
        pressed(beef, "dairy", False)
        self.assertIn('id="y-range-label">Age (days) range', beef)

        deaths = client.get("/events/deaths?stock=calves").get_data(as_text=True)
        self.assertIn(">Stock group<", deaths)
        self.assertNotIn(">Parity<", deaths)
        pressed(deaths, "calves", True)
        pressed(deaths, "dairy", False)
        pressed(deaths, "beef", False)
        pressed(deaths, "youngstock", False)


class HealthIssueNoteTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdInventory).delete()

    def _on(self, days_ago: int) -> dt.date:
        return self.today - dt.timedelta(days=days_ago)

    def _mast(
        self,
        db,
        cow_id: str,
        days_ago: int,
        remark: str | None,
        *,
        dim: float | None = None,
        fresh_days: int | None = None,
        farm: str = "ALH",
    ) -> None:
        event_day = self._on(days_ago)
        fresh = None if fresh_days is None else event_day - dt.timedelta(days=fresh_days)
        db.add(
            CowEvent(
                cow_id=cow_id,
                event="MAST",
                event_date=event_day,
                lact=2,
                farm=farm,
                remark=remark,
                dim=dim,
                fdat=fresh,
                bdat=_birthday(event_day, 40),
            )
        )

    def _pneu(
        self,
        db,
        cow_id: str,
        days_ago: int,
        *,
        lact: int,
        months: int,
        farm: str = "ALH",
        event: str = "PNEU",
        cbrd: int | None = 1,
        gndr: str | None = "F",
    ) -> None:
        event_day = self._on(days_ago)
        db.add(
            CowEvent(
                cow_id=cow_id,
                event=event,
                event_date=event_day,
                lact=lact,
                farm=farm,
                bdat=_birthday(event_day, months),
                cbrd=cbrd,
                gndr=gndr,
            )
        )

    def _stock(
        self,
        db,
        cow_id: str,
        *,
        pen: str | None = None,
        farm: str = "ALH",
        sbrd: str | None = None,
        sirc: str | None = None,
        gender: str | None = None,
        category: str | None = None,
        lact: float = 0,
        months: int = 1,
    ) -> None:
        db.add(
            HerdInventory(
                cow_id=cow_id,
                farm=farm,
                pen=pen,
                lact=lact,
                bdat=_birthday(self.today, months),
                sbrd=sbrd,
                sirc=sirc,
                gender=gender,
                category=category,
            )
        )

    def _pen(self, db, cow_id: str, pen: str, farm: str = "ALH") -> None:
        db.add(HerdInventory(cow_id=cow_id, farm=farm, pen=pen, lact=1))

    def test_mastitis_note_splits_treatment_and_names_early_cases(self):
        with get_session() as db:
            # Event DIM wins over the fresh date. This one is not early.
            self._mast(db, "late", 2, "KETUDM", dim=80, fresh_days=10)
            self._mast(db, "mint", 1, "udmint", dim=12)
            self._mast(db, "fresh-date", 1, "UMINT", fresh_days=5)
            self._mast(db, "abx-early", 2, "penicillin", dim=10)
            self._mast(db, "blank", 3, None, dim=40)
            self._mast(db, "loxicom", 3, "LOXICOM", dim=50)
            # Outside the week, so it stays in the split but not the cluster.
            self._mast(db, "older", 20, "udd", dim=100)

        with get_session() as db:
            issues = [issue for issue in health_issues(db) if issue["metric"] == "mastitis"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["farm"], "ALH")
        self.assertEqual(issues[0]["value"], 7)
        self.assertEqual(
            issues[0]["comment"],
            "4 were treated with Uddermint and 3 with Antibiotics. "
            "3 of 7 were 30 days in milk or less. None were repeat cases. "
            f"6 of them were between {_short_day(self._on(3))} and {_short_day(self._on(1))}.",
        )

    def test_a_small_early_share_is_still_counted(self):
        with get_session() as db:
            self._mast(db, "early", 1, "PEN", dim=8)
            for index in range(7):
                self._mast(db, f"later{index}", 3 + index * 3, "PEN", dim=80 + index)
        with get_session() as db:
            issues = [issue for issue in health_issues(db) if issue["metric"] == "mastitis"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(
            issues[0]["comment"],
            "All 8 were treated with Antibiotics. 1 of 8 was 30 days in milk or less. "
            "None were repeat cases.",
        )

    def test_every_case_under_30_days_is_said_once(self):
        with get_session() as db:
            for index, remark in enumerate(("UDD", "udmin", "UdMint", "preKETUDMpost")):
                self._mast(db, f"m{index}", index, remark, dim=index + 1)
        with get_session() as db:
            comment = [issue for issue in health_issues(db) if issue["metric"] == "mastitis"][0]["comment"]
        self.assertEqual(
            comment,
            "All 4 were treated with Uddermint. All 4 were 30 days in milk or less. "
            "None were repeat cases. "
            f"All 4 were between {_short_day(self._on(3))} and {_short_day(self.today)}.",
        )

    def test_calf_pneumonia_keeps_repeats_and_scours(self):
        with get_session() as db:
            self._pneu(db, "c1", 1, lact=0, months=1, farm="COF")
            self._pneu(db, "c1", 40, lact=0, months=1, farm="COF")
            self._pneu(db, "c2", 2, lact=0, months=2, farm="COF")
            self._pneu(db, "c3", 10, lact=0, months=1, farm="COF")
            self._pneu(db, "c4", 25, lact=0, months=2, farm="ALH")
            # Before this pneumonia. A same-day scours and a later one do not count.
            # A SCOUR before the case does: it is the same disease as SCOURS.
            self._pneu(db, "c2", 12, lact=0, months=2, farm="COF", event="SCOURS")
            self._pneu(db, "c1", 1, lact=0, months=1, farm="COF", event="SCOURS")
            self._pneu(db, "c3", 0, lact=0, months=1, farm="COF", event="SCOURS")
            self._pneu(db, "c4", 30, lact=0, months=2, farm="ALH", event="SCOUR")
            self._pen(db, "c1", "12.0", farm="COF")
            self._pen(db, "c2", "12", farm="COF")
            self._pen(db, "c3", "12", farm="COF")
            self._pen(db, "c4", "3", farm="ALH")

        with get_session() as db:
            issues = health_issues(db)
        calves = next(issue for issue in issues if issue["metric"] == "calf_pneumonia")
        self.assertEqual(calves["farm"], "Dairy calves")
        self.assertEqual(calves["value"], 4)
        self.assertEqual(
            calves["comment"],
            "1 was a repeat case. 2 had scours before.",
        )
        # Pen 12 holds most of the cases. That share does not name it.
        self.assertNotIn("pen", calves["comment"])

    def test_spread_pens_are_not_named(self):
        with get_session() as db:
            for index, pen in enumerate(("1", "2", "3", "4")):
                cow_id = f"c{index}"
                self._pneu(db, cow_id, 1, lact=0, months=1)
                self._pen(db, cow_id, pen)
        with get_session() as db:
            calves = next(issue for issue in health_issues(db) if issue["metric"] == "calf_pneumonia")
        self.assertEqual(
            calves["comment"],
            f"None were repeat cases. None had scours before. "
            f"All 4 were on {_short_day(self._on(1))}.",
        )
        self.assertNotIn("pen", calves["comment"])

    def test_cow_pneumonia_note_and_the_seven_day_window(self):
        with get_session() as db:
            # Seven days apart is still one episode. The case 14 days earlier is a repeat.
            self._pneu(db, "r", 1, lact=2, months=40)
            self._pneu(db, "r", 8, lact=2, months=40)
            self._pneu(db, "r", 15, lact=2, months=40)
            self._pneu(db, "s", 1, lact=3, months=50)
            self._pneu(db, "t", 2, lact=1, months=36)
            self._pneu(db, "s", 9, lact=3, months=50, event="SCOURS")
            # A heifer stays off the cow issue.
            self._pneu(db, "heifer", 1, lact=0, months=8)
            self._pen(db, "r", "8")
            self._pen(db, "s", "8")
            self._pen(db, "t", "2")

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = [issue for issue in health_issues(db) if issue["metric"] == "pneumonia"]
        alh = next(row for row in summary["farms"] if row["farm"] == "ALH")
        self.assertEqual(alh["pneumonia"], 4)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["farm"], "ALH")
        self.assertEqual(issues[0]["label"], "Pneumonia")
        self.assertEqual(
            issues[0]["href"],
            "/events/disease?farm=ALH&disease=PNEU&stock=dairy",
        )
        self.assertEqual(
            issues[0]["comment"],
            "3 of 4 were in pen 8. 1 was a repeat case. 1 had scours before. "
            f"3 of them were between {_short_day(self._on(2))} and {_short_day(self._on(1))}.",
        )

    def test_issues_api_returns_the_mastitis_note(self):
        create_user(
            email="health-notes@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )
        with get_session() as db:
            self._mast(db, "one", 1, "UDD", dim=12)
            self._mast(db, "two", 2, "PEN", dim=40)
        from services.home_tiles import refresh_home_tiles

        with get_session() as db:
            refresh_home_tiles(db, parts="herd")
        import app as dashboard

        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": "health-notes@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        response = client.get("/fertility/api/conception-issues")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        mastitis = [issue for issue in payload["issues"] if issue["metric"] == "mastitis"]
        self.assertEqual(len(mastitis), 1)
        self.assertEqual(mastitis[0]["farm"], "ALH")
        self.assertEqual(
            mastitis[0]["comment"],
            "1 was treated with Uddermint and 1 with Antibiotics. "
            "1 of 2 was 30 days in milk or less. None were repeat cases.",
        )
        page = client.get("/")
        html = page.get_data(as_text=True)
        self.assertIn("home-issue-comment", html)
        self.assertIn("issue.comment", html)

    def test_thirty_days_in_milk_counts_and_thirty_one_does_not(self):
        with get_session() as db:
            self._mast(db, "edge", 1, "UDD", dim=30)
            self._mast(db, "over", 10, "PEN", dim=31)
        with get_session() as db:
            comment = [issue for issue in health_issues(db) if issue["metric"] == "mastitis"][0]["comment"]
        self.assertEqual(
            comment,
            "1 was treated with Uddermint and 1 with Antibiotics. "
            "1 of 2 was 30 days in milk or less. None were repeat cases.",
        )

    def test_a_later_mastitis_episode_is_a_repeat(self):
        with get_session() as db:
            self._mast(db, "again", 1, "PEN", dim=40)
            self._mast(db, "again", 16, "PEN", dim=40)
            self._mast(db, "once", 8, "PEN", dim=80)
        with get_session() as db:
            comment = [issue for issue in health_issues(db) if issue["metric"] == "mastitis"][0]["comment"]
        self.assertEqual(
            comment,
            "All 3 were treated with Antibiotics. None were 30 days in milk or less. "
            "1 was a repeat case.",
        )

    def test_mastitis_names_a_pen_over_a_quarter_of_the_cases(self):
        with get_session() as db:
            for index, pen in enumerate(("4", "4", "4", "1", "2", "3", "5", "6")):
                cow_id = f"m{index}"
                self._mast(db, cow_id, index * 4, "PEN", dim=40)
                self._pen(db, cow_id, pen)
        with get_session() as db:
            comment = [issue for issue in health_issues(db) if issue["metric"] == "mastitis"][0]["comment"]
        self.assertIn("3 of 8 were in pen 4.", comment)
        self.assertNotIn("pen 1", comment)

    def test_mastitis_leaves_out_a_pen_at_exactly_a_quarter(self):
        with get_session() as db:
            for index, pen in enumerate(("9", "1", "2", "3")):
                cow_id = f"m{index}"
                self._mast(db, cow_id, index * 4, "PEN", dim=40)
                self._pen(db, cow_id, pen)
        with get_session() as db:
            comment = [issue for issue in health_issues(db) if issue["metric"] == "mastitis"][0]["comment"]
        self.assertNotIn("pen", comment)

    def test_mastitis_names_two_pens_over_a_quarter(self):
        with get_session() as db:
            for index, pen in enumerate(("2", "2", "2", "1", "1", "1", "3", "4", "5")):
                cow_id = f"m{index}"
                self._mast(db, cow_id, index * 4, "PEN", dim=40)
                self._pen(db, cow_id, pen)
        with get_session() as db:
            comment = [issue for issue in health_issues(db) if issue["metric"] == "mastitis"][0]["comment"]
        self.assertIn("3 were in pen 1 and 3 in pen 2.", comment)

    def test_calf_pneumonia_names_a_pen_at_twice_the_average_incidence(self):
        with get_session() as db:
            for index in range(4):
                cow_id = f"hot{index}"
                self._pneu(db, cow_id, 1 + index * 8, lact=0, months=1)
                self._stock(db, cow_id, pen="12")
            self._stock(db, "hot-well", pen="12")
            for pen, count in (("2", 2), ("3", 2)):
                for index in range(count):
                    cow_id = f"{pen}-{index}"
                    self._pneu(db, cow_id, 2 + index * 9, lact=0, months=1)
                    self._stock(db, cow_id, pen=pen)
                for extra in range(18):
                    self._stock(db, f"{pen}-well-{extra}", pen=pen)
        with get_session() as db:
            calves = next(issue for issue in health_issues(db) if issue["metric"] == "calf_pneumonia")
        self.assertEqual(calves["value"], 8)
        self.assertEqual(
            calves["comment"],
            "4 of 8 were in pen 12. "
            "None were repeat cases. None had scours before.",
        )
        self.assertNotIn("pen 2", calves["comment"])
        self.assertNotIn("pen 3", calves["comment"])

    def test_three_high_calf_pens_are_not_named(self):
        with get_session() as db:
            for pen in ("1", "2", "3"):
                for index in range(2):
                    cow_id = f"hot-{pen}-{index}"
                    self._pneu(db, cow_id, 1 + index * 10, lact=0, months=1)
                    self._stock(db, cow_id, pen=pen)
                for extra in range(2):
                    self._stock(db, f"hot-{pen}-well-{extra}", pen=pen)
            for pen in ("4", "5", "6", "7"):
                cow_id = f"low-{pen}"
                self._pneu(db, cow_id, 3, lact=0, months=1)
                self._stock(db, cow_id, pen=pen)
                for extra in range(99):
                    self._stock(db, f"low-{pen}-well-{extra}", pen=pen)
        with get_session() as db:
            calves = next(issue for issue in health_issues(db) if issue["metric"] == "calf_pneumonia")
        self.assertNotIn("pen", calves["comment"])

    def test_calf_pneumonia_splits_beef_and_dairy(self):
        with get_session() as db:
            for index in range(4):
                self._pneu(db, f"beef{index}", 1 + index * 6, lact=0, months=1, cbrd=121, gndr="F")
            for index in range(6):
                self._pneu(db, f"dairy{index}", 2 + index * 4, lact=0, months=1, cbrd=1, gndr="F")
        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = health_issues(db)
        dairy = next(issue for issue in issues if issue["metric"] == "calf_pneumonia")
        beef = next(issue for issue in issues if issue["metric"] == "beef_calf_pneumonia")
        self.assertEqual(summary["calves"]["pneumonia"], 6)
        self.assertEqual(summary["beef_calves"][0]["farm"], "ALH")
        self.assertEqual(summary["beef_calves"][0]["pneumonia"], 4)
        self.assertEqual(dairy["farm"], "Dairy calves")
        self.assertEqual(dairy["value"], 6)
        self.assertEqual(
            dairy["comment"],
            "None were repeat cases. None had scours before.",
        )
        self.assertNotIn("ALH", dairy["comment"])
        self.assertNotIn("dairy", dairy["comment"])
        self.assertEqual(beef["farm"], "ALH beef calves")
        self.assertEqual(beef["value"], 4)
        self.assertEqual(
            beef["comment"],
            "None were repeat cases. None had scours before.",
        )
        self.assertNotIn("ALH", beef["comment"])
        self.assertNotIn("beef", beef["comment"])

    def test_calf_pneumonia_names_a_bull_above_the_other_bulls(self):
        with get_session() as db:
            for index in range(4):
                cow_id = f"peak{index}"
                self._pneu(db, cow_id, 1 + index * 9, lact=0, months=1)
                self._stock(db, cow_id, sbrd="HF", sirc="Peak.s", gender="Female", category="Youngstock")
            for extra in range(2):
                self._stock(
                    db,
                    f"peak-well-{extra}",
                    sbrd="HF",
                    sirc="PEAK",
                    gender="Female",
                    category="Youngstock",
                )
            self._pneu(db, "banner", 5, lact=0, months=1)
            self._stock(db, "banner", sbrd="HF", sirc="BANNER", gender="Female", category="Youngstock")
            for extra in range(14):
                self._stock(
                    db,
                    f"banner-well-{extra}",
                    sbrd="HF",
                    sirc="BANNER",
                    gender="Female",
                    category="Youngstock",
                )
            for extra in range(10):
                self._stock(
                    db,
                    f"chief-well-{extra}",
                    sbrd="HF",
                    sirc="CHIEF",
                    gender="Female",
                    category="Youngstock",
                )
        with get_session() as db:
            calves = next(issue for issue in health_issues(db) if issue["metric"] == "calf_pneumonia")
        self.assertEqual(
            calves["comment"],
            "4 dairy heifers were by PEAK. "
            "None were repeat cases. None had scours before.",
        )

    def test_similar_bulls_are_not_named(self):
        with get_session() as db:
            for bull in ("PEAK", "BANNER", "CHIEF"):
                for index in range(2):
                    cow_id = f"{bull}-{index}"
                    self._pneu(db, cow_id, 1 + index * 8, lact=0, months=1)
                    self._stock(db, cow_id, sbrd="HF", sirc=bull, gender="Female", category="Youngstock")
                for extra in range(8):
                    self._stock(
                        db,
                        f"{bull}-well-{extra}",
                        sbrd="HF",
                        sirc=bull,
                        gender="Female",
                        category="Youngstock",
                    )
        with get_session() as db:
            calves = next(issue for issue in health_issues(db) if issue["metric"] == "calf_pneumonia")
        self.assertNotIn("were by", calves["comment"])
        self.assertNotIn("dairy calves", calves["comment"])
        self.assertNotIn("beef", calves["comment"])
        self.assertNotIn("were at", calves["comment"])
        self.assertIn("None were repeat cases.", calves["comment"])
        self.assertIn("None had scours before.", calves["comment"])


class BeefCalfSplitTests(unittest.TestCase):
    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdInventory).delete()

    def _event(
        self,
        db,
        *,
        event: str,
        cow_id: str,
        months: int,
        days_ago: int,
        farm: str = "ALH",
        cbrd: int | None = 1,
        gndr: str | None = "F",
        remark: str | None = None,
    ) -> None:
        event_day = self.today - dt.timedelta(days=days_ago)
        db.add(
            CowEvent(
                cow_id=cow_id,
                event=event,
                event_date=event_day,
                bdat=_birthday(event_day, months),
                lact=0,
                farm=farm,
                cbrd=cbrd,
                gndr=gndr,
                remark=remark,
            )
        )

    def test_bnk_calves_join_alh_and_notes_skip_farm_and_breed(self):
        with get_session() as db:
            # Female under breed 105 is dairy. BNK is part of the dairy total.
            self._event(db, event="PNEU", cow_id="dairy-bnk", months=1, days_ago=1, farm="BNK", cbrd=104, gndr="F")
            self._event(db, event="PNEU", cow_id="dairy-bnk-2", months=1, days_ago=8, farm="BNK", cbrd=1, gndr="F")
            self._event(db, event="PNEU", cow_id="dairy-cof", months=1, days_ago=2, farm="COF", cbrd=1, gndr="F")
            self._event(db, event="PNEU", cow_id="dairy-cof-2", months=2, days_ago=9, farm="COF", cbrd=4, gndr="F")
            self._event(db, event="SCOURS", cow_id="dairy-scour", months=2, days_ago=3, farm="BNK")
            self._event(db, event="DIED", cow_id="dairy-cert", months=1, days_ago=1, farm="BNK", remark="CERT")
            # Beef is breed 105 and above, or a male. BNK beef is the ALH set.
            self._event(db, event="PNEU", cow_id="beef-bnk", months=1, days_ago=1, farm="BNK", cbrd=121, gndr="F")
            self._event(db, event="PNEU", cow_id="beef-bnk-2", months=2, days_ago=4, farm="BNK", cbrd=105, gndr="F")
            self._event(db, event="PNEU", cow_id="beef-male", months=1, days_ago=2, farm="ALH", cbrd=1, gndr="M")
            self._event(db, event="SCOURS", cow_id="beef-cof", months=1, days_ago=1, farm="COF", cbrd=200, gndr="M")
            self._event(db, event="DIED", cow_id="beef-sfr", months=2, days_ago=1, farm="SFR", cbrd=121, gndr="F")
            # The herd file wins over the event breed.
            self._event(db, event="PNEU", cow_id="inventory-beef", months=1, days_ago=3, cbrd=1, gndr="F")
            db.add(
                HerdInventory(
                    cow_id="inventory-beef",
                    farm="ALH",
                    lact=0,
                    category="Beef",
                    sbrd="AAX",
                    gender="Female",
                    bdat=_birthday(self.today, 1),
                )
            )
            # No breed and no herd row stays off both calf tiles.
            self._event(db, event="PNEU", cow_id="unknown", months=1, days_ago=1, cbrd=None, gndr=None)
            # Two treatments inside 7 days are one beef episode.
            self._event(db, event="PNEU", cow_id="gap", months=1, days_ago=1, farm="PRK", cbrd=121, gndr="F")
            self._event(db, event="PNEU", cow_id="gap", months=1, days_ago=6, farm="PRK", cbrd=121, gndr="F")
            # A beef-breed heifer stays beef on the 3-month birthday.
            # A dairy heifer of that age is youngstock.
            self._event(db, event="PNEU", cow_id="turned", months=3, days_ago=1, farm="SFR", cbrd=121, gndr="F")
            self._event(db, event="PNEU", cow_id="heifer", months=4, days_ago=1, farm="ALH", cbrd=1, gndr="F")

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = health_issues(db)
        dairy = summary["calves"]
        beef = {row["farm"]: row for row in summary["beef_calves"]}
        self.assertEqual([row["farm"] for row in summary["beef_calves"]], ["ALH", "COF", "SFR", "PRK"])
        self.assertNotIn("BNK", beef)
        self.assertEqual(dairy["pneumonia"], 4)
        self.assertEqual(dairy["scours"], 1)
        self.assertEqual(dairy["certs"], 1)
        self.assertEqual(dairy["mortality"], 0)
        self.assertEqual(beef["ALH"]["pneumonia"], 4)
        self.assertEqual(beef["ALH"]["scours"], 0)
        self.assertEqual(beef["COF"]["scours"], 1)
        self.assertEqual(beef["COF"]["pneumonia"], 0)
        self.assertEqual(beef["SFR"]["mortality"], 1)
        self.assertEqual(beef["SFR"]["pneumonia"], 1)
        self.assertEqual(beef["PRK"]["pneumonia"], 1)
        self.assertEqual(summary["youngstock"]["pneumonia"], 1)
        self.assertNotIn("da", dairy)
        self.assertNotIn("da", beef["ALH"])

        dairy_issue = next(issue for issue in issues if issue["metric"] == "calf_pneumonia")
        beef_issue = next(
            issue for issue in issues if issue["metric"] == "beef_calf_pneumonia" and issue["farm"] == "ALH beef calves"
        )
        self.assertNotIn("BNK", dairy_issue["comment"])
        self.assertNotIn("ALH", dairy_issue["comment"])
        self.assertNotIn("COF", dairy_issue["comment"])
        self.assertNotIn("dairy", dairy_issue["comment"])
        self.assertNotIn("beef", dairy_issue["comment"])
        self.assertIn("None were repeat cases.", dairy_issue["comment"])
        self.assertIn("None had scours before.", dairy_issue["comment"])
        self.assertNotIn("BNK", beef_issue["comment"])
        self.assertNotIn("ALH", beef_issue["comment"])
        self.assertNotIn("beef", beef_issue["comment"])
        self.assertNotIn("dairy", beef_issue["comment"])
        self.assertIn("None were repeat cases.", beef_issue["comment"])
        self.assertIn("None had scours before.", beef_issue["comment"])
        self.assertEqual(
            beef_issue["href"],
            "/events/disease?farm=ALH&farm=BNK&disease=PNEU&stock=beef",
        )
        self.assertFalse(any(issue["farm"] == "BNK beef calves" for issue in issues))

        with get_session() as db:
            pages = youngstock_health_by_farm(db)
        self.assertEqual(pages["ALH"]["calves"]["pneumonia"], 2)
        self.assertEqual(pages["BNK"]["calves"]["pneumonia"], 0)
        self.assertEqual(pages["COF"]["calves"]["pneumonia"], 2)
        self.assertEqual(pages["ALH"]["beef"]["pneumonia"], 4)

    def test_calf_mortality_counts_from_day_1(self):
        def died(
            db,
            cow_id: str,
            age_days: int,
            *,
            farm: str = "PRK",
            cbrd: int | None = 121,
            gndr: str | None = "F",
            remark: str | None = None,
            dest: str | None = None,
            lact: int = 0,
            months: int | None = None,
        ) -> None:
            event_day = self.today - dt.timedelta(days=1)
            born = _birthday(event_day, months) if months is not None else event_day - dt.timedelta(days=age_days)
            db.add(
                CowEvent(
                    cow_id=cow_id,
                    event="DIED",
                    event_date=event_day,
                    bdat=born,
                    lact=lact,
                    farm=farm,
                    cbrd=cbrd,
                    gndr=gndr,
                    remark=remark,
                    dest=dest,
                    month_label=event_day.strftime("%b-%y"),
                )
            )

        with get_session() as db:
            died(db, "day0", 0)
            died(db, "day1", 1, farm="ALH", cbrd=1, gndr="F")
            died(db, "day3", 3)
            died(db, "other", 10, remark="OTHER")
            died(db, "small", 6, remark="SMALL")
            died(db, "bvd", 8, remark="BVD")
            died(db, "cert", 2, remark="CERT")
            died(db, "ofs", 2, dest="CNEILD")
            died(db, "tb", 5, remark="TB")
            # Beef breed, so this 3-month death stays on the beef tile.
            died(db, "turned", 0, months=3)
            died(db, "cow", 2, lact=2, cbrd=1, gndr="F", farm="ALH")

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = health_issues(db)
            deaths = build_events_page_report(
                db,
                page_slug="deaths",
                event_from=self.today - dt.timedelta(days=30),
                event_to=self.today,
            )
        dairy = summary["calves"]
        beef = {row["farm"]: row for row in summary["beef_calves"]}
        alh = next(row for row in summary["farms"] if row["farm"] == "ALH")
        self.assertEqual(dairy["mortality"], 1)
        self.assertEqual(dairy["certs"], 0)
        self.assertEqual(beef["PRK"]["mortality"], 2)
        self.assertEqual(beef["PRK"]["certs"], 2)
        self.assertEqual(summary["youngstock"]["mortality"], 0)
        self.assertEqual(alh["mortality"], 1)
        self.assertFalse(any(issue["metric"] == "ys_mortality" for issue in issues))
        self.assertFalse(any(issue["metric"].endswith("calf_mortality") for issue in issues))
        # Same helper as the tiles: day 1 and day 3, the 3-month death, and the cow.
        # The birth-date death, OTHER / SMALL / BVD, CERT, OFS, and TB stay out.
        self.assertEqual(deaths["grand_total"]["total"], 4)


class ScourAliasTests(unittest.TestCase):
    """COF records scours as SCOUR. That spelling is the same disease as SCOURS."""

    def test_seven_day_gap_is_shared_by_both_codes(self):
        start = dt.date(2026, 5, 1)
        records = [
            {
                "farm": "COF",
                "cow_id": "calf",
                "event": "SCOUR",
                "event_date": start + dt.timedelta(days=8),
            },
            {"farm": "COF", "cow_id": "calf", "event": "SCOURS", "event_date": start},
            {
                "farm": "COF",
                "cow_id": "calf",
                "event": "SCOUR",
                "event_date": start + dt.timedelta(days=7),
            },
            {"farm": "COF", "cow_id": "other", "event": "SCOUR", "event_date": start},
            {"farm": "ALH", "cow_id": "calf", "event": "SCOURS", "event_date": start},
            {"farm": "COF", "cow_id": "calf", "event": "PNEU", "event_date": start},
        ]
        kept = filter_disease_episode_records(records)
        calf = [
            record
            for record in kept
            if record["cow_id"] == "calf"
            and record["farm"] == "COF"
            and disease_episode_code(record["event"]) == "SCOURS"
        ]
        self.assertEqual(
            [record["event_date"] for record in calf],
            [start, start + dt.timedelta(days=8)],
        )
        self.assertEqual(calf[0]["event"], "SCOURS")
        self.assertEqual(len(kept), 5)

    def test_scours_filter_includes_scour_and_stays_one_option(self):
        self.assertIn("SCOURS", DISEASE_FILTER_OPTIONS)
        self.assertNotIn("SCOUR", DISEASE_FILTER_OPTIONS)
        self.assertEqual(disease_db_event_types(("SCOURS",)), ("SCOURS", "SCOUR"))
        self.assertEqual(
            disease_db_event_types(("ILL", "SCOURS", "SCOUR", "PNEU")),
            ("ILL", "SCOURS", "SCOUR", "PNEU"),
        )

    def test_tiles_issues_and_disease_filter_count_scour(self):
        init_db()
        today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdInventory).delete()

            def add(
                event: str,
                cow_id: str,
                *,
                days_ago: int,
                months: int,
                lact: int = 0,
                farm: str = "COF",
                cbrd: int | None = 200,
                gndr: str | None = "M",
            ) -> None:
                event_day = today - dt.timedelta(days=days_ago)
                db.add(
                    CowEvent(
                        cow_id=cow_id,
                        event=event,
                        event_date=event_day,
                        bdat=_birthday(event_day, months),
                        lact=lact,
                        farm=farm,
                        cbrd=cbrd,
                        gndr=gndr,
                        month_label=event_day.strftime("%b-%y"),
                    )
                )

            # Two spellings inside 7 days are one beef episode. Eight days is another.
            add("SCOUR", "beef-gap", days_ago=1, months=1)
            add("SCOURS", "beef-gap", days_ago=6, months=1)
            add("SCOUR", "beef-gap", days_ago=9, months=1)
            add("SCOUR", "beef-only", days_ago=2, months=1)
            # A cow case stays off the calf tile. A youngstock SCOUR is that tile.
            add("SCOUR", "cow", days_ago=1, months=40, lact=2, cbrd=1, gndr="F")
            add("SCOUR", "heifer", days_ago=1, months=4, cbrd=1, gndr="F")
            add("PNEU", "lung", days_ago=1, months=1)

        with get_session() as db:
            summary = build_home_herd_summary(db)
            issues = health_issues(db)
            scours = build_events_page_report(
                db,
                page_slug="disease",
                farms=["COF"],
                disease="SCOURS",
                event_from=today - dt.timedelta(days=30),
                event_to=today,
            )
            pneumonia = build_events_page_report(
                db,
                page_slug="disease",
                farms=["COF"],
                disease="PNEU",
                event_from=today - dt.timedelta(days=30),
                event_to=today,
            )
        beef = {row["farm"]: row for row in summary["beef_calves"]}
        self.assertEqual(beef["COF"]["scours"], 3)
        self.assertEqual(summary["calves"]["scours"], 0)
        self.assertEqual(summary["youngstock"]["scours"], 1)
        self.assertEqual(summary["youngstock"]["pneumonia"], 0)
        cof = next(row for row in summary["farms"] if row["farm"] == "COF")
        self.assertEqual(cof["pneumonia"], 0)

        beef_issue = next(
            issue for issue in issues if issue["metric"] == "beef_calf_scours" and issue["farm"] == "COF beef calves"
        )
        self.assertEqual(beef_issue["value"], 3)
        self.assertEqual(
            beef_issue["href"],
            "/events/disease?farm=COF&disease=SCOURS&stock=beef",
        )
        young = next(issue for issue in issues if issue["metric"] == "ys_scours")
        self.assertEqual(young["value"], 1)
        self.assertEqual(
            young["href"],
            "/events/disease?disease=SCOURS&stock=youngstock",
        )

        # The pair on beef-gap is one episode, plus the later one, beef-only,
        # the cow, and the heifer. Pneumonia stays on its own filter.
        self.assertEqual(scours["grand_total"]["COF"], 5)
        self.assertEqual(scours["grand_total"]["total"], 5)
        self.assertEqual(pneumonia["grand_total"]["total"], 1)


class StockGroupFilterTests(unittest.TestCase):
    """Disease and Deaths use the same four groups as the Home health tiles."""

    def setUp(self):
        init_db()
        self.today = dt.date.today()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdInventory).delete()

    def _on(self, days_ago: int) -> dt.date:
        return self.today - dt.timedelta(days=days_ago)

    def _event(
        self,
        db,
        cow_id: str,
        event: str,
        *,
        months: int,
        days_ago: int = 1,
        lact: int = 0,
        cbrd: int | None = 1,
        gndr: str | None = "F",
        farm: str = "ALH",
    ) -> None:
        event_day = self._on(days_ago)
        db.add(
            CowEvent(
                cow_id=cow_id,
                event=event,
                event_date=event_day,
                bdat=_birthday(event_day, months),
                lact=lact,
                farm=farm,
                cbrd=cbrd,
                gndr=gndr,
                month_label=event_day.strftime("%b-%y"),
            )
        )

    def _count(self, db, page: str, stock: str, disease: str | None = None) -> int:
        report = build_events_page_report(
            db,
            page_slug=page,
            stock_groups=[stock],
            disease=disease,
            event_from=self.today - dt.timedelta(days=30),
            event_to=self.today,
        )
        return report["grand_total"]["total"]

    def test_pages_match_the_tiles_and_dairy_bulls_are_beef(self):
        with get_session() as db:
            # Two treatments inside 7 days are one dairy-calf episode.
            self._event(db, "calf", "PNEU", months=1, days_ago=1)
            self._event(db, "calf", "PNEU", months=1, days_ago=5)
            self._event(db, "calf-died", "DIED", months=1)
            # A dairy bull under 3 months is beef, including when the herd file says so.
            self._event(db, "bull", "PNEU", months=1, gndr="M")
            self._event(db, "bull-died", "DIED", months=2, gndr="M")
            self._event(db, "file-bull", "PNEU", months=1, gndr="F", farm="SFR")
            db.add(
                HerdInventory(
                    cow_id="file-bull",
                    farm="SFR",
                    lact=0,
                    category="Dairy",
                    sbrd="HF",
                    gender="Male",
                    bdat=_birthday(self.today, 1),
                )
            )
            # A dairy bull stays beef after the 3-month birthday, including
            # when the event says heifer and the herd file says male.
            self._event(db, "older-bull", "PNEU", months=8, gndr="M")
            self._event(db, "older-bull-died", "DIED", months=8, gndr="M")
            self._event(db, "file-older-bull", "PNEU", months=8, gndr="F", farm="PRK")
            db.add(
                HerdInventory(
                    cow_id="file-older-bull",
                    farm="PRK",
                    lact=0,
                    category="Dairy",
                    sbrd="HF",
                    gender="Male",
                    bdat=_birthday(self.today, 8),
                )
            )
            # A beef-breed heifer over 3 months is beef. An unclassified
            # animal is on none of the tiles.
            self._event(db, "beef-heifer", "PNEU", months=4, cbrd=121, farm="COF")
            self._event(db, "unknown-older", "PNEU", months=8, cbrd=None, gndr=None)
            self._event(db, "heifer", "PNEU", months=6)
            self._event(db, "cow", "PNEU", months=40, lact=2)
            self._event(db, "cow-died", "DIED", months=40, lact=2)
            # No breed and no herd row is not on a calf tile.
            self._event(db, "unknown", "PNEU", months=1, cbrd=None, gndr=None)

        with get_session() as db:
            summary = build_home_herd_summary(db)
            beef = {row["farm"]: row for row in summary["beef_calves"]}
            alh = next(row for row in summary["farms"] if row["farm"] == "ALH")
            self.assertEqual(summary["calves"]["pneumonia"], 1)
            self.assertEqual(summary["calves"]["mortality"], 1)
            self.assertEqual(beef["ALH"]["pneumonia"], 2)
            self.assertEqual(beef["ALH"]["mortality"], 2)
            self.assertEqual(beef["SFR"]["pneumonia"], 1)
            self.assertEqual(beef["PRK"]["pneumonia"], 1)
            self.assertEqual(beef["COF"]["pneumonia"], 1)
            self.assertEqual(summary["youngstock"]["pneumonia"], 1)
            self.assertEqual(summary["youngstock"]["mortality"], 0)
            self.assertEqual(alh["pneumonia"], 1)
            self.assertEqual(alh["mortality"], 1)

            self.assertEqual(self._count(db, "disease", "calves", "PNEU"), summary["calves"]["pneumonia"])
            self.assertEqual(
                self._count(db, "disease", "beef", "PNEU"),
                sum(row["pneumonia"] for row in beef.values()),
            )
            self.assertEqual(
                self._count(db, "disease", "youngstock", "PNEU"),
                summary["youngstock"]["pneumonia"],
            )
            self.assertEqual(self._count(db, "disease", "dairy", "PNEU"), alh["pneumonia"])
            self.assertEqual(self._count(db, "deaths", "calves"), summary["calves"]["mortality"])
            self.assertEqual(
                self._count(db, "deaths", "beef"),
                sum(row["mortality"] for row in beef.values()),
            )
            self.assertEqual(self._count(db, "deaths", "youngstock"), summary["youngstock"]["mortality"])
            self.assertEqual(self._count(db, "deaths", "dairy"), alh["mortality"])


if __name__ == "__main__":
    unittest.main()
