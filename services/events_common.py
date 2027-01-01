"""Shared month pivot for cow event reports."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import Date, String, and_, bindparam, case, cast, func, literal, or_, select, text, tuple_
from sqlalchemy.orm import Session

from services.database import (
    BreedingSireClassification,
    CowEvent,
    HerdBirth,
    HerdInventory,
    StockBnameTransfer,
)
from services.event_farms import (
    EventFarmHistory,
    event_farm,
    event_farm_in,
    farms_sharing_file,
    moved_animals_too,
)
from services.farms import HERD_FARM_OPTIONS
from services.breeding_sires import classify_semen_type, load_sire_overrides, normalize_sire_code
from services.conception_matches import load_matches
from services.herd_import_utils import BEEF_CBREED_MIN, CATEGORY_DAIRY, category_from_birth
from services.inventory_valuation import inventory_sbrd_is_beef


def _farm_zero_counts() -> dict[str, int]:
    return {code: 0 for code in HERD_FARM_OPTIONS}


def _row_from_farm_counts(counts: dict[str, int], extra: dict[str, Any]) -> dict[str, Any]:
    row = dict(extra)
    total = 0
    for code in HERD_FARM_OPTIONS:
        value = int(counts.get(code, 0) or 0)
        row[code] = value
        total += value
    row["total"] = total
    return row


EVENT_PAGE_TYPES: dict[str, tuple[str, ...]] = {
    "calvings": ("FRESH",),
    "sales": ("SOLD",),
    "deaths": ("DIED",),
    "breedings": ("BRED",),
    "disease": (
        "ILL",
        "SCOURS",
        "SCOUR",
        "PNEU",
        "NAVAL",
        "NAVEL",
        "LAME",
        "MAST",
        "METR",
        "RP",
        "RESP",
        "INJURY",
        "ABORT",
        "DA",
        "MF",
        "DISCHAR",
        "GUTUP",
        "FRHRUM",
        "ILLMISC",
    ),
    "hooftrimming": ("FOOTRIM", "LAME"),
}

DISEASE_EVENT_LABELS: dict[str, str] = {
    "ILL": "Illness",
    "SCOURS": "Scours",
    "PNEU": "Pneumonia",
    "NAVEL": "Naval",
    "LAME": "Lameness",
    "MAST": "Mastitis (all)",
    "MAST_UDD": "Mastitis - Uddermint",
    "MAST_ABX": "Mastitis - Abx",
    "METR": "Metritis",
    "RP": "Retained Placenta",
    "RESP": "Respiratory",
    "INJURY": "Injury",
    "ABORT": "Abortion",
    "DA": "Displaced Abomasum",
    "MF": "Milk Fever",
    "DISCHAR": "Discharge",
    "GUTUP": "Gut Upset",
    "FRHRUM": "Fresh Rumination",
    "ILLMISC": "Misc Illness",
    "DIED": "Died",
}

# Virtual disease filters that query a base DairyComp event plus an extra predicate.
DISEASE_VIRTUAL_EVENT_MAP: dict[str, str] = {
    "MAST_UDD": "MAST",
    "MAST_ABX": "MAST",
}

DISEASE_FILTER_OPTIONS: tuple[str, ...] = (
    "ILL",
    "SCOURS",
    "PNEU",
    "NAVEL",
    "LAME",
    "MAST",
    "MAST_UDD",
    "MAST_ABX",
    "METR",
    "RP",
    "RESP",
    "INJURY",
    "ABORT",
    "DA",
    "MF",
    "DISCHAR",
    "GUTUP",
    "FRHRUM",
    "ILLMISC",
    "DIED",
)

# COF records scours as SCOUR. The other farms use SCOURS. Both spellings are
# one disease: the Scours filter, the tiles, the issues, and the 7-day gap.
SCOURS_EVENT_CODES: tuple[str, ...] = ("SCOURS", "SCOUR")

# COF records gut upset as GUTUPS. ALH, BNK, SFR, and PRK use GUTUP.
# The Gut Upset tile and the Gut Upset filter count that farm's code only.
GUT_UPSET_EVENT = "GUTUP"
GUT_UPSET_EVENT_BY_FARM: dict[str, str] = {"COF": "GUTUPS"}
GUT_UPSET_CODES_VERSION = "cof-gutups"

DEFAULT_DISEASE_EPISODE_GAP_DAYS = 7

# Minimum days between counted episodes for the same cow and disease type.
DISEASE_EPISODE_GAP_DAYS: dict[str, int] = {
    code: DEFAULT_DISEASE_EPISODE_GAP_DAYS for code in DISEASE_FILTER_OPTIONS
}

LACTATION_GROUPS: tuple[str, ...] = ("1", "2", "3+")
PARITY_GROUPS: tuple[str, ...] = ("primiparous", "multiparous", "beef")
PAGES_WITH_PARITY_FILTER: frozenset[str] = frozenset({"sales", "breedings"})
# Disease and Deaths. The same four groups as the Home health tiles.
# Calves are dairy heifers under 3 months. Youngstock is dairy heifers
# from the 3-month birthday. Dairy is the cow tiles (lactation 1 and
# above). Beef is a dairy bull or a beef animal at any lactation-0 age.
HEALTH_STOCK_GROUPS: tuple[str, ...] = ("calves", "youngstock", "dairy", "beef")
PAGES_WITH_STOCK_GROUP_FILTER: frozenset[str] = frozenset({"deaths", "disease"})
SALES_REASON_ORDER: tuple[str, ...] = ("OFS", "TB", "Beef", "Dairy", "CULL")
SALES_TABLE_REASON_ORDER: tuple[str, ...] = ("CULL", "TB", "OFS", "Beef", "Dairy")
SALES_DAIRY_REMARKS: tuple[str, ...] = ("CAR18", "CAR19", "DAIRY")
# DairyComp remark spellings grouped to the farm column shown under Dairy.
# CHERRY and CO are COF. PH is SFR. PARK and PKS are PKS. ARL and ALH are ALH.
DAIRY_FARM_REMARKS: tuple[str, ...] = (
    "CO",
    "CHERRY",
    "COF",
    "PH",
    "SFR",
    "PARK",
    "PARKES",
    "PKS",
    "PRK",
    "ARL",
    "ALH",
    "BNK",
)
SALES_TB_REMARKS: tuple[str, ...] = ("CAR11", "TB")
SALES_BEEF_REMARKS: tuple[str, ...] = ("CAR16", "BLADE", "DRAYTON", "WARREN")
SALES_MAPPED_REMARKS: tuple[str, ...] = (
    "OFS",
    *SALES_TB_REMARKS,
    *SALES_BEEF_REMARKS,
    *SALES_DAIRY_REMARKS,
    *DAIRY_FARM_REMARKS,
)
# DairyComp DIED + these remarks used to be rewritten to SOLD on import for sales
# reporting. We now keep the original DIED event for BCMS, and still treat them as
# sales in reporting via sales_classified_event_clause().
DIED_AS_SALES_REMARKS: tuple[str, ...] = ("TB", "OFS")
# Fallen-stock collectors recorded on DEST (DairyComp item codes).
# CNIELD is the SFR spelling of Cneild.
OFS_DEST_PREFIXES: tuple[str, ...] = ("OFS", "CNEILD", "CNIELD", "CSARG")
BREEDINGS_SEMEN_ORDER: tuple[str, ...] = ("beef", "dairy", "unknown")
# Lactation 0 is youngstock. The lower chart splits beef and dairy by that.
BREEDINGS_CHART_SERIES: tuple[str, ...] = (
    "beef_cows",
    "beef_youngstock",
    "dairy_cows",
    "dairy_youngstock",
    "unknown",
)
# The table keeps beef as one column and splits dairy into youngstock and cows.
BREEDINGS_TABLE_COLUMNS: tuple[str, ...] = (
    "beef",
    "dairy_youngstock",
    "dairy_cows",
    "unknown",
)


def _dest_upper():
    return func.upper(func.trim(CowEvent.dest))


def ofs_dest_clause():
    """DEST is OFS or a fallen-stock collector (Cneild / CSarg)."""
    dest = _dest_upper()
    return and_(
        CowEvent.dest.isnot(None),
        or_(*[dest.like(f"{prefix}%") for prefix in OFS_DEST_PREFIXES]),
    )


def _remark_upper():
    return func.upper(func.trim(func.coalesce(CowEvent.remark, "")))


def died_cert_clause():
    """DIED with Remark CERT / CERT BL / CERT NERVEDAM."""
    return and_(CowEvent.event == "DIED", _remark_upper().like("CERT%"))


def ofs_sales_clause():
    """Remark OFS, or DEST is a fallen-stock collector / OFS."""
    return or_(_remark_upper() == "OFS", ofs_dest_clause())


def dairy_remark_farm(remark: str | None) -> str | None:
    """Farm code for a dairy-sale remark. None when the remark is not a farm."""
    text = (remark or "").strip().upper()
    if not text:
        return None
    if text.startswith("CHERRY") or text in {"CO", "COF"}:
        return "COF"
    if text in {"PH", "SFR"} or text.startswith("PARK HALL"):
        return "SFR"
    if text in {"PARK", "PKS", "PRK", "PARKES"} or text.startswith("THE PARKES"):
        return "PKS"
    if text in {"ARL", "ALH"}:
        return "ALH"
    if text == "BNK":
        return "BNK"
    return None


def is_dairy_sale_remark(remark: str | None) -> bool:
    """True when the remark is a dairy code or a farm the cow went to."""
    text = (remark or "").strip().upper()
    return dairy_remark_farm(text) is not None or text in SALES_DAIRY_REMARKS


def dairy_remark_farm_expr(remark=None):
    """SQL label for the farm column under Dairy. CAR18 and DAIRY stay as written."""
    remark = _remark_upper() if remark is None else remark
    return case(
        (remark.like("CHERRY%"), literal("COF")),
        (remark.in_(("CO", "COF")), literal("COF")),
        (or_(remark.in_(("PH", "SFR")), remark.like("PARK HALL%")), literal("SFR")),
        (
            or_(
                remark.in_(("PARK", "PKS", "PRK", "PARKES")),
                remark.like("THE PARKES%"),
            ),
            literal("PKS"),
        ),
        (remark.in_(("ARL", "ALH")), literal("ALH")),
        (remark == "BNK", literal("BNK")),
        else_=remark,
    )


def dairy_remark_clause():
    """Remark CAR18, CAR19, Dairy, or a farm name such as CO, PH, Park, or ARL."""
    remark = _remark_upper()
    return or_(
        remark.like("CHERRY%"),
        remark.in_(("CO", "COF")),
        remark.in_(("PH", "SFR")),
        remark.like("PARK HALL%"),
        remark.in_(("PARK", "PKS", "PRK", "PARKES")),
        remark.like("THE PARKES%"),
        remark.in_(("ARL", "ALH", "BNK")),
        remark.in_(list(SALES_DAIRY_REMARKS)),
    )


def died_as_sales_clause():
    """DIED rows that Sales treats as TB/OFS (not fallen-stock Deaths)."""
    return and_(
        CowEvent.event == "DIED",
        or_(
            _remark_upper().in_(list(SALES_TB_REMARKS)),
            ofs_sales_clause(),
            _remark_upper().like("CERT%"),
        ),
    )


def sales_classified_event_clause():
    """SOLD, plus DIED events that sales reporting treats as TB/OFS sales."""
    return or_(
        CowEvent.event == "SOLD",
        died_as_sales_clause(),
    )


def death_report_event_clause():
    """True DIED events for deaths/fallen-stock reports (exclude TB/OFS sales-deaths)."""
    return and_(CowEvent.event == "DIED", ~died_as_sales_clause())

# Lactation 0 deaths before day 1, and deaths recorded as OTHER / SMALL / BVD,
# stay off calf mortality and the Deaths report. Day 1 is the first day that
# counts (age = event date - birth date). A death on the birth date stays out.
DEATHS_YOUNGSTOCK_MIN_AGE_DAYS = 1
DEATHS_YOUNGSTOCK_EXCLUDED_REMARKS: tuple[str, ...] = ("OTHER", "SMALL", "BVD")


def normalize_farms(farms: list[str] | None) -> list[str]:
    if not farms:
        return list(HERD_FARM_OPTIONS)
    return [f for f in farms if f in HERD_FARM_OPTIONS]


def normalize_lact_groups(lact_groups: list[str] | None) -> list[str] | None:
    if not lact_groups:
        return None
    selected = [group for group in lact_groups if group in LACTATION_GROUPS]
    return selected or None


def _apply_lact_groups(query, lact_groups: list[str] | None):
    if not lact_groups:
        return query
    conditions = []
    if "1" in lact_groups:
        conditions.append(CowEvent.lact == 1)
    if "2" in lact_groups:
        conditions.append(CowEvent.lact == 2)
    if "3+" in lact_groups:
        conditions.append(CowEvent.lact >= 3)
    if not conditions:
        return query
    return query.where(or_(*conditions))


def normalize_parity_groups(parity_groups: list[str] | None) -> list[str] | None:
    if not parity_groups:
        return None
    selected = [group for group in parity_groups if group in PARITY_GROUPS]
    return selected or None


def normalize_health_stock_groups(stock_groups: list[str] | None) -> list[str] | None:
    """Keep calves, youngstock, dairy, and beef, in that order."""
    if not stock_groups:
        return None
    wanted = {group.strip().lower() for group in stock_groups if group}
    selected = [group for group in HEALTH_STOCK_GROUPS if group in wanted]
    return selected or None


def report_uses_age_axis(
    parity_groups: list[str] | None,
    stock_groups: list[str] | None,
) -> bool:
    """Age in days when the selection is rearing stock, otherwise DIM.

    Sales and breedings still use the youngstock parity for an age axis.
    Disease uses the stock groups: calves, youngstock, and beef are age;
    dairy, or dairy mixed with those, is DIM.
    """
    if stock_groups is not None:
        return "dairy" not in stock_groups
    return parity_groups == ["primiparous"]


def normalize_disease_type(disease: str | None) -> str | None:
    if not disease:
        return None
    disease = disease.strip().upper()
    if disease not in DISEASE_FILTER_OPTIONS:
        return None
    return disease


def gut_upset_event_code(farm: str | None) -> str:
    """DairyComp gut-upset event for this farm. COF is GUTUPS; the others are GUTUP."""
    return GUT_UPSET_EVENT_BY_FARM.get(str(farm or "").strip().upper(), GUT_UPSET_EVENT)


def gut_upset_event_codes() -> tuple[str, ...]:
    """Every gut-upset spelling the tiles and the disease page read."""
    return tuple(dict.fromkeys((GUT_UPSET_EVENT, *GUT_UPSET_EVENT_BY_FARM.values())))


def gut_upset_event_clause(farms: list[str]):
    """SQL match for each farm's own gut-upset code."""
    grouped: dict[str, list[str]] = {}
    for farm in farms:
        grouped.setdefault(gut_upset_event_code(farm), []).append(farm)
    parts = [
        and_(CowEvent.event == code, CowEvent.farm.in_(farm_codes))
        for code, farm_codes in grouped.items()
        if farm_codes
    ]
    if not parts:
        return CowEvent.event == GUT_UPSET_EVENT
    if len(parts) == 1:
        return parts[0]
    return or_(*parts)


def disease_episode_code(event: str | None) -> str:
    """Code that shares an episode gap. SCOUR counts as SCOURS."""
    text = event or ""
    if text.strip().upper() == "SCOUR":
        return "SCOURS"
    return text


def disease_db_event_types(event_types: tuple[str, ...]) -> tuple[str, ...]:
    """Map disease filter codes (incl. virtual) to CowEvent.event values.

    The Scours filter includes both recorded spellings.
    """
    mapped: list[str] = []
    for code in event_types:
        base = DISEASE_VIRTUAL_EVENT_MAP.get(code, code)
        if base == "SCOURS":
            mapped.extend(SCOURS_EVENT_CODES)
        else:
            mapped.append(base)
    return tuple(dict.fromkeys(mapped))


# DairyComp MAST remarks. Any of these, in any case, is Uddermint.
# Everything else, including a blank remark and LOXICOM, is an antibiotic case.
UDDERMINT_REMARK_MARKERS: tuple[str, ...] = ("UDD", "UMINT", "UDMINT", "UDMIN", "KETUDM")


def is_uddermint_mastitis_remark(remark: str | None) -> bool:
    """True when a mastitis remark is Uddermint rather than an antibiotic treatment."""
    text = (remark or "").strip().upper()
    return any(marker in text for marker in UDDERMINT_REMARK_MARKERS)


def uddermint_mastitis_remark_clause():
    """SQL match for the same Uddermint remark markers."""
    remark = _remark_upper()
    return or_(*(remark.like(f"%{marker}%") for marker in UDDERMINT_REMARK_MARKERS))


def is_loxicom_only_mastitis_remark(remark: str | None) -> bool:
    """True when the DairyComp remark marks a Loxicom-only mastitis treatment."""
    if remark is None:
        return False
    return remark.strip().upper() == "LOXICOM"


def is_loxicom_only_remark(remark: str | None) -> bool:
    """SenseHub pneumonia exclusion: the remark is exactly LOXICOM."""
    return is_loxicom_only_mastitis_remark(remark)


def normalize_semen_types(semen_types: list[str] | None) -> list[str] | None:
    if not semen_types:
        return None
    selected = [value.lower() for value in semen_types if value.lower() in BREEDINGS_SEMEN_ORDER]
    return selected or None


def resolve_page_event_types(page_slug: str, disease: str | None = None) -> tuple[str, ...]:
    event_types = EVENT_PAGE_TYPES.get(page_slug)
    if not event_types:
        raise ValueError(f"Unknown events page: {page_slug}")
    if page_slug == "disease":
        selected = normalize_disease_type(disease)
        if selected:
            return (selected,)
    return event_types


def _apply_parity_groups(query, parity_groups: list[str] | None, *, split_beef: bool = False):
    if not parity_groups:
        return query

    if split_beef:
        # Sales page: Cows / dairy Youngstock / Beef (aligned with Stock Accruals).
        conditions = []
        if "multiparous" in parity_groups:
            conditions.append(and_(CowEvent.lact.isnot(None), CowEvent.lact > 0))
        if "primiparous" in parity_groups:
            conditions.append(
                and_(
                    CowEvent.lact == 0,
                    func.upper(func.coalesce(CowEvent.gndr, "")) == "F",
                    CowEvent.cbrd.isnot(None),
                    CowEvent.cbrd < BEEF_CBREED_MIN,
                )
            )
        if "beef" in parity_groups:
            conditions.append(
                and_(
                    CowEvent.lact == 0,
                    or_(
                        func.upper(func.coalesce(CowEvent.gndr, "")) != "F",
                        CowEvent.cbrd.is_(None),
                        CowEvent.cbrd >= BEEF_CBREED_MIN,
                    ),
                )
            )
        if not conditions:
            return query
        return query.where(or_(*conditions))

    conditions = []
    if "primiparous" in parity_groups:
        conditions.append(CowEvent.lact == 0)
    if "multiparous" in parity_groups:
        conditions.append(CowEvent.lact > 0)
    if not conditions:
        return query
    return query.where(or_(*conditions))


def _fiscal_year_from_date(value: dt.date) -> int:
    return value.year + 1 if value.month >= 4 else value.year


def _sort_key_from_date(value: dt.date) -> int:
    month = value.month
    fiscal_year = _fiscal_year_from_date(value)
    month_adjusted = month - 3 if month >= 4 else month + 9
    return fiscal_year * 100 + month_adjusted


def _month_start(value: dt.date) -> dt.date:
    return value.replace(day=1)


def _iter_month_starts(start: dt.date, end: dt.date) -> list[dt.date]:
    current = _month_start(start)
    end_month = _month_start(end)
    months: list[dt.date] = []
    while current <= end_month:
        months.append(current)
        if current.month == 12:
            current = dt.date(current.year + 1, 1, 1)
        else:
            current = dt.date(current.year, current.month + 1, 1)
    return months


def _month_count_inclusive(event_from: dt.date, event_to: dt.date) -> int:
    return len(_iter_month_starts(event_from, event_to))


def _build_range_summary(farm_totals: dict[str, int], month_count: int) -> dict[str, Any]:
    def avg(total: int) -> float:
        return round(total / month_count, 1) if month_count else 0.0

    grand_total = sum(int(farm_totals.get(code, 0) or 0) for code in HERD_FARM_OPTIONS)
    result: dict[str, Any] = {
        "total": grand_total,
        "month_count": month_count,
        "average_per_month": avg(grand_total),
        "farms": {},
    }
    for code in HERD_FARM_OPTIONS:
        total = int(farm_totals.get(code, 0) or 0)
        block = {"total": total, "average_per_month": avg(total)}
        result["farms"][code] = block
        result[code] = block
    return result


def _empty_range_summary() -> dict[str, Any]:
    return _build_range_summary(_farm_zero_counts(), 0)



def _get_fiscal_year_options(
    db: Session,
    event_types: tuple[str, ...],
    selected_farms: list[str],
) -> list[int]:
    rows = db.execute(
        select(CowEvent.fiscal_year)
        .where(CowEvent.event.in_(list(event_types)))
        .where(CowEvent.event_date.isnot(None))
        .where(event_farm_in(db, selected_farms))
        .where(CowEvent.fiscal_year.isnot(None))
        .distinct()
        .order_by(CowEvent.fiscal_year.desc())
    ).all()
    return [int(row[0]) for row in rows if row[0] is not None]


def _apply_fiscal_year(query, fiscal_year: int | None):
    if fiscal_year is None:
        return query
    return query.where(CowEvent.fiscal_year == fiscal_year)


def _sales_reason_expression():
    return case(
        (or_(ofs_sales_clause(), died_cert_clause()), literal("OFS")),
        (CowEvent.remark.in_(list(SALES_TB_REMARKS)), literal("TB")),
        (CowEvent.remark.in_(list(SALES_BEEF_REMARKS)), literal("Beef")),
        (dairy_remark_clause(), literal("Dairy")),
        else_=literal("CULL"),
    )


def _build_sales_table_rows(
    db: Session,
    *,
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    selected_parity_groups: list[str] | None,
    fiscal_year: int | None,
) -> list[dict[str, Any]]:
    reason_expr = _sales_reason_expression()
    counts_query = (
        select(
            CowEvent.month_label,
            reason_expr.label("reason"),
            event_farm(db),
            func.count(),
        )
        .where(sales_classified_event_clause())
        .where(CowEvent.event_date.isnot(None))
        .where(event_farm_in(db, selected_farms))
        .where(CowEvent.event_date >= effective_from)
        .where(CowEvent.event_date <= effective_to)
    )
    counts_query = _apply_parity_groups(counts_query, selected_parity_groups, split_beef=True)
    counts_query = _apply_fiscal_year(counts_query, fiscal_year)
    counts = db.execute(
        counts_query.group_by(CowEvent.month_label, reason_expr, "event_farm").order_by(
            func.min(CowEvent.sort_key), reason_expr
        )
    ).all()

    pivot: dict[str, dict[str, dict[str, int]]] = {}
    for month_label, reason, farm, count in counts:
        if not month_label or not reason or farm not in selected_farms:
            continue
        month_key = str(month_label)
        reason_key = str(reason)
        pivot.setdefault(month_key, {})
        pivot[month_key].setdefault(farm, {name: 0 for name in SALES_TABLE_REASON_ORDER})
        if reason_key in pivot[month_key][farm]:
            pivot[month_key][farm][reason_key] = int(count)

    table_rows: list[dict[str, Any]] = []
    for month_start in _iter_month_starts(effective_from, effective_to):
        event_month = month_start.strftime("%b-%y")
        month_counts = pivot.get(event_month, {})
        row: dict[str, Any] = {
            "event_month": event_month,
            "sort_key": _sort_key_from_date(month_start),
        }
        for farm in selected_farms:
            row[farm] = {
                reason: month_counts.get(farm, {}).get(reason, 0)
                for reason in SALES_TABLE_REASON_ORDER
            }
        table_rows.append(row)
    return table_rows


def _fiscal_year_calendar_bounds(fiscal_year: int) -> tuple[dt.date, dt.date]:
    """UK fiscal year: Apr (FY-1) through Mar (FY)."""
    return dt.date(fiscal_year - 1, 4, 1), dt.date(fiscal_year, 3, 31)


def _clamp_date(value: dt.date, min_date: dt.date, max_date: dt.date) -> dt.date:
    return max(min_date, min(value, max_date))


def _get_date_bounds(
    db: Session,
    event_types: tuple[str, ...],
    selected_farms: list[str],
    *,
    today: dt.date | None = None,
) -> tuple[dt.date | None, dt.date | None]:
    row = db.execute(
        select(
            func.min(CowEvent.event_date),
            func.max(CowEvent.event_date),
        )
        .where(CowEvent.event.in_(list(event_types)))
        .where(CowEvent.event_date.isnot(None))
        .where(event_farm_in(db, selected_farms))
    ).one()
    min_date = row[0]
    max_date = row[1]
    if min_date is None or max_date is None:
        return None, None
    if hasattr(min_date, "date"):
        min_date = min_date.date()
    if hasattr(max_date, "date"):
        max_date = max_date.date()
    # Keep the axis open through the current month even when no events have
    # happened yet (e.g. no DAs in July so far).
    reference = today or dt.date.today()
    if max_date < reference:
        max_date = reference
    return min_date, max_date


def _zero_fill_rows(
    pivot: dict[str, dict[str, int]],
    event_from: dt.date,
    event_to: dt.date,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for month_start in _iter_month_starts(event_from, event_to):
        sort_key = _sort_key_from_date(month_start)
        event_month = month_start.strftime("%b-%y")
        counts = pivot.get(event_month, _farm_zero_counts())
        rows.append(
            _row_from_farm_counts(
                counts,
                {"event_month": event_month, "sort_key": sort_key},
            )
        )
    return rows


def _disease_episode_gap_days(event: str) -> int:
    return DISEASE_EPISODE_GAP_DAYS.get(event, DEFAULT_DISEASE_EPISODE_GAP_DAYS)


def _animal_identifier(cow_id: str | None, etag: str | None) -> str | None:
    if cow_id:
        return str(cow_id)
    if etag:
        return f"etag:{etag}"
    return None


def _disease_event_date(record: dict[str, Any]) -> dt.date | None:
    """Event date for disease reports (CSV Date column, not EDAT)."""
    event_date = record.get("event_date")
    if event_date is None:
        return None
    if hasattr(event_date, "date"):
        return event_date.date()
    return event_date


def filter_disease_episode_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop repeat disease rows within each disease-specific episode gap for one animal.

    ``file_farm``, when a record has it, is the farm on the herd file and
    follows one animal across a move between ALH and BNK. ``farm`` is where
    that row is counted.

    SCOUR and SCOURS share that gap, so a treatment of either code inside 7
    days is the same scours episode. The row keeps the code that was recorded.
    """
    sorted_records = sorted(
        records,
        key=lambda record: (
            record.get("file_farm") or record.get("farm") or "",
            _animal_identifier(record.get("cow_id"), record.get("etag")) or "",
            disease_episode_code(record.get("event")),
            _disease_event_date(record) or dt.date.min,
        ),
    )
    last_counted: dict[tuple[str, str, str], dt.date] = {}
    kept: list[dict[str, Any]] = []
    for record in sorted_records:
        event_date = _disease_event_date(record)
        farm = record.get("file_farm") or record.get("farm")
        event = disease_episode_code(record.get("event"))
        if event_date is None or not farm or not event:
            continue
        animal = _animal_identifier(record.get("cow_id"), record.get("etag"))
        if animal is None:
            kept.append(record)
            continue
        key = (farm, animal, event)
        gap_days = _disease_episode_gap_days(event)
        previous = last_counted.get(key)
        if previous is None or (event_date - previous).days > gap_days:
            kept.append(record)
            last_counted[key] = event_date
    return kept


def filter_disease_episodes(
    events: list[tuple[str | None, str | None, str | None, dt.date | None, str | None, str | None]],
) -> list[tuple[str | None, str | None, str | None, dt.date | None, str | None, str | None]]:
    records = [
        {
            "cow_id": cow_id,
            "etag": etag,
            "event": event,
            "event_date": event_date,
            "farm": farm,
            "month_label": month_label,
        }
        for cow_id, etag, event, event_date, farm, month_label in events
    ]
    filtered = filter_disease_episode_records(records)
    return [
        (
            record.get("cow_id"),
            record.get("etag"),
            record.get("event"),
            record.get("event_date"),
            record.get("farm"),
            record.get("month_label"),
        )
        for record in filtered
    ]


_REARING_STOCK = frozenset({"calves", "youngstock", "beef"})


def _stock_lact_clause(stock_groups: list[str] | None):
    """SQL stand-in for the stock groups that are already a lactation split.

    Calves, youngstock, and beef are lactation 0. Dairy is lactation 1 and
    above. A youngstock tile used to load every disease row, including the
    cows, and drop the cows in Python.
    """
    if not stock_groups:
        return None
    selected = set(stock_groups)
    rearing = bool(selected & _REARING_STOCK)
    dairy = "dairy" in selected
    if rearing and not dairy:
        return CowEvent.lact == 0
    if dairy and not rearing:
        return CowEvent.lact >= 1
    return None


def _fetch_disease_event_records(
    db: Session,
    *,
    event_types: tuple[str, ...],
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    selected_parity_groups: list[str] | None,
    fiscal_year: int | None,
    selected_stock_groups: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Disease rows for the selected farms.

    ALH and BNK are both read when either is selected, so an episode that
    spans a move is still one episode. The caller keeps the selected farms.
    """
    db_event_types = disease_db_event_types(event_types)
    include_gut_upset = GUT_UPSET_EVENT in db_event_types
    if include_gut_upset:
        db_event_types = tuple(code for code in db_event_types if code != GUT_UPSET_EVENT)
    mastitis_kind = None
    if event_types == ("MAST_UDD",):
        mastitis_kind = "uddermint"
    elif event_types == ("MAST_ABX",):
        mastitis_kind = "abx"
    if "DIED" in db_event_types:
        # Match Deaths / fallen stock: DIED+TB/OFS (remark or DEST) are sales, not true deaths.
        non_died = [event for event in db_event_types if event != "DIED"]
        event_clause = (
            or_(death_report_event_clause(), CowEvent.event.in_(non_died))
            if non_died
            else death_report_event_clause()
        )
    elif db_event_types:
        event_clause = CowEvent.event.in_(list(db_event_types))
    else:
        event_clause = None
    if include_gut_upset:
        gut_clause = gut_upset_event_clause(farms_sharing_file(selected_farms))
        event_clause = gut_clause if event_clause is None else or_(event_clause, gut_clause)
    events_query = (
        select(
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.fdat,
            CowEvent.bdat,
            CowEvent.lact,
            CowEvent.farm,
            CowEvent.month_label,
            CowEvent.remark,
            CowEvent.cbrd,
            CowEvent.gndr,
            event_farm(db),
        )
        .where(event_clause)
        .where(CowEvent.event_date.isnot(None))
        .where(moved_animals_too(db, CowEvent, selected_farms))
        .where(CowEvent.event_date >= effective_from)
        .where(CowEvent.event_date <= effective_to)
    )
    if mastitis_kind == "uddermint":
        events_query = events_query.where(uddermint_mastitis_remark_clause())
    elif mastitis_kind == "abx":
        events_query = events_query.where(~uddermint_mastitis_remark_clause())
    events_query = _apply_parity_groups(events_query, selected_parity_groups)
    events_query = _apply_fiscal_year(events_query, fiscal_year)
    lact_clause = _stock_lact_clause(selected_stock_groups)
    if lact_clause is not None:
        events_query = events_query.where(lact_clause)
    rows = db.execute(events_query).all()
    records: list[dict[str, Any]] = []
    for row in rows:
        event = row[2]
        lact = row[6]
        event_date = row[3]
        bdat = row[5]
        remark = row[9]
        # Same youngstock death exclusions as the Deaths page when DIED is included.
        if (
            event == "DIED"
            and lact == 0
            and _exclude_youngstock_death(remark, event_date, bdat)
        ):
            continue
        records.append(
            {
                "cow_id": row[0],
                "etag": row[1],
                "event": event,
                "event_date": event_date,
                "fdat": row[4],
                "bdat": bdat,
                "lact": lact,
                "farm": row[12],
                "file_farm": row[7],
                "month_label": row[8],
                "remark": remark,
                "cbrd": row[10],
                "gndr": row[11],
            }
        )
    return records


def _mastitis_kind_pivot(
    records: list[dict[str, Any]],
    selected_farms: list[str],
) -> dict[str, dict[str, dict[str, int]]]:
    """Month → farm → uddermint/abx counts for the same rows as the episode pivot."""
    pivot: dict[str, dict[str, dict[str, int]]] = {}
    for record in records:
        event_date = _disease_event_date(record)
        farm = record.get("farm")
        if event_date is None or farm not in selected_farms:
            continue
        month_label = record.get("month_label")
        month_key = str(month_label or event_date.strftime("%b-%y"))
        counts = pivot.setdefault(month_key, {}).setdefault(
            farm, {"uddermint": 0, "abx": 0}
        )
        kind = "uddermint" if is_uddermint_mastitis_remark(record.get("remark")) else "abx"
        counts[kind] += 1
    return pivot


def _episode_pivot_from_records(
    records: list[dict[str, Any]],
    selected_farms: list[str],
) -> dict[str, dict[str, int]]:
    pivot: dict[str, dict[str, int]] = {}
    for record in records:
        event_date = _disease_event_date(record)
        farm = record.get("farm")
        if event_date is None or farm not in selected_farms:
            continue
        month_label = record.get("month_label")
        month_key = str(month_label or event_date.strftime("%b-%y"))
        pivot.setdefault(month_key, _farm_zero_counts())
        if farm in pivot[month_key]:
            pivot[month_key][farm] += 1
    return pivot


def _record_y_value(record: dict[str, Any], *, use_age: bool) -> int | None:
    event_day = _disease_event_date(record)
    if event_day is None:
        return None
    base_date = record.get("bdat") if use_age else record.get("fdat")
    if base_date is None:
        return None
    if hasattr(base_date, "date"):
        base_date = base_date.date()
    y_value = (event_day - base_date).days
    if y_value < 0:
        return None
    return y_value


def _disease_y_bounds(records: list[dict[str, Any]], *, use_age: bool) -> dict[str, int]:
    y_values = [_record_y_value(record, use_age=use_age) for record in records]
    valid = [y for y in y_values if y is not None]
    return {"min": 0, "max": max(valid, default=0)}


def _apply_y_range_filter(
    records: list[dict[str, Any]],
    y_min: int | None,
    y_max: int | None,
    *,
    use_age: bool,
) -> list[dict[str, Any]]:
    if y_min is None and y_max is None:
        return records
    lo = y_min if y_min is not None else 0
    hi = y_max if y_max is not None else 10**9
    filtered: list[dict[str, Any]] = []
    for record in records:
        y_value = _record_y_value(record, use_age=use_age)
        if y_value is None:
            continue
        if lo <= y_value <= hi:
            filtered.append(record)
    return filtered


def _build_disease_scatter(
    records: list[dict[str, Any]],
    *,
    use_age: bool,
    y_bounds: dict[str, int] | None = None,
) -> dict[str, Any]:
    y_axis_label = "Age (days)" if use_age else "DIM"
    points: list[dict[str, Any]] = []
    for record in records:
        event_day = _disease_event_date(record)
        farm = record.get("farm")
        y_value = _record_y_value(record, use_age=use_age)
        if event_day is None or not farm or y_value is None:
            continue
        points.append(
            {
                "x": event_day.isoformat(),
                "y": y_value,
                "farm": farm,
                "event": record.get("event"),
            }
        )
    bounds = y_bounds or _disease_y_bounds(records, use_age=use_age)
    return {
        "points": points,
        "y_axis_label": y_axis_label,
        "y_bounds": bounds,
    }


def _cohort_date_for_record(record: dict[str, Any], *, use_age: bool) -> dt.date | None:
    cohort_date = record.get("bdat") if use_age else record.get("fdat")
    if cohort_date is None:
        return None
    if hasattr(cohort_date, "date"):
        return cohort_date.date()
    return cohort_date


def _fetch_cow_cohort_rows(
    db: Session,
    selected_farms: list[str],
) -> list[tuple[str, str | None, str | None, dt.date]]:
    fresh_rows = db.execute(
        select(event_farm(db), CowEvent.cow_id, CowEvent.etag, CowEvent.fdat)
        .where(CowEvent.event == "FRESH")
        .where(CowEvent.fdat.isnot(None))
        .where(event_farm_in(db, selected_farms))
    ).all()
    if fresh_rows:
        return [(str(r[0]), r[1], r[2], r[3]) for r in fresh_rows]
    fallback = db.execute(
        select(CowEvent.farm, CowEvent.cow_id, CowEvent.etag, CowEvent.fdat)
        .where(CowEvent.lact > 0)
        .where(CowEvent.fdat.isnot(None))
        .where(CowEvent.farm.in_(selected_farms))
    ).all()
    return [(str(r[0]), r[1], r[2], r[3]) for r in fallback]


def _fetch_youngstock_cohort_rows(
    db: Session,
    selected_farms: list[str],
    *,
    born_from: dt.date | None = None,
    born_to: dt.date | None = None,
) -> list[tuple[str, str | None, str | None, dt.date]]:
    """Births in the report window.

    The incidence chart only looks up birth months inside that window.
    The fallback is every lactation-0 event, so it has to use the same
    window. An open-ended fallback loads the whole events table into the
    one web worker.
    """
    has_births = db.scalar(
        select(HerdBirth.id)
        .where(HerdBirth.bdat.isnot(None))
        .where(event_farm_in(db, selected_farms, HerdBirth))
        .limit(1)
    )
    birth_query = (
        select(event_farm(db, HerdBirth), HerdBirth.cow_id, HerdBirth.etag, HerdBirth.bdat)
        .where(HerdBirth.bdat.isnot(None))
        .where(event_farm_in(db, selected_farms, HerdBirth))
    )
    if born_from is not None:
        birth_query = birth_query.where(HerdBirth.bdat >= born_from)
    if born_to is not None:
        birth_query = birth_query.where(HerdBirth.bdat <= born_to)
    if has_births is not None:
        return [(str(r[0]), r[1], r[2], r[3]) for r in db.execute(birth_query).all()]
    fallback = (
        select(CowEvent.farm, CowEvent.cow_id, CowEvent.etag, CowEvent.bdat)
        .where(CowEvent.lact == 0)
        .where(CowEvent.bdat.isnot(None))
        .where(CowEvent.farm.in_(selected_farms))
    )
    if born_from is not None:
        fallback = fallback.where(CowEvent.bdat >= born_from)
    if born_to is not None:
        fallback = fallback.where(CowEvent.bdat <= born_to)
    return [(str(r[0]), r[1], r[2], r[3]) for r in db.execute(fallback).all()]


def _build_cohort_denominators(
    cohort_rows: list[tuple[str, str | None, str | None, dt.date]],
    selected_farms: list[str],
) -> dict[str, dict[str, int]]:
    seen: set[tuple[str, str, dt.date]] = set()
    denominators: dict[str, dict[str, int]] = {}
    for farm, cow_id, etag, cohort_date in cohort_rows:
        if farm not in selected_farms:
            continue
        animal = _animal_identifier(cow_id, etag)
        if animal is None:
            continue
        dedupe_key = (farm, animal, cohort_date)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        month_label = cohort_date.strftime("%b-%y")
        denominators.setdefault(month_label, _farm_zero_counts())
        denominators[month_label][farm] = denominators[month_label].get(farm, 0) + 1
    return denominators


def _build_disease_incidence(
    db: Session,
    *,
    filtered_records: list[dict[str, Any]],
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    use_age: bool,
) -> dict[str, Any]:
    """Share of each month's calvings or births that had a case.

    A case is set against the farm she calved or was born on, so an animal who
    moves between ALH and BNK afterwards stays with the group it is divided by.
    """
    x_axis_label = "Birth month" if use_age else "Calving month"
    cohort_label = "Births" if use_age else "Calvings"
    if use_age:
        cohort_rows = _fetch_youngstock_cohort_rows(
            db,
            selected_farms,
            born_from=effective_from,
            born_to=effective_to,
        )
    else:
        cohort_rows = _fetch_cow_cohort_rows(db, selected_farms)

    denominators = _build_cohort_denominators(cohort_rows, selected_farms)
    history = EventFarmHistory.load(db)
    affected: dict[str, dict[str, set[str]]] = {}
    for record in filtered_records:
        cohort_date = _cohort_date_for_record(record, use_age=use_age)
        farm = history.farm_on(
            record.get("etag"),
            cohort_date,
            record.get("file_farm"),
            row_day=_coerce_date(record.get("event_date")),
        )
        animal = _animal_identifier(record.get("cow_id"), record.get("etag"))
        if not farm or cohort_date is None or animal is None:
            continue
        month_label = cohort_date.strftime("%b-%y")
        affected.setdefault(month_label, {}).setdefault(farm, set()).add(animal)

    rows: list[dict[str, Any]] = []
    for month_start in _iter_month_starts(effective_from, effective_to):
        month_label = month_start.strftime("%b-%y")
        row: dict[str, Any] = {
            "cohort_month": month_label,
            "sort_key": _sort_key_from_date(month_start),
            "cohort": {},
            "affected": {},
        }
        for farm in selected_farms:
            denom = denominators.get(month_label, {}).get(farm, 0)
            numer = len(affected.get(month_label, {}).get(farm, set()))
            row["cohort"][farm] = denom
            row["affected"][farm] = numer
            row[farm] = round(100 * numer / denom, 1) if denom else 0.0
        rows.append(row)

    month_labels = [month_start.strftime("%b-%y") for month_start in _iter_month_starts(
        effective_from, effective_to
    )]
    summary: dict[str, Any] = {
        "cohort_label": cohort_label,
        "total": {"incidence_pct": 0.0, "cohort_size": 0, "affected": 0},
    }
    total_affected: set[str] = set()
    total_denominator = 0
    for farm in selected_farms:
        farm_affected: set[str] = set()
        farm_denominator = 0
        for month_label in month_labels:
            farm_denominator += denominators.get(month_label, {}).get(farm, 0)
            farm_affected |= affected.get(month_label, {}).get(farm, set())
        farm_pct = round(100 * len(farm_affected) / farm_denominator, 1) if farm_denominator else 0.0
        summary[farm] = {
            "incidence_pct": farm_pct,
            "cohort_size": farm_denominator,
            "affected": len(farm_affected),
        }
        total_affected |= farm_affected
        total_denominator += farm_denominator
    summary["total"] = {
        "incidence_pct": (
            round(100 * len(total_affected) / total_denominator, 1) if total_denominator else 0.0
        ),
        "cohort_size": total_denominator,
        "affected": len(total_affected),
    }

    return {
        "rows": rows,
        "x_axis_label": x_axis_label,
        "cohort_label": cohort_label,
        "summary": summary,
    }


def _coerce_date(value: Any) -> dt.date | None:
    if value is None:
        return None
    if hasattr(value, "date"):
        return value.date()
    return value


def _exclude_youngstock_death(
    remark: str | None,
    event_date: Any,
    bdat: Any,
) -> bool:
    """Whether a lact==0 death should be excluded from calf mortality and the Deaths report.

    Excludes deaths recorded with remarks OTHER / SMALL / BVD, and deaths
    before day 1 (age = event date - birth date). A death on the birth date
    stays out. Records with no birth date can't be aged, so they're kept
    unless the remark rule applies. Calf mortality then still requires a
    birth date and an age under 3 completed months.
    """
    if remark and remark.strip().upper() in DEATHS_YOUNGSTOCK_EXCLUDED_REMARKS:
        return True
    event_day = _coerce_date(event_date)
    birth_day = _coerce_date(bdat)
    if event_day is not None and birth_day is not None:
        age_days = (event_day - birth_day).days
        if age_days < DEATHS_YOUNGSTOCK_MIN_AGE_DAYS:
            return True
    return False


def _facts_for_health_stock(
    db: Session,
    farms: list[str],
    stock_groups: list[str] | None,
) -> dict[tuple[str, str], _AnimalFact]:
    """Herd-file calf type when the selection can include a rearing group.

    Calves, youngstock, and beef all use it: a dairy bull stays beef after
    the 3-month birthday, and the herd file wins over the event breed.
    Dairy cows do not use it. The type is loaded for today the same way
    the Home tiles load it.
    """
    rearing = {"calves", "youngstock", "beef"}
    if not stock_groups or not rearing.intersection(stock_groups):
        return {}
    facts, _pen_counts, _bull_counts = _calf_context(db, farms, dt.date.today())
    return facts


def health_stock_group_for_event(
    *,
    lact: Any,
    born: Any,
    on: Any,
    cbrd: Any,
    gndr: Any,
    farm: str | None,
    cow_id: str | None,
    etag: str | None,
    facts: dict[tuple[str, str], _AnimalFact],
) -> str | None:
    """Home health tile group for one event.

    Dairy is lactation 1 and above, the cow tiles. A lactation-0 dairy
    heifer is calves under 3 completed months and youngstock from the
    3-month birthday. Beef is a dairy bull or any other beef animal at
    every lactation-0 age, including after that birthday. The herd file
    wins over the event breed, the same way the tiles do. An animal with
    no age, or one the herd file and the event cannot classify, is in
    none of the four groups.
    """
    if _is_cow_lact(lact):
        return "dairy"
    if lact != 0:
        return None
    band = _rearing_age_band(_coerce_date(born), _coerce_date(on))
    if band is None:
        return None
    kind = _recorded_calf_kind(farm, cow_id, etag, cbrd, gndr, facts)
    if kind == "beef":
        return "beef"
    if kind != "dairy":
        return None
    if band == "calf":
        return "calves"
    return "youngstock"


def _event_matches_health_stock(stock_groups: list[str] | None, **event: Any) -> bool:
    if not stock_groups:
        return True
    return health_stock_group_for_event(**event) in stock_groups


def _build_deaths_pivot(
    db: Session,
    *,
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    selected_parity_groups: list[str] | None,
    selected_stock_groups: list[str] | None,
    fiscal_year: int | None,
) -> dict[str, dict[str, int]]:
    """Month/farm pivot of DIED events with the lactation-0 exclusions applied.

    For lact == 0 animals, drops deaths before day 1 and deaths with remarks
    OTHER / SMALL / BVD. A stock group, when set, keeps the same animals as
    the Home health tiles. Counts are built in Python to keep age math
    portable across SQLite and PostgreSQL.
    """
    query = (
        select(
            CowEvent.month_label,
            event_farm(db),
            CowEvent.lact,
            CowEvent.remark,
            CowEvent.event_date,
            CowEvent.bdat,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.cbrd,
            CowEvent.gndr,
            CowEvent.farm,
        )
        .where(death_report_event_clause())
        .where(CowEvent.event_date.isnot(None))
        .where(event_farm_in(db, selected_farms))
        .where(CowEvent.event_date >= effective_from)
        .where(CowEvent.event_date <= effective_to)
    )
    query = _apply_parity_groups(query, selected_parity_groups)
    query = _apply_fiscal_year(query, fiscal_year)
    lact_clause = _stock_lact_clause(selected_stock_groups)
    if lact_clause is not None:
        query = query.where(lact_clause)
    rows = db.execute(query).all()
    facts = _facts_for_health_stock(
        db, farms_sharing_file(selected_farms), selected_stock_groups
    )

    pivot: dict[str, dict[str, int]] = {}
    for (
        month_label,
        farm,
        lact,
        remark,
        event_date,
        bdat,
        cow_id,
        etag,
        cbrd,
        gndr,
        file_farm,
    ) in rows:
        if not month_label or farm not in selected_farms:
            continue
        if lact == 0 and _exclude_youngstock_death(remark, event_date, bdat):
            continue
        if not _event_matches_health_stock(
            selected_stock_groups,
            lact=lact,
            born=bdat,
            on=event_date,
            cbrd=cbrd,
            gndr=gndr,
            farm=file_farm,
            cow_id=cow_id,
            etag=etag,
            facts=facts,
        ):
            continue
        key = str(month_label)
        pivot.setdefault(key, _farm_zero_counts())
        if farm in pivot[key]:
            pivot[key][farm] += 1
    return pivot


def _build_standard_event_pivot(
    db: Session,
    *,
    event_types: tuple[str, ...],
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    selected_lact_groups: list[str] | None,
    selected_parity_groups: list[str] | None,
    fiscal_year: int | None,
    split_beef: bool = False,
    sales_classified: bool = False,
) -> dict[str, dict[str, int]]:
    counts_query = (
        select(
            CowEvent.month_label,
            event_farm(db),
            func.count(),
        )
        .where(CowEvent.event_date.isnot(None))
        .where(event_farm_in(db, selected_farms))
        .where(CowEvent.event_date >= effective_from)
        .where(CowEvent.event_date <= effective_to)
    )
    if sales_classified:
        counts_query = counts_query.where(sales_classified_event_clause())
    else:
        counts_query = counts_query.where(CowEvent.event.in_(list(event_types)))
    counts_query = _apply_lact_groups(counts_query, selected_lact_groups)
    counts_query = _apply_parity_groups(
        counts_query, selected_parity_groups, split_beef=split_beef
    )
    counts_query = _apply_fiscal_year(counts_query, fiscal_year)
    counts = db.execute(
        counts_query.group_by(CowEvent.month_label, "event_farm").order_by(
            func.min(CowEvent.sort_key)
        )
    ).all()

    pivot: dict[str, dict[str, int]] = {}
    for month_label, farm, count in counts:
        if not month_label:
            continue
        key = str(month_label)
        pivot.setdefault(key, _farm_zero_counts())
        if farm in pivot[key]:
            pivot[key][farm] = int(count)
    return pivot


def _build_disease_episode_bundle(
    db: Session,
    *,
    event_types: tuple[str, ...],
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    selected_parity_groups: list[str] | None,
    selected_stock_groups: list[str] | None,
    fiscal_year: int | None,
    y_min: int | None = None,
    y_max: int | None = None,
) -> tuple[dict[str, dict[str, int]], dict[str, Any], dict[str, Any], dict[str, dict[str, dict[str, int]]] | None]:
    raw_records = _fetch_disease_event_records(
        db,
        event_types=event_types,
        selected_farms=selected_farms,
        effective_from=effective_from,
        effective_to=effective_to,
        selected_parity_groups=selected_parity_groups,
        fiscal_year=fiscal_year,
        selected_stock_groups=selected_stock_groups,
    )
    # Same order as the tiles: collapse the 7-day episode, then place it
    # in a stock group. The age or DIM box narrows that group afterwards.
    kept_records = filter_disease_episode_records(raw_records)
    if selected_stock_groups:
        facts = _facts_for_health_stock(
            db, farms_sharing_file(selected_farms), selected_stock_groups
        )
        kept_records = [
            record
            for record in kept_records
            if _event_matches_health_stock(
                selected_stock_groups,
                lact=record.get("lact"),
                born=record.get("bdat"),
                on=record.get("event_date"),
                cbrd=record.get("cbrd"),
                gndr=record.get("gndr"),
                farm=record.get("file_farm"),
                cow_id=record.get("cow_id"),
                etag=record.get("etag"),
                facts=facts,
            )
        ]
    use_age = report_uses_age_axis(selected_parity_groups, selected_stock_groups)
    chosen = set(selected_farms)
    y_bounds = _disease_y_bounds(
        [record for record in kept_records if record.get("farm") in chosen], use_age=use_age
    )
    in_range = _apply_y_range_filter(kept_records, y_min, y_max, use_age=use_age)
    filtered_records = [record for record in in_range if record.get("farm") in chosen]
    pivot = _episode_pivot_from_records(filtered_records, selected_farms)
    scatter = _build_disease_scatter(
        filtered_records,
        use_age=use_age,
        y_bounds=y_bounds,
    )
    incidence = _build_disease_incidence(
        db,
        filtered_records=in_range,
        selected_farms=selected_farms,
        effective_from=effective_from,
        effective_to=effective_to,
        use_age=use_age,
    )
    mastitis_split = (
        _mastitis_kind_pivot(filtered_records, selected_farms)
        if event_types == ("MAST",)
        else None
    )
    return pivot, scatter, incidence, mastitis_split


def _breeding_stock_group(lact: int | None) -> str:
    """Lactation 0 is youngstock. Later lactations are cows.

    A breeding with no lactation is counted with cows so the split still adds
    up to the month total.
    """
    try:
        value = int(lact) if lact is not None else None
    except (TypeError, ValueError):
        value = None
    if value == 0:
        return "youngstock"
    return "cows"


def _breeding_series_key(semen_type: str, stock_group: str) -> str:
    if semen_type in ("beef", "dairy"):
        return f"{semen_type}_{stock_group}"
    return "unknown"


def _breeding_table_key(semen_type: str, stock_group: str) -> str:
    if semen_type == "dairy":
        return f"dairy_{stock_group}"
    if semen_type == "beef":
        return "beef"
    return "unknown"


def _breeding_semen_type_expr():
    """Same rules as classify_semen_type, evaluated in the database.

    A trimmed remark ending in .b / .s wins over a saved override. Anything
    else uses the override whose sire code is the trimmed remark, or unknown.
    """
    remark_key = func.trim(CowEvent.remark)
    remark_lower = func.lower(remark_key)
    return case(
        (remark_lower.like("%.b"), "beef"),
        (remark_lower.like("%.s"), "dairy"),
        else_=func.coalesce(BreedingSireClassification.semen_type, "unknown"),
    )


def _breeding_stock_group_expr():
    """Lactation 0 is youngstock. A missing lactation stays with the cows."""
    return case((CowEvent.lact == 0, "youngstock"), else_="cows")


def _fetch_breeding_counts(
    db: Session,
    *,
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    selected_parity_groups: list[str] | None,
    fiscal_year: int | None,
) -> list[tuple[str, str, str, str, int]]:
    """Count breedings by month, farm, semen and stock group.

    The graph used to pull every BRED row into Python. A slider drag started
    one of those loads per notch, and each one held the whole window.
    """
    semen_type = _breeding_semen_type_expr()
    stock_group = _breeding_stock_group_expr()
    remark_key = func.trim(CowEvent.remark)
    query = (
        select(
            CowEvent.month_label,
            event_farm(db),
            semen_type,
            stock_group,
            func.count(),
        )
        .select_from(CowEvent)
        .outerjoin(
            BreedingSireClassification,
            BreedingSireClassification.sire_code == remark_key,
        )
        .where(CowEvent.event == "BRED")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.month_label.isnot(None))
        .where(CowEvent.month_label != "")
        .where(event_farm_in(db, selected_farms))
        .where(CowEvent.event_date >= effective_from)
        .where(CowEvent.event_date <= effective_to)
        .group_by(CowEvent.month_label, "event_farm", semen_type, stock_group)
    )
    query = _apply_parity_groups(query, selected_parity_groups)
    query = _apply_fiscal_year(query, fiscal_year)
    rows = db.execute(query).all()
    result: list[tuple[str, str, str, str, int]] = []
    for month_label, farm, semen, stock, count in rows:
        if not month_label or farm not in selected_farms:
            continue
        result.append(
            (
                str(month_label),
                str(farm),
                str(semen or "unknown"),
                str(stock or "cows"),
                int(count or 0),
            )
        )
    return result


HOOF_DIM_BIN_SIZE = 30
HOOF_DIM_MAX_BIN_START = 570


def _normalize_lame_protocol(raw: str | None) -> str:
    value = (raw or "").strip()
    return value if value else "Unknown"


def _dim_bin_start(dim: float) -> int:
    bin_start = int(dim // HOOF_DIM_BIN_SIZE) * HOOF_DIM_BIN_SIZE
    return min(bin_start, HOOF_DIM_MAX_BIN_START)


def _dim_bin_label(bin_start: int) -> str:
    if bin_start >= HOOF_DIM_MAX_BIN_START:
        return f"{HOOF_DIM_MAX_BIN_START}+"
    return f"{bin_start} to {bin_start + HOOF_DIM_BIN_SIZE - 1}"


def normalize_lame_protocols(protocols: list[str] | None) -> list[str] | None:
    """None / empty = all protocols (no filter). Otherwise the selected list."""
    if not protocols:
        return None
    cleaned = [_normalize_lame_protocol(value) for value in protocols if value is not None]
    # Preserve order while de-duplicating.
    seen: set[str] = set()
    ordered: list[str] = []
    for value in cleaned:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered or None


def _lame_protocol_match_condition(selected_protocols: set[str]):
    named = sorted(p for p in selected_protocols if p != "Unknown")
    include_unknown = "Unknown" in selected_protocols
    conditions = []
    if named:
        conditions.append(func.trim(func.coalesce(CowEvent.protocols, "")).in_(named))
    if include_unknown:
        conditions.append(
            or_(
                CowEvent.protocols.is_(None),
                func.trim(CowEvent.protocols) == "",
            )
        )
    if not conditions:
        return literal(False)
    if len(conditions) == 1:
        return conditions[0]
    return or_(*conditions)


def _apply_lame_protocol_filter(query, selected_protocols: set[str] | None):
    if selected_protocols is None:
        return query
    return query.where(_lame_protocol_match_condition(selected_protocols))


def _list_available_lame_protocols(
    db: Session,
    *,
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    fiscal_year: int | None,
) -> list[str]:
    query = (
        select(CowEvent.protocols, func.count())
        .where(CowEvent.event == "LAME")
        .where(CowEvent.event_date.isnot(None))
        .where(event_farm_in(db, selected_farms))
        .where(CowEvent.event_date >= effective_from)
        .where(CowEvent.event_date <= effective_to)
    )
    query = _apply_fiscal_year(query, fiscal_year)
    rows = db.execute(query.group_by(CowEvent.protocols)).all()
    totals: dict[str, int] = {}
    for protocols, count in rows:
        protocol = _normalize_lame_protocol(protocols)
        totals[protocol] = totals.get(protocol, 0) + int(count)
    return [
        protocol
        for protocol, _ in sorted(
            totals.items(), key=lambda item: (-item[1], item[0].lower())
        )
    ]


def _build_lame_month_pivot(
    db: Session,
    *,
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    fiscal_year: int | None,
    selected_protocols: set[str] | None,
) -> dict[str, dict[str, int]]:
    query = (
        select(
            CowEvent.month_label,
            event_farm(db),
            func.count(),
        )
        .where(CowEvent.event == "LAME")
        .where(CowEvent.event_date.isnot(None))
        .where(event_farm_in(db, selected_farms))
        .where(CowEvent.event_date >= effective_from)
        .where(CowEvent.event_date <= effective_to)
    )
    query = _apply_fiscal_year(query, fiscal_year)
    query = _apply_lame_protocol_filter(query, selected_protocols)
    counts = db.execute(query.group_by(CowEvent.month_label, "event_farm")).all()

    pivot: dict[str, dict[str, int]] = {}
    for month_label, farm, count in counts:
        if not month_label or farm not in selected_farms:
            continue
        key = str(month_label)
        pivot.setdefault(key, _farm_zero_counts())
        pivot[key][farm] = int(count)
    return pivot


def _build_hoof_main_pivot(
    db: Session,
    *,
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    fiscal_year: int | None,
    selected_protocols: set[str] | None,
) -> dict[str, dict[str, int]]:
    """FOOTRIM (all) + LAME (optionally protocol-filtered)."""
    footrim_pivot = _build_standard_event_pivot(
        db,
        event_types=("FOOTRIM",),
        selected_farms=selected_farms,
        effective_from=effective_from,
        effective_to=effective_to,
        selected_lact_groups=None,
        selected_parity_groups=None,
        fiscal_year=fiscal_year,
    )
    lame_pivot = _build_lame_month_pivot(
        db,
        selected_farms=selected_farms,
        effective_from=effective_from,
        effective_to=effective_to,
        fiscal_year=fiscal_year,
        selected_protocols=selected_protocols,
    )
    pivot: dict[str, dict[str, int]] = {}
    for source in (footrim_pivot, lame_pivot):
        for month_label, counts in source.items():
            pivot.setdefault(month_label, _farm_zero_counts())
            for farm in selected_farms:
                pivot[month_label][farm] = pivot[month_label].get(farm, 0) + int(
                    counts.get(farm, 0)
                )
    return pivot


def _build_lame_protocol_rows(
    db: Session,
    *,
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    fiscal_year: int | None,
    selected_protocols: set[str] | None,
) -> list[dict[str, Any]]:
    query = (
        select(
            CowEvent.protocols,
            event_farm(db),
            func.count(),
        )
        .where(CowEvent.event == "LAME")
        .where(CowEvent.event_date.isnot(None))
        .where(event_farm_in(db, selected_farms))
        .where(CowEvent.event_date >= effective_from)
        .where(CowEvent.event_date <= effective_to)
    )
    query = _apply_fiscal_year(query, fiscal_year)
    query = _apply_lame_protocol_filter(query, selected_protocols)
    rows = db.execute(query.group_by(CowEvent.protocols, "event_farm")).all()

    pivot: dict[str, dict[str, int]] = {}
    for protocols, farm, count in rows:
        if farm not in selected_farms:
            continue
        protocol = _normalize_lame_protocol(protocols)
        pivot.setdefault(protocol, _farm_zero_counts())
        pivot[protocol][farm] = int(count)

    result: list[dict[str, Any]] = []
    for protocol, counts in pivot.items():
        result.append(_row_from_farm_counts(counts, {"protocol": protocol}))
    result.sort(key=lambda row: (-row["total"], row["protocol"].lower()))
    return result


def _build_lame_dim_rows(
    db: Session,
    *,
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    fiscal_year: int | None,
    selected_protocols: set[str] | None,
) -> list[dict[str, Any]]:
    query = (
        select(
            CowEvent.dim,
            event_farm(db),
        )
        .where(CowEvent.event == "LAME")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.dim.isnot(None))
        .where(event_farm_in(db, selected_farms))
        .where(CowEvent.event_date >= effective_from)
        .where(CowEvent.event_date <= effective_to)
    )
    query = _apply_fiscal_year(query, fiscal_year)
    query = _apply_lame_protocol_filter(query, selected_protocols)
    rows = db.execute(query).all()

    pivot: dict[int, dict[str, int]] = {}
    for dim, farm in rows:
        if farm not in selected_farms or dim is None:
            continue
        bin_start = _dim_bin_start(float(dim))
        pivot.setdefault(bin_start, _farm_zero_counts())
        pivot[bin_start][farm] = pivot[bin_start].get(farm, 0) + 1

    if not pivot:
        return []

    result: list[dict[str, Any]] = []
    bin_end = min(max(pivot), HOOF_DIM_MAX_BIN_START)
    for bin_start in range(min(pivot), bin_end + 1, HOOF_DIM_BIN_SIZE):
        counts = pivot.get(bin_start, _farm_zero_counts())
        result.append(
            _row_from_farm_counts(
                counts,
                {
                    "bin_start": bin_start,
                    "bin_label": _dim_bin_label(bin_start),
                },
            )
        )
    return result


def _resolve_hoof_protocol_selection(
    available_protocols: list[str],
    requested_protocols: list[str] | None,
) -> set[str] | None:
    """Return None for all protocols, otherwise the selected set."""
    if requested_protocols is None:
        return None
    available = set(available_protocols)
    selected = {p for p in requested_protocols if p in available}
    if not available:
        return set()
    if selected and selected == available:
        return None
    return selected


def _build_hooftrimming_bundle(
    db: Session,
    *,
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    fiscal_year: int | None,
    requested_protocols: list[str] | None,
) -> tuple[
    dict[str, dict[str, int]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[str],
]:
    available_protocols = _list_available_lame_protocols(
        db,
        selected_farms=selected_farms,
        effective_from=effective_from,
        effective_to=effective_to,
        fiscal_year=fiscal_year,
    )
    selected_protocols = _resolve_hoof_protocol_selection(
        available_protocols, requested_protocols
    )

    main_pivot = _build_hoof_main_pivot(
        db,
        selected_farms=selected_farms,
        effective_from=effective_from,
        effective_to=effective_to,
        fiscal_year=fiscal_year,
        selected_protocols=selected_protocols,
    )
    lame_rows = _zero_fill_rows(
        _build_lame_month_pivot(
            db,
            selected_farms=selected_farms,
            effective_from=effective_from,
            effective_to=effective_to,
            fiscal_year=fiscal_year,
            selected_protocols=selected_protocols,
        ),
        effective_from,
        effective_to,
    )
    protocol_rows = _build_lame_protocol_rows(
        db,
        selected_farms=selected_farms,
        effective_from=effective_from,
        effective_to=effective_to,
        fiscal_year=fiscal_year,
        selected_protocols=selected_protocols,
    )
    dim_rows = _build_lame_dim_rows(
        db,
        selected_farms=selected_farms,
        effective_from=effective_from,
        effective_to=effective_to,
        fiscal_year=fiscal_year,
        selected_protocols=selected_protocols,
    )
    return main_pivot, lame_rows, protocol_rows, dim_rows, available_protocols



def _build_breedings_semen_summary(
    farm_totals: dict[str, dict[str, int]],
    selected_farms: list[str],
    month_count: int,
    keys: tuple[str, ...],
) -> dict[str, Any]:
    by_farm: dict[str, dict[str, int]] = {}
    total = {name: 0 for name in keys}
    for farm in selected_farms:
        counts = farm_totals.get(farm, {name: 0 for name in keys})
        by_farm[farm] = {key: int(counts.get(key, 0)) for key in keys}
        for key in keys:
            total[key] += by_farm[farm][key]
    return {"by_farm": by_farm, "total": total, "month_count": month_count}


def _build_breedings_bundle(
    db: Session,
    *,
    selected_farms: list[str],
    effective_from: dt.date,
    effective_to: dt.date,
    selected_parity_groups: list[str] | None,
    fiscal_year: int | None,
    selected_semen_types: list[str] | None,
) -> tuple[
    dict[str, dict[str, int]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, dict[str, int]],
]:
    counts = _fetch_breeding_counts(
        db,
        selected_farms=selected_farms,
        effective_from=effective_from,
        effective_to=effective_to,
        selected_parity_groups=selected_parity_groups,
        fiscal_year=fiscal_year,
    )

    allowed_semen = set(selected_semen_types or BREEDINGS_SEMEN_ORDER)

    farm_pivot: dict[str, dict[str, int]] = {}
    semen_table_pivot: dict[str, dict[str, dict[str, int]]] = {}
    semen_chart_pivot: dict[str, dict[str, int]] = {}
    semen_farm_totals = {
        farm: {name: 0 for name in BREEDINGS_CHART_SERIES} for farm in selected_farms
    }
    # Unfiltered counts for slicer visibility (independent of selected semen types).
    available_farm_totals = {
        farm: {name: 0 for name in BREEDINGS_SEMEN_ORDER} for farm in selected_farms
    }

    for month_label, farm, semen_type, stock_group, count in counts:
        if count <= 0:
            continue
        if farm in available_farm_totals and semen_type in available_farm_totals[farm]:
            available_farm_totals[farm][semen_type] += count
        if semen_type not in allowed_semen:
            continue

        farm_pivot.setdefault(month_label, _farm_zero_counts())
        if farm in farm_pivot[month_label]:
            farm_pivot[month_label][farm] += count

        table_key = _breeding_table_key(semen_type, stock_group)
        series_key = _breeding_series_key(semen_type, stock_group)

        semen_table_pivot.setdefault(month_label, {})
        semen_table_pivot[month_label].setdefault(
            farm, {name: 0 for name in BREEDINGS_TABLE_COLUMNS}
        )
        if table_key in semen_table_pivot[month_label][farm]:
            semen_table_pivot[month_label][farm][table_key] += count
        if farm in semen_farm_totals and series_key in semen_farm_totals[farm]:
            semen_farm_totals[farm][series_key] += count

        if series_key in BREEDINGS_CHART_SERIES:
            semen_chart_pivot.setdefault(
                month_label, {name: 0 for name in BREEDINGS_CHART_SERIES}
            )
            semen_chart_pivot[month_label][series_key] += count

    table_rows: list[dict[str, Any]] = []
    for month_start in _iter_month_starts(effective_from, effective_to):
        event_month = month_start.strftime("%b-%y")
        month_counts = semen_table_pivot.get(event_month, {})
        row: dict[str, Any] = {
            "event_month": event_month,
            "sort_key": _sort_key_from_date(month_start),
        }
        for farm in selected_farms:
            row[farm] = {
                column: month_counts.get(farm, {}).get(column, 0)
                for column in BREEDINGS_TABLE_COLUMNS
            }
        table_rows.append(row)

    chart_rows: list[dict[str, Any]] = []
    for month_start in _iter_month_starts(effective_from, effective_to):
        event_month = month_start.strftime("%b-%y")
        counts = semen_chart_pivot.get(
            event_month, {name: 0 for name in BREEDINGS_CHART_SERIES}
        )
        row = {
            "event_month": event_month,
            "sort_key": _sort_key_from_date(month_start),
        }
        total = 0
        for series in BREEDINGS_CHART_SERIES:
            value = int(counts.get(series, 0))
            row[series] = value
            total += value
        row["total"] = total
        chart_rows.append(row)

    month_count = _month_count_inclusive(effective_from, effective_to)
    semen_summary = _build_breedings_semen_summary(
        semen_farm_totals, selected_farms, month_count, BREEDINGS_CHART_SERIES
    )
    available_summary = _build_breedings_semen_summary(
        available_farm_totals, selected_farms, month_count, BREEDINGS_SEMEN_ORDER
    )
    semen_summary["available"] = available_summary["total"]
    return farm_pivot, table_rows, chart_rows, semen_summary


def build_events_report(
    db: Session,
    *,
    event_types: tuple[str, ...],
    farms: list[str] | None = None,
    event_from: dt.date | None = None,
    event_to: dt.date | None = None,
    lact_groups: list[str] | None = None,
    parity_groups: list[str] | None = None,
    stock_groups: list[str] | None = None,
    fiscal_year: int | None = None,
    include_sales_reason_breakdown: bool = False,
    include_breedings_semen_breakdown: bool = False,
    include_hooftrimming_breakdown: bool = False,
    semen_types: list[str] | None = None,
    lame_protocols: list[str] | None = None,
    use_disease_episode_counting: bool = False,
    apply_death_exclusions: bool = False,
    y_min: int | None = None,
    y_max: int | None = None,
    bounds_event_types: tuple[str, ...] | None = None,
    defer_body: bool = False,
) -> dict[str, Any]:
    selected_farms = normalize_farms(farms)
    selected_lact_groups = normalize_lact_groups(lact_groups)
    selected_parity_groups = normalize_parity_groups(parity_groups)
    selected_stock_groups = normalize_health_stock_groups(stock_groups)
    selected_semen_types = normalize_semen_types(semen_types) if include_breedings_semen_breakdown else None
    requested_lame_protocols = (
        normalize_lame_protocols(lame_protocols) if include_hooftrimming_breakdown else None
    )
    latest_import = db.scalar(select(func.max(CowEvent.import_timestamp)))
    # Date slider / axis use the page's full event set (not a single disease
    # filter), so switching to DA does not shrink the range to the last DA.
    bound_types = bounds_event_types or event_types

    empty_result: dict[str, Any] = {
        "rows": [],
        "grand_total": {**_farm_zero_counts(), "total": 0},
        "range_summary": _empty_range_summary(),
        "fiscal_year_options": [],
        "latest_import": latest_import.isoformat() if latest_import else None,
    }
    if include_sales_reason_breakdown:
        empty_result["sales_table_rows"] = []
    if include_breedings_semen_breakdown:
        empty_result["breedings_semen_rows"] = []
        empty_result["breedings_semen_chart_rows"] = []
        empty_result["breedings_semen_summary"] = _build_breedings_semen_summary(
            {farm: {name: 0 for name in BREEDINGS_CHART_SERIES} for farm in selected_farms},
            selected_farms,
            0,
            BREEDINGS_CHART_SERIES,
        )
        empty_result["breedings_semen_summary"]["available"] = {
            name: 0 for name in BREEDINGS_SEMEN_ORDER
        }
    if include_hooftrimming_breakdown:
        empty_result["lame_rows"] = []
        empty_result["lame_protocol_rows"] = []
        empty_result["lame_dim_rows"] = []
        empty_result["available_protocols"] = []
    if use_disease_episode_counting:
        empty_result["disease_scatter"] = {
            "points": [],
            "y_axis_label": "DIM",
            "y_bounds": {"min": 0, "max": 0},
        }
        empty_result["disease_incidence"] = {
            "rows": [],
            "x_axis_label": "Calving month",
            "cohort_label": "Calvings",
            "summary": {
                "cohort_label": "Calvings",
                "total": {"incidence_pct": 0.0, "cohort_size": 0, "affected": 0},
            },
        }

    if not selected_farms:
        return empty_result

    fiscal_year_options = _get_fiscal_year_options(db, bound_types, selected_farms)
    empty_result["fiscal_year_options"] = fiscal_year_options

    bounds_min, bounds_max = _get_date_bounds(db, bound_types, selected_farms)
    if bounds_min is None or bounds_max is None:
        empty_result["date_bounds"] = None
        return empty_result

    if fiscal_year is not None:
        slider_min, slider_max = _fiscal_year_calendar_bounds(fiscal_year)
    else:
        slider_min, slider_max = bounds_min, bounds_max

    date_bounds = {
        "min": slider_min.isoformat(),
        "max": slider_max.isoformat(),
    }

    effective_from = event_from if event_from is not None else slider_min
    effective_to = event_to if event_to is not None else slider_max
    effective_from = _clamp_date(effective_from, slider_min, slider_max)
    effective_to = _clamp_date(effective_to, slider_min, slider_max)
    if effective_from > effective_to:
        effective_from, effective_to = effective_to, effective_from

    # The events page asks once with no dates, throws that answer away, and
    # asks again for the last 12 months. Building every year on the first
    # ask holds the only web worker long enough for Render to return 502
    # for the whole site.
    empty_result["date_bounds"] = date_bounds
    if defer_body:
        return empty_result

    disease_scatter: dict[str, Any] | None = None
    disease_incidence: dict[str, Any] | None = None
    mastitis_split: dict[str, dict[str, dict[str, int]]] | None = None
    breedings_semen_summary: dict[str, Any] | None = None
    breedings_semen_rows: list[dict[str, Any]] | None = None
    breedings_semen_chart_rows: list[dict[str, Any]] | None = None
    lame_rows: list[dict[str, Any]] | None = None
    lame_protocol_rows: list[dict[str, Any]] | None = None
    lame_dim_rows: list[dict[str, Any]] | None = None
    available_protocols: list[str] | None = None
    if use_disease_episode_counting:
        pivot, disease_scatter, disease_incidence, mastitis_split = _build_disease_episode_bundle(
            db,
            event_types=event_types,
            selected_farms=selected_farms,
            effective_from=effective_from,
            effective_to=effective_to,
            selected_parity_groups=selected_parity_groups,
            selected_stock_groups=selected_stock_groups,
            fiscal_year=fiscal_year,
            y_min=y_min,
            y_max=y_max,
        )
    elif include_breedings_semen_breakdown:
        pivot, breedings_semen_rows, breedings_semen_chart_rows, breedings_semen_summary = (
            _build_breedings_bundle(
                db,
                selected_farms=selected_farms,
                effective_from=effective_from,
                effective_to=effective_to,
                selected_parity_groups=selected_parity_groups,
                fiscal_year=fiscal_year,
                selected_semen_types=selected_semen_types,
            )
        )
    elif include_hooftrimming_breakdown:
        (
            pivot,
            lame_rows,
            lame_protocol_rows,
            lame_dim_rows,
            available_protocols,
        ) = _build_hooftrimming_bundle(
            db,
            selected_farms=selected_farms,
            effective_from=effective_from,
            effective_to=effective_to,
            fiscal_year=fiscal_year,
            requested_protocols=requested_lame_protocols,
        )
    elif apply_death_exclusions:
        pivot = _build_deaths_pivot(
            db,
            selected_farms=selected_farms,
            effective_from=effective_from,
            effective_to=effective_to,
            selected_parity_groups=selected_parity_groups,
            selected_stock_groups=selected_stock_groups,
            fiscal_year=fiscal_year,
        )
    else:
        pivot = _build_standard_event_pivot(
            db,
            event_types=event_types,
            selected_farms=selected_farms,
            effective_from=effective_from,
            effective_to=effective_to,
            selected_lact_groups=selected_lact_groups,
            selected_parity_groups=selected_parity_groups,
            fiscal_year=fiscal_year,
            split_beef=include_sales_reason_breakdown,
            sales_classified=include_sales_reason_breakdown,
        )

    rows = _zero_fill_rows(pivot, effective_from, effective_to)
    if mastitis_split is not None:
        for row in rows:
            month_counts = mastitis_split.get(row["event_month"], {})
            row["uddermint"] = {
                farm: int(month_counts.get(farm, {}).get("uddermint", 0) or 0)
                for farm in HERD_FARM_OPTIONS
            }
            row["abx"] = {
                farm: int(month_counts.get(farm, {}).get("abx", 0) or 0)
                for farm in HERD_FARM_OPTIONS
            }

    farm_totals = {
        code: sum(int(row.get(code, 0) or 0) for row in rows) for code in HERD_FARM_OPTIONS
    }
    grand_total = sum(farm_totals.values())
    month_count = _month_count_inclusive(effective_from, effective_to)

    grand_payload: dict[str, Any] = {**farm_totals, "total": grand_total}
    if mastitis_split is not None:
        grand_payload["uddermint"] = {
            farm: sum(int(row["uddermint"][farm]) for row in rows) for farm in HERD_FARM_OPTIONS
        }
        grand_payload["abx"] = {
            farm: sum(int(row["abx"][farm]) for row in rows) for farm in HERD_FARM_OPTIONS
        }
    result: dict[str, Any] = {
        "rows": rows,
        "grand_total": grand_payload,
        "date_bounds": date_bounds,
        "range_summary": _build_range_summary(farm_totals, month_count),
        "fiscal_year_options": fiscal_year_options,
        "latest_import": latest_import.isoformat() if latest_import else None,
    }
    if mastitis_split is not None:
        result["mastitis_split"] = True
    if use_disease_episode_counting:
        result["counting_mode"] = "disease_episodes"
        result["disease_episode_gaps"] = {
            event: _disease_episode_gap_days(event) for event in event_types
        }
        result["disease_scatter"] = disease_scatter or {
            "points": [],
            "y_axis_label": "DIM",
            "y_bounds": {"min": 0, "max": 0},
        }
        result["disease_incidence"] = disease_incidence or {
            "rows": [],
            "x_axis_label": "Calving month",
            "cohort_label": "Calvings",
            "summary": {
                "cohort_label": "Calvings",
                "total": {"incidence_pct": 0.0, "cohort_size": 0, "affected": 0},
            },
        }
    if include_sales_reason_breakdown:
        result["sales_table_rows"] = _build_sales_table_rows(
            db,
            selected_farms=selected_farms,
            effective_from=effective_from,
            effective_to=effective_to,
            selected_parity_groups=selected_parity_groups,
            fiscal_year=fiscal_year,
        )
        result["sales_table_reasons"] = list(SALES_TABLE_REASON_ORDER)
    if include_breedings_semen_breakdown:
        result["breedings_semen_rows"] = breedings_semen_rows or []
        result["breedings_semen_chart_rows"] = breedings_semen_chart_rows or []
        result["breedings_semen_summary"] = breedings_semen_summary or _build_breedings_semen_summary(
            {farm: {name: 0 for name in BREEDINGS_CHART_SERIES} for farm in selected_farms},
            selected_farms,
            month_count,
            BREEDINGS_CHART_SERIES,
        )
        if "available" not in result["breedings_semen_summary"]:
            result["breedings_semen_summary"]["available"] = {
                name: 0 for name in BREEDINGS_SEMEN_ORDER
            }
        result["breedings_semen_types"] = list(BREEDINGS_TABLE_COLUMNS)
    if include_hooftrimming_breakdown:
        result["lame_rows"] = lame_rows or []
        result["lame_protocol_rows"] = lame_protocol_rows or []
        result["lame_dim_rows"] = lame_dim_rows or []
        result["available_protocols"] = available_protocols or []
    return result


def build_events_page_report(
    db: Session,
    *,
    page_slug: str,
    farms: list[str] | None = None,
    event_from: dt.date | None = None,
    event_to: dt.date | None = None,
    lact_groups: list[str] | None = None,
    parity_groups: list[str] | None = None,
    stock_groups: list[str] | None = None,
    fiscal_year: int | None = None,
    disease: str | None = None,
    semen_types: list[str] | None = None,
    lame_protocols: list[str] | None = None,
    y_min: int | None = None,
    y_max: int | None = None,
    defer_body: bool = False,
) -> dict[str, Any]:
    event_types = resolve_page_event_types(page_slug, disease)
    page_event_types = EVENT_PAGE_TYPES.get(page_slug, event_types)
    # Sales slider/bounds also need DIED+TB/OFS (remark or DEST) rows kept as DIED.
    if page_slug == "sales":
        page_event_types = ("SOLD", "DIED")
    return build_events_report(
        db,
        event_types=event_types,
        farms=farms,
        event_from=event_from,
        event_to=event_to,
        lact_groups=lact_groups if page_slug == "calvings" else None,
        parity_groups=parity_groups if page_slug in PAGES_WITH_PARITY_FILTER else None,
        stock_groups=stock_groups if page_slug in PAGES_WITH_STOCK_GROUP_FILTER else None,
        fiscal_year=fiscal_year,
        include_sales_reason_breakdown=page_slug == "sales",
        include_breedings_semen_breakdown=page_slug == "breedings",
        include_hooftrimming_breakdown=page_slug == "hooftrimming",
        semen_types=semen_types if page_slug == "breedings" else None,
        lame_protocols=lame_protocols if page_slug == "hooftrimming" else None,
        use_disease_episode_counting=page_slug == "disease",
        apply_death_exclusions=page_slug == "deaths",
        y_min=y_min if page_slug == "disease" else None,
        y_max=y_max if page_slug == "disease" else None,
        bounds_event_types=page_event_types,
        defer_body=defer_body,
    )


# Render's proxy returns 502 when one request holds the only worker. A
# report that is still running then is cut off here so the worker can
# answer the next page.
_EVENTS_QUERY_TIMEOUT = "30s"


def cap_events_query(db: Session) -> None:
    """Limit one events report on PostgreSQL. SQLite tests are unchanged."""
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    db.execute(text(f"SET LOCAL statement_timeout = '{_EVENTS_QUERY_TIMEOUT}'"))


def _semen_status_band(value: float, average: float) -> str:
    """Higher recent figure is better. Matches the Dairy Semen tile."""
    if average <= 0:
        return "unknown" if value <= 0 else "green"
    ratio = value / average
    if ratio >= 1.0:
        return "green"
    if ratio >= 0.9:
        return "yellow"
    return "red"


def _lower_is_better_band(value: float, average: float) -> str:
    """Mirror of the Dairy Semen bands. A lower recent figure is better."""
    if average <= 0:
        return "green" if value <= 0 else "red"
    ratio = value / average
    if ratio <= 1.0:
        return "green"
    if ratio <= 1.1:
        return "yellow"
    return "red"


def _remember_earliest_service(
    earliest: dict[tuple, tuple],
    key: tuple,
    event_day: dt.date,
    dim: Any,
) -> None:
    current = earliest.get(key)
    if current is None or event_day < current[0] or (
        event_day == current[0] and current[1] is None and dim is not None
    ):
        earliest[key] = (event_day, dim)


def _on_service_farm(earliest: dict[tuple, tuple], service_farms: dict[tuple, str]) -> dict[tuple, tuple]:
    """Put each cow's first service on the farm she was on that day."""
    return {
        (service_farms[(key, found[0])], key[:2], key[2]): found
        for key, found in earliest.items()
    }


def _mean_rounded_dim(earliest: dict[tuple, tuple], farms: list[str]) -> dict[str, int | None]:
    buckets: dict[str, list[float]] = {code: [] for code in farms}
    for (farm, _animal, _lact), (_event_day, dim) in earliest.items():
        if farm not in buckets or dim is None:
            continue
        try:
            number = float(dim)
        except (TypeError, ValueError):
            continue
        if number != number:
            continue
        buckets[farm].append(number)
    return {
        farm: int(round(sum(dims) / len(dims))) if dims else None
        for farm, dims in buckets.items()
    }


# Sexed dairy calves are female 92% of the time. Males are left out of the
# expected-heifer figure on the Dairy Semen tile.
_SEXED_FEMALE_SHARE = Decimal("0.92")
_DAIRY_SEMEN_SNAPSHOT = "expected-heifers-90d"


def _expected_heifers(
    cow_services: int,
    heifer_services: int,
    cow_rate: float | None,
    heifer_rate: float | None,
) -> int | None:
    """Cow and heifer dairy services times their conception rates, then 92% female."""
    if cow_services and cow_rate is None:
        return None
    if heifer_services and heifer_rate is None:
        return None
    conceived = (
        Decimal(cow_services) * Decimal(str(cow_rate or 0))
        + Decimal(heifer_services) * Decimal(str(heifer_rate or 0))
    )
    value = conceived * _SEXED_FEMALE_SHARE
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def build_dairy_semen_30d(db: Session) -> dict[str, Any]:
    """Home widget: dairy BRED events in the last 30 days, and expected heifers.

    Expected heifers uses cow dairy services times the last 3 months'
    dairy-semen conception rate on cows, plus lactation-0 dairy services
    times the last 3 months' heifer conception rate, then times 0.92.
    The figures underneath are the same counts for the 90 days before
    the last 30. Home divides those totals by 3 to show the average
    per 30 days.
    """
    from services.conception_report import (
        conception_fraction,
        last_months_conception_counts,
    )

    today = dt.date.today()
    start_30 = today - dt.timedelta(days=30)
    start_120 = today - dt.timedelta(days=120)
    overrides = load_sire_overrides(db)
    rows = db.execute(
        select(CowEvent.remark, CowEvent.event_date, CowEvent.lact)
        .where(CowEvent.event == "BRED")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= start_120)
        .where(CowEvent.event_date <= today)
    ).all()

    count_30 = 0
    count_90 = 0
    count_120 = 0
    cow_services = 0
    heifer_services = 0
    cow_services_90 = 0
    heifer_services_90 = 0
    for remark, event_date, lact in rows:
        if classify_semen_type(remark, overrides) != "dairy":
            continue
        if hasattr(event_date, "date"):
            event_date = event_date.date()
        count_120 += 1
        if event_date >= start_30:
            count_30 += 1
            if lact == 0:
                heifer_services += 1
            elif lact is not None and lact > 0:
                cow_services += 1
        else:
            count_90 += 1
            if lact == 0:
                heifer_services_90 += 1
            elif lact is not None and lact > 0:
                cow_services_90 += 1

    cow_counts = last_months_conception_counts(
        db, month_count=3, parities=["cows"], semen=["dairy"]
    )
    heifer_counts = last_months_conception_counts(
        db, month_count=3, parities=["youngstock"]
    )
    cow_rate = conception_fraction(cow_counts)
    heifer_rate = conception_fraction(heifer_counts)
    expected_heifers = _expected_heifers(
        cow_services, heifer_services, cow_rate, heifer_rate
    )
    expected_heifers_90 = _expected_heifers(
        cow_services_90, heifer_services_90, cow_rate, heifer_rate
    )

    avg_30d_120 = count_120 / 4.0
    status = _semen_status_band(count_30, avg_30d_120)
    return {
        "count": count_30,
        "count_90": count_90,
        "cow_services": cow_services,
        "heifer_services": heifer_services,
        "cow_services_90": cow_services_90,
        "heifer_services_90": heifer_services_90,
        "expected_heifers": expected_heifers,
        "expected_heifers_90": expected_heifers_90,
        "cow_conception_rate": None if cow_rate is None else round(cow_rate, 4),
        "heifer_conception_rate": None if heifer_rate is None else round(heifer_rate, 4),
        "avg_30d_120": round(avg_30d_120, 1),
        "status": status,
        "avg_status": status,
        "href": "/events/breedings?semen=dairy",
        "snapshot": _DAIRY_SEMEN_SNAPSHOT,
    }


_HOME_HERD_DISEASE_KEYS = {
    "MAST": "mastitis",
    "LAME": "lameness",
    "METR": "metritis",
    "PNEU": "pneumonia",
    "DA": "da",
    "MF": "milk_fever",
    "RP": "retained_placenta",
    "DISCHAR": "discharge",
    "GUTUP": "gut_upset",
    "FRHRUM": "fresh_rumination",
    "ILLMISC": "misc_illness",
}

_HOME_FARM_HEALTH_METRICS = (
    "mortality",
    "mastitis",
    "lameness",
    "retained_placenta",
    "metritis",
    "heifer_metritis",
    "discharge",
    "gut_upset",
    "fresh_rumination",
    "misc_illness",
    "pneumonia",
    "da",
    "milk_fever",
    "certs",
)
# Dairy calves are lactation-0 dairy heifers under 3 completed months.
# Counts stay on their own keys so they do not collide with the cow
# mortality and cert tiles. Dairy calves stay one herd total. Beef is a
# dairy bull or a beef animal at any lactation-0 age, one set per farm.
_CALF_HEALTH_METRICS = (
    "calf_mortality",
    "calf_certs",
    "calf_scours",
    "calf_pneumonia",
)
_CALF_PUBLIC_METRICS = (
    ("calf_mortality", "mortality"),
    ("calf_certs", "certs"),
    ("calf_scours", "scours"),
    ("calf_pneumonia", "pneumonia"),
)
# Animals recorded as BNK are counted in the ALH calf set. There is no BNK group.
_CALF_FARM_ALIAS = {"BNK": "ALH"}
BEEF_CALF_FARMS: tuple[str, ...] = ("ALH", "COF", "SFR", "PRK")
_BEEF_CALF_HEALTH_METRICS = (
    "beef_calf_mortality",
    "beef_calf_certs",
    "beef_calf_scours",
    "beef_calf_pneumonia",
)
_BEEF_CALF_PUBLIC_METRICS = (
    ("beef_calf_mortality", "mortality"),
    ("beef_calf_certs", "certs"),
    ("beef_calf_scours", "scours"),
    ("beef_calf_pneumonia", "pneumonia"),
)
_DAIRY_CALF_ISSUE_FARM = "Dairy calves"
_BEEF_CALF_COUNT_KEY = {
    "calf_mortality": "beef_calf_mortality",
    "calf_certs": "beef_calf_certs",
    "calf_scours": "beef_calf_scours",
    "calf_pneumonia": "beef_calf_pneumonia",
}
# Youngstock bands stay in the counts so a red tile can name them. The Home
# tiles add the three bands into one figure per measure.
_YS_MORTALITY_BANDS = ("ys_3_6", "ys_6_12", "ys_12_plus")
_YS_CERT_BANDS = ("ys_cert_3_6", "ys_cert_6_12", "ys_cert_12_plus")
_YS_SCOURS_BANDS = ("ys_scours_3_6", "ys_scours_6_12", "ys_scours_12_plus")
_YS_PNEU_BANDS = ("ys_pneu_3_6", "ys_pneu_6_12", "ys_pneu_12_plus")
_YS_DA_BANDS = ("ys_da_3_6", "ys_da_6_12", "ys_da_12_plus")
_HOME_YOUNGSTOCK_METRICS = (
    _YS_MORTALITY_BANDS
    + _YS_CERT_BANDS
    + _YS_SCOURS_BANDS
    + _YS_PNEU_BANDS
    + _YS_DA_BANDS
)
_AGE_PROBLEM_PHRASES = (
    "3 to 6 months",
    "6 to 12 months",
    "12 months and over",
)
# Tile links select the stock group and leave the age or DIM box empty.
# The group is already the tile's split, so a second age box would not
# match the completed-month boundary the tiles use.
HEALTH_DISEASE_QUERY = {
    "cows": "stock=dairy",
    "youngstock": "stock=youngstock",
    "calves": "stock=calves",
    "beef": "stock=beef",
}


def health_disease_href(
    disease: str,
    *,
    farms: tuple[str, ...] | list[str] | None = None,
    stock: str,
) -> str:
    """Disease page link for a Health tile or issue.

    ``stock`` is ``cows``, ``youngstock``, ``calves``, or ``beef``. Cows
    select Dairy. Youngstock, calves, and beef select those stock groups.
    The age or DIM box is left empty so the page shows the same animals
    as the tile.
    """
    parts = [f"farm={farm}" for farm in (farms or ())]
    parts.append(f"disease={disease}")
    parts.append(HEALTH_DISEASE_QUERY[stock])
    return "/events/disease?" + "&".join(parts)


# public name, band keys, issue label, href, issue metric
_YOUNGSTOCK_MEASURES = (
    ("mortality", _YS_MORTALITY_BANDS, "Mortality", "/events/deaths?stock=youngstock", "ys_mortality"),
    ("certs", _YS_CERT_BANDS, "Certs", "/events/sales?reason=OFS", "ys_certs"),
    (
        "scours",
        _YS_SCOURS_BANDS,
        "Scours",
        health_disease_href("SCOURS", stock="youngstock"),
        "ys_scours",
    ),
    (
        "pneumonia",
        _YS_PNEU_BANDS,
        "Pneumonia",
        health_disease_href("PNEU", stock="youngstock"),
        "ys_pneumonia",
    ),
    (
        "da",
        _YS_DA_BANDS,
        "Displaced abomasum",
        health_disease_href("DA", stock="youngstock"),
        "ys_da",
    ),
)
# Calf disease issues follow the calf tiles. Mortality and certs stay tiles only.
# public name, issue label, href, issue metric (also the count key)
_CALF_DISEASE_ISSUES = (
    ("scours", "Scours", health_disease_href("SCOURS", stock="calves"), "calf_scours"),
    ("pneumonia", "Pneumonia", health_disease_href("PNEU", stock="calves"), "calf_pneumonia"),
)
# Beef calf issues are one per farm. public name, label, metric, disease code.
_BEEF_CALF_DISEASE_ISSUES = (
    ("scours", "Scours", "beef_calf_scours", "SCOURS"),
    ("pneumonia", "Pneumonia", "beef_calf_pneumonia", "PNEU"),
)
# Issue metrics the Issues page files under Health. Mastitis stays one issue
# per farm. Cow pneumonia is one issue per farm. The note names the split.
HEALTH_ISSUE_METRICS = frozenset(
    {"mastitis", "pneumonia", "unweighed_pen", "pen_57_unweighed", "duplicate_ear_tag", *(item[3] for item in _CALF_DISEASE_ISSUES)}
    | {item[2] for item in _BEEF_CALF_DISEASE_ISSUES}
    | {item[4] for item in _YOUNGSTOCK_MEASURES}
)
_YS_CERT_FOR_BAND = {
    "ys_3_6": "ys_cert_3_6",
    "ys_6_12": "ys_cert_6_12",
    "ys_12_plus": "ys_cert_12_plus",
}
# DA is youngstock only here. Calves have no displaced-abomasum tile, and
# milk fever is cows only, so MF is not in this list. SCOUR is the COF
# spelling of SCOURS and is counted on these same tiles.
_REARING_DISEASE_CODES = ("SCOURS", "PNEU", "DA")
_REARING_DISEASE_METRIC = {
    ("calf", "SCOURS"): "calf_scours",
    ("calf", "PNEU"): "calf_pneumonia",
    ("ys_3_6", "SCOURS"): "ys_scours_3_6",
    ("ys_6_12", "SCOURS"): "ys_scours_6_12",
    ("ys_12_plus", "SCOURS"): "ys_scours_12_plus",
    ("ys_3_6", "PNEU"): "ys_pneu_3_6",
    ("ys_6_12", "PNEU"): "ys_pneu_6_12",
    ("ys_12_plus", "PNEU"): "ys_pneu_12_plus",
    ("ys_3_6", "DA"): "ys_da_3_6",
    ("ys_6_12", "DA"): "ys_da_6_12",
    ("ys_12_plus", "DA"): "ys_da_12_plus",
}
_HOME_HEALTH_METRICS = (
    _HOME_FARM_HEALTH_METRICS
    + _CALF_HEALTH_METRICS
    + _BEEF_CALF_HEALTH_METRICS
    + _HOME_YOUNGSTOCK_METRICS
)


def calf_tile_farm(farm: str | None) -> str:
    """Farm a calf tile uses. A calf recorded as BNK is counted with ALH."""
    code = str(farm or "")
    return _CALF_FARM_ALIAS.get(code, code)


def beef_calf_href(farm: str, page: str) -> str:
    """Link for one beef-calf farm set. ALH also includes animals recorded as BNK."""
    codes = ("ALH", "BNK") if farm == "ALH" else (farm,)
    farm_query = "&".join(f"farm={code}" for code in codes)
    if page == "deaths":
        return f"/events/deaths?{farm_query}&stock=beef"
    if page == "certs":
        return f"/events/sales?{farm_query}&reason=OFS"
    disease = "SCOURS" if page == "scours" else "PNEU"
    return health_disease_href(disease, farms=codes, stock="beef")


_SPLIT_YOUNGSTOCK_KEYS = (
    "ys_0_2",
    "ys_2_6",
    "ys_3_6",
    "ys_6_12",
    "ys_12_plus",
    "ys_certs",
    "ys_cert_0_2",
    "ys_cert_2_6",
    "ys_cert_3_6",
    "ys_scours_3_6",
    "ys_pneu_3_6",
)


def _is_cow_lact(lact: int | None) -> bool:
    return lact is not None and lact >= 1


def _clean_code(value: str | None) -> str:
    return (value or "").strip().upper()


def _is_tb_death(remark: str | None) -> bool:
    return _clean_code(remark) in SALES_TB_REMARKS


def _is_cert_or_ofs_death(remark: str | None, dest: str | None) -> bool:
    """Certificate remarks, OFS remarks, and fallen-stock collector destinations."""
    remark_text = _clean_code(remark)
    dest_text = _clean_code(dest)
    if remark_text.startswith("CERT") or remark_text == "OFS":
        return True
    return any(dest_text.startswith(prefix) for prefix in OFS_DEST_PREFIXES)


def _completed_age_months(born: dt.date, died: dt.date) -> int | None:
    """Whole months from birth to death. Matches the Fallen Stock invoice ages."""
    months = (died.year - born.year) * 12 + (died.month - born.month)
    if died.day < born.day:
        months -= 1
    if months < 0:
        return None
    return months


def _rearing_age_band(born: dt.date | None, on: dt.date | None) -> str | None:
    """Calves are 0 to 3 months. Youngstock starts on the 3-month birthday.

    Completed months follow the Fallen Stock ages. Under 3 months is calves.
    The 3-month birthday starts 3 to 6 months, the 6-month birthday starts
    6 to 12 months, and the 12-month birthday is 12 months and over.
    """
    if born is None or on is None:
        return None
    months = _completed_age_months(born, on)
    if months is None:
        return None
    if months < 3:
        return "calf"
    if months < 6:
        return "ys_3_6"
    if months < 12:
        return "ys_6_12"
    return "ys_12_plus"


def _rearing_death_metric(band: str | None, *, cert: bool) -> str | None:
    if band == "calf":
        return "calf_certs" if cert else "calf_mortality"
    if band is None:
        return None
    if cert:
        return _YS_CERT_FOR_BAND.get(band)
    if band in _YS_MORTALITY_BANDS:
        return band
    return None


def _sum_health(counts: dict[str, dict[str, int]], farms: list[str], metrics: tuple[str, ...]) -> int:
    return sum(counts[farm][metric] for farm in farms for metric in metrics)


def _problem_age_comment(phrases: list[str]) -> str:
    """Name each red age band, in age order."""
    if not phrases:
        return ""
    if len(phrases) == 1:
        named = phrases[0]
    elif len(phrases) == 2:
        named = f"{phrases[0]} and {phrases[1]}"
    else:
        named = f"{', '.join(phrases[:-1])}, and {phrases[-1]}"
    return f"The problem was in {named}."


_FERTILITY_EVENTS = ("FRESH", "BRED", "PREG", "OPEN", "ABORT", "SOLD", "DIED")
_FERTILITY_EVENT_SORT = {"OPEN": 0, "ABORT": 1, "SOLD": 2, "DIED": 3, "FRESH": 4, "BRED": 5, "PREG": 6}
_PREGNANT_RC = (5, 6)


_MONTH_DAYS = 365.25 / 12.0
_GESTATION_DAYS = 280
_PD_EVENTS = ("PREG", "OPEN")


def _pd_lag_days(farm: str | None) -> int:
    """Earliest days after service a PD is done. ALH is 32; others 33."""
    return 32 if farm == "ALH" else 33


def _pd_session_min(farm: str | None) -> int:
    """Minimum PREG+OPEN on one day to count as a main PD session."""
    return 5 if farm == "PRK" else 10


def _format_tile_day(day: dt.date | None) -> str:
    if day is None:
        return "—"
    return day.strftime("%d %b %Y")


def _last_main_pd_day(
    db: Session,
    *,
    farms: list[str],
    lact_eq: int | None = None,
    lact_min: int | None = None,
    min_checks: int,
) -> dt.date | None:
    """Latest day with more than ``min_checks`` pregnancy diagnoses."""
    query = (
        select(CowEvent.event_date, func.count())
        .where(CowEvent.event.in_(_PD_EVENTS))
        .where(CowEvent.event_date.isnot(None))
        .where(event_farm_in(db, farms))
        .group_by(CowEvent.event_date)
    )
    if lact_eq is not None:
        query = query.where(CowEvent.lact == lact_eq)
    if lact_min is not None:
        query = query.where(CowEvent.lact >= lact_min)
    best: dt.date | None = None
    for event_date, count in db.execute(query).all():
        day = _coerce_date(event_date)
        if not isinstance(day, dt.date) or count <= min_checks:
            continue
        if best is None or day > best:
            best = day
    return best


def _conception_windows(
    today: dt.date,
    last_pd: dt.date | None,
    pd_lag: int,
) -> tuple[dt.date, dt.date, dt.date, dt.date | None]:
    """Recent 30-day and prior 90-day service windows from the last main PD.

    Returns (recent_start, cut_off, prior_start, last_pd).
    Recent services are ``recent_start``..``cut_off`` inclusive.
    Prior services are ``prior_start``..``recent_start - 1`` inclusive.
    """
    cut_off = (last_pd - dt.timedelta(days=pd_lag)) if last_pd is not None else (today - dt.timedelta(days=pd_lag))
    if cut_off > today - dt.timedelta(days=pd_lag):
        cut_off = today - dt.timedelta(days=pd_lag)
    recent_start = cut_off - dt.timedelta(days=30)
    prior_start = recent_start - dt.timedelta(days=90)
    return recent_start, cut_off, prior_start, last_pd


def _apply_compared_value(
    row: dict[str, Any],
    metric: str,
    recent: float | None,
    baseline: float | None,
    *,
    higher_is_better: bool,
    decimals: int = 0,
) -> None:
    # Shown figures drive the colour band so the tile matches the screen.
    if recent is None:
        shown_recent = None
    elif decimals <= 0:
        shown_recent = int(round(recent))
    else:
        shown_recent = round(recent, decimals)
    if baseline is None:
        shown_baseline = None
    elif decimals <= 0:
        shown_baseline = int(round(baseline))
    else:
        shown_baseline = round(baseline, decimals)
    row[metric] = shown_recent
    row[f"{metric}_avg_120"] = shown_baseline
    if shown_recent is None or shown_baseline is None:
        row[f"{metric}_status"] = "unknown"
    elif higher_is_better:
        row[f"{metric}_status"] = _semen_status_band(float(shown_recent), float(shown_baseline))
    else:
        row[f"{metric}_status"] = _lower_is_better_band(float(shown_recent), float(shown_baseline))


def _with_fdat_fresh(
    events: list[tuple[dt.date, str]],
    fdat: dt.date | None,
) -> list[tuple[dt.date, str]]:
    """Use the cow's fresh date when this farm has no FRESH event.

    Happens when she calved on another herd (e.g. ALH) and moved with her
    fdat filled in, but without a FRESH line in the new farm's event file.
    """
    if fdat is None or any(name == "FRESH" for _day, name in events):
        return events
    return [(fdat, "FRESH"), *events]


def _walk_lactation(
    events: list[tuple[dt.date, str]],
    *,
    require_fresh: bool = True,
) -> tuple[dt.date | None, dt.date | None, list[dt.date], list[tuple[dt.date, dt.date, dt.date | None]]]:
    """Fresh date, exit date, service dates, and conceptions.

    A conception is (service date, pregnancy-check date, ended date).
    Ended is an OPEN or ABORT after that service. The service still counts
    as a conception. Heifers have no calving yet, so pass require_fresh=False.
    """
    ordered = sorted(events, key=lambda item: (item[0], _FERTILITY_EVENT_SORT.get(item[1], 9)))
    fresh: dt.date | None = None
    exit_day: dt.date | None = None
    services: list[dt.date] = []
    conceptions: list[tuple[dt.date, dt.date, dt.date | None]] = []
    pending: dt.date | None = None
    for day, name in ordered:
        if name == "FRESH":
            if fresh is None:
                fresh = day
            continue
        if name in ("SOLD", "DIED"):
            if exit_day is None:
                exit_day = day
            continue
        if name == "BRED":
            if require_fresh and (fresh is None or day < fresh):
                continue
            if not require_fresh and fresh is not None and day < fresh:
                continue
            services.append(day)
            pending = day
            continue
        if name == "PREG" and pending is not None and pending <= day:
            conceptions.append((pending, day, None))
            pending = None
            continue
        if name in ("OPEN", "ABORT"):
            pending = None
            if conceptions and conceptions[-1][2] is None and day >= conceptions[-1][0]:
                service, confirmed, _ended = conceptions[-1]
                conceptions[-1] = (service, confirmed, day)
    return fresh, exit_day, services, conceptions


def _in_calf_on(
    conceptions: list[tuple[dt.date, dt.date, dt.date | None]],
    day: dt.date,
) -> bool:
    return any(service <= day and (ended is None or ended > day) for service, _confirmed, ended in conceptions)


def _rate(success: int, total: int) -> float | None:
    if total <= 0:
        return None
    return 100.0 * success / total


def _mean(values: list[int]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _add_inventory_conception(
    conceptions: list[tuple[dt.date, dt.date, dt.date | None]],
    services: list[dt.date],
    *,
    today: dt.date,
    dcc: float | None,
) -> None:
    """Use the current days-carried-calf when this lactation has no active pregnancy event."""
    if dcc is None or _in_calf_on(conceptions, today):
        return
    try:
        carried = int(round(float(dcc)))
    except (TypeError, ValueError):
        return
    if carried <= 0:
        return
    estimated = today - dt.timedelta(days=carried)
    near = [day for day in services if abs((day - estimated).days) <= 14 and day <= estimated + dt.timedelta(days=3)]
    service = max(near) if near else estimated
    conceptions.append((service, service, None))


def _fertility_event_floor(prior_start: dt.date) -> dt.date:
    """First day that can still change a fertility tile.

    A cow whose day 200 falls on ``prior_start`` freshened 200 days earlier.
    Ten extra days keep that fresh inside the scope check.
    """
    return prior_start - dt.timedelta(days=210)


def _fertility_events(
    db: Session,
    columns: tuple,
    *,
    farms: list[str],
    floor: dt.date,
    cows: bool,
):
    """Fertility rows for lactations that can still change a tile.

    The home snapshot used to load every breeding, pregnancy check, fresh,
    and exit. Sold animals whose last such event is before ``floor`` cannot
    move conception, days open, or the 100- and 200-day in-calf rates, so
    they stay in the database and out of this list. An animal still on the
    herd file is included, because that file can supply her fresh date.
    """
    if cows:
        event_lact = CowEvent.lact >= 1
        inventory_lact = HerdInventory.lact >= 1
    else:
        event_lact = CowEvent.lact == 0
        inventory_lact = HerdInventory.lact == 0
    shared = (
        CowEvent.event.in_(_FERTILITY_EVENTS),
        CowEvent.event_date.isnot(None),
        CowEvent.farm.in_(farms),
        event_lact,
    )
    # Any cow with a fertility event since the floor, plus anyone still on
    # the herd file. Their older events stay, because the fresh that opened
    # the lactation can be earlier than the floor. Sold cows with nothing
    # since the floor are not in either list.
    active = (
        select(CowEvent.farm, CowEvent.cow_id)
        .where(*shared, CowEvent.event_date >= floor, CowEvent.cow_id.isnot(None))
        .distinct()
    )
    on_file = (
        select(HerdInventory.farm, HerdInventory.cow_id)
        .where(
            HerdInventory.farm.in_(farms),
            inventory_lact,
            HerdInventory.cow_id.isnot(None),
        )
        .distinct()
    )
    no_number = (
        select(CowEvent.farm, CowEvent.etag)
        .where(
            *shared,
            CowEvent.event_date >= floor,
            CowEvent.cow_id.is_(None),
            CowEvent.etag.isnot(None),
        )
        .distinct()
    )
    return db.execute(
        select(*columns).where(
            *shared,
            or_(
                tuple_(CowEvent.farm, CowEvent.cow_id).in_(active),
                tuple_(CowEvent.farm, CowEvent.cow_id).in_(on_file),
                and_(
                    CowEvent.cow_id.is_(None),
                    tuple_(CowEvent.farm, CowEvent.etag).in_(no_number),
                ),
            ),
        )
    ).all()


def _build_fertility_outcomes(db: Session, farms: list[str], today: dt.date) -> dict[str, dict[str, Any]]:
    """Conception rate, days open, 100-day in calf, and 200-day not in calf.

    Conception rate, 100-day in calf, and 200-day not in calf end 32/33 days
    before each farm's last main PD session so pregnancy checks have time to
    land. The top figure is the last 30 eligible days; the bottom is the 90
    days before that. Days open uses the last 30 against the last 120.

    A lactation is followed by the farm on the herd file. Each figure then
    goes to the farm she was on that day: the service for conception rate,
    the pregnancy check for days open, and day 100 or day 200 itself.
    """
    history = EventFarmHistory.load(db)
    file_farms = farms_sharing_file(farms)
    start_30 = today - dt.timedelta(days=30)
    start_120 = today - dt.timedelta(days=120)
    conception_windows = {
        farm: _conception_windows(
            today,
            _last_main_pd_day(
                db,
                farms=[farm],
                lact_min=1,
                min_checks=_pd_session_min(farm),
            ),
            _pd_lag_days(farm),
        )
        for farm in farms
    }
    result = {
        farm: {
            "conception_success_30": 0,
            "conception_total_30": 0,
            "conception_success_prior": 0,
            "conception_total_prior": 0,
            "days_open_30": [],
            "days_open_120": [],
            "in_calf_100_success_30": 0,
            "in_calf_100_total_30": 0,
            "in_calf_100_success_prior": 0,
            "in_calf_100_total_prior": 0,
            "empty_200_30": 0,
            "empty_200_total_30": 0,
            "empty_200_prior": 0,
            "empty_200_total_prior": 0,
        }
        for farm in farms
    }
    grouped: dict[tuple[str, str, int], list[tuple[dt.date, str]]] = {}
    fresh_dates: dict[tuple[str, str, int], dt.date] = {}
    tags: dict[tuple[str, str, int], str] = {}
    event_rows = _fertility_events(
        db,
        (
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.lact,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.fdat,
        ),
        farms=file_farms,
        floor=_fertility_event_floor(min(window[2] for window in conception_windows.values())),
        cows=True,
    )
    for farm, cow_id, etag, lact, event, event_date, fdat in event_rows:
        animal = _animal_identifier(cow_id, etag)
        day = _coerce_date(event_date)
        if farm not in file_farms or animal is None or lact is None or not isinstance(day, dt.date):
            continue
        key = (farm, animal, int(lact))
        grouped.setdefault(key, []).append((day, event))
        if etag:
            tags.setdefault(key, etag)
        birth_fresh = _coerce_date(fdat)
        if isinstance(birth_fresh, dt.date):
            fresh_dates.setdefault(key, birth_fresh)

    pregnant_rows = db.execute(
        select(
            HerdInventory.farm,
            HerdInventory.cow_id,
            HerdInventory.etag,
            HerdInventory.lact,
            HerdInventory.dcc,
            HerdInventory.fdat,
        )
        .where(HerdInventory.rc.in_(_PREGNANT_RC))
        .where(HerdInventory.lact >= 1)
        .where(HerdInventory.farm.in_(file_farms))
    ).all()
    pregnant: dict[tuple[str, str, int], float | None] = {}
    for farm, cow_id, etag, lact, dcc, fdat in pregnant_rows:
        animal = _animal_identifier(cow_id, etag)
        if farm not in file_farms or animal is None or lact is None:
            continue
        key = (farm, animal, int(lact))
        pregnant[key] = dcc
        if etag:
            tags.setdefault(key, etag)
        birth_fresh = _coerce_date(fdat)
        if isinstance(birth_fresh, dt.date):
            fresh_dates.setdefault(key, birth_fresh)

    keys = set(grouped) | set(pregnant)
    for key in keys:
        file_farm = key[0]
        etag = tags.get(key)
        # Prefer a real FRESH event; otherwise use fdat (common after a
        # move when the calving was recorded on another farm).
        # require_fresh=False still matches DairyComp when both are missing.
        fresh, exit_day, services, conceptions = _walk_lactation(
            _with_fdat_fresh(grouped.get(key, []), fresh_dates.get(key)),
            require_fresh=False,
        )
        _add_inventory_conception(
            conceptions,
            services,
            today=today,
            dcc=pregnant.get(key),
        )
        seen_services: set[dt.date] = set()
        conceived = {service for service, _confirmed, _ended in conceptions}
        for service in services:
            farm = history.farm_on(etag, service, file_farm)
            if farm not in result:
                continue
            bucket = result[farm]
            recent_start, cut_off, prior_start, _last_pd = conception_windows[farm]
            if service in seen_services or service > cut_off or service < prior_start:
                continue
            seen_services.add(service)
            success = service in conceived
            if service >= recent_start:
                bucket["conception_total_30"] += 1
                if success:
                    bucket["conception_success_30"] += 1
            else:
                bucket["conception_total_prior"] += 1
                if success:
                    bucket["conception_success_prior"] += 1
        if fresh is None:
            continue
        for start, window in ((start_120, "days_open_120"), (start_30, "days_open_30")):
            latest: dt.date | None = None
            value: int | None = None
            for service, confirmed, _ended in conceptions:
                days_open = (service - fresh).days
                if confirmed < start or confirmed > today or days_open < 0:
                    continue
                if latest is None or confirmed > latest:
                    latest = confirmed
                    value = days_open
            farm = history.farm_on(etag, latest, file_farm, row_day=fresh)
            if value is not None and farm in result:
                result[farm][window].append(value)

        # Both use the same PD lag window as conception rate.
        for days, wants_in_calf, total_key, hit_key in (
            (100, True, "in_calf_100_total", "in_calf_100_success"),
            (200, False, "empty_200_total", "empty_200"),
        ):
            reached = fresh + dt.timedelta(days=days)
            farm = history.farm_on(etag, reached, file_farm, row_day=fresh)
            if farm not in result:
                continue
            recent_start, cut_off, prior_start, _last_pd = conception_windows[farm]
            if not prior_start <= reached <= cut_off or (exit_day is not None and exit_day < reached):
                continue
            window = "30" if reached >= recent_start else "prior"
            result[farm][f"{total_key}_{window}"] += 1
            if _in_calf_on(conceptions, reached) == wants_in_calf:
                result[farm][f"{hit_key}_{window}"] += 1

    output: dict[str, dict[str, Any]] = {}
    for farm, bucket in result.items():
        row: dict[str, Any] = {}
        recent_start, cut_off, prior_start, last_pd = conception_windows[farm]
        prior_end = recent_start - dt.timedelta(days=1)
        pd_lag = _pd_lag_days(farm)
        pd_note = (
            f"(ended {pd_lag} days before last main PD"
            + (f" on {_format_tile_day(last_pd)}" if last_pd else "")
            + ")"
        )
        _apply_compared_value(
            row,
            "conception_rate",
            _rate(bucket["conception_success_30"], bucket["conception_total_30"]),
            _rate(bucket["conception_success_prior"], bucket["conception_total_prior"]),
            higher_is_better=True,
        )
        row["conception_rate_title"] = (
            f"Services {_format_tile_day(recent_start)} to {_format_tile_day(cut_off)} {pd_note}"
        )
        row["conception_rate_avg_120_title"] = (
            f"Services {_format_tile_day(prior_start)} to {_format_tile_day(prior_end)} "
            f"(90 days before the top window)"
        )
        _apply_compared_value(
            row,
            "days_open",
            _mean(bucket["days_open_30"]),
            _mean(bucket["days_open_120"]),
            higher_is_better=False,
        )
        row["days_open_title"] = "Average days from calving to the conceiving service for pregnancies confirmed in the last 30 days"
        row["days_open_avg_120_title"] = "Same average for pregnancies confirmed over the last 120 days"
        _apply_compared_value(
            row,
            "in_calf_100",
            _rate(bucket["in_calf_100_success_30"], bucket["in_calf_100_total_30"]),
            _rate(bucket["in_calf_100_success_prior"], bucket["in_calf_100_total_prior"]),
            higher_is_better=True,
        )
        row["in_calf_100_title"] = (
            f"Cows whose day 100 fell {_format_tile_day(recent_start)} to {_format_tile_day(cut_off)} "
            f"and who were in calf that day {pd_note}"
        )
        row["in_calf_100_avg_120_title"] = (
            f"Same rate for day 100 from {_format_tile_day(prior_start)} to {_format_tile_day(prior_end)} "
            f"(90 days before the top window)"
        )
        _apply_compared_value(
            row,
            "not_in_calf_200",
            _rate(bucket["empty_200_30"], bucket["empty_200_total_30"]),
            _rate(bucket["empty_200_prior"], bucket["empty_200_total_prior"]),
            higher_is_better=False,
        )
        row["not_in_calf_200_title"] = (
            f"Cows whose day 200 fell {_format_tile_day(recent_start)} to {_format_tile_day(cut_off)} "
            f"and who were not in calf that day {pd_note}"
        )
        row["not_in_calf_200_avg_120_title"] = (
            f"Same rate for day 200 from {_format_tile_day(prior_start)} to {_format_tile_day(prior_end)} "
            f"(90 days before the top window)"
        )
        output[farm] = row
    return output


_EMBRYO_TECHNICIAN = "12"
_EMBRYO_BREED_CODE = "T"


def _is_embryo_service(technician: str | None, breed_code: str | None) -> bool:
    """True when this BRED is an embryo service.

    Technician 12 is the DairyComp technician code on the events file
    Technician column (``cow_events.technician``). Breed code T is
    DairyComp's one-letter breeding code, stored in the events file column
    B (``cow_events.b``). That is not CBRD, the animal's cattle-breed number.
    """
    tech = (technician or "").strip()
    code = (breed_code or "").strip().upper()
    return tech == _EMBRYO_TECHNICIAN or code == _EMBRYO_BREED_CODE


TIMED_AI_BREED_CODE = "O"
# SFR records Timed AI under breeding code V.
TIMED_AI_BREED_CODE_BY_FARM = {"SFR": "V"}


def is_timed_ai_service(farm: str | None, b: Any) -> bool:
    """True when a BRED event's DairyComp B column (``cow_events.b``) marks it as Timed AI."""
    code = str(b or "").strip().upper()
    if not code:
        return False
    return code == TIMED_AI_BREED_CODE_BY_FARM.get(str(farm or ""), TIMED_AI_BREED_CODE)


# Farm Fertility tiles with no target colouring. Preg rate, heat detection,
# and conception rate keep their bands. Youngstock tiles are not affected.
FARM_FERTILITY_ALWAYS_GREEN: tuple[str, ...] = (
    "services",
    "tai_services",
    "days_to_first_service",
    "days_open",
    "in_calf_100",
    "not_in_calf_200",
)

# Farm Cow Health tiles with no target colouring. Foot trim, heifer
# metritis, discharge, gut upset, fresh rumination, and misc illness stay
# green. The count,
# the percentage, and the 12-month total stay as they are. Other cow
# Health tiles keep their bands. Calf, beef, and youngstock tiles are
# not affected.
FARM_HEALTH_ALWAYS_GREEN: tuple[str, ...] = (
    "foot_trim",
    "heifer_metritis",
    "discharge",
    "gut_upset",
    "fresh_rumination",
    "misc_illness",
)


def _paint_farm_metrics_green(summary: Any, metrics: tuple[str, ...]) -> Any:
    """Set named farm-row statuses to green. Counts and averages stay put."""
    farms = summary.get("farms") if isinstance(summary, dict) else None
    if not isinstance(farms, list):
        return summary
    for row in farms:
        if isinstance(row, dict) and row.get("farm"):
            for metric in metrics:
                row[f"{metric}_status"] = "green"
    return summary


def paint_always_green_fertility(summary: Any) -> Any:
    """Set the always-green farm Fertility tiles to green on a Home summary."""
    return _paint_farm_metrics_green(summary, FARM_FERTILITY_ALWAYS_GREEN)


def paint_always_green_health(summary: Any) -> Any:
    """Set the always-green farm Cow Health tiles to green on a Home summary."""
    return _paint_farm_metrics_green(summary, FARM_HEALTH_ALWAYS_GREEN)


def herd_summary_missing_tai_services(summary: Any) -> bool:
    """True when a saved Home snapshot has a farm row without TAi Services."""
    farms = summary.get("farms") if isinstance(summary, dict) else None
    if not isinstance(farms, list):
        return False
    return any(
        isinstance(row, dict) and row.get("farm") and "tai_services" not in row
        for row in farms
    )


def _cow_bred_rows_120(db: Session, farms: list[str], today: dt.date):
    """Cow services in the last 120 days, with the farm on the service date last."""
    start_120 = today - dt.timedelta(days=120)
    return db.execute(
        select(
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.lact,
            CowEvent.dim,
            CowEvent.event_date,
            CowEvent.b,
            event_farm(db),
        )
        .where(CowEvent.event == "BRED")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= start_120)
        .where(CowEvent.event_date <= today)
        .where(CowEvent.lact >= 1)
        .where(moved_animals_too(db, CowEvent, farms))
    ).all()


def _tai_service_counts(bred_rows, farms: list[str], start_30: dt.date) -> dict[str, tuple[int, int]]:
    """Timed AI cow services per farm: (last 30 days, last 120 days)."""
    counts = {farm: [0, 0] for farm in farms}
    for _file_farm, _cow, _etag, _lact, _dim, event_date, breed_code, farm in bred_rows:
        if farm not in counts or not is_timed_ai_service(farm, breed_code):
            continue
        counts[farm][1] += 1
        event_day = _coerce_date(event_date)
        if isinstance(event_day, dt.date) and event_day >= start_30:
            counts[farm][0] += 1
    return {farm: (c30, c120) for farm, (c30, c120) in counts.items()}


def _apply_tai_services(row: dict[str, Any], count_30: int, count_120: int) -> None:
    row["tai_services"] = count_30
    row["tai_services_avg_30d_120"] = round(count_120 / 4.0, 1)
    row["tai_services_status"] = "green"


def fill_tai_services(db: Session, summary: dict[str, Any]) -> None:
    """Add TAi Services to the farm rows of a saved Home summary that lack it."""
    farms = summary.get("farms")
    if not isinstance(farms, list):
        return
    codes = [str(row["farm"]) for row in farms if isinstance(row, dict) and row.get("farm")]
    if not codes:
        return
    today = dt.date.today()
    counts = _tai_service_counts(
        _cow_bred_rows_120(db, codes, today), codes, today - dt.timedelta(days=30)
    )
    for row in farms:
        if isinstance(row, dict) and row.get("farm") and "tai_services" not in row:
            _apply_tai_services(row, *counts[str(row["farm"])])


def herd_summary_missing_embryo_conception(summary: Any) -> bool:
    """True when a saved Home snapshot has no youngstock embryo conception rate."""
    if not isinstance(summary, dict):
        return True
    young = summary.get("youngstock")
    if not isinstance(young, dict):
        return True
    return "embryo_conception_rate" not in young


def _build_youngstock_fertility(db: Session, farms: list[str], today: dt.date) -> dict[str, Any]:
    """Herd-wide heifer fertility (lactation 0).

    Conception rate uses the last main heifer PD session (33-day lag). Days to
    first service is age at first breeding. Age at first calving is age at
    conception + 280 days, shown in months. Embryo conception rate uses the
    same service windows and the same pregnancy rule, and counts a service
    only when its technician is 12 or its breeding code is T.
    """
    start_30 = today - dt.timedelta(days=30)
    start_120 = today - dt.timedelta(days=120)
    recent_start, cut_off, prior_start, last_pd = _conception_windows(
        today,
        _last_main_pd_day(
            db,
            farms=farms,
            lact_eq=0,
            min_checks=_pd_session_min(None),
        ),
        _pd_lag_days(None),
    )
    prior_end = recent_start - dt.timedelta(days=1)

    event_rows = _fertility_events(
        db,
        (
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.bdat,
            CowEvent.technician,
            CowEvent.b,
        ),
        farms=farms,
        floor=_fertility_event_floor(prior_start),
        cows=False,
    )
    grouped: dict[tuple[str, str], list[tuple[dt.date, str]]] = {}
    births: dict[tuple[str, str], dt.date] = {}
    embryo_days: dict[tuple[str, str], set[dt.date]] = {}
    services_30 = 0
    services_120 = 0
    for farm, cow_id, etag, event, event_date, bdat, technician, breed_code in event_rows:
        animal = _animal_identifier(cow_id, etag)
        day = _coerce_date(event_date)
        if farm not in farms or animal is None or not isinstance(day, dt.date):
            continue
        key = (farm, animal)
        grouped.setdefault(key, []).append((day, event))
        birth = _coerce_date(bdat)
        if isinstance(birth, dt.date):
            births.setdefault(key, birth)
        if event == "BRED":
            if _is_embryo_service(technician, breed_code):
                embryo_days.setdefault(key, set()).add(day)
            if start_120 <= day <= today:
                services_120 += 1
            if start_30 <= day <= today:
                services_30 += 1

    inv_rows = db.execute(
        select(
            HerdInventory.farm,
            HerdInventory.cow_id,
            HerdInventory.etag,
            HerdInventory.dcc,
            HerdInventory.bdat,
            HerdInventory.rc,
        )
        .where(HerdInventory.lact == 0)
        .where(HerdInventory.farm.in_(farms))
    ).all()
    pregnant: dict[tuple[str, str], float | None] = {}
    for farm, cow_id, etag, dcc, bdat, rc in inv_rows:
        animal = _animal_identifier(cow_id, etag)
        if farm not in farms or animal is None:
            continue
        key = (farm, animal)
        birth = _coerce_date(bdat)
        if isinstance(birth, dt.date):
            births.setdefault(key, birth)
        try:
            rc_value = int(rc) if rc is not None else None
        except (TypeError, ValueError):
            rc_value = None
        if rc_value in _PREGNANT_RC:
            pregnant[key] = dcc

    birth_rows = db.execute(
        select(HerdBirth.farm, HerdBirth.cow_id, HerdBirth.etag, HerdBirth.bdat)
        .where(HerdBirth.bdat.isnot(None))
        .where(HerdBirth.farm.in_(farms))
    ).all()
    for farm, cow_id, etag, bdat in birth_rows:
        animal = _animal_identifier(cow_id, etag)
        birth = _coerce_date(bdat)
        if farm not in farms or animal is None or not isinstance(birth, dt.date):
            continue
        births.setdefault((farm, animal), birth)

    conception_success_30 = conception_total_30 = 0
    conception_success_prior = conception_total_prior = 0
    embryo_success_30 = embryo_total_30 = 0
    embryo_success_prior = embryo_total_prior = 0
    first_service_30: list[int] = []
    first_service_120: list[int] = []
    age_calving_30: list[float] = []
    age_calving_120: list[float] = []

    for key, events in grouped.items():
        _fresh, _exit, services, conceptions = _walk_lactation(events, require_fresh=False)
        _add_inventory_conception(
            conceptions,
            services,
            today=today,
            dcc=pregnant.get(key),
        )
        conceived = {service for service, _confirmed, _ended in conceptions}
        embryo = embryo_days.get(key, set())
        seen: set[dt.date] = set()
        for service in services:
            if service in seen or service > cut_off or service < prior_start:
                continue
            seen.add(service)
            success = service in conceived
            is_embryo = service in embryo
            if service >= recent_start:
                conception_total_30 += 1
                if success:
                    conception_success_30 += 1
                if is_embryo:
                    embryo_total_30 += 1
                    if success:
                        embryo_success_30 += 1
            else:
                conception_total_prior += 1
                if success:
                    conception_success_prior += 1
                if is_embryo:
                    embryo_total_prior += 1
                    if success:
                        embryo_success_prior += 1

        birth = births.get(key)
        if birth is not None and services:
            first = min(services)
            age_days = (first - birth).days
            if age_days >= 0:
                if start_120 <= first <= today:
                    first_service_120.append(age_days)
                if start_30 <= first <= today:
                    first_service_30.append(age_days)

        if birth is not None and conceptions:
            latest: dt.date | None = None
            months_value: float | None = None
            for service, confirmed, _ended in conceptions:
                if confirmed < start_120 or confirmed > today:
                    continue
                age_at_conception = (service - birth).days
                if age_at_conception < 0:
                    continue
                months = (age_at_conception + _GESTATION_DAYS) / _MONTH_DAYS
                if latest is None or confirmed > latest:
                    latest = confirmed
                    months_value = months
            if months_value is not None and latest is not None:
                age_calving_120.append(months_value)
                if latest >= start_30:
                    age_calving_30.append(months_value)

    row: dict[str, Any] = {}
    average = services_120 / 4.0
    row["services"] = services_30
    row["services_avg_30d_120"] = round(average, 1)
    row["services_status"] = _semen_status_band(float(services_30), average)
    row["services_title"] = "Heifer services in the last 30 days"
    row["services_avg_30d_120_title"] = "120-day heifer services ÷ 4 (average per 30 days)"
    _apply_compared_value(
        row,
        "conception_rate",
        _rate(conception_success_30, conception_total_30),
        _rate(conception_success_prior, conception_total_prior),
        higher_is_better=True,
    )
    row["conception_rate_title"] = (
        f"Heifer services {_format_tile_day(recent_start)} to {_format_tile_day(cut_off)} "
        f"(ended 33 days before last main heifer PD"
        + (f" on {_format_tile_day(last_pd)}" if last_pd else "")
        + ")"
    )
    row["conception_rate_avg_120_title"] = (
        f"Heifer services {_format_tile_day(prior_start)} to {_format_tile_day(prior_end)} "
        f"(90 days before the top window)"
    )
    _apply_compared_value(
        row,
        "embryo_conception_rate",
        _rate(embryo_success_30, embryo_total_30),
        _rate(embryo_success_prior, embryo_total_prior),
        higher_is_better=True,
    )
    row["embryo_conception_rate_title"] = (
        f"Heifer services with technician 12 or breed code T, "
        f"{_format_tile_day(recent_start)} to {_format_tile_day(cut_off)} "
        f"(ended 33 days before last main heifer PD"
        + (f" on {_format_tile_day(last_pd)}" if last_pd else "")
        + ")"
    )
    row["embryo_conception_rate_avg_120_title"] = (
        f"Heifer services with technician 12 or breed code T, "
        f"{_format_tile_day(prior_start)} to {_format_tile_day(prior_end)} "
        f"(90 days before the top window)"
    )
    _apply_compared_value(
        row,
        "days_to_first_service",
        _mean(first_service_30),
        _mean(first_service_120),
        higher_is_better=False,
    )
    row["days_to_first_service_title"] = "Average age at first service for heifers first served in the last 30 days"
    row["days_to_first_service_avg_120_title"] = "Average age at first service over the last 120 days"
    _apply_compared_value(
        row,
        "age_at_first_calving",
        _mean(age_calving_30),
        _mean(age_calving_120),
        higher_is_better=False,
        decimals=1,
    )
    row["age_at_first_calving_title"] = "Age at conception + 280 days, in months, for heifers confirmed in the last 30 days"
    row["age_at_first_calving_avg_120_title"] = "Same average for heifers confirmed over the last 120 days"
    return row


# Health tiles keep this field name. The figure is no longer a 120-day average.
_HEALTH_RECENT_TITLE = "Count in the last 30 days"
_HEALTH_PRIOR_TITLE = "90 days before the last 30 ÷ 3 (average per 30 days)"


def _prior_window_average(count_prior: int) -> float:
    """Unrounded 30-day average from the 90 days before the last 30."""
    return count_prior / 3.0


def _count_health_window(
    health_30: dict[str, dict[str, int]],
    health_prior: dict[str, dict[str, int]],
    farm: str,
    key: str,
    *,
    in_30: bool,
) -> None:
    """Count one episode in the last 30 days, or in the 90 days before that."""
    if in_30:
        health_30[farm][key] += 1
    else:
        health_prior[farm][key] += 1


def _apply_lower_count(row: dict[str, Any], metric: str, count_30: int, count_prior: int) -> None:
    """Last 30 days against the 90 days before that, divided by 3.

    Colour uses the unrounded average. Green is at or under it, yellow is
    up to 10% over, and red is above that.
    """
    average = _prior_window_average(count_prior)
    row[metric] = count_30
    row[f"{metric}_title"] = _HEALTH_RECENT_TITLE
    row[f"{metric}_avg_30d_120"] = round(average, 1)
    row[f"{metric}_avg_30d_120_title"] = _HEALTH_PRIOR_TITLE
    row[f"{metric}_status"] = _lower_is_better_band(float(count_30), average)


def _trim_animal_key(farm: str, cow_id: str | None, etag: str | None, event_id: int | None) -> str | None:
    animal = _animal_identifier(cow_id, etag)
    if animal:
        return animal
    if event_id is None:
        return None
    return f"event:{event_id}"


def _trimmed_animal_counts(
    events: list[tuple],
    farms: list[str],
    start_30: dt.date,
) -> tuple[dict[str, int], dict[str, int]]:
    """Cows trimmed in the last 30 days, and in the 90 days before that.

    A trim is a FOOTRIM, or a LAME with no FOOTRIM in that same window.
    The events are already limited to the last 120 days, so a trim outside
    the last 30 days is in the prior 90.
    """
    footrim_30 = {code: set() for code in farms}
    lame_30 = {code: set() for code in farms}
    footrim_prior = {code: set() for code in farms}
    lame_prior = {code: set() for code in farms}
    for farm, cow_id, etag, lact, event, event_date, event_id in events:
        if farm not in footrim_prior or not _is_cow_lact(lact):
            continue
        event_day = _coerce_date(event_date)
        if not isinstance(event_day, dt.date):
            continue
        animal = _trim_animal_key(farm, cow_id, etag, event_id)
        if animal is None:
            continue
        in_30 = event_day >= start_30
        footrim = footrim_30 if in_30 else footrim_prior
        lame = lame_30 if in_30 else lame_prior
        if event == "FOOTRIM":
            footrim[farm].add(animal)
        elif event == "LAME":
            lame[farm].add(animal)
    counts_30 = {
        farm: len(footrim_30[farm] | (lame_30[farm] - footrim_30[farm]))
        for farm in farms
    }
    counts_prior = {
        farm: len(footrim_prior[farm] | (lame_prior[farm] - footrim_prior[farm]))
        for farm in farms
    }
    return counts_30, counts_prior


def _empty_home_herd_row(farm: str) -> dict[str, Any]:
    return {
        "farm": farm,
        "services": 0,
        "services_avg_30d_120": 0.0,
        "services_status": "unknown",
        "tai_services": 0,
        "tai_services_avg_30d_120": 0.0,
        "tai_services_status": "unknown",
        "days_to_first_service": None,
        "days_to_first_service_avg_120": None,
        "days_to_first_service_status": "unknown",
    }


def _recorded_calf_kind(
    farm: str | None,
    cow_id: str | None,
    etag: str | None,
    cbrd: Any,
    gndr: Any,
    facts: dict[tuple[str, str], _AnimalFact],
) -> str | None:
    """Beef or dairy for one calf, for the dairy and beef calf tiles.

    The herd file wins when this animal is on that farm. Otherwise a recorded
    breed under 105 on a female is dairy, and any other recorded breed is beef.
    A calf with no herd row and no breed is left out of both calf tiles.
    """
    animal = _animal_identifier(cow_id, etag)
    fact = facts.get((str(farm or ""), animal)) if farm and animal else None
    if fact is not None and fact.kind:
        return fact.kind
    return _event_calf_kind(cbrd, gndr)


def _place_calf_count(
    health_30: dict[str, dict[str, int]],
    health_prior: dict[str, dict[str, int]],
    *,
    farm: str,
    metric: str,
    kind: str | None,
    in_30: bool,
) -> str | None:
    """Count one calf episode on the dairy total or a beef farm set.

    Returns ``dairy`` or the beef farm code. Dairy recorded as BNK is
    stored on ALH and is added up later. Beef recorded as BNK is
    stored on ALH. An unclassified calf is not counted. The episode goes in
    the last 30 days, or in the 90 days before that.
    """
    if kind == "dairy":
        bucket, key, placed = calf_tile_farm(farm), metric, "dairy"
    elif kind == "beef":
        bucket = calf_tile_farm(farm)
        key = _BEEF_CALF_COUNT_KEY.get(metric)
        if key is None:
            return None
        placed = bucket
    else:
        return None
    if bucket not in health_prior:
        return None
    _count_health_window(health_30, health_prior, bucket, key, in_30=in_30)
    return placed


def _count_home_health(
    db: Session,
    farms: list[str],
    today: dt.date,
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    """Deaths and disease in the last 30 days, and in the 90 days before that."""
    start_30 = today - dt.timedelta(days=30)
    start_120 = today - dt.timedelta(days=120)
    health_30 = {code: {metric: 0 for metric in _HOME_HEALTH_METRICS} for code in farms}
    health_prior = {code: {metric: 0 for metric in _HOME_HEALTH_METRICS} for code in farms}
    facts, _pen_counts, _bull_counts = _calf_context(db, farms_sharing_file(farms), today)

    death_rows = db.execute(
        select(
            CowEvent.farm,
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.lact,
            CowEvent.remark,
            CowEvent.dest,
            CowEvent.event_date,
            CowEvent.bdat,
            CowEvent.cbrd,
            CowEvent.gndr,
            event_farm(db),
        )
        .where(CowEvent.event == "DIED")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= start_120)
        .where(CowEvent.event_date <= today)
        .where(event_farm_in(db, farms))
    ).all()
    for (
        file_farm,
        cow_id,
        etag,
        lact,
        remark,
        dest,
        event_date,
        bdat,
        cbrd,
        gndr,
        farm,
    ) in death_rows:
        if farm not in health_30:
            continue
        event_day = _coerce_date(event_date)
        if not isinstance(event_day, dt.date):
            continue
        in_30 = event_day >= start_30
        group = health_stock_group_for_event(
            lact=lact,
            born=bdat,
            on=event_day,
            cbrd=cbrd,
            gndr=gndr,
            farm=file_farm,
            cow_id=cow_id,
            etag=etag,
            facts=facts,
        )
        if _is_cert_or_ofs_death(remark, dest):
            if _is_cow_lact(lact):
                _count_health_window(health_30, health_prior, farm, "certs", in_30=in_30)
            elif group in ("calves", "beef"):
                _place_calf_count(
                    health_30,
                    health_prior,
                    farm=farm,
                    metric="calf_certs",
                    kind="beef" if group == "beef" else "dairy",
                    in_30=in_30,
                )
            elif group == "youngstock":
                band = _rearing_age_band(_coerce_date(bdat), event_day)
                cert_metric = _rearing_death_metric(band, cert=True)
                if cert_metric is not None:
                    _count_health_window(health_30, health_prior, farm, cert_metric, in_30=in_30)
            continue
        if _is_tb_death(remark):
            continue
        if _is_cow_lact(lact):
            _count_health_window(health_30, health_prior, farm, "mortality", in_30=in_30)
            continue
        if lact != 0 or _exclude_youngstock_death(remark, event_date, bdat):
            continue
        if group in ("calves", "beef"):
            _place_calf_count(
                health_30,
                health_prior,
                farm=farm,
                metric="calf_mortality",
                kind="beef" if group == "beef" else "dairy",
                in_30=in_30,
            )
            continue
        if group != "youngstock":
            continue
        band = _rearing_age_band(_coerce_date(bdat), event_day)
        metric = _rearing_death_metric(band, cert=False)
        if metric is None:
            continue
        _count_health_window(health_30, health_prior, farm, metric, in_30=in_30)

    lookback = start_120 - dt.timedelta(days=DEFAULT_DISEASE_EPISODE_GAP_DAYS)
    disease_rows = db.execute(
        select(
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.farm,
            CowEvent.lact,
            CowEvent.bdat,
            CowEvent.remark,
            CowEvent.dim,
            CowEvent.fdat,
            CowEvent.cbrd,
            CowEvent.gndr,
            event_farm(db),
        )
        .where(
            CowEvent.event.in_(
                tuple(
                    dict.fromkeys(
                        (
                            *_HOME_HERD_DISEASE_KEYS,
                            *_REARING_DISEASE_CODES,
                            *SCOURS_EVENT_CODES,
                            *gut_upset_event_codes(),
                        )
                    )
                )
            )
        )
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= lookback)
        .where(CowEvent.event_date <= today)
        .where(moved_animals_too(db, CowEvent, farms))
    ).all()
    kept = filter_disease_episode_records(
        [
            {
                "cow_id": cow_id,
                "etag": etag,
                "event": event,
                "event_date": event_date,
                "farm": farm,
                "file_farm": file_farm,
                "lact": lact,
                "bdat": bdat,
                "remark": remark,
                "dim": dim,
                "fdat": fdat,
                "cbrd": cbrd,
                "gndr": gndr,
            }
            for (
                cow_id,
                etag,
                event,
                event_date,
                file_farm,
                lact,
                bdat,
                remark,
                dim,
                fdat,
                cbrd,
                gndr,
                farm,
            ) in disease_rows
        ]
    )
    mastitis_episodes = {code: [] for code in farms}
    cow_pneu_episodes = {code: [] for code in farms}
    calf_pneu: list[dict[str, Any]] = []
    beef_calf_pneu = {code: [] for code in BEEF_CALF_FARMS}
    ys_pneu: list[dict[str, Any]] = []
    for record in kept:
        event_day = _disease_event_date(record)
        farm = record.get("farm")
        recorded = str(record.get("event") or "").strip().upper()
        event = disease_episode_code(recorded)
        if not isinstance(event_day, dt.date) or farm not in health_30 or event_day < start_120:
            continue
        if recorded in gut_upset_event_codes():
            if recorded != gut_upset_event_code(str(farm)):
                continue
            event = GUT_UPSET_EVENT
        cow_metric = _HOME_HERD_DISEASE_KEYS.get(event)
        if cow_metric is not None and _is_cow_lact(record.get("lact")):
            in_recent = event_day >= start_30
            _count_health_window(health_30, health_prior, farm, cow_metric, in_30=in_recent)
            if event == "METR" and record.get("lact") == 1:
                _count_health_window(
                    health_30, health_prior, farm, "heifer_metritis", in_30=in_recent
                )
            if in_recent:
                episode = _health_episode(record)
                if event == "MAST":
                    mastitis_episodes[farm].append(episode)
                elif event == "PNEU":
                    cow_pneu_episodes[farm].append(episode)
            continue
        # Lactation 0 scours, pneumonia, and displaced abomasum use the
        # rearing tiles. A cow code on a heifer (mastitis, milk fever) is
        # not one of those tiles. A dairy bull is beef at every age.
        if event not in _REARING_DISEASE_CODES or record.get("lact") != 0:
            continue
        group = health_stock_group_for_event(
            lact=record.get("lact"),
            born=record.get("bdat"),
            on=event_day,
            cbrd=record.get("cbrd"),
            gndr=record.get("gndr"),
            farm=record.get("file_farm"),
            cow_id=record.get("cow_id"),
            etag=record.get("etag"),
            facts=facts,
        )
        if group is None:
            continue
        band = _rearing_age_band(_coerce_date(record.get("bdat")), event_day)
        in_30 = event_day >= start_30
        if group == "youngstock":
            disease_metric = _REARING_DISEASE_METRIC.get((band, event))
            if disease_metric is None:
                continue
            _count_health_window(health_30, health_prior, farm, disease_metric, in_30=in_30)
            if in_30 and event == "PNEU":
                ys_pneu.append(_health_episode(record))
            continue
        # Calves and beef share the scours and pneumonia tiles. Displaced
        # abomasum has no calf or beef tile, so a bull's DA stays off them.
        if event not in ("SCOURS", "PNEU"):
            continue
        metric = "calf_scours" if event == "SCOURS" else "calf_pneumonia"
        placed = _place_calf_count(
            health_30,
            health_prior,
            farm=farm,
            metric=metric,
            kind="beef" if group == "beef" else "dairy",
            in_30=in_30,
        )
        if in_30 and event == "PNEU" and placed == "dairy":
            calf_pneu.append(_health_episode(record))
        elif in_30 and event == "PNEU" and placed in beef_calf_pneu:
            beef_calf_pneu[placed].append(_health_episode(record))

    return health_30, health_prior, {
        "mastitis": mastitis_episodes,
        "cow_pneu": cow_pneu_episodes,
        "calf_pneu": calf_pneu,
        "beef_calf_pneu": beef_calf_pneu,
        "ys_pneu": ys_pneu,
    }


def health_tile_percent(count: float | int | None, cows: int | None) -> float | None:
    """Cases per 100 animals in the tile's own group, to one decimal.

    Half rounds up, so 0.65 is 0.7. There is no percentage when that
    group is missing or empty.
    """
    if cows is None or cows <= 0 or count is None:
        return None
    try:
        number = float(count)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    percent = (Decimal(str(number)) * Decimal(100)) / Decimal(int(cows))
    return float(percent.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


# Rolling year, the same span the lunch-room calls the last 12 months.
_MASTITIS_YEAR_DAYS = 365
MASTITIS_PER_100_TITLE = (
    "Cases per 100 cows: clinical cases over 12 months "
    "÷ average milking cows, × 100"
)


def cases_per_100_cows(
    cases: int | float | None,
    average_cows: Decimal | int | float | None,
) -> float | None:
    """Cases per 100 cows per year, to one decimal.

    (clinical cases over 12 months ÷ average milking cows) × 100.
    Half rounds up. There is no rate when that average is missing or empty.
    """
    if average_cows is None or cases is None:
        return None
    try:
        number = Decimal(str(cases))
        cows = average_cows if isinstance(average_cows, Decimal) else Decimal(str(average_cows))
    except (ArithmeticError, ValueError):
        return None
    if cows <= 0 or not number.is_finite():
        return None
    rate = (number * Decimal(100)) / cows
    return float(rate.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _clinical_mastitis_cases(
    db: Session,
    farms: list[str],
    start: dt.date,
    today: dt.date,
) -> dict[str, int]:
    """Cow mastitis episodes in the year ending ``today``.

    The same clinical cases as the cow mastitis tile: every MAST episode
    on a cow (lactation 1 and above). A repeat inside the episode gap is
    one case. A heifer case is not included.
    """
    counts = {farm: 0 for farm in farms}
    if not farms:
        return counts
    lookback = start - dt.timedelta(days=DEFAULT_DISEASE_EPISODE_GAP_DAYS)
    rows = db.execute(
        select(
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.farm,
            CowEvent.lact,
            event_farm(db),
        )
        .where(CowEvent.event == "MAST")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= lookback)
        .where(CowEvent.event_date <= today)
        .where(moved_animals_too(db, CowEvent, farms))
    ).all()
    kept = filter_disease_episode_records(
        [
            {
                "cow_id": cow_id,
                "etag": etag,
                "event": event,
                "event_date": event_date,
                "farm": farm,
                "file_farm": file_farm,
                "lact": lact,
            }
            for cow_id, etag, event, event_date, file_farm, lact, farm in rows
        ]
    )
    for record in kept:
        day = _disease_event_date(record)
        farm = record.get("farm")
        if not isinstance(day, dt.date) or farm not in counts or day < start or day > today:
            continue
        if not _is_cow_lact(record.get("lact")):
            continue
        counts[farm] += 1
    return counts


def _average_milking_cows(
    db: Session,
    farms: list[str],
    start: dt.date,
    today: dt.date,
) -> dict[str, Decimal | None]:
    """Mean daily cows in milk from ``start`` through ``today``."""
    from services.cows_in_milk import cows_in_milk_for_dates

    averages: dict[str, Decimal | None] = {farm: None for farm in farms}
    if not farms:
        return averages
    days = [start + dt.timedelta(days=offset) for offset in range((today - start).days + 1)]
    counts = cows_in_milk_for_dates(db, farms, days)
    for farm in farms:
        total = 0
        present = 0
        for day in days:
            key = (farm, day)
            if key not in counts:
                continue
            total += int(counts[key])
            present += 1
        if present:
            averages[farm] = Decimal(total) / Decimal(present)
    return averages


def attach_mastitis_per_100(db: Session, farms: list[dict[str, Any]], today: dt.date | None = None) -> None:
    """Replace the mastitis percentage with cases per 100 cows per year.

    The 30-day case count stays. This rate is clinical cases over the last
    12 months divided by the average number of milking cows, times 100.
    """
    today = today or dt.date.today()
    codes = [str(row.get("farm")) for row in farms if isinstance(row, dict) and row.get("farm")]
    start = today - dt.timedelta(days=_MASTITIS_YEAR_DAYS)
    # A row built with the 12-month figures already has these cases from SQL.
    saved = {
        str(row["farm"]): row["mastitis_12_month"]
        for row in farms
        if isinstance(row, dict) and row.get("farm") and row.get("mastitis_12_month") is not None
    }
    missing = [code for code in codes if code not in saved]
    cases = {**_clinical_mastitis_cases(db, missing, start, today), **saved} if missing else saved
    averages = _average_milking_cows(db, codes, start, today)
    for row in farms:
        if not isinstance(row, dict) or not row.get("farm"):
            continue
        farm = str(row["farm"])
        row["mastitis_per_100"] = cases_per_100_cows(cases.get(farm, 0), averages.get(farm))
        row["mastitis_per_100_title"] = MASTITIS_PER_100_TITLE


_COW_HEALTH_PERCENT_METRICS = _HOME_FARM_HEALTH_METRICS + ("foot_trim",)
COW_HEALTH_12_MONTH_TITLE = "Total over the last 12 months (365 days to today)"


def _sql_day_number(db: Session) -> str:
    """Whole day number of ``event_date``, so two dates subtract to days."""
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        return "(event_date - DATE '2000-01-01')"
    return "CAST(julianday(event_date) AS INTEGER)"


def _sql_disease_episodes(
    db: Session,
    farms: list[str],
    start: dt.date,
    today: dt.date,
    *,
    codes: tuple[str, ...] | None = None,
    lact_min: int = 1,
    lact_max: int = 99,
) -> dict[str, dict[str, int]]:
    """Cow disease episodes per farm and code, counted in the database.

    The same rule as ``filter_disease_episode_records``: for one animal and
    code, a row counts when it is more than the episode gap after the last
    row that counted. That walk is a recursive query, so a year of events
    is never loaded into Python. Rows with no animal always count. Only
    episodes on a cow from ``start`` are returned. The lactation bounds
    default to every cow lactation. Heifer metritis asks for lactation 1.
    The few animals who changed between ALH and BNK are walked in Python, so
    each episode goes to the farm they were on that day.
    """
    counts: dict[str, dict[str, int]] = {farm: {} for farm in farms}
    if not farms:
        return counts
    animal = "COALESCE(NULLIF(cow_id, ''), 'etag:' || NULLIF(etag, ''))"
    sql = text(
        f"""
        WITH RECURSIVE ev AS (
            SELECT farm, animal, event, lact, day_no, event_date,
                   ROW_NUMBER() OVER (
                       PARTITION BY farm, animal, event ORDER BY day_no, id
                   ) AS rn
            FROM (
                SELECT id, farm, event, lact, event_date,
                       {animal} AS animal,
                       {_sql_day_number(db)} AS day_no
                FROM cow_events
                WHERE event IN :codes
                  AND event_date IS NOT NULL
                  AND event_date >= :lookback
                  AND event_date <= :today
                  AND farm IN :farms
                  AND (etag IS NULL OR etag NOT IN (SELECT etag FROM stock_bname_transfers))
            ) raw
            WHERE animal IS NOT NULL
        ),
        walk (farm, animal, event, rn, day_no, lact, event_date, anchor, counted) AS (
            SELECT farm, animal, event, rn, day_no, lact, event_date, day_no, 1
            FROM ev WHERE rn = 1
            UNION ALL
            SELECT e.farm, e.animal, e.event, e.rn, e.day_no, e.lact, e.event_date,
                   CASE WHEN e.day_no - w.anchor > :gap THEN e.day_no ELSE w.anchor END,
                   CASE WHEN e.day_no - w.anchor > :gap THEN 1 ELSE 0 END
            FROM walk w
            JOIN ev e
              ON e.farm = w.farm AND e.animal = w.animal
             AND e.event = w.event AND e.rn = w.rn + 1
        )
        SELECT farm, event, COUNT(*) FROM walk
        WHERE counted = 1 AND lact >= :lact_min AND lact <= :lact_max
          AND event_date >= :start
        GROUP BY farm, event
        UNION ALL
        SELECT farm, event, COUNT(*) FROM cow_events
        WHERE event IN :codes
          AND {animal} IS NULL
          AND lact >= :lact_min AND lact <= :lact_max
          AND event_date >= :start
          AND event_date <= :today
          AND farm IN :farms
        GROUP BY farm, event
        """
    ).bindparams(
        bindparam("codes", expanding=True),
        bindparam("farms", expanding=True),
        bindparam("lookback", type_=Date),
        bindparam("start", type_=Date),
        bindparam("today", type_=Date),
    )
    wanted = list(dict.fromkeys(codes or (*_HOME_HERD_DISEASE_KEYS, *gut_upset_event_codes())))
    lookback = start - dt.timedelta(days=DEFAULT_DISEASE_EPISODE_GAP_DAYS)
    rows = db.execute(
        sql,
        {
            "codes": wanted,
            "farms": list(farms),
            "lookback": lookback,
            "start": start,
            "today": today,
            "gap": DEFAULT_DISEASE_EPISODE_GAP_DAYS,
            "lact_min": lact_min,
            "lact_max": lact_max,
        },
    ).all()
    for farm, event, count in rows:
        if farm in counts:
            counts[farm][event] = counts[farm].get(event, 0) + int(count or 0)

    moved = db.execute(
        select(
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.lact,
            CowEvent.farm.label("file_farm"),
            event_farm(db).label("farm"),
        )
        .where(CowEvent.etag.in_(select(StockBnameTransfer.etag)))
        .where(CowEvent.event.in_(wanted))
        .where(CowEvent.event_date >= lookback)
        .where(CowEvent.event_date <= today)
    ).mappings()
    for record in filter_disease_episode_records([dict(row) for row in moved]):
        farm, event, lact = record["farm"], record["event"], record["lact"]
        if farm not in counts or lact is None or not lact_min <= lact <= lact_max:
            continue
        if _disease_event_date(record) >= start:
            counts[farm][event] = counts[farm].get(event, 0) + 1
    return counts


def cow_health_12_month_counts(
    db: Session,
    farms: list[str],
    today: dt.date | None = None,
) -> dict[str, dict[str, int]]:
    """Each cow Health tile's total over the last 12 months, per farm.

    The 30-day tile rules over 365 days to today, counted in SQL: deaths
    and certs split the same way, disease episodes with the same gap, and
    foot trim as the cows trimmed (a FOOTRIM, or a LAME) in that year.
    """
    today = today or dt.date.today()
    start = today - dt.timedelta(days=_MASTITIS_YEAR_DAYS)
    counts = {farm: {metric: 0 for metric in _COW_HEALTH_PERCENT_METRICS} for farm in farms}
    if not farms:
        return counts

    remark = func.upper(func.trim(func.coalesce(CowEvent.remark, "")))
    dest = func.upper(func.trim(func.coalesce(CowEvent.dest, "")))
    cert = or_(
        remark.like("CERT%"),
        remark == "OFS",
        *(dest.like(f"{prefix}%") for prefix in OFS_DEST_PREFIXES),
    )
    in_year = and_(
        CowEvent.event_date.isnot(None),
        CowEvent.event_date >= start,
        CowEvent.event_date <= today,
        event_farm_in(db, farms),
        CowEvent.lact >= 1,
    )
    death_rows = db.execute(
        select(
            event_farm(db),
            func.sum(case((cert, 1), else_=0)),
            func.sum(case((and_(~cert, remark.notin_(SALES_TB_REMARKS)), 1), else_=0)),
        )
        .where(CowEvent.event == "DIED")
        .where(in_year)
        .group_by("event_farm")
    ).all()
    for farm, certs, deaths in death_rows:
        if farm in counts:
            counts[farm]["certs"] = int(certs or 0)
            counts[farm]["mortality"] = int(deaths or 0)

    trim_animal = func.coalesce(
        func.nullif(CowEvent.cow_id, ""),
        literal("etag:").concat(func.nullif(CowEvent.etag, "")),
        literal("event:").concat(cast(CowEvent.id, String)),
    )
    trim_rows = db.execute(
        select(event_farm(db), func.count(func.distinct(trim_animal)))
        .where(CowEvent.event.in_(("FOOTRIM", "LAME")))
        .where(in_year)
        .group_by("event_farm")
    ).all()
    for farm, trimmed in trim_rows:
        if farm in counts:
            counts[farm]["foot_trim"] = int(trimmed or 0)

    episodes = _sql_disease_episodes(db, list(farms), start, today)
    for farm, by_code in episodes.items():
        for code, metric in _HOME_HERD_DISEASE_KEYS.items():
            source = gut_upset_event_code(farm) if code == GUT_UPSET_EVENT else code
            counts[farm][metric] = by_code.get(source, 0)
    heifer = _sql_disease_episodes(
        db, list(farms), start, today, codes=("METR",), lact_min=1, lact_max=1
    )
    for farm, by_code in heifer.items():
        counts[farm]["heifer_metritis"] = by_code.get("METR", 0)
    return counts


def attach_cow_health_12_month(
    db: Session,
    farms: list[dict[str, Any]],
    today: dt.date | None = None,
) -> None:
    """Store each cow tile's 12-month total on its farm row."""
    codes = [str(row.get("farm")) for row in farms if isinstance(row, dict) and row.get("farm")]
    totals = cow_health_12_month_counts(db, codes, today)
    for row in farms:
        if not isinstance(row, dict) or not row.get("farm"):
            continue
        for metric, count in totals.get(str(row["farm"]), {}).items():
            row[f"{metric}_12_month"] = count
        row["health_12_month_title"] = COW_HEALTH_12_MONTH_TITLE


def herd_summary_missing_cof_gut_upset(summary: Any) -> bool:
    """True when a saved snapshot still counts GUTUP for COF.

    COF gut upset is GUTUPS. A snapshot from before that code is rebuilt once.
    """
    if not isinstance(summary, dict):
        return False
    return summary.get("gut_upset_codes") != GUT_UPSET_CODES_VERSION


def herd_summary_missing_cow_health_12_month(summary: Any) -> bool:
    """True when a saved snapshot predates the 12-month figures or the extra cow tiles.

    Retained placenta and discharge are written with the other 12-month
    totals, so either missing key means the four tiles after metritis are
    missing too.
    """
    if not isinstance(summary, dict):
        return False
    farms = summary.get("farms")
    if not isinstance(farms, list):
        return False
    needed = ("retained_placenta_12_month", "discharge_12_month", "heifer_metritis_12_month")
    return any(
        isinstance(row, dict) and row.get("farm") and any(key not in row for key in needed)
        for row in farms
    )


# Count tiles in the other Health groups. Daily gain stays a kg/day figure.
_CALF_COUNT_METRICS = ("mortality", "certs", "scours", "pneumonia", "unweighed")
_YOUNGSTOCK_COUNT_METRICS = ("mortality", "certs", "scours", "pneumonia", "da", "under_390", "dnb")
_BEEF_COUNT_METRICS = ("mortality", "certs", "scours", "pneumonia")


def _cow_herd_counts(db: Session, farms: list[str]) -> dict[str, int]:
    """Cows currently on each farm: lactation 1 and above in the herd file.

    That is the herd the cow Health tiles already use.
    """
    counts = {farm: 0 for farm in farms}
    if not farms:
        return counts
    rows = db.execute(
        select(HerdInventory.farm, func.count())
        .where(HerdInventory.farm.in_(list(farms)))
        .where(HerdInventory.lact >= 1)
        .group_by(HerdInventory.farm)
    ).all()
    for farm, count in rows:
        if farm in counts:
            counts[str(farm)] = int(count or 0)
    return counts


def attach_farm_health_percents(db: Session, farms: list[dict[str, Any]]) -> None:
    """Add each cow tile's percentage of that farm's current cow herd.

    The count and the comparison average both use that herd. The red,
    yellow, and green status stays the one already stored on the count.
    """
    codes = [str(row.get("farm")) for row in farms if isinstance(row, dict) and row.get("farm")]
    counts = _cow_herd_counts(db, codes)
    for row in farms:
        if not isinstance(row, dict) or not row.get("farm"):
            continue
        cows = counts.get(str(row["farm"]), 0)
        row["cows"] = cows
        for metric in _COW_HEALTH_PERCENT_METRICS:
            row[f"{metric}_pct"] = health_tile_percent(row.get(metric), cows)
            row[f"{metric}_avg_30d_120_pct"] = health_tile_percent(
                row.get(f"{metric}_avg_30d_120"),
                cows,
            )
            if f"{metric}_12_month" in row:
                row[f"{metric}_12_month_pct"] = health_tile_percent(row[f"{metric}_12_month"], cows)
    attach_mastitis_per_100(db, farms)


def _attach_group_percents(row: dict[str, Any], animals: int, metrics: tuple[str, ...]) -> None:
    """Percentage of this tile group's own animals. Status stays on the count."""
    row["animals"] = animals
    for metric in metrics:
        row[f"{metric}_pct"] = health_tile_percent(row.get(metric), animals)
        row[f"{metric}_avg_30d_120_pct"] = health_tile_percent(
            row.get(f"{metric}_avg_30d_120"),
            animals,
        )


def _rearing_herd_counts(db: Session, today: dt.date) -> tuple[int, int, dict[str, int]]:
    """Dairy calves, youngstock, and beef by the farm the beef tile uses.

    The same split as the Health tiles. A lactation-0 dairy heifer under
    3 months is a dairy calf, one herd. From the 3-month birthday she is
    youngstock, one herd. A dairy bull or a beef animal at any lactation-0
    age is beef. An animal recorded as BNK is in the ALH beef set.
    """
    farms = list(HERD_FARM_OPTIONS)
    rows = db.execute(
        select(
            HerdInventory.farm,
            HerdInventory.lact,
            HerdInventory.bdat,
            HerdInventory.category,
            HerdInventory.sbrd,
            HerdInventory.gender,
        ).where(HerdInventory.farm.in_(farms))
    ).all()
    calves = 0
    youngstock = 0
    beef = {code: 0 for code in BEEF_CALF_FARMS}
    for farm, lact, born, category, sbrd, gender in rows:
        if _lact_number(lact) != 0:
            continue
        band = _rearing_age_band(_coerce_date(born), today)
        if band is None:
            continue
        kind = _inventory_kind(category, sbrd, gender, lact)
        if kind == "beef":
            tile_farm = calf_tile_farm(str(farm))
            if tile_farm in beef:
                beef[tile_farm] += 1
            continue
        if kind != "dairy":
            continue
        if band == "calf":
            calves += 1
        else:
            youngstock += 1
    return calves, youngstock, beef


def attach_health_tile_percents(db: Session, summary: dict[str, Any]) -> None:
    """Add each Health count tile's percentage of its own group.

    Cow tiles use the cows on that farm. Dairy calves, beef, and youngstock
    use the animals in that tile's group. Daily gain is left as a rate.
    """
    attach_farm_health_percents(db, summary.get("farms") or [])
    calf_count, young_count, beef_counts = _rearing_herd_counts(db, dt.date.today())
    calves = summary.get("calves")
    if isinstance(calves, dict):
        _attach_group_percents(calves, calf_count, _CALF_COUNT_METRICS)
    youngstock = summary.get("youngstock")
    if isinstance(youngstock, dict):
        _attach_group_percents(youngstock, young_count, _YOUNGSTOCK_COUNT_METRICS)
    for row in summary.get("beef_calves") or []:
        if not isinstance(row, dict) or not row.get("farm"):
            continue
        _attach_group_percents(row, beef_counts.get(str(row["farm"]), 0), _BEEF_COUNT_METRICS)


def build_home_herd_summary(db: Session) -> dict[str, Any]:
    """Home Fertility and Health tiles.

    Fertility tiles show the last 30 days against the last 120 days.
    Health tiles show the last 30 days against the 90 days before that,
    divided by 3. The last 30 days are left out of that average.
    Farm fertility and health are cows (lactation 1 and above). Cow health
    includes pneumonia, displaced abomasum, and milk fever. A lactation-0
    dairy heifer under 3 months is a dairy calf, one herd total. Beef is a
    dairy bull or a beef animal at any lactation-0 age, the same four tiles
    for ALH (including animals recorded as BNK), COF, SFR, and PRK, plus
    the average age in days at sale of beef calves sold on that line
    (``services.beef_days_on_farm``). The
    beef or dairy split is the one the calf pneumonia note uses. Youngstock
    is a dairy heifer from the 3-month birthday, one tile each for
    mortality, certs, scours, pneumonia, and displaced abomasum. Milk fever
    is not a calf or youngstock tile. Dairy calves also show daily gain from
    birth weight to a weight by 110 days of age, and how many reach 84 days
    with no weight in the 30 days up to that day. Youngstock also show daily
    gain from a stored birth weight, or else the earliest weighing, to the
    latest weight between 150 and 250 days of age, plus daily gain to the
    weight nearest 11 months, and how many are under 390 kg at 11 months.
    Gain tiles are not divided by 3. The weight tiles do not name pens.
    The Youngstock DNB tile counts heifers with a DNB (do not breed) event
    who were over 15 months old (457 days or more) on the event day,
    across the farms that section covers: ALH (including animals recorded
    as BNK), COF, SFR, and PRK. It compares like the other health counts.
    Dairy heifer calves that calve into the milking herd are one percent
    on that same Youngstock tile, not one tile per farm. The main figure
    is calves born 24 to 27 months ago. The figure underneath is calves
    born 24 to 36 months ago. Both ends of each window are included. A
    heifer counts when she has calved into the herd, or she is in calf
    now and has not calved. A calf who left before calving and is not in
    calf stays in the group and is not a success. The tile is always a
    percent. The SenseHub tile on Dairy calves is the average number of
    animals with a health index of 86 or below, per day, over the last
    7 days. The figure underneath is that same daily average over the
    last 30 days. A day with no sample is left out. An animal with no
    health index, or an index above 86, is not counted. Age is not used.
    The Home tile save stores those daily counts with the other herd
    tiles. Opening Home reads the stored averages. Daily counts older
    than 30 days are not kept.
    Colostrum Quality is on Dairy calves and on ALH beef only. The main
    figure is the average COLBX of those calves born in the last 7 days.
    The figure underneath is the same average over the last 30 days.
    COLBX is stored from ALHBORN. A blank COLBX is left out. Other farms
    do not get this tile. The Home tile save stores those averages.
    Opening Home reads them.
    Calving Yard tiles are herd totals. Days in close up is the average
    close-up stay. SFR cows count pens 309 and 311 from the first of those
    pens. PRK cows count pen 207. COF cows count pen 86. SFR, PRK, and COF
    heifers count a MOVE into that farm's close-up pen when they have one,
    otherwise EDAT until calving, and a stay over 40 days is left out.
    ALH and BNK count days in the pen at freshening. Colostrum Yield and Colostrum Score
    are COLYD and DCOL on the fresh event. Average Birth Weight is BRTHW
    from the BORN file. Birth weight by Technician matches the dam to
    that fresh event. Each figure is the last 7 days over the last 30
    days. A blank value is left out. The Home tile save stores them.
    Opening Home reads them.
    Discharge, gut upset, fresh rumination, and misc illness are cow
    disease episodes, counted the same way as retained placenta, over
    the last 30 days and the last 12 months. Those four tiles stay green.
    Gut upset is GUTUP on ALH, BNK, SFR, and PRK, and GUTUPS on COF.
    """
    today = dt.date.today()
    start_30 = today - dt.timedelta(days=30)
    start_120 = today - dt.timedelta(days=120)
    farms = list(HERD_FARM_OPTIONS)
    rows = {code: _empty_home_herd_row(code) for code in farms}
    services_120 = {code: 0 for code in farms}

    bred_rows = _cow_bred_rows_120(db, farms, today)
    for farm, counts in _tai_service_counts(bred_rows, farms, start_30).items():
        _apply_tai_services(rows[farm], *counts)
    prior_rows = db.execute(
        select(CowEvent.farm, CowEvent.cow_id, CowEvent.etag, CowEvent.lact)
        .where(CowEvent.event == "BRED")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date < start_120)
        .where(CowEvent.lact >= 1)
        .where(CowEvent.farm.in_(farms))
        .distinct()
    ).all()
    prior_before_120: set[tuple] = set()
    for farm, cow_id, etag, lact in prior_rows:
        animal = _animal_identifier(cow_id, etag)
        if farm in rows and animal:
            prior_before_120.add((farm, animal, lact))

    served_before_30 = set(prior_before_120)
    window_30: list[tuple] = []
    earliest_120: dict[tuple, tuple] = {}
    service_farms: dict[tuple, str] = {}
    for file_farm, cow_id, etag, lact, dim, event_date, _breed_code, farm in bred_rows:
        if farm not in rows:
            continue
        event_day = _coerce_date(event_date)
        services_120[farm] += 1
        if isinstance(event_day, dt.date) and event_day >= start_30:
            rows[farm]["services"] += 1
        animal = _animal_identifier(cow_id, etag)
        # Days to first service is days after calving. Lact 0 is a heifer service.
        if not isinstance(event_day, dt.date) or animal is None or not lact or lact < 1:
            continue
        key = (file_farm, animal, lact)
        service_farms[(key, event_day)] = farm
        if key not in prior_before_120:
            _remember_earliest_service(earliest_120, key, event_day, dim)
        if event_day < start_30:
            served_before_30.add(key)
        else:
            window_30.append((key, event_day, dim))

    earliest_30: dict[tuple, tuple] = {}
    for key, event_day, dim in window_30:
        if key in served_before_30:
            continue
        _remember_earliest_service(earliest_30, key, event_day, dim)

    means_30 = _mean_rounded_dim(_on_service_farm(earliest_30, service_farms), farms)
    means_120 = _mean_rounded_dim(_on_service_farm(earliest_120, service_farms), farms)
    for farm in farms:
        average = services_120[farm] / 4.0
        rows[farm]["services_avg_30d_120"] = round(average, 1)
        rows[farm]["services_status"] = _semen_status_band(rows[farm]["services"], average)
        rows[farm]["days_to_first_service"] = means_30[farm]
        rows[farm]["days_to_first_service_avg_120"] = means_120[farm]
        recent_days = means_30[farm]
        baseline_days = means_120[farm]
        if recent_days is None or baseline_days is None:
            rows[farm]["days_to_first_service_status"] = "unknown"
        else:
            rows[farm]["days_to_first_service_status"] = _lower_is_better_band(
                recent_days,
                baseline_days,
            )

    health_30, health_prior, _health_episodes = _count_home_health(db, farms, today)

    trim_rows = db.execute(
        select(
            event_farm(db),
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.lact,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.id,
        )
        .where(CowEvent.event.in_(("FOOTRIM", "LAME")))
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date >= start_120)
        .where(CowEvent.event_date <= today)
        .where(event_farm_in(db, farms))
    ).all()
    trim_30, trim_prior = _trimmed_animal_counts(trim_rows, farms, start_30)

    for farm in farms:
        for metric in _HOME_FARM_HEALTH_METRICS:
            _apply_lower_count(rows[farm], metric, health_30[farm][metric], health_prior[farm][metric])
        _apply_lower_count(rows[farm], "foot_trim", trim_30[farm], trim_prior[farm])
    attach_cow_health_12_month(db, [rows[code] for code in farms], today)

    calves: dict[str, Any] = {}
    for source, public in _CALF_PUBLIC_METRICS:
        _apply_lower_count(
            calves,
            public,
            sum(health_30[farm][source] for farm in farms),
            sum(health_prior[farm][source] for farm in farms),
        )

    beef_calves: list[dict[str, Any]] = []
    for farm in BEEF_CALF_FARMS:
        row: dict[str, Any] = {"farm": farm}
        for source, public in _BEEF_CALF_PUBLIC_METRICS:
            _apply_lower_count(
                row,
                public,
                health_30[farm][source],
                health_prior[farm][source],
            )
        beef_calves.append(row)
    from services.beef_days_on_farm import apply_beef_days_on_farm

    apply_beef_days_on_farm(db, beef_calves, today)

    youngstock: dict[str, Any] = {}
    for public, bands, _label, _href, _issue_metric in _YOUNGSTOCK_MEASURES:
        _apply_lower_count(
            youngstock,
            public,
            _sum_health(health_30, farms, bands),
            _sum_health(health_prior, farms, bands),
        )

    for farm, outcome in _build_fertility_outcomes(db, farms, today).items():
        rows[farm].update(outcome)

    youngstock.update(_build_youngstock_fertility(db, farms, today))

    from services.preg_rate_report import preg_rate_tile_sources

    for farm, tile in preg_rate_tile_sources(db, farms).items():
        if farm not in rows:
            continue
        _apply_compared_value(
            rows[farm],
            "pregnancy_rate",
            tile["pregnancy_rate"],
            tile["pregnancy_baseline"],
            higher_is_better=True,
            decimals=2,
        )
        rows[farm]["pregnancy_rate_title"] = tile["pregnancy_title"]
        rows[farm]["pregnancy_rate_avg_120_title"] = tile["pregnancy_baseline_title"]
        rows[farm]["pregnancy_rate_12_month"] = tile["pregnancy_12_month"]
        rows[farm]["pregnancy_rate_12_month_title"] = tile["pregnancy_12_month_title"]
        _apply_compared_value(
            rows[farm],
            "heat_detection",
            tile["heat_detection"],
            tile["heat_baseline"],
            higher_is_better=True,
            decimals=2,
        )
        rows[farm]["heat_detection_title"] = tile["heat_title"]
        rows[farm]["heat_detection_avg_120_title"] = tile["heat_baseline_title"]

    from services.health_weight_tiles import weight_health_tiles
    from services.dnb_heifers import DNB_PRIOR_TITLE, DNB_RECENT_TITLE, dnb_event_counts

    calf_weight_tiles, young_weight_tiles = weight_health_tiles(db, farms, today)
    calves.update(calf_weight_tiles)
    youngstock.update(young_weight_tiles)
    dnb_recent, dnb_prior = dnb_event_counts(db, today)
    _apply_lower_count(youngstock, "dnb", dnb_recent, dnb_prior)
    youngstock["dnb_title"] = DNB_RECENT_TITLE
    youngstock["dnb_avg_30d_120_title"] = DNB_PRIOR_TITLE
    from services.sensehub_calf_counts import apply_sensehub_calf_tile

    apply_sensehub_calf_tile(db, youngstock, today=today, calves=calves)

    from services.colostrum_quality import apply_colostrum_quality

    apply_colostrum_quality(
        db,
        {"calves": calves, "beef_calves": beef_calves},
        today=today,
    )

    from services.calving_yard import calving_yard_tiles

    calving_yard = calving_yard_tiles(db, today=today)

    from services.heifer_calving_in import calved_in_tile

    youngstock.update(calved_in_tile(db, today))

    summary = {
        "farms": [rows[code] for code in farms],
        "youngstock": youngstock,
        "calves": calves,
        "beef_calves": beef_calves,
        "calving_yard": calving_yard,
        "gut_upset_codes": GUT_UPSET_CODES_VERSION,
    }
    attach_health_tile_percents(db, summary)
    return paint_always_green_health(paint_always_green_fertility(summary))


def youngstock_health_by_farm(db: Session) -> dict[str, dict[str, Any]]:
    """Dairy calf, youngstock, and beef mortality and pneumonia on each farm.

    These are the same counts as the Home youngstock tiles. The Home tiles
    add dairy calves and youngstock across the herd. Here each farm keeps
    its own. A dairy calf or a beef animal recorded as BNK is on ALH.
    Youngstock recorded as BNK stay on BNK.
    """
    today = dt.date.today()
    farms = list(HERD_FARM_OPTIONS)
    health_30, health_prior, _episodes = _count_home_health(db, farms, today)
    pages: dict[str, dict[str, Any]] = {}
    for code in farms:
        calves: dict[str, Any] = {}
        _apply_lower_count(
            calves,
            "mortality",
            health_30[code]["calf_mortality"],
            health_prior[code]["calf_mortality"],
        )
        _apply_lower_count(
            calves,
            "pneumonia",
            health_30[code]["calf_pneumonia"],
            health_prior[code]["calf_pneumonia"],
        )
        young: dict[str, Any] = {}
        _apply_lower_count(
            young,
            "mortality",
            sum(health_30[code][band] for band in _YS_MORTALITY_BANDS),
            sum(health_prior[code][band] for band in _YS_MORTALITY_BANDS),
        )
        _apply_lower_count(
            young,
            "pneumonia",
            sum(health_30[code][band] for band in _YS_PNEU_BANDS),
            sum(health_prior[code][band] for band in _YS_PNEU_BANDS),
        )
        page: dict[str, Any] = {"calves": calves, "youngstock": young}
        if code in BEEF_CALF_FARMS:
            beef: dict[str, Any] = {}
            _apply_lower_count(
                beef,
                "mortality",
                health_30[code]["beef_calf_mortality"],
                health_prior[code]["beef_calf_mortality"],
            )
            _apply_lower_count(
                beef,
                "pneumonia",
                health_30[code]["beef_calf_pneumonia"],
                health_prior[code]["beef_calf_pneumonia"],
            )
            page["beef"] = beef
        pages[code] = page
    return pages


def _shown_count(value: float) -> int:
    """Same whole number the Health tile shows."""
    return int(value + 0.5) if value >= 0 else int(value - 0.5)


def _issue_from_counts(
    *,
    farm: str,
    metric: str,
    label: str,
    href: str,
    count_30: int,
    count_prior: int,
    comment: str = "",
) -> dict[str, Any] | None:
    """One issue when the tile would be red. Same band as the Health tiles."""
    average = _prior_window_average(count_prior)
    if _lower_is_better_band(float(count_30), average) != "red":
        return None
    return {
        "farm": farm,
        "metric": metric,
        "label": label,
        "value": count_30,
        "baseline": round(average, 1),
        "value_text": str(count_30),
        "baseline_text": str(_shown_count(average)),
        "value_title": _HEALTH_RECENT_TITLE,
        "baseline_title": _HEALTH_PRIOR_TITLE,
        "comment": comment,
        "href": href,
    }


_SHORT_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _health_episode(record: dict[str, Any]) -> dict[str, Any]:
    """One counted disease episode, with the days in milk the event already has."""
    event_day = _disease_event_date(record)
    return {
        "farm": record.get("farm"),
        "file_farm": record.get("file_farm"),
        "animal": _animal_identifier(record.get("cow_id"), record.get("etag")),
        "date": event_day,
        "remark": record.get("remark"),
        "dim": _episode_days_in_milk(record.get("dim"), record.get("fdat"), event_day),
        "cbrd": record.get("cbrd"),
        "gndr": record.get("gndr"),
    }


def _episode_days_in_milk(dim: Any, fdat: Any, event_day: dt.date | None) -> float | None:
    """Days in milk on the event, or from the fresh date when the event has none.

    Disease charts already use the fresh date on the event as days in milk at
    that date. The event's own DIM is used when DairyComp stored one.
    """
    if dim is not None:
        try:
            number = float(dim)
        except (TypeError, ValueError):
            number = None
        else:
            if number == number and number >= 0:
                return number
    fresh = _coerce_date(fdat)
    if fresh is None or not isinstance(event_day, dt.date):
        return None
    days = (event_day - fresh).days
    if days < 0:
        return None
    return float(days)


def _short_day(day: dt.date) -> str:
    return f"{day.day} {_SHORT_MONTHS[day.month - 1]}"


def _pen_label(value: Any) -> str | None:
    """Pen text the herd file stores. ``12`` and ``12.0`` are the same pen."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return text
    if number != number or not float(number).is_integer():
        return text
    return str(int(number))


def _join_sentences(parts: list[str]) -> str:
    return " ".join(part for part in parts if part)


def _mastitis_split_sentence(episodes: list[dict[str, Any]]) -> str:
    uddermint = sum(1 for episode in episodes if is_uddermint_mastitis_remark(episode.get("remark")))
    abx = len(episodes) - uddermint
    if uddermint and abx:
        verb = "was" if uddermint == 1 else "were"
        return f"{uddermint} {verb} treated with Uddermint and {abx} with Antibiotics."
    kind = "Uddermint" if uddermint else "Antibiotics"
    count = uddermint or abx
    if count == 1:
        return f"It was treated with {kind}."
    return f"All {count} were treated with {kind}."


def _early_dim_sentence(episodes: list[dict[str, Any]]) -> str:
    """How many cases were 30 days in milk or less."""
    known = [episode["dim"] for episode in episodes if episode.get("dim") is not None]
    if not known:
        return ""
    early = sum(1 for dim in known if dim <= 30)
    total = len(episodes)
    if early <= 0:
        if len(known) == total:
            return "None were 30 days in milk or less."
        return ""
    if early == len(known) == total:
        if total == 1:
            return "It was 30 days in milk or less."
        if total == 2:
            return "Both were 30 days in milk or less."
        return f"All {total} were 30 days in milk or less."
    verb = "was" if early == 1 else "were"
    if len(known) == total:
        return f"{early} of {total} {verb} 30 days in milk or less."
    return f"{early} of {len(known)} with days in milk {verb} 30 days in milk or less."


def _date_cluster_sentence(episodes: list[dict[str, Any]]) -> str:
    """Name a run of days when at least half the episodes sit inside one week."""
    dates = [episode["date"] for episode in episodes if isinstance(episode.get("date"), dt.date)]
    if len(dates) < 3 or len(dates) != len(episodes):
        return ""
    ordered = sorted(dates)
    total = len(ordered)
    best_count = 0
    best_span: int | None = None
    best_start: dt.date | None = None
    best_end: dt.date | None = None
    left = 0
    for right, day in enumerate(ordered):
        while (day - ordered[left]).days > 7:
            left += 1
        count = right - left + 1
        span = (day - ordered[left]).days
        if count > best_count or (count == best_count and (best_span is None or span < best_span)):
            best_count = count
            best_span = span
            best_start = ordered[left]
            best_end = day
    if (
        best_start is None
        or best_end is None
        or best_span is None
        or best_count < 3
        or best_count / total < 0.5
        or best_span > 7
    ):
        return ""
    if best_count == total:
        if best_start == best_end:
            return f"All {total} were on {_short_day(best_start)}."
        return f"All {total} were between {_short_day(best_start)} and {_short_day(best_end)}."
    if best_start == best_end:
        return f"{best_count} of them were on {_short_day(best_start)}."
    return f"{best_count} of them were between {_short_day(best_start)} and {_short_day(best_end)}."


def _grouped_sentence(
    episodes: list[dict[str, Any]],
    labels: list[str | None],
    *,
    place: str,
) -> str:
    """Name one or two groups when they hold most of the episodes."""
    total = len(episodes)
    if total < 2:
        return ""
    counts: dict[str, int] = {}
    for label in labels:
        if not label:
            continue
        counts[label] = counts.get(label, 0) + 1
    if not counts:
        return ""
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    first_label, first_count = ordered[0]
    named: list[tuple[str, int]] = []
    if first_count >= 2 and first_count / total >= 0.5:
        named.append((first_label, first_count))
        if len(ordered) > 1:
            second_label, second_count = ordered[1]
            if second_count >= 2 and second_count / total >= 0.3:
                named.append((second_label, second_count))
    elif len(ordered) >= 2:
        second_label, second_count = ordered[1]
        if (
            first_count >= 2
            and second_count >= 2
            and first_count / total >= 0.3
            and second_count / total >= 0.3
            and (first_count + second_count) / total >= 0.7
        ):
            named = [(first_label, first_count), (second_label, second_count)]
    if not named:
        return ""
    if len(named) == 1:
        label, count = named[0]
        if count == total:
            if total == 2:
                return f"Both were {place} {label}."
            return f"All {total} were {place} {label}."
        return f"{count} of {total} were {place} {label}."
    left, right = named
    if place == "at":
        return f"{left[1]} were at {left[0]} and {right[1]} at {right[0]}."
    return f"{left[1]} were in pen {left[0]} and {right[1]} in pen {right[0]}."


def _farm_sentence(episodes: list[dict[str, Any]]) -> str:
    return _grouped_sentence(
        episodes,
        [str(episode.get("farm") or "") for episode in episodes],
        place="at",
    )


def _inventory_pens(db: Session, farms: list[str]) -> dict[tuple[str, str], str]:
    """Current pen stored for each animal. Blank pens are left out."""
    rows = db.execute(
        select(HerdInventory.farm, HerdInventory.cow_id, HerdInventory.etag, HerdInventory.pen).where(
            HerdInventory.farm.in_(farms)
        )
    ).all()
    pens: dict[tuple[str, str], str] = {}
    for farm, cow_id, etag, pen in rows:
        label = _pen_label(pen)
        if not label:
            continue
        if cow_id:
            pens[(str(farm), str(cow_id))] = label
        if etag:
            pens[(str(farm), f"etag:{etag}")] = label
    return pens


def _pneumonia_history(
    db: Session,
    farms: list[str],
    today: dt.date,
) -> tuple[dict[tuple[str, str], list[dt.date]], dict[tuple[str, str], list[dt.date]]]:
    """Episode dates for PNEU, and scours event dates, by farm and animal.

    SCOUR and SCOURS are both earlier scours. A repeat is a later kept
    episode. The 7-day gap is the same one the tiles use, so a second
    treatment inside that gap is not a repeat case.
    """
    rows = db.execute(
        select(
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event,
            CowEvent.event_date,
            CowEvent.farm,
        )
        .where(CowEvent.event.in_(("PNEU", *SCOURS_EVENT_CODES)))
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date <= today)
        .where(CowEvent.farm.in_(farms))
    ).all()
    pneu_records: list[dict[str, Any]] = []
    scours: dict[tuple[str, str], list[dt.date]] = {}
    for cow_id, etag, event, event_date, farm in rows:
        event_day = _coerce_date(event_date)
        animal = _animal_identifier(cow_id, etag)
        if not isinstance(event_day, dt.date) or not farm or not animal:
            continue
        if disease_episode_code(event) == "SCOURS":
            scours.setdefault((str(farm), animal), []).append(event_day)
            continue
        pneu_records.append(
            {
                "cow_id": cow_id,
                "etag": etag,
                "event": event,
                "event_date": event_day,
                "farm": farm,
            }
        )
    episodes: dict[tuple[str, str], list[dt.date]] = {}
    for record in filter_disease_episode_records(pneu_records):
        event_day = _disease_event_date(record)
        animal = _animal_identifier(record.get("cow_id"), record.get("etag"))
        farm = record.get("farm")
        if not isinstance(event_day, dt.date) or not farm or not animal:
            continue
        episodes.setdefault((str(farm), animal), []).append(event_day)
    return episodes, scours


def _mastitis_history(
    db: Session,
    farms: list[str],
    today: dt.date,
) -> dict[tuple[str, str], list[dt.date]]:
    """Kept MAST episode dates by farm and animal.

    A later episode is a repeat. A second treatment inside the 7-day gap is
    the same episode, so it is not a repeat case.
    """
    rows = db.execute(
        select(
            CowEvent.cow_id,
            CowEvent.etag,
            CowEvent.event_date,
            CowEvent.farm,
        )
        .where(CowEvent.event == "MAST")
        .where(CowEvent.event_date.isnot(None))
        .where(CowEvent.event_date <= today)
        .where(CowEvent.farm.in_(farms))
    ).all()
    records = [
        {
            "cow_id": cow_id,
            "etag": etag,
            "event": "MAST",
            "event_date": event_date,
            "farm": farm,
        }
        for cow_id, etag, event_date, farm in rows
    ]
    episodes: dict[tuple[str, str], list[dt.date]] = {}
    for record in filter_disease_episode_records(records):
        event_day = _disease_event_date(record)
        animal = _animal_identifier(record.get("cow_id"), record.get("etag"))
        farm = record.get("farm")
        if not isinstance(event_day, dt.date) or not farm or not animal:
            continue
        episodes.setdefault((str(farm), animal), []).append(event_day)
    return episodes


def _animal_key(episode: dict[str, Any]) -> tuple[str, str] | None:
    """Key for her herd-file row and her earlier events."""
    animal = episode.get("animal")
    farm = episode.get("file_farm") or episode.get("farm")
    if not animal or not farm:
        return None
    return (str(farm), str(animal))


def _repeat_count(
    episodes: list[dict[str, Any]],
    earlier: dict[tuple[str, str], list[dt.date]],
) -> int:
    count = 0
    for episode in episodes:
        key = _animal_key(episode)
        day = episode.get("date")
        if key is None or not isinstance(day, dt.date):
            continue
        if any(previous < day for previous in earlier.get(key, ())):
            count += 1
    return count


def _scours_before_count(
    episodes: list[dict[str, Any]],
    scours: dict[tuple[str, str], list[dt.date]],
) -> int:
    count = 0
    for episode in episodes:
        key = _animal_key(episode)
        day = episode.get("date")
        if key is None or not isinstance(day, dt.date):
            continue
        if any(previous < day for previous in scours.get(key, ())):
            count += 1
    return count


def _repeat_sentence(count: int, total: int) -> str:
    if count <= 0:
        return "None were repeat cases."
    if count == total and total == 1:
        return "It was a repeat case."
    if count == total and total == 2:
        return "Both were repeat cases."
    if count == total:
        return f"All {total} were repeat cases."
    if count == 1:
        return "1 was a repeat case."
    return f"{count} were repeat cases."


def _scours_sentence(count: int, total: int) -> str:
    if count <= 0:
        return "None had scours before."
    if count == total and total == 1:
        return "It had scours before."
    if count == total and total == 2:
        return "Both had scours before."
    if count == total:
        return f"All {total} had scours before."
    if count == 1:
        return "1 had scours before."
    return f"{count} had scours before."


def _pen_sentence(episodes: list[dict[str, Any]], pens: dict[tuple[str, str], str]) -> str:
    labels: list[str | None] = []
    for episode in episodes:
        key = _animal_key(episode)
        labels.append(pens.get(key) if key is not None else None)
    return _grouped_sentence(episodes, labels, place="in pen")


def _were_in_sentence(named: list[tuple[str, int]], total: int, place: str) -> str:
    """Say how many episodes were in one place, or in two or three."""
    if not named:
        return ""
    if len(named) == 1:
        label, count = named[0]
        if count == total == 1:
            return f"It was {place} {label}."
        if count == total == 2:
            return f"Both were {place} {label}."
        if count == total:
            return f"All {total} were {place} {label}."
        verb = "was" if count == 1 else "were"
        return f"{count} of {total} {verb} {place} {label}."
    bits = [f"{named[0][1]} were {place} {named[0][0]}"]
    bits.extend(f"{count} {place} {label}" for label, count in named[1:])
    if len(bits) == 2:
        return f"{bits[0]} and {bits[1]}."
    return f"{', '.join(bits[:-1])}, and {bits[-1]}."


def _mastitis_pen_sentence(episodes: list[dict[str, Any]], pens: dict[tuple[str, str], str]) -> str:
    """Name every pen that holds more than a quarter of the cases."""
    total = len(episodes)
    if total <= 0:
        return ""
    counts: dict[str, int] = {}
    for episode in episodes:
        key = _animal_key(episode)
        pen = pens.get(key) if key is not None else None
        if not pen:
            continue
        counts[pen] = counts.get(pen, 0) + 1
    named = [(pen, count) for pen, count in counts.items() if count * 4 > total]
    named.sort(key=lambda item: (-item[1], item[0]))
    return _were_in_sentence(named, total, "in pen")


def _majority_farm(episodes: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for episode in episodes:
        farm = str(episode.get("farm") or "")
        if farm:
            counts[farm] = counts.get(farm, 0) + 1
    if not counts:
        return ""
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]


def _calf_pen_sentence(
    episodes: list[dict[str, Any]],
    pens: dict[tuple[str, str], str],
    pen_counts: dict[tuple[str, str], int],
) -> str:
    """Name one or two calf pens with about twice the average incidence.

    Incidence is the cases in a pen divided by the calves in it. The average
    is the mean of the pens that have a case. A large share of the cases is
    not enough on its own. Three or more high pens are left unnamed.
    """
    total = len(episodes)
    if total < 2:
        return ""
    groups: dict[tuple[str, str], int] = {}
    for episode in episodes:
        key = _animal_key(episode)
        pen = pens.get(key) if key is not None else None
        farm = calf_tile_farm(str(episode.get("farm") or ""))
        if not pen or not farm:
            continue
        groups[(farm, pen)] = groups.get((farm, pen), 0) + 1
    if not groups:
        return ""
    measured: list[tuple[str, str, int, float]] = []
    for (farm, pen), count in groups.items():
        population = pen_counts.get((farm, pen), 0)
        if farm == "ALH":
            population += pen_counts.get(("BNK", pen), 0)
        population = max(population, count)
        measured.append((farm, pen, count, count / population))
    average = sum(item[3] for item in measured) / len(measured)
    if average <= 0:
        return ""
    hot = [item for item in measured if item[3] >= average * _CALF_PEN_INCIDENCE_RATIO]
    if len(hot) == 0 or len(hot) > 2:
        return ""
    majority = _majority_farm(
        [{"farm": calf_tile_farm(str(episode.get("farm") or ""))} for episode in episodes]
    )
    named_farms = {item[0] for item in hot}
    with_farm = len(named_farms) > 1 or any(farm != majority for farm in named_farms)
    hot.sort(key=lambda item: (-item[2], item[1], item[0]))
    named = [
        (f"{pen} at {farm}" if with_farm else pen, count)
        for farm, pen, count, _rate in hot
    ]
    return _were_in_sentence(named, total, "in pen")


def _lact_number(lact: Any) -> int | None:
    if lact is None:
        return None
    try:
        number = float(lact)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return int(number)


def _inventory_kind(category: Any, sbrd: Any, gender: Any, lact: Any) -> str | None:
    """Beef or dairy for a calf row. A cow row has no calf type."""
    lact_n = _lact_number(lact)
    if lact_n is not None and lact_n > 0:
        return None
    category_text = str(category or "").strip()
    breed = str(sbrd or "").strip()
    gender_text = str(gender or "").strip()
    has_breed = bool(breed) or category_text in {"Beef", "Youngstock", "Dairy"}
    if not has_breed and gender_text not in {"Male", "Female"}:
        return None
    if category_text == "Beef" or (breed and inventory_sbrd_is_beef(breed)):
        return "beef"
    if gender_text == "Male":
        return "beef"
    return "dairy"


def _event_calf_kind(cbrd: Any, gndr: Any) -> str | None:
    """Dairy when the event breed is under 105 and the calf is female."""
    if cbrd is None:
        return None
    try:
        if float(cbrd) != float(cbrd):
            return None
    except (TypeError, ValueError):
        return None
    kind = category_from_birth(cbrd, gndr)
    return "dairy" if kind == CATEGORY_DAIRY else "beef"


def _inventory_is_calf(lact: Any, born: Any, today: dt.date) -> bool:
    lact_n = _lact_number(lact)
    if lact_n not in (None, 0):
        return False
    return _rearing_age_band(_coerce_date(born), today) == "calf"


def _bull_label(sirc: Any, aliases: dict[str, str]) -> str | None:
    code = normalize_sire_code(None if sirc is None else str(sirc))
    if not code:
        return None
    upper = code.strip().upper()
    if not upper:
        return None
    return aliases.get(upper) or upper


class _AnimalFact:
    __slots__ = ("kind", "bull")

    def __init__(self, kind: str | None, bull: str | None) -> None:
        self.kind = kind
        self.bull = bull


def _calf_context(
    db: Session,
    farms: list[str],
    today: dt.date,
) -> tuple[dict[tuple[str, str], _AnimalFact], dict[tuple[str, str], int], dict[str, int]]:
    """Calf type and sire for each animal, plus calf counts by pen and bull."""
    rows = db.execute(
        select(
            HerdInventory.farm,
            HerdInventory.cow_id,
            HerdInventory.etag,
            HerdInventory.pen,
            HerdInventory.category,
            HerdInventory.sbrd,
            HerdInventory.sirc,
            HerdInventory.gender,
            HerdInventory.lact,
            HerdInventory.bdat,
        ).where(HerdInventory.farm.in_(farms))
    ).all()
    aliases = {name.strip().upper(): display for name, display in load_matches(db, "sire")}
    facts: dict[tuple[str, str], _AnimalFact] = {}
    pen_counts: dict[tuple[str, str], int] = {}
    bull_counts: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()
    for farm, cow_id, etag, pen, category, sbrd, sirc, gender, lact, born in rows:
        animal = _animal_identifier(cow_id, etag)
        if not farm or not animal:
            continue
        key = (str(farm), animal)
        if key in seen:
            continue
        seen.add(key)
        kind = _inventory_kind(category, sbrd, gender, lact)
        bull = _bull_label(sirc, aliases)
        fact = _AnimalFact(kind, bull)
        facts[key] = fact
        if cow_id:
            facts[(str(farm), str(cow_id))] = fact
        if etag:
            facts[(str(farm), f"etag:{etag}")] = fact
        if not _inventory_is_calf(lact, born, today):
            continue
        label = _pen_label(pen)
        if label:
            pen_key = (str(farm), label)
            pen_counts[pen_key] = pen_counts.get(pen_key, 0) + 1
        if kind == "dairy" and bull:
            bull_counts[bull] = bull_counts.get(bull, 0) + 1
    return facts, pen_counts, bull_counts


def _case_kind(episode: dict[str, Any], facts: dict[tuple[str, str], _AnimalFact]) -> str | None:
    return _recorded_calf_kind(
        episode.get("file_farm") or episode.get("farm"),
        episode.get("animal"),
        None,
        episode.get("cbrd"),
        episode.get("gndr"),
        facts,
    )


def _case_bull(episode: dict[str, Any], facts: dict[tuple[str, str], _AnimalFact]) -> str | None:
    if _case_kind(episode, facts) != "dairy":
        return None
    key = _animal_key(episode)
    fact = facts.get(key) if key is not None else None
    if fact is None:
        return None
    return fact.bull


def _dairy_bull_sentence(
    episodes: list[dict[str, Any]],
    facts: dict[tuple[str, str], _AnimalFact],
    bull_counts: dict[str, int],
) -> str:
    """Name one bull whose dairy heifers have about twice the other bulls' rate.

    The rate is pneumonia cases divided by his dairy heifer calves. He is
    named only when no second bull is that far above the others.
    """
    cases: dict[str, int] = {}
    for episode in episodes:
        bull = _case_bull(episode, facts)
        if not bull:
            continue
        cases[bull] = cases.get(bull, 0) + 1
    bulls = set(bull_counts) | set(cases)
    if len(bulls) < 2:
        return ""

    def rate(bull: str) -> float:
        count = cases.get(bull, 0)
        population = max(bull_counts.get(bull, 0), count)
        if population <= 0:
            return 0.0
        return count / population

    hot: list[tuple[str, int]] = []
    for bull in bulls:
        count = cases.get(bull, 0)
        if count < 2:
            continue
        others = [rate(other) for other in bulls if other != bull]
        if not others:
            continue
        average = sum(others) / len(others)
        if average <= 0 or rate(bull) >= average * _BULL_INCIDENCE_RATIO:
            hot.append((bull, count))
    if len(hot) != 1:
        return ""
    bull, count = hot[0]
    return f"{count} dairy heifers were by {bull}."


# A calf pen or a bull is named from about twice the average incidence.
_CALF_PEN_INCIDENCE_RATIO = 2.0
_BULL_INCIDENCE_RATIO = 2.0


class _HealthNotes:
    """Facts for the mastitis and pneumonia notes, loaded on the first one."""

    def __init__(self, db: Session, farms: list[str], today: dt.date):
        self._db = db
        self._farms = farms
        self._today = today
        self._ready = False
        self._pens: dict[tuple[str, str], str] = {}
        self._facts: dict[tuple[str, str], _AnimalFact] = {}
        self._pen_counts: dict[tuple[str, str], int] = {}
        self._bull_counts: dict[str, int] = {}
        self._earlier: dict[tuple[str, str], list[dt.date]] = {}
        self._scours: dict[tuple[str, str], list[dt.date]] = {}
        self._mast_earlier: dict[tuple[str, str], list[dt.date]] = {}

    def _load(self) -> None:
        if self._ready:
            return
        self._pens = _inventory_pens(self._db, self._farms)
        self._facts, self._pen_counts, self._bull_counts = _calf_context(
            self._db, self._farms, self._today
        )
        self._earlier, self._scours = _pneumonia_history(self._db, self._farms, self._today)
        self._mast_earlier = _mastitis_history(self._db, self._farms, self._today)
        self._ready = True

    def mastitis(self, episodes: list[dict[str, Any]]) -> str:
        if not episodes:
            return ""
        self._load()
        total = len(episodes)
        return _join_sentences(
            [
                _mastitis_split_sentence(episodes),
                _early_dim_sentence(episodes),
                _repeat_sentence(_repeat_count(episodes, self._mast_earlier), total),
                _mastitis_pen_sentence(episodes, self._pens),
                _date_cluster_sentence(episodes),
            ]
        )

    def __call__(self, episodes: list[dict[str, Any]], *, herdwide: bool, calves: bool = False) -> str:
        if not episodes:
            return ""
        self._load()
        total = len(episodes)
        parts = []
        # Calf tiles already say dairy or beef, and each beef tile names its
        # farm. Dairy calves are all at ALH, so a calf note skips both.
        if herdwide and not calves:
            parts.append(_farm_sentence(episodes))
        if calves:
            parts.append(_calf_pen_sentence(episodes, self._pens, self._pen_counts))
            parts.append(_dairy_bull_sentence(episodes, self._facts, self._bull_counts))
        else:
            parts.append(_pen_sentence(episodes, self._pens))
        parts.append(_repeat_sentence(_repeat_count(episodes, self._earlier), total))
        parts.append(_scours_sentence(_scours_before_count(episodes, self._scours), total))
        parts.append(_date_cluster_sentence(episodes))
        return _join_sentences(parts)


def _mastitis_issues(
    farms: list[str],
    health_30: dict[str, dict[str, int]],
    health_prior: dict[str, dict[str, int]],
    episodes: dict[str, list[dict[str, Any]]],
    notes: _HealthNotes,
) -> list[dict[str, Any]]:
    """One Mastitis issue per farm whose cow tile is red.

    The tile still counts every MAST episode. The note says how the cases
    were treated, how many were 30 days in milk or less, how many were
    repeats, and any pen with more than a quarter of them.
    """
    issues: list[dict[str, Any]] = []
    for farm in farms:
        rows = episodes.get(farm, [])
        issue = _issue_from_counts(
            farm=farm,
            metric="mastitis",
            label="Mastitis",
            href=health_disease_href("MAST", farms=(farm,), stock="cows"),
            count_30=health_30[farm]["mastitis"],
            count_prior=health_prior[farm]["mastitis"],
            comment=notes.mastitis(rows),
        )
        if issue is not None:
            issues.append(issue)
    return issues


def _cow_pneumonia_issues(
    farms: list[str],
    health_30: dict[str, dict[str, int]],
    health_prior: dict[str, dict[str, int]],
    episodes: dict[str, list[dict[str, Any]]],
    notes: _HealthNotes,
) -> list[dict[str, Any]]:
    """One cow Pneumonia issue per farm whose cow tile is red."""
    issues: list[dict[str, Any]] = []
    for farm in farms:
        rows = episodes.get(farm, [])
        issue = _issue_from_counts(
            farm=farm,
            metric="pneumonia",
            label="Pneumonia",
            href=health_disease_href("PNEU", farms=(farm,), stock="cows"),
            count_30=health_30[farm]["pneumonia"],
            count_prior=health_prior[farm]["pneumonia"],
            comment=notes(rows, herdwide=False),
        )
        if issue is not None:
            issues.append(issue)
    return issues


def _calf_disease_issues(
    farms: list[str],
    health_30: dict[str, dict[str, int]],
    health_prior: dict[str, dict[str, int]],
    calf_pneu: list[dict[str, Any]],
    notes: _HealthNotes,
) -> list[dict[str, Any]]:
    """Red dairy-calf Scours and Pneumonia tiles. One issue for the herd."""
    issues: list[dict[str, Any]] = []
    for _public, label, href, metric in _CALF_DISEASE_ISSUES:
        comment = notes(calf_pneu, herdwide=True, calves=True) if metric == "calf_pneumonia" else ""
        issue = _issue_from_counts(
            farm=_DAIRY_CALF_ISSUE_FARM,
            metric=metric,
            label=label,
            href=href,
            count_30=sum(health_30[farm][metric] for farm in farms),
            count_prior=sum(health_prior[farm][metric] for farm in farms),
            comment=comment,
        )
        if issue is not None:
            issues.append(issue)
    return issues


def _beef_calf_disease_issues(
    health_30: dict[str, dict[str, int]],
    health_prior: dict[str, dict[str, int]],
    beef_pneu: dict[str, list[dict[str, Any]]],
    notes: _HealthNotes,
) -> list[dict[str, Any]]:
    """Red beef-calf Scours and Pneumonia tiles. One issue per farm set."""
    issues: list[dict[str, Any]] = []
    for farm in BEEF_CALF_FARMS:
        for _public, label, metric, disease in _BEEF_CALF_DISEASE_ISSUES:
            page = "scours" if disease == "SCOURS" else "pneumonia"
            comment = ""
            if metric == "beef_calf_pneumonia":
                comment = notes(beef_pneu.get(farm, []), herdwide=True, calves=True)
            issue = _issue_from_counts(
                farm=f"{farm} beef calves",
                metric=metric,
                label=label,
                href=beef_calf_href(farm, page),
                count_30=health_30[farm][metric],
                count_prior=health_prior[farm][metric],
                comment=comment,
            )
            if issue is not None:
                issues.append(issue)
    return issues


def _youngstock_issues_from_counts(
    farms: list[str],
    health_30: dict[str, dict[str, int]],
    health_prior: dict[str, dict[str, int]],
    ys_pneu: list[dict[str, Any]] | None = None,
    notes: _HealthNotes | None = None,
) -> list[dict[str, Any]]:
    """Red youngstock tiles. The comment names each red age band."""
    issues: list[dict[str, Any]] = []
    for _public, bands, label, href, metric in _YOUNGSTOCK_MEASURES:
        count_30 = _sum_health(health_30, farms, bands)
        count_prior = _sum_health(health_prior, farms, bands)
        average = _prior_window_average(count_prior)
        if _lower_is_better_band(float(count_30), average) != "red":
            continue
        phrases = [
            phrase
            for band, phrase in zip(bands, _AGE_PROBLEM_PHRASES, strict=True)
            if _lower_is_better_band(
                float(_sum_health(health_30, farms, (band,))),
                _prior_window_average(_sum_health(health_prior, farms, (band,))),
            )
            == "red"
        ]
        if not phrases:
            phrases = [
                phrase
                for band, phrase in zip(bands, _AGE_PROBLEM_PHRASES, strict=True)
                if _sum_health(health_30, farms, (band,)) > 0
            ]
        comment = _problem_age_comment(phrases)
        if metric == "ys_pneumonia" and notes is not None:
            extra = notes(ys_pneu or [], herdwide=True)
            if extra:
                comment = _join_sentences([comment, extra])
        issue = _issue_from_counts(
            farm="Youngstock",
            metric=metric,
            label=label,
            href=href,
            count_30=count_30,
            count_prior=count_prior,
            comment=comment,
        )
        if issue is not None:
            issues.append(issue)
    return issues


def youngstock_health_issues(db: Session, today: dt.date | None = None) -> list[dict[str, Any]]:
    """Red youngstock Health tiles.

    One issue per measure. The comment names each age band that is itself
    red: 3 to 6 months, 6 to 12 months, and 12 months and over. A pneumonia
    note also names a shared pen, repeat cases, and earlier scours.
    """
    today = today or dt.date.today()
    farms = list(HERD_FARM_OPTIONS)
    health_30, health_prior, episodes = _count_home_health(db, farms, today)
    return _youngstock_issues_from_counts(
        farms,
        health_30,
        health_prior,
        episodes["ys_pneu"],
        _HealthNotes(db, farms, today),
    )


def health_issues(db: Session, today: dt.date | None = None) -> list[dict[str, Any]]:
    """Red Health tiles for mastitis, pneumonia, calf disease, and youngstock.

    Counts and the red band are the same ones the tiles use. A repeat treatment
    on the same animal and farm within 7 days is already one episode in those
    counts. A mastitis note says the treatment, how many were 30 days in milk
    or less, how many were repeats, and a pen that holds more than a quarter
    of the cases. Dairy calf scours and pneumonia follow the dairy calf tiles.
    Beef calf scours and pneumonia follow each beef farm set, with animals
    recorded as BNK counted with ALH. Unweighed calf pens recorded as BNK
    are counted with ALH. A calf pneumonia note names a pen only
    when its incidence is about twice the average, and a dairy bull when his
    heifers are about twice the other bulls. A cow or youngstock pneumonia
    note still names a shared pen. Pneumonia notes keep repeat cases and
    earlier scours.
    A youngstock comment still names the age band: 3 to 6 months, 6 to 12
    months, or 12 months and over.
    """
    today = today or dt.date.today()
    farms = list(HERD_FARM_OPTIONS)
    health_30, health_prior, episodes = _count_home_health(db, farms, today)
    notes = _HealthNotes(db, farms, today)
    return (
        _mastitis_issues(farms, health_30, health_prior, episodes["mastitis"], notes)
        + _cow_pneumonia_issues(farms, health_30, health_prior, episodes["cow_pneu"], notes)
        + _calf_disease_issues(farms, health_30, health_prior, episodes["calf_pneu"], notes)
        + _beef_calf_disease_issues(
            health_30,
            health_prior,
            episodes["beef_calf_pneu"],
            notes,
        )
        + _youngstock_issues_from_counts(
            farms,
            health_30,
            health_prior,
            episodes["ys_pneu"],
            notes,
        )
        + _unweighed_pen_issues(db, today)
        + _duplicate_ear_tag_issues(db)
    )


def _unweighed_pen_issues(db: Session, today: dt.date) -> list[dict[str, Any]]:
    from services.health_weight_tiles import unweighed_pen_issues

    return unweighed_pen_issues(db, today)


def _duplicate_ear_tag_issues(db: Session) -> list[dict[str, Any]]:
    from services.duplicate_ear_tag_issues import duplicate_ear_tag_issues

    return duplicate_ear_tag_issues(db)


def youngstock_health_snapshot_is_split(youngstock: Any) -> bool:
    """True when a saved Health snapshot still has an age tile per band."""
    if not isinstance(youngstock, dict):
        return True
    if any(key in youngstock for key in _SPLIT_YOUNGSTOCK_KEYS):
        return True
    return any(name not in youngstock for name, *_rest in _YOUNGSTOCK_MEASURES)
