#!/usr/bin/env python3
"""
Поиск спот-стратегии (только лонг, без плеча) на дневных свечах Binance.

Принципы, чтобы не обмануть самих себя:
  * Вселенная на каждую дату — топ-N пар по обороту за 30 дней среди ВСЕХ USDT-пар
    (а не сегодняшний топ-50, который уже отобран выжившими).
  * Решение по закрытию дня t, исполнение по открытию дня t+1. Внутридневных стопов нет.
  * Комиссия 0.1% + проскальзывание 0.05% на сторону с каждого изменения позиции.
  * Сетка параметров маленькая и задана заранее. Отбор — только по периоду IS,
    период OOS смотрим один раз как проверку.

Запуск:
  python research/fetch_universe.py        # один раз, кэш свечей
  python research/spot_research.py
  python research/spot_research.py --top-n 15 --cost 0.3   # проверка устойчивости
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Callable, Dict, List

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "ohlcv_cache" / "1d"
OUT = ROOT / "data" / "research_spot.json"

# Не торгуем: стейблы, фиат, обёртки, золото. Плечевые токены режутся по суффиксу.
EXCLUDE = {
    "USDC", "BUSD", "TUSD", "USDP", "PAX", "DAI", "FDUSD", "USDS", "USDSB", "SUSD", "UST", "USTC",
    "USD1", "PYUSD", "XUSD", "BFUSD", "USDE", "EUR", "EURI", "AEUR", "GBP", "AUD", "BKRW", "VAI",
    "WBTC", "WBETH", "BETH", "BNSOL", "PAXG", "XAUT", "U", "RLUSD", "EURC", "USDQ", "FRAX",
}
LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

SLOTS = 10  # позиция не больше 1/SLOTS депозита


# ---------------------------------------------------------------------------
# Данные
# ---------------------------------------------------------------------------

def load_panels() -> Dict[str, pd.DataFrame]:
    frames = {}
    for path in sorted(CACHE.glob("*.csv")):
        base = path.stem
        if base in EXCLUDE or (base.endswith(LEVERAGED_SUFFIXES) and base not in {"JUP", "SUPER"}):
            continue
        df = pd.read_csv(path, parse_dates=["date"]).set_index("date")
        if len(df) >= 60:
            frames[base] = df
    if not frames:
        sys.exit(f"нет данных в {CACHE} — сначала запусти research/fetch_universe.py")
    today = pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
    panels = {}
    for col in ("open", "high", "low", "close", "volume"):
        panel = pd.DataFrame({a: f[col] for a, f in frames.items()}).sort_index()
        panels[col] = panel[panel.index < today]  # сегодняшняя свеча ещё формируется
    return panels


def build_universe(close: pd.DataFrame, volume: pd.DataFrame, top_n: int) -> pd.DataFrame:
    """True, если монета на дату входит в топ-N по медианному обороту за 30 дней."""
    turnover = (close * volume).rolling(30, min_periods=30).median()
    seasoned = close.notna().cumsum() >= 60
    turnover = turnover.where(seasoned)
    # Стейблы, которых нет в EXCLUDE, ловим по почти нулевой волатильности.
    vol = close.pct_change(fill_method=None).rolling(30, min_periods=20).std()
    turnover = turnover.where(vol > 0.004)
    return turnover.rank(axis=1, ascending=False) <= top_n


def rsi(close: pd.DataFrame, period: int) -> pd.DataFrame:
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    return 100 - 100 / (1 + up / down.replace(0, np.nan))


# ---------------------------------------------------------------------------
# Стратегии: возвращают целевые веса (дата × монета) на закрытие дня
# ---------------------------------------------------------------------------

def slot_weights(pos: pd.DataFrame) -> pd.DataFrame:
    n = pos.sum(axis=1)
    return pos.div(np.maximum(n, SLOTS), axis=0)


def stateful(entry: pd.DataFrame, exit_: pd.DataFrame, alive: pd.DataFrame, max_hold: int = 0) -> pd.DataFrame:
    """Позиция открывается по entry и держится до exit (или max_hold дней)."""
    e, x, a = entry.to_numpy(), exit_.to_numpy(), alive.to_numpy()
    pos = np.zeros(e.shape, dtype=float)
    cur = np.zeros(e.shape[1], dtype=bool)
    held = np.zeros(e.shape[1], dtype=int)
    for t in range(e.shape[0]):
        held = np.where(cur, held + 1, 0)
        close_it = x[t] | ~a[t]
        if max_hold:
            close_it |= held >= max_hold
        cur = np.where(close_it, False, cur | e[t])
        pos[t] = cur
    return pd.DataFrame(pos, index=entry.index, columns=entry.columns)


def strat_donchian(p, uni, n: int) -> pd.DataFrame:
    c = p["close"]
    entry = (c > c.shift(1).rolling(n).max()) & uni
    exit_ = c < c.shift(1).rolling(n // 2).min()
    return slot_weights(stateful(entry, exit_, c.notna()))


def strat_ma(p, uni, n: int) -> pd.DataFrame:
    c = p["close"]
    return slot_weights(((c > c.rolling(n).mean()) & uni).astype(float))


def strat_xsmom(p, uni, lookback: int, k: int = 5) -> pd.DataFrame:
    """Раз в неделю берём k сильнейших за lookback дней (только с плюсовой доходностью)."""
    c = p["close"]
    score = (c / c.shift(lookback) - 1).where(uni)
    score = score.where(score > 0)
    picks = (score.rank(axis=1, ascending=False) <= k).astype(float) / k
    rebalance = pd.Series(np.arange(len(c)) % 7 == 0, index=c.index)
    return picks.where(rebalance, axis=0).ffill().fillna(0.0)


def strat_rsi2(p, uni, threshold: int) -> pd.DataFrame:
    """Покупка провала в аптренде: цена выше SMA200, RSI(2) ниже порога; выход выше SMA5 или через 10 дней."""
    c = p["close"]
    entry = (c > c.rolling(200).mean()) & (rsi(c, 2) < threshold) & uni
    exit_ = c > c.rolling(5).mean()
    return slot_weights(stateful(entry, exit_, c.notna(), max_hold=10))


def strat_btc_hold(p, uni) -> pd.DataFrame:
    w = pd.DataFrame(0.0, index=p["close"].index, columns=p["close"].columns)
    w["BTC"] = 1.0
    return w


def strat_ew_hold(p, uni) -> pd.DataFrame:
    return uni.astype(float).div(uni.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)


def with_regime(weights: pd.DataFrame, btc: pd.Series) -> pd.DataFrame:
    """Всё в кэш, пока BTC ниже своей SMA200."""
    return weights.mul((btc > btc.rolling(200).mean()).astype(float), axis=0)


# ---------------------------------------------------------------------------
# Симуляция и метрики
# ---------------------------------------------------------------------------

def simulate(weights: pd.DataFrame, open_: pd.DataFrame, cost_pct: float) -> pd.DataFrame:
    """Вес, решённый на закрытии t, исполняется на открытии t+1 и держится до открытия t+2."""
    ret_oo = (open_.shift(-1) / open_ - 1).fillna(0.0)
    held = weights.shift(1).fillna(0.0)
    gross = (held * ret_oo).sum(axis=1)
    turnover = (held - held.shift(1).fillna(0.0)).abs().sum(axis=1)
    return pd.DataFrame({
        "ret": gross - turnover * cost_pct / 100,
        "turnover": turnover,
        "exposure": held.sum(axis=1),
    })


def metrics(sim: pd.DataFrame) -> Dict[str, float]:
    r = sim["ret"]
    if len(r) < 30:
        return {}
    equity = (1 + r).cumprod()
    years = len(r) / 365
    cagr = equity.iloc[-1] ** (1 / years) - 1
    max_dd = (equity / equity.cummax() - 1).min()
    sharpe = r.mean() / r.std() * np.sqrt(365) if r.std() > 0 else 0.0
    return {
        "cagr": round(float(cagr) * 100, 1),
        "max_dd": round(float(max_dd) * 100, 1),
        "sharpe": round(float(sharpe), 2),
        "calmar": round(float(cagr / abs(max_dd)), 2) if max_dd < 0 else 0.0,
        "exposure": round(float(sim["exposure"].mean()) * 100, 0),
        "turnover_y": round(float(sim["turnover"].sum() / years), 1),
    }


def yearly(sim: pd.DataFrame) -> Dict[str, float]:
    by_year = (1 + sim["ret"]).groupby(sim.index.year).prod() - 1
    return {str(y): round(float(v) * 100, 1) for y, v in by_year.items()}


# ---------------------------------------------------------------------------

def strategy_grid() -> Dict[str, Callable]:
    grid: Dict[str, Callable] = {
        "BTC_HOLD": strat_btc_hold,
        "EW_HOLD": strat_ew_hold,
    }
    for n in (20, 50, 100):
        grid[f"DONCH_{n}"] = lambda p, u, n=n: strat_donchian(p, u, n)
    for n in (50, 100, 200):
        grid[f"MA_{n}"] = lambda p, u, n=n: strat_ma(p, u, n)
    for lb in (14, 30, 90):
        grid[f"XSMOM_{lb}"] = lambda p, u, lb=lb: strat_xsmom(p, u, lb)
    for th in (5, 10, 20):
        grid[f"RSI2_{th}"] = lambda p, u, th=th: strat_rsi2(p, u, th)
    return grid


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top-n", type=int, default=30, help="размер вселенной по обороту")
    ap.add_argument("--cost", type=float, default=0.15, help="издержки на сторону, %%")
    ap.add_argument("--start", default="2018-07-01")
    ap.add_argument("--split", default="2023-01-01", help="граница IS / OOS")
    ap.add_argument("--assets", default="", help="фиксированный список монет вместо топа по обороту (BTC,ETH)")
    ap.add_argument("--yearly", default="", help="стратегии через запятую для разбивки по годам")
    args = ap.parse_args()

    global SLOTS
    p = load_panels()
    btc = p["close"]["BTC"]
    if args.assets:
        names = args.assets.split(",")
        p = {k: v[names] for k, v in p.items()}
        SLOTS = len(names)  # депозит делится поровну между монетами списка
        uni = p["close"].notna().cumsum() >= 60
    else:
        uni = build_universe(p["close"], p["volume"], args.top_n)
    close = p["close"]
    print(f"монет в кэше: {close.shape[1]}, дни: {close.index[0].date()} … {close.index[-1].date()}")
    print(f"вселенная {args.assets or f'топ-{args.top_n}'}, издержки {args.cost}%/сторона, IS {args.start} … {args.split} … OOS\n")

    results: Dict[str, Dict] = {}
    sims: Dict[str, pd.DataFrame] = {}
    for name, fn in strategy_grid().items():
        base = fn(p, uni)
        variants = {name: base}
        if name != "EW_HOLD" and not name.startswith("BTC_"):
            variants[name + "+REG"] = with_regime(base, btc)
        if name in ("BTC_HOLD", "EW_HOLD"):
            variants[name + "+REG"] = with_regime(base, btc)
        for vname, w in variants.items():
            sim = simulate(w, p["open"], args.cost).loc[args.start:]
            sims[vname] = sim
            results[vname] = {
                "is": metrics(sim.loc[:args.split].iloc[:-1]),
                "oos": metrics(sim.loc[args.split:]),
                "full": metrics(sim),
                "yearly": yearly(sim),
            }

    header = f"{'стратегия':<16}|{'IS: CAGR':>9}{'maxDD':>8}{'Sharpe':>8}{'Calmar':>8} |{'OOS: CAGR':>10}{'maxDD':>8}{'Sharpe':>8}{'Calmar':>8} |{'в рынке':>8}{'оборот/г':>10}"
    print(header)
    print("-" * len(header))
    order: List[str] = sorted(results, key=lambda k: results[k]["is"].get("sharpe", -9), reverse=True)
    for name in order:
        i, o, f = results[name]["is"], results[name]["oos"], results[name]["full"]
        print(
            f"{name:<16}|{i['cagr']:>8}%{i['max_dd']:>7}%{i['sharpe']:>8}{i['calmar']:>8} |"
            f"{o['cagr']:>9}%{o['max_dd']:>7}%{o['sharpe']:>8}{o['calmar']:>8} |"
            f"{f['exposure']:>7}%{f['turnover_y']:>10}"
        )

    wanted = [s for s in args.yearly.split(",") if s] or order[:3] + ["BTC_HOLD", "EW_HOLD"]
    years = sorted({y for n in wanted if n in results for y in results[n]["yearly"]})
    print(f"\nДоходность по годам, %\n{'стратегия':<16}" + "".join(f"{y:>8}" for y in years))
    for name in wanted:
        if name in results:
            print(f"{name:<16}" + "".join(f"{results[name]['yearly'].get(y, 0):>8}" for y in years))

    OUT.write_text(json.dumps({"args": vars(args), "results": results}, ensure_ascii=False, indent=1))
    print(f"\nсохранено: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
