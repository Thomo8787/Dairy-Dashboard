"""Daily AD plant readings, feeds, meter-photo schedule, and photo export.

Field list follows the Daily Readings Blank sheet (one column of values per
day) and the slurry and solid feeds still typed on Daily Feeds. The sheet
view lays those same rows out across days. Drying floors and the CHP calculator are not part of this page. Feed
prices, each with the day it starts, are kept on Costs.
"""

from __future__ import annotations

import io
import json
import math
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from services.database import (
    AdDailyEntry,
    AdFeedPrice,
    AdMeterPhoto,
    AdPhotoSchedule,
    AdReadingParameter,
)

MAX_PHOTO_BYTES = 12 * 1024 * 1024

IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/heic": ".heic",
    "image/heif": ".heif",
}

WEEKDAYS = (
    (0, "Mon"),
    (1, "Tue"),
    (2, "Wed"),
    (3, "Thu"),
    (4, "Fri"),
    (5, "Sat"),
    (6, "Sun"),
)

VIEWS = ("readings", "feeds", "photos")

# Two weeks ending on the day being viewed. Older days stay one step back.
SHEET_DAYS = 14

# Daily Feeds is read left to right: additions, the slurry meter, then solids.
# Cattle slurry and total dry feed are the sheet's worked-out columns.
_FEED_SHEET_KEYS = (
    ("ferric_chloride", False),
    ("ferric_hydroxide", False),
    ("slurry_m3", False),
    ("cattle_slurry", True),
    ("residue_triolet_kg", False),
    ("total_dry", True),
)


class AdDailyError(ValueError):
    """A daily entry, photo, or export request that should be shown to the user."""


@dataclass(frozen=True)
class DailyField:
    key: str
    label: str
    group: str
    kind: str = "number"
    unit: str = ""
    code: str = ""
    photo: bool = False
    placeholder: str = ""
    max_length: int = 40


def _num(key: str, code: str, label: str, unit: str, group: str) -> DailyField:
    return DailyField(
        key=key,
        label=label,
        group=group,
        kind="number",
        unit=unit,
        code=code,
        photo=True,
    )


def _hours(key: str, code: str, label: str, group: str) -> DailyField:
    return _num(key, code, label, "hrs", group)


READING_FIELDS: tuple[DailyField, ...] = (
    DailyField("time", "Time", "This reading", kind="time", max_length=8),
    DailyField(
        "initials",
        "Initials",
        "This reading",
        kind="text",
        max_length=24,
        placeholder="Initials",
    ),
    DailyField(
        "weather",
        "Weather",
        "This reading",
        kind="text",
        max_length=80,
        placeholder="Dry 11°c",
    ),
    _num("ch4", "", "CH4 pre sulphur plant", "%", "Gas quality"),
    _num("ch4_post", "", "CH4 post sulphur plant", "%", "Gas quality"),
    _num("h2s", "", "H2S pre sulphur", "ppm", "Gas quality"),
    _num("h2s_post", "", "H2S post sulphur", "ppm", "Gas quality"),
    _num("o2", "", "O2 pre sulphur plant", "%", "Gas quality"),
    _num("o2_post", "", "O2 post sulphur plant", "%", "Gas quality"),
    _num("tt1", "TT1", "Digester Temperature No.1", "°C", "Temperatures"),
    _num("tt2", "TT2", "Digester Temperature No.2", "°C", "Temperatures"),
    _num("tt3", "TT3", "Digester Temperature No.3", "°C", "Temperatures"),
    _num("tt5", "TT5", "Header Flow Temperature", "°C", "Temperatures"),
    _num("tt6", "TT6", "Header Return Temperature", "°C", "Temperatures"),
    _num("pre_treatment_1", "", "Pre-Treatment No.1 Temperature", "°C", "Temperatures"),
    _num("pre_treatment_2", "", "Pre-Treatment No.2 Temperature", "°C", "Temperatures"),
    _num("pre_treatment_3", "", "Pre-Treatment No.3 Temperature", "°C", "Temperatures"),
    _num("digestate_temp_1", "", "Digestate temp 1", "°C", "Temperatures"),
    _num("digestate_temp_2", "", "Digestate temp 2", "°C", "Temperatures"),
    _num("digestate_temp_3", "", "Digestate temp 3", "°C", "Temperatures"),
    _num("lt2", "", "Buffer Tank Level", "%", "Tank levels"),
    _num("pt6", "", "Primary Digester Level", "%", "Tank levels"),
    _num("lt10", "", "Digestate Storage Level", "%", "Tank levels"),
    _num("separated_digestate", "", "Separated Digestate Level", "%", "Tank levels"),
    _num("pre_treatment_tank", "", "Pre-Treatment Tank Level", "%", "Tank levels"),
    _num("digestate_level", "", "Digestate Level", "%", "Tank levels"),
    _num("digestate_gas_holder", "", "Digestate Gas Holder Level", "%", "Tank levels"),
    _num("lt8", "", "Combined Gas Holder Level", "%", "Tank levels"),
    _num("feedrate_hmi", "", "Feedrate from HMI", "kg/day", "Feedrate"),
    _hours("m101", "M101", "Sump Pump", "A2 meter hours"),
    _hours("m102", "M102", "Liquids Feed Mixer", "A2 meter hours"),
    _hours("m103", "M103", "Liquid Macerator", "A2 meter hours"),
    _hours("m107", "M107", "Substrate Macerator", "A2 meter hours"),
    _hours("m146", "M146", "Liquids Tank Mixer", "A2 meter hours"),
    _hours("m147", "M147", "Stationary Mixer 1", "A2 meter hours"),
    _hours("m148", "M148", "Stationary Mixer 2", "A2 meter hours"),
    _hours("m149", "M149", "Stationary Mixer 3", "A2 meter hours"),
    _hours("m151", "M151", "Feed Hopper Fan", "A2 meter hours"),
    _hours("m201", "M201", "Pre Treatment Discharge Pump", "A3 meter hours"),
    _hours("m202", "M202", "Discharge Macerator", "A3 meter hours"),
    _hours("m211", "M211", "Rotary Valve", "A3 meter hours"),
    _hours("m231", "M231", "Compressor 1", "A3 meter hours"),
    _hours("m232", "M232", "Compressor 2", "A3 meter hours"),
    _hours("m261", "M261", "Pre-Treatment WP1", "A3 meter hours"),
    _hours("m262", "M262", "Pre-Treatment WP2", "A3 meter hours"),
    _hours("m311", "M311", "Rotary Valve 1", "A4 meter hours"),
    _hours("m312", "M312", "Rotary Valve 2", "A4 meter hours"),
    _hours("m313", "M313", "Rotary Valve 3", "A4 meter hours"),
    _hours("m314", "M314", "Rotary Valve 4", "A4 meter hours"),
    _hours("m315", "M315", "Rotary Valve 5", "A4 meter hours"),
    _hours("m316", "M316", "Rotary Valve 6", "A4 meter hours"),
    _hours("m317", "M317", "Rotary Valve 7", "A4 meter hours"),
    _hours("m318", "M318", "Rotary Valve 8", "A4 meter hours"),
    _hours("m319", "M319", "Rotary Valve 9", "A4 meter hours"),
    _hours("m320", "M320", "Rotary Valve 10", "A4 meter hours"),
    _hours("m321", "M321", "Rotary Valve 11", "A4 meter hours"),
    _hours("m322", "M322", "Rotary Valve 12", "A4 meter hours"),
    _hours("m301", "M301", "Discharge Pump", "A5 meter hours"),
    _hours("m337", "M337", "Pasteuriser Heating Recirculation Pump", "A5 meter hours"),
    _hours("m341", "M341", "Hydraulic Mixing Pump", "A5 meter hours"),
    _hours("m351", "M351", "Gas Holder Air Fan", "A5 meter hours"),
    _hours("m352", "M352", "Micro Aeration Pump", "A5 meter hours"),
    _hours("m401", "M401", "Digester Discharge Pump", "A6 meter hours"),
    _hours("m402", "M402", "Separator 1", "A6 meter hours"),
    _hours("m451", "M451", "Gas Holder Air Fan", "A6 meter hours"),
    _hours("m562", "M562", "CHP 1 Hot Water Pump", "A7 meter hours"),
    _hours("m563", "M563", "Water Circuit Pressure Pump", "A7 meter hours"),
    _hours("m565", "M565", "Digester Heating Pump 1", "A7 meter hours"),
    _hours("m566", "M566", "Digester Heating Pump 2", "A7 meter hours"),
    _hours("m567", "M567", "Digester Heating Pump 3", "A7 meter hours"),
    _hours("m571", "M571", "Surplus Gas Burner", "A7 meter hours"),
    _hours("m573", "M573", "CHP Biogas Booster", "A7 meter hours"),
    _hours("m574", "M574", "CHP Unit", "A7 meter hours"),
    _num("fit_meter", "", "CHP 1 Export (733) Meter", "kWh", "Meter output readings"),
    _num("chp_2_export", "", "CHP 2 Export KW", "", "Meter output readings"),
    _num("chp_parasitic", "", "CHP1 Import (306) Meter", "kWh", "Meter output readings"),
    _num("export_mpan", "", "Export MPAN", "kWh", "Meter output readings"),
    _num("import_mpan", "", "Import MPAN", "kWh", "Meter output readings"),
    _num("ad_site", "", "AD Site", "kWh", "Meter output readings"),
    _num("alh_farm_use_1", "", "ALH FARM Use 1", "kWh", "Meter output readings"),
    _num("alh_farm_use_2", "", "ALH FARM Use 2", "kWh", "Meter output readings"),
    _num("dryer_use", "", "Dryer Use", "kWh", "Meter output readings"),
    _num("chp_heat", "", "CHP Heat Meter (772)", "", "Meter output readings"),
    _num("boiler_heat", "", "Boiler Heat Meter (456)", "MWh", "Meter output readings"),
    _num("drier_heat", "", "Dryer Heat Meter (475)", "", "Meter output readings"),
    _num("digester_1_heat", "", "Digester 1 (218)", "", "Meter output readings"),
    _num("digester_2_heat", "", "Digester 2 (451)", "", "Meter output readings"),
    _num("digester_3_heat", "", "Digester 3 (446)", "", "Meter output readings"),
    _num("pasteurisation_heat", "", "Pasteurisation Heat Meter (452)", "", "Meter output readings"),
    _num("biogas_boiler_1_gas", "", "Biogas Boiler 1 Gas Flow", "", "Meter output readings"),
    _num("biogas_boiler_2_gas", "", "Biogas Boiler 2 Gas Flow chp2", "", "Meter output readings"),
    _num("chp_gas_flow", "", "CHP Gas flow meter", "", "Meter output readings"),
)

FEED_FIELDS: tuple[DailyField, ...] = (
    DailyField("slurry_m3", "Slurry meter", "Slurry", unit="m³", placeholder="Meter reading"),
    DailyField("residue_triolet_kg", "Residue in triolet", "Slurry", unit="kg"),
    DailyField(
        "ferric_chloride",
        "Ferric chloride",
        "Additions",
        kind="text",
        max_length=40,
        placeholder="Amount",
    ),
    DailyField(
        "ferric_hydroxide",
        "Ferric hydroxide bags",
        "Additions",
        kind="text",
        max_length=40,
        placeholder="200kgs or 6 bags",
    ),
    DailyField("left_over_tmr", "Left over TMR", "Solid feeds", unit="kg"),
    DailyField("maize", "Maize", "Solid feeds", unit="kg"),
    DailyField("grass_silage", "Grass silage", "Solid feeds", unit="kg"),
    DailyField("wholecrop_rye", "WC Rye", "Solid feeds", unit="kg"),
    DailyField("bread", "Bread", "Solid feeds", unit="kg"),
    DailyField("crumb", "Crumb", "Solid feeds", unit="kg"),
    DailyField("milled_maize", "Milled maize", "Solid feeds", unit="kg"),
    DailyField("barley_wheat", "Barley/wheat milled", "Solid feeds", unit="kg"),
    DailyField("bedding", "Bedding", "Solid feeds", unit="kg"),
    DailyField("box_manure", "Box manure", "Solid feeds", unit="kg"),
    DailyField("whey", "Whey", "Solid feeds", unit="kg"),
    DailyField("milk", "Milk", "Solid feeds", unit="kg"),
    DailyField("limestone", "Limestone", "Solid feeds", unit="kg"),
    DailyField("trafford_gold", "Trafford Gold", "Solid feeds", unit="kg"),
    DailyField("crisps", "Crisps", "Solid feeds", unit="kg"),
)

SOLID_FEED_KEYS = tuple(field.key for field in FEED_FIELDS if field.group == "Solid feeds")

# Prices from the Daily Feeds sheet. Tonne prices apply to kilograms
# (quantity / 1000). Iron is the ferric chloride figure, priced on the
# number recorded. Feeds with no price on the sheet are left out.
# The sheet does not date these prices. They are stored from FEED_PRICE_OPENING
# until a later start date is saved for that feed.
FEED_PRICE_OPENING = date(2000, 1, 1)
FEED_PRICE_SEEDS = (
    ("left_over_tmr", "50", "tonne", "TMR"),
    ("maize", "50", "tonne", "Maize"),
    ("grass_silage", "40", "tonne", "Grass silage"),
    ("wholecrop_rye", "40", "tonne", "WC Rye"),
    ("bread", "170", "tonne", "Bread"),
    ("crumb", "45", "tonne", "Crumb"),
    ("milled_maize", "190", "tonne", "Milled maize"),
    ("barley_wheat", "190", "tonne", "Barley/wheat milled"),
    ("bedding", "5", "tonne", "Bedding"),
    ("box_manure", "3", "tonne", "Box manure"),
    ("whey", "40", "tonne", "Whey"),
    ("limestone", "40", "tonne", "Limestone"),
    ("trafford_gold", "100", "tonne", "Trafford Gold"),
    ("ferric_chloride", "0.70", "each", "Iron"),
)
FEED_PRICE_BY_KEY = {key: (pounds, basis, label) for key, pounds, basis, label in FEED_PRICE_SEEDS}
PHOTO_METERS = tuple(field for field in READING_FIELDS if field.photo)
PHOTO_METER_KEYS = frozenset(field.key for field in PHOTO_METERS)
READING_BY_KEY = {field.key: field for field in READING_FIELDS}

# Daily Readings heat rows, in sheet order, matched to meter output readings.
# Produced is the CHP row. Used adds the rows the sheet treats as uses.
# On the worked day those are Boiler 1 0.00, dryer 9.40, digesters 0.00,
# 1.26 and 1.27, which sum to Used 11.93. The pasteuriser meter is stored
# (5.77 that day) and is not part of that sum. A row with no stored meter
# is left unmapped rather than given an invented source.
HEAT_BALANCE_ROWS = (
    ("CHP", "chp_heat", "produced"),
    ("BOILER 1", "boiler_heat", "use"),
    ("DRYER", "drier_heat", "use"),
    ("DIGESTOR 1", "digester_1_heat", "use"),
    ("DIGESTOR 2", "digester_2_heat", "use"),
    ("DIGESTOR 3", "digester_3_heat", "use"),
    ("PASTURISER", "pasteurisation_heat", "aside"),
)

# Taken off the entry form, the readings table, and Parameters. A later save
# of the day must not wipe numbers already stored under these keys.
RETAINED_READING_KEYS = frozenset({"m105", "m251"})

# Limits from Daily Readings, column A (low) and column D (high) on the formula
# row under each captured reading. Temperatures and tank levels have both.
# Meter hours and meter outputs have a high on the daily difference. Readings
# with neither limit, and meters that are not on the form, are left out.
_ROUND_BOUNDS = {
    "tt1": (35, 40),
    "tt2": (35, 40),
    "tt3": (35, 40),
    "tt5": (45, 80),
    "tt6": (40, 75),
    "pre_treatment_1": (35, 60),
    "pre_treatment_2": (35, 60),
    "pre_treatment_3": (35, 60),
    "digestate_temp_1": (35, 47),
    "digestate_temp_2": (35, 48),
    "digestate_temp_3": (35, 48),
    "lt2": (30, 90),
    "pt6": (92, 98),
    "lt10": (80, 85),
    "separated_digestate": (6, 85),
    "pre_treatment_tank": (45, 58),
    "digestate_level": (80, 112),
    "digestate_gas_holder": (50, 100),
    "lt8": (85, 120),
    "feedrate_hmi": (12000, 25000),
}
_HOUR_HIGHS = {
    "m101": 5,
    "m102": 12,
    "m103": 12,
    "m107": 12,
    "m146": 5,
    "m147": 10,
    "m148": 10,
    "m149": 10,
    "m151": 25,
    "m201": 25,
    "m202": 25,
    "m211": 25,
    "m231": 25,
    "m232": 25,
    "m261": 25,
    "m262": 25,
    "m311": 25,
    "m312": 25,
    "m313": 25,
    "m314": 25,
    "m315": 25,
    "m316": 25,
    "m317": 25,
    "m318": 25,
    "m319": 25,
    "m320": 25,
    "m321": 25,
    "m322": 25,
    "m301": 10,
    "m337": 25,
    "m341": 25,
    "m351": 25,
    "m352": 25,
    "m401": 25,
    "m402": 25,
    "m451": 25,
    "m562": 25,
    "m563": 25,
    "m565": 25,
    "m566": 25,
    "m567": 25,
    "m571": 25,
    "m573": 25,
    "m574": 25,
}
_OUTPUT_HIGHS = {
    "fit_meter": 12000,
    "chp_parasitic": 1000,
    "export_mpan": 10000,
    "import_mpan": 1,
    "ad_site": 2000,
    "dryer_use": 750,
    "chp_heat": 12,
    "boiler_heat": 5,
    "drier_heat": 10,
    "digester_1_heat": 5,
    "digester_2_heat": 5,
    "digester_3_heat": 5,
    "pasteurisation_heat": 1000,
    "biogas_boiler_1_gas": 1000,
    "biogas_boiler_2_gas": 1000,
    "chp_gas_flow": 10000,
}


def _parameter_seeds() -> tuple[tuple[str, int | None, int | None], ...]:
    rows = []
    for field in READING_FIELDS:
        if field.key in _ROUND_BOUNDS:
            low, high = _ROUND_BOUNDS[field.key]
            rows.append((field.key, low, high))
        elif field.key in _HOUR_HIGHS:
            rows.append((field.key, None, _HOUR_HIGHS[field.key]))
        elif field.key in _OUTPUT_HIGHS:
            rows.append((field.key, None, _OUTPUT_HIGHS[field.key]))
    seeded = {key for key, _low, _high in rows}
    expected = set(_ROUND_BOUNDS) | set(_HOUR_HIGHS) | set(_OUTPUT_HIGHS)
    if seeded != expected:
        missing = expected - seeded
        raise RuntimeError(f"Parameter seed keys are not captured readings: {sorted(missing)}")
    return tuple(rows)


PARAMETER_SEEDS = _parameter_seeds()
PARAMETER_KEYS = frozenset(key for key, _low, _high in PARAMETER_SEEDS)


def group_fields(fields) -> list[dict]:
    groups: list[dict] = []
    current: dict | None = None
    for field in fields:
        if current is None or current["name"] != field.group:
            current = {"name": field.group, "fields": []}
            groups.append(current)
        current["fields"].append(field)
    return groups


def normalize_view(raw: str | None) -> str:
    if raw in VIEWS:
        return raw
    return "readings"


def _as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise AdDailyError("Enter a date as YYYY-MM-DD.") from exc


def _field_name(field: DailyField) -> str:
    if field.code:
        return f"{field.code} {field.label}"
    return field.label


def parse_number(raw: str) -> int | float:
    text = raw.strip().replace(" ", "")
    if not text:
        raise AdDailyError("Enter a number.")
    if "," in text and "." in text:
        text = text.replace(",", "")
    elif text.count(",") == 1:
        text = text.replace(",", ".")
    elif "," in text:
        text = text.replace(",", "")
    try:
        value = float(text)
    except ValueError as exc:
        raise AdDailyError("Enter a number.") from exc
    if not math.isfinite(value):
        raise AdDailyError("Enter a number.")
    if value.is_integer() and abs(value) < 10**12:
        return int(value)
    return value


def parse_time(raw: str) -> str:
    text = raw.strip().lower()
    for suffix in ("hours", "hour", "hrs", "hr"):
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
    if " " in text:
        text = text.split()[0]
    parts = text.split(":")
    if len(parts) < 2 or len(parts) > 3:
        raise AdDailyError("Enter a time like 07:40.")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as exc:
        raise AdDailyError("Enter a time like 07:40.") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise AdDailyError("Enter a time like 07:40.")
    return f"{hour:02d}:{minute:02d}"


def coerce_field(field: DailyField, raw: str):
    if field.kind == "number":
        try:
            return parse_number(raw)
        except AdDailyError as exc:
            raise AdDailyError(f"{_field_name(field)} needs a number.") from exc
    if field.kind == "time":
        try:
            return parse_time(raw)
        except AdDailyError as exc:
            raise AdDailyError(f"{_field_name(field)} needs a time like 07:40.") from exc
    if len(raw) > field.max_length:
        raise AdDailyError(f"{_field_name(field)} is too long.")
    return raw


def collect_values(fields, source) -> tuple[dict, list[str]]:
    """Return stored values and user-facing errors. Blank inputs are left out."""
    stored: dict = {}
    errors: list[str] = []
    for field in fields:
        raw = source.get(field.key, "")
        if raw is None:
            raw = ""
        raw = str(raw).strip()
        if raw == "":
            continue
        try:
            stored[field.key] = coerce_field(field, raw)
        except AdDailyError as exc:
            errors.append(str(exc))
    return stored, errors


def format_quantity(value) -> str:
    if value is None or value == "":
        return ""
    number = float(value)
    if number.is_integer() and abs(number) < 10**12:
        return str(int(number))
    return f"{number:.4f}".rstrip("0").rstrip(".")


def input_values(fields, stored: dict) -> dict[str, str]:
    values = {}
    for field in fields:
        raw = stored.get(field.key)
        if raw is None or raw == "":
            values[field.key] = ""
        elif field.kind == "number":
            values[field.key] = format_quantity(raw)
        else:
            values[field.key] = str(raw)
    return values


def _loads(raw) -> dict:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def cattle_slurry_today(feeds: dict, previous: dict | None) -> float | None:
    """Daily cattle slurry is today's slurry meter minus yesterday's."""
    today = (feeds or {}).get("slurry_m3")
    prev = (previous or {}).get("slurry_m3")
    if today is None or prev is None:
        return None
    return float(today) - float(prev)


def total_dry_feed(feeds: dict) -> float | None:
    present = [feeds.get(key) for key in SOLID_FEED_KEYS if feeds.get(key) is not None]
    if not present:
        return None
    return float(sum(float(value) for value in present))


def load_day(session, entry_date) -> dict:
    entry_date = _as_date(entry_date)
    row = session.query(AdDailyEntry).filter_by(entry_date=entry_date).one_or_none()
    readings = _loads(row.readings_json) if row else {}
    feeds = _loads(row.feeds_json) if row else {}
    previous = (
        session.query(AdDailyEntry)
        .filter_by(entry_date=entry_date - timedelta(days=1))
        .one_or_none()
    )
    previous_feeds = _loads(previous.feeds_json) if previous else {}
    cattle = cattle_slurry_today(feeds, previous_feeds)
    total = total_dry_feed(feeds)
    return {
        "date": entry_date,
        "readings": readings,
        "feeds": feeds,
        "reading_inputs": input_values(READING_FIELDS, readings),
        "feed_inputs": input_values(FEED_FIELDS, feeds),
        "cattle_slurry_m3": cattle,
        "total_dry_feed_kg": total,
        "cattle_slurry_display": format_quantity(cattle),
        "total_dry_display": format_quantity(total),
        "previous_slurry_display": format_quantity(previous_feeds.get("slurry_m3")),
        "has_previous_slurry": previous_feeds.get("slurry_m3") is not None,
        "updated_by": row.updated_by if row else "",
        "updated_at": utc_stamp(row.updated_at) if row else "",
        "has_entry": row is not None,
    }


def utc_stamp(value) -> str:
    """UTC timestamp the entry form can send back unchanged."""
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_queued_at(raw) -> datetime | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def queued_copy_is_older(session, entry_date, base_updated_at, queued_at=None) -> bool:
    """True when applying this copy would overwrite a newer day already stored.

    A queued save says which server copy it was typed against. If that day has
    been saved since, the queued copy is older and must not replace it. A
    normal save from the page sends no base and is stored as usual.
    """
    if base_updated_at is None and queued_at is None:
        return False
    entry_date = _as_date(entry_date)
    row = session.query(AdDailyEntry).filter_by(entry_date=entry_date).one_or_none()
    if base_updated_at is not None:
        if row is None:
            return False
        return utc_stamp(row.updated_at) != base_updated_at
    if row is None or row.updated_at is None or queued_at is None:
        return False
    server_at = row.updated_at
    if server_at.tzinfo is None:
        server_at = server_at.replace(tzinfo=timezone.utc)
    else:
        server_at = server_at.astimezone(timezone.utc)
    return queued_at < server_at


def _previous_entry(session, entry_date):
    """The row for the previous calendar day, or None when that day was not saved."""
    entry_date = _as_date(entry_date)
    return (
        session.query(AdDailyEntry)
        .filter_by(entry_date=entry_date - timedelta(days=1))
        .one_or_none()
    )


def yesterday_reading_state(session, entry_date) -> tuple[dict[str, str], bool]:
    """Yesterday's typed readings, already loaded with the form.

    The second value is whether a row exists for the previous calendar day.
    A missing number stays blank; it is not filled with zero.
    """
    previous = _previous_entry(session, entry_date)
    if previous is None:
        return input_values(READING_FIELDS, {}), False
    return input_values(READING_FIELDS, _loads(previous.readings_json)), True


def yesterday_total_dry(session, entry_date) -> str:
    """Yesterday's total dry feed, loaded with the form the same way as a reading.

    The previous calendar day's solid feeds are summed. A missing day, or a
    day with no solid feeds, stays blank. It is not filled with zero.
    """
    previous = _previous_entry(session, entry_date)
    if previous is None:
        return ""
    return format_quantity(total_dry_feed(_loads(previous.feeds_json)))


def reading_limit_labels(parameters: dict) -> dict[str, dict[str, str]]:
    """Saved low and high for each limited reading. A missing side is blank."""
    labels = {}
    for key, _low, _high in PARAMETER_SEEDS:
        row = parameters.get(key) or {}
        low = row.get("low")
        high = row.get("high")
        labels[key] = {
            "low": "" if low is None else format_quantity(low),
            "high": "" if high is None else format_quantity(high),
        }
    return labels


def _cell(field: DailyField, stored: dict) -> str:
    raw = (stored or {}).get(field.key)
    if raw is None or raw == "":
        return ""
    if field.kind == "number":
        return format_quantity(raw)
    return str(raw)


def calc_kind(field: DailyField) -> str:
    """How the sheet's formula row turns a captured reading into a figure."""
    if field.group in {"Temperatures", "Tank levels", "Feedrate"}:
        return "round"
    if "meter hours" in field.group or field.group == "Meter output readings":
        return "delta"
    return ""


def _as_decimal(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except Exception:
        return None
    if not number.is_finite():
        return None
    return number


def round_half_away_from_zero(value) -> int:
    """Excel integer format: halves go away from zero, so 2.5 is 3 and -1.5 is -2."""
    number = _as_decimal(value)
    if number is None:
        raise AdDailyError("Enter a number.")
    return int(number.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calculated_figure(field: DailyField, today, yesterday, has_previous_day: bool) -> int | None:
    """Sheet figure for one cell. None means the calculated cell stays blank.

    Temperatures and tank levels are the reading rounded to a whole number.
    A blank reading stays blank. Hours and meter outputs are today minus the
    previous calendar day, or 0 when today is 0 or blank. A non-zero today
    with no previous day stays blank.
    """
    kind = calc_kind(field)
    if kind == "round":
        number = _as_decimal(today)
        if number is None:
            return None
        return round_half_away_from_zero(number)
    if kind != "delta":
        return None
    today_number = _as_decimal(today)
    if today_number is None or today_number == 0:
        return 0
    if not has_previous_day:
        return None
    yesterday_number = _as_decimal(yesterday)
    if yesterday_number is None:
        yesterday_number = Decimal(0)
    return round_half_away_from_zero(today_number - yesterday_number)


def limit_tone(figure: int | None, low, high) -> str:
    """Which side of the limits a figure is on. Equal to a limit is neither."""
    if figure is None:
        return ""
    if high is not None and figure > float(high):
        return "above"
    if low is not None and figure < float(low):
        return "below"
    return ""


def is_temperature_field(field: DailyField) -> bool:
    return field.group == "Temperatures"


def limit_colour(field: DailyField, tone: str) -> str:
    """Blue when a temperature is under its low limit. Red for every other breach."""
    if not tone:
        return ""
    if tone == "below" and is_temperature_field(field):
        return "blue"
    return "red"


def _stored_reading_present(raw) -> bool:
    if raw is None:
        return False
    if isinstance(raw, str):
        return raw.strip() != ""
    return True


def day_has_readings(stored: dict | None) -> bool:
    """True when this day has any captured reading, including a typed zero."""
    if not stored:
        return False
    return any(_stored_reading_present(stored.get(field.key)) for field in READING_FIELDS)


def latest_day_with_readings(session) -> date | None:
    rows = (
        session.query(AdDailyEntry.entry_date, AdDailyEntry.readings_json)
        .order_by(AdDailyEntry.entry_date.desc())
        .all()
    )
    for entry_date, readings_json in rows:
        if day_has_readings(_loads(readings_json)):
            return _as_date(entry_date)
    return None


def reading_dashboard(session) -> dict:
    """Tiles for readings outside saved limits on the latest day with readings.

    The figure is the same one Daily Readings colours. Temperatures, levels
    and feedrate are rounded to a whole number. Hours and meter outputs are
    today minus the previous day, or 0 when today is 0 or blank. Equal to a
    limit is inside. A side with no saved limit is not checked.
    """
    day = latest_day_with_readings(session)
    if day is None:
        return {"date": None, "iso": "", "label": "", "tiles": []}
    row = session.query(AdDailyEntry).filter_by(entry_date=day).one_or_none()
    readings = _loads(row.readings_json) if row else {}
    previous = (
        session.query(AdDailyEntry)
        .filter_by(entry_date=day - timedelta(days=1))
        .one_or_none()
    )
    previous_readings = _loads(previous.readings_json) if previous else {}
    parameters = load_reading_parameters(session)
    tiles = []
    for field in READING_FIELDS:
        if calc_kind(field) == "":
            continue
        figure = calculated_figure(
            field,
            readings.get(field.key),
            previous_readings.get(field.key),
            previous is not None,
        )
        bound = parameters.get(field.key) or {}
        tone = limit_tone(figure, bound.get("low"), bound.get("high"))
        if tone == "above":
            limit_label = bound.get("high_label") or _limit_label(bound.get("high"))
            note = f"Above the high of {limit_label}"
        elif tone == "below":
            limit_label = bound.get("low_label") or _limit_label(bound.get("low"))
            note = f"Below the low of {limit_label}"
        else:
            continue
        tiles.append(
            {
                "key": field.key,
                "code": field.code,
                "label": field.label,
                "unit": field.unit,
                "figure": str(figure),
                "tone": tone,
                "colour": limit_colour(field, tone),
                "note": note,
            }
        )
    return {
        "date": day,
        "iso": day.isoformat(),
        "label": day.strftime("%A %-d %b %Y"),
        "tiles": tiles,
    }


def _meter_difference(today, yesterday, has_previous_day: bool) -> Decimal | None:
    """Daily meter movement before it is rounded for display.

    Blank or zero today is 0. A non-zero today with no previous calendar day
    stays unknown. A missing yesterday counts as 0, the same rule as the
    calculated Daily Readings row.
    """
    today_number = _as_decimal(today)
    if today_number is None or today_number == 0:
        return Decimal(0)
    if not has_previous_day:
        return None
    yesterday_number = _as_decimal(yesterday)
    if yesterday_number is None:
        yesterday_number = Decimal(0)
    return today_number - yesterday_number


def _heat_text(value: Decimal | None) -> str | None:
    """Two decimal places, halves away from zero, matching the sheet's 12.20."""
    if value is None:
        return None
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{rounded:.2f}"


def _heat_meters_recorded(readings: dict) -> bool:
    """True when this day stored a produced or used heat meter."""
    for _label, key, role in HEAT_BALANCE_ROWS:
        if role not in ("produced", "use"):
            continue
        if readings.get(key) not in (None, ""):
            return True
    return False


def _produced_and_used(
    readings: dict,
    previous_readings: dict,
    has_previous: bool,
    produced_key: tuple[str, ...],
    use_keys: tuple[str, ...],
    uses_incomplete: bool,
) -> tuple[Decimal | None, Decimal | None]:
    """Daily Produced and Used. A day with no heat meter stays unknown.

    On a day that did record a heat meter, a blank meter is still no
    movement, the same rule as the calculated Daily Readings row.
    """
    if not produced_key or not _heat_meters_recorded(readings):
        return None, None
    produced_raw = _meter_difference(
        readings.get(produced_key[0]),
        previous_readings.get(produced_key[0]),
        has_previous,
    )
    use_parts = [
        _meter_difference(readings.get(key), previous_readings.get(key), has_previous)
        for key in use_keys
    ]
    if uses_incomplete or any(part is None for part in use_parts):
        used_raw = None
    else:
        used_raw = sum(use_parts, Decimal(0))
    return produced_raw, used_raw


def _used_percent(produced: str | None, used: str | None) -> str | None:
    if produced is None or used is None or Decimal(produced) == 0:
        return None
    return _heat_text((Decimal(used) / Decimal(produced)) * Decimal(100))


def _reading_day(pair: tuple[Decimal | None, Decimal | None]) -> bool:
    """A heat reading is a day with both a Produced and a Used figure."""
    return pair[0] is not None and pair[1] is not None


def _trailing_heat_pair(
    series: list[tuple[Decimal | None, Decimal | None]],
    index: int,
    window: int,
) -> tuple[Decimal | None, Decimal | None]:
    """Mean Produced and Used over this day and earlier days that have both.

    The two means use the same days. A day missing either figure is skipped,
    not counted as zero. If this day is missing either figure, it stays off
    the line.
    """
    if index < 0 or index >= len(series) or not _reading_day(series[index]):
        return None, None
    values = [series[index]]
    cursor = index - 1
    while cursor >= 0 and len(values) < window:
        if _reading_day(series[cursor]):
            values.append(series[cursor])
        cursor -= 1
    count = Decimal(len(values))
    produced = sum((pair[0] for pair in values), Decimal(0)) / count
    used = sum((pair[1] for pair in values), Decimal(0)) / count
    return produced, used


def _apply_trailing_heat_average(
    points: list[dict],
    series: list[tuple[Decimal | None, Decimal | None]],
    earliest: date,
    start: date,
) -> None:
    """Replace Produced, Used and % Used with a trailing average of readings.

    % Used is recalculated from the averaged volumes. The percentage itself
    is not averaged. Days before the visible range still count, so the first
    day of the slider is levelled with the days that led into it.
    """
    offset = (start - earliest).days
    for index, point in enumerate(points):
        produced_raw, used_raw = _trailing_heat_pair(series, offset + index, HEAT_AVERAGE_DAYS)
        produced = _heat_text(produced_raw)
        used = _heat_text(used_raw)
        point["produced"] = produced
        point["used"] = used
        point["percent_used"] = _used_percent(produced, used)


def heat_balance_unmapped() -> list[str]:
    """Sheet rows that are not an existing meter output reading."""
    missing = []
    for label, key, _role in HEAT_BALANCE_ROWS:
        field = READING_BY_KEY.get(key)
        if field is None or field.group != "Meter output readings":
            missing.append(label)
    return missing


def _heat_balance_keys(role: str) -> tuple[str, ...]:
    unmapped = set(heat_balance_unmapped())
    return tuple(
        key
        for label, key, row_role in HEAT_BALANCE_ROWS
        if row_role == role and label not in unmapped
    )


# The dashboard graph opens on this many days, ending today.
HEAT_GRAPH_DAYS = 30
# Produced and Used on the heat graph are each averaged over this many
# days that have a reading, ending on the day itself.
HEAT_AVERAGE_DAYS = 3

# Biogas leaving the plant through the meters already stored. There is no
# separate biogas-produced reading.
GAS_YIELD_KEYS = ("chp_gas_flow", "biogas_boiler_1_gas", "biogas_boiler_2_gas")
GAS_YIELD_NOTE = "CHP and boiler gas meters, today minus yesterday."
PLANT_EFFICIENCY_NOTE = "Heat used divided by heat produced."
FEED_COST_NOTE = "Feed quantities at the price in force that day."
# CHP 1 is the cumulative export meter "CHP 1 Export (733) Meter" (fit_meter, kWh).
# CHP 2 is "CHP 2 Export KW" (chp_2_export). KW per hour is the day's movement
# on both, added together and divided by 24. The ring fills to 1000 kW.
KW_EXPORT_KEYS = ("fit_meter", "chp_2_export")
KW_PER_HOUR_NOTE = "CHP 1 and CHP 2 export, today minus yesterday, divided by 24."
KW_RING_MAX = Decimal(1000)
DIGESTER_TEMP_KEYS = ("tt1", "tt2", "tt3")
GAS_HOLDER_KEYS = ("digestate_gas_holder", "lt8")
LIMIT_LOW_COLOUR = "#0b3d91"
LIMIT_HIGH_COLOUR = "#9d1420"


def _parse_iso_day(raw) -> date | None:
    if not raw:
        return None
    text = str(raw).strip()
    if len(text) < 10 or text[4] != "-" or text[7] != "-":
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _first_heat_day(session) -> date | None:
    """Earliest stored day that has one of the heat meters."""
    watched = tuple(key for _label, key, _role in HEAT_BALANCE_ROWS if key in READING_BY_KEY)
    rows = (
        session.query(AdDailyEntry.entry_date, AdDailyEntry.readings_json)
        .order_by(AdDailyEntry.entry_date.asc())
        .all()
    )
    for entry_date, raw in rows:
        readings = _loads(raw)
        if any(key in readings and readings.get(key) not in (None, "") for key in watched):
            return _as_date(entry_date)
    return None


def _heat_day_label(day: date, start: date, end: date) -> str:
    if start.year != end.year:
        return f"{day.day} {day.strftime('%b %Y')}"
    return f"{day.day} {day.strftime('%b')}"


def _summary_day_label(day: date) -> str:
    return f"{day.day} {day.strftime('%b %Y')}"


def _blank_tile(note: str, unit: str) -> dict:
    return {"value": None, "unit": unit, "day": "", "iso": "", "note": note}


def _blank_summary() -> dict:
    return {
        "kw_per_hour": _kw_tile(None),
        "gas_yield": _blank_tile(GAS_YIELD_NOTE, "m³/day"),
        "plant_efficiency": _blank_tile(PLANT_EFFICIENCY_NOTE, "%"),
        "feed_cost": _blank_tile(FEED_COST_NOTE, "£"),
    }


def _tile_from(point, key: str, unit: str, note: str, grouped: bool = False) -> dict:
    if point is None:
        return _blank_tile(note, unit)
    raw = point.get(key)
    if raw in (None, ""):
        value = None
    elif grouped:
        value = f"{int(raw):,}"
    else:
        value = raw
    return {
        "value": value,
        "unit": unit,
        "day": point.get("day_label") or "",
        "iso": point.get("iso") or "",
        "note": note,
    }


def _rounded_text(key: str, readings: dict) -> str | None:
    figure = calculated_figure(READING_BY_KEY[key], readings.get(key), None, False)
    if figure is None:
        return None
    return str(figure)


def _gas_meter_present(readings: dict) -> bool:
    return any(key in readings and readings.get(key) not in (None, "") for key in GAS_YIELD_KEYS)


def _chp_export_present(readings: dict) -> bool:
    return any(key in readings and readings.get(key) not in (None, "") for key in KW_EXPORT_KEYS)


def _gas_yield_text(readings: dict, previous: dict, has_previous: bool) -> str | None:
    """Whole m³ for the day. Unknown when a non-zero meter has no previous day."""
    parts = [
        _meter_difference(readings.get(key), previous.get(key), has_previous) for key in GAS_YIELD_KEYS
    ]
    if any(part is None for part in parts):
        return None
    return str(round_half_away_from_zero(sum(parts, Decimal(0))))


def _kw_per_hour_text(readings: dict, previous: dict, has_previous: bool) -> str | None:
    """One decimal kW. Unknown when a non-zero export meter has no previous day."""
    parts = [
        _meter_difference(readings.get(key), previous.get(key), has_previous) for key in KW_EXPORT_KEYS
    ]
    if any(part is None for part in parts):
        return None
    per_hour = sum(parts, Decimal(0)) / Decimal(24)
    rounded = per_hour.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{rounded:.1f}"


def _plain_limit(value):
    if value is None:
        return None
    number = float(value)
    if number.is_integer():
        return int(number)
    return number


def _limit_lines(keys: tuple[str, ...], parameters: dict) -> list[dict]:
    """One Low and one High when every series shares them. Otherwise name each."""
    lines = []
    for side, word, colour in (
        ("low", "Low", LIMIT_LOW_COLOUR),
        ("high", "High", LIMIT_HIGH_COLOUR),
    ):
        present = []
        for key in keys:
            value = _plain_limit((parameters.get(key) or {}).get(side))
            if value is not None:
                present.append((key, value))
        if not present:
            continue
        unique = {value for _key, value in present}
        if len(unique) == 1 and len(present) == len(keys):
            lines.append({"label": word, "value": present[0][1], "color": colour})
            continue
        grouped: dict = {}
        for key, value in present:
            grouped.setdefault(value, []).append(key)
        for value, group in grouped.items():
            names = []
            for key in group:
                field = READING_BY_KEY[key]
                names.append(field.code or field.label)
            label = word if len(group) == len(keys) else f"{' and '.join(names)} {word.lower()}"
            lines.append({"label": label, "value": value, "color": colour})
    return lines


def _plant_charts(parameters: dict, range_label: str) -> list[dict]:
    return [
        {
            "id": "ad-temp-chart",
            "title": "Digester temperature",
            "y": "°C",
            "aria": f"Digester temperature by date, with low and high limits, {range_label}",
            "series": [
                {"key": "tt1", "label": "TT1", "color": "#2f6b45"},
                {"key": "tt2", "label": "TT2", "color": "#1d4f91"},
                {"key": "tt3", "label": "TT3", "color": "#7a4ea3"},
            ],
            "limits": _limit_lines(DIGESTER_TEMP_KEYS, parameters),
        },
        {
            "id": "ad-gas-holder-chart",
            "title": "Gas holder level",
            "y": "%",
            "aria": f"Gas holder level by date, {range_label}",
            "series": [
                {"key": "digestate_gas_holder", "label": "Digestate", "color": "#2f6b45"},
                {"key": "lt8", "label": "Combined", "color": "#1d4f91"},
            ],
            "limits": [],
        },
        {
            "id": "ad-feedrate-chart",
            "title": "Feedrate",
            "y": "kg/day",
            "aria": f"Feedrate by date, {range_label}",
            "series": [{"key": "feedrate_hmi", "label": "Feedrate", "color": "#2f6b45"}],
            "limits": [],
        },
    ]


def _grouped_tenths(value: Decimal) -> str:
    sign = "-" if value < 0 else ""
    whole, frac = f"{abs(value):.1f}".split(".")
    return f"{sign}{int(whole):,}.{frac}"


def _kw_tone(shown: Decimal) -> str:
    """Green above 950, amber above 900, red at 900 and below."""
    if shown > Decimal(950):
        return "green"
    if shown > Decimal(900):
        return "amber"
    return "red"


def _kw_fill(shown: Decimal) -> float:
    """How full the ring is, as a percent of 1000 kW."""
    if shown <= 0:
        return 0.0
    percent = shown / KW_RING_MAX * Decimal(100)
    if percent > 100:
        percent = Decimal(100)
    return float(percent.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _kw_tile(point) -> dict:
    if point is None or point.get("kw_per_hour") in (None, ""):
        tile = _blank_tile(KW_PER_HOUR_NOTE, "kW")
        tile["tone"] = "unknown"
        tile["fill"] = 0
        return tile
    shown = Decimal(str(point["kw_per_hour"]))
    return {
        "value": _grouped_tenths(shown),
        "unit": "kW",
        "day": point.get("day_label") or "",
        "iso": point.get("iso") or "",
        "note": KW_PER_HOUR_NOTE,
        "tone": _kw_tone(shown),
        "fill": _kw_fill(shown),
    }


def _grouped_pounds(text: str | None) -> str | None:
    if not text:
        return None
    whole, frac = text.split(".")
    sign = ""
    if whole.startswith("-"):
        sign = "-"
        whole = whole[1:]
    return f"{sign}{int(whole):,}.{frac}"


def _dashboard_summary(points: list[dict]) -> dict:
    gas_point = next((point for point in reversed(points) if point.get("gas_present")), None)
    efficiency_point = next(
        (point for point in reversed(points) if point.get("percent_used") not in (None, "")),
        None,
    )
    cost_point = next(
        (point for point in reversed(points) if point.get("feed_cost") not in (None, "")),
        None,
    )
    kw_point = next((point for point in reversed(points) if point.get("kw_present")), None)
    feed_cost = _tile_from(cost_point, "feed_cost", "£", FEED_COST_NOTE)
    feed_cost["value"] = _grouped_pounds(feed_cost["value"])
    return {
        "kw_per_hour": _kw_tile(kw_point),
        "gas_yield": _tile_from(gas_point, "gas_yield", "m³/day", GAS_YIELD_NOTE, grouped=True),
        "plant_efficiency": _tile_from(efficiency_point, "percent_used", "%", PLANT_EFFICIENCY_NOTE),
        "feed_cost": feed_cost,
    }


def _pence(pounds: Decimal) -> int:
    return int((pounds * Decimal(100)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _pounds_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{rounded:.2f}"


def _price_input(pence: int) -> str:
    text = _pounds_text(Decimal(pence) / Decimal(100)) or "0.00"
    if text.endswith(".00"):
        return text[:-3]
    return text


def _feed_quantity(raw) -> Decimal | None:
    if raw is None or raw == "":
        return None
    text = str(raw).strip().replace(",", "")
    if text == "":
        return None
    try:
        number = Decimal(text)
    except Exception:
        return None
    if not number.is_finite():
        return None
    return number


def _price_in_force(periods: list[tuple[date, Decimal]], day: date) -> Decimal | None:
    chosen = None
    for start, price in periods:
        if start <= day:
            chosen = price
        else:
            break
    return chosen


def feed_cost_pounds(feeds: dict, priced: dict[str, list[tuple[date, Decimal]]], day: date) -> Decimal | None:
    """Cost recorded quantities with the price in force that day.

    A blank cell is not a quantity. A feed with no price on or before the
    day is left out. Milk, crisps, slurry, residue and ferric hydroxide have
    no seeded price, so they never add to the total.
    """
    total = Decimal(0)
    used = False
    for key, _pounds, basis, _label in FEED_PRICE_SEEDS:
        quantity = _feed_quantity((feeds or {}).get(key))
        if quantity is None:
            continue
        price = _price_in_force(priced.get(key) or [], day)
        if price is None:
            continue
        used = True
        if basis == "tonne":
            total += (quantity / Decimal(1000)) * price
        else:
            total += quantity * price
    if not used:
        return None
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def ensure_feed_prices(session) -> int:
    """Insert sheet prices that are not stored yet. Saved rows stay as they are."""
    existing = {row.feed_key for row in session.query(AdFeedPrice.feed_key).all()}
    added = 0
    for key, pounds, _basis, _label in FEED_PRICE_SEEDS:
        if key in existing:
            continue
        session.add(
            AdFeedPrice(
                feed_key=key,
                effective_date=FEED_PRICE_OPENING,
                price_pence=_pence(Decimal(pounds)),
                updated_by="",
            )
        )
        added += 1
    if added:
        session.flush()
    return added


def load_feed_prices(session) -> dict[str, list[tuple[date, Decimal]]]:
    """Prices for each feed, oldest start date first."""
    ensure_feed_prices(session)
    rows = (
        session.query(AdFeedPrice)
        .order_by(AdFeedPrice.effective_date.asc(), AdFeedPrice.id.asc())
        .all()
    )
    found = {key: [] for key, _pounds, _basis, _label in FEED_PRICE_SEEDS}
    for row in rows:
        if row.feed_key not in found:
            continue
        found[row.feed_key].append((row.effective_date, Decimal(row.price_pence) / Decimal(100)))
    return found


def feed_price_editor_rows(session) -> list[dict]:
    ensure_feed_prices(session)
    rows = (
        session.query(AdFeedPrice)
        .order_by(AdFeedPrice.effective_date.asc(), AdFeedPrice.id.asc())
        .all()
    )
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row.feed_key, []).append(
            {
                "id": row.id,
                "price": _price_input(row.price_pence),
                "starts": row.effective_date.isoformat(),
            }
        )
    editor = []
    for key, _pounds, basis, label in FEED_PRICE_SEEDS:
        editor.append(
            {
                "key": key,
                "label": label,
                "unit": "£/t" if basis == "tonne" else "£",
                "periods": grouped.get(key) or [],
                "new_price": "",
                "new_starts": "",
            }
        )
    return editor


def _parse_price_fields(label: str, price_raw, date_raw, errors: list[str]):
    price_text = "" if price_raw is None else str(price_raw).strip()
    date_text = "" if date_raw is None else str(date_raw).strip()
    if price_text == "" and date_text == "":
        return None
    start = _parse_iso_day(date_text) if date_text else None
    if date_text and start is None:
        errors.append(f"{label} needs a start date as YYYY-MM-DD.")
    if price_text == "":
        errors.append(f"{label} needs a price.")
        return None
    try:
        pounds = Decimal(price_text.replace(",", ""))
    except Exception:
        errors.append(f"{label} needs a price.")
        return None
    if not pounds.is_finite() or pounds < 0:
        errors.append(f"{label} needs a price of zero or more.")
        return None
    if start is None:
        return None
    return start, _pence(pounds)


def feed_price_rows_from_form(source) -> list[dict]:
    """Keep a rejected save on the form."""
    rows = []
    for key, _pounds, basis, label in FEED_PRICE_SEEDS:
        ids = []
        prefix = f"price_{key}_"
        for form_key in source.keys():
            if not str(form_key).startswith(prefix):
                continue
            id_text = str(form_key)[len(prefix):]
            if id_text.isdigit():
                ids.append(int(id_text))
        periods = []
        for row_id in sorted(ids):
            periods.append(
                {
                    "id": row_id,
                    "price": "" if source.get(f"price_{key}_{row_id}") is None else str(source.get(f"price_{key}_{row_id}")),
                    "starts": "" if source.get(f"starts_{key}_{row_id}") is None else str(source.get(f"starts_{key}_{row_id}")),
                }
            )
        rows.append(
            {
                "key": key,
                "label": label,
                "unit": "£/t" if basis == "tonne" else "£",
                "periods": periods,
                "new_price": "" if source.get(f"price_{key}_new") is None else str(source.get(f"price_{key}_new")),
                "new_starts": "" if source.get(f"starts_{key}_new") is None else str(source.get(f"starts_{key}_new")),
            }
        )
    return rows


def save_feed_prices(session, source, updated_by: str = "") -> None:
    """Store price periods. A new start date does not change an earlier one.

    The same start date updates that period's price. Clearing a stored price
    is refused, so a save cannot drop a day onto no price by accident.
    """
    ensure_feed_prices(session)
    errors: list[str] = []
    submitted: dict[str, list[tuple[int | None, date, int]]] = {}
    for key, _pounds, _basis, label in FEED_PRICE_SEEDS:
        rows = []
        prefix = f"price_{key}_"
        ids = []
        for form_key in source.keys():
            if not str(form_key).startswith(prefix):
                continue
            id_text = str(form_key)[len(prefix):]
            if id_text.isdigit():
                ids.append(int(id_text))
        for row_id in ids:
            price_raw = source.get(f"price_{key}_{row_id}")
            date_raw = source.get(f"starts_{key}_{row_id}")
            if str(price_raw or "").strip() == "" and str(date_raw or "").strip() == "":
                errors.append(f"{label} needs a price and the date it starts.")
                continue
            parsed = _parse_price_fields(label, price_raw, date_raw, errors)
            if parsed is not None:
                rows.append((row_id, parsed[0], parsed[1]))
        new_price = source.get(f"price_{key}_new", "")
        new_starts = source.get(f"starts_{key}_new", "")
        if str(new_price or "").strip() or str(new_starts or "").strip():
            parsed = _parse_price_fields(label, new_price, new_starts, errors)
            if parsed is not None:
                rows.append((None, parsed[0], parsed[1]))
        submitted[key] = rows
    if errors:
        raise AdDailyError(" ".join(errors))

    existing = {row.id: row for row in session.query(AdFeedPrice).all()}
    now = datetime.now(timezone.utc)
    who = (updated_by or "")[:255]
    for key, rows in submitted.items():
        label = FEED_PRICE_BY_KEY[key][2]
        by_date: dict[date, tuple[int | None, int]] = {}
        for row_id, start, pence in rows:
            if row_id is not None:
                stored = existing.get(row_id)
                if stored is None or stored.feed_key != key:
                    raise AdDailyError(f"{label} could not be saved.")
            previous = by_date.get(start)
            if previous is not None and previous[0] is not None and row_id is not None:
                raise AdDailyError(
                    f"{label} already has a price starting on {start.strftime('%-d %b %Y')}."
                )
            if previous is not None and previous[0] is None and row_id is not None:
                by_date[start] = (row_id, pence)
                continue
            if previous is not None and row_id is None and previous[0] is not None:
                by_date[start] = (previous[0], pence)
                continue
            if previous is not None:
                raise AdDailyError(
                    f"{label} already has a price starting on {start.strftime('%-d %b %Y')}."
                )
            by_date[start] = (row_id, pence)
        for start, (row_id, pence) in by_date.items():
            if row_id is None:
                session.add(
                    AdFeedPrice(
                        feed_key=key,
                        effective_date=start,
                        price_pence=pence,
                        updated_at=now,
                        updated_by=who,
                    )
                )
                continue
            stored = existing[row_id]
            stored.effective_date = start
            stored.price_pence = pence
            stored.updated_at = now
            stored.updated_by = who
    session.flush()


def heat_balance_chart(session, raw_from=None, raw_to=None, today: date | None = None) -> dict:
    """Produced, Used and % Used for each day in the selected range.

    The graph opens on the last 30 days. From and To can move between the
    first stored heat reading and today. Produced is today's CHP heat meter
    minus yesterday's. Used is the same daily movement for Boiler 1, the
    dryer and the three digesters, added together. The graph plots each of
    those as a trailing average of that day and the previous two days that
    have a reading. A day with no heat reading stays out of the average and
    off the line. It is not treated as zero. % Used is the averaged Used
    divided by the averaged Produced. On a day that did record a heat meter,
    a blank meter counts as no movement. The pasteuriser meter is not added.

    The same days carry digester temperature, both gas holder levels and
    feedrate. Gas Yield is the CHP gas flow meter plus the two biogas boiler
    gas flows. Plant Efficiency is that day's own % Used, before the graph
    average. Feed cost uses the price in force on that day. KW per hour is
    the CHP 1 export meter plus the CHP 2 export meter, today minus
    yesterday, divided by 24.
    """
    today = _as_date(today) if today is not None else date.today()
    earliest = _first_heat_day(session)
    if earliest is None:
        return {
            "range_label": "",
            "unmapped": heat_balance_unmapped(),
            "points": [],
            "slider": None,
            "summary": _blank_summary(),
            "charts": [],
        }
    latest = today if earliest <= today else earliest
    default_end = today if earliest <= today else earliest
    default_start = default_end - timedelta(days=HEAT_GRAPH_DAYS - 1)
    start = _parse_iso_day(raw_from) or default_start
    end = _parse_iso_day(raw_to) or default_end
    start = min(max(start, earliest), latest)
    end = min(max(end, earliest), latest)
    if start > end:
        start, end = end, start
    produced_key = _heat_balance_keys("produced")
    use_keys = _heat_balance_keys("use")
    unmapped = set(heat_balance_unmapped())
    uses_incomplete = any(label in unmapped for label, _key, role in HEAT_BALANCE_ROWS if role == "use")
    # The average looks back past the slider, and the first visible day's gas
    # yield still needs the calendar day before the range.
    history_from = min(earliest, start - timedelta(days=1))
    rows = (
        session.query(AdDailyEntry)
        .filter(AdDailyEntry.entry_date >= history_from)
        .filter(AdDailyEntry.entry_date <= end)
        .all()
    )
    by_date = {}
    for row in rows:
        by_date[row.entry_date] = (_loads(row.readings_json), _loads(row.feeds_json))
    priced = load_feed_prices(session)
    heat_series: list[tuple[Decimal | None, Decimal | None]] = []
    if produced_key:
        day = earliest
        while day <= end:
            stored = by_date.get(day)
            readings = stored[0] if stored is not None else {}
            previous = by_date.get(day - timedelta(days=1))
            previous_readings = previous[0] if previous is not None else {}
            heat_series.append(
                _produced_and_used(
                    readings,
                    previous_readings,
                    previous is not None,
                    produced_key,
                    use_keys,
                    uses_incomplete,
                )
            )
            day += timedelta(days=1)
    points = []
    if produced_key:
        day = start
        while day <= end:
            stored = by_date.get(day)
            readings, feeds = stored if stored is not None else ({}, {})
            previous = by_date.get(day - timedelta(days=1))
            previous_readings = previous[0] if previous is not None else {}
            has_previous = previous is not None
            produced_raw, used_raw = heat_series[(day - earliest).days]
            produced = _heat_text(produced_raw)
            used = _heat_text(used_raw)
            points.append(
                {
                    "iso": day.isoformat(),
                    "label": _heat_day_label(day, start, end),
                    "day_label": _summary_day_label(day),
                    "produced": produced,
                    "used": used,
                    "percent_used": _used_percent(produced, used),
                    "tt1": _rounded_text("tt1", readings),
                    "tt2": _rounded_text("tt2", readings),
                    "tt3": _rounded_text("tt3", readings),
                    "digestate_gas_holder": _rounded_text("digestate_gas_holder", readings),
                    "lt8": _rounded_text("lt8", readings),
                    "feedrate_hmi": _rounded_text("feedrate_hmi", readings),
                    "gas_present": _gas_meter_present(readings),
                    "gas_yield": _gas_yield_text(readings, previous_readings, has_previous),
                    "kw_present": _chp_export_present(readings),
                    "kw_per_hour": _kw_per_hour_text(readings, previous_readings, has_previous),
                    "feed_cost": _pounds_text(feed_cost_pounds(feeds, priced, day)),
                }
            )
            day += timedelta(days=1)
    # Tiles keep the day's own % Used. The graph then levels Produced and Used.
    summary = _dashboard_summary(points)
    if points:
        _apply_trailing_heat_average(points, heat_series, earliest, start)
    range_label = _sheet_range_label(start, end)
    return {
        "range_label": range_label,
        "unmapped": heat_balance_unmapped(),
        "points": points,
        "slider": {
            "earliest": earliest.isoformat(),
            "latest": latest.isoformat(),
            "from": start.isoformat(),
            "to": end.isoformat(),
        },
        "summary": summary,
        "charts": _plant_charts(load_reading_parameters(session), range_label),
    }


def _limit_label(value) -> str:
    if value is None:
        return ""
    return format_quantity(value)


def load_reading_parameters(session) -> dict[str, dict]:
    rows = session.query(AdReadingParameter).all()
    found = {}
    for row in rows:
        if row.field_key not in PARAMETER_KEYS:
            continue
        low = None if row.low_value is None else float(row.low_value)
        high = None if row.high_value is None else float(row.high_value)
        found[row.field_key] = {
            "low": low,
            "high": high,
            "low_label": _limit_label(low),
            "high_label": _limit_label(high),
        }
    return found


def ensure_reading_parameters(session) -> int:
    """Insert spreadsheet limits that are not stored yet. Saved rows stay as they are."""
    existing = {row.field_key for row in session.query(AdReadingParameter.field_key).all()}
    added = 0
    for key, low, high in PARAMETER_SEEDS:
        if key in existing:
            continue
        session.add(
            AdReadingParameter(
                field_key=key,
                low_value=None if low is None else float(low),
                high_value=None if high is None else float(high),
                updated_by="",
            )
        )
        added += 1
    if added:
        session.flush()
    return added


def parameter_editor_rows(values: dict) -> list[dict]:
    rows = []
    current = None
    for key, _low, _high in PARAMETER_SEEDS:
        field = READING_BY_KEY[key]
        if field.group != current:
            current = field.group
            rows.append({"kind": "group", "name": current})
        raw = values.get(key) or {}
        rows.append(
            {
                "kind": "field",
                "key": key,
                "code": field.code,
                "label": field.label,
                "unit": field.unit,
                "low": raw.get("low", ""),
                "high": raw.get("high", ""),
            }
        )
    return rows


def parameter_inputs_from_store(stored: dict) -> dict[str, dict]:
    values = {}
    for key, _low, _high in PARAMETER_SEEDS:
        row = stored.get(key) or {}
        values[key] = {"low": row.get("low_label", ""), "high": row.get("high_label", "")}
    return values


def parameter_inputs_from_form(source) -> dict[str, dict]:
    values = {}
    for key, _low, _high in PARAMETER_SEEDS:
        low = source.get(f"low_{key}", "")
        high = source.get(f"high_{key}", "")
        values[key] = {
            "low": "" if low is None else str(low).strip(),
            "high": "" if high is None else str(high).strip(),
        }
    return values


def save_reading_parameters(session, source, updated_by: str = "") -> dict[str, dict]:
    """Store edited limits. Does not read or write daily readings."""
    cleaned = []
    errors = []
    for key, _low, _high in PARAMETER_SEEDS:
        field = READING_BY_KEY[key]
        name = _field_name(field)
        parsed = {}
        present = False
        for side, label in (("low", "Low"), ("high", "High")):
            form_key = f"{side}_{key}"
            if form_key not in source:
                continue
            present = True
            raw = source.get(form_key, "")
            text = "" if raw is None else str(raw).strip()
            if text == "":
                parsed[side] = None
                continue
            try:
                parsed[side] = parse_number(text)
            except AdDailyError:
                errors.append(f"{label} for {name} needs a number.")
        if present:
            cleaned.append((key, parsed))
    if errors:
        raise AdDailyError(" ".join(errors))

    existing = {row.field_key: row for row in session.query(AdReadingParameter).all()}
    now = datetime.now(timezone.utc)
    who = (updated_by or "")[:255]
    for key, parsed in cleaned:
        row = existing.get(key)
        if row is None:
            row = AdReadingParameter(field_key=key)
            session.add(row)
            existing[key] = row
        if "low" in parsed:
            row.low_value = None if parsed["low"] is None else float(parsed["low"])
        if "high" in parsed:
            row.high_value = None if parsed["high"] is None else float(parsed["high"])
        row.updated_at = now
        row.updated_by = who
    session.flush()
    return load_reading_parameters(session)


def _add_months(month_start: date, count: int) -> date:
    index = month_start.year * 12 + (month_start.month - 1) + count
    year, month_index = divmod(index, 12)
    return date(year, month_index + 1, 1)


def _month_key(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _parse_month_key(raw: str | None) -> date | None:
    if not raw:
        return None
    text = str(raw).strip()
    if len(text) < 7 or text[4] != "-":
        return None
    year_text, month_text = text[:4], text[5:7]
    if not (year_text.isdigit() and month_text.isdigit()):
        return None
    year, month = int(year_text), int(month_text)
    if year < 2000 or year > 2100 or month < 1 or month > 12:
        return None
    return date(year, month, 1)


def _month_last_day(month_start: date, today: date) -> date:
    last = _add_months(month_start, 1) - timedelta(days=1)
    if (month_start.year, month_start.month) == (today.year, today.month):
        return min(last, today)
    return last


def resolve_sheet_window(session, raw_from, raw_to, today: date | None = None) -> dict:
    """Month slider bounds. The default is last month plus the current month.

    The current month stops on today, so the newest column is the latest day.
    """
    today = _as_date(today) if today is not None else date.today()
    current = today.replace(day=1)
    default_from = _add_months(current, -1)
    first = (
        session.query(AdDailyEntry.entry_date)
        .order_by(AdDailyEntry.entry_date.asc())
        .limit(1)
        .scalar()
    )
    if isinstance(first, datetime):
        first = first.date()
    earliest = default_from
    if isinstance(first, date):
        earliest = min(first.replace(day=1), default_from)
    if earliest > current:
        earliest = current

    months = []
    cursor = earliest
    while cursor <= current:
        months.append({"iso": _month_key(cursor), "label": cursor.strftime("%b %Y")})
        cursor = _add_months(cursor, 1)

    start_month = _parse_month_key(raw_from) or default_from
    end_month = _parse_month_key(raw_to) or current
    start_month = min(max(start_month, earliest), current)
    end_month = min(max(end_month, earliest), current)
    if start_month > end_month:
        start_month, end_month = end_month, start_month
    start = start_month
    end = _month_last_day(end_month, today)
    if end < start:
        end = start
    return {
        "months": months,
        "from": _month_key(start_month),
        "to": _month_key(end_month),
        "start": start,
        "end": end,
    }


def _sheet_range_label(start: date, end: date) -> str:
    if start == end:
        return f"{start.day} {start.strftime('%b %Y')}"
    if start.year == end.year and start.month == end.month:
        return f"{start.day}–{end.day} {end.strftime('%b %Y')}"
    if start.year == end.year:
        return f"{start.day} {start.strftime('%b')} – {end.day} {end.strftime('%b %Y')}"
    return f"{start.day} {start.strftime('%b %Y')} – {end.day} {end.strftime('%b %Y')}"


def reading_sheet_rows() -> list[dict]:
    """Daily Readings rows: weather, time, initials, then the blank-sheet groups.

    The historical sheet puts weather, time and initials under the date, then
    gas, temperatures, tank levels and meter hours. Meter output readings follow
    the meter hours, as they do on the sheet.
    """
    head = ("weather", "time", "initials")
    rows = [{"kind": "field", "field": READING_BY_KEY[key]} for key in head]
    current = None
    for field in READING_FIELDS:
        if field.key in head:
            continue
        if field.group != current:
            current = field.group
            rows.append({"kind": "group", "name": field.group})
        rows.append({"kind": "field", "field": field})
    return rows


def feed_sheet_columns() -> list[dict]:
    """Daily Feeds columns Mark scans: slurry, the additions beside it, solids."""
    by_key = {field.key: field for field in FEED_FIELDS}
    columns = []
    for key, computed in _FEED_SHEET_KEYS:
        if key == "cattle_slurry":
            columns.append(
                {
                    "key": key,
                    "label": "Cattle slurry",
                    "unit": "m³",
                    "kind": "number",
                    "computed": True,
                    "hint": "This day's slurry meter minus the day before",
                }
            )
            continue
        if key == "total_dry":
            columns.append(
                {
                    "key": key,
                    "label": "Total dry feed",
                    "unit": "kg",
                    "kind": "number",
                    "computed": True,
                    "hint": "Solid feeds added together",
                }
            )
            continue
        field = by_key[key]
        columns.append(
            {
                "key": field.key,
                "label": field.label,
                "unit": field.unit,
                "kind": field.kind,
                "computed": computed,
                "hint": "",
            }
        )
    for field in FEED_FIELDS:
        if field.group != "Solid feeds":
            continue
        columns.append(
            {
                "key": field.key,
                "label": field.label,
                "unit": field.unit,
                "kind": field.kind,
                "computed": False,
                "hint": "",
            }
        )
    return columns


def load_sheet(
    session,
    end_date,
    days: int = SHEET_DAYS,
    today: date | None = None,
    start_date=None,
) -> dict:
    """Days as columns for readings, and the same days as feed rows.

    The day before the window is loaded too, so the first day's cattle slurry
    still subtracts the previous meter. Columns stay oldest-first; the history
    pages show them newest-first so the latest day sits beside the names.
    """
    end = _as_date(end_date)
    today = _as_date(today) if today is not None else date.today()
    if start_date is not None:
        start = _as_date(start_date)
        if start > end:
            start = end
        span = (end - start).days + 1
    else:
        span = days if isinstance(days, int) and days > 0 else SHEET_DAYS
        start = end - timedelta(days=span - 1)
    rows = (
        session.query(AdDailyEntry)
        .filter(AdDailyEntry.entry_date >= start - timedelta(days=1))
        .filter(AdDailyEntry.entry_date <= end)
        .all()
    )
    by_date = {row.entry_date: row for row in rows}
    parameters = load_reading_parameters(session)
    feed_columns = feed_sheet_columns()
    feed_by_key = {field.key: field for field in FEED_FIELDS}
    columns = []
    for offset in range(span):
        day = start + timedelta(days=offset)
        row = by_date.get(day)
        readings = _loads(row.readings_json) if row else {}
        feeds = _loads(row.feeds_json) if row else {}
        previous = by_date.get(day - timedelta(days=1))
        previous_readings = _loads(previous.readings_json) if previous else {}
        previous_feeds = _loads(previous.feeds_json) if previous else {}
        has_previous = previous is not None
        cattle = cattle_slurry_today(feeds, previous_feeds)
        total = total_dry_feed(feeds)
        feed_cells = {}
        for column in feed_columns:
            key = column["key"]
            if key == "cattle_slurry":
                feed_cells[key] = format_quantity(cattle)
            elif key == "total_dry":
                feed_cells[key] = format_quantity(total)
            else:
                feed_cells[key] = _cell(feed_by_key[key], feeds)
        calculated_cells = {}
        calculated_tones = {}
        calculated_colours = {}
        for field in READING_FIELDS:
            if calc_kind(field) == "":
                calculated_cells[field.key] = _cell(field, readings)
                calculated_tones[field.key] = ""
                calculated_colours[field.key] = ""
                continue
            figure = calculated_figure(
                field,
                readings.get(field.key),
                previous_readings.get(field.key),
                has_previous,
            )
            if figure is None:
                calculated_cells[field.key] = ""
                calculated_tones[field.key] = ""
                calculated_colours[field.key] = ""
                continue
            calculated_cells[field.key] = str(figure)
            bound = parameters.get(field.key) or {}
            tone = limit_tone(figure, bound.get("low"), bound.get("high"))
            calculated_tones[field.key] = tone
            calculated_colours[field.key] = limit_colour(field, tone)
        columns.append(
            {
                "date": day,
                "iso": day.isoformat(),
                "weekday": day.strftime("%a"),
                "day_label": f"{day.day} {day.strftime('%b')}",
                "reading_cells": {field.key: _cell(field, readings) for field in READING_FIELDS},
                "calculated_cells": calculated_cells,
                "calculated_tones": calculated_tones,
                "calculated_colours": calculated_colours,
                "feed_cells": feed_cells,
                "has_entry": row is not None,
                "is_selected": day == end,
            }
        )
    return {
        "start": start,
        "end": end,
        "days": span,
        "columns": columns,
        "parameters": parameters,
        "feed_columns": feed_columns,
        "prev_end": (start - timedelta(days=1)).isoformat(),
        "next_end": (end + timedelta(days=span)).isoformat(),
        "range_label": _sheet_range_label(start, end),
        "has_entry": any(column["has_entry"] for column in columns),
        "can_later": end < today,
    }


def save_day(session, entry_date, *, readings=None, feeds=None, updated_by: str = "") -> dict:
    """Store one day's readings, feeds, or both. A section left as None is kept."""
    entry_date = _as_date(entry_date)
    cleaned_readings = None
    cleaned_feeds = None
    errors: list[str] = []
    if readings is not None:
        cleaned_readings, reading_errors = collect_values(READING_FIELDS, readings)
        errors.extend(reading_errors)
    if feeds is not None:
        cleaned_feeds, feed_errors = collect_values(FEED_FIELDS, feeds)
        errors.extend(feed_errors)
    if errors:
        raise AdDailyError(" ".join(errors))

    row = session.query(AdDailyEntry).filter_by(entry_date=entry_date).one_or_none()
    if row is None:
        row = AdDailyEntry(entry_date=entry_date, readings_json="{}", feeds_json="{}")
        session.add(row)
    if cleaned_readings is not None:
        previous = _loads(row.readings_json)
        for key in RETAINED_READING_KEYS:
            if key in previous and key not in cleaned_readings:
                cleaned_readings[key] = previous[key]
        row.readings_json = json.dumps(cleaned_readings)
    if cleaned_feeds is not None:
        row.feeds_json = json.dumps(cleaned_feeds)
    row.updated_at = datetime.now(timezone.utc)
    row.updated_by = (updated_by or "")[:255]
    session.flush()
    return load_day(session, entry_date)


def photo_schedule(session) -> dict[str, list[int]]:
    rows = session.query(AdPhotoSchedule).all()
    schedule: dict[str, list[int]] = {}
    for row in rows:
        if row.meter_key not in PHOTO_METER_KEYS:
            continue
        days = []
        for part in (row.weekdays or "").split(","):
            part = part.strip()
            if part.isdigit() and int(part) in range(7):
                days.append(int(part))
        if days:
            schedule[row.meter_key] = sorted(set(days))
    return schedule


def replace_photo_schedule(session, selected: dict) -> dict[str, list[int]]:
    """Replace the weekday photo list. Unknown meters and weekdays are ignored."""
    session.query(AdPhotoSchedule).delete(synchronize_session=False)
    now = datetime.now(timezone.utc)
    for key, days in (selected or {}).items():
        if key not in PHOTO_METER_KEYS:
            continue
        clean = []
        for day in days or []:
            try:
                number = int(day)
            except (TypeError, ValueError):
                continue
            if number in range(7) and number not in clean:
                clean.append(number)
        if not clean:
            continue
        session.add(
            AdPhotoSchedule(
                meter_key=key,
                weekdays=",".join(str(day) for day in sorted(clean)),
                updated_at=now,
            )
        )
    session.flush()
    return photo_schedule(session)


def meters_due_for_photo(schedule: dict, on_date) -> list[str]:
    """Meters the reading form should ask to photograph on this date.

    A meter is due when its schedule includes the date's weekday (Monday is 0).
    Order follows the blank template, not the order the schedule was saved in.
    """
    weekday = _as_date(on_date).weekday()
    due = []
    for field in PHOTO_METERS:
        days = schedule.get(field.key) or ()
        if weekday in days:
            due.append(field.key)
    return due


def sniff_image(data: bytes) -> str | None:
    if len(data) >= 3 and data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis"}:
            return "image/heic"
    return None


def _filename_type(filename: str) -> str | None:
    lower = (filename or "").lower()
    pairs = (
        (".jpeg", "image/jpeg"),
        (".jpg", "image/jpeg"),
        (".png", "image/png"),
        (".webp", "image/webp"),
        (".gif", "image/gif"),
        (".heic", "image/heic"),
        (".heif", "image/heif"),
    )
    for ext, ctype in pairs:
        if lower.endswith(ext):
            return ctype
    return None


def normalize_image(content_type: str, filename: str, data: bytes) -> str:
    if not data:
        raise AdDailyError("That photo is empty.")
    if len(data) > MAX_PHOTO_BYTES:
        raise AdDailyError("That photo is too large. Use one under 12 MB.")
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype == "image/jpg":
        ctype = "image/jpeg"
    if ctype not in IMAGE_TYPES:
        ctype = sniff_image(data) or _filename_type(filename) or ""
    if ctype not in IMAGE_TYPES:
        raise AdDailyError("Use a photo (JPEG, PNG, WEBP or HEIC).")
    return ctype


def _safe_filename(filename: str) -> str:
    name = (filename or "photo").replace("\\", "/").split("/")[-1]
    cleaned = "".join(ch for ch in name if ch.isalnum() or ch in "._- ")[:120].strip()
    return cleaned or "photo"


def save_photo(
    session,
    entry_date,
    meter_key: str,
    data: bytes,
    *,
    content_type: str = "",
    filename: str = "",
    created_by: str = "",
) -> AdMeterPhoto:
    entry_date = _as_date(entry_date)
    if meter_key not in PHOTO_METER_KEYS:
        raise AdDailyError("That meter is not on the photo list.")
    payload = bytes(data or b"")
    ctype = normalize_image(content_type, filename, payload)
    photo = AdMeterPhoto(
        entry_date=entry_date,
        meter_key=meter_key,
        content_type=ctype,
        filename=_safe_filename(filename),
        image=payload,
        created_by=(created_by or "")[:255],
        created_at=datetime.now(timezone.utc),
    )
    session.add(photo)
    session.flush()
    return photo


def delete_photo(session, photo_id: int) -> date | None:
    photo = session.get(AdMeterPhoto, int(photo_id))
    if photo is None:
        return None
    entry_date = photo.entry_date
    session.delete(photo)
    return entry_date


def list_photos(session, *, on_date=None, meter_key=None, start=None, end=None):
    if meter_key and meter_key not in PHOTO_METER_KEYS:
        raise AdDailyError("Choose a meter from the list.")
    query = session.query(AdMeterPhoto)
    if on_date is not None:
        query = query.filter(AdMeterPhoto.entry_date == _as_date(on_date))
    if meter_key:
        query = query.filter(AdMeterPhoto.meter_key == meter_key)
    if start is not None:
        query = query.filter(AdMeterPhoto.entry_date >= _as_date(start))
    if end is not None:
        query = query.filter(AdMeterPhoto.entry_date <= _as_date(end))
    return query.order_by(AdMeterPhoto.entry_date.asc(), AdMeterPhoto.id.asc()).all()


def _extension(content_type: str, filename: str) -> str:
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype in IMAGE_TYPES:
        return IMAGE_TYPES[ctype]
    guessed = _filename_type(filename)
    if guessed in IMAGE_TYPES:
        return IMAGE_TYPES[guessed]
    return ".jpg"


# Windows and common unzip tools reject these in a file name. The day folder
# is added separately, with "/" as the zip separator.
_EXPORT_NAME_BREAKS = frozenset('<>:"/\\|?*')
_WINDOWS_DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{n}" for n in range(10)]
    + [f"LPT{n}" for n in range(10)]
)


def _export_filename_stem(label: str) -> str:
    """A meter name that can be a file inside a zip on Windows.

    The visible name is kept, including spaces, periods, and parentheses.
    Characters that break a filename are turned into spaces. The result is
    at most 120 characters so a ``-2`` suffix and an extension still fit.
    """
    chars = []
    for ch in label or "":
        if ch in _EXPORT_NAME_BREAKS or ord(ch) < 32:
            chars.append(" ")
        else:
            chars.append(ch)
    stem = " ".join("".join(chars).split()).strip(" .")
    device = stem.split(".", 1)[0].upper()
    if device in _WINDOWS_DEVICE_NAMES:
        rest = stem[len(device):].lstrip(". ")
        stem = f"{device} photo"
        if rest:
            stem = f"{stem} {rest}"
    if len(stem) > 120:
        stem = stem[:120].rstrip(" .")
    return stem


def _photo_export_stem(meter_key: str) -> str:
    """The reading-form label for this meter, made safe as a file stem."""
    field = READING_BY_KEY.get(meter_key)
    label = field.label if field is not None else ""
    return _export_filename_stem(label) or _export_filename_stem(meter_key) or "photo"


def _unique_photo_arcname(used: set[str], day: str, stem: str, ext: str) -> str:
    """``day/stem.ext``, or ``day/stem-2.ext`` when that name is already taken."""
    arcname = f"{day}/{stem}{ext}"
    if arcname not in used:
        return arcname
    number = 2
    while True:
        candidate = f"{day}/{stem}-{number}{ext}"
        if candidate not in used:
            return candidate
        number += 1


def export_photos_zip(session, *, on_date=None, meter_key=None, start=None, end=None):
    """Zip photos for one day, or for one meter across days.

    Returns (zip bytes, download filename, photo count). Each picture is
    ``YYYY-MM-DD/<name on the form>.ext``. A later picture that would reuse
    that name in the same day folder is ``<name>-2``, then ``<name>-3``.
    """
    photos = list_photos(
        session,
        on_date=on_date,
        meter_key=meter_key,
        start=start,
        end=end,
    )
    buffer = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for photo in photos:
            day = photo.entry_date.isoformat()
            ext = _extension(photo.content_type, photo.filename)
            stem = _photo_export_stem(photo.meter_key)
            arcname = _unique_photo_arcname(used, day, stem, ext)
            used.add(arcname)
            archive.writestr(arcname, bytes(photo.image))
    if on_date is not None and not meter_key:
        filename = f"ad-photos-{_as_date(on_date).isoformat()}.zip"
    elif meter_key:
        filename = f"ad-photos-{meter_key}.zip"
    else:
        filename = "ad-photos.zip"
    return buffer.getvalue(), filename, len(photos)


def raw_inputs(fields, source) -> dict[str, str]:
    values = {}
    for field in fields:
        raw = source.get(field.key, "")
        values[field.key] = "" if raw is None else str(raw).strip()
    return values
