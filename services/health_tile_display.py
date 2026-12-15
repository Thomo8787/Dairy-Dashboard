"""The Health tile figure a user last chose: count, percent, or both.

Cow Health also keeps the period a user last chose: the last 30 days
(with the comparison underneath) or the 12-month total.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import AppSetting

HEALTH_TILE_DISPLAYS = ("count", "percent", "both")
HEALTH_TILE_PERIODS = ("30_days", "12_month")


def _key(user_id: int) -> str:
    return f"health_tile_display.user.{int(user_id)}"


def _period_key(user_id: int) -> str:
    return f"health_tile_period.user.{int(user_id)}"


def _read(db: Session, key: str, allowed: tuple[str, ...]) -> str:
    row = db.scalar(select(AppSetting).where(AppSetting.key == key))
    if row is None:
        return allowed[0]
    value = (row.value or "").strip().lower()
    return value if value in allowed else allowed[0]


def _save(db: Session, key: str, value: str) -> None:
    row = db.scalar(select(AppSetting).where(AppSetting.key == key))
    if row is None:
        db.add(AppSetting(key=key, value=value))
    else:
        row.value = value
    db.flush()


def health_tile_display(db: Session, user_id: int) -> str:
    """``count`` until this user has chosen percent or both."""
    return _read(db, _key(user_id), HEALTH_TILE_DISPLAYS)


def save_health_tile_display(db: Session, user_id: int, mode: str | None) -> str:
    """Store ``count``, ``percent``, or ``both`` for this user only."""
    chosen = (mode or "").strip().lower()
    if chosen not in HEALTH_TILE_DISPLAYS:
        raise ValueError("Choose count, percent, or both.")
    _save(db, _key(user_id), chosen)
    return chosen


def health_tile_period(db: Session, user_id: int) -> str:
    """``30_days`` until this user has chosen the 12-month view."""
    return _read(db, _period_key(user_id), HEALTH_TILE_PERIODS)


def save_health_tile_period(db: Session, user_id: int, period: str | None) -> str:
    """Store ``30_days`` or ``12_month`` for this user only."""
    chosen = (period or "").strip().lower()
    if chosen not in HEALTH_TILE_PERIODS:
        raise ValueError("Choose 30 days or 12 months.")
    _save(db, _period_key(user_id), chosen)
    return chosen
