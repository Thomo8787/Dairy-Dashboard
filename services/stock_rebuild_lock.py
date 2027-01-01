"""One Stock Accruals rebuild at a time, across web workers, scripts, and the herd import."""

from __future__ import annotations

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

# Any fixed numbers will do. Postgres shares them between every connection to this database.
_REBUILD_LOCK = 12020310
_CLAIM_LOCK = 12020311


def _is_postgres(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def wait_for_stock_rebuild(db: Session) -> None:
    """Wait until no other rebuild is running, then keep others out until this transaction ends.

    Take it before the first read. A rebuild replaces whole tables, so one that
    read before another saved would insert the same rows again. Calling it twice
    in one transaction is harmless. SQLite already runs one writer at a time.
    """
    if not _is_postgres(db):
        return
    db.flush()
    db.execute(select(func.pg_advisory_xact_lock(_REBUILD_LOCK)))
    # Rows loaded before the wait may have been changed by the rebuild that held it.
    db.expire_all()


def claim_stock_update(db: Session) -> None:
    """Let one request at a time decide whether to start an update."""
    if _is_postgres(db):
        db.execute(select(func.pg_advisory_xact_lock(_CLAIM_LOCK)))


def stock_rebuild_in_progress(db: Session) -> bool | None:
    """True when a rebuild holds or waits for the lock. None when the database cannot tell."""
    if not _is_postgres(db):
        return None
    return bool(
        db.scalar(
            text(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 0 AND objid = :key"
                " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            ),
            {"key": _REBUILD_LOCK},
        )
    )
