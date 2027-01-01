"""Figures for the lunch-room display.

A farm display cycles that farm only: the production tiles, the fertility
tiles, the cow health tiles, a 3-month milk graph, a 12-month fertility
graph, youngstock, then a 6-month cow health graph. ALH skips youngstock.
The other farms keep it, using the same counts as the Home tiles, kept on
the farm. A dairy calf or a beef animal recorded as BNK stays on ALH.
Youngstock recorded as BNK stay on BNK. Cow health shows the count and
the percentage, with the usual average underneath. Mastitis replaces that
percentage with cases per 100 cows: clinical cases over 12 months divided
by the average number of milking cows, times 100. The 6-month health page
is bars of case counts. The AD display is shared and cycles its own pages.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.ad_plant import heat_balance_chart, reading_dashboard
from services.auth import user_has_permission
from services.conception_report import _rate, get_conception_cube
from services.database import CowEvent, HerdPregRate
from services.event_farms import event_farm, event_farm_in, moved_animals_too
from services.events_common import (
    DEFAULT_DISEASE_EPISODE_GAP_DAYS,
    _animal_identifier,
    _coerce_date,
    _is_cert_or_ofs_death,
    _is_cow_lact,
    _is_tb_death,
    _remember_earliest_service,
    disease_episode_code,
    filter_disease_episode_records,
    youngstock_health_by_farm,
)
from services.farms import FARM_CHART_COLORS, HERD_FARM_OPTIONS
from services.home_tiles import stored_cows_in_milk, stored_herd_summary, stored_production_summary
from services.nml_results import list_nml_results
from services.production_issues import _bactoscan_red, _fat_red, _milk_per_cow_red, _scc_red, _temp_red

logger = logging.getLogger(__name__)

_STATUSES = {"green", "yellow", "red", "purple", "unknown"}
_DASH = "—"
_MILK_NOTE = "7-day average, 30-day average below. Cows in milk is today."
_FERTILITY_NOTE = "Last 30 days, usual rate below."
_HEALTH_NOTE = "Last 30 days, usual rate below."
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_FERTILITY_TILES = (
    ("pregnancy_rate", "pregnancy_rate_avg_120", "Preg rate", "rate"),
    ("heat_detection", "heat_detection_avg_120", "Heat detection", "rate"),
    ("conception_rate", "conception_rate_avg_120", "Conception rate", "whole-pct"),
    ("services", "services_avg_30d_120", "Services", "whole"),
    ("days_to_first_service", "days_to_first_service_avg_120", "Days to first service", "whole"),
    ("days_open", "days_open_avg_120", "Days open", "whole"),
    ("in_calf_100", "in_calf_100_avg_120", "100 day in calf", "whole-pct"),
    ("not_in_calf_200", "not_in_calf_200_avg_120", "200 day not in calf", "whole-pct"),
)
_COW_TILES = (
    ("mortality", "Mortality"),
    ("certs", "Certs"),
    ("mastitis", "Mastitis"),
    ("lameness", "Lameness"),
    ("metritis", "Metritis"),
    ("pneumonia", "Pneumonia"),
    ("da", "Displaced abomasum"),
    ("milk_fever", "Milk fever"),
    ("foot_trim", "Foot trim"),
)
_YOUNG_TILES = (("mortality", "Mortality"), ("pneumonia", "Pneumonia"))


def farm_display_payload(db: Session, user, farm: str) -> dict[str, Any]:
    """Pages for one farm. Other farms' figures are left out."""
    code = str(farm or "").upper()
    if code not in HERD_FARM_OPTIONS:
        raise KeyError(code)
    payload: dict[str, Any] = {
        "farm": code,
        "color": _farm_color(code),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "boards": [],
    }
    # Display on its own opens the same farm cycle. Milk Quality and Events
    # still choose the pages when Display is not ticked.
    show_display = user_has_permission(user, "perm_display")
    milk = user_has_permission(user, "perm_milk_quality") or show_display
    events = user_has_permission(user, "perm_events") or show_display
    if milk:
        payload["boards"].append("production")
        payload["production"] = _page(_production_page, db, code)
    if events:
        payload["boards"].append("fertility")
        payload["fertility"] = _page(_fertility_page, db, code)
        payload["boards"].append("cows")
        payload["cows"] = _page(_cows_page, db, code)
    if milk:
        payload["boards"].append("milk_trend")
        payload["milk_trend"] = _page(_milk_trend_page, db, code)
    if events:
        payload["boards"].append("fertility_trend")
        payload["fertility_trend"] = _page(_fertility_trend_page, db, code)
        if code != "ALH":
            payload["boards"].append("youngstock")
            payload["youngstock"] = _page(_youngstock_page, db, code)
        payload["boards"].append("health_trend")
        payload["health_trend"] = _page(_health_trend_page, db, code)
    return payload


def ad_display_payload(db: Session, user) -> dict[str, Any]:
    """Shared AD pages. This is not split by farm."""
    payload: dict[str, Any] = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "boards": [],
    }
    if not user_has_permission(user, "perm_ad"):
        return payload
    loaded = _load(_ad_pages, db)
    if not isinstance(loaded, dict) or loaded.get("error"):
        payload["boards"] = ["summary", "limits"]
        payload["summary"] = {"error": True}
        payload["limits"] = {"error": True}
        return payload
    payload.update(loaded)
    return payload


def _load(build, db: Session, *args):
    try:
        return build(db, *args)
    except Exception:
        logger.exception("Room display board failed")
        return {"error": True}


def _page(build, db: Session, code: str) -> dict[str, Any]:
    loaded = _load(build, db, code)
    if not isinstance(loaded, dict) or loaded.get("error"):
        return {"error": True}
    return loaded


def _production_page(db: Session, code: str) -> dict[str, Any]:
    production = stored_production_summary(db)
    cows = stored_cows_in_milk(db)
    milk = _farm_row(production.get("farms"), code)
    cow = _farm_row(cows.get("farms"), code)
    recent = milk.get("d7") if isinstance(milk.get("d7"), dict) else {}
    baseline = milk.get("d30") if isinstance(milk.get("d30"), dict) else {}
    bacto_days = _chart_series(production, "bactoscan_chart", code)
    scc_days = _chart_series(production, "scc_days", code)
    temp_days = _chart_series(production, "milk_temp_days", code)
    specs = (
        ("milk_per_cow", "Milk / cow", recent.get("milk_per_cow"), baseline.get("milk_per_cow"), 1),
        ("cows_in_milk", "Cows in milk", cow.get("today"), cow.get("d30"), 0),
        ("milk_per_day", "Milk / day", recent.get("milk_per_day"), baseline.get("milk_per_day"), 0),
        ("ave_days_in_milk", "Ave days in milk", recent.get("ave_days_in_milk"), baseline.get("ave_days_in_milk"), 0),
        ("butterfat_pct", "Fat %", recent.get("butterfat_pct"), baseline.get("butterfat_pct"), 2),
        ("protein_pct", "Protein %", recent.get("protein_pct"), baseline.get("protein_pct"), 2),
        ("bactoscan", "BactoScan", recent.get("bactoscan"), baseline.get("bactoscan"), 0),
        ("scc", "SCC", recent.get("scc"), baseline.get("scc"), 0),
        ("milk_temp", "Milk temp", recent.get("milk_temp"), baseline.get("milk_temp"), 1),
    )
    metrics = []
    for key, label, value, compare, places in specs:
        shown = _fmt_dp(value, places) if places else _fmt_int(value)
        other = _fmt_dp(compare, places) if places else _fmt_int(compare)
        metrics.append(
            _metric(
                label,
                shown,
                other,
                _production_status(key, value, compare, bacto_days, temp_days, scc_days),
            )
        )
    return {"title": "Production", "note": _MILK_NOTE, "metrics": metrics}


def _fertility_page(db: Session, code: str) -> dict[str, Any]:
    summary = stored_herd_summary(db)
    row = _farm_row(summary.get("farms"), code)
    metrics = []
    for key, compare_key, label, kind in _FERTILITY_TILES:
        suffix = "%" if kind in {"rate", "whole-pct"} else ""
        metrics.append(
            _metric(
                label,
                _fmt_fertility(row.get(key), kind) + ("" if _fmt_fertility(row.get(key), kind) == _DASH else suffix),
                _fmt_fertility(row.get(compare_key), kind) + ("" if _fmt_fertility(row.get(compare_key), kind) == _DASH else suffix),
                _status(row.get(f"{key}_status")),
            )
        )
    return {"title": "Fertility", "note": _FERTILITY_NOTE, "metrics": metrics}


def _cows_page(db: Session, code: str) -> dict[str, Any]:
    summary = stored_herd_summary(db)
    return {
        "title": "Cow health",
        "note": _HEALTH_NOTE,
        "metrics": _health_metrics(
            _farm_row(summary.get("farms"), code), _COW_TILES, percents=True
        ),
    }


def _youngstock_page(db: Session, code: str) -> dict[str, Any]:
    found = youngstock_health_by_farm(db).get(code) or {}
    groups = [
        _young_group("Dairy calves", "0–3 months", found.get("calves")),
        _young_group("Youngstock", "3 months and over", found.get("youngstock")),
    ]
    if isinstance(found.get("beef"), dict):
        groups.append(_young_group("Beef", "All ages", found.get("beef")))
    return {"title": "Youngstock", "note": _HEALTH_NOTE, "groups": groups}


def _milk_trend_page(db: Session, code: str) -> dict[str, Any]:
    end = dt.date.today() - dt.timedelta(days=1)
    start = end - dt.timedelta(days=91)
    payload = list_nml_results(farms=[code], date_from=start, date_to=end)
    points = (payload.get("trend") or {}).get(code) or []
    return {
        "title": "Last 3 months",
        "note": "Cows in milk, milk per cow, SCC, and BactoScan.",
        "charts": [
            _series_chart("Cows in milk", points, "cows_in_milk", 0),
            _series_chart("Milk / cow", points, "litres_per_cow", 1),
            _series_chart("SCC", points, "scc", 0),
            _series_chart("BactoScan", points, "bactoscan", 0),
        ],
    }


def _fertility_trend_page(db: Session, code: str) -> dict[str, Any]:
    today = dt.date.today()
    start = _add_months(_month_start(today), -11)
    window_start = today - dt.timedelta(days=365)
    preg_rows = db.scalars(
        select(HerdPregRate)
        .where(HerdPregRate.farm == code)
        .where(HerdPregRate.window_date >= window_start)
        .where(HerdPregRate.window_date <= today)
        .order_by(HerdPregRate.window_date)
    ).all()
    pregnancy = []
    heat = []
    for row in preg_rows:
        label = _day_label(row.window_date)
        if row.preg_eligible and row.pregnancy_pct is not None:
            pregnancy.append(_point(label, row.pregnancy_pct))
        if row.heat_detection_pct is not None:
            heat.append(_point(label, row.heat_detection_pct))
    months = _month_range(start, 12)
    cube = get_conception_cube(db).get("month") or {}
    conception = []
    for month in months:
        counts = cube.get((code, "cows", _month_key(month)))
        conception.append(_point(_month_label(month), None if counts is None else _rate(counts)))
    return {
        "title": "Last 12 months",
        "note": "Pregnancy rate, heat detection, conception rate, and days to first service.",
        "charts": [
            {"label": "Preg rate", "suffix": "%", "points": pregnancy},
            {"label": "Heat detection", "suffix": "%", "points": heat},
            {"label": "Conception rate", "suffix": "%", "points": conception},
            {"label": "Days to first service", "points": _first_service_points(db, code, start, today, months)},
        ],
    }


def _health_trend_page(db: Session, code: str) -> dict[str, Any]:
    today = dt.date.today()
    months = _month_range(_add_months(_month_start(today), -5), 6)
    counts = _cow_health_months(db, code, months[0], today)
    charts = []
    for key, label in (
        ("mortality", "Mortality"),
        ("certs", "Certs"),
        ("mastitis", "Mastitis"),
        ("lameness", "Lameness"),
    ):
        charts.append(
            {
                "label": label,
                "points": [_point(_month_label(month), counts[key].get(_month_key(month), 0)) for month in months],
            }
        )
    return {
        "title": "Health, last 6 months",
        "note": "Cow mortality, certs, mastitis, and lameness.",
        "chart": "bar",
        "charts": charts,
    }


def _young_group(label: str, detail: str, row: Any) -> dict[str, Any]:
    return {
        "label": label,
        "detail": detail,
        "metrics": _health_metrics(row if isinstance(row, dict) else {}, _YOUNG_TILES),
    }


def _farm_row(rows: Any, code: str) -> dict:
    for row in rows or []:
        if isinstance(row, dict) and str(row.get("farm") or "").upper() == code:
            return row
    return {}


def _ad_pages(db: Session) -> dict[str, Any]:
    board = _ad_board(db)
    return {
        "boards": ["summary", "limits"],
        "summary": {
            "title": "AD plant",
            "note": "Latest day with a figure.",
            "gas_yield": board["gas_yield"],
            "plant_efficiency": board["plant_efficiency"],
            "feed_cost": board["feed_cost"],
        },
        "limits": {
            "title": "Outside limits",
            "note": "",
            "label": board["outside"]["label"],
            "tiles": board["outside"]["tiles"],
        },
    }


def _health_metrics(row: dict | None, tiles: tuple, *, percents: bool = False) -> list[dict[str, str]]:
    """Count, with the usual average underneath.

    Cow health also shows the percentage of the current herd beside the
    count, and the usual average as a count and a percentage. Mastitis
    keeps the case count and shows cases per 100 cows instead of that
    percentage. Youngstock stays a count.
    """
    source = row or {}
    metrics = []
    for key, label in tiles:
        metric = _metric(
            label,
            _fmt_int(source.get(key)),
            _fmt_int(source.get(f"{key}_avg_30d_120")),
            _status(source.get(f"{key}_status")),
        )
        if percents and key == "mastitis":
            metric["percent"] = _fmt_cases_per_100(source.get("mastitis_per_100"))
            metric["percent_unit"] = "cases per 100 cows"
        elif percents:
            metric["percent"] = _fmt_health_pct(source.get(f"{key}_pct"))
            metric["compare_percent"] = _fmt_health_pct(source.get(f"{key}_avg_30d_120_pct"))
        metrics.append(metric)
    return metrics


def _production_status(key, value, compare, bacto_days, temp_days, scc_days=None) -> str:
    if key == "milk_per_cow" and _milk_per_cow_red(value, compare):
        return "red"
    if key == "scc" and _scc_red(value, compare, scc_days):
        return "red"
    if key == "butterfat_pct" and _fat_red(value):
        return "red"
    if key == "bactoscan" and _bactoscan_red(value, bacto_days):
        return "red"
    if key == "milk_temp" and _temp_red(temp_days):
        return "red"
    return "unknown"


def _chart_series(summary: dict, key: str, code: str) -> list[float | None]:
    chart = summary.get(key) if isinstance(summary, dict) else None
    series = chart.get("series") if isinstance(chart, dict) else None
    values = series.get(code) if isinstance(series, dict) else None
    if not isinstance(values, list):
        return []
    return [None if item is None else _number(item) for item in values]


def _series_chart(label: str, points: list, key: str, places: int) -> dict[str, Any]:
    plotted = []
    for point in points:
        if not isinstance(point, dict):
            continue
        number = _number(point.get(key))
        if number is None:
            continue
        if places:
            number = float(Decimal(str(number)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        else:
            number = int(Decimal(str(number)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        plotted.append(_point(_day_label(point.get("date")), number))
    return {"label": label, "points": plotted}


def _first_service_points(db: Session, code: str, start: dt.date, today: dt.date, months: list[dt.date]):
    rows = db.execute(
        select(
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.lact,
            CowEvent.dim,
            CowEvent.event_date,
            event_farm(db),
        )
        .where(moved_animals_too(db, CowEvent, [code]))
        .where(CowEvent.event == "BRED")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date <= today)
        .where(CowEvent.lact >= 1)
    ).all()
    earliest: dict[tuple, tuple] = {}
    service_farms: dict[tuple, str] = {}
    for file_farm, cow_id, etag, lact, dim, event_date, farm in rows:
        day = _coerce_date(event_date)
        animal = _animal_identifier(cow_id, etag)
        if not isinstance(day, dt.date) or animal is None or not lact or lact < 1:
            continue
        key = (file_farm, animal, lact)
        service_farms[(key, day)] = farm
        _remember_earliest_service(earliest, key, day, dim)
    buckets: dict[str, list[float]] = {}
    for key, (day, dim) in earliest.items():
        if service_farms[(key, day)] != code or day < start or day > today or dim is None:
            continue
        try:
            number = float(dim)
        except (TypeError, ValueError):
            continue
        if number != number:
            continue
        buckets.setdefault(_month_key(day), []).append(number)
    points = []
    for month in months:
        dims = buckets.get(_month_key(month)) or []
        value = int(round(sum(dims) / len(dims))) if dims else None
        points.append(_point(_month_label(month), value))
    return points


def _cow_health_months(db: Session, code: str, start: dt.date, today: dt.date) -> dict[str, dict[str, int]]:
    counts = {key: {} for key in ("mortality", "certs", "mastitis", "lameness")}
    lookback = start - dt.timedelta(days=DEFAULT_DISEASE_EPISODE_GAP_DAYS)
    deaths = db.execute(
        select(CowEvent.lact, CowEvent.remark, CowEvent.dest, CowEvent.event_date)
        .where(event_farm_in(db, [code]))
        .where(CowEvent.event == "DIED")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= start)
        .where(CowEvent.event_date <= today)
    ).all()
    for lact, remark, dest, event_date in deaths:
        day = _coerce_date(event_date)
        if not isinstance(day, dt.date) or not _is_cow_lact(lact):
            continue
        if _is_cert_or_ofs_death(remark, dest):
            _add_month(counts["certs"], day)
        elif not _is_tb_death(remark):
            _add_month(counts["mortality"], day)
    disease_rows = db.execute(
        select(
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.farm,
            CowEvent.lact,
            event_farm(db),
        )
        .where(moved_animals_too(db, CowEvent, [code]))
        .where(CowEvent.event.in_(("MAST", "LAME")))
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= lookback)
        .where(CowEvent.event_date <= today)
    ).all()
    kept = filter_disease_episode_records(
        [
            {
                "cow_id": cow_id,
                "etag": etag,
                "event": event,
                "event_date": event_date,
                "farm": farm,
                "file_farm": file_farm,
                "lact": lact,
            }
            for cow_id, etag, event, event_date, file_farm, lact, farm in disease_rows
        ]
    )
    for record in kept:
        day = _coerce_date(record.get("event_date"))
        if record.get("farm") != code:
            continue
        if not isinstance(day, dt.date) or day < start or not _is_cow_lact(record.get("lact")):
            continue
        code_name = disease_episode_code(record.get("event"))
        if code_name == "MAST":
            _add_month(counts["mastitis"], day)
        elif code_name == "LAME":
            _add_month(counts["lameness"], day)
    return counts


def _add_month(bucket: dict[str, int], day: dt.date) -> None:
    key = _month_key(day)
    bucket[key] = bucket.get(key, 0) + 1


def _point(label: str, value: Any) -> dict[str, Any]:
    number = _number(value)
    return {"label": label, "value": None if number is None else number}


def _month_start(day: dt.date) -> dt.date:
    return dt.date(day.year, day.month, 1)


def _add_months(day: dt.date, count: int) -> dt.date:
    month = day.month - 1 + count
    year = day.year + month // 12
    month = month % 12 + 1
    return dt.date(year, month, 1)


def _month_range(start: dt.date, count: int) -> list[dt.date]:
    return [_add_months(start, offset) for offset in range(count)]


def _month_key(day: dt.date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _month_label(day: dt.date) -> str:
    return f"{_MONTHS[day.month - 1]} {str(day.year)[-2:]}"


def _day_label(value: Any) -> str:
    if isinstance(value, dt.datetime):
        day = value.date()
    elif isinstance(value, dt.date):
        day = value
    else:
        try:
            day = dt.date.fromisoformat(str(value)[:10])
        except ValueError:
            return str(value or "")
    return f"{day.day} {_MONTHS[day.month - 1]}"


def _fmt_fertility(value: Any, kind: str) -> str:
    if kind == "rate":
        number = _number(value)
        if number is None:
            return _DASH
        rounded = Decimal(str(number)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return f"{rounded:.2f}".rstrip("0").rstrip(".")
    return _fmt_int(value)


def _ad_board(db: Session) -> dict[str, Any]:
    heat = heat_balance_chart(db)
    board = reading_dashboard(db)
    summary = heat.get("summary") if isinstance(heat.get("summary"), dict) else {}
    tiles = []
    for tile in board.get("tiles") or []:
        if not isinstance(tile, dict):
            continue
        tone = tile.get("tone")
        tiles.append(
            {
                "key": str(tile.get("key") or ""),
                "code": str(tile.get("code") or ""),
                "label": str(tile.get("label") or ""),
                "figure": str(tile.get("figure") or _DASH),
                "unit": str(tile.get("unit") or ""),
                "note": str(tile.get("note") or ""),
                "tone": tone if tone in {"above", "below"} else "above",
            }
        )
    return {
        "gas_yield": _ad_figure(summary.get("gas_yield"), label="Gas yield", unit="m³/day"),
        "plant_efficiency": _ad_figure(
            summary.get("plant_efficiency"), label="Plant efficiency", unit="% used"
        ),
        "feed_cost": _ad_figure(summary.get("feed_cost"), label="Feed cost", prefix="£", unit=""),
        "outside": {
            "label": str(board.get("label") or ""),
            "tiles": tiles,
        },
    }


def _metric(label: str, value: str, compare: str, status: str) -> dict[str, str]:
    return {
        "label": label,
        "value": value,
        "compare": compare,
        "status": _status(status),
    }


def _ad_figure(tile: Any, *, label: str, prefix: str = "", unit: str = "") -> dict[str, str]:
    source = tile if isinstance(tile, dict) else {}
    raw = source.get("value")
    if raw in (None, ""):
        value = _DASH
    else:
        value = f"{prefix}{raw}"
    return {
        "label": label,
        "value": value,
        "unit": unit,
        "day": str(source.get("day") or ""),
    }


def _status(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in _STATUSES else "unknown"


def _farm_color(code: str) -> str:
    color = FARM_CHART_COLORS.get(code) or ""
    if len(color) == 7 and color.startswith("#") and all(ch in "0123456789abcdefABCDEF" for ch in color[1:]):
        return color
    return ""


def _number(value: Any) -> float | None:
    if value is None or value is False or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _fmt_health_number(value: Any) -> str | None:
    """One decimal. A whole number drops the decimal. Missing stays unset."""
    number = _number(value)
    if number is None:
        return None
    quant = Decimal(str(number)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if quant == quant.to_integral_value():
        return str(int(quant))
    return str(quant)


def _fmt_health_pct(value: Any) -> str:
    """One decimal, matching the Home BOTH percentage. A whole number drops the decimal."""
    text = _fmt_health_number(value)
    if text is None:
        return _DASH
    return f"{text}%"


def _fmt_cases_per_100(value: Any) -> str:
    """Cases per 100 cows. Same rounding as the percentage, with no % sign."""
    text = _fmt_health_number(value)
    if text is None:
        return _DASH
    return text


def _fmt_int(value: Any) -> str:
    number = _number(value)
    if number is None:
        return _DASH
    rounded = int(Decimal(str(number)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return f"{rounded:,}"


def _fmt_dp(value: Any, places: int) -> str:
    number = _number(value)
    if number is None:
        return _DASH
    quant = Decimal("1").scaleb(-places)
    rounded = Decimal(str(number)).quantize(quant, rounding=ROUND_HALF_UP)
    return f"{rounded:,.{places}f}"
