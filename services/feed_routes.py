"""Feed pages read the figures saved after a Feedlync import."""

from __future__ import annotations

import datetime as dt

from flask import flash, jsonify, redirect, render_template, request, url_for

from services.auth import current_user, permission_required, user_has_permission
from services.database import get_session
from services.feed_import import (
    get_dmi_import_status,
    get_operator_import_status,
    get_rate_import_status,
    get_usage_import_status,
    operator_month_choices,
    resolve_operator_month,
    resolve_usage_month,
    start_feed_dmi_import,
    start_feed_rate_import,
    start_feed_usage_import,
    start_operator_accuracy_import,
    uk_today,
    usage_month_choices,
)
from services.farms import FARM_CHART_COLORS
from services.feed_pages import (
    save_parameters_page,
    stored_cost_per_litre_report,
    stored_dmi_report,
    stored_operator_load_detail,
    stored_operator_low_loads,
    stored_operator_report,
    stored_parameters_sections,
    stored_rate_by_day_report,
    stored_rate_report,
    stored_rations_report,
    stored_usage_report,
)
from services.feed_parameters import BANDS, FeedParameterError, editor_sections, save_ration_parameters


def _page(page_context_fn, *, active_nav: str, page_heading: str, **extra):
    ctx = page_context_fn(active_nav=active_nav, page_heading=page_heading)
    ctx.update(extra)
    return ctx


def _deny_json():
    user = current_user()
    if user is None:
        return jsonify({"error": "Authentication required."}), 401
    if not user_has_permission(user, "perm_feed"):
        return jsonify({"error": "Permission denied."}), 403
    return None


def register_feed_routes(app, page_context_fn):
    @app.route("/feed/rate")
    @permission_required("perm_feed")
    def feed_rate():
        with get_session() as db:
            report = stored_rate_report(db)
        return render_template(
            "feed/rate.html",
            report=report,
            importing=request.args.get("importing") == "1",
            **_page(page_context_fn, active_nav="feed-rations", page_heading="Table by Ration"),
        )

    @app.route("/feed/rate/import", methods=["POST"])
    @permission_required("perm_feed")
    def feed_rate_import():
        start_feed_rate_import()
        return redirect(url_for("feed_rate", importing=1))

    @app.route("/feed/api/rate/status")
    def feed_rate_status():
        denied = _deny_json()
        if denied:
            return denied
        return jsonify(get_rate_import_status())

    @app.route("/feed/rate-by-day")
    @permission_required("perm_feed")
    def feed_rate_by_day():
        with get_session() as db:
            report = stored_rate_by_day_report(
                db,
                date_from=request.args.get("from"),
                date_to=request.args.get("to"),
            )
        return render_template(
            "feed/rate_by_day.html",
            report=report,
            importing=request.args.get("importing") == "1",
            **_page(page_context_fn, active_nav="feed-rations", page_heading="Table by Day"),
        )

    @app.route("/feed/rate-by-day/import", methods=["POST"])
    @permission_required("perm_feed")
    def feed_rate_by_day_import():
        start_feed_rate_import()
        return redirect(url_for("feed_rate_by_day", importing=1))

    @app.route("/feed/rations")
    @permission_required("perm_feed")
    def feed_rations():
        selected = (request.args.get("group") or "").strip() or None
        farm = (request.args.get("farm") or "").strip() or None
        with get_session() as db:
            report = stored_rations_report(db, selected_group=selected, selected_farm=farm)
        return render_template(
            "feed/rations.html",
            report=report,
            importing=request.args.get("importing") == "1",
            **_page(
                page_context_fn,
                active_nav="feed-rations",
                page_heading="Feed %'s",
            ),
        )

    @app.route("/feed/rations/refresh", methods=["POST"])
    @permission_required("perm_feed")
    def feed_rations_refresh():
        start_feed_rate_import()
        group = (request.form.get("group") or "").strip()
        farm = (request.form.get("farm") or "").strip()
        return redirect(url_for("feed_rations", importing=1, group=group or None, farm=farm or None))

    def _render_parameters(source=None):
        with get_session() as db:
            sections = editor_sections(db, source) if source is not None else stored_parameters_sections(db)
        return render_template(
            "feed/parameters.html",
            sections=sections,
            bands=BANDS,
            **_page(
                page_context_fn,
                active_nav="feed-parameters",
                page_heading="Parameters",
            ),
        )

    @app.route("/feed/parameters", methods=["GET", "POST"])
    @permission_required("perm_feed")
    def feed_parameters():
        if request.method == "POST":
            user = current_user()
            email = user.email if user else ""
            try:
                with get_session() as db:
                    save_ration_parameters(db, request.form, updated_by=email)
                    save_parameters_page(db)
            except FeedParameterError as exc:
                flash(str(exc), "error")
                return _render_parameters(request.form)
            flash("Parameters saved.", "success")
            return redirect(url_for("feed_parameters"))
        return _render_parameters()

    @app.route("/feed/usage")
    @permission_required("perm_feed")
    def feed_usage():
        try:
            month = resolve_usage_month(request.args.get("month"), today=uk_today())
        except ValueError:
            month = resolve_usage_month(None, today=uk_today())
        farm = (request.args.get("farm") or "").strip() or None
        with get_session() as db:
            report = stored_usage_report(db, month=month, farm=farm)
            months = usage_month_choices(db, today=uk_today())
        if not any(choice["value"] == report["month"] for choice in months):
            year, mon = report["month"].split("-")
            months.append(
                {
                    "value": report["month"],
                    "label": dt.date(int(year), int(mon), 1).strftime("%B %Y"),
                }
            )
            months.sort(key=lambda choice: choice["value"], reverse=True)
        return render_template(
            "feed/usage.html",
            report=report,
            months=months,
            importing=request.args.get("importing") == "1",
            **_page(page_context_fn, active_nav="feed-usage", page_heading="Feed Usage"),
        )

    @app.route("/feed/usage/import", methods=["POST"])
    @permission_required("perm_feed")
    def feed_usage_import():
        try:
            month = resolve_usage_month(request.form.get("month"), today=uk_today())
        except ValueError:
            month = resolve_usage_month(None, today=uk_today())
        start_feed_usage_import(month)
        farm = (request.form.get("farm") or "").strip() or None
        return redirect(
            url_for(
                "feed_usage",
                month=month.strftime("%Y-%m"),
                importing=1,
                farm=farm,
            )
        )

    @app.route("/feed/api/usage/status")
    def feed_usage_status():
        denied = _deny_json()
        if denied:
            return denied
        return jsonify(get_usage_import_status())

    @app.route("/feed/operators")
    @permission_required("perm_feed")
    def feed_operators():
        try:
            month = resolve_operator_month(request.args.get("month"), today=uk_today())
        except ValueError:
            month = resolve_operator_month(None, today=uk_today())
        operator_key = (request.args.get("operator") or "").strip()
        load_id = (request.args.get("load") or "").strip()
        with get_session() as db:
            report = stored_operator_report(db, month=month)
            months = operator_month_choices(db, today=uk_today())
            selected_operator = (
                stored_operator_low_loads(db, month=month, operator_key=operator_key)
                if operator_key
                else None
            )
            selected_load = (
                stored_operator_load_detail(
                    db, month=month, operator_key=operator_key, load_id=load_id
                )
                if operator_key and load_id
                else None
            )
        if not any(choice["value"] == report["month"] for choice in months):
            year, mon = report["month"].split("-")
            months.append(
                {
                    "value": report["month"],
                    "label": dt.date(int(year), int(mon), 1).strftime("%B %Y"),
                }
            )
        months.sort(key=lambda choice: choice["value"])
        month_index = next(
            (
                index
                for index, choice in enumerate(months)
                if choice["value"] == report["month"]
            ),
            0,
        )
        return render_template(
            "feed/operators.html",
            report=report,
            months=months,
            month_index=month_index,
            selected_operator=selected_operator,
            selected_load=selected_load,
            importing=request.args.get("importing") == "1",
            **_page(page_context_fn, active_nav="feed-operators", page_heading="Operators"),
        )

    @app.route("/feed/operators/import", methods=["POST"])
    @permission_required("perm_feed")
    def feed_operators_import():
        try:
            month = resolve_operator_month(request.form.get("month"), today=uk_today())
        except ValueError:
            month = resolve_operator_month(None, today=uk_today())
        start_operator_accuracy_import(month)
        return redirect(url_for("feed_operators", month=month.strftime("%Y-%m"), importing=1))

    @app.route("/feed/api/operators/status")
    def feed_operators_status():
        denied = _deny_json()
        if denied:
            return denied
        return jsonify(get_operator_import_status())
    @app.route("/feed/dmi")
    @permission_required("perm_feed")
    def feed_dmi():
        selected = (request.args.get("group") or "").strip() or None
        farm = (request.args.get("farm") or "").strip() or None
        with get_session() as db:
            report = stored_dmi_report(db, selected_group=selected, selected_farm=farm)
        return render_template(
            "feed/dmi.html",
            report=report,
            importing=request.args.get("importing") == "1",
            **_page(
                page_context_fn,
                active_nav="feed-dmi",
                page_heading="Dry Matter Intake",
            ),
        )

    @app.route("/feed/dmi/import", methods=["POST"])
    @permission_required("perm_feed")
    def feed_dmi_import():
        start_feed_dmi_import()
        group = (request.form.get("group") or "").strip() or None
        farm = (request.form.get("farm") or "").strip() or None
        return redirect(url_for("feed_dmi", importing=1, group=group, farm=farm))

    @app.route("/feed/api/dmi/status")
    def feed_dmi_status():
        denied = _deny_json()
        if denied:
            return denied
        return jsonify(get_dmi_import_status())

    @app.route("/feed/cost-per-l")
    @permission_required("perm_feed")
    def feed_cost_per_l():
        with get_session() as db:
            report = stored_cost_per_litre_report(db)
        return render_template(
            "feed/cost_per_l.html",
            report=report,
            importing=request.args.get("importing") == "1",
            farm_chart_colors=FARM_CHART_COLORS,
            **_page(
                page_context_fn,
                active_nav="feed-cost-per-l",
                page_heading="Cost per L",
            ),
        )

    @app.route("/feed/cost-per-l/import", methods=["POST"])
    @permission_required("perm_feed")
    def feed_cost_per_l_import():
        start_feed_dmi_import()
        return redirect(url_for("feed_cost_per_l", importing=1))
