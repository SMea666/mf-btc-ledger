"""BTC Ledger entry point: agent-fun/btc-ledger/v1 lockstep protocol adapter.

The grader runs `python3 -P -s /bot/main.py` with this repository mounted at
/bot. It sends one closed 15-minute candle per line on stdin (ETH, SOL, RAY
quoted in BTC, prices as pBTC integer strings) and expects exactly one
decision line back per input line, flushed before the next line is read:

    {"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}

This adapter wraps strategy.compute_weights (target portfolio weights) into
that protocol:

- Candles are kept time-aligned per asset. An asset with no candle at a step
  is forward-filled with its last close for signal purposes only; decisions
  are made only on the asset's own lines.
- Target weights are computed once per step, on the step's first line, from
  candles up to that step (assets whose line has not arrived yet this step
  contribute their previous close). The strategy sees a 288-step window so
  its endgame ramp-down is timed against the real final bar.
- The portfolio is simulated with the contest's exact integer accounting
  (pBTC balances, fills at the next candle's open, 0.3% fee, orders on a
  missing next candle rejected), so buy/sell percentages are sized against
  the same total-holdings figure the grader uses.
- A target-weight change becomes an order only when it is at least ~15% of
  total holdings (the contest minimum trade is 20%); sells to a zero target
  close the whole position. Orders are never sent on the last step, where
  they could not fill.
- Prize eligibility needs at least one filled trade. If the trend strategy
  has stayed flat for 220 steps, the adapter buys 20% of the strongest
  48-bar momentum asset and closes it again in the endgame, so the entry is
  never disqualified for not trading.

Pure standard library, no randomness: two runs on the same candles produce
byte-identical decisions.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from strategy import ASSETS, compute_weights  # noqa: E402

STEP_MS = 15 * 60_000
TOTAL_STEPS = 288
START_PBTC = 10**12
FEE_NUM = 9970  # 0.3% fee: keep 9970/10000
FEE_DEN = 10000
HOLD = {"action": "hold"}
MIN_DELTA = 0.15
FALLBACK_STEP = 220
FALLBACK_EXIT_STEP = 280


def _value(qty: int, price: int) -> int:
    """Position value in pBTC: floor(qty * price / 1e12)."""
    return (qty * price) // 10**12


class Adapter:
    def __init__(self) -> None:
        self.btc = START_PBTC
        self.qty = {a: 0 for a in ASSETS}
        self.latest_close = {a: 0 for a in ASSETS}
        self.pending = {}  # asset -> (side, pct, t_decided, spend_or_qty)
        self.hist = {a: [] for a in ASSETS}  # aligned float candles per step
        self.step_ts = []  # t of each step in arrival order
        self.step_index = -1
        self.target = None  # cached target weights for the current step
        self.filled_trades = 0
        self.fallback_asset = None

    # -- candle bookkeeping -------------------------------------------------
    def _placeholder(self, asset: str) -> dict:
        last = self.hist[asset][-1] if self.hist[asset] else None
        price = last["close"] if last else 1.0
        return {"open": price, "high": price, "low": price, "close": price}

    def _begin_step(self, t: int) -> None:
        self.step_ts.append(t)
        self.step_index = len(self.step_ts) - 1
        for a in ASSETS:
            self.hist[a].append(self._placeholder(a))
        self.target = None

    def _record(self, asset: str, candle: dict) -> None:
        price = int(candle["close"]) / 10**12
        self.hist[asset][self.step_index] = {
            "open": int(candle["open"]) / 10**12,
            "high": int(candle["high"]) / 10**12,
            "low": int(candle["low"]) / 10**12,
            "close": price,
        }
        self.latest_close[asset] = int(candle["close"])

    # -- exact portfolio simulation -----------------------------------------
    def _total_holdings(self) -> int:
        total = self.btc
        for a in ASSETS:
            if self.qty[a] > 0 and self.latest_close[a] > 0:
                total += _value(self.qty[a], self.latest_close[a])
        return total

    def _reserved(self) -> int:
        return sum(
            spend
            for (side, _pct, _t, spend) in self.pending.values()
            if side == "buy"
        )

    def _settle_pending(self, asset: str, t: int, open_price: int) -> None:
        """Fill or reject this asset's pending order at this candle's open."""
        order = self.pending.pop(asset, None)
        if order is None:
            return
        side, _pct, t_decided, amount = order
        if t != t_decided + STEP_MS or open_price <= 0:
            return  # no candle at the next step: rejected
        if side == "buy":
            spend = amount
            bought = ((spend * FEE_NUM // FEE_DEN) * 10**12) // open_price
            if bought <= 0 or spend > self.btc:
                return
            self.btc -= spend
            self.qty[asset] += bought
            self.filled_trades += 1
        else:
            sold = min(amount, self.qty[asset])
            if sold <= 0:
                return
            proceeds = (_value(sold, open_price) * FEE_NUM) // FEE_DEN
            self.qty[asset] -= sold
            self.btc += proceeds
            self.filled_trades += 1

    # -- target weights -------------------------------------------------------
    def _compute_target(self) -> dict:
        padded = {}
        for a in ASSETS:
            rows = list(self.hist[a])
            last = rows[-1] if rows else self._placeholder(a)
            while len(rows) < TOTAL_STEPS:
                rows.append(dict(last))
            padded[a] = rows
        index = min(self.step_index, TOTAL_STEPS - 1)
        return compute_weights(padded, index)

    def _strongest_momentum(self) -> str:
        best, best_mom = ASSETS[0], None
        for a in ASSETS:
            closes = [c["close"] for c in self.hist[a][: self.step_index + 1]]
            if len(closes) < 49 or closes[-49] <= 0:
                continue
            mom = closes[-1] / closes[-49] - 1.0
            if best_mom is None or mom > best_mom:
                best, best_mom = a, mom
        return best

    # -- decision -------------------------------------------------------------
    def decide(self, line: str) -> dict:
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t = c.get("asset"), c.get("t")
        if asset not in ASSETS or type(t) is not int:
            return HOLD
        for key in ("open", "high", "low", "close"):
            v = c.get(key)
            if not (isinstance(v, str) and v.isascii() and v.isdigit() and len(v) <= 20):
                return HOLD

        if not self.step_ts or t != self.step_ts[-1]:
            self._begin_step(t)
        self._settle_pending(asset, t, int(c["open"]))
        self._record(asset, c)
        if self.target is None:
            self.target = self._compute_target()

        step = self.step_index
        if step >= TOTAL_STEPS - 1:
            return HOLD  # an order on the last step never fills

        total = self._total_holdings()
        if total <= 0:
            return HOLD
        held_value = (
            _value(self.qty[asset], self.latest_close[asset])
            if self.qty[asset] > 0
            else 0
        )
        w_cur = held_value / total
        target_w = float(self.target.get(asset, 0.0))

        # Eligibility fallback: never finish tradeless.
        if (
            self.filled_trades == 0
            and self.fallback_asset is None
            and step >= FALLBACK_STEP
            and all(self.qty[a] == 0 for a in ASSETS)
        ):
            self.fallback_asset = self._strongest_momentum()
        if self.fallback_asset == asset and self.qty[asset] == 0 and step < FALLBACK_EXIT_STEP:
            spend = (total * 20) // 100
            if spend <= self.btc - self._reserved():
                self.pending[asset] = ("buy", 20, t, spend)
                return {"action": "buy", "pct": 20}
            return HOLD
        if (
            self.fallback_asset == asset
            and self.qty[asset] > 0
            and step >= FALLBACK_EXIT_STEP
        ):
            self.pending[asset] = ("sell", 100, t, self.qty[asset])
            return {"action": "sell", "pct": 100}

        delta = target_w - w_cur
        if self.qty[asset] > 0 and (target_w <= 0.01 or delta <= -MIN_DELTA):
            if target_w <= 0.01:
                pct = 100
                amount = self.qty[asset]
            else:
                pct = max(20, min(100, round(-delta * 100)))
                amount = ((total * pct // 100) * 10**12) // self.latest_close[asset]
                amount = min(amount, self.qty[asset])
            if amount <= 0:
                return HOLD
            self.pending[asset] = ("sell", pct, t, amount)
            return {"action": "sell", "pct": pct}
        if delta >= MIN_DELTA:
            pct = max(20, min(100, round(delta * 100)))
            affordable = ((self.btc - self._reserved()) * 100) // total
            pct = min(pct, affordable)
            if pct < 20:
                return HOLD
            spend = (total * pct) // 100
            self.pending[asset] = ("buy", pct, t, spend)
            return {"action": "buy", "pct": pct}
        return HOLD


def main() -> None:
    adapter = Adapter()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(adapter.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
