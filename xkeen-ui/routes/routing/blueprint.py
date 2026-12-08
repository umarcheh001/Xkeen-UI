"""Routing-related API routes blueprint.

This module wires routing endpoints that were historically located in the
monolithic routes_routing.py.

Refactor checklist: B3 step 6 (split routes) + step 7 (routes_routing.py shim).
"""

from __future__ import annotations

from flask import Blueprint
from typing import Any, Callable, Dict, Optional

from .dat import register_dat_routes
from .dat_files import register_dat_file_routes
from .geodat import register_geodat_routes
from .fragments import register_fragments_routes
from .config import _validate_routing_outbound_refs, register_config_routes
from .dns_over_vless import register_dns_over_vless_routes
from .templates import register_templates_routes


_TEMPLATE_META: Dict[str, Dict[str, str]] = {
    "05_routing_base.jsonc": {
        "title": "Базовый пример",
        "description": "Telegram, WhatsApp, YouTube, Discord и ИИ через прокси. Остальное напрямую. Блокирует рекламу.",
    },
    "05_routing_zkeen_only.jsonc": {
        "title": "Домены из zkeen",
        "description": "Домены из списка zkeen, включая YouTube, через прокси. Остальное напрямую.",
    },
    "05_routing_all_proxy_except_ru.jsonc": {
        "title": "Всё через прокси, кроме RU",
        "description": "Локальная сеть, российские ресурсы, Steam и BitTorrent напрямую. Остальное через прокси.",
    },
}


def create_routing_blueprint(
    ROUTING_FILE: str,
    ROUTING_FILE_RAW: str,
    XRAY_CONFIGS_DIR: str,
    XRAY_CONFIGS_DIR_REAL: str,
    BACKUP_DIR: str,
    BACKUP_DIR_REAL: str,
    load_json: Callable[[str, Dict[str, Any]], Optional[Dict[str, Any]]],
    strip_json_comments_text: Callable[[str], str],
    restart_xkeen: Callable[..., bool],
    UI_STATE_DIR: str = "",
    MIHOMO_CONFIG_FILE: str = "",
    append_restart_log: Callable[..., None] | None = None,
    save_operation_diagnostic: Callable[..., None] | None = None,
) -> Blueprint:
    """Create blueprint with /api/routing endpoints.

    Signature is kept compatible with app_factory.py.
    """

    bp = Blueprint("routing", __name__)

    # endpoints
    register_geodat_routes(bp)
    register_dat_routes(bp)
    register_dat_file_routes(bp)
    register_fragments_routes(bp, xray_configs_dir=XRAY_CONFIGS_DIR, routing_file=ROUTING_FILE)
    register_config_routes(
        bp,
        routing_file=ROUTING_FILE,
        routing_file_raw=ROUTING_FILE_RAW,
        xray_configs_dir=XRAY_CONFIGS_DIR,
        xray_configs_dir_real=XRAY_CONFIGS_DIR_REAL,
        backup_dir=BACKUP_DIR,
        backup_dir_real=BACKUP_DIR_REAL,
        load_json=load_json,
        strip_json_comments_text=strip_json_comments_text,
        restart_xkeen=restart_xkeen,
        append_restart_log=append_restart_log,
        save_operation_diagnostic=save_operation_diagnostic,
        ui_state_dir=UI_STATE_DIR,
    )
    register_dns_over_vless_routes(
        bp,
        xray_configs_dir=XRAY_CONFIGS_DIR,
        routing_file=ROUTING_FILE,
        ui_state_dir=UI_STATE_DIR,
        restart_xkeen=restart_xkeen,
        mihomo_config_file=MIHOMO_CONFIG_FILE,
        append_restart_log=append_restart_log,
    )
    register_templates_routes(
        bp,
        routing_file=ROUTING_FILE,
        routing_raw=ROUTING_FILE_RAW,
        configs_dir=XRAY_CONFIGS_DIR,
        ui_state_dir=UI_STATE_DIR,
        restart_xkeen=restart_xkeen,
        check_refs=_validate_routing_outbound_refs,
        backup_dir=BACKUP_DIR,
        strip_json_comments_text=strip_json_comments_text,
        template_meta=_TEMPLATE_META,
    )

    return bp
