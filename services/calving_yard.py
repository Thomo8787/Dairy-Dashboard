"""Calving Yard tiles on Home.

The tab is split like Youngstock Health: Dairy calves, then beef for
ALH, COF, SFR, and PRK. Each section gets the same tiles. Calves are
all born at ALH. A beef calf recorded as BNK is counted with ALH,
because those cows go back to BNK after calving. There is no BNK
section on this tab.

Most tiles are the last 7 days over the last 30 days, the same windows
as the Youngstock SenseHub and Colostrum Quality tiles. Today and the
days before it are included. A blank value is left out. A window with
no stored value stays empty.

Days in close up is the close-up stay. On SFR that stay is pens 309
and 311. On PRK it is pen 207. On COF, Cherry Orchard, it is pen 86.
Cows on those farms count that listed-pen stay. Heifers who have a
MOVE into that farm's close-up pen count that stay and ignore EDAT.
Heifers with no MOVE into the close-up pen count from EDAT (entry
date) until they freshen. A heifer stay over 40 days is left out.
Days run from when she entered the first of those pens until she
freshened. A move between those pens does not restart the clock.
ALH and BNK keep the last-pen rule: the days in the pen she was in
when she freshened. That pen is the from-pen of the first MOVE after
the FRESH, or the to-pen of the last MOVE before it, or the PEN stored
on the events. Days then run from the MOVE or TOCLOSE that put her in
that pen.
The fresh is counted in a section when a calf in that section was born
to that dam. Heifers are LACT 1. Cows are LACT above 1. Each group has
its own tile, still the last 7 days over the last 30 days. A FRESH with
no LACT, or with LACT 0, is left out of both tiles.

Colostrum Yield is COLYD on the FRESH event. Colostrum Score is DCOL on
that same event. Average Birth Weight is BRTHW from the BORN file.

Calving Ease is EASE on the BORN file. The main figure is the average
ease of calves born in the last 30 days. The figure underneath is the
average over the 90 days before that. A blank EASE is left out.

Total Protein uses the same DairyComp STP calf events and protein
value as Events → Total Protein. The main figure is the count of
animals with total protein 5 and under in the last 7 days. The figure
underneath is the 5-and-under count in the 28 days before those 7 days,
divided by 4.

Technician figures match the dam on the birth to the FRESH event for
that dam, and use the technician on the fresh event. Birth weight,
colostrum yield, colostrum score, and calving ease by technician all
use that match. Each of those figures is the last 7 days over the last
30 days, the same windows as Birth weight by Technician.

Total Protein by technician uses the same DairyComp STP tests as
Events → Total Protein: calves (LACT 0), age 0–7 days, and the protein
value already read from the event. Each test is traced from the calf
to its birth, then to the dam on that birth, then to the dam's FRESH
on the calf's birth date. The technician is the one on that fresh.
The main figure is the percent of those calves 5 and under in the last
30 days. The figure underneath is that same share over the 90 days
before that, which is the 30-day average for those 90 days. A test
with no protein value is left out.

The Home tile save stores these figures with the other herd tiles,
including the technician figures. Opening Home reads the saved figures.
The technician page reads the same saved figures. A snapshot from
before those technician figures, from before Total Protein, or from
before this calf-to-fresh match, is filled once, then later opens
only read them.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.conception_matches import load_matches, match_map
from services.database import CowEvent, HerdBirth
from services.duplicate_animals import ear_tag_key
from services.event_farms import EventFarmHistory, farms_sharing_file
from services.events_common import calf_tile_farm
from services.farms import HERD_FARM_OPTIONS
from services.herd_import_utils import CATEGORY_BEEF, CATEGORY_DAIRY, category_from_birth
from services.stp_report import (
    STP_BREED_BEEF,
    STP_BREED_DAIRY,
    STP_EVENT,
    STP_MAX_AGE_DAYS,
    _parse_protein_value,
    _stp_filters,
    classify_stp_breed,
)

MOVE_REMARK = re.compile(r"^F(\d{3})T(\d{3})$")
_RECENT_DAYS = 7
_HISTORY_DAYS = 30
_EASE_RECENT_DAYS = 30
_EASE_PRIOR_DAYS = 90
_PROTEIN_PRIOR_DAYS = 28
_PROTEIN_FIVE_AND_UNDER = 5.0
_PEN_EVENTS = ("FRESH", "MOVE", "TOCLOSE", "DRY")
_CLOSE_UP_HEIFERS = "days_in_close_up_heifers"
_CLOSE_UP_COWS = "days_in_close_up_cows"
# Saved snapshots from the LACT 0 / LACT above 0 split are filled once.
_CLOSE_UP_SPLIT = "lact-1"
# Saved snapshots from the COF-only heifer EDAT count are filled once.
_CLOSE_UP_RULE = "heifer-edat"
# Saved snapshots from the exact STP birth-date join are filled once.
_TECH_PROTEIN_MATCH = "calf-dam-fresh"
# Saved snapshots from the previous Total Protein cutoff are filled once.
_PROTEIN_CUTOFF = "five-and-under"
_HEIFER_MAX_DAYS = 40
# Close-up pens whose stay is counted as one spell. ALH and BNK keep
# the last-pen rule.
_CLOSE_UP_PENS: dict[str, frozenset[int]] = {
    "SFR": frozenset({309, 311}),
    "PRK": frozenset({207}),
    "COF": frozenset({86}),
}
_YIELD = "colostrum_yield"
_SCORE = "colostrum_score"
_WEIGHT = "birth_weight"
_EASE = "calving_ease"
_EASE_PRIOR = "calving_ease_prior"
_PROTEIN = "total_protein"
_PROTEIN_AVG = "total_protein_avg_7"
_TECH_WEIGHT = "tech_birth_weight"
_TECH_YIELD = "tech_colostrum_yield"
_TECH_SCORE = "tech_colostrum_score"
_TECH_EASE = "tech_calving_ease"
_TECH_PROTEIN = "tech_total_protein"
_TECH_PROTEIN_RECENT_DAYS = 30
_TECH_PROTEIN_PRIOR_DAYS = 90
TECHNICIAN_TRAITS: tuple[tuple[str, str], ...] = (
    (_TECH_WEIGHT, "Birth weight"),
    (_TECH_YIELD, "Colostrum yield"),
    (_TECH_SCORE, "Colostrum score"),
    (_TECH_EASE, "Calving ease"),
    (_TECH_PROTEIN, "Total Protein"),
)
BEEF_SECTIONS: tuple[str, ...] = ("ALH", "COF", "SFR", "PRK")


def _traits_have_total_protein(traits: Any) -> bool:
    return isinstance(traits, list) and any(
        isinstance(row, dict) and row.get("metric") == _TECH_PROTEIN for row in traits
    )


def herd_summary_missing_calving_yard(summary: Any) -> bool:
    """True when a saved Home snapshot has no Calving Yard figures."""
    if not isinstance(summary, dict):
        return False
    yard = summary.get("calving_yard")
    if not isinstance(yard, dict):
        return True
    dairy = yard.get("dairy")
    if (
        not isinstance(dairy, dict)
        or _EASE not in dairy
        or _PROTEIN not in dairy
        or _CLOSE_UP_HEIFERS not in dairy
        or _CLOSE_UP_COWS not in dairy
        or yard.get("close_up_split") != _CLOSE_UP_SPLIT
        or yard.get("close_up_rule") != _CLOSE_UP_RULE
        or yard.get("technician_protein_match") != _TECH_PROTEIN_MATCH
        or yard.get("protein_cutoff") != _PROTEIN_CUTOFF
        or not _traits_have_total_protein(dairy.get("technician_traits"))
    ):
        return True
    rows = yard.get("beef")
    if not isinstance(rows, list):
        return True
    farms = {row.get("farm") for row in rows if isinstance(row, dict)}
    if "BNK" in farms:
        return True
    if any(farm not in farms for farm in BEEF_SECTIONS):
        return True
    return any(
        isinstance(row, dict)
        and row.get("farm") in BEEF_SECTIONS
        and (
            _PROTEIN not in row
            or not _traits_have_total_protein(row.get("technician_traits"))
        )
        for row in rows
    )


def _average(values: list[float], decimals: int) -> float:
    return round(sum(values) / len(values), decimals)


def _window_average(
    values: list[tuple[dt.date, float]],
    start: dt.date,
    today: dt.date,
    decimals: int,
) -> tuple[float | None, int]:
    chosen = [value for day, value in values if start <= day <= today]
    if not chosen:
        return None, 0
    return _average(chosen, decimals), len(chosen)


def _finite(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


def _pen_number(value: object) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if not number.is_integer():
        return None
    return int(number)


def _id_key(value: Any) -> str:
    """Cow id match key. A trailing .0 from a float export is not a different animal."""
    text = str(value or "").strip()
    if text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text


def _animal_keys(cow_id: Any, etag: Any) -> list[str]:
    keys: list[str] = []
    cow = _id_key(cow_id)
    if cow:
        keys.append(f"id:{cow}")
    tag = ear_tag_key(str(etag) if etag is not None else None)
    if tag:
        keys.append(f"tag:{tag}")
    return keys


def _calf_keys(cow_id: Any, etag: Any) -> list[str]:
    """Calf keys, including an ear tag stored in the ID column."""
    keys = _animal_keys(cow_id, etag)
    cow = _id_key(cow_id)
    tag_from_id = ear_tag_key(cow) if cow else ""
    if tag_from_id:
        key = f"tag:{tag_from_id}"
        if key not in keys:
            keys.append(key)
    tag_as_id = _id_key(etag)
    if tag_as_id:
        key = f"id:{tag_as_id}"
        if key not in keys:
            keys.append(key)
    return keys


def _event_name(value: Any) -> str:
    return str(value or "").strip().upper()


def _move_pens(remark: Any) -> tuple[int, int] | None:
    match = MOVE_REMARK.match(str(remark or "").strip().upper())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def _tile(
    values: list[tuple[dt.date, float]],
    *,
    metric: str,
    today: dt.date,
    decimals: int,
    empty_7: str,
    empty_30: str,
    filled,
) -> dict[str, Any]:
    recent_start = today - dt.timedelta(days=_RECENT_DAYS - 1)
    history_start = today - dt.timedelta(days=_HISTORY_DAYS - 1)
    recent, recent_n = _window_average(values, recent_start, today, decimals)
    history, history_n = _window_average(values, history_start, today, decimals)
    avg_key = f"{metric}_avg_30"
    return {
        metric: recent,
        f"{metric}_title": empty_7 if recent is None else filled(_RECENT_DAYS, recent, recent_n),
        avg_key: history,
        f"{avg_key}_title": empty_30 if history is None else filled(_HISTORY_DAYS, history, history_n),
        f"{metric}_count_7": recent_n,
        f"{metric}_count_30": history_n,
    }


def _stp_events(db: Session, start: dt.date, today: dt.date) -> list[CowEvent]:
    return list(
        db.scalars(
            select(CowEvent)
            .where(*_stp_filters())
            .where(CowEvent.event == STP_EVENT)
            .where(CowEvent.event_date >= start)
            .where(CowEvent.event_date <= today)
            .where(CowEvent.farm.in_(HERD_FARM_OPTIONS))
            .order_by(CowEvent.event_date, CowEvent.id)
        ).all()
    )


def _fresh_events(db: Session, start: dt.date, today: dt.date) -> list[CowEvent]:
    return list(
        db.scalars(
            select(CowEvent)
            .where(CowEvent.event == "FRESH")
            .where(CowEvent.event_date.isnot(None))
            .where(CowEvent.event_date >= start)
            .where(CowEvent.event_date <= today)
            .where(CowEvent.farm.in_(HERD_FARM_OPTIONS))
            .order_by(CowEvent.event_date, CowEvent.id)
        ).all()
    )


def _history_farm(row: CowEvent, changes: EventFarmHistory) -> str:
    """One key for an animal whose BNAME changed, so her earlier pen moves stay with her."""
    if changes.changed(row.etag):
        return "ALH"
    return str(row.farm or "")


def _history_for_cows(
    db: Session,
    cows: set[tuple[str, str]],
    today: dt.date,
    changes: EventFarmHistory,
) -> dict[tuple[str, str], list[CowEvent]]:
    if not cows:
        return {}
    farms = farms_sharing_file(farm for farm, _key in cows)
    rows = db.scalars(
        select(CowEvent)
        .where(CowEvent.farm.in_(farms))
        .where(CowEvent.event.in_(_PEN_EVENTS))
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date <= today)
        .order_by(CowEvent.event_date, CowEvent.id)
    ).all()
    grouped: dict[tuple[str, str], list[CowEvent]] = defaultdict(list)
    for row in rows:
        farm = _history_farm(row, changes)
        for key in _animal_keys(row.cow_id, row.etag):
            ident = (farm, key)
            if ident in cows:
                grouped[ident].append(row)
    return grouped


def _cow_history(
    grouped: dict[tuple[str, str], list[CowEvent]],
    fresh: CowEvent,
    changes: EventFarmHistory,
) -> list[CowEvent]:
    seen: set[int] = set()
    rows: list[CowEvent] = []
    farm = _history_farm(fresh, changes)
    for key in _animal_keys(fresh.cow_id, fresh.etag):
        for row in grouped.get((farm, key), []):
            if row.id in seen:
                continue
            seen.add(row.id)
            rows.append(row)
    rows.sort(key=lambda row: (row.event_date or dt.date.min, row.id or 0))
    return rows


def _pen_at_fresh(fresh: CowEvent, history: list[CowEvent]) -> int | None:
    fresh_day = fresh.event_date
    if fresh_day is None:
        return None
    later_move = None
    earlier_move = None
    earlier_pen = None
    for row in history:
        day = row.event_date
        if day is None:
            continue
        name = _event_name(row.event)
        if name == "MOVE":
            pens = _move_pens(row.remark)
            if pens is None:
                continue
            if day > fresh_day or (day == fresh_day and (row.id or 0) >= (fresh.id or 0)):
                if later_move is None:
                    later_move = pens[0]
            elif day < fresh_day or (day == fresh_day and (row.id or 0) < (fresh.id or 0)):
                earlier_move = pens[1]
        stored = _pen_number(row.pen)
        if stored is not None and (
            day < fresh_day or (day == fresh_day and name != "FRESH" and (row.id or 0) < (fresh.id or 0))
        ):
            earlier_pen = stored
    if later_move is not None:
        return later_move
    if earlier_move is not None:
        return earlier_move
    stored_fresh = _pen_number(fresh.pen)
    if stored_fresh is not None:
        return stored_fresh
    return earlier_pen


def _farm_code(value: Any) -> str:
    return str(value or "").strip().upper()


def _close_up_pens(farm: Any) -> frozenset[int] | None:
    return _CLOSE_UP_PENS.get(_farm_code(farm))


def _entered_close_up(
    fresh: CowEvent,
    history: list[CowEvent],
    pens: frozenset[int],
) -> dt.date | None:
    """Day she entered the first of these close-up pens for this stay."""
    fresh_day = fresh.event_date
    if fresh_day is None:
        return None
    entered: dt.date | None = None
    for row in history:
        day = row.event_date
        if day is None or day > fresh_day:
            continue
        if day == fresh_day and (row.id or 0) > (fresh.id or 0):
            continue
        name = _event_name(row.event)
        if name == "MOVE":
            moved = _move_pens(row.remark)
            if moved is not None:
                if moved[1] in pens:
                    if entered is None:
                        entered = day
                else:
                    entered = None
        elif name == "TOCLOSE":
            if entered is None:
                entered = day
        elif name == "DRY" and entered is None:
            stored = _pen_number(row.pen)
            if stored in pens:
                entered = day
        stored = _pen_number(row.pen)
        if stored is not None and stored not in pens and name != "FRESH":
            entered = None
        elif stored in pens and entered is None:
            entered = day
    return entered


def _entered_pen(fresh: CowEvent, history: list[CowEvent], pen: int) -> dt.date | None:
    fresh_day = fresh.event_date
    if fresh_day is None:
        return None
    entered: dt.date | None = None
    for row in history:
        day = row.event_date
        if day is None or day > fresh_day:
            continue
        if day == fresh_day and (row.id or 0) > (fresh.id or 0):
            continue
        name = _event_name(row.event)
        if name == "MOVE":
            pens = _move_pens(row.remark)
            if pens is None:
                continue
            if pens[1] == pen:
                entered = day
            elif pens[0] == pen:
                entered = None
        elif name == "TOCLOSE":
            entered = day
        elif name == "DRY" and entered is None:
            stored = _pen_number(row.pen)
            if stored == pen:
                entered = day
        stored = _pen_number(row.pen)
        if stored is not None and stored != pen and name != "FRESH":
            entered = None
        elif stored == pen and entered is None:
            entered = day
    return entered


def _as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return None


def _event_edat(fresh: CowEvent, history: list[CowEvent]) -> dt.date | None:
    """EDAT stored on the events import. Inventory uses the same field."""
    entered = _as_date(fresh.edat)
    if entered is not None:
        return entered
    for row in history:
        entered = _as_date(row.edat)
        if entered is not None:
            return entered
    return None


def _moved_to_close_up(
    fresh: CowEvent,
    history: list[CowEvent],
    pens: frozenset[int],
) -> bool:
    """True when a MOVE remark puts her in one of these pens on or before the FRESH."""
    fresh_day = fresh.event_date
    if fresh_day is None:
        return False
    for row in history:
        day = row.event_date
        if day is None or day > fresh_day:
            continue
        if day == fresh_day and (row.id or 0) > (fresh.id or 0):
            continue
        if _event_name(row.event) != "MOVE":
            continue
        moved = _move_pens(row.remark)
        if moved is not None and moved[1] in pens:
            return True
    return False


def _lact_number(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or not number.is_integer():
        return None
    return int(number)


def _days_in_close_up(
    freshes: list[CowEvent],
    grouped: dict[tuple[str, str], list[CowEvent]],
    changes: EventFarmHistory,
) -> tuple[list[tuple[dt.date, float]], list[tuple[dt.date, float]]]:
    heifers: list[tuple[dt.date, float]] = []
    cows: list[tuple[dt.date, float]] = []
    for fresh in freshes:
        day = fresh.event_date
        if day is None:
            continue
        lact = _lact_number(fresh.lact)
        if lact is None:
            continue
        history = _cow_history(grouped, fresh, changes)
        close_up = _close_up_pens(fresh.farm)
        heifer_edat = lact == 1 and close_up is not None
        if close_up is not None and heifer_edat:
            if _moved_to_close_up(fresh, history, close_up):
                entered = _entered_close_up(fresh, history, close_up)
            else:
                entered = _event_edat(fresh, history)
        elif close_up is not None:
            entered = _entered_close_up(fresh, history, close_up)
        else:
            pen = _pen_at_fresh(fresh, history)
            if pen is None:
                continue
            entered = _entered_pen(fresh, history, pen)
        if entered is None:
            continue
        days = (day - entered).days
        if days < 0:
            continue
        if heifer_edat and days > _HEIFER_MAX_DAYS:
            continue
        row = (day, float(days))
        if lact == 1:
            heifers.append(row)
        elif lact > 1:
            cows.append(row)
    return heifers, cows


def _fresh_lookup(freshes: list[CowEvent]) -> dict[tuple[str, str, dt.date], CowEvent]:
    found: dict[tuple[str, str, dt.date], CowEvent] = {}
    for fresh in freshes:
        day = fresh.event_date
        if day is None:
            continue
        farm = str(fresh.farm or "")
        for key in _animal_keys(fresh.cow_id, fresh.etag):
            found[(farm, key, day)] = fresh
    return found


def _births_by_calf(
    births: list[HerdBirth],
) -> dict[tuple[str, str], list[HerdBirth]]:
    found: dict[tuple[str, str], list[HerdBirth]] = defaultdict(list)
    for birth in births:
        if birth.bdat is None:
            continue
        farm = str(birth.farm or "")
        for key in _calf_keys(birth.cow_id, birth.etag):
            found[(farm, key)].append(birth)
    return found


def _match_calf_birth(
    lookup: dict[tuple[str, str], list[HerdBirth]],
    farm: str,
    cow_id: Any,
    etag: Any,
    born: dt.date | None,
    event_date: dt.date | None,
) -> HerdBirth | None:
    """Find the calf's birth. Prefer the STP birth date, then a birth in the STP age window."""
    farms = [farm]
    if farm in {"ALH", "BNK"}:
        farms.extend(code for code in ("ALH", "BNK") if code != farm)
    candidates: list[HerdBirth] = []
    seen: set[int] = set()
    for match_farm in farms:
        for key in _calf_keys(cow_id, etag):
            for birth in lookup.get((match_farm, key), []):
                marker = id(birth)
                if marker in seen:
                    continue
                seen.add(marker)
                candidates.append(birth)
    if not candidates:
        return None

    def rank(birth: HerdBirth) -> tuple[int, int, int, int]:
        day = birth.bdat
        exact = 0 if born is not None and day == born else 1
        near = (
            0
            if born is not None and day is not None and abs((day - born).days) <= 1
            else 1
        )
        age_ok = 1
        if event_date is not None and day is not None:
            age = (event_date - day).days
            if 0 <= age <= STP_MAX_AGE_DAYS:
                age_ok = 0
        delta = abs((day - born).days) if born is not None and day is not None else 999
        return (exact, near, age_ok, delta)

    chosen = min(candidates, key=rank)
    exact, near, age_ok, _delta = rank(chosen)
    if exact == 0 or near == 0 or age_ok == 0:
        return chosen
    return None


def _match_fresh(
    lookup: dict[tuple[str, str, dt.date], CowEvent],
    farm: str,
    dam_id: Any,
    dam_etag: Any,
    born: dt.date,
) -> CowEvent | None:
    keys = _animal_keys(dam_id, dam_etag)
    farms = [farm]
    # ALH and BNK share one DairyComp. A birth and its FRESH can land on
    # either stored farm after the BNAME split.
    if farm in {"ALH", "BNK"}:
        farms.extend(code for code in ("ALH", "BNK") if code != farm)
    for offset in (0, -1, 1):
        day = born + dt.timedelta(days=offset)
        for match_farm in farms:
            for key in keys:
                fresh = lookup.get((match_farm, key, day))
                if fresh is not None:
                    return fresh
    return None


def _technician_name(value: Any, aliases: dict[str, str]) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return aliases.get(text, text)


def _birth_kind(birth: HerdBirth) -> str:
    text = str(birth.category or "").strip()
    if text in {CATEGORY_DAIRY, CATEGORY_BEEF}:
        return text
    return category_from_birth(birth.cbrd, birth.gndr)


def _in_section(birth: HerdBirth, section: str) -> bool:
    kind = _birth_kind(birth)
    farm = calf_tile_farm(str(birth.farm or ""))
    if section == "dairy":
        return kind == CATEGORY_DAIRY
    return kind == CATEGORY_BEEF and farm == section


def _stp_animal_key(row: CowEvent) -> str:
    cow = str(row.cow_id or "").strip()
    if cow:
        return f"id:{cow}"
    tag = ear_tag_key(str(row.etag) if row.etag is not None else None)
    if tag:
        return f"tag:{tag}"
    return f"row:{row.id}"


def _stp_in_section(row: CowEvent, section: str) -> bool:
    farm = str(row.farm or "")
    if farm not in HERD_FARM_OPTIONS:
        return False
    breed = classify_stp_breed(row.cbrd)
    if section == "dairy":
        return breed == STP_BREED_DAIRY
    return breed == STP_BREED_BEEF and calf_tile_farm(farm) == section


def _stp_five_and_under(row: CowEvent) -> bool:
    if row.lact != 0 or row.bdat is None or row.event_date is None:
        return False
    age_days = (row.event_date - row.bdat).days
    if age_days < 0 or age_days > STP_MAX_AGE_DAYS:
        return False
    protein = _parse_protein_value(row.remark, row.r, row.t)
    return protein is not None and protein <= _PROTEIN_FIVE_AND_UNDER


def _protein_count(
    events: list[CowEvent],
    start: dt.date,
    end: dt.date,
    section: str,
) -> int:
    animals: set[str] = set()
    for row in events:
        day = row.event_date
        if day is None or not (start <= day <= end):
            continue
        if not _stp_in_section(row, section) or not _stp_five_and_under(row):
            continue
        animals.add(_stp_animal_key(row))
    return len(animals)


def _protein_tile(
    events: list[CowEvent],
    today: dt.date,
    section: str,
) -> dict[str, Any]:
    recent_start = today - dt.timedelta(days=_RECENT_DAYS - 1)
    prior_end = recent_start - dt.timedelta(days=1)
    prior_start = prior_end - dt.timedelta(days=_PROTEIN_PRIOR_DAYS - 1)
    recent = _protein_count(events, recent_start, today, section)
    prior = _protein_count(events, prior_start, prior_end, section)
    average = round(prior / 4, 2)
    noun = "calf" if recent == 1 else "calves"
    prior_noun = "calf" if prior == 1 else "calves"
    return {
        _PROTEIN: recent,
        f"{_PROTEIN}_title": (
            f"{recent} {noun} with total protein 5 and under in the last 7 days."
        ),
        _PROTEIN_AVG: average,
        f"{_PROTEIN_AVG}_title": (
            f"{prior} {prior_noun} with total protein 5 and under in the 28 days "
            f"before the last 7 days, divided by 4 ({average:g})."
        ),
        f"{_PROTEIN}_count_prior": prior,
    }


def _ease_tile(
    values: list[tuple[dt.date, float]],
    today: dt.date,
) -> dict[str, Any]:
    recent_start = today - dt.timedelta(days=_EASE_RECENT_DAYS - 1)
    prior_end = recent_start - dt.timedelta(days=1)
    prior_start = prior_end - dt.timedelta(days=_EASE_PRIOR_DAYS - 1)
    recent, recent_n = _window_average(values, recent_start, today, 1)
    prior, prior_n = _window_average(values, prior_start, prior_end, 1)
    return {
        _EASE: recent,
        f"{_EASE}_title": (
            "No EASE stored for calves born in the last 30 days."
            if recent is None
            else (
                f"Average EASE of the {recent_n} "
                f"{'calf' if recent_n == 1 else 'calves'} born in the last 30 days "
                f"({recent:g}). A blank EASE is left out."
            )
        ),
        _EASE_PRIOR: prior,
        f"{_EASE_PRIOR}_title": (
            "No EASE stored for calves born in the 90 days before the last 30 days."
            if prior is None
            else (
                f"Average EASE of the {prior_n} "
                f"{'calf' if prior_n == 1 else 'calves'} born in the 90 days before "
                f"the last 30 days ({prior:g}). A blank EASE is left out."
            )
        ),
        f"{_EASE}_count_30": recent_n,
        f"{_EASE}_count_prior": prior_n,
    }


def _under_share(
    values: list[tuple[dt.date, float]],
    start: dt.date,
    end: dt.date,
) -> tuple[float | None, int]:
    chosen = [flag for day, flag in values if start <= day <= end]
    if not chosen:
        return None, 0
    return round(sum(chosen) / len(chosen) * 100, 1), len(chosen)


def _tech_protein_tile(
    values: list[tuple[dt.date, float]],
    today: dt.date,
    name: str,
) -> dict[str, Any]:
    recent_start = today - dt.timedelta(days=_TECH_PROTEIN_RECENT_DAYS - 1)
    prior_end = recent_start - dt.timedelta(days=1)
    prior_start = prior_end - dt.timedelta(days=_TECH_PROTEIN_PRIOR_DAYS - 1)
    recent, recent_n = _under_share(values, recent_start, today)
    prior, prior_n = _under_share(values, prior_start, prior_end)
    metric = _TECH_PROTEIN

    def filled(pct: float, count: int, window: str) -> str:
        noun = "calf" if count == 1 else "calves"
        return (
            f"{pct:g}% of the {count} {noun} matched to {name} were 5 and under "
            f"total protein {window}. A test with no protein value is left out."
        )

    return {
        metric: recent,
        f"{metric}_title": (
            f"No STP test stored for {name} in the last 30 days."
            if recent is None
            else filled(recent, recent_n, "in the last 30 days")
        ),
        f"{metric}_avg_30": prior,
        f"{metric}_avg_30_title": (
            f"No STP test stored for {name} in the 90 days before the last 30 days."
            if prior is None
            else (
                filled(
                    prior,
                    prior_n,
                    "in the 90 days before the last 30 days",
                )
                + " That share is the 30-day average for those 90 days."
            )
        ),
        f"{metric}_count_30": recent_n,
        f"{metric}_count_prior": prior_n,
    }


def _protein_section(birth: HerdBirth) -> str | None:
    if _birth_kind(birth) == CATEGORY_DAIRY:
        return "dairy"
    farm = calf_tile_farm(str(birth.farm or ""))
    if farm in BEEF_SECTIONS:
        return farm
    return None


def _protein_by_section(
    stp_rows: list[CowEvent],
    births: dict[tuple[str, str], list[HerdBirth]],
    lookup: dict[tuple[str, str, dt.date], CowEvent],
    aliases: dict[str, str],
) -> dict[str, dict[str, list[tuple[dt.date, float]]]]:
    found: dict[str, dict[str, list[tuple[dt.date, float]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in stp_rows:
        day = row.event_date
        born = row.bdat
        value = _parse_protein_value(row.remark, row.r, row.t)
        if day is None or born is None or value is None:
            continue
        birth = _match_calf_birth(
            births,
            str(row.farm or ""),
            row.cow_id,
            row.etag,
            born,
            day,
        )
        if birth is None or birth.bdat is None:
            continue
        section = _protein_section(birth)
        if section is None:
            continue
        fresh = _match_fresh(
            lookup,
            str(birth.farm or ""),
            birth.dam_id,
            birth.dam_etag,
            birth.bdat,
        )
        if fresh is None:
            continue
        name = _technician_name(fresh.technician, aliases)
        if not name:
            continue
        found[section][name].append(
            (day, 1.0 if value <= _PROTEIN_FIVE_AND_UNDER else 0.0)
        )
    return found


def _section_tiles(
    *,
    births_30: list[HerdBirth],
    births_ease: list[HerdBirth],
    lookup: dict[tuple[str, str, dt.date], CowEvent],
    grouped: dict[tuple[str, str], list[CowEvent]],
    changes: EventFarmHistory,
    aliases: dict[str, str],
    today: dt.date,
    history_start: dt.date,
    stp_events: list[CowEvent],
    section: str,
    protein_by_tech: dict[str, list[tuple[dt.date, float]]] | None = None,
) -> dict[str, Any]:
    weights: list[tuple[dt.date, float]] = []
    ease_values: list[tuple[dt.date, float]] = []
    by_tech_weight: dict[str, list[tuple[dt.date, float]]] = defaultdict(list)
    by_tech_yield: dict[str, list[tuple[dt.date, float]]] = defaultdict(list)
    by_tech_score: dict[str, list[tuple[dt.date, float]]] = defaultdict(list)
    by_tech_ease: dict[str, list[tuple[dt.date, float]]] = defaultdict(list)
    tech_freshes: dict[str, set[int]] = defaultdict(set)
    freshes: dict[int, CowEvent] = {}
    for birth in births_ease:
        born = birth.bdat
        ease = _finite(birth.ease)
        if born is not None and ease is not None:
            ease_values.append((born, ease))
    for birth in births_30:
        born = birth.bdat
        if born is None:
            continue
        weight = _finite(birth.birth_weight_kg)
        if weight is not None:
            weights.append((born, weight))
        fresh = _match_fresh(
            lookup,
            str(birth.farm or ""),
            birth.dam_id,
            birth.dam_etag,
            born,
        )
        if fresh is None or fresh.id is None:
            continue
        if fresh.event_date is None or not (history_start <= fresh.event_date <= today):
            continue
        freshes[fresh.id] = fresh
        name = _technician_name(fresh.technician, aliases)
        if not name:
            continue
        if weight is not None:
            by_tech_weight[name].append((born, weight))
        ease = _finite(birth.ease)
        if ease is not None:
            by_tech_ease[name].append((born, ease))
        if fresh.id in tech_freshes[name]:
            continue
        tech_freshes[name].add(fresh.id)
        day = fresh.event_date
        colyd = _finite(fresh.colyd)
        if colyd is not None:
            by_tech_yield[name].append((day, colyd))
        dcol = _finite(fresh.dcol)
        if dcol is not None:
            by_tech_score[name].append((day, dcol))

    matched = list(freshes.values())
    close_up_heifers, close_up_cows = _days_in_close_up(matched, grouped, changes)
    yields: list[tuple[dt.date, float]] = []
    scores: list[tuple[dt.date, float]] = []
    for fresh in matched:
        day = fresh.event_date
        if day is None:
            continue
        colyd = _finite(fresh.colyd)
        if colyd is not None:
            yields.append((day, colyd))
        dcol = _finite(fresh.dcol)
        if dcol is not None:
            scores.append((day, dcol))

    def close_title(singular: str, plural: str, *, heifers: bool):
        def filled(days: int, average: float, count: int) -> str:
            noun = singular if count == 1 else plural
            listed = (
                "SFR, PRK, and COF heifers count a MOVE into that farm's "
                "close-up pen when they have one, otherwise EDAT until calving, "
                "and a stay over 40 days is left out. "
                if heifers
                else (
                    "SFR counts pens 309 and 311 from the first of those pens. "
                    "PRK counts pen 207. COF counts pen 86. "
                )
            )
            return (
                f"Average days in close up for the {count} {noun} "
                f"who calved in the last {days} days ({average:g}). "
                f"{listed}"
                f"ALH and BNK count days in the pen at freshening."
            )

        return filled

    def yield_title(days: int, average: float, count: int) -> str:
        noun = "fresh" if count == 1 else "freshes"
        return (
            f"Average COLYD on the {count} {noun} in the last {days} days "
            f"({average:g}). A blank COLYD is left out."
        )

    def score_title(days: int, average: float, count: int) -> str:
        noun = "fresh" if count == 1 else "freshes"
        return (
            f"Average DCOL on the {count} {noun} in the last {days} days "
            f"({average:g}). A blank DCOL is left out."
        )

    def weight_title(days: int, average: float, count: int) -> str:
        noun = "calf" if count == 1 else "calves"
        return (
            f"Average birth weight of the {count} {noun} born in the last "
            f"{days} days ({average:g} kg). A blank birth weight is left out."
        )

    tiles: dict[str, Any] = {}
    tiles.update(
        _tile(
            close_up_heifers,
            metric=_CLOSE_UP_HEIFERS,
            today=today,
            decimals=1,
            empty_7="No days in close up stored for heifers who calved in the last 7 days.",
            empty_30="No days in close up stored for heifers who calved in the last 30 days.",
            filled=close_title("heifer", "heifers", heifers=True),
        )
    )
    tiles.update(
        _tile(
            close_up_cows,
            metric=_CLOSE_UP_COWS,
            today=today,
            decimals=1,
            empty_7="No days in close up stored for cows who calved in the last 7 days.",
            empty_30="No days in close up stored for cows who calved in the last 30 days.",
            filled=close_title("cow", "cows", heifers=False),
        )
    )
    tiles.update(
        _tile(
            yields,
            metric=_YIELD,
            today=today,
            decimals=1,
            empty_7="No COLYD stored on fresh events in the last 7 days.",
            empty_30="No COLYD stored on fresh events in the last 30 days.",
            filled=yield_title,
        )
    )
    tiles.update(
        _tile(
            scores,
            metric=_SCORE,
            today=today,
            decimals=1,
            empty_7="No DCOL stored on fresh events in the last 7 days.",
            empty_30="No DCOL stored on fresh events in the last 30 days.",
            filled=score_title,
        )
    )
    tiles.update(
        _tile(
            weights,
            metric=_WEIGHT,
            today=today,
            decimals=1,
            empty_7="No birth weight stored for calves born in the last 7 days.",
            empty_30="No birth weight stored for calves born in the last 30 days.",
            filled=weight_title,
        )
    )
    tiles.update(_ease_tile(ease_values, today))
    tiles.update(_protein_tile(stp_events, today, section))

    protein_by_tech = protein_by_tech or {}
    names = sorted(
        set(by_tech_weight)
        | set(by_tech_yield)
        | set(by_tech_score)
        | set(by_tech_ease)
        | set(protein_by_tech),
        key=str.lower,
    )
    technicians: list[dict[str, Any]] = []
    for name in names:
        row = {"name": name}
        row.update(
            _tile(
                by_tech_weight[name],
                metric=_TECH_WEIGHT,
                today=today,
                decimals=1,
                empty_7=f"No birth weight stored for {name} in the last 7 days.",
                empty_30=f"No birth weight stored for {name} in the last 30 days.",
                filled=lambda days, average, count, tech=name: (
                    f"Average birth weight of the {count} "
                    f"{'calf' if count == 1 else 'calves'} matched to {tech} "
                    f"in the last {days} days ({average:g} kg)."
                ),
            )
        )
        row.update(
            _tile(
                by_tech_yield[name],
                metric=_TECH_YIELD,
                today=today,
                decimals=1,
                empty_7=f"No COLYD stored for {name} in the last 7 days.",
                empty_30=f"No COLYD stored for {name} in the last 30 days.",
                filled=lambda days, average, count, tech=name: (
                    f"Average COLYD on the {count} "
                    f"{'fresh' if count == 1 else 'freshes'} matched to {tech} "
                    f"in the last {days} days ({average:g}). A blank COLYD is left out."
                ),
            )
        )
        row.update(
            _tile(
                by_tech_score[name],
                metric=_TECH_SCORE,
                today=today,
                decimals=1,
                empty_7=f"No DCOL stored for {name} in the last 7 days.",
                empty_30=f"No DCOL stored for {name} in the last 30 days.",
                filled=lambda days, average, count, tech=name: (
                    f"Average DCOL on the {count} "
                    f"{'fresh' if count == 1 else 'freshes'} matched to {tech} "
                    f"in the last {days} days ({average:g}). A blank DCOL is left out."
                ),
            )
        )
        row.update(
            _tile(
                by_tech_ease[name],
                metric=_TECH_EASE,
                today=today,
                decimals=1,
                empty_7=f"No EASE stored for {name} in the last 7 days.",
                empty_30=f"No EASE stored for {name} in the last 30 days.",
                filled=lambda days, average, count, tech=name: (
                    f"Average EASE of the {count} "
                    f"{'calf' if count == 1 else 'calves'} matched to {tech} "
                    f"in the last {days} days ({average:g}). A blank EASE is left out."
                ),
            )
        )
        row.update(_tech_protein_tile(protein_by_tech.get(name, []), today, name))
        technicians.append(row)
    tiles["technicians"] = technicians
    tiles["technician_traits"] = _technician_traits(technicians)
    return tiles


def _has_tech_value(row: dict[str, Any], metric: str) -> bool:
    return row.get(metric) is not None or row.get(f"{metric}_avg_30") is not None


def _technician_traits(technicians: list[dict[str, Any]]) -> list[dict[str, Any]]:
    traits: list[dict[str, Any]] = []
    for metric, label in TECHNICIAN_TRAITS:
        rows = []
        for tech in technicians:
            if not _has_tech_value(tech, metric):
                continue
            rows.append(
                {
                    "name": tech["name"],
                    "value": tech.get(metric),
                    "avg_30": tech.get(f"{metric}_avg_30"),
                    "title": tech.get(f"{metric}_title") or "",
                    "avg_title": tech.get(f"{metric}_avg_30_title") or "",
                }
            )
        traits.append({"metric": metric, "label": label, "rows": rows})
    return traits


def _saved_technician_traits(section: Any) -> list[dict[str, Any]]:
    """Technician tiles already stored on one Calving Yard section."""
    if not isinstance(section, dict):
        return []
    traits = section.get("technician_traits")
    if isinstance(traits, list):
        return traits
    technicians = section.get("technicians")
    if isinstance(technicians, list):
        return _technician_traits(technicians)
    return []


def calving_yard_technician_sections(summary: Any) -> dict[str, Any]:
    """Technician tiles from the saved Home herd snapshot."""
    yard = summary.get("calving_yard") if isinstance(summary, dict) else None
    if not isinstance(yard, dict):
        yard = {}
    dairy = yard.get("dairy")
    rows = yard.get("beef") if isinstance(yard.get("beef"), list) else []
    by_farm = {
        row.get("farm"): row
        for row in rows
        if isinstance(row, dict) and row.get("farm")
    }
    beef = []
    for farm in BEEF_SECTIONS:
        beef.append(
            {
                "farm": farm,
                "traits": _saved_technician_traits(by_farm.get(farm)),
            }
        )
    return {
        "dairy": {"traits": _saved_technician_traits(dairy)},
        "beef": beef,
    }


def calving_yard_tiles(
    db: Session,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Calving Yard figures for Dairy calves and each beef farm."""
    today = today or dt.date.today()
    history_start = today - dt.timedelta(days=_HISTORY_DAYS - 1)
    ease_start = today - dt.timedelta(days=_EASE_RECENT_DAYS + _EASE_PRIOR_DAYS - 1)
    protein_start = today - dt.timedelta(
        days=_TECH_PROTEIN_RECENT_DAYS + _TECH_PROTEIN_PRIOR_DAYS - 1
    )
    # An STP test can be up to 7 days after birth, so load those extra births.
    birth_start = min(ease_start, protein_start - dt.timedelta(days=STP_MAX_AGE_DAYS))
    # A birth can match a fresh one day either side, so load that extra day.
    freshes = _fresh_events(
        db, birth_start - dt.timedelta(days=1), today + dt.timedelta(days=1)
    )
    recent_fresh_start = history_start - dt.timedelta(days=1)
    recent_fresh_end = today + dt.timedelta(days=1)
    changes = EventFarmHistory.load(db)
    cows: set[tuple[str, str]] = set()
    for fresh in freshes:
        day = fresh.event_date
        if day is None or not (recent_fresh_start <= day <= recent_fresh_end):
            continue
        farm = _history_farm(fresh, changes)
        for key in _animal_keys(fresh.cow_id, fresh.etag):
            cows.add((farm, key))
    grouped = _history_for_cows(db, cows, today, changes)
    lookup = _fresh_lookup(freshes)
    aliases = match_map(load_matches(db, "technician"))
    births = list(
        db.scalars(
            select(HerdBirth)
            .where(HerdBirth.bdat.isnot(None))
            .where(HerdBirth.bdat >= birth_start)
            .where(HerdBirth.bdat <= today)
            .where(HerdBirth.farm.in_(HERD_FARM_OPTIONS))
        ).all()
    )
    stp_events = _stp_events(db, protein_start, today)
    protein = _protein_by_section(
        stp_events,
        _births_by_calf(births),
        lookup,
        aliases,
    )

    def section(name: str) -> dict[str, Any]:
        chosen = [
            birth
            for birth in births
            if _in_section(birth, name)
            and birth.bdat is not None
            and ease_start <= birth.bdat <= today
        ]
        recent = [
            birth
            for birth in chosen
            if birth.bdat is not None and history_start <= birth.bdat <= today
        ]
        return _section_tiles(
            births_30=recent,
            births_ease=chosen,
            lookup=lookup,
            grouped=grouped,
            changes=changes,
            aliases=aliases,
            today=today,
            history_start=history_start,
            stp_events=stp_events,
            section=name,
            protein_by_tech=protein.get(name, {}),
        )

    beef = []
    for farm in BEEF_SECTIONS:
        row = {"farm": farm}
        row.update(section(farm))
        beef.append(row)
    return {
        "dairy": section("dairy"),
        "beef": beef,
        "close_up_split": _CLOSE_UP_SPLIT,
        "close_up_rule": _CLOSE_UP_RULE,
        "technician_protein_match": _TECH_PROTEIN_MATCH,
        "protein_cutoff": _PROTEIN_CUTOFF,
    }


def apply_calving_yard(
    db: Session,
    summary: dict[str, Any],
    today: dt.date | None = None,
) -> None:
    """Put the Calving Yard figures on the Home herd snapshot."""
    summary["calving_yard"] = calving_yard_tiles(db, today=today)
