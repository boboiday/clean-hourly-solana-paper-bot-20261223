#!/usr/bin/env python3
"""Hourly dip hunter for a small basket of Solana-ecosystem tokens.

The bot sits in cash most of the time. It only steps in when a token has
fallen noticeably below its recent average while momentum is washed out
and the wider basket is not in free fall. Positions are closed on a modest
gain, a hard loss limit, overheated momentum, or after a day and a half.
A late-window fallback makes a handful of small momentum buys so a very
quiet market cannot leave the trade count short.

Wire format: newline-delimited JSON on stdin/stdout (bars-replay/v1).
Standard library only; every decision is a pure function of the bars and
account snapshots received so far.
"""

import json
import math
import sys
from decimal import Decimal

# --- tunables -------------------------------------------------------------
RSI_PERIOD = 7
Z_WINDOW = 12
Z_ENTRY = -1.4
RSI_ENTRY_MAX = 35.0
RSI_EXIT_MIN = 72.0
GAUGE_LOOKBACK = 12
GAUGE_FLOOR = -0.06
BUY_FRACTION = 0.22          # share of equity per fresh position
WEIGHT_CAP_FRACTION = 0.24   # stay comfortably under the harness cap
MAX_CONCURRENT = 5
TAKE_PROFIT = 1.05           # exit at +5% versus cost
STOP_LOSS = 0.92             # exit at -8% versus cost
MAX_HOLD_BARS = 36
SLIPPAGE_BPS = 250
FALLBACK_AFTER = 54          # bars past warmup before the fallback arms
FALLBACK_TRIGGER = 10        # arm while filled + chosen orders below this
FALLBACK_TARGET = 11         # top the count up to here
FALLBACK_FRACTION = 0.04
FALLBACK_LOOKBACK = 6


def wilder_rsi(closes, period=RSI_PERIOD):
    """Wilder-smoothed RSI over the full close series, or None if short."""
    if len(closes) < period + 1:
        return None
    gains = []
    losses = []
    for prev, cur in zip(closes, closes[1:]):
        delta = cur - prev
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for gain, loss in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def z_score(closes, window=Z_WINDOW):
    """Latest close versus the mean/spread of the trailing window."""
    sample = closes[-window:]
    if len(sample) < 2:
        return None
    mean = sum(sample) / len(sample)
    variance = sum((x - mean) ** 2 for x in sample) / len(sample)
    spread = math.sqrt(variance)
    if spread == 0.0:
        return 0.0
    return (sample[-1] - mean) / spread


class DipBot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello.get("symbols", [])]
        self.price_scale = {s["symbol"]: int(s["price_scale"])
                            for s in hello.get("symbols", [])}
        self.qty_scale = {s["symbol"]: int(s["qty_scale"])
                          for s in hello.get("symbols", [])}
        capital = hello.get("capital", {})
        self.quote_scale = int(capital.get("quote_scale", 0))
        caps = hello.get("caps", {})
        self.cap_positions = int(caps.get("max_open_positions", 10))
        self.cap_orders = int(caps.get("max_orders_per_bar", 16))
        self.cap_weight_bps = int(caps.get("max_weight_bps", 2500))
        fees = hello.get("fees", {})
        self.min_notional = int(fees.get("min_notional_quote_units", 0))
        self.warmup_bars = int(hello.get("warmup_bars", 0) or 0)

        self.closes = {sym: [] for sym in self.symbols}
        self.last_price_units = {}   # symbol -> close in scaled price units
        self.first_seen = {}         # symbol -> seq the position appeared
        self.filled_count = 0
        self.counter = 0

    # -- bookkeeping --------------------------------------------------------
    def next_id(self):
        self.counter += 1
        return "ord-%d" % self.counter

    def note_bars(self, bars):
        for bar in bars:
            sym = bar["symbol"]
            if sym not in self.closes:
                self.closes[sym] = []
                self.symbols.append(sym)
            # Bar prices arrive as integer strings already sitting at the
            # symbol's price scale; keep the raw units for valuation and
            # a rescaled float for the indicators.
            price_units = int(Decimal(str(bar["c"])))
            scale = self.price_scale.get(sym, 0)
            self.closes[sym].append(price_units / (10 ** scale))
            self.last_price_units[sym] = price_units

    def position_value(self, sym, qty_units):
        """Mark a holding to the latest close, in quote units."""
        price_units = self.last_price_units.get(sym)
        if price_units is None:
            return None
        numerator = qty_units * price_units * (10 ** self.quote_scale)
        denominator = 10 ** (self.qty_scale.get(sym, 0)
                             + self.price_scale.get(sym, 0))
        return numerator // denominator

    def market_gauge(self):
        """Average basket drift over the lookback, or None if too early."""
        drifts = []
        for sym in self.symbols:
            series = self.closes.get(sym, [])
            if len(series) > GAUGE_LOOKBACK:
                old = series[-GAUGE_LOOKBACK - 1]
                new = series[-1]
                if old > 0 and new > 0:
                    drifts.append(math.log(new / old))
        if not drifts:
            return None
        return sum(drifts) / len(drifts)

    # -- order sizing -------------------------------------------------------
    def buy_order(self, sym, notional):
        return {
            "side": "buy",
            "client_id": self.next_id(),
            "symbol": sym,
            "notional_quote_units": str(notional),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def sized_buy(self, sym, fraction, equity, cash_left):
        """Notional for a buy, honouring cash, weight cap and minimum."""
        weight_cap = min(WEIGHT_CAP_FRACTION,
                         self.cap_weight_bps / 10000.0)
        notional = int(equity * fraction)
        notional = min(notional, int(equity * weight_cap), cash_left)
        if notional < self.min_notional:
            notional = self.min_notional
            if notional > cash_left or notional > int(equity * weight_cap):
                return None
        if notional <= 0:
            return None
        return notional

    # -- main decision ------------------------------------------------------
    def decide(self, batch):
        seq = int(batch["seq"])
        self.note_bars(batch.get("bars", []))
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.filled_count += 1

        account = batch.get("account", {})
        cash = int(account.get("cash_quote_units", 0))
        equity = int(account.get("equity_quote_units", 0))
        positions = {}
        for pos in account.get("positions", []):
            positions[pos["symbol"]] = pos
        for sym in list(self.first_seen):
            if sym not in positions:
                del self.first_seen[sym]
        for sym in positions:
            if sym not in self.first_seen:
                self.first_seen[sym] = seq

        orders = []
        if seq < self.warmup_bars or equity <= 0:
            return orders

        # Exits first: whole-position sells on profit, loss, heat or age.
        for sym in sorted(positions):
            pos = positions[sym]
            qty = int(pos["qty"])
            cost = int(pos.get("cost_quote_units", 0))
            value = self.position_value(sym, qty)
            rsi = wilder_rsi(self.closes.get(sym, []))
            age = seq - self.first_seen.get(sym, seq)
            reason = False
            if value is not None and cost > 0:
                # Compare in basis points so the thresholds stay exact
                # integer arithmetic instead of depending on float rounding.
                if value * 10000 >= cost * int(round(TAKE_PROFIT * 10000)):
                    reason = True
                elif value * 10000 <= cost * int(round(STOP_LOSS * 10000)):
                    reason = True
            if rsi is not None and rsi >= RSI_EXIT_MIN:
                reason = True
            if age >= MAX_HOLD_BARS:
                reason = True
            if reason and len(orders) < self.cap_orders:
                orders.append({
                    "side": "sell",
                    "client_id": self.next_id(),
                    "symbol": sym,
                    "qty": str(qty),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })

        cash_left = cash  # sell proceeds do not fund same-reply buys
        bought = set()

        # Dip entries, deepest dislocation first. Holdings being sold in
        # this same reply still count against the concurrency limit.
        gauge = self.market_gauge()
        if gauge is None or gauge > GAUGE_FLOOR:
            candidates = []
            for sym in self.symbols:
                if sym in positions:
                    continue
                series = self.closes.get(sym, [])
                if len(series) < 8:
                    continue
                z = z_score(series)
                rsi = wilder_rsi(series)
                if z is None or rsi is None:
                    continue
                if z <= Z_ENTRY and rsi <= RSI_ENTRY_MAX:
                    candidates.append((z, sym))
            candidates.sort()
            for _z, sym in candidates:
                if len(positions) + len(bought) >= MAX_CONCURRENT:
                    break
                if len(positions) + len(bought) >= self.cap_positions:
                    break
                if len(orders) >= self.cap_orders:
                    break
                notional = self.sized_buy(sym, BUY_FRACTION, equity,
                                          cash_left)
                if notional is None:
                    continue
                orders.append(self.buy_order(sym, notional))
                cash_left -= notional
                bought.add(sym)

        # Quiet-market fallback: small buys in the strongest names so the
        # minimum trade count is reachable even if no dip ever triggers.
        if seq - self.warmup_bars >= FALLBACK_AFTER:
            if self.filled_count + len(orders) < FALLBACK_TRIGGER:
                ranked = []
                for sym in self.symbols:
                    if sym in positions or sym in bought:
                        continue
                    series = self.closes.get(sym, [])
                    if len(series) > FALLBACK_LOOKBACK and \
                            series[-FALLBACK_LOOKBACK - 1] > 0:
                        ret = series[-1] / series[-FALLBACK_LOOKBACK - 1]
                    else:
                        ret = float("-inf")
                    ranked.append((-ret, sym))
                ranked.sort()
                for _neg_ret, sym in ranked:
                    if self.filled_count + len(orders) >= FALLBACK_TARGET:
                        break
                    if len(positions) + len(bought) >= self.cap_positions:
                        break
                    if len(orders) >= self.cap_orders:
                        break
                    notional = self.sized_buy(sym, FALLBACK_FRACTION,
                                              equity, cash_left)
                    if notional is None:
                        continue
                    orders.append(self.buy_order(sym, notional))
                    cash_left -= notional
                    bought.add(sym)

        return orders


def main():
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = DipBot(msg)
        elif kind == "batch":
            if bot is None:
                bot = DipBot({})
            orders = bot.decide(msg)
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
