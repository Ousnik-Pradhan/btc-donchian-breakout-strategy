# Backtest report

**Primary variant:** ATR 1% risk

## Scope and data caveats

- Source file: `btc_4h_data_2018_to_2025.csv`
- Loaded bars after warm-up/date filters: 14949
- Data range: 2019-08-20T00:00:00+00:00 to 2026-06-15T12:00:00+00:00 (bar opens, UTC assumption)
- Missing expected bars (estimated): 1
- Missing expected bars within test window: 1
- Close-to-next-open price discontinuities above 15%: 0
- Manually excluded candle timestamps: `[]`
- Timezone: Naive date/time values are interpreted as UTC; source timezone was not supplied.
- Instrument: Input filename/header says BTCUSD; it is not verified as Binance BTCUSDT spot data.
- Coverage is shorter than the requested end date (2026-11-18); the last available candle closes at 2026-06-15T16:00:00+00:00. Results therefore cover the available portion only.
- Warm-up history begins 2019-08-20T00:00:00+00:00; this provides pre-test history before 2020-01-01T00:00:00+00:00 for indicator initialization.
- Missing candles are not synthetically filled; indicator windows therefore use the available observed bars.

## Primary variant metrics

| Metric | Result |
|---|---:|
| Total return (%) | 334.34 |
| CAGR (%) | 25.55 |
| Final equity (USDT) | 43,433.79 |
| Maximum drawdown, 4h (%) | -22.62 |
| Maximum drawdown, daily (%) | -21.11 |
| Sharpe, daily returns annualized | 1.18 |
| Sortino, daily returns annualized | 2.14 |
| Closed trades | 241.00 |
| Win rate (%) | 41.08 |
| Profit factor | 1.50 |
| Expectancy per closed trade (USDT) | 138.73 |
| Average net trade return (%) | 0.93 |
| Average holding time (hours) | 69.10 |
| Time in market (%) | 29.43 |
| Entry fees paid (USDT) | 5,208.36 |
| Exit fees paid (USDT) | 5,252.25 |
| Total fees paid (USDT) | 10,460.61 |

## Exit and breaker summary

- Exit reasons: `{'channel': 234, 'breaker': 4, 'trail': 3}`
- Circuit-breaker trips: 4
- Circuit-breaker re-arms: 4
- Position open at end: `False`

## Interpretation

Interpret these figures as historical simulation results on the supplied OHLC dataset, not proof of a durable trading edge. The source does not identify the exchange or trading symbol in a machine-verifiable field; confirm that it is the intended BTCUSDT spot market. Coverage ends before the strategy prompt's 2026-11-18 target, so obtain the remaining candles before treating this as the full target-period test. Also verify realistic fees, spread, slippage, order execution and out-of-sample robustness before any live use.
