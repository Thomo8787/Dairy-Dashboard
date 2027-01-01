"""Conception summaries for cow services, in the DairyComp breed-summary shape.

A service is one BRED on a lactation (lactation 1 and above). Its result is the
last pregnancy outcome before the next service:

- preg: a pregnancy check, or a calving, with no later open or abort
- open: an open check, or another service with no pregnancy recorded
- abort: an abort after that service
- other: sold, died, or no result

Only services old enough for a PD are included: on or before each farm's last
main PD day minus 32 days (ALH) or 33 days (other farms and heifers). That
keeps the current month from filling with unchecked breedings.

Conception rate and services per conception use pregnancies and opens only.
Other and abort stay in the totals and out of the rate. The 95% interval is a
Wilson interval and is blank below 20 diagnosed services.
"""

from __future__ import annotations

import datetime as dt
import math
import threading
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from services.breeding_sires import load_sire_overrides, normalize_sire_code
from services.conception_matches import active_spellings, load_matches, match_map
from services.database import CowEvent, StockBnameTransfer
from services.event_farms import EventFarmHistory
from services.events_common import (
    _animal_identifier,
    _coerce_date,
    _conception_windows,
    _last_main_pd_day,
    _pd_lag_days,
    _pd_session_min,
    is_timed_ai_service,
)
from services.farms import HERD_FARM_OPTIONS
from services.issue_archive import SIRE_ISSUE_FARM

_FERTILITY_EVENTS = ("FRESH", "BRED", "PREG", "OPEN", "ABORT", "SOLD", "DIED")
_EVENT_SORT = {"OPEN": 0, "ABORT": 1, "SOLD": 2, "DIED": 3, "FRESH": 4, "BRED": 5, "PREG": 6}
_OUTCOME_INDEX = {"preg": 0, "open": 1, "other": 2, "abort": 3}
_CI_MIN_DIAGNOSED = 20
_NOT_RECORDED = "Not recorded"
_DASH = "–"
_YOUNGSTOCK_FARM = "WWF"
_PARITIES = ("cows", "youngstock")
_SEMEN = ("beef", "dairy")
_PROTOCOLS = ("tai", "heat")
_WILSON_Z = 1.959963984540054

Counts = tuple[int, int, int, int]
Event = tuple[dt.date, str, str | None, str | None, str | None]
_ZERO: Counts = (0, 0, 0, 0)

_CACHE: dict[str, Any] = {"stamp": None, "cube": None}
_CACHE_VERSION = 5
_LOW_CONCEPTION = 40
_MIN_CONCEPTION_SERVICES = 50
_RECENT_CONCEPTION_DAYS = 60
_LOCK = threading.Lock()


def _round_half_up(value: float, digits: int = 0) -> Decimal:
    quant = Decimal("1") if digits == 0 else Decimal("0.1") ** digits
    return Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP)


def wilson_interval(pregnancies: int, diagnosed: int) -> tuple[int, int] | None:
    """95% Wilson interval on pregnancies / diagnosed, as whole percentages."""
    if diagnosed < _CI_MIN_DIAGNOSED or pregnancies < 0 or pregnancies > diagnosed:
        return None
    z2 = _WILSON_Z * _WILSON_Z
    p = pregnancies / diagnosed
    denom = 1 + z2 / diagnosed
    centre = (p + z2 / (2 * diagnosed)) / denom
    margin = _WILSON_Z * math.sqrt(p * (1 - p) / diagnosed + z2 / (4 * diagnosed * diagnosed)) / denom
    low = int(_round_half_up((centre - margin) * 100))
    high = int(_round_half_up((centre + margin) * 100))
    return low, high


def _ci_text(pregnancies: int, diagnosed: int) -> str:
    bounds = wilson_interval(pregnancies, diagnosed)
    if bounds is None:
        return _DASH
    return f"{bounds[0]}-{bounds[1]}"


def _pct_text(pregnancies: int, diagnosed: int) -> str:
    if diagnosed <= 0:
        return _DASH
    return str(int(_round_half_up(100 * pregnancies / diagnosed)))


def _spc_text(pregnancies: int, diagnosed: int) -> str:
    if pregnancies <= 0:
        return _DASH
    return f"{_round_half_up(diagnosed / pregnancies, 1):.1f}"


def _share_text(total: int, grand: int) -> str:
    if grand <= 0:
        return _DASH
    if total <= 0:
        return "0"
    return str(int(_round_half_up(100 * total / grand)))


def _sire_name(remark: str | None) -> str:
    code = normalize_sire_code(remark)
    if not code:
        return ""
    return code.upper()


def _remark_semen(remark: str | None) -> str:
    """Beef or dairy from a breeding remark ending .b or .s. Otherwise blank."""
    lower = (remark or "").strip().lower()
    if lower.endswith(".b"):
        return "beef"
    if lower.endswith(".s"):
        return "dairy"
    return ""


def _tech_name(value: str | None) -> str:
    return (value or "").strip()


def _display_name(value: str) -> str:
    return value or _NOT_RECORDED


def collapse_counts(bucket: dict[str, Counts], aliases: dict[str, str]) -> list[tuple[str, Counts]]:
    """Add spellings that share a saved name.

    The saved name is kept even when that spelling has no services in this
    filter. A spelling left out of the match keeps its own row.
    """
    grouped: dict[str, Counts] = {}
    own: dict[str, Counts] = {}
    for name, counts in bucket.items():
        label = _display_name(name)
        if label != _NOT_RECORDED and name in aliases:
            target = aliases[name]
            grouped[target] = _sum([grouped.get(target, _ZERO), counts])
        else:
            own[label] = _sum([own.get(label, _ZERO), counts])
    return list(grouped.items()) + list(own.items())


def _add(counts: Counts, outcome: str) -> Counts:
    values = list(counts)
    values[_OUTCOME_INDEX[outcome]] += 1
    return (values[0], values[1], values[2], values[3])


def _sum(rows: list[Counts]) -> Counts:
    preg = open_ = other = abort = 0
    for item in rows:
        preg += item[0]
        open_ += item[1]
        other += item[2]
        abort += item[3]
    return (preg, open_, other, abort)


def _outcome_after(
    ordered: list[Event],
    start: int,
    service_day: dt.date,
) -> str:
    outcome: str | None = None
    index = start
    last = len(ordered)
    while index < last:
        day, name = ordered[index][0], ordered[index][1]
        if name == "BRED" and day > service_day:
            break
        if name == "PREG":
            outcome = "preg"
        elif name == "OPEN":
            outcome = "open"
        elif name == "ABORT":
            outcome = "abort"
        elif name == "FRESH":
            if outcome is None:
                outcome = "preg"
            return outcome
        elif name in ("SOLD", "DIED"):
            return outcome or "other"
        index += 1
    if outcome is not None:
        return outcome
    if index < last and ordered[index][1] == "BRED":
        return "open"
    return "other"


def lactation_services(
    events: list[Event],
    fdat: dt.date | None,
    farm: str | None = None,
) -> list[tuple[dt.date, str, str, str, str, str]]:
    """Services on one lactation: (date, sire, technician, outcome, semen suffix, protocol).

    Each event is (date, event, remark, technician, B code). Protocol is tai
    when a BRED on that day has the farm's timed AI B code, otherwise heat.
    """
    if fdat is not None and not any(item[1] == "FRESH" for item in events):
        events = [(fdat, "FRESH", None, None, None), *events]
    ordered = sorted(events, key=lambda item: (item[0], _EVENT_SORT.get(item[1], 9)))
    fresh = next((item[0] for item in ordered if item[1] == "FRESH"), None)
    exit_day = next(
        (
            item[0]
            for item in ordered
            if item[1] in ("SOLD", "DIED") and (fresh is None or item[0] >= fresh)
        ),
        None,
    )
    services: list[tuple[dt.date, str, str, str, str, str]] = []
    index = 0
    last = len(ordered)
    while index < last:
        day, name, remark, tech, b_code = ordered[index]
        if name != "BRED":
            index += 1
            continue
        if fresh is not None and day < fresh:
            index += 1
            continue
        if exit_day is not None and day >= exit_day:
            index += 1
            continue
        sire = _sire_name(remark)
        semen = _remark_semen(remark)
        technician = _tech_name(tech)
        timed = is_timed_ai_service(farm, b_code)
        nxt = index + 1
        while nxt < last and ordered[nxt][0] == day and ordered[nxt][1] == "BRED":
            extra_sire = _sire_name(ordered[nxt][2])
            extra_tech = _tech_name(ordered[nxt][3])
            if extra_sire:
                sire = extra_sire
                semen = _remark_semen(ordered[nxt][2])
            if extra_tech:
                technician = extra_tech
            timed = timed or is_timed_ai_service(farm, ordered[nxt][4])
            nxt += 1
        protocol = "tai" if timed else "heat"
        services.append((day, sire, technician, _outcome_after(ordered, nxt, day), semen, protocol))
        index = nxt
    return services


def _month_key(day: dt.date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _parse_month(value: str) -> int:
    year, month = value.split("-", 1)
    return int(year) * 12 + int(month) - 1


def _format_month(index: int) -> str:
    year, month_index = divmod(index, 12)
    return f"{year:04d}-{month_index + 1:02d}"


def month_blocks(start_month: str, end_month: str) -> list[tuple[str, str]]:
    """Full 12-month blocks ending on ``end_month``, newest first.

    A block is kept whole when the start month falls inside it. Moving the
    start into the previous block adds that whole block underneath.
    """
    start = _parse_month(start_month)
    end = _parse_month(end_month)
    if start > end:
        start, end = end, start
    blocks: list[tuple[str, str]] = []
    cursor = end
    while len(blocks) < 40:
        block_start = cursor - 11
        blocks.append((_format_month(block_start), _format_month(cursor)))
        if start >= block_start:
            break
        cursor = block_start - 1
    return blocks


def _months_between(start_month: str, end_month: str) -> list[str]:
    start = _parse_month(start_month)
    end = _parse_month(end_month)
    if start > end:
        start, end = end, start
    return [_format_month(index) for index in range(end, start - 1, -1)]


def _continuous_months(keys: set[str]) -> list[str]:
    if not keys:
        return []
    indexes = [_parse_month(key) for key in keys]
    return [_format_month(index) for index in range(min(indexes), max(indexes) + 1)]


def _shift_months(month: str, delta: int) -> str:
    return _format_month(_parse_month(month) + delta)


def _pd_cutoffs(db: Session) -> tuple[dict[str, dt.date], dt.date]:
    """Latest service date that is old enough for a PD, by farm and for heifers."""
    today = dt.date.today()
    farms = list(HERD_FARM_OPTIONS)
    cow_cuts = {
        farm: _conception_windows(
            today,
            _last_main_pd_day(
                db,
                farms=[farm],
                lact_min=1,
                min_checks=_pd_session_min(farm),
            ),
            _pd_lag_days(farm),
        )[1]
        for farm in farms
    }
    youngstock_cut = _conception_windows(
        today,
        _last_main_pd_day(
            db,
            farms=farms,
            lact_eq=0,
            min_checks=_pd_session_min(None),
        ),
        _pd_lag_days(None),
    )[1]
    return cow_cuts, youngstock_cut


def _build_cube(db: Session) -> dict[str, Any]:
    rows = db.execute(
        select(
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.lact,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.remark,
            CowEvent.technician,
            CowEvent.b,
            CowEvent.fdat,
        )
        .where(CowEvent.event.in_(_FERTILITY_EVENTS))
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.lact >= 0)
        .where(CowEvent.farm.in_(HERD_FARM_OPTIONS))
    ).all()

    grouped: dict[tuple[str, str, int], list[Event]] = {}
    fresh_dates: dict[tuple[str, str, int], dt.date] = {}
    tags: dict[tuple[str, str, int], str] = {}
    allowed = set(HERD_FARM_OPTIONS)
    for farm, cow_id, etag, lact, event, event_date, remark, technician, b_code, fdat in rows:
        if farm not in allowed or lact is None:
            continue
        day = _coerce_date(event_date)
        if not isinstance(day, dt.date):
            continue
        animal = _animal_identifier(cow_id, etag)
        if animal is None:
            continue
        key = (farm, animal, int(lact))
        if etag:
            tags.setdefault(key, etag)
        grouped.setdefault(key, []).append(
            (
                day,
                event,
                remark if event == "BRED" else None,
                technician if event == "BRED" else None,
                b_code if event == "BRED" else None,
            )
        )
        if int(lact) >= 1:
            fresh = _coerce_date(fdat)
            if isinstance(fresh, dt.date):
                fresh_dates.setdefault(key, fresh)

    cow_cuts, youngstock_cut = _pd_cutoffs(db)
    history = EventFarmHistory.load(db)
    by_month: dict[tuple[str, str, str], Counts] = {}
    by_sire: dict[tuple[str, str, str, str, str], Counts] = {}
    by_tech: dict[tuple[str, str, str, str], Counts] = {}
    by_sire_recent: dict[tuple[str, str, str, str], Counts] = {}
    by_tech_recent: dict[tuple[str, str, str], Counts] = {}
    by_service: dict[tuple[str, str, str, str, str, str, str], Counts] = {}
    seen_months: set[str] = set()
    for key, events in grouped.items():
        parity = "youngstock" if key[2] == 0 else "cows"
        for day, sire, technician, outcome, semen, protocol in lactation_services(
            events, fresh_dates.get(key), key[0]
        ):
            # The service counts on the farm she was served on. The pregnancy
            # check that settles it can be after a move between ALH and BNK.
            farm = history.farm_on(tags.get(key), day, key[0]) or key[0]
            cut_off = youngstock_cut if parity == "youngstock" else cow_cuts[farm]
            recent_start = cut_off - dt.timedelta(days=_RECENT_CONCEPTION_DAYS - 1)
            if day > cut_off:
                continue
            month = _month_key(day)
            seen_months.add(month)
            by_month[(farm, parity, month)] = _add(by_month.get((farm, parity, month), _ZERO), outcome)
            by_sire[(farm, parity, month, semen, sire)] = _add(
                by_sire.get((farm, parity, month, semen, sire), _ZERO), outcome
            )
            by_tech[(farm, parity, month, technician)] = _add(
                by_tech.get((farm, parity, month, technician), _ZERO), outcome
            )
            service_key = (farm, parity, month, protocol, semen, sire, technician)
            by_service[service_key] = _add(by_service.get(service_key, _ZERO), outcome)
            if day >= recent_start:
                by_sire_recent[(farm, parity, semen, sire)] = _add(
                    by_sire_recent.get((farm, parity, semen, sire), _ZERO), outcome
                )
                by_tech_recent[(farm, parity, technician)] = _add(
                    by_tech_recent.get((farm, parity, technician), _ZERO), outcome
                )

    return {
        "months": _continuous_months(seen_months),
        "month": by_month,
        "sire": by_sire,
        "technician": by_tech,
        "sire_recent": by_sire_recent,
        "technician_recent": by_tech_recent,
        "service": by_service,
        "cutoffs": {
            "cows": {farm: cut.isoformat() for farm, cut in cow_cuts.items()},
            "youngstock": youngstock_cut.isoformat(),
        },
    }


def get_conception_cube(db: Session) -> dict[str, Any]:
    stamp = db.execute(select(func.max(CowEvent.import_timestamp))).scalar()
    # Stock Accruals can save a BNAME change after the events were imported.
    changes = db.execute(select(func.count(), func.max(StockBnameTransfer.id))).one()
    cache_key = (stamp, tuple(changes), _CACHE_VERSION)
    with _LOCK:
        if _CACHE["cube"] is not None and _CACHE["stamp"] == cache_key:
            return _CACHE["cube"]
        cube = _build_cube(db)
        _CACHE["stamp"] = cache_key
        _CACHE["cube"] = cube
        return cube


def _default_range(months: list[str]) -> tuple[str, str]:
    if not months:
        today = dt.date.today()
        end = _month_key(today)
        return _shift_months(end, -11), end
    end = months[-1]
    start = _shift_months(end, -11)
    if start < months[0]:
        start = months[0]
    return start, end


def _clamp_month(value: str | None, months: list[str], fallback: str) -> str:
    if not months:
        return fallback
    if value and value in months:
        return value
    if value and months[0] <= value <= months[-1]:
        return value
    return fallback


def _row(label: str, counts: Counts, grand: int) -> dict[str, Any]:
    pregnancies, opens, other, abort = counts
    total = pregnancies + opens + other + abort
    diagnosed = pregnancies + opens
    return {
        "label": label,
        "ci": _ci_text(pregnancies, diagnosed),
        "conc": _pct_text(pregnancies, diagnosed),
        "preg": pregnancies,
        "open": opens,
        "other": other,
        "abort": abort,
        "total": total,
        "share": _share_text(total, grand),
        "spc": _spc_text(pregnancies, diagnosed),
    }


def _table(rows: list[tuple[str, Counts]]) -> dict[str, Any]:
    summed = _sum([counts for _label, counts in rows])
    grand = sum(summed)
    body = [_row(label, counts, grand) for label, counts in rows]
    total = _row("TOTALS", summed, grand)
    if grand > 0:
        total["share"] = "100"
    return {"rows": body, "total": total}


def _month_heading(start_month: str, end_month: str) -> str:
    return f"By calendar month from {_stamp(start_month, False)} through {_stamp(end_month, True)}"


def _named_heading(kind: str, start_month: str, end_month: str) -> str:
    return f"By {kind} from {_stamp(start_month, False)} through {_stamp(end_month, True)}"


def _stamp(month: str, end: bool) -> str:
    year, month_no = (int(part) for part in month.split("-", 1))
    if end:
        if month_no == 12:
            day = 31
        else:
            day = (dt.date(year, month_no + 1, 1) - dt.timedelta(days=1)).day
    else:
        day = 1
    return f"{day:02d}/{month_no:02d}/{year % 100:02d}"


def _long_month(month: str) -> str:
    year, month_no = (int(part) for part in month.split("-", 1))
    return f"{year} {dt.date(year, month_no, 1):%B}"


def _chosen(requested: list[str] | None, allowed: tuple[str, ...]) -> list[str]:
    if not requested:
        return list(allowed)
    chosen = [item for item in allowed if item in requested]
    return chosen or list(allowed)


def sire_class_map(db: Session) -> dict[str, str]:
    """Saved manual Breedings classification, keyed by the uppercased sire code."""
    mapped: dict[str, str] = {}
    for code, semen in load_sire_overrides(db).items():
        key = (normalize_sire_code(code) or code).strip().upper()
        if key and semen in _SEMEN:
            mapped[key] = semen
    return mapped


def suffix_classes(cube: dict[str, Any]) -> dict[str, set[str]]:
    """Beef or dairy seen on a sire from a remark ending .b or .s."""
    found: dict[str, set[str]] = {}
    for key in cube.get("sire") or {}:
        suffix, name = key[-2], key[-1]
        if name and suffix in _SEMEN:
            found.setdefault(name, set()).add(suffix)
    return found


def match_group_classes(
    records: list[tuple[str, str]],
    classes: dict[str, str],
    suffixes: dict[str, set[str]],
) -> dict[str, str]:
    """One class for a matched group when its bulls agree on beef or dairy.

    A bull is classed from a saved manual row or from a .b or .s remark.
    When the group has only one of those classes, every bull matched to it
    uses that class.
    """
    groups: dict[str, set[str]] = {}
    for name, display in records:
        members = groups.setdefault(display, set())
        members.add(name)
        members.add(display)
    agreed: dict[str, str] = {}
    for display, members in groups.items():
        kinds: set[str] = set()
        for member in members:
            manual = classes.get(member.upper())
            if manual in _SEMEN:
                kinds.add(manual)
            kinds.update(suffixes.get(member, ()))
        if len(kinds) == 1:
            agreed[display] = next(iter(kinds))
    return agreed


def service_semen(
    name: str,
    suffix: str,
    classes: dict[str, str],
    aliases: dict[str, str],
    group_classes: dict[str, str],
) -> str:
    """Breedings class for one sire's services, shared across a matched group."""
    display = aliases.get(name, name)
    agreed = group_classes.get(display)
    if agreed in _SEMEN:
        return agreed
    if suffix in _SEMEN:
        return suffix
    manual = classes.get(name.upper()) if name else None
    if manual in _SEMEN:
        return manual
    return "unknown"


def allows_semen(kind: str, selected: set[str]) -> bool:
    """Both types include a sire with no class. One type does not."""
    if selected >= set(_SEMEN):
        return True
    return kind in selected


def conception_tables(
    db: Session,
    farms: list[str] | None,
    start_month: str | None,
    end_month: str | None,
    parities: list[str] | None = None,
    semen: list[str] | None = None,
    protocols: list[str] | None = None,
) -> dict[str, Any]:
    """Monthly, sire and technician tables for the chosen filters.

    Parity, semen and insemination protocol filter every table. On the monthly
    view, Cows keeps each farm's cow table and Youngstock keeps the WWF heifer
    table, which adds heifers from every farm.
    """
    cube = get_conception_cube(db)
    months: list[str] = cube["months"]
    default_start, default_end = _default_range(months)
    start = _clamp_month(start_month, months, default_start)
    end = _clamp_month(end_month, months, default_end)
    if start > end:
        start, end = end, start
    requested = set(farms or [])
    include_wwf = not requested or _YOUNGSTOCK_FARM in requested
    selected = [farm for farm in HERD_FARM_OPTIONS if not requested or farm in requested]
    if not selected and not include_wwf:
        selected = list(HERD_FARM_OPTIONS)
        include_wwf = True
    chosen_parities = _chosen(parities, _PARITIES)
    chosen_semen = set(_chosen(semen, _SEMEN))
    chosen_protocols = _chosen(protocols, _PROTOCOLS)
    classes = sire_class_map(db)
    sire_matches = load_matches(db, "sire")
    sire_aliases = match_map(sire_matches)
    group_classes = match_group_classes(sire_matches, classes, suffix_classes(cube))

    window = set(_months_between(start, end))
    by_month: dict[tuple[str, str, str], Counts] = {}
    sire_counts: dict[str, Counts] = {}
    tech_counts: dict[str, Counts] = {}
    for (farm, parity, month, protocol, suffix, name, technician), counts in (cube.get("service") or {}).items():
        if parity not in chosen_parities or protocol not in chosen_protocols:
            continue
        kind = service_semen(name, suffix, classes, sire_aliases, group_classes)
        if not allows_semen(kind, chosen_semen):
            continue
        month_key = (farm, parity, month)
        by_month[month_key] = _sum([by_month.get(month_key, _ZERO), counts])
        if farm not in selected or month not in window:
            continue
        sire_counts[name] = _sum([sire_counts.get(name, _ZERO), counts])
        tech_counts[technician] = _sum([tech_counts.get(technician, _ZERO), counts])

    def youngstock_month(month: str) -> Counts:
        return _sum([by_month.get((farm, "youngstock", month), _ZERO) for farm in HERD_FARM_OPTIONS])

    month_tables = []
    month_farms = selected if "cows" in chosen_parities else []
    for farm in month_farms:
        for block_start, block_end in month_blocks(start, end):
            counts = [
                (_long_month(month), by_month.get((farm, "cows", month), _ZERO))
                for month in _months_between(block_start, block_end)
            ]
            month_tables.append(
                {
                    "farm": farm,
                    "heading": _month_heading(block_start, block_end),
                    **_table(counts),
                }
            )
    if include_wwf and "youngstock" in chosen_parities:
        for block_start, block_end in month_blocks(start, end):
            counts = [
                (_long_month(month), youngstock_month(month))
                for month in _months_between(block_start, block_end)
            ]
            month_tables.append(
                {
                    "farm": _YOUNGSTOCK_FARM,
                    "heading": _month_heading(block_start, block_end),
                    **_table(counts),
                }
            )

    tech_matches = load_matches(db, "technician")

    def named_rows(bucket: dict[str, Counts], records: list[tuple[str, str]]) -> list[tuple[str, Counts]]:
        return sorted(
            collapse_counts(bucket, match_map(records)),
            key=lambda item: (-sum(item[1]), item[0].lower()),
        )

    def matched_rows(bucket: dict[str, Counts], records: list[tuple[str, str]], grand: int) -> list[dict[str, Any]]:
        rows = []
        for spelling, shown_as in active_spellings(records):
            row = _row(_display_name(spelling), bucket.get(spelling, _ZERO), grand)
            row["shown_as"] = shown_as
            rows.append(row)
        return rows

    sire_table = _table(named_rows(sire_counts, sire_matches))
    tech_table = _table(named_rows(tech_counts, tech_matches))
    sire_grand = sum(sire_table["total"][key] for key in ("preg", "open", "other", "abort"))
    tech_grand = sum(tech_table["total"][key] for key in ("preg", "open", "other", "abort"))

    return {
        "months": months,
        "from": start,
        "to": end,
        "farms": selected + ([_YOUNGSTOCK_FARM] if include_wwf else []),
        "month_tables": month_tables,
        "sire": {
            "heading": _named_heading("sire", start, end),
            **sire_table,
            "matched": matched_rows(sire_counts, sire_matches, sire_grand),
        },
        "technician": {
            "heading": _named_heading("technician", start, end),
            **tech_table,
            "matched": matched_rows(tech_counts, tech_matches, tech_grand),
        },
    }


def last_months_conception_counts(
    db: Session,
    *,
    month_count: int = 3,
    parities: list[str] | None = None,
    semen: list[str] | None = None,
) -> Counts:
    """Herd-wide conception counts for the last ``month_count`` cube months.

    Uses the same PD cutoff, sire class, and semen rules as the conception
    tables. ``semen=None`` keeps beef, dairy, and unclassified sires, matching
    the conception page with both semen buttons on.
    """
    cube = get_conception_cube(db)
    months: list[str] = cube.get("months") or []
    if not months or month_count <= 0:
        return _ZERO
    end = months[-1]
    start = _shift_months(end, -(month_count - 1))
    if start < months[0]:
        start = months[0]
    window = set(_months_between(start, end))
    chosen_parities = _chosen(parities, _PARITIES)
    chosen_semen = set(_chosen(semen, _SEMEN))
    classes = sire_class_map(db)
    sire_matches = load_matches(db, "sire")
    sire_aliases = match_map(sire_matches)
    group_classes = match_group_classes(sire_matches, classes, suffix_classes(cube))
    total = _ZERO
    allowed = set(HERD_FARM_OPTIONS)
    for (farm, parity, month, _protocol, suffix, name, _technician), counts in (
        cube.get("service") or {}
    ).items():
        if farm not in allowed or parity not in chosen_parities or month not in window:
            continue
        kind = service_semen(name, suffix, classes, sire_aliases, group_classes)
        if not allows_semen(kind, chosen_semen):
            continue
        total = _sum([total, counts])
    return total


def conception_fraction(counts: Counts) -> float | None:
    """Pregnancies divided by pregnancies plus opens, or None with no diagnoses."""
    diagnosed = _diagnosed(counts)
    if diagnosed <= 0:
        return None
    return counts[0] / diagnosed


def _diagnosed(counts: Counts) -> int:
    return counts[0] + counts[1]


def _rate(counts: Counts) -> int | None:
    diagnosed = _diagnosed(counts)
    if diagnosed <= 0:
        return None
    return int(_round_half_up(100 * counts[0] / diagnosed))


def _service_word(count: int) -> str:
    return "1 service" if count == 1 else f"{count:,} services"


def _named_totals(bucket: dict[Any, Counts]) -> dict[str, Counts]:
    totals: dict[str, Counts] = {}
    for key, counts in bucket.items():
        name = key[-1]
        totals[name] = _sum([totals.get(name, _ZERO), counts])
    return totals


def _shown_name(name: str, aliases: dict[str, str]) -> str:
    label = _display_name(name)
    if label != _NOT_RECORDED and name in aliases:
        return aliases[name]
    return label


def _farm_with_most_services(
    bucket: dict[Any, Counts],
    aliases: dict[str, str],
    label: str,
) -> str:
    """The herd farm where this name did the most services."""
    by_farm: dict[str, list[int]] = {}
    for key, counts in bucket.items():
        if _shown_name(str(key[-1] or ""), aliases) != label:
            continue
        farm = str(key[0] or "").strip().upper()
        if farm not in HERD_FARM_OPTIONS:
            continue
        slot = by_farm.setdefault(farm, [0, 0])
        slot[0] += sum(counts)
        slot[1] += _diagnosed(counts)
    if not by_farm:
        return ""
    order = {code: index for index, code in enumerate(HERD_FARM_OPTIONS)}
    return max(
        by_farm,
        key=lambda farm: (by_farm[farm][0], by_farm[farm][1], -order[farm]),
    )


def _conception_comment(rate: int, diagnosed: int, recent: Counts) -> str:
    lead = f"{rate}% across {_service_word(diagnosed)} in the last 12 months."
    recent_n = _diagnosed(recent)
    if recent_n <= 0:
        return lead + " There are no diagnosed services in the last 60 days."
    recent_rate = _rate(recent)
    recent_bit = f"The last 60 days are {recent_rate}% across {_service_word(recent_n)}"
    if recent_rate is None:
        return lead
    if recent_rate > rate:
        return f"{lead} {recent_bit}, so this has picked up."
    if recent_rate < rate:
        return f"{lead} {recent_bit}, so this has not picked up."
    return f"{lead} {recent_bit}, the same as the year."


def _low_conception_issues(
    kind: str,
    year_bucket: dict[Any, Counts],
    recent_bucket: dict[Any, Counts],
    matches: list[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Names under 40% with at least 50 diagnosed services in the last 12 months.

    Sire counts are already added across every farm. The issue is named Sire,
    not the farm with the most services. A technician stays on that farm.
    """
    aliases = match_map(matches)

    def merged(bucket: dict[Any, Counts]) -> dict[str, Counts]:
        totals: dict[str, Counts] = {}
        for label, counts in collapse_counts(_named_totals(bucket), aliases):
            totals[label] = _sum([totals.get(label, _ZERO), counts])
        return totals

    year_rows = list(merged(year_bucket).items())
    recent_rows = merged(recent_bucket)
    href = "/fertility/sire" if kind == "sire" else "/fertility/technician"
    metric = "sire_conception" if kind == "sire" else "technician_conception"
    issues: list[dict[str, Any]] = []
    for label, counts in year_rows:
        if not label or label == _NOT_RECORDED:
            continue
        diagnosed = _diagnosed(counts)
        rate = _rate(counts)
        if diagnosed < _MIN_CONCEPTION_SERVICES or rate is None or rate >= _LOW_CONCEPTION:
            continue
        if kind == "sire":
            # One row per bull. The rate above already adds every farm together.
            farm = SIRE_ISSUE_FARM
        else:
            farm = _farm_with_most_services(year_bucket, aliases, label)
            if not farm:
                continue
        recent = recent_rows.get(label, _ZERO)
        issues.append(
            {
                "farm": farm,
                "metric": metric,
                "label": label,
                "value": rate,
                "baseline": diagnosed,
                "value_text": f"{rate}%",
                "baseline_text": f"{diagnosed:,}",
                "value_title": "Conception rate over the last 12 months",
                "baseline_title": "Diagnosed services in those 12 months",
                "comment": _conception_comment(rate, diagnosed, recent),
                "href": href,
            }
        )
    issues.sort(key=lambda item: (item["value"], str(item["label"]).lower()))
    return issues


def conception_issues(db: Session) -> list[dict[str, Any]]:
    """Red farm conception tiles, 21-day rate drops, then sires and technicians under 40%.

    A sire is one issue for that bull, using services on every farm.
    A technician is shown on the farm where they did the most services.
    The 21-day issue is one tile: a line per farm at least 5 points under the
    previous six windows.
    """
    from services.farm_conception_issues import farm_conception_issues
    from services.fertility_rate_issues import fertility_rate_issues

    cube = get_conception_cube(db)
    months = cube.get("months") or []
    start, end = _default_range(months)
    window = set(_months_between(start, end))
    year_sire = {
        key: counts
        for key, counts in (cube.get("sire") or {}).items()
        if key[2] in window
    }
    year_tech = {
        key: counts
        for key, counts in (cube.get("technician") or {}).items()
        if key[2] in window
    }
    return farm_conception_issues(db) + fertility_rate_issues(db) + _low_conception_issues(
        "sire", year_sire, cube.get("sire_recent") or {}, load_matches(db, "sire")
    ) + _low_conception_issues(
        "technician",
        year_tech,
        cube.get("technician_recent") or {},
        load_matches(db, "technician"),
    )
