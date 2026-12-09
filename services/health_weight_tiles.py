"""Health tiles that read MEASURE weights.

Kilograms are the number in the remark. Birth weight (BRTHW) is not used.
Nothing here is split by pen.

Dairy calves are lactation 0, under 3 months, and dairy, the same group as
the other dairy-calf tiles. Their growth rate is the daily gain between the
earliest and latest weights in a window. An animal with only one weight in
that window is left out. The recent window is the last 30 days. The earlier
window is the 90 days before that. The earlier figure is already a daily
rate, so it is not divided by 3.

A dairy calf is also counted on the day they turn 100. That day is after
the under-3-month band, so the count uses the same dairy identity (lactation
0, dairy, not beef) on the day they reach 100. They count when no MEASURE
weight falls in the 30 days up to and including that day. The recent count
is how many of those days fall in the last 30 days. The earlier figure is
how many fall in the 90 days before that, divided by 3.

Youngstock are lactation 0 and over 3 months. Daily gain at 6 months uses
the weight nearest 183 days, and at 11 months the weight nearest 335 days.
The weight has to be within 30 days of that age. The gain is from the
previous weight on that animal to that weight, and the weight date picks
the window. The earlier gain is not divided by 3. Under 390 kg counts
youngstock whose 11-month weight is under 390 kg. That earlier count is
divided by 3. 390 kg is the weight to start inseminating.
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
_SIX_MONTH_DAYS = 183
_ELEVEN_MONTH_DAYS = 335
_INSEMINATION_KG = 390.0
_HUNDRED_DAYS = 100

CALF_WEIGHT_METRICS = ("growth", "unweighed")
YOUNGSTOCK_WEIGHT_METRICS = ("dlwg_6", "dlwg_11", "under_390")

_GROWTH_RECENT_TITLE = (
    "Average daily gain (kg/day) for dairy calves with two weights in the last 30 days"
)
_GROWTH_PRIOR_TITLE = (
    "Average daily gain for dairy calves with two weights in the 90 days before that"
)
_UNWEIGHED_RECENT_TITLE = (
    "Dairy calves who reached 100 days in the last 30 days "
    "with no weight in the 30 days up to that day"
)
_UNWEIGHED_PRIOR_TITLE = "Same count over the 90 days before that ÷ 3"
_DLWG_6_RECENT_TITLE = (
    "Average daily gain to the weight nearest 183 days (within 30 days of that age), "
    "weighed in the last 30 days"
)
_DLWG_6_PRIOR_TITLE = (
    "Average daily gain to the weight nearest 183 days (within 30 days of that age), "
    "weighed in the 90 days before that"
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
    calves: dict[str, Any] = {}
    _apply_daily_gain(
        calves,
        "growth",
        *_calf_growth(grouped, facts, start_30, start_120, today),
        _GROWTH_RECENT_TITLE,
        _GROWTH_PRIOR_TITLE,
    )
    recent_100, prior_100 = _unweighed_at_100(db, farms, grouped, today, start_30, start_120)
    _apply_lower_count(calves, "unweighed", recent_100, prior_100)
    calves["unweighed_title"] = _UNWEIGHED_RECENT_TITLE
    calves["unweighed_avg_30d_120_title"] = _UNWEIGHED_PRIOR_TITLE

    young: dict[str, Any] = {}
    gain_6, gain_11, under_recent, under_prior = _youngstock_weights(
        grouped, start_30, start_120, today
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
    value = float(match.group(0))
    if value <= 0:
        return None
    return value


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


def _calf_growth(
    grouped: dict[tuple[str, str], list[_Sample]],
    facts: dict[tuple[str, str], Any],
    start_30: dt.date,
    start_120: dt.date,
    today: dt.date,
) -> tuple[float | None, float | None]:
    recent: list[float] = []
    prior: list[float] = []
    for samples in grouped.values():
        samples = _with_group_born(samples)
        for start, end, bucket in (
            (start_30, today, recent),
            (start_120, start_30 - dt.timedelta(days=1), prior),
        ):
            chosen: dict[dt.date, _Sample] = {}
            for sample in samples:
                if start <= sample.day <= end:
                    chosen[sample.day] = sample
            if len(chosen) < 2:
                continue
            first = chosen[min(chosen)]
            last = chosen[max(chosen)]
            days = (last.day - first.day).days
            if days <= 0 or not _is_dairy_calf(last, facts):
                continue
            bucket.append((last.kg - first.kg) / days)
    return _mean(recent), _mean(prior)


def _is_dairy_calf(sample: _Sample, facts: dict[tuple[str, str], Any]) -> bool:
    if sample.lact != 0 or sample.born is None:
        return False
    if _rearing_age_band(sample.born, sample.day) != "calf":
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


def _youngstock_weights(
    grouped: dict[tuple[str, str], list[_Sample]],
    start_30: dt.date,
    start_120: dt.date,
    today: dt.date,
) -> tuple[tuple[float | None, float | None], tuple[float | None, float | None], int, int]:
    recent_6: list[float] = []
    prior_6: list[float] = []
    recent_11: list[float] = []
    prior_11: list[float] = []
    under_recent = 0
    under_prior = 0
    for samples in grouped.values():
        samples = _with_group_born(samples)
        born = next((sample.born for sample in samples if sample.born is not None), None)
        if born is None:
            continue
        _collect_gain(samples, born, _SIX_MONTH_DAYS, start_30, start_120, today, recent_6, prior_6)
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
    return (_mean(recent_6), _mean(prior_6)), (_mean(recent_11), _mean(prior_11)), under_recent, under_prior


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
