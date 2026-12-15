"""Ave Days on Farm for each Beef farm line on Youngstock Health.

The main figure is the average age in days at sale of beef calves sold in
the last 30 days. The figure underneath is the same average for calves
sold 31 to 120 days ago. Age is the SOLD event date minus the birth date.

A beef calf follows the Beef group on the Health tiles: lactation 0, an
age on the sale date, and beef. The herd file row for that animal on that
farm wins when it can say beef or dairy. Otherwise the event breed and sex
decide: breed under 105 and female is dairy, any other recorded breed is
beef, and a sale with no breed is left out. Beef recorded as BNK is on ALH.

The average is worked out in the database, one query for every farm and
both windows.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import and_, case, exists, func, literal, or_, select
from sqlalchemy.orm import Session

from services.database import CowEvent, HerdInventory
from services.herd_import_utils import BEEF_CBREED_MIN

METRIC = "ave_days_on_farm"
PRIOR = f"{METRIC}_prior"

_FARM_ALIAS = {"BNK": "ALH"}
_INVENTORY_DAIRY_SBRD = ("", "NAN", "NONE", "-", "H", "HF", "HO", "HOLSTEIN", "J")
_INVENTORY_GROUP_CATEGORIES = ("Beef", "Youngstock", "Dairy")


def herd_summary_missing_beef_days_on_farm(summary: Any) -> bool:
    """True when a saved Home snapshot has a beef row without Ave Days on Farm."""
    rows = summary.get("beef_calves") if isinstance(summary, dict) else None
    if not isinstance(rows, list):
        return False
    return any(isinstance(row, dict) and row.get("farm") and METRIC not in row for row in rows)


def _age_days(db: Session):
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        return CowEvent.event_date - CowEvent.bdat
    return func.julianday(CowEvent.event_date) - func.julianday(CowEvent.bdat)


def _inventory_row_for_event():
    """The herd file row for the sold animal, matched the way the tiles match it."""
    event_cow = func.coalesce(CowEvent.cow_id, "")
    event_tag = func.coalesce(CowEvent.etag, "")
    return and_(
        HerdInventory.farm == CowEvent.farm,
        case(
            (event_cow != "", HerdInventory.cow_id == CowEvent.cow_id),
            else_=and_(event_tag != "", HerdInventory.etag == CowEvent.etag),
        ),
    )


def _inventory_has_kind():
    """A calf row the herd file can call beef or dairy."""
    category = func.trim(func.coalesce(HerdInventory.category, ""))
    breed = func.trim(func.coalesce(HerdInventory.sbrd, ""))
    gender = func.trim(func.coalesce(HerdInventory.gender, ""))
    return and_(
        or_(HerdInventory.lact.is_(None), HerdInventory.lact <= 0),
        or_(
            breed != "",
            category.in_(_INVENTORY_GROUP_CATEGORIES),
            gender.in_(("Male", "Female")),
        ),
    )


def _inventory_is_beef():
    category = func.trim(func.coalesce(HerdInventory.category, ""))
    breed = func.upper(func.trim(func.coalesce(HerdInventory.sbrd, "")))
    gender = func.trim(func.coalesce(HerdInventory.gender, ""))
    return and_(
        _inventory_has_kind(),
        or_(
            category == "Beef",
            breed.notin_(_INVENTORY_DAIRY_SBRD),
            gender == "Male",
        ),
    )


def beef_calf_sale_clause():
    """SOLD rows for a beef calf, as the Beef group on the Health tiles defines it."""
    on_file = exists().where(_inventory_row_for_event()).where(_inventory_has_kind())
    beef_on_file = exists().where(_inventory_row_for_event()).where(_inventory_is_beef())
    event_beef = and_(
        CowEvent.cbrd.isnot(None),
        ~and_(
            CowEvent.cbrd < BEEF_CBREED_MIN,
            func.upper(func.trim(func.coalesce(CowEvent.gndr, ""))) == "F",
        ),
    )
    return and_(
        CowEvent.event == "SOLD",
        CowEvent.lact == 0,
        CowEvent.bdat.isnot(None),
        CowEvent.event_date.isnot(None),
        CowEvent.event_date >= CowEvent.bdat,
        case((on_file, beef_on_file), else_=event_beef),
    )


def _title(calves: int, when: str) -> str:
    rule = "Age is the sale date minus the birth date."
    if not calves:
        return f"No beef calves sold {when}. {rule}"
    noun = "calf" if calves == 1 else "calves"
    return f"Average age in days at sale of the {calves} beef {noun} sold {when}. {rule}"


def beef_days_on_farm(
    db: Session,
    farms: tuple[str, ...] | list[str],
    today: dt.date | None = None,
) -> dict[str, dict[str, Any]]:
    """Ave Days on Farm fields for each beef farm line."""
    today = today or dt.date.today()
    start_30 = today - dt.timedelta(days=30)
    start_120 = today - dt.timedelta(days=120)
    codes = list(farms)
    recorded = set(codes) | {raw for raw, tile in _FARM_ALIAS.items() if tile in codes}
    tile_farm = case(
        *((CowEvent.farm == raw, literal(tile)) for raw, tile in _FARM_ALIAS.items()),
        else_=CowEvent.farm,
    )
    recent = CowEvent.event_date >= start_30
    rows = db.execute(
        select(
            tile_farm.label("farm"),
            recent.label("recent"),
            func.avg(_age_days(db)),
            func.count(),
        )
        .where(beef_calf_sale_clause())
        .where(CowEvent.farm.in_(sorted(recorded)))
        .where(CowEvent.event_date >= start_120)
        .where(CowEvent.event_date <= today)
        .group_by(tile_farm, recent)
    ).all()
    found: dict[tuple[str, bool], tuple[int | None, int]] = {}
    for farm, is_recent, average, calves in rows:
        value = None if average is None else int(round(float(average)))
        found[(str(farm), bool(is_recent))] = (value, int(calves or 0))
    out: dict[str, dict[str, Any]] = {}
    for code in codes:
        recent_avg, recent_n = found.get((code, True), (None, 0))
        prior_avg, prior_n = found.get((code, False), (None, 0))
        out[code] = {
            METRIC: recent_avg,
            PRIOR: prior_avg,
            f"{METRIC}_sold": recent_n,
            f"{PRIOR}_sold": prior_n,
            f"{METRIC}_title": _title(recent_n, "in the last 30 days"),
            f"{PRIOR}_title": _title(prior_n, "31 to 120 days ago"),
        }
    return out


def apply_beef_days_on_farm(
    db: Session,
    beef_rows: list[Any],
    today: dt.date | None = None,
) -> None:
    """Add Ave Days on Farm to each beef row of a Home summary."""
    rows = [row for row in beef_rows if isinstance(row, dict) and row.get("farm")]
    if not rows:
        return
    figures = beef_days_on_farm(db, [str(row["farm"]) for row in rows], today)
    for row in rows:
        row.update(figures[str(row["farm"])])
