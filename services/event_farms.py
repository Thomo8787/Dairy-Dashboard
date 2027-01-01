"""Farm an ALH or BNK animal was on when an event happened.

ALH and BNK share one DairyComp file. ``cow_events.farm`` is the BNAME on the
latest file, so moving an animal rewrites her earlier events onto the new farm.
``herd_births.farm`` is rewritten the same way while the animal has not calved.
Every page that counts or lists events by farm reads the farm from here. The
changes themselves are the ones Stock Accruals saves in
``stock_bname_transfers``.

``cow_events.farm`` is still the right key for the same animal's rows and for
her herd-file row, because both are written from the same file. Read her
rows with ``moved_animals_too``, follow her by the stored farm, then place each
counted event with ``event_farm`` or ``EventFarmHistory``.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable

from sqlalchemy import and_, bindparam, case, func, literal, or_, select
from sqlalchemy.orm import Session

from services.database import CowEvent, HerdBirth, StockBnameTransfer

SHARED_FILE = ("ALH", "BNK")
_KEPT_ROWS = "event_farms.rows_from_another_farm"


def farms_sharing_file(farms: Iterable[str]) -> list[str]:
    """The selected farms, plus the other half of the ALH and BNK file."""
    chosen = list(dict.fromkeys(farms))
    if any(farm in SHARED_FILE for farm in chosen):
        chosen.extend(farm for farm in SHARED_FILE if farm not in chosen)
    return chosen


class EventFarmHistory:
    """Which farm each ALH and BNK animal was on, from the saved changes.

    DairyComp rewrites BNAME on the lactation the animal is in when it is
    changed. A lactation that had already finished keeps the farm it was
    recorded on, so a row before the first change moves back only when no
    FRESH came between that row and the change.
    """

    def __init__(
        self,
        transfers: Iterable[tuple[str, dt.date, str, str]] = (),
        calvings: Iterable[tuple[str, dt.date]] = (),
    ) -> None:
        self._changes: dict[str, list[tuple[dt.date, str, str]]] = {}
        for etag, day, from_farm, to_farm in transfers:
            self._changes.setdefault(etag, []).append((day, from_farm, to_farm))
        self._calvings: dict[str, list[dt.date]] = {}
        for etag, day in calvings:
            self._calvings.setdefault(etag, []).append(day)

    @classmethod
    def load(cls, db: Session) -> EventFarmHistory:
        transfers = db.execute(
            select(
                StockBnameTransfer.etag,
                StockBnameTransfer.transfer_date,
                StockBnameTransfer.from_farm,
                StockBnameTransfer.to_farm,
            ).order_by(StockBnameTransfer.transfer_date, StockBnameTransfer.id)
        ).all()
        if not transfers:
            return cls()
        calvings = db.execute(
            select(CowEvent.etag, CowEvent.event_date)
            .where(CowEvent.etag.in_({row[0] for row in transfers}))
            .where(CowEvent.event == "FRESH")
            .where(CowEvent.event_date.isnot(None))
        ).all()
        return cls([tuple(row) for row in transfers], [tuple(row) for row in calvings])

    def farm_on(
        self,
        etag: str | None,
        day: dt.date | None,
        stored_farm: str | None,
        *,
        row_day: dt.date | None = None,
    ) -> str | None:
        """Farm on ``day``. ``stored_farm`` comes from a row dated ``row_day``."""
        changes = self._changes.get(etag or "")
        # A row from another farm's own file is from before she joined this one.
        if not changes or day is None or stored_farm not in SHARED_FILE:
            return stored_farm
        latest = None
        for changed_on, _from_farm, to_farm in changes:
            if changed_on <= day:
                latest = to_farm
        if latest is not None:
            return latest
        first_day, first_from, _first_to = changes[0]
        recorded = row_day or day
        if any(recorded < calved <= first_day for calved in self._calvings.get(etag or "", ())):
            return stored_farm
        return first_from

    @property
    def empty(self) -> bool:
        return not self._changes

    @property
    def last_change(self) -> dt.date:
        return max(day for changes in self._changes.values() for day, _from, _to in changes)

    @property
    def etags(self) -> list[str]:
        return sorted(self._changes)

    def changed(self, etag: str | None) -> bool:
        """True when this animal has moved between ALH and BNK."""
        return (etag or "") in self._changes

    def for_event(self, event: CowEvent) -> str | None:
        return self.farm_on(event.etag, event.event_date, event.farm)


def _day_column(model):
    return HerdBirth.bdat if model is HerdBirth else CowEvent.event_date


def _rows_from_another_farm(db: Session, model=CowEvent) -> list[tuple[int, str, str]]:
    """Row id, stored farm and event farm, for rows where the two differ.

    Few animals change farm, so a page reads these rows first and names them in
    its own query. Working the farm out inside that query makes Postgres plan
    for every ALH and BNK row, and it then compiles the query on each open.
    One report asks several times, so its session keeps the answer until a
    change or a row is added.
    """
    stamp = tuple(
        db.execute(
            select(
                select(func.count(StockBnameTransfer.id)).scalar_subquery(),
                select(func.max(StockBnameTransfer.id)).scalar_subquery(),
                select(func.max(model.id)).scalar_subquery(),
            )
        ).one()
    )
    kept_key = (_KEPT_ROWS, model.__tablename__)
    kept = db.info.get(kept_key)
    if kept is not None and kept[0] == stamp:
        return kept[1]
    found = _find_rows_from_another_farm(db, model)
    db.info[kept_key] = (stamp, found)
    return found


def _find_rows_from_another_farm(db: Session, model) -> list[tuple[int, str, str]]:
    history = EventFarmHistory.load(db)
    if history.empty:
        return []
    day_column = _day_column(model)
    rows = db.execute(
        select(model.id, model.etag, day_column, model.farm)
        .where(model.etag.in_(history.etags))
        .where(day_column < history.last_change)
    ).all()
    found = []
    for row_id, etag, day, stored in rows:
        farm = history.farm_on(etag, day, stored)
        if farm is not None and farm != stored:
            found.append((row_id, stored, farm))
    return found


def _ids(ids: list[int]):
    """An id list written into the SQL, so its length has no driver limit."""
    return bindparam(None, ids, expanding=True, literal_execute=True)


def event_farm(db: Session, model=CowEvent):
    """SQL farm on the event date, or the birth date for ``HerdBirth``.

    The label lets a query group by it.
    """
    by_farm: dict[str, list[int]] = {}
    for row_id, _stored, farm in _rows_from_another_farm(db, model):
        by_farm.setdefault(farm, []).append(row_id)
    if not by_farm:
        return model.farm.label("event_farm")
    return case(
        *((model.id.in_(_ids(ids)), literal(farm)) for farm, ids in sorted(by_farm.items())),
        else_=model.farm,
    ).label("event_farm")


def event_farm_in(db: Session, farms: Iterable[str], model=CowEvent):
    """SQL match for events, or births, that happened on one of these farms."""
    chosen = list(dict.fromkeys(farms))
    match = model.farm.in_(chosen)
    if len(farms_sharing_file(chosen)) == len(chosen):
        return match
    moved = _rows_from_another_farm(db, model)
    gone = [row_id for row_id, stored, farm in moved if stored in chosen and farm not in chosen]
    added = [row_id for row_id, stored, farm in moved if stored not in chosen and farm in chosen]
    if gone:
        match = and_(match, model.id.notin_(_ids(gone)))
    if added:
        match = or_(match, model.id.in_(_ids(added)))
    return match


def moved_animals_too(db: Session, model, farms: Iterable[str]):
    """SQL match for these farms' stored rows, plus every row of an animal who moved.

    Use it where one animal's rows are followed together, such as an illness
    that is counted once or a weight dated from her birth. ``model`` is any
    table with ``farm`` and ``etag``.
    """
    chosen = list(dict.fromkeys(farms))
    match = model.farm.in_(chosen)
    if len(farms_sharing_file(chosen)) == len(chosen):
        return match
    etags = EventFarmHistory.load(db).etags
    if not etags:
        return match
    return or_(match, and_(model.farm.in_(SHARED_FILE), model.etag.in_(etags)))
