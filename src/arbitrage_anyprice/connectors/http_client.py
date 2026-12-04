"""Shared async HTTP client helper with polite headers, retries, and clean timeouts."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

import httpx

from arbitrage_anyprice.config import AppConfig


def make_async_client(config: AppConfig | None = None) -> httpx.AsyncClient:
    cfg = config or AppConfig()
    return httpx.AsyncClient(
        timeout=httpx.Timeout(40.0, connect=20.0),
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
        headers={
            "User-Agent": cfg.http_user_agent,
            "Accept": "application/json",
        },
        follow_redirects=True,
        http2=False,
    )


async def fetch_json_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    retries: int = 2,
    backoff_seconds: float = 0.8,
) -> Any:
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = await client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
            )
            if resp.status_code in (429, 502, 503, 504) and attempt < retries:
                await asyncio.sleep(backoff_seconds * (attempt + 1))
                continue
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < retries:
                await asyncio.sleep(backoff_seconds * (attempt + 1))
                continue
            raise
    assert last_exc is not None
    raise last_exc


def raw_json_sha256(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
