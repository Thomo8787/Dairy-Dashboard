"""Keep Stock Accruals on the farm an animal was on, and count BNAME changes.

ALH and BNK share one DairyComp file. A later BNAME change can rewrite an
earlier event onto the new farm. Stock Accruals puts that event back on the
farm she was on, and counts the change once as Transfer Off and Transfer On.

The ordinary BNK freshening, ALH heifer rows followed by a FRESH already
written as BNK, is not a transfer. A change is recorded only when the saved
farm from the previous import differs from the new inventory farm.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from services.database import (
    STOCK_GROUP_BEEF,
    STOCK_GROUP_COWS,
    STOCK_GROUP_DAIRY_BULL,
    STOCK_GROUP_YOUNGSTOCK,
    STOCK_GROUP_YOUNGSTOCK_0_12,
    STOCK_GROUP_YOUNGSTOCK_12_PLUS,
    AppSetting,
    CowEvent,
    HerdInventory,
    StockBnameFarm,
    StockBnameTransfer,
)
from services.herd_import_utils import BEEF_CBREED_MIN
from services.stock_transfer_moves import etag_key

logger = logging.getLogger(__name__)
_SHARED_FARMS = frozenset({"ALH", "BNK"})

# Known history from the 21 December events file and the 29 December MOVE.
# The 1 January file rewrote each FRESH onto BNK. This correction is not a rule.
DECEMBER_CORRECTION_SETTING = "stock_accruals.december_2026_bname_correction"
DECEMBER_CORRECTION_TAGS = (
    "UK161195430878",
    "UK161195630782",
    "UK161195131092",
    "UK161195630929",
    "UK161195430899",
    "UK161195130735",
    "UK161195430948",
)
_CORRECTION_MOVE_DAY = dt.date(2026, 12, 29)
_CORRECTION_MOVE_REMARK = "F001T090"


def resolved_event_farm():
    """Farm Stock Accruals uses for an event, after any later BNAME change."""
    latest_to = (
        select(StockBnameTransfer.to_farm)
        .where(StockBnameTransfer.etag == CowEvent.etag)
        .where(StockBnameTransfer.transfer_date <= CowEvent.event_date)
        .order_by(StockBnameTransfer.transfer_date.desc(), StockBnameTransfer.id.desc())
        .limit(1)
        .correlate(CowEvent)
        .scalar_subquery()
    )
    first_from = (
        select(StockBnameTransfer.from_farm)
        .where(StockBnameTransfer.etag == CowEvent.etag)
        .order_by(StockBnameTransfer.transfer_date.asc(), StockBnameTransfer.id.asc())
        .limit(1)
        .correlate(CowEvent)
        .scalar_subquery()
    )
    return func.coalesce(latest_to, first_from, CowEvent.farm)


def accrual_farm_clause(farm: str):
    return resolved_event_farm() == farm


def _stock_group_for(row: HerdInventory, on_day: dt.date) -> str:
    gender = (row.gender or "").strip().upper()
    category = (row.category or "").strip()
    if category == "Youngstock" and gender == "M":
        return STOCK_GROUP_DAIRY_BULL
    if category == "Beef" or (row.cbrd is not None and int(row.cbrd) >= BEEF_CBREED_MIN):
        return STOCK_GROUP_BEEF
    lact = row.lact or 0
    if lact and float(lact) > 0:
        return STOCK_GROUP_COWS
    if row.bdat is not None:
        months = (on_day.year - row.bdat.year) * 12 + (on_day.month - row.bdat.month)
        if on_day.day < row.bdat.day:
            months -= 1
        return STOCK_GROUP_YOUNGSTOCK_12_PLUS if months >= 12 else STOCK_GROUP_YOUNGSTOCK_0_12
    return STOCK_GROUP_YOUNGSTOCK_12_PLUS


def _move_onto_farm(db: Session, etag: str, to_farm: str, after: dt.date | None) -> dt.date | None:
    query = (
        select(func.min(CowEvent.event_date))
        .where(CowEvent.etag == etag)
        .where(CowEvent.event == "MOVE")
        .where(CowEvent.farm == to_farm)
        .where(CowEvent.event_date.isnot(None))
    )
    if after is not None:
        query = query.where(CowEvent.event_date >= after)
    return db.scalar(query)


def december_correction_done(db: Session) -> bool:
    row = db.scalar(select(AppSetting).where(AppSetting.key == DECEMBER_CORRECTION_SETTING))
    return row is not None and (row.value or "").strip() == "done"


def _mark_correction_done(db: Session) -> None:
    row = db.scalar(select(AppSetting).where(AppSetting.key == DECEMBER_CORRECTION_SETTING))
    if row is None:
        db.add(AppSetting(key=DECEMBER_CORRECTION_SETTING, value="done"))
    else:
        row.value = "done"


def _records_fit_december_correction(db: Session, tag: str, inventory: HerdInventory | None) -> str | None:
    """Return why this animal cannot take the known correction, or None if it can."""
    if inventory is None:
        return "missing"
    if inventory.farm != "BNK":
        return f"inventory farm is {inventory.farm}"
    fresh = db.scalar(
        select(CowEvent.id)
        .where(CowEvent.etag == tag)
        .where(CowEvent.event == "FRESH")
        .where(CowEvent.farm == "BNK")
        .where(CowEvent.event_date >= dt.date(2026, 12, 1))
        .where(CowEvent.event_date <= dt.date(2026, 12, 28))
        .limit(1)
    )
    if fresh is None:
        return "no December FRESH on BNK"
    move = db.scalar(
        select(CowEvent.id)
        .where(CowEvent.etag == tag)
        .where(CowEvent.event == "MOVE")
        .where(CowEvent.farm == "BNK")
        .where(CowEvent.event_date == _CORRECTION_MOVE_DAY)
        .where(CowEvent.remark == _CORRECTION_MOVE_REMARK)
        .limit(1)
    )
    if move is None:
        return "no 29 December MOVE F001T090 on BNK"
    earlier_alh = db.scalar(
        select(CowEvent.id)
        .where(CowEvent.etag == tag)
        .where(CowEvent.farm == "ALH")
        .where(CowEvent.event_date < dt.date(2026, 12, 1))
        .limit(1)
    )
    if earlier_alh is None:
        return "no earlier ALH event"
    return None


def apply_december_bname_correction(db: Session) -> dict[str, Any]:
    """Save the 7 December animals as ALH until 29 December 2026 and BNK from then.

    Runs once. A later import does not add the same transfer again. An animal
    who is missing, or whose records no longer fit, is left alone and logged.
    """
    if december_correction_done(db):
        return {"applied": 0, "skipped": 0, "already_done": True}

    inventory_rows = db.scalars(
        select(HerdInventory).where(HerdInventory.farm.in_(tuple(_SHARED_FARMS)))
    ).all()
    if not inventory_rows:
        logger.info("December BNAME correction waits for ALH and BNK inventory")
        return {"applied": 0, "skipped": 0, "already_done": False, "waiting": True}

    by_tag = {etag_key(row.etag): row for row in inventory_rows if etag_key(row.etag)}
    applied = 0
    skipped = 0
    for tag in DECEMBER_CORRECTION_TAGS:
        inventory = by_tag.get(tag)
        reason = _records_fit_december_correction(db, tag, inventory)
        if reason is not None:
            skipped += 1
            logger.info("December BNAME correction skipped %s: %s", tag, reason)
            continue
        exists = db.scalar(
            select(StockBnameTransfer.id).where(
                StockBnameTransfer.etag == tag,
                StockBnameTransfer.from_farm == "ALH",
                StockBnameTransfer.to_farm == "BNK",
                StockBnameTransfer.transfer_date == _CORRECTION_MOVE_DAY,
            )
        )
        if exists is not None:
            logger.info("December BNAME correction already recorded %s", tag)
            continue
        db.add(
            StockBnameTransfer(
                etag=tag,
                cow_id=inventory.cow_id if inventory is not None else None,
                from_farm="ALH",
                to_farm="BNK",
                transfer_date=_CORRECTION_MOVE_DAY,
                stock_group=_stock_group_for(inventory, _CORRECTION_MOVE_DAY),
                dated_by="known",
            )
        )
        applied += 1
        logger.info("December BNAME correction saved %s as ALH until 29 December 2026", tag)

    _mark_correction_done(db)
    db.flush()
    return {"applied": applied, "skipped": skipped, "already_done": False}


def record_bname_transfers(db: Session, *, import_day: dt.date | None = None) -> dict[str, Any]:
    """Save each animal's farm, and record a change since the previous import.

    The first run only saves the current farms. It does not invent a transfer
    from the ordinary pattern of ALH heifer rows followed by a BNK FRESH.
    """
    today = import_day or dt.date.today()
    correction = apply_december_bname_correction(db)
    inventory = db.scalars(
        select(HerdInventory).where(HerdInventory.farm.in_(tuple(_SHARED_FARMS)))
    ).all()
    current: dict[str, HerdInventory] = {}
    for row in inventory:
        key = etag_key(row.etag)
        if key:
            current[key] = row

    saved = {
        etag_key(row.etag): row
        for row in db.scalars(select(StockBnameFarm)).all()
        if etag_key(row.etag)
    }
    recorded = 0
    if saved:
        for key, row in current.items():
            previous = saved.get(key)
            if previous is None or previous.farm == row.farm:
                continue
            if previous.farm not in _SHARED_FARMS or row.farm not in _SHARED_FARMS:
                continue
            move_day = _move_onto_farm(db, row.etag or key, row.farm, previous.seen_on)
            transfer_day = move_day or today
            dated_by = "move" if move_day is not None else "import"
            latest = db.scalar(
                select(StockBnameTransfer)
                .where(StockBnameTransfer.etag.in_({row.etag or key, key}))
                .order_by(StockBnameTransfer.transfer_date.desc(), StockBnameTransfer.id.desc())
                .limit(1)
            )
            if (
                latest is not None
                and latest.from_farm == previous.farm
                and latest.to_farm == row.farm
            ):
                continue
            exists = db.scalar(
                select(StockBnameTransfer.id).where(
                    StockBnameTransfer.etag.in_({row.etag or key, key}),
                    StockBnameTransfer.from_farm == previous.farm,
                    StockBnameTransfer.to_farm == row.farm,
                    StockBnameTransfer.transfer_date == transfer_day,
                )
            )
            if exists is not None:
                continue
            db.add(
                StockBnameTransfer(
                    etag=row.etag or key,
                    cow_id=row.cow_id,
                    from_farm=previous.farm,
                    to_farm=row.farm,
                    transfer_date=transfer_day,
                    stock_group=_stock_group_for(row, transfer_day),
                    dated_by=dated_by,
                )
            )
            recorded += 1

    db.query(StockBnameFarm).delete()
    for key, row in current.items():
        db.add(
            StockBnameFarm(
                etag=row.etag or key,
                farm=row.farm,
                stock_group=_stock_group_for(row, today),
                seen_on=today,
            )
        )
    db.flush()
    return {
        "saved": len(current),
        "recorded": recorded,
        "first_import": not saved,
        "december_correction": correction,
    }


def transfers_for_farm(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    month_from: dt.date,
    month_to: dt.date,
    direction: str,
) -> list[StockBnameTransfer]:
    farm_column = (
        StockBnameTransfer.from_farm if direction == "off" else StockBnameTransfer.to_farm
    )
    rows = db.scalars(
        select(StockBnameTransfer)
        .where(farm_column == farm)
        .where(StockBnameTransfer.transfer_date >= month_from)
        .where(StockBnameTransfer.transfer_date <= month_to)
    ).all()
    if stock_group in {STOCK_GROUP_YOUNGSTOCK_0_12, STOCK_GROUP_YOUNGSTOCK_12_PLUS}:
        return [row for row in rows if row.stock_group == stock_group]
    if stock_group == STOCK_GROUP_YOUNGSTOCK:
        return [
            row
            for row in rows
            if row.stock_group
            in {STOCK_GROUP_YOUNGSTOCK_0_12, STOCK_GROUP_YOUNGSTOCK_12_PLUS, STOCK_GROUP_YOUNGSTOCK}
        ]
    return [row for row in rows if row.stock_group == stock_group]
