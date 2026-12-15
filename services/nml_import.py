"""Import NML milk-quality PDFs from Outlook into nml_milk_results."""

from __future__ import annotations

import datetime as dt
import gc
import logging
import os
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import select

from services.database import NmlMilkResult, get_session
from services.nml_email import NML_LOOKBACK_DAYS, NmlPdfEmailService
from services.nml_pdf import normalize_sample_id, parse_nml_pdf

logger = logging.getLogger(__name__)

DATE_WINDOW_DAYS = 1
_SAMPLE_FIELDS = (
    "butterfat_pct",
    "protein_pct",
    "scc",
    "bactoscan",
    "fpd",
    "antibiotic_pass",
    "urea_pct",
)
_META_FIELDS = ("farm", "milk_buyer", "report_month", "report_date")


def nml_is_configured() -> bool:
    local = (os.environ.get("LOCAL_NML_DIR") or "").strip()
    mailbox = (os.environ.get("OUTLOOK_MAILBOX") or "").strip()
    return bool(local) or bool(mailbox)


def format_nml_summary(result: dict[str, Any]) -> str:
    return (
        f"NML: {result.get('files_processed', 0)} report(s), "
        f"{result.get('rows_linked', result.get('rows_updated', 0))} linked to collections, "
        f"{result.get('rows_inserted', 0)} unmatched, "
        f"{result.get('rows_updated', 0)} updated"
    )


def _iter_local_pdfs() -> list[dict[str, Any]]:
    folder = Path(os.environ.get("LOCAL_NML_DIR", "").strip())
    if not folder.is_dir():
        raise FileNotFoundError(f"LOCAL_NML_DIR not found: {folder}")
    sources: list[dict[str, Any]] = []
    for path in sorted(folder.rglob("*.pdf")):
        if path.name.startswith("~$"):
            continue
        sources.append(
            {
                "content": path.read_bytes(),
                "source_file": path.name,
                "message_id": None,
            }
        )
    return sources


def _known_message_ids() -> set[str]:
    with get_session() as session:
        rows = session.query(NmlMilkResult.source_message_id).distinct().all()
    return {row[0] for row in rows if row[0]}


def import_nml_results(
    *,
    full_history: bool = False,
    days: int | None = None,
    since: dt.date | dt.datetime | None = None,
    force: bool = False,
) -> dict[str, Any]:
    mailbox = (os.environ.get("OUTLOOK_MAILBOX") or "").strip()
    local_dir = (os.environ.get("LOCAL_NML_DIR") or "").strip()
    if force:
        if not mailbox:
            raise ValueError("Set OUTLOOK_MAILBOX to fetch NML emails.")
    elif not nml_is_configured():
        raise ValueError(
            "NML import is not configured. Set OUTLOOK_MAILBOX or LOCAL_NML_DIR."
        )

    if since is not None:
        if isinstance(since, dt.datetime):
            since_at = since if since.tzinfo else since.replace(tzinfo=dt.timezone.utc)
        else:
            since_at = dt.datetime(since.year, since.month, since.day, tzinfo=dt.timezone.utc)
    elif days is not None and days > 0:
        since_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    elif full_history:
        since_at = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
    else:
        since_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=NML_LOOKBACK_DAYS)

    lookback = max(1, (dt.datetime.now(dt.timezone.utc) - since_at).days)
    fetch_top = min(2000, max(50, lookback * 8))

    if force or not local_dir:
        # Skip mail already stored. Fetch NML passes force=1 when a re-read is wanted.
        skip_ids: set[str] = set() if force else _known_message_ids()
        sources = NmlPdfEmailService().fetch_pdfs(
            since=since_at,
            skip_message_ids=skip_ids,
            top=fetch_top,
        )
    else:
        sources = _iter_local_pdfs()
    return _import_sources(sources)


def import_nml_pdf_paths(paths: list[Path]) -> dict[str, Any]:
    """Import already-downloaded NML PDFs (e.g. the daily emailed reports)."""
    sources = [
        {"content": path.read_bytes(), "source_file": path.name, "message_id": None}
        for path in paths
        if path.is_file() and path.suffix.lower() == ".pdf"
    ]
    return _import_sources(sources)


def _collect_payment_loads(
    payment_loads: list[dict[str, Any]],
    source: dict[str, Any],
    metadata: dict[str, Any],
    samples: list[dict[str, Any]],
) -> None:
    """Keep loads whose Payment column is Y. N rows are not payment loads."""
    producer_ref = (metadata.get("producer_ref") or "").strip()
    for sample in samples:
        if not sample.get("payment_selected"):
            continue
        payment_loads.append(
            {
                "producer_ref": producer_ref,
                "farm": metadata.get("farm"),
                "sample_date": sample["sample_date"],
                "sample_id": normalize_sample_id(sample["sample_id"]),
                "vat_order": sample.get("vat_order"),
                "butterfat_pct": sample.get("butterfat_pct"),
                "protein_pct": sample.get("protein_pct"),
                "scc": sample.get("scc"),
                "bactoscan": sample.get("bactoscan"),
                "urea_pct": sample.get("urea_pct"),
                "fpd": sample.get("fpd"),
                "antibiotic_pass": sample.get("antibiotic_pass"),
                "report_month": metadata.get("report_month"),
                "report_date": metadata.get("report_date"),
                "source_message_id": source.get("message_id"),
                "source_file": source.get("source_file"),
            }
        )


def _sample_key(producer_ref: str, sample_date: dt.date, sample_id: str) -> tuple[str, dt.date, str]:
    return (producer_ref, sample_date, normalize_sample_id(sample_id))


def _import_sources(sources: Iterable[dict[str, Any]]) -> dict[str, Any]:
    parsed_by_key: dict[tuple[str, dt.date, str], dict[str, Any]] = {}
    payment_loads: list[dict[str, Any]] = []
    files_processed = 0
    files_skipped = 0
    warnings: list[str] = []

    for source in sources:
        source_file = source.get("source_file") or "unknown"
        content = source.pop("content", None)
        result = source.pop("parsed", None)
        try:
            try:
                if result is None:
                    result = parse_nml_pdf(content)
            except Exception:
                files_skipped += 1
                warnings.append(f"{source_file}: could not read PDF")
                logger.exception("Failed to parse NML PDF %s", source_file)
                continue
            finally:
                content = None

            metadata = result["metadata"]
            producer_ref = (metadata.get("producer_ref") or "").strip()
            if not producer_ref or not result["samples"]:
                files_skipped += 1
                if not producer_ref:
                    warnings.append(f"{source_file}: no producer reference found")
                else:
                    warnings.append(f"{source_file}: no sample rows found")
                continue

            files_processed += 1
            if metadata.get("payment_report"):
                _collect_payment_loads(payment_loads, source, metadata, result["samples"])
            farm = metadata.get("farm")
            if farm is None:
                warnings.append(
                    f"{source_file}: unknown producer reference {producer_ref}"
                )
            for sample in result["samples"]:
                sample_id = normalize_sample_id(sample["sample_id"])
                key = _sample_key(producer_ref, sample["sample_date"], sample_id)
                record: dict[str, Any] = {
                    "producer_ref": producer_ref,
                    "sample_date": sample["sample_date"],
                    "sample_id": sample_id,
                    "farm": farm,
                    "milk_buyer": metadata.get("milk_buyer"),
                    "report_month": metadata.get("report_month"),
                    "report_date": metadata.get("report_date"),
                    "source": "nml",
                    "source_message_id": source.get("message_id"),
                    "source_file": source_file,
                }
                for field in _SAMPLE_FIELDS:
                    record[field] = sample.get(field)
                parsed_by_key[key] = record
        finally:
            content = None
            result = None
            gc.collect()

    with get_session() as session:
        inserted, updated, linked, merged = _upsert(session, parsed_by_key)
    if payment_loads:
        from services.nml_payments import save_payment_loads

        save_payment_loads(payment_loads)

    # The Collections page reads this save. The timed NML job finishes here.
    from services.nml_results import save_collections_table

    save_collections_table()

    return {
        "files_processed": files_processed,
        "files_skipped": files_skipped,
        "rows_inserted": inserted,
        "rows_updated": updated,
        "rows_linked": linked,
        "orphans_merged": merged,
        "rows_total": inserted + updated,
        "warnings": warnings,
        "imported_at": dt.datetime.now().isoformat(timespec="seconds"),
    }


def _has_volume(row: NmlMilkResult) -> bool:
    return row.litres_load is not None and float(row.litres_load) > 0


def _has_quality(row: NmlMilkResult) -> bool:
    return any(
        getattr(row, field) is not None
        for field in ("butterfat_pct", "protein_pct", "scc", "bactoscan", "fpd", "urea_pct")
    )


def _looks_like_placeholder_sample(sample_id: str | None) -> bool:
    text = (sample_id or "").strip().upper()
    return bool(text) and text[0] == "L" and text[1:].isdigit()


def _needs_sample_autofill(row: NmlMilkResult) -> bool:
    """True when volume exists but the worker left sample blank (or L1/L2 placeholder)."""
    if not _has_volume(row):
        return False
    if row.sample_missing:
        return True
    return _looks_like_placeholder_sample(row.sample_id)


def _has_manual_sample(row: NmlMilkResult) -> bool:
    """Worker-entered sample number — never overwritten by volume pairing."""
    return _has_volume(row) and not _needs_sample_autofill(row)


def _quality_fingerprint(row: NmlMilkResult) -> tuple[Any, ...]:
    return tuple(getattr(row, field) for field in _SAMPLE_FIELDS)


def _row_index(rows: list[NmlMilkResult]) -> dict[tuple[str, str], list[NmlMilkResult]]:
    index: dict[tuple[str, str], list[NmlMilkResult]] = {}
    for row in rows:
        key = (row.producer_ref, normalize_sample_id(row.sample_id))
        index.setdefault(key, []).append(row)
    return index


def _iter_index_rows(
    index: dict[tuple[str, str], list[NmlMilkResult]],
) -> list[NmlMilkResult]:
    return [row for rows in index.values() for row in list(rows)]


def _rekey_row(
    index: dict[tuple[str, str], list[NmlMilkResult]],
    row: NmlMilkResult,
    old_sample_id: str,
    new_sample_id: str,
) -> None:
    old_key = (row.producer_ref, normalize_sample_id(old_sample_id))
    new_key = (row.producer_ref, normalize_sample_id(new_sample_id))
    if old_key == new_key:
        return
    bucket = index.get(old_key) or []
    index[old_key] = [item for item in bucket if item is not row]
    if not index[old_key]:
        index.pop(old_key, None)
    index.setdefault(new_key, []).append(row)


def _sample_sort_key(value: str) -> tuple[int, int | str]:
    key = normalize_sample_id(value) or "0"
    try:
        return (0, int(key))
    except ValueError:
        return (1, key)


def _pair_samples_to_loads_by_volume(
    volumes: list[float],
    samples: list[str],
) -> list[str] | None:
    """Lowest sample number → highest volume. None unless counts match (all-or-nothing)."""
    if not volumes or len(volumes) != len(samples):
        return None
    ranked_samples = sorted(samples, key=_sample_sort_key)
    load_order = sorted(range(len(volumes)), key=lambda i: (-volumes[i], i))
    assigned = [""] * len(volumes)
    for rank, load_idx in enumerate(load_order):
        assigned[load_idx] = ranked_samples[rank]
    return assigned


def _best_collection(
    index: dict[tuple[str, str], list[NmlMilkResult]],
    *,
    producer_ref: str,
    sample_date: dt.date,
    sample_id: str,
    exclude: NmlMilkResult | None = None,
) -> NmlMilkResult | None:
    """Match exact sample number to a collection whose sold date is within ±1 day."""
    key = (producer_ref, normalize_sample_id(sample_id))
    candidates: list[NmlMilkResult] = []
    for row in index.get(key, []):
        if exclude is not None and row is exclude:
            continue
        if row.sample_date is None:
            continue
        if abs((row.sample_date - sample_date).days) > DATE_WINDOW_DAYS:
            continue
        candidates.append(row)
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda row: (
            0 if _has_volume(row) else 1,
            abs((row.sample_date - sample_date).days),
            row.id or 0,
        ),
    )


def _orphan_record(orphan: NmlMilkResult) -> dict[str, Any]:
    record = {field: getattr(orphan, field) for field in (*_SAMPLE_FIELDS, *_META_FIELDS)}
    record["sample_id"] = orphan.sample_id
    record["source_message_id"] = orphan.source_message_id
    record["source_file"] = orphan.source_file
    return record


def _apply_quality(row: NmlMilkResult, record: dict[str, Any]) -> None:
    for field in _SAMPLE_FIELDS:
        value = record.get(field)
        if value is not None:
            setattr(row, field, value)
    for field in _META_FIELDS:
        value = record.get(field)
        if value is not None:
            setattr(row, field, value)
    if record.get("source_message_id"):
        row.source_message_id = record["source_message_id"]
    if record.get("source_file"):
        row.source_file = record["source_file"]
    row.quality_estimated = False
    if _has_volume(row):
        row.nml_matched = True
    row.imported_at = dt.datetime.now(dt.timezone.utc)


def _volume_holds_sample(
    index: dict[tuple[str, str], list[NmlMilkResult]],
    *,
    producer_ref: str,
    sample_date: dt.date | None,
    sample_id: str,
    exclude: NmlMilkResult,
) -> NmlMilkResult | None:
    if sample_date is None or not sample_id:
        return None
    for other in index.get((producer_ref, normalize_sample_id(sample_id))) or []:
        if other is exclude:
            continue
        if other.sample_date != sample_date:
            continue
        if _has_volume(other) and _has_manual_sample(other):
            return other
    return None


def _attach_quality_to_collection(
    index: dict[tuple[str, str], list[NmlMilkResult]],
    row: NmlMilkResult,
    record: dict[str, Any],
    *,
    session=None,
) -> bool:
    """Apply NML fields; adopt sample id only when the ticket was blank/placeholder.

    Manual sample numbers are never overwritten. Returns False if attach was skipped.
    """
    old_sample = row.sample_id
    new_sample = normalize_sample_id(record.get("sample_id") or old_sample)
    adopt_sample = bool(
        new_sample
        and (
            row.sample_missing
            or _looks_like_placeholder_sample(old_sample)
            or normalize_sample_id(old_sample) != new_sample
        )
    )
    # Never steal a sample id already held by a manually entered volume row.
    if adopt_sample and _volume_holds_sample(
        index,
        producer_ref=row.producer_ref,
        sample_date=row.sample_date,
        sample_id=new_sample,
        exclude=row,
    ):
        return False

    # Drop lab-only rows that own this sample id, and flush deletes before
    # updating — otherwise UNIQUE(producer_ref, sample_date, sample_id) fails.
    if session is not None and new_sample:
        key = (row.producer_ref, new_sample)
        deleted_any = False
        for other in list(index.get(key, [])):
            if other is row:
                continue
            if not _has_volume(other):
                _drop_orphan(session, index, other)
                deleted_any = True
        if deleted_any:
            session.flush()

    _apply_quality(row, record)
    if adopt_sample:
        row.sample_id = new_sample
        row.sample_missing = False
        _rekey_row(index, row, old_sample, new_sample)
    return True


def _drop_orphan(
    session,
    index: dict[tuple[str, str], list[NmlMilkResult]],
    orphan: NmlMilkResult,
) -> None:
    if _has_volume(orphan):
        return
    key = (orphan.producer_ref, normalize_sample_id(orphan.sample_id))
    session.delete(orphan)
    bucket = index.get(key) or []
    index[key] = [row for row in bucket if row is not orphan]
    if not index[key]:
        index.pop(key, None)


def _still_in_index(
    index: dict[tuple[str, str], list[NmlMilkResult]],
    orphan: NmlMilkResult,
) -> bool:
    key = (orphan.producer_ref, normalize_sample_id(orphan.sample_id))
    return orphan in (index.get(key) or [])


def _link_orphan_to_row(
    session,
    index: dict[tuple[str, str], list[NmlMilkResult]],
    orphan: NmlMilkResult,
    match: NmlMilkResult,
) -> bool:
    if match is None or match is orphan or not _has_volume(match):
        return False
    if not _attach_quality_to_collection(
        index, match, _orphan_record(orphan), session=session
    ):
        return False
    if _still_in_index(index, orphan):
        _drop_orphan(session, index, orphan)
    return True


def _merge_by_exact_sample(
    session,
    index: dict[tuple[str, str], list[NmlMilkResult]],
) -> int:
    merged = 0
    for orphan in [row for row in _iter_index_rows(index) if not _has_volume(row)]:
        if not _still_in_index(index, orphan):
            continue
        match = _best_collection(
            index,
            producer_ref=orphan.producer_ref,
            sample_date=orphan.sample_date,
            sample_id=orphan.sample_id,
            exclude=orphan,
        )
        if match is None or not _has_volume(match):
            continue
        # Exact sample match may update a manual ticket; do not require autofill.
        if _link_orphan_to_row(session, index, orphan, match):
            merged += 1
    return merged


def _merge_by_quality_fingerprint(
    session,
    index: dict[tuple[str, str], list[NmlMilkResult]],
) -> int:
    """Repair half-merges: blank volume already has this orphan's quality values."""
    merged = 0
    for orphan in [row for row in _iter_index_rows(index) if not _has_volume(row)]:
        if not _still_in_index(index, orphan) or not _has_quality(orphan):
            continue
        fingerprint = _quality_fingerprint(orphan)
        if all(value is None for value in fingerprint):
            continue
        candidates = [
            row
            for row in _iter_index_rows(index)
            if row is not orphan
            and _needs_sample_autofill(row)
            and row.producer_ref == orphan.producer_ref
            and row.sample_date == orphan.sample_date
            and _has_quality(row)
            and _quality_fingerprint(row) == fingerprint
        ]
        if len(candidates) != 1:
            continue
        if _link_orphan_to_row(session, index, orphan, candidates[0]):
            merged += 1
    return merged


def _collection_day(row: NmlMilkResult) -> dt.date | None:
    """Date Collections shows: the Müller payment day, or the load day."""
    payment = getattr(row, "payment_date", None)
    if payment is not None:
        return payment
    return row.sample_date


def _visible_sample_key(row: NmlMilkResult) -> str:
    if getattr(row, "sample_missing", False):
        return ""
    shown = str(getattr(row, "shown_sample_id", None) or "").strip()
    if shown:
        return normalize_sample_id(shown)
    return normalize_sample_id(row.sample_id)


def _quality_slot_free(
    index: dict[tuple[str, str], list[NmlMilkResult]],
    row: NmlMilkResult,
    sample_id: str,
) -> bool:
    target = normalize_sample_id(sample_id)
    if not target or row.sample_date is None or not row.producer_ref:
        return False
    for other in index.get((row.producer_ref, target), []) or []:
        if other is row or not _still_in_index(index, other):
            continue
        if other.sample_date == row.sample_date:
            return False
    return True


def _adopt_plain_sample(
    index: dict[tuple[str, str], list[NmlMilkResult]],
    load: NmlMilkResult,
    plain_sample: str,
) -> None:
    """Store the lab sample on a repeated-sample ticket once that lab row is gone.

    A second load is saved as ``84#4`` so the unique key still allows the lab
    row to keep ``84``. After the lab row is removed, the ticket can take ``84``.
    """
    plain = normalize_sample_id(plain_sample)
    stored = str(load.sample_id or "")
    if not plain or not plain.isdigit() or "#" not in stored:
        return
    if _visible_sample_key(load) != plain:
        return
    if not _quality_slot_free(index, load, plain):
        return
    old = load.sample_id
    load.sample_id = plain
    load.shown_sample_id = None
    load.sample_missing = False
    _rekey_row(index, load, old, plain)


def _shown_quality(field: str, value: Any) -> Any:
    """Quality as Collections prints it. 4.384 and 4.381 are both 4.38."""
    if value is None or value == "":
        return None
    if field == "antibiotic_pass":
        return bool(value)
    number = float(value)
    if field in {"scc", "bactoscan", "fpd"}:
        return int(number + 0.5) if number >= 0 else int(number - 0.5)
    if field == "urea_pct":
        return round(number, 3)
    return round(number, 2)


def _quality_agrees(lab: NmlMilkResult, other: NmlMilkResult) -> bool:
    """True when every lab figure set on both rows matches on screen.

    A figure only the lab row has does not block the join. It is copied onto
    the litres row. Two different butterfats do not join.
    """
    shared = False
    for field in _SAMPLE_FIELDS:
        left = _shown_quality(field, getattr(lab, field))
        right = _shown_quality(field, getattr(other, field))
        if left is None or right is None:
            continue
        if left != right:
            return False
        shared = True
    return shared


def _fold_agreed_quality(
    session,
    index: dict[tuple[str, str], list[NmlMilkResult]],
    load: NmlMilkResult,
    orphan: NmlMilkResult,
) -> None:
    """Keep the litres row and drop the quality-only row.

    Litres and the weighbridge tick stay as they are. A red cross, where the
    ticket litres and the weighbridge do not match, is not turned green.
    """
    plain_sample = normalize_sample_id(orphan.sample_id)
    orphan_producer = orphan.producer_ref
    orphan_day = orphan.sample_date
    for field in _SAMPLE_FIELDS:
        if getattr(load, field) is None and getattr(orphan, field) is not None:
            setattr(load, field, getattr(orphan, field))
    if load.litres_weighbridge is None and orphan.litres_weighbridge is not None:
        load.litres_weighbridge = orphan.litres_weighbridge
        load.weighbridge_confirmed = bool(getattr(orphan, "weighbridge_confirmed", False))
    if load.temp_c is None and orphan.temp_c is not None:
        load.temp_c = orphan.temp_c
    confirmed = bool(getattr(load, "weighbridge_confirmed", False))
    bridge = load.litres_weighbridge
    litres = load.litres_load
    _drop_orphan(session, index, orphan)
    session.flush()
    load.litres_load = litres
    load.litres_weighbridge = bridge
    load.weighbridge_confirmed = confirmed
    if not getattr(orphan, "quality_estimated", False):
        load.quality_estimated = False
    if _has_volume(load) and _has_quality(load) and not getattr(load, "quality_estimated", False):
        load.nml_matched = True
    if plain_sample and load.producer_ref == orphan_producer and load.sample_date == orphan_day:
        _adopt_plain_sample(index, load, plain_sample)


def _merge_agreed_quality(
    session,
    index: dict[tuple[str, str], list[NmlMilkResult]],
) -> int:
    """Join one litres row and one quality-only row when the lab figures agree.

    Same farm, the date Collections shows, and the same sample number. Figures
    are compared as the table prints them. A quality-only row with no litres
    partner is left alone, so litres are never invented. Two loads that share
    one lab result are left alone as well.
    """
    merged = 0
    for orphan in [row for row in _iter_index_rows(index) if not _has_volume(row)]:
        if not _still_in_index(index, orphan) or not _has_quality(orphan):
            continue
        if getattr(orphan, "quality_estimated", False):
            continue
        sample = _visible_sample_key(orphan)
        day = _collection_day(orphan)
        farm = (orphan.farm or "").strip().upper()
        if not sample or day is None or not farm:
            continue
        partners = [
            row
            for row in _iter_index_rows(index)
            if row is not orphan
            and _still_in_index(index, row)
            and (row.farm or "").strip().upper() == farm
            and _collection_day(row) == day
            and _visible_sample_key(row) == sample
            and _quality_agrees(orphan, row)
        ]
        candidates = [
            row
            for row in partners
            if _has_volume(row) and not _needs_sample_autofill(row)
        ]
        other_labs = [row for row in partners if not _has_volume(row)]
        if len(candidates) != 1 or other_labs:
            continue
        _fold_agreed_quality(session, index, candidates[0], orphan)
        merged += 1
    return merged


def join_split_quality_rows() -> int:
    """Join every existing litres row with its quality-only twin, then commit.

    Idempotent. Not called on boot. A later import step that hits a duplicate
    sample cannot undo these joins, because they are already saved.
    """
    with get_session() as session:
        rows = list(session.scalars(select(NmlMilkResult)).all())
        joined = _merge_agreed_quality(session, _row_index(rows))
        session.flush()
    return joined


def _merge_by_volume_pairing(
    session,
    index: dict[tuple[str, str], list[NmlMilkResult]],
) -> int:
    """GAD rule: same farm/date, blank loads only, lowest sample → highest litres."""
    from collections import defaultdict

    by_day: dict[tuple[str, dt.date], list[NmlMilkResult]] = defaultdict(list)
    for row in _iter_index_rows(index):
        if row.producer_ref and row.sample_date is not None:
            by_day[(row.producer_ref, row.sample_date)].append(row)

    merged = 0
    for (_producer_ref, _day), rows in by_day.items():
        blanks = [row for row in rows if _needs_sample_autofill(row)]
        if not blanks:
            continue
        used_samples = {
            normalize_sample_id(row.sample_id)
            for row in rows
            if _has_manual_sample(row)
        }
        available = [
            row
            for row in rows
            if not _has_volume(row)
            and normalize_sample_id(row.sample_id) not in used_samples
            and _still_in_index(index, row)
        ]
        assigned = _pair_samples_to_loads_by_volume(
            [float(row.litres_load or 0) for row in blanks],
            [row.sample_id for row in available],
        )
        if not assigned:
            continue
        orphan_by_sample = {
            normalize_sample_id(row.sample_id): row for row in available
        }
        for load, sample_id in zip(blanks, assigned):
            orphan = orphan_by_sample.get(normalize_sample_id(sample_id))
            if orphan is None or not _still_in_index(index, orphan):
                continue
            if _link_orphan_to_row(session, index, orphan, load):
                merged += 1
    return merged


def _merge_orphan_nml(
    session,
    index: dict[tuple[str, str], list[NmlMilkResult]],
) -> int:
    """Link lab-only NML rows onto farm collections.

    Order: exact sample number (manual wins) → fingerprint repair for a blank
    sample → litres row plus quality row when the lab figures agree → GAD
    volume pair. Volume pairing is all-or-nothing for blank loads on the same
    calendar day.
    """
    return (
        _merge_by_exact_sample(session, index)
        + _merge_by_quality_fingerprint(session, index)
        + _merge_agreed_quality(session, index)
        + _merge_by_volume_pairing(session, index)
    )


def rematch_orphan_nml_results() -> dict[str, int]:
    """Link existing lab-only NML rows onto unmatched farm volume tickets.

    Split litres and quality rows are saved on their own first. A duplicate
    sample in a later step rolls back only that step.
    """
    from sqlalchemy.exc import IntegrityError

    joined = join_split_quality_rows()
    with get_session() as session:
        try:
            rows = list(session.scalars(select(NmlMilkResult)).all())
            index = _row_index(rows)
            merged = (
                _merge_by_exact_sample(session, index)
                + _merge_by_quality_fingerprint(session, index)
                + _merge_by_volume_pairing(session, index)
            )
            session.flush()
        except IntegrityError:
            session.rollback()
            logger.exception("NML orphan rematch failed unique constraint; split rows already saved")
            merged = 0
    return {"orphans_merged": joined + merged}


def _upsert(
    session,
    parsed_by_key: dict[tuple[str, dt.date, str], dict[str, Any]],
) -> tuple[int, int, int, int]:
    existing_rows = list(session.scalars(select(NmlMilkResult)).all())
    index = _row_index(existing_rows)

    inserted = 0
    updated = 0
    linked = 0

    for record in parsed_by_key.values():
        producer_ref = record["producer_ref"]
        sample_date = record["sample_date"]
        sample_id = record["sample_id"]
        # Only link by exact sample number here. Blank tickets are filled later
        # by volume pairing so we never half-assign one sample at a time.
        row = _best_collection(
            index,
            producer_ref=producer_ref,
            sample_date=sample_date,
            sample_id=sample_id,
        )
        if row is None:
            new_row = NmlMilkResult(**record)
            session.add(new_row)
            index.setdefault((producer_ref, normalize_sample_id(sample_id)), []).append(new_row)
            inserted += 1
            continue
        if _attach_quality_to_collection(index, row, record, session=session):
            updated += 1
            if row.nml_matched:
                linked += 1
        key = (producer_ref, normalize_sample_id(sample_id))
        for other in list(index.get(key, [])):
            if other is row or other.sample_date is None:
                continue
            if abs((other.sample_date - sample_date).days) > DATE_WINDOW_DAYS:
                continue
            if not _has_volume(other):
                _drop_orphan(session, index, other)

    session.flush()
    merged = _merge_orphan_nml(session, index)
    from services.nml_manual import join_lab_and_weighbridge_rows

    join_lab_and_weighbridge_rows(session)
    session.commit()
    return (inserted, updated, linked, merged)
