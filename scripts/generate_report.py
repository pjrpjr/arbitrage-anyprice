#!/usr/bin/env python3
"""Generate reproducible Cross-Market Inefficiency & Compute-Arbitrage Report + SHA-256 Manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.engine.backtester import (
    compute_spread_decay_backtest,
    export_backtest_csv,
)
from arbitrage_anyprice.models import utc_now_iso
from arbitrage_anyprice.storage.ledger import SnapshotLedger


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def generate_report(
    *,
    db_path: Path,
    reports_dir: Path,
) -> dict[str, Any]:
    ledger = SnapshotLedger(db_path)
    reports_dir.mkdir(parents=True, exist_ok=True)

    chain = ledger.verify_hash_chain()
    latest = ledger.get_latest_run()
    if latest is None:
        raise RuntimeError(f"No poll_runs found in {db_path}")

    display = ledger.get_latest_ok_run() or latest
    latest_run = ledger.parse_run_row(latest)
    display_run = ledger.parse_run_row(display)
    assert latest_run is not None and display_run is not None
    status_counts = ledger.get_run_status_counts()

    counts = display_run["counts"]
    venue_breakdown = ledger.query_latest_counts_by_venue(prefer_ok=True)
    spreads = ledger.query_latest_spreads(limit=50, prefer_ok=True)
    traps = ledger.query_latest_traps(limit=50, prefer_ok=True)
    backtest = compute_spread_decay_backtest(ledger)
    csv_text = export_backtest_csv(ledger)

    with ledger.connection() as conn:
        rfr_row = conn.execute(
            """
            SELECT source, rate, as_of_date FROM macro_fx_rates
            WHERE run_id = ? AND metric_type = 'RISK_FREE_RATE'
            ORDER BY id DESC LIMIT 1
            """,
            (display_run["run_id"],),
        ).fetchone()
        rdap_rows = conn.execute(
            "SELECT domain, registrar, expiration_date_utc, days_to_expiry FROM rdap_domains WHERE run_id = ? ORDER BY domain",
            (display_run["run_id"],),
        ).fetchall()

    rfr_str = (
        f"`{rfr_row['rate']:.2f}%` ({rfr_row['source']}, as of `{rfr_row['as_of_date']}`)"
        if rfr_row
        else "Unavailable"
    )

    backtest_csv_path = reports_dir / "backtest_audit.csv"
    backtest_json_path = reports_dir / "backtest_audit.json"
    report_md_path = reports_dir / "ARBITRAGE_REPORT.md"
    manifest_path = reports_dir / "snapshot_manifest.json"

    backtest_csv_path.write_text(csv_text, encoding="utf-8")
    backtest_json_path.write_text(json.dumps(backtest, indent=2, sort_keys=True), encoding="utf-8")

    # Build clean reproducible markdown report (zero host paths, zero secrets!)
    lines: list[str] = [
        "# Arbitrage-AnyPrice — Reproducible Cross-Market Inefficiency & Compute-Arbitrage Report",
        "",
        f"- **Generated UTC**: `{utc_now_iso()}`",
        f"- **Latest Chain Head Run ID**: `{latest_run['run_id']}` (`status={latest_run['status']}`, `errors={len(latest_run['errors'])}`, completed `{latest_run['completed_at_utc']}`)",
        f"- **Display Complete Snapshot Run ID**: `{display_run['run_id']}` (`status={display_run['status']}`, completed `{display_run['completed_at_utc']}`)",
        f"- **SQLite WAL Chain Runs**: `{chain['total_runs']}` (`ok={status_counts['ok_runs']}`, `partial_ok={status_counts['partial_ok_runs']}`, capture span: `{backtest['capture_span_hours']:.4f}h`, `chain_valid={chain['chain_valid']}`)",
        f"- **Deep SHA-256 Chain Head**: `{chain['head_sha256']}`",
        f"- **Live Risk-Free Carry Benchmark**: {rfr_str}",
        "- **Compliance Posture**: Strictly read-only quantitative analytics (`$0` client custody, zero automated trading).",
        "",
        "---",
        "",
        "## 1. Live Multi-Venue Coverage Summary",
        "",
        "| Arena / Feed | Live Count | Venue Breakdown |",
        "| :--- | ---: | :--- |",
        f"| **Prediction Contracts** | `{counts.get('prediction_markets', 0)}` | `{json.dumps(venue_breakdown.get('prediction_markets_by_venue', {}), sort_keys=True)}` |",
        f"| **L2 Orderbooks (Sorted)** | `{counts.get('prediction_orderbooks', 0)}` | Polymarket CLOB + Kalshi v2 `orderbook_fp` |",
        f"| **LLM API Endpoints** | `{counts.get('llm_models', 0)}` | OpenRouter (`{venue_breakdown.get('llm_models_open_weight', 0)}` verified open-weight) |",
        f"| **GPU Spot & Cloud Offers** | `{counts.get('gpu_offers', 0)}` | `{json.dumps(venue_breakdown.get('gpu_offers_by_provider', {}), sort_keys=True)}` |",
        f"| **Macro FX & Risk-Free Carry** | `{counts.get('macro_fx_rates', 0)}` | Frankfurter ECB FX + NY Fed EFFR / FRED DFF |",
        f"| **Digital-Asset Spot Quotes** | `{counts.get('digital_asset_quotes', 0)}` | `{json.dumps(venue_breakdown.get('digital_assets_by_venue', {}), sort_keys=True)}` |",
        f"| **ICANN RDAP Domains** | `{counts.get('rdap_domains', 0)}` | Live Verisign `.com` & Identity Digital `.ai` expiry checks |",
        "",
        "---",
        "",
        "## 2. Top Verified & Advisory Live Spreads (Net of Fees, Haircuts & Realism Gates)",
        "",
        "| Arena | Opportunity | Gross % | Haircut / Fee % | Net Edge % | Est. Monthly Notional $ | Status |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | :--- |",
    ]
    for s in spreads[:15]:
        lines.append(
            f"| `{s['arena']}` | {s['title']} | `{s['gross_edge_pct']:.2f}%` | `{s['fee_drag_pct']:.2f}%` | **`{s['net_edge_pct']:.2f}%`** | `${s['executable_notional_usd']:,.2f}` | `{s['audit_status']}` |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 3. Resolution-Rule Equivalence Firewall — Live Quarantined Phantom Traps",
            "",
            "All pairs below were **blocked fail-closed** from entering executable cash arbitrage:",
            "",
            "| Arena | Trap Category | Candidate | Blocking Diff Reason |",
            "| :--- | :--- | :--- | :--- |",
        ]
    )
    for t in traps[:15]:
        reason_summary = "; ".join(t.get("reasons") or [])[:220]
        lines.append(
            f"| `{t['arena']}` | `{t['trap_category']}` | {t['title']} | {reason_summary} |"
        )

    if rdap_rows:
        lines.extend(
            [
                "",
                "---",
                "",
                "## 4. ICANN RDAP Infrastructure Domain Expiry Telemetry",
                "",
                "| Domain | Registrar | Expiration UTC | Days Remaining |",
                "| :--- | :--- | :--- | ---: |",
            ]
        )
        for r in rdap_rows:
            lines.append(
                f"| `{r['domain']}` | {r['registrar'] or 'n/a'} | `{r['expiration_date_utc']}` | `{r['days_to_expiry']}` |"
            )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 5. Independent Cryptographic Verification",
            "",
            "Any external quant or AI-infrastructure engineer can independently reproduce and verify the deep row-level SHA-256 chain, manifest checksums, and zero-phantom invariants using Python stdlib only:",
            "",
            "```bash",
            "python3 scripts/verify_report.py",
            "```",
            "",
        ]
    )

    report_md_path.write_text("\n".join(lines), encoding="utf-8")

    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "service": "Arbitrage-AnyPrice",
        "generated_at_utc": utc_now_iso(),
        "latest_run_id": latest_run["run_id"],
        "latest_completed_at_utc": latest_run["completed_at_utc"],
        "display_run_id": display_run["run_id"],
        "display_completed_at_utc": display_run["completed_at_utc"],
        "total_runs": chain["total_runs"],
        "ok_runs": status_counts["ok_runs"],
        "partial_ok_runs": status_counts["partial_ok_runs"],
        "capture_span_hours": backtest["capture_span_hours"],
        "head_sha256": chain["head_sha256"],
        "chain_valid": chain["chain_valid"],
        "counts": counts,
        "ledger_sha256_at_export": _sha256_file(db_path),
        "artifacts": {
            "ARBITRAGE_REPORT.md": {
                "sha256": _sha256_file(report_md_path),
                "bytes": report_md_path.stat().st_size,
            },
            "backtest_audit.csv": {
                "sha256": _sha256_file(backtest_csv_path),
                "bytes": backtest_csv_path.stat().st_size,
            },
            "backtest_audit.json": {
                "sha256": _sha256_file(backtest_json_path),
                "bytes": backtest_json_path.stat().st_size,
            },
        },
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Arbitrage-AnyPrice reproducible report & SHA-256 manifest")
    parser.add_argument("--db", type=str, default=None)
    parser.add_argument("--out", type=str, default=None)
    args = parser.parse_args()

    cfg = AppConfig(db_path=Path(args.db) if args.db else None)
    out_dir = Path(args.out) if args.out else (cfg.project_root / "reports")
    manifest = generate_report(db_path=cfg.resolved_db_path(), reports_dir=out_dir)
    print(json.dumps(manifest, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
