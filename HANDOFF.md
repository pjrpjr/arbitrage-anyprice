# HANDOFF — MAINLINE-M11-ARBITRAGE-ANYPRICE

- **Git Branch**: `cloud/mainline-m11-arbitrage-anyprice` (base `8b2ddd7`)
- **Verdict**: `PASS_VERIFIED` (`2026-12-07T06:35:28Z`, strictly read-only, zero custody)

## Files Changed / Added
- `src/arbitrage_anyprice/models.py`: added `FeedGuardStatus`, `LiveFeedReceipt`, `EnergyPricePoint`, `EnergyZoneQuote`.
- `src/arbitrage_anyprice/connectors/http_client.py`: added `sha256_bytes`, `is_valid_sha256_hex`, `verify_feed_receipt_bytes`, strict RFC-8259 JSON decoding (rejects `NaN`/`Infinity`), and `fetch_json_with_receipt`.
- `src/arbitrage_anyprice/connectors/openrouter.py`: hardened `_to_float_raw` against `NaN`/`Inf`/`bool`; added `parse_openrouter_payload_with_receipt` and `fetch_openrouter_models_with_receipt` with stale/malformed/CDN-Date negative controls.
- `src/arbitrage_anyprice/connectors/energy_charts.py`: new read-only Fraunhofer Energy-Charts connector (`/price?bzn=...`) with raw-body SHA-256 receipts, EPEX negative-price support (`[-500, 5000]` EUR/MWh), rate-limit handling, and stale/malformed/unit/monotonicity guards.
- `src/arbitrage_anyprice/engine/pareto_frontier.py`: exact multi-objective Pareto-frontier detector (`compute_pareto_frontier`, `detect_openrouter_pareto_frontier`, `detect_energy_charts_pareto_frontier`, `evaluate_public_pricing_pareto`) with fail-closed staleness, cross-feed clock-skew, `:free`/`$0`/`-1` exclusion, and SHA-256 frontier receipts.
- `src/arbitrage_anyprice/storage/ledger.py`: added read-only `query_latest_llm_models` (zero schema changes; full `verify_report.py` parity preserved).
- `src/arbitrage_anyprice/server/app.py`: added read-only `GET /api/v1/pareto/openrouter` endpoint (existing 6 MCP tools & security headers untouched).
- `scripts/run_pareto_audit.py`: live CLI auditor for OpenRouter + Fraunhofer Energy-Charts emitting receipted JSON (`exit 0` verified, `exit 2` fail-closed).
- `tests/test_pareto_frontier_and_receipts.py`: 24 deterministic unit & negative-control tests.
- `SOTA_SCOREBOARD.json`, `HANDOFF.md`: mission done-proof artifacts.

## Passing Verification Commands
```bash
.venv/bin/pytest -v -W error -k "not TestLiveLedgerRealityAudit"
python3 scripts/verify_report.py --manifest-only
.venv/bin/python scripts/run_pareto_audit.py
```

## Measured Results
- **Deterministic Tests**: `103/103 PASSED` (79 existing + 24 new Pareto/receipt/negative-control tests), `0` warnings, `0` skipped.
- **Report Manifest Check**: `PASS` (`3` artifacts verified against `574960c7...`).
- **Live Public Feed Audit (`VERIFIED`, cross-feed skew `2.0s`)**:
  - OpenRouter (`/api/v1/models`): `464` live models (`917,260` B, SHA-256 `9c83520a5b00...f5a1ab`), `440` paid eligible, `9` all-model frontier / `431` dominated, `13` open-weight 3D frontier / `80` eligible, `24` `:free`/dynamic endpoints quarantined.
  - Fraunhofer Energy-Charts (`DE-LU`, `FR`, `NL`, `NO2`, `96` x 15m slots each): `NO2` (mean `229.66`, std `20.35` EUR/MWh) & `NL` (min `166.81` EUR/MWh) on Pareto frontier; `DE-LU` (+53.53% vs `NO2`, peak-offpeak spread `533.93` EUR/MWh) & `FR` (+38.22%) dominated.
  - Combined Receipts SHA-256: `f26c1b28672bc2f71214fe718669953bb6a24e300b77981a497d14581f7c24d7`
  - Frontier SHA-256: `7d0a6b02c2748ea253cc879c1021ca054bfb69ac7f18d6c477ed13a61bb9f671`

## Wave+1 Follow-Up (`ambition-fast-cash` Foreman)
1. Review & merge PR from `cloud/mainline-m11-arbitrage-anyprice` into `main` after CI green.
2. Add optional `exclude_batch_endpoints=True` toggle on `/api/v1/pareto/openrouter` for strict real-time-only vs `:batch` separation, and wire an x402-metered `/api/v1/x402/pareto` live feed endpoint.
3. Persist Energy-Charts zone quotes into a versioned v2 ledger migration (co-updating `scripts/verify_report.py`) to track multi-day power-adjusted GPU compute arbitrage.
