"""Read-only Arbitrage-AnyPrice FastAPI Terminal, JSON API, MCP Server & x402/Creem Feed.

Strictly zero-custody, zero automated order placement, zero individualized financial advice.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.connectors.http_client import raw_json_sha256
from arbitrage_anyprice.engine.backtester import (
    compute_spread_decay_backtest,
    export_backtest_csv,
)
from arbitrage_anyprice.engine.pareto_frontier import detect_openrouter_pareto_frontier
from arbitrage_anyprice.mcp_server import handle_mcp_request
from arbitrage_anyprice.models import FeedGuardStatus, LiveFeedReceipt
from arbitrage_anyprice.server.billing import (
    ReceiptFetcher,
    build_x402_payment_required_manifest,
    get_billing_plans,
    verify_creem_webhook_hmac,
    verify_x402_payment,
)
from arbitrage_anyprice.storage.ledger import SnapshotLedger


def create_app(
    config: AppConfig | None = None,
    *,
    x402_receipt_fetcher: ReceiptFetcher | None = None,
) -> FastAPI:
    cfg = config or AppConfig()
    ledger = SnapshotLedger(cfg.resolved_db_path())
    static_dir = cfg.project_root / "static"

    app = FastAPI(
        title="Arbitrage-AnyPrice Terminal",
        version="0.2.0",
        description=(
            "Strictly read-only cross-market pricing inefficiency, GPU-vs-API compute arbitrage, "
            "and prediction-market Resolution-Rule Firewall terminal with SQLite WAL SHA-256 ledger."
        ),
    )

    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    # SEC-05: Defense-in-depth HTTP security headers on all terminal & API responses
    @app.middleware("http")
    async def add_security_headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'",
        )
        return response

    def _latest_risk_free_rate() -> dict[str, Any] | None:
        target = ledger.get_latest_ok_run()
        if not target:
            return None
        with ledger.connection() as conn:
            row = conn.execute(
                """
                SELECT source, rate, as_of_date FROM macro_fx_rates
                WHERE run_id = ? AND metric_type = 'RISK_FREE_RATE'
                ORDER BY id DESC LIMIT 1
                """,
                (target["run_id"],),
            ).fetchone()
            if not row:
                row = conn.execute(
                    """
                    SELECT source, rate, as_of_date FROM macro_fx_rates
                    WHERE metric_type = 'RISK_FREE_RATE'
                    ORDER BY id DESC LIMIT 1
                    """
                ).fetchone()
        return dict(row) if row else None

    @app.get("/", include_in_schema=False)
    async def index() -> Any:
        index_html = static_dir / "index.html"
        if index_html.exists():
            return FileResponse(str(index_html))
        return {"service": "arbitrage-anyprice", "status": "ok", "docs": "/docs"}

    @app.get("/health")
    async def health() -> dict[str, Any]:
        chain = ledger.verify_hash_chain()
        latest = ledger.get_latest_run()
        display = ledger.get_latest_ok_run()
        status_counts = ledger.get_run_status_counts()
        return {
            "status": "ok",
            "version": "0.2.0",
            "posture": "ZERO_CUSTODY_READ_ONLY_ANALYTICS",
            "pragmas": ledger.get_pragmas(),
            "hash_chain": chain,
            "ok_runs": status_counts["ok_runs"],
            "partial_ok_runs": status_counts["partial_ok_runs"],
            "latest_run_id": latest["run_id"] if latest else None,
            "display_run_id": display["run_id"] if display else None,
            "latest_completed_at_utc": latest["completed_at_utc"] if latest else None,
        }

    @app.get("/api/v1/summary")
    async def api_summary() -> dict[str, Any]:
        latest_raw = ledger.get_latest_run()
        display_raw = ledger.get_latest_ok_run()
        latest_parsed = ledger.parse_run_row(latest_raw)
        display_parsed = ledger.parse_run_row(display_raw)
        chain = ledger.verify_hash_chain()
        status_counts = ledger.get_run_status_counts()
        venue_counts = ledger.query_latest_counts_by_venue(prefer_ok=True)
        runs = ledger.list_runs(limit=10)
        backtest = compute_spread_decay_backtest(ledger)
        return {
            "service": "Arbitrage-AnyPrice",
            "version": "0.2.0",
            "posture": "Strictly read-only market analytics; $0 custody; zero automated order execution.",
            "hash_chain": chain,
            "ok_runs": status_counts["ok_runs"],
            "partial_ok_runs": status_counts["partial_ok_runs"],
            "latest_run": latest_parsed,
            "display_run_id": display_parsed["run_id"] if display_parsed else None,
            "display_run": display_parsed,
            "venue_breakdown": venue_counts,
            "risk_free_rate": _latest_risk_free_rate(),
            "capture_span_hours": backtest["capture_span_hours"],
            "recent_runs_count": len(runs),
            "db_path": str(ledger.db_path.name),
            "has_snapshot": latest_raw is not None,
        }

    @app.get("/api/v1/spreads")
    async def api_spreads(
        arena: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        spreads = ledger.query_latest_spreads(arena=arena, limit=limit, prefer_ok=True)
        latest = ledger.get_latest_run()
        display = ledger.get_latest_ok_run()
        return {
            "run_id": display["run_id"] if display else None,
            "display_run_id": display["run_id"] if display else None,
            "latest_run_id": latest["run_id"] if latest else None,
            "snapshot_sha256": display["snapshot_sha256"] if display else None,
            "head_sha256": latest["snapshot_sha256"] if latest else None,
            "count": len(spreads),
            "spreads": spreads,
        }

    @app.get("/api/v1/traps")
    async def api_traps(
        arena: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        traps = ledger.query_latest_traps(arena=arena, limit=limit, prefer_ok=True)
        latest = ledger.get_latest_run()
        display = ledger.get_latest_ok_run()
        return {
            "run_id": display["run_id"] if display else None,
            "display_run_id": display["run_id"] if display else None,
            "latest_run_id": latest["run_id"] if latest else None,
            "snapshot_sha256": display["snapshot_sha256"] if display else None,
            "head_sha256": latest["snapshot_sha256"] if latest else None,
            "count": len(traps),
            "quarantined_traps": traps,
        }

    @app.get("/api/v1/backtest.json")
    async def api_backtest_json(arena: str | None = Query(default=None)) -> dict[str, Any]:
        return compute_spread_decay_backtest(ledger, arena=arena)

    @app.get("/api/v1/backtest.csv")
    async def api_backtest_csv(arena: str | None = Query(default=None)) -> PlainTextResponse:
        csv_text = export_backtest_csv(ledger, arena=arena)
        return PlainTextResponse(
            content=csv_text,
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=backtest_audit.csv"},
        )

    @app.get("/api/v1/pareto/openrouter")
    async def api_pareto_openrouter(
        open_weight_only: bool = Query(default=False),
        max_age_seconds: int = Query(default=3600, ge=1, le=86400),
        prompt_to_completion_ratio: float = Query(default=3.0, gt=0.0, le=100.0),
    ) -> dict[str, Any]:
        run_row, models = ledger.query_latest_llm_models(prefer_ok=True)
        if not run_row or not models:
            receipt = LiveFeedReceipt(
                feed_name="openrouter_models",
                source_url=f"sqlite://{ledger.db_path.name}",
                http_status=200,
                raw_bytes_len=0,
                raw_body_sha256="0" * 64,
                canonical_json_sha256="",
                malformed=True,
                guard_status=FeedGuardStatus.MALFORMED_FEED,
                guard_reasons=["No OpenRouter LLM snapshot recorded in SQLite ledger."],
            )
            result = detect_openrouter_pareto_frontier(
                [],
                receipt=receipt,
                open_weight_only=open_weight_only,
                prompt_to_completion_ratio=prompt_to_completion_ratio,
                max_feed_age_seconds=max_age_seconds,
            )
            return {
                "run_id": run_row["run_id"] if run_row else None,
                "snapshot_sha256": run_row["snapshot_sha256"] if run_row else None,
                "receipt": receipt.model_dump(mode="json"),
                "pareto": result.model_dump(mode="json"),
            }

        canonical_sha = raw_json_sha256([m.model_dump(mode="json") for m in models])
        snapshot_sha = str(run_row["snapshot_sha256"])
        receipt = LiveFeedReceipt(
            feed_name="openrouter_models",
            source_url=f"sqlite://{ledger.db_path.name}#{run_row['run_id']}",
            http_status=200,
            content_type="application/sqlite",
            raw_bytes_len=len(models),
            raw_body_sha256=snapshot_sha,
            canonical_json_sha256=canonical_sha,
            fetched_at_utc=str(run_row["completed_at_utc"]),
            feed_as_of_utc=str(run_row["completed_at_utc"]),
            item_count=len(models),
            guard_status=FeedGuardStatus.VERIFIED,
        )
        result = detect_openrouter_pareto_frontier(
            models,
            receipt=receipt,
            open_weight_only=open_weight_only,
            prompt_to_completion_ratio=prompt_to_completion_ratio,
            max_feed_age_seconds=max_age_seconds,
        )
        return {
            "run_id": run_row["run_id"],
            "snapshot_sha256": snapshot_sha,
            "receipt": receipt.model_dump(mode="json"),
            "pareto": result.model_dump(mode="json"),
        }

    @app.get("/api/v1/billing/plans")
    async def api_billing_plans() -> dict[str, Any]:
        return get_billing_plans()

    MAX_CREEM_WEBHOOK_BYTES = 256 * 1024

    @app.post("/api/v1/billing/creem/webhook")
    async def api_creem_webhook(request: Request) -> JSONResponse:
        raw_body = await request.body()
        # SEC-03: Reject oversized webhook payloads (>256 KB) before HMAC/JSON processing
        if len(raw_body) > MAX_CREEM_WEBHOOK_BYTES:
            return JSONResponse(
                status_code=413,
                content={"error": "Webhook payload exceeds maximum allowed size (256 KB)."},
            )
        sig = request.headers.get("creem-signature") or request.headers.get("x-creem-signature")
        ok, status_code, detail = verify_creem_webhook_hmac(raw_body, sig)
        if not ok:
            return JSONResponse(status_code=status_code, content={"error": detail})

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="Invalid JSON payload.")

        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Expected JSON object payload.")

        payload_sha = hashlib.sha256(raw_body).hexdigest()
        # SEC-03: Strip whitespace event IDs so {"id": "   "} falls back to unique payload SHA-256
        raw_id = payload.get("id") if payload.get("id") is not None else payload.get("event_id")
        cleaned_id = raw_id.strip() if isinstance(raw_id, str) else ""
        event_id = cleaned_id if cleaned_id else f"sha256:{payload_sha[:24]}"
        event_type = str(payload.get("eventType") or payload.get("type") or "unknown").strip() or "unknown"
        is_new = ledger.record_creem_webhook_event(
            event_id=event_id,
            event_type=event_type,
            payload_sha256=payload_sha,
        )
        return JSONResponse(
            status_code=200,
            content={
                "status": "accepted" if is_new else "duplicate_ignored",
                "event_id": event_id,
                "event_type": event_type,
                "payload_sha256": payload_sha,
            },
        )

    async def _handle_x402_gate(request: Request, description: str) -> JSONResponse | dict[str, Any]:
        payment_header = request.headers.get("X-PAYMENT")
        if not payment_header:
            return JSONResponse(
                status_code=402,
                content=build_x402_payment_required_manifest(str(request.url), description),
            )
        ver = await verify_x402_payment(
            payment_header=payment_header,
            resource=str(request.url.path),
            ledger=ledger,
            receipt_fetcher=x402_receipt_fetcher,
        )
        if not ver.ok:
            return JSONResponse(
                status_code=ver.http_status,
                content={
                    "x402Version": 1,
                    "error": ver.code,
                    "detail": ver.message,
                },
            )
        return ver.model_dump()

    @app.get("/api/v1/x402/spreads")
    async def api_x402_spreads(
        request: Request,
        arena: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> JSONResponse:
        gate = await _handle_x402_gate(
            request,
            "Arbitrage-AnyPrice live verified cross-market spread query ($0.01 USDC on Base)",
        )
        if isinstance(gate, JSONResponse):
            return gate
        spreads = ledger.query_latest_spreads(arena=arena, limit=limit, prefer_ok=True)
        latest = ledger.get_latest_run()
        display = ledger.get_latest_ok_run()
        return JSONResponse(
            status_code=200,
            content={
                "payment_receipt": gate,
                "run_id": display["run_id"] if display else None,
                "display_run_id": display["run_id"] if display else None,
                "latest_run_id": latest["run_id"] if latest else None,
                "snapshot_sha256": display["snapshot_sha256"] if display else None,
                "head_sha256": latest["snapshot_sha256"] if latest else None,
                "count": len(spreads),
                "spreads": spreads,
            },
        )

    @app.get("/api/v1/x402/backtest")
    async def api_x402_backtest(
        request: Request,
        arena: str | None = Query(default=None),
    ) -> JSONResponse:
        gate = await _handle_x402_gate(
            request,
            "Arbitrage-AnyPrice historical spread-decay backtest & SHA-256 audit ($0.01 USDC on Base)",
        )
        if isinstance(gate, JSONResponse):
            return gate
        backtest = compute_spread_decay_backtest(ledger, arena=arena)
        return JSONResponse(
            status_code=200,
            content={
                "payment_receipt": gate,
                "backtest": backtest,
            },
        )

    @app.post("/mcp")
    async def mcp_jsonrpc(request: Request) -> JSONResponse:
        """Spec-compliant JSON-RPC 2.0 MCP HTTP endpoint exposing 6 read-only quant & firewall tools."""
        raw = await request.body()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                status_code=200,
                content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
            )
        result = handle_mcp_request(payload, ledger)
        if result is None:
            return JSONResponse(status_code=204, content=None)
        return JSONResponse(status_code=200, content=result)

    return app


def main_cli() -> None:
    parser = argparse.ArgumentParser(description="Run Arbitrage-AnyPrice FastAPI terminal server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--db", type=str, default=None)
    args = parser.parse_args()

    cfg = AppConfig(
        db_path=Path(args.db) if args.db else None,
        server_host=args.host,
        server_port=args.port,
    )
    app = create_app(cfg)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main_cli()
