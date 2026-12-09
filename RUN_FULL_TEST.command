#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python download_binance_4h.py \
  --symbol BTCUSDT \
  --start-month 2019-08 \
  --end-date 2026-11-18 \
  --out data/BTCUSDT_4h_2019-08_to_2026-11-18.csv
python btc_donchian_backtest.py \
  --csv data/BTCUSDT_4h_2019-08_to_2026-11-18.csv \
  --start 2020-01-01 \
  --end 2026-11-18 \
  --warmup-start 2019-08-20 \
  --compare \
  --out results_full
open results_full
