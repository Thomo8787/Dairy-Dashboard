"""Monthly stock movement report for Stock Inventory accruals."""

from __future__ import annotations

import datetime as dt
import gc
from typing import Any

from sqlalchemy import and_, case, delete, extract, func, literal, or_, select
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
    StockAccrualSnapshot,
    StockDcompCount,
    StockOpeningBaseline,
    StockPurchaseAnimal,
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
from services.stock_group import normalize_stock_group
from services.stock_purchase_derivation import (
    ensure_stock_purchases,
    rebuild_stock_purchases,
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
ACCRUAL_LOGIC_VERSION = "youngstock-age-on-1st-v8"
DAIRY_DEST_OTHER = "Other"
OUTSIDE_PURCHASE = "OUTSIDE"
ACCRUAL_LOGIC_SETTING = "stock_accruals.logic_version"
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
) -> dict[tuple[int, int], dict[str, int]]:
    """Purchases by the other farm that has her ear tag, or OUTSIDE when none does.

    The stored source farm is ignored. An outside purchase is an ear tag with
    no events on any other farm's DairyComp event file. The rows are the same
    animals the Purchases count uses, including the youngstock age bands.
    """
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
    events = _event_farms_by_etag(db)
    pivot: dict[tuple[int, int], dict[str, int]] = {}
    for purchase_farm, etag, arrived, born in purchases:
        if arrived is None or not _purchase_in_age_band(stock_group, arrived, born):
            continue
        source = _purchase_source_heading(
            str(purchase_farm),
            arrived,
            events.get(etag_key(etag), {}),
        )
        bucket = pivot.setdefault((arrived.year, arrived.month), {})
        bucket[source] = bucket.get(source, 0) + 1
    return pivot


def _attach_purchase_sources(
    db: Session,
    *,
    farms: list[str],
    stock_group: str,
    rows: list[dict[str, Any]],
    month_from: dt.date,
    month_to: dt.date,
) -> None:
    sources = _fetch_purchase_sources_by_month(
        db,
        farms=farms,
        stock_group=stock_group,
        month_from=month_from,
        month_to=month_to,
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
    query = _join_sale_moves(
        select(
            extract("year", sale_date),
            extract("month", sale_date),
            reason_expr.label("reason"),
            func.count(),
        )
    )
    query = (
        query.where(sales_classified_event_clause())
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.farm == farm)
        .where(sale_date >= month_from)
        .where(sale_date <= month_to)
    )
    query = _apply_cow_event_stock_group(query, stock_group, sale_date)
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
    query = _join_sale_moves(
        select(
            extract("year", sale_date),
            extract("month", sale_date),
            dest_expr,
            func.count(),
        )
    )
    query = (
        query.where(sales_classified_event_clause())
        .where(~or_(ofs_sales_clause(), died_cert_clause()))
        .where(dairy_remark_clause())
        .where(_dairy_breed_clause())
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.farm == farm)
        .where(sale_date >= month_from)
        .where(sale_date <= month_to)
    )
    query = _apply_cow_event_stock_group(query, stock_group, sale_date)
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
    query = (
        select(
            extract("year", CowEvent.event_date),
            extract("month", CowEvent.event_date),
            func.count(),
        )
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.farm == farm)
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

    query = query.group_by(
        extract("year", CowEvent.event_date),
        extract("month", CowEvent.event_date),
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
    query = (
        select(
            extract("year", HerdBirth.bdat),
            extract("month", HerdBirth.bdat),
            func.count(),
        )
        .where(HerdBirth.bdat.isnot(None))
        .where(HerdBirth.farm == farm)
        .where(
            or_(
                HerdBirth.category == CATEGORY_DAIRY,
                and_(HerdBirth.category.is_(None), HerdBirth.cbrd < BEEF_CBREED_MIN),
            )
        )
        .where(func.upper(func.coalesce(HerdBirth.gndr, "")) == "F")
        .where(HerdBirth.bdat >= month_from)
        .where(HerdBirth.bdat <= month_to)
        .group_by(
            extract("year", HerdBirth.bdat),
            extract("month", HerdBirth.bdat),
        )
    )
    return {
        (int(year), int(month)): int(count)
        for year, month, count in db.execute(query).all()
        if year is not None and month is not None
    }


def _dairy_bull_birth_clause():
    return and_(
        func.upper(func.coalesce(HerdBirth.gndr, "")) == "M",
        HerdBirth.cbrd.isnot(None),
        HerdBirth.cbrd < BEEF_CBREED_MIN,
    )


def _fetch_dairy_bull_births_by_month(
    db: Session,
    *,
    farm: str,
    month_from: dt.date,
    month_to: dt.date,
) -> dict[tuple[int, int], int]:
    query = (
        select(
            extract("year", HerdBirth.bdat),
            extract("month", HerdBirth.bdat),
            func.count(),
        )
        .where(HerdBirth.bdat.isnot(None))
        .where(HerdBirth.farm == farm)
        .where(_dairy_bull_birth_clause())
        .where(HerdBirth.bdat >= month_from)
        .where(HerdBirth.bdat <= month_to)
        .group_by(
            extract("year", HerdBirth.bdat),
            extract("month", HerdBirth.bdat),
        )
    )
    return {
        (int(year), int(month)): int(count)
        for year, month, count in db.execute(query).all()
        if year is not None and month is not None
    }


def _fetch_beef_births_by_month(
    db: Session,
    *,
    farm: str,
    month_from: dt.date,
    month_to: dt.date,
) -> dict[tuple[int, int], int]:
    query = (
        select(
            extract("year", HerdBirth.bdat),
            extract("month", HerdBirth.bdat),
            func.count(),
        )
        .where(HerdBirth.bdat.isnot(None))
        .where(HerdBirth.farm == farm)
        .where(~_dairy_bull_birth_clause())
        .where(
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
            )
        )
        .where(HerdBirth.bdat >= month_from)
        .where(HerdBirth.bdat <= month_to)
        .group_by(
            extract("year", HerdBirth.bdat),
            extract("month", HerdBirth.bdat),
        )
    )
    return {
        (int(year), int(month)): int(count)
        for year, month, count in db.execute(query).all()
        if year is not None and month is not None
    }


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
    return {
        (int(year), int(month)): int(count)
        for year, month, count in rows
        if year is not None and month is not None
    }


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
        .where(CowEvent.farm == farm)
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

    counts: dict[tuple[int, int], int] = {}
    for record in animals.values():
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
        key = (counted.year, counted.month)
        counts[key] = counts.get(key, 0) + 1
    return counts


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
    min_event = db.scalar(select(func.min(CowEvent.event_date)).where(CowEvent.farm == farm))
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


def _merge_farm_rows(farm_rows: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    if not farm_rows:
        return []
    if len(farm_rows) == 1:
        return farm_rows[0]

    by_month: dict[str, dict[str, Any]] = {}
    for rows in farm_rows:
        for row in rows:
            month = row["month_start"]
            if month not in by_month:
                by_month[month] = {
                    "month_start": month,
                    "event_month": row["event_month"],
                    "opening": 0,
                    "sales": dict(_ZERO_SALES),
                    "dairy_destinations": {},
                    "sales_total": 0,
                    "deaths": 0,
                    "births": 0,
                    "calvings": 0,
                    "purchases": 0,
                    "turned_12": 0,
                    "closing": 0,
                    "warning": False,
                }
            merged = by_month[month]
            merged["opening"] += row["opening"]
            merged["sales_total"] += row["sales_total"]
            merged["deaths"] += row["deaths"]
            merged["births"] += row["births"]
            merged["calvings"] += row["calvings"]
            merged["purchases"] += row["purchases"]
            merged["turned_12"] += row.get("turned_12", 0)
            merged["closing"] += row["closing"]
            merged["warning"] = merged["warning"] or row["warning"]
            for reason in ACCRUAL_SALES_REASONS:
                merged["sales"][reason] += row["sales"].get(reason, 0)
            for dest, count in (row.get("dairy_destinations") or {}).items():
                merged["dairy_destinations"][dest] = (
                    merged["dairy_destinations"].get(dest, 0) + int(count)
                )

    return sorted(by_month.values(), key=lambda row: row["month_start"])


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


def _rows_from_snapshots(
    db: Session,
    *,
    anchor_ts: dt.datetime,
    selected_farms: list[str],
    stock_group: str,
    effective_from: dt.date,
    effective_to: dt.date,
) -> list[dict[str, Any]]:
    snapshots = db.scalars(
        select(StockAccrualSnapshot)
        .where(StockAccrualSnapshot.anchor_import_timestamp == anchor_ts)
        .where(StockAccrualSnapshot.farm.in_(selected_farms))
        .where(StockAccrualSnapshot.stock_group == stock_group)
        .where(StockAccrualSnapshot.month_start >= effective_from)
        .where(StockAccrualSnapshot.month_start <= effective_to)
        .order_by(StockAccrualSnapshot.farm.asc(), StockAccrualSnapshot.month_start.asc())
    ).all()

    by_farm: dict[str, list[dict[str, Any]]] = {farm: [] for farm in selected_farms}
    for snapshot in snapshots:
        by_farm.setdefault(snapshot.farm, []).append(_snapshot_from_row(snapshot))

    return _merge_farm_rows([by_farm[farm] for farm in selected_farms])


def _ensure_accrual_logic_version(db: Session) -> None:
    """Rebuild snapshots when the accrual rules change."""
    row = db.scalar(select(AppSetting).where(AppSetting.key == ACCRUAL_LOGIC_SETTING))
    if row is not None and row.value == ACCRUAL_LOGIC_VERSION:
        return
    rebuild_stock_purchases(db)
    rebuild_stock_accrual_snapshots(db)
    if row is None:
        db.add(AppSetting(key=ACCRUAL_LOGIC_SETTING, value=ACCRUAL_LOGIC_VERSION))
    else:
        row.value = ACCRUAL_LOGIC_VERSION
    db.flush()


def rebuild_stock_accrual_snapshots(db: Session) -> dict[str, Any]:
    """Recompute openings from current inventory, then persist accrual rows.

    Called on every herd import, including repeat runs of fetch-one-drive-data
    on the same day. There is no once-a-day skip.
    """
    ensure_stock_purchases(db)
    ensure_stock_opening_baselines(db)

    anchor_ts = _accrual_anchor_ts(db)
    if anchor_ts is None:
        db.execute(delete(StockAccrualSnapshot))
        db.flush()
        return {"anchor_import_timestamp": None, "rows_written": 0}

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
            db.expire_all()
            gc.collect()

    db.execute(
        delete(StockAccrualSnapshot).where(
            StockAccrualSnapshot.anchor_import_timestamp != anchor_ts
        )
    )
    db.flush()
    gc.collect()
    return {
        "anchor_import_timestamp": anchor_ts.isoformat(timespec="seconds"),
        "rows_written": rows_written,
    }


def capture_stock_dcomp(db: Session, farms: list[str], inventory_date: dt.date) -> int:
    """Save the 1st-of-month inventory count. A later file does not remove it.

    month_start is the inventory file's own month. The report shows that count
    on the previous month, the month that just closed.
    """
    if inventory_date.day != 1 or not farms:
        return 0
    month = inventory_date.replace(day=1)
    captured_at = dt.datetime.now(dt.timezone.utc)
    written = 0
    for farm in farms:
        for stock_group in STOCK_GROUP_OPTIONS:
            count = _inventory_count(db, farm, stock_group, on_date=inventory_date)
            existing = db.scalar(
                select(StockDcompCount).where(
                    StockDcompCount.farm == farm,
                    StockDcompCount.stock_group == stock_group,
                    StockDcompCount.month_start == month,
                )
            )
            if existing is None:
                db.add(
                    StockDcompCount(
                        farm=farm,
                        stock_group=stock_group,
                        month_start=month,
                        animal_count=count,
                        captured_at=captured_at,
                    )
                )
            else:
                existing.animal_count = count
                existing.captured_at = captured_at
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
            continue
        row["dcomp"] = sum(by_farm_month[(farm, inventory_month)] for farm in farms)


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


def build_stock_accruals_report(
    db: Session,
    *,
    farms: list[str] | None = None,
    stock_group: str | None = None,
    month_from: dt.date | None = None,
    month_to: dt.date | None = None,
    fiscal_year: int | None = None,
) -> dict[str, Any]:
    selected_farms = normalize_farms(farms)
    group = normalize_stock_group(stock_group)

    if not selected_farms:
        return _empty_report(group, fiscal_year)

    ensure_stock_purchases(db)
    _ensure_accrual_logic_version(db)

    baselines = list(
        db.scalars(
            select(StockOpeningBaseline).where(
                StockOpeningBaseline.farm.in_(selected_farms),
                StockOpeningBaseline.stock_group == group,
            )
        ).all()
    )
    if not baselines:
        return _empty_report(group, fiscal_year)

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

    anchor_ts = _accrual_anchor_ts(db)
    from_snapshot = False
    rows = None
    if anchor_ts is not None and _accrual_snapshot_has_data(db, anchor_ts):
        try:
            rows = _rows_from_snapshots(
                db,
                anchor_ts=anchor_ts,
                selected_farms=selected_farms,
                stock_group=group,
                effective_from=effective_from,
                effective_to=effective_to,
            )
            from_snapshot = True
        except Exception:
            db.rollback()
            rows = None

    if rows is None:
        per_farm = [
            _compute_farm_rows(
                db,
                farm=farm,
                stock_group=group,
                display_from=effective_from,
                display_to=effective_to,
            )
            for farm in selected_farms
        ]
        rows = _merge_farm_rows(per_farm)

    _attach_purchase_sources(
        db,
        farms=selected_farms,
        stock_group=group,
        rows=rows,
        month_from=effective_from,
        month_to=_last_day_of_month(effective_to),
    )
    _attach_dcomp(db, farms=selected_farms, stock_group=group, rows=rows)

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
        "from_snapshot": from_snapshot,
    }
