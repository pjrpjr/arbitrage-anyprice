# Arbitrage-AnyPrice — Reproducible Cross-Market Inefficiency & Compute-Arbitrage Report

- **Generated UTC**: `2026-12-04T12:26:32Z`
- **Latest Poll Run ID**: `run-8e7562dc4ba6` (`status=partial_ok`, `errors=4`)
- **Snapshot Completed UTC**: `2026-12-04T12:13:52Z`
- **SQLite WAL Chain Runs**: `40` (capture span: `11.4253h`, `chain_valid=True`)
- **Deep SHA-256 Chain Head**: `f1e4ef74c9257eec3fab907891efc736959fda2454deff62fd02a9fdb4b5e37d`
- **Live Risk-Free Carry Benchmark**: Unavailable
- **Compliance Posture**: Strictly read-only quantitative analytics (`$0` client custody, zero automated trading).

---

## 1. Live Multi-Venue Coverage Summary

| Arena / Feed | Live Count | Venue Breakdown |
| :--- | ---: | :--- |
| **Prediction Contracts** | `1436` | `{"kalshi": 1216, "manifold": 200, "metaculus": 20}` |
| **L2 Orderbooks (Sorted)** | `14` | Polymarket CLOB + Kalshi v2 `orderbook_fp` |
| **LLM API Endpoints** | `468` | OpenRouter (`171` verified open-weight) |
| **GPU Spot & Cloud Offers** | `42` | `{"runpod": 42}` |
| **Macro FX & Risk-Free Carry** | `29` | Frankfurter ECB FX + NY Fed EFFR / FRED DFF |
| **Digital-Asset Spot Quotes** | `0` | `{}` |
| **ICANN RDAP Domains** | `0` | Live Verisign `.com` & Identity Digital `.ai` expiry checks |

---

## 2. Top Verified & Advisory Live Spreads (Net of Fees, Haircuts & Realism Gates)

| Arena | Opportunity | Gross % | Haircut / Fee % | Net Edge % | Est. Monthly Notional $ | Status |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| `compute_gpu_vs_api` | Compute Arb: 1x MI350X (runpod) vs anthracite-org/magnum-v4-72b [INT4] | `58.47%` | `3.55%` | **`54.92%`** | `$4,290.48` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 1x B200 (runpod) vs anthracite-org/magnum-v4-72b [INT4] | `54.37%` | `5.70%` | **`48.66%`** | `$4,843.80` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 1x MI350X (runpod) vs mistralai/mistral-large-2407 [INT4] | `26.10%` | `6.31%` | **`19.78%`** | `$4,290.48` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 1x RTX 5090 (runpod) vs qwen/qwen-2.5-coder-32b-instruct [INT4] | `26.31%` | `9.21%` | **`17.10%`** | `$558.90` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 1x MI350X (runpod) vs qwen/qwen-2.5-coder-32b-instruct [INT4] | `22.58%` | `6.61%` | **`15.96%`** | `$4,290.48` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 1x B200 (runpod) vs mistralai/mistral-large-2407 [INT4] | `18.80%` | `10.15%` | **`8.64%`** | `$4,843.80` | `ADVISORY_COMPUTE` |
| `compute_gpu_vs_api` | Compute Arb: 1x MI350X (runpod) vs mistralai/mixtral-8x22b-instruct [INT4] | `15.28%` | `7.24%` | **`8.04%`** | `$4,290.48` | `ADVISORY_COMPUTE` |

---

## 3. Resolution-Rule Equivalence Firewall — Live Quarantined Phantom Traps

All pairs below were **blocked fail-closed** from entering executable cash arbitrage:

| Arena | Trap Category | Candidate | Blocking Diff Reason |
| :--- | :--- | :--- | :--- |

---

## 5. Independent Cryptographic Verification

Any external quant or AI-infrastructure engineer can independently reproduce and verify the deep row-level SHA-256 chain, manifest checksums, and zero-phantom invariants using Python stdlib only:

```bash
python3 scripts/verify_report.py
```
