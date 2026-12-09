#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python btc_donchian_backtest.py \
  --csv btc_4h_data_2018_to_2025.csv \
  --start 2020-01-01 \
  --end 2026-11-18 \
  --warmup-start 2019-08-20 \
  --capital 10000 \
  --fee 0.001 \
  --compare \
  --out results_2020_to_2026_available
open results_2020_to_2026_available
