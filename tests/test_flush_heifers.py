"""Flush Heifers list, planned cards, and Current bulls sire dropdowns."""

from __future__ import annotations

import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="flush-heifers-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.ahdb_bulls import update_current_bulls  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.database import (  # noqa: E402
    AhdbBull,
    AppSetting,
    EmbryoBatch,
    GenomicResult,
    get_session,
    init_db,
)
from services.embryos import create_flush, list_flushes, update_flush_plan  # noqa: E402
from services.female_genomics import list_females  # noqa: E402
from services.flush_heifers import (  # noqa: E402
    FLUSH_HEIFERS_KEY,
    create_flush_cards,
    load_flush_heifers,
    upcoming_flush_hbns,
    update_flush_heifers,
)


class FlushHeiferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="flush-heifers@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True, "perm_home": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "flush-heifers@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def setUp(self):
        init_db()
        with get_session() as session:
            session.query(EmbryoBatch).delete()
            session.query(AhdbBull).delete()
            session.query(GenomicResult).delete()
            session.query(AppSetting).filter(
                AppSetting.key.in_(["genetics.current_bulls", FLUSH_HEIFERS_KEY])
            ).delete(synchronize_session=False)
            session.add_all(
                [
                    GenomicResult(hbn="111111111111", visual_id="4521", animal_name="Willow"),
                    GenomicResult(hbn="222222222222", visual_id="4522", animal_name="Hazel"),
                    GenomicResult(hbn="333333333333", visual_id="4523", animal_name="Ivy"),
                    AhdbBull(
                        list_type="genomic",
                        hbn="HB1",
                        bull_name="PEAK ALTASPRING",
                        bull_name_full="PEAK ALTASPRING",
                        rank=1,
                    ),
                    AhdbBull(
                        list_type="proven",
                        hbn="HB2",
                        bull_name="RIVER BOY",
                        bull_name_full="RIVER BOY",
                        rank=2,
                    ),
                    AhdbBull(
                        list_type="genomic",
                        hbn="HB3",
                        bull_name="NOT CURRENT",
                        bull_name_full="NOT CURRENT",
                        rank=3,
                    ),
                ]
            )
            session.flush()
            update_current_bulls(session, ["HB1", "HB2"], [])

    def test_females_page_has_flush_heifers_controls(self):
        html = self.client.get("/genetics/females").get_data(as_text=True)
        self.assertIn('id="flush-heifers-btn"', html)
        self.assertIn("Flush Heifers", html)
        self.assertIn('id="add-flush-heifers-btn"', html)
        self.assertIn('id="setup-flush-btn"', html)
        calves = self.client.get("/genetics/embryo-calves").get_data(as_text=True)
        self.assertNotIn('id="flush-heifers-btn"', calves)
        script_response = self.client.get("/static/js/females.js")
        script = script_response.get_data(as_text=True)
        script_response.close()
        self.assertIn("Tick the heifers to add, then choose Add to Flush Heifers again.", script)
        self.assertIn("Tick the heifers to flush, then choose Set Up Flush again.", script)
        self.assertIn('{ key: "on_flush", label: "On Flush", type: "tick" }', script)
        self.assertIn('label: "Visual ID", type: "text" },\n  { key: "on_flush"', script)
        self.assertIn('{ key: "herd_farm", label: "Farm", type: "text" }', script)
        self.assertIn("On Flush shows a green tick when the heifer has an upcoming flush.", html)
        self.assertNotIn("Farm is the DairyComp herd", html)
        self.assertIn("Farm is the DairyComp herd", calves)

    def test_saving_flush_heifers_keeps_ticked_animals_across_pages(self):
        with get_session() as session:
            update_flush_heifers(session, ["111111111111"], [])
            update_flush_heifers(session, ["222222222222"], [])
            self.assertEqual(load_flush_heifers(session), ["111111111111", "222222222222"])
            self.assertEqual(
                list_females(session)["flush_heifers"],
                ["111111111111", "222222222222"],
            )
        saved = self.client.put(
            "/genetics/api/females/flush-heifers",
            json={"add": ["333333333333"], "remove": []},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(
            saved.get_json()["flush_heifers"],
            ["111111111111", "222222222222", "333333333333"],
        )

    def test_setup_flush_creates_one_card_per_heifer_without_a_sire(self):
        with get_session() as session:
            update_flush_heifers(session, ["111111111111", "222222222222"], [])
        created = self.client.post(
            "/genetics/api/females/setup-flush",
            json={"hbns": ["111111111111", "222222222222"], "flush_date": "2026-12-22"},
        )
        self.assertEqual(created.status_code, 200)
        payload = created.get_json()
        self.assertEqual(payload["created"], 2)
        with get_session() as session:
            planned, recorded = list_flushes(session)
        self.assertEqual(recorded, [])
        self.assertEqual({item["dam"] for item in planned}, {"4521", "4522"})
        self.assertTrue(all(item["event_date"] == "2026-12-22" for item in planned))
        self.assertTrue(all(item["sire_1"] == "" for item in planned))
        html = self.client.get("/genetics/flushes").get_data(as_text=True)
        self.assertIn("No sire yet. Edit to choose a current bull.", html)
        self.assertIn("4521", html)
        self.assertIn("4522", html)

    def test_on_flush_ticks_heifers_with_an_upcoming_flush(self):
        with get_session() as session:
            before = {row["hbn"]: row["on_flush"] for row in list_females(session)["rows"]}
            self.assertEqual(before["111111111111"], False)
            self.assertEqual(before["222222222222"], False)
            update_flush_heifers(session, ["111111111111", "222222222222"], [])
            create_flush_cards(session, ["111111111111"], "2026-12-22")
            after = {row["hbn"]: row["on_flush"] for row in list_females(session)["rows"]}
            self.assertEqual(after["111111111111"], True)
            self.assertEqual(after["222222222222"], False)
            self.assertEqual(after["333333333333"], False)
            self.assertEqual(upcoming_flush_hbns(session), {"111111111111"})
        payload = self.client.get("/genetics/api/females").get_json()
        flags = {row["hbn"]: row["on_flush"] for row in payload["rows"]}
        self.assertTrue(flags["111111111111"])
        self.assertFalse(flags["222222222222"])
        created = self.client.post(
            "/genetics/api/females/setup-flush",
            json={"hbns": ["222222222222"], "flush_date": "2026-12-23"},
        )
        self.assertEqual(created.status_code, 200)
        flags = {row["hbn"]: row["on_flush"] for row in created.get_json()["rows"]}
        self.assertTrue(flags["111111111111"])
        self.assertTrue(flags["222222222222"])
        self.assertFalse(flags["333333333333"])

    def test_flush_sire_dropdown_lists_only_current_bulls(self):
        html = self.client.get("/genetics/flushes").get_data(as_text=True)
        self.assertIn('<select name="sire_1_hbn"', html)
        self.assertIn(">PEAK ALTASPRING</option>", html)
        self.assertIn(">RIVER BOY</option>", html)
        self.assertNotIn("NOT CURRENT", html)
        self.assertNotIn("data-sire-input", html)
        self.assertNotIn("embryo_sire_picker.js", html)

        with get_session() as session:
            update_flush_heifers(session, ["111111111111"], [])
            create_flush_cards(session, ["111111111111"], "2026-12-22")
            planned, _recorded = list_flushes(session)
            batch_id = planned[0]["id"]
        edit = self.client.get(f"/genetics/flushes/{batch_id}/edit").get_data(as_text=True)
        self.assertIn('<select name="sire_1_hbn"', edit)
        self.assertIn(">PEAK ALTASPRING</option>", edit)
        self.assertNotIn("NOT CURRENT", edit)
        day = self.client.get(f"/genetics/flushes/{batch_id}").get_data(as_text=True)
        self.assertIn('<select name="sire_1_hbn"', day)
        self.assertNotIn("data-sire-input", day)

        saved = self.client.post(
            f"/genetics/flushes/{batch_id}/edit",
            data={
                "action": "plan",
                "dam": "4521",
                "flush_date": "2026-12-22",
                "sire_1_hbn": "HB1",
                "sire_2_hbn": "HB2",
            },
            follow_redirects=True,
        )
        self.assertEqual(saved.status_code, 200)
        page = saved.get_data(as_text=True)
        self.assertIn("PEAK ALTASPRING", page)
        self.assertIn("RIVER BOY", page)
        with get_session() as session:
            planned, _recorded = list_flushes(session)
        self.assertEqual(planned[0]["sire_1_hbn"], "HB1")
        self.assertEqual(planned[0]["sire_2_hbn"], "HB2")

    def test_a_bull_outside_current_bulls_cannot_be_saved_on_a_flush(self):
        with get_session() as session:
            with self.assertRaises(ValueError):
                create_flush(
                    session,
                    {"dam": "4521", "sire_1_hbn": "HB3", "flush_date": "2026-12-22"},
                )
            batch = create_flush(
                session,
                {"dam": "4521", "sire_1_hbn": "HB1", "flush_date": "2026-12-22"},
            )
            with self.assertRaises(ValueError):
                update_flush_plan(
                    session,
                    batch.id,
                    {
                        "dam": "4521",
                        "flush_date": "2026-12-22",
                        "sire_1_hbn": "HB3",
                    },
                )
