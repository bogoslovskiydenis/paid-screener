"""API страницы «Результаты тестов» (подключается в shelves_web.py).

Только чтение, ничего не запускает и не пишет:
  * paper-тест — сделки и открытые сигналы из базы скринера (SQLite в режиме
    read-only) и из её бэкапов data/backup_*/screener.db;
  * бэктест сигналов — готовые файлы data/backtest*.json от backtest.py;
  * исследование стратегий — data/research_spot.json от research/spot_research.py.
"""
import asyncio
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from aiohttp import web

from src.utils.config import Settings
from src.utils.logger import setup_logger

logger = setup_logger(__name__)

ROOT = Path(__file__).parent
DATA_DIR = ROOT / "data"
PAGE_PATH = ROOT / "web" / "results.html"
RESEARCH_PATH = DATA_DIR / "research_spot.json"

# Поля сделки бэктеста, которые нужны странице (остальное — цены входа/стопа)
BACKTEST_FIELDS = [
    "date", "asset", "timeframe", "signal_type", "mode", "strength",
    "confidence", "htf", "outcome", "r", "bars",
]
_json_cache: Dict[Path, Tuple[float, Any]] = {}


def _load_json(path: Path) -> Any:
    mtime = path.stat().st_mtime
    hit = _json_cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    data = json.loads(path.read_text())
    _json_cache[path] = (mtime, data)
    return data


def _mtime_iso(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")


# ---------- Paper-тест ----------

def _live_db_path() -> Optional[Path]:
    url = Settings().database_url
    if not url.startswith("sqlite:///"):
        return None
    path = Path(url[len("sqlite:///"):])
    return path if path.is_absolute() else ROOT / path


def _connect_ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _paper_runs() -> List[Dict[str, Any]]:
    """Текущая база и бэкапы, в которых есть журнал сделок."""
    candidates: List[Tuple[str, str, Path]] = []
    live = _live_db_path()
    if live and live.exists():
        candidates.append(("live", "Текущий тест", live))
    for db in sorted(DATA_DIR.glob("backup_*/screener.db"), reverse=True):
        name = db.parent.name
        candidates.append((name, name.replace("backup_", "Бэкап "), db))

    runs = []
    for run_id, label, path in candidates:
        try:
            con = _connect_ro(path)
            try:
                count, first, last = con.execute(
                    "select count(*), min(closed_at), max(closed_at) from trades"
                ).fetchone()
            finally:
                con.close()
        except sqlite3.Error as exc:
            logger.info("Paper-прогон %s пропущен: %s", run_id, exc)
            continue
        if count or run_id == "live":
            runs.append({
                "id": run_id, "label": label, "trades": count,
                "from": (first or "")[:10], "to": (last or "")[:10], "path": path,
            })
    return runs


def _read_paper(path: Path) -> Dict[str, Any]:
    con = _connect_ro(path)
    try:
        trades = [
            {
                "date": (row["closed_at"] or "")[:10],
                "opened": (row["opened_at"] or "")[:16],
                "closed": (row["closed_at"] or "")[:16],
                "asset": row["asset"], "timeframe": row["timeframe"],
                "signal_type": (row["signal_type"] or "").upper(),
                "mode": row["mode"] or "score", "strength": row["strength"],
                "confidence": row["confidence"], "outcome": row["result"],
                "r": row["pnl_rr"], "usd": row["pnl_usd"],
                "entry": row["entry_price"], "exit": row["exit_price"],
                "in_budget": None if row["in_budget"] is None else bool(row["in_budget"]),
            }
            for row in con.execute(
                """select asset, timeframe, signal_type, strength, entry_price, exit_price,
                          result, confidence, pnl_usd, pnl_rr, opened_at, closed_at,
                          json_extract(signal_snapshot, '$.signal_label') as mode,
                          json_extract(signal_snapshot, '$.in_budget') as in_budget
                   from trades order by closed_at"""
            )
        ]
        open_signals = [
            {
                "added": (row["added_at"] or "")[:16],
                "asset": row["asset"], "timeframe": row["timeframe"],
                "signal_type": (row["signal_type"] or "").upper(),
                "mode": row["mode"] or "score", "confidence": row["confidence"],
                "entry": row["entry"], "stop": row["stop"], "tp1": row["tp1"],
                "risk_usd": row["risk_usd"],
                "in_budget": None if row["in_budget"] is None else bool(row["in_budget"]),
                "budget_reason": row["budget_reason"],
            }
            for row in con.execute(
                """select asset, timeframe, signal_type, added_at,
                          json_extract(data, '$.signal_label') as mode,
                          json_extract(data, '$.confidence') as confidence,
                          json_extract(data, '$.entry_price') as entry,
                          coalesce(json_extract(data, '$.trailed_sl'),
                                   json_extract(data, '$.stop_loss')) as stop,
                          json_extract(data, '$.take_profit[0].level') as tp1,
                          json_extract(data, '$.test_trade.risk_usd') as risk_usd,
                          json_extract(data, '$.in_budget') as in_budget,
                          json_extract(data, '$.budget_reason') as budget_reason
                   from active_signals where status is null order by added_at desc"""
            )
        ]
    finally:
        con.close()
    return {"trades": trades, "open": open_signals}


def _paper_payload(run_id: str) -> Dict[str, Any]:
    runs = _paper_runs()
    if not runs:
        raise RuntimeError("База скринера не найдена")
    run = next((r for r in runs if r["id"] == run_id), runs[0])
    payload = _read_paper(run["path"])
    payload["run"] = run["id"]
    payload["runs"] = [{k: v for k, v in r.items() if k != "path"} for r in runs]
    return payload


# ---------- Бэктест ----------

def _backtest_files() -> List[Dict[str, Any]]:
    files = []
    for path in sorted(DATA_DIR.glob("backtest*.json"), key=lambda p: -p.stat().st_mtime):
        if path.stat().st_size == 0:
            continue
        try:
            rows = _load_json(path)
        except (OSError, ValueError) as exc:
            logger.info("Файл бэктеста %s пропущен: %s", path.name, exc)
            continue
        # Формат backtest.py: список сделок с результатом в R
        if not isinstance(rows, list) or not rows or "r" not in rows[0]:
            continue
        dates = [str(row.get("date", ""))[:10] for row in rows]
        files.append({
            "file": path.name, "trades": len(rows), "saved": _mtime_iso(path),
            "from": min(dates), "to": max(dates),
            "timeframes": sorted({str(row.get("timeframe")) for row in rows}),
        })
    return files


def _backtest_payload(name: str) -> Dict[str, Any]:
    files = _backtest_files()
    if not files:
        raise RuntimeError("В data/ нет файлов backtest*.json с результатами")
    meta = next((f for f in files if f["file"] == name), files[0])
    rows = _load_json(DATA_DIR / meta["file"])
    compact = [
        [str(row.get("date", ""))[:10]] + [row.get(field) for field in BACKTEST_FIELDS[1:]]
        for row in rows
    ]
    return {"file": meta["file"], "files": files, "fields": BACKTEST_FIELDS, "rows": compact}


# ---------- Исследование ----------

def _research_payload() -> Dict[str, Any]:
    if not RESEARCH_PATH.exists():
        raise RuntimeError("Нет data/research_spot.json — запустите research/spot_research.py")
    data = _load_json(RESEARCH_PATH)
    return {"saved": _mtime_iso(RESEARCH_PATH), "args": data.get("args", {}), "results": data.get("results", {})}


# ---------- HTTP ----------

async def _respond(build, *args) -> web.Response:
    loop = asyncio.get_running_loop()
    try:
        payload = await loop.run_in_executor(None, build, *args)
    except Exception as exc:
        logger.warning("Ошибка страницы результатов (%s): %s", build.__name__, exc)
        return web.json_response({"error": str(exc)}, status=502)
    return web.json_response(payload)


async def handle_page(request: web.Request) -> web.Response:
    return web.FileResponse(PAGE_PATH, headers={"Cache-Control": "no-cache"})


async def handle_paper(request: web.Request) -> web.Response:
    return await _respond(_paper_payload, request.query.get("run", "live"))


async def handle_backtest(request: web.Request) -> web.Response:
    return await _respond(_backtest_payload, request.query.get("file", ""))


async def handle_research(request: web.Request) -> web.Response:
    return await _respond(_research_payload)


def register(app: web.Application) -> None:
    app.router.add_get("/results", handle_page)
    app.router.add_get("/api/results/paper", handle_paper)
    app.router.add_get("/api/results/backtest", handle_backtest)
    app.router.add_get("/api/results/research", handle_research)
