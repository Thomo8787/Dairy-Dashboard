"""Why a Home production tile is red.

Thresholds match the tile colours in templates/home.html. Comments use the
daily totals and the individual loads behind those averages: a missing
collection, a light day, or one score that is nothing like the rest of the week.
A day total can hide one very high sample, so BactoScan and SCC name that
sample as well.
"""

from __future__ import annotations

import datetime as dt
import math
import statistics
from typing import Any, NamedTuple

from services.bactoscan import cap_bactoscan
from services.production_summary import (
    _LONG_WINDOW_DAYS,
    _SHORT_WINDOW_DAYS,
    _TWO_COLLECTION_FARMS,
    _counts_for_milk_per_cow,
    _daily_metric_value,
    _parse_day,
    _single_load_is_full_day,
)

_MILK_DROP = 0.045
_SCC_LEVEL = 180
_SCC_RISE = 0.30
# Each of the 7 days ending yesterday must be strictly over this.
# 200 on the nose does not count, and one high day does not make a run.
_SCC_RUN = 200
# The 7-day average (the Home tile's big number) is red when it is strictly
# over this. Exactly 200 stays neutral unless the run or the rise rule fires.
_SCC_HIGH = 200
_FAT_LOW = 3.6
_BACTO_HIGH = 30
_TEMP_HIGH = 4.0
# A sample this far above the others that day is named. The day average can
# still look ordinary: one result of 438 leaves Wed 2 Dec near 48.
_BACTO_STANDOUT_RATIO = 2.0
_BACTO_STANDOUT_GAP = 100.0
_SCC_STANDOUT_RATIO = 2.0
_SCC_STANDOUT_GAP = 200.0
# The latest SCC results under this are worth saying, even when the week is high.
_SCC_QUIET = 200
_SCC_QUIET_RUN = 4
# A day this far under the usual volume, with the usual number of loads, looks small.
_LIGHT_VOLUME = 0.80
# One load this far under a two-load day is a missing collection, not a full tanker.
_MISSING_VOLUME = 0.70

_LABELS = {
    "milk_per_cow": "Milk / cow",
    "butterfat_pct": "Fat %",
    "bactoscan": "BactoScan",
    "scc": "SCC",
    "milk_temp": "Milk temp",
    "weighbridge": "Weighbridge",
    "no_weighbridge": "No weighbridge",
    "missing_weighbridge": "Missing weighbridge",
    "collection": "Collection",
    "no_collection": "No load",
}

# ALH may be up to 1,000 L apart. Every other farm has to match exactly.
_WEIGHBRIDGE_TOLERANCE_L = 1000
_PARKES_FARM = "PRK"
_COLLECTION_FARMS = ("ALH", "BNK", "SFR", "COF", "PRK")
_WEIGHBRIDGE_FARMS = ("ALH", "BNK", "SFR", "COF")
_DAY_SWING = 0.10


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _half_up(value: float, dp: int) -> float:
    factor = 10**dp
    return math.floor(value * factor + 0.5) / factor


def _fmt_num(value: float, dp: int) -> str:
    rounded = int(round(value)) if dp <= 0 else _half_up(value, dp)
    if dp <= 0:
        return f"{int(rounded):,}"
    return f"{rounded:,.{dp}f}"


def _fmt_litres(value: float) -> str:
    return f"{int(round(value)):,}"


def _fmt_date(day: dt.date) -> str:
    return f"{day.strftime('%a')} {day.day} {day.strftime('%b')}"


def _join_and(parts: list[str]) -> str:
    parts = list(parts)
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _fmt_range(values: list[float], dp: int) -> str:
    shown = [_fmt_num(value, dp) for value in values]
    lo = min(shown, key=lambda text: float(text.replace(",", "")))
    hi = max(shown, key=lambda text: float(text.replace(",", "")))
    if lo == hi:
        return lo
    return f"{lo}–{hi}"


def _load_word(count: int) -> str:
    names = {0: "no loads", 1: "one load", 2: "two loads"}
    return names.get(count, f"{count} loads")


def _window_start(window_end: dt.date, days: int) -> dt.date:
    return window_end - dt.timedelta(days=days - 1)


def _points_between(
    points: list[dict[str, Any]],
    start: dt.date,
    end: dt.date,
) -> list[dict[str, Any]]:
    chosen: list[tuple[dt.date, dict[str, Any]]] = []
    for point in points:
        day = _parse_day(point.get("date"))
        if day is None or day < start or day > end:
            continue
        chosen.append((day, point))
    chosen.sort(key=lambda item: item[0])
    return [point for _day, point in chosen]


def _point_day(point: dict[str, Any]) -> dt.date | None:
    return _parse_day(point.get("date"))


def _point_volume(point: dict[str, Any]) -> float | None:
    volume = _num(point.get("volume_litres"))
    if volume is None or volume <= 0:
        return None
    return volume


def _point_count(point: dict[str, Any]) -> int:
    try:
        return int(point.get("collection_count") or 0)
    except (TypeError, ValueError):
        return 0


def _calendar_values(
    points: list[dict[str, Any]],
    *,
    window_end: dt.date,
    days: int,
    key: str,
    dp: int,
) -> list[tuple[dt.date, float | None]]:
    start = _window_start(window_end, days)
    by_date: dict[dt.date, dict[str, Any]] = {}
    for point in points:
        day = _point_day(point)
        if day is not None:
            by_date[day] = point
    series: list[tuple[dt.date, float | None]] = []
    for offset in range(days):
        day = start + dt.timedelta(days=offset)
        value = _daily_metric_value(by_date.get(day), key, dp=dp)
        series.append((day, None if value is None else float(value)))
    return series


def _milk_per_cow_red(recent: Any, baseline: Any) -> bool:
    d7 = _num(recent)
    d30 = _num(baseline)
    if d7 is None or d30 is None or d30 <= 0:
        return False
    return (d30 - d7) / d30 > _MILK_DROP


def _scc_run_red(daily_values: list[float | None] | None) -> bool:
    """True when every day in the 7-day window is strictly over 200.

    The values are the litre-weighted daily SCC for the calendar days ending
    yesterday, oldest first. A missing day, or a day at 200 or under, breaks
    the run. A single day over 200 does not.
    """
    if not daily_values:
        return False
    window = list(daily_values)[-_SHORT_WINDOW_DAYS:]
    if len(window) < _SHORT_WINDOW_DAYS:
        return False
    return all(value is not None and value > _SCC_RUN for value in window)


def _scc_red(
    recent: Any,
    baseline: Any,
    daily_values: list[float | None] | None = None,
) -> bool:
    """Red when the 7-day average is over 200, above 180 and 30% up, or seven days are each over 200."""
    if _scc_run_red(daily_values):
        return True
    d7 = _num(recent)
    if d7 is not None and d7 > _SCC_HIGH:
        return True
    d30 = _num(baseline)
    if d7 is None or d30 is None or d30 <= 0:
        return False
    return d7 > _SCC_LEVEL and (d7 - d30) / d30 > _SCC_RISE


def _fat_red(recent: Any) -> bool:
    d7 = _num(recent)
    if d7 is None:
        return False
    return d7 <= _FAT_LOW


def _capped_bactoscan(value: Any) -> float | None:
    """Score used when deciding a BactoScan issue. Above 50 counts as 50."""
    number = _num(value)
    if number is None:
        return None
    return cap_bactoscan(number)


def _bactoscan_red(average: Any, daily_values: list[float | None]) -> bool:
    avg = _num(average)
    if avg is not None and avg >= _BACTO_HIGH:
        return True
    recent = [_capped_bactoscan(value) for value in list(daily_values)[-3:]]
    if len(recent) < 3:
        return False
    return all(value is not None and value >= _BACTO_HIGH for value in recent)


def _temp_red(daily_values: list[float | None]) -> bool:
    recent = list(daily_values)[-4:]
    if len(recent) < 4:
        return False
    temps: list[float] = []
    for value in recent:
        if value is None:
            return False
        temps.append(_half_up(value, 1))
    rising = all(temps[index] > temps[index - 1] for index in range(1, len(temps)))
    return rising and temps[-1] >= _TEMP_HIGH


def _cow_is_down(point: dict[str, Any], baseline: Any) -> bool:
    value = _num(point.get("litres_per_cow"))
    base = _num(baseline)
    if value is None or base is None or base <= 0:
        return False
    return (base - value) / base > _MILK_DROP


def _usual_volume(points: list[dict[str, Any]]) -> float | None:
    volumes = [volume for point in points if (volume := _point_volume(point)) is not None]
    if not volumes:
        return None
    return float(statistics.median(volumes))


def _usual_count(points: list[dict[str, Any]]) -> int:
    counts = [_point_count(point) for point in points if _point_volume(point) is not None]
    counts = [count for count in counts if count > 0]
    if not counts:
        return 0
    tally: dict[int, int] = {}
    for count in counts:
        tally[count] = tally.get(count, 0) + 1
    return max(tally, key=lambda count: (tally[count], count))


def _is_missing_load(
    point: dict[str, Any],
    usual_count: int,
    daily_average: float | None,
) -> bool:
    """One load where this farm normally has two, and it is not a full day's volume."""
    if usual_count < 2:
        return False
    count = _point_count(point)
    if count <= 0 or count >= usual_count:
        return False
    return not _single_load_is_full_day(point, daily_average)


def _is_light_day(point: dict[str, Any], usual_volume: float | None, usual_count: int) -> bool:
    volume = _point_volume(point)
    if volume is None or usual_volume is None or usual_volume <= 0:
        return False
    if _point_count(point) < usual_count:
        return False
    return volume <= usual_volume * _LIGHT_VOLUME


def _day_count_phrase(count: int, total: int) -> str:
    if count == total and total == 7:
        return "all of the last 7 days"
    if count == total:
        return f"all {total} days in this figure"
    if total == 7:
        return f"{count} of the last 7 days"
    return f"{count} of the {total} days in this figure"


def _milk_per_cow_comment(
    farm: str,
    points: list[dict[str, Any]],
    *,
    window_end: dt.date,
    baseline: Any,
    daily_average: float | None,
    two_collections: bool,
) -> str:
    start7 = _window_start(window_end, _SHORT_WINDOW_DAYS)
    days7 = _points_between(points, start7, window_end)
    days30 = _points_between(points, _window_start(window_end, _LONG_WINDOW_DAYS), window_end)
    usual_volume = _usual_volume(days30)
    usual_count = _usual_count(days30)
    if two_collections:
        counted = [point for point in days7 if _counts_for_milk_per_cow(point, daily_average)]
    else:
        counted = [point for point in days7 if _num(point.get("litres_per_cow")) is not None]

    missing = [point for point in days7 if _is_missing_load(point, usual_count, daily_average)]
    missing_down = [point for point in missing if point in counted and _cow_is_down(point, baseline)]
    light = [
        point
        for point in counted
        if point not in missing and _is_light_day(point, usual_volume, usual_count) and _cow_is_down(point, baseline)
    ]
    other_down = [
        point
        for point in counted
        if point not in missing_down and point not in light and _cow_is_down(point, baseline)
    ]
    excluded = [point for point in missing if point not in counted]

    if missing_down:
        return _missing_comment(
            farm,
            missing_down,
            usual_volume,
            usual_count,
            other_down,
            [point for point in counted if point not in missing_down],
        )
    if light and len(light) >= len(other_down):
        return _light_comment(
            light,
            usual_volume,
            other_down,
            [point for point in counted if point not in light],
        )
    down = [point for point in counted if _cow_is_down(point, baseline)]
    return _yield_comment(down, counted, baseline, excluded)


def _missing_comment(
    farm: str,
    days: list[dict[str, Any]],
    usual_volume: float | None,
    usual_count: int,
    others_down: list[dict[str, Any]],
    others: list[dict[str, Any]],
) -> str:
    usual = ""
    if usual_volume is not None and usual_count >= 2:
        usual = (
            f" A usual {farm} day is about {_fmt_litres(usual_volume)} L"
            f" from {_load_word(usual_count)}."
        )
    if len(days) == 1:
        point = days[0]
        day = _point_day(point)
        volume = _point_volume(point) or 0
        count = _point_count(point)
        date = _fmt_date(day) if day else "One day"
        clearly_short = usual_volume is not None and volume <= usual_volume * _MISSING_VOLUME
        if clearly_short:
            lead = f"{date} was {_fmt_litres(volume)} L from {_load_word(count)}."
        else:
            lead = (
                f"{date} had {_load_word(count)} ({_fmt_litres(volume)} L)"
                f" rather than the usual {_load_word(usual_count)}."
            )
        return lead + usual + _others_clause(others_down, others, "one missing load")
    parts = []
    for point in days:
        day = _point_day(point)
        volume = _point_volume(point) or 0
        date = _fmt_date(day) if day else "One day"
        parts.append(f"{date} ({_fmt_litres(volume)} L, {_load_word(_point_count(point))})")
    return (
        f"{_join_and(parts)} are short of a full day.{usual}"
        " Those days are pulling milk per cow down."
    )


def _others_clause(others_down: list[dict[str, Any]], others: list[dict[str, Any]], cause: str) -> str:
    if not others:
        return ""
    if not others_down:
        return (
            f" The other days are close to the 30-day milk per cow,"
            f" so this figure is being pulled down by {cause}."
        )
    return f" Milk per cow is also down on {len(others_down)} of the other {len(others)} days."


def _light_comment(
    days: list[dict[str, Any]],
    usual_volume: float | None,
    others_down: list[dict[str, Any]],
    others: list[dict[str, Any]],
) -> str:
    usual = _fmt_litres(usual_volume) if usual_volume is not None else None
    if len(days) == 1:
        point = days[0]
        day = _point_day(point)
        date = _fmt_date(day) if day else "One day"
        volume = _fmt_litres(_point_volume(point) or 0)
        if usual:
            lead = f"{date} was {volume} L against a usual day of about {usual} L."
        else:
            lead = f"{date} was {volume} L, lighter than the other recent days."
        return (
            lead
            + " The loads are there, so that day looks smaller than expected."
            + _others_clause(others_down, others, "that light day")
        )
    parts = []
    for point in days:
        day = _point_day(point)
        date = _fmt_date(day) if day else "One day"
        parts.append(f"{date} was {_fmt_litres(_point_volume(point) or 0)} L")
    usual_bit = f"a usual {usual} L" if usual else "the usual day"
    return (
        f"{len(days)} days look smaller than {usual_bit}, and the loads are there: {_join_and(parts)}."
        + _others_clause(others_down, others, "those light days")
    )


def _yield_comment(
    down_days: list[dict[str, Any]],
    counted: list[dict[str, Any]],
    baseline: Any,
    excluded: list[dict[str, Any]],
) -> str:
    base = _num(baseline)
    base_text = _fmt_num(base, 1) if base is not None else None
    excluded_dates = []
    for point in excluded:
        day = _point_day(point)
        if day is not None:
            excluded_dates.append(_fmt_date(day))
    excluded_clause = ""
    if excluded_dates:
        excluded_clause = f" A short collection on {_join_and(excluded_dates)} is not included in this figure."

    named = down_days or counted
    if named and len(named) <= 2 and base_text:
        parts = []
        for point in named:
            day = _point_day(point)
            value = _num(point.get("litres_per_cow"))
            if day is None or value is None:
                continue
            parts.append(f"{_fmt_date(day)} ({_fmt_num(value, 1)})")
        if parts:
            tail = excluded_clause or " The loads for those days are there."
            return f"Milk per cow was low on {_join_and(parts)}, against a 30-day average of {base_text}.{tail}"

    if counted and down_days:
        phrase = _day_count_phrase(len(down_days), len(counted))
        if excluded_clause:
            return f"Milk per cow is down on {phrase}.{excluded_clause}"
        return f"Milk per cow is down on {phrase}, not because a load is missing."

    if base_text:
        return f"Milk per cow is below the 30-day average of {base_text}.{excluded_clause}"
    return "Milk per cow is below its 30-day average."


def _loads_for(
    loads: list[dict[str, Any]],
    farm: str,
    start: dt.date,
    end: dt.date,
) -> list[dict[str, Any]]:
    chosen = []
    for row in loads:
        if str(row.get("farm") or "").strip().upper() != farm:
            continue
        day = _parse_day(row.get("sample_date"))
        if day is None or day < start or day > end:
            continue
        chosen.append(row)
    return chosen


def _metric_loads(loads: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    ready = []
    for row in loads:
        if row.get("quality_estimated"):
            continue
        if _num(row.get(key)) is None:
            continue
        ready.append(row)
    return ready


def _lone_extreme(
    loads: list[dict[str, Any]],
    key: str,
    *,
    line: float,
    high: bool,
    gap: float,
    ratio: float,
) -> tuple[dict[str, Any], list[float]] | None:
    if len(loads) < 2:
        return None
    def value_of(row: dict[str, Any]) -> float:
        return float(row[key])

    peak = max(loads, key=value_of) if high else min(loads, key=value_of)
    peak_value = value_of(peak)
    rest = [value_of(row) for row in loads if row is not peak]
    if not rest:
        return None
    if high:
        if peak_value < line or any(value >= line for value in rest):
            return None
    else:
        if peak_value > line or any(value <= line for value in rest):
            return None
    middle = float(statistics.median(rest))
    distance = (peak_value - middle) if high else (middle - peak_value)
    scaled = peak_value >= middle * ratio if high else (middle > 0 and peak_value <= middle / ratio)
    if distance < gap and not scaled:
        return None
    return peak, rest


def _sample_gap_sentence(day_loads: list[dict[str, Any]], spike: dict[str, Any]) -> str:
    """A tanker that arrived but has no BactoScan result."""
    missing = [
        row
        for row in day_loads
        if row is not spike and row.get("sample_missing") and _num(row.get("bactoscan")) is None
    ]
    if not missing:
        return ""
    if len(missing) == 1:
        return " The other load that day had no sample."
    return " Other loads that day had no sample."


def _high_days(series: list[tuple[dt.date, float | None]], line: float) -> list[tuple[dt.date, float]]:
    return [(day, value) for day, value in series if value is not None and value >= line]


def _low_days(series: list[tuple[dt.date, float | None]], line: float) -> list[tuple[dt.date, float]]:
    return [(day, value) for day, value in series if value is not None and value <= line]


def _present(series: list[tuple[dt.date, float | None]]) -> list[tuple[dt.date, float]]:
    return [(day, value) for day, value in series if value is not None]


def _fmt_dated(pairs: list[tuple[dt.date, float]], dp: int) -> str:
    return _join_and(f"{_fmt_date(day)} ({_fmt_num(value, dp)})" for day, value in pairs)


def _load_bit(load: Any) -> str:
    if load is None or load == "":
        return ""
    try:
        return f"load {int(load)}"
    except (TypeError, ValueError):
        text = str(load).strip()
        return f"load {text}" if text else ""


def _sample_bit(row: dict[str, Any]) -> str:
    if row.get("sample_missing"):
        return ""
    text = str(row.get("sample_id") or "").strip()
    return f"sample {text}" if text else ""


def _sample_when(row: dict[str, Any]) -> str:
    day = _parse_day(row.get("sample_date"))
    when = _fmt_date(day) if day else "One sample"
    extras = [bit for bit in (_load_bit(row.get("load_number")), _sample_bit(row)) if bit]
    if not extras:
        return when
    return when + " " + extras[0] + "".join(f", {part}" for part in extras[1:])


def _sample_sort_key(row: dict[str, Any]) -> tuple[Any, ...]:
    day = _parse_day(row.get("sample_date")) or dt.date.min
    try:
        load_n: int | str = int(row.get("load_number"))
    except (TypeError, ValueError):
        load_n = 10**9
    sample = str(row.get("sample_id") or "").strip()
    try:
        sample_n: tuple[int, int | str] = (0, int(sample))
    except ValueError:
        sample_n = (1, sample)
    return (day, load_n, sample_n)


def _ordered_samples(loads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(loads, key=_sample_sort_key)


def _peers_that_day(row: dict[str, Any], loads: list[dict[str, Any]], key: str) -> list[float]:
    """Other results that day, or the rest of the week when this load is the only one."""
    day = _parse_day(row.get("sample_date"))
    same_day: list[float] = []
    rest: list[float] = []
    for other in loads:
        if other is row:
            continue
        value = _num(other.get(key))
        if value is None:
            continue
        if _parse_day(other.get("sample_date")) == day:
            same_day.append(value)
        else:
            rest.append(value)
    return same_day or rest


def _is_very_high(
    row: dict[str, Any],
    loads: list[dict[str, Any]],
    key: str,
    *,
    line: float,
    ratio: float,
    gap: float,
    strict: bool,
) -> bool:
    value = _num(row.get(key))
    if value is None:
        return False
    if value <= line if strict else value < line:
        return False
    peers = _peers_that_day(row, loads, key)
    if not peers:
        return False
    middle = float(statistics.median(peers))
    if middle <= 0:
        return True
    return value - middle >= gap and value >= middle * ratio


def _is_both_high(row: dict[str, Any]) -> bool:
    """SCC and BactoScan both over the line on one sample."""
    bactoscan = _num(row.get("bactoscan"))
    scc = _num(row.get("scc"))
    return (
        bactoscan is not None
        and scc is not None
        and bactoscan >= _BACTO_HIGH
        and scc > _SCC_LEVEL
    )


def _named_pause(row: dict[str, Any]) -> str:
    """Comma before the result when the note already lists load and sample."""
    if _load_bit(row.get("load_number")) and _sample_bit(row):
        return ","
    return ""


def _result_clause(row: dict[str, Any], key: str) -> str:
    shown = _fmt_num(float(row[key]), 0)
    return f"{_sample_when(row)}{_named_pause(row)} was {shown}"


def _both_clause(row: dict[str, Any]) -> str:
    bactoscan = _fmt_num(float(row["bactoscan"]), 0)
    scc = _fmt_num(float(row["scc"]), 0)
    return (
        f"{_sample_when(row)}{_named_pause(row)} was high on both "
        f"BactoScan ({bactoscan}) and SCC ({scc})"
    )


def _individual_sample_sentences(
    loads: list[dict[str, Any]],
    key: str,
    *,
    line: float,
    ratio: float,
    gap: float,
    strict: bool,
    skip_ids: set[int] | None = None,
) -> str:
    """Name a sample the day average hides, and a sample high on both counts."""
    skipped = skip_ids or set()
    standouts: list[str] = []
    named_both: list[str] = []
    other_both: list[str] = []
    for row in _ordered_samples(loads):
        if id(row) in skipped:
            continue
        very_high = _is_very_high(
            row, loads, key, line=line, ratio=ratio, gap=gap, strict=strict
        )
        both_high = _is_both_high(row)
        if very_high and both_high:
            named_both.append(_both_clause(row))
        elif both_high:
            other_both.append(_both_clause(row))
        elif very_high:
            standouts.append(_result_clause(row, key))
    parts: list[str] = []
    if standouts:
        parts.append(_join_and(standouts) + ".")
    both_bits = list(named_both)
    if len(other_both) > 3:
        both_bits.append(f"{len(other_both)} samples were high on both BactoScan and SCC")
    else:
        both_bits.extend(other_both)
    if both_bits:
        parts.append(
            _join_and(both_bits)
            + ". That can point to a sample problem rather than the milk."
        )
    if not parts:
        return ""
    return " " + " ".join(parts)


def _quiet_scc_sentence(loads: list[dict[str, Any]]) -> str:
    """The latest SCC results, when the last few have come back under 200."""
    scored = [row for row in _ordered_samples(loads) if _num(row.get("scc")) is not None]
    run = 0
    for row in reversed(scored):
        if float(row["scc"]) < _SCC_QUIET:
            run += 1
            continue
        break
    if run < _SCC_QUIET_RUN:
        return ""
    return f" The last {run} samples were under {_SCC_QUIET}."


def _bactoscan_sample_detail(loads: list[dict[str, Any]], *, skip_ids: set[int] | None = None) -> str:
    return _individual_sample_sentences(
        loads,
        "bactoscan",
        line=_BACTO_HIGH,
        ratio=_BACTO_STANDOUT_RATIO,
        gap=_BACTO_STANDOUT_GAP,
        strict=False,
        skip_ids=skip_ids,
    )


def _scc_sample_detail(loads: list[dict[str, Any]], *, skip_ids: set[int] | None = None) -> str:
    return _individual_sample_sentences(
        loads,
        "scc",
        line=_SCC_LEVEL,
        ratio=_SCC_STANDOUT_RATIO,
        gap=_SCC_STANDOUT_GAP,
        strict=True,
        skip_ids=skip_ids,
    ) + _quiet_scc_sentence(loads)


def _named_score_opener(row: dict[str, Any], score: str, *, lone_word: str) -> str:
    """Name the load and sample when we have them. Otherwise keep the day wording."""
    if _is_both_high(row):
        return (
            f"{_both_clause(row)}. That can point to a sample problem rather than the milk."
        )
    if _load_bit(row.get("load_number")) or _sample_bit(row):
        return f"{_sample_when(row)}{_named_pause(row)} {lone_word} {score}."
    return ""


def _bactoscan_comment(
    points: list[dict[str, Any]],
    loads: list[dict[str, Any]],
    *,
    window_end: dt.date,
    average: Any,
) -> str:
    series = _calendar_values(points, window_end=window_end, days=_SHORT_WINDOW_DAYS, key="bactoscan", dp=0)
    scored = _metric_loads(loads, "bactoscan")
    lone = _lone_extreme(scored, "bactoscan", line=_BACTO_HIGH, high=True, gap=15, ratio=1.8)
    if lone is not None:
        spike, rest = lone
        day = _parse_day(spike.get("sample_date"))
        when = _fmt_date(day) if day else "one day"
        same_day = [row for row in loads if _parse_day(row.get("sample_date")) == day]
        loads_that_day = [
            row
            for row in same_day
            if _num(row.get("litres_load")) or _num(row.get("litres_weighbridge"))
        ]
        score = _fmt_num(float(spike["bactoscan"]), 0)
        named = _named_score_opener(spike, score, lone_word="scored")
        if named:
            opener = named
        elif len(loads_that_day) >= 2:
            opener = f"One of the loads on {when} scored {score}."
        else:
            opener = f"The load on {when} scored {score}."
        return (
            opener
            + _sample_gap_sentence(same_day, spike)
            + f" The other loads this week scored {_fmt_range(rest, 0)},"
            " so the 3-day figure is a single high score."
            + _bactoscan_sample_detail(scored, skip_ids={id(spike)})
        )

    detail = _bactoscan_sample_detail(scored)
    high = _high_days(series, _BACTO_HIGH)
    quiet = [(day, value) for day, value in _present(series) if value < _BACTO_HIGH]
    if len(high) == 1:
        day, value = high[0]
        others = f" The other days were {_fmt_range([item[1] for item in quiet], 0)}." if quiet else ""
        same_day = [row for row in scored if _parse_day(row.get("sample_date")) == day]
        both = ""
        if len(same_day) >= 2 and all(float(row["bactoscan"]) >= _BACTO_HIGH for row in same_day):
            scores = _join_and(_fmt_num(float(row["bactoscan"]), 0) for row in same_day)
            both = f" Both loads that day were high ({scores})."
        return (
            f"BactoScan was {_fmt_num(value, 0)} on {_fmt_date(day)}.{both}{others}"
            " The 3-day figure is one high day rather than a high run."
            + detail
        )

    last3 = series[-3:]
    earlier = [value for _day, value in series[:-3] if value is not None and value >= _BACTO_HIGH]
    if len(last3) == 3 and all(value is not None and value >= _BACTO_HIGH for _day, value in last3) and not earlier:
        listed = _fmt_dated([(day, value) for day, value in last3 if value is not None], 0)
        earlier_vals = [value for _day, value in series[:-3] if value is not None]
        tail = f" Earlier in the week they were {_fmt_range(earlier_vals, 0)}." if earlier_vals else ""
        return f"The last three days were all {_BACTO_HIGH} or higher: {listed}.{tail}" + detail

    if len(high) >= 2:
        return (
            f"BactoScan was {_BACTO_HIGH} or higher on {_fmt_dated(high, 0)},"
            " so this is a run of high results rather than one bad load."
            + detail
        )

    avg = _num(average)
    if avg is not None:
        return f"The 3-day BactoScan average is {_fmt_num(avg, 0)}." + detail
    return "BactoScan is on the alert line." + detail


def _scc_comment(
    points: list[dict[str, Any]],
    loads: list[dict[str, Any]],
    *,
    window_end: dt.date,
    recent: Any,
    baseline: Any,
) -> str:
    series = _calendar_values(points, window_end=window_end, days=_SHORT_WINDOW_DAYS, key="scc", dp=0)
    scored = _metric_loads(loads, "scc")
    d7 = _num(recent)
    d30 = _num(baseline)
    rise = ""
    if d7 is not None and d30 is not None and d30 > 0:
        pct = int(round((d7 - d30) / d30 * 100))
        rise = f" The week is {pct}% above the 30-day average of {_fmt_num(d30, 0)}."

    lone = _lone_extreme(scored, "scc", line=_SCC_LEVEL, high=True, gap=80, ratio=1.5)
    if lone is not None:
        spike, rest = lone
        day = _parse_day(spike.get("sample_date"))
        when = _fmt_date(day) if day else "one day"
        score = _fmt_num(float(spike["scc"]), 0)
        named = _named_score_opener(spike, score, lone_word="had an SCC of")
        opener = named or f"One load on {when} had an SCC of {score}."
        return (
            opener
            + f" The other loads this week were {_fmt_range(rest, 0)}."
            + rise
            + _scc_sample_detail(scored, skip_ids={id(spike)})
        )

    detail = _scc_sample_detail(scored)
    high = [(day, value) for day, value in _present(series) if value > _SCC_LEVEL]
    quiet = [value for _day, value in _present(series) if value <= _SCC_LEVEL]
    if len(high) == 1:
        day, value = high[0]
        others = f" The other days were {_fmt_range(quiet, 0)}." if quiet else ""
        return f"SCC was {_fmt_num(value, 0)} on {_fmt_date(day)}.{others}{rise}" + detail
    if len(high) >= 2:
        if _scc_run_red([value for _day, value in series]):
            opener = f"SCC was over {_SCC_RUN} on each of the last {_SHORT_WINDOW_DAYS} days."
        else:
            opener = (
                f"SCC was above {_SCC_LEVEL} on "
                f"{_day_count_phrase(len(high), len(_present(series)) or len(high))}."
            )
        return opener + rise + detail
    return f"SCC is above {_SCC_LEVEL}.{rise}" + detail


def _fat_comment(
    points: list[dict[str, Any]],
    loads: list[dict[str, Any]],
    *,
    window_end: dt.date,
) -> str:
    series = _calendar_values(points, window_end=window_end, days=_SHORT_WINDOW_DAYS, key="butterfat_pct", dp=2)
    scored = _metric_loads(loads, "butterfat_pct")
    lone = _lone_extreme(scored, "butterfat_pct", line=_FAT_LOW, high=False, gap=0.25, ratio=1.08)
    if lone is not None:
        spike, rest = lone
        day = _parse_day(spike.get("sample_date"))
        when = _fmt_date(day) if day else "one day"
        return (
            f"One load on {when} was {_fmt_num(float(spike['butterfat_pct']), 2)}% fat."
            f" The other loads this week were {_fmt_range(rest, 2)}%,"
            " so the 7-day average is one low load."
        )

    low = _low_days(series, _FAT_LOW)
    quiet = [value for _day, value in _present(series) if value > _FAT_LOW]
    if len(low) == 1:
        day, value = low[0]
        others = f" The other days were {_fmt_range(quiet, 2)}%." if quiet else ""
        return (
            f"Fat was {_fmt_num(value, 2)}% on {_fmt_date(day)}.{others}"
            " The 7-day average is being pulled down by one day."
        )
    if len(low) >= 2:
        values = [value for _day, value in low]
        return (
            f"Fat was {_FAT_LOW:.1f}% or below on {_day_count_phrase(len(low), len(_present(series)) or len(low))}"
            f" ({_fmt_range(values, 2)}%)."
        )
    return f"Fat is at or below {_FAT_LOW:.1f}%."


def _temp_comment(points: list[dict[str, Any]], *, window_end: dt.date) -> str:
    series = _calendar_values(points, window_end=window_end, days=4, key="temp_c", dp=1)
    readings = [(day, _half_up(value, 1)) for day, value in series if value is not None]
    if len(readings) >= 2:
        listed = _join_and(f"{_fmt_date(day)} {_fmt_num(value, 1)}°C" for day, value in readings)
        last = readings[-1][1]
        return f"Milk temperature rose each day and is now {_fmt_num(last, 1)}°C: {listed}."
    return "Milk temperature has been rising and is at 4.0°C or above."


def _farm_loads(loads: list[dict[str, Any]], farm: str, window_end: dt.date) -> list[dict[str, Any]]:
    return _loads_for(loads, farm, _window_start(window_end, _SHORT_WINDOW_DAYS), window_end)


def build_production_issues(
    *,
    farms: list[dict[str, Any]],
    trend: dict[str, list[dict[str, Any]]],
    loads: list[dict[str, Any]],
    window_end: dt.date,
) -> list[dict[str, Any]]:
    """Red production tiles, in farm order, with a comment for each."""
    issues: list[dict[str, Any]] = []
    by_farm = {str(row.get("farm") or "").upper(): row for row in farms}
    for farm, bundle in by_farm.items():
        points = list(trend.get(farm) or [])
        d7 = bundle.get("d7") or {}
        d30 = bundle.get("d30") or {}
        week_loads = _farm_loads(loads, farm, window_end)
        bactoscan_series = [
            value
            for _day, value in _calendar_values(
                points, window_end=window_end, days=_SHORT_WINDOW_DAYS, key="bactoscan", dp=0
            )
        ]
        temp_series = [
            value
            for _day, value in _calendar_values(
                points, window_end=window_end, days=4, key="temp_c", dp=1
            )
        ]
        scc_series = [
            value
            for _day, value in _calendar_values(
                points, window_end=window_end, days=_SHORT_WINDOW_DAYS, key="scc", dp=0
            )
        ]
        flags = (
            ("milk_per_cow", _milk_per_cow_red(d7.get("milk_per_cow"), d30.get("milk_per_cow"))),
            ("butterfat_pct", _fat_red(d7.get("butterfat_pct"))),
            ("bactoscan", _bactoscan_red(d7.get("bactoscan"), bactoscan_series)),
            ("scc", _scc_red(d7.get("scc"), d30.get("scc"), scc_series)),
            ("milk_temp", _temp_red(temp_series)),
        )
        for metric, is_red in flags:
            if not is_red:
                continue
            if metric == "milk_per_cow":
                comment = _milk_per_cow_comment(
                    farm,
                    points,
                    window_end=window_end,
                    baseline=d30.get("milk_per_cow"),
                    daily_average=_num(d7.get("milk_per_day")),
                    two_collections=farm in _TWO_COLLECTION_FARMS,
                )
            elif metric == "butterfat_pct":
                comment = _fat_comment(points, week_loads, window_end=window_end)
            elif metric == "bactoscan":
                comment = _bactoscan_comment(
                    points, week_loads, window_end=window_end, average=d7.get("bactoscan")
                )
            elif metric == "scc":
                comment = _scc_comment(
                    points,
                    week_loads,
                    window_end=window_end,
                    recent=d7.get("scc"),
                    baseline=d30.get("scc"),
                )
            else:
                comment = _temp_comment(points, window_end=window_end)
            issues.append(
                {
                    "farm": farm,
                    "metric": metric,
                    "label": _LABELS[metric],
                    "value": d7.get(metric),
                    "baseline": d30.get(metric),
                    "comment": comment,
                    "href": f"/milk-quality/collections?farm={farm}",
                }
            )
    return issues


def _rounded_litres(value: Any) -> int | None:
    number = _num(value)
    if number is None or number <= 0:
        return None
    return int(math.floor(number + 0.5))


def _weighbridge_gap(farm: str, litres: int, bridge: int) -> int | None:
    gap = abs(litres - bridge)
    if farm == "ALH":
        return gap if gap > _WEIGHBRIDGE_TOLERANCE_L else None
    if litres != bridge:
        return gap
    return None


def _load_gap_phrase(day: dt.date, load: Any, litres: int, bridge: int) -> str:
    load_bit = ""
    if load is not None and load != "":
        try:
            load_bit = f" load {int(load)}"
        except (TypeError, ValueError):
            load_bit = f" load {load}"
    return (
        f"{_fmt_date(day)}{load_bit} "
        f"(weighbridge {_fmt_litres(bridge)}, litres {_fmt_litres(litres)})"
    )


def _previous_month_start(today: dt.date) -> dt.date:
    """First day of the month before ``today``."""
    this_month = today.replace(day=1)
    return (this_month - dt.timedelta(days=1)).replace(day=1)


def _month_span(start: dt.date, today: dt.date) -> str:
    opening = start.strftime("%B")
    closing = today.strftime("%B")
    if opening == closing:
        return opening
    return f"{opening} and {closing}"


def _weighbridge_issues(
    rows: list[dict[str, Any]],
    *,
    start: dt.date,
    cutoff: dt.date,
    today: dt.date,
) -> list[dict[str, Any]]:
    """Loads in this month and the previous one whose weighbridge still does not agree.

    The last 7 days are left out, so a load still waiting on Müller is not listed.
    Parkes has no weighbridge. ALH is allowed 1,000 L. A missing weighbridge is
    not a mismatch: there is nothing to compare.
    """
    span = _month_span(start, today)
    found: dict[str, list[tuple[dt.date, Any, int, int, int]]] = {}
    for row in rows:
        farm = str(row.get("farm") or "").strip().upper()
        if not farm or farm == _PARKES_FARM:
            continue
        day = _parse_day(row.get("sample_date"))
        if day is None or day < start or day >= cutoff:
            continue
        if row.get("manual_match"):
            continue
        litres = _rounded_litres(row.get("litres_load"))
        bridge = _rounded_litres(row.get("litres_weighbridge"))
        if litres is None or bridge is None:
            continue
        gap = _weighbridge_gap(farm, litres, bridge)
        if gap is None:
            continue
        found.setdefault(farm, []).append((day, row.get("load_number"), litres, bridge, gap))

    issues: list[dict[str, Any]] = []
    for farm in ("ALH", "BNK", "SFR", "COF"):
        loads = found.get(farm) or []
        if not loads:
            continue
        loads.sort(key=lambda item: (item[0], item[1] if isinstance(item[1], int) else 0))
        largest = max(gap for _day, _load, _litres, _bridge, gap in loads)
        listed = _join_and(
            _load_gap_phrase(day, load, litres, bridge)
            for day, load, litres, bridge, _gap in loads
        )
        count = len(loads)
        loads_word = "load" if count == 1 else "loads"
        if farm == "ALH":
            verb = "is" if count == 1 else "are"
            lead = f"{count} {loads_word} in {span} {verb} more than 1,000 L from the litres"
        else:
            verb = "does not match" if count == 1 else "do not match"
            lead = f"{count} {loads_word} in {span} {verb} the litres"
        issues.append(
            {
                "farm": farm,
                "metric": "weighbridge",
                "label": _LABELS["weighbridge"],
                "value": count,
                "baseline": largest,
                "value_text": f"{count:,}",
                "baseline_text": f"{largest:,} L",
                "value_title": f"Loads in {span}, older than 7 days, whose weighbridge does not agree",
                "baseline_title": "Largest gap between weighbridge and litres",
                "comment": f"{lead}: {listed}.",
                "href": f"/milk-quality/collections?farm={farm}",
            }
        )
    return issues


def _load_phrase(day: dt.date, load: Any, litres: int) -> str:
    load_bit = ""
    if load is not None and load != "":
        try:
            load_bit = f" load {int(load)}"
        except (TypeError, ValueError):
            load_bit = f" load {load}"
    return f"{_fmt_date(day)}{load_bit} ({_fmt_litres(litres)} L)"


def _unmatched_weighbridge_issues(
    rows: list[dict[str, Any]],
    *,
    start: dt.date,
    cutoff: dt.date,
    today: dt.date,
) -> list[dict[str, Any]]:
    """A load with litres and no weighbridge, in the same window as a mismatch."""
    span = _month_span(start, today)
    found: dict[str, list[tuple[dt.date, Any, int]]] = {}
    for row in rows:
        farm = str(row.get("farm") or "").strip().upper()
        if farm not in _WEIGHBRIDGE_FARMS:
            continue
        day = _parse_day(row.get("sample_date"))
        if day is None or day < start or day >= cutoff:
            continue
        litres = _rounded_litres(row.get("litres_load"))
        bridge = _rounded_litres(row.get("litres_weighbridge"))
        if litres is None or bridge is not None:
            continue
        found.setdefault(farm, []).append((day, row.get("load_number"), litres))

    issues: list[dict[str, Any]] = []
    for farm in _WEIGHBRIDGE_FARMS:
        loads = found.get(farm) or []
        if not loads:
            continue
        loads.sort(key=lambda item: (item[0], item[1] if isinstance(item[1], int) else 0))
        largest = max(litres for _day, _load, litres in loads)
        listed = _join_and(_load_phrase(day, load, litres) for day, load, litres in loads)
        count = len(loads)
        loads_word = "load" if count == 1 else "loads"
        verb = "has" if count == 1 else "have"
        issues.append(
            {
                "farm": farm,
                "metric": "no_weighbridge",
                "label": _LABELS["no_weighbridge"],
                "value": count,
                "baseline": largest,
                "value_text": f"{count:,}",
                "baseline_text": f"{largest:,} L",
                "value_title": f"Loads in {span}, older than 7 days, with no weighbridge",
                "baseline_title": "Largest load with no weighbridge",
                "comment": f"{count} {loads_word} in {span} {verb} no weighbridge: {listed}.",
                "href": f"/milk-quality/collections?farm={farm}",
            }
        )
    return issues


class _OpenLoad(NamedTuple):
    day: dt.date
    load: Any
    litres: int


class _OpenBridge(NamedTuple):
    day: dt.date
    litres: int


def _dates_close(left: dt.date, right: dt.date) -> bool:
    """Same window the Collections page uses when a weighbridge looks for a load."""
    return abs((left - right).days) <= 1


def _weighbridge_upload_days(rows: list[dict[str, Any]]) -> dict[str, dt.date]:
    """Latest day that already has a weighbridge, per farm.

    A farm with no weighbridge of its own uses the latest day any other farm
    has one. That is the last upload. Parkes is left out: it has no weighbridge.
    """
    latest: dict[str, dt.date] = {}
    for row in rows:
        farm = str(row.get("farm") or "").strip().upper()
        if farm not in _WEIGHBRIDGE_FARMS:
            continue
        day = _parse_day(row.get("sample_date"))
        if day is None or _rounded_litres(row.get("litres_weighbridge")) is None:
            continue
        current = latest.get(farm)
        if current is None or day > current:
            latest[farm] = day
    if not latest:
        return {}
    shared = max(latest.values())
    return {farm: latest.get(farm, shared) for farm in _WEIGHBRIDGE_FARMS}


def _take_exact_matches(
    loads: list[_OpenLoad],
    bridges: list[_OpenBridge],
) -> tuple[list[_OpenLoad], list[_OpenBridge]]:
    """Drop a load that has one unassigned weighbridge of the same litres.

    The litres have to be exact, on the same day or the day either side, and
    the pairing has to be the only one. Two loads that could take the same
    weighbridge both stay open.
    """
    open_loads = list(loads)
    open_bridges = list(bridges)
    changed = True
    while changed and open_loads and open_bridges:
        changed = False
        for load in open_loads:
            hits = [
                bridge
                for bridge in open_bridges
                if bridge.litres == load.litres and _dates_close(load.day, bridge.day)
            ]
            if len(hits) != 1:
                continue
            bridge = hits[0]
            partners = [
                other
                for other in open_loads
                if other.litres == bridge.litres and _dates_close(other.day, bridge.day)
            ]
            if len(partners) != 1:
                continue
            open_loads.remove(load)
            open_bridges.remove(bridge)
            changed = True
            break
    return open_loads, open_bridges


def _closest_near_miss(load: _OpenLoad, bridges: list[_OpenBridge]) -> _OpenBridge | None:
    """An unassigned weighbridge that looks like this load but is not its litres."""
    from services.muller_collections_import import weighbridge_fits

    best: _OpenBridge | None = None
    best_key: tuple[int, int] | None = None
    for bridge in bridges:
        if bridge.litres == load.litres or not _dates_close(load.day, bridge.day):
            continue
        if not weighbridge_fits(load.litres, bridge.litres):
            continue
        key = (abs(load.litres - bridge.litres), abs((load.day - bridge.day).days))
        if best_key is None or key < best_key:
            best = bridge
            best_key = key
    return best


def _near_miss_sentence(load: _OpenLoad, bridge: _OpenBridge) -> str:
    phrase = _load_phrase(load.day, load.load, load.litres)
    amount = _fmt_litres(bridge.litres)
    if bridge.day == load.day:
        where = f"an unassigned weighbridge of {amount} L"
    else:
        where = f"an unassigned weighbridge of {amount} L on {_fmt_date(bridge.day)}"
    return f"{phrase} looks like it could match {where} but is not the exact litres."


def _missing_weighbridge_issues(
    rows: list[dict[str, Any]],
    *,
    start: dt.date,
    today: dt.date,
) -> list[dict[str, Any]]:
    """Loads from the day before the last weighbridge upload, or earlier, with no match.

    The upload day is the latest collection date that already has a weighbridge.
    Loads on that day, or after it, are left out: the upload may not include them
    yet. A match is the same litres, including an unassigned weighbridge on that
    day or the day either side. A weighbridge that only looks close is named in
    the note and does not count as a match. Parkes is left out.
    """
    uploads = _weighbridge_upload_days(rows)
    if not uploads:
        return []
    span = _month_span(start, today)
    open_loads: dict[str, list[_OpenLoad]] = {}
    orphans: dict[str, list[_OpenBridge]] = {}
    for row in rows:
        farm = str(row.get("farm") or "").strip().upper()
        if farm not in _WEIGHBRIDGE_FARMS:
            continue
        day = _parse_day(row.get("sample_date"))
        if day is None:
            continue
        litres = _rounded_litres(row.get("litres_load"))
        bridge = _rounded_litres(row.get("litres_weighbridge"))
        if litres is None and bridge is not None:
            orphans.setdefault(farm, []).append(_OpenBridge(day, bridge))
            continue
        if litres is None or bridge is not None or row.get("manual_match"):
            continue
        upload = uploads.get(farm)
        if upload is None or day < start or day >= upload:
            continue
        open_loads.setdefault(farm, []).append(_OpenLoad(day, row.get("load_number"), litres))

    issues: list[dict[str, Any]] = []
    for farm in _WEIGHBRIDGE_FARMS:
        upload = uploads.get(farm)
        if upload is None:
            continue
        loads, bridges = _take_exact_matches(
            open_loads.get(farm) or [],
            orphans.get(farm) or [],
        )
        if not loads:
            continue
        loads.sort(key=lambda item: (item.day, item.load if isinstance(item.load, int) else 0))
        notes = []
        for load in loads:
            near = _closest_near_miss(load, bridges)
            if near is not None:
                notes.append(_near_miss_sentence(load, near))
        largest = max(load.litres for load in loads)
        listed = _join_and(_load_phrase(load.day, load.load, load.litres) for load in loads)
        count = len(loads)
        loads_word = "load" if count == 1 else "loads"
        verb = "has" if count == 1 else "have"
        comment = (
            f"{count} {loads_word} in {span} {verb} no matching weighbridge "
            f"from the day before the last upload ({_fmt_date(upload)}) or earlier: {listed}."
        )
        if notes:
            comment = f"{comment} {' '.join(notes)}"
        issues.append(
            {
                "farm": farm,
                "metric": "missing_weighbridge",
                "label": _LABELS["missing_weighbridge"],
                "value": count,
                "baseline": largest,
                "value_text": f"{count:,}",
                "baseline_text": f"{largest:,} L",
                "value_title": (
                    f"Loads from the day before the last weighbridge upload "
                    f"({_fmt_date(upload)}) or earlier, with no matching weighbridge"
                ),
                "baseline_title": "Largest load with no matching weighbridge",
                "comment": comment,
                "href": f"/milk-quality/collections?farm={farm}",
            }
        )
    return issues


def _row_litres(row: dict[str, Any]) -> int | None:
    litres = _rounded_litres(row.get("litres_load"))
    if litres is None:
        return _rounded_litres(row.get("litres_weighbridge"))
    return litres


def _same_shift(actual: int, target: int) -> bool:
    """True when two litre swings point the same way and are about the same size."""
    if actual == 0 or target == 0 or (actual > 0) != (target > 0):
        return False
    allowance = max(_WEIGHBRIDGE_TOLERANCE_L, int(round(abs(target) * 0.15)))
    return abs(actual - target) <= allowance


def _swing_sentence(
    day: dt.date,
    previous: dt.date,
    current: int,
    before: int,
    ordered: list[dt.date],
    totals: dict[dt.date, int],
) -> str:
    gap = current - before
    percent = int(round(100 * abs(gap) / before))
    direction = "above" if gap > 0 else "below"
    kind = "extra" if gap > 0 else "missing"
    lead = (
        f"{_fmt_date(day)} was {_fmt_litres(current)} L, {percent}% {direction} "
        f"{_fmt_date(previous)} ({_fmt_litres(before)} L)"
    )
    notes: list[str] = []
    previous_at = ordered.index(previous)
    if previous_at > 0:
        earlier = ordered[previous_at - 1]
        earlier_litres = totals[earlier]
        previous_shift = before - earlier_litres
        moved = _same_shift(previous_shift, -gap) or _same_shift(
            current - earlier_litres, -previous_shift
        )
        if moved and previous_shift != 0:
            if previous_shift > 0:
                notes.append(
                    f"the missing litres look like they were on {_fmt_date(previous)}, "
                    f"which was {_fmt_litres(previous_shift)} L above {_fmt_date(earlier)}"
                )
            else:
                notes.append(
                    f"the extra litres look like they came from {_fmt_date(previous)}, "
                    f"which was {_fmt_litres(-previous_shift)} L below {_fmt_date(earlier)}"
                )
    day_at = ordered.index(day)
    if day_at + 1 < len(ordered):
        nxt = ordered[day_at + 1]
        nxt_litres = totals[nxt]
        if _same_shift(nxt_litres - before, -gap):
            if gap < 0:
                notes.append(
                    f"the missing litres look like they were entered on {_fmt_date(nxt)} "
                    f"({_fmt_litres(nxt_litres)} L)"
                )
            else:
                notes.append(
                    f"the extra litres look like they came from {_fmt_date(nxt)} "
                    f"({_fmt_litres(nxt_litres)} L)"
                )
    if not notes:
        return f"{lead}. The day before and the day after do not account for the {kind} litres."
    return f"{lead}. {_join_and(note[0].upper() + note[1:] for note in notes)}."


def _day_swing_issues(
    rows: list[dict[str, Any]],
    *,
    start: dt.date,
    cutoff: dt.date,
) -> list[dict[str, Any]]:
    """A day's litres more than 10% off the previous collection day.

    One tile per farm. The comment checks the day before and the day after for
    the same number of litres the other way. Parkes uses this tile too.
    """
    totals: dict[str, dict[dt.date, int]] = {}
    for row in rows:
        farm = str(row.get("farm") or "").strip().upper()
        if farm not in _COLLECTION_FARMS:
            continue
        day = _parse_day(row.get("sample_date"))
        litres = _row_litres(row)
        if day is None or litres is None:
            continue
        bucket = totals.setdefault(farm, {})
        bucket[day] = bucket.get(day, 0) + litres

    issues: list[dict[str, Any]] = []
    for farm in _COLLECTION_FARMS:
        by_day = totals.get(farm) or {}
        ordered = sorted(by_day)
        swings: list[tuple[dt.date, dt.date, int, int]] = []
        for index, day in enumerate(ordered):
            if index == 0 or day < start or day >= cutoff:
                continue
            previous = ordered[index - 1]
            before = by_day[previous]
            current = by_day[day]
            if before <= 0:
                continue
            if abs(current - before) / before <= _DAY_SWING:
                continue
            # A day that only returns to the day before last is the other side of
            # that swing, not a second problem.
            if index >= 2:
                earlier_litres = by_day[ordered[index - 2]]
                if earlier_litres > 0 and abs(current - earlier_litres) / earlier_litres <= _DAY_SWING:
                    continue
            swings.append((day, previous, current, before))
        if not swings:
            continue
        sentences = [
            _swing_sentence(day, previous, current, before, ordered, by_day)
            for day, previous, current, before in swings
        ]
        if len(swings) == 1:
            day, previous, current, before = swings[0]
            issues.append(
                {
                    "farm": farm,
                    "metric": "collection",
                    "label": _LABELS["collection"],
                    "value": current,
                    "baseline": before,
                    "value_text": f"{current:,}",
                    "baseline_text": f"{before:,}",
                    "value_title": f"Litres on {_fmt_date(day)}",
                    "baseline_title": f"Litres on the previous collection day, {_fmt_date(previous)}",
                    "comment": sentences[0],
                    "href": f"/milk-quality/collections?farm={farm}",
                }
            )
            continue
        worst = max(swings, key=lambda item: abs(item[2] - item[3]) / item[3])
        worst_percent = int(round(100 * abs(worst[2] - worst[3]) / worst[3]))
        issues.append(
            {
                "farm": farm,
                "metric": "collection",
                "label": _LABELS["collection"],
                "value": len(swings),
                "baseline": worst_percent,
                "value_text": f"{len(swings):,}",
                "baseline_text": f"{worst_percent}%",
                "value_title": "Days more than 10% off the previous collection day",
                "baseline_title": "Largest change against the previous day",
                "comment": " ".join(sentences),
                "href": f"/milk-quality/collections?farm={farm}",
            }
        )
    return issues


def _parkes_collected_days(rows: list[dict[str, Any]], *, last_day: dt.date) -> set[dt.date]:
    collected: set[dt.date] = set()
    for row in rows:
        if str(row.get("farm") or "").strip().upper() != _PARKES_FARM:
            continue
        day = _parse_day(row.get("sample_date"))
        if day is None or day > last_day:
            continue
        litres = _rounded_litres(row.get("litres_load"))
        if litres is not None and litres > 0:
            collected.add(day)
    return collected


def _missing_day_phrase(days: list[dt.date]) -> str:
    """Name each gap, joining consecutive days into one span."""
    spans: list[tuple[dt.date, dt.date]] = []
    start = previous = days[0]
    for day in days[1:]:
        if day == previous + dt.timedelta(days=1):
            previous = day
            continue
        spans.append((start, previous))
        start = previous = day
    spans.append((start, previous))
    parts = [
        _fmt_date(opening) if opening == closing else f"{_fmt_date(opening)} to {_fmt_date(closing)}"
        for opening, closing in spans
    ]
    return _join_and(parts)


def _parkes_missing_issue(
    rows: list[dict[str, Any]],
    *,
    start: dt.date,
    last_day: dt.date,
) -> dict[str, Any] | None:
    """A Parkes calendar day in this month or the last with no litres.

    The newest day included is 7 days ago, so a collection still being entered
    is not listed.
    """
    if last_day < start:
        return None
    collected = _parkes_collected_days(rows, last_day=last_day)
    missing: list[dt.date] = []
    day = start
    while day <= last_day:
        if day not in collected:
            missing.append(day)
        day += dt.timedelta(days=1)
    if not missing:
        return None

    latest = missing[-1]
    count = len(missing)
    named = _missing_day_phrase(missing)
    if count == 1:
        return {
            "farm": _PARKES_FARM,
            "metric": "no_collection",
            "label": _LABELS["no_collection"],
            "value": 1,
            "baseline": None,
            "value_text": "1",
            "baseline_text": _fmt_date(latest),
            "value_title": "Days with no load, up to 7 days ago",
            "baseline_title": "The day with no load",
            "comment": f"No load on {named}.",
            "href": "/milk-quality/collections?farm=PRK",
        }
    return {
        "farm": _PARKES_FARM,
        "metric": "no_collection",
        "label": _LABELS["no_collection"],
        "value": count,
        "baseline": None,
        "value_text": f"{count:,}",
        "baseline_text": _fmt_date(latest),
        "value_title": "Days with no load, up to 7 days ago",
        "baseline_title": "The latest day with no load",
        "comment": f"No load on {named}.",
        "href": "/milk-quality/collections?farm=PRK",
    }


def collection_issues(rows: list[dict[str, Any]], *, today: dt.date) -> list[dict[str, Any]]:
    """Weighbridge gaps, a missing upload, a day far off the day before, and a Parkes day with no load."""
    cutoff = today - dt.timedelta(days=7)
    start = _previous_month_start(today)
    issues = _weighbridge_issues(
        rows,
        start=start,
        cutoff=cutoff,
        today=today,
    )
    issues.extend(
        _unmatched_weighbridge_issues(rows, start=start, cutoff=cutoff, today=today)
    )
    issues.extend(_missing_weighbridge_issues(rows, start=start, today=today))
    issues.extend(_day_swing_issues(rows, start=start, cutoff=cutoff))
    missing = _parkes_missing_issue(rows, start=start, last_day=cutoff)
    if missing is not None:
        issues.append(missing)
    return issues
