"""Fraunhofer Energy-Charts read-only public day-ahead electricity pricing connector.

Fetches public European bidding zone spot prices from https://api.energy-charts.info/price
(CC BY 4.0, zero API key, strictly read-only) with raw-body SHA-256 receipts and fail-closed
stale / malformed / clock-skew negative controls.
"""

from __future__ import annotations

import asyncio
import json
import math
import statistics
from datetime import datetime, timezone
from typing import Any

import httpx

from arbitrage_anyprice.connectors.http_client import (
    fetch_json_with_receipt,
    raw_json_sha256,
    sha256_bytes,
)
from arbitrage_anyprice.models import (
    EnergyPricePoint,
    EnergyZoneQuote,
    FeedGuardStatus,
    LiveFeedReceipt,
    utc_now_iso,
)

ENERGY_CHARTS_PRICE_URL = "https://api.energy-charts.info/price"
DEFAULT_ENERGY_BIDDING_ZONES: tuple[str, ...] = ("DE-LU", "FR", "NL", "NO2")

# EPEX SPOT statutory day-ahead price bounds are [-500, +4000] EUR/MWh; allow modest safety margin.
MIN_PLAUSIBLE_EUR_PER_MWH = -500.0
MAX_PLAUSIBLE_EUR_PER_MWH = 5000.0
ALLOWED_EUR_MWH_UNITS = frozenset({"eur / mwh", "eur/mwh", "€/mwh", "€ / mwh"})


def _parse_iso_utc(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _unix_to_iso_utc(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_energy_charts_payload(
    raw: Any,
    *,
    bidding_zone: str,
    raw_bytes: bytes | None = None,
    source_url: str | None = None,
    fetched_at_utc: str | None = None,
    now_utc: datetime | None = None,
    max_receipt_age_seconds: int = 900,
    max_schedule_staleness_seconds: int = 7200,
    max_future_skew_seconds: int = 60,
    max_schedule_lead_seconds: int = 172_800,
    max_null_ratio: float = 0.25,
    base_receipt: LiveFeedReceipt | None = None,
) -> tuple[list[EnergyPricePoint], EnergyZoneQuote | None, LiveFeedReceipt]:
    """Validate and parse a Fraunhofer Energy-Charts /price payload with SHA-256 receipt & guards.

    Fail-closed negative controls:
    - Non-dict payload, missing/mismatched/empty unix_seconds or price arrays
    - Deprecated flag set to True
    - Missing or non-EUR/MWh unit (prevents 1000x EUR/kWh or USD confusion)
    - Non-integer, boolean, or non-strictly-monotonic timestamps
    - Non-finite (NaN/Inf), non-numeric, or out-of-bounds (< -500 or > 5000 EUR/MWh) prices
    - Excessive null-price ratio (> max_null_ratio)
    - Stale receipt timestamp (> max_receipt_age_seconds), future receipt clock skew, or expired
      price schedule whose last valid slot is older than (now_utc - max_schedule_staleness_seconds)
    """
    bzn = bidding_zone.strip().upper()
    feed_name = f"energy_charts:{bzn}"
    now = now_utc or datetime.now(timezone.utc)
    fetched_iso = fetched_at_utc or (base_receipt.fetched_at_utc if base_receipt else utc_now_iso())
    url = source_url or (base_receipt.source_url if base_receipt else f"{ENERGY_CHARTS_PRICE_URL}?bzn={bzn}")

    if raw_bytes is None:
        encoded = json.dumps(raw, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    else:
        encoded = raw_bytes
    raw_sha = base_receipt.raw_body_sha256 if base_receipt else sha256_bytes(encoded)
    raw_len = base_receipt.raw_bytes_len if base_receipt else len(encoded)
    canon_sha = base_receipt.canonical_json_sha256 if (base_receipt and base_receipt.canonical_json_sha256) else raw_json_sha256(raw)

    def _fail(
        status: FeedGuardStatus,
        reasons: list[str],
        *,
        stale: bool = False,
        malformed: bool = False,
        feed_as_of_utc: str | None = None,
        age_seconds: float | None = None,
    ) -> tuple[list[EnergyPricePoint], EnergyZoneQuote | None, LiveFeedReceipt]:
        receipt = LiveFeedReceipt(
            feed_name=feed_name,
            source_url=url,
            http_status=base_receipt.http_status if base_receipt else 200,
            content_type=base_receipt.content_type if base_receipt else "application/json",
            raw_bytes_len=raw_len,
            raw_body_sha256=raw_sha,
            canonical_json_sha256=canon_sha,
            fetched_at_utc=fetched_iso,
            http_date_header=base_receipt.http_date_header if base_receipt else None,
            feed_as_of_utc=feed_as_of_utc,
            age_seconds=round(age_seconds, 2) if age_seconds is not None else None,
            item_count=0,
            stale=stale,
            malformed=malformed,
            guard_status=status,
            guard_reasons=reasons,
        )
        return [], None, receipt

    # 0. Propagate transport/HTTP failure from base_receipt if already failed
    if base_receipt is not None and base_receipt.guard_status in {
        FeedGuardStatus.HTTP_ERROR,
        FeedGuardStatus.MALFORMED_FEED,
    }:
        return [], None, base_receipt

    # 1. Validate receipt capture timestamp freshness & clock skew
    fetched_dt = _parse_iso_utc(fetched_iso)
    if fetched_dt is None:
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            [f"Invalid fetched_at_utc timestamp: {fetched_iso!r}"],
            malformed=True,
        )
    receipt_age = (now - fetched_dt).total_seconds()
    if receipt_age < -float(max_future_skew_seconds):
        return _fail(
            FeedGuardStatus.FUTURE_CLOCK_SKEW,
            [f"Feed receipt timestamp is {abs(receipt_age):.1f}s in the future (limit={max_future_skew_seconds}s)."],
            stale=True,
            age_seconds=receipt_age,
        )
    if receipt_age > float(max_receipt_age_seconds):
        return _fail(
            FeedGuardStatus.STALE_FEED,
            [f"Feed receipt age {receipt_age:.1f}s exceeds max_receipt_age_seconds={max_receipt_age_seconds}s."],
            stale=True,
            age_seconds=receipt_age,
        )

    # 2. Structural schema validation
    if not isinstance(raw, dict):
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            [f"Expected JSON object for Energy-Charts payload, got {type(raw).__name__}."],
            malformed=True,
            age_seconds=receipt_age,
        )

    if raw.get("deprecated") is True:
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            [f"Energy-Charts marked bidding zone '{bzn}' payload as deprecated=True."],
            malformed=True,
            age_seconds=receipt_age,
        )

    unit_raw = str(raw.get("unit") or "").strip()
    if unit_raw.lower() not in ALLOWED_EUR_MWH_UNITS:
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            [f"Unexpected or missing Energy-Charts price unit {unit_raw!r}; expected 'EUR / MWh'."],
            malformed=True,
            age_seconds=receipt_age,
        )

    unix_seconds = raw.get("unix_seconds")
    prices = raw.get("price")
    if not isinstance(unix_seconds, list) or not isinstance(prices, list):
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            ["Energy-Charts payload missing list fields 'unix_seconds' and/or 'price'."],
            malformed=True,
            age_seconds=receipt_age,
        )
    if not unix_seconds or len(unix_seconds) != len(prices):
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            [f"Energy-Charts array length mismatch or empty: len(unix_seconds)={len(unix_seconds)}, len(price)={len(prices)}."],
            malformed=True,
            age_seconds=receipt_age,
        )

    points: list[EnergyPricePoint] = []
    prev_ts: int | None = None
    null_count = 0
    step_deltas: list[int] = []

    for idx, (ts_raw, price_raw) in enumerate(zip(unix_seconds, prices, strict=True)):
        if isinstance(ts_raw, bool) or not isinstance(ts_raw, int):
            return _fail(
                FeedGuardStatus.MALFORMED_FEED,
                [f"Non-integer unix_seconds at index {idx}: {ts_raw!r}."],
                malformed=True,
                age_seconds=receipt_age,
            )
        if ts_raw < 946_684_800 or ts_raw > 4_102_444_800:  # 2000-01-01 .. 2100-01-01
            return _fail(
                FeedGuardStatus.MALFORMED_FEED,
                [f"Implausible unix_seconds={ts_raw} at index {idx}."],
                malformed=True,
                age_seconds=receipt_age,
            )
        if prev_ts is not None:
            if ts_raw <= prev_ts:
                return _fail(
                    FeedGuardStatus.MALFORMED_FEED,
                    [f"Non-monotonic or duplicate unix_seconds at index {idx}: {ts_raw} <= {prev_ts}."],
                    malformed=True,
                    age_seconds=receipt_age,
                )
            step_deltas.append(ts_raw - prev_ts)
        prev_ts = ts_raw

        if price_raw is None:
            null_count += 1
            continue
        if isinstance(price_raw, bool) or not isinstance(price_raw, (int, float)):
            return _fail(
                FeedGuardStatus.MALFORMED_FEED,
                [f"Non-numeric price at index {idx}: {price_raw!r}."],
                malformed=True,
                age_seconds=receipt_age,
            )
        p_val = float(price_raw)
        if not math.isfinite(p_val) or p_val < MIN_PLAUSIBLE_EUR_PER_MWH or p_val > MAX_PLAUSIBLE_EUR_PER_MWH:
            return _fail(
                FeedGuardStatus.MALFORMED_FEED,
                [f"Non-finite or out-of-bounds price {p_val!r} EUR/MWh at index {idx}."],
                malformed=True,
                age_seconds=receipt_age,
            )

        points.append(
            EnergyPricePoint(
                bidding_zone=bzn,
                unix_seconds=ts_raw,
                timestamp_utc=_unix_to_iso_utc(ts_raw),
                price_eur_per_mwh=round(p_val, 4),
                unit=unit_raw,
            )
        )

    null_ratio = null_count / len(prices)
    if not points or null_ratio > max_null_ratio:
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            [f"Excessive missing/null price slots ({null_count}/{len(prices)} = {null_ratio:.1%} > {max_null_ratio:.0%})."],
            malformed=True,
            age_seconds=receipt_age,
        )

    # 3. Schedule temporal coverage / staleness guard
    now_unix = int(now.timestamp())
    first_ts = points[0].unix_seconds
    last_ts = points[-1].unix_seconds
    resolution_s = min(step_deltas) if step_deltas else 3600
    resolution_min = max(1, int(round(resolution_s / 60.0)))
    # The final slot covers [last_ts, last_ts + resolution_s]
    schedule_expiry_age = now_unix - (last_ts + resolution_s)

    if first_ts - now_unix > max_schedule_lead_seconds:
        return _fail(
            FeedGuardStatus.FUTURE_CLOCK_SKEW,
            [f"Energy-Charts schedule starts {first_ts - now_unix}s in the future (> {max_schedule_lead_seconds}s lead limit)."],
            stale=True,
            feed_as_of_utc=points[-1].timestamp_utc,
            age_seconds=float(now_unix - first_ts),
        )

    if schedule_expiry_age > max_schedule_staleness_seconds:
        return _fail(
            FeedGuardStatus.STALE_FEED,
            [
                f"Energy-Charts schedule for {bzn} expired {schedule_expiry_age}s ago "
                f"(last_slot={points[-1].timestamp_utc}, limit={max_schedule_staleness_seconds}s)."
            ],
            stale=True,
            feed_as_of_utc=points[-1].timestamp_utc,
            age_seconds=float(schedule_expiry_age),
        )

    # Identify active slot (most recent slot <= now_unix, or earliest slot if day-ahead window starts soon)
    past_or_current = [pt for pt in points if pt.unix_seconds <= now_unix]
    active_pt = past_or_current[-1] if past_or_current else points[0]
    active_slot_age = now_unix - active_pt.unix_seconds

    price_vals = [pt.price_eur_per_mwh for pt in points]
    min_pt = min(points, key=lambda pt: (pt.price_eur_per_mwh, pt.unix_seconds))
    max_pt = max(points, key=lambda pt: (pt.price_eur_per_mwh, -pt.unix_seconds))
    mean_price = statistics.fmean(price_vals)
    std_price = statistics.pstdev(price_vals) if len(price_vals) > 1 else 0.0

    quote = EnergyZoneQuote(
        bidding_zone=bzn,
        unit=unit_raw,
        license_info=str(raw.get("license_info") or "").strip(),
        deprecated=False,
        slot_count=len(points),
        resolution_minutes=resolution_min,
        window_start_utc=points[0].timestamp_utc,
        window_end_utc=points[-1].timestamp_utc,
        current_slot_utc=active_pt.timestamp_utc,
        current_price_eur_per_mwh=round(active_pt.price_eur_per_mwh, 4),
        mean_price_eur_per_mwh=round(mean_price, 4),
        min_price_eur_per_mwh=round(min_pt.price_eur_per_mwh, 4),
        max_price_eur_per_mwh=round(max_pt.price_eur_per_mwh, 4),
        std_price_eur_per_mwh=round(std_price, 4),
        peak_to_offpeak_spread_eur_per_mwh=round(max(0.0, max_pt.price_eur_per_mwh - min_pt.price_eur_per_mwh), 4),
        offpeak_window_utc=min_pt.timestamp_utc,
        peak_window_utc=max_pt.timestamp_utc,
        raw_body_sha256=raw_sha,
        canonical_json_sha256=canon_sha,
        captured_at_utc=fetched_iso,
    )

    receipt = LiveFeedReceipt(
        feed_name=feed_name,
        source_url=url,
        http_status=base_receipt.http_status if base_receipt else 200,
        content_type=base_receipt.content_type if base_receipt else "application/json",
        raw_bytes_len=raw_len,
        raw_body_sha256=raw_sha,
        canonical_json_sha256=canon_sha,
        fetched_at_utc=fetched_iso,
        http_date_header=base_receipt.http_date_header if base_receipt else None,
        feed_as_of_utc=active_pt.timestamp_utc,
        age_seconds=round(max(0.0, receipt_age, float(active_slot_age)), 2),
        item_count=len(points),
        stale=False,
        malformed=False,
        guard_status=FeedGuardStatus.VERIFIED,
        guard_reasons=[],
    )
    return points, quote, receipt


async def fetch_energy_charts_zone_with_receipt(
    client: httpx.AsyncClient,
    bidding_zone: str,
    *,
    now_utc: datetime | None = None,
    max_receipt_age_seconds: int = 900,
    max_schedule_staleness_seconds: int = 7200,
    retries: int = 2,
    backoff_seconds: float = 1.2,
) -> tuple[list[EnergyPricePoint], EnergyZoneQuote | None, LiveFeedReceipt]:
    """Fetch one European bidding zone from Fraunhofer Energy-Charts with SHA-256 receipt."""
    bzn = bidding_zone.strip().upper()
    parsed, raw_bytes, base_receipt = await fetch_json_with_receipt(
        client,
        "GET",
        ENERGY_CHARTS_PRICE_URL,
        feed_name=f"energy_charts:{bzn}",
        params={"bzn": bzn},
        retries=retries,
        backoff_seconds=backoff_seconds,
    )
    return parse_energy_charts_payload(
        parsed,
        bidding_zone=bzn,
        raw_bytes=raw_bytes,
        source_url=base_receipt.source_url,
        fetched_at_utc=base_receipt.fetched_at_utc,
        now_utc=now_utc,
        max_receipt_age_seconds=max_receipt_age_seconds,
        max_schedule_staleness_seconds=max_schedule_staleness_seconds,
        base_receipt=base_receipt,
    )


async def fetch_energy_charts_zones_with_receipts(
    client: httpx.AsyncClient,
    bidding_zones: tuple[str, ...] | list[str] = DEFAULT_ENERGY_BIDDING_ZONES,
    *,
    now_utc: datetime | None = None,
    inter_request_delay_seconds: float = 0.4,
    max_receipt_age_seconds: int = 900,
    max_schedule_staleness_seconds: int = 7200,
    retries: int = 2,
    backoff_seconds: float = 1.2,
) -> tuple[list[EnergyZoneQuote], list[LiveFeedReceipt]]:
    """Politely fetch multiple Energy-Charts bidding zones sequentially to respect rate limits."""
    quotes: list[EnergyZoneQuote] = []
    receipts: list[LiveFeedReceipt] = []
    for idx, bzn in enumerate(bidding_zones):
        if idx > 0 and inter_request_delay_seconds > 0:
            await asyncio.sleep(inter_request_delay_seconds)
        _, quote, receipt = await fetch_energy_charts_zone_with_receipt(
            client,
            bzn,
            now_utc=now_utc,
            max_receipt_age_seconds=max_receipt_age_seconds,
            max_schedule_staleness_seconds=max_schedule_staleness_seconds,
            retries=retries,
            backoff_seconds=backoff_seconds,
        )
        receipts.append(receipt)
        if quote is not None:
            quotes.append(quote)
    return quotes, receipts
