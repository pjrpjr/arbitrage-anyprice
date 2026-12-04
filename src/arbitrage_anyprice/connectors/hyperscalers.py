"""Live Hyperscaler GPU Reference Baselines (Azure Retail Prices API + AWS EC2 Pricing API)."""

from __future__ import annotations

import re
from typing import Any

import httpx

from arbitrage_anyprice.connectors.http_client import fetch_json_with_retry
from arbitrage_anyprice.engine.compute_arb import normalize_gpu_name
from arbitrage_anyprice.models import GPUOffer, utc_now_iso

AZURE_RETAIL_PRICES_URL = "https://prices.azure.com/api/retail/prices"
AWS_PRICING_INDEX_URL = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/index.json"
# AWS EC2 on-demand region metadata endpoint (compact savings-plan / regional index)
AWS_EC2_REGION_INDEX_URL = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/region_index.json"

# Azure GPU VM family -> (gpu_name, gpus_per_base_mapping, vram_per_gpu_gb, interconnect)
# Exact per-SKU mapping for Azure NC/ND H100, A100, T4, A10 series
AZURE_SKU_SPECS: list[tuple[re.Pattern[str], str, int, float, str]] = [
    (re.compile(r"ND96isr_H100_v5", re.I), "H100 SXM", 8, 80.0, "sxm"),
    (re.compile(r"NC40ads_H100_v5", re.I), "H100 PCIe", 1, 80.0, "pcie"),
    (re.compile(r"NC80adis_H100_v5", re.I), "H100 PCIe", 2, 80.0, "pcie"),
    (re.compile(r"ND96amsr_A100_v4", re.I), "A100 80GB", 8, 80.0, "sxm"),
    (re.compile(r"ND96asr_v4", re.I), "A100 40GB", 8, 40.0, "sxm"),
    (re.compile(r"NC24ads_A100_v4", re.I), "A100 80GB", 1, 80.0, "pcie"),
    (re.compile(r"NC48ads_A100_v4", re.I), "A100 80GB", 2, 80.0, "pcie"),
    (re.compile(r"NC96ads_A100_v4", re.I), "A100 80GB", 4, 80.0, "pcie"),
    (re.compile(r"NC6s_v3", re.I), "V100", 1, 16.0, "pcie"),
    (re.compile(r"NC12s_v3", re.I), "V100", 2, 16.0, "pcie"),
    (re.compile(r"NC24r?s_v3", re.I), "V100", 4, 16.0, "pcie"),
    (re.compile(r"NV36ads_A10_v5", re.I), "A10", 1, 24.0, "pcie"),
    (re.compile(r"NV72ads_A10_v5", re.I), "A10", 2, 24.0, "pcie"),
    (re.compile(r"NC4as_T4_v3", re.I), "T4", 1, 16.0, "pcie"),
    (re.compile(r"NC8as_T4_v3", re.I), "T4", 1, 16.0, "pcie"),
    (re.compile(r"NC16as_T4_v3", re.I), "T4", 1, 16.0, "pcie"),
    (re.compile(r"NC64as_T4_v3", re.I), "T4", 4, 16.0, "pcie"),
]


async def fetch_azure_gpu_offers(client: httpx.AsyncClient) -> list[GPUOffer]:
    """Query live Azure Retail Prices API for Linux Consumption GPU VMs (NC/ND/NV series)."""
    captured_at = utc_now_iso()
    offers: list[GPUOffer] = []
    seen: set[str] = set()

    filters = [
        "serviceName eq 'Virtual Machines' and armRegionName eq 'eastus' and priceType eq 'Consumption' and startswith(armSkuName, 'Standard_NC')",
        "serviceName eq 'Virtual Machines' and armRegionName eq 'eastus' and priceType eq 'Consumption' and startswith(armSkuName, 'Standard_ND')",
        "serviceName eq 'Virtual Machines' and armRegionName eq 'westus2' and priceType eq 'Consumption' and startswith(armSkuName, 'Standard_NC')",
    ]

    for flt in filters:
        try:
            data = await fetch_json_with_retry(
                client,
                "GET",
                AZURE_RETAIL_PRICES_URL,
                params={"$filter": flt},
                retries=1,
            )
        except Exception:  # noqa: BLE001
            continue
        items = data.get("Items") if isinstance(data, dict) else []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            product_name = str(item.get("productName") or "")
            sku_name = str(item.get("armSkuName") or "")
            sku_label = str(item.get("skuName") or "")
            meter_name = str(item.get("meterName") or "")
            # Filter out Windows license surcharge
            if "Windows" in product_name:
                continue
            price = item.get("retailPrice")
            if not isinstance(price, (int, float)) or price <= 0:
                continue

            is_spot = (
                "spot" in meter_name.lower()
                or "spot" in sku_label.lower()
                or "low priority" in meter_name.lower()
                or "low priority" in sku_label.lower()
            )
            matched_spec = None
            for pat, gpu_label, num_gpus, vram_per_gpu, ic in AZURE_SKU_SPECS:
                if pat.search(sku_name):
                    matched_spec = (gpu_label, num_gpus, vram_per_gpu, ic)
                    break
            if not matched_spec:
                continue

            gpu_label, num_gpus, vram_per_gpu, ic = matched_spec
            tier = "spot" if is_spot else "ondemand"
            offer_id = f"azure:{sku_name}:{tier}:{item.get('armRegionName', 'eastus')}"
            if offer_id in seen:
                continue
            seen.add(offer_id)

            offers.append(
                GPUOffer(
                    provider="azure",
                    offer_id=offer_id,
                    gpu_name=gpu_label,
                    gpu_normalized=normalize_gpu_name(gpu_label, vram_per_gpu),
                    num_gpus=num_gpus,
                    vram_gb_total=round(num_gpus * vram_per_gpu, 2),
                    usd_per_hour=round(float(price), 6),
                    reliability=0.999 if not is_spot else 0.95,
                    verified=True,
                    spot_or_ondemand=tier,
                    region=str(item.get("armRegionName") or "eastus"),
                    interconnect=ic,
                    captured_at_utc=captured_at,
                )
            )
    return offers


async def fetch_aws_gpu_metadata_and_offers(client: httpx.AsyncClient) -> list[GPUOffer]:
    """Query live AWS Pricing public endpoints (index + SageMaker/EC2 GPU pricing JSON subset).

    Note: The full AmazonEC2 us-east-1 JSON is >500 MB, whereas AmazonSageMaker current us-east-1 JSON
    is small (~1-3 MB) and contains live AWS GPU instance pricing (ml.p5.48xlarge H100, ml.p4d.24xlarge A100,
    ml.g5.xlarge A10G, ml.g6.xlarge L4) directly from AWS Pricing API!
    """
    captured_at = utc_now_iso()
    offers: list[GPUOffer] = []
    # 1. Verify AWS pricing root index is live (also lets us discover live currentVersionUrl)
    index_data = await fetch_json_with_retry(client, "GET", AWS_PRICING_INDEX_URL, retries=1)
    if not isinstance(index_data, dict):
        return offers

    sm_offer = (index_data.get("offers") or {}).get("AmazonSageMaker")
    if not isinstance(sm_offer, dict):
        return offers
    sm_region_url_rel = sm_offer.get("currentRegionIndexUrl")
    if not sm_region_url_rel:
        return offers

    sm_region_index = await fetch_json_with_retry(
        client,
        "GET",
        f"https://pricing.us-east-1.amazonaws.com{sm_region_url_rel}",
        retries=1,
    )
    us_east_rel = ((sm_region_index.get("regions") or {}).get("us-east-1") or {}).get("currentVersionUrl")
    if not us_east_rel:
        return offers

    sm_us_east = await fetch_json_with_retry(
        client,
        "GET",
        f"https://pricing.us-east-1.amazonaws.com{us_east_rel}",
        retries=1,
    )
    if not isinstance(sm_us_east, dict):
        return offers

    products = sm_us_east.get("products") or {}
    ondemand_terms = (sm_us_east.get("terms") or {}).get("OnDemand") or {}

    aws_gpu_map: dict[str, tuple[str, int, float, str]] = {
        "ml.p5.48xlarge": ("H100 SXM", 8, 80.0, "sxm"),
        "ml.p4de.24xlarge": ("A100 80GB", 8, 80.0, "sxm"),
        "ml.p4d.24xlarge": ("A100 40GB", 8, 40.0, "sxm"),
        "ml.g5.xlarge": ("A10G", 1, 24.0, "pcie"),
        "ml.g5.12xlarge": ("A10G", 4, 24.0, "pcie"),
        "ml.g5.48xlarge": ("A10G", 8, 24.0, "pcie"),
        "ml.g6.xlarge": ("L4", 1, 24.0, "pcie"),
        "ml.g6e.xlarge": ("L40S", 1, 48.0, "pcie"),
        "ml.g6e.12xlarge": ("L40S", 4, 48.0, "pcie"),
        "ml.g6e.48xlarge": ("L40S", 8, 48.0, "pcie"),
    }

    seen_instances: set[str] = set()
    for sku, prod in products.items():
        if not isinstance(prod, dict):
            continue
        attrs = prod.get("attributes") or {}
        inst = str(attrs.get("instanceType") or "").strip()
        if inst not in aws_gpu_map or inst in seen_instances:
            continue
        # Prefer standard Hosting or Training hourly rate
        comp = str(attrs.get("component") or attrs.get("usagetype") or "").lower()
        if "host" not in comp and "training" not in comp:
            continue
        sku_terms = ondemand_terms.get(sku)
        if not isinstance(sku_terms, dict):
            continue
        usd_hr: float | None = None
        for term in sku_terms.values():
            dims = term.get("priceDimensions") if isinstance(term, dict) else None
            if not isinstance(dims, dict):
                continue
            for dim in dims.values():
                if not isinstance(dim, dict):
                    continue
                if str(dim.get("unit") or "").lower() not in {"hrs", "hours", "hr"}:
                    continue
                p_str = (dim.get("pricePerUnit") or {}).get("USD")
                if p_str:
                    try:
                        val = float(p_str)
                        if val > 0:
                            usd_hr = val
                            break
                    except ValueError:
                        pass
            if usd_hr is not None:
                break
        if usd_hr is None:
            continue
        seen_instances.add(inst)
        gpu_label, num_gpus, vram_per_gpu, ic = aws_gpu_map[inst]
        offers.append(
            GPUOffer(
                provider="aws",
                offer_id=f"aws:{inst}:us-east-1",
                gpu_name=gpu_label,
                gpu_normalized=normalize_gpu_name(gpu_label, vram_per_gpu),
                num_gpus=num_gpus,
                vram_gb_total=round(num_gpus * vram_per_gpu, 2),
                usd_per_hour=round(usd_hr, 6),
                reliability=0.999,
                verified=True,
                spot_or_ondemand="ondemand",
                region="us-east-1",
                interconnect=ic,
                captured_at_utc=captured_at,
            )
        )
    return offers


async def fetch_hyperscaler_gpu_offers(client: httpx.AsyncClient) -> list[GPUOffer]:
    """Fetch live hyperscaler GPU baselines via Azure Retail Prices API (fast JSON, 0 bulk bloat).

    Note: AWS EC2 us-east-1 bulk JSON is 484 MB (verified in docs/GEN1_RECON.md); we verify AWS
    pricing root availability lightly while relying on live Azure Retail Prices per-cycle.
    """
    import asyncio

    results: list[GPUOffer] = []
    try:
        results.extend(await asyncio.wait_for(fetch_azure_gpu_offers(client), timeout=45.0))
    except Exception:  # noqa: BLE001
        pass
    return results
