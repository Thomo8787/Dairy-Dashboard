"""Calf pen table for pens 100 to 136.

Each row is one pen. Daily gain runs from herd_births.birth_weight_kg to
the latest MEASURE at 120 days of age or under. A weighing after day 120 is
ignored. The calf is counted once, on the pen they were in for that later
weight. A calf with no birth weight, or no weighing in that age, is left
out of the gain. A pen with no such calf has a blank gain.

Pen history is the MOVE remarks (F100T105 leaves 100 and enters 105). The
calf is in the new pen on the day of the move. Before the first move, they
are in the pen that move left. Same-day moves are chained so each one starts
where the previous one finished. A calf with no moves uses the pen on the
herd file.

Scours and pneumonia are the cases recorded while the calf was in that pen.
SCOUR and SCOURS are both scours. Pneumonia is PNEU. The calf must be 120
days old or under on the day of the case. A case in any other pen is left out.

Rows are pens 100 to 136. The lowest daily gain is first. A blank gain sorts
after every pen that has one, and a tie breaks by pen number.
"""

from __future__ import annotations

import datetime as dt
import itertools
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.cows_in_milk import MOVE_REMARK, pen_number
from services.database import CowEvent, HerdBirth, HerdInventory
from services.events_common import _animal_identifier, _coerce_date, normalize_farms

PEN_MIN = 100
PEN_MAX = 136
MAX_AGE_DAYS = 120
_WEIGHT_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_CASE_EVENTS = ("SCOURS", "SCOUR", "PNEU")
_EVENT_NAMES = ("MEASURE", "MOVE", *_CASE_EVENTS)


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


@dataclass(frozen=True)
class _Case:
    day: dt.date
    kind: str


def build_pen_gain_table(
    db: Session,
    *,
    farms: list[str] | None = None,
) -> list[dict[str, Any]]:
    """One row per pen from 100 to 136, lowest daily gain first."""
    selected = normalize_farms(farms)
    if not selected:
        return _rows({}, {}, {})
    births = _births(db, selected)
    inventory = _inventory_pens(db, selected)
    moves, weights, cases, fallback_born = _events(db, selected)
    gain_values: dict[int, list[float]] = {}
    scours: dict[int, int] = {}
    pneumonia: dict[int, int] = {}
    keys = set(weights) | set(cases)
    for key in keys:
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
            if later is not None:
                pen = _listed_pen(_pen_on(ordered, current, later.day))
                if pen is not None:
                    gain_values.setdefault(pen, []).append((later.kg - birth_kg) / (later.day - born).days)
        for case in cases.get(key, []):
            age = (case.day - born).days
            if age < 0 or age > MAX_AGE_DAYS:
                continue
            pen = _listed_pen(_pen_on(ordered, current, case.day))
            if pen is None:
                continue
            if case.kind == "scours":
                scours[pen] = scours.get(pen, 0) + 1
            else:
                pneumonia[pen] = pneumonia.get(pen, 0) + 1
    return _rows(gain_values, scours, pneumonia)


def _rows(
    gain_values: dict[int, list[float]],
    scours: dict[int, int],
    pneumonia: dict[int, int],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for pen in range(PEN_MIN, PEN_MAX + 1):
        values = gain_values.get(pen, [])
        rows.append(
            {
                "pen": pen,
                "calves": len(values),
                "daily_gain": _round_gain(_mean(values)),
                "scours": scours.get(pen, 0),
                "pneumonia": pneumonia.get(pen, 0),
            }
        )
    rows.sort(key=_row_sort)
    return rows


def _row_sort(row: dict[str, Any]) -> tuple[bool, float, int]:
    gain = row["daily_gain"]
    if gain is None:
        return (True, 0.0, row["pen"])
    return (False, gain, row["pen"])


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
        .where(HerdBirth.farm.in_(farms))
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
        .where(HerdInventory.farm.in_(farms))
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
            CowEvent.bdat,
            CowEvent.id,
        )
        .where(CowEvent.event.in_(_EVENT_NAMES))
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.farm.in_(farms))
        .order_by(CowEvent.id)
    ).all()
    moves: dict[tuple[str, str], list[_Move]] = {}
    weights: dict[tuple[str, str], list[_Weight]] = {}
    cases: dict[tuple[str, str], list[_Case]] = {}
    fallback_born: dict[tuple[str, str], dt.date] = {}
    for farm, cow_id, etag, event, event_date, remark, bdat, event_id in rows:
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
            weights.setdefault(key, []).append(_Weight(day=day, kg=kg, event_id=int(event_id)))
            continue
        if name in _CASE_EVENTS:
            kind = "scours" if name in ("SCOURS", "SCOUR") else "pneumonia"
            cases.setdefault(key, []).append(_Case(day=day, kind=kind))
    return moves, weights, cases, fallback_born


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
