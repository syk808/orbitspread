"""Bit-exact Soroban i128 parity, SHA-256 commit-reveal, Black-Scholes bounds, and Agent Firewall tests."""

from __future__ import annotations

import random

from orbitspread_engine.pricer import (
    SCALE,
    AgentPolicyModel,
    ceil_mul_scale,
    check_agent_open_spread,
    compute_quote_hash,
    compute_spread_payoff,
    price_capped_spread,
)
from orbitspread_engine.simulator import run_orbitspread_snapshot


def test_exact_soroban_rust_parity_call_put_binary_payoffs():
    """Asserts exact stroop-level payoff parity with `contracts/orbitspread/src/lib.rs`."""
    # CallSpread [100, 120] x 100 contracts -> max_payoff = 2,000
    max_pay = ceil_mul_scale(20 * SCALE, 100 * SCALE)
    assert max_pay == 2_000 * SCALE
    assert compute_spread_payoff(0, 100 * SCALE, 120 * SCALE, 100 * SCALE, max_pay, 90 * SCALE) == 0
    assert compute_spread_payoff(0, 100 * SCALE, 120 * SCALE, 100 * SCALE, max_pay, 112 * SCALE) == 1_200 * SCALE
    assert compute_spread_payoff(0, 100 * SCALE, 120 * SCALE, 100 * SCALE, max_pay, 150 * SCALE) == max_pay

    # PutSpread [80, 100] x 50 contracts -> max_payoff = 1,000
    put_max = ceil_mul_scale(20 * SCALE, 50 * SCALE)
    assert put_max == 1_000 * SCALE
    assert compute_spread_payoff(1, 80 * SCALE, 100 * SCALE, 50 * SCALE, put_max, 85 * SCALE) == 750 * SCALE
    assert compute_spread_payoff(1, 80 * SCALE, 100 * SCALE, 50 * SCALE, put_max, 60 * SCALE) == put_max
    assert compute_spread_payoff(1, 80 * SCALE, 100 * SCALE, 50 * SCALE, put_max, 110 * SCALE) == 0

    # BinaryEventCall K_low=100, K_high=110 x 100 contracts -> max_payoff = 1,000
    bin_max = ceil_mul_scale(10 * SCALE, 100 * SCALE)
    assert compute_spread_payoff(2, 100 * SCALE, 110 * SCALE, 100 * SCALE, bin_max, 99 * SCALE) == 0
    assert compute_spread_payoff(2, 100 * SCALE, 110 * SCALE, 100 * SCALE, bin_max, 100 * SCALE) == bin_max


def test_collateral_conservation_invariant_across_300_random_spreads():
    """For 300 random fractional-stroop spreads across all 3 kinds, 0 <= buyer_payout <= max_payoff and sum == max_payoff."""
    rng = random.Random(202612)
    for _ in range(300):
        kind = rng.choice((0, 1, 2))
        k_lo = rng.randint(10 * SCALE, 500 * SCALE)
        k_hi = k_lo + rng.randint(100_000, 200 * SCALE)
        contracts = rng.randint(100_000, 1_000 * SCALE)
        spot = rng.randint(1, 900 * SCALE)
        max_pay = ceil_mul_scale(k_hi - k_lo, contracts)
        buyer_pay = compute_spread_payoff(kind, k_lo, k_hi, contracts, max_pay, spot)
        writer_refund = max_pay - buyer_pay
        assert 0 <= buyer_pay <= max_pay
        assert 0 <= writer_refund <= max_pay
        assert buyer_pay + writer_refund == max_pay


def test_sha256_quote_commitment_determinism():
    salt = bytes([0x42] * 32)
    h1 = compute_quote_hash(0, 0, 100 * SCALE, 120 * SCALE, 100 * SCALE, 600 * SCALE, 1_797_286_400, salt)
    h2 = compute_quote_hash(0, 0, 100 * SCALE, 120 * SCALE, 100 * SCALE, 600 * SCALE, 1_797_286_400, salt)
    h3 = compute_quote_hash(1, 0, 100 * SCALE, 120 * SCALE, 100 * SCALE, 600 * SCALE, 1_797_286_400, salt)
    assert h1.hex() == "5b242e54df8426a00d4f389a3c546bfa8455bf2f5ee5b10a4583ab8a5d08f5d7"
    assert h1 == h2 and h1 != h3


def test_agent_delegation_firewall_all_error_codes():
    eq = 10_000 * SCALE
    pol = AgentPolicyModel(True, 500 * SCALE, 900 * SCALE, 450 * SCALE, 800, 1_500)
    # Effective equity = 10_000 + 450 = 10_450; 8% cap = 836; 450 + 350 = 800 <= 836 -> OK
    assert check_agent_open_spread(pol, eq, 350 * SCALE, 2_000 * SCALE, 1_200).ok
    # Smurfing check: 450 + 400 = 850 > 836 (8% of 10_450) -> blocked (14)!
    assert check_agent_open_spread(pol, eq, 400 * SCALE, 2_000 * SCALE, 1_200).error_code == 14
    assert check_agent_open_spread(pol, eq, 600 * SCALE, 2_000 * SCALE, 1_200).error_code == 12
    assert check_agent_open_spread(pol, eq, 460 * SCALE, 2_000 * SCALE, 1_200).error_code == 13
    assert check_agent_open_spread(pol, eq, 200 * SCALE, 2_000 * SCALE, 1_501).error_code == 11
    assert check_agent_open_spread(None, eq, 200 * SCALE, 2_000 * SCALE, 1_200).error_code == 10
    assert check_agent_open_spread(pol, eq, 200 * SCALE, 2_000 * SCALE, 1_200, paused=True).error_code == 3
    # Delegated premium > 95% of max_payoff (1-stroop drain) -> InvalidPremium (6)
    assert check_agent_open_spread(pol, eq, 490 * SCALE, 500 * SCALE, 1_200).error_code == 6


def test_black_scholes_capped_spread_bounds_and_offline_snapshot():
    for kind in (0, 1, 2):
        p = price_capped_spread(kind, 100.0, 95.0, 115.0, 10.0, 14.0, 0.65)
        assert 0.0 < p["premium_usd"] < p["max_payoff_usd"]
        assert abs(p["premium_usd"] + p["writer_margin_usd"] - p["max_payoff_usd"]) < 1e-3
    # Micro-width safety check: unit_prem < width even when width < 1e-6
    tiny = price_capped_spread(0, 1.0, 1.0, 1.0 + 5e-7, 100_000.0, 7.0, 0.5)
    assert 0.0 < tiny["premium_usd"] < tiny["max_payoff_usd"]

    snap = run_orbitspread_snapshot(include_live_feeds=False)
    assert len(snap["live_spreads"]) == 4
    assert [r["status"] for r in snap["agent_firewall_matrix"]] == [
        "PASSED",
        "BLOCKED",
        "BLOCKED",
        "BLOCKED",
        "BLOCKED",
        "BLOCKED",
    ]
