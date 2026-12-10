"""The AD weather box is prefilled from the Nantwich forecast and stays editable."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date
from unittest.mock import patch

import requests

_fd, _DB_PATH = tempfile.mkstemp(prefix="ad-weather-", suffix=".sqlite")
os.close(_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from services.ad_plant import load_day, save_day  # noqa: E402
from services.ad_weather import (  # noqa: E402
    _cache,
    forecast_line,
    opening_reading_inputs,
    suggest_weather,
)
from services.database import AdDailyEntry, get_session, init_db  # noqa: E402
from services.farms import NANTWICH  # noqa: E402

TODAY = date(2026, 12, 10)


class _Forecast:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def _payload(temp=8.4, code=0, hour="07:00"):
    return {
        "hourly": {
            "time": [f"{TODAY.isoformat()}T{hour}"],
            "temperature_2m": [temp],
            "weather_code": [code],
        }
    }


class AdWeatherTests(unittest.TestCase):
    def setUp(self):
        _cache.clear()
        init_db()
        with get_session() as db:
            db.query(AdDailyEntry).delete(synchronize_session=False)

    def test_forecast_line_matches_the_sheet_style(self):
        self.assertEqual(forecast_line(0, 8), "Dry 8°c")
        self.assertEqual(forecast_line(1, 11.2), "Dry 11.2°c")
        self.assertEqual(forecast_line(3, 11), "Cloudy 11°c")
        self.assertEqual(forecast_line(61, 9.5), "Wet 9.5°c")
        self.assertEqual(forecast_line(71, -1), "Snow -1°c")
        self.assertEqual(forecast_line(95, 16), "Storm 16°c")
        self.assertEqual(forecast_line(None, None), "")

    def test_opening_a_blank_day_prefills_weather_and_leaves_it_editable(self):
        def fake_get(url, params=None, timeout=None):
            self.assertEqual(url, "https://api.open-meteo.com/v1/forecast")
            self.assertEqual(params["latitude"], NANTWICH[0])
            self.assertEqual(params["longitude"], NANTWICH[1])
            self.assertEqual(params["timezone"], "Europe/London")
            return _Forecast(_payload())

        with patch("services.ad_weather.requests.get", side_effect=fake_get):
            opened = opening_reading_inputs({"weather": "", "ch4": ""}, TODAY, today=TODAY)
        self.assertEqual(opened["weather"], "Dry 8.4°c")
        self.assertEqual(opened["ch4"], "")

        kept = opening_reading_inputs({"weather": "Frost -1°c"}, TODAY, today=TODAY)
        self.assertEqual(kept["weather"], "Frost -1°c")

        posted = opening_reading_inputs(
            {"weather": ""},
            TODAY,
            {"weather": "Wet 2°c", "ch4": "54"},
            today=TODAY,
        )
        self.assertEqual(posted["weather"], "Wet 2°c")
        self.assertEqual(posted["ch4"], "54")

    def test_a_missing_forecast_does_not_block_saving(self):
        def explode(*_args, **_kwargs):
            raise requests.ConnectionError("forecast down")

        with patch("services.ad_weather.requests.get", side_effect=explode):
            self.assertEqual(suggest_weather(TODAY, today=TODAY), "")
            opened = opening_reading_inputs({"weather": "", "ch4": "54.1"}, TODAY, today=TODAY)
        self.assertEqual(opened.get("weather", ""), "")
        with get_session() as db:
            save_day(db, TODAY, readings={"ch4": "54.1", "weather": opened.get("weather", "")})
        with get_session() as db:
            loaded = load_day(db, TODAY)
        self.assertEqual(loaded["readings"]["ch4"], 54.1)
        self.assertNotIn("weather", loaded["readings"])


if __name__ == "__main__":
    unittest.main()
