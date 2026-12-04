"""Gen-2 Fail-Closed Resolution-Rule Equivalence Firewall for cross-venue prediction market auditing.

Every cross-venue market pair MUST pass deterministic equivalence checks before
being surfaced as a verified spread. Ambiguous, incomplete, play-money, halted,
past-expiry, subjective-oracle, or rule-divergent pairs are strictly QUARANTINED.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from arbitrage_anyprice.models import (
    AuditVerdict,
    CurrencyType,
    PredictionMarket,
    ResolutionAuditResult,
)

# Canonical oracle source signatures -> normalized family key
ORACLE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("associated_press", re.compile(r"\b(associated press|ap\s+news|ap\s+call|ap\s+race\s+call)\b", re.I)),
    ("reuters", re.compile(r"\breuters\b", re.I)),
    (
        "bls_first_release",
        re.compile(
            r"\b(bls|bureau of labor statistics).{0,60}(first\s+release|initial\s+release|unrevised|non-?revised|as\s+initially\s+reported)\b",
            re.I,
        ),
    ),
    (
        "bls_revised",
        re.compile(
            r"\b(bls|bureau of labor statistics).{0,60}(revised|final\s+print|subsequent\s+revision)\b",
            re.I,
        ),
    ),
    ("bls_general", re.compile(r"\b(bls|bureau of labor statistics)\b", re.I)),
    ("federal_register", re.compile(r"\bfederal\s+register\b", re.I)),
    ("fomc_fed", re.compile(r"\b(fomc|federal\s+reserve|federalreserve\.gov|board\s+of\s+governors)\b", re.I)),
    ("nber", re.compile(r"\b(nber|national\s+bureau\s+of\s+economic\s+research)\b", re.I)),
    ("bea_gdp", re.compile(r"\b(bea|bureau\s+of\s+economic\s+analysis)\b", re.I)),
    ("opm", re.compile(r"\b(opm|office\s+of\s+personnel\s+management)\b", re.I)),
    ("binance", re.compile(r"\bbinance\b", re.I)),
    ("coinbase", re.compile(r"\bcoinbase\b", re.I)),
    ("coingecko", re.compile(r"\bcoingecko\b", re.I)),
    ("cf_benchmarks", re.compile(r"\b(cf\s+benchmarks|cf\s+bitcoin|brti|rti)\b", re.I)),
    ("uma_optimistic", re.compile(r"\buma\s+optimistic\s+oracle\b", re.I)),
    (
        "official_agency",
        re.compile(
            r"\b(official\s+government|official\s+agency|secretary\s+of\s+state|national\s+archives|fec|congress\.gov|whitehouse\.gov)\b",
            re.I,
        ),
    ),
    (
        "consensus_media",
        re.compile(
            r"\b(consensus\s+of\s+credible|major\s+news\s+outlets|nytimes|fox\s+news|cnn|nbc)\b",
            re.I,
        ),
    ),
]

SUBJECTIVE_ORACLES = {"uma_optimistic", "consensus_media"}

# Asymmetric semantic definition detectors (concept -> subtype -> regex)
ASYMMETRIC_DEFINITIONS: dict[str, list[tuple[str, re.Pattern[str]]]] = {
    "recession": [
        ("nber_declaration", re.compile(r"\b(nber|national\s+bureau\s+of\s+economic\s+research)\b", re.I)),
        (
            "two_neg_gdp_quarters",
            re.compile(
                r"\b(two|2)\s+(consecutive\s+)?quarters\s+of\s+negative\b|\b(two|2)\s+(consecutive\s+)?negative\s+(quarters?|gdp)\b",
                re.I,
            ),
        ),
    ],
    "fed_rate_metric": [
        ("target_upper_bound", re.compile(r"\b(upper\s+bound|upper\s+limit|target\s+range)\b", re.I)),
        ("effective_effr", re.compile(r"\b(effr|effective\s+federal\s+funds\s+rate)\b", re.I)),
    ],
    "gov_shutdown": [
        ("opm_announcement", re.compile(r"\b(opm\s+(announcement|status|operating\s+status)|office\s+of\s+personnel\s+management)\b", re.I)),
        (
            "funding_lapse_duration",
            re.compile(
                r"\b(funding\s+lapse|lapse\s+in\s+appropriations).{0,50}(\d+\s*(hours?|h|days?))\b|"
                r"\bshutdown\s+lasting\s+(more\s+than|at\s+least|>|>=)\s*\d+\s*(hours?|h|days?)\b",
                re.I,
            ),
        ),
    ],
    "bls_revision": [
        ("initial_unrevised", re.compile(r"\b(first\s+release|initial\s+release|unrevised|non-?revised|first\s+print)\b", re.I)),
        ("revised_print", re.compile(r"\b(revised\s+print|revised\s+figure|including\s+revisions|final\s+revised)\b", re.I)),
    ],
}

TIMEZONE_OFFSETS_HOURS: dict[str, float] = {
    "UTC": 0.0,
    "GMT": 0.0,
    "Z": 0.0,
    "EST": -5.0,
    "EDT": -4.0,
    "ET": -5.0,
    "CST": -6.0,
    "CDT": -5.0,
    "MST": -7.0,
    "MDT": -6.0,
    "PST": -8.0,
    "PDT": -7.0,
    "PT": -8.0,
}

TZ_REGEX = re.compile(r"\b(UTC|GMT|EST|EDT|ET|CST|CDT|MST|MDT|PST|PDT|PT)\b")
TOUCH_REGEX = re.compile(
    r"\b(intraday|touch|touches|reach|reaches|at\s+any\s+point|at\s+any\s+time|high\s+of|ever\s+trade)\b",
    re.I,
)
CLOSE_REGEX = re.compile(
    r"\b(daily\s+close|utc\s+close|closing\s+price|settlement\s+price|at\s+close|close\s+at\s+or\s+above|close\s+above|at\s+expiration|on\s+expiration)\b",
    re.I,
)
STRICT_GT_REGEX = re.compile(
    r"(?:\bstrictly\s+(?:greater|above|more)\b|\bgreater\s+than\b(?!\s+or\s+equal)|\bexceeds?\b|\bmore\s+than\b|(?<!>)\babove\b(?!\s+or\s+equal)|(?<![<>!=])>(?!=))",
    re.I,
)
INCLUSIVE_GTE_REGEX = re.compile(
    r"(?:\bat\s+least\b|\bor\s+more\b|\bor\s+higher\b|\bor\s+above\b|\bgreater\s+than\s+or\s+equal\b|>=|≥)",
    re.I,
)
STRICT_LT_REGEX = re.compile(
    r"(?:\bstrictly\s+(?:less|below)\b|\bless\s+than\b(?!\s+or\s+equal)|\bunder\b|\bfalls?\s+below\b|(?<!<)\bbelow\b(?!\s+or\s+equal)|(?<![<>!=])<(?!=))",
    re.I,
)
INCLUSIVE_LTE_REGEX = re.compile(
    r"(?:\bat\s+most\b|\bor\s+less\b|\bor\s+lower\b|\bor\s+below\b|\bless\s+than\s+or\s+equal\b|<=|≤|\bdip\s+to\b|\breach\s+or\s+drop\s+below\b)",
    re.I,
)
INAUGURATION_REGEX = re.compile(r"\b(inaugurat(ed|ion)|sworn\s+in|takes?\s+office|assume\s+office)\b", re.I)

VOID_REFUND_REGEX = re.compile(
    r"\b(void(ed|s)?|refund(ed|s)?|cancel(led|ed)?\s+and\s+refund|50-?50|0\.50|cost\s+basis|returned\s+to\s+traders|resolves?\s+(to\s+)?50%|resolves?\s+n/?a)\b",
    re.I,
)
VOID_RESOLVE_NO_REGEX = re.compile(
    r"\b((if|when|should).{0,50}(postponed|cancel(led|ed)?|delayed|not\s+occur).{0,50}resolves?\s+(to\s+)?no|resolves?\s+(to\s+)?no\s+at\s+\$?0(\.00)?|resolves?\s+no\s+if\s+(postponed|cancel(led|ed)?))\b",
    re.I,
)

NEGATION_QUESTION_REGEX = re.compile(
    r"\b(will\s+.{1,60}\s+not\b|won't\b|does\s+not\b|fail\s+to\b|avoid\b|never\b|no\s+longer\b)",
    re.I,
)

# Directional / action polarity detectors (catches antonym pairs without explicit 'not')
ACTION_HOLD_REGEX = re.compile(r"\b(hold|unchanged|no\s+change|maintains?|keep\s+rates?|0\s*bps|pause\s+rates?)\b", re.I)
ACTION_CUT_REGEX = re.compile(r"\b(cut|cuts|lower|lowers|decrease|decreases|reduce|reduces)\b", re.I)
ACTION_HIKE_REGEX = re.compile(r"\b(hike|hikes|raise|raises|increase|increases)\b", re.I)
DIR_UP_REGEX = re.compile(r"\b(above|over|exceed|exceeds|higher|reach|hit\s+high|rise\s+to)\b", re.I)
DIR_DOWN_REGEX = re.compile(r"\b(below|under|dip\s+to|drop\s+to|fall\s+to|lower\s+than)\b", re.I)

MULTI_OUTCOME_NON_EXCLUSIVE_REGEX = re.compile(
    r"\b(not\s+mutually\s+exclusive|multiple\s+outcomes?\s+may\s+resolve\s+yes|more\s+than\s+one\s+can\s+resolve\s+yes|overlapping\s+buckets?)\b",
    re.I,
)
RESIDUAL_BUCKET_REGEX = re.compile(r"\b(other|field|none\s+of\s+the\s+above|any\s+other)\b", re.I)
EXHAUSTIVE_RULES_REGEX = re.compile(r"\b(mutually\s+exclusive.{0,40}exhaustive|collectively\s+exhaustive|complete\s+partition)\b", re.I)

ACTIVE_STATUSES = {"open", "active", "trading", "live"}
NON_CASH_VENUES = {"manifold", "metaculus"}


def _parse_iso_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    s = value.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _normalize_custom_source(src: str) -> str:
    s = src.strip().lower()
    if not s:
        return ""
    if s.startswith("http://") or s.startswith("https://"):
        parsed = urlparse(s)
        host = (parsed.netloc or "").replace("www.", "")
        path = parsed.path.rstrip("/")
        return f"{host}{path}".strip()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.\-/ ]+", " ", s)).strip()


def _extract_oracles(market: PredictionMarket) -> set[str]:
    blob = f"{market.resolution_source} {market.rules_text}".strip()
    found: set[str] = set()
    for key, pat in ORACLE_PATTERNS:
        if pat.search(blob):
            found.add(key)
    if "bls_first_release" in found or "bls_revised" in found:
        found.discard("bls_general")
    return found


def _extract_timezones(market: PredictionMarket) -> set[str]:
    blob = f"{market.question} {market.rules_text}"
    return {m.group(1).upper() for m in TZ_REGEX.finditer(blob)}


def _extract_boundary_mode(market: PredictionMarket) -> dict[str, str | None]:
    blob = f"{market.question} {market.rules_text}"
    observation: str | None = None
    has_touch = bool(TOUCH_REGEX.search(blob))
    has_close = bool(CLOSE_REGEX.search(blob))
    if has_touch and not has_close:
        observation = "intraday_touch"
    elif has_close and not has_touch:
        observation = "period_close"
    elif has_touch and has_close:
        observation = "mixed"

    comparator: str | None = None
    has_gte = bool(INCLUSIVE_GTE_REGEX.search(blob))
    has_gt = bool(STRICT_GT_REGEX.search(blob))
    has_lte = bool(INCLUSIVE_LTE_REGEX.search(blob))
    has_lt = bool(STRICT_LT_REGEX.search(blob))
    if has_gte and not has_gt:
        comparator = "gte"
    elif has_gt and not has_gte:
        comparator = "gt"
    elif has_lte and not has_lt:
        comparator = "lte"
    elif has_lt and not has_lte:
        comparator = "lt"
    elif (has_gte and has_gt) or (has_lte and has_lt):
        comparator = "mixed"

    return {"observation": observation, "comparator": comparator}


def _extract_void_policy(market: PredictionMarket) -> str | None:
    blob = market.rules_text
    has_refund = bool(VOID_REFUND_REGEX.search(blob))
    has_no = bool(VOID_RESOLVE_NO_REGEX.search(blob))
    if has_no and not has_refund:
        return "resolve_no"
    if has_refund and not has_no:
        return "void_or_refund_50"
    if has_no and has_refund:
        return "mixed"
    return None


def _extract_asymmetric_definitions(market: PredictionMarket) -> dict[str, set[str]]:
    blob = f"{market.question} {market.rules_text} {market.resolution_source}"
    result: dict[str, set[str]] = {}
    for concept, subtypes in ASYMMETRIC_DEFINITIONS.items():
        matched = {name for name, pat in subtypes if pat.search(blob)}
        if matched:
            result[concept] = matched
    return result


def _extract_action_polarity(question: str) -> set[str]:
    pols: set[str] = set()
    if ACTION_HOLD_REGEX.search(question):
        pols.add("hold")
    if ACTION_CUT_REGEX.search(question):
        pols.add("cut")
    if ACTION_HIKE_REGEX.search(question):
        pols.add("hike")
    if DIR_UP_REGEX.search(question):
        pols.add("up")
    if DIR_DOWN_REGEX.search(question):
        pols.add("down")
    return pols


def _is_negated_question(market: PredictionMarket) -> bool:
    return bool(NEGATION_QUESTION_REGEX.search(market.question))


def audit_resolution_equivalence(
    market_a: PredictionMarket,
    market_b: PredictionMarket,
    *,
    max_cutoff_delta_hours: float = 0.25,
    max_quote_age_seconds: int = 3600,
    now_utc: datetime | None = None,
    assume_same_polarity: bool = True,
) -> ResolutionAuditResult:
    """Audit whether two prediction market contracts have strictly equivalent settlement semantics.

    Returns AuditVerdict.VERIFIED ONLY if ALL fail-closed equivalence gates pass.
    Otherwise returns AuditVerdict.QUARANTINED with explicit trap_codes and human-readable reasons.
    """
    now = now_utc or datetime.now(timezone.utc)
    reasons: list[str] = []
    trap_codes: list[str] = []

    # 1. Currency & non-cash venue gate (VULN-09: unconditional block on play-money/forecast venues)
    for label, m in (("A", market_a), ("B", market_b)):
        if m.venue.strip().lower() in NON_CASH_VENUES:
            trap_codes.append("PLAY_MONEY_CONFLATION")
            reasons.append(
                f"Leg {label} ({m.venue}:{m.market_id}) is on non-cash calibration/play-money venue '{m.venue}'; strictly barred from executable cash arbitrage."
            )
        elif m.currency_type not in (CurrencyType.USD, CurrencyType.USDC):
            trap_codes.append("PLAY_MONEY_CONFLATION")
            reasons.append(
                f"Leg {label} ({m.venue}:{m.market_id}) uses non-cash currency {m.currency_type.value}; cannot be paired as executable cash arbitrage."
            )

    # 2. Active status gate
    for label, m in (("A", market_a), ("B", market_b)):
        if m.status.strip().lower() not in ACTIVE_STATUSES:
            trap_codes.append("INACTIVE_OR_HALTED_MARKET")
            reasons.append(
                f"Leg {label} ({m.venue}:{m.market_id}) has non-active status='{m.status}'."
            )

    # 3. Quote staleness gate
    for label, m in (("A", market_a), ("B", market_b)):
        cap_dt = _parse_iso_utc(m.captured_at_utc)
        if cap_dt is not None:
            age_sec = (now - cap_dt).total_seconds()
            if age_sec > max_quote_age_seconds:
                trap_codes.append("STALE_MARKET_QUOTE")
                reasons.append(
                    f"Leg {label} ({m.venue}:{m.market_id}) quote is stale ({age_sec:.0f}s > {max_quote_age_seconds}s TTL)."
                )

    # 4. Mandatory non-empty resolution rules gate (fail-closed)
    for label, m in (("A", market_a), ("B", market_b)):
        if not m.rules_text or len(m.rules_text.strip()) < 20:
            trap_codes.append("MISSING_RULES")
            reasons.append(
                f"Leg {label} ({m.venue}:{m.market_id}) has missing or insufficient resolution rules_text (len={len(m.rules_text.strip())}); fail-closed to QUARANTINED."
            )

    # 5. Multi-outcome non-mutually-exclusive gate
    for label, m in (("A", market_a), ("B", market_b)):
        if m.is_multi_outcome_non_exclusive or MULTI_OUTCOME_NON_EXCLUSIVE_REGEX.search(m.rules_text):
            trap_codes.append("NON_MUTUALLY_EXCLUSIVE")
            reasons.append(
                f"Leg {label} ({m.venue}:{m.market_id}) is flagged as non-mutually-exclusive multi-outcome contract."
            )

    # 6. Strict Oracle / resolution source equivalence check (VULN-01, VULN-02, VULN-03)
    oracles_a = _extract_oracles(market_a)
    oracles_b = _extract_oracles(market_b)

    subj_a = oracles_a & SUBJECTIVE_ORACLES
    subj_b = oracles_b & SUBJECTIVE_ORACLES
    if subj_a != subj_b:
        trap_codes.append("SUBJECTIVE_ORACLE_ASYMMETRY")
        reasons.append(
            f"Subjective/governance oracle asymmetry: Leg A={sorted(subj_a) or ['none']} vs Leg B={sorted(subj_b) or ['none']}."
        )

    if oracles_a and oracles_b:
        if oracles_a != oracles_b:
            trap_codes.append("ORACLE_SOURCE_MISMATCH")
            reasons.append(
                f"Oracle/source set mismatch: Leg A uses {sorted(oracles_a)} vs Leg B uses {sorted(oracles_b)}."
            )
    elif not oracles_a and not oracles_b:
        norm_a = _normalize_custom_source(market_a.resolution_source)
        norm_b = _normalize_custom_source(market_b.resolution_source)
        if not norm_a or not norm_b:
            trap_codes.append("AMBIGUOUS_ORACLE_SOURCE")
            reasons.append("Both legs lack identifiable canonical resolution source/oracle.")
        elif norm_a != norm_b:
            trap_codes.append("ORACLE_SOURCE_MISMATCH")
            reasons.append(
                f"Unrecognized custom resolution sources diverge: Leg A='{norm_a}' vs Leg B='{norm_b}'."
            )
    else:
        trap_codes.append("AMBIGUOUS_ORACLE_SOURCE")
        reasons.append(
            f"Asymmetric oracle specification: Leg A={sorted(oracles_a) or ['unspecified']} vs Leg B={sorted(oracles_b) or ['unspecified']}."
        )

    # 7. Asymmetric macro/event definitions check (VULN-11: includes OR-clauses & single-sided concepts)
    defs_a = _extract_asymmetric_definitions(market_a)
    defs_b = _extract_asymmetric_definitions(market_b)
    for concept in set(defs_a.keys()) | set(defs_b.keys()):
        if defs_a.get(concept) != defs_b.get(concept):
            trap_codes.append("ASYMMETRIC_DEFINITION")
            reasons.append(
                f"Asymmetric '{concept}' definition: Leg A={sorted(defs_a.get(concept, set()))} vs Leg B={sorted(defs_b.get(concept, set()))}."
            )

    # Inauguration / sworn-in vs media election call check
    inaug_a = bool(INAUGURATION_REGEX.search(f"{market_a.question} {market_a.rules_text}"))
    inaug_b = bool(INAUGURATION_REGEX.search(f"{market_b.question} {market_b.rules_text}"))
    if inaug_a != inaug_b:
        trap_codes.append("ASYMMETRIC_DEFINITION")
        reasons.append(
            f"Settlement event mismatch: one leg settles on inauguration/taking office (A={inaug_a}, B={inaug_b}) while the other settles on election/media call."
        )

    # 8. Cutoff timestamp, past-expiry, and timezone delta check (VULN-04, VULN-05, VULN-11)
    dt_a = _parse_iso_utc(market_a.close_time_utc)
    dt_b = _parse_iso_utc(market_b.close_time_utc)
    cutoff_delta_hours: float | None = None
    if dt_a is None or dt_b is None:
        trap_codes.append("MISSING_CLOSE_TIME")
        trap_codes.append("CUTOFF_TIMEZONE_MISMATCH")
        reasons.append(
            f"Missing close_time_utc (A={market_a.close_time_utc}, B={market_b.close_time_utc}); fail-closed to QUARANTINED."
        )
    else:
        if dt_a <= now:
            trap_codes.append("INACTIVE_OR_HALTED_MARKET")
            reasons.append(f"Leg A ({market_a.venue}:{market_a.market_id}) close_time_utc={market_a.close_time_utc} is already in the past.")
        if dt_b <= now:
            trap_codes.append("INACTIVE_OR_HALTED_MARKET")
            reasons.append(f"Leg B ({market_b.venue}:{market_b.market_id}) close_time_utc={market_b.close_time_utc} is already in the past.")

        cutoff_delta_hours = abs((dt_a - dt_b).total_seconds()) / 3600.0
        if cutoff_delta_hours > max_cutoff_delta_hours:
            trap_codes.append("CUTOFF_TIMEZONE_MISMATCH")
            reasons.append(
                f"Close/cutoff UTC timestamps diverge by {cutoff_delta_hours:.2f}h (limit={max_cutoff_delta_hours:.2f}h): A={market_a.close_time_utc} vs B={market_b.close_time_utc}."
            )

    tz_a = _extract_timezones(market_a)
    tz_b = _extract_timezones(market_b)
    if tz_a and tz_b and tz_a.isdisjoint(tz_b):
        offsets_a = {TIMEZONE_OFFSETS_HOURS[t] for t in tz_a if t in TIMEZONE_OFFSETS_HOURS}
        offsets_b = {TIMEZONE_OFFSETS_HOURS[t] for t in tz_b if t in TIMEZONE_OFFSETS_HOURS}
        if offsets_a and offsets_b and offsets_a.isdisjoint(offsets_b):
            trap_codes.append("CUTOFF_TIMEZONE_MISMATCH")
            reasons.append(
                f"Rule text cites divergent timezones: Leg A={sorted(tz_a)} vs Leg B={sorted(tz_b)}."
            )

    # 9. Boundary semantics (intraday touch vs close, > vs >=, < vs <=) (VULN-06)
    bound_a = _extract_boundary_mode(market_a)
    bound_b = _extract_boundary_mode(market_b)
    if (
        bound_a["observation"]
        and bound_b["observation"]
        and bound_a["observation"] != bound_b["observation"]
    ):
        trap_codes.append("BOUNDARY_SEMANTICS_MISMATCH")
        reasons.append(
            f"Observation boundary mismatch: Leg A='{bound_a['observation']}' vs Leg B='{bound_b['observation']}'."
        )
    if (
        bound_a["comparator"]
        and bound_b["comparator"]
        and bound_a["comparator"] != bound_b["comparator"]
    ):
        trap_codes.append("BOUNDARY_SEMANTICS_MISMATCH")
        reasons.append(
            f"Threshold comparator mismatch: Leg A='{bound_a['comparator']}' vs Leg B='{bound_b['comparator']}'."
        )

    # 10. Void / cancellation / postponement policy divergence (VULN-07: catch one-sided 50-50 void too!)
    void_a = _extract_void_policy(market_a)
    void_b = _extract_void_policy(market_b)
    if void_a != void_b and (
        (void_a is not None and void_b is not None)
        or void_a in {"void_or_refund_50", "mixed"}
        or void_b in {"void_or_refund_50", "mixed"}
    ):
        trap_codes.append("VOID_CANCELLATION_DIVERGENCE")
        reasons.append(
            f"Void/cancellation policy diverges: Leg A='{void_a or 'unspecified'}' vs Leg B='{void_b or 'unspecified'}'."
        )

    # 11. Inverted complement / negation / action-antonym polarity trap (VULN-08)
    neg_a = _is_negated_question(market_a)
    neg_b = _is_negated_question(market_b)
    inverted_complement = neg_a != neg_b
    if inverted_complement and assume_same_polarity:
        trap_codes.append("INVERTED_COMPLEMENT_TRAP")
        reasons.append(
            f"Polarity/negation mismatch detected (Leg A negated={neg_a}, Leg B negated={neg_b}); naive YES-YES pairing is inverted!"
        )

    act_a = _extract_action_polarity(market_a.question)
    act_b = _extract_action_polarity(market_b.question)
    if act_a and act_b and act_a.isdisjoint(act_b):
        inverted_complement = True
        if assume_same_polarity:
            trap_codes.append("INVERTED_COMPLEMENT_TRAP")
            reasons.append(
                f"Conflicting action/directional polarity between questions: Leg A={sorted(act_a)} vs Leg B={sorted(act_b)}."
            )

    unique_codes = list(dict.fromkeys(trap_codes))
    equivalent = len(unique_codes) == 0
    verdict = AuditVerdict.VERIFIED if equivalent else AuditVerdict.QUARANTINED

    return ResolutionAuditResult(
        equivalent=equivalent,
        verdict=verdict,
        inverted_complement=inverted_complement,
        reasons=reasons,
        trap_codes=unique_codes,
        extracted_meta_a={
            "oracles": sorted(oracles_a),
            "timezones": sorted(tz_a),
            "boundary": bound_a,
            "void_policy": void_a,
            "asymmetric_defs": {k: sorted(v) for k, v in defs_a.items()},
            "negated": neg_a,
            "action_polarity": sorted(act_a),
        },
        extracted_meta_b={
            "oracles": sorted(oracles_b),
            "timezones": sorted(tz_b),
            "boundary": bound_b,
            "void_policy": void_b,
            "asymmetric_defs": {k: sorted(v) for k, v in defs_b.items()},
            "negated": neg_b,
            "action_polarity": sorted(act_b),
        },
        cutoff_delta_hours=cutoff_delta_hours,
    )


def audit_dutch_book_bundle(
    markets: list[PredictionMarket],
    *,
    exhaustive_partition: bool | None = None,
    max_cutoff_delta_hours: float = 0.25,
    now_utc: datetime | None = None,
) -> ResolutionAuditResult:
    """Audit a multi-outcome bundle before checking if sum(asks) < 1.00 (Dutch-book check).

    VULN-10 hardened: requires identical venue, identical non-empty event_id, aligned future
    close_time_utc, mutually exclusive contracts, AND explicit exhaustive partition proof.
    """
    now = now_utc or datetime.now(timezone.utc)
    reasons: list[str] = []
    trap_codes: list[str] = []
    if len(markets) < 2:
        trap_codes.append("INSUFFICIENT_LEGS")
        reasons.append("Dutch-book check requires at least 2 outcome markets.")

    venues = {m.venue.strip().lower() for m in markets if m.venue.strip()}
    if len(venues) != 1:
        trap_codes.append("NON_MUTUALLY_EXCLUSIVE")
        reasons.append(f"Dutch-book legs span multiple or missing venues ({sorted(venues)}).")

    event_ids = {m.event_id.strip() for m in markets}
    if len(event_ids) != 1 or "" in event_ids:
        trap_codes.append("NON_MUTUALLY_EXCLUSIVE")
        reasons.append(f"Dutch-book legs do not share a single non-empty event_id ({sorted(event_ids)}).")

    close_dts: list[datetime] = []
    has_residual_bucket = False
    has_explicit_exhaustive_rules = False

    for m in markets:
        if m.is_multi_outcome_non_exclusive or MULTI_OUTCOME_NON_EXCLUSIVE_REGEX.search(m.rules_text):
            trap_codes.append("NON_MUTUALLY_EXCLUSIVE")
            reasons.append(f"Market {m.venue}:{m.market_id} allows overlapping/non-mutually-exclusive YES outcomes.")
        if m.status.strip().lower() not in ACTIVE_STATUSES:
            trap_codes.append("INACTIVE_OR_HALTED_MARKET")
            reasons.append(f"Market {m.venue}:{m.market_id} is not active (status={m.status}).")
        if m.venue.strip().lower() in NON_CASH_VENUES or m.currency_type not in (CurrencyType.USD, CurrencyType.USDC):
            trap_codes.append("PLAY_MONEY_CONFLATION")
            reasons.append(f"Market {m.venue}:{m.market_id} uses non-cash currency/venue ({m.venue}/{m.currency_type.value}).")
        if not m.rules_text or len(m.rules_text.strip()) < 20:
            trap_codes.append("MISSING_RULES")
            reasons.append(f"Market {m.venue}:{m.market_id} lacks resolution rules_text.")
        dt = _parse_iso_utc(m.close_time_utc)
        if dt is None:
            trap_codes.append("MISSING_CLOSE_TIME")
            reasons.append(f"Market {m.venue}:{m.market_id} lacks close_time_utc.")
        else:
            if dt <= now:
                trap_codes.append("INACTIVE_OR_HALTED_MARKET")
                reasons.append(f"Market {m.venue}:{m.market_id} close_time_utc={m.close_time_utc} is in the past.")
            close_dts.append(dt)

        if RESIDUAL_BUCKET_REGEX.search(m.question):
            has_residual_bucket = True
        if EXHAUSTIVE_RULES_REGEX.search(m.rules_text):
            has_explicit_exhaustive_rules = True

    if len(close_dts) >= 2:
        span_hours = (max(close_dts) - min(close_dts)).total_seconds() / 3600.0
        if span_hours > max_cutoff_delta_hours:
            trap_codes.append("CUTOFF_TIMEZONE_MISMATCH")
            reasons.append(f"Dutch-book legs have misaligned close_time_utc (span={span_hours:.2f}h).")

    # Fail-closed exhaustive partition proof
    all_marked_exhaustive = bool(markets) and all(m.exhaustive_partition for m in markets)
    proven_exhaustive = (
        exhaustive_partition is True
        or all_marked_exhaustive
        or (has_residual_bucket and has_explicit_exhaustive_rules)
    )
    if not proven_exhaustive:
        trap_codes.append("NON_MUTUALLY_EXCLUSIVE")
        reasons.append(
            "Bundle lacks verified exhaustive partition proof (omitted residual 'Other/Field' outcome or unverified partition)."
        )

    unique_codes = list(dict.fromkeys(trap_codes))
    equivalent = len(unique_codes) == 0
    return ResolutionAuditResult(
        equivalent=equivalent,
        verdict=AuditVerdict.VERIFIED if equivalent else AuditVerdict.QUARANTINED,
        reasons=reasons,
        trap_codes=unique_codes,
    )
