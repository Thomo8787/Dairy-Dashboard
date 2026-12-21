"""Lunch-room display: one farm cycles its own pages, and AD cycles separately."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="room-display-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.auth import create_user  # noqa: E402
from services.database import AppSetting, HerdInventory, get_session, init_db  # noqa: E402
from services.events_common import youngstock_health_by_farm  # noqa: E402
from services.navigation import filter_nav_items  # noqa: E402

_YOUNG = {
    "ALH": {
        "calves": {
            "mortality": 4,
            "mortality_avg_30d_120": 1,
            "mortality_status": "red",
            "pneumonia": 2,
            "pneumonia_avg_30d_120": 2,
            "pneumonia_status": "green",
        },
        "youngstock": {
            "mortality": 1,
            "mortality_avg_30d_120": 1,
            "mortality_status": "green",
            "pneumonia": 3,
            "pneumonia_avg_30d_120": 1.2,
            "pneumonia_status": "red",
        },
        "beef": {
            "mortality": 7,
            "mortality_avg_30d_120": 1,
            "mortality_status": "red",
            "pneumonia": 0,
            "pneumonia_avg_30d_120": 0,
            "pneumonia_status": "green",
        },
    },
    "BNK": {
        "calves": {
            "mortality": 0,
            "mortality_avg_30d_120": 0,
            "mortality_status": "green",
            "pneumonia": 1,
            "pneumonia_avg_30d_120": 0,
            "pneumonia_status": "red",
        },
        "youngstock": {
            "mortality": 2,
            "mortality_avg_30d_120": 2,
            "mortality_status": "green",
            "pneumonia": 0,
            "pneumonia_avg_30d_120": 1,
            "pneumonia_status": "green",
        },
    },
}


def _milk_row(farm, cow7, cow30, day7, day30):
    return {
        "farm": farm,
        "d7": {"milk_per_cow": cow7, "milk_per_day": day7, "ave_days_in_milk": 160, "ecm_per_cow": cow7},
        "d30": {"milk_per_cow": cow30, "milk_per_day": day30, "ave_days_in_milk": 158, "ecm_per_cow": cow30},
    }


def _save(key, payload):
    text = json.dumps(payload)
    with get_session() as db:
        row = db.query(AppSetting).filter_by(key=key).one_or_none()
        if row is None:
            db.add(AppSetting(key=key, value=text))
        else:
            row.value = text


class RoomDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.keeper = create_user(
            email="display-keeper@example.com",
            password="test-pass-123",
            permissions={
                "perm_home": True,
                "perm_milk_quality": True,
                "perm_events": True,
                "perm_ad": True,
            },
        )
        cls.milk_only = create_user(
            email="display-milk@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_milk_quality": True},
        )
        cls.events_only = create_user(
            email="display-events@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_events": True},
        )
        cls.home_only = create_user(
            email="display-home@example.com",
            password="test-pass-123",
            permissions={"perm_home": True},
        )
        cls.display_only = create_user(
            email="display-only@example.com",
            password="test-pass-123",
            permissions={"perm_display": True},
        )
        cls.home_and_display = create_user(
            email="display-home-and-display@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_display": True},
        )
        cls.home_and_office = create_user(
            email="display-office@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_office": True, "perm_display": True},
        )
        cls.ad_home = create_user(
            email="display-ad-home@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_ad": True},
        )

    def setUp(self):
        _save(
            "home.tiles.production",
            {
                "issues": [],
                "collection_issues": "missing-weighbridge",
                "farms": [
                    _milk_row("ALH", 30.0, 32.0, 26400, 27000),
                    _milk_row("BNK", 12.3, 12.4, 8000, 8100),
                    _milk_row("COF", 95.5, 100.0, 1000, 1000),
                ],
                "ecm_chart": {"dates": [], "series": {}},
            },
        )
        _save(
            "home.tiles.cows_in_milk",
            {"farms": [{"farm": "ALH", "today": 812, "d30": 805.4}, {"farm": "BNK", "today": 111, "d30": 100}]},
        )
        _save(
            "home.tiles.herd_summary",
            {
                "gut_upset_codes": "cof-gutups",
                "farms": [
                    {
                        "farm": "ALH",
                        "retained_placenta_12_month": 0, "discharge_12_month": 0,
                        "mortality": 3,
                        "mortality_avg_30d_120": 1.4,
                        "mortality_status": "red",
                        "pneumonia": 2,
                        "pneumonia_avg_30d_120": 2.2,
                        "pneumonia_status": "green",
                        "mastitis": 9,
                    },
                    {
                        "farm": "BNK",
                        "retained_placenta_12_month": 0, "discharge_12_month": 0,
                        "mortality": 0,
                        "mortality_avg_30d_120": 1,
                        "mortality_status": "green",
                        "pneumonia": 5,
                        "pneumonia_avg_30d_120": 1,
                        "pneumonia_status": "red",
                    },
                ],
                "youngstock": {
                    "mortality": 99,
                    "certs": 0,
                    "scours": 0,
                    "pneumonia": 99,
                    "da": 0,
                    "dlwg_6": 0.8,
                    "dlwg_11": 0.7,
                    "under_390": 1,
                    "embryo_conception_rate": 48,
                    "calved_in": 80,
                    "calved_in_24_36": 75,
                    "sensehub": None,
                },
                "calves": {"mortality": 88, "pneumonia": 88, "growth": 0.9, "unweighed": 0},
                "beef_calves": [{"farm": "ALH", "mortality": 6, "pneumonia": 6}],
                "dnb_heifers": [],
            },
        )

    def _client(self, email):
        import app as dashboard

        client = dashboard.app.test_client()
        response = client.post("/login", data={"email": email, "password": "test-pass-123"})
        self.assertEqual(response.status_code, 302)
        return client

    def test_a_farm_cycles_its_own_pages_and_leaves_other_farms_out(self):
        client = self._client(self.keeper.email)
        with patch("services.room_display.youngstock_health_by_farm", return_value=_YOUNG):
            payload = client.get("/display/ALH/api").get_json()
        self.assertEqual(payload["farm"], "ALH")
        self.assertEqual(
            payload["boards"],
            ["production", "fertility", "cows", "milk_trend", "fertility_trend", "health_trend"],
        )
        self.assertNotIn("youngstock", payload)
        self.assertEqual(
            [row["label"] for row in payload["production"]["metrics"]],
            [
                "Milk / cow",
                "Cows in milk",
                "Milk / day",
                "Ave days in milk",
                "Fat %",
                "Protein %",
                "BactoScan",
                "SCC",
                "Milk temp",
            ],
        )
        self.assertEqual(payload["production"]["metrics"][0]["value"], "30.0")
        self.assertEqual(payload["production"]["metrics"][0]["status"], "red")
        self.assertEqual(payload["production"]["metrics"][1]["value"], "812")
        self.assertEqual(payload["production"]["metrics"][1]["compare"], "805")
        self.assertEqual(payload["production"]["metrics"][2]["value"], "26,400")
        self.assertNotIn("12.3", json.dumps(payload))
        self.assertNotIn("111", json.dumps(payload["production"]))
        self.assertEqual(payload["cows"]["metrics"][0]["value"], "3")
        self.assertEqual(payload["cows"]["metrics"][0]["compare"], "1")
        self.assertEqual(payload["cows"]["metrics"][0]["status"], "red")
        self.assertIn("percent", payload["cows"]["metrics"][0])
        self.assertIn("compare_percent", payload["cows"]["metrics"][0])
        self.assertEqual(payload["cows"]["metrics"][2]["label"], "Mastitis")
        self.assertEqual(payload["cows"]["metrics"][2]["value"], "9")
        self.assertEqual(len(payload["cows"]["metrics"]), 9)
        self.assertNotIn("percent", payload["production"]["metrics"][0])
        self.assertEqual(len(payload["fertility"]["metrics"]), 8)
        self.assertEqual(
            [chart["label"] for chart in payload["milk_trend"]["charts"]],
            ["Cows in milk", "Milk / cow", "SCC", "BactoScan"],
        )
        self.assertEqual(
            [chart["label"] for chart in payload["fertility_trend"]["charts"]],
            ["Preg rate", "Heat detection", "Conception rate", "Days to first service"],
        )
        self.assertEqual(
            [chart.get("suffix") for chart in payload["fertility_trend"]["charts"]],
            ["%", "%", "%", None],
        )
        self.assertNotIn("suffix", payload["milk_trend"]["charts"][0])
        self.assertNotIn("suffix", payload["health_trend"]["charts"][0])
        self.assertEqual(
            [chart["label"] for chart in payload["health_trend"]["charts"]],
            ["Mortality", "Certs", "Mastitis", "Lameness"],
        )
        self.assertEqual(len(payload["health_trend"]["charts"][0]["points"]), 6)
        self.assertEqual(payload["health_trend"]["chart"], "bar")
        self.assertIsNone(payload["milk_trend"].get("chart"))
        self.assertIsNone(payload["fertility_trend"].get("chart"))

        with patch("services.room_display.youngstock_health_by_farm", return_value=_YOUNG):
            bnk = client.get("/display/bnk/api").get_json()
        self.assertEqual(bnk["farm"], "BNK")
        self.assertIn("youngstock", bnk["boards"])
        self.assertEqual(bnk["production"]["metrics"][0]["value"], "12.3")
        self.assertEqual(bnk["production"]["metrics"][0]["status"], "unknown")
        self.assertEqual(
            [group["label"] for group in bnk["youngstock"]["groups"]],
            ["Dairy calves", "Youngstock"],
        )
        calf = bnk["youngstock"]["groups"][0]["metrics"][0]
        self.assertEqual(calf["value"], "0")
        self.assertEqual(calf["compare"], "0")
        self.assertNotIn("percent", calf)
        self.assertNotIn("99", json.dumps(bnk["youngstock"]))
        self.assertNotIn("30.0", json.dumps(bnk["production"]))

        with patch("services.room_display.youngstock_health_by_farm", return_value=_YOUNG):
            cof = client.get("/display/COF/api").get_json()
        self.assertEqual(cof["production"]["metrics"][0]["value"], "95.5")
        self.assertEqual(cof["production"]["metrics"][0]["status"], "unknown")
        self.assertEqual(cof["cows"]["metrics"][0]["value"], "—")
        self.assertIn("youngstock", cof["boards"])

    def test_permissions_choose_which_pages_cycle(self):
        milk = self._client(self.milk_only.email)
        events = self._client(self.events_only.email)
        with patch("services.room_display.youngstock_health_by_farm", return_value=_YOUNG):
            milk_payload = milk.get("/display/ALH/api").get_json()
            events_payload = events.get("/display/ALH/api").get_json()
        self.assertEqual(milk_payload["boards"], ["production", "milk_trend"])
        self.assertNotIn("cows", milk_payload)
        self.assertNotIn("youngstock", milk_payload)
        self.assertNotIn("health_trend", milk_payload)
        self.assertEqual(
            events_payload["boards"],
            ["fertility", "cows", "fertility_trend", "health_trend"],
        )
        self.assertNotIn("youngstock", events_payload)
        self.assertNotIn("production", events_payload)
        self.assertNotIn("milk_trend", events_payload)
        self.assertEqual(milk.get("/display").status_code, 302)
        self.assertEqual(milk.get("/display").headers["Location"].endswith("/display/ALH"), True)

    def test_cow_health_shows_the_count_and_the_percent(self):
        with get_session() as db:
            for index in range(50):
                db.add(HerdInventory(farm="ALH", cow_id=f"disp-{index}", lact=2))
        try:
            client = self._client(self.keeper.email)
            with patch("services.room_display.youngstock_health_by_farm", return_value=_YOUNG):
                payload = client.get("/display/ALH/api").get_json()
            mortality = payload["cows"]["metrics"][0]
            self.assertEqual(mortality["value"], "3")
            self.assertEqual(mortality["percent"], "6%")
            self.assertEqual(mortality["compare"], "1")
            self.assertEqual(mortality["compare_percent"], "2.8%")
            mastitis = payload["cows"]["metrics"][2]
            self.assertEqual(mastitis["value"], "9")
            self.assertEqual(mastitis["percent"], "0")
            self.assertNotIn("%", mastitis["percent"])
            self.assertEqual(mastitis["percent_unit"], "cases per 100 cows")
            self.assertEqual(mastitis["compare"], "—")
            self.assertNotIn("compare_percent", mastitis)
            self.assertNotIn("youngstock", payload)
        finally:
            with get_session() as db:
                db.query(HerdInventory).filter(HerdInventory.cow_id.like("disp-%")).delete(
                    synchronize_session=False
                )

    def test_ad_cycles_its_own_pages_and_stays_off_the_farm(self):
        client = self._client(self.keeper.email)
        payload = client.get("/display/ad/api").get_json()
        self.assertEqual(payload["boards"], ["summary", "limits"])
        self.assertEqual(
            [payload["summary"]["gas_yield"]["label"], payload["summary"]["plant_efficiency"]["label"], payload["summary"]["feed_cost"]["label"]],
            ["Gas yield", "Plant efficiency", "Feed cost"],
        )
        self.assertIn("tiles", payload["limits"])
        self.assertNotIn("farm", payload)
        page = client.get("/display/ad")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertNotIn("<button", html.lower())
        self.assertIn('data-api="/display/ad/api"', html)

    def test_the_menu_lists_each_farm_and_ad(self):
        client = self._client(self.keeper.email)
        html = client.get("/").get_data(as_text=True)
        menu = html.split('aria-label="Main"', 1)[1].split("</nav>", 1)[0]
        self.assertLess(menu.index('href="/display/ALH"'), menu.index('href="/display/BNK"'))
        self.assertLess(menu.index('href="/display/BNK"'), menu.index('href="/display/SFR"'))
        self.assertLess(menu.index('href="/display/SFR"'), menu.index('href="/display/PRK"'))
        self.assertLess(menu.index('href="/display/PRK"'), menu.index('href="/display/COF"'))
        self.assertLess(menu.index('href="/display/COF"'), menu.index('href="/display/ad"'))
        self.assertIn("AD", menu.split('href="/display/ad"', 1)[1][:120])
        self.assertLess(menu.index("Milk Quality"), menu.index("Display"))
        self.assertLess(menu.index("AD Plant"), menu.index("Display"))
        self.assertLess(html.index("</nav>"), html.index("sidebar-user"))
        self.assertLess(html.index("</nav>"), html.index(">Sign out<"))
        self.assertNotIn("Sign out", menu)
        self.assertEqual(filter_nav_items(self.keeper)[-1]["id"], "display")
        screen = html.split('class="home-screen-row"', 1)[1].split("<section", 1)[0]
        self.assertIn('data-home-screen="fertility"', screen)
        self.assertNotIn(">Display<", screen)
        self.assertNotIn("home-display-link", html)
        self.assertIn("is-remote-focus", html)
        self.assertIn("ArrowDown", html)
        self.assertIn("ArrowUp", html)
        self.assertIn('openedMenu === "display"', html)
        home = self._client(self.home_only.email)
        home_html = home.get("/").get_data(as_text=True)
        self.assertNotIn('href="/display/ALH"', home_html)
        self.assertNotIn('href="/display"', home_html)
        self.assertNotIn("home-display-link", home_html)
        items = filter_nav_items(self.home_only)
        self.assertNotIn("display", [item["id"] for item in items])

    def test_display_only_lands_on_the_farm_menu(self):
        items = filter_nav_items(self.display_only)
        self.assertEqual([item["id"] for item in items], ["display"])
        self.assertEqual(
            [child["label"] for child in items[0]["children"]],
            ["ALH", "BNK", "SFR", "PRK", "COF"],
        )
        client = self._client(self.display_only.email)
        home = client.get("/")
        self.assertEqual(home.status_code, 302)
        self.assertIn("menu=display", home.headers["Location"])
        page = client.get("/?menu=display")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        menu = html.split('aria-label="Main"', 1)[1].split("</nav>", 1)[0]
        self.assertIn('href="/display/ALH"', menu)
        self.assertNotIn("Home", menu)
        self.assertNotIn("Herd files", html)
        self.assertIn(">ALH</a>", html)
        with patch("services.room_display.youngstock_health_by_farm", return_value=_YOUNG):
            alh = client.get("/display/ALH/api").get_json()
            bnk = client.get("/display/BNK/api").get_json()
        self.assertEqual(
            alh["boards"],
            ["production", "fertility", "cows", "milk_trend", "fertility_trend", "health_trend"],
        )
        self.assertNotIn("youngstock", alh)
        self.assertIn("youngstock", bnk["boards"])
        screen = client.get("/display/ALH")
        self.assertEqual(screen.status_code, 200)
        self.assertIn('data-menu="/?menu=display"', screen.get_data(as_text=True))

        both = self._client(self.home_and_display.email)
        landed = both.get("/")
        self.assertEqual(landed.status_code, 302)
        self.assertIn("menu=display", landed.headers["Location"])
        both_menu = both.get("/?menu=display").get_data(as_text=True)
        both_nav = both_menu.split('aria-label="Main"', 1)[1].split("</nav>", 1)[0]
        self.assertNotIn("Home", both_nav)
        self.assertIn('href="/display/ALH"', both_nav)
        self.assertNotIn("Herd files", both_menu)

    def test_other_menus_keep_home(self):
        ids = [item["id"] for item in filter_nav_items(self.home_and_office)]
        self.assertIn("home", ids)
        self.assertIn("office", ids)
        self.assertEqual(ids[-1], "display")
        client = self._client(self.home_and_office.email)
        page = client.get("/")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Herd files", html)
        menu = html.split('aria-label="Main"', 1)[1].split("</nav>", 1)[0]
        self.assertIn("Home", menu)
        self.assertIn("Office", menu)
        self.assertIn("Display", menu)

        ad_items = filter_nav_items(self.ad_home)
        ad_ids = [item["id"] for item in ad_items]
        self.assertIn("home", ad_ids)
        display = next(item for item in ad_items if item["id"] == "display")
        self.assertEqual([child["label"] for child in display["children"]], ["AD"])

    def test_display_is_a_page_permission_on_the_user_form(self):
        from services.auth import get_user_by_email

        admin = create_user(
            email="display-admin@example.com",
            password="test-pass-123",
            is_admin=True,
        )
        client = self._client(admin.email)
        html = client.get("/users").get_data(as_text=True)
        create = html.split("<h2>Existing users</h2>", 1)[0]
        pages = create.split("<legend>Pages</legend>", 1)[1].split("</fieldset>", 1)[0]
        actions = create.split("<legend>Actions</legend>", 1)[1].split("</fieldset>", 1)[0]
        self.assertIn('name="perm_display"', pages)
        self.assertIn("Display", pages)
        self.assertLess(pages.index("Home"), pages.index("Display"))
        self.assertIn('name="perm_home" value="1" checked', pages)
        self.assertNotIn('name="perm_display" value="1" checked', pages)
        self.assertNotIn("perm_display", actions)

        saved = client.post(
            "/users/create",
            data={
                "email": "screen@example.com",
                "password": "test-pass-123",
                "perm_display": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(saved.status_code, 200)
        account = get_user_by_email("screen@example.com")
        self.assertIsNotNone(account)
        self.assertTrue(account.perm_display)
        self.assertFalse(account.perm_home)
        screen = self._client(account.email)
        menu_page = screen.get("/?menu=display")
        self.assertEqual(menu_page.status_code, 200)
        menu = menu_page.get_data(as_text=True).split('aria-label="Main"', 1)[1].split("</nav>", 1)[0]
        self.assertIn('href="/display/ALH"', menu)
        self.assertNotIn("Home", menu)

    def test_the_farm_screen_has_no_buttons(self):
        client = self._client(self.keeper.email)
        page = client.get("/display/ALH")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertNotIn("<button", html.lower())
        self.assertNotIn("<a ", html.lower())
        self.assertIn('data-api="/display/ALH/api"', html)
        self.assertIn("thomasson-farms-logo.webp", html)
        self.assertIn('class="room-mark room-clock"', html)
        self.assertNotIn("room-updated", html)
        self.assertNotIn(">Thomasson Farms<", html)
        self.assertIn('data-menu="/?menu=display"', html)
        script = Path("static/js/display.js").read_text(encoding="utf-8")
        self.assertIn("Escape", script)
        self.assertIn("Backspace", script)
        self.assertIn("leaveToMenu", script)
        self.assertIn('data-board-ms="20000"', html)
        self.assertEqual(client.get("/display/nope").status_code, 404)

    def test_anonymous_calls_are_refused(self):
        import app as dashboard

        anon = dashboard.app.test_client()
        self.assertEqual(anon.get("/display/ALH/api").status_code, 401)
        self.assertEqual(anon.get("/display/ad/api").status_code, 401)
        self.assertEqual(anon.get("/display/ALH").status_code, 302)

    def test_youngstock_counts_stay_on_the_farm(self):
        with get_session() as db:
            pages = youngstock_health_by_farm(db)
        self.assertEqual(set(pages), {"ALH", "BNK", "SFR", "PRK", "COF"})
        self.assertIn("beef", pages["ALH"])
        self.assertNotIn("beef", pages["BNK"])
        self.assertEqual(pages["ALH"]["calves"]["mortality"], 0)
        self.assertEqual(pages["BNK"]["youngstock"]["pneumonia"], 0)
