"""Tesco monthly return for BNK, SFR, and PRK."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="tesco-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.auth import create_user  # noqa: E402
from services.database import CowEvent, HerdBirth, HerdInventory, get_session, init_db  # noqa: E402
from services.navigation import NAV_ITEMS  # noqa: E402
from services.tesco_report import build_tesco_report  # noqa: E402

TODAY = dt.date(2026, 12, 7)


def _add(db, **kwargs):
    kwargs.setdefault("farm", "BNK")
    db.add(CowEvent(**kwargs))


def _heifer(db, cow_id, etag, born, **kwargs):
    db.add(
        HerdInventory(
            farm=kwargs.pop("farm", "BNK"),
            cow_id=cow_id,
            etag=etag,
            bdat=born,
            lact=0,
            gender="Female",
            sbrd="HF",
            category="Youngstock",
            **kwargs,
        )
    )


class TescoReportTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            db.query(HerdInventory).delete()

            _add(db, cow_id="d1", event="DRY", event_date=dt.date(2026, 10, 2), lact=2, remark="")
            _add(db, cow_id="d2", event="DRY", event_date=dt.date(2026, 10, 3), lact=3, remark="ORBESEAL")
            _add(db, cow_id="d3", event="DRY", event_date=dt.date(2026, 11, 2), lact=4, remark="orb extra")
            _add(db, cow_id="d4", event="DRY", event_date=dt.date(2026, 11, 3), lact=1, remark="CEFT")
            _add(db, cow_id="d5", event="DRY", event_date=dt.date(2026, 10, 4), lact=0, remark="")
            _add(db, cow_id="d6", farm="ALH", event="DRY", event_date=dt.date(2026, 10, 5), lact=2, remark="")
            _add(db, cow_id="d7", farm="SFR", event="DRY", event_date=dt.date(2026, 10, 6), lact=2, remark="")

            _add(db, cow_id="m1", event="MAST", event_date=dt.date(2026, 10, 5), lact=2, remark="SYNULOX")
            _add(db, cow_id="m1", event="MAST", event_date=dt.date(2026, 10, 8), lact=2, remark="SYNULOX")
            _add(db, cow_id="m1", event="MAST", event_date=dt.date(2026, 10, 6), lact=2, remark="UDDKETL")
            _add(db, cow_id="m2", event="MAST", event_date=dt.date(2026, 10, 20), lact=2, remark="SYNULOX")
            _add(db, cow_id="m3", event="MAST", event_date=dt.date(2026, 11, 1), lact=2, remark="UDD")
            _add(db, cow_id="m4", farm="ALH", event="MAST", event_date=dt.date(2026, 10, 7), lact=2, remark="SYNULOX")

            _add(db, cow_id="c100", event="SOLD", event_date=dt.date(2026, 10, 11), lact=3, remark="CULL", dim=100, fdat=dt.date(2026, 7, 3))
            _add(db, cow_id="c101", event="SOLD", event_date=dt.date(2026, 10, 12), lact=3, remark="CULL", dim=101, fdat=dt.date(2026, 7, 3))
            _add(db, cow_id="cdairy", event="SOLD", event_date=dt.date(2026, 10, 13), lact=2, remark="DAIRY", dim=20, fdat=dt.date(2026, 9, 23))
            _add(db, cow_id="cmove", event="SOLD", event_date=dt.date(2026, 11, 6), lact=2, remark="SFR", dim=15, fdat=dt.date(2026, 10, 22))
            _add(db, cow_id="ctb", event="SOLD", event_date=dt.date(2026, 11, 7), lact=5, remark="TB", dim=40, fdat=dt.date(2026, 9, 28))
            _add(db, cow_id="c0", event="SOLD", event_date=dt.date(2026, 10, 14), lact=0, remark="CULL", dim=10, cbrd=1, gndr="F", bdat=dt.date(2024, 1, 1))
            _add(db, cow_id="ytb", event="SOLD", event_date=dt.date(2026, 10, 16), lact=0, remark="TB", cbrd=1, gndr="F", bdat=dt.date(2025, 1, 1))
            _add(db, cow_id="ycar", event="SOLD", event_date=dt.date(2026, 9, 20), lact=0, remark="CAR11", cbrd=1, gndr="F", bdat=dt.date(2025, 2, 1))

            _add(db, cow_id="died", event="DIED", event_date=dt.date(2026, 10, 10), lact=2, bdat=dt.date(2022, 1, 1))
            _add(db, cow_id="ofs-sale", event="SOLD", event_date=dt.date(2026, 11, 3), lact=4, remark="OFS", bdat=dt.date(2020, 1, 1))
            _add(db, cow_id="ofs-died", event="DIED", event_date=dt.date(2026, 11, 4), lact=3, remark="OFS", bdat=dt.date(2021, 1, 1))
            _add(db, cow_id="calf-die", event="DIED", event_date=dt.date(2026, 10, 8), lact=0, cbrd=1, gndr="F", bdat=dt.date(2026, 8, 1))
            _add(db, cow_id="beef-die", event="DIED", event_date=dt.date(2026, 10, 9), lact=0, cbrd=121, gndr="M", bdat=dt.date(2026, 8, 1))
            _add(db, cow_id="alh-die", farm="ALH", event="DIED", event_date=dt.date(2026, 10, 9), lact=0, cbrd=1, gndr="F", bdat=dt.date(2026, 8, 1))

            _add(db, cow_id="e19", event="SOLD", event_date=dt.date(2026, 10, 20), lact=0, remark="OFS", cbrd=121, gndr="M", bdat=dt.date(2026, 10, 1))
            _add(db, cow_id="e41", event="SOLD", event_date=dt.date(2026, 10, 13), lact=0, remark="OFS", cbrd=121, gndr="M", bdat=dt.date(2026, 9, 2))
            _add(db, cow_id="e42", event="SOLD", event_date=dt.date(2026, 10, 13), lact=0, remark="OFS", cbrd=121, gndr="M", bdat=dt.date(2026, 9, 1))
            _add(db, cow_id="e11", event="SOLD", event_date=dt.date(2026, 11, 20), lact=0, remark="OFS", cbrd=121, gndr="M", bdat=dt.date(2026, 11, 1))
            _add(db, cow_id="ecull", event="SOLD", event_date=dt.date(2026, 10, 18), lact=0, remark="CULL", cbrd=121, gndr="M", bdat=dt.date(2026, 10, 1))

            _add(db, cow_id="500", etag="UK500", event="FRESH", event_date=dt.date(2026, 10, 10), lact=2, fdat=dt.date(2026, 10, 10), bdat=dt.date(2020, 1, 1))
            _add(db, cow_id="501", etag="UK501", event="FRESH", event_date=dt.date(2026, 10, 12), lact=2, fdat=dt.date(2026, 10, 12), bdat=dt.date(2020, 1, 1))
            _add(db, cow_id="502", etag="UK502", event="FRESH", event_date=dt.date(2026, 11, 2), lact=2, fdat=dt.date(2026, 11, 2), bdat=dt.date(2020, 1, 1))
            _add(db, cow_id="502", etag="UK502", farm="SFR", event="BRED", event_date=dt.date(2026, 11, 3), lact=2, bdat=dt.date(2020, 1, 1))
            _add(db, cow_id="503", etag="UK503", event="FRESH", event_date=dt.date(2026, 11, 5), lact=2, fdat=dt.date(2026, 11, 5), bdat=dt.date(2020, 1, 1))
            _add(db, cow_id="504", etag="UK504", event="FRESH", event_date=dt.date(2026, 10, 15), lact=2, fdat=dt.date(2026, 10, 15), bdat=dt.date(2020, 1, 1))
            _add(
                db,
                cow_id="calved",
                etag="UKCALVED",
                event="FRESH",
                event_date=dt.date(2026, 10, 20),
                lact=1,
                fdat=dt.date(2026, 10, 20),
                bdat=dt.date(2026, 8, 1),
                cbrd=1,
                gndr="F",
            )
            db.add(HerdBirth(cow_id="c501", bdat=dt.date(2026, 10, 12), dam_id="501", farm="BNK"))
            db.add(HerdBirth(cow_id="c502", bdat=dt.date(2026, 11, 1), dam_id="502", farm="SFR"))
            db.add(HerdBirth(cow_id="c503", bdat=dt.date(2026, 11, 5), dam_id="503", farm="ALH"))
            db.add(HerdBirth(cow_id="c504", bdat=dt.date(2026, 10, 15), dam_id="", dam_etag="UK504", farm="BNK"))
            db.add(HerdBirth(cow_id="ccalved", bdat=dt.date(2026, 10, 20), dam_id="calved", farm="BNK"))

            _add(
                db,
                cow_id="soldh",
                etag="UKSOLDH",
                event="SOLD",
                event_date=dt.date(2026, 11, 5),
                lact=0,
                cbrd=1,
                gndr="F",
                bdat=dt.date(2026, 9, 15),
                remark="CULL",
            )
            _heifer(db, "Y1", "UKY1", dt.date(2026, 9, 1))
            _heifer(db, "OLD", "UKOLD", dt.date(2026, 1, 1))
            _heifer(db, "TURN", "UKTURN", dt.date(2026, 5, 15))
            _heifer(db, "ALH1", "UKALH1", dt.date(2026, 9, 1), farm="ALH", pen="89")
            db.add(
                HerdInventory(
                    farm="BNK",
                    cow_id="BEEF1",
                    etag="UKBEEF",
                    bdat=dt.date(2026, 9, 1),
                    lact=0,
                    gender="Male",
                    sbrd="AAX",
                    category="Beef",
                )
            )

    def _report(self, farm="BNK", **kwargs):
        with get_session() as db:
            return build_tesco_report(db, farm, today=TODAY, **kwargs)

    def _row(self, report, label):
        return next(row["figures"] for row in report["rows"] if row["label"] == label)

    def test_defaults_to_the_last_two_full_months_newest_first(self):
        report = self._report()
        self.assertEqual([month["iso"] for month in report["months"]], ["2026-11", "2026-10"])
        self.assertEqual(report["slider"]["from"], "2026-10")
        self.assertEqual(report["slider"]["to"], "2026-11")
        self.assertNotIn("2026-12", [month["iso"] for month in report["slider"]["months"]])

    def test_blank_rows_stay_empty(self):
        report = self._report()
        labels = [row["label"] for row in report["rows"]]
        self.assertEqual(
            labels,
            [
                "Cows - Dry Cow Therapy",
                "Total - Mastitis Tube Courses",
                "Cows - Injections",
                "Antibiotics to Dairy Replacement Greater than 6 Months",
                "Antibiotics to Dairy Replacement Less than 6 Months - Scour",
                "Antibiotics to Dairy Replacement Less than 6 Months - Pneumonia",
                "Antibiotics to Dairy Replacement Less than 6 Months - Other",
                "Number of Cows Culled in First 100 Days",
                "Number of Cows Died or Culled On Farm",
                "Number of Calves Stillborn",
                "Number of Dairy Replacements Dying before Calving",
                "Number of Cow Culls Due to TB",
                "Total Number of Dairy Replacements Less than 6 Months",
                "Total Number of Dairy Replacements Greater than 6 Months",
                "Number of Youngstock Culls Due to TB",
                "Total Number Of Viable Calves 1-42 days Euthanised",
                "Estimated Number of Angus Calves Sold",
            ],
        )
        for label in report["pending_labels"]:
            self.assertEqual(self._row(report, label), [None, None])
        self.assertNotIn("Estimated Number of Angus Calves Sold", report["pending_labels"])
        self.assertFalse(report["ambiguous_note"])
        self.assertNotIn("Otherr", " ".join(labels))

    def test_dry_therapy_and_mastitis_tubes(self):
        report = self._report()
        self.assertEqual(self._row(report, "Cows - Dry Cow Therapy"), [1, 1])
        self.assertEqual(self._row(report, "Total - Mastitis Tube Courses"), [0, 2])

    def test_culls_deaths_tb_and_ofs(self):
        report = self._report()
        self.assertEqual(self._row(report, "Number of Cows Culled in First 100 Days"), [1, 1])
        self.assertEqual(self._row(report, "Number of Cows Died or Culled On Farm"), [2, 1])
        self.assertEqual(self._row(report, "Number of Cow Culls Due to TB"), [1, 0])
        self.assertEqual(self._row(report, "Number of Youngstock Culls Due to TB"), [0, 1])
        self.assertEqual(self._row(report, "Total Number Of Viable Calves 1-42 days Euthanised"), [1, 2])
        self.assertEqual(self._row(report, "Number of Dairy Replacements Dying before Calving"), [0, 1])

    def test_stillbirths_follow_the_sainsburys_rule_without_rolling_bnk_into_alh(self):
        report = self._report()
        self.assertEqual(self._row(report, "Number of Calves Stillborn"), [1, 1])

    def test_dairy_replacements_are_a_month_end_snapshot_for_bnk_only(self):
        report = self._report()
        self.assertEqual(self._row(report, "Total Number of Dairy Replacements Less than 6 Months"), [1, 3])
        self.assertEqual(self._row(report, "Total Number of Dairy Replacements Greater than 6 Months"), [2, 1])

    def test_angus_calves_sold_are_cbrd_121_under_60_days(self):
        report = self._report()
        self.assertEqual(self._row(report, "Estimated Number of Angus Calves Sold"), [1, 4])
        with get_session() as db:
            _add(
                db,
                cow_id="aa",
                event="SOLD",
                event_date=dt.date(2026, 10, 22),
                lact=0,
                cbrd=21,
                gndr="M",
                bdat=dt.date(2026, 10, 10),
                remark="CULL",
            )
            _add(
                db,
                cow_id="day60",
                event="SOLD",
                event_date=dt.date(2026, 11, 10),
                lact=0,
                cbrd=121,
                gndr="M",
                bdat=dt.date(2026, 9, 11),
                remark="CULL",
            )
            _add(
                db,
                cow_id="day59",
                event="SOLD",
                event_date=dt.date(2026, 11, 10),
                lact=0,
                cbrd=121,
                gndr="F",
                bdat=dt.date(2026, 9, 12),
                remark="CULL",
            )
            _add(
                db,
                cow_id="nosire",
                event="SOLD",
                event_date=dt.date(2026, 11, 12),
                lact=0,
                cbrd=121,
                bdat=dt.date(2026, 11, 1),
                remark="CULL",
            )
            _add(
                db,
                cow_id="alh-aax",
                farm="ALH",
                event="SOLD",
                event_date=dt.date(2026, 11, 12),
                lact=0,
                cbrd=121,
                gndr="M",
                bdat=dt.date(2026, 11, 1),
                remark="CULL",
            )
            _add(
                db,
                cow_id="died-aax",
                event="DIED",
                event_date=dt.date(2026, 11, 14),
                lact=0,
                cbrd=121,
                gndr="M",
                bdat=dt.date(2026, 11, 1),
            )
        report = self._report()
        self.assertEqual(self._row(report, "Estimated Number of Angus Calves Sold"), [3, 4])
        self.assertEqual(self._row(self._report("SFR"), "Estimated Number of Angus Calves Sold"), [0, 0])

    def test_sfr_uses_its_own_herd(self):
        report = self._report("SFR")
        self.assertEqual(self._row(report, "Cows - Dry Cow Therapy"), [0, 1])
        self.assertEqual(self._row(report, "Number of Calves Stillborn"), [0, 0])
        self.assertIn("Park Hall", report["lead"])
        self.assertNotIn("kept separate from ALH", report["lead"])

    def test_prk_does_not_include_bnk(self):
        report = self._report("PRK")
        self.assertEqual(self._row(report, "Cows - Dry Cow Therapy"), [0, 0])
        self.assertIn("The Parkes", report["lead"])


class TescoPageTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()
            db.query(HerdBirth).delete()
            db.query(HerdInventory).delete()
            _add(db, cow_id="1", event="FRESH", event_date=dt.date(2026, 10, 2), lact=2, fdat=dt.date(2026, 10, 2))

    def test_pages_render_each_farm(self):
        from app import app
        from services.database import User

        with get_session() as db:
            db.query(User).filter_by(email="tesco@example.com").delete()
        create_user(email="tesco@example.com", password="password1", is_admin=True)
        client = app.test_client()
        with client.session_transaction() as sess:
            with get_session() as db:
                from services.database import User

                user = db.query(User).filter_by(email="tesco@example.com").one()
                sess["user_id"] = user.id

        response = client.get("/office/tesco/bnk")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("Tesco", page)
        self.assertIn(">BNK<", page)
        self.assertIn("kept separate from ALH", page)
        self.assertIn("Not filled in yet: Cows - Injections;", page)
        self.assertIn("Antibiotics to Dairy Replacement Less than 6 Months - Other", page)
        self.assertIn("Estimated Number of Angus Calves Sold", page)
        self.assertNotIn("Angus is not a single breed code", page)
        self.assertNotIn("Deaths 1-28 Days", page)
        self.assertLess(page.index("<th>Nov 2026</th>"), page.index("<th>Oct 2026</th>"))
        self.assertIn("nth-child(even)", page)
        self.assertNotIn("min-width: 100%", page)
        self.assertEqual(page.count('class="is-blank"'), 10)
        self.assertNotIn("Dec 2026", page)
        self.assertIn('href="/office/tesco/sfr?from=2026-10&amp;to=2026-11"', page)
        self.assertIn('href="/office/tesco/prk?from=2026-10&amp;to=2026-11"', page)

        sfr = client.get("/office/tesco/sfr").get_data(as_text=True)
        self.assertIn(">SFR<", sfr)
        self.assertIn("Park Hall", sfr)
        self.assertIn("own herd", sfr)
        prk = client.get("/office/tesco/prk").get_data(as_text=True)
        self.assertIn(">PRK<", prk)
        self.assertIn("The Parkes", prk)
        self.assertIn("own herd", prk)

        narrowed = client.get("/office/tesco/bnk?from=2026-10&to=2026-10")
        narrowed_page = narrowed.get_data(as_text=True)
        self.assertIn("<th>Oct 2026</th>", narrowed_page)
        self.assertNotIn("<th>Nov 2026</th>", narrowed_page)

    def test_menu_has_a_tesco_submenu(self):
        office = next(item for item in NAV_ITEMS if item["id"] == "office")
        group = next(child for child in office["children"] if child["label"] == "Tesco")
        self.assertEqual([child["label"] for child in group["children"]], ["BNK", "SFR", "PRK"])
        self.assertEqual(
            [child["endpoint"] for child in group["children"]],
            ["office_tesco_bnk", "office_tesco_sfr", "office_tesco_prk"],
        )


if __name__ == "__main__":
    unittest.main()
