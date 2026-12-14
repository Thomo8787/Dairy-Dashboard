"""Opening a Health tile must not build every year of events on the first ask."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_fd, _DB_PATH = tempfile.mkstemp(prefix="events-preview-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

import services.database as database  # noqa: E402

if database._engine is not None:
    database._engine.dispose()
database._engine = None
database._SessionLocal = None

from sqlalchemy import delete, event  # noqa: E402

from services.auth import create_user  # noqa: E402
from services.database import CowEvent, get_engine, get_session, init_db  # noqa: E402
from services.events_common import build_events_page_report  # noqa: E402


class EventsReportPreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        init_db()
        with get_session() as session:
            session.execute(delete(CowEvent))
            today = dt.date.today()
            for days_ago, cow_id, lact in (
                (10, "heifer", 0),
                (10, "cow", 2),
                (800, "old-heifer", 0),
            ):
                day = today - dt.timedelta(days=days_ago)
                session.add(
                    CowEvent(
                        cow_id=cow_id,
                        event="PNEU",
                        event_date=day,
                        bdat=day - dt.timedelta(days=200 if lact == 0 else 1400),
                        lact=lact,
                        farm="ALH",
                        cbrd=1,
                        gndr="F",
                        month_label=day.strftime("%b-%y"),
                    )
                )

    def test_first_ask_returns_the_slider_and_no_rows(self) -> None:
        statements: list[str] = []

        def before_cursor(conn, cursor, statement, parameters, context, executemany) -> None:
            statements.append(statement)

        engine = get_engine()
        event.listen(engine, "before_cursor_execute", before_cursor)
        try:
            with get_session() as session:
                preview = build_events_page_report(
                    session,
                    page_slug="disease",
                    farms=["ALH"],
                    disease="PNEU",
                    stock_groups=["youngstock"],
                    defer_body=True,
                )
        finally:
            event.remove(engine, "before_cursor_execute", before_cursor)

        self.assertIsNotNone(preview["date_bounds"])
        self.assertEqual(preview["rows"], [])
        self.assertEqual(preview["grand_total"]["total"], 0)
        queried = "\n".join(statements).lower()
        self.assertNotIn("cow_id", queried)

    def test_dated_youngstock_ask_keeps_the_heifer_and_limits_lactation(self) -> None:
        statements: list[str] = []

        def before_cursor(conn, cursor, statement, parameters, context, executemany) -> None:
            statements.append(statement)

        today = dt.date.today()
        engine = get_engine()
        event.listen(engine, "before_cursor_execute", before_cursor)
        try:
            with get_session() as session:
                report = build_events_page_report(
                    session,
                    page_slug="disease",
                    farms=["ALH"],
                    disease="PNEU",
                    stock_groups=["youngstock"],
                    event_from=today - dt.timedelta(days=30),
                    event_to=today,
                )
        finally:
            event.remove(engine, "before_cursor_execute", before_cursor)

        self.assertEqual(report["grand_total"]["total"], 1)
        queried = "\n".join(statements).lower()
        self.assertIn("lact", queried)

    def test_tile_page_and_first_api_ask_stay_up(self) -> None:
        import app as dashboard

        with get_session() as session:
            from services.auth import get_user_by_email

            if get_user_by_email("tile-502@example.com") is None:
                create_user(
                    email="tile-502@example.com",
                    password="test-pass-123",
                    permissions={"perm_events": True, "perm_home": True},
                )
        client = dashboard.app.test_client()
        login = client.post(
            "/login",
            data={"email": "tile-502@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        page = client.get("/events/disease?disease=PNEU&stock=youngstock")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Try again", html)
        self.assertIn("youngstock", html)
        first = client.get("/events/api/disease?disease=PNEU&stock=youngstock")
        self.assertEqual(first.status_code, 200)
        payload = first.get_json()
        self.assertEqual(payload["rows"], [])
        self.assertIsNotNone(payload["date_bounds"])
        today = dt.date.today()
        dated = client.get(
            "/events/api/disease?disease=PNEU&stock=youngstock"
            f"&event_from={today - dt.timedelta(days=30):%Y-%m-%d}"
            f"&event_to={today:%Y-%m-%d}"
        )
        self.assertEqual(dated.status_code, 200)
        self.assertEqual(dated.get_json()["grand_total"]["total"], 1)
        gateway = client.get("/static/gateway.html")
        self.assertEqual(gateway.status_code, 200)
        self.assertIn("Refresh", gateway.get_data(as_text=True))

    def test_service_worker_replaces_a_gateway_error_with_refresh(self) -> None:
        source = (ROOT / "static" / "sw.js").read_text(encoding="utf-8")
        page = (ROOT / "static" / "gateway.html").read_text(encoding="utf-8")
        self.assertIn("response.status === 502", source)
        self.assertIn("/static/gateway.html", source)
        self.assertIn("gateway-retry", page)
        self.assertIn("pwa_reload", page)
        self.assertIn('href="/"', page)


if __name__ == "__main__":
    unittest.main()
