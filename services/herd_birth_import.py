"""Import birth records from DCEXPORT CMBORN / GADBORN CSV files."""

from __future__ import annotations

import datetime as dt
import gc
import io
import logging
from typing import Any

import pandas as pd
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from services.database import HerdBirth
from services.duplicate_ear_tag_issues import (
    clear_shared_birth_ear_tags,
    replace_shared_birth_ear_tags,
)
from services.herd_onedrive import (
    KIND_BIRTHS,
    download_dcexport_file,
    files_for_kind,
    herd_import_configured,
)
from services.herd_import_utils import (
    FP_BIRTHS,
    SHARED_HERD_SOURCE_FARM,
    SHARED_HERD_SPLIT_FARMS,
    bulk_insert_dataframe,
    birth_category_series,
    dedupe_birth_rows,
    drop_unnamed_columns,
    fiscal_year_from_dates,
    parse_date_series,
    remove_invalid_id_rows,
    shared_source_fingerprints_match,
    split_dataframe_by_bname,
    source_fingerprint,
    store_split_source_fingerprints,
)

logger = logging.getLogger(__name__)

_BIRTH_ENCODING = "windows-1252"
_BIRTH_REQUIRED_COLUMNS = ("ID", "ETAG", "BDAT", "CBRD", "GNDR")
# BRTHW is birth weight in kilograms. It sits between GNDR and DREG. Older files omit it.
_BIRTH_WEIGHT_COLUMN = "BRTHW"
# COLBX is colostrum quality on ALHBORN. Other birth files omit it.
_BIRTH_COLBX_COLUMN = "COLBX"
# EASE is DairyComp calving ease, score 1 to 5. Older files omit it.
_BIRTH_EASE_COLUMN = "EASE"
# DID is the dam id, DREG the dam eartag, SID the sire id. Older files omit them.
_BIRTH_PARENT_COLUMNS = ("DREG", "DID", "SID")
_BIRTH_HEADER_NAMES = {
    "ID": "ID",
    "ETAG": "ETAG",
    "BDAT": "BDAT",
    "CBRD": "CBRD",
    "GNDR": "GNDR",
    "BRTHW": "BRTHW",
    "COLBX": "COLBX",
    "EASE": "EASE",
    "CALVING EASE": "EASE",
    "CALVINGEASE": "EASE",
    "CBRDE": "EASE",
    "DREG": "DREG",
    "DID": "DID",
    "SID": "SID",
    "BNAME": "BNAME",
    "BARN NAME": "BNAME",
    "BARNNAME": "BNAME",
    "FARM": "Farm",
}
# DairyComp leaves a blank id as empty or 0. "nan" is what pandas writes for a blank cell.
_BLANK_PARENT = {"", "NAN", "NONE", "<NA>", "NAT", "NULL", "0"}
# Bump when birth parsing changes so Update herd files re-reads a file it already stored.
# ease-v1 keeps EASE from the BORN file as well as COLBX, BRTHW, DREG, DID, and SID.
# shared-etag-v1 stores every animal id that shares a farm and ear tag, including
# a later birth row that import still drops from herd_births.
_BIRTHS_SPLITTER = "bname-dam-brthw-colbx-ease-shared-etag-v1"


def _normalize_birth_columns(df: pd.DataFrame) -> pd.DataFrame:
    rename: dict[Any, str] = {}
    used: set[str] = set()
    for col in df.columns:
        key = str(col).strip().lstrip("\ufeff").upper()
        target = _BIRTH_HEADER_NAMES.get(key)
        if target is None or target in used:
            continue
        rename[col] = target
        used.add(target)
    if not rename:
        return df
    return df.rename(columns=rename)


def _clean_parent_series(series: pd.Series) -> pd.Series:
    text = series.astype("string").str.strip()
    whole = text.str.match(r"^\d+\.0$", na=False)
    text = text.where(~whole, text.str.replace(r"\.0$", "", regex=True))
    blank = text.isna() | text.str.upper().isin(_BLANK_PARENT)
    return text.mask(blank, pd.NA)


def _normalize_birth_id(series: pd.Series) -> pd.Series:
    """Keep a whole-number id when a blank cell made pandas read the column as float."""
    text = series.astype("string").str.strip()
    whole = text.str.match(r"^\d+\.0$", na=False)
    return text.where(~whole, text.str.replace(r"\.0$", "", regex=True))


_EMPTY_CELL = {"", "NAN", "NONE", "<NA>", "NAT", "NULL"}


def _blank_cells(series: pd.Series) -> pd.Series:
    text = series.astype("string").str.strip()
    return series.isna() | text.isna() | text.str.upper().isin(_EMPTY_CELL)


def _drop_fully_blank_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Skip a row with no birth data. The file farm is already stamped and does not count."""
    columns = [col for col in df.columns if col != "Farm"]
    if df.empty or not columns:
        return df
    blank = _blank_cells(df[columns[0]])
    for col in columns[1:]:
        blank = blank & _blank_cells(df[col])
    if not bool(blank.any()):
        return df
    return df.loc[~blank].copy()


_BIRTH_VALUE_FIELDS = (
    "cow_id",
    "etag",
    "bdat",
    "cbrd",
    "gndr",
    "birth_weight_kg",
    "colbx",
    "ease",
    "dam_etag",
    "dam_id",
    "sire_id",
)


def _value_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _record_is_blank(row: dict[str, Any]) -> bool:
    return all(_value_missing(row.get(field)) for field in _BIRTH_VALUE_FIELDS)


def _prepare_birth_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    df = _normalize_birth_columns(drop_unnamed_columns(df))

    missing = [col for col in _BIRTH_REQUIRED_COLUMNS if col not in df.columns]
    if missing:
        raise ValueError(f"Missing required columns in birth data: {missing}")

    str_cols = df.select_dtypes(include="object").columns.tolist()
    if str_cols:
        df[str_cols] = (
            df[str_cols]
            .astype(str)
            .apply(lambda col: col.str.replace(r"[\s\xa0\t\r\n]+", " ", regex=True))
            .apply(lambda col: col.str.strip())
        )

    df["ID"] = _normalize_birth_id(df["ID"])
    df = _drop_fully_blank_rows(df)

    for col in _BIRTH_PARENT_COLUMNS:
        if col not in df.columns:
            continue
        df[col] = _clean_parent_series(df[col])
    if _BIRTH_WEIGHT_COLUMN in df.columns:
        df[_BIRTH_WEIGHT_COLUMN] = pd.to_numeric(df[_BIRTH_WEIGHT_COLUMN], errors="coerce")
    if _BIRTH_COLBX_COLUMN in df.columns:
        df[_BIRTH_COLBX_COLUMN] = pd.to_numeric(df[_BIRTH_COLBX_COLUMN], errors="coerce")
    if _BIRTH_EASE_COLUMN in df.columns:
        df[_BIRTH_EASE_COLUMN] = pd.to_numeric(df[_BIRTH_EASE_COLUMN], errors="coerce")
    weight = [_BIRTH_WEIGHT_COLUMN] if _BIRTH_WEIGHT_COLUMN in df.columns else []
    colbx = [_BIRTH_COLBX_COLUMN] if _BIRTH_COLBX_COLUMN in df.columns else []
    ease = [_BIRTH_EASE_COLUMN] if _BIRTH_EASE_COLUMN in df.columns else []
    keep = (
        list(_BIRTH_REQUIRED_COLUMNS)
        + weight
        + colbx
        + ease
        + [col for col in _BIRTH_PARENT_COLUMNS if col in df.columns]
        + ["Farm"]
    )
    df = df[[col for col in keep if col in df.columns]].copy()
    df = remove_invalid_id_rows(df)

    bdat_as_str = df["BDAT"].astype(str).str.strip()
    valid_bdat = bdat_as_str.str.contains(r"[/-]", regex=True, na=False)
    df = df[valid_bdat].copy()

    df["BDAT"] = parse_date_series(df["BDAT"])
    df["Fiscal Year"] = fiscal_year_from_dates(df["BDAT"])
    df["CBRD"] = pd.to_numeric(df["CBRD"], errors="coerce").astype("Int64")
    df["Category"] = birth_category_series(df["CBRD"], df["GNDR"])
    return df


def _clean_birth_dataframe(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    return dedupe_birth_rows(_prepare_birth_dataframe(df))


def _dataframe_to_mappings(df: pd.DataFrame, import_time: dt.datetime) -> list[dict[str, Any]]:
    # Bulk insert slices with iloc, which keeps the cleaned index (0, then 2000, ...).
    # A missing column used to be a Series indexed from 0. On a later batch pandas
    # aligned that into extra rows whose farm was null. COF has no BRTHW column.
    df = df.reset_index(drop=True)

    def empty() -> pd.Series:
        return pd.Series([None] * len(df), index=df.index, dtype="object")

    def series_str(col: str) -> pd.Series:
        if col not in df.columns:
            return empty()
        s = df[col].astype("string").str.strip()
        return s.where(s.notna() & (s != ""), None)

    def series_date(col: str) -> pd.Series:
        if col not in df.columns:
            return empty()
        return parse_date_series(df[col]).dt.date.replace({pd.NaT: None})

    def series_int(col: str) -> pd.Series:
        if col not in df.columns:
            return empty()
        return pd.to_numeric(df[col], errors="coerce").astype("Int64")

    def series_float(col: str) -> pd.Series:
        if col not in df.columns:
            return empty()
        return pd.to_numeric(df[col], errors="coerce")

    out = pd.DataFrame(
        {
            "cow_id": series_str("ID"),
            "etag": series_str("ETAG"),
            "bdat": series_date("BDAT"),
            "cbrd": series_int("CBRD"),
            "gndr": series_str("GNDR"),
            "category": series_str("Category"),
            "birth_weight_kg": series_float("BRTHW"),
            "colbx": series_float("COLBX"),
            "ease": series_float("EASE"),
            "dam_etag": series_str("DREG"),
            "dam_id": series_str("DID"),
            "sire_id": series_str("SID"),
            "farm": series_str("Farm"),
            "fiscal_year": series_int("Fiscal Year"),
            "import_timestamp": import_time,
        }
    )
    records = []
    for row in out.to_dict(orient="records"):
        # A float column turns a blank into NaN. The birth row stores that as empty.
        if _value_missing(row["birth_weight_kg"]):
            row["birth_weight_kg"] = None
        if _value_missing(row["colbx"]):
            row["colbx"] = None
        if _value_missing(row["ease"]):
            row["ease"] = None
        if _record_is_blank(row):
            continue
        records.append(row)
    return records


def _import_farm_file(
    db: Session, entry: dict[str, Any], farm: str, import_time: dt.datetime
) -> tuple[dict[str, int], int]:
    file_bytes = download_dcexport_file(entry)
    df = pd.read_csv(
        io.BytesIO(file_bytes),
        encoding=_BIRTH_ENCODING,
        dayfirst=True,
        on_bad_lines="skip",
    )
    del file_bytes

    parts = split_dataframe_by_bname(df, source_farm=farm)
    del df
    split_mode = len(parts) > 1
    rows_by_farm: dict[str, int] = {}
    duplicates_dropped = 0

    for target_farm, part in parts.items():
        part["Farm"] = target_farm
        prepared = _prepare_birth_dataframe(part)
        cleaned, dropped = dedupe_birth_rows(prepared)
        duplicates_dropped += dropped
        if cleaned.empty:
            rows_by_farm[target_farm] = 0
            continue
        db.execute(delete(HerdBirth).where(HerdBirth.farm == target_farm))
        bulk_insert_dataframe(db, HerdBirth, cleaned, _dataframe_to_mappings, import_time)
        replace_shared_birth_ear_tags(db, target_farm, prepared)
        rows_by_farm[target_farm] = len(cleaned)
        del cleaned
        del prepared

    total = sum(rows_by_farm.values())
    if split_mode and total > 0:
        for target_farm in SHARED_HERD_SPLIT_FARMS:
            if rows_by_farm.get(target_farm, 0) == 0:
                db.execute(delete(HerdBirth).where(HerdBirth.farm == target_farm))
                clear_shared_birth_ear_tags(db, target_farm)
                rows_by_farm.setdefault(target_farm, 0)

    gc.collect()
    return rows_by_farm, duplicates_dropped


def import_herd_births(db: Session, *, force: bool = True) -> dict[str, Any]:
    """Download CM / GAD birth CSVs and replace those farms' herd_births rows.

    When ``force=False``, each farm is checked independently against its stored
    OneDrive last-modified fingerprint. Unchanged farms are left alone.
    """
    if not herd_import_configured():
        raise ValueError(
            "Herd import is not configured. Set OneDrive Graph variables or LOCAL_HERD_EXPORT_DIR."
        )

    import_time = dt.datetime.now()
    sources: list[dict[str, str]] = []
    farms_imported: list[str] = []
    farms_skipped: list[str] = []
    empty_source_farms: list[str] = []
    failed: list[dict[str, str]] = []
    rows_imported = 0
    duplicate_rows_dropped = 0
    duplicate_rows_dropped_by_farm: dict[str, int] = {}

    entries = files_for_kind(KIND_BIRTHS)
    if not entries:
        logger.warning("No DCEXPORT *BORN.csv files found on OneDrive")
    for entry in entries:
        farm = entry["farm"]
        relative_path = entry["relative_path"]
        last_modified = entry.get("last_modified") or ""
        fingerprint = source_fingerprint(relative_path, last_modified, splitter=_BIRTHS_SPLITTER)
        sources.append(
            {
                "farm": farm,
                "source_file": relative_path,
                "last_modified": last_modified,
            }
        )

        if not force and last_modified and shared_source_fingerprints_match(
            db, FP_BIRTHS, fingerprint, farm
        ):
            skipped = (
                list(SHARED_HERD_SPLIT_FARMS)
                if farm == SHARED_HERD_SOURCE_FARM
                else [farm]
            )
            farms_skipped.extend(skipped)
            logger.info("Herd births %s unchanged; skipping", "+".join(skipped))
            continue

        try:
            rows_by_farm, dropped = _import_farm_file(db, entry, farm, import_time)
        except Exception as exc:
            logger.exception("Herd births import failed for %s (%s)", farm, relative_path)
            failed.append({"farm": farm, "source_file": relative_path, "error": str(exc)})
            db.rollback()
            continue

        rows = sum(rows_by_farm.values())
        if rows == 0:
            empty_source_farms.append(farm)
            logger.error(
                "Herd births %s file had 0 usable rows; leaving existing data",
                farm,
            )
            continue
        rows_imported += rows
        duplicate_rows_dropped += dropped
        imported_farms = list(rows_by_farm) or [farm]
        if dropped:
            for code, count in rows_by_farm.items():
                if count:
                    duplicate_rows_dropped_by_farm[code] = dropped
        store_split_source_fingerprints(db, FP_BIRTHS, fingerprint, imported_farms)
        farms_imported.extend(imported_farms)
        db.commit()
        logger.info(
            "Herd births imported %s",
            ", ".join(f"{code}={count}" for code, count in sorted(rows_by_farm.items())),
        )

    farm_counts = dict(
        db.execute(select(HerdBirth.farm, func.count()).group_by(HerdBirth.farm)).all()
    )
    latest_birth = db.scalar(select(func.max(HerdBirth.bdat)))
    source_files = [item["source_file"] for item in sources]
    all_skipped = bool(farms_skipped) and not farms_imported and not failed

    if all_skipped:
        return {
            "skipped": True,
            "reason": "source_unchanged",
            "rows_imported": sum(int(v) for v in farm_counts.values()),
            "duplicate_rows_dropped": 0,
            "duplicate_rows_dropped_by_farm": {},
            "farm_counts": farm_counts,
            "farms_imported": [],
            "farms_skipped": farms_skipped,
            "empty_source_farms": empty_source_farms,
            "failed": failed,
            "latest_birth_date": latest_birth.isoformat() if latest_birth else None,
            "imported_at": None,
            "source_files": source_files,
            "sources": sources,
        }

    return {
        "skipped": False,
        "rows_imported": rows_imported,
        "duplicate_rows_dropped": duplicate_rows_dropped,
        "duplicate_rows_dropped_by_farm": duplicate_rows_dropped_by_farm,
        "farm_counts": farm_counts,
        "farms_imported": farms_imported,
        "farms_skipped": farms_skipped,
        "empty_source_farms": empty_source_farms,
        "failed": failed,
        "latest_birth_date": latest_birth.isoformat() if latest_birth else None,
        "imported_at": import_time.isoformat(timespec="seconds"),
        "source_files": source_files,
        "sources": sources,
    }
