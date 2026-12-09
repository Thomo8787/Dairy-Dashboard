"""Shared green and red thresholds for the Genetics tables.

One palette for Bull Search and one palette for the female tables
(Females and Embryo Calves). A missing row means nothing is coloured.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import AppSetting

BULL_COLOURS_KEY = "genetics.bull_colours"
FEMALE_COLOURS_KEY = "genetics.female_colours"

_MAX_RULES = 400
_KEY_RE = re.compile(r"^[A-Za-z0-9_%]{1,80}$")


def _bound(value: Any) -> str | None:
    """Return a numeric threshold as text, '' when the box is empty, or None when it is not a number."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)
    text = str(value).strip()
    if not text:
        return ""
    try:
        number = float(text)
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    return text


def normalise_colour_rules(raw: Any) -> dict[str, dict[str, str]]:
    """Keep trait rules the tables can paint. Drop anything else."""
    if not isinstance(raw, dict):
        return {}
    rules: dict[str, dict[str, str]] = {}
    for key, value in raw.items():
        if len(rules) >= _MAX_RULES:
            break
        if not isinstance(key, str) or _KEY_RE.fullmatch(key) is None:
            continue
        if not isinstance(value, dict):
            continue
        direction = "low" if value.get("direction") == "low" else "high"
        green = _bound(value.get("green"))
        red = _bound(value.get("red"))
        if green is None or red is None:
            continue
        if direction == "high" and green == "" and red == "":
            continue
        rules[key] = {"direction": direction, "green": green, "red": red}
    return rules


def load_colour_rules(db: Session, key: str) -> dict[str, dict[str, str]]:
    row = db.scalar(select(AppSetting).where(AppSetting.key == key))
    if row is None or not (row.value or "").strip():
        return {}
    try:
        parsed = json.loads(row.value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return normalise_colour_rules(parsed)


def save_colour_rules(db: Session, key: str, raw: Any) -> dict[str, dict[str, str]]:
    rules = normalise_colour_rules(raw)
    payload = json.dumps(rules, ensure_ascii=False, separators=(",", ":"))
    row = db.scalar(select(AppSetting).where(AppSetting.key == key))
    if row is None:
        db.add(AppSetting(key=key, value=payload))
    else:
        row.value = payload
    db.commit()
    return rules
