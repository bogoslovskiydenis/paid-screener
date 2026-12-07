#!/usr/bin/env python3
"""
План только для BTC и ETH: трендовая часть + набор позиции на падении.

Трендовая часть — шесть правил (цена выше SMA 50/100/200, пробой максимума 20/50/100 дней),
каждое управляет 1/6 доли монеты.

Набор — пока цена ниже SMA200, раз в неделю докупаем равную часть (полный набор за RAMP недель).
Набранное держим весь последующий рост и продаём целиком, когда цена снова уходит под SMA200
после подтверждённого роста (была выше SMA200 не меньше CONFIRM дней подряд).

Доля депозита на набор задаётся --accum (0 = чистый тренд, 1 = только набор).

Запуск:  python research/btc_eth_plan.py
"""

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import spot_research as R  # noqa: E402

START, SPLIT = "2018-07-01", "2023-01-01"


def trend_weight(p: dict, uni: pd.DataFrame) -> pd.DataFrame:
    """Доля монеты в рынке по шести трендовым правилам, 0…1."""
    n_assets = p["close"].shape[1]
    rules = [R.strat_ma(p, uni, n) for n in (50, 100, 200)] + [R.strat_donchian(p, uni, n) for n in (20, 50, 100)]
    return sum(rules) / len(rules) * n_assets  # slot_weights уже поделил на число монет


def accumulation_weight(close: pd.DataFrame, ramp_weeks: int, confirm_days: int) -> pd.DataFrame:
    """Доля набранной позиции по монете, 0…1."""
    sma200 = close.rolling(200).mean()
    out = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    for asset in close.columns:
        c, s = close[asset].to_numpy(), sma200[asset].to_numpy()
        acc, days_above, confirmed = 0.0, 0, False
        col = np.zeros(len(c))
        for t in range(len(c)):
            if not np.isfinite(s[t]):
                continue
            if c[t] > s[t]:
                days_above += 1
                confirmed = confirmed or days_above >= confirm_days
            else:
                if confirmed:  # рост закончился — фиксируем весь набор
                    acc, confirmed = 0.0, False
                days_above = 0
                if t % 7 == 0:
                    acc = min(1.0, acc + 1.0 / ramp_weeks)
            col[t] = acc
        out[asset] = col
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--assets", default="BTC,ETH")
    ap.add_argument("--cost", type=float, default=0.15)
    args = ap.parse_args()

    names = args.assets.split(",")
    p = {k: v[names] for k, v in R.load_panels().items()}
    R.SLOTS = len(names)
    close = p["close"]
    uni = close.notna().cumsum() >= 60
    trend = trend_weight(p, uni)
    share = 1.0 / len(names)

    def report(label: str, weights: pd.DataFrame) -> None:
        sim = R.simulate(weights, p["open"], args.cost).loc[START:]
        i, o, f = R.metrics(sim.loc[:SPLIT].iloc[:-1]), R.metrics(sim.loc[SPLIT:]), R.metrics(sim)
        y = R.yearly(sim)
        print(f"{label:<30}|{i['cagr']:>6}%{i['max_dd']:>7}%{i['sharpe']:>6} |{o['cagr']:>6}%{o['max_dd']:>7}%{o['sharpe']:>6} |"
              f"{f['cagr']:>6}%{f['max_dd']:>7}%{f['turnover_y']:>6} |" + "".join(f"{y.get(str(k), 0):>7}" for k in range(2018, 2027)))

    print(f"монеты: {names}, издержки {args.cost}%/сторона")
    print(f"{'вариант':<30}|{'2018–22: год':>7}{'просад':>8}{'Шарп':>6} |{'2023–26':>7}{'просад':>8}{'Шарп':>6} |{'всё':>7}{'просад':>8}{'обор':>6} |"
          + "".join(f"{k:>7}" for k in range(2018, 2027)))
    report("держать", uni.astype(float) * share)
    report("тренд (набор 0%)", trend * share)
    for ramp in (26, 52, 104):
        acc = accumulation_weight(close, ramp, confirm_days=60)
        for a in (0.25, 0.5, 1.0):
            report(f"набор {int(a * 100)}%, за {ramp} нед", ((1 - a) * trend + a * acc) * share)
    print("\nчувствительность к сроку подтверждения роста (набор 50%, за 52 нед):")
    for confirm in (30, 60, 90, 120):
        acc = accumulation_weight(close, 52, confirm)
        report(f"  подтверждение {confirm} дн", (0.5 * trend + 0.5 * acc) * share)

    acc = accumulation_weight(close, 52, 60)
    sma200 = close.rolling(200).mean()
    print(f"\nсостояние на {close.index[-1].date()}:")
    for a in names:
        print(f"  {a}: цена {close[a].iloc[-1]:.0f}, SMA200 {sma200[a].iloc[-1]:.0f}, тренд {trend[a].iloc[-1]:.2f}, набрано {acc[a].iloc[-1]:.2f} (набор за 52 нед)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
