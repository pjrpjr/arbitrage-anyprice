"""Shared async HTTP client helper with polite headers, retries, and clean timeouts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.models import FeedGuardStatus, LiveFeedReceipt, utc_now_iso

SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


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


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_valid_sha256_hex(value: str | None) -> bool:
    return isinstance(value, str) and bool(SHA256_HEX_RE.match(value))


def parse_iso_utc(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime (or None if invalid)."""
    if not value or not isinstance(value, str):
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_http_date_utc(header_value: str | None) -> datetime | None:
    """Parse an RFC 9110 / IMF-fixdate HTTP Date header into a UTC-aware datetime."""
    if not header_value or not isinstance(header_value, str):
        return None
    try:
        dt = parsedate_to_datetime(header_value.strip())
    except (TypeError, ValueError, IndexError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def verify_feed_receipt_bytes(receipt: LiveFeedReceipt, raw_bytes: bytes) -> bool:
    """Verify that raw HTTP response bytes match the recorded SHA-256 digest and byte length."""
    if not is_valid_sha256_hex(receipt.raw_body_sha256):
        return False
    return len(raw_bytes) == receipt.raw_bytes_len and sha256_bytes(raw_bytes) == receipt.raw_body_sha256


def verify_feed_receipt_full(receipt: LiveFeedReceipt, raw_bytes: bytes) -> bool:
    """Verify both raw-body SHA-256/length AND strict RFC-8259 canonical-JSON SHA-256 integrity."""
    if not verify_feed_receipt_bytes(receipt, raw_bytes):
        return False
    if not receipt.canonical_json_sha256:
        return receipt.guard_status != FeedGuardStatus.VERIFIED
    if not is_valid_sha256_hex(receipt.canonical_json_sha256):
        return False
    try:
        parsed = decode_strict_json_bytes(raw_bytes)
    except Exception:  # noqa: BLE001
        return False
    return raw_json_sha256(parsed) == receipt.canonical_json_sha256


def _reject_json_non_finite(token: str) -> Any:
    raise ValueError(f"Non-RFC8259 non-finite JSON token rejected: {token}")


def decode_strict_json_bytes(raw_bytes: bytes) -> Any:
    """Decode UTF-8 RFC 8259 JSON strictly rejecting NaN/Infinity constants."""
    text = raw_bytes.decode("utf-8")
    return json.loads(text, parse_constant=_reject_json_non_finite)


async def fetch_json_with_receipt(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    feed_name: str,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    retries: int = 2,
    backoff_seconds: float = 1.0,
) -> tuple[Any | None, bytes, LiveFeedReceipt]:
    """Fetch a read-only public JSON feed and return (parsed_json_or_None, raw_bytes, LiveFeedReceipt).

    Fail-closed on non-2xx HTTP status, empty body, invalid UTF-8, or malformed/non-finite JSON:
    always preserves the exact raw-body SHA-256 receipt for auditability.
    """
    resp: httpx.Response | None = None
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
                retry_after = resp.headers.get("retry-after")
                delay = backoff_seconds * (attempt + 1)
                if retry_after:
                    try:
                        parsed_ra = float(retry_after)
                        if math.isfinite(parsed_ra) and parsed_ra > 0.0:
                            delay = min(10.0, max(delay, parsed_ra))
                    except ValueError:
                        pass
                await asyncio.sleep(delay)
                continue
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < retries:
                await asyncio.sleep(backoff_seconds * (attempt + 1))
                continue
            fetched_at = utc_now_iso()
            err_bytes = f"{type(exc).__name__}: {exc}".encode("utf-8", errors="replace")
            try:
                resolved_err_url = str(httpx.URL(url, params=params))
            except Exception:  # noqa: BLE001
                resolved_err_url = url
            receipt = LiveFeedReceipt(
                feed_name=feed_name,
                source_url=resolved_err_url,
                http_status=0,
                raw_bytes_len=0,
                raw_body_sha256=sha256_bytes(b""),
                canonical_json_sha256="",
                fetched_at_utc=fetched_at,
                malformed=True,
                guard_status=FeedGuardStatus.HTTP_ERROR,
                guard_reasons=[f"Transport failure fetching {feed_name}: {err_bytes.decode('utf-8')}"],
            )
            return None, b"", receipt

    assert resp is not None or last_exc is not None
    assert resp is not None
    fetched_at = utc_now_iso()
    raw_bytes = resp.content
    raw_sha = sha256_bytes(raw_bytes)
    resolved_url = str(resp.url)
    content_type = str(resp.headers.get("content-type") or "")
    http_date = resp.headers.get("date")

    if resp.status_code < 200 or resp.status_code >= 300:
        receipt = LiveFeedReceipt(
            feed_name=feed_name,
            source_url=resolved_url,
            http_status=resp.status_code,
            content_type=content_type,
            raw_bytes_len=len(raw_bytes),
            raw_body_sha256=raw_sha,
            canonical_json_sha256="",
            fetched_at_utc=fetched_at,
            http_date_header=http_date,
            malformed=True,
            guard_status=FeedGuardStatus.HTTP_ERROR,
            guard_reasons=[f"Non-2xx HTTP status {resp.status_code} from {feed_name}."],
        )
        return None, raw_bytes, receipt

    if not raw_bytes or not raw_bytes.strip():
        receipt = LiveFeedReceipt(
            feed_name=feed_name,
            source_url=resolved_url,
            http_status=resp.status_code,
            content_type=content_type,
            raw_bytes_len=len(raw_bytes),
            raw_body_sha256=raw_sha,
            canonical_json_sha256="",
            fetched_at_utc=fetched_at,
            http_date_header=http_date,
            malformed=True,
            guard_status=FeedGuardStatus.MALFORMED_FEED,
            guard_reasons=[f"Empty response body from {feed_name}."],
        )
        return None, raw_bytes, receipt

    try:
        parsed = decode_strict_json_bytes(raw_bytes)
    except Exception as exc:  # noqa: BLE001
        receipt = LiveFeedReceipt(
            feed_name=feed_name,
            source_url=resolved_url,
            http_status=resp.status_code,
            content_type=content_type,
            raw_bytes_len=len(raw_bytes),
            raw_body_sha256=raw_sha,
            canonical_json_sha256="",
            fetched_at_utc=fetched_at,
            http_date_header=http_date,
            malformed=True,
            guard_status=FeedGuardStatus.MALFORMED_FEED,
            guard_reasons=[f"Malformed JSON in {feed_name}: {type(exc).__name__}: {exc}"],
        )
        return None, raw_bytes, receipt

    receipt = LiveFeedReceipt(
        feed_name=feed_name,
        source_url=resolved_url,
        http_status=resp.status_code,
        content_type=content_type,
        raw_bytes_len=len(raw_bytes),
        raw_body_sha256=raw_sha,
        canonical_json_sha256=raw_json_sha256(parsed),
        fetched_at_utc=fetched_at,
        http_date_header=http_date,
        malformed=False,
        guard_status=FeedGuardStatus.VERIFIED,
    )
    return parsed, raw_bytes, receipt
