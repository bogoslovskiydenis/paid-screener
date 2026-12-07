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
    объём в стакане.
"""
import argparse
import asyncio
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Tuple

# Свой файл лога: два процесса с RotatingFileHandler на один screener.log
# затирают друг другу ротации.
os.environ.setdefault("SCREENER_LOG_FILE", "logs/shelves_web.log")

from aiohttp import web  # noqa: E402

from src.analytics.levels.support_resistance import SupportResistanceAnalyzer  # noqa: E402
from src.analytics.orderbook_shelves import book_size_near, find_shelves  # noqa: E402
from src.parsers.exchange_manager import ExchangeManager  # noqa: E402
from src.utils.config import get_analysis_config, get_assets, load_config  # noqa: E402
from src.utils.logger import setup_logger  # noqa: E402

logger = setup_logger(__name__)

CONFIG_PATH = "config/config.yaml"
PAGE_PATH = Path(__file__).parent / "web" / "shelves.html"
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
_levels_cache: Dict[Tuple[str, str], Tuple[float, Dict]] = {}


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


def _fetch_levels(
    manager: ExchangeManager, analyzer: SupportResistanceAnalyzer, asset: str, tf: str,
) -> Dict:
    key = (asset, tf)
    hit = _levels_cache.get(key)
    if hit and time.time() - hit[0] < LEVELS_TTL_SEC:
        return hit[1]
    df = manager.get_ohlcv(asset, tf, limit=500)
    levels = analyzer.find_levels(df)
    _levels_cache[key] = (time.time(), levels)
    return levels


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
    try:
        levels = _fetch_levels(manager, app["levels_analyzer"], asset, tf)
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


async def handle_shelves(request: web.Request) -> web.Response:
    app = request.app
    asset = request.query.get("asset", "BTC")
    tf = request.query.get("tf", "1d")
    try:
        range_pct = float(request.query.get("range", "5"))
    except ValueError:
        range_pct = 5.0
    if asset not in app["state"]["assets"]:
        return web.json_response({"error": f"Монеты {asset} нет в config.yaml"}, status=400)
    if tf not in TIMEFRAMES:
        return web.json_response({"error": f"Таймфрейм {tf} не поддерживается"}, status=400)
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
    app["state"] = {"assets": set(get_assets(config))}
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/meta", handle_meta)
    app.router.add_get("/api/shelves", handle_shelves)
    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="Веб-страница полок продавцов/покупателей")
    ap.add_argument("--host", default="127.0.0.1", help="адрес (по умолчанию только локально)")
    ap.add_argument("--port", type=int, default=8787)
    args = ap.parse_args()
    web.run_app(build_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
