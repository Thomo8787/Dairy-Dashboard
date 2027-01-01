"""Rebuild saved Stock Accruals figures.

The Update button starts this in a child process so the website worker can
keep answering other pages while the rebuild runs.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.database import get_session, init_db
from services.stock_accruals import rebuild_stock_accrual_snapshots, rebuild_stock_purchases


def main() -> int:
    init_db()
    with get_session() as session:
        rebuild_stock_purchases(session)
        result = rebuild_stock_accrual_snapshots(session)
    print(
        "saved",
        result.get("rows_written", 0),
        "snapshot rows and",
        result.get("pages_saved", 0),
        "page results",
    )
    refreeze = result.get("refreeze") or {}
    if refreeze.get("done"):
        print("Dec-26 frozen again for", ", ".join(refreeze["done"]))
    if refreeze.get("failed"):
        print("Dec-26 refreeze failed, old freeze kept, for", ", ".join(refreeze["failed"]))
    december_animals = result.get("december_animals") or {}
    if december_animals.get("saved"):
        print("Dec-26 DComp animals saved for", ", ".join(december_animals["saved"]))
    if december_animals.get("skipped"):
        print("Dec-26 DComp animals not saved for", ", ".join(december_animals["skipped"]))
    if december_animals.get("failed"):
        print("Dec-26 DComp animals failed for", ", ".join(december_animals["failed"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
