"""
BTC Ledger — synthetic backtest harness (simulation only).

Pure Python standard library. Generates three reproducible synthetic
72h / 15-minute scenarios (288 bars each) for ETH, SOL and RAY priced
in BTC, runs the strategy in strategy.py against two benchmarks, and
prints a score table.

Contest score:  final BTC * (1 - max drawdown)
Trading cost:   0.05% per unit of gross turnover
                (turnover = sum |weight change| across all legs, so a
                full BTC -> single-asset switch costs 2 * 0.05% = 0.10%).

Scenarios (fixed seeds -> fully reproducible):
  1. trend        steady uptrend, SOL strongest, ETH weakest
  2. sideways     mean-reverting chop around a flat level
  3. pump_crash   strong rally for ~40% of the window, then a sharp
                  crash, then a weak stabilisation

Benchmarks:
  - hold_btc      keep 1.0 BTC the whole time (final 1.0, score 1.0)
  - equal_weight  buy-and-hold 1/3 ETH + 1/3 SOL + 1/3 RAY from bar 0

Run:  python3 backtest.py
"""

from __future__ import annotations

import math
import random
import sys

from strategy import ASSETS, Strategy

N_BARS = 288                 # 72h of 15-minute bars
COST_RATE = 0.0005           # 0.05% per unit of gross turnover
START_BTC = 1.0

BASE_PRICES = {"ETH": 0.0300, "SOL": 0.00150, "RAY": 0.0000200}
BAR_VOL = {"ETH": 0.004, "SOL": 0.006, "RAY": 0.009}   # per-bar return stdev


# ----------------------------------------------------------------------
# Synthetic data
# ----------------------------------------------------------------------
def _make_candles(closes: list[float], rng: random.Random) -> list[dict]:
    candles = []
    prev_close = closes[0]
    for close in closes:
        open_ = prev_close
        wick = abs(rng.gauss(0.0, 0.0015))
        high = max(open_, close) * (1.0 + wick)
        low = min(open_, close) * (1.0 - wick)
        candles.append({"open": open_, "high": high, "low": low, "close": close})
        prev_close = close
    return candles


def gen_trend(seed: int = 42) -> dict[str, list[dict]]:
    """Steady uptrend; per-bar drifts differ so momentum ranking matters."""
    rng = random.Random(seed)
    drifts = {"ETH": 0.0006, "SOL": 0.0012, "RAY": 0.0003}
    out = {}
    for asset in ASSETS:
        price = BASE_PRICES[asset]
        closes = []
        for _ in range(N_BARS):
            ret = drifts[asset] + rng.gauss(0.0, BAR_VOL[asset])
            price *= math.exp(ret)
            closes.append(price)
        out[asset] = _make_candles(closes, rng)
    return out


def gen_sideways(seed: int = 7) -> dict[str, list[dict]]:
    """Mean-reverting (Ornstein-Uhlenbeck in log space) chop, no drift."""
    rng = random.Random(seed)
    out = {}
    for asset in ASSETS:
        anchor = math.log(BASE_PRICES[asset])
        x = anchor
        closes = []
        for _ in range(N_BARS):
            x += 0.06 * (anchor - x) + rng.gauss(0.0, BAR_VOL[asset])
            closes.append(math.exp(x))
        out[asset] = _make_candles(closes, rng)
    return out


def gen_pump_crash(seed: int = 99) -> dict[str, list[dict]]:
    """Rally for the first ~40% of bars, crash, then flat stabilisation."""
    rng = random.Random(seed)
    rally_end = int(N_BARS * 0.40)
    crash_end = int(N_BARS * 0.55)
    rally_drift = {"ETH": 0.0016, "SOL": 0.0022, "RAY": 0.0030}
    crash_drift = {"ETH": -0.0040, "SOL": -0.0055, "RAY": -0.0080}
    out = {}
    for asset in ASSETS:
        price = BASE_PRICES[asset]
        closes = []
        for i in range(N_BARS):
            if i < rally_end:
                drift, vol = rally_drift[asset], BAR_VOL[asset]
            elif i < crash_end:
                drift, vol = crash_drift[asset], BAR_VOL[asset] * 1.8
            else:
                drift, vol = 0.0001, BAR_VOL[asset] * 0.8
            price *= math.exp(drift + rng.gauss(0.0, vol))
            closes.append(price)
        out[asset] = _make_candles(closes, rng)
    return out


SCENARIOS = {
    "trend": gen_trend,
    "sideways": gen_sideways,
    "pump_crash": gen_pump_crash,
}


# ----------------------------------------------------------------------
# Backtest engine
# ----------------------------------------------------------------------
def max_drawdown(equity_curve: list[float]) -> float:
    peak = -math.inf
    mdd = 0.0
    for v in equity_curve:
        peak = max(peak, v)
        if peak > 0:
            mdd = max(mdd, 1.0 - v / peak)
    return mdd


def score(final_btc: float, mdd: float) -> float:
    return final_btc * (1.0 - mdd)


def run_strategy(candles: dict[str, list[dict]]) -> dict:
    """Run strategy.py bar by bar. Asserts weight validity every bar."""
    strat = Strategy()
    equity = START_BTC
    curve = [equity]
    held = {"BTC": 1.0, "ETH": 0.0, "SOL": 0.0, "RAY": 0.0}
    total_turnover = 0.0
    total_cost = 0.0

    for i in range(N_BARS):
        # 1) Apply this bar's price move to the position held overnight.
        if i > 0:
            port_ret = 0.0
            for a in ASSETS:
                prev = candles[a][i - 1]["close"]
                now = candles[a][i]["close"]
                port_ret += held[a] * (now / prev - 1.0)
            equity *= (1.0 + port_ret)

        # 2) Ask the strategy for new target weights.
        target = strat.weights(candles, i)
        w_sum = sum(target.values())
        assert abs(w_sum - 1.0) < 1e-9, f"bar {i}: weights sum to {w_sum}"
        assert all(v >= 0.0 for v in target.values()), f"bar {i}: negative weight"
        assert set(target) == {"BTC", "ETH", "SOL", "RAY"}, f"bar {i}: bad keys"

        # 3) Rebalance, charging 0.05% per unit of gross turnover.
        turnover = sum(abs(target[k] - held[k]) for k in target)
        cost = equity * turnover * COST_RATE
        equity -= cost
        total_turnover += turnover
        total_cost += cost
        held = dict(target)
        curve.append(equity)

    mdd = max_drawdown(curve)
    return {
        "final_btc": equity,
        "max_drawdown": mdd,
        "score": score(equity, mdd),
        "total_turnover": total_turnover,
        "total_cost_btc": total_cost,
        "equity_curve": curve,
    }


def run_equal_weight(candles: dict[str, list[dict]]) -> dict:
    """Buy-and-hold 1/3 each asset from bar 0 (initial cost charged)."""
    entry_cost = START_BTC * (2.0 * (1.0 / 3.0) * 3) * COST_RATE  # gross turnover 2.0
    start = START_BTC - entry_cost
    curve = [START_BTC]
    for i in range(N_BARS):
        value = start * sum(
            candles[a][i]["close"] / candles[a][0]["close"] for a in ASSETS
        ) / len(ASSETS)
        curve.append(value)
    final = curve[-1]
    mdd = max_drawdown(curve)
    return {"final_btc": final, "max_drawdown": mdd, "score": score(final, mdd)}


def run_hold_btc() -> dict:
    return {"final_btc": 1.0, "max_drawdown": 0.0, "score": 1.0}


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------
def main() -> int:
    print("BTC Ledger — synthetic backtest (simulation only, no real funds)")
    print(f"Bars per scenario: {N_BARS} x 15m = 72h | Start: {START_BTC} BTC "
          f"| Cost: {COST_RATE:.2%} per unit gross turnover")
    print("Score = final BTC x (1 - max drawdown)\n")

    header = (f"{'Scenario':<12} {'Strategy':<16} {'Final BTC':>10} "
              f"{'MaxDD':>8} {'Score':>8}")
    print(header)
    print("-" * len(header))

    all_ok = True
    for name, gen in SCENARIOS.items():
        candles = gen()
        assert all(len(candles[a]) == N_BARS for a in ASSETS)

        strat = run_strategy(candles)
        ew = run_equal_weight(candles)
        hb = run_hold_btc()

        # Self-test assertions -------------------------------------
        for label, res in (("strategy", strat), ("equal_weight", ew), ("hold_btc", hb)):
            assert math.isfinite(res["final_btc"]) and res["final_btc"] > 0, \
                f"{name}/{label}: final BTC not finite/positive"
            assert math.isfinite(res["score"]), f"{name}/{label}: score not finite"
            assert 0.0 <= res["max_drawdown"] < 1.0, \
                f"{name}/{label}: drawdown out of range {res['max_drawdown']}"
        # Strategy must not blow up: drawdown breaker should keep it
        # well inside a 25% peak-to-trough loss in these scenarios.
        assert strat["max_drawdown"] < 0.25, \
            f"{name}: strategy drawdown {strat['max_drawdown']:.2%} too large"
        assert strat["final_btc"] > 0.5, f"{name}: strategy lost >50% of capital"

        for label, res in (("strategy", strat), ("equal_weight", ew), ("hold_btc", hb)):
            print(f"{name:<12} {label:<16} {res['final_btc']:>10.4f} "
                  f"{res['max_drawdown']:>7.2%} {res['score']:>8.4f}")
        print(f"{'':<12} {'(turnover/cost)':<16} "
              f"turnover={strat['total_turnover']:.2f}  "
              f"cost={strat['total_cost_btc']:.4f} BTC")
        print("-" * len(header))

    print("\nSelf-test: PASS — weights summed to 1.0 on every bar, all scores "
          "finite, strategy drawdown < 25% and final BTC > 0.5 in every scenario.")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
