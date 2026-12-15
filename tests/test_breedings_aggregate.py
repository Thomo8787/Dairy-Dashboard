"""Breedings counts come from SQL, with the same semen and stock rules as before."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_fd, _DB_PATH = tempfile.mkstemp(prefix="breedings-agg-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

import services.database as database  # noqa: E402

if database._engine is not None:
    database._engine.dispose()
database._engine = None
database._SessionLocal = None

from sqlalchemy import delete, event  # noqa: E402

from services.breeding_sires import classify_semen_type  # noqa: E402
from services.database import BreedingSireClassification, CowEvent, get_engine, get_session, init_db  # noqa: E402
from services.events_common import build_events_page_report  # noqa: E402


JUNE = dt.date(2025, 6, 15)
MARCH = dt.date(2025, 3, 10)
BOTH_PARITY = ["primiparous", "multiparous"]


def _fiscal_year(day: dt.date) -> int:
    return day.year + 1 if day.month >= 4 else day.year


class BreedingsAggregateTests(unittest.TestCase):
    def setUp(self) -> None:
        init_db()
        with get_session() as session:
            session.execute(delete(CowEvent))
            session.execute(delete(BreedingSireClassification))
            session.add(BreedingSireClassification(sire_code="DAIRYCODE", semen_type="dairy"))
            session.add(BreedingSireClassification(sire_code="BEEFCODE", semen_type="beef"))
            # Stored against the suffixed remark. The .b suffix still wins.
            session.add(BreedingSireClassification(sire_code="SIRE.b", semen_type="dairy"))

            counted = [
                ("ALH", "SIRE.b", 0, JUNE),
                ("ALH", "SIRE.S", 2, JUNE),
                ("ALH", "  DAIRYCODE  ", 3, JUNE),
                ("ALH", "BEEFCODE", 0, JUNE),
                ("ALH", "NOCODE", 1, JUNE),
                ("ALH", "", 1, JUNE),
                ("ALH", None, 4, JUNE),
                ("ALH", "   ", 1, JUNE),
                ("ALH", "lower.B", 5, JUNE),
            ]
            skipped = [
                ("ALH", "SIRE.b", None, JUNE),
                ("ALH", "SKIP.s", 1, JUNE, ""),
                ("SFR", "SIRE.s", 0, JUNE),
                ("ALH", "OLD.s", 1, MARCH),
            ]
            for farm, remark, lact, day in counted:
                self._add(session, farm, remark, lact, day)
            for farm, remark, lact, day, *rest in skipped:
                month = rest[0] if rest else None
                self._add(session, farm, remark, lact, day, month_label=month)

        self.overrides = {"DAIRYCODE": "dairy", "BEEFCODE": "beef", "SIRE.b": "dairy"}
        self.counted = counted

    def _add(self, session, farm, remark, lact, day, month_label=None) -> None:
        if month_label is None:
            month_label = day.strftime("%b-%y")
        session.add(
            CowEvent(
                cow_id=f"{farm}-{remark}-{lact}",
                event="BRED",
                event_date=day,
                lact=lact,
                farm=farm,
                remark=remark,
                month_label=month_label,
                fiscal_year=_fiscal_year(day),
            )
        )

    def _expected(self, semen_filter: set[str] | None = None) -> dict[str, int]:
        totals = {
            "beef_cows": 0,
            "beef_youngstock": 0,
            "dairy_cows": 0,
            "dairy_youngstock": 0,
            "unknown": 0,
        }
        for _farm, remark, lact, _day in self.counted:
            semen = classify_semen_type(remark, self.overrides)
            if semen_filter is not None and semen not in semen_filter:
                continue
            if lact == 0:
                key = f"{semen}_youngstock" if semen in ("beef", "dairy") else "unknown"
            else:
                key = f"{semen}_cows" if semen in ("beef", "dairy") else "unknown"
            totals[key] += 1
        return totals

    def _report(self, **kwargs):
        statements: list[str] = []

        def before_cursor(conn, cursor, statement, parameters, context, executemany) -> None:
            statements.append(statement)

        engine = get_engine()
        event.listen(engine, "before_cursor_execute", before_cursor)
        try:
            with get_session() as session:
                report = build_events_page_report(
                    session,
                    page_slug="breedings",
                    farms=["ALH"],
                    event_from=dt.date(2025, 6, 1),
                    event_to=dt.date(2025, 6, 30),
                    parity_groups=BOTH_PARITY,
                    **kwargs,
                )
        finally:
            event.remove(engine, "before_cursor_execute", before_cursor)
        return report, statements

    def test_grouped_query_matches_the_per_row_rules(self) -> None:
        report, statements = self._report()
        grouped = [
            statement.lower()
            for statement in statements
            if "group by" in statement.lower() and "breeding_sire_classifications" in statement.lower()
        ]
        self.assertTrue(grouped, "breedings should count in SQL, not load every BRED row")
        self.assertTrue(any("count(" in statement for statement in grouped))

        month = JUNE.strftime("%b-%y")
        chart = {row["event_month"]: row for row in report["breedings_semen_chart_rows"]}
        expected = self._expected()
        for key, count in expected.items():
            self.assertEqual(chart[month][key], count, key)
        self.assertEqual(chart[month]["total"], sum(expected.values()))
        self.assertEqual(report["grand_total"]["ALH"], sum(expected.values()))
        self.assertEqual(report["grand_total"]["SFR"], 0)

        available = report["breedings_semen_summary"]["available"]
        self.assertEqual(available["beef"], expected["beef_cows"] + expected["beef_youngstock"])
        self.assertEqual(available["dairy"], expected["dairy_cows"] + expected["dairy_youngstock"])
        self.assertEqual(available["unknown"], expected["unknown"])

        table = {row["event_month"]: row for row in report["breedings_semen_rows"]}
        self.assertEqual(table[month]["ALH"]["beef"], available["beef"])
        self.assertEqual(table[month]["ALH"]["dairy_cows"], expected["dairy_cows"])
        self.assertEqual(table[month]["ALH"]["unknown"], expected["unknown"])

    def test_dairy_filter_keeps_the_other_semen_available(self) -> None:
        report, _statements = self._report(semen_types=["dairy"])
        month = JUNE.strftime("%b-%y")
        chart = {row["event_month"]: row for row in report["breedings_semen_chart_rows"]}
        expected = self._expected({"dairy"})
        for key, count in expected.items():
            self.assertEqual(chart[month][key], count, key)
        available = report["breedings_semen_summary"]["available"]
        self.assertGreater(available["beef"], 0)
        self.assertGreater(available["unknown"], 0)
        self.assertEqual(report["grand_total"]["total"], expected["dairy_cows"] + expected["dairy_youngstock"])

    def test_fiscal_year_drops_the_other_year(self) -> None:
        with get_session() as session:
            report = build_events_page_report(
                session,
                page_slug="breedings",
                farms=["ALH"],
                event_from=dt.date(2025, 3, 1),
                event_to=dt.date(2025, 6, 30),
                parity_groups=BOTH_PARITY,
                fiscal_year=_fiscal_year(MARCH),
            )
        months = {row["event_month"] for row in report["breedings_semen_chart_rows"] if row["total"]}
        self.assertEqual(months, {MARCH.strftime("%b-%y")})
        self.assertEqual(report["grand_total"]["total"], 1)


if __name__ == "__main__":
    unittest.main()
