"""Calf allocation for the five dairy farms.

Cows are the current dairy herd. Heifer, beef, and dairy bull totals use
the same birth groups as the rest of the dashboard. Each farm is then given
its cow share of that total as a whole number of calves. Largest-remainder
rounding keeps those whole numbers adding up to the group total.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from services.database import STOCK_GROUP_COWS, HerdBirth
from services.stock_accruals import (
    _fetch_beef_births_by_month,
    _fetch_births_by_month,
    _fetch_dairy_bull_births_by_month,
    _inventory_count,
)

# Column order is the office table. The Parkes herd file is stored as PRK.
FARM_COLUMNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("ALH", ("ALH",)),
    ("BNK", ("BNK",)),
    ("COF", ("COF",)),
    ("PKS", ("PRK", "PKS")),
    ("SFR", ("SFR",)),
)
_FARM_NAMES: tuple[str, ...] = tuple(name for name, _codes in FARM_COLUMNS)
_SOURCE_FARMS: tuple[str, ...] = tuple(
    code for _name, codes in FARM_COLUMNS for code in codes
)

_BirthFetcher = Callable[..., dict[tuple[int, int], int]]


def _percent_shares(counts: list[int], places: int = 1) -> list[float] | None:
    """Split 100% across counts so the rounded figures add back to 100."""
    total = sum(counts)
    if total <= 0:
        return None
    scale = 10 ** places
    target = 100 * scale
    raw_units = [count * target for count in counts]
    floors = [units // total for units in raw_units]
    remainder = target - sum(floors)
    ranked = sorted(
        range(len(counts)),
        key=lambda index: (raw_units[index] % total, -index),
        reverse=True,
    )
    for index in ranked[:remainder]:
        floors[index] += 1
    return [unit / scale for unit in floors]


def _format_count(value: int) -> str:
    return f"{value:,}"


def _format_percent(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.1f}%"


def _count_cells(counts: dict[str, int]) -> list[str]:
    total = sum(counts.values())
    return [_format_count(counts[name]) for name in _FARM_NAMES] + [_format_count(total)]


def _percent_cells(counts: dict[str, int]) -> list[str]:
    shares = _percent_shares([counts[name] for name in _FARM_NAMES])
    if shares is None:
        return ["—"] * (len(_FARM_NAMES) + 1)
    return [_format_percent(share) for share in shares] + ["100.0%"]


def _whole_shares(counts: list[int], total: int) -> list[int]:
    """Split a calf total by cow counts so the integers add back to that total.

    Each farm gets the floor of its exact share. Leftover calves go to the
    largest remainders. An earlier column wins a tie, the same order as the
    cow percent row.
    """
    weight = sum(counts)
    raw_units = [count * total for count in counts]
    floors = [units // weight for units in raw_units]
    leftover = total - sum(floors)
    if leftover:
        ranked = sorted(
            range(len(counts)),
            key=lambda index: (raw_units[index] % weight, -index),
            reverse=True,
        )
        for index in ranked[:leftover]:
            floors[index] += 1
    return floors


def _share_cells(cows: dict[str, int], birth_total: int) -> list[str]:
    """Give each farm its cow share of the birth total as a whole number."""
    counts = [cows[name] for name in _FARM_NAMES]
    if sum(counts) <= 0:
        return ["—"] * (len(_FARM_NAMES) + 1)
    shares = _whole_shares(counts, birth_total)
    return [_format_count(share) for share in shares] + [_format_count(birth_total)]


def _cow_counts(db: Session) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name, codes in FARM_COLUMNS:
        counts[name] = sum(_inventory_count(db, code, STOCK_GROUP_COWS) for code in codes)
    return counts


def _birth_span(db: Session) -> tuple[dt.date | None, dt.date | None]:
    row = db.execute(
        select(func.min(HerdBirth.bdat), func.max(HerdBirth.bdat))
        .where(HerdBirth.bdat.isnot(None))
        .where(HerdBirth.farm.in_(_SOURCE_FARMS))
    ).one()
    start, end = row[0], row[1]
    if start is None or end is None:
        return None, None
    return start, end


def _births_by_month(
    db: Session, fetcher: _BirthFetcher, start: dt.date, end: dt.date
) -> dict[tuple[int, int], int]:
    totals: dict[tuple[int, int], int] = {}
    for code in _SOURCE_FARMS:
        for key, count in fetcher(db, farm=code, month_from=start, month_to=end).items():
            totals[key] = totals.get(key, 0) + int(count)
    return totals


def _month_start(day: dt.date) -> dt.date:
    return day.replace(day=1)


def _month_end(day: dt.date) -> dt.date:
    if day.month == 12:
        return dt.date(day.year, 12, 31)
    return dt.date(day.year, day.month + 1, 1) - dt.timedelta(days=1)


def _iter_months(start: dt.date, end: dt.date) -> list[dt.date]:
    current = _month_start(start)
    last = _month_start(end)
    months: list[dt.date] = []
    while current <= last:
        months.append(current)
        if current.month == 12:
            current = dt.date(current.year + 1, 1, 1)
        else:
            current = dt.date(current.year, current.month + 1, 1)
    return months


def _month_rows(
    cows: dict[str, int],
    heifers: int,
    beef: int,
    bulls: int,
) -> list[dict[str, Any]]:
    return [
        {"label": "Cows", "cells": _count_cells(cows)},
        {"label": "% of Cows", "cells": _percent_cells(cows)},
        {"label": "Heifer Births", "cells": _share_cells(cows, heifers)},
        {"label": "Beef Births", "cells": _share_cells(cows, beef)},
        {"label": "Dairy Bull Births", "cells": _share_cells(cows, bulls)},
    ]


def build_calf_reconciliation(db: Session) -> dict[str, Any]:
    """One table per month. Birth numbers are whole calves that add up to that month."""
    cows = _cow_counts(db)
    start, end = _birth_span(db)
    months: list[dict[str, Any]] = []
    if start is not None and end is not None:
        first = _month_start(start)
        last = _month_start(max(end, dt.date.today()))
        window_end = _month_end(last)
        heifers = _births_by_month(db, _fetch_births_by_month, first, window_end)
        beef = _births_by_month(db, _fetch_beef_births_by_month, first, window_end)
        bulls = _births_by_month(db, _fetch_dairy_bull_births_by_month, first, window_end)
        for month in _iter_months(first, last):
            key = (month.year, month.month)
            months.append(
                {
                    "key": month.strftime("%Y-%m"),
                    "label": month.strftime("%B %Y"),
                    "rows": _month_rows(
                        cows,
                        heifers.get(key, 0),
                        beef.get(key, 0),
                        bulls.get(key, 0),
                    ),
                }
            )

    return {
        "columns": [*_FARM_NAMES, "Total"],
        "months": months,
    }
