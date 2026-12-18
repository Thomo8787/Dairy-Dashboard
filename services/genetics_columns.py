"""Shared displayed-column sets for the Genetics tables.

One set for Bull Search and one set for the female tables
(Females and Embryo Calves). A missing row means the page keeps
its current default columns until a browser posts the columns it
already had stored locally.
"""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from services.database import AppSetting

BULL_COLUMNS_KEY = "genetics.bull_columns"
FEMALE_COLUMNS_KEY = "genetics.female_columns"

_MAX_KEYS = 400
_KEY_RE = re.compile(r"^[A-Za-z0-9_%]{1,80}$")


def normalise_column_keys(raw: Any) -> list[str]:
    """Keep trait keys the tables can show. Drop anything else."""
    if not isinstance(raw, list):
        return []
    keys: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if len(keys) >= _MAX_KEYS:
            break
        if not isinstance(item, str) or _KEY_RE.fullmatch(item) is None:
            continue
        if item in seen:
            continue
        seen.add(item)
        keys.append(item)
    return keys


def load_column_keys(db: Session, key: str) -> list[str] | None:
    """Return the saved keys, or None when nothing has been stored yet."""
    row = db.scalar(select(AppSetting).where(AppSetting.key == key))
    if row is None or not (row.value or "").strip():
        return None
    try:
        parsed = json.loads(row.value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, list):
        return None
    return normalise_column_keys(parsed)


def save_column_keys(db: Session, key: str, raw: Any) -> list[str]:
    keys = normalise_column_keys(raw)
    payload = json.dumps(keys, ensure_ascii=False, separators=(",", ":"))
    row = db.scalar(select(AppSetting).where(AppSetting.key == key))
    if row is None:
        db.add(AppSetting(key=key, value=payload))
    else:
        row.value = payload
    db.commit()
    return keys


def claim_column_keys(db: Session, key: str, raw: Any) -> list[str]:
    """Store keys when this table has no set yet. Leave an existing set alone."""
    existing = load_column_keys(db, key)
    if existing is not None:
        return existing
    keys = normalise_column_keys(raw)
    payload = json.dumps(keys, ensure_ascii=False, separators=(",", ":"))
    row = db.scalar(select(AppSetting).where(AppSetting.key == key))
    if row is not None:
        row.value = payload
        db.commit()
        return keys
    db.add(AppSetting(key=key, value=payload))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        kept = load_column_keys(db, key)
        return kept if kept is not None else keys
    return keys
