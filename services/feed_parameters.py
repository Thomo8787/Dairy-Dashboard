"""Saved band limits for each Feed Rations pen gauge.

The page lists every pen on the current recipe. Low Red, Low Amber, Target,
High Amber, and High Red are stored against that pen so a later change can
colour its gauge. The gauges themselves still use the fixed target of 100.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import FeedRateRecord, FeedRationParameter
from services.farms import HERD_FARM_OPTIONS
from services.feed_rations import (
    DISPLAY_ORDER,
    classify_ration,
    farm_code_from_pen,
    group_label,
    pen_identity,
)

BANDS: tuple[tuple[str, str], ...] = (
    ("low_red", "Low Red"),
    ("low_amber", "Low Amber"),
    ("target", "Target"),
    ("high_amber", "High Amber"),
    ("high_red", "High Red"),
)
_BAND_KEYS = tuple(key for key, _label in BANDS)


class FeedParameterError(Exception):
    """A parameters form could not be saved."""


def format_band(value: float | None) -> str:
    if value is None:
        return ""
    number = float(value)
    if not math.isfinite(number):
        return ""
    if number.is_integer() and abs(number) < 10**12:
        return str(int(number))
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def parse_band(text: str) -> float:
    cleaned = text.strip().replace(" ", "")
    if not cleaned:
        raise ValueError
    if cleaned.count(",") == 1 and "." not in cleaned:
        cleaned = cleaned.replace(",", ".")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", "")
    try:
        value = float(cleaned)
    except ValueError as exc:
        raise ValueError from exc
    if not math.isfinite(value):
        raise ValueError
    return round(value, 6)


def load_pen_bands(session: Session) -> dict[str, dict]:
    """Saved bands keyed by pen identity.

    A later gauge colour looks up pen_identity(pen name). Missing keys are
    pens that have never been saved. None on a band means that box was empty.
    """
    rows = session.scalars(select(FeedRationParameter)).all()
    found = {}
    for row in rows:
        found[row.pen_key] = {
            "name": row.pen_name or "",
            **{key: None if getattr(row, key) is None else float(getattr(row, key)) for key in _BAND_KEYS},
        }
    return found


def list_pens(session: Session) -> list[dict]:
    """Every pen on the current recipe, in farm and heading order.

    A pen fed twice is one row, matching the one gauge on Feed Rations.
    Pens with no farm in the name are listed after the farms.
    """
    records = list(
        session.scalars(
            select(FeedRateRecord).order_by(
                FeedRateRecord.ration_name,
                FeedRateRecord.group_name,
                FeedRateRecord.id,
            )
        ).all()
    )
    by_key: dict[str, dict] = {}
    for record in records:
        key = pen_identity(record.group_name)
        if key is None:
            continue
        entry = by_key.get(key)
        if entry is None:
            name = " ".join((record.group_name or "").split())
            entry = {
                "key": key,
                "name": name,
                "farm": farm_code_from_pen(name) or "",
                "group_id": classify_ration(record.ration_name, record.group_name),
                "ration_names": [],
            }
            by_key[key] = entry
        else:
            group_id = classify_ration(record.ration_name, record.group_name)
            if DISPLAY_ORDER.index(group_id) < DISPLAY_ORDER.index(entry["group_id"]):
                entry["group_id"] = group_id
        ration = (record.ration_name or "").strip()
        if ration and ration not in entry["ration_names"]:
            entry["ration_names"].append(ration)

    pens = list(by_key.values())
    pens.sort(key=_pen_sort_key)
    for pen in pens:
        joined = " · ".join(pen["ration_names"])
        pen["rations"] = "" if not joined or joined == pen["name"] else joined
    return pens


def bands_from_form(source) -> dict[str, dict[str, str]]:
    """Raw box text from the parameters form, keyed by pen identity."""
    found: dict[str, dict[str, str]] = {}
    index = 0
    while f"pen_{index}" in source:
        identity = pen_identity(source.get(f"pen_{index}"))
        if identity:
            found[identity] = {
                key: _box_text(source.get(f"{key}_{index}"))
                for key in _BAND_KEYS
            }
        index += 1
        if index > 10000:
            break
    return found


def editor_sections(session: Session, source=None) -> list[dict]:
    """Farm and heading sections for the parameters page.

    Pass the rejected form as source to show what was typed. Otherwise the
    boxes show the saved numbers.
    """
    pens = list_pens(session)
    submitted = None if source is None else bands_from_form(source)
    stored = load_pen_bands(session)
    sections: list[dict] = []
    section: dict | None = None
    group: dict | None = None
    current_farm = None
    current_group = None
    for index, pen in enumerate(pens):
        if section is None or pen["farm"] != current_farm:
            current_farm = pen["farm"]
            current_group = None
            section = {"farm": pen["farm"], "groups": []}
            sections.append(section)
            group = None
        if group is None or pen["group_id"] != current_group:
            current_group = pen["group_id"]
            group = {"label": group_label(pen["group_id"]), "pens": []}
            section["groups"].append(group)
        group["pens"].append(
            {
                "index": index,
                "key": pen["key"],
                "name": pen["name"],
                "rations": pen["rations"],
                "boxes": {
                    key: _display_value(pen["key"], key, submitted, stored)
                    for key in _BAND_KEYS
                },
            }
        )
    return sections


def save_ration_parameters(session: Session, source, updated_by: str = "") -> dict[str, dict]:
    """Store the bands for pens on the current recipe.

    An empty box clears that band. A pen left entirely empty, and not saved
    before, is left unset. Pens that are not on the recipe are ignored.
    """
    submitted = bands_from_form(source)
    known = {pen["key"]: pen for pen in list_pens(session)}
    errors: list[str] = []
    cleaned: list[tuple[str, str, dict[str, float | None]]] = []
    for key, raw in submitted.items():
        pen = known.get(key)
        if pen is None:
            continue
        name = pen["name"]
        parsed: dict[str, float | None] = {}
        bad = False
        for band_key, label in BANDS:
            text = raw.get(band_key, "")
            if text == "":
                parsed[band_key] = None
                continue
            try:
                parsed[band_key] = parse_band(text)
            except ValueError:
                errors.append(f"{label} for {name} needs a number.")
                bad = True
        if bad:
            continue
        if not _in_order(parsed):
            errors.append(
                f"{name} needs Low Red, Low Amber, Target, High Amber, then High Red, "
                "each at or above the one before."
            )
            continue
        cleaned.append((key, name, parsed))
    if errors:
        raise FeedParameterError(" ".join(errors))

    existing = {
        row.pen_key: row
        for row in session.scalars(select(FeedRationParameter)).all()
    }
    now = datetime.now(timezone.utc)
    who = (updated_by or "")[:255]
    for key, name, parsed in cleaned:
        row = existing.get(key)
        if row is None and all(value is None for value in parsed.values()):
            continue
        if row is None:
            row = FeedRationParameter(pen_key=key)
            session.add(row)
            existing[key] = row
        row.pen_name = name[:255]
        for band_key in _BAND_KEYS:
            setattr(row, band_key, parsed[band_key])
        row.updated_at = now
        row.updated_by = who
    session.flush()
    return load_pen_bands(session)


def _pen_sort_key(pen: dict) -> tuple:
    farm = pen["farm"]
    try:
        farm_index = HERD_FARM_OPTIONS.index(farm)
    except ValueError:
        farm_index = len(HERD_FARM_OPTIONS)
    return (farm_index, DISPLAY_ORDER.index(pen["group_id"]), pen["name"].casefold())


def _box_text(raw) -> str:
    if raw is None:
        return ""
    return str(raw).strip()


def _display_value(key: str, band: str, submitted: dict | None, stored: dict) -> str:
    if submitted is not None and key in submitted:
        return submitted[key].get(band, "")
    row = stored.get(key) or {}
    return format_band(row.get(band))


def _in_order(parsed: dict[str, float | None]) -> bool:
    last = None
    for key in _BAND_KEYS:
        value = parsed[key]
        if value is None:
            continue
        if last is not None and value < last:
            return False
        last = value
    return True
