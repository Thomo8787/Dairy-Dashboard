"""Every page keeps an earlier event on the farm the animal was on that day.

Set TEST_DATABASE_URL to an empty Postgres database to run these there.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="event-farms-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_DB_PATH}"

from sqlalchemy import func, select  # noqa: E402

from services import conception_report  # noqa: E402
from services.births_report import build_births_report  # noqa: E402
from services.calving_yard import calving_yard_tiles  # noqa: E402
from services.cattle_sales import list_cattle_sales  # noqa: E402
from services.database import (  # noqa: E402
    CattleSaleLine,
    CowEvent,
    FallenStockCheck,
    HerdBirth,
    HerdInventory,
    SalesPaymentRecord,
    StockBnameTransfer,
    get_session,
    init_db,
)
from services.event_farms import (  # noqa: E402
    EventFarmHistory,
    event_farm,
    event_farm_in,
    farms_sharing_file,
)
from services.events_common import (  # noqa: E402
    _count_home_health,
    _sql_disease_episodes,
    build_events_page_report,
)
from services.fallen_stock import (  # noqa: E402
    check_off_fallen_stock,
    list_fallen_stock,
    unarchive_fallen_stock,
)
from services.farm_conception_issues import _window_services  # noqa: E402
from services.pen_gain_table import build_pen_gain_table  # noqa: E402
from services.room_display import _cow_health_months, _first_service_points  # noqa: E402
from services.sales_payments import list_sales_payments  # noqa: E402
from services.stp_report import build_stp_report  # noqa: E402
from services.tesco_report import build_tesco_report  # noqa: E402
from services.urine_ph_report import build_urine_ph_report  # noqa: E402
from services.weights_report import build_weights_report  # noqa: E402

TODAY = dt.date(2027, 1, 1)
MOVED_ON = dt.date(2026, 12, 29)
FRESH_ON = dt.date(2026, 12, 7)
DECEMBER = {"event_from": dt.date(2026, 12, 1), "event_to": dt.date(2026, 12, 31)}
MOVED = "UK900000100001"


def _event(db, name, day, *, etag=MOVED, farm="BNK", lact=1, **values):
    values.setdefault("gndr", "F")
    values.setdefault("cbrd", 1)
    db.add(
        CowEvent(
            farm=farm,
            etag=etag,
            cow_id=etag[-5:],
            event=name,
            event_date=day,
            lact=lact,
            month_label=day.strftime("%b-%y"),
            fiscal_year=day.year,
            sort_key=day.year * 100 + day.month,
            import_timestamp=dt.datetime(2027, 1, 1),
            **values,
        )
    )


def _change(db, *, etag=MOVED, from_farm="ALH", to_farm="BNK", day=MOVED_ON):
    db.add(
        StockBnameTransfer(
            etag=etag,
            cow_id=etag[-5:],
            from_farm=from_farm,
            to_farm=to_farm,
            transfer_date=day,
            stock_group="cows",
            dated_by="known",
        )
    )


class EventFarmCase(unittest.TestCase):
    """One heifer who calved at ALH and moved to BNK, as the next ALH file stores her."""

    def setUp(self):
        init_db()
        with get_session() as db:
            for model in (
                CowEvent,
                HerdBirth,
                HerdInventory,
                StockBnameTransfer,
                CattleSaleLine,
                FallenStockCheck,
                SalesPaymentRecord,
            ):
                db.query(model).delete()
            _change(db)
            _event(db, "FRESH", FRESH_ON, fdat=FRESH_ON)
        conception_report._CACHE.update({"stamp": None, "cube": None})

    def _add(self, name, day, **values):
        with get_session() as db:
            _event(db, name, day, **values)

    def _totals(self, page, farms=None, **values):
        with get_session() as db:
            report = build_events_page_report(db, page_slug=page, farms=farms, **{**DECEMBER, **values})
        return report["grand_total"]["ALH"], report["grand_total"]["BNK"]

    def _assert_page_at_alh(self, page, count=1, **values):
        self.assertEqual(self._totals(page, **values), (count, 0))
        self.assertEqual(self._totals(page, ["ALH"], **values), (count, 0))
        self.assertEqual(self._totals(page, ["BNK"], **values), (0, 0))


class EventFarmRuleTests(EventFarmCase):
    def _farms(self, etag):
        with get_session() as db:
            rows = db.execute(
                select(CowEvent, event_farm(db)).where(CowEvent.etag == etag).order_by(CowEvent.event_date)
            ).all()
            history = EventFarmHistory.load(db)
            for event, farm in rows:
                self.assertEqual(history.for_event(event), farm)
                for asked in (["ALH"], ["BNK"], ["ALH", "BNK"], ["SFR"]):
                    found = db.scalar(
                        select(func.count())
                        .select_from(CowEvent)
                        .where(CowEvent.id == event.id, event_farm_in(db, asked))
                    )
                    self.assertEqual(found, int(farm in asked), (farm, asked))
            return [farm for _event_row, farm in rows]

    def test_an_event_counts_at_bnk_only_from_the_day_she_moved(self):
        self._add("LAME", MOVED_ON - dt.timedelta(days=1))
        self._add("MOVE", MOVED_ON)
        self._add("LAME", MOVED_ON + dt.timedelta(days=1))
        self.assertEqual(self._farms(MOVED), ["ALH", "ALH", "BNK", "BNK"])

    def test_two_moves_give_each_event_the_farm_between_them(self):
        with get_session() as db:
            _change(db, from_farm="BNK", to_farm="ALH", day=dt.date(2026, 12, 31))
            db.query(CowEvent).delete()
            for day in (20, 30, 31):
                _event(db, "LAME", dt.date(2026, 12, day), farm="ALH")
        self.assertEqual(self._farms(MOVED), ["ALH", "BNK", "ALH"])

    def test_a_finished_lactation_keeps_the_farm_it_was_recorded_on(self):
        etag = "UK900000100002"
        with get_session() as db:
            _change(db, etag=etag, from_farm="BNK", to_farm="ALH")
            _event(db, "BRED", dt.date(2024, 1, 5), etag=etag, farm="ALH", lact=0)
            _event(db, "FRESH", dt.date(2024, 10, 1), etag=etag, farm="ALH")
            _event(db, "FRESH", dt.date(2025, 11, 1), etag=etag, farm="ALH", lact=2)
            _event(db, "BRED", dt.date(2026, 2, 1), etag=etag, farm="ALH", lact=2)
        self.assertEqual(self._farms(etag), ["ALH", "ALH", "BNK", "BNK"])

    def test_a_row_from_another_farms_own_file_is_left_there(self):
        self._add("BRED", dt.date(2025, 3, 1), farm="SFR", lact=0)
        self.assertEqual(self._farms(MOVED), ["SFR", "ALH"])

    def test_an_animal_who_never_moved_keeps_the_stored_farm(self):
        self._add("FRESH", FRESH_ON, etag="UK900000100003")
        self.assertEqual(self._farms("UK900000100003"), ["BNK"])

    def test_only_alh_and_bnk_share_a_file(self):
        self.assertEqual(farms_sharing_file(["BNK", "SFR"]), ["BNK", "SFR", "ALH"])
        self.assertEqual(farms_sharing_file(["SFR"]), ["SFR"])

    def test_a_change_saved_later_in_the_session_is_used(self):
        etag = "UK900000100004"
        with get_session() as db:
            _event(db, "FRESH", FRESH_ON, etag=etag)
            db.flush()
            query = lambda: db.scalar(select(event_farm(db)).where(CowEvent.etag == etag))  # noqa: E731
            self.assertEqual(query(), "BNK")
            _change(db, etag=etag)
            db.flush()
            self.assertEqual(query(), "ALH")


class EventPageTests(EventFarmCase):
    def test_calvings(self):
        self._add("FRESH", MOVED_ON, etag="UK900000100005")
        self.assertEqual(self._totals("calvings"), (1, 1))
        self.assertEqual(self._totals("calvings", ["ALH"]), (1, 0))
        self.assertEqual(self._totals("calvings", ["BNK"]), (0, 1))

    def test_breedings_deaths_sales_and_hoof_trimming(self):
        day = dt.date(2026, 12, 20)
        self._add("BRED", day, remark="ANGUS.b")
        self._add("DIED", day, remark="PNEU")
        self._add("SOLD", day, remark="CULL")
        self._add("FOOTRIM", day, remark="ROUTINE", protocols="ROUTINE")
        for page in ("breedings", "deaths", "sales", "hooftrimming"):
            with self.subTest(page=page):
                self._assert_page_at_alh(page)

    def test_one_illness_across_the_move_counts_once_where_it_began(self):
        self._add("MAST", MOVED_ON - dt.timedelta(days=2))
        self._add("MAST", MOVED_ON + dt.timedelta(days=1))
        # The page never looks before the farm's own first case, so BNK has an older one.
        self._add("MAST", dt.date(2026, 11, 1), etag="UK900000100006")
        self._assert_page_at_alh("disease", disease="MAST")
        with get_session() as db:
            tiles = _sql_disease_episodes(
                db, ["ALH", "BNK"], DECEMBER["event_from"], TODAY, codes=("MAST",)
            )
        self.assertEqual(tiles, {"ALH": {"MAST": 1}, "BNK": {}})

    def test_disease_incidence_sets_her_against_the_farm_she_calved_on(self):
        self._add("METR", dt.date(2026, 12, 12), fdat=FRESH_ON)
        with get_session() as db:
            report = build_events_page_report(db, page_slug="disease", disease="METR", **DECEMBER)
        summary = report["disease_incidence"]["summary"]
        self.assertEqual((summary["ALH"]["affected"], summary["ALH"]["cohort_size"]), (1, 1))
        self.assertEqual((summary["BNK"]["affected"], summary["BNK"]["cohort_size"]), (0, 0))

    def test_urine_ph(self):
        self._add("URINEPH", dt.date(2026, 12, 12), remark="6.5")
        for farms, count in ((None, 1), (["ALH"], 1), (["BNK"], 0)):
            with get_session() as db:
                report = build_urine_ph_report(db, farms=farms, **DECEMBER)
            self.assertEqual(report["total"]["total"], count)
            self.assertEqual(report["farms"]["BNK"]["total"], 0)


class CalfPageTests(EventFarmCase):
    """A calf born at ALH and moved on 29 December."""

    BORN = dt.date(2026, 12, 2)
    CALF = "UK900000200001"

    def setUp(self):
        super().setUp()
        with get_session() as db:
            _change(db, etag=self.CALF)
            db.add(
                HerdBirth(
                    farm="BNK", etag=self.CALF, cow_id=self.CALF[-5:], bdat=self.BORN,
                    birth_weight_kg=40, gndr="F", cbrd=1,
                )
            )
            _event(db, "STP", dt.date(2026, 12, 4), etag=self.CALF, lact=0, bdat=self.BORN, remark="5.8")
            _event(db, "MOVE", self.BORN, etag=self.CALF, lact=0, bdat=self.BORN, remark="F001T101")
            _event(db, "MEASURE", dt.date(2026, 12, 22), etag=self.CALF, lact=0, bdat=self.BORN, remark="60")
            _event(db, "PNEU", dt.date(2026, 12, 20), etag=self.CALF, lact=0, bdat=self.BORN)

    def test_births(self):
        window = {"event_from": self.BORN.replace(day=1), "event_to": TODAY}
        for farms, count in ((["ALH"], 1), (["BNK"], 0)):
            with get_session() as db:
                report = build_births_report(db, farms=farms, **window)
            self.assertEqual(report["grand_total"][farms[0]], count)
            self.assertEqual(report["table_grand_total"]["farms"][farms[0]]["total"], count)
            self.assertEqual(report["category_range_summary"]["total"], count)

    def test_calf_illness_is_set_against_the_farm_she_was_born_on(self):
        # The page starts at the first case, so an older one keeps her birth inside it.
        self._add(
            "PNEU", dt.date(2026, 11, 1), etag="UK900000200002", farm="ALH", lact=0,
            bdat=dt.date(2026, 10, 1),
        )
        with get_session() as db:
            report = build_events_page_report(
                db, page_slug="disease", disease="PNEU", stock_groups=["calves"], **DECEMBER
            )
        summary = report["disease_incidence"]["summary"]
        self.assertEqual((summary["ALH"]["affected"], summary["ALH"]["cohort_size"]), (1, 1))
        self.assertEqual((summary["BNK"]["affected"], summary["BNK"]["cohort_size"]), (0, 0))

    def test_total_protein(self):
        for farms, count in ((["ALH"], 1), (["BNK"], 0)):
            with get_session() as db:
                report = build_stp_report(db, farms=farms)
            self.assertEqual(report["total"]["total"], count)

    def test_weights(self):
        for farms, count in ((["ALH"], 2), (["BNK"], 0)):
            with get_session() as db:
                points = build_weights_report(db, farms=farms, today=TODAY)["points"]
            self.assertEqual([point["farm"] for point in points], farms * count)

    def test_calf_pens(self):
        for farms, cases in ((["ALH"], 1), (["BNK"], 0)):
            with get_session() as db:
                rows = build_pen_gain_table(db, farms=farms)
            self.assertEqual(len(rows), cases, rows)


class FertilityTests(EventFarmCase):
    """Served at ALH in June, moved to BNK on 29 June, and checked there in July."""

    SERVED = dt.date(2026, 6, 20)

    def setUp(self):
        super().setUp()
        with get_session() as db:
            db.query(StockBnameTransfer).delete()
            db.query(CowEvent).delete()
            _change(db, day=dt.date(2026, 6, 29))
            _event(db, "FRESH", dt.date(2026, 4, 20), fdat=dt.date(2026, 4, 20))
            _event(db, "BRED", self.SERVED, remark="ANGUS.b", technician="Ann", dim=61)
            _event(db, "PREG", dt.date(2026, 7, 28))
            # A main pregnancy-check day at each farm, so June services are old enough to count.
            for farm, tag in (("ALH", 1), ("BNK", 2)):
                for number in range(12):
                    _event(db, "OPEN", dt.date(2026, 7, 28), etag=f"UK9000003{tag}{number:04d}", farm=farm)

    def test_a_service_counts_at_alh_when_it_is_confirmed_at_bnk(self):
        with get_session() as db:
            tables = conception_report.conception_tables(db, None, "2026-06", "2026-06")
        found = {table["farm"]: table["total"]["preg"] for table in tables["month_tables"]}
        self.assertEqual((found["ALH"], found["BNK"]), (1, 0))

    def test_a_change_saved_after_the_page_was_opened_moves_the_service(self):
        with get_session() as db:
            db.query(StockBnameTransfer).delete()
            before = conception_report.conception_tables(db, ["ALH"], "2026-06", "2026-06")
            _change(db, day=dt.date(2026, 6, 29))
            db.flush()
            after = conception_report.conception_tables(db, ["ALH"], "2026-06", "2026-06")
        self.assertEqual(
            [tables["month_tables"][0]["total"]["preg"] for tables in (before, after)], [0, 1]
        )

    def test_the_sire_and_technician_issues_use_the_service_farm(self):
        window = (dt.date(2026, 6, 1), dt.date(2026, 6, 30))
        for farm, expected in (("ALH", 1), ("BNK", 0)):
            with get_session() as db:
                rows = _window_services(
                    db, farms=[farm], lact_eq=None, lact_min=1, today=TODAY, windows={farm: window},
                )
            self.assertEqual(len(rows[farm]), expected)

    def test_days_to_first_service_on_the_lunch_room_display(self):
        start, months = dt.date(2026, 6, 1), [dt.date(2026, 6, 1)]
        with get_session() as db:
            alh = _first_service_points(db, "ALH", start, TODAY, months)
            bnk = _first_service_points(db, "BNK", start, TODAY, months)
        self.assertEqual([point["value"] for point in alh], [61])
        self.assertEqual([point["value"] for point in bnk], [None])


class HomeAndDisplayTests(EventFarmCase):
    def setUp(self):
        super().setUp()
        self._add("DIED", dt.date(2026, 12, 22), remark="PNEU")
        self._add("LAME", dt.date(2026, 12, 21))

    def test_home_deaths_and_lameness(self):
        with get_session() as db:
            recent = _count_home_health(db, ["ALH", "BNK"], TODAY)[0]
        self.assertEqual((recent["ALH"]["mortality"], recent["BNK"]["mortality"]), (1, 0))
        self.assertEqual((recent["ALH"]["lameness"], recent["BNK"]["lameness"]), (1, 0))

    def test_display_deaths_and_lameness(self):
        with get_session() as db:
            alh = _cow_health_months(db, "ALH", dt.date(2026, 12, 1), TODAY)
            bnk = _cow_health_months(db, "BNK", dt.date(2026, 12, 1), TODAY)
        self.assertEqual((sum(alh["mortality"].values()), sum(alh["lameness"].values())), (1, 1))
        self.assertEqual((sum(bnk["mortality"].values()), sum(bnk["lameness"].values())), (0, 0))

    def _tesco(self, label, month):
        with get_session() as db:
            report = build_tesco_report(db, "BNK", month_from=month, month_to=month, today=dt.date(2027, 2, 1))
        return next(row["figures"] for row in report["rows"] if row["label"] == label)

    def test_tesco_leaves_out_a_death_at_alh(self):
        december = dt.date(2026, 12, 1)
        label = "Number of Cows Died or Culled On Farm"
        self.assertEqual(self._tesco(label, december), [0])
        self._add("DIED", dt.date(2026, 12, 23), etag="UK900000100007", remark="PNEU")
        self.assertEqual(self._tesco(label, december), [1])

    def test_tesco_counts_a_heifer_at_bnk_from_the_month_she_moved(self):
        etag = "UK900000100008"
        with get_session() as db:
            # The months on offer start at the farm's own first event.
            _event(db, "DRY", dt.date(2026, 6, 1), etag="UK900000100009")
            _change(db, etag=etag)
            _event(db, "MOVE", dt.date(2026, 3, 1), etag=etag, lact=0, bdat=dt.date(2025, 6, 1))
            db.add(
                HerdInventory(
                    farm="BNK", etag=etag, cow_id=etag[-5:], bdat=dt.date(2025, 6, 1), lact=0,
                    gender="Female", sbrd="HF", category="Youngstock",
                )
            )
        label = "Total Number of Dairy Replacements Greater than 6 Months"
        self.assertEqual(self._tesco(label, dt.date(2026, 11, 1)), [0])
        self.assertEqual(self._tesco(label, dt.date(2026, 12, 1)), [1])


class OfficeTests(EventFarmCase):
    DIED = dt.date(2026, 12, 22)
    SOLD = dt.date(2026, 12, 23)

    def setUp(self):
        super().setUp()
        self._add("DIED", self.DIED, remark="PNEU")
        self._add("SOLD", self.SOLD, remark="CULL")

    def _fallen(self, farms, status="active"):
        with get_session() as db:
            return [row["farm"] for row in list_fallen_stock(db, status=status, farms=farms)["rows"]]

    def test_fallen_stock(self):
        self.assertEqual(self._fallen(["ALH"]), ["ALH"])
        self.assertEqual(self._fallen(["BNK"]), [])
        item = {
            "farm": "ALH", "cow_id": MOVED[-5:], "etag": MOVED, "event_date": self.DIED.isoformat(),
        }
        with get_session() as db:
            self.assertEqual(check_off_fallen_stock(db, [item], None)["checked"], 1)
        self.assertEqual(self._fallen(["ALH"]), [])
        self.assertEqual(self._fallen(["ALH"], "archived"), ["ALH"])

    def test_a_passport_ticked_at_bnk_stays_ticked(self):
        with get_session() as db:
            db.add(
                FallenStockCheck(
                    farm="BNK", cow_id=MOVED[-5:], etag=MOVED, event_date=self.DIED, checked_on=TODAY,
                )
            )
        self.assertEqual(self._fallen(["ALH", "BNK"]), [])
        self.assertEqual(self._fallen(["ALH"], "archived"), ["ALH"])
        self.assertEqual(self._fallen(["BNK"], "archived"), [])
        item = {
            "farm": "ALH", "cow_id": MOVED[-5:], "etag": MOVED, "event_date": self.DIED.isoformat(),
        }
        with get_session() as db:
            self.assertEqual(unarchive_fallen_stock(db, [item])["returned"], 1)

    def test_sales_payments(self):
        for farms, expected in ((["ALH"], ["ALH"]), (["BNK"], [])):
            with get_session() as db:
                rows = list_sales_payments(db, farms=farms)["rows"]
            self.assertEqual([row["farm"] for row in rows], expected)

    def test_a_payment_archived_at_bnk_does_not_come_back(self):
        with get_session() as db:
            db.add(
                SalesPaymentRecord(
                    farm="BNK", cow_id=MOVED[-5:], etag=MOVED, event_date=self.SOLD,
                    paid_at=dt.datetime(2026, 12, 30), archived_at=dt.datetime(2026, 12, 30),
                )
            )
        with get_session() as db:
            self.assertEqual(list_sales_payments(db, farms=["ALH", "BNK"])["rows"], [])

    def test_cattle_sales_matches_the_alh_remittance_to_the_alh_sale(self):
        with get_session() as db:
            db.add(
                CattleSaleLine(
                    farm="ALH", etag=MOVED, sale_date=self.SOLD, kill_date=self.SOLD,
                    cold_weight_kg=300, amount_gbp=1200, buyer="Pickstock",
                )
            )
        with get_session() as db:
            rows = list_cattle_sales(db, farms=["ALH"])["rows"]
        self.assertEqual([row["farm_sold"] for row in rows], ["ALH"])


class CloseUpTests(EventFarmCase):
    def test_her_days_in_close_up_include_the_moves_before_she_calved(self):
        # The moves before calving are in the finished lactation, still at ALH.
        with get_session() as db:
            _event(db, "MOVE", dt.date(2026, 11, 16), farm="ALH", lact=0, remark="F010T020")
            _event(db, "MOVE", FRESH_ON, remark="F020T001")
            db.add(
                HerdBirth(
                    farm="ALH", etag="UK900000200009", cow_id="00009", bdat=FRESH_ON, gndr="F", cbrd=1,
                    category="Dairy", dam_id=MOVED[-5:], dam_etag=MOVED,
                )
            )
        with get_session() as db:
            dairy = calving_yard_tiles(db, today=TODAY)["dairy"]
        self.assertEqual(dairy["days_in_close_up_heifers_count_30"], 1)
        self.assertEqual(dairy["days_in_close_up_heifers_avg_30"], 21.0)


if __name__ == "__main__":
    unittest.main()
