#!/usr/bin/env python3
"""Read-only live public pricing Pareto-frontier auditor with SHA-256 feed receipts & staleness guard.

Queries strictly read-only public pricing feeds:
  - OpenRouter public `/api/v1/models`
  - Fraunhofer Energy-Charts public day-ahead electricity spot prices (`/price?bzn=...`)

Emits a cryptographically receipted JSON report with exact raw-body & canonical-JSON SHA-256
digests, Pareto frontiers, dominated-pricing diagnostics, and fail-closed staleness/malformed checks.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.connectors.energy_charts import (
    DEFAULT_ENERGY_BIDDING_ZONES,
    fetch_energy_charts_zones_with_receipts,
)
from arbitrage_anyprice.connectors.http_client import make_async_client
from arbitrage_anyprice.connectors.openrouter import fetch_openrouter_models_with_receipt
from arbitrage_anyprice.engine.pareto_frontier import (
    ParetoFrontierReport,
    evaluate_public_pricing_pareto,
)
from arbitrage_anyprice.models import AuditVerdict


async def run_live_pareto_audit(
    *,
    bidding_zones: tuple[str, ...] = DEFAULT_ENERGY_BIDDING_ZONES,
    max_feed_age_seconds: int = 900,
    max_schedule_staleness_seconds: int = 7200,
    max_cross_feed_skew_seconds: int = 120,
    prompt_to_completion_ratio: float = 3.0,
) -> ParetoFrontierReport:
    cfg = AppConfig()
    async with make_async_client(cfg) as client:
        llm_models, or_receipt = await fetch_openrouter_models_with_receipt(
            client,
            max_receipt_age_seconds=max_feed_age_seconds,
        )
        energy_quotes, energy_receipts = await fetch_energy_charts_zones_with_receipts(
            client,
            bidding_zones=bidding_zones,
            inter_request_delay_seconds=0.45,
            max_receipt_age_seconds=max_feed_age_seconds,
            max_schedule_staleness_seconds=max_schedule_staleness_seconds,
        )

    return evaluate_public_pricing_pareto(
        llm_models=llm_models,
        openrouter_receipt=or_receipt,
        energy_quotes=energy_quotes,
        energy_receipts=energy_receipts,
        prompt_to_completion_ratio=prompt_to_completion_ratio,
        max_feed_age_seconds=max_feed_age_seconds,
        max_schedule_staleness_seconds=max_schedule_staleness_seconds,
        max_cross_feed_skew_seconds=max_cross_feed_skew_seconds,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Read-only live public pricing Pareto-frontier auditor (OpenRouter + Fraunhofer Energy-Charts)"
    )
    parser.add_argument(
        "--zones",
        type=str,
        default=",".join(DEFAULT_ENERGY_BIDDING_ZONES),
        help="Comma-separated Fraunhofer Energy-Charts bidding zones (default: DE-LU,FR,NL,NO2)",
    )
    parser.add_argument(
        "--max-feed-age-seconds",
        type=int,
        default=900,
        help="Maximum allowed receipt age in seconds before fail-closed STALE_FEED quarantine",
    )
    parser.add_argument(
        "--max-schedule-staleness-seconds",
        type=int,
        default=7200,
        help="Maximum allowed Energy-Charts schedule expiry age in seconds",
    )
    parser.add_argument(
        "--max-cross-feed-skew-seconds",
        type=int,
        default=120,
        help="Maximum allowed clock skew between fetched public feeds in seconds",
    )
    parser.add_argument(
        "--out",
        type=str,
        default=None,
        help="Optional path to write full JSON ParetoFrontierReport",
    )
    args = parser.parse_args()

    zones = tuple(z.strip().upper() for z in args.zones.split(",") if z.strip()) or DEFAULT_ENERGY_BIDDING_ZONES
    report = asyncio.run(
        run_live_pareto_audit(
            bidding_zones=zones,
            max_feed_age_seconds=args.max_feed_age_seconds,
            max_schedule_staleness_seconds=args.max_schedule_staleness_seconds,
            max_cross_feed_skew_seconds=args.max_cross_feed_skew_seconds,
        )
    )
    payload = report.model_dump(mode="json")
    serialized = json.dumps(payload, indent=2, sort_keys=True)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)
    sys.exit(0 if report.verdict == AuditVerdict.VERIFIED else 2)


if __name__ == "__main__":
    main()
