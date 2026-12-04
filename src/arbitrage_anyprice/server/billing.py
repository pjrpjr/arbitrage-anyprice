"""x402 Base Mainnet USDC On-Chain Verifier & Creem HMAC-SHA256 Billing Surface.

Strictly fail-closed monetization layer:
- Zero custody of client funds ($0 held).
- NEVER fakes settlement or checkout when X402_PAY_TO_ADDRESS / CREEM_API_KEY / CREEM_WEBHOOK_SECRET are unset.
- Base mainnet USDC receipt verification validates status=='0x1', exact Base USDC contract,
  exact Transfer topic0, exact payTo recipient, amount >= 10000 ($0.01), and SQLite replay protection.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from pydantic import BaseModel

from arbitrage_anyprice.storage.ledger import SnapshotLedger

BASE_USDC_CONTRACT = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
BASE_USDC_CONTRACT_CHECKSUM = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
ERC20_TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
X402_MIN_AMOUNT_UNITS = 10_000  # $0.01 USDC (6 decimals)
DEFAULT_BASE_RPC_URL = "https://mainnet.base.org"
PENDING_WALLET_SENTINEL = "RECEIVING_WALLET_PENDING_FOUNDER"

EVM_ADDR_REGEX = re.compile(r"^0[xX][0-9a-fA-F]{40}$")
TX_HASH_REGEX = re.compile(r"^0[xX][0-9a-fA-F]{64}$")
TOPIC_ADDR_REGEX = re.compile(r"^0x[0-9a-fA-F]{64}$")
UINT256_DATA_REGEX = re.compile(r"^0x[0-9a-fA-F]{64}$")

ReceiptFetcher = Callable[[str], Awaitable[dict[str, Any] | None]]


class X402VerificationResult(BaseModel):
    ok: bool
    http_status: int
    code: str
    message: str
    tx_hash: str | None = None
    payer: str | None = None
    amount_units: int = 0


def get_configured_x402_wallet() -> str | None:
    raw = os.environ.get("X402_PAY_TO_ADDRESS", "").strip()
    if not raw or raw == PENDING_WALLET_SENTINEL:
        return None
    if not EVM_ADDR_REGEX.match(raw):
        return None
    # SEC-01d: Reject Ethereum zero/burn address (0x000...000) fail-closed
    if int(raw, 16) == 0:
        return None
    return raw


def is_creem_configured() -> bool:
    api_key = os.environ.get("CREEM_API_KEY", "").strip()
    webhook_secret = os.environ.get("CREEM_WEBHOOK_SECRET", "").strip()
    return bool(api_key and webhook_secret)


CREEM_CHECKOUT_URLS: dict[str, str] = {
    "independent_monthly": "https://www.creem.io/product/prod_2rs2vCr87QzBlqLDrj5X8h",
    "pro_quant_monthly": "https://www.creem.io/product/prod_DmVW8EKqZT8trRCv1HgjX",
    "institutional_monthly": "https://www.creem.io/product/prod_3V9iUDaHoxTndKf6gEDICg",
}


def get_billing_plans() -> dict[str, Any]:
    wallet = get_configured_x402_wallet()
    creem_ready = is_creem_configured()
    return {
        "service": "Arbitrage-AnyPrice",
        "posture": "ZERO_CUSTODY_READ_ONLY_ANALYTICS",
        "disclaimer": (
            "Strictly read-only market-data analytics, resolution-rule auditing, and signed alerts. "
            "$0 client funds custodied, zero automated order placement, zero individualized investment advice."
        ),
        "settlement_readiness": {
            "x402_base_usdc": "active" if wallet else "pending_operator_wallet",
            "x402_pay_to_configured": wallet is not None,
            "creem_subscriptions": "active" if creem_ready else "pending_operator_credentials",
            "creem_checkout_links": "live",
            "creem_configured": creem_ready,
        },
        "plans": [
            {
                "plan_id": "x402_query",
                "name": "x402 Pay-Per-Query API",
                "billing_rail": "base_mainnet_usdc_x402",
                "price_usd": 0.01,
                "billing_interval": "per_query",
                "asset": BASE_USDC_CONTRACT_CHECKSUM,
                "network": "base",
                "min_amount_units": X402_MIN_AMOUNT_UNITS,
                "endpoints": ["/api/v1/x402/spreads", "/api/v1/x402/backtest"],
                "zero_custody": True,
                "status": "active" if wallet else "pending_operator_wallet",
            },
            {
                "plan_id": "independent_monthly",
                "name": "Starter / Independent Compute + Event Spread Terminal",
                "billing_rail": "creem",
                "price_usd": 99.0,
                "billing_interval": "monthly",
                "checkout_url": CREEM_CHECKOUT_URLS["independent_monthly"],
                "features": [
                    "Live multi-venue Polymarket/Kalshi/OpenRouter/Vast.ai/RunPod/Azure feed",
                    "Gen-2 Resolution-Rule Equivalence Firewall audit badges",
                    "MCP stdio & HTTP JSON-RPC access (6 quant tools)",
                ],
                "zero_custody": True,
                "status": "live_checkout_webhook_pending" if not creem_ready else "active",
            },
            {
                "plan_id": "pro_quant_monthly",
                "name": "Pro Quant Multi-Venue API & Backtester",
                "billing_rail": "creem",
                "price_usd": 299.0,
                "billing_interval": "monthly",
                "checkout_url": CREEM_CHECKOUT_URLS["pro_quant_monthly"],
                "features": [
                    "Everything in Starter / Independent",
                    "Continuous SHA-256 chained SQLite WAL snapshot archive & CSV/JSON backtests",
                    "Depth-weighted slippage & FRED DFF carry webhook alerts",
                ],
                "zero_custody": True,
                "status": "live_checkout_webhook_pending" if not creem_ready else "active",
            },
            {
                "plan_id": "institutional_monthly",
                "name": "Institutional Terminal Seat",
                "billing_rail": "creem",
                "price_usd": 995.0,
                "billing_interval": "monthly",
                "checkout_url": CREEM_CHECKOUT_URLS["institutional_monthly"],
                "features": [
                    "Everything in Pro Quant",
                    "Dedicated high-frequency polling snapshots & custom series filters",
                    "Cryptographically verifiable audit exports & priority engineering support",
                ],
                "zero_custody": True,
                "status": "live_checkout_webhook_pending" if not creem_ready else "active",
            },
        ],
    }


def build_x402_payment_required_manifest(resource_url: str, description: str) -> dict[str, Any]:
    pay_to = get_configured_x402_wallet() or PENDING_WALLET_SENTINEL
    return {
        "x402Version": 1,
        "error": "Payment Required",
        "accepts": [
            {
                "scheme": "exact",
                "network": "base",
                "maxAmountRequired": str(X402_MIN_AMOUNT_UNITS),
                "asset": BASE_USDC_CONTRACT_CHECKSUM,
                "payTo": pay_to,
                "resource": resource_url,
                "description": description,
                "mimeType": "application/json",
            }
        ],
    }


def extract_tx_hash_from_x_payment(header_value: str) -> str | None:
    """Parse X-PAYMENT header supporting raw 0x... hash, 'tx:0x...', JSON, or base64(JSON)."""
    raw = header_value.strip()
    if not raw or len(raw) > 4096:
        return None
    if raw.lower().startswith("tx:"):
        raw = raw[3:].strip()
    if TX_HASH_REGEX.match(raw):
        return raw.lower()

    # Try direct JSON or base64-encoded JSON payload
    for candidate in (raw,):
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            try:
                padded = candidate + "=" * (-len(candidate) % 4)
                decoded = base64.b64decode(padded, validate=True).decode("utf-8")
                obj = json.loads(decoded)
            except Exception:  # noqa: BLE001
                return None
        if isinstance(obj, dict):
            for key in ("txHash", "tx_hash", "transactionHash", "hash"):
                val = obj.get(key)
                if isinstance(val, str) and TX_HASH_REGEX.match(val.strip()):
                    return val.strip().lower()
            payload = obj.get("payload")
            if isinstance(payload, dict):
                for key in ("txHash", "tx_hash", "transactionHash", "hash"):
                    val = payload.get(key)
                    if isinstance(val, str) and TX_HASH_REGEX.match(val.strip()):
                        return val.strip().lower()
    return None


async def fetch_base_tx_receipt_rpc(tx_hash: str) -> dict[str, Any] | None:
    """Fetch real Base mainnet transaction receipt via JSON-RPC eth_getTransactionReceipt."""
    rpc_url = os.environ.get("BASE_RPC_URL", DEFAULT_BASE_RPC_URL).strip() or DEFAULT_BASE_RPC_URL
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "eth_getTransactionReceipt",
        "params": [tx_hash],
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=8.0), http2=False) as client:
        resp = await client.post(rpc_url, json=body, headers={"Accept": "application/json"})
        resp.raise_for_status()
        data = resp.json()
    if not isinstance(data, dict) or data.get("error"):
        return None
    res = data.get("result")
    return res if isinstance(res, dict) else None


def _decode_topic_address(topic: Any) -> str | None:
    if not isinstance(topic, str):
        return None
    t = topic.strip().lower()
    if not TOPIC_ADDR_REGEX.match(t):
        return None
    # Standard ABI-encoded address is right-aligned in 32 bytes (24 leading zero hex chars)
    if t[2:26] != "0" * 24:
        return None
    return "0x" + t[26:]


async def verify_x402_payment(
    *,
    payment_header: str,
    resource: str,
    ledger: SnapshotLedger,
    min_amount_units: int = X402_MIN_AMOUNT_UNITS,
    receipt_fetcher: ReceiptFetcher | None = None,
) -> X402VerificationResult:
    """Strictly verify a Base mainnet USDC x402 payment with SQLite atomic replay protection."""
    pay_to = get_configured_x402_wallet()
    if pay_to is None:
        return X402VerificationResult(
            ok=False,
            http_status=503,
            code="WALLET_NOT_PROVISIONED",
            message="x402 settlement wallet is not configured (X402_PAY_TO_ADDRESS unset or invalid).",
        )

    tx_hash = extract_tx_hash_from_x_payment(payment_header)
    if tx_hash is None:
        return X402VerificationResult(
            ok=False,
            http_status=402,
            code="MALFORMED_PAYMENT_PROOF",
            message="Invalid X-PAYMENT header: expected valid 0x-prefixed 32-byte Base transaction hash.",
        )

    if ledger.is_x402_receipt_consumed(tx_hash):
        return X402VerificationResult(
            ok=False,
            http_status=402,
            code="REPLAY_DETECTED",
            message="Transaction hash has already been redeemed (replay rejected).",
            tx_hash=tx_hash,
        )

    fetcher = receipt_fetcher or fetch_base_tx_receipt_rpc
    try:
        receipt = await fetcher(tx_hash)
    except Exception as exc:  # noqa: BLE001
        return X402VerificationResult(
            ok=False,
            http_status=503,
            code="RPC_UNAVAILABLE",
            message=f"Unable to verify receipt on Base mainnet RPC: {type(exc).__name__}",
            tx_hash=tx_hash,
        )

    if not isinstance(receipt, dict):
        return X402VerificationResult(
            ok=False,
            http_status=402,
            code="RECEIPT_NOT_FOUND",
            message="Transaction receipt not found or still pending on Base mainnet.",
            tx_hash=tx_hash,
        )

    # SEC-01b: Require transactionHash to be explicitly present and match submitted tx_hash
    rec_hash = receipt.get("transactionHash")
    if not isinstance(rec_hash, str) or rec_hash.strip().lower() != tx_hash:
        return X402VerificationResult(
            ok=False,
            http_status=402,
            code="RECEIPT_HASH_MISMATCH",
            message="RPC receipt transactionHash is missing or does not match submitted payment hash.",
            tx_hash=tx_hash,
        )

    status_hex = str(receipt.get("status") or "").strip().lower()
    if status_hex != "0x1":
        return X402VerificationResult(
            ok=False,
            http_status=402,
            code="TX_FAILED_OR_REVERTED",
            message=f"Base transaction did not succeed (status={status_hex or 'missing'}).",
            tx_hash=tx_hash,
        )

    # Scan ERC-20 Transfer logs for exact Base USDC contract + exact payTo recipient + amount >= min
    expected_to = pay_to.lower()
    matched_amount = 0
    matched_payer = ""
    logs = receipt.get("logs")
    if isinstance(logs, list):
        for log in logs:
            if not isinstance(log, dict):
                continue
            # SEC-01a: Reject reorged/removed logs!
            if log.get("removed") is True:
                continue
            token_addr = str(log.get("address") or "").strip().lower()
            if token_addr != BASE_USDC_CONTRACT:
                continue
            topics = log.get("topics")
            # SEC-01c: ERC-20 Transfer has EXACTLY 3 topics (topic0, from, to); reject 4-topic ERC-721!
            if not isinstance(topics, list) or len(topics) != 3:
                continue
            if str(topics[0] or "").strip().lower() != ERC20_TRANSFER_TOPIC:
                continue
            from_addr = _decode_topic_address(topics[1])
            to_addr = _decode_topic_address(topics[2])
            if to_addr != expected_to or from_addr is None:
                continue
            # SEC-01c: Require exact 32-byte ABI-encoded uint256 data payload (0x + 64 hex chars)
            data_hex = str(log.get("data") or "").strip().lower()
            if not UINT256_DATA_REGEX.match(data_hex):
                continue
            try:
                val = int(data_hex, 16)
            except ValueError:
                continue
            if val > matched_amount:
                matched_amount = val
                matched_payer = from_addr

    if matched_amount < min_amount_units:
        return X402VerificationResult(
            ok=False,
            http_status=402,
            code="INSUFFICIENT_OR_WRONG_TRANSFER",
            message=(
                f"No qualifying Base USDC Transfer >= {min_amount_units} units to {pay_to} found in receipt "
                f"(found={matched_amount})."
            ),
            tx_hash=tx_hash,
        )

    # Atomic SQLite replay-protection lock
    consumed = ledger.try_consume_x402_receipt(
        tx_hash=tx_hash,
        payer=matched_payer,
        amount_units=matched_amount,
        resource=resource,
    )
    if not consumed:
        return X402VerificationResult(
            ok=False,
            http_status=402,
            code="REPLAY_DETECTED",
            message="Transaction hash was concurrently or previously redeemed (replay rejected).",
            tx_hash=tx_hash,
        )

    return X402VerificationResult(
        ok=True,
        http_status=200,
        code="VERIFIED_BASE_USDC",
        message="Base mainnet USDC Transfer receipt verified.",
        tx_hash=tx_hash,
        payer=matched_payer,
        amount_units=matched_amount,
    )


def verify_creem_webhook_hmac(raw_body: bytes, signature_header: str | None) -> tuple[bool, int, str]:
    """Fail-closed constant-time HMAC-SHA256 verification for Creem webhooks.

    Returns (ok, http_status, detail).
    """
    api_key = os.environ.get("CREEM_API_KEY", "").strip()
    secret = os.environ.get("CREEM_WEBHOOK_SECRET", "").strip()
    if not api_key or not secret:
        return (
            False,
            503,
            "Creem billing credentials not configured (CREEM_API_KEY / CREEM_WEBHOOK_SECRET unset).",
        )

    if not signature_header or not signature_header.strip():
        return False, 401, "Missing Creem HMAC signature header."

    provided = signature_header.strip().lower()
    if provided.startswith("sha256="):
        provided = provided[7:].strip()
    if not re.fullmatch(r"[0-9a-f]{64}", provided):
        return False, 401, "Malformed Creem HMAC signature format."

    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, provided):
        return False, 401, "Invalid Creem webhook HMAC-SHA256 signature."

    return True, 200, "Signature verified."
