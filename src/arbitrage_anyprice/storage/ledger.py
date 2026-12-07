"""SQLite WAL Snapshot Ledger with SHA-256 cryptographic hash chaining."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from arbitrage_anyprice.models import (
    AuditVerdict,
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

GENESIS_HASH = "0" * 64

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS poll_runs (
    run_id TEXT PRIMARY KEY,
    started_at_utc TEXT NOT NULL,
    completed_at_utc TEXT NOT NULL,
    status TEXT NOT NULL,
    counts_json TEXT NOT NULL,
    errors_json TEXT NOT NULL,
    prev_sha256 TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prediction_markets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES poll_runs(run_id) ON DELETE CASCADE,
    venue TEXT NOT NULL,
    market_id TEXT NOT NULL,
    event_id TEXT NOT NULL DEFAULT '',
    question TEXT NOT NULL,
    rules_text TEXT NOT NULL DEFAULT '',
    resolution_source TEXT NOT NULL DEFAULT '',
    close_time_utc TEXT,
    currency_type TEXT NOT NULL,
    yes_bid REAL,
    yes_ask REAL,
    no_bid REAL,
    no_ask REAL,
    mid_price REAL,
    volume_usd REAL NOT NULL DEFAULT 0.0,
    liquidity_usd REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    clob_token_ids_json TEXT NOT NULL DEFAULT '[]',
    raw_json_sha256 TEXT NOT NULL DEFAULT '',
    captured_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pm_run_venue ON prediction_markets(run_id, venue);
CREATE INDEX IF NOT EXISTS idx_pm_market ON prediction_markets(venue, market_id);

CREATE TABLE IF NOT EXISTS prediction_orderbooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES poll_runs(run_id) ON DELETE CASCADE,
    venue TEXT NOT NULL,
    market_id TEXT NOT NULL,
    token_side TEXT NOT NULL,
    bids_json TEXT NOT NULL,
    asks_json TEXT NOT NULL,
    best_bid REAL,
    best_ask REAL,
    bid_depth_usd REAL NOT NULL DEFAULT 0.0,
    ask_depth_usd REAL NOT NULL DEFAULT 0.0,
    captured_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ob_run_market ON prediction_orderbooks(run_id, venue, market_id);

CREATE TABLE IF NOT EXISTS llm_models (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES poll_runs(run_id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    model_id TEXT NOT NULL,
    name TEXT NOT NULL,
    prompt_usd_per_1m REAL NOT NULL,
    completion_usd_per_1m REAL NOT NULL,
    context_length INTEGER NOT NULL DEFAULT 0,
    is_open_weight INTEGER NOT NULL DEFAULT 0,
    canonical_family TEXT NOT NULL DEFAULT '',
    param_billions_est REAL,
    min_vram_gb_fp16 REAL,
    min_vram_gb_int4 REAL,
    is_free_tier INTEGER NOT NULL DEFAULT 0,
    captured_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_llm_run_model ON llm_models(run_id, model_id);

CREATE TABLE IF NOT EXISTS gpu_offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES poll_runs(run_id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    offer_id TEXT NOT NULL,
    gpu_name TEXT NOT NULL,
    gpu_normalized TEXT NOT NULL DEFAULT '',
    num_gpus INTEGER NOT NULL DEFAULT 1,
    vram_gb_total REAL NOT NULL,
    usd_per_hour REAL NOT NULL,
    reliability REAL NOT NULL DEFAULT 0.99,
    dlperf REAL,
    inet_down_mbps REAL,
    inet_up_mbps REAL,
    verified INTEGER NOT NULL DEFAULT 1,
    spot_or_ondemand TEXT NOT NULL DEFAULT 'spot',
    region TEXT NOT NULL DEFAULT '',
    interconnect TEXT NOT NULL DEFAULT 'pcie',
    captured_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gpu_run_provider ON gpu_offers(run_id, provider);

CREATE TABLE IF NOT EXISTS macro_fx_rates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES poll_runs(run_id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    metric_type TEXT NOT NULL,
    base_currency TEXT NOT NULL,
    quote_currency TEXT NOT NULL,
    rate REAL NOT NULL,
    as_of_date TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fx_run ON macro_fx_rates(run_id, metric_type);

CREATE TABLE IF NOT EXISTS digital_asset_quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES poll_runs(run_id) ON DELETE CASCADE,
    venue TEXT NOT NULL,
    symbol TEXT NOT NULL,
    quote_currency TEXT NOT NULL,
    bid REAL,
    ask REAL,
    last_price REAL NOT NULL,
    volume_24h_usd REAL NOT NULL DEFAULT 0.0,
    captured_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_da_run_symbol ON digital_asset_quotes(run_id, symbol);

CREATE TABLE IF NOT EXISTS rdap_domains (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES poll_runs(run_id) ON DELETE CASCADE,
    domain TEXT NOT NULL,
    tld TEXT NOT NULL,
    registrar TEXT NOT NULL DEFAULT '',
    status_json TEXT NOT NULL DEFAULT '[]',
    registration_date_utc TEXT,
    expiration_date_utc TEXT,
    days_to_expiry INTEGER,
    rdap_url TEXT NOT NULL DEFAULT '',
    captured_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rdap_run_domain ON rdap_domains(run_id, domain);

CREATE TABLE IF NOT EXISTS spread_opportunities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES poll_runs(run_id) ON DELETE CASCADE,
    arena TEXT NOT NULL,
    opportunity_key TEXT NOT NULL,
    title TEXT NOT NULL,
    venue_a TEXT NOT NULL,
    venue_b TEXT NOT NULL,
    instrument_a TEXT NOT NULL,
    instrument_b TEXT NOT NULL,
    gross_edge_pct REAL NOT NULL,
    fee_drag_pct REAL NOT NULL DEFAULT 0.0,
    slippage_drag_pct REAL NOT NULL DEFAULT 0.0,
    carry_drag_pct REAL NOT NULL DEFAULT 0.0,
    net_edge_pct REAL NOT NULL,
    annualized_net_yield_pct REAL,
    executable_notional_usd REAL NOT NULL DEFAULT 0.0,
    audit_status TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    captured_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_spread_run_arena ON spread_opportunities(run_id, arena);
CREATE INDEX IF NOT EXISTS idx_spread_key_time ON spread_opportunities(opportunity_key, captured_at_utc);

CREATE TABLE IF NOT EXISTS quarantined_traps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES poll_runs(run_id) ON DELETE CASCADE,
    arena TEXT NOT NULL,
    opportunity_key TEXT NOT NULL,
    title TEXT NOT NULL,
    venue_a TEXT NOT NULL,
    venue_b TEXT NOT NULL,
    instrument_a TEXT NOT NULL,
    instrument_b TEXT NOT NULL,
    apparent_gross_edge_pct REAL NOT NULL,
    trap_category TEXT NOT NULL,
    reasons_json TEXT NOT NULL DEFAULT '[]',
    details_json TEXT NOT NULL DEFAULT '{}',
    captured_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trap_run_arena ON quarantined_traps(run_id, arena);

CREATE TABLE IF NOT EXISTS x402_consumed_receipts (
    tx_hash TEXT PRIMARY KEY,
    payer TEXT NOT NULL DEFAULT '',
    amount_units INTEGER NOT NULL,
    resource TEXT NOT NULL,
    verified_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS creem_webhook_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    received_at_utc TEXT NOT NULL
);
"""


def compute_snapshot_sha256(prev_sha256: str, canonical_payload: dict[str, Any]) -> str:
    """Deterministic SHA-256 chain hash over previous snapshot hash and current snapshot payload."""
    serialized = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256()
    digest.update(prev_sha256.encode("ascii"))
    digest.update(b":")
    digest.update(serialized.encode("utf-8"))
    return digest.hexdigest()


class SnapshotLedger:
    """SQLite WAL snapshot ledger enforcing foreign keys and tamper-evident SHA-256 hash chaining."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)

    def get_pragmas(self) -> dict[str, Any]:
        with self.connection() as conn:
            journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        return {"journal_mode": str(journal_mode).lower(), "foreign_keys": int(foreign_keys)}

    def get_latest_run(self) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM poll_runs ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def get_latest_ok_run(self) -> dict[str, Any] | None:
        """Return the most recent complete ('ok') poll run, falling back to latest run if none exist."""
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM poll_runs WHERE status = 'ok' ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        if row:
            return dict(row)
        return self.get_latest_run()

    def get_run_status_counts(self) -> dict[str, int]:
        """Return exact counts of total, 'ok', and 'partial_ok' poll runs for honest uptime reporting."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM poll_runs GROUP BY status"
            ).fetchall()
        counts_by_status = {str(r["status"]): int(r["cnt"]) for r in rows}
        total = sum(counts_by_status.values())
        return {
            "total_runs": total,
            "ok_runs": counts_by_status.get("ok", 0),
            "partial_ok_runs": counts_by_status.get("partial_ok", 0),
        }

    @staticmethod
    def parse_run_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        if "counts_json" in item:
            item["counts"] = json.loads(item.pop("counts_json"))
        if "errors_json" in item:
            item["errors"] = json.loads(item.pop("errors_json"))
        return item

    def get_prev_sha256(self) -> str:
        latest = self.get_latest_run()
        return str(latest["snapshot_sha256"]) if latest else GENESIS_HASH

    def record_snapshot(
        self,
        *,
        started_at_utc: str,
        prediction_markets: list[PredictionMarket],
        orderbooks: list[OrderBookSnapshot],
        llm_models: list[LLMModelQuote],
        gpu_offers: list[GPUOffer],
        macro_fx_rates: list[MacroFXRate],
        digital_asset_quotes: list[DigitalAssetQuote],
        rdap_domains: list[RDAPDomainRecord],
        spreads: list[SpreadEvaluation],
        errors: dict[str, str] | None = None,
        run_id: str | None = None,
    ) -> PollRunSummary:
        """Atomically persist one full multi-venue snapshot and chain its SHA-256 digest."""
        run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        completed_at_utc = utc_now_iso()
        errors = errors or {}

        verified_spreads = [s for s in spreads if s.audit_status != AuditVerdict.QUARANTINED]
        quarantined = [s for s in spreads if s.audit_status == AuditVerdict.QUARANTINED]

        counts = {
            "prediction_markets": len(prediction_markets),
            "prediction_orderbooks": len(orderbooks),
            "llm_models": len(llm_models),
            "gpu_offers": len(gpu_offers),
            "macro_fx_rates": len(macro_fx_rates),
            "digital_asset_quotes": len(digital_asset_quotes),
            "rdap_domains": len(rdap_domains),
            "spread_opportunities": len(verified_spreads),
            "quarantined_traps": len(quarantined),
        }

        status = "ok" if not errors else "partial_ok"

        # Build canonical digest payload aligned 1:1 with persisted SQLite columns so verify_hash_chain()
        # can deterministically recompute every run's content hash directly from the database tables.
        canonical_payload = {
            "run_id": run_id,
            "started_at_utc": started_at_utc,
            "completed_at_utc": completed_at_utc,
            "counts": counts,
            "prediction_market_hashes": sorted(
                f"{m.venue}:{m.market_id}:{m.raw_json_sha256}:{m.yes_bid}:{m.yes_ask}"
                for m in prediction_markets
            ),
            "llm_model_keys": sorted(
                f"{m.model_id}:{m.prompt_usd_per_1m:.6f}:{m.completion_usd_per_1m:.6f}"
                for m in llm_models
            ),
            "gpu_offer_keys": sorted(
                f"{g.provider}:{g.offer_id}:{g.gpu_name}:{g.num_gpus}:{g.usd_per_hour:.6f}"
                for g in gpu_offers
            ),
            "macro_fx_keys": sorted(
                f"{f.source}:{f.metric_type}:{f.base_currency}/{f.quote_currency}:{f.rate:.8f}:{f.as_of_date}"
                for f in macro_fx_rates
            ),
            "digital_asset_keys": sorted(
                f"{d.venue}:{d.symbol}/{d.quote_currency}:{d.last_price:.8f}"
                for d in digital_asset_quotes
            ),
            "rdap_keys": sorted(
                f"{r.domain}:{r.expiration_date_utc}" for r in rdap_domains
            ),
            "spread_opportunity_keys": sorted(
                f"{s.arena}:{s.opportunity_key}:{s.audit_status.value}:{s.net_edge_pct:.6f}:{s.executable_notional_usd:.4f}"
                for s in verified_spreads
            ),
            "quarantined_trap_keys": sorted(
                f"{s.arena}:{s.opportunity_key}:{s.trap_category or 'quarantined'}:{s.gross_edge_pct:.6f}"
                for s in quarantined
            ),
        }

        with self.connection() as conn:
            row = conn.execute(
                "SELECT snapshot_sha256 FROM poll_runs ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            prev_sha256 = str(row["snapshot_sha256"]) if row else GENESIS_HASH
            snapshot_sha256 = compute_snapshot_sha256(prev_sha256, canonical_payload)

            conn.execute(
                """
                INSERT INTO poll_runs (
                    run_id, started_at_utc, completed_at_utc, status,
                    counts_json, errors_json, prev_sha256, snapshot_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    started_at_utc,
                    completed_at_utc,
                    status,
                    json.dumps(counts, sort_keys=True),
                    json.dumps(errors, sort_keys=True),
                    prev_sha256,
                    snapshot_sha256,
                ),
            )

            conn.executemany(
                """
                INSERT INTO prediction_markets (
                    run_id, venue, market_id, event_id, question, rules_text,
                    resolution_source, close_time_utc, currency_type,
                    yes_bid, yes_ask, no_bid, no_ask, mid_price,
                    volume_usd, liquidity_usd, status, url,
                    clob_token_ids_json, raw_json_sha256, captured_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        m.venue,
                        m.market_id,
                        m.event_id,
                        m.question,
                        m.rules_text,
                        m.resolution_source,
                        m.close_time_utc,
                        m.currency_type.value,
                        m.yes_bid,
                        m.yes_ask,
                        m.no_bid,
                        m.no_ask,
                        m.mid_price,
                        m.volume_usd,
                        m.liquidity_usd,
                        m.status,
                        m.url,
                        json.dumps(m.clob_token_ids),
                        m.raw_json_sha256,
                        m.captured_at_utc,
                    )
                    for m in prediction_markets
                ],
            )

            conn.executemany(
                """
                INSERT INTO prediction_orderbooks (
                    run_id, venue, market_id, token_side, bids_json, asks_json,
                    best_bid, best_ask, bid_depth_usd, ask_depth_usd, captured_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        ob.venue,
                        ob.market_id,
                        ob.token_side,
                        json.dumps([lvl.model_dump() for lvl in ob.bids]),
                        json.dumps([lvl.model_dump() for lvl in ob.asks]),
                        ob.best_bid,
                        ob.best_ask,
                        ob.bid_depth_usd,
                        ob.ask_depth_usd,
                        ob.captured_at_utc,
                    )
                    for ob in orderbooks
                ],
            )

            conn.executemany(
                """
                INSERT INTO llm_models (
                    run_id, provider, model_id, name, prompt_usd_per_1m,
                    completion_usd_per_1m, context_length, is_open_weight,
                    canonical_family, param_billions_est, min_vram_gb_fp16,
                    min_vram_gb_int4, is_free_tier, captured_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        m.provider,
                        m.model_id,
                        m.name,
                        m.prompt_usd_per_1m,
                        m.completion_usd_per_1m,
                        m.context_length,
                        int(m.is_open_weight),
                        m.canonical_family,
                        m.param_billions_est,
                        m.min_vram_gb_fp16,
                        m.min_vram_gb_int4,
                        int(m.is_free_tier),
                        m.captured_at_utc,
                    )
                    for m in llm_models
                ],
            )

            conn.executemany(
                """
                INSERT INTO gpu_offers (
                    run_id, provider, offer_id, gpu_name, gpu_normalized,
                    num_gpus, vram_gb_total, usd_per_hour, reliability, dlperf,
                    inet_down_mbps, inet_up_mbps, verified, spot_or_ondemand,
                    region, interconnect, captured_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        g.provider,
                        g.offer_id,
                        g.gpu_name,
                        g.gpu_normalized,
                        g.num_gpus,
                        g.vram_gb_total,
                        g.usd_per_hour,
                        g.reliability,
                        g.dlperf,
                        g.inet_down_mbps,
                        g.inet_up_mbps,
                        int(g.verified),
                        g.spot_or_ondemand,
                        g.region,
                        g.interconnect,
                        g.captured_at_utc,
                    )
                    for g in gpu_offers
                ],
            )

            conn.executemany(
                """
                INSERT INTO macro_fx_rates (
                    run_id, source, metric_type, base_currency, quote_currency,
                    rate, as_of_date, captured_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        f.source,
                        f.metric_type,
                        f.base_currency,
                        f.quote_currency,
                        f.rate,
                        f.as_of_date,
                        f.captured_at_utc,
                    )
                    for f in macro_fx_rates
                ],
            )

            conn.executemany(
                """
                INSERT INTO digital_asset_quotes (
                    run_id, venue, symbol, quote_currency, bid, ask,
                    last_price, volume_24h_usd, captured_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        d.venue,
                        d.symbol,
                        d.quote_currency,
                        d.bid,
                        d.ask,
                        d.last_price,
                        d.volume_24h_usd,
                        d.captured_at_utc,
                    )
                    for d in digital_asset_quotes
                ],
            )

            conn.executemany(
                """
                INSERT INTO rdap_domains (
                    run_id, domain, tld, registrar, status_json,
                    registration_date_utc, expiration_date_utc, days_to_expiry,
                    rdap_url, captured_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        r.domain,
                        r.tld,
                        r.registrar,
                        json.dumps(r.status),
                        r.registration_date_utc,
                        r.expiration_date_utc,
                        r.days_to_expiry,
                        r.rdap_url,
                        r.captured_at_utc,
                    )
                    for r in rdap_domains
                ],
            )

            conn.executemany(
                """
                INSERT INTO spread_opportunities (
                    run_id, arena, opportunity_key, title, venue_a, venue_b,
                    instrument_a, instrument_b, gross_edge_pct, fee_drag_pct,
                    slippage_drag_pct, carry_drag_pct, net_edge_pct,
                    annualized_net_yield_pct, executable_notional_usd,
                    audit_status, details_json, captured_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        s.arena,
                        s.opportunity_key,
                        s.title,
                        s.venue_a,
                        s.venue_b,
                        s.instrument_a,
                        s.instrument_b,
                        s.gross_edge_pct,
                        s.fee_drag_pct,
                        s.slippage_drag_pct,
                        s.carry_drag_pct,
                        s.net_edge_pct,
                        s.annualized_net_yield_pct,
                        s.executable_notional_usd,
                        s.audit_status.value,
                        json.dumps(s.details, sort_keys=True),
                        s.captured_at_utc,
                    )
                    for s in verified_spreads
                ],
            )

            conn.executemany(
                """
                INSERT INTO quarantined_traps (
                    run_id, arena, opportunity_key, title, venue_a, venue_b,
                    instrument_a, instrument_b, apparent_gross_edge_pct,
                    trap_category, reasons_json, details_json, captured_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        s.arena,
                        s.opportunity_key,
                        s.title,
                        s.venue_a,
                        s.venue_b,
                        s.instrument_a,
                        s.instrument_b,
                        s.gross_edge_pct,
                        s.trap_category or "quarantined",
                        json.dumps(s.quarantine_reasons),
                        json.dumps(s.details, sort_keys=True),
                        s.captured_at_utc,
                    )
                    for s in quarantined
                ],
            )

        return PollRunSummary(
            run_id=run_id,
            started_at_utc=started_at_utc,
            completed_at_utc=completed_at_utc,
            status=status,
            counts=counts,
            errors=errors,
            prev_sha256=prev_sha256,
            snapshot_sha256=snapshot_sha256,
        )

    def _recompute_run_payload(self, conn: sqlite3.Connection, run_row: sqlite3.Row) -> dict[str, Any]:
        run_id = str(run_row["run_id"])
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

        counts = {
            "prediction_markets": len(pm_rows),
            "prediction_orderbooks": int(ob_cnt),
            "llm_models": len(llm_rows),
            "gpu_offers": len(gpu_rows),
            "macro_fx_rates": len(fx_rows),
            "digital_asset_quotes": len(da_rows),
            "rdap_domains": len(rdap_rows),
            "spread_opportunities": len(spread_rows),
            "quarantined_traps": len(trap_rows),
        }

        return {
            "run_id": run_id,
            "started_at_utc": str(run_row["started_at_utc"]),
            "completed_at_utc": str(run_row["completed_at_utc"]),
            "counts": counts,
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

    def verify_hash_chain(self) -> dict[str, Any]:
        """Verify BOTH unbroken prev_sha256 linkage AND full row-level SHA-256 content recomputation."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT run_id, started_at_utc, completed_at_utc, prev_sha256, snapshot_sha256 FROM poll_runs ORDER BY rowid ASC"
            ).fetchall()

            expected_prev = GENESIS_HASH
            broken_links: list[str] = []
            for row in rows:
                run_id = str(row["run_id"])
                if row["prev_sha256"] != expected_prev:
                    broken_links.append(
                        f"{run_id}: expected prev={expected_prev}, got={row['prev_sha256']}"
                    )
                payload = self._recompute_run_payload(conn, row)
                recomputed = compute_snapshot_sha256(str(row["prev_sha256"]), payload)
                if recomputed != row["snapshot_sha256"]:
                    broken_links.append(
                        f"{run_id}: content hash tamper detected (recomputed={recomputed}, stored={row['snapshot_sha256']})"
                    )
                expected_prev = str(row["snapshot_sha256"])

        return {
            "total_runs": len(rows),
            "chain_valid": len(broken_links) == 0,
            "head_sha256": expected_prev if rows else None,
            "broken_links": broken_links,
        }

    def is_x402_receipt_consumed(self, tx_hash: str) -> bool:
        norm = tx_hash.strip().lower()
        with self.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM x402_consumed_receipts WHERE tx_hash = ?", (norm,)
            ).fetchone()
        return row is not None

    def try_consume_x402_receipt(
        self,
        *,
        tx_hash: str,
        payer: str,
        amount_units: int,
        resource: str,
    ) -> bool:
        """Atomically record a verified Base USDC tx_hash. Returns False if already consumed (replay)."""
        norm = tx_hash.strip().lower()
        try:
            with self.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO x402_consumed_receipts (tx_hash, payer, amount_units, resource, verified_at_utc)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (norm, payer.lower(), int(amount_units), resource, utc_now_iso()),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def record_creem_webhook_event(self, *, event_id: str, event_type: str, payload_sha256: str) -> bool:
        """Idempotently record verified Creem webhook events. Returns False if duplicate."""
        try:
            with self.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO creem_webhook_events (event_id, event_type, payload_sha256, received_at_utc)
                    VALUES (?, ?, ?, ?)
                    """,
                    (event_id, event_type, payload_sha256, utc_now_iso()),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM poll_runs ORDER BY rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["counts"] = json.loads(item.pop("counts_json"))
            item["errors"] = json.loads(item.pop("errors_json"))
            result.append(item)
        return result

    def query_latest_spreads(
        self,
        arena: str | None = None,
        limit: int = 100,
        *,
        prefer_ok: bool = True,
    ) -> list[dict[str, Any]]:
        target = self.get_latest_ok_run() if prefer_ok else self.get_latest_run()
        if not target:
            return []
        run_id = target["run_id"]
        with self.connection() as conn:
            if arena:
                rows = conn.execute(
                    """
                    SELECT * FROM spread_opportunities
                    WHERE run_id = ? AND arena = ?
                    ORDER BY net_edge_pct DESC LIMIT ?
                    """,
                    (run_id, arena, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM spread_opportunities
                    WHERE run_id = ?
                    ORDER BY net_edge_pct DESC LIMIT ?
                    """,
                    (run_id, limit),
                ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["details"] = json.loads(item.pop("details_json"))
            out.append(item)
        return out

    def query_latest_traps(
        self,
        arena: str | None = None,
        limit: int = 100,
        *,
        prefer_ok: bool = True,
    ) -> list[dict[str, Any]]:
        target = self.get_latest_ok_run() if prefer_ok else self.get_latest_run()
        if not target:
            return []
        run_id = target["run_id"]
        with self.connection() as conn:
            if arena:
                rows = conn.execute(
                    """
                    SELECT * FROM quarantined_traps
                    WHERE run_id = ? AND arena = ?
                    ORDER BY apparent_gross_edge_pct DESC LIMIT ?
                    """,
                    (run_id, arena, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM quarantined_traps
                    WHERE run_id = ?
                    ORDER BY apparent_gross_edge_pct DESC LIMIT ?
                    """,
                    (run_id, limit),
                ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["reasons"] = json.loads(item.pop("reasons_json"))
            item["details"] = json.loads(item.pop("details_json"))
            out.append(item)
        return out

    def query_latest_counts_by_venue(self, *, prefer_ok: bool = True) -> dict[str, Any]:
        target = self.get_latest_ok_run() if prefer_ok else self.get_latest_run()
        if not target:
            return {}
        run_id = target["run_id"]
        with self.connection() as conn:
            pm_rows = conn.execute(
                "SELECT venue, COUNT(*) as cnt FROM prediction_markets WHERE run_id = ? GROUP BY venue",
                (run_id,),
            ).fetchall()
            gpu_rows = conn.execute(
                "SELECT provider, COUNT(*) as cnt FROM gpu_offers WHERE run_id = ? GROUP BY provider",
                (run_id,),
            ).fetchall()
            da_rows = conn.execute(
                "SELECT venue, COUNT(*) as cnt FROM digital_asset_quotes WHERE run_id = ? GROUP BY venue",
                (run_id,),
            ).fetchall()
            fx_rows = conn.execute(
                "SELECT source, metric_type, COUNT(*) as cnt FROM macro_fx_rates WHERE run_id = ? GROUP BY source, metric_type",
                (run_id,),
            ).fetchall()
            llm_cnt = conn.execute(
                "SELECT COUNT(*) FROM llm_models WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            llm_open_cnt = conn.execute(
                "SELECT COUNT(*) FROM llm_models WHERE run_id = ? AND is_open_weight = 1", (run_id,)
            ).fetchone()[0]
            ob_cnt = conn.execute(
                "SELECT COUNT(*) FROM prediction_orderbooks WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            rdap_cnt = conn.execute(
                "SELECT COUNT(*) FROM rdap_domains WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
        return {
            "run_id": run_id,
            "prediction_markets_by_venue": {r["venue"]: r["cnt"] for r in pm_rows},
            "prediction_orderbooks": ob_cnt,
            "llm_models_total": llm_cnt,
            "llm_models_open_weight": llm_open_cnt,
            "gpu_offers_by_provider": {r["provider"]: r["cnt"] for r in gpu_rows},
            "macro_fx_by_source": [dict(r) for r in fx_rows],
            "digital_assets_by_venue": {r["venue"]: r["cnt"] for r in da_rows},
            "rdap_domains": rdap_cnt,
        }

    def query_latest_llm_models(
        self,
        *,
        prefer_ok: bool = True,
    ) -> tuple[dict[str, Any] | None, list[LLMModelQuote]]:
        """Return (run_row, list[LLMModelQuote]) for the latest snapshot without mutating ledger state."""
        target = self.get_latest_ok_run() if prefer_ok else self.get_latest_run()
        if not target:
            return None, []
        run_id = str(target["run_id"])
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT provider, model_id, name, prompt_usd_per_1m, completion_usd_per_1m,
                       context_length, is_open_weight, canonical_family, param_billions_est,
                       min_vram_gb_fp16, min_vram_gb_int4, is_free_tier, captured_at_utc
                FROM llm_models
                WHERE run_id = ?
                ORDER BY id ASC
                """,
                (run_id,),
            ).fetchall()
        models = [
            LLMModelQuote(
                provider=str(r["provider"]),
                model_id=str(r["model_id"]),
                name=str(r["name"]),
                prompt_usd_per_1m=float(r["prompt_usd_per_1m"]),
                completion_usd_per_1m=float(r["completion_usd_per_1m"]),
                context_length=int(r["context_length"]),
                is_open_weight=bool(r["is_open_weight"]),
                canonical_family=str(r["canonical_family"]),
                param_billions_est=float(r["param_billions_est"]) if r["param_billions_est"] is not None else None,
                min_vram_gb_fp16=float(r["min_vram_gb_fp16"]) if r["min_vram_gb_fp16"] is not None else None,
                min_vram_gb_int4=float(r["min_vram_gb_int4"]) if r["min_vram_gb_int4"] is not None else None,
                is_free_tier=bool(r["is_free_tier"]),
                captured_at_utc=str(r["captured_at_utc"]),
            )
            for r in rows
        ]
        return target, models
