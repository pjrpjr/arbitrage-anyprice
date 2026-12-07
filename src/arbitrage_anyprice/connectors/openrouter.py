"""OpenRouter live LLM API pricing connector (300+ models + open-weight/VRAM metadata)."""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from arbitrage_anyprice.connectors.http_client import (
    fetch_json_with_receipt,
    fetch_json_with_retry,
    raw_json_sha256,
    sha256_bytes,
)
from arbitrage_anyprice.engine.compute_arb import required_vram_gb
from arbitrage_anyprice.models import FeedGuardStatus, LLMModelQuote, LiveFeedReceipt, utc_now_iso

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

# Known open-weight model family patterns & parameter-size extraction
OPEN_WEIGHT_PREFIXES: list[tuple[str, str]] = [
    ("meta-llama/", "llama"),
    ("deepseek/", "deepseek"),
    ("qwen/", "qwen"),
    ("mistralai/", "mistral"),
    ("google/gemma", "gemma"),
    ("nousresearch/", "nous"),
    ("microsoft/phi", "phi"),
    ("nvidia/llama", "llama"),
    ("nvidia/nemotron", "nemotron"),
    ("allenai/", "olmo"),
    ("cohere/command-r", "command-r"),
    ("01-ai/", "yi"),
    ("tngtech/deepseek", "deepseek"),
    ("moonshotai/kimi", "kimi"),
    ("z-ai/glm", "glm"),
    ("thudm/glm", "glm"),
]

# Closed/proprietary prefixes that are NEVER self-hostable open-weight models
CLOSED_PREFIXES = (
    "openai/",
    "anthropic/",
    "google/gemini",
    "x-ai/",
    "perplexity/",
    "cohere/command-a",
    "amazon/nova",
    "aion-labs/",
    "openrouter/",
)

# Explicit well-known open-weight parameter estimates when not directly encoded as "70b" in ID
KNOWN_PARAM_BILLIONS: dict[str, float] = {
    "deepseek/deepseek-r1": 671.0,
    "deepseek/deepseek-chat": 671.0,
    "deepseek/deepseek-v3": 671.0,
    "deepseek/deepseek-chat-v3": 671.0,
    "deepseek/deepseek-chat-v3-0324": 671.0,
    "deepseek/deepseek-v3.1": 671.0,
    "deepseek/deepseek-v3.2": 671.0,
    "mistralai/mistral-large": 123.0,
    "mistralai/mixtral-8x22b": 141.0,
    "mistralai/mixtral-8x7b": 46.7,
    "mistralai/mistral-small": 24.0,
    "mistralai/mistral-nemo": 12.0,
    "qwen/qwq-32b": 32.0,
}

PARAM_MOE_REGEX = re.compile(r"\b(\d+)x(\d+(?:\.\d+)?)b\b", re.I)
PARAM_SIMPLE_REGEX = re.compile(r"(?:^|[-_/\s])(\d+(?:\.\d+)?)b(?:$|[-_/\s:])", re.I)


def _to_float_raw(val: Any) -> float | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def _parse_iso_utc(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def classify_open_weight_model(
    model_id: str,
    name: str,
    *,
    api_is_open_weight: bool | None = None,
    hugging_face_id: str = "",
) -> tuple[bool, str, float | None]:
    mid_low = model_id.lower()
    base_id = mid_low.split(":")[0]

    for closed in CLOSED_PREFIXES:
        if base_id.startswith(closed):
            family = base_id.split("/")[0]
            return False, family, None

    is_open = bool(api_is_open_weight) if api_is_open_weight is not None else False
    family = base_id.split("/")[0]
    for prefix, fam in OPEN_WEIGHT_PREFIXES:
        if base_id.startswith(prefix):
            if api_is_open_weight is not False:
                is_open = True
            family = fam
            break

    if not is_open and api_is_open_weight is None:
        # Fail closed on unknown commercial namespaces: require explicit HuggingFace weights repo
        # rather than matching substrings like 'llama-3' in proprietary vendor fine-tune slugs.
        if hugging_face_id:
            is_open = True

    param_b: float | None = None
    if is_open:
        for known_key, known_val in KNOWN_PARAM_BILLIONS.items():
            if base_id == known_key or base_id.startswith(known_key + "-"):
                param_b = known_val
                break
        if param_b is None:
            moe_m = PARAM_MOE_REGEX.search(base_id) or PARAM_MOE_REGEX.search(name.lower())
            if moe_m:
                experts = float(moe_m.group(1))
                per_exp = float(moe_m.group(2))
                param_b = round(experts * per_exp * 0.85, 1)
            else:
                m = PARAM_SIMPLE_REGEX.search(base_id) or PARAM_SIMPLE_REGEX.search(name.lower())
                if m:
                    val = float(m.group(1))
                    if 0.5 <= val <= 2000.0:
                        param_b = val

    return is_open, family, param_b


def parse_openrouter_model(raw: dict[str, Any], captured_at: str) -> LLMModelQuote | None:
    model_id = str(raw.get("id") or "").strip()
    if not model_id:
        return None
    name = str(raw.get("name") or model_id).strip()
    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else {}

    # OpenRouter pricing is USD per single token -> multiply by 1,000,000 for $/1M tokens.
    # Dynamic/auto-router models can have negative sentinel values (-1) -> mark non-comparable/free_tier.
    prompt_raw = _to_float_raw(pricing.get("prompt"))
    comp_raw = _to_float_raw(pricing.get("completion"))
    has_invalid_or_dynamic_price = (
        prompt_raw is None or comp_raw is None or prompt_raw < 0.0 or comp_raw < 0.0
    )
    prompt_per_1m = round(max(0.0, prompt_raw or 0.0) * 1_000_000.0, 6)
    comp_per_1m = round(max(0.0, comp_raw or 0.0) * 1_000_000.0, 6)

    ctx_raw = raw.get("context_length") or 0
    try:
        context_length = int(ctx_raw)
    except (TypeError, ValueError):
        context_length = 0

    is_free = (
        has_invalid_or_dynamic_price
        or model_id.endswith(":free")
        or (prompt_per_1m == 0.0 and comp_per_1m == 0.0)
    )
    api_open_flag = raw.get("is_open_weight") if isinstance(raw.get("is_open_weight"), bool) else None
    hf_id = str(raw.get("hugging_face_id") or "").strip()
    is_open, family, param_b = classify_open_weight_model(
        model_id,
        name,
        api_is_open_weight=api_open_flag,
        hugging_face_id=hf_id,
    )

    min_fp16 = required_vram_gb(param_b, "fp16") if param_b is not None else None
    min_int4 = required_vram_gb(param_b, "int4") if param_b is not None else None

    return LLMModelQuote(
        provider="openrouter",
        model_id=model_id,
        name=name,
        prompt_usd_per_1m=prompt_per_1m,
        completion_usd_per_1m=comp_per_1m,
        context_length=context_length,
        is_open_weight=is_open,
        canonical_family=family,
        param_billions_est=param_b,
        min_vram_gb_fp16=min_fp16,
        min_vram_gb_int4=min_int4,
        is_free_tier=is_free,
        captured_at_utc=captured_at,
    )


async def fetch_openrouter_models(client: httpx.AsyncClient) -> list[LLMModelQuote]:
    captured_at = utc_now_iso()
    data = await fetch_json_with_retry(client, "GET", OPENROUTER_MODELS_URL)
    items = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    models: list[LLMModelQuote] = []
    seen: set[str] = set()
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        q = parse_openrouter_model(raw, captured_at)
        if q and q.model_id not in seen:
            seen.add(q.model_id)
            models.append(q)
    return models


def _parse_http_date_utc(header_value: str | None) -> datetime | None:
    if not header_value or not isinstance(header_value, str):
        return None
    from email.utils import parsedate_to_datetime

    try:
        dt = parsedate_to_datetime(header_value.strip())
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_malformed_model_entry(raw: Any) -> bool:
    """Detect structurally corrupt OpenRouter rows (non-dict, missing id/pricing, or non-finite pricing)."""
    if not isinstance(raw, dict):
        return True
    model_id = str(raw.get("id") or "").strip()
    if not model_id:
        return True
    pricing = raw.get("pricing")
    if not isinstance(pricing, dict):
        return True
    for key in ("prompt", "completion"):
        val = pricing.get(key)
        if val is None or val == "":
            return True
        if _to_float_raw(val) is None:
            return True
    return False


def parse_openrouter_payload_with_receipt(
    raw: Any,
    *,
    raw_bytes: bytes | None = None,
    source_url: str = OPENROUTER_MODELS_URL,
    fetched_at_utc: str | None = None,
    now_utc: datetime | None = None,
    max_receipt_age_seconds: int = 900,
    max_future_skew_seconds: int = 60,
    min_models: int = 1,
    max_malformed_ratio: float = 0.25,
    base_receipt: LiveFeedReceipt | None = None,
) -> tuple[list[LLMModelQuote], LiveFeedReceipt]:
    """Validate and parse an OpenRouter /api/v1/models payload with SHA-256 receipt & guards.

    Fail-closed negative controls:
    - Propagates HTTP / JSON parse errors from base_receipt
    - Rejects missing/invalid/stale/future-skewed fetched_at_utc or stale HTTP Date header
    - Rejects non-dict root, missing/non-list 'data', empty feed, or >25% malformed rows
    - Rejects NaN/Inf prices via hardened _to_float_raw
    """
    now = now_utc or datetime.now(timezone.utc)
    fetched_iso = fetched_at_utc or (base_receipt.fetched_at_utc if base_receipt else utc_now_iso())
    url = base_receipt.source_url if base_receipt else source_url
    if raw_bytes is None:
        encoded = json.dumps(raw, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    else:
        encoded = raw_bytes
    raw_sha = base_receipt.raw_body_sha256 if base_receipt else sha256_bytes(encoded)
    raw_len = base_receipt.raw_bytes_len if base_receipt else len(encoded)
    canon_sha = base_receipt.canonical_json_sha256 if (base_receipt and base_receipt.canonical_json_sha256) else raw_json_sha256(raw)

    def _fail(
        status: FeedGuardStatus,
        reasons: list[str],
        *,
        stale: bool = False,
        malformed: bool = False,
        age_seconds: float | None = None,
        feed_as_of_utc: str | None = None,
    ) -> tuple[list[LLMModelQuote], LiveFeedReceipt]:
        receipt = LiveFeedReceipt(
            feed_name="openrouter_models",
            source_url=url,
            http_status=base_receipt.http_status if base_receipt else 200,
            content_type=base_receipt.content_type if base_receipt else "application/json",
            raw_bytes_len=raw_len,
            raw_body_sha256=raw_sha,
            canonical_json_sha256=canon_sha,
            fetched_at_utc=fetched_iso,
            http_date_header=base_receipt.http_date_header if base_receipt else None,
            feed_as_of_utc=feed_as_of_utc,
            age_seconds=round(age_seconds, 2) if age_seconds is not None else None,
            item_count=0,
            stale=stale,
            malformed=malformed,
            guard_status=status,
            guard_reasons=reasons,
        )
        return [], receipt

    if base_receipt is not None and base_receipt.guard_status in {
        FeedGuardStatus.HTTP_ERROR,
        FeedGuardStatus.MALFORMED_FEED,
    }:
        return [], base_receipt

    fetched_dt = _parse_iso_utc(fetched_iso)
    if fetched_dt is None:
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            [f"Invalid fetched_at_utc timestamp: {fetched_iso!r}"],
            malformed=True,
        )
    receipt_age = (now - fetched_dt).total_seconds()
    if receipt_age < -float(max_future_skew_seconds):
        return _fail(
            FeedGuardStatus.FUTURE_CLOCK_SKEW,
            [f"OpenRouter receipt timestamp is {abs(receipt_age):.1f}s in the future (limit={max_future_skew_seconds}s)."],
            stale=True,
            age_seconds=receipt_age,
        )
    if receipt_age > float(max_receipt_age_seconds):
        return _fail(
            FeedGuardStatus.STALE_FEED,
            [f"OpenRouter receipt age {receipt_age:.1f}s exceeds max_receipt_age_seconds={max_receipt_age_seconds}s."],
            stale=True,
            age_seconds=receipt_age,
        )

    http_date_dt = _parse_http_date_utc(base_receipt.http_date_header if base_receipt else None)
    effective_age = receipt_age
    feed_as_of = fetched_iso
    if http_date_dt is not None:
        http_date_age = (now - http_date_dt).total_seconds()
        feed_as_of = http_date_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        if http_date_age > float(max_receipt_age_seconds):
            return _fail(
                FeedGuardStatus.STALE_FEED,
                [
                    f"OpenRouter HTTP Date header ({feed_as_of}) is stale by {http_date_age:.1f}s "
                    f"(limit={max_receipt_age_seconds}s)."
                ],
                stale=True,
                age_seconds=http_date_age,
                feed_as_of_utc=feed_as_of,
            )
        effective_age = max(receipt_age, max(0.0, http_date_age))

    if not isinstance(raw, dict):
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            [f"Expected JSON object with 'data' list from OpenRouter, got {type(raw).__name__}."],
            malformed=True,
            age_seconds=effective_age,
            feed_as_of_utc=feed_as_of,
        )

    items = raw.get("data")
    if not isinstance(items, list) or len(items) == 0:
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            ["OpenRouter payload missing non-empty 'data' array."],
            malformed=True,
            age_seconds=effective_age,
            feed_as_of_utc=feed_as_of,
        )

    malformed_rows = 0
    models: list[LLMModelQuote] = []
    seen: set[str] = set()
    for entry in items:
        if _is_malformed_model_entry(entry):
            malformed_rows += 1
            continue
        q = parse_openrouter_model(entry, fetched_iso)
        if q is None:
            malformed_rows += 1
            continue
        if q.model_id not in seen:
            seen.add(q.model_id)
            models.append(q)

    malformed_ratio = malformed_rows / len(items)
    if malformed_ratio > max_malformed_ratio:
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            [
                f"OpenRouter feed has excessive malformed model entries: "
                f"{malformed_rows}/{len(items)} ({malformed_ratio:.1%} > {max_malformed_ratio:.0%})."
            ],
            malformed=True,
            age_seconds=effective_age,
            feed_as_of_utc=feed_as_of,
        )

    if len(models) < min_models:
        return _fail(
            FeedGuardStatus.MALFORMED_FEED,
            [f"OpenRouter feed returned {len(models)} valid models (< required min_models={min_models})."],
            malformed=True,
            age_seconds=effective_age,
            feed_as_of_utc=feed_as_of,
        )

    receipt = LiveFeedReceipt(
        feed_name="openrouter_models",
        source_url=url,
        http_status=base_receipt.http_status if base_receipt else 200,
        content_type=base_receipt.content_type if base_receipt else "application/json",
        raw_bytes_len=raw_len,
        raw_body_sha256=raw_sha,
        canonical_json_sha256=canon_sha,
        fetched_at_utc=fetched_iso,
        http_date_header=base_receipt.http_date_header if base_receipt else None,
        feed_as_of_utc=feed_as_of,
        age_seconds=round(max(0.0, effective_age), 2),
        item_count=len(models),
        stale=False,
        malformed=False,
        guard_status=FeedGuardStatus.VERIFIED,
        guard_reasons=[],
    )
    return models, receipt


async def fetch_openrouter_models_with_receipt(
    client: httpx.AsyncClient,
    *,
    now_utc: datetime | None = None,
    max_receipt_age_seconds: int = 900,
    min_models: int = 1,
) -> tuple[list[LLMModelQuote], LiveFeedReceipt]:
    """Fetch OpenRouter /api/v1/models and return validated quotes with SHA-256 receipt."""
    parsed, raw_bytes, base_receipt = await fetch_json_with_receipt(
        client,
        "GET",
        OPENROUTER_MODELS_URL,
        feed_name="openrouter_models",
        retries=2,
        backoff_seconds=1.0,
    )
    return parse_openrouter_payload_with_receipt(
        parsed,
        raw_bytes=raw_bytes,
        source_url=base_receipt.source_url,
        fetched_at_utc=base_receipt.fetched_at_utc,
        now_utc=now_utc,
        max_receipt_age_seconds=max_receipt_age_seconds,
        min_models=min_models,
        base_receipt=base_receipt,
    )
