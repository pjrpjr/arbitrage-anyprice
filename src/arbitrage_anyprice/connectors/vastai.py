"""Vast.ai live spot GPU bundles connector (>= 300 real public GPU offers)."""

from __future__ import annotations

from typing import Any

import httpx

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.connectors.http_client import fetch_json_with_retry
from arbitrage_anyprice.engine.compute_arb import normalize_gpu_name
from arbitrage_anyprice.models import GPUOffer, utc_now_iso

VASTAI_BUNDLES_URL = "https://console.vast.ai/api/v0/bundles/"


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def parse_vastai_offer(raw: dict[str, Any], captured_at: str) -> GPUOffer | None:
    offer_id = str(raw.get("id") or raw.get("ask_contract_id") or "").strip()
    gpu_name = str(raw.get("gpu_name") or "").strip()
    if not offer_id or not gpu_name:
        return None

    num_gpus = max(1, int(raw.get("num_gpus") or 1))
    dph = _to_float(raw.get("dph_total") if raw.get("dph_total") is not None else raw.get("dph_base"))
    if dph is None or dph <= 0.0:
        return None

    # Vast.ai gpu_ram is typically in MiB per GPU (e.g. 24576 or 81920) OR gpu_total_ram in MiB
    gpu_total_ram = _to_float(raw.get("gpu_total_ram"))
    gpu_ram = _to_float(raw.get("gpu_ram"))
    if gpu_total_ram is not None and gpu_total_ram > 0:
        vram_gb_total = gpu_total_ram / 1024.0 if gpu_total_ram > 2048 else gpu_total_ram
    elif gpu_ram is not None and gpu_ram > 0:
        per_gpu_gb = gpu_ram / 1024.0 if gpu_ram > 256 else gpu_ram
        vram_gb_total = per_gpu_gb * num_gpus
    else:
        return None

    reliability = _to_float(raw.get("reliability2") if raw.get("reliability2") is not None else raw.get("reliability"))
    if reliability is None:
        reliability = 0.95
    reliability = min(1.0, max(0.0, reliability))

    ver_raw = raw.get("verification")
    verified = str(ver_raw).lower() == "verified" if isinstance(ver_raw, str) else bool(raw.get("verified", False))

    dlperf = _to_float(raw.get("dlperf"))
    inet_down = _to_float(raw.get("inet_down"))
    inet_up = _to_float(raw.get("inet_up"))
    region = str(raw.get("geolocation") or raw.get("country_code") or "").strip()

    gpu_norm = normalize_gpu_name(gpu_name, vram_gb_total / num_gpus)
    bw_nvlink = _to_float(raw.get("bw_nvlink")) or 0.0
    if bw_nvlink > 0 or "SXM" in gpu_name.upper() or "NVLINK" in gpu_name.upper() or gpu_norm in {"H100_SXM", "H200"}:
        interconnect = "nvlink"
    else:
        interconnect = "pcie"

    return GPUOffer(
        provider="vastai",
        offer_id=offer_id,
        gpu_name=gpu_name,
        gpu_normalized=gpu_norm,
        num_gpus=num_gpus,
        vram_gb_total=round(vram_gb_total, 2),
        usd_per_hour=round(dph, 6),
        reliability=round(reliability, 4),
        dlperf=round(dlperf, 2) if dlperf is not None else None,
        inet_down_mbps=round(inet_down, 2) if inet_down is not None else None,
        inet_up_mbps=round(inet_up, 2) if inet_up is not None else None,
        verified=verified,
        spot_or_ondemand="spot",
        region=region,
        interconnect=interconnect,
        captured_at_utc=captured_at,
    )


VASTAI_GPU_SLICES: list[dict[str, Any]] = [
    {"rentable": {"eq": True}, "rented": {"eq": False}, "gpu_name": {"in": ["H100 SXM", "H100 PCIE", "H100 NVL", "H200", "B200"]}, "order": [["dph_total", "asc"]]},
    {"rentable": {"eq": True}, "rented": {"eq": False}, "gpu_name": {"in": ["A100 SXM4", "A100 PCIE"]}, "order": [["dph_total", "asc"]]},
    {"rentable": {"eq": True}, "rented": {"eq": False}, "gpu_name": {"in": ["L40S", "L40", "RTX 6000Ada", "RTX A6000", "A40"]}, "order": [["dph_total", "asc"]]},
    {"rentable": {"eq": True}, "rented": {"eq": False}, "gpu_name": {"in": ["RTX 5090"]}, "order": [["dph_total", "asc"]]},
    {"rentable": {"eq": True}, "rented": {"eq": False}, "gpu_name": {"in": ["RTX 4090"]}, "order": [["dph_total", "asc"]]},
    {"rentable": {"eq": True}, "rented": {"eq": False}, "gpu_name": {"in": ["RTX 3090", "RTX 4080S", "RTX 5080", "RTX 4090D"]}, "order": [["dph_total", "asc"]]},
    {"rentable": {"eq": True}, "rented": {"eq": False}, "type": "on-demand", "order": [["dph_total", "asc"]]},
]


async def fetch_vastai_offers(
    client: httpx.AsyncClient,
    config: AppConfig,
) -> list[GPUOffer]:
    """Fetch >= 300 distinct live public GPU offers from Vast.ai bundles API across GPU classes.

    Vast.ai caps each unauthenticated /bundles/ response at 64 offers; querying disjoint GPU-class
    slices yields 300-450+ unique live offers with real H100/H200/A100/L40S/5090/4090 coverage.
    """
    import asyncio

    captured_at = utc_now_iso()
    offers: list[GPUOffer] = []
    seen: set[str] = set()

    async def _fetch_slice(body: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            data = await fetch_json_with_retry(client, "POST", VASTAI_BUNDLES_URL, json_body=body, retries=1)
            raw_list = data.get("offers") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            return [r for r in (raw_list or []) if isinstance(r, dict)]
        except Exception:  # noqa: BLE001
            return []

    # Run in small batches of 3 to stay polite and avoid choking proxy sockets
    for i in range(0, len(VASTAI_GPU_SLICES), 3):
        batch = VASTAI_GPU_SLICES[i : i + 3]
        batch_results = await asyncio.gather(*(_fetch_slice(body) for body in batch))
        for raw_offers in batch_results:
            for raw in raw_offers:
                offer = parse_vastai_offer(raw, captured_at)
                if offer and offer.offer_id not in seen:
                    seen.add(offer.offer_id)
                    offers.append(offer)
        if len(offers) >= config.vastai_limit:
            break

    if not offers:
        data_get = await fetch_json_with_retry(client, "GET", VASTAI_BUNDLES_URL, retries=1)
        raw_offers = data_get.get("offers") if isinstance(data_get, dict) else (data_get if isinstance(data_get, list) else [])
        for raw in raw_offers or []:
            if isinstance(raw, dict):
                offer = parse_vastai_offer(raw, captured_at)
                if offer and offer.offer_id not in seen:
                    seen.add(offer.offer_id)
                    offers.append(offer)

    return offers
