"""Модуль для работы с базой данных."""
import json

from sqlalchemy import create_engine, Column, Integer, Float, String, DateTime, Boolean, JSON, Text, event
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, Session
from datetime import date, datetime, timedelta
from typing import Optional, List, Dict, Any
import pandas as pd
from ..utils.logger import setup_logger

logger = setup_logger(__name__)


def _json_safe(obj):
    """Приводит значение к JSON-сериализуемому виду.

    В сигналах встречаются datetime (timestamp генератора) и numpy-скаляры
    (np.float64 из pandas) — stdlib json.dumps на них падает.
    """
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if hasattr(obj, "item") and callable(obj.item):  # numpy-скаляры
        try:
            return obj.item()
        except Exception:
            return str(obj)
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    return str(obj)

Base = declarative_base()


class Candle(Base):
    """Модель для хранения свечей."""
    __tablename__ = "candles"
    
    id = Column(Integer, primary_key=True)
    asset = Column(String, nullable=False, index=True)
    timeframe = Column(String, nullable=False, index=True)
    timestamp = Column(DateTime, nullable=False, index=True)
    open = Column(Float, nullable=False)
    high = Column(Float, nullable=False)
    low = Column(Float, nullable=False)
    close = Column(Float, nullable=False)
    volume = Column(Float, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class SupportResistanceLevel(Base):
    """Модель для уровней поддержки/сопротивления."""
    __tablename__ = "support_resistance_levels"
    
    id = Column(Integer, primary_key=True)
    asset = Column(String, nullable=False, index=True)
    timeframe = Column(String, nullable=False, index=True)
    level_type = Column(String, nullable=False)
    price = Column(Float, nullable=False)
    strength = Column(Float, nullable=False)
    touches = Column(Integer, nullable=False)
    detected_at = Column(DateTime, default=datetime.utcnow, index=True)


class Pattern(Base):
    """Модель для обнаруженных паттернов."""
    __tablename__ = "patterns"
    
    id = Column(Integer, primary_key=True)
    asset = Column(String, nullable=False, index=True)
    timeframe = Column(String, nullable=False, index=True)
    pattern_type = Column(String, nullable=False)
    pattern_direction = Column(String, nullable=False)
    neckline = Column(Float, nullable=True)
    head_price = Column(Float, nullable=True)
    target_price = Column(Float, nullable=True)
    completion_percentage = Column(Float, nullable=False)
    volume_confirmation = Column(Boolean, default=False)
    detected_at = Column(DateTime, default=datetime.utcnow, index=True)
    pattern_metadata = Column(JSON, nullable=True)


class Signal(Base):
    """Модель для торговых сигналов."""
    __tablename__ = "signals"
    
    id = Column(Integer, primary_key=True)
    asset = Column(String, nullable=False, index=True)
    timeframe = Column(String, nullable=False, index=True)
    signal_type = Column(String, nullable=False)
    strength = Column(String, nullable=False)
    timestamp = Column(DateTime, nullable=False, index=True)
    current_price = Column(Float, nullable=False)
    entry_price = Column(Float, nullable=False)
    stop_loss = Column(Float, nullable=False)
    take_profit = Column(JSON, nullable=True)
    indicators = Column(JSON, nullable=True)
    confidence = Column(Float, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    test_trade = Column(JSON, nullable=True)


class Trade(Base):
    """Закрытая сделка (журнал для анализа)."""
    __tablename__ = "trades"

    id = Column(Integer, primary_key=True)
    asset = Column(String, nullable=False, index=True)
    timeframe = Column(String, nullable=False, index=True)
    signal_type = Column(String, nullable=False)
    strength = Column(String, nullable=True)
    entry_price = Column(Float, nullable=False)
    exit_price = Column(Float, nullable=False)
    result = Column(String, nullable=False)
    confidence = Column(Float, nullable=True)
    risk_usd = Column(Float, nullable=True)
    qty = Column(Float, nullable=True)
    pnl_usd = Column(Float, nullable=True)
    pnl_rr = Column(Float, nullable=True)
    opened_at = Column(DateTime, nullable=True, index=True)
    closed_at = Column(DateTime, nullable=False, index=True)
    source = Column(String, nullable=False, default="tracker")
    notes = Column(Text, nullable=True)
    signal_snapshot = Column(JSON, nullable=True)


class Breakout(Base):
    """Модель для пробоев уровней."""
    __tablename__ = "breakouts"

    id = Column(Integer, primary_key=True)
    asset = Column(String, nullable=False, index=True)
    timeframe = Column(String, nullable=False, index=True)
    level_type = Column(String, nullable=False)
    level_price = Column(Float, nullable=False)
    level_strength = Column(Float, nullable=False)
    breakout_price = Column(Float, nullable=False)
    volume_confirmation = Column(Boolean, default=False)
    timestamp = Column(DateTime, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ActiveSignal(Base):
    """Активные сигналы (заменяет active_signals.json)."""
    __tablename__ = "active_signals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    asset = Column(String, nullable=False, index=True)
    timeframe = Column(String, nullable=False, index=True)
    signal_type = Column(String, nullable=False, index=True)
    status = Column(String, nullable=True, index=True)   # NULL = open
    added_at = Column(DateTime, default=datetime.utcnow, index=True)
    data = Column(JSON, nullable=False)                  # полный dict сигнала


class TelegramQuota(Base):
    """Дневные квоты рассылки (заменяет telegram_daily_sends.json)."""
    __tablename__ = "telegram_quota"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String, nullable=False, unique=True, index=True)
    count = Column(Integer, nullable=False, default=0)
    last_sent = Column(DateTime, nullable=True)
    day_iso = Column(String, nullable=False, index=True)


class AccumulationSignal(Base):
    """Журнал сигналов накопления: без него исход («памп позже» или нет)
    непроверяем — рассылка уходит в Telegram и не оставляет следа."""
    __tablename__ = "accumulation_signals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    asset = Column(String, nullable=False, index=True)
    detected_at = Column(DateTime, nullable=False, index=True)
    price = Column(Float, nullable=False)          # цена на момент сигнала
    zone_low = Column(Float, nullable=False)
    zone_high = Column(Float, nullable=False)
    score = Column(Float, nullable=True)           # аддитивный score детектора
    strength = Column(String, nullable=True)       # STRONG/MEDIUM/WEAK
    rsi = Column(Float, nullable=True)
    factors = Column(JSON, nullable=True)          # список сработавших факторов
    # NULL = ждём исхода; UP = закрытие выше зоны; DOWN = ниже; EXPIRED = 30 дней без пробоя
    status = Column(String, nullable=True, index=True)
    resolved_at = Column(DateTime, nullable=True)
    resolution_price = Column(Float, nullable=True)
    max_high = Column(Float, nullable=True)        # экстремумы за время ожидания
    min_low = Column(Float, nullable=True)
    last_checked_at = Column(DateTime, nullable=True)


class Database:
    """Класс для работы с базой данных."""

    def __init__(self, database_url: str):
        self.engine = create_engine(
            database_url,
            echo=False,
            # страховка для JSON-колонок: datetime/np-типы не роняют INSERT
            json_serializer=lambda obj: json.dumps(_json_safe(obj), ensure_ascii=False),
        )
        if database_url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def _set_wal(dbapi_conn, _record):
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.close()
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        logger.info(f"Database initialized: {database_url}")
    
    def get_session(self) -> Session:
        """Возвращает сессию базы данных."""
        return self.Session()
    
    def save_candles(self, asset: str, timeframe: str, df: pd.DataFrame):
        """Сохраняет свечи в базу данных."""
        session = self.get_session()
        try:
            for _, row in df.iterrows():
                candle = Candle(
                    asset=asset,
                    timeframe=timeframe,
                    timestamp=row["timestamp"],
                    open=row["open"],
                    high=row["high"],
                    low=row["low"],
                    close=row["close"],
                    volume=row["volume"]
                )
                session.merge(candle)
            session.commit()
            logger.debug(f"Saved {len(df)} candles for {asset}/{timeframe}")
        except Exception as e:
            session.rollback()
            logger.error(f"Error saving candles: {e}")
            raise
        finally:
            session.close()
    
    def get_candles(
        self,
        asset: str,
        timeframe: str,
        limit: Optional[int] = None
    ) -> pd.DataFrame:
        """Получает свечи из базы данных."""
        session = self.get_session()
        try:
            query = session.query(Candle).filter(
                Candle.asset == asset,
                Candle.timeframe == timeframe
            ).order_by(Candle.timestamp.desc())
            
            if limit:
                query = query.limit(limit)
            
            candles = query.all()
            
            if not candles:
                return pd.DataFrame()
            
            data = [{
                "timestamp": c.timestamp,
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume
            } for c in reversed(candles)]
            
            return pd.DataFrame(data)
        finally:
            session.close()
    
    def save_signal(self, signal_data: Dict[str, Any]):
        """Сохраняет торговый сигнал."""
        session = self.get_session()
        try:
            import numpy as np
            # Конвертируем numpy типы и bool в стандартные Python типы для JSON сериализации
            signal_data_copy = signal_data.copy()
            if "indicators" in signal_data_copy and isinstance(signal_data_copy["indicators"], dict):
                indicators = signal_data_copy["indicators"].copy()
                for key, value in indicators.items():
                    if isinstance(value, (bool, np.bool_)):
                        indicators[key] = bool(value)
                    elif isinstance(value, (np.integer, np.floating)):
                        indicators[key] = float(value) if isinstance(value, np.floating) else int(value)
                signal_data_copy["indicators"] = indicators
            
            # Конвертируем numpy типы в основных полях
            for key, value in signal_data_copy.items():
                if isinstance(value, (np.integer, np.floating)):
                    signal_data_copy[key] = float(value) if isinstance(value, np.floating) else int(value)
                elif isinstance(value, (bool, np.bool_)):
                    signal_data_copy[key] = bool(value)

            _SIGNAL_COLUMNS = {c.name for c in Signal.__table__.columns}
            signal_data_copy = {k: v for k, v in signal_data_copy.items() if k in _SIGNAL_COLUMNS}

            # Дедуп: тот же сигнал (asset+tf+type) за сегодня обновляем, а не плодим строки —
            # иначе цикл пересохраняет один сигнал каждую итерацию и статистика по таблице врёт
            today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            existing = (
                session.query(Signal)
                .filter(
                    Signal.asset == signal_data_copy.get("asset"),
                    Signal.timeframe == signal_data_copy.get("timeframe"),
                    Signal.signal_type == signal_data_copy.get("signal_type"),
                    Signal.created_at >= today_start,
                )
                .order_by(Signal.created_at.desc())
                .first()
            )
            if existing is not None:
                for key, value in signal_data_copy.items():
                    if key != "id":
                        setattr(existing, key, value)
                session.commit()
                logger.debug(
                    f"Signal updated (dedup): {signal_data.get('signal_type')} for {signal_data.get('asset')}"
                )
                return

            signal = Signal(**signal_data_copy)
            session.add(signal)
            session.commit()
            logger.info(f"Signal saved: {signal_data.get('signal_type')} for {signal_data.get('asset')}")
        except Exception as e:
            session.rollback()
            logger.error(f"Error saving signal: {e}")
            raise
        finally:
            session.close()
    
    def save_pattern(self, pattern_data: Dict[str, Any]):
        """Сохраняет обнаруженный паттерн."""
        session = self.get_session()
        try:
            pattern = Pattern(**pattern_data)
            session.add(pattern)
            session.commit()
            logger.info(f"Pattern saved: {pattern_data.get('pattern_type')} for {pattern_data.get('asset')}")
        except Exception as e:
            session.rollback()
            logger.error(f"Error saving pattern: {e}")
            raise
        finally:
            session.close()
    
    def save_levels(self, asset: str, timeframe: str, levels_data: Dict[str, Any]):
        """Сохраняет уровни поддержки/сопротивления."""
        session = self.get_session()
        try:
            for level_type in ["support_levels", "resistance_levels"]:
                levels = levels_data.get(level_type, [])
                for level in levels:
                    sr_level = SupportResistanceLevel(
                        asset=asset,
                        timeframe=timeframe,
                        level_type=level_type.replace("_levels", ""),
                        price=level["price"],
                        strength=level["strength"],
                        touches=level["touches"]
                    )
                    session.merge(sr_level)
            session.commit()
            logger.debug(f"Saved levels for {asset}/{timeframe}")
        except Exception as e:
            session.rollback()
            logger.error(f"Error saving levels: {e}")
            raise
        finally:
            session.close()
    
    def save_breakout(self, breakout_data: Dict[str, Any]):
        """Сохраняет пробой уровня."""
        session = self.get_session()
        try:
            breakout = Breakout(**breakout_data)
            session.add(breakout)
            session.commit()
            logger.info(f"Breakout saved: {breakout_data.get('level_type')} at {breakout_data.get('level_price')} for {breakout_data.get('asset')}")
        except Exception as e:
            session.rollback()
            logger.error(f"Error saving breakout: {e}")
            raise
        finally:
            session.close()

    def save_trade(self, trade_data: Dict[str, Any]) -> int:
        """Сохраняет закрытую сделку в журнал."""
        session = self.get_session()
        try:
            import numpy as np

            def _json_safe(obj: Any) -> Any:
                if isinstance(obj, dict):
                    return {k: _json_safe(v) for k, v in obj.items()}
                if isinstance(obj, list):
                    return [_json_safe(v) for v in obj]
                if isinstance(obj, datetime):
                    return obj.isoformat()
                if isinstance(obj, (np.integer, np.floating)):
                    return float(obj) if isinstance(obj, np.floating) else int(obj)
                if isinstance(obj, (bool, np.bool_)):
                    return bool(obj)
                return obj

            data = dict(trade_data)
            snap = data.pop("signal_snapshot", None)
            if snap is not None:
                snap = _json_safe(snap)

            closed_at = data.pop("closed_at", None) or datetime.utcnow()
            trade = Trade(
                asset=data["asset"],
                timeframe=data["timeframe"],
                signal_type=data["signal_type"],
                strength=data.get("strength"),
                entry_price=float(data["entry_price"]),
                exit_price=float(data["exit_price"]),
                result=data["result"],
                confidence=data.get("confidence"),
                risk_usd=data.get("risk_usd"),
                qty=data.get("qty"),
                pnl_usd=data.get("pnl_usd"),
                pnl_rr=data.get("pnl_rr"),
                opened_at=data.get("opened_at"),
                closed_at=closed_at,
                source=data.get("source") or "tracker",
                notes=data.get("notes"),
                signal_snapshot=snap,
            )
            session.add(trade)
            session.commit()
            tid = int(trade.id)
            logger.info(f"Trade saved: id={tid} {trade.asset} {trade.result}")
            return tid
        except Exception as e:
            session.rollback()
            logger.error(f"Error saving trade: {e}")
            raise
        finally:
            session.close()

    def get_trade_analytics(self, since: Optional[datetime] = None) -> Dict[str, Any]:
        """Агрегированная аналитика по закрытым сделкам из таблицы trades.

        since — учитывать только сделки, закрытые не раньше этого момента (UTC).
        """
        session = self.get_session()
        try:
            q = session.query(Trade)
            if since is not None:
                q = q.filter(Trade.closed_at >= since)
            trades = q.all()
            if not trades:
                return {"total": 0}

            total = len(trades)
            wins = sum(1 for t in trades if t.result in ("TP", "TSL", "MOM"))
            losses = sum(1 for t in trades if t.result == "SL")
            win_rate = wins / total * 100 if total else 0.0

            pnl_values = [t.pnl_usd for t in trades if t.pnl_usd is not None]
            rr_values = [t.pnl_rr for t in trades if t.pnl_rr is not None]

            def _group_stats(key_fn) -> Dict[str, Any]:
                groups: Dict[str, list] = {}
                for t in trades:
                    k = key_fn(t)
                    groups.setdefault(k, []).append(t)
                out = {}
                for k, ts in sorted(groups.items()):
                    w = sum(1 for t in ts if t.result in ("TP", "TSL", "MOM"))
                    out[k] = {
                        "total": len(ts),
                        "wins": w,
                        "losses": len(ts) - w,
                        "win_rate": round(w / len(ts) * 100, 1),
                        "pnl_usd": round(sum(t.pnl_usd for t in ts if t.pnl_usd), 2),
                    }
                return out

            def _conf_bucket(t: Trade) -> str:
                c = t.confidence or 0
                if c >= 0.85:
                    return "0.85+"
                if c >= 0.80:
                    return "0.80-0.85"
                if c >= 0.75:
                    return "0.75-0.80"
                return "<0.75"

            return {
                "total": total,
                "wins": wins,
                "losses": losses,
                "win_rate": round(win_rate, 1),
                "total_pnl_usd": round(sum(pnl_values), 2) if pnl_values else None,
                "avg_rr_on_wins": round(
                    sum(r for r in rr_values if r and r > 0) / max(1, sum(1 for r in rr_values if r and r > 0)), 2
                ) if rr_values else None,
                # Матожидание на сделку: среднее R по ВСЕМ сделкам, включая стопы.
                # Положительное — система зарабатывает, даже если win rate < 50%.
                "avg_rr_all": round(sum(rr_values) / len(rr_values), 2) if rr_values else None,
                "by_asset": _group_stats(lambda t: t.asset),
                "by_timeframe": _group_stats(lambda t: t.timeframe),
                "by_strength": _group_stats(lambda t: t.strength or "?"),
                "by_confidence": _group_stats(_conf_bucket),
                "by_direction": _group_stats(
                    lambda t: (t.signal_type or "?").upper()
                ),
            }
        finally:
            session.close()

    def get_trades(
        self,
        asset: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Возвращает закрытые сделки (новые первые)."""
        session = self.get_session()
        try:
            q = session.query(Trade).order_by(Trade.closed_at.desc())
            if asset:
                q = q.filter(Trade.asset == asset)
            if limit:
                q = q.limit(limit)
            rows = q.all()
            out: List[Dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "id": r.id,
                        "asset": r.asset,
                        "timeframe": r.timeframe,
                        "signal_type": r.signal_type,
                        "strength": r.strength,
                        "entry_price": r.entry_price,
                        "exit_price": r.exit_price,
                        "result": r.result,
                        "confidence": r.confidence,
                        "risk_usd": r.risk_usd,
                        "qty": r.qty,
                        "pnl_usd": r.pnl_usd,
                        "pnl_rr": r.pnl_rr,
                        "opened_at": r.opened_at.isoformat() if r.opened_at else None,
                        "closed_at": r.closed_at.isoformat() if r.closed_at else None,
                        "source": r.source,
                        "notes": r.notes,
                        "signal_snapshot": r.signal_snapshot,
                    }
                )
            return out
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Active signals
    # ------------------------------------------------------------------

    def add_active_signal(self, signal: dict) -> bool:
        """Добавляет сигнал в active_signals. Возвращает True если новый."""
        session = self.get_session()
        try:
            asset = signal.get("asset")
            tf = signal.get("timeframe")
            stype = signal.get("signal_type")
            exists = (
                session.query(ActiveSignal)
                .filter(
                    ActiveSignal.asset == asset,
                    ActiveSignal.timeframe == tf,
                    ActiveSignal.signal_type == stype,
                    ActiveSignal.status.is_(None),
                )
                .first()
            )
            if exists:
                return False
            now = datetime.utcnow()
            signal["added_at"] = now.isoformat()
            row = ActiveSignal(
                asset=asset,
                timeframe=tf,
                signal_type=stype,
                status=None,
                added_at=now,
                data=_json_safe(signal),
            )
            session.add(row)
            session.commit()
            return True
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def has_active_sell(self, asset: str) -> bool:
        session = self.get_session()
        try:
            return (
                session.query(ActiveSignal)
                .filter(
                    ActiveSignal.asset == asset,
                    ActiveSignal.signal_type == "SELL",
                    ActiveSignal.status.is_(None),
                )
                .first() is not None
            )
        finally:
            session.close()

    def has_active_buy(self, asset: str, exclude_tf: str = "") -> bool:
        session = self.get_session()
        try:
            q = session.query(ActiveSignal).filter(
                ActiveSignal.asset == asset,
                ActiveSignal.signal_type == "BUY",
                ActiveSignal.status.is_(None),
            )
            if exclude_tf:
                q = q.filter(ActiveSignal.timeframe != exclude_tf)
            return q.first() is not None
        finally:
            session.close()

    def get_open_signals(self) -> List[Dict[str, Any]]:
        """Возвращает все открытые сигналы; каждый dict содержит _db_id."""
        session = self.get_session()
        try:
            rows = (
                session.query(ActiveSignal)
                .filter(ActiveSignal.status.is_(None))
                .order_by(ActiveSignal.added_at.asc())
                .all()
            )
            result = []
            for row in rows:
                d = dict(row.data) if row.data else {}
                d["_db_id"] = row.id
                if not d.get("added_at") and row.added_at:
                    d["added_at"] = row.added_at.isoformat()
                result.append(d)
            return result
        finally:
            session.close()

    def update_active_signal(
        self,
        db_id: int,
        data: dict,
        status: Optional[str] = None,
    ) -> None:
        """Обновляет данные сигнала; если status задан — закрывает его."""
        session = self.get_session()
        try:
            row = session.query(ActiveSignal).filter(ActiveSignal.id == db_id).first()
            if row:
                row.data = _json_safe({k: v for k, v in data.items() if k != "_db_id"})
                if status is not None:
                    row.status = status
                session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Сигналы накопления (feedback loop для AccumulationDetector)
    # ------------------------------------------------------------------

    def add_accumulation_signal(self, sig: Dict[str, Any]) -> bool:
        """Сохраняет сигнал накопления. False — по активу уже есть неразрешённый."""
        session = self.get_session()
        try:
            asset = str(sig.get("asset") or "").upper()
            if not asset:
                return False
            exists = (
                session.query(AccumulationSignal)
                .filter(
                    AccumulationSignal.asset == asset,
                    AccumulationSignal.status.is_(None),
                )
                .first()
            )
            if exists:
                return False
            price = float(sig["current_price"])
            row = AccumulationSignal(
                asset=asset,
                detected_at=datetime.utcnow(),
                price=price,
                zone_low=float(sig["zone_low"]),
                zone_high=float(sig["zone_high"]),
                score=float(sig.get("confidence") or 0.0),
                strength=str(sig.get("strength") or ""),
                rsi=float(sig["rsi"]) if sig.get("rsi") is not None else None,
                factors=_json_safe(sig.get("signals") or []),
                status=None,
                max_high=price,
                min_low=price,
            )
            session.add(row)
            session.commit()
            return True
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def get_pending_accumulations(self) -> List[Dict[str, Any]]:
        """Неразрешённые сигналы накопления для проверки исхода."""
        session = self.get_session()
        try:
            rows = (
                session.query(AccumulationSignal)
                .filter(AccumulationSignal.status.is_(None))
                .order_by(AccumulationSignal.detected_at.asc())
                .all()
            )
            return [
                {
                    "id": r.id,
                    "asset": r.asset,
                    "detected_at": r.detected_at,
                    "price": r.price,
                    "zone_low": r.zone_low,
                    "zone_high": r.zone_high,
                    "strength": r.strength,
                    "max_high": r.max_high,
                    "min_low": r.min_low,
                }
                for r in rows
            ]
        finally:
            session.close()

    def update_accumulation_signal(
        self,
        db_id: int,
        max_high: Optional[float] = None,
        min_low: Optional[float] = None,
        status: Optional[str] = None,
        resolution_price: Optional[float] = None,
    ) -> None:
        """Обновляет экстремумы; если status задан — фиксирует исход."""
        session = self.get_session()
        try:
            row = session.query(AccumulationSignal).filter(AccumulationSignal.id == db_id).first()
            if row is None:
                return
            if max_high is not None:
                row.max_high = max(float(max_high), float(row.max_high or max_high))
            if min_low is not None:
                row.min_low = min(float(min_low), float(row.min_low or min_low))
            if status is not None:
                row.status = status
                row.resolved_at = datetime.utcnow()
                if resolution_price is not None:
                    row.resolution_price = float(resolution_price)
            row.last_checked_at = datetime.utcnow()
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def get_accumulation_stats(self) -> Dict[str, Any]:
        """Сводка исходов накоплений: калибровка «СИЛЬНОЕ/СРЕДНЕЕ» по факту."""
        session = self.get_session()
        try:
            rows = session.query(AccumulationSignal).all()
            out: Dict[str, Any] = {
                "total": len(rows), "pending": 0, "up": 0, "down": 0, "expired": 0,
                "by_strength": {},
            }
            for r in rows:
                key = {"UP": "up", "DOWN": "down", "EXPIRED": "expired"}.get(r.status or "", "pending")
                out[key] += 1
                st = (r.strength or "?").upper()
                bucket = out["by_strength"].setdefault(
                    st, {"pending": 0, "up": 0, "down": 0, "expired": 0}
                )
                bucket[key] += 1
            return out
        finally:
            session.close()

    def today_closed_count(self) -> int:
        """Количество сделок, закрытых сегодня."""
        session = self.get_session()
        try:
            today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            return session.query(Trade).filter(Trade.closed_at >= today_start).count()
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Telegram quota
    # ------------------------------------------------------------------

    def quota_can_send(self, key: str, max_per_day: int = 6, cooldown_hours: int = 2) -> bool:
        session = self.get_session()
        try:
            today = date.today().isoformat()
            row = (
                session.query(TelegramQuota)
                .filter(TelegramQuota.key == key, TelegramQuota.day_iso == today)
                .first()
            )
            if row is None:
                return True
            if row.count >= max_per_day:
                return False
            if row.last_sent and datetime.utcnow() - row.last_sent < timedelta(hours=cooldown_hours):
                return False
            return True
        finally:
            session.close()

    def quota_record(self, key: str) -> None:
        session = self.get_session()
        try:
            today = date.today().isoformat()
            row = (
                session.query(TelegramQuota)
                .filter(TelegramQuota.key == key, TelegramQuota.day_iso == today)
                .first()
            )
            if row:
                row.count += 1
                row.last_sent = datetime.utcnow()
            else:
                row = TelegramQuota(key=key, count=1, last_sent=datetime.utcnow(), day_iso=today)
                session.add(row)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def quota_count(self, key: str) -> int:
        session = self.get_session()
        try:
            today = date.today().isoformat()
            row = (
                session.query(TelegramQuota)
                .filter(TelegramQuota.key == key, TelegramQuota.day_iso == today)
                .first()
            )
            return row.count if row else 0
        finally:
            session.close()

