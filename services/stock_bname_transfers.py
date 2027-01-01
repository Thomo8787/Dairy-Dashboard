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
    CowEvent,
    HerdInventory,
    StockBnameFarm,
    StockBnameTransfer,
)
from services.herd_import_utils import BEEF_CBREED_MIN
from services.stock_transfer_moves import etag_key

_SHARED_FARMS = frozenset({"ALH", "BNK"})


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


def record_bname_transfers(db: Session, *, import_day: dt.date | None = None) -> dict[str, Any]:
    """Save each animal's farm, and record a change since the previous import.

    The first run only saves the current farms. It does not invent a transfer
    from the ordinary pattern of ALH heifer rows followed by a BNK FRESH.
    """
    today = import_day or dt.date.today()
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
            exists = db.scalar(
                select(StockBnameTransfer.id).where(
                    StockBnameTransfer.etag == (row.etag or key),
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
    return {"saved": len(current), "recorded": recorded, "first_import": not saved}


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
