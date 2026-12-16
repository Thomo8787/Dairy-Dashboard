"""Genomic Progress scatter report (trait vs age in months)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.animal_proof import female_custom_index
from services.database import GenomicResult, HerdBirth, HerdInventory
from services.events_common import normalize_farms
from services.events_pages import farm_titles
from services.farms import HERD_FARM_OPTIONS
from services.female_genomics import embryo_female_hbns
from services.genomic_import import eartag_match_key, load_female_columns

HERD_IN_HERD = "in_herd"
HERD_ALL = "all"

GENOMIC_TRAITS: tuple[dict[str, str], ...] = (
    {"key": "milk_kg", "label": "Milk KG", "field": "milk_kg"},
    {"key": "fat_kg", "label": "Fat KG", "field": "fat_kg"},
    {"key": "protein_kg", "label": "Protein KG", "field": "protein_kg"},
    {"key": "fat_pct", "label": "Fat %", "field": "fat_pct"},
    {"key": "protein_pct", "label": "Protein %", "field": "protein_pct"},
    {"key": "pli", "label": "PLI", "field": "pli"},
    {"key": "cci", "label": "ACI", "field": "cci"},
    {"key": "fertility_index", "label": "Fertility Index", "field": "fertility_index"},
    {"key": "scc", "label": "SCC", "field": "scc"},
    {"key": "life_span", "label": "Life Span", "field": "life_span"},
    {"key": "mastitis", "label": "Mastitis", "field": "mastitis"},
    {"key": "milking_speed", "label": "Milking Speed", "field": "milking_speed"},
    {"key": "type_merit", "label": "Type", "field": "type_merit"},
    {"key": "mammary", "label": "Mammary", "field": "mammary"},
    {"key": "legs_and_feet", "label": "Legs and Feet", "field": "legs_and_feet"},
    {"key": "stature", "label": "Stature", "field": "stature"},
    {"key": "chest_width", "label": "Chest Width", "field": "chest_width"},
    {"key": "body_depth", "label": "Body Depth", "field": "body_depth"},
    {"key": "mature_weight", "label": "Mature Weight", "field": "mature_weight"},
    {"key": "custom_index", "label": "Custom Index", "field": ""},
)

_TRAIT_BY_KEY = {t["key"]: t for t in GENOMIC_TRAITS}
CUSTOM_INDEX_KEY = "custom_index"
DEFAULT_Y_TRAIT = CUSTOM_INDEX_KEY
DEFAULT_X_TRAIT = "milk_kg"


def _value_reader(db: Session, trait_meta: dict[str, str]) -> Callable[[GenomicResult], float | None]:
    if trait_meta["key"] == CUSTOM_INDEX_KEY:
        columns = load_female_columns(db)
        return lambda genomic: female_custom_index(genomic, columns)
    field = trait_meta["field"]

    def read(genomic: GenomicResult) -> float | None:
        value = getattr(genomic, field, None)
        return None if value is None else float(value)

    return read


def list_traits() -> list[dict[str, str]]:
    return [{"key": t["key"], "label": t["label"]} for t in GENOMIC_TRAITS]


def genetics_template_extras() -> dict[str, Any]:
    return {
        "page_heading": "Genomic Progress",
        "farm_options": list(HERD_FARM_OPTIONS),
        "farm_titles": farm_titles(),
        "default_y_trait": DEFAULT_Y_TRAIT,
        "default_x_trait": DEFAULT_X_TRAIT,
    }


def _age_days(bdat: dt.date, today: dt.date) -> int:
    return (today - bdat).days


def normalize_herd(herd: str | None) -> str:
    return HERD_ALL if (herd or "").strip().lower() == HERD_ALL else HERD_IN_HERD


@dataclass(frozen=True)
class _Animal:
    farm: str
    etag: str
    bdat: dt.date | None
    genomic: GenomicResult
    et: bool
    in_herd: bool


def _genomic_animals(db: Session, selected_farms: list[str], herd: str) -> list[_Animal]:
    """Genomic females on the selected farms.

    In herd: matched to the current DairyComp inventory on the last 12
    eartag digits. All animals adds the genomic females not in inventory,
    placed on a farm and dated from the DairyComp births file. One that is
    in neither file has no farm, so it cannot be plotted.
    """
    genomics = list(db.scalars(select(GenomicResult)).all())
    genomic_by_key = {row.hbn: row for row in genomics if row.hbn}
    et_hbns = embryo_female_hbns(db, genomics)
    out: list[_Animal] = []
    seen: set[str] = set()
    for farm, etag, bdat in db.execute(
        select(HerdInventory.farm, HerdInventory.etag, HerdInventory.bdat)
    ).all():
        match_key = eartag_match_key(etag)
        genomic = genomic_by_key.get(match_key or "")
        if genomic is None or match_key in seen:
            continue
        seen.add(match_key)
        if farm in selected_farms:
            out.append(
                _Animal(farm, (etag or "").strip(), bdat, genomic, match_key in et_hbns, True)
            )
    if herd != HERD_ALL:
        return out

    births: dict[str, tuple[str, str, dt.date | None]] = {}
    for farm, etag, bdat in db.execute(
        select(HerdBirth.farm, HerdBirth.etag, HerdBirth.bdat).order_by(HerdBirth.import_timestamp)
    ).all():
        match_key = eartag_match_key(etag)
        if match_key in genomic_by_key:
            births[match_key] = (farm, (etag or "").strip(), bdat)
    for match_key, genomic in genomic_by_key.items():
        if match_key in seen or match_key not in births:
            continue
        farm, etag, bdat = births[match_key]
        if farm not in selected_farms:
            continue
        out.append(
            _Animal(
                farm,
                etag or (genomic.eartag or "").strip(),
                bdat or genomic.dob,
                genomic,
                match_key in et_hbns,
                False,
            )
        )
    return out


def _point(animal: _Animal, x: float, y: float) -> dict[str, Any]:
    return {
        "x": x,
        "y": y,
        "etag": animal.etag,
        "cow_id": animal.genomic.hbn,
        "et": animal.et,
        "in_herd": animal.in_herd,
    }


def _et_count(points: dict[str, list[dict[str, Any]]]) -> int:
    return sum(1 for values in points.values() for point in values if point["et"])


def build_genomic_progress(
    db: Session,
    *,
    trait: str,
    farms: list[str] | None = None,
    herd: str | None = None,
) -> dict[str, Any]:
    trait_meta = _TRAIT_BY_KEY.get(trait)
    if trait_meta is None:
        raise ValueError(f"Unknown trait: {trait}")

    herd = normalize_herd(herd)
    selected_farms = normalize_farms(farms)
    if not selected_farms:
        return {
            "trait": trait,
            "trait_label": trait_meta["label"],
            "herd": herd,
            "points": {},
            "y_min": None,
            "y_max": None,
            "count": 0,
            "et_count": 0,
        }

    today = dt.date.today()
    read_value = _value_reader(db, trait_meta)
    points: dict[str, list[dict[str, Any]]] = {farm: [] for farm in selected_farms}
    y_values: list[float] = []

    for animal in _genomic_animals(db, selected_farms, herd):
        if animal.bdat is None:
            continue
        trait_value = read_value(animal.genomic)
        if trait_value is None:
            continue
        age_days = _age_days(animal.bdat, today)
        if age_days < 0:
            continue
        points[animal.farm].append(_point(animal, age_days, trait_value))
        y_values.append(trait_value)

    return {
        "trait": trait,
        "trait_label": trait_meta["label"],
        "herd": herd,
        "points": points,
        "y_min": min(y_values) if y_values else None,
        "y_max": max(y_values) if y_values else None,
        "count": sum(len(values) for values in points.values()),
        "et_count": _et_count(points),
    }


def build_genomic_scatter(
    db: Session,
    *,
    x_trait: str,
    y_trait: str,
    farms: list[str] | None = None,
    herd: str | None = None,
) -> dict[str, Any]:
    """Scatter of one genomic trait (x) against another (y)."""
    x_meta = _TRAIT_BY_KEY.get(x_trait)
    y_meta = _TRAIT_BY_KEY.get(y_trait)
    if x_meta is None:
        raise ValueError(f"Unknown trait: {x_trait}")
    if y_meta is None:
        raise ValueError(f"Unknown trait: {y_trait}")

    herd = normalize_herd(herd)
    selected_farms = normalize_farms(farms)
    base = {
        "x_trait": x_trait,
        "y_trait": y_trait,
        "x_label": x_meta["label"],
        "y_label": y_meta["label"],
        "herd": herd,
        "points": {},
        "x_min": None,
        "x_max": None,
        "y_min": None,
        "y_max": None,
        "count": 0,
        "et_count": 0,
    }
    if not selected_farms:
        return base

    read_x = _value_reader(db, x_meta)
    read_y = _value_reader(db, y_meta)
    points: dict[str, list[dict[str, Any]]] = {farm: [] for farm in selected_farms}
    x_values: list[float] = []
    y_values: list[float] = []

    for animal in _genomic_animals(db, selected_farms, herd):
        x_value = read_x(animal.genomic)
        y_value = read_y(animal.genomic)
        if x_value is None or y_value is None:
            continue
        points[animal.farm].append(_point(animal, x_value, y_value))
        x_values.append(x_value)
        y_values.append(y_value)

    base["points"] = points
    base["count"] = sum(len(values) for values in points.values())
    base["et_count"] = _et_count(points)
    base["x_min"] = min(x_values) if x_values else None
    base["x_max"] = max(x_values) if x_values else None
    base["y_min"] = min(y_values) if y_values else None
    base["y_max"] = max(y_values) if y_values else None
    return base
