"""Dairy heifers marked do not breed in the current herd file.

DairyComp reproductive code 1 is do not breed. The inventory file stores
that as RPRO ``NO BRED``. A dairy heifer is lactation 0, female (RC is not
8), and a dairy sire breed: blank, H, HF, HO, HOLSTEIN, or J.

Some of those heifers are marked do not breed because they will be flushed.
The tile counts only the ones over 500 days of age. Days of age is the herd
file AGED field. The percentage still divides that count by every dairy
heifer on the farms Youngstock covers, at any age.

The herd file is replaced on each import. This count is the current file
only. There is no daily inventory history to average. Youngstock Health
shows one tile for the farms that section covers, not one tile per farm.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import HerdInventory
from services.farms import HERD_FARM_OPTIONS
from services.inventory_valuation import inventory_sbrd_is_beef

_DNB_RPRO = "NO BRED"
# Herd file AGED is days of age. Count a do-not-breed heifer only when she
# is older than this. 500 days itself is not over 500.
_DNB_OVER_DAYS = 500
_DNB_TITLE = (
    "Dairy heifers in the current herd file who are do not breed and over "
    "500 days of age: lactation 0, female, dairy sire. "
    "The percentage is that count divided by the dairy heifers on the farms "
    "Youngstock covers."
)


def herd_summary_missing_dnb_heifers(summary: Any) -> bool:
    """True when a saved Home snapshot has no DNB heifer count.

    The count now lives on the youngstock tile. A snapshot that still has
    the older per-farm list is not missing: that list is added up when the
    page is read.
    """
    if not isinstance(summary, dict):
        return True
    young = summary.get("youngstock")
    if isinstance(young, dict) and "dnb" in young:
        return False
    return "dnb_heifers" not in summary


def herd_summary_dnb_heifers_need_age_rule(summary: Any) -> bool:
    """True when a saved DNB count was made before the over-500-days rule.

    The title names the rule. A count with no mention of 500 days includes
    younger heifers marked do not breed because they will be flushed. A
    snapshot that only has the older per-farm list is not this case: that
    list is added up when the page is read.
    """
    if not isinstance(summary, dict):
        return False
    young = summary.get("youngstock")
    if not isinstance(young, dict) or "dnb" not in young:
        return False
    return "500" not in str(young.get("dnb_title") or "")


def _number(value: Any) -> int | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return int(number)


def is_dairy_heifer(lact: Any, sbrd: Any, rc: Any, gender: Any) -> bool:
    """Lactation 0, female, dairy sire. A bull is reproductive code 8."""
    if _number(lact) != 0:
        return False
    if _number(rc) == 8:
        return False
    text = str(gender or "").strip().lower()
    if text in {"m", "male"}:
        return False
    return not inventory_sbrd_is_beef(None if sbrd is None else str(sbrd))


def is_dnb(rpro: Any, rc: Any) -> bool:
    """Do not breed: RPRO NO BRED, which is DairyComp reproductive code 1."""
    if str(rpro or "").strip().upper() == _DNB_RPRO:
        return True
    return _number(rc) == 1


def is_over_500_days(aged: Any) -> bool:
    """True when days of age (herd file AGED) is over 500.

    A missing age is not over 500. 500 days itself is not over 500.
    """
    days = _number(aged)
    return days is not None and days > _DNB_OVER_DAYS


def _whole(value: Any) -> int:
    try:
        return int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0


def dnb_heifer_counts(db: Session) -> dict[str, Any]:
    """Current DNB dairy heifers over 500 days old, across Youngstock farms.

    The same farms the Youngstock section covers: ALH (a heifer recorded
    as BNK is counted with ALH), COF, SFR, and PRK. ``animals`` is every
    dairy heifer on those farms, DNB or not, at any age. That is the
    percentage basis. Days of age is the herd file AGED field.
    """
    from services.events_common import BEEF_CALF_FARMS, calf_tile_farm

    farms = set(BEEF_CALF_FARMS)
    dnb = 0
    heifers = 0
    rows = db.execute(
        select(
            HerdInventory.farm,
            HerdInventory.lact,
            HerdInventory.sbrd,
            HerdInventory.rc,
            HerdInventory.gender,
            HerdInventory.rpro,
            HerdInventory.aged,
        ).where(HerdInventory.farm.in_(list(HERD_FARM_OPTIONS)))
    ).all()
    for farm, lact, sbrd, rc, gender, rpro, aged in rows:
        if not is_dairy_heifer(lact, sbrd, rc, gender):
            continue
        tile = calf_tile_farm(str(farm))
        if tile not in farms:
            continue
        heifers += 1
        if is_dnb(rpro, rc) and is_over_500_days(aged):
            dnb += 1
    return {"dnb": dnb, "animals": heifers, "dnb_title": _DNB_TITLE}


def apply_dnb_heifer_tile(summary: dict[str, Any]) -> None:
    """Put the one DNB count and its percent on the youngstock tile.

    A saved snapshot may still have one row per farm. Those rows are added
    together. The percent uses the dairy heifers on those farms. There is
    no 3-month average.
    """
    from services.events_common import health_tile_percent

    young = summary.get("youngstock")
    if not isinstance(young, dict):
        return
    legacy = summary.get("dnb_heifers")
    if isinstance(legacy, list):
        dnb = 0
        animals = 0
        found = False
        for row in legacy:
            if not isinstance(row, dict) or not row.get("farm"):
                continue
            herd = _whole(row.get("animals"))
            row["animals"] = herd
            row["dnb_pct"] = health_tile_percent(row.get("dnb"), herd)
            dnb += _whole(row.get("dnb"))
            animals += herd
            found = True
        if found and "dnb" not in young:
            young["dnb"] = dnb
            young["dnb_animals"] = animals
            young["dnb_title"] = _DNB_TITLE
    if "dnb" not in young:
        return
    herd = _whole(young.get("dnb_animals"))
    young["dnb_animals"] = herd
    young["dnb_pct"] = health_tile_percent(young.get("dnb"), herd)
    young.setdefault("dnb_title", _DNB_TITLE)
    young.pop("dnb_avg_30d_120", None)
    young.pop("dnb_avg_30d_120_pct", None)
