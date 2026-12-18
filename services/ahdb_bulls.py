"""Fetch AHDB Holstein bull lists from the public breeding-dairy API.

Uses the same endpoint the tables page calls (not HTML scraping).
AHDB allows individual records to be downloaded for evaluating or comparing
animals; do not republish or commercially exploit the dataset.

https://breedingdairy.ahdb.org.uk/resources/data-usage-statement/
"""

from __future__ import annotations

import csv
import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from services.bull_upload import apply_upload_to_bulls, attach_custom_index, load_bull_upload
from services.custom_indexes import attach_custom_indexes, load_index_settings
from services.genetics_colours import BULL_COLOURS_KEY, load_colour_rules
from services.genetics_columns import BULL_COLUMNS_KEY, load_column_keys
from services.database import (
    AhdbBull,
    AppSetting,
    _clean_bull_name,
    _float_or_none,
    _int_or_none,
    _str_or_none,
)

CURRENT_BULLS_KEY = "genetics.current_bulls"
MAX_CURRENT_BULLS = 400

AHDB_BASE = "https://breedingdairy.ahdb.org.uk"
BULL_DATA_PATH = "/umbraco/api/bulldata/getbulldata"

REPORTS: dict[str, dict[str, str]] = {
    "genomic": {
        "table": "SAC_Bull_report_pli_Young_Bulls_Active_HOL",
        "label": "HOL bulls - Available genomic",
        "page": "/bull-and-cow-reports/tables?t=SAC_Bull_report_pli_Young_Bulls_Active_HOL",
        "filename": "HOL_bulls_available_genomic.csv",
    },
    "proven": {
        "table": "SAC_Bull_report_pli_Int_semen_available_HOL",
        "label": "HOL bulls - Available proven",
        "page": "/bull-and-cow-reports/tables?t=SAC_Bull_report_pli_Int_semen_available_HOL",
        "filename": "HOL_bulls_available_proven.csv",
    },
    "international": {
        "table": "SAC_Bull_report_pli_Int_HOL",
        "label": "HOL bulls - Top international",
        "page": "/bull-and-cow-reports/tables?t=SAC_Bull_report_pli_Int_HOL",
        "filename": "HOL_bulls_top_international.csv",
    },
}

STORED_TYPES = ("genomic", "proven")
SOURCE_PRIORITY = {"proven": 0, "international": 1, "genomic": 2}

_EXTRA_FIELDS: list[tuple[str, str]] = [
    ("bull_hbn_emn", "HBN"),
    ("bull_name_full", "Bull Name Full"),
    ("sire_name", "Sire Name"),
    ("grandsire_name", "MGS Name"),
    ("straicompany_ni", "Supplier NI"),
    ("straicompanyni", "Supplier NI"),
    ("webaddress", "Supplier URL"),
]

_USER_AGENT = "Thomasson-Dashboard/1.0 (AHDB bull list fetch for on-farm breeding)"


def clean_bull_name(name: str | None) -> str | None:
    """Drop AHDB haplotype / kappa-casein codes from the display name."""
    return _clean_bull_name(name)


class AhdbBullsError(Exception):
    """AHDB bull-list request failed."""


@dataclass(frozen=True)
class AhdbReport:
    key: str
    table: str
    label: str
    rows: list[dict[str, Any]]
    columns: list[tuple[str, str]]
    fetched_at: dt.datetime


def fetch_report(key: str, *, client: httpx.Client | None = None) -> AhdbReport:
    spec = REPORTS.get(key)
    if spec is None:
        raise AhdbBullsError(f"Unknown report {key!r}. Choose: {', '.join(REPORTS)}")

    owns_client = client is None
    if client is None:
        client = httpx.Client(
            base_url=AHDB_BASE,
            timeout=60.0,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
        )
    try:
        response = client.get(BULL_DATA_PATH, params={"strTableName": spec["table"]})
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPError as exc:
        raise AhdbBullsError(f"Failed to fetch {spec['label']}: {exc}") from exc
    finally:
        if owns_client:
            client.close()

    metadata = payload.get("metadata") or []
    data = payload.get("data") or []
    if not isinstance(data, list):
        raise AhdbBullsError(f"Unexpected payload for {spec['label']}")

    columns = _columns_from_metadata(metadata, data)
    return AhdbReport(
        key=key,
        table=spec["table"],
        label=spec["label"],
        rows=data,
        columns=columns,
        fetched_at=dt.datetime.now(dt.timezone.utc),
    )


def write_csv(report: AhdbReport, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [title for _, title in report.columns]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in report.rows:
            writer.writerow({title: _cell(row, name) for name, title in report.columns})
    return path


def fetch_and_write(
    out_dir: Path,
    *,
    keys: list[str] | None = None,
) -> list[tuple[AhdbReport, Path]]:
    written: list[tuple[AhdbReport, Path]] = []
    for report in fetch_reports(keys=keys):
        dest = out_dir / REPORTS[report.key]["filename"]
        write_csv(report, dest)
        written.append((report, dest))
    return written


def fetch_reports(*, keys: list[str] | None = None) -> list[AhdbReport]:
    chosen = keys or list(REPORTS)
    reports: list[AhdbReport] = []
    with httpx.Client(
        base_url=AHDB_BASE,
        timeout=60.0,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
    ) as client:
        for key in chosen:
            reports.append(fetch_report(key, client=client))
    return reports


def bull_from_row(list_type: str, row: dict[str, Any], fetched_at: dt.datetime) -> AhdbBull | None:
    hbn = _str_or_none(row.get("bull_hbn_emn"))
    if hbn is None:
        return None
    supplier_ni = _str_or_none(row.get("straicompany_ni")) or _str_or_none(
        row.get("straicompanyni")
    )
    return AhdbBull(
        list_type=list_type,
        hbn=hbn,
        rank=_int_or_none(row.get("rank")),
        bull_name=clean_bull_name(row.get("bull_name")),
        bull_name_full=_str_or_none(row.get("bull_name_full"))
        or _str_or_none(row.get("bull_name")),
        breed_code=_str_or_none(row.get("bull_breed_code")),
        pli=_float_or_none(row.get("pli")),
        pli_reliability=_float_or_none(row.get("plireliability")),
        milk_kg=_float_or_none(row.get("pta_milk_lac_all")),
        fat_kg=_float_or_none(row.get("pta_fat_lac_all")),
        protein_kg=_float_or_none(row.get("pta_protein_lac_all")),
        fat_pct=_float_or_none(row.get("pta_fat_perc_lac_all")),
        protein_pct=_float_or_none(row.get("pta_protein_perc_lac_all")),
        healthycow=_float_or_none(row.get("healthycow")),
        envirocow=_float_or_none(row.get("envirocow")),
        fertility_index=_float_or_none(row.get("fertiltiy_index")),
        calf_survival=_float_or_none(row.get("calfsurvival")),
        lifespan_days=_float_or_none(row.get("lifespanindays")),
        scc=_float_or_none(row.get("pta_scc")),
        mastitis=_float_or_none(row.get("mastitis")),
        lameness=_float_or_none(row.get("lameness")),
        digital_dermatitis=_float_or_none(row.get("digitaldermatitis")),
        gestation_length=_float_or_none(row.get("gestationlength")),
        dairy_carcass_index=_float_or_none(row.get("dairycarcassindex")),
        maintenance=_float_or_none(row.get("efficiency")),
        feed_advantage=_float_or_none(row.get("feedadvantage")),
        direct_ce=_float_or_none(row.get("direct_ce")),
        maternal_ce=_float_or_none(row.get("maternal_ce")),
        tb_advantage=_float_or_none(row.get("tbadvantage")),
        legs=_float_or_none(row.get("sbv_fandl")),
        udder=_float_or_none(row.get("sbv_mam")),
        type_merit=_float_or_none(row.get("sbv_tm")),
        supplier_gb=_str_or_none(row.get("straicompany")),
        supplier_ni=supplier_ni,
        genomic_indicator=_str_or_none(row.get("genomicindicator")),
        sexed_gb=_str_or_none(row.get("strsexed")),
        uk_proven=_str_or_none(row.get("uk_proven")),
        sire_name=_str_or_none(row.get("sire_name")),
        grandsire_name=_str_or_none(row.get("grandsire_name")),
        supplier_url=_str_or_none(row.get("webaddress")),
        fetched_at=fetched_at,
    )


def stored_list_type(source_key: str) -> str:
    return "proven" if source_key == "international" else source_key


def _snapshot_bull(bull: AhdbBull) -> AhdbBull:
    values = {
        column.name: getattr(bull, column.name)
        for column in AhdbBull.__table__.columns
        if column.name != "id"
    }
    return AhdbBull(**values)


def _rank_sort_key(
    value: float | None,
    name: str | None,
    hbn: str | None,
) -> tuple[float, str, str]:
    """Higher figure first. A missing figure sorts last. Ties break by name, then HBN."""
    return (
        -(value if value is not None else float("-inf")),
        name or "",
        hbn or "",
    )


def _recalculate_ranks(bulls: list[AhdbBull]) -> None:
    ordered = sorted(
        bulls,
        key=lambda item: _rank_sort_key(item.pli, item.bull_name, item.hbn),
    )
    for index, bull in enumerate(ordered, start=1):
        bull.rank = index


def _attach_figure_ranks(
    rows: list[tuple[AhdbBull, dict[str, Any]]],
    figure_key: str,
    rank_key: str,
) -> None:
    """Number every bull. A missing figure is last. Ties break by name, then HBN."""
    ordered = sorted(
        rows,
        key=lambda pair: _rank_sort_key(
            pair[1].get(figure_key),
            pair[0].bull_name,
            pair[0].hbn,
        ),
    )
    for index, (_bull, item) in enumerate(ordered, start=1):
        item[rank_key] = index


def _attach_search_ranks(rows: list[tuple[AhdbBull, dict[str, Any]]]) -> None:
    """Rank £PLI and Custom Index on the full list, not the stored AHDB or upload rank."""
    _attach_figure_ranks(rows, "pli", "rank")
    _attach_figure_ranks(rows, "custom_index", "ci_rank")


def import_reports(db: Session, reports: list[AhdbReport]) -> dict[str, Any]:
    affected = {stored_list_type(report.key) for report in reports}
    by_hbn: dict[str, tuple[int, AhdbBull]] = {}
    if affected != set(STORED_TYPES):
        for existing in db.scalars(select(AhdbBull)).all():
            if existing.list_type in affected:
                continue
            by_hbn[existing.hbn] = (10, _snapshot_bull(existing))

    skipped = 0
    for report in reports:
        stored = stored_list_type(report.key)
        priority = SOURCE_PRIORITY.get(report.key, 9)
        fetched_at = report.fetched_at.replace(tzinfo=None)
        for row in report.rows:
            bull = bull_from_row(stored, row, fetched_at)
            if bull is None:
                skipped += 1
                continue
            current = by_hbn.get(bull.hbn)
            if current is None or priority < current[0]:
                by_hbn[bull.hbn] = (priority, bull)
                continue
            if priority == current[0] and (bull.pli or float("-inf")) > (
                current[1].pli or float("-inf")
            ):
                by_hbn[bull.hbn] = (priority, bull)

    bulls = [item[1] for item in by_hbn.values()]
    _recalculate_ranks(bulls)
    db.query(AhdbBull).delete()
    for bull in bulls:
        db.add(bull)
    db.flush()
    upload_added = apply_upload_to_bulls(db)
    db.commit()
    return {
        "rows_imported": len(bulls) + upload_added,
        "rows_skipped": skipped,
        "upload_kept": upload_added,
    }


def refresh_bulls(db: Session, *, keys: list[str] | None = None) -> dict[str, Any]:
    reports = fetch_reports(keys=keys)
    result = import_reports(db, reports)
    listed = list_bulls(db)
    result.update(listed)
    return result


def load_current_bulls(db: Session) -> list[str]:
    row = db.scalar(select(AppSetting).where(AppSetting.key == CURRENT_BULLS_KEY))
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


def _store_current_bulls(db: Session, hbns: list[str]) -> None:
    payload = json.dumps(hbns)
    row = db.scalar(select(AppSetting).where(AppSetting.key == CURRENT_BULLS_KEY))
    if row is None:
        db.add(AppSetting(key=CURRENT_BULLS_KEY, value=payload))
    else:
        row.value = payload
    db.flush()


def current_bulls_for_list(db: Session, known: set[str]) -> list[str]:
    """Keep herd book numbers that are still on the AHDB list."""
    saved = load_current_bulls(db)
    if not known:
        return saved
    kept = [hbn for hbn in saved if hbn in known]
    if kept != saved:
        _store_current_bulls(db, kept)
    return kept


def update_current_bulls(db: Session, add: Any, remove: Any) -> list[str]:
    """Add ticked bulls, or take ticked bulls out. Never rebuild the group from one page."""
    known = {hbn for hbn in db.scalars(select(AhdbBull.hbn)) if hbn}
    saved = load_current_bulls(db)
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
        if len(saved) >= MAX_CURRENT_BULLS:
            break
        saved.append(hbn)
        have.add(hbn)
    _store_current_bulls(db, saved)
    return saved


def list_bulls(db: Session) -> dict[str, Any]:
    settings = load_index_settings(db)
    upload = load_bull_upload(db)
    indexes = upload.get("indexes") or {}
    rows = list(db.scalars(select(AhdbBull).order_by(AhdbBull.rank, AhdbBull.bull_name)).all())
    counts = {
        key: db.scalar(
            select(func.count()).select_from(AhdbBull).where(AhdbBull.list_type == key)
        )
        or 0
        for key in STORED_TYPES
    }
    fetched_at = db.scalar(select(func.max(AhdbBull.fetched_at)))
    payload_rows = []
    paired: list[tuple[AhdbBull, dict[str, Any]]] = []
    for row in rows:
        item = attach_custom_indexes(row.to_dict(), settings)
        attach_custom_index(item, indexes)
        paired.append((row, item))
        payload_rows.append(item)
    _attach_search_ranks(paired)
    return {
        "rows": payload_rows,
        "count": len(rows),
        "counts": counts,
        "fetched_at": fetched_at.isoformat() if fetched_at else None,
        "index_settings": settings,
        "colour_rules": load_colour_rules(db, BULL_COLOURS_KEY),
        "column_keys": load_column_keys(db, BULL_COLUMNS_KEY),
        "current_bulls": current_bulls_for_list(db, {row.hbn for row in rows if row.hbn}),
        "bull_upload": {
            "filename": upload.get("filename") or "",
            "uploaded_at": upload.get("uploaded_at"),
            "indexes": len(indexes),
            "extras": len(upload.get("extras") or {}),
        },
    }


def ensure_imported(db: Session) -> dict[str, Any]:
    missing_stored = [
        key
        for key in STORED_TYPES
        if not (
            db.scalar(
                select(func.count()).select_from(AhdbBull).where(AhdbBull.list_type == key)
            )
            or 0
        )
    ]
    if not missing_stored:
        return list_bulls(db)
    keys: list[str] = []
    if "genomic" in missing_stored:
        keys.append("genomic")
    if "proven" in missing_stored:
        keys.extend(["proven", "international"])
    return refresh_bulls(db, keys=keys)


def _columns_from_metadata(
    metadata: list[dict[str, Any]],
    rows: list[dict[str, Any]],
) -> list[tuple[str, str]]:
    columns: list[tuple[str, str]] = []
    seen_titles: set[str] = set()
    for item in metadata:
        name = str(item.get("name") or "").strip()
        title = str(item.get("title") or name).replace("\xa0", " ").strip()
        if not name:
            continue
        columns.append((name, title))
        seen_titles.add(title)

    sample_keys = set(rows[0].keys()) if rows else set()
    used_names = {name for name, _ in columns}
    for name, title in _EXTRA_FIELDS:
        if name in used_names or name not in sample_keys or title in seen_titles:
            continue
        columns.append((name, title))
        seen_titles.add(title)
    return columns


def _cell(row: dict[str, Any], name: str) -> Any:
    value = row.get(name)
    if isinstance(value, str):
        return value.strip()
    return value
