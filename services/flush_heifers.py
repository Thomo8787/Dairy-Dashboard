"""Saved Flush Heifers list, and planned flush cards made from it."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from services.database import AppSetting, EmbryoBatch, GenomicResult
from services.embryos import _dam_hbn, _dam_hbn_index, _grades_recorded, _parse_date

FLUSH_HEIFERS_KEY = "genetics.flush_heifers"
MAX_FLUSH_HEIFERS = 400


def load_flush_heifers(db: Session) -> list[str]:
    row = db.scalar(select(AppSetting).where(AppSetting.key == FLUSH_HEIFERS_KEY))
    if row is None or not (row.value or "").strip():
        return []
    try:
        parsed = json.loads(row.value)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    found: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        hbn = str(item or "").strip()
        if hbn and hbn not in seen:
            seen.add(hbn)
            found.append(hbn)
    return found


def _store_flush_heifers(db: Session, hbns: list[str]) -> None:
    payload = json.dumps(hbns)
    row = db.scalar(select(AppSetting).where(AppSetting.key == FLUSH_HEIFERS_KEY))
    if row is None:
        db.add(AppSetting(key=FLUSH_HEIFERS_KEY, value=payload))
    else:
        row.value = payload
    db.flush()


def flush_heifers_for_list(db: Session, known: set[str]) -> list[str]:
    """Keep herd book numbers that are still on the Females list."""
    saved = load_flush_heifers(db)
    if not known:
        return saved
    kept = [hbn for hbn in saved if hbn in known]
    if kept != saved:
        _store_flush_heifers(db, kept)
    return kept


def update_flush_heifers(db: Session, add: Any, remove: Any) -> list[str]:
    """Add ticked heifers, or take ticked heifers out. Never rebuild the group from one page."""
    known = {hbn for hbn in db.scalars(select(GenomicResult.hbn)) if hbn}
    saved = load_flush_heifers(db)
    if known:
        saved = [hbn for hbn in saved if hbn in known]
    remove_set = {
        str(item or "").strip()
        for item in (remove or [])
        if str(item or "").strip()
    }
    saved = [hbn for hbn in saved if hbn not in remove_set]
    have = set(saved)
    for item in add or []:
        hbn = str(item or "").strip()
        if not hbn or hbn in have:
            continue
        if known and hbn not in known:
            continue
        if len(saved) >= MAX_FLUSH_HEIFERS:
            break
        saved.append(hbn)
        have.add(hbn)
    _store_flush_heifers(db, saved)
    return saved


def _dam_label(row: GenomicResult) -> str:
    visual = str(row.visual_id or "").strip()
    if visual.endswith(".0"):
        visual = visual[:-2]
    if visual:
        return visual
    eartag = str(row.eartag or "").strip()
    if eartag:
        return eartag
    name = str(row.animal_name or "").strip()
    if name:
        return name
    return str(row.hbn or "").strip()


def upcoming_flush_hbns(session: Session) -> set[str]:
    """Herd book numbers of heifers that still have a planned flush card."""
    dam_hbns = _dam_hbn_index(session)
    found: set[str] = set()
    batches = session.scalars(
        select(EmbryoBatch)
        .options(selectinload(EmbryoBatch.implants))
        .where(EmbryoBatch.kind == "flush")
    ).all()
    for batch in batches:
        if _grades_recorded(batch) or batch.implants:
            continue
        hbn = _dam_hbn(dam_hbns, batch.dam)
        if hbn:
            found.add(hbn)
    return found


def create_flush_cards(session: Session, hbns: Any, flush_date: Any) -> int:
    """Create one planned flush card per ticked heifer. Sires are added later on the card."""
    wanted: list[str] = []
    seen: set[str] = set()
    for item in hbns or []:
        hbn = str(item or "").strip()
        if hbn and hbn not in seen:
            seen.add(hbn)
            wanted.append(hbn)
    if not wanted:
        raise ValueError("Tick the heifers to flush.")
    on_date = _parse_date(flush_date, "the flush date")
    saved = set(load_flush_heifers(session))
    rows = {
        row.hbn: row
        for row in session.scalars(select(GenomicResult).where(GenomicResult.hbn.in_(wanted))).all()
        if row.hbn
    }
    created = 0
    for hbn in wanted:
        if hbn not in saved:
            raise ValueError("Those heifers are not on the Flush Heifers list.")
        genomic = rows.get(hbn)
        if genomic is None:
            raise ValueError("That heifer is not on the Females list.")
        dam = _dam_label(genomic)
        if not dam:
            raise ValueError("That heifer has no ID to put on a flush card.")
        session.add(
            EmbryoBatch(
                kind="flush",
                dam=dam,
                sire_1="",
                sire_2=None,
                sire_1_hbn=None,
                sire_2_hbn=None,
                event_date=on_date,
                frozen_grade_1=0,
                frozen_grade_2=0,
                freeze_confirmed=False,
            )
        )
        created += 1
    session.flush()
    return created
