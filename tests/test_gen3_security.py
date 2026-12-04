"""Gen-3 Hostile Security & Protocol Adversarial Test Suite (MCP, x402 Base USDC, Creem HMAC, XSS, CSV Injection, Report Verifier).

Author: @hostile-redteam
Target: Gen-3 public surface (mcp_server.py, server/billing.py, server/app.py, static/index.html,
        engine/backtester.py, scripts/verify_report.py)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.engine.backtester import export_backtest_csv
from arbitrage_anyprice.mcp_server import handle_mcp_request
from arbitrage_anyprice.models import AuditVerdict, PredictionMarket, SpreadEvaluation
from arbitrage_anyprice.server.app import create_app
from arbitrage_anyprice.server.billing import (
    BASE_USDC_CONTRACT,
    ERC20_TRANSFER_TOPIC,
    PENDING_WALLET_SENTINEL,
)
from arbitrage_anyprice.storage.ledger import SnapshotLedger

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASE_NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
VALID_WALLET = "0x1111111111111111111111111111111111111111"
PAYER_ADDR = "0x2222222222222222222222222222222222222222"
TX_HASH_1 = "0x" + "ab" * 32
TX_HASH_2 = "0x" + "cd" * 32


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _pad_topic_addr(addr: str) -> str:
    return "0x" + ("0" * 24) + addr.lower().removeprefix("0x")


def _encode_uint256(val: int) -> str:
    return "0x" + f"{val:064x}"


def _make_usdc_receipt(
    *,
    tx_hash: str | None = TX_HASH_1,
    status: str = "0x1",
    token_contract: str = BASE_USDC_CONTRACT,
    to_addr: str = VALID_WALLET,
    from_addr: str = PAYER_ADDR,
    amount_units: int = 10_000,
    removed: bool = False,
    extra_topics: list[str] | None = None,
    raw_data: str | None = None,
) -> dict[str, Any]:
    topics = [ERC20_TRANSFER_TOPIC, _pad_topic_addr(from_addr), _pad_topic_addr(to_addr)]
    if extra_topics:
        topics.extend(extra_topics)
    log: dict[str, Any] = {
        "address": token_contract,
        "topics": topics,
        "data": raw_data if raw_data is not None else _encode_uint256(amount_units),
        "removed": removed,
    }
    receipt: dict[str, Any] = {
        "status": status,
        "logs": [log],
    }
    if tx_hash is not None:
        receipt["transactionHash"] = tx_hash
    return receipt


def _seed_temp_ledger(db_path: Path, title: str = "Clean Spread") -> SnapshotLedger:
    ledger = SnapshotLedger(db_path)
    pm = PredictionMarket(
        venue="polymarket",
        market_id="pm-sec-1",
        question=title,
        rules_text="Resolves YES if official Federal Reserve FOMC cuts target upper bound by 25bps.",
        resolution_source="Federal Reserve FOMC",
        close_time_utc=_iso(BASE_NOW + timedelta(days=10)),
        captured_at_utc=_iso(BASE_NOW),
    )
    sp = SpreadEvaluation(
        arena="compute_gpu_vs_api",
        opportunity_key="vastai:1||openrouter:llama||int4",
        title=title,
        venue_a="vastai",
        venue_b="openrouter",
        instrument_a="1x H100 SXM",
        instrument_b="meta-llama/llama-3.3-70b-instruct",
        gross_edge_pct=30.0,
        fee_drag_pct=5.0,
        net_edge_pct=25.0,
        executable_notional_usd=1000.0,
        audit_status=AuditVerdict.ADVISORY_COMPUTE,
        captured_at_utc=_iso(BASE_NOW),
    )
    ledger.record_snapshot(
        started_at_utc=_iso(BASE_NOW),
        prediction_markets=[pm],
        orderbooks=[],
        llm_models=[],
        gpu_offers=[],
        macro_fx_rates=[],
        digital_asset_quotes=[],
        rdap_domains=[],
        spreads=[sp],
    )
    return ledger


# =============================================================================
# 1. MCP STDIO & HTTP SPEC COMPLIANCE + REMOTE DOS / FIREWALL HARDENING (4 tests)
# =============================================================================


class TestMcpSecurityAndSpec:
    @pytest.mark.asyncio
    async def test_mcp_stdio_and_http_spec_compliant_6_tools_and_notifications(self, tmp_path: Path) -> None:
        db = tmp_path / "mcp.sqlite3"
        _seed_temp_ledger(db)
        app = create_app(AppConfig(db_path=db))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # initialize
            r_init = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            assert r_init.status_code == 200
            assert r_init.json()["result"]["serverInfo"]["name"] == "arbitrage-anyprice-mcp"

            # JSON-RPC notification -> 204 No Content
            r_notif = await client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
            assert r_notif.status_code == 204

            # tools/list -> all 6 read-only tools
            r_list = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tools = r_list.json()["result"]["tools"]
            names = {t["name"] for t in tools}
            assert names == {
                "get_verified_spreads",
                "get_quarantined_traps",
                "get_backtest_summary",
                "audit_resolution_equivalence",
                "calculate_gpu_vs_api_arbitrage",
                "verify_ledger_integrity",
            }

            # Every tool call must emit spec-compliant {"type": "text", "text": "<json>"}
            for call_id, name, args in (
                (3, "get_verified_spreads", {"limit": 5}),
                (4, "get_quarantined_traps", {"limit": 5}),
                (5, "get_backtest_summary", {}),
                (6, "verify_ledger_integrity", {}),
                (
                    7,
                    "audit_resolution_equivalence",
                    {
                        "market_a": {
                            "venue": "polymarket",
                            "market_id": "a",
                            "question": "Test?",
                            "rules_text": "",
                            "close_time_utc": _iso(BASE_NOW + timedelta(days=5)),
                        },
                        "market_b": {
                            "venue": "kalshi",
                            "market_id": "b",
                            "question": "Test?",
                            "rules_text": "",
                            "close_time_utc": _iso(BASE_NOW + timedelta(days=5)),
                        },
                    },
                ),
                (
                    8,
                    "calculate_gpu_vs_api_arbitrage",
                    {
                        "gpu": {
                            "provider": "vastai",
                            "offer_id": "g1",
                            "gpu_name": "RTX 4090",
                            "num_gpus": 1,
                            "vram_gb_total": 24.0,
                            "usd_per_hour": 0.35,
                            "reliability": 0.99,
                            "inet_down_mbps": 500.0,
                            "verified": True,
                        },
                        "model": {
                            "model_id": "meta-llama/llama-3.3-70b-instruct",
                            "name": "Llama 70B",
                            "prompt_usd_per_1m": 0.59,
                            "completion_usd_per_1m": 0.79,
                            "is_open_weight": True,
                            "param_billions_est": 70.0,
                        },
                        "quantization": "fp16",
                    },
                ),
            ):
                r_call = await client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": call_id, "method": "tools/call", "params": {"name": name, "arguments": args}},
                )
                assert r_call.status_code == 200
                content = r_call.json()["result"]["content"]
                assert isinstance(content, list) and len(content) == 1
                assert content[0]["type"] == "text"
                parsed = json.loads(content[0]["text"])
                assert isinstance(parsed, dict)
                if name == "audit_resolution_equivalence":
                    assert parsed["verdict"] == "QUARANTINED"
                if name == "calculate_gpu_vs_api_arbitrage":
                    assert parsed["audit_status"] == "QUARANTINED"
                    assert parsed["trap_category"] == "VRAM_OOM"
                if name == "verify_ledger_integrity":
                    assert parsed["hash_chain"]["chain_valid"] is True

    def test_mcp_stdio_subprocess_end_to_end(self, tmp_path: Path) -> None:
        db = tmp_path / "stdio.sqlite3"
        _seed_temp_ledger(db)
        mcp_bin = Path(sys.executable).parent / "arbitrage-anyprice-mcp"
        assert mcp_bin.exists(), f"Missing console script {mcp_bin}"

        stdin_lines = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                "{broken json",
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "verify_ledger_integrity", "arguments": {}}}),
            ]
        ) + "\n"
        proc = subprocess.run(
            [str(mcp_bin), "--db", str(db)],
            input=stdin_lines,
            text=True,
            capture_output=True,
            timeout=15,
            check=True,
        )
        out_lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
        # 3 responses (notification produces NO output line)
        assert len(out_lines) == 3
        assert out_lines[0]["id"] == 1 and "protocolVersion" in out_lines[0]["result"]
        assert out_lines[1]["error"]["code"] == -32700  # JSON parse error
        verify_data = json.loads(out_lines[2]["result"]["content"][0]["text"])
        assert verify_data["hash_chain"]["chain_valid"] is True

    def test_mcp_dos_zero_division_and_nan_and_cutoff_bypass_hardening(self, tmp_path: Path) -> None:
        """SEC-02: Hostile MCP inputs (ratio=-1.0 ZeroDivisionError, NaN/inf, huge max_cutoff_delta_hours)
        MUST NOT crash with unhandled exceptions or disable the Resolution-Rule Firewall!
        """
        ledger = _seed_temp_ledger(tmp_path / "dos.sqlite3")
        base_gpu = {
            "provider": "vastai",
            "offer_id": "g1",
            "gpu_name": "H100 SXM",
            "num_gpus": 1,
            "vram_gb_total": 80.0,
            "usd_per_hour": 1.50,
            "reliability": 0.99,
            "inet_down_mbps": 1000.0,
            "verified": True,
        }
        base_model = {
            "model_id": "meta-llama/llama-3.3-70b-instruct",
            "name": "Llama 70B",
            "prompt_usd_per_1m": 0.80,
            "completion_usd_per_1m": 1.60,
            "is_open_weight": True,
            "param_billions_est": 70.0,
        }
        # prompt_to_completion_ratio = -1.0 previously crashed with unhandled ZeroDivisionError!
        for bad_ratio in (-1.0, 0.0, -5.0, float("nan"), float("inf")):
            resp = handle_mcp_request(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "calculate_gpu_vs_api_arbitrage",
                        "arguments": {
                            "gpu": base_gpu,
                            "model": base_model,
                            "prompt_to_completion_ratio": bad_ratio,
                        },
                    },
                },
                ledger,
            )
            assert resp is not None
            assert resp["result"].get("isError") is True

        # Hostile max_cutoff_delta_hours = 100000 or NaN MUST NOT disable the cutoff firewall!
        for bad_delta in (100000.0, -5.0, float("nan"), float("inf")):
            resp = handle_mcp_request(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": "audit_resolution_equivalence",
                        "arguments": {
                            "market_a": {
                                "venue": "polymarket",
                                "market_id": "a",
                                "question": "Fed cuts?",
                                "rules_text": "Resolves YES per Federal Reserve FOMC target upper bound before 2026-12-31 UTC.",
                                "resolution_source": "Federal Reserve FOMC",
                                "close_time_utc": "2026-12-31T23:59:59Z",
                            },
                            "market_b": {
                                "venue": "kalshi",
                                "market_id": "b",
                                "question": "Fed cuts?",
                                "rules_text": "Resolves YES per Federal Reserve FOMC target upper bound before 2026-12-31 EST.",
                                "resolution_source": "Federal Reserve FOMC",
                                "close_time_utc": "2027-01-01T04:59:59Z",
                            },
                            "max_cutoff_delta_hours": bad_delta,
                        },
                    },
                },
                ledger,
            )
            assert resp is not None
            assert resp["result"].get("isError") is True

    @pytest.mark.asyncio
    async def test_mcp_http_non_object_json_returns_jsonrpc_invalid_request(self, tmp_path: Path) -> None:
        """SEC-02: Non-object JSON or invalid JSON posted to /mcp returns JSON-RPC error, not raw FastAPI 422."""
        db = tmp_path / "mcp_bad.sqlite3"
        _seed_temp_ledger(db)
        app = create_app(AppConfig(db_path=db))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_arr = await client.post("/mcp", content=b"[]", headers={"Content-Type": "application/json"})
            assert r_arr.status_code == 200
            assert r_arr.json()["error"]["code"] == -32600

            r_bad = await client.post("/mcp", content=b"{not-json", headers={"Content-Type": "application/json"})
            assert r_bad.status_code == 200
            assert r_bad.json()["error"]["code"] == -32700


# =============================================================================
# 2. x402 BASE MAINNET USDC ON-CHAIN VERIFIER & REPLAY SECURITY (6 tests)
# =============================================================================


class TestX402BaseUsdcSecurity:
    @pytest.mark.asyncio
    async def test_x402_unauthenticated_402_and_pending_wallet_503_fail_closed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("X402_PAY_TO_ADDRESS", raising=False)
        db = tmp_path / "x402_unconf.sqlite3"
        _seed_temp_ledger(db)
        app = create_app(AppConfig(db_path=db))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r402 = await client.get("/api/v1/x402/spreads")
            assert r402.status_code == 402
            assert r402.json()["accepts"][0]["payTo"] == PENDING_WALLET_SENTINEL

            # Submitting X-PAYMENT when wallet is unset MUST fail closed with 503
            r503 = await client.get("/api/v1/x402/spreads", headers={"X-PAYMENT": TX_HASH_1})
            assert r503.status_code == 503

            # Explicit PENDING_WALLET_SENTINEL or malformed wallet MUST ALSO fail closed with 503
            for bad_wallet in (PENDING_WALLET_SENTINEL, "not-an-address", "0x1234"):
                monkeypatch.setenv("X402_PAY_TO_ADDRESS", bad_wallet)
                r = await client.get("/api/v1/x402/backtest", headers={"X-PAYMENT": TX_HASH_1})
                assert r.status_code == 503

    @pytest.mark.asyncio
    async def test_x402_rejects_zero_burn_address_wallet(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SEC-01d: Ethereum zero/burn address 0x000...000 MUST NEVER be accepted as X402_PAY_TO_ADDRESS."""
        monkeypatch.setenv("X402_PAY_TO_ADDRESS", "0x" + "0" * 40)
        db = tmp_path / "x402_zero.sqlite3"
        _seed_temp_ledger(db)

        async def _fake_rpc(_tx: str) -> dict[str, Any]:
            return _make_usdc_receipt(to_addr="0x" + "0" * 40)

        app = create_app(AppConfig(db_path=db), x402_receipt_fetcher=_fake_rpc)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get("/api/v1/x402/spreads", headers={"X-PAYMENT": TX_HASH_1})
            assert r.status_code == 503

    @pytest.mark.asyncio
    async def test_x402_rejects_malformed_hex_and_oversized_header(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("X402_PAY_TO_ADDRESS", VALID_WALLET)
        db = tmp_path / "x402_mal.sqlite3"
        _seed_temp_ledger(db)
        app = create_app(AppConfig(db_path=db))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for bad_hdr in (
                "0x1234",
                "0x" + "zz" * 32,
                "not-base64!!!",
                json.dumps({"txHash": "0xshort"}),
                "A" * 5000,
            ):
                r = await client.get("/api/v1/x402/spreads", headers={"X-PAYMENT": bad_hdr})
                assert r.status_code == 402
                assert r.json()["error"] == "MALFORMED_PAYMENT_PROOF"

    @pytest.mark.asyncio
    async def test_x402_rejects_spoofed_token_wrong_recipient_reverted_and_underpaid(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("X402_PAY_TO_ADDRESS", VALID_WALLET)
        db = tmp_path / "x402_spoof.sqlite3"
        _seed_temp_ledger(db)

        bad_receipts = [
            # Spoofed ERC-20 token contract (not official Base USDC!)
            _make_usdc_receipt(token_contract="0x9999999999999999999999999999999999999999"),
            # Wrong recipient address
            _make_usdc_receipt(to_addr="0x3333333333333333333333333333333333333333"),
            # Reverted transaction (status=0x0)
            _make_usdc_receipt(status="0x0"),
            # Underpaid (9999 units < 10000 = $0.01)
            _make_usdc_receipt(amount_units=9_999),
            # Receipt hash mismatch
            _make_usdc_receipt(tx_hash=TX_HASH_2),
        ]
        for receipt in bad_receipts:
            async def _fetcher(_tx: str, rec: dict[str, Any] = receipt) -> dict[str, Any]:
                return rec

            app = create_app(AppConfig(db_path=db), x402_receipt_fetcher=_fetcher)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                r = await client.get("/api/v1/x402/spreads", headers={"X-PAYMENT": TX_HASH_1})
                assert r.status_code == 402

    @pytest.mark.asyncio
    async def test_x402_rejects_reorged_removed_log_missing_txhash_and_erc721_4topic(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SEC-01a/b/c: Reorged ('removed': True) log, omitted transactionHash, 4-topic ERC-721 Transfer,
        and non-32-byte ABI data payload MUST ALL be rejected!
        """
        monkeypatch.setenv("X402_PAY_TO_ADDRESS", VALID_WALLET)
        db = tmp_path / "x402_edge.sqlite3"
        _seed_temp_ledger(db)

        edge_receipts = [
            # Chain reorged / removed log
            _make_usdc_receipt(removed=True),
            # Missing transactionHash field in receipt
            _make_usdc_receipt(tx_hash=None),
            # ERC-721 4-topic Transfer log (not ERC-20 3-topic Transfer!)
            _make_usdc_receipt(extra_topics=["0x" + "0" * 63 + "1"]),
            # Malformed short / non-32-byte ABI data
            _make_usdc_receipt(raw_data="0x2710"),
        ]
        for receipt in edge_receipts:
            async def _fetcher(_tx: str, rec: dict[str, Any] = receipt) -> dict[str, Any]:
                return rec

            app = create_app(AppConfig(db_path=db), x402_receipt_fetcher=_fetcher)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                r = await client.get("/api/v1/x402/spreads", headers={"X-PAYMENT": TX_HASH_1})
                assert r.status_code == 402, f"Should reject malformed/reorged receipt: {receipt}"

    @pytest.mark.asyncio
    async def test_x402_valid_base_usdc_transfer_and_cross_endpoint_replay_blocked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("X402_PAY_TO_ADDRESS", VALID_WALLET)
        db = tmp_path / "x402_ok.sqlite3"
        _seed_temp_ledger(db)

        async def _good_rpc(_tx: str) -> dict[str, Any]:
            return _make_usdc_receipt(tx_hash=TX_HASH_1, amount_units=10_000)

        app = create_app(AppConfig(db_path=db), x402_receipt_fetcher=_good_rpc)
        transport = httpx.ASGITransport(app=app)
        b64_header = base64.b64encode(json.dumps({"txHash": TX_HASH_1}).encode("utf-8")).decode("ascii")

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # First redemption succeeds
            r1 = await client.get("/api/v1/x402/spreads", headers={"X-PAYMENT": b64_header})
            assert r1.status_code == 200
            body = r1.json()
            assert body["payment_receipt"]["tx_hash"] == TX_HASH_1
            assert body["payment_receipt"]["amount_units"] == 10_000

            # Immediate replay on same endpoint -> 402 REPLAY_DETECTED
            r2 = await client.get("/api/v1/x402/spreads", headers={"X-PAYMENT": TX_HASH_1})
            assert r2.status_code == 402
            assert r2.json()["error"] == "REPLAY_DETECTED"

            # Cross-endpoint replay on /api/v1/x402/backtest -> 402 REPLAY_DETECTED
            r3 = await client.get("/api/v1/x402/backtest", headers={"X-PAYMENT": TX_HASH_1.upper()})
            assert r3.status_code == 402
            assert r3.json()["error"] == "REPLAY_DETECTED"


# =============================================================================
# 3. CREEM HMAC WEBHOOK & ZERO-CUSTODY BILLING PLANS SECURITY (4 tests)
# =============================================================================


class TestCreemBillingSecurity:
    @pytest.mark.asyncio
    async def test_creem_webhook_fail_closed_503_when_unconfigured(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("CREEM_API_KEY", raising=False)
        monkeypatch.delenv("CREEM_WEBHOOK_SECRET", raising=False)
        db = tmp_path / "creem_503.sqlite3"
        _seed_temp_ledger(db)
        app = create_app(AppConfig(db_path=db))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post("/api/v1/billing/creem/webhook", content=b'{"id":"evt_1"}')
            assert r.status_code == 503

    @pytest.mark.asyncio
    async def test_creem_webhook_invalid_missing_malformed_signature_401(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CREEM_API_KEY", "test_key_placeholder")
        monkeypatch.setenv("CREEM_WEBHOOK_SECRET", "test_secret_placeholder")
        db = tmp_path / "creem_401.sqlite3"
        _seed_temp_ledger(db)
        app = create_app(AppConfig(db_path=db))
        transport = httpx.ASGITransport(app=app)
        raw = b'{"id":"evt_2","eventType":"checkout.completed"}'
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.post("/api/v1/billing/creem/webhook", content=raw)).status_code == 401
            assert (
                await client.post(
                    "/api/v1/billing/creem/webhook",
                    content=raw,
                    headers={"creem-signature": "not-hex"},
                )
            ).status_code == 401
            assert (
                await client.post(
                    "/api/v1/billing/creem/webhook",
                    content=raw,
                    headers={"creem-signature": "0" * 64},
                )
            ).status_code == 401

    @pytest.mark.asyncio
    async def test_creem_webhook_valid_hmac_idempotency_whitespace_id_and_oversize(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SEC-03: Valid HMAC accepted once + idempotent duplicate; whitespace event_id must NOT collide;
        oversized payload (>256 KB) rejected before processing!
        """
        secret = "unit_test_hmac_secret_value"
        monkeypatch.setenv("CREEM_API_KEY", "unit_test_key")
        monkeypatch.setenv("CREEM_WEBHOOK_SECRET", secret)
        db = tmp_path / "creem_ok.sqlite3"
        _seed_temp_ledger(db)
        app = create_app(AppConfig(db_path=db))
        transport = httpx.ASGITransport(app=app)

        def _sign(body: bytes) -> str:
            return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            raw = b'{"id":"evt_100","eventType":"subscription.active"}'
            r1 = await client.post("/api/v1/billing/creem/webhook", content=raw, headers={"creem-signature": _sign(raw)})
            assert r1.status_code == 200
            assert r1.json()["status"] == "accepted"

            r2 = await client.post("/api/v1/billing/creem/webhook", content=raw, headers={"creem-signature": "sha256=" + _sign(raw)})
            assert r2.status_code == 200
            assert r2.json()["status"] == "duplicate_ignored"

            # Whitespace-only id must NOT collide across distinct payloads
            ws1 = b'{"id":"   ","eventType":"a","seq":1}'
            ws2 = b'{"id":"   ","eventType":"b","seq":2}'
            rw1 = await client.post("/api/v1/billing/creem/webhook", content=ws1, headers={"creem-signature": _sign(ws1)})
            rw2 = await client.post("/api/v1/billing/creem/webhook", content=ws2, headers={"creem-signature": _sign(ws2)})
            assert rw1.status_code == 200 and rw1.json()["status"] == "accepted"
            assert rw2.status_code == 200 and rw2.json()["status"] == "accepted"
            assert rw1.json()["event_id"] != rw2.json()["event_id"]

            # Oversized webhook payload (>256 KB) rejected with 413
            big = b'{"pad":"' + (b"x" * (300 * 1024)) + b'"}'
            r_big = await client.post("/api/v1/billing/creem/webhook", content=big, headers={"creem-signature": _sign(big)})
            assert r_big.status_code == 413

    @pytest.mark.asyncio
    async def test_billing_plans_zero_custody_and_honest_pending_status(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("X402_PAY_TO_ADDRESS", raising=False)
        monkeypatch.delenv("CREEM_API_KEY", raising=False)
        monkeypatch.delenv("CREEM_WEBHOOK_SECRET", raising=False)
        db = tmp_path / "plans.sqlite3"
        _seed_temp_ledger(db)
        app = create_app(AppConfig(db_path=db))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get("/api/v1/billing/plans")
            assert r.status_code == 200
            data = r.json()
            assert data["posture"] == "ZERO_CUSTODY_READ_ONLY_ANALYTICS"
            assert data["settlement_readiness"]["x402_base_usdc"] == "pending_operator_wallet"
            assert data["settlement_readiness"]["creem_subscriptions"] == "pending_operator_credentials"
            prices = sorted(p["price_usd"] for p in data["plans"])
            assert prices == [0.01, 99.0, 299.0, 995.0]
            assert all(p["zero_custody"] is True for p in data["plans"])
            creem_plans = [p for p in data["plans"] if p["billing_rail"] == "creem"]
            assert len(creem_plans) == 3
            assert all(str(p.get("checkout_url", "")).startswith("https://www.creem.io/product/prod_") for p in creem_plans)


# =============================================================================
# 4. FRONTEND XSS, SECURITY HEADERS, CSV INJECTION & REPORT VERIFIER (4 tests)
# =============================================================================


class TestFrontendCsvAndReportVerifierSecurity:
    def test_static_terminal_zero_unsafe_xss_dom_sinks_and_site_parity(self) -> None:
        """SEC-05: Ensure static/index.html & site/index.html contain ZERO unsafe DOM XSS sinks."""
        static_html = (PROJECT_ROOT / "static" / "index.html").read_text(encoding="utf-8")
        site_html_path = PROJECT_ROOT / "site" / "index.html"
        assert site_html_path.exists(), "site/index.html must be exported"
        site_html = site_html_path.read_text(encoding="utf-8")
        assert static_html == site_html, "site/index.html drifted from static/index.html"

        # Strip JS line comments so docstring mentions don't false-trigger; check executable JS sinks
        code_no_comments = re.sub(r"//.*", "", static_html)
        forbidden_sinks = (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write(",
            "eval(",
            "new Function(",
        )
        for sink in forbidden_sinks:
            assert sink not in code_no_comments, f"Unsafe DOM XSS sink '{sink}' found in index.html!"

    @pytest.mark.asyncio
    async def test_server_security_headers_against_clickjacking_and_sniffing(self, tmp_path: Path) -> None:
        """SEC-05: Defense-in-depth HTTP security headers on terminal & API routes."""
        db = tmp_path / "headers.sqlite3"
        _seed_temp_ledger(db)
        app = create_app(AppConfig(db_path=db))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for path in ("/", "/api/v1/summary", "/health"):
                r = await client.get(path)
                assert r.status_code == 200
                assert r.headers.get("x-content-type-options") == "nosniff"
                assert r.headers.get("x-frame-options") == "DENY"
                assert "default-src" in (r.headers.get("content-security-policy") or "")

    @pytest.mark.asyncio
    async def test_backtest_csv_neutralizes_formula_injection_from_untrusted_titles(self, tmp_path: Path) -> None:
        """SEC-06: Malicious Polymarket/Kalshi titles starting with =, +, -, @ MUST be neutralized in CSV export."""
        db = tmp_path / "csv_inj.sqlite3"
        malicious_title = '=HYPERLINK("https://evil.example","Click")'
        ledger = _seed_temp_ledger(db, title=malicious_title)
        csv_text = export_backtest_csv(ledger)
        data_lines = [line for line in csv_text.strip().splitlines()[1:] if line.strip()]
        assert data_lines
        assert ',=HYPERLINK' not in csv_text
        assert ',"=HYPERLINK' not in csv_text

        app = create_app(AppConfig(db_path=db))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get("/api/v1/backtest.csv")
            assert r.status_code == 200
            assert ',=HYPERLINK' not in r.text
            assert ',"=HYPERLINK' not in r.text

    def test_verify_report_blocks_tamper_traversal_subset_forgery_and_bad_head(self, tmp_path: Path) -> None:
        """SEC-04: Standalone verify_report.py MUST catch tampered files, path traversal,
        subset manifest forgery (missing required artifacts), invalid head_sha256, and non-dict meta without crashing.
        """
        verifier = PROJECT_ROOT / "scripts" / "verify_report.py"
        src_reports = PROJECT_ROOT / "reports"
        assert verifier.exists() and (src_reports / "snapshot_manifest.json").exists()

        # Baseline live reports PASS
        ok_proc = subprocess.run(
            [sys.executable, str(verifier), "--manifest-only", "--reports-dir", str(src_reports)],
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )
        assert ok_proc.returncode == 0
        assert json.loads(ok_proc.stdout)["verdict"] == "PASS"

        def _copy_reports(name: str) -> Path:
            dest = tmp_path / name
            shutil.copytree(src_reports, dest)
            return dest

        # Attack 1: Tampered CSV artifact checksum
        d1 = _copy_reports("tamper_csv")
        (d1 / "backtest_audit.csv").write_text("tampered\n", encoding="utf-8")
        p1 = subprocess.run([sys.executable, str(verifier), "--manifest-only", "--reports-dir", str(d1)], text=True, capture_output=True, check=False)
        assert p1.returncode != 0

        # Attack 2: Path traversal outside reports dir
        d2 = _copy_reports("traversal")
        m2 = json.loads((d2 / "snapshot_manifest.json").read_text(encoding="utf-8"))
        m2["artifacts"]["../escaped.txt"] = {"sha256": "0" * 64, "bytes": 0}
        (d2 / "snapshot_manifest.json").write_text(json.dumps(m2), encoding="utf-8")
        p2 = subprocess.run([sys.executable, str(verifier), "--manifest-only", "--reports-dir", str(d2)], text=True, capture_output=True, check=False)
        assert p2.returncode != 0

        # Attack 3: Subset manifest forgery (deleting required backtest_audit.csv from manifest!)
        d3 = _copy_reports("subset")
        m3 = json.loads((d3 / "snapshot_manifest.json").read_text(encoding="utf-8"))
        del m3["artifacts"]["backtest_audit.csv"]
        (d3 / "snapshot_manifest.json").write_text(json.dumps(m3), encoding="utf-8")
        p3 = subprocess.run([sys.executable, str(verifier), "--manifest-only", "--reports-dir", str(d3)], text=True, capture_output=True, check=False)
        assert p3.returncode != 0, "Subset manifest missing backtest_audit.csv must FAIL!"

        # Attack 4: Invalid/fake head_sha256 in --manifest-only mode
        d4 = _copy_reports("bad_head")
        m4 = json.loads((d4 / "snapshot_manifest.json").read_text(encoding="utf-8"))
        m4["head_sha256"] = "fake-hash"
        (d4 / "snapshot_manifest.json").write_text(json.dumps(m4), encoding="utf-8")
        p4 = subprocess.run([sys.executable, str(verifier), "--manifest-only", "--reports-dir", str(d4)], text=True, capture_output=True, check=False)
        assert p4.returncode != 0, "Fake head_sha256 must FAIL even in --manifest-only mode!"

        # Attack 5: Malformed non-dict artifact metadata must FAIL cleanly (no unhandled AttributeError traceback)
        d5 = _copy_reports("bad_meta")
        m5 = json.loads((d5 / "snapshot_manifest.json").read_text(encoding="utf-8"))
        m5["artifacts"]["ARBITRAGE_REPORT.md"] = "not-a-dict"
        (d5 / "snapshot_manifest.json").write_text(json.dumps(m5), encoding="utf-8")
        p5 = subprocess.run([sys.executable, str(verifier), "--manifest-only", "--reports-dir", str(d5)], text=True, capture_output=True, check=False)
        assert p5.returncode != 0
        assert "Traceback" not in p5.stderr
        assert json.loads(p5.stdout)["verdict"] == "FAIL"
