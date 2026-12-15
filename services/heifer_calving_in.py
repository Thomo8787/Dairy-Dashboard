"""Dairy heifer calves that calve into the milking herd.

The Youngstock Health tile is one herd-wide percent. It does not follow
the count / percent / both switch. The main figure is calves born 24 to
27 months ago. The figure underneath is calves born 24 to 36 months ago.

A month is a calendar month. Both ends of each window are included. The
day of the month is kept, and clamped when that day does not exist in
the target month (31 March minus one month is 28 or 29 February).

On 14 Dec 2026 the windows are:

- 24 to 27 months: born 14 Sep 2024 to 14 Dec 2024
- 24 to 36 months: born 14 Dec 2023 to 14 Dec 2024

A dairy heifer calf is the DNB definition at birth: lactation 0, female,
and a dairy sire. Birth records are lactation 0. Female and dairy there
means calf breed under 105 and GNDR F, which is how a birth is classed
dairy. When she is still on the herd file, her sire breed, sex, and
reproductive code have to pass the same ``is_dairy_heifer`` check with
lactation 0. Calving does not take her out of the group.

She is a success when she has had a first calving into the herd, she is
in calf now, or she is still on the herd file at lactation 0 and her last
heifer service has no pregnancy check (PREG or OPEN) after it. An abort
that started lactation 1 is a calving; DairyComp stores it as a fresh with
a days-pregnant remark (``227 DAYS``). A calf who left before calving
stays in the group and is not a success, whatever her last service was.

All five farms are one herd. A heifer reared on one farm who calved on
another is one animal, matched on her ear tag. Spaces, case, zeros after
the country letters, and a missing ``UK`` do not make a different tag.
A row with no ear tag takes the tag another row gives the same farm, cow
ID, and birth date. Otherwise it matches her cow ID on that farm, only
when the birth dates agree, and never a calf with a different ear tag:
DairyComp gives a leaver's ID to a new animal.

The birth window is the only events read: fresh, abort, service, and
pregnancy check rows on or after the oldest birth date. The current herd file is the inventory
snapshot, not a history.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import CowEvent, HerdBirth, HerdInventory
from services.farms import HERD_FARM_OPTIONS
from services.herd_import_utils import CATEGORY_DAIRY, category_from_birth

# Same pregnant codes the fertility tiles use (DairyComp RC 5 and 6).
_PREGNANT_RC = (5, 6)
_RECENT_MONTHS = 27
_WIDE_MONTHS = 36
_CLOSE_MONTHS = 24


def herd_summary_missing_calved_in(summary: Any) -> bool:
    """True when a saved Home snapshot has no calved-in percent."""
    if not isinstance(summary, dict):
        return True
    young = summary.get("youngstock")
    if not isinstance(young, dict):
        return True
    return "calved_in" not in young


def subtract_months(day: dt.date, months: int) -> dt.date:
    """The same calendar day, ``months`` earlier.

    The day clamps to the last day of the target month.
    """
    if months < 0:
        raise ValueError(months)
    index = day.year * 12 + (day.month - 1) - months
    year, month_index = divmod(index, 12)
    month = month_index + 1
    if month == 12:
        following = dt.date(year + 1, 1, 1)
    else:
        following = dt.date(year, month + 1, 1)
    last_day = (following - dt.timedelta(days=1)).day
    return dt.date(year, month, min(day.day, last_day))


def calved_in_windows(today: dt.date) -> dict[str, dt.date]:
    """Inclusive birth dates for the two tile windows.

    ``recent`` is 24 to 27 months before ``today``. ``wide`` is 24 to 36
    months before ``today``. The recent window sits inside the wide one.
    """
    newest = subtract_months(today, _CLOSE_MONTHS)
    return {
        "recent_from": subtract_months(today, _RECENT_MONTHS),
        "recent_to": newest,
        "wide_from": subtract_months(today, _WIDE_MONTHS),
        "wide_to": newest,
    }


def _as_date(value: Any) -> dt.date | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return None


def _whole(value: Any) -> int | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return int(number)


def _cow_key(cow_id: Any) -> str:
    text = str(cow_id or "").strip()
    if text.lower() in {"", "0", "none", "nan"}:
        return ""
    return text


def _tag_key(etag: Any) -> str:
    from services.cattle_sale_pdf import normalize_etag

    text = str(etag or "").strip()
    if text.lower() in {"", "none", "nan", "?"}:
        return ""
    return normalize_etag(text)


def _starts_lactation_one(
    lact: Any,
    fdat: dt.date | None,
    event_date: dt.date | None,
) -> bool:
    """An abort that DairyComp opened lactation 1 with."""
    return _whole(lact) == 1 and fdat is not None and fdat == event_date


class _Calf:
    def __init__(self, born: dt.date, tag: str) -> None:
        self.born = born
        self.tag = tag
        self.saw_inventory = False
        self.dairy_on_file = False
        self.real_fresh = False
        self.in_calf = False
        self.heifer_on_file = False
        self.inventory_freshes: set[dt.date] = set()
        self.last_service: dt.date | None = None
        self.last_check: dt.date | None = None

    def calved(self) -> bool:
        return self.real_fresh or bool(self.inventory_freshes)

    def served_not_checked(self) -> bool:
        if not self.heifer_on_file or self.last_service is None:
            return False
        return self.last_check is None or self.last_check <= self.last_service

    def success(self) -> bool:
        # Each heifer is one success at most, whichever of these holds.
        return self.calved() or self.in_calf or self.served_not_checked()


def _in_window(born: dt.date, start: dt.date, end: dt.date) -> bool:
    return start <= born <= end


def _percent(success: int, born: int) -> float | None:
    from services.events_common import health_tile_percent

    return health_tile_percent(success, born)


def _format_day(day: dt.date) -> str:
    return day.strftime("%d %b %Y")


def _title(ok: int, born: int, start: dt.date, end: dt.date, span: str, today: dt.date) -> str:
    when = (
        f"{_format_day(start)} to {_format_day(end)} "
        f"({span} before {_format_day(today)})"
    )
    rule = (
        "A dairy heifer calf is lactation 0 at birth, female, and dairy. "
        "She counts when she has calved into the herd, including an abort that "
        "started her first lactation, when she is in calf now, or when she is "
        "still here unscanned since her last service. A calf who left before "
        "calving stays in the group and is not a success."
    )
    if born <= 0:
        return f"No dairy heifer calves born {when}. {rule}"
    return (
        f"{ok} of {born} dairy heifer calves born {when} have calved, are in calf, "
        f"or are served and not yet scanned. {rule}"
    )


def calved_in_tile(db: Session, today: dt.date | None = None) -> dict[str, Any]:
    """Herd-wide percents for the Youngstock calved-in tile."""
    from services.dnb_heifers import is_dairy_heifer

    today = today or dt.date.today()
    windows = calved_in_windows(today)
    wide_from = windows["wide_from"]
    wide_to = windows["wide_to"]
    farms = list(HERD_FARM_OPTIONS)

    calves: dict[str, _Calf] = {}
    by_farm: dict[tuple[str, str], list[str]] = {}

    event_rows = db.execute(
        select(
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.bdat,
            CowEvent.lact,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.fdat,
        )
        .where(CowEvent.event.in_(("FRESH", "ABORT", "BRED", "PREG", "OPEN")))
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= wide_from)
        .where(CowEvent.farm.in_(farms))
    ).all()
    inventory_rows = db.execute(
        select(
            HerdInventory.farm,
            HerdInventory.cow_id,
            HerdInventory.etag,
            HerdInventory.bdat,
            HerdInventory.lact,
            HerdInventory.sbrd,
            HerdInventory.rc,
            HerdInventory.gender,
            HerdInventory.fdat,
        ).where(HerdInventory.farm.in_(farms))
    ).all()
    tagged_event_rows = db.execute(
        select(CowEvent.farm, CowEvent.cow_id, CowEvent.etag, CowEvent.bdat)
        .distinct()
        .where(CowEvent.etag.isnot(None))
        .where(CowEvent.bdat.isnot(None))
        .where(CowEvent.bdat >= wide_from)
        .where(CowEvent.bdat <= wide_to)
        .where(CowEvent.farm.in_(farms))
    ).all()
    birth_rows = db.execute(
        select(
            HerdBirth.farm,
            HerdBirth.cow_id,
            HerdBirth.etag,
            HerdBirth.bdat,
            HerdBirth.cbrd,
            HerdBirth.gndr,
        )
        .where(HerdBirth.bdat.isnot(None))
        .where(HerdBirth.bdat >= wide_from)
        .where(HerdBirth.bdat <= wide_to)
        .where(HerdBirth.farm.in_(farms))
    ).all()

    # Farm, cow ID, and birth date -> every ear tag seen with them.
    tags_by_identity: dict[tuple[str, str, dt.date], set[str]] = {}
    for farm, cow_id, etag, bdat in [
        *tagged_event_rows,
        *((row[0], row[1], row[2], row[3]) for row in inventory_rows),
        *((row[0], row[1], row[2], row[3]) for row in birth_rows),
    ]:
        cid = _cow_key(cow_id)
        tag = _tag_key(etag)
        born = _as_date(bdat)
        if cid and tag and born is not None:
            tags_by_identity.setdefault((str(farm), cid, born), set()).add(tag)

    def _row_tag(farm: str, cid: str, etag: Any, born: dt.date | None) -> str:
        tag = _tag_key(etag)
        if tag or not cid or born is None:
            return tag
        found = tags_by_identity.get((farm, cid, born), set())
        return next(iter(found)) if len(found) == 1 else ""

    def _find(farm: str, cow_id: Any, etag: Any, bdat: Any) -> _Calf | None:
        cid = _cow_key(cow_id)
        born = _as_date(bdat)
        tag = _row_tag(farm, cid, etag, born)
        if tag:
            found = calves.get(f"e:{tag}")
            if found is not None:
                return found
        if not cid:
            return None
        matches = [calves[key] for key in by_farm.get((farm, cid), [])]
        if tag:
            matches = [calf for calf in matches if not calf.tag]
        if born is not None:
            matches = [calf for calf in matches if calf.born == born]
        return matches[0] if len(matches) == 1 else None

    for farm, cow_id, etag, bdat, cbrd, gndr in birth_rows:
        born = _as_date(bdat)
        if born is None or category_from_birth(cbrd, gndr) != CATEGORY_DAIRY:
            continue
        cid = _cow_key(cow_id)
        tag = _row_tag(str(farm), cid, etag, born)
        if tag:
            key = f"e:{tag}"
        elif cid:
            key = f"c:{farm}:{cid}:{born.isoformat()}"
        else:
            continue
        calf = calves.get(key)
        if calf is None:
            calf = _Calf(born, tag)
            calves[key] = calf
        elif born < calf.born:
            calf.born = born
        if cid:
            keys = by_farm.setdefault((str(farm), cid), [])
            if key not in keys:
                keys.append(key)

    for farm, cow_id, etag, bdat, lact, event, event_date, fdat in event_rows:
        calf = _find(str(farm), cow_id, etag, bdat)
        if calf is None:
            continue
        day = _as_date(event_date)
        fresh = _as_date(fdat)
        if day is None:
            continue
        name = (event or "").strip().upper()
        if name == "FRESH" or (name == "ABORT" and _starts_lactation_one(lact, fresh, day)):
            calf.real_fresh = True
        elif name == "BRED" and _whole(lact) in (0, None):
            if calf.last_service is None or day > calf.last_service:
                calf.last_service = day
        elif name in ("PREG", "OPEN") and _whole(lact) in (0, None):
            if calf.last_check is None or day > calf.last_check:
                calf.last_check = day

    for farm, cow_id, etag, bdat, lact, sbrd, rc, gender, fdat in inventory_rows:
        calf = _find(str(farm), cow_id, etag, bdat)
        if calf is None:
            continue
        calf.saw_inventory = True
        if not is_dairy_heifer(0, sbrd, rc, gender):
            continue
        calf.dairy_on_file = True
        code = _whole(rc)
        if code in _PREGNANT_RC:
            calf.in_calf = True
        fresh = _as_date(fdat)
        lact_n = _whole(lact)
        if fresh is not None and lact_n is not None and lact_n >= 1:
            calf.inventory_freshes.add(fresh)
        if lact_n == 0:
            calf.heifer_on_file = True

    recent_born = recent_ok = 0
    wide_born = wide_ok = 0
    for calf in calves.values():
        if calf.saw_inventory and not calf.dairy_on_file:
            continue
        if not _in_window(calf.born, wide_from, wide_to):
            continue
        hit = calf.success()
        wide_born += 1
        if hit:
            wide_ok += 1
        if _in_window(calf.born, windows["recent_from"], windows["recent_to"]):
            recent_born += 1
            if hit:
                recent_ok += 1

    return {
        "calved_in": _percent(recent_ok, recent_born),
        "calved_in_24_36": _percent(wide_ok, wide_born),
        "calved_in_born": recent_born,
        "calved_in_ok": recent_ok,
        "calved_in_24_36_born": wide_born,
        "calved_in_24_36_ok": wide_ok,
        "calved_in_from": windows["recent_from"].isoformat(),
        "calved_in_to": windows["recent_to"].isoformat(),
        "calved_in_24_36_from": wide_from.isoformat(),
        "calved_in_24_36_to": wide_to.isoformat(),
        "calved_in_title": _title(
            recent_ok,
            recent_born,
            windows["recent_from"],
            windows["recent_to"],
            "24 to 27 months",
            today,
        ),
        "calved_in_24_36_title": _title(
            wide_ok,
            wide_born,
            wide_from,
            wide_to,
            "24 to 36 months",
            today,
        ),
    }
