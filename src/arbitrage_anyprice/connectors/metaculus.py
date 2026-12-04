"""Metaculus API2 public probability calibration feed connector (read-only, non-cash)."""

from __future__ import annotations

from typing import Any

import httpx

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.connectors.http_client import fetch_json_with_retry, raw_json_sha256
from arbitrage_anyprice.models import CurrencyType, PredictionMarket, utc_now_iso

METACULUS_POSTS_URL = "https://www.metaculus.com/api/posts/"
METACULUS_QUESTIONS_URL = "https://www.metaculus.com/api2/questions/"


def parse_metaculus_question(raw: dict[str, Any], captured_at: str) -> PredictionMarket | None:
    qid = str(raw.get("id") or "").strip()
    title = str(raw.get("title") or "").strip()
    if not qid or not title:
        return None

    # Extract community median probability for binary questions if exposed in API2/new post payload
    prob: float | None = None
    q_obj = raw.get("question") if isinstance(raw.get("question"), dict) else raw
    cp = raw.get("community_prediction") or (q_obj.get("aggregations", {}).get("recency_weighted", {}).get("latest") if isinstance(q_obj, dict) else None)
    if isinstance(cp, dict):
        full = cp.get("full") if isinstance(cp.get("full"), dict) else cp
        val = full.get("q2") if isinstance(full, dict) else None
        if val is None and isinstance(full, dict) and isinstance(full.get("centers"), list) and full["centers"]:
            val = full["centers"][0]
        if val is not None:
            try:
                prob = round(min(1.0, max(0.0, float(val))), 6)
            except (TypeError, ValueError):
                prob = None

    close_time = raw.get("close_time") or raw.get("scheduled_close_time") or (q_obj.get("scheduled_close_time") if isinstance(q_obj, dict) else None)
    status_raw = str(raw.get("status") or "open").lower()
    status = "open" if status_raw in {"open", "active"} else status_raw

    resolution_criteria = ""
    if isinstance(q_obj, dict):
        resolution_criteria = str(q_obj.get("resolution_criteria") or raw.get("resolution_criteria") or "").strip()

    url = str(raw.get("page_url") or f"https://www.metaculus.com/questions/{qid}/")
    if url.startswith("/"):
        url = f"https://www.metaculus.com{url}"

    return PredictionMarket(
        venue="metaculus",
        market_id=qid,
        event_id=str(raw.get("slug") or qid),
        question=title,
        rules_text=resolution_criteria or "Metaculus community calibration forecast (non-monetary points).",
        resolution_source="Metaculus Moderators",
        close_time_utc=str(close_time) if close_time else None,
        currency_type=CurrencyType.POINTS_PLAY,
        mid_price=prob,
        status=status,
        url=url,
        raw_json_sha256=raw_json_sha256(raw),
        captured_at_utc=captured_at,
    )


async def fetch_metaculus_questions(
    client: httpx.AsyncClient,
    config: AppConfig,
) -> list[PredictionMarket]:
    """Fetch public Metaculus calibration posts (live /api/posts/ with /api2/questions/ fallback)."""
    captured_at = utc_now_iso()
    data: Any = None
    for url, params in (
        (METACULUS_QUESTIONS_URL, {"limit": max(config.metaculus_limit, 20)}),
        (METACULUS_POSTS_URL, {"limit": min(config.metaculus_limit, 15), "statuses": "open"}),
    ):
        try:
            data = await fetch_json_with_retry(client, "GET", url, params=params, retries=1)
            if data:
                break
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403, 429):
                continue
        except Exception:  # noqa: BLE001
            continue

    if not data:
        return []

    items = data.get("results") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    markets: list[PredictionMarket] = []
    for raw in items or []:
        if isinstance(raw, dict):
            pm = parse_metaculus_question(raw, captured_at)
            if pm:
                markets.append(pm)
    return markets
