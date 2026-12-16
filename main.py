"""Solana 1H bars rotation bot for agent-fun/bars-replay/v1.

Strategy in one paragraph: every 12 hourly bars, rank the seven symbols by a
volatility-penalised momentum score (6h/12h/24h close returns minus 2.5x the
24h hourly volatility). Hold only symbols whose score is positive -- an
absolute trend filter, not merely the least-bad of a falling tape -- in the
top three, weighted toward the leader and capped under the 25% weight limit.
When nothing passes the filter the bot sits mostly in cash, keeping only a
small rotating probe position so it stays engaged (and keeps trading) while
the cash brake does the work. A 6h drop worse than 4% in a held symbol exits
that symbol immediately between rebalances. Orders decided on a bar fill at
the next bar's open; sell proceeds cannot fund buys in the same reply, so
after a rotation the bot tops positions up toward the target weights on the
following bars as cash frees up.

Deterministic: no clock, no environment, no randomness. Standard library
only, speaking the protocol through the vendored makefun_bars shim.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

REBALANCE_EVERY = 12          # hourly bars between full re-ranks
LOOKBACKS = ((6, 0.30), (12, 0.40), (24, 0.30))
VOL_PENALTY = 2.5             # score = momentum - VOL_PENALTY * hourly vol
TOP_N = 3
SLOT_WEIGHTS = (0.25, 0.22, 0.18)
MAX_EXPOSURE = 0.88           # of equity, when the filter passes names
WEIGHT_CAP = 0.24             # stay under the harness 25% cap with headroom
PROBE_WEIGHT = 0.06           # cash-mode probe position
EARLY_WEIGHT = 0.08           # opening basket per major, before any history
EARLY_MAJORS = ("SOL", "WETH", "JITOSOL")
STOP_DROP_6H = -0.04          # exit a holding down this much over 6 bars
MIN_DELTA_FRAC = 0.008        # ignore target changes under 0.8% of equity
MAX_SLIPPAGE_BPS = 250        # floor; widened per order for pool impact below

history = {}                  # symbol -> [close, ...] oldest first
target_weights = {}           # symbol -> desired fraction of equity
probe_turn = 0                # rotates the cash-mode probe among leaders
started = False               # opening basket already decided


def _return(closes, bars):
    """Close-to-close return over `bars`, or since the first close if short."""
    if len(closes) > bars:
        return closes[-1] / closes[-1 - bars] - 1.0
    return closes[-1] / closes[0] - 1.0


def _volatility(closes):
    """Population stdev of the last 24 hourly log returns."""
    window = closes[-25:]
    if len(window) < 4:
        return 0.01
    rets = [math.log(window[i] / window[i - 1]) for i in range(1, len(window))]
    mean = sum(rets) / len(rets)
    return math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))


def _score(closes):
    momentum = sum(weight * _return(closes, bars) for bars, weight in LOOKBACKS)
    return momentum - VOL_PENALTY * _volatility(closes)


def _ranked_symbols(state):
    symbols = [s for s in state.symbols if len(history.get(s, ())) >= 2]
    return sorted(symbols, key=lambda s: (-_score(history[s]), s))


def _decide_targets(state):
    """Fresh target weights from the momentum filter (rebalance bars)."""
    global probe_turn
    ranked = _ranked_symbols(state)
    targets = {symbol: 0.0 for symbol in state.symbols}
    if not ranked:
        return targets
    chosen = [s for s in ranked if _score(history[s]) > 0.0][:TOP_N]
    if not chosen:
        # Cash brake: nothing trends strongly enough to pay fees and impact
        # for. Keep one small probe, rotating among the three leaders so a
        # regime change is caught and the trade count stays healthy.
        targets[ranked[probe_turn % min(3, len(ranked))]] = PROBE_WEIGHT
        probe_turn += 1
        return targets
    slots = SLOT_WEIGHTS[:len(chosen)]
    total = sum(slots)
    for symbol, slot in zip(chosen, slots):
        targets[symbol] = min(WEIGHT_CAP, MAX_EXPOSURE * slot / total)
    return targets


def _slippage_bps(state, symbol, notional):
    """Slippage bound for one order: room for the next open to move against
    the latest close plus this trade's own pool impact, capped at 4% so a
    disorderly open rejects the fill instead of paying any price."""
    impact = state.impact_bps(symbol, notional) or 0
    return max(MAX_SLIPPAGE_BPS, min(400, impact + 200))


def _orders_toward(state, targets, min_frac=MIN_DELTA_FRAC, buys_only=False):
    """Sell/buy orders moving current holdings toward target weights.

    Sells are emitted for every overweight symbol; buys share only the cash
    already on hand (this reply's sell proceeds arrive too late), scaled
    pro-rata, with the remainder topped up on later bars. Top-up calls pass
    buys_only with a wider band so ordinary price drift between rebalances
    does not churn fees trimming and re-adding the same positions.
    """
    equity = state.equity
    if equity <= 0:
        return []
    min_delta = int(equity * min_frac)
    sells = []
    buys = []  # (symbol, wanted notional)
    for symbol in sorted(targets):
        holding = state.positions.get(symbol)
        held_value = state.value(symbol, holding.qty) if holding else 0
        wanted_value = int(equity * targets[symbol])
        delta = wanted_value - held_value
        if delta < -min_delta and holding and held_value > 0 and not buys_only:
            if targets[symbol] <= 0.0:
                qty = holding.qty
            else:
                qty = min(holding.qty, holding.qty * (-delta) // held_value)
            if qty > 0:
                sells.append({"side": "sell", "symbol": symbol, "qty": qty,
                              "max_slippage_bps": _slippage_bps(state, symbol, -delta)})
        elif delta > min_delta:
            room = state.weight_room(symbol)
            notional = min(delta, room)
            if notional > min_delta:
                buys.append((symbol, notional))
    budget = int(state.cash * 0.98)
    wanted_total = sum(notional for _, notional in buys)
    orders = list(sells)
    for symbol, notional in buys:
        if wanted_total > budget and wanted_total > 0:
            notional = notional * budget // wanted_total
        if notional > min_delta:
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": notional,
                           "max_slippage_bps": _slippage_bps(state, symbol, notional)})
    return orders


def on_batch(state, batch):
    global target_weights, started
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    bar_index = state.seq - state.warmup_bars

    # Between rebalances, a holding in freefall exits at once.
    if bar_index % REBALANCE_EVERY != 0:
        stopped = []
        for symbol in sorted(state.positions):
            closes = history.get(symbol, [])
            if len(closes) > 6 and _return(closes, 6) < STOP_DROP_6H:
                stopped.append(symbol)
        if stopped:
            for symbol in stopped:
                target_weights[symbol] = 0.0
            return _orders_toward(state, {s: 0.0 for s in stopped})
        # Otherwise top up toward the standing target as rotation cash lands,
        # only where the shortfall is material (over 2.5% of equity).
        if target_weights:
            return _orders_toward(state, target_weights,
                                  min_frac=0.025, buys_only=True)
        return []

    # Rebalance bar. With no usable history yet (no warm-up), open a modest
    # basket of the liquid majors instead of sitting out the first move;
    # the first re-rank at bar 12 then rotates it on evidence.
    deepest = max((len(v) for v in history.values()), default=0)
    if not started and deepest < 13:
        started = True
        target_weights = {symbol: 0.0 for symbol in state.symbols}
        for symbol in EARLY_MAJORS:
            if symbol in target_weights:
                target_weights[symbol] = EARLY_WEIGHT
        if bar_index == 0:
            return []  # decide on the second bar, once a close exists
        return _orders_toward(state, target_weights)
    started = True
    target_weights = _decide_targets(state)
    return _orders_toward(state, target_weights)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
