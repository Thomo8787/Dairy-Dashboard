"""Colostrum Quality on Youngstock Health for ALH dairy calves and ALH beef.

COLBX comes from the ALHBORN DairyComp birth file and is stored on
``herd_births.colbx``. The Dairy calves tile averages dairy births recorded
as ALH or BNK. The ALH beef tile averages beef births on that same pair.
BNK is counted with ALH, matching the other calf tiles. Other farms do
not get this tile.

The main figure is the average of stored COLBX values for calves born in
the last 7 days (today and the six days before). The figure underneath is
that same average over the last 30 days (today and the 29 days before).
A blank COLBX is left out. A window with no stored COLBX stays empty.

The Home tile save stores those averages with the other herd tiles.
Opening Home reads the saved figures. It does not recalculate them.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import HerdBirth
from services.events_common import calf_tile_farm
from services.herd_import_utils import CATEGORY_BEEF, CATEGORY_DAIRY, category_from_birth

METRIC = "colostrum_quality"
AVG_30 = f"{METRIC}_avg_30"
_ALH_FARMS = ("ALH", "BNK")
_RECENT_DAYS = 7
_HISTORY_DAYS = 30


def herd_summary_missing_colostrum_quality(summary: Any) -> bool:
    """True when a saved Home snapshot has no Colostrum Quality figures."""
    if not isinstance(summary, dict):
        return False
    calves = summary.get("calves")
    if isinstance(calves, dict) and calves and METRIC not in calves:
        return True
    rows = summary.get("beef_calves")
    if not isinstance(rows, list):
        return False
    return any(
        isinstance(row, dict) and row.get("farm") == "ALH" and METRIC not in row
        for row in rows
    )


def _birth_kind(category: Any, cbrd: Any, gndr: Any) -> str:
    text = str(category or "").strip()
    if text in {CATEGORY_DAIRY, CATEGORY_BEEF}:
        return text
    return category_from_birth(cbrd, gndr)


def _average(values: list[float]) -> float:
    return round(sum(values) / len(values), 1)


def _window_average(
    values: list[tuple[dt.date, float]],
    start: dt.date,
    today: dt.date,
) -> tuple[float | None, int]:
    chosen = [value for day, value in values if start <= day <= today]
    if not chosen:
        return None, 0
    return _average(chosen), len(chosen)


def _title(kind: str, days: int, average: float | None, count: int) -> str:
    group = "dairy calves" if kind == CATEGORY_DAIRY else "beef calves"
    when = f"the last {days} days"
    if average is None:
        return f"No COLBX stored for ALH {group} born in {when}."
    noun = "calf" if count == 1 else "calves"
    if count == 1:
        label = "ALH dairy calf" if kind == CATEGORY_DAIRY else "ALH beef calf"
    else:
        label = f"ALH {group}"
    return (
        f"Average COLBX of the {count} {label} born in {when} ({average:g}). "
        f"{count} {noun} with a stored COLBX. A blank COLBX is left out."
    )


def _tile_from_values(
    values: list[tuple[dt.date, float]],
    *,
    kind: str,
    today: dt.date,
) -> dict[str, Any]:
    recent_start = today - dt.timedelta(days=_RECENT_DAYS - 1)
    history_start = today - dt.timedelta(days=_HISTORY_DAYS - 1)
    recent, recent_n = _window_average(values, recent_start, today)
    history, history_n = _window_average(values, history_start, today)
    return {
        METRIC: recent,
        f"{METRIC}_title": _title(kind, _RECENT_DAYS, recent, recent_n),
        AVG_30: history,
        f"{AVG_30}_title": _title(kind, _HISTORY_DAYS, history, history_n),
        f"{METRIC}_count_7": recent_n,
        f"{METRIC}_count_30": history_n,
    }


def colostrum_quality_tiles(
    db: Session,
    today: dt.date | None = None,
) -> dict[str, dict[str, Any]]:
    """7-day and 30-day COLBX averages for ALH dairy calves and ALH beef."""
    today = today or dt.date.today()
    history_start = today - dt.timedelta(days=_HISTORY_DAYS - 1)
    rows = db.execute(
        select(
            HerdBirth.farm,
            HerdBirth.bdat,
            HerdBirth.colbx,
            HerdBirth.category,
            HerdBirth.cbrd,
            HerdBirth.gndr,
        )
        .where(HerdBirth.farm.in_(_ALH_FARMS))
        .where(HerdBirth.bdat.isnot(None))
        .where(HerdBirth.bdat >= history_start)
        .where(HerdBirth.bdat <= today)
        .where(HerdBirth.colbx.isnot(None))
    ).all()
    dairy: list[tuple[dt.date, float]] = []
    beef: list[tuple[dt.date, float]] = []
    for farm, born, colbx, category, cbrd, gndr in rows:
        if calf_tile_farm(farm) != "ALH":
            continue
        if born is None or colbx is None:
            continue
        try:
            value = float(colbx)
        except (TypeError, ValueError):
            continue
        if value != value:
            continue
        kind = _birth_kind(category, cbrd, gndr)
        if kind == CATEGORY_DAIRY:
            dairy.append((born, value))
        elif kind == CATEGORY_BEEF:
            beef.append((born, value))
    return {
        "calves": _tile_from_values(dairy, kind=CATEGORY_DAIRY, today=today),
        "beef": _tile_from_values(beef, kind=CATEGORY_BEEF, today=today),
    }


def apply_colostrum_quality(
    db: Session,
    summary: dict[str, Any],
    today: dt.date | None = None,
) -> None:
    """Put Colostrum Quality on Dairy calves and the ALH beef row."""
    tiles = colostrum_quality_tiles(db, today=today)
    calves = summary.get("calves")
    if isinstance(calves, dict):
        calves.update(tiles["calves"])
    for row in summary.get("beef_calves") or []:
        if isinstance(row, dict) and row.get("farm") == "ALH":
            row.update(tiles["beef"])
