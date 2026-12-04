"""MAST remarks split into Uddermint and antibiotic cases."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="mastitis-remarks-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.database import CowEvent, get_session, init_db  # noqa: E402
from services.events_common import (  # noqa: E402
    DISEASE_EVENT_LABELS,
    DISEASE_FILTER_OPTIONS,
    build_events_page_report,
    is_uddermint_mastitis_remark,
)
from services.events_pages import events_template_extras  # noqa: E402


class RemarkClassificationTests(unittest.TestCase):
    def test_uddermint_markers_match_any_case(self):
        uddermint = (
            "UDDKETL",
            "UDDERM",
            "UDMINTFL",
            "UDMINT",
            "UDMIN",
            "KETUDM",
            "umint",
            "Umint",
            "  udd  ",
            "preKETUDMpost",
        )
        for remark in uddermint:
            self.assertTrue(is_uddermint_mastitis_remark(remark), remark)

    def test_other_remarks_are_not_uddermint(self):
        abx = ("SYNULOX", "TDNORKE", "GAMKET", "LOXICOM", "loxicom", "", "   ", None)
        for remark in abx:
            self.assertFalse(is_uddermint_mastitis_remark(remark), remark)

    def test_disease_filter_lists_uddermint_between_the_mastitis_totals(self):
        options = list(DISEASE_FILTER_OPTIONS)
        mast_at = options.index("MAST")
        self.assertEqual(options[mast_at : mast_at + 3], ["MAST", "MAST_UDD", "MAST_ABX"])
        self.assertEqual(DISEASE_EVENT_LABELS["MAST"], "Mastitis (all)")
        self.assertEqual(DISEASE_EVENT_LABELS["MAST_UDD"], "Mastitis - Uddermint")
        self.assertEqual(DISEASE_EVENT_LABELS["MAST_ABX"], "Mastitis - Abx")
        labels = [
            option["label"]
            for option in events_template_extras("disease", is_admin=False)["disease_options"]
        ]
        self.assertEqual(
            labels[labels.index("Mastitis (all)") : labels.index("Mastitis (all)") + 3],
            ["Mastitis (all)", "Mastitis - Uddermint", "Mastitis - Abx"],
        )


class MastitisReportTests(unittest.TestCase):
    def setUp(self):
        init_db()
        with get_session() as db:
            db.query(CowEvent).delete()
            remarks = (
                (dt.date(2026, 4, 1), "UDDKETL"),
                (dt.date(2026, 4, 10), "UDMINTFL"),
                (dt.date(2026, 4, 20), "UDMIN"),
                (dt.date(2026, 5, 1), "KETUDM"),
                (dt.date(2026, 5, 10), "SYNULOX"),
                (dt.date(2026, 5, 20), "LOXICOM"),
                (dt.date(2026, 6, 1), "GAMKET"),
            )
            for index, (event_date, remark) in enumerate(remarks, start=1):
                db.add(
                    CowEvent(
                        cow_id=str(index),
                        event="MAST",
                        event_date=event_date,
                        remark=remark,
                        farm="ALH",
                        lact=2,
                        month_label=event_date.strftime("%b-%y"),
                        fdat=event_date - dt.timedelta(days=30),
                    )
                )
            db.add(
                CowEvent(
                    cow_id="99",
                    event="ILL",
                    event_date=dt.date(2026, 4, 2),
                    remark="UDDERM",
                    farm="ALH",
                    lact=2,
                    month_label="Apr-26",
                )
            )

    def _report(self, disease: str | None):
        with get_session() as db:
            return build_events_page_report(
                db,
                page_slug="disease",
                farms=["ALH"],
                disease=disease,
            )

    def _total(self, report) -> int:
        return int(report["grand_total"]["total"])

    def test_mastitis_all_is_uddermint_plus_abx(self):
        all_cases = self._report("MAST")
        uddermint = self._report("MAST_UDD")
        abx = self._report("MAST_ABX")
        self.assertEqual(self._total(uddermint), 4)
        self.assertEqual(self._total(abx), 3)
        self.assertEqual(self._total(all_cases), 7)
        self.assertTrue(all_cases["mastitis_split"])
        self.assertNotIn("mastitis_split", uddermint)
        self.assertNotIn("mastitis_split", abx)

        april = next(row for row in all_cases["rows"] if row["event_month"] == "Apr-26")
        may = next(row for row in all_cases["rows"] if row["event_month"] == "May-26")
        june = next(row for row in all_cases["rows"] if row["event_month"] == "Jun-26")
        self.assertEqual(april["uddermint"]["ALH"], 3)
        self.assertEqual(april["abx"]["ALH"], 0)
        self.assertEqual(april["ALH"], 3)
        self.assertEqual(may["uddermint"]["ALH"], 1)
        self.assertEqual(may["abx"]["ALH"], 2)
        self.assertEqual(june["uddermint"]["ALH"], 0)
        self.assertEqual(june["abx"]["ALH"], 1)
        self.assertEqual(all_cases["grand_total"]["uddermint"]["ALH"], 4)
        self.assertEqual(all_cases["grand_total"]["abx"]["ALH"], 3)
        for row in all_cases["rows"]:
            self.assertEqual(
                row["ALH"],
                row["uddermint"]["ALH"] + row["abx"]["ALH"],
            )


if __name__ == "__main__":
    unittest.main()
