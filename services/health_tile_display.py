"""The Health tile figure a user last chose: count, percent, or both."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import AppSetting

HEALTH_TILE_DISPLAYS = ("count", "percent", "both")


def _key(user_id: int) -> str:
    return f"health_tile_display.user.{int(user_id)}"


def health_tile_display(db: Session, user_id: int) -> str:
    """``count`` until this user has chosen percent or both."""
    row = db.scalar(select(AppSetting).where(AppSetting.key == _key(user_id)))
    if row is None:
        return "count"
    mode = (row.value or "").strip().lower()
    if mode in HEALTH_TILE_DISPLAYS:
        return mode
    return "count"


def save_health_tile_display(db: Session, user_id: int, mode: str | None) -> str:
    """Store ``count``, ``percent``, or ``both`` for this user only."""
    chosen = (mode or "").strip().lower()
    if chosen not in HEALTH_TILE_DISPLAYS:
        raise ValueError("Choose count, percent, or both.")
    key = _key(user_id)
    row = db.scalar(select(AppSetting).where(AppSetting.key == key))
    if row is None:
        db.add(AppSetting(key=key, value=chosen))
    else:
        row.value = chosen
    db.flush()
    return chosen
