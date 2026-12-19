from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app import db
from app.config import get_settings
from app.services.weather_client import (
    WeatherAPIError,
    build_cache_key,
    fetch_weather,
    sanitize_city,
    sanitize_lang,
    sanitize_units,
)

BASE_DIR = Path(__file__).resolve().parent
settings = get_settings()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title=settings.app_name)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


class SnapshotRequest(BaseModel):
    city_name: str = Field(..., min_length=1, max_length=80)
    country_code: str = Field(default="", max_length=10)
    payload: dict[str, Any]


@app.get("/api/health")
async def health_check() -> dict[str, str]:
    db_status = await run_in_threadpool(db.check_db_health)
    return {
        "status": "ok",
        "app": settings.app_name,
        "database": db_status,
    }


@app.get("/", response_class=HTMLResponse)
async def home(request: Request) -> HTMLResponse:
    db_enabled = db.is_db_configured()
    recent_cities = (
        await run_in_threadpool(db.list_recent_cached_cities, settings.recent_cities_limit)
        if db_enabled
        else []
    )
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "app_name": settings.app_name,
            "db_enabled": db_enabled,
            "recent_cities": recent_cities,
            "cache_ttl_minutes": settings.cache_ttl_minutes,
            "snapshot_ttl_days": settings.snapshot_ttl_days,
        },
    )


@app.post("/partials/weather", response_class=HTMLResponse)
async def weather_partial(
    request: Request,
    city: str = Form(...),
    units: str = Form(default="metric"),
    lang: str = Form(default="zh_tw"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> HTMLResponse:
    db_enabled = db.is_db_configured()
    try:
        clean_city = sanitize_city(city, max_length=settings.max_city_length)
        clean_units = sanitize_units(units)
        clean_lang = sanitize_lang(lang)
    except WeatherAPIError as exc:
        return templates.TemplateResponse(
            request=request,
            name="partials/weather_card.html",
            context={"error": exc.message, "weather": None, "db_enabled": db_enabled},
            status_code=200,
        )

    cache_key = build_cache_key(clean_city, clean_lang, clean_units)
    cached = await run_in_threadpool(db.get_cached_weather, cache_key) if db_enabled else None
    if cached:
        snapshot_json = json.dumps(
            {
                "city_name": cached["city_name"],
                "country_code": cached.get("country_code", ""),
                "payload": {k: v for k, v in cached.items() if not k.startswith("_")},
            },
            ensure_ascii=False,
        )
        return templates.TemplateResponse(
            request=request,
            name="partials/weather_card.html",
            context={
                "error": None,
                "weather": cached,
                "snapshot_json": snapshot_json,
                "db_enabled": db_enabled,
                "cache_ttl_minutes": settings.cache_ttl_minutes,
            },
        )

    try:
        weather = await fetch_weather(
            city=clean_city,
            api_key=x_api_key or "",
            lang=clean_lang,
            units=clean_units,
            timeout_seconds=settings.weather_api_timeout_seconds,
        )
    except WeatherAPIError as exc:
        return templates.TemplateResponse(
            request=request,
            name="partials/weather_card.html",
            context={"error": exc.message, "weather": None, "db_enabled": db_enabled},
            status_code=200,
        )

    if db_enabled:
        await run_in_threadpool(db.set_cached_weather, cache_key, weather)
        # Also store canonical city-name cache key so lookups by official name hit cache
        canonical_key = build_cache_key(weather["city_name"], clean_lang, clean_units)
        if canonical_key != cache_key:
            await run_in_threadpool(db.set_cached_weather, canonical_key, weather)

    weather["_cache_hit"] = False
    snapshot_json = json.dumps(
        {
            "city_name": weather["city_name"],
            "country_code": weather.get("country_code", ""),
            "payload": {k: v for k, v in weather.items() if not k.startswith("_")},
        },
        ensure_ascii=False,
    )
    return templates.TemplateResponse(
        request=request,
        name="partials/weather_card.html",
        context={
            "error": None,
            "weather": weather,
            "snapshot_json": snapshot_json,
            "db_enabled": db_enabled,
            "cache_ttl_minutes": settings.cache_ttl_minutes,
        },
    )


@app.post("/api/snapshots")
async def create_weather_snapshot(request: Request, body: SnapshotRequest) -> JSONResponse:
    if not db.is_db_configured():
        return JSONResponse(
            {"error": "尚未設定 Neon Postgres（DATABASE_URL），暫時無法建立分享快照。"},
            status_code=503,
        )

    allowed_keys = {
        "city_name",
        "country_code",
        "lang",
        "units",
        "temp_unit",
        "wind_unit",
        "description",
        "icon",
        "emoji",
        "temp",
        "feels_like",
        "temp_min",
        "temp_max",
        "humidity",
        "pressure",
        "wind_speed",
        "clouds",
        "visibility_km",
        "sunrise",
        "sunset",
        "observed_at",
        "forecast",
    }
    filtered_payload = {k: v for k, v in body.payload.items() if k in allowed_keys}
    filtered_payload["city_name"] = body.city_name.strip()[:80]
    filtered_payload["country_code"] = body.country_code.strip()[:10]

    try:
        result = await run_in_threadpool(db.create_snapshot, filtered_payload)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=413)

    if not result:
        return JSONResponse({"error": "建立快照失敗，請稍後再試。"}, status_code=500)

    snapshot_id, expires_at = result
    share_url = str(request.base_url).rstrip("/") + f"/s/{snapshot_id}"
    return JSONResponse(
        {
            "id": snapshot_id,
            "path": f"/s/{snapshot_id}",
            "url": share_url,
            "expires_at": expires_at.strftime("%Y-%m-%d"),
        },
        status_code=201,
    )


@app.get("/s/{snapshot_id}", response_class=HTMLResponse)
async def view_snapshot(request: Request, snapshot_id: str) -> HTMLResponse:
    snapshot = await run_in_threadpool(db.get_snapshot, snapshot_id)
    if not snapshot:
        return templates.TemplateResponse(
            request=request,
            name="404.html",
            context={"app_name": settings.app_name, "message": "找不到這份天氣快照，或連結已超過保存期限。"},
            status_code=404,
        )
    return templates.TemplateResponse(
        request=request,
        name="snapshot.html",
        context={
            "app_name": settings.app_name,
            "snapshot": snapshot,
            "weather": snapshot["payload"],
        },
    )


@app.exception_handler(404)
async def not_found_handler(request: Request, _exc: Any) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="404.html",
        context={"app_name": settings.app_name, "message": "你要找的頁面不存在。"},
        status_code=404,
    )
