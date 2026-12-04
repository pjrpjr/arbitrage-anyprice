#!/usr/bin/env python3
"""Standalone stdlib-only cryptographic & anti-phantom verifier for Arbitrage-AnyPrice reports.

Zero external dependencies required — any independent quant or AI-infra engineer can run:
    python3 scripts/verify_report.py
to verify:
  1. SQLite WAL snapshot ledger integrity & unbroken deep row-level SHA-256 hash chain from genesis.
  2. Exact SHA-256 checksums of all artifacts listed in reports/snapshot_manifest.json.
  3. Zero phantom arbitrage escapes in spread_opportunities (no play-money, no :free, no proprietary
     aion-labs/, no Azure Spot hyperscaler baselines, no non-finite or non-positive net edges).
  4. Real multi-venue volume thresholds (>=500 prediction contracts, >=200 LLMs, >=300 GPU offers,
     live FX + Risk-Free Rate).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64
SHA256_HEX_REGEX = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_ARTIFACTS = frozenset({"ARBITRAGE_REPORT.md", "backtest_audit.csv", "backtest_audit.json"})


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_snapshot_sha256(prev_sha256: str, canonical_payload: dict[str, Any]) -> str:
    serialized = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256()
    digest.update(prev_sha256.encode("ascii"))
    digest.update(b":")
    digest.update(serialized.encode("utf-8"))
    return digest.hexdigest()


def verify_sqlite_deep_chain(db_path: Path) -> dict[str, Any]:
    if not db_path.exists():
        return {"ok": False, "error": f"Database not found: {db_path}"}

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        jmode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        runs = conn.execute(
            "SELECT run_id, started_at_utc, completed_at_utc, status, prev_sha256, snapshot_sha256 FROM poll_runs ORDER BY rowid ASC"
        ).fetchall()
        if not runs:
            return {"ok": False, "error": "No poll_runs recorded in ledger."}

        expected_prev = GENESIS_HASH
        broken: list[str] = []
        all_hashes: set[str] = set()
        for row in runs:
            run_id = str(row["run_id"])
            if row["prev_sha256"] != expected_prev:
                broken.append(f"{run_id}: broken prev_sha256 link")

            pm_rows = conn.execute(
                "SELECT venue, market_id, raw_json_sha256, yes_bid, yes_ask FROM prediction_markets WHERE run_id = ?",
                (run_id,),
            ).fetchall()
            ob_cnt = conn.execute(
                "SELECT COUNT(*) FROM prediction_orderbooks WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            llm_rows = conn.execute(
                "SELECT model_id, prompt_usd_per_1m, completion_usd_per_1m FROM llm_models WHERE run_id = ?",
                (run_id,),
            ).fetchall()
            gpu_rows = conn.execute(
                "SELECT provider, offer_id, gpu_name, num_gpus, usd_per_hour FROM gpu_offers WHERE run_id = ?",
                (run_id,),
            ).fetchall()
            fx_rows = conn.execute(
                "SELECT source, metric_type, base_currency, quote_currency, rate, as_of_date FROM macro_fx_rates WHERE run_id = ?",
                (run_id,),
            ).fetchall()
            da_rows = conn.execute(
                "SELECT venue, symbol, quote_currency, last_price FROM digital_asset_quotes WHERE run_id = ?",
                (run_id,),
            ).fetchall()
            rdap_rows = conn.execute(
                "SELECT domain, expiration_date_utc FROM rdap_domains WHERE run_id = ?",
                (run_id,),
            ).fetchall()
            spread_rows = conn.execute(
                "SELECT arena, opportunity_key, audit_status, net_edge_pct, executable_notional_usd FROM spread_opportunities WHERE run_id = ?",
                (run_id,),
            ).fetchall()
            trap_rows = conn.execute(
                "SELECT arena, opportunity_key, trap_category, apparent_gross_edge_pct FROM quarantined_traps WHERE run_id = ?",
                (run_id,),
            ).fetchall()

            payload = {
                "run_id": run_id,
                "started_at_utc": str(row["started_at_utc"]),
                "completed_at_utc": str(row["completed_at_utc"]),
                "counts": {
                    "prediction_markets": len(pm_rows),
                    "prediction_orderbooks": int(ob_cnt),
                    "llm_models": len(llm_rows),
                    "gpu_offers": len(gpu_rows),
                    "macro_fx_rates": len(fx_rows),
                    "digital_asset_quotes": len(da_rows),
                    "rdap_domains": len(rdap_rows),
                    "spread_opportunities": len(spread_rows),
                    "quarantined_traps": len(trap_rows),
                },
                "prediction_market_hashes": sorted(
                    f"{r['venue']}:{r['market_id']}:{r['raw_json_sha256']}:{r['yes_bid']}:{r['yes_ask']}"
                    for r in pm_rows
                ),
                "llm_model_keys": sorted(
                    f"{r['model_id']}:{float(r['prompt_usd_per_1m']):.6f}:{float(r['completion_usd_per_1m']):.6f}"
                    for r in llm_rows
                ),
                "gpu_offer_keys": sorted(
                    f"{r['provider']}:{r['offer_id']}:{r['gpu_name']}:{int(r['num_gpus'])}:{float(r['usd_per_hour']):.6f}"
                    for r in gpu_rows
                ),
                "macro_fx_keys": sorted(
                    f"{r['source']}:{r['metric_type']}:{r['base_currency']}/{r['quote_currency']}:{float(r['rate']):.8f}:{r['as_of_date']}"
                    for r in fx_rows
                ),
                "digital_asset_keys": sorted(
                    f"{r['venue']}:{r['symbol']}/{r['quote_currency']}:{float(r['last_price']):.8f}"
                    for r in da_rows
                ),
                "rdap_keys": sorted(
                    f"{r['domain']}:{r['expiration_date_utc']}" for r in rdap_rows
                ),
                "spread_opportunity_keys": sorted(
                    f"{r['arena']}:{r['opportunity_key']}:{r['audit_status']}:{float(r['net_edge_pct']):.6f}:{float(r['executable_notional_usd']):.4f}"
                    for r in spread_rows
                ),
                "quarantined_trap_keys": sorted(
                    f"{r['arena']}:{r['opportunity_key']}:{r['trap_category']}:{float(r['apparent_gross_edge_pct']):.6f}"
                    for r in trap_rows
                ),
            }
            recomputed = compute_snapshot_sha256(str(row["prev_sha256"]), payload)
            if recomputed != row["snapshot_sha256"]:
                broken.append(f"{run_id}: content hash mismatch (tamper detected)")
            all_hashes.add(str(row["snapshot_sha256"]))
            expected_prev = str(row["snapshot_sha256"])

        latest_run_id = str(runs[-1]["run_id"])
        ok_runs = [r for r in runs if str(r["status"]) == "ok"]
        partial_ok_runs = [r for r in runs if str(r["status"]) == "partial_ok"]
        display_run_id = str(ok_runs[-1]["run_id"]) if ok_runs else latest_run_id

        pm_count = conn.execute("SELECT COUNT(*) FROM prediction_markets WHERE run_id = ?", (display_run_id,)).fetchone()[0]
        llm_count = conn.execute("SELECT COUNT(*) FROM llm_models WHERE run_id = ?", (display_run_id,)).fetchone()[0]
        gpu_count = conn.execute("SELECT COUNT(*) FROM gpu_offers WHERE run_id = ?", (display_run_id,)).fetchone()[0]
        fx_types = {
            r[0]
            for r in conn.execute("SELECT DISTINCT metric_type FROM macro_fx_rates WHERE run_id = ?", (display_run_id,)).fetchall()
        }

        # Anti-phantom reality audit on BOTH latest complete ('ok') run AND trailing chain head run
        phantom_issues: list[str] = []
        for check_rid in dict.fromkeys((display_run_id, latest_run_id)):
            for s in conn.execute(
                "SELECT arena, opportunity_key, venue_a, venue_b, instrument_a, instrument_b, net_edge_pct, executable_notional_usd FROM spread_opportunities WHERE run_id = ?",
                (check_rid,),
            ).fetchall():
                if not math.isfinite(s["net_edge_pct"]) or s["net_edge_pct"] <= 0.0:
                    phantom_issues.append(f"{check_rid}: non-positive/non-finite spread: {s['opportunity_key']}")
                if s["arena"] == "prediction_cross_venue" and (
                    str(s["venue_a"]).lower() in {"manifold", "metaculus"} or str(s["venue_b"]).lower() in {"manifold", "metaculus"}
                ):
                    phantom_issues.append(f"{check_rid}: play-money leak: {s['opportunity_key']}")
                if ":free" in str(s["instrument_b"]).lower() or "aion-labs/" in str(s["instrument_b"]).lower():
                    phantom_issues.append(f"{check_rid}: compute leak: {s['instrument_b']}")
                if s["arena"] == "compute_spot_vs_hyperscaler" and ":spot:" in str(s["opportunity_key"]).lower():
                    phantom_issues.append(f"{check_rid}: azure spot baseline leak: {s['opportunity_key']}")

            bad_a4000 = conn.execute(
                "SELECT COUNT(*) FROM gpu_offers WHERE run_id = ? AND UPPER(gpu_name) LIKE '%A4000%' AND gpu_normalized = 'A40'",
                (check_rid,),
            ).fetchone()[0]
            if bad_a4000 > 0:
                phantom_issues.append(f"{check_rid}: RTX A4000 misnormalized as A40 ({bad_a4000} rows)")

        volume_issues: list[str] = []
        if pm_count < 500:
            volume_issues.append(f"prediction_markets={pm_count} < 500")
        if llm_count < 200:
            volume_issues.append(f"llm_models={llm_count} < 200")
        if gpu_count < 300:
            volume_issues.append(f"gpu_offers={gpu_count} < 300")
        if "FX" not in fx_types or "RISK_FREE_RATE" not in fx_types:
            volume_issues.append(f"missing FX or RISK_FREE_RATE (found={sorted(fx_types)})")

        return {
            "ok": not broken and not phantom_issues and not volume_issues and jmode == "wal",
            "journal_mode": jmode,
            "total_runs": len(runs),
            "ok_runs": len(ok_runs),
            "partial_ok_runs": len(partial_ok_runs),
            "latest_run_id": latest_run_id,
            "display_run_id": display_run_id,
            "head_sha256": expected_prev,
            "all_run_hashes": sorted(all_hashes),
            "broken_links": broken,
            "phantom_issues": phantom_issues,
            "volume_issues": volume_issues,
            "latest_counts": {
                "prediction_markets": pm_count,
                "llm_models": llm_count,
                "gpu_offers": gpu_count,
                "fx_types": sorted(fx_types),
            },
        }
    finally:
        conn.close()


def verify_manifest(reports_dir: Path, db_check: dict[str, Any] | None) -> dict[str, Any]:
    manifest_path = reports_dir / "snapshot_manifest.json"
    if not manifest_path.exists():
        return {"ok": False, "error": f"Manifest not found: {manifest_path}"}

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"Invalid JSON manifest: {exc}"}

    if not isinstance(manifest, dict):
        return {"ok": False, "error": "Manifest root must be a JSON object."}

    issues: list[str] = []
    manifest_head = manifest.get("head_sha256")
    if not isinstance(manifest_head, str) or not SHA256_HEX_REGEX.match(manifest_head):
        issues.append(f"Invalid or missing manifest head_sha256: {manifest_head!r}")

    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict) or not artifacts:
        issues.append("Manifest missing artifacts section.")
    else:
        missing_required = sorted(REQUIRED_ARTIFACTS - set(artifacts.keys()))
        if missing_required:
            issues.append(f"Manifest missing required artifact(s): {missing_required}")

        for rel_name, meta in artifacts.items():
            if not isinstance(rel_name, str) or not isinstance(meta, dict):
                issues.append(f"Malformed artifact metadata entry for {rel_name!r}: expected dict.")
                continue
            target = (reports_dir / rel_name).resolve()
            if reports_dir.resolve() not in target.parents:
                issues.append(f"Illegal path traversal in manifest artifact: {rel_name}")
                continue
            if not target.exists():
                issues.append(f"Missing artifact: {rel_name}")
                continue
            expected_sha = meta.get("sha256")
            if not isinstance(expected_sha, str) or not SHA256_HEX_REGEX.match(expected_sha):
                issues.append(f"Malformed sha256 digest for {rel_name}: {expected_sha!r}")
                continue
            actual_sha = sha256_file(target)
            if actual_sha != expected_sha:
                issues.append(f"SHA-256 mismatch on {rel_name}: expected={expected_sha}, actual={actual_sha}")

    if db_check and db_check.get("ok"):
        if str(manifest_head or "") not in set(db_check.get("all_run_hashes") or []):
            issues.append(
                f"Manifest head_sha256 ({manifest_head}) not found in verified SQLite poll_runs chain!"
            )

    return {
        "ok": len(issues) == 0,
        "manifest_head_sha256": manifest.get("head_sha256"),
        "artifacts_verified": len(artifacts) if isinstance(artifacts, dict) else 0,
        "issues": issues,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent stdlib verifier for Arbitrage-AnyPrice reports & SQLite ledger")
    parser.add_argument("--db", type=str, default=None, help="Path to SQLite WAL ledger")
    parser.add_argument("--reports-dir", type=str, default=None, help="Path to reports directory")
    parser.add_argument("--manifest-only", action="store_true", help="Verify report manifest artifacts only (when SQLite ledger is omitted)")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    db_path = Path(args.db) if args.db else (root / "data" / "ledger.sqlite3")
    reports_dir = Path(args.reports_dir) if args.reports_dir else (root / "reports")

    db_check = None if args.manifest_only else verify_sqlite_deep_chain(db_path)
    manifest_check = verify_manifest(reports_dir, db_check)

    overall_ok = manifest_check["ok"] and (True if args.manifest_only else bool(db_check and db_check["ok"]))
    output = {
        "verdict": "PASS" if overall_ok else "FAIL",
        "sqlite_ledger_check": {k: v for k, v in db_check.items() if k != "all_run_hashes"} if db_check else "skipped (--manifest-only)",
        "manifest_check": manifest_check,
    }
    print(json.dumps(output, indent=2, sort_keys=True))
    sys.exit(0 if overall_ok else 1)


if __name__ == "__main__":
    main()
