"""Gen-2 Depth-Weighted Slippage, Exact Venue Fees, Marginal Book Truncation & FRED-DFF Carry Engine."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel

from arbitrage_anyprice.engine.resolution_auditor import audit_resolution_equivalence
from arbitrage_anyprice.models import (
    AuditVerdict,
    OrderBookLevel,
    OrderBookSnapshot,
    PredictionMarket,
    SpreadEvaluation,
    utc_now_iso,
)


class BookWalkResult(BaseModel):
    requested_shares: float
    filled_shares: float
    total_cost_usd: float
    top_price: float | None = None
    vwap_price: float | None = None
    slippage_per_share: float = 0.0
    slippage_pct_of_payout: float = 0.0
    fully_filled: bool = False
    levels_consumed: int = 0


def kalshi_taker_fee_usd(num_contracts: float, price: float) -> float:
    """Official Kalshi quadratic taker fee: ceil_cent(0.07 * N * p * (1 - p))."""
    if not (math.isfinite(num_contracts) and math.isfinite(price)):
        return 0.0
    if num_contracts <= 0 or price <= 0.0 or price >= 1.0:
        return 0.0
    raw = 0.07 * num_contracts * price * (1.0 - price)
    return math.ceil(raw * 100.0 - 1e-12) / 100.0


def polymarket_taker_fee_usd(
    num_contracts: float,
    price: float,
    *,
    fees_enabled: bool = False,
    taker_fee_bps: float = 0.0,
    gas_usd: float = 0.05,
    bridge_bps: float = 10.0,
) -> float:
    """Polymarket execution friction: active quadratic taker fee (when feesEnabled=True) + Polygon gas + USDC bridge.

    On live Polymarket CLOB markets with feesEnabled=True (419/500 top markets, base_fee=1000 bps),
    active taker fee scales quadratically with p*(1-p) * (base_fee_bps / 10000).
    """
    if not (math.isfinite(num_contracts) and math.isfinite(price)):
        return 0.0
    if num_contracts <= 0 or price <= 0.0 or price >= 1.0:
        return 0.0
    notional = num_contracts * price
    effective_bps = taker_fee_bps if taker_fee_bps > 0 else (1000.0 if fees_enabled else 0.0)
    clob_taker_fee = (
        num_contracts * price * (1.0 - price) * (effective_bps / 10_000.0)
        if (fees_enabled or effective_bps > 0.0)
        else 0.0
    )
    bridge_fee = notional * (bridge_bps / 10_000.0)
    return round(clob_taker_fee + bridge_fee + gas_usd, 6)


def venue_fee_usd(
    venue: str,
    num_contracts: float,
    price: float,
    *,
    cross_rail: bool = True,
    market: PredictionMarket | None = None,
) -> float:
    v = venue.strip().lower()
    if v == "kalshi":
        return kalshi_taker_fee_usd(num_contracts, price)
    if v == "polymarket":
        fees_enabled = market.fees_enabled if market is not None else False
        taker_bps = market.taker_fee_bps if market is not None else 0.0
        return polymarket_taker_fee_usd(
            num_contracts,
            price,
            fees_enabled=fees_enabled,
            taker_fee_bps=taker_bps,
            gas_usd=0.05,
            bridge_bps=10.0 if cross_rail else 0.0,
        )
    return round(num_contracts * price * 0.01, 6)


def _clean_sorted_asks(asks: list[OrderBookLevel]) -> list[OrderBookLevel]:
    """Defensively filter out non-finite, zero-size, or out-of-bounds (<=0 or >=1) levels and sort ascending."""
    return sorted(
        (
            lvl
            for lvl in asks
            if math.isfinite(lvl.price)
            and math.isfinite(lvl.size)
            and lvl.size > 0.0
            and 0.0 < lvl.price < 1.0
        ),
        key=lambda x: x.price,
    )


def walk_asks_for_shares(asks: list[OrderBookLevel], target_shares: float) -> BookWalkResult:
    """Walk a defensively sorted ascending ask ladder to buy target_shares ($1 payout contracts)."""
    if not math.isfinite(target_shares) or target_shares <= 0.0:
        return BookWalkResult(
            requested_shares=0.0,
            filled_shares=0.0,
            total_cost_usd=0.0,
            fully_filled=False,
        )
    valid_asks = _clean_sorted_asks(asks)
    if not valid_asks:
        return BookWalkResult(
            requested_shares=target_shares,
            filled_shares=0.0,
            total_cost_usd=0.0,
            fully_filled=False,
        )

    top_price = valid_asks[0].price
    remaining = target_shares
    filled = 0.0
    cost = 0.0
    levels_consumed = 0

    for lvl in valid_asks:
        if remaining <= 1e-12:
            break
        take = min(remaining, lvl.size)
        filled += take
        cost += take * lvl.price
        remaining -= take
        levels_consumed += 1

    if filled <= 0.0:
        return BookWalkResult(
            requested_shares=target_shares,
            filled_shares=0.0,
            total_cost_usd=0.0,
            top_price=top_price,
            fully_filled=False,
        )

    vwap = cost / filled
    slippage = max(0.0, vwap - top_price)
    return BookWalkResult(
        requested_shares=target_shares,
        filled_shares=filled,
        total_cost_usd=cost,
        top_price=top_price,
        vwap_price=vwap,
        slippage_per_share=slippage,
        slippage_pct_of_payout=slippage * 100.0,
        fully_filled=remaining <= 1e-9,
        levels_consumed=levels_consumed,
    )


def _derive_no_asks_from_yes_bids(yes_book: OrderBookSnapshot) -> list[OrderBookLevel]:
    """In binary $1 markets, buying NO at (1 - p) is economically equivalent to selling YES at bid p."""
    levels: list[OrderBookLevel] = []
    for bid in yes_book.bids:
        if (
            math.isfinite(bid.price)
            and math.isfinite(bid.size)
            and bid.size > 0.0
            and 0.0 < bid.price < 1.0
        ):
            no_ask_price = round(1.0 - bid.price, 6)
            if 0.0 < no_ask_price < 1.0:
                levels.append(OrderBookLevel(price=no_ask_price, size=bid.size))
    return sorted(levels, key=lambda x: x.price)


def _parse_iso_utc(value: str | None) -> datetime | None:
    if not value:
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


def compute_carry_drag_pct(
    *,
    close_time_utc: str | None,
    risk_free_rate_annual: float,
    now_utc: datetime | None = None,
    settlement_lag_days: float = 2.0,
) -> tuple[float, float]:
    """Compute compound capital lockup carry drag (%) against FRED DFF over (days_to_expiry + settlement_lag_days).

    VULN-04 / VULN-15 hardened: requires valid close_time_utc and finite risk-free rate; adds >=2d clearing lag.
    """
    if not math.isfinite(risk_free_rate_annual) or risk_free_rate_annual < 0.0:
        raise ValueError(f"Non-finite or negative risk_free_rate_annual: {risk_free_rate_annual}")
    now = now_utc or datetime.now(timezone.utc)
    close_dt = _parse_iso_utc(close_time_utc)
    if close_dt is None:
        raise ValueError("Missing close_time_utc; cannot compute valid FRED DFF carry.")
    raw_days = max(1.0, (close_dt - now).total_seconds() / 86400.0)
    days = raw_days + max(0.0, settlement_lag_days)
    carry_factor = (1.0 + risk_free_rate_annual) ** (days / 365.0) - 1.0
    return carry_factor * 100.0, days


def _walk_joint_marginal_books(
    asks_1: list[OrderBookLevel],
    asks_2: list[OrderBookLevel],
    *,
    max_shares_cap: float,
    carry_factor: float,
) -> tuple[float, float, float, float, float, float]:
    """Pair sorted ascending ask ladders level-by-level and stop BEFORE negative-EV marginal slices.

    Returns: (matched_shares, cost_1, cost_2, top_1, top_2, full_available_matched_shares)
    """
    clean_1 = _clean_sorted_asks(asks_1)
    clean_2 = _clean_sorted_asks(asks_2)
    if not clean_1 or not clean_2:
        return 0.0, 0.0, 0.0, 0.0, 0.0, 0.0

    top_1 = clean_1[0].price
    top_2 = clean_2[0].price
    avail_1 = sum(l.size for l in clean_1)
    avail_2 = sum(l.size for l in clean_2)
    full_avail = min(avail_1, avail_2)

    # If even top-of-book is uncrossed (>= 1.0), walk top slice only for diagnostic reporting
    if top_1 + top_2 >= 1.0:
        diag_shares = min(max_shares_cap, full_avail)
        w1 = walk_asks_for_shares(clean_1, diag_shares)
        w2 = walk_asks_for_shares(clean_2, diag_shares)
        return diag_shares, w1.total_cost_usd, w2.total_cost_usd, top_1, top_2, full_avail

    i = 0
    j = 0
    rem_1 = clean_1[0].size
    rem_2 = clean_2[0].size
    remaining_cap = min(max_shares_cap, full_avail)

    filled = 0.0
    cost_1 = 0.0
    cost_2 = 0.0

    while i < len(clean_1) and j < len(clean_2) and remaining_cap > 1e-12:
        p1 = clean_1[i].price
        p2 = clean_2[j].price
        pair_cost = p1 + p2
        # VULN-14: Never add negative-EV marginal depth once we've captured profitable top slices!
        # Also reject any slice whose raw cost + lockup carry already exceeds $1.00 payout.
        marginal_carry_cost = pair_cost * carry_factor
        if filled > 0.0 and (pair_cost >= 1.0 or (pair_cost + marginal_carry_cost) >= 1.0):
            break
        if pair_cost >= 1.0:
            break

        take = min(rem_1, rem_2, remaining_cap)
        filled += take
        cost_1 += take * p1
        cost_2 += take * p2
        rem_1 -= take
        rem_2 -= take
        remaining_cap -= take

        if rem_1 <= 1e-12:
            i += 1
            if i < len(clean_1):
                rem_1 = clean_1[i].size
        if rem_2 <= 1e-12:
            j += 1
            if j < len(clean_2):
                rem_2 = clean_2[j].size

    return filled, cost_1, cost_2, top_1, top_2, full_avail


def evaluate_cross_venue_prediction_spread(
    *,
    market_a: PredictionMarket,
    book_a_yes: OrderBookSnapshot | None,
    market_b: PredictionMarket,
    book_b_yes: OrderBookSnapshot | None,
    book_a_no: OrderBookSnapshot | None = None,
    book_b_no: OrderBookSnapshot | None = None,
    target_notional_usd: float = 500.0,
    min_executable_notional_usd: float = 25.0,
    risk_free_rate_annual: float = 0.0433,
    max_orderbook_age_seconds: int = 300,
    max_cross_leg_skew_seconds: int = 30,
    max_cutoff_delta_hours: float = 0.25,
    settlement_lag_days: float = 2.0,
    now_utc: datetime | None = None,
) -> SpreadEvaluation:
    """Evaluate a cross-venue binary complementary hedge (Buy YES on one venue + Buy NO on the other).

    Gen-2 hardened enforcement:
    1. Input finiteness & sanity guard (blocks NaN/inf firewall bypasses)
    2. Fail-closed Resolution-Rule Equivalence Firewall
    3. Freshness TTL on ALL supplied orderbooks (YES + NO) + cross-leg clock skew check
    4. Joint level-by-level marginal book walk truncating strictly before negative-EV L2 depth
    5. Exact venue taker fees (Kalshi quadratic ceil-cent + Polymarket feesEnabled quadratic + gas/bridge)
    6. FRED DFF capital lockup carry over (days_to_expiry + settlement_lag_days)
    """
    now = now_utc or datetime.now(timezone.utc)
    opp_key = f"{market_a.venue}:{market_a.market_id}||{market_b.venue}:{market_b.market_id}"
    title = f"{market_a.question[:90]} ({market_a.venue} vs {market_b.venue})"

    # Gate 0: Strict numerical finiteness check (VULN-15: blocks NaN / inf bypass!)
    numeric_inputs = {
        "target_notional_usd": target_notional_usd,
        "min_executable_notional_usd": min_executable_notional_usd,
        "risk_free_rate_annual": risk_free_rate_annual,
        "max_cutoff_delta_hours": max_cutoff_delta_hours,
        "settlement_lag_days": settlement_lag_days,
    }
    bad_nums = [
        k for k, v in numeric_inputs.items() if not math.isfinite(v) or (k == "target_notional_usd" and v <= 0.0) or v < 0.0
    ]
    if bad_nums:
        return SpreadEvaluation(
            arena="prediction_cross_venue",
            opportunity_key=opp_key,
            title=title,
            venue_a=market_a.venue,
            venue_b=market_b.venue,
            instrument_a=market_a.market_id,
            instrument_b=market_b.market_id,
            gross_edge_pct=0.0,
            net_edge_pct=0.0,
            executable_notional_usd=0.0,
            audit_status=AuditVerdict.QUARANTINED,
            quarantine_reasons=[f"Non-finite or invalid numeric input(s): {bad_nums}; fail-closed to QUARANTINED."],
            trap_category="INTEGRITY_ERROR",
            details={"invalid_inputs": bad_nums},
            captured_at_utc=utc_now_iso(),
        )

    mid_gap_pct = 0.0
    if (
        market_a.mid_price is not None
        and market_b.mid_price is not None
        and math.isfinite(market_a.mid_price)
        and math.isfinite(market_b.mid_price)
    ):
        mid_gap_pct = abs(market_a.mid_price - market_b.mid_price) * 100.0

    # Gate 1: Fail-closed Resolution-Rule Equivalence Firewall
    audit = audit_resolution_equivalence(
        market_a,
        market_b,
        max_cutoff_delta_hours=max_cutoff_delta_hours,
        max_quote_age_seconds=max_orderbook_age_seconds * 12,
        now_utc=now,
    )
    if not audit.equivalent:
        return SpreadEvaluation(
            arena="prediction_cross_venue",
            opportunity_key=opp_key,
            title=title,
            venue_a=market_a.venue,
            venue_b=market_b.venue,
            instrument_a=market_a.market_id,
            instrument_b=market_b.market_id,
            gross_edge_pct=round(mid_gap_pct, 4),
            net_edge_pct=0.0,
            executable_notional_usd=0.0,
            audit_status=AuditVerdict.QUARANTINED,
            quarantine_reasons=audit.reasons,
            trap_category=audit.trap_codes[0] if audit.trap_codes else "RESOLUTION_MISMATCH",
            details={
                "trap_codes": audit.trap_codes,
                "audit_meta_a": audit.extracted_meta_a,
                "audit_meta_b": audit.extracted_meta_b,
                "cutoff_delta_hours": audit.cutoff_delta_hours,
                "apparent_midpoint_gap_pct": round(mid_gap_pct, 4),
            },
            captured_at_utc=utc_now_iso(),
        )

    # Gate 2: Orderbook existence, ALL-book TTL, and cross-leg clock skew check (VULN-13)
    if book_a_yes is None or book_b_yes is None:
        return SpreadEvaluation(
            arena="prediction_cross_venue",
            opportunity_key=opp_key,
            title=title,
            venue_a=market_a.venue,
            venue_b=market_b.venue,
            instrument_a=market_a.market_id,
            instrument_b=market_b.market_id,
            gross_edge_pct=round(mid_gap_pct, 4),
            net_edge_pct=0.0,
            executable_notional_usd=0.0,
            audit_status=AuditVerdict.QUARANTINED,
            quarantine_reasons=["Missing live L2 orderbook on one or both legs; midpoint-only arbitrage is forbidden."],
            trap_category="MISSING_ORDERBOOK",
            details={"apparent_midpoint_gap_pct": round(mid_gap_pct, 4)},
        )

    supplied_books: list[tuple[str, OrderBookSnapshot]] = [
        ("A_YES", book_a_yes),
        ("B_YES", book_b_yes),
    ]
    if book_a_no is not None:
        supplied_books.append(("A_NO", book_a_no))
    if book_b_no is not None:
        supplied_books.append(("B_NO", book_b_no))

    book_dts: list[tuple[str, datetime]] = []
    for label, ob in supplied_books:
        ob_dt = _parse_iso_utc(ob.captured_at_utc)
        if ob_dt is None:
            return SpreadEvaluation(
                arena="prediction_cross_venue",
                opportunity_key=opp_key,
                title=title,
                venue_a=market_a.venue,
                venue_b=market_b.venue,
                instrument_a=market_a.market_id,
                instrument_b=market_b.market_id,
                gross_edge_pct=round(mid_gap_pct, 4),
                net_edge_pct=0.0,
                executable_notional_usd=0.0,
                audit_status=AuditVerdict.QUARANTINED,
                quarantine_reasons=[f"Orderbook {label} lacks valid captured_at_utc timestamp."],
                trap_category="STALE_ORDERBOOK",
                details={"orderbook_label": label},
            )
        age = (now - ob_dt).total_seconds()
        if age > max_orderbook_age_seconds or age < -60.0:
            return SpreadEvaluation(
                arena="prediction_cross_venue",
                opportunity_key=opp_key,
                title=title,
                venue_a=market_a.venue,
                venue_b=market_b.venue,
                instrument_a=market_a.market_id,
                instrument_b=market_b.market_id,
                gross_edge_pct=round(mid_gap_pct, 4),
                net_edge_pct=0.0,
                executable_notional_usd=0.0,
                audit_status=AuditVerdict.QUARANTINED,
                quarantine_reasons=[
                    f"Orderbook {label} ({ob.venue}:{ob.market_id}) is stale ({age:.0f}s > {max_orderbook_age_seconds}s TTL)."
                ],
                trap_category="STALE_ORDERBOOK",
                details={"orderbook_label": label, "orderbook_age_seconds": age, "max_ttl_seconds": max_orderbook_age_seconds},
            )
        book_dts.append((label, ob_dt))

    # Cross-leg clock skew check
    skew_seconds = (max(dt for _, dt in book_dts) - min(dt for _, dt in book_dts)).total_seconds()
    if skew_seconds > max_cross_leg_skew_seconds:
        return SpreadEvaluation(
            arena="prediction_cross_venue",
            opportunity_key=opp_key,
            title=title,
            venue_a=market_a.venue,
            venue_b=market_b.venue,
            instrument_a=market_a.market_id,
            instrument_b=market_b.market_id,
            gross_edge_pct=round(mid_gap_pct, 4),
            net_edge_pct=0.0,
            executable_notional_usd=0.0,
            audit_status=AuditVerdict.QUARANTINED,
            quarantine_reasons=[
                f"Cross-leg orderbook clock skew ({skew_seconds:.1f}s) exceeds maximum allowed ({max_cross_leg_skew_seconds}s)."
            ],
            trap_category="STALE_ORDERBOOK_SKEW",
            details={"cross_leg_skew_seconds": round(skew_seconds, 2), "max_cross_leg_skew_seconds": max_cross_leg_skew_seconds},
        )

    # Compute exact FRED DFF carry over max(close_time_a, close_time_b) + settlement_lag_days
    close_candidates = [
        dt for dt in (_parse_iso_utc(market_a.close_time_utc), _parse_iso_utc(market_b.close_time_utc)) if dt is not None
    ]
    latest_close_iso = max(close_candidates).isoformat().replace("+00:00", "Z") if close_candidates else None
    carry_drag_pct, days_to_settle = compute_carry_drag_pct(
        close_time_utc=latest_close_iso,
        risk_free_rate_annual=risk_free_rate_annual,
        now_utc=now,
        settlement_lag_days=settlement_lag_days,
    )
    carry_factor = carry_drag_pct / 100.0

    asks_a_yes = book_a_yes.asks
    asks_b_yes = book_b_yes.asks
    asks_a_no = book_a_no.asks if book_a_no and book_a_no.asks else _derive_no_asks_from_yes_bids(book_a_yes)
    asks_b_no = book_b_no.asks if book_b_no and book_b_no.asks else _derive_no_asks_from_yes_bids(book_b_yes)

    candidates: list[dict[str, Any]] = []
    for direction, leg1_mkt, leg1_asks, leg2_mkt, leg2_asks in (
        ("BUY_YES_A_BUY_NO_B", market_a, asks_a_yes, market_b, asks_b_no),
        ("BUY_NO_A_BUY_YES_B", market_a, asks_a_no, market_b, asks_b_yes),
    ):
        clean_1 = _clean_sorted_asks(leg1_asks)
        clean_2 = _clean_sorted_asks(leg2_asks)
        avail_1 = sum(lvl.size for lvl in clean_1)
        avail_2 = sum(lvl.size for lvl in clean_2)
        if avail_1 <= 0.0 or avail_2 <= 0.0:
            continue

        matched_shares, cost_1, cost_2, top_1, top_2, _ = _walk_joint_marginal_books(
            clean_1,
            clean_2,
            max_shares_cap=target_notional_usd,
            carry_factor=carry_factor,
        )
        if matched_shares <= 0.0:
            continue

        vwap_1 = cost_1 / matched_shares
        vwap_2 = cost_2 / matched_shares
        top_combined_cost = top_1 + top_2
        vwap_combined_cost = vwap_1 + vwap_2
        total_capital_outlay = cost_1 + cost_2

        gross_edge_pct = ((1.0 - top_combined_cost) / max(top_combined_cost, 1e-6)) * 100.0
        slippage_per_pair = max(0.0, vwap_combined_cost - top_combined_cost)
        slippage_drag_pct = (slippage_per_pair / max(top_combined_cost, 1e-6)) * 100.0

        cross_rail = leg1_mkt.venue.lower() != leg2_mkt.venue.lower()
        fee_1 = venue_fee_usd(leg1_mkt.venue, matched_shares, vwap_1, cross_rail=cross_rail, market=leg1_mkt)
        fee_2 = venue_fee_usd(leg2_mkt.venue, matched_shares, vwap_2, cross_rail=cross_rail, market=leg2_mkt)
        total_fees = fee_1 + fee_2
        fee_drag_pct = (total_fees / max(total_capital_outlay, 1e-6)) * 100.0

        total_cost_with_fees = total_capital_outlay + total_fees
        guaranteed_payout = matched_shares * 1.0
        net_profit_pre_carry = guaranteed_payout - total_cost_with_fees
        roi_pre_carry_pct = (net_profit_pre_carry / max(total_cost_with_fees, 1e-6)) * 100.0
        net_edge_pct = roi_pre_carry_pct - carry_drag_pct

        if roi_pre_carry_pct > -100.0:
            annualized_pre_carry_yield_pct = (((1.0 + roi_pre_carry_pct / 100.0) ** (365.0 / days_to_settle)) - 1.0) * 100.0
        else:
            annualized_pre_carry_yield_pct = -100.0
        annualized_excess_yield_pct = annualized_pre_carry_yield_pct - (risk_free_rate_annual * 100.0)

        candidates.append(
            {
                "direction": direction,
                "matched_shares": matched_shares,
                "avail_1": avail_1,
                "avail_2": avail_2,
                "top_combined_cost": top_combined_cost,
                "vwap_combined_cost": vwap_combined_cost,
                "total_capital_outlay": total_capital_outlay,
                "fee_1": fee_1,
                "fee_2": fee_2,
                "total_fees": total_fees,
                "gross_edge_pct": gross_edge_pct,
                "slippage_drag_pct": slippage_drag_pct,
                "fee_drag_pct": fee_drag_pct,
                "roi_pre_carry_pct": roi_pre_carry_pct,
                "carry_drag_pct": carry_drag_pct,
                "net_edge_pct": net_edge_pct,
                "annualized_pre_carry_yield_pct": annualized_pre_carry_yield_pct,
                "annualized_excess_yield_pct": annualized_excess_yield_pct,
                "days_to_settle": days_to_settle,
            }
        )

    if not candidates:
        return SpreadEvaluation(
            arena="prediction_cross_venue",
            opportunity_key=opp_key,
            title=title,
            venue_a=market_a.venue,
            venue_b=market_b.venue,
            instrument_a=market_a.market_id,
            instrument_b=market_b.market_id,
            gross_edge_pct=round(mid_gap_pct, 4),
            net_edge_pct=0.0,
            executable_notional_usd=0.0,
            audit_status=AuditVerdict.QUARANTINED,
            quarantine_reasons=["No executable opposing orderbook liquidity on one or both legs."],
            trap_category="NO_EXECUTABLE_LIQUIDITY",
            details={"apparent_midpoint_gap_pct": round(mid_gap_pct, 4)},
        )

    best = max(candidates, key=lambda c: c["net_edge_pct"])
    quarantine_reasons: list[str] = []
    trap_category = ""

    # Final finiteness guard on computed outputs
    if not all(
        math.isfinite(best[k])
        for k in ("gross_edge_pct", "fee_drag_pct", "slippage_drag_pct", "carry_drag_pct", "net_edge_pct", "annualized_excess_yield_pct")
    ):
        return SpreadEvaluation(
            arena="prediction_cross_venue",
            opportunity_key=opp_key,
            title=title,
            venue_a=market_a.venue,
            venue_b=market_b.venue,
            instrument_a=market_a.market_id,
            instrument_b=market_b.market_id,
            gross_edge_pct=0.0,
            net_edge_pct=0.0,
            executable_notional_usd=0.0,
            audit_status=AuditVerdict.QUARANTINED,
            quarantine_reasons=["Non-finite computed spread metric detected; fail-closed to QUARANTINED."],
            trap_category="INTEGRITY_ERROR",
        )

    if best["top_combined_cost"] >= 1.0:
        trap_category = "UNCROSSED_WIDE_SPREAD"
        quarantine_reasons.append(
            f"Executable asks are uncrossed (top ask_1 + ask_2 = {best['top_combined_cost']:.4f} >= 1.00); midpoint gap ({mid_gap_pct:.2f}%) is non-executable."
        )
    else:
        if best["total_capital_outlay"] < min_executable_notional_usd:
            trap_category = trap_category or "THIN_LIQUIDITY_STUB"
            quarantine_reasons.append(
                f"Profitable executable notional (${best['total_capital_outlay']:.2f}) is below minimum threshold (${min_executable_notional_usd:.2f}); leg depths=({best['avail_1']:.1f}, {best['avail_2']:.1f} shares)."
            )
        if best["vwap_combined_cost"] >= 1.0:
            trap_category = trap_category or "DEPTH_SLIPPAGE_WIPEOUT"
            quarantine_reasons.append(
                f"Top-of-book appeared positive ({best['gross_edge_pct']:.2f}%), but walking depth pushed combined VWAP to {best['vwap_combined_cost']:.4f} >= 1.00."
            )
        elif best["roi_pre_carry_pct"] <= 0.0:
            trap_category = trap_category or "FEE_DRAG_WIPEOUT"
            quarantine_reasons.append(
                f"Venue fees (${best['total_fees']:.2f}, {best['fee_drag_pct']:.2f}%) + slippage ({best['slippage_drag_pct']:.2f}%) wiped out gross spread ({best['gross_edge_pct']:.2f}%)."
            )
        elif best["net_edge_pct"] <= 0.0 or best["annualized_excess_yield_pct"] <= 0.0:
            trap_category = trap_category or "NEGATIVE_CARRY_VS_FRED_DFF"
            quarantine_reasons.append(
                f"Post-fee return ({best['roi_pre_carry_pct']:.2f}% over {best['days_to_settle']:.1f}d -> {best['annualized_pre_carry_yield_pct']:.2f}% ann.) fails to clear FRED DFF risk-free carry ({risk_free_rate_annual*100:.2f}% ann., lockup drag={best['carry_drag_pct']:.2f}%)."
            )

    verdict = AuditVerdict.VERIFIED if not quarantine_reasons else AuditVerdict.QUARANTINED

    return SpreadEvaluation(
        arena="prediction_cross_venue",
        opportunity_key=opp_key,
        title=title,
        venue_a=market_a.venue,
        venue_b=market_b.venue,
        instrument_a=market_a.market_id,
        instrument_b=market_b.market_id,
        gross_edge_pct=round(best["gross_edge_pct"], 4),
        fee_drag_pct=round(best["fee_drag_pct"], 4),
        slippage_drag_pct=round(best["slippage_drag_pct"], 4),
        carry_drag_pct=round(best["carry_drag_pct"], 4),
        net_edge_pct=round(best["net_edge_pct"], 4),
        annualized_net_yield_pct=round(best["annualized_excess_yield_pct"], 4),
        executable_notional_usd=round(best["total_capital_outlay"], 2),
        audit_status=verdict,
        quarantine_reasons=quarantine_reasons,
        trap_category=trap_category,
        details={
            "direction": best["direction"],
            "matched_shares": round(best["matched_shares"], 4),
            "leg_a_available_shares": round(best["avail_1"], 4),
            "leg_b_available_shares": round(best["avail_2"], 4),
            "top_combined_cost": round(best["top_combined_cost"], 6),
            "vwap_combined_cost": round(best["vwap_combined_cost"], 6),
            "fee_leg_a_usd": round(best["fee_1"], 4),
            "fee_leg_b_usd": round(best["fee_2"], 4),
            "days_to_settle": round(best["days_to_settle"], 2),
            "settlement_lag_days": settlement_lag_days,
            "cross_leg_skew_seconds": round(skew_seconds, 2),
            "risk_free_rate_annual_pct": round(risk_free_rate_annual * 100.0, 4),
            "annualized_pre_carry_yield_pct": round(best["annualized_pre_carry_yield_pct"], 4),
            "apparent_midpoint_gap_pct": round(mid_gap_pct, 4),
            "resolution_audit": audit.model_dump(),
        },
        captured_at_utc=utc_now_iso(),
    )
