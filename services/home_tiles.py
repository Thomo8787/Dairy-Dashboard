"""Stored Home tile figures.

The page reads these snapshots instead of rebuilding them on every visit.
The 08:00 UTC job saves every tile after the herd file, Müller, and the
morning NML mail. A herd import saves cows in milk, the Fertility and
Health tiles, and the Issues list again. Opening Home reads those
snapshots and does not rebuild them. An NML import saves the milk tiles
again, including the 19:00 UTC run.

Each group is its own setting, so a milk save cannot wipe a herd save.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.conception_report import conception_issues
from services.database import AppSetting
from services.issue_archive import present_sire_issues
from services.events_common import (
    attach_health_tile_percents,
    build_dairy_semen_30d,
    build_home_herd_summary,
    health_issues,
    herd_summary_missing_embryo_conception,
    youngstock_health_snapshot_is_split,
)
from services.dnb_heifers import (
    herd_summary_dnb_heifers_need_age_rule,
    herd_summary_missing_dnb_heifers,
)
from services.heifer_calving_in import herd_summary_missing_calved_in
from services.sensehub_calf_counts import (
    apply_sensehub_calf_tile,
    herd_summary_missing_sensehub_calves,
)
from services.health_weight_tiles import herd_summary_missing_weight_tiles
from services.production_summary import get_home_cows_in_milk, get_production_summary

logger = logging.getLogger(__name__)

_KEYS = {
    "production": "home.tiles.production",
    "cows_in_milk": "home.tiles.cows_in_milk",
    "dairy_semen": "home.tiles.dairy_semen",
    "herd_summary": "home.tiles.herd_summary",
    "herd_issues": "home.tiles.herd_issues",
}
# Snapshots saved before the latest calf pneumonia notes are rebuilt once.
_HERD_ISSUES_VERSION = "health-notes-4"


def _read(db: Session, name: str) -> dict[str, Any] | None:
    row = db.scalar(select(AppSetting).where(AppSetting.key == _KEYS[name]))
    if row is None or not (row.value or "").strip():
        return None
    try:
        parsed = json.loads(row.value)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _write(db: Session, name: str, payload: dict[str, Any]) -> None:
    payload = dict(payload)
    payload["saved_at"] = datetime.now(timezone.utc).isoformat()
    text = json.dumps(payload)
    row = db.scalar(select(AppSetting).where(AppSetting.key == _KEYS[name]))
    now = datetime.now(timezone.utc)
    if row is None:
        db.add(AppSetting(key=_KEYS[name], value=text, updated_at=now))
    else:
        row.value = text
        row.updated_at = now
    db.flush()


def refresh_home_tiles(db: Session, *, parts: str = "all") -> None:
    """Recompute stored Home tiles. ``parts`` is ``all``, ``herd``, or ``milk``."""
    if parts in ("all", "milk"):
        _write(db, "production", get_production_summary())
    if parts in ("all", "herd"):
        _write(db, "cows_in_milk", get_home_cows_in_milk())
        _write(db, "dairy_semen", build_dairy_semen_30d(db))
        _write(db, "herd_summary", build_home_herd_summary(db))
        _write(db, "herd_issues", _herd_issues_payload(db))
    logger.info("Saved Home tiles (%s)", parts)


def _compute(db: Session, name: str) -> dict[str, Any]:
    # Only the dairy-semen widget still fills itself in when no snapshot exists.
    # Cows in milk, Fertility, Health, and Issues wait for the herd import.
    if name == "dairy_semen":
        return build_dairy_semen_30d(db)
    raise KeyError(name)


def _ensure(db: Session, name: str) -> dict[str, Any]:
    found = _read(db, name)
    if found is not None:
        return found
    _write(db, name, _compute(db, name))
    found = _read(db, name)
    if found is None:
        raise RuntimeError(f"Home tile {name} was not saved")
    return found


def _public(payload: dict[str, Any]) -> dict[str, Any]:
    data = dict(payload)
    data.pop("saved_at", None)
    return data


def _production_missing_ave_days(payload: dict[str, Any]) -> bool:
    """True when a saved milk snapshot has farms but no Ave Days In Milk."""
    farms = payload.get("farms")
    if not isinstance(farms, list) or not farms:
        return False
    for row in farms:
        if not isinstance(row, dict):
            return True
        for window in ("d7", "d30"):
            bundle = row.get(window)
            if not isinstance(bundle, dict) or "ave_days_in_milk" not in bundle:
                return True
    return False


def stored_production_summary(db: Session) -> dict[str, Any]:
    found = _read(db, "production")
    # Snapshots saved before the Issues tab have no comment list. A snapshot
    # from before Ave Days In Milk has the milk figures and not that tile.
    # Rebuild once.
    if (
        found is None
        or "issues" not in found
        or found.get("collection_issues") != "missing-weighbridge"
        or _production_missing_ave_days(found)
    ):
        _write(db, "production", get_production_summary())
        found = _read(db, "production")
    if found is None:
        raise RuntimeError("Home tile production was not saved")
    return _public(found)


def stored_cows_in_milk(db: Session) -> dict[str, Any]:
    """Cows in milk saved by the herd import. Missing means the import has not saved yet."""
    found = _read(db, "cows_in_milk")
    if found is None:
        return {"farms": []}
    return _public(found)


def stored_dairy_semen(db: Session) -> dict[str, Any]:
    return _public(_ensure(db, "dairy_semen"))


def stored_herd_summary(db: Session) -> dict[str, Any]:
    """Fertility and Health tiles saved by the herd import.

    A snapshot from before calves were split out, from before beef calves
    had their own tiles, from when youngstock still had a tile per age
    band, from before the weight tiles, from before the DNB heifer
    count, from before that count used the over-500-days rule, from
    before the youngstock embryo conception rate, from before the
    calved-in percent, or from before the SenseHub calf count, is rebuilt
    once so the tiles have figures. A snapshot that still has one DNB row
    per farm keeps those rows; they are added into the single Youngstock
    tile when the page is read. The SenseHub count is read again from the
    stored samples each time, so a later SenseHub pull shows without
    another herd import.
    """
    found = _read(db, "herd_summary")
    if found is None:
        return {
            "farms": [],
            "youngstock": {},
            "calves": {},
            "beef_calves": [],
            "dnb_heifers": [],
        }
    if (
        "calves" not in found
        or "beef_calves" not in found
        or youngstock_health_snapshot_is_split(found.get("youngstock"))
        or herd_summary_missing_weight_tiles(found)
        or herd_summary_missing_dnb_heifers(found)
        or herd_summary_dnb_heifers_need_age_rule(found)
        or herd_summary_missing_embryo_conception(found)
        or herd_summary_missing_calved_in(found)
        or herd_summary_missing_sensehub_calves(found)
    ):
        _write(db, "herd_summary", build_home_herd_summary(db))
        found = _read(db, "herd_summary")
    if found is None:
        return {
            "farms": [],
            "youngstock": {},
            "calves": {},
            "beef_calves": [],
            "dnb_heifers": [],
        }
    public = _public(found)
    public.setdefault("youngstock", {})
    public.setdefault("calves", {})
    public.setdefault("beef_calves", [])
    public.setdefault("dnb_heifers", [])
    # Old snapshots have the counts and not the percentages. Each group
    # uses the animals in that tile's herd now.
    attach_health_tile_percents(db, public)
    young = public.get("youngstock")
    calf_row = public.get("calves")
    if isinstance(young, dict) or isinstance(calf_row, dict):
        apply_sensehub_calf_tile(
            db,
            young if isinstance(young, dict) else None,
            calves=calf_row if isinstance(calf_row, dict) else None,
        )
    return public


def _herd_issues_payload(db: Session) -> dict[str, Any]:
    return {
        "issues": conception_issues(db) + health_issues(db),
        "issues_version": _HERD_ISSUES_VERSION,
    }


def stored_herd_issues(db: Session) -> list[dict[str, Any]]:
    """Issues saved by the herd import.

    A snapshot from before the mastitis and pneumonia notes is rebuilt once.
    A missing snapshot stays empty until the herd import.
    """
    found = _read(db, "herd_issues")
    if found is None:
        return []
    if found.get("issues_version") != _HERD_ISSUES_VERSION:
        _write(db, "herd_issues", _herd_issues_payload(db))
        found = _read(db, "herd_issues")
    if found is None:
        return []
    issues = found.get("issues")
    if not isinstance(issues, list):
        return []
    return present_sire_issues([row for row in issues if isinstance(row, dict)])
