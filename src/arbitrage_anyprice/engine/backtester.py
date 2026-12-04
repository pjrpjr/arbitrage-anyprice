"""Historical Snapshot Decay, Spread Half-Life & CSV/JSON Audit Export Backtester."""

from __future__ import annotations

import csv
import io
import json
import math
from datetime import datetime, timezone
from typing import Any

from arbitrage_anyprice.storage.ledger import SnapshotLedger


def _parse_iso(ts: str) -> datetime:
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_spread_decay_backtest(ledger: SnapshotLedger, *, arena: str | None = None) -> dict[str, Any]:
    """Compute historical persistence, spread half-life (minutes), and fill-depth stability across snapshots."""
    chain = ledger.verify_hash_chain()
    with ledger.connection() as conn:
        runs = conn.execute(
            "SELECT run_id, started_at_utc, completed_at_utc, snapshot_sha256 FROM poll_runs ORDER BY rowid ASC"
        ).fetchall()
        if arena:
            rows = conn.execute(
                """
                SELECT opportunity_key, arena, title, venue_a, venue_b, gross_edge_pct,
                       net_edge_pct, executable_notional_usd, audit_status, captured_at_utc
                FROM spread_opportunities
                WHERE arena = ?
                ORDER BY opportunity_key, captured_at_utc ASC
                """,
                (arena,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT opportunity_key, arena, title, venue_a, venue_b, gross_edge_pct,
                       net_edge_pct, executable_notional_usd, audit_status, captured_at_utc
                FROM spread_opportunities
                ORDER BY opportunity_key, captured_at_utc ASC
                """
            ).fetchall()

        trap_count = conn.execute("SELECT COUNT(*) FROM quarantined_traps").fetchone()[0]

    span_hours = 0.0
    if len(runs) >= 2:
        t0 = _parse_iso(runs[0]["completed_at_utc"])
        t1 = _parse_iso(runs[-1]["completed_at_utc"])
        span_hours = round(max(0.0, (t1 - t0).total_seconds() / 3600.0), 4)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        grouped.setdefault(r["opportunity_key"], []).append(dict(r))

    series_stats: list[dict[str, Any]] = []
    half_lives_min: list[float] = []
    for key, obs in grouped.items():
        first = obs[0]
        last = obs[-1]
        t_first = _parse_iso(first["captured_at_utc"])
        t_last = _parse_iso(last["captured_at_utc"])
        persistence_minutes = round(max(0.0, (t_last - t_first).total_seconds() / 60.0), 2)

        peak_edge = max(o["net_edge_pct"] for o in obs)
        latest_edge = last["net_edge_pct"]
        avg_notional = sum(o["executable_notional_usd"] for o in obs) / len(obs)
        min_notional = min(o["executable_notional_usd"] for o in obs)

        # Estimate exponential half-life if spread decayed over >= 2 timestamps
        half_life_min: float | None = None
        if persistence_minutes > 0 and peak_edge > 0 and 0 < latest_edge < peak_edge:
            decay_rate = math.log(peak_edge / latest_edge) / persistence_minutes
            if decay_rate > 1e-9:
                half_life_min = round(math.log(2.0) / decay_rate, 2)
                half_lives_min.append(half_life_min)

        series_stats.append(
            {
                "opportunity_key": key,
                "arena": first["arena"],
                "title": first["title"],
                "venue_a": first["venue_a"],
                "venue_b": first["venue_b"],
                "observations": len(obs),
                "first_seen_utc": first["captured_at_utc"],
                "last_seen_utc": last["captured_at_utc"],
                "persistence_minutes": persistence_minutes,
                "peak_net_edge_pct": round(peak_edge, 4),
                "latest_net_edge_pct": round(latest_edge, 4),
                "half_life_minutes": half_life_min,
                "avg_executable_notional_usd": round(avg_notional, 2),
                "min_executable_notional_usd": round(min_notional, 2),
                "audit_status": last["audit_status"],
            }
        )

    series_stats.sort(key=lambda s: (s["observations"], s["latest_net_edge_pct"]), reverse=True)
    median_half_life = None
    if half_lives_min:
        s_hl = sorted(half_lives_min)
        median_half_life = s_hl[len(s_hl) // 2]

    return {
        "total_poll_runs": len(runs),
        "capture_span_hours": span_hours,
        "hash_chain": chain,
        "unique_spreads_tracked": len(series_stats),
        "total_quarantined_traps_logged": trap_count,
        "median_spread_half_life_minutes": median_half_life,
        "series": series_stats,
    }


CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(value: Any) -> Any:
    """SEC-06: Neutralize spreadsheet formula injection on untrusted string fields."""
    if not isinstance(value, str):
        return value
    stripped = value.lstrip(" ")
    if value.startswith(CSV_FORMULA_PREFIXES) or stripped.startswith(CSV_FORMULA_PREFIXES):
        return "'" + value
    return value


def export_backtest_csv(ledger: SnapshotLedger, *, arena: str | None = None) -> str:
    """Export deterministic CSV audit table of tracked spreads with formula-injection protection."""
    report = compute_spread_decay_backtest(ledger, arena=arena)
    buf = io.StringIO()
    fieldnames = [
        "opportunity_key",
        "arena",
        "title",
        "venue_a",
        "venue_b",
        "observations",
        "first_seen_utc",
        "last_seen_utc",
        "persistence_minutes",
        "peak_net_edge_pct",
        "latest_net_edge_pct",
        "half_life_minutes",
        "avg_executable_notional_usd",
        "min_executable_notional_usd",
        "audit_status",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for row in report["series"]:
        writer.writerow({k: _sanitize_csv_cell(v) for k, v in row.items()})
    return buf.getvalue()


def export_backtest_json(ledger: SnapshotLedger, *, arena: str | None = None) -> str:
    """Export deterministic JSON audit report with SHA-256 chain metadata."""
    return json.dumps(compute_spread_decay_backtest(ledger, arena=arena), indent=2, sort_keys=True)
