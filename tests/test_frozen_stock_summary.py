"""Frozen stock summary counts embryos still in the tank, and the add form starts closed."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="frozen-summary-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.ahdb_bulls import update_current_bulls  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.database import AhdbBull, EmbryoBatch, EmbryoImplant, GenomicResult, get_session, init_db  # noqa: E402
from services.embryos import (  # noqa: E402
    add_frozen_recipient,
    create_flush,
    create_stock,
    list_flushes,
    list_stock,
    save_flush_counts,
    save_frozen_counts,
    stock_summary,
)


def _freeze(session, batch_id: int, grade_1: int, grade_2: int) -> None:
    counts = {"grade_1": str(grade_1), "grade_2": str(grade_2), "unfertilised": "0"}
    save_flush_counts(session, batch_id, counts)
    save_frozen_counts(
        session,
        batch_id,
        {"frozen_grade_1": str(grade_1), "frozen_grade_2": str(grade_2)},
    )


class FrozenStockSummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="frozen-summary@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True, "perm_home": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "frozen-summary@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def setUp(self):
        init_db()
        with get_session() as session:
            session.query(EmbryoImplant).delete()
            session.query(EmbryoBatch).delete()
            session.query(AhdbBull).delete()
            session.query(GenomicResult).delete()
            session.add_all(
                [
                    AhdbBull(
                        list_type="genomic",
                        hbn="HB1",
                        bull_name="PEAK ALTASPRING",
                        bull_name_full="PEAK ALTASPRING",
                        rank=1,
                        pli=200,
                        milk_kg=100,
                        fat_pct=0.20,
                        protein_pct=0.15,
                        lifespan_days=50,
                    ),
                    AhdbBull(
                        list_type="proven",
                        hbn="HB2",
                        bull_name="RIVER BOY",
                        bull_name_full="RIVER BOY",
                        rank=2,
                        pli=100,
                        milk_kg=50,
                        fat_pct=0.30,
                        protein_pct=0.25,
                        lifespan_days=20,
                    ),
                ]
            )
            session.add(
                GenomicResult(
                    hbn="123456789012",
                    visual_id="4521",
                    animal_name="Willow",
                    pli=400,
                    milk_kg=200,
                    fat_pct=0.10,
                    protein_pct=0.05,
                    life_span=100,
                )
            )
            session.flush()
            update_current_bulls(session, ["HB1", "HB2"], [])
            main = create_flush(
                session,
                {
                    "dam": "4521",
                    "sire_1": "PEAK ALTASPRING",
                    "sire_1_hbn": "HB1",
                    "sire_2": "RIVER BOY",
                    "sire_2_hbn": "HB2",
                    "flush_date": "2026-12-01",
                },
            )
            _freeze(session, main.id, 3, 1)
            other = create_flush(
                session,
                {
                    "dam": "OTHER",
                    "sire_1": "PEAK ALTASPRING",
                    "sire_1_hbn": "HB1",
                    "flush_date": "2026-12-02",
                },
            )
            _freeze(session, other.id, 0, 4)
            used = create_flush(
                session,
                {
                    "dam": "USED",
                    "sire_1": "PEAK ALTASPRING",
                    "sire_1_hbn": "HB1",
                    "flush_date": "2026-11-01",
                },
            )
            _freeze(session, used.id, 1, 0)
            add_frozen_recipient(
                session,
                used.id,
                {"recipient_id": "9001", "implant_date": "2026-12-03"},
            )
            create_stock(
                session,
                {
                    "kind": "purchased",
                    "dam": "OUTSIDE",
                    "sire_1": "RIVER BOY",
                    "sire_1_hbn": "",
                    "sire_2": "",
                    "sire_2_hbn": "",
                    "grade_1": "2",
                    "grade_2": "0",
                    "event_date": "2026-12-04",
                    "note": "",
                },
            )

    def test_summary_counts_tank_batches_and_not_the_dam_id(self):
        rows = [
            {
                "dam": "30833",
                "kind": "existing",
                "frozen_left": 4,
                "frozen_left_1": 3,
                "frozen_left_2": 1,
            },
            {
                "dam": "32424",
                "kind": "existing",
                "frozen_left": 2,
                "frozen_left_1": 0,
                "frozen_left_2": 2,
            },
            {
                "dam": "USED",
                "kind": "flush",
                "frozen_left": 0,
                "frozen_left_1": 0,
                "frozen_left_2": 0,
            },
        ]
        self.assertEqual(stock_summary(rows), {"embryos": 6, "flushes": 2})

    def test_summary_counts_embryos_still_in_stock_and_their_flushes(self):
        with get_session() as session:
            rows = list_stock(session)
            summary = stock_summary(rows)
            _planned, recorded = list_flushes(session)
        # 4521 has 4 left, OTHER has 4, purchased OUTSIDE has 2. USED is implanted.
        self.assertEqual(summary["embryos"], 10)
        self.assertEqual(summary["flushes"], 3)
        self.assertNotIn("grade_1", summary)
        self.assertNotIn("matings", summary)
        flush = next(item for item in recorded if item["dam"] == "4521")
        stock = next(item for item in rows if item["dam"] == "4521")
        self.assertEqual(stock["parent_averages"], flush["parent_averages"])
        self.assertEqual(
            [trait["value"] for trait in stock["parent_averages"][0]["traits"]],
            ["£300", "150kg", "0.15%", "0.10%", "75"],
        )
        self.assertFalse(any(item["dam"] == "USED" for item in rows))
        self.assertTrue(any(item["dam"] == "OUTSIDE" and item["kind"] == "purchased" for item in rows))

    def test_frozen_stock_page_hides_the_form_and_shows_the_summary(self):
        page = self.client.get("/genetics/frozen-stock")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('id="addStockPanel" hidden', html)
        self.assertIn('id="openAddStock"', html)
        self.assertIn(">Add stock</button>", html)
        self.assertIn('id="cancelAddStock">Cancel</button>', html)
        self.assertIn('type="button" id="cancelAddStock"', html)
        self.assertIn('id="stockEmbryos">10</span>', html)
        self.assertIn('id="stockFlushes">3</span>', html)
        self.assertNotIn("stockGrade1", html)
        self.assertNotIn("stockGrade2", html)
        summary_html = html.split('id="stockSummary"', 1)[1].split("</article>", 1)[0]
        self.assertNotIn("Parent Average:", summary_html)
        self.assertNotIn("4521", summary_html)
        self.assertNotIn("PEAK ALTASPRING", summary_html)
        self.assertNotIn("OUTSIDE", summary_html)
        self.assertNotIn("OTHER", summary_html)
        self.assertNotIn(">Grade 1</span>", summary_html)
        self.assertNotIn(">Grade 2</span>", summary_html)
        cards = html.split('<article class="embryo-card">')
        willow = next(card for card in cards if ">4521</p>" in card)
        self.assertIn("Parent Average:", willow)
        self.assertIn("PLI £300", willow)
        self.assertIn("Milk 150kg", willow)
        self.assertIn(">PEAK ALTASPRING</a>", willow)
        self.assertIn(">RIVER BOY</a>", willow)
        other = next(card for card in cards if ">OTHER</p>" in card)
        self.assertNotIn("Parent Average:", other)
        self.assertNotIn(">USED</p>", html)
        self.assertIn(">4521</p>", html)
        self.assertIn(">OTHER</p>", html)
        self.assertIn(">OUTSIDE</p>", html)

    def test_fully_implanted_stock_leaves_the_page_and_remaining_stock_stays(self):
        with get_session() as session:
            create_stock(
                session,
                {
                    "kind": "existing",
                    "dam": "33390",
                    "sire_1": "PEAK ALTASPRING",
                    "sire_1_hbn": "HB1",
                    "sire_2": "",
                    "sire_2_hbn": "",
                    "grade_1": "1",
                    "grade_2": "1",
                    "event_date": "2026-12-05",
                    "note": "",
                },
            )
            create_stock(
                session,
                {
                    "kind": "existing",
                    "dam": "34472",
                    "sire_1": "RIVER BOY",
                    "sire_1_hbn": "HB2",
                    "sire_2": "",
                    "sire_2_hbn": "",
                    "grade_1": "0",
                    "grade_2": "2",
                    "event_date": "2026-12-06",
                    "note": "",
                },
            )
            tank_id = session.query(EmbryoBatch).filter_by(dam="33390").one().id
            leftover_id = session.query(EmbryoBatch).filter_by(dam="34472").one().id
        for batch_id, recipient_id, implant_date in (
            (tank_id, "9101", "2026-12-07"),
            (tank_id, "9102", "2026-12-08"),
            (leftover_id, "9103", "2026-12-09"),
        ):
            implanted = self.client.post(
                "/genetics/frozen-stock",
                data={
                    "action": "implant",
                    "batch_id": str(batch_id),
                    "recipient_id": recipient_id,
                    "implant_date": implant_date,
                },
                follow_redirects=False,
            )
            self.assertEqual(implanted.status_code, 302)
        with get_session() as session:
            rows = list_stock(session)
        empty = next((item for item in rows if item["dam"] == "33390"), None)
        remaining = next(item for item in rows if item["dam"] == "34472")
        self.assertIsNone(empty)
        self.assertEqual(remaining["frozen_left_1"], 0)
        self.assertEqual(remaining["frozen_left_2"], 1)
        self.assertEqual(remaining["frozen_left"], 1)

        page = self.client.get("/genetics/frozen-stock")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertNotIn(">33390</p>", html)
        self.assertNotIn(">9101</strong>", html)
        self.assertNotIn(">9102</strong>", html)
        self.assertIn(">34472</p>", html)
        leftover_card = next(
            card for card in html.split('<article class="embryo-card">') if ">34472</p>" in card
        )
        self.assertIn(">Grade 1 left</span>", leftover_card)
        self.assertIn('class="stock-count is-empty">0</span>', leftover_card)
        self.assertIn(">Grade 2 left</span>", leftover_card)
        self.assertRegex(leftover_card, r'class="stock-count\s*">1</span>')
        self.assertIn(">9103</strong>", leftover_card)
        self.assertNotIn(">USED</p>", html)
        self.assertIn(">4521</p>", html)

    def test_flushes_heading_is_upcoming_flushes(self):
        page = self.client.get("/genetics/flushes")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("<h1 class=\"page-title\">Upcoming flushes</h1>", html)
        self.assertIn("<title>Upcoming flushes ·", html)
        self.assertIn('href="/genetics/flushes"', html)
        self.assertIn("Flushes already recorded", html)
        self.assertRegex(html, r'href="/genetics/flushes"\s*>\s*Upcoming flushes\s*</a>')
        self.assertNotRegex(html, r'href="/genetics/flushes"\s*>\s*Flushes\s*</a>')
        self.assertNotIn('<h1 class="page-title">Flushes</h1>', html)

    def test_flush_animals_open_proofs_and_back_returns_to_that_flush(self):
        with get_session() as session:
            genomic = session.query(GenomicResult).filter_by(hbn="123456789012").one()
            genomic.eartag = "UK123456789012"
            named = EmbryoBatch(
                kind="flush",
                dam="Willow",
                sire_1="NOT ON THE LIST",
                event_date=dt.date(2026, 12, 20),
                frozen_grade_1=0,
                frozen_grade_2=0,
                freeze_confirmed=False,
            )
            session.add(named)
            session.flush()
            tagged = create_flush(
                session,
                {
                    "dam": "UK123456789012",
                    "sire_1": "PEAK ALTASPRING",
                    "sire_1_hbn": "HB1",
                    "flush_date": "2026-12-21",
                },
            )
            averaged = create_flush(
                session,
                {
                    "dam": "4521",
                    "sire_1": "PEAK ALTASPRING",
                    "sire_1_hbn": "HB1",
                    "sire_2": "RIVER BOY",
                    "sire_2_hbn": "HB2",
                    "flush_date": "2026-12-22",
                },
            )
            planned, recorded = list_flushes(session)
        by_id = {item["id"]: item for item in planned}
        self.assertEqual(by_id[named.id]["dam_hbn"], "123456789012")
        self.assertEqual(by_id[named.id]["sire_1_hbn"], "")
        self.assertEqual(by_id[tagged.id]["dam_hbn"], "123456789012")
        self.assertEqual(by_id[averaged.id]["dam_hbn"], "123456789012")
        main = next(item for item in recorded if item["dam"] == "4521")
        self.assertEqual(main["dam_hbn"], "123456789012")
        self.assertEqual(next(item for item in recorded if item["dam"] == "OTHER")["dam_hbn"], "")

        page = self.client.get("/genetics/flushes")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True).split('<div class="embryo-page">', 1)[1]
        female = 'href="/genetics/proof/female/123456789012?from=flushes"'
        bull_1 = 'href="/genetics/proof/bull/HB1?from=flushes"'
        bull_2 = 'href="/genetics/proof/bull/HB2?from=flushes"'
        self.assertIn(female, html)
        self.assertIn(bull_1, html)
        self.assertIn(bull_2, html)
        self.assertIn(">Willow</a>", html)
        self.assertIn(">UK123456789012</a>", html)
        self.assertNotIn("/genetics/females?", html)
        self.assertNotIn("/genetics/bull-search?", html)
        self.assertNotRegex(html, r">OTHER</a>")
        self.assertNotRegex(html, r">USED</a>")
        self.assertIn("<strong>NOT ON THE LIST</strong>", html)
        card = next(
            part
            for part in html.split('<article class="embryo-card">')
            if "Parent Average:" in part and ">4521</a>" in part
        )
        self.assertIn(female, card)
        self.assertIn(bull_1, card)
        self.assertIn(bull_2, card)

        batch = main["id"]
        day = self.client.get(f"/genetics/flushes/{batch}")
        self.assertEqual(day.status_code, 200)
        day_html = day.get_data(as_text=True).split('<div class="embryo-page">', 1)[1]
        self.assertIn(
            f'href="/genetics/proof/female/123456789012?from=flush-day&amp;batch={batch}"',
            day_html,
        )
        self.assertIn(
            f'href="/genetics/proof/bull/HB1?from=flush-day&amp;batch={batch}"',
            day_html,
        )
        self.assertIn(
            f'href="/genetics/proof/bull/HB2?from=flush-day&amp;batch={batch}"',
            day_html,
        )
        self.assertNotIn("/genetics/females?", day_html)
        self.assertNotIn("/genetics/bull-search?", day_html)
        self.assertNotIn("from=flushes", day_html)

        from_list = self.client.get("/genetics/proof/female/123456789012?from=flushes")
        self.assertEqual(from_list.status_code, 200)
        list_proof = from_list.get_data(as_text=True)
        self.assertIn('class="btn proof-back" href="/genetics/flushes"', list_proof)
        self.assertIn("Back to Upcoming flushes", list_proof)
        self.assertNotIn("Back to Females", list_proof)

        from_day = self.client.get(f"/genetics/proof/bull/HB1?from=flush-day&batch={batch}")
        self.assertEqual(from_day.status_code, 200)
        day_proof = from_day.get_data(as_text=True)
        self.assertIn(f'class="btn proof-back" href="/genetics/flushes/{batch}"', day_proof)
        self.assertIn("Back to Flush day", day_proof)
        self.assertNotIn("Back to Bull search", day_proof)

        missing_batch = self.client.get("/genetics/proof/bull/HB1?from=flush-day")
        missing_html = missing_batch.get_data(as_text=True)
        self.assertIn('class="btn proof-back" href="/genetics/flushes"', missing_html)
        self.assertIn("Back to Upcoming flushes", missing_html)
        self.assertNotIn("Back to Bull search", missing_html)

        from_bulls = self.client.get("/genetics/proof/bull/HB1?from=bull-search")
        bulls_html = from_bulls.get_data(as_text=True)
        self.assertIn('class="btn proof-back" href="/genetics/bull-search"', bulls_html)
        self.assertIn("Back to Bull search", bulls_html)

        from_females = self.client.get("/genetics/proof/female/123456789012?from=females")
        females_html = from_females.get_data(as_text=True)
        self.assertIn('class="btn proof-back" href="/genetics/females"', females_html)
        self.assertIn("Back to Females", females_html)

        from_calves = self.client.get("/genetics/proof/female/123456789012?from=embryo-calves")
        calves_html = from_calves.get_data(as_text=True)
        self.assertIn('class="btn proof-back" href="/genetics/embryo-calves"', calves_html)
        self.assertIn("Back to Embryo calves", calves_html)


if __name__ == "__main__":
    unittest.main()
