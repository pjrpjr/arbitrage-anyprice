"""End-to-end live multi-venue ingestion, quant analysis, and SQLite WAL snapshot persistence."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
import time
from pathlib import Path
from typing import Any

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.connectors.http_client import make_async_client
from arbitrage_anyprice.connectors.hyperscalers import fetch_hyperscaler_gpu_offers
from arbitrage_anyprice.connectors.kalshi import fetch_kalshi_markets, fetch_kalshi_orderbooks
from arbitrage_anyprice.connectors.macro_fx import (
    fetch_digital_asset_quotes,
    fetch_frankfurter_fx,
    fetch_fred_dff_rate,
    fetch_rdap_domains,
)
from arbitrage_anyprice.connectors.manifold import fetch_manifold_markets
from arbitrage_anyprice.connectors.metaculus import fetch_metaculus_questions
from arbitrage_anyprice.connectors.openrouter import fetch_openrouter_models
from arbitrage_anyprice.connectors.polymarket import (
    fetch_polymarket_markets,
    fetch_polymarket_orderbooks,
)
from arbitrage_anyprice.connectors.runpod import fetch_runpod_offers
from arbitrage_anyprice.connectors.vastai import fetch_vastai_offers
from arbitrage_anyprice.engine.compute_arb import scan_live_compute_arbitrage
from arbitrage_anyprice.engine.fx_crypto_arb import evaluate_cross_rail_fx_crypto_spreads
from arbitrage_anyprice.engine.matcher import (
    find_candidate_pairs,
    match_and_evaluate_prediction_markets,
)
from arbitrage_anyprice.models import (
    DigitalAssetQuote,
    GPUOffer,
    LLMModelQuote,
    MacroFXRate,
    OrderBookSnapshot,
    PollRunSummary,
    PredictionMarket,
    RDAPDomainRecord,
    SpreadEvaluation,
    utc_now_iso,
)
from arbitrage_anyprice.storage.ledger import SnapshotLedger


async def run_live_collection_cycle(
    config: AppConfig | None = None,
    ledger: SnapshotLedger | None = None,
) -> PollRunSummary:
    """Execute one complete real-time multi-venue ingestion & quant audit cycle."""
    cfg = config or AppConfig()
    store = ledger or SnapshotLedger(cfg.resolved_db_path())
    started_at = utc_now_iso()
    errors: dict[str, str] = {}

    async def _safe(name: str, fn: Any, default: Any, timeout_s: float = 120.0) -> Any:
        t0 = time.monotonic()
        try:
            async with make_async_client(cfg) as client:
                res = await asyncio.wait_for(fn(client), timeout=timeout_s)
            elapsed = time.monotonic() - t0
            n = len(res) if isinstance(res, list) else (1 if res is not None else 0)
            print(f"[collector] {name}: ok count={n} ({elapsed:.1f}s)", file=sys.stderr, flush=True)
            return res
        except Exception as exc:  # noqa: BLE001
            elapsed = time.monotonic() - t0
            errors[name] = f"{type(exc).__name__}: {exc}"
            print(f"[collector] {name}: ERR {errors[name]} ({elapsed:.1f}s)", file=sys.stderr, flush=True)
            return default

    # Phase 1A: Prediction markets (isolated client per connector prevents pool starvation/cancellation leaks)
    poly_markets, kalshi_markets, manifold_markets, metaculus_markets = await asyncio.gather(
        _safe("polymarket_markets", lambda c: fetch_polymarket_markets(c, cfg), [], timeout_s=150.0),
        _safe("kalshi_markets", lambda c: fetch_kalshi_markets(c, cfg), [], timeout_s=150.0),
        _safe("manifold_markets", lambda c: fetch_manifold_markets(c, cfg), [], timeout_s=90.0),
        _safe("metaculus_markets", lambda c: fetch_metaculus_questions(c, cfg), [], timeout_s=60.0),
    )

    # Phase 1B: AI Compute & LLM Token Markets
    llm_models, vastai_offers, runpod_offers, hyperscaler_offers = await asyncio.gather(
        _safe("openrouter_models", lambda c: fetch_openrouter_models(c), [], timeout_s=120.0),
        _safe("vastai_offers", lambda c: fetch_vastai_offers(c, cfg), [], timeout_s=120.0),
        _safe("runpod_offers", lambda c: fetch_runpod_offers(c), [], timeout_s=90.0),
        _safe("hyperscaler_offers", lambda c: fetch_hyperscaler_gpu_offers(c), [], timeout_s=90.0),
    )

    # Phase 1C: FX, FRED DFF / NY Fed EFFR, Digital Assets, RDAP
    fx_rates, fred_dff, digital_assets, rdap_domains = await asyncio.gather(
        _safe("frankfurter_fx", lambda c: fetch_frankfurter_fx(c), [], timeout_s=60.0),
        _safe("fred_dff", lambda c: fetch_fred_dff_rate(c), None, timeout_s=60.0),
        _safe("digital_assets", lambda c: fetch_digital_asset_quotes(c), [], timeout_s=90.0),
        _safe("rdap_domains", lambda c: fetch_rdap_domains(c, cfg), [], timeout_s=90.0),
    )

    # Phase 2: Prioritize live L2 orderbooks for matched cross-venue pairs + top liquid contracts
    matched_pairs = find_candidate_pairs(poly_markets, kalshi_markets, min_similarity=0.40, max_pairs=15)
    matched_poly_ids = {ma.market_id for ma, _, _ in matched_pairs}
    matched_kalshi_ids = {mb.market_id for _, mb, _ in matched_pairs}
    poly_ob_targets = [m for m in poly_markets if m.market_id in matched_poly_ids] + [
        m for m in poly_markets if m.market_id not in matched_poly_ids
    ]
    kalshi_ob_targets = [m for m in kalshi_markets if m.market_id in matched_kalshi_ids] + [
        m for m in kalshi_markets if m.market_id not in matched_kalshi_ids
    ]

    poly_obs, kalshi_obs = await asyncio.gather(
        _safe(
            "polymarket_orderbooks",
            lambda c: fetch_polymarket_orderbooks(c, poly_ob_targets, limit=12, concurrency=2),
            [],
            timeout_s=90.0,
        ),
        _safe(
            "kalshi_orderbooks",
            lambda c: fetch_kalshi_orderbooks(c, kalshi_ob_targets, limit=12, concurrency=2),
            [],
            timeout_s=90.0,
        ),
    )

    prediction_markets: list[PredictionMarket] = [
        *poly_markets,
        *kalshi_markets,
        *manifold_markets,
        *metaculus_markets,
    ]
    orderbooks: list[OrderBookSnapshot] = [*poly_obs, *kalshi_obs]
    gpu_offers: list[GPUOffer] = [*vastai_offers, *runpod_offers, *hyperscaler_offers]
    macro_fx_rates: list[MacroFXRate] = list(fx_rates)
    if fred_dff is not None:
        macro_fx_rates.append(fred_dff)
        risk_free_annual = fred_dff.rate / 100.0
    else:
        risk_free_annual = cfg.default_risk_free_rate_annual

    # Phase 3: Deterministic Quant Engines (Resolution Firewall + Slippage/Carry + Compute Arb + FX/Crypto)
    spreads: list[SpreadEvaluation] = []
    spreads.extend(
        match_and_evaluate_prediction_markets(
            prediction_markets,
            orderbooks,
            risk_free_rate_annual=risk_free_annual,
            target_notional_usd=cfg.default_notional_usd,
        )
    )
    spreads.extend(scan_live_compute_arbitrage(gpu_offers, llm_models))
    spreads.extend(evaluate_cross_rail_fx_crypto_spreads(digital_assets, macro_fx_rates))

    # Phase 4: Atomic WAL snapshot commit with SHA-256 chain digest
    return store.record_snapshot(
        started_at_utc=started_at,
        prediction_markets=prediction_markets,
        orderbooks=orderbooks,
        llm_models=llm_models,
        gpu_offers=gpu_offers,
        macro_fx_rates=macro_fx_rates,
        digital_asset_quotes=digital_assets,
        rdap_domains=rdap_domains,
        spreads=spreads,
        errors=errors,
    )


def _append_jsonl(log_path: Path, record: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


async def run_continuous_collector(
    config: AppConfig,
    interval_seconds: int = 300,
    max_cycles: int = 0,
    log_file: Path | None = None,
    max_duration_hours: float = 0.0,
) -> None:
    """Resilient unattended continuous snapshot collector (designed for 72h+ uninterrupted operation).

    Handles transient network/proxy errors without crashing, writes structured JSONL audit logs,
    and exits gracefully on SIGTERM / SIGINT.
    """
    ledger = SnapshotLedger(config.resolved_db_path())
    log_path = log_file or (config.project_root / "logs" / "collector.jsonl")
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _handle_signal(signum: int) -> None:
        print(f"[collector] received signal {signum}, shutting down gracefully...", file=sys.stderr, flush=True)
        stop_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _handle_signal, int(sig))
        except (NotImplementedError, RuntimeError):
            pass

    start_monotonic = time.monotonic()
    cycle = 0
    consecutive_failures = 0

    while not stop_event.is_set():
        cycle += 1
        cycle_t0 = time.monotonic()
        try:
            summary = await run_live_collection_cycle(config=config, ledger=ledger)
            consecutive_failures = 0
            entry = {
                "timestamp_utc": utc_now_iso(),
                "cycle": cycle,
                "duration_seconds": round(time.monotonic() - cycle_t0, 2),
                "run_id": summary.run_id,
                "status": summary.status,
                "counts": summary.counts,
                "errors": summary.errors,
                "prev_sha256": summary.prev_sha256,
                "snapshot_sha256": summary.snapshot_sha256,
            }
            _append_jsonl(log_path, entry)
            print(json.dumps(entry, sort_keys=True), flush=True)
        except Exception as exc:  # noqa: BLE001
            consecutive_failures += 1
            err_entry = {
                "timestamp_utc": utc_now_iso(),
                "cycle": cycle,
                "duration_seconds": round(time.monotonic() - cycle_t0, 2),
                "status": "cycle_error",
                "error": f"{type(exc).__name__}: {exc}",
                "consecutive_failures": consecutive_failures,
            }
            _append_jsonl(log_path, err_entry)
            print(json.dumps(err_entry, sort_keys=True), file=sys.stderr, flush=True)

        if max_cycles > 0 and cycle >= max_cycles:
            break
        if max_duration_hours > 0.0 and ((time.monotonic() - start_monotonic) / 3600.0) >= max_duration_hours:
            break

        # Exponential backoff up to interval_seconds on consecutive errors, else normal interval
        sleep_s = (
            min(interval_seconds, 15 * (2 ** min(consecutive_failures - 1, 5)))
            if consecutive_failures > 0
            else interval_seconds
        )
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=max(1.0, float(sleep_s)))
        except TimeoutError:
            pass


def main_cli() -> None:
    parser = argparse.ArgumentParser(description="Arbitrage-AnyPrice live multi-venue collector")
    parser.add_argument("--once", action="store_true", help="Run a single live snapshot ingestion cycle")
    parser.add_argument("--interval", type=int, default=300, help="Polling interval in seconds for continuous mode")
    parser.add_argument("--max-cycles", type=int, default=0, help="Stop after N cycles (0 = infinite)")
    parser.add_argument("--max-hours", type=float, default=0.0, help="Stop after N hours (0 = infinite)")
    parser.add_argument("--log-file", type=str, default=None, help="Override JSONL collector log path")
    parser.add_argument("--db", type=str, default=None, help="Override SQLite WAL ledger path")
    args = parser.parse_args()

    cfg = AppConfig(db_path=Path(args.db) if args.db else None)
    if args.once:
        summary = asyncio.run(run_live_collection_cycle(config=cfg))
        print(json.dumps(summary.model_dump(), indent=2, sort_keys=True))
    else:
        asyncio.run(
            run_continuous_collector(
                cfg,
                interval_seconds=args.interval,
                max_cycles=args.max_cycles,
                log_file=Path(args.log_file) if args.log_file else None,
                max_duration_hours=args.max_hours,
            )
        )


if __name__ == "__main__":
    main_cli()
