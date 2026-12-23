"""Save Feedlync feed rate, monthly usage, dry matter intake, and operator accuracy."""

from __future__ import annotations

import datetime as dt
import logging
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.orm import Session

from services.database import (
    FeedDmiRecord,
    FeedImportStatus,
    FeedOperatorLoadIngredientRecord,
    FeedOperatorLoadRecord,
    FeedOperatorRecord,
    FeedRateDayRecord,
    FeedRateRecord,
    FeedUsageRecord,
    SessionLocal,
)
from services.feedlync_api import (
    FEED_PERCENT_HISTORY_END,
    FEED_PERCENT_HISTORY_START,
    fetch_feed_rate_rows,
    fetch_dmi_rows,
    fetch_operator_accuracy_rows,
    fetch_operator_load_rows,
    fetch_reconstructed_feed_percent_days,
    fetch_usage_rows,
    month_bounds,
    previous_calendar_month,
)
from services.feedlync_auth import public_error

logger = logging.getLogger(__name__)

_UK = ZoneInfo("Europe/London")
_lock = threading.Lock()
_rate_status: dict[str, Any] = {
    "status": "idle",
    "message": "",
    "rows_imported": 0,
    "latest_import": None,
}
_usage_status: dict[str, Any] = {
    "status": "idle",
    "message": "",
    "rows_imported": 0,
    "latest_import": None,
    "month": None,
}
_operator_status: dict[str, Any] = {
    "status": "idle",
    "message": "",
    "rows_imported": 0,
    "latest_import": None,
    "month": None,
}


_dmi_status: dict[str, Any] = {
    "status": "idle",
    "message": "",
    "rows_imported": 0,
    "latest_import": None,
    "month": None,
}

def uk_today() -> dt.date:
    return dt.datetime.now(_UK).date()


def _set_status(bucket: dict[str, Any], **kwargs: Any) -> None:
    with _lock:
        bucket.update(kwargs)


# A stuck row must not block the next click forever. Operator imports do one
# Feedlync call per person, so a live job can run for a while.
_JOB_STALE_AFTER = dt.timedelta(minutes=30)
_IMPORT_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "import_feed_data.py"


def _memory_status(bucket: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        return dict(bucket)


def _public_job_status(payload: dict[str, Any]) -> dict[str, Any]:
    data = {
        "status": payload.get("status") or "idle",
        "message": payload.get("message") or "",
        "rows_imported": int(payload.get("rows_imported") or 0),
        "latest_import": payload.get("latest_import"),
    }
    if "month" in payload:
        data["month"] = payload.get("month")
    return data


def _status_from_row(row: FeedImportStatus) -> dict[str, Any]:
    data = {
        "status": row.status,
        "message": row.message or "",
        "rows_imported": int(row.rows_imported or 0),
        "latest_import": row.latest_import,
        "updated_at": row.updated_at,
    }
    if row.kind != "rate":
        data["month"] = row.month
    return data


def _read_job_status(kind: str) -> dict[str, Any] | None:
    try:
        db = SessionLocal()
    except Exception:
        logger.error("Could not open Feedlync import status")
        return None
    try:
        row = db.get(FeedImportStatus, kind)
        if row is None:
            return None
        return _status_from_row(row)
    except Exception:
        logger.error("Could not read Feedlync import status")
        return None
    finally:
        db.close()


def _write_job_status(
    kind: str,
    *,
    status: str,
    message: str = "",
    rows_imported: int = 0,
    latest_import: str | None = None,
    month: str | None = None,
) -> dict[str, Any]:
    db = SessionLocal()
    try:
        row = db.get(FeedImportStatus, kind)
        if row is None:
            row = FeedImportStatus(kind=kind)
            db.add(row)
        row.status = status
        row.message = message
        row.rows_imported = int(rows_imported or 0)
        row.latest_import = None if latest_import is None else str(latest_import)
        row.month = month
        row.updated_at = dt.datetime.now(dt.timezone.utc)
        db.commit()
        return _status_from_row(row)
    finally:
        db.close()


def _status_is_stale(payload: dict[str, Any]) -> bool:
    updated = payload.get("updated_at")
    if not isinstance(updated, dt.datetime):
        return True
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=dt.timezone.utc)
    return dt.datetime.now(dt.timezone.utc) - updated > _JOB_STALE_AFTER


def _job_status(kind: str, bucket: dict[str, Any]) -> dict[str, Any]:
    stored = _read_job_status(kind)
    if stored is not None:
        return _public_job_status(stored)
    return _public_job_status(_memory_status(bucket))


def get_rate_import_status() -> dict[str, Any]:
    return _job_status("rate", _rate_status)


def get_usage_import_status() -> dict[str, Any]:
    return _job_status("usage", _usage_status)


def get_operator_import_status() -> dict[str, Any]:
    return _job_status("operators", _operator_status)


def get_dmi_import_status() -> dict[str, Any]:
    return _job_status("dmi", _dmi_status)


def _fail(bucket: dict[str, Any], exc: Exception, **extra: Any) -> None:
    _set_status(bucket, status="error", message=public_error(exc), **extra)


def previous_month_usage_import_month(today: dt.date) -> dt.date | None:
    """On the 2nd of the month (UK), return the first day of the previous month."""
    if today.day != 2:
        return None
    return previous_calendar_month(today)


def resolve_operator_month(value: str | None, *, today: dt.date | None = None) -> dt.date:
    """Current calendar month, or the YYYY-MM the page asked for."""
    on_date = today or uk_today()
    if value and str(value).strip():
        return resolve_usage_month(value, today=on_date)
    return on_date.replace(day=1)


def resolve_usage_month(value: str | None, *, today: dt.date | None = None) -> dt.date:
    if value:
        text = value.strip()
        if len(text) == 7 and text[4] == "-":
            text = text + "-01"
        try:
            parsed = dt.date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError("Choose a month as YYYY-MM.") from exc
        return parsed.replace(day=1)
    return previous_calendar_month(today or uk_today())


def _fmt_when(value: dt.datetime | None) -> str | None:
    if value is None:
        return None
    stamp = value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    return stamp.astimezone(_UK).strftime("%d %b %Y %H:%M %Z")


def _num(value: Any) -> float:
    if value is None:
        return 0.0
    return float(value)


def _rate_day_copy(record: FeedRateRecord | FeedRateDayRecord) -> FeedRateDayRecord:
    return FeedRateDayRecord(
        farm_id=record.farm_id,
        farm_name=record.farm_name,
        ration_name=record.ration_name,
        group_name=record.group_name,
        cow_count=record.cow_count,
        feed_percent=record.feed_percent,
        total_fresh=record.total_fresh,
        total_dm=record.total_dm,
        dm_kg_per_cow=record.dm_kg_per_cow,
        cost=record.cost,
        scraped_date=record.scraped_date,
        import_timestamp=record.import_timestamp,
    )


def keep_feed_rate_day(db: Session) -> None:
    """Store the current recipe snapshot under its recipe date.

    A later import on the same date replaces that day's rows. Earlier
    dates stay so Table by Day can show them.
    """
    records = list(db.scalars(select(FeedRateRecord)).all())
    if not records:
        return
    by_date: dict[dt.date, list[FeedRateRecord]] = {}
    for record in records:
        by_date.setdefault(record.scraped_date, []).append(record)
    for day, rows in by_date.items():
        db.execute(delete(FeedRateDayRecord).where(FeedRateDayRecord.scraped_date == day))
        for row in rows:
            db.add(_rate_day_copy(row))
    db.flush()


def import_feed_rate(db: Session) -> dict[str, Any]:
    """Replace the stored recipe snapshot with the current Feedlync rations.

    The previous snapshot is kept under its recipe date so Table by Day
    still has that day after the current figures move on.
    """
    _set_status(
        _rate_status,
        status="running",
        message="Fetching the current recipe from Feedlync…",
        rows_imported=0,
    )
    try:
        rows = fetch_feed_rate_rows(db, scraped_date=uk_today())
        if not rows:
            raise ValueError("Feedlync returned no feed rate rows.")
        imported_at = dt.datetime.now(dt.timezone.utc)
        keep_feed_rate_day(db)
        db.execute(delete(FeedRateRecord))
        db.flush()
        ration_names: list[str] = []
        seen: set[str] = set()
        for row in rows:
            db.add(
                FeedRateRecord(
                    farm_id=row["farm_id"],
                    farm_name=row["farm_name"],
                    ration_name=row["ration_name"],
                    group_name=row["group_name"],
                    cow_count=row.get("cow_count"),
                    feed_percent=row.get("feed_percent"),
                    total_fresh=row.get("total_fresh"),
                    total_dm=row.get("total_dm"),
                    dm_kg_per_cow=row.get("dm_kg_per_cow"),
                    cost=row.get("cost"),
                    scraped_date=row["scraped_date"],
                    import_timestamp=imported_at,
                )
            )
            name = row["ration_name"]
            if name not in seen:
                seen.add(name)
                ration_names.append(name)
        db.flush()
        keep_feed_rate_day(db)
        db.commit()
        try:
            backfill_feed_rate_days_from_changes(db)
        except Exception as exc:
            db.rollback()
            logger.error(
                "Feed % history from Feedlync change logs failed: %s",
                public_error(exc),
            )
        drop_feed_rate_days_outside_window(db)
        db.commit()
        result = {
            "rows_imported": len(rows),
            "ration_names": ration_names,
            "latest_import": imported_at.isoformat(),
        }
        _set_status(
            _rate_status,
            status="complete",
            message=f"Imported {len(rows)} feed rate rows.",
            rows_imported=len(rows),
            latest_import=result["latest_import"],
        )
        return result
    except Exception as exc:
        db.rollback()
        _fail(_rate_status, exc, rows_imported=0)
        raise


def backfill_feed_rate_days_from_changes(
    db: Session,
    *,
    start: dt.date = FEED_PERCENT_HISTORY_START,
    end: dt.date = FEED_PERCENT_HISTORY_END,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Store reconstructed Feed % for 9 Dec 2026 through 22 Dec 2026.

    Days before 9 Dec stay empty because Feedlync does not provide them.
    23 Dec and any later stored snapshot are left as already saved.
    History days outside the Table by Day window are not written.
    """
    window_start, window_end = two_full_months_plus_current_bounds(today or uk_today())
    start = max(start, window_start)
    end = min(end, window_end)
    if start > end:
        return {"rows_imported": 0, "days": []}
    rows = fetch_reconstructed_feed_percent_days(db, start=start, end=end)
    if not rows:
        raise ValueError("Feedlync change logs returned no Feed % days.")
    imported_at = dt.datetime.now(dt.timezone.utc)
    written_days: set[dt.date] = set()
    by_date: dict[dt.date, list[dict[str, Any]]] = {}
    for row in rows:
        day = row["scraped_date"]
        if day < start or day > end:
            continue
        by_date.setdefault(day, []).append(row)
    for day, day_rows in by_date.items():
        db.execute(delete(FeedRateDayRecord).where(FeedRateDayRecord.scraped_date == day))
        for row in day_rows:
            db.add(
                FeedRateDayRecord(
                    farm_id=row["farm_id"],
                    farm_name=row["farm_name"],
                    ration_name=row["ration_name"],
                    group_name=row["group_name"],
                    feed_percent=row.get("feed_percent"),
                    scraped_date=day,
                    import_timestamp=imported_at,
                )
            )
        written_days.add(day)
    db.commit()
    return {
        "rows_imported": sum(len(day_rows) for day_rows in by_date.values()),
        "days": sorted(day.isoformat() for day in written_days),
    }


def import_feed_usage(db: Session, *, month: dt.date) -> dict[str, Any]:
    """Replace one calendar month of ingredient usage."""
    period_start, period_end = month_bounds(month.year, month.month)
    month_key = period_start.strftime("%Y-%m")
    _set_status(
        _usage_status,
        status="running",
        message=f"Fetching Loaded Mixes for {month_key}…",
        rows_imported=0,
        month=month_key,
    )
    try:
        rows = fetch_usage_rows(db, period_start=period_start, period_end=period_end)
        if not rows:
            raise ValueError(f"Feedlync returned no ingredient usage for {month_key}.")
        imported_at = dt.datetime.now(dt.timezone.utc)
        db.execute(delete(FeedUsageRecord).where(FeedUsageRecord.period_start == period_start))
        db.flush()
        for row in rows:
            db.add(
                FeedUsageRecord(
                    farm_id=row["farm_id"],
                    farm_name=row["farm_name"],
                    period_start=period_start,
                    period_end=period_end,
                    ingredient_name=row["ingredient_name"],
                    as_fed_kg=float(row["as_fed_kg"]),
                    dm_kg=float(row["dm_kg"]),
                    cost=float(row["cost"]),
                    import_timestamp=imported_at,
                )
            )
        db.commit()
        result = {
            "rows_imported": len(rows),
            "month": month_key,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "latest_import": imported_at.isoformat(),
        }
        _set_status(
            _usage_status,
            status="complete",
            message=f"Imported {len(rows)} ingredients for {month_key}.",
            rows_imported=len(rows),
            month=month_key,
            latest_import=result["latest_import"],
        )
        return result
    except Exception as exc:
        db.rollback()
        _fail(_usage_status, exc, rows_imported=0, month=month_key)
        raise


def import_operator_accuracy(db: Session, *, month: dt.date) -> dict[str, Any]:
    """Replace one calendar month of operator mix load accuracy."""
    period_start, period_end = month_bounds(month.year, month.month)
    month_key = period_start.strftime("%Y-%m")
    _set_status(
        _operator_status,
        status="running",
        message=f"Fetching operator load accuracy for {month_key}…",
        rows_imported=0,
        month=month_key,
    )
    try:
        rows = fetch_operator_accuracy_rows(
            db, period_start=period_start, period_end=period_end
        )
        if not rows:
            raise ValueError(f"Feedlync returned no operators for {month_key}.")
        load_rows = fetch_operator_load_rows(
            db, period_start=period_start, period_end=period_end
        )
        imported_at = dt.datetime.now(dt.timezone.utc)
        db.execute(
            delete(FeedOperatorLoadIngredientRecord).where(
                FeedOperatorLoadIngredientRecord.period_start == period_start
            )
        )
        db.execute(
            delete(FeedOperatorLoadRecord).where(
                FeedOperatorLoadRecord.period_start == period_start
            )
        )
        db.execute(
            delete(FeedOperatorRecord).where(FeedOperatorRecord.period_start == period_start)
        )
        db.flush()
        operator_keys: set[tuple[str, str]] = set()
        for row in rows:
            operator_keys.add((row["farm_id"], row["operator_id"] or row["operator_name"]))
            db.add(
                FeedOperatorRecord(
                    farm_id=row["farm_id"],
                    farm_name=row["farm_name"],
                    period_start=period_start,
                    period_end=period_end,
                    operator_id=row["operator_id"],
                    operator_name=row["operator_name"],
                    accuracy_date=row.get("accuracy_date"),
                    error_percent=row.get("error_percent"),
                    accuracy_percent=row.get("accuracy_percent"),
                    load_count=row.get("load_count"),
                    import_timestamp=imported_at,
                )
            )
        for row in load_rows:
            db.add(
                FeedOperatorLoadRecord(
                    farm_id=row["farm_id"],
                    farm_name=row["farm_name"],
                    period_start=period_start,
                    period_end=period_end,
                    operator_id=row.get("operator_id") or "",
                    operator_name=row.get("operator_name") or "",
                    load_id=row["load_id"],
                    load_date=row.get("load_date"),
                    load_started_at=row.get("load_started_at"),
                    feed_plan_name=row.get("feed_plan_name") or "",
                    planned_kg=row.get("planned_kg"),
                    loaded_kg=row.get("loaded_kg"),
                    error_percent=row.get("error_percent"),
                    accuracy_percent=row.get("accuracy_percent"),
                    import_timestamp=imported_at,
                )
            )
            for ingredient in row.get("ingredients") or []:
                db.add(
                    FeedOperatorLoadIngredientRecord(
                        farm_id=row["farm_id"],
                        period_start=period_start,
                        load_id=row["load_id"],
                        ingredient_name=ingredient.get("ingredient_name") or "",
                        planned_kg=ingredient.get("planned_kg"),
                        loaded_kg=ingredient.get("loaded_kg"),
                        accuracy_percent=ingredient.get("accuracy_percent"),
                        sort_order=int(ingredient.get("sort_order") or 0),
                        import_timestamp=imported_at,
                    )
                )
        db.commit()
        result = {
            "rows_imported": len(operator_keys),
            "operators": len(operator_keys),
            "month": month_key,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "latest_import": imported_at.isoformat(),
        }
        _set_status(
            _operator_status,
            status="complete",
            message=f"Imported load accuracy for {len(operator_keys)} operators for {month_key}.",
            rows_imported=len(operator_keys),
            month=month_key,
            latest_import=result["latest_import"],
        )
        return result
    except Exception as exc:
        db.rollback()
        _fail(_operator_status, exc, rows_imported=0, month=month_key)
        raise


def dmi_window_including_current_month(today: dt.date) -> tuple[dt.date, dt.date]:
    """Previous month through the end of the current month.

    The gauges need December when today is in December, and the 30-day
    average also needs the days before the 1st.
    """
    current = today.replace(day=1)
    previous = previous_calendar_month(today)
    period_start, _end = month_bounds(previous.year, previous.month)
    _start, period_end = month_bounds(current.year, current.month)
    return period_start, period_end


def _dmi_range_key(period_start: dt.date, period_end: dt.date) -> str:
    start = period_start.strftime("%Y-%m")
    end = period_end.strftime("%Y-%m")
    if start == end:
        return start
    return f"{start}/{end}"


def _import_dmi_range(
    db: Session, *, period_start: dt.date, period_end: dt.date
) -> dict[str, Any]:
    """Replace dry matter intake rows inside one date range."""
    month_key = _dmi_range_key(period_start, period_end)
    _set_status(
        _dmi_status,
        status="running",
        message=f"Fetching dry matter intake for {month_key}…",
        rows_imported=0,
        month=month_key,
    )
    try:
        rows = fetch_dmi_rows(db, period_start=period_start, period_end=period_end)
        if not rows:
            raise ValueError(f"Feedlync returned no dry matter intake for {month_key}.")
        imported_at = dt.datetime.now(dt.timezone.utc)
        db.execute(
            delete(FeedDmiRecord).where(
                FeedDmiRecord.intake_date >= period_start,
                FeedDmiRecord.intake_date <= period_end,
            )
        )
        db.flush()
        for row in rows:
            db.add(
                FeedDmiRecord(
                    farm_id=row["farm_id"],
                    farm_name=row["farm_name"],
                    pen_id=row.get("pen_id") or "",
                    pen_name=row["pen_name"],
                    intake_date=row["intake_date"],
                    dmi_kg_per_cow=float(row["dmi_kg_per_cow"]),
                    cost=row.get("cost"),
                    cow_count=row.get("cow_count"),
                    total_fresh=row.get("total_fresh"),
                    total_dm=row.get("total_dm"),
                    import_timestamp=imported_at,
                )
            )
        db.commit()
        result = {
            "rows_imported": len(rows),
            "month": month_key,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "latest_import": imported_at.isoformat(),
        }
        _set_status(
            _dmi_status,
            status="complete",
            message=f"Imported {len(rows)} dry matter intake rows for {month_key}.",
            rows_imported=len(rows),
            month=month_key,
            latest_import=result["latest_import"],
        )
        return result
    except Exception as exc:
        db.rollback()
        _fail(_dmi_status, exc, rows_imported=0, month=month_key)
        raise


def import_feed_dmi(db: Session, *, month: dt.date) -> dict[str, Any]:
    """Replace one calendar month of dry matter intake."""
    period_start, period_end = month_bounds(month.year, month.month)
    return _import_dmi_range(db, period_start=period_start, period_end=period_end)


def import_recent_feed_dmi(db: Session, *, today: dt.date) -> dict[str, Any]:
    """Replace the previous month and the current month, including December."""
    period_start, period_end = dmi_window_including_current_month(today)
    return _import_dmi_range(db, period_start=period_start, period_end=period_end)


def import_previous_month_usage_if_due(
    db: Session, *, today: dt.date
) -> dict[str, Any] | None:
    month = previous_month_usage_import_month(today)
    if month is None:
        return None
    return import_feed_usage(db, month=month)


def _scheduled_months(today: dt.date) -> list[dt.date]:
    """This calendar month, plus the previous month on the 2nd (UK)."""
    months = [today.replace(day=1)]
    previous = previous_month_usage_import_month(today)
    if previous is not None:
        months.append(previous)
    return months


def run_scheduled_import(db: Session, *, today: dt.date | None = None) -> dict[str, Any]:
    """Refresh feed rate, this month's dry matter intake, and operator accuracy.

    On the 2nd (UK), also import the previous month's usage, dry matter
    intake, and operator accuracy.
    """
    on_date = today or uk_today()
    rate_error = None
    rate = None
    try:
        rate = import_feed_rate(db)
    except Exception as exc:
        rate_error = public_error(exc)
        logger.error("Feed rate import failed: %s", rate_error)

    usage = None
    usage_error = None
    try:
        usage = import_previous_month_usage_if_due(db, today=on_date)
    except Exception as exc:
        usage_error = public_error(exc)
        logger.error("Feed usage import failed: %s", usage_error)

    daily_months = _scheduled_months(on_date)
    dmi_results: list[dict[str, Any]] = []
    dmi_errors: list[str] = []
    for month in daily_months:
        try:
            dmi_results.append(import_feed_dmi(db, month=month))
        except Exception as exc:
            message = public_error(exc)
            dmi_errors.append(message)
            logger.error("Dry matter intake import failed: %s", message)
    dmi_error = "; ".join(dmi_errors) or None

    operator_results: list[dict[str, Any]] = []
    operator_errors: list[str] = []
    for month in daily_months:
        try:
            operator_results.append(import_operator_accuracy(db, month=month))
        except Exception as exc:
            message = public_error(exc)
            operator_errors.append(message)
            logger.error("Operator accuracy import failed: %s", message)
    operators_error = "; ".join(operator_errors) or None
    from services.feed_pages import save_feed_pages

    try:
        save_feed_pages(db, today=on_date)
    except Exception:
        logger.exception("Could not save Feed pages after the scheduled Feedlync import")
        db.rollback()
    return {
        "feed_rate": rate,
        "feed_rate_error": rate_error,
        "usage": usage,
        "usage_error": usage_error,
        "dmi": dmi_results,
        "dmi_error": dmi_error,
        "operators": operator_results,
        "operators_error": operators_error,
        "failed": bool(rate_error or usage_error or dmi_error or operators_error),
    }


def _persist_memory_status(kind: str, bucket: dict[str, Any]) -> dict[str, Any]:
    payload = _memory_status(bucket)
    return _write_job_status(
        kind,
        status=str(payload.get("status") or "idle"),
        message=str(payload.get("message") or ""),
        rows_imported=int(payload.get("rows_imported") or 0),
        latest_import=payload.get("latest_import"),
        month=payload.get("month"),
    )


def run_requested_import(
    kind: str,
    *,
    month: dt.date | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Run one button import in this process and store the status for the website.

    The website starts this in a separate process. The gunicorn worker only
    records that the job has started.
    """
    jobs = {
        "rate": (_rate_status, lambda db: import_feed_rate(db)),
        "usage": (_usage_status, lambda db: import_feed_usage(db, month=month)),
        "operators": (_operator_status, lambda db: import_operator_accuracy(db, month=month)),
        "dmi": (_dmi_status, lambda db: import_recent_feed_dmi(db, today=today or uk_today())),
    }
    if kind not in jobs:
        raise ValueError("Unknown Feedlync import.")
    if kind in {"usage", "operators"} and month is None:
        raise ValueError("Choose a month as YYYY-MM.")
    bucket, action = jobs[kind]
    db = SessionLocal()
    error: Exception | None = None
    try:
        action(db)
    except Exception as exc:
        error = exc
        logger.error("Feedlync import failed: %s", public_error(exc))
    finally:
        db.close()
    if error is None:
        from services.feed_pages import save_feed_pages_after_import

        try:
            save_feed_pages_after_import(today=today)
        except Exception:
            logger.exception("Could not save Feed pages after the Feedlync import")
    saved = _persist_memory_status(kind, bucket)
    if error is not None and saved.get("status") != "error":
        saved = _write_job_status(
            kind,
            status="error",
            message=public_error(error),
            rows_imported=int(saved.get("rows_imported") or 0),
            latest_import=saved.get("latest_import"),
            month=saved.get("month"),
        )
    if error is not None:
        raise error
    return _public_job_status(saved)


def _reap_import_process(proc: subprocess.Popen, kind: str) -> None:
    code = proc.wait()
    if code == 0:
        return
    logger.error("Feedlync import process exited with status %s", code)
    current = _read_job_status(kind)
    if current and current.get("status") == "running":
        _write_job_status(
            kind,
            status="error",
            message="Feedlync import stopped before it finished.",
            rows_imported=int(current.get("rows_imported") or 0),
            latest_import=current.get("latest_import"),
            month=current.get("month"),
        )


def _spawn_import_process(
    kind: str,
    *,
    month: dt.date | None = None,
    today: dt.date | None = None,
) -> None:
    command = [sys.executable, str(_IMPORT_SCRIPT), "--job", kind]
    if month is not None:
        command.extend(["--month", month.strftime("%Y-%m")])
    if today is not None:
        command.extend(["--today", today.isoformat()])
    proc = subprocess.Popen(
        command,
        cwd=str(_IMPORT_SCRIPT.parent.parent),
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    threading.Thread(
        target=_reap_import_process,
        args=(proc, kind),
        name=f"feedlync-{kind}",
        daemon=True,
    ).start()


def _start_import_process(
    kind: str,
    bucket: dict[str, Any],
    message: str,
    *,
    month: str | None = None,
    spawn_month: dt.date | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    with _lock:
        current = _read_job_status(kind)
        if (
            current
            and current.get("status") == "running"
            and not _status_is_stale(current)
        ):
            return _public_job_status(current)
        saved = _write_job_status(
            kind,
            status="running",
            message=message,
            rows_imported=0,
            month=month,
        )
        bucket.update(
            status="running",
            message=message,
            rows_imported=0,
            latest_import=saved.get("latest_import"),
        )
        if "month" in bucket or month is not None:
            bucket["month"] = month
        try:
            _spawn_import_process(kind, month=spawn_month, today=today)
        except OSError:
            logger.error("Could not start the Feedlync import process")
            saved = _write_job_status(
                kind,
                status="error",
                message="Could not start the Feedlync import.",
                rows_imported=0,
                month=month,
            )
            bucket.update(status="error", message=saved["message"])
            return _public_job_status(saved)
        return _public_job_status(saved)


def start_feed_rate_import() -> dict[str, Any]:
    return _start_import_process(
        "rate",
        _rate_status,
        "Starting Feedlync feed rate import…",
    )


def start_feed_usage_import(month: dt.date) -> dict[str, Any]:
    month_key = month.strftime("%Y-%m")
    return _start_import_process(
        "usage",
        _usage_status,
        f"Starting Feedlync usage import for {month_key}…",
        month=month_key,
        spawn_month=month,
    )


def start_operator_accuracy_import(month: dt.date) -> dict[str, Any]:
    month_key = month.strftime("%Y-%m")
    return _start_import_process(
        "operators",
        _operator_status,
        f"Starting Feedlync operator import for {month_key}…",
        month=month_key,
        spawn_month=month,
    )


def start_feed_dmi_import(today: dt.date | None = None) -> dict[str, Any]:
    """Import the previous month and the current month.

    On a December day that includes December, not only November. This is the
    page import. It is not part of the scheduled feed import. The fetch runs
    in a separate process so it does not hold the website worker.
    """
    on_date = today or uk_today()
    period_start, period_end = dmi_window_including_current_month(on_date)
    label = f"{period_start.strftime('%B %Y')} and {period_end.strftime('%B %Y')}"
    return _start_import_process(
        "dmi",
        _dmi_status,
        f"Starting Feedlync dry matter intake import for {label}…",
        month=_dmi_range_key(period_start, period_end),
        today=on_date,
    )


def _farm_label(names: list[str]) -> str:
    unique = []
    for name in names:
        cleaned = (name or "").strip()
        if cleaned and cleaned not in unique:
            unique.append(cleaned)
    return ", ".join(unique)


def _usage_source_farm_names(records: list[FeedUsageRecord]) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for record in records:
        name = (record.farm_name or "").strip()
        key = name.casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def _usage_farm_names(records: list[FeedUsageRecord]) -> list[str]:
    from services.feed_rations import grouped_feed_farm_name

    siblings = _usage_source_farm_names(records)
    names: list[str] = []
    seen: set[str] = set()
    for record in records:
        name = grouped_feed_farm_name(record.farm_name, sibling_names=siblings)
        key = name.casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        names.append(name)
    names.sort(key=str.casefold)
    return names


def _selected_usage_farm(farm: str | None, farms: list[str]) -> str | None:
    """Return the canonical farm name, or None for every farm."""
    wanted = (farm or "").strip().casefold()
    if not wanted or wanted == "all":
        return None
    for name in farms:
        if name.casefold() == wanted:
            return name
    return None


def _feed_percent_table_records(records: list[Any]) -> list[Any]:
    """Drop Pre-Mixes pens from Table by Ration and Table by Day."""
    from services.feed_rations import feed_percent_pen_is_premix

    return [
        record
        for record in records
        if not feed_percent_pen_is_premix(record.ration_name, record.group_name)
    ]


def feed_rate_report(db: Session) -> dict[str, Any]:
    records = _feed_percent_table_records(
        list(
            db.scalars(
                select(FeedRateRecord).order_by(
                    FeedRateRecord.farm_name,
                    FeedRateRecord.ration_name,
                    FeedRateRecord.group_name,
                )
            ).all()
        )
    )
    grouped: dict[tuple[str, str], list[FeedRateRecord]] = {}
    for record in records:
        grouped.setdefault((record.farm_name or "", record.ration_name or ""), []).append(record)

    rations = []
    for (farm_name, ration_name), rows in grouped.items():
        body = []
        cows = fresh = dm = cost = portions = 0.0
        for row in rows:
            cow_count = _num(row.cow_count)
            feed_percent = _num(row.feed_percent)
            cows += cow_count
            fresh += _num(row.total_fresh)
            dm += _num(row.total_dm)
            cost += _num(row.cost)
            portions += cow_count * feed_percent / 100.0
            body.append(
                {
                    "group_name": row.group_name,
                    "cow_count": row.cow_count,
                    "feed_percent": row.feed_percent,
                    "total_fresh": row.total_fresh,
                    "total_dm": row.total_dm,
                    "dm_kg_per_cow": row.dm_kg_per_cow,
                    "cost": row.cost,
                    "is_total": False,
                }
            )
        body.append(
            {
                "group_name": "Total",
                "cow_count": cows,
                "feed_percent": (portions / cows * 100.0) if cows else None,
                "total_fresh": fresh,
                "total_dm": dm,
                "dm_kg_per_cow": (dm / cows) if cows else None,
                "cost": cost,
                "is_total": True,
            }
        )
        rations.append(
            {"farm_name": farm_name, "ration_name": ration_name, "rows": body}
        )

    latest = db.scalar(select(func.max(FeedRateRecord.import_timestamp)))
    scraped = db.scalar(select(func.max(FeedRateRecord.scraped_date)))
    return {
        "rations": rations,
        "farm_label": _farm_label([record.farm_name for record in records]),
        "row_count": len(records),
        "latest_import": _fmt_when(latest),
        "scraped_date": scraped.strftime("%d %b %Y") if scraped else None,
    }


def _pen_day_feed_percent(rows: list[FeedRateDayRecord]) -> float | None:
    """One Feed % for a pen on one ration and date.

    A pen fed twice is stored twice. Each row is that load's share of the
    recipe, so the day's figure is those shares added together.
    """
    percents = [float(row.feed_percent) for row in rows if row.feed_percent is not None]
    if not percents:
        return None
    return sum(percents)


def _pen_day_cows(rows: list[FeedRateDayRecord]) -> float:
    """Cows on a pen that day. The same animals are counted once."""
    counts = [float(row.cow_count) for row in rows if row.cow_count is not None]
    return max(counts) if counts else 0.0


def _ration_day_feed_percent(
    pens: dict[str, dict[dt.date, list[FeedRateDayRecord]]],
    day: dt.date,
) -> float | None:
    """Cow-weighted Feed % across pens. A pen fed twice counts once."""
    cows = 0.0
    portions = 0.0
    percents: list[float] = []
    for day_rows in (by_day.get(day) or [] for by_day in pens.values()):
        percent = _pen_day_feed_percent(day_rows)
        if percent is None:
            continue
        percents.append(percent)
        cow_count = _pen_day_cows(day_rows)
        cows += cow_count
        portions += cow_count * percent / 100.0
    if not percents:
        return None
    if cows:
        return portions / cows * 100.0
    return sum(percents) / len(percents)


def two_full_months_plus_current_bounds(today: dt.date) -> tuple[dt.date, dt.date]:
    """Inclusive window: first day of the month two months ago through today."""
    year = today.year
    month = today.month - 2
    while month <= 0:
        month += 12
        year -= 1
    return dt.date(year, month, 1), today


def drop_feed_rate_days_outside_window(
    db: Session, *, today: dt.date | None = None
) -> None:
    """Remove Table by Day rows older than the last 2 full months plus this month."""
    start, end = two_full_months_plus_current_bounds(today or uk_today())
    db.execute(
        delete(FeedRateDayRecord).where(
            or_(
                FeedRateDayRecord.scraped_date < start,
                FeedRateDayRecord.scraped_date > end,
            )
        )
    )
    db.flush()


def parse_feed_rate_by_day_date(value: str | dt.date | None) -> dt.date | None:
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        return None


def apply_feed_rate_by_day_range(
    report: dict[str, Any],
    *,
    date_from: str | dt.date | None = None,
    date_to: str | dt.date | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Keep stored recipe days inside the selected range.

    The default range is the last 2 full months plus the current month.
    The From and To sliders stay inside that window. Days that were never
    stored are left out. The most recent kept date stays first.
    """
    on_date = today or uk_today()
    default_from, default_to = two_full_months_plus_current_bounds(on_date)
    start = parse_feed_rate_by_day_date(date_from) or default_from
    end = parse_feed_rate_by_day_date(date_to) or default_to
    if start > end:
        start, end = end, start

    slider_min = default_from
    slider_max = default_to
    start = min(max(start, slider_min), slider_max)
    end = min(max(end, slider_min), slider_max)
    if start > end:
        start, end = end, start

    keep_indexes = []
    for index, item in enumerate(report.get("dates") or []):
        day = parse_feed_rate_by_day_date(item.get("value") if isinstance(item, dict) else None)
        if day is not None and start <= day <= end:
            keep_indexes.append(index)
    out = dict(report)
    dates = list(report.get("dates") or [])
    out["dates"] = [dates[index] for index in keep_indexes]
    rations = []
    for ration in report.get("rations") or []:
        rows = []
        for row in ration.get("rows") or []:
            percents = list(row.get("feed_percents") or [])
            rows.append(
                {
                    **row,
                    "feed_percents": [
                        percents[index] if index < len(percents) else None
                        for index in keep_indexes
                    ],
                }
            )
        rations.append({**ration, "rows": rows})
    out["rations"] = rations

    slider_days = []
    cursor = slider_min
    while cursor <= slider_max:
        slider_days.append(
            {"value": cursor.isoformat(), "label": cursor.strftime("%d %b %Y")}
        )
        cursor += dt.timedelta(days=1)
    out["slider"] = {
        "days": slider_days,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "from_label": start.strftime("%d %b %Y"),
        "to_label": end.strftime("%d %b %Y"),
    }
    out["date_from"] = start.isoformat()
    out["date_to"] = end.isoformat()
    return out


def feed_rate_by_day_report(
    db: Session, *, today: dt.date | None = None
) -> dict[str, Any]:
    """Feed % by ration and pen, with recipe dates across the top.

    The most recent date is first. Each cell is that pen's Feed % on that
    day. A pen with two stored rows on the same ration and date shows those
    loads added together. The current snapshot is stored under its recipe
    date when that day is not already kept. Days older than the last 2 full
    months plus the current month are dropped.
    """
    on_date = today or uk_today()
    keep_feed_rate_day(db)
    drop_feed_rate_days_outside_window(db, today=on_date)
    window_start, window_end = two_full_months_plus_current_bounds(on_date)
    records = _feed_percent_table_records(
        list(
            db.scalars(
                select(FeedRateDayRecord)
                .where(
                    FeedRateDayRecord.scraped_date >= window_start,
                    FeedRateDayRecord.scraped_date <= window_end,
                )
                .order_by(
                    FeedRateDayRecord.farm_name,
                    FeedRateDayRecord.ration_name,
                    FeedRateDayRecord.group_name,
                    FeedRateDayRecord.scraped_date,
                )
            ).all()
        )
    )
    dates = sorted({record.scraped_date for record in records}, reverse=True)
    grouped: dict[tuple[str, str], list[FeedRateDayRecord]] = {}
    for record in records:
        grouped.setdefault((record.farm_name or "", record.ration_name or ""), []).append(
            record
        )

    rations = []
    for (farm_name, ration_name), rows in grouped.items():
        pens: dict[str, dict[dt.date, list[FeedRateDayRecord]]] = {}
        for row in rows:
            pens.setdefault(row.group_name or "", {}).setdefault(row.scraped_date, []).append(
                row
            )
        body = []
        for group_name in pens:
            cells = []
            for day in dates:
                day_rows = pens[group_name].get(day) or []
                cells.append(_pen_day_feed_percent(day_rows) if day_rows else None)
            body.append(
                {
                    "group_name": group_name,
                    "feed_percents": cells,
                    "is_total": False,
                }
            )
        totals = []
        for day in dates:
            totals.append(_ration_day_feed_percent(pens, day))
        body.append(
            {
                "group_name": "Total",
                "feed_percents": totals,
                "is_total": True,
            }
        )
        rations.append(
            {"farm_name": farm_name, "ration_name": ration_name, "rows": body}
        )

    latest = db.scalar(select(func.max(FeedRateDayRecord.import_timestamp)))
    if latest is None:
        latest = db.scalar(select(func.max(FeedRateRecord.import_timestamp)))
    return {
        "rations": rations,
        "dates": [
            {"value": day.isoformat(), "label": day.strftime("%d %b %Y")} for day in dates
        ],
        "farm_label": _farm_label([record.farm_name for record in records]),
        "row_count": len(records),
        "latest_import": _fmt_when(latest),
    }


def usage_month_options(db: Session, *, today: dt.date | None = None) -> list[str]:
    months = {previous_calendar_month(today or uk_today()).strftime("%Y-%m")}
    for start in db.scalars(select(FeedUsageRecord.period_start).distinct()).all():
        if start is not None:
            months.add(start.strftime("%Y-%m"))
    return sorted(months, reverse=True)


def usage_month_choices(db: Session, *, today: dt.date | None = None) -> list[dict[str, str]]:
    choices = []
    for key in usage_month_options(db, today=today):
        year, month = key.split("-")
        label = dt.date(int(year), int(month), 1).strftime("%B %Y")
        choices.append({"value": key, "label": label})
    return choices


def feed_usage_report(
    db: Session, *, month: dt.date, farm: str | None = None
) -> dict[str, Any]:
    period_start, period_end = month_bounds(month.year, month.month)
    records = list(
        db.scalars(
            select(FeedUsageRecord)
            .where(FeedUsageRecord.period_start == period_start)
            .order_by(FeedUsageRecord.farm_name, FeedUsageRecord.ingredient_name)
        ).all()
    )
    from services.feed_rations import grouped_feed_farm_name

    siblings = _usage_source_farm_names(records)
    farms = _usage_farm_names(records)
    selected_farm = _selected_usage_farm(farm, farms)
    if selected_farm is not None:
        selected_key = selected_farm.casefold()
        records = [
            record
            for record in records
            if grouped_feed_farm_name(record.farm_name, sibling_names=siblings).casefold()
            == selected_key
        ]
    combined: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []
    for record in records:
        farm_label = grouped_feed_farm_name(record.farm_name, sibling_names=siblings)
        ingredient = record.ingredient_name or ""
        key = (farm_label.casefold(), ingredient.casefold())
        row = combined.get(key)
        if row is None:
            row = {
                "farm_name": farm_label,
                "ingredient_name": record.ingredient_name,
                "as_fed_kg": 0.0,
                "dm_kg": 0.0,
                "cost": 0.0,
            }
            combined[key] = row
            order.append(key)
        row["as_fed_kg"] += _num(record.as_fed_kg)
        row["dm_kg"] += _num(record.dm_kg)
        row["cost"] += _num(record.cost)
    ingredients = [combined[key] for key in order]
    ingredients.sort(key=lambda row: (row["ingredient_name"] or "").casefold())
    totals = {
        "as_fed_kg": sum(_num(row["as_fed_kg"]) for row in ingredients),
        "dm_kg": sum(_num(row["dm_kg"]) for row in ingredients),
        "cost": sum(_num(row["cost"]) for row in ingredients),
    }
    latest = None
    if records:
        stamps = [record.import_timestamp for record in records if record.import_timestamp]
        latest = max(stamps) if stamps else None
    days = (period_end - period_start).days + 1
    return {
        "month": period_start.strftime("%Y-%m"),
        "month_label": period_start.strftime("%B %Y"),
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "days": days,
        "farm_label": _farm_label(
            [
                grouped_feed_farm_name(record.farm_name, sibling_names=siblings)
                for record in records
            ]
        ),
        "farms": farms,
        "selected_farm": selected_farm or "",
        "show_farm": selected_farm is None and len(farms) > 1,
        "ingredients": ingredients,
        "totals": totals,
        "row_count": len(ingredients),
        "latest_import": _fmt_when(latest),
        "source": "Loaded Mixes",
    }


def accuracy_tone(load_accuracy: float | None) -> str:
    """Green above 97.4, amber above 94.9, otherwise red."""
    if load_accuracy is None:
        return "unknown"
    shown = float(f"{load_accuracy:.1f}")
    if shown > 97.4:
        return "green"
    if shown > 94.9:
        return "amber"
    return "red"


_OPERATOR_SECTIONS = (
    ("green", "Green"),
    ("amber", "Amber"),
    ("red", "Red"),
)


def operator_month_options(db: Session, *, today: dt.date | None = None) -> list[str]:
    on_date = today or uk_today()
    months = {
        on_date.strftime("%Y-%m"),
        previous_calendar_month(on_date).strftime("%Y-%m"),
    }
    for start in db.scalars(select(FeedOperatorRecord.period_start).distinct()).all():
        if start is not None:
            months.add(start.strftime("%Y-%m"))
    return sorted(months, reverse=True)


def operator_month_choices(db: Session, *, today: dt.date | None = None) -> list[dict[str, str]]:
    choices = []
    for key in operator_month_options(db, today=today):
        year, month = key.split("-")
        label = dt.date(int(year), int(month), 1).strftime("%B %Y")
        choices.append({"value": key, "label": label})
    return choices


def _shown_percent(value: float | None) -> float | None:
    if value is None:
        return None
    return float(f"{value:.1f}")


def feed_operator_report(db: Session, *, month: dt.date) -> dict[str, Any]:
    period_start, period_end = month_bounds(month.year, month.month)
    from services.feed_rations import grouped_feed_farm_name

    records = list(
        db.scalars(
            select(FeedOperatorRecord)
            .where(FeedOperatorRecord.period_start == period_start)
            .order_by(FeedOperatorRecord.farm_name, FeedOperatorRecord.operator_name)
        ).all()
    )
    sibling_names = []
    seen_farms: set[str] = set()
    for record in records:
        name = (record.farm_name or "").strip()
        key = name.casefold()
        if name and key not in seen_farms:
            seen_farms.add(key)
            sibling_names.append(name)
    grouped: dict[tuple[str, str], list[FeedOperatorRecord]] = {}
    for record in records:
        key = (record.farm_id or "", record.operator_id or (record.operator_name or "").casefold())
        grouped.setdefault(key, []).append(record)

    operators = []
    for rows in grouped.values():
        measured = [
            row
            for row in rows
            if row.accuracy_date is not None and row.accuracy_percent is not None
        ]
        errors = [abs(float(row.error_percent)) for row in measured if row.error_percent is not None]
        accuracies = [float(row.accuracy_percent) for row in measured]
        load_accuracy = sum(accuracies) / len(accuracies) if accuracies else None
        if errors:
            load_error = sum(errors) / len(errors)
        elif load_accuracy is not None:
            load_error = max(0.0, 100.0 - load_accuracy)
        else:
            load_error = None
        latest = max(measured, key=lambda row: row.accuracy_date) if measured else None
        latest_date = None
        if latest is not None and latest.accuracy_date is not None:
            latest_date = (
                f"{latest.accuracy_date.day} {latest.accuracy_date.strftime('%b')}"
            )
        if not measured or load_accuracy is None:
            continue
        stored_counts = [
            int(row.load_count) for row in rows if row.load_count is not None
        ]
        load_count = max(stored_counts) if stored_counts else None
        if load_count == 0:
            continue
        shown_accuracy = _shown_percent(load_accuracy)
        operators.append(
            {
                "farm_id": rows[0].farm_id,
                "farm_name": grouped_feed_farm_name(
                    rows[0].farm_name, sibling_names=sibling_names
                ),
                "operator_id": rows[0].operator_id,
                "operator_key": rows[0].operator_id or (rows[0].operator_name or ""),
                "operator_name": rows[0].operator_name,
                "load_accuracy": shown_accuracy,
                "load_error": _shown_percent(load_error),
                "fill": 0.0 if shown_accuracy is None else max(0.0, min(shown_accuracy, 100.0)),
                "load_count": load_count,
                "latest_accuracy": _shown_percent(
                    float(latest.accuracy_percent) if latest is not None else None
                ),
                "latest_date": latest_date,
                "days_loaded": len(measured),
                "tone": accuracy_tone(shown_accuracy),
                "latest_tone": accuracy_tone(
                    _shown_percent(
                        float(latest.accuracy_percent) if latest is not None else None
                    )
                ),
            }
        )
    tone_rank = {tone: index for index, (tone, _label) in enumerate(_OPERATOR_SECTIONS)}
    operators.sort(
        key=lambda row: (
            tone_rank.get(str(row["tone"]), len(tone_rank)),
            -(row["load_accuracy"] if row["load_accuracy"] is not None else -1.0),
            str(row["operator_name"] or "").casefold(),
        )
    )
    farms: list[dict[str, Any]] = []
    farm_index: dict[str, int] = {}
    for operator in operators:
        name = operator["farm_name"] or ""
        if name not in farm_index:
            farm_index[name] = len(farms)
            farms.append({"name": name, "operators": []})
        farms[farm_index[name]]["operators"].append(operator)
    sections = []
    for tone, label in _OPERATOR_SECTIONS:
        grouped = [row for row in operators if row["tone"] == tone]
        if grouped:
            sections.append({"tone": tone, "label": label, "operators": grouped})
    latest_import = None
    if records:
        stamps = [record.import_timestamp for record in records if record.import_timestamp]
        latest_import = max(stamps) if stamps else None
    return {
        "month": period_start.strftime("%Y-%m"),
        "month_label": period_start.strftime("%B %Y"),
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "farm_label": _farm_label([operator["farm_name"] for operator in operators]),
        "show_farm": len({operator["farm_name"] or "" for operator in operators}) > 1,
        "operators": operators,
        "farms": farms,
        "sections": sections,
        "row_count": len(operators),
        "latest_import": _fmt_when(latest_import),
        "source": "Feedlync mixes",
    }


LOW_LOAD_ACCURACY = 95.0


def _fmt_load_date(load_date: dt.date | None, started: dt.datetime | None) -> str:
    if started is not None:
        stamp = started
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=dt.timezone.utc)
        local = stamp.astimezone(_UK)
        return f"{local.day} {local.strftime('%b %Y')}"
    if load_date is None:
        return ""
    return f"{load_date.day} {load_date.strftime('%b %Y')}"


def _operator_tile_name(db: Session, period_start: dt.date, operator_key: str) -> str:
    """Name shown on the operator tile Mark clicked."""
    key = (operator_key or "").strip()
    if not key:
        return ""
    rows = list(
        db.scalars(
            select(FeedOperatorRecord).where(
                FeedOperatorRecord.period_start == period_start
            )
        ).all()
    )
    for row in rows:
        if (row.operator_id and row.operator_id == key) or (
            (row.operator_name or "").casefold() == key.casefold()
        ):
            name = (row.operator_name or "").strip()
            if name:
                return name
    return ""


def _shown_operator_name(tile_name: str, stored_name: str, operator_key: str) -> str:
    stored = (stored_name or "").strip()
    if stored.casefold() == "unnamed operator":
        stored = ""
    return tile_name or stored or operator_key


def _operator_matches_load(record: FeedOperatorLoadRecord, operator_key: str) -> bool:
    key = (operator_key or "").strip()
    if not key:
        return False
    if record.operator_id and record.operator_id == key:
        return True
    return (record.operator_name or "").casefold() == key.casefold()


def feed_operator_low_loads(
    db: Session, *, month: dt.date, operator_key: str
) -> dict[str, Any]:
    """Loads for one operator whose accuracy is under 95%."""
    period_start, _period_end = month_bounds(month.year, month.month)
    records = list(
        db.scalars(
            select(FeedOperatorLoadRecord)
            .where(FeedOperatorLoadRecord.period_start == period_start)
            .order_by(
                FeedOperatorLoadRecord.load_started_at,
                FeedOperatorLoadRecord.load_date,
                FeedOperatorLoadRecord.load_id,
            )
        ).all()
    )
    stored = [row for row in records if _operator_matches_load(row, operator_key)]
    loads = []
    for row in stored:
        accuracy = None if row.accuracy_percent is None else float(row.accuracy_percent)
        if accuracy is None or accuracy >= LOW_LOAD_ACCURACY:
            continue
        loads.append(
            {
                "load_id": row.load_id,
                "operator_id": row.operator_id,
                "operator_name": row.operator_name,
                "load_date": row.load_date.isoformat() if row.load_date else "",
                "date_label": _fmt_load_date(row.load_date, row.load_started_at),
                "feed_plan_name": row.feed_plan_name,
                "planned_kg": row.planned_kg,
                "loaded_kg": row.loaded_kg,
                "accuracy_percent": _shown_percent(accuracy),
            }
        )
    stored_name = stored[0].operator_name if stored else ""
    operator_name = _shown_operator_name(
        _operator_tile_name(db, period_start, operator_key),
        stored_name,
        operator_key,
    )
    for load in loads:
        load["operator_name"] = operator_name
    return {
        "operator_key": operator_key,
        "operator_name": operator_name,
        "loads": loads,
        "stored_count": len(stored),
        "has_load_rows": bool(records),
    }


def feed_operator_load_detail(
    db: Session, *, month: dt.date, operator_key: str, load_id: str
) -> dict[str, Any] | None:
    period_start, _period_end = month_bounds(month.year, month.month)
    record = db.scalars(
        select(FeedOperatorLoadRecord).where(
            FeedOperatorLoadRecord.period_start == period_start,
            FeedOperatorLoadRecord.load_id == load_id,
        )
    ).first()
    if record is None or not _operator_matches_load(record, operator_key):
        return None
    ingredients = list(
        db.scalars(
            select(FeedOperatorLoadIngredientRecord)
            .where(
                FeedOperatorLoadIngredientRecord.period_start == period_start,
                FeedOperatorLoadIngredientRecord.load_id == load_id,
            )
            .order_by(
                FeedOperatorLoadIngredientRecord.sort_order,
                FeedOperatorLoadIngredientRecord.ingredient_name,
            )
        ).all()
    )
    accuracy = None if record.accuracy_percent is None else float(record.accuracy_percent)
    operator_name = _shown_operator_name(
        _operator_tile_name(db, period_start, operator_key),
        record.operator_name or "",
        operator_key,
    )
    return {
        "load_id": record.load_id,
        "operator_name": operator_name,
        "date_label": _fmt_load_date(record.load_date, record.load_started_at),
        "feed_plan_name": record.feed_plan_name,
        "planned_kg": record.planned_kg,
        "loaded_kg": record.loaded_kg,
        "accuracy_percent": _shown_percent(accuracy),
        "ingredients": [
            {
                "ingredient_name": row.ingredient_name,
                "planned_kg": row.planned_kg,
                "loaded_kg": row.loaded_kg,
                "accuracy_percent": _shown_percent(
                    None if row.accuracy_percent is None else float(row.accuracy_percent)
                ),
            }
            for row in ingredients
        ],
    }


DMI_AVERAGE_DAYS = 30
# Same 6-day and 7-day windows Collections uses for its rolling-average lines.
DMI_CHART_ROLLING_DAYS = (6, 7)
DMI_GROUP_CHART_COLORS = {
    "milkers": "#1f7a4c",
    "close-up": "#1f3b5a",
    "far-off": "#c47a12",
    "bulling-heifer": "#6b3fa0",
    "in-calf-heifers": "#b45309",
    "youngstock": "#0f766e",
    "dry-cows": "#7c2d12",
    "other": "#4b5563",
}


def dmi_gauge_figures(daily: dict[dt.date, float]) -> dict[str, Any]:
    """Latest day's kg per cow, and the mean of the last 30 days that have one.

    Days without a figure are left out. They are not treated as zero. When
    fewer than 30 days have a figure, the average uses those days.
    """
    dates = sorted(day for day, value in daily.items() if value is not None)
    if not dates:
        return {"latest": None, "average": None, "latest_date": None, "day_count": 0}
    window = dates[-DMI_AVERAGE_DAYS:]
    values = [float(daily[day]) for day in window]
    latest_date = dates[-1]
    return {
        "latest": round(float(daily[latest_date]), 2),
        "average": round(sum(values) / len(values), 2),
        "latest_date": latest_date,
        "day_count": len(values),
    }


def _dmi_day_label(day: dt.date | None) -> str | None:
    if day is None:
        return None
    return f"{day.day} {day.strftime('%b')}"


def _mean_by_day(series: list[dict[dt.date, float]]) -> dict[dt.date, float]:
    buckets: dict[dt.date, list[float]] = {}
    for daily in series:
        for day, value in daily.items():
            if value is None:
                continue
            buckets.setdefault(day, []).append(float(value))
    return {day: sum(values) / len(values) for day, values in buckets.items()}


def _dmi_pen_views(pens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    views = []
    for pen in pens:
        figures = dmi_gauge_figures(pen["daily"])
        views.append(
            {
                "name": pen["name"],
                "latest": figures["latest"],
                "average": figures["average"],
                "latest_label": _dmi_day_label(figures["latest_date"]),
                "fill": 100.0 if figures["latest"] is not None else 0.0,
                "tone": "green",
                "ration_name": pen.get("ration_name") or "",
                "cow_count": pen.get("cow_count"),
                "total_fresh": pen.get("total_fresh"),
                "total_dm": pen.get("total_dm"),
                "dm_kg_per_cow": pen.get("dm_kg_per_cow"),
                "cost": pen.get("cost"),
            }
        )
    views.sort(key=lambda pen: (pen["name"] or "").casefold())
    return views


def _dmi_group_view(group_id: str, label: str, pens: list[dict[str, Any]]) -> dict[str, Any]:
    figures = dmi_gauge_figures(_mean_by_day([pen["daily"] for pen in pens]))
    pen_views = _dmi_pen_views(pens)
    return {
        "id": group_id,
        "label": label,
        "latest": figures["latest"],
        "average": figures["average"],
        "latest_label": _dmi_day_label(figures["latest_date"]),
        "fill": 100.0 if figures["latest"] is not None else 0.0,
        "tone": "green",
        "pen_count": len(pen_views),
        "pens": pen_views,
    }


def _dmi_groups(buckets: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    from services.feed_rations import DISPLAY_ORDER, _GROUP_LABELS

    # Same headings as Feed %'s, except Pre-Mixes. Those pens are filed in
    # the group they would have without that rule, so they still appear.
    return [
        _dmi_group_view(group_id, _GROUP_LABELS[group_id], buckets[group_id])
        for group_id in DISPLAY_ORDER
        if group_id != "pre-mixes" and buckets.get(group_id)
    ]


def _dmi_group_sections(farms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One section per group, with a ring for each farm that has that group.

    Farm order stays ALH, BNK, SFR, PRK, COF, then WeaverWood. A farm with
    no pens in the group is left out of that section.
    """
    from services.feed_rations import DISPLAY_ORDER, _GROUP_LABELS

    sections: list[dict[str, Any]] = []
    for group_id in DISPLAY_ORDER:
        if group_id == "pre-mixes":
            continue
        farm_rings: list[dict[str, Any]] = []
        for farm in farms:
            group = next(
                (item for item in farm.get("groups") or [] if item.get("id") == group_id),
                None,
            )
            if group is None:
                continue
            farm_rings.append(
                {
                    "id": farm["id"],
                    "name": farm["name"],
                    "group": group,
                }
            )
        if farm_rings:
            sections.append(
                {
                    "id": group_id,
                    "label": _GROUP_LABELS[group_id],
                    "farms": farm_rings,
                }
            )
    return sections


def _dmi_rations_by_pen(db: Session) -> dict[str, list[str]]:
    """Current Feed % ration names for each pen, keyed by pen name."""
    rations: dict[str, list[str]] = {}
    for record in db.scalars(select(FeedRateRecord)).all():
        key = (record.group_name or "").strip().casefold()
        ration = (record.ration_name or "").strip()
        if not key or not ration:
            continue
        names = rations.setdefault(key, [])
        if ration not in names:
            names.append(ration)
    return rations


def _dmi_feed_figures_by_pen(db: Session) -> dict[str, dict[str, Any]]:
    """Feed % figures for each pen, keyed by pen name.

    Uses the same pen view Feed %'s uses. A pen fed more than once is one
    set of figures: cows counted once, and fresh weight, dry matter, and
    cost added together. A missing figure stays missing.
    """
    from services.feed_rations import _merged_pen_view, _pen_view

    rows_by_pen: dict[str, list[FeedRateRecord]] = {}
    for record in db.scalars(select(FeedRateRecord)).all():
        key = (record.group_name or "").strip().casefold()
        if not key:
            continue
        rows_by_pen.setdefault(key, []).append(record)

    figures: dict[str, dict[str, Any]] = {}
    for key, rows in rows_by_pen.items():
        view = _pen_view(rows[0]) if len(rows) == 1 else _merged_pen_view(rows)
        figures[key] = {
            "ration_name": view["ration_name"],
            "cow_count": view["cow_count"],
            "total_fresh": view["total_fresh"],
            "total_dm": view["total_dm"],
            "dm_kg_per_cow": view["dm_kg_per_cow"],
            "cost": view["cost"],
        }
    return figures


def _dmi_group_for_pen(pen_name: str | None, rations_by_pen: dict[str, list[str]]) -> str:
    from services.feed_rations import classify_dmi_ration, dmi_group_rank

    rations = rations_by_pen.get((pen_name or "").strip().casefold()) or [None]
    groups = [classify_dmi_ration(ration, pen_name) for ration in rations]
    return min(groups, key=dmi_group_rank)


def dmi_chart_window(today: dt.date) -> tuple[dt.date, dt.date]:
    """Previous calendar month. The graphs show last month only."""
    previous = previous_calendar_month(today)
    return month_bounds(previous.year, previous.month)


def dmi_rolling_average(daily: dict[dt.date, float]) -> dict[dt.date, float]:
    """Collections rolling average: the mean of the 6-day and 7-day trailing means.

    Days without a figure are left out. They are not treated as zero. A day
    with no figure in either window is left out of the result.
    """
    dates = sorted(day for day, value in daily.items() if value is not None)
    result: dict[dt.date, float] = {}
    for index, day in enumerate(dates):
        parts: list[float] = []
        for window in DMI_CHART_ROLLING_DAYS:
            start = day - dt.timedelta(days=window - 1)
            samples = [
                float(daily[earlier])
                for earlier in dates[: index + 1]
                if start <= earlier <= day
            ]
            if samples:
                parts.append(sum(samples) / len(samples))
        if parts:
            result[day] = round(sum(parts) / len(parts), 2)
    return result


def _dmi_records_for_charts(
    db: Session, *, start: dt.date, end: dt.date
) -> list[FeedDmiRecord]:
    """Intake rows for the chart window, plus a few days before it.

    The extra days let the rolling average at the start of last month use
    the days just before the 1st, when those days are stored.
    """
    warmup = start - dt.timedelta(days=max(DMI_CHART_ROLLING_DAYS) - 1)
    pen_id = func.trim(FeedDmiRecord.pen_id)
    pen_name = func.trim(FeedDmiRecord.pen_name)
    return list(
        db.scalars(
            select(FeedDmiRecord)
            .where(FeedDmiRecord.intake_date >= warmup)
            .where(FeedDmiRecord.intake_date <= end)
            .where(FeedDmiRecord.dmi_kg_per_cow.is_not(None))
            .where(or_(pen_id != "", pen_name != ""))
            .order_by(FeedDmiRecord.intake_date, FeedDmiRecord.id)
        ).all()
    )


def _dmi_pens_from_records(records: list[FeedDmiRecord]) -> dict[str, dict[str, Any]]:
    pens: dict[str, dict[str, Any]] = {}
    for record in records:
        if record.dmi_kg_per_cow is None or record.intake_date is None:
            continue
        key = (record.pen_id or "").strip() or (record.pen_name or "").strip()
        if not key:
            continue
        pen = pens.get(key)
        if pen is None:
            pen = {
                "name": record.pen_name or key,
                "daily": {},
                "farm_name": record.farm_name or "",
            }
            pens[key] = pen
        if record.pen_name:
            pen["name"] = record.pen_name
        if record.farm_name:
            pen["farm_name"] = record.farm_name
        pen["daily"][record.intake_date] = float(record.dmi_kg_per_cow)
    return pens


def _dmi_group_daily(
    pens: list[dict[str, Any]],
) -> dict[str, dict[dt.date, float]]:
    """Mean kg per cow for each group on each day, the same mean the gauges use."""
    from services.feed_rations import DISPLAY_ORDER

    buckets: dict[str, list[dict[str, Any]]] = {}
    for pen in pens:
        buckets.setdefault(pen["group_id"], []).append(pen)
    return {
        group_id: _mean_by_day([pen["daily"] for pen in buckets[group_id]])
        for group_id in DISPLAY_ORDER
        if group_id != "pre-mixes" and buckets.get(group_id)
    }


def _dmi_chart_series(
    group_daily: dict[str, dict[dt.date, float]],
    *,
    start: dt.date,
    end: dt.date,
) -> tuple[list[str], list[dict[str, Any]]]:
    from services.feed_rations import DISPLAY_ORDER, _GROUP_LABELS

    labels: list[dt.date] = []
    seen: set[dt.date] = set()
    series: list[dict[str, Any]] = []
    for group_id in DISPLAY_ORDER:
        daily = group_daily.get(group_id)
        if not daily:
            continue
        rolled = {
            day: value
            for day, value in dmi_rolling_average(daily).items()
            if start <= day <= end
        }
        if not rolled:
            continue
        for day in rolled:
            if day not in seen:
                seen.add(day)
                labels.append(day)
        series.append(
            {
                "id": group_id,
                "label": f"{_GROUP_LABELS[group_id]} (rolling avg)",
                "color": DMI_GROUP_CHART_COLORS.get(group_id, "#555"),
                "values": rolled,
            }
        )
    labels.sort()
    label_keys = [day.isoformat() for day in labels]
    plotted = [
        {
            "id": item["id"],
            "label": item["label"],
            "color": item["color"],
            "values": [item["values"].get(day) for day in labels],
        }
        for item in series
    ]
    return label_keys, plotted


def _dmi_charts(
    db: Session,
    *,
    today: dt.date,
    rations_by_pen: dict[str, list[str]],
) -> list[dict[str, Any]]:
    """Last-month graphs: all farms, then ALH, BNK, SFR, PRK, COF, and WeaverWood.

    Each line is one Dry Matter Intake group. The daily figure is the mean
    of that group's pens, the same mean the gauges use, then the Collections
    rolling average.
    """
    from services.feed_rations import (
        FEED_FARM_OPTIONS,
        feed_farm_code,
        feed_farm_display_name,
    )

    start, end = dmi_chart_window(today)
    records = _dmi_records_for_charts(db, start=start, end=end)
    pens = list(_dmi_pens_from_records(records).values())
    for pen in pens:
        pen["group_id"] = _dmi_group_for_pen(pen["name"], rations_by_pen)
        rations = rations_by_pen.get((pen["name"] or "").strip().casefold()) or []
        pen["farm_code"] = feed_farm_code(
            pen["name"],
            farm_name=pen.get("farm_name"),
            ration_name=rations[0] if rations else None,
        )

    charts = []
    scopes = [("all", "All farms", None)] + [
        (farm_code, feed_farm_display_name(farm_code), farm_code)
        for farm_code in FEED_FARM_OPTIONS
    ]
    for chart_id, title, farm_code in scopes:
        scoped = pens if farm_code is None else [
            pen for pen in pens if pen["farm_code"] == farm_code
        ]
        labels, series = _dmi_chart_series(
            _dmi_group_daily(scoped), start=start, end=end
        )
        charts.append(
            {
                "id": chart_id,
                "title": title,
                "canvas_id": f"chart-dmi-{chart_id.lower()}",
                "labels": labels,
                "series": series,
            }
        )
    return charts


def _dmi_records_for_gauges(db: Session, *, today: dt.date) -> list[FeedDmiRecord]:
    """Latest 30 days that have a figure, for each pen.

    Older days cannot change a gauge: the centre is the newest day and the
    average is those 30 days. A page load must not pull every stored day into
    the web worker.
    """
    pen_id = func.trim(FeedDmiRecord.pen_id)
    pen_name = func.trim(FeedDmiRecord.pen_name)
    pen_key = case((pen_id != "", pen_id), else_=pen_name)
    date_rank = func.dense_rank().over(
        partition_by=pen_key,
        order_by=FeedDmiRecord.intake_date.desc(),
    )
    ranked = (
        select(FeedDmiRecord.id.label("id"), date_rank.label("date_rank"))
        .where(FeedDmiRecord.intake_date <= today)
        .where(FeedDmiRecord.dmi_kg_per_cow.is_not(None))
        .where(or_(pen_id != "", pen_name != ""))
        .subquery()
    )
    return list(
        db.scalars(
            select(FeedDmiRecord)
            .join(ranked, FeedDmiRecord.id == ranked.c.id)
            .where(ranked.c.date_rank <= DMI_AVERAGE_DAYS)
            .order_by(FeedDmiRecord.intake_date, FeedDmiRecord.id)
        ).all()
    )


def feed_dmi_report(
    db: Session,
    *,
    today: dt.date | None = None,
    selected_group: str | None = None,
    selected_farm: str | None = None,
) -> dict[str, Any]:
    """Gauge cards for dry matter intake, grouped like Feed %'s.

    The centre number is kg per cow on the last day that has a figure. The
    number under it is the average of the last 30 days that have a figure.
    December is included when those days are in December. There is no target.
    Headings match Feed %'s, including In Calf Heifers, except there is no
    Pre-Mixes group. The herd row is one ring per group. Below that, each
    group is a section with one ring per farm that has the group. Farm
    rings use the farm named in the pen (Bank is BNK, CO is COF, Parkes is
    PRK, SFR is SFR, ALH is ALH). WeaverWood is its own farm. WW, including
    WW1, is WeaverWood. Dorfold pens sit with ALH.
    """
    from services.feed_rations import (
        FEED_FARM_OPTIONS,
        feed_farm_code,
        feed_farm_display_name,
    )

    on_date = today or uk_today()
    records = _dmi_records_for_gauges(db, today=on_date)
    rations_by_pen = _dmi_rations_by_pen(db)
    feed_figures_by_pen = _dmi_feed_figures_by_pen(db)
    pens: dict[str, dict[str, Any]] = {}
    for record in records:
        if record.dmi_kg_per_cow is None or record.intake_date is None:
            continue
        key = (record.pen_id or "").strip() or (record.pen_name or "").strip()
        if not key:
            continue
        pen = pens.get(key)
        if pen is None:
            pen = {
                "name": record.pen_name or key,
                "daily": {},
                "farm_name": record.farm_name or "",
            }
            pens[key] = pen
        if record.pen_name:
            pen["name"] = record.pen_name
        if record.farm_name:
            pen["farm_name"] = record.farm_name
        pen["daily"][record.intake_date] = float(record.dmi_kg_per_cow)

    herd_buckets: dict[str, list[dict[str, Any]]] = {}
    farm_buckets: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for pen in pens.values():
        figures = feed_figures_by_pen.get((pen["name"] or "").strip().casefold()) or {}
        pen["ration_name"] = figures.get("ration_name") or ""
        pen["cow_count"] = figures.get("cow_count")
        pen["total_fresh"] = figures.get("total_fresh")
        pen["total_dm"] = figures.get("total_dm")
        pen["dm_kg_per_cow"] = figures.get("dm_kg_per_cow")
        pen["cost"] = figures.get("cost")
        group_id = _dmi_group_for_pen(pen["name"], rations_by_pen)
        herd_buckets.setdefault(group_id, []).append(pen)
        farm_code = feed_farm_code(
            pen["name"],
            farm_name=pen.get("farm_name"),
            ration_name=pen.get("ration_name"),
        )
        if farm_code:
            farm_buckets.setdefault(farm_code, {}).setdefault(group_id, []).append(pen)

    groups = _dmi_groups(herd_buckets)
    farms = [
        {
            "id": farm_code,
            "name": feed_farm_display_name(farm_code),
            "groups": _dmi_groups(farm_buckets[farm_code]),
        }
        for farm_code in FEED_FARM_OPTIONS
        if farm_buckets.get(farm_code)
    ]
    group_sections = _dmi_group_sections(farms)
    farm = next((item for item in farms if item["id"] == selected_farm), None)
    farm_groups = {group["id"] for group in farm["groups"]} if farm else set()
    selected = selected_group if farm and selected_group in farm_groups else None
    latest_date = None
    for pen in pens.values():
        for day in pen["daily"]:
            if latest_date is None or day > latest_date:
                latest_date = day
    latest_import = db.scalar(
        select(func.max(FeedDmiRecord.import_timestamp)).where(
            FeedDmiRecord.intake_date <= on_date
        )
    )
    return {
        "groups": groups,
        "farms": farms,
        "group_sections": group_sections,
        "selected_group": selected,
        "selected_farm": farm["id"] if selected else None,
        "farm_label": _farm_label([record.farm_name for record in records]),
        "through_label": (
            f"{latest_date.day} {latest_date.strftime('%B %Y')}" if latest_date else None
        ),
        "row_count": len(pens),
        "latest_import": _fmt_when(latest_import),
        "source": "Feedlync Intake",
        "charts": _dmi_charts(db, today=on_date, rations_by_pen=rations_by_pen),
        "chart_month_label": dmi_chart_window(on_date)[0].strftime("%B %Y"),
        "ww_names_are_weaverwood": True,
    }
