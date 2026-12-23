"""Клиент погоды Open-Meteo (бесплатно, без API-ключа) с кешем и фолбэком."""

from __future__ import annotations

from datetime import datetime
import threading
import time
from typing import Any

import requests

from .config import WEATHER_CACHE_SECONDS

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

WEEKDAYS_RU = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")

# WMO weather_code -> (русское описание, тип ч/б иконки)
WMO_MAP: dict[int, tuple[str, str]] = {
    0: ("Ясно", "sun"),
    1: ("Малооблачно", "partly"),
    2: ("Переменная облачность", "partly"),
    3: ("Пасмурно", "cloud"),
    45: ("Туман", "fog"),
    48: ("Изморозь", "fog"),
    51: ("Слабая морось", "rain"),
    53: ("Морось", "rain"),
    55: ("Сильная морось", "rain"),
    56: ("Ледяная морось", "rain"),
    57: ("Сильная лед. морось", "rain"),
    61: ("Небольшой дождь", "rain"),
    63: ("Дождь", "rain"),
    65: ("Сильный дождь", "rain"),
    66: ("Ледяной дождь", "rain"),
    67: ("Сильный лед. дождь", "rain"),
    71: ("Небольшой снег", "snow"),
    73: ("Снег", "snow"),
    75: ("Сильный снег", "snow"),
    77: ("Снежные зёрна", "snow"),
    80: ("Ливень", "rain"),
    81: ("Сильный ливень", "rain"),
    82: ("Очень сильный ливень", "rain"),
    85: ("Снегопад", "snow"),
    86: ("Сильный снегопад", "snow"),
    95: ("Гроза", "storm"),
    96: ("Гроза с градом", "storm"),
    99: ("Сильная гроза", "storm"),
}


def describe_wmo(code: int | None) -> tuple[str, str]:
    """Возвращает (описание на русском, ключ иконки) по коду WMO."""
    if code is None:
        return "Нет данных", "cloud"
    return WMO_MAP.get(int(code), ("Облачно", "cloud"))


def geocode_city(city: str) -> dict[str, Any]:
    """Ищет координаты города через Open-Meteo Geocoding API."""
    query = (city or "").strip()
    if not query:
        raise ValueError("Укажите название города")
    resp = requests.get(
        GEOCODING_URL,
        params={"name": query, "count": 1, "language": "ru", "format": "json"},
        timeout=6,
    )
    resp.raise_for_status()
    data = resp.json()
    results = data.get("results") or []
    if not results:
        raise ValueError(f"Город «{query}» не найден")
    first = results[0]
    name = first.get("name") or query
    admin = first.get("admin1") or ""
    country = first.get("country") or ""
    return {
        "city": name,
        "region": ", ".join(p for p in (admin, country) if p),
        "lat": float(first["latitude"]),
        "lon": float(first["longitude"]),
    }


def _offline_fallback(city: str, error_msg: str = "") -> dict[str, Any]:
    now_hour = datetime.now().hour
    hourly = [
        {"time": f"{(now_hour + i) % 24:02d}:00", "temp": None, "icon": "cloud", "label": "Нет сети"}
        for i in range(1, 5)
    ]
    daily = []
    today_idx = datetime.now().weekday()
    for i in range(4):
        daily.append(
            {
                "day": "Сегодня" if i == 0 else WEEKDAYS_RU[(today_idx + i) % 7],
                "min": None,
                "max": None,
                "icon": "cloud",
                "label": "Нет сети",
            }
        )
    return {
        "city": city,
        "offline": True,
        "error": error_msg or "Нет подключения к Open-Meteo",
        "updated_at": datetime.now().strftime("%H:%M"),
        "current": {
            "temp": None,
            "feels_like": None,
            "humidity": None,
            "wind_kmh": None,
            "wind_ms": None,
            "pressure_mmhg": None,
            "code": None,
            "label": "Нет связи с сервером погоды",
            "icon": "cloud",
        },
        "hourly": hourly,
        "daily": daily,
    }


class WeatherService:
    """Кеширующий клиент погоды Open-Meteo."""

    def __init__(self, cache_seconds: int = WEATHER_CACHE_SECONDS) -> None:
        self._cache_seconds = cache_seconds
        self._lock = threading.Lock()
        self._cache_key: tuple[float, float, str] | None = None
        self._cache_ts: float = 0.0
        self._cache_data: dict[str, Any] | None = None

    def get_weather(
        self,
        city: str,
        lat: float,
        lon: float,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        key = (round(float(lat), 3), round(float(lon), 3), city)
        with self._lock:
            if (
                not force
                and self._cache_data is not None
                and self._cache_key == key
                and (time.time() - self._cache_ts) < self._cache_seconds
            ):
                return self._cache_data

        try:
            data = self._fetch_open_meteo(city, lat, lon)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if self._cache_data is not None and self._cache_key == key:
                    stale = dict(self._cache_data)
                    stale["offline"] = True
                    stale["error"] = f"Кеш (ошибка сети: {exc})"
                    return stale
            return _offline_fallback(city, str(exc))

        with self._lock:
            self._cache_key = key
            self._cache_ts = time.time()
            self._cache_data = data
        return data

    def _fetch_open_meteo(self, city: str, lat: float, lon: float) -> dict[str, Any]:
        resp = requests.get(
            FORECAST_URL,
            params={
                "latitude": lat,
                "longitude": lon,
                "current": (
                    "temperature_2m,relative_humidity_2m,apparent_temperature,"
                    "weather_code,wind_speed_10m,surface_pressure"
                ),
                "hourly": "temperature_2m,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min",
                "timezone": "auto",
                "forecast_days": 5,
            },
            timeout=6,
        )
        resp.raise_for_status()
        payload = resp.json()

        current_raw = payload.get("current") or {}
        wmo = current_raw.get("weather_code")
        label, icon = describe_wmo(wmo)
        wind_kmh = current_raw.get("wind_speed_10m")
        wind_ms = round(float(wind_kmh) / 3.6, 1) if wind_kmh is not None else None
        pressure_hpa = current_raw.get("surface_pressure")
        pressure_mmhg = round(float(pressure_hpa) * 0.750062) if pressure_hpa is not None else None

        # Ближайшие 4 часа (с шагом 2 часа для более полезной сводки)
        hourly_raw = payload.get("hourly") or {}
        h_times = hourly_raw.get("time") or []
        h_temps = hourly_raw.get("temperature_2m") or []
        h_codes = hourly_raw.get("weather_code") or []
        now_local = current_raw.get("time") or datetime.now().strftime("%Y-%m-%dT%H:00")
        now_prefix = now_local[:13]

        start_idx = 0
        for idx, t_str in enumerate(h_times):
            if t_str[:13] >= now_prefix:
                start_idx = idx + 1
                break

        hourly_list: list[dict[str, Any]] = []
        for offset in (0, 2, 4, 6):
            idx = start_idx + offset
            if idx < len(h_times):
                h_label, h_icon = describe_wmo(h_codes[idx] if idx < len(h_codes) else None)
                hourly_list.append(
                    {
                        "time": h_times[idx][11:16],
                        "temp": round(float(h_temps[idx])) if idx < len(h_temps) and h_temps[idx] is not None else None,
                        "icon": h_icon,
                        "label": h_label,
                    }
                )

        # Прогноз на 4 дня
        daily_raw = payload.get("daily") or {}
        d_times = daily_raw.get("time") or []
        d_codes = daily_raw.get("weather_code") or []
        d_max = daily_raw.get("temperature_2m_max") or []
        d_min = daily_raw.get("temperature_2m_min") or []

        daily_list: list[dict[str, Any]] = []
        for idx in range(min(4, len(d_times))):
            dt = datetime.strptime(d_times[idx], "%Y-%m-%d")
            day_name = "Сегодня" if idx == 0 else ("Завтра" if idx == 1 else WEEKDAYS_RU[dt.weekday()])
            d_label, d_icon = describe_wmo(d_codes[idx] if idx < len(d_codes) else None)
            daily_list.append(
                {
                    "day": day_name,
                    "date": dt.strftime("%d.%m"),
                    "min": round(float(d_min[idx])) if idx < len(d_min) and d_min[idx] is not None else None,
                    "max": round(float(d_max[idx])) if idx < len(d_max) and d_max[idx] is not None else None,
                    "icon": d_icon,
                    "label": d_label,
                }
            )

        return {
            "city": city,
            "offline": False,
            "error": "",
            "updated_at": datetime.now().strftime("%H:%M"),
            "current": {
                "temp": round(float(current_raw["temperature_2m"])) if current_raw.get("temperature_2m") is not None else None,
                "feels_like": round(float(current_raw["apparent_temperature"])) if current_raw.get("apparent_temperature") is not None else None,
                "humidity": round(float(current_raw["relative_humidity_2m"])) if current_raw.get("relative_humidity_2m") is not None else None,
                "wind_kmh": round(float(wind_kmh), 1) if wind_kmh is not None else None,
                "wind_ms": wind_ms,
                "pressure_mmhg": pressure_mmhg,
                "code": wmo,
                "label": label,
                "icon": icon,
            },
            "hourly": hourly_list,
            "daily": daily_list,
        }
