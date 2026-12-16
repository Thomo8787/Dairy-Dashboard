"""Loads Müller selected for payment, from the Results Notification PDF."""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select

from services.bactoscan import cap_bactoscan
from services.database import NmlMilkResult, NmlPaymentLoad, get_session
from services.farms import HERD_FARM_OPTIONS

_QUALITY_FIELDS = ("butterfat_pct", "protein_pct", "scc", "bactoscan", "urea_pct", "fpd")


def save_payment_loads(records: list[dict[str, Any]]) -> int:
    """Insert or update payment loads. Returns how many rows were written."""
    if not records:
        return 0
    written = 0
    with get_session() as db:
        for record in records:
            producer_ref = (record.get("producer_ref") or "").strip()
            sample_date = record.get("sample_date")
            sample_id = (record.get("sample_id") or "").strip()
            if not producer_ref or sample_date is None or not sample_id:
                continue
            row = db.scalar(
                select(NmlPaymentLoad).where(
                    NmlPaymentLoad.producer_ref == producer_ref,
                    NmlPaymentLoad.sample_date == sample_date,
                    NmlPaymentLoad.sample_id == sample_id,
                )
            )
            if row is None:
                row = NmlPaymentLoad(
                    producer_ref=producer_ref,
                    sample_date=sample_date,
                    sample_id=sample_id,
                )
                db.add(row)
            row.farm = record.get("farm")
            row.vat_order = record.get("vat_order")
            row.butterfat_pct = record.get("butterfat_pct")
            row.protein_pct = record.get("protein_pct")
            row.scc = record.get("scc")
            row.bactoscan = record.get("bactoscan")
            row.urea_pct = record.get("urea_pct")
            row.fpd = record.get("fpd")
            row.antibiotic_pass = record.get("antibiotic_pass")
            row.report_month = record.get("report_month")
            row.report_date = record.get("report_date")
            row.source_message_id = record.get("source_message_id")
            row.source_file = record.get("source_file")
            row.imported_at = dt.datetime.now(dt.timezone.utc)
            written += 1
    return written


def list_payment_loads(
    *,
    farms: list[str] | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
) -> dict[str, Any]:
    """Payment loads for the selected farms, oldest date first."""
    selected = [code.upper() for code in (farms or list(HERD_FARM_OPTIONS)) if code]
    if not selected:
        selected = list(HERD_FARM_OPTIONS)
    with get_session() as db:
        query = select(NmlPaymentLoad).where(NmlPaymentLoad.farm.in_(selected))
        if date_from is not None:
            query = query.where(NmlPaymentLoad.sample_date >= date_from)
        if date_to is not None:
            query = query.where(NmlPaymentLoad.sample_date <= date_to)
        rows = db.scalars(query.order_by(NmlPaymentLoad.sample_date, NmlPaymentLoad.sample_id)).all()
        payload = [_row_out(row) for row in rows]
        month_averages = _month_averages(db, selected, date_from, date_to)
    return {
        "rows": payload,
        "total": len(payload),
        "month_averages": month_averages,
        "date_from": date_from.isoformat() if date_from else None,
        "date_to": date_to.isoformat() if date_to else None,
    }


def _month_averages(
    db,
    farms: list[str],
    date_from: dt.date | None,
    date_to: dt.date | None,
) -> list[dict[str, Any]]:
    """Simple mean of every real lab result for each farm and calendar month.

    Estimated and missing samples are left out. This is every collection in the
    month, not only the loads Müller selected for payment.
    """
    query = select(NmlMilkResult).where(
        NmlMilkResult.farm.in_(farms),
        NmlMilkResult.sample_missing.is_(False),
        NmlMilkResult.quality_estimated.is_(False),
    )
    if date_from is not None:
        query = query.where(NmlMilkResult.sample_date >= date_from)
    if date_to is not None:
        query = query.where(NmlMilkResult.sample_date <= date_to)
    grouped: dict[tuple[str, str], list[NmlMilkResult]] = {}
    for row in db.scalars(query).all():
        if row.sample_date is None or not row.farm:
            continue
        key = (row.farm, f"{row.sample_date.year:04d}-{row.sample_date.month:02d}")
        grouped.setdefault(key, []).append(row)
    averages = []
    for (farm, month), samples in sorted(grouped.items()):
        item = {"farm": farm, "month": month, "loads": len(samples)}
        for field in _QUALITY_FIELDS:
            item[field] = _plain_mean(samples, field)
        averages.append(item)
    return averages


def _plain_mean(rows: list[Any], field: str) -> float | None:
    values: list[float] = []
    for row in rows:
        raw = getattr(row, field, None)
        if raw is None:
            continue
        number = float(raw)
        if field == "bactoscan":
            number = cap_bactoscan(number)
        values.append(number)
    if not values:
        return None
    return sum(values) / len(values)


def _row_out(row: NmlPaymentLoad) -> dict[str, Any]:
    return {
        "farm": row.farm,
        "sample_date": row.sample_date.isoformat() if row.sample_date else None,
        "sample_id": row.sample_id,
        "vat_order": row.vat_order or "",
        "butterfat_pct": row.butterfat_pct,
        "protein_pct": row.protein_pct,
        "scc": row.scc,
        "bactoscan": row.bactoscan,
        "urea_pct": row.urea_pct,
        "fpd": row.fpd,
        "antibiotic_pass": row.antibiotic_pass,
    }
