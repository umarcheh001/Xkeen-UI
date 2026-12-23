"""Verified, transactional installation of curated Xray/Mihomo releases."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import posixpath
import secrets
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import asdict
import re
from typing import Any, Callable
import zipfile

from services.core_profile_state import CoreProfileStateStore
from services.core_profile_state import _sync_core_file
from services.core_profiles import (
    CoreProfile,
    RouterPlatform,
    detect_router_platform,
    get_profile,
    list_profiles,
    profile_view,
    resolve_release,
)
from services.github_client import latest_release_tag
from services.io.atomic import _atomic_write_json


_VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")


def _version_numbers(value: str | None) -> tuple[int, int, int] | None:
    """The numeric x.y.z of a version or a tag: "Xray 26.9.9 (...)", "v26.3.27"."""
    match = _VERSION_RE.search(str(value or ""))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


class CoreInstallError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


_PHASE_PROGRESS = {
    "download": 8,
    "verify": 28,
    "backup": 42,
    "replace": 58,
    "preflight": 70,
    "restart": 82,
    "healthcheck": 94,
    "rollback": 96,
    "complete": 100,
    "rolled_back": 100,
}
_PHASE_LABELS = {
    "download": "Загрузка релиза",
    "verify": "Проверка контрольной суммы",
    "backup": "Резервное копирование текущего ядра",
    "replace": "Замена бинарного файла",
    "preflight": "Проверка конфигурации",
    "restart": "Перезапуск сервиса",
    "healthcheck": "Проверка работоспособности",
    "rollback": "Восстановление предыдущей версии",
    "complete": "Установка завершена",
    "rolled_back": "Откат завершён",
}
# A stale profile list may contain up to ten repositories. Revalidating each
# one more often than this would burn the anonymous GitHub API budget while a
# router is offline; explicit installation preparation still bypasses it.
_STALE_REVALIDATION_COOLDOWN_S = 900.0
# The list is rendered on every panel load. A verified release stays valid for
# hours; a release that cannot be installed yet (assets still uploading, no
# checksum) is looked at again sooner, but not on every load.
_RELEASE_CACHE_TTL_S = 6 * 3600.0
_UNAVAILABLE_RELEASE_CACHE_TTL_S = 900.0


class CoreInstaller:
    """Coordinates release resolution and an atomic install transaction."""

    def __init__(
        self,
        *,
        state_store: CoreProfileStateStore,
        binary_paths: dict[str, str],
        xray_configs_dir: str,
        mihomo_config_file: str,
        restart: Callable[..., Any],
        running_core: Callable[[], str | None],
        settled_core: Callable[[], tuple[Any, str | None]] | None = None,
        platform: RouterPlatform | None = None,
        release_resolver: Callable[..., dict[str, Any]] = resolve_release,
        downloader: Callable[..., bytes] | None = None,
        run_command: Callable[..., tuple[int, str]] | None = None,
        health_timeout_s: float = 10.0,
        resolve_timeout_s: float = 8.0,
        release_cache_ttl_s: float = _RELEASE_CACHE_TTL_S,
        latest_tag_resolver: Callable[..., str | None] = latest_release_tag,
        allow_first_install: Callable[[str], bool] | None = None,
    ):
        self.state_store = state_store
        self.binary_paths = {str(key): os.path.abspath(str(value)) for key, value in binary_paths.items()}
        self.xray_configs_dir = str(xray_configs_dir)
        self.mihomo_config_file = str(mihomo_config_file)
        self.restart = restart
        self.running_core = running_core
        # ``services.cores.settled_core_owner``: the engine owning the service
        # once a hand-off is over.  ``running_core`` stays the plain snapshot
        # the health check samples in a tight loop.
        self.settled_core = settled_core
        self.platform = platform or detect_router_platform()
        self.release_resolver = release_resolver
        self.downloader = downloader or self._download
        self.run_command = run_command or self._run_command
        self.health_timeout_s = max(0.1, float(health_timeout_s))
        self.resolve_timeout_s = max(1.0, float(resolve_timeout_s))
        self.release_cache_ttl_s = max(0.0, float(release_cache_ttl_s))
        self.unavailable_cache_ttl_s = min(self.release_cache_ttl_s, _UNAVAILABLE_RELEASE_CACHE_TTL_S)
        self.latest_tag_resolver = latest_tag_resolver
        self.allow_first_install = allow_first_install
        self._plans: dict[str, dict[str, Any]] = {}
        self._operations: dict[str, dict[str, Any]] = {}
        self._stale_revalidation_until: dict[str, float] = {}
        self._guard = threading.RLock()
        self._busy = False

    def selected_profile_id(
        self,
        engine_id: str,
        *,
        detected_version: str | None = None,
        releases: dict[str, dict[str, Any]] | None = None,
    ) -> str:
        """The source the panel installs from.

        Until the owner picks one, it is the source the core came from: the
        recorded one, or, for a core put there by XKeen, the channel whose
        builds match the version on the router.
        """
        state = self.state_store.get(engine_id)
        selected = str(state.get("selected_profile_id") or "official")
        if state.get("selected_explicit"):
            return selected
        installed = state.get("installed_profile_id")
        if installed:
            try:
                return get_profile(engine_id, str(installed)).profile_id
            except ValueError:
                return selected
        channel = next((item for item in list_profiles(engine_id) if item.channel_of == selected), None)
        if channel is None:
            return selected
        if detected_version is None:
            detected_version = self._read_binary_version(engine_id)
        # Mihomo pre-releases report a build, not a number: "alpha-94b13ae".
        if "alpha" in str(detected_version or "").lower():
            return channel.profile_id
        running = _version_numbers(detected_version)
        # Reuse what the page has already resolved: during a GitHub outage
        # every extra resolve is one more failing request.
        stable = (releases or {}).get(selected) or self._resolve(get_profile(engine_id, selected))
        stable_tag = stable.get("stable", {}).get("tag") if stable.get("installable") else None
        stable_numbers = _version_numbers(stable_tag)
        if running and stable_numbers and running > stable_numbers:
            return channel.profile_id
        return selected

    def profiles(self, engine_id: str) -> dict[str, Any]:
        state = self.state_store.get(engine_id)
        state["detected_version"] = self._read_binary_version(engine_id)
        installed = state.get("installed_profile_id")
        releases = {profile.profile_id: self._resolve(profile) for profile in list_profiles(engine_id)}
        selected = self.selected_profile_id(engine_id, detected_version=state["detected_version"], releases=releases)
        state["selected_profile_id"] = selected
        items = [
            {**profile_view(profile), "selected": profile.profile_id == selected, "installed": profile.profile_id == installed, "release": self._public_release(releases[profile.profile_id])}
            for profile in list_profiles(engine_id)
        ]
        return {"engine_id": engine_id, "platform": asdict(self.platform), "profiles": items, "state": state}

    def select(self, engine_id: str, profile_id: str) -> dict[str, Any]:
        return self.state_store.set_selected(engine_id, profile_id)

    def prepare(self, engine_id: str) -> dict[str, Any]:
        profile = get_profile(engine_id, self.selected_profile_id(engine_id))
        target = self.binary_paths.get(engine_id)
        first_install = bool(target and not os.path.lexists(target))
        inactive_install = False
        if first_install:
            self._require_absent(engine_id)
        else:
            try:
                self._require_active(engine_id)
            except CoreInstallError as exc:
                if exc.code != "inactive_core":
                    raise
                self._require_inactive(engine_id)
                inactive_install = True
        # The profile chooser has already resolved and verified release
        # metadata (including SHA-256). Reuse that cache for the short-lived
        # confirmation plan instead of repeating a GitHub lookup after every
        # source selection. Expired entries still follow `_resolve`'s normal
        # tag/revalidation policy before they can be used.
        release = self._resolve(profile)
        if not release.get("installable"):
            reason = str(release.get("reason") or "release_unavailable")
            raise CoreInstallError(reason, self._reason_message(reason))
        confirmation_id = secrets.token_urlsafe(18)
        plan = {
            "confirmation_id": confirmation_id,
            "engine_id": engine_id,
            "first_install": first_install,
            "inactive_install": inactive_install,
            "profile": profile_view(profile),
            "release": release,
            "created_at": time.time(),
            "expires_at": time.time() + 300,
        }
        with self._guard:
            self._plans[confirmation_id] = plan
        return self._public_plan(plan)

    def apply(self, engine_id: str, confirmation_id: str) -> dict[str, Any]:
        with self._guard:
            plan = self._plans.get(str(confirmation_id))
            if not plan or plan.get("engine_id") != engine_id or float(plan.get("expires_at", 0)) < time.time():
                raise CoreInstallError("confirmation_expired", "Подтверждение устарело. Подготовьте установку заново.")
            if plan.get("first_install"):
                self._require_absent(engine_id)
            elif plan.get("inactive_install"):
                self._require_inactive(engine_id)
            else:
                self._require_active(engine_id)
            if self._busy:
                raise CoreInstallError("operation_in_progress", "Установка другого ядра уже выполняется.")
            self._busy = True
            self._plans.pop(str(confirmation_id), None)
            operation_id = secrets.token_urlsafe(18)
            self._operations[operation_id] = {
                "operation_id": operation_id,
                "engine_id": engine_id,
                "first_install": bool(plan.get("first_install")),
                "inactive_install": bool(plan.get("inactive_install")),
                "status": "running",
                "phase": "download",
                "phase_label": _PHASE_LABELS["download"],
                "progress": _PHASE_PROGRESS["download"],
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "error": None,
                "started_at": time.time(),
                "finished_at": None,
            }
        thread = threading.Thread(target=self._run, args=(operation_id, plan), daemon=True, name=f"core-install-{engine_id}")
        thread.start()
        return {"operation_id": operation_id, "status": "running"}

    def status(self, engine_id: str, operation_id: str | None = None) -> dict[str, Any]:
        with self._guard:
            if operation_id:
                operation = self._operations.get(str(operation_id))
                if operation and operation.get("engine_id") == engine_id:
                    return dict(operation)
                raise CoreInstallError("operation_not_found", "Операция установки не найдена.")
            candidates = [item for item in self._operations.values() if item.get("engine_id") == engine_id]
            if candidates:
                return dict(max(candidates, key=lambda item: float(item.get("started_at") or 0)))
        state = self.state_store.get(engine_id)
        return {
            "operation_id": state.get("last_operation_id"),
            "engine_id": engine_id,
            "status": state.get("last_status", "idle"),
            "phase": state.get("last_phase", "idle"),
            "phase_label": state.get("last_phase_label", _PHASE_LABELS.get(state.get("last_phase"), "Ожидание установки")),
            "progress": state.get("last_progress", 0),
            "error": state.get("last_error"),
        }

    def _resolve(self, profile: CoreProfile, *, fresh: bool = False) -> dict[str, Any]:
        cache_key = f"{profile.engine_id}:{profile.profile_id}:{self.platform.machine}:{self.platform.opkg_arch}:{self.platform.endianness}"
        if not fresh:
            recent = self.state_store.get_release_cache(cache_key, max_age_s=self.unavailable_cache_ttl_s)
            if recent is not None:
                return recent
            cached = self.state_store.get_release_cache(cache_key, max_age_s=self.release_cache_ttl_s)
            if cached is not None and cached.get("installable"):
                return cached
        stale_cached = self.state_store.get_release_cache(cache_key, max_age_s=0, allow_stale=True)
        has_verified_stale = isinstance(stale_cached, dict) and bool(stale_cached.get("installable"))
        if not fresh and has_verified_stale:
            now = time.monotonic()
            with self._guard:
                retry_after = self._stale_revalidation_until.get(cache_key, 0.0)
                if now < retry_after:
                    return {**stale_cached, "stale": True}
                self._stale_revalidation_until[cache_key] = now + _STALE_REVALIDATION_COOLDOWN_S
            if self._stable_tag_unchanged(profile, stale_cached):
                confirmed = {**stale_cached, "stale": False, "fetched_at": time.time()}
                self.state_store.set_release_cache(cache_key, confirmed)
                return confirmed
        release = self.release_resolver(profile, self.platform, timeout_s=self.resolve_timeout_s)
        reason = str(release.get("reason") or "")
        if release.get("installable"):
            self.state_store.set_release_cache(cache_key, release)
        elif reason == "github_unavailable":
            if has_verified_stale:
                return {**stale_cached, "stale": True}
        elif reason != "unsupported_arch":
            self.state_store.set_release_cache(cache_key, release)
        return release

    def _stable_tag_unchanged(self, profile: CoreProfile, cached: dict[str, Any]) -> bool:
        """Confirm a cached stable release by its tag, without a GitHub API request."""
        if profile.release_policy != "stable_only":
            return False
        stable = cached.get("stable")
        cached_tag = str(stable.get("tag") or "").strip() if isinstance(stable, dict) else ""
        if not cached_tag:
            return False
        try:
            latest_tag = self.latest_tag_resolver(profile.repo, timeout=self.resolve_timeout_s)
        except Exception:  # noqa: BLE001 - any failure means "ask the API as before"
            return False
        return bool(latest_tag) and str(latest_tag).strip() == cached_tag

    @staticmethod
    def _public_release(release: dict[str, Any]) -> dict[str, Any]:
        value = dict(release)
        checksum = value.get("checksum")
        if isinstance(checksum, dict):
            value["checksum"] = {"sha256": checksum.get("sha256"), "name": checksum.get("name")}
        return value

    def _public_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {
            "confirmation_id": plan["confirmation_id"],
            "engine_id": plan["engine_id"],
            "first_install": bool(plan.get("first_install")),
            "inactive_install": bool(plan.get("inactive_install")),
            "profile": plan["profile"],
            "release": self._public_release(plan["release"]),
            "expires_at": plan["expires_at"],
        }

    def _require_absent(self, engine_id: str) -> None:
        if self.allow_first_install is not None and not self.allow_first_install(engine_id):
            raise CoreInstallError("module_unavailable", "Модуль управления ядром выключен или недоступен.")
        target = self.binary_paths.get(engine_id)
        if not target or os.path.lexists(target):
            raise CoreInstallError("core_already_installed", "Состояние ядра изменилось. Повторите установку.")
        if self.settled_core is not None:
            runtime, active = self.settled_core()
            if getattr(runtime, "switching", False):
                raise CoreInstallError("core_switching", "Идёт смена ядра. Повторите позже.")
        else:
            active = self.running_core()
        if active == engine_id:
            raise CoreInstallError("core_already_running", "Ядро уже работает. Повторите проверку.")

    def _require_active(self, engine_id: str) -> None:
        if engine_id not in {"xray", "mihomo"}:
            raise CoreInstallError("invalid_engine", "Неизвестное ядро.")
        switching = False
        try:
            if self.settled_core is not None:
                runtime, active = self.settled_core()
                switching = bool(getattr(runtime, "switching", False))
            else:
                active = self.running_core()
        except Exception:
            active = None
        if switching and active is None:
            raise CoreInstallError(
                "core_switching",
                "Сейчас запущены оба ядра — идёт смена ядра. Повторите через несколько секунд.",
            )
        if active != engine_id:
            raise CoreInstallError("inactive_core", "Устанавливать можно только активное ядро.")

    def _require_inactive(self, engine_id: str) -> None:
        """Установка в неактивное ядро: службой должно владеть второе ядро.

        Отделено от ``_require_active``: сообщения разные, потому что и причины
        разные — смена ядра, уже запущенное целевое ядро и полное отсутствие
        запущенных ядер требуют разных действий от оператора.
        """
        if self.settled_core is not None:
            runtime, active = self.settled_core()
            if getattr(runtime, "switching", False):
                raise CoreInstallError("core_switching", "Идёт смена ядра. Повторите установку через несколько секунд.")
            if runtime and runtime.has(engine_id):
                raise CoreInstallError("core_switching", "Ядро уже запущено. Обновите состояние и повторите установку.")
        else:
            active = self.running_core()
        other = self._other_engine(engine_id)
        if active == other:
            return
        if active is None:
            raise CoreInstallError("inactive_core", "Не запущено ни одного ядра. Сначала запустите ядро, затем повторите установку.")
        raise CoreInstallError("core_switching", "Состояние ядра изменилось. Повторите установку.")

    @staticmethod
    def _reason_message(reason: str) -> str:
        return {
            "asset_missing": "Для архитектуры роутера нет подходящего asset.",
            "checksum_missing": "Релиз не содержит обязательную контрольную сумму.",
            "unsupported_arch": "Архитектура роутера не поддерживается этим профилем.",
            "github_unavailable": "GitHub недоступен. Попробуйте позже.",
            "invalid_release": "Последний релиз не является стабильным проверенным релизом.",
        }.get(reason, "Релиз источника недоступен для установки.")

    def _set_operation(self, operation_id: str, **changes: Any) -> None:
        with self._guard:
            self._operations[operation_id].update(changes)

    def _phase(self, operation_id: str, engine_id: str, phase: str, *, progress_override: int | None = None) -> None:
        progress = _PHASE_PROGRESS.get(phase, 0) if progress_override is None else progress_override
        phase_label = _PHASE_LABELS.get(phase, phase)
        self._set_operation(operation_id, phase=phase, phase_label=phase_label, progress=progress)
        self.state_store.set_runtime(
            engine_id,
            status="running",
            phase=phase,
            error=None,
            operation_id=operation_id,
            progress=progress,
            phase_label=phase_label,
        )

    def _run(self, operation_id: str, plan: dict[str, Any]) -> None:
        engine_id = str(plan["engine_id"])
        profile = get_profile(engine_id, str(plan["profile"]["profile_id"]))
        release = plan["release"]
        target = self.binary_paths.get(engine_id)
        backup_dir = os.path.join(self.state_store.root, "backups", operation_id)
        backup_target = os.path.join(backup_dir, profile.binary_name)
        prior_state = self.state_store.snapshot()
        had_backup = False
        replaced = False
        first_identity = None
        first_install = bool(plan.get("first_install"))
        inactive_install = bool(plan.get("inactive_install"))
        current_phase = "download"
        try:
            if not target:
                raise CoreInstallError("binary_path_missing", "Не найден путь к бинарному файлу ядра.")
            current_phase = "download"
            self._phase(operation_id, engine_id, "download")
            # Прогресс имеет всего 20 различимых значений, а on_progress зовётся
            # на каждые 64 КБ: на ядре в 200 МБ это 3200 вызовов, каждый из
            # которых берёт _guard. Пишем только когда процент изменился.
            last_progress = [-1]

            def on_download_progress(done: int, total: int) -> None:
                progress = 8 + min(19, int(20 * done / total)) if total > 0 else 8
                if progress == last_progress[0]:
                    return
                last_progress[0] = progress
                self._set_operation(operation_id, downloaded_bytes=done, total_bytes=total, progress=progress)

            if self.downloader == self._download:
                payload = self.downloader(str(release["asset"]["url"]), timeout_s=self.resolve_timeout_s, on_progress=on_download_progress)
            else:
                payload = self.downloader(str(release["asset"]["url"]), timeout_s=self.resolve_timeout_s)
            if not isinstance(payload, (bytes, bytearray)):
                raise CoreInstallError("download_failed", "Источник вернул некорректный файл.")
            current_phase = "verify"
            self._phase(operation_id, engine_id, "verify")
            expected = str(release["checksum"]["sha256"]).lower()
            actual = hashlib.sha256(bytes(payload)).hexdigest().lower()
            if actual != expected:
                raise CoreInstallError("checksum_mismatch", "Контрольная сумма файла не совпала.")
            binary = self._extract(bytes(payload), str(release["asset"]["name"]), profile.binary_name)
            if not binary:
                raise CoreInstallError("binary_missing", "В архиве нет бинарного файла ядра.")
            if first_install:
                self._require_absent(engine_id)
            elif inactive_install:
                self._require_inactive(engine_id)
            else:
                self._require_active(engine_id)
            current_phase = "backup"
            self._phase(operation_id, engine_id, "backup")
            os.makedirs(backup_dir, exist_ok=True)
            _atomic_write_json(os.path.join(backup_dir, "state.json"), prior_state, mode=0o600, sync=_sync_core_file)
            if os.path.exists(target):
                shutil.copy2(target, backup_target)
                had_backup = True
            current_phase = "replace"
            self._phase(operation_id, engine_id, "replace")
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            fd, temp_path = tempfile.mkstemp(prefix=os.path.basename(target) + ".", suffix=".new", dir=os.path.dirname(target) or ".")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(binary)
                    handle.flush()
                    _sync_core_file(handle.fileno())
                try:
                    os.chmod(temp_path, 0o755)
                except OSError:
                    pass
                if engine_id == "xray":
                    current_phase = "preflight"
                    self._phase(operation_id, engine_id, current_phase, progress_override=58)
                    self._preflight_xray_candidate(temp_path, active=not (first_install or inactive_install))
                    current_phase = "replace"
                    self._phase(operation_id, engine_id, current_phase, progress_override=70)
                if first_install or inactive_install:
                    if engine_id != "xray":
                        current_phase = "preflight"
                        self._phase(operation_id, engine_id, current_phase, progress_override=58)
                        code, _ = self.run_command([temp_path, "-v"], timeout_s=self.resolve_timeout_s)
                        if int(code) != 0:
                            raise CoreInstallError("preflight_failed", "Ядро не прошло проверку версии.")
                    if first_install:
                        self._require_absent(engine_id)
                    else:
                        self._require_inactive(engine_id)
                    current_phase = "replace"
                    self._phase(operation_id, engine_id, current_phase, progress_override=70)
                    if first_install:
                        first_identity = os.stat(temp_path)
                        os.link(temp_path, target)
                    else:
                        os.replace(temp_path, target)
                    replaced = True
                else:
                    self._require_active(engine_id)
                    os.replace(temp_path, target)
            finally:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
            replaced = True
            if first_install:
                if first_identity is None or not os.path.samestat(first_identity, os.stat(target)):
                    raise CoreInstallError("core_changed", "Файл ядра изменился во время установки.")
                if self._is_core_running(engine_id):
                    raise CoreInstallError("core_already_running", "Ядро запустилось во время установки; проверьте его состояние.")
            if not first_install and not inactive_install:
                if engine_id != "xray":
                    current_phase = "preflight"
                    self._phase(operation_id, engine_id, current_phase)
                    code, _ = self.run_command(self._preflight_command(engine_id, target), timeout_s=self.resolve_timeout_s)
                    if int(code) != 0:
                        raise CoreInstallError("preflight_failed", "Конфигурация не прошла проверку перед установкой.")
                current_phase = "restart"
                self._phase(operation_id, engine_id, current_phase)
                self._require_active(engine_id)
                self._restart()
                current_phase = "healthcheck"
                self._phase(operation_id, engine_id, current_phase)
                deadline = time.monotonic() + self.health_timeout_s
                observed_core = None
                while True:
                    observed_core = self.running_core()
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
                if observed_core != engine_id:
                    raise CoreInstallError("healthcheck_failed", "Ядро не прошло проверку после перезапуска.")
            self.state_store.set_installed(
                engine_id,
                profile_id=profile.profile_id,
                release_tag=str(release["stable"]["tag"]),
                asset_name=str(release["asset"]["name"]),
            )
            self.state_store.set_runtime(
                engine_id,
                status="succeeded",
                phase="complete",
                error=None,
                operation_id=operation_id,
                progress=100,
                phase_label=_PHASE_LABELS["complete"],
            )
            shutil.rmtree(backup_dir, ignore_errors=True)
            self._set_operation(
                operation_id,
                status="succeeded",
                phase="complete",
                phase_label=_PHASE_LABELS["complete"],
                progress=100,
                finished_at=time.time(),
                error=None,
            )
        except Exception as exc:
            error = exc.message if isinstance(exc, CoreInstallError) else "Не удалось завершить установку ядра."
            if (first_install or inactive_install) and replaced:
                error = f"{error} Файл ядра сохранён; проверьте его состояние."
                self._set_operation(operation_id, status="failed", phase=current_phase, phase_label=_PHASE_LABELS.get(current_phase, current_phase), progress=_PHASE_PROGRESS.get(current_phase, 0), finished_at=time.time(), error=error)
                self.state_store.set_runtime(engine_id, status="failed", phase=current_phase, error=error, operation_id=operation_id, progress=_PHASE_PROGRESS.get(current_phase, 0), phase_label=_PHASE_LABELS.get(current_phase, current_phase))
            elif replaced and had_backup:
                try:
                    self._phase(operation_id, engine_id, "rollback")
                    os.replace(backup_target, target)
                    self.state_store.restore_install_state(engine_id, prior_state)
                    if self.running_core() != self._other_engine(engine_id):
                        self._restart()
                    self._set_operation(
                        operation_id,
                        status="rolled_back",
                        phase="rolled_back",
                        phase_label=_PHASE_LABELS["rolled_back"],
                        progress=100,
                        finished_at=time.time(),
                        error=error,
                    )
                    self.state_store.set_runtime(
                        engine_id,
                        status="rolled_back",
                        phase="rolled_back",
                        error=error,
                        operation_id=operation_id,
                        progress=100,
                        phase_label=_PHASE_LABELS["rolled_back"],
                    )
                except Exception as rollback_exc:
                    rollback_error = "Не удалось завершить откат ядра."
                    self._set_operation(operation_id, status="failed", phase="rollback", phase_label=_PHASE_LABELS["rollback"], progress=_PHASE_PROGRESS["rollback"], finished_at=time.time(), error=rollback_error)
                    self.state_store.set_runtime(engine_id, status="failed", phase="rollback", error=rollback_error, operation_id=operation_id, progress=_PHASE_PROGRESS["rollback"], phase_label=_PHASE_LABELS["rollback"])
            elif replaced:
                try:
                    if os.path.exists(target):
                        os.unlink(target)
                    self.state_store.restore_install_state(engine_id, prior_state)
                    if self.running_core() != self._other_engine(engine_id):
                        self._restart()
                except Exception:
                    rollback_error = "Не удалось завершить откат ядра."
                    self._set_operation(operation_id, status="failed", phase="rollback", phase_label=_PHASE_LABELS["rollback"], progress=_PHASE_PROGRESS["rollback"], finished_at=time.time(), error=rollback_error)
                    self.state_store.set_runtime(engine_id, status="failed", phase="rollback", error=rollback_error, operation_id=operation_id, progress=_PHASE_PROGRESS["rollback"], phase_label=_PHASE_LABELS["rollback"])
                else:
                    self._set_operation(operation_id, status="rolled_back", phase="rolled_back", phase_label=_PHASE_LABELS["rolled_back"], progress=100, finished_at=time.time(), error=error)
                    self.state_store.set_runtime(engine_id, status="rolled_back", phase="rolled_back", error=error, operation_id=operation_id, progress=100, phase_label=_PHASE_LABELS["rolled_back"])
            else:
                phase_label = _PHASE_LABELS.get(current_phase, current_phase)
                progress = _PHASE_PROGRESS.get(current_phase, 0)
                self._set_operation(operation_id, status="failed", phase=current_phase, phase_label=phase_label, progress=progress, finished_at=time.time(), error=error)
                self.state_store.set_runtime(engine_id, status="failed", phase=current_phase, error=error, operation_id=operation_id, progress=progress, phase_label=phase_label)
        finally:
            with self._guard:
                self._busy = False

    def _is_core_running(self, engine_id: str) -> bool:
        if self.settled_core is not None:
            runtime, active = self.settled_core()
            return active == engine_id or bool(runtime and runtime.has(engine_id))
        return self.running_core() == engine_id

    def _restart(self) -> None:
        try:
            result = self.restart(source="core-install")
        except TypeError:
            result = self.restart()
        if result is False:
            raise CoreInstallError("restart_failed", "Не удалось перезапустить сервис ядра.")

    def _preflight_xray_candidate(self, binary: str, *, active: bool) -> None:
        from services.xray_transactions import xray_version_supports_firewall

        try:
            files = sorted(name for name in os.listdir(self.xray_configs_dir)
                           if os.path.splitext(name)[1] in {".json", ".jsonc", ".yaml", ".yml", ".toml"})
        except FileNotFoundError:
            files = []
        version = ""
        if files or not active:
            code, version = self.run_command([binary, "version"], timeout_s=self.resolve_timeout_s)
            if int(code) != 0:
                raise CoreInstallError("preflight_failed", "Xray не прошёл проверку версии.")
        if files and not xray_version_supports_firewall(version):
            affected = self._xray_firewall_tags(binary, "-confdir", self.xray_configs_dir)
            if affected:
                for name in files:
                    tags = self._xray_firewall_tags(binary, "-c", os.path.join(self.xray_configs_dir, name))
                    for tag in tags:
                        if tag in affected:
                            raise CoreInstallError(
                                "preflight_incompatible",
                                f"Выбранное ядро не поддерживает settings.firewall в {name} (выход {tag}). Требуется Xray 26.12.22 или новее.",
                            )
                raise CoreInstallError("preflight_incompatible", "Активная конфигурация использует settings.firewall. Требуется Xray 26.12.22 или новее.")
        if active or files:
            code, _ = self.run_command(self._preflight_command("xray", binary), timeout_s=self.resolve_timeout_s)
            if int(code) != 0:
                raise CoreInstallError("preflight_failed", "Конфигурация Xray не прошла проверку перед установкой.")

    def _xray_firewall_tags(self, binary: str, flag: str, path: str) -> set[str]:
        code, output = self.run_command([binary, "run", "-dump", flag, path], timeout_s=self.resolve_timeout_s)
        if int(code) != 0:
            raise CoreInstallError("preflight_failed", "Не удалось прочитать активную конфигурацию выбранным ядром Xray.")
        try:
            config = json.loads(output)
        except ValueError as exc:
            raise CoreInstallError("preflight_failed", "Xray вернул некорректную конфигурацию при проверке.") from exc
        if not isinstance(config, dict):
            raise CoreInstallError("preflight_failed", "Xray вернул некорректную конфигурацию при проверке.")
        tags = set()
        for item in config.get("outbounds") or []:
            if not isinstance(item, dict):
                continue
            fields = {key.lower(): value for key, value in item.items()}
            settings = fields.get("settings")
            if str(fields.get("protocol") or "").lower() in {"freedom", "direct"} and isinstance(settings, dict) and any(
                key.lower() == "firewall" and value is not None for key, value in settings.items()
            ):
                tags.add(str(fields.get("tag") or "без тега"))
        return tags

    def _preflight_command(self, engine_id: str, target: str) -> list[str]:
        if engine_id == "xray":
            return [target, "-test", "-confdir", self.xray_configs_dir]
        # Router init scripts may provide the canonical Mihomo validation
        # command.  Prizrak-Core and other forks need the working directory
        # (`-d`) in addition to `-f`; without it the panel's hard-coded
        # command can reject an otherwise valid router config.
        template = str(os.environ.get("MIHOMO_VALIDATE_CMD") or "").strip()
        if template:
            try:
                command = shlex.split(template)
            except ValueError:
                command = []
            if command:
                substitutions = {
                    "{binary}": target,
                    "{root}": os.path.dirname(self.mihomo_config_file),
                    "{config}": self.mihomo_config_file,
                }
                command = [
                    substitutions.get(token, token)
                    for token in command
                ]
                if command[0] in {"mihomo", "/opt/sbin/mihomo", "/opt/bin/mihomo"}:
                    command[0] = target
                return command
        return [
            target,
            "-t",
            "-d",
            os.path.dirname(self.mihomo_config_file),
            "-f",
            self.mihomo_config_file,
        ]

    @staticmethod
    def _other_engine(engine_id: str) -> str:
        return "mihomo" if engine_id == "xray" else "xray"

    def _read_binary_version(self, engine_id: str) -> str | None:
        binary = self.binary_paths.get(engine_id)
        if not binary or not os.path.isfile(binary):
            return None
        command = [binary, "-version"] if engine_id == "xray" else [binary, "-v"]
        try:
            code, output = self.run_command(command, timeout_s=2.5)
        except Exception:
            return None
        if int(code) != 0:
            return None
        # A Mihomo Alpha build names its commit instead of a number:
        # "Mihomo Meta alpha-94b13ae linux arm64 with go1.25.1 ...".
        alpha = re.search(r"\balpha-[0-9a-f]{6,}\b", str(output or ""))
        if alpha:
            return alpha.group(0)
        match = re.search(r"\bv?\d+(?:\.\d+){1,2}(?:[-+][0-9A-Za-z.-]+)?", str(output or ""))
        return match.group(0) if match else None

    @staticmethod
    def _extract(payload: bytes, asset_name: str, binary_name: str) -> bytes:
        if asset_name.endswith(".gz"):
            try:
                return gzip.decompress(payload)
            except (OSError, EOFError) as exc:
                raise CoreInstallError("archive_invalid", "Не удалось распаковать gzip-архив.") from exc
        if not asset_name.endswith(".zip"):
            return payload
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                for member in archive.infolist():
                    clean = posixpath.normpath(member.filename)
                    if clean.startswith("../") or clean.startswith("/") or member.is_dir():
                        continue
                    if posixpath.basename(clean) in {binary_name, "xray", "mihomo"}:
                        return archive.read(member)
        except (OSError, zipfile.BadZipFile) as exc:
            raise CoreInstallError("archive_invalid", "Не удалось распаковать zip-архив.") from exc
        raise CoreInstallError("binary_missing", "В архиве нет бинарного файла ядра.")

    @staticmethod
    def _download(url: str, *, timeout_s: float, on_progress: Callable[[int, int], None] | None = None) -> bytes:
        import urllib.request

        with urllib.request.urlopen(str(url), timeout=float(timeout_s)) as response:
            try:
                total = max(0, int(response.headers.get("Content-Length") or 0))
            except (TypeError, ValueError):
                total = 0
            chunks = io.BytesIO()
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                chunks.write(chunk)
                if on_progress:
                    on_progress(chunks.tell(), total)
            return chunks.getvalue()

    @staticmethod
    def _run_command(command: list[str], *, timeout_s: float) -> tuple[int, str]:
        try:
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=float(timeout_s))
            return int(result.returncode), str(result.stdout or "")
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)
