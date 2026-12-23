"""Saved Feed page figures.

After a Feedlync import, each Feed page is calculated and stored. Opening a
page reads those figures. A missing page is calculated once and saved. A
later import replaces the saved figures. The figures themselves stay the
same as the live reports.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
from typing import Any
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import AppSetting
from services.feed_cost_per_litre import feed_cost_per_litre_report
from services.feed_import import (
    apply_feed_rate_by_day_range,
    feed_dmi_report,
    feed_operator_load_detail,
    feed_operator_low_loads,
    feed_operator_report,
    feed_rate_by_day_report,
    feed_rate_report,
    feed_usage_report,
    operator_month_options,
    uk_today,
    usage_month_options,
)
from services.feed_parameters import editor_sections
from services.feed_rations import DISPLAY_ORDER, feed_rations_report

logger = logging.getLogger(__name__)

_PREFIX = "feed.pages."
_LOCK = threading.Lock()


def _key(name: str) -> str:
    return f"{_PREFIX}{name}"


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return value


def _read(db: Session, name: str) -> Any:
    row = db.scalar(select(AppSetting).where(AppSetting.key == _key(name)))
    if row is None or not (row.value or "").strip():
        return None
    try:
        return json.loads(row.value)
    except json.JSONDecodeError:
        return None


def _write(db: Session, name: str, payload: Any) -> None:
    text = json.dumps(_jsonable(payload))
    row = db.scalar(select(AppSetting).where(AppSetting.key == _key(name)))
    now = dt.datetime.now(dt.timezone.utc)
    if row is None:
        db.add(AppSetting(key=_key(name), value=text, updated_at=now))
    else:
        row.value = text
        row.updated_at = now
    db.flush()


def _delete_prefix(db: Session, name_prefix: str) -> None:
    rows = db.scalars(
        select(AppSetting).where(AppSetting.key.like(f"{_key(name_prefix)}%"))
    ).all()
    for row in rows:
        db.delete(row)
    db.flush()


def clear_saved_feed_pages(db: Session) -> None:
    """Drop every saved Feed page. Tests use this after they replace import rows."""
    _delete_prefix(db, "")


def _month_key(month: dt.date) -> str:
    return month.strftime("%Y-%m")


def _safe(part: str) -> str:
    return quote((part or "").strip(), safe="")


def _apply_group_selection(
    report: dict[str, Any],
    *,
    selected_group: str | None,
    selected_farm: str | None,
) -> dict[str, Any]:
    farms = report.get("farms") or []
    farm = next((item for item in farms if item.get("id") == selected_farm), None)
    farm_groups = {group.get("id") for group in farm.get("groups") or []} if farm else set()
    selected = selected_group if farm and selected_group in farm_groups else None
    out = dict(report)
    out["selected_group"] = selected
    out["selected_farm"] = farm["id"] if selected else None
    return out


def _usage_payload(db: Session, month: dt.date) -> dict[str, Any]:
    report = feed_usage_report(db, month=month)
    farms = {
        name: feed_usage_report(db, month=month, farm=name)
        for name in report.get("farms") or []
    }
    return {"all": report, "farms": farms}


def _save_usage_month(db: Session, month: dt.date) -> None:
    _write(db, f"usage.{_month_key(month)}", _usage_payload(db, month))


def _save_operators_month(db: Session, month: dt.date) -> None:
    key = _month_key(month)
    _delete_prefix(db, f"operators.{key}.")
    _write(db, f"operators.{key}", feed_operator_report(db, month=month))


def save_feed_pages(db: Session, *, today: dt.date | None = None) -> None:
    """Calculate every Feed page and replace the saved figures."""
    on_date = today or uk_today()
    with _LOCK:
        _write(db, "cost_per_l", feed_cost_per_litre_report(db, today=on_date))
        _write(db, "dmi", feed_dmi_report(db, today=on_date))
        _write(db, "rations", feed_rations_report(db))
        _write(db, "rate", feed_rate_report(db))
        _write(db, "rate_by_day", feed_rate_by_day_report(db, today=on_date))
        _write(db, "parameters", {"sections": editor_sections(db)})
        for month_key in usage_month_options(db, today=on_date):
            year, month = month_key.split("-")
            _save_usage_month(db, dt.date(int(year), int(month), 1))
        for month_key in operator_month_options(db, today=on_date):
            year, month = month_key.split("-")
            _save_operators_month(db, dt.date(int(year), int(month), 1))
        db.commit()
    logger.info("Saved Feed pages")


def save_feed_pages_after_import(*, today: dt.date | None = None) -> None:
    from services.database import SessionLocal

    db = SessionLocal()
    try:
        save_feed_pages(db, today=today)
    except Exception:
        db.rollback()
        logger.exception("Could not save Feed pages after the Feedlync import")
        raise
    finally:
        db.close()


def save_parameters_page(db: Session) -> None:
    """Replace the saved Parameters page after the band limits change."""
    with _LOCK:
        _write(db, "parameters", {"sections": editor_sections(db)})
        db.commit()


def _ensure(db: Session, name: str, compute) -> Any:
    found = _read(db, name)
    if found is not None:
        return found
    with _LOCK:
        found = _read(db, name)
        if found is not None:
            return found
        payload = compute()
        _write(db, name, payload)
        db.commit()
        found = _read(db, name)
        if found is None:
            raise RuntimeError(f"Feed page {name} was not saved")
        return found


def stored_cost_per_litre_report(
    db: Session, *, today: dt.date | None = None
) -> dict[str, Any]:
    on_date = today or uk_today()
    found = _ensure(
        db,
        "cost_per_l",
        lambda: feed_cost_per_litre_report(db, today=on_date),
    )
    return dict(found)


def _group_ids(report: dict[str, Any]) -> list[str]:
    ids = [str(group.get("id") or "") for group in report.get("groups") or []]
    for farm in report.get("farms") or []:
        ids.extend(str(group.get("id") or "") for group in farm.get("groups") or [])
    return ids


def _saved_groups_need_refresh(report: dict[str, Any] | None) -> bool:
    """Old saved pages still have Pregnant Heifers or the previous group order."""
    if not isinstance(report, dict):
        return True
    ids = _group_ids(report)
    if "pregnant-heifer" in ids or "pre-mixes" in ids:
        return True
    rank = {group_id: index for index, group_id in enumerate(DISPLAY_ORDER)}
    herd = [str(group.get("id") or "") for group in report.get("groups") or []]
    if herd != sorted(herd, key=lambda group_id: rank.get(group_id, len(rank))):
        return True
    for farm in report.get("farms") or []:
        farm_ids = [str(group.get("id") or "") for group in farm.get("groups") or []]
        if farm_ids != sorted(farm_ids, key=lambda group_id: rank.get(group_id, len(rank))):
            return True
    return False


def _saved_dmi_needs_refresh(report: dict[str, Any] | None) -> bool:
    """Old saved Dry Matter Intake pages can miss WeaverWood or group sections."""
    if _saved_groups_need_refresh(report):
        return True
    if not isinstance(report, dict):
        return True
    chart_ids = [str(chart.get("id") or "") for chart in report.get("charts") or []]
    if "WWF" not in chart_ids:
        return True
    if report.get("farms") and not report.get("group_sections"):
        return True
    if not report.get("ww_names_are_weaverwood"):
        return True
    return False


def stored_dmi_report(
    db: Session,
    *,
    today: dt.date | None = None,
    selected_group: str | None = None,
    selected_farm: str | None = None,
) -> dict[str, Any]:
    on_date = today or uk_today()
    found = _read(db, "dmi")
    if _saved_dmi_needs_refresh(found if isinstance(found, dict) else None):
        found = feed_dmi_report(db, today=on_date)
        with _LOCK:
            _write(db, "dmi", found)
            db.commit()
    return _apply_group_selection(
        dict(found),
        selected_group=selected_group,
        selected_farm=selected_farm,
    )


def stored_rations_report(
    db: Session,
    *,
    selected_group: str | None = None,
    selected_farm: str | None = None,
) -> dict[str, Any]:
    found = _read(db, "rations")
    if _saved_groups_need_refresh(found if isinstance(found, dict) else None):
        found = feed_rations_report(db)
        with _LOCK:
            _write(db, "rations", found)
            db.commit()
    return _apply_group_selection(
        dict(found),
        selected_group=selected_group,
        selected_farm=selected_farm,
    )


def _saved_rate_has_premixes(report: dict[str, Any] | None) -> bool:
    """Old saved Table by Ration or Table by Day pages can still list Pre-Mixes."""
    if not isinstance(report, dict):
        return True
    from services.feed_rations import feed_percent_pen_is_premix

    for ration in report.get("rations") or []:
        ration_name = ration.get("ration_name")
        for row in ration.get("rows") or []:
            if row.get("is_total"):
                continue
            if feed_percent_pen_is_premix(ration_name, row.get("group_name")):
                return True
    return False


def stored_rate_report(db: Session) -> dict[str, Any]:
    found = _read(db, "rate")
    if _saved_rate_has_premixes(found if isinstance(found, dict) else None):
        found = feed_rate_report(db)
        with _LOCK:
            _write(db, "rate", found)
            db.commit()
    return dict(found)


def stored_rate_by_day_report(
    db: Session,
    *,
    date_from: str | dt.date | None = None,
    date_to: str | dt.date | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    on_date = today or uk_today()
    found = _read(db, "rate_by_day")
    if _saved_rate_has_premixes(found if isinstance(found, dict) else None):
        found = feed_rate_by_day_report(db, today=on_date)
        with _LOCK:
            _write(db, "rate_by_day", found)
            db.commit()
    found = dict(found)
    return apply_feed_rate_by_day_range(
        found,
        date_from=date_from,
        date_to=date_to,
        today=today or uk_today(),
    )


def stored_parameters_sections(db: Session) -> list[dict[str, Any]]:
    found = _ensure(db, "parameters", lambda: {"sections": editor_sections(db)})
    sections = found.get("sections") if isinstance(found, dict) else None
    return list(sections or [])


def stored_usage_report(
    db: Session, *, month: dt.date, farm: str | None = None
) -> dict[str, Any]:
    name = f"usage.{_month_key(month)}"
    found = _ensure(db, name, lambda: _usage_payload(db, month))
    if not isinstance(found, dict):
        found = _usage_payload(db, month)
    selected = (farm or "").strip()
    if selected and selected.casefold() != "all":
        farms = found.get("farms") or {}
        for farm_name, report in farms.items():
            if str(farm_name).casefold() == selected.casefold():
                return dict(report)
    return dict(found.get("all") or feed_usage_report(db, month=month))


def stored_operator_report(db: Session, *, month: dt.date) -> dict[str, Any]:
    name = f"operators.{_month_key(month)}"
    return dict(_ensure(db, name, lambda: feed_operator_report(db, month=month)))


def stored_operator_low_loads(
    db: Session, *, month: dt.date, operator_key: str
) -> dict[str, Any]:
    name = f"operators.{_month_key(month)}.low.{_safe(operator_key)}"
    return dict(
        _ensure(
            db,
            name,
            lambda: feed_operator_low_loads(db, month=month, operator_key=operator_key),
        )
    )


def stored_operator_load_detail(
    db: Session, *, month: dt.date, operator_key: str, load_id: str
) -> dict[str, Any] | None:
    name = (
        f"operators.{_month_key(month)}.load.{_safe(operator_key)}.{_safe(load_id)}"
    )
    found = _read(db, name)
    if found is not None:
        return None if found.get("missing") else dict(found)
    with _LOCK:
        found = _read(db, name)
        if found is not None:
            return None if found.get("missing") else dict(found)
        detail = feed_operator_load_detail(
            db, month=month, operator_key=operator_key, load_id=load_id
        )
        _write(db, name, {"missing": True} if detail is None else detail)
        db.commit()
        return detail
