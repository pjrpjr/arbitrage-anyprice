"""Live FX (Frankfurter), FRED DFF risk-free rate, Digital Assets (CoinGecko/Kraken/Coinbase) & ICANN RDAP."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any

import httpx

from arbitrage_anyprice.config import AppConfig
from arbitrage_anyprice.connectors.http_client import fetch_json_with_retry
from arbitrage_anyprice.models import (
    DigitalAssetQuote,
    MacroFXRate,
    RDAPDomainRecord,
    utc_now_iso,
)

FRANKFURTER_URLS = [
    "https://api.frankfurter.dev/v1/latest?base=USD",
    "https://api.frankfurter.app/latest?from=USD",
]
FRED_DFF_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFF"
COINGECKO_SIMPLE_URL = "https://api.coingecko.com/api/v3/simple/price"
KRAKEN_TICKER_URL = "https://api.kraken.com/0/public/Ticker"
COINBASE_PRODUCTS = [
    ("BTC-USD", "BTC", "USD"),
    ("ETH-USD", "ETH", "USD"),
    ("BTC-EUR", "BTC", "EUR"),
    ("USDT-USD", "USDT", "USD"),
    ("USDC-EUR", "USDC", "EUR"),
]
IANA_RDAP_DNS_URL = "https://data.iana.org/rdap/dns.json"


async def fetch_frankfurter_fx(client: httpx.AsyncClient) -> list[MacroFXRate]:
    captured_at = utc_now_iso()
    data: Any = None
    used_url = ""
    for url in FRANKFURTER_URLS:
        try:
            data = await fetch_json_with_retry(client, "GET", url, retries=1)
            used_url = url
            if isinstance(data, dict) and data.get("rates"):
                break
        except Exception:  # noqa: BLE001
            continue

    if not isinstance(data, dict) or not isinstance(data.get("rates"), dict):
        return []

    base = str(data.get("base") or "USD").upper()
    as_of = str(data.get("date") or captured_at[:10])
    out: list[MacroFXRate] = []
    for ccy, rate in data["rates"].items():
        try:
            r_val = float(rate)
        except (TypeError, ValueError):
            continue
        if r_val > 0:
            out.append(
                MacroFXRate(
                    source="frankfurter",
                    metric_type="FX",
                    base_currency=base,
                    quote_currency=str(ccy).upper(),
                    rate=r_val,
                    as_of_date=as_of,
                    captured_at_utc=captured_at,
                )
            )
    _ = used_url
    return out


async def fetch_fred_dff_rate(client: httpx.AsyncClient) -> MacroFXRate | None:
    """Fetch live Federal Funds Effective Rate (DFF) from FRED CSV and NY Fed EFFR concurrently.

    Prefers FRED DFF when both succeed; falls back seamlessly to official NY Fed EFFR (the exact
    primary series FRED republishes) so transient FRED proxy latency never drops risk-free carry.
    """
    import asyncio

    captured_at = utc_now_iso()

    async def _try_fred() -> MacroFXRate | None:
        try:
            resp = await client.get(
                "https://fred.stlouisfed.org/graph/fredgraph.csv",
                params={"id": "DFF", "cosd": "2026-11-01"},
                headers={"Accept": "text/csv, text/plain, */*"},
                timeout=25.0,
            )
            resp.raise_for_status()
            reader = csv.reader(io.StringIO(resp.text))
            latest_date = ""
            latest_rate: float | None = None
            for row in reader:
                if len(row) < 2:
                    continue
                date_str, val_str = row[0].strip(), row[1].strip()
                if not date_str or date_str.upper() in {"DATE", "OBSERVATION_DATE"} or val_str in {"", "."}:
                    continue
                try:
                    val = float(val_str)
                    latest_date = date_str
                    latest_rate = val
                except ValueError:
                    continue
            if latest_rate is not None:
                return MacroFXRate(
                    source="fred",
                    metric_type="RISK_FREE_RATE",
                    base_currency="USD",
                    quote_currency="DFF_ANNUAL_PCT",
                    rate=latest_rate,
                    as_of_date=latest_date,
                    captured_at_utc=captured_at,
                )
        except Exception:  # noqa: BLE001
            return None
        return None

    async def _try_nyfed() -> MacroFXRate | None:
        try:
            data = await fetch_json_with_retry(
                client,
                "GET",
                "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/5.json",
                retries=1,
            )
            rates = data.get("refRates") if isinstance(data, dict) else []
            if isinstance(rates, list) and rates:
                top = rates[0]
                effr = top.get("percentRate")
                if effr is not None:
                    return MacroFXRate(
                        source="nyfed_effr",
                        metric_type="RISK_FREE_RATE",
                        base_currency="USD",
                        quote_currency="DFF_ANNUAL_PCT",
                        rate=float(effr),
                        as_of_date=str(top.get("effectiveDate") or captured_at[:10]),
                        captured_at_utc=captured_at,
                    )
        except Exception:  # noqa: BLE001
            return None
        return None

    fred_res, nyfed_res = await asyncio.gather(_try_fred(), _try_nyfed())
    return fred_res or nyfed_res


async def fetch_digital_asset_quotes(client: httpx.AsyncClient) -> list[DigitalAssetQuote]:
    """Fetch live public quotes from CoinGecko, Kraken, and Coinbase Exchange public tickers."""
    captured_at = utc_now_iso()
    quotes: list[DigitalAssetQuote] = []

    # 1. CoinGecko public simple/price
    try:
        cg = await fetch_json_with_retry(
            client,
            "GET",
            COINGECKO_SIMPLE_URL,
            params={
                "ids": "bitcoin,ethereum,usd-coin,tether",
                "vs_currencies": "usd,eur",
                "include_24hr_vol": "true",
            },
            retries=1,
        )
        cg_map = {"bitcoin": "BTC", "ethereum": "ETH", "usd-coin": "USDC", "tether": "USDT"}
        if isinstance(cg, dict):
            for cg_id, sym in cg_map.items():
                entry = cg.get(cg_id)
                if not isinstance(entry, dict):
                    continue
                for ccy in ("usd", "eur"):
                    p = entry.get(ccy)
                    if isinstance(p, (int, float)) and p > 0:
                        vol = float(entry.get(f"{ccy}_24h_vol") or 0.0)
                        quotes.append(
                            DigitalAssetQuote(
                                venue="coingecko",
                                symbol=sym,
                                quote_currency=ccy.upper(),
                                last_price=float(p),
                                volume_24h_usd=round(vol, 2) if ccy == "usd" else 0.0,
                                captured_at_utc=captured_at,
                            )
                        )
    except Exception:  # noqa: BLE001
        pass

    # 2. Kraken public Ticker (executable best bid & ask)
    try:
        kr = await fetch_json_with_retry(
            client,
            "GET",
            KRAKEN_TICKER_URL,
            params={"pair": "XXBTZUSD,ETHUSD,XBTEUR,USDCUSD,USDTUSD,USDCEUR,ZEURZUSD"},
            retries=1,
        )
        kr_result = kr.get("result") if isinstance(kr, dict) else {}
        kr_sym_map = {
            "XXBTZUSD": ("BTC", "USD"),
            "XBTUSD": ("BTC", "USD"),
            "XETHZUSD": ("ETH", "USD"),
            "ETHUSD": ("ETH", "USD"),
            "XXBTZEUR": ("BTC", "EUR"),
            "XBTEUR": ("BTC", "EUR"),
            "USDCUSD": ("USDC", "USD"),
            "USDCEUR": ("USDC", "EUR"),
            "ZEURZUSD": ("EUR", "USD"),
            "USDTZUSD": ("USDT", "USD"),
            "USDTUSD": ("USDT", "USD"),
        }
        if isinstance(kr_result, dict):
            for pair_key, payload in kr_result.items():
                if not isinstance(payload, dict) or pair_key not in kr_sym_map:
                    continue
                sym, qccy = kr_sym_map[pair_key]
                ask = float(payload["a"][0]) if payload.get("a") else None
                bid = float(payload["b"][0]) if payload.get("b") else None
                last = float(payload["c"][0]) if payload.get("c") else (ask or bid or 0.0)
                vol_units = float(payload["v"][1]) if payload.get("v") and len(payload["v"]) >= 2 else 0.0
                if last > 0:
                    quotes.append(
                        DigitalAssetQuote(
                            venue="kraken",
                            symbol=sym,
                            quote_currency=qccy,
                            bid=bid,
                            ask=ask,
                            last_price=last,
                            volume_24h_usd=round(vol_units * last, 2) if qccy == "USD" else 0.0,
                            captured_at_utc=captured_at,
                        )
                    )
    except Exception:  # noqa: BLE001
        pass

    # 3. Coinbase Exchange public product ticker (executable best bid & ask)
    for product_id, sym, qccy in COINBASE_PRODUCTS:
        try:
            cb = await fetch_json_with_retry(
                client,
                "GET",
                f"https://api.exchange.coinbase.com/products/{product_id}/ticker",
                retries=1,
            )
            if isinstance(cb, dict):
                bid = float(cb["bid"]) if cb.get("bid") else None
                ask = float(cb["ask"]) if cb.get("ask") else None
                last = float(cb["price"]) if cb.get("price") else (ask or bid or 0.0)
                vol_units = float(cb.get("volume") or 0.0)
                if last > 0:
                    quotes.append(
                        DigitalAssetQuote(
                            venue="coinbase",
                            symbol=sym,
                            quote_currency=qccy,
                            bid=bid,
                            ask=ask,
                            last_price=last,
                            volume_24h_usd=round(vol_units * last, 2) if qccy == "USD" else 0.0,
                            captured_at_utc=captured_at,
                        )
                    )
        except Exception:  # noqa: BLE001
            continue

    return quotes


async def fetch_rdap_domains(
    client: httpx.AsyncClient,
    config: AppConfig,
) -> list[RDAPDomainRecord]:
    """Resolve live ICANN RDAP bootstrap services and fetch domain expiry/status metadata concurrently."""
    import asyncio

    captured_at = utc_now_iso()
    now_dt = datetime.now(timezone.utc)

    bootstrap = await fetch_json_with_retry(client, "GET", IANA_RDAP_DNS_URL, retries=1)
    services = bootstrap.get("services") if isinstance(bootstrap, dict) else []
    tld_to_base: dict[str, str] = {}
    for entry in services or []:
        if isinstance(entry, list) and len(entry) >= 2:
            tlds, urls = entry[0], entry[1]
            if isinstance(tlds, list) and isinstance(urls, list) and urls:
                base_url = str(urls[0]).rstrip("/")
                for tld in tlds:
                    tld_to_base[str(tld).lower().lstrip(".")] = base_url

    async def _fetch_one(domain: str) -> RDAPDomainRecord | None:
        parts = domain.lower().strip().rsplit(".", 1)
        if len(parts) != 2:
            return None
        tld = parts[1]
        base = tld_to_base.get(tld)
        if not base:
            return None
        rdap_url = f"{base}/domain/{domain.lower().strip()}"
        try:
            data = await asyncio.wait_for(
                fetch_json_with_retry(client, "GET", rdap_url, retries=1),
                timeout=22.0,
            )
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(data, dict):
            return None

        reg_date: str | None = None
        exp_date: str | None = None
        for ev in data.get("events") or []:
            if not isinstance(ev, dict):
                continue
            action = str(ev.get("eventAction") or "").lower()
            ev_date = str(ev.get("eventDate") or "").strip() or None
            if action == "registration":
                reg_date = ev_date
            elif action == "expiration":
                exp_date = ev_date

        days_to_expiry: int | None = None
        if exp_date:
            try:
                s = exp_date[:-1] + "+00:00" if exp_date.endswith("Z") else exp_date
                exp_dt = datetime.fromisoformat(s)
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                days_to_expiry = int((exp_dt.astimezone(timezone.utc) - now_dt).total_seconds() // 86400)
            except ValueError:
                days_to_expiry = None

        registrar = ""
        for ent in data.get("entities") or []:
            if isinstance(ent, dict) and "registrar" in [str(r).lower() for r in (ent.get("roles") or [])]:
                vcard = ent.get("vcardArray")
                if isinstance(vcard, list) and len(vcard) >= 2 and isinstance(vcard[1], list):
                    for prop in vcard[1]:
                        if isinstance(prop, list) and len(prop) >= 4 and prop[0] == "fn":
                            registrar = str(prop[3])
                            break
                if registrar:
                    break

        statuses = [str(s) for s in (data.get("status") or []) if s]
        return RDAPDomainRecord(
            domain=domain.lower().strip(),
            tld=tld,
            registrar=registrar,
            status=statuses,
            registration_date_utc=reg_date,
            expiration_date_utc=exp_date,
            days_to_expiry=days_to_expiry,
            rdap_url=rdap_url,
            captured_at_utc=captured_at,
        )

    fetched = await asyncio.gather(*(_fetch_one(d) for d in config.rdap_domains_sample))
    return [r for r in fetched if r is not None]
