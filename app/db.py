from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.config import get_settings

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS weather_cache (
    cache_key TEXT PRIMARY KEY,
    city_name TEXT NOT NULL,
    country_code TEXT NOT NULL DEFAULT '',
    payload_json JSONB NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_weather_cache_expires_at
    ON weather_cache (expires_at);

CREATE INDEX IF NOT EXISTS idx_weather_cache_updated_at
    ON weather_cache (updated_at DESC);

CREATE TABLE IF NOT EXISTS weather_snapshots (
    id UUID PRIMARY KEY,
    city_name TEXT NOT NULL,
    country_code TEXT NOT NULL DEFAULT '',
    payload_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_weather_snapshots_expires_at
    ON weather_snapshots (expires_at);
"""


def _connect(dsn: str) -> psycopg.Connection[dict[str, Any]]:
    return psycopg.connect(dsn, connect_timeout=5, row_factory=dict_row)


def is_db_configured() -> bool:
    return get_settings().effective_database_url is not None


def check_db_health() -> str:
    dsn = get_settings().effective_database_url
    if not dsn:
        return "not_configured"
    try:
        with _connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        return "connected"
    except Exception as exc:
        logger.warning("Database health check failed: %s", type(exc).__name__)
        return "error"


def init_schema(dsn: str | None = None) -> None:
    target = dsn or get_settings().effective_migration_url
    if not target:
        raise RuntimeError("DATABASE_URL (or DATABASE_URL_UNPOOLED) is not set.")
    with _connect(target) as conn:
        with conn.cursor() as cur:
            cur.execute(SCHEMA_SQL)
        conn.commit()


def get_cached_weather(cache_key: str) -> dict[str, Any] | None:
    dsn = get_settings().effective_database_url
    if not dsn:
        return None
    try:
        with _connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT payload_json, updated_at, expires_at
                    FROM weather_cache
                    WHERE cache_key = %s AND expires_at > NOW()
                    """,
                    (cache_key,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                payload = dict(row["payload_json"])
                payload["_cache_hit"] = True
                payload["_cached_at"] = row["updated_at"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                return payload
    except Exception as exc:
        logger.warning("Failed to read weather_cache: %s", type(exc).__name__)
        return None


def set_cached_weather(cache_key: str, payload: dict[str, Any]) -> bool:
    settings = get_settings()
    dsn = settings.effective_database_url
    if not dsn:
        return False

    clean_payload = {k: v for k, v in payload.items() if not k.startswith("_")}
    if len(json.dumps(clean_payload, ensure_ascii=False).encode("utf-8")) > settings.max_snapshot_bytes:
        return False

    expires_at = datetime.now(timezone.utc) + timedelta(minutes=settings.cache_ttl_minutes)
    try:
        with _connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO weather_cache (cache_key, city_name, country_code, payload_json, expires_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (cache_key) DO UPDATE SET
                        city_name = EXCLUDED.city_name,
                        country_code = EXCLUDED.country_code,
                        payload_json = EXCLUDED.payload_json,
                        expires_at = EXCLUDED.expires_at,
                        updated_at = NOW()
                    """,
                    (
                        cache_key,
                        str(clean_payload.get("city_name", ""))[:80],
                        str(clean_payload.get("country_code", ""))[:10],
                        Jsonb(clean_payload),
                        expires_at,
                    ),
                )
                # Opportunistically prune expired rows to keep Neon storage tidy
                cur.execute("DELETE FROM weather_cache WHERE expires_at <= NOW()")
            conn.commit()
        return True
    except Exception as exc:
        logger.warning("Failed to write weather_cache: %s", type(exc).__name__)
        return False


def list_recent_cached_cities(limit: int = 8) -> list[dict[str, Any]]:
    dsn = get_settings().effective_database_url
    if not dsn:
        return []
    try:
        with _connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT DISTINCT ON (city_name, country_code)
                        city_name,
                        country_code,
                        payload_json->>'temp' AS temp,
                        payload_json->>'temp_unit' AS temp_unit,
                        payload_json->>'emoji' AS emoji,
                        payload_json->>'description' AS description,
                        updated_at
                    FROM weather_cache
                    WHERE expires_at > NOW()
                    ORDER BY city_name, country_code, updated_at DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                return list(cur.fetchall())
    except Exception as exc:
        logger.warning("Failed to list recent cities: %s", type(exc).__name__)
        return []


def create_snapshot(payload: dict[str, Any]) -> tuple[str, datetime] | None:
    settings = get_settings()
    dsn = settings.effective_database_url
    if not dsn:
        return None

    clean_payload = {k: v for k, v in payload.items() if not k.startswith("_")}
    encoded_size = len(json.dumps(clean_payload, ensure_ascii=False).encode("utf-8"))
    if encoded_size > settings.max_snapshot_bytes:
        raise ValueError("快照資料超過大小上限。")

    snapshot_id = uuid4()
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.snapshot_ttl_days)
    try:
        with _connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO weather_snapshots (id, city_name, country_code, payload_json, created_at, expires_at)
                    VALUES (%s, %s, %s, %s, NOW(), %s)
                    """,
                    (
                        snapshot_id,
                        str(clean_payload.get("city_name", ""))[:80],
                        str(clean_payload.get("country_code", ""))[:10],
                        Jsonb(clean_payload),
                        expires_at,
                    ),
                )
                cur.execute("DELETE FROM weather_snapshots WHERE expires_at <= NOW()")
            conn.commit()
        return str(snapshot_id), expires_at
    except Exception as exc:
        logger.warning("Failed to create weather_snapshot: %s", type(exc).__name__)
        return None


def get_snapshot(snapshot_id: str) -> dict[str, Any] | None:
    dsn = get_settings().effective_database_url
    if not dsn:
        return None
    try:
        parsed_id = UUID(snapshot_id)
    except ValueError:
        return None

    try:
        with _connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, city_name, country_code, payload_json, created_at, expires_at
                    FROM weather_snapshots
                    WHERE id = %s AND expires_at > NOW()
                    """,
                    (parsed_id,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                return {
                    "id": str(row["id"]),
                    "city_name": row["city_name"],
                    "country_code": row["country_code"],
                    "payload": dict(row["payload_json"]),
                    "created_at": row["created_at"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                    "expires_at": row["expires_at"].astimezone(timezone.utc).strftime("%Y-%m-%d"),
                }
    except Exception as exc:
        logger.warning("Failed to read weather_snapshot: %s", type(exc).__name__)
        return None
