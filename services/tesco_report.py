"""Monthly return for Tesco.

BNK, SFR, and PRK are separate farms. BNK is the barn name already stored
on the herd file, so ALH animals are not added in. SFR and PRK use the
events and inventory on their own farm.

Herd rows are the animals still there at the end of the month. The other
rows count what happened during the calendar month. The month still in
progress is left out. Caesarean-style gaps stay blank where Mark left the
event undefined. Angus calves sold are CBRD 121 only.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from services.cows_in_milk import _animal_key, _as_date, _transfer_event, load_transfer_dates
from services.database import (
    CowEvent,
    HerdBirth,
    HerdInventory,
    StockBnameTransfer,
    StockPurchaseAnimal,
)
from services.event_farms import event_farm, event_farm_in
from services.events_common import (
    OFS_DEST_PREFIXES,
    SALES_DAIRY_REMARKS,
    _calf_context,
    _completed_age_months,
    _recorded_calf_kind,
    dairy_remark_farm,
    filter_disease_episode_records,
    is_uddermint_mastitis_remark,
)
from services.farm_movements import parse_destination_farm
from services.sainsburys_report import _dim_days, stillbirth_counts_for_farm

TESCO_FARMS: tuple[str, ...] = ("BNK", "SFR", "PRK")
_HERD_FARMS = frozenset({"ALH", "BNK", "SFR", "PRK", "COF"})
_MOVE_EVENTS = frozenset({"SOLD", "MOVEOFF", "TRANSF"})
_LEAVE_EVENTS = frozenset({"SOLD", "DIED"})
_CULL_DIM_LIMIT = 100
_OFS_MAX_AGE_DAYS = 42
_ANGUS_CROSS_CBRD = 121
_ANGUS_MAX_AGE_DAYS = 60

_INTRO = {
    "BNK": "Information for Tesco. Bank Farm only, taken from the BNK barn name and kept separate from ALH.",
    "SFR": "Information for Tesco. Park Hall only, from Park Hall's own herd.",
    "PRK": "Information for Tesco. The Parkes only, from The Parkes' own herd.",
}

# label, key, blank. Blank rows have no agreed event code yet.
ROW_SPECS: tuple[tuple[str, str, bool], ...] = (
    ("Cows - Dry Cow Therapy", "dry_cow_therapy", False),
    ("Total - Mastitis Tube Courses", "mastitis_tubes", False),
    ("Cows - Injections", "injections", True),
    ("Antibiotics to Dairy Replacement Greater than 6 Months", "abx_over_6", True),
    ("Antibiotics to Dairy Replacement Less than 6 Months - Scour", "abx_scour", True),
    ("Antibiotics to Dairy Replacement Less than 6 Months - Pneumonia", "abx_pneumonia", True),
    ("Antibiotics to Dairy Replacement Less than 6 Months - Other", "abx_other", True),
    ("Number of Cows Culled in First 100 Days", "culled_100_dim", False),
    ("Number of Cows Died or Culled On Farm", "died_or_ofs", False),
    ("Number of Calves Stillborn", "stillborn", False),
    ("Number of Dairy Replacements Dying before Calving", "replacements_died", False),
    ("Number of Cow Culls Due to TB", "cow_tb", False),
    ("Total Number of Dairy Replacements Less than 6 Months", "replacements_under_6", False),
    ("Total Number of Dairy Replacements Greater than 6 Months", "replacements_over_6", False),
    ("Number of Youngstock Culls Due to TB", "youngstock_tb", False),
    ("Total Number Of Viable Calves 1-42 days Euthanised", "ofs_under_42", False),
    ("Estimated Number of Angus Calves Sold", "angus_calves", False),
)

_PENDING_KEYS = frozenset({"injections", "abx_over_6", "abx_scour", "abx_pneumonia", "abx_other"})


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


def _lact(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _event_name(row: CowEvent) -> str:
    return (row.event or "").strip().upper()


def _is_cow(lact: int | None) -> bool:
    return lact is not None and lact >= 1


def _cbrd(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_orb(remark: str | None) -> bool:
    return (remark or "").strip().upper().startswith("ORB")


def _is_tb_remark(remark: str | None) -> bool:
    return (remark or "").strip().upper() == "TB"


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


def _other_herds(farm: str) -> frozenset[str]:
    return _HERD_FARMS - {farm}


def _moved_to(remark: str | None, farm: str) -> str | None:
    """Another Thomasson herd named on the remark. This farm is not a destination."""
    others = _other_herds(farm)
    parsed = parse_destination_farm(remark)
    if parsed in others:
        return parsed
    mapped = dairy_remark_farm(remark)
    if mapped == "PKS":
        mapped = "PRK"
    if mapped in others:
        return mapped
    return None


def _is_commercial(name: str, remark: str | None, farm: str) -> bool:
    """Milking sale to an outside buyer, or a sale or move to one of our other farms."""
    if name == "SOLD" and (remark or "").strip().upper() in SALES_DAIRY_REMARKS:
        return True
    return name in _MOVE_EVENTS and _moved_to(remark, farm) is not None


def _adjusted_day(transfers: Any, farm: str, row: CowEvent) -> dt.date | None:
    day = _as_date(row.event_date)
    if day is None:
        return None
    return _transfer_event(
        transfers,
        farm,
        _animal_key(row.cow_id, row.etag),
        row.id,
        _event_name(row),
        day,
    )


def _identity(cow_id: object, etag: object) -> str | None:
    if not str(cow_id or "").strip() and not str(etag or "").strip():
        return None
    return _animal_key(cow_id, etag)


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


def _load_events(db: Session, farm: str) -> tuple[list[CowEvent], list[CowEvent]]:
    """Events that happened on this farm, then every event its animals have.

    They differ only for an animal who changed between ALH and BNK. Monthly
    figures count the first list. The second works out which animals were here.
    """
    rows = db.execute(
        select(CowEvent, event_farm(db)).where(or_(CowEvent.farm == farm, event_farm_in(db, [farm])))
    ).all()
    return [row for row, on_farm in rows if on_farm == farm], [row for row, _on_farm in rows]


def _commercial_animals(db: Session, farm: str, events: list[CowEvent], transfers: Any) -> set[tuple[dt.date, str]]:
    """Cows sold for milking, or sold or moved to another Thomasson farm."""
    found: set[tuple[dt.date, str]] = set()
    for row in events:
        day = _adjusted_day(transfers, farm, row)
        lact_n = _lact(row.lact)
        if day is None or not _is_cow(lact_n):
            continue
        if not _is_commercial(_event_name(row), row.remark, farm):
            continue
        found.add((_month_start(day), _animal_key(row.cow_id, row.etag)))
    others = tuple(_other_herds(farm))
    if not others:
        return found
    purchases = db.execute(
        select(
            StockPurchaseAnimal.farm,
            StockPurchaseAnimal.etag,
            StockPurchaseAnimal.lact,
            StockPurchaseAnimal.accrual_date,
            StockPurchaseAnimal.edat,
        ).where(
            StockPurchaseAnimal.source_farm == farm,
            StockPurchaseAnimal.farm.in_(others),
        )
    ).all()
    for dest_farm, etag, lact, accrual_date, edat in purchases:
        lact_n = _lact(lact)
        arrived = _as_date(accrual_date) or _as_date(edat)
        if dest_farm not in others or not _is_cow(lact_n) or arrived is None:
            continue
        found.add((_month_start(arrived), _animal_key(None, etag)))
    return found


def _new_animal() -> dict[str, Any]:
    return {
        "cow_id": None,
        "etag": None,
        "bdat": None,
        "cbrd": None,
        "gndr": None,
        "edat": None,
        "born_here": False,
        "entry": None,
        "left": None,
        "lact1_fresh": None,
        "seen_cow": False,
    }


def _animals(db: Session, farm: str) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}

    def slot(cow_id: object, etag: object) -> dict[str, Any] | None:
        key = _identity(cow_id, etag)
        if key is None:
            return None
        animal = found.get(key)
        if animal is None:
            animal = _new_animal()
            found[key] = animal
        if animal["cow_id"] is None and str(cow_id or "").strip():
            animal["cow_id"] = cow_id
        if animal["etag"] is None and str(etag or "").strip():
            animal["etag"] = etag
        return animal

    def remember_born(animal: dict[str, Any], born: dt.date | None) -> None:
        if born is None:
            return
        if animal["bdat"] is None or born < animal["bdat"]:
            animal["bdat"] = born

    def remember_breed(animal: dict[str, Any], cbrd: object, gndr: object) -> None:
        if animal["cbrd"] is None and cbrd is not None and cbrd != "":
            animal["cbrd"] = cbrd
        if animal["gndr"] is None and str(gndr or "").strip():
            animal["gndr"] = gndr

    def remember_entry(animal: dict[str, Any], day: dt.date | None) -> None:
        if day is None:
            return
        if animal["entry"] is None or day < animal["entry"]:
            animal["entry"] = day

    def remember_left(animal: dict[str, Any], day: dt.date | None) -> None:
        if day is None:
            return
        if animal["left"] is None or day < animal["left"]:
            animal["left"] = day

    births = db.execute(
        select(HerdBirth.cow_id, HerdBirth.etag, HerdBirth.bdat, HerdBirth.cbrd, HerdBirth.gndr).where(
            HerdBirth.farm == farm
        )
    ).all()
    for cow_id, etag, bdat, cbrd, gndr in births:
        animal = slot(cow_id, etag)
        if animal is None:
            continue
        animal["born_here"] = True
        remember_born(animal, _as_date(bdat))
        remember_breed(animal, cbrd, gndr)

    inventory = db.execute(
        select(
            HerdInventory.cow_id,
            HerdInventory.etag,
            HerdInventory.bdat,
            HerdInventory.edat,
            HerdInventory.cbrd,
            HerdInventory.lact,
        ).where(HerdInventory.farm == farm)
    ).all()
    for cow_id, etag, bdat, edat, cbrd, lact in inventory:
        animal = slot(cow_id, etag)
        if animal is None:
            continue
        remember_born(animal, _as_date(bdat))
        arrived = _as_date(edat)
        if arrived is not None and (animal["edat"] is None or arrived < animal["edat"]):
            animal["edat"] = arrived
        remember_breed(animal, cbrd, None)
        if _is_cow(_lact(lact)):
            animal["seen_cow"] = True

    purchases = db.execute(
        select(
            StockPurchaseAnimal.etag,
            StockPurchaseAnimal.bdat,
            StockPurchaseAnimal.edat,
            StockPurchaseAnimal.accrual_date,
            StockPurchaseAnimal.lact,
            StockPurchaseAnimal.cbrd,
            StockPurchaseAnimal.gndr,
        ).where(StockPurchaseAnimal.farm == farm)
    ).all()
    for etag, bdat, edat, accrual_date, lact, cbrd, gndr in purchases:
        animal = slot(None, etag)
        if animal is None:
            continue
        remember_born(animal, _as_date(bdat))
        remember_breed(animal, cbrd, gndr)
        remember_entry(animal, _as_date(accrual_date) or _as_date(edat))
        if _is_cow(_lact(lact)):
            animal["seen_cow"] = True

    return found


def _fill_from_events(
    animals: dict[str, dict[str, Any]],
    events: list[CowEvent],
    transfers: Any,
    farm: str,
) -> None:
    def slot(cow_id: object, etag: object) -> dict[str, Any] | None:
        key = _identity(cow_id, etag)
        if key is None:
            return None
        animal = animals.get(key)
        if animal is None:
            animal = _new_animal()
            animals[key] = animal
        if animal["cow_id"] is None and str(cow_id or "").strip():
            animal["cow_id"] = cow_id
        if animal["etag"] is None and str(etag or "").strip():
            animal["etag"] = etag
        return animal

    for row in events:
        animal = slot(row.cow_id, row.etag)
        if animal is None:
            continue
        born = _as_date(row.bdat)
        if born is not None and (animal["bdat"] is None or born < animal["bdat"]):
            animal["bdat"] = born
        if animal["cbrd"] is None and row.cbrd is not None:
            animal["cbrd"] = row.cbrd
        if animal["gndr"] is None and str(row.gndr or "").strip():
            animal["gndr"] = row.gndr
        edat = _as_date(row.edat)
        if edat is not None and (animal["edat"] is None or edat < animal["edat"]):
            animal["edat"] = edat
        day = _adjusted_day(transfers, farm, row)
        if day is None:
            continue
        lact_n = _lact(row.lact)
        name = _event_name(row)
        if lact_n is not None and lact_n >= 1:
            animal["seen_cow"] = True
        if name == "FRESH" and lact_n == 1 and (animal["lact1_fresh"] is None or day < animal["lact1_fresh"]):
            animal["lact1_fresh"] = day
        if name in _LEAVE_EVENTS and (animal["left"] is None or day < animal["left"]):
            animal["left"] = day

    for (left_farm, key), day in transfers.left_before_sale.items():
        if left_farm != farm or key not in animals or day is None:
            continue
        animal = animals[key]
        if animal["left"] is None or day < animal["left"]:
            animal["left"] = day
    for (entry_farm, key), day in transfers.entry_dates.items():
        if entry_farm != farm or key not in animals or day is None:
            continue
        animal = animals[key]
        if animal["entry"] is None or day < animal["entry"]:
            animal["entry"] = day


def _apply_bname_changes(db: Session, animals: dict[str, dict[str, Any]], farm: str) -> None:
    """An animal who came from or went to the other half of the ALH file."""
    rows = db.scalars(
        select(StockBnameTransfer)
        .where(or_(StockBnameTransfer.from_farm == farm, StockBnameTransfer.to_farm == farm))
        .order_by(StockBnameTransfer.transfer_date, StockBnameTransfer.id)
    ).all()
    for row in rows:
        animal = animals.get(_identity(row.cow_id, row.etag) or "")
        if animal is None:
            continue
        if row.to_farm == farm:
            animal["born_here"] = False
            animal["entry"] = row.transfer_date
        elif animal["left"] is None or row.transfer_date < animal["left"]:
            animal["left"] = row.transfer_date


def _replacement_start(animal: dict[str, Any]) -> dt.date | None:
    born = animal["bdat"]
    entry = animal["entry"]
    edat = animal["edat"]
    if animal["born_here"] and born is not None:
        return born
    if entry is not None:
        return entry
    if edat is not None and (born is None or edat != born):
        return edat
    return born


def _replacement_stop(animal: dict[str, Any]) -> dt.date | None:
    """The day she stops being a replacement. She is not counted on that day."""
    if animal["lact1_fresh"] is not None:
        calved = animal["lact1_fresh"]
    elif animal["seen_cow"]:
        calved = dt.date.min
    else:
        calved = None
    dates = [day for day in (calved, animal["left"]) if day is not None]
    if not dates:
        return None
    return min(dates)


def _is_dairy_replacement(farm: str, animal: dict[str, Any], facts: Any) -> bool:
    """Same dairy-heifer split the Health tiles use. A cow is not a replacement."""
    return (
        _recorded_calf_kind(farm, animal["cow_id"], animal["etag"], animal["cbrd"], animal["gndr"], facts)
        == "dairy"
    )


def _replacement_counts(
    db: Session,
    farm: str,
    events: list[CowEvent],
    months: list[dt.date],
    transfers: Any,
    today: dt.date,
) -> tuple[dict[dt.date, int], dict[dt.date, int]]:
    """Dairy heifers on the farm at each month end, split on the 6-month birthday.

    Less than 6 months is before that birthday. The birthday itself is the
    greater-than-6 row, which is how the Health age bands change group, so
    the two rows include every dairy replacement.
    """
    under = _zero(months)
    over = _zero(months)
    animals = _animals(db, farm)
    _fill_from_events(animals, events, transfers, farm)
    _apply_bname_changes(db, animals, farm)
    facts, _pens, _bulls = _calf_context(db, [farm], today)
    for animal in animals.values():
        if not _is_dairy_replacement(farm, animal, facts):
            continue
        start = _replacement_start(animal)
        born = animal["bdat"]
        if start is None or born is None:
            continue
        stop = _replacement_stop(animal)
        for month in months:
            day = _month_end(month)
            if start > day or (stop is not None and day >= stop):
                continue
            age = _completed_age_months(born, day)
            if age is None:
                continue
            if age < 6:
                under[month] += 1
            else:
                over[month] += 1
    return under, over


def _measure_counts(
    db: Session,
    farm: str,
    events: list[CowEvent],
    months: list[dt.date],
    transfers: Any,
    today: dt.date,
    animal_events: list[CowEvent],
) -> dict[str, dict[dt.date, int]]:
    counts = {key: _zero(months) for _label, key, blank in ROW_SPECS if not blank}
    seen: dict[str, set[tuple[Any, ...]]] = defaultdict(set)
    commercial = _commercial_animals(db, farm, events, transfers)
    mastitis: list[dict[str, Any]] = []
    facts, _pens, _bulls = _calf_context(db, [farm], today)

    for row in events:
        day = _adjusted_day(transfers, farm, row)
        if day is None:
            continue
        month = _month_start(day)
        name = _event_name(row)
        lact_n = _lact(row.lact)
        animal = _animal_key(row.cow_id, row.etag)
        remark = row.remark
        commercial_sale = (month, animal) in commercial or _is_commercial(name, remark, farm)

        if name == "DRY" and _is_cow(lact_n) and not _is_orb(remark):
            _add(counts["dry_cow_therapy"], month, seen["dry_cow_therapy"], animal, day)

        if name == "MAST":
            mastitis.append(
                {
                    "cow_id": row.cow_id,
                    "etag": row.etag,
                    "event": name,
                    "event_date": day,
                    "farm": farm,
                    "remark": remark,
                }
            )

        if name == "SOLD" and _is_cow(lact_n) and not commercial_sale:
            dim = _dim_days(day, _as_date(row.fdat), row.dim)
            if dim is not None and 0 <= dim <= _CULL_DIM_LIMIT:
                _add(counts["culled_100_dim"], month, seen["culled_100_dim"], animal)

        if _is_cow(lact_n) and (name == "DIED" or (name == "SOLD" and _is_ofs(remark, row.dest))):
            _add(counts["died_or_ofs"], month, seen["died_or_ofs"], animal)

        if (
            name == "DIED"
            and lact_n == 0
            and _recorded_calf_kind(farm, row.cow_id, row.etag, row.cbrd, row.gndr, facts) == "dairy"
        ):
            _add(counts["replacements_died"], month, seen["replacements_died"], animal)

        if name == "SOLD" and _is_tb_remark(remark) and _is_cow(lact_n):
            _add(counts["cow_tb"], month, seen["cow_tb"], animal)
        if name == "SOLD" and _is_tb_remark(remark) and lact_n == 0:
            _add(counts["youngstock_tb"], month, seen["youngstock_tb"], animal)

        age = _age_days(_as_date(row.bdat), day)
        if (
            name in _LEAVE_EVENTS
            and _is_ofs(remark, row.dest)
            and age is not None
            and age < _OFS_MAX_AGE_DAYS
        ):
            _add(counts["ofs_under_42"], month, seen["ofs_under_42"], animal, day)
        if (
            name == "SOLD"
            and _cbrd(row.cbrd) == _ANGUS_CROSS_CBRD
            and age is not None
            and age < _ANGUS_MAX_AGE_DAYS
        ):
            _add(counts["angus_calves"], month, seen["angus_calves"], animal, day)

    kept = filter_disease_episode_records(
        [record for record in mastitis if not is_uddermint_mastitis_remark(record.get("remark"))]
    )
    for record in kept:
        day = _as_date(record.get("event_date"))
        if day is None:
            continue
        month = _month_start(day)
        animal = _animal_key(record.get("cow_id"), record.get("etag"))
        _add(counts["mastitis_tubes"], month, seen["mastitis_tubes"], animal, day)

    for month, count in stillbirth_counts_for_farm(db, farm, events, transfers).items():
        if month in counts["stillborn"]:
            counts["stillborn"][month] += count

    under, over = _replacement_counts(db, farm, animal_events, months, transfers, today)
    counts["replacements_under_6"] = under
    counts["replacements_over_6"] = over
    return counts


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


def build_tesco_report(
    db: Session,
    farm: str,
    *,
    month_from: dt.date | None = None,
    month_to: dt.date | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    farm = (farm or "").strip().upper()
    if farm not in TESCO_FARMS:
        raise ValueError("Tesco is reported for BNK, SFR, and PRK.")
    today = today or dt.date.today()
    events, animal_events = _load_events(db, farm)
    birth_days = [
        day
        for day in db.scalars(select(HerdBirth.bdat).where(HerdBirth.farm == farm, HerdBirth.bdat.isnot(None))).all()
        if day is not None
    ]
    slider_min, slider_max = _bounds(events, list(birth_days), today)
    default_from = max(slider_min, _shift_month(slider_max, -1))
    selected_from = _month_start(month_from) if month_from is not None else default_from
    selected_to = _month_start(month_to) if month_to is not None else slider_max
    selected_from = min(max(selected_from, slider_min), slider_max)
    selected_to = min(max(selected_to, slider_min), slider_max)
    if selected_from > selected_to:
        selected_from, selected_to = selected_to, selected_from

    slider_months = _iter_months(slider_min, slider_max)
    months = _iter_months(selected_from, selected_to)
    shown_months = list(reversed(months))
    transfers = load_transfer_dates(db)
    values = _measure_counts(db, farm, events, months, transfers, today, animal_events)

    rows = []
    for label, key, blank in ROW_SPECS:
        if blank:
            month_values = [None for _month in shown_months]
        else:
            month_values = [int(values[key][month]) for month in shown_months]
        rows.append({"label": label, "blank": blank, "figures": month_values})

    pending = [label for label, key, blank in ROW_SPECS if blank and key in _PENDING_KEYS]
    return {
        "farm": farm,
        "lead": (
            f"{_INTRO[farm]} Herd counts are the figure at the end of the month. "
            "The month still in progress is left out."
        ),
        "rows": rows,
        "months": [{"iso": month.isoformat()[:7], "label": _month_label(month)} for month in shown_months],
        "slider": {
            "months": [{"iso": month.isoformat()[:7], "label": _month_label(month)} for month in slider_months],
            "from": selected_from.isoformat()[:7],
            "to": selected_to.isoformat()[:7],
        },
        "pending_labels": pending,
        "ambiguous_note": "",
    }
