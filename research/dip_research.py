#!/usr/bin/env python3
"""
Проверка идеи «покупать на падении» на дневных свечах (кэш из fetch_universe.py).

Часть 1 — короткие сделки на отскок: вход после сильного падения, выход на отскоке
          или по времени. Считаем отдельно медвежий режим (BTC ниже SMA200) и бычий.
Часть 2 — набор позиции: что было после покупки BTC/ETH на заданной просадке от максимума
          и сравнение регулярных покупок «всегда» / «только ниже SMA200» / «только выше».

Вход и выход — по открытию следующего дня, издержки 0.15% на сторону.

Запуск:  python research/dip_research.py [--top-n 30]
"""

import argparse
import sys
from pathlib import Path
from typing import Dict, List

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import spot_research as R  # noqa: E402

COST = 0.0015
SPLIT = "2023-01-01"
START = "2018-07-01"


# ---------------------------------------------------------------------------
# Часть 1: сделки на отскок
# ---------------------------------------------------------------------------

def extract_trades(pos: pd.DataFrame, open_: pd.DataFrame) -> pd.DataFrame:
    """Сделки из матрицы позиций: вход по открытию дня после сигнала, выход так же."""
    rows: List[dict] = []
    idx = pos.index
    for asset in pos.columns:
        p = pos[asset].to_numpy()
        o = open_[asset].to_numpy()
        change = np.diff(np.concatenate([[0.0], p]))
        starts = np.where(change > 0)[0]
        ends = np.where(change < 0)[0]
        for s in starts:
            later = ends[ends > s]
            if not len(later) or s + 1 >= len(o) or later[0] + 1 >= len(o):
                continue  # сделка ещё открыта или нет свечи для исполнения
            e = later[0]
            entry, exit_ = o[s + 1], o[e + 1]
            if not (np.isfinite(entry) and np.isfinite(exit_)) or entry <= 0:
                continue
            rows.append({
                "asset": asset, "signal_date": idx[s], "days": e - s,
                "ret": (exit_ * (1 - COST)) / (entry * (1 + COST)) - 1,
            })
    return pd.DataFrame(rows)


def trade_stats(tr: pd.DataFrame) -> str:
    if len(tr) < 5:
        return f"{len(tr):>5}   мало сделок"
    wins, losses = tr.loc[tr.ret > 0, "ret"], tr.loc[tr.ret <= 0, "ret"]
    pf = wins.sum() / abs(losses.sum()) if len(losses) and losses.sum() != 0 else float("inf")
    return (f"{len(tr):>5}{(tr.ret > 0).mean() * 100:>7.0f}%{tr.ret.mean() * 100:>8.2f}%"
            f"{tr.ret.median() * 100:>8.2f}%{tr.ret.min() * 100:>8.1f}%{pf:>6.2f}{tr.days.mean():>6.1f}")


def dip_rules(c: pd.DataFrame) -> Dict[str, tuple]:
    """Правило -> (вход, выход, максимум дней в сделке)."""
    rsi14 = R.rsi(c, 14)
    sma20 = c.rolling(20).mean()
    lower_band = sma20 - 2 * c.rolling(20).std()
    never = pd.DataFrame(False, index=c.index, columns=c.columns)
    return {
        "RSI14<30 → RSI>50": (rsi14 < 30, rsi14 > 50, 20),
        "RSI14<20 → RSI>50": (rsi14 < 20, rsi14 > 50, 20),
        "−15% за 5 дн → 5 дн": (c / c.shift(5) - 1 < -0.15, never, 5),
        "−25% за 5 дн → 5 дн": (c / c.shift(5) - 1 < -0.25, never, 5),
        "ниже Боллинджера → SMA20": (c < lower_band, c > sma20, 20),
    }


def part_bounce(p: Dict[str, pd.DataFrame], top_n: int) -> None:
    btc = p["close"]["BTC"]
    bear = btc < btc.rolling(200).mean()
    groups = {
        "BTC+ETH": (["BTC", "ETH"], None),
        f"альты топ-{top_n}": (None, R.build_universe(p["close"], p["volume"], top_n)),
    }
    head = f"{'правило':<26}{'режим':<8}{'период':<11}{'сдел':>5}{'плюс':>8}{'средн':>9}{'медиана':>9}{'худшая':>9}{'PF':>6}{'дней':>6}"
    for gname, (names, uni) in groups.items():
        c = p["close"][names] if names else p["close"].drop(columns=["BTC", "ETH"])
        o = p["open"][c.columns]
        mask = pd.DataFrame(True, index=c.index, columns=c.columns) if uni is None else uni[c.columns]
        print(f"\n=== Отскок: {gname} ===\n{head}\n{'-' * len(head)}")
        for rname, (entry, exit_, max_hold) in dip_rules(c).items():
            pos = R.stateful(entry & mask, exit_, c.notna(), max_hold=max_hold)
            tr = extract_trades(pos, o)
            if tr.empty:
                continue
            tr = tr[tr.signal_date >= START]
            tr["bear"] = bear.reindex(tr.signal_date).to_numpy()
            for regime, sub in (("медведь", tr[tr.bear]), ("бык", tr[~tr.bear])):
                for period, part in (("2018–2022", sub[sub.signal_date < SPLIT]), ("2023–2026", sub[sub.signal_date >= SPLIT])):
                    print(f"{rname:<26}{regime:<8}{period:<11}{trade_stats(part)}")


# ---------------------------------------------------------------------------
# Часть 2: набор позиции на просадке
# ---------------------------------------------------------------------------

def part_drawdown_entries(close: pd.DataFrame) -> None:
    print("\n=== Покупка на просадке от исторического максимума ===")
    print("Первый день, когда закрытие ушло ниже уровня, в каждом цикле (новый цикл — после нового максимума).")
    head = f"{'монета':<7}{'просадка':>9}{'дата':>12}{'цена':>10}{'ещё вниз':>10}{'через 6м':>10}{'через 1г':>10}{'через 2г':>10}"
    print(head + "\n" + "-" * len(head))
    for asset in ("BTC", "ETH"):
        c = close[asset].dropna()
        dd = c / c.cummax() - 1
        cycle = (c == c.cummax()).cumsum()
        for level in (-0.5, -0.6, -0.7, -0.8):
            hits = dd[dd <= level]
            for date in hits.groupby(cycle[hits.index]).head(1).index:
                price = c[date]
                after = c[date:]
                worst = after.iloc[:730].min() / price - 1

                def fwd(days: int) -> str:
                    return f"{(after.iloc[days] / price - 1) * 100:>9.0f}%" if len(after) > days else f"{'—':>10}"

                print(f"{asset:<7}{level * 100:>8.0f}%{str(date.date()):>12}{price:>10.0f}{worst * 100:>9.0f}%{fwd(182)}{fwd(365)}{fwd(730)}")


def part_dca(close: pd.DataFrame) -> None:
    print("\n=== Регулярные покупки раз в неделю на одну и ту же сумму ===")
    print("Сколько стоит купленное на дату оценки относительно вложенного (1.00 = при своих).")
    for asset in ("BTC", "ETH"):
        c = close[asset].dropna().loc[START:]
        sma200 = close[asset].rolling(200).mean().reindex(c.index)
        weekly = pd.Series(np.arange(len(c)) % 7 == 0, index=c.index)
        dd = c / close[asset].cummax().reindex(c.index) - 1
        modes = {
            "всегда": weekly,
            "только ниже SMA200": weekly & (c < sma200),
            "только выше SMA200": weekly & (c > sma200),
            "только при просадке >50%": weekly & (dd < -0.5),
        }
        # Оцениваем на вершинах циклов и сегодня (сегодня — рынок внизу, это худшая точка).
        checkpoints = {"ноя 2021": "2021-11-10", "вершина 2025": str(c.loc["2025"].idxmax().date()), "сегодня": str(c.index[-1].date())}
        print(f"\n{asset:<28}" + "".join(f"{k:>16}" for k in checkpoints) + f"{'покупок':>10}")
        for mname, mask in modes.items():
            cells = []
            for date in checkpoints.values():
                buys = c[mask & (c.index <= date)]
                if buys.empty:
                    cells.append(f"{'—':>16}")
                    continue
                coins = (1 / (buys * (1 + COST))).sum()
                cells.append(f"{coins * c[:date].iloc[-1] / len(buys):>16.2f}")
            print(f"{mname:<28}" + "".join(cells) + f"{int(mask.sum()):>10}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top-n", type=int, default=30)
    args = ap.parse_args()
    p = R.load_panels()
    c = p["close"]
    for a in ("BTC", "ETH"):
        s = c[a].dropna()
        print(f"{a}: закрытие {s.iloc[-1]:.0f} на {s.index[-1].date()}, максимум {s.max():.0f} ({s.idxmax().date()}), просадка {(s.iloc[-1] / s.max() - 1) * 100:.0f}%")
    part_bounce(p, args.top_n)
    part_drawdown_entries(c)
    part_dca(c)
    return 0


if __name__ == "__main__":
    sys.exit(main())
