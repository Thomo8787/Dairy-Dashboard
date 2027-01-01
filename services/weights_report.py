"""Dairy heifer weights against the Holstein target.

The herd series is lactation 0, female, breed code under 105. One heifer
counts once at each age. Birth weight is herd_births.birth_weight_kg. Every
other age is a MEASURE event, and the kilograms are the number in the remark.
Age is the event date minus the birth date. The birth file supplies that date
when the heifer has one, and the event birth date is the fallback.

Ages along the chart are birth, 3 months (day 91), about 8 months, 9 months
(day 274), 12 months (day 365) and 14 months (day 426). One month, 6 months
and 24 months are left out. A heifer's weight is the closest one within 30
days of the target day. About 8 months has no single target day: it is the
closest weight from day 214 to 259, measured from the middle of that window.
Weights are the last 12 calendar months, including today and the same date a
year earlier.

Liveweight is the average kilograms at that age. Stage DLWG is the daily gain
from the previous plotted age to this one, using only heifers who have both
weights, and the days between those two weighings. An age with fewer than 20
heifers is still returned, with the count.

The Holstein comparison is the 685 kg mature-weight target at the ages that
match. There is no Holstein point at about 8 months. The target DLWG figures
are the published stage gains, not recomputed across the ages this chart skips.

The same heifers are also returned as one point per weight, for a scatter of
age against kilograms. That includes every birth weight in the window and
every MEASURE, not only the closest weight at the ages above. Age is days
from the birth date. A MEASURE with no birth date, or dated before that
birth, is left out.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import CowEvent, HerdBirth
from services.event_farms import EventFarmHistory, event_farm, event_farm_in, moved_animals_too
from services.events_common import _animal_identifier, _coerce_date, _lact_number, normalize_farms
from services.herd_import_utils import BEEF_CBREED_MIN

HOLSTEIN_MATURE_KG = 685
LOW_COUNT_BELOW = 20
_NEAR_DAYS = 30
_EIGHT_MONTH_MIN_DAY = 214
_EIGHT_MONTH_MAX_DAY = 259
# Day 214 and day 259 are the same distance from the middle.
_EIGHT_MONTH_TARGET_DAY = (_EIGHT_MONTH_MIN_DAY + _EIGHT_MONTH_MAX_DAY) / 2
_OLDEST_PLOTTED_DAY = 426 + _NEAR_DAYS
_WEIGHT_NUMBER = re.compile(r"\d+(?:\.\d+)?")


@dataclass(frozen=True)
class _Age:
    id: str
    label: str
    kind: str
    target_day: float | None = None
    min_day: int | None = None
    max_day: int | None = None
    target_kg: float | None = None
    target_dlwg: float | None = None


def _measured(day: int) -> tuple[float, int, int]:
    return float(day), day - _NEAR_DAYS, day + _NEAR_DAYS


_DAY_3, _MIN_3, _MAX_3 = _measured(91)
_DAY_9, _MIN_9, _MAX_9 = _measured(274)
_DAY_12, _MIN_12, _MAX_12 = _measured(365)
_DAY_14, _MIN_14, _MAX_14 = _measured(426)

AGES: tuple[_Age, ...] = (
    _Age("birth", "Birth", "birth", target_kg=41),
    _Age("3", "3 mo", "measure", _DAY_3, _MIN_3, _MAX_3, target_kg=116, target_dlwg=1.00),
    _Age(
        "8",
        "8 mo",
        "measure",
        _EIGHT_MONTH_TARGET_DAY,
        _EIGHT_MONTH_MIN_DAY,
        _EIGHT_MONTH_MAX_DAY,
    ),
    _Age("9", "9 mo", "measure", _DAY_9, _MIN_9, _MAX_9, target_kg=274, target_dlwg=0.97),
    _Age("12", "12 mo", "measure", _DAY_12, _MIN_12, _MAX_12, target_kg=343, target_dlwg=0.76),
    _Age("14", "14 mo", "measure", _DAY_14, _MIN_14, _MAX_14, target_kg=377, target_dlwg=0.56),
)


@dataclass(frozen=True)
class _Birth:
    born: dt.date
    kg: float | None
    dairy: bool
    farm: str


@dataclass(frozen=True)
class _Sample:
    day: dt.date
    kg: float
    born: dt.date | None
    event_id: int
    farm: str


@dataclass(frozen=True)
class _Pick:
    day: dt.date
    kg: float


def weight_window(today: dt.date) -> tuple[dt.date, dt.date]:
    """Last 12 calendar months, including today and the same date a year ago."""
    return _shift_months(today, -12), today


def _shift_months(day: dt.date, months: int) -> dt.date:
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return dt.date(year, month, min(day.day, last))


def _weight_kg(remark: Any) -> float | None:
    if remark is None:
        return None
    text = str(remark).strip()
    match = _WEIGHT_NUMBER.search(text)
    if match is None:
        return None
    if match.start() > 0 and text[match.start() - 1] == "-":
        return None
    try:
        kg = float(match.group(0))
    except ValueError:
        return None
    if kg != kg or kg <= 0:
        return None
    return kg


def _breed_code(value: Any) -> int | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return int(number)


def _is_dairy_breed(value: Any) -> bool:
    code = _breed_code(value)
    return code is not None and code < BEEF_CBREED_MIN


def _is_female(value: Any) -> bool:
    return str(value or "").strip().upper() == "F"


def _animal_key(farm: str | None, cow_id: str | None, etag: str | None) -> tuple[str, str] | None:
    animal = _animal_identifier(cow_id, etag)
    if not farm or not animal:
        return None
    return (str(farm), animal)


def _round_places(value: float | None, places: str) -> float | None:
    """Round half up so a mean of 40.25 is shown as 40.3."""
    if value is None:
        return None
    quantized = Decimal(str(value)).quantize(Decimal(places), rounding=ROUND_HALF_UP)
    return float(quantized)


def _round_kg(value: float | None) -> float | None:
    return _round_places(value, "0.1")


def _round_dlwg(value: float | None) -> float | None:
    return _round_places(value, "0.01")


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def build_weights_report(
    db: Session,
    *,
    farms: list[str] | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Herd liveweight, stage DLWG, and one point for every heifer weight."""
    selected = normalize_farms(farms)
    on = today or dt.date.today()
    start, end = weight_window(on)
    births = _births(db, selected, start, end) if selected else {}
    measures = _measures(db, selected, start, end) if selected else {}
    picked = _picked_weights(births, measures, start)
    points = _scatter_points(births, measures, start)
    return _payload(on, start, end, picked, points)


def _births(
    db: Session,
    farms: list[str],
    window_start: dt.date,
    today: dt.date,
) -> dict[tuple[str, str], _Birth]:
    """One birth row per heifer. A later row replaces an earlier one.

    Birth dates reach back far enough to age a 14-month weight taken at the
    start of the 12-month window. Only a positive weight inside the window
    can be the birth point, and only on a selected farm. The row is still
    kept for a heifer born on the other half of the ALH and BNK file, because
    it dates a weight taken after she moved.
    """
    history = EventFarmHistory.load(db)
    earliest = window_start - dt.timedelta(days=_OLDEST_PLOTTED_DAY)
    rows = db.execute(
        select(
            HerdBirth.farm,
            HerdBirth.cow_id,
            HerdBirth.etag,
            HerdBirth.bdat,
            HerdBirth.cbrd,
            HerdBirth.gndr,
            HerdBirth.birth_weight_kg,
            HerdBirth.id,
        )
        .where(moved_animals_too(db, HerdBirth, farms))
        .where(HerdBirth.bdat.isnot(None))
        .where(HerdBirth.bdat >= earliest)
        .where(HerdBirth.bdat <= today)
        .order_by(HerdBirth.id)
    ).all()
    found: dict[tuple[str, str], _Birth] = {}
    for farm, cow_id, etag, bdat, cbrd, gndr, kg, _birth_id in rows:
        key = _animal_key(farm, cow_id, etag)
        born = _coerce_date(bdat)
        if key is None or not isinstance(born, dt.date):
            continue
        weight = _weight_kg(kg)
        if weight is not None and not (window_start <= born <= today):
            weight = None
        born_on = history.farm_on(etag, born, farm) or farm
        if born_on not in farms:
            weight = None
        found[key] = _Birth(
            born=born,
            kg=weight,
            dairy=_is_female(gndr) and _is_dairy_breed(cbrd),
            farm=born_on,
        )
    return found


def _measures(
    db: Session,
    farms: list[str],
    window_start: dt.date,
    today: dt.date,
) -> dict[tuple[str, str], list[_Sample]]:
    rows = db.execute(
        select(
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event_date,
            CowEvent.remark,
            CowEvent.lact,
            CowEvent.bdat,
            CowEvent.cbrd,
            CowEvent.gndr,
            CowEvent.id,
            event_farm(db),
        )
        .where(CowEvent.event == "MEASURE")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= window_start)
        .where(CowEvent.event_date <= today)
        .where(event_farm_in(db, farms))
        .order_by(CowEvent.id)
    ).all()
    grouped: dict[tuple[str, str], list[_Sample]] = {}
    for farm, cow_id, etag, event_date, remark, lact, bdat, cbrd, gndr, event_id, weighed_on in rows:
        if _lact_number(lact) != 0 or not _is_female(gndr) or not _is_dairy_breed(cbrd):
            continue
        kg = _weight_kg(remark)
        day = _coerce_date(event_date)
        key = _animal_key(farm, cow_id, etag)
        if kg is None or not isinstance(day, dt.date) or key is None:
            continue
        born = _coerce_date(bdat)
        grouped.setdefault(key, []).append(
            _Sample(
                day=day,
                kg=kg,
                born=born if isinstance(born, dt.date) else None,
                event_id=int(event_id),
                farm=weighed_on,
            )
        )
    return grouped


def _picked_weights(
    births: dict[tuple[str, str], _Birth],
    measures: dict[tuple[str, str], list[_Sample]],
    window_start: dt.date,
) -> dict[str, dict[tuple[str, str], _Pick]]:
    picked: dict[str, dict[tuple[str, str], _Pick]] = {age.id: {} for age in AGES}
    for key, birth in births.items():
        if birth.dairy and birth.kg is not None and birth.born >= window_start:
            picked["birth"][key] = _Pick(day=birth.born, kg=birth.kg)
    for key, samples in measures.items():
        birth = births.get(key)
        birth_day = birth.born if birth is not None else None
        for age in AGES:
            if age.kind != "measure":
                continue
            choice = _closest(samples, birth_day, age)
            if choice is not None:
                picked[age.id][key] = choice
    return picked


def _closest(
    samples: list[_Sample],
    birth_day: dt.date | None,
    age: _Age,
) -> _Pick | None:
    best: _Sample | None = None
    best_age: int | None = None
    best_dist: float | None = None
    target = age.target_day if age.target_day is not None else 0
    low = age.min_day if age.min_day is not None else 0
    high = age.max_day if age.max_day is not None else 0
    for sample in samples:
        born = birth_day if birth_day is not None else sample.born
        if born is None or sample.day < born:
            continue
        days = (sample.day - born).days
        if days < low or days > high:
            continue
        dist = abs(days - target)
        if best is None or best_dist is None or _closer(sample, dist, best, best_dist):
            best = sample
            best_age = days
            best_dist = dist
    if best is None or best_age is None:
        return None
    return _Pick(day=best.day, kg=best.kg)


def _closer(sample: _Sample, dist: float, best: _Sample, best_dist: float) -> bool:
    if dist < best_dist:
        return True
    if dist > best_dist:
        return False
    if sample.day != best.day:
        return sample.day > best.day
    return sample.event_id > best.event_id


def _scatter_point(
    kind: str,
    age_days: int,
    kg: float,
    farm: str,
    animal: str,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "age_days": age_days,
        "kg": kg,
        "farm": farm,
        "animal": animal,
    }


def _scatter_points(
    births: dict[tuple[str, str], _Birth],
    measures: dict[tuple[str, str], list[_Sample]],
    window_start: dt.date,
) -> list[dict[str, Any]]:
    """Every birth weight and every MEASURE, with age in days."""
    rows: list[tuple[int, int, float, str, str, int, dict[str, Any]]] = []
    for (_file_farm, animal), birth in births.items():
        if not birth.dairy or birth.kg is None or birth.born < window_start:
            continue
        rows.append(
            (0, 0, birth.kg, birth.farm, animal, 0, _scatter_point("birth", 0, birth.kg, birth.farm, animal))
        )
    for (farm, animal), samples in measures.items():
        birth = births.get((farm, animal))
        birth_day = birth.born if birth is not None else None
        for sample in samples:
            born = birth_day if birth_day is not None else sample.born
            if born is None or sample.day < born:
                continue
            age_days = (sample.day - born).days
            rows.append(
                (
                    1,
                    age_days,
                    sample.kg,
                    sample.farm,
                    animal,
                    sample.event_id,
                    _scatter_point("measure", age_days, sample.kg, sample.farm, animal),
                )
            )
    rows.sort()
    return [row[-1] for row in rows]


def _stage_dlwg(
    current: dict[tuple[str, str], _Pick],
    previous: dict[tuple[str, str], _Pick],
) -> tuple[float | None, int]:
    gains: list[float] = []
    for key, later in current.items():
        earlier = previous.get(key)
        if earlier is None:
            continue
        days = (later.day - earlier.day).days
        if days <= 0:
            continue
        gains.append((later.kg - earlier.kg) / days)
    return _mean(gains), len(gains)


def _payload(
    today: dt.date,
    start: dt.date,
    end: dt.date,
    picked: dict[str, dict[tuple[str, str], _Pick]],
    points: list[dict[str, Any]],
) -> dict[str, Any]:
    ages: list[dict[str, Any]] = []
    previous: dict[tuple[str, str], _Pick] | None = None
    for age in AGES:
        current = picked.get(age.id, {})
        weights = [item.kg for item in current.values()]
        if previous is None:
            dlwg, dlwg_count = None, 0
        else:
            dlwg, dlwg_count = _stage_dlwg(current, previous)
        count = len(weights)
        ages.append(
            {
                "id": age.id,
                "label": age.label,
                "herd_kg": _round_kg(_mean(weights)),
                "count": count,
                "low_count": count < LOW_COUNT_BELOW,
                "herd_dlwg": _round_dlwg(dlwg),
                "dlwg_count": dlwg_count,
                "target_kg": age.target_kg,
                "target_dlwg": _round_dlwg(age.target_dlwg),
            }
        )
        previous = current
    return {
        "today": today.isoformat(),
        "weight_from": start.isoformat(),
        "weight_to": end.isoformat(),
        "mature_weight_kg": HOLSTEIN_MATURE_KG,
        "low_count_below": LOW_COUNT_BELOW,
        "ages": ages,
        "points": points,
    }
