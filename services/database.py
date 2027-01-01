"""PostgreSQL storage for dairy dashboard data."""

import os
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    func,
    inspect,
    text,
)
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker

Base = declarative_base()

_engine = None
_SessionLocal = None


class ImportBatch(Base):
    __tablename__ = "import_batches"

    id = Column(Integer, primary_key=True)
    filename = Column(String(512), nullable=False)
    email_subject = Column(String(512))
    email_received_at = Column(DateTime(timezone=True))
    row_count = Column(Integer, default=0)
    imported_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    records = relationship("DairyRecord", back_populates="batch", cascade="all, delete-orphan")


class DairyRecord(Base):
    __tablename__ = "dairy_records"

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("import_batches.id"), nullable=False, index=True)
    record_date = Column(DateTime(timezone=True), index=True)
    category = Column(String(255), index=True)
    metric_name = Column(String(255), index=True)
    metric_value = Column(Float)
    unit = Column(String(64))
    notes = Column(Text)
    batch = relationship("ImportBatch", back_populates="records")


class GraphToken(Base):
    """Stored Microsoft delegated tokens for the signed-in user (e.g. mark@alhfarm.co.uk)."""

    __tablename__ = "graph_tokens"

    id = Column(Integer, primary_key=True)
    account_key = Column(String(64), unique=True, nullable=False, default="default")
    user_email = Column(String(255))
    access_token = Column(Text, nullable=False)
    refresh_token = Column(Text)
    expires_at = Column(DateTime(timezone=True))
    scopes = Column(Text)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


class User(Base):
    """Dashboard login account with page and sync-action permissions."""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    is_admin = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)
    perm_home = Column(Boolean, nullable=False, default=True)
    perm_display = Column(Boolean, nullable=False, default=False)
    perm_office = Column(Boolean, nullable=False, default=False)
    perm_parlours = Column(Boolean, nullable=False, default=False)
    perm_stock = Column(Boolean, nullable=False, default=False)
    perm_events = Column(Boolean, nullable=False, default=False)
    perm_technicians = Column(Boolean, nullable=False, default=False)
    perm_genetics = Column(Boolean, nullable=False, default=False)
    perm_milk_quality = Column(Boolean, nullable=False, default=False)
    perm_sensehub = Column(Boolean, nullable=False, default=False)
    perm_bcms = Column(Boolean, nullable=False, default=False)
    perm_ad = Column(Boolean, nullable=False, default=False)
    perm_feed = Column(Boolean, nullable=False, default=False)
    perm_sync_outlook = Column(Boolean, nullable=False, default=False)
    perm_sync_onedrive = Column(Boolean, nullable=False, default=False)
    perm_sync_dataflow = Column(Boolean, nullable=False, default=False)
    perm_sync_sensehub = Column(Boolean, nullable=False, default=False)
    perm_sync_sensehub_cull = Column(Boolean, nullable=False, default=False)
    perm_sync_cts = Column(Boolean, nullable=False, default=False)
    perm_match_names = Column(Boolean, nullable=False, default=False)
    # Empty shows every farm's issues. NONE hides issues. Otherwise farm codes.
    visible_farms = Column(String(64), nullable=False, default="")
    # Off keeps Home alert tiles red. On draws those tiles in blue.
    blue_alert_tiles = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class ParlourImportBatch(Base):
    """One imported parlour CSV attachment (e.g. Milk Flow Report)."""

    __tablename__ = "parlour_import_batches"

    id = Column(Integer, primary_key=True)
    farm_code = Column(String(16), nullable=False, index=True, default="ALH")
    report_type = Column(String(64), nullable=False, default="milk_flow")
    filename = Column(String(512), nullable=False)
    email_subject = Column(String(512))
    email_from = Column(String(255))
    email_received_at = Column(DateTime(timezone=True))
    message_id = Column(String(512), index=True)
    row_count = Column(Integer, default=0)
    imported_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    records = relationship("MilkFlowRecord", back_populates="batch", cascade="all, delete-orphan")


class MilkFlowRecord(Base):
    """One cow milking row from a Milk Flow Report CSV."""

    __tablename__ = "milk_flow_records"
    __table_args__ = (
        UniqueConstraint(
            "farm_code",
            "cow_number",
            "milking_date",
            "shift",
            "cow_milking_start_time",
            "milking_point",
            name="uq_milk_flow_cow_milking",
        ),
    )

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("parlour_import_batches.id"), nullable=False, index=True)
    farm_code = Column(String(16), nullable=False, index=True, default="ALH")

    cow_number = Column(String(64), nullable=False, index=True)
    avg_milk_flow_l_per_min = Column(Float)
    milking_date = Column(Date, nullable=False, index=True)
    shift = Column(String(64), index=True)
    dim = Column(Integer)
    shift_yield_l = Column(Float)
    peak_milk_flow_l_per_min = Column(Float)
    peak_milk_flow_time = Column(String(32))  # mm:ss
    flow_rate_15s_ml_per_min = Column(Float)
    flow_rate_30s_ml_per_min = Column(Float)
    flow_rate_60s_ml_per_min = Column(Float)
    flow_rate_120s_ml_per_min = Column(Float)
    percentage_yield_at_2_min = Column(Float)
    milk_yield_at_2_min_l = Column(Float)
    group_number = Column(String(64), index=True)
    flow_rate_at_removal_ml_per_min = Column(Float)
    unit_on_time = Column(String(32))  # renamed from Individual Milking Time By Shift
    cow_milking_start_time = Column(String(32))  # HH:MM:SS
    final_detaching = Column(String(128))
    milking_point = Column(String(64), index=True)

    batch = relationship("ParlourImportBatch", back_populates="records")


class RotaryEntryIdRecord(Base):
    """One cow identification row from a Rotary Entry ID Report CSV."""

    __tablename__ = "rotary_entry_id_records"
    __table_args__ = (
        UniqueConstraint(
            "farm_code",
            "cow_number",
            "milking_date",
            "identification_time",
            name="uq_rotary_entry_cow_id_time",
        ),
    )

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("parlour_import_batches.id"), nullable=False, index=True)
    farm_code = Column(String(16), nullable=False, index=True, default="ALH")

    cow_number = Column(String(64), nullable=False, index=True)
    milking_date = Column(Date, nullable=False, index=True)
    shift = Column(String(64), index=True)  # optional; some CSVs omit Shift
    identification_time = Column(String(32), nullable=False)  # HH:MM:SS when ID'd on parlour

    batch = relationship("ParlourImportBatch")


class MilkingEfficiencyDayCache(Base):
    """Precomputed day-level parlour metrics, refreshed after import/cron."""

    __tablename__ = "milking_efficiency_day_cache"
    __table_args__ = (
        UniqueConstraint(
            "farm_code",
            "milking_date",
            "shift_id",
            name="uq_eff_cache_farm_date_shift",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm_code = Column(String(16), nullable=False, index=True)
    milking_date = Column(Date, nullable=False, index=True)
    shift_id = Column(String(32), nullable=False, index=True)
    metrics_json = Column(Text, nullable=False)
    computed_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class AppSetting(Base):
    """Simple key-value settings, used for herd import fingerprints."""

    __tablename__ = "app_settings"

    id = Column(Integer, primary_key=True)
    key = Column(String(128), unique=True, nullable=False, index=True)
    value = Column(Text)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class AdDailyEntry(Base):
    """One day's AD plant readings and feeds, typed in from the yard."""

    __tablename__ = "ad_daily_entries"

    id = Column(Integer, primary_key=True)
    entry_date = Column(Date, nullable=False, unique=True, index=True)
    readings_json = Column(Text, nullable=False, default="{}")
    feeds_json = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_by = Column(String(255), nullable=False, default="")


class AdPhotoSchedule(Base):
    """Weekdays on which a meter must be photographed during the daily reading."""

    __tablename__ = "ad_photo_schedules"

    id = Column(Integer, primary_key=True)
    meter_key = Column(String(64), nullable=False, unique=True, index=True)
    weekdays = Column(String(32), nullable=False, default="")
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class AdReadingParameter(Base):
    """Low and high limits for one captured AD reading.

    Empty low or high means that side is not checked. create_all adds this
    table on existing databases, the same way the other AD tables are created.
    """

    __tablename__ = "ad_reading_parameters"

    id = Column(Integer, primary_key=True)
    field_key = Column(String(64), nullable=False, unique=True, index=True)
    low_value = Column(Float, nullable=True)
    high_value = Column(Float, nullable=True)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_by = Column(String(255), nullable=False, default="")


class AdFeedPrice(Base):
    """A feed price from the day it starts.

    A later row for the same feed leaves earlier days on the earlier price.
    The price in force on a day is the latest start date on or before that
    day. create_all adds this table on existing databases.
    """

    __tablename__ = "ad_feed_prices"
    __table_args__ = (
        UniqueConstraint("feed_key", "effective_date", name="uq_ad_feed_price_start"),
    )

    id = Column(Integer, primary_key=True)
    feed_key = Column(String(64), nullable=False, index=True)
    effective_date = Column(Date, nullable=False, index=True)
    price_pence = Column(Integer, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_by = Column(String(255), nullable=False, default="")


class AdMeterPhoto(Base):
    """A photo taken of one meter on one reading day."""

    __tablename__ = "ad_meter_photos"

    id = Column(Integer, primary_key=True)
    entry_date = Column(Date, nullable=False, index=True)
    meter_key = Column(String(64), nullable=False, index=True)
    content_type = Column(String(64), nullable=False)
    filename = Column(String(255), nullable=False, default="")
    image = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    created_by = Column(String(255), nullable=False, default="")


class CowEvent(Base):
    """Cow events from DairyComp DCEXPORT *EVENTS.CSV files."""

    __tablename__ = "cow_events"

    id = Column(Integer, primary_key=True)
    cow_id = Column(String(64), index=True)
    etag = Column(String(64), index=True)
    bdat = Column(Date)
    fdat = Column(Date)
    lact = Column(Integer)
    gndr = Column(String(8))
    edat = Column(Date)
    event = Column(String(64), index=True)
    dim = Column(Float)
    event_date = Column(Date, index=True)
    remark = Column(String(255))
    r = Column(String(64))
    t = Column(String(64))
    b = Column(String(64))
    protocols = Column(String(255))
    technician = Column(String(128))
    dest = Column(String(128))
    # PEN is the pen on the events file. Older files omit it.
    pen = Column(String(32))
    # COLYD and DCOL sit on the FRESH event. Older files omit them.
    colyd = Column(Float)
    dcol = Column(Float)
    farm = Column(String(8), nullable=False, index=True)
    month_label = Column(String(16))
    fiscal_year = Column(Integer, index=True)
    sort_key = Column(Integer)
    parity = Column(String(32))
    cbrd = Column(Integer)
    import_timestamp = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)


class SalesPaymentRecord(Base):
    """Confirmed payment for a sold animal; survives herd event reimports."""

    __tablename__ = "sales_payment_records"
    __table_args__ = (
        UniqueConstraint(
            "farm",
            "cow_id",
            "etag",
            "event_date",
            name="uq_sales_payment_natural_key",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    cow_id = Column(String(64), nullable=False, default="", index=True)
    etag = Column(String(64), nullable=False, default="", index=True)
    event_date = Column(Date, nullable=False, index=True)
    paid_at = Column(DateTime)
    archived_at = Column(DateTime)
    unarchived_at = Column(DateTime)
    amount_paid_at = Column(DateTime)
    bonus_paid_at = Column(DateTime)
    confirmed_by_user_id = Column(Integer, ForeignKey("users.id"))
    archive_snapshot = Column(Text)


class SalesPaymentDestination(Base):
    """Destination typed on a sale payment, kept for the edit dropdown."""

    __tablename__ = "sales_payment_destinations"

    id = Column(Integer, primary_key=True)
    name = Column(String(128), unique=True, nullable=False, index=True)


class FallenStockCheck(Base):
    """Passport checked off for an on-farm death. Survives herd event reimports."""

    __tablename__ = "fallen_stock_checks"
    __table_args__ = (
        UniqueConstraint(
            "farm",
            "cow_id",
            "etag",
            "event_date",
            name="uq_fallen_stock_check",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    cow_id = Column(String(64), nullable=False, default="", index=True)
    etag = Column(String(64), nullable=False, default="", index=True)
    event_date = Column(Date, nullable=False, index=True)
    checked_on = Column(Date, nullable=False)
    checked_by_user_id = Column(Integer, ForeignKey("users.id"))


class FallenStockStillborn(Base):
    """A calf collected with no DairyComp death, added for the invoice check."""

    __tablename__ = "fallen_stock_stillborns"

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    born_on = Column(Date, nullable=False, index=True)
    note = Column(String(255), nullable=False, default="")


class FallenStockInvoiceQty(Base):
    """Invoice quantity typed for one farm, month, and age band."""

    __tablename__ = "fallen_stock_invoice_qtys"
    __table_args__ = (
        UniqueConstraint("month", "farm", "band", name="uq_fallen_stock_invoice_qty"),
    )

    id = Column(Integer, primary_key=True)
    month = Column(Date, nullable=False, index=True)
    farm = Column(String(8), nullable=False, index=True)
    band = Column(String(16), nullable=False)
    quantity = Column(Integer)


class FallenStockInvoiceArchive(Base):
    """A month whose invoice check has been agreed and frozen."""

    __tablename__ = "fallen_stock_invoice_archives"

    id = Column(Integer, primary_key=True)
    month = Column(Date, nullable=False, unique=True, index=True)
    archived_on = Column(Date, nullable=False)
    archived_by_user_id = Column(Integer, ForeignKey("users.id"))
    snapshot = Column(Text, nullable=False)


class CattleSaleLine(Base):
    """Per-animal line from a cattle remittance PDF (Pickstock FPF, etc.)."""

    __tablename__ = "cattle_sale_lines"
    __table_args__ = (
        UniqueConstraint(
            "etag",
            "is_bonus",
            name="uq_cattle_sale_etag_bonus",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    etag = Column(String(64), nullable=False, index=True)
    sale_date = Column(Date, nullable=False, index=True)
    cold_weight_kg = Column(Float, nullable=False)
    reject_kg = Column(Float)
    kill_date = Column(Date)
    amount_gbp = Column(Float, nullable=False)
    is_bonus = Column(Boolean, nullable=False, default=False)
    buyer = Column(String(64), index=True)
    source_message_id = Column(String(256))
    source_file = Column(String(256))
    source_received = Column(DateTime)
    imported_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class HerdBirth(Base):
    """Birth records from DairyComp DCEXPORT *BORN.CSV files."""

    __tablename__ = "herd_births"

    id = Column(Integer, primary_key=True)
    cow_id = Column(String(64), index=True)
    etag = Column(String(64), index=True)
    bdat = Column(Date, index=True)
    cbrd = Column(Integer)
    gndr = Column(String(8))
    category = Column(String(16), index=True)
    event = Column(String(64))
    # Dam and sire from the birth file. DID, then DREG when DID is blank.
    # SID is stored and not used for matching yet.
    dam_id = Column(String(64), index=True)
    dam_etag = Column(String(64), index=True)
    sire_id = Column(String(64))
    # BRTHW from the birth file, kilograms. Older files leave this empty.
    birth_weight_kg = Column(Float)
    # COLBX from ALHBORN. Other birth files omit it. A blank cell stays empty.
    colbx = Column(Float)
    # EASE is calving ease on the BORN file. Older files omit it.
    ease = Column(Float)
    farm = Column(String(8), nullable=False, index=True)
    fiscal_year = Column(Integer, index=True)
    import_timestamp = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)


class HerdSharedBirthEarTag(Base):
    """Birth animals that share a farm and ear tag with a different animal id.

    Birth import keeps the first row for that farm and ear tag. These rows keep
    the later animal ids so Issues can still name every animal.
    """

    __tablename__ = "herd_shared_birth_ear_tags"
    __table_args__ = (
        UniqueConstraint("farm", "cow_id", "etag", name="uq_herd_shared_birth_ear_tag"),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    cow_id = Column(String(64), nullable=False, index=True)
    etag = Column(String(64), nullable=False, index=True)


class HerdInventory(Base):
    """Current herd snapshot from DairyComp DCEXPORT *INV.CSV files."""

    __tablename__ = "herd_inventory"

    id = Column(Integer, primary_key=True)
    cow_id = Column(String(64), index=True)
    etag = Column(String(64), index=True)
    bdat = Column(Date)
    edat = Column(Date)
    cbrd = Column(Float)
    sbrd = Column(String(16))
    fdat = Column(Date)
    dim = Column(Float)
    lact = Column(Float)
    hdat = Column(Date)
    dslh = Column(Float)
    rc = Column(Float)
    rpro = Column(String(32))
    pen = Column(String(32))
    tbrd = Column(Integer)
    remark = Column(String(255))
    ewgt = Column(Float)
    httag = Column(String(32))
    rum = Column(Float)
    dcc = Column(Float)
    due = Column(Date)
    lsir = Column(String(64))
    sirc = Column(String(64))
    lsbrd = Column(String(32), index=True)
    farm = Column(String(8), nullable=False, index=True)
    category = Column(String(32), index=True)
    gender = Column(String(8), index=True)
    aged = Column(Integer)
    months_old = Column(Integer, index=True)
    expected_due = Column(Date, index=True)
    fiscal_year_due = Column(Integer)
    sort_key = Column(Integer, index=True)
    expected_month = Column(String(16))
    value = Column(Float)
    bname = Column(String(32))
    import_timestamp = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)


class HerdPregRate(Base):
    """One 21-day pregnancy-rate window from a DairyComp *PREGRATE file."""

    __tablename__ = "herd_preg_rates"
    __table_args__ = (
        UniqueConstraint("farm", "window_date", name="uq_herd_preg_rate_farm_date"),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    window_date = Column(Date, nullable=False, index=True)
    breed_eligible = Column(Integer)
    bred = Column(Integer)
    heat_detection_pct = Column(Integer)
    preg_eligible = Column(Integer)
    pregnant = Column(Integer)
    pregnancy_pct = Column(Integer)
    aborts = Column(Integer)
    import_timestamp = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)


class HerdPregRateTotal(Base):
    """The Total row copied from a farm's DairyComp *PREGRATE file.

    DairyComp writes this row. It is not a 21-day window, and it is not
    recalculated from the cycle rows.
    """

    __tablename__ = "herd_preg_rate_totals"

    farm = Column(String(8), primary_key=True)
    breed_eligible = Column(Integer)
    bred = Column(Integer)
    heat_detection_pct = Column(Integer)
    preg_eligible = Column(Integer)
    pregnant = Column(Integer)
    pregnancy_pct = Column(Integer)
    aborts = Column(Integer)
    import_timestamp = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)


STOCK_GROUP_COWS = "cows"
STOCK_GROUP_YOUNGSTOCK = "youngstock"
STOCK_GROUP_YOUNGSTOCK_0_12 = "ys_0_12"
STOCK_GROUP_YOUNGSTOCK_12_PLUS = "ys_12_plus"
STOCK_GROUP_BEEF = "beef"
STOCK_GROUP_DAIRY_BULL = "dairy_bull"
STOCK_GROUP_OPTIONS: tuple[str, ...] = (
    STOCK_GROUP_COWS,
    STOCK_GROUP_YOUNGSTOCK,
    STOCK_GROUP_YOUNGSTOCK_0_12,
    STOCK_GROUP_YOUNGSTOCK_12_PLUS,
    STOCK_GROUP_BEEF,
    STOCK_GROUP_DAIRY_BULL,
)
STOCK_GROUP_CATEGORY: dict[str, str] = {
    STOCK_GROUP_COWS: "Dairy",
    STOCK_GROUP_YOUNGSTOCK: "Youngstock",
    STOCK_GROUP_YOUNGSTOCK_0_12: "Youngstock",
    STOCK_GROUP_YOUNGSTOCK_12_PLUS: "Youngstock",
    STOCK_GROUP_BEEF: "Beef",
    # Cattle-sale remittances still treat these calves as beef.
    STOCK_GROUP_DAIRY_BULL: "Beef",
}


class StockOpeningBaseline(Base):
    """Opening stock count for a farm/group from a specific month onward."""

    __tablename__ = "stock_opening_baselines"
    __table_args__ = (
        UniqueConstraint("farm", "stock_group", name="uq_stock_opening_baseline_farm_group"),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    stock_group = Column(String(16), nullable=False, index=True)
    month_start = Column(Date, nullable=False, index=True)
    opening_count = Column(Integer, nullable=False)


class StockAccrualSnapshot(Base):
    """Pre-computed monthly stock accrual rows per farm (rebuilt on herd import)."""

    __tablename__ = "stock_accrual_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "anchor_import_timestamp",
            "farm",
            "stock_group",
            "month_start",
            name="uq_stock_accrual_snapshot",
        ),
    )

    id = Column(Integer, primary_key=True)
    anchor_import_timestamp = Column(DateTime(timezone=True), nullable=False, index=True)
    farm = Column(String(8), nullable=False, index=True)
    stock_group = Column(String(16), nullable=False, index=True)
    month_start = Column(Date, nullable=False, index=True)
    opening_count = Column(Integer, nullable=False, default=0)
    sales = Column(JSON, nullable=False)
    dairy_destinations = Column(JSON, nullable=False, default=dict)
    sales_total = Column(Integer, nullable=False, default=0)
    deaths = Column(Integer, nullable=False, default=0)
    births = Column(Integer, nullable=False, default=0)
    calvings = Column(Integer, nullable=False, default=0)
    purchases = Column(Integer, nullable=False, default=0)
    turned_12 = Column(Integer, nullable=False, default=0)
    closing_count = Column(Integer, nullable=False, default=0)
    warning = Column(Boolean, nullable=False, default=False)


class StockDcompCount(Base):
    """Animals in the DairyComp inventory file on the 1st of a month.

    Later inventory loads replace the live herd file. These rows stay, so the
    DComp column on Stock Accruals still shows that morning's count on the
    month that just closed. month_start is the inventory file's own month.
    """

    __tablename__ = "stock_dcomp_counts"
    __table_args__ = (
        UniqueConstraint(
            "farm",
            "stock_group",
            "month_start",
            name="uq_stock_dcomp_farm_group_month",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    stock_group = Column(String(16), nullable=False, index=True)
    month_start = Column(Date, nullable=False, index=True)
    animal_count = Column(Integer, nullable=False)
    captured_at = Column(DateTime(timezone=True), nullable=False)


class StockDcompCopy(Base):
    """A saved month-end DComp animal list. Later herd imports leave it alone.

    month_start is the inventory file's own month, the same key as the DComp count.
    """

    __tablename__ = "stock_dcomp_copies"
    __table_args__ = (
        UniqueConstraint(
            "farm",
            "stock_group",
            "month_start",
            name="uq_stock_dcomp_copy_farm_group_month",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    stock_group = Column(String(16), nullable=False, index=True)
    month_start = Column(Date, nullable=False, index=True)
    animal_count = Column(Integer, nullable=False)
    saved_at = Column(DateTime(timezone=True), nullable=False)


class StockDcompAnimal(Base):
    """One animal from the herd file behind a saved DComp count."""

    __tablename__ = "stock_dcomp_animals"

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    stock_group = Column(String(16), nullable=False, index=True)
    month_start = Column(Date, nullable=False, index=True)
    etag = Column(String(64), index=True)
    cow_id = Column(String(64))
    bdat = Column(Date)
    lact = Column(Float)
    sex = Column(String(8))
    pen = Column(String(32))
    bname = Column(String(32))


class StockAccrualFreeze(Base):
    """A closed month's Stock Accruals row, fixed when the next 1st's DComp is counted.

    month_start is the closed month (Nov-26 for the 1 Dec count). A pending row
    is filled by the accrual rebuild in the same import. events holds the
    animals behind each column, so later changes can be listed as late.
    adjustment is Closing minus Opening and movements; it is non-zero only on
    a backfilled month whose Closing was taken from DComp.
    """

    __tablename__ = "stock_accrual_freezes"
    __table_args__ = (
        UniqueConstraint(
            "farm",
            "stock_group",
            "month_start",
            name="uq_stock_accrual_freeze_farm_group_month",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    stock_group = Column(String(16), nullable=False, index=True)
    month_start = Column(Date, nullable=False, index=True)
    status = Column(String(16), nullable=False, default="pending")
    opening_count = Column(Integer)
    sales = Column(JSON)
    dairy_destinations = Column(JSON)
    purchase_sources = Column(JSON)
    sales_total = Column(Integer)
    deaths = Column(Integer)
    births = Column(Integer)
    calvings = Column(Integer)
    purchases = Column(Integer)
    turned_12 = Column(Integer)
    closing_count = Column(Integer)
    adjustment = Column(Integer, nullable=False, default=0)
    events = Column(JSON)
    requested_at = Column(DateTime(timezone=True), nullable=False)
    frozen_at = Column(DateTime(timezone=True))


class StockAccrualFreezeCopy(Base):
    """A frozen month's figures as they were before a refreeze replaced them.

    figures holds every StockAccrualFreeze column by name.
    scripts/undo_december_refreeze.py puts them back.
    """

    __tablename__ = "stock_accrual_freeze_copies"
    __table_args__ = (
        UniqueConstraint(
            "farm",
            "stock_group",
            "month_start",
            name="uq_stock_accrual_freeze_copy_farm_group_month",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    stock_group = Column(String(16), nullable=False)
    month_start = Column(Date, nullable=False)
    figures = Column(JSON, nullable=False)
    copied_at = Column(DateTime(timezone=True), nullable=False)


class StockAccrualPage(Base):
    """Saved Stock Accruals rows for one farm and stock group.

    Opening the page reads these rows. The herd import and the Update button
    write them, including purchase sources and the late animal lists.
    """

    __tablename__ = "stock_accrual_pages"
    __table_args__ = (
        UniqueConstraint("farm", "stock_group", name="uq_stock_accrual_page_farm_group"),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    stock_group = Column(String(16), nullable=False, index=True)
    rows = Column(JSON, nullable=False)
    logic_version = Column(String(64), nullable=False)
    saved_at = Column(DateTime(timezone=True), nullable=False)


class StockPurchaseAnimal(Base):
    """Purchased animals derived from cow events (EDAT != BDAT), rebuilt on herd import."""

    __tablename__ = "stock_purchase_animals"
    __table_args__ = (
        UniqueConstraint("farm", "etag", name="uq_stock_purchase_animal_farm_etag"),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    etag = Column(String(64), nullable=False, index=True)
    edat = Column(Date, nullable=False, index=True)
    bdat = Column(Date, nullable=False)
    lact = Column(Integer)
    cbrd = Column(Integer)
    gndr = Column(String(8))
    stock_group = Column(String(16), nullable=False, index=True)
    # Stock Accruals month. EDAT stays the DairyComp entry date for CTS and BCMS.
    accrual_date = Column(Date)
    # Dashboard farm she was sold from. Empty means a purchase from outside.
    source_farm = Column(String(8))
    import_timestamp = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )


class StockAccrualEventAdjustment(Base):
    """Cow events Stock Accruals dates differently or leaves out, rebuilt with purchases."""

    __tablename__ = "stock_accrual_event_adjustments"

    id = Column(Integer, primary_key=True)
    cow_event_id = Column(Integer, nullable=False, index=True)
    kind = Column(String(16), nullable=False, index=True)
    farm = Column(String(8), nullable=False)
    other_farm = Column(String(8))
    etag = Column(String(64))
    event_date = Column(Date)
    accrual_date = Column(Date)
    import_timestamp = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )


class StockBnameFarm(Base):
    """Farm an ALH or BNK animal was on at the last herd import.

    create_all adds this table on existing databases. The next import compares
    this saved farm with the new inventory BNAME.
    """

    __tablename__ = "stock_bname_farms"

    etag = Column(String(64), primary_key=True)
    farm = Column(String(8), nullable=False)
    stock_group = Column(String(16), nullable=False)
    seen_on = Column(Date, nullable=False)


class StockBnameTransfer(Base):
    """One BNAME change between ALH and BNK, counted once.

    create_all adds this table on existing databases. A later upload of the
    same file does not add the same change again.
    """

    __tablename__ = "stock_bname_transfers"
    __table_args__ = (
        UniqueConstraint(
            "etag",
            "from_farm",
            "to_farm",
            "transfer_date",
            name="uq_stock_bname_transfer",
        ),
    )

    id = Column(Integer, primary_key=True)
    etag = Column(String(64), nullable=False, index=True)
    cow_id = Column(String(64))
    from_farm = Column(String(8), nullable=False)
    to_farm = Column(String(8), nullable=False)
    transfer_date = Column(Date, nullable=False, index=True)
    stock_group = Column(String(16), nullable=False)
    dated_by = Column(String(16), nullable=False)


class CtsSyncRun(Base):
    """One CTS GetHolding sync attempt for a farm."""

    __tablename__ = "cts_sync_runs"

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), index=True)
    status = Column(String(32), default="running", index=True)
    animal_count = Column(Integer, default=0)
    error_message = Column(Text, nullable=True)
    source = Column(String(32), default="manual")
    started_at = Column(DateTime, server_default=func.now(), index=True)
    finished_at = Column(DateTime, nullable=True)


class CtsOnHolding(Base):
    """Latest CTS cattle-on-holding snapshot row for a farm."""

    __tablename__ = "cts_on_holding"
    __table_args__ = (
        UniqueConstraint("farm", "etag", name="uq_cts_on_holding_farm_etag"),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), index=True)
    etag = Column(String(64), index=True)
    breed = Column(String(16), default="")
    sex = Column(String(8), default="")
    dob = Column(Date, nullable=True)
    on_date = Column(Date, nullable=True)
    synced_at = Column(DateTime, server_default=func.now(), index=True)
    sync_run_id = Column(
        Integer,
        ForeignKey("cts_sync_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )


class CtsReportedMovement(Base):
    """Movements/births already submitted (or acknowledged) to BCMS."""

    __tablename__ = "cts_reported_movements"
    __table_args__ = (
        UniqueConstraint(
            "farm",
            "movement_type",
            "etag",
            "event_date",
            name="uq_cts_reported_movement",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), index=True)
    movement_type = Column(String(16), index=True)
    etag = Column(String(64), index=True)
    event_date = Column(Date, index=True)
    status = Column(String(32), default="sent", index=True)
    receipt = Column(String(64), nullable=True)
    error_message = Column(Text, nullable=True)
    reported_at = Column(DateTime, server_default=func.now(), index=True)


class AnimalDashboardPlace(Base):
    """Physical farm the dashboard keeps for one animal.

    This is separate from the DairyComp file her events were recorded on and
    from the BCMS holding. Only a TRANSF changes it. The TRANSF event, and
    every earlier event, stay on the DairyComp file they were imported from.
    """

    __tablename__ = "animal_dashboard_places"
    __table_args__ = (
        UniqueConstraint("etag", name="uq_animal_dashboard_place_etag"),
    )

    id = Column(Integer, primary_key=True)
    etag = Column(String(64), nullable=False, index=True)
    place = Column(String(8), nullable=False, index=True)
    # DairyComp file she was cut from. Her events on that file are not moved.
    left_farm = Column(String(8))
    set_on = Column(Date, nullable=False)
    # DairyComp file the TRANSF event itself belongs to.
    recorded_on = Column(String(8), nullable=False, default="")
    updated_at = Column(DateTime, server_default=func.now(), nullable=False)


class SenseHubReportSnapshot(Base):
    """Latest SenseHub report snapshot imported from st.scrdairy.com."""

    __tablename__ = "sensehub_report_snapshots"

    id = Column(Integer, primary_key=True)
    report_key = Column(Integer, unique=True, index=True)
    report_name = Column(String(128), index=True)
    category = Column(String(64), index=True)
    title = Column(String(128))
    row_count = Column(Integer, default=0)
    payload = Column(JSON)
    fetched_at = Column(DateTime, index=True)


class SenseHubYoungstockHealth(Base):
    """Health-index snapshot for one animal at one SenseHub sample slot."""

    __tablename__ = "sensehub_youngstock_health"
    __table_args__ = (
        UniqueConstraint("animal_id", "sampled_at", name="uq_sensehub_ys_animal_sampled"),
    )

    id = Column(Integer, primary_key=True)
    animal_id = Column(String(16), index=True)
    raw_animal_id = Column(String(64))
    sampled_at = Column(DateTime, index=True)
    slot = Column(String(16), index=True)
    health_index = Column(Float, index=True)
    age_days = Column(Integer)
    rumination = Column(Float)
    eating = Column(Float)
    group_name = Column(String(64))
    created_at = Column(DateTime)


class SenseHubCalfAssignment(Base):
    """Saved SCR / SenseHub tag for a DairyComp calf, ready for a later send."""

    __tablename__ = "sensehub_calf_assignments"
    __table_args__ = (
        UniqueConstraint("row_key", name="uq_sensehub_calf_assignment_key"),
    )

    id = Column(Integer, primary_key=True)
    row_key = Column(String(128), index=True)
    farm = Column(String(8))
    cow_id = Column(String(64), index=True)
    etag = Column(String(64))
    scr_tag = Column(String(64))
    sent_to_sensehub = Column(Boolean, default=False)
    updated_at = Column(DateTime)


class SenseHubCalfDailyCount(Base):
    """One day's count of animals with a SenseHub health index of 86 or below.

    The latest Young Stock Health sample that day is the list. A report
    snapshot fills a day only when that day has no sample. The Home tile
    save writes the last 30 days from that health index, replacing any
    older age-based counts. Opening Home reads the rows. Rows older than
    30 days are deleted when that save runs. A day that was never pulled
    is not filled in.
    """

    __tablename__ = "sensehub_calf_daily_counts"
    __table_args__ = (
        UniqueConstraint("day", name="uq_sensehub_calf_daily_count_day"),
    )

    id = Column(Integer, primary_key=True)
    day = Column(Date, nullable=False, index=True)
    calf_count = Column(Integer, nullable=False)
    recorded_at = Column(DateTime)


class GenomicResult(Base):
    """Female genomic evaluation, keyed by the last 12 eartag digits."""

    __tablename__ = "genomic_results"

    id = Column(Integer, primary_key=True)
    hbn = Column(String(32), unique=True, nullable=False, index=True)
    eartag = Column(String(64))
    visual_id = Column(String(64))
    animal_name = Column(String(128))
    data_type = Column(String(16))
    dob = Column(Date)
    sire_name = Column(String(128))
    sire_reg = Column(String(64))
    traits = Column(Text)
    milk_kg = Column(Float)
    fat_kg = Column(Float)
    protein_kg = Column(Float)
    fat_pct = Column(Float)
    protein_pct = Column(Float)
    pli = Column(Float)
    cci = Column(Float)
    fertility_index = Column(Float)
    scc = Column(Float)
    life_span = Column(Float)
    mastitis = Column(Float)
    milking_speed = Column(Float)
    type_merit = Column(Float)
    mammary = Column(Float)
    legs_and_feet = Column(Float)
    stature = Column(Float)
    chest_width = Column(Float)
    body_depth = Column(Float)
    mature_weight = Column(Float)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class AhdbBull(Base):
    """AHDB Holstein bull proofs (genomic, marketed proven, and top international)."""

    __tablename__ = "ahdb_bulls"
    __table_args__ = (UniqueConstraint("hbn", name="uq_ahdb_bull_hbn"),)

    id = Column(Integer, primary_key=True)
    list_type = Column(String(16), index=True, nullable=False)
    hbn = Column(String(32), index=True, nullable=False)
    rank = Column(Integer)
    bull_name = Column(String(128))
    bull_name_full = Column(String(512))
    breed_code = Column(String(16))
    pli = Column(Float)
    pli_reliability = Column(Float)
    milk_kg = Column(Float)
    fat_kg = Column(Float)
    protein_kg = Column(Float)
    fat_pct = Column(Float)
    protein_pct = Column(Float)
    healthycow = Column(Float)
    envirocow = Column(Float)
    fertility_index = Column(Float)
    calf_survival = Column(Float)
    lifespan_days = Column(Float)
    scc = Column(Float)
    mastitis = Column(Float)
    lameness = Column(Float)
    digital_dermatitis = Column(Float)
    gestation_length = Column(Float)
    dairy_carcass_index = Column(Float)
    maintenance = Column(Float)
    feed_advantage = Column(Float)
    direct_ce = Column(Float)
    maternal_ce = Column(Float)
    tb_advantage = Column(Float)
    legs = Column(Float)
    udder = Column(Float)
    type_merit = Column(Float)
    supplier_gb = Column(String(64))
    supplier_ni = Column(String(64))
    genomic_indicator = Column(String(16))
    sexed_gb = Column(String(16))
    uk_proven = Column(String(16))
    sire_name = Column(String(128))
    grandsire_name = Column(String(128))
    supplier_url = Column(String(256))
    fetched_at = Column(DateTime, index=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "list_type": "proven" if self.list_type != "genomic" else "genomic",
            "proof": "G" if self.list_type == "genomic" else "P",
            "list_label": "G" if self.list_type == "genomic" else "P",
            "hbn": self.hbn,
            "rank": self.rank,
            "bull_name": _clean_bull_name(self.bull_name),
            "bull_name_full": self.bull_name_full,
            "breed_code": self.breed_code,
            "pli": self.pli,
            "pli_reliability": self.pli_reliability,
            "milk_kg": self.milk_kg,
            "fat_kg": self.fat_kg,
            "protein_kg": self.protein_kg,
            "fat_pct": self.fat_pct,
            "protein_pct": self.protein_pct,
            "healthycow": self.healthycow,
            "envirocow": self.envirocow,
            "fertility_index": self.fertility_index,
            "calf_survival": self.calf_survival,
            "lifespan_days": self.lifespan_days,
            "scc": self.scc,
            "mastitis": self.mastitis,
            "lameness": self.lameness,
            "digital_dermatitis": self.digital_dermatitis,
            "gestation_length": self.gestation_length,
            "dairy_carcass_index": self.dairy_carcass_index,
            "maintenance": self.maintenance,
            "feed_advantage": self.feed_advantage,
            "direct_ce": self.direct_ce,
            "maternal_ce": self.maternal_ce,
            "tb_advantage": self.tb_advantage,
            "legs": self.legs,
            "udder": self.udder,
            "type_merit": self.type_merit,
            "supplier_gb": self.supplier_gb,
            "supplier_ni": self.supplier_ni,
            "genomic_indicator": self.genomic_indicator,
            "sexed_gb": self.sexed_gb,
            "uk_proven": self.uk_proven,
            "sire_name": self.sire_name,
            "grandsire_name": self.grandsire_name,
            "supplier_url": self.supplier_url,
            "fetched_at": self.fetched_at.isoformat() if self.fetched_at else None,
        }


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text_value = str(value).strip()
    return text_value if text_value else None


_BULL_NAME_CODES = re.compile(r"\s+A[12]A[12]\b.*$", re.IGNORECASE)


def _clean_bull_name(name: str | None) -> str | None:
    """Drop AHDB haplotype / kappa-casein codes from the display name."""
    cleaned = _str_or_none(name)
    if cleaned is None:
        return None
    stripped = _BULL_NAME_CODES.sub("", cleaned).strip()
    return stripped or cleaned


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


class NmlMilkResult(Base):
    """Per-collection milk quality from NML report PDFs (emailed daily)."""

    __tablename__ = "nml_milk_results"
    __table_args__ = (
        UniqueConstraint(
            "producer_ref",
            "sample_date",
            "sample_id",
            name="uq_nml_producer_sample",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), index=True)
    producer_ref = Column(String(32), nullable=False, index=True)
    milk_buyer = Column(String(64))
    report_month = Column(String(16))
    report_date = Column(Date)
    sample_date = Column(Date, nullable=False, index=True)
    # Müller Payment Date for the weighbridge on this load. Collections shows
    # this day. sample_date stays the load day the match uses.
    payment_date = Column(Date)
    sample_id = Column(String(32), nullable=False)
    # Sample shown when this load repeats a number already stored on another row.
    shown_sample_id = Column(String(32))
    # Snapshots of the rows joined by Match, so Unmatch can split them again.
    match_parts = Column(Text)
    load_number = Column(Integer)
    litres_load = Column(Float)
    litres_weighbridge = Column(Float)
    # True when litres_weighbridge came from a Müller row that had a sample number.
    weighbridge_confirmed = Column(Boolean, nullable=False, default=False)
    temp_c = Column(Float)
    butterfat_pct = Column(Float)
    protein_pct = Column(Float)
    scc = Column(Integer)
    bactoscan = Column(Integer)
    fpd = Column(Integer)
    antibiotic_pass = Column(Boolean)
    urea_pct = Column(Float)
    sample_missing = Column(Boolean, nullable=False, default=False)
    nml_matched = Column(Boolean, nullable=False, default=False)
    quality_estimated = Column(Boolean, nullable=False, default=False)
    source = Column(String(32))
    source_message_id = Column(String(256))
    source_file = Column(String(256))
    imported_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class NmlPaymentLoad(Base):
    """A load Müller selected for payment, from the Results Notification PDF."""

    __tablename__ = "nml_payment_loads"
    __table_args__ = (
        UniqueConstraint(
            "producer_ref",
            "sample_date",
            "sample_id",
            name="uq_nml_payment_producer_sample",
        ),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), index=True)
    producer_ref = Column(String(32), nullable=False, index=True)
    sample_date = Column(Date, nullable=False, index=True)
    sample_id = Column(String(32), nullable=False)
    vat_order = Column(String(8))
    butterfat_pct = Column(Float)
    protein_pct = Column(Float)
    scc = Column(Integer)
    bactoscan = Column(Integer)
    urea_pct = Column(Float)
    fpd = Column(Integer)
    antibiotic_pass = Column(Boolean)
    report_month = Column(String(32))
    report_date = Column(Date)
    source_message_id = Column(String(256))
    source_file = Column(String(256))
    imported_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class MilkMeterReading(Base):
    """ALH parlour meter readings for one collection day. One row per milking."""

    __tablename__ = "milk_meter_readings"
    __table_args__ = (
        UniqueConstraint("farm", "sample_date", name="uq_milk_meter_farm_date"),
    )

    id = Column(Integer, primary_key=True)
    farm = Column(String(8), nullable=False, index=True)
    sample_date = Column(Date, nullable=False, index=True)
    morning_reading = Column(Float)
    afternoon_reading = Column(Float)
    evening_reading = Column(Float)
    updated_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class EmbryoBatch(Base):
    """A planned flush, or frozen embryos already in the tank or purchased."""

    __tablename__ = "embryo_batches"

    id = Column(Integer, primary_key=True)
    kind = Column(String(16), nullable=False, index=True)  # flush, existing, purchased
    dam = Column(String(128), nullable=False, index=True)
    sire_1 = Column(String(128), nullable=False)
    sire_2 = Column(String(128))
    sire_1_hbn = Column(String(32))
    sire_2_hbn = Column(String(32))
    event_date = Column(Date, index=True)
    grade_1 = Column(Integer)
    grade_2 = Column(Integer)
    unfertilised = Column(Integer)
    frozen_grade_1 = Column(Integer, nullable=False, default=0)
    frozen_grade_2 = Column(Integer, nullable=False, default=0)
    freeze_confirmed = Column(Boolean, nullable=False, default=False)
    note = Column(String(255))
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    implants = relationship(
        "EmbryoImplant",
        back_populates="batch",
        cascade="all, delete-orphan",
        order_by="EmbryoImplant.id",
    )


class EmbryoImplant(Base):
    """One embryo implanted into one recipient."""

    __tablename__ = "embryo_implants"

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("embryo_batches.id"), nullable=False, index=True)
    recipient_id = Column(String(64), nullable=False, index=True)
    implant_date = Column(Date, nullable=False, index=True)
    is_fresh = Column(Boolean, nullable=False, default=True)
    grade = Column(Integer)
    due_date = Column(Date, index=True)
    pd_result = Column(String(16))
    outcome = Column(String(32))
    calf_id = Column(String(64))
    calf_sex = Column(String(8))
    calf_dob = Column(Date)
    resolved_sire = Column(String(128))
    outcome_edited_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    batch = relationship("EmbryoBatch", back_populates="implants")


class ConceptionNameMatch(Base):
    """A sire or technician spelling shown under a chosen name."""

    __tablename__ = "conception_name_matches"
    __table_args__ = (
        UniqueConstraint("kind", "name", name="uq_conception_name_match"),
    )

    id = Column(Integer, primary_key=True)
    kind = Column(String(16), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    display_name = Column(String(255), nullable=False)


class BreedingSireClassification(Base):
    """Manual beef/dairy classification for breeding sires without .b/.s suffix."""

    __tablename__ = "breeding_sire_classifications"

    id = Column(Integer, primary_key=True)
    sire_code = Column(String(255), unique=True, nullable=False, index=True)
    semen_type = Column(String(16), nullable=False)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "sire_code": self.sire_code,
            "semen_type": self.semen_type,
        }


class FeedlyncAuth(Base):
    """Stored Feedlync refresh token. Singleton row id=1."""

    __tablename__ = "feedlync_auth"

    id = Column(Integer, primary_key=True)
    refresh_token = Column(Text, nullable=False)
    connected_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class FeedRateRecord(Base):
    """Current Feedlync recipe snapshot: one row per ration and pen."""

    __tablename__ = "feed_rate_records"

    id = Column(Integer, primary_key=True)
    farm_id = Column(String(64), nullable=False, default="", index=True)
    farm_name = Column(String(255), nullable=False, default="")
    ration_name = Column(String(255), nullable=False, index=True)
    group_name = Column(String(255), nullable=False, index=True)
    cow_count = Column(Float)
    feed_percent = Column(Float)
    total_fresh = Column(Float)
    total_dm = Column(Float)
    dm_kg_per_cow = Column(Float)
    cost = Column(Float)
    scraped_date = Column(Date, nullable=False, index=True)
    import_timestamp = Column(DateTime(timezone=True), nullable=False, index=True)


class FeedRateDayRecord(Base):
    """One Feedlync recipe snapshot per ration, pen, and recipe date.

    Table by Day reads these rows. The current snapshot stays in
    feed_rate_records so Feed %'s and Table by Ration keep one day.
    create_all adds this table on existing databases.
    """

    __tablename__ = "feed_rate_day_records"

    id = Column(Integer, primary_key=True)
    farm_id = Column(String(64), nullable=False, default="", index=True)
    farm_name = Column(String(255), nullable=False, default="")
    ration_name = Column(String(255), nullable=False, index=True)
    group_name = Column(String(255), nullable=False, index=True)
    cow_count = Column(Float)
    feed_percent = Column(Float)
    total_fresh = Column(Float)
    total_dm = Column(Float)
    dm_kg_per_cow = Column(Float)
    cost = Column(Float)
    scraped_date = Column(Date, nullable=False, index=True)
    import_timestamp = Column(DateTime(timezone=True), nullable=False, index=True)


class FeedRationParameter(Base):
    """Band limits for one Feed Rations pen gauge.

    Low Red, Low Amber, Target, High Amber, and High Red are saved here so
    a later change can colour that pen's gauge. An empty band is not set.
    pen_key matches pen_identity, so a pen fed twice shares one row.
    create_all adds this table on existing databases.
    """

    __tablename__ = "feed_ration_parameters"

    id = Column(Integer, primary_key=True)
    pen_key = Column(String(255), nullable=False, unique=True, index=True)
    pen_name = Column(String(255), nullable=False, default="")
    low_red = Column(Float, nullable=True)
    low_amber = Column(Float, nullable=True)
    target = Column(Float, nullable=True)
    high_amber = Column(Float, nullable=True)
    high_red = Column(Float, nullable=True)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_by = Column(String(255), nullable=False, default="")


class FeedDmiRecord(Base):
    """Daily dry matter intake, kg consumed per cow, from Feedlync Intake."""

    __tablename__ = "feed_dmi_records"

    id = Column(Integer, primary_key=True)
    farm_id = Column(String(64), nullable=False, default="", index=True)
    farm_name = Column(String(255), nullable=False, default="")
    pen_id = Column(String(64), nullable=False, default="")
    pen_name = Column(String(255), nullable=False, default="")
    intake_date = Column(Date, nullable=False, index=True)
    dmi_kg_per_cow = Column(Float, nullable=False)
    # Pen feed cost for that day, from the same SummaryLoadsByPen row.
    # Empty until the next dry matter intake import fills it.
    cost = Column(Float, nullable=True)
    # Cows, fresh kg, and dry matter kg for that pen and day, from the same row.
    cow_count = Column(Float, nullable=True)
    total_fresh = Column(Float, nullable=True)
    total_dm = Column(Float, nullable=True)
    import_timestamp = Column(DateTime(timezone=True), nullable=False, index=True)


class FeedUsageRecord(Base):
    """Monthly Loaded Mixes ingredient totals from Feedlync."""

    __tablename__ = "feed_usage_records"

    id = Column(Integer, primary_key=True)
    farm_id = Column(String(64), nullable=False, default="", index=True)
    farm_name = Column(String(255), nullable=False, default="")
    period_start = Column(Date, nullable=False, index=True)
    period_end = Column(Date, nullable=False)
    ingredient_name = Column(String(255), nullable=False, index=True)
    as_fed_kg = Column(Float, nullable=False, default=0)
    dm_kg = Column(Float, nullable=False, default=0)
    cost = Column(Float, nullable=False, default=0)
    import_timestamp = Column(DateTime(timezone=True), nullable=False, index=True)


class FeedOperatorRecord(Base):
    """Daily Feedlync mix load accuracy for one operator."""

    __tablename__ = "feed_operator_records"

    id = Column(Integer, primary_key=True)
    farm_id = Column(String(64), nullable=False, default="", index=True)
    farm_name = Column(String(255), nullable=False, default="")
    period_start = Column(Date, nullable=False, index=True)
    period_end = Column(Date, nullable=False)
    operator_id = Column(String(64), nullable=False, default="", index=True)
    operator_name = Column(String(255), nullable=False, default="")
    accuracy_date = Column(Date, index=True)
    error_percent = Column(Float)
    accuracy_percent = Column(Float)
    load_count = Column(Integer)
    import_timestamp = Column(DateTime(timezone=True), nullable=False, index=True)


class FeedOperatorLoadRecord(Base):
    """One Feedlync mixer load, with accuracy from planned and loaded weight.

    create_all adds this table on existing databases.
    """

    __tablename__ = "feed_operator_load_records"

    id = Column(Integer, primary_key=True)
    farm_id = Column(String(64), nullable=False, default="", index=True)
    farm_name = Column(String(255), nullable=False, default="")
    period_start = Column(Date, nullable=False, index=True)
    period_end = Column(Date, nullable=False)
    operator_id = Column(String(64), nullable=False, default="", index=True)
    operator_name = Column(String(255), nullable=False, default="")
    load_id = Column(String(64), nullable=False, index=True)
    load_date = Column(Date, index=True)
    load_started_at = Column(DateTime(timezone=True))
    feed_plan_name = Column(String(255), nullable=False, default="")
    planned_kg = Column(Float)
    loaded_kg = Column(Float)
    error_percent = Column(Float)
    accuracy_percent = Column(Float)
    import_timestamp = Column(DateTime(timezone=True), nullable=False, index=True)


class FeedOperatorLoadIngredientRecord(Base):
    """One ingredient on a stored Feedlync mixer load.

    create_all adds this table on existing databases.
    """

    __tablename__ = "feed_operator_load_ingredient_records"

    id = Column(Integer, primary_key=True)
    farm_id = Column(String(64), nullable=False, default="", index=True)
    period_start = Column(Date, nullable=False, index=True)
    load_id = Column(String(64), nullable=False, index=True)
    ingredient_name = Column(String(255), nullable=False, default="")
    planned_kg = Column(Float)
    loaded_kg = Column(Float)
    accuracy_percent = Column(Float)
    sort_order = Column(Integer, nullable=False, default=0)
    import_timestamp = Column(DateTime(timezone=True), nullable=False, index=True)


class FeedImportStatus(Base):
    """One row per Feedlync button import, shared with the separate import process."""

    __tablename__ = "feed_import_status"

    kind = Column(String(32), primary_key=True)
    status = Column(String(16), nullable=False, default="idle")
    message = Column(Text, nullable=False, default="")
    rows_imported = Column(Integer, nullable=False, default=0)
    latest_import = Column(String(64))
    month = Column(String(32))
    updated_at = Column(DateTime(timezone=True), nullable=False)


def _normalize_database_url(url: str) -> str:
    """Normalize DB URLs for SQLAlchemy. Add SSL for remote Postgres only."""
    if url.startswith("sqlite:"):
        return url

    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    is_local = host in {"localhost", "127.0.0.1"} or host.endswith(".local")
    query = parse_qs(parsed.query)
    if not is_local and "sslmode" not in query:
        query["sslmode"] = ["require"]
    return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))


# One gthread worker, four threads. One connection per thread, plus overflow
# for a nested get_session() on the same thread. A recycle can briefly run a
# second process, so 2 x (4 + 4) = 16 connections still fit. Render Postgres
# on plan 0.1c-256mb allows 100 connections (97 on a legacy basic-256mb).
# Cron jobs open their own pools.
POSTGRES_POOL_SIZE = 4
POSTGRES_MAX_OVERFLOW = 4


def _pool_kwargs(database_url: str) -> dict:
    if database_url.startswith("sqlite:"):
        return {}
    return {
        "pool_size": POSTGRES_POOL_SIZE,
        "max_overflow": POSTGRES_MAX_OVERFLOW,
    }


def get_engine():
    global _engine, _SessionLocal
    if _engine is not None:
        return _engine

    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        # Local offline default
        data_dir = Path(__file__).resolve().parent.parent / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        database_url = f"sqlite:///{data_dir / 'local.db'}"

    connect_args = {}
    if database_url.startswith("sqlite:"):
        connect_args["check_same_thread"] = False

    normalized = _normalize_database_url(database_url)
    _engine = create_engine(
        normalized,
        pool_pre_ping=True,
        pool_recycle=300,
        connect_args=connect_args,
        **_pool_kwargs(normalized),
    )
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    return _engine


def _ensure_user_permission_columns(engine) -> None:
    """create_all will not add new columns to an existing users table."""
    inspector = inspect(engine)
    if "users" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("users")}
    needed = {
        "perm_display": "ALTER TABLE users ADD COLUMN perm_display BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_events": "ALTER TABLE users ADD COLUMN perm_events BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_technicians": "ALTER TABLE users ADD COLUMN perm_technicians BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_stock": "ALTER TABLE users ADD COLUMN perm_stock BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_genetics": "ALTER TABLE users ADD COLUMN perm_genetics BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_milk_quality": "ALTER TABLE users ADD COLUMN perm_milk_quality BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_sensehub": "ALTER TABLE users ADD COLUMN perm_sensehub BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_bcms": "ALTER TABLE users ADD COLUMN perm_bcms BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_ad": "ALTER TABLE users ADD COLUMN perm_ad BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_feed": "ALTER TABLE users ADD COLUMN perm_feed BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_sync_sensehub": "ALTER TABLE users ADD COLUMN perm_sync_sensehub BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_sync_sensehub_cull": "ALTER TABLE users ADD COLUMN perm_sync_sensehub_cull BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_sync_cts": "ALTER TABLE users ADD COLUMN perm_sync_cts BOOLEAN NOT NULL DEFAULT FALSE",
        "perm_match_names": "ALTER TABLE users ADD COLUMN perm_match_names BOOLEAN NOT NULL DEFAULT FALSE",
        "visible_farms": "ALTER TABLE users ADD COLUMN visible_farms VARCHAR(64) NOT NULL DEFAULT ''",
        "blue_alert_tiles": "ALTER TABLE users ADD COLUMN blue_alert_tiles BOOLEAN NOT NULL DEFAULT FALSE",
    }
    with engine.begin() as conn:
        for column, ddl in needed.items():
            if column not in existing:
                conn.execute(text(ddl))


def _ensure_herd_inventory_columns(engine) -> None:
    """create_all will not add new columns to an existing herd_inventory table."""
    inspector = inspect(engine)
    if "herd_inventory" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("herd_inventory")}
    needed = {
        "hdat": "ALTER TABLE herd_inventory ADD COLUMN hdat DATE",
        "dslh": "ALTER TABLE herd_inventory ADD COLUMN dslh FLOAT",
        "rc": "ALTER TABLE herd_inventory ADD COLUMN rc FLOAT",
        "rpro": "ALTER TABLE herd_inventory ADD COLUMN rpro VARCHAR(32)",
        "tbrd": "ALTER TABLE herd_inventory ADD COLUMN tbrd INTEGER",
        "ewgt": "ALTER TABLE herd_inventory ADD COLUMN ewgt FLOAT",
        "httag": "ALTER TABLE herd_inventory ADD COLUMN httag VARCHAR(32)",
        "rum": "ALTER TABLE herd_inventory ADD COLUMN rum FLOAT",
        "dcc": "ALTER TABLE herd_inventory ADD COLUMN dcc FLOAT",
        "due": "ALTER TABLE herd_inventory ADD COLUMN due DATE",
        "lsir": "ALTER TABLE herd_inventory ADD COLUMN lsir VARCHAR(64)",
        "sirc": "ALTER TABLE herd_inventory ADD COLUMN sirc VARCHAR(64)",
        "lsbrd": "ALTER TABLE herd_inventory ADD COLUMN lsbrd VARCHAR(32)",
        "aged": "ALTER TABLE herd_inventory ADD COLUMN aged INTEGER",
        "months_old": "ALTER TABLE herd_inventory ADD COLUMN months_old INTEGER",
        "expected_due": "ALTER TABLE herd_inventory ADD COLUMN expected_due DATE",
        "fiscal_year_due": "ALTER TABLE herd_inventory ADD COLUMN fiscal_year_due INTEGER",
        "sort_key": "ALTER TABLE herd_inventory ADD COLUMN sort_key INTEGER",
        "expected_month": "ALTER TABLE herd_inventory ADD COLUMN expected_month VARCHAR(16)",
        "value": "ALTER TABLE herd_inventory ADD COLUMN value FLOAT",
        "bname": "ALTER TABLE herd_inventory ADD COLUMN bname VARCHAR(32)",
    }
    with engine.begin() as conn:
        for column, ddl in needed.items():
            if column not in existing:
                conn.execute(text(ddl))


_CATTLE_SALE_ETAG_KEY = {"etag", "is_bonus"}
_CATTLE_SALE_OLD_KEYS = (
    {"farm", "etag", "sale_date", "is_bonus"},
    {"farm", "etag", "sale_date"},
)


def _cattle_sale_unique_sets(inspector) -> tuple[bool, list[str], list[str]]:
    """Return whether the ear-tag key exists, plus older constraint and index names."""
    has_new = False
    old_constraints: list[str] = []
    old_indexes: list[str] = []
    for constraint in inspector.get_unique_constraints("cattle_sale_lines"):
        columns = {name for name in (constraint.get("column_names") or []) if name}
        if columns == _CATTLE_SALE_ETAG_KEY:
            has_new = True
        elif columns in _CATTLE_SALE_OLD_KEYS and constraint.get("name"):
            old_constraints.append(constraint["name"])
    for index in inspector.get_indexes("cattle_sale_lines"):
        if not index.get("unique"):
            continue
        columns = {name for name in (index.get("column_names") or []) if name}
        if columns == _CATTLE_SALE_ETAG_KEY:
            has_new = True
        elif columns in _CATTLE_SALE_OLD_KEYS and index.get("name"):
            old_indexes.append(index["name"])
    return has_new, old_constraints, old_indexes


def _collapse_cattle_sale_etag_rows(conn) -> None:
    """Keep the newest row for each ear tag and bonus flag."""
    conn.execute(
        text(
            """
            DELETE FROM cattle_sale_lines
            WHERE id NOT IN (
                SELECT keep_id FROM (
                    SELECT MAX(id) AS keep_id
                    FROM cattle_sale_lines
                    GROUP BY etag, is_bonus
                ) AS kept
            )
            """
        )
    )


def _rebuild_sqlite_cattle_sale_lines(conn) -> None:
    """SQLite cannot drop a table unique key, so copy rows onto the new key."""
    index_names = [
        row[1]
        for row in conn.execute(text("PRAGMA index_list('cattle_sale_lines')")).all()
        if row[1] and not str(row[1]).startswith("sqlite_autoindex")
    ]
    for index_name in index_names:
        conn.execute(text(f'DROP INDEX IF EXISTS "{index_name}"'))
    conn.execute(text("ALTER TABLE cattle_sale_lines RENAME TO cattle_sale_lines_old"))
    CattleSaleLine.__table__.create(conn)
    conn.execute(
        text(
            """
            INSERT INTO cattle_sale_lines (
                id, farm, etag, sale_date, cold_weight_kg, reject_kg, kill_date,
                amount_gbp, is_bonus, buyer, source_message_id, source_file,
                source_received, imported_at
            )
            SELECT
                id, farm, etag, sale_date, cold_weight_kg, reject_kg, kill_date,
                amount_gbp, is_bonus, buyer, source_message_id, source_file,
                source_received, imported_at
            FROM cattle_sale_lines_old
            """
        )
    )
    conn.execute(text("DROP TABLE cattle_sale_lines_old"))


def _ensure_cattle_sale_bonus_key(engine) -> None:
    """Keep one sale row per ear tag, plus a separate £80 bonus row.

    create_all does not add columns or replace unique keys on an existing table.
    """
    inspector = inspect(engine)
    if "cattle_sale_lines" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("cattle_sale_lines")}
    has_new, old_constraints, old_indexes = _cattle_sale_unique_sets(inspector)
    dialect = engine.dialect.name
    with engine.begin() as conn:
        if "is_bonus" not in columns:
            default = "FALSE" if dialect == "postgresql" else "0"
            conn.execute(
                text(
                    "ALTER TABLE cattle_sale_lines "
                    f"ADD COLUMN is_bonus BOOLEAN NOT NULL DEFAULT {default}"
                )
            )
        flag = "TRUE" if dialect == "postgresql" else "1"
        conn.execute(
            text(
                "UPDATE cattle_sale_lines SET is_bonus = "
                f"{flag} WHERE TRIM(buyer) = 'Warrendale' "
                "AND ABS(amount_gbp - 80) < 0.005"
            )
        )
        _collapse_cattle_sale_etag_rows(conn)
        if has_new and not old_constraints and not old_indexes:
            return
        if dialect == "postgresql":
            for name in old_constraints:
                conn.execute(
                    text(f'ALTER TABLE cattle_sale_lines DROP CONSTRAINT IF EXISTS "{name}"')
                )
            for name in old_indexes:
                conn.execute(text(f'DROP INDEX IF EXISTS "{name}"'))
            if not has_new:
                conn.execute(
                    text(
                        "ALTER TABLE cattle_sale_lines "
                        "ADD CONSTRAINT uq_cattle_sale_etag_bonus "
                        "UNIQUE (etag, is_bonus)"
                    )
                )
            return
        _rebuild_sqlite_cattle_sale_lines(conn)


def _ensure_sales_payment_columns(engine) -> None:
    """create_all will not add new columns to an existing sales_payment_records table."""
    inspector = inspect(engine)
    if "sales_payment_records" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("sales_payment_records")}
    needed = {
        "amount_paid_at": "ALTER TABLE sales_payment_records ADD COLUMN amount_paid_at TIMESTAMP",
        "bonus_paid_at": "ALTER TABLE sales_payment_records ADD COLUMN bonus_paid_at TIMESTAMP",
        "archive_snapshot": "ALTER TABLE sales_payment_records ADD COLUMN archive_snapshot TEXT",
    }
    with engine.begin() as conn:
        for column, ddl in needed.items():
            if column not in existing:
                conn.execute(text(ddl))


def _ensure_nml_milk_result_columns(engine) -> None:
    """create_all will not add new columns to an existing nml_milk_results table."""
    inspector = inspect(engine)
    if "nml_milk_results" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("nml_milk_results")}
    needed = {
        "load_number": "ALTER TABLE nml_milk_results ADD COLUMN load_number INTEGER",
        "litres_load": "ALTER TABLE nml_milk_results ADD COLUMN litres_load FLOAT",
        "litres_weighbridge": "ALTER TABLE nml_milk_results ADD COLUMN litres_weighbridge FLOAT",
        "weighbridge_confirmed": (
            "ALTER TABLE nml_milk_results ADD COLUMN weighbridge_confirmed BOOLEAN "
            "NOT NULL DEFAULT FALSE"
        ),
        "sample_missing": (
            "ALTER TABLE nml_milk_results ADD COLUMN sample_missing BOOLEAN "
            "NOT NULL DEFAULT FALSE"
        ),
        "source": "ALTER TABLE nml_milk_results ADD COLUMN source VARCHAR(32)",
        "temp_c": "ALTER TABLE nml_milk_results ADD COLUMN temp_c FLOAT",
        "nml_matched": (
            "ALTER TABLE nml_milk_results ADD COLUMN nml_matched BOOLEAN "
            "NOT NULL DEFAULT FALSE"
        ),
        "quality_estimated": (
            "ALTER TABLE nml_milk_results ADD COLUMN quality_estimated BOOLEAN "
            "NOT NULL DEFAULT FALSE"
        ),
        "shown_sample_id": "ALTER TABLE nml_milk_results ADD COLUMN shown_sample_id VARCHAR(32)",
        "match_parts": "ALTER TABLE nml_milk_results ADD COLUMN match_parts TEXT",
        "payment_date": "ALTER TABLE nml_milk_results ADD COLUMN payment_date DATE",
    }
    with engine.begin() as conn:
        for column, ddl in needed.items():
            if column not in existing:
                conn.execute(text(ddl))


def _ensure_embryo_implant_columns(engine) -> None:
    """create_all will not add the manual-edit time to an existing implant table."""
    inspector = inspect(engine)
    if "embryo_implants" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("embryo_implants")}
    if "outcome_edited_at" in existing:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE embryo_implants ADD COLUMN outcome_edited_at TIMESTAMP"))


def _ensure_embryo_batch_columns(engine) -> None:
    """create_all will not add sire herd-book numbers to an existing flush table."""
    inspector = inspect(engine)
    if "embryo_batches" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("embryo_batches")}
    needed = {
        "sire_1_hbn": "ALTER TABLE embryo_batches ADD COLUMN sire_1_hbn VARCHAR(32)",
        "sire_2_hbn": "ALTER TABLE embryo_batches ADD COLUMN sire_2_hbn VARCHAR(32)",
    }
    with engine.begin() as conn:
        for column, ddl in needed.items():
            if column not in existing:
                conn.execute(text(ddl))


def _ensure_genomic_result_columns(engine) -> None:
    """create_all will not add new columns to an existing genomic_results table."""
    inspector = inspect(engine)
    if "genomic_results" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("genomic_results")}
    needed = {
        "animal_name": "ALTER TABLE genomic_results ADD COLUMN animal_name VARCHAR(128)",
        "visual_id": "ALTER TABLE genomic_results ADD COLUMN visual_id VARCHAR(64)",
        "data_type": "ALTER TABLE genomic_results ADD COLUMN data_type VARCHAR(16)",
        "dob": "ALTER TABLE genomic_results ADD COLUMN dob DATE",
        "traits": "ALTER TABLE genomic_results ADD COLUMN traits TEXT",
    }
    with engine.begin() as conn:
        for column, ddl in needed.items():
            if column not in existing:
                conn.execute(text(ddl))


def _ensure_stock_accrual_columns(engine) -> None:
    """create_all will not add columns to an existing stock_accrual_snapshots table."""
    inspector = inspect(engine)
    if "stock_accrual_snapshots" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("stock_accrual_snapshots")}
    dialect = engine.dialect.name
    statements: list[str] = []
    if "dairy_destinations" not in existing:
        if dialect == "postgresql":
            statements.append(
                "ALTER TABLE stock_accrual_snapshots "
                "ADD COLUMN dairy_destinations JSON NOT NULL DEFAULT '{}'::json"
            )
        else:
            statements.append(
                "ALTER TABLE stock_accrual_snapshots "
                "ADD COLUMN dairy_destinations JSON NOT NULL DEFAULT '{}'"
            )
    if "turned_12" not in existing:
        statements.append(
            "ALTER TABLE stock_accrual_snapshots "
            "ADD COLUMN turned_12 INTEGER NOT NULL DEFAULT 0"
        )
    if not statements:
        return
    with engine.begin() as conn:
        for ddl in statements:
            conn.execute(text(ddl))


def _ensure_cow_event_columns(engine) -> None:
    """create_all will not add columns to an existing cow_events table."""
    inspector = inspect(engine)
    if "cow_events" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("cow_events")}
    needed = {
        "pen": "ALTER TABLE cow_events ADD COLUMN pen VARCHAR(32)",
        "colyd": "ALTER TABLE cow_events ADD COLUMN colyd FLOAT",
        "dcol": "ALTER TABLE cow_events ADD COLUMN dcol FLOAT",
    }
    statements = [ddl for column, ddl in needed.items() if column not in existing]
    if not statements:
        return
    with engine.begin() as conn:
        for ddl in statements:
            conn.execute(text(ddl))


def _ensure_herd_birth_columns(engine) -> None:
    """create_all will not add columns to an existing herd_births table."""
    inspector = inspect(engine)
    if "herd_births" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("herd_births")}
    needed = {
        "dam_id": "ALTER TABLE herd_births ADD COLUMN dam_id VARCHAR(64)",
        "dam_etag": "ALTER TABLE herd_births ADD COLUMN dam_etag VARCHAR(64)",
        "sire_id": "ALTER TABLE herd_births ADD COLUMN sire_id VARCHAR(64)",
        "birth_weight_kg": "ALTER TABLE herd_births ADD COLUMN birth_weight_kg FLOAT",
        "colbx": "ALTER TABLE herd_births ADD COLUMN colbx FLOAT",
        "ease": "ALTER TABLE herd_births ADD COLUMN ease FLOAT",
    }
    statements = [ddl for column, ddl in needed.items() if column not in existing]
    if not statements:
        return
    with engine.begin() as conn:
        for ddl in statements:
            conn.execute(text(ddl))


def _ensure_stock_purchase_columns(engine) -> None:
    """create_all will not add columns to an existing stock_purchase_animals table."""
    inspector = inspect(engine)
    if "stock_purchase_animals" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("stock_purchase_animals")}
    statements = []
    if "accrual_date" not in existing:
        statements.append("ALTER TABLE stock_purchase_animals ADD COLUMN accrual_date DATE")
    if "source_farm" not in existing:
        statements.append(
            "ALTER TABLE stock_purchase_animals ADD COLUMN source_farm VARCHAR(8)"
        )
    if not statements:
        return
    with engine.begin() as conn:
        for ddl in statements:
            conn.execute(text(ddl))


def _ensure_feed_operator_columns(engine) -> None:
    """create_all will not add load_count to an existing operator table."""
    inspector = inspect(engine)
    if "feed_operator_records" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("feed_operator_records")}
    if "load_count" in existing:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE feed_operator_records ADD COLUMN load_count INTEGER"))


def _ensure_feed_dmi_columns(engine) -> None:
    """create_all will not add new columns to an existing dry matter intake table."""
    inspector = inspect(engine)
    if "feed_dmi_records" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("feed_dmi_records")}
    needed = {
        "cost": "ALTER TABLE feed_dmi_records ADD COLUMN cost FLOAT",
        "cow_count": "ALTER TABLE feed_dmi_records ADD COLUMN cow_count FLOAT",
        "total_fresh": "ALTER TABLE feed_dmi_records ADD COLUMN total_fresh FLOAT",
        "total_dm": "ALTER TABLE feed_dmi_records ADD COLUMN total_dm FLOAT",
    }
    missing = [sql for name, sql in needed.items() if name not in existing]
    if not missing:
        return
    with engine.begin() as conn:
        for sql in missing:
            conn.execute(text(sql))


def init_db():
    engine = get_engine()
    Base.metadata.create_all(engine)
    _ensure_feed_operator_columns(engine)
    _ensure_feed_dmi_columns(engine)
    _ensure_stock_accrual_columns(engine)
    _ensure_stock_purchase_columns(engine)
    _ensure_user_permission_columns(engine)
    _ensure_genomic_result_columns(engine)
    _ensure_embryo_batch_columns(engine)
    _ensure_embryo_implant_columns(engine)
    _ensure_herd_inventory_columns(engine)
    _ensure_cow_event_columns(engine)
    _ensure_herd_birth_columns(engine)
    _ensure_nml_milk_result_columns(engine)
    _ensure_sales_payment_columns(engine)
    _ensure_cattle_sale_bonus_key(engine)
    with get_session() as session:
        from services.ad_plant import ensure_feed_prices, ensure_reading_parameters

        ensure_reading_parameters(session)
        ensure_feed_prices(session)
    return engine


def ensure_auth_ready():
    """Create tables and seed the bootstrap admin when the user table is empty."""
    init_db()
    from services.auth import seed_admin_user

    return seed_admin_user()


def SessionLocal():
    """Callable session factory for SenseHub background jobs and cron scripts."""
    get_engine()
    return _SessionLocal()


@contextmanager
def get_session() -> Session:
    """Open a session for this call and close it before returning.

    The engine's pool is safe to share across the gthread worker threads.
    A session is not. scoped_session would keep one session on a reused
    thread and hand it to the next request, so each call builds its own.
    """
    get_engine()
    session = _SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def save_dataframe(batch_meta: dict, records: list[dict]) -> int:
    """Persist parsed Excel rows and return the new batch id."""
    with get_session() as session:
        batch = ImportBatch(
            filename=batch_meta.get("filename", "unknown.xlsx"),
            email_subject=batch_meta.get("email_subject"),
            email_received_at=batch_meta.get("email_received_at"),
            row_count=len(records),
        )
        session.add(batch)
        session.flush()
        batch_id = batch.id

        for row in records:
            session.add(
                DairyRecord(
                    batch_id=batch_id,
                    record_date=row.get("record_date"),
                    category=row.get("category"),
                    metric_name=row.get("metric_name"),
                    metric_value=row.get("metric_value"),
                    unit=row.get("unit"),
                    notes=row.get("notes"),
                )
            )

        return batch_id


def get_dashboard_summary() -> dict:
    with get_session() as session:
        total_records = session.query(func.count(DairyRecord.id)).scalar() or 0
        total_batches = session.query(func.count(ImportBatch.id)).scalar() or 0
        latest_import = session.query(func.max(ImportBatch.imported_at)).scalar()

        recent_batches = (
            session.query(ImportBatch)
            .order_by(ImportBatch.imported_at.desc())
            .limit(10)
            .all()
        )

        category_totals = (
            session.query(DairyRecord.category, func.sum(DairyRecord.metric_value))
            .group_by(DairyRecord.category)
            .order_by(func.sum(DairyRecord.metric_value).desc())
            .limit(10)
            .all()
        )

        session.expunge_all()

        return {
            "total_records": total_records,
            "total_batches": total_batches,
            "latest_import": latest_import,
            "recent_batches": recent_batches,
            "category_totals": category_totals,
        }


def get_recent_records(limit: int = 100) -> list[DairyRecord]:
    with get_session() as session:
        records = (
            session.query(DairyRecord)
            .order_by(DairyRecord.record_date.desc().nullslast(), DairyRecord.id.desc())
            .limit(limit)
            .all()
        )
        session.expunge_all()
        return records


def health_check() -> bool:
    with get_session() as session:
        session.execute(text("SELECT 1"))
        return True


def save_milk_flow_records(
    batch_meta: dict,
    records: list[dict],
    *,
    skip_duplicates: bool = True,
) -> tuple[int, int]:
    """
    Persist Milk Flow rows.
    Always de-dupes within the batch. When skip_duplicates is True (default),
    also skips rows that already exist in the DB by unique milking key.
    Returns (batch_id, inserted_count).
    """
    with get_session() as session:
        batch = ParlourImportBatch(
            farm_code=batch_meta.get("farm_code", "ALH"),
            report_type=batch_meta.get("report_type", "milk_flow"),
            filename=batch_meta.get("filename", "milk_flow.csv"),
            email_subject=batch_meta.get("email_subject"),
            email_from=batch_meta.get("email_from"),
            email_received_at=batch_meta.get("email_received_at"),
            message_id=batch_meta.get("message_id"),
            row_count=len(records),
        )
        session.add(batch)
        session.flush()

        inserted = 0
        seen_keys: set[tuple] = set()
        pending_orm: list[MilkFlowRecord] = []
        pending_maps: list[dict] = []

        def _flush_pending() -> None:
            nonlocal pending_orm, pending_maps, inserted
            if pending_maps:
                session.bulk_insert_mappings(MilkFlowRecord, pending_maps)
                inserted += len(pending_maps)
                pending_maps = []
            if pending_orm:
                session.bulk_save_objects(pending_orm)
                inserted += len(pending_orm)
                pending_orm = []

        for row in records:
            key = (
                row["farm_code"],
                row["cow_number"],
                row["milking_date"],
                (row.get("shift") or "").strip(),
                row.get("cow_milking_start_time"),
                row.get("milking_point"),
            )
            if key in seen_keys:
                continue
            seen_keys.add(key)

            if skip_duplicates:
                exists = (
                    session.query(MilkFlowRecord.id)
                    .filter_by(
                        farm_code=row["farm_code"],
                        cow_number=row["cow_number"],
                        milking_date=row["milking_date"],
                        shift=row.get("shift"),
                        cow_milking_start_time=row.get("cow_milking_start_time"),
                        milking_point=row.get("milking_point"),
                    )
                    .first()
                )
                if exists:
                    continue
                pending_orm.append(
                    MilkFlowRecord(
                        batch_id=batch.id,
                        farm_code=row["farm_code"],
                        cow_number=row["cow_number"],
                        avg_milk_flow_l_per_min=row.get("avg_milk_flow_l_per_min"),
                        milking_date=row["milking_date"],
                        shift=row.get("shift"),
                        dim=row.get("dim"),
                        shift_yield_l=row.get("shift_yield_l"),
                        peak_milk_flow_l_per_min=row.get("peak_milk_flow_l_per_min"),
                        peak_milk_flow_time=row.get("peak_milk_flow_time"),
                        flow_rate_15s_ml_per_min=row.get("flow_rate_15s_ml_per_min"),
                        flow_rate_30s_ml_per_min=row.get("flow_rate_30s_ml_per_min"),
                        flow_rate_60s_ml_per_min=row.get("flow_rate_60s_ml_per_min"),
                        flow_rate_120s_ml_per_min=row.get("flow_rate_120s_ml_per_min"),
                        percentage_yield_at_2_min=row.get("percentage_yield_at_2_min"),
                        milk_yield_at_2_min_l=row.get("milk_yield_at_2_min_l"),
                        group_number=row.get("group_number"),
                        flow_rate_at_removal_ml_per_min=row.get("flow_rate_at_removal_ml_per_min"),
                        unit_on_time=row.get("unit_on_time"),
                        cow_milking_start_time=row.get("cow_milking_start_time"),
                        final_detaching=row.get("final_detaching"),
                        milking_point=row.get("milking_point"),
                    )
                )
            else:
                pending_maps.append(
                    {
                        "batch_id": batch.id,
                        "farm_code": row["farm_code"],
                        "cow_number": row["cow_number"],
                        "avg_milk_flow_l_per_min": row.get("avg_milk_flow_l_per_min"),
                        "milking_date": row["milking_date"],
                        "shift": row.get("shift"),
                        "dim": row.get("dim"),
                        "shift_yield_l": row.get("shift_yield_l"),
                        "peak_milk_flow_l_per_min": row.get("peak_milk_flow_l_per_min"),
                        "peak_milk_flow_time": row.get("peak_milk_flow_time"),
                        "flow_rate_15s_ml_per_min": row.get("flow_rate_15s_ml_per_min"),
                        "flow_rate_30s_ml_per_min": row.get("flow_rate_30s_ml_per_min"),
                        "flow_rate_60s_ml_per_min": row.get("flow_rate_60s_ml_per_min"),
                        "flow_rate_120s_ml_per_min": row.get("flow_rate_120s_ml_per_min"),
                        "percentage_yield_at_2_min": row.get("percentage_yield_at_2_min"),
                        "milk_yield_at_2_min_l": row.get("milk_yield_at_2_min_l"),
                        "group_number": row.get("group_number"),
                        "flow_rate_at_removal_ml_per_min": row.get(
                            "flow_rate_at_removal_ml_per_min"
                        ),
                        "unit_on_time": row.get("unit_on_time"),
                        "cow_milking_start_time": row.get("cow_milking_start_time"),
                        "final_detaching": row.get("final_detaching"),
                        "milking_point": row.get("milking_point"),
                    }
                )
                if len(pending_maps) >= 1000:
                    _flush_pending()

        _flush_pending()
        batch.row_count = inserted
        return batch.id, inserted


def get_milk_flow_summary(farm_code: str | None = "ALH") -> dict:
    with get_session() as session:
        query = session.query(MilkFlowRecord)
        batch_query = session.query(ParlourImportBatch).filter_by(report_type="milk_flow")
        if farm_code:
            query = query.filter_by(farm_code=farm_code)
            batch_query = batch_query.filter_by(farm_code=farm_code)

        total_records = query.count()
        total_batches = batch_query.count()
        latest_import = batch_query.with_entities(func.max(ParlourImportBatch.imported_at)).scalar()
        latest_date = query.with_entities(func.max(MilkFlowRecord.milking_date)).scalar()
        cow_count = query.with_entities(func.count(func.distinct(MilkFlowRecord.cow_number))).scalar() or 0

        recent_batches = (
            batch_query.order_by(ParlourImportBatch.imported_at.desc()).limit(10).all()
        )
        session.expunge_all()
        return {
            "total_records": total_records,
            "total_batches": total_batches,
            "latest_import": latest_import,
            "latest_milking_date": latest_date,
            "cow_count": cow_count,
            "recent_batches": recent_batches,
        }


def get_recent_milk_flow_records(farm_code: str = "ALH", limit: int = 100) -> list[MilkFlowRecord]:
    with get_session() as session:
        records = (
            session.query(MilkFlowRecord)
            .filter_by(farm_code=farm_code)
            .order_by(
                MilkFlowRecord.milking_date.desc(),
                MilkFlowRecord.shift.asc(),
                MilkFlowRecord.cow_milking_start_time.desc(),
                MilkFlowRecord.id.desc(),
            )
            .limit(limit)
            .all()
        )
        session.expunge_all()
        return records


def save_rotary_entry_id_records(
    batch_meta: dict,
    records: list[dict],
    *,
    skip_duplicates: bool = True,
) -> tuple[int, int]:
    """
    Persist Rotary Entry ID rows.
    Always de-dupes within the batch. When skip_duplicates is True (default),
    also skips rows that already exist by cow + date + identification time.
    Returns (batch_id, inserted_count).
    """
    with get_session() as session:
        batch = ParlourImportBatch(
            farm_code=batch_meta.get("farm_code", "ALH"),
            report_type=batch_meta.get("report_type", "rotary_entry_id"),
            filename=batch_meta.get("filename", "rotary_entry_id.csv"),
            email_subject=batch_meta.get("email_subject"),
            email_from=batch_meta.get("email_from"),
            email_received_at=batch_meta.get("email_received_at"),
            message_id=batch_meta.get("message_id"),
            row_count=len(records),
        )
        session.add(batch)
        session.flush()

        inserted = 0
        seen_keys: set[tuple] = set()
        pending_orm: list[RotaryEntryIdRecord] = []
        pending_maps: list[dict] = []

        def _flush_pending() -> None:
            nonlocal pending_orm, pending_maps, inserted
            if pending_maps:
                session.bulk_insert_mappings(RotaryEntryIdRecord, pending_maps)
                inserted += len(pending_maps)
                pending_maps = []
            if pending_orm:
                session.bulk_save_objects(pending_orm)
                inserted += len(pending_orm)
                pending_orm = []

        for row in records:
            key = (
                row["farm_code"],
                row["cow_number"],
                row["milking_date"],
                row["identification_time"],
            )
            if key in seen_keys:
                continue
            seen_keys.add(key)

            if skip_duplicates:
                exists = (
                    session.query(RotaryEntryIdRecord.id)
                    .filter_by(
                        farm_code=row["farm_code"],
                        cow_number=row["cow_number"],
                        milking_date=row["milking_date"],
                        identification_time=row["identification_time"],
                    )
                    .first()
                )
                if exists:
                    continue
                pending_orm.append(
                    RotaryEntryIdRecord(
                        batch_id=batch.id,
                        farm_code=row["farm_code"],
                        cow_number=row["cow_number"],
                        milking_date=row["milking_date"],
                        shift=row.get("shift"),
                        identification_time=row["identification_time"],
                    )
                )
            else:
                pending_maps.append(
                    {
                        "batch_id": batch.id,
                        "farm_code": row["farm_code"],
                        "cow_number": row["cow_number"],
                        "milking_date": row["milking_date"],
                        "shift": row.get("shift"),
                        "identification_time": row["identification_time"],
                    }
                )
                if len(pending_maps) >= 1000:
                    _flush_pending()

        _flush_pending()
        batch.row_count = inserted
        return batch.id, inserted


def get_imported_parlour_message_ids(farm_code: str | None = None) -> set[str]:
    with get_session() as session:
        query = session.query(ParlourImportBatch.message_id).filter(
            ParlourImportBatch.message_id.isnot(None)
        )
        if farm_code:
            query = query.filter(ParlourImportBatch.farm_code == farm_code)
        rows = query.all()
        return {row[0] for row in rows if row[0]}


def delete_parlour_records_in_date_range(
    farm_code: str | None,
    start_date,
    end_date,
) -> dict[str, int]:
    """Delete milk-flow and rotary-entry rows between inclusive dates.

    When farm_code is None, deletes for every farm in that window.
    """
    with get_session() as session:
        milk_query = session.query(MilkFlowRecord).filter(
            MilkFlowRecord.milking_date >= start_date,
            MilkFlowRecord.milking_date <= end_date,
        )
        entry_query = session.query(RotaryEntryIdRecord).filter(
            RotaryEntryIdRecord.milking_date >= start_date,
            RotaryEntryIdRecord.milking_date <= end_date,
        )
        if farm_code:
            milk_query = milk_query.filter(MilkFlowRecord.farm_code == farm_code)
            entry_query = entry_query.filter(RotaryEntryIdRecord.farm_code == farm_code)

        milk_deleted = milk_query.delete(synchronize_session=False)
        entry_deleted = entry_query.delete(synchronize_session=False)
        return {
            "milk_flow_deleted": int(milk_deleted or 0),
            "rotary_entry_deleted": int(entry_deleted or 0),
        }
