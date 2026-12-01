"""Утилиты для логирования.

Один набор хендлеров на корневом логгере на весь процесс. Раньше каждый
модуль создавал собственный RotatingFileHandler на один и тот же файл —
ротации затирали друг друга и строки терялись (в ротированных файлах
оставались записи только пары модулей).

ENV:
  LOG_LEVEL          (default INFO; DEBUG — построчные индикаторы по каждому активу)
  SCREENER_LOG_FILE  (путь к файлу лога; пустая строка — в файл не писать, напр. в тестах)
"""
import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

DEFAULT_LOG_FILE = "logs/screener.log"

_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
_configured = False
_lock = threading.Lock()


def _configure_root(log_file: str, level: str) -> None:
    global _configured
    with _lock:
        if _configured:
            return
        root = logging.getLogger()
        level_name = os.getenv("LOG_LEVEL", level).upper()
        root.setLevel(getattr(logging, level_name, logging.INFO))
        formatter = logging.Formatter(_FORMAT)

        target = os.getenv("SCREENER_LOG_FILE", log_file)
        if target:
            log_path = Path(target)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                log_path,
                maxBytes=10 * 1024 * 1024,
                backupCount=10,
                encoding="utf-8",
            )
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)

        # Консоль — только в интерактивном терминале: под launchd/nohup stderr
        # уходит в файл и дублировал бы весь лог без ротации
        if sys.stderr is not None and sys.stderr.isatty():
            console_handler = logging.StreamHandler()
            console_handler.setFormatter(formatter)
            root.addHandler(console_handler)

        # Сторонние библиотеки на INFO слишком шумные
        for noisy in ("urllib3", "ccxt", "asyncio"):
            logging.getLogger(noisy).setLevel(logging.WARNING)

        _configured = True


def setup_logger(name: str, log_file: str = DEFAULT_LOG_FILE, level: str = "INFO") -> logging.Logger:
    """Возвращает именованный логгер; хендлеры настраиваются один раз на корневом."""
    _configure_root(log_file, level)
    return logging.getLogger(name)
