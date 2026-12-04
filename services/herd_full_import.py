"""Run events, births, inventory, and pregnancy-rate imports from DCEXPORT."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from services.herd_birth_import import import_herd_births
from services.herd_events_import import import_cow_events
from services.herd_inventory_import import import_herd_inventory
from services.preg_rate_import import import_preg_rates
from services.herd_onedrive import discover_dcexport_files, herd_import_config_error
from services.stock_accruals import rebuild_stock_accrual_snapshots
from services.stock_purchase_derivation import rebuild_stock_purchases

logger = logging.getLogger(__name__)


def import_herd_exports(db: Session, *, force: bool = False) -> dict[str, Any]:
    config_error = herd_import_config_error()
    if config_error:
        raise ValueError(config_error)

    discovered = discover_dcexport_files()
    farms_found = sorted({item["farm"] for item in discovered})
    logger.info(
        "DCEXPORT discovery: %s file(s) for farms %s",
        len(discovered),
        ", ".join(farms_found) or "(none)",
    )

    events = import_cow_events(db, force=force)
    try:
        from services.farm_movements import sync_dashboard_places

        # TRANSF updates the dashboard place. Events stay on the file they came from.
        places = sync_dashboard_places(db)
    except Exception as exc:
        logger.exception("Dashboard place sync failed")
        places = {"error": str(exc), "places": 0, "bcms_legs": 0}
    births = import_herd_births(db, force=force)
    inventory = import_herd_inventory(db, force=force)
    preg_rates = import_preg_rates(db, force=force)
    genomic = {"skipped": True, "reason": "manual_upload", "rows_imported": 0}

    try:
        purchases = rebuild_stock_purchases(db)
    except Exception as exc:
        logger.exception("Stock purchase rebuild failed")
        purchases = {"skipped": True, "error": str(exc), "rows_imported": 0}

    try:
        # Fresh reverse roll on every import, including several cron runs in one day.
        accruals = rebuild_stock_accrual_snapshots(db)
    except Exception as exc:
        logger.exception("Stock accrual snapshot rebuild failed")
        accruals = {"skipped": True, "error": str(exc), "rows_written": 0}

    # ID Efficiency on Milking Efficiency uses DairyComp cows-in-milk — refresh cache.
    try:
        from services.milking_efficiency_summary import refresh_efficiency_cache

        efficiency = refresh_efficiency_cache(force=True)
    except Exception as exc:
        logger.exception("Milking efficiency cache refresh after herd import failed")
        efficiency = {"skipped": True, "error": str(exc)}

    return {
        "farms_found": farms_found,
        "files": [
            {"farm": item["farm"], "kind": item["kind"], "path": item["relative_path"]}
            for item in discovered
        ],
        "events": events,
        "places": places,
        "births": births,
        "inventory": inventory,
        "preg_rates": preg_rates,
        "genomic": genomic,
        "purchases": purchases,
        "accruals": accruals,
        "efficiency": efficiency,
    }


def _section_failures(section: dict[str, Any] | None) -> list[dict[str, str]]:
    return list((section or {}).get("failed") or [])


def herd_import_failures(result: dict[str, Any]) -> list[str]:
    """Human-readable failures from events/births/inventory for the cron exit code."""
    labels: list[str] = []
    for kind in ("events", "births", "inventory", "preg_rates"):
        for item in _section_failures(result.get(kind)):
            farm = item.get("farm") or "?"
            error = item.get("error") or "unknown error"
            labels.append(f"{farm} {kind}: {error}")
    return labels


def format_herd_import_summary(result: dict[str, Any]) -> str:
    farms = result.get("farms_found") or []
    farm_label = ", ".join(farms) if farms else "no DCEXPORT folders"
    events = result.get("events") or {}
    places = result.get("places") or {}
    births = result.get("births") or {}
    inventory = result.get("inventory") or {}
    preg_rates = result.get("preg_rates") or {}
    genomic = result.get("genomic") or {}
    if genomic.get("error"):
        genomic_label = f"failed ({genomic['error']})"
    elif genomic.get("reason") == "manual_upload":
        genomic_label = "left as uploaded"
    elif genomic.get("skipped"):
        genomic_label = "unchanged"
    else:
        genomic_label = f"{genomic.get('rows_imported', 0)} rows"
    purchases = result.get("purchases") or {}
    accruals = result.get("accruals") or {}
    if purchases.get("error"):
        purchases_label = f"failed ({purchases['error']})"
    else:
        purchases_label = f"{purchases.get('rows_imported', 0)} animals"
    if accruals.get("error"):
        accruals_label = f"failed ({accruals['error']})"
    else:
        accruals_label = f"{accruals.get('rows_written', 0)} months"
    if inventory.get("skipped"):
        inventory_label = "unchanged"
    else:
        inventory_label = (
            f"{inventory.get('rows_imported', 0)} "
            f"({', '.join(inventory.get('farms_imported') or ['none'])})"
        )
    if preg_rates.get("skipped"):
        preg_label = "unchanged"
    else:
        preg_label = (
            f"{preg_rates.get('rows_imported', 0)} windows "
            f"({', '.join(preg_rates.get('farms_imported') or ['none'])})"
        )
    text = (
        f"Herd import ({farm_label}) — "
        f"events {events.get('rows_imported', 0)} rows "
        f"({', '.join(events.get('farms_imported') or ['none'])}); "
        f"places {places.get('places', 0)}; "
        f"births {births.get('rows_imported', 0)}; "
        f"inventory {inventory_label}; "
        f"pregnancy rates {preg_label}; "
        f"genomics {genomic_label}; "
        f"purchases {purchases_label}; "
        f"accruals {accruals_label}."
    )
    failures = herd_import_failures(result)
    if failures:
        text += " FAILED: " + "; ".join(failures)
    return text
