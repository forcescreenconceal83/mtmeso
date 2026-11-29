# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import time
from typing import Any

import psutil

from config.settings import settings

_BOOT_MONO = time.monotonic()


class SystemHealthMonitor:
    @staticmethod
    def collect_metrics() -> dict[str, Any]:
        try:
            cpu = float(psutil.cpu_percent(interval=None))
        except Exception:
            cpu = 0.0

        try:
            mem = float(psutil.virtual_memory().percent)
        except Exception:
            mem = 0.0

        try:
            data_dir = settings.DATA_DIR.resolve()
            data_dir.mkdir(parents=True, exist_ok=True)
            disk = float(psutil.disk_usage(str(data_dir)).percent)
        except Exception:
            disk = 0.0

        return {
            "cpu_percent": round(cpu, 1),
            "ram_percent": round(mem, 1),
            "disk_percent": round(disk, 1),
            "uptime_seconds": round(time.monotonic() - _BOOT_MONO, 1),
        }
