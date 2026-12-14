"""Feed Rations gauges from the imported Feedlync feed rate.

Headings come from the ration name or the pen name already stored on each
imported row. The pen is that row's group name. There is no separate pen list.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from services.database import FeedRateRecord
from services.feed_import import _farm_label, _fmt_when

TARGET_PERCENT = 100.0

# More specific headings first so "bulling heifer" is not filed as youngstock.
RATION_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("bulling-heifer", "BULLING HEIFER", ("bulling",)),
    ("pregnant-heifer", "PREGNANT HEIFER", ("pregnant", "in calf")),
    ("close-up", "CLOSE UP", ("close up",)),
    ("far-off", "FAR OFF", ("far off",)),
    ("milkers", "MILKERS", ("milker", "milking")),
    ("youngstock", "YOUNGSTOCK", ("youngstock", "young stock", "calf", "calves", "heifer")),
)
_GROUP_ORDER = {group_id: index for index, (group_id, _label, _tokens) in enumerate(RATION_GROUPS)}
_GROUP_LABELS = {group_id: label for group_id, label, _tokens in RATION_GROUPS}
_GROUP_LABELS["other"] = "OTHER"
# Shown left to right. Classification above stays most-specific-first.
DISPLAY_ORDER = (
    "milkers",
    "close-up",
    "far-off",
    "bulling-heifer",
    "pregnant-heifer",
    "youngstock",
    "other",
)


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


def classify_ration(ration_name: str | None, pen_name: str | None) -> str:
    """Pick the most specific heading named by the ration or the pen."""
    found = [
        group_id
        for group_id in (classify_name(ration_name), classify_name(pen_name))
        if group_id
    ]
    if not found:
        return "other"
    return min(found, key=lambda group_id: _GROUP_ORDER[group_id])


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


def combined_feed_percent(rows: list[Any]) -> float | None:
    """Cow-weighted feed percent. Falls back to a plain average when no cows are set."""
    cows = 0.0
    weighted = 0.0
    percents: list[float] = []
    for row in rows:
        percent = row.feed_percent
        if percent is None:
            continue
        value = float(percent)
        percents.append(value)
        cow_count = float(row.cow_count or 0)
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


def feed_rations_report(db: Session, *, selected_group: str | None = None) -> dict[str, Any]:
    """Group the current feed-rate snapshot into gauge headings and their pens."""
    records = list(
        db.scalars(
            select(FeedRateRecord).order_by(
                FeedRateRecord.ration_name,
                FeedRateRecord.group_name,
                FeedRateRecord.id,
            )
        ).all()
    )
    buckets: dict[str, list[FeedRateRecord]] = {}
    for record in records:
        group_id = classify_ration(record.ration_name, record.group_name)
        buckets.setdefault(group_id, []).append(record)

    groups = []
    for group_id in DISPLAY_ORDER:
        rows = buckets.get(group_id)
        if not rows:
            continue
        percent = combined_feed_percent(rows)
        pens = [_pen_view(row) for row in rows]
        pens.sort(key=lambda pen: ((pen["name"] or "").casefold(), (pen["ration_name"] or "").casefold()))
        cows = sum(float(row.cow_count or 0) for row in rows)
        groups.append(
            {
                "id": group_id,
                "label": _GROUP_LABELS[group_id],
                "feed_percent": percent,
                "fill": gauge_fill(percent),
                "tone": gauge_tone(percent),
                "pen_count": len(pens),
                "cow_count": cows,
                "pens": pens,
            }
        )

    known = {group["id"] for group in groups}
    selected = selected_group if selected_group in known else None
    latest = db.scalar(select(func.max(FeedRateRecord.import_timestamp)))
    scraped = db.scalar(select(func.max(FeedRateRecord.scraped_date)))
    return {
        "groups": groups,
        "selected_group": selected,
        "farm_label": _farm_label([record.farm_name for record in records]),
        "row_count": len(records),
        "latest_import": _fmt_when(latest),
        "scraped_date": scraped.strftime("%d %b %Y") if scraped else None,
        "target": TARGET_PERCENT,
    }
