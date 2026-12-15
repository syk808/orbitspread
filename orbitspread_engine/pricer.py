"""Black-Scholes bounded option-spread pricer + bit-exact Python mirror of Soroban i128 clearinghouse."""

from __future__ import annotations

import hashlib
import math
import struct
from dataclasses import dataclass
from typing import Any

SCALE = 10_000_000  # 1e7 Stellar stroop precision
BPS_DENOM = 10_000


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _bs_d1_d2(spot: float, strike: float, t_years: float, vol: float, rate: float = 0.04) -> tuple[float, float]:
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * vol * vol) * t_years) / (vol * sqrt_t)
    return d1, d1 - vol * sqrt_t


def _bs_vanilla_gamma_vega(spot: float, strike: float, t_years: float, vol: float, rate: float = 0.04) -> tuple[float, float]:
    """Return (gamma, vega_per_1pct_vol) identical for European Call & Put via parity."""
    if t_years <= 1e-9 or vol <= 1e-9:
        return 0.0, 0.0
    sqrt_t = math.sqrt(t_years)
    d1, _ = _bs_d1_d2(spot, strike, t_years, vol, rate)
    pdf = _norm_pdf(d1)
    gamma = pdf / (spot * vol * sqrt_t)
    vega_1pct = (spot * pdf * sqrt_t) * 0.01
    return gamma, vega_1pct


def bs_call_price(spot: float, strike: float, t_years: float, vol: float, rate: float = 0.04) -> tuple[float, float]:
    """Return (call_price, call_delta) under Black-Scholes."""
    if t_years <= 1e-9 or vol <= 1e-9:
        intrinsic = max(0.0, spot - strike)
        return intrinsic, (1.0 if spot > strike else 0.0)
    d1, d2 = _bs_d1_d2(spot, strike, t_years, vol, rate)
    disc = math.exp(-rate * t_years)
    price = spot * _norm_cdf(d1) - strike * disc * _norm_cdf(d2)
    return max(0.0, price), _norm_cdf(d1)


def bs_put_price(spot: float, strike: float, t_years: float, vol: float, rate: float = 0.04) -> tuple[float, float]:
    """Return (put_price, put_delta) via put-call parity."""
    call_p, call_d = bs_call_price(spot, strike, t_years, vol, rate)
    disc = math.exp(-rate * t_years)
    put_p = max(0.0, call_p - spot + strike * disc)
    return put_p, call_d - 1.0


def bs_digital_call_price(spot: float, strike: float, t_years: float, vol: float, rate: float = 0.04) -> tuple[float, float]:
    """Return (digital_call_prob_discounted, approx_delta) paying 1.0 if S_T >= K."""
    if t_years <= 1e-9 or vol <= 1e-9:
        return (1.0 if spot >= strike else 0.0), 0.0
    sqrt_t = math.sqrt(t_years)
    _, d2 = _bs_d1_d2(spot, strike, t_years, vol, rate)
    disc = math.exp(-rate * t_years)
    p = disc * _norm_cdf(d2)
    delta = disc * _norm_pdf(d2) / (spot * vol * sqrt_t)
    return min(max(p, 0.01), 0.99), delta


def price_capped_spread(
    option_kind: int,
    spot: float,
    strike_low: float,
    strike_high: float,
    contracts: float,
    days_to_expiry: float,
    annual_vol: float,
    rate: float = 0.04,
) -> dict[str, Any]:
    """Price a 100%-collateralized CallSpread (0), PutSpread (1), or BinaryEventCall (2) with Greeks."""
    if strike_low <= 0 or strike_high <= strike_low or spot <= 0 or contracts <= 0 or annual_vol < 0:
        raise ValueError("Invalid strike/spot/contracts/vol")
    t_years = max(days_to_expiry, 0.01) / 365.0
    width = strike_high - strike_low
    max_payoff = width * contracts

    if option_kind == 0:
        c_lo, d_lo = bs_call_price(spot, strike_low, t_years, annual_vol, rate)
        c_hi, d_hi = bs_call_price(spot, strike_high, t_years, annual_vol, rate)
        g_lo, v_lo = _bs_vanilla_gamma_vega(spot, strike_low, t_years, annual_vol, rate)
        g_hi, v_hi = _bs_vanilla_gamma_vega(spot, strike_high, t_years, annual_vol, rate)
        unit_prem = min(width * 0.96, max(min(1e-6, width * 0.5), c_lo - c_hi))
        delta = (d_lo - d_hi) * contracts
        gamma = (g_lo - g_hi) * contracts
        vega_1pct = (v_lo - v_hi) * contracts
        breakeven = strike_low + unit_prem
        _, d2_be = _bs_d1_d2(spot, breakeven, t_years, max(annual_vol, 1e-6), rate)
        prob_profit = _norm_cdf(d2_be)
        kind_name = "CALL_SPREAD"
    elif option_kind == 1:
        p_hi, d_hi = bs_put_price(spot, strike_high, t_years, annual_vol, rate)
        p_lo, d_lo = bs_put_price(spot, strike_low, t_years, annual_vol, rate)
        g_hi, v_hi = _bs_vanilla_gamma_vega(spot, strike_high, t_years, annual_vol, rate)
        g_lo, v_lo = _bs_vanilla_gamma_vega(spot, strike_low, t_years, annual_vol, rate)
        unit_prem = min(width * 0.96, max(min(1e-6, width * 0.5), p_hi - p_lo))
        delta = (d_hi - d_lo) * contracts
        gamma = (g_hi - g_lo) * contracts
        vega_1pct = (v_hi - v_lo) * contracts
        breakeven = strike_high - unit_prem
        _, d2_be = _bs_d1_d2(spot, breakeven, t_years, max(annual_vol, 1e-6), rate)
        prob_profit = _norm_cdf(-d2_be)
        kind_name = "PUT_SPREAD"
    elif option_kind == 2:
        dig_p, dig_d = bs_digital_call_price(spot, strike_low, t_years, annual_vol, rate)
        unit_prem = min(width * 0.96, max(min(1e-6, width * 0.5), width * dig_p))
        delta = width * dig_d * contracts
        if t_years > 1e-9 and annual_vol > 1e-9:
            d1_lo, d2_lo = _bs_d1_d2(spot, strike_low, t_years, annual_vol, rate)
            disc = math.exp(-rate * t_years)
            pdf_d2 = _norm_pdf(d2_lo)
            gamma = (-disc * pdf_d2 * d1_lo / (spot * spot * annual_vol * annual_vol * t_years)) * width * contracts
            vega_1pct = (-disc * pdf_d2 * d1_lo / annual_vol) * 0.01 * width * contracts
            prob_profit = _norm_cdf(d2_lo)
        else:
            gamma = 0.0
            vega_1pct = 0.0
            prob_profit = 1.0 if spot >= strike_low else 0.0
        breakeven = strike_low
        kind_name = "BINARY_CALL"
    else:
        raise ValueError(f"Unsupported option_kind: {option_kind}")

    premium = unit_prem * contracts
    writer_margin = max(0.0, max_payoff - premium)
    max_roi_pct = ((max_payoff - premium) / premium * 100.0) if premium > 0 else 0.0

    return {
        "option_kind": option_kind,
        "kind_name": kind_name,
        "spot": round(spot, 6),
        "strike_low": round(strike_low, 6),
        "strike_high": round(strike_high, 6),
        "contracts": round(contracts, 4),
        "days_to_expiry": round(days_to_expiry, 1),
        "annual_vol_pct": round(annual_vol * 100.0, 1),
        "premium_usd": round(premium, 4),
        "writer_margin_usd": round(writer_margin, 4),
        "max_payoff_usd": round(max_payoff, 4),
        "max_buyer_roi_pct": round(max_roi_pct, 1),
        "delta": round(delta, 4),
        "gamma": round(gamma, 6),
        "vega_1pct": round(vega_1pct, 4),
        "prob_profit_pct": round(prob_profit * 100.0, 1),
        "breakeven": round(breakeven, 6),
    }


def ceil_mul_scale(a: int, b: int) -> int:
    """Bit-exact Python mirror of Soroban `ceil_mul_scale(a, b)`."""
    if a <= 0 or b <= 0:
        raise ValueError("InvalidAmount")
    return (a * b + SCALE - 1) // SCALE


def compute_spread_payoff(
    option_kind: int,
    strike_low_e7: int,
    strike_high_e7: int,
    contracts_e7: int,
    max_payoff_e7: int,
    realized_spot_e7: int,
) -> int:
    """Bit-exact Python integer mirror of `contracts/orbitspread/src/lib.rs::compute_spread_payoff`."""
    if realized_spot_e7 <= 0:
        raise ValueError("InvalidAmount")
    width = strike_high_e7 - strike_low_e7
    if width <= 0 or contracts_e7 <= 0 or max_payoff_e7 <= 0:
        raise ValueError("InvalidStrikes")

    if option_kind == 0:
        diff = max(0, realized_spot_e7 - strike_low_e7)
        if diff <= 0:
            raw = 0
        elif diff >= width:
            raw = max_payoff_e7
        else:
            raw = (diff * contracts_e7) // SCALE
    elif option_kind == 1:
        diff = max(0, strike_high_e7 - realized_spot_e7)
        if diff <= 0:
            raw = 0
        elif diff >= width:
            raw = max_payoff_e7
        else:
            raw = (diff * contracts_e7) // SCALE
    elif option_kind == 2:
        raw = max_payoff_e7 if realized_spot_e7 >= strike_low_e7 else 0
    else:
        raise ValueError("InvalidOptionKind")

    return min(max(raw, 0), max_payoff_e7)


def _i128_be(v: int) -> bytes:
    return int(v).to_bytes(16, byteorder="big", signed=True)


def compute_quote_hash(
    asset_id: int,
    option_kind: int,
    strike_low_e7: int,
    strike_high_e7: int,
    contracts_e7: int,
    premium_e7: int,
    expiry_ts: int,
    salt: bytes,
) -> bytes:
    """Bit-exact 112-byte SHA-256 mirror of Soroban `compute_quote_hash` (`env.crypto().sha256`)."""
    if len(salt) != 32:
        raise ValueError("salt must be 32 bytes")
    payload = (
        struct.pack(">II", asset_id, option_kind)
        + _i128_be(strike_low_e7)
        + _i128_be(strike_high_e7)
        + _i128_be(contracts_e7)
        + _i128_be(premium_e7)
        + struct.pack(">Q", expiry_ts)
        + salt
    )
    return hashlib.sha256(payload).digest()


@dataclass
class AgentPolicyModel:
    active: bool
    max_per_trade: int
    max_total_spend: int
    spent_total: int
    max_loss_bps: int
    expiry_ledger: int


@dataclass(frozen=True)
class AgentFirewallVerdict:
    ok: bool
    error_code: int
    error_name: str


def check_agent_open_spread(
    policy: AgentPolicyModel | None,
    buyer_free_e7: int,
    premium_e7: int,
    max_payoff_e7: int,
    current_ledger: int,
    paused: bool = False,
) -> AgentFirewallVerdict:
    """Bit-exact mirror of Soroban `open_spread` AI Agent Delegation Firewall checks."""
    if paused:
        return AgentFirewallVerdict(False, 3, "Paused")
    if premium_e7 <= 0 or max_payoff_e7 <= 0:
        return AgentFirewallVerdict(False, 4, "InvalidAmount")
    if premium_e7 >= max_payoff_e7:
        return AgentFirewallVerdict(False, 6, "InvalidPremium")
    if buyer_free_e7 < premium_e7:
        return AgentFirewallVerdict(False, 9, "InsufficientCollateral")
    if premium_e7 * BPS_DENOM > max_payoff_e7 * 9_500:
        return AgentFirewallVerdict(False, 6, "InvalidPremium")
    if policy is None or not policy.active:
        return AgentFirewallVerdict(False, 10, "AgentNotAuthorized")
    if current_ledger > policy.expiry_ledger:
        return AgentFirewallVerdict(False, 11, "AgentExpired")
    if premium_e7 > policy.max_per_trade:
        return AgentFirewallVerdict(False, 12, "AgentPerTradeCapExceeded")
    new_spent = policy.spent_total + premium_e7
    if new_spent > policy.max_total_spend:
        return AgentFirewallVerdict(False, 13, "AgentTotalSpendExceeded")
    # Anti-smurfing cumulative equity risk cap matching `lib.rs`
    effective_equity = buyer_free_e7 + policy.spent_total
    max_cum_loss = (effective_equity * policy.max_loss_bps) // BPS_DENOM
    if new_spent > max_cum_loss:
        return AgentFirewallVerdict(False, 14, "AgentMaxLossBpsExceeded")
    return AgentFirewallVerdict(True, 0, "OK")


def build_spread_payoff_curve(
    option_kind: int,
    spot: float,
    strike_low: float,
    strike_high: float,
    contracts: float,
    premium_usd: float,
    points: int = 17,
) -> list[dict[str, float]]:
    """Build deterministic spot-grid payoff diagram for buyer & writer (exact conservation)."""
    lo_s = spot * 0.65
    hi_s = spot * 1.35
    step = (hi_s - lo_s) / max(1, points - 1)
    k_lo_e7 = int(round(strike_low * SCALE))
    k_hi_e7 = int(round(strike_high * SCALE))
    contracts_e7 = int(round(contracts * SCALE))
    max_payoff_e7 = ceil_mul_scale(k_hi_e7 - k_lo_e7, contracts_e7)
    rows: list[dict[str, float]] = []
    for i in range(points):
        s = lo_s + i * step
        payout_e7 = compute_spread_payoff(
            option_kind=option_kind,
            strike_low_e7=k_lo_e7,
            strike_high_e7=k_hi_e7,
            contracts_e7=contracts_e7,
            max_payoff_e7=max_payoff_e7,
            realized_spot_e7=max(1, int(round(s * SCALE))),
        )
        payout = payout_e7 / SCALE
        buyer_net = payout - premium_usd
        writer_net = -buyer_net
        rows.append(
            {
                "spot": round(s, 4),
                "shock_pct": round((s / spot - 1.0) * 100.0, 1),
                "buyer_net_usd": round(buyer_net, 2),
                "writer_net_usd": round(writer_net, 2),
            }
        )
    return rows
