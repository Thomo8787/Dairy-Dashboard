"""Feed %'s gauges from the imported Feedlync feed rate.

Headings come from the ration name or the pen name already stored on each
imported row. Premix beats Fresh and beats a heifer name, so SFR Premix
Heifer and ALH Premix Close Dry Heifers are Pre-Mixes. The ALH Fresh
ration and an ALH pen that is only FRESH are Milkers. A Close Dry Heifers
ration is In Calf Heifers, not Youngstock and not Dry Cows. A Close Drys
ration is Dry Cows. Caustic Wheat is Pre-Mixes. The pen is that row's
group name. A pen fed twice in a day is two rows; the gauge keeps one
output, the two feed shares added together, and counts that pen's cows
once. Feedlync files every pen under one farm header, so a farm gauge
reads the farm from the pen name: Bank is BNK, CO is COF, Parkes is PRK,
SFR is SFR, and ALH is ALH. A WeaverWood pen, ration, or Feedlync farm
is WeaverWood. WW in Feedlync is WeaverWood, including names such as WW1.
A Dorfold pen, ration, or Feedlync farm is ALH.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from services.database import FeedRateRecord
from services.farms import HERD_FARM_OPTIONS
from services.feed_import import _farm_label, _fmt_when

# Feed pages keep the herd farms and add WeaverWood. Dorfold is not a farm
# on these pages: those pens sit with ALH. Herd pages stay on HERD_FARM_OPTIONS.
WEAVERWOOD_FARM_ID = "WWF"
WEAVERWOOD_FARM_NAME = "WeaverWood"
FEED_FARM_OPTIONS: tuple[str, ...] = HERD_FARM_OPTIONS + (WEAVERWOOD_FARM_ID,)

TARGET_PERCENT = 100.0

# More specific headings first so "bulling heifer" is not filed as youngstock.
RATION_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("bulling-heifer", "BULLING HEIFER", ("bulling",)),
    ("in-calf-heifers", "IN CALF HEIFERS", ("pregnant", "in calf")),
    ("close-up", "CLOSE UP", ("close up",)),
    ("far-off", "FAR OFF", ("far off",)),
    ("milkers", "MILKERS", ("milker", "milking")),
    ("youngstock", "YOUNGSTOCK", ("youngstock", "young stock", "calf", "calves", "heifer")),
)
_GROUP_ORDER = {group_id: index for index, (group_id, _label, _tokens) in enumerate(RATION_GROUPS)}
_GROUP_LABELS = {group_id: label for group_id, label, _tokens in RATION_GROUPS}
_GROUP_LABELS["other"] = "OTHER"
# Pens that would otherwise be Other. Read from the pen name only, so a
# Milkers ration is not pulled apart. ALH FRESH is Milkers. A straw yard
# stays Other unless the ration is ALH Fresh.
_OTHER_PEN_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("dry-cows", "DRY COWS", ("dry", "far dome")),
    ("pre-mixes", "PRE-MIXES", ("premix", "pre mix")),
)
for _group_id, _label, _tokens in _OTHER_PEN_GROUPS:
    _GROUP_LABELS[_group_id] = _label
# A whole word in the pen name. "CO" must not match "cow" or "close".
_PEN_FARM_TOKENS = {
    "bank": "BNK",
    "bnk": "BNK",
    "co": "COF",
    "cof": "COF",
    "parkes": "PRK",
    "prk": "PRK",
    "sfr": "SFR",
    "alh": "ALH",
}
# Shown left to right. Classification above stays most-specific-first.
# Pregnant heifers and in-calf heifers are one group: In Calf Heifers.
# Close Up and Far Off stay after Dry Cows so those pens still have a heading.
DISPLAY_ORDER = (
    "milkers",
    "dry-cows",
    "close-up",
    "far-off",
    "in-calf-heifers",
    "bulling-heifer",
    "youngstock",
    "pre-mixes",
    "other",
)
# Green, then amber, then red. Unknown sits after those three.
_TONE_ORDER = {"green": 0, "orange": 1, "red": 2, "unknown": 3}


def _normalise(value: str | None) -> str:
    text = (value or "").casefold().replace("-", " ").replace("_", " ").replace("/", " ")
    return " ".join(text.split())


def _word_matches(word: str, token: str) -> bool:
    if word == token:
        return True
    if word.endswith("es") and word[:-2] == token:
        return True
    if word.endswith("s") and word[:-1] == token:
        return True
    return False


def _contains(text: str, token: str) -> bool:
    if " " in token:
        if token in text:
            return True
        return token.replace(" ", "") in text.replace(" ", "")
    return any(_word_matches(word, token) for word in text.split())


def classify_name(name: str | None) -> str | None:
    """Return the heading id for one ration or pen name."""
    text = _normalise(name)
    if not text:
        return None
    for group_id, _label, tokens in RATION_GROUPS:
        if any(_contains(text, token) for token in tokens):
            return group_id
    return None


def _other_group_from_pen(pen_name: str | None) -> str | None:
    """Dry Cows or Pre-Mixes when the pen name says so.

    Far Dome and Close Drys are dry cows. Premix is Pre-Mixes. A straw yard
    stays out unless its ration is ALH Fresh.
    """
    text = _normalise(pen_name)
    if not text:
        return None
    for group_id, _label, tokens in _OTHER_PEN_GROUPS:
        if any(_contains(text, token) for token in tokens):
            return group_id
    return None


def _name_has(name: str | None, token: str) -> bool:
    text = _normalise(name)
    return bool(text) and _contains(text, token)


def _name_is_premix(name: str | None) -> bool:
    """Premix in a ration or pen name, including a premix that also says Fresh."""
    return _name_has(name, "premix") or _name_has(name, "pre mix")


def _pen_is_premix(pen_name: str | None) -> bool:
    """Premix in the pen name, including a premix that also says Fresh."""
    return _name_is_premix(pen_name)


def _is_caustic_wheat(name: str | None) -> bool:
    return _name_has(name, "caustic wheat")


def _ration_is_close_drys(ration_name: str | None) -> bool:
    """The Close Drys ration, even when the pen name does not say dry."""
    return _name_has(ration_name, "close dry")


def _is_close_dry_heifers(name: str | None) -> bool:
    """Close Dry Heifers, including Close-Dry Heifer. Close Drys is not this."""
    return _name_has(name, "close dry") and _name_has(name, "heifer")


def _ration_is_alh_fresh(ration_name: str | None) -> bool:
    """The ALH Fresh ration. A bare Fresh pen ration is not this."""
    text = _normalise(ration_name)
    if not text:
        return False
    return _contains(text, "alh") and _contains(text, "fresh")


def _alh_fresh_pen(pen_name: str | None, *, allow_premix: bool = False) -> bool:
    """An ALH pen named FRESH is a milker, not its own group.

    A premix that also says Fresh is not this pen, unless Pre-Mixes is off.
    """
    if _pen_is_premix(pen_name) and not allow_premix:
        return False
    text = _normalise(pen_name)
    if not text or not _contains(text, "fresh"):
        return False
    return farm_code_from_pen(pen_name) == "ALH"


def classify_ration(
    ration_name: str | None,
    pen_name: str | None,
    *,
    premix_group: bool = True,
) -> str:
    """Pick the most specific heading named by the ration or the pen.

    A premix is Pre-Mixes even when the name also says Fresh, Heifer, or
    Close Dry Heifers. Caustic Wheat is Pre-Mixes. Close Dry Heifers is
    In Calf Heifers. A Close Drys ration is Dry Cows even when the pen
    name does not say dry. The ALH Fresh ration, and an ALH pen that is
    only FRESH, are Milkers. There is no FRESH group.

    Dry Matter Intake passes premix_group=False so those pens stay in the
    heading they would have without the Pre-Mixes rule.
    """
    if premix_group and (
        _name_is_premix(ration_name)
        or _name_is_premix(pen_name)
        or _is_caustic_wheat(ration_name)
        or _is_caustic_wheat(pen_name)
    ):
        return "pre-mixes"
    if _is_close_dry_heifers(ration_name) or _is_close_dry_heifers(pen_name):
        return "in-calf-heifers"
    found = [
        group_id
        for group_id in (classify_name(ration_name), classify_name(pen_name))
        if group_id
    ]
    if not found:
        if _ration_is_close_drys(ration_name):
            return "dry-cows"
        if _ration_is_alh_fresh(ration_name) or _alh_fresh_pen(
            pen_name, allow_premix=not premix_group
        ):
            return "milkers"
        other = _other_group_from_pen(pen_name)
        if other == "pre-mixes" and not premix_group:
            other = None
        return other or "other"
    return min(found, key=lambda group_id: _GROUP_ORDER[group_id])


def classify_dmi_ration(ration_name: str | None, pen_name: str | None) -> str:
    """Feed %'s heading for one Dry Matter Intake pen, without Pre-Mixes."""
    return classify_ration(ration_name, pen_name, premix_group=False)


def feed_percent_pen_is_premix(ration_name: str | None, pen_name: str | None) -> bool:
    """True when this pen is a Pre-Mix on Feed %'s, Table by Ration, or Table by Day."""
    return classify_ration(ration_name, pen_name) == "pre-mixes"


def dmi_group_rank(group_id: str) -> int:
    """Most specific Feed % heading first, so a pen on two rations keeps one tile."""
    if group_id in _GROUP_ORDER:
        return _GROUP_ORDER[group_id]
    if group_id == "dry-cows":
        return len(_GROUP_ORDER)
    return len(_GROUP_ORDER) + 1


def gauge_tone(percent: float | None) -> str:
    """Colour a feed percent against a target of 100.

    Well below target (around 12) is red. Near 100, including 97.5 and 100,
    is green. Anything over 100, including 102.7, is orange.
    """
    if percent is None:
        return "unknown"
    if percent < 90:
        return "red"
    if percent <= TARGET_PERCENT:
        return "green"
    return "orange"


def gauge_fill(percent: float | None) -> float:
    if percent is None:
        return 0.0
    return max(0.0, min(float(percent), TARGET_PERCENT))


def _field(row: Any, name: str) -> Any:
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name, None)


def combined_feed_percent(rows: list[Any]) -> float | None:
    """Cow-weighted feed percent. Falls back to a plain average when no cows are set."""
    cows = 0.0
    weighted = 0.0
    percents: list[float] = []
    for row in rows:
        percent = _field(row, "feed_percent")
        if percent is None:
            continue
        value = float(percent)
        percents.append(value)
        cow_count = float(_field(row, "cow_count") or 0)
        cows += cow_count
        weighted += cow_count * value
    if cows:
        return weighted / cows
    if percents:
        return sum(percents) / len(percents)
    return None


def _pen_view(record: FeedRateRecord) -> dict[str, Any]:
    percent = record.feed_percent
    return {
        "name": record.group_name or "",
        "ration_name": record.ration_name or "",
        "cow_count": record.cow_count,
        "feed_percent": percent,
        "fill": gauge_fill(percent),
        "tone": gauge_tone(None if percent is None else float(percent)),
        "total_fresh": record.total_fresh,
        "total_dm": record.total_dm,
        "dm_kg_per_cow": record.dm_kg_per_cow,
        "cost": record.cost,
    }


def pen_identity(name: str | None) -> str | None:
    """Key for one pen gauge. A blank name is not a pen.

    A second feed of the same pen is the same gauge, even when that feed
    differs only by case or spacing.
    """
    text = " ".join((name or "").split())
    if not text:
        return None
    return text.casefold()


def group_label(group_id: str) -> str:
    return _GROUP_LABELS.get(group_id, group_id)


def _pen_key(name: str | None, index: int) -> str:
    """Same pen, even if the second feed differs only by case or spacing.

    A blank name is not a pen, so those rows stay separate.
    """
    identity = pen_identity(name)
    if identity is None:
        return f"\0{index}"
    return identity


def _sum_present(rows: list[Any], name: str) -> float | None:
    values = [float(_field(row, name)) for row in rows if _field(row, name) is not None]
    if not values:
        return None
    return sum(values)


def _merged_pen_view(rows: list[FeedRateRecord]) -> dict[str, Any]:
    """One output for a pen that is fed more than once in the day.

    Each feed percent is that load's share of the recipe, so the day's
    output is those shares added together. The cows are the same animals
    and are counted once. Fresh weight, dry matter, and cost are the loads
    added together.
    """
    name = next(
        ((row.group_name or "").strip() for row in rows if (row.group_name or "").strip()),
        "",
    )
    ration_names: list[str] = []
    for row in rows:
        label = (row.ration_name or "").strip()
        if label and label not in ration_names:
            ration_names.append(label)
    cow_counts = [float(row.cow_count) for row in rows if row.cow_count is not None]
    cows = max(cow_counts) if cow_counts else None
    percents = [float(row.feed_percent) for row in rows if row.feed_percent is not None]
    percent = sum(percents) if percents else None
    total_dm = _sum_present(rows, "total_dm")
    if cows and total_dm is not None:
        dm_per_cow: float | None = total_dm / cows
    else:
        dm_per_cow = _sum_present(rows, "dm_kg_per_cow")
    return {
        "name": name,
        "ration_name": " · ".join(ration_names),
        "cow_count": cows,
        "feed_percent": percent,
        "fill": gauge_fill(percent),
        "tone": gauge_tone(percent),
        "total_fresh": _sum_present(rows, "total_fresh"),
        "total_dm": total_dm,
        "dm_kg_per_cow": dm_per_cow,
        "cost": _sum_present(rows, "cost"),
    }


def _pens_from_rows(rows: list[FeedRateRecord]) -> list[dict[str, Any]]:
    buckets: dict[str, list[FeedRateRecord]] = {}
    order: list[str] = []
    for index, row in enumerate(rows):
        key = _pen_key(row.group_name, index)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(row)
    pens = [
        _pen_view(batch[0]) if len(batch) == 1 else _merged_pen_view(batch)
        for batch in (buckets[key] for key in order)
    ]
    pens.sort(key=_pen_display_key)
    return pens


def _pen_display_key(pen: dict[str, Any]) -> tuple:
    """Ration first, then green, amber, red, then the pen name."""
    return (
        (pen.get("ration_name") or "").casefold(),
        _TONE_ORDER.get(pen.get("tone") or "unknown", 9),
        (pen.get("name") or "").casefold(),
    )


def ration_lines(pens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One line per ration. Pens on that line stay in display order."""
    lines: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for pen in pens:
        ration = pen.get("ration_name") or ""
        if current is None or current["ration_name"] != ration:
            current = {"ration_name": ration, "pens": []}
            lines.append(current)
        current["pens"].append(pen)
    return lines


def farm_code_from_pen(pen_name: str | None) -> str | None:
    """Farm code named by a pen. The Feedlync farm field is not a farm.

    The first matching word wins. "Bank Heifers" is BNK, "CO FRESH" and
    "CO Heifers" are COF, "Parkes Highs" is PRK, "SFR Sand pen" is SFR,
    and "ALH Low milkers" is ALH. A pen with none of those words is left
    out of the farm rows.
    """
    text = _normalise(pen_name)
    if not text:
        return None
    for word in text.split():
        code = _PEN_FARM_TOKENS.get(word)
        if code:
            return code
    return None


def _compact_name(value: str | None) -> str:
    return _normalise(value).replace(" ", "")


def _word_is_weaverwood_code(word: str) -> bool:
    """WW, WWF, or WW followed by digits, as in WW1."""
    if word in {"ww", "wwf"}:
        return True
    return word.startswith("ww") and word[2:].isdigit()


def name_is_weaverwood(value: str | None) -> bool:
    """WeaverWood Farm, Weaverwood, WWF, or WW, including WW1."""
    text = _normalise(value)
    if not text:
        return False
    compact = text.replace(" ", "")
    if "weaverwood" in compact:
        return True
    return any(_word_is_weaverwood_code(word) for word in text.split())


def name_is_dorfold(value: str | None) -> bool:
    """Dorfold, including a Dorfold Hall pen or farm name."""
    return _contains(_normalise(value), "dorfold")


def feed_farm_display_name(farm_code: str) -> str:
    if farm_code == WEAVERWOOD_FARM_ID:
        return WEAVERWOOD_FARM_NAME
    return farm_code


def feed_farm_code(
    pen_name: str | None,
    *,
    farm_name: str | None = None,
    ration_name: str | None = None,
) -> str | None:
    """Farm for Feed %'s and Dry Matter Intake.

    An existing herd token on the pen still wins, so ALH Calf shed stays
    ALH. Otherwise WeaverWood is its own farm and Dorfold is ALH. WW,
    including WW1, is WeaverWood. The Feedlync farm name is used when the
    pen itself does not name a farm.
    """
    existing = farm_code_from_pen(pen_name)
    if existing:
        return existing
    for value in (pen_name, farm_name, ration_name):
        if name_is_dorfold(value):
            return "ALH"
        if name_is_weaverwood(value):
            return WEAVERWOOD_FARM_ID
    return None


def grouped_feed_farm_name(
    farm_name: str | None,
    *,
    sibling_names: list[str] | None = None,
) -> str:
    """Operators and Feed Usage farm label.

    WeaverWood stays WeaverWood. Dorfold uses the ALH or Thomasson farm
    name already in the same import, or ALH when that name is missing.
    """
    raw = (farm_name or "").strip()
    if name_is_weaverwood(raw):
        return WEAVERWOOD_FARM_NAME
    if name_is_dorfold(raw):
        for sibling in sibling_names or []:
            label = (sibling or "").strip()
            if not label or name_is_dorfold(label) or name_is_weaverwood(label):
                continue
            compact = _compact_name(label)
            if "alh" in compact or "thomasson" in compact:
                return label
        return "ALH"
    return raw


def _group_view(group_id: str, rows: list[FeedRateRecord]) -> dict[str, Any]:
    pens = _pens_from_rows(rows)
    percent = combined_feed_percent(pens)
    # A premix is mixed for a ration that already counts its cows. Adding
    # numberOfAnimals again inflates the group and the herd. A pen fed
    # twice is already one tile, so its cows are counted once.
    if group_id == "pre-mixes":
        cows = 0.0
    else:
        cows = sum(float(pen["cow_count"] or 0) for pen in pens)
    return {
        "id": group_id,
        "label": _GROUP_LABELS[group_id],
        "feed_percent": percent,
        "fill": gauge_fill(percent),
        "tone": gauge_tone(percent),
        "pen_count": len(pens),
        "cow_count": cows,
        "pens": pens,
        "ration_lines": ration_lines(pens),
    }


def _groups_from_buckets(buckets: dict[str, list[FeedRateRecord]]) -> list[dict[str, Any]]:
    return [
        _group_view(group_id, buckets[group_id])
        for group_id in DISPLAY_ORDER
        if buckets.get(group_id)
    ]


def feed_rations_report(
    db: Session,
    *,
    selected_group: str | None = None,
    selected_farm: str | None = None,
) -> dict[str, Any]:
    """Group the current feed-rate snapshot into herd gauges and one set per farm.

    Herd gauges use every pen except Pre-Mixes. Each farm set uses only pens
    whose names name that farm. A pen list opens only for a farm and group
    pair that exists. Pre-Mixes and premix pens stay off this page.
    """
    records = list(
        db.scalars(
            select(FeedRateRecord).order_by(
                FeedRateRecord.ration_name,
                FeedRateRecord.group_name,
                FeedRateRecord.id,
            )
        ).all()
    )
    herd_buckets: dict[str, list[FeedRateRecord]] = {}
    farm_buckets: dict[str, dict[str, list[FeedRateRecord]]] = {}
    shown = 0
    for record in records:
        if feed_percent_pen_is_premix(record.ration_name, record.group_name):
            continue
        shown += 1
        group_id = classify_ration(record.ration_name, record.group_name)
        herd_buckets.setdefault(group_id, []).append(record)
        farm_code = feed_farm_code(
            record.group_name,
            farm_name=record.farm_name,
            ration_name=record.ration_name,
        )
        if farm_code:
            farm_buckets.setdefault(farm_code, {}).setdefault(group_id, []).append(record)

    groups = _groups_from_buckets(herd_buckets)
    farms = [
        {
            "id": farm_code,
            "name": feed_farm_display_name(farm_code),
            "groups": _groups_from_buckets(farm_buckets[farm_code]),
        }
        for farm_code in FEED_FARM_OPTIONS
        if farm_buckets.get(farm_code)
    ]

    farm = next((item for item in farms if item["id"] == selected_farm), None)
    farm_groups = {group["id"] for group in farm["groups"]} if farm else set()
    selected = selected_group if farm and selected_group in farm_groups else None
    latest = db.scalar(select(func.max(FeedRateRecord.import_timestamp)))
    scraped = db.scalar(select(func.max(FeedRateRecord.scraped_date)))
    return {
        "groups": groups,
        "farms": farms,
        "selected_group": selected,
        "selected_farm": farm["id"] if selected else None,
        "farm_label": _farm_label([record.farm_name for record in records]),
        "row_count": shown if shown else len(records),
        "latest_import": _fmt_when(latest),
        "scraped_date": scraped.strftime("%d %b %Y") if scraped else None,
        "target": TARGET_PERCENT,
    }
