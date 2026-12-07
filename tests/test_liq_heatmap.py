"""Тепловая карта ликвидаций: рождение, гашение и ликвидация кластеров."""
import pandas as pd

from src.analytics.liquidation_analyzer import build_liq_heatmap, _liq_long, _liq_short


def _frames(candles, oi_values):
    """candles: [(high, low, close)], oi_values: OI на закрытие каждой свечи."""
    ts = pd.date_range("2026-12-01", periods=len(candles), freq="1h")
    ohlcv = pd.DataFrame(candles, columns=["high", "low", "close"])
    ohlcv["timestamp"] = ts
    oi = pd.DataFrame({"timestamp": ts + pd.Timedelta(hours=1), "oi_usd": oi_values})
    return ohlcv, oi


def test_oi_growth_creates_clusters_on_both_sides():
    ohlcv, oi = _frames([(101, 99, 100), (101, 99, 100)], [1000.0, 1100.0])
    heat = build_liq_heatmap(ohlcv, oi, bucket=1.0)
    assert heat["snapshots"][0] == {}          # первой свече не с чем сравнить OI
    last = heat["snapshots"][-1]
    long_10x = int(round(_liq_long(100, 10)))
    short_10x = int(round(_liq_short(100, 10)))
    assert last[long_10x] == 100.0 * 0.40      # прирост OI × доля плеча 10x
    assert last[short_10x] == 100.0 * 0.40
    assert abs(sum(last.values()) - 200.0) < 1e-9


def test_price_reaching_cluster_liquidates_it():
    long_50x = int(round(_liq_long(100, 50)))  # 98.5 -> корзина 98
    ohlcv, oi = _frames(
        [(101, 99, 100), (101, 99, 100), (100.5, 97, 99.9)], [1000.0, 1100.0, 1100.0],
    )
    heat = build_liq_heatmap(ohlcv, oi, bucket=1.0)
    assert long_50x in heat["snapshots"][1]
    assert long_50x not in heat["snapshots"][2]
    assert int(round(_liq_long(100, 10))) in heat["snapshots"][2]


def test_oi_drop_fades_clusters_proportionally():
    ohlcv, oi = _frames(
        [(100.5, 99.5, 100), (100.5, 99.5, 100), (100.5, 99.5, 100)], [1000.0, 1100.0, 550.0],
    )
    heat = build_liq_heatmap(ohlcv, oi, bucket=1.0)
    before, after = heat["snapshots"][1], heat["snapshots"][2]
    assert before.keys() == after.keys()
    for key in before:
        assert abs(after[key] - before[key] * 0.5) < 1e-9


def test_no_overlap_returns_none():
    ohlcv, oi = _frames([(101, 99, 100), (101, 99, 100)], [1000.0, 1100.0])
    oi["timestamp"] += pd.Timedelta(days=30)
    assert build_liq_heatmap(ohlcv, oi, bucket=1.0) is None
