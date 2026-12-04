#!/usr/bin/env python3
"""Export a self-contained static GitHub Pages terminal snapshot into site/."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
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


def export_public_site(
    *,
    db_path: Path,
    static_dir: Path,
    out_dir: Path,
) -> dict[str, Any]:
    ledger = SnapshotLedger(db_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = out_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # Copy XSS-safe terminal HTML
    src_html = static_dir / "index.html"
    if not src_html.exists():
        raise FileNotFoundError(f"Missing terminal UI: {src_html}")
    shutil.copy2(src_html, out_dir / "index.html")
    # Create .nojekyll for clean GitHub Pages serving
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    chain = ledger.verify_hash_chain()
    latest = ledger.get_latest_run()
    display = ledger.get_latest_ok_run()
    latest_parsed = ledger.parse_run_row(latest)
    display_parsed = ledger.parse_run_row(display)
    status_counts = ledger.get_run_status_counts()
    runs = ledger.list_runs(limit=20)
    venue_counts = ledger.query_latest_counts_by_venue(prefer_ok=True)
    spreads = ledger.query_latest_spreads(limit=200, prefer_ok=True)
    traps = ledger.query_latest_traps(limit=200, prefer_ok=True)
    backtest = compute_spread_decay_backtest(ledger)
    csv_text = export_backtest_csv(ledger)

    rfr: dict[str, Any] | None = None
    if display:
        with ledger.connection() as conn:
            row = conn.execute(
                """
                SELECT source, rate, as_of_date FROM macro_fx_rates
                WHERE run_id = ? AND metric_type = 'RISK_FREE_RATE'
                ORDER BY id DESC LIMIT 1
                """,
                (display["run_id"],),
            ).fetchone()
            if not row:
                row = conn.execute(
                    """
                    SELECT source, rate, as_of_date FROM macro_fx_rates
                    WHERE metric_type = 'RISK_FREE_RATE'
                    ORDER BY id DESC LIMIT 1
                    """
                ).fetchone()
            if row:
                rfr = dict(row)

    summary_payload = {
        "service": "Arbitrage-AnyPrice",
        "version": "0.2.0",
        "posture": "Strictly read-only market analytics; $0 custody; zero automated order execution.",
        "exported_at_utc": utc_now_iso(),
        "hash_chain": chain,
        "ok_runs": status_counts["ok_runs"],
        "partial_ok_runs": status_counts["partial_ok_runs"],
        "latest_run": latest_parsed,
        "display_run_id": display_parsed["run_id"] if display_parsed else None,
        "display_run": display_parsed,
        "venue_breakdown": venue_counts,
        "risk_free_rate": rfr,
        "capture_span_hours": backtest["capture_span_hours"],
        "recent_runs_count": len(runs),
        "has_snapshot": latest is not None,
    }
    spreads_payload = {
        "run_id": display["run_id"] if display else None,
        "display_run_id": display["run_id"] if display else None,
        "latest_run_id": latest["run_id"] if latest else None,
        "snapshot_sha256": display["snapshot_sha256"] if display else None,
        "head_sha256": latest["snapshot_sha256"] if latest else None,
        "count": len(spreads),
        "spreads": spreads,
    }
    traps_payload = {
        "run_id": display["run_id"] if display else None,
        "display_run_id": display["run_id"] if display else None,
        "latest_run_id": latest["run_id"] if latest else None,
        "snapshot_sha256": display["snapshot_sha256"] if display else None,
        "head_sha256": latest["snapshot_sha256"] if latest else None,
        "count": len(traps),
        "quarantined_traps": traps,
    }

    written_files = {
        "data/summary.json": json.dumps(summary_payload, indent=2, sort_keys=True),
        "data/spreads.json": json.dumps(spreads_payload, indent=2, sort_keys=True),
        "data/traps.json": json.dumps(traps_payload, indent=2, sort_keys=True),
        "data/backtest.json": json.dumps(backtest, indent=2, sort_keys=True),
        "data/backtest_audit.csv": csv_text,
    }
    checksums: dict[str, str] = {}
    for rel_path, content in written_files.items():
        target = out_dir / rel_path
        target.write_text(content, encoding="utf-8")
        checksums[rel_path] = _sha256_file(target)

    checksums["index.html"] = _sha256_file(out_dir / "index.html")

    manifest = {
        "service": "Arbitrage-AnyPrice",
        "exported_at_utc": utc_now_iso(),
        "latest_run_id": latest["run_id"] if latest else None,
        "display_run_id": display["run_id"] if display else None,
        "ok_runs": status_counts["ok_runs"],
        "partial_ok_runs": status_counts["partial_ok_runs"],
        "head_sha256": chain.get("head_sha256"),
        "chain_valid": chain.get("chain_valid"),
        "total_runs": chain.get("total_runs"),
        "file_sha256": checksums,
    }
    (data_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Export static public terminal site/")
    parser.add_argument("--db", type=str, default=None)
    parser.add_argument("--out", type=str, default=None)
    args = parser.parse_args()

    cfg = AppConfig(db_path=Path(args.db) if args.db else None)
    out_dir = Path(args.out) if args.out else (cfg.project_root / "site")
    manifest = export_public_site(
        db_path=cfg.resolved_db_path(),
        static_dir=cfg.project_root / "static",
        out_dir=out_dir,
    )
    print(json.dumps(manifest, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
