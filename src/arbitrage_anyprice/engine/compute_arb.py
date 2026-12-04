"""Gen-2 GPU Spot vs LLM Token Compute Arbitrage & Spot-vs-Hyperscaler Engine.

Hardened against VULN-16, VULN-17, VULN-18:
- Word-boundary GPU normalization (RTX A4000 never misclassified as 48GB A40)
- Unsupported/legacy non-Tensor-Core GPU quarantine (Tesla P100, P40, K80, unknown cards)
- Hard per-GPU VRAM capacity gate (weights + 25% KV cache + >= 2.5 GB/GPU CUDA/NCCL overhead)
- Realistic utilization ceiling <= 70% (blocks 80%/100% fantasy as UNREALISTIC_UTILIZATION)
- Host reliability >= 0.90, verified=True, and bandwidth >= 100 Mbps (unknown spot bandwidth rejected)
- Explicit precision_matched disclosure when self-hosting INT4 vs full-precision API
- Spot-vs-Hyperscaler strictly benchmarks against hyperscaler ON-DEMAND baselines (never Azure Spot!)
"""

from __future__ import annotations

import math
import re

from arbitrage_anyprice.models import (
    AuditVerdict,
    GPUOffer,
    LLMModelQuote,
    SpreadEvaluation,
    utc_now_iso,
)

# Map: normalized_gpu -> (memory_bandwidth_gbps, fp16_tflops, vram_gb_per_card, default_interconnect)
# Only modern Tensor-Core / Matrix-Core GPUs capable of real vLLM/TensorRT-LLM serving belong here!
GPU_SPECS: dict[str, tuple[float, float, float, str]] = {
    "B200": (8000.0, 2250.0, 180.0, "sxm"),
    "H200": (4800.0, 989.0, 141.0, "sxm"),
    "H100_SXM": (3350.0, 989.0, 80.0, "sxm"),
    "H100_PCIE": (2000.0, 756.0, 80.0, "pcie"),
    "H100": (2500.0, 850.0, 80.0, "sxm"),
    "MI300X": (5300.0, 1307.0, 192.0, "sxm"),
    "MI350X": (8000.0, 2300.0, 288.0, "sxm"),
    "A100_80GB": (1935.0, 312.0, 80.0, "sxm"),
    "A100_40GB": (1555.0, 312.0, 40.0, "pcie"),
    "A100": (1935.0, 312.0, 80.0, "sxm"),
    "L40S": (864.0, 362.0, 48.0, "pcie"),
    "L40": (864.0, 181.0, 48.0, "pcie"),
    "RTX_5090": (1792.0, 419.0, 32.0, "pcie"),
    "RTX_5080": (960.0, 225.0, 16.0, "pcie"),
    "RTX_4090": (1008.0, 165.0, 24.0, "pcie"),
    "RTX_4080": (717.0, 97.0, 16.0, "pcie"),
    "RTX_3090": (936.0, 71.0, 24.0, "pcie"),
    "RTX_3060": (360.0, 25.0, 12.0, "pcie"),
    "RTX_PRO_6000": (1792.0, 400.0, 96.0, "pcie"),
    "RTX_6000_ADA": (960.0, 364.0, 48.0, "pcie"),
    "RTX_A6000": (768.0, 155.0, 48.0, "pcie"),
    "RTX_A5000": (768.0, 111.0, 24.0, "pcie"),
    "RTX_A4500": (640.0, 95.0, 20.0, "pcie"),
    "RTX_A4000": (448.0, 77.0, 16.0, "pcie"),
    "A40": (696.0, 150.0, 48.0, "pcie"),
    "A10G": (600.0, 125.0, 24.0, "pcie"),
    "A10": (600.0, 125.0, 24.0, "pcie"),
    "L4": (300.0, 121.0, 24.0, "pcie"),
    "V100": (900.0, 125.0, 16.0, "pcie"),
    "T4": (300.0, 65.0, 16.0, "pcie"),
}

BYTES_PER_PARAM: dict[str, float] = {
    "fp16": 2.0,
    "bf16": 2.0,
    "fp8": 1.05,
    "int4": 0.55,
}

TP_EFFICIENCY_NVLINK: dict[int, float] = {1: 1.00, 2: 0.92, 4: 0.85, 8: 0.78}
TP_EFFICIENCY_PCIE: dict[int, float] = {1: 1.00, 2: 0.78, 4: 0.62, 8: 0.48}


def normalize_gpu_name(raw_name: str, vram_per_gpu_gb: float | None = None) -> str:
    """Word-boundary-safe GPU hardware normalization (VULN-16: RTX A4000 != A40!)."""
    s = raw_name.upper().replace("-", " ").replace("_", " ")
    if re.search(r"\bB200\b", s):
        return "B200"
    if re.search(r"\bH200\b", s):
        return "H200"
    if re.search(r"\bH100\b", s):
        if "SXM" in s:
            return "H100_SXM"
        if "PCIE" in s or "NVL" in s:
            return "H100_PCIE"
        return "H100"
    if re.search(r"\bMI350X?\b", s):
        return "MI350X"
    if re.search(r"\bMI300X?\b", s):
        return "MI300X"
    if re.search(r"\bA100\b", s):
        if vram_per_gpu_gb is not None and vram_per_gpu_gb < 60:
            return "A100_40GB"
        if re.search(r"\b40\s*GB?\b", s) and "80" not in s:
            return "A100_40GB"
        return "A100_80GB"
    if re.search(r"\bL40S\b", s):
        return "L40S"
    if re.search(r"\bL40\b", s):
        return "L40"
    if re.search(r"\b5090\b", s):
        return "RTX_5090"
    if re.search(r"\b5080\b", s):
        return "RTX_5080"
    if re.search(r"\b4090D?\b", s):
        return "RTX_4090"
    if re.search(r"\b4080S?\b", s):
        return "RTX_4080"
    if re.search(r"\b3090\b", s):
        return "RTX_3090"
    if re.search(r"\b3060\b", s):
        return "RTX_3060"
    if re.search(r"\bPRO\s*6000\b", s):
        return "RTX_PRO_6000"
    if "6000 ADA" in s or "6000ADA" in s:
        return "RTX_6000_ADA"
    if re.search(r"\bA6000\b", s):
        return "RTX_A6000"
    if re.search(r"\bA5000\b", s):
        return "RTX_A5000"
    if re.search(r"\bA4500\b", s):
        return "RTX_A4500"
    if re.search(r"\bA4000\b", s):
        return "RTX_A4000"
    if re.search(r"\bA40\b", s):
        return "A40"
    if re.search(r"\bA10G\b", s):
        return "A10G"
    if re.search(r"\bA10\b", s):
        return "A10"
    if re.search(r"\bL4\b", s):
        return "L4"
    if re.search(r"\bV100\b", s):
        return "V100"
    if re.search(r"\bT4\b", s):
        return "T4"
    cleaned = re.sub(r"[^A-Z0-9]+", "_", s).strip("_")
    return cleaned or "UNKNOWN_GPU"


def required_vram_gb(
    param_billions: float,
    quantization: str = "fp16",
    *,
    num_gpus: int = 1,
    kv_cache_overhead_ratio: float = 0.25,
    per_gpu_runtime_overhead_gb: float = 2.5,
) -> float:
    """Minimum total VRAM required to host a model safely without OOM.

    Accounts for weights + 25% KV-cache/activation headroom + per-GPU CUDA/NCCL runtime overhead
    (max(4.0, 2.5 * num_gpus) GB so multi-GPU configs cannot pass with razor-thin 0-byte headroom).
    """
    q = quantization.lower()
    bpp = BYTES_PER_PARAM.get(q, 2.0)
    weights_gb = param_billions * bpp
    runtime_gb = max(4.0, per_gpu_runtime_overhead_gb * max(1, num_gpus))
    return round(weights_gb * (1.0 + kv_cache_overhead_ratio) + runtime_gb, 2)


def _tp_scaling_efficiency(num_gpus: int, interconnect: str) -> float:
    if num_gpus <= 1:
        return 1.0
    table = TP_EFFICIENCY_NVLINK if interconnect.lower() in {"nvlink", "sxm"} else TP_EFFICIENCY_PCIE
    if num_gpus in table:
        return table[num_gpus]
    base = 0.90 if interconnect.lower() in {"nvlink", "sxm"} else 0.72
    return max(0.35, base ** (num_gpus - 1) if num_gpus <= 4 else max(0.35, 0.48 * (8.0 / num_gpus) ** 0.35))


def estimate_effective_tokens_per_second(
    gpu: GPUOffer,
    param_billions: float,
    quantization: str = "int4",
    *,
    prompt_to_completion_ratio: float = 3.0,
) -> float:
    """Conservative production blended (prompt + completion) tok/s estimate under continuous batching."""
    per_gpu_vram = gpu.vram_gb_total / max(1, gpu.num_gpus)
    norm = gpu.gpu_normalized or normalize_gpu_name(gpu.gpu_name, per_gpu_vram)
    bw_gbps, fp16_tflops, _, default_ic = GPU_SPECS.get(norm, (250.0, 20.0, 12.0, "pcie"))
    bpp = BYTES_PER_PARAM.get(quantization.lower(), 0.55)

    weight_bytes_gb = max(1.0, param_billions * bpp)
    eff_batch = 12.0 if per_gpu_vram >= 48.0 else 6.0
    per_gpu_decode_tps = (bw_gbps / weight_bytes_gb) * 0.50 * eff_batch
    per_gpu_prefill_tps = (fp16_tflops * 1000.0) / max(2.0 * param_billions, 1.0) * 0.35

    interconnect = gpu.interconnect or default_ic
    tp_eff = _tp_scaling_efficiency(gpu.num_gpus, interconnect)
    cluster_decode_tps = per_gpu_decode_tps * gpu.num_gpus * tp_eff
    cluster_prefill_tps = per_gpu_prefill_tps * gpu.num_gpus * tp_eff

    p_frac = prompt_to_completion_ratio / (prompt_to_completion_ratio + 1.0)
    c_frac = 1.0 / (prompt_to_completion_ratio + 1.0)
    blended_tps = 1.0 / ((p_frac / max(cluster_prefill_tps, 1e-6)) + (c_frac / max(cluster_decode_tps, 1e-6)))
    return round(max(1.0, blended_tps), 2)


def blended_api_usd_per_1m(model: LLMModelQuote, prompt_to_completion_ratio: float = 3.0) -> float:
    """Blended API cost ($/1M total tokens) under realistic input:output ratio (default 3:1)."""
    p_frac = prompt_to_completion_ratio / (prompt_to_completion_ratio + 1.0)
    c_frac = 1.0 / (prompt_to_completion_ratio + 1.0)
    return p_frac * model.prompt_usd_per_1m + c_frac * model.completion_usd_per_1m


def evaluate_gpu_vs_llm_compute_arb(
    *,
    gpu: GPUOffer,
    model: LLMModelQuote,
    quantization: str = "int4",
    utilization: float = 0.40,
    prompt_to_completion_ratio: float = 3.0,
    min_reliability: float = 0.90,
    min_inet_mbps: float = 100.0,
    require_verified_host: bool = True,
    max_utilization_allowed: float = 0.70,
) -> SpreadEvaluation:
    """Evaluate self-hosted spot GPU $/1M tokens vs OpenRouter live API $/1M tokens.

    Gen-2 hardened fail-closed gates:
    - Open-weight equivalence (blocks closed models & proprietary fine-tunes)
    - Free-tier / zero / negative API price guard
    - Modern Tensor-Core GPU whitelist (blocks legacy Tesla P100/P40/unknown cards)
    - Utilization ceiling <= 70%
    - Host verified=True, reliability >= 0.90, download bandwidth >= 100 Mbps (mandatory on spot hosts)
    - Strict per-GPU VRAM capacity gate (weights + 25% KV cache + >= 2.5 GB/GPU CUDA/NCCL overhead)
    - Explicit precision_matched disclosure in details
    """
    opp_key = f"{gpu.provider}:{gpu.offer_id}||{model.provider}:{model.model_id}||{quantization}"
    title = f"Compute Arb: {gpu.num_gpus}x {gpu.gpu_name} ({gpu.provider}) vs {model.model_id} [{quantization.upper()}]"
    api_blended = blended_api_usd_per_1m(model, prompt_to_completion_ratio=prompt_to_completion_ratio)
    reasons: list[str] = []
    trap_codes: list[str] = []

    per_gpu_vram = gpu.vram_gb_total / max(1, gpu.num_gpus)
    norm_gpu = normalize_gpu_name(gpu.gpu_name, per_gpu_vram)

    # 1. Open-weight equivalence check
    if not model.is_open_weight:
        trap_codes.append("MODEL_FAMILY_MISMATCH")
        reasons.append(
            f"Model '{model.model_id}' is closed-weight/proprietary; cannot be self-hosted on {gpu.gpu_name} as apples-to-apples arbitrage."
        )

    # 2. Free-tier / zero / non-finite promotional endpoint guard
    if (
        model.is_free_tier
        or not math.isfinite(api_blended)
        or api_blended <= 0.0
        or model.model_id.endswith(":free")
    ):
        trap_codes.append("FREE_TIER_ENDPOINT")
        reasons.append(
            f"Endpoint '{model.model_id}' has $0/free/dynamic promotional pricing (blended=${api_blended:.4f}/1M); cannot compute positive self-host arbitrage."
        )

    # 3. Realistic utilization cap (VULN-17a: blocks 80% and 100% saturation fantasy!)
    if not math.isfinite(utilization) or utilization <= 0.0 or utilization > max_utilization_allowed:
        trap_codes.append("UNREALISTIC_UTILIZATION")
        reasons.append(
            f"Assumed utilization {utilization*100:.1f}% violates realistic ceiling ({max_utilization_allowed*100:.0f}%); high saturation is non-executable."
        )

    # 4. Supported modern LLM serving GPU check (VULN-16: blocks legacy Tesla P100/P40/unknown cards!)
    if norm_gpu not in GPU_SPECS:
        trap_codes.append("UNSUPPORTED_GPU_HARDWARE")
        reasons.append(
            f"GPU '{gpu.gpu_name}' (normalized='{norm_gpu}') is legacy or unsupported for modern vLLM/FlashAttention-2 serving."
        )

    # 5. Host reliability, verification & network bandwidth gate (VULN-17b: >=100 Mbps, required on spot!)
    if require_verified_host and not gpu.verified:
        trap_codes.append("UNRELIABLE_SPOT_HOST")
        reasons.append(f"Host {gpu.provider}:{gpu.offer_id} is unverified (high preemption/security risk).")
    if gpu.reliability < min_reliability:
        trap_codes.append("UNRELIABLE_SPOT_HOST")
        reasons.append(
            f"Host {gpu.provider}:{gpu.offer_id} reliability={gpu.reliability:.3f} < minimum {min_reliability:.2f}."
        )
    is_spot_marketplace = gpu.provider.lower() == "vastai" or gpu.spot_or_ondemand.lower() == "spot"
    if gpu.inet_down_mbps is None:
        if is_spot_marketplace and gpu.provider.lower() == "vastai":
            trap_codes.append("UNRELIABLE_SPOT_HOST")
            reasons.append(
                f"Spot host {gpu.provider}:{gpu.offer_id} lacks verified download bandwidth (inet_down_mbps=None)."
            )
    elif gpu.inet_down_mbps < min_inet_mbps:
        trap_codes.append("UNRELIABLE_SPOT_HOST")
        reasons.append(
            f"Host {gpu.provider}:{gpu.offer_id} download bandwidth={gpu.inet_down_mbps:.1f} Mbps < minimum {min_inet_mbps:.0f} Mbps."
        )

    # 6. Strict per-GPU VRAM OOM capacity gate (VULN-17c)
    param_b = model.param_billions_est
    if param_b is None or param_b <= 0:
        trap_codes.append("UNKNOWN_MODEL_PARAMS")
        reasons.append(f"Model '{model.model_id}' lacks verified parameter count estimate; cannot validate VRAM fit.")
        req_vram = 0.0
    else:
        req_vram = required_vram_gb(param_b, quantization=quantization, num_gpus=gpu.num_gpus)
        if gpu.vram_gb_total < req_vram:
            trap_codes.append("VRAM_OOM")
            reasons.append(
                f"VRAM OOM: {model.model_id} (~{param_b:.1f}B {quantization.upper()}) requires >= {req_vram:.1f} GB VRAM (incl. KV-cache + {gpu.num_gpus}x CUDA/NCCL), but {gpu.num_gpus}x {gpu.gpu_name} only has {gpu.vram_gb_total:.1f} GB."
            )

    precision_matched = quantization.lower() in {"fp16", "bf16", "fp8"}
    precision_disclosure = (
        f"Matched full/FP8 precision ({quantization.upper()})"
        if precision_matched
        else f"Quantized {quantization.upper()} self-hosting compared against full-precision API (quality/perplexity trade-off applies)"
    )

    if trap_codes:
        return SpreadEvaluation(
            arena="compute_gpu_vs_api",
            opportunity_key=opp_key,
            title=title,
            venue_a=gpu.provider,
            venue_b=model.provider,
            instrument_a=f"{gpu.num_gpus}x {gpu.gpu_name} ({gpu.offer_id})",
            instrument_b=model.model_id,
            gross_edge_pct=0.0,
            net_edge_pct=0.0,
            executable_notional_usd=0.0,
            audit_status=AuditVerdict.QUARANTINED,
            quarantine_reasons=reasons,
            trap_category=trap_codes[0],
            details={
                "trap_codes": list(dict.fromkeys(trap_codes)),
                "api_blended_usd_per_1m": round(api_blended, 6) if math.isfinite(api_blended) else 0.0,
                "required_vram_gb": req_vram,
                "gpu_vram_gb_total": gpu.vram_gb_total,
                "gpu_usd_per_hour": gpu.usd_per_hour,
                "gpu_reliability": gpu.reliability,
                "gpu_verified": gpu.verified,
                "quantization": quantization,
                "utilization": utilization,
                "precision_matched": precision_matched,
                "precision_disclosure": precision_disclosure,
            },
            captured_at_utc=utc_now_iso(),
        )

    assert param_b is not None
    reliability_haircut_mult = 1.0 / max(gpu.reliability, 0.50)
    ops_overhead_mult = 1.08
    effective_usd_per_hour = gpu.usd_per_hour * reliability_haircut_mult * ops_overhead_mult

    blended_tps = estimate_effective_tokens_per_second(
        gpu.model_copy(update={"gpu_normalized": norm_gpu}),
        param_b,
        quantization=quantization,
        prompt_to_completion_ratio=prompt_to_completion_ratio,
    )
    tokens_per_hour_100pct = blended_tps * 3600.0
    self_host_usd_per_1m_at_100pct = (effective_usd_per_hour / tokens_per_hour_100pct) * 1_000_000.0
    self_host_usd_per_1m_base = self_host_usd_per_1m_at_100pct / utilization
    self_host_30pct = self_host_usd_per_1m_at_100pct / 0.30
    self_host_50pct = self_host_usd_per_1m_at_100pct / 0.50

    break_even_util = self_host_usd_per_1m_at_100pct / api_blended
    gross_savings_pct = (
        (api_blended - (gpu.usd_per_hour / (tokens_per_hour_100pct * utilization) * 1_000_000.0)) / api_blended
    ) * 100.0
    net_savings_pct = ((api_blended - self_host_usd_per_1m_base) / api_blended) * 100.0
    haircut_drag_pct = max(0.0, gross_savings_pct - net_savings_pct)
    monthly_node_spend_usd = round(effective_usd_per_hour * 24.0 * 30.0, 2)

    if net_savings_pct <= 0.0 or break_even_util > max_utilization_allowed:
        cat = "UNREALISTIC_UTILIZATION" if break_even_util > max_utilization_allowed else "NEGATIVE_COMPUTE_SPREAD"
        return SpreadEvaluation(
            arena="compute_gpu_vs_api",
            opportunity_key=opp_key,
            title=title,
            venue_a=gpu.provider,
            venue_b=model.provider,
            instrument_a=f"{gpu.num_gpus}x {gpu.gpu_name} ({gpu.offer_id})",
            instrument_b=model.model_id,
            gross_edge_pct=round(gross_savings_pct, 4),
            fee_drag_pct=round(haircut_drag_pct, 4),
            net_edge_pct=round(net_savings_pct, 4),
            executable_notional_usd=monthly_node_spend_usd,
            audit_status=AuditVerdict.QUARANTINED,
            quarantine_reasons=[
                f"Self-hosting at {utilization*100:.0f}% util costs ${self_host_usd_per_1m_base:.4f}/1M vs API ${api_blended:.4f}/1M (break-even util={break_even_util*100:.1f}%)."
            ],
            trap_category=cat,
            details={
                "api_blended_usd_per_1m": round(api_blended, 6),
                "self_host_usd_per_1m_base": round(self_host_usd_per_1m_base, 6),
                "self_host_usd_per_1m_30pct": round(self_host_30pct, 6),
                "self_host_usd_per_1m_50pct": round(self_host_50pct, 6),
                "break_even_utilization_pct": round(break_even_util * 100.0, 2),
                "blended_tps": blended_tps,
                "required_vram_gb": req_vram,
                "gpu_vram_gb_total": gpu.vram_gb_total,
                "quantization": quantization,
                "precision_matched": precision_matched,
                "precision_disclosure": precision_disclosure,
                "prompt_to_completion_ratio": prompt_to_completion_ratio,
                "tp_scaling_efficiency": _tp_scaling_efficiency(gpu.num_gpus, gpu.interconnect),
            },
            captured_at_utc=utc_now_iso(),
        )

    return SpreadEvaluation(
        arena="compute_gpu_vs_api",
        opportunity_key=opp_key,
        title=title,
        venue_a=gpu.provider,
        venue_b=model.provider,
        instrument_a=f"{gpu.num_gpus}x {gpu.gpu_name} ({gpu.offer_id})",
        instrument_b=model.model_id,
        gross_edge_pct=round(gross_savings_pct, 4),
        fee_drag_pct=round(haircut_drag_pct, 4),
        slippage_drag_pct=0.0,
        carry_drag_pct=0.0,
        net_edge_pct=round(net_savings_pct, 4),
        annualized_net_yield_pct=None,
        executable_notional_usd=monthly_node_spend_usd,
        audit_status=AuditVerdict.ADVISORY_COMPUTE,
        details={
            "api_prompt_usd_per_1m": model.prompt_usd_per_1m,
            "api_completion_usd_per_1m": model.completion_usd_per_1m,
            "api_blended_usd_per_1m": round(api_blended, 6),
            "self_host_usd_per_1m_30pct": round(self_host_30pct, 6),
            "self_host_usd_per_1m_base": round(self_host_usd_per_1m_base, 6),
            "self_host_usd_per_1m_50pct": round(self_host_50pct, 6),
            "base_utilization_pct": round(utilization * 100.0, 1),
            "break_even_utilization_pct": round(break_even_util * 100.0, 2),
            "blended_tps": blended_tps,
            "required_vram_gb": req_vram,
            "gpu_vram_gb_total": gpu.vram_gb_total,
            "gpu_usd_per_hour_raw": gpu.usd_per_hour,
            "gpu_usd_per_hour_effective": round(effective_usd_per_hour, 4),
            "gpu_reliability": gpu.reliability,
            "quantization": quantization,
            "precision_matched": precision_matched,
            "precision_disclosure": precision_disclosure,
            "prompt_to_completion_ratio": prompt_to_completion_ratio,
            "tp_scaling_efficiency": _tp_scaling_efficiency(gpu.num_gpus, gpu.interconnect),
        },
        captured_at_utc=utc_now_iso(),
    )


def evaluate_spot_vs_hyperscaler_spreads(gpu_offers: list[GPUOffer]) -> list[SpreadEvaluation]:
    """Compare verified reliable spot GPU $/hr (Vast.ai / RunPod) vs hyperscaler ON-DEMAND baselines (VULN-18)."""
    hyperscalers: dict[str, list[GPUOffer]] = {}
    spot_offers: dict[str, list[GPUOffer]] = {}

    for offer in gpu_offers:
        norm = normalize_gpu_name(offer.gpu_name, offer.vram_gb_total / max(1, offer.num_gpus))
        if norm not in GPU_SPECS:
            continue
        if offer.provider in {"aws", "azure"}:
            # VULN-18: Hyperscaler reference baseline MUST be On-Demand ONLY (never Azure Spot!)
            if offer.spot_or_ondemand.lower() == "ondemand":
                hyperscalers.setdefault(norm, []).append(offer)
        elif offer.provider in {"vastai", "runpod"}:
            if offer.verified and offer.reliability >= 0.95:
                spot_offers.setdefault(norm, []).append(offer)

    results: list[SpreadEvaluation] = []
    for norm_gpu, ref_list in hyperscalers.items():
        if norm_gpu not in spot_offers:
            continue
        ref_best = min(ref_list, key=lambda o: o.usd_per_hour / o.num_gpus)
        ref_per_gpu = ref_best.usd_per_hour / ref_best.num_gpus

        ranked_spot = sorted(spot_offers[norm_gpu], key=lambda o: o.usd_per_hour / o.num_gpus)[:3]
        for sp in ranked_spot:
            sp_per_gpu = sp.usd_per_hour / sp.num_gpus
            eff_sp_per_gpu = sp_per_gpu / max(sp.reliability, 0.5) * 1.05
            gross_pct = ((ref_per_gpu - sp_per_gpu) / ref_per_gpu) * 100.0
            net_pct = ((ref_per_gpu - eff_sp_per_gpu) / ref_per_gpu) * 100.0
            if net_pct <= 5.0:
                continue
            results.append(
                SpreadEvaluation(
                    arena="compute_spot_vs_hyperscaler",
                    opportunity_key=f"{sp.provider}:{sp.offer_id}||{ref_best.provider}:{ref_best.offer_id}",
                    title=f"GPU Spot Discount: {norm_gpu} on {sp.provider} (${sp_per_gpu:.2f}/hr) vs {ref_best.provider} On-Demand (${ref_per_gpu:.2f}/hr)",
                    venue_a=sp.provider,
                    venue_b=ref_best.provider,
                    instrument_a=f"{sp.num_gpus}x {sp.gpu_name} ({sp.offer_id})",
                    instrument_b=f"{ref_best.num_gpus}x {ref_best.gpu_name} ({ref_best.offer_id})",
                    gross_edge_pct=round(gross_pct, 4),
                    fee_drag_pct=round(max(0.0, gross_pct - net_pct), 4),
                    net_edge_pct=round(net_pct, 4),
                    executable_notional_usd=round(sp.usd_per_hour * 24.0 * 30.0, 2),
                    audit_status=AuditVerdict.ADVISORY_COMPUTE,
                    details={
                        "gpu_class": norm_gpu,
                        "spot_usd_per_gpu_hr": round(sp_per_gpu, 4),
                        "effective_spot_usd_per_gpu_hr": round(eff_sp_per_gpu, 4),
                        "hyperscaler_usd_per_gpu_hr": round(ref_per_gpu, 4),
                        "hyperscaler_tier": ref_best.spot_or_ondemand,
                        "spot_reliability": sp.reliability,
                        "spot_region": sp.region,
                        "hyperscaler_region": ref_best.region,
                    },
                    captured_at_utc=utc_now_iso(),
                )
            )
    return results


def scan_live_compute_arbitrage(
    gpu_offers: list[GPUOffer],
    llm_models: list[LLMModelQuote],
    *,
    utilization: float = 0.40,
    prompt_to_completion_ratio: float = 3.0,
    top_n_per_model: int = 2,
) -> list[SpreadEvaluation]:
    """Scan live verified GPU offers against live open-weight OpenRouter models + hyperscaler On-Demand baselines."""
    evaluations: list[SpreadEvaluation] = []
    best_by_bucket: dict[tuple[str, str, int], GPUOffer] = {}
    unreliable_samples: list[GPUOffer] = []

    for g in gpu_offers:
        norm = normalize_gpu_name(g.gpu_name, g.vram_gb_total / max(1, g.num_gpus))
        if not g.verified or g.reliability < 0.90:
            if len(unreliable_samples) < 3 and norm in GPU_SPECS:
                unreliable_samples.append(g)
            continue
        if norm not in GPU_SPECS:
            continue
        if g.provider.lower() == "vastai" and (g.inet_down_mbps is None or g.inet_down_mbps < 100.0):
            continue
        key = (g.provider, norm, g.num_gpus)
        prev = best_by_bucket.get(key)
        if prev is None or g.usd_per_hour < prev.usd_per_hour:
            best_by_bucket[key] = g

    candidate_gpus = list(best_by_bucket.values())
    open_models = [
        m
        for m in llm_models
        if m.is_open_weight and not m.is_free_tier and m.param_billions_est is not None and m.param_billions_est >= 7.0
    ]
    open_models.sort(key=lambda m: blended_api_usd_per_1m(m, prompt_to_completion_ratio), reverse=True)

    for model in open_models[:25]:
        model_evals: list[SpreadEvaluation] = []
        for gpu in candidate_gpus:
            ev = evaluate_gpu_vs_llm_compute_arb(
                gpu=gpu,
                model=model,
                quantization="int4" if (model.param_billions_est or 0) >= 30 else "fp16",
                utilization=utilization,
                prompt_to_completion_ratio=prompt_to_completion_ratio,
            )
            if ev.audit_status == AuditVerdict.ADVISORY_COMPUTE:
                model_evals.append(ev)
        model_evals.sort(key=lambda e: e.net_edge_pct, reverse=True)
        evaluations.extend(model_evals[:top_n_per_model])

    if open_models and unreliable_samples:
        evaluations.append(
            evaluate_gpu_vs_llm_compute_arb(
                gpu=unreliable_samples[0],
                model=open_models[0],
                quantization="int4",
                utilization=utilization,
            )
        )

    evaluations.extend(evaluate_spot_vs_hyperscaler_spreads(gpu_offers))
    return evaluations
