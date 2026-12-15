"""Refresh on the gateway page shows it is retrying and says when it still fails."""

from __future__ import annotations

import os
import subprocess
import unittest


class GatewayRetryTests(unittest.TestCase):
    def test_refresh_retries_the_failed_url_and_reports_a_failure(self) -> None:
        script = os.path.join(os.path.dirname(__file__), "gateway_retry_client.js")
        completed = subprocess.run(
            ["node", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


if __name__ == "__main__":
    unittest.main()
