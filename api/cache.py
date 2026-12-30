"""Upstash Redis REST cache helper for fast serverless dividend snapshot reads."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import aiohttp

logger = logging.getLogger("nepse.cache")

REDIS_SNAPSHOT_KEY = "nepse:dividends:snapshot:v1"
REDIS_COOLDOWN_KEY = "nepse:dividends:cooldown_until:v1"
REDIS_SNAPSHOT_TTL_SECONDS = 7 * 24 * 60 * 60


def _clean_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    return value


def get_redis_credentials() -> tuple[str, str] | None:
    """Return (rest_url, rest_token) for Upstash Redis or Vercel Marketplace KV env vars."""
    for url_var, token_var in (
        ("UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN"),
        ("KV_REST_API_URL", "KV_REST_API_TOKEN"),
    ):
        url = _clean_env(url_var).rstrip("/")
        token = _clean_env(token_var)
        if url and token:
            return url, token
    return None


def redis_configured() -> bool:
    """Whether Upstash Redis REST caching is configured."""
    return get_redis_credentials() is not None


class UpstashSnapshotCache:
    """Best-effort async Upstash REST client for dividend snapshots and reload cooldown."""

    def __init__(
        self,
        *,
        snapshot_key: str = REDIS_SNAPSHOT_KEY,
        cooldown_key: str = REDIS_COOLDOWN_KEY,
        snapshot_ttl_seconds: int = REDIS_SNAPSHOT_TTL_SECONDS,
        timeout_seconds: float = 2.5,
    ) -> None:
        self.snapshot_key = snapshot_key
        self.cooldown_key = cooldown_key
        self.snapshot_ttl_seconds = snapshot_ttl_seconds
        self.timeout_seconds = timeout_seconds

    def is_configured(self) -> bool:
        return redis_configured()

    async def _pipeline(self, commands: list[list[Any]]) -> list[Any] | None:
        creds = get_redis_credentials()
        if creds is None or not commands:
            return None
        url, token = creds
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    f"{url}/pipeline",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    json=commands,
                ) as resp:
                    if resp.status != 200:
                        text = await resp.text()
                        logger.warning(
                            "Upstash Redis pipeline returned %s: %s",
                            resp.status,
                            text[:200],
                        )
                        return None
                    payload = await resp.json()
        except Exception:
            logger.warning("Upstash Redis pipeline request failed", exc_info=True)
            return None

        if not isinstance(payload, list) or len(payload) != len(commands):
            logger.warning("Unexpected Upstash Redis pipeline response shape")
            return None

        results: list[Any] = []
        for entry in payload:
            if not isinstance(entry, dict) or entry.get("error"):
                logger.warning(
                    "Upstash Redis command error: %s",
                    entry.get("error") if isinstance(entry, dict) else entry,
                )
                return None
            results.append(entry.get("result"))
        return results

    @staticmethod
    def _parse_snapshot(raw: Any) -> dict[str, Any] | None:
        if raw is None:
            return None
        data: Any = raw
        if isinstance(raw, str):
            try:
                data = json.loads(raw)
            except ValueError:
                logger.warning("Ignoring malformed JSON snapshot in Upstash Redis")
                return None
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return None
        return data

    async def get_snapshot(self) -> dict[str, Any] | None:
        """Read cached dividend snapshot from Upstash Redis."""
        results = await self._pipeline([["GET", self.snapshot_key]])
        if not results:
            return None
        return self._parse_snapshot(results[0])

    async def get_snapshot_and_cooldown(self) -> tuple[dict[str, Any] | None, str | None]:
        """Fetch snapshot JSON and cooldown timestamp in one Redis pipeline round-trip."""
        results = await self._pipeline(
            [["GET", self.snapshot_key], ["GET", self.cooldown_key]]
        )
        if not results:
            return None, None
        snapshot = self._parse_snapshot(results[0])
        cooldown_raw = str(results[1]).strip() if results[1] else None
        return snapshot, cooldown_raw or None

    async def set_snapshot(
        self,
        snapshot: dict[str, Any],
        *,
        cooldown_until: str | None = None,
        cooldown_ttl_seconds: int = 0,
    ) -> bool:
        """Store canonical snapshot JSON (and optional cooldown timestamp) in Upstash Redis."""
        serialized = json.dumps(snapshot, separators=(",", ":"))
        commands: list[list[Any]] = [
            ["SET", self.snapshot_key, serialized, "EX", self.snapshot_ttl_seconds]
        ]
        if cooldown_until and cooldown_ttl_seconds > 0:
            commands.append(
                ["SET", self.cooldown_key, cooldown_until, "EX", int(cooldown_ttl_seconds)]
            )
        results = await self._pipeline(commands)
        return results is not None

    async def set_cooldown(self, cooldown_until: str, ttl_seconds: int) -> bool:
        """Store the active reload cooldown expiration timestamp in Upstash Redis."""
        if not cooldown_until or ttl_seconds <= 0:
            return False
        results = await self._pipeline(
            [["SET", self.cooldown_key, cooldown_until, "EX", int(ttl_seconds)]]
        )
        return results is not None

    async def get_json(self, key: str) -> dict[str, Any] | list[Any] | None:
        """Read any cached JSON object/list from Upstash Redis."""
        if not key or not self.is_configured():
            return None
        results = await self._pipeline([["GET", key]])
        if not results or results[0] is None:
            return None
        raw = results[0]
        if isinstance(raw, (dict, list)):
            return raw
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, (dict, list)) else None
            except ValueError:
                logger.warning("Ignoring malformed JSON in Upstash Redis key %s", key)
                return None
        return None

    async def set_json(
        self,
        key: str,
        payload: dict[str, Any] | list[Any],
        *,
        ttl_seconds: int = 3600,
    ) -> bool:
        """Store any JSON object/list in Upstash Redis with a TTL."""
        if not key or not self.is_configured():
            return False
        serialized = json.dumps(payload, separators=(",", ":"))
        results = await self._pipeline(
            [["SET", key, serialized, "EX", max(60, int(ttl_seconds))]]
        )
        return results is not None

    async def delete_keys(self, *keys: str) -> bool:
        """Delete one or more keys from Upstash Redis."""
        clean = [k for k in keys if k]
        if not clean or not self.is_configured():
            return False
        results = await self._pipeline([["DEL", *clean]])
        return results is not None

    async def delete_by_prefix(self, prefix: str) -> int:
        """Best-effort delete all keys matching `prefix*` using SCAN."""
        if not prefix or not self.is_configured():
            return 0
        cursor = "0"
        deleted = 0
        for _ in range(10):
            results = await self._pipeline(
                [["SCAN", cursor, "MATCH", f"{prefix}*", "COUNT", "200"]]
            )
            if not results or not isinstance(results[0], list) or len(results[0]) != 2:
                break
            cursor = str(results[0][0])
            keys = results[0][1]
            if isinstance(keys, list) and keys:
                await self._pipeline([["DEL", *keys]])
                deleted += len(keys)
            if cursor == "0":
                break
        return deleted
