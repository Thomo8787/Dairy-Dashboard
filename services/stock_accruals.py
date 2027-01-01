"""Monthly stock movement report for Stock Inventory accruals."""

from __future__ import annotations

import datetime as dt
import gc
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from sqlalchemy import and_, case, delete, extract, func, literal, or_, select, update
from sqlalchemy.orm import Session

from services.database import (
    STOCK_GROUP_BEEF,
    STOCK_GROUP_CATEGORY,
    STOCK_GROUP_COWS,
    STOCK_GROUP_DAIRY_BULL,
    STOCK_GROUP_OPTIONS,
    STOCK_GROUP_YOUNGSTOCK,
    STOCK_GROUP_YOUNGSTOCK_0_12,
    STOCK_GROUP_YOUNGSTOCK_12_PLUS,
    AppSetting,
    CowEvent,
    HerdBirth,
    HerdInventory,
    StockAccrualEventAdjustment,
    StockAccrualFreeze,
    StockAccrualFreezeCopy,
    StockAccrualPage,
    StockAccrualSnapshot,
    StockAccrualUpdate,
    StockDcompCount,
    StockOpeningBaseline,
    StockPurchaseAnimal,
    get_session,
)
from services.events_common import (
    SALES_BEEF_REMARKS,
    SALES_TABLE_REASON_ORDER,
    SALES_TB_REMARKS,
    _fiscal_year_calendar_bounds,
    _iter_month_starts,
    dairy_remark_clause,
    dairy_remark_farm_expr,
    death_report_event_clause,
    died_cert_clause,
    normalize_farms,
    ofs_sales_clause,
    sales_classified_event_clause,
)
from services.farms import HERD_FARM_OPTIONS
from services.herd_import_utils import BEEF_CBREED_MIN, CATEGORY_BEEF, CATEGORY_DAIRY
from services.stock_bname_transfers import (
    accrual_farm_clause,
    december_correction_done,
    record_bname_transfers,
    transfers_for_farm,
)
from services.stock_group import normalize_stock_group
from services.stock_purchase_derivation import (
    ensure_stock_purchases,
    rebuild_stock_purchases,
)
from services.stock_rebuild_lock import (
    claim_stock_update,
    stock_rebuild_in_progress,
    wait_for_stock_rebuild,
)
from services.stock_transfer_moves import (
    ADJUST_FRESH_BEFORE_ARRIVAL,
    ADJUST_FRESH_IGNORED,
    ADJUST_SALE_MOVED,
    etag_key,
)

# Transfer is a Stock Accruals column only. Cattle sales keeps its own reason list.
ACCRUAL_SALES_REASONS: tuple[str, ...] = tuple(SALES_TABLE_REASON_ORDER) + ("Transfer",)
_ZERO_SALES = {reason: 0 for reason in ACCRUAL_SALES_REASONS}
_BASELINE_FISCAL_YEARS = 3
ACCRUAL_LOGIC_VERSION = "month-end-freeze-v12"
DAIRY_DEST_OTHER = "Other"
OUTSIDE_PURCHASE = "OUTSIDE"
ACCRUAL_LOGIC_SETTING = "stock_accruals.logic_version"
# Dec-26 froze before PR 305 corrected which arrivals count. Each farm's December
# is frozen again once; the setting for that farm records that it was done.
REFREEZE_MONTH = dt.date(2026, 12, 1)
REFREEZE_SETTING = "stock_accruals.refreeze.2026-12"
logger = logging.getLogger(__name__)
_UPDATE_LOCK = threading.Lock()
# Long enough to wait for the overnight import's rebuild and then run.
_UPDATE_LIMIT = dt.timedelta(minutes=10)
# The rebuild process needs this long at most to start and take the rebuild lock.
_UPDATE_START_GRACE = dt.timedelta(minutes=1)
_UPDATE_STOPPED = "The rebuild stopped before it finished."
# Cull remarks that are a beef sale only when CBRD is a beef breed (105 and above).
# A blank remark is included. CAR16, BLADE, DRAYTON and WARREN stay Beef for every breed.
ACCRUAL_BEEF_BREED_REMARKS: tuple[str, ...] = (
    "WARREN ISO",
    "MALC",
    "WOODWARD",
    "MBRASS",
    "MOLD",
    "DRAYTON ORANGE",
    "WARREN.",
    "CT",
    "ELLWOOD",
    "BRASS",
    "CULL",
    "JAMES",
)


def _month_start(value: dt.date) -> dt.date:
    return value.replace(day=1)


def _following_month(value: dt.date) -> dt.date:
    """The month after this one. 1 Dec inventory belongs on the November row."""
    month = _month_start(value)
    if month.month == 12:
        return dt.date(month.year + 1, 1, 1)
    return dt.date(month.year, month.month + 1, 1)


def _month_key(value: dt.date) -> tuple[int, int]:
    return (value.year, value.month)


def _last_day_of_month(value: dt.date) -> dt.date:
    if value.month == 12:
        return dt.date(value.year, 12, 31)
    return dt.date(value.year, value.month + 1, 1) - dt.timedelta(days=1)


def _youngstock_groups() -> tuple[str, ...]:
    return (
        STOCK_GROUP_YOUNGSTOCK,
        STOCK_GROUP_YOUNGSTOCK_0_12,
        STOCK_GROUP_YOUNGSTOCK_12_PLUS,
    )


def _completed_months(born: dt.date, on: dt.date) -> int:
    """Whole months completed from born to on. The 12-month birthday counts as 12."""
    months = (on.year - born.year) * 12 + (on.month - born.month)
    if on.day < born.day:
        months -= 1
    return months


def _add_months(value: dt.date, months: int) -> dt.date:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    last_day = _last_day_of_month(dt.date(year, month, 1)).day
    return dt.date(year, month, min(value.day, last_day))


def _completed_months_expr(on_date, born):
    months = (extract("year", on_date) - extract("year", born)) * 12 + (
        extract("month", on_date) - extract("month", born)
    )
    return case(
        (extract("day", on_date) < extract("day", born), months - 1),
        else_=months,
    )


def _apply_youngstock_age_band(query, stock_group: str, on_date, born):
    """0–12 is under 12 months. 12+ starts on the 12-month birthday."""
    if stock_group == STOCK_GROUP_YOUNGSTOCK_0_12:
        return query.where(born.isnot(None)).where(_completed_months_expr(on_date, born) < 12)
    if stock_group == STOCK_GROUP_YOUNGSTOCK_12_PLUS:
        return query.where(
            or_(born.is_(None), _completed_months_expr(on_date, born) >= 12)
        )
    return query


def _youngstock_cow_event_filter():
    return (
        CowEvent.lact == 0,
        func.upper(func.coalesce(CowEvent.gndr, "")) == "F",
        CowEvent.cbrd.isnot(None),
        CowEvent.cbrd < BEEF_CBREED_MIN,
    )


def _dairy_bull_event_clause():
    """Male dairy breed at lactation 0. Lactation above 0 stays with the cows."""
    return and_(
        CowEvent.lact == 0,
        func.upper(func.coalesce(CowEvent.gndr, "")) == "M",
        CowEvent.cbrd.isnot(None),
        CowEvent.cbrd < BEEF_CBREED_MIN,
    )


def _sale_accrual_date():
    """Sold date, or the move date when the farm she joined has the earlier entry."""
    return func.coalesce(StockAccrualEventAdjustment.accrual_date, CowEvent.event_date)


def _join_sale_moves(query):
    return query.outerjoin_from(
        CowEvent,
        StockAccrualEventAdjustment,
        and_(
            StockAccrualEventAdjustment.cow_event_id == CowEvent.id,
            StockAccrualEventAdjustment.kind == ADJUST_SALE_MOVED,
        ),
    )


def _purchase_accrual_date():
    return func.coalesce(StockPurchaseAnimal.accrual_date, StockPurchaseAnimal.edat)


def _event_farms_by_etag(db: Session) -> dict[str, dict[str, dt.date | None]]:
    """Latest event date on each farm for every ear tag in the event files."""
    found: dict[str, dict[str, dt.date | None]] = {}
    rows = db.execute(
        select(CowEvent.farm, CowEvent.etag, func.max(CowEvent.event_date))
        .where(CowEvent.etag.isnot(None))
        .group_by(CowEvent.farm, CowEvent.etag)
    ).all()
    for farm, etag, last_day in rows:
        key = etag_key(etag)
        if not key:
            continue
        by_farm = found.setdefault(key, {})
        current = by_farm.get(str(farm))
        if current is None or (last_day is not None and last_day > current):
            by_farm[str(farm)] = last_day
    return found


def _purchase_source_heading(
    purchase_farm: str,
    arrived: dt.date | None,
    events_by_farm: dict[str, dt.date | None],
) -> str:
    """Farm that already has her ear tag, or OUTSIDE when no other farm does."""
    others = {
        farm: day for farm, day in events_by_farm.items() if farm != purchase_farm
    }
    if not others:
        return OUTSIDE_PURCHASE
    if len(others) == 1:
        return next(iter(others))

    def rank(item: tuple[str, dt.date | None]) -> tuple[bool, dt.date, str]:
        farm, day = item
        on_or_before = bool(day is not None and arrived is not None and day <= arrived)
        return (on_or_before, day or dt.date.min, farm)

    return max(others.items(), key=rank)[0]


def _purchase_in_age_band(stock_group: str, arrived: dt.date, born: dt.date | None) -> bool:
    """Same age cut as the purchase count for the youngstock bands."""
    if stock_group == STOCK_GROUP_YOUNGSTOCK_0_12:
        return born is not None and _completed_months(born, arrived) < 12
    if stock_group == STOCK_GROUP_YOUNGSTOCK_12_PLUS:
        return born is None or _completed_months(born, arrived) >= 12
    return True


def _fetch_purchase_sources_by_month(
    db: Session,
    *,
    farms: list[str],
    stock_group: str,
    month_from: dt.date,
    month_to: dt.date,
    events: dict[str, dict[str, dt.date | None]] | None = None,
) -> dict[tuple[int, int], dict[str, int]]:
    """Purchases by the other farm that has her ear tag, or OUTSIDE when none does.

    The stored source farm is ignored. An outside purchase is an ear tag with
    no events on any other farm's DairyComp event file. The rows are the same
    animals the Purchases count uses, including the youngstock age bands.
    """
    pivot: dict[tuple[int, int], dict[str, int]] = {}
    for record in _purchase_records(
        db,
        farms=farms,
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
        events=events,
    ):
        arrived = record["arrived"]
        bucket = pivot.setdefault((arrived.year, arrived.month), {})
        bucket[record["source"]] = bucket.get(record["source"], 0) + 1
    for farm in farms:
        for transfer in transfers_for_farm(
            db,
            farm=farm,
            stock_group=stock_group,
            month_from=month_from,
            month_to=month_to,
            direction="on",
        ):
            bucket = pivot.setdefault(
                (transfer.transfer_date.year, transfer.transfer_date.month), {}
            )
            bucket[transfer.from_farm] = bucket.get(transfer.from_farm, 0) + 1
    return pivot


def _purchase_records(
    db: Session,
    *,
    farms: list[str],
    stock_group: str,
    month_from: dt.date,
    month_to: dt.date,
    events: dict[str, dict[str, dt.date | None]] | None = None,
) -> list[dict[str, Any]]:
    purchase_group = stock_group
    if stock_group in (STOCK_GROUP_YOUNGSTOCK_0_12, STOCK_GROUP_YOUNGSTOCK_12_PLUS):
        purchase_group = STOCK_GROUP_YOUNGSTOCK
    joined = _purchase_accrual_date()
    purchases = db.execute(
        select(
            StockPurchaseAnimal.farm,
            StockPurchaseAnimal.etag,
            joined,
            StockPurchaseAnimal.bdat,
        )
        .where(StockPurchaseAnimal.farm.in_(farms))
        .where(StockPurchaseAnimal.stock_group == purchase_group)
        .where(joined >= month_from)
        .where(joined <= month_to)
    ).all()
    if events is None:
        events = _event_farms_by_etag(db)
    records: list[dict[str, Any]] = []
    for purchase_farm, etag, arrived, born in purchases:
        if arrived is None or not _purchase_in_age_band(stock_group, arrived, born):
            continue
        source = _purchase_source_heading(
            str(purchase_farm),
            arrived,
            events.get(etag_key(etag), {}),
        )
        records.append(
            {"farm": str(purchase_farm), "etag": etag, "arrived": arrived, "source": source}
        )
    return records


def _attach_purchase_sources(
    db: Session,
    *,
    farms: list[str],
    stock_group: str,
    rows: list[dict[str, Any]],
    month_from: dt.date,
    month_to: dt.date,
    events: dict[str, dict[str, dt.date | None]] | None = None,
) -> None:
    sources = _fetch_purchase_sources_by_month(
        db,
        farms=farms,
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
        events=events,
    )
    for row in rows:
        month = dt.date.fromisoformat(row["month_start"])
        row["purchase_sources"] = dict(sources.get((month.year, month.month), {}))


def _apply_cow_event_stock_group(query, stock_group: str, on_date=None):
    if stock_group == STOCK_GROUP_COWS:
        return query.where(CowEvent.lact.isnot(None)).where(CowEvent.lact > 0)
    if stock_group == STOCK_GROUP_DAIRY_BULL:
        return query.where(_dairy_bull_event_clause())
    if stock_group == STOCK_GROUP_BEEF:
        query = query.where(CowEvent.lact == 0).where(~_dairy_bull_event_clause())
        return query.where(
            or_(
                func.upper(func.coalesce(CowEvent.gndr, "")) != "F",
                CowEvent.cbrd.is_(None),
                CowEvent.cbrd >= BEEF_CBREED_MIN,
            )
        )
    for condition in _youngstock_cow_event_filter():
        query = query.where(condition)
    return _apply_youngstock_age_band(
        query, stock_group, CowEvent.event_date if on_date is None else on_date, CowEvent.bdat
    )


def _beef_breed_clause():
    """Breed code 105 and above. A blank breed is not a beef breed."""
    return and_(CowEvent.cbrd.isnot(None), CowEvent.cbrd >= BEEF_CBREED_MIN)


def _dairy_breed_clause():
    """Breed code below 105. A blank breed is not a dairy breed."""
    return and_(CowEvent.cbrd.isnot(None), CowEvent.cbrd < BEEF_CBREED_MIN)


def _sale_accrual_day(event_date: dt.date | None, adjustment_day: dt.date | None) -> dt.date | None:
    return adjustment_day or event_date


def _beef_transfer_sale_ids(db: Session) -> set[int]:
    """Leaving-farm sales for beef purchases that came from another dashboard farm.

    The purchase and the sale share one accrual date. Each purchase keeps one sale,
    so the Transfer count matches those purchases.
    """
    cached = db.info.get("beef_transfer_sale_ids")
    if cached is not None:
        return cached

    purchases = db.execute(
        select(
            StockPurchaseAnimal.source_farm,
            StockPurchaseAnimal.etag,
            func.coalesce(StockPurchaseAnimal.accrual_date, StockPurchaseAnimal.edat),
        )
        .where(StockPurchaseAnimal.stock_group == STOCK_GROUP_BEEF)
        .where(StockPurchaseAnimal.source_farm.isnot(None))
    ).all()
    if not purchases:
        db.info["beef_transfer_sale_ids"] = set()
        return set()

    source_farms = {str(farm) for farm, _etag, _day in purchases if farm}
    sales = db.execute(
        select(CowEvent.id, CowEvent.farm, CowEvent.etag, CowEvent.event_date)
        .where(CowEvent.event == "SOLD")
        .where(CowEvent.farm.in_(source_farms))
        .where(CowEvent.event_date.isnot(None))
    ).all()
    adjustments = {
        event_id: accrual_day
        for event_id, accrual_day in db.execute(
            select(
                StockAccrualEventAdjustment.cow_event_id,
                StockAccrualEventAdjustment.accrual_date,
            ).where(StockAccrualEventAdjustment.kind == ADJUST_SALE_MOVED)
        ).all()
    }
    by_animal: dict[tuple[str, str], list[tuple[int, dt.date | None]]] = {}
    for event_id, farm, etag, event_date in sales:
        key = (str(farm), etag_key(etag))
        if not key[1]:
            continue
        by_animal.setdefault(key, []).append(
            (int(event_id), _sale_accrual_day(event_date, adjustments.get(event_id)))
        )

    chosen: set[int] = set()
    used: set[int] = set()
    for source_farm, etag, arrived in purchases:
        if source_farm is None or arrived is None:
            continue
        candidates = [
            (event_id, day)
            for event_id, day in by_animal.get((str(source_farm), etag_key(etag)), [])
            if event_id not in used and day == arrived
        ]
        if not candidates:
            continue
        event_id = candidates[0][0]
        used.add(event_id)
        chosen.add(event_id)
    db.info["beef_transfer_sale_ids"] = chosen
    return chosen


def _accrual_sales_reason_expression(stock_group: str, transfer_sale_ids: set[int] | None = None):
    """Sale column for Stock Accruals.

    CAR16, BLADE, DRAYTON and WARREN are Beef for every breed. On the beef
    table, the buyer remarks and a dairy remark are Beef when the breed code
    is 105 or above. Dairy Sales are dairy breeds only. A blank breed stays Cull.
    A sale that is the leaving side of a beef purchase from another farm is Transfer.
    """
    remark = func.upper(func.trim(func.coalesce(CowEvent.remark, "")))
    buyer_remark = or_(remark == "", remark.in_(ACCRUAL_BEEF_BREED_REMARKS))
    conditions = []
    if transfer_sale_ids:
        conditions.append((CowEvent.id.in_(sorted(transfer_sale_ids)), literal("Transfer")))
    conditions.extend([
        (or_(ofs_sales_clause(), died_cert_clause()), literal("OFS")),
        (CowEvent.remark.in_(list(SALES_TB_REMARKS)), literal("TB")),
        (CowEvent.remark.in_(list(SALES_BEEF_REMARKS)), literal("Beef")),
    ])
    if stock_group == STOCK_GROUP_BEEF:
        conditions.append((and_(buyer_remark, _beef_breed_clause()), literal("Beef")))
        conditions.append((and_(dairy_remark_clause(), _beef_breed_clause()), literal("Beef")))
    conditions.append((and_(dairy_remark_clause(), _dairy_breed_clause()), literal("Dairy")))
    return case(*conditions, else_=literal("CULL"))


def _sales_scope(query, *, farm: str, stock_group: str, month_from: dt.date, month_to: dt.date):
    sale_date = _sale_accrual_date()
    query = (
        _join_sale_moves(query)
        .where(sales_classified_event_clause())
        .where(CowEvent.event_date.isnot(None))
        .where(accrual_farm_clause(farm))
        .where(sale_date >= month_from)
        .where(sale_date <= month_to)
    )
    return _apply_cow_event_stock_group(query, stock_group, sale_date)


def _dairy_dest_clause():
    return and_(
        ~or_(ofs_sales_clause(), died_cert_clause()),
        dairy_remark_clause(),
        _dairy_breed_clause(),
    )


def _fetch_sales_by_month(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    month_from: dt.date,
    month_to: dt.date,
) -> dict[tuple[int, int], dict[str, int]]:
    reason_expr = _accrual_sales_reason_expression(
        stock_group, _beef_transfer_sale_ids(db)
    )
    sale_date = _sale_accrual_date()
    query = _sales_scope(
        select(
            extract("year", sale_date),
            extract("month", sale_date),
            reason_expr.label("reason"),
            func.count(),
        ),
        farm=farm,
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
    )
    query = query.group_by(
        extract("year", sale_date),
        extract("month", sale_date),
        reason_expr,
    )

    pivot: dict[tuple[int, int], dict[str, int]] = {}
    for year, month, reason, count in db.execute(query).all():
        if year is None or month is None or reason is None:
            continue
        key = (int(year), int(month))
        pivot.setdefault(key, dict(_ZERO_SALES))
        reason_key = str(reason)
        if reason_key in pivot[key]:
            pivot[key][reason_key] = int(count)
    for transfer in transfers_for_farm(
        db,
        farm=farm,
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
        direction="off",
    ):
        key = (transfer.transfer_date.year, transfer.transfer_date.month)
        pivot.setdefault(key, dict(_ZERO_SALES))
        pivot[key]["Transfer"] = pivot[key].get("Transfer", 0) + 1
    return pivot


def _dairy_dest_label():
    """Farm code for a dairy sale, taken from the remark."""
    return func.coalesce(dairy_remark_farm_expr(), literal(DAIRY_DEST_OTHER))


def _fetch_dairy_dest_by_month(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    month_from: dt.date,
    month_to: dt.date,
) -> dict[tuple[int, int], dict[str, int]]:
    """Farm remark on dairy sales, for the same rows the Dairy column counts."""
    dest_expr = _dairy_dest_label()
    sale_date = _sale_accrual_date()
    query = _sales_scope(
        select(
            extract("year", sale_date),
            extract("month", sale_date),
            dest_expr,
            func.count(),
        ),
        farm=farm,
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
    ).where(_dairy_dest_clause())
    query = query.group_by(
        extract("year", sale_date),
        extract("month", sale_date),
        dest_expr,
    )

    pivot: dict[tuple[int, int], dict[str, int]] = {}
    for year, month, dest, count in db.execute(query).all():
        if year is None or month is None or not dest:
            continue
        key = (int(year), int(month))
        bucket = pivot.setdefault(key, {})
        bucket[str(dest)] = int(count)
    return pivot


def _fetch_event_count_by_month(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    event_type: str,
    month_from: dt.date,
    month_to: dt.date,
    lact_filter: str | None = None,
) -> dict[tuple[int, int], int]:
    query = _event_scope(
        select(
            extract("year", CowEvent.event_date),
            extract("month", CowEvent.event_date),
            func.count(),
        ),
        farm=farm,
        stock_group=stock_group,
        event_type=event_type,
        month_from=month_from,
        month_to=month_to,
        lact_filter=lact_filter,
    )
    query = query.group_by(
        extract("year", CowEvent.event_date),
        extract("month", CowEvent.event_date),
    )

    return {
        (int(year), int(month)): int(count)
        for year, month, count in db.execute(query).all()
        if year is not None and month is not None
    }


def _event_scope(
    query,
    *,
    farm: str,
    stock_group: str,
    event_type: str,
    month_from: dt.date,
    month_to: dt.date,
    lact_filter: str | None = None,
):
    query = (
        query.where(CowEvent.event_date.isnot(None))
        .where(accrual_farm_clause(farm))
        .where(CowEvent.event_date >= month_from)
        .where(CowEvent.event_date <= month_to)
    )
    # DIED+TB/OFS are treated as sales; exclude them from deaths so accruals
    # do not subtract the same exit twice.
    if event_type == "DIED":
        query = query.where(death_report_event_clause())
    else:
        query = query.where(CowEvent.event == event_type)
    if event_type == "FRESH":
        query = query.where(
            ~CowEvent.id.in_(
                select(StockAccrualEventAdjustment.cow_event_id).where(
                    StockAccrualEventAdjustment.kind.in_(
                        (ADJUST_FRESH_IGNORED, ADJUST_FRESH_BEFORE_ARRIVAL)
                    )
                )
            )
        )
    if lact_filter == "fresh_heifers":
        query = query.where(CowEvent.lact == 1)
        query = query.where(func.upper(func.coalesce(CowEvent.gndr, "")) == "F")
        query = query.where(CowEvent.cbrd.isnot(None))
        query = query.where(CowEvent.cbrd < BEEF_CBREED_MIN)
        query = _apply_youngstock_age_band(query, stock_group, CowEvent.event_date, CowEvent.bdat)
    elif lact_filter == "fresh_cows":
        query = query.where(CowEvent.lact == 1)
    else:
        query = _apply_cow_event_stock_group(query, stock_group)
    return query


def _dairy_heifer_birth_clause():
    return and_(
        or_(
            HerdBirth.category == CATEGORY_DAIRY,
            and_(HerdBirth.category.is_(None), HerdBirth.cbrd < BEEF_CBREED_MIN),
        ),
        func.upper(func.coalesce(HerdBirth.gndr, "")) == "F",
    )


def _dairy_bull_birth_clause():
    return and_(
        func.upper(func.coalesce(HerdBirth.gndr, "")) == "M",
        HerdBirth.cbrd.isnot(None),
        HerdBirth.cbrd < BEEF_CBREED_MIN,
    )


def _beef_birth_clause():
    return and_(
        ~_dairy_bull_birth_clause(),
        or_(
            HerdBirth.category == CATEGORY_BEEF,
            and_(
                HerdBirth.category.is_(None),
                or_(
                    func.upper(func.coalesce(HerdBirth.gndr, "")) != "F",
                    HerdBirth.cbrd.is_(None),
                    HerdBirth.cbrd >= BEEF_CBREED_MIN,
                ),
            ),
        ),
    )


def _birth_scope(query, *, farm: str, clause, month_from: dt.date, month_to: dt.date):
    return (
        query.where(HerdBirth.bdat.isnot(None))
        .where(HerdBirth.farm == farm)
        .where(clause)
        .where(HerdBirth.bdat >= month_from)
        .where(HerdBirth.bdat <= month_to)
    )


def _fetch_birth_counts(
    db: Session, *, farm: str, clause, month_from: dt.date, month_to: dt.date
) -> dict[tuple[int, int], int]:
    query = _birth_scope(
        select(
            extract("year", HerdBirth.bdat),
            extract("month", HerdBirth.bdat),
            func.count(),
        ),
        farm=farm,
        clause=clause,
        month_from=month_from,
        month_to=month_to,
    ).group_by(
        extract("year", HerdBirth.bdat),
        extract("month", HerdBirth.bdat),
    )
    return {
        (int(year), int(month)): int(count)
        for year, month, count in db.execute(query).all()
        if year is not None and month is not None
    }


def _fetch_births_by_month(
    db: Session,
    *,
    farm: str,
    month_from: dt.date,
    month_to: dt.date,
) -> dict[tuple[int, int], int]:
    return _fetch_birth_counts(
        db, farm=farm, clause=_dairy_heifer_birth_clause(), month_from=month_from, month_to=month_to
    )


def _fetch_dairy_bull_births_by_month(
    db: Session,
    *,
    farm: str,
    month_from: dt.date,
    month_to: dt.date,
) -> dict[tuple[int, int], int]:
    return _fetch_birth_counts(
        db, farm=farm, clause=_dairy_bull_birth_clause(), month_from=month_from, month_to=month_to
    )


def _fetch_beef_births_by_month(
    db: Session,
    *,
    farm: str,
    month_from: dt.date,
    month_to: dt.date,
) -> dict[tuple[int, int], int]:
    return _fetch_birth_counts(
        db, farm=farm, clause=_beef_birth_clause(), month_from=month_from, month_to=month_to
    )


def _fetch_purchases_by_month(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    month_from: dt.date,
    month_to: dt.date,
) -> dict[tuple[int, int], int]:
    purchase_group = stock_group
    if stock_group in (STOCK_GROUP_YOUNGSTOCK_0_12, STOCK_GROUP_YOUNGSTOCK_12_PLUS):
        purchase_group = STOCK_GROUP_YOUNGSTOCK
    joined = _purchase_accrual_date()
    query = (
        select(
            extract("year", joined),
            extract("month", joined),
            func.count(),
        )
        .where(StockPurchaseAnimal.farm == farm)
        .where(StockPurchaseAnimal.stock_group == purchase_group)
        .where(joined >= month_from)
        .where(joined <= month_to)
    )
    query = _apply_youngstock_age_band(query, stock_group, joined, StockPurchaseAnimal.bdat)
    rows = db.execute(
        query.group_by(
            extract("year", joined),
            extract("month", joined),
        )
    ).all()
    counts = {
        (int(year), int(month)): int(count)
        for year, month, count in rows
        if year is not None and month is not None
    }
    for transfer in transfers_for_farm(
        db,
        farm=farm,
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
        direction="on",
    ):
        key = (transfer.transfer_date.year, transfer.transfer_date.month)
        counts[key] = counts.get(key, 0) + 1
    return counts


def _animal_key(etag: str | None, cow_id: str | None) -> str | None:
    etag_text = (etag or "").strip()
    if etag_text:
        return f"e:{etag_text}"
    cow_text = (cow_id or "").strip()
    if cow_text:
        return f"c:{cow_text}"
    return None


def _fetch_turned_12_by_month(
    db: Session,
    *,
    farm: str,
    month_from: dt.date,
    month_to: dt.date,
) -> dict[tuple[int, int], int]:
    """Heifers who reach 12 months while still on the farm.

    Closing uses the same age as DComp, which reads the herd on the morning
    of the 1st. A 12-month birthday on that morning has already moved her
    into 12+ on the closing of the month before. A heifer bought already 12
    months or older enters through Purchases. One who leaves before her
    12-month birthday does not move bands.
    """
    counts: dict[tuple[int, int], int] = {}
    for _key, counted in _turned_12_animals(
        db, farm=farm, month_from=month_from, month_to=month_to
    ):
        month = (counted.year, counted.month)
        counts[month] = counts.get(month, 0) + 1
    return counts


def _turned_12_animals(
    db: Session,
    *,
    farm: str,
    month_from: dt.date,
    month_to: dt.date,
) -> list[tuple[str, dt.date]]:
    """Animal key and the date her band change is counted on."""
    animals: dict[str, dict[str, dt.date | None]] = {}
    born_here: set[str] = set()

    births = db.execute(
        select(HerdBirth.cow_id, HerdBirth.etag, HerdBirth.bdat)
        .where(HerdBirth.farm == farm)
        .where(HerdBirth.bdat.isnot(None))
        .where(func.upper(func.coalesce(HerdBirth.gndr, "")) == "F")
        .where(
            or_(
                HerdBirth.category == CATEGORY_DAIRY,
                and_(
                    HerdBirth.category.is_(None),
                    HerdBirth.cbrd.isnot(None),
                    HerdBirth.cbrd < BEEF_CBREED_MIN,
                ),
            )
        )
    ).all()
    for cow_id, etag, bdat in births:
        key = _animal_key(etag, cow_id)
        if key is None or bdat is None:
            continue
        animals[key] = {"bdat": bdat, "arrived": bdat, "exit": None}
        born_here.add(key)

    inventory_rows = db.execute(
        select(HerdInventory.cow_id, HerdInventory.etag, HerdInventory.bdat)
        .where(HerdInventory.farm == farm)
        .where(HerdInventory.category == "Youngstock")
        .where(HerdInventory.gender == "Female")
        .where(HerdInventory.bdat.isnot(None))
    ).all()
    for cow_id, etag, bdat in inventory_rows:
        key = _animal_key(etag, cow_id)
        if key is None or bdat is None or key in animals:
            continue
        animals[key] = {"bdat": bdat, "arrived": bdat, "exit": None}

    purchases = db.execute(
        select(StockPurchaseAnimal.etag, StockPurchaseAnimal.bdat, _purchase_accrual_date())
        .where(StockPurchaseAnimal.farm == farm)
        .where(StockPurchaseAnimal.stock_group == STOCK_GROUP_YOUNGSTOCK)
    ).all()
    for etag, bdat, edat in purchases:
        key = _animal_key(etag, None)
        if key is None or bdat is None or edat is None:
            continue
        if _completed_months(bdat, edat) >= 12:
            if key not in born_here:
                animals.pop(key, None)
            continue
        if key in born_here:
            continue
        animals[key] = {"bdat": bdat, "arrived": edat, "exit": None}

    exits = db.execute(
        select(CowEvent.cow_id, CowEvent.etag, CowEvent.event_date)
        .where(accrual_farm_clause(farm))
        .where(CowEvent.event_date.isnot(None))
        .where(
            or_(
                and_(
                    CowEvent.event.in_(("SOLD", "DIED")),
                    *_youngstock_cow_event_filter(),
                ),
                and_(
                    CowEvent.event == "FRESH",
                    CowEvent.lact == 1,
                    func.upper(func.coalesce(CowEvent.gndr, "")) == "F",
                    CowEvent.cbrd.isnot(None),
                    CowEvent.cbrd < BEEF_CBREED_MIN,
                ),
            )
        )
    ).all()
    for cow_id, etag, event_date in exits:
        key = _animal_key(etag, cow_id)
        record = animals.get(key) if key is not None else None
        if record is None or event_date is None:
            continue
        current_exit = record["exit"]
        if current_exit is None or event_date < current_exit:
            record["exit"] = event_date

    found: list[tuple[str, dt.date]] = []
    for key, record in animals.items():
        bdat = record["bdat"]
        arrived = record["arrived"]
        if bdat is None or arrived is None:
            continue
        birthday = _add_months(bdat, 12)
        # The 1st is DComp's age date for the month just closed. She is already
        # 12 months that morning, so the band change belongs to the month before.
        counted = birthday - dt.timedelta(days=1) if birthday.day == 1 else birthday
        if counted < month_from or counted > month_to or arrived > birthday:
            continue
        exit_date = record["exit"]
        if exit_date is not None and exit_date < birthday:
            continue
        found.append((key, counted))
    return found


def _get_baseline(
    db: Session,
    farm: str,
    stock_group: str,
) -> StockOpeningBaseline | None:
    return db.scalar(
        select(StockOpeningBaseline).where(
            StockOpeningBaseline.farm == farm,
            StockOpeningBaseline.stock_group == stock_group,
        )
    )


def _sum_month_counts(counts: dict[tuple[int, int], int]) -> int:
    return sum(counts.values())


def _movement_totals(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    month_from: dt.date,
    month_to: dt.date,
) -> dict[str, int]:
    sales = _fetch_sales_by_month(
        db, farm=farm, stock_group=stock_group, month_from=month_from, month_to=month_to
    )
    sales_total = sum(sum(month.values()) for month in sales.values())
    deaths = _sum_month_counts(
        _fetch_event_count_by_month(
            db,
            farm=farm,
            stock_group=stock_group,
            event_type="DIED",
            month_from=month_from,
            month_to=month_to,
        )
    )
    purchases = _sum_month_counts(
        _fetch_purchases_by_month(
            db,
            farm=farm,
            stock_group=stock_group,
            month_from=month_from,
            month_to=month_to,
        )
    )
    births = 0
    calvings = 0
    turned_12 = 0
    if stock_group == STOCK_GROUP_YOUNGSTOCK:
        births = _sum_month_counts(
            _fetch_births_by_month(db, farm=farm, month_from=month_from, month_to=month_to)
        )
        calvings = -_sum_month_counts(
            _fetch_event_count_by_month(
                db,
                farm=farm,
                stock_group=stock_group,
                event_type="FRESH",
                month_from=month_from,
                month_to=month_to,
                lact_filter="fresh_heifers",
            )
        )
    elif stock_group == STOCK_GROUP_YOUNGSTOCK_0_12:
        births = _sum_month_counts(
            _fetch_births_by_month(db, farm=farm, month_from=month_from, month_to=month_to)
        )
        calvings = -_sum_month_counts(
            _fetch_event_count_by_month(
                db,
                farm=farm,
                stock_group=stock_group,
                event_type="FRESH",
                month_from=month_from,
                month_to=month_to,
                lact_filter="fresh_heifers",
            )
        )
        turned_12 = -_sum_month_counts(
            _fetch_turned_12_by_month(
                db, farm=farm, month_from=month_from, month_to=month_to
            )
        )
    elif stock_group == STOCK_GROUP_YOUNGSTOCK_12_PLUS:
        calvings = -_sum_month_counts(
            _fetch_event_count_by_month(
                db,
                farm=farm,
                stock_group=stock_group,
                event_type="FRESH",
                month_from=month_from,
                month_to=month_to,
                lact_filter="fresh_heifers",
            )
        )
        turned_12 = _sum_month_counts(
            _fetch_turned_12_by_month(
                db, farm=farm, month_from=month_from, month_to=month_to
            )
        )
    elif stock_group == STOCK_GROUP_BEEF:
        births = _sum_month_counts(
            _fetch_beef_births_by_month(
                db, farm=farm, month_from=month_from, month_to=month_to
            )
        )
    elif stock_group == STOCK_GROUP_DAIRY_BULL:
        births = _sum_month_counts(
            _fetch_dairy_bull_births_by_month(
                db, farm=farm, month_from=month_from, month_to=month_to
            )
        )
    elif stock_group == STOCK_GROUP_COWS:
        calvings = _sum_month_counts(
            _fetch_event_count_by_month(
                db,
                farm=farm,
                stock_group=stock_group,
                event_type="FRESH",
                month_from=month_from,
                month_to=month_to,
                lact_filter="fresh_cows",
            )
        )
    return {
        "sales_total": sales_total,
        "deaths": deaths,
        "births": births,
        "calvings": calvings,
        "purchases": purchases,
        "turned_12": turned_12,
    }


def _inventory_count(db: Session, farm: str, stock_group: str, on_date: dt.date | None = None) -> int:
    if stock_group in (STOCK_GROUP_YOUNGSTOCK_0_12, STOCK_GROUP_YOUNGSTOCK_12_PLUS):
        return _youngstock_age_inventory_count(db, farm, stock_group, on_date)
    if stock_group == STOCK_GROUP_DAIRY_BULL:
        return (
            db.scalar(
                select(func.count())
                .select_from(HerdInventory)
                .where(HerdInventory.farm == farm)
                .where(HerdInventory.category == "Youngstock")
                .where(HerdInventory.gender == "Male")
            )
            or 0
        )
    category = STOCK_GROUP_CATEGORY[stock_group]
    query = (
        select(func.count())
        .select_from(HerdInventory)
        .where(HerdInventory.farm == farm, HerdInventory.category == category)
    )
    if stock_group == STOCK_GROUP_YOUNGSTOCK:
        query = query.where(HerdInventory.gender != "Male")
    return db.scalar(query) or 0


def _youngstock_age_inventory_count(
    db: Session, farm: str, stock_group: str, on_date: dt.date | None = None
) -> int:
    """Current dairy heifers split at the 12-month birthday."""
    as_of = on_date or dt.date.today()
    rows = db.execute(
        select(HerdInventory.bdat, HerdInventory.months_old)
        .where(HerdInventory.farm == farm)
        .where(HerdInventory.category == "Youngstock")
        .where(HerdInventory.gender == "Female")
    ).all()
    count = 0
    for bdat, months_old in rows:
        if bdat is not None:
            age = _completed_months(bdat, as_of)
        elif months_old is not None:
            age = int(months_old)
        else:
            age = 12
        under_12 = age < 12
        if stock_group == STOCK_GROUP_YOUNGSTOCK_0_12 and under_12:
            count += 1
        elif stock_group == STOCK_GROUP_YOUNGSTOCK_12_PLUS and not under_12:
            count += 1
    return count


def _baseline_month_for_farm(db: Session, farm: str) -> dt.date | None:
    min_event = db.scalar(select(func.min(CowEvent.event_date)).where(accrual_farm_clause(farm)))
    min_birth = db.scalar(select(func.min(HerdBirth.bdat)).where(HerdBirth.farm == farm))
    dates = [value for value in (min_event, min_birth) if value is not None]
    today = dt.date.today()
    if not dates:
        has_inventory = db.scalar(
            select(HerdInventory.id).where(HerdInventory.farm == farm).limit(1)
        )
        return _month_start(today) if has_inventory is not None else None
    earliest = _month_start(min(dates))
    fiscal_year = today.year + 1 if today.month >= 4 else today.year
    cap = dt.date(fiscal_year - _BASELINE_FISCAL_YEARS, 4, 1)
    return max(earliest, cap)


def ensure_stock_opening_baselines(db: Session) -> dict[str, Any]:
    """Reverse-roll current inventory through events and store that opening.

    Existing openings are replaced. The roll only anchors the latest closing to
    today's inventory; earlier months stay a running total and may be negative.
    """
    today = dt.date.today()
    created = 0
    updated = 0
    for farm in HERD_FARM_OPTIONS:
        baseline_month = _baseline_month_for_farm(db, farm)
        if baseline_month is None:
            continue
        for stock_group in STOCK_GROUP_OPTIONS:
            inventory = _inventory_count(db, farm, stock_group)
            movements = _movement_totals(
                db,
                farm=farm,
                stock_group=stock_group,
                month_from=baseline_month,
                month_to=today,
            )
            net = (
                -movements["sales_total"]
                - movements["deaths"]
                + movements["births"]
                + movements["calvings"]
                + movements["purchases"]
                + movements["turned_12"]
            )
            opening_count = inventory - net
            existing = _get_baseline(db, farm, stock_group)
            if existing is None:
                db.add(
                    StockOpeningBaseline(
                        farm=farm,
                        stock_group=stock_group,
                        month_start=baseline_month,
                        opening_count=opening_count,
                    )
                )
                created += 1
                continue
            if (
                _month_start(existing.month_start) != baseline_month
                or int(existing.opening_count) != opening_count
            ):
                existing.month_start = baseline_month
                existing.opening_count = opening_count
                updated += 1
    if created or updated:
        db.flush()
    return {"created": created, "updated": updated}


def _compute_farm_rows(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    display_from: dt.date,
    display_to: dt.date,
) -> list[dict[str, Any]]:
    baseline = _get_baseline(db, farm, stock_group)
    if baseline is None:
        return []

    baseline_month = _month_start(baseline.month_start)
    end_month = _month_start(display_to)
    if end_month < baseline_month:
        return []

    calc_end = _last_day_of_month(end_month)
    sales = _fetch_sales_by_month(
        db, farm=farm, stock_group=stock_group, month_from=baseline_month, month_to=calc_end
    )
    dairy_destinations = _fetch_dairy_dest_by_month(
        db, farm=farm, stock_group=stock_group, month_from=baseline_month, month_to=calc_end
    )
    deaths = _fetch_event_count_by_month(
        db,
        farm=farm,
        stock_group=stock_group,
        event_type="DIED",
        month_from=baseline_month,
        month_to=calc_end,
    )
    purchases = _fetch_purchases_by_month(
        db,
        farm=farm,
        stock_group=stock_group,
        month_from=baseline_month,
        month_to=calc_end,
    )

    births: dict[tuple[int, int], int] = {}
    calvings: dict[tuple[int, int], int] = {}
    turned_12: dict[tuple[int, int], int] = {}
    if stock_group == STOCK_GROUP_YOUNGSTOCK:
        births = _fetch_births_by_month(
            db, farm=farm, month_from=baseline_month, month_to=calc_end
        )
        calvings = _fetch_event_count_by_month(
            db,
            farm=farm,
            stock_group=stock_group,
            event_type="FRESH",
            month_from=baseline_month,
            month_to=calc_end,
            lact_filter="fresh_heifers",
        )
    elif stock_group == STOCK_GROUP_YOUNGSTOCK_0_12:
        births = _fetch_births_by_month(
            db, farm=farm, month_from=baseline_month, month_to=calc_end
        )
        calvings = _fetch_event_count_by_month(
            db,
            farm=farm,
            stock_group=stock_group,
            event_type="FRESH",
            month_from=baseline_month,
            month_to=calc_end,
            lact_filter="fresh_heifers",
        )
        turned_12 = {
            key: -count
            for key, count in _fetch_turned_12_by_month(
                db, farm=farm, month_from=baseline_month, month_to=calc_end
            ).items()
        }
    elif stock_group == STOCK_GROUP_YOUNGSTOCK_12_PLUS:
        calvings = _fetch_event_count_by_month(
            db,
            farm=farm,
            stock_group=stock_group,
            event_type="FRESH",
            month_from=baseline_month,
            month_to=calc_end,
            lact_filter="fresh_heifers",
        )
        turned_12 = _fetch_turned_12_by_month(
            db, farm=farm, month_from=baseline_month, month_to=calc_end
        )
    elif stock_group == STOCK_GROUP_BEEF:
        births = _fetch_beef_births_by_month(
            db, farm=farm, month_from=baseline_month, month_to=calc_end
        )
    elif stock_group == STOCK_GROUP_DAIRY_BULL:
        births = _fetch_dairy_bull_births_by_month(
            db, farm=farm, month_from=baseline_month, month_to=calc_end
        )
    elif stock_group == STOCK_GROUP_COWS:
        calvings = _fetch_event_count_by_month(
            db,
            farm=farm,
            stock_group=stock_group,
            event_type="FRESH",
            month_from=baseline_month,
            month_to=calc_end,
            lact_filter="fresh_cows",
        )

    all_months = _iter_month_starts(baseline_month, end_month)
    opening = baseline.opening_count
    computed: list[dict[str, Any]] = []

    for month_start in all_months:
        key = _month_key(month_start)
        month_sales = sales.get(key, dict(_ZERO_SALES))
        sales_total = sum(month_sales.values())
        month_deaths = deaths.get(key, 0)
        show_births = stock_group in (
            STOCK_GROUP_YOUNGSTOCK,
            STOCK_GROUP_YOUNGSTOCK_0_12,
            STOCK_GROUP_BEEF,
            STOCK_GROUP_DAIRY_BULL,
        )
        month_births = births.get(key, 0) if show_births else 0
        raw_calvings = calvings.get(key, 0)
        if stock_group == STOCK_GROUP_COWS:
            month_calvings = raw_calvings
        elif stock_group in _youngstock_groups():
            month_calvings = -raw_calvings
        else:
            month_calvings = 0
        month_purchases = purchases.get(key, 0)
        month_turned = turned_12.get(key, 0)

        closing = (
            opening
            - sales_total
            - month_deaths
            + month_births
            + month_calvings
            + month_purchases
            + month_turned
        )

        computed.append(
            {
                "month_start": month_start.isoformat(),
                "event_month": month_start.strftime("%b-%y"),
                "opening": opening,
                "sales": dict(month_sales),
                "dairy_destinations": dict(dairy_destinations.get(key, {})),
                "sales_total": sales_total,
                "deaths": month_deaths,
                "births": month_births,
                "calvings": month_calvings,
                "purchases": month_purchases,
                "turned_12": month_turned,
                "closing": closing,
                "warning": closing < 0 or opening < 0,
            }
        )
        opening = closing

    display_from_month = _month_start(display_from)
    display_to_month = _month_start(display_to)
    return [
        row
        for row in computed
        if display_from_month <= dt.date.fromisoformat(row["month_start"]) <= display_to_month
    ]


_COUNT_FIELDS = (
    "opening",
    "sales_total",
    "deaths",
    "births",
    "calvings",
    "purchases",
    "turned_12",
    "closing",
)


def _empty_figures() -> dict[str, Any]:
    figures: dict[str, Any] = {field: 0 for field in _COUNT_FIELDS}
    figures["sales"] = dict(_ZERO_SALES)
    figures["dairy_destinations"] = {}
    figures["purchase_sources"] = {}
    return figures


def _add_figures(total: dict[str, Any], row: dict[str, Any]) -> None:
    for field in _COUNT_FIELDS:
        total[field] += int(row.get(field) or 0)
    for reason in ACCRUAL_SALES_REASONS:
        total["sales"][reason] += int((row.get("sales") or {}).get(reason, 0))
    for key in ("dairy_destinations", "purchase_sources"):
        for name, count in (row.get(key) or {}).items():
            total[key][name] = total[key].get(name, 0) + int(count)


def _merge_farm_rows(farm_rows: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    if not farm_rows:
        return []
    if len(farm_rows) == 1:
        return farm_rows[0]

    by_month: dict[str, list[dict[str, Any]]] = {}
    for rows in farm_rows:
        for row in rows:
            by_month.setdefault(row["month_start"], []).append(row)

    merged_rows: list[dict[str, Any]] = []
    for month in sorted(by_month):
        rows = by_month[month]
        merged = {
            "month_start": month,
            "event_month": rows[0]["event_month"],
            **_empty_figures(),
            "warning": any(row["warning"] for row in rows),
            "frozen": False,
        }
        for row in rows:
            _add_figures(merged, row)
        frozen_rows = [row for row in rows if row.get("frozen")]
        if frozen_rows:
            merged["frozen"] = len(frozen_rows) == len(rows)
            merged["frozen_farms"] = [row["farm"] for row in frozen_rows]
            merged["adjustment"] = sum(row.get("adjustment", 0) for row in frozen_rows)
            merged["late_events"] = [
                event for row in frozen_rows for event in row.get("late_events", [])
            ]
            if merged["frozen"]:
                merged["frozen_closing"] = sum(int(row["frozen_closing"]) for row in rows)
                frozen_figures = _empty_figures()
                for row in rows:
                    _add_figures(frozen_figures, row["frozen_figures"])
                merged["frozen_figures"] = frozen_figures
        merged_rows.append(merged)
    return merged_rows


FREEZE_PENDING = "pending"
FREEZE_FROZEN = "frozen"
FREEZE_BACKFILLED = "backfilled"


def _previous_month(value: dt.date) -> dt.date:
    month = _month_start(value)
    if month.month == 1:
        return dt.date(month.year - 1, 12, 1)
    return dt.date(month.year, month.month - 1, 1)


def _net_movement(row: dict[str, Any]) -> int:
    """Signed change in the month. Calvings and Turned 12 already carry their sign."""
    return (
        -int(row["sales_total"])
        - int(row["deaths"])
        + int(row["births"])
        + int(row["calvings"])
        + int(row["purchases"])
        + int(row.get("turned_12") or 0)
    )


def _event_item(
    *,
    cow_id: str | None,
    etag: str | None,
    event: str | None,
    day: dt.date | None,
    remark: str | None = None,
    reason: str | None = None,
    dest: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "cow_id": (cow_id or "").strip() or None,
        "etag": (etag or "").strip() or None,
        "event": event,
        "date": day.isoformat() if day else None,
    }
    for key, value in (("remark", remark), ("reason", reason), ("dest", dest), ("source", source)):
        if value:
            item[key] = str(value)
    return item


def _month_event_details(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    month_from: dt.date,
    month_to: dt.date,
    events_by_etag: dict[str, dict[str, dt.date | None]] | None = None,
) -> dict[tuple[int, int], dict[str, list[dict[str, Any]]]]:
    """The animals behind each movement column, using the same rules as the counts."""
    details: dict[tuple[int, int], dict[str, list[dict[str, Any]]]] = {}

    def add(day: dt.date | None, column: str, item: dict[str, Any]) -> None:
        if day is None:
            return
        details.setdefault((day.year, day.month), {}).setdefault(column, []).append(item)

    reason_expr = _accrual_sales_reason_expression(stock_group, _beef_transfer_sale_ids(db))
    sale_date = _sale_accrual_date()
    dest_expr = case((_dairy_dest_clause(), _dairy_dest_label()), else_=None)
    sales = _sales_scope(
        select(
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event,
            CowEvent.event_date,
            sale_date,
            CowEvent.remark,
            reason_expr,
            dest_expr,
        ),
        farm=farm,
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
    )
    for cow_id, etag, event, event_date, day, remark, reason, dest in db.execute(sales).all():
        add(
            day,
            "sales",
            _event_item(
                cow_id=cow_id,
                etag=etag,
                event=event,
                day=event_date,
                remark=remark,
                reason=reason,
                dest=dest,
            ),
        )
    for transfer in transfers_for_farm(
        db,
        farm=farm,
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
        direction="off",
    ):
        add(
            transfer.transfer_date,
            "sales",
            _event_item(
                cow_id=transfer.cow_id,
                etag=transfer.etag,
                event="TRANSFER",
                day=transfer.transfer_date,
                reason="Transfer",
                dest=transfer.to_farm,
            ),
        )

    event_columns: list[tuple[str, str, str | None]] = [("deaths", "DIED", None)]
    if stock_group in _youngstock_groups():
        event_columns.append(("calvings", "FRESH", "fresh_heifers"))
    elif stock_group == STOCK_GROUP_COWS:
        event_columns.append(("calvings", "FRESH", "fresh_cows"))
    for column, event_type, lact_filter in event_columns:
        query = _event_scope(
            select(
                CowEvent.cow_id,
                CowEvent.etag,
                CowEvent.event,
                CowEvent.event_date,
                CowEvent.remark,
            ),
            farm=farm,
            stock_group=stock_group,
            event_type=event_type,
            month_from=month_from,
            month_to=month_to,
            lact_filter=lact_filter,
        )
        for cow_id, etag, event, event_date, remark in db.execute(query).all():
            add(
                event_date,
                column,
                _event_item(cow_id=cow_id, etag=etag, event=event, day=event_date, remark=remark),
            )

    birth_clause = None
    if stock_group in (STOCK_GROUP_YOUNGSTOCK, STOCK_GROUP_YOUNGSTOCK_0_12):
        birth_clause = _dairy_heifer_birth_clause()
    elif stock_group == STOCK_GROUP_BEEF:
        birth_clause = _beef_birth_clause()
    elif stock_group == STOCK_GROUP_DAIRY_BULL:
        birth_clause = _dairy_bull_birth_clause()
    if birth_clause is not None:
        births = _birth_scope(
            select(HerdBirth.cow_id, HerdBirth.etag, HerdBirth.bdat),
            farm=farm,
            clause=birth_clause,
            month_from=month_from,
            month_to=month_to,
        )
        for cow_id, etag, bdat in db.execute(births).all():
            add(bdat, "births", _event_item(cow_id=cow_id, etag=etag, event="BIRTH", day=bdat))

    for record in _purchase_records(
        db,
        farms=[farm],
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
        events=events_by_etag,
    ):
        add(
            record["arrived"],
            "purchases",
            _event_item(
                cow_id=None,
                etag=record["etag"],
                event="PURCHASE",
                day=record["arrived"],
                source=record["source"],
            ),
        )
    for transfer in transfers_for_farm(
        db,
        farm=farm,
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
        direction="on",
    ):
        add(
            transfer.transfer_date,
            "purchases",
            _event_item(
                cow_id=transfer.cow_id,
                etag=transfer.etag,
                event="TRANSFER",
                day=transfer.transfer_date,
                source=transfer.from_farm,
            ),
        )

    if stock_group in (STOCK_GROUP_YOUNGSTOCK_0_12, STOCK_GROUP_YOUNGSTOCK_12_PLUS):
        for key, counted in _turned_12_animals(
            db, farm=farm, month_from=month_from, month_to=month_to
        ):
            etag = key[2:] if key.startswith("e:") else None
            cow_id = key[2:] if key.startswith("c:") else None
            add(counted, "turned_12", _event_item(cow_id=cow_id, etag=etag, event="TURNED 12", day=counted))
    return details


def _event_identity(column: str, item: dict[str, Any]) -> tuple[str, ...]:
    animal = etag_key(item.get("etag")) or (item.get("cow_id") or "")
    return (
        column,
        animal,
        item.get("event") or "",
        item.get("date") or "",
        item.get("reason") or "",
        item.get("dest") or "",
        item.get("source") or "",
    )


def _late_events(
    frozen: dict[str, list[dict[str, Any]]],
    live: dict[str, list[dict[str, Any]]],
    farm: str,
) -> list[dict[str, Any]]:
    """Animals added to or gone from each column since the month was frozen.

    A sale whose reason changed shows as gone from the old reason and added
    to the new one.
    """
    late: list[dict[str, Any]] = []
    for column in sorted(set(frozen) | set(live)):
        before: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        after: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for item in frozen.get(column, []):
            before.setdefault(_event_identity(column, item), []).append(item)
        for item in live.get(column, []):
            after.setdefault(_event_identity(column, item), []).append(item)
        for identity in sorted(set(before) | set(after)):
            was = before.get(identity, [])
            now = after.get(identity, [])
            for item in now[len(was):]:
                late.append({**item, "column": column, "change": 1, "farm": farm})
            for item in was[len(now):]:
                late.append({**item, "column": column, "change": -1, "farm": farm})
    return late


def _fill_freeze(
    freeze: StockAccrualFreeze,
    *,
    row: dict[str, Any],
    opening: int,
    purchase_sources: dict[str, int],
    events: dict[str, list[dict[str, Any]]],
    frozen_at: dt.datetime,
) -> None:
    computed_closing = opening + _net_movement(row)
    if freeze.status == FREEZE_BACKFILLED and freeze.closing_count is not None:
        closing = int(freeze.closing_count)
    else:
        closing = computed_closing
        freeze.status = FREEZE_FROZEN
    freeze.opening_count = int(opening)
    freeze.sales = {reason: int(row["sales"].get(reason, 0)) for reason in ACCRUAL_SALES_REASONS}
    freeze.dairy_destinations = {
        str(dest): int(count) for dest, count in (row.get("dairy_destinations") or {}).items()
    }
    freeze.purchase_sources = {str(name): int(count) for name, count in purchase_sources.items()}
    freeze.sales_total = int(row["sales_total"])
    freeze.deaths = int(row["deaths"])
    freeze.births = int(row["births"])
    freeze.calvings = int(row["calvings"])
    freeze.purchases = int(row["purchases"])
    freeze.turned_12 = int(row.get("turned_12") or 0)
    freeze.closing_count = closing
    freeze.adjustment = closing - computed_closing
    freeze.events = events
    freeze.frozen_at = frozen_at


def _freeze_farm_group(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    farm_rows: list[dict[str, Any]],
    events_by_etag: dict[str, dict[str, dt.date | None]],
) -> int:
    """Fill pending month-end freezes, and backfill months counted before freezing existed.

    A backfilled month keeps today's movements and its opening, and takes
    Closing from that month's DComp count, because the computed Closing
    equalled DComp on the 1st by construction. The gap is kept in adjustment.
    """
    now = dt.datetime.now(dt.timezone.utc)
    by_month = {
        freeze.month_start: freeze
        for freeze in db.scalars(
            select(StockAccrualFreeze)
            .where(StockAccrualFreeze.farm == farm)
            .where(StockAccrualFreeze.stock_group == stock_group)
        ).all()
    }
    for inventory_month, count in db.execute(
        select(StockDcompCount.month_start, StockDcompCount.animal_count)
        .where(StockDcompCount.farm == farm)
        .where(StockDcompCount.stock_group == stock_group)
    ).all():
        closed = _previous_month(inventory_month)
        if closed in by_month:
            continue
        backfill = StockAccrualFreeze(
            farm=farm,
            stock_group=stock_group,
            month_start=closed,
            status=FREEZE_BACKFILLED,
            closing_count=int(count),
            adjustment=0,
            requested_at=now,
        )
        db.add(backfill)
        by_month[closed] = backfill

    todo = sorted(month for month, freeze in by_month.items() if freeze.frozen_at is None)
    rows_by_month = {dt.date.fromisoformat(row["month_start"]): row for row in farm_rows}
    todo = [month for month in todo if month in rows_by_month]
    if not todo:
        return 0
    month_to = _last_day_of_month(todo[-1])
    sources = _fetch_purchase_sources_by_month(
        db,
        farms=[farm],
        stock_group=stock_group,
        month_from=todo[0],
        month_to=month_to,
        events=events_by_etag,
    )
    details = _month_event_details(
        db,
        farm=farm,
        stock_group=stock_group,
        month_from=todo[0],
        month_to=month_to,
        events_by_etag=events_by_etag,
    )
    for month in todo:
        row = rows_by_month[month]
        previous = by_month.get(_previous_month(month))
        if previous is not None and previous.frozen_at is not None:
            opening = int(previous.closing_count)
        else:
            opening = int(row["opening"])
        _fill_freeze(
            by_month[month],
            row=row,
            opening=opening,
            purchase_sources=sources.get(_month_key(month), {}),
            events=details.get(_month_key(month), {}),
            frozen_at=now,
        )
    db.flush()
    return len(todo)


_FREEZE_COPY_FIELDS = (
    "status",
    "opening_count",
    "sales",
    "dairy_destinations",
    "purchase_sources",
    "sales_total",
    "deaths",
    "births",
    "calvings",
    "purchases",
    "turned_12",
    "closing_count",
    "adjustment",
    "events",
)


def _refreeze_setting(farm: str) -> str:
    return f"{REFREEZE_SETTING}.{farm}"


def _refreeze_december_once(db: Session, anchor_ts: dt.datetime) -> dict[str, list[str]]:
    """Freeze Dec-26 again for each farm that has not had it done.

    Each farm is one savepoint holding its record, its copies and all its
    groups, so a failure leaves that farm's old freeze whole and the next
    rebuild tries it again.
    """
    result: dict[str, list[str]] = {"done": [], "failed": []}
    recorded = set(
        db.scalars(select(AppSetting.key).where(AppSetting.key.startswith(REFREEZE_SETTING))).all()
    )
    todo = [farm for farm in HERD_FARM_OPTIONS if _refreeze_setting(farm) not in recorded]
    if not todo:
        return result
    if not december_correction_done(db):
        logger.info("Dec-26 refreeze waits for the December BNAME correction")
        return result
    events_by_etag = _event_farms_by_etag(db)
    for farm in todo:
        try:
            with db.begin_nested():
                # Written first: the unique key makes a second rebuild running at
                # the same time wait here, then fail instead of refreezing again.
                record = AppSetting(key=_refreeze_setting(farm), value="started")
                db.add(record)
                db.flush()
                groups = _refreeze_farm(
                    db, farm=farm, anchor_ts=anchor_ts, events_by_etag=events_by_etag
                )
                record.value = f"{groups} groups frozen again"
        except Exception:
            logger.exception("Dec-26 refreeze failed for %s; its old freeze is kept", farm)
            result["failed"].append(farm)
            continue
        result["done"].append(farm)
    return result


def _refreeze_farm(
    db: Session,
    *,
    farm: str,
    anchor_ts: dt.datetime,
    events_by_etag: dict[str, dict[str, dt.date | None]],
) -> int:
    """Replace every group's Dec-26 freeze with the current recount, keeping a copy.

    Opening is the recount the page shows, which carries the late changes of
    earlier frozen months. The earlier freezes and the DComp count are not touched.
    """
    now = dt.datetime.now(dt.timezone.utc)
    month = REFREEZE_MONTH
    month_to = _last_day_of_month(month)
    refrozen = 0
    for stock_group in STOCK_GROUP_OPTIONS:
        # Not _load_freezes: it answers a database error with a full rollback.
        freezes = {
            freeze.month_start: freeze
            for freeze in db.scalars(
                select(StockAccrualFreeze)
                .where(StockAccrualFreeze.farm == farm)
                .where(StockAccrualFreeze.stock_group == stock_group)
                .where(StockAccrualFreeze.frozen_at.isnot(None))
            ).all()
        }
        freeze = freezes.get(month)
        if freeze is None:
            continue
        rows = _farm_rows_from_snapshots(
            db,
            anchor_ts=anchor_ts,
            farm=farm,
            stock_group=stock_group,
            # The month before too, because the first frozen month opens on its Closing.
            month_from=_month_start(min(freezes) - dt.timedelta(days=1)),
            month_to=month,
        )
        if not rows or rows[-1]["month_start"] != month.isoformat():
            raise ValueError(f"No Dec-26 recount for {farm} {stock_group}")
        opening, _closing = _recount_balances(rows, freezes)[-1]
        sources = _fetch_purchase_sources_by_month(
            db,
            farms=[farm],
            stock_group=stock_group,
            month_from=month,
            month_to=month_to,
            events=events_by_etag,
        )
        details = _month_event_details(
            db,
            farm=farm,
            stock_group=stock_group,
            month_from=month,
            month_to=month_to,
            events_by_etag=events_by_etag,
        )
        figures = {field: getattr(freeze, field) for field in _FREEZE_COPY_FIELDS}
        figures["frozen_at"] = freeze.frozen_at.isoformat()
        db.add(
            StockAccrualFreezeCopy(
                farm=farm,
                stock_group=stock_group,
                month_start=month,
                figures=figures,
                copied_at=now,
            )
        )
        freeze.status = FREEZE_FROZEN
        _fill_freeze(
            freeze,
            row=rows[-1],
            opening=opening,
            purchase_sources=sources.get(_month_key(month), {}),
            events=details.get(_month_key(month), {}),
            frozen_at=now,
        )
        db.flush()
        refrozen += 1
    return refrozen


def undo_december_refreeze(db: Session) -> int:
    """Put back the Dec-26 freezes saved before the refreeze, and save the page rows.

    The record that the refreeze was done stays, so a later rebuild does not repeat it.
    """
    wait_for_stock_rebuild(db)
    copies = db.scalars(
        select(StockAccrualFreezeCopy).where(StockAccrualFreezeCopy.month_start == REFREEZE_MONTH)
    ).all()
    for copy in copies:
        freeze = db.scalars(
            select(StockAccrualFreeze)
            .where(StockAccrualFreeze.farm == copy.farm)
            .where(StockAccrualFreeze.stock_group == copy.stock_group)
            .where(StockAccrualFreeze.month_start == copy.month_start)
        ).one()
        for field in _FREEZE_COPY_FIELDS:
            setattr(freeze, field, copy.figures[field])
        freeze.frozen_at = dt.datetime.fromisoformat(copy.figures["frozen_at"])
    if copies:
        db.flush()
        save_stock_accrual_pages(db)
    return len(copies)


def _load_freezes(
    db: Session, farms: list[str], stock_group: str
) -> dict[str, dict[dt.date, StockAccrualFreeze]]:
    found: dict[str, dict[dt.date, StockAccrualFreeze]] = {farm: {} for farm in farms}
    try:
        rows = db.scalars(
            select(StockAccrualFreeze)
            .where(StockAccrualFreeze.farm.in_(farms))
            .where(StockAccrualFreeze.stock_group == stock_group)
            .where(StockAccrualFreeze.frozen_at.isnot(None))
        ).all()
    except Exception:
        db.rollback()
        return found
    for freeze in rows:
        found.setdefault(freeze.farm, {})[freeze.month_start] = freeze
    return found


def _row_from_freeze(freeze: StockAccrualFreeze, month_start: str, event_month: str) -> dict[str, Any]:
    sales = dict(_ZERO_SALES)
    for reason, count in (freeze.sales or {}).items():
        if reason in sales:
            sales[reason] = int(count)
    opening = int(freeze.opening_count)
    closing = int(freeze.closing_count)
    return {
        "month_start": month_start,
        "event_month": event_month,
        "opening": opening,
        "sales": sales,
        "dairy_destinations": {
            str(dest): int(count) for dest, count in (freeze.dairy_destinations or {}).items()
        },
        "purchase_sources": {
            str(name): int(count) for name, count in (freeze.purchase_sources or {}).items()
        },
        "sales_total": int(freeze.sales_total),
        "deaths": int(freeze.deaths),
        "births": int(freeze.births),
        "calvings": int(freeze.calvings),
        "purchases": int(freeze.purchases),
        "turned_12": int(freeze.turned_12 or 0),
        "closing": closing,
        "warning": closing < 0 or opening < 0,
    }


def _recount_balances(
    rows: list[dict[str, Any]], freezes: dict[dt.date, StockAccrualFreeze]
) -> list[tuple[int, int]]:
    """Live Opening and Closing for each row.

    Every month opens on the live Closing before it. A frozen month with no
    earlier row opens on its frozen Opening.
    """
    balances: list[tuple[int, int]] = []
    carried: int | None = None
    for row in rows:
        freeze = freezes.get(dt.date.fromisoformat(row["month_start"]))
        if carried is None and freeze is None:
            carried = int(row["closing"])
            balances.append((int(row["opening"]), carried))
            continue
        opening = carried if carried is not None else int(freeze.opening_count)
        carried = opening + _net_movement(row)
        balances.append((opening, carried))
    return balances


def _apply_month_end_freezes(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    rows: list[dict[str, Any]],
    freezes: dict[dt.date, StockAccrualFreeze],
    events_by_etag: dict[str, dict[str, dt.date | None]] | None = None,
) -> list[dict[str, Any]]:
    """Show the current recount on every month, and keep the saved freeze beside it.

    rows are live rows for one farm and must start at or before the first
    frozen month shown. A frozen row keeps Opening, movements, and Closing as
    the current recount, so the row adds up. frozen_closing is the Closing
    saved when the month was frozen. late_events lists the animals behind
    each difference from that freeze. Live Closing carries into the next
    month's Opening, and into the first frozen month too, because its saved
    Opening was counted under the rules and files of the day it was saved.
    The saved Opening is used only when no earlier month is shown.
    """
    months = [dt.date.fromisoformat(row["month_start"]) for row in rows]
    frozen_months = [month for month in months if month in freezes]
    live_details: dict[tuple[int, int], dict[str, list[dict[str, Any]]]] = {}
    if frozen_months:
        live_details = _month_event_details(
            db,
            farm=farm,
            stock_group=stock_group,
            month_from=frozen_months[0],
            month_to=_last_day_of_month(frozen_months[-1]),
            events_by_etag=events_by_etag,
        )

    shown: list[dict[str, Any]] = []
    for month, row, balance in zip(months, rows, _recount_balances(rows, freezes)):
        freeze = freezes.get(month)
        live_opening, live_closing = balance
        if freeze is not None:
            frozen_figures = _row_from_freeze(freeze, row["month_start"], row["event_month"])
            shown.append(
                {
                    "month_start": row["month_start"],
                    "event_month": row["event_month"],
                    "opening": live_opening,
                    "sales": dict(row["sales"]),
                    "dairy_destinations": dict(row.get("dairy_destinations") or {}),
                    "purchase_sources": dict(row.get("purchase_sources") or {}),
                    "sales_total": row["sales_total"],
                    "deaths": row["deaths"],
                    "births": row["births"],
                    "calvings": row["calvings"],
                    "purchases": row["purchases"],
                    "turned_12": row.get("turned_12", 0),
                    "closing": live_closing,
                    "warning": live_opening < 0 or live_closing < 0,
                    "farm": farm,
                    "frozen": True,
                    "frozen_status": freeze.status,
                    "frozen_at": freeze.frozen_at.isoformat(timespec="minutes")
                    if freeze.frozen_at
                    else None,
                    "adjustment": int(freeze.adjustment or 0),
                    "frozen_closing": int(freeze.closing_count),
                    "frozen_figures": frozen_figures,
                    "late_events": _late_events(
                        freeze.events or {}, live_details.get(_month_key(month), {}), farm
                    ),
                }
            )
            continue
        shown.append(
            {
                **row,
                "farm": farm,
                "frozen": False,
                "opening": live_opening,
                "closing": live_closing,
                "warning": live_opening < 0 or live_closing < 0,
            }
        )
    return shown


def _accrual_anchor_ts(db: Session) -> dt.datetime | None:
    return db.scalar(select(func.max(HerdInventory.import_timestamp)))


def _fiscal_year_options_for_farms(db: Session, farms: list[str]) -> list[int]:
    return sorted(
        {
            int(value)
            for value in db.scalars(
                select(CowEvent.fiscal_year)
                .where(CowEvent.fiscal_year.isnot(None))
                .where(CowEvent.farm.in_(farms))
                .distinct()
            ).all()
            if value is not None
        },
        reverse=True,
    )


def _accrual_bounds_for_farms(
    db: Session, farms: list[str], baselines: list[StockOpeningBaseline]
) -> tuple[dt.date, dt.date]:
    bounds_min = min(_month_start(b.month_start) for b in baselines)
    bounds_max = dt.date.today().replace(day=1)

    latest_event = db.scalar(
        select(func.max(CowEvent.event_date)).where(CowEvent.farm.in_(farms))
    )
    latest_birth = db.scalar(select(func.max(HerdBirth.bdat)).where(HerdBirth.farm.in_(farms)))
    for candidate in (latest_event, latest_birth):
        if candidate is not None:
            candidate_month = _month_start(candidate)
            if candidate_month > bounds_max:
                bounds_max = candidate_month
    return bounds_min, bounds_max


def _snapshot_from_row(snapshot: StockAccrualSnapshot) -> dict[str, Any]:
    sales = dict(_ZERO_SALES)
    for reason, count in (snapshot.sales or {}).items():
        if reason in sales:
            sales[reason] = int(count)
    month_start = snapshot.month_start
    return {
        "month_start": month_start.isoformat(),
        "event_month": month_start.strftime("%b-%y"),
        "opening": int(snapshot.opening_count),
        "sales": sales,
        "dairy_destinations": {
            str(dest): int(count)
            for dest, count in (snapshot.dairy_destinations or {}).items()
        },
        "sales_total": int(snapshot.sales_total),
        "deaths": int(snapshot.deaths),
        "births": int(snapshot.births),
        "calvings": int(snapshot.calvings),
        "purchases": int(snapshot.purchases),
        "turned_12": int(snapshot.turned_12 or 0),
        "closing": int(snapshot.closing_count),
        "warning": bool(snapshot.warning),
    }


def _snapshot_from_farm_month(
    *,
    anchor_ts: dt.datetime,
    farm: str,
    stock_group: str,
    row: dict[str, Any],
) -> StockAccrualSnapshot:
    sales = {reason: int(row["sales"].get(reason, 0)) for reason in ACCRUAL_SALES_REASONS}
    return StockAccrualSnapshot(
        anchor_import_timestamp=anchor_ts,
        farm=farm,
        stock_group=stock_group,
        month_start=dt.date.fromisoformat(row["month_start"]),
        opening_count=int(row["opening"]),
        sales=sales,
        dairy_destinations={
            str(dest): int(count)
            for dest, count in (row.get("dairy_destinations") or {}).items()
        },
        sales_total=int(row["sales_total"]),
        deaths=int(row["deaths"]),
        births=int(row["births"]),
        calvings=int(row["calvings"]),
        purchases=int(row["purchases"]),
        turned_12=int(row.get("turned_12") or 0),
        closing_count=int(row["closing"]),
        warning=bool(row["warning"]),
    )


def _accrual_snapshot_has_data(db: Session, anchor_ts: dt.datetime) -> bool:
    try:
        return (
            db.scalar(
                select(func.count())
                .select_from(StockAccrualSnapshot)
                .where(StockAccrualSnapshot.anchor_import_timestamp == anchor_ts)
            )
            or 0
        ) > 0
    except Exception:
        db.rollback()
        return False


def _farm_rows_from_snapshots(
    db: Session,
    *,
    anchor_ts: dt.datetime,
    farm: str,
    stock_group: str,
    month_from: dt.date,
    month_to: dt.date,
) -> list[dict[str, Any]]:
    snapshots = db.scalars(
        select(StockAccrualSnapshot)
        .where(StockAccrualSnapshot.anchor_import_timestamp == anchor_ts)
        .where(StockAccrualSnapshot.farm == farm)
        .where(StockAccrualSnapshot.stock_group == stock_group)
        .where(StockAccrualSnapshot.month_start >= month_from)
        .where(StockAccrualSnapshot.month_start <= month_to)
        .order_by(StockAccrualSnapshot.month_start.asc())
    ).all()
    return [_snapshot_from_row(snapshot) for snapshot in snapshots]


def _store_accrual_logic_version(db: Session) -> None:
    row = db.scalar(select(AppSetting).where(AppSetting.key == ACCRUAL_LOGIC_SETTING))
    if row is None:
        db.add(AppSetting(key=ACCRUAL_LOGIC_SETTING, value=ACCRUAL_LOGIC_VERSION))
    else:
        row.value = ACCRUAL_LOGIC_VERSION
    db.flush()


def _saved_accrual_logic_version(db: Session) -> str | None:
    row = db.scalar(select(AppSetting).where(AppSetting.key == ACCRUAL_LOGIC_SETTING))
    if row is None or not (row.value or "").strip():
        return None
    return str(row.value)


def _ensure_accrual_logic_version(db: Session) -> None:
    """Rebuild snapshots when the accrual rules change.

    The herd import and the Update button call this. Opening the page does not.
    """
    if _saved_accrual_logic_version(db) == ACCRUAL_LOGIC_VERSION:
        return
    rebuild_stock_purchases(db)
    rebuild_stock_accrual_snapshots(db)


def rebuild_stock_accrual_snapshots(db: Session) -> dict[str, Any]:
    """Recompute openings from current inventory, then persist accrual rows.

    Called on every herd import, including repeat runs of fetch-one-drive-data
    on the same day. There is no once-a-day skip.
    """
    wait_for_stock_rebuild(db)
    ensure_stock_purchases(db)
    anchor_ts = _accrual_anchor_ts(db)
    # Farm history has to be saved before openings are reverse-rolled, or the
    # first rebuild counts a corrected freshening on the old farm and still
    # opens from the uncorrected recount.
    record_bname_transfers(
        db,
        import_day=anchor_ts.date() if anchor_ts is not None else None,
    )
    ensure_stock_opening_baselines(db)

    if anchor_ts is None:
        db.execute(delete(StockAccrualSnapshot))
        db.flush()
        pages = save_stock_accrual_pages(db)
        _store_accrual_logic_version(db)
        return {
            "anchor_import_timestamp": None,
            "rows_written": 0,
            "pages_saved": pages,
        }

    farms = list(HERD_FARM_OPTIONS)
    bounds_max = dt.date.today().replace(day=1)
    latest_event = db.scalar(select(func.max(CowEvent.event_date)))
    latest_birth = db.scalar(select(func.max(HerdBirth.bdat)))
    for candidate in (latest_event, latest_birth):
        if candidate is not None:
            candidate_month = _month_start(candidate)
            if candidate_month > bounds_max:
                bounds_max = candidate_month

    rows_written = 0
    months_frozen = 0
    events_by_etag: dict[str, dict[str, dt.date | None]] | None = None
    for farm in farms:
        for stock_group in STOCK_GROUP_OPTIONS:
            baseline = _get_baseline(db, farm, stock_group)
            if baseline is None:
                db.execute(
                    delete(StockAccrualSnapshot).where(
                        StockAccrualSnapshot.farm == farm,
                        StockAccrualSnapshot.stock_group == stock_group,
                    )
                )
                db.flush()
                continue
            baseline_month = _month_start(baseline.month_start)
            farm_rows = _compute_farm_rows(
                db,
                farm=farm,
                stock_group=stock_group,
                display_from=baseline_month,
                display_to=bounds_max,
            )
            db.execute(
                delete(StockAccrualSnapshot).where(
                    StockAccrualSnapshot.farm == farm,
                    StockAccrualSnapshot.stock_group == stock_group,
                )
            )
            for row in farm_rows:
                db.add(
                    _snapshot_from_farm_month(
                        anchor_ts=anchor_ts,
                        farm=farm,
                        stock_group=stock_group,
                        row=row,
                    )
                )
                rows_written += 1
            db.flush()
            if _freeze_needed(db, farm, stock_group):
                if events_by_etag is None:
                    events_by_etag = _event_farms_by_etag(db)
                months_frozen += _freeze_farm_group(
                    db,
                    farm=farm,
                    stock_group=stock_group,
                    farm_rows=farm_rows,
                    events_by_etag=events_by_etag,
                )
            db.expire_all()
            gc.collect()

    db.execute(
        delete(StockAccrualSnapshot).where(
            StockAccrualSnapshot.anchor_import_timestamp != anchor_ts
        )
    )
    db.flush()
    gc.collect()
    refreeze = _refreeze_december_once(db, anchor_ts)
    pages = save_stock_accrual_pages(db)
    _store_accrual_logic_version(db)
    return {
        "anchor_import_timestamp": anchor_ts.isoformat(timespec="seconds"),
        "rows_written": rows_written,
        "months_frozen": months_frozen,
        "refreeze": refreeze,
        "pages_saved": pages,
    }


def _freeze_needed(db: Session, farm: str, stock_group: str) -> bool:
    """A pending or backfill-needed freeze exists for this farm and group."""
    unfilled = db.scalar(
        select(func.count())
        .select_from(StockAccrualFreeze)
        .where(StockAccrualFreeze.farm == farm)
        .where(StockAccrualFreeze.stock_group == stock_group)
        .where(StockAccrualFreeze.frozen_at.is_(None))
    )
    if unfilled:
        return True
    counted = db.scalar(
        select(func.count())
        .select_from(StockDcompCount)
        .where(StockDcompCount.farm == farm)
        .where(StockDcompCount.stock_group == stock_group)
    ) or 0
    frozen = db.scalar(
        select(func.count())
        .select_from(StockAccrualFreeze)
        .where(StockAccrualFreeze.farm == farm)
        .where(StockAccrualFreeze.stock_group == stock_group)
    ) or 0
    return counted > frozen


def capture_stock_dcomp(db: Session, farms: list[str], inventory_date: dt.date) -> int:
    """Save the 1st-of-month inventory count and ask for that month end to be frozen.

    The first file dated the 1st wins; a later file the same day changes
    nothing. month_start is the inventory file's own month. The report shows
    that count on the previous month, the month that just closed, and the
    accrual rebuild later in the same import freezes that month.
    """
    if inventory_date.day != 1 or not farms:
        return 0
    wait_for_stock_rebuild(db)
    month = inventory_date.replace(day=1)
    closed = _previous_month(month)
    captured_at = dt.datetime.now(dt.timezone.utc)
    written = 0
    for farm in farms:
        for stock_group in STOCK_GROUP_OPTIONS:
            existing = db.scalar(
                select(StockDcompCount).where(
                    StockDcompCount.farm == farm,
                    StockDcompCount.stock_group == stock_group,
                    StockDcompCount.month_start == month,
                )
            )
            if existing is not None:
                continue
            count = _inventory_count(db, farm, stock_group, on_date=inventory_date)
            db.add(
                StockDcompCount(
                    farm=farm,
                    stock_group=stock_group,
                    month_start=month,
                    animal_count=count,
                    captured_at=captured_at,
                )
            )
            freeze = db.scalar(
                select(StockAccrualFreeze).where(
                    StockAccrualFreeze.farm == farm,
                    StockAccrualFreeze.stock_group == stock_group,
                    StockAccrualFreeze.month_start == closed,
                )
            )
            if freeze is None:
                db.add(
                    StockAccrualFreeze(
                        farm=farm,
                        stock_group=stock_group,
                        month_start=closed,
                        status=FREEZE_PENDING,
                        adjustment=0,
                        requested_at=captured_at,
                    )
                )
            written += 1
    return written


def _attach_dcomp(
    db: Session,
    *,
    farms: list[str],
    stock_group: str,
    rows: list[dict[str, Any]],
) -> None:
    """Put the 1st-of-month inventory on the month that just closed.

    A count taken on 1 Dec 2026 sits on the Nov-26 row, beside that month end.
    A farm with no saved count for the following 1st leaves the cell blank.
    """
    if not rows or not farms:
        return
    months = [dt.date.fromisoformat(row["month_start"]) for row in rows]
    inventory_months = [_following_month(month) for month in months]
    saved = db.execute(
        select(
            StockDcompCount.farm,
            StockDcompCount.month_start,
            StockDcompCount.animal_count,
        )
        .where(StockDcompCount.farm.in_(farms))
        .where(StockDcompCount.stock_group == stock_group)
        .where(StockDcompCount.month_start.in_(inventory_months))
    ).all()
    by_farm_month = {
        (str(farm), month): int(count) for farm, month, count in saved
    }
    for row in rows:
        month = dt.date.fromisoformat(row["month_start"])
        inventory_month = _following_month(month)
        if any((farm, inventory_month) not in by_farm_month for farm in farms):
            row["dcomp"] = None
            row["frozen_dcomp"] = None
            continue
        row["dcomp"] = sum(by_farm_month[(farm, inventory_month)] for farm in farms)
        row["frozen_dcomp"] = row["dcomp"] if row.get("frozen") else None


def _empty_report(stock_group: str, fiscal_year: int | None) -> dict[str, Any]:
    return {
        "rows": [],
        "sales_reasons": list(ACCRUAL_SALES_REASONS),
        "stock_group": stock_group,
        "date_bounds": None,
        "fiscal_year_options": [],
        "selected_fiscal_year": fiscal_year,
        "from_snapshot": False,
    }


def _farm_page_rows(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    events_by_etag: dict[str, dict[str, dt.date | None]],
) -> list[dict[str, Any]]:
    """Full saved history for one farm, including freezes, late animals, and purchase sources."""
    baseline = _get_baseline(db, farm, stock_group)
    if baseline is None:
        return []
    anchor_ts = _accrual_anchor_ts(db)
    use_snapshot = anchor_ts is not None and _accrual_snapshot_has_data(db, anchor_ts)
    display_to = dt.date.today().replace(day=1)
    latest_event = db.scalar(select(func.max(CowEvent.event_date)))
    latest_birth = db.scalar(select(func.max(HerdBirth.bdat)))
    for candidate in (latest_event, latest_birth):
        if candidate is not None and _month_start(candidate) > display_to:
            display_to = _month_start(candidate)
    freezes = _load_freezes(db, [farm], stock_group).get(farm, {})
    load_from = _month_start(baseline.month_start)
    if use_snapshot:
        try:
            rows = _farm_rows_from_snapshots(
                db,
                anchor_ts=anchor_ts,
                farm=farm,
                stock_group=stock_group,
                month_from=load_from,
                month_to=display_to,
            )
        except Exception:
            logger.exception("Saved accrual snapshots could not be read for %s %s", farm, stock_group)
            rows = _compute_farm_rows(
                db,
                farm=farm,
                stock_group=stock_group,
                display_from=load_from,
                display_to=display_to,
            )
    else:
        rows = _compute_farm_rows(
            db,
            farm=farm,
            stock_group=stock_group,
            display_from=load_from,
            display_to=display_to,
        )
    _attach_purchase_sources(
        db,
        farms=[farm],
        stock_group=stock_group,
        rows=rows,
        month_from=load_from,
        month_to=_last_day_of_month(display_to),
        events=events_by_etag,
    )
    rows = _apply_month_end_freezes(
        db,
        farm=farm,
        stock_group=stock_group,
        rows=rows,
        freezes=freezes,
        events_by_etag=events_by_etag,
    )
    _attach_dcomp(db, farms=[farm], stock_group=stock_group, rows=rows)
    return rows


def save_stock_accrual_pages(db: Session) -> int:
    """Save the rows the Stock Accruals page reads, for every farm and stock group."""
    events_by_etag = _event_farms_by_etag(db)
    saved_at = dt.datetime.now(dt.timezone.utc)
    written = 0
    for farm in HERD_FARM_OPTIONS:
        for stock_group in STOCK_GROUP_OPTIONS:
            rows = _farm_page_rows(
                db,
                farm=farm,
                stock_group=stock_group,
                events_by_etag=events_by_etag,
            )
            existing = db.scalar(
                select(StockAccrualPage).where(
                    StockAccrualPage.farm == farm,
                    StockAccrualPage.stock_group == stock_group,
                )
            )
            if existing is None:
                db.add(
                    StockAccrualPage(
                        farm=farm,
                        stock_group=stock_group,
                        rows=rows,
                        logic_version=ACCRUAL_LOGIC_VERSION,
                        saved_at=saved_at,
                    )
                )
            else:
                existing.rows = rows
                existing.logic_version = ACCRUAL_LOGIC_VERSION
                existing.saved_at = saved_at
            written += 1
            db.flush()
    return written


def _saved_page_rows(db: Session, farms: list[str], stock_group: str) -> tuple[list[list[dict[str, Any]]], dt.datetime | None, str | None]:
    pages = list(
        db.scalars(
            select(StockAccrualPage).where(
                StockAccrualPage.farm.in_(farms),
                StockAccrualPage.stock_group == stock_group,
            )
        ).all()
    )
    by_farm = {page.farm: page for page in pages}
    per_farm: list[list[dict[str, Any]]] = []
    saved_at: dt.datetime | None = None
    logic_version: str | None = None
    for farm in farms:
        page = by_farm.get(farm)
        if page is None:
            continue
        rows = page.rows if isinstance(page.rows, list) else []
        per_farm.append([dict(row) for row in rows if isinstance(row, dict)])
        if page.saved_at is not None and (saved_at is None or page.saved_at > saved_at):
            saved_at = page.saved_at
        logic_version = page.logic_version
    return per_farm, saved_at, logic_version


def build_stock_accruals_report(
    db: Session,
    *,
    farms: list[str] | None = None,
    stock_group: str | None = None,
    month_from: dt.date | None = None,
    month_to: dt.date | None = None,
    fiscal_year: int | None = None,
) -> dict[str, Any]:
    """Read the saved Stock Accruals rows. Opening the page does not rebuild them."""
    selected_farms = normalize_farms(farms)
    group = normalize_stock_group(stock_group)

    if not selected_farms:
        return _empty_report(group, fiscal_year)

    baselines = list(
        db.scalars(
            select(StockOpeningBaseline).where(
                StockOpeningBaseline.farm.in_(selected_farms),
                StockOpeningBaseline.stock_group == group,
            )
        ).all()
    )
    if not baselines:
        report = _empty_report(group, fiscal_year)
        report["updated_at"] = None
        report["logic_current"] = _saved_accrual_logic_version(db) == ACCRUAL_LOGIC_VERSION
        return report

    fiscal_year_options = _fiscal_year_options_for_farms(db, selected_farms)
    bounds_min, bounds_max = _accrual_bounds_for_farms(db, selected_farms, baselines)

    if fiscal_year is not None:
        slider_min, slider_max = _fiscal_year_calendar_bounds(fiscal_year)
        slider_min = _month_start(slider_min)
        slider_max = _month_start(slider_max)
    else:
        slider_min, slider_max = bounds_min, bounds_max

    effective_from = month_from if month_from is not None else slider_min
    effective_to = month_to if month_to is not None else slider_max
    effective_from = max(_month_start(effective_from), slider_min, bounds_min)
    effective_to = min(_month_start(effective_to), slider_max, bounds_max)
    if effective_from > effective_to:
        effective_from, effective_to = effective_to, effective_from

    per_farm, saved_at, saved_version = _saved_page_rows(db, selected_farms, group)
    filtered: list[list[dict[str, Any]]] = []
    for rows in per_farm:
        filtered.append(
            [
                row
                for row in rows
                if effective_from
                <= dt.date.fromisoformat(str(row["month_start"]))
                <= effective_to
            ]
        )
    rows = _merge_farm_rows(filtered) if filtered else []
    if rows:
        _attach_dcomp(db, farms=selected_farms, stock_group=group, rows=rows)

    saved_logic = saved_version or _saved_accrual_logic_version(db)
    return {
        "rows": rows,
        "sales_reasons": list(ACCRUAL_SALES_REASONS),
        "stock_group": group,
        "date_bounds": {
            "min": max(slider_min, bounds_min).isoformat(),
            "max": _last_day_of_month(min(slider_max, bounds_max)).isoformat(),
        },
        "fiscal_year_options": fiscal_year_options,
        "selected_fiscal_year": fiscal_year,
        "from_snapshot": bool(per_farm),
        "updated_at": saved_at.isoformat(timespec="minutes") if saved_at else None,
        "logic_current": saved_logic == ACCRUAL_LOGIC_VERSION,
        "saved_logic_version": saved_logic,
    }


def _utc(value: dt.datetime) -> dt.datetime:
    """SQLite hands datetimes back without their time zone."""
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def _update_state(row: StockAccrualUpdate | None, *, rebuilding: bool | None) -> dict[str, Any]:
    state: dict[str, Any] = {"running": False, "started_at": None, "finished_at": None, "error": None}
    if row is None:
        return state
    state["started_at"] = _utc(row.started_at).isoformat(timespec="seconds")
    if row.finished_at is not None:
        state["finished_at"] = _utc(row.finished_at).isoformat(timespec="seconds")
        state["error"] = row.error
        return state
    age = dt.datetime.now(dt.timezone.utc) - _utc(row.started_at)
    state["running"] = age < _UPDATE_LIMIT and (
        age < _UPDATE_START_GRACE or rebuilding is not False
    )
    if not state["running"]:
        state["error"] = _UPDATE_STOPPED
    return state


def _current_update_state(db: Session) -> dict[str, Any]:
    # The lock first: a rebuild saves its end before it lets go of the lock, so
    # one that ends between the two reads is seen as finished, not as stopped.
    rebuilding = stock_rebuild_in_progress(db)
    newest = db.scalar(select(StockAccrualUpdate).order_by(StockAccrualUpdate.id.desc()).limit(1))
    return _update_state(newest, rebuilding=rebuilding)


def stock_accrual_update_status() -> dict[str, Any]:
    with get_session() as db:
        return _current_update_state(db)


def start_stock_accrual_update() -> tuple[bool, dict[str, Any]]:
    """Start one background rebuild. A click while one runs joins it, whichever web worker answers."""
    with _UPDATE_LOCK, get_session() as db:
        claim_stock_update(db)
        state = _current_update_state(db)
        if state["running"]:
            return False, state
        row = StockAccrualUpdate(started_at=dt.datetime.now(dt.timezone.utc))
        db.add(row)
        db.flush()
        update_id = int(row.id)
        state = _update_state(row, rebuilding=True)
    threading.Thread(
        target=_run_stock_accrual_update, args=(update_id,), name="stock-accrual-update", daemon=True
    ).start()
    return True, state


def finish_stock_accrual_update(db: Session, update_id: int, error: str | None = None) -> None:
    """Record how an update ended. The first record stands."""
    db.execute(
        update(StockAccrualUpdate)
        .where(StockAccrualUpdate.id == update_id)
        .where(StockAccrualUpdate.finished_at.is_(None))
        .values(finished_at=dt.datetime.now(dt.timezone.utc), error=error)
    )


def _run_stock_accrual_update(update_id: int) -> None:
    """Rebuild in a child process so the web worker can keep answering.

    The child records its own end, because this worker may be replaced first.
    This records only what the child could not, such as being killed.
    """
    error = None
    script = Path(__file__).resolve().parents[1] / "scripts" / "rebuild_stock_accruals.py"
    try:
        completed = subprocess.run(
            [sys.executable, str(script), "--update-id", str(update_id)],
            cwd=str(script.parents[1]),
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=_UPDATE_LIMIT.total_seconds(),
            check=False,
        )
        output = f"{completed.stdout or ''}{completed.stderr or ''}".strip()
        if completed.returncode != 0:
            error = f"Rebuild process ended with code {completed.returncode}"
            logger.error("Stock Accruals update failed: %s", output[-4000:] or error)
        else:
            logger.info("Stock Accruals update finished: %s", output[-4000:])
    except Exception as exc:
        logger.exception("Stock Accruals update failed")
        error = str(exc)
    if error:
        with get_session() as db:
            finish_stock_accrual_update(db, update_id, error)


def refresh_stock_accruals_after_herd_import(db: Session) -> dict[str, Any]:
    """Save Stock Accruals after a herd import, rebuilding when the logic version changed."""
    if _saved_accrual_logic_version(db) != ACCRUAL_LOGIC_VERSION:
        rebuild_stock_purchases(db)
    return rebuild_stock_accrual_snapshots(db)
