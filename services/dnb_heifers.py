"""Heifers assigned do not breed (DairyComp DNB event) on Youngstock Health.

The tile counts DNB events, not the herd file. A heifer is counted when
she was over 15 months old on the day of the DNB event. 15 months is
15 x 30.4375 days (the repo's average month), so she must be at least 457
days old. Heifers just under that age are often marked do not breed
because they will be flushed, and those are left out.

A heifer is lactation 0, not male, and not a beef breed: the event CBRD is
blank or under 105. The farms are the ones Youngstock covers: ALH (a
heifer recorded as BNK is counted with ALH), COF, SFR, and PRK. One heifer
with more than one DNB event in a window is counted once in that window.

The main figure is the last 30 days. The figure underneath is the 90 days
before that, divided by 3, the same comparison as the other Youngstock
count tiles. The count is done in SQL.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import Integer, case, cast, func, literal, select
from sqlalchemy.orm import Session

from services.database import CowEvent
from services.herd_import_utils import BEEF_CBREED_MIN
from services.inventory_valuation import inventory_sbrd_is_beef

DNB_EVENT = "DNB"
# 15 months of 30.4375 days is 456.56 days. Over that is 457 days or more.
DNB_MIN_AGE_DAYS = 457
DNB_RECENT_TITLE = (
    "Heifers assigned DNB (do not breed) in the last 30 days who were over "
    "15 months old (457 days or more) on the day of the DNB event: "
    "lactation 0, not male, not a beef breed, on the farms Youngstock covers."
)
DNB_PRIOR_TITLE = (
    "The same DNB event count for the 90 days before the last 30 ÷ 3 "
    "(average per 30 days)"
)
_YOUNGSTOCK_FARMS = ("ALH", "BNK", "COF", "SFR", "PRK")
_MALE = ("M", "MALE")


def herd_summary_dnb_heifers_need_events(summary: Any) -> bool:
    """True when a saved Home snapshot has no DNB event count.

    Snapshots from before this rule counted DNB heifers in the herd file
    and had no 3-month comparison. Those are rebuilt once.
    """
    if not isinstance(summary, dict):
        return True
    young = summary.get("youngstock")
    if not isinstance(young, dict) or "dnb" not in young:
        return "dnb_heifers" not in summary
    if "dnb_avg_30d_120" not in young:
        return True
    return "DNB event" not in str(young.get("dnb_title") or "")


def _number(value: Any) -> int | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return int(number)


def is_dairy_heifer(lact: Any, sbrd: Any, rc: Any, gender: Any) -> bool:
    """Lactation 0, female, dairy sire. A bull is reproductive code 8."""
    if _number(lact) != 0:
        return False
    if _number(rc) == 8:
        return False
    text = str(gender or "").strip().lower()
    if text in {"m", "male"}:
        return False
    return not inventory_sbrd_is_beef(None if sbrd is None else str(sbrd))


def _age_days_at_event(db: Session):
    """Whole days from birth to the event, in the database's own date math."""
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        return CowEvent.event_date - CowEvent.bdat
    return cast(func.julianday(CowEvent.event_date) - func.julianday(CowEvent.bdat), Integer)


def dnb_event_counts(db: Session, today: dt.date | None = None) -> tuple[int, int]:
    """Heifers with a DNB event in the last 30 days, and in the 90 before.

    The windows match the other Health tiles: the last 30 days runs from
    ``today - 30`` through today, and the prior 90 from ``today - 120`` up
    to the day before that.
    """
    today = today or dt.date.today()
    start_30 = today - dt.timedelta(days=30)
    start_120 = today - dt.timedelta(days=120)
    farm = case((CowEvent.farm == "BNK", literal("ALH")), else_=CowEvent.farm)
    animal = func.coalesce(CowEvent.cow_id, literal("etag:") + CowEvent.etag)
    heifer = farm + literal("|") + animal
    recent = func.count(func.distinct(case((CowEvent.event_date >= start_30, heifer))))
    prior = func.count(func.distinct(case((CowEvent.event_date < start_30, heifer))))
    row = db.execute(
        select(recent, prior)
        .where(CowEvent.event == DNB_EVENT)
        .where(CowEvent.farm.in_(_YOUNGSTOCK_FARMS))
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= start_120)
        .where(CowEvent.event_date <= today)
        .where(CowEvent.bdat.isnot(None))
        .where(_age_days_at_event(db) >= DNB_MIN_AGE_DAYS)
        .where(CowEvent.lact == 0)
        .where(func.upper(func.trim(func.coalesce(CowEvent.gndr, ""))).notin_(_MALE))
        .where((CowEvent.cbrd.is_(None)) | (CowEvent.cbrd < BEEF_CBREED_MIN))
        .where((CowEvent.cow_id.isnot(None)) | (CowEvent.etag.isnot(None)))
    ).one()
    return int(row[0] or 0), int(row[1] or 0)
