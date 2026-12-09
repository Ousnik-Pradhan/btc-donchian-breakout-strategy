#!/usr/bin/env python3
"""
Donchian 20/10 breakout + EMA200 trend filter, ATR-sized, 15% equity circuit breaker.
BTCUSDT spot, 4h candles, long only, one position, no pyramiding, no take profit.

All signals and fills happen at the CLOSE of the signal bar (no intrabar logic,
no slippage, 0.1% fee per side). Indicators use only data up to and including the
current bar, so there is no lookahead.

Usage:
    python donchian_backtest.py --csv btc_4h_data_2018_to_2025.csv
    python donchian_backtest.py --csv btc_4h_data_2018_to_2025.csv --compare
    python donchian_backtest.py --csv ... --risk 0.02          # 2% ATR risk target
    python donchian_backtest.py --csv ... --full-equity        # 100% equity, no ATR sizing
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd

BAR = pd.Timedelta(hours=4)


@dataclass(frozen=True)
class Params:
    start: str = "2020-01-01"            # first trading bar (UTC)
    end: str | None = None               # last day included (UTC); None = all data
    warmup_start: str = "2019-08-20"     # history loaded for indicator warm-up
    capital: float = 10_000.0
    fee: float = 0.001                   # per side, on traded notional
    ema_len: int = 200
    entry_len: int = 20                  # highest close of the 20 bars BEFORE current
    exit_len: int = 10                   # lowest close of last 10 bars (incl. current)
    atr_len: int = 14                    # Wilder RMA
    trail: float = 0.08                  # exit if close <= (1-trail) * highest close since entry
    breaker_dd: float = 0.15             # equity circuit breaker
    risk_per_atr: float | None = 0.01    # size = min(1, risk / (ATR/Close)); None => 100% equity


# --------------------------------------------------------------------------- data
def load_data(csv_path: str, p: Params) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    # The file ends with an unfinished candle that has no open/close time: drop it.
    df = df[df["Open time"].notna()].copy()
    df["Open time"] = pd.to_datetime(df["Open time"].astype(str).str.strip(), utc=True)
    df = df.sort_values("Open time")
    df = df[df["Open time"] >= pd.Timestamp(p.warmup_start, tz="UTC")]
    if p.end:
        df = df[df["Open time"] < pd.Timestamp(p.end, tz="UTC") + pd.Timedelta(days=1)]
    n_dupes = int(df["Open time"].duplicated().sum())
    if n_dupes:
        print(f"[data] dropped {n_dupes} duplicate timestamps")
        df = df[~df["Open time"].duplicated(keep="first")]
    df = df.set_index("Open time")[["Open", "High", "Low", "Close"]].astype(float)
    assert (df["High"] >= df["Low"]).all(), "bad candles: High < Low"
    return df


def add_indicators(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    c = df["Close"]
    out = df.copy()
    out["ema"] = c.ewm(span=p.ema_len, adjust=False).mean()
    out["entry_ch"] = c.rolling(p.entry_len).max().shift(1)   # previous bar's 20-bar high close
    out["exit_ch"] = c.rolling(p.exit_len).min()              # 10-bar low close incl. current
    prev_c = c.shift(1)
    tr = pd.concat(
        [df["High"] - df["Low"], (df["High"] - prev_c).abs(), (df["Low"] - prev_c).abs()], axis=1
    ).max(axis=1)
    out["atr"] = tr.ewm(alpha=1 / p.atr_len, adjust=False, min_periods=p.atr_len).mean()  # Wilder RMA
    return out


# --------------------------------------------------------------------------- engine
def run_backtest(df: pd.DataFrame, p: Params) -> dict:
    d = add_indicators(df, p)
    d = d[d.index >= pd.Timestamp(p.start, tz="UTC")]
    if d.empty:
        raise ValueError("no bars in the test window")

    times = d.index + BAR                       # timestamp at which each bar closes
    close = d["Close"].to_numpy()
    ema = d["ema"].to_numpy()
    ech = d["entry_ch"].to_numpy()
    xch = d["exit_ch"].to_numpy()
    atr = d["atr"].to_numpy()
    n = len(d)
    thr = 1.0 - p.breaker_dd

    cash, qty = p.capital, 0.0
    in_pos = False
    peak = p.capital
    paused, seen_below = False, False
    highest = entry_price = entry_fee = entry_frac = 0.0
    entry_i = 0
    bars_in_pos = 0

    trades: list[dict] = []
    breaker_log: list[tuple] = []
    eq_out = np.empty(n)

    for i in range(n):
        c = close[i]

        # --- re-arm logic (only bars strictly after the trip bar get here while paused)
        if paused:
            if c < ema[i]:
                seen_below = True
            elif seen_below and c > ema[i]:
                paused, seen_below = False, False
                peak = cash + qty * c            # reset peak to current equity
                breaker_log.append((times[i], "REARM"))

        equity = cash + qty * c                  # mark to market at this close
        peak = max(peak, equity)
        breaker_hit = (not paused) and equity <= thr * peak

        if in_pos:
            highest = max(highest, c)
            reason = None
            if breaker_hit:
                reason = "breaker"
            elif c <= xch[i]:
                reason = "channel"
            elif c <= (1.0 - p.trail) * highest:
                reason = "trail"
            if reason:
                proceeds = qty * c
                fee = proceeds * p.fee
                cash += proceeds - fee
                cost = qty * entry_price + entry_fee
                trades.append(dict(
                    entry_time=times[entry_i], exit_time=times[i],
                    entry_price=entry_price, exit_price=c, qty=qty, size_frac=entry_frac,
                    pnl=proceeds - fee - cost, ret_pct=(proceeds - fee - cost) / cost * 100,
                    bars_held=i - entry_i, exit_reason=reason, open=False))
                qty, in_pos = 0.0, False
        else:
            if (not paused) and c > ech[i] and c > ema[i] and not np.isnan(atr[i]):
                if p.risk_per_atr is None:
                    frac = 1.0
                else:
                    frac = min(1.0, p.risk_per_atr / (atr[i] / c))
                notional = min(frac * cash, cash / (1.0 + p.fee))   # keep notional + fee <= cash
                entry_fee = notional * p.fee
                qty = notional / c
                cash -= notional + entry_fee
                in_pos, highest, entry_price, entry_i, entry_frac = True, c, c, i, frac

        # --- breaker: trips on pre-exit MTM equity, or if exit fees pushed equity through it
        eq_end = cash + qty * c
        if (not paused) and (breaker_hit or eq_end <= thr * peak):
            paused, seen_below = True, False
            breaker_log.append((times[i], "TRIP"))

        if in_pos:
            bars_in_pos += 1
        eq_out[i] = eq_end

    open_position = in_pos
    if in_pos:  # report, but do not force-close; equity stays marked to market
        cost = qty * entry_price + entry_fee
        trades.append(dict(
            entry_time=times[entry_i], exit_time=times[-1], entry_price=entry_price,
            exit_price=close[-1], qty=qty, size_frac=entry_frac,
            pnl=qty * close[-1] - cost, ret_pct=(qty * close[-1] - cost) / cost * 100,
            bars_held=n - 1 - entry_i, exit_reason="open_at_end", open=True))

    return dict(
        equity=pd.Series(eq_out, index=d.index, name="equity"),
        close=d["Close"],
        trades=pd.DataFrame(trades),
        breaker_log=breaker_log,
        exposure=bars_in_pos / n,
        open_position=open_position,
    )


# --------------------------------------------------------------------------- metrics
def compute_stats(eq: pd.Series, capital: float, trades: pd.DataFrame | None = None,
                  exposure: float | None = None) -> dict:
    eq0 = pd.concat([pd.Series([capital], index=[eq.index[0] - BAR]), eq])
    daily = eq0.resample("1D").last().dropna()
    rets = daily.pct_change().dropna()
    years = (eq.index[-1] + BAR - eq.index[0]) / pd.Timedelta(days=365.25)
    total = eq.iloc[-1] / capital - 1
    s = dict(
        total_return=total * 100,
        cagr=((1 + total) ** (1 / years) - 1) * 100,
        max_dd_daily=(daily / daily.cummax() - 1).min() * 100,
        max_dd_4h=(eq0 / eq0.cummax() - 1).min() * 100,
        sharpe=rets.mean() / rets.std(ddof=1) * np.sqrt(365) if rets.std() > 0 else np.nan,
        final_equity=eq.iloc[-1],
    )
    if trades is not None and len(trades):
        t = trades[~trades["open"]]
        wins, losses = t.loc[t.pnl > 0, "pnl"], t.loc[t.pnl <= 0, "pnl"]
        s.update(
            trades=len(t),
            win_rate=(t.pnl > 0).mean() * 100 if len(t) else np.nan,
            profit_factor=wins.sum() / abs(losses.sum()) if losses.sum() != 0 else np.nan,
            avg_trade_pct=t.ret_pct.mean() if len(t) else np.nan,
            exposure=(exposure or 0) * 100,
        )
    return s


def buy_and_hold(close: pd.Series, capital: float) -> pd.Series:
    return capital * close / close.iloc[0]


def print_table(rows: dict[str, dict]) -> None:
    keys = [("total_return", "Total return %", "{:,.2f}"), ("cagr", "CAGR %", "{:,.2f}"),
            ("max_dd_daily", "Max DD % (daily)", "{:,.2f}"), ("max_dd_4h", "Max DD % (4h)", "{:,.2f}"),
            ("sharpe", "Sharpe (daily,365)", "{:.2f}"), ("trades", "Closed trades", "{:,.0f}"),
            ("win_rate", "Win rate %", "{:.2f}"), ("profit_factor", "Profit factor", "{:.2f}"),
            ("avg_trade_pct", "Avg trade %", "{:.2f}"), ("exposure", "Time in market %", "{:.1f}"),
            ("final_equity", "Final equity", "{:,.2f}")]
    names = list(rows)
    w = max(len(k[1]) for k in keys) + 2
    print(" " * w + "".join(f"{n:>22}" for n in names))
    for k, label, fmt in keys:
        cells = []
        for n in names:
            v = rows[n].get(k)
            cells.append("-" if v is None or (isinstance(v, float) and np.isnan(v)) else fmt.format(v))
        print(f"{label:<{w}}" + "".join(f"{c:>22}" for c in cells))


# --------------------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", default="btc_4h_data_2018_to_2025.csv")
    ap.add_argument("--start", default="2020-01-01")
    ap.add_argument("--end", default=None, help="last UTC day to include, e.g. 2026-11-18")
    ap.add_argument("--capital", type=float, default=10_000.0)
    ap.add_argument("--risk", type=float, default=0.01, help="ATR risk target (0.01 = 1%%)")
    ap.add_argument("--full-equity", action="store_true", help="100%% equity per trade, no ATR sizing")
    ap.add_argument("--compare", action="store_true", help="also run 2%% ATR, 100%% equity and buy & hold")
    ap.add_argument("--out", default="output", help="folder for trades/equity CSVs")
    a = ap.parse_args()

    p = Params(start=a.start, end=a.end, capital=a.capital,
               risk_per_atr=None if a.full_equity else a.risk)
    df = load_data(a.csv, p)
    last_bar = df.index[-1]
    print(f"[data] {len(df):,} bars  {df.index[0]}  ->  {last_bar}  (last bar closes {last_bar + BAR})")
    if a.end and last_bar + BAR < pd.Timestamp(a.end, tz="UTC") + pd.Timedelta(days=1):
        print(f"[warn] data ends before the requested end date {a.end}; testing on available data only")

    main_label = "100% equity" if a.full_equity else f"ATR {p.risk_per_atr:.0%} risk"
    res = run_backtest(df, p)
    rows = {main_label: compute_stats(res["equity"], p.capital, res["trades"], res["exposure"])}

    if a.compare:
        variants = {"ATR 1% risk": replace(p, risk_per_atr=0.01),
                    "ATR 2% risk": replace(p, risk_per_atr=0.02),
                    "100% equity": replace(p, risk_per_atr=None)}
        rows = {}
        for name, vp in variants.items():
            r = run_backtest(df, vp)
            rows[name] = compute_stats(r["equity"], p.capital, r["trades"], r["exposure"])
        rows["Buy & hold"] = compute_stats(buy_and_hold(res["close"], p.capital), p.capital)

    print()
    print_table(rows)

    trips = sum(1 for _, k in res["breaker_log"] if k == "TRIP")
    print(f"\n[{main_label}] breaker trips: {trips}   open position at end: {res['open_position']}")
    if len(res["trades"]):
        print("exit reasons:", res["trades"]["exit_reason"].value_counts().to_dict())

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    res["trades"].to_csv(out / "trades.csv", index=False)
    res["equity"].to_csv(out / "equity_4h.csv")
    pd.DataFrame(res["breaker_log"], columns=["time", "event"]).to_csv(out / "breaker_log.csv", index=False)
    print(f"saved trades.csv, equity_4h.csv, breaker_log.csv to {out.resolve()}")


if __name__ == "__main__":
    main()