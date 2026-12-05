# Arbitrage-AnyPrice — Reproducible Cross-Market Inefficiency & Compute-Arbitrage Report

- **Generated UTC**: `2026-12-05T00:16:30Z`
- **Latest Chain Head Run ID**: `run-2646cf2065dc` (`status=ok`, `errors=0`, completed `2026-12-05T00:15:07Z`)
- **Display Complete Snapshot Run ID**: `run-2646cf2065dc` (`status=ok`, completed `2026-12-05T00:15:07Z`)
- **SQLite WAL Chain Runs**: `79` (`ok=49`, `partial_ok=30`, capture span: `23.4461h`, `chain_valid=True`)
- **Deep SHA-256 Chain Head**: `574960c724d04eb1f4a25c797d782cd42d86d55d6b7cb587e3bb458ae92d3380`
- **Live Risk-Free Carry Benchmark**: `3.89%` (nyfed_effr, as of `2026-12-03`)
- **Compliance Posture**: Strictly read-only quantitative analytics (`$0` client custody, zero automated trading).

---

## 1. Live Multi-Venue Coverage Summary

| Arena / Feed | Live Count | Venue Breakdown |
| :--- | ---: | :--- |
| **Prediction Contracts** | `2376` | `{"kalshi": 1656, "manifold": 200, "metaculus": 20, "polymarket": 500}` |
| **L2 Orderbooks (Sorted)** | `48` | Polymarket CLOB + Kalshi v2 `orderbook_fp` |
| **LLM API Endpoints** | `474` | OpenRouter (`173` verified open-weight) |
| **GPU Spot & Cloud Offers** | `513` | `{"azure": 58, "runpod": 48, "vastai": 407}` |
| **Macro FX & Risk-Free Carry** | `30` | Frankfurter ECB FX + NY Fed EFFR / FRED DFF |
| **Digital-Asset Spot Quotes** | `20` | `{"coinbase": 5, "coingecko": 8, "kraken": 7}` |
| **ICANN RDAP Domains** | `3` | Live Verisign `.com` & Identity Digital `.ai` expiry checks |

---

## 2. Top Verified & Advisory Live Spreads (Net of Fees, Haircuts & Realism Gates)

| Arena | Opportunity | Gross % | Haircut / Fee % | Net Edge % | Est. Monthly Notional $ | Status |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: V100 on vastai ($0.12/hr) vs azure On-Demand ($3.06/hr) | `96.16%` | `0.26%` | **`95.90%`** | `$84.56` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: V100 on vastai ($0.12/hr) vs azure On-Demand ($3.06/hr) | `95.93%` | `0.41%` | **`95.52%`** | `$89.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: V100 on runpod ($0.23/hr) vs azure On-Demand ($3.06/hr) | `92.48%` | `0.70%` | **`91.78%`** | `$165.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_40GB on vastai ($0.35/hr) vs azure On-Demand ($3.40/hr) | `89.78%` | `0.69%` | **`89.09%`** | `$500.27` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_40GB on vastai ($0.44/hr) vs azure On-Demand ($3.40/hr) | `86.99%` | `0.76%` | **`86.23%`** | `$318.40` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_SXM on vastai ($1.73/hr) vs azure On-Demand ($12.29/hr) | `85.89%` | `0.85%` | **`85.04%`** | `$4,993.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_SXM on vastai ($1.73/hr) vs azure On-Demand ($12.29/hr) | `85.89%` | `0.85%` | **`85.04%`** | `$2,497.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_40GB on vastai ($0.53/hr) vs azure On-Demand ($3.40/hr) | `84.27%` | `1.11%` | **`83.16%`** | `$1,540.27` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_SXM on runpod ($2.69/hr) vs azure On-Demand ($12.29/hr) | `78.11%` | `2.05%` | **`76.06%`** | `$1,936.80` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_80GB on vastai ($0.87/hr) vs azure On-Demand ($3.67/hr) | `76.37%` | `1.38%` | **`74.99%`** | `$1,249.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_80GB on vastai ($0.87/hr) vs azure On-Demand ($3.67/hr) | `76.34%` | `1.38%` | **`74.96%`** | `$625.60` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: A100_80GB on vastai ($0.94/hr) vs azure On-Demand ($3.67/hr) | `74.49%` | `1.29%` | **`73.20%`** | `$674.67` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 1x A100 80GB (azure) vs anthracite-org/magnum-v4-72b [INT4] | `72.22%` | `3.80%` | **`68.42%`** | `$555.59` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 2x A100 PCIE (vastai) vs anthracite-org/magnum-v4-72b [INT4] | `69.21%` | `3.02%` | **`66.18%`** | `$549.35` | `ADVISORY_COMPUTE` |
| `compute_spot_vs_hyperscaler` | GPU Spot Discount: H100_PCIE on vastai ($2.54/hr) vs azure On-Demand ($6.98/hr) | `63.67%` | `2.18%` | **`61.49%`** | `$1,825.60` | `ADVISORY_COMPUTE` |

---

## 3. Resolution-Rule Equivalence Firewall — Live Quarantined Phantom Traps

All pairs below were **blocked fail-closed** from entering executable cash arbitrage:

| Arena | Trap Category | Candidate | Blocking Diff Reason |
| :--- | :--- | :--- | :--- |
| `prediction_cross_venue` | `SUBJECTIVE_ORACLE_ASYMMETRY` | Another Fed rate hike in 2026? (polymarket vs kalshi) | Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=['none'].; Oracle/source set mismatch: Leg A uses ['consensus_media', 'fomc_fed'] vs Leg B uses ['fomc_fed'].; Asymmetric 'fed_rate_metric' defin |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed increase interest rates by 25 bps after the December 2026 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 5.00h (limit=0.25h): A=2026-12-09T23:59:00Z vs B=2026-12-09T18:59:00Z. |
| `prediction_cross_venue` | `SUBJECTIVE_ORACLE_ASYMMETRY` | Will China unban Bitcoin by 2027? (polymarket vs kalshi) | Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=['none'].; Oracle/source set mismatch: Leg A uses ['consensus_media'] vs Leg B uses ['cf_benchmarks']. |
| `prediction_cross_venue` | `SUBJECTIVE_ORACLE_ASYMMETRY` | Will Satoshi move any Bitcoin in 2026? (polymarket vs kalshi) | Subjective/governance oracle asymmetry: Leg A=['consensus_media'] vs Leg B=['none'].; Oracle/source set mismatch: Leg A uses ['consensus_media'] vs Leg B uses ['cf_benchmarks']. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will there be no change in Fed interest rates after the January 2027 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 10.00h (limit=0.25h): A=2027-01-28T04:59:00Z vs B=2027-01-27T18:59:00Z. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed increase interest rates by 25 bps after the January 2027 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 10.00h (limit=0.25h): A=2027-01-28T04:59:00Z vs B=2027-01-27T18:59:00Z. |
| `prediction_cross_venue` | `ORACLE_SOURCE_MISMATCH` | US recession by end of 2026? (polymarket vs kalshi) | Oracle/source set mismatch: Leg A uses ['bea_gdp', 'nber'] vs Leg B uses ['bea_gdp'].; Asymmetric 'recession' definition: Leg A=['nber_declaration'] vs Leg B=['two_neg_gdp_quarters'].; Close/cutoff UTC timestamps diverge |
| `prediction_cross_venue` | `ORACLE_SOURCE_MISMATCH` | Bitcoin all time high by December 31, 2026? (polymarket vs kalshi) | Oracle/source set mismatch: Leg A uses ['binance'] vs Leg B uses ['cf_benchmarks']. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will there be no change in Fed interest rates after the December 2026 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 5.00h (limit=0.25h): A=2026-12-09T23:59:00Z vs B=2026-12-09T18:59:00Z. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed decrease interest rates by 25 bps after the December 2026 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 5.00h (limit=0.25h): A=2026-12-09T23:59:00Z vs B=2026-12-09T18:59:00Z. |
| `prediction_cross_venue` | `ASYMMETRIC_DEFINITION` | Will the Fed decrease interest rates by 25 bps after the January 2027 meeting? (polymarket vs kalshi) | Asymmetric 'fed_rate_metric' definition: Leg A=['target_upper_bound'] vs Leg B=[].; Close/cutoff UTC timestamps diverge by 10.00h (limit=0.25h): A=2027-01-28T04:59:00Z vs B=2027-01-27T18:59:00Z. |
| `fx_crypto_cross_rail` | `FX_CRYPTO_FEE_WIPEOUT` | Cross-Venue ETH/USD: Buy kraken (1402.8200) -> Sell coinbase (1403.1800) | Cross-venue gross spread (0.0257%) does not clear taker fees + transfer drag (0.7100%). |
| `fx_crypto_cross_rail` | `FX_CRYPTO_FEE_WIPEOUT` | Cross-Venue USDT/USD: Buy coinbase (0.9990) -> Sell kraken (0.9991) | Cross-venue gross spread (0.0140%) does not clear taker fees + transfer drag (0.7100%). |
| `fx_crypto_cross_rail` | `FX_CRYPTO_FEE_WIPEOUT` | Cross-Venue USDC/EUR: Buy coinbase (0.9256) -> Sell kraken (0.9257) | Cross-venue gross spread (0.0108%) does not clear taker fees + transfer drag (0.7100%). |
| `fx_crypto_cross_rail` | `FX_CRYPTO_FEE_WIPEOUT` | Cross-Venue BTC/USD: Buy coinbase (44676.1600) -> Sell kraken (44680.6000) | Cross-venue gross spread (0.0099%) does not clear taker fees + transfer drag (0.7100%). |

---

## 4. ICANN RDAP Infrastructure Domain Expiry Telemetry

| Domain | Registrar | Expiration UTC | Days Remaining |
| :--- | :--- | :--- | ---: |
| `kalshi.com` | GoDaddy.com, LLC | `2034-09-12T18:08:43Z` | `2838` |
| `polymarket.com` | Squarespace Domains II LLC | `2029-02-04T16:40:33Z` | `792` |
| `vast.ai` | Marcaria International LLC | `2036-06-25T02:18:27Z` | `3490` |

---

## 5. Independent Cryptographic Verification

Any external quant or AI-infrastructure engineer can independently reproduce and verify the deep row-level SHA-256 chain, manifest checksums, and zero-phantom invariants using Python stdlib only:

```bash
python3 scripts/verify_report.py
```
