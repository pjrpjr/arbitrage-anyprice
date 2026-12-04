"""Kalshi Trade API v2 live public markets & orderbook connector."""

from __future__ import annotations

import asyncio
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

KALSHI_BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _parse_kalshi_price(raw: dict[str, Any], dollar_key: str, cent_key: str) -> float | None:
    """Kalshi v2 exposes both *_dollars (string decimal 0.00-1.00) and legacy cent integers (0-100)."""
    d_val = _to_float(raw.get(dollar_key))
    if d_val is not None:
        return round(min(1.0, max(0.0, d_val)), 6)
    c_val = _to_float(raw.get(cent_key))
    if c_val is not None:
        prob = c_val / 100.0 if c_val > 1.0 else c_val
        return round(min(1.0, max(0.0, prob)), 6)
    return None


def parse_kalshi_market(raw: dict[str, Any], captured_at: str) -> PredictionMarket | None:
    ticker = str(raw.get("ticker") or "").strip()
    title = str(raw.get("title") or "").strip()
    subtitle = str(raw.get("yes_sub_title") or raw.get("subtitle") or "").strip()
    if not ticker or not title:
        return None

    question = f"{title} ({subtitle})" if subtitle and subtitle.lower() not in title.lower() else title

    yes_bid = _parse_kalshi_price(raw, "yes_bid_dollars", "yes_bid")
    yes_ask = _parse_kalshi_price(raw, "yes_ask_dollars", "yes_ask")
    no_bid = _parse_kalshi_price(raw, "no_bid_dollars", "no_bid")
    no_ask = _parse_kalshi_price(raw, "no_ask_dollars", "no_ask")
    last_price = _parse_kalshi_price(raw, "last_price_dollars", "last_price")

    mid: float | None = None
    if yes_bid is not None and yes_ask is not None and (yes_bid > 0 or yes_ask < 1):
        mid = round((yes_bid + yes_ask) / 2.0, 6)
    elif last_price is not None:
        mid = last_price

    rules_primary = str(raw.get("rules_primary") or "").strip()
    rules_secondary = str(raw.get("rules_secondary") or "").strip()
    rules_text = "\n".join(p for p in (rules_primary, rules_secondary) if p)

    # Extract explicit settlement source if present
    resolution_source = str(raw.get("settlement_sources") or raw.get("source") or "").strip()
    if not resolution_source and rules_primary:
        resolution_source = rules_primary[:160]

    close_time = raw.get("close_time") or raw.get("expected_expiration_time") or raw.get("expiration_time")
    close_time_str = str(close_time) if close_time else None

    raw_status = str(raw.get("status") or "open").lower()
    status = "open" if raw_status in {"open", "active"} else raw_status

    vol = _to_float(raw.get("volume_fp") or raw.get("volume") or raw.get("volume_24h_fp") or raw.get("volume_24h")) or 0.0
    liq = _to_float(raw.get("liquidity_dollars") or raw.get("open_interest_fp") or raw.get("liquidity") or raw.get("open_interest")) or 0.0
    if raw.get("liquidity_dollars") is None and raw.get("open_interest_fp") is None and raw.get("liquidity") is not None and liq > 1000:
        liq = liq / 100.0

    event_ticker = str(raw.get("event_ticker") or "")
    url = f"https://kalshi.com/markets/{event_ticker.lower()}" if event_ticker else f"https://kalshi.com/markets/{ticker.lower()}"

    return PredictionMarket(
        venue="kalshi",
        market_id=ticker,
        event_id=event_ticker,
        question=question,
        rules_text=rules_text,
        resolution_source=resolution_source,
        close_time_utc=close_time_str,
        currency_type=CurrencyType.USD,
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        no_bid=no_bid,
        no_ask=no_ask,
        mid_price=mid,
        volume_usd=round(vol, 2),
        liquidity_usd=round(liq, 2),
        status=status,
        url=url,
        raw_json_sha256=raw_json_sha256(raw),
        captured_at_utc=captured_at,
    )


KALSHI_HIGH_OVERLAP_SERIES: list[str] = [
    "KXFEDDECISION",
    "KXFED",
    "KXCPI",
    "KXRECSSNBER",
    "KXPRESPERSON",
    "KXBTCMAXY",
    "KXBTCMINY",
    "KXSB",
    "KXNBA",
]


async def fetch_kalshi_markets(
    client: httpx.AsyncClient,
    config: AppConfig,
) -> list[PredictionMarket]:
    """Fetch real non-parlay open Kalshi Trade API v2 markets via targeted overlap series + /events.

    Polling targeted high-overlap series (KXFEDDECISION, KXFED, KXCPI, KXRECSSNBER, KXPRESPERSON,
    KXBTCMAXY, KXBTCMINY, KXSB, KXNBA) guarantees near-term Polymarket-overlapping markets AND real
    live resolution-rule trap candidates alongside broad paginated /events catalog coverage.
    """
    captured_at = utc_now_iso()
    markets: list[PredictionMarket] = []
    seen: set[str] = set()

    def _ingest_events(events: list[Any]) -> None:
        for ev in events:
            if not isinstance(ev, dict):
                continue
            ev_title = str(ev.get("title") or "").strip()
            ev_ticker = str(ev.get("event_ticker") or "").strip()
            nested = ev.get("markets") or []
            for raw in nested:
                if not isinstance(raw, dict):
                    continue
                ticker = str(raw.get("ticker") or "")
                if ticker.startswith("KXMVE"):
                    continue
                enriched = dict(raw)
                if not enriched.get("event_ticker") and ev_ticker:
                    enriched["event_ticker"] = ev_ticker
                if not enriched.get("title") and ev_title:
                    enriched["title"] = ev_title
                pm = parse_kalshi_market(enriched, captured_at)
                if pm and pm.status == "open" and pm.market_id not in seen:
                    seen.add(pm.market_id)
                    markets.append(pm)

    # 1. Targeted high-overlap near-term series (in batches of 3 to stay polite to proxy)
    async def _fetch_series(series: str) -> list[Any]:
        try:
            data = await asyncio.wait_for(
                fetch_json_with_retry(
                    client,
                    "GET",
                    f"{KALSHI_BASE_URL}/events",
                    params={
                        "status": "open",
                        "series_ticker": series,
                        "with_nested_markets": "true",
                        "limit": 20,
                    },
                    retries=1,
                ),
                timeout=20.0,
            )
            return data.get("events") or [] if isinstance(data, dict) else []
        except Exception:  # noqa: BLE001
            return []

    for i in range(0, len(KALSHI_HIGH_OVERLAP_SERIES), 3):
        batch = KALSHI_HIGH_OVERLAP_SERIES[i : i + 3]
        batch_res = await asyncio.gather(*(_fetch_series(s) for s in batch))
        for evs in batch_res:
            _ingest_events(evs)

    # 2. Broad paginated /events catalog
    cursor: str | None = None
    for _ in range(min(config.kalshi_max_pages, 2)):
        params: dict[str, Any] = {
            "status": "open",
            "with_nested_markets": "true",
            "limit": min(config.kalshi_page_size, 150),
        }
        if cursor:
            params["cursor"] = cursor
        try:
            data = await fetch_json_with_retry(client, "GET", f"{KALSHI_BASE_URL}/events", params=params, retries=1)
        except Exception:  # noqa: BLE001
            break
        if not isinstance(data, dict):
            break
        events = data.get("events") or []
        _ingest_events(events)
        cursor = data.get("cursor")
        if not cursor or not events or len(markets) >= 1200:
            break
        await asyncio.sleep(0.15)

    # Sort descending by volume + liquidity so liquid macro/politics/crypto contracts rank first
    markets.sort(key=lambda m: (m.volume_usd, m.liquidity_usd), reverse=True)
    return markets


def _parse_kalshi_ob_levels(raw_levels: Any, is_dollars: bool = False) -> list[OrderBookLevel]:
    out: list[OrderBookLevel] = []
    if not isinstance(raw_levels, list):
        return out
    for item in raw_levels:
        if isinstance(item, list) and len(item) >= 2:
            p_raw = _to_float(item[0])
            qty = _to_float(item[1])
            if p_raw is None or qty is None or qty <= 0:
                continue
            price = p_raw if is_dollars or p_raw <= 1.0 else p_raw / 100.0
            if 0.0 < price < 1.0:
                out.append(OrderBookLevel(price=round(price, 6), size=qty))
    return out


async def fetch_kalshi_orderbook(
    client: httpx.AsyncClient,
    market: PredictionMarket,
) -> tuple[OrderBookSnapshot | None, OrderBookSnapshot | None]:
    """Fetch Kalshi orderbook for a ticker.

    Note Kalshi orderbook returns YES bids and NO bids!
    In Kalshi's binary CLOB, a YES ask at price p is equivalent to a NO bid at (1 - p),
    and a NO ask at price p is equivalent to a YES bid at (1 - p).
    """
    data = await fetch_json_with_retry(
        client,
        "GET",
        f"{KALSHI_BASE_URL}/markets/{market.market_id}/orderbook",
        retries=1,
    )
    if not isinstance(data, dict):
        return None, None

    ob_root = data.get("orderbook_fp") or data.get("orderbook") or data
    if not isinstance(ob_root, dict):
        return None, None

    if "yes_dollars" in ob_root or "no_dollars" in ob_root:
        yes_bids = _parse_kalshi_ob_levels(ob_root.get("yes_dollars"), is_dollars=True)
        no_bids = _parse_kalshi_ob_levels(ob_root.get("no_dollars"), is_dollars=True)
    else:
        yes_bids = _parse_kalshi_ob_levels(ob_root.get("yes"), is_dollars=False)
        no_bids = _parse_kalshi_ob_levels(ob_root.get("no"), is_dollars=False)

    # Convert opposing bids to executable asks
    yes_asks = [OrderBookLevel(price=round(1.0 - lvl.price, 6), size=lvl.size) for lvl in no_bids if 0.0 < lvl.price < 1.0]
    no_asks = [OrderBookLevel(price=round(1.0 - lvl.price, 6), size=lvl.size) for lvl in yes_bids if 0.0 < lvl.price < 1.0]

    yes_bids.sort(key=lambda x: x.price, reverse=True)
    yes_asks.sort(key=lambda x: x.price)
    no_bids.sort(key=lambda x: x.price, reverse=True)
    no_asks.sort(key=lambda x: x.price)

    ts = utc_now_iso()
    ob_yes = OrderBookSnapshot(
        venue="kalshi",
        market_id=market.market_id,
        token_side="YES",
        bids=yes_bids,
        asks=yes_asks,
        captured_at_utc=ts,
    )
    ob_no = OrderBookSnapshot(
        venue="kalshi",
        market_id=market.market_id,
        token_side="NO",
        bids=no_bids,
        asks=no_asks,
        captured_at_utc=ts,
    )
    return ob_yes, ob_no


async def fetch_kalshi_orderbooks(
    client: httpx.AsyncClient,
    markets: list[PredictionMarket],
    *,
    limit: int = 40,
    concurrency: int = 5,
) -> list[OrderBookSnapshot]:
    """Fetch Kalshi L2 orderbooks preserving caller priority order (matched pairs + top liquid)."""
    ranked = [m for m in markets if m.status == "open"][:limit]
    sem = asyncio.Semaphore(concurrency)
    results: list[OrderBookSnapshot] = []

    async def _worker(m: PredictionMarket) -> None:
        async with sem:
            try:
                ob_yes, ob_no = await asyncio.wait_for(fetch_kalshi_orderbook(client, m), timeout=14.0)
                if ob_yes and (ob_yes.bids or ob_yes.asks):
                    results.append(ob_yes)
                if ob_no and (ob_no.bids or ob_no.asks):
                    results.append(ob_no)
            except Exception:  # noqa: BLE001
                return

    await asyncio.gather(*(_worker(m) for m in ranked))
    return results
