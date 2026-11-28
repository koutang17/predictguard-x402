"""Fee-aware Kelly sizing and prediction-market execution risk guards."""

import math


ADVERSE_SELECTION_WARNING = (
    "ADVERSE_SELECTION_RISK: Two-leg split orders suffer asymmetric fill bias "
    "(+9.3% single-leg vs -14.7% split-leg in 42-window study)."
)

_ALLOWED_MARKETS = {"BTC-15m", "ETH-15m", "POLYMARKET"}
_ALLOWED_SIDES = {"UP", "DOWN", "YES", "NO"}


def _finite_number(payload, name, default):
    value = payload.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def audit_prediction_edge(payload: dict) -> dict:
    """Return a deterministic pre-trade audit for one prediction-market order."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")

    market = payload.get("market")
    side = payload.get("side")
    if market not in _ALLOWED_MARKETS:
        raise ValueError(f"market must be one of {sorted(_ALLOWED_MARKETS)}")
    if side not in _ALLOWED_SIDES:
        raise ValueError(f"side must be one of {sorted(_ALLOWED_SIDES)}")

    p_win = _finite_number(payload, "p_win", None)
    ask_price = _finite_number(payload, "ask_price", None)
    fee_rate_taker = _finite_number(payload, "fee_rate_taker", 0.02)
    min_edge = _finite_number(payload, "min_edge", 0.006)
    kelly_frac = _finite_number(payload, "kelly_frac", 0.30)
    bankroll = _finite_number(payload, "bankroll", 100.0)
    max_stake_pct = _finite_number(payload, "max_stake_pct", 0.02)
    split_enabled = payload.get("split_enabled", False)

    if not 0.0 <= p_win <= 1.0:
        raise ValueError("p_win must be between 0 and 1")
    if not 0.0 <= ask_price <= 1.0:
        raise ValueError("ask_price must be between 0 and 1")
    if fee_rate_taker < 0.0:
        raise ValueError("fee_rate_taker must be non-negative")
    if min_edge < 0.0:
        raise ValueError("min_edge must be non-negative")
    if kelly_frac < 0.0:
        raise ValueError("kelly_frac must be non-negative")
    if bankroll < 0.0:
        raise ValueError("bankroll must be non-negative")
    if not 0.0 <= max_stake_pct <= 1.0:
        raise ValueError("max_stake_pct must be between 0 and 1")
    if not isinstance(split_enabled, bool):
        raise ValueError("split_enabled must be a boolean")

    c_eff = ask_price * (1.0 + fee_rate_taker)
    edge = p_win - c_eff

    if c_eff >= 1.0 or edge < min_edge:
        f_stake = 0.0
    else:
        kelly = edge / ((1.0 + fee_rate_taker) * (1.0 - c_eff))
        f_stake = max(0.0, kelly) * kelly_frac

    recommended_stake = round(
        min(bankroll * f_stake, bankroll * max_stake_pct), 2
    )
    warnings = []
    reject_reasons = []

    if split_enabled:
        warnings.append(ADVERSE_SELECTION_WARNING)
        reject_reasons.append(
            "Two-leg split orders are blocked by the adverse-selection guard."
        )
    if edge < min_edge:
        reject_reasons.append(
            f"Net edge {edge:.8f} is below minimum {min_edge:.8f} after "
            f"fee-adjusted cost c_eff={c_eff:.8f}."
        )
    if c_eff >= 1.0:
        reject_reasons.append(
            f"Fee-adjusted cost c_eff={c_eff:.8f} must be below 1.0."
        )

    passed = edge >= min_edge and c_eff < 1.0 and not split_enabled
    return {
        "decision": "PASS" if passed else "REJECT",
        "market": market,
        "side": side,
        "p_win": p_win,
        "ask_price": ask_price,
        "fee_rate_taker": fee_rate_taker,
        "c_eff": round(c_eff, 8),
        "edge": round(edge, 8),
        "min_edge": min_edge,
        "kelly_frac": kelly_frac,
        "f_stake": round(f_stake, 8),
        "recommended_stake": recommended_stake,
        "max_stake_pct": max_stake_pct,
        "split_enabled": split_enabled,
        "warnings": warnings,
        "reject_reasons": reject_reasons,
    }
