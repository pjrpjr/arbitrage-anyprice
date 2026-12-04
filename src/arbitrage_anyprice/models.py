"""Strongly-typed Pydantic v2 domain models for Arbitrage-AnyPrice."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class CurrencyType(str, Enum):
    USD = "USD"
    USDC = "USDC"
    MANA_PLAY = "MANA_PLAY"
    POINTS_PLAY = "POINTS_PLAY"


class AuditVerdict(str, Enum):
    VERIFIED = "VERIFIED"
    QUARANTINED = "QUARANTINED"
    ADVISORY_COMPUTE = "ADVISORY_COMPUTE"


class OrderBookLevel(BaseModel):
    price: float = Field(..., ge=0.0, le=1.0)
    size: float = Field(..., ge=0.0, description="Number of contracts ($1 payout each) at this price level")


class OrderBookSnapshot(BaseModel):
    venue: str
    market_id: str
    token_side: str = "YES"  # YES or NO
    bids: list[OrderBookLevel] = Field(default_factory=list)
    asks: list[OrderBookLevel] = Field(default_factory=list)
    captured_at_utc: str = Field(default_factory=utc_now_iso)

    @property
    def best_bid(self) -> float | None:
        if not self.bids:
            return None
        return max(level.price for level in self.bids if level.size > 0)

    @property
    def best_ask(self) -> float | None:
        if not self.asks:
            return None
        return min(level.price for level in self.asks if level.size > 0)

    @property
    def bid_depth_usd(self) -> float:
        return round(sum(level.price * level.size for level in self.bids), 4)

    @property
    def ask_depth_usd(self) -> float:
        return round(sum(level.price * level.size for level in self.asks), 4)


class PredictionMarket(BaseModel):
    venue: str
    market_id: str
    event_id: str = ""
    question: str
    rules_text: str = ""
    resolution_source: str = ""
    close_time_utc: str | None = None
    currency_type: CurrencyType = CurrencyType.USD
    yes_bid: float | None = None
    yes_ask: float | None = None
    no_bid: float | None = None
    no_ask: float | None = None
    mid_price: float | None = None
    volume_usd: float = 0.0
    liquidity_usd: float = 0.0
    status: str = "open"
    url: str = ""
    clob_token_ids: list[str] = Field(default_factory=list)
    fees_enabled: bool = False
    taker_fee_bps: float = 0.0
    is_multi_outcome_non_exclusive: bool = False
    exhaustive_partition: bool = False
    raw_json_sha256: str = ""
    captured_at_utc: str = Field(default_factory=utc_now_iso)


class LLMModelQuote(BaseModel):
    provider: str = "openrouter"
    model_id: str
    name: str
    prompt_usd_per_1m: float = Field(..., ge=0.0)
    completion_usd_per_1m: float = Field(..., ge=0.0)
    context_length: int = 0
    is_open_weight: bool = False
    canonical_family: str = ""
    param_billions_est: float | None = None
    min_vram_gb_fp16: float | None = None
    min_vram_gb_int4: float | None = None
    is_free_tier: bool = False
    captured_at_utc: str = Field(default_factory=utc_now_iso)


class GPUOffer(BaseModel):
    provider: str  # vastai, runpod, aws, azure
    offer_id: str
    gpu_name: str
    gpu_normalized: str = ""
    num_gpus: int = Field(default=1, ge=1)
    vram_gb_total: float = Field(..., gt=0.0)
    usd_per_hour: float = Field(..., gt=0.0)
    reliability: float = Field(default=0.99, ge=0.0, le=1.0)
    dlperf: float | None = None
    inet_down_mbps: float | None = None
    inet_up_mbps: float | None = None
    verified: bool = True
    spot_or_ondemand: str = "spot"  # spot, ondemand, community, secure
    region: str = ""
    interconnect: str = "pcie"  # pcie, nvlink, sxm
    captured_at_utc: str = Field(default_factory=utc_now_iso)


class MacroFXRate(BaseModel):
    source: str
    metric_type: str  # FX or RISK_FREE_RATE
    base_currency: str
    quote_currency: str
    rate: float
    as_of_date: str
    captured_at_utc: str = Field(default_factory=utc_now_iso)


class DigitalAssetQuote(BaseModel):
    venue: str
    symbol: str
    quote_currency: str
    bid: float | None = None
    ask: float | None = None
    last_price: float
    volume_24h_usd: float = 0.0
    captured_at_utc: str = Field(default_factory=utc_now_iso)


class RDAPDomainRecord(BaseModel):
    domain: str
    tld: str
    registrar: str = ""
    status: list[str] = Field(default_factory=list)
    registration_date_utc: str | None = None
    expiration_date_utc: str | None = None
    days_to_expiry: int | None = None
    rdap_url: str = ""
    captured_at_utc: str = Field(default_factory=utc_now_iso)


class ResolutionAuditResult(BaseModel):
    equivalent: bool
    verdict: AuditVerdict
    inverted_complement: bool = False
    reasons: list[str] = Field(default_factory=list)
    trap_codes: list[str] = Field(default_factory=list)
    extracted_meta_a: dict[str, Any] = Field(default_factory=dict)
    extracted_meta_b: dict[str, Any] = Field(default_factory=dict)
    cutoff_delta_hours: float | None = None


class SpreadEvaluation(BaseModel):
    arena: str
    opportunity_key: str
    title: str
    venue_a: str
    venue_b: str
    instrument_a: str
    instrument_b: str
    gross_edge_pct: float
    fee_drag_pct: float = 0.0
    slippage_drag_pct: float = 0.0
    carry_drag_pct: float = 0.0
    net_edge_pct: float
    annualized_net_yield_pct: float | None = None
    executable_notional_usd: float = 0.0
    audit_status: AuditVerdict = AuditVerdict.VERIFIED
    quarantine_reasons: list[str] = Field(default_factory=list)
    trap_category: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    captured_at_utc: str = Field(default_factory=utc_now_iso)


class PollRunSummary(BaseModel):
    run_id: str
    started_at_utc: str
    completed_at_utc: str
    status: str
    counts: dict[str, int] = Field(default_factory=dict)
    errors: dict[str, str] = Field(default_factory=dict)
    prev_sha256: str
    snapshot_sha256: str
