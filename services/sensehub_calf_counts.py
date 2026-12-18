"""SenseHub calf counts for the Dairy calves tile and today's homepage count.

The count is the number of animals aged 86 days or under on the Young
Stock Health by Age All report. That is the list this app already saves.

Each row in sensehub_youngstock_health is one animal at one sample time.
A day with samples uses the latest sample that day. That day's count is
stored in sensehub_calf_daily_counts. A day with no sample is left out.

The report snapshot keeps only the latest pull. When that pull's day has
no sample and the rows carry an age, that day's count is stored too.
Earlier days are not filled in.

The table keeps only the last 30 days. Rows older than that are deleted
when the count is stored or the tile is read.

The main figure is the average of those stored daily counts over the last
7 days. The line underneath is the same average over the last 30 days.
A day with no stored count is left out. An animal with no age, or older
than 86 days, is not counted. 86 days is included.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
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
_RECENT_DAYS = 7
_HISTORY_DAYS = 30


def herd_summary_missing_sensehub_calves(summary: Any) -> bool:
    """True when a saved Home snapshot has no SenseHub calf count."""
    if not isinstance(summary, dict):
        return True
    young = summary.get("youngstock")
    return not (isinstance(young, dict) and "sensehub" in young)


def herd_summary_sensehub_windows_are_stale(summary: Any) -> bool:
    """True when a saved Home snapshot still has the old 90-day SenseHub figure."""
    if not isinstance(summary, dict):
        return False
    calves = summary.get("calves")
    young = summary.get("youngstock")
    for row in (calves, young):
        if not isinstance(row, dict) or "sensehub" not in row:
            continue
        if "sensehub_avg_30" not in row or "sensehub_avg_90" in row:
            return True
        as_of = row.get("sensehub_as_of")
        today = dt.datetime.now(_UK).date().isoformat()
        if as_of != today:
            return True
    return False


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
    stale = (
        "sensehub_avg_90",
        "sensehub_avg_90_title",
        "sensehub_days_90",
    )
    if isinstance(calves, dict):
        calves.update(tile)
        for key in stale:
            calves.pop(key, None)
    if isinstance(youngstock, dict):
        youngstock.update(tile)
        for key in stale:
            youngstock.pop(key, None)


def sensehub_today_count(db: Session, *, today: dt.date | None = None) -> dict[str, Any]:
    """Animals on today's sample with a health index of 86 or below.

    The index is ``SenseHubYoungstockHealth.health_index``, saved from the
    SenseHub column ``YoungStockHealthIndex``. The latest sample today is
    the list. An older day is not used. A report snapshot is used only when
    today has no saved sample and that pull includes the health index.
    """
    today = today or dt.datetime.now(_UK).date()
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
    """Average calves aged 86 days or below, last 7 days and last 30 days."""
    today = today or dt.datetime.now(_UK).date()
    remember_snapshot_count(db, today=today)
    recent_start = today - dt.timedelta(days=_RECENT_DAYS - 1)
    history_start = today - dt.timedelta(days=_HISTORY_DAYS - 1)
    counts = stored_young_calf_daily_counts(db, since=history_start, until=today)
    recent = [counts[day] for day in sorted(counts) if recent_start <= day <= today]
    history = [counts[day] for day in sorted(counts) if history_start <= day <= today]
    if recent:
        main: float | None = _average(recent)
        title = (
            "Average number of calves aged 86 days or below, per day, "
            f"over the last 7 days ({main:g}). "
            f"{len(recent)} stored days. Days with no sample are left out."
        )
    else:
        main = None
        title = (
            "No stored SenseHub sample in the last 7 days with calves "
            "aged 86 days or below."
        )
    if history:
        average_30: float | None = _average(history)
        title_30 = (
            "Same daily average over the last 30 days "
            f"({average_30:g} across {len(history)} stored days). "
            "Days with no sample are left out."
        )
    else:
        average_30 = None
        title_30 = "No stored SenseHub sample in the last 30 days."
    return {
        "sensehub": main,
        "sensehub_title": title,
        "sensehub_avg_30": average_30,
        "sensehub_avg_30_title": title_30,
        "sensehub_days_7": len(recent),
        "sensehub_days_30": len(history),
        "sensehub_as_of": today.isoformat(),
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


def remember_snapshot_count(db: Session, *, today: dt.date | None = None) -> None:
    """Store the last 30 days of animals aged 86 or under, then drop older rows.

    A day with a health sample uses the latest sample that day. A day with
    no sample uses the report snapshot only when that pull is for the same
    day and its rows carry an age. A day that was never pulled is not
    created. Rows older than 30 days, and rows after today, are deleted.
    """
    today = today or dt.datetime.now(_UK).date()
    history_start = today - dt.timedelta(days=_HISTORY_DAYS - 1)
    counts = young_calf_daily_counts(db, since=history_start)
    snapshot_day, snapshot_count = _snapshot_young_count(db)
    if (
        snapshot_day is not None
        and snapshot_count is not None
        and history_start <= snapshot_day <= today
        and snapshot_day not in counts
    ):
        counts[snapshot_day] = snapshot_count
    recorded_at = dt.datetime.now(_UK).replace(tzinfo=None)
    existing_rows = {
        row.day: row
        for row in db.scalars(select(SenseHubCalfDailyCount)).all()
        if row.day is not None
    }
    for day, count in counts.items():
        if day < history_start or day > today:
            continue
        existing = existing_rows.get(day)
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
    db.execute(
        delete(SenseHubCalfDailyCount).where(
            (SenseHubCalfDailyCount.day < history_start)
            | (SenseHubCalfDailyCount.day > today)
        )
    )
    stale_days = [
        day
        for day in existing_rows
        if history_start <= day <= today and day not in counts
    ]
    if stale_days:
        db.execute(
            delete(SenseHubCalfDailyCount).where(SenseHubCalfDailyCount.day.in_(stale_days))
        )
    db.flush()


def stored_young_calf_daily_counts(
    db: Session,
    *,
    since: dt.date | None = None,
    until: dt.date | None = None,
) -> dict[dt.date, int]:
    """Stored daily counts of animals aged 86 or under."""
    stmt = select(SenseHubCalfDailyCount)
    if since is not None:
        stmt = stmt.where(SenseHubCalfDailyCount.day >= since)
    if until is not None:
        stmt = stmt.where(SenseHubCalfDailyCount.day <= until)
    counts: dict[dt.date, int] = {}
    for row in db.scalars(stmt).all():
        if row.day is None or row.calf_count is None:
            continue
        counts[row.day] = int(row.calf_count)
    return counts


def merged_daily_counts(db: Session, *, since: dt.date | None = None) -> dict[dt.date, int]:
    """Sample days, with a stored snapshot day only where no sample exists."""
    counts = young_calf_daily_counts(db, since=since)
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
    passes the start of its 30-day window.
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
