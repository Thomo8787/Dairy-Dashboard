#!/usr/bin/env python3
"""Import feed data from Feedlync (for Render cron or manual runs).

On every run, import the current recipe, this month's dry matter intake, and
this month's operator load accuracy. On the 2nd of the month (Europe/London),
also import last month's Feed Usage Loaded Mixes totals, last month's dry
matter intake, and last month's operator accuracy.

Usage:
  python scripts/import_feed_data.py
"""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from services.database import SessionLocal, init_db
from services.feed_import import run_scheduled_import


def main() -> int:
    init_db()
    db = SessionLocal()
    try:
        result = run_scheduled_import(db)
    finally:
        db.close()

    rate = result.get("feed_rate")
    if rate:
        print(
            f"Imported {rate['rows_imported']:,} feed rate rows "
            f"({len(rate['ration_names'])} rations)"
        )
        if rate.get("latest_import"):
            print(f"Latest import: {rate['latest_import']}")
    if result.get("feed_rate_error"):
        print(f"Feed rate import failed: {result['feed_rate_error']}", file=sys.stderr)

    usage = result.get("usage")
    if usage:
        print(
            f"Imported {usage['rows_imported']:,} feed usage ingredients "
            f"for {usage['month']}"
        )
        if usage.get("latest_import"):
            print(f"Usage import: {usage['latest_import']}")
    if result.get("usage_error"):
        print(f"Feed usage import failed: {result['usage_error']}", file=sys.stderr)

    for intake in result.get("dmi") or []:
        print(
            f"Imported {intake['rows_imported']:,} dry matter intake rows "
            f"for {intake['month']}"
        )
        if intake.get("latest_import"):
            print(f"Dry matter intake import: {intake['latest_import']}")
    if result.get("dmi_error"):
        print(
            f"Dry matter intake import failed: {result['dmi_error']}",
            file=sys.stderr,
        )

    for operators in result.get("operators") or []:
        print(
            f"Imported load accuracy for {operators['operators']} operators "
            f"for {operators['month']}"
        )
        if operators.get("latest_import"):
            print(f"Operator import: {operators['latest_import']}")
    if result.get("operators_error"):
        print(
            f"Operator accuracy import failed: {result['operators_error']}",
            file=sys.stderr,
        )
    return 1 if result.get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
