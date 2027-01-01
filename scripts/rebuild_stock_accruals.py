"""Rebuild saved Stock Accruals figures.

The Update button starts this in a child process so the website worker can
keep answering other pages while the rebuild runs. It waits for any rebuild
already running, such as the overnight import's.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.database import get_session, init_db
from services.stock_accruals import (
    finish_stock_accrual_update,
    rebuild_stock_accrual_snapshots,
    rebuild_stock_purchases,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild saved Stock Accruals figures")
    parser.add_argument("--update-id", type=int, help="The click on Update this rebuild answers")
    update_id = parser.parse_args(argv).update_id
    try:
        init_db()
        with get_session() as session:
            rebuild_stock_purchases(session)
            result = rebuild_stock_accrual_snapshots(session)
            if update_id is not None:
                finish_stock_accrual_update(session, update_id)
    except Exception as exc:
        if update_id is not None:
            with get_session() as session:
                finish_stock_accrual_update(session, update_id, str(exc)[:500])
        raise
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
