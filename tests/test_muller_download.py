"""The Müller folder keeps the latest month CSV for each farm."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts.muller_download import _retire_older_csvs


class RetireOlderCsvTests(unittest.TestCase):
    def test_deletes_the_earlier_month_and_leaves_other_farms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            current = folder / "ALH_MULLER_collection_details_for_2026-12.csv"
            previous = folder / "ALH_MULLER_collection_details_for_2026-11.csv"
            other = folder / "BNK_MULLER_collection_details_for_2026-11.csv"
            current.write_text("december", encoding="utf-8")
            previous.write_text("november", encoding="utf-8")
            other.write_text("bank", encoding="utf-8")

            removed = _retire_older_csvs(folder, "ALH", current.name)

            self.assertEqual(removed, ["ALH_MULLER_collection_details_for_2026-11.csv"])
            self.assertTrue(current.exists())
            self.assertFalse(previous.exists())
            self.assertTrue(other.exists())


if __name__ == "__main__":
    unittest.main()
