"""Polar Night SOL Hourly Sprint: bars-replay/v1 hourly momentum bot. handwritten dec17

Cross-sectional momentum with a trend gate: rank symbols by trailing
return, keep the top 3 that trade above their moving average, hold a
3000 bps cash reserve, and cut any position down 700 bps from cost.
Deterministic, standard library only; the wire protocol is owned by
vendor/makefun_bars.py (hello / batch / done in, one reply per batch).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

TOP_N = 3
RESERVE_BPS = 3000
STOP_BPS = 700
SLIPPAGE_BPS = 180
LOOKBACK = 12
TREND_WINDOW = 24
MIN_HISTORY = 6

history = {}


def record_bars(batch):
    for bar in batch.get("bars", []):
        symbol = bar["symbol"]
        closes = history.setdefault(symbol, [])
        closes.append(int(bar["c"]))
        if len(closes) > 96:
            del closes[:-96]


def momentum(symbol):
    closes = history.get(symbol, [])
    if len(closes) < MIN_HISTORY or closes[0] <= 0:
        return None
    back = closes[-1 - min(LOOKBACK, len(closes) - 1)]
    if back <= 0:
        return None
    return closes[-1] / back - 1.0


def above_trend(symbol):
    closes = history.get(symbol, [])
    if not closes:
        return False
    window = closes[-TREND_WINDOW:]
    return closes[-1] * len(window) > sum(window)


def on_batch(state, batch):
    record_bars(batch)
    if state.warming_up:
        return []
    orders = []
    held = dict(state.positions)

    # Hard stop first: exit anything down STOP_BPS from its cost.
    stopped = set()
    for symbol in sorted(held):
        pos = held[symbol]
        value = state.value(symbol, pos.qty)
        if pos.cost > 0 and value * 10000 < pos.cost * (10000 - STOP_BPS):
            orders.append({"side": "sell", "symbol": symbol, "qty": pos.qty,
                           "max_slippage_bps": SLIPPAGE_BPS})
            stopped.add(symbol)

    # Rank the universe by momentum, trend gate applied.
    scored = []
    for symbol in sorted(state.symbols):
        score = momentum(symbol)
        if score is None or score <= 0 or not above_trend(symbol):
            continue
        if state.close(symbol) is None:
            continue
        scored.append((-score, symbol))
    scored.sort()
    targets = [symbol for _, symbol in scored[:TOP_N]]
    target_set = set(targets)

    # Rotate out of holdings that fell out of the top ranks.
    for symbol in sorted(held):
        if symbol not in target_set and symbol not in stopped:
            orders.append({"side": "sell", "symbol": symbol, "qty": held[symbol].qty,
                           "max_slippage_bps": SLIPPAGE_BPS})

    if not targets:
        return orders

    deployable = state.equity * (10000 - RESERVE_BPS) // 10000
    per_name = deployable // len(targets)
    cash = state.cash
    max_orders = state.hello["caps"]["max_orders_per_bar"]
    for symbol in targets:
        if len(orders) >= max_orders or cash <= 0:
            break
        current = state.value(symbol, held[symbol].qty) if symbol in held else 0
        want = per_name - current
        if want <= 0:
            continue
        want = min(want, cash, state.weight_room(symbol))
        impact = state.impact_bps(symbol, want)
        if impact is not None and impact > SLIPPAGE_BPS:
            # Shrink the order until modelled impact fits the slippage cap.
            want = want * SLIPPAGE_BPS // max(impact, 1)
        if want <= 0:
            continue
        orders.append({"side": "buy", "symbol": symbol,
                       "notional_quote_units": want,
                       "max_slippage_bps": SLIPPAGE_BPS})
        cash -= want
    return orders[:max_orders]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
