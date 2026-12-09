#!/usr/bin/env python3
"""
Download official Binance Spot BTCUSDT 4h kline archives and combine them into one CSV.

Example:
  python download_binance_4h.py --start-month 2019-08 --end-date 2026-11-18 \
      --out data/BTCUSDT_4h_2019-08_to_2026-11-18.csv

Source: https://data.binance.vision/
The downloaded CSV is headered for use by btc_donchian_backtest.py.
"""
from __future__ import annotations

import argparse
import calendar
import csv
import hashlib
import io
import re
import sys
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = "https://data.binance.vision/data/spot"
FIELDS = [
    "Open time", "Open", "High", "Low", "Close", "Volume", "Close time",
    "Quote asset volume", "Number of trades", "Taker buy base asset volume",
    "Taker buy quote asset volume", "Ignore",
]


def http_get(url: str, timeout: int = 60) -> bytes | None:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "BTC-Donchian-Research-Downloader/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise RuntimeError(f"HTTP {exc.code} while downloading {url}") from exc
    except Exception as exc:
        raise RuntimeError(f"Could not download {url}: {exc}") from exc


def verify_checksum(zip_bytes: bytes, checksum_bytes: bytes | None, filename: str) -> str:
    if not checksum_bytes:
        return "checksum file unavailable; skipped"
    text = checksum_bytes.decode("utf-8", errors="replace").strip()
    match = re.search(r"\b([0-9a-fA-F]{64})\b", text)
    if not match:
        return "checksum file format unrecognised; skipped"
    expected = match.group(1).lower()
    actual = hashlib.sha256(zip_bytes).hexdigest().lower()
    if actual != expected:
        raise RuntimeError(f"SHA-256 mismatch for {filename}: expected {expected}, got {actual}")
    return "verified"


def extract_rows(zip_bytes: bytes, source: str):
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        members = [n for n in archive.namelist() if n.lower().endswith(".csv")]
        if not members:
            raise RuntimeError(f"No CSV member found in {source}")
        member = members[0]
        with archive.open(member, "r") as stream:
            text = io.TextIOWrapper(stream, encoding="utf-8", newline="")
            reader = csv.reader(text)
            first = True
            for row in reader:
                if not row or len(row) < 5:
                    continue
                if first:
                    first = False
                    # Some archive/format revisions may carry a header; skip if so.
                    if not row[0].strip().replace(".", "", 1).isdigit():
                        continue
                yield row[:len(FIELDS)]


def month_iter(start_month: str, end_date: date):
    year, month = map(int, start_month.split("-"))
    current = date(year, month, 1)
    end_month = date(end_date.year, end_date.month, 1)
    while current <= end_month:
        yield current
        if current.month == 12:
            current = date(current.year + 1, 1, 1)
        else:
            current = date(current.year, current.month + 1, 1)


def download_month(symbol: str, interval: str, month: date, cache: Path):
    name = f"{symbol}-{interval}-{month:%Y-%m}.zip"
    url = f"{BASE}/monthly/klines/{symbol}/{interval}/{name}"
    target = cache / name
    if target.exists():
        blob = target.read_bytes()
    else:
        blob = http_get(url)
        if blob is None:
            return None, name, "monthly archive not found"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
    checksum = http_get(url + ".CHECKSUM")
    return blob, name, verify_checksum(blob, checksum, name)


def download_daily(symbol: str, interval: str, day: date, cache: Path):
    name = f"{symbol}-{interval}-{day:%Y-%m-%d}.zip"
    url = f"{BASE}/daily/klines/{symbol}/{interval}/{name}"
    target = cache / name
    if target.exists():
        blob = target.read_bytes()
    else:
        blob = http_get(url)
        if blob is None:
            return None, name, "daily archive not found"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
    checksum = http_get(url + ".CHECKSUM")
    return blob, name, verify_checksum(blob, checksum, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--interval", default="4h", choices=["4h"])
    parser.add_argument("--start-month", default="2019-08")
    parser.add_argument("--end-date", default="2026-11-18")
    parser.add_argument("--out", default="data/BTCUSDT_4h.csv")
    parser.add_argument("--cache-dir", default="data/binance_zip_cache")
    args = parser.parse_args()

    if not re.fullmatch(r"\d{4}-\d{2}", args.start_month):
        parser.error("--start-month must have YYYY-MM format")
    end_date = date.fromisoformat(args.end_date)
    cache = Path(args.cache_dir)
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)

    total_rows = 0
    archives_used = 0
    with output.open("w", newline="", encoding="utf-8") as out_file:
        writer = csv.writer(out_file)
        writer.writerow(FIELDS)

        for month in month_iter(args.start_month, end_date):
            blob, name, checksum_status = download_month(args.symbol, args.interval, month, cache)
            if blob is not None:
                rows = list(extract_rows(blob, name))
                writer.writerows(rows)
                total_rows += len(rows)
                archives_used += 1
                print(f"[monthly] {name}: {len(rows):,} rows ({checksum_status})")
                continue

            # Monthly files may not yet exist for the most recent partial month.
            first_day = month
            last_day_num = min(calendar.monthrange(month.year, month.month)[1], end_date.day) \
                if month.year == end_date.year and month.month == end_date.month \
                else calendar.monthrange(month.year, month.month)[1]
            last_day = date(month.year, month.month, last_day_num)
            day = first_day
            month_rows = 0
            missing = []
            while day <= last_day:
                daily_blob, daily_name, daily_checksum = download_daily(args.symbol, args.interval, day, cache)
                if daily_blob is None:
                    missing.append(daily_name)
                else:
                    rows = list(extract_rows(daily_blob, daily_name))
                    writer.writerows(rows)
                    month_rows += len(rows)
                    archives_used += 1
                    print(f"[daily] {daily_name}: {len(rows):,} rows ({daily_checksum})")
                day += timedelta(days=1)
            total_rows += month_rows
            if month_rows == 0:
                raise RuntimeError(
                    f"No monthly archive or daily files found for {month:%Y-%m}. "
                    f"First missing daily file: {missing[0] if missing else 'unknown'}"
                )

    if total_rows == 0:
        raise RuntimeError("No kline rows were downloaded.")
    print(f"\nSaved {total_rows:,} candles from {archives_used} archive files to {output.resolve()}")
    print("Next: run btc_donchian_backtest.py using this CSV and the strategy's test dates.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr)
        raise
