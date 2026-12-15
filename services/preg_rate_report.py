"""21-day pregnancy rate tables and Home tile figures.

Each file row is one 21-day window ending on its date. Each farm table
ends with the Total row copied from that farm's PREGRATE file. Farms are
never added together. The newest windows often show a pregnancy rate of 0
because those cows have not been pregnancy-checked. That 0 is not a
pregnancy rate.

The pregnancy-rate tile averages the last 3 windows that still have
pregnancies. The figure underneath averages every such window that ends in
the last 6 months. Both use DairyComp's pregnancy percent for each window.
Beside the 6-month figure, the 12-month figure is the Pct Preg of the
table's Total row: total Preg over total Pg Elig for the file's 12 months.
Windows not yet pregnancy-checked have Pg Elig 0, so they add nothing.

The heat-detection tile picks its windows the same way, from every window
with a heat detection percent, and averages DairyComp's heat detection
percent for each window. The newest windows count for heat detection
because heat is known before the pregnancy check.
"""

from __future__ import annotations

import calendar
import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import HerdPregRate, HerdPregRateTotal
from services.farms import HERD_FARM_OPTIONS

PRIOR_WINDOWS = 6
RECENT_PREGNANCY_CYCLES = 3
PREGNANCY_MONTHS = 6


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


def _months_before(day: dt.date, months: int) -> dt.date:
    """The same calendar day ``months`` earlier.

    A shorter month keeps its last day, so 31 Aug minus 6 months is 28 Feb,
    or 29 Feb in a leap year.
    """
    month_index = day.month - 1 - months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return dt.date(year, month, min(day.day, last))


def _complete_windows(rows: list[HerdPregRate], known, as_of: dt.date) -> list[HerdPregRate]:
    """Windows with a ``known`` figure ending on or before ``as_of``, oldest first."""
    found = [row for row in rows if known(row) and row.window_date <= as_of]
    found.sort(key=lambda row: row.window_date)
    return found


def _ending_phrase(windows: list[HerdPregRate]) -> str:
    if len(windows) == 1:
        return f"window ending {_day(windows[0].window_date)}"
    return f"windows ending {_day(windows[0].window_date)} to {_day(windows[-1].window_date)}"


def _recent_title(label: str, windows: list[HerdPregRate]) -> str:
    if not windows:
        return f"No complete 21-day {label} imported"
    if len(windows) == 1:
        return f"Average of the last complete 21-day {label}, {_ending_phrase(windows)}"
    return (
        f"Average of the last {len(windows)} complete 21-day {label}s, "
        f"{_ending_phrase(windows)}"
    )


def _six_month_title(label: str, windows: list[HerdPregRate], as_of: dt.date) -> str:
    period = f"{_day(_months_before(as_of, PREGNANCY_MONTHS))} to {_day(as_of)}"
    if not windows:
        return f"No complete 21-day {label} in the last 6 months ({period})"
    noun = label if len(windows) == 1 else f"{label}s"
    return (
        f"Average of the {len(windows)} complete 21-day {noun} "
        f"ending in the last 6 months ({period}), {_ending_phrase(windows)}"
    )


def _window_figures(
    rows: list[HerdPregRate], known, field: str, label: str, *, as_of: dt.date
) -> dict[str, Any]:
    """The last 3 windows, and every window ending in the last 6 months.

    Each window keeps its own DairyComp percent. Only the choice of
    windows is shared between the pregnancy-rate and heat-detection tiles.
    """
    complete = _complete_windows(rows, known, as_of)
    recent = complete[-RECENT_PREGNANCY_CYCLES:]
    six_start = _months_before(as_of, PREGNANCY_MONTHS)
    # The 6-month windows include the latest ones.
    six_month = [row for row in complete if row.window_date >= six_start]
    return {
        "value": _mean([getattr(row, field) for row in recent if getattr(row, field) is not None]),
        "baseline": _mean(
            [getattr(row, field) for row in six_month if getattr(row, field) is not None]
        ),
        "title": _recent_title(label, recent),
        "baseline_title": _six_month_title(label, six_month, as_of),
    }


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


def _whole_percent(part: int, whole: int) -> int:
    """``part / whole`` as a whole percent, halves rounded up like DairyComp."""
    return (200 * part + whole) // (2 * whole)


def _twelve_month(rows: list[HerdPregRate], total: HerdPregRateTotal | None) -> dict[str, Any]:
    """The Pct Preg of the table's Total row, with its Preg and Pg Elig."""
    checked = sorted(
        (row for row in rows if _pregnancy_known(row)), key=lambda row: row.window_date
    )
    span = _ending_phrase(checked) if checked else "windows"
    if total is not None and (total.pregnancy_pct is not None or total.preg_eligible):
        pregnant = total.pregnant
        eligible = total.preg_eligible
        value = total.pregnancy_pct
        if value is None:
            value = _whole_percent(pregnant or 0, eligible)
        source = "the Total row's Pct Preg on the Preg Rate page"
    elif checked:
        pregnant = sum(row.pregnant or 0 for row in checked)
        eligible = sum(row.preg_eligible for row in checked)
        value = _whole_percent(pregnant, eligible)
        source = "no Total row was imported, so this adds up the windows"
    else:
        return {
            "value": None,
            "title": "12-month pregnancy rate: no pregnancy-checked 21-day window imported",
        }
    counts = ""
    if pregnant is not None and eligible:
        counts = f" ({pregnant:,} pregnant of {eligible:,} pregnancy eligible)"
    return {
        "value": value,
        "title": (
            f"12-month pregnancy rate: total Preg ÷ total Pg Elig{counts} over the "
            f"pregnancy-checked 21-day {span}. Same as {source}. "
            "Windows not yet pregnancy-checked (Pg Elig 0) are left out."
        ),
    }


def _labelled(label: str, title: str) -> str:
    return f"{label}: {title[0].lower()}{title[1:]}"


def _tile_for_rows(
    rows: list[HerdPregRate], *, as_of: dt.date, total: HerdPregRateTotal | None = None
) -> dict[str, Any]:
    pregnancy = _window_figures(
        rows, _pregnancy_known, "pregnancy_pct", "pregnancy rate", as_of=as_of
    )
    heat = _window_figures(
        rows, _heat_known, "heat_detection_pct", "heat detection rate", as_of=as_of
    )
    twelve = _twelve_month(rows, total)
    return {
        "pregnancy_rate": pregnancy["value"],
        "pregnancy_baseline": pregnancy["baseline"],
        "pregnancy_title": _labelled("Recent pregnancy rate (big number)", pregnancy["title"]),
        "pregnancy_baseline_title": _labelled("6-month pregnancy rate", pregnancy["baseline_title"]),
        "pregnancy_12_month": twelve["value"],
        "pregnancy_12_month_title": twelve["title"],
        "heat_detection": heat["value"],
        "heat_baseline": heat["baseline"],
        "heat_title": heat["title"],
        "heat_baseline_title": heat["baseline_title"],
    }


def preg_rate_tile_sources(
    db: Session, farms: list[str], *, as_of: dt.date | None = None
) -> dict[str, dict[str, Any]]:
    """Pregnancy rate and heat detection for the last 3 windows and the last 6 months,
    and the 12-month pregnancy rate from the table's Total row.

    ``as_of`` defaults to today. A window counts when its end date is on
    or before that day.
    """
    day = as_of or dt.date.today()
    grouped = _rows_by_farm(db, farms)
    totals = _totals_by_farm(db, farms)
    return {
        farm: _tile_for_rows(grouped.get(farm) or [], as_of=day, total=totals.get(farm))
        for farm in farms
    }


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
