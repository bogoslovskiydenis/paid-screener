"""Определение уровней поддержки и сопротивления."""
import pandas as pd
import numpy as np
from typing import List, Dict, Any
from collections import defaultdict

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


class SupportResistanceAnalyzer:
    """Анализатор уровней поддержки и сопротивления."""
    
    def __init__(self, min_touches: int = 2, price_tolerance: float = 0.005):
        self.min_touches = min_touches
        self.price_tolerance = price_tolerance
    
    def find_levels(self, df: pd.DataFrame) -> Dict[str, List[Dict[str, Any]]]:
        """Находит уровни поддержки и сопротивления."""
        if len(df) < 20:
            return {"support_levels": [], "resistance_levels": []}
        
        highs = df["high"].values
        lows = df["low"].values

        # Допуск кластеризации масштабируем под волатильность таймфрейма:
        # фиксированные 0.5% осмысленны для внутридневных ТФ, но на 1d/1w
        # каждый лоу становился отдельным «уровнем». Берём половину
        # медианного диапазона свечи, но не меньше базового допуска.
        median_range = float(np.median((df["high"] - df["low"]) / df["close"]))
        tolerance = max(self.price_tolerance, median_range * 0.5)

        current_price = float(df["close"].iloc[-1])
        resistance_levels = self._cluster_levels(highs, tolerance, current_price)
        support_levels = self._cluster_levels(lows, tolerance, current_price)

        return {
            "support_levels": support_levels,
            "resistance_levels": resistance_levels
        }

    # Сколько уровней оставлять с каждой стороны от текущей цены
    _MAX_LEVELS_PER_SIDE = 8

    def _cluster_levels(
        self,
        prices: np.ndarray,
        tolerance: float,
        current_price: float,
    ) -> List[Dict[str, Any]]:
        """Кластеризует экстремумы свечей в уровни и оставляет ближайшие к цене.

        Отбирать «топ по strength» нельзя: strength упирается в 1.0 уже при
        5 касаниях, на 500 свечах таких уровней большинство, и при равенстве
        в топ попадали самые старые — далёкие от цены (ETH 1d 2026-12-07:
        «поддержки» 2624–4564 при цене 1490, рядом с ценой ни одного уровня).
        """
        price_groups = defaultdict(list)

        for i, value in enumerate(prices):
            for price in price_groups.keys():
                if abs(value - price) / price <= tolerance:
                    price_groups[price].append(i)
                    break
            else:
                price_groups[value].append(i)

        levels = [
            {
                "price": float(price),
                "strength": min(len(indices) / 5.0, 1.0),
                "touches": len(indices),
            }
            for price, indices in price_groups.items()
            if len(indices) >= self.min_touches
        ]

        below = sorted(
            (lv for lv in levels if lv["price"] < current_price),
            key=lambda x: x["price"], reverse=True,
        )[: self._MAX_LEVELS_PER_SIDE]
        above = sorted(
            (lv for lv in levels if lv["price"] >= current_price),
            key=lambda x: x["price"],
        )[: self._MAX_LEVELS_PER_SIDE]

        kept = below + above
        kept.sort(key=lambda x: x["touches"], reverse=True)
        return kept

    def check_breakout(
        self,
        df: pd.DataFrame,
        levels: Dict[str, List[Dict[str, Any]]],
        volume_confirmation: bool = True
    ) -> Dict[str, Any]:
        """Проверяет прорыв уровней."""
        if len(df) < 2:
            return {"breakout": False}
        
        current = df.iloc[-1]
        prev = df.iloc[-2]
        current_volume = current["volume"]
        avg_volume = df["volume"].tail(20).mean() if len(df) >= 20 else current_volume
        
        result = {"breakout": False, "level_type": None, "price": None, "volume_confirmation": False}
        
        for level in levels.get("resistance_levels", []):
            if (prev["high"] < level["price"] and
                current["high"] > level["price"]):
                vol_confirmed = current_volume > avg_volume * 1.2 if avg_volume > 0 else False
                if not volume_confirmation or vol_confirmed:
                    result = {
                        "breakout": True,
                        "level_type": "resistance",
                        "price": level["price"],
                        "strength": level["strength"],
                        "volume_confirmation": vol_confirmed,
                        "breakout_direction": "UP"
                    }
                    break
        
        if not result["breakout"]:
            for level in levels.get("support_levels", []):
                if (prev["low"] > level["price"] and
                    current["low"] < level["price"]):
                    vol_confirmed = current_volume > avg_volume * 1.2 if avg_volume > 0 else False
                    if not volume_confirmation or vol_confirmed:
                        result = {
                            "breakout": True,
                            "level_type": "support",
                            "price": level["price"],
                            "strength": level["strength"],
                            "volume_confirmation": vol_confirmed,
                            "breakout_direction": "DOWN"
                        }
                        break
        
        return result

