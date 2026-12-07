"""Deterministic unit & negative-control test suite for Public Pricing Pareto Frontier,
SHA-256 Live Feed Receipts, and Staleness/Malformed Feed Guards (>= 24 tests).

Covers:
  - OpenRouter public `/api/v1/models` receipt parsing, NaN/Inf hardening, and 2D/3D Pareto frontiers
  - Fraunhofer Energy-Charts public `/price?bzn=...` receipt parsing, negative EPEX prices, and multi-zone frontier
  - Fail-closed negative controls: stale receipts, stale HTTP Date headers, expired schedules,
    future clock skew, cross-feed skew, malformed/truncated/non-RFC8259 JSON, HTTP 429/500,
    forged/mismatched SHA-256 digests, `:free`/$0/-1 exclusion, and FastAPI read-only endpoint.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.connectors.energy_charts import (
    ENERGY_CHARTS_PRICE_URL,
    fetch_energy_charts_zones_with_receipts,
    parse_energy_charts_payload,
)
from arbitrage_anyprice.connectors.http_client import (
    fetch_json_with_receipt,
    raw_json_sha256,
    sha256_bytes,
    verify_feed_receipt_bytes,
)
from arbitrage_anyprice.connectors.openrouter import (
    OPENROUTER_MODELS_URL,
    parse_openrouter_model,
    parse_openrouter_payload_with_receipt,
)
from arbitrage_anyprice.engine.pareto_frontier import (
    ParetoCandidate,
    ParetoObjectiveSpec,
    compute_combined_receipts_sha256,
    compute_pareto_frontier,
    detect_energy_charts_pareto_frontier,
    detect_openrouter_pareto_frontier,
    evaluate_public_pricing_pareto,
    validate_feed_receipt,
)
from arbitrage_anyprice.models import (
    AuditVerdict,
    FeedGuardStatus,
    LLMModelQuote,
    LiveFeedReceipt,
)
from arbitrage_anyprice.server.app import create_app
from arbitrage_anyprice.storage.ledger import SnapshotLedger

BASE_NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sample_openrouter_payload() -> dict[str, Any]:
    return {
        "data": [
            {
                "id": "qwen/qwen3-8b",
                "name": "Qwen 3 8B",
                "context_length": 32768,
                "is_open_weight": True,
                "pricing": {"prompt": "0.0000001", "completion": "0.0000002"},  # 3:1 = $0.125/1M
            },
            {
                "id": "meta-llama/llama-3.3-70b-instruct",
                "name": "Llama 3.3 70B Instruct",
                "context_length": 131072,
                "is_open_weight": True,
                "pricing": {"prompt": "0.0000004", "completion": "0.0000008"},  # 3:1 = $0.50/1M
            },
            {
                "id": "deepseek/deepseek-r1",
                "name": "DeepSeek R1",
                "context_length": 131072,
                "is_open_weight": True,
                "pricing": {"prompt": "0.0000008", "completion": "0.0000020"},  # 3:1 = $1.10/1M (671B)
            },
            {
                "id": "vendor/overpriced-small",
                "name": "Overpriced Small 8B",
                "context_length": 32768,
                "is_open_weight": False,
                "pricing": {"prompt": "0.0000020", "completion": "0.0000060"},  # 3:1 = $3.00/1M (dominated!)
            },
            {
                "id": "google/gemini-2.5-pro",
                "name": "Gemini 2.5 Pro",
                "context_length": 1048576,
                "is_open_weight": False,
                "pricing": {"prompt": "0.00000125", "completion": "0.0000050"},  # 3:1 = $2.1875/1M (1M ctx frontier!)
            },
            {
                "id": "meta-llama/llama-3.3-70b-instruct:free",
                "name": "Llama 3.3 70B Free",
                "context_length": 131072,
                "is_open_weight": True,
                "pricing": {"prompt": "0", "completion": "0"},
            },
            {
                "id": "openrouter/auto",
                "name": "Auto Router",
                "context_length": 200000,
                "pricing": {"prompt": "-1", "completion": "-1"},
            },
            {
                "id": "vendor/zero-context",
                "name": "Zero Context Broken",
                "context_length": 0,
                "pricing": {"prompt": "0.00000005", "completion": "0.00000005"},
            },
        ]
    }


def _make_energy_payload(
    *,
    start_dt: datetime,
    prices: list[float | None],
    step_seconds: int = 900,
    unit: str = "EUR / MWh",
    deprecated: bool = False,
) -> dict[str, Any]:
    start_unix = int(start_dt.timestamp())
    return {
        "license_info": "CC BY 4.0 from Bundesnetzagentur | SMARD.de",
        "unix_seconds": [start_unix + i * step_seconds for i in range(len(prices))],
        "price": prices,
        "unit": unit,
        "deprecated": deprecated,
    }


# =============================================================================
# SECTION 1: SHA-256 LIVE FEED RECEIPTS & STRICT RFC-8259 JSON GUARD (5 tests)
# =============================================================================


class TestLiveFeedReceipts:
    @pytest.mark.asyncio
    async def test_fetch_json_with_receipt_computes_exact_raw_and_canonical_sha256_and_verifies_bytes(
        self,
    ) -> None:
        raw_bytes = b'{\n  "z": 1,  "a": [10, 20]\n}\n'

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                content=raw_bytes,
                headers={"Content-Type": "application/json", "Date": "Mon, 07 Dec 2026 12:00:00 GMT"},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            parsed, got_bytes, receipt = await fetch_json_with_receipt(
                client, "GET", "https://example.test/prices", feed_name="test_feed"
            )

        assert parsed == {"z": 1, "a": [10, 20]}
        assert got_bytes == raw_bytes
        assert receipt.guard_status == FeedGuardStatus.VERIFIED
        assert receipt.raw_bytes_len == len(raw_bytes)
        assert receipt.raw_body_sha256 == sha256_bytes(raw_bytes)
        assert receipt.canonical_json_sha256 == raw_json_sha256(parsed)
        assert verify_feed_receipt_bytes(receipt, raw_bytes) is True
        # Single-byte tamper MUST fail verification
        assert verify_feed_receipt_bytes(receipt, raw_bytes + b" ") is False

    @pytest.mark.asyncio
    async def test_fetch_json_with_receipt_rejects_malformed_json_empty_body_and_non_finite_constants(
        self,
    ) -> None:
        for body in (b"", b"   \n", b"{truncated", b'{"price": [NaN]}', b'{"price": [Infinity]}'):
            def _handler(request: httpx.Request, payload: bytes = body) -> httpx.Response:
                return httpx.Response(200, content=payload, headers={"Content-Type": "application/json"})

            async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
                parsed, got_bytes, receipt = await fetch_json_with_receipt(
                    client, "GET", "https://example.test/bad", feed_name="bad_feed", retries=0
                )

            assert parsed is None
            assert got_bytes == body
            assert receipt.malformed is True
            assert receipt.guard_status == FeedGuardStatus.MALFORMED_FEED
            assert receipt.raw_body_sha256 == sha256_bytes(body)
            assert verify_feed_receipt_bytes(receipt, body) is True

    @pytest.mark.asyncio
    async def test_fetch_json_with_receipt_rejects_http_429_and_500_fail_closed(self) -> None:
        for status_code, body in ((429, b"Too Many Requests"), (500, b"Internal Server Error")):
            def _handler(
                request: httpx.Request,
                sc: int = status_code,
                payload: bytes = body,
            ) -> httpx.Response:
                return httpx.Response(sc, content=payload, headers={"Content-Type": "text/plain"})

            async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
                parsed, got_bytes, receipt = await fetch_json_with_receipt(
                    client,
                    "GET",
                    "https://example.test/rate-limited",
                    feed_name="energy_charts:AT",
                    retries=0,
                )

            assert parsed is None
            assert got_bytes == body
            assert receipt.http_status == status_code
            assert receipt.malformed is True
            assert receipt.guard_status == FeedGuardStatus.HTTP_ERROR
            assert receipt.raw_body_sha256 == sha256_bytes(body)

    def test_validate_feed_receipt_blocks_forged_short_hash_empty_bytes_and_missing_receipt(self) -> None:
        ok_none, st_none, _ = validate_feed_receipt(None, now_utc=BASE_NOW)
        assert ok_none is False
        assert st_none == FeedGuardStatus.MALFORMED_FEED

        valid_rec = LiveFeedReceipt(
            feed_name="openrouter_models",
            source_url=OPENROUTER_MODELS_URL,
            http_status=200,
            raw_bytes_len=128,
            raw_body_sha256="a" * 64,
            canonical_json_sha256="b" * 64,
            fetched_at_utc=_iso(BASE_NOW),
            guard_status=FeedGuardStatus.VERIFIED,
        )
        assert validate_feed_receipt(valid_rec, now_utc=BASE_NOW)[0] is True

        for bad_update in (
            {"raw_body_sha256": "not-a-valid-sha256"},
            {"raw_body_sha256": "A" * 64},  # uppercase rejected; must be canonical lowercase hex
            {"canonical_json_sha256": ""},
            {"raw_bytes_len": 0},
            {"fetched_at_utc": "not-a-date"},
            {"feed_as_of_utc": "not-a-date"},
        ):
            bad_rec = valid_rec.model_copy(update=bad_update)
            ok, status, _ = validate_feed_receipt(bad_rec, now_utc=BASE_NOW)
            assert ok is False, f"Expected fail-closed for {bad_update}"
            assert status == FeedGuardStatus.MALFORMED_FEED

    def test_combined_receipts_and_frontier_sha256_order_invariant_and_tamper_sensitive(self) -> None:
        r1 = LiveFeedReceipt(
            feed_name="energy_charts:DE-LU",
            source_url=f"{ENERGY_CHARTS_PRICE_URL}?bzn=DE-LU",
            raw_bytes_len=100,
            raw_body_sha256="1" * 64,
            canonical_json_sha256="2" * 64,
            fetched_at_utc=_iso(BASE_NOW),
        )
        r2 = LiveFeedReceipt(
            feed_name="energy_charts:NO2",
            source_url=f"{ENERGY_CHARTS_PRICE_URL}?bzn=NO2",
            raw_bytes_len=100,
            raw_body_sha256="3" * 64,
            canonical_json_sha256="4" * 64,
            fetched_at_utc=_iso(BASE_NOW),
        )
        h_ab = compute_combined_receipts_sha256([r1, r2])
        h_ba = compute_combined_receipts_sha256([r2, r1])
        assert h_ab == h_ba
        assert len(h_ab) == 64

        r2_tampered = r2.model_copy(update={"raw_body_sha256": "5" * 64})
        assert compute_combined_receipts_sha256([r1, r2_tampered]) != h_ab


# =============================================================================
# SECTION 2: OPENROUTER RECEIPT PARSER & PARETO NEGATIVE CONTROLS (5 tests)
# =============================================================================


class TestOpenRouterParetoAndGuards:
    def test_openrouter_parser_valid_feed_and_nan_inf_hardening(self) -> None:
        payload = _sample_openrouter_payload()
        raw_bytes = json.dumps(payload).encode("utf-8")
        models, receipt = parse_openrouter_payload_with_receipt(
            payload,
            raw_bytes=raw_bytes,
            fetched_at_utc=_iso(BASE_NOW),
            now_utc=BASE_NOW,
        )
        assert receipt.guard_status == FeedGuardStatus.VERIFIED
        assert receipt.stale is False
        assert receipt.malformed is False
        assert receipt.raw_body_sha256 == sha256_bytes(raw_bytes)
        assert len(models) == len(payload["data"])

        # NaN / Inf / bool strings in direct parse_openrouter_model must NOT leak non-finite floats
        for bad_price in ("NaN", "inf", "-inf", True):
            q = parse_openrouter_model(
                {"id": "bad/model", "name": "Bad", "pricing": {"prompt": bad_price, "completion": "0.000001"}},
                _iso(BASE_NOW),
            )
            assert q is not None
            assert q.is_free_tier is True
            assert math.isfinite(q.prompt_usd_per_1m)
            assert math.isfinite(q.completion_usd_per_1m)

    def test_openrouter_parser_rejects_stale_receipt_future_skew_and_stale_http_date(self) -> None:
        payload = _sample_openrouter_payload()

        # Case 1: Stale fetched_at_utc (30 minutes old > 900s)
        models_stale, rec_stale = parse_openrouter_payload_with_receipt(
            payload,
            fetched_at_utc=_iso(BASE_NOW - timedelta(minutes=30)),
            now_utc=BASE_NOW,
            max_receipt_age_seconds=900,
        )
        assert models_stale == []
        assert rec_stale.stale is True
        assert rec_stale.guard_status == FeedGuardStatus.STALE_FEED

        # Case 2: Future clock skew (+5 minutes ahead > 60s)
        models_fut, rec_fut = parse_openrouter_payload_with_receipt(
            payload,
            fetched_at_utc=_iso(BASE_NOW + timedelta(minutes=5)),
            now_utc=BASE_NOW,
            max_future_skew_seconds=60,
        )
        assert models_fut == []
        assert rec_fut.stale is True
        assert rec_fut.guard_status == FeedGuardStatus.FUTURE_CLOCK_SKEW

        # Case 3: Fresh fetched_at_utc, but upstream CDN HTTP Date header is 2 hours stale!
        base_rec = LiveFeedReceipt(
            feed_name="openrouter_models",
            source_url=OPENROUTER_MODELS_URL,
            http_status=200,
            raw_bytes_len=500,
            raw_body_sha256="a" * 64,
            canonical_json_sha256="b" * 64,
            fetched_at_utc=_iso(BASE_NOW),
            http_date_header="Mon, 07 Dec 2026 10:00:00 GMT",
        )
        models_cdn, rec_cdn = parse_openrouter_payload_with_receipt(
            payload,
            fetched_at_utc=_iso(BASE_NOW),
            now_utc=BASE_NOW,
            max_receipt_age_seconds=900,
            base_receipt=base_rec,
        )
        assert models_cdn == []
        assert rec_cdn.stale is True
        assert rec_cdn.guard_status == FeedGuardStatus.STALE_FEED

    def test_openrouter_parser_rejects_malformed_root_missing_data_and_high_corrupt_ratio(self) -> None:
        for bad_payload in (
            [],
            "not-a-dict",
            {},
            {"data": []},
            {"data": "not-a-list"},
            {
                "data": [
                    {"id": "ok/model", "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
                    {"id": "", "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
                    {"id": "bad/no-pricing"},
                    {"id": "bad/nan", "pricing": {"prompt": "NaN", "completion": "0.000001"}},
                ]
            },  # 75% malformed > 25% cap
        ):
            models, receipt = parse_openrouter_payload_with_receipt(
                bad_payload,
                fetched_at_utc=_iso(BASE_NOW),
                now_utc=BASE_NOW,
            )
            assert models == []
            assert receipt.malformed is True
            assert receipt.guard_status == FeedGuardStatus.MALFORMED_FEED

    def test_openrouter_pareto_frontier_exact_dominance_and_free_tier_exclusion(self) -> None:
        payload = _sample_openrouter_payload()
        models, receipt = parse_openrouter_payload_with_receipt(
            payload, fetched_at_utc=_iso(BASE_NOW), now_utc=BASE_NOW
        )
        res = detect_openrouter_pareto_frontier(
            models, receipt=receipt, open_weight_only=False, now_utc=BASE_NOW
        )
        assert res.verdict == AuditVerdict.VERIFIED
        assert res.guard_status == FeedGuardStatus.VERIFIED

        frontier_ids = [p.item_id for p in res.frontier]
        # Exact 2D frontier (min cost, max context):
        # qwen3-8b ($0.125, 32k), llama-3.3-70b ($0.50, 131k), gemini-2.5-pro ($2.1875, 1M)
        # deepseek-r1 ($1.10, 131k) is dominated in 2D by llama-3.3-70b ($0.50, 131k)!
        # vendor/overpriced-small ($3.00, 32k) is dominated by qwen3-8b!
        assert frontier_ids == [
            "qwen/qwen3-8b",
            "meta-llama/llama-3.3-70b-instruct",
            "google/gemini-2.5-pro",
        ]
        assert res.dominated_count == 2

        # Free tier, -1 auto-router, and 0-context MUST be quarantined (never on frontier!)
        q_codes = {q.item_id: q.reason_code for q in res.quarantined}
        assert q_codes["meta-llama/llama-3.3-70b-instruct:free"] == "FREE_OR_INVALID_PRICING"
        assert q_codes["openrouter/auto"] == "FREE_OR_INVALID_PRICING"
        assert q_codes["vendor/zero-context"] == "INVALID_CONTEXT_LENGTH"

        dom_by_id = {d.item_id: d for d in res.top_dominated}
        assert dom_by_id["vendor/overpriced-small"].dominated_by == "qwen/qwen3-8b"
        assert dom_by_id["vendor/overpriced-small"].cost_premium_pct == pytest.approx(2300.0)
        assert dom_by_id["deepseek/deepseek-r1"].dominated_by == "meta-llama/llama-3.3-70b-instruct"

    def test_openrouter_open_weight_3d_pareto_frontier_excludes_closed_and_unknown_params(self) -> None:
        payload = _sample_openrouter_payload()
        # Add an open-weight model with unknown parameter count (must be quarantined)
        payload["data"].append(
            {
                "id": "allenai/olmo-mystery",
                "name": "OLMo Mystery",
                "context_length": 65536,
                "is_open_weight": True,
                "pricing": {"prompt": "0.0000002", "completion": "0.0000004"},
            }
        )
        models, receipt = parse_openrouter_payload_with_receipt(
            payload, fetched_at_utc=_iso(BASE_NOW), now_utc=BASE_NOW
        )
        res = detect_openrouter_pareto_frontier(
            models, receipt=receipt, open_weight_only=True, now_utc=BASE_NOW
        )
        assert res.verdict == AuditVerdict.VERIFIED
        frontier_ids = [p.item_id for p in res.frontier]
        # In 3D open-weight (min cost, max context, max params):
        # deepseek-r1 (671B) is NO LONGER dominated by llama-3.3-70b (70B)!
        # Closed Gemini 2.5 Pro is excluded from open-weight cohort.
        assert frontier_ids == [
            "qwen/qwen3-8b",
            "meta-llama/llama-3.3-70b-instruct",
            "deepseek/deepseek-r1",
        ]
        assert "google/gemini-2.5-pro" not in frontier_ids
        q_codes = {q.item_id: q.reason_code for q in res.quarantined}
        assert q_codes["allenai/olmo-mystery"] == "UNKNOWN_MODEL_PARAMS"


# =============================================================================
# SECTION 3: FRAUNHOFER ENERGY-CHARTS CONNECTOR & NEGATIVE CONTROLS (7 tests)
# =============================================================================


class TestEnergyChartsParetoAndGuards:
    def test_energy_charts_valid_quarter_hourly_and_negative_epex_price_allowed(self) -> None:
        # Legitimate European solar-surplus negative spot price (-25.5 EUR/MWh)
        start_dt = BASE_NOW - timedelta(hours=2)
        prices = [120.0, 95.0, -25.5, 40.0, 180.0, 210.0, 150.0, 110.0, 85.0, 75.0, 90.0, 130.0]
        payload = _make_energy_payload(start_dt=start_dt, prices=prices, step_seconds=900)
        raw_bytes = json.dumps(payload).encode("utf-8")

        points, quote, receipt = parse_energy_charts_payload(
            payload,
            bidding_zone="DE-LU",
            raw_bytes=raw_bytes,
            fetched_at_utc=_iso(BASE_NOW),
            now_utc=BASE_NOW,
        )
        assert receipt.guard_status == FeedGuardStatus.VERIFIED
        assert receipt.raw_body_sha256 == sha256_bytes(raw_bytes)
        assert len(points) == len(prices)
        assert quote is not None
        assert quote.bidding_zone == "DE-LU"
        assert quote.resolution_minutes == 15
        assert quote.min_price_eur_per_mwh == pytest.approx(-25.5)
        assert quote.max_price_eur_per_mwh == pytest.approx(210.0)
        assert quote.peak_to_offpeak_spread_eur_per_mwh == pytest.approx(235.5)

    def test_energy_charts_rejects_mismatched_lengths_empty_and_non_monotonic_timestamps(self) -> None:
        base_ts = int(BASE_NOW.timestamp())
        bad_payloads = [
            {"unix_seconds": [base_ts, base_ts + 900], "price": [100.0], "unit": "EUR / MWh"},
            {"unix_seconds": [], "price": [], "unit": "EUR / MWh"},
            {"unix_seconds": [base_ts, base_ts], "price": [100.0, 110.0], "unit": "EUR / MWh"},
            {"unix_seconds": [base_ts + 900, base_ts], "price": [100.0, 110.0], "unit": "EUR / MWh"},
            {"unix_seconds": [True, base_ts + 900], "price": [100.0, 110.0], "unit": "EUR / MWh"},
            ["not-a-dict"],
        ]
        for bad in bad_payloads:
            points, quote, receipt = parse_energy_charts_payload(
                bad, bidding_zone="DE-LU", fetched_at_utc=_iso(BASE_NOW), now_utc=BASE_NOW
            )
            assert points == []
            assert quote is None
            assert receipt.malformed is True
            assert receipt.guard_status == FeedGuardStatus.MALFORMED_FEED

    def test_energy_charts_rejects_deprecated_wrong_unit_nan_and_out_of_bounds_prices(self) -> None:
        start_dt = BASE_NOW - timedelta(hours=1)
        bad_cases = [
            _make_energy_payload(start_dt=start_dt, prices=[100.0, 110.0, 120.0, 130.0], deprecated=True),
            _make_energy_payload(start_dt=start_dt, prices=[100.0, 110.0, 120.0, 130.0], unit="USD / kWh"),
            _make_energy_payload(start_dt=start_dt, prices=[100.0, float("nan"), 120.0, 130.0]),
            _make_energy_payload(start_dt=start_dt, prices=[100.0, float("inf"), 120.0, 130.0]),
            _make_energy_payload(start_dt=start_dt, prices=[100.0, 99999.0, 120.0, 130.0]),
            _make_energy_payload(start_dt=start_dt, prices=[100.0, -900.0, 120.0, 130.0]),
            _make_energy_payload(start_dt=start_dt, prices=[None, None, 120.0, 130.0]),  # 50% nulls > 25%
        ]
        for bad in bad_cases:
            points, quote, receipt = parse_energy_charts_payload(
                bad, bidding_zone="FR", fetched_at_utc=_iso(BASE_NOW), now_utc=BASE_NOW
            )
            assert points == []
            assert quote is None
            assert receipt.malformed is True
            assert receipt.guard_status == FeedGuardStatus.MALFORMED_FEED

    def test_energy_charts_rejects_expired_schedule_and_future_schedule_skew(self) -> None:
        # Expired schedule: final slot ended 6 hours before BASE_NOW (even though fetched_at_utc is fresh!)
        expired_payload = _make_energy_payload(
            start_dt=BASE_NOW - timedelta(hours=10),
            prices=[100.0, 105.0, 110.0, 115.0],
            step_seconds=3600,
        )
        pts_exp, q_exp, rec_exp = parse_energy_charts_payload(
            expired_payload,
            bidding_zone="DE-LU",
            fetched_at_utc=_iso(BASE_NOW),
            now_utc=BASE_NOW,
            max_schedule_staleness_seconds=7200,
        )
        assert pts_exp == [] and q_exp is None
        assert rec_exp.stale is True
        assert rec_exp.guard_status == FeedGuardStatus.STALE_FEED

        # Wildly future schedule starting 5 days ahead
        future_payload = _make_energy_payload(
            start_dt=BASE_NOW + timedelta(days=5),
            prices=[100.0, 105.0, 110.0, 115.0],
            step_seconds=3600,
        )
        pts_fut, q_fut, rec_fut = parse_energy_charts_payload(
            future_payload,
            bidding_zone="DE-LU",
            fetched_at_utc=_iso(BASE_NOW),
            now_utc=BASE_NOW,
        )
        assert pts_fut == [] and q_fut is None
        assert rec_fut.stale is True
        assert rec_fut.guard_status == FeedGuardStatus.FUTURE_CLOCK_SKEW

    def test_energy_charts_pareto_frontier_multi_zone_dominance_and_partial_bad_zone_quarantine(
        self,
    ) -> None:
        start_dt = BASE_NOW - timedelta(hours=2)
        zone_curves = {
            # NL: lowest off-peak floor (166.81), moderate mean/std -> PARETO OPTIMAL
            "NL": [166.81, 210.0, 320.0, 480.0, 685.25, 420.0, 290.0, 210.0, 195.0, 180.0],
            # NO2: lowest mean & lowest volatility -> PARETO OPTIMAL
            "NO2": [182.79, 195.0, 210.0, 230.0, 259.09, 240.0, 225.0, 210.0, 200.0, 190.0],
            # DE-LU: higher mean, higher min, higher std than NO2 -> DOMINATED by NO2!
            "DE-LU": [186.51, 250.0, 380.0, 560.0, 720.44, 510.0, 390.0, 280.0, 240.0, 210.0],
            # FR: higher mean, higher min, higher std than NO2 -> DOMINATED by NO2!
            "FR": [206.92, 260.0, 350.0, 490.0, 628.35, 460.0, 370.0, 295.0, 255.0, 230.0],
        }
        quotes = []
        receipts = []
        for bzn, series in zone_curves.items():
            _, q, rec = parse_energy_charts_payload(
                _make_energy_payload(start_dt=start_dt, prices=series, step_seconds=1800),
                bidding_zone=bzn,
                fetched_at_utc=_iso(BASE_NOW),
                now_utc=BASE_NOW,
            )
            assert q is not None
            quotes.append(q)
            receipts.append(rec)

        # Add a 5th poisoned/stale zone receipt (ES) that MUST be quarantined without breaking NL/NO2
        _, _, bad_es_rec = parse_energy_charts_payload(
            _make_energy_payload(start_dt=BASE_NOW - timedelta(days=2), prices=[50.0, 50.0], step_seconds=3600),
            bidding_zone="ES",
            fetched_at_utc=_iso(BASE_NOW),
            now_utc=BASE_NOW,
        )
        receipts.append(bad_es_rec)

        res = detect_energy_charts_pareto_frontier(quotes, receipts=receipts, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.VERIFIED
        assert {p.item_id for p in res.frontier} == {"NL", "NO2"}
        assert res.dominated_count == 2
        dom_ids = {d.item_id: d.dominated_by for d in res.top_dominated}
        assert dom_ids == {"DE-LU": "NO2", "FR": "NO2"}
        assert any(q.item_id == "ES" and q.reason_code == "STALE_FEED" for q in res.quarantined)

    def test_energy_charts_pareto_quarantines_quote_receipt_hash_mismatch_and_expired_quote_bypass(
        self,
    ) -> None:
        start_dt = BASE_NOW - timedelta(hours=1)
        _, q_good, rec_good = parse_energy_charts_payload(
            _make_energy_payload(start_dt=start_dt, prices=[150.0, 160.0, 170.0, 180.0], step_seconds=1800),
            bidding_zone="DE-LU",
            fetched_at_utc=_iso(BASE_NOW),
            now_utc=BASE_NOW,
        )
        assert q_good is not None

        # Tamper 1: Quote raw_body_sha256 does not match receipt SHA-256
        q_hash_tamper = q_good.model_copy(update={"raw_body_sha256": "f" * 64})
        res_tamper = detect_energy_charts_pareto_frontier(
            [q_hash_tamper], receipts=[rec_good], now_utc=BASE_NOW
        )
        assert res_tamper.verdict == AuditVerdict.QUARANTINED
        assert any(q.reason_code == "RECEIPT_HASH_MISMATCH" for q in res_tamper.quarantined)

        # Tamper 2: Expired schedule window_end_utc wrapped inside a fresh receipt
        q_expired_bypass = q_good.model_copy(
            update={"window_end_utc": _iso(BASE_NOW - timedelta(hours=8))}
        )
        res_exp = detect_energy_charts_pareto_frontier(
            [q_expired_bypass], receipts=[rec_good], now_utc=BASE_NOW
        )
        assert res_exp.verdict == AuditVerdict.QUARANTINED
        assert any(q.reason_code == "STALE_SCHEDULE" for q in res_exp.quarantined)

    @pytest.mark.asyncio
    async def test_energy_charts_async_fetch_handles_429_and_mixed_zones_via_mock_transport(self) -> None:
        now_real = datetime.now(timezone.utc)
        start_dt = now_real - timedelta(hours=1)
        valid_body = json.dumps(
            _make_energy_payload(start_dt=start_dt, prices=[180.0, 190.0, 200.0, 210.0], step_seconds=1800)
        ).encode("utf-8")

        def _handler(request: httpx.Request) -> httpx.Response:
            bzn = request.url.params.get("bzn")
            if bzn == "DE-LU":
                return httpx.Response(200, content=valid_body, headers={"Content-Type": "application/json"})
            return httpx.Response(429, content=b"Too Many Requests", headers={"Content-Type": "text/plain"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            quotes, receipts = await fetch_energy_charts_zones_with_receipts(
                client,
                bidding_zones=("DE-LU", "AT"),
                now_utc=now_real,
                inter_request_delay_seconds=0.0,
                retries=0,
            )

        assert len(quotes) == 1
        assert quotes[0].bidding_zone == "DE-LU"
        assert len(receipts) == 2
        by_name = {r.feed_name: r for r in receipts}
        assert by_name["energy_charts:DE-LU"].guard_status == FeedGuardStatus.VERIFIED
        assert by_name["energy_charts:DE-LU"].raw_body_sha256 == sha256_bytes(valid_body)
        assert by_name["energy_charts:AT"].guard_status == FeedGuardStatus.HTTP_ERROR
        assert by_name["energy_charts:AT"].http_status == 429


# =============================================================================
# SECTION 4: PARETO MATH, UNIFIED CROSS-FEED GUARD & FASTAPI ROUTE (7 tests)
# =============================================================================


class TestUnifiedParetoAndFastApi:
    def test_pareto_math_antisymmetry_tie_preservation_and_nan_quarantine(self) -> None:
        specs = [
            ParetoObjectiveSpec(name="cost", direction="min"),
            ParetoObjectiveSpec(name="quality", direction="max"),
        ]
        cands = [
            ParetoCandidate(item_id="tie-b", label="Tie B", objectives={"cost": 1.0, "quality": 100.0}),
            ParetoCandidate(item_id="tie-a", label="Tie A", objectives={"cost": 1.0, "quality": 100.0}),
            ParetoCandidate(item_id="tie-a", label="Duplicate Tie A", objectives={"cost": 0.5, "quality": 200.0}),
            ParetoCandidate(item_id="dominated", label="Dominated", objectives={"cost": 1.5, "quality": 90.0}),
            ParetoCandidate(item_id="nan-bad", label="NaN Cost", objectives={"cost": float("nan"), "quality": 500.0}),
            ParetoCandidate(item_id="inf-bad", label="Inf Quality", objectives={"cost": 0.1, "quality": float("inf")}),
        ]
        frontier, dominated, quarantined = compute_pareto_frontier(cands, specs, primary_cost_key="cost")
        # Identical optimal points BOTH stay on frontier sorted deterministically by item_id
        assert [p.item_id for p in frontier] == ["tie-a", "tie-b"]
        assert [d.item_id for d in dominated] == ["dominated"]
        assert dominated[0].dominated_by == "tie-a"
        assert dominated[0].cost_premium_pct == pytest.approx(50.0)
        q_codes = {(q.item_id, q.reason_code) for q in quarantined}
        assert ("tie-a", "DUPLICATE_ITEM_ID") in q_codes
        assert ("nan-bad", "NON_FINITE_OBJECTIVE") in q_codes
        assert ("inf-bad", "NON_FINITE_OBJECTIVE") in q_codes

    def test_unified_public_pricing_pareto_verified_happy_path(self) -> None:
        or_models, or_rec = parse_openrouter_payload_with_receipt(
            _sample_openrouter_payload(), fetched_at_utc=_iso(BASE_NOW), now_utc=BASE_NOW
        )
        start_dt = BASE_NOW - timedelta(hours=1)
        _, q_nl, rec_nl = parse_energy_charts_payload(
            _make_energy_payload(start_dt=start_dt, prices=[165.0, 220.0, 410.0, 250.0], step_seconds=1800),
            bidding_zone="NL",
            fetched_at_utc=_iso(BASE_NOW - timedelta(seconds=5)),
            now_utc=BASE_NOW,
        )
        _, q_no2, rec_no2 = parse_energy_charts_payload(
            _make_energy_payload(start_dt=start_dt, prices=[185.0, 195.0, 210.0, 200.0], step_seconds=1800),
            bidding_zone="NO2",
            fetched_at_utc=_iso(BASE_NOW - timedelta(seconds=2)),
            now_utc=BASE_NOW,
        )
        assert q_nl is not None and q_no2 is not None

        report = evaluate_public_pricing_pareto(
            llm_models=or_models,
            openrouter_receipt=or_rec,
            energy_quotes=[q_nl, q_no2],
            energy_receipts=[rec_nl, rec_no2],
            now_utc=BASE_NOW,
        )
        assert report.verdict == AuditVerdict.VERIFIED
        assert report.guard_violations == []
        assert report.cross_feed_skew_seconds == pytest.approx(5.0)
        assert len(report.combined_receipts_sha256) == 64
        assert len(report.frontier_sha256) == 64
        assert len(report.openrouter_frontier.frontier) == 3
        assert len(report.openrouter_open_weight_frontier.frontier) == 3
        assert {p.item_id for p in report.energy_charts_frontier.frontier} == {"NL", "NO2"}

    def test_unified_public_pricing_pareto_blocks_cross_feed_clock_skew(self) -> None:
        # Both feeds individually fresh (<900s), but fetched 300s apart (> 120s cross-feed skew ceiling!)
        or_models, or_rec = parse_openrouter_payload_with_receipt(
            _sample_openrouter_payload(),
            fetched_at_utc=_iso(BASE_NOW - timedelta(seconds=300)),
            now_utc=BASE_NOW,
            max_receipt_age_seconds=900,
        )
        _, q_no2, rec_no2 = parse_energy_charts_payload(
            _make_energy_payload(start_dt=BASE_NOW - timedelta(hours=1), prices=[185.0, 195.0, 205.0, 210.0], step_seconds=1800),
            bidding_zone="NO2",
            fetched_at_utc=_iso(BASE_NOW),
            now_utc=BASE_NOW,
            max_receipt_age_seconds=900,
        )
        assert q_no2 is not None
        report = evaluate_public_pricing_pareto(
            llm_models=or_models,
            openrouter_receipt=or_rec,
            energy_quotes=[q_no2],
            energy_receipts=[rec_no2],
            max_feed_age_seconds=900,
            max_cross_feed_skew_seconds=120,
            now_utc=BASE_NOW,
        )
        assert report.verdict == AuditVerdict.QUARANTINED
        assert report.cross_feed_skew_seconds == pytest.approx(300.0)
        assert any(v.startswith("CROSS_FEED_CLOCK_SKEW:") for v in report.guard_violations)

    def test_unified_public_pricing_pareto_fails_closed_when_either_feed_stale_or_malformed(self) -> None:
        start_dt = BASE_NOW - timedelta(hours=1)
        or_models_ok, or_rec_ok = parse_openrouter_payload_with_receipt(
            _sample_openrouter_payload(), fetched_at_utc=_iso(BASE_NOW), now_utc=BASE_NOW
        )
        _, q_no2_ok, rec_no2_ok = parse_energy_charts_payload(
            _make_energy_payload(start_dt=start_dt, prices=[185.0, 195.0, 205.0, 210.0], step_seconds=1800),
            bidding_zone="NO2",
            fetched_at_utc=_iso(BASE_NOW),
            now_utc=BASE_NOW,
        )
        assert q_no2_ok is not None

        # Case A: OpenRouter stale, Energy-Charts fresh -> overall QUARANTINED
        or_models_stale, or_rec_stale = parse_openrouter_payload_with_receipt(
            _sample_openrouter_payload(),
            fetched_at_utc=_iso(BASE_NOW - timedelta(hours=2)),
            now_utc=BASE_NOW,
        )
        rep_a = evaluate_public_pricing_pareto(
            llm_models=or_models_stale,
            openrouter_receipt=or_rec_stale,
            energy_quotes=[q_no2_ok],
            energy_receipts=[rec_no2_ok],
            now_utc=BASE_NOW,
        )
        assert rep_a.verdict == AuditVerdict.QUARANTINED
        assert "OPENROUTER_GUARD_FAILED:STALE_FEED" in rep_a.guard_violations

        # Case B: OpenRouter fresh, Energy-Charts malformed -> overall QUARANTINED
        _, _, rec_bad = parse_energy_charts_payload(
            {"unit": "BAD_UNIT", "unix_seconds": [], "price": []},
            bidding_zone="DE-LU",
            fetched_at_utc=_iso(BASE_NOW),
            now_utc=BASE_NOW,
        )
        rep_b = evaluate_public_pricing_pareto(
            llm_models=or_models_ok,
            openrouter_receipt=or_rec_ok,
            energy_quotes=[],
            energy_receipts=[rec_bad],
            now_utc=BASE_NOW,
        )
        assert rep_b.verdict == AuditVerdict.QUARANTINED
        assert "ENERGY_CHARTS_GUARD_FAILED:MALFORMED_FEED" in rep_b.guard_violations

    def test_openrouter_pareto_quarantines_stale_individual_quotes_despite_fresh_receipt(self) -> None:
        fresh_receipt = LiveFeedReceipt(
            feed_name="openrouter_models",
            source_url=OPENROUTER_MODELS_URL,
            http_status=200,
            raw_bytes_len=256,
            raw_body_sha256="c" * 64,
            canonical_json_sha256="d" * 64,
            fetched_at_utc=_iso(BASE_NOW),
            guard_status=FeedGuardStatus.VERIFIED,
        )
        stale_quote = LLMModelQuote(
            provider="openrouter",
            model_id="qwen/qwen3-8b",
            name="Qwen 3 8B",
            prompt_usd_per_1m=0.10,
            completion_usd_per_1m=0.20,
            context_length=32768,
            is_open_weight=True,
            param_billions_est=8.0,
            captured_at_utc=_iso(BASE_NOW - timedelta(hours=3)),
        )
        res = detect_openrouter_pareto_frontier(
            [stale_quote], receipt=fresh_receipt, max_feed_age_seconds=900, now_utc=BASE_NOW
        )
        assert res.verdict == AuditVerdict.QUARANTINED
        assert res.guard_status == FeedGuardStatus.STALE_FEED
        assert res.frontier == []
        assert any(q.reason_code == "STALE_QUOTE" for q in res.quarantined)

    @pytest.mark.asyncio
    async def test_fastapi_pareto_openrouter_endpoint_verified_and_stale_fail_closed(
        self, tmp_path: Path
    ) -> None:
        db = tmp_path / "pareto_api.sqlite3"
        cfg = AppConfig(db_path=db)
        app = create_app(cfg)
        transport = httpx.ASGITransport(app=app)

        # 1. Empty ledger -> fail-closed QUARANTINED (no 500 error)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_empty = await client.get("/api/v1/pareto/openrouter")
            assert r_empty.status_code == 200
            body_empty = r_empty.json()
            assert body_empty["pareto"]["verdict"] == "QUARANTINED"
            assert body_empty["pareto"]["guard_status"] == "MALFORMED_FEED"

        # 2. Seed fresh snapshot in SQLite WAL ledger
        now_real = datetime.now(timezone.utc)
        models, _ = parse_openrouter_payload_with_receipt(
            _sample_openrouter_payload(), fetched_at_utc=_iso(now_real), now_utc=now_real
        )
        ledger = SnapshotLedger(db)
        run = ledger.record_snapshot(
            started_at_utc=_iso(now_real),
            prediction_markets=[],
            orderbooks=[],
            llm_models=models,
            gpu_offers=[],
            macro_fx_rates=[],
            digital_asset_quotes=[],
            rdap_domains=[],
            spreads=[],
        )

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_ok = await client.get("/api/v1/pareto/openrouter?max_age_seconds=3600")
            assert r_ok.status_code == 200
            body_ok = r_ok.json()
            assert body_ok["snapshot_sha256"] == run.snapshot_sha256
            assert body_ok["pareto"]["verdict"] == "VERIFIED"
            frontier_ids = [p["item_id"] for p in body_ok["pareto"]["frontier"]]
            assert "meta-llama/llama-3.3-70b-instruct:free" not in frontier_ids
            assert frontier_ids == [
                "qwen/qwen3-8b",
                "meta-llama/llama-3.3-70b-instruct",
                "google/gemini-2.5-pro",
            ]

            # Open-weight mode exposes 3D frontier including deepseek-r1
            r_ow = await client.get("/api/v1/pareto/openrouter?open_weight_only=true&max_age_seconds=3600")
            assert r_ow.status_code == 200
            assert "deepseek/deepseek-r1" in [p["item_id"] for p in r_ow.json()["pareto"]["frontier"]]

        # 3. Backdate run completed_at_utc inside SQLite -> endpoint fails closed STALE_FEED!
        import sqlite3

        old_iso = _iso(now_real - timedelta(hours=4))
        with sqlite3.connect(str(db)) as conn:
            conn.execute("UPDATE poll_runs SET completed_at_utc = ? WHERE run_id = ?", (old_iso, run.run_id))
            conn.commit()

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_stale = await client.get("/api/v1/pareto/openrouter?max_age_seconds=600")
            assert r_stale.status_code == 200
            assert r_stale.json()["pareto"]["verdict"] == "QUARANTINED"
            assert r_stale.json()["pareto"]["guard_status"] == "STALE_FEED"

    def test_pareto_frontier_never_admits_non_positive_or_non_finite_ratio(self) -> None:
        models, receipt = parse_openrouter_payload_with_receipt(
            _sample_openrouter_payload(), fetched_at_utc=_iso(BASE_NOW), now_utc=BASE_NOW
        )
        for bad_ratio in (0.0, -1.0, float("nan"), float("inf")):
            res = detect_openrouter_pareto_frontier(
                models,
                receipt=receipt,
                prompt_to_completion_ratio=bad_ratio,
                now_utc=BASE_NOW,
            )
            assert res.verdict == AuditVerdict.QUARANTINED
            assert res.guard_status == FeedGuardStatus.MALFORMED_FEED
            assert res.frontier == []
