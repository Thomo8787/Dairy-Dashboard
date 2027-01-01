"""Two animals with the same ear tag raise an Issues comment."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

import pandas as pd

_fd, _DB_PATH = tempfile.mkstemp(prefix="duplicate-ear-tag-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.database import (  # noqa: E402
    HerdBirth,
    HerdInventory,
    HerdSharedBirthEarTag,
    get_session,
    init_db,
)
from services.duplicate_ear_tag_issues import (  # noqa: E402
    duplicate_ear_tag_issues,
    replace_shared_birth_ear_tags,
    shared_birth_ear_tag_rows,
)
from services.events_common import health_issues  # noqa: E402
from services.herd_birth_import import _clean_birth_dataframe  # noqa: E402
from services.home_tiles import refresh_home_tiles, stored_herd_issues  # noqa: E402


def _birth_frame(rows: list[tuple[str, str, str]]) -> pd.DataFrame:
    frame = pd.DataFrame(
        [
            {
                "ID": cow_id,
                "ETAG": etag,
                "BDAT": "22/12/26",
                "CBRD": 254,
                "GNDR": "F",
                "Farm": farm,
            }
            for farm, cow_id, etag in rows
        ]
    )
    return frame


class DuplicateEarTagIssueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_session() as db:
            db.query(HerdBirth).delete()
            db.query(HerdInventory).delete()
            db.query(HerdSharedBirthEarTag).delete()

    def test_two_herd_animals_with_the_same_ear_tag_raise_an_issue(self):
        with get_session() as db:
            db.add(HerdInventory(farm="SFR", cow_id="101814", etag="UK433500101814"))
            db.add(HerdInventory(farm="SFR", cow_id="201815", etag="UK433500101814"))
            db.flush()
            issues = duplicate_ear_tag_issues(db)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["farm"], "SFR")
        self.assertEqual(issues[0]["metric"], "duplicate_ear_tag")
        comment = issues[0]["comment"]
        self.assertIn("SFR", comment)
        self.assertIn("101814", comment)
        self.assertIn("201815", comment)
        self.assertIn("UK433500101814", comment)

    def test_birth_import_keeps_the_first_row_and_still_names_both_animals(self):
        frame = _birth_frame(
            [
                ("SFR", "101814", "UK433500101814"),
                ("SFR", "201815", "UK433500101814"),
            ]
        )
        cleaned, dropped = _clean_birth_dataframe(frame)
        self.assertEqual(dropped, 1)
        self.assertEqual(list(cleaned["ID"].astype(str)), ["101814"])
        shared = shared_birth_ear_tag_rows(frame)
        self.assertEqual({row["cow_id"] for row in shared}, {"101814", "201815"})
        with get_session() as db:
            db.add(
                HerdBirth(
                    farm="SFR",
                    cow_id="101814",
                    etag="UK433500101814",
                    bdat=dt.date(2026, 12, 22),
                )
            )
            replace_shared_birth_ear_tags(db, "SFR", frame)
            db.flush()
            issues = duplicate_ear_tag_issues(db)
        self.assertEqual(len(issues), 1)
        comment = issues[0]["comment"]
        self.assertIn("SFR", comment)
        self.assertIn("101814", comment)
        self.assertIn("201815", comment)
        self.assertIn("UK433500101814", comment)

    def test_a_renumbered_animal_on_births_and_the_herd_file_is_not_an_issue(self):
        with get_session() as db:
            db.add(
                HerdBirth(
                    farm="SFR",
                    cow_id="3022",
                    etag="UK433500100022",
                    bdat=dt.date(2025, 5, 7),
                )
            )
            db.add(HerdInventory(farm="SFR", cow_id="93022", etag="UK433500100022"))
            db.flush()
            self.assertEqual(duplicate_ear_tag_issues(db), [])

    def test_two_herd_animals_still_raise_when_births_kept_only_one_row(self):
        with get_session() as db:
            db.add(
                HerdBirth(
                    farm="SFR",
                    cow_id="701813",
                    etag="UK433500701813",
                    bdat=dt.date(2026, 12, 22),
                )
            )
            db.add(HerdInventory(farm="SFR", cow_id="101814", etag="UK433500701813"))
            db.add(HerdInventory(farm="SFR", cow_id="701813", etag="UK433500701813"))
            db.flush()
            issues = duplicate_ear_tag_issues(db)
        self.assertEqual(len(issues), 1)
        comment = issues[0]["comment"]
        self.assertIn("SFR", comment)
        self.assertIn("101814", comment)
        self.assertIn("701813", comment)
        self.assertIn("UK433500701813", comment)

    def test_the_same_animal_on_births_and_the_herd_file_is_not_an_issue(self):
        with get_session() as db:
            db.add(
                HerdBirth(
                    farm="SFR",
                    cow_id="101814",
                    etag="UK433500101814",
                    bdat=dt.date(2026, 12, 22),
                )
            )
            db.add(HerdInventory(farm="SFR", cow_id="101814", etag="UK433500101814"))
            db.flush()
            self.assertEqual(duplicate_ear_tag_issues(db), [])

    def test_health_issues_include_the_shared_ear_tag(self):
        with get_session() as db:
            db.add(HerdInventory(farm="SFR", cow_id="101814", etag="UK433500101814"))
            db.add(HerdInventory(farm="SFR", cow_id="201815", etag="UK433500101814"))
            db.flush()
            issues = [
                issue
                for issue in health_issues(db, dt.date(2026, 12, 31))
                if issue["metric"] == "duplicate_ear_tag"
            ]
        self.assertEqual(len(issues), 1)
        self.assertIn("101814", issues[0]["comment"])
        self.assertIn("201815", issues[0]["comment"])

    def test_saved_home_issues_include_the_shared_ear_tag(self):
        with get_session() as db:
            db.add(HerdInventory(farm="SFR", cow_id="101814", etag="UK433500101814"))
            db.add(HerdInventory(farm="SFR", cow_id="201815", etag="UK433500101814"))
            refresh_home_tiles(db, parts="herd")
            issues = [
                issue
                for issue in stored_herd_issues(db)
                if issue.get("metric") == "duplicate_ear_tag"
            ]
        self.assertEqual(len(issues), 1)
        comment = issues[0]["comment"]
        self.assertIn("SFR", comment)
        self.assertIn("101814", comment)
        self.assertIn("201815", comment)
        self.assertIn("UK433500101814", comment)


if __name__ == "__main__":
    unittest.main()
