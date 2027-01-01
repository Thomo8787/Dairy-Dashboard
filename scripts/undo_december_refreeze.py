"""Put back the Dec-26 Stock Accruals figures that the one-time refreeze replaced.

Run it in the Render Shell of the dairy-dashboard service:

    python scripts/undo_december_refreeze.py

It changes only the Dec-26 frozen figures. Later rebuilds do not refreeze again.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.database import get_session, init_db
from services.stock_accruals import undo_december_refreeze


def main() -> int:
    init_db()
    with get_session() as session:
        restored = undo_december_refreeze(session)
    if not restored:
        print("Nothing to undo: no Dec-26 figures were replaced.")
        return 1
    print(f"Put back the earlier Dec-26 figures for {restored} farm and stock group tables.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
