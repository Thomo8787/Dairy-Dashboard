"""Dairy heifers marked do not breed in the current herd file.

DairyComp reproductive code 1 is do not breed. The inventory file stores
that as RPRO ``NO BRED``. A dairy heifer is lactation 0, female (RC is not
8), and a dairy sire breed: blank, H, HF, HO, HOLSTEIN, or J.

The herd file is replaced on each import. This count is the current file
only. There is no daily inventory history to average.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.database import HerdInventory
from services.farms import HERD_FARM_OPTIONS
from services.inventory_valuation import inventory_sbrd_is_beef

_DNB_RPRO = "NO BRED"
_DNB_TITLE = (
    "Dairy heifers in the current herd file who are do not breed: "
    "lactation 0, female, dairy sire. "
    "The percentage is that count divided by the dairy heifers on this farm."
)


def herd_summary_missing_dnb_heifers(summary: Any) -> bool:
    """True when a saved Home snapshot has no DNB heifer tiles."""
    if not isinstance(summary, dict):
        return True
    return "dnb_heifers" not in summary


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


def dnb_heifer_counts(db: Session) -> list[dict[str, Any]]:
    """Current DNB dairy heifers on each Youngstock Health farm.

    The same farms as the beef tiles. A heifer recorded as BNK is counted
    with ALH. ``animals`` is every dairy heifer on that farm, DNB or not.
    """
    from services.events_common import BEEF_CALF_FARMS, calf_tile_farm

    farms = list(BEEF_CALF_FARMS)
    dnb = {code: 0 for code in farms}
    heifers = {code: 0 for code in farms}
    rows = db.execute(
        select(
            HerdInventory.farm,
            HerdInventory.lact,
            HerdInventory.sbrd,
            HerdInventory.rc,
            HerdInventory.gender,
            HerdInventory.rpro,
        ).where(HerdInventory.farm.in_(list(HERD_FARM_OPTIONS)))
    ).all()
    for farm, lact, sbrd, rc, gender, rpro in rows:
        if not is_dairy_heifer(lact, sbrd, rc, gender):
            continue
        tile = calf_tile_farm(str(farm))
        if tile not in heifers:
            continue
        heifers[tile] += 1
        if is_dnb(rpro, rc):
            dnb[tile] += 1
    return [
        {
            "farm": code,
            "dnb": dnb[code],
            "animals": heifers[code],
            "dnb_title": _DNB_TITLE,
        }
        for code in farms
    ]
