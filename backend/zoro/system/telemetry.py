from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
from typing import Any

import psutil
from pydantic import BaseModel

log = logging.getLogger(__name__)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class MemoryInfo(BaseModel):
    total: int
    used: int
    available: int
    percent: float


class DiskInfo(BaseModel):
    path: str
    total: int
    used: int
    free: int
    percent: float


class BatteryInfo(BaseModel):
    percent: float
    plugged_in: bool
    seconds_left: int | None


class GpuInfo(BaseModel):
    name: str
    utilization_percent: float
    memory_used_mb: float
    memory_total_mb: float
    temperature_c: float | None


class SystemMetrics(BaseModel):
    timestamp: float
    cpu_percent: float
    cpu_count: int
    memory: MemoryInfo
    disk: DiskInfo
    battery: BatteryInfo | None
    gpu: GpuInfo | None
    uptime_s: int
    process_rss: int


def system_drive() -> str:
    if sys.platform == "win32":
        return os.environ.get("SystemDrive", "C:") + "\\"
    return "/"


def collect_metrics(gpu: GpuInfo | None = None) -> SystemMetrics:
    """Snapshot of host metrics. cpu_percent is measured since the previous call."""
    vm = psutil.virtual_memory()
    drive = system_drive()
    du = psutil.disk_usage(drive)
    battery = _battery()
    return SystemMetrics(
        timestamp=time.time(),
        cpu_percent=psutil.cpu_percent(interval=None),
        cpu_count=psutil.cpu_count(logical=True) or 1,
        memory=MemoryInfo(total=vm.total, used=vm.used, available=vm.available, percent=vm.percent),
        disk=DiskInfo(path=drive, total=du.total, used=du.used, free=du.free, percent=du.percent),
        battery=battery,
        gpu=gpu,
        uptime_s=int(time.time() - psutil.boot_time()),
        process_rss=psutil.Process().memory_info().rss,
    )


def _battery() -> BatteryInfo | None:
    try:
        b = psutil.sensors_battery()
    except (AttributeError, NotImplementedError, OSError):
        return None
    if b is None:
        return None
    secs: int | None = None
    if isinstance(b.secsleft, int) and b.secsleft >= 0:
        secs = b.secsleft
    return BatteryInfo(percent=float(b.percent), plugged_in=bool(b.power_plugged), seconds_left=secs)


def query_nvidia_gpu(timeout_s: float = 3.0) -> GpuInfo | None:
    """Read the first NVIDIA GPU via nvidia-smi. Returns None when unavailable."""
    exe = shutil.which("nvidia-smi")
    if exe is None:
        return None
    try:
        out = subprocess.run(
            [
                exe,
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=True,
            creationflags=_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("nvidia-smi failed: %s", exc)
        return None
    return parse_nvidia_smi(out)


def parse_nvidia_smi(output: str) -> GpuInfo | None:
    line = next((ln for ln in output.splitlines() if ln.strip()), None)
    if line is None:
        return None
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 5:
        return None
    try:
        return GpuInfo(
            name=parts[0],
            utilization_percent=_num(parts[1]) or 0.0,
            memory_used_mb=_num(parts[2]) or 0.0,
            memory_total_mb=_num(parts[3]) or 0.0,
            temperature_c=_num(parts[4]),
        )
    except ValueError:
        return None


def _num(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None  # nvidia-smi prints "[N/A]" for unsupported fields


def as_event(metrics: SystemMetrics) -> dict[str, Any]:
    return {"type": "system.metrics", "data": metrics.model_dump(mode="json")}
