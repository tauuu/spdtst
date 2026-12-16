import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import requests


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def measure_proxy_speed(proxy: Dict[str, Any], test_url: str, test_bytes: int, timeout_seconds: int) -> Dict[str, Any]:
    """Download test_bytes via a SOCKS5 proxy and return metrics.

    Uses a streaming GET so we can cap the amount downloaded. The configured
    test_url should accept a `bytes` query parameter (Cloudflare's endpoint does).
    """
    name = proxy["name"]
    host = proxy["host"]
    port = int(proxy["port"])
    proxy_url = f"socks5h://{host}:{port}"
    proxies = {"http": proxy_url, "https": proxy_url}

    # Cloudflare-style endpoint: https://speed.cloudflare.com/__down?bytes=N
    sep = "&" if "?" in test_url else "?"
    url = f"{test_url}{sep}bytes={int(test_bytes)}"

    started = time.perf_counter()
    status: Dict[str, Any] = {
        "ts": _utc_now(),
        "proxy_name": name,
        "proxy_host": host,
        "proxy_port": port,
        "success": False,
        "download_mbps": None,
        "latency_ms": None,
        "bytes_downloaded": 0,
        "elapsed_seconds": None,
        "error": None,
    }

    try:
        with requests.get(url, proxies=proxies, stream=True, timeout=timeout_seconds) as resp:
            resp.raise_for_status()
            first_byte_at: Optional[float] = None
            downloaded = 0
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                now = time.perf_counter()
                if first_byte_at is None:
                    first_byte_at = now
                    status["latency_ms"] = round((first_byte_at - started) * 1000, 2)
                downloaded += len(chunk)
                status["bytes_downloaded"] = downloaded
                if downloaded >= test_bytes:
                    break
            elapsed = time.perf_counter() - started
            status["elapsed_seconds"] = round(elapsed, 3)
            if elapsed > 0 and downloaded > 0:
                status["download_mbps"] = round((downloaded * 8 / 1_000_000) / elapsed, 3)
            status["success"] = downloaded > 0
            if not status["success"]:
                status["error"] = "No data received"
    except Exception as e:
        elapsed = time.perf_counter() - started
        status["elapsed_seconds"] = round(elapsed, 3)
        status["error"] = str(e)[:500]
        status["success"] = False
    return status
