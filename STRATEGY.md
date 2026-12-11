# Strategy — BTC Ledger: Trade 14 Assets, Keep the Most BTC

The bot starts with 1 BTC of paper money and trades ETH, SOL and RAY
against BTC on 15-minute candles. The score is
`final BTC × (1 − worst drawdown)`, so the strategy is built first to
protect BTC and only second to grow it: it stays in BTC unless a clean,
efficient uptrend is present, and it cuts exposure mechanically as
drawdown builds.

## How it decides

`strategy.py` computes target portfolio weights
`{"BTC", "ETH", "SOL", "RAY"}` (non-negative, summing to 1) once per bar,
using only candles up to the current bar — no look-ahead:

1. **Trend filter.** An asset may be entered only while its close clears
   EMA(26) by 0.2% and EMA(12) exceeds EMA(26) by 0.2%. A Kaufman
   efficiency-ratio filter (12h ER ≥ 0.22 to enter) blocks entries in
   directionless chop, where momentum rules systematically buy highs and
   sell lows.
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

## From weights to orders (`main.py`)

`main.py` speaks the `agent-fun/btc-ledger/v1` lockstep protocol: one
JSON candle line in, one decision line out, flushed immediately. It:

- keeps candles time-aligned per asset (a missing candle is
  forward-filled with the last close for signals only; decisions are
  made only on an asset's own lines);
- computes target weights once per step against the full 288-step
  window, so the endgame ramp is timed to the real final bar;
- simulates the portfolio with the contest's exact integer accounting
  (pBTC balances, fills at the next candle's open, 0.3% fee, orders on
  a missing next candle rejected) and turns a target-weight change of
  at least ~15% of total holdings into a buy/sell of 20–100% of total
  holdings, capped by the available BTC balance;
- never orders on the last step, where an order could not fill;
- guarantees prize eligibility: if no trade has filled by step 220, it
  buys 20% of the strongest 48-bar momentum asset and closes it again
  in the endgame.

Everything is deterministic pure-standard-library Python: two runs on
the same candles produce byte-identical decisions.

## Practice-window check

Replayed on the kit's practice window (288 steps, 2026-12-01 to
2026-12-04) with an independent implementation of the contest engine:
19 filled trades, final BTC 1.0169, worst drawdown 2.19%, score
0.9947 BTC — versus 0.6209 for the kit's momentum baseline on the same
window. Practice scores do not count toward the places; this only
verifies the entry runs, trades, and respects the protocol.
