import asyncio
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import storage
from .tester import measure_proxy_speed

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("vpn-speedtest")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

scheduler: Optional[AsyncIOScheduler] = None
_test_lock = asyncio.Lock()
_state: Dict[str, Any] = {
    "running": False,
    "last_run_started_at": None,
    "last_run_finished_at": None,
    "last_error": None,
    "next_run_at": None,
}


class ProxyIn(BaseModel):
    name: str = Field("", description="Friendly name")
    host: str = Field(..., min_length=1)
    port: int = Field(..., ge=1, le=65535)
    enabled: bool = True


class ConfigIn(BaseModel):
    interval_hours: float = Field(6, gt=0, le=168)
    test_url: str = Field("https://speed.cloudflare.com/__down")
    test_bytes: int = Field(10_000_000, ge=100_000, le=200_000_000)
    timeout_seconds: int = Field(30, ge=5, le=300)
    history_limit: int = Field(2000, ge=100, le=20000)
    proxies: List[ProxyIn] = Field(default_factory=list)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_scheduler() -> AsyncIOScheduler:
    global scheduler
    if scheduler is None:
        scheduler = AsyncIOScheduler(timezone="UTC")
    return scheduler


async def run_speed_tests(trigger: str = "manual", proxy_names: Optional[List[str]] = None) -> Dict[str, Any]:
    if _test_lock.locked():
        return {"status": "already_running"}

    async with _test_lock:
        cfg = storage.get_config()
        proxies = [p for p in cfg.get("proxies", []) if p.get("enabled", True)]
        if proxy_names:
            wanted = {n.lower() for n in proxy_names}
            proxies = [p for p in proxies if p["name"].lower() in wanted]

        _state["running"] = True
        _state["last_run_started_at"] = _utc_now()
        _state["last_error"] = None
        logger.info("Starting speed tests (%s) for %d proxies", trigger, len(proxies))
        results: List[Dict[str, Any]] = []

        if not proxies:
            _state["running"] = False
            _state["last_run_finished_at"] = _utc_now()
            _state["last_error"] = "No enabled proxies configured"
            _refresh_next_run()
            logger.warning("Speed test skipped: no enabled proxies configured")
            return {"status": "no_proxies", "count": 0, "results": []}

        try:
            for proxy in proxies:
                # Run blocking requests call in a thread so the event loop stays responsive.
                res = await asyncio.to_thread(
                    measure_proxy_speed,
                    proxy,
                    cfg["test_url"],
                    int(cfg["test_bytes"]),
                    int(cfg["timeout_seconds"]),
                )
                storage.add_result(res)
                results.append(res)
                logger.info(
                    "Proxy %s (%s:%s): %s",
                    proxy["name"],
                    proxy["host"],
                    proxy["port"],
                    f"{res['download_mbps']} Mbps" if res.get("success") else f"ERROR {res.get('error')}",
                )
        except Exception as e:
            _state["last_error"] = str(e)
            logger.exception("Speed test run failed")
        finally:
            _state["running"] = False
            _state["last_run_finished_at"] = _utc_now()
            _refresh_next_run()
        return {"status": "ok", "count": len(results), "results": results}


def _refresh_next_run() -> None:
    sched = _get_scheduler()
    job = sched.get_job("speedtest")
    _state["next_run_at"] = job.next_run_time.isoformat() if job and job.next_run_time else None


async def _scheduled_run() -> None:
    await run_speed_tests(trigger="scheduled")


def reschedule_from_config() -> None:
    cfg = storage.get_config()
    hours = float(cfg.get("interval_hours", 6))
    sched = _get_scheduler()
    trigger = IntervalTrigger(hours=hours)
    job = sched.get_job("speedtest")
    if job:
        sched.reschedule_job("speedtest", trigger=trigger)
    else:
        sched.add_job(
            _scheduled_run,
            trigger=trigger,
            id="speedtest",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
    # Ensure the job exists with the expected callable (handles upgrades/config changes)
    job = sched.get_job("speedtest")
    if job is None:
        sched.add_job(
            _scheduled_run,
            trigger=trigger,
            id="speedtest",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
    _refresh_next_run()
    logger.info("Scheduled speed tests every %s hours (next: %s)", hours, _state["next_run_at"])


app = FastAPI(title="VPN Speed Monitor", version="1.0.0")


@app.on_event("startup")
async def on_startup() -> None:
    storage.init_db()
    cfg = storage.get_config()
    # Enforce retention on startup (useful after upgrades or manual DB imports).
    storage.prune_results(int(cfg.get("history_limit", 2000)))
    sched = _get_scheduler()
    if not sched.running:
        sched.start()
    reschedule_from_config()
    # Run an initial test shortly after startup if there are proxies configured
    if any(p.get("enabled", True) for p in cfg.get("proxies", [])):
        asyncio.create_task(run_speed_tests(trigger="startup"))


@app.on_event("shutdown")
async def on_shutdown() -> None:
    sched = _get_scheduler()
    if sched.running:
        sched.shutdown(wait=False)


@app.get("/api/health")
async def health() -> Dict[str, Any]:
    return {"ok": True, "time": _utc_now()}


@app.get("/api/config")
async def get_config() -> Dict[str, Any]:
    return storage.get_config()


@app.put("/api/config")
async def put_config(payload: ConfigIn) -> Dict[str, Any]:
    cfg = storage.save_config(payload.model_dump())
    reschedule_from_config()
    # Apply retention immediately if the limit was lowered.
    storage.prune_results(int(cfg.get("history_limit", 2000)))
    return cfg


@app.post("/api/test")
async def trigger_test() -> Dict[str, Any]:
    if _test_lock.locked():
        raise HTTPException(status_code=409, detail="Test already running")
    asyncio.create_task(run_speed_tests(trigger="manual"))
    return {"status": "started"}


@app.get("/api/status")
async def status() -> Dict[str, Any]:
    _refresh_next_run()
    return dict(_state)


@app.get("/api/results")
async def get_results(
    limit: int = Query(200, ge=1, le=1000),
    proxy_name: Optional[str] = Query(None),
) -> List[Dict[str, Any]]:
    return storage.list_results(limit=limit, proxy_name=proxy_name)


@app.delete("/api/results")
async def delete_results(proxy_name: Optional[str] = Query(None)) -> Dict[str, Any]:
    if proxy_name:
        deleted = storage.delete_results_for_proxy(proxy_name)
        return {"status": "ok", "deleted": deleted, "proxy_name": proxy_name}
    deleted = storage.clear_all_results()
    return {"status": "ok", "deleted": deleted, "scope": "all"}


@app.get("/api/stats")
async def get_stats() -> Dict[str, Any]:
    cfg = storage.get_config()
    proxies = cfg.get("proxies", [])
    per_proxy = []
    for p in proxies:
        per_proxy.append(storage.stats_for_proxy(p["name"], limit=100))
    return {
        "generated_at": _utc_now(),
        "interval_hours": cfg.get("interval_hours"),
        "per_proxy": per_proxy,
    }


# -------- Home Assistant friendly endpoints --------

@app.get("/api/ha/summary")
async def ha_summary() -> Dict[str, Any]:
    """Compact summary intended for Home Assistant REST sensors."""
    latest = storage.latest_results_per_proxy()
    cfg = storage.get_config()
    proxies_cfg = {p["name"]: p for p in cfg.get("proxies", [])}
    summary: Dict[str, Any] = {}
    for r in latest:
        name = r["proxy_name"]
        summary[name] = {
            "name": name,
            "host": r["proxy_host"],
            "port": r["proxy_port"],
            "enabled": proxies_cfg.get(name, {}).get("enabled", True),
            "success": r["success"],
            "download_mbps": r["download_mbps"],
            "latency_ms": r["latency_ms"],
            "last_test": r["ts"],
            "error": r["error"],
        }
    # include configured proxies with no results yet
    for name, p in proxies_cfg.items():
        summary.setdefault(
            name,
            {
                "name": name,
                "host": p["host"],
                "port": p["port"],
                "enabled": p.get("enabled", True),
                "success": None,
                "download_mbps": None,
                "latency_ms": None,
                "last_test": None,
                "error": None,
            },
        )
    _refresh_next_run()
    return {
        "status": "ok",
        "updated_at": _utc_now(),
        "running": _state["running"],
        "next_run_at": _state["next_run_at"],
        "last_run_started_at": _state["last_run_started_at"],
        "last_run_finished_at": _state["last_run_finished_at"],
        "last_error": _state["last_error"],
        "interval_hours": cfg.get("interval_hours"),
        "proxies": summary,
    }


@app.get("/api/ha/proxy/{proxy_name}")
async def ha_proxy(proxy_name: str) -> Dict[str, Any]:
    rows = storage.list_results(limit=1, proxy_name=proxy_name)
    if not rows:
        raise HTTPException(status_code=404, detail="Proxy not found or no results yet")
    r = rows[0]
    st = storage.stats_for_proxy(proxy_name, limit=100)
    return {
        "name": proxy_name,
        "host": r["proxy_host"],
        "port": r["proxy_port"],
        "success": r["success"],
        "download_mbps": r["download_mbps"],
        "latency_ms": r["latency_ms"],
        "last_test": r["ts"],
        "error": r["error"],
        "avg_mbps": st["avg_mbps"],
        "max_mbps": st["max_mbps"],
        "min_mbps": st["min_mbps"],
        "samples": st["samples"],
    }


# -------- Static UI --------

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))
