#!/usr/bin/env python3
"""Веб-страница «Полки продавцов и покупателей».

Отдельный процесс, работающий скринер не трогает: сам ходит на Binance за
стаканом и свечами, ничего не пишет в БД.

    .venv/bin/python shelves_web.py            # http://127.0.0.1:8787
    .venv/bin/python shelves_web.py --port 9000

Что показывает по выбранной монете:
  * плотности стакана — крупные скопления лимитных заявок (asks/bids);
  * уровни с графика — сопротивления/поддержки из SupportResistanceAnalyzer
    (те же, что видит генератор сигналов) с пометкой, стоит ли на уровне
    объём в стакане;
  * свечной график с этими уровнями (линии сопротивлений и поддержек);
  * страницу /results — результаты paper-теста, бэктестов и исследования
    стратегий (см. results_web.py);
  * на том же графике — сигналы скринера из его БД (вход, выход, линии
    открытых сигналов), свечные паттерны и фигуры (см. chart_marks.py);
  * тепловую карту ликвидаций на графике — оценка по росту открытого
    интереса фьючерсов Binance (см. build_liq_heatmap), не биржевые данные.
"""
import argparse
import asyncio
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from bisect import bisect_left
from typing import Any, Dict, List, Tuple

# Свой файл лога: два процесса с RotatingFileHandler на один screener.log
# затирают друг другу ротации.
os.environ.setdefault("SCREENER_LOG_FILE", "logs/shelves_web.log")

import pandas as pd  # noqa: E402
from aiohttp import web  # noqa: E402

import chart_marks  # noqa: E402
import results_web  # noqa: E402

from src.analytics.candlestick.patterns import CandlestickPatternAnalyzer  # noqa: E402
from src.analytics.levels.support_resistance import SupportResistanceAnalyzer  # noqa: E402
from src.analytics.liquidation_analyzer import LiquidationAnalyzer, build_liq_heatmap  # noqa: E402
from src.analytics.orderbook_shelves import book_size_near, find_shelves  # noqa: E402
from src.analytics.patterns.chart_patterns import ChartPatternDetector  # noqa: E402
from src.analytics.patterns.head_shoulders import HeadShouldersPattern  # noqa: E402
from src.parsers.exchange_manager import ExchangeManager  # noqa: E402
from src.utils.config import get_analysis_config, get_assets, load_config  # noqa: E402
from src.utils.logger import setup_logger  # noqa: E402

logger = setup_logger(__name__)

CONFIG_PATH = "config/config.yaml"
WEB_DIR = Path(__file__).parent / "web"
PAGE_PATH = WEB_DIR / "shelves.html"
TIMEFRAMES = ["1h", "4h", "1d", "3d", "1w", "1M"]
RANGES_PCT = [1.0, 2.0, 5.0, 10.0]

# Глубина стакана. Вес запроса Binance spot: 5000 уровней = 250 (лимит 6000/мин),
# поэтому снимок кэшируется; фьючерсы отдают максимум 1000 уровней.
SPOT_BOOK_LIMIT = 5000
FUTURES_BOOK_LIMIT = 1000
BOOK_TTL_SEC = 8
CCXT_RATE_LIMIT_MS = 50
LEVELS_TTL_SEC = 300

_executor = ThreadPoolExecutor(max_workers=1)  # ccxt-клиент не потокобезопасен
_book_cache: Dict[str, Tuple[float, Dict]] = {}
# (время расчёта, уровни, свечи, паттерны) — всё из одних и тех же свечей
ChartEntry = Tuple[float, Dict, List[Dict], Dict]
_chart_cache: Dict[Tuple[str, str], ChartEntry] = {}


def _quote(asset: str) -> str:
    return asset.split("/")[1].split(":")[0] if "/" in asset else "USDT"


def _fetch_book(manager: ExchangeManager, asset: str) -> Dict:
    hit = _book_cache.get(asset)
    if hit and time.time() - hit[0] < BOOK_TTL_SEC:
        return hit[1]
    limit = FUTURES_BOOK_LIMIT if ":" in asset else SPOT_BOOK_LIMIT
    book = manager.get_order_book(asset, limit=limit)
    if not book or not book.get("bids") or not book.get("asks"):
        raise RuntimeError(f"Binance не отдал стакан для {asset}")
    book["ts"] = time.time()
    _book_cache[asset] = (book["ts"], book)
    return book


def _chart_payload(app: web.Application, asset: str, tf: str) -> Dict[str, Any]:
    chart_ts, _, candles, patterns = _fetch_chart(app, asset, tf)
    # Сигналы читаем из БД скринера при каждом запросе: файл локальный, а
    # трекер может закрыть сигнал в любой момент
    signals = chart_marks.signal_marks(
        results_web._live_db_path(), asset, [c["time"] for c in candles],
    )
    return {
        "asset": asset, "tf": tf, "chart_ts": chart_ts, "candles": candles,
        "patterns": patterns, "signals": signals,
    }


def _candles(df: pd.DataFrame) -> List[Dict[str, float]]:
    """Свечи для графика: время — unix-секунды UTC открытия свечи."""
    secs = (df["timestamp"] - pd.Timestamp(0)) // pd.Timedelta(seconds=1)
    return [
        {"time": int(t), "open": float(o), "high": float(h), "low": float(l), "close": float(c)}
        for t, o, h, l, c in zip(secs, df["open"], df["high"], df["low"], df["close"])
    ]


def _fetch_chart(app: web.Application, asset: str, tf: str) -> ChartEntry:
    key = (asset, tf)
    hit = _chart_cache.get(key)
    if hit and time.time() - hit[0] < LEVELS_TTL_SEC:
        return hit
    df = app["manager"].get_ohlcv(asset, tf, limit=500)
    try:
        patterns = chart_marks.pattern_marks(
            df, app["candle_analyzer"], app["chart_detector"], app["hs_detector"],
        )
    except Exception as exc:  # паттерны — дополнение, график показываем и без них
        logger.warning("Не удалось разметить паттерны %s/%s: %s", asset, tf, exc, exc_info=True)
        patterns = {"candles": [], "shapes": [], "error": str(exc)}
    entry = (time.time(), app["levels_analyzer"].find_levels(df), _candles(df), patterns)
    _chart_cache[key] = entry
    return entry


# Тепловая карта ликвидаций считается по часовым свечам и часовому OI
# (Binance хранит историю OI 30 дней; 500 часов ≈ 21 день), затем сводится
# к свечам выбранного таймфрейма: колонка = состояние на закрытие свечи.
LIQ_PERIOD = "1h"
LIQ_LIMIT = 500
LIQ_BUCKET_PCT = 0.4      # высота ценовой корзины, % от текущей цены
LIQ_MIN_LEVEL = 6         # из 255: слабее не отдаём, это шум
_liq_cache: Dict[Tuple[str, str], Tuple[float, Dict]] = {}


def _futures_symbol(asset: str) -> str:
    if "/" in asset:
        base, quote = asset.split("/")
        return base + quote.split(":")[0]
    return asset + "USDT"


def _fetch_liq(app: web.Application, asset: str, tf: str) -> Dict[str, Any]:
    key = (asset, tf)
    hit = _liq_cache.get(key)
    if hit and time.time() - hit[0] < LEVELS_TTL_SEC:
        return hit[1]
    manager: ExchangeManager = app["manager"]
    chart_ts, _, candles, _ = _fetch_chart(app, asset, tf)

    symbol = _futures_symbol(asset)
    oi = app["liq_analyzer"].fetch_oi_history(symbol, period=LIQ_PERIOD, limit=LIQ_LIMIT)
    if oi.empty:
        raise RuntimeError(f"Binance Futures не отдал открытый интерес по {symbol}")
    hourly = manager.get_ohlcv(asset, LIQ_PERIOD, limit=LIQ_LIMIT)
    price = float(hourly["close"].iloc[-1])
    # Корзина ~0.4% цены, округлённая до двух значащих цифр
    bucket = float(f"{price * LIQ_BUCKET_PCT / 100:.2g}")
    heat = build_liq_heatmap(hourly, oi, bucket)
    if heat is None:
        raise RuntimeError(f"Не удалось совместить свечи и открытый интерес по {symbol}")

    # Каждой свече графика — последний часовой снимок внутри неё
    times, snaps = heat["times"], heat["snapshots"]
    picked: List[Tuple[int, Dict[int, float]]] = []
    for i, candle in enumerate(candles):
        end = candles[i + 1]["time"] if i + 1 < len(candles) else float("inf")
        j = bisect_left(times, end) - 1
        if j >= 0 and times[j] >= candle["time"]:
            picked.append((candle["time"], snaps[j]))

    values = sorted(v for _, snap in picked for v in snap.values() if v > 0)
    if not values:
        raise RuntimeError(f"За последние {LIQ_LIMIT} часов открытый интерес по {symbol} не рос")
    # Шкала по 99-му перцентилю: один гигантский кластер не должен гасить остальные
    scale = values[min(len(values) - 1, int(len(values) * 0.99))]
    k_min = min(k for _, snap in picked for k in snap)
    k_max = max(k for _, snap in picked for k in snap)
    cols = []
    for t, snap in picked:
        flat: List[int] = []
        for k, v in snap.items():
            level = min(255, round(v / scale * 255))
            if level >= LIQ_MIN_LEVEL:
                flat += [k - k_min, level]
        cols.append([t, flat])

    payload = {
        "asset": asset, "tf": tf, "symbol": symbol, "chart_ts": chart_ts,
        "bucket": bucket, "price_min": k_min * bucket, "rows": k_max - k_min + 1,
        "scale_usd": scale, "from_ts": times[0], "cols": cols,
        # Что живо сейчас, в долларах без обрезки шкалой — для профиля слева
        "now": [[k - k_min, round(v)] for k, v in sorted(picked[-1][1].items()) if v >= 1],
    }
    _liq_cache[key] = (time.time(), payload)
    return payload


def _annotate_levels(levels, side_book, mid, cover_pct, shelves, tol_pct):
    """Добавляет к уровням с графика расстояние до цены и объём в стакане рядом."""
    out = []
    for lv in levels:
        price = lv["price"]
        dist = abs(price - mid) / mid * 100
        if dist > cover_pct:
            status, size = "out_of_book", None
        else:
            size = book_size_near(side_book, price, tol_pct)
            near_shelf = any(
                abs(s["price"] - price) / price * 100 <= tol_pct for s in shelves
            )
            status = "confirmed" if near_shelf else "in_book"
        out.append({
            "price": price, "touches": lv["touches"], "dist_pct": dist,
            "book_size": size, "status": status,
        })
    out.sort(key=lambda x: x["dist_pct"])
    return out


def _build_payload(app: web.Application, asset: str, tf: str, range_pct: float) -> Dict[str, Any]:
    manager: ExchangeManager = app["manager"]
    book = _fetch_book(manager, asset)
    found = find_shelves(book["bids"], book["asks"], range_pct=range_pct)
    if found is None:
        raise RuntimeError(f"Пустой стакан для {asset}")
    mid = found["mid"]

    levels_error = None
    chart_ts = None
    try:
        chart_ts, levels, _, _ = _fetch_chart(app, asset, tf)
    except Exception as exc:  # уровни — дополнение, стакан показываем и без них
        logger.warning("Не удалось посчитать уровни %s/%s: %s", asset, tf, exc)
        levels = {"support_levels": [], "resistance_levels": []}
        levels_error = str(exc)

    # Допуск «уровень ≈ полка»: не уже одной корзины и не уже 0.25%
    tol_pct = max(found["bin_pct"], 0.25)
    sellers, buyers = found["sellers"], found["buyers"]
    sellers["levels"] = _annotate_levels(
        [lv for lv in levels["resistance_levels"] if lv["price"] > mid],
        book["asks"], mid, found["ask_cover_pct"], sellers["shelves"], tol_pct,
    )
    buyers["levels"] = _annotate_levels(
        [lv for lv in levels["support_levels"] if lv["price"] < mid],
        book["bids"], mid, found["bid_cover_pct"], buyers["shelves"], tol_pct,
    )
    return {
        "asset": asset, "quote": _quote(asset), "tf": tf,
        "price": mid, "ts": book["ts"],
        "book": {
            "range_pct": found["range_pct"],
            "requested_range_pct": range_pct,
            "bin_pct": found["bin_pct"],
            "bid_cover_pct": found["bid_cover_pct"],
            "ask_cover_pct": found["ask_cover_pct"],
            "levels_tol_pct": tol_pct,
        },
        "levels_error": levels_error,
        # Метка расчёта свечей/уровней: сменилась — странице пора перезапросить /api/chart
        "chart_ts": chart_ts,
        "sellers": sellers,
        "buyers": buyers,
    }


async def handle_index(request: web.Request) -> web.Response:
    return web.FileResponse(PAGE_PATH, headers={"Cache-Control": "no-cache"})


async def handle_meta(request: web.Request) -> web.Response:
    assets = get_assets(load_config(CONFIG_PATH))  # вотчлист можно менять на лету
    request.app["state"]["assets"] = set(assets)
    return web.json_response({
        "assets": assets, "timeframes": TIMEFRAMES, "ranges_pct": RANGES_PCT,
        "refresh_sec": BOOK_TTL_SEC + 2,
    })


def _asset_tf(request: web.Request):
    """Возвращает (asset, tf, None) либо (None, None, ответ с ошибкой)."""
    asset = request.query.get("asset", "BTC")
    tf = request.query.get("tf", "1d")
    if asset not in request.app["state"]["assets"]:
        return None, None, web.json_response({"error": f"Монеты {asset} нет в config.yaml"}, status=400)
    if tf not in TIMEFRAMES:
        return None, None, web.json_response({"error": f"Таймфрейм {tf} не поддерживается"}, status=400)
    return asset, tf, None


async def handle_chart(request: web.Request) -> web.Response:
    app = request.app
    asset, tf, bad = _asset_tf(request)
    if bad is not None:
        return bad
    loop = asyncio.get_running_loop()
    try:
        payload = await loop.run_in_executor(_executor, _chart_payload, app, asset, tf)
    except Exception as exc:
        logger.error("Ошибка /api/chart %s/%s: %s", asset, tf, exc, exc_info=True)
        return web.json_response({"error": str(exc)}, status=502)
    return web.json_response(payload)


async def handle_liq(request: web.Request) -> web.Response:
    asset, tf, bad = _asset_tf(request)
    if bad is not None:
        return bad
    loop = asyncio.get_running_loop()
    try:
        payload = await loop.run_in_executor(_executor, _fetch_liq, request.app, asset, tf)
    except Exception as exc:
        logger.warning("Ошибка /api/liq %s/%s: %s", asset, tf, exc)
        return web.json_response({"error": str(exc)}, status=502)
    return web.json_response(payload)


async def handle_shelves(request: web.Request) -> web.Response:
    app = request.app
    asset, tf, bad = _asset_tf(request)
    if bad is not None:
        return bad
    try:
        range_pct = float(request.query.get("range", "5"))
    except ValueError:
        range_pct = 5.0
    range_pct = min(max(range_pct, 0.1), 20.0)

    loop = asyncio.get_running_loop()
    try:
        payload = await loop.run_in_executor(_executor, _build_payload, app, asset, tf, range_pct)
    except Exception as exc:
        logger.error("Ошибка /api/shelves %s/%s: %s", asset, tf, exc, exc_info=True)
        return web.json_response({"error": str(exc)}, status=502)
    return web.json_response(payload)


def build_app() -> web.Application:
    config = load_config(CONFIG_PATH)
    acfg = get_analysis_config(config)
    app = web.Application()
    manager = ExchangeManager(["binance"])
    # BinanceParser ставит rateLimit=1200 мс, а ccxt умножает его на вес запроса:
    # стакан на 5000 уровней (вес 50) ждал бы 60 секунд. Для этого процесса
    # возвращаем штатные для Binance 50 мс; парсер скринера не трогаем.
    for parser in manager.parsers.values():
        parser.exchange.rateLimit = CCXT_RATE_LIMIT_MS
    app["manager"] = manager
    app["levels_analyzer"] = SupportResistanceAnalyzer(
        min_touches=acfg.min_touches, price_tolerance=acfg.price_tolerance,
    )
    # Те же детекторы и с теми же параметрами, что у скринера (см. build_components)
    app["candle_analyzer"] = CandlestickPatternAnalyzer()
    app["chart_detector"] = ChartPatternDetector(
        min_pattern_length=acfg.min_pattern_length, price_tolerance=acfg.price_tolerance,
    )
    app["hs_detector"] = HeadShouldersPattern(
        min_pattern_length=acfg.min_pattern_length, symmetry_tolerance=acfg.symmetry_tolerance,
    )
    app["liq_analyzer"] = LiquidationAnalyzer()
    app["state"] = {"assets": set(get_assets(config))}
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/meta", handle_meta)
    app.router.add_get("/api/shelves", handle_shelves)
    app.router.add_get("/api/chart", handle_chart)
    app.router.add_get("/api/liq", handle_liq)
    app.router.add_static("/vendor", WEB_DIR / "vendor")
    results_web.register(app)   # страница /results — результаты тестов
    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="Веб-страница полок продавцов/покупателей")
    ap.add_argument("--host", default="127.0.0.1", help="адрес (по умолчанию только локально)")
    ap.add_argument("--port", type=int, default=8787)
    args = ap.parse_args()
    web.run_app(build_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
