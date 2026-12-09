# Trade analysis — ATR 1% risk

## Aggregate results

| Measure | Result |
|---|---:|
| Closed trades | 241 |
| Winning trades | 99 |
| Losing trades | 142 |
| Win rate | 41.08% |
| Average winning trade | 1,010.62 USDT |
| Average losing trade | -469.14 USDT |
| Median winning trade | 593.65 USDT |
| Median losing trade | -390.42 USDT |
| Average net P&L per trade | 138.73 USDT |
| Total gross P&L | 43,894.40 USDT |
| Total entry fees | 5,208.36 USDT |
| Total exit fees | 5,252.25 USDT |
| Total fees paid | 10,460.61 USDT |
| Average holding time | 69.10 hours |
| Longest holding time | 292 hours |

## Exit reason breakdown

| Exit reason | Trades | Wins | Net P&L (USDT) | Average net P&L (USDT) |
|---|---:|---:|---:|---:|
| breaker | 4 | 0 | -1,973.73 | -493.43 |
| channel | 234 | 99 | 36,344.29 | 155.32 |
| trail | 3 | 0 | -936.77 | -312.26 |

## Largest winning trades

| Entry (UTC) | Exit (UTC) | Net P&L | Return | Holding (h) |
|---|---|---:|---:|---:|
| 2024-02-06T16:00 | 2024-02-17T12:00 | 6,124.86 USDT | 19.29% | 260 |
| 2024-02-26T16:00 | 2024-03-03T08:00 | 6,029.23 USDT | 16.34% | 136 |
| 2023-01-06T20:00 | 2023-01-18T16:00 | 4,740.94 USDT | 23.97% | 284 |
| 2023-10-19T16:00 | 2023-10-27T08:00 | 4,499.56 USDT | 18.11% | 184 |
| 2024-11-06T04:00 | 2024-11-15T00:00 | 4,057.92 USDT | 17.22% | 212 |

## Largest losing trades

| Entry (UTC) | Exit (UTC) | Net P&L | Return | Holding (h) |
|---|---|---:|---:|---:|
| 2025-03-03T00:00 | 2025-03-03T20:00 | -1,933.60 USDT | -9.37% | 20 |
| 2025-08-13T20:00 | 2025-08-14T16:00 | -1,718.10 USDT | -3.85% | 20 |
| 2025-04-02T16:00 | 2025-04-03T00:00 | -1,636.98 USDT | -5.08% | 8 |
| 2025-02-20T20:00 | 2025-02-21T20:00 | -1,590.56 USDT | -3.38% | 24 |
| 2024-06-07T12:00 | 2024-06-07T20:00 | -1,580.63 USDT | -3.60% | 8 |

## Circuit-breaker events

| Timestamp (UTC) | Event |
|---|---|
| 2020-08-29T12:00:00+00:00 | TRIP |
| 2020-09-02T20:00:00+00:00 | REARM |
| 2022-10-14T16:00:00+00:00 | TRIP |
| 2022-10-18T08:00:00+00:00 | REARM |
| 2023-08-30T00:00:00+00:00 | TRIP |
| 2023-09-14T16:00:00+00:00 | REARM |
| 2025-03-28T08:00:00+00:00 | TRIP |
| 2025-04-02T16:00:00+00:00 | REARM |

All trade P&L values are net of both entry and exit fees. Intrabar MFE/MAE columns in `trades.csv` are descriptive only; the strategy remains close-based.
