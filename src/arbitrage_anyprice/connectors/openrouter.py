"""OpenRouter live LLM API pricing connector (300+ models + open-weight/VRAM metadata)."""

from __future__ import annotations

import re
from typing import Any

import httpx

from arbitrage_anyprice.connectors.http_client import fetch_json_with_retry
from arbitrage_anyprice.engine.compute_arb import required_vram_gb
from arbitrage_anyprice.models import LLMModelQuote, utc_now_iso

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
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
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
