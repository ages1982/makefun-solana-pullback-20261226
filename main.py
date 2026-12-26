"""Hourly Solana paper-trading bot: RSI pullback, not freefall.

Paper money only, deterministic, standard library only. Buy only a pullback
that is not a collapse: 14-bar Wilder RSI below 34 while the close is still
within 3% of its 24-bar average, so the bot buys dips inside a range instead
of catching falling knives. At most four positions, each about 23% of equity
(under the 25% weight cap), the rest stays in cash. Sell the whole position
when RSI recovers above 58, the position is up 6% on cost, down 6% on cost,
or held 24 bars. If late in the window too few trades have been sent to meet
the 8-trade minimum, the entry RSI threshold relaxes in steps and the average
filter widens. Orders decided on a bar fill at the next open; max slippage
100 bps.
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

RSI_BARS = 14
SMA_BARS = 24
ENTRY_RSI = 34.0
EXIT_RSI = 58.0
TAKE = 1.06
STOP = 0.94
MAX_HOLD = 24
MAX_POS = 4
STAKE_BPS = 2300
MAX_SLIP = 100

series = {}   # symbol -> dict(last, changes, gain, loss, rsi, closes)
held_since = {}
sent = 0

def push(symbol, close):
    s = series.get(symbol)
    if s is None:
        s = series[symbol] = {"last": None, "changes": [], "gain": None,
                              "loss": None, "rsi": None, "closes": []}
    if s["last"] is not None:
        ch = close - s["last"]
        up = ch if ch > 0 else 0.0
        dn = -ch if ch < 0 else 0.0
        if s["gain"] is None:
            s["changes"].append(ch)
            if len(s["changes"]) == RSI_BARS:
                s["gain"] = sum(x if x > 0 else 0.0 for x in s["changes"]) / RSI_BARS
                s["loss"] = sum(-x if x < 0 else 0.0 for x in s["changes"]) / RSI_BARS
        else:
            s["gain"] = (s["gain"] * (RSI_BARS - 1) + up) / RSI_BARS
            s["loss"] = (s["loss"] * (RSI_BARS - 1) + dn) / RSI_BARS
        if s["gain"] is not None:
            if s["loss"] == 0:
                s["rsi"] = 100.0 if s["gain"] > 0 else 50.0
            elif s["gain"] == 0:
                s["rsi"] = 0.0
            else:
                s["rsi"] = 100.0 - 100.0 / (1.0 + s["gain"] / s["loss"])
    s["last"] = close
    s["closes"].append(close)
    if len(s["closes"]) > SMA_BARS:
        s["closes"].pop(0)
    return s

def on_batch(state, batch):
    global sent
    info = {}
    for bar in batch["bars"]:
        info[bar["symbol"]] = push(bar["symbol"], float(int(bar["c"])))
    if state.warming_up:
        return []
    orders = []
    selling = set()
    for symbol in sorted(state.positions):
        held = state.positions[symbol]
        if symbol not in held_since:
            held_since[symbol] = state.seq
        value = state.value(symbol, held.qty)
        s = info.get(symbol)
        r = s["rsi"] if s else None
        if (r is not None and r > EXIT_RSI) or value >= held.cost * TAKE \
                or value <= held.cost * STOP or state.seq - held_since[symbol] >= MAX_HOLD:
            orders.append({"side": "sell", "symbol": symbol, "qty": held.qty,
                           "max_slippage_bps": MAX_SLIP})
            selling.add(symbol)
    for symbol in list(held_since):
        if symbol not in state.positions:
            del held_since[symbol]
    threshold, floor = ENTRY_RSI, 0.97
    if sent < 8 and state.seq > 95:
        threshold, floor = 48.0, 0.90
    elif sent < 8 and state.seq > 60:
        threshold, floor = 42.0, 0.94
    slots = MAX_POS - len(state.positions) + len(selling)
    cash = state.cash
    cands = []
    for symbol, s in info.items():
        if s["rsi"] is None or s["rsi"] >= threshold or symbol in state.positions:
            continue
        if len(s["closes"]) >= SMA_BARS:
            sma = sum(s["closes"]) / len(s["closes"])
            if s["last"] < floor * sma:
                continue
        cands.append((s["rsi"], symbol))
    for r, symbol in sorted(cands)[:max(0, slots)]:
        amount = min(state.equity * STAKE_BPS // 10000, state.weight_room(symbol), cash)
        if amount <= 0:
            continue
        orders.append({"side": "buy", "symbol": symbol,
                       "notional_quote_units": amount, "max_slippage_bps": MAX_SLIP})
        cash -= amount
    sent += len(orders)
    return orders

makefun_bars.run(on_batch)
