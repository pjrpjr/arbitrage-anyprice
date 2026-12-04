"""Gen-2 Live Cross-Venue Prediction Market Pair Matcher (Polymarket <-> Kalshi & Manifold Trap Check).

Hardened against VULN-20:
- Strips calendar dates ('Dec 31', 'Jan 1') & clock times ('11:59 PM') BEFORE extracting numeric strikes
- Extends year regex to 2024..2049 (catches 2036/2045 mismatches)
- Requires exact strike-set alignment (never matches BTC $50k dip with $99,999.99 high!)
- Hard-vetoes distinct financial asset classes (BTC vs S&P 500 / ETH / Nasdaq)
- Hard-vetoes conflicting directional/Fed-action buckets (dip vs high; no change/0bps vs hike 25bps)
- Hard-vetoes distinct countries and close_time deltas > 120 days
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from arbitrage_anyprice.engine.slippage_carry import evaluate_cross_venue_prediction_spread
from arbitrage_anyprice.models import (
    OrderBookSnapshot,
    PredictionMarket,
    SpreadEvaluation,
)

STOPWORDS = {
    "will", "the", "be", "in", "on", "of", "to", "a", "an", "for", "by", "at", "or",
    "and", "is", "are", "this", "that", "from", "with", "before", "after", "than",
    "yes", "no", "market", "contract", "event", "price", "above", "below", "over",
    "under", "next", "first", "more", "less", "during", "between", "into", "what",
    "who", "when", "win", "make", "have", "has", "does", "do", "their", "there",
    "end", "year", "meeting",
}

ENTITY_NORMALIZATIONS: dict[str, str] = {
    "federal reserve": "fed",
    "federal funds": "fed",
    "fomc": "fed",
    "bitcoin": "btc",
    "ethereum": "eth",
    "solana": "sol",
    "donald trump": "trump",
    "jd vance": "vance",
    "j.d. vance": "vance",
    "cpi": "inflation_cpi",
    "consumer price index": "inflation_cpi",
    "gross domestic product": "gdp",
    "recession": "recession",
    "interest rate": "fed_rate",
    "rate cut": "fed_rate_cut",
    "rate hike": "fed_rate_hike",
    "shutdown": "gov_shutdown",
    "ukraine": "ukraine",
    "china": "china",
    "taiwan": "taiwan",
    "openai": "openai",
    "nvidia": "nvda",
    "tesla": "tsla",
    "s&p 500": "sp500",
    "s&p500": "sp500",
    "nasdaq": "nasdaq",
    "dow jones": "dow",
    "super bowl": "nfl_champ",
    "pro football": "nfl_champ",
    "nba finals": "nba_champ",
    "pro basketball": "nba_champ",
}

ASSET_CLASSES = {"btc", "eth", "sol", "sp500", "nasdaq", "dow", "nvda", "tsla", "gold", "oil"}

COUNTRIES = {
    "israel", "uk", "britain", "united kingdom", "india", "australia", "canada",
    "france", "germany", "brazil", "mexico", "japan", "china", "russia", "ukraine",
    "iran", "taiwan", "italy", "spain", "poland", "korea", "usa", "united states",
}

TOKEN_REGEX = re.compile(r"[a-z0-9]+")
YEAR_REGEX = re.compile(r"\b(202[4-9]|20[3-4][0-9])\b")
CALENDAR_DATE_REGEX = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+\d{1,2}(?:st|nd|rd|th)?\b"
    r"|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"
    r"|\b\d{1,2}:\d{2}\s*(?:am|pm)?\b"
    r"|\b\d{1,2}\s*(?:am|pm)\b",
    re.I,
)
# Exclude '500' inside 'S&P 500' from strike extraction
INDEX_NAME_NUM_REGEX = re.compile(r"\b(s&p\s*500|nasdaq\s*100|russell\s*2000|ftse\s*100)\b", re.I)
NUMBER_REGEX = re.compile(r"\$?\d+(?:,\d{3})*(?:\.\d+)?(?:\s*(?:bps|k|m|b|%))?", re.I)

FED_HOLD_REGEX = re.compile(r"\b(no\s+change|maintains?\s+rate|hold\s+rates?|unchanged|0\s*bps)\b", re.I)
FED_HIKE_REGEX = re.compile(r"\b(hike|raise|increase)\b", re.I)
FED_CUT_REGEX = re.compile(r"\b(cut|lower|decrease|reduce)\b", re.I)
PRICE_DOWN_REGEX = re.compile(r"\b(dip\s+to|drop\s+to|fall\s+to|below|under)\b", re.I)
PRICE_UP_REGEX = re.compile(r"\b(above|over|exceed|reach|high\s+of|hit\s+\$)\b", re.I)


def _parse_iso_dt(value: str | None) -> datetime | None:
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


def _normalize_number(raw: str) -> str:
    s = re.sub(r"\s+", "", raw.lower().replace("$", "").replace(",", "")).strip()
    try:
        if s.endswith("bps"):
            return f"{int(round(float(s[:-3])))}bps"
        if s.endswith("k"):
            return str(int(round(float(s[:-1]) * 1000)))
        if s.endswith("m"):
            return str(int(round(float(s[:-1]) * 1_000_000)))
        if s.endswith("b"):
            return str(int(round(float(s[:-1]) * 1_000_000_000)))
        if s.endswith("%"):
            return f"{float(s[:-1]):.2f}%"
        val = float(s)
        if val.is_integer():
            return str(int(val))
        return f"{val:.4g}"
    except ValueError:
        return s


def _extract_fed_action(question: str) -> str | None:
    # Check HOLD first because Kalshi writes: "Hike rates by 0bps ... (Fed maintains rate)"!
    if FED_HOLD_REGEX.search(question):
        return "hold"
    has_hike = bool(FED_HIKE_REGEX.search(question))
    has_cut = bool(FED_CUT_REGEX.search(question))
    if has_hike and not has_cut:
        return "hike"
    if has_cut and not has_hike:
        return "cut"
    return None


def _extract_price_direction(question: str) -> str | None:
    has_down = bool(PRICE_DOWN_REGEX.search(question))
    has_up = bool(PRICE_UP_REGEX.search(question))
    if has_down and not has_up:
        return "down"
    if has_up and not has_down:
        return "up"
    return None


def _extract_signature(
    question: str,
) -> tuple[set[str], set[str], set[str], set[str], set[str], str | None, str | None]:
    lower = question.lower()
    entities: set[str] = set()
    for phrase, canonical in ENTITY_NORMALIZATIONS.items():
        if phrase in lower:
            entities.add(canonical)
    countries = {c for c in COUNTRIES if re.search(rf"\b{re.escape(c)}\b", lower)}
    assets = entities & ASSET_CLASSES
    years = set(YEAR_REGEX.findall(lower))

    # Strip calendar dates ('Dec 31', 'Jan 1'), clock times ('11:59 PM'), and index names ('S&P 500') BEFORE strike extraction!
    cleaned_for_nums = CALENDAR_DATE_REGEX.sub(" ", lower)
    cleaned_for_nums = INDEX_NAME_NUM_REGEX.sub(" ", cleaned_for_nums)
    numbers = {_normalize_number(n) for n in NUMBER_REGEX.findall(cleaned_for_nums)} - years

    tokens = {
        tok
        for tok in TOKEN_REGEX.findall(lower)
        if len(tok) >= 3 and tok not in STOPWORDS
    }
    tokens |= entities

    fed_action = _extract_fed_action(question) if ("fed" in entities or "fed_rate" in entities or "rates" in lower) else None
    price_dir = _extract_price_direction(question) if assets else None
    return tokens, years, numbers, countries, assets, fed_action, price_dir


def pair_similarity_score(m_a: PredictionMarket, m_b: PredictionMarket) -> float:
    """Compute structured compatibility score in [0, 1] with strict asset, strike, year, country, and action vetoes."""
    tok_a, yrs_a, nums_a, ctry_a, assets_a, fed_a, dir_a = _extract_signature(m_a.question)
    tok_b, yrs_b, nums_b, ctry_b, assets_b, fed_b, dir_b = _extract_signature(m_b.question)
    if not tok_a or not tok_b:
        return 0.0

    # Hard veto: distinct target years (2026 vs 2036/2045)
    if yrs_a and yrs_b and yrs_a.isdisjoint(yrs_b):
        return 0.0

    # Hard veto: distinct named countries (Israel vs India/UK)
    if ctry_a and ctry_b and ctry_a.isdisjoint(ctry_b):
        return 0.0

    # Hard veto: distinct financial assets (BTC vs S&P 500 / ETH)
    if assets_a and assets_b and assets_a.isdisjoint(assets_b):
        return 0.0

    # Hard veto: conflicting Fed decision action buckets ('no change/0bps' vs 'Hike >25bps')
    if fed_a and fed_b and fed_a != fed_b:
        return 0.0

    # Hard veto: conflicting asset price directions ('dip to $50k' vs 'above $100k')
    if dir_a and dir_b and dir_a != dir_b:
        return 0.0

    # Hard close_time proximity veto (> 120 days apart => different event cycles)
    dt_a = _parse_iso_dt(m_a.close_time_utc)
    dt_b = _parse_iso_dt(m_b.close_time_utc)
    if dt_a is not None and dt_b is not None:
        delta_days = abs((dt_a - dt_b).total_seconds()) / 86400.0
        if delta_days > 120.0:
            return 0.0

    # Hard numeric strike alignment (ignore '0bps' on hold match, otherwise require exact strike match!)
    eff_nums_a = nums_a - {"0bps"} if fed_a == "hold" else nums_a
    eff_nums_b = nums_b - {"0bps"} if fed_b == "hold" else nums_b
    num_bonus = 0.0
    if eff_nums_a and eff_nums_b:
        if eff_nums_a == eff_nums_b:
            num_bonus = 0.20
        else:
            return 0.0

    inter = tok_a & tok_b
    union = tok_a | tok_b
    jaccard = len(inter) / max(len(union), 1)
    overlap_coeff = len(inter) / max(min(len(tok_a), len(tok_b)), 1)

    action_bonus = 0.15 if (fed_a is not None and fed_a == fed_b) else 0.0
    return min(1.0, 0.55 * jaccard + 0.45 * overlap_coeff + num_bonus + action_bonus)


def find_candidate_pairs(
    markets_a: list[PredictionMarket],
    markets_b: list[PredictionMarket],
    *,
    min_similarity: float = 0.42,
    max_pairs: int = 30,
    max_per_event: int = 4,
) -> list[tuple[PredictionMarket, PredictionMarket, float]]:
    """Find top structured candidate pairs between two venue catalogs with per-event diversity cap."""
    sig_b = [_extract_signature(m.question) for m in markets_b]
    inverted: dict[str, list[int]] = {}
    for idx, sig in enumerate(sig_b):
        for tok in sig[0]:
            inverted.setdefault(tok, []).append(idx)

    scored: list[tuple[float, PredictionMarket, PredictionMarket]] = []
    for ma in markets_a:
        toks_a = _extract_signature(ma.question)[0]
        candidate_indices: dict[int, int] = {}
        for tok in toks_a:
            for idx in inverted.get(tok, ()):
                candidate_indices[idx] = candidate_indices.get(idx, 0) + 1

        best_for_a: tuple[float, PredictionMarket, PredictionMarket] | None = None
        for idx, shared_cnt in candidate_indices.items():
            if shared_cnt < 2:
                continue
            mb = markets_b[idx]
            score = pair_similarity_score(ma, mb)
            if score >= min_similarity:
                if best_for_a is None or score > best_for_a[0]:
                    best_for_a = (score, ma, mb)
        if best_for_a is not None:
            scored.append(best_for_a)

    scored.sort(key=lambda item: item[0], reverse=True)
    selected: list[tuple[PredictionMarket, PredictionMarket, float]] = []
    event_counts: dict[str, int] = {}
    for score, ma, mb in scored:
        ev_key = mb.event_id or mb.market_id
        if event_counts.get(ev_key, 0) >= max_per_event:
            continue
        event_counts[ev_key] = event_counts.get(ev_key, 0) + 1
        selected.append((ma, mb, round(score, 4)))
        if len(selected) >= max_pairs:
            break
    return selected


def match_and_evaluate_prediction_markets(
    markets: list[PredictionMarket],
    orderbooks: list[OrderBookSnapshot],
    *,
    risk_free_rate_annual: float = 0.0433,
    target_notional_usd: float = 500.0,
    min_similarity: float = 0.42,
    now_utc: datetime | None = None,
) -> list[SpreadEvaluation]:
    """Match live Polymarket vs Kalshi contracts (plus check Manifold play-money traps) and evaluate."""
    now = now_utc or datetime.now(timezone.utc)
    by_venue: dict[str, list[PredictionMarket]] = {}
    for m in markets:
        by_venue.setdefault(m.venue.lower(), []).append(m)

    book_index: dict[tuple[str, str, str], OrderBookSnapshot] = {
        (ob.venue.lower(), ob.market_id, ob.token_side.upper()): ob for ob in orderbooks
    }

    evaluations: list[SpreadEvaluation] = []
    poly = by_venue.get("polymarket", [])
    kalshi = by_venue.get("kalshi", [])
    manifold = by_venue.get("manifold", [])

    for ma, mb, sim in find_candidate_pairs(poly, kalshi, min_similarity=min_similarity, max_pairs=25):
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=book_index.get(("polymarket", ma.market_id, "YES")),
            book_a_no=book_index.get(("polymarket", ma.market_id, "NO")),
            market_b=mb,
            book_b_yes=book_index.get(("kalshi", mb.market_id, "YES")),
            book_b_no=book_index.get(("kalshi", mb.market_id, "NO")),
            target_notional_usd=target_notional_usd,
            risk_free_rate_annual=risk_free_rate_annual,
            now_utc=now,
        )
        ev.details["matcher_similarity"] = sim
        evaluations.append(ev)

    for ma, mb, sim in find_candidate_pairs(poly, manifold, min_similarity=max(min_similarity, 0.50), max_pairs=5):
        ev = evaluate_cross_venue_prediction_spread(
            market_a=ma,
            book_a_yes=book_index.get(("polymarket", ma.market_id, "YES")),
            market_b=mb,
            book_b_yes=None,
            target_notional_usd=target_notional_usd,
            risk_free_rate_annual=risk_free_rate_annual,
            now_utc=now,
        )
        ev.details["matcher_similarity"] = sim
        evaluations.append(ev)

    return evaluations
