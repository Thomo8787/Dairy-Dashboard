"""COF figures submitted to Müller for Sainsbury's.

One farm. Months run across the table, newest full month first, and each
measure is a row. Herd size and cows in milk are the animals still there at
the end of the month. The other rows count what happened during the month.
The month that is still in progress is left out.

Deaths 1-28 Days follows the calf mortality count: an on-farm death, not
OFS, at 1 to 28 days old. Caesareans stay blank.

A stillbirth is a fresh with no calf within 14 days. A calf on another farm
counts when she moved, including the farm she calved at before she arrived.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.cows_in_milk import (
    _animal_key,
    _as_date,
    _milking_arrival_intervals,
    _transfer_event,
    cows_in_milk_for_dates,
    load_transfer_dates,
)
from services.duplicate_animals import ear_tag_key
from services.database import CowEvent, HerdBirth, HerdInventory, StockPurchaseAnimal
from services.events_common import (
    DEATHS_YOUNGSTOCK_EXCLUDED_REMARKS,
    OFS_DEST_PREFIXES,
    SALES_DAIRY_REMARKS,
    _is_cert_or_ofs_death,
    _is_tb_death,
    _rearing_age_band,
    dairy_remark_farm,
    disease_episode_code,
    filter_disease_episode_records,
    is_uddermint_mastitis_remark,
)
from services.farm_movements import parse_destination_farm

FARM = "COF"
OUR_FARMS = frozenset({"ALH", "BNK", "SFR", "PRK"})
_MOVE_EVENTS = frozenset({"SOLD", "MOVEOFF", "TRANSF"})
_DIM_LIMIT = 30
_DEATHS_1_28_MIN_DAYS = 1
_DEATHS_1_28_MAX_DAYS = 28
_STILL_BIRTH_DAYS = 14

# label, key, blank. The culled-and-died line is listed twice on purpose.
ROW_SPECS: tuple[tuple[str, str, bool], ...] = (
    ("Cows in the Herd", "cows_in_herd", False),
    ("Cows in Milk", "cows_in_milk", False),
    ("Cows Calved", "cows_calved", False),
    ("Heifers Calved", "heifers_calved", False),
    ("Cows In Milk Bought-In", "bought_in", False),
    ("Total Numbers Culled and Died", "culled_and_died", False),
    ("Cows Sold as Commercial Sales for Milking", "commercial_sales", False),
    ("Total Numbers Culled and Died", "culled_and_died", False),
    ("Cows that Died on Farm", "died_on_farm", False),
    ("Cows Culled in First 30 Days in Milk", "culled_30_dim", False),
    ("Total First Lactation Heifers Culled in Month", "heifers_culled", False),
    ("Culled for TB", "culled_tb", False),
    ("Still Births", "still_births", False),
    ("Deaths 1-28 Days", "deaths_1_28", False),
    ("Milk Fever Cases in the Month", "milk_fever", False),
    ("LDAs Treated in the Month", "lda", False),
    ("Retained Placenta Cases in the Month", "retained_placenta", False),
    ("Caesareans Carried Out During the Month", "caesareans", True),
    ("Cases of Clinical Mastitis in the Month", "mastitis", False),
    ("Cases of Mastitis in the Month Treated with Antibiotics", "mastitis_abx", False),
    ("Cases of Clinical Mastitis in the 1st 30 DIM", "mastitis_30_dim", False),
    ("Bovine Respiratory Disease Calf Treatments", "calf_pneumonia", False),
    ("Neonatal Diarrhoea Calf Treatments", "calf_scours", False),
)


def _month_start(value: dt.date) -> dt.date:
    return value.replace(day=1)


def _last_full_month(today: dt.date) -> dt.date:
    return _month_start(_month_start(today) - dt.timedelta(days=1))


def _shift_month(month: dt.date, count: int) -> dt.date:
    index = month.year * 12 + (month.month - 1) + count
    return dt.date(index // 12, index % 12 + 1, 1)


def _month_end(month: dt.date) -> dt.date:
    return _shift_month(_month_start(month), 1) - dt.timedelta(days=1)


def _iter_months(start: dt.date, end: dt.date) -> list[dt.date]:
    current = _month_start(start)
    last = _month_start(end)
    months: list[dt.date] = []
    while current <= last:
        months.append(current)
        current = _shift_month(current, 1)
    return months


def _month_label(month: dt.date) -> str:
    return month.strftime("%b %Y")


def _norm_id(value: object) -> str:
    return "".join(str(value or "").split()).upper()


def _lact(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _event_name(row: CowEvent) -> str:
    return (row.event or "").strip().upper()


def _is_ofs(remark: str | None, dest: str | None) -> bool:
    remark_text = (remark or "").strip().upper()
    dest_text = (dest or "").strip().upper()
    if remark_text == "OFS":
        return True
    return any(dest_text.startswith(prefix) for prefix in OFS_DEST_PREFIXES)


def _age_days(born: dt.date | None, on: dt.date | None) -> int | None:
    if born is None or on is None:
        return None
    days = (on - born).days
    if days < 0:
        return None
    return days


def _is_calf_mortality_death(lact: int | None, remark: str | None, dest: str | None) -> bool:
    """On-farm calf death, with the same exclusions as the calf mortality count.

    A certificate, OFS, a fallen-stock collector, or TB is not mortality.
    Lactation 0 only. OTHER, SMALL, and BVD stay out, as they do on the
    deaths report. The 1-28 day age is applied by the caller.
    """
    if lact != 0:
        return False
    if _is_cert_or_ofs_death(remark, dest) or _is_tb_death(remark):
        return False
    return (remark or "").strip().upper() not in DEATHS_YOUNGSTOCK_EXCLUDED_REMARKS


def _our_destination(remark: str | None) -> str | None:
    """Another Thomasson farm named on a sale or move. COF is not a destination."""
    parsed = parse_destination_farm(remark)
    if parsed in OUR_FARMS:
        return parsed
    mapped = dairy_remark_farm(remark)
    if mapped == "PKS":
        mapped = "PRK"
    if mapped in OUR_FARMS:
        return mapped
    return None


def _is_outside_milking_buyer(remark: str | None) -> bool:
    return (remark or "").strip().upper() in SALES_DAIRY_REMARKS


def _is_commercial_event(name: str, remark: str | None) -> bool:
    """Milking sale to an outside buyer, or a sale or move to one of our farms."""
    if name == "SOLD" and _is_outside_milking_buyer(remark):
        return True
    return name in _MOVE_EVENTS and _our_destination(remark) is not None


def _dim_days(event_date: dt.date | None, fdat: dt.date | None, dim: object) -> float | None:
    if dim is not None and dim != "":
        try:
            value = float(dim)
        except (TypeError, ValueError):
            value = None
        else:
            if value == value:
                return value
    fresh = _as_date(fdat)
    if fresh is not None and event_date is not None:
        return float((event_date - fresh).days)
    return None


def _adjusted_day(transfers: Any, row: CowEvent, report_farm: str = FARM) -> dt.date | None:
    day = _as_date(row.event_date)
    if day is None:
        return None
    return _transfer_event(
        transfers,
        report_farm,
        _animal_key(row.cow_id, row.etag),
        row.id,
        _event_name(row),
        day,
    )


def _load_events(db: Session) -> list[CowEvent]:
    return list(db.scalars(select(CowEvent).where(CowEvent.farm == FARM)).all())


def _herd_spans(
    events: list[CowEvent],
    transfers: Any,
    inventory: list[HerdInventory],
) -> list[tuple[dt.date, dt.date | None]]:
    """Cows (lactation 1 and above) on COF, from the day they became a cow until they left.

    The end date is the sale or death. She is not counted on that day.
    """
    by_animal: dict[str, list[CowEvent]] = defaultdict(list)
    for row in events:
        if not str(row.cow_id or "").strip() and not str(row.etag or "").strip():
            continue
        by_animal[_animal_key(row.cow_id, row.etag)].append(row)

    spans: dict[str, tuple[dt.date, dt.date | None]] = {}
    for key, rows in by_animal.items():
        edat = bdat = fdat = None
        max_lact = None
        freshes: list[dt.date] = []
        exit_on = None
        for row in sorted(rows, key=lambda item: ((_as_date(item.event_date) or dt.date.min), item.id or 0)):
            if edat is None:
                edat = _as_date(row.edat)
            if bdat is None:
                bdat = _as_date(row.bdat)
            row_fdat = _as_date(row.fdat)
            if row_fdat is not None and (fdat is None or row_fdat < fdat):
                fdat = row_fdat
            lact_n = _lact(row.lact)
            if lact_n is not None:
                max_lact = lact_n if max_lact is None else max(max_lact, lact_n)
            day = _adjusted_day(transfers, row)
            if day is None:
                continue
            name = _event_name(row)
            if name == "FRESH" and (lact_n or 0) >= 1:
                freshes.append(day)
            if name in {"SOLD", "DIED"} and (exit_on is None or day < exit_on):
                exit_on = day

        entry = transfers.entry_dates.get((FARM, key))
        if entry is None and edat is not None and bdat is not None and edat != bdat:
            entry = edat
        arrived = entry is not None
        start = None
        if freshes:
            first = min(freshes)
            start = entry if arrived and entry is not None and first < entry else first
            if arrived and entry is not None and fdat is not None and fdat <= entry and start > entry:
                start = entry
        elif arrived and entry is not None and max_lact is not None and max_lact >= 1 and (fdat is None or fdat <= entry):
            start = entry
        elif not arrived and fdat is not None and max_lact is not None and max_lact >= 1:
            start = fdat
        if start is None:
            continue
        if arrived and entry is not None and start < entry:
            start = entry
        if exit_on is not None and exit_on < start:
            continue
        spans[key] = (start, exit_on)

    for row in inventory:
        lact_n = _lact(row.lact)
        if lact_n is None or lact_n < 1:
            continue
        key = _animal_key(row.cow_id, row.etag)
        if key in by_animal or key in spans:
            continue
        start = _as_date(row.fdat) or _as_date(row.edat)
        if start is None:
            continue
        spans[key] = (start, None)
    return list(spans.values())


def _present(spans: list[tuple[dt.date, dt.date | None]], day: dt.date) -> int:
    return sum(1 for start, end in spans if start <= day and (end is None or day < end))


def _bought_in(db: Session, months: list[dt.date], transfers: Any) -> dict[dt.date, int]:
    """Cows already in milk on the day they arrived, including a move from another farm."""
    counts = {month: 0 for month in months}
    if not months:
        return counts
    date_max = _month_end(months[-1])
    rows = db.execute(
        select(
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.id,
            CowEvent.etag,
        ).where(
            CowEvent.farm == FARM,
            CowEvent.event.in_(("FRESH", "DRY", "SOLD", "DIED")),
            CowEvent.cow_id.isnot(None),
            CowEvent.event_date.isnot(None),
            CowEvent.event_date <= date_max,
        )
    ).all()
    by_farm_cow: dict[str, dict[str, list[tuple[dt.date, str]]]] = defaultdict(lambda: defaultdict(list))
    for farm, cow_id, event, event_date, event_id, etag in rows:
        if not cow_id or event_date is None:
            continue
        key = _animal_key(cow_id, etag)
        event_date = _transfer_event(transfers, farm, key, event_id, event, event_date)
        if event_date is None:
            continue
        by_farm_cow[farm][str(cow_id)].append((event_date, event))
    intervals = _milking_arrival_intervals(db, [FARM], by_farm_cow, date_max, transfers)
    seen: set[tuple[str, str, dt.date]] = set()
    for (farm, cow_id), spans in intervals.items():
        for start, _end in spans:
            identity = (farm, str(cow_id), start)
            if identity in seen:
                continue
            seen.add(identity)
            month = _month_start(start)
            if month in counts:
                counts[month] += 1
    return counts


def _plain_id(value: object) -> str:
    text = _norm_id(value)
    if text in {"", "NAN", "NONE", "<NA>", "NAT", "NULL", "0"}:
        return ""
    if len(text) > 2 and text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text


def _birth_farm(birth: tuple, report_farm: str = FARM) -> str:
    """Births passed without a farm belong to the report farm.

    The older COF tests recorded those births without a farm column.
    """
    if len(birth) < 4:
        return report_farm
    return str(birth[3] or "").strip() or report_farm


def _extra_farms(fresh: tuple, report_farm: str = FARM) -> set[str]:
    """Farms, other than the report farm, whose births can belong to this fresh."""
    if len(fresh) < 5 or not fresh[4]:
        return set()
    return {str(farm) for farm in fresh[4] if farm and str(farm) != report_farm}


def _within_stillbirth_window(fresh_day: dt.date, born: dt.date) -> bool:
    return abs((born - fresh_day).days) <= _STILL_BIRTH_DAYS


def _open_freshes(freshes: list[tuple], births: list[tuple], report_farm: str = FARM) -> list[tuple]:
    """Freshes with no calf inside the window. One row per cow per day."""
    by_dam_id: dict[str, list[tuple[dt.date, str]]] = defaultdict(list)
    by_dam_etag: dict[str, list[tuple[dt.date, str]]] = defaultdict(list)
    for birth in births:
        day = _as_date(birth[0])
        if day is None:
            continue
        born_on = _birth_farm(birth, report_farm)
        did = _plain_id(birth[1])
        if did:
            by_dam_id[did].append((day, born_on))
            continue
        dreg = _plain_id(birth[2])
        if dreg:
            by_dam_etag[dreg].append((day, born_on))

    def matched(day: dt.date, cow_id: object, etag: object, farms: set[str]) -> bool:
        def hits(candidates: list[tuple[dt.date, str]]) -> bool:
            return any(
                _within_stillbirth_window(day, born) and (born_on == report_farm or born_on in farms)
                for born, born_on in candidates
            )

        did = _plain_id(cow_id)
        if did and hits(by_dam_id.get(did, [])):
            return True
        dreg = _plain_id(etag)
        return bool(dreg) and hits(by_dam_etag.get(dreg, []))

    open_rows: list[tuple] = []
    seen: set[tuple[str, dt.date]] = set()
    for fresh in freshes:
        animal, day, cow_id, etag = fresh[:4]
        if (animal, day) in seen:
            continue
        seen.add((animal, day))
        if matched(day, cow_id, etag, _extra_farms(fresh, report_farm)):
            continue
        open_rows.append(fresh)
    return open_rows


def _still_births(
    freshes: list[tuple],
    births: list[tuple],
    report_farm: str = FARM,
) -> dict[dt.date, int]:
    """A fresh with no calf for that dam within 14 days.

    The birth file names the dam as DID, and as DREG when DID is blank.
    SID is not used. Same day is inside the window. A birth more than 14
    days away is not her calf. A birth on the report farm counts. A birth
    on another farm counts when that farm is named on the fresh: she moved
    there, or it is the farm she calved at on a fresh copied before she arrived.
    """
    counts: dict[dt.date, int] = defaultdict(int)
    for fresh in _open_freshes(freshes, births, report_farm):
        counts[_month_start(fresh[1])] += 1
    return counts


def _other_farms_by_etag(db: Session, raw_etags: list[str], report_farm: str = FARM) -> dict[str, set[str]]:
    """Farms other than the report farm where this ear tag has an event or a purchase."""
    found: dict[str, set[str]] = defaultdict(set)
    wanted = {ear_tag_key(etag) for etag in raw_etags if ear_tag_key(etag)}
    if not wanted:
        return found
    rows = db.execute(
        select(CowEvent.farm, CowEvent.etag).where(
            CowEvent.farm != report_farm,
            CowEvent.etag.in_(raw_etags),
        )
    ).all()
    purchases = db.execute(
        select(
            StockPurchaseAnimal.farm,
            StockPurchaseAnimal.source_farm,
            StockPurchaseAnimal.etag,
        ).where(StockPurchaseAnimal.etag.in_(raw_etags))
    ).all()
    for farm, etag in rows:
        key = ear_tag_key(etag)
        if farm and key in wanted:
            found[key].add(str(farm))
    for farm, source_farm, etag in purchases:
        key = ear_tag_key(etag)
        if key not in wanted:
            continue
        if farm and str(farm) != report_farm:
            found[key].add(str(farm))
        if source_farm and str(source_farm) != report_farm:
            found[key].add(str(source_farm))
    return found


def _freshes_with_farms(
    db: Session,
    freshes: list[tuple],
    transfers: Any,
    report_farm: str = FARM,
) -> list[tuple]:
    """Attach the other farms whose calves can clear each fresh."""
    visited = _other_farms_by_etag(db, [fresh[3] for fresh in freshes if fresh[3]], report_farm)
    calved_at: dict[tuple[str, dt.date], str] = {}
    for other_farm, key, fresh_day, _arrived in transfers.calved_before_arrival:
        if other_farm and str(other_farm) != report_farm and fresh_day is not None:
            calved_at[(key, fresh_day)] = str(other_farm)
    detailed = []
    for animal, day, cow_id, etag in freshes:
        key = ear_tag_key(etag)
        extra = set(visited.get(key, ()))
        calved = calved_at.get((key, day))
        if calved:
            extra.add(calved)
        detailed.append((animal, day, cow_id, etag, extra))
    return detailed


def _candidate_freshes(events: list[CowEvent], transfers: Any, report_farm: str = FARM) -> list[tuple]:
    """Freshes at lactation 1 or above, after copies and leavers are removed."""
    freshes = []
    seen: set[tuple[str, dt.date]] = set()
    for row in events:
        day = _adjusted_day(transfers, row, report_farm)
        if day is None or _event_name(row) != "FRESH":
            continue
        lact_n = _lact(row.lact)
        if lact_n is None or lact_n < 1:
            continue
        animal = _animal_key(row.cow_id, row.etag)
        if (animal, day) in seen:
            continue
        seen.add((animal, day))
        freshes.append((animal, day, row.cow_id, row.etag))
    return freshes


def _unmatched_stillbirths(
    db: Session,
    events: list[CowEvent],
    transfers: Any,
    report_farm: str = FARM,
) -> list[tuple[dt.date, object, object]]:
    """Freshes the stillbirth row counts, as (day, cow id, eartag)."""
    freshes = _freshes_with_farms(
        db,
        _candidate_freshes(events, transfers, report_farm),
        transfers,
        report_farm,
    )
    births = list(
        db.execute(
            select(HerdBirth.bdat, HerdBirth.dam_id, HerdBirth.dam_etag, HerdBirth.farm)
        ).all()
    )
    return [(fresh[1], fresh[2], fresh[3]) for fresh in _open_freshes(freshes, births, report_farm)]


def _stillbirth_counts(
    db: Session,
    events: list[CowEvent],
    transfers: Any,
    report_farm: str = FARM,
) -> dict[dt.date, int]:
    counts: dict[dt.date, int] = defaultdict(int)
    for day, _cow_id, _etag in _unmatched_stillbirths(db, events, transfers, report_farm):
        counts[_month_start(day)] += 1
    return counts


def stillbirth_counts_for_farm(
    db: Session,
    report_farm: str,
    events: list[CowEvent],
    transfers: Any,
) -> dict[dt.date, int]:
    """Stillbirths for one farm, using the COF Sainsbury's matching rule."""
    return _stillbirth_counts(db, events, transfers, report_farm)


def _zero(months: list[dt.date]) -> dict[dt.date, int]:
    return {month: 0 for month in months}


def _add(counts: dict[dt.date, int], month: dt.date, seen: set[tuple[Any, ...]], *identity: Any) -> None:
    if month not in counts:
        return
    key = (month, *identity)
    if key in seen:
        return
    seen.add(key)
    counts[month] += 1


def _commercial_animals(db: Session, events: list[CowEvent], transfers: Any) -> set[tuple[dt.date, str]]:
    """Cows sold for milking, or sold or moved to ALH, BNK, SFR, or PRK."""
    found: set[tuple[dt.date, str]] = set()
    for row in events:
        day = _adjusted_day(transfers, row)
        lact_n = _lact(row.lact)
        if day is None or lact_n is None or lact_n < 1:
            continue
        if not _is_commercial_event(_event_name(row), row.remark):
            continue
        found.add((_month_start(day), _animal_key(row.cow_id, row.etag)))
    purchases = db.execute(
        select(
            StockPurchaseAnimal.farm,
            StockPurchaseAnimal.etag,
            StockPurchaseAnimal.lact,
            StockPurchaseAnimal.accrual_date,
            StockPurchaseAnimal.edat,
        ).where(
            StockPurchaseAnimal.source_farm == FARM,
            StockPurchaseAnimal.farm.in_(tuple(OUR_FARMS)),
        )
    ).all()
    for dest_farm, etag, lact, accrual_date, edat in purchases:
        lact_n = _lact(lact)
        arrived = _as_date(accrual_date) or _as_date(edat)
        if dest_farm not in OUR_FARMS or lact_n is None or lact_n < 1 or arrived is None:
            continue
        found.add((_month_start(arrived), _animal_key(None, etag)))
    return found


def _measure_counts(
    db: Session,
    events: list[CowEvent],
    months: list[dt.date],
    transfers: Any,
) -> dict[str, dict[dt.date, int]]:
    counts = {
        key: _zero(months)
        for _label, key, blank in ROW_SPECS
        if not blank
    }
    seen: dict[str, set[tuple[Any, ...]]] = defaultdict(set)
    disease_records: list[dict[str, Any]] = []
    commercial_animals = _commercial_animals(db, events, transfers)

    for row in events:
        day = _adjusted_day(transfers, row)
        if day is None:
            continue
        month = _month_start(day)
        name = _event_name(row)
        lact_n = _lact(row.lact)
        animal = _animal_key(row.cow_id, row.etag)
        remark = row.remark
        commercial = (month, animal) in commercial_animals or _is_commercial_event(name, remark)
        ofs = _is_ofs(remark, row.dest)

        if name == "FRESH" and lact_n is not None and lact_n >= 1:
            if lact_n == 1:
                _add(counts["heifers_calved"], month, seen["heifers_calved"], animal, day)
            elif lact_n >= 2:
                _add(counts["cows_calved"], month, seen["cows_calved"], animal, day)

        cow = lact_n is not None and lact_n >= 1
        if cow and name == "DIED":
            _add(counts["culled_and_died"], month, seen["culled_and_died"], animal)
            if not ofs:
                _add(counts["died_on_farm"], month, seen["died_on_farm"], animal)
        elif cow and name == "SOLD" and not commercial:
            _add(counts["culled_and_died"], month, seen["culled_and_died"], animal)
        if cow and commercial:
            _add(counts["commercial_sales"], month, seen["commercial_sales"], animal)
        if cow and name == "SOLD" and (remark or "").strip().upper() == "TB":
            _add(counts["culled_tb"], month, seen["culled_tb"], animal)
        if lact_n == 1 and (name == "SOLD" or (name == "DIED" and ofs)):
            _add(counts["heifers_culled"], month, seen["heifers_culled"], animal)
        if cow and name == "SOLD" and not commercial:
            dim = _dim_days(day, _as_date(row.fdat), row.dim)
            if dim is not None and 0 <= dim <= _DIM_LIMIT:
                _add(counts["culled_30_dim"], month, seen["culled_30_dim"], animal)

        age = _age_days(_as_date(row.bdat), day)
        if (
            name == "DIED"
            and _is_calf_mortality_death(lact_n, remark, row.dest)
            and age is not None
            and _DEATHS_1_28_MIN_DAYS <= age <= _DEATHS_1_28_MAX_DAYS
        ):
            _add(counts["deaths_1_28"], month, seen["deaths_1_28"], animal)

        if name in {"MAST", "DA", "MF", "RP", "PNEU", "SCOUR", "SCOURS"}:
            disease_records.append(
                {
                    "cow_id": row.cow_id,
                    "etag": row.etag,
                    "event": name,
                    "event_date": day,
                    "farm": FARM,
                    "remark": remark,
                    "lact": lact_n,
                    "bdat": _as_date(row.bdat),
                    "dim": row.dim,
                    "fdat": _as_date(row.fdat),
            }
        )

    for month, animal in commercial_animals:
        _add(counts["commercial_sales"], month, seen["commercial_sales"], animal)

    for month, count in _stillbirth_counts(db, events, transfers).items():
        if month in counts["still_births"]:
            counts["still_births"][month] += count

    _add_disease(counts, disease_records, months)
    return counts


def _kept(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return filter_disease_episode_records(records)


def _in_month(record: dict[str, Any], months: set[dt.date]) -> dt.date | None:
    day = _as_date(record.get("event_date"))
    if day is None:
        return None
    month = _month_start(day)
    if month not in months:
        return None
    return month


def _add_disease(
    counts: dict[str, dict[dt.date, int]],
    records: list[dict[str, Any]],
    months: list[dt.date],
) -> None:
    month_set = set(months)

    def bucket(kept: list[dict[str, Any]], key: str, predicate) -> None:
        for record in kept:
            month = _in_month(record, month_set)
            if month is None or not predicate(record):
                continue
            counts[key][month] += 1

    by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_code[disease_episode_code(record.get("event"))].append(record)

    bucket(_kept(by_code.get("MF", [])), "milk_fever", lambda _record: True)
    bucket(_kept(by_code.get("DA", [])), "lda", lambda _record: True)
    bucket(_kept(by_code.get("RP", [])), "retained_placenta", lambda _record: True)

    mastitis = _kept(by_code.get("MAST", []))
    bucket(mastitis, "mastitis", lambda _record: True)
    bucket(
        mastitis,
        "mastitis_30_dim",
        lambda record: _within_30_dim(record),
    )
    abx = _kept(
        [record for record in by_code.get("MAST", []) if not is_uddermint_mastitis_remark(record.get("remark"))]
    )
    bucket(abx, "mastitis_abx", lambda _record: True)

    def calf(record: dict[str, Any]) -> bool:
        if record.get("lact") != 0:
            return False
        return _rearing_age_band(_as_date(record.get("bdat")), _as_date(record.get("event_date"))) == "calf"

    bucket(_kept(by_code.get("PNEU", [])), "calf_pneumonia", calf)
    bucket(_kept(by_code.get("SCOURS", [])), "calf_scours", calf)


def _within_30_dim(record: dict[str, Any]) -> bool:
    dim = _dim_days(_as_date(record.get("event_date")), _as_date(record.get("fdat")), record.get("dim"))
    return dim is not None and 0 <= dim <= _DIM_LIMIT


def _bounds(events: list[CowEvent], births: list[dt.date], today: dt.date) -> tuple[dt.date, dt.date]:
    last_full = _last_full_month(today)
    default_from = _shift_month(last_full, -1)
    dates = [_as_date(row.event_date) for row in events]
    dates.extend(births)
    dated = [day for day in dates if day is not None and _month_start(day) <= last_full]
    earliest = _month_start(min(dated)) if dated else default_from
    if earliest > last_full:
        earliest = default_from
    return earliest, last_full


def build_sainsburys_report(
    db: Session,
    *,
    month_from: dt.date | None = None,
    month_to: dt.date | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    today = today or dt.date.today()
    events = _load_events(db)
    birth_days = [
        day
        for day in db.scalars(select(HerdBirth.bdat).where(HerdBirth.farm == FARM, HerdBirth.bdat.isnot(None))).all()
        if day is not None
    ]
    slider_min, slider_max = _bounds(events, list(birth_days), today)
    default_to = slider_max
    default_from = max(slider_min, _shift_month(default_to, -1))
    selected_from = _month_start(month_from) if month_from is not None else default_from
    selected_to = _month_start(month_to) if month_to is not None else default_to
    selected_from = min(max(selected_from, slider_min), slider_max)
    selected_to = min(max(selected_to, slider_min), slider_max)
    if selected_from > selected_to:
        selected_from, selected_to = selected_to, selected_from

    slider_months = _iter_months(slider_min, slider_max)
    months = _iter_months(selected_from, selected_to)
    # Newest full month sits next to the measure names.
    shown_months = list(reversed(months))
    transfers = load_transfer_dates(db)
    inventory = list(db.scalars(select(HerdInventory).where(HerdInventory.farm == FARM)).all())
    spans = _herd_spans(events, transfers, inventory)
    values = _measure_counts(db, events, months, transfers)
    milk = cows_in_milk_for_dates(db, [FARM], [_month_end(month) for month in months])
    arrivals = _bought_in(db, months, transfers)

    for month in months:
        values["cows_in_herd"][month] = _present(spans, _month_end(month))
        values["cows_in_milk"][month] = int(milk.get((FARM, _month_end(month)), 0))
        values["bought_in"][month] = arrivals.get(month, 0)

    rows = []
    for label, key, blank in ROW_SPECS:
        if blank:
            month_values = [None for _month in shown_months]
        else:
            month_values = [int(values[key][month]) for month in shown_months]
        rows.append({"label": label, "blank": blank, "figures": month_values})

    blank_labels = [label for label, _key, blank in ROW_SPECS if blank]
    return {
        "farm": FARM,
        "rows": rows,
        "months": [{"iso": month.isoformat()[:7], "label": _month_label(month)} for month in shown_months],
        "slider": {
            "months": [{"iso": month.isoformat()[:7], "label": _month_label(month)} for month in slider_months],
            "from": selected_from.isoformat()[:7],
            "to": selected_to.isoformat()[:7],
        },
        "blank_labels": blank_labels,
    }
