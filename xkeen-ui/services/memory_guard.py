"""Soft RSS budget for the long-running Xkeen UI process.

Python releases most objects through reference counting, so a Go-style GC
percentage is not a useful control here.  This guard combines earlier cyclic
GC with pressure-triggered cache eviction and ``malloc_trim`` where libc
supports it.  It deliberately does not impose RLIMIT_AS: a hard virtual-memory
limit is unreliable for Python and can turn a recoverable request into a
process crash.
"""

from __future__ import annotations

import gc
import sys
import threading
import time
from typing import Any, Callable, Mapping

from core.memory import MIB, read_process_rss_bytes, read_system_memory_bytes
from core.paths import UI_STATE_DIR
from services.ui_settings import load_settings


MEMORY_BUDGET_OPTIONS = frozenset({"auto", "128", "192", "256", "384", "512", "off"})
CHECK_INTERVAL_SECONDS = 15.0
ACTION_COOLDOWN_SECONDS = 60.0
PRESSURE_RATIO = 0.85

_DEFAULT_GC_THRESHOLDS = gc.get_threshold()
_LOW_MEMORY_GC_THRESHOLDS = (350, 7, 7)


def resolve_memory_budget_bytes(setting: Any, total_bytes: int) -> int | None:
    """Resolve a persisted preset to a soft byte budget."""

    mode = str(setting or "auto").strip().lower()
    if mode not in MEMORY_BUDGET_OPTIONS:
        mode = "auto"
    if mode == "off":
        return None
    if mode != "auto":
        return int(mode) * MIB

    if total_bytes <= 0:
        return 192 * MIB
    if total_bytes <= 256 * MIB:
        return 80 * MIB
    if total_bytes <= 512 * MIB:
        return 96 * MIB
    auto_mb = int(total_bytes // MIB) // 4
    return max(128, min(256, auto_mb)) * MIB


def _clear_runtime_caches() -> dict[str, int]:
    """Clear reconstructible payload caches without touching active jobs."""

    cleared: dict[str, int] = {}
    # Importing a missing service under pressure can increase RSS instead.
    xray_logs = sys.modules.get("services.xray_log_api")
    if xray_logs is not None:
        try:
            cleared["xray_logs"] = int(xray_logs.clear_log_cache())
        except Exception:
            pass
    mihomo_cache = sys.modules.get("services.mihomo_clash_cache")
    if mihomo_cache is not None:
        try:
            cleared["mihomo"] = int(mihomo_cache.get_shared_mihomo_clash_cache().clear())
        except Exception:
            pass
    inspector = sys.modules.get("services.mihomo_rule_provider_inspector")
    if inspector is not None:
        try:
            cleared["rule_providers"] = int(inspector.clear_rule_provider_inspector_cache())
        except Exception:
            pass
    geodat_cache = sys.modules.get("services.geodat.cache")
    if geodat_cache is not None:
        try:
            cleared["geodat"] = int(geodat_cache.clear_geodat_cache())
        except Exception:
            pass
    jsonio = sys.modules.get("utils.jsonio")
    if jsonio is not None:
        try:
            cleared["jsonc"] = int(jsonio.clear_jsonc_cache())
        except Exception:
            pass
    mihomo_egress = sys.modules.get("services.mihomo_egress_info")
    if mihomo_egress is not None:
        try:
            mihomo_egress.reset_mihomo_egress_info_cache()
            cleared["egress"] = 1
        except Exception:
            pass
    return cleared


def _prune_runtime_caches() -> dict[str, int]:
    """Drop only expired/idle data, without importing optional services."""
    pruned: dict[str, int] = {}
    for name, module_name, method in (
        ("mihomo", "services.mihomo_clash_cache", ""),
        ("rule_providers", "services.mihomo_rule_provider_inspector", "prune_rule_provider_inspector_cache"),
        ("geodat", "services.geodat.cache", "prune_geodat_cache"),
        ("jsonc", "utils.jsonio", "prune_jsonc_cache"),
    ):
        module = sys.modules.get(module_name)
        if module is None:
            continue
        try:
            count = (module.get_shared_mihomo_clash_cache().prune() if name == "mihomo"
                     else getattr(module, method)())
            if count:
                pruned[name] = int(count)
        except Exception:
            pass
    return pruned


def _malloc_trim() -> bool:
    """Ask glibc-compatible allocators to return unused arenas to the OS."""

    try:
        import ctypes

        trim = ctypes.CDLL(None).malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        return bool(trim(0))
    except (AttributeError, OSError, TypeError, ValueError):
        return False


class MemoryGuard:
    def __init__(
        self,
        *,
        ui_state_dir: str = UI_STATE_DIR,
        interval_seconds: float = CHECK_INTERVAL_SECONDS,
        cooldown_seconds: float = ACTION_COOLDOWN_SECONDS,
        settings_loader: Callable[..., Mapping[str, Any]] = load_settings,
        rss_reader: Callable[[], int] = read_process_rss_bytes,
        memory_reader: Callable[[], tuple[int, int]] = read_system_memory_bytes,
        cache_clearer: Callable[[], Mapping[str, int]] = _clear_runtime_caches,
        cache_pruner: Callable[[], Mapping[str, int]] = _prune_runtime_caches,
        collector: Callable[[], int] = gc.collect,
        trimmer: Callable[[], bool] = _malloc_trim,
        threshold_setter: Callable[[int, int, int], None] = gc.set_threshold,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ui_state_dir = ui_state_dir
        self.interval_seconds = max(1.0, float(interval_seconds))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._settings_loader = settings_loader
        self._rss_reader = rss_reader
        self._memory_reader = memory_reader
        self._cache_clearer = cache_clearer
        self._cache_pruner = cache_pruner
        self._collector = collector
        self._trimmer = trimmer
        self._threshold_setter = threshold_setter
        self._clock = clock
        self._wake = threading.Event()
        self._status_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_action_monotonic = float("-inf")
        self._gc_mode: str | None = None
        self._status: dict[str, Any] = {
            "enabled": False,
            "mode": "not_started",
            "budget_bytes": None,
            "rss_bytes": 0,
            "pressure": False,
            "collections": 0,
            "last_action_at": None,
            "last_reclaimed_bytes": 0,
        }

    def _memory_setting(self) -> str:
        try:
            settings = self._settings_loader(ui_state_dir=self.ui_state_dir)
            runtime = settings.get("runtime") if isinstance(settings, Mapping) else None
            raw = runtime.get("memoryBudget") if isinstance(runtime, Mapping) else "auto"
        except Exception:
            raw = "auto"
        mode = str(raw or "auto").strip().lower()
        return mode if mode in MEMORY_BUDGET_OPTIONS else "auto"

    def _apply_gc_mode(self, mode: str) -> None:
        next_mode = "off" if mode == "off" else "managed"
        if next_mode == self._gc_mode:
            return
        thresholds = _DEFAULT_GC_THRESHOLDS if next_mode == "off" else _LOW_MEMORY_GC_THRESHOLDS
        try:
            self._threshold_setter(*thresholds)
            self._gc_mode = next_mode
        except Exception:
            pass

    def check(self) -> dict[str, Any]:
        mode = self._memory_setting()
        total_bytes, available_bytes = self._memory_reader()
        rss_before = max(0, int(self._rss_reader() or 0))
        budget_bytes = resolve_memory_budget_bytes(mode, total_bytes)
        self._apply_gc_mode(mode)

        low_available_threshold = max(32 * MIB, min(64 * MIB, int(total_bytes * 0.10))) if total_bytes else 0
        over_process_budget = bool(budget_bytes and rss_before >= int(budget_bytes * PRESSURE_RATIO))
        low_system_memory = bool(low_available_threshold and available_bytes <= low_available_threshold)
        pressure = budget_bytes is not None and (over_process_budget or low_system_memory)
        now = float(self._clock())

        collected = 0
        trimmed = False
        cleared: Mapping[str, int] = {}
        reclaimed = 0
        rss_current = rss_before
        due = budget_bytes is not None and now - self._last_action_monotonic >= self.cooldown_seconds
        if due:
            try:
                cleared = self._cache_clearer() if pressure else self._cache_pruner()
            except Exception:
                cleared = {}
        acted = due and (pressure or any(cleared.values()))
        if acted:
            try:
                collected = max(0, int(self._collector() or 0))
            except Exception:
                collected = 0
            try:
                trimmed = bool(self._trimmer())
            except Exception:
                trimmed = False
            rss_after = max(0, int(self._rss_reader() or 0))
            rss_current = rss_after
            reclaimed = max(0, rss_before - rss_after)
            self._last_action_monotonic = now
            try:
                from core.logging import core_log

                core_log(
                    "warning" if pressure else "info",
                    "memory guard reclaimed runtime memory",
                    mode=mode,
                    rss_before=rss_before,
                    rss_after=rss_after,
                    budget_bytes=budget_bytes,
                    available_bytes=available_bytes,
                    collected=collected,
                    trimmed=trimmed,
                    cleared=dict(cleared),
                )
            except Exception:
                pass

        with self._status_lock:
            previous_collections = int(self._status.get("collections") or 0)
            previous_last_action = self._status.get("last_action_at")
            previous_reclaimed = int(self._status.get("last_reclaimed_bytes") or 0)
            self._status = {
                "enabled": budget_bytes is not None,
                "mode": mode,
                "budget_bytes": budget_bytes,
                "rss_bytes": rss_current,
                "system_available_bytes": available_bytes,
                "pressure": pressure,
                "collections": previous_collections + (1 if acted else 0),
                "last_action_at": int(time.time()) if acted else previous_last_action,
                "last_reclaimed_bytes": reclaimed if acted else previous_reclaimed,
                "last_collected_objects": collected if acted else 0,
                "malloc_trimmed": trimmed if acted else False,
                "cleared_caches": dict(cleared) if acted else {},
            }
            return dict(self._status)

    def status(self) -> dict[str, Any]:
        with self._status_lock:
            status = dict(self._status)
        try:
            status["rss_bytes"] = max(0, int(self._rss_reader() or status.get("rss_bytes") or 0))
        except Exception:
            pass
        return status

    def notify(self) -> None:
        self._wake.set()

    def _run(self) -> None:
        while True:
            try:
                self.check()
            except Exception:
                pass
            self._wake.wait(self.interval_seconds)
            self._wake.clear()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="xkeen-memory-guard", daemon=True)
        self._thread.start()


_guard_lock = threading.Lock()
_guard: MemoryGuard | None = None


def start_memory_guard(*, ui_state_dir: str = UI_STATE_DIR) -> MemoryGuard:
    global _guard
    with _guard_lock:
        if _guard is None:
            _guard = MemoryGuard(ui_state_dir=ui_state_dir)
        _guard.start()
        return _guard


def notify_memory_guard() -> None:
    with _guard_lock:
        guard = _guard
    if guard is not None:
        guard.notify()


def get_memory_guard_status() -> dict[str, Any]:
    with _guard_lock:
        guard = _guard
    if guard is not None:
        return guard.status()
    return {
        "enabled": False,
        "mode": "not_started",
        "budget_bytes": None,
        "rss_bytes": read_process_rss_bytes(),
        "pressure": False,
        "collections": 0,
        "last_action_at": None,
        "last_reclaimed_bytes": 0,
    }


__all__ = [
    "MEMORY_BUDGET_OPTIONS",
    "MemoryGuard",
    "get_memory_guard_status",
    "notify_memory_guard",
    "read_process_rss_bytes",
    "read_system_memory_bytes",
    "resolve_memory_budget_bytes",
    "start_memory_guard",
]
