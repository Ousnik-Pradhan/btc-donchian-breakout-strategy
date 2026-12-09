#!/usr/bin/env python3
"""
BTC Donchian 20/10 + EMA200 + Wilder ATR position sizing + 15% equity breaker.

Long-only spot model. Signals and fills occur at 4h candle close.
No leverage, no pyramiding, no take-profit, no intrabar execution.

Supports Binance-style OHLC CSVs (Open time/Open/High/Low/Close) and
date-labelled OHLC exports (Date/Open/High/Low/Close).

Example:
  python btc_donchian_backtest.py --csv BTCUSD_historical_data.csv \
      --start 2026-10-04T08:00:00Z --end 2026-11-18 --compare
"""
from __future__ import annotations

import argparse
import json
import math
import re
import warnings
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

BAR = pd.Timedelta(hours=4)
EXPECTED_COLUMNS = ("Open", "High", "Low", "Close")


@dataclass(frozen=True)
class Params:
    start: str = "2020-01-01"
    end: str | None = "2026-11-18"   # inclusive UTC calendar day, based on candle open time
    warmup_start: str = "2019-08-20"
    capital: float = 10_000.0
    fee: float = 0.001
    ema_len: int = 200
    entry_len: int = 20
    exit_len: int = 10
    atr_len: int = 14
    trail: float = 0.08
    breaker_dd: float = 0.15
    risk_per_atr: float | None = 0.01
    bar_hours: int = 4


def utc_timestamp(value: str | pd.Timestamp) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        return ts.tz_localize("UTC")
    return ts.tz_convert("UTC")


def _normalise_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).strip().lower())


def load_data(csv_path: str | Path, p: Params, drop_times: list[str] | None = None) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Load OHLC data from a supported CSV layout and produce data-quality metadata."""
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"CSV not found: {path.resolve()}")

    # Some exports place a report title on line 1 and the actual header on line 2.
    with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
        first_lines = [handle.readline() for _ in range(8)]
    header_row = None
    for i, line in enumerate(first_lines):
        low = line.lower()
        if (("open" in low and "high" in low and "low" in low and "close" in low)
                and (("date" in low) or ("time" in low) or ("timestamp" in low))):
            header_row = i
            break

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=pd.errors.ParserWarning)
        if header_row is None:
            # Binance spot archive kline CSVs are commonly headerless.
            raw = pd.read_csv(path, header=None, index_col=False, engine="python")
            if raw.shape[1] < 5:
                raise ValueError("Headerless CSV has fewer than five columns; OHLC schema cannot be inferred.")
            standard_names = [
                "Open time", "Open", "High", "Low", "Close", "Volume", "Close time",
                "Quote asset volume", "Number of trades", "Taker buy base asset volume",
                "Taker buy quote asset volume", "Ignore",
            ]
            raw.columns = standard_names[:raw.shape[1]] + [
                f"extra_{i}" for i in range(max(0, raw.shape[1] - len(standard_names)))
            ]
        else:
            raw = pd.read_csv(path, skiprows=header_row, header=0, index_col=False, engine="python")

    norm_to_col = {_normalise_name(c): c for c in raw.columns}
    time_col = None
    for candidate in ("opentime", "date", "datetime", "timestamp", "time", "candleopen"):
        if candidate in norm_to_col:
            time_col = norm_to_col[candidate]
            break
    if time_col is None:
        raise ValueError(f"No recognised time column found. Columns: {list(raw.columns)}")

    ohlc_cols = {}
    for name in EXPECTED_COLUMNS:
        key = _normalise_name(name)
        if key not in norm_to_col:
            raise ValueError(f"Missing required OHLC column: {name}")
        ohlc_cols[name] = norm_to_col[key]

    time_values = raw[time_col]
    if pd.api.types.is_numeric_dtype(time_values):
        numeric_time = pd.to_numeric(time_values, errors="coerce")
        med = numeric_time.dropna().abs().median()
        # Binance Spot kline timestamps changed from milliseconds to microseconds from 2025-01-01.
        if med > 1e14:
            unit = "us"
        elif med > 1e11:
            unit = "ms"
        elif med > 1e9:
            unit = "s"
        else:
            unit = None
        if unit is None:
            raise ValueError("Numeric timestamp column is not recognisable as Unix seconds, milliseconds, or microseconds.")
        parsed_time = pd.to_datetime(numeric_time, unit=unit, utc=True, errors="coerce")
    else:
        # If a source provides no timezone, naive timestamps are interpreted as UTC.
        parsed_time = pd.to_datetime(time_values.astype(str).str.strip(), utc=True, errors="coerce")

    frame = pd.DataFrame({"Open time": parsed_time})
    for name, col in ohlc_cols.items():
        frame[name] = pd.to_numeric(raw[col], errors="coerce")

    n_input = len(frame)
    invalid_rows = int(frame.isna().any(axis=1).sum())
    frame = frame.dropna().copy()
    frame = frame.sort_values("Open time")
    duplicate_count = int(frame["Open time"].duplicated(keep="last").sum())
    frame = frame.drop_duplicates("Open time", keep="last").set_index("Open time")

    if frame.empty:
        raise ValueError("No valid OHLC rows were found in the CSV.")
    if (frame[list(EXPECTED_COLUMNS)] <= 0).any().any():
        raise ValueError("OHLC contains zero or negative prices.")
    bad_hilo = frame["High"] < frame["Low"]
    bad_openclose = (frame["High"] < frame[["Open", "Close"]].max(axis=1)) | (
        frame["Low"] > frame[["Open", "Close"]].min(axis=1)
    )
    invalid_ohlc = int((bad_hilo | bad_openclose).sum())
    if invalid_ohlc:
        raise ValueError(f"Found {invalid_ohlc} invalid OHLC candles.")

    # A close-to-next-open discontinuity can expose a misprinted candle. Flag only;
    # never auto-delete or repair it because a genuine market gap is also possible.
    next_open = frame["Open"].shift(-1)
    discontinuity_pct = (next_open / frame["Close"] - 1.0) * 100.0
    suspicious = discontinuity_pct.abs() > 15.0
    detected_discontinuities = []
    for ts, row in frame.loc[suspicious].iterrows():
        detected_discontinuities.append({
            "suspect_bar_open_utc": ts.isoformat(),
            "bar_close": float(row["Close"]),
            "next_bar_open": float(next_open.loc[ts]),
            "close_to_next_open_change_pct": float(discontinuity_pct.loc[ts]),
            "note": "Potential source anomaly; manual verification required.",
        })

    # Keep warm-up history before the start date. The end date is inclusive by candle open date.
    warmup = utc_timestamp(p.warmup_start)
    frame = frame.loc[frame.index >= warmup]
    if p.end:
        end_exclusive = utc_timestamp(p.end).normalize() + pd.Timedelta(days=1)
        frame = frame.loc[frame.index < end_exclusive]

    dropped_user_times = []
    if drop_times:
        parsed_drop_times = [utc_timestamp(x) for x in drop_times]
        for ts in parsed_drop_times:
            if ts in frame.index:
                frame = frame.drop(index=ts)
                dropped_user_times.append(ts.isoformat())

    if frame.empty:
        raise ValueError("No data remains after applying warm-up and end-date filters.")

    delta = frame.index.to_series().diff().dropna()
    expected = pd.Timedelta(hours=p.bar_hours)
    gap_rows = []
    for ts, diff in delta.items():
        if diff != expected:
            gap_rows.append({
                "previous_bar_open": (ts - diff).isoformat(),
                "next_bar_open": ts.isoformat(),
                "actual_gap_hours": diff.total_seconds() / 3600,
                "missing_expected_bars": max(int(round(diff / expected)) - 1, 0),
            })
    interval_counts = {str(k): int(v) for k, v in delta.value_counts().items()}
    quality = {
        "source_file": path.name,
        "input_rows": int(n_input),
        "valid_rows_after_null_drop": int(n_input - invalid_rows),
        "null_or_unparseable_rows_dropped": invalid_rows,
        "duplicates_dropped": duplicate_count,
        "invalid_ohlc_rows": invalid_ohlc,
        "first_bar_open_utc": frame.index[0].isoformat(),
        "last_bar_open_utc": frame.index[-1].isoformat(),
        "last_bar_close_utc": (frame.index[-1] + expected).isoformat(),
        "bars_after_date_filters": int(len(frame)),
        "interval_distribution": interval_counts,
        "nonstandard_intervals": int(sum(1 for x in delta if x != expected)),
        "missing_expected_bars_estimate": int(sum(x["missing_expected_bars"] for x in gap_rows)),
        "gaps": gap_rows,
        "detected_price_discontinuities_over_15pct": detected_discontinuities,
        "dropped_user_specified_times": dropped_user_times,
        "timezone_assumption": "Naive date/time values are interpreted as UTC; source timezone was not supplied.",
        "instrument_note": "Input filename/header says BTCUSD; it is not verified as Binance BTCUSDT spot data.",
        "bar_interval_assumption": f"{p.bar_hours} hours, inferred from the supplied series.",
    }
    return frame, quality


def wilder_rma(series: pd.Series, length: int) -> pd.Series:
    """Wilder RMA: first value is the SMA of the first `length` observations."""
    values = series.astype(float).to_numpy()
    out = np.full(len(values), np.nan, dtype=float)
    if length <= 0:
        raise ValueError("RMA length must be positive.")
    if len(values) < length:
        return pd.Series(out, index=series.index, name=series.name)
    seed_window = values[:length]
    if np.isnan(seed_window).any():
        valid = np.flatnonzero(~np.isnan(values))
        if len(valid) == 0:
            return pd.Series(out, index=series.index, name=series.name)
        first = valid[0]
        if len(values) - first < length:
            return pd.Series(out, index=series.index, name=series.name)
        seed_idx = first + length - 1
        seed = float(np.nanmean(values[first:seed_idx + 1]))
    else:
        seed_idx = length - 1
        seed = float(np.mean(seed_window))
    out[seed_idx] = seed
    for i in range(seed_idx + 1, len(values)):
        if np.isnan(values[i]):
            out[i] = out[i - 1]
        else:
            out[i] = ((length - 1) * out[i - 1] + values[i]) / length
    return pd.Series(out, index=series.index, name=series.name)


def add_indicators(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    out = df.copy()
    close = out["Close"]
    out["ema"] = close.ewm(span=p.ema_len, adjust=False).mean()
    out["entry_ch"] = close.rolling(p.entry_len, min_periods=p.entry_len).max().shift(1)
    # As specified: lowest close in the last 10 bars, including the current bar.
    out["exit_ch"] = close.rolling(p.exit_len, min_periods=p.exit_len).min()
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            out["High"] - out["Low"],
            (out["High"] - prev_close).abs(),
            (out["Low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    # First TR is High-Low because previous close is unavailable.
    out["tr"] = tr
    out["atr"] = wilder_rma(tr, p.atr_len)
    return out


def _trade_record(
    *,
    entry_time: pd.Timestamp,
    exit_time: pd.Timestamp,
    entry_price: float,
    exit_price: float,
    qty: float,
    size_frac: float,
    entry_notional: float,
    entry_fee: float,
    exit_fee: float,
    bars_held: int,
    exit_reason: str,
    is_open: bool,
    max_close: float,
    min_close: float,
    max_high: float,
    min_low: float,
) -> dict[str, Any]:
    exit_notional = qty * exit_price
    gross_pnl = exit_notional - entry_notional
    net_pnl = gross_pnl - entry_fee - exit_fee
    entry_cost = entry_notional + entry_fee
    return {
        "entry_time": entry_time,
        "exit_time": exit_time,
        "entry_price": entry_price,
        "exit_price": exit_price,
        "qty_btc": qty,
        "size_fraction_of_equity": size_frac,
        "entry_notional_usdt": entry_notional,
        "exit_notional_usdt": exit_notional,
        "entry_fee_usdt": entry_fee,
        "exit_fee_usdt": exit_fee,
        "gross_pnl_usdt": gross_pnl,
        "net_pnl_usdt": net_pnl,
        "net_return_pct": (net_pnl / entry_cost * 100.0) if entry_cost else np.nan,
        "bars_held": bars_held,
        "hours_held": bars_held * 4,
        "exit_reason": exit_reason,
        "is_open": is_open,
        "mfe_close_pct": (max_close / entry_price - 1) * 100,
        "mae_close_pct": (min_close / entry_price - 1) * 100,
        "mfe_intrabar_pct": (max_high / entry_price - 1) * 100,
        "mae_intrabar_pct": (min_low / entry_price - 1) * 100,
        "estimated_net_pnl_if_closed_now_usdt": net_pnl if is_open else np.nan,
    }


def run_backtest(df: pd.DataFrame, p: Params) -> dict[str, Any]:
    if p.risk_per_atr is not None and p.risk_per_atr <= 0:
        raise ValueError("risk_per_atr must be positive or None.")
    d_all = add_indicators(df, p)
    start = utc_timestamp(p.start)
    d = d_all.loc[d_all.index >= start].copy()
    if d.empty:
        raise ValueError(
            f"No bars at or after start={p.start}. Available data starts at {d_all.index.min()}."
        )
    d = d.dropna(subset=["ema", "entry_ch", "exit_ch", "atr"])
    if d.empty:
        raise ValueError("No bars have fully formed indicators. Supply more warm-up history.")
    if len(d) < 2:
        raise ValueError("At least two test bars are required.")

    close_times = d.index + BAR
    close = d["Close"].to_numpy(dtype=float)
    high = d["High"].to_numpy(dtype=float)
    low = d["Low"].to_numpy(dtype=float)
    ema = d["ema"].to_numpy(dtype=float)
    entry_channel = d["entry_ch"].to_numpy(dtype=float)
    exit_channel = d["exit_ch"].to_numpy(dtype=float)
    atr = d["atr"].to_numpy(dtype=float)
    n = len(d)
    breaker_threshold = 1.0 - p.breaker_dd

    cash = float(p.capital)
    qty = 0.0
    in_pos = False
    peak_equity = float(p.capital)
    paused = False
    seen_below_ema = False

    entry_time = None
    entry_price = entry_fee = entry_notional = entry_frac = 0.0
    entry_i = 0
    highest_close = lowest_close = max_high = min_low = 0.0

    trades: list[dict[str, Any]] = []
    breaker_events: list[dict[str, Any]] = []
    equity_values = np.empty(n, dtype=float)
    exposure_intervals = 0

    for i in range(n):
        c = close[i]
        held_during_interval = in_pos
        if held_during_interval:
            exposure_intervals += 1

        # Re-arm only after a close below EMA followed by a later close above EMA.
        if paused:
            if c < ema[i]:
                seen_below_ema = True
            elif seen_below_ema and c > ema[i]:
                paused = False
                seen_below_ema = False
                peak_equity = cash + qty * c
                breaker_events.append({"time": close_times[i], "event": "REARM"})

        marked_equity = cash + qty * c
        peak_equity = max(peak_equity, marked_equity)
        breaker_hit = (not paused) and (marked_equity <= breaker_threshold * peak_equity)

        if in_pos:
            highest_close = max(highest_close, c)
            lowest_close = min(lowest_close, c)
            max_high = max(max_high, high[i])
            min_low = min(min_low, low[i])

            exit_reason = None
            if breaker_hit:
                exit_reason = "breaker"
            elif c <= exit_channel[i]:
                exit_reason = "channel"
            elif c <= (1.0 - p.trail) * highest_close:
                exit_reason = "trail"

            if exit_reason:
                exit_notional = qty * c
                exit_fee = exit_notional * p.fee
                cash += exit_notional - exit_fee
                trades.append(_trade_record(
                    entry_time=entry_time,
                    exit_time=close_times[i],
                    entry_price=entry_price,
                    exit_price=c,
                    qty=qty,
                    size_frac=entry_frac,
                    entry_notional=entry_notional,
                    entry_fee=entry_fee,
                    exit_fee=exit_fee,
                    bars_held=i - entry_i,
                    exit_reason=exit_reason,
                    is_open=False,
                    max_close=highest_close,
                    min_close=lowest_close,
                    max_high=max_high,
                    min_low=min_low,
                ))
                qty = 0.0
                in_pos = False
        else:
            if (
                (not paused)
                and np.isfinite(atr[i])
                and atr[i] > 0
                and c > entry_channel[i]
                and c > ema[i]
            ):
                if p.risk_per_atr is None:
                    fraction = 1.0
                else:
                    fraction = min(1.0, p.risk_per_atr / (atr[i] / c))
                # Preserve enough cash to pay the entry fee.
                notional = min(fraction * cash, cash / (1.0 + p.fee))
                fee = notional * p.fee
                qty = notional / c
                cash -= notional + fee

                in_pos = True
                entry_time = close_times[i]
                entry_price = c
                entry_fee = fee
                entry_notional = notional
                entry_frac = fraction
                entry_i = i
                highest_close = lowest_close = c
                # Do not count the signal candle's intrabar high/low; entry occurs at its close.
                max_high = min_low = c

        end_equity = cash + qty * c
        # Detect a breaker breach caused by fees applied when exiting at this close.
        if (not paused) and (breaker_hit or end_equity <= breaker_threshold * peak_equity):
            paused = True
            seen_below_ema = False
            breaker_events.append({"time": close_times[i], "event": "TRIP"})

        equity_values[i] = end_equity

    if in_pos:
        last_close = close[-1]
        estimated_exit_fee = qty * last_close * p.fee
        trades.append(_trade_record(
            entry_time=entry_time,
            exit_time=close_times[-1],
            entry_price=entry_price,
            exit_price=last_close,
            qty=qty,
            size_frac=entry_frac,
            entry_notional=entry_notional,
            entry_fee=entry_fee,
            exit_fee=estimated_exit_fee,
            bars_held=n - 1 - entry_i,
            exit_reason="open_at_end",
            is_open=True,
            max_close=highest_close,
            min_close=lowest_close,
            max_high=max_high,
            min_low=min_low,
        ))

    equity = pd.Series(equity_values, index=close_times, name="strategy_equity")
    close_series = pd.Series(close, index=close_times, name="close")
    indicators = d.copy()
    indicators.index = close_times
    trade_frame = pd.DataFrame(trades)
    breaker_frame = pd.DataFrame(breaker_events, columns=["time", "event"])
    exposure = exposure_intervals / max(n - 1, 1)

    return {
        "equity": equity,
        "close": close_series,
        "indicators": indicators,
        "trades": trade_frame,
        "breaker_log": breaker_frame,
        "exposure": exposure,
        "open_position": bool(in_pos),
        "bars": n,
        "exposure_intervals": exposure_intervals,
    }


def make_equity_with_initial(eq: pd.Series, capital: float) -> pd.Series:
    initial_time = eq.index[0] - BAR
    return pd.concat([pd.Series([capital], index=[initial_time]), eq])


def buy_and_hold(close: pd.Series, capital: float, fee: float) -> pd.Series:
    """Buy at first close and mark at each close, reserving an exit fee for fair comparison."""
    first_price = float(close.iloc[0])
    buy_notional = capital / (1.0 + fee)
    qty = buy_notional / first_price
    return qty * close * (1.0 - fee)


def compute_stats(eq: pd.Series, capital: float, trades: pd.DataFrame | None = None,
                  exposure: float | None = None) -> dict[str, Any]:
    eq0 = make_equity_with_initial(eq, capital)
    daily = eq0.resample("1D").last().dropna()
    daily_returns = daily.pct_change().dropna()
    years = max((eq.index[-1] - eq0.index[0]).total_seconds() / (365.25 * 86400), 0.0)
    final_equity = float(eq.iloc[-1])
    total_return = final_equity / capital - 1.0
    daily_std = daily_returns.std(ddof=1)
    downside = daily_returns.clip(upper=0)
    downside_dev = math.sqrt(float((downside ** 2).mean())) if len(downside) else np.nan
    dd_4h = eq0 / eq0.cummax() - 1.0
    dd_daily = daily / daily.cummax() - 1.0

    stats: dict[str, Any] = {
        "final_equity_usdt": final_equity,
        "total_return_pct": total_return * 100.0,
        "cagr_pct": ((final_equity / capital) ** (1.0 / years) - 1.0) * 100.0 if years > 0 and final_equity > 0 else np.nan,
        "max_drawdown_4h_pct": float(dd_4h.min() * 100.0),
        "max_drawdown_daily_pct": float(dd_daily.min() * 100.0),
        "sharpe_daily_annualized": float(daily_returns.mean() / daily_std * np.sqrt(365)) if daily_std and np.isfinite(daily_std) else np.nan,
        "sortino_daily_annualized": float(daily_returns.mean() / downside_dev * np.sqrt(365)) if downside_dev and np.isfinite(downside_dev) else np.nan,
        "calmar_daily": float((((final_equity / capital) ** (1.0 / years) - 1.0) / abs(dd_daily.min()))) if years > 0 and dd_daily.min() < 0 else np.nan,
        "daily_volatility_annualized_pct": float(daily_std * np.sqrt(365) * 100.0) if np.isfinite(daily_std) else np.nan,
        "days_tested": int((eq.index[-1].normalize() - eq.index[0].normalize()).days + 1),
        "time_in_market_pct": float((exposure or 0.0) * 100.0),
        "closed_trades": 0,
        "win_rate_pct": np.nan,
        "profit_factor": np.nan,
        "expectancy_usdt": np.nan,
        "average_trade_return_pct": np.nan,
        "median_trade_return_pct": np.nan,
        "average_holding_hours": np.nan,
        "largest_win_usdt": np.nan,
        "largest_loss_usdt": np.nan,
        "entry_fees_paid_usdt": 0.0,
        "exit_fees_paid_usdt": 0.0,
        "total_fees_paid_usdt": 0.0,
    }

    if trades is not None and not trades.empty:
        closed = trades.loc[~trades["is_open"]].copy()
        stats["entry_fees_paid_usdt"] = float(trades["entry_fee_usdt"].sum())
        stats["exit_fees_paid_usdt"] = float(closed["exit_fee_usdt"].sum())
        stats["total_fees_paid_usdt"] = stats["entry_fees_paid_usdt"] + stats["exit_fees_paid_usdt"]
        stats["closed_trades"] = int(len(closed))
        if len(closed):
            wins = closed.loc[closed["net_pnl_usdt"] > 0, "net_pnl_usdt"]
            losses = closed.loc[closed["net_pnl_usdt"] <= 0, "net_pnl_usdt"]
            stats.update({
                "win_rate_pct": float((closed["net_pnl_usdt"] > 0).mean() * 100),
                "profit_factor": float(wins.sum() / abs(losses.sum())) if losses.sum() != 0 else np.inf,
                "expectancy_usdt": float(closed["net_pnl_usdt"].mean()),
                "average_trade_return_pct": float(closed["net_return_pct"].mean()),
                "median_trade_return_pct": float(closed["net_return_pct"].median()),
                "average_holding_hours": float(closed["hours_held"].mean()),
                "largest_win_usdt": float(closed["net_pnl_usdt"].max()),
                "largest_loss_usdt": float(closed["net_pnl_usdt"].min()),
            })
    if trades is not None and not trades.empty and trades["is_open"].any():
        open_trade = trades.loc[trades["is_open"]].iloc[-1]
        stats["open_trade_estimated_net_pnl_usdt"] = float(open_trade["estimated_net_pnl_if_closed_now_usdt"])
    else:
        stats["open_trade_estimated_net_pnl_usdt"] = 0.0
    return stats


def monthly_returns(eq: pd.Series, capital: float) -> pd.DataFrame:
    eq0 = make_equity_with_initial(eq, capital)
    month_end = eq0.resample("ME").last().dropna()
    ret = month_end.pct_change()
    if len(ret):
        ret.iloc[0] = month_end.iloc[0] / capital - 1.0
    return pd.DataFrame({
        "month_end": month_end.index,
        "equity_usdt": month_end.to_numpy(),
        "return_pct": (ret.to_numpy() * 100.0),
    })


def yearly_returns(eq: pd.Series, capital: float) -> pd.DataFrame:
    """Calendar-year compounded returns; the final year may be partial."""
    eq0 = make_equity_with_initial(eq, capital)
    year_end = eq0.resample("YE").last().dropna()
    rows = []
    prior_equity = float(capital)
    for timestamp, ending_equity in year_end.items():
        ending_equity = float(ending_equity)
        rows.append({
            "year": int(timestamp.year),
            "starting_equity_usdt": prior_equity,
            "ending_equity_usdt": ending_equity,
            "return_pct": (ending_equity / prior_equity - 1.0) * 100.0,
            "partial_year": timestamp.year == eq.index[-1].year and eq.index[-1].month < 12,
        })
        prior_equity = ending_equity
    return pd.DataFrame(rows)


def _safe_csv(df: pd.DataFrame, path: Path) -> None:
    out = df.copy()
    for col in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[col]):
            out[col] = out[col].map(lambda x: x.isoformat() if pd.notna(x) else "")
    out.to_csv(path, index=False)


def save_plots(results: dict[str, dict[str, Any]], benchmark: pd.Series,
               main_result: dict[str, Any], out: Path, capital: float) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    made = []

    # Equity curve
    fig, ax = plt.subplots(figsize=(12, 6.5))
    for label, result in results.items():
        ax.plot(result["equity"].index, result["equity"].values, label=label, linewidth=1.8)
    ax.plot(benchmark.index, benchmark.values, label="Buy & hold (fees included)", linewidth=1.5, linestyle="--")
    ax.set_title("BTC strategy equity curves")
    ax.set_ylabel("Equity (USDT)")
    ax.set_xlabel("UTC")
    ax.grid(True, alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(out / "equity_curves.png", dpi=180)
    plt.close(fig)
    made.append("equity_curves.png")

    # Drawdown
    fig, ax = plt.subplots(figsize=(12, 5.5))
    for label, result in results.items():
        eq0 = make_equity_with_initial(result["equity"], capital)
        dd = (eq0 / eq0.cummax() - 1.0) * 100.0
        ax.plot(dd.index, dd.values, label=label, linewidth=1.5)
    b0 = make_equity_with_initial(benchmark, capital)
    ax.plot(b0.index, (b0 / b0.cummax() - 1.0) * 100.0, label="Buy & hold", linestyle="--", linewidth=1.4)
    ax.set_title("Peak-to-trough drawdown (4-hour equity)")
    ax.set_ylabel("Drawdown (%)")
    ax.set_xlabel("UTC")
    ax.grid(True, alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(out / "drawdowns.png", dpi=180)
    plt.close(fig)
    made.append("drawdowns.png")

    # Price / EMA / trade markers for the primary model.
    ind = main_result["indicators"]
    fig, ax = plt.subplots(figsize=(13, 7))
    ax.plot(ind.index, ind["Close"], label="BTC close", linewidth=1.35)
    ax.plot(ind.index, ind["ema"], label="EMA 200", linewidth=1.15)
    t = main_result["trades"]
    if not t.empty:
        closed = t.loc[~t["is_open"]]
        opened = t.loc[t["is_open"]]
        if len(closed):
            ax.scatter(pd.to_datetime(closed["entry_time"], utc=True), closed["entry_price"],
                       marker="^", s=48, label="Entry", zorder=4)
            ax.scatter(pd.to_datetime(closed["exit_time"], utc=True), closed["exit_price"],
                       marker="v", s=48, label="Exit", zorder=4)
        if len(opened):
            ax.scatter(pd.to_datetime(opened["entry_time"], utc=True), opened["entry_price"],
                       marker="^", s=65, label="Open trade entry", zorder=4)
    ax.set_title("BTC price, EMA200 and executed trades")
    ax.set_ylabel("Price (USD quote as supplied)")
    ax.set_xlabel("UTC")
    ax.grid(True, alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(out / "price_and_trades.png", dpi=180)
    plt.close(fig)
    made.append("price_and_trades.png")

    # Monthly returns bars.
    month_df = monthly_returns(main_result["equity"], capital)
    fig, ax = plt.subplots(figsize=(10, 5.2))
    if not month_df.empty:
        labels = pd.to_datetime(month_df["month_end"]).dt.strftime("%Y-%m")
        ax.bar(labels, month_df["return_pct"])
        ax.axhline(0, linewidth=0.8)
    ax.set_title("Monthly strategy returns (partial first/last months possible)")
    ax.set_ylabel("Return (%)")
    ax.set_xlabel("Month")
    ax.grid(True, axis="y", alpha=0.25)
    fig.tight_layout()
    fig.savefig(out / "monthly_returns.png", dpi=180)
    plt.close(fig)
    made.append("monthly_returns.png")

    # Closed-trade P&L distribution.
    fig, ax = plt.subplots(figsize=(9, 5.2))
    if not t.empty and (~t["is_open"]).any():
        pnl = t.loc[~t["is_open"], "net_pnl_usdt"]
        ax.hist(pnl, bins=min(20, max(5, len(pnl))), edgecolor="black", alpha=0.8)
        ax.axvline(0, linewidth=0.9)
    else:
        ax.text(0.5, 0.5, "No closed trades in this sample", ha="center", va="center", transform=ax.transAxes)
    ax.set_title("Closed-trade net P&L distribution")
    ax.set_xlabel("Net P&L after entry and exit fees (USDT)")
    ax.set_ylabel("Number of trades")
    ax.grid(True, axis="y", alpha=0.25)
    fig.tight_layout()
    fig.savefig(out / "trade_pnl_distribution.png", dpi=180)
    plt.close(fig)
    made.append("trade_pnl_distribution.png")

    return made


def _write_report(path: Path, p: Params, quality: dict[str, Any],
                  summary: pd.DataFrame, main_label: str, main_result: dict[str, Any]) -> None:
    main_stats = summary.loc[summary["variant"] == main_label].iloc[0].to_dict()
    closed = main_result["trades"]
    closed = closed.loc[~closed["is_open"]] if not closed.empty else closed
    exit_counts = closed["exit_reason"].value_counts().to_dict() if not closed.empty else {}
    trip_count = int((main_result["breaker_log"]["event"] == "TRIP").sum()) if not main_result["breaker_log"].empty else 0
    rearm_count = int((main_result["breaker_log"]["event"] == "REARM").sum()) if not main_result["breaker_log"].empty else 0

    actual_last_close = pd.Timestamp(quality['actual_test_last_close_utc'])
    if p.end:
        requested_end_exclusive = utc_timestamp(p.end).normalize() + pd.Timedelta(days=1)
        coverage_note = (
            f"- Coverage is shorter than the requested end date ({p.end}); the last available candle closes at "
            f"{actual_last_close.isoformat()}. Results therefore cover the available portion only."
            if actual_last_close < requested_end_exclusive else
            "- Data reaches the requested end date."
        )
    else:
        coverage_note = "- No explicit end date was imposed; the backtest uses all available rows."
    warmup_start = utc_timestamp(p.warmup_start)
    test_start = utc_timestamp(p.start)
    warmup_note = (
        f"- Warm-up history begins {quality['first_bar_open_utc']}; this provides pre-test history before "
        f"{test_start.isoformat()} for indicator initialization."
    )
    test_gaps = [g for g in quality.get('gaps', [])
                 if pd.Timestamp(g['next_bar_open']) >= test_start]

    lines = [
        "# Backtest report",
        "",
        f"**Primary variant:** {main_label}",
        "",
        "## Scope and data caveats",
        "",
        f"- Source file: `{quality['source_file']}`",
        f"- Loaded bars after warm-up/date filters: {quality['bars_after_date_filters']}",
        f"- Data range: {quality['first_bar_open_utc']} to {quality['last_bar_open_utc']} (bar opens, UTC assumption)",
        f"- Missing expected bars (estimated): {quality['missing_expected_bars_estimate']}",
        f"- Missing expected bars within test window: {sum(g['missing_expected_bars'] for g in test_gaps)}",
        f"- Close-to-next-open price discontinuities above 15%: {len(quality.get('detected_price_discontinuities_over_15pct', []))}",
        f"- Manually excluded candle timestamps: `{quality.get('dropped_user_specified_times', [])}`",
        f"- Timezone: {quality['timezone_assumption']}",
        f"- Instrument: {quality['instrument_note']}",
        coverage_note,
        warmup_note,
        "- Missing candles are not synthetically filled; indicator windows therefore use the available observed bars.",
        "",
        "## Primary variant metrics",
        "",
        "| Metric | Result |",
        "|---|---:|",
    ]
    metric_labels = [
        ("total_return_pct", "Total return (%)"),
        ("cagr_pct", "CAGR (%)"),
        ("final_equity_usdt", "Final equity (USDT)"),
        ("max_drawdown_4h_pct", "Maximum drawdown, 4h (%)"),
        ("max_drawdown_daily_pct", "Maximum drawdown, daily (%)"),
        ("sharpe_daily_annualized", "Sharpe, daily returns annualized"),
        ("sortino_daily_annualized", "Sortino, daily returns annualized"),
        ("closed_trades", "Closed trades"),
        ("win_rate_pct", "Win rate (%)"),
        ("profit_factor", "Profit factor"),
        ("expectancy_usdt", "Expectancy per closed trade (USDT)"),
        ("average_trade_return_pct", "Average net trade return (%)"),
        ("average_holding_hours", "Average holding time (hours)"),
        ("time_in_market_pct", "Time in market (%)"),
        ("entry_fees_paid_usdt", "Entry fees paid (USDT)"),
        ("exit_fees_paid_usdt", "Exit fees paid (USDT)"),
        ("total_fees_paid_usdt", "Total fees paid (USDT)"),
    ]
    for key, label in metric_labels:
        val = main_stats.get(key, np.nan)
        rendered = "n/a" if pd.isna(val) else (f"{val:,.2f}" if isinstance(val, (int, float, np.number)) else str(val))
        lines.append(f"| {label} | {rendered} |")
    lines += [
        "",
        "## Exit and breaker summary",
        "",
        f"- Exit reasons: `{exit_counts}`",
        f"- Circuit-breaker trips: {trip_count}",
        f"- Circuit-breaker re-arms: {rearm_count}",
        f"- Position open at end: `{main_result['open_position']}`",
        "",
        "## Interpretation",
        "",
        "Interpret these figures as historical simulation results on the supplied OHLC dataset, not proof of a durable trading edge. The source does not identify the exchange or trading symbol in a machine-verifiable field; confirm that it is the intended BTCUSDT spot market. Coverage ends before the strategy prompt's 2026-11-18 target, so obtain the remaining candles before treating this as the full target-period test. Also verify realistic fees, spread, slippage, order execution and out-of-sample robustness before any live use.",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def run_project(args: argparse.Namespace) -> None:
    params = Params(
        start=args.start,
        end=args.end,
        warmup_start=args.warmup_start,
        capital=args.capital,
        fee=args.fee,
        risk_per_atr=None if args.full_equity else args.risk,
    )
    frame, quality = load_data(args.csv, params, args.drop_time)

    main_label = "100% equity" if params.risk_per_atr is None else f"ATR {params.risk_per_atr:.0%} risk"
    variants: dict[str, Params] = {main_label: params}
    if args.compare:
        variants = {
            "ATR 1% risk": replace(params, risk_per_atr=0.01),
            "ATR 2% risk": replace(params, risk_per_atr=0.02),
            "100% equity": replace(params, risk_per_atr=None),
        }

    results: dict[str, dict[str, Any]] = {}
    stats_rows = []
    for label, variant_params in variants.items():
        result = run_backtest(frame, variant_params)
        results[label] = result
        row = {"variant": label}
        row.update(compute_stats(result["equity"], variant_params.capital, result["trades"], result["exposure"]))
        stats_rows.append(row)

    primary = results[main_label] if (not args.compare and main_label in results) else results["ATR 1% risk"]
    report_label = main_label if not args.compare else "ATR 1% risk"
    if args.compare:
        benchmark = buy_and_hold(primary["close"], params.capital, params.fee)
        stats_rows.append({
            "variant": "Buy & hold (fees included)",
            **compute_stats(benchmark, params.capital),
        })
    else:
        benchmark = buy_and_hold(primary["close"], params.capital, params.fee)

    summary = pd.DataFrame(stats_rows)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    summary.to_csv(out / "summary_metrics.csv", index=False)
    _safe_csv(primary["trades"], out / "trades.csv")
    pd.DataFrame({"close_time_utc": primary["equity"].index, "equity_usdt": primary["equity"].values}).to_csv(
        out / "equity_4h.csv", index=False
    )
    daily_eq = make_equity_with_initial(primary["equity"], params.capital).resample("1D").last().dropna()
    pd.DataFrame({"date_utc": daily_eq.index, "equity_usdt": daily_eq.values}).to_csv(out / "daily_equity.csv", index=False)
    _safe_csv(primary["breaker_log"], out / "breaker_log.csv")
    monthly_returns(primary["equity"], params.capital).to_csv(out / "monthly_returns.csv", index=False)
    yearly_returns(primary["equity"], params.capital).to_csv(out / "yearly_returns.csv", index=False)
    anomaly_rows = quality.get("detected_price_discontinuities_over_15pct", [])
    anomaly_columns = ["suspect_bar_open_utc", "bar_close", "next_bar_open", "close_to_next_open_change_pct", "note"]
    pd.DataFrame(anomaly_rows, columns=anomaly_columns).to_csv(out / "suspected_data_anomalies.csv", index=False)
    gap_rows = quality.get("gaps", [])
    pd.DataFrame(gap_rows).to_csv(out / "timestamp_gaps.csv", index=False)
    daily_returns = daily_eq.pct_change().dropna()
    pd.DataFrame({"date_utc": daily_returns.index, "daily_return_pct": daily_returns.values * 100.0}).to_csv(
        out / "daily_returns.csv", index=False
    )
    if not primary["trades"].empty:
        closed = primary["trades"].loc[~primary["trades"]["is_open"]]
        if not closed.empty:
            (closed.groupby("exit_reason")
             .agg(trades=("net_pnl_usdt", "size"),
                  wins=("net_pnl_usdt", lambda x: int((x > 0).sum())),
                  net_pnl_usdt=("net_pnl_usdt", "sum"),
                  avg_net_pnl_usdt=("net_pnl_usdt", "mean"))
             .reset_index()
             .to_csv(out / "exit_reason_summary.csv", index=False))
    quality["requested_test_start"] = params.start
    quality["requested_test_end_inclusive"] = params.end
    quality["actual_test_first_close_utc"] = primary["equity"].index[0].isoformat()
    quality["actual_test_last_close_utc"] = primary["equity"].index[-1].isoformat()
    quality["actual_test_bars"] = primary["bars"]
    quality["atr_method"] = "Wilder RMA seeded with SMA of the first 14 true-range values"
    quality["execution"] = "Signals/fills at close; 0.1% default fee each side; no slippage"
    quality["strategy_rules"] = asdict(params)
    (out / "data_quality_report.json").write_text(json.dumps(quality, indent=2, default=str), encoding="utf-8")
    report_path = out / "backtest_report.md"
    _write_report(report_path, params, quality, summary, report_label, primary)

    plot_files = save_plots(results, benchmark, primary, out, params.capital)
    print("\nBACKTEST SUMMARY")
    with pd.option_context("display.max_columns", None, "display.width", 220):
        print(summary.to_string(index=False, float_format=lambda x: f"{x:,.3f}"))
    print("\nDATA QUALITY")
    print(f"  Rows: {quality['bars_after_date_filters']:,}")
    print(f"  Range: {quality['first_bar_open_utc']} -> {quality['last_bar_open_utc']}")
    print(f"  Non-4h intervals: {quality['nonstandard_intervals']}")
    print(f"  Missing 4h candles (estimated): {quality['missing_expected_bars_estimate']}")
    print(f"  Test bars after indicator warm-up: {primary['bars']:,}")
    print(f"  Breaker trips: {int((primary['breaker_log']['event'] == 'TRIP').sum()) if not primary['breaker_log'].empty else 0}")
    print(f"\nSaved results to: {out.resolve()}")
    print("Plots:", ", ".join(plot_files))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--csv", required=True, help="Input OHLC CSV")
    parser.add_argument("--start", default="2020-01-01", help="First test candle open time/date (UTC)")
    parser.add_argument("--end", default="2026-11-18", help="Last UTC calendar day included (candle open time)")
    parser.add_argument("--warmup-start", default="2019-08-20", help="Earliest history to load for indicator warm-up")
    parser.add_argument("--capital", type=float, default=10_000.0)
    parser.add_argument("--fee", type=float, default=0.001, help="Fee per side (0.001 = 0.1%%)")
    parser.add_argument("--risk", type=float, default=0.01, help="ATR risk target (0.01 = 1%%)")
    parser.add_argument("--full-equity", action="store_true", help="Use 100%% of available equity")
    parser.add_argument("--compare", action="store_true", help="Compare 1%% ATR, 2%% ATR, full equity and buy & hold")
    parser.add_argument("--drop-time", action="append", default=[], help="Manually exclude a candle by its open timestamp (UTC); repeat as needed")
    parser.add_argument("--out", default="results", help="Output directory")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    run_project(args)


if __name__ == "__main__":
    main()
