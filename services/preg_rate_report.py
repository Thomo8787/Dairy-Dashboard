"""21-day pregnancy rate tables and Home tile figures.

Each file row is one 21-day window. Each farm table ends with the Total
row copied from that farm's PREGRATE file. Farms are never added together.
The newest windows often show a pregnancy rate of 0 because those cows
have not been pregnancy-checked. That 0 is not the latest pregnancy rate.
Heat detection still uses the newest window.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import HerdPregRate, HerdPregRateTotal
from services.farms import HERD_FARM_OPTIONS

PRIOR_WINDOWS = 6


def _selected_farms(farms: list[str] | None) -> list[str]:
    if not farms:
        return list(HERD_FARM_OPTIONS)
    wanted = {farm.strip().upper() for farm in farms if farm and farm.strip()}
    return [code for code in HERD_FARM_OPTIONS if code in wanted]


def _rows_by_farm(db: Session, farms: list[str]) -> dict[str, list[HerdPregRate]]:
    grouped = {farm: [] for farm in farms}
    if not farms:
        return grouped
    rows = db.scalars(
        select(HerdPregRate)
        .where(HerdPregRate.farm.in_(farms))
        .order_by(HerdPregRate.farm, HerdPregRate.window_date)
    ).all()
    for row in rows:
        if row.farm in grouped:
            grouped[row.farm].append(row)
    return grouped


def _pregnancy_known(row: HerdPregRate) -> bool:
    """True when this window has a pregnancy result.

    A rate of 0 with nobody left eligible is the unchecked recent window,
    not a pregnancy rate. A rate of 0 with animals still eligible is a real 0%.
    """
    if row.preg_eligible is None or row.pregnancy_pct is None:
        return False
    return row.preg_eligible > 0


def _heat_known(row: HerdPregRate) -> bool:
    return row.heat_detection_pct is not None


def _latest(rows: list[HerdPregRate], known) -> HerdPregRate | None:
    found = [row for row in rows if known(row)]
    if not found:
        return None
    return max(found, key=lambda row: row.window_date)


def _prior(rows: list[HerdPregRate], latest: HerdPregRate | None, known) -> list[HerdPregRate]:
    if latest is None:
        return []
    earlier = [row for row in rows if known(row) and row.window_date < latest.window_date]
    earlier.sort(key=lambda row: row.window_date)
    return earlier[-PRIOR_WINDOWS:]


def _mean(values: list[int]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _day(day: dt.date) -> str:
    return day.strftime("%d %b %Y")


def _average_title(label: str, windows: list[HerdPregRate]) -> str:
    if not windows:
        return f"Average of up to {PRIOR_WINDOWS} {label}s in the windows before the latest one"
    start = _day(windows[0].window_date)
    end = _day(windows[-1].window_date)
    count = len(windows)
    noun = label if count == 1 else f"{label}s"
    return (
        f"Average of the {count} {noun} in the 21-day windows before that "
        f"({start} to {end})"
    )


def _tile_for_rows(rows: list[HerdPregRate]) -> dict[str, Any]:
    pregnancy = _latest(rows, _pregnancy_known)
    pregnancy_prior = _prior(rows, pregnancy, _pregnancy_known)
    heat = _latest(rows, _heat_known)
    heat_prior = _prior(rows, heat, _heat_known)
    return {
        "pregnancy_rate": None if pregnancy is None else pregnancy.pregnancy_pct,
        "pregnancy_baseline": _mean(
            [row.pregnancy_pct for row in pregnancy_prior if row.pregnancy_pct is not None]
        ),
        "pregnancy_title": (
            "No 21-day pregnancy rate imported"
            if pregnancy is None
            else f"21-day pregnancy rate for the window ending {_day(pregnancy.window_date)}"
        ),
        "pregnancy_baseline_title": _average_title("pregnancy rate", pregnancy_prior),
        "heat_detection": None if heat is None else heat.heat_detection_pct,
        "heat_baseline": _mean(
            [row.heat_detection_pct for row in heat_prior if row.heat_detection_pct is not None]
        ),
        "heat_title": (
            "No 21-day heat detection rate imported"
            if heat is None
            else f"Heat detection rate for the window ending {_day(heat.window_date)}"
        ),
        "heat_baseline_title": _average_title("heat detection rate", heat_prior),
    }


def preg_rate_tile_sources(db: Session, farms: list[str]) -> dict[str, dict[str, Any]]:
    """Latest pregnancy rate and heat detection rate, plus the prior-6 average."""
    grouped = _rows_by_farm(db, farms)
    return {farm: _tile_for_rows(grouped.get(farm) or []) for farm in farms}


def _row_payload(row: HerdPregRate) -> dict[str, Any]:
    return {
        "date": row.window_date.isoformat(),
        "date_label": row.window_date.strftime("%d/%m/%y"),
        "breed_eligible": row.breed_eligible,
        "bred": row.bred,
        "heat_detection_pct": row.heat_detection_pct,
        "preg_eligible": row.preg_eligible,
        "pregnant": row.pregnant,
        "pregnancy_pct": row.pregnancy_pct,
        "aborts": row.aborts,
        "pregnancy_known": _pregnancy_known(row),
    }


def _totals_by_farm(db: Session, farms: list[str]) -> dict[str, HerdPregRateTotal]:
    if not farms:
        return {}
    rows = db.scalars(
        select(HerdPregRateTotal).where(HerdPregRateTotal.farm.in_(farms))
    ).all()
    return {row.farm: row for row in rows}


def _total_payload(row: HerdPregRateTotal | None) -> dict[str, int | None] | None:
    """The PREGRATE Total row, unchanged. Missing when the file had no Total."""
    if row is None:
        return None
    return {
        "breed_eligible": row.breed_eligible,
        "bred": row.bred,
        "heat_detection_pct": row.heat_detection_pct,
        "preg_eligible": row.preg_eligible,
        "pregnant": row.pregnant,
        "pregnancy_pct": row.pregnancy_pct,
        "aborts": row.aborts,
    }


def pregnancy_rate_tables(db: Session, farms: list[str] | None) -> dict[str, Any]:
    """One table per farm, in farm order, each with that file's Total row.

    Farms are not combined. The total is copied from the PREGRATE file.
    It is not the sum of the cycle rows.
    """
    selected = _selected_farms(farms)
    grouped = _rows_by_farm(db, selected)
    totals = _totals_by_farm(db, selected)
    tables = []
    for farm in selected:
        rows = [_row_payload(row) for row in grouped.get(farm) or []]
        tables.append(
            {
                "farm": farm,
                "rows": rows,
                "total": _total_payload(totals.get(farm)),
            }
        )
    return {"farms": selected, "tables": tables}
