"""Cost per litre of milk from milkers and dry cow feed.

Every tile uses yesterday. Feed cost is that day's pen cost for Milkers,
Dry Cows, Close Up, and Far Off, using the same headings as Feed %'s and
Dry Matter Intake. Youngstock, in-calf heifers, bulling heifers, and other
groups are left out. Cows, fresh kg, and DM kg are that day's figures from
the same pens. Litres are that day's milk, weighbridge when present,
otherwise the tanker ticket. A farm with no figures for yesterday stays
blank. A missing cow, fresh, or DM figure stays blank. The tile turns red when yesterday's litres, or yesterday's cost per
litre, is more than 10% away from the day before. No previous day leaves
the tile as it is. The chart is the last 30 days ending yesterday, one
line per farm.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import FeedDmiRecord, NmlMilkResult
from services.farms import HERD_FARM_OPTIONS
from services.feed_import import _dmi_group_for_pen, _dmi_rations_by_pen, _fmt_when, uk_today
from services.feed_rations import farm_code_from_pen
from services.nml_results import _load_weight

# Dry cow feed includes Close Up and Far Off. Those cows are dry.
COST_GROUPS = frozenset({"milkers", "dry-cows", "close-up", "far-off"})
MILKER_GROUP = "milkers"
# More than this share away from the day before turns the tile red.
DAY_CHANGE_LIMIT = 0.10
CHART_DAYS = 30
# Rolling average on the milk graph uses 6-day and 7-day windows.
CHART_LOOKBACK_DAYS = 6


def cost_per_litre(feed_cost: float | None, litres: float | None) -> float | None:
    """Feed cost divided by milk litres. A missing or zero litre figure is blank."""
    if feed_cost is None or litres is None:
        return None
    if float(litres) <= 0:
        return None
    return float(feed_cost) / float(litres)


def day_change_is_out(current: float | None, previous: float | None) -> bool:
    """True when current is more than 10% away from previous.

    A missing day, or a previous figure of zero, does not turn the tile red.
    """
    if current is None or previous is None:
        return False
    if float(previous) == 0:
        return False
    delta = abs(float(current) - float(previous))
    limit = DAY_CHANGE_LIMIT * abs(float(previous))
    return delta > limit + 1e-12


def _day_label(day: dt.date | None) -> str | None:
    if day is None:
        return None
    return f"{day.day} {day.strftime('%b')}"


def _through_label(day: dt.date | None) -> str | None:
    if day is None:
        return None
    return f"{day.day} {day.strftime('%B %Y')}"


def _milk_litres_by_farm_day(
    db: Session, *, today: dt.date
) -> dict[str, dict[dt.date, float]]:
    """Daily milk litres by farm, from the load day."""
    rows = db.scalars(
        select(NmlMilkResult).where(NmlMilkResult.sample_date <= today)
    ).all()
    litres: dict[str, dict[dt.date, float]] = {}
    for row in rows:
        farm = (row.farm or "").strip().upper()
        day = row.sample_date
        weight = _load_weight(row)
        if not farm or day is None or weight is None:
            continue
        farm_days = litres.setdefault(farm, {})
        farm_days[day] = farm_days.get(day, 0.0) + float(weight)
    return litres


def _feed_cost_by_scope_day(
    db: Session, *, today: dt.date
) -> tuple[dict[dt.date, float], dict[str, dict[dt.date, float]], dict[str, bool], bool]:
    """Daily milkers-and-dry-cow feed cost for the herd and each farm.

    Also records whether the herd, and each farm, has any milkers pen.
    """
    rations_by_pen = _dmi_rations_by_pen(db)
    records = list(
        db.scalars(
            select(FeedDmiRecord)
            .where(FeedDmiRecord.intake_date <= today)
            .order_by(FeedDmiRecord.intake_date, FeedDmiRecord.id)
        ).all()
    )
    herd_cost: dict[dt.date, float] = {}
    farm_cost: dict[str, dict[dt.date, float]] = {}
    farm_has_milkers = {code: False for code in HERD_FARM_OPTIONS}
    herd_has_milkers = False
    seen_pens: set[tuple[str, str]] = set()
    for record in records:
        pen_name = (record.pen_name or "").strip()
        if not pen_name or record.intake_date is None:
            continue
        group_id = _dmi_group_for_pen(pen_name, rations_by_pen)
        farm_code = farm_code_from_pen(pen_name)
        pen_key = ((record.pen_id or "").strip() or pen_name, farm_code or "")
        if pen_key not in seen_pens:
            seen_pens.add(pen_key)
            if group_id == MILKER_GROUP:
                herd_has_milkers = True
                if farm_code in farm_has_milkers:
                    farm_has_milkers[farm_code] = True
        if record.cost is None or group_id not in COST_GROUPS:
            continue
        day = record.intake_date
        cost = float(record.cost)
        herd_cost[day] = herd_cost.get(day, 0.0) + cost
        if farm_code:
            days = farm_cost.setdefault(farm_code, {})
            days[day] = days.get(day, 0.0) + cost
    return herd_cost, farm_cost, farm_has_milkers, herd_has_milkers


def _add_present(total: float | None, value: float | None) -> float | None:
    if value is None:
        return total
    return float(value) if total is None else total + float(value)


def _blank_if_missing(figures: dict[str, float | None], missing: dict[str, bool]) -> dict[str, float | None]:
    return {
        key: None if missing[key] else figures[key]
        for key in ("cows", "fresh_kg", "dm_kg")
    }


def _pen_figures_on_day(
    db: Session, *, day: dt.date
) -> tuple[dict[str, float | None], dict[str, dict[str, float | None]]]:
    """Yesterday's cows, fresh kg, and DM kg for milkers and dry cows.

    A missing pen figure leaves that total blank.
    """
    rations_by_pen = _dmi_rations_by_pen(db)
    records = list(
        db.scalars(
            select(FeedDmiRecord)
            .where(FeedDmiRecord.intake_date == day)
            .order_by(FeedDmiRecord.id)
        ).all()
    )
    empty = {"cows": None, "fresh_kg": None, "dm_kg": None}
    herd = dict(empty)
    farms = {code: dict(empty) for code in HERD_FARM_OPTIONS}
    herd_missing = {"cows": False, "fresh_kg": False, "dm_kg": False}
    farm_missing = {
        code: {"cows": False, "fresh_kg": False, "dm_kg": False}
        for code in HERD_FARM_OPTIONS
    }
    seen: set[tuple[str, str]] = set()
    for record in records:
        pen_name = (record.pen_name or "").strip()
        if not pen_name:
            continue
        group_id = _dmi_group_for_pen(pen_name, rations_by_pen)
        if group_id not in COST_GROUPS:
            continue
        farm_code = farm_code_from_pen(pen_name) or ""
        pen_key = ((record.pen_id or "").strip() or pen_name, farm_code)
        if pen_key in seen:
            continue
        seen.add(pen_key)
        values = {
            "cows": record.cow_count,
            "fresh_kg": record.total_fresh,
            "dm_kg": record.total_dm,
        }
        for key, value in values.items():
            if value is None:
                herd_missing[key] = True
            else:
                herd[key] = _add_present(herd[key], value)
            if farm_code in farms:
                if value is None:
                    farm_missing[farm_code][key] = True
                else:
                    farms[farm_code][key] = _add_present(farms[farm_code][key], value)
    herd = _blank_if_missing(herd, herd_missing)
    farms = {
        code: _blank_if_missing(figures, farm_missing[code])
        for code, figures in farms.items()
    }
    return herd, farms


def _figures_on_day(
    day: dt.date,
    costs: dict[dt.date, float],
    litres: dict[dt.date, float],
) -> tuple[float | None, float | None, float | None]:
    feed_cost = costs.get(day)
    milk_litres = litres.get(day)
    value = cost_per_litre(feed_cost, milk_litres)
    return feed_cost, milk_litres, value


def _tile(
    *,
    tile_id: str,
    label: str,
    has_milkers: bool,
    costs: dict[dt.date, float],
    litres: dict[dt.date, float],
    yesterday: dt.date,
    day_before: dt.date,
    pen_figures: dict[str, float | None] | None = None,
) -> dict[str, Any]:
    feed_cost = milk_litres = value = None
    previous_value = None
    day = None
    if has_milkers:
        feed_cost, milk_litres, value = _figures_on_day(yesterday, costs, litres)
        _previous_cost, previous_litres, previous_value = _figures_on_day(
            day_before, costs, litres
        )
        if value is not None:
            day = yesterday
    else:
        previous_litres = None
    litres_out = day_change_is_out(milk_litres, previous_litres)
    cost_out = day_change_is_out(value, previous_value)
    tone = "red" if value is not None and (litres_out or cost_out) else "unknown"
    figures = pen_figures or {}
    cows = figures.get("cows") if has_milkers else None
    fresh_kg = figures.get("fresh_kg") if has_milkers else None
    dm_kg = figures.get("dm_kg") if has_milkers else None
    return {
        "id": tile_id,
        "label": label,
        "value": None if value is None else round(value, 3),
        "previous_value": None if previous_value is None else round(previous_value, 3),
        "previous_litres": None if previous_litres is None else round(float(previous_litres), 0),
        "cows": None if cows is None else round(float(cows), 0),
        "fresh_kg": None if fresh_kg is None else round(float(fresh_kg), 0),
        "dm_kg": None if dm_kg is None else round(float(dm_kg), 0),
        "feed_cost": None if feed_cost is None else round(float(feed_cost), 2),
        "litres": None if milk_litres is None else round(float(milk_litres), 0),
        "latest_date": day,
        "latest_label": _day_label(day),
        "fill": 100.0 if value is not None else 0.0,
        "tone": tone,
        "has_milkers": has_milkers,
    }


def feed_cost_per_litre_report(
    db: Session, *, today: dt.date | None = None
) -> dict[str, Any]:
    """One herd tile, then one tile per farm, for yesterday's cost per litre."""
    on_date = today or uk_today()
    yesterday = on_date - dt.timedelta(days=1)
    day_before = on_date - dt.timedelta(days=2)
    milk = _milk_litres_by_farm_day(db, today=on_date)
    herd_cost, farm_cost, farm_has_milkers, herd_has_milkers = _feed_cost_by_scope_day(
        db, today=on_date
    )
    herd_litres: dict[dt.date, float] = {}
    for farm_days in milk.values():
        for day, litres in farm_days.items():
            herd_litres[day] = herd_litres.get(day, 0.0) + float(litres)
    herd_pens, farm_pens = _pen_figures_on_day(db, day=yesterday)

    herd = _tile(
        tile_id="total",
        label="TOTAL MILKERS",
        has_milkers=herd_has_milkers,
        costs=herd_cost,
        litres=herd_litres,
        yesterday=yesterday,
        day_before=day_before,
        pen_figures=herd_pens,
    )
    farms = [
        _tile(
            tile_id=code,
            label=code,
            has_milkers=farm_has_milkers.get(code, False),
            costs=farm_cost.get(code, {}),
            litres=milk.get(code, {}),
            yesterday=yesterday,
            day_before=day_before,
            pen_figures=farm_pens.get(code),
        )
        for code in HERD_FARM_OPTIONS
    ]
    latest_import = db.scalar(select(FeedDmiRecord.import_timestamp).order_by(
        FeedDmiRecord.import_timestamp.desc()
    ).limit(1))
    cost_rows = db.scalar(
        select(FeedDmiRecord.id).where(FeedDmiRecord.cost.is_not(None)).limit(1)
    )
    chart_start = yesterday - dt.timedelta(days=CHART_DAYS - 1)
    lookback_start = chart_start - dt.timedelta(days=CHART_LOOKBACK_DAYS)
    chart_dates = [
        lookback_start + dt.timedelta(days=offset)
        for offset in range((yesterday - lookback_start).days + 1)
    ]
    chart_farms = {}
    for code in HERD_FARM_OPTIONS:
        points = []
        farm_costs = farm_cost.get(code, {})
        farm_litres = milk.get(code, {})
        for day in chart_dates:
            feed_cost, milk_litres, value = _figures_on_day(day, farm_costs, farm_litres)
            points.append(
                {
                    "date": day.isoformat(),
                    "cost_per_l": None if value is None else round(value, 4),
                    "litres": None if milk_litres is None else round(float(milk_litres), 1),
                    "feed_cost": None if feed_cost is None else round(float(feed_cost), 2),
                }
            )
        chart_farms[code] = points
    return {
        "herd": herd,
        "farms": farms,
        "tiles": [herd, *farms],
        "through_label": _through_label(yesterday),
        "latest_import": _fmt_when(latest_import),
        "has_cost": cost_rows is not None,
        "row_count": 1 if cost_rows is not None else 0,
        "chart": {
            "start": chart_start.isoformat(),
            "end": yesterday.isoformat(),
            "dates": [day.isoformat() for day in chart_dates if day >= chart_start],
            "farms": chart_farms,
        },
    }
