"""Polymarket Gamma Markets + CLOB Orderbook live public connector."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.connectors.http_client import fetch_json_with_retry, raw_json_sha256
from arbitrage_anyprice.models import (
    CurrencyType,
    OrderBookLevel,
    OrderBookSnapshot,
    PredictionMarket,
    utc_now_iso,
)

GAMMA_MARKETS_URL = "https://gamma-api.polymarket.com/markets"
CLOB_BASE_URL = "https://clob.polymarket.com"


def _parse_json_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                return parsed if isinstance(parsed, list) else []
            except json.JSONDecodeError:
                return []
    return []


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _clamp_prob(val: float | None) -> float | None:
    if val is None:
        return None
    if val < 0.0:
        return 0.0
    if val > 1.0:
        return 1.0
    return round(val, 6)


def parse_polymarket_market(raw: dict[str, Any], captured_at: str) -> PredictionMarket | None:
    market_id = str(raw.get("id") or raw.get("conditionId") or "").strip()
    question = str(raw.get("question") or raw.get("title") or "").strip()
    if not market_id or not question:
        return None

    outcomes = _parse_json_list(raw.get("outcomes"))
    outcome_prices = _parse_json_list(raw.get("outcomePrices"))
    clob_tokens = [str(t) for t in _parse_json_list(raw.get("clobTokenIds")) if t]

    yes_mid: float | None = None
    no_mid: float | None = None
    if outcome_prices:
        if len(outcome_prices) >= 1:
            yes_mid = _clamp_prob(_to_float(outcome_prices[0]))
        if len(outcome_prices) >= 2:
            no_mid = _clamp_prob(_to_float(outcome_prices[1]))

    best_bid = _clamp_prob(_to_float(raw.get("bestBid")))
    best_ask = _clamp_prob(_to_float(raw.get("bestAsk")))
    yes_bid = best_bid
    yes_ask = best_ask
    no_bid = _clamp_prob(1.0 - yes_ask) if yes_ask is not None else None
    no_ask = _clamp_prob(1.0 - yes_bid) if yes_bid is not None else None

    mid = yes_mid
    if mid is None and yes_bid is not None and yes_ask is not None:
        mid = round((yes_bid + yes_ask) / 2.0, 6)
    elif mid is None and no_mid is not None:
        mid = round(1.0 - no_mid, 6)

    active = bool(raw.get("active", True))
    closed = bool(raw.get("closed", False))
    archived = bool(raw.get("archived", False))
    accepting = raw.get("acceptingOrders")
    if closed or archived or not active or accepting is False:
        status = "closed"
    else:
        status = "open"

    events = raw.get("events") or []
    event_id = ""
    if isinstance(events, list) and events and isinstance(events[0], dict):
        event_id = str(events[0].get("id") or events[0].get("slug") or "")

    slug = str(raw.get("slug") or "")
    url = f"https://polymarket.com/event/{slug}" if slug else "https://polymarket.com"
    rules_text = str(raw.get("description") or "").strip()
    resolution_source = str(raw.get("resolutionSource") or "").strip()
    close_time = raw.get("endDate") or raw.get("endDateIso")
    close_time_str = str(close_time) if close_time else None

    vol = _to_float(raw.get("volumeNum") if raw.get("volumeNum") is not None else raw.get("volume")) or 0.0
    liq = _to_float(raw.get("liquidityNum") if raw.get("liquidityNum") is not None else raw.get("liquidity")) or 0.0

    # Non-binary multi-outcome check if outcomes list has > 2 entries
    is_non_exclusive = bool(len(outcomes) > 2 and raw.get("negRisk") is False)

    fees_enabled = bool(raw.get("feesEnabled", False))
    raw_taker_bps = _to_float(
        raw.get("takerBaseFee")
        if raw.get("takerBaseFee") is not None
        else (raw.get("base_fee") if raw.get("base_fee") is not None else raw.get("taker_base_fee"))
    )
    if raw_taker_bps is not None:
        taker_fee_bps = max(0.0, raw_taker_bps)
    elif fees_enabled:
        taker_fee_bps = 1000.0
    else:
        taker_fee_bps = 0.0

    return PredictionMarket(
        venue="polymarket",
        market_id=market_id,
        event_id=event_id,
        question=question,
        rules_text=rules_text,
        resolution_source=resolution_source,
        close_time_utc=close_time_str,
        currency_type=CurrencyType.USDC,
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        no_bid=no_bid,
        no_ask=no_ask,
        mid_price=mid,
        volume_usd=round(vol, 2),
        liquidity_usd=round(liq, 2),
        status=status,
        url=url,
        clob_token_ids=clob_tokens,
        fees_enabled=fees_enabled,
        taker_fee_bps=taker_fee_bps,
        is_multi_outcome_non_exclusive=is_non_exclusive,
        raw_json_sha256=raw_json_sha256(raw),
        captured_at_utc=captured_at,
    )


async def fetch_polymarket_markets(
    client: httpx.AsyncClient,
    config: AppConfig,
) -> list[PredictionMarket]:
    """Fetch active Polymarket contracts via paginated Gamma API ordered by 24h/total volume."""
    captured_at = utc_now_iso()
    markets: list[PredictionMarket] = []
    seen_ids: set[str] = set()

    for page in range(config.polymarket_max_pages):
        offset = page * config.polymarket_page_size
        params = {
            "active": "true",
            "closed": "false",
            "limit": config.polymarket_page_size,
            "offset": offset,
            "order": "volumeNum",
            "ascending": "false",
        }
        data = await fetch_json_with_retry(client, "GET", GAMMA_MARKETS_URL, params=params)
        if not isinstance(data, list) or not data:
            break
        for raw in data:
            if not isinstance(raw, dict):
                continue
            pm = parse_polymarket_market(raw, captured_at)
            if pm and pm.market_id not in seen_ids:
                seen_ids.add(pm.market_id)
                markets.append(pm)
        if len(data) < config.polymarket_page_size:
            break
        await asyncio.sleep(0.15)

    return markets


async def fetch_polymarket_orderbook(
    client: httpx.AsyncClient,
    market: PredictionMarket,
    token_index: int = 0,
) -> OrderBookSnapshot | None:
    if len(market.clob_token_ids) <= token_index:
        return None
    token_id = market.clob_token_ids[token_index]
    side = "YES" if token_index == 0 else "NO"
    data = await fetch_json_with_retry(
        client,
        "GET",
        f"{CLOB_BASE_URL}/book",
        params={"token_id": token_id},
        retries=1,
    )
    if not isinstance(data, dict):
        return None

    bids: list[OrderBookLevel] = []
    asks: list[OrderBookLevel] = []
    for row in data.get("bids") or []:
        p = _to_float(row.get("price") if isinstance(row, dict) else None)
        s = _to_float(row.get("size") if isinstance(row, dict) else None)
        if p is not None and s is not None and 0.0 < p < 1.0 and s > 0:
            bids.append(OrderBookLevel(price=p, size=s))
    for row in data.get("asks") or []:
        p = _to_float(row.get("price") if isinstance(row, dict) else None)
        s = _to_float(row.get("size") if isinstance(row, dict) else None)
        if p is not None and s is not None and 0.0 < p < 1.0 and s > 0:
            asks.append(OrderBookLevel(price=p, size=s))

    bids.sort(key=lambda lvl: lvl.price, reverse=True)
    asks.sort(key=lambda lvl: lvl.price)

    return OrderBookSnapshot(
        venue="polymarket",
        market_id=market.market_id,
        token_side=side,
        bids=bids,
        asks=asks,
        captured_at_utc=utc_now_iso(),
    )


async def fetch_polymarket_orderbooks(
    client: httpx.AsyncClient,
    markets: list[PredictionMarket],
    *,
    limit: int = 40,
    concurrency: int = 6,
) -> list[OrderBookSnapshot]:
    """Fetch live CLOB orderbooks for top liquid Polymarket markets."""
    eligible = [m for m in markets if m.status == "open" and m.clob_token_ids][:limit]
    sem = asyncio.Semaphore(concurrency)
    results: list[OrderBookSnapshot] = []

    async def _worker(m: PredictionMarket) -> None:
        async with sem:
            try:
                ob_yes = await asyncio.wait_for(
                    fetch_polymarket_orderbook(client, m, token_index=0),
                    timeout=14.0,
                )
                if ob_yes is not None:
                    results.append(ob_yes)
                    if m.yes_bid is None and ob_yes.best_bid is not None:
                        m.yes_bid = ob_yes.best_bid
                    if m.yes_ask is None and ob_yes.best_ask is not None:
                        m.yes_ask = ob_yes.best_ask
                if len(m.clob_token_ids) >= 2:
                    ob_no = await asyncio.wait_for(
                        fetch_polymarket_orderbook(client, m, token_index=1),
                        timeout=14.0,
                    )
                    if ob_no is not None:
                        results.append(ob_no)
            except Exception:  # noqa: BLE001
                return

    await asyncio.gather(*(_worker(m) for m in eligible))
    return results
