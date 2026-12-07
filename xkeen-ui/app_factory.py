"""Application factory.

PR18: move Flask app construction and blueprint registration out of app.py.

The goal is to keep app.py a thin compatibility layer (re-exports for
run_server.py) while centralizing initialization here.
"""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING, Any, Dict, Tuple

if TYPE_CHECKING:
    from core.context import AppContext
    from core.settings import Settings


def _ensure_runtime_env() -> str:
    """Prepare process environment (mihomo root env, etc.).

    Returns:
        CONFIG_PATH from mihomo_server_core.
    """

    from bootstrap_mihomo_env import ensure_mihomo_root_env

    ensure_mihomo_root_env()

    # The path lives in the runtime helper; the Mihomo facade re-exports it
    # and belongs to the Mihomo module, which may not be installed.
    from services.mihomo_runtime import CONFIG_PATH

    return CONFIG_PATH


def _init_settings_and_logging(*, ws_runtime: bool) -> Tuple["Settings", Dict[str, str]]:
    """Initialize Settings and core logging. No behavior changes."""

    from core.settings import Settings
    from core.logging import init_logging, core_log as _core_log

    settings = Settings.from_env()
    ui_state_dir = settings.ui_state_dir
    base_etc_dir = settings.base_etc_dir
    base_var_dir = settings.base_var_dir

    ui_log_dir, ui_core_log, ui_access_log, ui_ws_log = init_logging(base_var_dir)

    _core_log(
        "info",
        "xkeen-ui init",
        pid=os.getpid(),
        ui_state_dir=ui_state_dir,
        ui_log_dir=ui_log_dir,
        base_etc_dir=base_etc_dir,
        base_var_dir=base_var_dir,
        ws_runtime=bool(ws_runtime),
    )

    return settings, {
        "UI_STATE_DIR": ui_state_dir,
        "BASE_ETC_DIR": base_etc_dir,
        "BASE_VAR_DIR": base_var_dir,
        "UI_LOG_DIR": ui_log_dir,
        "UI_CORE_LOG": ui_core_log,
        "UI_ACCESS_LOG": ui_access_log,
        "UI_WS_LOG": ui_ws_log,
    }




def _cleanup_legacy_global_theme_files(*, ui_state_dir: str) -> Dict[str, Any]:
    """Best-effort removal of deprecated global theme artifacts."""

    from core.logging import core_log as _core_log

    removed = []
    failed = []
    for name in (
        "custom_theme.json",
        "custom_theme.css",
        "codemirror_theme.json",
        "codemirror_theme.css",
        "custom.css",
        "custom_css.disabled",
        # Отдельная тема терминала убрана: терминал берёт цвета общей темы.
        "terminal_theme.json",
        "terminal_theme.css",
    ):
        path = os.path.join(ui_state_dir, name)
        try:
            if os.path.isfile(path):
                os.remove(path)
                removed.append(path)
        except Exception as e:  # noqa: BLE001
            failed.append({"path": path, "error": str(e)})

    if removed or failed:
        _core_log(
            "info" if not failed else "warning",
            "legacy theme artifact cleanup",
            removed=removed,
            failed=failed,
            ui_state_dir=ui_state_dir,
        )

    return {"removed": removed, "failed": failed}

def _init_xray_startup_migrations(*, base_etc_dir: str, base_var_dir: str, ui_state_dir: str) -> Dict[str, Any]:
    """Init Xray paths, backups, and jsonc migration. Never blocks startup."""

    from core.logging import core_log as _core_log

    from services.xray_config_files import (
        XRAY_CONFIGS_DIR,
        XRAY_CONFIGS_DIR_REAL,
        XRAY_JSONC_DIR,
        XRAY_JSONC_DIR_REAL,
        ROUTING_FILE,
        ROUTING_FILE_RAW,
        INBOUNDS_FILE,
        OUTBOUNDS_FILE,
        ensure_xray_jsonc_dir,
        migrate_jsonc_sidecars_from_configs,
    )

    try:
        ensure_xray_jsonc_dir()
        mig = migrate_jsonc_sidecars_from_configs()
        if int(mig.get("found") or 0) > 0:
            _core_log(
                "info",
                "xray jsonc migration",
                xray_configs_dir=XRAY_CONFIGS_DIR,
                xray_jsonc_dir=XRAY_JSONC_DIR,
                **mig,
            )
    except Exception as e:  # noqa: BLE001
        # Best-effort migration must never block startup, but we should leave a trace.
        _core_log(
            "warning",
            "xray jsonc migration failed",
            error=str(e),
            xray_configs_dir=XRAY_CONFIGS_DIR,
            xray_jsonc_dir=XRAY_JSONC_DIR,
        )

    backup_dir = os.path.join(base_etc_dir, "xray", "configs", "backups")
    try:
        backup_dir_real = os.path.realpath(backup_dir)
    except Exception as e:  # noqa: BLE001
        backup_dir_real = backup_dir
        _core_log(
            "warning",
            "backup_dir realpath failed",
            error=str(e),
            backup_dir=backup_dir,
        )

    from services.xray_backups import (
        is_history_backup_filename as _is_history_backup_filename,
        snapshot_before_overwrite as _snapshot_before_overwrite,
    )

    def snapshot_xray_config_before_overwrite(abs_path: str) -> None:
        try:
            _snapshot_before_overwrite(
                abs_path,
                backup_dir=backup_dir,
                xray_configs_dir_real=XRAY_CONFIGS_DIR_REAL,
                backup_dir_real=backup_dir_real,
                xray_jsonc_dir_real=XRAY_JSONC_DIR_REAL,
            )
        except Exception as e:  # noqa: BLE001
            # Snapshot is best-effort; never break save flow.
            _core_log(
                "warning",
                "snapshot before overwrite failed",
                error=str(e),
                abs_path=abs_path,
                backup_dir=backup_dir,
            )
            return

    from services.xkeen_commands_catalog import build_xkeen_cmd

    xkeen_restart_cmd = build_xkeen_cmd("-restart")
    restart_log_file = os.environ.get(
        "XKEEN_RESTART_LOG_FILE", os.path.join(ui_state_dir, "restart.log")
    )
    xray_log_config_file = os.path.join(base_etc_dir, "xray", "configs", "01_log.json")
    xray_access_log = os.path.join(base_var_dir, "log", "xray", "access.log")
    xray_error_log = os.path.join(base_var_dir, "log", "xray", "error.log")
    xray_access_log_saved = xray_access_log + ".saved"
    xray_error_log_saved = xray_error_log + ".saved"

    _xray_log_tz_env = os.environ.get("XKEEN_XRAY_LOG_TZ_OFFSET", "3")
    try:
        xray_log_tz_offset_hours = int(_xray_log_tz_env)
    except ValueError:
        xray_log_tz_offset_hours = 3

    return {
        "XRAY_CONFIGS_DIR": XRAY_CONFIGS_DIR,
        "XRAY_CONFIGS_DIR_REAL": XRAY_CONFIGS_DIR_REAL,
        "XRAY_JSONC_DIR": XRAY_JSONC_DIR,
        "XRAY_JSONC_DIR_REAL": XRAY_JSONC_DIR_REAL,
        "ROUTING_FILE": ROUTING_FILE,
        "ROUTING_FILE_RAW": ROUTING_FILE_RAW,
        "INBOUNDS_FILE": INBOUNDS_FILE,
        "OUTBOUNDS_FILE": OUTBOUNDS_FILE,
        "BACKUP_DIR": backup_dir,
        "BACKUP_DIR_REAL": backup_dir_real,
        "is_history_backup_filename": _is_history_backup_filename,
        "snapshot_xray_config_before_overwrite": snapshot_xray_config_before_overwrite,
        "XKEEN_RESTART_CMD": xkeen_restart_cmd,
        "RESTART_LOG_FILE": restart_log_file,
        "XRAY_LOG_CONFIG_FILE": xray_log_config_file,
        "XRAY_ACCESS_LOG": xray_access_log,
        "XRAY_ERROR_LOG": xray_error_log,
        "XRAY_ACCESS_LOG_SAVED": xray_access_log_saved,
        "XRAY_ERROR_LOG_SAVED": xray_error_log_saved,
        "XRAY_LOG_TZ_OFFSET_HOURS": xray_log_tz_offset_hours,
    }


def _inactive_xray_context(*, base_etc_dir: str, base_var_dir: str, ui_state_dir: str) -> Dict[str, Any]:
    """Provide inert path/callback values without importing Xray services."""

    try:
        log_tz_offset = int(os.environ.get("XKEEN_XRAY_LOG_TZ_OFFSET", "3") or "3")
    except (TypeError, ValueError):
        log_tz_offset = 3

    configs_dir = os.environ.get(
        "XKEEN_XRAY_CONFIGS_DIR",
        os.path.join(base_etc_dir, "xray", "configs"),
    )
    jsonc_dir = os.environ.get("XKEEN_XRAY_JSONC_DIR", os.path.join(ui_state_dir, "xray-jsonc"))
    routing_file = os.environ.get(
        "XKEEN_XRAY_ROUTING_FILE",
        os.path.join(configs_dir, "05_routing.json"),
    )
    return {
        "XRAY_CONFIGS_DIR": configs_dir,
        "XRAY_CONFIGS_DIR_REAL": os.path.realpath(configs_dir),
        "XRAY_JSONC_DIR_REAL": os.path.realpath(jsonc_dir),
        "ROUTING_FILE": routing_file,
        "ROUTING_FILE_RAW": os.environ.get(
            "XKEEN_XRAY_ROUTING_FILE_RAW",
            os.path.join(jsonc_dir, os.path.basename(routing_file) + ".jsonc"),
        ),
        "INBOUNDS_FILE": os.environ.get(
            "XKEEN_XRAY_INBOUNDS_FILE",
            os.path.join(configs_dir, "03_inbounds.json"),
        ),
        "OUTBOUNDS_FILE": os.environ.get(
            "XKEEN_XRAY_OUTBOUNDS_FILE",
            os.path.join(configs_dir, "04_outbounds.json"),
        ),
        "BACKUP_DIR": os.path.join(configs_dir, "backups"),
        "BACKUP_DIR_REAL": os.path.realpath(os.path.join(configs_dir, "backups")),
        "snapshot_xray_config_before_overwrite": lambda *_args, **_kwargs: None,
        "is_history_backup_filename": lambda _name: False,
        "XKEEN_RESTART_CMD": [str(os.environ.get("XKEEN_BIN", "xkeen")), "-restart"],
        "RESTART_LOG_FILE": os.environ.get(
            "XKEEN_RESTART_LOG_FILE",
            os.path.join(ui_state_dir, "restart.log"),
        ),
        "XRAY_LOG_CONFIG_FILE": os.path.join(base_etc_dir, "xray", "configs", "01_log.json"),
        "XRAY_ACCESS_LOG": os.path.join(base_var_dir, "log", "xray", "access.log"),
        "XRAY_ERROR_LOG": os.path.join(base_var_dir, "log", "xray", "error.log"),
        "XRAY_LOG_TZ_OFFSET_HOURS": log_tz_offset,
    }


def _create_flask_app():
    from flask import Flask
    from routes.ui_assets import (
        PrecompressedStaticMixin,
        apply_response_cache_policy,
        apply_response_security_headers,
        compress_response_if_worthwhile,
        get_static_asset_max_age,
    )
    from services.request_limits import install_request_size_guards

    # Миксин идёт перед Flask: он перекрывает send_static_file и отдаёт
    # предсжатый <файл>.gz, когда тот есть, не устарел и клиент его принимает.
    class XkeenFlask(PrecompressedStaticMixin, Flask):
        def get_send_file_max_age(self, filename):  # type: ignore[override]
            try:
                return get_static_asset_max_age(filename, self.static_folder)
            except Exception:
                return super().get_send_file_max_age(filename)

    app = XkeenFlask(__name__, static_folder="static", template_folder="templates")
    try:
        app.config.setdefault("SEND_FILE_MAX_AGE_DEFAULT", 0)
    except Exception as e:  # noqa: BLE001
        # Non-fatal: only affects cache headers for static send_file.
        try:
            from core.logging import core_log_once
            core_log_once(
                "debug",
                "flask_send_file_cache_disable_failed",
                "flask config setdefault failed (non-fatal)",
                error=str(e),
            )
        except Exception:
            pass

    install_request_size_guards(app)

    @app.after_request
    def _apply_ui_cache_policy(response):
        response = apply_response_cache_policy(response)
        response = apply_response_security_headers(response)
        # Сжатие идёт последним: Content-Length обязан описывать то тело,
        # которое реально уходит в сокет.
        return compress_response_if_worthwhile(response)

    return app


def _register_favicon(app):
    from flask import send_from_directory

    @app.route("/favicon.ico")
    def favicon():
        return send_from_directory(
            app.static_folder, "favicon.ico", mimetype="image/vnd.microsoft.icon"
        )


def _init_auth_and_pages(
    app,
    *,
    ui_state_dir: str,
    module_activation: Dict[str, Any],
    routing_file: str,
    mihomo_config_file: str,
    inbounds_file: str,
    outbounds_file: str,
    backup_dir: str,
    command_groups,
    github_repo_url: str,
):
    from services.auth_setup import init_auth

    init_auth(app)

    from routes.ui_assets import init_ui_assets_helpers, register_ui_assets_routes
    from routes.auth import register_auth_routes
    from routes.pages import register_pages_routes

    init_ui_assets_helpers(app)
    register_ui_assets_routes(app, UI_STATE_DIR=ui_state_dir)
    register_auth_routes(app)
    if "engine.xray" in set(module_activation.get("active_module_ids", [])):
        from routes.mobile import register_mobile_routes

        register_mobile_routes(app)
    register_pages_routes(
        app,
        module_activation=module_activation,
        ROUTING_FILE=routing_file,
        MIHOMO_CONFIG_FILE=mihomo_config_file,
        INBOUNDS_FILE=inbounds_file,
        OUTBOUNDS_FILE=outbounds_file,
        BACKUP_DIR=backup_dir,
        COMMAND_GROUPS=command_groups,
        GITHUB_REPO_URL=github_repo_url,
    )


def _init_ws_debug_logger(*, ui_ws_log: str):
    from services.ws_debug import init_ws_debug

    try:
        init_ws_debug(ui_ws_log)
    except Exception as e:  # noqa: BLE001
        # WS debug logger is optional; never block startup.
        try:
            from core.logging import core_log_once
            core_log_once(
                "warning",
                "ws_debug_init_failed",
                "ws_debug init failed (non-fatal)",
                error=str(e),
                ui_ws_log=ui_ws_log,
            )
        except Exception:
            pass


def _init_access_log_middleware(app):
    from services.logging_setup import (
        access_enabled as _access_enabled,
        access_logger as _get_access_logger,
    )
    from middleware.access_log import init_access_log as _init_access_log

    _init_access_log(app, _access_enabled, _get_access_logger, skip_prefixes=("/static/", "/ws/"))


def _register_api_blueprints(app, ctx: "AppContext"):
    # Centralized blueprint registration (see routes.register_blueprints).
    from routes import register_blueprints

    register_blueprints(app, ctx)


def _check_keenetic_rci_access() -> Dict[str, Any]:
    """Log a secret-free startup diagnostic for KeeneticOS 5.2+ RCI."""
    from core.logging import core_log_once
    from services.keenetic_rci import probe_rci_access

    status = probe_rci_access()
    if status.state == "available" and status.token_configured:
        core_log_once(
            "info",
            "keenetic_rci_token_loaded",
            "RCI access token loaded and accepted",
        )
    elif status.state == "token_required":
        core_log_once(
            "warning",
            "keenetic_rci_token_required",
            "RCI requires an access token; some router integrations are unavailable",
            http_status=status.http_status,
        )
    elif status.state == "invalid_token":
        core_log_once(
            "warning",
            "keenetic_rci_token_invalid",
            "Configured RCI access token was rejected; some router integrations are unavailable",
            http_status=status.http_status,
        )

    return {
        "state": status.state,
        "ok": status.ok,
        "token_configured": status.token_configured,
        "http_status": status.http_status,
    }


def create_app(*, ws_runtime: bool = False):
    """Create and configure the Flask application.

    Args:
        ws_runtime: Whether WebSocket runtime is *actually* active. In practice,
            run_server.py sets this later via app.set_ws_runtime(True), but we
            still accept the flag for testability.
    """

    # Local imports to reduce side-effects on module import.
    settings, env = _init_settings_and_logging(ws_runtime=ws_runtime)

    UI_STATE_DIR = env["UI_STATE_DIR"]
    BASE_ETC_DIR = env["BASE_ETC_DIR"]
    BASE_VAR_DIR = env["BASE_VAR_DIR"]
    UI_WS_LOG = env["UI_WS_LOG"]

    from services.module_registry import ModuleRegistry

    module_registry = ModuleRegistry(UI_STATE_DIR)
    # A source checkout has no installer-created lifecycle manifests.  The
    # local preview server opts into a disposable baseline so its module and
    # DevTools screens can be inspected without a router or a release catalog.
    from services.local_module_demo import enabled as local_module_demo_enabled

    if local_module_demo_enabled():
        from services.local_module_demo import ensure_state as ensure_local_module_demo_state

        ensure_local_module_demo_state(UI_STATE_DIR)
    try:
        # Missing state is migrated to legacy-full before routes/background
        # services start; the activation below gates them for this process.
        module_registry.initialize_for_startup()
    except Exception as e:  # noqa: BLE001 - registry API will report a state I/O error later
        try:
            from core.logging import core_log_once

            core_log_once(
                "warning",
                "module_registry_startup_failed",
                "module registry state initialization failed (non-fatal)",
                error=str(e),
                ui_state_dir=UI_STATE_DIR,
            )
        except Exception:
            pass

    try:
        # The registry forgot its own restart request above; the status of
        # the last module operation may hold one more.
        from services.module_transactions.launcher import settle_restart_on_startup

        settle_restart_on_startup(UI_STATE_DIR)
    except Exception:  # noqa: BLE001 - a stale note must not keep the panel from starting
        pass

    module_activation = module_registry.runtime_activation()
    module_registry.set_runtime_activation(module_activation)
    active_modules = set(module_activation.get("active_module_ids", []))

    # Do not bootstrap/import Mihomo runtime for a disabled engine.
    if "engine.mihomo" in active_modules:
        CONFIG_PATH = _ensure_runtime_env()
    else:
        mihomo_root = os.environ.get("MIHOMO_ROOT", os.path.join(BASE_ETC_DIR, "mihomo"))
        CONFIG_PATH = os.path.join(mihomo_root, "config.yaml")

    _cleanup_legacy_global_theme_files(ui_state_dir=UI_STATE_DIR)

    try:
        _check_keenetic_rci_access()
    except Exception:  # noqa: BLE001 - diagnostics must never block startup
        pass

    xray_ctx = (
        _init_xray_startup_migrations(
            base_etc_dir=BASE_ETC_DIR,
            base_var_dir=BASE_VAR_DIR,
            ui_state_dir=UI_STATE_DIR,
        )
        if "engine.xray" in active_modules
        else _inactive_xray_context(
            base_etc_dir=BASE_ETC_DIR,
            base_var_dir=BASE_VAR_DIR,
            ui_state_dir=UI_STATE_DIR,
        )
    )

    XRAY_CONFIGS_DIR = xray_ctx["XRAY_CONFIGS_DIR"]
    XRAY_CONFIGS_DIR_REAL = xray_ctx["XRAY_CONFIGS_DIR_REAL"]
    XRAY_JSONC_DIR_REAL = xray_ctx["XRAY_JSONC_DIR_REAL"]
    ROUTING_FILE = xray_ctx["ROUTING_FILE"]
    ROUTING_FILE_RAW = xray_ctx["ROUTING_FILE_RAW"]
    INBOUNDS_FILE = xray_ctx["INBOUNDS_FILE"]
    OUTBOUNDS_FILE = xray_ctx["OUTBOUNDS_FILE"]
    BACKUP_DIR = xray_ctx["BACKUP_DIR"]
    BACKUP_DIR_REAL = xray_ctx["BACKUP_DIR_REAL"]
    snapshot_xray_config_before_overwrite = xray_ctx["snapshot_xray_config_before_overwrite"]
    is_history_backup_filename = xray_ctx["is_history_backup_filename"]
    XKEEN_RESTART_CMD = xray_ctx["XKEEN_RESTART_CMD"]
    RESTART_LOG_FILE = xray_ctx["RESTART_LOG_FILE"]
    XRAY_LOG_CONFIG_FILE = xray_ctx["XRAY_LOG_CONFIG_FILE"]
    XRAY_ACCESS_LOG = xray_ctx["XRAY_ACCESS_LOG"]
    XRAY_ERROR_LOG = xray_ctx["XRAY_ERROR_LOG"]
    XRAY_LOG_TZ_OFFSET_HOURS = xray_ctx["XRAY_LOG_TZ_OFFSET_HOURS"]

    if "engine.mihomo" in active_modules:
        from core.mihomo_paths import init_mihomo_paths

        MIHOMO_CONFIG_FILE, MIHOMO_ROOT_DIR, MIHOMO_TEMPLATES_DIR, MIHOMO_DEFAULT_TEMPLATE = (
            init_mihomo_paths(CONFIG_PATH)
        )
    else:
        MIHOMO_CONFIG_FILE = CONFIG_PATH
        MIHOMO_ROOT_DIR = os.path.dirname(CONFIG_PATH)
        MIHOMO_TEMPLATES_DIR = os.environ.get(
            "MIHOMO_TEMPLATES_DIR",
            os.path.join(MIHOMO_ROOT_DIR, "templates"),
        )
        MIHOMO_DEFAULT_TEMPLATE = os.path.join(MIHOMO_TEMPLATES_DIR, "custom.yaml")

    from services.xkeen_lists import PORT_PROXYING_FILE

    XRAY_CONFIG_DIR = os.path.dirname(ROUTING_FILE)
    XKEEN_CONFIG_DIR = os.path.dirname(PORT_PROXYING_FILE)

    GITHUB_OWNER = os.environ.get("XKEEN_GITHUB_OWNER", "umarcheh001")
    GITHUB_REPO = os.environ.get("XKEEN_GITHUB_REPO", "xkeen-community-configs")
    GITHUB_BRANCH = os.environ.get("XKEEN_GITHUB_BRANCH", "main")

    GITHUB_REPO_URL = os.environ.get(
        "XKEEN_GITHUB_REPO_URL", f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"
    )

    # Command catalog is terminal-owned and is not imported for profiles where
    # the terminal module is disabled.
    if "tool.terminal" in active_modules:
        from services.xkeen_commands_catalog import COMMAND_GROUPS
    else:
        COMMAND_GROUPS = []

    # -------- Core utilities
    from utils.jsonc import strip_json_comments_text
    from utils.jsonio import load_json, save_json

    if "engine.xray" in active_modules:
        # Bind Xray log helpers (cache + config) only with the Xray module.
        from services.xray_log_api import init_xray_log_api

        init_xray_log_api(
            load_json,
            save_json,
            XRAY_LOG_CONFIG_FILE,
            XRAY_ACCESS_LOG,
            XRAY_ERROR_LOG,
            tz_offset_hours=XRAY_LOG_TZ_OFFSET_HOURS,
        )

    # -------- Flask app
    app = _create_flask_app()
    app.extensions["xkeen.module_registry"] = module_registry
    app.extensions["xkeen.module_activation"] = module_activation
    # Both Xray file logs and Mihomo's structured Clash log stream use the
    # same operator-facing timezone offset.  Keep the parsed startup value on
    # the app so the WebSocket facade does not independently reinterpret ENV.
    app.extensions["xkeen.log_timezone_offset_hours"] = XRAY_LOG_TZ_OFFSET_HOURS
    _register_favicon(app)

    _init_auth_and_pages(
        app,
        ui_state_dir=UI_STATE_DIR,
        module_activation=module_activation,
        routing_file=ROUTING_FILE,
        mihomo_config_file=MIHOMO_CONFIG_FILE,
        inbounds_file=INBOUNDS_FILE,
        outbounds_file=OUTBOUNDS_FILE,
        backup_dir=BACKUP_DIR,
        command_groups=COMMAND_GROUPS,
        github_repo_url=GITHUB_REPO_URL,
    )

    _init_ws_debug_logger(ui_ws_log=UI_WS_LOG)

    from services.ws_debug import ws_debug

    _init_access_log_middleware(app)

    # -------- helpers for blueprints
    from services.xkeen import (
        append_restart_log as _svc_append_restart_log,
        append_restart_log_text as _svc_append_restart_log_text,
        read_restart_log as _svc_read_restart_log,
        restart_xkeen as _svc_restart_xkeen,
    )
    from services.restart_log import clear_restart_log as _svc_clear_restart_log
    from services.operation_diagnostics import (
        read_operation_diagnostic as _svc_read_operation_diagnostic,
        save_operation_diagnostic as _svc_save_operation_diagnostic,
    )
    if "engine.xray" in active_modules:
        from services.xray import restart_xray_core as _svc_restart_xray_core
    else:
        _svc_restart_xray_core = None

    def append_restart_log(ok, source: str = "api", **meta):
        return _svc_append_restart_log(RESTART_LOG_FILE, ok, source=source, **meta)

    def append_restart_log_text(raw_text: str):
        return _svc_append_restart_log_text(RESTART_LOG_FILE, raw_text)

    def read_restart_log(limit: int = 100):
        return _svc_read_restart_log(RESTART_LOG_FILE, limit=limit)

    def clear_restart_log():
        return _svc_clear_restart_log(RESTART_LOG_FILE)

    def save_operation_diagnostic(ref: str, payload: dict, *, kind: str = "generic"):
        return _svc_save_operation_diagnostic(UI_STATE_DIR, ref, payload, kind=kind)

    def read_operation_diagnostic(ref: str):
        return _svc_read_operation_diagnostic(UI_STATE_DIR, ref)

    def restart_xkeen(source: str = "api"):
        with app.app_context():
            return _svc_restart_xkeen(XKEEN_RESTART_CMD, RESTART_LOG_FILE, source=source)

    def restart_xray_core(**kwargs) -> tuple[bool, str]:
        if _svc_restart_xray_core is None:
            return False, "module_not_enabled"
        try:
            return _svc_restart_xray_core(**kwargs)
        except Exception as e:  # noqa: BLE001
            return False, str(e)

    def _detect_backup_target_file(filename: str):
        name = str(filename or "")
        prefix = name.split("-", 1)[0] if "-" in name else name

        try:
            cand = os.path.join(XRAY_CONFIGS_DIR, prefix + ".json")
            cand_real = os.path.realpath(cand)
            if cand_real.startswith(XRAY_CONFIGS_DIR_REAL + os.sep) and os.path.isfile(cand_real):
                return cand_real
        except Exception as e:  # noqa: BLE001
            # Best-effort: failure shouldn't block backup operations, but leave a trace.
            try:
                from core.logging import core_warn_budget
                core_warn_budget(
                    "backup_target_detect_failed",
                    "backup target detect failed (non-fatal)",
                    error=str(e),
                    filename=name,
                    prefix=prefix,
                )
            except Exception:
                pass

        if prefix.startswith("03_inbounds"):
            return INBOUNDS_FILE
        if prefix.startswith("04_outbounds"):
            return OUTBOUNDS_FILE
        return ROUTING_FILE

    def _find_latest_auto_backup_for(config_path: str):
        base = os.path.basename(config_path)
        if not os.path.isdir(BACKUP_DIR):
            return None, None
        latest = None
        latest_mtime = None
        prefix = base + ".auto-backup-"
        for name in os.listdir(BACKUP_DIR):
            if not name.startswith(prefix):
                continue
            full = os.path.join(BACKUP_DIR, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if latest is None or st.st_mtime > latest_mtime:
                latest = full
                latest_mtime = st.st_mtime
        return latest, latest_mtime

    def list_backups():
        items = []
        if not os.path.isdir(BACKUP_DIR):
            return items
        for name in os.listdir(BACKUP_DIR):
            if not is_history_backup_filename(name):
                continue
            full = os.path.join(BACKUP_DIR, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            items.append(
                {
                    "name": name,
                    "size": st.st_size,
                    "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                }
            )
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return items

    from core.context import AppContext
    from services.logging_setup import core_logger

    ctx = AppContext(
        settings=settings,
        logger=core_logger(),
        module_registry=module_registry,
        module_activation=module_activation,
        ui_state_dir=UI_STATE_DIR,
        github_owner=GITHUB_OWNER,
        github_repo=GITHUB_REPO,
        mihomo_config_file=MIHOMO_CONFIG_FILE,
        mihomo_templates_dir=MIHOMO_TEMPLATES_DIR,
        mihomo_default_template=MIHOMO_DEFAULT_TEMPLATE,
        xray_configs_dir=XRAY_CONFIGS_DIR,
        xray_configs_dir_real=XRAY_CONFIGS_DIR_REAL,
        routing_file=ROUTING_FILE,
        routing_file_raw=ROUTING_FILE_RAW,
        inbounds_file=INBOUNDS_FILE,
        outbounds_file=OUTBOUNDS_FILE,
        backup_dir=BACKUP_DIR,
        backup_dir_real=BACKUP_DIR_REAL,
        xray_error_log=XRAY_ERROR_LOG,
        load_json=load_json,
        save_json=save_json,
        strip_json_comments_text=strip_json_comments_text,
        snapshot_xray_config_before_overwrite=snapshot_xray_config_before_overwrite,
        list_backups=list_backups,
        detect_backup_target_file=_detect_backup_target_file,
        find_latest_auto_backup_for=_find_latest_auto_backup_for,
        restart_xkeen=restart_xkeen,
        append_restart_log=append_restart_log,
        append_restart_log_text=append_restart_log_text,
        save_operation_diagnostic=save_operation_diagnostic,
        read_operation_diagnostic=read_operation_diagnostic,
        read_restart_log=read_restart_log,
        clear_restart_log=clear_restart_log,
        ws_debug=ws_debug,
        restart_xray_core=restart_xray_core,
    )

    if "engine.xray" in active_modules:
        from routes.mobile import configure_mobile_routing_service
        from routes.routing.config import _run_xray_preflight
        from services.mobile_routing import MobileRoutingService
        from services.routing.templates import _paths_for_routing

        configure_mobile_routing_service(
            app,
            MobileRoutingService(
                ui_state_dir=UI_STATE_DIR,
                routing_file=ROUTING_FILE,
                routing_file_raw=ROUTING_FILE_RAW,
                xray_configs_dir=XRAY_CONFIGS_DIR,
                xray_configs_dir_real=XRAY_CONFIGS_DIR_REAL,
                paths_for_routing=_paths_for_routing,
                run_preflight=_run_xray_preflight,
                snapshot_before_overwrite=snapshot_xray_config_before_overwrite,
                restart_xkeen=restart_xkeen,
            ),
        )

    _register_api_blueprints(app, ctx)

    try:
        from services.panel_service_data import register_panel_data_protection

        register_panel_data_protection(UI_STATE_DIR)
    except Exception as e:  # noqa: BLE001
        try:
            _core_log("warning", "panel data protection not registered", error=str(e))
        except Exception:
            pass

    if "engine.xray" in active_modules:
        try:
            from services.xray_subscriptions import start_subscription_scheduler

            start_subscription_scheduler(
                UI_STATE_DIR,
                xray_configs_dir=XRAY_CONFIGS_DIR,
                snapshot=snapshot_xray_config_before_overwrite,
                restart_xkeen=restart_xkeen,
            )
        except Exception as e:  # noqa: BLE001
            try:
                module_registry.record_initialization_failure("engine.xray", e)
            except Exception:
                pass
            try:
                from core.logging import core_log_once

                core_log_once(
                    "warning",
                    "xray_subscriptions_scheduler_failed",
                    "xray subscriptions scheduler init failed (non-fatal)",
                    error=str(e),
                )
            except Exception:
                pass

    if "engine.mihomo" in active_modules:
        try:
            from services.mihomo_runtime import save_config as _mihomo_save_config
            from services.mihomo_subscriptions import start_subscription_scheduler as start_mihomo_subscription_scheduler

            start_mihomo_subscription_scheduler(
                UI_STATE_DIR,
                mihomo_config_file=MIHOMO_CONFIG_FILE,
                restart_xkeen=restart_xkeen,
                save_callback=_mihomo_save_config,
                templates_dir=MIHOMO_TEMPLATES_DIR,
            )
        except Exception as e:  # noqa: BLE001
            try:
                module_registry.record_initialization_failure("engine.mihomo", e)
            except Exception:
                pass
            try:
                from core.logging import core_log_once

                core_log_once(
                    "warning",
                    "mihomo_subscriptions_scheduler_failed",
                    "mihomo subscriptions scheduler init failed (non-fatal)",
                    error=str(e),
                )
            except Exception:
                pass

    if "engine.xray" in active_modules:
        try:
            from services.dns_over_vless import migrate_managed_fragment

            # Ahead of the guard on purpose: a fragment still written the way the
            # core dropped in 26.9 keeps Xray from starting at all, and a core that
            # is down leaves the panel refusing every action -- the owner can then
            # neither switch the feature off nor on.  Corrected here, the restart
            # the guard is about to attempt brings the core back instead of ending
            # in the release that hands DNS back and leaves the feature off.
            repaired = migrate_managed_fragment(configs_dir=XRAY_CONFIGS_DIR)
            if repaired.get("action") == "migrated":
                from core.logging import core_log_once

                core_log_once(
                    "info",
                    "dns_over_vless_fragment_migrated",
                    "DNS-over-VLESS fragment rewritten to the form current cores accept",
                    node=str(repaired.get("node") or ""),
                )
        except Exception as e:  # noqa: BLE001
            try:
                from core.logging import core_log_once

                core_log_once(
                    "warning",
                    "dns_over_vless_migration_failed",
                    "dns-over-vless fragment migration failed (non-fatal)",
                    error=str(e),
                )
            except Exception:
                pass

    if "engine.xray" in active_modules or "engine.mihomo" in active_modules:
        try:
            from services.dns_guard import start_guard as start_dns_guard

            # One core-owned guard for both assistants: whichever of them
            # currently owns port 53, it is the same LAN that loses DNS when
            # the active core stops answering.
            try:
                from services.mihomo_runtime import save_config as _dns_guard_save_mihomo
            except Exception:
                _dns_guard_save_mihomo = None

            start_dns_guard(
                configs_dir=XRAY_CONFIGS_DIR,
                routing_file=ROUTING_FILE,
                ui_state_dir=UI_STATE_DIR,
                mihomo_config_file=MIHOMO_CONFIG_FILE,
                save_mihomo_config=_dns_guard_save_mihomo,
                restart_xkeen=restart_xkeen,
                audit=append_restart_log,
            )
        except Exception as e:  # noqa: BLE001
            try:
                from core.logging import core_log_once

                core_log_once(
                    "warning",
                    "dns_guard_failed",
                    "dns guard init failed (non-fatal)",
                    error=str(e),
                )
            except Exception:
                pass

    try:
        background_tasks = [
            {
                "id": task_id,
                "module_id": module_id,
                "status": "active" if module_id in active_modules else "gated",
            }
            for task_id, module_id in (
                ("xray.subscription_scheduler", "engine.xray"),
                ("dns.shared_guard", "core"),
                ("mihomo.subscription_scheduler", "engine.mihomo"),
                ("terminal.pty_cleanup", "tool.terminal"),
                ("files.worker_queue", "tool.files"),
                ("mihomo.clash_telemetry_workers", "engine.mihomo"),
                ("diagnostics.resource_history", "tool.advanced-diagnostics"),
            )
        ]
        diagnostic = module_registry.write_runtime_diagnostic(
            module_activation,
            registered_blueprints=list(app.blueprints),
            background_tasks=background_tasks,
        )
        app.extensions["xkeen.module_runtime_diagnostic"] = diagnostic
    except Exception as exc:  # noqa: BLE001 - diagnostics must never block startup
        try:
            from core.logging import core_warn_budget

            core_warn_budget(
                "module_runtime_diagnostic_failed",
                "module runtime diagnostic write failed (non-fatal)",
                error=str(exc),
            )
        except Exception:
            pass

    return app
