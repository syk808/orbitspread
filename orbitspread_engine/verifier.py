"""Zero-secret live Stellar Testnet (Protocol 30) on-chain proof & SHA-256 parity verifier."""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

import httpx

from orbitspread_engine.feeds import (
    ORBITSPREAD_COMMIT_TX,
    ORBITSPREAD_CONTRACT_ID,
    ORBITSPREAD_DEPLOY_TX,
    ORBITSPREAD_OPEN_TX,
    ORBITSPREAD_POLICY_TX,
    ORBITSPREAD_SAC_TOKEN,
    ORBITSPREAD_SETTLE_TX,
    STELLAR_TESTNET_HORIZON,
    STELLAR_TESTNET_RPC,
    probe_stellar_testnet,
)
from orbitspread_engine.pricer import SCALE, compute_quote_hash

EXPECTED_CROSS_LANG_HASH = "5b242e54df8426a00d4f389a3c546bfa8455bf2f5ee5b10a4583ab8a5d08f5d7"

LIFECYCLE_TXS: tuple[tuple[str, str], ...] = (
    ("deploy_contract", ORBITSPREAD_DEPLOY_TX),
    ("set_agent_policy", ORBITSPREAD_POLICY_TX),
    ("commit_quote_sha256", ORBITSPREAD_COMMIT_TX),
    ("open_spread_dual_auth", ORBITSPREAD_OPEN_TX),
    ("settle_spread_oracle", ORBITSPREAD_SETTLE_TX),
)


def verify_cross_language_sha256_vector() -> dict[str, Any]:
    """Verify bit-exact 112-byte SHA-256 commitment vector matching Soroban Rust & WebCrypto JS."""
    salt = bytes([0x42] * 32)
    digest = compute_quote_hash(
        asset_id=0,
        option_kind=0,
        strike_low_e7=100 * SCALE,
        strike_high_e7=120 * SCALE,
        contracts_e7=100 * SCALE,
        premium_e7=600 * SCALE,
        expiry_ts=1_797_286_400,
        salt=salt,
    ).hex()
    return {
        "check": "sha256_112b_vector",
        "ok": digest == EXPECTED_CROSS_LANG_HASH,
        "computed": digest,
        "expected": EXPECTED_CROSS_LANG_HASH,
    }


def verify_horizon_txs(
    horizon_url: str = STELLAR_TESTNET_HORIZON,
    timeout: float = 10.0,
    retries: int = 3,
) -> list[dict[str, Any]]:
    """Query public Stellar Horizon Testnet API to verify all 5 lifecycle transactions succeeded."""
    results: list[dict[str, Any]] = []
    base = horizon_url.rstrip("/")
    with httpx.Client(timeout=timeout) as client:
        for label, tx_hash in LIFECYCLE_TXS:
            last_err = ""
            entry: dict[str, Any] | None = None
            for attempt in range(max(1, retries)):
                try:
                    r = client.get(f"{base}/transactions/{tx_hash}")
                    if 400 <= r.status_code < 500 and r.status_code != 429:
                        last_err = f"HTTP {r.status_code}"
                        break
                    r.raise_for_status()
                    d = r.json()
                    ok = bool(d.get("successful") is True and d.get("hash") == tx_hash)
                    entry = {
                        "step": label,
                        "tx_hash": tx_hash,
                        "ok": ok,
                        "ledger": int(d.get("ledger") or 0),
                        "created_at": str(d.get("created_at") or ""),
                    }
                    break
                except Exception as exc:
                    last_err = str(exc)[:120]
                    if attempt + 1 < retries:
                        time.sleep(0.25 * (attempt + 1))
            if entry is not None:
                results.append(entry)
            else:
                results.append(
                    {
                        "step": label,
                        "tx_hash": tx_hash,
                        "ok": False,
                        "ledger": 0,
                        "error": last_err,
                    }
                )
    return results


def run_verification(
    offline: bool = False,
    rpc_url: str = STELLAR_TESTNET_RPC,
    horizon_url: str = STELLAR_TESTNET_HORIZON,
) -> dict[str, Any]:
    """Run local SHA-256 vector verification and optional live Stellar Testnet RPC/Horizon verification."""
    vec = verify_cross_language_sha256_vector()
    report: dict[str, Any] = {
        "contract_id": ORBITSPREAD_CONTRACT_ID,
        "sac_token": ORBITSPREAD_SAC_TOKEN,
        "offline": offline,
        "sha256_vector": vec,
        "rpc_probe": None,
        "horizon_txs": [],
    }
    if offline:
        report["all_passed"] = bool(vec["ok"])
        return report

    st = probe_stellar_testnet(rpc_url=rpc_url)
    txs = verify_horizon_txs(horizon_url=horizon_url)
    rpc_ok = bool(st.reachable and st.protocol_version >= 30)
    report["rpc_probe"] = {
        "ok": rpc_ok,
        "rpc_url": st.rpc_url,
        "protocol_version": st.protocol_version,
        "ledger_sequence": st.ledger_sequence,
    }
    report["horizon_txs"] = txs
    report["all_passed"] = bool(
        vec["ok"] and rpc_ok and len(txs) == len(LIFECYCLE_TXS) and all(t["ok"] for t in txs)
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify OrbitSpread live Stellar Testnet Protocol 30 proofs")
    parser.add_argument("--offline", action="store_true", help="Run local SHA-256 parity check without network calls")
    parser.add_argument("--json", action="store_true", help="Emit JSON verification report")
    args = parser.parse_args()

    rep = run_verification(offline=args.offline)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        print(f"OrbitSpread Contract : {rep['contract_id']}")
        print(f"SHA-256 112B Parity  : {'PASS' if rep['sha256_vector']['ok'] else 'FAIL'} ({rep['sha256_vector']['computed']})")
        if not args.offline and rep["rpc_probe"]:
            rp = rep["rpc_probe"]
            print(f"Soroban Testnet RPC  : {'PASS' if rp['ok'] else 'FAIL'} (Protocol {rp['protocol_version']} | Ledger #{rp['ledger_sequence']})")
            for t in rep["horizon_txs"]:
                status = f"PASS (ledger #{t['ledger']})" if t["ok"] else f"FAIL ({t.get('error', 'unconfirmed')})"
                print(f"  - {t['step']:<22} {t['tx_hash'][:12]}... : {status}")
        if args.offline:
            verdict = "ALL PASSED (OFFLINE)" if rep["all_passed"] else "FAILED (OFFLINE)"
        else:
            verdict = "ALL PASSED" if rep["all_passed"] else "FAILED"
        print(f"Overall Verdict      : {verdict}")

    if not rep["all_passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
