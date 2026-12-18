"""Разметка графика: паттерны и сигналы привязываются к нужным свечам."""
import sqlite3
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

import chart_marks
from src.analytics.candlestick.patterns import CandlestickPatternAnalyzer
from src.analytics.patterns.chart_patterns import ChartPatternDetector
from src.analytics.patterns.head_shoulders import HeadShouldersPattern

DAY = 86400


def _df(closes, start="2026-01-01"):
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": pd.date_range(start, periods=len(closes), freq="1D"),
        "open": closes, "high": closes + 1, "low": closes - 1, "close": closes,
        "volume": np.full(len(closes), 100.0),
    })


def test_candle_marks_point_at_the_pattern_candle():
    df = _df([100.0] * 10)
    # Свеча 6 — молот: маленькое тело у максимума, длинная нижняя тень
    df.loc[6, ["open", "high", "low", "close"]] = [100.0, 101.0, 90.0, 101.0]
    marks = chart_marks.candle_marks(df, CandlestickPatternAnalyzer())
    hammer = [m for m in marks if m["pattern"] == "Hammer"]
    t0 = int(df["timestamp"].iloc[0].timestamp())
    assert [m["time"] for m in hammer] == [t0 + 6 * DAY]
    assert hammer[0]["direction"] == "BULLISH"


def test_double_top_shape_follows_the_peaks():
    # Две равные вершины на свечах 15 и 35, впадина между ними на 25
    closes = np.full(60, 100.0)
    for peak in (15, 35):
        for off in range(-7, 8):
            closes[peak + off] = 100 + 20 * (1 - abs(off) / 7)
    df = _df(closes)
    df.loc[25, "low"] = 95.0
    shapes = chart_marks.chart_shapes(df, ChartPatternDetector(), HeadShouldersPattern())
    top = next(s for s in shapes if "DOUBLE_TOP" in s["types"])
    t0 = int(df["timestamp"].iloc[0].timestamp())
    body = next(l for l in top["lines"] if l["role"] == "body")
    assert body["pts"] == [[t0 + 15 * DAY, 121.0], [t0 + 25 * DAY, 95.0], [t0 + 35 * DAY, 121.0]]
    assert top["neckline"] == 95.0 and top["target"] == 69.0
    assert top["bars_ago"] == 60 - 1 - 35
    roles = {l["role"] for l in top["lines"]}
    assert {"neckline", "target"} <= roles


def test_identical_lines_are_merged_into_one_shape():
    # Оба края растут, но с разной скоростью: детектор видит и треугольник, и клин
    n = 40
    df = _df(np.linspace(100, 120, n))
    df["high"] = np.linspace(110, 150, n)
    df["low"] = np.linspace(90, 100, n)
    shapes = chart_marks.chart_shapes(df, ChartPatternDetector(), HeadShouldersPattern())
    both = [s for s in shapes if "ASCENDING_TRIANGLE" in s["types"]]
    assert len(both) == 1
    assert both[0]["types"] == ["ASCENDING_TRIANGLE", "RISING_WEDGE"]
    assert both[0]["direction"] == "MIXED"       # бычий треугольник против медвежьего клина


def _db(tmp_path):
    path = tmp_path / "screener.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE active_signals (asset, timeframe, signal_type, status, added_at, data);
        CREATE TABLE trades (asset, timeframe, signal_type, opened_at, closed_at);
        CREATE TABLE signals (asset, timeframe, signal_type, created_at, timestamp,
                              entry_price, stop_loss, take_profit, confidence);
    """)
    return path, con


def test_signal_marks(tmp_path):
    path, con = _db(tmp_path)
    t0 = datetime(2026, 1, 1)
    times = [int((t0 + timedelta(days=i) - datetime(1970, 1, 1)).total_seconds()) for i in range(30)]
    at = lambda day, hour=12: (t0 + timedelta(days=day, hours=hour)).isoformat(sep=" ")

    # Журнал: BUY держался три дня подряд (один сигнал), потом появился снова через неделю
    for day in (2, 3, 4, 12):
        con.execute("INSERT INTO signals VALUES ('BTC','1d','BUY',?,?,100,90,'[]',0.8)", (at(day), at(day, 20)))
    # Трекер: закрытый по стопу и открытый сейчас; второй есть и в журнале
    con.execute("INSERT INTO active_signals VALUES ('BTC','3d','BUY','SL',?,?)",
                (at(15), '{"entry_price": 100, "stop_loss": 90, "closed_price": 90, "test_pnl_usd": -2.9}'))
    con.execute("INSERT INTO trades VALUES ('BTC','3d','BUY',?,?)", (at(15), at(18)))
    con.execute("INSERT INTO active_signals VALUES ('BTC','1d','SELL',NULL,?,?)",
                (at(20), '{"entry_price": 120, "stop_loss": 130, "trailed_sl": 125, '
                         '"take_profit": [{"level": 110}, {"level": 105}, {"level": 100}, {"level": 95}]}'))
    con.execute("INSERT INTO signals VALUES ('BTC','1d','SELL',?,?,120,130,'[]',0.7)", (at(20), at(20, 20)))
    con.execute("INSERT INTO signals VALUES ('ETH','1d','BUY',?,?,1,1,'[]',0.7)", (at(5), at(5)))
    con.commit()
    con.close()

    got = chart_marks.signal_marks(path, "BTC", times)
    assert got["error"] is None
    seen = [(e["tf"], e["type"], (e["time"] - times[0]) // DAY, e["tracked"]) for e in got["entries"]]
    assert seen == [
        ("1d", "BUY", 2, False), ("1d", "BUY", 12, False),
        ("3d", "BUY", 15, True), ("1d", "SELL", 20, True),
    ]
    assert [(x["status"], (x["time"] - times[0]) // DAY, x["pnl_usd"]) for x in got["exits"]] == [("SL", 18, -2.9)]
    (opened,) = got["open"]
    assert opened["stop_now"] == 125 and opened["tps"] == [110, 105, 100]


def test_signal_marks_without_db(tmp_path):
    got = chart_marks.signal_marks(tmp_path / "нет.db", "BTC", [0])
    assert got["entries"] == [] and got["error"]
