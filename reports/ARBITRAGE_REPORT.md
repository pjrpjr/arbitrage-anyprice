# Arbitrage-AnyPrice — Reproducible Cross-Market Inefficiency & Compute-Arbitrage Report

- **Generated UTC**: `2026-12-04T09:48:06Z`
- **Latest Poll Run ID**: `run-1f47a583f5cd` (`status=ok`, `errors=0`)
- **Snapshot Completed UTC**: `2026-12-04T09:29:46Z`
- **SQLite WAL Chain Runs**: `32` (capture span: `8.6903h`, `chain_valid=True`)
- **Deep SHA-256 Chain Head**: `ca847b4e7d002747a72dbc81b9f2f0b0b5f524b416515a2b664eaf901f581354`
- **Live Risk-Free Carry Benchmark**: `3.89%` (nyfed_effr, as of `2026-12-02`)
- **Compliance Posture**: Strictly read-only quantitative analytics (`$0` client custody, zero automated trading).

---

## 1. Live Multi-Venue Coverage Summary

| Arena / Feed | Live Count | Venue Breakdown |
| :--- | ---: | :--- |
| **Prediction Contracts** | `2370` | `{"kalshi": 1650, "manifold": 200, "metaculus": 20, "polymarket": 500}` |
| **L2 Orderbooks (Sorted)** | `48` | Polymarket CLOB + Kalshi v2 `orderbook_fp` |
| **LLM API Endpoints** | `468` | OpenRouter (`171` verified open-weight) |
| **GPU Spot & Cloud Offers** | `496` | `{"azure": 58, "runpod": 39, "vastai": 399}` |
| **Macro FX & Risk-Free Carry** | `30` | Frankfurter ECB FX + NY Fed EFFR / FRED DFF |
| **Digital-Asset Spot Quotes** | `20` | `{"coinbase": 5, "coingecko": 8, "kraken": 7}` |
| **ICANN RDAP Domains** | `3` | Live Verisign `.com` & Identity Digital `.ai` expiry checks |

---

## 2. Top Verified & Advisory Live Spreads (Net of Fees, Haircuts & Realism Gates)

| Arena | Opportunity | Gross % | Haircut / Fee % | Net Edge % | Est. Monthly Notional $ | Status |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: V100 on runpod ($0.23/hr) vs azure On-Demand ($3.06/hr) | `92.48%` | `0.70%` | **`91.78%`** | `$165.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_40GB on vastai ($0.47/hr) vs azure On-Demand ($3.40/hr) | `86.23%` | `0.92%` | **`85.31%`** | `$337.07` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_SXM on vastai ($1.73/hr) vs azure On-Demand ($12.29/hr) | `85.89%` | `0.72%` | **`85.17%`** | `$4,993.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_40GB on vastai ($0.54/hr) vs azure On-Demand ($3.40/hr) | `84.25%` | `1.52%` | **`82.72%`** | `$771.20` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_40GB on vastai ($0.64/hr) vs azure On-Demand ($3.40/hr) | `81.25%` | `1.30%` | **`79.95%`** | `$917.97` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_SXM on runpod ($2.69/hr) vs azure On-Demand ($12.29/hr) | `78.11%` | `2.05%` | **`76.06%`** | `$1,936.80` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_80GB on vastai ($0.87/hr) vs azure On-Demand ($3.67/hr) | `76.37%` | `1.39%` | **`74.99%`** | `$1,249.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_80GB on vastai ($0.87/hr) vs azure On-Demand ($3.67/hr) | `76.34%` | `1.39%` | **`74.95%`** | `$625.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_80GB on vastai ($1.08/hr) vs azure On-Demand ($3.67/hr) | `70.48%` | `1.59%` | **`68.89%`** | `$1,561.28` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_PCIE on runpod ($1.99/hr) vs azure On-Demand ($6.98/hr) | `71.49%` | `2.67%` | **`68.82%`** | `$1,432.80` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 1x A100 80GB (azure) vs anthracite-org/magnum-v4-72b [INT4] | `72.22%` | `3.80%` | **`68.42%`** | `$555.59` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_PCIE on vastai ($2.32/hr) vs azure On-Demand ($6.98/hr) | `66.71%` | `1.98%` | **`64.73%`** | `$1,672.96` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_SXM on vastai ($4.33/hr) vs azure On-Demand ($12.29/hr) | `64.73%` | `1.85%` | **`62.88%`** | `$6,241.47` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_PCIE on vastai ($2.54/hr) vs azure On-Demand ($6.98/hr) | `63.67%` | `2.18%` | **`61.49%`** | `$1,825.60` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 1x A100 PCIE (vastai) vs anthracite-org/magnum-v4-72b [INT4] | `64.44%` | `3.17%` | **`61.27%`** | `$681.30` | `ADVISORY_COMPUTE` |

---

## 3. Resolution-Rule Equivalence Firewall — Live Quarantined Phantom Traps

All pairs below were **blocked fail-closed** from entering executable cash arbitrage:

| Arena | Trap Category | Candidate | Blocking Diff Reason |
| :--- | :--- | :--- | :--- |
| `prediction_cross_venue` | `SUBJECTIVE_ORACLE_ASYMMETRY` | Another Fed rate hike in 2026? (polymarket vs kalshi) | Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=['none'].; Oracle/source set mismatch: Leg A uses ['consensus_media', 'fomc_fed'] vs Leg B uses ['fomc_fed'].; Asymmetric 'fed_rate_metric' defin |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed increase interest rates by 25 bps after the December 2026 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 5.00h (limit=0.25h): A=2026-12-09T23:59:00Z vs B=2026-12-09T18:59:00Z. |
| `prediction_cross_venue` | `SUBJECTIVE_ORACLE_ASYMMETRY` | Will China unban Bitcoin by 2027? (polymarket vs kalshi) | Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=['none'].; Oracle/source set mismatch: Leg A uses ['consensus_media'] vs Leg B uses ['cf_benchmarks']. |
| `prediction_cross_venue` | `PLAY_MONEY_CONFLATION` | Will Marine Le Pen win the 2027 French presidential election? (polymarket vs manifold) | Leg B (manifold:07Y0K0ibLQ2Q3i6QAgBE) is on non-cash calibration/play-money venue 'manifold'; strictly barred from executable cash arbitrage.; Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=[' |
| `prediction_cross_venue` | `SUBJECTIVE_ORACLE_ASYMMETRY` | Will Satoshi move any Bitcoin in 2026? (polymarket vs kalshi) | Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=['none'].; Oracle/source set mismatch: Leg A uses ['consensus_media'] vs Leg B uses ['cf_benchmarks']. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will there be no change in Fed interest rates after the January 2027 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 10.00h (limit=0.25h): A=2027-01-28T04:59:00Z vs B=2027-01-27T18:59:00Z. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed decrease interest rates by 25 bps after the January 2027 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 10.00h (limit=0.25h): A=2027-01-28T04:59:00Z vs B=2027-01-27T18:59:00Z. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed decrease interest rates by 25 bps after the December 2026 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 5.00h (limit=0.25h): A=2026-12-09T23:59:00Z vs B=2026-12-09T18:59:00Z. |
| `prediction_cross_venue` | `ORACLE_SOURCE_MISMATCH` | US recession by end of 2026? (polymarket vs kalshi) | Oracle/source set mismatch: Leg A uses ['bea_gdp', 'nber'] vs Leg B uses ['bea_gdp'].; Asymmetric 'recession' definition: Leg A=['nber_declaration'] vs Leg B=['two_neg_gdp_quarters'].; Close/cutoff UTC timestamps diverge |
| `fx_crypto_cross_rail` | `FX_RAIL_FRICTION_WIPEOUT` | Implied BTC EUR/USD (1.07980–1.08053) vs Frankfurter ECB (1.08270) | Executable implied EUR/USD edge (0.2002%) does not clear cross-rail FX+exchange friction (0.75%). |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will there be no change in Fed interest rates after the December 2026 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 5.00h (limit=0.25h): A=2026-12-09T23:59:00Z vs B=2026-12-09T18:59:00Z. |
| `prediction_cross_venue` | `ORACLE_SOURCE_MISMATCH` | Bitcoin all time high by December 31, 2026? (polymarket vs kalshi) | Oracle/source set mismatch: Leg A uses ['binance'] vs Leg B uses ['cf_benchmarks']. |
| `fx_crypto_cross_rail` | `FX_CRYPTO_FEE_WIPEOUT` | Cross-Venue USDT/USD: Buy kraken (0.9984) -> Sell coinbase (0.9985) | Cross-venue gross spread (0.0050%) does not clear taker fees + transfer drag (0.7100%). |
| `fx_crypto_cross_rail` | `FX_CRYPTO_FEE_WIPEOUT` | Cross-Venue ETH/USD: Buy coinbase (1544.7600) -> Sell kraken (1544.8200) | Cross-venue gross spread (0.0039%) does not clear taker fees + transfer drag (0.7100%). |
| `fx_crypto_cross_rail` | `FX_CRYPTO_FEE_WIPEOUT` | Cross-Venue BTC/USD: Buy coinbase (50827.3000) -> Sell kraken (50827.7000) | Cross-venue gross spread (0.0008%) does not clear taker fees + transfer drag (0.7100%). |

---

## 4. ICANN RDAP Infrastructure Domain Expiry Telemetry

| Domain | Registrar | Expiration UTC | Days Remaining |
| :--- | :--- | :--- | ---: |
| `kalshi.com` | GoDaddy.com, LLC | `2034-09-12T18:08:43Z` | `2839` |
| `polymarket.com` | Squarespace Domains II LLC | `2029-02-04T16:40:33Z` | `793` |
| `vast.ai` | Marcaria International LLC | `2036-06-25T02:18:27Z` | `3490` |

---

## 5. Independent Cryptographic Verification

Any external quant or AI-infrastructure engineer can independently reproduce and verify the deep row-level SHA-256 chain, manifest checksums, and zero-phantom invariants using Python stdlib only:

```bash
python3 scripts/verify_report.py
```
