"""Home-dashboard production averages (7-day / 30d) per farm.

Windows end yesterday (UK), so today's incomplete tanker volumes are excluded.
The headline figure is a plain 7-day calendar mean (yesterday and the six days
before). BactoScan is the exception: the headline is the last 3 days. Daily
quality points are litre-weighted from tanker loads. Days in the window with
no figure are skipped. Energy-corrected milk uses that same window's milk
per cow, fat %, and protein %. Missing fat or protein leaves ECM empty. COF and BNK milk per cow, for both the 7-day and
30-day figures, uses days with two collections that have a volume.
A single collection also counts when that day's volume is within 5% of the
7-day milk-per-day average, so a farm that has moved to once-a-day collection
still gets a figure, and a missed second load does not.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any
from zoneinfo import ZoneInfo

from services.bactoscan import cap_bactoscan
from services.cows_in_milk import average_days_in_milk_for_dates, cows_in_milk_for_dates
from services.database import get_session
from services.farms import HERD_FARM_OPTIONS
from services.nml_results import list_nml_results

_UK = ZoneInfo("Europe/London")

_LOOKBACK_PAD_DAYS = 45
_SHORT_WINDOW_DAYS = 7
_LONG_WINDOW_DAYS = 30
_BACTOSCAN_HEADLINE_DAYS = 3
_COWS_IN_MILK_DAYS = 30
_ECM_CHART_DAYS = 366
_ECM_DEFAULT_DAYS = 30
# These farms normally collect twice a day. A single load counts only when its
# volume is close to the recent daily average (a full once-a-day collection).
_TWO_COLLECTION_FARMS = frozenset({"COF", "BNK"})
_MIN_COLLECTIONS = 2
_SINGLE_LOAD_VOLUME_BAND = 0.05


def _uk_today() -> dt.date:
    return dt.datetime.now(_UK).date()


def _parse_day(value: str | dt.date | None) -> dt.date | None:
    if value is None:
        return None
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _mean(values: list[float], dp: int) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), dp)


def energy_corrected_milk(
    milk: Any,
    fat_pct: Any,
    protein_pct: Any,
) -> float | None:
    """ECM from the tile milk figure and the same window's fat and protein.

    ECM = milk × (0.383 × fat % + 0.242 × protein % + 0.7832) / 3.1138.
    Missing milk, fat, or protein leaves ECM empty.
    """
    if milk is None or fat_pct is None or protein_pct is None:
        return None
    try:
        milk_n = float(milk)
        fat_n = float(fat_pct)
        protein_n = float(protein_pct)
    except (TypeError, ValueError):
        return None
    return round(
        milk_n * (0.383 * fat_n + 0.242 * protein_n + 0.7832) / 3.1138,
        1,
    )


def _set_energy_corrected_milk(bundle: dict[str, Any]) -> None:
    """Fill ECM from this window's milk, fat, and protein figures."""
    bundle["ecm_per_cow"] = energy_corrected_milk(
        bundle.get("milk_per_cow"),
        bundle.get("butterfat_pct"),
        bundle.get("protein_pct"),
    )


def _metric_window(
    points: list[dict[str, Any]],
    *,
    key: str,
    days: int,
    dp: int,
    window_end: dt.date,
    as_int: bool = False,
) -> dict[str, Any]:
    """Mean of ``key`` over ``days`` calendar days ending on ``window_end``.

    A BactoScan above 50 counts as 50 here. The day's own figure is unchanged.
    """
    start = window_end - dt.timedelta(days=days - 1)
    values: list[float] = []
    for point in points:
        raw = point.get(key)
        if raw is None:
            continue
        day = _parse_day(point.get("date"))
        if day is None or day < start or day > window_end:
            continue
        number = float(raw)
        if key == "bactoscan":
            number = cap_bactoscan(number)
        values.append(number)
    if as_int:
        value: float | int | None = round(sum(values) / len(values)) if values else None
    else:
        value = _mean(values, dp)
    return {
        "days": days,
        "from": start.isoformat(),
        "to": window_end.isoformat(),
        "days_with_data": len(values),
        "value": value,
        "window_end": window_end.isoformat(),
    }


def _bundle_for_days(
    points: list[dict[str, Any]],
    days: int,
    *,
    window_end: dt.date,
) -> dict[str, Any]:
    def metric_fn(pts, *, key, dp, as_int=False):
        return _metric_window(
            pts,
            key=key,
            days=days,
            dp=dp,
            window_end=window_end,
            as_int=as_int,
        )

    volume = metric_fn(points, key="volume_litres", dp=0, as_int=True)
    per_cow = metric_fn(points, key="litres_per_cow", dp=1)
    fat = metric_fn(points, key="butterfat_pct", dp=2)
    protein = metric_fn(points, key="protein_pct", dp=2)
    # The Home BactoScan headline is the last 3 days. The 30-day figure stays 30.
    bactoscan_days = _BACTOSCAN_HEADLINE_DAYS if days == _SHORT_WINDOW_DAYS else days
    bactoscan = _metric_window(
        points,
        key="bactoscan",
        days=bactoscan_days,
        dp=0,
        window_end=window_end,
        as_int=True,
    )
    scc = metric_fn(points, key="scc", dp=0, as_int=True)
    temp = metric_fn(points, key="temp_c", dp=1)
    return {
        "days": days,
        "from": volume["from"],
        "to": volume["to"],
        "days_with_volume": volume["days_with_data"],
        "window_end": volume["window_end"],
        "milk_per_cow": per_cow["value"],
        "ecm_per_cow": energy_corrected_milk(
            per_cow["value"], fat["value"], protein["value"]
        ),
        "milk_per_day": volume["value"],
        "butterfat_pct": fat["value"],
        "protein_pct": protein["value"],
        "bactoscan": bactoscan["value"],
        "scc": scc["value"],
        "milk_temp": temp["value"],
        "windows": {
            "milk_per_day": {
                "from": volume["from"],
                "to": volume["to"],
                "days_with_data": volume["days_with_data"],
            },
            "milk_per_cow": {
                "from": per_cow["from"],
                "to": per_cow["to"],
                "days_with_data": per_cow["days_with_data"],
            },
            "ecm_per_cow": {
                "from": per_cow["from"],
                "to": per_cow["to"],
                "days_with_data": per_cow["days_with_data"],
            },
            "butterfat_pct": {
                "from": fat["from"],
                "to": fat["to"],
                "days_with_data": fat["days_with_data"],
            },
            "protein_pct": {
                "from": protein["from"],
                "to": protein["to"],
                "days_with_data": protein["days_with_data"],
            },
            "bactoscan": {
                "from": bactoscan["from"],
                "to": bactoscan["to"],
                "days_with_data": bactoscan["days_with_data"],
            },
            "scc": {
                "from": scc["from"],
                "to": scc["to"],
                "days_with_data": scc["days_with_data"],
            },
            "milk_temp": {
                "from": temp["from"],
                "to": temp["to"],
                "days_with_data": temp["days_with_data"],
            },
        },
    }


def _single_load_is_full_day(point: dict[str, Any], daily_average: float | None) -> bool:
    """True when one collection's volume is within 5% of the 7-day milk/day average."""
    if daily_average is None:
        return False
    try:
        average = float(daily_average)
        volume = float(point.get("volume_litres"))
    except (TypeError, ValueError):
        return False
    if average <= 0 or volume <= 0:
        return False
    return abs(volume - average) / average <= _SINGLE_LOAD_VOLUME_BAND


def _counts_for_milk_per_cow(point: dict[str, Any], daily_average: float | None) -> bool:
    count = int(point.get("collection_count") or 0)
    if count >= _MIN_COLLECTIONS:
        return True
    if count == 1:
        return _single_load_is_full_day(point, daily_average)
    return False


def _apply_two_collection_milk_per_cow(
    bundle: dict[str, Any],
    points: list[dict[str, Any]],
    *,
    days: int,
    window_end: dt.date,
    daily_average: float | None,
) -> None:
    """Replace milk per cow using full collection days.

    Two loads always count. One load counts when its volume is within 5% of
    ``daily_average`` (the 7-day milk-per-day figure).
    """
    eligible = [
        point for point in points if _counts_for_milk_per_cow(point, daily_average)
    ]
    per_cow = _metric_window(
        eligible,
        key="litres_per_cow",
        days=days,
        dp=1,
        window_end=window_end,
    )
    bundle["milk_per_cow"] = per_cow["value"]
    window = bundle["windows"]["milk_per_cow"]
    window["from"] = per_cow["from"]
    window["to"] = per_cow["to"]
    window["days_with_data"] = per_cow["days_with_data"]
    bundle["windows"]["ecm_per_cow"] = {
        "from": per_cow["from"],
        "to": per_cow["to"],
        "days_with_data": per_cow["days_with_data"],
    }
    _set_energy_corrected_milk(bundle)


def _annotate_volume_and_cows(trend: dict[str, list[dict[str, Any]]]) -> None:
    for farm_points in trend.values():
        for point in farm_points:
            litres = point.get("litres") or point.get("volume_litres")
            point["volume_litres"] = litres if litres else None
            if point.get("litres_per_cow") is not None:
                continue
            cows = point.get("cows_in_milk")
            if litres and cows and cows > 0:
                point["litres_per_cow"] = round(float(litres) / cows, 2)
            else:
                point["litres_per_cow"] = None


def _daily_metric_value(
    point: dict[str, Any] | None,
    key: str,
    *,
    dp: int = 0,
) -> int | float | None:
    if point is None or point.get(key) is None:
        return None
    try:
        number = float(point[key])
    except (TypeError, ValueError):
        return None
    if dp <= 0:
        return int(round(number))
    return round(number, dp)


def _build_quality_chart(
    trend: dict[str, list[dict[str, Any]]],
    *,
    window_end: dt.date,
    key: str,
    days: int = _SHORT_WINDOW_DAYS,
    dp: int = 0,
) -> dict[str, Any]:
    """Multi-farm daily series for the last ``days`` calendar days ending ``window_end``."""
    start = window_end - dt.timedelta(days=days - 1)
    dates = [start + dt.timedelta(days=offset) for offset in range(days)]

    by_farm: dict[str, dict[dt.date, dict[str, Any]]] = {}
    for farm in HERD_FARM_OPTIONS:
        points_by_date: dict[dt.date, dict[str, Any]] = {}
        for point in trend.get(farm) or []:
            day = _parse_day(point.get("date"))
            if day is None or day < start or day > window_end:
                continue
            points_by_date[day] = point
        by_farm[farm] = points_by_date

    series: dict[str, list[int | float | None]] = {}
    for farm in HERD_FARM_OPTIONS:
        points_by_date = by_farm.get(farm) or {}
        series[farm] = [
            _daily_metric_value(points_by_date.get(day), key, dp=dp) for day in dates
        ]

    return {
        "dates": [d.isoformat() for d in dates],
        "series": series,
        "metric": key,
        "window_days": days,
        "completed_through": window_end.isoformat(),
    }


def _daily_milk_for_ecm(
    farm: str,
    point: dict[str, Any] | None,
    points: list[dict[str, Any]],
    day: dt.date,
) -> float | None:
    """That day's milk per cow, using the same two-collection rule as the tile."""
    if point is None or point.get("litres_per_cow") is None:
        return None
    if farm in _TWO_COLLECTION_FARMS:
        daily_average = _metric_window(
            points,
            key="volume_litres",
            days=_SHORT_WINDOW_DAYS,
            dp=0,
            window_end=day,
            as_int=True,
        )["value"]
        if not _counts_for_milk_per_cow(point, daily_average):
            return None
    try:
        return float(point["litres_per_cow"])
    except (TypeError, ValueError):
        return None


def _build_ecm_chart(
    trend: dict[str, list[dict[str, Any]]],
    *,
    window_end: dt.date,
    days: int = _ECM_CHART_DAYS,
) -> dict[str, Any]:
    """Daily energy-corrected milk per cow for each farm.

    ECM uses that day's milk per cow, fat %, and protein %:
    ECM = milk × (0.383 × fat % + 0.242 × protein % + 0.7832) / 3.1138.
    """
    start = window_end - dt.timedelta(days=days - 1)
    dates = [start + dt.timedelta(days=offset) for offset in range(days)]

    series: dict[str, list[float | None]] = {}
    for farm in HERD_FARM_OPTIONS:
        points = list(trend.get(farm) or [])
        points_by_date: dict[dt.date, dict[str, Any]] = {}
        for point in points:
            day = _parse_day(point.get("date"))
            if day is None or day < start or day > window_end:
                continue
            points_by_date[day] = point
        values: list[float | None] = []
        for day in dates:
            point = points_by_date.get(day)
            milk = _daily_milk_for_ecm(farm, point, points, day)
            fat = None if point is None else point.get("butterfat_pct")
            protein = None if point is None else point.get("protein_pct")
            values.append(energy_corrected_milk(milk, fat, protein))
        series[farm] = values

    return {
        "dates": [d.isoformat() for d in dates],
        "series": series,
        "metric": "ecm_per_cow",
        "window_days": days,
        "default_days": _ECM_DEFAULT_DAYS,
        "completed_through": window_end.isoformat(),
    }


def _mean_calendar_days(
    daily: dict[dt.date, int | None],
    *,
    days: int,
    window_end: dt.date,
) -> int | None:
    """Plain calendar mean of daily averages, skipping days with no figure."""
    start = window_end - dt.timedelta(days=days - 1)
    values = [
        value
        for offset in range(days)
        if (day := start + dt.timedelta(days=offset)) <= window_end
        and (value := daily.get(day)) is not None
    ]
    if not values:
        return None
    return round(sum(values) / len(values))


def _ave_days_in_milk_by_farm(
    completed_through: dt.date,
    *,
    long_days: int = _LONG_WINDOW_DAYS,
) -> dict[str, dict[str, int | None]]:
    """7- and 30-day average DIM means ending on ``completed_through``."""
    start = completed_through - dt.timedelta(days=long_days - 1)
    dates = [start + dt.timedelta(days=offset) for offset in range(long_days)]
    with get_session() as session:
        raw = average_days_in_milk_for_dates(session, HERD_FARM_OPTIONS, dates)
    by_farm: dict[str, dict[dt.date, int | None]] = defaultdict(dict)
    for (farm, day), value in raw.items():
        by_farm[farm][day] = value
    out: dict[str, dict[str, int | None]] = {}
    for farm in HERD_FARM_OPTIONS:
        daily = by_farm.get(farm, {})
        out[farm] = {
            "d7": _mean_calendar_days(
                daily, days=_SHORT_WINDOW_DAYS, window_end=completed_through
            ),
            "d30": _mean_calendar_days(
                daily, days=_LONG_WINDOW_DAYS, window_end=completed_through
            ),
        }
    return out


def _cows_in_milk_by_farm(today: dt.date) -> dict[str, dict[str, int | None]]:
    """Today's cows in milk, plus the average of today and the previous 29 days."""
    dates = [
        today - dt.timedelta(days=offset)
        for offset in range(_COWS_IN_MILK_DAYS - 1, -1, -1)
    ]
    with get_session() as session:
        counts = cows_in_milk_for_dates(session, HERD_FARM_OPTIONS, dates)
    summary: dict[str, dict[str, int | None]] = {}
    for farm in HERD_FARM_OPTIONS:
        values = [counts[(farm, day)] for day in dates if (farm, day) in counts]
        average = round(sum(values) / len(values)) if values else None
        summary[farm] = {
            "today": counts.get((farm, today)),
            "d30": average,
        }
    return summary


def get_home_cows_in_milk(*, as_of: dt.date | None = None) -> dict[str, Any]:
    """Today's cows in milk and the 30-day average, separate from milk figures."""
    today = as_of or _uk_today()
    return {
        "as_of": today.isoformat(),
        "farms": [
            {"farm": farm, **counts}
            for farm, counts in _cows_in_milk_by_farm(today).items()
        ],
    }


def _collection_rows() -> list[dict[str, Any]]:
    """Every collection, so an old weighbridge gap is not limited to the 7-day window."""
    from sqlalchemy import select

    from services.database import NmlMilkResult

    with get_session() as session:
        found = session.execute(
            select(
                NmlMilkResult.farm,
                NmlMilkResult.sample_date,
                NmlMilkResult.load_number,
                NmlMilkResult.litres_load,
                NmlMilkResult.litres_weighbridge,
                NmlMilkResult.match_parts,
            ).where(NmlMilkResult.sample_date.isnot(None))
        ).all()
    return [
        {
            "farm": farm,
            "sample_date": day,
            "load_number": load,
            "litres_load": litres,
            "litres_weighbridge": bridge,
            "manual_match": bool(matched),
        }
        for farm, day, load, litres, bridge, matched in found
    ]


def get_production_summary(*, as_of: dt.date | None = None) -> dict[str, Any]:
    """Return per-farm 7-day / 30-day production averages ending yesterday.

    BactoScan's headline (the 7-day bundle) is the last 3 days.
    """
    today = as_of or _uk_today()
    completed_through = today - dt.timedelta(days=1)
    lookback_days = max(_LOOKBACK_PAD_DAYS, _ECM_CHART_DAYS - 1)
    date_from = completed_through - dt.timedelta(days=lookback_days)
    payload = list_nml_results(
        farms=list(HERD_FARM_OPTIONS),
        date_from=date_from,
        date_to=completed_through,
    )
    trend = payload.get("trend") or {}
    _annotate_volume_and_cows(trend)
    ave_days_in_milk = _ave_days_in_milk_by_farm(completed_through)

    farms_out: list[dict[str, Any]] = []
    for farm in HERD_FARM_OPTIONS:
        points = list(trend.get(farm) or [])
        d7 = _bundle_for_days(points, _SHORT_WINDOW_DAYS, window_end=completed_through)
        d30 = _bundle_for_days(points, _LONG_WINDOW_DAYS, window_end=completed_through)
        dim_windows = ave_days_in_milk.get(farm, {})
        d7["ave_days_in_milk"] = dim_windows.get("d7")
        d30["ave_days_in_milk"] = dim_windows.get("d30")
        if farm in _TWO_COLLECTION_FARMS:
            daily_average = d7["milk_per_day"]
            _apply_two_collection_milk_per_cow(
                d7,
                points,
                days=_SHORT_WINDOW_DAYS,
                window_end=completed_through,
                daily_average=daily_average,
            )
            _apply_two_collection_milk_per_cow(
                d30,
                points,
                days=_LONG_WINDOW_DAYS,
                window_end=completed_through,
                daily_average=daily_average,
            )
        _set_energy_corrected_milk(d7)
        _set_energy_corrected_milk(d30)
        farms_out.append(
            {
                "farm": farm,
                "window_end": completed_through.isoformat(),
                "d7": d7,
                "d30": d30,
            }
        )

    from services.production_issues import build_production_issues, collection_issues

    issues = build_production_issues(
        farms=farms_out,
        trend=trend,
        loads=payload.get("rows") or [],
        window_end=completed_through,
    )
    issues.extend(collection_issues(_collection_rows(), today=today))

    return {
        "as_of": today.isoformat(),
        "completed_through": completed_through.isoformat(),
        "href": "/milk-quality/collections",
        "farms": farms_out,
        "collection_issues": "missing-weighbridge",
        "issues": issues,
        "bactoscan_chart": _build_quality_chart(
            trend, window_end=completed_through, key="bactoscan"
        ),
        "scc_days": _build_quality_chart(
            trend, window_end=completed_through, key="scc"
        ),
        "milk_temp_days": _build_quality_chart(
            trend, window_end=completed_through, key="temp_c", days=4, dp=1
        ),
        "ecm_chart": _build_ecm_chart(trend, window_end=completed_through),
    }
