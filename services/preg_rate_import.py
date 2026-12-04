"""Import 21-day pregnancy rates from DairyComp *PREGRATE.CSV files.

ALHPREGRATE and BNKPREGRATE both sit in DCEXPORTALH. COF, SFR, and PRK
each have their own file in their own export folder. A file named only
PREGRATE is not imported.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import logging
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from services.database import HerdPregRate, HerdPregRateTotal
from services.herd_import_utils import (
    FP_PREG_RATES,
    load_source_fingerprint,
    source_fingerprint,
    store_source_fingerprint,
)
from services.herd_onedrive import (
    KIND_PREG_RATE,
    download_dcexport_file,
    files_for_kind,
    herd_import_configured,
)

logger = logging.getLogger(__name__)

# v2 stores the file's Total row. Bumping the processor re-reads an
# unchanged file so that row is saved.
_PROCESSOR = "preg-rate-v2"
_DATE_FORMATS = ("%d/%m/%y", "%d/%m/%Y")
_HEADER_FIELDS = {
    "DATE": "date",
    "BR ELIG": "breed_eligible",
    "BRED": "bred",
    "PG ELIG": "preg_eligible",
    "PREG": "pregnant",
    "ABORTS": "aborts",
}
_REQUIRED = (
    "date",
    "breed_eligible",
    "bred",
    "heat_detection_pct",
    "preg_eligible",
    "pregnant",
    "pregnancy_pct",
    "aborts",
)


def _parse_int(value: str) -> int | None:
    text = (value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if number != int(number):
        return int(round(number))
    return int(number)


def _parse_window_date(value: str) -> dt.date | None:
    text = " ".join((value or "").split())
    if not text or text.upper() == "TOTAL":
        return None
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _header_indexes(header: list[str]) -> dict[str, int]:
    indexes: dict[str, int] = {}
    pct_seen = 0
    for index, cell in enumerate(header):
        label = " ".join((cell or "").split()).upper()
        if not label:
            continue
        if label == "PCT":
            pct_seen += 1
            if pct_seen == 1:
                indexes["heat_detection_pct"] = index
            elif pct_seen == 2:
                indexes["pregnancy_pct"] = index
            continue
        field = _HEADER_FIELDS.get(label)
        if field and field not in indexes:
            indexes[field] = index
    return indexes


def _cell_value(cells: list[str], indexes: dict[str, int], name: str) -> str:
    pos = indexes[name]
    return cells[pos] if pos < len(cells) else ""


def _count_fields(cells: list[str], indexes: dict[str, int]) -> dict[str, int | None]:
    return {
        "breed_eligible": _parse_int(_cell_value(cells, indexes, "breed_eligible")),
        "bred": _parse_int(_cell_value(cells, indexes, "bred")),
        "heat_detection_pct": _parse_int(_cell_value(cells, indexes, "heat_detection_pct")),
        "preg_eligible": _parse_int(_cell_value(cells, indexes, "preg_eligible")),
        "pregnant": _parse_int(_cell_value(cells, indexes, "pregnant")),
        "pregnancy_pct": _parse_int(_cell_value(cells, indexes, "pregnancy_pct")),
        "aborts": _parse_int(_cell_value(cells, indexes, "aborts")),
    }


def _is_total_label(value: str) -> bool:
    return " ".join((value or "").split()).upper() == "TOTAL"


def parse_preg_rate_file(file_bytes: bytes) -> dict[str, Any]:
    """Parse one pregnancy-rate file.

    Cycle rows are the dated windows. The Total row is copied as DairyComp
    wrote it and is not treated as a window.
    """
    text = None
    for encoding in ("utf-8-sig", "windows-1252"):
        try:
            text = file_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = file_bytes.decode("utf-8", errors="replace")

    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration as exc:
        raise ValueError("Pregnancy rate file is empty") from exc

    indexes = _header_indexes(header)
    missing = [name for name in _REQUIRED if name not in indexes]
    if missing:
        raise ValueError(f"Missing required columns in pregnancy rate file: {missing}")

    rows: list[dict[str, Any]] = []
    seen: set[dt.date] = set()
    total: dict[str, int | None] | None = None
    for cells in reader:
        if not cells or not any(cell.strip() for cell in cells):
            continue
        date_text = cells[indexes["date"]] if indexes["date"] < len(cells) else ""
        if _is_total_label(date_text):
            total = _count_fields(cells, indexes)
            continue
        window_date = _parse_window_date(date_text)
        if window_date is None:
            continue

        row = {"window_date": window_date, **_count_fields(cells, indexes)}
        if window_date in seen:
            rows = [item for item in rows if item["window_date"] != window_date]
        seen.add(window_date)
        rows.append(row)
    rows.sort(key=lambda item: item["window_date"])
    return {"rows": rows, "total": total}


def parse_preg_rate_csv(file_bytes: bytes) -> list[dict[str, Any]]:
    """Cycle windows from one pregnancy-rate file. The Total row is not included."""
    return parse_preg_rate_file(file_bytes)["rows"]


def _import_farm_file(
    db: Session, entry: dict[str, Any], farm: str, import_time: dt.datetime
) -> int:
    file_bytes = download_dcexport_file(entry)
    parsed = parse_preg_rate_file(file_bytes)
    rows = parsed["rows"]
    if not rows:
        return 0
    db.execute(delete(HerdPregRate).where(HerdPregRate.farm == farm))
    db.execute(delete(HerdPregRateTotal).where(HerdPregRateTotal.farm == farm))
    db.bulk_insert_mappings(
        HerdPregRate,
        [
            {
                "farm": farm,
                "import_timestamp": import_time,
                **row,
            }
            for row in rows
        ],
    )
    total = parsed["total"]
    if total:
        db.add(
            HerdPregRateTotal(
                farm=farm,
                import_timestamp=import_time,
                **total,
            )
        )
    return len(rows)


def import_preg_rates(db: Session, *, force: bool = False) -> dict[str, Any]:
    """Replace each farm's 21-day windows from its own PREGRATE file."""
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

    entries = files_for_kind(KIND_PREG_RATE)
    if not entries:
        logger.warning("No DCEXPORT *PREGRATE.csv files found on OneDrive")

    for entry in entries:
        farm = entry["farm"]
        relative_path = entry["relative_path"]
        last_modified = entry.get("last_modified") or ""
        fingerprint = source_fingerprint(
            relative_path, last_modified, processor=_PROCESSOR
        )
        sources.append(
            {
                "farm": farm,
                "source_file": relative_path,
                "last_modified": last_modified,
            }
        )
        if (
            not force
            and last_modified
            and load_source_fingerprint(db, FP_PREG_RATES, farm) == fingerprint
        ):
            farms_skipped.append(farm)
            logger.info("Pregnancy rates %s unchanged; skipping", farm)
            continue

        try:
            rows = _import_farm_file(db, entry, farm, import_time)
        except Exception as exc:
            logger.exception("Pregnancy rate import failed for %s (%s)", farm, relative_path)
            failed.append({"farm": farm, "source_file": relative_path, "error": str(exc)})
            db.rollback()
            continue

        if rows == 0:
            empty_source_farms.append(farm)
            logger.error(
                "Pregnancy rates %s file had 0 usable rows; leaving existing data",
                farm,
            )
            continue

        rows_imported += rows
        store_source_fingerprint(db, FP_PREG_RATES, farm, fingerprint)
        farms_imported.append(farm)
        db.commit()
        logger.info("Pregnancy rates imported %s=%s", farm, rows)

    farm_counts = dict(
        db.execute(select(HerdPregRate.farm, func.count()).group_by(HerdPregRate.farm)).all()
    )
    all_skipped = bool(farms_skipped) and not farms_imported and not failed
    return {
        "skipped": all_skipped,
        "reason": "source_unchanged" if all_skipped else None,
        "rows_imported": rows_imported if not all_skipped else sum(int(v) for v in farm_counts.values()),
        "farm_counts": farm_counts,
        "farms_imported": farms_imported,
        "farms_skipped": farms_skipped,
        "empty_source_farms": empty_source_farms,
        "failed": failed,
        "imported_at": None if all_skipped else import_time.isoformat(timespec="seconds"),
        "source_files": [item["source_file"] for item in sources],
        "sources": sources,
    }
