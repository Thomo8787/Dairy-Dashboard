"""Thomasson Farms Dashboard web application."""

import logging
import mimetypes
import os
import secrets
from datetime import date, datetime, timezone

from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

from sqlalchemy.exc import DBAPIError

from services.auth import (
    PERMISSION_KEYS,
    PERMISSION_LABELS,
    PUBLIC_ENDPOINTS,
    admin_required,
    authenticate,
    create_user,
    current_user,
    delete_user,
    filter_issues_for_user,
    first_allowed_endpoint,
    list_users,
    user_can_open_display,
    user_lands_on_display,
    login_user,
    logout_user,
    permission_required,
    permissions_from_form,
    update_user,
    user_has_permission,
    user_issue_farms,
    user_to_template,
    visible_farms_from_form,
    PermissionContext,
)
from services.calving_yard import (
    BEEF_SECTIONS as CALVING_YARD_BEEF_FARMS,
    calving_yard_technician_sections,
)
from services.events_common import (
    BEEF_CALF_FARMS,
    HEALTH_DISEASE_QUERY,
    beef_calf_href,
    health_disease_href,
    build_events_page_report,
    cap_events_query,
)
from services.events_pages import EVENT_PAGES, _parse_date_arg, _parse_int_arg, events_template_extras
from services.cattle_sales import list_cattle_sales
from services.cattle_sales_email import (
    CATTLE_SALES_LOOKBACK_DAYS,
    outlook_cattle_sales_configured,
    outlook_message_web_link,
)
from services.cattle_sales_import import (
    import_cattle_sale_sources,
    sync_outlook_cattle_sales,
)
from services.fallen_stock import (
    check_off_fallen_stock,
    list_fallen_stock,
    unarchive_fallen_stock,
)
from services.fallen_stock_invoices import (
    AGE_BANDS,
    add_stillborn,
    apply_brassington_invoice,
    archive_invoice_month,
    archived_months,
    delete_stillborn,
    invoice_month,
    invoice_range,
    parse_month,
    set_invoice_quantity,
    set_stillbirth_count,
    unarchive_invoice_month,
)
from services.sales_payments import (
    confirm_payments,
    list_dest_filter_options as list_sales_dest_filter_options,
    list_sales_payments,
    normalize_sales_reasons,
    sale_has_outlook_message,
    unarchive_payments,
)
from services.births_report import build_births_report
from services.calf_reconciliation import build_calf_reconciliation
from services.conception_matches import remove_match, save_match
from services.conception_report import conception_tables
from services.preg_rate_report import pregnancy_rate_tables
from services.stp_report import build_stp_report
from services.pen_gain_table import build_pen_gain_table
from services.urine_ph_report import build_urine_ph_report
from services.weights_report import build_weights_report
from services.breeding_sires import (
    delete_sire_classification,
    list_all_sires,
    set_sire_classification,
)
from services.database import (
    ensure_auth_ready,
    get_session,
    save_dataframe,
)
from services.excel_parser import parse_excel_file
from services.graph_onedrive import GraphOneDriveService
from services.herd_file_status import herd_file_status_by_farm
from services.herd_sync import (
    consume_herd_import_result,
    get_herd_import_status,
    herd_import_allowed_on_web,
    herd_import_status_payload,
    start_herd_import_job,
    trigger_herd_file_update,
)
from services.sainsburys_report import build_sainsburys_report
from services.tesco_report import build_tesco_report
from services.stock_pages import STOCK_PAGES, stock_template_extras
from services.stock_accruals import (
    build_stock_accruals_report,
    start_stock_accrual_update,
    stock_accrual_update_status,
)
from services.stock_dcomp_animals import (
    dcomp_animals_csv,
    load_december_copy_from_inventory_file,
)
from services.stock_group import normalize_stock_group
from services.heifer_inventory import (
    build_heifer_inventory_csv,
    build_heifer_inventory_pdf,
    get_heifer_inventory_report,
)
from services.beef_inventory import (
    build_beef_inventory_csv,
    build_beef_inventory_pdf,
    get_beef_inventory_report,
)
from services.calves_due import get_calves_due_report
from services.heifers_due import get_heifers_due_report
from services.duplicate_animals import get_duplicate_animals_report
from services.stock_inventory_export import PDF_CONTENT_TYPE
from services.ahdb_bulls import (
    AhdbBullsError,
    ensure_imported,
    list_bulls,
    refresh_bulls,
    update_current_bulls,
)
from services.bull_upload import import_bull_workbook
from services.genomic_import import import_female_results_workbook
from services.animal_proof import load_animal_proof
from services.female_genomics import list_females
from services.flush_heifers import create_flush_cards, update_flush_heifers
from services.custom_indexes import reset_index_settings, save_index_settings
from services.genetics_colours import BULL_COLOURS_KEY, FEMALE_COLOURS_KEY, save_colour_rules
from services.genetics_columns import (
    BULL_COLUMNS_KEY,
    FEMALE_COLUMNS_KEY,
    claim_column_keys,
    save_column_keys,
)
from services.genomic_progress import (
    DEFAULT_X_TRAIT,
    DEFAULT_Y_TRAIT,
    build_genomic_progress,
    build_genomic_scatter,
    genetics_template_extras,
    list_traits,
)
from services.embryos import (
    OUTCOME_CHOICES,
    PD_CHOICES,
    SEX_CHOICES,
    add_fresh_recipient,
    add_frozen_recipient,
    create_flush,
    create_stock,
    current_bull_choices,
    delete_batch,
    delete_implant,
    donor_results,
    get_flush,
    get_implant,
    list_flushes,
    list_implants,
    list_stock,
    stock_parent_check,
    stock_summary,
    save_flush_counts,
    save_frozen_counts,
    recipient_inventory_status,
    recipient_reuse_message,
    update_flush_plan,
    update_implant,
)
from services.farms import FARMS, FARM_CHART_COLORS, HERD_FARM_OPTIONS, active_farms
from services.graph_client import (
    auth_mode,
    build_auth_url,
    clear_saved_token,
    exchange_code_for_token,
    get_connected_account,
    get_redirect_uri,
    require_azure_config,
    save_token_result,
)
from services.milking_efficiency_summary import (
    METRIC_BY_KEY,
    SHIFT_OPTIONS,
    TREND_DAY_COUNT,
    build_farm_summaries,
    build_metric_trend,
    build_pen_breakdown,
)
from services.stall_issues import (
    latest_milking_date,
    list_stall_issues,
    list_stall_metric_history,
)
from services.parlour_common import parse_shift_list
from services.parlour_scatter import (
    ATTACHMENT_METRIC_KEY,
    LAG_PHASE_XY_METRIC_KEYS,
    SCATTER_METRIC_KEYS,
    list_attachment_time_bins,
    list_lag_phase_xy_points,
    list_scatter_metrics,
    list_scatter_points,
    scatter_date_bounds,
)
from services.parlour_efficiency import (
    DEFAULT_MA_WINDOW,
    list_rotation_series,
    rotation_date_bounds,
)
from services.nml_email import NML_LOOKBACK_DAYS
from services.health_tile_display import (
    health_tile_display,
    health_tile_period,
    save_health_tile_display,
    save_health_tile_period,
)
from services.home_tiles import (
    stored_cows_in_milk,
    stored_dairy_semen,
    stored_herd_issues,
    stored_herd_summary,
    stored_production_summary,
)
from services.room_display import ad_display_payload, farm_display_payload
from services.nml_results import (
    XLSX_CONTENT_TYPE,
    build_nml_results_csv,
    build_nml_results_xlsx,
    list_nml_results,
    nml_status,
    repair_split_collections,
)
from services.nml_statements import list_nml_statements
from services.nml_sync import get_nml_import_status, start_nml_import_job
from services.milk_per_cow import list_milk_per_cow
from services.muller_collections_import import import_muller_uploads
from services.muller_sync import get_muller_portal_status, start_muller_portal_import
from services.nml_manual import (
    clean_entry_id,
    match_collection_rows,
    unmatch_collection_rows,
    delete_collection_load,
    get_collection_day,
    save_collection_day,
    update_collection_load,
)
from services.navigation import filter_nav_items, parent_nav_id
from services.ad_routes import register_ad_routes
from services.bcms_routes import register_bcms_routes
from services.feed_routes import register_feed_routes
from services.sensehub_routes import register_sensehub_routes
from services.parlour_scheduler import start_parlour_hourly_sync
from services.parlour_sync import (
    IMPORT_DAY_OPTIONS,
    consume_manual_sync_result,
    get_manual_sync_status,
    start_manual_sync_job,
)

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

mimetypes.add_type("application/manifest+json", ".webmanifest")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-change-me")

# Local/dev: templates/static refresh on browser reload; Python auto-reloads via
# FLASK_USE_RELOADER (enabled by the desktop launcher).
_running_local = not bool(os.environ.get("RENDER"))
if _running_local or os.environ.get("FLASK_DEBUG", "").lower() == "true":
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.jinja_env.auto_reload = True


def _use_reloader() -> bool:
    raw = os.environ.get("FLASK_USE_RELOADER")
    if raw is None:
        return _running_local
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _should_start_background_jobs() -> bool:
    """Avoid starting the hourly sync twice under Werkzeug's reloader parent."""
    if not _use_reloader():
        return True
    return os.environ.get("WERKZEUG_RUN_MAIN") == "true"


def _ensure_database():
    if getattr(app, "_db_initialized", False):
        return
    try:
        _, seed_error = ensure_auth_ready()
        app._db_initialized = True
        app._auth_seed_error = seed_error
        logger.info("Database tables ready")
        if seed_error:
            logger.error("Admin seed: %s", seed_error)
        try:
            from services.collections_seed import (
                load_collections_seed_if_empty,
                should_load_collections_seed,
            )

            if should_load_collections_seed() and not getattr(app, "_collections_seed_loaded", False):
                result = load_collections_seed_if_empty()
                app._collections_seed_loaded = True
                logger.info(
                    "Collections seed: %s inserted, %s updated, %s already stored",
                    result.get("inserted", 0),
                    result.get("updated", 0),
                    result.get("present", 0),
                )
        except Exception:
            logger.exception("Collections seed import failed")
        try:
            from services.ad_history import load_ad_history_if_empty, should_load_ad_history

            if should_load_ad_history() and not getattr(app, "_ad_history_loaded", False):
                result = load_ad_history_if_empty()
                app._ad_history_loaded = True
                logger.info(
                    "AD history: %s inserted, %s already stored",
                    result.get("inserted", 0),
                    result.get("present", 0),
                )
        except Exception:
            logger.exception("AD history import failed")
    except Exception:
        logger.exception("Database init failed; will retry on next request")


def _import_items(items: list[dict]) -> int:
    imported = 0
    for item in items:
        records = parse_excel_file(item["file_path"])
        if not records:
            continue
        save_dataframe(
            {
                "filename": item["filename"],
                "email_subject": item["email_subject"],
                "email_received_at": item["email_received_at"],
            },
            records,
        )
        imported += 1
    return imported


def _page_context(active_nav: str = "home", **extra):
    connected = None
    try:
        connected = get_connected_account()
    except Exception:
        logger.exception("Could not load Microsoft connection status")

    user = current_user()
    ctx = {
        "nav_items": filter_nav_items(user),
        "active_nav": active_nav,
        "active_parent_nav": parent_nav_id(active_nav),
        "farms": FARMS,
        "focus_farms": active_farms(),
        "connected": connected,
        "auth_mode": auth_mode(),
        "redirect_uri": get_redirect_uri(),
        "current_user": user_to_template(user),
        "can_sync_outlook": user_has_permission(user, "perm_sync_outlook"),
        "can_sync_onedrive": user_has_permission(user, "perm_sync_onedrive"),
        "can_sync_dataflow": user_has_permission(user, "perm_sync_dataflow"),
        "herd_import_on_web": herd_import_allowed_on_web(),
        "herd_import_status": get_herd_import_status(),
        "perms": PermissionContext(user),
    }
    ctx.update(extra)
    return ctx


@app.before_request
def ensure_database():
    # Render allows 5 seconds for /health. Do not open a session or run the
    # boot seed on that request. require_login also skips this endpoint.
    if request.endpoint == "health":
        return None
    _ensure_database()


@app.before_request
def require_login():
    if request.endpoint in PUBLIC_ENDPOINTS or request.endpoint is None:
        return None
    if request.endpoint.startswith("static"):
        return None
    user = current_user()
    if user is None:
        if request.endpoint and (
            request.endpoint.startswith("milking_efficiency")
            or request.endpoint.startswith("events_api")
            or request.endpoint.startswith("parlour_api")
            or request.endpoint.startswith("milk_quality_api")
            or request.endpoint.startswith("stock_api")
            or request.endpoint.startswith("api_sensehub")
            or request.endpoint.startswith("api_cts")
            or request.endpoint.startswith("genetics_api")
            or request.endpoint in {"room_display_farm_api", "room_display_ad_api"}
        ):
            return jsonify({"error": "Authentication required."}), 401
        return redirect(url_for("login", next=request.path))
    return None


@app.context_processor
def inject_globals():
    user = current_user()
    return {
        "app_name": "Thomasson Farms Dashboard",
        "blue_alert_tiles": bool(getattr(user, "blue_alert_tiles", False)) if user else False,
    }


@app.route("/login", methods=["GET", "POST"])
def login():
    user = current_user()
    if user is not None:
        return redirect(url_for(first_allowed_endpoint(user)))

    seed_error = getattr(app, "_auth_seed_error", None)
    error = None
    if request.method == "POST":
        email = (request.form.get("email") or "").strip()
        password = request.form.get("password") or ""
        account = authenticate(email, password)
        if account is None:
            error = "Invalid email or password."
        else:
            login_user(account)
            flash(f"Signed in as {account.email}.", "success")
            next_url = request.args.get("next") or request.form.get("next") or ""
            if next_url.startswith("/") and not next_url.startswith("//"):
                return redirect(next_url)
            return redirect(url_for(first_allowed_endpoint(account)))

    return render_template(
        "login.html",
        error=error,
        seed_error=seed_error,
        next=request.args.get("next") or "",
    )


@app.route("/logout", methods=["POST"])
def logout():
    logout_user()
    flash("Signed out.", "info")
    return redirect(url_for("login"))


@app.route("/home/api/issues-archive", methods=["GET", "POST"])
def events_api_issue_archive():
    """Park or restore a Home issue.

    The stored list is shared. The response only includes keys for the
    issue types this person can open. Farm limits stay on the Issues page.
    """
    from services.issue_archive import (
        load_issue_archive,
        update_issue_archive,
        visible_archive_keys,
    )

    user = current_user()
    if user is None:
        return jsonify({"error": "Authentication required."}), 401
    milk = user_has_permission(user, "perm_milk_quality")
    fertility = user_has_permission(user, "perm_events")
    if not (milk or fertility):
        return jsonify({"error": "Permission denied."}), 403
    with get_session() as session:
        if request.method == "GET":
            keys = load_issue_archive(session)
        else:
            body = request.get_json(silent=True) or {}
            remove = body.get("remove")
            if remove is not None and not isinstance(remove, list):
                return jsonify({"error": "Choose the issues to restore."}), 400
            archived = body.get("archived")
            if archived is not None and not isinstance(archived, bool):
                return jsonify({"error": "Choose archive or restore."}), 400
            keys = update_issue_archive(
                session,
                key=body.get("key") if isinstance(body.get("key"), str) else None,
                archived=archived,
                remove=remove,
            )
        return jsonify({
            "keys": visible_archive_keys(keys, milk=milk, fertility=fertility),
        })


def _render_display_home():
    """Farm menu for an account whose only menu is Display."""
    items = filter_nav_items(current_user())
    display = next((item for item in items if item["id"] == "display"), None)
    return render_template(
        "display_menu.html",
        display_links=(display or {}).get("children") or [],
        **_page_context(active_nav="display"),
    )


@app.route("/")
def home():
    user = current_user()
    if user is None:
        return redirect(url_for("login", next=request.path))
    if user_lands_on_display(user):
        if request.args.get("menu") != "display":
            return redirect(url_for("home", menu="display"))
        return _render_display_home()
    if not user_has_permission(user, "perm_home"):
        flash("You do not have permission to view that page.", "error")
        return redirect(url_for(first_allowed_endpoint(user)))
    health_display = "count"
    health_period = "30_days"
    try:
        with get_session() as session:
            herd_file_status = herd_file_status_by_farm(session)
            user = current_user()
            if user is not None:
                health_display = health_tile_display(session, user.id)
                health_period = health_tile_period(session, user.id)
    except Exception:
        logger.exception("Could not load herd file status")
        herd_file_status = {}
    issue_farms = user_issue_farms(current_user())
    return render_template(
        "home.html",
        farm_chart_colors=FARM_CHART_COLORS,
        herd_file_status=herd_file_status,
        health_tile_display=health_display,
        health_tile_period=health_period,
        beef_calf_farms=BEEF_CALF_FARMS,
        calving_yard_beef_farms=CALVING_YARD_BEEF_FARMS,
        beef_calf_href=beef_calf_href,
        health_disease_href=health_disease_href,
        health_disease_query=HEALTH_DISEASE_QUERY,
        show_issues=issue_farms != set(),
        issue_farms=""
        if issue_farms is None
        else ",".join(code for code in HERD_FARM_OPTIONS if code in issue_farms),
        **_page_context(active_nav="home"),
    )


@app.route("/calving-yard/technicians")
@permission_required("perm_events")
def calving_yard_technicians():
    user = current_user()
    if (
        user is None
        or not user_has_permission(user, "perm_home")
        or not user_has_permission(user, "perm_technicians")
    ):
        flash("You do not have permission to view that page.", "error")
        return redirect(url_for(first_allowed_endpoint(user) if user else "login"))
    with get_session() as session:
        sections = calving_yard_technician_sections(stored_herd_summary(session))
        herd_file_status = herd_file_status_by_farm(session)
    return render_template(
        "calving_yard_technicians.html",
        technician_sections=sections,
        herd_file_status=herd_file_status,
        **_page_context(active_nav="home"),
    )


def _display_json_user():
    user = current_user()
    if user is None:
        return None, (jsonify({"error": "Authentication required."}), 401)
    if not user_can_open_display(user):
        return None, (jsonify({"error": "Permission denied."}), 403)
    return user, None


def _display_page_user():
    user = current_user()
    if user is None:
        return None, redirect(url_for("login", next=request.path))
    if not user_can_open_display(user):
        flash("You do not have permission to view that page.", "error")
        return None, redirect(url_for(first_allowed_endpoint(user)))
    return user, None


def _display_response(payload):
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/display")
def room_display():
    user, error = _display_page_user()
    if error:
        return error
    if (
        user_has_permission(user, "perm_milk_quality")
        or user_has_permission(user, "perm_events")
        or user_has_permission(user, "perm_display")
    ):
        return redirect(url_for("room_display_farm", farm=HERD_FARM_OPTIONS[0]))
    if user_has_permission(user, "perm_ad"):
        return redirect(url_for("room_display_ad"))
    flash("You do not have permission to view that page.", "error")
    return redirect(url_for(first_allowed_endpoint(user)))


@app.route("/display/ad")
def room_display_ad():
    user, error = _display_page_user()
    if error:
        return error
    if not user_has_permission(user, "perm_ad"):
        flash("You do not have permission to view that page.", "error")
        return redirect(url_for(first_allowed_endpoint(user)))
    return render_template(
        "display.html",
        display_api=url_for("room_display_ad_api"),
    )


@app.route("/display/ad/api")
def room_display_ad_api():
    user, error = _display_json_user()
    if error:
        return error
    if not user_has_permission(user, "perm_ad"):
        return jsonify({"error": "Permission denied."}), 403
    with get_session() as session:
        payload = ad_display_payload(session, user)
    return _display_response(payload)


@app.route("/display/<farm>")
def room_display_farm(farm: str):
    _user, error = _display_page_user()
    if error:
        return error
    code = (farm or "").upper()
    if code not in HERD_FARM_OPTIONS:
        abort(404)
    return render_template(
        "display.html",
        display_api=url_for("room_display_farm_api", farm=code),
    )


@app.route("/display/<farm>/api")
def room_display_farm_api(farm: str):
    user, error = _display_json_user()
    if error:
        return error
    code = (farm or "").upper()
    if code not in HERD_FARM_OPTIONS:
        return jsonify({"error": "Unknown farm."}), 404
    with get_session() as session:
        payload = farm_display_payload(session, user, code)
    return _display_response(payload)


@app.route("/office")
@permission_required("perm_office")
def office():
    return render_template(
        "office.html",
        **_page_context(active_nav="office"),
    )


def _render_office_placeholder(nav_id: str, title: str):
    return render_template(
        "office/placeholder.html",
        page_heading=title,
        **_page_context(active_nav=nav_id),
    )


def _office_json_user():
    user = current_user()
    if user is None:
        return None, (jsonify({"error": "Authentication required."}), 401)
    if not user_has_permission(user, "perm_office"):
        return None, (jsonify({"error": "Permission denied."}), 403)
    return user, None


def _parse_bool_arg(name: str) -> bool | None:
    raw = (request.args.get(name) or "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


@app.route("/office/cattle-sales")
@permission_required("perm_office")
def office_cattle_sales():
    return render_template(
        "office/cattle_sales.html",
        page_heading="Cattle Sales",
        farm_options=list(HERD_FARM_OPTIONS),
        farm_colors=FARM_CHART_COLORS,
        **_page_context(active_nav="office_cattle_sales"),
    )


@app.route("/office/api/cattle-sales")
def office_api_cattle_sales():
    _user, error = _office_json_user()
    if error:
        return error
    include_unmatched = _parse_bool_arg("include_unmatched")
    if include_unmatched is None:
        include_unmatched = True
    with get_session() as session:
        return jsonify(
            list_cattle_sales(
                session,
                farms=request.args.getlist("farm") or None,
                categories=request.args.getlist("category") or None,
                genders=request.args.getlist("gender") or None,
                reasons=request.args.getlist("reason") or None,
                buyers=request.args.getlist("buyer") or None,
                age_min_days=_parse_int_arg("age_min"),
                age_max_days=_parse_int_arg("age_max"),
                date_from=_parse_date_arg("date_from"),
                date_to=_parse_date_arg("date_to"),
                include_unmatched=include_unmatched,
            )
        )


@app.route("/office/api/cattle-sales/import", methods=["POST"])
def office_api_import_cattle_sales():
    _user, error = _office_json_user()
    if error:
        return error
    if not outlook_cattle_sales_configured():
        return jsonify(
            {
                "rows_total": 0,
                "warnings": ["Outlook mailbox is not configured for cattle-sale import."],
                "skipped_files": [],
                "message": "Cattle sales email import is not configured.",
            }
        ), 400
    days = request.args.get("days", type=int)
    if days is not None and days <= 0:
        return jsonify({"message": "Enter a positive whole number of days."}), 400
    with get_session() as session:
        result = sync_outlook_cattle_sales(session, days=days)
    if not result:
        return jsonify(
            {
                "rows_total": 0,
                "warnings": [],
                "skipped_files": [],
                "message": "No new remittance PDFs in the mailbox.",
            }
        )
    payload = dict(result)
    payload.setdefault(
        "message",
        f"Imported {payload.get('rows_total', 0)} line(s).",
    )
    return jsonify(payload)


@app.route("/office/api/cattle-sales/upload", methods=["POST"])
def office_api_upload_cattle_sales():
    _user, error = _office_json_user()
    if error:
        return error
    uploads = request.files.getlist("files")
    sources: list[dict] = []
    for upload in uploads:
        filename = upload.filename or "upload.pdf"
        content = upload.read()
        if not content:
            continue
        if len(content) > 8 * 1024 * 1024:
            return jsonify({"message": f"{filename} is larger than 8 MB."}), 400
        sources.append(
            {
                "content": content,
                "source_file": filename,
                "message_id": f"upload:{filename}",
            }
        )
    if not sources:
        return jsonify({"message": "Choose at least one PDF."}), 400
    with get_session() as session:
        result = import_cattle_sale_sources(session, sources)
    payload = dict(result)
    payload.setdefault(
        "message",
        f"Imported {payload.get('rows_total', 0)} line(s).",
    )
    return jsonify(payload)


@app.route("/office/sales-payments")
@permission_required("perm_office")
def office_sales_payments():
    return render_template(
        "office/sales_payments.html",
        page_heading="Sales Payments",
        farm_options=list(HERD_FARM_OPTIONS),
        lookback_days=CATTLE_SALES_LOOKBACK_DAYS,
        can_import=True,
        **_page_context(active_nav="office_sales_payments"),
    )


@app.route("/office/fallen-stock")
@permission_required("perm_office")
def office_fallen_stock():
    return render_template(
        "office/fallen_stock.html",
        page_heading="Passports",
        farm_options=list(HERD_FARM_OPTIONS),
        **_page_context(active_nav="office_fallen_stock"),
    )


@app.route("/office/api/fallen-stock")
def office_api_fallen_stock():
    _user, error = _office_json_user()
    if error:
        return error
    status = (request.args.get("status") or "active").strip().lower()
    if status not in {"active", "archived"}:
        status = "active"
    with get_session() as session:
        return jsonify(
            list_fallen_stock(
                session,
                status=status,
                farms=request.args.getlist("farm") or None,
            )
        )


@app.route("/office/api/fallen-stock/check", methods=["POST"])
def office_api_check_fallen_stock():
    user, error = _office_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    items = payload.get("items") or []
    if not isinstance(items, list):
        return jsonify({"error": "items must be a list."}), 400
    with get_session() as session:
        return jsonify(check_off_fallen_stock(session, items, user))


@app.route("/office/api/fallen-stock/unarchive", methods=["POST"])
def office_api_unarchive_fallen_stock():
    _user, error = _office_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    items = payload.get("items") or []
    if not isinstance(items, list):
        return jsonify({"error": "items must be a list."}), 400
    with get_session() as session:
        return jsonify(unarchive_fallen_stock(session, items))


@app.route("/office/fallen-stock/invoices")
@permission_required("perm_office")
def office_fallen_stock_invoices():
    return render_template(
        "office/fallen_stock_invoices.html",
        page_heading="Invoices",
        farm_options=list(HERD_FARM_OPTIONS),
        **_page_context(active_nav="office_fallen_stock_invoices"),
    )


@app.route("/office/api/fallen-stock-invoices")
def office_api_fallen_stock_invoices():
    _user, error = _office_json_user()
    if error:
        return error
    start = parse_month(request.args.get("from"))
    end = parse_month(request.args.get("to"))
    month = parse_month(request.args.get("month"))
    with get_session() as session:
        if start is not None and end is not None:
            return jsonify(invoice_range(session, start, end))
        if month is None:
            return jsonify({"error": "Choose a month."}), 400
        payload = invoice_month(session, month)
        payload["archived_months"] = archived_months(session)
        return jsonify(payload)


@app.route("/office/api/fallen-stock-invoices/qty", methods=["POST"])
def office_api_fallen_stock_invoice_qty():
    _user, error = _office_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    month = parse_month(payload.get("month"))
    if month is None:
        return jsonify({"error": "Choose a month."}), 400
    quantity = payload.get("quantity")
    if quantity is None or quantity == "":
        parsed_qty = None
    else:
        try:
            parsed_qty = int(quantity)
        except (TypeError, ValueError):
            return jsonify({"error": "Enter a whole number."}), 400
    try:
        with get_session() as session:
            set_invoice_quantity(
                session,
                month=month,
                farm=(payload.get("farm") or "").strip().upper(),
                band=(payload.get("band") or "").strip(),
                quantity=parsed_qty,
            )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True})


@app.route("/office/api/fallen-stock-invoices/stillbirths", methods=["POST"])
def office_api_set_stillbirths():
    _user, error = _office_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    month = parse_month(payload.get("month"))
    counts = payload.get("counts")
    if month is None:
        return jsonify({"error": "Choose a month."}), 400
    if not isinstance(counts, dict) or not counts:
        return jsonify({"error": "Enter the still births for each farm."}), 400
    try:
        parsed_counts = {
            str(farm).strip().upper(): int(quantity) for farm, quantity in counts.items()
        }
    except (TypeError, ValueError):
        return jsonify({"error": "Enter a whole number."}), 400
    try:
        with get_session() as session:
            for farm, quantity in parsed_counts.items():
                set_stillbirth_count(session, month=month, farm=farm, quantity=quantity)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True})


@app.route("/office/api/fallen-stock-invoices/stillborns", methods=["POST"])
def office_api_add_stillborn():
    _user, error = _office_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    born_on = payload.get("born_on")
    try:
        parsed = date.fromisoformat(str(born_on))
    except (TypeError, ValueError):
        return jsonify({"error": "Choose the date."}), 400
    try:
        with get_session() as session:
            row = add_stillborn(
                session,
                farm=(payload.get("farm") or "").strip().upper(),
                born_on=parsed,
                note=payload.get("note") or "",
            )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(row)


@app.route("/office/api/fallen-stock-invoices/stillborns/<int:stillborn_id>", methods=["DELETE"])
def office_api_delete_stillborn(stillborn_id: int):
    _user, error = _office_json_user()
    if error:
        return error
    try:
        with get_session() as session:
            delete_stillborn(session, stillborn_id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True})


@app.route("/office/api/fallen-stock-invoices/archive", methods=["POST"])
def office_api_archive_fallen_stock_invoice():
    user, error = _office_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    month = parse_month(payload.get("month"))
    if month is None:
        return jsonify({"error": "Choose a month."}), 400
    try:
        with get_session() as session:
            saved = archive_invoice_month(
                session,
                month,
                user.id,
                payload.get("quantities") if isinstance(payload.get("quantities"), list) else None,
            )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(saved)


def _invoice_upload_message(results: list[dict]) -> str:
    band_labels = {band_id: label for band_id, label, *_rest in AGE_BANDS}
    parts: list[str] = []
    for result in results:
        if result.get("error"):
            parts.append(f"{result['filename']}: {result['error']}")
            continue
        by_month: dict[str, list[str]] = {}
        for row in result["filled"]:
            label = band_labels.get(row["band"], row["band"])
            by_month.setdefault(row["month"], []).append(f"{label} {row['quantity']}")
        detail = ", ".join(
            f"{month} ({', '.join(bands)})" for month, bands in by_month.items()
        )
        number = f" {result['invoice_no']}" if result.get("invoice_no") else ""
        text = f"{result['farm']} invoice{number}"
        text += f": {detail}." if detail else ": nothing written."
        if result["skipped_months"]:
            text += " Left archived: " + ", ".join(result["skipped_months"]) + "."
        if result["unknown_bands"]:
            text += " Unrecognised ages: " + ", ".join(result["unknown_bands"]) + "."
        parts.append(text)
    return " ".join(parts)


@app.route("/office/api/fallen-stock-invoices/upload", methods=["POST"])
def office_api_upload_fallen_stock_invoice():
    _user, error = _office_json_user()
    if error:
        return error
    uploads = request.files.getlist("files")
    if not uploads:
        return jsonify({"message": "Choose an invoice PDF."}), 400
    results: list[dict] = []
    with get_session() as session:
        for upload in uploads:
            filename = upload.filename or "invoice.pdf"
            content = upload.read()
            if not content:
                continue
            if len(content) > 8 * 1024 * 1024:
                results.append({"filename": filename, "error": "larger than 8 MB."})
                continue
            try:
                parsed = apply_brassington_invoice(session, content)
            except ValueError as exc:
                results.append({"filename": filename, "error": str(exc)})
                continue
            parsed["filename"] = filename
            results.append(parsed)
    if not results:
        return jsonify({"message": "Choose an invoice PDF."}), 400
    return jsonify({"results": results, "message": _invoice_upload_message(results)})


@app.route("/office/api/fallen-stock-invoices/unarchive", methods=["POST"])
def office_api_unarchive_fallen_stock_invoice():
    _user, error = _office_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    month = parse_month(payload.get("month"))
    if month is None:
        return jsonify({"error": "Choose a month."}), 400
    try:
        with get_session() as session:
            unarchive_invoice_month(session, month)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True})


def _parse_month_arg(name: str) -> date | None:
    raw = (request.args.get(name) or "").strip()
    if not raw:
        return None
    try:
        if len(raw) == 7:
            return date.fromisoformat(raw + "-01")
        return date.fromisoformat(raw).replace(day=1)
    except ValueError:
        return None


@app.route("/office/sainsburys/cof")
@permission_required("perm_office")
def office_sainsburys_cof():
    with get_session() as session:
        report = build_sainsburys_report(
            session,
            month_from=_parse_month_arg("from"),
            month_to=_parse_month_arg("to"),
        )
    return render_template(
        "office/sainsburys_cof.html",
        page_heading="Sainsbury's",
        report=report,
        **_page_context(active_nav="office_sainsburys_cof"),
    )


_TESCO_FARM_LINKS = (
    {"code": "BNK", "endpoint": "office_tesco_bnk"},
    {"code": "SFR", "endpoint": "office_tesco_sfr"},
    {"code": "PRK", "endpoint": "office_tesco_prk"},
)


def _render_office_tesco(farm: str, active_nav: str):
    with get_session() as session:
        report = build_tesco_report(
            session,
            farm,
            month_from=_parse_month_arg("from"),
            month_to=_parse_month_arg("to"),
        )
    return render_template(
        "office/tesco_farm.html",
        page_heading="Tesco",
        report=report,
        tesco_farms=_TESCO_FARM_LINKS,
        **_page_context(active_nav=active_nav),
    )


@app.route("/office/tesco/bnk")
@permission_required("perm_office")
def office_tesco_bnk():
    return _render_office_tesco("BNK", "office_tesco_bnk")


@app.route("/office/tesco/sfr")
@permission_required("perm_office")
def office_tesco_sfr():
    return _render_office_tesco("SFR", "office_tesco_sfr")


@app.route("/office/tesco/prk")
@permission_required("perm_office")
def office_tesco_prk():
    return _render_office_tesco("PRK", "office_tesco_prk")


@app.route("/office/stock-valuations")
@permission_required("perm_office")
def office_stock_valuations():
    return _render_office_placeholder("office_stock_valuations", "Stock Valuations")


@app.route("/office/purchases")
@permission_required("perm_office")
def office_purchases():
    return _render_office_placeholder("office_purchases", "Purchases")


@app.route("/office/calf-reconciliation")
@permission_required("perm_office")
def office_calf_reconciliation():
    with get_session() as session:
        report = build_calf_reconciliation(session)
    return render_template(
        "office/calf_reconciliation.html",
        page_heading="Calf Allocation",
        report=report,
        **_page_context(active_nav="office_calf_reconciliation"),
    )


def _remittance_email_unavailable() -> Response:
    return Response(
        "<!doctype html><meta charset=\"utf-8\"><title>Email</title>"
        "<p>This email could not be opened.</p>",
        status=404,
        mimetype="text/html",
    )


@app.route("/office/api/sales-payments/email")
@permission_required("perm_office")
def office_api_sales_payment_email():
    message_id = (request.args.get("message_id") or "").strip()
    with get_session() as session:
        known = sale_has_outlook_message(session, message_id)
    if not known:
        return _remittance_email_unavailable()
    link = outlook_message_web_link(message_id)
    if not link:
        return _remittance_email_unavailable()
    return redirect(link)


@app.route("/office/api/sales-payments")
def office_api_sales_payments():
    user, error = _office_json_user()
    if error:
        return error
    status = (request.args.get("status") or "active").strip().lower()
    if status not in {"active", "archived"}:
        status = "active"
    farms = request.args.getlist("farm") or None
    reasons = normalize_sales_reasons(request.args.getlist("reason") or None)
    dest = request.args.get("dest") or None
    include_date_bounds = _parse_bool_arg("include_date_bounds")
    if include_date_bounds is None:
        include_date_bounds = True
    with get_session() as session:
        return jsonify(
            list_sales_payments(
                session,
                status=status,
                farms=farms,
                reasons=reasons,
                dest=dest,
                event_from=_parse_date_arg("event_from"),
                event_to=_parse_date_arg("event_to"),
                include_date_bounds=include_date_bounds,
                has_amount=_parse_bool_arg("has_amount"),
                cow_id=(request.args.get("cow_id") or "").strip() or None,
            )
        )


@app.route("/office/api/sales-payments/filter-options")
def office_api_sales_payments_filter_options():
    user, error = _office_json_user()
    if error:
        return error
    status = (request.args.get("status") or "active").strip().lower()
    if status not in {"active", "archived"}:
        status = "active"
    farms = request.args.getlist("farm") or None
    reasons = normalize_sales_reasons(request.args.getlist("reason") or None)
    with get_session() as session:
        options = list_sales_dest_filter_options(
            session,
            status=status,
            farms=farms,
            reasons=reasons,
        )
        return jsonify(
            {
                "dest_options": options["dest_options"],
                "reason_options": list(normalize_sales_reasons(None)),
                "date_bounds": options["date_bounds"],
            }
        )


@app.route("/office/api/sales-payments/confirm", methods=["POST"])
def office_api_confirm_sales_payments():
    user, error = _office_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    items = payload.get("items") or []
    if not isinstance(items, list):
        return jsonify({"error": "items must be a list."}), 400
    with get_session() as session:
        return jsonify(confirm_payments(session, items, user))


@app.route("/office/api/sales-payments/unarchive", methods=["POST"])
def office_api_unarchive_sales_payments():
    user, error = _office_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    items = payload.get("items") or []
    if not isinstance(items, list):
        return jsonify({"error": "items must be a list."}), 400
    with get_session() as session:
        return jsonify(unarchive_payments(session, items, user))


@app.route("/users")
@admin_required
def users_admin():
    return render_template(
        "users.html",
        users=list_users(),
        permission_keys=PERMISSION_KEYS,
        permission_labels=PERMISSION_LABELS,
        farm_options=list(HERD_FARM_OPTIONS),
        **_page_context(active_nav="users"),
    )


@app.route("/users/create", methods=["POST"])
@admin_required
def users_create():
    try:
        create_user(
            email=request.form.get("email") or "",
            password=request.form.get("password") or "",
            is_admin=bool(request.form.get("is_admin")),
            is_active=True,
            permissions=permissions_from_form(request.form),
            visible_farms=visible_farms_from_form(request.form),
            blue_alert_tiles=bool(request.form.get("blue_alert_tiles")),
        )
        flash("User created.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    except Exception as exc:
        logger.exception("Create user failed")
        flash(f"Could not create user: {exc}", "error")
    return redirect(url_for("users_admin"))


@app.route("/users/<int:user_id>/update", methods=["POST"])
@admin_required
def users_update(user_id: int):
    password = (request.form.get("password") or "").strip() or None
    try:
        updated = update_user(
            user_id,
            email=request.form.get("email") or "",
            is_admin=bool(request.form.get("is_admin")),
            is_active=bool(request.form.get("is_active")),
            permissions=permissions_from_form(request.form),
            password=password,
            visible_farms=visible_farms_from_form(request.form),
            blue_alert_tiles=bool(request.form.get("blue_alert_tiles")),
        )
        actor = current_user()
        if actor and actor.id == updated.id:
            session["user_email"] = updated.email
        flash("User updated.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    except Exception as exc:
        logger.exception("Update user failed")
        flash(f"Could not update user: {exc}", "error")
    return redirect(url_for("users_admin"))


@app.route("/users/<int:user_id>/delete", methods=["POST"])
@admin_required
def users_delete(user_id: int):
    actor = current_user()
    try:
        delete_user(user_id, acting_user_id=actor.id if actor else None)
        flash("User deleted.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    except Exception as exc:
        logger.exception("Delete user failed")
        flash(f"Could not delete user: {exc}", "error")
    return redirect(url_for("users_admin"))


@app.route("/parlours")
@permission_required("perm_parlours")
def parlours():
    return redirect(url_for("milking_efficiency"))


@app.route("/parlours/milking-efficiency")
@permission_required("perm_parlours")
def milking_efficiency():
    farm_code = (request.args.get("farm") or "ALH").upper()
    if farm_code not in {farm.code for farm in FARMS}:
        farm_code = "ALH"
    shift_id = request.args.get("shift") or "Morning"
    if shift_id not in {item["id"] for item in SHIFT_OPTIONS}:
        shift_id = "Morning"

    sync_status = get_manual_sync_status()
    if not sync_status.get("running"):
        finished = consume_manual_sync_result()
        if finished and finished.get("error"):
            flash(f"Last parlour import failed: {finished['error']}", "error")
        elif finished and finished.get("summary"):
            flash(finished["summary"], "success")

    return render_template(
        "milking_efficiency.html",
        shift_options=SHIFT_OPTIONS,
        import_day_options=IMPORT_DAY_OPTIONS,
        selected_farm=farm_code,
        selected_shift=shift_id,
        manual_sync_status=sync_status,
        **_page_context(active_nav="milking_efficiency"),
    )


@app.route("/parlours/milking-efficiency/summary")
def milking_efficiency_summary():
    user = current_user()
    if user is None:
        return jsonify({"error": "Authentication required."}), 401
    if not user_has_permission(user, "perm_parlours"):
        return jsonify({"error": "Permission denied."}), 403

    farm_code = (request.args.get("farm") or "ALH").upper()
    if farm_code not in {farm.code for farm in FARMS}:
        farm_code = "ALH"
    return jsonify(build_farm_summaries(farm_code=farm_code))


@app.route("/parlours/milking-efficiency/pens")
def milking_efficiency_pens():
    user = current_user()
    if user is None:
        return jsonify({"error": "Authentication required."}), 401
    if not user_has_permission(user, "perm_parlours"):
        return jsonify({"error": "Permission denied."}), 403

    farm_code = (request.args.get("farm") or "ALH").upper()
    if farm_code not in {farm.code for farm in FARMS}:
        farm_code = "ALH"
    shift_id = request.args.get("shift") or "Morning"
    if shift_id not in {item["id"] for item in SHIFT_OPTIONS}:
        shift_id = "Morning"

    date_raw = (request.args.get("date") or "").strip()
    try:
        milking_date = datetime.strptime(date_raw, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400

    return jsonify(
        build_pen_breakdown(
            farm_code=farm_code,
            shift_id=shift_id,
            milking_date=milking_date,
        )
    )


@app.route("/parlours/milking-efficiency/trend")
def milking_efficiency_trend():
    user = current_user()
    if user is None:
        return jsonify({"error": "Authentication required."}), 401
    if not user_has_permission(user, "perm_parlours"):
        return jsonify({"error": "Permission denied."}), 403

    farm_code = (request.args.get("farm") or "ALH").upper()
    if farm_code not in {farm.code for farm in FARMS}:
        farm_code = "ALH"

    metric_key = (request.args.get("metric") or "").strip()
    if metric_key not in METRIC_BY_KEY:
        return jsonify({"error": "Unknown metric."}), 400

    try:
        days = int(request.args.get("days") or TREND_DAY_COUNT)
    except ValueError:
        days = TREND_DAY_COUNT

    pen = (request.args.get("pen") or "").strip() or None

    return jsonify(
        build_metric_trend(
            farm_code=farm_code,
            metric_key=metric_key,
            days=days,
            pen=pen,
        )
    )


def _parlour_json_user():
    user = current_user()
    if user is None:
        return None, (jsonify({"error": "Authentication required."}), 401)
    if not user_has_permission(user, "perm_parlours"):
        return None, (jsonify({"error": "Permission denied."}), 403)
    return user, None


def _parse_iso_date_arg(name: str):
    raw = (request.args.get(name) or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return False


@app.route("/parlours/stall-issues")
@permission_required("perm_parlours")
def stall_issues():
    return render_template(
        "parlour/stall_issues.html",
        **_page_context(active_nav="stall_issues"),
    )


@app.route("/parlours/api/status")
def parlour_api_status():
    user, error = _parlour_json_user()
    if error:
        return error
    farm_code = (request.args.get("farm") or "").upper() or None
    if farm_code and farm_code not in {farm.code for farm in FARMS}:
        farm_code = None
    latest = latest_milking_date(farm_code)
    return jsonify({"latest_milking_date": latest.isoformat() if latest else None})


@app.route("/parlours/api/stall-issues")
def parlour_api_stall_issues():
    user, error = _parlour_json_user()
    if error:
        return error
    farm_code = (request.args.get("farm") or "ALH").upper()
    date_from = _parse_iso_date_arg("date_from")
    date_to = _parse_iso_date_arg("date_to")
    if date_from is False or date_to is False:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    try:
        return jsonify(list_stall_issues(farm=farm_code, date_from=date_from, date_to=date_to))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/parlours/api/stall-issues/detail")
def parlour_api_stall_issues_detail():
    user, error = _parlour_json_user()
    if error:
        return error
    farm_code = (request.args.get("farm") or "ALH").upper()
    raw_point = (request.args.get("milking_point") or "").strip()
    if not raw_point:
        return jsonify({"error": "milking_point is required."}), 400
    try:
        milking_point = int(raw_point)
    except ValueError:
        milking_point = raw_point
    date_from = _parse_iso_date_arg("date_from")
    date_to = _parse_iso_date_arg("date_to")
    if date_from is False or date_to is False:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    try:
        return jsonify(
            list_stall_metric_history(
                farm=farm_code,
                milking_point=milking_point,
                date_from=date_from,
                date_to=date_to,
            )
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/parlours/scatter-graphs")
@permission_required("perm_parlours")
def scatter_graphs():
    return render_template(
        "parlour/scatter.html",
        **_page_context(active_nav="scatter_graphs"),
    )


@app.route("/parlours/efficiency")
@permission_required("perm_parlours")
def parlour_efficiency():
    return render_template(
        "parlour/efficiency.html",
        **_page_context(active_nav="parlour_efficiency"),
    )


@app.route("/parlours/api/scatter/metrics")
def parlour_api_scatter_metrics():
    user, error = _parlour_json_user()
    if error:
        return error
    return jsonify({"metrics": list_scatter_metrics()})


@app.route("/parlours/api/scatter/bounds")
def parlour_api_scatter_bounds():
    user, error = _parlour_json_user()
    if error:
        return error
    farm_code = (request.args.get("farm") or "").upper() or None
    if farm_code and farm_code not in {farm.code for farm in FARMS}:
        farm_code = None
    return jsonify(scatter_date_bounds(farm_code))


@app.route("/parlours/api/scatter")
def parlour_api_scatter():
    user, error = _parlour_json_user()
    if error:
        return error
    farm_code = (request.args.get("farm") or "ALH").upper()
    date_from = _parse_iso_date_arg("date_from")
    date_to = _parse_iso_date_arg("date_to")
    if date_from is False or date_to is False:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    metric = (request.args.get("metric") or "yield_l").strip()
    shifts = parse_shift_list(request.args.get("shifts"))
    try:
        if metric == ATTACHMENT_METRIC_KEY:
            return jsonify(
                list_attachment_time_bins(
                    farm=farm_code,
                    date_from=date_from,
                    date_to=date_to,
                    shifts=shifts,
                )
            )
        if metric in LAG_PHASE_XY_METRIC_KEYS:
            return jsonify(
                list_lag_phase_xy_points(
                    farm=farm_code,
                    metric=metric,
                    date_from=date_from,
                    date_to=date_to,
                    shifts=shifts,
                )
            )
        if metric not in SCATTER_METRIC_KEYS:
            allowed = ", ".join(
                sorted({*SCATTER_METRIC_KEYS, ATTACHMENT_METRIC_KEY, *LAG_PHASE_XY_METRIC_KEYS})
            )
            return jsonify({"error": f"metric must be one of: {allowed}"}), 400
        return jsonify(
            list_scatter_points(
                farm=farm_code,
                metric=metric,
                date_from=date_from,
                date_to=date_to,
                shifts=shifts,
            )
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/parlours/api/efficiency/bounds")
def parlour_api_efficiency_bounds():
    user, error = _parlour_json_user()
    if error:
        return error
    farm_code = (request.args.get("farm") or "").upper() or None
    if farm_code and farm_code not in {farm.code for farm in FARMS}:
        farm_code = None
    return jsonify(rotation_date_bounds(farm_code))


@app.route("/parlours/api/efficiency")
def parlour_api_efficiency():
    user, error = _parlour_json_user()
    if error:
        return error
    farm_code = (request.args.get("farm") or "ALH").upper()
    date_from = _parse_iso_date_arg("date_from")
    date_to = _parse_iso_date_arg("date_to")
    if date_from is False or date_to is False:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    shifts = parse_shift_list(request.args.get("shifts"))
    try:
        ma_window = int(request.args.get("ma_window") or DEFAULT_MA_WINDOW)
    except ValueError:
        ma_window = DEFAULT_MA_WINDOW
    try:
        return jsonify(
            list_rotation_series(
                farm=farm_code,
                date_from=date_from,
                date_to=date_to,
                shifts=shifts,
                ma_window=ma_window,
            )
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/milk-quality")
@permission_required("perm_milk_quality")
def milk_quality():
    return redirect(url_for("milk_quality_collections"))


def _milk_quality_json_user():
    user = current_user()
    if user is None:
        return None, (jsonify({"error": "Authentication required."}), 401)
    if not user_has_permission(user, "perm_milk_quality"):
        return None, (jsonify({"error": "Permission denied."}), 403)
    return user, None


def _milk_quality_farms_arg():
    values = request.args.getlist("farm")
    if not values:
        raw = (request.args.get("farms") or "").strip()
        if raw:
            values = [part.strip() for part in raw.split(",") if part.strip()]
    return values or None


@app.route("/milk-quality/collections")
@permission_required("perm_milk_quality")
def milk_quality_collections():
    user = current_user()
    status = nml_status()
    return render_template(
        "milk_quality/collections.html",
        farm_chart_colors=FARM_CHART_COLORS,
        nml_lookback_days=NML_LOOKBACK_DAYS,
        can_import_nml=True,
        nml_earliest=status.get("earliest_sample_date") or "",
        nml_latest=status.get("latest_sample_date") or "",
        **_page_context(active_nav="milk_quality_collections"),
    )


@app.route("/milk-quality/collections/alh-reconcile")
@permission_required("perm_milk_quality")
def milk_quality_alh_reconcile():
    from services.alh_reconcile import reconcile_page

    report = reconcile_page(request.args.getlist("month"))
    return render_template(
        "milk_quality/alh_reconcile.html",
        report=report,
        **_page_context(active_nav="milk_quality_alh_reconcile"),
    )


@app.route("/milk-quality/collections/payments")
@permission_required("perm_milk_quality")
def milk_quality_payments():
    return render_template(
        "milk_quality/payments.html",
        **_page_context(active_nav="milk_quality_payments"),
    )


@app.route("/milk-quality/api/payments")
def milk_quality_api_payments():
    user, error = _milk_quality_json_user()
    if error:
        return error
    date_from = _parse_iso_date_arg("date_from")
    date_to = _parse_iso_date_arg("date_to")
    if date_from is False or date_to is False:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    from services.nml_payments import list_payment_loads

    return jsonify(
        list_payment_loads(
            farms=_milk_quality_farms_arg(),
            date_from=date_from,
            date_to=date_to,
        )
    )


@app.route("/milk-quality/milk-per-cow")
@permission_required("perm_milk_quality")
def milk_quality_milk_per_cow():
    return render_template(
        "milk_quality/milk_per_cow.html",
        **_page_context(active_nav="milk_quality_milk_per_cow"),
    )


@app.route("/milk-quality/statements")
@permission_required("perm_milk_quality")
def milk_quality_statements():
    return render_template(
        "milk_quality/statements.html",
        **_page_context(active_nav="milk_quality_statements"),
    )


@app.route("/milk-quality/api/results")
def milk_quality_api_results():
    user, error = _milk_quality_json_user()
    if error:
        return error
    date_from = _parse_iso_date_arg("date_from")
    date_to = _parse_iso_date_arg("date_to")
    if date_from is False or date_to is False:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    return jsonify(
        list_nml_results(farms=_milk_quality_farms_arg(), date_from=date_from, date_to=date_to)
    )


@app.route("/milk-quality/api/results/export.csv")
def milk_quality_api_results_csv():
    user, error = _milk_quality_json_user()
    if error:
        return error
    date_from = _parse_iso_date_arg("date_from")
    date_to = _parse_iso_date_arg("date_to")
    if date_from is False or date_to is False:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    payload = list_nml_results(
        farms=_milk_quality_farms_arg(), date_from=date_from, date_to=date_to
    )
    return Response(
        build_nml_results_csv(payload["rows"]),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="nml_milk_results.csv"'},
    )


@app.route("/milk-quality/api/results/export.xlsx")
def milk_quality_api_results_xlsx():
    user, error = _milk_quality_json_user()
    if error:
        return error
    date_from = _parse_iso_date_arg("date_from")
    date_to = _parse_iso_date_arg("date_to")
    if date_from is False or date_to is False:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    payload = list_nml_results(
        farms=_milk_quality_farms_arg(), date_from=date_from, date_to=date_to
    )
    return Response(
        build_nml_results_xlsx(payload["rows"]),
        mimetype=XLSX_CONTENT_TYPE,
        headers={"Content-Disposition": 'attachment; filename="nml_milk_results.xlsx"'},
    )


@app.route("/milk-quality/api/status")
def milk_quality_api_status():
    user, error = _milk_quality_json_user()
    if error:
        return error
    return jsonify(nml_status())


@app.route("/milk-quality/api/production-summary")
def milk_quality_api_production_summary():
    user, error = _milk_quality_json_user()
    if error:
        return error
    with get_session() as session:
        payload = stored_production_summary(session)
    payload["issues"] = filter_issues_for_user(user, payload.get("issues"))
    return jsonify(payload)


@app.route("/milk-quality/api/cows-in-milk")
def milk_quality_api_cows_in_milk():
    user, error = _milk_quality_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(stored_cows_in_milk(session))


@app.route("/milk-quality/api/statements")
def milk_quality_api_statements():
    user, error = _milk_quality_json_user()
    if error:
        return error
    fiscal_raw = (request.args.get("fiscal_year") or "").strip()
    fiscal_year = None
    if fiscal_raw:
        try:
            fiscal_year = int(fiscal_raw)
        except ValueError:
            return jsonify({"error": "Invalid fiscal_year."}), 400
    return jsonify(list_nml_statements(fiscal_year=fiscal_year, farms=_milk_quality_farms_arg()))


@app.route("/milk-quality/api/milk-per-cow")
def milk_quality_api_milk_per_cow():
    user, error = _milk_quality_json_user()
    if error:
        return error
    date_from = _parse_iso_date_arg("date_from")
    date_to = _parse_iso_date_arg("date_to")
    if date_from is False or date_to is False:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    return jsonify(
        list_milk_per_cow(
            farms=_milk_quality_farms_arg(),
            date_from=date_from,
            date_to=date_to,
        )
    )


@app.route("/milk-quality/api/import/status")
def milk_quality_api_import_status():
    user, error = _milk_quality_json_user()
    if error:
        return error
    return jsonify(get_nml_import_status())


@app.route("/milk-quality/api/import", methods=["POST"])
def milk_quality_api_import():
    user, error = _milk_quality_json_user()
    if error:
        return error
    if not user_has_permission(user, "perm_milk_quality"):
        return jsonify({"error": "Permission denied."}), 403
    days_raw = (request.args.get("days") or "").strip()
    days = None
    if days_raw:
        try:
            days = int(days_raw)
        except ValueError:
            return jsonify({"error": "days must be a whole number."}), 400
        if days < 1:
            return jsonify({"error": "days must be at least 1."}), 400
        if days > 400:
            return jsonify({"error": "days must be 400 or fewer."}), 400
    force = (request.args.get("force") or "").strip().lower() in {"1", "true", "yes"}
    started, message = start_nml_import_job(days=days, force=force)
    if not started:
        return jsonify({"error": message}), 400
    return jsonify({"status": "started", "message": message})


@app.route("/milk-quality/api/collections/muller/portal/status")
def milk_quality_api_muller_portal_status():
    _user, error = _milk_quality_json_user()
    if error:
        return error
    return jsonify(get_muller_portal_status())


@app.route("/milk-quality/api/collections/muller/portal", methods=["POST"])
def milk_quality_api_muller_portal():
    _user, error = _milk_quality_json_user()
    if error:
        return error
    started, message, status = start_muller_portal_import()
    if not started:
        return jsonify({"error": message}), 400
    return jsonify({"status": status, "message": message})


@app.route("/milk-quality/api/collections/muller", methods=["POST"])
def milk_quality_api_muller_upload():
    _user, error = _milk_quality_json_user()
    if error:
        return error
    uploads = request.files.getlist("files")
    payloads: list[tuple[str, bytes]] = []
    for upload in uploads:
        filename = upload.filename or ""
        content = upload.read()
        if not content:
            continue
        if len(content) > 8 * 1024 * 1024:
            return jsonify({"error": f"{filename or 'File'} is larger than 8 MB."}), 400
        payloads.append((filename, content))
    if not payloads:
        return jsonify({"error": "Choose at least one Müller CSV."}), 400
    try:
        return jsonify(import_muller_uploads(payloads))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Müller import failed")
        return jsonify({"error": f"Müller import failed: {exc}"}), 500


@app.route("/milk-quality/api/collections/manual")
def milk_quality_api_manual_get():
    user, error = _milk_quality_json_user()
    if error:
        return error
    farm = (request.args.get("farm") or "").strip()
    sample_date = _parse_iso_date_arg("date")
    if not farm:
        return jsonify({"error": "farm is required."}), 400
    if not sample_date:
        return jsonify({"error": "date is required (YYYY-MM-DD)."}), 400
    if sample_date is False:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    try:
        return jsonify(get_collection_day(farm=farm, sample_date=sample_date))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/milk-quality/api/collections", methods=["POST"])
def milk_quality_api_collections_save():
    user, error = _milk_quality_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    farm = (payload.get("farm") or "").strip()
    raw_date = (payload.get("date") or payload.get("sample_date") or "").strip()
    try:
        sample_date = datetime.strptime(raw_date, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    loads = payload.get("loads") or []
    if not isinstance(loads, list):
        return jsonify({"error": "loads must be a list."}), 400
    meters = payload.get("meters")
    if meters is not None and not isinstance(meters, dict):
        return jsonify({"error": "meters must be an object."}), 400
    try:
        entry_id = clean_entry_id(payload.get("entry_id"))
        return jsonify(
            save_collection_day(
                farm=farm,
                sample_date=sample_date,
                loads=loads,
                meters=meters,
                allow_duplicate=bool(payload.get("allow_duplicate")),
                entry_id=entry_id,
            )
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        app.logger.exception("Milk collection save failed")
        return jsonify(
            {"error": "The server could not save the collection. Nothing was saved. Press Save to try again."}
        ), 500


@app.route("/milk-quality/api/collections/repair", methods=["POST"])
def milk_quality_api_collections_repair():
    user, error = _milk_quality_json_user()
    if error:
        return error
    return jsonify(repair_split_collections())


@app.route("/milk-quality/api/collections/match", methods=["POST"])
def milk_quality_api_collections_match():
    user, error = _milk_quality_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    raw_ids = payload.get("ids") or []
    if not isinstance(raw_ids, list):
        return jsonify({"error": "ids must be a list."}), 400
    try:
        return jsonify(match_collection_rows(raw_ids))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/milk-quality/api/collections/unmatch", methods=["POST"])
def milk_quality_api_collections_unmatch():
    user, error = _milk_quality_json_user()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    raw_ids = payload.get("ids") or []
    if not isinstance(raw_ids, list):
        return jsonify({"error": "ids must be a list."}), 400
    try:
        return jsonify(unmatch_collection_rows(raw_ids))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/milk-quality/api/collections/<int:row_id>", methods=["PATCH", "POST", "DELETE"])
def milk_quality_api_collections_update(row_id: int):
    user, error = _milk_quality_json_user()
    if error:
        return error
    if request.method == "DELETE":
        try:
            return jsonify(delete_collection_load(row_id))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    payload = request.get_json(silent=True) or {}
    raw_date = (payload.get("date") or payload.get("sample_date") or "").strip()
    try:
        sample_date = datetime.strptime(raw_date, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400
    try:
        return jsonify(
            update_collection_load(
                row_id,
                sample_date=sample_date,
                litres_load=payload.get("litres_load", payload.get("volume_litres")),
                temp_c=payload.get("temp_c"),
                sample_id=payload.get("sample_id"),
                load_number=payload.get("load_number"),
                allow_duplicate=bool(payload.get("allow_duplicate")),
            )
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/stock-inventory")
@permission_required("perm_stock")
def stock_inventory():
    return redirect(url_for("stock_accruals"))


def _stock_json_user():
    user = current_user()
    if user is None:
        return None, (jsonify({"error": "Authentication required."}), 401)
    if not user_has_permission(user, "perm_stock"):
        return None, (jsonify({"error": "Permission denied."}), 403)
    return user, None


def _render_stock_page(slug: str, **extra):
    status = get_herd_import_status()
    if not status.get("running"):
        finished = consume_herd_import_result()
        if finished and finished.get("error"):
            flash(f"Last herd import failed: {finished['error']}", "error")
        elif finished and finished.get("summary"):
            flash(finished["summary"], "success")

    page = STOCK_PAGES[slug]
    return render_template(
        page["template"],
        **_page_context(active_nav=page["nav"]),
        **stock_template_extras(),
        **extra,
    )


@app.route("/stock-inventory/stock-accruals")
@permission_required("perm_stock")
def stock_accruals():
    return _render_stock_page("stock-accruals")


@app.route("/stock-inventory/duplicate-animals")
@permission_required("perm_stock")
def stock_duplicate_animals():
    with get_session() as session:
        report = get_duplicate_animals_report(session)
    return _render_stock_page("duplicate-animals", duplicate_report=report)


@app.route("/stock-inventory/heifer-inventory")
@permission_required("perm_stock")
def stock_heifer_inventory():
    return _render_stock_page("heifer-inventory")


@app.route("/stock-inventory/beef-inventory")
@permission_required("perm_stock")
def stock_beef_inventory():
    return _render_stock_page("beef-inventory")


@app.route("/stock-inventory/calves-due")
@permission_required("perm_stock")
def stock_calves_due():
    return _render_stock_page("calves-due")


@app.route("/stock-inventory/heifers-due")
@permission_required("perm_stock")
def stock_heifers_due():
    return _render_stock_page("heifers-due")


def _genetics_json_user():
    user = current_user()
    if user is None:
        return None, (jsonify({"error": "Authentication required."}), 401)
    if not user_has_permission(user, "perm_genetics"):
        return None, (jsonify({"error": "Permission denied."}), 403)
    return user, None


def _save_genetics_colours(key: str):
    """Store one shared colour palette and return the rules every browser should paint."""
    _user, error = _genetics_json_user()
    if error:
        return error
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Colour settings must be a JSON object."}), 400
    with get_session() as session:
        rules = save_colour_rules(session, key, body)
    return jsonify({"colour_rules": rules})


def _column_body():
    _user, error = _genetics_json_user()
    if error:
        return None, error
    body = request.get_json(silent=True)
    if not isinstance(body, list):
        return None, (jsonify({"error": "Column settings must be a JSON list."}), 400)
    return body, None


def _save_genetics_columns(key: str):
    """Store one shared column set and return the keys every browser should show."""
    body, error = _column_body()
    if error:
        return error
    with get_session() as session:
        keys = save_column_keys(session, key, body)
    return jsonify({"column_keys": keys})


def _claim_genetics_columns(key: str):
    """Save a browser's old columns only when the server has no set yet."""
    body, error = _column_body()
    if error:
        return error
    with get_session() as session:
        keys = claim_column_keys(session, key, body)
    return jsonify({"column_keys": keys})


@app.route("/genetics")
@permission_required("perm_genetics")
def genetics():
    return redirect(url_for("genetics_genomic_progress"))


@app.route("/genetics/genomic-progress")
@permission_required("perm_genetics")
def genetics_genomic_progress():
    status = get_herd_import_status()
    if not status.get("running"):
        finished = consume_herd_import_result()
        if finished and finished.get("error"):
            flash(f"Last herd import failed: {finished['error']}", "error")
        elif finished and finished.get("summary"):
            flash(finished["summary"], "success")

    return render_template(
        "genetics/genomic_progress.html",
        **_page_context(active_nav="genetics_genomic_progress"),
        **genetics_template_extras(),
    )


@app.route("/genetics/api/genomic-progress/traits")
def genetics_api_traits():
    user, error = _genetics_json_user()
    if error:
        return error
    return jsonify({"traits": list_traits()})


@app.route("/genetics/api/genomic-progress")
def genetics_api_progress():
    user, error = _genetics_json_user()
    if error:
        return error
    trait = (request.args.get("trait") or DEFAULT_Y_TRAIT).strip()
    farms = request.args.getlist("farm") or None
    herd = request.args.get("herd")
    try:
        with get_session() as session:
            return jsonify(build_genomic_progress(session, trait=trait, farms=farms, herd=herd))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/genetics/api/genomic-scatter")
def genetics_api_scatter():
    user, error = _genetics_json_user()
    if error:
        return error
    x_trait = (request.args.get("x_trait") or DEFAULT_X_TRAIT).strip()
    y_trait = (request.args.get("y_trait") or DEFAULT_Y_TRAIT).strip()
    farms = request.args.getlist("farm") or None
    herd = request.args.get("herd")
    try:
        with get_session() as session:
            return jsonify(
                build_genomic_scatter(
                    session,
                    x_trait=x_trait,
                    y_trait=y_trait,
                    farms=farms,
                    herd=herd,
                )
            )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/genetics/bull-search")
@permission_required("perm_genetics")
def genetics_bull_search():
    return render_template(
        "genetics/bull_search.html",
        **_page_context(active_nav="genetics_bull_search", page_heading="Bull Search"),
    )


@app.route("/genetics/api/bull-search")
def genetics_api_bull_search():
    user, error = _genetics_json_user()
    if error:
        return error
    try:
        with get_session() as session:
            return jsonify(ensure_imported(session))
    except AhdbBullsError as exc:
        with get_session() as session:
            existing = list_bulls(session)
        if existing["count"]:
            existing["warning"] = str(exc)
            return jsonify(existing)
        return jsonify({"error": str(exc)}), 502


@app.route("/genetics/api/bull-search/refresh", methods=["POST"])
def genetics_api_bull_search_refresh():
    user, error = _genetics_json_user()
    if error:
        return error
    try:
        with get_session() as session:
            return jsonify(refresh_bulls(session))
    except AhdbBullsError as exc:
        return jsonify({"error": str(exc)}), 502


@app.route("/genetics/api/bull-search/current-bulls", methods=["PUT"])
def genetics_api_bull_current_bulls():
    _user, error = _genetics_json_user()
    if error:
        return error
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Current bulls must be a JSON object."}), 400
    add = body.get("add") or []
    remove = body.get("remove") or []
    if not isinstance(add, list) or not isinstance(remove, list):
        return jsonify({"error": "Add and remove must be lists of herd book numbers."}), 400
    with get_session() as session:
        update_current_bulls(session, add, remove)
        return jsonify(list_bulls(session))


@app.route("/genetics/api/bull-search/upload", methods=["POST"])
def genetics_api_bull_search_upload():
    _user, error = _genetics_json_user()
    if error:
        return error
    upload = request.files.get("file")
    if upload is None or not (upload.filename or "").strip():
        return jsonify({"error": "Choose a bull file."}), 400
    try:
        with get_session() as session:
            summary = import_bull_workbook(session, upload.read(), upload.filename)
            payload = list_bulls(session)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    payload["imported"] = summary
    return jsonify(payload)


@app.route("/genetics/api/bull-search/index-settings", methods=["PUT"])
def genetics_api_bull_index_settings():
    user, error = _genetics_json_user()
    if error:
        return error
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Index settings must be a JSON object."}), 400
    with get_session() as session:
        save_index_settings(session, body)
        return jsonify(list_bulls(session))


@app.route("/genetics/api/bull-search/colours", methods=["PUT"])
def genetics_api_bull_colours():
    return _save_genetics_colours(BULL_COLOURS_KEY)


@app.route("/genetics/api/bull-search/columns", methods=["PUT"])
def genetics_api_bull_columns():
    return _save_genetics_columns(BULL_COLUMNS_KEY)


@app.route("/genetics/api/bull-search/columns", methods=["POST"])
def genetics_api_bull_columns_claim():
    return _claim_genetics_columns(BULL_COLUMNS_KEY)


@app.route("/genetics/females")
@permission_required("perm_genetics")
def genetics_females():
    return render_template(
        "genetics/females.html",
        **_page_context(
            active_nav="genetics_females",
            page_heading="Females",
            about_text=(
                "Upload the Thomassons results file when a new one arrives. "
                "On Flush shows a green tick when the heifer has an upcoming flush. "
                "Use Columns to choose the other traits and their order. "
                "Flush Heifers shows the saved heifer list. Add to Flush Heifers keeps ticked heifers on that list. "
                "On the Flush Heifers list, Set Up Flush asks for a date and puts one card on Upcoming flushes for each ticked heifer."
            ),
            page_config={
                "mode": "females",
                "apiUrl": url_for("genetics_api_females"),
                "uploadUrl": url_for("genetics_api_females_import"),
                "canUpload": True,
                "columnsUrl": url_for("genetics_api_female_columns"),
                "coloursUrl": url_for("genetics_api_female_colours"),
                "flushHeifersUrl": url_for("genetics_api_female_flush_heifers"),
                "setupFlushUrl": url_for("genetics_api_female_setup_flush"),
                "flushesUrl": url_for("genetics_flushes"),
                "proofUrl": url_for("genetics_animal_proof", kind="female", animal_id="__ID__"),
                "noun": {"one": "female", "many": "females"},
            },
        ),
    )


@app.route("/genetics/embryo-calves")
@permission_required("perm_genetics")
def genetics_embryo_calves():
    return render_template(
        "genetics/females.html",
        **_page_context(
            active_nav="genetics_embryo_calves",
            page_heading="Embryo Calves",
            about_text=(
                "Heifer calves from an implant whose visual ID or eartag matches the uploaded results. "
                "Recipient, dam, due date, and flush sire stay on the table. "
                "Farm is the DairyComp herd, or LEFT when the calf is not in the current inventory."
            ),
            page_config={
                "mode": "embryo",
                "apiUrl": url_for("genetics_api_embryo_calves"),
                "canUpload": False,
                "columnsUrl": url_for("genetics_api_female_columns"),
                "coloursUrl": url_for("genetics_api_female_colours"),
                "proofUrl": url_for("genetics_animal_proof", kind="female", animal_id="__ID__"),
                "noun": {"one": "embryo calf", "many": "embryo calves"},
            },
        ),
    )


_PROOF_BACK = {
    "bull-search": ("genetics_bull_search", "Bull search"),
    "females": ("genetics_females", "Females"),
    "embryo-calves": ("genetics_embryo_calves", "Embryo calves"),
}


def _proof_back(kind: str, source: str) -> tuple[str, str, str]:
    """Nav id, back href, and back label for the proof page."""
    if source == "flushes":
        return "genetics_flushes", url_for("genetics_flushes"), "Upcoming flushes"
    if source == "flush-day":
        batch_id = request.args.get("batch", type=int)
        if batch_id and batch_id > 0:
            return (
                "genetics_flushes",
                url_for("genetics_flush_day", batch_id=batch_id),
                "Flush day",
            )
        return "genetics_flushes", url_for("genetics_flushes"), "Upcoming flushes"
    endpoint, label = _PROOF_BACK.get(
        source,
        ("genetics_bull_search", "Bull search")
        if kind == "bull"
        else ("genetics_females", "Females"),
    )
    return endpoint, url_for(endpoint), label


@app.route("/genetics/proof/<kind>/<animal_id>")
@permission_required("perm_genetics")
def genetics_animal_proof(kind: str, animal_id: str):
    if kind not in {"bull", "female"}:
        abort(404)
    source = (request.args.get("from") or "").strip()
    active_nav, back_href, back_label = _proof_back(kind, source)
    with get_session() as session:
        proof = load_animal_proof(session, kind, animal_id)
    if proof is None:
        abort(404)
    return render_template(
        "genetics/animal_proof.html",
        **_page_context(active_nav=active_nav, page_heading=proof["title"]),
        proof=proof,
        back_href=back_href,
        back_label=back_label,
    )


@app.route("/genetics/api/females/import", methods=["POST"])
def genetics_api_females_import():
    _user, error = _genetics_json_user()
    if error:
        return error
    upload = request.files.get("file")
    if upload is None or not (upload.filename or "").strip():
        return jsonify({"error": "Choose a results file."}), 400
    try:
        with get_session() as session:
            summary = import_female_results_workbook(session, upload.read(), upload.filename)
            payload = list_females(session)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    payload["imported"] = summary
    return jsonify(payload)


@app.route("/genetics/api/females")
def genetics_api_females():
    _user, error = _genetics_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(list_females(session))


@app.route("/genetics/api/embryo-calves")
def genetics_api_embryo_calves():
    _user, error = _genetics_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(list_females(session, embryo_only=True))


@app.route("/genetics/api/females/colours", methods=["PUT"])
def genetics_api_female_colours():
    return _save_genetics_colours(FEMALE_COLOURS_KEY)


@app.route("/genetics/api/females/columns", methods=["PUT"])
def genetics_api_female_columns():
    return _save_genetics_columns(FEMALE_COLUMNS_KEY)


@app.route("/genetics/api/females/columns", methods=["POST"])
def genetics_api_female_columns_claim():
    return _claim_genetics_columns(FEMALE_COLUMNS_KEY)


@app.route("/genetics/api/females/flush-heifers", methods=["PUT"])
def genetics_api_female_flush_heifers():
    _user, error = _genetics_json_user()
    if error:
        return error
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Flush heifers must be a JSON object."}), 400
    add = body.get("add") or []
    remove = body.get("remove") or []
    if not isinstance(add, list) or not isinstance(remove, list):
        return jsonify({"error": "Add and remove must be lists of herd book numbers."}), 400
    with get_session() as session:
        update_flush_heifers(session, add, remove)
        return jsonify(list_females(session))


@app.route("/genetics/api/females/setup-flush", methods=["POST"])
def genetics_api_female_setup_flush():
    _user, error = _genetics_json_user()
    if error:
        return error
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Set up flush must be a JSON object."}), 400
    hbns = body.get("hbns") or []
    if not isinstance(hbns, list):
        return jsonify({"error": "Heifers must be a list of herd book numbers."}), 400
    try:
        with get_session() as session:
            created = create_flush_cards(session, hbns, body.get("flush_date"))
            payload = list_females(session)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    payload["created"] = created
    payload["flushes_url"] = url_for("genetics_flushes")
    return jsonify(payload)


@app.route("/genetics/api/bull-search/index-settings/reset", methods=["POST"])
def genetics_api_bull_index_reset():
    user, error = _genetics_json_user()
    if error:
        return error
    with get_session() as session:
        reset_index_settings(session)
        return jsonify(list_bulls(session))


def _embryo_action(action, success: str):
    """Run an embryo form action. Return a flash message, or None when it failed."""
    try:
        with get_session() as session:
            notice = action(session)
        if isinstance(notice, str) and notice.strip():
            return notice.strip()
        return success
    except ValueError as exc:
        flash(str(exc), "error")
        return None


@app.route("/genetics/flushes", methods=["GET", "POST"])
@permission_required("perm_genetics")
def genetics_flushes():
    if request.method == "POST":
        message = _embryo_action(lambda session: create_flush(session, request.form), "Flush added.")
        if message:
            flash(message, "success")
        return redirect(url_for("genetics_flushes"))
    with get_session() as session:
        planned, recorded = list_flushes(session)
        current_bulls = current_bull_choices(session)
    return render_template(
        "genetics/flushes.html",
        **_page_context(active_nav="genetics_flushes", page_heading="Upcoming flushes"),
        planned=planned,
        recorded=recorded,
        current_bulls=current_bulls,
        today=datetime.now().date().isoformat(),
    )


@app.route("/genetics/flushes/<int:batch_id>", methods=["GET", "POST"])
@permission_required("perm_genetics")
def genetics_flush_day(batch_id: int):
    action = (request.form.get("action") or "").strip()
    if request.method == "POST":
        reopen = False
        if action == "plan":
            message = _embryo_action(
                lambda session: update_flush_plan(session, batch_id, request.form),
                "Flush updated.",
            )
        elif action == "counts":
            message = _embryo_action(
                lambda session: save_flush_counts(session, batch_id, request.form),
                "Embryo counts saved.",
            )
        elif action == "recipient":
            message = _embryo_action(
                lambda session: add_fresh_recipient(session, batch_id, request.form),
                "Recipient added.",
            )
            reopen = True
        elif action == "freeze":
            message = _embryo_action(
                lambda session: save_frozen_counts(session, batch_id, request.form),
                "Frozen embryos saved.",
            )
        elif action == "remove_recipient":
            message = _embryo_action(
                lambda session: delete_implant(session, int(request.form.get("implant_id") or 0)),
                "Recipient removed.",
            )
        elif action == "delete":
            message = _embryo_action(lambda session: delete_batch(session, batch_id), "Flush removed.")
            if message:
                flash(message, "success")
                return redirect(url_for("genetics_flushes"))
        else:
            message = None
            flash("That action is not available.", "error")
        if message:
            flash(message, "success")
        target = url_for("genetics_flush_day", batch_id=batch_id)
        if reopen:
            from urllib.parse import quote

            recipient_id = (request.form.get("recipient_id") or "").strip()
            target = f"{target}?add=1"
            if message is None and recipient_id:
                target = f"{target}&recipient={quote(recipient_id)}"
        return redirect(target)
    try:
        with get_session() as session:
            flush = get_flush(session, batch_id, link_dam=True)
            current_bulls = current_bull_choices(session)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("genetics_flushes"))
    return render_template(
        "genetics/flush_day.html",
        **_page_context(active_nav="genetics_flushes", page_heading="Flush day"),
        flush=flush,
        current_bulls=current_bulls,
        add_recipient=request.args.get("add") == "1",
        edit_open=request.args.get("edit") == "1",
        recipient_prefill=request.args.get("recipient") or "",
    )


@app.route("/genetics/api/recipient-day")
def genetics_api_recipient_day():
    _user, error = _genetics_json_user()
    if error:
        return error
    batch_id = request.args.get("batch_id", type=int) or 0
    recipient_id = request.args.get("recipient_id") or ""
    try:
        with get_session() as session:
            flush = get_flush(session, batch_id)
            on_date = datetime.fromisoformat(flush["event_date"]).date() if flush["event_date"] else None
            message = recipient_reuse_message(session, recipient_id, on_date=on_date)
            inventory = recipient_inventory_status(session, recipient_id)
    except ValueError as exc:
        return jsonify({"blocked": False, "message": str(exc), "found": False, "inventory": ""})
    return jsonify({
        "blocked": bool(message),
        "message": message or "",
        "found": bool(inventory["found"]),
        "inventory": inventory["message"],
    })


@app.route("/genetics/api/recipient-inventory")
def genetics_api_recipient_inventory():
    _user, error = _genetics_json_user()
    if error:
        return error
    recipient_id = request.args.get("recipient_id") or ""
    implant_text = (request.args.get("implant_date") or "").strip()
    on_date = None
    if implant_text:
        try:
            on_date = datetime.fromisoformat(implant_text).date()
        except ValueError:
            on_date = None
    with get_session() as session:
        inventory = recipient_inventory_status(session, recipient_id)
        message = recipient_reuse_message(session, recipient_id, on_date=on_date)
    return jsonify({
        "found": bool(inventory["found"]),
        "inventory": inventory["message"],
        "blocked": bool(message),
        "message": message or "",
    })


@app.route("/genetics/flushes/<int:batch_id>/edit", methods=["GET", "POST"])
@permission_required("perm_genetics")
def genetics_flush_edit(batch_id: int):
    action = (request.form.get("action") or "plan").strip()
    if request.method == "POST":
        if action == "plan":
            message = _embryo_action(
                lambda session: update_flush_plan(session, batch_id, request.form),
                "Flush updated.",
            )
            if message:
                flash(message, "success")
                return redirect(url_for("genetics_flushes"))
        elif action == "delete":
            message = _embryo_action(lambda session: delete_batch(session, batch_id), "Flush removed.")
            if message:
                flash(message, "success")
                return redirect(url_for("genetics_flushes"))
        else:
            flash("That action is not available.", "error")
        return redirect(url_for("genetics_flush_edit", batch_id=batch_id))
    try:
        with get_session() as session:
            flush = get_flush(session, batch_id)
            current_bulls = current_bull_choices(session)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("genetics_flushes"))
    return render_template(
        "genetics/flush_edit.html",
        **_page_context(active_nav="genetics_flushes", page_heading="Edit flush"),
        flush=flush,
        current_bulls=current_bulls,
    )


@app.route("/genetics/api/stock-parents")
def genetics_api_stock_parents():
    _user, error = _genetics_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(stock_parent_check(session, request.args))


@app.route("/genetics/frozen-stock", methods=["GET", "POST"])
@permission_required("perm_genetics")
def genetics_frozen_stock():
    action = (request.form.get("action") or "").strip()
    reopen_id = None
    if request.method == "POST":
        if action == "add":
            message = _embryo_action(lambda session: create_stock(session, request.form), "Frozen embryos added.")
        elif action == "implant":
            batch_id = int(request.form.get("batch_id") or 0)
            message = _embryo_action(
                lambda session: add_frozen_recipient(session, batch_id, request.form),
                "Recipient added.",
            )
            if message:
                reopen_id = batch_id
        elif action == "remove_recipient":
            message = _embryo_action(
                lambda session: delete_implant(session, int(request.form.get("implant_id") or 0)),
                "Recipient removed.",
            )
        elif action == "delete":
            message = _embryo_action(
                lambda session: delete_batch(session, int(request.form.get("batch_id") or 0)),
                "Stock removed.",
            )
        else:
            message = None
            flash("That action is not available.", "error")
        if message:
            flash(message, "success")
        target = url_for("genetics_frozen_stock")
        if reopen_id:
            target = f"{target}?implant={reopen_id}"
        return redirect(target)
    with get_session() as session:
        stock = list_stock(session)
        summary = stock_summary(stock)
    return render_template(
        "genetics/frozen_stock.html",
        **_page_context(active_nav="genetics_frozen_stock", page_heading="Frozen Stock"),
        stock=stock,
        summary=summary,
        today=datetime.now().date().isoformat(),
        implant_batch=request.args.get("implant", type=int),
    )


@app.route("/genetics/recipients", methods=["GET"])
@permission_required("perm_genetics")
def genetics_recipients():
    status = (request.values.get("status") or "all").strip().lower()
    grade = (request.values.get("grade") or "all").strip()
    query = (request.values.get("q") or "").strip()
    if status not in {"all", "awaiting", "in_calf", "calved", "loss"}:
        status = "all"
    if grade not in {"all", "1", "2"}:
        grade = "all"
    with get_session() as session:
        implants = list_implants(session, status=status, query=query, grade=grade)
    return render_template(
        "genetics/recipients.html",
        **_page_context(active_nav="genetics_recipients", page_heading="Implanted Embryos"),
        implants=implants,
        status=status,
        grade=grade,
        query=query,
    )


@app.route("/genetics/recipients/<int:implant_id>/edit", methods=["GET", "POST"])
@permission_required("perm_genetics")
def genetics_implant_edit(implant_id: int):
    status = (request.values.get("status") or "all").strip().lower()
    # list_grade is the recipients filter. grade on this form is the embryo grade.
    grade = (
        request.form.get("list_grade")
        if request.method == "POST"
        else request.args.get("grade")
    )
    grade = (grade or "all").strip()
    query = (request.values.get("q") or "").strip()
    if status not in {"all", "awaiting", "in_calf", "calved", "loss"}:
        status = "all"
    if grade not in {"all", "1", "2"}:
        grade = "all"
    if request.method == "POST":
        message = _embryo_action(
            lambda session: update_implant(session, implant_id, request.form),
            "Implanted embryo updated.",
        )
        if message:
            flash(message, "success")
            return redirect(url_for("genetics_recipients", status=status, grade=grade, q=query))
        return redirect(url_for("genetics_implant_edit", implant_id=implant_id, status=status, grade=grade, q=query))
    try:
        with get_session() as session:
            implant = get_implant(session, implant_id)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("genetics_recipients", status=status, grade=grade, q=query))
    return render_template(
        "genetics/implant_edit.html",
        **_page_context(active_nav="genetics_recipients", page_heading="Edit implanted embryo"),
        implant=implant,
        status=status,
        grade=grade,
        query=query,
        pd_choices=PD_CHOICES,
        outcome_choices=OUTCOME_CHOICES,
        sex_choices=SEX_CHOICES,
    )


@app.route("/genetics/donor-results")
@permission_required("perm_genetics")
def genetics_donor_results():
    with get_session() as session:
        rows = donor_results(session)
    return render_template(
        "genetics/donor_results.html",
        **_page_context(active_nav="genetics_donor_results", page_heading="Donor Results"),
        rows=rows,
    )


def _selected_stock_farms() -> list[str]:
    farms = request.args.getlist("farm")
    return [f for f in farms if f in HERD_FARM_OPTIONS]


@app.route("/stock-inventory/api/stock-accruals")
def stock_api_stock_accruals():
    user, error = _stock_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(
            build_stock_accruals_report(
                session,
                farms=_selected_stock_farms() or None,
                stock_group=request.args.get("stock_group") or "cows",
                month_from=_parse_date_arg("month_from"),
                month_to=_parse_date_arg("month_to"),
                fiscal_year=_parse_int_arg("fiscal_year"),
            )
        )


@app.route("/stock-inventory/api/stock-accruals/update", methods=["POST"])
def stock_api_stock_accruals_update():
    user, error = _stock_json_user()
    if error:
        return error
    started, status = start_stock_accrual_update()
    status["started"] = started
    return jsonify(status)


@app.route("/stock-inventory/api/stock-accruals/update-status")
def stock_api_stock_accruals_update_status():
    user, error = _stock_json_user()
    if error:
        return error
    return jsonify(stock_accrual_update_status())


@app.route("/stock-inventory/api/stock-accruals/dcomp-animals.csv")
def stock_api_dcomp_animals_csv():
    user, error = _stock_json_user()
    if error:
        return error
    farms = _selected_stock_farms()
    closed_month = _parse_date_arg("month")
    stock_group = normalize_stock_group(request.args.get("stock_group"))
    if not farms or closed_month is None:
        return jsonify({"error": "Choose a farm and a month."}), 400
    with get_session() as session:
        content = dcomp_animals_csv(
            session,
            farms=farms,
            stock_group=stock_group,
            closed_month=closed_month,
        )
    if content is None:
        return jsonify({"error": "No saved DComp animals for that month."}), 404
    farm_label = "-".join(farms)
    filename = f"dcomp-animals-{farm_label}-{stock_group}-{closed_month.strftime('%Y-%m')}.csv"
    return Response(
        content,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.route("/stock-inventory/api/stock-accruals/dcomp-animals/upload", methods=["POST"])
def stock_api_dcomp_animals_upload():
    user, error = _stock_json_user()
    if error:
        return error
    upload = request.files.get("file")
    if upload is None or not (upload.filename or "").strip():
        return jsonify({"error": "Choose a 1 January inventory file."}), 400
    content = upload.read()
    if len(content) > 8 * 1024 * 1024:
        return jsonify({"error": "That inventory file is larger than 8 MB."}), 400
    try:
        with get_session() as session:
            result = load_december_copy_from_inventory_file(
                session,
                filename=upload.filename,
                file_bytes=content,
            )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result)


@app.route("/stock-inventory/api/heifer-inventory")
def stock_api_heifer_inventory():
    user, error = _stock_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(
            get_heifer_inventory_report(
                session,
                farms=_selected_stock_farms() or None,
                min_age=_parse_int_arg("min_age"),
                max_age=_parse_int_arg("max_age"),
            )
        )


@app.route("/stock-inventory/api/heifer-inventory/export.csv")
def stock_api_heifer_inventory_csv():
    user, error = _stock_json_user()
    if error:
        return error
    farms = _selected_stock_farms()
    with get_session() as session:
        report = get_heifer_inventory_report(
            session,
            farms=farms or None,
            min_age=_parse_int_arg("min_age"),
            max_age=_parse_int_arg("max_age"),
        )
    content = build_heifer_inventory_csv(report, farms or list(HERD_FARM_OPTIONS))
    return Response(
        content,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="heifer_inventory.csv"'},
    )


@app.route("/stock-inventory/api/heifer-inventory/export.pdf")
def stock_api_heifer_inventory_pdf():
    user, error = _stock_json_user()
    if error:
        return error
    farms = _selected_stock_farms()
    with get_session() as session:
        report = get_heifer_inventory_report(
            session,
            farms=farms or None,
            min_age=_parse_int_arg("min_age"),
            max_age=_parse_int_arg("max_age"),
        )
    content = build_heifer_inventory_pdf(report, farms or list(HERD_FARM_OPTIONS))
    return Response(
        content,
        mimetype=PDF_CONTENT_TYPE,
        headers={"Content-Disposition": 'attachment; filename="heifer_inventory.pdf"'},
    )


@app.route("/stock-inventory/api/beef-inventory")
def stock_api_beef_inventory():
    user, error = _stock_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(
            get_beef_inventory_report(
                session,
                farms=_selected_stock_farms() or None,
                min_age=_parse_int_arg("min_age"),
                max_age=_parse_int_arg("max_age"),
            )
        )


@app.route("/stock-inventory/api/beef-inventory/export.csv")
def stock_api_beef_inventory_csv():
    user, error = _stock_json_user()
    if error:
        return error
    farms = _selected_stock_farms()
    with get_session() as session:
        report = get_beef_inventory_report(
            session,
            farms=farms or None,
            min_age=_parse_int_arg("min_age"),
            max_age=_parse_int_arg("max_age"),
        )
    content = build_beef_inventory_csv(report, farms or list(HERD_FARM_OPTIONS))
    return Response(
        content,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="beef_inventory.csv"'},
    )


@app.route("/stock-inventory/api/beef-inventory/export.pdf")
def stock_api_beef_inventory_pdf():
    user, error = _stock_json_user()
    if error:
        return error
    farms = _selected_stock_farms()
    with get_session() as session:
        report = get_beef_inventory_report(
            session,
            farms=farms or None,
            min_age=_parse_int_arg("min_age"),
            max_age=_parse_int_arg("max_age"),
        )
    content = build_beef_inventory_pdf(report, farms or list(HERD_FARM_OPTIONS))
    return Response(
        content,
        mimetype=PDF_CONTENT_TYPE,
        headers={"Content-Disposition": 'attachment; filename="beef_inventory.pdf"'},
    )


@app.route("/stock-inventory/api/calves-due")
def stock_api_calves_due():
    user, error = _stock_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(
            get_calves_due_report(
                session,
                farms=_selected_stock_farms() or None,
                breeds=request.args.getlist("breed") or None,
                due_from=_parse_date_arg("due_from"),
                due_to=_parse_date_arg("due_to"),
            )
        )


@app.route("/stock-inventory/api/heifers-due")
def stock_api_heifers_due():
    user, error = _stock_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(
            get_heifers_due_report(
                session,
                farms=_selected_stock_farms() or None,
                due_from=_parse_date_arg("due_from"),
                due_to=_parse_date_arg("due_to"),
            )
        )


# Keep old URL working
@app.route("/dashboard")
def dashboard():
    user = current_user()
    if user is None:
        return redirect(url_for("login", next=request.path))
    if user_has_permission(user, "perm_home") or user_lands_on_display(user):
        return redirect(url_for("home"))
    flash("You do not have permission to view that page.", "error")
    return redirect(url_for(first_allowed_endpoint(user)))


@app.route("/auth/login")
@permission_required("perm_office")
def auth_login():
    missing = require_azure_config()
    if missing:
        flash(f"Missing Microsoft Graph configuration: {', '.join(missing)}", "error")
        return redirect(url_for("office"))

    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state
    return redirect(build_auth_url(state))


@app.route("/auth/callback")
@permission_required("perm_office")
def auth_callback():
    error = request.args.get("error")
    if error:
        flash(f"Microsoft sign-in error: {error} — {request.args.get('error_description', '')}", "error")
        return redirect(url_for("office"))

    state = request.args.get("state")
    if not state or state != session.get("oauth_state"):
        flash("Microsoft sign-in failed: invalid state. Try Connect Microsoft 365 again.", "error")
        return redirect(url_for("office"))

    code = request.args.get("code")
    if not code:
        flash("Microsoft sign-in failed: no authorization code returned.", "error")
        return redirect(url_for("office"))

    try:
        result = exchange_code_for_token(code)
        user_email = save_token_result(result)
        session.pop("oauth_state", None)
        flash(f"Connected as {user_email}. You can sync Outlook and OneDrive.", "success")
    except Exception as exc:
        logger.exception("OAuth callback failed")
        flash(f"Microsoft sign-in failed: {exc}", "error")

    return redirect(url_for("office"))


@app.route("/auth/logout", methods=["POST"])
@permission_required("perm_office")
def auth_logout():
    try:
        clear_saved_token()
        flash("Disconnected Microsoft 365.", "info")
    except Exception as exc:
        flash(f"Disconnect failed: {exc}", "error")
    return redirect(url_for("office"))


@app.route("/sync", methods=["POST"])
@permission_required("perm_sync_outlook")
def sync_from_outlook():
    missing = require_azure_config()
    if missing:
        flash(f"Missing Microsoft Graph configuration: {', '.join(missing)}", "error")
        return redirect(url_for("office"))

    if auth_mode() == "delegated" and not get_connected_account():
        flash("Connect Microsoft 365 first, then sync Outlook.", "error")
        return redirect(url_for("office"))

    try:
        attachments = GraphEmailService().fetch_excel_attachments()
        if not attachments:
            flash("No matching Excel attachments found in Outlook.", "info")
            return redirect(url_for("office"))

        imported = _import_items(attachments)
        flash(f"Imported {imported} Excel file(s) from Outlook.", "success")
    except Exception as exc:
        logger.exception("Outlook sync failed")
        flash(f"Outlook sync failed: {exc}", "error")

    return redirect(url_for("office"))


@app.route("/sync-onedrive", methods=["POST"])
@permission_required("perm_sync_onedrive")
def sync_from_onedrive():
    missing = require_azure_config()
    if missing:
        flash(f"Missing Microsoft Graph configuration: {', '.join(missing)}", "error")
        return redirect(url_for("office"))

    if auth_mode() == "delegated" and not get_connected_account():
        flash("Connect Microsoft 365 first, then sync OneDrive.", "error")
        return redirect(url_for("office"))

    try:
        files = GraphOneDriveService().fetch_excel_files()
        if not files:
            flash("No Excel files found in the configured OneDrive folder.", "info")
            return redirect(url_for("office"))

        imported = _import_items(files)
        flash(f"Imported {imported} Excel file(s) from OneDrive.", "success")
    except Exception as exc:
        logger.exception("OneDrive sync failed")
        flash(f"OneDrive sync failed: {exc}", "error")

    return redirect(url_for("office"))


@app.route("/sync-milk-flow", methods=["POST"])
@permission_required("perm_sync_dataflow")
def sync_milk_flow():
    """Manual import: same incremental sync as the cron, with a chosen lookback."""
    farm_code = (request.form.get("farm") or request.args.get("farm") or "ALH").upper()
    shift_id = request.form.get("shift") or request.args.get("shift") or "Morning"

    try:
        days_back = int(request.form.get("days_back") or 2)
    except ValueError:
        days_back = 2
    if days_back not in IMPORT_DAY_OPTIONS:
        days_back = 2

    missing = require_azure_config()
    if missing:
        flash(f"Missing Microsoft Graph configuration: {', '.join(missing)}", "error")
        return redirect(url_for("milking_efficiency", farm=farm_code, shift=shift_id))

    # Same mode as the hourly cron (overwrite=False); only days_back differs.
    started, message = start_manual_sync_job(
        days_back=days_back,
        farm_code=None,
        overwrite=False,
    )
    flash(message, "info" if started else "error")

    return redirect(url_for("milking_efficiency", farm=farm_code, shift=shift_id))


def _events_json_user():
    user = current_user()
    if user is None:
        return None, (jsonify({"error": "Authentication required."}), 401)
    if not user_has_permission(user, "perm_events"):
        return None, (jsonify({"error": "Permission denied."}), 403)
    return user, None


def _render_events_page(slug: str):
    user = current_user()
    status = get_herd_import_status()
    if not status.get("running"):
        finished = consume_herd_import_result()
        if finished and finished.get("error"):
            flash(f"Last herd import failed: {finished['error']}", "error")
        elif finished and finished.get("summary"):
            flash(finished["summary"], "success")

    page = EVENT_PAGES[slug]
    extras = events_template_extras(slug, is_admin=bool(user and user.is_admin))
    return render_template(
        page["template"],
        **_page_context(active_nav=page["nav"]),
        **extras,
    )


@app.route("/events")
@permission_required("perm_events")
def events():
    return redirect(url_for("events_calvings"))


@app.route("/events/calvings")
@permission_required("perm_events")
def events_calvings():
    return _render_events_page("calvings")


@app.route("/events/births")
@permission_required("perm_events")
def events_births():
    return _render_events_page("births")


@app.route("/events/sales")
@permission_required("perm_events")
def events_sales():
    return _render_events_page("sales")


@app.route("/events/deaths")
@permission_required("perm_events")
def events_deaths():
    return _render_events_page("deaths")


@app.route("/events/disease")
@permission_required("perm_events")
def events_disease():
    return _render_events_page("disease")


@app.route("/events/hooftrimming")
@permission_required("perm_events")
def events_hooftrimming():
    return _render_events_page("hooftrimming")


@app.route("/events/breedings")
@permission_required("perm_events")
def events_breedings():
    return _render_events_page("breedings")


@app.route("/events/total-protein")
@permission_required("perm_events")
def events_total_protein():
    return _render_events_page("total-protein")


@app.route("/events/urine-ph")
@permission_required("perm_events")
def events_urine_ph():
    return _render_events_page("urine-ph")


@app.route("/events/weights")
@permission_required("perm_events")
def events_weights():
    return _render_events_page("weights")


def _render_fertility(view: str, heading: str):
    user = current_user()
    return render_template(
        "fertility/conception.html",
        **_page_context(active_nav=f"fertility_{view}", page_heading=heading),
        view=view,
        can_match_names=user_has_permission(user, "perm_match_names"),
    )


@app.route("/fertility")
@permission_required("perm_events")
def fertility():
    return redirect(url_for("fertility_monthly"))


@app.route("/fertility/monthly")
@permission_required("perm_events")
def fertility_monthly():
    return _render_fertility("monthly", "Monthly Conception")


@app.route("/fertility/sire")
@permission_required("perm_events")
def fertility_sire():
    return _render_fertility("sire", "Sire Conception")


@app.route("/fertility/technician")
@permission_required("perm_events")
def fertility_technician():
    return _render_fertility("technician", "Technician Conception")


@app.route("/fertility/pregnancy-rates")
@permission_required("perm_events")
def fertility_pregnancy_rates():
    farms = request.args.getlist("farm") or None
    with get_session() as session:
        payload = pregnancy_rate_tables(session, farms)
    return render_template(
        "fertility/pregnancy_rates.html",
        tables=payload["tables"],
        **_page_context(active_nav="fertility_pregnancy_rates", page_heading="21-day Rates"),
    )


@app.route("/fertility/api/pregnancy-rates")
def events_api_pregnancy_rates():
    user, error = _events_json_user()
    if error:
        return error
    farms = request.args.getlist("farm") or None
    with get_session() as session:
        return jsonify(pregnancy_rate_tables(session, farms))


@app.route("/fertility/api/conception-issues")
def events_api_conception_issues():
    user, error = _events_json_user()
    if error:
        return error
    with get_session() as session:
        issues = filter_issues_for_user(user, stored_herd_issues(session))
    return jsonify({"issues": issues})


@app.route("/events/fertility/conception")
@permission_required("perm_events")
def events_fertility_conception():
    target = url_for("fertility_monthly")
    if request.query_string:
        target = f"{target}?{request.query_string.decode()}"
    return redirect(target)


def _save_conception_match(action):
    user, error = _events_json_user()
    if error:
        return error
    if not user_has_permission(user, "perm_match_names"):
        return jsonify({"error": "Permission denied."}), 403
    body = request.get_json(silent=True) or {}
    names = body.get("names")
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return jsonify({"error": "Select the rows first."}), 400
    try:
        with get_session() as session:
            action(session, body.get("kind"), names)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True})


@app.route("/fertility/api/conception/matches", methods=["POST"])
def fertility_api_match_names():
    return _save_conception_match(save_match)


@app.route("/fertility/api/conception/unmatches", methods=["POST"])
def fertility_api_unmatch_names():
    return _save_conception_match(remove_match)


@app.route("/fertility/api/conception")
def events_api_fertility_conception():
    user, error = _events_json_user()
    if error:
        return error
    farms = request.args.getlist("farm") or None
    with get_session() as session:
        return jsonify(
            conception_tables(
                session,
                farms,
                request.args.get("from") or None,
                request.args.get("to") or None,
                parities=request.args.getlist("parity") or None,
                semen=request.args.getlist("semen") or None,
                protocols=request.args.getlist("protocol") or None,
            )
        )


@app.route("/api/events/dairy-semen-30d")
def events_api_dairy_semen_30d():
    user, error = _events_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(stored_dairy_semen(session))


@app.route("/api/events/sensehub-calves-today")
def events_api_sensehub_calves_today():
    user, error = _events_json_user()
    if error:
        return error
    from services.sensehub_calf_counts import sensehub_today_count

    with get_session() as session:
        return jsonify(sensehub_today_count(session))


@app.route("/api/events/home-herd-summary")
def events_api_home_herd_summary():
    user, error = _events_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(stored_herd_summary(session))


@app.route("/api/events/health-tile-display", methods=["GET", "POST"])
def events_api_health_tile_display():
    user, error = _events_json_user()
    if error:
        return error
    with get_session() as session:
        if request.method == "GET":
            return jsonify({"mode": health_tile_display(session, user.id)})
        body = request.get_json(silent=True) or {}
        try:
            mode = save_health_tile_display(session, user.id, body.get("mode"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"mode": mode})


@app.route("/api/events/health-tile-period", methods=["GET", "POST"])
def events_api_health_tile_period():
    user, error = _events_json_user()
    if error:
        return error
    with get_session() as session:
        if request.method == "GET":
            return jsonify({"period": health_tile_period(session, user.id)})
        body = request.get_json(silent=True) or {}
        try:
            period = save_health_tile_period(session, user.id, body.get("period"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"period": period})


@app.route("/events/api/<slug>")
def events_api_report(slug: str):
    user, error = _events_json_user()
    if error:
        return error
    if slug not in EVENT_PAGES:
        return jsonify({"error": "Unknown events page."}), 404

    farms = request.args.getlist("farm") or None
    lact = request.args.getlist("lact") or None
    parity = request.args.getlist("parity") or None
    stock = request.args.getlist("stock") or None
    semen = request.args.getlist("semen") or None
    protocol = request.args.getlist("protocol") or None
    category = request.args.getlist("category") or None
    breed = request.args.getlist("breed") or None
    fiscal_year = _parse_int_arg("fiscal_year")
    event_from = _parse_date_arg("event_from")
    event_to = _parse_date_arg("event_to")
    disease = request.args.get("disease") or None
    y_min = _parse_int_arg("y_min")
    y_max = _parse_int_arg("y_max")
    # No dates yet: the page only needs the slider bounds, then it asks
    # again for the last 12 months. Youngstock Health tiles open this way.
    defer_body = (
        event_from is None
        and event_to is None
        and fiscal_year is None
        and slug not in {"births", "total-protein", "urine-ph", "weights"}
    )

    try:
        with get_session() as session:
            cap_events_query(session)
            payload = _events_report_payload(
                session,
                slug=slug,
                farms=farms,
                lact=lact,
                parity=parity,
                stock=stock,
                semen=semen,
                protocol=protocol,
                category=category,
                breed=breed,
                fiscal_year=fiscal_year,
                event_from=event_from,
                event_to=event_to,
                disease=disease,
                y_min=y_min,
                y_max=y_max,
                defer_body=defer_body,
            )
    except DBAPIError as exc:
        if "statement timeout" not in str(exc).lower() and "canceling statement" not in str(exc).lower():
            raise
        logger.exception("Events report exceeded the time limit")
        return jsonify({"error": "That report took too long. Try again."}), 503
    return jsonify(payload)


def _events_report_payload(
    session,
    *,
    slug: str,
    farms,
    lact,
    parity,
    stock,
    semen,
    protocol,
    category,
    breed,
    fiscal_year,
    event_from,
    event_to,
    disease,
    y_min,
    y_max,
    defer_body: bool,
):
    if slug == "births":
        return build_births_report(
            session,
            farms=farms,
            categories=category,
            event_from=event_from,
            event_to=event_to,
            fiscal_year=fiscal_year,
        )
    if slug == "total-protein":
        return build_stp_report(
            session,
            farms=farms,
            breed_types=breed,
            birth_from=_parse_date_arg("birth_from"),
            birth_to=_parse_date_arg("birth_to"),
        )
    if slug == "urine-ph":
        return build_urine_ph_report(
            session,
            farms=farms,
            event_from=event_from,
            event_to=event_to,
        )
    if slug == "weights":
        payload = build_weights_report(session, farms=farms)
        payload["pens"] = build_pen_gain_table(session, farms=farms)
        return payload
    return build_events_page_report(
        session,
        page_slug=slug,
        farms=farms,
        event_from=event_from,
        event_to=event_to,
        lact_groups=lact,
        parity_groups=parity,
        stock_groups=stock,
        fiscal_year=fiscal_year,
        disease=disease,
        semen_types=semen,
        lame_protocols=protocol,
        y_min=y_min,
        y_max=y_max,
        defer_body=defer_body,
    )


@app.route("/events/api/breedings/sires")
def events_api_breedings_sires():
    user, error = _events_json_user()
    if error:
        return error
    with get_session() as session:
        return jsonify(list_all_sires(session))


@app.route("/events/api/breedings/sires/<sire_code>", methods=["PUT"])
def events_api_set_sire(sire_code: str):
    user, error = _events_json_user()
    if error:
        return error
    if not user.is_admin:
        return jsonify({"error": "Admin access required."}), 403
    body = request.get_json(silent=True) or {}
    semen_type = str(body.get("semen_type") or "")
    try:
        with get_session() as session:
            row = set_sire_classification(session, sire_code, semen_type)
            return jsonify(row.to_dict())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/events/api/breedings/sires/<sire_code>", methods=["DELETE"])
def events_api_delete_sire(sire_code: str):
    user, error = _events_json_user()
    if error:
        return error
    if not user.is_admin:
        return jsonify({"error": "Admin access required."}), 403
    with get_session() as session:
        if not delete_sire_classification(session, sire_code):
            return jsonify({"error": "Sire classification not found."}), 404
    return jsonify({"ok": True})


@app.route("/events/api/herd-import-status")
def events_herd_import_status():
    user = current_user()
    if user is None:
        return jsonify({"error": "Authentication required."}), 401
    if not (
        user_has_permission(user, "perm_events")
        or user_has_permission(user, "perm_stock")
        or user_has_permission(user, "perm_genetics")
    ):
        return jsonify({"error": "Permission denied."}), 403
    return jsonify(herd_import_status_payload())


@app.route("/home/update-herd-files", methods=["POST"])
@permission_required("perm_sync_onedrive")
def update_herd_files():
    started, message = trigger_herd_file_update()
    flash(message, "info" if started else "error")
    return redirect(url_for("home"))


@app.route("/sync-herd-exports", methods=["POST"])
@permission_required("perm_sync_onedrive")
def sync_herd_exports():
    next_path = request.form.get("next") or url_for("events_calvings")
    if not (
        next_path.startswith("/events")
        or next_path.startswith("/stock-inventory")
        or next_path.startswith("/genetics")
    ):
        next_path = url_for("events_calvings")
    started, message = start_herd_import_job(force=False)
    flash(message, "info" if started else "error")
    return redirect(next_path)


register_sensehub_routes(app, _page_context)
register_bcms_routes(app, _page_context)
register_ad_routes(app, _page_context)
register_feed_routes(app, _page_context)


@app.route("/sw.js")
def service_worker():
    """Serve the service worker from the origin root so it can control the app."""
    response = send_from_directory(
        app.static_folder,
        "sw.js",
        mimetype="application/javascript",
    )
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@app.route("/health")
def health():
    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }, 200


with app.app_context():
    _ensure_database()
    if _should_start_background_jobs():
        start_parlour_hourly_sync(app)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    reloader = _use_reloader()
    if reloader:
        logger.info("Auto-reloader enabled — Python changes apply without a manual restart")
    app.run(
        host="0.0.0.0",
        port=port,
        debug=debug,
        use_reloader=reloader,
        use_debugger=debug,
        exclude_patterns=[
            "*/data/*",
            "*/.venv/*",
            "*/__pycache__/*",
            "*/.git/*",
        ],
    )
