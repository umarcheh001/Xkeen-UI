"""Lightweight procfs readers and router-sized cache limits."""

from __future__ import annotations

from functools import lru_cache

MIB = 1024 * 1024
CACHE_IDLE_SECONDS = 120.0


def _parse_kib_value(line: str) -> int:
    parts = line.partition(":")[2].strip().split()
    if not parts:
        return 0
    try:
        value = max(0, int(parts[0]))
    except (TypeError, ValueError):
        return 0
    return value * 1024 if len(parts) > 1 and parts[1].lower() == "kb" else value


def read_process_rss_bytes() -> int:
    """Return physical resident memory, never VIRT/address-space size."""

    try:
        with open("/proc/self/status", "r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if line.startswith("VmRSS:"):
                    return _parse_kib_value(line)
    except OSError:
        return 0
    return 0


def read_system_memory_bytes() -> tuple[int, int]:
    """Return ``(MemTotal, MemAvailable)`` using procfs only."""

    values: dict[str, int] = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                key = line.partition(":")[0]
                if key in {"MemTotal", "MemAvailable", "MemFree", "Buffers", "Cached"}:
                    values[key] = _parse_kib_value(line)
    except OSError:
        return 0, 0

    total = max(0, values.get("MemTotal", 0))
    available = values.get("MemAvailable")
    if available is None:
        available = values.get("MemFree", 0) + values.get("Buffers", 0) + values.get("Cached", 0)
    return total, max(0, min(total, int(available or 0)))


@lru_cache(maxsize=1)
def _router_total_bytes() -> int:
    # Physical RAM does not change while the panel is running.
    return read_system_memory_bytes()[0]


def cache_budget_bytes(default_bytes: int, *, total_bytes: int | None = None) -> int:
    """Reserve less for reconstructible data on 256/512 MiB routers.

    Unknown RAM uses the conservative 512 MiB profile.
    """
    total = _router_total_bytes() if total_bytes is None else total_bytes
    divisor = 8 if 0 < total <= 256 * MIB else 4 if total <= 512 * MIB else 1
    return max(1, default_bytes // divisor)
