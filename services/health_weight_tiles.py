"""Health tiles that read MEASURE weights.

Kilograms on a MEASURE are the number in the remark. Dairy calf growth also
reads birth weight from herd_births, stored from BRTHW. Nothing here is
split by pen.

Dairy calves are lactation 0 and dairy, the same group as the other
dairy-calf tiles. Their growth rate is the daily gain from birth weight to
the latest MEASURE weight at 110 days of age or under. The days are the days
from birth to that weighing. A calf with no birth weight, or no weight in
that age, is left out. One later weight is enough. The recent window is the
last 30 days. The earlier window is the 90 days before that. A calf counts
in the window that contains that later weight. The earlier figure is already
a daily rate, so it is not divided by 3.

A dairy calf is also counted on the day they turn 100. That day is after
the under-3-month band, so the count uses the same dairy identity (lactation
0, dairy, not beef) on the day they reach 100. They count when no MEASURE
weight falls in the 30 days up to and including that day. The recent count
is how many of those days fall in the last 30 days. The earlier figure is
how many fall in the 90 days before that, divided by 3.

Youngstock are lactation 0 and over 3 months. The 5-8 month gain uses the
latest MEASURE between 150 and 250 days of age, including both of those
days. The start is the birth weight stored on the birth file when that
weight is present. Otherwise it is the earliest MEASURE before that band
weight. Days run from the birth date, or from the date of that earlier
weighing. The band weight's date picks the window. An animal with no weight
in the band, or no start weight, is left out. A window with no animal stays
blank. That earlier gain is not divided by 3. Daily gain at 11 months still
uses the weight nearest 335 days, within 30 days of that age, from the
previous weight. Under 390 kg counts youngstock whose 11-month weight is
under 390 kg. That earlier count is divided by 3. 390 kg is the weight to
start inseminating.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import CowEvent, HerdBirth, HerdInventory
from services.events_common import (
    _animal_identifier,
    _apply_lower_count,
    _calf_context,
    _coerce_date,
    _event_calf_kind,
    _inventory_kind,
    _lact_number,
    _recorded_calf_kind,
    _rearing_age_band,
)
from services.herd_import_utils import CATEGORY_BEEF, CATEGORY_DAIRY

_WEIGHT_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_MEASURE_LOOKBACK_DAYS = 500
_NEAR_AGE_DAYS = 30
_FIVE_EIGHT_MIN_DAYS = 150
_FIVE_EIGHT_MAX_DAYS = 250
_ELEVEN_MONTH_DAYS = 335
_INSEMINATION_KG = 390.0
_HUNDRED_DAYS = 100
_CALF_GROWTH_MAX_AGE_DAYS = 110

CALF_WEIGHT_METRICS = ("growth", "unweighed")
YOUNGSTOCK_WEIGHT_METRICS = ("dlwg_6", "dlwg_11", "under_390")

_GROWTH_RECENT_TITLE = (
    "Average daily gain (kg/day) from birth weight to the latest weight "
    "by 110 days of age, weighed in the last 30 days"
)
_GROWTH_PRIOR_TITLE = (
    "Average daily gain from birth weight to the latest weight "
    "by 110 days of age, weighed in the 90 days before that"
)
_UNWEIGHED_RECENT_TITLE = (
    "Dairy calves who reached 100 days in the last 30 days "
    "with no weight in the 30 days up to that day"
)
_UNWEIGHED_PRIOR_TITLE = "Same count over the 90 days before that ÷ 3"
_DLWG_6_RECENT_TITLE = (
    "Average daily gain (kg/day) from birth weight when it is stored, "
    "otherwise the earliest weighing, to the latest weight between "
    "150 and 250 days of age, weighed in the last 30 days"
)
_DLWG_6_PRIOR_TITLE = (
    "Average daily gain from birth weight when it is stored, "
    "otherwise the earliest weighing, to the latest weight between "
    "150 and 250 days of age, weighed in the 90 days before that"
)
_DLWG_11_RECENT_TITLE = (
    "Average daily gain to the weight nearest 335 days (within 30 days of that age), "
    "weighed in the last 30 days"
)
_DLWG_11_PRIOR_TITLE = (
    "Average daily gain to the weight nearest 335 days (within 30 days of that age), "
    "weighed in the 90 days before that"
)
_UNDER_390_RECENT_TITLE = (
    "Youngstock under 390 kg at the weight nearest 335 days (within 30 days of that age) "
    "in the last 30 days"
)
_UNDER_390_PRIOR_TITLE = "Same count over the 90 days before that ÷ 3"


class _Sample(NamedTuple):
    day: dt.date
    kg: float
    lact: int | None
    born: dt.date | None
    cbrd: Any
    gndr: Any
    cow_id: str | None
    etag: str | None
    farm: str


class _Born:
    __slots__ = ("born", "kind", "lact")

    def __init__(self, born: dt.date | None, kind: str | None, lact: int | None) -> None:
        self.born = born
        self.kind = kind
        self.lact = lact


def herd_summary_missing_weight_tiles(summary: Any) -> bool:
    """True when a saved Home snapshot has no calf or youngstock weight tiles."""
    if not isinstance(summary, dict):
        return True
    calves = summary.get("calves")
    young = summary.get("youngstock")
    if not isinstance(calves, dict) or not isinstance(young, dict):
        return True
    if any(name not in calves for name in CALF_WEIGHT_METRICS):
        return True
    return any(name not in young for name in YOUNGSTOCK_WEIGHT_METRICS)


def weight_health_tiles(
    db: Session,
    farms: list[str],
    today: dt.date,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Dairy-calf and youngstock weight fields for the Home summary."""
    start_30 = today - dt.timedelta(days=30)
    start_120 = today - dt.timedelta(days=120)
    facts, _, _ = _calf_context(db, farms, today)
    grouped = _measure_groups(db, farms, today)
    births = _growth_birth_weights(db, farms, today)
    calves: dict[str, Any] = {}
    _apply_daily_gain(
        calves,
        "growth",
        *_calf_growth(grouped, facts, births, start_30, start_120, today),
        _GROWTH_RECENT_TITLE,
        _GROWTH_PRIOR_TITLE,
    )
    recent_100, prior_100 = _unweighed_at_100(db, farms, grouped, today, start_30, start_120)
    _apply_lower_count(calves, "unweighed", recent_100, prior_100)
    calves["unweighed_title"] = _UNWEIGHED_RECENT_TITLE
    calves["unweighed_avg_30d_120_title"] = _UNWEIGHED_PRIOR_TITLE

    young: dict[str, Any] = {}
    band_births = _five_to_eight_births(db, farms, today)
    gain_6, gain_11, under_recent, under_prior = _youngstock_weights(
        grouped, band_births, start_30, start_120, today
    )
    _apply_daily_gain(
        young,
        "dlwg_6",
        gain_6[0],
        gain_6[1],
        _DLWG_6_RECENT_TITLE,
        _DLWG_6_PRIOR_TITLE,
    )
    _apply_daily_gain(
        young,
        "dlwg_11",
        gain_11[0],
        gain_11[1],
        _DLWG_11_RECENT_TITLE,
        _DLWG_11_PRIOR_TITLE,
    )
    _apply_lower_count(young, "under_390", under_recent, under_prior)
    young["under_390_title"] = _UNDER_390_RECENT_TITLE
    young["under_390_avg_30d_120_title"] = _UNDER_390_PRIOR_TITLE
    return calves, young


def _weight_kg(remark: str | None) -> float | None:
    """Kilograms stored as the number in a MEASURE remark."""
    if remark is None:
        return None
    match = _WEIGHT_NUMBER.search(str(remark))
    if match is None:
        return None
    return _positive_kg(match.group(0))


def _positive_kg(value: Any) -> float | None:
    try:
        kg = float(value)
    except (TypeError, ValueError):
        return None
    if kg != kg or kg <= 0:
        return None
    return kg


def _animal_key(farm: str | None, cow_id: str | None, etag: str | None) -> tuple[str, str] | None:
    animal = _animal_identifier(cow_id, etag)
    if not farm or not animal:
        return None
    return (str(farm), animal)


def _window(day: dt.date, start_30: dt.date, start_120: dt.date, today: dt.date) -> str | None:
    if start_30 <= day <= today:
        return "recent"
    if start_120 <= day < start_30:
        return "prior"
    return None


def _higher_gain_band(recent: float, baseline: float) -> str:
    """Green when the recent daily gain is at least the baseline.

    Yellow is within 10% below. Red is more than 10% below. A baseline of 0
    with a recent gain above 0 is green, and a recent gain of 0 against a
    baseline of 0 is green too.
    """
    if recent >= baseline:
        return "green"
    if baseline <= 0:
        return "red"
    if recent / baseline >= 0.9:
        return "yellow"
    return "red"


def _apply_daily_gain(
    row: dict[str, Any],
    metric: str,
    recent: float | None,
    baseline: float | None,
    recent_title: str,
    prior_title: str,
) -> None:
    shown_recent = None if recent is None else round(recent, 2)
    shown_baseline = None if baseline is None else round(baseline, 2)
    row[metric] = shown_recent
    row[f"{metric}_avg_30d_120"] = shown_baseline
    row[f"{metric}_title"] = recent_title
    row[f"{metric}_avg_30d_120_title"] = prior_title
    if shown_recent is None or shown_baseline is None:
        row[f"{metric}_status"] = "unknown"
    else:
        row[f"{metric}_status"] = _higher_gain_band(float(shown_recent), float(shown_baseline))


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _measure_groups(
    db: Session,
    farms: list[str],
    today: dt.date,
) -> dict[tuple[str, str], list[_Sample]]:
    earliest = today - dt.timedelta(days=_MEASURE_LOOKBACK_DAYS)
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
        )
        .where(CowEvent.event == "MEASURE")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= earliest)
        .where(CowEvent.event_date <= today)
        .where(CowEvent.farm.in_(farms))
        .order_by(CowEvent.event_date, CowEvent.id)
    ).all()
    grouped: dict[tuple[str, str], list[_Sample]] = {}
    for farm, cow_id, etag, event_date, remark, lact, bdat, cbrd, gndr, _event_id in rows:
        kg = _weight_kg(remark)
        day = _coerce_date(event_date)
        key = _animal_key(farm, cow_id, etag)
        if kg is None or not isinstance(day, dt.date) or key is None:
            continue
        born = _coerce_date(bdat)
        if isinstance(born, dt.date) and day < born:
            continue
        grouped.setdefault(key, []).append(
            _Sample(
                day=day,
                kg=kg,
                lact=_lact_number(lact),
                born=born if isinstance(born, dt.date) else None,
                cbrd=cbrd,
                gndr=gndr,
                cow_id=cow_id,
                etag=etag,
                farm=str(farm),
            )
        )
    return grouped


def _with_group_born(samples: list[_Sample]) -> list[_Sample]:
    born = next((sample.born for sample in samples if sample.born is not None), None)
    if born is None:
        return samples
    return [sample if sample.born is not None else sample._replace(born=born) for sample in samples]


def _growth_birth_weights(
    db: Session,
    farms: list[str],
    today: dt.date,
) -> dict[tuple[str, str], tuple[dt.date, float]]:
    """Birth date and kilograms for calves who can still fall in a growth window."""
    earliest = today - dt.timedelta(days=120 + _CALF_GROWTH_MAX_AGE_DAYS)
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
        .where(HerdBirth.bdat >= earliest)
        .where(HerdBirth.birth_weight_kg.isnot(None))
        .order_by(HerdBirth.id)
    ).all()
    found: dict[tuple[str, str], tuple[dt.date, float]] = {}
    for farm, cow_id, etag, bdat, kg in rows:
        key = _animal_key(farm, cow_id, etag)
        born = _coerce_date(bdat)
        weight = _positive_kg(kg)
        if key is None or not isinstance(born, dt.date) or weight is None:
            continue
        found[key] = (born, weight)
    return found


def _latest_weight_by_age(
    samples: list[_Sample],
    born: dt.date,
    max_age: int,
) -> _Sample | None:
    """Latest MEASURE after birth and at max_age days old or under."""
    chosen: _Sample | None = None
    for sample in samples:
        age = (sample.day - born).days
        if age <= 0 or age > max_age:
            continue
        if chosen is None or sample.day >= chosen.day:
            chosen = sample
    return chosen


def _calf_growth(
    grouped: dict[tuple[str, str], list[_Sample]],
    facts: dict[tuple[str, str], Any],
    births: dict[tuple[str, str], tuple[dt.date, float]],
    start_30: dt.date,
    start_120: dt.date,
    today: dt.date,
) -> tuple[float | None, float | None]:
    """Mean daily gain from birth weight to the latest weight by 110 days.

    Each calf is counted once, in the window that contains that later weight.
    A window with no such calf stays empty.
    """
    recent: list[float] = []
    prior: list[float] = []
    for key, samples in grouped.items():
        birth = births.get(key)
        if birth is None:
            continue
        born, birth_kg = birth
        later = _latest_weight_by_age(samples, born, _CALF_GROWTH_MAX_AGE_DAYS)
        if later is None or not _is_growth_calf(later, facts):
            continue
        days = (later.day - born).days
        if days <= 0:
            continue
        gain = (later.kg - birth_kg) / days
        slot = _window(later.day, start_30, start_120, today)
        if slot == "recent":
            recent.append(gain)
        elif slot == "prior":
            prior.append(gain)
    return _mean(recent), _mean(prior)


def _is_growth_calf(sample: _Sample, facts: dict[tuple[str, str], Any]) -> bool:
    """Lactation 0 dairy calf. Age is limited by the 110-day weight, not the 3-month band."""
    if sample.lact != 0:
        return False
    kind = _recorded_calf_kind(
        sample.farm,
        sample.cow_id,
        sample.etag,
        sample.cbrd,
        sample.gndr,
        facts,
    )
    return kind == "dairy"


def _is_youngstock(sample: _Sample, born: dt.date) -> bool:
    if sample.lact != 0:
        return False
    band = _rearing_age_band(born, sample.day)
    return band is not None and band != "calf"


def _nearest(samples: list[_Sample], born: dt.date, target_days: int) -> _Sample | None:
    best: _Sample | None = None
    best_dist: int | None = None
    for sample in samples:
        age = (sample.day - born).days
        if age < 0:
            continue
        dist = abs(age - target_days)
        if (
            best is None
            or best_dist is None
            or dist < best_dist
            or (dist == best_dist and sample.day >= best.day)
        ):
            best = sample
            best_dist = dist
    if best is None or best_dist is None or best_dist > _NEAR_AGE_DAYS:
        return None
    return best


def _previous(samples: list[_Sample], anchor: _Sample) -> _Sample | None:
    earlier = [sample for sample in samples if sample.day < anchor.day]
    if not earlier:
        return None
    return max(earlier, key=lambda sample: sample.day)


def _five_to_eight_births(
    db: Session,
    farms: list[str],
    today: dt.date,
) -> dict[tuple[str, str], tuple[dt.date, float | None]]:
    """Birth date, and birth weight when one is stored.

    The lookback covers every MEASURE already loaded. A later birth row
    replaces an earlier one. A missing or non-positive weight stays None so
    the gain can fall back to an earlier weighing.
    """
    earliest = today - dt.timedelta(days=_MEASURE_LOOKBACK_DAYS)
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
        .where(HerdBirth.bdat >= earliest)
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


def _latest_weight_in_band(
    samples: list[_Sample],
    born: dt.date,
    min_age: int,
    max_age: int,
) -> _Sample | None:
    """Latest MEASURE aged min_age through max_age days, including both ends."""
    chosen: _Sample | None = None
    for sample in samples:
        age = (sample.day - born).days
        if age < min_age or age > max_age:
            continue
        if chosen is None or sample.day >= chosen.day:
            chosen = sample
    return chosen


def _earliest_weighing(samples: list[_Sample], born: dt.date, end: _Sample) -> _Sample | None:
    """Earliest MEASURE on or after birth and strictly before the band weight."""
    chosen: _Sample | None = None
    for sample in samples:
        if sample.day < born or sample.day >= end.day:
            continue
        if chosen is None or sample.day < chosen.day:
            chosen = sample
    return chosen


def _five_to_eight_gains(
    grouped: dict[tuple[str, str], list[_Sample]],
    births: dict[tuple[str, str], tuple[dt.date, float | None]],
    start_30: dt.date,
    start_120: dt.date,
    today: dt.date,
) -> tuple[float | None, float | None]:
    """Mean daily gain to the latest weight between day 150 and day 250.

    The start is the stored birth weight when the birth file has one.
    Otherwise it is the earliest weighing before that band weight. Each
    animal is counted once, in the window that contains the band weight.
    A window with no such animal stays empty.
    """
    recent: list[float] = []
    prior: list[float] = []
    for key, samples in grouped.items():
        samples = _with_group_born(samples)
        birth = births.get(key)
        if birth is not None:
            born, birth_kg = birth
        else:
            born = next((sample.born for sample in samples if sample.born is not None), None)
            birth_kg = None
        if born is None:
            continue
        end = _latest_weight_in_band(samples, born, _FIVE_EIGHT_MIN_DAYS, _FIVE_EIGHT_MAX_DAYS)
        if end is None or not _is_youngstock(end, born):
            continue
        if birth_kg is not None:
            start_day, start_kg = born, birth_kg
        else:
            earlier = _earliest_weighing(samples, born, end)
            if earlier is None:
                continue
            start_day, start_kg = earlier.day, earlier.kg
        days = (end.day - start_day).days
        if days <= 0:
            continue
        gain = (end.kg - start_kg) / days
        slot = _window(end.day, start_30, start_120, today)
        if slot == "recent":
            recent.append(gain)
        elif slot == "prior":
            prior.append(gain)
    return _mean(recent), _mean(prior)


def _youngstock_weights(
    grouped: dict[tuple[str, str], list[_Sample]],
    births: dict[tuple[str, str], tuple[dt.date, float | None]],
    start_30: dt.date,
    start_120: dt.date,
    today: dt.date,
) -> tuple[tuple[float | None, float | None], tuple[float | None, float | None], int, int]:
    gain_6 = _five_to_eight_gains(grouped, births, start_30, start_120, today)
    recent_11: list[float] = []
    prior_11: list[float] = []
    under_recent = 0
    under_prior = 0
    for samples in grouped.values():
        samples = _with_group_born(samples)
        born = next((sample.born for sample in samples if sample.born is not None), None)
        if born is None:
            continue
        anchor_11 = _collect_gain(
            samples, born, _ELEVEN_MONTH_DAYS, start_30, start_120, today, recent_11, prior_11
        )
        if anchor_11 is None or anchor_11.kg >= _INSEMINATION_KG:
            continue
        slot = _window(anchor_11.day, start_30, start_120, today)
        if slot == "recent":
            under_recent += 1
        elif slot == "prior":
            under_prior += 1
    return gain_6, (_mean(recent_11), _mean(prior_11)), under_recent, under_prior


def _collect_gain(
    samples: list[_Sample],
    born: dt.date,
    target_days: int,
    start_30: dt.date,
    start_120: dt.date,
    today: dt.date,
    recent: list[float],
    prior: list[float],
) -> _Sample | None:
    anchor = _nearest(samples, born, target_days)
    if anchor is None or not _is_youngstock(anchor, born):
        return None
    previous = _previous(samples, anchor)
    if previous is not None:
        days = (anchor.day - previous.day).days
        if days > 0:
            gain = (anchor.kg - previous.kg) / days
            slot = _window(anchor.day, start_30, start_120, today)
            if slot == "recent":
                recent.append(gain)
            elif slot == "prior":
                prior.append(gain)
    return anchor


def _remember(
    animals: dict[tuple[str, str], _Born],
    farm: str | None,
    cow_id: str | None,
    etag: str | None,
    born: dt.date | None,
    kind: str | None,
    lact: int | None,
) -> None:
    key = _animal_key(farm, cow_id, etag)
    if key is None:
        return
    current = animals.get(key)
    if current is None:
        animals[key] = _Born(born, kind, lact)
        return
    if born is not None:
        current.born = born
    if kind is not None:
        current.kind = kind
    if lact is not None:
        current.lact = lact


def _birth_kind(cbrd: Any, gndr: Any, category: str | None) -> str | None:
    if category == CATEGORY_DAIRY:
        return "dairy"
    if category == CATEGORY_BEEF:
        return "beef"
    return _event_calf_kind(cbrd, gndr)


def _unweighed_at_100(
    db: Session,
    farms: list[str],
    grouped: dict[tuple[str, str], list[_Sample]],
    today: dt.date,
    start_30: dt.date,
    start_120: dt.date,
) -> tuple[int, int]:
    born_from = start_120 - dt.timedelta(days=_HUNDRED_DAYS)
    born_to = today - dt.timedelta(days=_HUNDRED_DAYS)
    animals: dict[tuple[str, str], _Born] = {}
    _remember_event_births(db, farms, animals, born_from, born_to)
    _remember_birth_file(db, farms, animals, born_from, born_to)
    _remember_inventory(db, farms, animals, born_from, born_to)
    exits = _exit_days(db, farms, born_from, today)
    weight_days = {
        key: {sample.day for sample in samples}
        for key, samples in grouped.items()
    }
    recent = 0
    prior = 0
    for key, animal in animals.items():
        if animal.kind != "dairy" or animal.born is None:
            continue
        if animal.lact is not None and animal.lact >= 1:
            continue
        day_100 = animal.born + dt.timedelta(days=_HUNDRED_DAYS)
        exit_day = exits.get(key)
        if exit_day is not None and exit_day < day_100:
            continue
        lookback = day_100 - dt.timedelta(days=30)
        if any(lookback <= day <= day_100 for day in weight_days.get(key, ())):
            continue
        slot = _window(day_100, start_30, start_120, today)
        if slot == "recent":
            recent += 1
        elif slot == "prior":
            prior += 1
    return recent, prior


def _remember_event_births(
    db: Session,
    farms: list[str],
    animals: dict[tuple[str, str], _Born],
    born_from: dt.date,
    born_to: dt.date,
) -> None:
    rows = db.execute(
        select(
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.bdat,
            CowEvent.cbrd,
            CowEvent.gndr,
            CowEvent.lact,
        )
        .where(CowEvent.bdat.isnot(None))
        .where(CowEvent.bdat >= born_from)
        .where(CowEvent.bdat <= born_to)
        .where(CowEvent.farm.in_(farms))
        .distinct()
    ).all()
    for farm, cow_id, etag, bdat, cbrd, gndr, lact in rows:
        _remember(
            animals,
            farm,
            cow_id,
            etag,
            _coerce_date(bdat),
            _event_calf_kind(cbrd, gndr),
            _lact_number(lact),
        )


def _remember_birth_file(
    db: Session,
    farms: list[str],
    animals: dict[tuple[str, str], _Born],
    born_from: dt.date,
    born_to: dt.date,
) -> None:
    rows = db.execute(
        select(
            HerdBirth.farm,
            HerdBirth.cow_id,
            HerdBirth.etag,
            HerdBirth.bdat,
            HerdBirth.cbrd,
            HerdBirth.gndr,
            HerdBirth.category,
        )
        .where(HerdBirth.bdat.isnot(None))
        .where(HerdBirth.bdat >= born_from)
        .where(HerdBirth.bdat <= born_to)
        .where(HerdBirth.farm.in_(farms))
    ).all()
    for farm, cow_id, etag, bdat, cbrd, gndr, category in rows:
        _remember(
            animals,
            farm,
            cow_id,
            etag,
            _coerce_date(bdat),
            _birth_kind(cbrd, gndr, category),
            0,
        )


def _remember_inventory(
    db: Session,
    farms: list[str],
    animals: dict[tuple[str, str], _Born],
    born_from: dt.date,
    born_to: dt.date,
) -> None:
    rows = db.execute(
        select(
            HerdInventory.farm,
            HerdInventory.cow_id,
            HerdInventory.etag,
            HerdInventory.bdat,
            HerdInventory.category,
            HerdInventory.sbrd,
            HerdInventory.gender,
            HerdInventory.lact,
        )
        .where(HerdInventory.bdat.isnot(None))
        .where(HerdInventory.bdat >= born_from)
        .where(HerdInventory.bdat <= born_to)
        .where(HerdInventory.farm.in_(farms))
    ).all()
    for farm, cow_id, etag, bdat, category, sbrd, gender, lact in rows:
        _remember(
            animals,
            farm,
            cow_id,
            etag,
            _coerce_date(bdat),
            _inventory_kind(category, sbrd, gender, lact),
            _lact_number(lact),
        )


def _exit_days(
    db: Session,
    farms: list[str],
    earliest: dt.date,
    today: dt.date,
) -> dict[tuple[str, str], dt.date]:
    rows = db.execute(
        select(CowEvent.farm, CowEvent.cow_id, CowEvent.etag, CowEvent.event_date)
        .where(CowEvent.event.in_(("SOLD", "DIED")))
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= earliest)
        .where(CowEvent.event_date <= today)
        .where(CowEvent.farm.in_(farms))
    ).all()
    exits: dict[tuple[str, str], dt.date] = {}
    for farm, cow_id, etag, event_date in rows:
        day = _coerce_date(event_date)
        key = _animal_key(farm, cow_id, etag)
        if not isinstance(day, dt.date) or key is None:
            continue
        current = exits.get(key)
        if current is None or day < current:
            exits[key] = day
    return exits
