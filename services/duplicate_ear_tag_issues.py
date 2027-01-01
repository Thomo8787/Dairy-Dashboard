"""Issues when two animals share an ear tag.

Births and the current herd file can both carry an ear tag. Birth import
keeps the first row for a farm and ear tag, so a later calf with that tag
is stored here before the drop. The Issues list then names the farm, each
animal id, and the ear tag.
"""

from __future__ import annotations

from typing import Any

import pandas as pd
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from services.database import HerdBirth, HerdInventory, HerdSharedBirthEarTag
from services.duplicate_animals import ear_tag_key
from services.farms import FARMS_BY_CODE, HERD_FARM_OPTIONS

_METRIC = "duplicate_ear_tag"
_LABEL_PREFIX = "Duplicate ear tag"


def animal_key(farm: str, cow_id: str) -> tuple[str, str] | None:
    """One animal on a DairyComp. ALH and BNK share a DairyComp, so the same id is one animal."""
    farm_code = (farm or "").strip().upper()
    animal_id = (cow_id or "").strip()
    farm_info = FARMS_BY_CODE.get(farm_code)
    if farm_info is None or not animal_id:
        return None
    return (farm_info.dairy_data_group, animal_id)


def shared_birth_ear_tag_rows(df: pd.DataFrame) -> list[dict[str, str]]:
    """Birth rows whose farm and ear tag are also on a different animal id."""
    if df.empty or "ID" not in df.columns or "ETAG" not in df.columns or "Farm" not in df.columns:
        return []
    grouped: dict[tuple[str, str], list[dict[str, str]]] = {}
    for farm, cow_id, etag in zip(df["Farm"], df["ID"], df["ETAG"], strict=False):
        farm_code = str(farm or "").strip().upper()
        animal_id = str(cow_id or "").strip()
        tag = ear_tag_key(None if etag is None else str(etag))
        if not farm_code or not animal_id or not tag or farm_code not in FARMS_BY_CODE:
            continue
        grouped.setdefault((farm_code, tag), []).append(
            {"farm": farm_code, "cow_id": animal_id, "etag": tag}
        )
    rows: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for members in grouped.values():
        ids = {row["cow_id"] for row in members}
        if len(ids) < 2:
            continue
        for row in members:
            key = (row["farm"], row["cow_id"], row["etag"])
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)
    return rows


def replace_shared_birth_ear_tags(db: Session, farm: str, df: pd.DataFrame) -> int:
    """Replace the shared-tag birth animals stored for one farm."""
    farm_code = (farm or "").strip().upper()
    db.execute(delete(HerdSharedBirthEarTag).where(HerdSharedBirthEarTag.farm == farm_code))
    rows = [row for row in shared_birth_ear_tag_rows(df) if row["farm"] == farm_code]
    for row in rows:
        db.add(
            HerdSharedBirthEarTag(
                farm=row["farm"],
                cow_id=row["cow_id"],
                etag=row["etag"],
            )
        )
    db.flush()
    return len(rows)


def clear_shared_birth_ear_tags(db: Session, farm: str) -> None:
    farm_code = (farm or "").strip().upper()
    db.execute(delete(HerdSharedBirthEarTag).where(HerdSharedBirthEarTag.farm == farm_code))


def _remember(
    animals: dict[str, dict[tuple[str, str], dict[str, str]]],
    farm: Any,
    cow_id: Any,
    etag: Any,
) -> None:
    farm_code = str(farm or "").strip().upper()
    animal_id = str(cow_id or "").strip()
    tag = ear_tag_key(None if etag is None else str(etag))
    key = animal_key(farm_code, animal_id)
    if key is None or not tag:
        return
    by_animal = animals.setdefault(tag, {})
    current = by_animal.get(key)
    if current is None:
        by_animal[key] = {"farm": farm_code, "cow_id": animal_id}
        return
    # Prefer the farm named on the herd file when the same DairyComp id is on ALH and BNK.
    if current["farm"] not in HERD_FARM_OPTIONS or (
        farm_code in HERD_FARM_OPTIONS
        and HERD_FARM_OPTIONS.index(farm_code) < HERD_FARM_OPTIONS.index(current["farm"])
    ):
        by_animal[key] = {"farm": farm_code, "cow_id": animal_id}


def _id_list(ids: list[str]) -> str:
    if len(ids) == 1:
        return ids[0]
    if len(ids) == 2:
        return f"{ids[0]} and {ids[1]}"
    return ", ".join(ids[:-1]) + f", and {ids[-1]}"


def duplicate_ear_tag_comment(animals: list[dict[str, str]], tag: str) -> str:
    """Farm, each animal id, and the ear tag, for the Issues comment."""
    farms = []
    for animal in animals:
        if animal["farm"] not in farms:
            farms.append(animal["farm"])
    if len(farms) == 1:
        ids = _id_list([animal["cow_id"] for animal in animals])
        return f"Farm {farms[0]}. Animal ids {ids}. Ear tag {tag}."
    parts = [f"{animal['farm']} {animal['cow_id']}" for animal in animals]
    return f"Farms {', '.join(farms)}. Animals {' and '.join(parts) if len(parts) == 2 else ', '.join(parts)}. Ear tag {tag}."


def _issue_farm(animals: list[dict[str, str]]) -> str:
    farms = []
    for animal in animals:
        if animal["farm"] not in farms:
            farms.append(animal["farm"])
    if len(farms) == 1:
        return farms[0]
    ordered = [code for code in HERD_FARM_OPTIONS if code in farms]
    return ordered[0] if ordered else farms[0]


def _animals_by_tag(rows: list[dict[str, Any]]) -> dict[str, dict[tuple[str, str], dict[str, str]]]:
    animals: dict[str, dict[tuple[str, str], dict[str, str]]] = {}
    for row in rows:
        _remember(animals, row.get("farm"), row.get("cow_id"), row.get("etag"))
    return animals


def _sorted_members(by_animal: dict[tuple[str, str], dict[str, str]]) -> list[dict[str, str]]:
    return sorted(
        by_animal.values(),
        key=lambda item: (
            HERD_FARM_OPTIONS.index(item["farm"]) if item["farm"] in HERD_FARM_OPTIONS else 99,
            item["cow_id"],
        ),
    )


def duplicate_ear_tag_issues_from_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One issue per ear tag that sits on two or more animals in these rows."""
    issues: list[dict[str, Any]] = []
    for tag, by_animal in _animals_by_tag(rows).items():
        if len(by_animal) < 2:
            continue
        members = _sorted_members(by_animal)
        farm = _issue_farm(members)
        issues.append(
            {
                "farm": farm,
                "metric": _METRIC,
                "label": f"{_LABEL_PREFIX} {tag}",
                "value": len(members),
                "baseline": 1,
                "value_text": str(len(members)),
                "baseline_text": "1 animal",
                "value_title": "Animals with this ear tag",
                "baseline_title": "An ear tag belongs on one animal",
                "comment": duplicate_ear_tag_comment(members, tag),
                "href": "/events/births",
            }
        )
    issues.sort(key=lambda issue: (issue["farm"], issue["label"]))
    return issues


def _rows_from_query(db: Session, query) -> list[dict[str, Any]]:
    return [
        {"farm": farm, "cow_id": cow_id, "etag": etag}
        for farm, cow_id, etag in db.execute(query)
    ]


def duplicate_ear_tag_issues(db: Session) -> list[dict[str, Any]]:
    """Shared ear tags on births, including a dropped birth row, and on herd animals.

    Births and the herd file are checked on their own. A birth id and a later
    herd id for the same ear tag can be one animal whose number changed.
    """
    birth_rows = _rows_from_query(
        db,
        select(HerdBirth.farm, HerdBirth.cow_id, HerdBirth.etag).where(HerdBirth.etag.isnot(None)),
    )
    birth_rows.extend(
        _rows_from_query(
            db,
            select(
                HerdSharedBirthEarTag.farm,
                HerdSharedBirthEarTag.cow_id,
                HerdSharedBirthEarTag.etag,
            ),
        )
    )
    herd_rows = _rows_from_query(
        db,
        select(HerdInventory.farm, HerdInventory.cow_id, HerdInventory.etag).where(
            HerdInventory.etag.isnot(None)
        ),
    )
    birth_animals = _animals_by_tag(birth_rows)
    herd_animals = _animals_by_tag(herd_rows)
    flagged = {
        tag
        for tag, by_animal in birth_animals.items()
        if len(by_animal) >= 2
    } | {
        tag
        for tag, by_animal in herd_animals.items()
        if len(by_animal) >= 2
    }
    merged_rows: list[dict[str, Any]] = []
    for tag in flagged:
        for source in (birth_animals.get(tag, {}), herd_animals.get(tag, {})):
            for animal in source.values():
                merged_rows.append(
                    {"farm": animal["farm"], "cow_id": animal["cow_id"], "etag": tag}
                )
    return duplicate_ear_tag_issues_from_rows(merged_rows)
