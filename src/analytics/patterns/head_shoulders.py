"""Распознавание паттерна Голова и плечи."""
import pandas as pd
import numpy as np
from typing import Optional, Dict, Any

try:
    from scipy.signal import find_peaks
except ImportError:
    def find_peaks(*args, **kwargs):
        return ([], {})

try:
    from ...utils.logger import setup_logger
except ImportError:
    try:
        from utils.logger import setup_logger
    except ImportError:
        import logging
        def setup_logger(name):
            return logging.getLogger(name)

logger = setup_logger(__name__)


class HeadShouldersPattern:
    """Анализатор паттерна Голова и плечи.

    Возвращает самую свежую живую фигуру. Фигура не живая, если:
      - правое плечо старше max_age_bars свечей;
      - после правого плеча цена закрылась за головой (фигура сломана);
      - цель уже достигнута (фигура отработана).

    confirmed=True — последняя цена закрытия за линией шеи. До этого фигура
    только формируется: на графике её показывать можно, в сигнал — нельзя.
    """

    def __init__(
        self,
        min_pattern_length: int = 20,
        symmetry_tolerance: float = 0.1,
        max_age_bars: int = 30,
    ):
        self.min_pattern_length = min_pattern_length
        self.symmetry_tolerance = symmetry_tolerance
        self.max_age_bars = max_age_bars

    def detect(self, df: pd.DataFrame) -> Optional[Dict[str, Any]]:
        """Обнаруживает паттерн Голова и плечи (прямой или обратный)."""
        if len(df) < self.min_pattern_length:
            return None

        found = [p for p in (self._detect_side(df, True), self._detect_side(df, False)) if p]
        if not found:
            return None
        # Подтверждённая важнее формирующейся, дальше — по свежести
        return max(found, key=lambda p: (p["confirmed"], p["right_shoulder_idx"]))

    def _detect_side(self, df: pd.DataFrame, bearish: bool) -> Optional[Dict[str, Any]]:
        """Ищет фигуру одного направления, от новых вершин к старым."""
        # Обратная фигура — та же прямая на перевёрнутых ценах
        sign = 1.0 if bearish else -1.0
        tops = sign * df["high" if bearish else "low"].to_numpy(dtype=float)
        bottoms = sign * df["low" if bearish else "high"].to_numpy(dtype=float)
        closes = sign * df["close"].to_numpy(dtype=float)

        peaks, _ = find_peaks(
            tops,
            distance=max(1, self.min_pattern_length // 4),
            prominence=np.std(tops) * 0.5,
        )

        for i in range(len(peaks) - 3, -1, -1):
            ls, head_idx, rs = (int(x) for x in peaks[i:i + 3])
            if len(df) - 1 - rs > self.max_age_bars:
                break  # дальше только старее

            left, head, right = tops[ls], tops[head_idx], tops[rs]
            if not (head > left and head > right):
                continue
            if abs(left - right) / max(abs(left), abs(right)) >= self.symmetry_tolerance:
                continue

            # Линия шеи — по впадинам между плечами и головой
            neckline = (bottoms[ls:head_idx + 1].min() + bottoms[head_idx:rs + 1].min()) / 2.0
            target = neckline - (head - neckline)

            if closes[rs + 1:].max(initial=-np.inf) > head:
                continue  # сломана
            if bottoms[rs + 1:].min(initial=np.inf) <= target:
                continue  # отработана

            confirmed = bool(closes[-1] < neckline)
            # Доля пути от правого плеча до линии шеи; 1.0 — шея пробита
            completion = 1.0 if confirmed else (right - closes[-1]) / (right - neckline)

            return {
                "pattern_type": "HEAD_AND_SHOULDERS" if bearish else "INVERSE_HEAD_AND_SHOULDERS",
                "pattern_direction": "BEARISH" if bearish else "BULLISH",
                "confirmed": confirmed,
                "neckline": float(sign * neckline),
                "head_price": float(sign * head),
                # Позиции и цены вершин — чтобы паттерн можно было нарисовать на графике
                "left_shoulder_idx": ls,
                "head_idx": head_idx,
                "right_shoulder_idx": rs,
                "left_shoulder_price": float(sign * left),
                "right_shoulder_price": float(sign * right),
                "target_price": float(sign * target),
                "completion_percentage": float(max(0.0, min(1.0, completion))),
                "volume_confirmation": self._check_volume(df, ls, rs),
            }

        return None

    def _check_volume(self, df: pd.DataFrame, left_idx: int, right_idx: int) -> bool:
        """Проверяет подтверждение объемом."""
        pattern_volume = df.iloc[left_idx:right_idx + 1]["volume"].mean()
        return bool(pattern_volume > df["volume"].mean() * 0.8)
