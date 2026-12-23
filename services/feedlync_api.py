"""Fetch the current Feedlync recipe, monthly Loaded Mixes usage, intake, and operator accuracy.

Feed rate comes from /rations and /rations/{id}. Dated Feed % for Table by Day
comes from SyncData/ChangesLogs FeedPlan ration-factor rows, walked back from
the current feed plans. Monthly usage comes from
Loads/IngredientSpends, with hand-added ingredients that endpoint omits filled
from Loads/FeedPlanLoadIngredientSpendsByDate. Dry matter intake is the Intake
DMI figure, drymatterQuantityPerAnimal, from Loads/SummaryLoadsByPen. Operator
load accuracy comes from Loads/OperatorAccuracy, with names filled from
Operators. The number of loads is Loads/LoadsWithPagination totalCount for
that operator. Individual loads, dates, planned and loaded weights, and
ingredients come from Loads/LoadsWithPagination, with Loads/{id} filling
ingredients or names when the list omits them. The farm is whichever farm the login
can see whose name contains Thomasson. WeaverWood and Dorfold farms are
kept as well when the login can see them. Other farms are not used.
"""
from __future__ import annotations

import calendar
import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.orm import Session

from services.feedlync_auth import (
    FeedlyncAuthError,
    auto_login_enabled,
    login_and_store,
    public_error,
    resolve_refresh_token,
    save_refresh_token,
)
from services.feedlync_config import (
    FEEDLYNC_API_BASE,
    FEEDLYNC_CLIENT_ID,
    FEEDLYNC_FARM_ID,
    FEEDLYNC_TOKEN_SCOPE,
    FEEDLYNC_TOKEN_URL,
)

_RATION_DETAIL_PARAMS = {
    "feedplans": "true",
    "ingredients": "true",
    "nutrients": "false",
    "ingredientNutrients": "false",
}
_SPEND_PATHS = ("Loads/IngredientSpends", "loads/ingredientspends")
_FEEDPLAN_SPEND_PATHS = (
    "Loads/FeedPlanLoadIngredientSpendsByDate",
    "loads/FeedPlanLoadIngredientSpendsByDate",
)
_SUMMARY_BY_PEN_PATHS = ("Loads/SummaryLoadsByPen",)
_DMI_FIELD = "drymatterQuantityPerAnimal"
_LONDON = ZoneInfo("Europe/London")
_OPERATOR_PATHS = ("Operators", "operators")
_OPERATOR_ACCURACY_PATHS = ("Loads/OperatorAccuracy", "loads/operatoraccuracy")
_OPERATOR_LOAD_PATHS = ("Loads/LoadsWithPagination", "loads/LoadsWithPagination")
_LOAD_DETAIL_PATHS = ("Loads/{load_id}", "loads/{load_id}")
_LOAD_PAGE_SIZE = 100
_CHANGELOG_PATHS = ("SyncData/ChangesLogs", "syncdata/changeslogs")
# Feedlync refuses an updateTime that is not after 9 Dec 2026 00:00.
FEED_PERCENT_CHANGELOG_AFTER = "2026-12-09T00:00:01"
FEED_PERCENT_HISTORY_START = dt.date(2026, 12, 9)
FEED_PERCENT_HISTORY_END = dt.date(2026, 12, 22)
_FACTOR_CHANGE = (
    "Ration factor for Pen {{property}} has changed from "
    "{{previousValue}} to {{currentValue}}"
)
_PEN_ADDED = "Pen {{property}} has been added"
_FACTOR_MATCH_TOLERANCE = 0.05


def month_bounds(year: int, month: int) -> tuple[dt.date, dt.date]:
    last = calendar.monthrange(year, month)[1]
    return dt.date(year, month, 1), dt.date(year, month, last)


def previous_calendar_month(today: dt.date | None = None) -> dt.date:
    current = today or dt.date.today()
    previous = current.replace(day=1) - dt.timedelta(days=1)
    return previous.replace(day=1)


def inclusive_london_range(period_start: dt.date, period_end: dt.date) -> tuple[str, str]:
    """Feedlync Intake window: London midnight through 1ms before the next midnight."""
    start = dt.datetime(
        period_start.year, period_start.month, period_start.day, tzinfo=_LONDON
    )
    end_exclusive = dt.datetime(
        period_end.year, period_end.month, period_end.day, tzinfo=_LONDON
    ) + dt.timedelta(days=1)
    end = end_exclusive - dt.timedelta(milliseconds=1)
    return _utc_stamp(start), _utc_stamp(end)


def _utc_stamp(value: dt.datetime) -> str:
    utc = value.astimezone(dt.timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def farm_local_range(period_start: dt.date, period_end: dt.date) -> tuple[str, str]:
    """Operator accuracy window from the public client.

    Loads/OperatorAccuracy is called with farm-local PlainDateTime values:
    midnight on the first day through 23:59:59.999 on the last day.
    """
    return (
        f"{period_start.isoformat()}T00:00:00",
        f"{period_end.isoformat()}T23:59:59.999",
    )


def utc_month_range(period_start: dt.date, period_end: dt.date) -> tuple[str, str]:
    """Feedlync last-month window: UTC midnight through the next midnight."""
    start = dt.datetime(
        period_start.year, period_start.month, period_start.day, tzinfo=dt.timezone.utc
    )
    end_exclusive = dt.datetime(
        period_end.year, period_end.month, period_end.day, tzinfo=dt.timezone.utc
    ) + dt.timedelta(days=1)
    return (
        start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        end_exclusive.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
    )


def iter_farms(summary: Any) -> list[dict[str, str]]:
    if isinstance(summary, list):
        farms = summary
    elif isinstance(summary, dict):
        farms = summary.get("farms") or summary.get("items") or []
    else:
        farms = []
    rows: list[dict[str, str]] = []
    for farm in farms:
        if not isinstance(farm, dict) or not farm.get("id"):
            continue
        name = str(farm.get("name") or farm.get("farmName") or "").strip()
        rows.append({"id": str(farm["id"]), "name": name})
    return rows


def _compact_farm_name(name: str | None) -> str:
    return "".join((name or "").casefold().split())


def _is_weaverwood_farm(name: str | None) -> bool:
    compact = _compact_farm_name(name)
    words = (name or "").casefold().replace("-", " ").replace("_", " ").split()
    if "weaverwood" in compact:
        return True
    return any(
        word in {"ww", "wwf"} or (word.startswith("ww") and word[2:].isdigit())
        for word in words
    )


def _is_dorfold_farm(name: str | None) -> bool:
    return "dorfold" in (name or "").casefold()


def _extra_feed_farms(farms: list[dict[str, str]]) -> list[dict[str, str]]:
    return [
        farm
        for farm in farms
        if _is_weaverwood_farm(farm.get("name")) or _is_dorfold_farm(farm.get("name"))
    ]


def select_thomasson_farms(
    summary: Any, *, farm_id_override: str = ""
) -> list[dict[str, str]]:
    """Use a Thomasson farm from the login's farm list.

    A name match wins. WeaverWood and Dorfold farms are kept with that
    match so their rations can be imported. One visible farm is used when
    the name does not say Thomasson. An explicit farm id is only a fallback
    when several farms are visible and none of them is named Thomasson.
    """
    farms = iter_farms(summary)
    matches = [farm for farm in farms if "thomasson" in farm["name"].casefold()]
    extras = _extra_feed_farms(farms)
    if matches:
        seen = {farm["id"] for farm in matches}
        chosen = list(matches)
        for farm in extras:
            if farm["id"] not in seen:
                chosen.append(farm)
                seen.add(farm["id"])
        return chosen
    if len(farms) == 1:
        return farms
    if extras and len(extras) == len(farms):
        return extras
    override_ids = [part.strip() for part in (farm_id_override or "").split(",") if part.strip()]
    if override_ids:
        by_id = {farm["id"]: farm for farm in farms}
        chosen = [by_id.get(farm_id) or {"id": farm_id, "name": ""} for farm_id in override_ids]
        seen = {farm["id"] for farm in chosen}
        for farm in extras:
            if farm["id"] not in seen:
                chosen.append(farm)
                seen.add(farm["id"])
        return chosen
    visible = ", ".join(farm["name"] or farm["id"] for farm in farms) or "none"
    raise ValueError(
        "Feedlync login can see more than one farm and none is named Thomasson "
        f"({visible})."
    )


def _as_float(value: Any) -> float:
    if value is None or value is False:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def recipe_totals(ration_ingredients: list[dict[str, Any]]) -> tuple[float, float, float]:
    fresh_per_cow = 0.0
    dm_per_cow = 0.0
    cost_per_cow = 0.0
    for row in ration_ingredients:
        amount = _as_float(row.get("amountField"))
        ingredient = row.get("ingredient") or {}
        drymatter = _as_float(ingredient.get("drymatter"))
        price = _as_float(ingredient.get("price"))
        fresh_per_cow += amount
        dm_per_cow += amount * drymatter / 100.0
        cost_per_cow += amount * price / 1000.0
    return fresh_per_cow, dm_per_cow, cost_per_cow


def ration_to_rows(
    ration: dict[str, Any],
    *,
    scraped_date: dt.date,
    farm_id: str,
    farm_name: str,
) -> list[dict[str, Any]]:
    """One snapshot row per visible pen on a ration's feed plan."""
    if ration.get("isHidden"):
        return []

    fresh_per_cow, dm_per_cow_base, cost_per_cow_base = recipe_totals(
        ration.get("rationIngredients") or []
    )
    rows: list[dict[str, Any]] = []
    for feed_plan in ration.get("feedPlans") or []:
        if feed_plan.get("isHidden"):
            continue
        for feed_plan_pen in feed_plan.get("feedPlanPens") or []:
            pen = feed_plan_pen.get("pen") or {}
            group_name = str(pen.get("name") or "").strip()
            if not group_name or group_name == "N/A":
                continue
            factor = _as_float(feed_plan_pen.get("rationsfactor"))
            if factor == 0:
                continue
            cow_count = pen.get("numberOfAnimals")
            cows = _as_float(cow_count) if cow_count is not None else 0.0
            dm_kg_per_cow = dm_per_cow_base * factor
            rows.append(
                {
                    "farm_id": farm_id,
                    "farm_name": farm_name,
                    "ration_name": ration.get("name") or "",
                    "group_name": group_name,
                    "cow_count": cow_count,
                    "feed_percent": round(factor * 100, 4),
                    "total_fresh": float(round(fresh_per_cow * factor * cows)),
                    "total_dm": round(dm_kg_per_cow * cows, 2),
                    "dm_kg_per_cow": round(dm_kg_per_cow, 2),
                    "cost": round(cost_per_cow_base * factor * cows, 2),
                    "scraped_date": scraped_date,
                }
            )
    return rows


def usage_ingredient_key(name: str) -> str:
    return " ".join((name or "").strip().casefold().split())


def ingredient_name(row: dict[str, Any]) -> str:
    nested = row.get("ingredient")
    if isinstance(nested, dict):
        name = nested.get("name") or nested.get("ingredientName")
        if name:
            return str(name).strip()
    for key in ("ingredientName", "name"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _as_fed_kg(row: dict[str, Any]) -> float:
    for key in (
        "quantity",
        "asFed",
        "asFedQuantity",
        "fresh",
        "freshQuantity",
        "loadedQuantity",
        "loaded",
        "weight",
    ):
        if key in row and row[key] is not None:
            return _as_float(row[key])
    return 0.0


def _dm_kg(row: dict[str, Any]) -> float:
    for key in (
        "drymatterQuantity",
        "dryMatterQuantity",
        "dmQuantity",
        "dmWeight",
        "drymatter",
        "dryMatter",
    ):
        if key in row and row[key] is not None:
            return _as_float(row[key])
    return 0.0


def _spend_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("ingredientSpends", "ingredients", "items", "data", "results", "rows"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _feedplan_daily_rows(payload: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        for value in payload.values():
            if isinstance(value, list):
                rows.extend(item for item in value if isinstance(item, dict))
    elif isinstance(payload, list):
        rows.extend(item for item in payload if isinstance(item, dict))
    return rows


def _add_usage(
    merged: dict[str, dict[str, Any]],
    *,
    farm_id: str,
    farm_name: str,
    name: str,
    as_fed_kg: float,
    dm_kg: float,
    cost: float,
) -> None:
    current = merged.setdefault(
        usage_ingredient_key(name),
        {
            "farm_id": farm_id,
            "farm_name": farm_name,
            "ingredient_name": name,
            "as_fed_kg": 0.0,
            "dm_kg": 0.0,
            "cost": 0.0,
        },
    )
    current["as_fed_kg"] = float(current["as_fed_kg"]) + as_fed_kg
    current["dm_kg"] = float(current["dm_kg"]) + dm_kg
    current["cost"] = float(current["cost"]) + cost


def merge_usage_ingredients(
    spends_payload: Any,
    feedplan_payload: Any | None,
    *,
    farm_id: str,
    farm_name: str,
) -> list[dict[str, Any]]:
    """Per-ingredient as-fed kg, DM kg, and cost for one farm.

    IngredientSpends is the mixer total. FeedPlanLoadIngredientSpendsByDate only
    fills ingredients that total omitted, so hand-added lines are kept without
    counting mixer ingredients twice.
    """
    merged: dict[str, dict[str, Any]] = {}
    for item in _spend_items(spends_payload):
        name = ingredient_name(item)
        if not name:
            continue
        _add_usage(
            merged,
            farm_id=farm_id,
            farm_name=farm_name,
            name=name,
            as_fed_kg=_as_fed_kg(item),
            dm_kg=_dm_kg(item),
            cost=_as_float(item.get("cost")),
        )
    existing = set(merged)
    for item in _feedplan_daily_rows(feedplan_payload):
        name = ingredient_name(item)
        if not name or usage_ingredient_key(name) in existing:
            continue
        as_fed = _as_float(item.get("quantity"))
        if as_fed <= 0:
            continue
        _add_usage(
            merged,
            farm_id=farm_id,
            farm_name=farm_name,
            name=name,
            as_fed_kg=as_fed,
            dm_kg=_as_float(item.get("drymatterQuantity")),
            cost=_as_float(item.get("cost")),
        )
    rows = list(merged.values())
    rows.sort(key=lambda row: (-float(row["as_fed_kg"]), str(row["ingredient_name"]).casefold()))
    return rows


def _refresh_access_token(client: httpx.Client, refresh_token: str) -> tuple[str, str | None]:
    response = client.post(
        FEEDLYNC_TOKEN_URL,
        data={
            "client_id": FEEDLYNC_CLIENT_ID,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "scope": FEEDLYNC_TOKEN_SCOPE,
            "client_info": "1",
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    if response.status_code in (400, 401):
        raise FeedlyncAuthError("Feedlync session expired.")
    response.raise_for_status()
    payload = response.json()
    access_token = payload.get("access_token")
    if not access_token:
        raise FeedlyncAuthError("Feedlync token response did not include an access token.")
    new_refresh = payload.get("refresh_token")
    return str(access_token), str(new_refresh) if new_refresh else None


def acquire_access_token(db: Session, client: httpx.Client) -> str:
    try:
        refresh_token = resolve_refresh_token(db)
    except FeedlyncAuthError:
        if not auto_login_enabled():
            raise
        refresh_token = login_and_store(db, client)

    try:
        access_token, new_refresh = _refresh_access_token(client, refresh_token)
    except FeedlyncAuthError:
        if not auto_login_enabled():
            raise
        refresh_token = login_and_store(db, client)
        access_token, new_refresh = _refresh_access_token(client, refresh_token)

    if new_refresh:
        save_refresh_token(db, new_refresh)
    return access_token


def _api_headers(access_token: str, farm_id: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {access_token}", "accept": "application/json"}
    if farm_id:
        headers["farm"] = farm_id
    return headers


def _checked_json(response: httpx.Response, label: str) -> Any:
    if response.status_code in (401, 403):
        raise FeedlyncAuthError("Feedlync session expired.")
    if response.status_code >= 400:
        raise ValueError(public_error(f"Feedlync {label} failed ({response.status_code})."))
    return response.json()


def _get_first_ok(
    client: httpx.Client,
    paths: tuple[str, ...],
    *,
    headers: dict[str, str],
    param_sets: tuple[dict[str, str], ...],
    label: str,
) -> Any:
    last_status = None
    for path in paths:
        for params in param_sets:
            response = client.get(f"{FEEDLYNC_API_BASE}/{path}", headers=headers, params=params)
            if response.status_code in (401, 403):
                raise FeedlyncAuthError("Feedlync session expired.")
            if response.status_code == 200:
                return response.json()
            last_status = response.status_code
    raise ValueError(public_error(f"Feedlync {label} failed ({last_status})."))


def _open_client(client: httpx.Client | None, timeout: float) -> tuple[httpx.Client, bool]:
    if client is not None:
        return client, False
    return httpx.Client(timeout=timeout, follow_redirects=False), True


def _farms_for_login(db: Session, client: httpx.Client) -> tuple[str, list[dict[str, str]]]:
    access_token = acquire_access_token(db, client)
    response = client.get(
        f"{FEEDLYNC_API_BASE}/farms/summary",
        headers=_api_headers(access_token),
    )
    summary = _checked_json(response, "farm list")
    farms = select_thomasson_farms(summary, farm_id_override=FEEDLYNC_FARM_ID)
    if not farms:
        raise ValueError("No farms returned from Feedlync.")
    return access_token, farms


def fetch_feed_rate_rows(
    db: Session,
    *,
    client: httpx.Client | None = None,
    scraped_date: dt.date | None = None,
) -> list[dict[str, Any]]:
    """Current recipe snapshot for each Thomasson farm the login can see."""
    on_date = scraped_date or dt.datetime.now(dt.timezone.utc).date()
    http, owns = _open_client(client, 60.0)
    rows: list[dict[str, Any]] = []
    try:
        access_token, farms = _farms_for_login(db, http)
        for farm in farms:
            response = http.get(
                f"{FEEDLYNC_API_BASE}/rations",
                headers=_api_headers(access_token, farm["id"]),
            )
            rations = _checked_json(response, "ration list")
            if not isinstance(rations, list):
                raise ValueError("Unexpected Feedlync ration list.")
            for summary in rations:
                if not isinstance(summary, dict) or not summary.get("id"):
                    continue
                detail = http.get(
                    f"{FEEDLYNC_API_BASE}/rations/{summary['id']}",
                    headers=_api_headers(access_token, farm["id"]),
                    params=_RATION_DETAIL_PARAMS,
                )
                ration = _checked_json(detail, "ration")
                if isinstance(ration, dict):
                    rows.extend(
                        ration_to_rows(
                            ration,
                            scraped_date=on_date,
                            farm_id=farm["id"],
                            farm_name=farm["name"],
                        )
                    )
    finally:
        if owns:
            http.close()
    return rows


def _changelog_messages(item: dict[str, Any]) -> list[dict[str, Any]]:
    raw = item.get("changeLogMessage")
    if isinstance(raw, list):
        return [row for row in raw if isinstance(row, dict)]
    if isinstance(raw, dict):
        return [raw]
    return []


def _changelog_stamp(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        stamp = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            stamp = dt.datetime.fromisoformat(text)
        except ValueError:
            return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp


def feed_plan_pens_from_ration(
    ration: dict[str, Any],
    *,
    farm_id: str,
    farm_name: str,
) -> list[dict[str, Any]]:
    """Current feed-plan pens, including the plan name used by the change log."""
    if ration.get("isHidden"):
        return []
    rows: list[dict[str, Any]] = []
    for feed_plan in ration.get("feedPlans") or []:
        if feed_plan.get("isHidden"):
            continue
        plan_name = str(feed_plan.get("name") or "").strip()
        if not plan_name:
            continue
        for feed_plan_pen in feed_plan.get("feedPlanPens") or []:
            pen = feed_plan_pen.get("pen") or {}
            group_name = str(pen.get("name") or "").strip()
            if not group_name or group_name == "N/A":
                continue
            factor = _as_float(feed_plan_pen.get("rationsfactor"))
            if factor == 0:
                continue
            rows.append(
                {
                    "farm_id": farm_id,
                    "farm_name": farm_name,
                    "ration_name": ration.get("name") or "",
                    "plan_name": plan_name,
                    "group_name": group_name,
                    "feed_percent": round(factor * 100, 4),
                }
            )
    return rows


def parse_feed_plan_factor_events(payload: Any) -> dict[str, Any]:
    """Ration-factor changes and pen-added events from ChangesLogs."""
    items = payload if isinstance(payload, list) else []
    changes: list[dict[str, Any]] = []
    added: dict[tuple[str, str], dt.date] = {}
    for item in items:
        if not isinstance(item, dict) or item.get("entity") != "FeedPlan":
            continue
        stamp = _changelog_stamp(item.get("changeDateTime"))
        if stamp is None:
            continue
        plan_name = str(item.get("entityName") or "").strip()
        if not plan_name:
            continue
        day = stamp.astimezone(_LONDON).date()
        for message in _changelog_messages(item):
            template = str(message.get("changeLog") or "")
            values = message.get("values") if isinstance(message.get("values"), dict) else {}
            pen = str(values.get("property") or "").strip()
            if not pen:
                continue
            if template == _PEN_ADDED:
                key = (plan_name, pen)
                previous = added.get(key)
                if previous is None or day < previous:
                    added[key] = day
                continue
            if template != _FACTOR_CHANGE:
                continue
            previous = _optional_float(values.get("previousValue"))
            current = _optional_float(values.get("currentValue"))
            if previous is None or current is None:
                continue
            changes.append(
                {
                    "plan_name": plan_name,
                    "group_name": pen,
                    "previous_percent": previous,
                    "current_percent": current,
                    "changed_at": stamp,
                    "changed_on": day,
                }
            )
    changes.sort(key=lambda row: (row["changed_at"], row["plan_name"], row["group_name"]))
    return {"changes": changes, "added": added}


def reconstruct_feed_percent_days(
    pens: list[dict[str, Any]],
    events: dict[str, Any],
    *,
    start: dt.date = FEED_PERCENT_HISTORY_START,
    end: dt.date = FEED_PERCENT_HISTORY_END,
) -> list[dict[str, Any]]:
    """End-of-day Feed % for each current pen, from change logs and current plans.

    A pen with no ration-factor change keeps the current plan percent. A pen
    added to a plan during the window is left empty on earlier days. A chain
    that does not match the current plan is left empty rather than guessed.
    """
    changes_by_pen: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for change in events.get("changes") or []:
        key = (str(change.get("plan_name") or ""), str(change.get("group_name") or ""))
        changes_by_pen.setdefault(key, []).append(change)
    added = events.get("added") or {}
    rows: list[dict[str, Any]] = []
    day = start
    while day <= end:
        for pen in pens:
            plan_name = str(pen.get("plan_name") or "")
            group_name = str(pen.get("group_name") or "")
            added_on = added.get((plan_name, group_name))
            if added_on is not None and day < added_on:
                continue
            current = pen.get("feed_percent")
            if current is None:
                continue
            value = float(current)
            history = changes_by_pen.get((plan_name, group_name)) or []
            if history:
                last = history[-1]["current_percent"]
                if abs(float(last) - value) > _FACTOR_MATCH_TOLERANCE:
                    continue
                for change in reversed(history):
                    if change["changed_on"] > day:
                        value = float(change["previous_percent"])
            if value == 0:
                continue
            rows.append(
                {
                    "farm_id": pen.get("farm_id") or "",
                    "farm_name": pen.get("farm_name") or "",
                    "ration_name": pen.get("ration_name") or "",
                    "group_name": group_name,
                    "feed_percent": round(value, 4),
                    "scraped_date": day,
                }
            )
        day += dt.timedelta(days=1)
    return rows


def fetch_feed_plan_pens(
    db: Session,
    *,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Current feed-plan pens for each farm the login can see."""
    http, owns = _open_client(client, 60.0)
    rows: list[dict[str, Any]] = []
    try:
        access_token, farms = _farms_for_login(db, http)
        for farm in farms:
            response = http.get(
                f"{FEEDLYNC_API_BASE}/rations",
                headers=_api_headers(access_token, farm["id"]),
            )
            rations = _checked_json(response, "ration list")
            if not isinstance(rations, list):
                raise ValueError("Unexpected Feedlync ration list.")
            for summary in rations:
                if not isinstance(summary, dict) or not summary.get("id"):
                    continue
                detail = http.get(
                    f"{FEEDLYNC_API_BASE}/rations/{summary['id']}",
                    headers=_api_headers(access_token, farm["id"]),
                    params=_RATION_DETAIL_PARAMS,
                )
                ration = _checked_json(detail, "ration")
                if isinstance(ration, dict):
                    rows.extend(
                        feed_plan_pens_from_ration(
                            ration,
                            farm_id=farm["id"],
                            farm_name=farm["name"],
                        )
                    )
    finally:
        if owns:
            http.close()
    return rows


def fetch_feed_plan_change_logs(
    db: Session,
    *,
    client: httpx.Client | None = None,
    update_time: str = FEED_PERCENT_CHANGELOG_AFTER,
) -> list[dict[str, Any]]:
    """FeedPlan change rows Feedlync still keeps, from the history cutoff."""
    http, owns = _open_client(client, 120.0)
    rows: list[dict[str, Any]] = []
    try:
        access_token, farms = _farms_for_login(db, http)
        for farm in farms:
            payload = _get_first_ok(
                http,
                _CHANGELOG_PATHS,
                headers=_api_headers(access_token, farm["id"]),
                param_sets=({"updateTime": update_time},),
                label="change log",
            )
            if isinstance(payload, list):
                rows.extend(item for item in payload if isinstance(item, dict))
            elif isinstance(payload, dict):
                nested = payload.get("items") or payload.get("data") or payload.get("results")
                if isinstance(nested, list):
                    rows.extend(item for item in nested if isinstance(item, dict))
    finally:
        if owns:
            http.close()
    return rows


def fetch_reconstructed_feed_percent_days(
    db: Session,
    *,
    client: httpx.Client | None = None,
    start: dt.date = FEED_PERCENT_HISTORY_START,
    end: dt.date = FEED_PERCENT_HISTORY_END,
) -> list[dict[str, Any]]:
    """Daily pen Feed % reconstructed from current plans and change logs."""
    http, owns = _open_client(client, 120.0)
    try:
        pens = fetch_feed_plan_pens(db, client=http)
        logs = fetch_feed_plan_change_logs(db, client=http)
        return reconstruct_feed_percent_days(
            pens,
            parse_feed_plan_factor_events(logs),
            start=start,
            end=end,
        )
    finally:
        if owns:
            http.close()



def fetch_usage_rows(
    db: Session,
    *,
    period_start: dt.date,
    period_end: dt.date,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Loaded Mixes ingredient totals for the Thomasson farm over a date range."""
    from_utc, to_utc = utc_month_range(period_start, period_end)
    param_sets = (
        {"from": from_utc, "to": to_utc},
        {"startDate": from_utc, "endDate": to_utc},
        {"fromDate": from_utc, "toDate": to_utc},
    )
    http, owns = _open_client(client, 120.0)
    rows: list[dict[str, Any]] = []
    try:
        access_token, farms = _farms_for_login(db, http)
        for farm in farms:
            headers = _api_headers(access_token, farm["id"])
            spends = _get_first_ok(
                http,
                _SPEND_PATHS,
                headers=headers,
                param_sets=param_sets,
                label="ingredient usage",
            )
            feedplan = None
            try:
                feedplan = _get_first_ok(
                    http,
                    _FEEDPLAN_SPEND_PATHS,
                    headers=headers,
                    param_sets=({"from": from_utc, "to": to_utc},),
                    label="feed-plan usage",
                )
            except ValueError:
                feedplan = None
            rows.extend(
                merge_usage_ingredients(
                    spends,
                    feedplan,
                    farm_id=farm["id"],
                    farm_name=farm["name"],
                )
            )
    finally:
        if owns:
            http.close()
    rows.sort(
        key=lambda row: (
            str(row["farm_name"]).casefold(),
            -float(row["as_fed_kg"]),
            str(row["ingredient_name"]).casefold(),
        )
    )
    return rows


def _pen_id(item: dict[str, Any]) -> str:
    for key in ("penId", "pen_id"):
        value = item.get(key)
        if value:
            return str(value).strip()
    pen = item.get("pen")
    if isinstance(pen, dict) and pen.get("id"):
        return str(pen["id"]).strip()
    return ""


def _pen_label(item: dict[str, Any], pen_names: dict[str, str]) -> str:
    for key in ("penName",):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    pen = item.get("pen")
    if isinstance(pen, dict):
        name = pen.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    pen_id = _pen_id(item)
    if pen_id and pen_names.get(pen_id):
        return pen_names[pen_id]
    return pen_id


def _intake_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _dmi_value(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _expand_summary_item(item: dict[str, Any]):
    nested = item.get("data")
    if isinstance(nested, list) and any(isinstance(point, dict) for point in nested):
        parent = {key: value for key, value in item.items() if key != "data"}
        for point in nested:
            if isinstance(point, dict):
                yield {**parent, **point}
        return
    yield item


def _iter_summary_items(payload: Any):
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                yield from _expand_summary_item(item)
        return
    if not isinstance(payload, dict):
        return
    for key in ("summaryLoads", "loads", "items", "data", "results", "rows"):
        value = payload.get(key)
        if isinstance(value, list):
            yield from _iter_summary_items(value)
            return
    yielded = False
    for value in payload.values():
        if isinstance(value, list):
            yielded = True
            yield from _iter_summary_items(value)
        elif isinstance(value, dict) and (
            "penId" in value or _DMI_FIELD in value or "data" in value
        ):
            yielded = True
            yield from _expand_summary_item(value)
    if not yielded and payload:
        yield from _expand_summary_item(payload)


def pen_name_map(payload: Any) -> dict[str, str]:
    rows: Any = payload
    if isinstance(payload, dict):
        rows = None
        for key in ("pens", "items", "data", "results"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
        if rows is None:
            return {}
    names: dict[str, str] = {}
    if not isinstance(rows, list):
        return names
    for pen in rows:
        if not isinstance(pen, dict) or not pen.get("id"):
            continue
        name = pen.get("name") or pen.get("penName")
        if isinstance(name, str) and name.strip():
            names[str(pen["id"])] = name.strip()
    return names


def _first_optional_float(item: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if key in item and item.get(key) is not None:
            value = _optional_float(item.get(key))
            if value is not None:
                return value
    return None


def _summary_cows(item: dict[str, Any]) -> float | None:
    return _first_optional_float(
        item, ("maxNumberOfAnimals", "numberOfAnimals", "animalCount", "animals")
    )


def _summary_fresh_kg(item: dict[str, Any]) -> float | None:
    """Fed kg from Summary By Pen. That page labels the figure Fed (Kg)."""
    return _first_optional_float(
        item,
        (
            "quantity",
            "asFedQuantity",
            "fedQuantity",
            "unloadedQuantity",
            "freshQuantity",
            "loadedQuantity",
        ),
    )


def _summary_dm_kg(item: dict[str, Any]) -> float | None:
    return _first_optional_float(
        item, ("drymatterQuantity", "dryMatterQuantity", "dmQuantity")
    )


def summary_to_dmi_rows(
    payload: Any,
    *,
    farm_id: str,
    farm_name: str,
    period_start: dt.date,
    period_end: dt.date,
    pen_names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Daily kg of dry matter consumed per cow from SummaryLoadsByPen.

    The Intake page reads drymatterQuantityPerAnimal. A row without that field
    is left out. Other dry-matter quantities are not turned into a per-cow figure.
    """
    names = pen_names or {}
    merged: dict[tuple[str, dt.date], dict[str, Any]] = {}
    saw_row = False
    saw_field = False
    for item in _iter_summary_items(payload):
        saw_row = True
        if _DMI_FIELD not in item or item.get(_DMI_FIELD) is None:
            continue
        saw_field = True
        dmi = _dmi_value(item.get(_DMI_FIELD))
        on_date = _intake_date(item.get("date") or item.get("intakeDate"))
        if dmi is None or on_date is None or on_date < period_start or on_date > period_end:
            continue
        pen_id = _pen_id(item)
        label = _pen_label(item, names)
        if not label:
            continue
        merged[(pen_id or label, on_date)] = {
            "farm_id": farm_id,
            "farm_name": farm_name,
            "pen_id": pen_id,
            "pen_name": label,
            "intake_date": on_date,
            "dmi_kg_per_cow": dmi,
            "cost": _optional_float(item.get("cost")),
            "cow_count": _summary_cows(item),
            "total_fresh": _summary_fresh_kg(item),
            "total_dm": _summary_dm_kg(item),
        }
    if saw_row and not saw_field:
        raise ValueError("Feedlync pen summary did not include dry matter intake.")
    rows = list(merged.values())
    rows.sort(key=lambda row: (str(row["pen_name"]).casefold(), row["intake_date"]))
    return rows


def _pen_names_for_farm(client: httpx.Client, headers: dict[str, str]) -> dict[str, str]:
    response = client.get(f"{FEEDLYNC_API_BASE}/Pens", headers=headers)
    if response.status_code in (401, 403):
        raise FeedlyncAuthError("Feedlync session expired.")
    if response.status_code != 200:
        return {}
    return pen_name_map(response.json())


def fetch_dmi_rows(
    db: Session,
    *,
    period_start: dt.date,
    period_end: dt.date,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Dry matter consumed per cow for each pen and day in the range."""
    from_utc, to_utc = inclusive_london_range(period_start, period_end)
    params = {"from": from_utc, "to": to_utc, "rollingAverage": "1"}
    http, owns = _open_client(client, 120.0)
    rows: list[dict[str, Any]] = []
    try:
        access_token, farms = _farms_for_login(db, http)
        for farm in farms:
            headers = _api_headers(access_token, farm["id"])
            summary = _get_first_ok(
                http,
                _SUMMARY_BY_PEN_PATHS,
                headers=headers,
                param_sets=(params,),
                label="dry matter intake",
            )
            rows.extend(
                summary_to_dmi_rows(
                    summary,
                    farm_id=farm["id"],
                    farm_name=farm["name"],
                    period_start=period_start,
                    period_end=period_end,
                    pen_names=_pen_names_for_farm(http, headers),
                )
            )
    finally:
        if owns:
            http.close()
    rows.sort(
        key=lambda row: (
            str(row["farm_name"]).casefold(),
            str(row["pen_name"]).casefold(),
            row["intake_date"],
        )
    )
    return rows


def _optional_float(value: Any) -> float | None:
    if value is None or value is False or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _list_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("operators", "items", "data", "results", "rows"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    if any(
        key in payload
        for key in ("id", "name", "operatorId", "dateAccuarcies", "dateAccuracies")
    ):
        return [payload]
    return []


def _is_hidden(item: dict[str, Any]) -> bool:
    value = item.get("isHidden", item.get("hidden"))
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes"}
    return bool(value)


def _operator_id(item: dict[str, Any]) -> str:
    for key in ("id", "operatorId"):
        value = item.get(key)
        if value:
            return str(value).strip()
    nested = item.get("operator")
    if isinstance(nested, dict) and nested.get("id"):
        return str(nested["id"]).strip()
    return ""


def _load_operator_id(item: dict[str, Any]) -> str:
    for key in ("operatorId", "loadOperatorId"):
        value = item.get(key)
        if value:
            return str(value).strip()
    nested = item.get("operator") or item.get("loadOperator")
    if isinstance(nested, dict) and nested.get("id"):
        return str(nested["id"]).strip()
    return ""


def _load_operator_name(item: dict[str, Any]) -> str:
    for key in ("operatorName", "loadOperatorName"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    nested = item.get("operator") or item.get("loadOperator")
    if isinstance(nested, dict):
        name = nested.get("name") or nested.get("operatorName")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return ""


def _nested_label(value: Any, *keys: str) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        for key in keys:
            text = value.get(key)
            if isinstance(text, str) and text.strip():
                return text.strip()
    return ""


def _load_feed_plan_name(item: dict[str, Any]) -> str:
    """Load title shown beside the date: feed plan, or the concentrate ingredient."""
    for key in ("feedPlanName", "rationName", "loadName"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    nested = _nested_label(
        item.get("feedPlan") or item.get("feedplan"),
        "name",
        "feedPlanName",
        "rationName",
    )
    if nested:
        return nested
    name = item.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    if item.get("concentrate"):
        ingredients = _ingredient_rows(item)
        if ingredients:
            return str(ingredients[0]["ingredient_name"])
    return ""


def _operator_name(item: dict[str, Any]) -> str:
    for key in ("name", "operatorName"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    nested = item.get("operator")
    if isinstance(nested, dict):
        name = nested.get("name") or nested.get("operatorName")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return ""


def _accuracy_days(item: dict[str, Any]) -> list[dict[str, Any]]:
    # The public client reads the misspelled dateAccuarcies field.
    for key in ("dateAccuarcies", "dateAccuracies"):
        value = item.get(key)
        if isinstance(value, list):
            return [day for day in value if isinstance(day, dict)]
    return []


def _day_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    text = str(value or "").strip()
    if len(text) < 10:
        return None
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        return None


def _day_error(day: dict[str, Any]) -> float | None:
    for key in ("error", "errorPercent", "loadError"):
        if key in day and day[key] is not None and day[key] != "":
            return _optional_float(day[key])
    return None


def _day_accuracy(day: dict[str, Any]) -> float | None:
    if "accuracy" in day and day["accuracy"] is not None and day["accuracy"] != "":
        return _optional_float(day["accuracy"])
    return None


def accuracy_from_error(error_percent: float) -> float:
    """Load accuracy is 100 minus the absolute mix error shown by Feedlync."""
    return max(0.0, 100.0 - abs(error_percent))


def _load_total(payload: Any) -> int:
    """Monthly load count from LoadsWithPagination.

    pageSize is 1, so the items array is not the month's total.
    """
    if isinstance(payload, dict) and payload.get("totalCount") is not None:
        return max(0, int(payload["totalCount"]))
    raise ValueError("Feedlync operator loads did not include a count.")


def _operator_load_counts(
    client: httpx.Client,
    *,
    headers: dict[str, str],
    operator_ids: list[str],
    period_start: dt.date,
    period_end: dt.date,
) -> dict[str, int]:
    """Count of mixer loads for each operator, matching the loads list.

    The loads page asks for inclusive farm instants and load statuses 1, 2,
    and 3. totalCount is the number of loads, not the number of days.
    """
    start, end = inclusive_london_range(period_start, period_end)
    counts: dict[str, int] = {}
    for operator_id in operator_ids:
        payload = _get_first_ok(
            client,
            _OPERATOR_LOAD_PATHS,
            headers=headers,
            param_sets=(
                {
                    "from": start,
                    "to": end,
                    "operators": operator_id,
                    "pageNumber": "0",
                    "pageSize": "1",
                    "loadStatus": ["1", "2", "3"],
                    "removeDuplicates": "true",
                },
                {
                    "from": start,
                    "to": end,
                    "operators": operator_id,
                    "pageNumber": "0",
                    "pageSize": "1",
                },
            ),
            label="operator loads",
        )
        counts[operator_id] = _load_total(payload)
    return counts


def operator_accuracy_rows(
    operators_payload: Any,
    accuracy_payload: Any,
    *,
    farm_id: str,
    farm_name: str,
    period_start: dt.date,
    period_end: dt.date,
) -> list[dict[str, Any]]:
    """One row per operator-day, plus a placeholder when an operator loaded nothing.

    Hidden operators are left out. A day counts only when OperatorAccuracy sent
    an error (the public client's field) or an accuracy percent.
    """
    hidden_ids: set[str] = set()
    hidden_names: set[str] = set()
    by_id: dict[str, dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}

    def blank(operator_id: str, name: str) -> dict[str, Any]:
        return {
            "operator_id": operator_id,
            "operator_name": name,
            "days": {},
        }

    for item in _list_items(operators_payload):
        operator_id = _operator_id(item)
        name = _operator_name(item)
        if not operator_id and not name:
            continue
        if _is_hidden(item):
            if operator_id:
                hidden_ids.add(operator_id)
            if name:
                hidden_names.add(name.casefold())
            continue
        record = blank(operator_id, name)
        if operator_id:
            by_id[operator_id] = record
        if name:
            by_name.setdefault(name.casefold(), record)

    def lookup(operator_id: str, name: str) -> dict[str, Any] | None:
        if operator_id and operator_id in hidden_ids:
            return None
        if name and name.casefold() in hidden_names and operator_id not in by_id:
            return None
        if operator_id and operator_id in by_id:
            record = by_id[operator_id]
            if name and not record["operator_name"]:
                record["operator_name"] = name
            return record
        if name and name.casefold() in by_name:
            record = by_name[name.casefold()]
            if operator_id and not record["operator_id"]:
                record["operator_id"] = operator_id
                by_id[operator_id] = record
            return record
        record = blank(operator_id, name)
        if operator_id:
            by_id[operator_id] = record
        if name:
            by_name[name.casefold()] = record
        return record

    for item in _list_items(accuracy_payload):
        if _is_hidden(item):
            continue
        record = lookup(_operator_id(item), _operator_name(item))
        if record is None:
            continue
        for day in _accuracy_days(item):
            on_date = _day_date(day.get("date") or day.get("accuracyDate"))
            if on_date is None or on_date < period_start or on_date > period_end:
                continue
            error = _day_error(day)
            accuracy = None if error is not None else _day_accuracy(day)
            if error is None and accuracy is None:
                continue
            bucket = record["days"].setdefault(on_date, {"errors": [], "accuracies": []})
            if error is not None:
                bucket["errors"].append(error)
            if accuracy is not None:
                bucket["accuracies"].append(accuracy)

    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    for record in list(by_id.values()) + list(by_name.values()):
        if id(record) in seen:
            continue
        seen.add(id(record))
        name = record["operator_name"] or "Unnamed operator"
        if not record["days"]:
            rows.append(
                {
                    "farm_id": farm_id,
                    "farm_name": farm_name,
                    "operator_id": record["operator_id"],
                    "operator_name": name,
                    "accuracy_date": None,
                    "error_percent": None,
                    "accuracy_percent": None,
                }
            )
            continue
        for on_date in sorted(record["days"]):
            bucket = record["days"][on_date]
            if bucket["errors"]:
                error = sum(bucket["errors"]) / len(bucket["errors"])
                accuracy = accuracy_from_error(error)
            else:
                error = None
                accuracy = sum(bucket["accuracies"]) / len(bucket["accuracies"])
            rows.append(
                {
                    "farm_id": farm_id,
                    "farm_name": farm_name,
                    "operator_id": record["operator_id"],
                    "operator_name": name,
                    "accuracy_date": on_date,
                    "error_percent": error,
                    "accuracy_percent": accuracy,
                }
            )
    rows.sort(
        key=lambda row: (
            str(row["farm_name"]).casefold(),
            str(row["operator_name"]).casefold(),
            row["accuracy_date"] or dt.date.min,
        )
    )
    return rows


def fetch_operator_accuracy_rows(
    db: Session,
    *,
    period_start: dt.date,
    period_end: dt.date,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Mix load accuracy for each visible operator on the Thomasson farm."""
    start, end = farm_local_range(period_start, period_end)
    http, owns = _open_client(client, 120.0)
    rows: list[dict[str, Any]] = []
    try:
        access_token, farms = _farms_for_login(db, http)
        for farm in farms:
            headers = _api_headers(access_token, farm["id"])
            try:
                operators_payload = _get_first_ok(
                    http,
                    _OPERATOR_PATHS,
                    headers=headers,
                    param_sets=({},),
                    label="operators",
                )
            except ValueError:
                operators_payload = []
            accuracy_payload = _get_first_ok(
                http,
                _OPERATOR_ACCURACY_PATHS,
                headers=headers,
                param_sets=({"from": start, "to": end},),
                label="operator accuracy",
            )
            farm_rows = operator_accuracy_rows(
                operators_payload,
                accuracy_payload,
                farm_id=farm["id"],
                farm_name=farm["name"],
                period_start=period_start,
                period_end=period_end,
            )
            operator_ids: list[str] = []
            seen_ids: set[str] = set()
            for row in farm_rows:
                operator_id = str(row.get("operator_id") or "")
                if operator_id and operator_id not in seen_ids:
                    seen_ids.add(operator_id)
                    operator_ids.append(operator_id)
            counts = _operator_load_counts(
                http,
                headers=headers,
                operator_ids=operator_ids,
                period_start=period_start,
                period_end=period_end,
            )
            for row in farm_rows:
                row["load_count"] = counts.get(str(row.get("operator_id") or ""))
            rows.extend(farm_rows)
    finally:
        if owns:
            http.close()
    return rows


def load_accuracy_from_weights(
    planned_kg: float | None, loaded_kg: float | None
) -> tuple[float | None, float | None]:
    """Accuracy is how closely the loaded mix matched the planned weight."""
    if planned_kg is None or loaded_kg is None or planned_kg <= 0:
        return None, None
    error = (float(loaded_kg) - float(planned_kg)) / float(planned_kg) * 100.0
    return accuracy_from_error(error), error


def _load_stamp(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        stamp = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            stamp = dt.datetime.fromisoformat(text)
        except ValueError:
            return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp


def _london_date(stamp: dt.datetime | None, fallback: Any = None) -> dt.date | None:
    if stamp is not None:
        return stamp.astimezone(_LONDON).date()
    return _day_date(fallback)


def _load_items(payload: Any) -> tuple[list[dict[str, Any]], int | None]:
    if isinstance(payload, list):
        items = [item for item in payload if isinstance(item, dict)]
        return items, len(items)
    if not isinstance(payload, dict):
        return [], None
    items: list[dict[str, Any]] = []
    for key in ("items", "data", "results", "rows", "loads"):
        value = payload.get(key)
        if isinstance(value, list):
            items = [item for item in value if isinstance(item, dict)]
            break
    total = payload.get("totalCount")
    try:
        count = int(total) if total is not None else None
    except (TypeError, ValueError):
        count = None
    return items, count


def _ingredient_rows(load: dict[str, Any]) -> list[dict[str, Any]]:
    raw = load.get("loadIngredients")
    if not isinstance(raw, list):
        raw = load.get("ingredients")
    if not isinstance(raw, list):
        return []
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        name = ingredient_name(item)
        if not name:
            continue
        planned = _optional_float(item.get("plannedQuantity"))
        loaded = _optional_float(
            item.get("quantity") if item.get("quantity") is not None else item.get("loadedQuantity")
        )
        accuracy, _error = load_accuracy_from_weights(planned, loaded)
        if accuracy is None:
            accuracy = _optional_float(item.get("accuracy"))
        rows.append(
            {
                "ingredient_name": name,
                "planned_kg": planned,
                "loaded_kg": loaded,
                "accuracy_percent": accuracy,
                "sort_order": index,
            }
        )
    return rows


def operator_load_row(
    item: dict[str, Any],
    *,
    farm_id: str,
    farm_name: str,
    period_start: dt.date,
    period_end: dt.date,
    hidden_ids: set[str] | None = None,
    hidden_names: set[str] | None = None,
) -> dict[str, Any] | None:
    """One mixer load, dated in farm time, with accuracy from planned vs loaded."""
    load_id = str(item.get("id") or item.get("loadId") or "").strip()
    if not load_id:
        return None
    operator_id = _load_operator_id(item)
    operator_name = _load_operator_name(item)
    if hidden_ids and operator_id and operator_id in hidden_ids:
        return None
    if hidden_names and operator_name and operator_name.casefold() in hidden_names:
        return None
    started = _load_stamp(item.get("utcDate") or item.get("date") or item.get("startDate"))
    load_date = _london_date(started, item.get("date") or item.get("utcDate"))
    if load_date is None or load_date < period_start or load_date > period_end:
        return None
    planned = _optional_float(item.get("plannedQuantity"))
    loaded = _optional_float(
        item.get("quantity") if item.get("quantity") is not None else item.get("loadedQuantity")
    )
    accuracy, error = load_accuracy_from_weights(planned, loaded)
    if accuracy is None:
        absolute = _optional_float(item.get("absoluteError"))
        if absolute is None:
            absolute = _day_error(item)
        if absolute is None:
            return None
        error = absolute
        accuracy = accuracy_from_error(absolute)
    return {
        "farm_id": farm_id,
        "farm_name": farm_name,
        "operator_id": operator_id,
        "operator_name": operator_name or "Unnamed operator",
        "load_id": load_id,
        "load_date": load_date,
        "load_started_at": started,
        "feed_plan_name": _load_feed_plan_name(item),
        "planned_kg": planned,
        "loaded_kg": loaded,
        "error_percent": error,
        "accuracy_percent": accuracy,
        "ingredients": _ingredient_rows(item),
    }


def _operator_names_by_id(payload: Any) -> dict[str, str]:
    names: dict[str, str] = {}
    for item in _list_items(payload):
        operator_id = _operator_id(item)
        name = _operator_name(item)
        if operator_id and name:
            names[operator_id] = name
    return names


def _hidden_operators(payload: Any) -> tuple[set[str], set[str]]:
    hidden_ids: set[str] = set()
    hidden_names: set[str] = set()
    for item in _list_items(payload):
        if not _is_hidden(item):
            continue
        operator_id = _operator_id(item)
        name = _operator_name(item)
        if operator_id:
            hidden_ids.add(operator_id)
        if name:
            hidden_names.add(name.casefold())
    return hidden_ids, hidden_names


def _fetch_load_detail(
    client: httpx.Client, *, headers: dict[str, str], load_id: str
) -> dict[str, Any] | None:
    last_status = None
    for path in _LOAD_DETAIL_PATHS:
        response = client.get(
            f"{FEEDLYNC_API_BASE}/{path.format(load_id=load_id)}",
            headers=headers,
        )
        if response.status_code in (401, 403):
            raise FeedlyncAuthError("Feedlync session expired.")
        if response.status_code == 200:
            payload = response.json()
            return payload if isinstance(payload, dict) else None
        last_status = response.status_code
    if last_status:
        return None
    return None


def _fetch_operator_load_pages(
    client: httpx.Client,
    *,
    headers: dict[str, str],
    period_start: dt.date,
    period_end: dt.date,
    operator_id: str | None = None,
) -> list[dict[str, Any]]:
    start, end = inclusive_london_range(period_start, period_end)
    collected: list[dict[str, Any]] = []
    page = 0
    while page < 500:
        params: dict[str, Any] = {
            "from": start,
            "to": end,
            "pageNumber": str(page),
            "pageSize": str(_LOAD_PAGE_SIZE),
            "loadStatus": ["1", "2", "3"],
            "removeDuplicates": "true",
            "feedPlan": "true",
            "loadOperator": "true",
            "device": "true",
        }
        if operator_id:
            params["operators"] = operator_id
        payload = _get_first_ok(
            client,
            _OPERATOR_LOAD_PATHS,
            headers=headers,
            param_sets=(
                params,
                {
                    "from": start,
                    "to": end,
                    "pageNumber": str(page),
                    "pageSize": str(_LOAD_PAGE_SIZE),
                    "feedPlan": "true",
                    "loadOperator": "true",
                    **({"operators": operator_id} if operator_id else {}),
                },
            ),
            label="operator loads",
        )
        items, total = _load_items(payload)
        collected.extend(items)
        if not items:
            break
        if total is not None and len(collected) >= total:
            break
        if len(items) < _LOAD_PAGE_SIZE:
            break
        page += 1
    return collected


def fetch_operator_load_rows(
    db: Session,
    *,
    period_start: dt.date,
    period_end: dt.date,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Mixer loads for the month, with ingredients, for each visible operator."""
    http, owns = _open_client(client, 120.0)
    rows: list[dict[str, Any]] = []
    try:
        access_token, farms = _farms_for_login(db, http)
        for farm in farms:
            headers = _api_headers(access_token, farm["id"])
            try:
                operators_payload = _get_first_ok(
                    http,
                    _OPERATOR_PATHS,
                    headers=headers,
                    param_sets=({},),
                    label="operators",
                )
            except ValueError:
                operators_payload = []
            hidden_ids, hidden_names = _hidden_operators(operators_payload)
            names_by_id = _operator_names_by_id(operators_payload)
            items = _fetch_operator_load_pages(
                http,
                headers=headers,
                period_start=period_start,
                period_end=period_end,
            )
            seen: set[str] = set()
            for item in items:
                load_id = str(item.get("id") or item.get("loadId") or "").strip()
                if load_id and load_id in seen:
                    continue
                detail = item
                operator_id = _load_operator_id(item)
                missing_plan = not _load_feed_plan_name(item)
                missing_operator = not _load_operator_name(item) and not (
                    operator_id and operator_id in names_by_id
                )
                if load_id and (
                    not _ingredient_rows(item) or missing_plan or missing_operator
                ):
                    fetched = _fetch_load_detail(http, headers=headers, load_id=load_id)
                    if fetched:
                        detail = {**item, **fetched}
                row = operator_load_row(
                    detail,
                    farm_id=farm["id"],
                    farm_name=farm["name"],
                    period_start=period_start,
                    period_end=period_end,
                    hidden_ids=hidden_ids,
                    hidden_names=hidden_names,
                )
                if row is None:
                    continue
                if (
                    (not row["operator_name"] or row["operator_name"] == "Unnamed operator")
                    and row["operator_id"]
                    and row["operator_id"] in names_by_id
                ):
                    row["operator_name"] = names_by_id[row["operator_id"]]
                    if hidden_names and row["operator_name"].casefold() in hidden_names:
                        continue
                if load_id:
                    seen.add(load_id)
                rows.append(row)
    finally:
        if owns:
            http.close()
    rows.sort(
        key=lambda row: (
            str(row["farm_name"]).casefold(),
            str(row["operator_name"]).casefold(),
            row["load_started_at"] or dt.datetime.min.replace(tzinfo=dt.timezone.utc),
            str(row["load_id"]),
        )
    )
    return rows
