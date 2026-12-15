"""Render's health check must return without using a worker's database session.

Sync workers queued /health behind a slow page. The check then waited more
than 5 seconds and Render restarted the instance.
"""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="health-check-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.database import get_session  # noqa: E402
from sqlalchemy import text  # noqa: E402


class HealthCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
        import services.database as database

        if database._engine is not None:
            database._engine.dispose()
        database._engine = None
        database._SessionLocal = None
        database.init_db()
        cls.client = dashboard.app.test_client()

    def test_health_does_no_database_or_login_work(self):
        with (
            patch.object(dashboard, "_ensure_database") as ensure,
            patch.object(dashboard, "current_user") as current_user,
            patch("services.database.health_check") as check,
            patch("services.database.get_session") as session,
        ):
            response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["status"], "ok")
        self.assertIn("timestamp", body)
        ensure.assert_not_called()
        current_user.assert_not_called()
        check.assert_not_called()
        session.assert_not_called()

    def test_health_is_public(self):
        response = dashboard.app.test_client().get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "ok")

    def test_each_thread_opens_its_own_session(self):
        seen: list[int] = []
        errors: list[BaseException] = []

        def work() -> None:
            try:
                with get_session() as db:
                    seen.append(id(db))
                    db.execute(text("SELECT 1"))
            except BaseException as exc:  # noqa: BLE001 - report it to the test
                errors.append(exc)

        threads = [threading.Thread(target=work) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(seen), 4)
        self.assertEqual(len(set(seen)), 4)

    def test_postgres_pool_fits_the_threaded_workers(self):
        from services.database import POSTGRES_MAX_OVERFLOW, POSTGRES_POOL_SIZE, _pool_kwargs

        self.assertEqual(_pool_kwargs("sqlite:///local.db"), {})
        self.assertEqual(
            _pool_kwargs("postgresql://dairy:secret@dpg-example/dairy"),
            {"pool_size": POSTGRES_POOL_SIZE, "max_overflow": POSTGRES_MAX_OVERFLOW},
        )
        # Two processes, and room left under the 100-connection plan limit.
        per_worker = POSTGRES_POOL_SIZE + POSTGRES_MAX_OVERFLOW
        self.assertEqual(per_worker, 8)
        self.assertLess(2 * per_worker, 100)

    def test_start_command_uses_threaded_workers(self):
        root = Path(__file__).resolve().parents[1]
        command = (
            "gunicorn app:app --bind 0.0.0.0:$PORT --timeout 180 "
            "--workers 1 --worker-class gthread --threads 4 "
            "--max-requests 200 --max-requests-jitter 40"
        )
        blueprint = (root / "render.yaml").read_text(encoding="utf-8")
        deploy = (root / "DEPLOY.md").read_text(encoding="utf-8")
        self.assertIn(command, blueprint)
        self.assertIn(command, deploy)
        feed = blueprint.split("name: fetch-feedlync-feed", 1)[1].split("envVars:", 1)[0]
        self.assertIn('schedule: "0 4 * * *"', feed)
