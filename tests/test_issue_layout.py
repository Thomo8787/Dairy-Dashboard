"""Home Issues: grouped by farm then category, two columns on desktop, phones unchanged."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest

_fd, _DB_PATH = tempfile.mkstemp(prefix="issue-layout-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FLASK_USE_RELOADER"] = "true"
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import app as dashboard  # noqa: E402
from services.auth import create_user  # noqa: E402
from services.farms import HERD_FARM_OPTIONS  # noqa: E402

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_GROUPS_JS = os.path.join(_ROOT, "static", "js", "issue-groups.js")
_CSS = os.path.join(_ROOT, "static", "css", "app.css")
_CATEGORIES = [["Production", "milk"], ["Fertility", "fertility"], ["Health", "health"]]


def _group(grouped, farm_order=HERD_FARM_OPTIONS):
    script = (
        "const { groupIssuesByFarm } = require(process.argv[1]);"
        "const [grouped, categories, farms] = JSON.parse(process.argv[2]);"
        "process.stdout.write(JSON.stringify(groupIssuesByFarm(grouped, categories, farms)));"
    )
    completed = subprocess.run(
        ["node", "-e", script, _GROUPS_JS, json.dumps([grouped, _CATEGORIES, list(farm_order)])],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(completed.stdout)


def _issue(farm, label):
    return {"farm": farm, "metric": "x", "label": label}


class IssueGroupingTests(unittest.TestCase):
    def test_farm_order_is_alh_bnk_sfr_prk_cof(self):
        self.assertEqual(HERD_FARM_OPTIONS, ("ALH", "BNK", "SFR", "PRK", "COF"))

    def test_groups_by_farm_then_category_and_skips_empty_groups(self):
        grouped = {
            "milk": [_issue("COF", "SCC"), _issue("ALH", "Bactoscan"), _issue("BNK", "Litres")],
            "fertility": [_issue("BNK", "Conception"), _issue("ALH", "Pregnancy rate")],
            "health": [_issue("ALH", "Mastitis"), _issue("PRK", "Pneumonia")],
        }
        groups = _group(grouped)
        self.assertEqual(
            [group["title"] for group in groups],
            [
                "ALH Production",
                "ALH Fertility",
                "ALH Health",
                "BNK Production",
                "BNK Fertility",
                "PRK Health",
                "COF Production",
            ],
        )
        self.assertEqual(groups[0]["category"], "Production")
        self.assertEqual([item["label"] for item in groups[0]["items"]], ["Bactoscan"])

    def test_keeps_the_order_within_a_group(self):
        grouped = {"milk": [_issue("SFR", "B"), _issue("SFR", "A"), _issue("SFR", "C")]}
        groups = _group(grouped)
        self.assertEqual([item["label"] for item in groups[0]["items"]], ["B", "A", "C"])

    def test_farm_prefixed_issues_join_that_farm(self):
        groups = _group({"health": [_issue("SFR beef calves", "Scours")]})
        self.assertEqual([group["title"] for group in groups], ["SFR Health"])

    def test_non_farm_issues_follow_the_farms_by_category(self):
        grouped = {
            "milk": [_issue("", "Tank"), _issue("ALH", "SCC")],
            "fertility": [_issue("Sire", "Bull X"), _issue("Farms", "21-day"), _issue("Youngstock", "Heifers")],
            "health": [_issue("Dairy calves", "Scours"), _issue("COF", "Mastitis")],
        }
        groups = _group(grouped)
        self.assertEqual(
            [group["title"] for group in groups],
            [
                "ALH Production",
                "COF Health",
                "Herd-wide Production",
                "Herd-wide Fertility",
                "Herd-wide Health",
            ],
        )
        self.assertEqual(
            [item["label"] for item in groups[3]["items"]],
            ["Bull X", "21-day", "Heifers"],
        )

    def test_nothing_to_show_gives_no_groups(self):
        self.assertEqual(_group({"milk": [], "fertility": [], "health": []}), [])


class IssuePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        create_user(
            email="issue-layout@example.com",
            password="test-pass-123",
            permissions={"perm_home": True, "perm_milk_quality": True, "perm_events": True},
        )
        cls.client = dashboard.app.test_client()
        login = cls.client.post(
            "/login",
            data={"email": "issue-layout@example.com", "password": "test-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 302
        cls.html = cls.client.get("/").get_data(as_text=True)

    def test_home_loads_the_grouping_script_before_the_issue_list(self):
        self.assertIn("/static/js/issue-groups.js", self.html)
        self.assertLess(
            self.html.index("/static/js/issue-groups.js"),
            self.html.index("window.groupIssuesByFarm(grouped, issueGroups, farmOrder)"),
        )
        self.assertIn('const farmOrder = ["ALH", "BNK", "SFR", "PRK", "COF"];', self.html)

    def test_speech_follows_the_same_order(self):
        self.assertIn("window.groupIssuesByFarm(current, issueGroups, farmOrder)", self.html)

    def test_cards_have_a_more_toggle_and_keep_the_archive_call(self):
        self.assertIn('more.className = "home-issue-more"', self.html)
        self.assertIn("row.append(link, comment, more, action)", self.html)
        self.assertIn("setArchived(issue, archiveOn)", self.html)
        self.assertIn('renderGroups(list, current, "Archive", true)', self.html)
        self.assertIn('renderGroups(archivedList, parked, "Restore", false)', self.html)

    def test_grouping_script_is_served(self):
        response = self.client.get("/static/js/issue-groups.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("groupIssuesByFarm", response.get_data(as_text=True))
        response.close()


class IssueCssTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(_CSS, encoding="utf-8") as handle:
            cls.css = handle.read()

    def _block(self, query):
        start = self.css.index(f"@media ({query}) {{\n  .home-issue")
        depth = 0
        for index in range(start, len(self.css)):
            if self.css[index] == "{":
                depth += 1
            elif self.css[index] == "}":
                depth -= 1
                if depth == 0:
                    return self.css[start:index]
        raise AssertionError(query)

    def test_two_columns_only_on_wide_screens(self):
        wide = self._block("min-width: 1100px")
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr))", wide)

    def test_desktop_puts_archive_under_the_note_and_clamps_it(self):
        desktop = self._block("min-width: 561px")
        self.assertIn('"tile comment"', desktop)
        self.assertIn('"tile action"', desktop)
        self.assertIn("-webkit-line-clamp: 3", desktop)

    def test_phone_layout_is_unchanged(self):
        phone = self._block("max-width: 560px")
        self.assertIn("position: absolute;", phone)
        self.assertNotIn("line-clamp", phone)
        self.assertNotIn("grid", phone)
        self.assertRegex(self.css, re.compile(r"\.home-issue-more \{\n  display: none;\n\}"))


if __name__ == "__main__":
    unittest.main()
