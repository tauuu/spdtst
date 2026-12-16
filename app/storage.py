import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "app.db"

DEFAULT_CONFIG = {
    "interval_hours": 6,
    "test_url": "https://speed.cloudflare.com/__down",
    "test_bytes": 10_000_000,
    "timeout_seconds": 30,
    "history_limit": 2000,
    "proxies": [
        # {"name": "My VPN", "host": "127.0.0.1", "port": 1080, "enabled": True}
    ],
}

MAX_HISTORY_ROWS = 20000

_lock = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                proxy_name TEXT NOT NULL,
                proxy_host TEXT NOT NULL,
                proxy_port INTEGER NOT NULL,
                success INTEGER NOT NULL,
                download_mbps REAL,
                latency_ms REAL,
                bytes_downloaded INTEGER,
                elapsed_seconds REAL,
                error TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_results_ts ON results(ts DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_results_proxy ON results(proxy_name, ts DESC)")
        row = conn.execute("SELECT value FROM config WHERE id = 1").fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO config (id, value) VALUES (1, ?)",
                (json.dumps(DEFAULT_CONFIG),),
            )
        conn.commit()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def get_config() -> Dict[str, Any]:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT value FROM config WHERE id = 1").fetchone()
        if not row:
            return dict(DEFAULT_CONFIG)
        cfg = json.loads(row["value"])
    # merge defaults for forward compatibility
    merged = dict(DEFAULT_CONFIG)
    merged.update(cfg)
    merged["proxies"] = normalize_proxies(merged.get("proxies", []))
    return merged


def save_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    cleaned = {
        "interval_hours": max(0.0833, float(cfg.get("interval_hours", DEFAULT_CONFIG["interval_hours"]))),
        "test_url": str(cfg.get("test_url") or DEFAULT_CONFIG["test_url"]).strip(),
        "test_bytes": int(cfg.get("test_bytes") or DEFAULT_CONFIG["test_bytes"]),
        "timeout_seconds": max(5, int(cfg.get("timeout_seconds") or DEFAULT_CONFIG["timeout_seconds"])),
        "history_limit": int(cfg.get("history_limit") or DEFAULT_CONFIG["history_limit"]),
        "proxies": normalize_proxies(cfg.get("proxies", [])),
    }
    if cleaned["test_bytes"] < 100_000:
        cleaned["test_bytes"] = 100_000
    if cleaned["test_bytes"] > 200_000_000:
        cleaned["test_bytes"] = 200_000_000
    if cleaned["history_limit"] < 100:
        cleaned["history_limit"] = 100
    if cleaned["history_limit"] > MAX_HISTORY_ROWS:
        cleaned["history_limit"] = MAX_HISTORY_ROWS
    with _lock, _connect() as conn:
        conn.execute("UPDATE config SET value = ? WHERE id = 1", (json.dumps(cleaned),))
        conn.commit()
    return cleaned


def normalize_proxies(proxies: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not isinstance(proxies, list):
        return out
    seen = set()
    for p in proxies:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip()
        host = str(p.get("host") or "").strip()
        port_raw = p.get("port")
        enabled = bool(p.get("enabled", True))
        if not host or port_raw in (None, ""):
            continue
        try:
            port = int(port_raw)
        except (TypeError, ValueError):
            continue
        if port <= 0 or port > 65535:
            continue
        if not name:
            name = f"{host}:{port}"
        key = (name.lower(), host.lower(), port)
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "host": host, "port": port, "enabled": enabled})
    return out


def add_result(result: Dict[str, Any]) -> None:
    with _lock, _connect() as conn:
        conn.execute(
            """
            INSERT INTO results (
                ts, proxy_name, proxy_host, proxy_port, success, download_mbps,
                latency_ms, bytes_downloaded, elapsed_seconds, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                result.get("ts") or _utc_now(),
                result["proxy_name"],
                result["proxy_host"],
                int(result["proxy_port"]),
                1 if result.get("success") else 0,
                result.get("download_mbps"),
                result.get("latency_ms"),
                result.get("bytes_downloaded"),
                result.get("elapsed_seconds"),
                result.get("error"),
            ),
        )
        conn.commit()
    # Keep DB size bounded (defaults are safe even if config read fails for some reason)
    try:
        cfg = get_config()
        prune_results(int(cfg.get("history_limit") or DEFAULT_CONFIG["history_limit"]))
    except Exception:
        # Pruning is best-effort; the insert itself already succeeded.
        pass


def prune_results(limit: int) -> int:
    """Keep only the newest `limit` rows. Returns number of deleted rows."""
    limit = max(100, min(int(limit), MAX_HISTORY_ROWS))
    with _lock, _connect() as conn:
        cur = conn.execute(
            """
            DELETE FROM results
            WHERE id NOT IN (
                SELECT id FROM results ORDER BY ts DESC, id DESC LIMIT ?
            )
            """,
            (limit,),
        )
        conn.commit()
        return int(cur.rowcount or 0)


def list_results(limit: int = 200, proxy_name: Optional[str] = None) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit), 1000))
    with _lock, _connect() as conn:
        if proxy_name:
            rows = conn.execute(
                "SELECT * FROM results WHERE proxy_name = ? ORDER BY ts DESC, id DESC LIMIT ?",
                (proxy_name, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM results ORDER BY ts DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [_row_to_dict(r) for r in rows]


def list_proxy_names_from_results() -> List[str]:
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT proxy_name FROM results ORDER BY proxy_name COLLATE NOCASE"
        ).fetchall()
    return [str(r["proxy_name"]) for r in rows if r["proxy_name"]]


def delete_results_for_proxy(proxy_name: str) -> int:
    with _lock, _connect() as conn:
        cur = conn.execute("DELETE FROM results WHERE proxy_name = ?", (proxy_name,))
        conn.commit()
        return int(cur.rowcount or 0)


def clear_all_results() -> int:
    with _lock, _connect() as conn:
        cur = conn.execute("DELETE FROM results")
        conn.commit()
        return int(cur.rowcount or 0)


def latest_results_per_proxy() -> List[Dict[str, Any]]:
    with _lock, _connect() as conn:
        rows = conn.execute(
            """
            SELECT r.*
            FROM results r
            JOIN (
                SELECT proxy_name, MAX(id) AS max_id
                FROM results
                GROUP BY proxy_name
            ) t ON r.id = t.max_id
            ORDER BY r.proxy_name COLLATE NOCASE
            """
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def stats_for_proxy(proxy_name: str, limit: int = 50) -> Dict[str, Any]:
    rows = list_results(limit=limit, proxy_name=proxy_name)
    successful = [r for r in rows if r["success"] and r.get("download_mbps") is not None]
    if not successful:
        return {
            "proxy_name": proxy_name,
            "samples": len(rows),
            "successful_samples": 0,
            "avg_mbps": None,
            "max_mbps": None,
            "min_mbps": None,
            "avg_latency_ms": None,
            "last_success_ts": None,
        }
    speeds = [float(r["download_mbps"]) for r in successful]
    latencies = [float(r["latency_ms"]) for r in successful if r.get("latency_ms") is not None]
    return {
        "proxy_name": proxy_name,
        "samples": len(rows),
        "successful_samples": len(successful),
        "avg_mbps": round(sum(speeds) / len(speeds), 3),
        "max_mbps": round(max(speeds), 3),
        "min_mbps": round(min(speeds), 3),
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "last_success_ts": successful[0]["ts"],
    }


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["success"] = bool(d.get("success"))
    return d
