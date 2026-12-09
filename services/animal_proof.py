"""AHDB-style proof for one bull or one female, using stored figures only.

A missing figure stays blank. Direction words describe a stored number.
They are not stored separately, and a row with no number has no word.

A bar grows right from the centre for a positive number. Gest Len, SCC,
Mastitis, and Maintenance are the exception: a negative number is the
good direction, so that bar grows right and a positive number grows left.
"""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.bull_upload import load_bull_upload
from services.database import AhdbBull, GenomicResult, _clean_bull_name
from services.genomic_import import load_female_columns

_FEMALE_FIELDS = (
    "pli",
    "milk_kg",
    "fat_kg",
    "protein_kg",
    "fat_pct",
    "protein_pct",
    "cci",
    "fertility_index",
    "scc",
    "life_span",
    "mastitis",
    "milking_speed",
    "type_merit",
    "mammary",
    "legs_and_feet",
    "stature",
    "chest_width",
    "body_depth",
    "mature_weight",
)

# Half-range of the AHDB bar chart. Used only to draw the bar.
_MANAGEMENT: tuple[dict[str, Any], ...] = (
    {
        "label": "Dtr Fertility",
        "aliases": ("fertility_index", "fertility index", "fertilityindex", "fi", "dtr fertility"),
        "digits": 1,
        "scale": 20,
        "negative": "Below Ave",
        "positive": "Above Ave",
    },
    {
        "label": "Lifespan (Days)",
        "aliases": ("lifespan_days", "life_span", "lifespan", "lifespan in days", "ls"),
        "digits": 0,
        "scale": 250,
        "negative": "Below Ave",
        "positive": "Above Ave",
    },
    {
        "label": "Direct CE",
        "aliases": ("direct_ce", "direct ce", "direct calving ease", "dce"),
        "digits": 1,
        "scale": 4,
        "negative": "Difficult",
        "positive": "Easy",
    },
    {
        "label": "Maternal CE",
        "aliases": ("maternal_ce", "maternal ce", "maternal calving ease", "mce"),
        "digits": 1,
        "scale": 3,
        "negative": "Difficult",
        "positive": "Easy",
    },
    {
        "label": "Gest Len (d)",
        "aliases": ("gestation_length", "gestation length", "gestationlength", "gest len", "gl"),
        "digits": 0,
        "scale": 7,
        "negative": "Short",
        "positive": "Long",
        "lower_is_good": True,
    },
    {
        "label": "Calf Survival",
        "aliases": ("calf_survival", "calf survival", "calfsurvival"),
        "digits": 1,
        "scale": 5,
        "negative": "Non Improver",
        "positive": "Improver",
    },
    {
        "label": "SCC",
        "aliases": ("scc", "pta_scc", "somatic cell count"),
        "digits": 0,
        "scale": 40,
        "negative": "Improver",
        "positive": "Non Improver",
        "lower_is_good": True,
    },
    {
        "label": "Mastitis",
        "aliases": ("mastitis",),
        "digits": 0,
        "scale": 5,
        "negative": "Improver",
        "positive": "Non Improver",
        "lower_is_good": True,
    },
    {
        "label": "Lameness",
        "aliases": ("lameness", "lameness advantage", "lame"),
        "digits": 1,
        "scale": 5,
        "negative": "Non Improver",
        "positive": "Improver",
    },
    {
        "label": "Digital Dermatitis",
        "aliases": ("digital_dermatitis", "digital dermatitis", "digitaldermatitis", "dd"),
        "digits": 1,
        "scale": 2,
        "negative": "Non Improver",
        "positive": "Improver",
    },
    {
        "label": "Locomotion",
        "aliases": ("locomotion", "locomotion score"),
        "digits": 1,
        "scale": 2,
        "negative": "Non Improver",
        "positive": "Improver",
    },
    {
        "label": "Temperament",
        "aliases": ("temperament",),
        "digits": 1,
        "scale": 2,
        "negative": "Below Ave",
        "positive": "Above Ave",
    },
    {
        "label": "Milk Spd",
        "aliases": ("milking_speed", "milking speed", "milk speed", "milk spd", "ease of milk", "ease of milking", "msp"),
        "digits": 1,
        "scale": 2,
        "negative": "Below Ave",
        "positive": "Easy",
    },
    {
        "label": "Condition Score",
        "aliases": ("bcs", "body condition", "body condition score", "condition score"),
        "digits": 1,
        "scale": 2,
        "negative": "Below Ave",
        "positive": "Above Ave",
    },
    {
        "label": "Maintenance",
        "aliases": ("maintenance", "maint"),
        "digits": 0,
        "scale": 60,
        "negative": "Reduced Size",
        "positive": "Increased Size",
        "lower_is_good": True,
    },
    {
        "label": "TB Advantage",
        "aliases": ("tb_advantage", "tb advantage", "tbadvantage", "tb adv"),
        "digits": 1,
        "scale": 4,
        "negative": "Non Improver",
        "positive": "Improver",
    },
    {
        "label": "Healthy Cow",
        "aliases": ("healthycow", "healthy cow", "healthy_cow"),
        "digits": 0,
        "scale": 375,
        "negative": "Non Improver",
        "positive": "Improver",
    },
)

_CONFORMATION: tuple[dict[str, Any], ...] = (
    {
        "label": "Type",
        "aliases": ("type_merit", "type merit", "typemerit", "tm", "type"),
        "negative": "Poor",
        "positive": "Excellent",
        "strong": True,
    },
    {
        "label": "Mammary",
        "aliases": ("mammary", "udder", "mam"),
        "negative": "Poor",
        "positive": "Excellent",
        "strong": True,
    },
    {
        "label": "Legs & Feet",
        "aliases": ("legs_and_feet", "legs and feet", "legs & feet", "legsandfeet", "legsfeet", "l&f", "legs"),
        "negative": "Poor",
        "positive": "Excellent",
        "strong": True,
    },
    {
        "label": "Stature",
        "aliases": ("stature", "stat"),
        "negative": "Short",
        "positive": "Tall",
    },
    {
        "label": "Chest Width",
        "aliases": ("chest_width", "chest width", "chestwidth", "cw"),
        "negative": "Narrow",
        "positive": "Wide",
    },
    {
        "label": "Body Depth",
        "aliases": ("body_depth", "body depth", "bodydepth", "bd"),
        "negative": "Shallow",
        "positive": "Deep",
    },
    {
        "label": "Angularity",
        "aliases": ("angularity", "ang"),
        "negative": "Coarse",
        "positive": "Angular",
    },
    {
        "label": "Rump Angle",
        "aliases": ("rump_angle", "rump angle", "rumpangle", "ra"),
        "negative": "High",
        "positive": "Sloped",
    },
    {
        "label": "Rump Width",
        "aliases": ("rump_width", "rump width", "rumpwidth", "rw"),
        "negative": "Narrow",
        "positive": "Wide",
    },
    {
        "label": "Rear Legs Side View",
        "aliases": (
            "rear_legs",
            "rear legs",
            "rear leg side",
            "rear leg side view",
            "rear legs side view",
            "rearlegs",
            "rls",
        ),
        "negative": "Straight",
        "positive": "Sickle",
    },
    {
        "label": "Foot Angle",
        "aliases": ("foot_angle", "foot angle", "footangle", "fa"),
        "negative": "Low",
        "positive": "Steep",
    },
    {
        "label": "Fore Udder",
        "aliases": ("fore_udder", "fore udder", "fore udder attachment", "foreudder", "fua"),
        "negative": "Loose",
        "positive": "Tight",
    },
    {
        "label": "Rear Udder",
        "aliases": ("rear_udder", "rear udder", "rear udder height", "rearudder", "ruh"),
        "negative": "Low",
        "positive": "High",
    },
    {
        "label": "Udder Support",
        "aliases": ("udder_support", "udder support", "udder ligament", "uddersupport", "central ligament"),
        "negative": "Weak",
        "positive": "Strong",
    },
    {
        "label": "Udder Depth",
        "aliases": ("udder_depth", "udder depth", "udderdepth", "ud"),
        "negative": "Deep",
        "positive": "Shallow",
    },
    {
        "label": "Front Teat Pl",
        "aliases": ("front_teat_pl", "front teat pl", "front teat placement", "frontteatplacement", "ftp"),
        "negative": "Wide",
        "positive": "Close",
    },
    {
        "label": "Teat Length",
        "aliases": ("teat_length", "teat length", "teatlength", "tl"),
        "negative": "Short",
        "positive": "Long",
    },
    {
        "label": "Rear Teat Pl",
        "aliases": ("rear_teat_pl", "rear teat pl", "rear teat placement", "rearteatplacement", "rtp"),
        "negative": "Wide",
        "positive": "Close",
    },
)

_PRODUCTION_DTRS = ("daughters", "dtrs", "daughter count", "uk daughters", "daughters uk", "no daughters")
_PRODUCTION_HERDS = ("herds", "herd count", "uk herds", "herds uk", "no herds")
_CONF_DTRS = ("conf dtrs", "conformation daughters", "conformation dtrs", "type daughters", "type dtrs", "conf daughters")
_CONF_HERDS = ("conf herds", "conformation herds", "type herds")
_CONF_REL = ("conf rel", "conf_rel", "conformation rel", "conformation reliability", "type reliability", "tm rel")
_CE_LABELS = frozenset({"Direct CE", "Maternal CE"})
_CUSTOM_INDEX = "customindex"
_PEDIGREE_LINES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("SIRE", ("sire_name", "sire name", "sire full name", "sire")),
    ("DAM", ("dam_name", "dam name", "dam full name", "dam")),
    ("MGS", ("grandsire_name", "mgs name", "maternal grandsire", "maternal grand sire", "mgs")),
    ("MGD", ("mgd_name", "mgd name", "maternal granddam", "maternal grand dam", "granddam", "mgd")),
    ("MGGS", ("mggs_name", "mggs name", "maternal great grandsire", "maternal great grand sire", "mggs")),
)
_UNSET = object()


def load_animal_proof(session: Session, kind: str, animal_id: str) -> dict[str, Any] | None:
    """Return the proof for a stored bull or female, or None when it is not stored."""
    key = str(animal_id or "").strip()
    if kind == "bull":
        bull = session.scalar(select(AhdbBull).where(AhdbBull.hbn == key))
        if bull is None:
            return None
        upload = load_bull_upload(session)
        extras = (upload.get("extras") or {}).get(bull.hbn)
        # Bull search shows the uploaded index map, not a calculated figure.
        custom_index = (upload.get("indexes") or {}).get(bull.hbn)
        return build_bull_proof(
            bull,
            extras if isinstance(extras, dict) else None,
            custom_index=custom_index,
        )
    if kind == "female":
        genomic = session.scalar(select(GenomicResult).where(GenomicResult.hbn == key))
        if genomic is None:
            return None
        return build_female_proof(genomic, load_female_columns(session))
    return None


def build_bull_proof(
    bull: AhdbBull,
    extras: dict[str, Any] | None = None,
    custom_index: Any = _UNSET,
) -> dict[str, Any]:
    """Proof for one bull.

    ``extras`` is the saved upload row. A number there fills a trait the
    marketed row does not have. A stored name fills a blank pedigree line.
    Blank cells add nothing.

    ``custom_index`` is the figure Bull search shows. When the caller does
    not pass one, the saved upload row is used. A missing figure stays blank.
    """
    payload = bull.to_dict()
    _fill_missing_figures(payload, extras)
    _fill_missing_names(payload, extras)
    title = _clean_bull_name(payload.get("bull_name")) or bull.hbn
    details: list[str] = []
    if bull.hbn and bull.hbn != title:
        details.append(f"HBN {bull.hbn}")
    sire = str(payload.get("sire_name") or "").strip()
    if sire:
        details.append(sire)
    if custom_index is _UNSET:
        stored_index = (extras or {}).get("custom_index") if isinstance(extras, dict) else None
    else:
        stored_index = custom_index
    return _proof(
        title,
        details,
        _index_values(payload),
        pedigree=_pedigree(_name_index(payload)),
        custom_index=_format_index(stored_index, digits=0),
        hide_blank_ce=False,
    )


def build_female_proof(
    genomic: GenomicResult,
    columns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    values = {field: getattr(genomic, field) for field in _FEMALE_FIELDS}
    values.update(_trait_values(genomic.traits))
    sire = str(genomic.sire_name or "").strip()
    if sire:
        values["sire_name"] = sire
    title = _female_title(genomic)
    return _proof(
        title,
        _female_details(genomic, title),
        _index_values(values, columns),
        pedigree=_pedigree(_name_index(values, columns)),
        custom_index=_format_index(_female_custom_index(values, columns), digits=2),
        hide_blank_ce=True,
    )


def _proof(
    title: str,
    details: list[str],
    index: dict[str, float],
    *,
    pedigree: list[dict[str, Any]],
    custom_index: str | None,
    hide_blank_ce: bool,
) -> dict[str, Any]:
    management = [_management_row(spec, index) for spec in _MANAGEMENT]
    if hide_blank_ce:
        management = [
            row for row in management if row["label"] not in _CE_LABELS or row["value"] is not None
        ]
    return {
        "title": title,
        "details": details,
        "custom_index": custom_index,
        "pedigree": pedigree,
        "production": {
            "dtrs": _format_count(_first(index, _PRODUCTION_DTRS)),
            "herds": _format_count(_first(index, _PRODUCTION_HERDS)),
            "rows": _production_rows(index),
        },
        "management": {"rows": management},
        "conformation": {
            "dtrs": _format_count(_first(index, _CONF_DTRS)),
            "herds": _format_count(_first(index, _CONF_HERDS)),
            "rel": _format_rel(_first(index, _CONF_REL)),
            "rows": [_conformation_row(spec, index) for spec in _CONFORMATION],
        },
    }


def _fill_missing_figures(payload: dict[str, Any], extras: dict[str, Any] | None) -> None:
    """Copy stored upload figures into traits the bull row left empty."""
    for key, raw in (extras or {}).items():
        if payload.get(key) is not None:
            continue
        number = _as_float(raw)
        if number is None:
            continue
        payload[key] = number


def _fill_missing_names(payload: dict[str, Any], extras: dict[str, Any] | None) -> None:
    """Copy stored upload names into pedigree lines the bull row left empty."""
    for key, raw in (extras or {}).items():
        if _as_name(payload.get(key)):
            continue
        name = _as_name(raw)
        if name is None:
            continue
        payload[key] = name


def _production_rows(index: dict[str, float]) -> list[dict[str, Any]]:
    return [
        _single(
            "PLI (£)",
            index,
            ("pli", "£pli"),
            0,
            ("pli_reliability", "pli reliability", "plireliability", "pli rel"),
        ),
        _single(
            "Milk (Kgs)",
            index,
            ("milk_kg", "milk kg", "milkkg", "milk", "pta milk"),
            0,
            ("milk_reliability", "milk reliability", "milkrel", "milk rel"),
        ),
        _pair(
            "Fat (Kgs and %)",
            index,
            ("fat_kg", "fat kg", "fatkg", "pta fat", "fat"),
            1,
            None,
            ("fat_pct", "fat %", "fatpct", "fat pc", "pta fat %"),
            2,
            "%",
            ("fat_reliability", "fat reliability", "fatrel"),
        ),
        _pair(
            "Pro (Kgs and %)",
            index,
            ("protein_kg", "protein kg", "prot kg", "protkg", "protein", "prot", "pro"),
            1,
            None,
            ("protein_pct", "protein %", "prot %", "protpct", "prot pc"),
            2,
            "%",
            ("protein_reliability", "protein reliability", "protrel"),
        ),
        _single(
            "FeedAdvantage (Kgs)",
            index,
            ("feed_advantage", "feed advantage", "feedadvantage", "feed adv"),
            0,
            (),
        ),
        _single("EnviroCow", index, ("envirocow", "enviro cow"), 1, ()),
    ]


def _single(
    label: str,
    index: dict[str, float],
    aliases: tuple[str, ...],
    digits: int,
    rel_aliases: tuple[str, ...],
) -> dict[str, Any]:
    value = _first(index, aliases)
    rel = _format_rel(_first(index, rel_aliases)) if rel_aliases else None
    return {
        "label": label,
        "primary": _format_number(value, digits, signed=False) if value is not None else None,
        "primary_unit": None,
        "secondary": None,
        "secondary_unit": None,
        "rel": rel,
    }


def _pair(
    label: str,
    index: dict[str, float],
    left_aliases: tuple[str, ...],
    left_digits: int,
    left_unit: str | None,
    right_aliases: tuple[str, ...],
    right_digits: int,
    right_unit: str,
    rel_aliases: tuple[str, ...] = (),
) -> dict[str, Any]:
    left = _first(index, left_aliases)
    right = _first(index, right_aliases)
    rel = _format_rel(_first(index, rel_aliases)) if rel_aliases else None
    return {
        "label": label,
        "primary": _format_number(left, left_digits, signed=False) if left is not None else None,
        "primary_unit": left_unit if left is not None else None,
        "secondary": _format_number(right, right_digits, signed=False) if right is not None else None,
        "secondary_unit": right_unit if right is not None else None,
        "rel": rel,
    }


def _management_row(spec: dict[str, Any], index: dict[str, float]) -> dict[str, Any]:
    return _bar_row(spec, index, digits=spec["digits"], scale=spec["scale"], strong=False)


def _conformation_row(spec: dict[str, Any], index: dict[str, float]) -> dict[str, Any]:
    return _bar_row(spec, index, digits=2, scale=2, strong=bool(spec.get("strong")))


def _bar_row(
    spec: dict[str, Any],
    index: dict[str, float],
    *,
    digits: int,
    scale: float,
    strong: bool,
) -> dict[str, Any]:
    value = _first(index, spec["aliases"])
    side = None
    width = 0.0
    word = None
    shown = None
    if value is not None:
        shown = _format_number(value, digits, signed=True)
        if value != 0:
            # pos draws to the right. lower_is_good puts a negative number there.
            goes_right = value < 0 if spec.get("lower_is_good") else value > 0
            side = "pos" if goes_right else "neg"
            width = round(min(50.0, abs(value) / scale * 50.0), 2)
            word = spec["negative"] if value < 0 else spec["positive"]
    return {
        "label": spec["label"],
        "value": shown,
        "word": word,
        "side": side,
        "width": width,
        "strong": strong,
    }


def _index_values(
    values: dict[str, Any],
    columns: list[dict[str, Any]] | None = None,
) -> dict[str, float]:
    indexed: dict[str, float] = {}

    def put(key: Any, raw: Any) -> None:
        number = _as_float(raw)
        norm = _norm(key)
        if number is None or not norm or norm in indexed:
            return
        indexed[norm] = number

    for key, raw in values.items():
        put(key, raw)
    for column in columns or []:
        if not isinstance(column, dict):
            continue
        key = column.get("key")
        if not key or key not in values:
            continue
        put(column.get("label"), values.get(key))
    return indexed


def _first(index: dict[str, float], aliases: tuple[str, ...]) -> float | None:
    for alias in aliases:
        norm = _norm(alias)
        if norm in index:
            return index[norm]
    return None


def _norm(key: Any) -> str:
    text = str(key or "").replace("£", "").replace("€", "").replace("%", "pct").lower()
    return re.sub(r"[^a-z0-9]", "", text)


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip().replace(",", "").replace("£", "")
        if not text or text in {"-", "—", "–"}:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    return number


def _format_number(value: float, digits: int, *, signed: bool) -> str:
    rounded = round(float(value), digits)
    if digits <= 0:
        text = str(int(rounded))
    else:
        text = f"{rounded:.{digits}f}".rstrip("0").rstrip(".")
    if text in {"", "-0", "-"}:
        text = "0"
    if signed and text != "0" and not text.startswith("-"):
        text = f"+{text}"
    return text


def _format_count(value: float | None) -> str | None:
    if value is None:
        return None
    return str(int(round(value)))


def _format_rel(value: float | None) -> str | None:
    """Reliability is a percent. A stored fraction (0.72) is shown as 72."""
    if value is None:
        return None
    percent = value * 100 if abs(value) <= 1 else value
    return str(int(round(percent)))


def _pedigree(names: dict[str, str]) -> list[dict[str, Any]]:
    return [{"label": label, "name": _first_name(names, aliases)} for label, aliases in _PEDIGREE_LINES]


def _first_name(names: dict[str, str], aliases: tuple[str, ...]) -> str | None:
    for alias in aliases:
        found = names.get(_norm(alias))
        if found:
            return found
    return None


def _name_index(
    values: dict[str, Any],
    columns: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Map stored text, including a column label, to a pedigree name."""
    named: dict[str, str] = {}

    def put(key: Any, raw: Any) -> None:
        name = _as_name(raw)
        norm = _norm(key)
        if name and norm and norm not in named:
            named[norm] = name

    for key, raw in values.items():
        put(key, raw)
    for column in columns or []:
        if not isinstance(column, dict):
            continue
        key = column.get("key")
        if not key or key not in values:
            continue
        put(column.get("label"), values.get(key))
    return named


def _as_name(value: Any) -> str | None:
    """A stored relative's name. Numbers are proofs, not names."""
    if value is None or isinstance(value, (bool, int, float)):
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "-", "—", "–"}:
        return None
    return text


def _female_custom_index(
    values: dict[str, Any],
    columns: list[dict[str, Any]] | None,
) -> Any:
    """The Custom Index column the female table already shows."""
    for column in columns or []:
        if not isinstance(column, dict):
            continue
        key = column.get("key")
        label = column.get("label")
        if _norm(key) == _CUSTOM_INDEX or _norm(label) == _CUSTOM_INDEX:
            if key in values:
                return values.get(key)
    for key, raw in values.items():
        if _norm(key) == _CUSTOM_INDEX:
            return raw
    return None


def _format_index(value: Any, *, digits: int) -> str | None:
    """Show a stored Custom Index the way its list already does.

    Bull search uses no decimal places. The female table keeps up to two.
    """
    number = _as_float(value)
    if number is None:
        return None
    if digits <= 0:
        return str(int(round(number)))
    rounded = round(float(number), digits)
    text = f"{rounded:,.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _trait_values(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _female_title(genomic: GenomicResult) -> str:
    visual = _trim_id(genomic.visual_id)
    name = str(genomic.animal_name or "").strip()
    eartag = str(genomic.eartag or "").strip()
    return visual or name or eartag or genomic.hbn


def _female_details(genomic: GenomicResult, title: str) -> list[str]:
    details: list[str] = []
    eartag = str(genomic.eartag or "").strip()
    name = str(genomic.animal_name or "").strip()
    visual = _trim_id(genomic.visual_id)
    if eartag and eartag != title:
        details.append(eartag)
    if name and name not in {title, visual, eartag}:
        details.append(name)
    sire = str(genomic.sire_name or "").strip()
    if sire:
        details.append(sire)
    return details


def _trim_id(value: Any) -> str:
    text = str(value or "").strip()
    if text.endswith(".0"):
        text = text[:-2]
    return text
