"""
BTC Ledger — simulated strategy for make.fun contest
"BTC Ledger: Trade 3 Assets, Keep the Most BTC"

Simulation only. No real funds, wallets, or signing involved.
Pure Python standard library.

Core API:
    compute_weights(candles, index) -> dict[str, float]

    candles: dict[str, list[dict]] mapping "ETH"/"SOL"/"RAY" to a
             time-aligned list of 15-minute candles, each a dict with
             at least {"open", "high", "low", "close"} priced in BTC.
    index:   current bar index (0-based, inclusive). Only candles[:index+1]
             are used — no look-ahead.
    returns: target weights {"BTC", "ETH", "SOL", "RAY"}, non-negative,
             summing to 1.0. "BTC" is the cash (numeraire) position.

Strategy summary
----------------
1. Trend filter      — an asset is eligible only while its close clears
                       its EMA(26) by 0.2% and EMA(12) exceeds EMA(26)
                       by 0.2%. A Kaufman efficiency-ratio chop filter
                       (12h ER >= 0.22 to enter) keeps the strategy out
                       of directionless sideways markets, where momentum
                       entries systematically buy highs and sell lows.
2. Momentum ranking  — blended 4h (16 bars) / 12h (48 bars) momentum;
                       entry requires >= +0.4%, while a held asset is
                       kept until momentum falls below -0.6% and price
                       loses EMA(26) (hysteresis). Capital tilts toward
                       the strongest momentum.
3. Volatility sizing — inverse-volatility weighting (32-bar return stdev),
                       single-asset cap 0.50.
4. Drawdown breaker  — portfolio equity is tracked internally; beyond a
                       5% drawdown from peak, gross exposure is scaled down
                       progressively; beyond 10% everything returns to BTC
                       and a 24-bar (6h) cooldown starts.
5. Turnover control  — targets are re-evaluated every 2 bars (30m) and
                       weight changes below a 0.05 deadband are ignored,
                       reducing friction from rebalancing costs.
6. Endgame guard     — over the final 8 bars, asset weights ramp linearly
                       to zero, locking the score in BTC.

Score being optimised (contest): final BTC * (1 - max drawdown).
The drawdown breaker and endgame guard exist because drawdown is
multiplied directly into the score, not merely a risk preference.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

ASSETS: tuple[str, ...] = ("ETH", "SOL", "RAY")
ALL_KEYS: tuple[str, ...] = ("BTC",) + ASSETS


@dataclass(frozen=True)
class Params:
    ema_fast: int = 12
    ema_slow: int = 26
    trend_buffer: float = 0.002      # close must clear EMA26 by 0.2% (anti-whipsaw)
    mom_short_bars: int = 16        # 4h  of 15m bars
    mom_long_bars: int = 48         # 12h of 15m bars
    mom_short_weight: float = 0.6
    mom_min: float = 0.004           # require >=0.4% blended momentum to enter
    mom_exit: float = -0.006         # held assets exit only below -0.6% (hysteresis)
    er_window: int = 48              # Kaufman efficiency-ratio window (12h)
    er_min_entry: float = 0.22       # chop filter: require directional efficiency
    er_min_hold: float = 0.06
    ema_spread_min: float = 0.002    # (EMA12-EMA26)/EMA26 must exceed 0.2%
    vol_window: int = 32            # 8h of 15m bars
    max_single_weight: float = 0.50
    gross_two_or_more: float = 0.90  # gross exposure with >=2 eligible assets
    gross_single: float = 0.60       # gross exposure with exactly 1 eligible
    rank_tilts: tuple[float, ...] = (1.5, 1.0, 0.6)
    dd_soft: float = 0.05            # start de-risking
    dd_hard: float = 0.10            # full exit to BTC + cooldown
    cooldown_bars: int = 24          # 6h
    turnover_deadband: float = 0.05  # ignore smaller weight changes
    rebalance_every: int = 2         # only re-evaluate targets every 2 bars (30m)
    endgame_bars: int = 8            # final ramp-down window
    warmup_bars: int = 28            # EMA26 seeded; momentum windows adapt early


PARAMS = Params()


def _closes(candles: dict[str, list[dict]], asset: str, index: int) -> list[float]:
    return [float(c["close"]) for c in candles[asset][: index + 1]]


def _ema(values: list[float], period: int) -> float:
    """Exponential moving average of the full series, last value."""
    if not values:
        return 0.0
    k = 2.0 / (period + 1.0)
    ema = values[0]
    for v in values[1:]:
        ema = v * k + ema * (1.0 - k)
    return ema


def _volatility(closes: list[float], window: int) -> float:
    """Stdev of log returns over the trailing `window` bars."""
    if len(closes) < 3:
        return 0.0
    tail = closes[-(window + 1):]
    rets = [
        math.log(tail[i] / tail[i - 1])
        for i in range(1, len(tail))
        if tail[i - 1] > 0 and tail[i] > 0
    ]
    if len(rets) < 2:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var)


def _efficiency_ratio(closes: list[float], window: int) -> float:
    """Kaufman efficiency ratio: net move / total path length over `window`.

    Near 1 in a clean trend, near 0 in directionless chop. Used as a
    chop filter so momentum entries are skipped in sideways markets,
    where trend-following systematically buys highs and sells lows.
    """
    if len(closes) < 10:
        return 0.0
    tail = closes[-(min(window, len(closes) - 1) + 1):]
    net = abs(tail[-1] - tail[0])
    path = sum(abs(tail[i] - tail[i - 1]) for i in range(1, len(tail)))
    return net / path if path > 0 else 0.0


def _all_btc() -> dict[str, float]:
    return {"BTC": 1.0, "ETH": 0.0, "SOL": 0.0, "RAY": 0.0}


def _normalise(weights: dict[str, float]) -> dict[str, float]:
    """Clip negatives, then scale so weights sum to exactly 1.0."""
    clipped = {k: max(0.0, float(weights.get(k, 0.0))) for k in ALL_KEYS}
    total = sum(clipped.values())
    if total <= 0:
        return _all_btc()
    out = {k: v / total for k, v in clipped.items()}
    # Fix floating-point drift on the BTC leg so the sum is 1.0.
    out["BTC"] += 1.0 - sum(out.values())
    if out["BTC"] < 0:  # pragma: no cover - defensive
        out["BTC"] = 0.0
        s = sum(out.values())
        out = {k: v / s for k, v in out.items()}
    return out


@dataclass
class Strategy:
    """Stateful strategy: tracks simulated equity for the drawdown breaker.

    Call `weights(candles, index)` once per bar, in increasing index order.
    Calling with index == 0 resets all state, so a fresh backtest can
    reuse the same instance.
    """

    params: Params = PARAMS
    equity: float = 1.0
    peak: float = 1.0
    last_index: int = -1
    last_prices: dict[str, float] = field(default_factory=dict)
    prev_weights: dict[str, float] = field(default_factory=_all_btc)
    cooldown_until: int = -1

    def reset(self) -> None:
        self.equity = 1.0
        self.peak = 1.0
        self.last_index = -1
        self.last_prices = {}
        self.prev_weights = _all_btc()
        self.cooldown_until = -1

    # -- internal equity tracking (gross of trading costs; the backtest
    #    engine accounts for costs separately) --------------------------
    def _update_equity(self, candles: dict[str, list[dict]], index: int) -> None:
        prices = {a: float(candles[a][index]["close"]) for a in ASSETS}
        if self.last_index >= 0 and self.last_prices:
            port_ret = 0.0
            for a in ASSETS:
                prev = self.last_prices.get(a, 0.0)
                if prev > 0:
                    port_ret += self.prev_weights.get(a, 0.0) * (prices[a] / prev - 1.0)
            self.equity *= (1.0 + port_ret)
            if self.equity <= 0:  # defensive; cannot happen with capped weights
                self.equity = 1e-12
        self.peak = max(self.peak, self.equity)
        self.last_prices = prices
        self.last_index = index

    def drawdown(self) -> float:
        if self.peak <= 0:
            return 0.0
        return max(0.0, 1.0 - self.equity / self.peak)

    # -- main entry point ----------------------------------------------
    def weights(self, candles: dict[str, list[dict]], index: int) -> dict[str, float]:
        p = self.params
        n = len(candles[ASSETS[0]])
        if index == 0 or index < self.last_index:
            self.reset()
        index = max(0, min(index, n - 1))

        self._update_equity(candles, index)

        # Warmup: not enough history for EMA26 + 12h momentum.
        if index < p.warmup_bars:
            self.prev_weights = _all_btc()
            return dict(self.prev_weights)

        # --- Drawdown circuit breaker --------------------------------
        dd = self.drawdown()
        if dd >= p.dd_hard and index > self.cooldown_until:
            self.cooldown_until = index + p.cooldown_bars
        if index <= self.cooldown_until:
            if index == self.cooldown_until:
                # Re-arm: reset the peak so re-entry is judged from here.
                self.peak = self.equity
            self.prev_weights = _all_btc()
            return dict(self.prev_weights)

        dd_scale = 1.0
        if dd > p.dd_soft:
            frac = (dd - p.dd_soft) / max(1e-9, (p.dd_hard - p.dd_soft))
            dd_scale = max(0.15, 1.0 - 0.85 * min(1.0, frac))

        # --- Rebalance cadence: hold targets between hourly checks ---
        # (drawdown de-risking and the endgame ramp bypass this hold)
        remaining_pre = (n - 1) - index
        if (
            index % p.rebalance_every != 0
            and dd <= p.dd_soft
            and remaining_pre >= p.endgame_bars
        ):
            return dict(self.prev_weights)

        # --- Per-asset signals ---------------------------------------
        signals: dict[str, dict[str, float]] = {}
        for asset in ASSETS:
            closes = _closes(candles, asset, index)
            price = closes[-1]
            ema_fast = _ema(closes, p.ema_fast)
            ema_slow = _ema(closes, p.ema_slow)
            spread = (ema_fast - ema_slow) / ema_slow if ema_slow > 0 else 0.0
            trend_ok = (
                price > ema_slow * (1.0 + p.trend_buffer)
                and spread > p.ema_spread_min
            )

            lb_short = min(p.mom_short_bars, len(closes) - 1)
            lb_long = min(p.mom_long_bars, len(closes) - 1)
            mom_short = price / closes[-1 - lb_short] - 1.0
            mom_long = price / closes[-1 - lb_long] - 1.0
            momentum = (
                p.mom_short_weight * mom_short
                + (1.0 - p.mom_short_weight) * mom_long
            )
            vol = _volatility(closes, p.vol_window)
            er = _efficiency_ratio(closes, p.er_window)
            signals[asset] = {
                "trend_ok": 1.0 if trend_ok else 0.0,
                # Hold-trend is looser (no buffer/spread) so positions
                # survive ordinary pullbacks inside an uptrend.
                "trend_hold": 1.0 if price > ema_slow else 0.0,
                "momentum": momentum,
                "vol": vol,
                "er": er,
            }

        # Entry requires a strong signal; an already-held asset is kept
        # on a weaker one (hysteresis) to avoid churn around thresholds.
        eligible = []
        for a in ASSETS:
            s = signals[a]
            held_now = self.prev_weights.get(a, 0.0) > 0.01
            if held_now:
                if (
                    s["trend_hold"] > 0
                    and s["momentum"] > p.mom_exit
                    and s["er"] > p.er_min_hold
                ):
                    eligible.append(a)
            else:
                if (
                    s["trend_ok"] > 0
                    and s["momentum"] > p.mom_min
                    and s["er"] > p.er_min_entry
                ):
                    eligible.append(a)
        if not eligible:
            target = _all_btc()
        else:
            ranked = sorted(eligible, key=lambda a: signals[a]["momentum"], reverse=True)
            gross = p.gross_two_or_more if len(ranked) >= 2 else p.gross_single
            gross *= dd_scale

            raw: dict[str, float] = {}
            for rank, asset in enumerate(ranked):
                tilt = p.rank_tilts[min(rank, len(p.rank_tilts) - 1)]
                vol = max(signals[asset]["vol"], 1e-6)
                raw[asset] = tilt / vol
            raw_sum = sum(raw.values())
            target = _all_btc()
            for asset, r in raw.items():
                target[asset] = min(p.max_single_weight, gross * r / raw_sum)
            # Any capped excess stays in BTC.
            target["BTC"] = 1.0 - sum(target[a] for a in ASSETS)

        # --- Endgame guard: ramp to BTC over the final bars ----------
        remaining = (n - 1) - index
        if remaining < p.endgame_bars:
            scale = remaining / p.endgame_bars  # 0 on the final bar
            for a in ASSETS:
                target[a] *= scale
            target["BTC"] = 1.0 - sum(target[a] for a in ASSETS)

        target = _normalise(target)

        # --- Turnover control ----------------------------------------
        in_endgame = remaining < p.endgame_bars
        max_change = max(abs(target[k] - self.prev_weights.get(k, 0.0)) for k in ALL_KEYS)
        if (
            not in_endgame
            and dd <= p.dd_soft
            and max_change < p.turnover_deadband
            and self.last_index > 0
        ):
            return dict(self.prev_weights)

        self.prev_weights = target
        return dict(target)


_DEFAULT = Strategy()


def compute_weights(
    candles: dict[str, list[dict]], index: int
) -> dict[str, float]:
    """Target portfolio weights at bar `index` (see module docstring).

    Stateful across sequential calls (drawdown breaker); a call with
    index == 0 starts a fresh run. Weights are non-negative and sum to 1.
    """
    return _DEFAULT.weights(candles, index)
