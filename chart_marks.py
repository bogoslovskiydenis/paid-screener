"""Разметка для графика на странице полок: паттерны и сигналы скринера.

Ничего не считает по-своему: свечные паттерны и фигуры берутся из тех же
детекторов, что использует скринер, сигналы — из его БД (только чтение).
Здесь результат лишь привязывается к свечам: время + цена, чтобы страница
могла это нарисовать.

    pattern_marks(df, ...)  -> свечные паттерны по каждой свече + фигуры
    signal_marks(db, ...)   -> входы, выходы и открытые сигналы по монете
"""
import calendar
import sqlite3
from bisect import bisect_right
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

Point = List[float]            # [unix-секунды открытия свечи, цена]

CANDLE_DIRECTION = {
    "Hammer": "BULLISH", "Bullish Engulfing": "BULLISH", "Morning Star": "BULLISH",
    "Bearish Engulfing": "BEARISH", "Shooting Star": "BEARISH", "Evening Star": "BEARISH",
    "Doji": "NEUTRAL",
}

# Сигнал в журнале пересохраняется каждый день, пока держится. Строки одного
# ТФ и направления с разрывом не больше этого считаем одним сигналом.
EPISODE_GAP = timedelta(days=3)
MAX_TP_LINES = 3


def _times(df: pd.DataFrame) -> List[int]:
    secs = (df["timestamp"] - pd.Timestamp(0)) // pd.Timedelta(seconds=1)
    return [int(t) for t in secs]


# ---------- Свечные паттерны ----------

def candle_marks(df: pd.DataFrame, analyzer) -> List[Dict[str, Any]]:
    """Свечной паттерн на каждой свече — так, как его увидел бы скринер,
    будь эта свеча последней (анализатор смотрит максимум на три свечи)."""
    times = _times(df)
    ohlc = df[["open", "high", "low", "close"]].reset_index(drop=True)
    out = []
    for i in range(2, len(ohlc)):
        name = analyzer.analyze(ohlc.iloc[i - 2:i + 1])
        if name:
            out.append({
                "time": times[i], "pattern": name,
                "direction": CANDLE_DIRECTION.get(name, "NEUTRAL"),
            })
    return out


# ---------- Фигуры ----------

def _fit(values: np.ndarray) -> Tuple[float, float]:
    """Концы линии регрессии — той же, по которой детектор судит о наклоне."""
    slope, intercept = np.polyfit(range(len(values)), values, 1)
    return float(intercept), float(intercept + slope * (len(values) - 1))


def _line(pts: Sequence[Point], dash: bool = False, role: str = "") -> Dict[str, Any]:
    return {"pts": [[int(t), float(p)] for t, p in pts], "dash": dash, "role": role}


def _shape(pattern: Dict[str, Any], lines: List[Dict], first_idx: int, last_idx: int, n: int) -> Dict[str, Any]:
    return {
        "types": [pattern["pattern_type"]],
        "direction": pattern["pattern_direction"],
        "lines": lines,
        "bars_ago": n - 1 - last_idx,       # сколько свечей назад фигура закончилась
        "width": last_idx - first_idx + 1,
        "neckline": pattern.get("neckline"),
        "target": pattern.get("target_price"),
        "completion": pattern.get("completion_percentage"),
        "volume": bool(pattern.get("volume_confirmation")),
    }


def _levels_after(times: List[int], first: int, last: int, pattern: Dict[str, Any]) -> List[Dict]:
    """Линия шеи и цель: от начала фигуры и на её ширину вправо."""
    n = len(times)
    end = min(n - 1, last + (last - first))
    lines = [_line([[times[first], pattern["neckline"]], [times[end], pattern["neckline"]]], True, "neckline")]
    if end > last:
        lines.append(_line([[times[last], pattern["target_price"]], [times[end], pattern["target_price"]]], True, "target"))
    return lines


def _double(df: pd.DataFrame, times: List[int], p: Dict[str, Any]) -> Dict[str, Any]:
    top = p["pattern_type"] == "DOUBLE_TOP"
    a, b = (p["peak1_idx"], p["peak2_idx"]) if top else (p["bottom1_idx"], p["bottom2_idx"])
    mid = p["trough_idx"] if top else p["peak_idx"]
    pa, pb = (p["peak1_price"], p["peak2_price"]) if top else (p["bottom1_price"], p["bottom2_price"])
    lines = [_line([[times[a], pa], [times[mid], p["neckline"]], [times[b], pb]], role="body")]
    return _shape(p, lines + _levels_after(times, a, b, p), a, b, len(df))


def _head_shoulders(df: pd.DataFrame, times: List[int], p: Dict[str, Any]) -> Dict[str, Any]:
    bearish = p["pattern_type"] == "HEAD_AND_SHOULDERS"
    ls, head, rs = p["left_shoulder_idx"], p["head_idx"], p["right_shoulder_idx"]
    col = df["low" if bearish else "high"].to_numpy()

    def between(i: int, j: int) -> Point:      # впадина между двумя вершинами
        seg = col[i:j + 1]
        k = i + int(seg.argmin() if bearish else seg.argmax())
        return [times[k], float(col[k])]

    body = [
        [times[ls], p["left_shoulder_price"]], between(ls, head), [times[head], p["head_price"]],
        between(head, rs), [times[rs], p["right_shoulder_price"]],
    ]
    return _shape(p, [_line(body, role="body")] + _levels_after(times, ls, rs, p), ls, rs, len(df))


def _window(df: pd.DataFrame, times: List[int], p: Dict[str, Any], length: int) -> Dict[str, Any]:
    """Фигуры, которые детектор ищет на последних `length` свечах."""
    n = len(df)
    kind = p["pattern_type"]
    highs, lows = df["high"].to_numpy(), df["low"].to_numpy()
    lines: List[Dict] = []
    if kind in ("FLAG", "PENNANT"):
        half = length // 2
        first, body = n - 2 * half, n - half
        lines.append(_line([[times[first], p["pole_start"]], [times[body - 1], p["pole_end"]]], role="pole"))
    else:
        first = body = n - length
    if kind == "RECTANGLE":
        hi, lo = (p["resistance"],) * 2, (p["support"],) * 2
    else:
        hi, lo = _fit(highs[body:]), _fit(lows[body:])
    for a, b in (hi, lo):
        lines.append(_line([[times[body], a], [times[n - 1], b]], role="body"))
    return _shape(p, lines, first, n - 1, n)


def chart_shapes(df: pd.DataFrame, chart_detector, hs_detector) -> List[Dict[str, Any]]:
    times = _times(df)
    df = df.reset_index(drop=True)          # детекторы отдают позиционные индексы
    shapes: List[Dict[str, Any]] = []
    hs = hs_detector.detect(df)
    if hs:
        shapes.append(_head_shoulders(df, times, hs))
    for p in chart_detector.detect_all(df):
        if p["pattern_type"] in ("DOUBLE_TOP", "DOUBLE_BOTTOM"):
            shapes.append(_double(df, times, p))
        else:
            shapes.append(_window(df, times, p, chart_detector.min_pattern_length))

    # Треугольник и клин детектор находит по одним и тем же двум линиям —
    # рисуем их один раз, с общей подписью.
    merged: List[Dict[str, Any]] = []
    for s in shapes:
        twin = next((m for m in merged if m["lines"] == s["lines"]), None)
        if twin is None:
            merged.append(s)
            continue
        twin["types"] += s["types"]
        if twin["direction"] != s["direction"]:
            twin["direction"] = "MIXED"
    return merged


def pattern_marks(df: pd.DataFrame, candle_analyzer, chart_detector, hs_detector) -> Dict[str, Any]:
    return {
        "candles": candle_marks(df, candle_analyzer),
        "shapes": chart_shapes(df, chart_detector, hs_detector),
    }


# ---------- Сигналы ----------

def _dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _epoch(dt: datetime) -> int:
    return calendar.timegm(dt.timetuple())      # в БД наивное UTC


def _candle_time(times: List[int], dt: Optional[datetime]) -> Optional[int]:
    """Время свечи, внутри которой случилось событие; None — раньше графика."""
    if dt is None or not times:
        return None
    i = bisect_right(times, _epoch(dt)) - 1
    return times[i] if i >= 0 else None


def _num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def signal_marks(db_path: Optional[Path], asset: str, times: List[int]) -> Dict[str, Any]:
    """Сигналы скринера по монете (всех таймфреймов), привязанные к свечам графика.

    entries — появление сигнала: из трекера (с исходом) и из журнала signals
              (то, что было до трекера или в него не попало);
    exits   — когда трекер закрыл сигнал;
    open    — открытые сейчас: вход, стоп и цели для линий на графике.
    """
    empty = {"entries": [], "exits": [], "open": [], "error": None}
    if db_path is None or not db_path.exists():
        return {**empty, "error": "БД скринера не найдена"}
    import json

    con = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        tracked = con.execute(
            "SELECT timeframe, signal_type, status, added_at, data FROM active_signals "
            "WHERE asset = ? ORDER BY added_at", (asset,)).fetchall()
        closed = con.execute(
            "SELECT timeframe, signal_type, opened_at, closed_at FROM trades WHERE asset = ?",
            (asset,)).fetchall()
        journal = con.execute(
            "SELECT timeframe, signal_type, created_at, timestamp, entry_price, stop_loss, "
            "take_profit, confidence FROM signals WHERE asset = ? ORDER BY created_at", (asset,)).fetchall()
    except sqlite3.Error as exc:
        return {**empty, "error": f"БД скринера не читается: {exc}"}
    finally:
        con.close()

    def tp_levels(raw: Any) -> List[float]:
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = []
        return [lv for lv in (_num(tp.get("level")) for tp in (raw or []) if isinstance(tp, dict)) if lv is not None]

    closed_at = {}
    for row in closed:
        opened = _dt(row["opened_at"])
        if opened:
            closed_at[(row["timeframe"], row["signal_type"], _epoch(opened))] = _dt(row["closed_at"])

    entries, exits, open_now = [], [], []
    spans: List[Tuple[str, str, datetime, datetime]] = []      # когда сигнал вёл трекер
    for row in tracked:
        added = _dt(row["added_at"])
        if added is None:
            continue
        d = json.loads(row["data"]) if isinstance(row["data"], str) else (row["data"] or {})
        tf, kind, status = row["timeframe"], row["signal_type"], row["status"]
        entry, stop = _num(d.get("entry_price")), _num(d.get("stop_loss"))
        ended = closed_at.get((tf, kind, _epoch(added))) if status else None
        spans.append((tf, kind, added, ended or datetime.utcnow()))
        base = {
            "tf": tf, "type": kind, "entry": entry, "stop": stop,
            "confidence": _num(d.get("confidence")), "label": d.get("signal_label"),
            "in_budget": bool(d.get("in_budget")), "at": _epoch(added),
        }
        t = _candle_time(times, added)
        if t is not None:
            entries.append({**base, "time": t, "tracked": True, "status": status})
        if status is None:
            open_now.append({
                **base,
                # Сигнал старше графика — линии тянем от первой свечи
                "time": t if t is not None else (times[0] if times else None),
                "stop_now": _num(d.get("trailed_sl")) or stop,
                "tps": tp_levels(d.get("take_profit"))[:MAX_TP_LINES],
                "tp1_filled": bool(d.get("tp1_filled")),
            })
        elif ended is not None:
            te = _candle_time(times, ended)
            if te is not None:
                exits.append({
                    "time": te, "tf": tf, "type": kind, "status": status, "at": _epoch(ended),
                    "entry": entry, "exit": _num(d.get("closed_price")),
                    "pnl_usd": _num(d.get("test_pnl_usd")), "pnl_rr": _num(d.get("test_pnl_rr")),
                })

    last_seen: Dict[Tuple[str, str], datetime] = {}
    for row in journal:
        created, seen = _dt(row["created_at"]), _dt(row["timestamp"])
        if created is None:
            continue
        key = (row["timeframe"], row["signal_type"])
        prev = last_seen.get(key)
        last_seen[key] = max(seen or created, created)
        if prev is not None and created - prev <= EPISODE_GAP:
            continue                                            # тот же сигнал, очередной день
        if any(tf == key[0] and kind == key[1] and start - EPISODE_GAP <= created <= end
               for tf, kind, start, end in spans):
            continue                                            # уже показан из трекера
        t = _candle_time(times, created)
        if t is not None:
            entries.append({
                "time": t, "tf": key[0], "type": key[1], "at": _epoch(created),
                "entry": _num(row["entry_price"]), "stop": _num(row["stop_loss"]),
                "confidence": _num(row["confidence"]), "label": None,
                "in_budget": False, "tracked": False, "status": None,
            })

    entries.sort(key=lambda e: e["at"])
    return {"entries": entries, "exits": exits, "open": open_now, "error": None}
