"""AD plant daily entry, meter photo schedule, and photo download."""

from __future__ import annotations

from datetime import date, timedelta

from flask import Response, abort, flash, jsonify, redirect, render_template, request, url_for

from services.ad_plant import (
    FEED_FIELDS,
    PHOTO_METERS,
    READING_BY_KEY,
    READING_FIELDS,
    WEEKDAYS,
    AdDailyError,
    delete_photo,
    export_photos_zip,
    group_fields,
    list_photos,
    calc_kind,
    load_day,
    load_reading_parameters,
    load_sheet,
    meters_due_for_photo,
    normalize_view,
    parameter_editor_rows,
    parameter_inputs_from_form,
    parameter_inputs_from_store,
    parse_queued_at,
    photo_schedule,
    queued_copy_is_older,
    raw_inputs,
    feed_price_editor_rows,
    feed_price_rows_from_form,
    heat_balance_chart,
    reading_dashboard,
    reading_limit_labels,
    reading_sheet_rows,
    replace_photo_schedule,
    resolve_sheet_window,
    save_day,
    save_feed_prices,
    save_photo,
    save_reading_parameters,
    yesterday_reading_state,
    yesterday_total_dry,
)
from services.ad_weather import opening_reading_inputs
from services.auth import current_user, permission_required
from services.database import AdMeterPhoto, get_session


def register_ad_routes(app, page_context_fn):
    def _entry_date_from(raw, fallback=None):
        if not raw:
            return fallback or date.today()
        try:
            return date.fromisoformat(str(raw)[:10])
        except ValueError as exc:
            raise AdDailyError("Enter a date as YYYY-MM-DD.") from exc

    def _render(entry_date, view, *, reading_inputs=None, feed_inputs=None):
        view = normalize_view(view)
        with get_session() as db:
            loaded = load_day(db, entry_date)
            schedule = photo_schedule(db)
            due_keys = meters_due_for_photo(schedule, entry_date)
            photo_rows = [(photo.id, photo.meter_key) for photo in list_photos(db, on_date=entry_date)]
            yesterday_inputs, has_previous_day = yesterday_reading_state(db, entry_date)
            reading_limits = reading_limit_labels(load_reading_parameters(db))
        photos = {}
        for photo_id, meter_key in photo_rows:
            photos.setdefault(meter_key, []).append(
                {"id": photo_id, "url": url_for("ad_photo_file", photo_id=photo_id)}
            )
        return render_template(
            "ad/daily.html",
            **page_context_fn(
                "ad_enter",
                entry_date=entry_date,
                entry_label=entry_date.strftime("%A %-d %b %Y"),
                prev_date=(entry_date - timedelta(days=1)).isoformat(),
                next_date=(entry_date + timedelta(days=1)).isoformat(),
                today=date.today().isoformat(),
                is_today=entry_date == date.today(),
                view=view,
                reading_groups=group_fields(READING_FIELDS),
                feed_groups=group_fields(FEED_FIELDS),
                photo_groups=group_fields(PHOTO_METERS),
                reading_inputs=opening_reading_inputs(
                    loaded["reading_inputs"],
                    entry_date,
                    reading_inputs,
                ),
                feed_inputs=feed_inputs if feed_inputs is not None else loaded["feed_inputs"],
                yesterday_inputs=yesterday_inputs,
                has_previous_day=has_previous_day,
                reading_limits=reading_limits,
                calc_kind=calc_kind,
                server_updated_at=loaded["updated_at"],
                due_keys=due_keys,
                due_fields=[READING_BY_KEY[key] for key in due_keys],
                reading_by_key=READING_BY_KEY,
                photos=photos,
                schedule=schedule,
                weekdays=WEEKDAYS,
                cattle_slurry_display=loaded["cattle_slurry_display"],
                total_dry_display=loaded["total_dry_display"],
                has_previous_slurry=loaded["has_previous_slurry"],
                updated_by=loaded["updated_by"],
                has_entry=loaded["has_entry"],
                weekday_name=entry_date.strftime("%A"),
            ),
        )

    def _back(entry_date, view):
        return redirect(url_for("ad_daily", date=entry_date.isoformat(), view=normalize_view(view)))

    @app.route("/ad", methods=["GET", "POST"])
    @permission_required("perm_ad")
    def ad_daily():
        if request.method == "GET":
            try:
                entry_date = _entry_date_from(request.args.get("date"), date.today())
            except AdDailyError as exc:
                flash(str(exc), "error")
                entry_date = date.today()
            return _render(entry_date, request.args.get("view"))

        user = current_user()
        email = user.email if user else ""
        action = request.form.get("action") or "save-day"
        view = request.form.get("view") or "readings"
        try:
            entry_date = _entry_date_from(request.form.get("entry_date") or request.args.get("date"))
        except AdDailyError as exc:
            flash(str(exc), "error")
            return redirect(url_for("ad_daily"))

        if action == "schedule":
            selected = {}
            for field in PHOTO_METERS:
                days = []
                for value in request.form.getlist(f"days_{field.key}"):
                    if str(value).isdigit() and int(value) in range(7):
                        days.append(int(value))
                if days:
                    selected[field.key] = days
            with get_session() as db:
                replace_photo_schedule(db, selected)
            flash("Photo days saved.", "success")
            return _back(entry_date, "photos")

        wants_json = request.form.get("client_save") == "1"
        if "base_updated_at" in request.form:
            base_updated_at = request.form.get("base_updated_at") or ""
        else:
            base_updated_at = None
        queued_at = parse_queued_at(request.form.get("queued_at"))
        with get_session() as db:
            older = queued_copy_is_older(
                db,
                entry_date,
                base_updated_at,
                queued_at=queued_at,
            )
        if older:
            if wants_json:
                return jsonify(
                    {
                        "status": "stale",
                        "saved": False,
                        "message": "These readings are not saved yet.",
                    }
                )
            flash(
                "A newer save of this day is already on the server. The older copy was not applied.",
                "info",
            )
            return _back(entry_date, view)

        saved_photos = 0
        photo_errors = []
        with get_session() as db:
            for field in PHOTO_METERS:
                storage = request.files.get(f"photo_{field.key}")
                if storage is None or not storage.filename:
                    continue
                try:
                    save_photo(
                        db,
                        entry_date,
                        field.key,
                        storage.read(),
                        content_type=storage.mimetype or "",
                        filename=storage.filename or "",
                        created_by=email,
                    )
                    saved_photos += 1
                except AdDailyError as exc:
                    photo_errors.append(f"{field.label}: {exc}")

        try:
            with get_session() as db:
                save_day(
                    db,
                    entry_date,
                    readings=request.form,
                    feeds=request.form,
                    updated_by=email,
                )
        except AdDailyError as exc:
            message = str(exc)
            if saved_photos:
                message = f"{message} The photo was kept. Correct the numbers and save again."
            if wants_json:
                return jsonify({"status": "rejected", "saved": False, "message": message}), 422
            flash(str(exc), "error")
            if saved_photos:
                flash("The photo was kept. Correct the numbers and save again.", "info")
            return _render(
                entry_date,
                view,
                reading_inputs=raw_inputs(READING_FIELDS, request.form),
                feed_inputs=raw_inputs(FEED_FIELDS, request.form),
            )

        if wants_json:
            with get_session() as db:
                updated_at = load_day(db, entry_date)["updated_at"]
            return jsonify(
                {
                    "status": "saved",
                    "saved": True,
                    "message": "These readings are saved.",
                    "updated_at": updated_at,
                    "photo_error": " ".join(photo_errors),
                }
            )

        if photo_errors:
            flash("Saved the numbers. " + " ".join(photo_errors), "error")
        elif saved_photos:
            noun = "photo" if saved_photos == 1 else "photos"
            flash(f"Saved {entry_date.strftime('%-d %b %Y')} and {saved_photos} {noun}.", "success")
        else:
            flash(f"Saved {entry_date.strftime('%-d %b %Y')}.", "success")
        return _back(entry_date, view)

    def _render_enter_feeds(entry_date, *, feed_inputs=None):
        with get_session() as db:
            loaded = load_day(db, entry_date)
            yesterday_total = yesterday_total_dry(db, entry_date)
        return render_template(
            "ad/enter_feeds.html",
            **page_context_fn(
                "ad_enter_feeds",
                entry_date=entry_date,
                entry_label=entry_date.strftime("%A %-d %b %Y"),
                prev_date=(entry_date - timedelta(days=1)).isoformat(),
                next_date=(entry_date + timedelta(days=1)).isoformat(),
                today=date.today().isoformat(),
                is_today=entry_date == date.today(),
                feed_groups=group_fields(FEED_FIELDS),
                feed_inputs=feed_inputs if feed_inputs is not None else loaded["feed_inputs"],
                cattle_slurry_display=loaded["cattle_slurry_display"],
                total_dry_display=loaded["total_dry_display"],
                yesterday_total_dry=yesterday_total,
                previous_slurry_display=loaded["previous_slurry_display"],
                has_previous_slurry=loaded["has_previous_slurry"],
                updated_by=loaded["updated_by"],
                has_feeds=bool(loaded["feeds"]),
            ),
        )

    @app.route("/ad/enter-feeds", methods=["GET", "POST"])
    @permission_required("perm_ad")
    def ad_enter_feeds():
        if request.method == "GET":
            try:
                entry_date = _entry_date_from(request.args.get("date"), date.today())
            except AdDailyError as exc:
                flash(str(exc), "error")
                entry_date = date.today()
            return _render_enter_feeds(entry_date)

        user = current_user()
        email = user.email if user else ""
        try:
            entry_date = _entry_date_from(request.form.get("entry_date") or request.args.get("date"))
        except AdDailyError as exc:
            flash(str(exc), "error")
            return redirect(url_for("ad_enter_feeds"))

        try:
            with get_session() as db:
                # Feeds only. Meter readings on this day stay as they are.
                # Cattle slurry is not an input; it is today's meter minus yesterday's.
                save_day(db, entry_date, feeds=request.form, updated_by=email)
        except AdDailyError as exc:
            flash(str(exc), "error")
            return _render_enter_feeds(
                entry_date,
                feed_inputs=raw_inputs(FEED_FIELDS, request.form),
            )

        flash(f"Saved {entry_date.strftime('%-d %b %Y')}.", "success")
        return redirect(url_for("ad_enter_feeds", date=entry_date.isoformat()))

    def _readings_mode():
        return "actual" if request.args.get("mode") == "actual" else "calculated"

    def _render_sheet(kind):
        endpoint = "ad_readings" if kind == "readings" else "ad_feeds"
        title = "Daily Readings" if kind == "readings" else "Daily Feeds"
        with get_session() as db:
            window = resolve_sheet_window(
                db,
                request.args.get("from"),
                request.args.get("to"),
            )
            ad_sheet = load_sheet(db, window["end"], start_date=window["start"])
        return render_template(
            "ad/sheet.html",
            **page_context_fn(
                endpoint,
                sheet_kind=kind,
                sheet_title=title,
                sheet_endpoint=endpoint,
                ad_sheet=ad_sheet,
                reading_rows=reading_sheet_rows(),
                slider=window,
                readings_mode=_readings_mode() if kind == "readings" else "",
            ),
        )

    @app.route("/ad/dashboard")
    @permission_required("perm_ad")
    def ad_dashboard():
        with get_session() as db:
            board = reading_dashboard(db)
            heat = heat_balance_chart(db, request.args.get("from"), request.args.get("to"))
        return render_template(
            "ad/dashboard.html",
            **page_context_fn("ad_dashboard", ad_dashboard=board, ad_heat=heat),
        )

    def _render_parameters(values):
        return render_template(
            "ad/parameters.html",
            **page_context_fn(
                "ad_parameters",
                parameter_rows=parameter_editor_rows(values),
            ),
        )

    @app.route("/ad/parameters", methods=["GET", "POST"])
    @permission_required("perm_ad")
    def ad_parameters():
        if request.method == "POST":
            user = current_user()
            email = user.email if user else ""
            try:
                with get_session() as db:
                    save_reading_parameters(db, request.form, updated_by=email)
            except AdDailyError as exc:
                flash(str(exc), "error")
                return _render_parameters(parameter_inputs_from_form(request.form))
            flash("Parameters saved.", "success")
            return redirect(url_for("ad_parameters"))
        with get_session() as db:
            stored = load_reading_parameters(db)
        return _render_parameters(parameter_inputs_from_store(stored))

    def _render_costs(rows):
        return render_template(
            "ad/costs.html",
            **page_context_fn("ad_costs", cost_rows=rows),
        )

    @app.route("/ad/costs", methods=["GET", "POST"])
    @permission_required("perm_ad")
    def ad_costs():
        if request.method == "POST":
            user = current_user()
            email = user.email if user else ""
            try:
                with get_session() as db:
                    save_feed_prices(db, request.form, updated_by=email)
            except AdDailyError as exc:
                flash(str(exc), "error")
                return _render_costs(feed_price_rows_from_form(request.form))
            flash("Prices saved.", "success")
            return redirect(url_for("ad_costs"))
        with get_session() as db:
            rows = feed_price_editor_rows(db)
        return _render_costs(rows)

    def _sheet_page(kind):
        return _render_sheet(kind)

    @app.route("/ad/readings")
    @permission_required("perm_ad")
    def ad_readings():
        return _sheet_page("readings")

    @app.route("/ad/feeds")
    @permission_required("perm_ad")
    def ad_feeds():
        return _sheet_page("feeds")

    @app.route("/ad/photos/<int:photo_id>")
    @permission_required("perm_ad")
    def ad_photo_file(photo_id):
        with get_session() as db:
            photo = db.get(AdMeterPhoto, photo_id)
            if photo is None:
                abort(404)
            payload = bytes(photo.image)
            content_type = photo.content_type or "image/jpeg"
        return Response(payload, mimetype=content_type, headers={"Cache-Control": "private, max-age=3600"})

    @app.route("/ad/photos/<int:photo_id>/delete", methods=["POST"])
    @permission_required("perm_ad")
    def ad_photo_delete(photo_id):
        view = request.form.get("view") or "readings"
        with get_session() as db:
            entry_date = delete_photo(db, photo_id)
        if entry_date is None:
            abort(404)
        flash("Photo removed.", "success")
        return _back(entry_date, view)

    @app.route("/ad/photos/export")
    @permission_required("perm_ad")
    def ad_photo_export():
        meter_key = (request.args.get("meter") or "").strip() or None
        try:
            on_date = _entry_date_from(request.args.get("date")) if request.args.get("date") else None
            start = _entry_date_from(request.args.get("start")) if request.args.get("start") else None
            end = _entry_date_from(request.args.get("end")) if request.args.get("end") else None
            return_date = _entry_date_from(request.args.get("return_date"), date.today())
        except AdDailyError as exc:
            flash(str(exc), "error")
            return redirect(url_for("ad_daily", view="photos"))
        if on_date is None and meter_key is None:
            flash("Choose a day or a meter to download.", "error")
            return _back(return_date, "photos")
        try:
            with get_session() as db:
                payload, filename, count = export_photos_zip(
                    db,
                    on_date=on_date,
                    meter_key=meter_key,
                    start=start,
                    end=end,
                )
        except AdDailyError as exc:
            flash(str(exc), "error")
            return _back(return_date, "photos")
        if count == 0:
            flash("No photos to download for that choice.", "info")
            return _back(on_date or return_date, "photos")
        return Response(
            payload,
            mimetype="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
