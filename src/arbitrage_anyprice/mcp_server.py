"""Spec-compliant Model Context Protocol (MCP) JSON-RPC 2.0 handler + standalone stdio server.

Exposes 6 strictly read-only quantitative analytics & firewall tools:
  1. get_verified_spreads
  2. get_quarantined_traps
  3. get_backtest_summary
  4. audit_resolution_equivalence
  5. calculate_gpu_vs_api_arbitrage
  6. verify_ledger_integrity
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.engine.backtester import compute_spread_decay_backtest
from arbitrage_anyprice.engine.compute_arb import evaluate_gpu_vs_llm_compute_arb
from arbitrage_anyprice.engine.resolution_auditor import audit_resolution_equivalence
from arbitrage_anyprice.models import GPUOffer, LLMModelQuote, PredictionMarket
from arbitrage_anyprice.storage.ledger import SnapshotLedger

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "arbitrage-anyprice-mcp", "version": "0.2.0"}

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_verified_spreads",
        "description": "List latest verified & advisory cross-market prediction, compute, and FX spreads from the live SQLite WAL ledger.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "arena": {
                    "type": "string",
                    "description": "Optional arena filter (prediction_cross_venue, compute_gpu_vs_api, compute_spot_vs_hyperscaler, fx_crypto_cross_rail)",
                },
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 200},
            },
        },
    },
    {
        "name": "get_quarantined_traps",
        "description": "List phantom arbitrage traps blocked by the Resolution-Rule Firewall, slippage/carry gate, or VRAM/host realism checks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "arena": {"type": "string"},
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 200},
            },
        },
    },
    {
        "name": "get_backtest_summary",
        "description": "Return historical snapshot decay, spread half-life, fill persistence, and deep SHA-256 chain verification summary.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "arena": {"type": "string"},
            },
        },
    },
    {
        "name": "audit_resolution_equivalence",
        "description": "Run the Gen-2 Fail-Closed Resolution-Rule Equivalence Firewall on two user-supplied prediction contract specifications.",
        "inputSchema": {
            "type": "object",
            "required": ["market_a", "market_b"],
            "properties": {
                "market_a": {"type": "object", "description": "PredictionMarket fields (venue, market_id, question, rules_text, resolution_source, close_time_utc, currency_type, status)"},
                "market_b": {"type": "object", "description": "Second PredictionMarket fields"},
                "max_cutoff_delta_hours": {"type": "number", "default": 0.25},
            },
        },
    },
    {
        "name": "calculate_gpu_vs_api_arbitrage",
        "description": "Run deterministic Gen-2 GPU spot vs LLM token API arbitrage math with hard VRAM physics, utilization ceiling, reliability haircut, and 3:1 prompt:completion mix.",
        "inputSchema": {
            "type": "object",
            "required": ["gpu", "model"],
            "properties": {
                "gpu": {"type": "object", "description": "GPUOffer fields (provider, offer_id, gpu_name, num_gpus, vram_gb_total, usd_per_hour, reliability, inet_down_mbps, verified, interconnect)"},
                "model": {"type": "object", "description": "LLMModelQuote fields (model_id, name, prompt_usd_per_1m, completion_usd_per_1m, is_open_weight, param_billions_est)"},
                "quantization": {"type": "string", "default": "int4", "enum": ["fp16", "bf16", "fp8", "int4"]},
                "utilization": {"type": "number", "default": 0.40},
                "prompt_to_completion_ratio": {"type": "number", "default": 3.0},
            },
        },
    },
    {
        "name": "verify_ledger_integrity",
        "description": "Execute deep row-level SHA-256 content recomputation and hash-chain verification across all poll_runs in the SQLite WAL snapshot ledger.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _text_result(req_id: Any, data: Any, *, is_error: bool = False) -> dict[str, Any]:
    res: dict[str, Any] = {
        "content": [{"type": "text", "text": json.dumps(data, sort_keys=True)}],
    }
    if is_error:
        res["isError"] = True
    return {"jsonrpc": "2.0", "id": req_id, "result": res}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_mcp_request(payload: Any, ledger: SnapshotLedger) -> dict[str, Any] | None:
    """Process one MCP JSON-RPC 2.0 message. Returns None for JSON-RPC notifications (no id)."""
    if not isinstance(payload, dict):
        return _rpc_error(None, -32600, "Invalid Request: expected JSON object")

    req_id = payload.get("id")
    method = payload.get("method")
    if not isinstance(method, str) or not method:
        return _rpc_error(req_id, -32600, "Invalid Request: missing method")

    # JSON-RPC notification (e.g., notifications/initialized) produces no response
    if method.startswith("notifications/") and "id" not in payload:
        return None

    params = payload.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _rpc_error(req_id, -32602, "Invalid params: expected JSON object")

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "serverInfo": SERVER_INFO,
                "capabilities": {"tools": {}},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": MCP_TOOLS},
        }

    if method == "tools/call":
        tool_name = params.get("name")
        tool_args = params.get("arguments") or {}
        if not isinstance(tool_name, str) or not isinstance(tool_args, dict):
            return _rpc_error(req_id, -32602, "Invalid tools/call parameters")

        try:
            if tool_name == "get_verified_spreads":
                raw_lim = int(tool_args.get("limit", 25))
                limit = max(1, min(200, raw_lim))
                arena = tool_args.get("arena")
                data = ledger.query_latest_spreads(arena=str(arena) if arena else None, limit=limit)
                return _text_result(req_id, {"count": len(data), "spreads": data})

            if tool_name == "get_quarantined_traps":
                raw_lim = int(tool_args.get("limit", 25))
                limit = max(1, min(200, raw_lim))
                arena = tool_args.get("arena")
                data = ledger.query_latest_traps(arena=str(arena) if arena else None, limit=limit)
                return _text_result(req_id, {"count": len(data), "quarantined_traps": data})

            if tool_name == "get_backtest_summary":
                arena = tool_args.get("arena")
                data = compute_spread_decay_backtest(ledger, arena=str(arena) if arena else None)
                return _text_result(req_id, data)

            if tool_name == "audit_resolution_equivalence":
                ma_raw = tool_args.get("market_a")
                mb_raw = tool_args.get("market_b")
                if not isinstance(ma_raw, dict) or not isinstance(mb_raw, dict):
                    return _text_result(req_id, {"error": "market_a and market_b must be objects"}, is_error=True)
                ma = PredictionMarket.model_validate(ma_raw)
                mb = PredictionMarket.model_validate(mb_raw)
                max_delta = float(tool_args.get("max_cutoff_delta_hours", 0.25))
                if not math.isfinite(max_delta) or max_delta < 0.0 or max_delta > 24.0:
                    return _text_result(
                        req_id,
                        {"error": "max_cutoff_delta_hours must be finite and within [0.0, 24.0]"},
                        is_error=True,
                    )
                audit = audit_resolution_equivalence(ma, mb, max_cutoff_delta_hours=max_delta)
                return _text_result(req_id, audit.model_dump())

            if tool_name == "calculate_gpu_vs_api_arbitrage":
                gpu_raw = tool_args.get("gpu")
                model_raw = tool_args.get("model")
                if not isinstance(gpu_raw, dict) or not isinstance(model_raw, dict):
                    return _text_result(req_id, {"error": "gpu and model must be objects"}, is_error=True)
                gpu = GPUOffer.model_validate(gpu_raw)
                model = LLMModelQuote.model_validate(model_raw)
                quant = str(tool_args.get("quantization", "int4"))
                util = float(tool_args.get("utilization", 0.40))
                ratio = float(tool_args.get("prompt_to_completion_ratio", 3.0))
                if not math.isfinite(ratio) or ratio <= 0.0 or ratio > 100.0:
                    return _text_result(
                        req_id,
                        {"error": "prompt_to_completion_ratio must be finite and within (0.0, 100.0]"},
                        is_error=True,
                    )
                if not math.isfinite(util) or util <= 0.0:
                    return _text_result(
                        req_id,
                        {"error": "utilization must be finite and > 0.0"},
                        is_error=True,
                    )
                ev = evaluate_gpu_vs_llm_compute_arb(
                    gpu=gpu,
                    model=model,
                    quantization=quant,
                    utilization=util,
                    prompt_to_completion_ratio=ratio,
                )
                return _text_result(req_id, ev.model_dump())

            if tool_name == "verify_ledger_integrity":
                chain = ledger.verify_hash_chain()
                pragmas = ledger.get_pragmas()
                return _text_result(req_id, {"pragmas": pragmas, "hash_chain": chain})

            return _rpc_error(req_id, -32601, f"Unknown tool: {tool_name}")
        except (ValidationError, ValueError, TypeError) as exc:
            return _text_result(req_id, {"error": str(exc)}, is_error=True)

    return _rpc_error(req_id, -32601, f"Unsupported MCP method: {method}")


def run_stdio_server(ledger: SnapshotLedger) -> None:
    """Line-delimited JSON-RPC 2.0 MCP stdio server (standard MCP client transport)."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = _rpc_error(None, -32700, f"Parse error: {exc}")
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_mcp_request(payload, ledger)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


def main_cli() -> None:
    parser = argparse.ArgumentParser(description="Arbitrage-AnyPrice standalone MCP stdio server")
    parser.add_argument("--db", type=str, default=None, help="Override SQLite WAL ledger path")
    args = parser.parse_args()
    cfg = AppConfig(db_path=Path(args.db) if args.db else None)
    ledger = SnapshotLedger(cfg.resolved_db_path())
    run_stdio_server(ledger)


if __name__ == "__main__":
    main_cli()
