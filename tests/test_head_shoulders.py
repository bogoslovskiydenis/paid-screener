"""Г&П: свежесть, линия шеи по впадинам, подтверждение пробоем."""
import numpy as np
import pandas as pd
import pytest

from src.analytics.patterns.head_shoulders import HeadShouldersPattern

# (свеча, цена): плечо 120, голова 130, плечо 120, впадины 100
SHAPE = [(0, 90), (20, 100), (30, 120), (40, 100), (50, 130), (60, 100), (70, 120)]


def _df(points, inverse=False):
    xs, ys = zip(*points)
    closes = np.interp(np.arange(xs[-1] + 1), xs, ys)
    if inverse:
        closes = 220 - closes
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=len(closes), freq="1D"),
        "open": closes, "high": closes + 1, "low": closes - 1, "close": closes,
        "volume": np.full(len(closes), 100.0),
    })


def test_neckline_goes_through_troughs_and_breakout_confirms():
    p = HeadShouldersPattern().detect(_df(SHAPE + [(80, 95)]))
    assert p["pattern_type"] == "HEAD_AND_SHOULDERS"
    assert p["neckline"] == pytest.approx(99)            # low впадин, не вершины плеч
    assert p["target_price"] == pytest.approx(99 - (131 - 99))
    assert p["confirmed"] and p["completion_percentage"] == 1.0


def test_unbroken_neckline_is_not_confirmed():
    p = HeadShouldersPattern().detect(_df(SHAPE + [(75, 110)]))
    assert p["confirmed"] is False
    assert 0 < p["completion_percentage"] < 1


def test_inverse_is_mirrored():
    p = HeadShouldersPattern().detect(_df(SHAPE + [(80, 95)], inverse=True))
    assert p["pattern_direction"] == "BULLISH" and p["confirmed"]
    assert p["neckline"] == pytest.approx(121)
    assert p["target_price"] == pytest.approx(121 + (121 - 89))


@pytest.mark.parametrize("tail", [
    [(120, 97)],                 # правое плечо слишком давно
    [(85, 60), (90, 90)],        # цель уже достигнута
    [(85, 140)],                 # закрытие выше головы
])
def test_dead_patterns_are_ignored(tail):
    assert HeadShouldersPattern().detect(_df(SHAPE + tail)) is None


@pytest.mark.parametrize("confirmed", [True, False])
def test_only_confirmed_pattern_reaches_the_score(df_flat, monkeypatch, confirmed):
    from src.analytics.signals.generator import SignalGenerator

    gen = SignalGenerator()
    pattern = {"pattern_direction": "BULLISH", "target_price": None, "confirmed": confirmed}
    seen = {}
    monkeypatch.setattr(gen.pattern_analyzer, "detect", lambda df: pattern)
    monkeypatch.setattr(gen, "_evaluate_signals", lambda *a, **k: seen.update(hs=a[4]))
    gen.generate_signal("BTC", "1d", df_flat)
    assert "hs" in seen and seen["hs"] == (pattern if confirmed else None)
