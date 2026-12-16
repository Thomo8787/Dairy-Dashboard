"""SenseHub calf counts for the Dairy calves tile and today's homepage count.

The count is the number of animals on the Young Stock Health by Age All
report. That is the list this app already saves.

Each row in sensehub_youngstock_health is one animal at one sample time.
A day with samples uses the latest sample that day. Those days are the
history. A day with no sample is left out.

The report snapshot keeps only the latest pull. When that pull's day has
no sample, the count is stored on that day in sensehub_calf_daily_counts
and later pulls add their own day. Earlier days are not filled in.

The main figure is the average number of calves aged 86 days or below,
per stored day, over the last 30 days. The line underneath is that same
daily average over the 90 days before that. A day with no sample is left
out. An animal with no age, or older than 86 days, is not counted. 86 days
is included.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from services.database import (
    SenseHubCalfDailyCount,
    SenseHubReportSnapshot,
    SenseHubYoungstockHealth,
)
from services.sensehub_api import DEFAULT_REPORT, compact_report_name
from services.sensehub_youngstock import DEFAULT_THRESHOLD, _to_float, normalize_animal_id

_UK = ZoneInfo("Europe/London")
_MAX_CALF_AGE_DAYS = 86
_RECENT_DAYS = 30
_PRIOR_DAYS = 90


def herd_summary_missing_sensehub_calves(summary: Any) -> bool:
    """True when a saved Home snapshot has no SenseHub calf count."""
    if not isinstance(summary, dict):
        return True
    young = summary.get("youngstock")
    return not (isinstance(young, dict) and "sensehub" in young)


def apply_sensehub_calf_tile(
    db: Session,
    youngstock: dict[str, Any] | None,
    *,
    today: dt.date | None = None,
    calves: dict[str, Any] | None = None,
) -> None:
    """Put the calf count on Dairy calves, and keep the key on youngstock.

    The Dairy calves tile reads ``calves``. The youngstock key is what a
    saved Home snapshot uses to avoid rebuilding on every read.
    """
    tile = sensehub_calf_tile(db, today=today)
    if isinstance(calves, dict):
        calves.update(tile)
    if isinstance(youngstock, dict):
        youngstock.update(tile)


def sensehub_today_count(db: Session, *, today: dt.date | None = None) -> dict[str, Any]:
    """Animals on today's sample with a health index of 86 or below.

    The index is ``SenseHubYoungstockHealth.health_index``, saved from the
    SenseHub column ``YoungStockHealthIndex``. The latest sample today is
    the list. An older day is not used. A report snapshot is used only when
    today has no saved sample and that pull includes the health index.
    """
    today = today or dt.datetime.now(_UK).date()
    remember_snapshot_count(db)
    limit = _threshold_label(DEFAULT_THRESHOLD)
    sampled_at = _latest_sample_on(db, today)
    if sampled_at is not None:
        count: int | None = _health_index_count(db, sampled_at, DEFAULT_THRESHOLD)
    else:
        count = _snapshot_health_index_count(db, today, DEFAULT_THRESHOLD)
    if count is None:
        title = "No SenseHub health index is stored for today."
    else:
        title = (
            "Number of animals on today's latest SenseHub sample "
            f"with a health index of {limit} or below."
        )
    return {"count": count, "title": title, "subtitle": f"{limit} or below"}


def _threshold_label(threshold: float) -> str:
    number = float(threshold)
    if number.is_integer():
        return str(int(number))
    return f"{number:g}"


def _latest_sample_on(db: Session, day: dt.date) -> dt.datetime | None:
    start = dt.datetime(day.year, day.month, day.day)
    end = start + dt.timedelta(days=1)
    return db.scalar(
        select(func.max(SenseHubYoungstockHealth.sampled_at)).where(
            SenseHubYoungstockHealth.sampled_at >= start,
            SenseHubYoungstockHealth.sampled_at < end,
        )
    )


def _health_index_count(db: Session, sampled_at: dt.datetime, threshold: float) -> int:
    counted = db.scalar(
        select(func.count())
        .select_from(SenseHubYoungstockHealth)
        .where(SenseHubYoungstockHealth.sampled_at == sampled_at)
        .where(SenseHubYoungstockHealth.health_index.is_not(None))
        .where(SenseHubYoungstockHealth.health_index <= threshold)
    )
    return int(counted or 0)


def _snapshot_health_index_count(
    db: Session, day: dt.date, threshold: float
) -> int | None:
    """Animals at or below the index on today's report pull, when no sample exists."""
    snapshot = _youngstock_snapshot(db)
    if snapshot is None or _uk_day(snapshot.fetched_at) != day:
        return None
    payload = snapshot.payload if isinstance(snapshot.payload, dict) else {}
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return None
    saw_index = False
    seen: set[str] = set()
    count = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        if "YoungStockHealthIndex" in row:
            raw = row["YoungStockHealthIndex"]
        elif "health_index" in row:
            raw = row["health_index"]
        else:
            continue
        saw_index = True
        animal_id = normalize_animal_id(
            row.get("AnimalID") or row.get("animal_id") or row.get("raw_animal_id")
        )
        if not animal_id or animal_id in seen:
            continue
        seen.add(animal_id)
        value = _to_float(raw)
        if value is not None and value <= threshold:
            count += 1
    if not saw_index:
        return None
    return count


def sensehub_calf_tile(db: Session, *, today: dt.date | None = None) -> dict[str, Any]:
    """Average calves aged 86 days or below, last 30 days and the 90 before."""
    today = today or dt.datetime.now(_UK).date()
    remember_snapshot_count(db)
    recent_start = today - dt.timedelta(days=_RECENT_DAYS - 1)
    prior_start = recent_start - dt.timedelta(days=_PRIOR_DAYS)
    # Grouping the whole sample history held a sync worker on every Home load.
    counts = young_calf_daily_counts(db, since=prior_start)
    snapshot_day, snapshot_count = _snapshot_young_count(db)
    if (
        snapshot_day is not None
        and snapshot_count is not None
        and prior_start <= snapshot_day <= today
        and snapshot_day not in counts
    ):
        counts[snapshot_day] = snapshot_count
    recent = [counts[day] for day in sorted(counts) if recent_start <= day <= today]
    prior = [counts[day] for day in sorted(counts) if prior_start <= day < recent_start]
    if recent:
        main: float | None = _average(recent)
        title = (
            "Average number of calves aged 86 days or below, per day, "
            f"over the last 30 days ({main:g}). "
            f"{len(recent)} stored days. Days with no sample are left out."
        )
    else:
        main = None
        title = (
            "No stored SenseHub sample in the last 30 days with calves "
            "aged 86 days or below."
        )
    if prior:
        average_90: float | None = _average(prior)
        title_90 = (
            "Same daily average over the 90 days before that "
            f"({average_90:g} across {len(prior)} stored days). "
            "Days with no sample are left out."
        )
    else:
        average_90 = None
        title_90 = "No stored SenseHub sample in the 90 days before the last 30."
    return {
        "sensehub": main,
        "sensehub_title": title,
        "sensehub_avg_90": average_90,
        "sensehub_avg_90_title": title_90,
        "sensehub_days_30": len(recent),
        "sensehub_days_90": len(prior),
    }


def young_calf_daily_counts(db: Session, *, since: dt.date | None = None) -> dict[dt.date, int]:
    """Calves aged 86 days or below on the latest sample of each stored day.

    The latest sample that day is the list, including when it has no calf
    of that age. An animal with no age is left out. 86 days is included.
    """
    latest = _latest_sample_times(db, since=since)
    if not latest:
        return {}
    stmt = (
        select(SenseHubYoungstockHealth.sampled_at, func.count())
        .where(SenseHubYoungstockHealth.sampled_at.in_(list(latest.values())))
        .where(SenseHubYoungstockHealth.age_days.is_not(None))
        .where(SenseHubYoungstockHealth.age_days >= 0)
        .where(SenseHubYoungstockHealth.age_days <= _MAX_CALF_AGE_DAYS)
    )
    if since is not None:
        stmt = stmt.where(
            SenseHubYoungstockHealth.sampled_at >= dt.datetime.combine(since, dt.time.min)
        )
    counted = db.execute(stmt.group_by(SenseHubYoungstockHealth.sampled_at)).all()
    by_time = {sampled_at: int(count or 0) for sampled_at, count in counted}
    return {day: by_time.get(sampled_at, 0) for day, sampled_at in latest.items()}


def _latest_sample_times(db: Session, *, since: dt.date | None) -> dict[dt.date, dt.datetime]:
    stmt = select(SenseHubYoungstockHealth.sampled_at)
    if since is not None:
        stmt = stmt.where(
            SenseHubYoungstockHealth.sampled_at >= dt.datetime.combine(since, dt.time.min)
        )
    latest: dict[dt.date, dt.datetime] = {}
    for sampled_at in db.scalars(stmt).all():
        if sampled_at is None:
            continue
        day = sampled_at.date()
        previous = latest.get(day)
        if previous is None or sampled_at > previous:
            latest[day] = sampled_at
    return latest


def _snapshot_young_count(db: Session) -> tuple[dt.date | None, int | None]:
    """Young calves on the latest report pull, when that day has no sample.

    The pull counts only when its rows carry an age. A stored total with no
    ages is not used.
    """
    snapshot = _youngstock_snapshot(db)
    if snapshot is None:
        return None, None
    day = _uk_day(snapshot.fetched_at)
    if day is None or _latest_sample_on(db, day) is not None:
        return day, None
    payload = snapshot.payload if isinstance(snapshot.payload, dict) else {}
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return day, None
    saw_age = False
    seen: set[str] = set()
    count = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        if "AgeInDays" in row:
            raw = row["AgeInDays"]
        elif "age_days" in row:
            raw = row["age_days"]
        else:
            continue
        saw_age = True
        animal_id = normalize_animal_id(
            row.get("AnimalID") or row.get("animal_id") or row.get("raw_animal_id")
        )
        if not animal_id or animal_id in seen:
            continue
        seen.add(animal_id)
        age = _to_int(raw)
        if age is not None and 0 <= age <= _MAX_CALF_AGE_DAYS:
            count += 1
    if not saw_age:
        return day, None
    return day, count


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or not number.is_integer():
        return None
    return int(number)


def remember_snapshot_count(db: Session) -> None:
    """Store the latest Young Stock Health snapshot on the day it was pulled.

    A day that already has a health sample is left to that sample. A day
    that was never pulled is not created.
    """
    snapshot = _youngstock_snapshot(db)
    if snapshot is None:
        return
    count = _snapshot_count(snapshot)
    day = _uk_day(snapshot.fetched_at)
    if count is None or day is None:
        return
    if _latest_sample_on(db, day) is not None:
        return
    existing = db.scalar(
        select(SenseHubCalfDailyCount).where(SenseHubCalfDailyCount.day == day)
    )
    recorded_at = dt.datetime.now(_UK).replace(tzinfo=None)
    if existing is None:
        db.add(
            SenseHubCalfDailyCount(
                day=day,
                calf_count=count,
                recorded_at=recorded_at,
            )
        )
    elif existing.calf_count != count:
        existing.calf_count = count
        existing.recorded_at = recorded_at
    db.flush()


def merged_daily_counts(db: Session, *, since: dt.date | None = None) -> dict[dt.date, int]:
    """Sample days, with a stored snapshot day only where no sample exists."""
    counts = sample_daily_counts(db, since=since)
    stored = select(SenseHubCalfDailyCount)
    if since is not None:
        stored = stored.where(SenseHubCalfDailyCount.day >= since)
    rows = db.scalars(stored).all()
    for row in rows:
        if row.day is None or row.calf_count is None:
            continue
        counts.setdefault(row.day, int(row.calf_count))
    return counts


def sample_daily_counts(db: Session, *, since: dt.date | None = None) -> dict[dt.date, int]:
    """Animals on the latest Young Stock Health sample of each stored day.

    ``since`` limits the scan to samples on or after that day. The calf tile
    passes the start of its 90-day window.
    """
    stmt = select(
        SenseHubYoungstockHealth.sampled_at,
        func.count(),
    )
    if since is not None:
        stmt = stmt.where(
            SenseHubYoungstockHealth.sampled_at
            >= dt.datetime.combine(since, dt.time.min)
        )
    grouped = db.execute(stmt.group_by(SenseHubYoungstockHealth.sampled_at)).all()
    latest: dict[dt.date, tuple[dt.datetime, int]] = {}
    for sampled_at, count in grouped:
        if sampled_at is None:
            continue
        day = sampled_at.date()
        previous = latest.get(day)
        if previous is None or sampled_at > previous[0]:
            latest[day] = (sampled_at, int(count or 0))
    return {day: count for day, (_sampled_at, count) in latest.items()}


def _average(values: list[int]) -> float:
    return round(sum(values) / len(values), 1)


def _uk_day(when: dt.datetime | None) -> dt.date | None:
    """Calendar day in Europe/London. Naive times are already UK wall clock."""
    if when is None:
        return None
    if when.tzinfo is None:
        return when.date()
    return when.astimezone(_UK).date()


def _youngstock_snapshot(db: Session) -> SenseHubReportSnapshot | None:
    """The Young Stock Health snapshot, without loading every other report."""
    expected = compact_report_name(DEFAULT_REPORT)
    rows = db.execute(
        select(
            SenseHubReportSnapshot.id,
            SenseHubReportSnapshot.report_name,
            SenseHubReportSnapshot.title,
        )
    ).all()
    for row in rows:
        name = compact_report_name(row.report_name)
        title = compact_report_name(row.title)
        if name == expected or title == expected:
            return db.get(SenseHubReportSnapshot, row.id)
    return None


def _snapshot_count(snapshot: SenseHubReportSnapshot) -> int | None:
    payload = snapshot.payload if isinstance(snapshot.payload, dict) else {}
    rows = payload.get("rows")
    if isinstance(rows, list):
        counted = _count_animal_rows(rows)
        if counted or not rows:
            return counted
        if snapshot.row_count:
            return int(snapshot.row_count)
        return 0
    if snapshot.row_count is None:
        return None
    return int(snapshot.row_count)


def _count_animal_rows(rows: list[Any]) -> int:
    """Distinct calf ids, using the same id rule as a saved health sample."""
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        animal_id = normalize_animal_id(
            row.get("AnimalID") or row.get("animal_id") or row.get("raw_animal_id")
        )
        if animal_id:
            seen.add(animal_id)
    return len(seen)
