"""Stored Home tile figures.

The page reads these snapshots instead of rebuilding them on every visit.
The 08:00 UTC job saves every tile after the herd file, Müller, and the
morning NML mail. A herd import saves cows in milk, the Fertility and
Health tiles, and the Issues list again. That same save writes the
Youngstock SenseHub daily counts, rebuilds Collections cow counts, and
saves the milk tiles, including ECM by day. Opening Home reads those
snapshots. It computes a missing herd snapshot once, then reads it. An
NML import saves the milk tiles again, including the 19:00 UTC run.

Each group is its own setting, so a milk save cannot wipe a herd save.
"""

from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from services.beef_days_on_farm import (
    apply_beef_days_on_farm,
    herd_summary_missing_beef_days_on_farm,
)
from services.calving_yard import (
    apply_calving_yard,
    herd_summary_missing_calving_yard,
)
from services.colostrum_quality import (
    apply_colostrum_quality,
    herd_summary_missing_colostrum_quality,
)
from services.conception_report import conception_issues
from services.database import AppSetting
from services.issue_archive import present_sire_issues
from services.events_common import (
    attach_health_tile_percents,
    build_dairy_semen_30d,
    build_home_herd_summary,
    health_issues,
    GUT_UPSET_CODES_VERSION,
    herd_summary_missing_cof_gut_upset,
    herd_summary_missing_cow_health_12_month,
    herd_summary_missing_embryo_conception,
    fill_tai_services,
    herd_summary_missing_tai_services,
    paint_always_green_fertility,
    paint_always_green_health,
    youngstock_health_snapshot_is_split,
)
from services.dnb_heifers import herd_summary_dnb_heifers_need_events
from services.heifer_calving_in import herd_summary_missing_calved_in
from services.sensehub_calf_counts import (
    herd_summary_missing_sensehub_calves,
    remember_snapshot_count,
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
# Snapshots saved before BNK calves were counted with ALH are rebuilt once.
_HERD_ISSUES_VERSION = "unweighed-pens-alh"
# One home snapshot compute at a time. gthread can run several requests in
# one process, and a second worker can run the same compute, so the lock is
# both in-process and a Postgres advisory lock. 871001 and 871002 are the
# startup seed locks.
_HERD_SUMMARY_LOCK = threading.Lock()
_HERD_SUMMARY_ADVISORY_KEY = 871003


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
    """Recompute stored Home tiles. ``parts`` is ``all``, ``herd``, or ``milk``.

    The herd save also writes the Youngstock SenseHub daily counts, then
    stores their 7-day and 30-day averages on the herd snapshot. A milk
    save does not. Opening Home does not call this.
    """
    if parts in ("all", "milk"):
        _write(db, "production", get_production_summary())
    if parts in ("all", "herd"):
        remember_snapshot_count(db)
        _write(db, "cows_in_milk", get_home_cows_in_milk())
        _write(db, "dairy_semen", build_dairy_semen_30d(db))
        _write(db, "herd_summary", build_home_herd_summary(db))
        _write(db, "herd_issues", _herd_issues_payload(db))
    logger.info("Saved Home tiles (%s)", parts)


def save_home_after_herd_import() -> None:
    """Save Home figures after a herd file upload.

    Cow counts on Collections come from the herd file, so the table is
    rebuilt before the milk tiles, including ECM by day.
    """
    from services.database import get_session
    from services.nml_results import save_collections_table

    save_collections_table()
    with get_session() as session:
        refresh_home_tiles(session, parts="all")


def _compute(db: Session, name: str) -> dict[str, Any]:
    # Only the dairy-semen widget still fills itself in when no snapshot exists.
    # Cows in milk, Fertility, Health, and Issues wait for the herd import.
    if name == "dairy_semen":
        return build_dairy_semen_30d(db)
    raise KeyError(name)


def _dairy_semen_missing_heifers(payload: dict[str, Any] | None) -> bool:
    """True when a saved Dairy Semen snapshot is missing a tile figure."""
    if not isinstance(payload, dict):
        return True
    return (
        payload.get("snapshot") != "expected-heifers-90d"
        or "expected_heifers" not in payload
        or "count_90" not in payload
        or "expected_heifers_90" not in payload
    )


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


def _production_missing_ecm(payload: dict[str, Any]) -> bool:
    """True when a saved milk snapshot has farms but no energy-corrected milk."""
    farms = payload.get("farms")
    if not isinstance(farms, list) or not farms:
        return False
    for row in farms:
        if not isinstance(row, dict):
            return True
        for window in ("d7", "d30"):
            bundle = row.get(window)
            if not isinstance(bundle, dict) or "ecm_per_cow" not in bundle:
                return True
    return False


def _production_missing_ecm_chart(payload: dict[str, Any]) -> bool:
    """True when a saved milk snapshot has no daily ECM series."""
    chart = payload.get("ecm_chart")
    return not isinstance(chart, dict) or "series" not in chart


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
        or _production_missing_ecm(found)
        or _production_missing_ecm_chart(found)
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
    """Dairy Semen figures saved by the herd import.

    A snapshot from before expected heifers, or from before the 90-day
    figures, is rebuilt once and saved. Opening Home after that only
    reads what was saved.
    """
    found = _read(db, "dairy_semen")
    if found is not None and not _dairy_semen_missing_heifers(found):
        return _public(found)
    _write(db, "dairy_semen", build_dairy_semen_30d(db))
    found = _read(db, "dairy_semen")
    if found is None:
        raise RuntimeError("Home tile dairy_semen was not saved")
    return _public(found)


def _empty_herd_summary() -> dict[str, Any]:
    return {
        "farms": [],
        "youngstock": {},
        "calves": {},
        "beef_calves": [],
        "calving_yard": {},
    }


def _herd_summary_needs_heat_windows(summary: dict[str, Any]) -> bool:
    """True when heat detection is still the newest window, not PR 184.

    Pregnancy rate already used the last 3 windows and the last 6 months.
    Heat detection now uses that same ``_window_figures`` helper. A saved
    tile whose title is the old single-window sentence is rebuilt once.
    A saved pregnancy-rate tile without the 12-month figure is too.
    """
    farms = summary.get("farms")
    if not isinstance(farms, list):
        return False
    for row in farms:
        if not isinstance(row, dict):
            continue
        if "pregnancy_rate" in row and "pregnancy_rate_12_month_title" not in row:
            return True
        if "heat_detection" not in row:
            continue
        title = str(row.get("heat_detection_title") or "")
        if "complete 21-day heat detection" not in title:
            return True
    return False


def _snapshot_needs_rebuild(summary: dict[str, Any]) -> bool:
    return (
        "calves" not in summary
        or "beef_calves" not in summary
        or youngstock_health_snapshot_is_split(summary.get("youngstock"))
        or herd_summary_missing_weight_tiles(summary)
        or herd_summary_dnb_heifers_need_events(summary)
        or herd_summary_missing_embryo_conception(summary)
        or herd_summary_missing_calved_in(summary)
        or herd_summary_missing_sensehub_calves(summary)
        or herd_summary_missing_cow_health_12_month(summary)
        or herd_summary_missing_cof_gut_upset(summary)
    )


def _refresh_saved_rate_windows(db: Session, summary: dict[str, Any]) -> None:
    """Store Preg Rate and Heat Detection from the shared window helper.

    This reads the saved 21-day rows only. It does not rebuild the other tiles.
    """
    from services.events_common import _apply_compared_value
    from services.preg_rate_report import preg_rate_tile_sources

    farms = summary.get("farms")
    if not isinstance(farms, list):
        return
    codes = [str(row["farm"]) for row in farms if isinstance(row, dict) and row.get("farm")]
    tiles = preg_rate_tile_sources(db, codes)
    for row in farms:
        if not isinstance(row, dict) or not row.get("farm"):
            continue
        tile = tiles.get(str(row["farm"]))
        if tile is None:
            continue
        _apply_compared_value(
            row,
            "pregnancy_rate",
            tile["pregnancy_rate"],
            tile["pregnancy_baseline"],
            higher_is_better=True,
            decimals=2,
        )
        row["pregnancy_rate_title"] = tile["pregnancy_title"]
        row["pregnancy_rate_avg_120_title"] = tile["pregnancy_baseline_title"]
        row["pregnancy_rate_12_month"] = tile["pregnancy_12_month"]
        row["pregnancy_rate_12_month_title"] = tile["pregnancy_12_month_title"]
        _apply_compared_value(
            row,
            "heat_detection",
            tile["heat_detection"],
            tile["heat_baseline"],
            higher_is_better=True,
            decimals=2,
        )
        row["heat_detection_title"] = tile["heat_title"]
        row["heat_detection_avg_120_title"] = tile["heat_baseline_title"]
    _write(db, "herd_summary", summary)


def _derived_health_saved(summary: dict[str, Any]) -> bool:
    """True when the import already stored percentages and mastitis per 100.

    Those used to be calculated on every page view, including a year of
    cows-in-milk for the mastitis rate. The herd import stores them.
    """
    farms = summary.get("farms")
    if isinstance(farms, list):
        for row in farms:
            if not isinstance(row, dict) or not row.get("farm"):
                continue
            if "cows" not in row or "mastitis_per_100" not in row:
                return False
    calves = summary.get("calves")
    if isinstance(calves, dict) and calves and "animals" not in calves:
        return False
    young = summary.get("youngstock")
    if (
        isinstance(young, dict)
        and young.get("dnb") is not None
        and "dnb_pct" not in young
    ):
        return False
    return True


def _save_missing_health_figures(db: Session, summary: dict[str, Any]) -> dict[str, Any]:
    """Fill percentages once, then store them. Later reads do not recalculate."""
    summary.setdefault("youngstock", {})
    summary.setdefault("calves", {})
    summary.setdefault("beef_calves", [])
    attach_health_tile_percents(db, summary)
    _write(db, "herd_summary", summary)
    return _public(summary)


def _herd_summary_needs_work(summary: dict[str, Any] | None) -> bool:
    """True when this request would load the herd event history."""
    if summary is None:
        return True
    return (
        _snapshot_needs_rebuild(summary)
        or _herd_summary_needs_heat_windows(summary)
        or herd_summary_missing_tai_services(summary)
        or herd_summary_missing_beef_days_on_farm(summary)
        or herd_summary_missing_colostrum_quality(summary)
        or herd_summary_missing_calving_yard(summary)
        or not _derived_health_saved(summary)
    )


def _reread_herd_summary(db: Session) -> dict[str, Any] | None:
    """Read the snapshot again after another request may have saved it.

    Commit first so this read starts a new transaction. SQLite would
    otherwise keep the empty view from this request's first read, and a
    rollback would drop rows the caller has already flushed.
    """
    db.commit()
    return _read(db, "herd_summary")


@contextmanager
def _single_flight_herd_summary(db: Session):
    """Let one thread, and one worker process, build the snapshot."""
    with _HERD_SUMMARY_LOCK:
        postgres = False
        bind = db.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            postgres = True
            db.execute(
                text("SELECT pg_advisory_lock(:key)"),
                {"key": _HERD_SUMMARY_ADVISORY_KEY},
            )
        try:
            yield
        finally:
            if postgres:
                db.execute(
                    text("SELECT pg_advisory_unlock(:key)"),
                    {"key": _HERD_SUMMARY_ADVISORY_KEY},
                )


def stored_herd_summary(db: Session) -> dict[str, Any]:
    """Fertility and Health tiles saved by the herd import.

    A snapshot from before calves were split out, from before beef calves
    had their own tiles, from when youngstock still had a tile per age
    band, from before the weight tiles, from before the DNB heifer
    count used DNB events over 15 months of age, from before the
    youngstock embryo conception rate, from before the calved-in percent,
    from before the SenseHub calf count, or from before the cow 12-month
    totals, retained placenta, or the tiles after metritis, is rebuilt
    once and saved. Heat detection saved as the newest window is replaced
    once from the same window helper as the pregnancy rate, without
    rebuilding the other tiles. A snapshot from before TAi Services gets
    that count added and saved the same way, and so does one from before
    the beef Ave Days on Farm tile. Services, TAi Services, days
    to first service, days open, 100 day in calf, and 200 day not in calf
    are always shown green on farm rows, and so are Cow Health Foot trim,
    discharge, gut upset, fresh rumination, and misc illness. Gut upset
    is GUTUP except on COF, where it is GUTUPS. Percentages
    and the mastitis rate are saved with the snapshot. The Youngstock
    SenseHub averages are whatever the Home tile save last stored.
    Opening the page only reads what was saved. It does not rebuild the
    SenseHub daily counts. A snapshot from before Colostrum Quality gets
    those ALH averages added and saved once. Opening the page after that
    only reads them. A snapshot from before Calving Yard gets those
    figures added and saved once, including the technician figures.
    Opening the page after that only reads them. The technicians page
    reads those same saved figures. Nothing saved
    yet is computed once and stored. Threads
    that arrive together share that
    one compute: the second waits, then reads what the first saved.
    """
    summary = _stored_herd_summary(db)
    return paint_always_green_health(paint_always_green_fertility(summary))


def _stored_herd_summary(db: Session) -> dict[str, Any]:
    found = _read(db, "herd_summary")
    if not _herd_summary_needs_work(found):
        return _public(found)
    with _single_flight_herd_summary(db):
        found = _reread_herd_summary(db)
        if not _herd_summary_needs_work(found):
            return _public(found) if found is not None else _empty_herd_summary()
        if found is None or _snapshot_needs_rebuild(found):
            built = build_home_herd_summary(db)
            if isinstance(built, dict):
                built["gut_upset_codes"] = GUT_UPSET_CODES_VERSION
            _write(db, "herd_summary", built)
            db.commit()
            found = _read(db, "herd_summary")
        if found is None:
            return _empty_herd_summary()
        if _herd_summary_needs_heat_windows(found):
            _refresh_saved_rate_windows(db, found)
            db.commit()
            found = _read(db, "herd_summary")
            if found is None:
                return _empty_herd_summary()
        if herd_summary_missing_tai_services(found):
            fill_tai_services(db, found)
            _write(db, "herd_summary", found)
            db.commit()
            found = _read(db, "herd_summary")
            if found is None:
                return _empty_herd_summary()
        if herd_summary_missing_beef_days_on_farm(found):
            apply_beef_days_on_farm(db, found["beef_calves"])
            _write(db, "herd_summary", found)
            db.commit()
            found = _read(db, "herd_summary")
            if found is None:
                return _empty_herd_summary()
        if herd_summary_missing_colostrum_quality(found):
            apply_colostrum_quality(db, found)
            _write(db, "herd_summary", found)
            db.commit()
            found = _read(db, "herd_summary")
            if found is None:
                return _empty_herd_summary()
        if herd_summary_missing_calving_yard(found):
            apply_calving_yard(db, found)
            _write(db, "herd_summary", found)
            db.commit()
            found = _read(db, "herd_summary")
            if found is None:
                return _empty_herd_summary()
        if not _derived_health_saved(found):
            saved = _save_missing_health_figures(db, _public(found))
            db.commit()
            return saved
        return _public(found)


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
