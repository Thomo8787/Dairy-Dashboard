"""Events page metadata and Flask query helpers."""

from __future__ import annotations

from datetime import date
from typing import Any

from flask import has_request_context, request

from services.events_common import DISEASE_EVENT_LABELS, DISEASE_FILTER_OPTIONS, HEALTH_STOCK_GROUPS
from services.farms import FARM_CHART_COLORS, FARMS, HERD_FARM_OPTIONS

EVENT_PAGES: dict[str, dict[str, Any]] = {
    "calvings": {
        "heading": "Calvings",
        "chart_title": "Calvings by Month",
        "nav": "events_calvings",
        "template": "events/report.html",
        "show_lact_filter": True,
    },
    "sales": {
        "heading": "Sales",
        "chart_title": "Sales by Month",
        "nav": "events_sales",
        "template": "events/report.html",
        "show_parity_filter": True,
        "show_parity_beef": True,
        "show_reason_table": True,
    },
    "deaths": {
        "heading": "Deaths",
        "chart_title": "Deaths by Month",
        "nav": "events_deaths",
        "template": "events/report.html",
        "show_stock_group_filter": True,
    },
    "disease": {
        "heading": "Disease",
        "chart_title": "Disease Episodes by Month",
        "nav": "events_disease",
        "template": "events/report.html",
        "show_stock_group_filter": True,
        "show_disease_filter": True,
        "show_disease_scatter": True,
    },
    "hooftrimming": {
        "heading": "Hoof Trimming",
        "chart_title": "Foot Trims by Month",
        "nav": "events_hooftrimming",
        "template": "events/report.html",
        "show_hooftrimming_charts": True,
    },
    "breedings": {
        "heading": "Breedings",
        "chart_title": "Breedings by Month",
        "nav": "events_breedings",
        "template": "events/report.html",
        "show_parity_filter": True,
        "show_breedings_semen_chart": True,
        "show_breedings_semen_table": True,
        "show_breedings_sire_settings": True,
    },
    "births": {
        "heading": "Births",
        "chart_title": "Births by Month",
        "nav": "events_births",
        "template": "events/births.html",
    },
    "total-protein": {
        "heading": "Total Protein",
        "chart_title": "Calf Serum Total Protein",
        "nav": "events_total_protein",
        "template": "events/total_protein.html",
    },
    "urine-ph": {
        "heading": "Urine PH",
        "chart_title": "Urine pH",
        "nav": "events_urine_ph",
        "template": "events/urine_ph.html",
    },
    "weights": {
        "heading": "Weights",
        "chart_title": "Dairy heifer weights",
        "nav": "events_weights",
        "template": "events/weights.html",
    },
}


def farm_titles() -> dict[str, str]:
    titles = {farm.code: f"{farm.name} ({farm.code})" for farm in FARMS}
    titles["total"] = "Combined (All Farms)"
    return titles


def initial_disease_from_request() -> str:
    """Disease code from ``?disease=`` when it is a real filter option.

    Home Health tiles link here with the clicked farm and ``disease=MAST``
    (Mastitis (all)). Unknown codes stay on the page default, All diseases.
    """
    if not has_request_context():
        return ""
    raw = (request.args.get("disease") or "").strip().upper()
    if raw in DISEASE_FILTER_OPTIONS:
        return raw
    return ""


# High enough that a Health-link age (0–90 or 91 upward) is a valid input
# before the report knows the oldest animal.
_Y_INPUT_CEILING = 20000


def _non_negative_int_arg(name: str) -> int | None:
    if not has_request_context() or name not in request.args:
        return None
    raw = (request.args.get(name) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    if value < 0:
        return None
    return value


def health_stock_link_state() -> dict[str, Any]:
    """Stock group and age box a Health tile puts on Disease or Deaths.

    No stock in the URL keeps the page default: Dairy on, and on Disease
    the DIM box fills in after the data loads. A cow tile sends stock=dairy
    and leaves DIM empty. Calf, youngstock, and beef tiles send that stock
    group and leave the age box empty, because the group is already the
    same split as the tile.
    """
    stock: list[str] = []
    y_min: int | None = None
    y_max: int | None = None
    if has_request_context():
        stock = [group for group in request.args.getlist("stock") if group in HEALTH_STOCK_GROUPS]
        y_min = _non_negative_int_arg("y_min")
        y_max = _non_negative_int_arg("y_max")
    y_from_url = y_min is not None or y_max is not None
    leave_y_unset = bool(stock) and not y_from_url
    rearing_only = bool(stock) and "dairy" not in stock
    if y_from_url:
        y_input_min: int | str = 0 if y_min is None else y_min
        y_input_max: int | str = "" if y_max is None else y_max
        y_input_ceiling = _Y_INPUT_CEILING
        y_open_ended = y_max is None and y_min is not None
    elif leave_y_unset:
        y_input_min = ""
        y_input_max = ""
        y_input_ceiling = _Y_INPUT_CEILING
        y_open_ended = False
    else:
        y_input_min = 0
        y_input_max = 0
        y_input_ceiling = 0
        y_open_ended = False
    return {
        "initial_stock": stock,
        "initial_y_min": y_min,
        "initial_y_max": y_max,
        "y_from_url": y_from_url,
        "leave_y_unset": leave_y_unset,
        "age_axis": rearing_only,
        "y_input_min": y_input_min,
        "y_input_max": y_input_max,
        "y_input_ceiling": y_input_ceiling,
        "y_open_ended": y_open_ended,
    }


def events_template_extras(slug: str, *, is_admin: bool) -> dict[str, Any]:
    page = EVENT_PAGES[slug]
    link = health_stock_link_state() if slug in {"disease", "deaths"} else {
        "initial_stock": [],
        "initial_y_min": None,
        "initial_y_max": None,
        "y_from_url": False,
        "leave_y_unset": False,
        "age_axis": False,
        "y_input_min": 0,
        "y_input_max": 0,
        "y_input_ceiling": 0,
        "y_open_ended": False,
    }
    extras = {
        "page_heading": page["heading"],
        "chart_title": page["chart_title"],
        "api_slug": slug,
        "farm_options": list(HERD_FARM_OPTIONS),
        "farm_colors": FARM_CHART_COLORS,
        "farm_titles": farm_titles(),
        "show_lact_filter": bool(page.get("show_lact_filter")),
        "show_parity_filter": bool(page.get("show_parity_filter")),
        "show_stock_group_filter": bool(page.get("show_stock_group_filter")),
        "show_parity_beef": bool(page.get("show_parity_beef")),
        "parity_exclusive": False,
        "parity_default_both": False,
        "show_disease_filter": bool(page.get("show_disease_filter")),
        "show_disease_scatter": bool(page.get("show_disease_scatter")),
        "show_reason_table": bool(page.get("show_reason_table")),
        "show_breedings_semen_chart": bool(page.get("show_breedings_semen_chart")),
        "show_breedings_semen_table": bool(page.get("show_breedings_semen_table")),
        "show_breedings_sire_settings": bool(page.get("show_breedings_sire_settings")),
        "show_hooftrimming_charts": bool(page.get("show_hooftrimming_charts")),
        "can_edit_sires": is_admin,
        "disease_options": [
            {"value": code, "label": DISEASE_EVENT_LABELS.get(code, code)}
            for code in DISEASE_FILTER_OPTIONS
        ],
        "initial_disease": (
            initial_disease_from_request() if page.get("show_disease_filter") else ""
        ),
        **link,
    }
    return extras


def _parse_date_arg(name: str) -> date | None:
    raw = (request.args.get(name) or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _parse_int_arg(name: str) -> int | None:
    raw = (request.args.get(name) or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None
