import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import btc_donchian_backtest as model


class WilderRmaTests(unittest.TestCase):
    def test_first_value_is_initial_sma(self):
        s = pd.Series(np.arange(1.0, 16.0))
        got = model.wilder_rma(s, 14)
        self.assertTrue(np.isnan(got.iloc[12]))
        self.assertAlmostEqual(got.iloc[13], 7.5, places=12)

    def test_next_value_uses_wilder_recurrence(self):
        s = pd.Series(np.arange(1.0, 16.0))
        got = model.wilder_rma(s, 14)
        expected = (13 * 7.5 + 15.0) / 14
        self.assertAlmostEqual(got.iloc[14], expected, places=12)


class IndicatorTests(unittest.TestCase):
    def test_entry_channel_excludes_current_bar(self):
        idx = pd.date_range("2024-01-01", periods=6, freq="4h", tz="UTC")
        close = pd.Series([10, 11, 12, 30, 13, 14], index=idx)
        df = pd.DataFrame({
            "Open": close,
            "High": close + 1,
            "Low": close - 1,
            "Close": close,
        })
        p = model.Params(start="2024-01-01", end=None, ema_len=2, entry_len=3, exit_len=3, atr_len=3)
        out = model.add_indicators(df, p)
        # At bar 4 (30), the previous 3 closes are 10, 11, 12, so the entry channel is 12.
        self.assertEqual(out["entry_ch"].iloc[3], 12)

    def test_exit_channel_includes_current_bar(self):
        idx = pd.date_range("2024-01-01", periods=5, freq="4h", tz="UTC")
        close = pd.Series([10, 11, 12, 9, 13], index=idx)
        df = pd.DataFrame({
            "Open": close,
            "High": close + 1,
            "Low": close - 1,
            "Close": close,
        })
        p = model.Params(start="2024-01-01", end=None, ema_len=2, entry_len=2, exit_len=3, atr_len=2)
        out = model.add_indicators(df, p)
        self.assertEqual(out["exit_ch"].iloc[3], 9)



    def test_headerless_binance_microsecond_timestamps(self):
        import tempfile
        import csv
        from datetime import datetime, timezone

        # 2024-01-01 00:00:00 UTC in microseconds, as in the current Binance spot archive format.
        base_us = 1704067200000000
        rows = []
        for i in range(3):
            open_us = base_us + i * 4 * 60 * 60 * 1_000_000
            close = 42000.0 + i * 100
            rows.append([open_us, close, close + 20, close - 20, close + 5, 1.0, open_us + 4*60*60*1_000_000 - 1])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "binance_headerless.csv"
            with path.open("w", newline="") as f:
                writer = csv.writer(f)
                writer.writerows(rows)
            p = model.Params(
                start="2024-01-01",
                end=None,
                warmup_start="2024-01-01",
            )
            frame, quality = model.load_data(path, p)
            self.assertEqual(frame.index[0], pd.Timestamp("2024-01-01 00:00:00", tz="UTC"))
            self.assertEqual(len(frame), 3)


class DataAuditTests(unittest.TestCase):
    def test_2018_to_2026_dataset_loads_and_flags_one_test_gap(self):
        csv_path = ROOT / "btc_4h_data_2018_to_2025.csv"
        p = model.Params(
            start="2020-01-01",
            end="2026-11-18",
            warmup_start="2019-08-20",
        )
        frame, quality = model.load_data(csv_path, p)
        self.assertEqual(frame.index[0], pd.Timestamp("2019-08-20 00:00:00", tz="UTC"))
        self.assertEqual(frame.index[-1], pd.Timestamp("2026-06-15 12:00:00", tz="UTC"))
        self.assertEqual(quality["null_or_unparseable_rows_dropped"], 1)
        self.assertEqual(quality["missing_expected_bars_estimate"], 1)
        self.assertEqual(len(quality["detected_price_discontinuities_over_15pct"]), 0)

    def test_supplied_dataset_loads_and_flags_discontinuity(self):
        csv_path = ROOT / "tests" / "fixtures" / "BTCUSD_historical_data.csv"
        p = model.Params(
            start="2026-10-04T08:00:00Z",
            end="2026-11-18",
            warmup_start="2019-08-20",
        )
        frame, quality = model.load_data(csv_path, p)
        self.assertGreater(len(frame), 0)
        self.assertEqual(quality["missing_expected_bars_estimate"], 1)
        anomalies = quality["detected_price_discontinuities_over_15pct"]
        self.assertEqual(len(anomalies), 1)
        self.assertEqual(anomalies[0]["suspect_bar_open_utc"], "2026-10-07T04:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
