"""Save and download the animals behind a month-end DComp count.

The live herd file is replaced on every import. These rows stay, so a closed
month's Frozen DComp figure can still name the animals that made that count.
month_start is the inventory file's own month, the same key as stock_dcomp_counts.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from services.database import (
    STOCK_GROUP_CATEGORY,
    STOCK_GROUP_DAIRY_BULL,
    STOCK_GROUP_OPTIONS,
    STOCK_GROUP_YOUNGSTOCK,
    STOCK_GROUP_YOUNGSTOCK_0_12,
    STOCK_GROUP_YOUNGSTOCK_12_PLUS,
    AppSetting,
    HerdInventory,
    StockAccrualFreeze,
    StockDcompAnimal,
    StockDcompCopy,
    StockDcompCount,
)
from services.farms import HERD_FARM_OPTIONS
from services.herd_import_utils import split_dataframe_by_bname
from services.inventory_processor import load_inventory_csv, process_inventory_file

logger = logging.getLogger(__name__)

DECEMBER_CLOSED_MONTH = dt.date(2026, 12, 1)
DECEMBER_INVENTORY_MONTH = dt.date(2027, 1, 1)
DECEMBER_COPY_SETTING = "stock_dcomp_animals.december"

CSV_COLUMNS = (
    "farm",
    "ear_tag",
    "cow_id",
    "stock_group",
    "birth_date",
    "lactation",
    "sex",
    "pen",
    "bname",
)
_BROWSER_COPY_SUFFIX = re.compile(r"\s*\(\d+\)\s*$")
_INVENTORY_NAME = re.compile(r"^([A-Z]{3})INV$", re.IGNORECASE)
STOCK_GROUP_LABELS = {
    "cows": "Cows",
    "youngstock": "Youngstock",
    "ys_0_12": "Youngstock 0-12",
    "ys_12_plus": "Youngstock 12+",
    "beef": "Beef",
    "dairy_bull": "Dairy bulls",
}
_FILLED_FREEZE = ("frozen", "backfilled")


def _completed_months(born: dt.date, on: dt.date) -> int:
    """Whole months completed from born to on. The 12-month birthday counts as 12."""
    months = (on.year - born.year) * 12 + (on.month - born.month)
    if on.day < born.day:
        months -= 1
    return months


def _as_utc(value: dt.datetime | None) -> dt.datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def _following_month(value: dt.date) -> dt.date:
    month = value.replace(day=1)
    if month.month == 12:
        return dt.date(month.year + 1, 1, 1)
    return dt.date(month.year, month.month + 1, 1)


def _december_setting(farm: str) -> str:
    return f"{DECEMBER_COPY_SETTING}.{farm}"


def _age_on(row: Any, on_date: dt.date) -> int:
    if row.bdat is not None:
        return _completed_months(row.bdat, on_date)
    if row.months_old is not None:
        return int(row.months_old)
    return 12


def _animals_in_group(rows: list[Any], stock_group: str, on_date: dt.date) -> list[Any]:
    if stock_group in (STOCK_GROUP_YOUNGSTOCK_0_12, STOCK_GROUP_YOUNGSTOCK_12_PLUS):
        chosen: list[Any] = []
        for row in rows:
            if row.category != "Youngstock" or row.gender != "Female":
                continue
            under_12 = _age_on(row, on_date) < 12
            if stock_group == STOCK_GROUP_YOUNGSTOCK_0_12 and under_12:
                chosen.append(row)
            elif stock_group == STOCK_GROUP_YOUNGSTOCK_12_PLUS and not under_12:
                chosen.append(row)
        return chosen
    if stock_group == STOCK_GROUP_DAIRY_BULL:
        return [
            row
            for row in rows
            if row.category == "Youngstock" and row.gender == "Male"
        ]
    category = STOCK_GROUP_CATEGORY[stock_group]
    chosen = [row for row in rows if row.category == category]
    if stock_group == STOCK_GROUP_YOUNGSTOCK:
        chosen = [row for row in chosen if row.gender != "Male"]
    return chosen


def inventory_animals(
    db: Session,
    farm: str,
    stock_group: str,
    on_date: dt.date,
) -> list[HerdInventory]:
    """Animals the DComp count uses for this farm and stock group."""
    rows = list(
        db.scalars(select(HerdInventory).where(HerdInventory.farm == farm)).all()
    )
    return _animals_in_group(rows, stock_group, on_date)


def copy_exists(db: Session, farm: str, stock_group: str, inventory_month: dt.date) -> bool:
    found = db.scalar(
        select(StockDcompCopy.id).where(
            StockDcompCopy.farm == farm,
            StockDcompCopy.stock_group == stock_group,
            StockDcompCopy.month_start == inventory_month,
        )
    )
    return found is not None


def farms_missing_fillable_dcomp_copy(db: Session) -> list[str]:
    """Farms whose frozen December DComp copy is still missing and a file could fill.

    November is left out: no file kept now can fill that month.
    """
    missing: list[str] = []
    for farm in HERD_FARM_OPTIONS:
        counts = _december_counts(db, farm)
        if not counts:
            continue
        frozen = db.scalar(
            select(StockAccrualFreeze.id).where(
                StockAccrualFreeze.farm == farm,
                StockAccrualFreeze.month_start == DECEMBER_CLOSED_MONTH,
                StockAccrualFreeze.status.in_(_FILLED_FREEZE),
            )
        )
        if frozen is None:
            continue
        if any(
            not copy_exists(db, farm, stock_group, DECEMBER_INVENTORY_MONTH)
            for stock_group in counts
        ):
            missing.append(farm)
    return missing


def farms_have_dcomp_copy(
    db: Session,
    farms: list[str],
    stock_group: str,
    closed_month: dt.date,
) -> bool:
    """True when every selected farm has a saved copy for this closed month."""
    if not farms:
        return False
    inventory_month = _following_month(closed_month)
    for farm in farms:
        if not copy_exists(db, farm, stock_group, inventory_month):
            return False
    return True


def _write_copy(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    inventory_month: dt.date,
    animals: list[Any],
) -> None:
    saved_at = dt.datetime.now(dt.timezone.utc)
    db.add(
        StockDcompCopy(
            farm=farm,
            stock_group=stock_group,
            month_start=inventory_month,
            animal_count=len(animals),
            saved_at=saved_at,
        )
    )
    for animal in animals:
        db.add(
            StockDcompAnimal(
                farm=farm,
                stock_group=stock_group,
                month_start=inventory_month,
                etag=animal.etag,
                cow_id=animal.cow_id,
                bdat=animal.bdat,
                lact=animal.lact,
                sex=getattr(animal, "sex", None) or animal.gender,
                pen=animal.pen,
                bname=getattr(animal, "bname", None),
            )
        )
    db.flush()


def save_dcomp_animals(
    db: Session,
    *,
    farm: str,
    stock_group: str,
    inventory_month: dt.date,
    expected_count: int,
    on_date: dt.date,
) -> bool:
    """Save the animals behind one DComp count. An existing copy is left unchanged."""
    if copy_exists(db, farm, stock_group, inventory_month):
        return False
    animals = inventory_animals(db, farm, stock_group, on_date)
    if len(animals) != expected_count:
        logger.warning(
            "DComp animals not saved for %s %s %s: count is %s, inventory has %s",
            farm,
            stock_group,
            inventory_month.isoformat(),
            expected_count,
            len(animals),
        )
        return False
    _write_copy(
        db,
        farm=farm,
        stock_group=stock_group,
        inventory_month=inventory_month,
        animals=animals,
    )
    return True


def _farm_inventory_imported_at(db: Session, farm: str) -> dt.datetime | None:
    return db.scalar(
        select(func.max(HerdInventory.import_timestamp)).where(HerdInventory.farm == farm)
    )


def _december_counts(db: Session, farm: str) -> dict[str, StockDcompCount]:
    rows = list(
        db.scalars(
            select(StockDcompCount).where(
                StockDcompCount.farm == farm,
                StockDcompCount.month_start == DECEMBER_INVENTORY_MONTH,
            )
        ).all()
    )
    return {row.stock_group: row for row in rows}


def _save_december_farm(db: Session, farm: str) -> str:
    """Save December's copy for one farm, or say why nothing was saved.

    Returns saved, moved_on, mismatch, missing_inventory, or already_saved.
    """
    counts = _december_counts(db, farm)
    if not counts:
        return "no_count"
    existing = [
        group
        for group in STOCK_GROUP_OPTIONS
        if copy_exists(db, farm, group, DECEMBER_INVENTORY_MONTH)
    ]
    if existing and len(existing) == len(STOCK_GROUP_OPTIONS):
        return "already_saved"
    if existing:
        logger.warning(
            "December DComp animals not saved for %s: a partial copy is already stored",
            farm,
        )
        return "partial"
    has_inventory = db.scalar(
        select(HerdInventory.id).where(HerdInventory.farm == farm).limit(1)
    )
    if has_inventory is None:
        logger.warning(
            "December DComp animals not saved for %s: no inventory is held",
            farm,
        )
        return "missing_inventory"
    imported_at = _as_utc(_farm_inventory_imported_at(db, farm))
    captured_at = min(
        (_as_utc(row.captured_at) for row in counts.values() if row.captured_at is not None),
        default=None,
    )
    if imported_at is not None and captured_at is not None and imported_at > captured_at:
        logger.warning(
            "December DComp animals not saved for %s: inventory imported at %s, after the December count at %s",
            farm,
            imported_at.isoformat(timespec="seconds"),
            captured_at.isoformat(timespec="seconds"),
        )
        return "moved_on"
    planned: list[tuple[str, int, list[HerdInventory]]] = []
    for stock_group in STOCK_GROUP_OPTIONS:
        saved = counts.get(stock_group)
        if saved is None:
            logger.warning(
                "December DComp animals not saved for %s: no saved count for %s",
                farm,
                stock_group,
            )
            return "mismatch"
        animals = inventory_animals(db, farm, stock_group, DECEMBER_INVENTORY_MONTH)
        if len(animals) != int(saved.animal_count):
            logger.warning(
                "December DComp animals not saved for %s: %s count is %s, inventory now has %s",
                farm,
                stock_group,
                saved.animal_count,
                len(animals),
            )
            return "mismatch"
        planned.append((stock_group, int(saved.animal_count), animals))
    for stock_group, expected_count, _animals in planned:
        save_dcomp_animals(
            db,
            farm=farm,
            stock_group=stock_group,
            inventory_month=DECEMBER_INVENTORY_MONTH,
            expected_count=expected_count,
            on_date=DECEMBER_INVENTORY_MONTH,
        )
    logger.info("December DComp animals saved for %s", farm)
    return "saved"


def save_december_dcomp_animals(db: Session) -> dict[str, list[str]]:
    """On the first rebuild after deploy, save December's animals from the held inventory.

    Each farm is tried once. If that farm's inventory has moved on, or the
    totals no longer match the saved December counts, nothing is saved for it.
    """
    result: dict[str, list[str]] = {
        "saved": [],
        "skipped": [],
        "failed": [],
    }
    recorded = set(
        db.scalars(
            select(AppSetting.key).where(AppSetting.key.startswith(DECEMBER_COPY_SETTING))
        ).all()
    )
    for farm in HERD_FARM_OPTIONS:
        if _december_setting(farm) in recorded:
            continue
        counts = _december_counts(db, farm)
        if not counts:
            continue
        try:
            with db.begin_nested():
                record = AppSetting(key=_december_setting(farm), value="started")
                db.add(record)
                db.flush()
                outcome = _save_december_farm(db, farm)
                if outcome == "missing_inventory":
                    db.delete(record)
                    db.flush()
                    result["skipped"].append(farm)
                    continue
                record.value = outcome
        except Exception:
            logger.exception("December DComp animals failed for %s", farm)
            result["failed"].append(farm)
            continue
        if outcome == "saved":
            result["saved"].append(farm)
        else:
            result["skipped"].append(farm)
    return result


def farm_from_inventory_filename(filename: str) -> str | None:
    """Farm code from ALHINV.CSV or a browser copy such as SFRINV (3).CSV."""
    stem = Path(filename or "").name
    stem = Path(stem).stem
    stem = _BROWSER_COPY_SUFFIX.sub("", stem).strip()
    match = _INVENTORY_NAME.match(stem)
    if match is None:
        return None
    farm = match.group(1).upper()
    if farm not in HERD_FARM_OPTIONS:
        return None
    return farm


def _records_from_inventory_file(file_bytes: bytes, farm: str) -> dict[str, list[Any]]:
    df = load_inventory_csv(file_bytes)
    df = process_inventory_file(df, farm)
    parts = split_dataframe_by_bname(df, source_farm=farm)
    by_farm: dict[str, list[Any]] = {}
    for target_farm, part in parts.items():
        part = part.copy()
        if part.empty:
            by_farm[target_farm] = []
            continue
        part["Farm"] = target_farm
        from services.herd_inventory_import import _dataframe_to_mappings

        mappings = _dataframe_to_mappings(part, dt.datetime.now(dt.timezone.utc))
        by_farm[target_farm] = [SimpleNamespace(**row) for row in mappings]
    return by_farm


def load_december_copy_from_inventory_file(
    db: Session,
    *,
    filename: str,
    file_bytes: bytes,
) -> dict[str, Any]:
    """Save December's missing animal copy from a 1 January inventory file.

    Live inventory is left unchanged. A farm and stock group is saved only when
    no copy exists yet and the file total equals that group's saved December
    DComp count.
    """
    farm = farm_from_inventory_filename(filename)
    if farm is None:
        raise ValueError("Use an inventory file named like ALHINV.CSV or SFRINV (3).CSV.")
    if not file_bytes:
        raise ValueError("The inventory file is empty.")
    records = _records_from_inventory_file(file_bytes, farm)
    saved: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for target_farm, rows in records.items():
        counts = _december_counts(db, target_farm)
        for stock_group in STOCK_GROUP_OPTIONS:
            animals = _animals_in_group(rows, stock_group, DECEMBER_INVENTORY_MONTH)
            file_count = len(animals)
            saved_count = counts.get(stock_group)
            expected = int(saved_count.animal_count) if saved_count is not None else None
            item = {
                "farm": target_farm,
                "stock_group": stock_group,
                "file_count": file_count,
                "dcomp_count": expected,
            }
            if copy_exists(db, target_farm, stock_group, DECEMBER_INVENTORY_MONTH):
                item["reason"] = "already_saved"
                skipped.append(item)
                continue
            if expected is None:
                item["reason"] = "no_count"
                skipped.append(item)
                continue
            if file_count != expected:
                item["reason"] = "mismatch"
                skipped.append(item)
                logger.warning(
                    "December DComp animals not loaded for %s %s: file has %s, saved count is %s",
                    target_farm,
                    stock_group,
                    file_count,
                    expected,
                )
                continue
            _write_copy(
                db,
                farm=target_farm,
                stock_group=stock_group,
                inventory_month=DECEMBER_INVENTORY_MONTH,
                animals=animals,
            )
            saved.append(item)
    return {
        "filename": Path(filename).name,
        "source_farm": farm,
        "saved": saved,
        "skipped": skipped,
        "message": _load_message(saved, skipped),
    }


def _load_message(saved: list[dict[str, Any]], skipped: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    if saved:
        names = []
        for item in saved:
            label = STOCK_GROUP_LABELS.get(item["stock_group"], item["stock_group"])
            names.append(f"{item['farm']} {label}")
        parts.append("Saved the December copy for " + ", ".join(names) + ".")
    mismatches = [item for item in skipped if item.get("reason") == "mismatch"]
    for item in mismatches:
        label = STOCK_GROUP_LABELS.get(item["stock_group"], item["stock_group"])
        parts.append(
            f"{item['farm']} {label} was not saved. The file has {item['file_count']:,} "
            f"and the December DComp count is {item['dcomp_count']:,}. "
            "Use the 1 January inventory file for that farm."
        )
    if not saved and not mismatches:
        parts.append("No December copy was saved from that file.")
    return " ".join(parts)


def _csv_lactation(value: Any) -> str:
    if value is None:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number.is_integer():
        return str(int(number))
    return str(number)


def dcomp_animals_csv(
    db: Session,
    *,
    farms: list[str],
    stock_group: str,
    closed_month: dt.date,
) -> str | None:
    """CSV of the saved animals, or None when any selected farm has no copy."""
    if not farms_have_dcomp_copy(db, farms, stock_group, closed_month):
        return None
    inventory_month = _following_month(closed_month)
    rows = list(
        db.scalars(
            select(StockDcompAnimal)
            .where(StockDcompAnimal.farm.in_(farms))
            .where(StockDcompAnimal.stock_group == stock_group)
            .where(StockDcompAnimal.month_start == inventory_month)
            .order_by(
                StockDcompAnimal.farm,
                StockDcompAnimal.etag,
                StockDcompAnimal.cow_id,
            )
        ).all()
    )
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow(
            [
                row.farm or "",
                row.etag or "",
                row.cow_id or "",
                row.stock_group or "",
                row.bdat.isoformat() if row.bdat else "",
                _csv_lactation(row.lact),
                row.sex or "",
                row.pen or "",
                row.bname or "",
            ]
        )
    return buffer.getvalue()
