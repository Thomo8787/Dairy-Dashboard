"""COF figures submitted to Müller for Sainsbury's."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="sainsburys-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.auth import create_user  # noqa: E402
from services.database import (  # noqa: E402
    STOCK_GROUP_COWS,
    CowEvent,
    HerdBirth,
    StockAccrualEventAdjustment,
    StockPurchaseAnimal,
    get_session,
    init_db,
)
from services.navigation import NAV_ITEMS  # noqa: E402
from services.sainsburys_report import build_sainsburys_report  # noqa: E402

TODAY = dt.date(2026, 12, 7)
OCT = dt.date(2026, 10, 1)
NOV = dt.date(2026, 11, 1)


def _add(db, **kwargs):
    kwargs.setdefault("farm", "COF")
    db.add(CowEvent(**kwargs))


class SainsburysReportTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            db.query(StockPurchaseAnimal).delete()
            db.query(StockAccrualEventAdjustment).delete()

            _add(db, cow_id="800", event="FRESH", event_date=dt.date(2026, 9, 1), lact=2, fdat=dt.date(2026, 9, 1), bdat=dt.date(2022, 1, 1))
            _add(db, cow_id="801", event="FRESH", event_date=dt.date(2026, 1, 1), lact=2, fdat=dt.date(2026, 1, 1), bdat=dt.date(2021, 1, 1))
            _add(db, cow_id="801", event="SOLD", event_date=dt.date(2026, 11, 30), lact=2, fdat=dt.date(2026, 1, 1), remark="CULL", dim=200)

            _add(db, cow_id="900", etag="UK900", event="BRED", event_date=dt.date(2026, 10, 6), lact=3, edat=dt.date(2026, 10, 6), bdat=dt.date(2020, 1, 1), fdat=dt.date(2026, 8, 1))
            _add(db, cow_id="900", etag="UK900", farm="ALH", event="FRESH", event_date=dt.date(2026, 8, 1), lact=3, fdat=dt.date(2026, 8, 1), bdat=dt.date(2020, 1, 1))
            _add(db, cow_id="901", etag="UK901", event="FRESH", event_date=dt.date(2026, 11, 20), lact=1, edat=dt.date(2026, 10, 1), bdat=dt.date(2024, 1, 1), fdat=dt.date(2026, 11, 20))
            _add(db, cow_id="902", etag="UK902", event="BRED", event_date=dt.date(2026, 10, 8), lact=4, edat=dt.date(2026, 10, 8), bdat=dt.date(2019, 1, 1), fdat=dt.date(2026, 6, 1))
            _add(db, cow_id="902", etag="UK902", farm="ALH", event="FRESH", event_date=dt.date(2026, 6, 1), lact=4, fdat=dt.date(2026, 6, 1), bdat=dt.date(2019, 1, 1))
            _add(db, cow_id="902", etag="UK902", farm="ALH", event="DRY", event_date=dt.date(2026, 9, 1), lact=4, fdat=dt.date(2026, 6, 1), bdat=dt.date(2019, 1, 1))

            _add(db, cow_id="910", event="SOLD", event_date=dt.date(2026, 10, 12), lact=4, remark="CAR18")
            _add(db, cow_id="911", event="SOLD", event_date=dt.date(2026, 10, 13), lact=3, remark="ALH")
            _add(db, cow_id="912", event="MOVEOFF", event_date=dt.date(2026, 10, 14), lact=2, remark="PRK")
            _add(db, cow_id="913", event="SOLD", event_date=dt.date(2026, 10, 15), lact=5, remark="CULL", dim=100)
            _add(db, cow_id="914", event="SOLD", event_date=dt.date(2026, 10, 16), lact=2, remark="COF")
            _add(db, cow_id="915", event="SOLD", event_date=dt.date(2026, 10, 17), lact=2, remark="PH")

            _add(db, cow_id="916", event="SOLD", event_date=dt.date(2026, 11, 2), lact=2, remark="TB", dim=10, fdat=dt.date(2026, 10, 23))
            _add(db, cow_id="917", event="SOLD", event_date=dt.date(2026, 11, 3), lact=2, remark="CAR11", dim=80)
            _add(db, cow_id="918", event="DIED", event_date=dt.date(2026, 11, 4), lact=1, remark="OFS")
            _add(db, cow_id="919", event="DIED", event_date=dt.date(2026, 11, 5), lact=3)
            _add(db, cow_id="920", event="DIED", event_date=dt.date(2026, 11, 6), lact=2, remark="TB")
            _add(db, cow_id="921", event="SOLD", event_date=dt.date(2026, 11, 7), lact=1, remark="CULL", dim=12, fdat=dt.date(2026, 10, 26))
            _add(db, cow_id="922", event="DIED", event_date=dt.date(2026, 11, 8), lact=1)
            _add(db, cow_id="923", event="SOLD", event_date=dt.date(2026, 11, 9), lact=1, remark="DAIRY", dim=5, fdat=dt.date(2026, 11, 4))
            _add(db, cow_id="924", event="SOLD", event_date=dt.date(2026, 11, 10), lact=6, remark="BLADE", dim=20, fdat=dt.date(2026, 10, 21))
            _add(
                db,
                cow_id="931",
                etag="UK931",
                event="SOLD",
                event_date=dt.date(2026, 11, 16),
                lact=2,
                remark="CULL",
                dim=80,
            )
            db.add(
                StockPurchaseAnimal(
                    farm="ALH",
                    source_farm="COF",
                    etag="UK931",
                    edat=dt.date(2026, 11, 16),
                    bdat=dt.date(2020, 1, 1),
                    lact=2,
                    stock_group=STOCK_GROUP_COWS,
                    accrual_date=dt.date(2026, 11, 16),
                )
            )

            _add(db, cow_id="925", event="FRESH", event_date=dt.date(2026, 10, 3), lact=1, fdat=dt.date(2026, 10, 3), bdat=dt.date(2024, 3, 1))
            _add(db, cow_id="926", event="FRESH", event_date=dt.date(2026, 10, 4), lact=3, fdat=dt.date(2026, 10, 4), bdat=dt.date(2021, 4, 1))
            _add(db, cow_id="927", event="FRESH", event_date=dt.date(2026, 10, 20), lact=2, fdat=dt.date(2026, 10, 20), bdat=dt.date(2022, 2, 1), etag="UK927")
            _add(db, cow_id="928", event="FRESH", event_date=dt.date(2026, 10, 21), lact=2, fdat=dt.date(2026, 10, 21), bdat=dt.date(2022, 2, 2), etag="UK928")
            _add(db, cow_id="929", etag="UK929", event="FRESH", event_date=dt.date(2026, 10, 22), lact=2, fdat=dt.date(2026, 10, 22), bdat=dt.date(2022, 2, 3))
            _add(db, cow_id="930", etag="UK930", event="FRESH", event_date=dt.date(2026, 10, 22), lact=4, fdat=dt.date(2026, 10, 22), bdat=dt.date(2019, 2, 3))
            db.add(HerdBirth(cow_id="c925", bdat=dt.date(2026, 10, 3), dam_id="925", farm="COF"))
            db.add(HerdBirth(cow_id="c926", bdat=dt.date(2026, 10, 4), dam_id="926", farm="COF"))
            db.add(HerdBirth(cow_id="c927", bdat=dt.date(2026, 10, 20), sire_id="SIRE", dam_etag="UK927", farm="ALH"))
            db.add(HerdBirth(cow_id="c928", bdat=dt.date(2026, 10, 21), dam_id="928", sire_id="SIRE", farm="COF"))
            db.add(HerdBirth(cow_id="old928", bdat=dt.date(2025, 10, 21), dam_id="928", farm="COF"))
            db.add(HerdBirth(cow_id="c929", bdat=dt.date(2026, 10, 22), dam_id="", dam_etag="UK929", farm="COF"))
            db.add(HerdBirth(cow_id="c930", bdat=dt.date(2026, 10, 22), dam_id="9999", dam_etag="UK930", sire_id="UK930", farm="COF"))
            db.add(HerdBirth(cow_id="c901", bdat=dt.date(2026, 11, 20), dam_id="901", farm="COF"))

            _add(db, cow_id="940", event="MAST", event_date=dt.date(2026, 10, 5), lact=2, remark="UDDKETL", dim=10)
            _add(db, cow_id="940", event="MAST", event_date=dt.date(2026, 10, 8), lact=2, remark="SYNULOX", dim=13)
            _add(db, cow_id="941", event="MAST", event_date=dt.date(2026, 10, 6), lact=2, remark="SYNULOX", dim=40)
            _add(db, cow_id="942", event="DA", event_date=dt.date(2026, 10, 28), lact=3)
            _add(db, cow_id="942", event="DA", event_date=dt.date(2026, 11, 2), lact=3)
            _add(db, cow_id="943", event="MF", event_date=dt.date(2026, 11, 11), lact=2)
            _add(db, cow_id="944", event="RP", event_date=dt.date(2026, 11, 12), lact=1)
            _add(db, cow_id="950", event="PNEU", event_date=dt.date(2026, 11, 1), lact=0, bdat=dt.date(2026, 9, 1))
            _add(db, cow_id="951", event="PNEU", event_date=dt.date(2026, 11, 1), lact=0, bdat=dt.date(2026, 8, 1))
            _add(db, cow_id="952", event="SCOUR", event_date=dt.date(2026, 11, 3), lact=0, bdat=dt.date(2026, 10, 1))
            _add(db, cow_id="952", event="SCOURS", event_date=dt.date(2026, 11, 5), lact=0, bdat=dt.date(2026, 10, 1))
            _add(db, cow_id="953", event="PNEU", event_date=dt.date(2026, 11, 4), lact=2, bdat=dt.date(2024, 1, 1))
            _add(db, cow_id="999", farm="ALH", event="MAST", event_date=dt.date(2026, 10, 5), lact=2, remark="SYNULOX", dim=3)

            # Deaths 1-28 Days: on-farm calf deaths aged 1 through 28 days.
            _add(db, cow_id="d1", event="DIED", event_date=dt.date(2026, 10, 10), lact=0, bdat=dt.date(2026, 10, 9))
            _add(db, cow_id="d28", event="DIED", event_date=dt.date(2026, 10, 29), lact=0, bdat=dt.date(2026, 10, 1))
            _add(db, cow_id="d0", event="DIED", event_date=dt.date(2026, 10, 11), lact=0, bdat=dt.date(2026, 10, 11))
            _add(db, cow_id="d29", event="DIED", event_date=dt.date(2026, 10, 30), lact=0, bdat=dt.date(2026, 10, 1))
            _add(db, cow_id="dofs", event="DIED", event_date=dt.date(2026, 10, 15), lact=0, bdat=dt.date(2026, 10, 1), remark="OFS")
            _add(db, cow_id="dcert", event="DIED", event_date=dt.date(2026, 10, 16), lact=0, bdat=dt.date(2026, 10, 2), remark="CERT")
            _add(db, cow_id="dtb", event="DIED", event_date=dt.date(2026, 10, 17), lact=0, bdat=dt.date(2026, 10, 3), remark="TB")
            _add(db, cow_id="dcar", event="DIED", event_date=dt.date(2026, 10, 18), lact=0, bdat=dt.date(2026, 10, 4), remark="CAR11")
            _add(db, cow_id="dother", event="DIED", event_date=dt.date(2026, 10, 19), lact=0, bdat=dt.date(2026, 10, 5), remark="OTHER")
            _add(db, cow_id="dsmall", event="DIED", event_date=dt.date(2026, 10, 20), lact=0, bdat=dt.date(2026, 10, 6), remark="SMALL")
            _add(db, cow_id="dbvd", event="DIED", event_date=dt.date(2026, 10, 21), lact=0, bdat=dt.date(2026, 10, 7), remark="BVD")
            _add(db, cow_id="ddest", event="DIED", event_date=dt.date(2026, 10, 22), lact=0, bdat=dt.date(2026, 10, 8), dest="Cneild")
            _add(db, cow_id="dnone", event="DIED", event_date=dt.date(2026, 10, 23), lact=0)
            _add(db, cow_id="dnov", event="DIED", event_date=dt.date(2026, 11, 15), lact=0, bdat=dt.date(2026, 11, 1))
            _add(db, cow_id="dalh", farm="ALH", event="DIED", event_date=dt.date(2026, 10, 12), lact=0, bdat=dt.date(2026, 10, 5))

    def _report(self, **kwargs):
        with get_session() as db:
            return build_sainsburys_report(db, today=TODAY, **kwargs)

    def _row(self, report, label, which=0):
        matches = [row for row in report["rows"] if row["label"] == label]
        return matches[which]["figures"]

    def test_defaults_to_the_last_two_full_months(self):
        report = self._report()
        self.assertEqual([month["iso"] for month in report["months"]], ["2026-11", "2026-10"])
        self.assertNotIn("2026-12", [month["iso"] for month in report["slider"]["months"]])
        self.assertEqual(report["slider"]["from"], "2026-10")
        self.assertEqual(report["slider"]["to"], "2026-11")

    def test_rows_and_the_lines_left_blank(self):
        report = self._report()
        labels = [row["label"] for row in report["rows"]]
        self.assertEqual(labels.count("Total Numbers Culled and Died"), 2)
        self.assertEqual(self._row(report, "Total Numbers Culled and Died", 0), self._row(report, "Total Numbers Culled and Died", 1))
        self.assertEqual(self._row(report, "Deaths 1-28 Days"), [1, 2])
        self.assertFalse(next(row for row in report["rows"] if row["label"] == "Deaths 1-28 Days")["blank"])
        self.assertEqual(self._row(report, "Caesareans Carried Out During the Month"), [None, None])
        self.assertEqual(report["blank_labels"], ["Caesareans Carried Out During the Month"])

    def test_herd_milk_calvings_and_bought_in(self):
        report = self._report()
        self.assertEqual(self._row(report, "Cows in the Herd"), [10, 13])
        self.assertEqual(self._row(report, "Cows in Milk"), [9, 9])
        self.assertEqual(self._row(report, "Cows Calved"), [0, 5])
        self.assertEqual(self._row(report, "Heifers Calved"), [1, 1])
        self.assertEqual(self._row(report, "Cows In Milk Bought-In"), [0, 1])

    def test_sales_deaths_and_heifers(self):
        report = self._report()
        self.assertEqual(self._row(report, "Cows Sold as Commercial Sales for Milking"), [2, 4])
        self.assertEqual(self._row(report, "Total Numbers Culled and Died"), [9, 2])
        self.assertEqual(self._row(report, "Cows that Died on Farm"), [3, 0])
        self.assertEqual(self._row(report, "Cows Culled in First 30 Days in Milk"), [3, 0])
        self.assertEqual(self._row(report, "Total First Lactation Heifers Culled in Month"), [3, 0])
        self.assertEqual(self._row(report, "Culled for TB"), [1, 0])
        self.assertEqual(self._row(report, "Still Births"), [0, 2])

    def test_disease_matches_the_existing_rules(self):
        report = self._report()
        self.assertEqual(self._row(report, "Milk Fever Cases in the Month"), [1, 0])
        self.assertEqual(self._row(report, "LDAs Treated in the Month"), [0, 1])
        self.assertEqual(self._row(report, "Retained Placenta Cases in the Month"), [1, 0])
        self.assertEqual(self._row(report, "Cases of Clinical Mastitis in the Month"), [0, 2])
        self.assertEqual(self._row(report, "Cases of Mastitis in the Month Treated with Antibiotics"), [0, 2])
        self.assertEqual(self._row(report, "Cases of Clinical Mastitis in the 1st 30 DIM"), [0, 1])
        self.assertEqual(self._row(report, "Bovine Respiratory Disease Calf Treatments"), [1, 0])
        self.assertEqual(self._row(report, "Neonatal Diarrhoea Calf Treatments"), [1, 0])

    def test_a_cow_aged_1_to_28_days_is_not_a_calf_death(self):
        with get_session() as db:
            _add(
                db,
                cow_id="cow-young-date",
                event="DIED",
                event_date=dt.date(2026, 10, 20),
                lact=2,
                bdat=dt.date(2026, 10, 10),
            )
        report = self._report()
        self.assertEqual(self._row(report, "Deaths 1-28 Days"), [1, 2])

    def test_a_calf_born_nine_days_later_is_not_a_stillbirth(self):
        with get_session() as db:
            _add(
                db,
                cow_id="9782",
                etag="LU9782",
                event="FRESH",
                event_date=dt.date(2026, 11, 23),
                lact=7,
                fdat=dt.date(2026, 11, 23),
            )
            db.add(HerdBirth(cow_id="10963", bdat=dt.date(2026, 12, 2), dam_id="9782", dam_etag="LU9782", farm="COF"))
            db.add(HerdBirth(cow_id="10964", bdat=dt.date(2026, 12, 2), dam_id="9782", dam_etag="LU9782", farm="COF"))
        self.assertEqual(self._row(self._report(), "Still Births"), [0, 2])

    def test_a_moved_cows_calf_on_the_other_farm_is_not_a_stillbirth(self):
        with get_session() as db:
            _add(
                db,
                cow_id="30471",
                etag="UK30471",
                event="FRESH",
                event_date=dt.date(2026, 11, 2),
                lact=1,
                fdat=dt.date(2026, 11, 2),
            )
            _add(
                db,
                cow_id="30471",
                etag="UK30471",
                farm="ALH",
                event="FRESH",
                event_date=dt.date(2026, 10, 30),
                lact=1,
                fdat=dt.date(2026, 10, 30),
            )
            db.add(
                HerdBirth(
                    cow_id="calf471",
                    bdat=dt.date(2026, 10, 30),
                    dam_id="30471",
                    dam_etag="UK30471",
                    farm="ALH",
                )
            )
        self.assertEqual(self._row(self._report(), "Still Births"), [0, 2])

    def test_a_fresh_before_copy_uses_the_calf_on_the_farm_she_calved_at(self):
        with get_session() as db:
            row = CowEvent(
                farm="COF",
                cow_id="30561",
                etag="UK30561",
                event="FRESH",
                event_date=dt.date(2026, 11, 2),
                lact=1,
                fdat=dt.date(2026, 11, 2),
            )
            db.add(row)
            db.flush()
            db.add(
                StockAccrualEventAdjustment(
                    cow_event_id=row.id,
                    kind="fresh_before",
                    farm="COF",
                    other_farm="ALH",
                    etag="UK30561",
                    event_date=dt.date(2026, 11, 2),
                    accrual_date=dt.date(2026, 11, 3),
                )
            )
            db.add(
                HerdBirth(
                    cow_id="calf561",
                    bdat=dt.date(2026, 10, 30),
                    dam_id="30561",
                    dam_etag="UK30561",
                    farm="ALH",
                )
            )
        self.assertEqual(self._row(self._report(), "Still Births"), [0, 2])

    def test_a_fresh_before_copy_with_no_calf_still_counts(self):
        with get_session() as db:
            row = CowEvent(
                farm="COF",
                cow_id="30562",
                etag="UK30562",
                event="FRESH",
                event_date=dt.date(2026, 11, 2),
                lact=1,
                fdat=dt.date(2026, 11, 2),
            )
            db.add(row)
            db.flush()
            db.add(
                StockAccrualEventAdjustment(
                    cow_event_id=row.id,
                    kind="fresh_before",
                    farm="COF",
                    other_farm="ALH",
                    etag="UK30562",
                    event_date=dt.date(2026, 11, 2),
                    accrual_date=dt.date(2026, 11, 3),
                )
            )
        self.assertEqual(self._row(self._report(), "Still Births"), [1, 2])

    def test_an_ignored_fresh_copy_is_not_a_stillbirth(self):
        with get_session() as db:
            row = CowEvent(
                farm="COF",
                cow_id="30999",
                etag="UK30999",
                event="FRESH",
                event_date=dt.date(2026, 11, 8),
                lact=1,
                fdat=dt.date(2026, 11, 8),
            )
            db.add(row)
            db.flush()
            db.add(
                StockAccrualEventAdjustment(
                    cow_event_id=row.id,
                    kind="fresh_ignored",
                    farm="COF",
                    etag="UK30999",
                    event_date=dt.date(2026, 11, 8),
                )
            )
        self.assertEqual(self._row(self._report(), "Still Births"), [0, 2])

    def test_months_are_newest_first_across_a_longer_range(self):
        report = self._report(month_from=dt.date(2026, 9, 1), month_to=dt.date(2026, 11, 1))
        self.assertEqual([month["iso"] for month in report["months"]], ["2026-11", "2026-10", "2026-09"])
        self.assertLessEqual(report["slider"]["months"][0]["iso"], report["slider"]["months"][-1]["iso"])


class SainsburysPageTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()
            _add(db, cow_id="1", event="FRESH", event_date=dt.date(2026, 10, 2), lact=2, fdat=dt.date(2026, 10, 2))

    def test_birth_import_keeps_the_dam_columns(self):
        import io

        import pandas as pd

        from services.herd_birth_import import _clean_birth_dataframe, _dataframe_to_mappings
        from services.sainsburys_report import _still_births

        raw = (
            "id,etag,bdat,cbrd,gndr, did ,dreg,sid\n"
            "4401,UK4401,21/10/2026,1,F,928.0,UK928,BULL1\n"
            "4402,UK4402,22/10/2026,1,M,,UK929,BULL2\n"
            "4403,UK4403,23/10/2026,1,F,0,UK4400,0\n"
        )
        frame = pd.read_csv(io.StringIO(raw), encoding="windows-1252", dayfirst=True)
        frame["Farm"] = "COF"
        cleaned, _dropped = _clean_birth_dataframe(frame)
        rows = _dataframe_to_mappings(cleaned, dt.datetime(2026, 12, 7, tzinfo=dt.timezone.utc))
        by_calf = {row["cow_id"]: row for row in rows}
        self.assertEqual(by_calf["4401"]["dam_id"], "928")
        self.assertEqual(by_calf["4401"]["dam_etag"], "UK928")
        self.assertEqual(by_calf["4401"]["sire_id"], "BULL1")
        self.assertIsNone(by_calf["4402"]["dam_id"])
        self.assertEqual(by_calf["4402"]["dam_etag"], "UK929")
        self.assertEqual(by_calf["4402"]["sire_id"], "BULL2")
        self.assertIsNone(by_calf["4403"]["dam_id"])
        self.assertEqual(by_calf["4403"]["dam_etag"], "UK4400")
        self.assertIsNone(by_calf["4403"]["sire_id"])

        matched = _still_births(
            [("cow", dt.date(2026, 10, 23), "100", "UK4400")],
            [(dt.date(2026, 10, 23), by_calf["4403"]["dam_id"], by_calf["4403"]["dam_etag"])],
        )
        self.assertEqual(matched, {})
        unmatched = _still_births(
            [("cow", dt.date(2026, 10, 21), "100", "UK928")],
            [(dt.date(2026, 10, 21), by_calf["4401"]["dam_id"], by_calf["4401"]["dam_etag"])],
        )
        self.assertEqual(unmatched, {dt.date(2026, 10, 1): 1})

        older = pd.DataFrame(
            {
                "ID": ["1"],
                "ETAG": ["UK1"],
                "BDAT": ["01/10/2026"],
                "CBRD": [1],
                "GNDR": ["F"],
                "Farm": ["COF"],
            }
        )
        cleaned_old, _dropped_old = _clean_birth_dataframe(older)
        old_rows = _dataframe_to_mappings(cleaned_old, dt.datetime(2026, 12, 7, tzinfo=dt.timezone.utc))
        self.assertIsNone(old_rows[0]["dam_id"])
        self.assertIsNone(old_rows[0]["dam_etag"])
        self.assertIsNone(old_rows[0]["sire_id"])
        self.assertIsNone(old_rows[0]["birth_weight_kg"])
        self.assertIsNone(old_rows[0]["colbx"])

    def test_birth_import_keeps_birth_weight_between_gender_and_dam(self):
        import io

        import pandas as pd

        from services.herd_birth_import import _clean_birth_dataframe, _dataframe_to_mappings

        raw = (
            "id,etag,bdat,cbrd,gndr, brthw ,dreg,did,sid,unused\n"
            "1,UK1,01/10/2026,1,F,25,UKD1,101,S1,drop\n"
            "2,UK2,02/10/2026,1,F,46,UKD2,102,S2,drop\n"
            "3,UK3,03/10/2026,1,M,39,UKD3,103,S3,drop\n"
            "4,UK4,04/10/2026,1,F,42,UKD4,104,S4,drop\n"
            "5,UK5,05/10/2026,1,F,32,UKD5,105.0,S5,drop\n"
            "6,UK6,06/10/2026,1,F,,UKD6,106,S6,drop\n"
        )
        frame = pd.read_csv(io.StringIO(raw), encoding="windows-1252", dayfirst=True)
        frame["Farm"] = "COF"
        cleaned, dropped = _clean_birth_dataframe(frame)
        self.assertEqual(dropped, 0)
        self.assertNotIn("unused", cleaned.columns)
        self.assertEqual(
            list(cleaned.columns),
            ["ID", "ETAG", "BDAT", "CBRD", "GNDR", "BRTHW", "DREG", "DID", "SID", "Farm", "Fiscal Year", "Category"],
        )
        rows = _dataframe_to_mappings(cleaned, dt.datetime(2026, 12, 9, tzinfo=dt.timezone.utc))
        by_calf = {row["cow_id"]: row for row in rows}
        self.assertEqual(
            [by_calf[str(calf)]["birth_weight_kg"] for calf in range(1, 6)],
            [25, 46, 39, 42, 32],
        )
        self.assertIsNone(by_calf["6"]["birth_weight_kg"])
        self.assertEqual(by_calf["5"]["dam_id"], "105")
        self.assertEqual(by_calf["1"]["dam_etag"], "UKD1")
        self.assertEqual(by_calf["1"]["sire_id"], "S1")
        self.assertEqual(by_calf["1"]["farm"], "COF")

    def test_cof_birth_file_skips_a_blank_row_and_sets_farm(self):
        import io

        import pandas as pd

        from services.herd_birth_import import _clean_birth_dataframe, _dataframe_to_mappings
        from services.herd_import_utils import bulk_insert_dataframe

        when = dt.datetime(2026, 12, 9, tzinfo=dt.timezone.utc)

        def load(header, data_rows, farm):
            width = len(header)
            lines = [",".join(header)]
            for row in data_rows:
                self.assertEqual(len(row), width)
                lines.append(",".join(row))
            frame = pd.read_csv(
                io.StringIO("\n".join(lines) + "\n"),
                encoding="windows-1252",
                dayfirst=True,
            )
            frame["Farm"] = farm
            cleaned, dropped = _clean_birth_dataframe(frame)
            self.assertEqual(dropped, 0)
            # A later upload batch keeps this index. BRTHW is missing on COF.
            cleaned.index = range(2000, 2000 + len(cleaned))
            rows = _dataframe_to_mappings(cleaned, when)
            return cleaned, rows

        brthw_header = [
            "ID", "ETAG", "BDAT", "FDAT", "LACT", "CBRD", "GNDR", "BRTHW",
            "DREG", "DID", "SID", "EDAT", "BNAME", "Event", "AGE", "Date", "Remark", "Proto",
        ]
        blank = [""] * len(brthw_header)
        heavy = [
            "7", "UK7", "07/10/2026", "", "", "121", "M", "39",
            "UKD7", "107", "S7", "", "", "", "", "", "", "",
        ]
        light = [
            "8", "UK8", "08/10/2026", "", "", "1", "F", "",
            "UKD8", "108", "S8", "", "", "", "", "", "", "",
        ]
        cleaned, rows = load(brthw_header, [heavy, blank, light], "COF")
        self.assertEqual(len(cleaned), 2)
        self.assertEqual([row["cow_id"] for row in rows], ["7", "8"])
        self.assertEqual([row["farm"] for row in rows], ["COF", "COF"])
        self.assertEqual(rows[0]["birth_weight_kg"], 39)
        self.assertIsNone(rows[1]["birth_weight_kg"])
        self.assertEqual(rows[0]["gndr"], "M")
        self.assertEqual(rows[0]["dam_etag"], "UKD7")
        self.assertEqual(rows[0]["dam_id"], "107")
        self.assertEqual(rows[0]["sire_id"], "S7")
        self.assertEqual(rows[1]["etag"], "UK8")

        _, alh_rows = load(brthw_header, [heavy, blank, light], "ALH")
        self.assertEqual([row["cow_id"] for row in alh_rows], ["7", "8"])
        self.assertEqual([row["farm"] for row in alh_rows], ["ALH", "ALH"])
        self.assertEqual(alh_rows[0]["birth_weight_kg"], 39)
        self.assertEqual(alh_rows[0]["dam_etag"], "UKD7")

        plain_header = [column for column in brthw_header if column != "BRTHW"]
        plain_blank = [""] * len(plain_header)
        plain_heavy = [cell for cell, name in zip(heavy, brthw_header) if name != "BRTHW"]
        plain_light = [cell for cell, name in zip(light, brthw_header) if name != "BRTHW"]
        plain_cleaned, plain_rows = load(plain_header, [plain_heavy, plain_blank, plain_light], "COF")
        self.assertEqual([row["cow_id"] for row in plain_rows], ["7", "8"])
        self.assertEqual([row["farm"] for row in plain_rows], ["COF", "COF"])
        self.assertIsNone(plain_rows[0]["birth_weight_kg"])
        self.assertIsNone(plain_rows[1]["birth_weight_kg"])
        self.assertEqual(plain_rows[0]["dam_etag"], "UKD7")
        self.assertEqual(plain_rows[1]["etag"], "UK8")

        with get_session() as db:
            db.query(HerdBirth).delete()
            bulk_insert_dataframe(db, HerdBirth, cleaned, _dataframe_to_mappings, when)
        with get_session() as db:
            stored = [
                (row.cow_id, row.farm, row.birth_weight_kg, row.dam_etag)
                for row in db.query(HerdBirth).order_by(HerdBirth.cow_id)
            ]
            db.query(HerdBirth).delete()
            bulk_insert_dataframe(db, HerdBirth, plain_cleaned, _dataframe_to_mappings, when)
        with get_session() as db:
            plain_stored = [
                (row.cow_id, row.farm, row.birth_weight_kg, row.dam_etag)
                for row in db.query(HerdBirth).order_by(HerdBirth.cow_id)
            ]
            db.query(HerdBirth).delete()
        self.assertEqual(stored, [("7", "COF", 39.0, "UKD7"), ("8", "COF", None, "UKD8")])
        self.assertEqual(plain_stored, [("7", "COF", None, "UKD7"), ("8", "COF", None, "UKD8")])

    def test_stillbirth_matches_inside_14_days_and_on_a_named_farm(self):
        from services.sainsburys_report import _still_births

        fresh = dt.date(2026, 11, 23)
        november = {dt.date(2026, 11, 1): 1}
        self.assertEqual(
            _still_births(
                [("cow", fresh, "9782", "LU9782")],
                [(fresh + dt.timedelta(days=9), "9782", "LU9782", "COF")],
            ),
            {},
        )
        self.assertEqual(
            _still_births(
                [("cow", fresh, "9782", "LU9782")],
                [(fresh + dt.timedelta(days=14), "9782", "LU9782", "COF")],
            ),
            {},
        )
        self.assertEqual(
            _still_births(
                [("cow", fresh, "9782", "LU9782")],
                [(fresh + dt.timedelta(days=15), "9782", "LU9782", "COF")],
            ),
            november,
        )
        self.assertEqual(
            _still_births(
                [("cow", fresh, "30471", "UK30471", {"ALH"})],
                [(fresh - dt.timedelta(days=3), "30471", "UK30471", "ALH")],
            ),
            {},
        )
        self.assertEqual(
            _still_births(
                [("cow", fresh, "30471", "UK30471")],
                [(fresh - dt.timedelta(days=3), "30471", "UK30471", "ALH")],
            ),
            november,
        )
        self.assertEqual(
            _still_births(
                [("cow", fresh, "100", "UK928", {"ALH"})],
                [(fresh, "928", "UK928", "ALH")],
            ),
            november,
        )
        self.assertEqual(
            _still_births(
                [("cow", fresh, "100", "UK4400", {"ALH"})],
                [(fresh, None, "UK4400", "ALH")],
            ),
            {},
        )
        self.assertEqual(
            _still_births(
                [("cow", fresh, "30471", "UK30471", {"ALH"})],
                [(fresh, "30471", "UK30471", "BNK")],
            ),
            november,
        )

    def test_page_renders_the_cof_table(self):
        from app import app
        from services.database import User

        with get_session() as db:
            db.query(User).filter_by(email="sainsburys@example.com").delete()
        create_user(email="sainsburys@example.com", password="password1", is_admin=True)
        client = app.test_client()
        with client.session_transaction() as sess:
            with get_session() as db:
                from services.database import User

                user = db.query(User).filter_by(email="sainsburys@example.com").one()
                sess["user_id"] = user.id
        response = client.get("/office/sainsburys/cof")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("Sainsbury's", page)
        self.assertIn("COF", page)
        self.assertIn("Müller", page)
        self.assertIn("Not filled in yet: Caesareans Carried Out During the Month.", page)
        self.assertNotIn("Deaths 1-28 Days;", page)
        self.assertLess(page.index("<th>Nov 2026</th>"), page.index("<th>Oct 2026</th>"))
        self.assertIn("nth-child(even)", page)
        self.assertNotIn("min-width: 100%", page)
        self.assertEqual(page.count('class="is-blank"'), 2)
        self.assertNotIn("Dec 2026", page)
        narrowed = client.get("/office/sainsburys/cof?from=2026-10&to=2026-10")
        narrowed_page = narrowed.get_data(as_text=True)
        self.assertIn("<th>Oct 2026</th>", narrowed_page)
        self.assertNotIn("<th>Nov 2026</th>", narrowed_page)

    def test_menu_has_a_sainsburys_submenu(self):
        office = next(item for item in NAV_ITEMS if item["id"] == "office")
        group = next(child for child in office["children"] if child["label"] == "Sainsbury's")
        self.assertEqual(group["children"][0]["label"], "COF")
        self.assertEqual(group["children"][0]["endpoint"], "office_sainsburys_cof")


if __name__ == "__main__":
    unittest.main()
