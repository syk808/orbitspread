# OrbitSpread — Stellar Soroban Option-Spread Clearinghouse & AI Agent Delegation Firewall

**Live Interactive Terminal**: https://syk808.github.io/orbitspread/
**Stellar Testnet Contract (Protocol 30)**: [`CDMZRWLHYE6OS6WLZ6COVB2Z34VGR2HZLN6CQK7RCORLVRK22IRFTSMR`](https://stellar.expert/explorer/testnet/contract/CDMZRWLHYE6OS6WLZ6COVB2Z34VGR2HZLN6CQK7RCORLVRK22IRFTSMR)
**Target Hackathon**: Stellar Hacks: Full Orbit (DoraHacks · Stellar Development Foundation · Protocol 30)

OrbitSpread is a **100% fully-collateralized capped option-spread clearinghouse** (European Call Spread, Put Spread, and Binary Event Call) built natively on **Stellar Soroban (`soroban-sdk 30.0.0`, `wasm32v1-none`)** with **atomic `__constructor` deployment**, **real Stellar Asset Contract (SAC) token custody**, **anti-smurfing AI Agent Policy Delegation**, **cross-ledger `env.crypto().sha256` Commit-Reveal sealed quotes**, and a **7-day permissionless post-expiry emergency refund escape hatch**.

## Live Stellar Testnet Proofs (Protocol 30)

| Artifact | On-Chain Contract / Transaction Hash | Proof |
|---|---|---|
| **Soroban WASM Contract (`21.1 KB`, Atomic `__constructor`)** | `CDMZRWLHYE6OS6WLZ6COVB2Z34VGR2HZLN6CQK7RCORLVRK22IRFTSMR` | [Stellar Expert](https://stellar.expert/explorer/testnet/contract/CDMZRWLHYE6OS6WLZ6COVB2Z34VGR2HZLN6CQK7RCORLVRK22IRFTSMR) |
| **Deploy Tx** | `f2fff3083005...0263a1e4e` | [Explorer Tx](https://stellar.expert/explorer/testnet/tx/f2fff3083005a04d708ead014bb2e6d0a602abd6053728932c9480d0263a1e4e) |
| **Bounded AI Agent Policy (`require_commit_reveal=true`)** | `064c59c3365a...4034791b87` | [Explorer Tx](https://stellar.expert/explorer/testnet/tx/064c59c3365a32aed87489ba4292280c30528be8df3c3b4dae152b4034791b87) |
| **SHA-256 `commit_quote` Tx (Temporary Storage)** | `08bb052538a9...dcdec3f04` | [Explorer Tx](https://stellar.expert/explorer/testnet/tx/08bb052538a9b6d0df342a3166e0b4ccb218a50a1f48c8d1f32d7cfdcdec3f04) |
| **Dual-Auth AI Agent Call Spread + Reveal (`pos_id=1`)** | `dd075733a8be...27a934a6984` | [Explorer Tx](https://stellar.expert/explorer/testnet/tx/dd075733a8beca83389f7b4c1fd0d2273c557ee810271b0281f4127a934a6984) |
| **Live Oracle Expiry Settlement (`560` / `1940 XLM`)** | `79fa805758a6...6c2f2e2642ea` | [Explorer Tx](https://stellar.expert/explorer/testnet/tx/79fa805758a6f20d29a1109d091752c1f621e6f89e0fbefe22a76c2f2e2642ea) |
| **Live On-Chain Attack Rejections** | Self-dealing (`executor == writer`) -> `Error #18` · Per-trade cap breach -> `Error #12` | Verified via live Soroban Testnet RPC |

## Core Architecture

1. **Soroban Protocol 30 Smart Contract (`contracts/orbitspread/src/lib.rs`)**:
   - **Zero-Insolvency 100% Collateral Conservation (`i128` stroops, 0 floats)**: Every capped spread (`[K_low, K_high]`) locks `premium_e7` from the buyer and `max_payoff_e7 - premium_e7` from the writer inside real Soroban SAC tokens (`token::Client`). At settlement, `buyer_payout + writer_refund == max_payoff_e7` holds to the exact 1 stroop (`10^-7`) — eliminating liquidations and protocol bad debt by construction.
   - **Bounded AI Agent Delegation Firewall (`set_agent_policy` / `revoke_agent`)**: Vault owners delegate strictly bounded option-hedging permissions to autonomous AI agents—enforcing on-chain per-trade cap (`12`), cumulative spend cap (`13`), max equity-at-risk bps cap (`14`), ledger sequence expiry (`11`), and instant owner revocation (`10`).
   - **Native SHA-256 Commit-Reveal Sealed Quotes (`commit_quote`)**: Uses Soroban's host `env.crypto().sha256` to verify revealed spread parameters against pre-committed hashes before matching, mitigating quote front-running.
2. **Quantitative Option-Spread Pricer, Greeks & Live Verifier (`orbitspread_engine/`)**:
   - Closed-form Black-Scholes Call/Put/Digital spread pricer with analytical Greeks (`delta`, `gamma`, `vega_1pct`, breakeven, risk-neutral `prob_profit_pct`, max buyer ROI, writer margin).
   - Bit-exact Python `i128` mirror of Soroban payoffs, ceiling math, SHA-256 commitments, and all Agent Firewall invariants verified across 300 randomized spreads, plus zero-secret `orbitspread-verify` live Horizon + Soroban RPC proof verifier.
3. **Interactive Quantitative Options & Agent Firewall Terminal (`docs/index.html`)**:
   - Instant online/offline SVG `<clipPath>` dual buyer/writer payoff diagram, real-time browser WebCrypto `SHA-256` quote commitment calculator, bit-identical `BigInt` Soroban Agent Firewall simulator, and live Stellar Testnet Protocol 30 ledger telemetry.

## Who It Is For

- **Treasury Managers & DeFi Vaults**: Delegate bounded option-hedging permissions to AI agents without exposing principal to unlimited leverage or wallet-drain exploits.
- **Options Market Makers & Prediction Traders**: Trade capped Call Spreads, Put Spreads, and Binary Event Calls on Stellar with zero liquidation risk and front-run-resistant SHA-256 Commit-Reveal quotes.

## How to run

### Prerequisites & Environment Variables

- **Local Demo & Pricer**: Python 3.12+ (no API keys or secrets required; offline fallback included). Optional env vars `STELLAR_RPC_URL` (`https://soroban-testnet.stellar.org`) and `STELLAR_HORIZON_URL` (`https://horizon-testnet.stellar.org`).
- **Soroban Protocol 30 Contract (Optional)**: Rust `stable` with `wasm32v1-none` target and `stellar-cli` v30.0.1+.

### Single Start Command (Run Tests, Verify Proofs, Refresh Snapshot & Launch Local Terminal)

```bash
python -m pip install -e ".[dev]" && pytest -v && orbitspread-verify --offline && orbitspread-sim --out docs/data/orbitspread_live_snapshot.json && python -m http.server 8000 --directory docs
```

Then open `http://localhost:8000` (or use the live hosted terminal at https://syk808.github.io/orbitspread/). Run `orbitspread-verify` (without `--offline`) anytime to verify live Stellar Testnet Protocol 30 RPC + all 5 confirmed Horizon lifecycle transactions + exact 112B SHA-256 Commit-Reveal parity.

### Soroban Protocol 30 Contract Tests & WASM Build

```bash
# 1. Run Soroban Protocol 30 Rust unit tests (SAC custody, Commit-Reveal, Agent Firewall)
cd contracts/orbitspread && cargo test -- --nocapture

# 2. Build optimized Soroban Protocol 30 WASM (wasm32v1-none)
stellar contract build

# 3. Lint Python engine
ruff check orbitspread_engine tests
```
