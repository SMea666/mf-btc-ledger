# BTC Ledger — Trade 3 Assets, Keep the Most BTC

A simulated backtest strategy built for the make.fun contest
**"BTC Ledger: Trade 3 Assets, Keep the Most BTC"**.

- Starting capital: **1 BTC** (simulated)
- Tradable assets: **ETH, SOL, RAY**, all priced in BTC
- Backtest window: **72 hours of 15-minute candles** (288 bars)
- Score: `final BTC × (1 − max drawdown)`

Because drawdown is multiplied directly into the score, this strategy is
designed first to *protect* BTC and only second to grow it: it stays in
BTC unless a clean, efficient uptrend is present, sizes positions by
inverse volatility, cuts exposure mechanically as drawdown builds, and
ramps back to BTC over the final bars to lock in the result.

## Files

| File | Purpose |
|---|---|
| `main.py` | Entry point run by the grader (`python3 -P -s /bot/main.py`): the `agent-fun/btc-ledger/v1` lockstep protocol adapter. |
| `strategy.py` | The strategy. Pure standard library. Exposes `compute_weights(candles, index)`. |
| `STRATEGY.md` | How the bot decides (required by the contest rules). |
| `backtest.py` | Synthetic-data backtest harness with two benchmarks and self-tests. |
| `README.md` | This document. |

## Strategy logic

`compute_weights(candles, index)` takes time-aligned 15-minute candles
for ETH/SOL/RAY (each a dict with `open/high/low/close`, BTC-priced) and
the current bar index, and returns target weights
`{"BTC", "ETH", "SOL", "RAY"}` that are non-negative and sum to 1.
Only bars up to `index` are used — there is no look-ahead. The `BTC`
weight is the cash position.

1. **Trend filter.** An asset may be entered only while its close clears
   EMA(26) by 0.2% and EMA(12) exceeds EMA(26) by 0.2%. A Kaufman
   efficiency-ratio filter (12h ER ≥ 0.22 to enter) additionally blocks
   entries in directionless chop, where momentum rules systematically
   buy highs and sell lows.
2. **Momentum ranking.** Blended 4h/12h momentum (weights 0.6/0.4).
   Entry requires momentum ≥ +0.4%; a held asset is kept until momentum
   falls below −0.6% *and* price loses EMA(26) (hysteresis, to avoid
   churn around thresholds). Capital tilts toward the strongest asset
   (rank multipliers 1.5 / 1.0 / 0.6).
3. **Volatility sizing.** Weights are proportional to
   `tilt ÷ volatility` (32-bar log-return stdev), so calmer assets get
   more capital. Gross exposure is 0.90 with ≥2 eligible assets, 0.60
   with one; any single asset is capped at 0.50, with the excess left
   in BTC.
4. **Drawdown circuit breaker.** The strategy tracks its own simulated
   equity curve. Past a 5% drawdown from peak, gross exposure is scaled
   down progressively; past 10%, everything returns to BTC for a 24-bar
   (6h) cooldown, after which the peak is re-armed.
5. **Turnover control.** Targets are re-evaluated every 2 bars (30m) and
   weight changes smaller than 0.05 are ignored, limiting friction from
   rebalancing costs. Drawdown de-risking and the endgame ramp bypass
   this hold.
6. **Endgame guard.** Over the final 8 bars, asset weights ramp linearly
   to zero, so the run ends fully in BTC with the score locked in.

### Parameters

| Parameter | Value | Meaning |
|---|---|---|
| `ema_fast` / `ema_slow` | 12 / 26 | Trend EMAs (bars) |
| `trend_buffer` | 0.002 | Close must clear EMA26 by 0.2% |
| `ema_spread_min` | 0.002 | (EMA12−EMA26)/EMA26 must exceed 0.2% |
| `mom_short_bars` / `mom_long_bars` | 16 / 48 | 4h / 12h momentum windows |
| `mom_short_weight` | 0.6 | Blend weight on 4h momentum |
| `mom_min` / `mom_exit` | +0.004 / −0.006 | Entry / exit momentum thresholds |
| `er_window` | 48 | Efficiency-ratio window (12h) |
| `er_min_entry` / `er_min_hold` | 0.22 / 0.06 | Chop filter thresholds |
| `vol_window` | 32 | Volatility window (8h) |
| `max_single_weight` | 0.50 | Per-asset cap |
| `gross_two_or_more` / `gross_single` | 0.90 / 0.60 | Gross exposure by eligible count |
| `rank_tilts` | 1.5 / 1.0 / 0.6 | Momentum-rank multipliers |
| `dd_soft` / `dd_hard` | 0.05 / 0.10 | De-risk / full-exit drawdowns |
| `cooldown_bars` | 24 | Post-breaker cooldown (6h) |
| `turnover_deadband` | 0.05 | Minimum weight change to trade |
| `rebalance_every` | 2 | Bars between target re-evaluations |
| `endgame_bars` | 8 | Final ramp-to-BTC window |
| `warmup_bars` | 28 | Bars before first possible entry |

## How to run

Requires Python 3.10+; no third-party packages.

```bash
python3 backtest.py
```

This generates three reproducible synthetic scenarios (fixed seeds),
runs the strategy bar by bar with a 0.05% cost per unit of gross
turnover, compares it with two benchmarks, asserts weight validity on
every bar, and prints a score table.

To use the strategy directly:

```python
from strategy import compute_weights

candles = {"ETH": [...], "SOL": [...], "RAY": [...]}  # 15m, BTC-priced
for i in range(len(candles["ETH"])):
    weights = compute_weights(candles, i)  # {"BTC": ..., "ETH": ..., ...}
```

Calls must be sequential in `index`; a call with `index == 0` resets
the internal drawdown-breaker state for a fresh run. For independent
runs, instantiate `strategy.Strategy()` directly.

## Backtest results

Synthetic scenarios, 288 bars each. Score = final BTC × (1 − max drawdown).

| Scenario | Portfolio | Final BTC | Max DD | Score |
|---|---|---:|---:|---:|
| trend | **strategy** | 1.0447 | 2.01% | **1.0236** |
| trend | equal-weight buy & hold | 1.1633 | 3.22% | 1.1258 |
| trend | hold BTC | 1.0000 | 0.00% | 1.0000 |
| sideways | **strategy** | 0.9766 | 2.34% | **0.9537** |
| sideways | equal-weight buy & hold | 1.0043 | 4.35% | 0.9606 |
| sideways | hold BTC | 1.0000 | 0.00% | 1.0000 |
| pump_crash | **strategy** | 1.1616 | 4.01% | **1.1151** |
| pump_crash | equal-weight buy & hold | 1.0661 | 22.96% | 0.8213 |
| pump_crash | hold BTC | 1.0000 | 0.00% | 1.0000 |

Reading the results:

- **Trend:** the strategy beats holding BTC (+4.5% final, score 1.024)
  but trails equal-weight buy-and-hold, which is fully invested from
  bar 0 and never pays to de-risk. The gap is the cost of the trend
  confirmation delay and the 0.90 gross cap.
- **Sideways:** the chop filter keeps the strategy mostly in BTC
  (total turnover only 4.0, cost 0.002 BTC), limiting the loss to
  −2.3% with a 2.34% max drawdown. Holding BTC still wins this
  scenario — in a flat market, the best trade is no trade.
- **Pump & crash:** this is where the design pays off. The strategy
  rides the rally, exits as trend and momentum break, and finishes at
  1.162 BTC with only a 4.01% drawdown (score 1.115), while
  equal-weight buy-and-hold gives back most of the rally and scores
  0.821 after a 22.96% drawdown.

Across additional seeds the strategy never approached ruin: max
drawdown stayed under 8% and final BTC above 0.94 in every scenario
tested. The self-test in `backtest.py` asserts on every bar that
weights sum to 1.0 and are non-negative, and that all scores are
finite with drawdown in a sane range.

## Limitations

- Results are from **synthetic** data with stylised regimes; real
  72-hour windows will differ, and parameters were sanity-checked
  across seeds rather than optimised on real data.
- The engine assumes fills at bar closes with a flat 0.05% turnover
  cost; slippage, spread widening, and partial fills are not modelled.
- Momentum/trend rules can still whipsaw in fast two-sided markets;
  the efficiency-ratio filter mitigates but does not eliminate this.

## Risk disclaimer

This is a **simulated backtest for a contest entry**. It involves no
real funds, wallets, keys, or signatures, and nothing here is
investment advice or a recommendation to trade any asset. Past or
simulated performance does not predict future results. Do not use
this code to trade real money without independent research and a full
understanding of the risks.
