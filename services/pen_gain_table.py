"""Calf pen table for pens 100 to 136.

Each row is one pen that has something to show. Daily gain runs from
herd_births.birth_weight_kg to the latest MEASURE at 120 days of age or
under. A weighing after day 120 is ignored. The calf is counted once, on
the pen they were in for that later weight. A calf with no birth weight,
or no weighing in that age, is left out of the gain.

The last group is the latest 20 calves with that qualifying weight in the
pen. Calves move through in groups of about that size. A later event id
breaks a tie on the same day. Historical figures are the same measures with
that last group left out. A pen with no calves and no scours, pneumonia or
deaths is left out.

Pen history is the MOVE remarks (F100T105 leaves 100 and enters 105). The
calf is in the new pen on the day of the move. Before the first move, they
are in the pen that move left. Same-day moves are chained so each one starts
where the previous one finished. A calf with no moves uses the pen on the
herd file.

Scours, pneumonia and deaths are counted while the calf was in that pen.
SCOUR and SCOURS are both scours. Pneumonia is PNEU. The calf must be 120
days old or under on the day of the case. Deaths are the on-farm DIED events
the rest of the dashboard counts: TB, OFS and certificate deaths are sales,
and OTHER, SMALL, BVD and a death on the birth date stay off. A death counts
from day 1. A case in any other pen is left out.

A last-group calf's cases in that pen stay on the last group. Every other
case in the pen, including a calf with no qualifying weight, stays on the
historical figures.
"""

from __future__ import annotations

import datetime as dt
import itertools
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from services.cows_in_milk import MOVE_REMARK, pen_number
from services.database import CowEvent, HerdBirth, HerdInventory
from services.event_farms import event_farm, moved_animals_too
from services.events_common import (
    _animal_identifier,
    _coerce_date,
    _exclude_youngstock_death,
    _is_cert_or_ofs_death,
    _is_tb_death,
    normalize_farms,
)

PEN_MIN = 100
PEN_MAX = 136
MAX_AGE_DAYS = 120
LAST_GROUP_SIZE = 20
_WEIGHT_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_CASE_EVENTS = ("SCOURS", "SCOUR", "PNEU")
_EVENT_NAMES = ("MEASURE", "MOVE", "DIED", *_CASE_EVENTS)
_COUNT_KINDS = ("scours", "pneumonia", "deaths")


@dataclass(frozen=True)
class _Move:
    day: dt.date
    event_id: int
    from_pen: int
    to_pen: int


@dataclass(frozen=True)
class _Weight:
    day: dt.date
    kg: float
    event_id: int
    farm: str


@dataclass(frozen=True)
class _Case:
    day: dt.date
    kind: str


@dataclass(frozen=True)
class _Death:
    day: dt.date
    remark: str | None
    dest: str | None


@dataclass(frozen=True)
class _Gain:
    key: tuple[str, str]
    day: dt.date
    event_id: int
    gain: float


def build_pen_gain_table(
    db: Session,
    *,
    farms: list[str] | None = None,
) -> list[dict[str, Any]]:
    """One row per pen from 100 to 136 that has calves or cases, in pen order."""
    selected = normalize_farms(farms)
    if not selected:
        return []
    # A calf's pens and birth can be on the other half of the ALH and BNK file.
    births = _births(db, selected)
    inventory = _inventory_pens(db, selected)
    moves, weights, cases, deaths, fallback_born = _events(db, selected)
    gain_rows: dict[int, list[_Gain]] = {}
    event_rows: dict[int, list[tuple[tuple[str, str], str]]] = {}
    for key in set(weights) | set(cases) | set(deaths):
        if key in births:
            born, birth_kg = births[key]
        else:
            born, birth_kg = fallback_born.get(key), None
        if born is None:
            continue
        ordered = _ordered_moves(moves.get(key, []))
        current = inventory.get(key)
        if birth_kg is not None:
            later = _latest_weight(weights.get(key, []), born)
            if later is not None and later.farm in selected:
                pen = _listed_pen(_pen_on(ordered, current, later.day))
                if pen is not None:
                    gain_rows.setdefault(pen, []).append(
                        _Gain(
                            key=key,
                            day=later.day,
                            event_id=later.event_id,
                            gain=(later.kg - birth_kg) / (later.day - born).days,
                        )
                    )
        for case in cases.get(key, []):
            age = (case.day - born).days
            if age < 0 or age > MAX_AGE_DAYS:
                continue
            pen = _listed_pen(_pen_on(ordered, current, case.day))
            if pen is None:
                continue
            event_rows.setdefault(pen, []).append((key, case.kind))
        for death in deaths.get(key, []):
            if not _is_pen_death(death.remark, death.dest, death.day, born):
                continue
            pen = _listed_pen(_pen_on(ordered, current, death.day))
            if pen is None:
                continue
            event_rows.setdefault(pen, []).append((key, "deaths"))
    built: list[tuple[dict[str, Any], list[float], list[float]]] = []
    for pen in range(PEN_MIN, PEN_MAX + 1):
        last_group, earlier = _split_last_group(gain_rows.get(pen, []))
        last_keys = {item.key for item in last_group}
        last_counts = _empty_counts()
        earlier_counts = _empty_counts()
        for animal, kind in event_rows.get(pen, []):
            bucket = last_counts if animal in last_keys else earlier_counts
            bucket[kind] += 1
        last_gains = [item.gain for item in last_group]
        earlier_gains = [item.gain for item in earlier]
        last = _side(last_gains, last_counts)
        historical = _side(earlier_gains, earlier_counts)
        if not _has_anything(last) and not _has_anything(historical):
            continue
        built.append(({"pen": pen, "last": last, "historical": historical}, last_gains, earlier_gains))
    _apply_alerts(built)
    return [row for row, _last_gains, _earlier_gains in built]


def _split_last_group(gains: list[_Gain]) -> tuple[list[_Gain], list[_Gain]]:
    """Latest 20 qualifying calves, then everyone weighed in that pen before them."""
    ordered = sorted(gains, key=lambda item: (item.day, item.event_id), reverse=True)
    return ordered[:LAST_GROUP_SIZE], ordered[LAST_GROUP_SIZE:]


def _empty_counts() -> dict[str, int]:
    return {kind: 0 for kind in _COUNT_KINDS}


def _side(gains: list[float], counts: dict[str, int]) -> dict[str, Any]:
    return {
        "calves": len(gains),
        "daily_gain": _round_gain(_mean(gains)),
        "scours": counts["scours"],
        "pneumonia": counts["pneumonia"],
        "deaths": counts["deaths"],
        "alerts": {kind: False for kind in ("daily_gain", *_COUNT_KINDS)},
    }


def _has_anything(side: dict[str, Any]) -> bool:
    return bool(
        side["calves"]
        or side["daily_gain"] is not None
        or side["scours"]
        or side["pneumonia"]
        or side["deaths"]
    )


def _apply_alerts(built: list[tuple[dict[str, Any], list[float], list[float]]]) -> None:
    """Red when a group is 25% worse than the average of every calf in the table.

    Scours, pneumonia and deaths compare the group's cases per calf with the
    cases per calf across the table. DLWG compares the shown gain with the
    mean gain of those calves. Lower growth is the problem, so DLWG is worse
    when it is 25% under that mean.
    """
    all_gains: list[float] = []
    totals = _empty_counts()
    for row, last_gains, earlier_gains in built:
        all_gains.extend(last_gains)
        all_gains.extend(earlier_gains)
        for side_name in ("last", "historical"):
            side = row[side_name]
            for kind in _COUNT_KINDS:
                totals[kind] += side[kind]
    average = _mean(all_gains)
    total_calves = len(all_gains)
    for row, _last_gains, _earlier_gains in built:
        for side_name in ("last", "historical"):
            side = row[side_name]
            side["alerts"] = {
                "daily_gain": _gain_alert(side["daily_gain"], average),
                "scours": _rate_alert(side["scours"], side["calves"], totals["scours"], total_calves),
                "pneumonia": _rate_alert(
                    side["pneumonia"], side["calves"], totals["pneumonia"], total_calves
                ),
                "deaths": _rate_alert(side["deaths"], side["calves"], totals["deaths"], total_calves),
            }


def _gain_alert(shown: float | None, average: float | None) -> bool:
    if shown is None or average is None or average <= 0:
        return False
    limit = Decimal(str(average)) * Decimal("0.75")
    return Decimal(str(shown)) <= limit


def _rate_alert(count: int, group_calves: int, total_count: int, total_calves: int) -> bool:
    """True when this group's cases per calf are at least 25% above the table."""
    if group_calves <= 0 or total_calves <= 0 or count <= 0:
        return False
    return count * total_calves * 4 >= total_count * group_calves * 5


def _is_pen_death(remark: str | None, dest: str | None, day: dt.date, born: dt.date) -> bool:
    """A death the dashboard counts, while this calf is 120 days old or under.

    TB, OFS and certificate deaths are sales. OTHER, SMALL, BVD and a death
    on the birth date stay off calf mortality. Day 1 is the first day that
    counts.
    """
    if _is_tb_death(remark) or _is_cert_or_ofs_death(remark, dest):
        return False
    if _exclude_youngstock_death(remark, day, born):
        return False
    return (day - born).days <= MAX_AGE_DAYS


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _round_gain(value: float | None) -> float | None:
    """Round half up so a gain of 0.125 is shown as 0.13."""
    if value is None:
        return None
    quantized = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(quantized)


def _listed_pen(pen: int | None) -> int | None:
    if pen is None or pen < PEN_MIN or pen > PEN_MAX:
        return None
    return pen


def _animal_key(farm: str | None, cow_id: str | None, etag: str | None) -> tuple[str, str] | None:
    animal = _animal_identifier(cow_id, etag)
    if not farm or not animal:
        return None
    return (str(farm), animal)


def _positive_kg(value: Any) -> float | None:
    try:
        kg = float(value)
    except (TypeError, ValueError):
        return None
    if kg != kg or kg <= 0:
        return None
    return kg


def _weight_kg(remark: Any) -> float | None:
    """Kilograms stored as the number in a MEASURE remark."""
    if remark is None:
        return None
    text = str(remark).strip()
    match = _WEIGHT_NUMBER.search(text)
    if match is None:
        return None
    if match.start() > 0 and text[match.start() - 1] == "-":
        return None
    return _positive_kg(match.group(0))


def _births(
    db: Session,
    farms: list[str],
) -> dict[tuple[str, str], tuple[dt.date, float | None]]:
    """One birth row per calf. A later row replaces an earlier one."""
    rows = db.execute(
        select(
            HerdBirth.farm,
            HerdBirth.cow_id,
            HerdBirth.etag,
            HerdBirth.bdat,
            HerdBirth.birth_weight_kg,
        )
        .where(moved_animals_too(db, HerdBirth, farms))
        .where(HerdBirth.bdat.isnot(None))
        .order_by(HerdBirth.id)
    ).all()
    found: dict[tuple[str, str], tuple[dt.date, float | None]] = {}
    for farm, cow_id, etag, bdat, kg in rows:
        key = _animal_key(farm, cow_id, etag)
        born = _coerce_date(bdat)
        if key is None or not isinstance(born, dt.date):
            continue
        found[key] = (born, _positive_kg(kg))
    return found


def _inventory_pens(db: Session, farms: list[str]) -> dict[tuple[str, str], int]:
    """Current pen, used only when the calf has no MOVE line."""
    rows = db.execute(
        select(HerdInventory.farm, HerdInventory.cow_id, HerdInventory.etag, HerdInventory.pen)
        .where(moved_animals_too(db, HerdInventory, farms))
        .order_by(HerdInventory.id)
    ).all()
    found: dict[tuple[str, str], int] = {}
    for farm, cow_id, etag, pen in rows:
        key = _animal_key(farm, cow_id, etag)
        number = pen_number(pen)
        if key is None or number is None:
            continue
        found[key] = number
    return found


def _events(
    db: Session,
    farms: list[str],
) -> tuple[
    dict[tuple[str, str], list[_Move]],
    dict[tuple[str, str], list[_Weight]],
    dict[tuple[str, str], list[_Case]],
    dict[tuple[str, str], list[_Death]],
    dict[tuple[str, str], dt.date],
]:
    rows = db.execute(
        select(
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.remark,
            CowEvent.dest,
            CowEvent.bdat,
            CowEvent.id,
            event_farm(db),
        )
        .where(CowEvent.event.in_(_EVENT_NAMES))
        .where(CowEvent.event_date.isnot(None))
        .where(moved_animals_too(db, CowEvent, farms))
        # Pens 100–136 are calves. Lactation 2 and above is a cow. Those
        # moves are not on this table, and loading every one of them on the
        # only web worker is enough for Render to return 502.
        .where(or_(CowEvent.lact.is_(None), CowEvent.lact < 2))
        .order_by(CowEvent.id)
    ).all()
    moves: dict[tuple[str, str], list[_Move]] = {}
    weights: dict[tuple[str, str], list[_Weight]] = {}
    cases: dict[tuple[str, str], list[_Case]] = {}
    deaths: dict[tuple[str, str], list[_Death]] = {}
    fallback_born: dict[tuple[str, str], dt.date] = {}
    for farm, cow_id, etag, event, event_date, remark, dest, bdat, event_id, on_farm in rows:
        key = _animal_key(farm, cow_id, etag)
        day = _coerce_date(event_date)
        if key is None or not isinstance(day, dt.date):
            continue
        born = _coerce_date(bdat)
        if isinstance(born, dt.date):
            fallback_born[key] = born
        name = (event or "").strip().upper()
        if name == "MOVE":
            match = MOVE_REMARK.match((remark or "").strip().upper())
            if match is None:
                continue
            moves.setdefault(key, []).append(
                _Move(day=day, event_id=int(event_id), from_pen=int(match.group(1)), to_pen=int(match.group(2)))
            )
            continue
        if name == "MEASURE":
            kg = _weight_kg(remark)
            if kg is None:
                continue
            weights.setdefault(key, []).append(_Weight(day=day, kg=kg, event_id=int(event_id), farm=on_farm))
            continue
        if on_farm not in farms:
            continue
        if name == "DIED":
            deaths.setdefault(key, []).append(_Death(day=day, remark=remark, dest=dest))
            continue
        if name in _CASE_EVENTS:
            kind = "scours" if name in ("SCOURS", "SCOUR") else "pneumonia"
            cases.setdefault(key, []).append(_Case(day=day, kind=kind))
    return moves, weights, cases, deaths, fallback_born


def _latest_weight(samples: list[_Weight], born: dt.date) -> _Weight | None:
    """Latest weighing after birth and at 120 days old or under."""
    chosen: _Weight | None = None
    for sample in samples:
        age = (sample.day - born).days
        if age < 1 or age > MAX_AGE_DAYS:
            continue
        if chosen is None or (sample.day, sample.event_id) > (chosen.day, chosen.event_id):
            chosen = sample
    return chosen


def _ordered_moves(moves: list[_Move]) -> list[_Move]:
    """Chain same-day moves, then keep the days in order."""
    by_day: dict[dt.date, list[_Move]] = {}
    for move in moves:
        by_day.setdefault(move.day, []).append(move)
    ordered: list[_Move] = []
    pen: int | None = None
    for day in sorted(by_day):
        day_moves = sorted(by_day[day], key=lambda item: item.event_id)
        linked = _link_day(day_moves, pen)
        ordered.extend(linked)
        pen = linked[-1].to_pen
    return ordered


def _link_day(moves: list[_Move], pen: int | None) -> list[_Move]:
    """Order one day's moves so each starts in the pen the last one ended in."""
    if len(moves) < 2 or len(moves) > 6:
        return moves
    best = moves
    best_links = -1
    for order in itertools.permutations(moves):
        links = 0
        current = pen
        for move in order:
            if current is not None and move.from_pen == current:
                links += 1
            current = move.to_pen
        if links > best_links:
            best = list(order)
            best_links = links
    return best


def _pen_on(ordered: list[_Move], inventory: int | None, day: dt.date) -> int | None:
    """Pen on ``day``. A move changes the pen on the day it is recorded."""
    last: _Move | None = None
    for move in ordered:
        if move.day <= day:
            last = move
        else:
            break
    if last is not None:
        return last.to_pen
    if ordered:
        return ordered[0].from_pen
    return inventory
