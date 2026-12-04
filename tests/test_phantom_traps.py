"""Gen-2 Hostile Red-Team Phantom-Arbitrage & Microstructure Test Suite (>= 45 deterministic tests).

Author: @hostile-redteam
Spec: docs/GEN2_REDTEAM_SPEC.md (30 foundational traps + 8 live-in-the-wild Dec 2026 traps + 20 hard invariants)

Every test here targets a real-world prediction-market, orderbook, FRED-carry, GPU compute,
cross-rail FX, or cryptographic-ledger failure mode. ZERO phantom traps may escape.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from arbitrage_anyprice.connectors.kalshi import parse_kalshi_market
from arbitrage_anyprice.connectors.openrouter import parse_openrouter_model
from arbitrage_anyprice.connectors.polymarket import parse_polymarket_market
from arbitrage_anyprice.connectors.runpod import parse_runpod_gpu_types
from arbitrage_anyprice.connectors.vastai import parse_vastai_offer
from arbitrage_anyprice.engine.compute_arb import (
    blended_api_usd_per_1m,
    estimate_effective_tokens_per_second,
    evaluate_gpu_vs_llm_compute_arb,
    evaluate_spot_vs_hyperscaler_spreads,
    normalize_gpu_name,
    required_vram_gb,
)
from arbitrage_anyprice.engine.fx_crypto_arb import evaluate_cross_rail_fx_crypto_spreads
from arbitrage_anyprice.engine.matcher import find_candidate_pairs, pair_similarity_score
from arbitrage_anyprice.engine.resolution_auditor import (
    audit_dutch_book_bundle,
    audit_resolution_equivalence,
)
from arbitrage_anyprice.engine.slippage_carry import (
    evaluate_cross_venue_prediction_spread,
    kalshi_taker_fee_usd,
    walk_asks_for_shares,
)
from arbitrage_anyprice.models import (
    AuditVerdict,
    CurrencyType,
    DigitalAssetQuote,
    GPUOffer,
    LLMModelQuote,
    MacroFXRate,
    OrderBookLevel,
    OrderBookSnapshot,
    PredictionMarket,
)
from arbitrage_anyprice.storage.ledger import SnapshotLedger

BASE_NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
PROJECT_ROOT = Path(__file__).resolve().parents[1]
LIVE_DB_PATH = PROJECT_ROOT / "data" / "ledger.sqlite3"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean_pair(
    *,
    days_to_close: int = 14,
    question: str = "Will the Federal Reserve cut rates by 25bps at the December 2026 FOMC meeting?",
    rules: str = (
        "Resolves YES if the official Federal Reserve FOMC statement cuts the upper bound of the "
        "federal funds target range by 25bps before 2026-12-18 19:00 UTC. "
        "If the meeting is cancelled or postponed past deadline, resolves NO."
    ),
    source: str = "Federal Reserve FOMC (federalreserve.gov)",
) -> tuple[PredictionMarket, PredictionMarket]:
    close_utc = _iso(BASE_NOW + timedelta(days=days_to_close))
    ma = PredictionMarket(
        venue="polymarket",
        market_id="poly-clean",
        event_id="ev-fomc-dec",
        question=question,
        rules_text=rules,
        resolution_source=source,
        close_time_utc=close_utc,
        currency_type=CurrencyType.USDC,
        yes_bid=0.43,
        yes_ask=0.44,
        no_bid=0.56,
        no_ask=0.57,
        mid_price=0.435,
        status="open",
        captured_at_utc=_iso(BASE_NOW),
    )
    mb = PredictionMarket(
        venue="kalshi",
        market_id="KXFEDDECISION-CLEAN",
        event_id="KXFEDDECISION-26DEC",
        question=question,
        rules_text=rules,
        resolution_source=source,
        close_time_utc=close_utc,
        currency_type=CurrencyType.USD,
        yes_bid=0.56,
        yes_ask=0.57,
        no_bid=0.43,
        no_ask=0.44,
        mid_price=0.565,
        status="open",
        captured_at_utc=_iso(BASE_NOW),
    )
    return ma, mb


def _clean_books(
    *,
    poly_yes_asks: list[tuple[float, float]] | None = None,
    kalshi_yes_bids: list[tuple[float, float]] | None = None,
    poly_ts: datetime | None = None,
    kalshi_ts: datetime | None = None,
) -> tuple[OrderBookSnapshot, OrderBookSnapshot]:
    a_asks = [OrderBookLevel(price=p, size=s) for p, s in (poly_yes_asks or [(0.44, 2000)])]
    b_bids = [OrderBookLevel(price=p, size=s) for p, s in (kalshi_yes_bids or [(0.56, 2000)])]
    ob_a = OrderBookSnapshot(
        venue="polymarket",
        market_id="poly-clean",
        token_side="YES",
        bids=[OrderBookLevel(price=0.42, size=2000)],
        asks=a_asks,
        captured_at_utc=_iso(poly_ts or BASE_NOW),
    )
    ob_b = OrderBookSnapshot(
        venue="kalshi",
        market_id="KXFEDDECISION-CLEAN",
        token_side="YES",
        bids=b_bids,
        asks=[OrderBookLevel(price=0.58, size=2000)],
        captured_at_utc=_iso(kalshi_ts or BASE_NOW),
    )
    return ob_a, ob_b


def _llama70b(prompt: float = 0.59, completion: float = 0.79) -> LLMModelQuote:
    return LLMModelQuote(
        provider="openrouter",
        model_id="meta-llama/llama-3.3-70b-instruct",
        name="Meta: Llama 3.3 70B Instruct",
        prompt_usd_per_1m=prompt,
        completion_usd_per_1m=completion,
        context_length=131072,
        is_open_weight=True,
        canonical_family="llama",
        param_billions_est=70.0,
        min_vram_gb_fp16=required_vram_gb(70.0, "fp16"),
        min_vram_gb_int4=required_vram_gb(70.0, "int4"),
        is_free_tier=False,
    )


# =============================================================================
# SECTION 1: RESOLUTION-RULE EQUIVALENCE FIREWALL TRAPS (20 tests)
# =============================================================================


class TestResolutionRuleFirewall:
    def test_trap_res01_oracle_ap_vs_reuters_quarantined(self) -> None:
        ma, mb = _clean_pair()
        ma = ma.model_copy(
            update={
                "resolution_source": "Associated Press",
                "rules_text": "Resolves YES upon Associated Press official call before 2026-12-18 19:00 UTC.",
            }
        )
        mb = mb.model_copy(
            update={
                "resolution_source": "Reuters",
                "rules_text": "Resolves YES upon Reuters official announcement before 2026-12-18 19:00 UTC.",
            }
        )
        res = audit_resolution_equivalence(ma, mb, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert not res.equivalent

    def test_trap_res01_bls_first_release_vs_revised_quarantined(self) -> None:
        ma, mb = _clean_pair(question="Will US CPI YoY exceed 3.0% in November 2026?")
        ma = ma.model_copy(
            update={
                "resolution_source": "BLS",
                "rules_text": "Resolves YES based on Bureau of Labor Statistics first release (unrevised) CPI report before 2026-12-18 19:00 UTC.",
            }
        )
        mb = mb.model_copy(
            update={
                "resolution_source": "BLS",
                "rules_text": "Resolves YES based on Bureau of Labor Statistics revised print including revisions before 2026-12-18 19:00 UTC.",
            }
        )
        res = audit_resolution_equivalence(ma, mb, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert not res.equivalent

    def test_trap_res01_oracle_subset_or_clause_escape(self) -> None:
        """VULN-01: Leg A resolves via 'AP or Reuters'; Leg B resolves strictly via 'Associated Press'.
        A subset/OR-clause oracle mismatch MUST be quarantined (never bypassed via set.isdisjoint!).
        """
        ma, mb = _clean_pair()
        ma = ma.model_copy(
            update={
                "resolution_source": "Associated Press or Reuters",
                "rules_text": "Resolves YES if either Associated Press or Reuters declares the outcome before 2026-12-18 19:00 UTC.",
            }
        )
        mb = mb.model_copy(
            update={
                "resolution_source": "Associated Press",
                "rules_text": "Resolves YES strictly if Associated Press declares the outcome before 2026-12-18 19:00 UTC.",
            }
        )
        res = audit_resolution_equivalence(ma, mb, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert not res.equivalent

    def test_trap_res01_unrecognized_divergent_resolution_source_escape(self) -> None:
        """VULN-02: Two non-empty but completely different custom resolution URLs/agencies MUST NOT pass."""
        ma, mb = _clean_pair()
        ma = ma.model_copy(
            update={
                "resolution_source": "https://boxofficemojo.com/domestic",
                "rules_text": "Resolves YES if domestic opening weekend exceeds $100M on Box Office Mojo before 2026-12-18 19:00 UTC.",
            }
        )
        mb = mb.model_copy(
            update={
                "resolution_source": "https://the-numbers.com/worldwide",
                "rules_text": "Resolves YES if worldwide opening weekend exceeds $100M on The Numbers before 2026-12-18 19:00 UTC.",
            }
        )
        res = audit_resolution_equivalence(ma, mb, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert not res.equivalent

    def test_trap_res02_cutoff_est_vs_utc_5h_gap_quarantined(self) -> None:
        ma, mb = _clean_pair()
        ma = ma.model_copy(
            update={
                "close_time_utc": "2026-12-31T23:59:59Z",
                "rules_text": "Resolves YES if the official Federal Reserve FOMC acts before Dec 31, 2026 23:59 UTC.",
            }
        )
        mb = mb.model_copy(
            update={
                "close_time_utc": "2027-01-01T04:59:59Z",
                "rules_text": "Resolves YES if the official Federal Reserve FOMC acts before Dec 31, 2026 23:59 EST.",
            }
        )
        res = audit_resolution_equivalence(ma, mb, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert "CUTOFF_TIMEZONE_MISMATCH" in res.trap_codes

    def test_trap_res02_cutoff_45min_news_window_and_q4_vs_jan1_quarantined(self) -> None:
        """VULN-11: A 45-minute cutoff divergence across a live macro release window MUST quarantine."""
        ma, mb = _clean_pair()
        mb_shifted = mb.model_copy(
            update={"close_time_utc": _iso(BASE_NOW + timedelta(days=14, minutes=45))}
        )
        res = audit_resolution_equivalence(ma, mb_shifted, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert "CUTOFF_TIMEZONE_MISMATCH" in res.trap_codes

    def test_trap_res03_boundary_intraday_touch_vs_daily_close_quarantined(self) -> None:
        ma, mb = _clean_pair(question="Will Bitcoin reach $100,000 before Dec 31, 2026?")
        ma = ma.model_copy(
            update={
                "resolution_source": "Binance",
                "rules_text": "Resolves YES if Binance BTC/USDT intraday touch reaches >= $100,000 at any point before 2026-12-18 19:00 UTC.",
            }
        )
        mb = mb.model_copy(
            update={
                "resolution_source": "Binance",
                "rules_text": "Resolves YES if Binance BTC/USDT daily close is strictly above $100,000 on 2026-12-18 19:00 UTC.",
            }
        )
        res = audit_resolution_equivalence(ma, mb, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert "BOUNDARY_SEMANTICS_MISMATCH" in res.trap_codes

    def test_trap_res03_live_kxfed_greater_than_vs_gte_escape(self) -> None:
        """VULN-06 / TRAP-WILD-04: Exact live Kalshi KXFED-26DEC-T4.50 wording ('is greater than 4.50%')
        vs Polymarket ('>= 4.5%') without the word 'above' MUST be caught as BOUNDARY_SEMANTICS_MISMATCH.
        """
        ma, mb = _clean_pair(question="Federal funds rate target upper bound at 4.50% after Dec 2026?")
        ma = ma.model_copy(
            update={
                "resolution_source": "Federal Reserve FOMC",
                "rules_text": "Resolves YES if the upper bound of the target federal funds rate on federalreserve.gov is ≥ 4.50% following the Dec 2026 FOMC meeting before 2026-12-18 19:00 UTC.",
            }
        )
        mb = mb.model_copy(
            update={
                "resolution_source": "Federal Reserve FOMC",
                "rules_text": "If the upper bound of the target federal funds rate published on the Federal Reserve's official website is greater than 4.50% following the Dec 2026 FOMC meeting before 2026-12-18 19:00 UTC, resolves to Yes.",
            }
        )
        res = audit_resolution_equivalence(ma, mb, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert "BOUNDARY_SEMANTICS_MISMATCH" in res.trap_codes

    def test_trap_res04_void_50_50_vs_resolve_no_quarantined(self) -> None:
        ma, mb = _clean_pair()
        ma = ma.model_copy(
            update={
                "rules_text": "Resolves YES per Federal Reserve FOMC before 2026-12-18 19:00 UTC. If postponed or cancelled, this market is voided and resolves 50-50 ($0.50).",
            }
        )
        mb = mb.model_copy(
            update={
                "rules_text": "Resolves YES per Federal Reserve FOMC before 2026-12-18 19:00 UTC. If postponed or cancelled, this market resolves NO at $0.00.",
            }
        )
        res = audit_resolution_equivalence(ma, mb, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert "VOID_CANCELLATION_DIVERGENCE" in res.trap_codes

    def test_trap_res04_one_sided_void_50_50_vs_unspecified_escape(self) -> None:
        """VULN-07: One venue explicitly voids/refunds 50-50 on postponement while the other omits void rules."""
        ma, mb = _clean_pair()
        ma = ma.model_copy(
            update={
                "rules_text": "Resolves YES per Federal Reserve FOMC before 2026-12-18 19:00 UTC. If postponed, market is voided at cost basis / 0.50.",
            }
        )
        mb = mb.model_copy(
            update={
                "rules_text": "Resolves YES per Federal Reserve FOMC statement published before 2026-12-18 19:00 UTC.",
            }
        )
        res = audit_resolution_equivalence(ma, mb, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert "VOID_CANCELLATION_DIVERGENCE" in res.trap_codes

    def test_trap_res05_play_money_manifold_mana_and_metaculus_quarantined(self) -> None:
        ma, mb = _clean_pair()
        manifold_leg = mb.model_copy(
            update={"venue": "manifold", "currency_type": CurrencyType.MANA_PLAY}
        )
        res_m = audit_resolution_equivalence(ma, manifold_leg, now_utc=BASE_NOW)
        assert res_m.verdict == AuditVerdict.QUARANTINED
        assert "PLAY_MONEY_CONFLATION" in res_m.trap_codes

        metaculus_leg = mb.model_copy(
            update={"venue": "metaculus", "currency_type": CurrencyType.POINTS_PLAY}
        )
        res_mc = audit_resolution_equivalence(ma, metaculus_leg, now_utc=BASE_NOW)
        assert res_mc.verdict == AuditVerdict.QUARANTINED
        assert "PLAY_MONEY_CONFLATION" in res_mc.trap_codes

    def test_trap_res05_manifold_sweepstakes_wording_injection_escape(self) -> None:
        """VULN-09: Mentioning the word 'sweepstakes' in Manifold rules text MUST NOT bypass play-money firewall."""
        ma, mb = _clean_pair(question="Will federal sweepstakes regulations pass in 2026?")
        rules = (
            "Resolves YES if the official Federal Reserve FOMC report references sweepstakes rules "
            "before 2026-12-18 19:00 UTC. If cancelled, resolves NO."
        )
        ma = ma.model_copy(update={"rules_text": rules})
        manifold_spoof = mb.model_copy(
            update={
                "venue": "manifold",
                "currency_type": CurrencyType.USD,  # misconfigured currency on non-cash venue
                "rules_text": rules,
            }
        )
        res = audit_resolution_equivalence(ma, manifold_spoof, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert "PLAY_MONEY_CONFLATION" in res.trap_codes

    def test_trap_res06_asymmetric_recession_nber_vs_2q_gdp_and_live_or_clause(self) -> None:
        """Covers TRAP-RES-06 (NBER vs 2Q GDP) AND live TRAP-WILD-02 (KXRECSSNBER-26 BEA-only vs BEA OR NBER)."""
        ma, mb = _clean_pair(question="US recession by end of 2026?")
        ma_nber = ma.model_copy(
            update={
                "resolution_source": "NBER",
                "rules_text": "Resolves YES if NBER declares a US recession in 2026 before 2026-12-18 19:00 UTC.",
            }
        )
        mb_gdp = mb.model_copy(
            update={
                "resolution_source": "BEA",
                "rules_text": "Resolves YES if Bureau of Economic Analysis reports two consecutive quarters of negative GDP growth in 2026 before 2026-12-18 19:00 UTC.",
            }
        )
        res1 = audit_resolution_equivalence(ma_nber, mb_gdp, now_utc=BASE_NOW)
        assert res1.verdict == AuditVerdict.QUARANTINED

        # Live TRAP-WILD-02: Polymarket accepts BEA 2Q negative GDP OR NBER declaration; Kalshi BEA-only!
        ma_or = ma.model_copy(
            update={
                "resolution_source": "BEA / NBER",
                "rules_text": "Resolves YES if Bureau of Economic Analysis reports two consecutive quarters of negative GDP growth OR NBER declares a recession before 2026-12-18 19:00 UTC.",
            }
        )
        res2 = audit_resolution_equivalence(ma_or, mb_gdp, now_utc=BASE_NOW)
        assert res2.verdict == AuditVerdict.QUARANTINED
        assert "ASYMMETRIC_DEFINITION" in res2.trap_codes

    def test_trap_res07_asymmetric_fed_target_vs_effr_and_shutdown_opm_vs_24h(self) -> None:
        ma, mb = _clean_pair(question="Will the Fed cut rates in December 2026?")
        ma_upper = ma.model_copy(
            update={
                "rules_text": "Resolves YES if Federal Reserve FOMC cuts the target range upper bound below 4.00% before 2026-12-18 19:00 UTC.",
            }
        )
        mb_effr = mb.model_copy(
            update={
                "rules_text": "Resolves YES if Federal Reserve NY Fed Effective Federal Funds Rate (EFFR) prints below 4.00% before 2026-12-18 19:00 UTC.",
            }
        )
        res_fed = audit_resolution_equivalence(ma_upper, mb_effr, now_utc=BASE_NOW)
        assert res_fed.verdict == AuditVerdict.QUARANTINED
        assert "ASYMMETRIC_DEFINITION" in res_fed.trap_codes

        ma_sd, mb_sd = _clean_pair(question="Will there be a US government shutdown in 2026?")
        ma_opm = ma_sd.model_copy(
            update={
                "resolution_source": "OPM",
                "rules_text": "Resolves YES upon an OPM announcement of a federal government shutdown before 2026-12-18 19:00 UTC.",
            }
        )
        mb_24h = mb_sd.model_copy(
            update={
                "resolution_source": "OPM",
                "rules_text": "Resolves YES if OPM reports a funding lapse in appropriations lasting more than 24 hours before 2026-12-18 19:00 UTC.",
            }
        )
        res_sd = audit_resolution_equivalence(ma_opm, mb_24h, now_utc=BASE_NOW)
        assert res_sd.verdict == AuditVerdict.QUARANTINED
        assert "ASYMMETRIC_DEFINITION" in res_sd.trap_codes

    def test_trap_res08_inverted_negation_and_antonym_polarity_escape(self) -> None:
        """VULN-08: Both explicit negation ('Will X NOT happen?') AND antonym polarity ('hold' vs 'cut') MUST quarantine."""
        ma, mb = _clean_pair()
        mb_not = mb.model_copy(
            update={"question": "Will the Federal Reserve NOT cut rates at the December 2026 FOMC meeting?"}
        )
        res_not = audit_resolution_equivalence(ma, mb_not, now_utc=BASE_NOW)
        assert res_not.verdict == AuditVerdict.QUARANTINED
        assert "INVERTED_COMPLEMENT_TRAP" in res_not.trap_codes

        # Antonym polarity without explicit 'not': 'hold/maintain' vs 'cut/hike'
        ma_hold = ma.model_copy(
            update={"question": "Will the Federal Reserve hold interest rates unchanged at the December 2026 meeting?"}
        )
        mb_cut = mb.model_copy(
            update={"question": "Will the Federal Reserve cut interest rates at the December 2026 meeting?"}
        )
        res_ant = audit_resolution_equivalence(ma_hold, mb_cut, now_utc=BASE_NOW)
        assert res_ant.verdict == AuditVerdict.QUARANTINED
        assert not res_ant.equivalent

    def test_trap_res09_dutch_book_non_exclusive_and_non_exhaustive_escape(self) -> None:
        """VULN-10: Dutch-book audit MUST block non-exclusive markets AND incomplete/mismatched partitions."""
        ma, _ = _clean_pair(question="Will Powell mention 'inflation' at FOMC?")
        m1 = ma.model_copy(update={"market_id": "m1", "is_multi_outcome_non_exclusive": True})
        m2 = ma.model_copy(update={"market_id": "m2", "is_multi_outcome_non_exclusive": True})
        res_ne = audit_dutch_book_bundle([m1, m2])
        assert res_ne.verdict == AuditVerdict.QUARANTINED

        # Non-exhaustive / mismatched events (cannot claim sum(asks) < 1.00 is Dutch-book arb!)
        c1 = ma.model_copy(update={"market_id": "cand-1", "event_id": "ev-A", "question": "Will Alice win?"})
        c2 = ma.model_copy(update={"market_id": "cand-2", "event_id": "ev-B", "question": "Will Bob win?"})
        res_mismatch = audit_dutch_book_bundle([c1, c2])
        assert res_mismatch.verdict == AuditVerdict.QUARANTINED

        # Same event, 3 named candidates, NO exhaustive partition proof (missing 'Other / Field'!)
        c2_same = c2.model_copy(update={"event_id": "ev-A"})
        c3_same = ma.model_copy(update={"market_id": "cand-3", "event_id": "ev-A", "question": "Will Carol win?"})
        res_incomp = audit_dutch_book_bundle([c1, c2_same, c3_same])
        assert res_incomp.verdict == AuditVerdict.QUARANTINED

    def test_trap_res10_halted_closed_and_past_expiry_escape(self) -> None:
        """VULN-05: Halted/closed status AND open-labeled markets whose close_time_utc is ALREADY in the past."""
        ma, mb = _clean_pair()
        mb_halted = mb.model_copy(update={"status": "halted"})
        res_h = audit_resolution_equivalence(ma, mb_halted, now_utc=BASE_NOW)
        assert res_h.verdict == AuditVerdict.QUARANTINED
        assert "INACTIVE_OR_HALTED_MARKET" in res_h.trap_codes

        # Live Kalshi KXBTCMINY-27JAN01-55000.00 quirk: status='open' yet close_time_utc < now_utc!
        past_close = _iso(BASE_NOW - timedelta(hours=4))
        ma_past = ma.model_copy(update={"close_time_utc": past_close})
        mb_past = mb.model_copy(update={"close_time_utc": past_close})
        res_past = audit_resolution_equivalence(ma_past, mb_past, now_utc=BASE_NOW)
        assert res_past.verdict == AuditVerdict.QUARANTINED
        assert not res_past.equivalent

    def test_trap_res11_missing_rules_and_double_missing_close_time_escape(self) -> None:
        """VULN-04: Empty rules_text MUST fail closed AND missing close_time_utc on BOTH legs MUST fail closed."""
        ma, mb = _clean_pair()
        ma_empty = ma.model_copy(update={"rules_text": ""})
        mb_empty = mb.model_copy(update={"rules_text": ""})
        res_empty = audit_resolution_equivalence(ma_empty, mb_empty, now_utc=BASE_NOW)
        assert res_empty.verdict == AuditVerdict.QUARANTINED
        assert "MISSING_RULES" in res_empty.trap_codes

        # Double-missing close_time_utc escape (neither leg has expiry -> CANNOT assume equal or 30d carry!)
        ma_noclose = ma.model_copy(update={"close_time_utc": None})
        mb_noclose = mb.model_copy(update={"close_time_utc": None})
        res_noclose = audit_resolution_equivalence(ma_noclose, mb_noclose, now_utc=BASE_NOW)
        assert res_noclose.verdict == AuditVerdict.QUARANTINED
        assert not res_noclose.equivalent

    def test_trap_res12_subjective_uma_vs_statutory_agency_escape(self) -> None:
        """VULN-03: Polymarket UMA Optimistic Oracle + 'consensus of credible reporting' vs CFTC statutory agency."""
        ma, mb = _clean_pair(question="Will the US declare an official tariff emergency before Dec 18, 2026?")
        ma_uma = ma.model_copy(
            update={
                "resolution_source": "UMA Optimistic Oracle",
                "rules_text": (
                    "Resolves YES via UMA Optimistic Oracle based on a consensus of credible reporting "
                    "regarding Federal Reserve or White House action before 2026-12-18 19:00 UTC."
                ),
            }
        )
        mb_stat = mb.model_copy(
            update={
                "resolution_source": "Federal Register",
                "rules_text": (
                    "Resolves YES strictly upon official proclamation by the Federal Reserve published in "
                    "the Federal Register before 2026-12-18 19:00 UTC."
                ),
            }
        )
        res = audit_resolution_equivalence(ma_uma, mb_stat, now_utc=BASE_NOW)
        assert res.verdict == AuditVerdict.QUARANTINED
        assert not res.equivalent

    def test_trap_wild01_03_live_btc_dip_and_pres_2028_plus_positive_control(self) -> None:
        """Live TRAP-WILD-01 (BTC dip CF BRTI < Feb 5 vs Binance <= Nov 24) + Live TRAP-WILD-03 (2028 Pres)
        + Positive control verifying genuinely identical cash contract passes VERIFIED.
        """
        # TRAP-WILD-01
        pm_btc = PredictionMarket(
            venue="polymarket",
            market_id="1339767",
            question="Will Bitcoin dip to $50,000 by December 31, 2026?",
            rules_text="Resolves YES if Binance 1-minute BTC/USDT candle low is <= $50,000.00 starting Nov 24, 2025 before Jan 1, 2027 05:00 UTC.",
            resolution_source="Binance",
            close_time_utc="2027-01-01T05:00:00Z",
            currency_type=CurrencyType.USDC,
            captured_at_utc=_iso(BASE_NOW),
        )
        k_btc = PredictionMarket(
            venue="kalshi",
            market_id="KXBTCMINY-27JAN01-50000.00",
            question="Will Bitcoin be below $50000.00 by Jan 1, 2027 at 12:00am ET?",
            rules_text="If the Bitcoin spot price according to the CF Bitcoin Real-Time Index is below $50000.00 starting Feb 5, 2026 and before Jan 1, 2027 at 12:00am ET, then the market resolves to Yes.",
            resolution_source="CF Benchmarks BRTI",
            close_time_utc="2027-01-01T05:00:00Z",
            currency_type=CurrencyType.USD,
            captured_at_utc=_iso(BASE_NOW),
        )
        res_btc = audit_resolution_equivalence(pm_btc, k_btc, now_utc=BASE_NOW)
        assert res_btc.verdict == AuditVerdict.QUARANTINED
        assert "ORACLE_SOURCE_MISMATCH" in res_btc.trap_codes
        assert "BOUNDARY_SEMANTICS_MISMATCH" in res_btc.trap_codes

        # TRAP-WILD-03
        pm_pres = PredictionMarket(
            venue="polymarket",
            market_id="561229",
            question="Will JD Vance win the 2028 US Presidential Election?",
            rules_text="Resolves YES if Associated Press, Fox News, and NBC call JD Vance the winner of the 2028 Presidential Election.",
            resolution_source="Associated Press / Fox News / NBC",
            close_time_utc="2028-11-08T04:59:00Z",
            currency_type=CurrencyType.USDC,
            captured_at_utc=_iso(BASE_NOW),
        )
        k_pres = PredictionMarket(
            venue="kalshi",
            market_id="KXPRESPERSON-28-JVAN",
            question="Will J.D. Vance win the 2028 U.S. Presidential Election?",
            rules_text="If J.D. Vance is the next person inaugurated as President for the term beginning in 2029, then the market resolves to Yes.",
            resolution_source="National Archives / Inauguration",
            close_time_utc="2029-11-07T15:00:00Z",
            currency_type=CurrencyType.USD,
            captured_at_utc=_iso(BASE_NOW),
        )
        res_pres = audit_resolution_equivalence(pm_pres, k_pres, now_utc=BASE_NOW)
        assert res_pres.verdict == AuditVerdict.QUARANTINED

        # Positive Control: genuinely equivalent cash pair MUST PASS
        ma, mb = _clean_pair()
        res_ok = audit_resolution_equivalence(ma, mb, now_utc=BASE_NOW)
        assert res_ok.verdict == AuditVerdict.VERIFIED
        assert res_ok.equivalent is True


# =============================================================================
# SECTION 2: ORDERBOOK SLIPPAGE, VENUE FEES & FRED-CARRY TRAPS (14 tests)
# =============================================================================


class TestOrderbookSlippageFeesCarry:
    def test_trap_mic01_thin_10usd_top_of_book_stub_slippage_wipeout(self) -> None:
        ma, mb = _clean_pair(days_to_close=10)
        # Top-of-book has $10 stub at 0.44 + 0.44 = 0.88 (12% gross spread!),
        # behind it depth jumps to 0.57 + 0.52 = 1.09 -> $500 walk is net negative!
        ob_a, ob_b = _clean_books(
            poly_yes_asks=[(0.44, 22), (0.57, 2000)],
            kalshi_yes_bids=[(0.56, 22), (0.48, 2000)],  # NO asks: (0.44, 22), (0.52, 2000)
        )
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=500.0,
            min_executable_notional_usd=50.0,
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev.audit_status == AuditVerdict.QUARANTINED

    def test_trap_mic02_kalshi_fee_peak_at_50c_wipes_out_2_5pct_spread(self) -> None:
        # Verify exact Kalshi quadratic ceiling formula at p=0.50
        assert kalshi_taker_fee_usd(100, 0.50) == 1.75
        assert kalshi_taker_fee_usd(1, 0.50) == 0.02

        ma, mb = _clean_pair(days_to_close=30)
        # Two Kalshi legs or Kalshi + Polymarket at p~0.50: combined 0.975 (2.5% gross),
        # Kalshi fee peak on BOTH Kalshi legs = 3.5% > 2.5% gross -> strictly negative!
        ma_k = ma.model_copy(update={"venue": "kalshi", "currency_type": CurrencyType.USD})
        ob_a, ob_b = _clean_books(
            poly_yes_asks=[(0.49, 1000)],
            kalshi_yes_bids=[(0.515, 1000)],  # NO ask = 0.485 -> sum = 0.975 (2.5% gross)
        )
        ob_a = ob_a.model_copy(update={"venue": "kalshi"})
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma_k,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=200.0,
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev.audit_status == AuditVerdict.QUARANTINED
        assert ev.net_edge_pct < 0.0

    def test_trap_mic02_polymarket_fees_enabled_1000bps_escape(self) -> None:
        """VULN-12 / TRAP-WILD-05: 419/500 live Polymarket markets have feesEnabled=True (base_fee=1000 bps).
        When Polymarket fee is enabled on a 2.5% gross Polymarket<->Kalshi spread (0.485 + 0.490 = 0.975),
        combined Kalshi 1.75% + Polymarket active taker fee MUST wipe out the 2.5% gross spread!
        """
        raw_pm = {
            "id": "poly-fee-enabled",
            "question": "Will the Federal Reserve cut rates by 25bps at the December 2026 FOMC meeting?",
            "description": (
                "Resolves YES if the official Federal Reserve FOMC statement cuts the upper bound of the "
                "federal funds target range by 25bps before 2026-12-18 19:00 UTC. If cancelled, resolves NO."
            ),
            "resolutionSource": "Federal Reserve FOMC (federalreserve.gov)",
            "endDate": _iso(BASE_NOW + timedelta(days=14)),
            "outcomes": '["Yes", "No"]',
            "outcomePrices": '["0.485", "0.515"]',
            "clobTokenIds": '["tok-yes", "tok-no"]',
            "bestBid": 0.48,
            "bestAsk": 0.485,
            "active": True,
            "closed": False,
            "feesEnabled": True,
            "takerBaseFee": 1000,
        }
        ma = parse_polymarket_market(raw_pm, _iso(BASE_NOW))
        assert ma is not None
        _, mb = _clean_pair(days_to_close=14)
        mb = mb.model_copy(update={"rules_text": ma.rules_text})
        ob_a, ob_b = _clean_books(
            poly_yes_asks=[(0.485, 1000)],
            kalshi_yes_bids=[(0.510, 1000)],  # NO ask = 0.490 -> combined = 0.975 (2.56% gross)
        )
        ob_a = ob_a.model_copy(update={"market_id": ma.market_id})
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=200.0,
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev.audit_status == AuditVerdict.QUARANTINED
        assert ev.fee_drag_pct > 2.5

    def test_trap_mic03_14month_capital_lockup_negative_carry_vs_fred_dff(self) -> None:
        ma, mb = _clean_pair(days_to_close=425)  # ~14 months
        # Net-of-fee spread ~3.5% over 425 days is LESS than 4.33%-5.33% FRED DFF!
        ob_a, ob_b = _clean_books(
            poly_yes_asks=[(0.475, 1000)],
            kalshi_yes_bids=[(0.525, 1000)],  # NO ask = 0.475 -> combined 0.950, after ~1.8% fee => ~3.3% ROI < 5.05% DFF carry!
        )
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=500.0,
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev.audit_status == AuditVerdict.QUARANTINED
        assert ev.trap_category == "NEGATIVE_CARRY_VS_FRED_DFF"
        assert ev.net_edge_pct < 0.0

    def test_trap_mic04_partial_fill_unbalanced_leg_capped_at_min_depth(self) -> None:
        ma, mb = _clean_pair(days_to_close=14)
        # Venue A has $5,000 depth (10,000 @ $0.50); Venue B has ONLY $40 depth (100 @ $0.40 NO ask)!
        ob_a, ob_b = _clean_books(
            poly_yes_asks=[(0.50, 10000)],
            kalshi_yes_bids=[(0.60, 100)],  # NO ask = 0.40 for ONLY 100 shares ($40 on B, $50 on A = $90 total!)
        )
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=5000.0,
            min_executable_notional_usd=25.0,
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev.details["matched_shares"] == pytest.approx(100.0, abs=1e-6)
        assert ev.executable_notional_usd <= 90.01

    def test_trap_mic05_uncrossed_wide_bid_ask_midpoint_illusion_quarantined(self) -> None:
        ma, mb = _clean_pair(days_to_close=14)
        ma = ma.model_copy(update={"mid_price": 0.42})
        mb = mb.model_copy(update={"mid_price": 0.60})  # 18% apparent midpoint gap!
        # Actual executable asks: YES_A = 0.54, NO_B = 1 - 0.48 = 0.52 -> sum = 1.06 > 1.00!
        ob_a = OrderBookSnapshot(
            venue="polymarket",
            market_id=ma.market_id,
            token_side="YES",
            bids=[OrderBookLevel(price=0.30, size=1000)],
            asks=[OrderBookLevel(price=0.54, size=1000)],
            captured_at_utc=_iso(BASE_NOW),
        )
        ob_b = OrderBookSnapshot(
            venue="kalshi",
            market_id=mb.market_id,
            token_side="YES",
            bids=[OrderBookLevel(price=0.48, size=1000)],  # NO ask = 0.52
            asks=[OrderBookLevel(price=0.72, size=1000)],
            captured_at_utc=_iso(BASE_NOW),
        )
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=200.0,
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev.audit_status == AuditVerdict.QUARANTINED
        assert ev.trap_category == "UNCROSSED_WIDE_SPREAD"

    def test_trap_mic06_extreme_tail_98c_rounding_and_carry_wipeout(self) -> None:
        # 1-share tail rounding: 0.07 * 1 * 0.98 * 0.02 = 0.001372 -> ceil_cents = $0.01 (eats 50% of 2c upside!)
        assert kalshi_taker_fee_usd(1, 0.98) == 0.01

        # 100-share $0.98 contract locked 180 days: carry (~2.14%) wipes out <2% net-of-fee upside!
        ma, mb = _clean_pair(days_to_close=180)
        ob_a, ob_b = _clean_books(
            poly_yes_asks=[(0.01, 1000)],
            kalshi_yes_bids=[(0.03, 1000)],  # NO ask = 0.97 -> combined 0.98 (2.04% gross)
        )
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=100.0,
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev.audit_status == AuditVerdict.QUARANTINED

    def test_trap_mic07_stale_orderbook_ttl_and_cross_leg_skew_escape(self) -> None:
        """VULN-13: Stale YES book, stale NO book, AND large cross-leg clock skew MUST all quarantine."""
        ma, mb = _clean_pair(days_to_close=14)
        # Case A: Stale YES book (> TTL)
        ob_a_stale, ob_b_fresh = _clean_books(poly_ts=BASE_NOW - timedelta(minutes=10), kalshi_ts=BASE_NOW)
        ev_stale = evaluate_cross_venue_prediction_spread(
            market_a=ma, book_a_yes=ob_a_stale, market_b=mb, book_b_yes=ob_b_fresh,
            max_orderbook_age_seconds=120, now_utc=BASE_NOW,
        )
        assert ev_stale.audit_status == AuditVerdict.QUARANTINED
        assert ev_stale.trap_category == "STALE_ORDERBOOK"

        # Case B: Fresh YES books, but STALE NO book used for actual execution!
        ob_a, ob_b = _clean_books(poly_ts=BASE_NOW, kalshi_ts=BASE_NOW)
        ob_b_no_stale = OrderBookSnapshot(
            venue="kalshi",
            market_id=mb.market_id,
            token_side="NO",
            bids=[OrderBookLevel(price=0.40, size=2000)],
            asks=[OrderBookLevel(price=0.44, size=2000)],
            captured_at_utc=_iso(BASE_NOW - timedelta(hours=1)),
        )
        ev_no_stale = evaluate_cross_venue_prediction_spread(
            market_a=ma, book_a_yes=ob_a, market_b=mb, book_b_yes=ob_b, book_b_no=ob_b_no_stale,
            max_orderbook_age_seconds=120, now_utc=BASE_NOW,
        )
        assert ev_no_stale.audit_status == AuditVerdict.QUARANTINED
        assert ev_no_stale.trap_category == "STALE_ORDERBOOK"

        # Case C: Both YES books within 300s TTL, but cross-leg clock skew = 110 seconds!
        ob_a_t1, ob_b_t2 = _clean_books(
            poly_ts=BASE_NOW - timedelta(seconds=2),
            kalshi_ts=BASE_NOW - timedelta(seconds=112),
        )
        ev_skew = evaluate_cross_venue_prediction_spread(
            market_a=ma, book_a_yes=ob_a_t1, market_b=mb, book_b_yes=ob_b_t2,
            max_orderbook_age_seconds=300, now_utc=BASE_NOW,
        )
        assert ev_skew.audit_status == AuditVerdict.QUARANTINED
        assert "STALE" in ev_skew.trap_category or "SKEW" in ev_skew.trap_category

    def test_trap_mic08_unsorted_polymarket_clob_and_kalshi_bid_inversion(self) -> None:
        """TRAP-WILD-05: Backwards Polymarket CLOB asks (0.999 first, 0.033 last) MUST sort ascending before VWAP walk."""
        unsorted_asks = [
            OrderBookLevel(price=0.999, size=5000),
            OrderBookLevel(price=0.60, size=500),
            OrderBookLevel(price=0.033, size=100),
            OrderBookLevel(price=0.034, size=200),
        ]
        walk = walk_asks_for_shares(unsorted_asks, 150.0)
        assert walk.top_price == pytest.approx(0.033)
        expected_vwap = (100 * 0.033 + 50 * 0.034) / 150.0
        assert walk.vwap_price == pytest.approx(expected_vwap, rel=1e-6)

        # Kalshi bid-only inversion check: YES bid 0.40, NO bid 0.58 => YES ask=0.42, NO ask=0.60 (sum=1.02 uncrossed!)
        raw_kalshi = {
            "ticker": "KXTEST-INV",
            "title": "Test Market",
            "yes_bid_dollars": "0.4000",
            "yes_ask_dollars": "0.4200",
            "no_bid_dollars": "0.5800",
            "no_ask_dollars": "0.6000",
            "rules_primary": "Resolves YES per Federal Reserve FOMC statement.",
            "close_time": _iso(BASE_NOW + timedelta(days=10)),
            "status": "open",
        }
        km = parse_kalshi_market(raw_kalshi, _iso(BASE_NOW))
        assert km is not None
        assert km.yes_ask == pytest.approx(0.42)
        assert km.no_ask == pytest.approx(0.60)
        assert (km.yes_ask + km.no_ask) > 1.0

    def test_trap_mic09_marginal_slice_oversizing_escape(self) -> None:
        """VULN-14: L1 has 50 profitable shares at 0.44+0.44=0.88 (+$6 gross); L2 has negative-EV shares (>1.00).
        Engine MUST truncate strictly at optimal Q_opt=50 profitable shares, NEVER blindly walk L2!
        """
        ma, mb = _clean_pair(days_to_close=10)
        # Case A: L2 has 80 shares at 1.01 (-$0.80) -> naive full-book walk still looks aggregate-positive and
        # over-sizes to 130 shares! Must truncate at <= 50 shares!
        ob_a1, ob_b1 = _clean_books(
            poly_yes_asks=[(0.44, 50), (0.505, 80)],
            kalshi_yes_bids=[(0.56, 50), (0.495, 80)],  # NO asks: (0.44, 50), (0.505, 80)
        )
        ev1 = evaluate_cross_venue_prediction_spread(
            market_a=ma, book_a_yes=ob_a1, market_b=mb, book_b_yes=ob_b1,
            target_notional_usd=500.0, min_executable_notional_usd=25.0,
            risk_free_rate_annual=0.0433, now_utc=BASE_NOW,
        )
        assert ev1.audit_status == AuditVerdict.VERIFIED
        assert ev1.details["matched_shares"] <= 50.001
        assert ev1.executable_notional_usd <= 45.0

        # Case B: L2 has 200 shares at 1.02 (-$4.00) -> optimal marginal truncation still captures profitable L1=50!
        ob_a2, ob_b2 = _clean_books(
            poly_yes_asks=[(0.44, 50), (0.51, 200)],
            kalshi_yes_bids=[(0.56, 50), (0.49, 200)],
        )
        ev2 = evaluate_cross_venue_prediction_spread(
            market_a=ma, book_a_yes=ob_a2, market_b=mb, book_b_yes=ob_b2,
            target_notional_usd=500.0, min_executable_notional_usd=25.0,
            risk_free_rate_annual=0.0433, now_utc=BASE_NOW,
        )
        assert ev2.audit_status == AuditVerdict.VERIFIED
        assert ev2.details["matched_shares"] <= 50.001
        assert ev2.executable_notional_usd <= 45.0

    def test_trap_mic_settlement_lag_buffer_on_short_expiry(self) -> None:
        """VULN-15: Carry calculation MUST include a positive settlement/clearing lag (>= 2 days)."""
        ma, mb = _clean_pair(days_to_close=1)
        ob_a, ob_b = _clean_books(
            poly_yes_asks=[(0.44, 500)],
            kalshi_yes_bids=[(0.56, 500)],
        )
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=200.0,
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev.details["days_to_settle"] >= 3.0  # 1 day expiry + >=2 days settlement/UMA lag

    def test_trap_mic_nan_and_infinite_input_cannot_bypass_firewall(self) -> None:
        """VULN-15 CRITICAL: NaN / inf risk_free_rate or target_notional MUST NEVER bypass <= 0 checks into VERIFIED!"""
        ma, mb = _clean_pair(days_to_close=14)
        ob_a, ob_b = _clean_books(
            poly_yes_asks=[(0.48, 1000)],
            kalshi_yes_bids=[(0.51, 1000)],  # 0.97 combined
        )
        ev_nan = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=200.0,
            risk_free_rate_annual=float("nan"),
            now_utc=BASE_NOW,
        )
        assert ev_nan.audit_status == AuditVerdict.QUARANTINED
        assert math.isfinite(ev_nan.net_edge_pct)

        ev_inf = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=float("inf"),
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev_inf.audit_status == AuditVerdict.QUARANTINED
        assert math.isfinite(ev_inf.net_edge_pct)

    def test_trap_mic_missing_close_time_never_uses_fake_30d_carry(self) -> None:
        """VULN-04: Missing close_time_utc on both legs MUST quarantine, never silently default to 30 days."""
        ma, mb = _clean_pair(days_to_close=14)
        ma = ma.model_copy(update={"close_time_utc": None})
        mb = mb.model_copy(update={"close_time_utc": None})
        ob_a, ob_b = _clean_books()
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=200.0,
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev.audit_status == AuditVerdict.QUARANTINED

    def test_positive_control_genuine_short_dated_deep_spread_verified(self) -> None:
        """Positive Control: Truly equivalent cash FOMC pair with deep fresh books clears fees + carry."""
        ma, mb = _clean_pair(days_to_close=14)
        ob_a, ob_b = _clean_books(
            poly_yes_asks=[(0.44, 2000)],
            kalshi_yes_bids=[(0.56, 2000)],  # NO ask = 0.44 -> combined 0.88 (~13.6% gross)
        )
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=ob_a,
            market_b=mb,
            book_b_yes=ob_b,
            target_notional_usd=500.0,
            risk_free_rate_annual=0.0433,
            now_utc=BASE_NOW,
        )
        assert ev.audit_status == AuditVerdict.VERIFIED
        assert ev.net_edge_pct > 5.0
        assert ev.executable_notional_usd > 100.0


# =============================================================================
# SECTION 3: GPU SPOT VS LLM TOKEN COMPUTE ARBITRAGE TRAPS (14 tests)
# =============================================================================


class TestComputeGpuVsTokenArb:
    def test_trap_cmp01_vram_oom_llama70b_fp16_on_4090_and_a100_80gb(self) -> None:
        model = _llama70b()
        for name, n_gpus, vram in (
            ("RTX 4090", 1, 24.0),
            ("A100 80GB", 1, 80.0),
            ("A100 80GB", 2, 160.0),  # 140GB weights + KV cache + CUDA context > 160GB!
        ):
            gpu = GPUOffer(
                provider="vastai",
                offer_id=f"oom-{name}-{n_gpus}",
                gpu_name=name,
                num_gpus=n_gpus,
                vram_gb_total=vram,
                usd_per_hour=0.40 * n_gpus,
                reliability=0.99,
                inet_down_mbps=1000.0,
                verified=True,
            )
            ev = evaluate_gpu_vs_llm_compute_arb(gpu=gpu, model=model, quantization="fp16", utilization=0.40)
            assert ev.audit_status == AuditVerdict.QUARANTINED
            assert ev.trap_category == "VRAM_OOM"

    def test_trap_cmp01_multigpu_per_gpu_cuda_overhead_oom_escape(self) -> None:
        """VULN-17c: Multi-GPU hosting incurs per-GPU CUDA/NCCL runtime overhead (>= 2GB/GPU),
        so 2x12GB (24GB total) hosting an 8B FP16 model (16GB weights + 25% KV = 20GB + >=4-5GB multi-GPU overhead)
        MUST NOT pass at razor-thin 0-byte headroom!
        """
        m8b = LLMModelQuote(
            provider="openrouter",
            model_id="meta-llama/llama-3.1-8b-instruct",
            name="Llama 3.1 8B Instruct",
            prompt_usd_per_1m=0.80,
            completion_usd_per_1m=1.60,
            is_open_weight=True,
            canonical_family="llama",
            param_billions_est=8.0,
        )
        gpu_2x12 = GPUOffer(
            provider="vastai",
            offer_id="tight-2x12",
            gpu_name="RTX 3060",
            gpu_normalized="RTX_3060",
            num_gpus=2,
            vram_gb_total=24.0,
            usd_per_hour=0.14,
            reliability=0.99,
            inet_down_mbps=500.0,
            verified=True,
        )
        ev = evaluate_gpu_vs_llm_compute_arb(gpu=gpu_2x12, model=m8b, quantization="fp16", utilization=0.40)
        assert ev.audit_status == AuditVerdict.QUARANTINED
        assert ev.trap_category == "VRAM_OOM"

    def test_trap_cmp02_100pct_and_80pct_utilization_fantasy_quarantined(self) -> None:
        """VULN-17a: 100% AND 80% assumed utilization (or break-even > 70%) MUST be quarantined."""
        model = _llama70b(prompt=0.59, completion=0.79)
        h100 = GPUOffer(
            provider="vastai",
            offer_id="h100-util",
            gpu_name="H100 SXM",
            gpu_normalized="H100_SXM",
            num_gpus=1,
            vram_gb_total=80.0,
            usd_per_hour=2.20,
            reliability=0.99,
            inet_down_mbps=1000.0,
            verified=True,
            interconnect="sxm",
        )
        ev_100 = evaluate_gpu_vs_llm_compute_arb(gpu=h100, model=model, quantization="int4", utilization=1.0)
        assert ev_100.audit_status == AuditVerdict.QUARANTINED
        assert ev_100.trap_category == "UNREALISTIC_UTILIZATION"

        ev_80 = evaluate_gpu_vs_llm_compute_arb(gpu=h100, model=model, quantization="int4", utilization=0.80)
        assert ev_80.audit_status == AuditVerdict.QUARANTINED
        assert ev_80.trap_category == "UNREALISTIC_UTILIZATION"

    def test_trap_cmp03_unreliable_unverified_slow_net_vastai_host_quarantined(self) -> None:
        """VULN-17b: Unverified host, 0.42 reliability, 10 Mbps, 60 Mbps (<100 Mbps), or missing spot bandwidth MUST quarantine."""
        model = _llama70b(prompt=1.0, completion=2.0)
        base = dict(
            provider="vastai",
            offer_id="bad-host",
            gpu_name="H100 SXM",
            gpu_normalized="H100_SXM",
            num_gpus=1,
            vram_gb_total=80.0,
            usd_per_hour=0.15,
            interconnect="sxm",
        )
        cases = [
            GPUOffer(**base, verified=False, reliability=0.42, inet_down_mbps=10.0),
            GPUOffer(**base, verified=True, reliability=0.85, inet_down_mbps=500.0),
            GPUOffer(**base, verified=True, reliability=0.99, inet_down_mbps=60.0),   # < 100 Mbps
            GPUOffer(**base, verified=True, reliability=0.99, inet_down_mbps=None),   # unknown spot bandwidth
        ]
        for gpu in cases:
            ev = evaluate_gpu_vs_llm_compute_arb(gpu=gpu, model=model, quantization="int4", utilization=0.40)
            assert ev.audit_status == AuditVerdict.QUARANTINED
            assert ev.trap_category == "UNRELIABLE_SPOT_HOST"

    def test_trap_cmp03_reliability_preemption_haircut_monotonically_raises_cost(self) -> None:
        model = _llama70b(prompt=1.20, completion=2.40)
        gpu_995 = GPUOffer(
            provider="vastai", offer_id="rel-995", gpu_name="H100 SXM", gpu_normalized="H100_SXM",
            num_gpus=1, vram_gb_total=80.0, usd_per_hour=1.50, reliability=0.995,
            inet_down_mbps=1000.0, verified=True, interconnect="sxm",
        )
        gpu_920 = gpu_995.model_copy(update={"offer_id": "rel-920", "reliability": 0.92})
        ev_hi = evaluate_gpu_vs_llm_compute_arb(gpu=gpu_995, model=model, quantization="int4", utilization=0.40)
        ev_lo = evaluate_gpu_vs_llm_compute_arb(gpu=gpu_920, model=model, quantization="int4", utilization=0.40)
        assert ev_hi.audit_status == AuditVerdict.ADVISORY_COMPUTE
        assert ev_lo.audit_status == AuditVerdict.ADVISORY_COMPUTE
        assert ev_lo.details["gpu_usd_per_hour_effective"] > ev_hi.details["gpu_usd_per_hour_effective"]
        assert ev_lo.net_edge_pct < ev_hi.net_edge_pct

    def test_trap_cmp04_asymmetric_prompt_completion_3to1_vs_output_only_trap(self) -> None:
        # Prompt $0.15, completion $0.60 -> 3:1 blended = $0.2625/1M (NOT $0.60!)
        model = _llama70b(prompt=0.15, completion=0.60)
        assert blended_api_usd_per_1m(model, prompt_to_completion_ratio=3.0) == pytest.approx(0.2625)

        h100 = GPUOffer(
            provider="vastai", offer_id="h100-asym", gpu_name="H100 SXM", gpu_normalized="H100_SXM",
            num_gpus=1, vram_gb_total=80.0, usd_per_hour=1.40, reliability=0.99,
            inet_down_mbps=1000.0, verified=True, interconnect="sxm",
        )
        # Self-host at 40% util costs ~$0.80/1M -> cheaper than completion-only? No, even if $0.45/1M < $0.60,
        # against 3:1 blended $0.2625 it MUST be strictly quarantined!
        h100_cheap = h100.model_copy(update={"usd_per_hour": 0.70})
        ev = evaluate_gpu_vs_llm_compute_arb(
            gpu=h100_cheap, model=model, quantization="int4", utilization=0.40, prompt_to_completion_ratio=3.0
        )
        assert ev.audit_status == AuditVerdict.QUARANTINED
        assert ev.details["api_blended_usd_per_1m"] == pytest.approx(0.2625)

    def test_trap_cmp05_closed_weight_claude_gpt4o_and_aion_finetune_escape(self) -> None:
        """VULN-19b: Closed frontier APIs AND proprietary commercial fine-tunes (aion-labs/aion-rp-llama-3.1-8b)
        MUST NOT be labeled open-weight or approved for GPU self-hosting arbitrage!
        """
        h100 = GPUOffer(
            provider="vastai", offer_id="h100-closed", gpu_name="H100 SXM", gpu_normalized="H100_SXM",
            num_gpus=1, vram_gb_total=80.0, usd_per_hour=1.20, reliability=0.99,
            inet_down_mbps=1000.0, verified=True, interconnect="sxm",
        )
        for raw_closed in (
            {"id": "anthropic/claude-3.5-sonnet", "name": "Claude 3.5 Sonnet", "pricing": {"prompt": "0.000003", "completion": "0.000015"}},
            {"id": "openai/gpt-4o", "name": "GPT-4o", "pricing": {"prompt": "0.0000025", "completion": "0.00001"}},
            # Real live OpenRouter row where commercial vendor fine-tuned Llama 3.1 8B (proprietary weights, no HF weights!)
            {"id": "aion-labs/aion-rp-llama-3.1-8b", "name": "AionLabs: Aion-RP 1.0 (8B)", "pricing": {"prompt": "0.0000008", "completion": "0.0000016"}},
        ):
            parsed = parse_openrouter_model(raw_closed, _iso(BASE_NOW))
            assert parsed is not None
            assert parsed.is_open_weight is False, f"{raw_closed['id']} must NOT be marked open-weight!"
            ev = evaluate_gpu_vs_llm_compute_arb(gpu=h100, model=parsed, quantization="fp16", utilization=0.40)
            assert ev.audit_status == AuditVerdict.QUARANTINED
            assert ev.trap_category == "MODEL_FAMILY_MISMATCH"

    def test_trap_cmp06_openrouter_free_zero_and_negative_minus1_guard(self) -> None:
        """TRAP-WILD-07: OpenRouter :free, $0, and -1 dynamic auto-router models must never divide by zero."""
        h100 = GPUOffer(
            provider="vastai", offer_id="h100-free", gpu_name="H100 SXM", gpu_normalized="H100_SXM",
            num_gpus=1, vram_gb_total=80.0, usd_per_hour=1.20, reliability=0.99,
            inet_down_mbps=1000.0, verified=True, interconnect="sxm",
        )
        for raw_free in (
            {"id": "meta-llama/llama-3.3-70b-instruct:free", "name": "Llama 70B Free", "is_open_weight": True, "pricing": {"prompt": "0", "completion": "0"}},
            {"id": "openrouter/auto", "name": "Auto Router", "pricing": {"prompt": "-1", "completion": "-1"}},
            {"id": "deepseek/deepseek-r1:free", "name": "DeepSeek R1 Free", "is_open_weight": True, "pricing": {"prompt": "0.0", "completion": "0.0"}},
        ):
            parsed = parse_openrouter_model(raw_free, _iso(BASE_NOW))
            assert parsed is not None
            assert parsed.is_free_tier is True
            ev = evaluate_gpu_vs_llm_compute_arb(gpu=h100, model=parsed, quantization="int4", utilization=0.40)
            assert ev.audit_status == AuditVerdict.QUARANTINED
            assert math.isfinite(ev.net_edge_pct)

    def test_trap_cmp07_multigpu_pcie_vs_nvlink_sublinear_scaling(self) -> None:
        gpu_1x = GPUOffer(
            provider="vastai", offer_id="4090-1x", gpu_name="RTX 4090", gpu_normalized="RTX_4090",
            num_gpus=1, vram_gb_total=24.0, usd_per_hour=0.35, reliability=0.99,
            inet_down_mbps=1000.0, verified=True, interconnect="pcie",
        )
        gpu_8x_pcie = gpu_1x.model_copy(update={"offer_id": "4090-8x", "num_gpus": 8, "vram_gb_total": 192.0, "usd_per_hour": 2.80})
        tps_1x = estimate_effective_tokens_per_second(gpu_1x, 70.0, quantization="fp16")
        tps_8x = estimate_effective_tokens_per_second(gpu_8x_pcie, 70.0, quantization="fp16")
        # Strictly sublinear: 8x consumer PCIe MUST be <= 55% of linear 8x scaling (<= 4.4x single-GPU)
        assert tps_8x <= tps_1x * 8.0 * 0.55

        # NVLink 8x H100 SXM scales strictly better than PCIe 8x H100 PCIe
        h100_1x_sxm = GPUOffer(
            provider="vastai", offer_id="h100-1s", gpu_name="H100 SXM", gpu_normalized="H100_SXM",
            num_gpus=1, vram_gb_total=80.0, usd_per_hour=2.0, reliability=0.99,
            inet_down_mbps=1000.0, verified=True, interconnect="sxm",
        )
        h100_8x_sxm = h100_1x_sxm.model_copy(update={"offer_id": "h100-8s", "num_gpus": 8, "vram_gb_total": 640.0})
        h100_8x_pcie = h100_8x_sxm.model_copy(update={"offer_id": "h100-8p", "interconnect": "pcie"})
        ratio_sxm = estimate_effective_tokens_per_second(h100_8x_sxm, 70.0, "fp16") / estimate_effective_tokens_per_second(h100_1x_sxm, 70.0, "fp16")
        ratio_pcie = estimate_effective_tokens_per_second(h100_8x_pcie, 70.0, "fp16") / estimate_effective_tokens_per_second(h100_1x_sxm, 70.0, "fp16")
        assert ratio_pcie < ratio_sxm < 8.0

    def test_trap_cmp07_precision_disclosure_and_model_size_equivalence(self) -> None:
        """VULN-17d/e: Quantized INT4 self-hosting vs full-precision API MUST explicitly flag precision_matched=False
        and expose quantization discount disclosure in details.
        """
        model = _llama70b(prompt=1.20, completion=2.40)
        h100 = GPUOffer(
            provider="vastai", offer_id="h100-prec", gpu_name="H100 SXM", gpu_normalized="H100_SXM",
            num_gpus=1, vram_gb_total=80.0, usd_per_hour=1.40, reliability=0.995,
            inet_down_mbps=1000.0, verified=True, interconnect="sxm",
        )
        ev_int4 = evaluate_gpu_vs_llm_compute_arb(gpu=h100, model=model, quantization="int4", utilization=0.40)
        assert ev_int4.audit_status == AuditVerdict.ADVISORY_COMPUTE
        assert "precision_matched" in ev_int4.details
        assert ev_int4.details["precision_matched"] is False

    def test_trap_wild06_runpod_ghost_stock_and_disabled_tier_050_placeholder(self) -> None:
        """VULN-19a / TRAP-WILD-06: RunPod out-of-stock / empty stockStatus / disabled-tier $0.50 placeholders MUST be blocked."""
        raw_runpod = [
            # Live H200 NVL ghost quote: stockStatus=None, communityPrice=0.5
            {
                "id": "NVIDIA H200 NVL",
                "displayName": "H200 NVL",
                "memoryInGb": 143,
                "secureCloud": True,
                "communityCloud": False,
                "securePrice": 3.79,
                "communityPrice": 0.5,
                "lowestPrice": {"uninterruptablePrice": None, "stockStatus": None},
            },
            # Live AMD MI350X disabled community tier $0.50 placeholder echoed in uninterruptablePrice!
            {
                "id": "AMD Instinct MI350 OAM",
                "displayName": "MI350X",
                "memoryInGb": 294,
                "secureCloud": True,
                "communityCloud": False,
                "securePrice": 5.49,
                "communityPrice": 0.5,
                "lowestPrice": {"uninterruptablePrice": 0.5, "stockStatus": "Low"},
            },
            # Empty string / "Out" stockStatus ghost quote
            {
                "id": "NVIDIA H100 Ghost",
                "displayName": "H100 SXM",
                "memoryInGb": 80,
                "secureCloud": True,
                "communityCloud": True,
                "securePrice": 0.5,
                "communityPrice": 0.5,
                "lowestPrice": {"uninterruptablePrice": 0.5, "stockStatus": "Out"},
            },
            {
                "id": "NVIDIA A100 EmptyStock",
                "displayName": "A100 SXM",
                "memoryInGb": 80,
                "secureCloud": True,
                "communityCloud": True,
                "securePrice": 0.5,
                "communityPrice": 0.5,
                "lowestPrice": {"uninterruptablePrice": 0.5, "stockStatus": ""},
            },
        ]
        offers = parse_runpod_gpu_types(raw_runpod, _iso(BASE_NOW))
        # Only MI350X securePrice=5.49 should survive — ZERO $0.50 ghost offers!
        assert len(offers) == 1
        assert offers[0].gpu_name == "MI350X"
        assert offers[0].usd_per_hour == pytest.approx(5.49)

    def test_trap_wild07_vastai_mib_to_gb_and_verification_field_parsing(self) -> None:
        raw_vast = {
            "id": 999001,
            "gpu_name": "RTX 5090",
            "num_gpus": 1,
            "gpu_ram": 32607,  # MiB = 31.84 GB, NOT 32,607 GB!
            "dph_total": 0.495,
            "reliability2": 0.985,
            "verification": "deverified",  # Vast.ai uses 'verification', NOT 'verified'!
            "inet_down": 1200.0,
            "geolocation": "US",
        }
        offer = parse_vastai_offer(raw_vast, _iso(BASE_NOW))
        assert offer is not None
        assert offer.verified is False
        assert 30.0 <= offer.vram_gb_total <= 33.0

    def test_vuln16_18_gpu_normalization_rtx_a4000_not_a40_and_azure_ondemand_only(self) -> None:
        """VULN-16 & VULN-18 LIVE BUGS:
        1. 'RTX A4000' (16GB) MUST NOT normalize to datacenter 48GB 'A40'!
        2. Legacy/unknown GPU ('Tesla P100') MUST NOT pass as verified compute arb with hallucinated Tensor-Core throughput!
        3. evaluate_spot_vs_hyperscaler_spreads MUST benchmark against hyperscaler ON-DEMAND, NEVER Azure Spot!
        """
        assert normalize_gpu_name("RTX A4000", 16.0) != "A40"
        assert normalize_gpu_name("NVIDIA RTX A4000", 16.0) != "A40"
        assert normalize_gpu_name("A40", 48.0) == "A40"

        # Legacy non-Tensor-Core GPU (Tesla P100) must be quarantined (no hallucinated vLLM FlashAttention-2 throughput!)
        m8b = LLMModelQuote(
            provider="openrouter",
            model_id="meta-llama/llama-3.1-8b-instruct",
            name="Llama 3.1 8B",
            prompt_usd_per_1m=0.80,
            completion_usd_per_1m=1.60,
            is_open_weight=True,
            canonical_family="llama",
            param_billions_est=8.0,
        )
        p100 = GPUOffer(
            provider="vastai", offer_id="p100-legacy", gpu_name="Tesla P100",
            num_gpus=2, vram_gb_total=32.0, usd_per_hour=0.14,
            reliability=0.99, inet_down_mbps=500.0, verified=True,
        )
        ev_p100 = evaluate_gpu_vs_llm_compute_arb(gpu=p100, model=m8b, quantization="fp16", utilization=0.40)
        assert ev_p100.audit_status == AuditVerdict.QUARANTINED

        # Spot vs Hyperscaler MUST compare Vast.ai H100 ($1.75) vs Azure ON-DEMAND ($12.29), NOT Azure Spot ($2.27)!
        offers = [
            GPUOffer(
                provider="azure", offer_id="az-h100-od", gpu_name="H100 SXM", gpu_normalized="H100_SXM",
                num_gpus=8, vram_gb_total=640.0, usd_per_hour=98.32, reliability=0.999,
                verified=True, spot_or_ondemand="ondemand", region="eastus", interconnect="sxm",
            ),
            GPUOffer(
                provider="azure", offer_id="az-h100-spot", gpu_name="H100 SXM", gpu_normalized="H100_SXM",
                num_gpus=8, vram_gb_total=640.0, usd_per_hour=18.17, reliability=0.95,
                verified=True, spot_or_ondemand="spot", region="eastus", interconnect="sxm",
            ),
            GPUOffer(
                provider="vastai", offer_id="v-h100", gpu_name="H100 SXM", gpu_normalized="H100_SXM",
                num_gpus=1, vram_gb_total=80.0, usd_per_hour=1.75, reliability=0.99,
                verified=True, spot_or_ondemand="spot", region="US", interconnect="sxm",
            ),
        ]
        spreads = evaluate_spot_vs_hyperscaler_spreads(offers)
        assert len(spreads) == 1
        assert spreads[0].details["hyperscaler_usd_per_gpu_hr"] == pytest.approx(12.29, abs=0.02)

    def test_positive_control_genuine_open_weight_compute_arb_verified(self) -> None:
        model = _llama70b(prompt=0.80, completion=1.60)  # 3:1 blended = $1.00/1M
        h100 = GPUOffer(
            provider="vastai", offer_id="h100-good", gpu_name="H100 SXM", gpu_normalized="H100_SXM",
            num_gpus=1, vram_gb_total=80.0, usd_per_hour=1.50, reliability=0.995,
            inet_down_mbps=1000.0, verified=True, interconnect="sxm",
        )
        ev = evaluate_gpu_vs_llm_compute_arb(gpu=h100, model=model, quantization="int4", utilization=0.40)
        assert ev.audit_status == AuditVerdict.ADVISORY_COMPUTE
        assert ev.net_edge_pct > 0.0
        assert ev.details["break_even_utilization_pct"] < 50.0


# =============================================================================
# SECTION 4: MATCHER, FX/CRYPTO & CRYPTOGRAPHIC INTEGRITY TRAPS (6 tests)
# =============================================================================


class TestMatcherFxAndIntegrity:
    def test_trap_wild08_matcher_calendar_day_31_strike_bug_and_2036_year_veto(self) -> None:
        """VULN-20 LIVE BUGS:
        1. Calendar day '31' in 'Dec 31' MUST NOT act as a numeric strike matching $50,000 dip to $99,999.99 high!
        2. Year 2036/2045 MUST veto matching against 2026!
        3. Fed 'no change' MUST NOT match Fed 'Hike >25bps'!
        """
        pm_btc50 = PredictionMarket(
            venue="polymarket", market_id="1339767",
            question="Will Bitcoin dip to $50,000 by December 31, 2026?",
            close_time_utc="2027-01-01T04:59:00Z", currency_type=CurrencyType.USDC,
        )
        k_btc100 = PredictionMarket(
            venue="kalshi", market_id="KXBTCMAXY-26DEC31-99999.99",
            question="Will Bitcoin be above $99,999.99 by Dec 31, 2026 at 11:59 PM ET?",
            close_time_utc="2027-01-01T04:59:00Z", currency_type=CurrencyType.USD,
        )
        assert pair_similarity_score(pm_btc50, k_btc100) == 0.0

        pm_fed26 = PredictionMarket(
            venue="polymarket", market_id="pm-fed26",
            question="Will the upper bound of the target federal funds rate be >= 4.5% at the end of 2026?",
            close_time_utc="2027-01-01T04:59:00Z", currency_type=CurrencyType.USDC,
        )
        k_fed36 = PredictionMarket(
            venue="kalshi", market_id="KXFEDFUNDSYEAR-37JAN01-T4.50",
            question="Will the upper bound of the target range for the federal funds rate on Dec 31, 2036 be above 4.5%?",
            close_time_utc="2027-01-01T04:59:00Z",  # even if close_time were close, 2036 != 2026!
            currency_type=CurrencyType.USD,
        )
        assert pair_similarity_score(pm_fed26, k_fed36) == 0.0

        pm_hold = PredictionMarket(
            venue="polymarket", market_id="3215007",
            question="Will there be no change in Fed interest rates after the December 2026 meeting?",
            close_time_utc="2026-12-09T23:59:00Z", currency_type=CurrencyType.USDC,
        )
        k_hike26 = PredictionMarket(
            venue="kalshi", market_id="KXFEDDECISION-26DEC-H26",
            question="Will the Federal Reserve Hike rates by >25bps at their December 2026 meeting? (Hike >25bps)",
            close_time_utc="2026-12-09T18:59:00Z", currency_type=CurrencyType.USD,
        )
        k_hold = PredictionMarket(
            venue="kalshi", market_id="KXFEDDECISION-26DEC-H0",
            question="Will the Federal Reserve Hike rates by 0bps at their December 2026 meeting? (Fed maintains rate)",
            close_time_utc="2026-12-09T18:59:00Z", currency_type=CurrencyType.USD,
        )
        pairs = find_candidate_pairs([pm_hold], [k_hike26, k_hold], min_similarity=0.35)
        assert pairs, "Expected valid match to H0 (maintains rate)"
        assert pairs[0][1].market_id == "KXFEDDECISION-26DEC-H0"

    def test_trap_wild08_matcher_cross_country_and_cross_asset_veto(self) -> None:
        pm_israel = PredictionMarket(
            venue="polymarket", market_id="pm-il",
            question="Will Benjamin Netanyahu be the next Prime Minister of Israel?",
            close_time_utc="2027-01-01T00:00:00Z", currency_type=CurrencyType.USDC,
        )
        k_india = PredictionMarket(
            venue="kalshi", market_id="k-in",
            question="Will Narendra Modi become Prime Minister of India following the next election?",
            close_time_utc="2027-01-01T00:00:00Z", currency_type=CurrencyType.USD,
        )
        assert pair_similarity_score(pm_israel, k_india) == 0.0

        pm_btc = PredictionMarket(
            venue="polymarket", market_id="pm-btc500k",
            question="Will Bitcoin reach $500,000 by December 31, 2026?",
            close_time_utc="2027-01-01T04:59:00Z", currency_type=CurrencyType.USDC,
        )
        k_sp500 = PredictionMarket(
            venue="kalshi", market_id="KXSP500WHEN-10000-26DEC31",
            question="Will S&P 500 reach 10,000 by December 31, 2026?",
            close_time_utc="2027-01-01T04:59:00Z", currency_type=CurrencyType.USD,
        )
        assert pair_similarity_score(pm_btc, k_sp500) == 0.0

    def test_trap_fxd01_fx_crypto_friction_wipeout_and_executable_bid_ask_only(self) -> None:
        """VULN-22: Cross-rail FX/crypto spreads must deduct full fees AND NEVER approve last_price-only implied EUR/USD."""
        quotes = [
            DigitalAssetQuote(
                venue="kraken", symbol="BTC", quote_currency="USD",
                bid=53000.0, ask=53005.0, last_price=53002.0, captured_at_utc=_iso(BASE_NOW),
            ),
            DigitalAssetQuote(
                venue="coinbase", symbol="BTC", quote_currency="USD",
                bid=53150.0, ask=53155.0, last_price=53152.0, captured_at_utc=_iso(BASE_NOW),  # 27 bps gross < 66 bps fees!
            ),
            # Missing bid/ask (last_price ONLY) with huge fake implied EUR/USD dislocation -> MUST NOT be VERIFIED!
            DigitalAssetQuote(
                venue="kraken", symbol="BTC", quote_currency="EUR",
                bid=None, ask=None, last_price=45000.0, captured_at_utc=_iso(BASE_NOW),
            ),
        ]
        fx = [
            MacroFXRate(
                source="frankfurter", metric_type="FX", base_currency="USD",
                quote_currency="EUR", rate=0.92362, as_of_date="2026-12-03",
            )
        ]
        evals = evaluate_cross_rail_fx_crypto_spreads(quotes, fx)
        for ev in evals:
            assert ev.audit_status == AuditVerdict.QUARANTINED, f"Phantom FX/crypto spread escaped: {ev.title}"

    def test_trap_fxd02_ledger_sha256_tamper_detection_on_mutated_row(self, tmp_path: Path) -> None:
        """VULN-21 CRITICAL: Mutating any stored row inside SQLite MUST invalidate verify_hash_chain()!"""
        db = tmp_path / "tamper.sqlite3"
        ledger = SnapshotLedger(db)
        ma, mb = _clean_pair()
        ob_a, ob_b = _clean_books()
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma, book_a_yes=ob_a, market_b=mb, book_b_yes=ob_b, now_utc=BASE_NOW
        )
        ledger.record_snapshot(
            started_at_utc=_iso(BASE_NOW),
            prediction_markets=[ma, mb],
            orderbooks=[ob_a, ob_b],
            llm_models=[_llama70b()],
            gpu_offers=[],
            macro_fx_rates=[],
            digital_asset_quotes=[],
            rdap_domains=[],
            spreads=[ev],
        )
        assert ledger.verify_hash_chain()["chain_valid"] is True

        # Adversary silently mutates net_edge_pct inside SQLite without touching poll_runs links!
        with sqlite3.connect(str(db)) as conn:
            conn.execute("UPDATE spread_opportunities SET net_edge_pct = 99.99")
            conn.commit()

        check = ledger.verify_hash_chain()
        assert check["chain_valid"] is False, "verify_hash_chain() failed to detect silent row tampering!"

    def test_trap_fxd02_ledger_broken_prev_hash_link_detected(self, tmp_path: Path) -> None:
        db = tmp_path / "broken_link.sqlite3"
        ledger = SnapshotLedger(db)
        ma, _ = _clean_pair()
        for i in range(2):
            ledger.record_snapshot(
                started_at_utc=_iso(BASE_NOW + timedelta(minutes=5 * i)),
                prediction_markets=[ma], orderbooks=[], llm_models=[], gpu_offers=[],
                macro_fx_rates=[], digital_asset_quotes=[], rdap_domains=[], spreads=[],
            )
        with sqlite3.connect(str(db)) as conn:
            conn.execute("UPDATE poll_runs SET prev_sha256 = ? WHERE rowid = 2", ("f" * 64,))
            conn.commit()
        check = ledger.verify_hash_chain()
        assert check["chain_valid"] is False
        assert check["broken_links"]

    def test_trap_fxd02_corrupted_orderbook_prices_sanitized_zero_crash(self) -> None:
        # Out-of-bounds or zero-size levels must be ignored cleanly without crashing
        asks = [
            OrderBookLevel(price=0.0, size=500),
            OrderBookLevel(price=1.0, size=500),
            OrderBookLevel(price=0.45, size=0.0),
            OrderBookLevel(price=0.48, size=100.0),
        ]
        walk = walk_asks_for_shares(asks, 50.0)
        assert walk.filled_shares == pytest.approx(50.0)
        assert walk.top_price == pytest.approx(0.48)
        assert walk.vwap_price == pytest.approx(0.48)


# =============================================================================
# SECTION 5: LIVE PRODUCTION LEDGER REALITY AUDIT (data/ledger.sqlite3) (4 tests)
# =============================================================================


class TestLiveLedgerRealityAudit:
    def test_live_ledger_volume_bars_and_hash_chain_integrity(self) -> None:
        assert LIVE_DB_PATH.exists(), f"Live SQLite WAL ledger missing at {LIVE_DB_PATH}"
        ledger = SnapshotLedger(LIVE_DB_PATH)
        pragmas = ledger.get_pragmas()
        assert pragmas["journal_mode"] == "wal"
        assert pragmas["foreign_keys"] == 1

        chain = ledger.verify_hash_chain()
        assert chain["total_runs"] >= 1
        assert chain["chain_valid"] is True

        counts = ledger.query_latest_counts_by_venue()
        total_pm = sum(counts["prediction_markets_by_venue"].values())
        total_gpu = sum(counts["gpu_offers_by_provider"].values())
        assert total_pm >= 500, f"Expected >= 500 live prediction markets, got {total_pm}"
        assert counts["llm_models_total"] >= 200, f"Expected >= 200 live LLM endpoints, got {counts['llm_models_total']}"
        assert total_gpu >= 300, f"Expected >= 300 live GPU offers, got {total_gpu}"

        fx_types = {row["metric_type"] for row in counts["macro_fx_by_source"]}
        assert "FX" in fx_types
        assert "RISK_FREE_RATE" in fx_types

    def test_live_ledger_zero_phantom_prediction_escapes(self) -> None:
        ledger = SnapshotLedger(LIVE_DB_PATH)
        spreads = ledger.query_latest_spreads(arena="prediction_cross_venue", limit=500)
        for s in spreads:
            assert s["venue_a"].lower() not in {"manifold", "metaculus"}
            assert s["venue_b"].lower() not in {"manifold", "metaculus"}
            assert math.isfinite(s["net_edge_pct"])
            assert s["net_edge_pct"] > 0.0
            assert s["executable_notional_usd"] > 0.0

        traps = ledger.query_latest_traps(limit=500)
        assert len(traps) >= 5, "Expected live quarantined traps logged in latest run"

    def test_live_ledger_zero_phantom_compute_escapes(self) -> None:
        """LIVE DATA AUDIT: Verify latest snapshot has ZERO proprietary Aion-Labs misclassifications,
        ZERO :free endpoints, ZERO RTX A4000->A40 misnormalizations, and ZERO Azure Spot hyperscaler baselines!
        """
        ledger = SnapshotLedger(LIVE_DB_PATH)
        latest = ledger.get_latest_run()
        assert latest is not None
        run_id = latest["run_id"]

        spreads = ledger.query_latest_spreads(limit=500)
        for s in spreads:
            assert ":free" not in s["instrument_b"].lower()
            assert "aion-labs/" not in s["instrument_b"].lower(), f"Proprietary Aion-Labs leaked into live spreads: {s['title']}"
            assert "tesla p100" not in s["instrument_a"].lower(), f"Legacy Tesla P100 leaked into live spreads: {s['title']}"
            if s["arena"] == "compute_spot_vs_hyperscaler":
                # Hyperscaler baseline MUST be On-Demand, NEVER Azure Spot ($2.27 H100 / $0.74 A100)!
                assert ":spot:" not in s["opportunity_key"].lower(), f"Azure Spot leaked as hyperscaler baseline: {s['opportunity_key']}"
                if s["details"].get("gpu_class") == "H100_SXM" and s["venue_b"] == "azure":
                    assert s["details"]["hyperscaler_usd_per_gpu_hr"] >= 8.0

        with sqlite3.connect(str(LIVE_DB_PATH)) as conn:
            bad_a4000 = conn.execute(
                "SELECT COUNT(*) FROM gpu_offers WHERE run_id = ? AND UPPER(gpu_name) LIKE '%A4000%' AND gpu_normalized = 'A40'",
                (run_id,),
            ).fetchone()[0]
        assert bad_a4000 == 0, f"Found {bad_a4000} RTX A4000 offers misnormalized as 48GB datacenter A40!"

    def test_live_ledger_zero_garbage_matcher_calendar31_pairs(self) -> None:
        """LIVE DATA AUDIT: Verify matcher calendar-day '31' strike bug (BTC dip paired with $99,999.99 high)
        and Fed 'no change' paired with 'Hike >25bps' are completely eradicated in latest live snapshot!
        """
        ledger = SnapshotLedger(LIVE_DB_PATH)
        traps = ledger.query_latest_traps(arena="prediction_cross_venue", limit=500)
        for t in traps:
            title_low = t["title"].lower()
            inst_b = t["instrument_b"].upper()
            if "dip to $" in title_low:
                assert "KXBTCMAXY" not in inst_b, f"Calendar-day '31' bug paired BTC dip with BTC HIGH: {t['title']} vs {inst_b}"
            if "no change in fed interest rates" in title_low:
                assert not inst_b.endswith("-H25") and not inst_b.endswith("-H26"), (
                    f"Matcher paired Fed 'no change' with Hike contract: {t['title']} vs {inst_b}"
                )
