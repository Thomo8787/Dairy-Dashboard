"""Query and export NML milk-quality results for Collections.

The page reads a saved copy of the finished table. That copy is rebuilt from
loads, NML, and Müller when a load is entered or changed by hand, and when the
timed NML or Müller job finishes. Opening the page does not run that rebuild.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import logging
import math
import threading
from typing import Any

from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from sqlalchemy import func, select

from services.bactoscan import cap_bactoscan
from services.cows_in_milk import cows_in_milk_for_dates
from services.database import AppSetting, NmlMilkResult, NmlPaymentLoad, get_session
from services.farms import FARMS
from services.muller_collections_import import weighbridge_by_hand

logger = logging.getLogger(__name__)

# One saved table for every farm. The page filters it in memory.
COLLECTIONS_TABLE_KEY = "collections.table"

XLSX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)

_HEADERS = (
    "Farm",
    "Producer Ref",
    "Sample Date",
    "Load",
    "Sample ID",
    "NML",
    "Litres",
    "Weighbridge",
    "Payment",
    "Temp °C",
    "Cows in milk",
    "Butterfat %",
    "Protein %",
    "SCC",
    "BactoScan",
    "FPD",
    "A/B",
    "Urea",
)

_TREND_METRICS = ("butterfat_pct", "protein_pct", "scc", "bactoscan", "urea_pct", "fpd", "temp_c")
_FARM_ORDER = tuple(farm.code for farm in FARMS)


def _normalise_farms(farms: list[str] | None) -> list[str]:
    if not farms:
        return list(_FARM_ORDER)
    selected = {part.strip().upper() for part in farms if part and part.strip()}
    return [code for code in _FARM_ORDER if code in selected] or list(_FARM_ORDER)


def _ab_label(value: bool | None) -> str:
    if value is True:
        return "Pass"
    if value is False:
        return "Fail"
    return ""


def _row_has_volume(row: NmlMilkResult) -> bool:
    return row.litres_load is not None and float(row.litres_load) > 0


def _row_has_quality(row: NmlMilkResult) -> bool:
    return any(
        getattr(row, field) is not None
        for field in ("butterfat_pct", "protein_pct", "scc", "bactoscan", "fpd", "urea_pct")
    )


def _is_nml_matched(row: NmlMilkResult) -> bool:
    """Green tick when this load has volume and lab quality on the same row.

    Older imports sometimes left quality on the load but never set nml_matched.
    An average filled in for a missing lab result stays a red cross.
    """
    if getattr(row, "quality_estimated", False):
        return False
    if bool(row.nml_matched):
        return True
    return _row_has_volume(row) and _row_has_quality(row)


def _nml_status(row: NmlMilkResult, *, today: dt.date | None = None) -> str:
    return "matched" if _is_nml_matched(row) else "unmatched"


def _volume_key(value: Any) -> int | None:
    """Nearest litre, matching the Collections weighbridge tick."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return int(math.floor(number + 0.5))


def _crossed_litre_pairs(rows: list[Any]) -> list[tuple[Any, Any]]:
    """Pairs on one farm and day whose litres are written against each other's weighbridge.

    A row already matching its weighbridge is left out. A row with more than one
    possible partner is left crossed, so an ambiguous day is not rearranged.
    """
    groups: dict[tuple[str, dt.date], list[Any]] = {}
    for row in rows:
        day = getattr(row, "sample_date", None)
        farm = (getattr(row, "farm", None) or "").strip().upper()
        if day is None or not farm:
            continue
        groups.setdefault((farm, day), []).append(row)

    pairs: list[tuple[Any, Any]] = []
    for group in groups.values():
        mismatches: list[Any] = []
        for row in group:
            litres = _volume_key(getattr(row, "litres_load", None))
            bridge = _volume_key(getattr(row, "litres_weighbridge", None))
            if litres is None or bridge is None or litres == bridge:
                continue
            mismatches.append(row)

        partners: dict[int, list[Any]] = {}
        for row in mismatches:
            litres = _volume_key(row.litres_load)
            bridge = _volume_key(row.litres_weighbridge)
            partners[id(row)] = [
                other
                for other in mismatches
                if other is not row
                and _volume_key(other.litres_weighbridge) == litres
                and _volume_key(other.litres_load) == bridge
            ]

        seen: set[tuple[int, int]] = set()
        for row in mismatches:
            options = partners[id(row)]
            if len(options) != 1:
                continue
            other = options[0]
            if len(partners[id(other)]) != 1 or partners[id(other)][0] is not row:
                continue
            key = tuple(sorted((id(row), id(other))))
            if key in seen:
                continue
            seen.add(key)
            pairs.append((row, other))
    return pairs


def swap_crossed_ticket_litres(rows: list[Any]) -> int:
    """Exchange litres_load on each unique crossed pair. Returns rows changed."""
    swapped = 0
    for left, right in _crossed_litre_pairs(rows):
        left.litres_load, right.litres_load = right.litres_load, left.litres_load
        swapped += 2
    return swapped


def _backfill_nml_matched_flags(session: Any) -> int:
    """Persist nml_matched for volume rows that already carry quality."""
    updated = 0
    rows = session.scalars(
        select(NmlMilkResult).where(NmlMilkResult.nml_matched.is_(False))
    ).all()
    for row in rows:
        if getattr(row, "quality_estimated", False):
            continue
        if _row_has_volume(row) and _row_has_quality(row):
            row.nml_matched = True
            updated += 1
    return updated



def _shown_collection_date(row: NmlMilkResult) -> dt.date | None:
    """Date on the Collections row: Müller payment day, or the load day."""
    payment = getattr(row, "payment_date", None)
    if payment is not None:
        return payment
    return row.sample_date


def _visible_sample(row: NmlMilkResult) -> str:
    """Sample number shown on Collections. A repeated sample keeps the same number."""
    shown = str(getattr(row, "shown_sample_id", None) or "").strip()
    if shown:
        return shown
    return str(row.sample_id or "").strip()


def _row_to_dict(row: NmlMilkResult, *, today: dt.date | None = None) -> dict[str, Any]:
    sample_missing = bool(row.sample_missing)
    status = _nml_status(row)
    shown = _shown_collection_date(row)
    return {
        "id": row.id,
        "farm": row.farm or "",
        "producer_ref": row.producer_ref or "",
        "milk_buyer": row.milk_buyer or "",
        "sample_date": shown.isoformat() if shown else "",
        "load_date": row.sample_date.isoformat() if row.sample_date else "",
        "load_number": row.load_number,
        "sample_id": "" if sample_missing else _visible_sample(row),
        "sample_missing": sample_missing,
        "manual_match": bool(getattr(row, "match_parts", None)),
        "weighbridge_by_hand": weighbridge_by_hand(row),
        "litres_load": row.litres_load,
        "litres_weighbridge": row.litres_weighbridge,
        "weighbridge_confirmed": bool(getattr(row, "weighbridge_confirmed", False)),
        "payment_selected": False,
        "cows_in_milk": None,
        "temp_c": None if row.temp_c is None else round(float(row.temp_c), 2),
        "butterfat_pct": row.butterfat_pct,
        "protein_pct": row.protein_pct,
        "scc": row.scc,
        "bactoscan": row.bactoscan,
        "fpd": row.fpd,
        "antibiotic_pass": row.antibiotic_pass,
        "urea_pct": row.urea_pct,
        "report_month": row.report_month or "",
        "source": row.source or "",
        "matched": status == "matched",
        "nml_status": status,
        "quality_estimated": bool(getattr(row, "quality_estimated", False)),
    }


def _load_weight(row: dict[str, Any] | Any) -> float | None:
    """Litres for daily totals and quality weighting.

    Prefer weighbridge when present (matched Müller litres); otherwise tanker ticket.
    """
    getter = row.get if isinstance(row, dict) else lambda key, default=None: getattr(row, key, default)
    for key in ("litres_weighbridge", "litres_load"):
        raw = getter(key)
        if raw is None:
            continue
        try:
            weight = float(raw)
        except (TypeError, ValueError):
            continue
        if weight > 0:
            return weight
    return None


_ESTIMATE_SPECS = (
    ("butterfat_pct", 2, False),
    ("protein_pct", 2, False),
    ("scc", 0, True),
    ("bactoscan", 0, True),
    ("fpd", 0, True),
    ("urea_pct", 3, False),
)
_QUALITY_FIELDS = tuple(field for field, _digits, _as_int in _ESTIMATE_SPECS)


def _has_real_quality(row: Any) -> bool:
    """Lab figures that came from NML, not from an earlier estimate."""
    if getattr(row, "quality_estimated", False):
        return False
    return any(getattr(row, field, None) is not None for field in _QUALITY_FIELDS)


def _average_metric(rows: list[Any], field: str, digits: int, as_int: bool) -> float | int | None:
    """Litre-weighted average. A plain mean is used when none of the loads have litres."""
    weighted = 0.0
    weight = 0.0
    plain: list[float] = []
    for row in rows:
        value = getattr(row, field, None)
        if value is None:
            continue
        number = float(value)
        plain.append(number)
        litres = _load_weight(row)
        if litres is not None:
            weighted += number * litres
            weight += litres
    if weight > 0:
        averaged = weighted / weight
    elif plain:
        averaged = sum(plain) / len(plain)
    else:
        return None
    if as_int:
        return int(math.floor(averaged + 0.5))
    return round(averaged, digits)


def _quality_averages(rows: list[Any]) -> dict[str, float | int | None]:
    return {
        field: _average_metric(rows, field, digits, as_int)
        for field, digits, as_int in _ESTIMATE_SPECS
    }


def fill_missing_nml_quality(rows: list[Any], *, today: dt.date) -> int:
    """Fill lab fields still empty more than 7 days after collection.

    Use the other real loads that day, otherwise the nearest day for that farm
    with a real result. An equal gap before and after uses the earlier day.
    Estimated rows are never the source for another gap. The NML cross stays.
    """
    groups: dict[tuple[str, dt.date], list[Any]] = {}
    for row in rows:
        day = getattr(row, "sample_date", None)
        farm = (getattr(row, "farm", None) or "").strip().upper()
        if day is None or not farm:
            continue
        groups.setdefault((farm, day), []).append(row)

    real_by_day: dict[tuple[str, dt.date], list[Any]] = {}
    real_days: dict[str, list[dt.date]] = {}
    for key, group in groups.items():
        real = [row for row in group if _has_real_quality(row)]
        if not real:
            continue
        real_by_day[key] = real
        real_days.setdefault(key[0], []).append(key[1])

    filled = 0
    for (farm, day), group in groups.items():
        if (today - day).days <= 7:
            continue
        sources = real_by_day.get((farm, day))
        if not sources:
            neighbours = real_days.get(farm) or []
            if not neighbours:
                continue
            nearest = min(neighbours, key=lambda other: (abs((other - day).days), other))
            sources = real_by_day[(farm, nearest)]
        averages = _quality_averages(sources)
        if all(value is None for value in averages.values()):
            continue
        for row in group:
            if getattr(row, "quality_estimated", False) or _has_real_quality(row):
                continue
            wrote = False
            for field, value in averages.items():
                if value is None:
                    continue
                setattr(row, field, value)
                wrote = True
            if not wrote:
                continue
            row.quality_estimated = True
            filled += 1
    return filled


def _weighted_avg(rows: list[Any], metric: str, digits: int = 2) -> float | None:
    total = 0.0
    weight = 0.0
    for row in rows:
        getter = row.get if isinstance(row, dict) else lambda key, default=None: getattr(row, key, default)
        value = getter(metric)
        litres = _load_weight(row)
        if value is None or litres is None:
            continue
        number = float(value)
        if metric == "bactoscan":
            number = cap_bactoscan(number)
        total += number * litres
        weight += litres
    if weight <= 0:
        return None
    return round(total / weight, digits)


def _attach_cows_in_milk(session: Any, rows: list[dict[str, Any]]) -> None:
    """Set cows_in_milk from herd inventory / events (same farm + date on every load)."""
    if not rows:
        return
    farms: set[str] = set()
    dates: set[dt.date] = set()
    parsed: list[tuple[dict[str, Any], str, dt.date | None]] = []
    for row in rows:
        farm = (row.get("farm") or "").strip().upper()
        day: dt.date | None = None
        raw_date = row.get("sample_date") or ""
        if isinstance(raw_date, dt.date):
            day = raw_date
        else:
            try:
                day = dt.date.fromisoformat(str(raw_date)[:10])
            except ValueError:
                day = None
        parsed.append((row, farm, day))
        if farm and day is not None:
            farms.add(farm)
            dates.add(day)
    counts = cows_in_milk_for_dates(session, farms, dates)
    for row, farm, day in parsed:
        if not farm or day is None:
            row["cows_in_milk"] = None
            continue
        row["cows_in_milk"] = counts.get((farm, day))


def _build_trend(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    buckets: dict[tuple[str, str], dict[str, list[tuple[float, float]]]] = {}
    day_litres: dict[tuple[str, str], float] = {}
    day_cows: dict[tuple[str, str], int] = {}
    day_collections: dict[tuple[str, str], int] = {}
    for row in rows:
        farm = row["farm"] or "?"
        date = row["sample_date"]
        if not date:
            continue
        key = (farm, date)
        litres = _load_weight(row)
        if litres:
            day_litres[key] = day_litres.get(key, 0.0) + litres
            day_collections[key] = day_collections.get(key, 0) + 1
        cows = row.get("cows_in_milk")
        if cows is not None:
            try:
                day_cows[key] = int(cows)
            except (TypeError, ValueError):
                pass
        if litres is None:
            continue
        bucket = buckets.setdefault(key, {m: [] for m in _TREND_METRICS})
        for metric in _TREND_METRICS:
            value = row.get(metric)
            if value is not None:
                bucket[metric].append((float(value), litres))

    trend: dict[str, list[dict[str, Any]]] = {}
    for (farm, date), metrics in buckets.items():
        litres = round(day_litres.get((farm, date), 0.0), 0)
        cows = day_cows.get((farm, date))
        point: dict[str, Any] = {
            "date": date,
            "litres": litres or None,
            "volume_litres": litres or None,
            "cows_in_milk": cows,
            "collection_count": day_collections.get((farm, date), 0),
        }
        if litres and cows and cows > 0:
            point["litres_per_cow"] = round(float(litres) / cows, 2)
        else:
            point["litres_per_cow"] = None
        for metric in _TREND_METRICS:
            pairs = metrics[metric]
            if not pairs:
                point[metric] = None
                continue
            total = sum(value * weight for value, weight in pairs)
            weight = sum(weight for _value, weight in pairs)
            point[metric] = round(total / weight, 3) if weight else None
        trend.setdefault(farm, []).append(point)
    for points in trend.values():
        points.sort(key=lambda item: item["date"])
    return trend


def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    latest = max((r["sample_date"] for r in rows if r["sample_date"]), default="")
    fails = sum(1 for r in rows if r.get("antibiotic_pass") is False)
    litres: list[float] = []
    weighbridge: list[float] = []
    missing_litres = 0.0
    missing_loads = 0
    for row in rows:
        load = _number(row.get("litres_load"))
        if load is not None:
            litres.append(load)
        bridge = _number(row.get("litres_weighbridge"))
        if bridge is None or bridge <= 0:
            missing_loads += 1
            if load is not None:
                missing_litres += load
        else:
            weighbridge.append(bridge)
    total_litres = round(sum(litres), 0) if litres else None
    total_weighbridge = round(sum(weighbridge), 0) if weighbridge else 0
    missing_weighbridge = round(missing_litres, 0)
    return {
        "count": len(rows),
        "latest_sample_date": latest,
        "avg_butterfat_pct": _weighted_avg(rows, "butterfat_pct"),
        "avg_protein_pct": _weighted_avg(rows, "protein_pct"),
        "avg_scc": _weighted_avg(rows, "scc"),
        "avg_bactoscan": _weighted_avg(rows, "bactoscan"),
        "avg_urea_pct": _weighted_avg(rows, "urea_pct", 3),
        "avg_temp_c": _weighted_avg(rows, "temp_c", 2),
        "antibiotic_fails": fails,
        "total_litres": total_litres,
        "total_weighbridge": total_weighbridge,
        "missing_weighbridge": missing_weighbridge,
        "estimated_weighbridge": total_weighbridge + missing_weighbridge,
        "weighbridge_matched": len(rows) - missing_loads,
        "weighbridge_unmatched": missing_loads,
        "missing_sample_count": sum(1 for r in rows if r.get("sample_missing")),
        "matched_count": sum(1 for r in rows if r.get("matched")),
        "nml_unmatched_count": sum(1 for r in rows if not r.get("matched")),
    }


def _in_result_window(row: Any, date_from: dt.date | None, date_to: dt.date | None) -> bool:
    day = getattr(row, "sample_date", None)
    if day is None:
        return date_from is None and date_to is None
    if date_from is not None and day < date_from:
        return False
    if date_to is not None and day > date_to:
        return False
    return True


def _attach_payment_flags(
    session,
    stored: list[NmlMilkResult],
    rows: list[dict[str, Any]],
    farms: list[str],
    date_from: dt.date | None,
    date_to: dt.date | None,
) -> None:
    """Mark loads Müller selected for payment. Match is producer, date, and sample."""
    from services.nml_pdf import normalize_sample_id

    query = select(
        NmlPaymentLoad.producer_ref,
        NmlPaymentLoad.sample_date,
        NmlPaymentLoad.sample_id,
    ).where(NmlPaymentLoad.farm.in_(farms))
    if date_from is not None:
        query = query.where(NmlPaymentLoad.sample_date >= date_from)
    if date_to is not None:
        query = query.where(NmlPaymentLoad.sample_date <= date_to)
    keys = {
        ((producer or "").strip(), day, normalize_sample_id(sample_id))
        for producer, day, sample_id in session.execute(query).all()
    }
    for source, row in zip(stored, rows):
        if row.get("sample_missing") or source.sample_date is None:
            continue
        key = (
            (source.producer_ref or "").strip(),
            source.sample_date,
            normalize_sample_id(source.sample_id),
        )
        row["payment_selected"] = key in keys


def _assemble_collection_rows() -> list[dict[str, Any]]:
    """Build the finished table from loads, NML, and Müller.

    Matching is the same work the page used to do on every open.
    """
    from services.nml_import import rematch_orphan_nml_results

    # Link any lab-only NML rows onto farm tickets that were saved without sample numbers.
    # Never let rematch failures throw away the rest of the table.
    try:
        rematch_orphan_nml_results()
    except Exception:
        logger.exception("NML orphan rematch failed while saving Collections")
    selected_farms = _normalise_farms(None)
    with get_session() as session:
        _backfill_nml_matched_flags(session)
        history = list(session.scalars(select(NmlMilkResult)).all())
        swap_crossed_ticket_litres(history)
        fill_missing_nml_quality(history, today=dt.date.today())
        history.sort(key=lambda row: row.sample_id or "", reverse=True)
        history.sort(key=lambda row: row.load_number if row.load_number is not None else 10**9)
        history.sort(
            key=lambda row: _shown_collection_date(row) or dt.date.min,
            reverse=True,
        )
        rows = [_row_to_dict(row, today=dt.date.today()) for row in history]
        _attach_payment_flags(session, history, rows, selected_farms, None, None)
        _attach_cows_in_milk(session, rows)
    return rows


def _read_collections_table() -> list[dict[str, Any]] | None:
    """Return the saved rows, or None when nothing has been saved yet."""
    with get_session() as session:
        stored = session.scalar(select(AppSetting).where(AppSetting.key == COLLECTIONS_TABLE_KEY))
        raw = stored.value if stored is not None else None
    if raw is None or not str(raw).strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.exception("Saved Collections table could not be read")
        return None
    if not isinstance(parsed, dict):
        return None
    rows = parsed.get("rows")
    if not isinstance(rows, list):
        return None
    return [row for row in rows if isinstance(row, dict)]


def _stored_build_started(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return ""
    if not isinstance(parsed, dict):
        return ""
    return str(parsed.get("built_from") or "")


def _write_collections_table(
    rows: list[dict[str, Any]],
    built_from: dt.datetime | None = None,
) -> bool:
    """Store the table. A build that started before the stored one is dropped.

    Returns False when a newer build is already stored.
    """
    now = dt.datetime.now(dt.timezone.utc)
    started = (built_from or now).isoformat()
    text = json.dumps({"rows": rows, "saved_at": now.isoformat(), "built_from": started})
    with get_session() as session:
        stored = session.scalar(
            select(AppSetting)
            .where(AppSetting.key == COLLECTIONS_TABLE_KEY)
            .with_for_update()
        )
        if stored is None:
            session.add(AppSetting(key=COLLECTIONS_TABLE_KEY, value=text, updated_at=now))
            return True
        if built_from is not None and _stored_build_started(stored.value) > started:
            return False
        stored.value = text
        stored.updated_at = now
    return True


# Builds in this process run one at a time, so each one reads the rows the
# previous one committed. Builds in other processes (the Müller job) are
# ordered by when they started reading.
_TABLE_BUILD_LOCK = threading.Lock()


def save_collections_table() -> int:
    """Rebuild the finished Collections table and store it. Returns the row count."""
    with _TABLE_BUILD_LOCK:
        started = dt.datetime.now(dt.timezone.utc)
        rows = _assemble_collection_rows()
        written = _write_collections_table(rows, built_from=started)
    if written:
        logger.info("Saved Collections table (%s rows)", len(rows))
    else:
        logger.info("Skipped an older Collections table build (%s rows)", len(rows))
    return len(rows)


def collections_table_built_from() -> str:
    """When the stored table's build started reading rows (ISO text), or ''."""
    with get_session() as session:
        stored = session.scalar(select(AppSetting).where(AppSetting.key == COLLECTIONS_TABLE_KEY))
        return _stored_build_started(stored.value if stored is not None else None)


def clear_collections_table() -> None:
    """Drop the saved table so the next page open rebuilds it."""
    with get_session() as session:
        stored = session.scalar(select(AppSetting).where(AppSetting.key == COLLECTIONS_TABLE_KEY))
        if stored is not None:
            session.delete(stored)


def repair_split_collections() -> dict[str, int]:
    """Join split litres and quality rows already in the database, then rebuild the table.

    One press is enough. Pressing it again joins nothing. Startup does not call this.
    """
    from services.nml_import import join_split_quality_rows

    joined = join_split_quality_rows()
    saved = save_collections_table()
    logger.info("Repaired split collections (%s joined, %s rows saved)", joined, saved)
    return {"rows_joined": joined, "rows": saved}


def _saved_row_in_window(
    row: dict[str, Any],
    date_from: dt.date | None,
    date_to: dt.date | None,
) -> bool:
    raw = row.get("sample_date") or ""
    if not raw:
        return date_from is None and date_to is None
    try:
        day = dt.date.fromisoformat(str(raw)[:10])
    except ValueError:
        return False
    if date_from is not None and day < date_from:
        return False
    if date_to is not None and day > date_to:
        return False
    return True


def list_nml_results(
    *,
    farms: list[str] | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
) -> dict[str, Any]:
    """Collections rows for the page, from the saved table.

    A missing save is built once so the first open after deploy still has rows.
    Later opens only read that save.
    """
    selected = {(farm or "").strip().upper() for farm in _normalise_farms(farms)}
    saved = _read_collections_table()
    if saved is None:
        save_collections_table()
        saved = _read_collections_table() or []
    rows = [
        row
        for row in saved
        if (row.get("farm") or "").strip().upper() in selected
        and _saved_row_in_window(row, date_from, date_to)
    ]
    return {
        "rows": rows,
        "total": len(rows),
        "summary": _summary(rows),
        "trend": _build_trend(rows),
        "unmatched_nml": [],
        "orphans_merged": 0,
    }


def nml_status() -> dict[str, Any]:
    with get_session() as session:
        row_count = session.scalar(select(func.count()).select_from(NmlMilkResult)) or 0
        latest_import = session.scalar(select(func.max(NmlMilkResult.imported_at)))
        earliest_sample = session.scalar(select(func.min(NmlMilkResult.sample_date)))
        latest_sample = session.scalar(select(func.max(NmlMilkResult.sample_date)))
        rows_by_farm = {
            farm: count
            for farm, count in session.execute(
                select(NmlMilkResult.farm, func.count()).group_by(NmlMilkResult.farm)
            ).all()
        }
    return {
        "row_count": row_count,
        "rows_by_farm": rows_by_farm,
        "latest_import": latest_import.isoformat() if latest_import else None,
        "earliest_sample_date": earliest_sample.isoformat() if earliest_sample else None,
        "latest_sample_date": latest_sample.isoformat() if latest_sample else None,
    }


def _nml_export_label(row: dict[str, Any]) -> str:
    status = row.get("nml_status") or ("matched" if row.get("matched") else "pending")
    if status == "matched":
        return "Matched"
    return "Unmatched"


def _export_cells(row: dict[str, Any]) -> list[Any]:
    return [
        row.get("farm", ""),
        row.get("producer_ref", ""),
        row.get("sample_date", ""),
        row.get("load_number"),
        row.get("sample_id", ""),
        _nml_export_label(row),
        row.get("litres_load"),
        row.get("litres_weighbridge"),
        "Yes" if row.get("payment_selected") else "",
        row.get("temp_c"),
        row.get("cows_in_milk"),
        row.get("butterfat_pct"),
        row.get("protein_pct"),
        row.get("scc"),
        row.get("bactoscan"),
        row.get("fpd"),
        _ab_label(row.get("antibiotic_pass")),
        row.get("urea_pct"),
    ]


def build_nml_results_csv(rows: list[dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_HEADERS)
    for row in rows:
        writer.writerow(_export_cells(row))
    return buffer.getvalue()


def build_nml_results_xlsx(rows: list[dict[str, Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "NML Results"
    ws.append(list(_HEADERS))
    for row in rows:
        ws.append(_export_cells(row))
    widths = [8, 14, 14, 8, 12, 10, 12, 12, 12, 10, 12, 12, 11, 8, 11, 8, 8, 9]
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width
    for cell in ws[1]:
        cell.font = cell.font.copy(bold=True)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
