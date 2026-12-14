#![no_std]

use soroban_sdk::{
    contract, contracterror, contractimpl, contracttype, token, Address, Bytes, BytesN, Env,
};

/// Stellar stroop fixed-point scale (`10^7 = 1.0000000`).
pub const SCALE: i128 = 10_000_000;
pub const BPS_DENOM: i128 = 10_000;
/// Delegated AI agent max premium ratio (`95.00%` of max payoff) preventing 1-stroop risk-free drain.
pub const MAX_DELEGATED_PREMIUM_RATIO_BPS: i128 = 9_500;
/// Minimum option duration for delegated agent trades (seconds).
pub const MIN_DELEGATED_EXPIRY_SEC: u64 = 10;
/// Commit-reveal expiry window (1 hour) and minimum cross-ledger delay (1 ledger).
pub const COMMIT_TTL_SEC: u64 = 3_600;
pub const COMMIT_TEMP_LEDGERS: u32 = 1_000;
/// Post-expiry oracle grace period before permissionless emergency principal refund (7 days).
pub const EMERGENCY_REFUND_DELAY_SEC: u64 = 604_800;

const MIN_BUMP_LEDGERS: u32 = 100_000;
const BUMP_THRESHOLD_LEDGERS: u32 = 50_000;
const SETTLEMENT_BUFFER_LEDGERS: u32 = 120_960; // ~7 days at 5s/ledger
const MAX_LEDGER_TTL: u32 = 3_110_400; // ~180 days safety cap

#[contracterror]
#[derive(Copy, Clone, Debug, Eq, PartialEq, PartialOrd, Ord)]
#[repr(u32)]
pub enum OrbitError {
    AlreadyInitialized = 1,
    NotInitialized = 2,
    Paused = 3,
    InvalidAmount = 4,
    InvalidStrikes = 5,
    InvalidPremium = 6,
    InvalidOptionKind = 7,
    InvalidExpiry = 8,
    InsufficientCollateral = 9,
    AgentNotAuthorized = 10,
    AgentExpired = 11,
    AgentPerTradeCapExceeded = 12,
    AgentTotalSpendExceeded = 13,
    AgentMaxLossBpsExceeded = 14,
    PositionNotFound = 15,
    AlreadySettled = 16,
    NotExpiredYet = 17,
    InvalidPolicy = 18,
    CommitNotFound = 19,
    CommitTooFresh = 20,
    MathOverflow = 21,
    AssetMismatch = 22,
    EmergencyRefundTooEarly = 23,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ProtocolConfig {
    pub admin: Address,
    pub oracle: Address,
    pub collateral_token: Address,
    pub paused: bool,
    pub next_position_id: u64,
    pub total_free_collateral: i128,
    pub total_locked_margin: i128,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct AgentPolicy {
    pub active: bool,
    pub max_per_trade: i128,
    pub max_total_spend: i128,
    pub spent_total: i128,
    pub max_loss_bps: u32,
    pub expiry_ledger: u32,
    pub require_commit_reveal: bool,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct QuoteCommitRecord {
    pub ledger_seq: u32,
    pub timestamp: u64,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct SpreadPosition {
    pub id: u64,
    pub asset_id: u32, // 0=XLM, 1=SOL, 2=ETH, 3=BTC
    pub buyer: Address,
    pub writer: Address,
    pub executor: Address,
    pub option_kind: u32, // 0 = CallSpread, 1 = PutSpread, 2 = BinaryEventCall
    pub strike_low_e7: i128,
    pub strike_high_e7: i128,
    pub contracts_e7: i128,
    pub premium_e7: i128,
    pub max_payoff_e7: i128,
    pub expiry_ts: u64,
    pub settled: bool,
    pub settlement_spot_e7: i128,
    pub buyer_payout_e7: i128,
}

#[contracttype]
#[derive(Clone)]
pub enum DataKey {
    Config,
    Balance(Address),
    Agent(Address, Address),
    Position(u64),
    /// Binds commitment to (executor, buyer, writer, hash) in temporary storage.
    Commit(Address, Address, Address, BytesN<32>),
}

fn clamp_ttl(ledgers: u32) -> u32 {
    if ledgers < MIN_BUMP_LEDGERS {
        MIN_BUMP_LEDGERS
    } else if ledgers > MAX_LEDGER_TTL {
        MAX_LEDGER_TTL
    } else {
        ledgers
    }
}

fn bump_instance(env: &Env) {
    env.storage()
        .instance()
        .extend_ttl(BUMP_THRESHOLD_LEDGERS, MIN_BUMP_LEDGERS);
}

fn load_config(env: &Env) -> Result<ProtocolConfig, OrbitError> {
    env.storage()
        .instance()
        .get(&DataKey::Config)
        .ok_or(OrbitError::NotInitialized)
}

fn save_config(env: &Env, cfg: &ProtocolConfig) {
    env.storage().instance().set(&DataKey::Config, cfg);
    bump_instance(env);
}

fn get_balance_internal(env: &Env, user: &Address) -> i128 {
    env.storage()
        .persistent()
        .get(&DataKey::Balance(user.clone()))
        .unwrap_or(0)
}

fn set_balance_internal(env: &Env, user: &Address, amount: i128) {
    let key = DataKey::Balance(user.clone());
    env.storage().persistent().set(&key, &amount);
    env.storage()
        .persistent()
        .extend_ttl(&key, BUMP_THRESHOLD_LEDGERS, MIN_BUMP_LEDGERS);
}

/// Deterministic ceiling division `(a * b + SCALE - 1) / SCALE` for positive i128 values.
pub fn ceil_mul_scale(a: i128, b: i128) -> Result<i128, OrbitError> {
    if a <= 0 || b <= 0 {
        return Err(OrbitError::InvalidAmount);
    }
    let prod = a.checked_mul(b).ok_or(OrbitError::MathOverflow)?;
    let num = prod
        .checked_add(SCALE - 1)
        .ok_or(OrbitError::MathOverflow)?;
    Ok(num / SCALE)
}

/// Deterministic pure-i128 option-spread payoff strictly bounded in `[0, max_payoff_e7]`.
pub fn compute_spread_payoff(
    option_kind: u32,
    strike_low_e7: i128,
    strike_high_e7: i128,
    contracts_e7: i128,
    max_payoff_e7: i128,
    realized_spot_e7: i128,
) -> Result<i128, OrbitError> {
    if realized_spot_e7 <= 0 {
        return Err(OrbitError::InvalidAmount);
    }
    let width = strike_high_e7
        .checked_sub(strike_low_e7)
        .ok_or(OrbitError::MathOverflow)?;
    if width <= 0 || contracts_e7 <= 0 || max_payoff_e7 <= 0 {
        return Err(OrbitError::InvalidStrikes);
    }

    let raw_payout = match option_kind {
        0 => {
            let diff = realized_spot_e7.saturating_sub(strike_low_e7);
            if diff <= 0 {
                0
            } else if diff >= width {
                max_payoff_e7
            } else {
                diff.checked_mul(contracts_e7)
                    .ok_or(OrbitError::MathOverflow)?
                    / SCALE
            }
        }
        1 => {
            let diff = strike_high_e7.saturating_sub(realized_spot_e7);
            if diff <= 0 {
                0
            } else if diff >= width {
                max_payoff_e7
            } else {
                diff.checked_mul(contracts_e7)
                    .ok_or(OrbitError::MathOverflow)?
                    / SCALE
            }
        }
        2 => {
            if realized_spot_e7 >= strike_low_e7 {
                max_payoff_e7
            } else {
                0
            }
        }
        _ => return Err(OrbitError::InvalidOptionKind),
    };

    Ok(if raw_payout > max_payoff_e7 {
        max_payoff_e7
    } else if raw_payout < 0 {
        0
    } else {
        raw_payout
    })
}

/// Canonical 112-byte big-endian SHA-256 quote commitment matching Python & browser WebCrypto.
/// Layout: `asset_id(4B) | option_kind(4B) | strike_low_e7(16B) | strike_high_e7(16B) | contracts_e7(16B) | premium_e7(16B) | expiry_ts(8B) | salt(32B)`.
#[allow(clippy::too_many_arguments)]
pub fn compute_quote_hash(
    env: &Env,
    asset_id: u32,
    option_kind: u32,
    strike_low_e7: i128,
    strike_high_e7: i128,
    contracts_e7: i128,
    premium_e7: i128,
    expiry_ts: u64,
    salt: &BytesN<32>,
) -> BytesN<32> {
    let mut payload = Bytes::new(env);
    payload.extend_from_array(&asset_id.to_be_bytes());
    payload.extend_from_array(&option_kind.to_be_bytes());
    payload.extend_from_array(&strike_low_e7.to_be_bytes());
    payload.extend_from_array(&strike_high_e7.to_be_bytes());
    payload.extend_from_array(&contracts_e7.to_be_bytes());
    payload.extend_from_array(&premium_e7.to_be_bytes());
    payload.extend_from_array(&expiry_ts.to_be_bytes());
    payload.extend_from_array(&salt.to_array());
    env.crypto().sha256(&payload).into()
}

#[contract]
pub struct OrbitSpreadContract;

#[contractimpl]
impl OrbitSpreadContract {
    /// Atomic Soroban Protocol 30 constructor — eliminates post-deploy `initialize()` front-running.
    pub fn __constructor(env: Env, admin: Address, oracle: Address, collateral_token: Address) {
        let cfg = ProtocolConfig {
            admin,
            oracle,
            collateral_token,
            paused: false,
            next_position_id: 1,
            total_free_collateral: 0,
            total_locked_margin: 0,
        };
        save_config(&env, &cfg);
    }

    /// Emergency circuit breaker toggle (admin-only).
    pub fn set_paused(env: Env, paused: bool) -> Result<(), OrbitError> {
        let mut cfg = load_config(&env)?;
        cfg.admin.require_auth();
        cfg.paused = paused;
        save_config(&env, &cfg);
        Ok(())
    }

    /// Rotate pinned settlement oracle address (admin-only, prevents permanent lock if oracle key rotates).
    pub fn set_oracle(env: Env, new_oracle: Address) -> Result<(), OrbitError> {
        let mut cfg = load_config(&env)?;
        cfg.admin.require_auth();
        cfg.oracle = new_oracle;
        save_config(&env, &cfg);
        Ok(())
    }

    /// Deposit real Stellar Asset Contract (SAC) collateral; credits exact received balance delta.
    pub fn deposit(env: Env, owner: Address, amount: i128) -> Result<i128, OrbitError> {
        let mut cfg = load_config(&env)?;
        if cfg.paused {
            return Err(OrbitError::Paused);
        }
        if amount <= 0 {
            return Err(OrbitError::InvalidAmount);
        }
        owner.require_auth();

        let self_addr = env.current_contract_address();
        let token_client = token::Client::new(&env, &cfg.collateral_token);
        let bal_before = token_client.balance(&self_addr);
        token_client.transfer(&owner, &self_addr, &amount);
        let bal_after = token_client.balance(&self_addr);
        let received = bal_after
            .checked_sub(bal_before)
            .ok_or(OrbitError::MathOverflow)?;
        if received <= 0 {
            return Err(OrbitError::InvalidAmount);
        }

        let cur = get_balance_internal(&env, &owner);
        let next = cur.checked_add(received).ok_or(OrbitError::MathOverflow)?;
        set_balance_internal(&env, &owner, next);

        cfg.total_free_collateral = cfg
            .total_free_collateral
            .checked_add(received)
            .ok_or(OrbitError::MathOverflow)?;
        save_config(&env, &cfg);
        Ok(next)
    }

    /// Withdraw unencumbered free collateral back to owner (locked option margin cannot be withdrawn).
    pub fn withdraw(env: Env, owner: Address, amount: i128) -> Result<i128, OrbitError> {
        let mut cfg = load_config(&env)?;
        if amount <= 0 {
            return Err(OrbitError::InvalidAmount);
        }
        owner.require_auth();

        let cur = get_balance_internal(&env, &owner);
        if cur < amount {
            return Err(OrbitError::InsufficientCollateral);
        }
        let next = cur - amount;
        set_balance_internal(&env, &owner, next);

        cfg.total_free_collateral = cfg
            .total_free_collateral
            .checked_sub(amount)
            .ok_or(OrbitError::MathOverflow)?;
        save_config(&env, &cfg);

        let token_client = token::Client::new(&env, &cfg.collateral_token);
        token_client.transfer(&env.current_contract_address(), &owner, &amount);
        Ok(next)
    }

    /// Delegate bounded option-buying authority to an autonomous AI trading agent.
    #[allow(clippy::too_many_arguments)]
    pub fn set_agent_policy(
        env: Env,
        owner: Address,
        agent: Address,
        max_per_trade: i128,
        max_total_spend: i128,
        max_loss_bps: u32,
        expiry_ledger: u32,
        require_commit_reveal: bool,
    ) -> Result<(), OrbitError> {
        let cfg = load_config(&env)?;
        if cfg.paused {
            return Err(OrbitError::Paused);
        }
        owner.require_auth();
        let cur_ledger = env.ledger().sequence();
        if owner == agent
            || max_per_trade <= 0
            || max_total_spend < max_per_trade
            || max_loss_bps == 0
            || max_loss_bps > 10_000
            || expiry_ledger <= cur_ledger
        {
            return Err(OrbitError::InvalidPolicy);
        }

        let policy = AgentPolicy {
            active: true,
            max_per_trade,
            max_total_spend,
            spent_total: 0,
            max_loss_bps,
            expiry_ledger,
            require_commit_reveal,
        };
        let key = DataKey::Agent(owner, agent);
        let ttl = clamp_ttl(expiry_ledger.saturating_sub(cur_ledger).saturating_add(20_000));
        env.storage().persistent().set(&key, &policy);
        env.storage().persistent().extend_ttl(&key, BUMP_THRESHOLD_LEDGERS.min(ttl), ttl);
        bump_instance(&env);
        Ok(())
    }

    /// Immediately revoke an AI agent's delegated execution rights.
    pub fn revoke_agent(env: Env, owner: Address, agent: Address) -> Result<(), OrbitError> {
        let _ = load_config(&env)?;
        owner.require_auth();
        let key = DataKey::Agent(owner, agent);
        if let Some(mut policy) = env.storage().persistent().get::<DataKey, AgentPolicy>(&key) {
            policy.active = false;
            env.storage().persistent().set(&key, &policy);
        }
        bump_instance(&env);
        Ok(())
    }

    /// Commit a SHA-256 sealed quote hash in temporary storage, bound to `(executor, buyer, writer)`.
    /// Reveal requires `current_ledger >= commit_ledger + 1` (prevents same-ledger front-running).
    pub fn commit_quote(
        env: Env,
        executor: Address,
        buyer: Address,
        writer: Address,
        commitment: BytesN<32>,
    ) -> Result<(), OrbitError> {
        let cfg = load_config(&env)?;
        if cfg.paused {
            return Err(OrbitError::Paused);
        }
        executor.require_auth();
        let key = DataKey::Commit(executor, buyer, writer, commitment);
        let rec = QuoteCommitRecord {
            ledger_seq: env.ledger().sequence(),
            timestamp: env.ledger().timestamp(),
        };
        env.storage().temporary().set(&key, &rec);
        env.storage()
            .temporary()
            .extend_ttl(&key, COMMIT_TEMP_LEDGERS / 2, COMMIT_TEMP_LEDGERS);
        bump_instance(&env);
        Ok(())
    }

    /// Open a 100% fully-collateralized capped option spread bound to `asset_id`.
    /// Enforces anti-smurfing cumulative `max_loss_bps`, anti-self-dealing (`executor != writer`),
    /// premium ratio cap on delegated trades, dynamic TTL covering expiry + 7d buffer, and Commit-Reveal.
    #[allow(clippy::too_many_arguments)]
    pub fn open_spread(
        env: Env,
        asset_id: u32,
        buyer: Address,
        writer: Address,
        executor: Address,
        option_kind: u32,
        strike_low_e7: i128,
        strike_high_e7: i128,
        contracts_e7: i128,
        premium_e7: i128,
        expiry_ts: u64,
        reveal_salt: Option<BytesN<32>>,
    ) -> Result<u64, OrbitError> {
        let mut cfg = load_config(&env)?;
        if cfg.paused {
            return Err(OrbitError::Paused);
        }
        if buyer == writer || executor == writer {
            return Err(OrbitError::InvalidPolicy);
        }
        if option_kind > 2 {
            return Err(OrbitError::InvalidOptionKind);
        }
        if strike_low_e7 <= 0 || strike_high_e7 <= strike_low_e7 {
            return Err(OrbitError::InvalidStrikes);
        }
        if contracts_e7 <= 0 || premium_e7 <= 0 {
            return Err(OrbitError::InvalidAmount);
        }
        let now_ts = env.ledger().timestamp();
        let cur_ledger = env.ledger().sequence();
        if expiry_ts <= now_ts {
            return Err(OrbitError::InvalidExpiry);
        }

        let width = strike_high_e7
            .checked_sub(strike_low_e7)
            .ok_or(OrbitError::MathOverflow)?;
        let max_payoff_e7 = ceil_mul_scale(width, contracts_e7)?;
        if premium_e7 >= max_payoff_e7 {
            return Err(OrbitError::InvalidPremium);
        }

        // Authenticate executor (owner or delegated AI agent) AND writer counterparty
        executor.require_auth();
        writer.require_auth();

        let buyer_free = get_balance_internal(&env, &buyer);
        if buyer_free < premium_e7 {
            return Err(OrbitError::InsufficientCollateral);
        }

        let mut require_commit = false;
        if executor != buyer {
            // Delegated AI agent risk firewall
            if expiry_ts.saturating_sub(now_ts) < MIN_DELEGATED_EXPIRY_SEC {
                return Err(OrbitError::InvalidExpiry);
            }
            // Prevent 1-stroop zero-risk extraction (premium <= 95% of max_payoff)
            let prem_scaled = premium_e7
                .checked_mul(BPS_DENOM)
                .ok_or(OrbitError::MathOverflow)?;
            let max_prem_allowed = max_payoff_e7
                .checked_mul(MAX_DELEGATED_PREMIUM_RATIO_BPS)
                .ok_or(OrbitError::MathOverflow)?;
            if prem_scaled > max_prem_allowed {
                return Err(OrbitError::InvalidPremium);
            }

            let agent_key = DataKey::Agent(buyer.clone(), executor.clone());
            let mut policy: AgentPolicy = env
                .storage()
                .persistent()
                .get(&agent_key)
                .ok_or(OrbitError::AgentNotAuthorized)?;

            if !policy.active {
                return Err(OrbitError::AgentNotAuthorized);
            }
            if cur_ledger > policy.expiry_ledger {
                return Err(OrbitError::AgentExpired);
            }
            if premium_e7 > policy.max_per_trade {
                return Err(OrbitError::AgentPerTradeCapExceeded);
            }
            let new_spent = policy
                .spent_total
                .checked_add(premium_e7)
                .ok_or(OrbitError::MathOverflow)?;
            if new_spent > policy.max_total_spend {
                return Err(OrbitError::AgentTotalSpendExceeded);
            }

            // Anti-smurfing cumulative equity risk cap:
            // `new_spent <= (buyer_free + policy.spent_total) * max_loss_bps / 10_000`
            let effective_equity = buyer_free
                .checked_add(policy.spent_total)
                .ok_or(OrbitError::MathOverflow)?;
            let max_cum_loss = effective_equity
                .checked_mul(i128::from(policy.max_loss_bps))
                .ok_or(OrbitError::MathOverflow)?
                / BPS_DENOM;
            if new_spent > max_cum_loss {
                return Err(OrbitError::AgentMaxLossBpsExceeded);
            }

            require_commit = policy.require_commit_reveal;
            policy.spent_total = new_spent;
            let ttl = clamp_ttl(policy.expiry_ledger.saturating_sub(cur_ledger).saturating_add(20_000));
            env.storage().persistent().set(&agent_key, &policy);
            env.storage()
                .persistent()
                .extend_ttl(&agent_key, BUMP_THRESHOLD_LEDGERS.min(ttl), ttl);
        }

        // Commit-Reveal verification (mandatory when `policy.require_commit_reveal == true` or salt provided)
        if require_commit || reveal_salt.is_some() {
            let salt = reveal_salt.ok_or(OrbitError::CommitNotFound)?;
            let expected_hash = compute_quote_hash(
                &env,
                asset_id,
                option_kind,
                strike_low_e7,
                strike_high_e7,
                contracts_e7,
                premium_e7,
                expiry_ts,
                &salt,
            );
            let commit_key =
                DataKey::Commit(executor.clone(), buyer.clone(), writer.clone(), expected_hash);
            let rec: QuoteCommitRecord = env
                .storage()
                .temporary()
                .get(&commit_key)
                .ok_or(OrbitError::CommitNotFound)?;
            if cur_ledger <= rec.ledger_seq {
                return Err(OrbitError::CommitTooFresh);
            }
            if now_ts.saturating_sub(rec.timestamp) > COMMIT_TTL_SEC {
                return Err(OrbitError::CommitNotFound);
            }
            env.storage().temporary().remove(&commit_key);
        }

        let writer_margin = max_payoff_e7 - premium_e7;
        let writer_free = get_balance_internal(&env, &writer);
        if writer_free < writer_margin {
            return Err(OrbitError::InsufficientCollateral);
        }

        set_balance_internal(&env, &buyer, buyer_free - premium_e7);
        set_balance_internal(&env, &writer, writer_free - writer_margin);

        cfg.total_free_collateral = cfg
            .total_free_collateral
            .checked_sub(max_payoff_e7)
            .ok_or(OrbitError::MathOverflow)?;
        cfg.total_locked_margin = cfg
            .total_locked_margin
            .checked_add(max_payoff_e7)
            .ok_or(OrbitError::MathOverflow)?;

        let pos_id = cfg.next_position_id;
        cfg.next_position_id = pos_id.checked_add(1).ok_or(OrbitError::MathOverflow)?;
        save_config(&env, &cfg);

        let pos = SpreadPosition {
            id: pos_id,
            asset_id,
            buyer,
            writer,
            executor,
            option_kind,
            strike_low_e7,
            strike_high_e7,
            contracts_e7,
            premium_e7,
            max_payoff_e7,
            expiry_ts,
            settled: false,
            settlement_spot_e7: 0,
            buyer_payout_e7: 0,
        };
        let pos_key = DataKey::Position(pos_id);
        let dur_ledgers = u32::try_from(expiry_ts.saturating_sub(now_ts) / 5).unwrap_or(MAX_LEDGER_TTL);
        let pos_ttl = clamp_ttl(dur_ledgers.saturating_add(SETTLEMENT_BUFFER_LEDGERS));
        env.storage().persistent().set(&pos_key, &pos);
        env.storage()
            .persistent()
            .extend_ttl(&pos_key, BUMP_THRESHOLD_LEDGERS.min(pos_ttl), pos_ttl);

        Ok(pos_id)
    }

    /// Settle an expired spread position deterministically using pinned oracle & matching `asset_id`.
    /// Exact stroop-level conservation: `buyer_payout + writer_refund == max_payoff_e7`.
    pub fn settle_spread(
        env: Env,
        position_id: u64,
        asset_id: u32,
        realized_spot_e7: i128,
    ) -> Result<i128, OrbitError> {
        let mut cfg = load_config(&env)?;
        cfg.oracle.require_auth();

        let pos_key = DataKey::Position(position_id);
        let mut pos: SpreadPosition = env
            .storage()
            .persistent()
            .get(&pos_key)
            .ok_or(OrbitError::PositionNotFound)?;

        if pos.settled {
            return Err(OrbitError::AlreadySettled);
        }
        if pos.asset_id != asset_id {
            return Err(OrbitError::AssetMismatch);
        }
        if env.ledger().timestamp() < pos.expiry_ts {
            return Err(OrbitError::NotExpiredYet);
        }

        let buyer_payout = compute_spread_payoff(
            pos.option_kind,
            pos.strike_low_e7,
            pos.strike_high_e7,
            pos.contracts_e7,
            pos.max_payoff_e7,
            realized_spot_e7,
        )?;
        let writer_refund = pos.max_payoff_e7 - buyer_payout;

        let buyer_bal = get_balance_internal(&env, &pos.buyer)
            .checked_add(buyer_payout)
            .ok_or(OrbitError::MathOverflow)?;
        set_balance_internal(&env, &pos.buyer, buyer_bal);

        let writer_bal = get_balance_internal(&env, &pos.writer)
            .checked_add(writer_refund)
            .ok_or(OrbitError::MathOverflow)?;
        set_balance_internal(&env, &pos.writer, writer_bal);

        cfg.total_locked_margin = cfg
            .total_locked_margin
            .checked_sub(pos.max_payoff_e7)
            .ok_or(OrbitError::MathOverflow)?;
        cfg.total_free_collateral = cfg
            .total_free_collateral
            .checked_add(pos.max_payoff_e7)
            .ok_or(OrbitError::MathOverflow)?;
        save_config(&env, &cfg);

        pos.settled = true;
        pos.settlement_spot_e7 = realized_spot_e7;
        pos.buyer_payout_e7 = buyer_payout;
        env.storage().persistent().set(&pos_key, &pos);
        env.storage()
            .persistent()
            .extend_ttl(&pos_key, BUMP_THRESHOLD_LEDGERS, MIN_BUMP_LEDGERS);

        Ok(buyer_payout)
    }

    /// Permissionless escape hatch callable >=7 days post-expiry if oracle is unavailable.
    /// Refunds exact original principal (`buyer -> premium_e7`, `writer -> max_payoff_e7 - premium_e7`).
    pub fn emergency_refund_expired(env: Env, position_id: u64) -> Result<(), OrbitError> {
        let mut cfg = load_config(&env)?;
        let pos_key = DataKey::Position(position_id);
        let mut pos: SpreadPosition = env
            .storage()
            .persistent()
            .get(&pos_key)
            .ok_or(OrbitError::PositionNotFound)?;

        if pos.settled {
            return Err(OrbitError::AlreadySettled);
        }
        let unlock_ts = pos
            .expiry_ts
            .checked_add(EMERGENCY_REFUND_DELAY_SEC)
            .ok_or(OrbitError::MathOverflow)?;
        if env.ledger().timestamp() < unlock_ts {
            return Err(OrbitError::EmergencyRefundTooEarly);
        }

        let writer_refund = pos.max_payoff_e7 - pos.premium_e7;
        let buyer_bal = get_balance_internal(&env, &pos.buyer)
            .checked_add(pos.premium_e7)
            .ok_or(OrbitError::MathOverflow)?;
        set_balance_internal(&env, &pos.buyer, buyer_bal);

        let writer_bal = get_balance_internal(&env, &pos.writer)
            .checked_add(writer_refund)
            .ok_or(OrbitError::MathOverflow)?;
        set_balance_internal(&env, &pos.writer, writer_bal);

        cfg.total_locked_margin = cfg
            .total_locked_margin
            .checked_sub(pos.max_payoff_e7)
            .ok_or(OrbitError::MathOverflow)?;
        cfg.total_free_collateral = cfg
            .total_free_collateral
            .checked_add(pos.max_payoff_e7)
            .ok_or(OrbitError::MathOverflow)?;
        save_config(&env, &cfg);

        pos.settled = true;
        pos.buyer_payout_e7 = pos.premium_e7;
        env.storage().persistent().set(&pos_key, &pos);
        Ok(())
    }

    /// View helpers
    pub fn get_config(env: Env) -> Result<ProtocolConfig, OrbitError> {
        load_config(&env)
    }

    pub fn get_balance(env: Env, user: Address) -> i128 {
        get_balance_internal(&env, &user)
    }

    pub fn get_agent_policy(env: Env, owner: Address, agent: Address) -> Option<AgentPolicy> {
        env.storage().persistent().get(&DataKey::Agent(owner, agent))
    }

    pub fn get_position(env: Env, position_id: u64) -> Option<SpreadPosition> {
        env.storage().persistent().get(&DataKey::Position(position_id))
    }
}

#[cfg(test)]
mod test {
    use super::*;
    use soroban_sdk::testutils::{Address as _, Ledger as _};
    use soroban_sdk::token::{Client as TokenClient, StellarAssetClient};

    fn setup() -> (
        Env,
        OrbitSpreadContractClient<'static>,
        TokenClient<'static>,
        Address,
        Address,
        Address,
        Address,
        Address,
    ) {
        let env = Env::default();
        env.mock_all_auths();
        env.ledger().with_mut(|li| {
            li.timestamp = 1_797_200_000;
            li.sequence_number = 1_000;
        });

        let admin = Address::generate(&env);
        let oracle = Address::generate(&env);
        let buyer = Address::generate(&env);
        let writer = Address::generate(&env);
        let agent = Address::generate(&env);

        let token_admin = Address::generate(&env);
        let sac = env.register_stellar_asset_contract_v2(token_admin);
        let sac_admin = StellarAssetClient::new(&env, &sac.address());
        sac_admin.mint(&buyer, &(50_000 * SCALE));
        sac_admin.mint(&writer, &(200_000 * SCALE));
        sac_admin.mint(&agent, &(50_000 * SCALE));

        let contract_id = env.register(OrbitSpreadContract, (&admin, &oracle, &sac.address()));
        let client = OrbitSpreadContractClient::new(&env, &contract_id);
        let token_client = TokenClient::new(&env, &sac.address());
        (env, client, token_client, admin, oracle, buyer, writer, agent)
    }

    #[test]
    fn test_full_agent_delegated_commit_reveal_lifecycle_and_conservation() {
        let (env, client, token_client, _admin, oracle, buyer, writer, agent) = setup();

        client.deposit(&buyer, &(10_000 * SCALE));
        client.deposit(&writer, &(50_000 * SCALE));
        assert!(!env.auths().is_empty());

        // Require commit-reveal on delegated agent policy!
        client.set_agent_policy(&buyer, &agent, &(1_000 * SCALE), &(2_500 * SCALE), &1_500, &2_000, &true);

        let expiry_ts = 1_797_286_400u64;
        let salt = BytesN::from_array(&env, &[0x42u8; 32]);
        let commit = compute_quote_hash(
            &env,
            0,
            0,
            100 * SCALE,
            120 * SCALE,
            100 * SCALE,
            600 * SCALE,
            expiry_ts,
            &salt,
        );

        // Passing None when policy requires commit-reveal MUST fail (CommitNotFound = 19)
        assert_eq!(
            client.try_open_spread(
                &0, &buyer, &writer, &agent, &0, &(100 * SCALE), &(120 * SCALE), &(100 * SCALE), &(600 * SCALE), &expiry_ts, &None
            ),
            Err(Ok(OrbitError::CommitNotFound))
        );

        client.commit_quote(&agent, &buyer, &writer, &commit);

        // Same-ledger reveal MUST fail (CommitTooFresh = 20)
        assert_eq!(
            client.try_open_spread(
                &0, &buyer, &writer, &agent, &0, &(100 * SCALE), &(120 * SCALE), &(100 * SCALE), &(600 * SCALE), &expiry_ts, &Some(salt.clone())
            ),
            Err(Ok(OrbitError::CommitTooFresh))
        );

        // Advance 1 ledger -> reveal succeeds!
        env.ledger().with_mut(|li| li.sequence_number = 1_001);
        let pos_id = client.open_spread(
            &0, &buyer, &writer, &agent, &0, &(100 * SCALE), &(120 * SCALE), &(100 * SCALE), &(600 * SCALE), &expiry_ts, &Some(salt),
        );
        assert_eq!(pos_id, 1);
        assert_eq!(client.get_balance(&buyer), 9_400 * SCALE);
        assert_eq!(client.get_balance(&writer), 48_600 * SCALE);

        // Withdraw overdraft MUST fail with InsufficientCollateral (9)
        assert_eq!(
            client.try_withdraw(&buyer, &(9_401 * SCALE)),
            Err(Ok(OrbitError::InsufficientCollateral))
        );

        // Wrong asset_id on settlement MUST fail (AssetMismatch = 22)
        env.ledger().with_mut(|li| li.timestamp = expiry_ts + 10);
        assert_eq!(
            client.try_settle_spread(&pos_id, &1, &(112 * SCALE)),
            Err(Ok(OrbitError::AssetMismatch))
        );

        let payout = client.settle_spread(&pos_id, &0, &(112 * SCALE));
        assert_eq!(payout, 1_200 * SCALE);
        assert_eq!(env.auths()[0].0, oracle);
        assert_eq!(client.get_balance(&buyer), 10_600 * SCALE);
        assert_eq!(client.get_balance(&writer), 49_400 * SCALE);
        assert_eq!(token_client.balance(&client.address), 60_000 * SCALE);
    }

    #[test]
    fn test_anti_smurfing_self_dealing_and_agent_firewall_guards() {
        let (env, client, _tok, _admin, _oracle, buyer, writer, agent) = setup();
        client.deposit(&buyer, &(10_000 * SCALE));
        client.deposit(&writer, &(50_000 * SCALE));
        client.deposit(&agent, &(5_000 * SCALE));

        // 8% max cumulative equity loss (800 bps of 10,000 = 800 max total loss), max_total_spend = 2,000
        client.set_agent_policy(&buyer, &agent, &(1_000 * SCALE), &(2_000 * SCALE), &800, &1_500, &false);
        let expiry_ts = 1_797_286_400u64;

        // Attack 1: Self-dealing (`executor == writer`) blocked -> InvalidPolicy (18)
        assert_eq!(
            client.try_open_spread(
                &0, &buyer, &agent, &agent, &0, &(100 * SCALE), &(120 * SCALE), &(100 * SCALE), &(500 * SCALE), &expiry_ts, &None
            ),
            Err(Ok(OrbitError::InvalidPolicy))
        );

        // Attack 2: 1-stroop risk-free extraction (`premium > 95% of max_payoff`) blocked -> InvalidPremium (6)
        assert_eq!(
            client.try_open_spread(
                &0, &buyer, &writer, &agent, &0, &(100 * SCALE), &(105 * SCALE), &(100 * SCALE), &(490 * SCALE), &expiry_ts, &None
            ),
            Err(Ok(OrbitError::InvalidPremium))
        );

        // Attack 3: Order-splitting smurfing bypass blocked!
        // First slice = 600 (6% <= 8%) passes; second slice = 300 (600 + 300 = 900 > 800 = 8% of 10,000!) MUST FAIL!
        client.open_spread(
            &0, &buyer, &writer, &agent, &1, &(80 * SCALE), &(100 * SCALE), &(100 * SCALE), &(600 * SCALE), &expiry_ts, &None,
        );
        assert_eq!(
            client.try_open_spread(
                &0, &buyer, &writer, &agent, &1, &(80 * SCALE), &(100 * SCALE), &(100 * SCALE), &(300 * SCALE), &expiry_ts, &None
            ),
            Err(Ok(OrbitError::AgentMaxLossBpsExceeded))
        );

        // Pause circuit breaker blocks new positions -> Paused (3)
        client.set_paused(&true);
        assert_eq!(
            client.try_open_spread(
                &0, &buyer, &writer, &buyer, &1, &(80 * SCALE), &(100 * SCALE), &(100 * SCALE), &(100 * SCALE), &expiry_ts, &None
            ),
            Err(Ok(OrbitError::Paused))
        );
        client.set_paused(&false);

        // Revocation & expiry checks
        client.revoke_agent(&buyer, &agent);
        assert_eq!(
            client.try_open_spread(
                &0, &buyer, &writer, &agent, &1, &(80 * SCALE), &(100 * SCALE), &(100 * SCALE), &(100 * SCALE), &expiry_ts, &None
            ),
            Err(Ok(OrbitError::AgentNotAuthorized))
        );

        client.set_agent_policy(&buyer, &agent, &(500 * SCALE), &(900 * SCALE), &800, &1_500, &false);
        env.ledger().with_mut(|li| li.sequence_number = 1_501);
        assert_eq!(
            client.try_open_spread(
                &0, &buyer, &writer, &agent, &1, &(80 * SCALE), &(100 * SCALE), &(100 * SCALE), &(100 * SCALE), &expiry_ts, &None
            ),
            Err(Ok(OrbitError::AgentExpired))
        );
    }

    #[test]
    fn test_fractional_stroops_oracle_rotation_and_emergency_refund_escape_hatch() {
        let (env, client, _tok, _admin, _oracle, buyer, writer, _agent) = setup();
        client.deposit(&buyer, &(10_000 * SCALE));
        client.deposit(&writer, &(50_000 * SCALE));
        let expiry_ts = 1_797_286_400u64;

        // Fractional contracts (3.3333333) & fractional width (0.7777777) -> exact ceiling lock & max-ITM full payout
        let pid = client.open_spread(
            &1, &buyer, &writer, &buyer, &0, &(10 * SCALE), &(10 * SCALE + 7_777_777), &(33_333_333), &(10_000_000), &expiry_ts, &None,
        );
        let pos = client.get_position(&pid).unwrap();
        assert_eq!(
            compute_spread_payoff(0, pos.strike_low_e7, pos.strike_high_e7, pos.contracts_e7, pos.max_payoff_e7, 20 * SCALE).unwrap(),
            pos.max_payoff_e7
        );

        // Emergency refund blocked before expiry + 7d
        env.ledger().with_mut(|li| li.timestamp = expiry_ts + EMERGENCY_REFUND_DELAY_SEC - 1);
        assert_eq!(
            client.try_emergency_refund_expired(&pid),
            Err(Ok(OrbitError::EmergencyRefundTooEarly))
        );

        // Permissionless emergency refund succeeds >= 7d post-expiry, restoring exact principal
        env.ledger().with_mut(|li| li.timestamp = expiry_ts + EMERGENCY_REFUND_DELAY_SEC);
        client.emergency_refund_expired(&pid);
        assert_eq!(client.get_balance(&buyer), 10_000 * SCALE);
        assert_eq!(client.get_balance(&writer), 50_000 * SCALE);
        assert_eq!(client.get_config().total_locked_margin, 0);

        // Oracle rotation works cleanly
        let new_oracle = Address::generate(&env);
        client.set_oracle(&new_oracle);
        assert_eq!(client.get_config().oracle, new_oracle);

        // Exact SHA-256 digest vector cross-checked identically in Python pytest & browser WebCrypto!
        let salt = BytesN::from_array(&env, &[0x42u8; 32]);
        let h = compute_quote_hash(
            &env, 0, 0, 100 * SCALE, 120 * SCALE, 100 * SCALE, 600 * SCALE, 1_797_286_400, &salt,
        );
        let expected = BytesN::from_array(
            &env,
            &[
                0x5b, 0x24, 0x2e, 0x54, 0xdf, 0x84, 0x26, 0xa0, 0x0d, 0x4f, 0x38, 0x9a, 0x3c, 0x54,
                0x6b, 0xfa, 0x84, 0x55, 0xbf, 0x2f, 0x5e, 0xe5, 0xb1, 0x0a, 0x45, 0x83, 0xab, 0x8a,
                0x5d, 0x08, 0xf5, 0xd7,
            ],
        );
        assert_eq!(h, expected);
    }
}
