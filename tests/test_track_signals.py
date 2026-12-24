"""Трекер: каждый участок цены проверяется один раз, задним числом не закрываем."""
import copy

import pandas as pd
import pytest

import track_signals as T


class _Stop(BaseException):
    pass


@pytest.fixture
def run(monkeypatch):
    """Прогоняет трекер по списку срезов свечей (один срез — один проход)."""
    def _run(signal, frames):
        sig = {**copy.deepcopy(signal), "_db_id": 1}
        frame = {}

        class DB:
            def __init__(self, *a): pass
            def get_open_signals(self): return [sig]
            def update_active_signal(self, *a, **k): pass
            def save_trade(self, trade): pass

        class Exchange:
            def __init__(self, *a): pass
            def get_ohlcv(self, asset, tf, limit): return frame["df"].tail(limit)

        def sleep(seconds):
            if seconds > 100:
                raise _Stop

        monkeypatch.setattr(T, "Database", DB)
        monkeypatch.setattr(T, "ExchangeManager", Exchange)
        monkeypatch.setattr(T, "load_subscribers", lambda p: [])
        monkeypatch.setattr(T, "send_telegram_message", lambda **k: pytest.fail("telegram"))
        monkeypatch.setattr(T, "check_accumulation_outcomes", lambda *a: [])
        monkeypatch.setattr(T, "build_daily_analytics_message", lambda db: "")
        monkeypatch.setattr(T, "_tracked_assets", lambda: {"BTC"})
        monkeypatch.setattr(T.time, "sleep", sleep)
        for df in frames:
            frame["df"] = df
            with pytest.raises(_Stop):
                T.track_signals(86400)
            if sig.get("status"):
                break
        return sig
    return _run


def _df(tail, warm_step=0.66):
    warm = [(p, p + .5, p - .5, p + .3) for p in (100 - warm_step * (50 - i) for i in range(50))]
    df = pd.DataFrame(warm + tail, columns=["open", "high", "low", "close"]).astype(float)
    df["timestamp"] = pd.date_range("2026-01-01", periods=len(df), freq="1D")
    df["volume"] = 1.0
    return df


def _signal(**extra):
    return {
        "asset": "BTC", "timeframe": "1d", "signal_type": "BUY",
        "entry_price": 100.0, "stop_loss": 95.0, "atr": 4.0,
        "take_profit": [{"level": 110.0}, {"level": 130.0}],
        "added_at": "2026-02-20T12:00:00",              # внутри свечи с индексом 50
        "test_trade": {"risk_usd": 5.0, "qty": 1.0}, **extra,
    }


RALLY = [(100, 101, 98, 100.5), (100.5, 104, 100, 103.5), (103.5, 111, 103, 110.5),
         (110.5, 116, 110, 115.5), (115.5, 117, 114.5, 116.5), (116.5, 118, 115.5, 117)]


def test_daily_passes_match_single_pass(run):
    df = _df(RALLY)
    daily = run(_signal(), [df.iloc[:k] for k in range(51, len(df) + 1)])
    single = run(_signal(), [df])
    for sig in (daily, single):
        assert sig.get("status") is None                 # раньше: ложный TSL по старой свече
        assert sig["tp1_filled"] and sig["best_price"] == 118


def test_momentum_exit_is_never_backdated(run):
    # Нисходящий фон: импульс «мёртв» с самого входа, TP1 берётся на 3-й свече
    df = _df([(100, 101, 98, 100), (100, 102, 99, 101), (101, 111, 100, 104), (107, 108, 106, 107)],
             warm_step=-0.66)
    sig = run(_signal(), [df.iloc[:k] for k in range(51, len(df) + 1)])
    assert sig["status"] == "MOM"
    assert sig["closed_price"] == 107                    # открытие свечи ПОСЛЕ TP1, не 100


def test_new_low_of_partially_seen_candle_hits_stop(run):
    first = _df([(100, 101, 98, 100)])
    later = _df([(100, 101, 94, 99)])                    # та же свеча, лоу ушёл под стоп
    assert run(_signal(), [first]).get("status") is None
    assert run(_signal(), [first, later])["status"] == "SL"


def test_low_before_entry_does_not_hit_stop(run):
    df = _df([(100, 101, 90, 100)])                      # 90 было до создания сигнала
    assert run(_signal(), [df, df]).get("status") is None


def test_legacy_state_is_rebuilt_from_entry(run):
    df = _df(RALLY[:2])
    sig = run(_signal(best_price=125.0, trailed_sl=119.0), [df])
    assert sig.get("status") is None and sig["best_price"] == 104
