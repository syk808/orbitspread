"""End-to-end OrbitSpread Stellar Option-Spread benchmark & AI Agent Delegation Firewall exporter."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from orbitspread_engine.feeds import (
    ORBITSPREAD_CONTRACT_ID,
    ORBITSPREAD_DEPLOY_TX,
    ORBITSPREAD_OPEN_TX,
    ORBITSPREAD_SAC_TOKEN,
    ORBITSPREAD_SETTLE_TX,
    fetch_live_spot_markets,
    probe_stellar_testnet,
)
from orbitspread_engine.pricer import (
    SCALE,
    AgentPolicyModel,
    build_spread_payoff_curve,
    check_agent_open_spread,
    price_capped_spread,
)


def run_agent_firewall_matrix() -> list[dict[str, Any]]:
    """Evaluate 6 deterministic valid & adversarial AI agent option-spread requests."""
    buyer_equity = 10_000 * SCALE  # 10,000 XLM/USDC collateral
    base_policy = AgentPolicyModel(
        active=True,
        max_per_trade=500 * SCALE,
        max_total_spend=900 * SCALE,
        spent_total=450 * SCALE,
        max_loss_bps=800,  # 8.00% max equity at risk
        expiry_ledger=1_500,
    )
    scenarios = [
        ("Valid Bounded Agent Hedge (350 <= 8% cum cap)", base_policy, 350 * SCALE, 2_000 * SCALE, 1_200, False),
        ("Attack 1: Per-Trade Cap Breach (600 > 500)", base_policy, 600 * SCALE, 2_000 * SCALE, 1_200, False),
        ("Attack 2: Cumulative Spend Cap (450+460 > 900)", base_policy, 460 * SCALE, 2_000 * SCALE, 1_200, False),
        ("Attack 3: Expired Agent Session (Ledger 1501)", base_policy, 200 * SCALE, 2_000 * SCALE, 1_501, False),
        ("Attack 4: Revoked Agent Execution Attempt", AgentPolicyModel(False, 500 * SCALE, 900 * SCALE, 0, 800, 1_500), 200 * SCALE, 2_000 * SCALE, 1_200, False),
        ("Attack 5: Smurfing / Loss BPS (450+400 > 8%)", AgentPolicyModel(True, 1_000 * SCALE, 2_000 * SCALE, 450 * SCALE, 800, 1_500), 400 * SCALE, 2_000 * SCALE, 1_200, False),
    ]
    rows: list[dict[str, Any]] = []
    for label, pol, prem, max_pay, ledger, paused in scenarios:
        v = check_agent_open_spread(pol, buyer_equity, prem, max_pay, ledger, paused=paused)
        rows.append(
            {
                "scenario": label,
                "premium_usd": round(prem / SCALE, 2),
                "max_payoff_usd": round(max_pay / SCALE, 2),
                "status": "PASSED" if v.ok else "BLOCKED",
                "error_code": v.error_code,
                "error_name": v.error_name,
            }
        )
    return rows


def run_orbitspread_snapshot(
    include_live_feeds: bool = True,
    out_path: Path | None = None,
) -> dict[str, Any]:
    testnet = probe_stellar_testnet() if include_live_feeds else None
    spots = fetch_live_spot_markets() if include_live_feeds else []
    fallback_by_asset = {
        "XLM": {"asset": "XLM", "symbol": "XLMUSDT", "spot_usd": 0.25, "change_24h_pct": 1.8, "implied_vol": 0.65},
        "SOL": {"asset": "SOL", "symbol": "SOLUSDT", "spot_usd": 58.0, "change_24h_pct": -1.2, "implied_vol": 0.72},
        "ETH": {"asset": "ETH", "symbol": "ETHUSDT", "spot_usd": 1460.0, "change_24h_pct": 0.6, "implied_vol": 0.58},
        "BTC": {"asset": "BTC", "symbol": "BTCUSDT", "spot_usd": 47250.0, "change_24h_pct": 0.9, "implied_vol": 0.52},
    }
    spots_by_asset = {s["asset"]: s for s in spots}

    # Build 4 structured fully-collateralized option spreads (CallSpread, PutSpread, BinaryEventCall)
    specs = [
        ("XLM", 0, 1.00, 1.25, 10_000.0, 14.0),  # Bull Call Spread on XLM
        ("SOL", 1, 0.80, 1.00, 100.0, 7.0),      # Protective Put Spread on SOL
        ("ETH", 2, 1.05, 1.15, 10.0, 7.0),       # Binary Breakout Event Call on ETH
        ("BTC", 0, 1.00, 1.12, 0.5, 14.0),       # BTC Upside Call Spread
    ]
    live_spreads: list[dict[str, Any]] = []
    for asset, kind, lo_m, hi_m, contracts, dte in specs:
        row = spots_by_asset.get(asset, fallback_by_asset[asset])
        spot = row["spot_usd"]
        priced = price_capped_spread(
            option_kind=kind,
            spot=spot,
            strike_low=spot * lo_m,
            strike_high=spot * hi_m,
            contracts=contracts,
            days_to_expiry=dte,
            annual_vol=row["implied_vol"],
        )
        priced["asset"] = asset
        priced["change_24h_pct"] = row["change_24h_pct"]
        priced["collateral_coverage_pct"] = 100.0
        live_spreads.append(priced)

    primary = live_spreads[0]
    payoff_curve = build_spread_payoff_curve(
        option_kind=primary["option_kind"],
        spot=primary["spot"],
        strike_low=primary["strike_low"],
        strike_high=primary["strike_high"],
        contracts=primary["contracts"],
        premium_usd=primary["premium_usd"],
    )

    snapshot: dict[str, Any] = {
        "generated_at": int(time.time()),
        "stellar_testnet": {
            "rpc_url": testnet.rpc_url if testnet else "https://soroban-testnet.stellar.org",
            "protocol_version": testnet.protocol_version if testnet else 30,
            "ledger_sequence": testnet.ledger_sequence if testnet else 0,
            "reachable": testnet.reachable if testnet else False,
            "contract_id": testnet.contract_id if testnet else ORBITSPREAD_CONTRACT_ID,
            "sac_token": testnet.sac_token if testnet else ORBITSPREAD_SAC_TOKEN,
            "deploy_tx": testnet.deploy_tx if testnet else ORBITSPREAD_DEPLOY_TX,
            "open_tx": testnet.open_tx if testnet else ORBITSPREAD_OPEN_TX,
            "settle_tx": testnet.settle_tx if testnet else ORBITSPREAD_SETTLE_TX,
        },
        "primary_spread": primary,
        "payoff_curve": payoff_curve,
        "live_spreads": live_spreads,
        "agent_firewall_matrix": run_agent_firewall_matrix(),
    }

    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    return snapshot


def main() -> None:
    parser = argparse.ArgumentParser(description="Run OrbitSpread Stellar Option-Spread & Agent Firewall benchmark")
    parser.add_argument("--live", action="store_true", help="Query live Stellar Testnet RPC and spot prices")
    parser.add_argument("--out", type=str, default="", help="Optional output path for snapshot JSON")
    args = parser.parse_args()

    snap = run_orbitspread_snapshot(
        include_live_feeds=args.live,
        out_path=Path(args.out) if args.out else None,
    )
    st = snap["stellar_testnet"]
    print(f"\n=== OrbitSpread (Stellar Protocol {st['protocol_version']} | Ledger #{st['ledger_sequence']}) ===")
    for s in snap["live_spreads"]:
        print(
            f"  {s['asset']:<4} {s['kind_name']:<12} K=[{s['strike_low']}, {s['strike_high']}] "
            f"Prem=${s['premium_usd']} MaxPay=${s['max_payoff_usd']} ROI={s['max_buyer_roi_pct']}%"
        )
    print("\n=== On-Chain Soroban AI Agent Delegation Firewall Matrix ===")
    for r in snap["agent_firewall_matrix"]:
        print(f"  [{r['status']:<7}] {r['scenario']:<45} -> {r['error_name']} ({r['error_code']})")


if __name__ == "__main__":
    main()
