"""RunPod live GraphQL public gpuTypes pricing connector."""

from __future__ import annotations

from typing import Any

import httpx

from arbitrage_anyprice.connectors.http_client import fetch_json_with_retry
from arbitrage_anyprice.engine.compute_arb import normalize_gpu_name
from arbitrage_anyprice.models import GPUOffer, utc_now_iso

RUNPOD_GRAPHQL_URL = "https://api.runpod.io/graphql"

RUNPOD_GPU_QUERY = """
query GpuTypes {
  gpuTypes {
    id
    displayName
    memoryInGb
    secureCloud
    communityCloud
    securePrice
    communityPrice
    secureSpotPrice
    communitySpotPrice
    maxGpuCount
    lowestPrice {
      minimumBidPrice
      uninterruptablePrice
      stockStatus
    }
  }
}
"""


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        v = float(val)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def parse_runpod_gpu_types(raw_list: list[dict[str, Any]], captured_at: str) -> list[GPUOffer]:
    offers: list[GPUOffer] = []
    for item in raw_list:
        gpu_id = str(item.get("id") or "").strip()
        display = str(item.get("displayName") or gpu_id).strip()
        vram = _to_float(item.get("memoryInGb"))
        if not display or vram is None:
            continue

        norm = normalize_gpu_name(display, vram)
        interconnect = "sxm" if ("SXM" in display.upper() or norm in {"H100_SXM", "H200"}) else "pcie"

        # Guard against RunPod stale/out-of-stock placeholder prices (e.g. $0.50 when stockStatus is None/""/"Out")
        lowest = item.get("lowestPrice") if isinstance(item.get("lowestPrice"), dict) else {}
        stock_status = str(lowest.get("stockStatus") or "").strip().lower()
        uninterruptable = _to_float(lowest.get("uninterruptablePrice"))
        in_stock = stock_status in {"high", "medium", "low"} and uninterruptable is not None and uninterruptable > 0.0
        if not in_stock:
            continue

        price_variants = [
            (
                "community_ondemand",
                _to_float(item.get("communityPrice")) if item.get("communityCloud") else None,
                "community",
                0.96,
            ),
            (
                "secure_ondemand",
                _to_float(item.get("securePrice")) if item.get("secureCloud") else None,
                "secure",
                0.995,
            ),
            (
                "community_spot",
                _to_float(item.get("communitySpotPrice")) if item.get("communityCloud") else None,
                "spot",
                0.92,
            ),
            (
                "secure_spot",
                _to_float(item.get("secureSpotPrice")) if item.get("secureCloud") else None,
                "spot",
                0.96,
            ),
        ]
        for suffix, price, tier, rel in price_variants:
            if price is None:
                continue
            offers.append(
                GPUOffer(
                    provider="runpod",
                    offer_id=f"{gpu_id}:{suffix}",
                    gpu_name=display,
                    gpu_normalized=norm,
                    num_gpus=1,
                    vram_gb_total=round(vram, 2),
                    usd_per_hour=round(price, 6),
                    reliability=rel,
                    verified=True,
                    spot_or_ondemand=tier,
                    region="global",
                    interconnect=interconnect,
                    captured_at_utc=captured_at,
                )
            )
    return offers


async def fetch_runpod_offers(client: httpx.AsyncClient) -> list[GPUOffer]:
    captured_at = utc_now_iso()
    data = await fetch_json_with_retry(
        client,
        "POST",
        RUNPOD_GRAPHQL_URL,
        json_body={"query": RUNPOD_GPU_QUERY},
        retries=1,
    )
    gpu_types = (data.get("data") or {}).get("gpuTypes") if isinstance(data, dict) else []
    if not isinstance(gpu_types, list):
        return []
    return parse_runpod_gpu_types([x for x in gpu_types if isinstance(x, dict)], captured_at)
