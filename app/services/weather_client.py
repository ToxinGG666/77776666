from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

OPENWEATHER_BASE_URL = "https://api.openweathermap.org/data/2.5"
ALLOWED_UNITS = {"metric", "imperial"}
ALLOWED_LANGS = {"zh_tw", "en", "ja"}

WEATHER_ICON_EMOJI = {
    "01d": "☀️",
    "01n": "🌙",
    "02d": "⛅",
    "02n": "☁️",
    "03d": "☁️",
    "03n": "☁️",
    "04d": "☁️",
    "04n": "☁️",
    "09d": "🌧️",
    "09n": "🌧️",
    "10d": "🌦️",
    "10n": "🌧️",
    "11d": "⛈️",
    "11n": "⛈️",
    "13d": "❄️",
    "13n": "❄️",
    "50d": "🌫️",
    "50n": "🌫️",
}


class WeatherAPIError(Exception):
    """Sanitized error raised when calling the upstream weather service."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def sanitize_city(city: str, max_length: int = 80) -> str:
    cleaned = " ".join(city.strip().split())
    if not cleaned:
        raise WeatherAPIError("請輸入城市名稱（例如：Taipei、Tokyo、London）。", status_code=400)
    if len(cleaned) > max_length:
        raise WeatherAPIError(f"城市名稱過長，請控制在 {max_length} 個字元以內。", status_code=400)
    return cleaned


def sanitize_units(units: str) -> str:
    value = (units or "metric").strip().lower()
    return value if value in ALLOWED_UNITS else "metric"


def sanitize_lang(lang: str) -> str:
    value = (lang or "zh_tw").strip().lower()
    return value if value in ALLOWED_LANGS else "zh_tw"


def build_cache_key(city: str, lang: str, units: str) -> str:
    normalized_city = " ".join(city.strip().lower().split())
    return f"{normalized_city}:{sanitize_lang(lang)}:{sanitize_units(units)}"


def _emoji_for(icon: str | None) -> str:
    return WEATHER_ICON_EMOJI.get(icon or "", "🌡️")


def _format_local_time(timestamp: int | None, tz_offset_seconds: int) -> str:
    if timestamp is None:
        return "--:--"
    tz = timezone(timedelta(seconds=tz_offset_seconds))
    return datetime.fromtimestamp(timestamp, tz=tz).strftime("%H:%M")


def _format_updated_at(timestamp: int | None, tz_offset_seconds: int) -> str:
    if timestamp is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    tz = timezone(timedelta(seconds=tz_offset_seconds))
    dt = datetime.fromtimestamp(timestamp, tz=tz)
    offset_hours = tz_offset_seconds // 3600
    sign = "+" if offset_hours >= 0 else ""
    return f"{dt.strftime('%Y-%m-%d %H:%M')} (UTC{sign}{offset_hours})"


def _aggregate_forecast(forecast_data: dict[str, Any], tz_offset_seconds: int) -> list[dict[str, Any]]:
    tz = timezone(timedelta(seconds=tz_offset_seconds))
    grouped: dict[str, list[dict[str, Any]]] = {}

    for item in forecast_data.get("list", []):
        dt_ts = item.get("dt")
        if dt_ts is None:
            continue
        date_str = datetime.fromtimestamp(dt_ts, tz=tz).strftime("%m/%d")
        grouped.setdefault(date_str, []).append(item)

    daily: list[dict[str, Any]] = []
    for date_str, entries in list(grouped.items())[:5]:
        temps_min = [
            e.get("main", {}).get("temp_min")
            for e in entries
            if isinstance(e.get("main", {}).get("temp_min"), (int, float))
        ]
        temps_max = [
            e.get("main", {}).get("temp_max")
            for e in entries
            if isinstance(e.get("main", {}).get("temp_max"), (int, float))
        ]
        pops = [
            int(round(float(e.get("pop", 0)) * 100))
            for e in entries
            if isinstance(e.get("pop", 0), (int, float))
        ]
        # Pick the entry closest to midday (12:00) for a representative condition
        representative = min(
            entries,
            key=lambda e: abs(datetime.fromtimestamp(e["dt"], tz=tz).hour - 12),
        )
        weather_list = representative.get("weather") or [{}]
        w = weather_list[0]
        icon = w.get("icon", "03d")

        daily.append(
            {
                "date": date_str,
                "description": w.get("description", ""),
                "icon": icon,
                "emoji": _emoji_for(icon),
                "temp_min": round(min(temps_min), 1) if temps_min else None,
                "temp_max": round(max(temps_max), 1) if temps_max else None,
                "pop": max(pops) if pops else 0,
            }
        )
    return daily


def _map_upstream_error(status_code: int) -> WeatherAPIError:
    if status_code == 401:
        return WeatherAPIError(
            "API Key 無效或尚未啟用（OpenWeatherMap 新建的 Key 通常需幾分鐘到數小時生效）。",
            status_code=401,
        )
    if status_code == 404:
        return WeatherAPIError(
            "找不到這個城市，請嘗試英文名稱或加上國碼（例如：Taipei,TW）。",
            status_code=404,
        )
    if status_code == 429:
        return WeatherAPIError(
            "你的 API Key 已達 OpenWeatherMap 呼叫上限，請稍後再試。",
            status_code=429,
        )
    return WeatherAPIError("上游天氣服務暫時異常，請稍後再試。", status_code=502)


async def fetch_weather(
    city: str,
    api_key: str,
    lang: str = "zh_tw",
    units: str = "metric",
    timeout_seconds: float = 8.0,
) -> dict[str, Any]:
    """Fetch current weather + 5-day summary from OpenWeatherMap.

    The caller's `api_key` is forwarded solely in the upstream query parameters
    and is never logged, stored, or echoed in error messages.
    """
    clean_city = sanitize_city(city)
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise WeatherAPIError("請先輸入你的 OpenWeatherMap API Key。", status_code=401)
    if len(clean_key) > 128:
        raise WeatherAPIError("API Key 格式不正確。", status_code=400)

    clean_lang = sanitize_lang(lang)
    clean_units = sanitize_units(units)
    params = {
        "q": clean_city,
        "appid": clean_key,
        "units": clean_units,
        "lang": clean_lang,
    }

    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            current_resp, forecast_resp = await asyncio.gather(
                client.get(f"{OPENWEATHER_BASE_URL}/weather", params=params),
                client.get(f"{OPENWEATHER_BASE_URL}/forecast", params=params),
            )
    except httpx.TimeoutException:
        raise WeatherAPIError("天氣服務回應逾時，請稍後再試。", status_code=504) from None
    except httpx.RequestError:
        raise WeatherAPIError("無法連線至天氣服務，請檢查網路狀態後再試。", status_code=502) from None

    if current_resp.status_code != 200:
        raise _map_upstream_error(current_resp.status_code)

    current_data = current_resp.json()
    forecast_data = forecast_resp.json() if forecast_resp.status_code == 200 else {}

    tz_offset = int(current_data.get("timezone", 0) or 0)
    weather_info = (current_data.get("weather") or [{}])[0]
    main = current_data.get("main") or {}
    wind = current_data.get("wind") or {}
    sys_info = current_data.get("sys") or {}
    clouds = current_data.get("clouds") or {}
    icon = weather_info.get("icon", "03d")

    temp_unit = "°C" if clean_units == "metric" else "°F"
    wind_unit = "m/s" if clean_units == "metric" else "mph"
    visibility_m = current_data.get("visibility")

    return {
        "city_name": str(current_data.get("name") or clean_city),
        "country_code": str(sys_info.get("country") or ""),
        "lang": clean_lang,
        "units": clean_units,
        "temp_unit": temp_unit,
        "wind_unit": wind_unit,
        "description": str(weather_info.get("description") or ""),
        "icon": icon,
        "emoji": _emoji_for(icon),
        "temp": round(float(main.get("temp", 0)), 1),
        "feels_like": round(float(main.get("feels_like", 0)), 1),
        "temp_min": round(float(main.get("temp_min", 0)), 1),
        "temp_max": round(float(main.get("temp_max", 0)), 1),
        "humidity": int(main.get("humidity", 0)),
        "pressure": int(main.get("pressure", 0)),
        "wind_speed": round(float(wind.get("speed", 0)), 1),
        "clouds": int(clouds.get("all", 0)),
        "visibility_km": round(visibility_m / 1000, 1) if isinstance(visibility_m, (int, float)) else None,
        "sunrise": _format_local_time(sys_info.get("sunrise"), tz_offset),
        "sunset": _format_local_time(sys_info.get("sunset"), tz_offset),
        "observed_at": _format_updated_at(current_data.get("dt"), tz_offset),
        "forecast": _aggregate_forecast(forecast_data, tz_offset),
    }
