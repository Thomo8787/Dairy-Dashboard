"""The Milk Collection dialog shows a clear result for every Save and never sends one Save twice."""

from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates" / "milk_quality"


class CollectionEntryClientTests(unittest.TestCase):
    def test_save_flow(self) -> None:
        script = os.path.join(os.path.dirname(__file__), "collection_entry_client.js")
        completed = subprocess.run(["node", script], capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_shared_partial_loads_the_save_script(self) -> None:
        partial = (TEMPLATES / "_collection_entry.html").read_text(encoding="utf-8")
        script = partial.split("{% macro script() %}", 1)[1]
        self.assertIn("js/collection-entry.js", script)
        self.assertIn("CollectionEntry.init(", script)
        self.assertIn('"milk-collection:saved"', script)
        self.assertNotIn("fetch(", script)
        modal = partial.split("{% macro modal(farms) %}", 1)[1].split("{% endmacro %}", 1)[0]
        for element_id in ("add-collection-fields", "add-collection-status", "add-collection-reload"):
            self.assertIn(f'id="{element_id}"', modal)

    def test_collections_keeps_the_saved_message_while_the_table_reloads(self) -> None:
        page = (TEMPLATES / "collections.html").read_text(encoding="utf-8")
        listener = page.split('document.addEventListener("milk-collection:saved"', 1)[1][:200]
        self.assertIn("loadResults({ keepMessage: true });", listener)

    def test_edit_dialog_formats_temperature_in_the_page_script(self) -> None:
        page = (TEMPLATES / "collections.html").read_text(encoding="utf-8")
        script = page.split("{% block scripts %}", 1)[1]
        formatter = script.index("function formatTemp(value)")
        call = script.index("formatTemp(row.temp_c)")
        self.assertLess(formatter, call)
        body = script[formatter:call]
        self.assertIn('value == null || value === ""', body)
        self.assertIn("toFixed(2)", body)


if __name__ == "__main__":
    unittest.main()
