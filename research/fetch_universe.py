#!/usr/bin/env python3
"""
Качает дневные свечи ВСЕХ спот-пар к USDT на Binance (включая неактивные,
которые биржа ещё отдаёт) в data/ohlcv_cache/1d/<BASE>.csv.

Зачем все пары, а не вотчлист из config.yaml: вотчлист — это топ-50 на август 2026,
то есть монеты, которые УЖЕ выросли. Бэктест на них завышает результат
(survivorship bias). Здесь вселенная формируется на каждую дату по объёму торгов.

Запуск:  python research/fetch_universe.py [--workers 4] [--refresh]
"""

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import ccxt
import pandas as pd

CACHE = Path(__file__).resolve().parent.parent / "data" / "ohlcv_cache" / "1d"
START_MS = 1502928000000  # 2017-08-17 — первый день торгов Binance


def fetch_symbol(exchange: ccxt.Exchange, symbol: str) -> pd.DataFrame:
    rows, since = [], START_MS
    while True:
        batch = None
        for attempt in range(4):
            try:
                batch = exchange.fetch_ohlcv(symbol, "1d", since=since, limit=1000)
                break
            except (ccxt.NetworkError, ccxt.RateLimitExceeded):
                time.sleep(2 * (attempt + 1))
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < 1000:
            break
        since = batch[-1][0] + 1
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
    df = df.drop_duplicates("ts").sort_values("ts")
    df["date"] = pd.to_datetime(df["ts"], unit="ms")
    return df[["date", "open", "high", "low", "close", "volume"]]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--refresh", action="store_true", help="перекачать даже то, что уже в кэше")
    args = ap.parse_args()

    CACHE.mkdir(parents=True, exist_ok=True)
    exchange = ccxt.binance({"enableRateLimit": True})
    markets = exchange.load_markets()
    symbols = sorted(
        s for s, m in markets.items()
        if m.get("spot") and m.get("quote") == "USDT" and ":" not in s
    )
    todo = [s for s in symbols if args.refresh or not (CACHE / f"{markets[s]['base']}.csv").exists()]
    print(f"пар USDT spot: {len(symbols)}, качать: {len(todo)}", flush=True)

    def job(sym: str):
        df = fetch_symbol(exchange, sym)
        if len(df):
            df.to_csv(CACHE / f"{markets[sym]['base']}.csv", index=False)
        return sym, len(df)

    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(job, s): s for s in todo}
        for fut in as_completed(futures):
            done += 1
            try:
                sym, n = fut.result()
            except Exception as exc:  # одна сломанная пара не должна ронять всю выгрузку
                print(f"  ! {futures[fut]}: {exc}", flush=True)
                continue
            if done % 50 == 0:
                print(f"  {done}/{len(todo)} (последняя {sym}: {n} свечей)", flush=True)
    print(f"готово: {len(list(CACHE.glob('*.csv')))} файлов в {CACHE}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
