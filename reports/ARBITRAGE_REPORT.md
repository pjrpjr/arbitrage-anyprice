# Arbitrage-AnyPrice — Reproducible Cross-Market Inefficiency & Compute-Arbitrage Report

- **Generated UTC**: `2026-12-04T01:17:47Z`
- **Latest Poll Run ID**: `run-cc683875dc7f` (`status=ok`, `errors=0`)
- **Snapshot Completed UTC**: `2026-12-04T00:51:03Z`
- **SQLite WAL Chain Runs**: `2` (capture span: `0.0450h`, `chain_valid=True`)
- **Deep SHA-256 Chain Head**: `29b23802d1e71d089b1c79178aafbef797b66cc3240d2bba630b1b2bb9ec6f97`
- **Live Risk-Free Carry Benchmark**: `3.89%` (nyfed_effr, as of `2026-12-02`)
- **Compliance Posture**: Strictly read-only quantitative analytics (`$0` client custody, zero automated trading).

---

## 1. Live Multi-Venue Coverage Summary

| Arena / Feed | Live Count | Venue Breakdown |
| :--- | ---: | :--- |
| **Prediction Contracts** | `2370` | `{"kalshi": 1650, "manifold": 200, "metaculus": 20, "polymarket": 500}` |
| **L2 Orderbooks (Sorted)** | `48` | Polymarket CLOB + Kalshi v2 `orderbook_fp` |
| **LLM API Endpoints** | `468` | OpenRouter (`171` verified open-weight) |
| **GPU Spot & Cloud Offers** | `521` | `{"azure": 58, "runpod": 51, "vastai": 412}` |
| **Macro FX & Risk-Free Carry** | `30` | Frankfurter ECB FX + NY Fed EFFR / FRED DFF |
| **Digital-Asset Spot Quotes** | `20` | `{"coinbase": 5, "coingecko": 8, "kraken": 7}` |
| **ICANN RDAP Domains** | `3` | Live Verisign `.com` & Identity Digital `.ai` expiry checks |

---

## 2. Top Verified & Advisory Live Spreads (Net of Fees, Haircuts & Realism Gates)

| Arena | Opportunity | Gross % | Haircut / Fee % | Net Edge % | Est. Monthly Notional $ | Status |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: V100 on vastai ($0.11/hr) vs azure On-Demand ($3.06/hr) | `96.55%` | `0.24%` | **`96.31%`** | `$75.92` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_40GB on vastai ($0.35/hr) vs azure On-Demand ($3.40/hr) | `89.79%` | `0.69%` | **`89.10%`** | `$999.47` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_40GB on vastai ($0.35/hr) vs azure On-Demand ($3.40/hr) | `89.78%` | `0.70%` | **`89.09%`** | `$500.27` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_SXM on vastai ($1.73/hr) vs azure On-Demand ($12.29/hr) | `85.89%` | `0.72%` | **`85.17%`** | `$4,993.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_SXM on vastai ($1.73/hr) vs azure On-Demand ($12.29/hr) | `85.89%` | `0.72%` | **`85.17%`** | `$2,497.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_SXM on vastai ($1.74/hr) vs azure On-Demand ($12.29/hr) | `85.88%` | `0.90%` | **`84.98%`** | `$1,249.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_40GB on vastai ($0.52/hr) vs azure On-Demand ($3.40/hr) | `84.57%` | `0.84%` | **`83.73%`** | `$377.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_80GB on vastai ($0.87/hr) vs azure On-Demand ($3.67/hr) | `76.34%` | `1.26%` | **`75.09%`** | `$625.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_80GB on vastai ($0.87/hr) vs azure On-Demand ($3.67/hr) | `76.37%` | `1.39%` | **`74.98%`** | `$1,249.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_80GB on vastai ($0.87/hr) vs azure On-Demand ($3.67/hr) | `76.34%` | `1.40%` | **`74.95%`** | `$625.60` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 1x A100 80GB (azure) vs anthracite-org/magnum-v4-72b [INT4] | `72.22%` | `3.80%` | **`68.42%`** | `$555.59` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 2x A100 PCIE (vastai) vs anthracite-org/magnum-v4-72b [INT4] | `69.21%` | `3.04%` | **`66.17%`** | `$549.58` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_PCIE on vastai ($2.31/hr) vs azure On-Demand ($6.98/hr) | `66.90%` | `2.19%` | **`64.71%`** | `$1,663.47` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_PCIE on vastai ($2.33/hr) vs azure On-Demand ($6.98/hr) | `66.56%` | `1.99%` | **`64.57%`** | `$1,680.75` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_PCIE on vastai ($2.47/hr) vs azure On-Demand ($6.98/hr) | `64.61%` | `2.01%` | **`62.60%`** | `$1,778.67` | `ADVISORY_COMPUTE` |

---

## 3. Resolution-Rule Equivalence Firewall — Live Quarantined Phantom Traps

All pairs below were **blocked fail-closed** from entering executable cash arbitrage:

| Arena | Trap Category | Candidate | Blocking Diff Reason |
| :--- | :--- | :--- | :--- |
| `prediction_cross_venue` | `SUBJECTIVE_ORACLE_ASYMMETRY` | Another Fed rate hike in 2026? (polymarket vs kalshi) | Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=['none'].; Oracle/source set mismatch: Leg A uses ['consensus_media', 'fomc_fed'] vs Leg B uses ['fomc_fed'].; Asymmetric 'fed_rate_metric' defin |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed increase interest rates by 25 bps after the December 2026 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 5.00h (limit=0.25h): A=2026-12-09T23:59:00Z vs B=2026-12-09T18:59:00Z. |
| `prediction_cross_venue` | `PLAY_MONEY_CONFLATION` | Will Benjamin Netanyahu be the next Prime Minister of Israel? (polymarket vs manifold) | Leg B (manifold:D453a53a52) is on non-cash calibration/play-money venue 'manifold'; strictly barred from executable cash arbitrage.; Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=['none'].; A |
| `prediction_cross_venue` | `SUBJECTIVE_ORACLE_ASYMMETRY` | Will China unban Bitcoin by 2027? (polymarket vs kalshi) | Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=['none'].; Oracle/source set mismatch: Leg A uses ['consensus_media'] vs Leg B uses ['cf_benchmarks']. |
| `prediction_cross_venue` | `SUBJECTIVE_ORACLE_ASYMMETRY` | Will Satoshi move any Bitcoin in 2026? (polymarket vs kalshi) | Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=['none'].; Oracle/source set mismatch: Leg A uses ['consensus_media'] vs Leg B uses ['cf_benchmarks']. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will there be no change in Fed interest rates after the January 2027 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 10.00h (limit=0.25h): A=2027-01-28T04:59:00Z vs B=2027-01-27T18:59:00Z. |
| `prediction_cross_venue` | `PLAY_MONEY_CONFLATION` | Will Marine Le Pen win the 2027 French presidential election? (polymarket vs manifold) | Leg B (manifold:07Y0K0ibLQ2Q3i6QAgBE) is on non-cash calibration/play-money venue 'manifold'; strictly barred from executable cash arbitrage.; Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=[' |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed increase interest rates by 25 bps after the January 2027 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 10.00h (limit=0.25h): A=2027-01-28T04:59:00Z vs B=2027-01-27T18:59:00Z. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed decrease interest rates by 25 bps after the January 2027 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 10.00h (limit=0.25h): A=2027-01-28T04:59:00Z vs B=2027-01-27T18:59:00Z. |
| `prediction_cross_venue` | `ORACLE_SOURCE_MISMATCH` | US recession by end of 2026? (polymarket vs kalshi) | Oracle/source set mismatch: Leg A uses ['bea_gdp', 'nber'] vs Leg B uses ['bea_gdp'].; Asymmetric 'recession' definition: Leg A=['nber_declaration'] vs Leg B=['two_neg_gdp_quarters'].; Close/cutoff UTC timestamps diverge |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will there be no change in Fed interest rates after the December 2026 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 5.00h (limit=0.25h): A=2026-12-09T23:59:00Z vs B=2026-12-09T18:59:00Z. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed decrease interest rates by 25 bps after the December 2026 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 5.00h (limit=0.25h): A=2026-12-09T23:59:00Z vs B=2026-12-09T18:59:00Z. |
| `fx_crypto_cross_rail` | `FX_RAIL_FRICTION_WIPEOUT` | Implied BTC EUR/USD (1.07992–1.07993) vs Frankfurter ECB (1.08270) | Executable implied EUR/USD edge (0.2553%) does not clear cross-rail FX+exchange friction (0.75%). |
| `prediction_cross_venue` | `ORACLE_SOURCE_MISMATCH` | Bitcoin all time high by December 31, 2026? (polymarket vs kalshi) | Oracle/source set mismatch: Leg A uses ['binance'] vs Leg B uses ['cf_benchmarks']. |
| `fx_crypto_cross_rail` | `FX_CRYPTO_FEE_WIPEOUT` | Cross-Venue BTC/EUR: Buy coinbase (49013.2900) -> Sell kraken (49020.2000) | Cross-venue gross spread (0.0141%) does not clear taker fees + transfer drag (0.7100%). |

---

## 4. ICANN RDAP Infrastructure Domain Expiry Telemetry

| Domain | Registrar | Expiration UTC | Days Remaining |
| :--- | :--- | :--- | ---: |
| `kalshi.com` | GoDaddy.com, LLC | `2034-09-12T18:08:43Z` | `2839` |
| `polymarket.com` | Squarespace Domains II LLC | `2029-02-04T16:40:33Z` | `793` |
| `vast.ai` | Marcaria International LLC | `2036-06-25T02:18:27Z` | `3491` |

---

## 5. Independent Cryptographic Verification

Any external quant or AI-infrastructure engineer can independently reproduce and verify the deep row-level SHA-256 chain, manifest checksums, and zero-phantom invariants using Python stdlib only:

```bash
python3 scripts/verify_report.py
```
