"""Load historical AD readings and feeds into the daily entry store.

Daily Readings is one column per day. Daily Feeds is one row per day.
Drying floors, the CHP calculator, feed costs, and the calculated daily
totals stay out. A day a person has saved is left as they saved it.
Spreadsheet days gain post-sulphur gas, and a pre-sulphur reading that
was never stored. CH4, H2S and O2 already saved stay as the pre readings.
"""

from __future__ import annotations

import json
import logging
import math
import os
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select, text

from services.ad_plant import AdDailyError, parse_number, parse_time
from services.database import AdDailyEntry, get_session

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
SEED_PATH = ROOT / "seeds" / "ad_daily.json"
# Distinct from the collections boot lock so the two seeds can run in order.
_BOOT_LOCK = 871_002
IMPORTED_BY = "spreadsheet"

# Day columns on Daily Readings start at E. A to D are labels.
_FIRST_DAY_COL = 5
_MIN_YEAR = 2018
_MAX_YEAR = 2030

# Descriptions on the historical sheet, matched to the daily page fields.
_DESCRIPTION_FIELDS = {
    "ch4 pre sulphur plant": "ch4",
    "ch4 post sulphur plant": "ch4_post",
    "h2s pre sulphur": "h2s",
    "h2s post sulphur": "h2s_post",
    "o2 pre sulphur plant": "o2",
    "o2 post sulphur plant": "o2_post",
    "digester temperature no.1": "tt1",
    "digester temperature no.2": "tt2",
    "digester temperature no.3": "tt3",
    "header flow temperature": "tt5",
    "header return temperature": "tt6",
    "pre-treatment no.1 temperature": "pre_treatment_1",
    "pre-treatment no.2 temperature": "pre_treatment_2",
    "pre-treatment no.3 temperature": "pre_treatment_3",
    "digestate temp 1": "digestate_temp_1",
    "digestate temp 2": "digestate_temp_2",
    "digestate temp 3": "digestate_temp_3",
    "feedrate from hmi": "feedrate_hmi",
    "buffer tank level": "lt2",
    "primary digester level": "pt6",
    "digestate storage level": "lt10",
    "separated digestate level": "separated_digestate",
    "pre-treatment tank level": "pre_treatment_tank",
    "digestate level": "digestate_level",
    "digestate gas holder level": "digestate_gas_holder",
    "combined gas holder level": "lt8",
    "chp 1 export (733) meter": "fit_meter",
    "chp 2 export kw": "chp_2_export",
    "chp1 import (306) meter": "chp_parasitic",
    "export mpan": "export_mpan",
    "import mpan": "import_mpan",
    "ad site": "ad_site",
    "alh farm use 1": "alh_farm_use_1",
    "alh farm use 2": "alh_farm_use_2",
    "dryer use": "dryer_use",
    "biogas boiler 1 gas flow": "biogas_boiler_1_gas",
    "biogas boiler 2 gas flow chp2": "biogas_boiler_2_gas",
    "chp gas flow meter": "chp_gas_flow",
    "pasteursation heat meter (452)": "pasteurisation_heat",
    "pasteurisation heat meter (452)": "pasteurisation_heat",
}

_FEED_HEADERS = {
    "ferric chloride": "ferric_chloride",
    "ferric hydroxide bags": "ferric_hydroxide",
    "slurry m3": "slurry_m3",
    "residue in triolet": "residue_triolet_kg",
    "left over tmr": "left_over_tmr",
    "maize": "maize",
    "grass silage": "grass_silage",
    "wc rye": "wholecrop_rye",
    "bread": "bread",
    "crumb": "crumb",
    "milled maize": "milled_maize",
    "barley/wheat milled": "barley_wheat",
    "bedding": "bedding",
    "box manure": "box_manure",
    "whey": "whey",
    "milk": "milk",
    "limestone": "limestone",
    "trafford gold": "trafford_gold",
    "crisps": "crisps",
}

_TEXT_FEED_KEYS = frozenset({"ferric_chloride", "ferric_hydroxide"})

# The first import stored pre-treatment 1 and 2 in tt1 and tt2, and digester
# temperature no.1 in tt3. It also kept only four of the eight tank levels,
# and only some of the meter output readings. These are the keys a later load
# puts right.
TEMPERATURE_KEYS = (
    "tt1",
    "tt2",
    "tt3",
    "tt5",
    "tt6",
    "pre_treatment_1",
    "pre_treatment_2",
    "pre_treatment_3",
)
LEVEL_KEYS = (
    "lt2",
    "pt6",
    "lt10",
    "separated_digestate",
    "pre_treatment_tank",
    "digestate_level",
    "digestate_gas_holder",
    "lt8",
)
METER_OUTPUT_KEYS = (
    "fit_meter",
    "chp_2_export",
    "chp_parasitic",
    "export_mpan",
    "import_mpan",
    "ad_site",
    "alh_farm_use_1",
    "alh_farm_use_2",
    "dryer_use",
    "chp_heat",
    "boiler_heat",
    "drier_heat",
    "digester_1_heat",
    "digester_2_heat",
    "digester_3_heat",
    "pasteurisation_heat",
    "biogas_boiler_1_gas",
    "biogas_boiler_2_gas",
    "chp_gas_flow",
)
# Existing CH4, H2S and O2 are the pre-sulphur readings. Post is a later column.
# Until 14 Dec 2024 the sheet's post cells are formulas, a copy of the pre
# cell or the change in it, rather than the post meter, so those formulas
# are not stored.
GAS_PRE_KEYS = ("ch4", "h2s", "o2")
GAS_POST_KEYS = ("ch4_post", "h2s_post", "o2_post")
# Digestate temperatures and the HMI feedrate, added after the first import.
SHEET_ROUND_KEYS = (
    "digestate_temp_1",
    "digestate_temp_2",
    "digestate_temp_3",
    "feedrate_hmi",
)
A2_HOUR_KEYS = ("m103", "m149")
# Meters added after the first import. M202 is the sheet's discharge macerator.
NEW_HOUR_KEYS = (
    "m201",
    "m202",
    "m211",
    "m231",
    "m232",
    "m261",
    "m262",
    "m317",
    "m318",
    "m319",
    "m320",
    "m321",
    "m322",
    "m337",
    "m251",
    "m451",
)
IMPORTED_READING_KEYS = (
    TEMPERATURE_KEYS
    + LEVEL_KEYS
    + SHEET_ROUND_KEYS
    + METER_OUTPUT_KEYS
    + A2_HOUR_KEYS
    + NEW_HOUR_KEYS
)


def _norm(value) -> str:
    return " ".join(str(value or "").replace("°", "").strip().lower().split())


def _meter_keys() -> dict[str, list[str]]:
    from services.ad_plant import READING_FIELDS

    keys: dict[str, list[str]] = {}
    for field in READING_FIELDS:
        code = (field.code or "").strip().upper()
        if len(code) > 1 and code[0] == "M" and code[1:].isdigit():
            keys.setdefault(code, []).append(field.key)
    return keys


_METER_KEYS = _meter_keys()


def _meter_key(code: str, description) -> str | None:
    keys = _METER_KEYS.get(code)
    if not keys:
        return None
    if len(keys) == 1:
        return keys[0]
    text = _norm(description)
    if "yard" in text or "clamp" in text or "silage" in text:
        return "m405_yards" if "m405_yards" in keys else None
    if "condensate" in text:
        return "m405_condensate" if "m405_condensate" in keys else None
    return None


def _description_key(label) -> str | None:
    text = _norm(label)
    if not text:
        return None
    exact = _DESCRIPTION_FIELDS.get(text)
    if exact:
        return exact
    if text.startswith("chp heat meter"):
        return "chp_heat"
    if text.startswith("dryer heat meter") or text.startswith("drier heat meter"):
        return "drier_heat"
    if text.startswith("boiler heat meter"):
        return "boiler_heat"
    if text.startswith("digester 1"):
        return "digester_1_heat"
    if text.startswith("digester 2"):
        return "digester_2_heat"
    if text.startswith("digester 3"):
        return "digester_3_heat"
    if text.startswith("pasteursation heat meter") or text.startswith("pasteurisation heat meter"):
        return "pasteurisation_heat"
    return None


def _skip_reading_row(label_b, label_c) -> bool:
    left = _norm(label_b)
    right = _norm(label_c)
    if "high parm" in left or "high parm" in right:
        return True
    if left.startswith("low level") or right.startswith("low level"):
        return True
    if left == "per hour" or right == "per hour":
        return True
    return False


def _reading_key(label_b, label_c) -> str | None:
    left = _norm(label_b)
    if left == "weather":
        return "weather"
    if left == "time":
        return "time"
    if left.startswith("initial"):
        return "initials"
    described = _description_key(label_c)
    if described:
        return described
    return _meter_key(str(label_b or "").strip().upper(), label_c)


def _cell_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def _usable_date(value) -> date | None:
    day = _cell_date(value)
    if day is None or not (_MIN_YEAR <= day.year <= _MAX_YEAR):
        return None
    return day


def _number(value):
    if value is None or isinstance(value, bool) or isinstance(value, (datetime, date, time)):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text or text.startswith("#"):
            return None
        try:
            value = parse_number(text)
        except AdDailyError:
            return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        value = round(value, 4)
        if value.is_integer() and abs(value) < 10**12:
            return int(value)
        return value
    return None


def _weather(value) -> str | None:
    if value is None or isinstance(value, (int, float, datetime, date, time)):
        return None
    text = str(value).strip()
    if not text or text.startswith("#"):
        return None
    compact = text.replace(" ", "").lower()
    if compact in {"°c", "c", "oc", "0c"}:
        return None
    if not any(ch.isalnum() for ch in text):
        return None
    return text[:80]


def _clock(value) -> str | None:
    if isinstance(value, datetime):
        value = value.time()
    if isinstance(value, time):
        return f"{value.hour:02d}:{value.minute:02d}"
    if value is None or isinstance(value, (int, float, date)):
        return None
    try:
        return parse_time(str(value))
    except AdDailyError:
        return None


def _initials(value) -> str | None:
    if value is None or isinstance(value, (int, float, datetime, date, time)):
        return None
    text = str(value).strip()
    if not text or text.startswith("#"):
        return None
    return text[:24]


def _text(value) -> str | None:
    if value is None or isinstance(value, (datetime, date, time)):
        return None
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        text = str(int(value))
    elif isinstance(value, int) and not isinstance(value, bool):
        text = str(value)
    else:
        text = str(value).strip()
    if not text or text.startswith("#"):
        return None
    return text[:40]


def _coerce_reading(key: str, raw):
    if key == "weather":
        return _weather(raw)
    if key == "time":
        return _clock(raw)
    if key == "initials":
        return _initials(raw)
    return _number(raw)


def _assign_reading_dates(date_cells: dict[int, object], columns_with_values: set[int]) -> dict[int, date]:
    """Put a date on each readings column, including the days whose header formula broke."""
    known = {col: day for col, raw in date_cells.items() if (day := _usable_date(raw))}
    if not known:
        return {}
    dated = dict(known)
    first_col = min(known)
    day = known[first_col]
    col = first_col - 1
    while col >= _FIRST_DAY_COL and col in columns_with_values and col not in known:
        day = day - timedelta(days=1)
        if day.year < _MIN_YEAR:
            break
        dated[col] = day
        col -= 1
    ordered = sorted(known)
    for left, right in zip(ordered, ordered[1:]):
        span = right - left
        if (known[right] - known[left]).days != span:
            continue
        for col in range(left + 1, right):
            if col in columns_with_values:
                dated[col] = known[left] + timedelta(days=col - left)
    return dated


def _sheet(workbook, name: str):
    wanted = name.strip().lower()
    for sheet_name in workbook.sheetnames:
        if sheet_name.strip().lower() == wanted:
            return workbook[sheet_name]
    return None


def _formula_post_columns(worksheet) -> dict[str, set[int]]:
    """Columns where the post-sulphur cell is a formula, not a typed reading."""
    skip = {key: set() for key in GAS_POST_KEYS}
    if worksheet is None:
        return skip
    found: set[str] = set()
    for row in worksheet.iter_rows(values_only=True):
        label_b = row[1] if len(row) > 1 else None
        label_c = row[2] if len(row) > 2 else None
        if _skip_reading_row(label_b, label_c):
            continue
        key = _reading_key(label_b, label_c)
        if key not in skip or key in found:
            continue
        found.add(key)
        for col, value in enumerate(row, 1):
            if col >= _FIRST_DAY_COL and isinstance(value, str) and value.startswith("="):
                skip[key].add(col)
        if len(found) == len(skip):
            break
    return skip


def _parse_readings(worksheet, skip_columns: dict[str, set[int]] | None = None) -> dict[date, dict]:
    if worksheet is None:
        return {}
    skipped = skip_columns or {}
    date_cells: dict[int, object] = {}
    field_rows: dict[str, dict[int, object]] = {}
    for row_number, row in enumerate(worksheet.iter_rows(values_only=True), 1):
        label_b = row[1] if len(row) > 1 else None
        label_c = row[2] if len(row) > 2 else None
        if row_number == 1:
            for col, value in enumerate(row, 1):
                if col >= _FIRST_DAY_COL and value is not None:
                    date_cells[col] = value
            continue
        if _skip_reading_row(label_b, label_c):
            continue
        key = _reading_key(label_b, label_c)
        if not key or key in field_rows:
            continue
        blocked = skipped.get(key, ())
        values = {}
        for col, value in enumerate(row, 1):
            if col >= _FIRST_DAY_COL and value is not None and col not in blocked:
                values[col] = value
        if values:
            field_rows[key] = values

    columns_with_values = {col for values in field_rows.values() for col in values}
    dated = _assign_reading_dates(date_cells, columns_with_values)
    by_date: dict[date, dict] = {}
    for key, values in field_rows.items():
        for col, raw in values.items():
            day = dated.get(col)
            if day is None:
                continue
            stored = _coerce_reading(key, raw)
            if stored is None:
                continue
            by_date.setdefault(day, {})[key] = stored
    return by_date


def _feed_columns(row) -> dict[str, int] | None:
    mapping: dict[str, int] = {}
    for index, value in enumerate(row):
        name = _norm(value)
        if name in {"total feed costs", "calculated"}:
            break
        if name == "date":
            mapping.setdefault("date", index)
            continue
        key = _FEED_HEADERS.get(name)
        if key and key not in mapping:
            mapping[key] = index
    if "date" not in mapping or len(mapping) < 4:
        return None
    return mapping


def _feed_values(row, columns: dict[str, int]) -> tuple[date | None, dict]:
    date_index = columns["date"]
    raw_date = row[date_index] if date_index < len(row) else None
    day = _usable_date(raw_date)
    if day is None:
        return None, {}
    values = {}
    for key, index in columns.items():
        if key == "date" or index >= len(row):
            continue
        raw = row[index]
        if key in _TEXT_FEED_KEYS:
            text = _text(raw)
            if text is not None:
                values[key] = text
        else:
            number = _number(raw)
            if number is not None:
                values[key] = number
    return day, values


def _parse_feeds(worksheet) -> dict[date, dict]:
    if worksheet is None:
        return {}
    columns = None
    by_date: dict[date, dict] = {}
    for row_number, row in enumerate(worksheet.iter_rows(max_col=40, values_only=True), 1):
        if columns is None:
            if row_number > 20:
                break
            columns = _feed_columns(row)
            continue
        day, values = _feed_values(row, columns)
        if day and values:
            by_date.setdefault(day, {}).update(values)
    return by_date


def parse_ad_workbook(path: Path | str) -> list[dict]:
    """Read Daily Readings and Daily Feeds into page-shaped days."""
    import warnings

    import openpyxl

    warnings.filterwarnings(
        "ignore",
        message="Cell .* is marked as a date",
        category=UserWarning,
    )
    formula_book = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        skip_post = _formula_post_columns(_sheet(formula_book, "Daily Readings"))
    finally:
        formula_book.close()
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        readings = _parse_readings(_sheet(workbook, "Daily Readings"), skip_post)
        feeds = _parse_feeds(_sheet(workbook, "Daily Feeds"))
    finally:
        workbook.close()

    days: dict[date, dict] = {}
    for day, values in readings.items():
        days[day] = {"date": day, "readings": dict(values), "feeds": {}}
    for day, values in feeds.items():
        row = days.setdefault(day, {"date": day, "readings": {}, "feeds": {}})
        row["feeds"] = dict(values)
    return [days[day] for day in sorted(days)]


def import_ad_days(session, days, *, updated_by: str = IMPORTED_BY) -> dict[str, int]:
    """Insert days that are not already stored. A saved day is not changed."""
    existing = {row[0] for row in session.query(AdDailyEntry.entry_date).all()}
    inserted = 0
    skipped = 0
    now = datetime.now(timezone.utc)
    author = (updated_by or "")[:255]
    for day in days:
        entry_date = day["date"]
        if isinstance(entry_date, datetime):
            entry_date = entry_date.date()
        if entry_date in existing:
            skipped += 1
            continue
        readings = day.get("readings") or {}
        feeds = day.get("feeds") or {}
        if not readings and not feeds:
            continue
        session.add(
            AdDailyEntry(
                entry_date=entry_date,
                readings_json=json.dumps(readings, separators=(",", ":"), ensure_ascii=False),
                feeds_json=json.dumps(feeds, separators=(",", ":"), ensure_ascii=False),
                updated_at=now,
                updated_by=author,
            )
        )
        existing.add(entry_date)
        inserted += 1
    session.flush()
    return {"inserted": inserted, "skipped": skipped}


def write_ad_history_seed(days: list[dict], path: Path | None = None) -> Path:
    out = path or SEED_PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = [
        {
            "date": day["date"].isoformat(),
            "readings": day.get("readings") or {},
            "feeds": day.get("feeds") or {},
        }
        for day in days
    ]
    out.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    return out


def load_ad_history_records(path: Path | None = None) -> list[dict]:
    seed = path or SEED_PATH
    if not seed.is_file():
        return []
    records = json.loads(seed.read_text(encoding="utf-8"))
    days = []
    for raw in records:
        entry_date = date.fromisoformat(str(raw.get("date"))[:10])
        days.append(
            {
                "date": entry_date,
                "readings": raw.get("readings") or {},
                "feeds": raw.get("feeds") or {},
            }
        )
    return days


def correct_imported_temperatures(session, days) -> int:
    """Rewrite temperatures, tank levels and meter output on spreadsheet days.

    tt1 and tt2 used to hold pre-treatment 1 and 2, and tt3 held digester
    temperature no.1. Only four tank levels were stored, and several meter
    output readings were never imported. Digestate temperatures and the HMI
    feedrate were added the same way. A day a person has saved is left as
    they saved it.
    """
    by_date = {}
    for day in days:
        entry_date = day["date"]
        if isinstance(entry_date, datetime):
            entry_date = entry_date.date()
        by_date[entry_date] = day.get("readings") or {}
    rows = session.query(AdDailyEntry).filter(AdDailyEntry.updated_by == IMPORTED_BY).all()
    changed = 0
    for row in rows:
        sheet = by_date.get(row.entry_date)
        if sheet is None:
            continue
        try:
            readings = json.loads(row.readings_json or "{}")
        except json.JSONDecodeError:
            readings = {}
        if not isinstance(readings, dict):
            readings = {}
        updated = False
        for key in IMPORTED_READING_KEYS:
            new = sheet.get(key)
            if new is None:
                if key in readings:
                    readings.pop(key, None)
                    updated = True
            elif readings.get(key) != new:
                readings[key] = new
                updated = True
        if not updated:
            continue
        row.readings_json = json.dumps(readings, separators=(",", ":"), ensure_ascii=False)
        changed += 1
    if changed:
        session.flush()
    return changed


def _stored_reading(readings: dict, key: str):
    if key not in readings:
        return None
    value = readings.get(key)
    if value is None or value == "":
        return None
    return value


def fill_imported_gas(session, days) -> int:
    """Add post-sulphur gas on spreadsheet days, and pre gas that is missing.

    CH4, H2S and O2 already stored stay as the pre readings. A post reading
    already stored is left as it is. A day a person has saved is left as
    they saved it.
    """
    by_date = {}
    for day in days:
        entry_date = day["date"]
        if isinstance(entry_date, datetime):
            entry_date = entry_date.date()
        by_date[entry_date] = day.get("readings") or {}
    rows = session.query(AdDailyEntry).filter(AdDailyEntry.updated_by == IMPORTED_BY).all()
    changed = 0
    for row in rows:
        sheet = by_date.get(row.entry_date)
        if sheet is None:
            continue
        try:
            readings = json.loads(row.readings_json or "{}")
        except json.JSONDecodeError:
            readings = {}
        if not isinstance(readings, dict):
            readings = {}
        updated = False
        for key in GAS_POST_KEYS + GAS_PRE_KEYS:
            if _stored_reading(readings, key) is not None:
                continue
            new = sheet.get(key)
            if new is None:
                continue
            readings[key] = new
            updated = True
        if not updated:
            continue
        row.readings_json = json.dumps(readings, separators=(",", ":"), ensure_ascii=False)
        changed += 1
    if changed:
        session.flush()
    return changed


def load_ad_history_seed(path: Path | None = None) -> dict[str, int]:
    days = load_ad_history_records(path)
    if not days:
        return {"inserted": 0, "skipped": 0, "corrected": 0, "gas": 0}
    with get_session() as session:
        result = import_ad_days(session, days)
        result["corrected"] = correct_imported_temperatures(session, days)
        result["gas"] = fill_imported_gas(session, days)
    logger.info(
        "AD history: %s inserted, %s already saved, %s rows corrected, %s gas rows filled",
        result["inserted"],
        result["skipped"],
        result["corrected"],
        result["gas"],
    )
    return result


def should_load_ad_history() -> bool:
    url = (os.environ.get("DATABASE_URL") or "").lower()
    return "postgres" in url


def load_ad_history_if_empty(path: Path | None = None) -> dict[str, int]:
    """Load the spreadsheet history once. A database that already has days is left alone.

    Each web worker used to parse the whole history file on boot and walk
    every saved day. Two workers did that at the same time.
    """
    with get_session() as session:
        bind = session.get_bind()
        is_postgres = bind is not None and bind.dialect.name == "postgresql"
        if is_postgres:
            session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _BOOT_LOCK})
        present = session.scalar(select(func.count()).select_from(AdDailyEntry)) or 0
        if present:
            logger.info("AD history left in place (%s days)", present)
            return {
                "inserted": 0,
                "skipped": 1,
                "corrected": 0,
                "gas": 0,
                "present": int(present),
            }
        if is_postgres:
            return load_ad_history_seed(path)
    return load_ad_history_seed(path)


def _main() -> None:
    import sys

    source = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if source is None:
        raise SystemExit("Pass the AD workbook path.")
    days = parse_ad_workbook(source)
    write_ad_history_seed(days)
    first = days[0]["date"].isoformat() if days else ""
    last = days[-1]["date"].isoformat() if days else ""
    print(f"{len(days)} days {first} to {last}")


if __name__ == "__main__":
    _main()
