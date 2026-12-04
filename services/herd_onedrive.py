"""Discover and download DairyComp DCEXPORT files from Parlours OneDrive."""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from services.farms import FARMS_BY_CODE
from services.graph_client import GRAPH_BASE, auth_mode, graph_get_bytes, require_azure_config
from services.graph_onedrive import GraphOneDriveService, resolved_onedrive_user
from services.herd_import_utils import SHARED_HERD_SOURCE_FARM

logger = logging.getLogger(__name__)

DCEXPORT_FOLDER_RE = re.compile(r"^DCEXPORT([A-Z]{3})$", re.IGNORECASE)
CSV_SUFFIXES = {".csv"}

KIND_EVENTS = "events"
KIND_INVENTORY = "inventory"
KIND_BIRTHS = "births"
KIND_PREG_RATE = "preg_rate"

# ALHPREGRATE, BNKPREGRATE, COFPREGRATE, SFRPREGRATE, PRKPREGRATE.
# A file named only PREGRATE is not this report and is left alone.
_PREGRATE_FILE_RE = re.compile(r"^([A-Z]{3})PREGRATE$", re.IGNORECASE)


def local_herd_export_dir() -> Path | None:
    raw = os.environ.get("LOCAL_HERD_EXPORT_DIR", "").strip()
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_dir() else None


def herd_import_configured() -> bool:
    if local_herd_export_dir() is not None:
        return True
    if os.environ.get("ONEDRIVE_SHARE_URL", "").strip() or resolved_onedrive_user():
        return not require_azure_config()
    return False


def herd_import_config_error() -> str | None:
    """Human-readable reason the cron/web import cannot start, or None if ready."""
    if herd_import_configured():
        return None
    missing_azure = require_azure_config()
    if missing_azure:
        return (
            "Herd import is not configured. Missing "
            + ", ".join(missing_azure)
            + " on this service (copy them from dairy-dashboard)."
        )
    return (
        "Herd import is not configured. Set ONEDRIVE_SHARE_URL / ONEDRIVE_USER "
        "or LOCAL_HERD_EXPORT_DIR."
    )


def preg_rate_farm_from_filename(name: str) -> str | None:
    """Farm code from ALHPREGRATE.CSV. A bare PREGRATE file returns None."""
    match = _PREGRATE_FILE_RE.match(Path(name).stem.upper())
    if not match:
        return None
    code = match.group(1)
    return code if code in FARMS_BY_CODE else None


def is_bare_preg_rate_file(name: str) -> bool:
    return Path(name).stem.upper() == "PREGRATE"


def classify_csv_kind(name: str) -> str | None:
    # The ALH folder also contains a cloud-only file named PREGRATE. The
    # pregnancy-rate report is the farm-named file (ALHPREGRATE, BNKPREGRATE).
    if is_bare_preg_rate_file(name):
        return None
    upper = name.upper()
    if "EVENT" in upper:
        return KIND_EVENTS
    if "BORN" in upper or "BIRTH" in upper:
        return KIND_BIRTHS
    if "INV" in upper:
        return KIND_INVENTORY
    if preg_rate_farm_from_filename(name):
        return KIND_PREG_RATE
    return None


def _log_ignored_preg_rate(name: str, relative_path: str) -> None:
    if is_bare_preg_rate_file(name):
        logger.info(
            "Ignoring %s; pregnancy rates come from the farm-named files",
            relative_path,
        )


def farm_code_from_dcexport_name(name: str) -> str | None:
    stem = Path(name).stem.upper()
    match = DCEXPORT_FOLDER_RE.match(stem)
    if not match:
        return None
    code = match.group(1)
    return code if code in FARMS_BY_CODE else None


def _local_mtime_iso(path: Path) -> str:
    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return mtime.isoformat().replace("+00:00", "Z")


def _discover_local() -> list[dict[str, Any]]:
    root = local_herd_export_dir()
    if root is None:
        return []
    found: list[dict[str, Any]] = []
    for child in root.iterdir():
        farm = farm_code_from_dcexport_name(child.name)
        if farm is None:
            continue
        if child.is_file() and child.suffix.lower() in CSV_SUFFIXES:
            _log_ignored_preg_rate(child.name, child.name)
            kind = classify_csv_kind(child.name) or KIND_EVENTS
            found.append(
                {
                    "farm": _file_farm(farm, child.name, kind),
                    "kind": kind,
                    "name": child.name,
                    "relative_path": child.name,
                    "last_modified": _local_mtime_iso(child),
                    "local_path": child,
                }
            )
            continue
        if not child.is_dir():
            continue
        for file_path in child.iterdir():
            if not file_path.is_file() or file_path.suffix.lower() not in CSV_SUFFIXES:
                continue
            rel = f"{child.name}/{file_path.name}"
            _log_ignored_preg_rate(file_path.name, rel)
            kind = classify_csv_kind(file_path.name)
            if kind is None:
                continue
            found.append(
                {
                    "farm": _file_farm(farm, file_path.name, kind),
                    "kind": kind,
                    "name": file_path.name,
                    "relative_path": rel,
                    "last_modified": _local_mtime_iso(file_path),
                    "local_path": file_path,
                }
            )
    return found


# Recently uploaded large CSVs (ALHEVENTS is ~50MB) can 404/409 until OneDrive finishes
# processing. Retry those statuses; small mail attachments should not.
_CONTENT_RETRY_STATUSES = frozenset({404, 409, 423})
_LARGE_FILE_BYTES = 5_000_000


def _download_graph_item(service: GraphOneDriveService, item: dict) -> bytes:
    parent = item.get("parentReference") or {}
    drive_id = parent.get("driveId") or service._drive_id
    item_id = item.get("id")
    if drive_id and item_id:
        url = f"{GRAPH_BASE}/drives/{drive_id}/items/{item_id}/content"
    elif auth_mode() == "delegated" and not service.user:
        url = f"{GRAPH_BASE}/me/drive/items/{item_id}/content"
    else:
        url = f"{GRAPH_BASE}/users/{quote(service.user)}/drive/items/{item_id}/content"
    size = int(item.get("size") or 0)
    timeout: int | tuple[int, int] = (30, 600) if size >= _LARGE_FILE_BYTES else (30, 180)
    logger.info(
        "Downloading OneDrive %s (%s bytes)",
        item.get("name") or item_id,
        size or "unknown",
    )
    return graph_get_bytes(
        url,
        timeout=timeout,
        extra_retry_statuses=_CONTENT_RETRY_STATUSES,
        max_attempts=8,
    )


def _discover_onedrive() -> list[dict[str, Any]]:
    service = GraphOneDriveService()
    found: list[dict[str, Any]] = []
    for item in service._list_folder_page(service._root_children_url()):
        name = item.get("name") or ""
        farm = farm_code_from_dcexport_name(name)
        if farm is None:
            continue
        if item.get("file"):
            _log_ignored_preg_rate(name, name)
            kind = classify_csv_kind(name) or KIND_EVENTS
            found.append(
                {
                    "farm": _file_farm(farm, name, kind),
                    "kind": kind,
                    "name": name,
                    "relative_path": name,
                    "last_modified": item.get("lastModifiedDateTime") or "",
                    "graph_item": item,
                }
            )
            continue
        if not item.get("folder"):
            continue
        parent = item.get("parentReference") or {}
        drive_id = parent.get("driveId") or service._drive_id
        folder_id = item.get("id")
        if not drive_id or not folder_id:
            continue
        children_url = service._item_children_url(drive_id, folder_id)
        for child in service._list_folder_page(children_url):
            child_name = child.get("name") or ""
            if not child.get("file"):
                continue
            rel = f"{name}/{child_name}"
            _log_ignored_preg_rate(child_name, rel)
            kind = classify_csv_kind(child_name)
            if kind is None:
                continue
            found.append(
                {
                    "farm": _file_farm(farm, child_name, kind),
                    "kind": kind,
                    "name": child_name,
                    "relative_path": rel,
                    "last_modified": child.get("lastModifiedDateTime") or "",
                    "graph_item": child,
                }
            )
    return found


def _file_farm(folder_farm: str, filename: str, kind: str) -> str:
    """BNKPREGRATE lives in the ALH folder, so the farm comes from the file name."""
    if kind == KIND_PREG_RATE:
        return preg_rate_farm_from_filename(filename) or folder_farm
    return folder_farm


def discover_dcexport_files() -> list[dict[str, Any]]:
    if local_herd_export_dir() is not None:
        return _discover_local()
    return _discover_onedrive()


def download_dcexport_file(entry: dict[str, Any]) -> bytes:
    local_path = entry.get("local_path")
    if local_path is not None:
        return Path(local_path).read_bytes()
    item = entry.get("graph_item")
    if not item:
        raise FileNotFoundError(f"No download source for {entry.get('relative_path')}")
    service = GraphOneDriveService()
    return _download_graph_item(service, item)


def _preg_rate_rank(entry: dict[str, Any]) -> tuple[int, str]:
    """Prefer BNKPREGRATE inside DCEXPORTALH, and each other farm's own folder."""
    farm = str(entry.get("farm") or "").upper()
    path = str(entry.get("relative_path") or "").replace("\\", "/").upper()
    folder = path.split("/")[0] if "/" in path else ""
    expected = "DCEXPORTALH" if farm == "BNK" else f"DCEXPORT{farm}"
    return (0 if folder == expected else 1, path)


def files_for_kind(kind: str) -> list[dict[str, Any]]:
    entries = [entry for entry in discover_dcexport_files() if entry.get("kind") == kind]
    if kind == KIND_PREG_RATE:
        # ALHPREGRATE and BNKPREGRATE are separate files in DCEXPORTALH.
        # Do not drop BNK the way a shared inventory file is dropped.
        chosen: dict[str, dict[str, Any]] = {}
        for entry in entries:
            farm = str(entry.get("farm") or "").upper()
            if farm not in FARMS_BY_CODE:
                continue
            current = chosen.get(farm)
            if current is None or _preg_rate_rank(entry) < _preg_rate_rank(current):
                if current is not None:
                    logger.info(
                        "Using %s for %s pregnancy rates instead of %s",
                        entry.get("relative_path"),
                        farm,
                        current.get("relative_path"),
                    )
                chosen[farm] = entry
            else:
                logger.info(
                    "Using %s for %s pregnancy rates instead of %s",
                    current.get("relative_path"),
                    farm,
                    entry.get("relative_path"),
                )
        return [chosen[code] for code in FARMS_BY_CODE if code in chosen]
    has_alh = any(entry.get("farm") == SHARED_HERD_SOURCE_FARM for entry in entries)
    if not has_alh:
        return entries
    filtered = [entry for entry in entries if entry.get("farm") != "BNK"]
    skipped = len(entries) - len(filtered)
    if skipped:
        logger.info(
            "Skipping DCEXPORTBNK %s file(s); BNK is split from DCEXPORTALH using BNAME",
            kind,
        )
    return filtered
