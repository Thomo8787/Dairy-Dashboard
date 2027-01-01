"""Derive purchased animals from cow events (EDAT != BDAT)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, delete, func, select
from sqlalchemy.orm import Session

from services.database import (
    STOCK_GROUP_BEEF,
    STOCK_GROUP_COWS,
    STOCK_GROUP_DAIRY_BULL,
    STOCK_GROUP_YOUNGSTOCK,
    CowEvent,
    StockAccrualEventAdjustment,
    StockPurchaseAnimal,
)
from services.herd_import_utils import BEEF_CBREED_MIN, CATEGORY_DAIRY, category_from_birth
from services.stock_rebuild_lock import wait_for_stock_rebuild
from services.stock_transfer_moves import derive_transfer_adjustments


def classify_purchase_stock_group(
    lact: int | None,
    cbrd: int | None,
    gndr: str | None,
    *,
    edat=None,
    fdat=None,
    min_lact: int | None = None,
    max_lact: int | None = None,
    fresh_on_or_after_entry: bool = False,
) -> str:
    """Classify a purchased animal.

    A dairy female who is a cow now, with no fresh on or after entry, is a cow
    purchase even when lactation was 0 on arrival. A heifer who calves on or
    after entry stays youngstock, and her first calving is a Fresh Heifer.
    """
    arrival_lact = min_lact if min_lact is not None else lact
    current_lact = max_lact if max_lact is not None else lact
    gender = (gndr or "").strip().upper()
    try:
        breed_code = int(cbrd) if cbrd is not None else None
    except (TypeError, ValueError):
        breed_code = None
    if (
        (arrival_lact is None or arrival_lact == 0)
        and gender == "M"
        and breed_code is not None
        and breed_code < BEEF_CBREED_MIN
    ):
        return STOCK_GROUP_DAIRY_BULL

    if category_from_birth(cbrd, gndr) != CATEGORY_DAIRY:
        if (
            gender == "M"
            and breed_code is not None
            and breed_code < BEEF_CBREED_MIN
            and arrival_lact is not None
            and arrival_lact > 0
        ):
            return STOCK_GROUP_COWS
        return STOCK_GROUP_BEEF

    arrived_as_cow = edat is not None and fdat is not None and fdat < edat
    freshened_on_or_after_entry = (not arrived_as_cow) and (
        fresh_on_or_after_entry
        or (edat is not None and fdat is not None and fdat >= edat)
    )
    if (
        current_lact is not None
        and current_lact > 0
        and not freshened_on_or_after_entry
    ):
        return STOCK_GROUP_COWS

    if arrival_lact == 0:
        return STOCK_GROUP_YOUNGSTOCK

    # First freshening on this farm on/after arrival => purchased heifer.
    if lact == 1 and edat is not None and fdat is not None and fdat >= edat:
        return STOCK_GROUP_YOUNGSTOCK

    if lact is not None and lact > 0:
        return STOCK_GROUP_COWS
    return STOCK_GROUP_YOUNGSTOCK


def _purchase_event_filter():
    return and_(
        CowEvent.etag.isnot(None),
        CowEvent.edat.isnot(None),
        CowEvent.bdat.isnot(None),
        CowEvent.edat != CowEvent.bdat,
    )


def _fetch_purchase_source_rows(db: Session) -> list[CowEvent]:
    purchase_filter = _purchase_event_filter()

    first_event = (
        select(
            CowEvent.farm,
            CowEvent.etag,
            func.min(CowEvent.event_date).label("first_event_date"),
        )
        .where(purchase_filter)
        .group_by(CowEvent.farm, CowEvent.etag)
        .subquery("first_event")
    )

    first_row = (
        select(func.min(CowEvent.id).label("event_id"))
        .join(
            first_event,
            and_(
                CowEvent.farm == first_event.c.farm,
                CowEvent.etag == first_event.c.etag,
                CowEvent.event_date == first_event.c.first_event_date,
            ),
        )
        .where(purchase_filter)
        .group_by(CowEvent.farm, CowEvent.etag)
        .subquery("first_row")
    )

    return list(
        db.scalars(select(CowEvent).where(CowEvent.id.in_(select(first_row.c.event_id)))).all()
    )


def _fetch_min_lact_by_purchase(db: Session) -> dict[tuple[str, str], int | None]:
    rows = db.execute(
        select(
            CowEvent.farm,
            CowEvent.etag,
            func.min(CowEvent.lact),
        )
        .where(_purchase_event_filter())
        .group_by(CowEvent.farm, CowEvent.etag)
    ).all()
    return {
        (str(farm), str(etag)): int(min_lact) if min_lact is not None else None
        for farm, etag, min_lact in rows
    }


def _fetch_purchase_status(
    db: Session,
) -> dict[tuple[str, str], dict[str, int | bool | None]]:
    """Current lactation, fresh date, and whether she freshened on or after entry."""
    rows = db.execute(
        select(
            CowEvent.farm,
            CowEvent.etag,
            CowEvent.edat,
            CowEvent.fdat,
            CowEvent.lact,
            CowEvent.event,
            CowEvent.event_date,
        ).where(_purchase_event_filter())
    ).all()
    status: dict[tuple[str, str], dict[str, int | bool | None]] = {}
    for farm, etag, edat, fdat, lact, event, event_date in rows:
        key = (str(farm), str(etag))
        current = status.setdefault(
            key,
            {"max_lact": None, "fdat": None, "fresh_on_or_after_entry": False},
        )
        if lact is not None:
            previous = current["max_lact"]
            current["max_lact"] = int(lact) if previous is None else max(int(previous), int(lact))
        if fdat is not None and (current["fdat"] is None or fdat < current["fdat"]):
            current["fdat"] = fdat
        if edat is not None and fdat is not None and fdat >= edat and (
            current["fdat"] is None or current["fdat"] >= edat
        ):
            current["fresh_on_or_after_entry"] = True
        if (
            str(event or "").upper() == "FRESH"
            and event_date is not None
            and edat is not None
            and event_date >= edat
        ):
            current["fresh_on_or_after_entry"] = True
    return status


def rebuild_stock_purchases(db: Session) -> dict[str, Any]:
    """Replace derived purchase animals from current cow_events."""
    wait_for_stock_rebuild(db)
    import_time = datetime.now(timezone.utc)
    source_rows = _fetch_purchase_source_rows(db)
    min_lact_by_animal = _fetch_min_lact_by_purchase(db)
    status_by_animal = _fetch_purchase_status(db)

    mappings: list[dict[str, Any]] = []
    by_farm: dict[str, int] = {}
    by_stock_group: dict[str, int] = {}

    for row in source_rows:
        farm = str(row.farm)
        etag = str(row.etag)
        status = status_by_animal.get((farm, etag), {})
        stock_group = classify_purchase_stock_group(
            row.lact,
            row.cbrd,
            row.gndr,
            edat=row.edat,
            fdat=status.get("fdat") or row.fdat,
            min_lact=min_lact_by_animal.get((farm, etag)),
            max_lact=status.get("max_lact"),
            fresh_on_or_after_entry=bool(status.get("fresh_on_or_after_entry")),
        )
        mappings.append(
            {
                "farm": farm,
                "etag": etag,
                "edat": row.edat,
                "bdat": row.bdat,
                "lact": row.lact,
                "cbrd": row.cbrd,
                "gndr": row.gndr,
                "stock_group": stock_group,
                "source_farm": None,
                "import_timestamp": import_time,
            }
        )
        by_farm[farm] = by_farm.get(farm, 0) + 1

    adjustments, transfer_summary = derive_transfer_adjustments(db, mappings, import_time)
    for mapping in mappings:
        group = mapping["stock_group"]
        by_stock_group[group] = by_stock_group.get(group, 0) + 1

    db.execute(delete(StockPurchaseAnimal))
    if mappings:
        db.bulk_insert_mappings(StockPurchaseAnimal, mappings)
    db.execute(delete(StockAccrualEventAdjustment))
    if adjustments:
        db.bulk_insert_mappings(StockAccrualEventAdjustment, adjustments)

    return {
        "rows_imported": len(mappings),
        "farm_counts": by_farm,
        "stock_group_counts": by_stock_group,
        "transfers": transfer_summary,
        "imported_at": import_time.isoformat(timespec="seconds"),
    }


def ensure_stock_purchases(db: Session) -> dict[str, Any] | None:
    """Rebuild purchases when the table is empty but candidate events exist."""
    existing = db.scalar(select(func.count()).select_from(StockPurchaseAnimal)) or 0
    if existing:
        return None
    candidate = db.scalar(select(CowEvent.id).where(_purchase_event_filter()).limit(1))
    if candidate is None:
        return None
    return rebuild_stock_purchases(db)
