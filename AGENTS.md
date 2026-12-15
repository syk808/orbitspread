# AGENTS.md — OrbitSpread (Stellar Soroban Protocol 30)

## Project Overview

OrbitSpread is a 100% fully-collateralized capped option-spread clearinghouse (Call Spread, Put Spread, Binary Event Call) on Stellar Soroban (Protocol 30) featuring real Stellar Asset Contract (SAC) token custody, an anti-smurfing AI Agent Delegation Firewall, cross-ledger `env.crypto().sha256` Commit-Reveal sealed quotes, and a 7-day permissionless post-expiry emergency refund escape hatch.

## Repository Layout

- `contracts/orbitspread/src/lib.rs` — Native Soroban Protocol 30 contract (`soroban-sdk 30.0.0`, `wasm32v1-none`, zero floats, pure `i128` stroops).
- `orbitspread_engine/` — Closed-form Black-Scholes spread pricer & Greeks (`pricer.py`), live Stellar Testnet + Binance spot feeds (`feeds.py`), zero-secret live Horizon/RPC proof verifier (`verifier.py`), and bit-exact Soroban simulator CLI (`simulator.py`).
- `tests/test_orbitspread.py` — 300-spread exact 1-stroop conservation, cross-language 112B SHA-256 vector parity, and AI Agent Firewall invariant tests.
- `docs/index.html` — Live interactive options & AI Agent Firewall terminal deployed via GitHub Pages.

## Live Stellar Testnet Deployment (Protocol 30)

- **Contract ID**: `CDMZRWLHYE6OS6WLZ6COVB2Z34VGR2HZLN6CQK7RCORLVRK22IRFTSMR`
- **Collateral SAC Token (Native XLM)**: `CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC`
- **Deploy Tx**: `f2fff3083005a04d708ead014bb2e6d0a602abd6053728932c9480d0263a1e4e`
- **Agent Policy Delegation Tx**: `064c59c3365a32aed87489ba4292280c30528be8df3c3b4dae152b4034791b87`
- **SHA-256 `commit_quote` Tx**: `08bb052538a9b6d0df342a3166e0b4ccb218a50a1f48c8d1f32d7cfdcdec3f04`
- **Dual-Auth Agent Open Spread + Reveal Tx (`pos_id=1`)**: `dd075733a8beca83389f7b4c1fd0d2273c557ee810271b0281f4127a934a6984`
- **Oracle Settlement Tx (`560` / `1940 XLM`)**: `79fa805758a6f20d29a1109d091752c1f621e6f89e0fbefe22a76c2f2e2642ea`

## How to Run (Single Command)

No API keys or secrets are required (`STELLAR_RPC_URL` defaults to `https://soroban-testnet.stellar.org`, `STELLAR_HORIZON_URL` defaults to `https://horizon-testnet.stellar.org`).

```bash
python -m pip install -e ".[dev]" && pytest -v && orbitspread-verify --offline && orbitspread-sim --out docs/data/orbitspread_live_snapshot.json && python -m http.server 8000 --directory docs
```

## Build & Verify Soroban Protocol 30 Contract

```bash
cd contracts/orbitspread && cargo test -- --nocapture && stellar contract build
```
