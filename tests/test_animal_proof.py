"""A Genetics proof page shows stored figures and leaves the rest blank."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest

from sqlalchemy import select

_fd, _DB_PATH = tempfile.mkstemp(prefix="animal-proof-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.animal_proof import build_bull_proof, build_female_proof, load_animal_proof  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.bull_upload import BULL_UPLOAD_KEY, import_bull_workbook  # noqa: E402
from services.database import AhdbBull, AppSetting, GenomicResult, HerdBirth, get_session, init_db  # noqa: E402


def _find(rows: list[dict], label: str) -> dict:
    for row in rows:
        if row["label"] == label:
            return row
    raise AssertionError(label)


def _html_row(html: str, label: str) -> str:
    needle = f'data-label="{label}"'
    at = html.index(needle)
    start = html.rindex("<li", 0, at)
    return html[start : html.index("</li>", at)]


class ProofFigureTests(unittest.TestCase):
    def test_bull_proof_uses_stored_figures_only(self):
        proof = build_bull_proof(
            AhdbBull(
                list_type="proven",
                hbn="927928915",
                bull_name="HUL-STEIN COWBOY",
                sire_name="PARK",
                pli=512,
                pli_reliability=0.72,
                milk_kg=614,
                fat_kg=43.9,
                fat_pct=0.22,
                protein_kg=26.3,
                protein_pct=0.07,
                feed_advantage=89,
                envirocow=3.3,
                fertility_index=6.1,
                lifespan_days=88,
                direct_ce=1.4,
                maternal_ce=-0.2,
                gestation_length=-1,
                calf_survival=2,
                scc=-20,
                mastitis=-2,
                lameness=0.7,
                digital_dermatitis=-0.2,
                maintenance=-12,
                tb_advantage=2.8,
                healthycow=170,
                type_merit=-0.4,
                udder=0.2,
                legs=-0.2,
            )
        )
        self.assertEqual(proof["title"], "HUL-STEIN COWBOY")
        self.assertEqual(proof["details"], [])
        self.assertIsNone(proof["production"]["dtrs"])
        self.assertIsNone(proof["production"]["herds"])
        self.assertIsNone(proof["conformation"]["dtrs"])
        self.assertIsNone(proof["conformation"]["herds"])
        self.assertIsNone(proof["conformation"]["rel"])

        production = proof["production"]["rows"]
        pli = _find(production, "PLI (£)")
        self.assertEqual(pli["primary"], "512")
        self.assertEqual(pli["rel"], "72")
        milk = _find(production, "Milk (Kgs)")
        self.assertEqual(milk["primary"], "614")
        self.assertIsNone(milk["rel"])
        fat = _find(production, "Fat (Kgs and %)")
        self.assertEqual(fat["primary"], "43.9")
        self.assertIsNone(fat["primary_unit"])
        self.assertEqual(fat["secondary"], "0.22")
        self.assertEqual(fat["secondary_unit"], "%")
        protein = _find(production, "Pro (Kgs and %)")
        self.assertEqual(protein["primary"], "26.3")
        self.assertIsNone(protein["primary_unit"])
        self.assertEqual(protein["secondary"], "0.07")
        feed = _find(production, "FeedAdvantage (Kgs)")
        self.assertEqual(feed["primary"], "89")
        self.assertIsNone(feed["primary_unit"])
        self.assertIsNone(feed["secondary"])
        self.assertIsNone(feed["secondary_unit"])
        self.assertEqual(_find(production, "EnviroCow")["primary"], "3.3")
        labels = [row["label"] for row in production]
        self.assertNotIn("ACI", labels)
        self.assertNotIn("SCI", labels)
        self.assertIsNone(proof["custom_index"])
        self.assertEqual([row["label"] for row in proof["pedigree"]], ["SIRE", "MGS", "MGGS"])
        pedigree = {row["label"]: row["name"] for row in proof["pedigree"]}
        self.assertEqual(pedigree["SIRE"], "PARK")
        self.assertIsNone(pedigree["MGS"])
        self.assertIsNone(pedigree["MGGS"])

        management = proof["management"]["rows"]
        fertility = _find(management, "Dtr Fertility")
        self.assertEqual(fertility["value"], "+6.1")
        self.assertEqual(fertility["word"], "Above Ave")
        self.assertEqual(fertility["side"], "pos")
        self.assertEqual(fertility["width"], 15.25)
        self.assertEqual(_find(management, "Lifespan (Days)")["word"], "Above Ave")
        self.assertEqual(_find(management, "Direct CE")["word"], "Easy")
        self.assertEqual(_find(management, "Maternal CE")["word"], "Difficult")
        gest = _find(management, "Gest Len (d)")
        self.assertEqual(gest["word"], "Short")
        self.assertEqual(gest["side"], "pos")
        self.assertEqual(_find(management, "Calf Survival")["word"], "Improver")
        scc = _find(management, "SCC")
        self.assertEqual(scc["word"], "Improver")
        self.assertEqual(scc["side"], "pos")
        mastitis = _find(management, "Mastitis")
        self.assertEqual(mastitis["word"], "Improver")
        self.assertEqual(mastitis["side"], "pos")
        self.assertEqual(_find(management, "Lameness")["word"], "Improver")
        self.assertEqual(_find(management, "Digital Dermatitis")["side"], "neg")
        self.assertEqual(_find(management, "Maternal CE")["side"], "neg")
        maintenance = _find(management, "Maintenance")
        self.assertEqual(maintenance["value"], "-12")
        self.assertEqual(maintenance["word"], "Reduced Size")
        self.assertEqual(maintenance["side"], "pos")
        self.assertEqual(_find(management, "TB Advantage")["word"], "Improver")
        self.assertEqual(_find(management, "Healthy Cow")["word"], "Improver")
        locomotion = _find(management, "Locomotion")
        self.assertIsNone(locomotion["value"])
        self.assertIsNone(locomotion["word"])
        self.assertIsNone(locomotion["side"])
        self.assertIsNone(_find(management, "Temperament")["value"])
        self.assertIsNone(_find(management, "Milk Spd")["value"])
        self.assertIsNone(_find(management, "Condition Score")["value"])

        conformation = proof["conformation"]["rows"]
        type_row = _find(conformation, "Type")
        self.assertEqual(type_row["value"], "-0.4")
        self.assertEqual(type_row["word"], "Poor")
        self.assertTrue(type_row["strong"])
        self.assertEqual(type_row["width"], 10.0)
        mammary = _find(conformation, "Mammary")
        self.assertEqual(mammary["value"], "+0.2")
        self.assertEqual(mammary["word"], "Excellent")
        self.assertTrue(mammary["strong"])
        legs = _find(conformation, "Legs & Feet")
        self.assertEqual(legs["value"], "-0.2")
        self.assertEqual(legs["word"], "Poor")
        self.assertTrue(legs["strong"])
        for label in ("Stature", "Chest Width", "Angularity", "Udder Depth", "Rear Teat Pl"):
            blank = _find(conformation, label)
            self.assertIsNone(blank["value"])
            self.assertIsNone(blank["word"])
            self.assertFalse(blank["strong"])

    def test_lower_is_good_traits_draw_a_negative_number_to_the_right(self):
        proof = build_bull_proof(
            AhdbBull(
                list_type="proven",
                hbn="13",
                bull_name="DIRECTION",
                gestation_length=2,
                scc=-8,
                mastitis=3,
                maintenance=-30,
                fertility_index=-1.5,
                lifespan_days=40,
            )
        )
        management = proof["management"]["rows"]
        gest = _find(management, "Gest Len (d)")
        self.assertEqual(gest["value"], "+2")
        self.assertEqual(gest["word"], "Long")
        self.assertEqual(gest["side"], "neg")
        self.assertEqual(_find(management, "SCC")["side"], "pos")
        self.assertEqual(_find(management, "SCC")["word"], "Improver")
        self.assertEqual(_find(management, "Mastitis")["side"], "neg")
        self.assertEqual(_find(management, "Mastitis")["word"], "Non Improver")
        self.assertEqual(_find(management, "Maintenance")["side"], "pos")
        self.assertEqual(_find(management, "Maintenance")["word"], "Reduced Size")
        self.assertEqual(_find(management, "Dtr Fertility")["side"], "neg")
        self.assertEqual(_find(management, "Lifespan (Days)")["side"], "pos")
        type_row = _find(proof["conformation"]["rows"], "Type")
        self.assertIsNone(type_row["side"])

        female = build_female_proof(
            GenomicResult(
                hbn="14",
                visual_id="14",
                scc=-5,
                mastitis=1,
                traits=json.dumps({"gestation length": -2, "maintenance": 10}),
            )
        )
        female_rows = female["management"]["rows"]
        self.assertEqual(_find(female_rows, "SCC")["side"], "pos")
        self.assertEqual(_find(female_rows, "Mastitis")["side"], "neg")
        self.assertEqual(_find(female_rows, "Gest Len (d)")["side"], "pos")
        self.assertEqual(_find(female_rows, "Maintenance")["side"], "neg")

    def test_zero_shows_the_number_without_a_word(self):
        proof = build_bull_proof(
            AhdbBull(list_type="genomic", hbn="10", bull_name="ZERO", fertility_index=0, type_merit=0)
        )
        fertility = _find(proof["management"]["rows"], "Dtr Fertility")
        self.assertEqual(fertility["value"], "0")
        self.assertIsNone(fertility["word"])
        self.assertIsNone(fertility["side"])
        type_row = _find(proof["conformation"]["rows"], "Type")
        self.assertEqual(type_row["value"], "0")
        self.assertIsNone(type_row["word"])
        self.assertIsNone(_find(proof["management"]["rows"], "Direct CE")["value"])
        self.assertIsNone(_find(proof["management"]["rows"], "Maternal CE")["value"])

    def test_reliability_accepts_a_fraction_or_a_percent(self):
        percent = build_bull_proof(
            AhdbBull(list_type="proven", hbn="11", bull_name="PERCENT", pli=1, pli_reliability=85)
        )
        fraction = build_bull_proof(
            AhdbBull(list_type="proven", hbn="12", bull_name="FRACTION", pli=1, pli_reliability=0.85)
        )
        self.assertEqual(_find(percent["production"]["rows"], "PLI (£)")["rel"], "85")
        self.assertEqual(_find(fraction["production"]["rows"], "PLI (£)")["rel"], "85")

    def test_upload_figures_fill_blanks_without_replacing_or_inventing(self):
        proof = build_bull_proof(
            AhdbBull(
                list_type="proven",
                hbn="30",
                bull_name="FILE",
                fertility_index=6.1,
                type_merit=-0.4,
            ),
            {
                "fertility_index": 9.9,
                "type_merit": 2,
                "stature": "1.5",
                "chest_width": -0.4,
                "rump_width": None,
                "locomotion": 0,
                "comment": "note",
                "extra": 99,
            },
        )
        self.assertEqual(_find(proof["management"]["rows"], "Dtr Fertility")["value"], "+6.1")
        self.assertEqual(_find(proof["conformation"]["rows"], "Type")["value"], "-0.4")
        stature = _find(proof["conformation"]["rows"], "Stature")
        self.assertEqual(stature["value"], "+1.5")
        self.assertEqual(stature["word"], "Tall")
        self.assertEqual(_find(proof["conformation"]["rows"], "Chest Width")["word"], "Narrow")
        self.assertIsNone(_find(proof["conformation"]["rows"], "Rump Width")["value"])
        locomotion = _find(proof["management"]["rows"], "Locomotion")
        self.assertEqual(locomotion["value"], "0")
        self.assertIsNone(locomotion["word"])
        self.assertIsNone(locomotion["side"])
        shown = [
            row.get("value") or row.get("primary") or row.get("secondary")
            for section in ("management", "conformation")
            for row in proof[section]["rows"]
        ]
        self.assertNotIn("+99", shown)
        self.assertNotIn("99", shown)

    def test_female_proof_reads_traits_without_inventing_aci_from_cci(self):
        proof = build_female_proof(
            GenomicResult(
                hbn="123456789012",
                visual_id="4521",
                eartag="UK123456789012",
                animal_name="ROSE",
                sire_name="COWBOY",
                pli=300,
                milk_kg=400,
                fat_kg=10,
                protein_kg=8,
                cci=99,
                fertility_index=-3,
                life_span=40,
                milking_speed=1.2,
                type_merit=1.1,
                mammary=-0.5,
                legs_and_feet=0.3,
                stature=1.5,
                chest_width=-0.8,
                body_depth=0.4,
                traits=json.dumps(
                    {
                        "aci": 210,
                        "sci": 180,
                        "daughters": 14,
                        "herds": 3,
                        "confdtrs": 9,
                        "confrel": 62,
                        "fat%": 0.15,
                        "protein%": -0.04,
                        "feedadvantage": 40,
                        "feedadvantage%": 1.25,
                        "customindex": 455.5,
                        "dam": "DAISY",
                        "mgs": "PARK",
                        "mgd": "OLD DAM",
                        "mggs": "GREAT",
                        "direct_ce": 1.4,
                        "plireliability": 64,
                        "milkrel": 81,
                        "angularity": 1.2,
                        "rumpangle": -0.6,
                        "udderdepth": 0.9,
                        "rearlegs": 1.1,
                        "footangle": -0.4,
                        "foreudder": -1,
                        "rearudder": 0.7,
                        "uddersupport": -0.3,
                        "ftp": -0.5,
                        "teatlength": 0.8,
                        "rtp": 0.2,
                        "locomotion": 0.4,
                        "temperament": -0.6,
                        "bcs": 0.3,
                    }
                ),
            )
        )
        self.assertEqual(proof["title"], "4521")
        self.assertEqual(proof["details"], [])
        self.assertEqual(proof["production"]["dtrs"], "14")
        self.assertEqual(proof["production"]["herds"], "3")
        self.assertEqual(proof["conformation"]["dtrs"], "9")
        self.assertIsNone(proof["conformation"]["herds"])
        self.assertEqual(proof["conformation"]["rel"], "62")

        production = proof["production"]["rows"]
        self.assertEqual(_find(production, "PLI (£)")["primary"], "300")
        self.assertEqual(_find(production, "PLI (£)")["rel"], "64")
        self.assertEqual(_find(production, "Milk (Kgs)")["rel"], "81")
        self.assertEqual(_find(production, "Fat (Kgs and %)")["secondary"], "0.15")
        self.assertEqual(_find(production, "Pro (Kgs and %)")["secondary"], "-0.04")
        feed = _find(production, "FeedAdvantage (Kgs)")
        self.assertEqual(feed["primary"], "40")
        self.assertIsNone(feed["secondary"])
        labels = [row["label"] for row in production]
        self.assertNotIn("ACI", labels)
        self.assertNotIn("SCI", labels)
        self.assertNotIn("99", [row["primary"] for row in production])
        self.assertEqual(proof["custom_index"], "455.5")
        pedigree = {row["label"]: row["name"] for row in proof["pedigree"]}
        self.assertEqual(pedigree["SIRE"], "COWBOY")
        self.assertEqual(pedigree["DAM"], "DAISY")
        self.assertEqual(pedigree["MGS"], "PARK")
        self.assertEqual(pedigree["MGD"], "OLD DAM")
        self.assertEqual(pedigree["MGGS"], "GREAT")

        management = proof["management"]["rows"]
        self.assertEqual(_find(management, "Dtr Fertility")["word"], "Below Ave")
        self.assertEqual(_find(management, "Milk Spd")["word"], "Easy")
        self.assertEqual(_find(management, "Locomotion")["word"], "Improver")
        self.assertEqual(_find(management, "Temperament")["word"], "Below Ave")
        self.assertEqual(_find(management, "Condition Score")["word"], "Above Ave")
        self.assertEqual(_find(management, "Direct CE")["value"], "+1.4")
        self.assertNotIn("Maternal CE", [row["label"] for row in management])

        conformation = proof["conformation"]["rows"]
        self.assertEqual(_find(conformation, "Type")["word"], "Excellent")
        self.assertEqual(_find(conformation, "Mammary")["word"], "Poor")
        self.assertEqual(_find(conformation, "Legs & Feet")["word"], "Excellent")
        self.assertEqual(_find(conformation, "Stature")["value"], "+1.5")
        self.assertEqual(_find(conformation, "Stature")["word"], "Tall")
        self.assertEqual(_find(conformation, "Chest Width")["word"], "Narrow")
        self.assertEqual(_find(conformation, "Body Depth")["word"], "Deep")
        self.assertEqual(_find(conformation, "Angularity")["word"], "Angular")
        self.assertEqual(_find(conformation, "Rump Angle")["word"], "High")
        self.assertEqual(_find(conformation, "Udder Depth")["word"], "Shallow")
        self.assertEqual(_find(conformation, "Rear Legs Side View")["word"], "Sickle")
        self.assertEqual(_find(conformation, "Foot Angle")["word"], "Low")
        self.assertEqual(_find(conformation, "Fore Udder")["word"], "Loose")
        self.assertEqual(_find(conformation, "Rear Udder")["word"], "High")
        self.assertEqual(_find(conformation, "Udder Support")["word"], "Weak")
        self.assertEqual(_find(conformation, "Front Teat Pl")["word"], "Wide")
        self.assertEqual(_find(conformation, "Teat Length")["word"], "Long")
        self.assertEqual(_find(conformation, "Rear Teat Pl")["word"], "Close")
        self.assertIsNone(_find(conformation, "Rump Width")["value"])

    def test_a_percent_column_is_not_copied_into_kilograms(self):
        proof = build_female_proof(
            GenomicResult(hbn="20", visual_id="20", traits=json.dumps({"fat%": 0.2, "prot%": 0.1}))
        )
        fat = _find(proof["production"]["rows"], "Fat (Kgs and %)")
        protein = _find(proof["production"]["rows"], "Pro (Kgs and %)")
        self.assertIsNone(fat["primary"])
        self.assertEqual(fat["secondary"], "0.2")
        self.assertIsNone(protein["primary"])
        self.assertEqual(protein["secondary"], "0.1")

    def test_custom_index_and_pedigree_use_stored_names_only(self):
        bull = build_bull_proof(
            AhdbBull(list_type="proven", hbn="40", bull_name="INDEX", pli=512, sire_name="SIRE"),
            {"custom_index": 640, "dam": "DAM NAME", "mgd": "MGD NAME"},
            custom_index=700,
        )
        self.assertEqual(bull["custom_index"], "700")
        self.assertEqual([row["label"] for row in bull["pedigree"]], ["SIRE", "MGS", "MGGS"])
        pedigree = {row["label"]: row["name"] for row in bull["pedigree"]}
        self.assertEqual(pedigree["SIRE"], "SIRE")
        self.assertIsNone(pedigree["MGS"])
        self.assertIsNone(pedigree["MGGS"])
        from_upload = build_bull_proof(
            AhdbBull(list_type="proven", hbn="41", bull_name="FILE", pli=1),
            {"custom_index": 640, "grandsire_name": "MGS NAME", "mggs": "INVENTED"},
        )
        self.assertEqual(from_upload["custom_index"], "640")
        uploaded = {row["label"]: row["name"] for row in from_upload["pedigree"]}
        self.assertEqual(uploaded["MGS"], "MGS NAME")
        self.assertIsNone(uploaded["MGGS"])
        missing = build_bull_proof(AhdbBull(list_type="proven", hbn="42", bull_name="NONE", pli=9))
        self.assertIsNone(missing["custom_index"])

        labelled = build_female_proof(
            GenomicResult(hbn="21", visual_id="21", cci=210, traits=json.dumps({"col3": 321, "cci": 210})),
            [{"key": "col3", "label": "Custom Index"}, {"key": "cci", "label": "ACI"}],
        )
        self.assertEqual(labelled["custom_index"], "321")
        self.assertNotIn("ACI", [row["label"] for row in labelled["production"]["rows"]])
        self.assertNotIn("210", [row["primary"] for row in labelled["production"]["rows"]])
        plain = build_female_proof(
            GenomicResult(hbn="23", visual_id="23", cci=99, traits=json.dumps({"cci": 99}))
        )
        self.assertIsNone(plain["custom_index"])
        self.assertNotIn("Direct CE", [row["label"] for row in plain["management"]["rows"]])
        self.assertNotIn("Maternal CE", [row["label"] for row in plain["management"]["rows"]])

    def test_catalog_label_maps_a_stored_column(self):
        proof = build_female_proof(
            GenomicResult(hbn="22", visual_id="22", traits=json.dumps({"col12": -0.8})),
            [{"key": "col12", "label": "Rump Angle"}],
        )
        row = _find(proof["conformation"]["rows"], "Rump Angle")
        self.assertEqual(row["value"], "-0.8")
        self.assertEqual(row["word"], "High")
        self.assertIsNone(_find(proof["conformation"]["rows"], "Rump Width")["value"])


class ProofPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        create_user(
            email="proof@example.com",
            password="test-pass-123",
            permissions={"perm_genetics": True, "perm_home": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "proof@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302

    def setUp(self):
        with get_session() as session:
            session.query(AhdbBull).delete()
            session.query(GenomicResult).delete()
            session.query(HerdBirth).delete()
            session.query(AppSetting).filter(AppSetting.key == BULL_UPLOAD_KEY).delete()
            session.add(
                AhdbBull(
                    list_type="proven",
                    hbn="555",
                    bull_name="KEEPER",
                    sire_name="PARK",
                    pli=512,
                    pli_reliability=72,
                    milk_kg=614,
                    fat_kg=39.2,
                    fat_pct=0.16,
                    protein_kg=29.6,
                    protein_pct=0.11,
                    feed_advantage=162,
                    envirocow=3.1,
                    fertility_index=6.1,
                    type_merit=-0.4,
                )
            )
            session.add(
                GenomicResult(
                    hbn="123456789012",
                    visual_id="4521",
                    eartag="UK123456789012",
                    pli=300,
                    traits=json.dumps(
                        {
                            "sci": 180,
                            "customindex": 455,
                            "mgs": "GRAND",
                            "dam": "DAISY",
                            "plireliability": 66,
                            "milkrel": 81,
                        }
                    ),
                )
            )

    def test_proof_page_renders_the_animal_and_leaves_missing_rows_blank(self):
        page = self.client.get("/genetics/proof/bull/555?from=bull-search")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('class="proof-name">KEEPER<', html)
        self.assertIn("Custom Index", html)
        self.assertIn('class="proof-ci-value"></span>', html)
        self.assertIn(".proof-name,\n    .proof-dob,\n    .proof-ci-label,\n    .proof-ci-value {\n      font-size: 1.55rem;", html)
        self.assertNotIn('class="proof-dob"', html)
        self.assertIn("flex-wrap: nowrap;", html)
        self.assertIn(".proof-ci {\n      display: inline-flex;\n      flex-direction: row;", html)
        self.assertNotIn("flex-direction: column;", html)
        self.assertIn(
            ".bar-word,\n      .scale-row > :last-child { display: none; }",
            html,
        )
        self.assertIn("6.7rem minmax(3.4rem, 1fr) 2.7rem;", html)
        self.assertNotIn("6.7rem minmax(3.4rem, 1fr) 2.7rem 4.5rem", html)
        self.assertIn("9.6rem minmax(6.5rem, 1fr) 3.5rem 6.6rem", html)
        self.assertNotIn("font-size: 2.7rem", html)
        self.assertNotIn("font-size: 2.05rem", html)
        self.assertNotIn("proof-details", html)
        self.assertNotIn("HBN 555", html)
        self.assertIn('class="btn proof-back"', html)
        self.assertIn("Back to Bull search", html)
        self.assertIn("/genetics/bull-search", html)
        self.assertNotIn(">Dtrs<", html)
        self.assertNotIn(">Herds<", html)
        self.assertNotIn(">Conf Rel<", html)
        self.assertNotIn("proof-stats", html)
        self.assertIn(">Production</h2>", html)
        self.assertIn(">Management Traits</h2>", html)
        self.assertIn(">Pedigree</h2>", html)
        self.assertIn(">Conformation</h2>", html)
        self.assertLess(html.index(">Production</h2>"), html.index(">Management Traits</h2>"))
        self.assertLess(html.index(">Management Traits</h2>"), html.index(">Pedigree</h2>"))
        self.assertLess(html.index(">Pedigree</h2>"), html.index(">Conformation</h2>"))
        self.assertIn("proof-side", html)
        self.assertIn("minmax(0.75rem, 1fr) auto minmax(0.75rem, 1fr)", html)
        self.assertIn('class="proof-board"', html)
        self.assertIn("proof-conformation", html)
        self.assertIn(">-2</span><span>-1</span><span>0</span><span>1</span><span>2</span>", html)
        pli = _html_row(html, "PLI (£)")
        self.assertIn("512", pli)
        self.assertNotIn("Rel", pli)
        self.assertNotIn("Rel ", html)
        milk = _html_row(html, "Milk (Kgs)")
        self.assertIn("614", milk)
        self.assertNotIn("Rel", milk)
        fat = _html_row(html, "Fat (Kgs and %)")
        self.assertIn(">39.2<", fat)
        self.assertNotIn("Kgs<", fat)
        self.assertIn("0.16", fat)
        self.assertIn("%", fat)
        protein = _html_row(html, "Pro (Kgs and %)")
        self.assertIn(">29.6<", protein)
        self.assertIn("0.11", protein)
        feed = _html_row(html, "FeedAdvantage (Kgs)")
        self.assertIn(">162<", feed)
        self.assertNotIn("%", feed)
        self.assertNotIn('data-label="ACI"', html)
        self.assertNotIn('data-label="SCI"', html)
        self.assertNotIn("FeedAdvantage (Kgs and %)", html)
        self.assertIn('data-label="Direct CE"', html)
        self.assertIn('data-label="Maternal CE"', html)
        self.assertIn('data-label="Condition Score"', html)
        self.assertIn('data-label="Rear Legs Side View"', html)
        self.assertIn("<strong>SIRE</strong> PARK", _html_row(html, "SIRE"))
        self.assertNotIn("pedigree-link", _html_row(html, "SIRE"))
        self.assertNotIn('data-label="DAM"', html)
        self.assertNotIn('data-label="MGD"', html)
        self.assertTrue(_html_row(html, "MGS").endswith("<strong>MGS</strong>"))
        self.assertTrue(_html_row(html, "MGGS").endswith("<strong>MGGS</strong>"))
        self.assertIn("is-blank", _html_row(html, "Locomotion"))
        self.assertNotIn("bar-fill", _html_row(html, "Locomotion"))
        self.assertIn("Above Ave", _html_row(html, "Dtr Fertility"))
        self.assertIn("Poor", _html_row(html, "Type"))
        self.assertIn("is-strong", _html_row(html, "Type"))
        self.assertIn("is-linear", _html_row(html, "Stature"))
        self.assertIn("is-blank", _html_row(html, "Stature"))

        with get_session() as session:
            session.add(
                AhdbBull(
                    list_type="proven",
                    hbn="556",
                    bull_name="DIRECTION",
                    gestation_length=-3,
                    scc=12,
                    mastitis=-1,
                    maintenance=20,
                    fertility_index=4,
                )
            )
        directed = self.client.get("/genetics/proof/bull/556").get_data(as_text=True)
        self.assertIn("bar-fill is-pos", _html_row(directed, "Gest Len (d)"))
        self.assertIn("bar-fill is-neg", _html_row(directed, "SCC"))
        self.assertIn("bar-fill is-pos", _html_row(directed, "Mastitis"))
        self.assertIn("bar-fill is-neg", _html_row(directed, "Maintenance"))
        self.assertIn("bar-fill is-pos", _html_row(directed, "Dtr Fertility"))

        female = self.client.get("/genetics/proof/female/123456789012?from=females")
        self.assertEqual(female.status_code, 200)
        female_html = female.get_data(as_text=True)
        female_pli = _html_row(female_html, "PLI (£)")
        self.assertIn("300", female_pli)
        self.assertNotIn("Rel", female_pli)
        self.assertNotIn("Rel", _html_row(female_html, "Milk (Kgs)"))
        self.assertNotIn("Rel ", female_html)
        self.assertIn('class="proof-name">4521<', female_html)
        self.assertIn('class="proof-dob"></span>', female_html)
        self.assertLess(female_html.index('class="proof-name">4521<'), female_html.index('class="proof-dob">'))
        self.assertLess(female_html.index('class="proof-dob">'), female_html.index('class="proof-ci"'))
        self.assertIn('class="btn proof-back"', female_html)
        self.assertIn("Back to Females", female_html)
        self.assertIn("/genetics/females", female_html)
        self.assertIn('class="proof-ci-value">455</span>', female_html)
        self.assertNotIn("proof-details", female_html)
        self.assertNotIn("UK123456789012", female_html)
        self.assertNotIn('data-label="SCI"', female_html)
        self.assertNotIn('data-label="ACI"', female_html)
        self.assertNotIn('data-label="Direct CE"', female_html)
        self.assertNotIn('data-label="Maternal CE"', female_html)
        self.assertIn("<strong>DAM</strong> DAISY", _html_row(female_html, "DAM"))
        self.assertTrue(_html_row(female_html, "MGS").endswith("<strong>MGS</strong>"))
        self.assertTrue(_html_row(female_html, "MGD").endswith("<strong>MGD</strong>"))
        self.assertTrue(_html_row(female_html, "MGGS").endswith("<strong>MGGS</strong>"))

    def test_missing_animal_is_not_found_and_the_page_requires_genetics(self):
        missing = self.client.get("/genetics/proof/bull/missing")
        self.assertEqual(missing.status_code, 404)
        unknown_kind = self.client.get("/genetics/proof/cow/555")
        self.assertEqual(unknown_kind.status_code, 404)
        anon = dashboard.app.test_client()
        denied = anon.get("/genetics/proof/bull/555")
        self.assertEqual(denied.status_code, 302)
        self.assertIn("/login", denied.headers["Location"])

    def test_bull_names_and_female_ids_link_to_the_proof(self):
        bulls = self.client.get("/genetics/bull-search").get_data(as_text=True)
        females = self.client.get("/genetics/females").get_data(as_text=True)
        calves = self.client.get("/genetics/embryo-calves").get_data(as_text=True)
        self.assertIn("/genetics/proof/bull/__ID__", bulls)
        self.assertIn("?from=bull-search", bulls)
        self.assertIn('col.key === "bull_name"', bulls)
        self.assertIn("/genetics/proof/female/__ID__", females)
        self.assertIn("/genetics/proof/female/__ID__", calves)
        script = self.client.get("/static/js/females.js").get_data(as_text=True)
        self.assertIn('col.key === "visual_id" || col.key === "eartag"', script)
        self.assertIn('PAGE.mode === "embryo" ? "embryo-calves" : "females"', script)

    def test_uploaded_bull_file_fills_the_proof_and_leaves_a_blank_cell_blank(self):
        headers = [
            "HBN",
            "Name",
            "CI",
            "Fertility Index",
            "Type Merit",
            "Mammary",
            "L&F",
            "Stature",
            "Chest Width",
            "Body Depth",
            "Angularity",
            "Rump Angle",
            "Rump Width",
            "Rear Legs",
            "Foot Angle",
            "Fore Udder",
            "Rear Udder",
            "Udder Support",
            "Udder Depth",
            "Front Teat Pl",
            "Teat Length",
            "Rear Teat Pl",
            "Locomotion",
            "Temperament",
            "Milk Spd",
            "BCS",
            "Conf Dtrs",
            "Conf Rel",
            "Comment",
            "Extra",
        ]
        values = [
            "555",
            "FILE NAME",
            "700",
            "9.9",
            "2",
            "0.2",
            "-0.2",
            "1.5",
            "-0.4",
            "0.8",
            "1.2",
            "-0.3",
            "",
            "0.6",
            "-0.5",
            "-0.2",
            "1.1",
            "-0.7",
            "0.4",
            "0.9",
            "1.3",
            "-0.8",
            "0.4",
            "-0.6",
            "1.2",
            "0.3",
            "12",
            "62",
            "note",
            "99",
        ]
        workbook = ("\n".join((",".join(headers), ",".join(values))) + "\n").encode()
        with get_session() as session:
            summary = import_bull_workbook(session, workbook, "thomasson-bulls.csv")
            self.assertEqual(summary["matched"], 1)
            self.assertEqual(summary["added"], 0)

        proof = None
        with get_session() as session:
            proof = load_animal_proof(session, "bull", "555")
        self.assertEqual(proof["title"], "KEEPER")
        self.assertEqual(_find(proof["management"]["rows"], "Dtr Fertility")["value"], "+6.1")
        self.assertEqual(_find(proof["conformation"]["rows"], "Type")["value"], "-0.4")
        self.assertEqual(_find(proof["conformation"]["rows"], "Mammary")["value"], "+0.2")
        self.assertEqual(_find(proof["conformation"]["rows"], "Legs & Feet")["value"], "-0.2")
        self.assertEqual(_find(proof["conformation"]["rows"], "Stature")["value"], "+1.5")
        self.assertEqual(_find(proof["conformation"]["rows"], "Chest Width")["word"], "Narrow")
        self.assertEqual(_find(proof["conformation"]["rows"], "Body Depth")["word"], "Deep")
        self.assertEqual(_find(proof["conformation"]["rows"], "Angularity")["word"], "Angular")
        self.assertEqual(_find(proof["conformation"]["rows"], "Rump Angle")["word"], "High")
        self.assertIsNone(_find(proof["conformation"]["rows"], "Rump Width")["value"])
        self.assertEqual(_find(proof["conformation"]["rows"], "Rear Legs Side View")["word"], "Sickle")
        self.assertEqual(_find(proof["conformation"]["rows"], "Foot Angle")["word"], "Low")
        self.assertEqual(_find(proof["conformation"]["rows"], "Fore Udder")["word"], "Loose")
        self.assertEqual(_find(proof["conformation"]["rows"], "Rear Udder")["word"], "High")
        self.assertEqual(_find(proof["conformation"]["rows"], "Udder Support")["word"], "Weak")
        self.assertEqual(_find(proof["conformation"]["rows"], "Udder Depth")["word"], "Shallow")
        self.assertEqual(_find(proof["conformation"]["rows"], "Front Teat Pl")["word"], "Close")
        self.assertEqual(_find(proof["conformation"]["rows"], "Teat Length")["word"], "Long")
        self.assertEqual(_find(proof["conformation"]["rows"], "Rear Teat Pl")["word"], "Wide")
        self.assertEqual(_find(proof["management"]["rows"], "Locomotion")["word"], "Improver")
        self.assertEqual(_find(proof["management"]["rows"], "Temperament")["word"], "Below Ave")
        self.assertEqual(_find(proof["management"]["rows"], "Milk Spd")["word"], "Easy")
        self.assertEqual(_find(proof["management"]["rows"], "Condition Score")["word"], "Above Ave")
        self.assertEqual(proof["conformation"]["dtrs"], "12")
        self.assertIsNone(proof["conformation"]["herds"])
        self.assertEqual(proof["conformation"]["rel"], "62")
        shown = [
            row.get("value")
            for row in proof["management"]["rows"] + proof["conformation"]["rows"]
        ]
        self.assertNotIn("+99", shown)

        page = self.client.get("/genetics/proof/bull/555?from=bull-search")
        html = page.get_data(as_text=True)
        self.assertLess(html.index(">Production</h2>"), html.index(">Management Traits</h2>"))
        self.assertLess(html.index(">Management Traits</h2>"), html.index(">Pedigree</h2>"))
        self.assertLess(html.index(">Pedigree</h2>"), html.index(">Conformation</h2>"))
        self.assertIn('class="proof-ci-value">700</span>', html)
        stature = _html_row(html, "Stature")
        self.assertIn("+1.5", stature)
        self.assertIn("Tall", stature)
        self.assertNotIn("is-blank", stature)
        self.assertIn("is-blank", _html_row(html, "Rump Width"))
        self.assertNotIn("bar-fill", _html_row(html, "Rump Width"))
        self.assertIn("bar-fill", _html_row(html, "Locomotion"))
        self.assertIn("+6.1", _html_row(html, "Dtr Fertility"))
        self.assertNotIn("+9.9", _html_row(html, "Dtr Fertility"))

    def test_bull_pedigree_links_sire_mgs_and_the_mgs_sire(self):
        with get_session() as session:
            keeper = session.scalar(select(AhdbBull).where(AhdbBull.hbn == "555"))
            keeper.grandsire_name = "PARK"
            session.add(AhdbBull(list_type="proven", hbn="700", bull_name="PARK", sire_name="OLD PARK"))
            session.add(AhdbBull(list_type="proven", hbn="701", bull_name="OLD PARK"))
            session.add(
                AhdbBull(
                    list_type="genomic",
                    hbn="800",
                    bull_name="NO SIRE MGS",
                    sire_name="KEEPER",
                    grandsire_name="LONER",
                )
            )
            session.add(AhdbBull(list_type="genomic", hbn="801", bull_name="LONER"))
            session.add(AhdbBull(list_type="genomic", hbn="802", bull_name="FILE SIRE"))
            session.add(
                AhdbBull(
                    list_type="genomic",
                    hbn="810",
                    bull_name="MISSING MGS",
                    sire_name="PARK",
                    grandsire_name="NOT IN FILE",
                )
            )
            session.add(AhdbBull(list_type="genomic", hbn="820", bull_name="TWIN", sire_name="ONE"))
            session.add(AhdbBull(list_type="genomic", hbn="821", bull_name="TWIN", sire_name="TWO"))
            session.add(
                AhdbBull(
                    list_type="genomic",
                    hbn="830",
                    bull_name="AMBIGUOUS",
                    sire_name="PARK",
                    grandsire_name="TWIN",
                )
            )
            session.add(
                AppSetting(
                    key=BULL_UPLOAD_KEY,
                    value=json.dumps(
                        {
                            "indexes": {},
                            "extras": {
                                "700": {"sire_name": "FILE SHOULD NOT WIN"},
                                "801": {"sire_name": "FILE SIRE"},
                                "810": {"mggs": "INVENTED"},
                            },
                        }
                    ),
                )
            )

        page = self.client.get("/genetics/proof/bull/555?from=bull-search")
        html = page.get_data(as_text=True)
        self.assertNotIn("proof-details", html)
        self.assertNotIn("HBN 555", html)
        self.assertNotIn('data-label="DAM"', html)
        self.assertNotIn('data-label="MGD"', html)
        sire = _html_row(html, "SIRE")
        self.assertIn(">PARK</a>", sire)
        self.assertIn("/genetics/proof/bull/700?from=bull-search", sire)
        mgs = _html_row(html, "MGS")
        self.assertIn(">PARK</a>", mgs)
        self.assertIn("/genetics/proof/bull/700?from=bull-search", mgs)
        mggs = _html_row(html, "MGGS")
        self.assertIn(">OLD PARK</a>", mggs)
        self.assertIn("/genetics/proof/bull/701?from=bull-search", mggs)
        self.assertNotIn("FILE SHOULD NOT WIN", html)

        from_file = self.client.get("/genetics/proof/bull/800").get_data(as_text=True)
        linked_sire = _html_row(from_file, "SIRE")
        self.assertIn(">KEEPER</a>", linked_sire)
        self.assertIn("/genetics/proof/bull/555?from=bull-search", linked_sire)
        linked_mgs = _html_row(from_file, "MGS")
        self.assertIn(">LONER</a>", linked_mgs)
        self.assertIn("/genetics/proof/bull/801?from=bull-search", linked_mgs)
        linked_mggs = _html_row(from_file, "MGGS")
        self.assertIn(">FILE SIRE</a>", linked_mggs)
        self.assertIn("/genetics/proof/bull/802?from=bull-search", linked_mggs)

        missing = self.client.get("/genetics/proof/bull/810").get_data(as_text=True)
        plain_mgs = _html_row(missing, "MGS")
        self.assertIn("NOT IN FILE", plain_mgs)
        self.assertNotIn("pedigree-link", plain_mgs)
        self.assertTrue(_html_row(missing, "MGGS").endswith("<strong>MGGS</strong>"))
        self.assertNotIn("INVENTED", missing)

        ambiguous = self.client.get("/genetics/proof/bull/830").get_data(as_text=True)
        twin = _html_row(ambiguous, "MGS")
        self.assertIn("TWIN", twin)
        self.assertNotIn("pedigree-link", twin)
        self.assertTrue(_html_row(ambiguous, "MGGS").endswith("<strong>MGGS</strong>"))

    def test_female_pedigree_follows_the_dam_when_she_is_on_file(self):
        with get_session() as session:
            session.add(HerdBirth(cow_id="4521", etag="UK123456789012", dam_id="1001", farm="BNK"))
            session.add(HerdBirth(cow_id="1001", etag="UK000000001001", dam_id="2002", farm="BNK"))
            session.add(HerdBirth(cow_id="5555", etag="UK000000005555", dam_id="4444", farm="BNK"))
            session.add(HerdBirth(cow_id="4444", etag="UK000000004444", dam_id="3003", farm="BNK"))
            session.add(
                GenomicResult(
                    hbn="111111111001",
                    visual_id="1001",
                    eartag="UK000000001001",
                    sire_name="DAM SIRE",
                )
            )
            session.add(
                GenomicResult(
                    hbn="111111112002",
                    visual_id="2002",
                    eartag="UK000000002002",
                    sire_name="MGD SIRE",
                )
            )
            session.add(
                GenomicResult(
                    hbn="111111114444",
                    visual_id="4444",
                    eartag="UK000000004444",
                    sire_name="PLAIN BULL",
                )
            )
            session.add(AhdbBull(list_type="genomic", hbn="900", bull_name="COWBOY"))
            session.add(AhdbBull(list_type="genomic", hbn="902", bull_name="DAM SIRE"))
            session.add(AhdbBull(list_type="genomic", hbn="903", bull_name="MGD SIRE"))
            heifer = session.scalar(select(GenomicResult).where(GenomicResult.hbn == "123456789012"))
            heifer.sire_name = "COWBOY"
            traits = json.loads(heifer.traits)
            traits["mgs"] = "GRAND"
            traits["mggs"] = "NO SUCH BULL"
            heifer.traits = json.dumps(traits)
            session.add(
                GenomicResult(
                    hbn="333333333333",
                    visual_id="3333",
                    traits=json.dumps({"dam": "1001", "mgd": "9999", "mgs": "901"}),
                )
            )
            session.add(
                GenomicResult(
                    hbn="555555555555",
                    visual_id="5555",
                    eartag="UK000000005555",
                    sire_name="COWBOY",
                    traits=json.dumps({"mgd": "SHOULD NOT SHOW", "mggs": "ALSO NOT"}),
                )
            )

        page = self.client.get("/genetics/proof/female/123456789012?from=females")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertLess(html.index(">Pedigree</h2>"), html.index(">Conformation</h2>"))
        dam = _html_row(html, "DAM")
        self.assertIn(">DAISY</a>", dam)
        self.assertIn("/genetics/proof/female/111111111001?from=females", dam)
        sire = _html_row(html, "SIRE")
        self.assertIn(">COWBOY</a>", sire)
        self.assertIn("/genetics/proof/bull/900?from=bull-search", sire)
        mgs = _html_row(html, "MGS")
        self.assertIn(">DAM SIRE</a>", mgs)
        self.assertIn("/genetics/proof/bull/902?from=bull-search", mgs)
        self.assertNotIn("GRAND", mgs)
        mgd = _html_row(html, "MGD")
        self.assertIn(">2002</a>", mgd)
        self.assertIn("/genetics/proof/female/111111112002?from=females", mgd)
        mggs = _html_row(html, "MGGS")
        self.assertIn(">MGD SIRE</a>", mggs)
        self.assertIn("/genetics/proof/bull/903?from=bull-search", mggs)
        self.assertNotIn("NO SUCH BULL", html)

        named = self.client.get("/genetics/proof/female/333333333333").get_data(as_text=True)
        stored_dam = _html_row(named, "DAM")
        self.assertIn(">1001</a>", stored_dam)
        self.assertIn("/genetics/proof/female/111111111001?from=females", stored_dam)
        stored_mgs = _html_row(named, "MGS")
        self.assertIn(">DAM SIRE</a>", stored_mgs)
        self.assertNotIn("901", stored_mgs)
        stored_mgd = _html_row(named, "MGD")
        self.assertIn(">2002</a>", stored_mgd)
        self.assertNotIn("9999", stored_mgd)
        stored_mggs = _html_row(named, "MGGS")
        self.assertIn(">MGD SIRE</a>", stored_mggs)

        partial = self.client.get("/genetics/proof/female/555555555555").get_data(as_text=True)
        plain_mgs = _html_row(partial, "MGS")
        self.assertIn("PLAIN BULL", plain_mgs)
        self.assertNotIn("pedigree-link", plain_mgs)
        plain_mgd = _html_row(partial, "MGD")
        self.assertIn("3003", plain_mgd)
        self.assertNotIn("pedigree-link", plain_mgd)
        self.assertNotIn("SHOULD NOT SHOW", partial)
        self.assertTrue(_html_row(partial, "MGGS").endswith("<strong>MGGS</strong>"))
        self.assertNotIn("ALSO NOT", partial)

    def test_a_dam_id_that_is_not_on_file_stays_plain_text(self):
        with get_session() as session:
            session.add(HerdBirth(cow_id="4521", etag="UK123456789012", dam_id="7777", farm="BNK"))
            session.add(HerdBirth(cow_id="7777", etag="UK7777", dam_id="8888", farm="BNK"))
            session.add(AhdbBull(list_type="genomic", hbn="910", bull_name="COWBOY"))
            session.add(AhdbBull(list_type="genomic", hbn="911", bull_name="COWBOY"))
            heifer = session.scalar(select(GenomicResult).where(GenomicResult.hbn == "123456789012"))
            heifer.sire_name = "COWBOY"
            traits = json.loads(heifer.traits)
            traits.pop("dam", None)
            traits["mgs"] = "GRAND"
            traits["mgd"] = "OLD DAM"
            traits["mggs"] = "GREAT"
            heifer.traits = json.dumps(traits)

        html = self.client.get("/genetics/proof/female/123456789012").get_data(as_text=True)
        dam = _html_row(html, "DAM")
        self.assertIn("7777", dam)
        self.assertNotIn("pedigree-link", dam)
        self.assertTrue(_html_row(html, "MGS").endswith("<strong>MGS</strong>"))
        self.assertTrue(_html_row(html, "MGD").endswith("<strong>MGD</strong>"))
        self.assertTrue(_html_row(html, "MGGS").endswith("<strong>MGGS</strong>"))
        self.assertNotIn("8888", html)
        self.assertNotIn("GRAND", html)
        self.assertNotIn("OLD DAM", html)
        self.assertNotIn("GREAT", html)
        sire = _html_row(html, "SIRE")
        self.assertIn("COWBOY", sire)
        self.assertNotIn("pedigree-link", sire)

        with get_session() as session:
            session.add(HerdBirth(cow_id="4521", etag="UK999999999999", dam_id="1111", farm="SFR"))
            heifer = session.scalar(select(GenomicResult).where(GenomicResult.hbn == "123456789012"))
            heifer.traits = json.dumps({"customindex": 455})
        html = self.client.get("/genetics/proof/female/123456789012").get_data(as_text=True)
        self.assertTrue(_html_row(html, "DAM").endswith("<strong>DAM</strong>"))
        self.assertTrue(_html_row(html, "MGD").endswith("<strong>MGD</strong>"))

    def test_heifer_proof_header_shows_the_stored_date_of_birth(self):
        with get_session() as session:
            session.add(
                GenomicResult(
                    hbn="185618561856",
                    visual_id="1856",
                    eartag="UK185618561856",
                    dob=dt.date(2024, 3, 12),
                    sire_name="T-SPRUCE HARMONY-ET",
                    traits=json.dumps({"customindex": 690}),
                )
            )
            session.add(
                GenomicResult(
                    hbn="185718571857",
                    visual_id="1857",
                    eartag="UK185718571857",
                    sire_name="T-SPRUCE HARMONY-ET",
                    traits=json.dumps({"customindex": 690}),
                )
            )
            session.add(
                HerdBirth(
                    cow_id="1857",
                    etag="UK185718571857",
                    bdat=dt.date(2024, 4, 5),
                    farm="SFR",
                )
            )
            session.add(
                GenomicResult(
                    hbn="185818581858",
                    visual_id="1858",
                    eartag="UK185818581858",
                    traits=json.dumps({"customindex": 100}),
                )
            )

        stored = self.client.get("/genetics/proof/female/185618561856?from=flushes")
        self.assertEqual(stored.status_code, 200)
        stored_html = stored.get_data(as_text=True)
        self.assertIn("Back to Upcoming flushes", stored_html)
        self.assertIn('class="proof-name">1856<', stored_html)
        self.assertIn('class="proof-dob">12 Mar 2024</span>', stored_html)
        self.assertIn('class="proof-ci-value">690</span>', stored_html)
        self.assertLess(stored_html.index('class="proof-name">1856<'), stored_html.index('class="proof-dob">12 Mar 2024'))
        self.assertLess(stored_html.index('class="proof-dob">12 Mar 2024'), stored_html.index(">Custom Index<"))
        self.assertIn("T-SPRUCE HARMONY-ET", stored_html)

        from_birth = self.client.get("/genetics/proof/female/185718571857?from=flushes")
        birth_html = from_birth.get_data(as_text=True)
        self.assertIn('class="proof-name">1857<', birth_html)
        self.assertIn('class="proof-dob">5 Apr 2024</span>', birth_html)
        self.assertLess(birth_html.index('class="proof-name">1857<'), birth_html.index('class="proof-dob">5 Apr 2024'))
        self.assertLess(birth_html.index('class="proof-dob">5 Apr 2024'), birth_html.index(">Custom Index<"))

        missing = self.client.get("/genetics/proof/female/185818581858?from=flushes")
        missing_html = missing.get_data(as_text=True)
        self.assertIn('class="proof-name">1858<', missing_html)
        self.assertIn('class="proof-dob"></span>', missing_html)
        self.assertNotIn("Unknown", missing_html)
        self.assertNotIn("—", missing_html.split('class="proof-dob">', 1)[1][:40])
        self.assertLess(missing_html.index('class="proof-name">1858<'), missing_html.index('class="proof-dob">'))
        self.assertLess(missing_html.index('class="proof-dob">'), missing_html.index(">Custom Index<"))


if __name__ == "__main__":
    unittest.main()
