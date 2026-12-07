"""Полки в стакане: скопления лимитных заявок продавцов (asks) и покупателей (bids).

В отличие от ``orderbook_analyzer`` (метрики давления для генератора сигналов),
здесь стакан режется на ценовые корзины и ищутся корзины с аномальным объёмом —
то, что трейдер видит глазами как «полку»/плотность. Используется веб-страницей
``shelves_web.py``; на сигналы не влияет.
"""
from statistics import median
from typing import Any, Dict, List, Optional, Sequence

# На сколько корзин делим видимую часть стакана с каждой стороны
_BINS_PER_SIDE = 50
# Меньше этого числа непустых корзин — медиана не показательна, полки не ищем.
# У монет с крупным шагом цены (PEPE: тик ≈ 0.28%) в ±2% всего ~7 уровней.
_MIN_BINS = 5


def _coverage_pct(side: Sequence[Sequence[float]], mid: float) -> float:
    """Как далеко от цены (в %) простирается загруженная часть стакана."""
    if not side or mid <= 0:
        return 0.0
    return max(abs(float(p) - mid) for p, _ in side) / mid * 100


def _side_shelves(
    side: Sequence[Sequence[float]],
    mid: float,
    range_pct: float,
    bin_pct: float,
    min_ratio: float,
    top_n: int,
) -> Dict[str, Any]:
    bins: Dict[int, Dict[str, float]] = {}
    total = 0.0
    step = mid * bin_pct / 100
    for price, qty in side:
        price, qty = float(price), float(qty)
        dist = abs(price - mid)
        if dist / mid * 100 > range_pct:
            continue
        notional = price * qty
        total += notional
        b = bins.setdefault(int(dist // step), {
            "size": 0.0, "low": price, "high": price,
            "max_order": 0.0, "max_price": price,
        })
        b["size"] += notional
        b["low"] = min(b["low"], price)
        b["high"] = max(b["high"], price)
        if notional > b["max_order"]:
            b["max_order"], b["max_price"] = notional, price

    if len(bins) < _MIN_BINS:
        return {"shelves": [], "total": total, "median_bin": 0.0}

    base = median(b["size"] for b in bins.values())
    shelves: List[Dict[str, Any]] = []
    if base > 0:
        for b in bins.values():
            ratio = b["size"] / base
            if ratio < min_ratio:
                continue
            shelves.append({
                # цена полки — самая крупная заявка внутри корзины
                "price": b["max_price"],
                "price_low": b["low"],
                "price_high": b["high"],
                "size": b["size"],
                "max_order": b["max_order"],
                "ratio": ratio,
                "dist_pct": abs(b["max_price"] - mid) / mid * 100,
            })
    # оставляем самые крупные, отдаём от ближней к цене к дальней
    shelves = sorted(shelves, key=lambda s: s["size"], reverse=True)[:top_n]
    shelves.sort(key=lambda s: s["dist_pct"])
    return {"shelves": shelves, "total": total, "median_bin": base}


def find_shelves(
    bids: Sequence[Sequence[float]],
    asks: Sequence[Sequence[float]],
    range_pct: float = 5.0,
    min_ratio: float = 3.0,
    top_n: int = 12,
) -> Optional[Dict[str, Any]]:
    """Ищет полки продавцов и покупателей в стакане.

    Parameters
    ----------
    bids, asks : [[price, qty], ...] — как отдаёт ccxt (bids по убыванию цены,
                 asks по возрастанию).
    range_pct  : смотреть не дальше ±range_pct% от середины стакана.
    min_ratio  : корзина считается полкой, если её объём ≥ min_ratio × медианы
                 корзин своей стороны.
    top_n      : максимум полок с каждой стороны (берутся крупнейшие).

    Размеры — в котируемой валюте (price × qty): USDT для пар к USDT.
    Возвращает None, если стакан пустой.
    """
    if not bids or not asks:
        return None
    mid = (float(bids[0][0]) + float(asks[0][0])) / 2
    if mid <= 0:
        return None

    bid_cover = _coverage_pct(bids, mid)
    ask_cover = _coverage_pct(asks, mid)
    # Стакан может покрывать меньше запрошенного диапазона (BTC: 5000 уровней —
    # это доли процента). Корзины строим по реально видимой части.
    eff_range = min(range_pct, max(bid_cover, ask_cover))
    if eff_range <= 0:
        return None
    bin_pct = eff_range / _BINS_PER_SIDE

    sellers = _side_shelves(asks, mid, eff_range, bin_pct, min_ratio, top_n)
    buyers = _side_shelves(bids, mid, eff_range, bin_pct, min_ratio, top_n)
    return {
        "mid": mid,
        "range_pct": eff_range,
        "bin_pct": bin_pct,
        "bid_cover_pct": bid_cover,
        "ask_cover_pct": ask_cover,
        "sellers": sellers,
        "buyers": buyers,
    }


def book_size_near(
    side: Sequence[Sequence[float]], price: float, tol_pct: float,
) -> float:
    """Суммарный объём заявок (price × qty) в пределах ±tol_pct% от цены."""
    lo, hi = price * (1 - tol_pct / 100), price * (1 + tol_pct / 100)
    return sum(float(p) * float(q) for p, q in side if lo <= float(p) <= hi)
