"""Core deterministic tests for SQLite WAL Ledger, Quant Engines, Backtester & FastAPI server."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.engine.backtester import compute_spread_decay_backtest, export_backtest_csv
from arbitrage_anyprice.engine.compute_arb import evaluate_gpu_vs_llm_compute_arb
from arbitrage_anyprice.engine.resolution_auditor import audit_resolution_equivalence
from arbitrage_anyprice.engine.slippage_carry import (
    evaluate_cross_venue_prediction_spread,
    kalshi_taker_fee_usd,
)
from arbitrage_anyprice.models import (
    AuditVerdict,
    CurrencyType,
    GPUOffer,
    LLMModelQuote,
    OrderBookLevel,
    OrderBookSnapshot,
    PredictionMarket,
)
from arbitrage_anyprice.server.app import create_app
from arbitrage_anyprice.storage.ledger import SnapshotLedger


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def test_sqlite_wal_ledger_and_hash_chain(tmp_path: Path) -> None:
    db = tmp_path / "ledger.sqlite3"
    ledger = SnapshotLedger(db)
    pragmas = ledger.get_pragmas()
    assert pragmas["journal_mode"] == "wal"
    assert pragmas["foreign_keys"] == 1

    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    pm = PredictionMarket(
        venue="polymarket",
        market_id="pm-1",
        question="Will FOMC cut rates by 25bps?",
        rules_text="Resolves YES if the official Federal Reserve FOMC statement cuts target upper bound by 25bps.",
        resolution_source="Federal Reserve FOMC",
        close_time_utc=_iso(now + timedelta(days=10)),
        currency_type=CurrencyType.USDC,
        yes_bid=0.45,
        yes_ask=0.46,
        mid_price=0.455,
        captured_at_utc=_iso(now),
    )
    run1 = ledger.record_snapshot(
        started_at_utc=_iso(now),
        prediction_markets=[pm],
        orderbooks=[],
        llm_models=[],
        gpu_offers=[],
        macro_fx_rates=[],
        digital_asset_quotes=[],
        rdap_domains=[],
        spreads=[],
    )
    run2 = ledger.record_snapshot(
        started_at_utc=_iso(now + timedelta(minutes=5)),
        prediction_markets=[pm],
        orderbooks=[],
        llm_models=[],
        gpu_offers=[],
        macro_fx_rates=[],
        digital_asset_quotes=[],
        rdap_domains=[],
        spreads=[],
    )

    assert run2.prev_sha256 == run1.snapshot_sha256
    assert run2.snapshot_sha256 != run1.snapshot_sha256
    chain = ledger.verify_hash_chain()
    assert chain["chain_valid"] is True
    assert chain["total_runs"] == 2
    assert chain["head_sha256"] == run2.snapshot_sha256


def test_kalshi_quadratic_fee_formula() -> None:
    # At p=0.50, N=100: 0.07 * 100 * 0.25 = 1.75
    assert kalshi_taker_fee_usd(100, 0.50) == 1.75
    # At p=0.50, N=1: 0.07 * 1 * 0.25 = 0.0175 -> ceil to $0.02
    assert kalshi_taker_fee_usd(1, 0.50) == 0.02


def test_resolution_auditor_accepts_equivalent_and_blocks_divergence() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    close_utc = _iso(now + timedelta(days=15))
    base_rules = (
        "Resolves YES if the official Federal Reserve FOMC statement announces a target range upper bound "
        "at or below 4.25% before 2026-12-19 23:59 UTC. If postponed, resolves NO."
    )
    ma = PredictionMarket(
        venue="polymarket",
        market_id="poly-fed",
        question="Will the Federal Reserve cut rates at the December FOMC meeting?",
        rules_text=base_rules,
        resolution_source="Federal Reserve FOMC",
        close_time_utc=close_utc,
        currency_type=CurrencyType.USDC,
        captured_at_utc=_iso(now),
    )
    mb = PredictionMarket(
        venue="kalshi",
        market_id="KXFED-DEC",
        question="Will the Federal Reserve cut rates at the December FOMC meeting?",
        rules_text=base_rules,
        resolution_source="Federal Reserve FOMC",
        close_time_utc=close_utc,
        currency_type=CurrencyType.USD,
        captured_at_utc=_iso(now),
    )
    ok = audit_resolution_equivalence(ma, mb, now_utc=now)
    assert ok.equivalent is True
    assert ok.verdict == AuditVerdict.VERIFIED

    # Divergent timezone (5h gap) must be quarantined
    mb_est = mb.model_copy(update={"close_time_utc": _iso(now + timedelta(days=15, hours=5))})
    bad = audit_resolution_equivalence(ma, mb_est, now_utc=now)
    assert bad.equivalent is False
    assert bad.verdict == AuditVerdict.QUARANTINED
    assert "CUTOFF_TIMEZONE_MISMATCH" in bad.trap_codes


def test_slippage_and_fred_carry_engine_verified_and_negative_carry_reject() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    rules = "Resolves YES if official FOMC Federal Reserve statement announces upper bound <= 4.00% before 23:59 UTC."
    ma = PredictionMarket(
        venue="polymarket",
        market_id="poly-1",
        question="Will Fed cut rates?",
        rules_text=rules,
        resolution_source="Federal Reserve FOMC",
        close_time_utc=_iso(now + timedelta(days=10)),
        currency_type=CurrencyType.USDC,
        mid_price=0.44,
        captured_at_utc=_iso(now),
    )
    mb = PredictionMarket(
        venue="kalshi",
        market_id="kalshi-1",
        question="Will Fed cut rates?",
        rules_text=rules,
        resolution_source="Federal Reserve FOMC",
        close_time_utc=_iso(now + timedelta(days=10)),
        currency_type=CurrencyType.USD,
        mid_price=0.56,
        captured_at_utc=_iso(now),
    )
    ob_a = OrderBookSnapshot(
        venue="polymarket",
        market_id="poly-1",
        token_side="YES",
        bids=[OrderBookLevel(price=0.42, size=1000)],
        asks=[OrderBookLevel(price=0.44, size=1000)],
        captured_at_utc=_iso(now),
    )
    ob_b = OrderBookSnapshot(
        venue="kalshi",
        market_id="kalshi-1",
        token_side="YES",
        bids=[OrderBookLevel(price=0.56, size=1000)],  # => NO ask = 0.44
        asks=[OrderBookLevel(price=0.58, size=1000)],
        captured_at_utc=_iso(now),
    )
    # Combined cost = 0.44 + 0.44 = 0.88 -> ~13.6% gross edge, easily clears fees + 10d DFF carry
    ev = evaluate_cross_venue_prediction_spread(
        market_a=ma,
        book_a_yes=ob_a,
        market_b=mb,
        book_b_yes=ob_b,
        target_notional_usd=200.0,
        risk_free_rate_annual=0.0433,
        now_utc=now,
    )
    assert ev.audit_status == AuditVerdict.VERIFIED
    assert ev.net_edge_pct > 5.0

    # Long 420-day lockup with tiny 3% gross edge fails FRED DFF carry
    long_close = _iso(now + timedelta(days=420))
    ma_long = ma.model_copy(update={"close_time_utc": long_close})
    mb_long = mb.model_copy(update={"close_time_utc": long_close})
    ob_a_tight = ob_a.model_copy(update={"asks": [OrderBookLevel(price=0.48, size=1000)]})
    ob_b_tight = ob_b.model_copy(update={"bids": [OrderBookLevel(price=0.51, size=1000)]})  # NO ask = 0.49 => sum 0.97
    ev_neg = evaluate_cross_venue_prediction_spread(
        market_a=ma_long,
        book_a_yes=ob_a_tight,
        market_b=mb_long,
        book_b_yes=ob_b_tight,
        target_notional_usd=200.0,
        risk_free_rate_annual=0.045,
        now_utc=now,
    )
    assert ev_neg.audit_status == AuditVerdict.QUARANTINED


def test_compute_arb_vram_oom_and_valid_hosting() -> None:
    llama70b = LLMModelQuote(
        provider="openrouter",
        model_id="meta-llama/llama-3.3-70b-instruct",
        name="Llama 3.3 70B Instruct",
        prompt_usd_per_1m=0.80,
        completion_usd_per_1m=1.60,
        is_open_weight=True,
        canonical_family="llama",
        param_billions_est=70.0,
    )
    rtx4090 = GPUOffer(
        provider="vastai",
        offer_id="v-4090",
        gpu_name="RTX 4090",
        gpu_normalized="RTX_4090",
        num_gpus=1,
        vram_gb_total=24.0,
        usd_per_hour=0.35,
        reliability=0.99,
        inet_down_mbps=500.0,
        verified=True,
    )
    oom = evaluate_gpu_vs_llm_compute_arb(gpu=rtx4090, model=llama70b, quantization="fp16")
    assert oom.audit_status == AuditVerdict.QUARANTINED
    assert oom.trap_category == "VRAM_OOM"

    h100 = GPUOffer(
        provider="vastai",
        offer_id="v-h100",
        gpu_name="H100 SXM",
        gpu_normalized="H100_SXM",
        num_gpus=1,
        vram_gb_total=80.0,
        usd_per_hour=1.40,
        reliability=0.995,
        inet_down_mbps=1000.0,
        verified=True,
        interconnect="sxm",
    )
    ok = evaluate_gpu_vs_llm_compute_arb(gpu=h100, model=llama70b, quantization="int4", utilization=0.40)
    assert ok.audit_status == AuditVerdict.ADVISORY_COMPUTE
    assert ok.net_edge_pct > 0.0


@pytest.mark.asyncio
async def test_fastapi_server_mcp_x402_and_creem_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib
    import hmac
    import json

    from arbitrage_anyprice.server.billing import BASE_USDC_CONTRACT, ERC20_TRANSFER_TOPIC

    db = tmp_path / "server.sqlite3"
    cfg = AppConfig(db_path=db)

    # Clear credentials first -> verify fail-closed 503 behavior
    monkeypatch.delenv("X402_PAY_TO_ADDRESS", raising=False)
    monkeypatch.delenv("CREEM_API_KEY", raising=False)
    monkeypatch.delenv("CREEM_WEBHOOK_SECRET", raising=False)

    app = create_app(cfg)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        h = await client.get("/health")
        assert h.status_code == 200
        assert h.json()["pragmas"]["journal_mode"] == "wal"

        # Billing plans reflect pending credentials honestly
        plans = await client.get("/api/v1/billing/plans")
        assert plans.status_code == 200
        assert len(plans.json()["plans"]) == 4
        assert plans.json()["settlement_readiness"]["x402_pay_to_configured"] is False

        # Unconfigured Creem webhook fails closed 503
        wh_503 = await client.post("/api/v1/billing/creem/webhook", content=b'{"id":"evt-1"}')
        assert wh_503.status_code == 503

        # Unauthenticated x402 returns HTTP 402 manifest
        x402_402 = await client.get("/api/v1/x402/spreads")
        assert x402_402.status_code == 402
        assert x402_402.json()["x402Version"] == 1

        # Unconfigured wallet with X-PAYMENT fails closed 503
        x402_503 = await client.get("/api/v1/x402/spreads", headers={"X-PAYMENT": "0x" + "11" * 32})
        assert x402_503.status_code == 503

        # Spec-compliant MCP: 6 tools & text content payload
        mcp_list = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert mcp_list.status_code == 200
        assert len(mcp_list.json()["result"]["tools"]) == 6

        mcp_verify = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "verify_ledger_integrity", "arguments": {}}},
        )
        assert mcp_verify.status_code == 200
        content_item = mcp_verify.json()["result"]["content"][0]
        assert content_item["type"] == "text"
        parsed = json.loads(content_item["text"])
        assert parsed["hash_chain"]["chain_valid"] is True

        csv_resp = await client.get("/api/v1/backtest.csv")
        assert csv_resp.status_code == 200
        assert "opportunity_key" in csv_resp.text

    # Test configured Creem HMAC + Base USDC x402 receipt verification & replay lock
    pay_to = "0x1111111111111111111111111111111111111111"
    payer = "0x2222222222222222222222222222222222222222"
    tx_hash = "0x" + "ab" * 32
    monkeypatch.setenv("X402_PAY_TO_ADDRESS", pay_to)
    monkeypatch.setenv("CREEM_API_KEY", "test_key_placeholder")
    monkeypatch.setenv("CREEM_WEBHOOK_SECRET", "test_secret_placeholder")

    async def _fake_rpc_receipt(h_hex: str) -> dict[str, object] | None:
        if h_hex != tx_hash:
            return None
        return {
            "transactionHash": tx_hash,
            "status": "0x1",
            "logs": [
                {
                    "address": BASE_USDC_CONTRACT,
                    "topics": [
                        ERC20_TRANSFER_TOPIC,
                        "0x" + "0" * 24 + payer[2:],
                        "0x" + "0" * 24 + pay_to[2:],
                    ],
                    "data": "0x" + f"{10_000:064x}",
                }
            ],
        }

    app2 = create_app(cfg, x402_receipt_fetcher=_fake_rpc_receipt)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://test") as client:
        ok_resp = await client.get("/api/v1/x402/spreads", headers={"X-PAYMENT": tx_hash})
        assert ok_resp.status_code == 200
        assert ok_resp.json()["payment_receipt"]["code"] == "VERIFIED_BASE_USDC"

        # Replay MUST be rejected
        replay_resp = await client.get("/api/v1/x402/spreads", headers={"X-PAYMENT": tx_hash.upper()})
        assert replay_resp.status_code == 402
        assert replay_resp.json()["error"] == "REPLAY_DETECTED"

        # Creem HMAC valid vs invalid
        raw_evt = b'{"id":"evt-creem-1","eventType":"checkout.completed"}'
        bad_wh = await client.post("/api/v1/billing/creem/webhook", content=raw_evt, headers={"creem-signature": "00" * 32})
        assert bad_wh.status_code == 401
        valid_sig = hmac.new(b"test_secret_placeholder", raw_evt, hashlib.sha256).hexdigest()
        good_wh = await client.post("/api/v1/billing/creem/webhook", content=raw_evt, headers={"creem-signature": valid_sig})
        assert good_wh.status_code == 200
        assert good_wh.json()["status"] == "accepted"

    bt = compute_spread_decay_backtest(SnapshotLedger(db))
    assert bt["total_poll_runs"] == 0
    assert "opportunity_key" in export_backtest_csv(SnapshotLedger(db))


def test_partial_ok_trailing_run_preserves_display_snapshot_and_chain_head(tmp_path: Path) -> None:
    """A trailing partial_ok run must not blank out query_latest_spreads/traps/counts while chain stays anchored on head."""
    from arbitrage_anyprice.models import SpreadEvaluation

    db = tmp_path / "partial_resilience.sqlite3"
    ledger = SnapshotLedger(db)
    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    pm = PredictionMarket(
        venue="polymarket",
        market_id="pm-ok-1",
        question="Will FOMC cut rates by 25bps?",
        rules_text="Resolves YES if the official Federal Reserve FOMC statement cuts target upper bound by 25bps.",
        resolution_source="Federal Reserve FOMC",
        close_time_utc=_iso(now + timedelta(days=10)),
        currency_type=CurrencyType.USDC,
        captured_at_utc=_iso(now),
    )
    spread = SpreadEvaluation(
        arena="compute_gpu_vs_api",
        opportunity_key="vastai:1||openrouter:llama||int4",
        title="Compute Arb: 1x H100 SXM vs Llama 70B",
        venue_a="vastai",
        venue_b="openrouter",
        instrument_a="1x H100 SXM",
        instrument_b="meta-llama/llama-3.3-70b-instruct",
        gross_edge_pct=40.0,
        fee_drag_pct=5.0,
        net_edge_pct=35.0,
        executable_notional_usd=1000.0,
        audit_status=AuditVerdict.ADVISORY_COMPUTE,
        captured_at_utc=_iso(now),
    )
    trap = SpreadEvaluation(
        arena="prediction_cross_venue",
        opportunity_key="polymarket:pm-ok-1||manifold:m1",
        title="Play-money trap",
        venue_a="polymarket",
        venue_b="manifold",
        instrument_a="pm-ok-1",
        instrument_b="m1",
        gross_edge_pct=15.0,
        net_edge_pct=0.0,
        executable_notional_usd=0.0,
        audit_status=AuditVerdict.QUARANTINED,
        quarantine_reasons=["Manifold uses play-money MANA_PLAY."],
        trap_category="PLAY_MONEY_CONFLATION",
        captured_at_utc=_iso(now),
    )

    run_ok = ledger.record_snapshot(
        started_at_utc=_iso(now),
        prediction_markets=[pm],
        orderbooks=[],
        llm_models=[],
        gpu_offers=[],
        macro_fx_rates=[],
        digital_asset_quotes=[],
        rdap_domains=[],
        spreads=[spread, trap],
        errors={},
    )
    run_partial = ledger.record_snapshot(
        started_at_utc=_iso(now + timedelta(minutes=15)),
        prediction_markets=[],
        orderbooks=[],
        llm_models=[],
        gpu_offers=[],
        macro_fx_rates=[],
        digital_asset_quotes=[],
        rdap_domains=[],
        spreads=[],
        errors={"vastai_offers": "TimeoutError: proxy stall"},
    )

    assert run_ok.status == "ok"
    assert run_partial.status == "partial_ok"
    assert ledger.get_latest_run()["run_id"] == run_partial.run_id
    assert ledger.get_latest_ok_run()["run_id"] == run_ok.run_id
    assert ledger.get_run_status_counts() == {"total_runs": 2, "ok_runs": 1, "partial_ok_runs": 1}

    # Default prefer_ok=True preserves complete spreads, traps & venue counts
    assert len(ledger.query_latest_spreads()) == 1
    assert len(ledger.query_latest_traps()) == 1
    assert ledger.query_latest_counts_by_venue()["run_id"] == run_ok.run_id
    assert ledger.query_latest_counts_by_venue()["prediction_markets_by_venue"]["polymarket"] == 1

    # Explicit prefer_ok=False inspects raw trailing partial_ok run
    assert ledger.query_latest_spreads(prefer_ok=False) == []
    assert ledger.query_latest_traps(prefer_ok=False) == []

    # Deep hash chain remains valid and strictly anchored on the latest chain head (run_partial)
    chain = ledger.verify_hash_chain()
    assert chain["chain_valid"] is True
    assert chain["total_runs"] == 2
    assert chain["head_sha256"] == run_partial.snapshot_sha256
