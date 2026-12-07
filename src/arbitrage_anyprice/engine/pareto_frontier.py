"""Read-Only Public Pricing Pareto-Frontier Detector & Staleness/Malformed Feed Guard.

Computes exact, deterministic multi-objective Pareto frontiers over read-only public pricing feeds:
  1. OpenRouter public `/api/v1/models` (blended $/1M tokens vs context window, plus open-weight
     cost vs context vs parameter scale)
  2. Fraunhofer Energy-Charts public European day-ahead electricity spot prices (mean EUR/MWh vs
     off-peak floor EUR/MWh vs intraday volatility EUR/MWh across bidding zones)

Anti-phantom & fail-closed invariants:
  - Every live feed carries a verified 64-hex SHA-256 raw-body & canonical-JSON receipt.
  - Stale receipts, future-skewed clocks, stale individual quotes, missing/invalid SHA-256 hashes,
    deprecated/malformed payloads, and excessive cross-feed clock skew fail closed to QUARANTINED.
  - Promotional `:free` / $0 / negative-sentinel (-1) OpenRouter endpoints and non-finite (NaN/Inf)
    metrics are strictly quarantined and can NEVER falsely dominate the paid pricing frontier.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from arbitrage_anyprice.connectors.http_client import is_valid_sha256_hex, raw_json_sha256
from arbitrage_anyprice.engine.compute_arb import blended_api_usd_per_1m
from arbitrage_anyprice.models import (
    AuditVerdict,
    EnergyZoneQuote,
    FeedGuardStatus,
    LLMModelQuote,
    LiveFeedReceipt,
    utc_now_iso,
)

DOMINANCE_EPS = 1e-12


class ParetoObjectiveSpec(BaseModel):
    name: str
    direction: Literal["min", "max"]


class ParetoCandidate(BaseModel):
    item_id: str
    label: str
    objectives: dict[str, float]
    metadata: dict[str, Any] = Field(default_factory=dict)


class ParetoFrontierPoint(BaseModel):
    item_id: str
    label: str
    objectives: dict[str, float]
    metadata: dict[str, Any] = Field(default_factory=dict)


class DominatedPoint(BaseModel):
    item_id: str
    label: str
    objectives: dict[str, float]
    dominated_by: str
    cost_premium_pct: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class QuarantinedPoint(BaseModel):
    item_id: str
    label: str
    reason_code: str
    reason: str


class ArenaParetoResult(BaseModel):
    arena: str
    verdict: AuditVerdict
    guard_status: FeedGuardStatus
    objectives: list[ParetoObjectiveSpec]
    input_count: int = Field(default=0, ge=0)
    eligible_count: int = Field(default=0, ge=0)
    frontier: list[ParetoFrontierPoint] = Field(default_factory=list)
    dominated_count: int = Field(default=0, ge=0)
    top_dominated: list[DominatedPoint] = Field(default_factory=list)
    quarantined: list[QuarantinedPoint] = Field(default_factory=list)
    guard_reasons: list[str] = Field(default_factory=list)
    receipt_sha256s: list[str] = Field(default_factory=list)
    frontier_sha256: str = ""


class ParetoFrontierReport(BaseModel):
    verdict: AuditVerdict
    evaluated_at_utc: str
    combined_receipts_sha256: str
    frontier_sha256: str
    cross_feed_skew_seconds: float | None = None
    feed_receipts: list[LiveFeedReceipt] = Field(default_factory=list)
    openrouter_frontier: ArenaParetoResult
    openrouter_open_weight_frontier: ArenaParetoResult
    energy_charts_frontier: ArenaParetoResult
    guard_violations: list[str] = Field(default_factory=list)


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


def validate_feed_receipt(
    receipt: LiveFeedReceipt | None,
    *,
    now_utc: datetime,
    max_feed_age_seconds: int = 900,
    max_future_skew_seconds: int = 60,
    max_as_of_age_seconds: int | None = None,
) -> tuple[bool, FeedGuardStatus, list[str]]:
    """Fail-closed integrity and freshness validation for a LiveFeedReceipt."""
    if receipt is None:
        return False, FeedGuardStatus.MALFORMED_FEED, ["Missing LiveFeedReceipt; unreceipted feeds are rejected fail-closed."]

    if receipt.guard_status != FeedGuardStatus.VERIFIED or receipt.stale or receipt.malformed:
        status = receipt.guard_status
        if status == FeedGuardStatus.VERIFIED:
            status = FeedGuardStatus.MALFORMED_FEED if receipt.malformed else FeedGuardStatus.STALE_FEED
        reasons = list(receipt.guard_reasons) or [
            f"Feed '{receipt.feed_name}' marked {status.value} (stale={receipt.stale}, malformed={receipt.malformed})."
        ]
        return False, status, reasons

    if not is_valid_sha256_hex(receipt.raw_body_sha256):
        return (
            False,
            FeedGuardStatus.MALFORMED_FEED,
            [f"Feed '{receipt.feed_name}' has invalid or missing raw_body_sha256: {receipt.raw_body_sha256!r}."],
        )

    if not is_valid_sha256_hex(receipt.canonical_json_sha256):
        return (
            False,
            FeedGuardStatus.MALFORMED_FEED,
            [f"Feed '{receipt.feed_name}' has invalid or missing canonical_json_sha256."],
        )

    if receipt.raw_bytes_len <= 0:
        return (
            False,
            FeedGuardStatus.MALFORMED_FEED,
            [f"Feed '{receipt.feed_name}' has empty raw_bytes_len={receipt.raw_bytes_len}."],
        )

    fetched_dt = _parse_iso_utc(receipt.fetched_at_utc)
    if fetched_dt is None:
        return (
            False,
            FeedGuardStatus.MALFORMED_FEED,
            [f"Feed '{receipt.feed_name}' has unparseable fetched_at_utc: {receipt.fetched_at_utc!r}."],
        )

    age_s = (now_utc - fetched_dt).total_seconds()
    if age_s < -float(max_future_skew_seconds):
        return (
            False,
            FeedGuardStatus.FUTURE_CLOCK_SKEW,
            [
                f"Feed '{receipt.feed_name}' fetched_at_utc is {abs(age_s):.1f}s in the future "
                f"(limit={max_future_skew_seconds}s)."
            ],
        )
    if age_s > float(max_feed_age_seconds):
        return (
            False,
            FeedGuardStatus.STALE_FEED,
            [f"Feed '{receipt.feed_name}' receipt age {age_s:.1f}s exceeds max_feed_age_seconds={max_feed_age_seconds}s."],
        )

    if receipt.feed_as_of_utc is not None:
        as_of_dt = _parse_iso_utc(receipt.feed_as_of_utc)
        if as_of_dt is None:
            return (
                False,
                FeedGuardStatus.MALFORMED_FEED,
                [f"Feed '{receipt.feed_name}' has unparseable feed_as_of_utc: {receipt.feed_as_of_utc!r}."],
            )
        as_of_limit = max_as_of_age_seconds if max_as_of_age_seconds is not None else max_feed_age_seconds
        as_of_age = (now_utc - as_of_dt).total_seconds()
        if as_of_age > float(as_of_limit):
            return (
                False,
                FeedGuardStatus.STALE_FEED,
                [
                    f"Feed '{receipt.feed_name}' data timestamp ({receipt.feed_as_of_utc}) is stale by "
                    f"{as_of_age:.1f}s (limit={as_of_limit}s)."
                ],
            )

    return True, FeedGuardStatus.VERIFIED, []


def _strictly_dominates(
    a: dict[str, float],
    b: dict[str, float],
    objectives: list[ParetoObjectiveSpec],
) -> bool:
    """Return True iff objective vector a Pareto-dominates b (>= on all axes, > on at least one)."""
    strictly_better = False
    for spec in objectives:
        va = a[spec.name]
        vb = b[spec.name]
        if spec.direction == "min":
            if va > vb + DOMINANCE_EPS:
                return False
            if va < vb - DOMINANCE_EPS:
                strictly_better = True
        else:
            if va < vb - DOMINANCE_EPS:
                return False
            if va > vb + DOMINANCE_EPS:
                strictly_better = True
    return strictly_better


def compute_pareto_frontier(
    candidates: list[ParetoCandidate],
    objectives: list[ParetoObjectiveSpec],
    *,
    primary_cost_key: str | None = None,
    top_dominated_limit: int = 20,
) -> tuple[list[ParetoFrontierPoint], list[DominatedPoint], list[QuarantinedPoint]]:
    """Compute the exact non-dominated Pareto frontier with deterministic ordering and NaN/Inf quarantine."""
    if not objectives:
        raise ValueError("objectives must contain at least one ParetoObjectiveSpec.")

    valid: list[ParetoCandidate] = []
    quarantined: list[QuarantinedPoint] = []
    seen_ids: set[str] = set()

    for cand in candidates:
        if cand.item_id in seen_ids:
            quarantined.append(
                QuarantinedPoint(
                    item_id=cand.item_id,
                    label=cand.label,
                    reason_code="DUPLICATE_ITEM_ID",
                    reason=f"Duplicate candidate item_id '{cand.item_id}' quarantined.",
                )
            )
            continue

        bad_axes = [
            spec.name
            for spec in objectives
            if spec.name not in cand.objectives
            or not isinstance(cand.objectives[spec.name], (int, float))
            or isinstance(cand.objectives[spec.name], bool)
            or not math.isfinite(float(cand.objectives[spec.name]))
        ]
        if bad_axes:
            quarantined.append(
                QuarantinedPoint(
                    item_id=cand.item_id,
                    label=cand.label,
                    reason_code="NON_FINITE_OBJECTIVE",
                    reason=f"Missing or non-finite objective(s): {bad_axes}.",
                )
            )
            continue

        seen_ids.add(cand.item_id)
        valid.append(cand)

    if not valid:
        return [], [], quarantined

    frontier_cands: list[ParetoCandidate] = []
    dominated_raw: list[tuple[ParetoCandidate, list[ParetoCandidate]]] = []

    for i, cand in enumerate(valid):
        dominators = [
            other
            for j, other in enumerate(valid)
            if i != j and _strictly_dominates(other.objectives, cand.objectives, objectives)
        ]
        if not dominators:
            frontier_cands.append(cand)
        else:
            dominated_raw.append((cand, dominators))

    # Deterministic frontier ordering: primary objective first, then secondary objectives, then item_id
    def _sort_key(c: ParetoCandidate) -> tuple[Any, ...]:
        parts: list[Any] = []
        for spec in objectives:
            val = float(c.objectives[spec.name])
            parts.append(val if spec.direction == "min" else -val)
        parts.append(c.item_id)
        return tuple(parts)

    frontier_cands.sort(key=_sort_key)
    frontier_ids = {c.item_id for c in frontier_cands}

    frontier_points = [
        ParetoFrontierPoint(
            item_id=c.item_id,
            label=c.label,
            objectives={k: round(float(v), 6) for k, v in c.objectives.items()},
            metadata=c.metadata,
        )
        for c in frontier_cands
    ]

    dominated_points: list[DominatedPoint] = []
    for cand, dominators in dominated_raw:
        # Prefer a dominator that lies on the Pareto frontier itself
        frontier_doms = [d for d in dominators if d.item_id in frontier_ids]
        pool = frontier_doms or dominators
        best_dom = min(pool, key=_sort_key)

        premium_pct: float | None = None
        if primary_cost_key and primary_cost_key in cand.objectives and primary_cost_key in best_dom.objectives:
            dom_cost = float(best_dom.objectives[primary_cost_key])
            cand_cost = float(cand.objectives[primary_cost_key])
            if dom_cost > 0.0 and math.isfinite(dom_cost) and math.isfinite(cand_cost):
                premium_pct = round(((cand_cost - dom_cost) / dom_cost) * 100.0, 2)

        dominated_points.append(
            DominatedPoint(
                item_id=cand.item_id,
                label=cand.label,
                objectives={k: round(float(v), 6) for k, v in cand.objectives.items()},
                dominated_by=best_dom.item_id,
                cost_premium_pct=premium_pct,
                metadata=cand.metadata,
            )
        )

    dominated_points.sort(
        key=lambda d: (
            -(d.cost_premium_pct if d.cost_premium_pct is not None else -1.0),
            d.item_id,
        )
    )
    if top_dominated_limit >= 0:
        dominated_points = dominated_points[:top_dominated_limit]

    return frontier_points, dominated_points, quarantined


def compute_combined_receipts_sha256(receipts: list[LiveFeedReceipt]) -> str:
    """Deterministic SHA-256 commitment over all feed receipts."""
    canonical = sorted(
        (
            {
                "feed_name": r.feed_name,
                "source_url": r.source_url,
                "http_status": r.http_status,
                "raw_bytes_len": r.raw_bytes_len,
                "raw_body_sha256": r.raw_body_sha256,
                "canonical_json_sha256": r.canonical_json_sha256,
                "fetched_at_utc": r.fetched_at_utc,
                "guard_status": r.guard_status.value,
            }
            for r in receipts
        ),
        key=lambda x: (x["feed_name"], x["fetched_at_utc"], x["raw_body_sha256"]),
    )
    return raw_json_sha256({"feed_receipts": canonical})


def _compute_arena_frontier_sha256(result: ArenaParetoResult) -> str:
    payload = {
        "arena": result.arena,
        "verdict": result.verdict.value,
        "guard_status": result.guard_status.value,
        "receipt_sha256s": sorted(result.receipt_sha256s),
        "frontier": [
            {"item_id": p.item_id, "objectives": p.objectives}
            for p in result.frontier
        ],
    }
    return raw_json_sha256(payload)


def detect_openrouter_pareto_frontier(
    models: list[LLMModelQuote],
    *,
    receipt: LiveFeedReceipt | None,
    open_weight_only: bool = False,
    prompt_to_completion_ratio: float = 3.0,
    max_feed_age_seconds: int = 900,
    max_future_skew_seconds: int = 60,
    now_utc: datetime | None = None,
    top_dominated_limit: int = 15,
) -> ArenaParetoResult:
    """Detect the Pareto frontier over public OpenRouter LLM pricing with fail-closed guards.

    Objectives:
      - All paid models: minimize blended_usd_per_1m (3:1 prompt:completion), maximize context_length
      - Open-weight cohort: minimize blended_usd_per_1m, maximize context_length, maximize param_billions_est
    """
    now = now_utc or datetime.now(timezone.utc)
    arena = "openrouter_open_weight_cost_vs_capacity" if open_weight_only else "openrouter_llm_cost_vs_context"
    objectives = [
        ParetoObjectiveSpec(name="blended_usd_per_1m", direction="min"),
        ParetoObjectiveSpec(name="context_length", direction="max"),
    ]
    if open_weight_only:
        objectives.append(ParetoObjectiveSpec(name="param_billions_est", direction="max"))

    if not math.isfinite(prompt_to_completion_ratio) or prompt_to_completion_ratio <= 0.0:
        res = ArenaParetoResult(
            arena=arena,
            verdict=AuditVerdict.QUARANTINED,
            guard_status=FeedGuardStatus.MALFORMED_FEED,
            objectives=objectives,
            input_count=len(models),
            guard_reasons=[f"Invalid prompt_to_completion_ratio={prompt_to_completion_ratio!r}."],
            receipt_sha256s=[receipt.raw_body_sha256] if receipt and receipt.raw_body_sha256 else [],
        )
        return res.model_copy(update={"frontier_sha256": _compute_arena_frontier_sha256(res)})

    ok_receipt, guard_status, guard_reasons = validate_feed_receipt(
        receipt,
        now_utc=now,
        max_feed_age_seconds=max_feed_age_seconds,
        max_future_skew_seconds=max_future_skew_seconds,
    )
    receipt_hashes = [receipt.raw_body_sha256] if receipt and receipt.raw_body_sha256 else []

    if not ok_receipt:
        res = ArenaParetoResult(
            arena=arena,
            verdict=AuditVerdict.QUARANTINED,
            guard_status=guard_status,
            objectives=objectives,
            input_count=len(models),
            guard_reasons=guard_reasons,
            receipt_sha256s=receipt_hashes,
        )
        return res.model_copy(update={"frontier_sha256": _compute_arena_frontier_sha256(res)})

    candidates: list[ParetoCandidate] = []
    quarantined: list[QuarantinedPoint] = []
    stale_quote_count = 0

    for m in models:
        # Per-quote staleness check
        q_dt = _parse_iso_utc(m.captured_at_utc)
        if q_dt is None:
            quarantined.append(
                QuarantinedPoint(
                    item_id=m.model_id,
                    label=m.name,
                    reason_code="MALFORMED_TIMESTAMP",
                    reason=f"Unparseable captured_at_utc={m.captured_at_utc!r}.",
                )
            )
            continue
        q_age = (now - q_dt).total_seconds()
        if q_age > float(max_feed_age_seconds):
            stale_quote_count += 1
            quarantined.append(
                QuarantinedPoint(
                    item_id=m.model_id,
                    label=m.name,
                    reason_code="STALE_QUOTE",
                    reason=f"Quote age {q_age:.1f}s exceeds max_feed_age_seconds={max_feed_age_seconds}s.",
                )
            )
            continue
        if q_age < -float(max_future_skew_seconds):
            stale_quote_count += 1
            quarantined.append(
                QuarantinedPoint(
                    item_id=m.model_id,
                    label=m.name,
                    reason_code="FUTURE_CLOCK_SKEW",
                    reason=f"Quote timestamp is {abs(q_age):.1f}s in the future.",
                )
            )
            continue

        # Anti-phantom filters: exclude :free / $0 / dynamic-router sentinels from paid Pareto frontier
        blended = blended_api_usd_per_1m(m, prompt_to_completion_ratio=prompt_to_completion_ratio)
        if m.is_free_tier or m.model_id.endswith(":free") or not math.isfinite(blended) or blended <= 0.0:
            quarantined.append(
                QuarantinedPoint(
                    item_id=m.model_id,
                    label=m.name,
                    reason_code="FREE_OR_INVALID_PRICING",
                    reason=f"Excluded free/zero/dynamic/non-finite pricing (blended=${blended}).",
                )
            )
            continue

        if m.context_length <= 0:
            quarantined.append(
                QuarantinedPoint(
                    item_id=m.model_id,
                    label=m.name,
                    reason_code="INVALID_CONTEXT_LENGTH",
                    reason=f"context_length={m.context_length} must be > 0.",
                )
            )
            continue

        if open_weight_only:
            if not m.is_open_weight:
                continue
            if m.param_billions_est is None or not math.isfinite(m.param_billions_est) or m.param_billions_est <= 0.0:
                quarantined.append(
                    QuarantinedPoint(
                        item_id=m.model_id,
                        label=m.name,
                        reason_code="UNKNOWN_MODEL_PARAMS",
                        reason="Open-weight model lacks positive finite param_billions_est.",
                    )
                )
                continue

        obj_vec: dict[str, float] = {
            "blended_usd_per_1m": round(blended, 6),
            "context_length": float(m.context_length),
        }
        if open_weight_only and m.param_billions_est is not None:
            obj_vec["param_billions_est"] = round(float(m.param_billions_est), 3)

        candidates.append(
            ParetoCandidate(
                item_id=m.model_id,
                label=m.name,
                objectives=obj_vec,
                metadata={
                    "provider": m.provider,
                    "prompt_usd_per_1m": m.prompt_usd_per_1m,
                    "completion_usd_per_1m": m.completion_usd_per_1m,
                    "is_open_weight": m.is_open_weight,
                    "canonical_family": m.canonical_family,
                    "param_billions_est": m.param_billions_est,
                },
            )
        )

    if not candidates:
        status = FeedGuardStatus.STALE_FEED if stale_quote_count > 0 else FeedGuardStatus.MALFORMED_FEED
        reason = (
            f"All {stale_quote_count} OpenRouter quotes failed freshness checks."
            if stale_quote_count > 0
            else "No eligible paid OpenRouter models remained after anti-phantom filtering."
        )
        res = ArenaParetoResult(
            arena=arena,
            verdict=AuditVerdict.QUARANTINED,
            guard_status=status,
            objectives=objectives,
            input_count=len(models),
            eligible_count=0,
            quarantined=quarantined,
            guard_reasons=[reason],
            receipt_sha256s=receipt_hashes,
        )
        return res.model_copy(update={"frontier_sha256": _compute_arena_frontier_sha256(res)})

    frontier, top_dom, extra_quarantined = compute_pareto_frontier(
        candidates,
        objectives,
        primary_cost_key="blended_usd_per_1m",
        top_dominated_limit=top_dominated_limit,
    )
    all_quarantined = [*quarantined, *extra_quarantined]
    eligible_count = len(candidates) - len(extra_quarantined)
    dominated_count = max(0, eligible_count - len(frontier))

    res = ArenaParetoResult(
        arena=arena,
        verdict=AuditVerdict.VERIFIED if frontier else AuditVerdict.QUARANTINED,
        guard_status=FeedGuardStatus.VERIFIED if frontier else FeedGuardStatus.MALFORMED_FEED,
        objectives=objectives,
        input_count=len(models),
        eligible_count=eligible_count,
        frontier=frontier,
        dominated_count=dominated_count,
        top_dominated=top_dom,
        quarantined=all_quarantined,
        guard_reasons=[],
        receipt_sha256s=receipt_hashes,
    )
    return res.model_copy(update={"frontier_sha256": _compute_arena_frontier_sha256(res)})


def detect_energy_charts_pareto_frontier(
    zone_quotes: list[EnergyZoneQuote],
    *,
    receipts: list[LiveFeedReceipt],
    max_feed_age_seconds: int = 900,
    max_schedule_staleness_seconds: int = 7200,
    max_future_skew_seconds: int = 60,
    min_verified_zones: int = 1,
    pue_multiplier: float = 1.25,
    now_utc: datetime | None = None,
) -> ArenaParetoResult:
    """Detect the Pareto frontier across Fraunhofer Energy-Charts European electricity bidding zones.

    Objectives (for flexible AI datacenter / compute batch placement):
      - Minimize mean_price_eur_per_mwh (24/7 baseload cost)
      - Minimize min_price_eur_per_mwh (cheapest interruptible off-peak batch floor)
      - Minimize std_price_eur_per_mwh (intraday price stability / volatility risk)

    Fail-closed guards:
      - Every zone quote MUST match a verified LiveFeedReceipt with valid SHA-256 digests.
      - Any zone with a stale, malformed, deprecated, or unreceipted feed is quarantined.
      - If fewer than `min_verified_zones` pass all guards, the arena fails closed to QUARANTINED.
    """
    now = now_utc or datetime.now(timezone.utc)
    arena = "energy_charts_day_ahead_zones"
    objectives = [
        ParetoObjectiveSpec(name="mean_price_eur_per_mwh", direction="min"),
        ParetoObjectiveSpec(name="min_price_eur_per_mwh", direction="min"),
        ParetoObjectiveSpec(name="std_price_eur_per_mwh", direction="min"),
    ]

    receipt_by_zone: dict[str, LiveFeedReceipt] = {}
    for rec in receipts:
        if rec.feed_name.startswith("energy_charts:"):
            bzn = rec.feed_name.split(":", 1)[1].strip().upper()
            receipt_by_zone[bzn] = rec

    receipt_hashes = [r.raw_body_sha256 for r in receipts if r.raw_body_sha256]
    quarantined: list[QuarantinedPoint] = []
    guard_reasons: list[str] = []
    failure_statuses: list[FeedGuardStatus] = []

    # Record failed receipts that produced no quote (e.g. HTTP 429, malformed JSON, stale schedule)
    quote_zones = {q.bidding_zone.strip().upper() for q in zone_quotes}
    for bzn, rec in sorted(receipt_by_zone.items()):
        ok_r, st_r, reasons_r = validate_feed_receipt(
            rec,
            now_utc=now,
            max_feed_age_seconds=max_feed_age_seconds,
            max_future_skew_seconds=max_future_skew_seconds,
            max_as_of_age_seconds=max_schedule_staleness_seconds,
        )
        if not ok_r and bzn not in quote_zones:
            failure_statuses.append(st_r)
            guard_reasons.extend(reasons_r)
            quarantined.append(
                QuarantinedPoint(
                    item_id=bzn,
                    label=f"Energy-Charts {bzn}",
                    reason_code=st_r.value,
                    reason="; ".join(reasons_r),
                )
            )

    candidates: list[ParetoCandidate] = []
    for q in zone_quotes:
        bzn = q.bidding_zone.strip().upper()
        rec = receipt_by_zone.get(bzn)
        ok_r, st_r, reasons_r = validate_feed_receipt(
            rec,
            now_utc=now,
            max_feed_age_seconds=max_feed_age_seconds,
            max_future_skew_seconds=max_future_skew_seconds,
            max_as_of_age_seconds=max_schedule_staleness_seconds,
        )
        if not ok_r:
            failure_statuses.append(st_r)
            guard_reasons.extend(reasons_r)
            quarantined.append(
                QuarantinedPoint(
                    item_id=bzn,
                    label=f"Energy-Charts {bzn}",
                    reason_code=st_r.value,
                    reason="; ".join(reasons_r),
                )
            )
            continue

        if q.deprecated:
            failure_statuses.append(FeedGuardStatus.MALFORMED_FEED)
            msg = f"Bidding zone {bzn} marked deprecated=True."
            guard_reasons.append(msg)
            quarantined.append(
                QuarantinedPoint(
                    item_id=bzn,
                    label=f"Energy-Charts {bzn}",
                    reason_code="DEPRECATED_FEED",
                    reason=msg,
                )
            )
            continue

        assert rec is not None
        if q.raw_body_sha256 and q.raw_body_sha256 != rec.raw_body_sha256:
            failure_statuses.append(FeedGuardStatus.MALFORMED_FEED)
            msg = f"Bidding zone {bzn} quote raw_body_sha256 does not match receipt SHA-256."
            guard_reasons.append(msg)
            quarantined.append(
                QuarantinedPoint(
                    item_id=bzn,
                    label=f"Energy-Charts {bzn}",
                    reason_code="RECEIPT_HASH_MISMATCH",
                    reason=msg,
                )
            )
            continue

        q_dt = _parse_iso_utc(q.captured_at_utc)
        if q_dt is None:
            failure_statuses.append(FeedGuardStatus.MALFORMED_FEED)
            msg = f"Bidding zone {bzn} quote has invalid captured_at_utc={q.captured_at_utc!r}."
            guard_reasons.append(msg)
            quarantined.append(
                QuarantinedPoint(
                    item_id=bzn,
                    label=f"Energy-Charts {bzn}",
                    reason_code="MALFORMED_TIMESTAMP",
                    reason=msg,
                )
            )
            continue
        q_age = (now - q_dt).total_seconds()
        if q_age > float(max_feed_age_seconds):
            failure_statuses.append(FeedGuardStatus.STALE_FEED)
            msg = f"Bidding zone {bzn} quote captured_at_utc={q.captured_at_utc!r} is stale ({q_age:.1f}s > {max_feed_age_seconds}s)."
            guard_reasons.append(msg)
            quarantined.append(
                QuarantinedPoint(
                    item_id=bzn,
                    label=f"Energy-Charts {bzn}",
                    reason_code="STALE_QUOTE",
                    reason=msg,
                )
            )
            continue
        if q_age < -float(max_future_skew_seconds):
            failure_statuses.append(FeedGuardStatus.FUTURE_CLOCK_SKEW)
            msg = f"Bidding zone {bzn} quote captured_at_utc={q.captured_at_utc!r} is {abs(q_age):.1f}s in the future."
            guard_reasons.append(msg)
            quarantined.append(
                QuarantinedPoint(
                    item_id=bzn,
                    label=f"Energy-Charts {bzn}",
                    reason_code="FUTURE_CLOCK_SKEW",
                    reason=msg,
                )
            )
            continue

        win_end_dt = _parse_iso_utc(q.window_end_utc)
        if win_end_dt is None:
            failure_statuses.append(FeedGuardStatus.MALFORMED_FEED)
            msg = f"Bidding zone {bzn} quote has invalid window_end_utc={q.window_end_utc!r}."
            guard_reasons.append(msg)
            quarantined.append(
                QuarantinedPoint(
                    item_id=bzn,
                    label=f"Energy-Charts {bzn}",
                    reason_code="MALFORMED_TIMESTAMP",
                    reason=msg,
                )
            )
            continue
        sched_expiry_age = (now - win_end_dt).total_seconds() - float(q.resolution_minutes * 60)
        if sched_expiry_age > float(max_schedule_staleness_seconds):
            failure_statuses.append(FeedGuardStatus.STALE_FEED)
            msg = (
                f"Bidding zone {bzn} schedule window_end_utc={q.window_end_utc} expired "
                f"{sched_expiry_age:.1f}s ago (limit={max_schedule_staleness_seconds}s)."
            )
            guard_reasons.append(msg)
            quarantined.append(
                QuarantinedPoint(
                    item_id=bzn,
                    label=f"Energy-Charts {bzn}",
                    reason_code="STALE_SCHEDULE",
                    reason=msg,
                )
            )
            continue

        pue_mean_eur_kwh = round((q.mean_price_eur_per_mwh / 1000.0) * pue_multiplier, 6)
        pue_offpeak_eur_kwh = round((q.min_price_eur_per_mwh / 1000.0) * pue_multiplier, 6)
        candidates.append(
            ParetoCandidate(
                item_id=bzn,
                label=f"Energy-Charts {bzn} ({q.unit})",
                objectives={
                    "mean_price_eur_per_mwh": q.mean_price_eur_per_mwh,
                    "min_price_eur_per_mwh": q.min_price_eur_per_mwh,
                    "std_price_eur_per_mwh": q.std_price_eur_per_mwh,
                },
                metadata={
                    "bidding_zone": bzn,
                    "unit": q.unit,
                    "slot_count": q.slot_count,
                    "resolution_minutes": q.resolution_minutes,
                    "current_slot_utc": q.current_slot_utc,
                    "current_price_eur_per_mwh": q.current_price_eur_per_mwh,
                    "max_price_eur_per_mwh": q.max_price_eur_per_mwh,
                    "peak_to_offpeak_spread_eur_per_mwh": q.peak_to_offpeak_spread_eur_per_mwh,
                    "offpeak_window_utc": q.offpeak_window_utc,
                    "peak_window_utc": q.peak_window_utc,
                    "pue_adjusted_mean_eur_per_kwh": pue_mean_eur_kwh,
                    "pue_adjusted_offpeak_eur_per_kwh": pue_offpeak_eur_kwh,
                    "raw_body_sha256": rec.raw_body_sha256,
                },
            )
        )

    if len(candidates) < min_verified_zones:
        primary_status = failure_statuses[0] if failure_statuses else FeedGuardStatus.MALFORMED_FEED
        if not guard_reasons:
            guard_reasons.append(
                f"Only {len(candidates)} verified Energy-Charts zone(s) (< required min_verified_zones={min_verified_zones})."
            )
        res = ArenaParetoResult(
            arena=arena,
            verdict=AuditVerdict.QUARANTINED,
            guard_status=primary_status,
            objectives=objectives,
            input_count=max(len(zone_quotes), len(receipt_by_zone)),
            eligible_count=len(candidates),
            quarantined=quarantined,
            guard_reasons=guard_reasons,
            receipt_sha256s=receipt_hashes,
        )
        return res.model_copy(update={"frontier_sha256": _compute_arena_frontier_sha256(res)})

    frontier, top_dom, extra_quarantined = compute_pareto_frontier(
        candidates,
        objectives,
        primary_cost_key="mean_price_eur_per_mwh",
        top_dominated_limit=20,
    )
    all_quarantined = [*quarantined, *extra_quarantined]
    eligible_count = len(candidates) - len(extra_quarantined)
    dominated_count = max(0, eligible_count - len(frontier))

    res = ArenaParetoResult(
        arena=arena,
        verdict=AuditVerdict.VERIFIED if frontier else AuditVerdict.QUARANTINED,
        guard_status=FeedGuardStatus.VERIFIED if frontier else FeedGuardStatus.MALFORMED_FEED,
        objectives=objectives,
        input_count=max(len(zone_quotes), len(receipt_by_zone)),
        eligible_count=eligible_count,
        frontier=frontier,
        dominated_count=dominated_count,
        top_dominated=top_dom,
        quarantined=all_quarantined,
        guard_reasons=guard_reasons,
        receipt_sha256s=receipt_hashes,
    )
    return res.model_copy(update={"frontier_sha256": _compute_arena_frontier_sha256(res)})


def evaluate_public_pricing_pareto(
    *,
    llm_models: list[LLMModelQuote],
    openrouter_receipt: LiveFeedReceipt | None,
    energy_quotes: list[EnergyZoneQuote],
    energy_receipts: list[LiveFeedReceipt],
    prompt_to_completion_ratio: float = 3.0,
    max_feed_age_seconds: int = 900,
    max_schedule_staleness_seconds: int = 7200,
    max_future_skew_seconds: int = 60,
    max_cross_feed_skew_seconds: int = 120,
    min_verified_energy_zones: int = 1,
    now_utc: datetime | None = None,
) -> ParetoFrontierReport:
    """Unified read-only public pricing Pareto-frontier evaluation across OpenRouter + Energy-Charts."""
    now = now_utc or datetime.now(timezone.utc)
    evaluated_iso = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    or_all = detect_openrouter_pareto_frontier(
        llm_models,
        receipt=openrouter_receipt,
        open_weight_only=False,
        prompt_to_completion_ratio=prompt_to_completion_ratio,
        max_feed_age_seconds=max_feed_age_seconds,
        max_future_skew_seconds=max_future_skew_seconds,
        now_utc=now,
    )
    or_open = detect_openrouter_pareto_frontier(
        llm_models,
        receipt=openrouter_receipt,
        open_weight_only=True,
        prompt_to_completion_ratio=prompt_to_completion_ratio,
        max_feed_age_seconds=max_feed_age_seconds,
        max_future_skew_seconds=max_future_skew_seconds,
        now_utc=now,
    )
    ec_zones = detect_energy_charts_pareto_frontier(
        energy_quotes,
        receipts=energy_receipts,
        max_feed_age_seconds=max_feed_age_seconds,
        max_schedule_staleness_seconds=max_schedule_staleness_seconds,
        max_future_skew_seconds=max_future_skew_seconds,
        min_verified_zones=min_verified_energy_zones,
        now_utc=now,
    )

    all_receipts: list[LiveFeedReceipt] = []
    if openrouter_receipt is not None:
        all_receipts.append(openrouter_receipt)
    all_receipts.extend(energy_receipts)

    violations: list[str] = []
    if or_all.verdict != AuditVerdict.VERIFIED:
        violations.append(f"OPENROUTER_GUARD_FAILED:{or_all.guard_status.value}")
    if ec_zones.verdict != AuditVerdict.VERIFIED:
        violations.append(f"ENERGY_CHARTS_GUARD_FAILED:{ec_zones.guard_status.value}")

    # Cross-feed fetch timestamp skew check across verified receipts
    verified_dts: list[datetime] = []
    for rec in all_receipts:
        if rec.guard_status == FeedGuardStatus.VERIFIED and not rec.stale and not rec.malformed:
            dt = _parse_iso_utc(rec.fetched_at_utc)
            if dt is not None:
                verified_dts.append(dt)

    skew_seconds: float | None = None
    if len(verified_dts) >= 2:
        skew_seconds = round((max(verified_dts) - min(verified_dts)).total_seconds(), 2)
        if skew_seconds > float(max_cross_feed_skew_seconds):
            violations.append(
                f"CROSS_FEED_CLOCK_SKEW:{skew_seconds:.1f}s>{max_cross_feed_skew_seconds}s"
            )

    overall_verdict = AuditVerdict.VERIFIED if not violations else AuditVerdict.QUARANTINED
    combined_sha = compute_combined_receipts_sha256(all_receipts)
    report_frontier_sha = raw_json_sha256(
        {
            "verdict": overall_verdict.value,
            "combined_receipts_sha256": combined_sha,
            "openrouter_frontier_sha256": or_all.frontier_sha256,
            "openrouter_open_weight_frontier_sha256": or_open.frontier_sha256,
            "energy_charts_frontier_sha256": ec_zones.frontier_sha256,
            "guard_violations": sorted(violations),
        }
    )

    return ParetoFrontierReport(
        verdict=overall_verdict,
        evaluated_at_utc=evaluated_iso,
        combined_receipts_sha256=combined_sha,
        frontier_sha256=report_frontier_sha,
        cross_feed_skew_seconds=skew_seconds,
        feed_receipts=all_receipts,
        openrouter_frontier=or_all,
        openrouter_open_weight_frontier=or_open,
        energy_charts_frontier=ec_zones,
        guard_violations=violations,
    )
