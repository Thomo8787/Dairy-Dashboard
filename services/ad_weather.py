"""Prefill the AD weather line from the local forecast.

The reading form still shows an ordinary text field, so a wrong line can be
corrected. If the forecast cannot be fetched, the field stays blank and
saving the day does not depend on it.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

import requests

from services.farms import NANTWICH

logger = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_READING_HOUR = 7
_cache: dict[date, str] = {}


def _condition(code) -> str:
    """A short word in the same style as the yard sheet: Dry, Wet, Snow."""
    if code is None:
        return ""
    try:
        number = int(code)
    except (TypeError, ValueError):
        return ""
    if number in (0, 1):
        return "Dry"
    if number in (2, 3):
        return "Cloudy"
    if number in (45, 48):
        return "Fog"
    if number in (71, 73, 75, 77, 85, 86):
        return "Snow"
    if number in (95, 96, 99):
        return "Storm"
    if 51 <= number <= 67 or number in (80, 81, 82):
        return "Wet"
    return ""


def _temperature(value) -> str:
    number = round(float(value), 1)
    if number.is_integer():
        return str(int(number))
    return f"{number:.1f}"


def forecast_line(code, temperature) -> str:
    """One editable note, such as ``Dry 8°c`` or ``Wet 9.5°c``."""
    word = _condition(code)
    if temperature is None:
        return word[:80]
    try:
        temp = _temperature(temperature)
    except (TypeError, ValueError):
        return word[:80]
    if not word:
        return f"{temp}°c"
    return f"{word} {temp}°c"


def _window(on_date: date, today: date) -> tuple[int, int] | None:
    if on_date < today - timedelta(days=92) or on_date > today + timedelta(days=16):
        return None
    past = max((today - on_date).days, 0)
    future = max((on_date - today).days + 1, 1)
    return past, future


def _hour_index(times: list, on_date: date) -> int | None:
    target = f"{on_date.isoformat()}T{_READING_HOUR:02d}:00"
    prefix = f"{on_date.isoformat()}T"
    fallback = None
    fallback_distance = None
    for index, stamp in enumerate(times):
        text = str(stamp)
        if text == target:
            return index
        if not text.startswith(prefix) or len(text) < 13:
            continue
        try:
            hour = int(text[11:13])
            minute = int(text[14:16]) if len(text) >= 16 else 0
        except ValueError:
            continue
        distance = abs(hour * 60 + minute - _READING_HOUR * 60)
        if fallback_distance is None or distance < fallback_distance:
            fallback = index
            fallback_distance = distance
    return fallback


def _fetch(on_date: date, today: date) -> str:
    window = _window(on_date, today)
    if window is None:
        return ""
    past_days, forecast_days = window
    lat, lon = NANTWICH
    response = requests.get(
        FORECAST_URL,
        params={
            "latitude": lat,
            "longitude": lon,
            "hourly": "temperature_2m,weather_code",
            "timezone": "Europe/London",
            "past_days": past_days,
            "forecast_days": forecast_days,
        },
        timeout=(3, 5),
    )
    response.raise_for_status()
    hourly = response.json().get("hourly") or {}
    times = hourly.get("time") or []
    index = _hour_index(times, on_date)
    if index is None:
        return ""
    temps = hourly.get("temperature_2m") or []
    codes = hourly.get("weather_code") or []
    temperature = temps[index] if index < len(temps) else None
    code = codes[index] if index < len(codes) else None
    return forecast_line(code, temperature)


def _as_date(on_date) -> date:
    if isinstance(on_date, datetime):
        return on_date.date()
    if isinstance(on_date, date):
        return on_date
    return date.fromisoformat(str(on_date)[:10])


def suggest_weather(on_date, *, today: date | None = None) -> str:
    """Forecast line for this day, or '' when the forecast is unavailable."""
    on_date = _as_date(on_date)
    cached = _cache.get(on_date)
    if cached is not None:
        return cached
    try:
        line = _fetch(on_date, today or date.today())
    except Exception as exc:
        logger.warning("AD forecast unavailable: %s", exc)
        line = ""
    _cache[on_date] = line
    return line


def prefill_weather(inputs: dict | None, on_date, *, today: date | None = None) -> dict:
    """Fill a blank weather box. A line already typed is left as it is."""
    stored = dict(inputs or {})
    if str(stored.get("weather") or "").strip():
        return stored
    suggestion = suggest_weather(on_date, today=today)
    if suggestion:
        stored["weather"] = suggestion
    return stored


def opening_reading_inputs(stored: dict, on_date, posted=None, *, today: date | None = None) -> dict:
    """Values for the reading form when a day is opened.

    A form that was just posted is shown as typed. A fresh open gets the
    forecast only where weather is still blank.
    """
    if posted is not None:
        return posted
    return prefill_weather(stored, on_date, today=today)
