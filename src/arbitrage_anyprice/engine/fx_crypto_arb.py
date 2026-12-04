"""Gen-2 Cross-rail FX, Digital-Asset Spread & ICANN RDAP Domain Valuation Engine.

Hardened against VULN-22:
- Strictly requires executable bid > 0 and ask > 0 on BOTH legs for cross-venue AND implied EUR/USD checks
- NEVER computes VERIFIED arbitrage from non-executable last_price-only quotes
- Deducts conservative exchange taker + wire/conversion transfer friction
"""

from __future__ import annotations

import math

from arbitrage_anyprice.models import (
    AuditVerdict,
    DigitalAssetQuote,
    MacroFXRate,
    RDAPDomainRecord,
    SpreadEvaluation,
    utc_now_iso,
)

CRYPTO_VENUE_TAKER_BPS: dict[str, float] = {
    "coinbase": 40.0,
    "kraken": 26.0,
    "coingecko": 30.0,
    "binance": 10.0,
}


def _has_executable_book(q: DigitalAssetQuote) -> bool:
    return (
        q.bid is not None
        and q.ask is not None
        and math.isfinite(q.bid)
        and math.isfinite(q.ask)
        and q.bid > 0.0
        and q.ask > 0.0
        and q.ask >= q.bid
    )


def evaluate_cross_rail_fx_crypto_spreads(
    digital_assets: list[DigitalAssetQuote],
    macro_fx_rates: list[MacroFXRate],
    *,
    notional_usd: float = 10_000.0,
    network_transfer_usd: float = 5.0,
) -> list[SpreadEvaluation]:
    """Compare same-asset executable bid/ask across live public venues and executable implied EUR/USD vs Frankfurter."""
    evaluations: list[SpreadEvaluation] = []

    # 1. Cross-venue same-pair comparison (executable bid/ask ONLY)
    by_pair: dict[tuple[str, str], list[DigitalAssetQuote]] = {}
    for q in digital_assets:
        if q.venue.lower() == "coingecko":
            continue
        if not _has_executable_book(q):
            continue
        by_pair.setdefault((q.symbol.upper(), q.quote_currency.upper()), []).append(q)

    for (symbol, quote_ccy), quotes in by_pair.items():
        if len(quotes) < 2:
            continue
        buyer = min(quotes, key=lambda q: q.ask or float("inf"))
        seller = max(quotes, key=lambda q: q.bid or 0.0)
        if buyer.venue == seller.venue or buyer.ask is None or seller.bid is None:
            continue

        gross_pct = ((seller.bid - buyer.ask) / buyer.ask) * 100.0
        fee_bps_total = CRYPTO_VENUE_TAKER_BPS.get(buyer.venue.lower(), 30.0) + CRYPTO_VENUE_TAKER_BPS.get(
            seller.venue.lower(), 30.0
        )
        transfer_drag_pct = (network_transfer_usd / max(notional_usd, 1.0)) * 100.0
        fee_drag_pct = (fee_bps_total / 100.0) + transfer_drag_pct
        net_pct = gross_pct - fee_drag_pct

        is_verified = math.isfinite(net_pct) and net_pct > 0.0 and gross_pct > 0.0
        evaluations.append(
            SpreadEvaluation(
                arena="fx_crypto_cross_rail",
                opportunity_key=f"{symbol}/{quote_ccy}:{buyer.venue}->{seller.venue}",
                title=f"Cross-Venue {symbol}/{quote_ccy}: Buy {buyer.venue} ({buyer.ask:.4f}) -> Sell {seller.venue} ({seller.bid:.4f})",
                venue_a=buyer.venue,
                venue_b=seller.venue,
                instrument_a=f"{symbol}/{quote_ccy}",
                instrument_b=f"{symbol}/{quote_ccy}",
                gross_edge_pct=round(gross_pct, 4),
                fee_drag_pct=round(fee_drag_pct, 4),
                net_edge_pct=round(net_pct, 4),
                executable_notional_usd=notional_usd if is_verified else 0.0,
                audit_status=AuditVerdict.VERIFIED if is_verified else AuditVerdict.QUARANTINED,
                quarantine_reasons=[]
                if is_verified
                else [
                    f"Cross-venue gross spread ({gross_pct:.4f}%) does not clear taker fees + transfer drag ({fee_drag_pct:.4f}%)."
                ],
                trap_category="" if is_verified else "FX_CRYPTO_FEE_WIPEOUT",
                details={
                    "buy_ask": buyer.ask,
                    "sell_bid": seller.bid,
                    "fee_bps_total": fee_bps_total,
                    "transfer_drag_pct": round(transfer_drag_pct, 4),
                },
                captured_at_utc=utc_now_iso(),
            )
        )

    # 2. Implied crypto EUR/USD FX rate vs Frankfurter ECB reference rate (VULN-22: executable bid/ask ONLY!)
    eur_usd_ref: float | None = None
    for fx in macro_fx_rates:
        if fx.metric_type == "FX" and fx.base_currency == "USD" and fx.quote_currency == "EUR" and fx.rate > 0:
            eur_usd_ref = 1.0 / fx.rate
            break

    if eur_usd_ref is not None:
        btc_usd_all = [q for q in digital_assets if q.symbol.upper() == "BTC" and q.quote_currency.upper() == "USD" and q.venue != "coingecko"]
        btc_eur_all = [q for q in digital_assets if q.symbol.upper() == "BTC" and q.quote_currency.upper() == "EUR" and q.venue != "coingecko"]
        if btc_usd_all and btc_eur_all:
            q_usd = btc_usd_all[0]
            q_eur = btc_eur_all[0]
            if not (_has_executable_book(q_usd) and _has_executable_book(q_eur)):
                evaluations.append(
                    SpreadEvaluation(
                        arena="fx_crypto_cross_rail",
                        opportunity_key=f"IMPLIED_EURUSD:{q_usd.venue}:{q_eur.venue}",
                        title=f"Implied BTC EUR/USD ({q_usd.venue}/{q_eur.venue}) vs Frankfurter ECB ({eur_usd_ref:.5f})",
                        venue_a=q_usd.venue,
                        venue_b="frankfurter_ecb",
                        instrument_a="BTC/USD÷BTC/EUR",
                        instrument_b="EUR/USD",
                        gross_edge_pct=0.0,
                        fee_drag_pct=0.75,
                        net_edge_pct=0.0,
                        executable_notional_usd=0.0,
                        audit_status=AuditVerdict.QUARANTINED,
                        quarantine_reasons=[
                            "Missing executable bid/ask quote on BTC/USD or BTC/EUR leg; last_price-only implied FX arbitrage is forbidden."
                        ],
                        trap_category="MISSING_EXECUTABLE_QUOTES",
                        details={
                            "frankfurter_eur_usd": round(eur_usd_ref, 6),
                            "btc_usd_bid": q_usd.bid,
                            "btc_usd_ask": q_usd.ask,
                            "btc_eur_bid": q_eur.bid,
                            "btc_eur_ask": q_eur.ask,
                        },
                        captured_at_utc=utc_now_iso(),
                    )
                )
            else:
                assert q_usd.bid is not None and q_usd.ask is not None
                assert q_eur.bid is not None and q_eur.ask is not None
                # Executable directional bounds:
                # Direction 1: Buy BTC/EUR at ask, sell BTC/USD at bid -> receives (q_usd.bid / q_eur.ask) USD per EUR
                # Direction 2: Buy BTC/USD at ask, sell BTC/EUR at bid -> pays (q_usd.ask / q_eur.bid) USD per EUR
                implied_sell_eur_rate = q_usd.bid / q_eur.ask
                implied_buy_eur_rate = q_usd.ask / q_eur.bid
                edge_dir1 = ((implied_sell_eur_rate - eur_usd_ref) / eur_usd_ref) * 100.0
                edge_dir2 = ((eur_usd_ref - implied_buy_eur_rate) / eur_usd_ref) * 100.0
                best_gross_pct = max(edge_dir1, edge_dir2)
                rail_drag_pct = 0.75
                net_pct = best_gross_pct - rail_drag_pct
                is_verified = math.isfinite(net_pct) and net_pct > 0.0
                evaluations.append(
                    SpreadEvaluation(
                        arena="fx_crypto_cross_rail",
                        opportunity_key=f"IMPLIED_EURUSD:{q_usd.venue}:{q_eur.venue}",
                        title=f"Implied BTC EUR/USD ({implied_sell_eur_rate:.5f}–{implied_buy_eur_rate:.5f}) vs Frankfurter ECB ({eur_usd_ref:.5f})",
                        venue_a=q_usd.venue,
                        venue_b="frankfurter_ecb",
                        instrument_a="BTC/USD÷BTC/EUR",
                        instrument_b="EUR/USD",
                        gross_edge_pct=round(best_gross_pct, 4),
                        fee_drag_pct=rail_drag_pct,
                        net_edge_pct=round(net_pct, 4),
                        executable_notional_usd=notional_usd if is_verified else 0.0,
                        audit_status=AuditVerdict.VERIFIED if is_verified else AuditVerdict.QUARANTINED,
                        quarantine_reasons=[]
                        if is_verified
                        else [
                            f"Executable implied EUR/USD edge ({best_gross_pct:.4f}%) does not clear cross-rail FX+exchange friction ({rail_drag_pct:.2f}%)."
                        ],
                        trap_category="" if is_verified else "FX_RAIL_FRICTION_WIPEOUT",
                        details={
                            "implied_sell_eur_rate": round(implied_sell_eur_rate, 6),
                            "implied_buy_eur_rate": round(implied_buy_eur_rate, 6),
                            "frankfurter_eur_usd": round(eur_usd_ref, 6),
                            "btc_usd_bid": q_usd.bid,
                            "btc_usd_ask": q_usd.ask,
                            "btc_eur_bid": q_eur.bid,
                            "btc_eur_ask": q_eur.ask,
                        },
                        captured_at_utc=utc_now_iso(),
                    )
                )

    return evaluations


def assess_rdap_domain_signals(records: list[RDAPDomainRecord]) -> list[dict[str, object]]:
    """Surface RDAP domain expiry/redemption status signals."""
    signals: list[dict[str, object]] = []
    for r in records:
        status_lower = [s.lower() for s in r.status]
        risk_flags = [
            s
            for s in status_lower
            if any(k in s for k in ("redemption", "pendingdelete", "pending delete", "clienthold", "serverhold"))
        ]
        expiring_soon = r.days_to_expiry is not None and r.days_to_expiry <= 90
        signals.append(
            {
                "domain": r.domain,
                "tld": r.tld,
                "registrar": r.registrar,
                "expiration_date_utc": r.expiration_date_utc,
                "days_to_expiry": r.days_to_expiry,
                "expiring_soon": expiring_soon,
                "risk_flags": risk_flags,
                "status": r.status,
            }
        )
    return signals
