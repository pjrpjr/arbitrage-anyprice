"""Manifold Markets v0 live connector (explicitly tags play-money Mana vs real cash)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.connectors.http_client import fetch_json_with_retry, raw_json_sha256
from arbitrage_anyprice.models import CurrencyType, PredictionMarket, utc_now_iso

MANIFOLD_MARKETS_URL = "https://api.manifold.markets/v0/markets"


def _ms_to_iso(ms: Any) -> str | None:
    if ms is None:
        return None
    try:
        dt = datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone.utc)
        return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OSError):
        return None


def parse_manifold_market(raw: dict[str, Any], captured_at: str) -> PredictionMarket | None:
    market_id = str(raw.get("id") or "").strip()
    question = str(raw.get("question") or "").strip()
    if not market_id or not question:
        return None

    prob = raw.get("probability")
    mid: float | None = None
    if prob is not None:
        try:
            mid = round(min(1.0, max(0.0, float(prob))), 6)
        except (TypeError, ValueError):
            mid = None

    token_type = str(raw.get("token") or "MANA").upper()
    currency = CurrencyType.USD if token_type == "CASH" else CurrencyType.MANA_PLAY

    is_resolved = bool(raw.get("isResolved", False))
    close_iso = _ms_to_iso(raw.get("closeTime"))
    status = "resolved" if is_resolved else "open"

    # Manifold /v0/markets summary omits full description unless fetched per-market; record textDescription if present
    rules_text = str(raw.get("textDescription") or "").strip()
    if not rules_text:
        rules_text = f"Manifold ({token_type}) market creator-resolved contract; full description requires per-market fetch."

    vol = float(raw.get("volume") or 0.0)
    liq = float(raw.get("totalLiquidity") or 0.0)
    url = str(raw.get("url") or f"https://manifold.markets/{raw.get('slug', '')}")

    return PredictionMarket(
        venue="manifold",
        market_id=market_id,
        event_id=str(raw.get("slug") or ""),
        question=question,
        rules_text=rules_text,
        resolution_source=f"Manifold creator ({raw.get('creatorUsername', 'unknown')})",
        close_time_utc=close_iso,
        currency_type=currency,
        yes_bid=mid,
        yes_ask=mid,
        no_bid=round(1.0 - mid, 6) if mid is not None else None,
        no_ask=round(1.0 - mid, 6) if mid is not None else None,
        mid_price=mid,
        volume_usd=round(vol, 2) if currency == CurrencyType.USD else 0.0,
        liquidity_usd=round(liq, 2) if currency == CurrencyType.USD else 0.0,
        status=status,
        url=url,
        raw_json_sha256=raw_json_sha256(raw),
        captured_at_utc=captured_at,
    )


async def fetch_manifold_markets(
    client: httpx.AsyncClient,
    config: AppConfig,
) -> list[PredictionMarket]:
    captured_at = utc_now_iso()
    data = await fetch_json_with_retry(
        client,
        "GET",
        MANIFOLD_MARKETS_URL,
        params={"limit": config.manifold_limit, "sort": "last-bet-time"},
    )
    if not isinstance(data, list):
        return []
    markets: list[PredictionMarket] = []
    for raw in data:
        if isinstance(raw, dict):
            pm = parse_manifold_market(raw, captured_at)
            if pm:
                markets.append(pm)
    return markets
