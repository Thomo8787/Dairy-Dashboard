"""Home issue when a 21-day rate falls 5 points under the previous six windows.

Heat detection uses the newest window, including windows that have not been
pregnancy-checked. Pregnancy rate uses the newest window that still has
pregnancies. A pregnancy rate of 0 with nobody left eligible is ignored.

One issue is raised for the whole herd. Each farm that dropped is one line.
A farm that drops on both rates is still one line. A point or two is not listed.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import CowEvent, HerdInventory, HerdPregRate
from services.farms import HERD_FARM_OPTIONS
from services.preg_rate_report import (
    PRIOR_WINDOWS,
    _average_title,
    _day,
    _heat_known,
    _mean,
    _pregnancy_known,
    _prior,
    _latest,
    _rows_by_farm,
)

DROP_POINTS = 5
_WINDOW_DAYS = 21
_COUNT_DROP = 1
_CANNOT_SPLIT = "The herd events and inventory cannot split this window by lactation."
_KNOWN_FARMS = set(HERD_FARM_OPTIONS)


def _pct_text(value: float) -> str:
    shown = round(float(value), 2)
    if abs(shown - round(shown)) < 1e-9:
        return f"{int(round(shown))}%"
    if abs(shown * 10 - round(shown * 10)) < 1e-6:
        return f"{shown:.1f}%"
    return f"{shown:.2f}%"


def _gap_text(gap: float) -> str:
    shown = round(gap, 1)
    if abs(shown - round(shown)) < 0.05:
        number = int(round(shown))
        unit = "point" if number == 1 else "points"
        return f"{number} {unit}"
    return f"{shown:.1f} points"


def _count_text(value: float) -> str:
    shown = round(float(value), 2)
    if abs(shown - round(shown)) < 1e-9:
        return str(int(round(shown)))
    if abs(shown * 10 - round(shown * 10)) < 1e-6:
        return f"{shown:.1f}"
    return f"{shown:.2f}"


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number != int(number):
        return None
    return int(number)


def _as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return None


def _animal(cow_id: Any, etag: Any) -> str | None:
    if cow_id:
        return str(cow_id)
    if etag:
        return f"etag:{etag}"
    return None


def _window_start(end: dt.date) -> dt.date:
    return end - dt.timedelta(days=_WINDOW_DAYS - 1)


def _nearest_pct(numer: int, denom: int) -> int:
    return int(math.floor((100.0 * numer / denom) + 0.5))


def _assess(
    rows: list[HerdPregRate],
    known,
    field: str,
) -> dict[str, Any] | None:
    latest = _latest(rows, known)
    if latest is None:
        return None
    prior = _prior(rows, latest, known)
    if len(prior) < PRIOR_WINDOWS:
        return None
    value = getattr(latest, field)
    baseline = _mean([getattr(row, field) for row in prior if getattr(row, field) is not None])
    if value is None or baseline is None:
        return None
    gap = float(baseline) - float(value)
    if gap < DROP_POINTS:
        return None
    return {
        "row": latest,
        "prior": prior,
        "value": int(value),
        "baseline": float(baseline),
        "gap": gap,
    }


def _heat_phrase(row: HerdPregRate) -> str:
    heat = _as_int(row.heat_detection_pct)
    if heat is None and row.breed_eligible and row.bred is not None and row.breed_eligible > 0:
        heat = _nearest_pct(int(row.bred), int(row.breed_eligible))
    if heat is None:
        return "Heat detection for that window is not available"
    return f"Heat detection in that window was {heat}%"


def _conception_phrase(row: HerdPregRate) -> str:
    """Pregnancies divided by the number bred in the same window."""
    if row.bred is None or row.pregnant is None:
        return "Conception rate is not available for that window."
    if row.bred <= 0:
        return "Conception rate is not available because no cows were bred in that window."
    rate = _nearest_pct(int(row.pregnant), int(row.bred))
    return f"conception was {rate}% ({int(row.pregnant)} of {int(row.bred)} bred)"


def _pregnancy_comment(drop: dict[str, Any]) -> str:
    row = drop["row"]
    lead = (
        f"Pregnancy rate for the window ending {_day(row.window_date)} is {drop['value']}%, "
        f"{_gap_text(drop['gap'])} under the average of the previous six windows "
        f"({_pct_text(drop['baseline'])})."
    )
    heat = _heat_phrase(row)
    conception = _conception_phrase(row)
    if conception.startswith("conception"):
        return f"{lead} {heat} and {conception}."
    return f"{lead} {heat}. {conception}"


def _bred_phrase(count: int) -> str:
    noun = "cow" if count == 1 else "cows"
    return f"{count} {noun} bred"


def _group_clause(name: str, latest: int, average: float) -> tuple[str, bool]:
    dropped = average - latest >= _COUNT_DROP
    counts = (
        f"{_bred_phrase(latest)}, against an average of {_count_text(average)} "
        "in the previous six windows"
    )
    if dropped:
        return f"{name} dropped: {counts}.", True
    return f"{name}: {counts}.", False


def _groups_sentence(latest_first: int, avg_first: float, latest_older: int, avg_older: float) -> str:
    first, first_dropped = _group_clause("Lactation 1", latest_first, avg_first)
    older, older_dropped = _group_clause("Lactation greater than 3", latest_older, avg_older)
    sentence = f"{first} {older}"
    if not first_dropped and not older_dropped:
        sentence += " Neither group dropped."
    return sentence


def _inventory_lact(db: Session, farms: list[str]) -> dict[tuple[str, str], tuple[int, dt.date | None]]:
    found: dict[tuple[str, str], tuple[int, dt.date | None]] = {}
    rows = db.execute(
        select(
            HerdInventory.farm,
            HerdInventory.cow_id,
            HerdInventory.etag,
            HerdInventory.lact,
            HerdInventory.fdat,
        ).where(HerdInventory.farm.in_(farms))
    ).all()
    for farm, cow_id, etag, lact, fdat in rows:
        animal = _animal(cow_id, etag)
        number = _as_int(lact)
        if not farm or animal is None or number is None:
            continue
        key = (farm, animal)
        if key not in found:
            found[key] = (number, _as_date(fdat))
    return found


def _resolve_lact(
    event_lact: Any,
    inventory: tuple[int, dt.date | None] | None,
    bred_on: dt.date,
) -> int | None:
    number = _as_int(event_lact)
    if number is not None:
        return number
    # Inventory is today's lactation. Use it only when this breeding is still
    # in that lactation, which we can see from the fresh date.
    if inventory is None:
        return None
    inv_lact, fresh = inventory
    if fresh is None or fresh > bred_on:
        return None
    return inv_lact


def _window_counts(
    breedings: list[tuple[dt.date, str, int | None]],
    row: HerdPregRate,
) -> tuple[int, int] | None:
    """Distinct cows bred in this window, split into lactation 1 and lactation > 3.

    The file's bred count is the check. If events and inventory cannot place
    every cow, or the count does not match the file, there is no split.
    Heifers (lactation 0) are left out of the cow total.
    """
    if row.bred is None:
        return None
    start = _window_start(row.window_date)
    seen: dict[str, int | None] = {}
    for day, animal, lact in breedings:
        if day < start or day > row.window_date:
            continue
        previous = seen.get(animal)
        if previous is not None and lact is not None and previous != lact:
            return None
        if animal not in seen:
            seen[animal] = lact
    if any(lact is None for lact in seen.values()):
        return None
    cows = {animal: lact for animal, lact in seen.items() if lact is not None and lact >= 1}
    if len(cows) != int(row.bred):
        return None
    first = sum(1 for lact in cows.values() if lact == 1)
    older = sum(1 for lact in cows.values() if lact > 3)
    return first, older


def _split_for_farm(
    breedings: list[tuple[dt.date, str, int | None]],
    drop: dict[str, Any],
) -> str:
    windows = list(drop["prior"]) + [drop["row"]]
    counts: list[tuple[int, int]] = []
    for row in windows:
        found = _window_counts(breedings, row)
        if found is None:
            return _CANNOT_SPLIT
        counts.append(found)
    prior = counts[:-1]
    latest_first, latest_older = counts[-1]
    avg_first = sum(item[0] for item in prior) / len(prior)
    avg_older = sum(item[1] for item in prior) / len(prior)
    return _groups_sentence(latest_first, avg_first, latest_older, avg_older)


def _heat_splits(db: Session, jobs: list[tuple[str, dict[str, Any]]]) -> dict[str, str]:
    if not jobs:
        return {}
    starts = []
    ends = []
    for _farm, drop in jobs:
        windows = list(drop["prior"]) + [drop["row"]]
        starts.append(_window_start(windows[0].window_date))
        ends.append(windows[-1].window_date)
    farms = [farm for farm, _drop in jobs]
    inventory = _inventory_lact(db, farms)
    events = db.execute(
        select(
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.lact,
            CowEvent.event_date,
        )
        .where(CowEvent.event == "BRED")
        .where(CowEvent.farm.in_(farms))
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= min(starts))
        .where(CowEvent.event_date <= max(ends))
    ).all()
    by_farm: dict[str, list[tuple[dt.date, str, int | None]]] = {farm: [] for farm in farms}
    for farm, cow_id, etag, lact, event_date in events:
        day = _as_date(event_date)
        animal = _animal(cow_id, etag)
        if farm not in by_farm or day is None or animal is None:
            continue
        by_farm[farm].append((day, animal, _resolve_lact(lact, inventory.get((farm, animal)), day)))
    return {farm: _split_for_farm(by_farm.get(farm) or [], drop) for farm, drop in jobs}


def _titles(kind: str, drop: dict[str, Any]) -> tuple[str, str]:
    row = drop["row"]
    if kind == "pregnancy":
        return (
            f"21-day pregnancy rate for the window ending {_day(row.window_date)}",
            _average_title("pregnancy rate", drop["prior"]),
        )
    return (
        f"Heat detection rate for the window ending {_day(row.window_date)}",
        _average_title("heat detection rate", drop["prior"]),
    )


def _farm_issue(
    farm: str,
    pregnancy: dict[str, Any] | None,
    heat: dict[str, Any] | None,
    split: str | None,
) -> dict[str, Any]:
    href = f"/fertility/pregnancy-rates?farm={farm}"
    if pregnancy is not None and heat is not None:
        value_title, _preg_base = _titles("pregnancy", pregnancy)
        heat_title, _heat_base = _titles("heat", heat)
        comment = f"{_pregnancy_comment(pregnancy)} {_heat_comment(heat, split or _CANNOT_SPLIT)}"
        return {
            "farm": farm,
            "metric": "21_day_rates",
            "label": "21-day rates",
            "value": pregnancy["value"],
            "baseline": round(pregnancy["baseline"], 2),
            "value_text": f"{_pct_text(pregnancy['value'])} · {_pct_text(heat['value'])}",
            "baseline_text": f"{_pct_text(pregnancy['baseline'])} · {_pct_text(heat['baseline'])}",
            "value_title": f"{value_title}. {heat_title}",
            "baseline_title": "Average of the previous six windows for each rate",
            "comment": comment,
            "href": href,
        }
    if pregnancy is not None:
        value_title, baseline_title = _titles("pregnancy", pregnancy)
        return {
            "farm": farm,
            "metric": "pregnancy_rate",
            "label": "Pregnancy rate",
            "value": pregnancy["value"],
            "baseline": round(pregnancy["baseline"], 2),
            "value_text": _pct_text(pregnancy["value"]),
            "baseline_text": _pct_text(pregnancy["baseline"]),
            "value_title": value_title,
            "baseline_title": baseline_title,
            "comment": _pregnancy_comment(pregnancy),
            "href": href,
        }
    assert heat is not None
    value_title, baseline_title = _titles("heat", heat)
    return {
        "farm": farm,
        "metric": "heat_detection",
        "label": "Heat detection",
        "value": heat["value"],
        "baseline": round(heat["baseline"], 2),
        "value_text": _pct_text(heat["value"]),
        "baseline_text": _pct_text(heat["baseline"]),
        "value_title": value_title,
        "baseline_title": baseline_title,
        "comment": _heat_comment(heat, split or _CANNOT_SPLIT),
        "href": href,
    }


def _heat_comment(drop: dict[str, Any], split: str) -> str:
    row = drop["row"]
    return (
        f"Heat detection for the window ending {_day(row.window_date)} is {drop['value']}%, "
        f"{_gap_text(drop['gap'])} under the average of the previous six windows "
        f"({_pct_text(drop['baseline'])}). {split}"
    )


def _line_text(issue: dict[str, Any]) -> str:
    comment = str(issue.get("comment") or "")
    if comment:
        comment = comment[0].lower() + comment[1:]
    return f"{issue['farm']} {comment}".strip()


def _pack(issues: list[dict[str, Any]]) -> dict[str, Any] | None:
    """One issue. Several farms become one tile whose note has a line each."""
    if not issues:
        return None
    if len(issues) == 1:
        one = dict(issues[0])
        one.pop("line_text", None)
        one.pop("lines", None)
        return one
    rows = []
    for issue in issues:
        row = dict(issue)
        row.pop("lines", None)
        row["line_text"] = _line_text(row)
        rows.append(row)
    return {
        "farm": "Farms",
        "metric": "21_day_rates",
        "label": "21-day rates",
        "value": len(rows),
        "baseline": None,
        "value_text": str(len(rows)),
        "baseline_text": "farms",
        "value_title": (
            "Farms whose latest 21-day pregnancy rate or heat detection rate "
            "is at least 5 points under the previous six windows"
        ),
        "baseline_title": "One line per farm",
        "comment": "\n".join(row["line_text"] for row in rows),
        "href": "/fertility/pregnancy-rates",
        "lines": rows,
    }


def apply_farm_visibility(issue: dict[str, Any], allowed: set[str] | None) -> dict[str, Any] | None:
    """Keep only the lines for farms this user can see. None means every farm."""
    lines = issue.get("lines")
    if not isinstance(lines, list) or not lines:
        farm = str(issue.get("farm") or "").strip().upper()
        if allowed is not None and farm in _KNOWN_FARMS and farm not in allowed:
            return None
        return issue
    if allowed is None:
        return issue
    kept = []
    for line in lines:
        farm = str((line or {}).get("farm") or "").strip().upper()
        if farm in _KNOWN_FARMS and farm not in allowed:
            continue
        kept.append(line)
    return _pack(kept)


def fertility_rate_issues(db: Session) -> list[dict[str, Any]]:
    """The 21-day rate issue, or nothing when no farm is 5 points under."""
    grouped = _rows_by_farm(db, list(HERD_FARM_OPTIONS))
    drops: list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]] = []
    for farm in HERD_FARM_OPTIONS:
        rows = grouped.get(farm) or []
        pregnancy = _assess(rows, _pregnancy_known, "pregnancy_pct")
        heat = _assess(rows, _heat_known, "heat_detection_pct")
        if pregnancy is None and heat is None:
            continue
        drops.append((farm, pregnancy, heat))
    splits = _heat_splits(db, [(farm, heat) for farm, _pregnancy, heat in drops if heat is not None])
    issues = [
        _farm_issue(farm, pregnancy, heat, splits.get(farm))
        for farm, pregnancy, heat in drops
    ]
    packed = _pack(issues)
    if packed is None:
        return []
    return [packed]
