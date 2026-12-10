"""Whether each farm's DairyComp OneDrive export was updated today.

The daily import stores the OneDrive last-modified time for every file it
loads: events, inventory, births, and pregnancy rate. A farm is current only
when all four were modified today (Europe/London). A missing file stays red.

ALH and BNK share the ALH events, inventory, and births files. BNK uses those
ALH fingerprints when it has none of its own yet. Pregnancy rate is separate:
BNK is BNKPREGRATE, and it never falls back to ALH.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import AppSetting
from services.farms import FARMS
from services.herd_import_utils import (
    FP_BIRTHS,
    FP_EVENTS,
    FP_INVENTORY,
    FP_PREG_RATES,
    SHARED_HERD_SOURCE_FARM,
    fingerprint_setting_key,
)

_UK = ZoneInfo("Europe/London")

# Shared DCEXPORTALH files, split onto ALH and BNK by barn name.
_SHARED_FILE_LABELS = (
    (FP_EVENTS, "events"),
    (FP_INVENTORY, "inventory"),
    (FP_BIRTHS, "births"),
)
# One pregnancy-rate file per farm, including BNKPREGRATE in the ALH folder.
_OWN_FILE_LABELS = (
    (FP_PREG_RATES, "pregnancy rate"),
)
_FILE_LABELS = _SHARED_FILE_LABELS + _OWN_FILE_LABELS


def _parse_last_modified(raw: str | None) -> dt.datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(_UK)


def _fingerprint_modified(fingerprint: str | None) -> dt.datetime | None:
    if not fingerprint:
        return None
    try:
        payload = json.loads(fingerprint)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return _parse_last_modified(str(payload.get("last_modified") or ""))


def _format_uk_date(moment: dt.datetime | None) -> str | None:
    if moment is None:
        return None
    return f"{moment.day} {moment.strftime('%b %Y')}"


def _fingerprint_value(
    stored: dict[str, str | None],
    prefix: str,
    farm_code: str,
    *,
    shared: bool,
) -> str | None:
    fingerprint = stored.get(fingerprint_setting_key(prefix, farm_code))
    if fingerprint or not shared or farm_code != "BNK":
        return fingerprint
    return stored.get(fingerprint_setting_key(prefix, SHARED_HERD_SOURCE_FARM))


def _file_detail(dates: dict[str, str | None]) -> str:
    return ", ".join(
        f"{label} {dates[label] or 'missing'}" for _prefix, label in _FILE_LABELS
    )


def herd_file_status_by_farm(
    db: Session, *, today: dt.date | None = None
) -> dict[str, dict[str, Any]]:
    """Return per-farm tick/cross data for the homepage."""
    uk_today = today or dt.datetime.now(_UK).date()
    keys = [
        fingerprint_setting_key(prefix, farm.code)
        for farm in FARMS
        for prefix, _label in _FILE_LABELS
    ]
    rows = db.scalars(select(AppSetting).where(AppSetting.key.in_(keys))).all()
    stored = {row.key: row.value for row in rows}

    status: dict[str, dict[str, Any]] = {}
    for farm in FARMS:
        moments: dict[str, dt.datetime | None] = {}
        for prefix, label in _SHARED_FILE_LABELS:
            moments[label] = _fingerprint_modified(
                _fingerprint_value(stored, prefix, farm.code, shared=True)
            )
        for prefix, label in _OWN_FILE_LABELS:
            moments[label] = _fingerprint_modified(
                _fingerprint_value(stored, prefix, farm.code, shared=False)
            )
        dates = {label: _format_uk_date(moment) for label, moment in moments.items()}
        ok = all(moment is not None and moment.date() == uk_today for moment in moments.values())
        detail = _file_detail(dates)
        if ok:
            title = f"All herd files today: {detail}"
            aria = f"{farm.code} herd files updated today. {detail}"
        elif not any(dates.values()):
            title = f"No herd files imported: {detail}"
            aria = f"{farm.code} has no herd files imported. {detail}"
        else:
            title = f"Herd files not all from today: {detail}"
            aria = f"{farm.code} herd files not updated today. {detail}"
        status[farm.code] = {
            "ok": ok,
            "title": title,
            "aria": aria,
            "events_on": dates.get("events"),
            "inventory_on": dates.get("inventory"),
            "births_on": dates.get("births"),
            "pregnancy_rate_on": dates.get("pregnancy rate"),
        }
    return status
