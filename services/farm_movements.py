"""Dashboard place and BCMS legs for DairyComp TRANSF, MOVEOFF, and MOVEON.

Three places for each animal:

- DairyComp. Every event stays on the file it was imported from (``cow_events.farm``).
  A TRANSF cuts her into the other DairyComp for where she is now. Events already
  on the old file are not moved or rewritten. Events recorded after the transfer
  are stored on whichever file they arrive in.
- BCMS. The CTS holding. A MOVEOFF puts a move-on on the destination farm named
  in the remark, dated the MOVEOFF day, and does not wait for MOVEON. The off
  movement is queued only while she is still on the source CTS list. MOVEON
  still queues the off and on for a physical move after TRANSF. A holding
  shared by ALH and BNK is sent as ALH.
- Dashboard. ``animal_dashboard_places`` is her physical farm. Only TRANSF changes it.

The remark on MOVEOFF is the destination farm, for example COF. TRANSF uses the
remark the same way. MOVEON does not move her again: the on-leg uses the place
TRANSF already stored.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.cts_client import normalize_cts_etag
from services.cts_config import cts_normalize_farm_key
from services.database import AnimalDashboardPlace, CowEvent, CtsOnHolding
from services.farms import HERD_FARM_OPTIONS

logger = logging.getLogger(__name__)

EVENT_TRANSF = "TRANSF"
EVENT_MOVEOFF = "MOVEOFF"
EVENT_MOVEON = "MOVEON"
MOVEMENT_EVENT_NAMES = (EVENT_TRANSF, EVENT_MOVEOFF, EVENT_MOVEON)
BCMS_EVENT_NAMES = (EVENT_MOVEOFF, EVENT_MOVEON)

_FARM_RE = re.compile(
    r"\b(" + "|".join(re.escape(code) for code in HERD_FARM_OPTIONS) + r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PlaceState:
    """Physical place set by the latest TRANSF. The event row is not part of this."""

    etag: str
    place: str
    left_farm: str | None
    set_on: dt.date
    recorded_on: str


@dataclass(frozen=True)
class BcmsLeg:
    """One off or on row to send from one CTS holding."""

    movement_type: str
    cts_farm: str
    etag: str
    event_date: dt.date
    trigger_event: str
    counterparty_farm: str
    recorded_on: str
    cow_id: str
    sex: str
    cbrd: int | None
    dob: dt.date | None


@dataclass
class MovementContext:
    events: list[Any]
    places: dict[str, PlaceState]
    legs: list[BcmsLeg]
    latest_official: dict[str, Any]
    waiting_moveon: set[str]
    cts_by_etag: dict[str, str]

    def leg_for(
        self,
        *,
        cts_farm: str,
        movement_type: str,
        etag: str,
        event_date: dt.date,
    ) -> BcmsLeg | None:
        for leg in self.legs:
            if (
                leg.cts_farm == cts_farm
                and leg.movement_type == movement_type
                and leg.etag == etag
                and leg.event_date == event_date
            ):
                return leg
        return None


def parse_destination_farm(remark: str | None) -> str | None:
    """Farm code in a movement remark. The last code wins when several are written."""
    codes = [match.upper() for match in _FARM_RE.findall(remark or "")]
    if not codes:
        return None
    return codes[-1]


def _event_name(event: Any) -> str:
    return (getattr(event, "event", None) or "").strip().upper()


def _farm_code(value: str | None) -> str:
    return (value or "").strip().upper()


def _cbrd(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def infer_left_farm(
    events: list[Any],
    *,
    etag: str,
    destination: str,
    on_date: dt.date,
) -> str | None:
    """DairyComp file her earlier events belong to, when the TRANSF itself is on the new file.

    Reads events only. Does not rewrite ``farm``.
    """
    best_farm: str | None = None
    best_key: tuple[dt.date, int] | None = None
    for event in events:
        if normalize_cts_etag(getattr(event, "etag", None)) != etag:
            continue
        event_date = getattr(event, "event_date", None)
        if event_date is None or event_date > on_date:
            continue
        farm = _farm_code(getattr(event, "farm", None))
        if not farm or farm == destination:
            continue
        key = (event_date, int(getattr(event, "id", None) or 0))
        if best_key is None or key > best_key:
            best_key = key
            best_farm = farm
    return best_farm


def replay_dashboard_places(
    events: list[Any],
    *,
    history: list[Any] | None = None,
) -> dict[str, PlaceState]:
    """Latest TRANSF with a destination farm sets the physical place.

    MOVEOFF and MOVEON are ignored. No event row is modified.
    """
    transf = [
        event
        for event in events
        if _event_name(event) == EVENT_TRANSF and getattr(event, "event_date", None)
    ]
    transf.sort(key=lambda event: (event.event_date, int(getattr(event, "id", None) or 0)))
    history_events = list(history) if history is not None else list(events)
    places: dict[str, PlaceState] = {}
    for event in transf:
        dest = parse_destination_farm(getattr(event, "remark", None))
        etag = normalize_cts_etag(getattr(event, "etag", None))
        if not dest or not etag:
            continue
        recorded = _farm_code(getattr(event, "farm", None))
        previous = places.get(etag)
        if recorded and recorded != dest:
            left = recorded
        elif previous is not None and previous.left_farm:
            left = previous.left_farm
        else:
            left = infer_left_farm(
                history_events,
                etag=etag,
                destination=dest,
                on_date=event.event_date,
            )
        places[etag] = PlaceState(
            etag=etag,
            place=dest,
            left_farm=left,
            set_on=event.event_date,
            recorded_on=recorded,
        )
    return places


def _current_bcms_holding(
    *,
    etag: str,
    recorded_farm: str,
    event_name: str,
    event_date: dt.date,
    place: PlaceState | None,
    earlier_moveon: bool,
    cts_by_etag: dict[str, str],
) -> str:
    """Holding the off movement is sent from. Snapshot wins; ALH/BNK collapse to ALH."""
    on_cts = cts_by_etag.get(etag)
    if on_cts:
        return cts_normalize_farm_key(on_cts)
    if event_name == EVENT_MOVEON and place is not None and place.left_farm:
        return cts_normalize_farm_key(place.left_farm)
    if (
        event_name == EVENT_MOVEOFF
        and place is not None
        and place.left_farm
        and not earlier_moveon
        and place.set_on is not None
        and event_date >= place.set_on
    ):
        return cts_normalize_farm_key(place.left_farm)
    return cts_normalize_farm_key(recorded_farm)


def build_bcms_legs(
    events: list[Any],
    places: dict[str, PlaceState],
    cts_by_etag: dict[str, str],
) -> list[BcmsLeg]:
    """Off and on legs for MOVEOFF and MOVEON. TRANSF has none. Same holding is skipped."""
    official = [
        event
        for event in events
        if _event_name(event) in BCMS_EVENT_NAMES and getattr(event, "event_date", None)
    ]
    official.sort(key=lambda event: (event.event_date, int(getattr(event, "id", None) or 0)))
    seen_moveon: set[str] = set()
    legs: list[BcmsLeg] = []
    for event in official:
        etag = normalize_cts_etag(getattr(event, "etag", None))
        name = _event_name(event)
        if not etag:
            continue
        recorded = _farm_code(getattr(event, "farm", None))
        place = places.get(etag)
        if name == EVENT_MOVEON:
            if place is not None:
                dest_farm = place.place
            else:
                dest_farm = parse_destination_farm(getattr(event, "remark", None)) or recorded
        else:
            dest_farm = parse_destination_farm(getattr(event, "remark", None)) or ""
        if not dest_farm:
            continue
        off_cts = _current_bcms_holding(
            etag=etag,
            recorded_farm=recorded,
            event_name=name,
            event_date=event.event_date,
            place=place,
            earlier_moveon=etag in seen_moveon,
            cts_by_etag=cts_by_etag,
        )
        on_cts = cts_normalize_farm_key(dest_farm)
        if name == EVENT_MOVEON:
            seen_moveon.add(etag)
        on_list = cts_normalize_farm_key(cts_by_etag.get(etag) or "")
        recorded_holding = cts_normalize_farm_key(recorded)
        # A MOVEOFF to another holding is a destination move-on by itself.
        # Do not drop it when the snapshot already lists her there, and do not
        # wait for MOVEON. ALH and BNK are one holding, so that remark is not a move.
        moveoff_crosses = (
            name == EVENT_MOVEOFF
            and bool(on_cts)
            and (
                bool(off_cts and off_cts != on_cts)
                or bool(recorded_holding and recorded_holding != on_cts)
            )
        )
        if not moveoff_crosses and (not off_cts or not on_cts or off_cts == on_cts):
            continue
        # The off-leg is only sent while she is still on that holding's CTS list.
        include_off = bool(off_cts) and off_cts != on_cts and (
            name != EVENT_MOVEOFF or on_list == off_cts
        )
        from_holding = off_cts if off_cts and off_cts != on_cts else recorded_holding
        cow_id = (getattr(event, "cow_id", None) or "").strip()
        sex = (getattr(event, "gndr", None) or "").strip()
        cbrd = _cbrd(getattr(event, "cbrd", None))
        dob = getattr(event, "bdat", None)
        shared = dict(
            etag=etag,
            event_date=event.event_date,
            trigger_event=name,
            recorded_on=recorded,
            cow_id=cow_id,
            sex=sex,
            cbrd=cbrd,
            dob=dob,
        )
        if include_off:
            legs.append(
                BcmsLeg(
                    movement_type="move_off",
                    cts_farm=off_cts,
                    counterparty_farm=dest_farm,
                    **shared,
                )
            )
        if name != EVENT_MOVEOFF or moveoff_crosses:
            legs.append(
                BcmsLeg(
                    movement_type="move_on",
                    cts_farm=on_cts,
                    counterparty_farm=from_holding,
                    **shared,
                )
            )
    return legs


def _latest_official(events: list[Any]) -> dict[str, Any]:
    ordered = [
        event
        for event in events
        if _event_name(event) in BCMS_EVENT_NAMES and getattr(event, "event_date", None)
    ]
    ordered.sort(key=lambda event: (event.event_date, int(getattr(event, "id", None) or 0)))
    latest: dict[str, Any] = {}
    for event in ordered:
        etag = normalize_cts_etag(getattr(event, "etag", None))
        if etag:
            latest[etag] = event
    return latest


def _waiting_for_moveon(events: list[Any], places: dict[str, PlaceState]) -> set[str]:
    waiting: set[str] = set()
    for etag, place in places.items():
        has_moveon = False
        for event in events:
            if normalize_cts_etag(getattr(event, "etag", None)) != etag:
                continue
            if _event_name(event) != EVENT_MOVEON:
                continue
            event_date = getattr(event, "event_date", None)
            if event_date is not None and place.set_on is not None and event_date >= place.set_on:
                has_moveon = True
                break
        if not has_moveon:
            waiting.add(etag)
    return waiting


def build_movement_context(
    events: list[Any],
    cts_by_etag: dict[str, str],
    *,
    history: list[Any] | None = None,
) -> MovementContext:
    places = replay_dashboard_places(events, history=history)
    return MovementContext(
        events=list(events),
        places=places,
        legs=build_bcms_legs(events, places, cts_by_etag),
        latest_official=_latest_official(events),
        waiting_moveon=_waiting_for_moveon(events, places),
        cts_by_etag=dict(cts_by_etag),
    )


def moveoff_recorded_on_holding(ctx: MovementContext, etag: str, cts_farm: str) -> bool:
    """True when a MOVEOFF was recorded on a DairyComp covered by this CTS holding.

    ALH and BNK share one holding, so a MOVEOFF on either file is for ALH.
    The remark does not have to name a farm: the event itself is enough.
    """
    holding = cts_normalize_farm_key(cts_farm)
    for event in ctx.events:
        if normalize_cts_etag(getattr(event, "etag", None)) != etag:
            continue
        if _event_name(event) != EVENT_MOVEOFF:
            continue
        if cts_normalize_farm_key(getattr(event, "farm", None) or "") == holding:
            return True
    return False


def expected_inventory_only(
    etag: str,
    inventory_farm: str,
    cts_farm: str,
    ctx: MovementContext,
) -> str | None:
    """Why she should not be queued as a birth or a purchase move-on.

    A TRANSF arrival waits for MOVEON. A MOVEOFF recorded on this holding means
    she has left BCMS here, so she is not a birth and not a purchase move-on.
    """
    if moveoff_recorded_on_holding(ctx, etag, cts_farm):
        return EVENT_MOVEOFF
    for leg in ctx.legs:
        if leg.etag == etag and leg.cts_farm == cts_farm and leg.movement_type == "move_on":
            return leg.trigger_event
    if etag in ctx.waiting_moveon:
        place = ctx.places.get(etag)
        if place is not None and (
            place.place == inventory_farm or cts_normalize_farm_key(place.place) == cts_farm
        ):
            return EVENT_TRANSF
    latest = ctx.latest_official.get(etag)
    if latest is not None and _event_name(latest) == EVENT_MOVEOFF:
        dest = parse_destination_farm(getattr(latest, "remark", None))
        place = ctx.places.get(etag)
        physical = place.place if place is not None else _farm_code(getattr(latest, "farm", None))
        if physical == inventory_farm and dest and cts_normalize_farm_key(dest) != cts_farm:
            return EVENT_MOVEOFF
    return None


def expected_cts_only(
    etag: str,
    cts_farm: str,
    ctx: MovementContext,
) -> tuple[str, dt.date] | None:
    """CTS-only row explained by a paper MOVEOFF or a physical TRANSF still on the old holding."""
    latest = ctx.latest_official.get(etag)
    place = ctx.places.get(etag)
    if latest is not None and _event_name(latest) == EVENT_MOVEOFF and getattr(latest, "event_date", None):
        dest = parse_destination_farm(getattr(latest, "remark", None))
        physical = place.place if place is not None else _farm_code(getattr(latest, "farm", None))
        if (
            dest
            and cts_normalize_farm_key(dest) == cts_farm
            and physical
            and cts_normalize_farm_key(physical) != cts_farm
        ):
            return (EVENT_MOVEOFF, latest.event_date)
    if (
        place is not None
        and place.left_farm
        and place.set_on is not None
        and cts_normalize_farm_key(place.left_farm) == cts_farm
        and cts_normalize_farm_key(place.place) != cts_farm
    ):
        return (EVENT_TRANSF, place.set_on)
    return None


def _load_movement_events(db: Session) -> list[CowEvent]:
    return list(
        db.scalars(
            select(CowEvent)
            .where(CowEvent.event.in_(MOVEMENT_EVENT_NAMES))
            .order_by(CowEvent.event_date, CowEvent.id)
        ).all()
    )


def _history_for_missing_left(
    db: Session,
    events: list[CowEvent],
    places: dict[str, PlaceState],
) -> list[CowEvent]:
    missing = {etag for etag, place in places.items() if not place.left_farm}
    if not missing:
        return []
    raw_etags = {
        event.etag
        for event in events
        if event.etag and normalize_cts_etag(event.etag) in missing
    }
    if not raw_etags:
        return []
    return list(
        db.scalars(select(CowEvent).where(CowEvent.etag.in_(sorted(raw_etags)))).all()
    )


def _cts_farm_by_etag(db: Session) -> dict[str, str]:
    out: dict[str, str] = {}
    for farm, etag in db.execute(select(CtsOnHolding.farm, CtsOnHolding.etag)).all():
        key = normalize_cts_etag(etag)
        if key:
            out[key] = cts_normalize_farm_key(farm or "")
    return out


def _persist_places(db: Session, places: dict[str, PlaceState]) -> dict[str, int]:
    """Write dashboard places. Does not update cow_events."""
    existing = {
        row.etag: row
        for row in db.scalars(select(AnimalDashboardPlace)).all()
        if row.etag
    }
    updated = 0
    removed = 0
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    for etag, place in places.items():
        row = existing.get(etag)
        if row is None:
            db.add(
                AnimalDashboardPlace(
                    etag=etag,
                    place=place.place,
                    left_farm=place.left_farm,
                    set_on=place.set_on,
                    recorded_on=place.recorded_on,
                    updated_at=now,
                )
            )
            updated += 1
            continue
        if (
            row.place != place.place
            or row.left_farm != place.left_farm
            or row.set_on != place.set_on
            or (row.recorded_on or "") != place.recorded_on
        ):
            row.place = place.place
            row.left_farm = place.left_farm
            row.set_on = place.set_on
            row.recorded_on = place.recorded_on
            row.updated_at = now
            updated += 1
    for etag, row in existing.items():
        if etag not in places:
            db.delete(row)
            removed += 1
    if updated or removed:
        db.commit()
        logger.info(
            "Dashboard places updated=%s removed=%s",
            updated,
            removed,
        )
    return {"places": len(places), "updated": updated, "removed": removed}


def load_movement_context(db: Session, *, persist_places: bool = True) -> MovementContext:
    """Read movement events in place and, by default, store TRANSF places.

    Cow events are not rewritten. ``persist_places`` only upserts
    ``animal_dashboard_places``.
    """
    events = _load_movement_events(db)
    cts_by_etag = _cts_farm_by_etag(db)
    draft = replay_dashboard_places(events)
    history = _history_for_missing_left(db, events, draft)
    ctx = build_movement_context(events, cts_by_etag, history=history or None)
    if persist_places:
        _persist_places(db, ctx.places)
    return ctx


def sync_dashboard_places(db: Session) -> dict[str, int]:
    """Store physical places from TRANSF events already imported. Does not move events."""
    ctx = load_movement_context(db, persist_places=True)
    return {"places": len(ctx.places), "bcms_legs": len(ctx.legs)}
