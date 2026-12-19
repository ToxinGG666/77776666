from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.services.weather_client import WeatherAPIError, build_cache_key, sanitize_city

client = TestClient(app)

SAMPLE_WEATHER = {
    "city_name": "Taipei",
    "country_code": "TW",
    "lang": "zh_tw",
    "units": "metric",
    "temp_unit": "°C",
    "wind_unit": "m/s",
    "description": "多雲",
    "icon": "03d",
    "emoji": "☁️",
    "temp": 24.5,
    "feels_like": 25.0,
    "temp_min": 23.0,
    "temp_max": 26.0,
    "humidity": 68,
    "pressure": 1013,
    "wind_speed": 3.4,
    "clouds": 75,
    "visibility_km": 10.0,
    "sunrise": "05:30",
    "sunset": "18:10",
    "observed_at": "2026-12-19 16:00 (UTC+8)",
    "forecast": [
        {
            "date": "12/20",
            "description": "晴朗",
            "icon": "01d",
            "emoji": "☀️",
            "temp_min": 18.0,
            "temp_max": 25.0,
            "pop": 10,
        }
    ],
}


def test_build_cache_key_normalizes_whitespace_and_case() -> None:
    assert build_cache_key("  TaiPei   City ", "ZH_TW", "METRIC") == "taipei city:zh_tw:metric"


def test_sanitize_city_rejects_empty_and_too_long() -> None:
    try:
        sanitize_city("   ")
        raise AssertionError("Expected WeatherAPIError for blank city")
    except WeatherAPIError as exc:
        assert exc.status_code == 400

    try:
        sanitize_city("A" * 81)
        raise AssertionError("Expected WeatherAPIError for long city")
    except WeatherAPIError as exc:
        assert exc.status_code == 400


def test_health_endpoint_without_db() -> None:
    with patch("app.main.db.check_db_health", return_value="not_configured"):
        resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["database"] == "not_configured"


def test_home_page_renders() -> None:
    with patch("app.main.db.is_db_configured", return_value=False):
        resp = client.get("/")
    assert resp.status_code == 200
    assert "WeatherPulse" in resp.text
    assert "OpenWeatherMap API Key" in resp.text


def test_weather_partial_missing_api_key_never_leaks_secret() -> None:
    with patch("app.main.db.is_db_configured", return_value=False):
        resp = client.post(
            "/partials/weather",
            data={"city": "Taipei", "units": "metric", "lang": "zh_tw"},
        )
    assert resp.status_code == 200
    assert "請先輸入你的 OpenWeatherMap API Key" in resp.text


def test_weather_partial_live_fetch_and_renders_card() -> None:
    mock_fetch = AsyncMock(return_value=dict(SAMPLE_WEATHER))
    with (
        patch("app.main.db.is_db_configured", return_value=False),
        patch("app.main.fetch_weather", mock_fetch),
    ):
        resp = client.post(
            "/partials/weather",
            data={"city": "Taipei", "units": "metric", "lang": "zh_tw"},
            headers={"X-API-Key": "super-secret-user-key"},
        )
    assert resp.status_code == 200
    assert "Taipei" in resp.text
    assert "24.5°C" in resp.text
    assert "即時查詢" in resp.text
    assert "super-secret-user-key" not in resp.text
    mock_fetch.assert_awaited_once()


def test_weather_partial_uses_cache_without_calling_upstream() -> None:
    cached = dict(SAMPLE_WEATHER, _cache_hit=True, _cached_at="2026-12-19 08:00 UTC")
    mock_fetch = AsyncMock()
    with (
        patch("app.main.db.is_db_configured", return_value=True),
        patch("app.main.db.get_cached_weather", return_value=cached),
        patch("app.main.fetch_weather", mock_fetch),
    ):
        resp = client.post(
            "/partials/weather",
            data={"city": "Taipei", "units": "metric", "lang": "zh_tw"},
        )
    assert resp.status_code == 200
    assert "來自快取" in resp.text
    assert "Taipei" in resp.text
    mock_fetch.assert_not_awaited()


def test_snapshot_lifecycle_create_and_view() -> None:
    snap_id = "11111111-1111-4111-8111-111111111111"
    expires_at = datetime(2027, 1, 18, tzinfo=timezone.utc)
    stored = {
        "id": snap_id,
        "city_name": "Taipei",
        "country_code": "TW",
        "payload": dict(SAMPLE_WEATHER),
        "created_at": "2026-12-19 09:00 UTC",
        "expires_at": "2027-01-18",
    }

    with (
        patch("app.main.db.is_db_configured", return_value=True),
        patch("app.main.db.create_snapshot", return_value=(snap_id, expires_at)) as mock_create,
    ):
        resp = client.post(
            "/api/snapshots",
            json={
                "city_name": "Taipei",
                "country_code": "TW",
                "payload": {**SAMPLE_WEATHER, "evil_key": "should_be_stripped"},
            },
        )
    assert resp.status_code == 201
    assert resp.json()["path"] == f"/s/{snap_id}"
    passed_payload = mock_create.call_args[0][0]
    assert "evil_key" not in passed_payload

    with patch("app.main.db.get_snapshot", return_value=stored):
        page_resp = client.get(f"/s/{snap_id}")
    assert page_resp.status_code == 200
    assert "公開唯讀天氣快照" in page_resp.text
    assert "Taipei" in page_resp.text


def test_snapshot_not_found_returns_404() -> None:
    with patch("app.main.db.get_snapshot", return_value=None):
        resp = client.get("/s/not-a-valid-uuid")
    assert resp.status_code == 404
    assert "找不到這份天氣快照" in resp.text
