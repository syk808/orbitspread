"""Live Stellar Testnet Soroban RPC (Protocol 30) telemetry & market spot feeds."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import httpx

STELLAR_TESTNET_RPC = os.environ.get("STELLAR_RPC_URL") or "https://soroban-testnet.stellar.org"
STELLAR_TESTNET_HORIZON = os.environ.get("STELLAR_HORIZON_URL") or "https://horizon-testnet.stellar.org"
STELLAR_EXPERT_TESTNET = "https://stellar.expert/explorer/testnet"
BINANCE_TICKER_URL = "https://api.binance.com/api/v3/ticker/24hr"

# Live hardened Stellar Testnet (Protocol 30 · atomic __constructor) deployment proofs
ORBITSPREAD_CONTRACT_ID = "CDMZRWLHYE6OS6WLZ6COVB2Z34VGR2HZLN6CQK7RCORLVRK22IRFTSMR"
ORBITSPREAD_SAC_TOKEN = "CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC"
ORBITSPREAD_DEPLOY_TX = "f2fff3083005a04d708ead014bb2e6d0a602abd6053728932c9480d0263a1e4e"
ORBITSPREAD_POLICY_TX = "064c59c3365a32aed87489ba4292280c30528be8df3c3b4dae152b4034791b87"
ORBITSPREAD_COMMIT_TX = "08bb052538a9b6d0df342a3166e0b4ccb218a50a1f48c8d1f32d7cfdcdec3f04"
ORBITSPREAD_OPEN_TX = "dd075733a8beca83389f7b4c1fd0d2273c557ee810271b0281f4127a934a6984"
ORBITSPREAD_SETTLE_TX = "79fa805758a6f20d29a1109d091752c1f621e6f89e0fbefe22a76c2f2e2642ea"


@dataclass(frozen=True)
class StellarTestnetStatus:
    rpc_url: str
    protocol_version: int
    ledger_sequence: int
    reachable: bool
    contract_id: str
    sac_token: str
    deploy_tx: str
    open_tx: str
    settle_tx: str


def probe_stellar_testnet(
    rpc_url: str = STELLAR_TESTNET_RPC,
    timeout: float = 8.0,
) -> StellarTestnetStatus:
    """Read-only Soroban RPC `getLatestLedger` probe against Stellar Testnet."""
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(rpc_url, json={"jsonrpc": "2.0", "id": 1, "method": "getLatestLedger"})
            r.raise_for_status()
            res = r.json().get("result") or {}
            seq = int(res.get("sequence") or 0)
            proto = int(res.get("protocolVersion") or 0)
            return StellarTestnetStatus(
                rpc_url=rpc_url,
                protocol_version=proto,
                ledger_sequence=seq,
                reachable=seq > 0,
                contract_id=ORBITSPREAD_CONTRACT_ID,
                sac_token=ORBITSPREAD_SAC_TOKEN,
                deploy_tx=ORBITSPREAD_DEPLOY_TX,
                open_tx=ORBITSPREAD_OPEN_TX,
                settle_tx=ORBITSPREAD_SETTLE_TX,
            )
    except Exception:
        return StellarTestnetStatus(
            rpc_url=rpc_url,
            protocol_version=0,
            ledger_sequence=0,
            reachable=False,
            contract_id=ORBITSPREAD_CONTRACT_ID,
            sac_token=ORBITSPREAD_SAC_TOKEN,
            deploy_tx=ORBITSPREAD_DEPLOY_TX,
            open_tx=ORBITSPREAD_OPEN_TX,
            settle_tx=ORBITSPREAD_SETTLE_TX,
        )


def fetch_live_spot_markets(
    symbols: tuple[str, ...] = ("XLMUSDT", "SOLUSDT", "ETHUSDT", "BTCUSDT"),
    timeout: float = 8.0,
) -> list[dict[str, Any]]:
    """Fetch live 24h spot prices & realized range proxy from public Binance ticker API."""
    out: list[dict[str, Any]] = []
    with httpx.Client(timeout=timeout) as client:
        for sym in symbols:
            try:
                r = client.get(BINANCE_TICKER_URL, params={"symbol": sym})
                r.raise_for_status()
                d = r.json()
                px = float(d.get("lastPrice") or 0.0)
                hi = float(d.get("highPrice") or px)
                lo = float(d.get("lowPrice") or px)
                chg = float(d.get("priceChangePercent") or 0.0)
                if px <= 0:
                    continue
                # Annualized Parkinson-style volatility proxy bounded cleanly to [35%, 110%]
                day_range = max(0.015, (hi - lo) / px)
                est_vol = min(1.10, max(0.35, day_range * 12.0))
                out.append(
                    {
                        "asset": sym.replace("USDT", ""),
                        "symbol": sym,
                        "spot_usd": round(px, 5 if px < 2 else 2),
                        "change_24h_pct": round(chg, 2),
                        "implied_vol": round(est_vol, 3),
                    }
                )
            except Exception:
                continue
    return out
