"""Issues parked off the current Home list while a fix works through.

Fertility stays parked for 30 days. Every other issue stays parked for 7.
The clock starts on the day it is archived. A tile that stops being raised
stays in the archive until that period ends, so it can be seen as cleared.

A sire is one issue for that bull, using services on every farm. The archive
keeps that as Sire, even when an older note was saved under a farm code.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import AppSetting
from services.events_common import HEALTH_ISSUE_METRICS

_SETTING_KEY = "home.issues.archive"
_MAX_KEYS = 200
_UK = ZoneInfo("Europe/London")
_FERTILITY_METRICS = frozenset(
    {
        "farm_conception",
        "sire_conception",
        "technician_conception",
        "pregnancy_rate",
        "heat_detection",
        "21_day_rates",
    }
)
_FERTILITY_DAYS = 30
_OTHER_DAYS = 7
# Shown on Home as "SIRE · bull". Not a herd farm, so a farm limit does not hide it.
SIRE_ISSUE_FARM = "Sire"
_SIRE_METRIC = "sire_conception"


def issue_key(farm: str, metric: str, label: str) -> str:
    return "|".join([farm.strip(), metric.strip(), label.strip()])


def _today() -> dt.date:
    return dt.datetime.now(_UK).date()


def _clean_key(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 300 or text.count("|") != 2:
        return None
    farm, metric, label = (part.strip() for part in text.split("|"))
    if not farm or not metric:
        return None
    if metric == _SIRE_METRIC:
        farm = SIRE_ISSUE_FARM
    return issue_key(farm, metric, label)


def _park_days(key: str) -> int:
    metric = key.split("|", 2)[1]
    if metric in _FERTILITY_METRICS:
        return _FERTILITY_DAYS
    return _OTHER_DAYS


def _parse_since(value: Any, today: dt.date) -> dt.date:
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value[:10])
        except ValueError:
            return today
    return today


def _merge_notes(items: list[dict[str, Any]]) -> tuple[list[dict[str, str]], bool]:
    """One note per key. A sire saved under a farm joins the all-farm note.

    When two notes collapse, the later park date stays, so a bull archived
    again under a farm name does not come back early.
    """
    notes: list[dict[str, str]] = []
    index: dict[str, int] = {}
    changed = False
    for item in items:
        if not isinstance(item, dict):
            changed = True
            continue
        raw = item.get("key")
        key = _clean_key(raw)
        since = item.get("since")
        since_text = since if isinstance(since, str) else ""
        if key is None:
            changed = True
            continue
        if isinstance(raw, str) and raw.strip() != key:
            changed = True
        if key in index:
            changed = True
            if since_text > notes[index[key]]["since"]:
                notes[index[key]]["since"] = since_text
            continue
        index[key] = len(notes)
        notes.append({"key": key, "since": since_text})
    return notes, changed


def _notes_from_stored(parsed: Any, today: dt.date) -> tuple[list[dict[str, str]], bool]:
    """Return parked notes and whether the saved shape should be rewritten."""
    if not isinstance(parsed, list):
        return [], False
    preliminary: list[dict[str, str]] = []
    rewrite = False
    for item in parsed:
        if isinstance(item, str):
            raw: Any = item
            since = today
            rewrite = True
        elif isinstance(item, dict):
            raw = item.get("key")
            since = _parse_since(item.get("since"), today)
            if item.get("since") != since.isoformat():
                rewrite = True
        else:
            rewrite = True
            continue
        key = _clean_key(raw)
        if key is None:
            rewrite = True
            continue
        if isinstance(raw, str) and raw.strip() != key:
            rewrite = True
        preliminary.append({"key": key, "since": since.isoformat()})
    notes, folded = _merge_notes(preliminary)
    return notes, rewrite or folded


def present_sire_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Show each bull once, as Sire. A saved farm name is the same issue."""
    shown: list[dict[str, Any]] = []
    seen: set[str] = set()
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        if issue.get("metric") != _SIRE_METRIC:
            shown.append(issue)
            continue
        label = str(issue.get("label") or "").strip()
        if label in seen:
            continue
        seen.add(label)
        if issue.get("farm") != SIRE_ISSUE_FARM:
            issue = dict(issue)
            issue["farm"] = SIRE_ISSUE_FARM
        shown.append(issue)
    return shown


def _current(notes: list[dict[str, str]], today: dt.date) -> list[dict[str, str]]:
    kept: list[dict[str, str]] = []
    for note in notes:
        since = dt.date.fromisoformat(note["since"])
        if (today - since).days < _park_days(note["key"]):
            kept.append(note)
    return kept


def apply_archive(
    notes: list[dict[str, str]],
    *,
    today: dt.date,
    key: str | None = None,
    archived: bool | None = None,
    remove: list[str] | None = None,
) -> list[dict[str, str]]:
    """Return the archive after one add, one restore, and expired notes removed."""
    merged, _changed = _merge_notes(notes)
    kept = _current(merged, today)
    seen = {note["key"] for note in kept}
    if remove:
        drop = {cleaned for item in remove if (cleaned := _clean_key(item))}
        kept = [note for note in kept if note["key"] not in drop]
        seen = {note["key"] for note in kept}
    cleaned_key = _clean_key(key) if key else None
    if cleaned_key is not None and archived is True and cleaned_key not in seen:
        kept.append({"key": cleaned_key, "since": today.isoformat()})
    elif cleaned_key is not None and archived is False:
        kept = [note for note in kept if note["key"] != cleaned_key]
    return kept[:_MAX_KEYS]


def _load(db: Session) -> tuple[AppSetting | None, list[dict[str, str]], bool]:
    query = select(AppSetting).where(AppSetting.key == _SETTING_KEY)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    row = db.scalar(query)
    if row is None or not (row.value or "").strip():
        return row, [], False
    try:
        parsed = json.loads(row.value)
    except json.JSONDecodeError:
        return row, [], False
    notes, rewrite = _notes_from_stored(parsed, _today())
    return row, notes, rewrite


def _save(db: Session, row: AppSetting | None, notes: list[dict[str, str]]) -> None:
    text = json.dumps(notes)
    if row is None:
        db.add(AppSetting(key=_SETTING_KEY, value=text))
    else:
        row.value = text
    db.flush()


def _keys(notes: list[dict[str, str]]) -> list[str]:
    return [note["key"] for note in notes]


def visible_archive_keys(keys: list[str], *, milk: bool, fertility: bool) -> list[str]:
    """Keep keys for the issue types this person can open.

    Conception and Health metrics follow Events. Every other metric is a
    production issue and follows Milk Quality. Which farms they can see is
    separate.
    """
    visible: list[str] = []
    for key in keys:
        if not isinstance(key, str) or key.count("|") != 2:
            continue
        metric = key.split("|", 2)[1]
        if metric in _FERTILITY_METRICS or metric in HEALTH_ISSUE_METRICS:
            if fertility:
                visible.append(key)
        elif milk:
            visible.append(key)
    return visible


def load_issue_archive(db: Session) -> list[str]:
    row, notes, rewrite = _load(db)
    today = _today()
    current = _current(notes, today)
    if rewrite or len(current) != len(notes):
        _save(db, row, current)
    return _keys(current)


def update_issue_archive(
    db: Session,
    *,
    key: str | None = None,
    archived: bool | None = None,
    remove: list[str] | None = None,
) -> list[str]:
    row, notes, _rewrite = _load(db)
    updated = apply_archive(
        notes,
        today=_today(),
        key=key,
        archived=archived,
        remove=remove,
    )
    _save(db, row, updated)
    return _keys(updated)
