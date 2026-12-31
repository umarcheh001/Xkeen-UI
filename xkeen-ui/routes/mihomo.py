"""Mihomo endpoints.

Extracted from legacy app.py.

Endpoints:
 - GET  /api/mihomo-config
 - POST /api/mihomo-config
 - POST /api/mihomo/preview
 - GET  /api/mihomo/profile_defaults
 - GET  /api/mihomo-config/template
 - GET  /api/mihomo-templates
 - GET  /api/mihomo-template
 - POST /api/mihomo-template
 - POST /api/mihomo/provider/probe
 - POST /api/mihomo/node/import-draft
 - GET  /mihomo/provider.yaml
 - GET  /mihomo/hwid/provider.yaml
 - POST /api/mihomo/hwid/apply
 - POST /api/mihomo/generate
 - POST /api/mihomo/download
 - POST /api/mihomo/save
 - POST /api/mihomo/restart
 - POST /api/mihomo/generate_apply
 - POST /api/mihomo/save_raw
 - POST /api/mihomo/restart_raw
 - POST /api/mihomo/validate_raw
 - GET  /api/mihomo/profiles
 - POST /api/mihomo/subscription/inspect
 - GET  /api/mihomo/profiles/<name>
 - PUT  /api/mihomo/profiles/<name>
 - DELETE /api/mihomo/profiles/<name>
 - POST /api/mihomo/profiles/<name>/activate
 - POST /api/mihomo/backups/clean
 - GET  /api/mihomo/backups
 - GET  /api/mihomo/backups/<filename>
 - DELETE /api/mihomo/backups/<filename>
 - POST /api/mihomo/backups/<filename>/restore
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict


def _active_config_identity(path: str) -> str:
    return os.path.normcase(os.path.realpath(str(path)))

from flask import Blueprint, jsonify, request, current_app, redirect, send_file, session

from routes.common.errors import exception_response
from mihomo_server_core import (
    ensure_mihomo_layout,
    get_active_profile_name,
    save_config,
    restart_mihomo_and_get_log,
    start_mihomo_standalone,
    validate_config,
)
from services.mihomo_proxy_parsers import parse_wireguard
from services.mihomo_proxy_parsers import parse_openvpn, parse_tailscale
from services.mihomo_proxy_config import (
    apply_proxy_insert,
    insert_proxy_into_groups,
    insert_provider_into_groups,
    rename_proxy_in_config,
    replace_proxy_in_config,
)
from services.mihomo_egress_setup import (
    MihomoEgressSetupError,
    build_mihomo_egress_setup,
)
from services import dns_operations
from services.dns_guard import (
    conflicting_protection as _dns_conflicting_protection,
    watchdog_settings as _dns_watchdog_settings,
)
from services.mihomo_dns import (
    MihomoDnsError,
    apply_action as apply_mihomo_dns_action,
    diagnose_dns_runtime as diagnose_mihomo_dns,
    get_status as get_mihomo_dns_status,
    is_enabled as mihomo_dns_is_enabled,
)
from services.mihomo_subscriptions import (
    apply_schedule_alignment as _mh_sub_apply_schedule_alignment,
    delete_subscription as _mh_sub_delete_subscription,
    plan_schedule_alignment as _mh_sub_plan_schedule_alignment,
    list_subscriptions as _mh_sub_list_subscriptions,
    refresh_due_subscriptions as _mh_sub_refresh_due_subscriptions,
    refresh_subscription as _mh_sub_refresh_subscription,
    sync_imported_xray_subscription as _mh_sub_sync_imported_xray_subscription,
    sync_from_generator_state as _mh_sub_sync_from_generator_state,
    update_subscription_settings as _mh_sub_update_subscription_settings,
)


import xkeen_mihomo_service as mihomo_svc

from services import happ_links
from services.mihomo_generator_meta import (
    DEVEL_TEMPLATES_DIR, UNIVERSAL_TEMPLATE, normalise_profile_name, select_template_filename,
)
from services.subscription_source import SourceError
from services.mihomo import (
    parse_state_from_payload as _mihomo_parse_state,
    list_profiles_for_api as _mh_list_profiles_for_api,
    get_profile_content_for_api as _mh_get_profile_content_for_api,
    create_profile_from_content as _mh_create_profile_from_content,
    activate_profile as _mh_activate_profile,
)


def _xray_fetch_subscription_body(url: str) -> tuple[str, Dict[str, str]]:
    from services.xray_subscriptions import fetch_subscription_body_for_xray as _xray_fetch_subscription_body_raw

    result = _xray_fetch_subscription_body_raw(url, max_request_variants=0)
    if not isinstance(result, tuple):
        raise RuntimeError("unexpected_subscription_fetch_result")
    if len(result) == 2:
        body, headers = result
        return str(body or ""), dict(headers or {})
    if len(result) == 3:
        body, headers, _meta = result
        return str(body or ""), dict(headers or {})
    raise RuntimeError("unexpected_subscription_fetch_result")

from services.mihomo_backups import (
    list_backups_for_profile as _mh_list_backups_for_profile,
    get_backup_content as _mh_get_backup_content,
    delete_backup_file as _mh_delete_backup_file,
    clean_backups_for_api as _mh_clean_backups_for_api,
)

from services.mihomo_hwid_sub import (
    get_device_info as _mh_hwid_get_device_info,
    probe_subscription_safe as _mh_hwid_probe_subscription_safe,
    fetch_provider_payload as _mh_hwid_fetch_provider_payload,
    apply_mode as _mh_hwid_apply_mode,
    build_provider_entry as _mh_hwid_build_provider_entry,
    ensure_unique_provider_name as _mh_hwid_ensure_unique_provider_name,
    extract_hwid_limit_info as _mh_hwid_extract_limit_info,
)

from services.url_policy import URLPolicy, env_flag, is_url_allowed
from services.mihomo_yaml import validate_yaml_syntax
from services.mihomo_clash_migration import (
    build_safe_mihomo_config,
    materialize_generated_secret,
)
from services.mihomo_clash_target import discover_mihomo_clash_target
from services.mihomo_panel_switch import (
    build_switch_preview,
    load_state as load_panel_switch_state,
    mark_mode as mark_panel_switch_mode,
    public_status as panel_switch_public_status,
    recover_external_config,
    remember_external_config,
    state_path as panel_switch_state_path,
)
from utils.fs import load_text, save_text

# Background command jobs (used to avoid long-running HTTP requests)
from services.command_jobs import create_command_job
from services.cores import core_runtime, resolve_running_core_for_status


MIHOMO_CLASH_BOOTSTRAP_CONFIG = """mode: rule
proxies: []
proxy-groups: []
rules: []
"""


def _api_error(message: str, status: int = 400, *, ok: bool | None = None, **extra: Any):
    payload: Dict[str, Any] = {"error": message}
    if ok is not None:
        payload["ok"] = ok
    if extra:
        payload.update(extra)
    return jsonify(payload), status


def _mihomo_error(
    message: str,
    status: int = 400,
    *,
    code: str | None = None,
    hint: str | None = None,
    ok: bool | None = False,
    **extra: Any,
):
    if code and "code" not in extra:
        extra["code"] = code
    if hint and "hint" not in extra:
        extra["hint"] = hint
    return _api_error(message, status, ok=ok, **extra)


def _mihomo_exception(
    message: str,
    *,
    code: str,
    hint: str,
    exc: BaseException,
    status: int = 500,
    **extra: Any,
):
    return exception_response(
        message,
        status,
        ok=False,
        code=code,
        hint=hint,
        exc=exc,
        log_tag=f"mihomo.{code}",
        **extra,
    )


def _subscription_fetch_failure_reason(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        status = int(getattr(exc, "code", 0) or 0)
        if status:
            return f"http_{status}"
    reason = getattr(exc, "reason", None)
    text = str(reason or exc or "request_failed").strip()
    if not text:
        text = "request_failed"
    if len(text) > 240:
        text = text[:237].rstrip() + "..."
    return text


def _is_subscription_landing_page_error(reason: Any) -> bool:
    return str(reason or "").strip().lower().startswith("landing_page_html")


def _subscription_landing_page_probe_error(result: Dict[str, Any], *, mode: str):
    payload = dict(result or {})
    payload["ok"] = False
    failure_text = " ".join(
        str(payload.get(key) or "").strip()
        for key in ("provider_adapter_error", "provider_direct_error", "provider_hwid_error")
        if str(payload.get(key) or "").strip()
    ).lower()
    hint = (
        "Для импорта в XKeen нужен прямой URL, который отдает proxy-provider YAML, "
        "список URI-узлов или Xray JSON. Этот адрес похож на страницу установки приложения."
    )
    decryptor_message = happ_links.decryptor_failure_message(failure_text)
    if decryptor_message:
        hint += " " + decryptor_message
    elif "happ_helper_not_configured" in failure_text:
        hint += " Настройте XKEEN_HAPP_HELPER_CMD, чтобы панель могла обработать страницу установки приложения."
    elif "happ_helper_" in failure_text:
        hint += " Утилита ссылок подписок не смогла расшифровать ссылку этой подписки."
    payload["error"] = {
        "code": "LANDING_PAGE_HTML",
        "message": "URL возвращает HTML-страницу установки, а не прямую подписку.",
        "hint": hint,
        "mode": str(mode or "").strip() or "provider",
        "retryable": False,
    }
    return jsonify(payload), 400


def _mihomo_fetch_failed_response(reason: str):
    return _mihomo_error(
        f"Не удалось скачать подписку: {reason}",
        status=502,
        code="fetch_failed",
        hint="Проверьте интернет, DNS/блокировки и доступность URL подписки.",
    )


_MIHOMO_HWID_URL_POLICY_ENV_PREFIX = "XKEEN_MIHOMO_HWID"
_MIHOMO_PROVIDER_URL_POLICY_ENV_PREFIX = "XKEEN_MIHOMO_PROVIDER"


def _mihomo_hwid_profile_headers(info: Any, profile: Any = None) -> Dict[str, str]:
    """Return the panel defaults with safe per-request device overrides."""
    defaults = (info or {}).get("headers") if isinstance(info, dict) else {}
    headers = dict(defaults or {})
    raw = profile if isinstance(profile, dict) else {}
    fields = {
        "hwid": "x-hwid",
        "platform": "x-device-os",
        "osVersion": "x-ver-os",
        "model": "x-device-model",
        "userAgent": "User-Agent",
    }
    for field, header in fields.items():
        if field not in raw:
            continue
        value = re.sub(r"[\r\n]+", " ", str(raw.get(field) or "")).strip()[:512]
        headers[header] = value
    return headers


def _mihomo_hwid_profile_from_query() -> Dict[str, str]:
    fields = {
        "hwid": "hwid",
        "platform": "device_os",
        "osVersion": "os_version",
        "model": "device_model",
        "userAgent": "user_agent",
    }
    return {
        field: request.args.get(query_key, "")
        for field, query_key in fields.items()
        if query_key in request.args
    }


def _mihomo_hwid_url_policy() -> URLPolicy:
    return URLPolicy(
        allow_hosts=(),
        allow_http=env_flag(f"{_MIHOMO_HWID_URL_POLICY_ENV_PREFIX}_ALLOW_HTTP", False),
        allow_private_hosts=env_flag(f"{_MIHOMO_HWID_URL_POLICY_ENV_PREFIX}_ALLOW_PRIVATE_HOSTS", False),
        allow_custom_urls=True,
    )


def _mihomo_provider_url_policy() -> URLPolicy:
    return URLPolicy(
        allow_hosts=(),
        allow_http=env_flag(f"{_MIHOMO_PROVIDER_URL_POLICY_ENV_PREFIX}_ALLOW_HTTP", True),
        allow_private_hosts=env_flag(f"{_MIHOMO_PROVIDER_URL_POLICY_ENV_PREFIX}_ALLOW_PRIVATE_HOSTS", False),
        allow_custom_urls=True,
    )


def _mihomo_provider_direct_headers() -> Dict[str, str]:
    ua = str(os.environ.get(f"{_MIHOMO_PROVIDER_URL_POLICY_ENV_PREFIX}_USER_AGENT") or "router").strip()
    return {"User-Agent": ua} if ua else {}


def _mihomo_provider_adapter_url(url: str, *, insecure: bool, direct_profile: bool = False) -> str:
    params = {"url": url, "insecure": "1" if insecure else "0"}
    if direct_profile:
        params["client"] = "router"
    port = _mihomo_ui_loopback_port_from_request()
    return f"http://127.0.0.1:{port}/mihomo/provider.yaml?" + urllib.parse.urlencode(params)


def _mihomo_provider_payload_is_non_empty(payload: str, meta: Dict[str, Any] | None = None) -> bool:
    summary = _mihomo_provider_payload_summary(payload, meta)
    return bool(summary.get("has_nodes"))


def _mihomo_header_truthy(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return bool(text) and text not in {"0", "false", "no", "off", "none", "null"}


def _mihomo_hwid_headers_suggest_required(headers: Any) -> bool:
    if not isinstance(headers, dict):
        return False
    return any(
        _mihomo_header_truthy(headers.get(key))
        for key in ("x-hwid-not-supported", "x-hwid-max-devices-reached", "x-hwid-limit")
    )


def _mihomo_decode_base64_subscription(text: str) -> str:
    raw = re.sub(r"\s+", "", str(text or ""))
    if len(raw) < 16 or not re.fullmatch(r"[A-Za-z0-9+/=_-]+", raw):
        return ""
    raw = raw.replace("-", "+").replace("_", "/")
    raw += "=" * ((4 - len(raw) % 4) % 4)
    try:
        return base64.b64decode(raw, validate=False).decode("utf-8", errors="replace")
    except Exception:
        return ""


_MIHOMO_URI_RE = re.compile(
    r"(?mi)^\s*(?:vless|vmess|trojan|ss|ssr|shadowsocks|hysteria2|hy2|hysteria|tuic|wireguard)://"
)
_MIHOMO_LOOPBACK_PLACEHOLDER_RE = re.compile(r"://[^\s#]*@?0\.0\.0\.0:1(?=$|[/?#])", re.IGNORECASE)
_MIHOMO_YAML_LOOPBACK_PLACEHOLDER_RE = re.compile(
    r"(?ims)^\s*-\s*name\s*:\s*.+?(?:^\s*server\s*:\s*[\"']?0\.0\.0\.0[\"']?\s*$)"
    r".+?(?:^\s*port\s*:\s*[\"']?1[\"']?\s*$)"
)


def _mihomo_uri_lines(text: str) -> list[str]:
    return [line.strip() for line in str(text or "").splitlines() if _MIHOMO_URI_RE.match(line)]


def _mihomo_provider_payload_is_hwid_placeholder(
    text: str,
    decoded: str,
    meta: Dict[str, Any],
) -> bool:
    return bool(_mihomo_provider_payload_hwid_placeholder_reason(text, decoded, meta))


def _mihomo_provider_payload_hwid_placeholder_reason(
    text: str,
    decoded: str,
    meta: Dict[str, Any],
) -> str:
    candidates = _mihomo_uri_lines(decoded) or _mihomo_uri_lines(text)
    raw_text = "\n".join(part for part in (decoded, text) if part)
    readable = urllib.parse.unquote(raw_text, errors="replace")
    lowered = readable.lower()

    headers = meta.get("hwid_response_headers") or {}
    if _mihomo_hwid_headers_suggest_required(headers):
        if _mihomo_header_truthy(headers.get("x-hwid-max-devices-reached")) or _mihomo_header_truthy(headers.get("x-hwid-limit")):
            return "device_limit"
        return "hwid_required"

    has_uri_placeholder = bool(candidates) and all(
        _MIHOMO_LOOPBACK_PLACEHOLDER_RE.search(line) for line in candidates
    )
    has_yaml_placeholder = bool(_MIHOMO_YAML_LOOPBACK_PLACEHOLDER_RE.search(str(text or "")))
    if not has_uri_placeholder and not has_yaml_placeholder:
        return ""

    if any(
        marker in lowered
        for marker in (
            "превышен лимит устройств",
            "лимит устройств",
            "max devices",
            "device limit",
        )
    ):
        return "device_limit"

    if any(
        marker in lowered
        for marker in (
            "hwid",
            "не поддерж",
            "включите hwid",
        )
    ):
        return "hwid_required"

    return ""


def _mihomo_provider_payload_summary(
    payload: str,
    meta: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    text = str(payload or "").strip()
    m = dict(meta or {})
    yaml_proxy_markers = _mihomo_yaml_proxy_item_count(text)
    raw_uri_markers = len(_MIHOMO_URI_RE.findall(text))
    decoded = _mihomo_decode_base64_subscription(text)
    base64_uri_markers = len(_MIHOMO_URI_RE.findall(decoded)) if decoded else 0

    inline_empty = bool(re.match(r"(?is)^proxies\s*:\s*\[\s*\]\s*$", text))
    block_empty = bool(re.match(r"(?is)^proxies\s*:\s*(?:#.*)?$", text)) and yaml_proxy_markers == 0
    empty_proxy_provider = inline_empty or (
        bool(m.get("proxy_section")) and yaml_proxy_markers == 0 and raw_uri_markers == 0
    )

    hwid_headers = m.get("hwid_response_headers") or {}
    marker_node_count = yaml_proxy_markers or raw_uri_markers or base64_uri_markers
    hwid_placeholder_reason = _mihomo_provider_payload_hwid_placeholder_reason(text, decoded, m)
    hwid_placeholder_provider = bool(hwid_placeholder_reason)
    node_count = 0 if hwid_placeholder_provider else marker_node_count
    has_nodes = bool(node_count) and not empty_proxy_provider
    hwid_limit_info = _mh_hwid_extract_limit_info(hwid_headers)
    if hwid_placeholder_reason == "device_limit":
        hwid_limit_info = dict(hwid_limit_info or {})
        hwid_limit_info["reached"] = True
    return {
        "format": m.get("format"),
        "converted": bool(m.get("converted")),
        "xray_json": bool(m.get("xray_json")),
        "happ_fallback_used": bool(m.get("happ_fallback_used")),
        "happ_fallback_original_count": m.get("happ_fallback_original_count"),
        "requires_full_profile": bool(m.get("requires_full_profile")),
        "proxy_count": m.get("proxy_count"),
        "skipped_count": m.get("skipped_count"),
        "proxy_section": bool(m.get("proxy_section")),
        "bytes": m.get("bytes"),
        "content_type": m.get("content_type"),
        "hwid_response_headers": hwid_headers,
        "hwid_limit_info": hwid_limit_info,
        "node_count": int(node_count),
        "yaml_proxy_count": int(yaml_proxy_markers),
        "raw_uri_count": int(raw_uri_markers),
        "base64_uri_count": int(base64_uri_markers),
        "placeholder_node_count": int(marker_node_count) if hwid_placeholder_provider else 0,
        "hwid_placeholder_provider": bool(hwid_placeholder_provider),
        "hwid_placeholder_reason": hwid_placeholder_reason,
        "empty_proxy_provider": bool(empty_proxy_provider or block_empty or hwid_placeholder_provider),
        "has_nodes": bool(has_nodes),
    }


def _mihomo_yaml_proxy_item_count(text: str) -> int:
    """Count proxy mapping items without assuming ``name`` is the first key.

    YAML mapping order is insignificant, but some subscription servers emit
    items such as ``- flow: ...`` followed by ``name: ...``.  Restrict the
    count to the first-level sequence under ``proxies:`` so nested lists (for
    example ALPN values) are not mistaken for proxies.
    """
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    section_start = -1
    section_indent = 0
    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if re.match(r"^proxies\s*:\s*(?:#.*)?$", stripped):
            section_start = idx + 1
            section_indent = indent
            break

    scan = lines[section_start:] if section_start >= 0 else lines
    item_indent = None
    count = 0
    for line in scan:
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if section_start >= 0 and indent <= section_indent and re.match(r"^[A-Za-z0-9_.-]+\s*:", stripped):
            break
        if re.match(r"^-\s*[A-Za-z0-9_.-]+\s*:", stripped):
            if item_indent is None:
                item_indent = indent
            if indent == item_indent:
                count += 1
    return count


def _mihomo_proxy_name_from_yaml_line(line: str) -> str:
    # ``name`` can be the first list key (``- name``) or a later mapping key
    # (``- flow`` followed by ``name``), depending on the provider serializer.
    m = re.match(r"^\s*(?:-\s*)?name\s*:\s*(.+?)\s*$", str(line or ""))
    if not m:
        return ""
    raw = m.group(1).strip()
    if raw and raw[0] not in ("'", '"'):
        raw = re.sub(r"\s+#.*$", "", raw).strip()
    return raw.strip("'\"")


def _mihomo_provider_payload_proxy_blocks(payload: str, *, max_count: int = 256) -> list[Dict[str, str]]:
    """Extract individual proxy YAML blocks from a provider `proxies:` payload."""

    text = str(payload or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.splitlines()
    section_start = -1
    section_indent = 0
    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if re.match(r"^proxies\s*:\s*(?:#.*)?$", stripped):
            section_start = idx + 1
            section_indent = indent
            break
        if indent == 0 and re.match(r"^[A-Za-z0-9_.-]+\s*:", stripped):
            continue

    if section_start < 0:
        return []

    section: list[str] = []
    for line in lines[section_start:]:
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        # YAML permits an indentless sequence (``proxies:\n- name: ...``),
        # so a list item at the section indentation is still part of the
        # section.  Only a following top-level mapping closes the section.
        if (
            stripped
            and not stripped.startswith("#")
            and indent <= section_indent
            and not stripped.startswith("-")
        ):
            break
        section.append(line)

    starts: list[int] = []
    item_indent: int | None = None
    for idx, line in enumerate(section):
        # The first mapping key is provider-specific; ``name`` may appear
        # after flow/alpn/network/etc.  Identify sequence items by any scalar
        # mapping key and retain only the first (proxy) indentation level.
        m = re.match(r"^(\s*)-\s*[A-Za-z0-9_.-]+\s*:", line)
        if not m:
            continue
        indent = len(m.group(1))
        if item_indent is None:
            item_indent = indent
        if indent == item_indent:
            starts.append(idx)

    if not starts or item_indent is None:
        return []

    out: list[Dict[str, str]] = []
    for pos, start in enumerate(starts[:max_count]):
        end = starts[pos + 1] if pos + 1 < len(starts) else len(section)
        block_lines = section[start:end]
        normalized: list[str] = []
        for line in block_lines:
            if len(line) >= item_indent and line[:item_indent].strip() == "":
                normalized.append(line[item_indent:])
            else:
                normalized.append(line)
        while normalized and not normalized[-1].strip():
            normalized.pop()
        if not normalized:
            continue
        name = ""
        for candidate in normalized:
            candidate_name = _mihomo_proxy_name_from_yaml_line(candidate)
            if candidate_name:
                name = candidate_name
                break
        yaml_block = "\n".join(normalized).rstrip() + "\n"
        if name:
            out.append({"proxy_name": name, "proxy_yaml": yaml_block})
    return out


def _mihomo_hwid_url_blocked_hint(reason: str) -> str:
    r = str(reason or "").strip()
    if r == "http_not_allowed":
        return (
            "По умолчанию HWID-подписки принимаются только по HTTPS. "
            f"Для plain HTTP явно включите {_MIHOMO_HWID_URL_POLICY_ENV_PREFIX}_ALLOW_HTTP=1."
        )
    if r.startswith("private_host_not_allowed:"):
        return (
            "Локальные и private адреса заблокированы для защиты панели. "
            f"Если это осознанно нужный локальный endpoint, включите "
            f"{_MIHOMO_HWID_URL_POLICY_ENV_PREFIX}_ALLOW_PRIVATE_HOSTS=1."
        )
    return "Разрешены публичные http/https URL, с HTTPS по умолчанию."


def _mihomo_hwid_url_blocked_result(url: str, reason: str) -> Dict[str, Any]:
    return {
        "ok": False,
        "probe": {
            "url": str(url or "").strip(),
            "resolved_url": None,
            "method": None,
            "http_status": None,
            "content_type": None,
            "content_length": None,
            "timing_ms": 0,
        },
        "profile": {
            "profile_title": None,
            "profile_title_raw": None,
            "profile_title_encoding": None,
            "suggested_name": None,
        },
        "headers_used": None,
        "warnings": [],
        "error": {
            "code": "URL_BLOCKED",
            "message": "URL HWID-подписки заблокирован политикой безопасности панели.",
            "hint": _mihomo_hwid_url_blocked_hint(reason),
            "reason": reason,
            "retryable": False,
        },
    }


def _mihomo_hwid_policy_block_reason(url: str, policy: URLPolicy) -> str | None:
    url_s = str(url or "").strip()
    if not url_s:
        return None
    try:
        scheme = (urllib.parse.urlparse(url_s).scheme or "").lower()
    except Exception:
        return None
    if scheme not in ("http", "https"):
        return None
    ok, reason = is_url_allowed(url_s, policy)
    return None if ok else reason


def _mihomo_provider_policy_block_reason(url: str, policy: URLPolicy) -> str | None:
    return _mihomo_hwid_policy_block_reason(url, policy)


def _mihomo_yaml_invalid(*, stage: str | None = None):
    code = "yaml_invalid"
    message = "Некорректный YAML-конфиг."
    hint = "Проверьте YAML и попробуйте снова."
    if stage:
        return (
            jsonify(
                {
                    "ok": False,
                    "stage": stage,
                    "error": {
                        "code": code,
                        "message": message,
                        "hint": hint,
                        "retryable": False,
                    },
                }
            ),
            400,
        )
    return _mihomo_error(message, 400, ok=False, code=code, hint=hint)


def _safe_template_path(templates_dir: str, name: str) -> str | None:
    # не даём уходить вверх по дереву и использовать подкаталоги
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    if not name.endswith(".yaml") and not name.endswith(".yml"):
        name = name + ".yaml"
    return os.path.join(templates_dir, name)


def _mihomo_ui_loopback_port_from_request() -> int:
    candidates = [
        os.environ.get("XKEEN_UI_PORT"),
        str(urllib.parse.urlsplit(request.host_url or "").port or ""),
        "8088",
    ]
    for raw in candidates:
        try:
            port = int(str(raw or "").strip())
        except Exception:
            continue
        if 0 < port <= 65535:
            return port
    return 8088


def _mihomo_provider_adapter_base_from_request() -> str:
    return f"http://127.0.0.1:{_mihomo_ui_loopback_port_from_request()}"


def _mihomo_get_state_from_request() -> Dict[str, Any]:
    """Obtain Mihomo state from the current HTTP request via service parser."""
    data = request.get_json(silent=True) or {}
    state = _mihomo_parse_state(data)
    state["_xk_mihomo_provider_adapter_base"] = _mihomo_provider_adapter_base_from_request()
    return state


def create_mihomo_blueprint(
    *,
    MIHOMO_CONFIG_FILE: str,
    MIHOMO_TEMPLATES_DIR: str,
    MIHOMO_DEFAULT_TEMPLATE: str,
    restart_xkeen: Any,
    ui_state_dir: str = "",
) -> Blueprint:
    bp = Blueprint("mihomo", __name__)

    def _bool_arg(name: str, default: bool) -> bool:
        raw = request.args.get(name)
        if raw is None:
            return bool(default)
        return str(raw or "").strip().lower() in {"1", "true", "yes", "on", "y"}

    def _same_config_text(left: str, right: str) -> bool:
        return str(left or "").replace("\r\n", "\n").rstrip("\n") == str(right or "").replace("\r\n", "\n").rstrip("\n")

    def _request_is_loopback() -> bool:
        addr = str(request.remote_addr or "").strip()
        if addr in {"localhost", "127.0.0.1", "::1"}:
            return True
        try:
            return bool(ipaddress.ip_address(addr).is_loopback)
        except Exception:
            return False

    def _ui_loopback_port() -> int:
        return _mihomo_ui_loopback_port_from_request()

    def _hwid_provider_adapter_url(
        upstream_url: str,
        *,
        insecure: bool,
        device_profile: Any = None,
    ) -> str:
        params = {
            "url": str(upstream_url or "").strip(),
            "insecure": "1" if insecure else "0",
        }
        if isinstance(device_profile, dict):
            profile_headers = _mihomo_hwid_profile_headers({}, device_profile)
            params.update(
                {
                    "hwid": profile_headers.get("x-hwid", ""),
                    "device_os": profile_headers.get("x-device-os", ""),
                    "os_version": profile_headers.get("x-ver-os", ""),
                    "device_model": profile_headers.get("x-device-model", ""),
                    "user_agent": profile_headers.get("User-Agent", ""),
                }
            )
        query = urllib.parse.urlencode(params)
        return f"http://127.0.0.1:{_ui_loopback_port()}/mihomo/hwid/provider.yaml?{query}"

    def _write_hwid_provider_cache(provider_name: str, payload: str) -> bool:
        name = _mh_hwid_ensure_unique_provider_name("", provider_name)
        if not name:
            return False
        try:
            root = os.path.dirname(MIHOMO_CONFIG_FILE)
            provider_dir = os.path.join(root, "proxy_providers")
            os.makedirs(provider_dir, exist_ok=True)
            save_text(os.path.join(provider_dir, f"{name}.yaml"), payload)
            return True
        except Exception:
            return False

    def _sync_mihomo_managed_subscriptions(state: Dict[str, Any], cfg: str) -> None:
        try:
            state_for_sync = dict(state)
            state_for_sync.pop("_xk_mihomo_provider_adapter_base", None)
            _mh_sub_sync_from_generator_state(ui_state_dir, state_for_sync, config_text=cfg)
        except Exception:
            # Managed subscription metadata is best-effort; config save/restart
            # must not fail just because the sidecar state could not be updated.
            pass

    def _universal_template(state):
        filename = select_template_filename(normalise_profile_name(state.get("profile")), state.get("template"))
        if filename != UNIVERSAL_TEMPLATE:
            return None
        path = os.path.join(MIHOMO_TEMPLATES_DIR, UNIVERSAL_TEMPLATE)
        content = load_text(path, default=None)
        return content if content is not None else (DEVEL_TEMPLATES_DIR / UNIVERSAL_TEMPLATE).read_text(encoding="utf-8")

    def _universal_config(state, template, *, preview=False):
        from services.mihomo_router_universal import build_universal
        from services.mihomo_profile_subscriptions import apply_template_rules, rules_for_rebuild
        from services import mihomo_dns, mihomo_own_rules as rules

        base = load_text(MIHOMO_CONFIG_FILE, default="") or ""
        state["_xk_collect_warnings"] = True
        original = mihomo_dns.profile_dns_original(base, config_file=MIHOMO_CONFIG_FILE, ui_state_dir=ui_state_dir) or base
        content = build_universal(state, base, template_text=template, preview=preview)[0]
        path = Path(MIHOMO_CONFIG_FILE).resolve()
        items = rules_for_rebuild(ui_state_dir, path, original)
        candidate = apply_template_rules(ui_state_dir, path, original, content, items)
        return rules.without_marker(candidate), state.get("_xk_warnings", [])

    def _save_universal(state, template, *, override=""):
        from services.mihomo_router_universal import save_universal

        return save_universal(state, MIHOMO_CONFIG_FILE, ui_state_dir,
                              template_text=template, save_config=save_config, override=override)

    def _save_generated(content):
        from services.mihomo_profile_subscriptions import save_generated

        return save_generated(ui_state_dir, MIHOMO_CONFIG_FILE, content, save_config)

    def _source_error(exc, default_field=""):
        extra = {"details": exc.details} if hasattr(exc, "details") else {}
        return _mihomo_error(str(exc), status=exc.status, code=exc.code, field=exc.field or default_field, hint=exc.hint, **extra)

    def _provider_yaml_response(payload, meta):
        # Mihomo reads this header when refreshing an HTTP provider. Only
        # forward parsed counters, never arbitrary upstream headers or URLs.
        response = current_app.response_class(payload, mimetype="text/yaml")
        usage = meta.get("subscription_usage") or (meta.get("source") or {}).get("subscription_usage")
        if isinstance(usage, dict):
            fields = [
                f"{key}={usage[key]}" for key in ("upload", "download", "total", "expire")
                if type(usage.get(key)) is int and 0 <= usage[key] <= 2**63 - 1
            ]
            if fields:
                response.headers["Subscription-Userinfo"] = "; ".join(fields)
        return response

    @bp.get("/mihomo/provider.yaml")
    def public_mihomo_provider_yaml():
        """Loopback-only provider adapter for regular HTTP subscriptions."""

        if not _request_is_loopback():
            return current_app.response_class("forbidden\n", status=403, mimetype="text/plain")

        url = (request.args.get("url") or "").strip()
        insecure = _bool_arg("insecure", False)
        policy = _mihomo_provider_url_policy()
        reason = _mihomo_provider_policy_block_reason(url, policy)
        if reason:
            return current_app.response_class(
                f"url blocked: {reason}\n",
                status=400,
                mimetype="text/plain",
            )

        try:
            payload, _meta = _mh_hwid_fetch_provider_payload(
                url,
                headers=_mihomo_provider_direct_headers() if request.args.get("client") == "router" else {},
                insecure=insecure,
                timeout=20.0,
                policy=policy,
            )
            return _provider_yaml_response(payload, _meta)
        except ValueError as exc:
            msg = str(exc or "invalid_provider_payload")
            status = 400 if msg.startswith("url_blocked:") else 502
            return current_app.response_class(msg + "\n", status=status, mimetype="text/plain")
        except Exception as exc:
            return current_app.response_class(
                _subscription_fetch_failure_reason(exc) + "\n",
                status=502,
                mimetype="text/plain",
            )

    @bp.post("/api/mihomo/provider/probe")
    def api_mihomo_provider_probe():
        """Probe regular provider subscription URL without HWID/Mihomo headers."""
        from services.xray_subscriptions import SubscriptionPlaceholderError as _XrayFetchPlaceholderError

        data = request.get_json(silent=True) or {}
        url = (data.get("url") or "").strip()
        insecure = bool(data.get("insecure", False))
        prefer = (data.get("prefer") or "head_then_range_get").strip() or "head_then_range_get"

        if happ_links.is_happ_deep_link(url):
            timeout_ms = data.get("timeout_ms", 8000)
            try:
                timeout_ms = int(timeout_ms)
            except Exception:
                timeout_ms = 8000
            timeout_s = max(1.0, min(float(timeout_ms) / 1000.0, 60.0))
            try:
                payload, meta = _mh_hwid_fetch_provider_payload(
                    url,
                    headers={},
                    insecure=insecure,
                    timeout=timeout_s,
                    policy=_mihomo_provider_url_policy(),
                )
            except _XrayFetchPlaceholderError as exc:
                return _mihomo_error(
                    str(exc),
                    status=422,
                    code="subscription_placeholder",
                    hint="Проверьте данные устройства/HWID и повторите импорт исходной ссылки.",
                )
            except Exception as exc:
                reason = _subscription_fetch_failure_reason(exc)
                decryptor_message = happ_links.decryptor_failure_message(reason)
                if decryptor_message:
                    return _mihomo_error(decryptor_message, status=422, code="happ_decryptor_failed")
                return _mihomo_fetch_failed_response(reason)

            summary = _mihomo_provider_payload_summary(payload, meta)
            provider_proxies = _mihomo_provider_payload_proxy_blocks(payload)
            if not summary.get("has_nodes") or not provider_proxies:
                return _mihomo_error(
                    "В расшифрованной подписке не найдено поддерживаемых узлов Mihomo.",
                    status=422,
                    code="no_supported_proxies",
                    hint="Если провайдер вернул заглушку, проверьте клиент/HWID. Иначе проверьте форматы узлов подписки.",
                )
            profile = {
                "profile_title": "Подписка",
                "profile_title_raw": "Подписка",
                "profile_title_encoding": "plain",
                "suggested_name": "Подписка",
            }
            return jsonify(
                {
                    "ok": True,
                    "probe": {"url": url, "http_status": 200},
                    "profile": profile,
                    "headers_used": {},
                    "warnings": list(meta.get("warnings") or []),
                    "hwid_response_headers": dict(meta.get("hwid_response_headers") or {}),
                    "hwid_limit_info": _mh_hwid_extract_limit_info(
                        meta.get("hwid_response_headers") or {}
                    ),
                    "provider_url": "",
                    "provider_headers": {},
                    "provider_mode": "static_happ",
                    "provider_payload": summary,
                    "provider_proxies": provider_proxies,
                }
            ), 200

        policy = _mihomo_provider_url_policy()
        reason = _mihomo_provider_policy_block_reason(url, policy)
        if reason:
            return jsonify(_mihomo_hwid_url_blocked_result(url, reason)), 400

        timeout_ms = data.get("timeout_ms", 8000)
        try:
            timeout_ms = int(timeout_ms)
        except Exception:
            timeout_ms = 8000
        timeout_s = max(1.0, min(float(timeout_ms) / 1000.0, 60.0))

        result = _mh_hwid_probe_subscription_safe(
            url,
            headers={},
            insecure=insecure,
            timeout=timeout_s,
            prefer=prefer,
            policy=policy,
        )

        if isinstance(result, dict):
            result = dict(result)
            result["hwid_limit_info"] = _mh_hwid_extract_limit_info(
                result.get("hwid_response_headers") or {}
            )
            if result.get("ok") is True:
                adapter_url = _mihomo_provider_adapter_url(url, insecure=insecure)
                result["provider_url"] = adapter_url
                result["provider_headers"] = {}
                result["provider_mode"] = "adapter"
                current_provider_summary: Dict[str, Any] | None = None

                direct_headers = _mihomo_provider_direct_headers()
                if direct_headers:
                    try:
                        payload, meta = _mh_hwid_fetch_provider_payload(
                            url,
                            headers=direct_headers,
                            insecure=insecure,
                            timeout=timeout_s,
                            policy=policy,
                        )
                        direct_summary = _mihomo_provider_payload_summary(payload, meta)
                        current_provider_summary = direct_summary
                        if direct_summary.get("has_nodes"):
                            if direct_summary.get("converted"):
                                result["provider_url"] = _mihomo_provider_adapter_url(
                                    url, insecure=insecure, direct_profile=True,
                                )
                            else:
                                result["provider_url"] = url
                                result["provider_headers"] = dict(direct_headers)
                                result["provider_mode"] = "direct_headers"
                            result["provider_payload"] = direct_summary
                    except Exception as exc:
                        result["provider_direct_error"] = _subscription_fetch_failure_reason(exc)

                hwid_markers = {}
                try:
                    hwid_markers.update(result.get("hwid_response_headers") or {})
                except Exception:
                    pass
                try:
                    if current_provider_summary:
                        hwid_markers.update(current_provider_summary.get("hwid_response_headers") or {})
                except Exception:
                    pass

                direct_looks_hwid_gated = bool(
                    current_provider_summary
                    and current_provider_summary.get("hwid_placeholder_provider")
                )
                hwid_advertised = _mihomo_header_truthy(
                    hwid_markers.get("subscription-always-hwid-enable")
                )
                result["hwid_supported"] = hwid_advertised
                if _mihomo_hwid_headers_suggest_required(hwid_markers) or direct_looks_hwid_gated:
                    try:
                        info = _mh_hwid_get_device_info()
                        hwid_payload, hwid_meta = _mh_hwid_fetch_provider_payload(
                            url,
                            headers=info.get("headers") or {},
                            insecure=insecure,
                            timeout=timeout_s,
                            policy=_mihomo_hwid_url_policy(),
                        )
                        hwid_summary = _mihomo_provider_payload_summary(hwid_payload, hwid_meta)
                        current_count = int((current_provider_summary or {}).get("node_count") or 0)
                        if hwid_summary.get("has_nodes") and int(hwid_summary.get("node_count") or 0) > current_count:
                            result["provider_url"] = (
                                f"http://127.0.0.1:{_ui_loopback_port()}/mihomo/hwid/provider.yaml?"
                                + urllib.parse.urlencode({"url": url, "insecure": "1" if insecure else "0"})
                            )
                            result["provider_headers"] = {}
                            result["provider_mode"] = "hwid_adapter"
                            result["hwid_supported"] = True
                            result["provider_payload"] = hwid_summary
                            provider_proxies = _mihomo_provider_payload_proxy_blocks(hwid_payload)
                            if provider_proxies:
                                result["provider_proxies"] = provider_proxies
                    except Exception as exc:
                        result["provider_hwid_error"] = _subscription_fetch_failure_reason(exc)

                if (
                    str(result.get("provider_mode") or "").strip() == "adapter"
                    and (
                        not current_provider_summary
                        or not current_provider_summary.get("has_nodes")
                    )
                ):
                    try:
                        adapter_payload, adapter_meta = _mh_hwid_fetch_provider_payload(
                            url,
                            headers={},
                            insecure=insecure,
                            timeout=timeout_s,
                            policy=policy,
                        )
                        adapter_summary = _mihomo_provider_payload_summary(
                            adapter_payload,
                            adapter_meta,
                        )
                        current_provider_summary = adapter_summary
                        result["provider_payload"] = adapter_summary
                    except Exception as exc:
                        result["provider_adapter_error"] = _subscription_fetch_failure_reason(exc)

                if (
                    str(result.get("provider_mode") or "").strip() == "adapter"
                    and not (
                        current_provider_summary
                        and current_provider_summary.get("has_nodes")
                    )
                    and (
                        result.get("provider_adapter_error")
                        or result.get("provider_direct_error")
                        or result.get("provider_hwid_error")
                    )
                ):
                    failure_reason = (
                        result.get("provider_adapter_error")
                        or result.get("provider_direct_error")
                        or result.get("provider_hwid_error")
                    )
                    if _is_subscription_landing_page_error(failure_reason):
                        return _subscription_landing_page_probe_error(result, mode="provider")

        if isinstance(result, dict) and result.get("ok") is True:
            return jsonify(result), 200

        err = (result.get("error") or {}) if isinstance(result, dict) else {}
        code = (err.get("code") or "").upper()
        status = 502
        if code == "INVALID_URL":
            status = 400
        elif code in {"TIMEOUT", "TLS_HANDSHAKE_TIMEOUT"}:
            status = 504
        elif code == "URL_BLOCKED":
            status = 400
        return jsonify(result), status

    @bp.get("/mihomo/hwid/provider.yaml")
    def public_mihomo_hwid_provider_yaml():
        """Loopback-only provider adapter for full-config HWID subscriptions."""

        if not _request_is_loopback():
            return current_app.response_class("forbidden\n", status=403, mimetype="text/plain")

        url = (request.args.get("url") or "").strip()
        insecure = _bool_arg("insecure", False)
        policy = _mihomo_hwid_url_policy()
        reason = _mihomo_hwid_policy_block_reason(url, policy)
        if reason:
            return current_app.response_class(
                f"url blocked: {reason}\n",
                status=400,
                mimetype="text/plain",
            )

        try:
            info = _mh_hwid_get_device_info()
            headers = _mihomo_hwid_profile_headers(info, _mihomo_hwid_profile_from_query())
            payload, _meta = _mh_hwid_fetch_provider_payload(
                url,
                headers=headers,
                insecure=insecure,
                timeout=20.0,
                policy=policy,
            )
            return _provider_yaml_response(payload, _meta)
        except ValueError as exc:
            msg = str(exc or "invalid_provider_payload")
            status = 400 if msg.startswith("url_blocked:") else 502
            return current_app.response_class(msg + "\n", status=status, mimetype="text/plain")
        except Exception as exc:
            return current_app.response_class(
                _subscription_fetch_failure_reason(exc) + "\n",
                status=502,
                mimetype="text/plain",
            )

    # ---------- API: mihomo config.yaml ----------

    def _config_revision(content: str) -> str:
        value = _active_config_identity(MIHOMO_CONFIG_FILE) + "\0" + _norm_text(content)
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    from services.mihomo_runtime import CONFIG_LOCK as config_commit_lock
    commit_results: dict[str, tuple[str, dict, int]] = {}

    def _commit_raw_mihomo_config(content: str, **kwargs):
        if not config_commit_lock.acquire(blocking=False):
            return _mihomo_error("Операция с конфигом уже выполняется.", 409, code="config_busy")
        try:
            operation_id = str(kwargs.pop("operation_id", "") or "")[:128]
            fingerprint = hashlib.sha256(
                (_norm_text(str(content)) + "\0" + str(bool(kwargs.get("restart")))).encode("utf-8")
            ).hexdigest()
            if operation_id and operation_id in commit_results:
                old_fingerprint, payload, status = commit_results[operation_id]
                if old_fingerprint != fingerprint:
                    return _mihomo_error("Изменилось содержимое операции.", 409, code="operation_conflict")
                return jsonify(payload), status
            result = _commit_raw_mihomo_config_unlocked(content, **kwargs)
            body, status = result if isinstance(result, tuple) else (result, 200)
            payload = body.get_json() if hasattr(body, "get_json") else {}
            if operation_id and payload.get("saved"):
                if len(commit_results) >= 64:
                    commit_results.pop(next(iter(commit_results)))
                commit_results[operation_id] = fingerprint, payload, status
            return result
        finally:
            config_commit_lock.release()

    def _commit_raw_mihomo_config_unlocked(
        content: str,
        *,
        restart: bool,
        expected_revision: str = "",
        validate_core: bool,
    ):
        content = _norm_text(content)
        ok_yaml, _yaml_err = validate_yaml_syntax(content)
        if not ok_yaml:
            return _mihomo_yaml_invalid()

        current_content = load_text(MIHOMO_CONFIG_FILE, default="") or ""
        expected = str(expected_revision or "").strip()
        if expected and not secrets.compare_digest(expected, _config_revision(current_content)):
            return _mihomo_error(
                "config.yaml изменился вне подготовленного candidate.",
                409,
                code="stale_config",
                hint="Откройте редактор, проверьте новые изменения и подготовьте candidate заново.",
                current_revision=_config_revision(current_content),
            )

        validation_log = ""
        if validate_core:
            validation_log = str(validate_config(new_content=content) or "")
            match = re.search(r"\[exit code:\s*(\d+)\]", validation_log)
            if match is None:
                return _mihomo_error(
                    "Проверка Mihomo недоступна: runner не вернул exit code.",
                    503,
                    code="validation_unavailable",
                    hint="Установите/проверьте Mihomo и повторите сохранение.",
                    validation_log=validation_log,
                )
            if int(match.group(1)) != 0:
                return _mihomo_error(
                    "Mihomo отклонил candidate конфигурации.",
                    400,
                    code="validation_failed",
                    hint="Исправьте ошибки в candidate и повторите попытку.",
                    validation_log=validation_log,
                )

        # Validation can take seconds. Detect an external writer once more
        # immediately before backup/save; panel writers share the lock above.
        if expected and not secrets.compare_digest(
            expected, _config_revision(load_text(MIHOMO_CONFIG_FILE, default="") or "")
        ):
            return _mihomo_error("config.yaml изменился во время проверки.", 409, code="stale_config")

        try:
            ensure_mihomo_layout()
            backup = save_config(content)
        except Exception as exc:
            return _mihomo_exception(
                "Не удалось сохранить active config.yaml.",
                code="config_save_failed",
                hint="Проверьте конфиг и server logs.",
                exc=exc,
                status=400,
            )

        response = {
            "ok": True,
            "saved": True,
            "restarted": False,
            "backup": getattr(backup, "filename", ""),
            "revision": _config_revision(content),
            "validation_log": validation_log,
        }
        if restart:
            try:
                job = create_command_job(flag="-restart", stdin_data=None, cmd=None, use_pty=True)
            except Exception as exc:
                response.update(
                    {
                        "ok": False,
                        "saved": True,
                        "restart_queued": False,
                        "code": "restart_schedule_failed",
                        "error": "config.yaml сохранён, но restart job не удалось поставить в очередь.",
                        "hint": "Проверьте restart log; повторите только применение, не импорт.",
                        "detail": str(exc),
                    }
                )
                return jsonify(response), 500
            response.update({"restart_queued": True, "restart_job_id": job.id})
            return jsonify(response), 202
        return jsonify(response), 200

    @bp.get("/api/mihomo-config")
    def api_get_mihomo_config():
        content = load_text(MIHOMO_CONFIG_FILE, default=None)
        if content is None:
            if request.args.get("baseline") == "1":
                return jsonify({"ok": True, "exists": False, "content": "", "revision": _config_revision("")}), 200
            return _mihomo_error("Файл config.yaml не найден.", 404, code="config_not_found")
        return jsonify({"ok": True, "content": content, "revision": _config_revision(content)}), 200

    @bp.post("/api/mihomo-config")
    def api_set_mihomo_config():
        data = request.get_json(silent=True) or {}
        content = data.get("content", "")
        restart_flag = bool(data.get("restart", True))
        async_q = request.args.get("async") in ("1", "true", "yes")
        if async_q:
            return _commit_raw_mihomo_config(
                content,
                restart=restart_flag,
                validate_core=False,
            )

        committed = _commit_raw_mihomo_config(
            content,
            restart=False,
            validate_core=False,
        )
        body, status = committed if isinstance(committed, tuple) else (committed, 200)
        if status >= 400:
            return committed
        if not restart_flag:
            return committed
        restarted = restart_xkeen(source="mihomo-config")
        payload = body.get_json() if hasattr(body, "get_json") else {"ok": True}
        payload["restarted"] = bool(restarted)
        return jsonify(payload), 200

    @bp.post("/api/mihomo/import/commit")
    def api_mihomo_import_commit():
        """Validate, back up, save and optionally queue a restart for an import candidate."""
        data = request.get_json(silent=True) or {}
        content = data.get("content", "")
        restart = bool(data.get("restart", False))
        expected_revision = str(data.get("base_revision") or data.get("baseRevision") or "")
        if not expected_revision:
            return _mihomo_error("Подготовьте проверку изменений заново: нет ревизии файла.", 409, code="revision_required")
        return _commit_raw_mihomo_config(
            content,
            restart=restart,
            expected_revision=expected_revision,
            validate_core=True,
            operation_id=data.get("operation_id"),
        )

    @bp.get("/api/mihomo/import/runtime")
    def api_mihomo_import_runtime():
        """Process verification is separate from controller API availability."""
        return jsonify({"ok": True, "running": core_runtime().has("mihomo"), "api_checked": False})

    @bp.post("/api/mihomo/import/apply")
    def api_mihomo_import_apply():
        """Retry only restart after a confirmed save, without inserting/saving."""
        data = request.get_json(silent=True) or {}
        expected = str(data.get("base_revision") or "")
        operation_id = "apply:" + str(data.get("operation_id") or "")[:128] if data.get("operation_id") else ""
        with config_commit_lock:
            if operation_id and operation_id in commit_results:
                old_expected, payload, status = commit_results[operation_id]
                if old_expected != expected:
                    return _mihomo_error("Изменилась ревизия операции.", 409, code="operation_conflict")
                return jsonify(payload), status
            if not expected or not secrets.compare_digest(
                expected, _config_revision(load_text(MIHOMO_CONFIG_FILE, default="") or "")
            ):
                return _mihomo_error("Файл изменился. Проверьте его перед применением.", 409, code="stale_config")
            try:
                job = create_command_job(flag="-restart", stdin_data=None, cmd=None, use_pty=True)
            except Exception:
                return _mihomo_error("Не удалось запустить применение сохранённого файла.", 503, code="restart_schedule_failed")
            payload = {"ok": True, "saved": True, "restart_job_id": job.id}
            if operation_id:
                if len(commit_results) >= 64:
                    commit_results.pop(next(iter(commit_results)))
                commit_results[operation_id] = expected, payload, 202
            return jsonify(payload), 202

    def _mihomo_clash_setup_input() -> tuple[str, Any]:
        supplied = load_text(MIHOMO_CONFIG_FILE, default=None)
        if supplied is None:
            # A genuinely fresh Mihomo installation may not have an active
            # config yet.  Prepare a minimal valid base without writing it; the
            # normal confirmed apply path will create layout + backup.
            supplied = MIHOMO_CLASH_BOOTSTRAP_CONFIG
        if not str(supplied).strip():
            return "", _api_error(
                "Активный config.yaml пуст. Откройте конфигурацию и добавьте настройки Mihomo.",
                400,
                ok=False,
                code="config_empty",
            )
        if len(supplied.encode("utf-8")) > 512 * 1024:
            return "", _api_error(
                "Некорректный или слишком большой конфиг.",
                400,
                ok=False,
                code="migration_config_invalid",
            )
        return supplied, None

    def _mihomo_clash_setup_transport(data: Dict[str, Any]) -> tuple[str, Any]:
        # A loopback TCP controller follows the same Mihomo request path that
        # external dashboards use, while a generated secret keeps it local and
        # authenticated. Some embedded builds show unreliable concurrent delay
        # probes over AF_UNIX, so automatic protection defaults to loopback TCP;
        # Unix remains available as an explicit advanced choice.
        transport = str(data.get("transport") or "tcp-loopback").strip().lower()
        if transport not in {"unix", "unix-repair", "tcp-loopback"}:
            return "", _api_error(
                "Недопустимый transport настройки.",
                400,
                ok=False,
                code="migration_transport_invalid",
            )
        return transport, None

    def _panel_switch_path():
        return panel_switch_state_path(ui_state_dir, MIHOMO_CONFIG_FILE)

    def _panel_switch_state(config_text: str) -> Dict[str, Any]:
        path = _panel_switch_path()
        state = load_panel_switch_state(path)
        if state.get("external_directives"):
            return state
        candidates = []
        backup_dir = os.path.join(os.path.dirname(MIHOMO_CONFIG_FILE), "backup")
        try:
            names = sorted(
                (os.path.join(backup_dir, name) for name in os.listdir(backup_dir) if name.endswith(".yaml")),
                key=lambda name: os.path.getmtime(name),
                reverse=True,
            )
            for name in names[:40]:
                content = load_text(name, default="")
                if content:
                    candidates.append(content)
        except OSError:
            pass
        candidates.append(config_text)
        return recover_external_config(path, candidates)

    @bp.post("/api/mihomo/security/migration-preview")
    def api_mihomo_security_migration_preview():
        """Return a redacted summary; keep the complete user config server-side."""
        data = request.get_json(silent=True) or {}
        supplied, invalid = _mihomo_clash_setup_input()
        if invalid:
            return invalid
        transport, invalid = _mihomo_clash_setup_transport(data)
        if invalid:
            return invalid
        preview = build_safe_mihomo_config(
            supplied,
            prefer_unix=transport in {"unix", "unix-repair"},
            preserve_existing_tcp=transport == "unix-repair",
        )
        return jsonify(
            {
                "ok": True,
                "preview": preview.public_dict(),
                "recommended": transport == "tcp-loopback",
                "restart_required": True,
                "initial_setup": not os.path.exists(MIHOMO_CONFIG_FILE),
            }
        ), 200

    @bp.post("/api/mihomo/security/migration-apply")
    def api_mihomo_security_migration_apply():
        """Validate, back up, save, restart and verify the local Mihomo API."""
        data = request.get_json(silent=True) or {}
        if data.get("confirmed") is not True:
            return _api_error(
                "Требуется подтверждение настройки Mihomo API.",
                400,
                ok=False,
                code="migration_confirmation_required",
            )
        supplied, invalid = _mihomo_clash_setup_input()
        if invalid:
            return invalid
        transport, invalid = _mihomo_clash_setup_transport(data)
        if invalid:
            return invalid
        preview = build_safe_mihomo_config(
            supplied,
            prefer_unix=transport in {"unix", "unix-repair"},
            preserve_existing_tcp=transport == "unix-repair",
        )
        preview_id = str(data.get("preview_id") or "")
        if not preview_id or not secrets.compare_digest(preview_id, preview.preview_id):
            return _api_error(
                "Конфигурация изменилась. Откройте помощник ещё раз.",
                409,
                ok=False,
                code="migration_preview_stale",
            )
        content = materialize_generated_secret(preview.content)
        ok_yaml, _yaml_err = validate_yaml_syntax(content)
        if not ok_yaml:
            return _mihomo_yaml_invalid()
        try:
            switch_path = _panel_switch_path()
            remember_external_config(switch_path, supplied)
            ensure_mihomo_layout()
            validation_log = validate_config(new_content=content) or ""
            exit_match = re.search(r"\[exit code:\s*(-?\d+)\]", validation_log)
            if not exit_match or int(exit_match.group(1)) != 0:
                return _api_error(
                    "Mihomo не подтвердил конфигурацию. Ничего не изменено.",
                    400,
                    ok=False,
                    code="migration_validation_failed",
                )

            backup = save_config(content)
            backup_name = str(getattr(backup, "filename", "") or "")
            restart_xkeen(source="mihomo-api-setup")
            # A successful XKeen command is not sufficient: on a system
            # where Xray is the active core it can report success while no
            # Mihomo process exists.  Verify the actual target process and
            # fall back to a detached standalone launch when XKeen is not
            # managing Mihomo (the setup described by the issue).
            restarted = core_runtime().has("mihomo")
            if not restarted:
                restarted = bool(start_mihomo_standalone(config_path=MIHOMO_CONFIG_FILE))
            if not restarted:
                return jsonify(
                    {
                        "ok": False,
                        "code": "migration_restart_failed",
                        "error": "Настройка сохранена, но Mihomo не запустился. Конфиг можно восстановить из резервной копии.",
                        "saved": True,
                        "backup_created": True,
                        "backup": backup_name or None,
                        "restarted": False,
                        "retryable": True,
                    }
                ), 503
            mark_panel_switch_mode(switch_path, "xkeen")

            discovery = discover_mihomo_clash_target(
                MIHOMO_CONFIG_FILE,
                os.path.dirname(MIHOMO_CONFIG_FILE),
            )
            api_ready = discovery.target is not None
            return jsonify(
                {
                    "ok": True,
                    "transport": preview.transport,
                    "changes": list(preview.changes),
                    "backup_created": True,
                    "backup": backup_name or None,
                    "saved": True,
                    "restarted": True,
                    "api_ready": api_ready,
                    "verification_pending": not api_ready,
                }
            ), 200
        except Exception as exc:
            return _mihomo_exception(
                "Не удалось настроить Mihomo API.",
                code="migration_apply_failed",
                hint="Активный конфиг не изменён, если сохранение не успело завершиться.",
                exc=exc,
                status=400,
            )

    @bp.post("/api/mihomo/security/egress-listener-preview")
    def api_mihomo_security_egress_listener_preview():
        """Prepare a redacted, loopback-only egress listener change."""
        supplied, invalid = _mihomo_clash_setup_input()
        if invalid:
            return invalid
        try:
            preview = build_mihomo_egress_setup(supplied)
        except MihomoEgressSetupError:
            return _api_error(
                "Не удалось безопасно подготовить локальный proxy-listener.",
                409,
                ok=False,
                code="egress_listener_preview_failed",
            )
        return jsonify({
            "ok": True,
            "preview": preview.public_dict(),
            "restart_required": bool(preview.changes),
            "already_configured": not bool(preview.changes),
        }), 200

    @bp.post("/api/mihomo/security/egress-listener-apply")
    def api_mihomo_security_egress_listener_apply():
        """Back up, validate, save and transactionally restart Mihomo."""
        data = request.get_json(silent=True) or {}
        if data.get("confirmed") is not True:
            return _api_error(
                "Требуется подтверждение настройки проверки IP.",
                400,
                ok=False,
                code="egress_listener_confirmation_required",
            )
        supplied, invalid = _mihomo_clash_setup_input()
        if invalid:
            return invalid
        try:
            preview = build_mihomo_egress_setup(supplied)
        except MihomoEgressSetupError:
            return _api_error(
                "Не удалось безопасно подготовить локальный proxy-listener.",
                409,
                ok=False,
                code="egress_listener_preview_failed",
            )
        if not secrets.compare_digest(
            str(data.get("preview_id") or ""), preview.preview_id
        ):
            return _api_error(
                "Конфигурация изменилась. Повторите настройку.",
                409,
                ok=False,
                code="egress_listener_preview_stale",
            )
        if not preview.changes:
            return jsonify({
                "ok": True,
                "configured": True,
                "already_configured": True,
                "port": preview.port,
                "restarted": False,
            }), 200

        ok_yaml, _yaml_err = validate_yaml_syntax(preview.content)
        if not ok_yaml:
            return _mihomo_yaml_invalid(stage="egress-listener")
        ensure_mihomo_layout()
        validation_log = validate_config(new_content=preview.content) or ""
        exit_match = re.search(r"\[exit code:\s*(-?\d+)\]", validation_log)
        if not exit_match or int(exit_match.group(1)) != 0:
            return _api_error(
                "Mihomo не подтвердил конфигурацию. Ничего не изменено.",
                400,
                ok=False,
                code="egress_listener_validation_failed",
            )

        saved = False
        try:
            backup = save_config(preview.content)
            saved = True
            restarted = bool(restart_xkeen(source="mihomo-egress-listener"))
        except Exception:
            restarted = False
        if not restarted:
            rolled_back = False
            rollback_restarted = False
            if saved:
                try:
                    save_config(supplied)
                    rolled_back = True
                    rollback_restarted = bool(
                        restart_xkeen(source="mihomo-egress-listener-rollback")
                    )
                except Exception:
                    pass
            return jsonify({
                "ok": False,
                "code": "egress_listener_restart_failed",
                "error": (
                    "Mihomo не запустился; прежняя конфигурация восстановлена."
                    if rolled_back
                    else "Mihomo не запустился, автоматическое восстановление не удалось."
                ),
                "configured": False,
                "rolled_back": rolled_back,
                "rollback_restarted": rollback_restarted,
            }), 503

        backup_name = str(getattr(backup, "filename", "") or "")
        return jsonify({
            "ok": True,
            "configured": True,
            "already_configured": False,
            "port": preview.port,
            "listen": "127.0.0.1",
            "backup": backup_name or None,
            "restarted": True,
            "changes": list(preview.changes),
        }), 200

    @bp.get("/api/mihomo/dns")
    def api_mihomo_dns_status():
        """Return the guarded one-click DNS assistant state."""
        # The answer of the last switch travels with every status, failed ones
        # included: a window that lost it to a dropped connection reads it here.
        last_operation = dns_operations.last(ui_state_dir, "mihomo-dns")
        try:
            status = get_mihomo_dns_status(
                config_file=MIHOMO_CONFIG_FILE,
                ui_state_dir=ui_state_dir,
            )
            # The port-53 guard is one loop for both protections; the window
            # describes it with the same numbers the DNS-over-VLESS one shows.
            status["watchdog_settings"] = _dns_watchdog_settings()
            status["last_operation"] = last_operation
            return jsonify(status), 200
        except MihomoDnsError as exc:
            return _api_error(
                str(exc),
                409,
                ok=False,
                code=exc.code,
                details=exc.details,
                last_operation=last_operation,
            )
        except Exception:
            return _api_error(
                "Не удалось проверить DNS Mihomo.",
                500,
                ok=False,
                code="mihomo_dns_status_failed",
                last_operation=last_operation,
            )

    @bp.post("/api/mihomo/dns/diagnostics")
    def api_mihomo_dns_diagnostics():
        """Run bounded, read-only hardening diagnostics for protected DNS."""
        data = request.get_json(silent=True) or {}
        if data.get("confirmed") is not True:
            return _api_error(
                "Требуется подтверждение проверки DNS Mihomo.",
                400,
                ok=False,
                code="mihomo_dns_confirmation_required",
            )
        try:
            status = get_mihomo_dns_status(
                config_file=MIHOMO_CONFIG_FILE,
                ui_state_dir=ui_state_dir,
            )
            result = diagnose_mihomo_dns(
                config_file=MIHOMO_CONFIG_FILE,
                ui_state_dir=ui_state_dir,
                status=status,
                probe=True,
            )
            return jsonify({"ok": True, **result}), 200
        except MihomoDnsError as exc:
            return _api_error(str(exc), 409, ok=False, code=exc.code, details=exc.details)
        except Exception:
            return _api_error(
                "Не удалось выполнить проверку защищённого DNS.",
                500,
                ok=False,
                code="mihomo_dns_diagnostics_failed",
            )

    @bp.post("/api/mihomo/dns")
    def api_mihomo_dns_apply():
        """Apply, restore, or softly release Mihomo DNS after confirmation."""
        data = request.get_json(silent=True) or {}
        action = str(data.get("action") or "").strip().lower()
        # Whatever this request answers is also kept under the window's id.
        dns_operations.remember_response(ui_state_dir, "mihomo-dns", data)
        mode = str(data.get("mode") or "redir-host").strip().lower()
        fake_ip = data.get("fake_ip") if isinstance(data.get("fake_ip"), dict) else None
        geodata = bool(data.get("geodata"))
        rule_providers = data.get("rule_providers")
        dns_selector = data.get("dns_selector") is True
        mobile_bs = data.get("mobile_bs") is True
        prefer_h3 = data.get("prefer_h3") if isinstance(data.get("prefer_h3"), bool) else None
        dns_options = data.get("dns_options") if isinstance(data.get("dns_options"), dict) else None
        # Accept the flat spelling used by the Xray DNS form as well.  Xray's
        # payload calls the local/direct fields singular (``local_resolver``
        # and ``direct_resolver``), while a few older Mihomo integrations used
        # plural names.  Normalize both spellings into the portable nested
        # shape; an explicitly supplied nested object always wins.
        flat_dns_aliases = {
            "upstreams": "tunnel",
            "nameservers": "tunnel",
            "local_resolver": "local_resolvers",
            "local_resolvers": "local_resolvers",
            "local_domains": "local_domains",
            "direct_resolver": "direct_resolvers",
            "direct_resolvers": "direct_resolvers",
            "direct_domains": "direct_domains",
        }
        if dns_options is None and any(key in data for key in flat_dns_aliases):
            dns_options = {
                normalized: data[key]
                for key, normalized in flat_dns_aliases.items()
                if key in data
            }
        repair_legacy_exclusion = data.get("repair_legacy_exclusion") is True
        proxy_group = str(data.get("proxy_group") or "").strip() or None
        if data.get("confirmed") is not True:
            return _api_error(
                "Требуется подтверждение настройки DNS Mihomo.",
                400,
                ok=False,
                code="mihomo_dns_confirmation_required",
            )
        # Both assistants flip the same firmware switch and both want port 53.
        # Turning the second one on would overwrite the first one's record of the
        # original setting, leaving nothing able to put it back.
        if action in {"enable", "replace", "resume", "use-config"}:
            conflict = _dns_conflicting_protection(
                want="mihomo-dns",
                ui_state_dir=ui_state_dir,
                mihomo_config_file=MIHOMO_CONFIG_FILE,
            )
            if conflict:
                return _api_error(
                    "Сначала выключите %s: обе защиты DNS одновременно работать не могут." % conflict,
                    409,
                    ok=False,
                    code="dns_protection_conflict",
                )

        try:
            result = apply_mihomo_dns_action(
                action,
                config_file=MIHOMO_CONFIG_FILE,
                ui_state_dir=ui_state_dir,
                validate_config=validate_config,
                save_config=save_config,
                restart_xkeen=restart_xkeen,
                mode=mode,
                fake_ip=fake_ip,
                geodata=geodata,
                rule_providers=rule_providers,
                proxy_group=proxy_group,
                dns_selector=dns_selector,
                dns_options=dns_options,
                mobile_bs=mobile_bs,
                prefer_h3=prefer_h3,
                repair_legacy_exclusion=repair_legacy_exclusion,
            )
            return jsonify(result), 200
        except MihomoDnsError as exc:
            return _api_error(
                str(exc),
                409,
                ok=False,
                code=exc.code,
                details=exc.details,
                rolled_back=exc.rolled_back,
            )
        except Exception:
            return _api_error(
                "Не удалось применить DNS Mihomo; выполнен откат.",
                500,
                ok=False,
                code="mihomo_dns_apply_failed",
                rolled_back=True,
            )

    @bp.get("/api/mihomo/security/panel-mode")
    def api_mihomo_security_panel_mode():
        supplied = load_text(MIHOMO_CONFIG_FILE, default="") or ""
        state = _panel_switch_state(supplied)
        return jsonify({"ok": True, **panel_switch_public_status(supplied, state)}), 200

    @bp.post("/api/mihomo/security/panel-switch-preview")
    def api_mihomo_security_panel_switch_preview():
        data = request.get_json(silent=True) or {}
        target = str(data.get("target") or "").strip().lower()
        supplied, invalid = _mihomo_clash_setup_input()
        if invalid:
            return invalid
        state = _panel_switch_state(supplied)
        if target == "xkeen":
            remember_external_config(_panel_switch_path(), supplied, force=True)
            state = load_panel_switch_state(_panel_switch_path())
        try:
            preview = build_switch_preview(supplied, state, target)
        except ValueError as exc:
            code = str(exc)
            message = (
                "Не найдена сохранённая конфигурация прежней панели."
                if code == "external_panel_backup_missing"
                else "Недопустимый режим панели."
            )
            return _api_error(message, 409 if code == "external_panel_backup_missing" else 400, ok=False, code=code)
        return jsonify({
            "ok": True,
            "target": preview.target,
            "preview_id": preview.preview_id,
            "panel_name": preview.panel_name,
            "restart_required": True,
        }), 200

    @bp.post("/api/mihomo/security/panel-switch")
    def api_mihomo_security_panel_switch():
        data = request.get_json(silent=True) or {}
        if data.get("confirmed") is not True:
            return _api_error("Требуется подтверждение переключения панели.", 400, ok=False, code="panel_switch_confirmation_required")
        target = str(data.get("target") or "").strip().lower()
        supplied, invalid = _mihomo_clash_setup_input()
        if invalid:
            return invalid
        switch_path = _panel_switch_path()
        state = _panel_switch_state(supplied)
        if target == "xkeen":
            remember_external_config(switch_path, supplied, force=True)
            state = load_panel_switch_state(switch_path)
        try:
            preview = build_switch_preview(supplied, state, target)
        except ValueError as exc:
            return _api_error("Не удалось подготовить переключение панели.", 409, ok=False, code=str(exc))
        if not secrets.compare_digest(str(data.get("preview_id") or ""), preview.preview_id):
            return _api_error("Конфигурация изменилась. Повторите переключение.", 409, ok=False, code="panel_switch_preview_stale")
        content = (
            materialize_generated_secret(preview.content)
            if target == "xkeen"
            else preview.content
        )
        ok_yaml, _yaml_err = validate_yaml_syntax(content)
        if not ok_yaml:
            return _mihomo_yaml_invalid(stage="panel-switch")
        ensure_mihomo_layout()
        validation_log = validate_config(new_content=content) or ""
        exit_match = re.search(r"\[exit code:\s*(-?\d+)\]", validation_log)
        if not exit_match or int(exit_match.group(1)) != 0:
            return _api_error("Mihomo не подтвердил конфигурацию. Ничего не изменено.", 400, ok=False, code="panel_switch_validation_failed")
        saved = False
        try:
            backup = save_config(content)
            saved = True
            restarted = bool(restart_xkeen(source=f"mihomo-panel-{target}"))
        except Exception:
            if not saved:
                return _api_error(
                    "Не удалось сохранить настройки. Активная панель не изменена.",
                    500,
                    ok=False,
                    code="panel_switch_save_failed",
                )
            restarted = False
        if not restarted:
            # Transactional rollback: a failed target must not strand the user.
            rolled_back = False
            rollback_restarted = False
            try:
                save_config(supplied)
                rolled_back = True
                rollback_restarted = bool(restart_xkeen(source="mihomo-panel-switch-rollback"))
            except Exception:
                pass
            return jsonify({
                "ok": False,
                "code": "panel_switch_restart_failed",
                "error": (
                    "Mihomo не запустился с новыми настройками; прежняя конфигурация восстановлена."
                    if rolled_back
                    else "Mihomo не запустился, и автоматическое восстановление не удалось. Воспользуйтесь резервной копией config.yaml."
                ),
                "switched": False,
                "rolled_back": rolled_back,
                "rollback_restarted": rollback_restarted,
            }), 503
        mark_panel_switch_mode(switch_path, target)
        backup_name = str(getattr(backup, "filename", "") or "")
        return jsonify({
            "ok": True,
            "switched": True,
            "mode": target,
            "panel_name": preview.panel_name,
            "backup": backup_name or None,
            "external_url": "/mihomo_panel/ui/" if target == "external" else None,
        }), 200
    @bp.post("/api/mihomo/preview")
    def api_mihomo_preview():
        """Generate Mihomo config preview from UI state without saving or restart."""
        data = request.get_json(silent=True) or {}
        try:
            state = dict(data.get("state", data))
            template = _universal_template(state)
            cfg, warnings = (_universal_config(state, template, preview=True) if template is not None
                             else mihomo_svc.generate_preview(data))
        except SourceError as exc:
            return _source_error(exc)
        except Exception as exc:  # pragma: no cover - defensive
            return _mihomo_exception(
                "Не удалось сгенерировать предпросмотр.",
                code="preview_failed",
                hint="Проверьте входные данные и повторите попытку.",
                exc=exc,
                status=400,
            )
        result = {"ok": True, "content": cfg, "warnings": warnings}
        if template is not None and state["_xk_needs_sources"]:
            result["needs_sources"] = True
        return jsonify(result), 200

    @bp.get("/api/mihomo/profile_defaults")
    def api_mihomo_profile_defaults():
        """Return profile-specific presets for the Mihomo generator UI."""
        profile = request.args.get("profile")
        try:
            data = mihomo_svc.get_profile_defaults(profile)
        except Exception as exc:  # pragma: no cover - defensive
            return _mihomo_exception(
                "Не удалось получить пресет профиля Mihomo.",
                code="profile_defaults_failed",
                hint="Проверьте выбранный профиль и повторите попытку.",
                exc=exc,
                status=400,
            )

        resp = {"ok": True}
        resp.update(data)
        return jsonify(resp), 200

    # ---------- API: HWID subscription helper ----------

    @bp.get("/api/mihomo/hwid/device")
    def api_mihomo_hwid_device():
        """Return best-effort device info + headers for HWID-bound subscriptions."""
        try:
            info = _mh_hwid_get_device_info()
        except Exception as exc:  # pragma: no cover - defensive
            return _mihomo_exception(
                "Не удалось получить данные устройства для HWID.",
                code="hwid_device_failed",
                hint="Повторите попытку позже. Подробности смотрите в server logs.",
                exc=exc,
                status=400,
            )
        return jsonify({"ok": True, **info}), 200

    @bp.post("/api/mihomo/hwid/probe")
    def api_mihomo_hwid_probe():
        """Probe subscription URL and try to extract profile-title (if present)."""
        data = request.get_json(silent=True) or {}
        url = (data.get("url") or "").strip()
        insecure = bool(data.get("insecure", False))
        prefer = (data.get("prefer") or "head_then_range_get").strip() or "head_then_range_get"

        policy = _mihomo_hwid_url_policy()
        reason = _mihomo_hwid_policy_block_reason(url, policy)
        if reason:
            return jsonify(_mihomo_hwid_url_blocked_result(url, reason)), 400

        timeout_ms = data.get("timeout_ms", 8000)
        try:
            timeout_ms = int(timeout_ms)
        except Exception:
            timeout_ms = 8000
        timeout_s = max(1.0, min(float(timeout_ms) / 1000.0, 60.0))

        info = _mh_hwid_get_device_info()
        headers = _mihomo_hwid_profile_headers(info, data.get("device_profile"))

        result = _mh_hwid_probe_subscription_safe(
            url,
            headers=headers,
            insecure=insecure,
            timeout=timeout_s,
            prefer=prefer,
            policy=policy,
        )

        # Map known error codes to helpful HTTP statuses (no 500).
        if result.get("ok") is True:
            result = dict(result)
            result["hwid_limit_info"] = _mh_hwid_extract_limit_info(
                result.get("hwid_response_headers") or {}
            )
            warnings = list(result.get("warnings") or [])
            try:
                provider_payload, provider_meta = _mh_hwid_fetch_provider_payload(
                    url,
                    headers=headers,
                    insecure=insecure,
                    timeout=max(3.0, min(timeout_s, 12.0)),
                    policy=policy,
                )
                provider_summary = _mihomo_provider_payload_summary(
                    provider_payload,
                    provider_meta,
                )
                result["provider_payload"] = provider_summary

                if not provider_summary.get("has_nodes"):
                    warnings.append(
                        {
                            "code": "HWID_PROVIDER_EMPTY",
                            "hint": (
                                "HWID-подписка доступна, но вернула 0 узлов. "
                                "Возможно, этот HWID не привязан к подписке или URL лучше добавить как обычную подписку."
                            ),
                        }
                    )
                    try:
                        regular_payload, regular_meta = _mh_hwid_fetch_provider_payload(
                            url,
                            headers={},
                            insecure=insecure,
                            timeout=max(3.0, min(timeout_s, 12.0)),
                            policy=policy,
                        )
                        regular_summary = _mihomo_provider_payload_summary(
                            regular_payload,
                            regular_meta,
                        )
                        result["regular_provider_payload"] = regular_summary
                        if regular_summary.get("has_nodes"):
                            warnings.append(
                                {
                                    "code": "HWID_EMPTY_BUT_REGULAR_HAS_NODES",
                                    "hint": (
                                        "Без HWID эта ссылка возвращает узлы, а с HWID — пустой provider. "
                                        "Попробуйте добавить её как обычную подписку или проверьте привязку HWID у провайдера."
                                    ),
                                }
                            )
                    except Exception as exc:
                        result["regular_provider_payload_error"] = {
                            "code": type(exc).__name__,
                            "message": _subscription_fetch_failure_reason(exc),
                        }
            except Exception as exc:
                result["provider_payload_error"] = {
                    "code": type(exc).__name__,
                    "message": _subscription_fetch_failure_reason(exc),
                }
                warnings.append(
                    {
                        "code": "PROVIDER_PAYLOAD_CHECK_FAILED",
                        "hint": (
                            "Проверка URL прошла, но не удалось получить payload подписки для подсчёта узлов."
                        ),
                    }
                )
            result["warnings"] = warnings
            return jsonify(result), 200

        err = (result.get("error") or {}) if isinstance(result, dict) else {}
        code = (err.get("code") or "").upper()
        status = 502
        if code == "INVALID_URL":
            status = 400
        elif code in {"TIMEOUT", "TLS_HANDSHAKE_TIMEOUT"}:
            status = 504
        elif code in {"URL_BLOCKED", "HAPP_REDIRECT"}:
            status = 400
        return jsonify(result), status

    @bp.post("/api/mihomo/hwid/apply")
    def api_mihomo_hwid_apply():
        """Apply HWID subscription provider to mihomo config (server-side).

        Supported modes:
          - add: insert provider into existing config
          - replace_providers: replace whole proxy-providers section
          - replace_all: replace whole config with a template, then insert provider

        If restart=true, schedules xkeen -restart via background job and returns 202.
        """

        data = request.get_json(silent=True) or {}
        url = (data.get("url") or "").strip()
        insecure = bool(data.get("insecure", False))
        mode = (data.get("mode") or "add").strip() or "add"
        provider_name = (data.get("name") or "").strip()
        restart_flag = bool(data.get("restart", False))

        # Optional template selector for replace_all
        template_name = (data.get("template_name") or "").strip()
        template_inline = data.get("template")  # optional inline YAML

        # Reuse probe logic to validate URL and get suggested name.
        policy = _mihomo_hwid_url_policy()
        reason = _mihomo_hwid_policy_block_reason(url, policy)
        if reason:
            blocked = _mihomo_hwid_url_blocked_result(url, reason)
            return jsonify({"ok": False, "stage": "probe", "probe": blocked}), 400

        info = _mh_hwid_get_device_info()
        device_profile = data.get("device_profile")
        headers = _mihomo_hwid_profile_headers(info, device_profile)

        # Probe (in worker thread) to get profile-title and validate URL.
        probe = _mh_hwid_probe_subscription_safe(
            url,
            headers=headers,
            insecure=insecure,
            timeout=8.0,
            prefer="head_then_range_get",
            policy=policy,
        )

        if not (probe and isinstance(probe, dict) and probe.get("ok") is True):
            # Keep probe error payload intact, but mark that apply failed.
            err = (probe.get("error") or {}) if isinstance(probe, dict) else {}
            code = (err.get("code") or "").upper()
            status = 502
            if code == "INVALID_URL":
                status = 400
            elif code in {"TIMEOUT", "TLS_HANDSHAKE_TIMEOUT"}:
                status = 504
            elif code in {"URL_BLOCKED", "HAPP_REDIRECT"}:
                status = 400
            return jsonify({"ok": False, "stage": "probe", "probe": probe}), status

        suggested = ((probe.get("profile") or {}) if isinstance(probe, dict) else {}).get(
            "suggested_name"
        )
        name_base = provider_name or (suggested or "")

        # Base YAML depends on mode.
        base_yaml = load_text(MIHOMO_CONFIG_FILE, default="") or ""
        tmpl_yaml = None

        if mode.strip().lower() == "replace_all":
            if isinstance(template_inline, str) and template_inline.strip():
                tmpl_yaml = template_inline
            else:
                # If template_name is provided, load from templates dir; otherwise use default template.
                if template_name:
                    sp = _safe_template_path(MIHOMO_TEMPLATES_DIR, template_name)
                    if not sp:
                        return _api_error("Invalid template_name", 400, ok=False)
                    tmpl_yaml = load_text(sp, default=None)
                    if tmpl_yaml is None:
                        return _api_error(f"Template not found: {template_name}", 404, ok=False)
                else:
                    tmpl_yaml = load_text(MIHOMO_DEFAULT_TEMPLATE, default=None)
                    if tmpl_yaml is None:
                        return _mihomo_error("Шаблон Mihomo по умолчанию не найден.", 404, code="template_not_found")
            base_for_name = tmpl_yaml or ""
        else:
            base_for_name = base_yaml

        name_unique = _mh_hwid_ensure_unique_provider_name(base_for_name, name_base)
        adapter_url = _hwid_provider_adapter_url(
            url,
            insecure=insecure,
            device_profile=device_profile,
        )
        entry = _mh_hwid_build_provider_entry(name_unique, url, {}, provider_url=adapter_url)
        provider_cache_written = False
        try:
            provider_payload, _provider_meta = _mh_hwid_fetch_provider_payload(
                url,
                headers=headers,
                insecure=insecure,
                timeout=20.0,
                policy=policy,
            )
            provider_cache_written = _write_hwid_provider_cache(name_unique, provider_payload)
        except Exception:
            provider_cache_written = False

        try:
            cfg_new = _mh_hwid_apply_mode(base_yaml, mode, entry, template_yaml=tmpl_yaml)
        except ValueError:
            return _mihomo_error(
                "Не удалось применить HWID-подписку.",
                400,
                code="hwid_apply_invalid",
                hint="Проверьте параметры режима и выбранный шаблон.",
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось применить HWID-подписку.",
                code="hwid_apply_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=400,
            )

        # Validate YAML (fast, optional) to prevent writing broken config.
        ok_yaml, yaml_err = validate_yaml_syntax(cfg_new)
        if not ok_yaml:
            return _mihomo_yaml_invalid(stage="validate")

        try:
            ensure_mihomo_layout()
            save_config(cfg_new)
            active_profile = get_active_profile_name()

            running_core = resolve_running_core_for_status(core_runtime().running)

            resp = {
                "ok": True,
                "mode": mode,
                "provider_name": name_unique,
                "active_profile": active_profile,
                "config_length": len(cfg_new),
                "core": running_core,
                "provider_url": adapter_url,
                "provider_cache_written": provider_cache_written,
            }

            if restart_flag:
                job = create_command_job(flag="-restart", stdin_data=None, cmd=None, use_pty=True)
                resp.update({"restart_queued": True, "restart_job_id": job.id})
                return jsonify(resp), 202

            resp["restart_queued"] = False
            return jsonify(resp), 200
        except Exception as e:
            return _mihomo_exception(
                "Не удалось сохранить изменения после применения HWID-подписки.",
                code="hwid_apply_save_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=400,
            )

    @bp.get("/api/mihomo-config/template")
    def api_get_mihomo_default_template():
        content = load_text(MIHOMO_DEFAULT_TEMPLATE, default=None)
        if content is None:
            return _mihomo_error("Шаблон Mihomo по умолчанию не найден.", 404, code="template_not_found")
        return jsonify({"ok": True, "content": content}), 200

    # ---------- API: mihomo templates directory ----------

    @bp.get("/api/mihomo-templates")
    def api_list_mihomo_templates():
        if not os.path.isdir(MIHOMO_TEMPLATES_DIR):
            os.makedirs(MIHOMO_TEMPLATES_DIR, exist_ok=True)

        items = []
        for fname in sorted(os.listdir(MIHOMO_TEMPLATES_DIR)):
            if not (fname.endswith(".yaml") or fname.endswith(".yml")):
                continue
            items.append({"name": fname})

        if not any(item["name"] == UNIVERSAL_TEMPLATE for item in items) and (DEVEL_TEMPLATES_DIR / UNIVERSAL_TEMPLATE).is_file():
            items.append({"name": UNIVERSAL_TEMPLATE})
            items.sort(key=lambda item: item["name"])
        return jsonify({"ok": True, "templates": items}), 200

    @bp.get("/api/mihomo-template")
    def api_get_mihomo_template():
        name = request.args.get("name", "").strip()
        path = _safe_template_path(MIHOMO_TEMPLATES_DIR, name)
        if not path:
            return _api_error("invalid template name", 400, ok=False)

        content = load_text(path, default=None)
        if content is None and os.path.basename(path) == UNIVERSAL_TEMPLATE:
            content = _universal_template({"template": UNIVERSAL_TEMPLATE})
        if content is None:
            return _api_error("template not found", 404, ok=False)

        return (
            jsonify({"ok": True, "content": content, "name": os.path.basename(path)}),
            200,
        )

    @bp.post("/api/mihomo-template")
    def api_save_mihomo_template():
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        content = data.get("content", "")

        path = _safe_template_path(MIHOMO_TEMPLATES_DIR, name)
        if not path:
            return _api_error("invalid template name", 400, ok=False)

        d = os.path.dirname(path)
        if not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)

        save_text(path, content)
        return jsonify({"ok": True, "name": os.path.basename(path)}), 200

    # ---------- API: mihomo universal generator backend ----------

    @bp.post("/api/mihomo/generate")
    def api_mihomo_generate():
        try:
            state = _mihomo_get_state_from_request()
            template = _universal_template(state)
            cfg = _universal_config(state, template)[0] if template is not None else mihomo_svc.generate_config_from_state(state)
            return current_app.response_class(cfg, mimetype="text/plain; charset=utf-8")
        except SourceError as exc:
            return _source_error(exc)
        except Exception as e:
            return _mihomo_exception(
                "Не удалось сгенерировать конфиг Mihomo.",
                code="generate_failed",
                hint="Проверьте входные данные и попробуйте снова.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/download")
    def api_mihomo_download():
        try:
            state = _mihomo_get_state_from_request()
            template = _universal_template(state)
            cfg = _universal_config(state, template)[0] if template is not None else mihomo_svc.generate_config_from_state(state)
            return current_app.response_class(
                cfg,
                mimetype="application/x-yaml",
                headers={"Content-Disposition": "attachment; filename=config.yaml"},
            )
        except SourceError as exc:
            return _source_error(exc)
        except Exception as e:
            return _mihomo_exception(
                "Не удалось подготовить конфиг Mihomo для скачивания.",
                code="download_failed",
                hint="Проверьте входные данные и попробуйте снова.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/save")
    def api_mihomo_save():
        try:
            state = _mihomo_get_state_from_request()
            template = _universal_template(state)
            if template is not None:
                cfg, warnings = _save_universal(state, template)
                active_profile = get_active_profile_name()
            else:
                cfg, active_profile, warnings = mihomo_svc.generate_and_save_config(state, save_callback=_save_generated)
                _sync_mihomo_managed_subscriptions(state, cfg)
            return (
                jsonify(
                    {
                        "ok": True,
                        "active_profile": active_profile,
                        "config_length": len(cfg),
                        "warnings": warnings,
                    }
                ),
                200,
            )
        except SourceError as exc:
            return _source_error(exc)
        except Exception as e:
            return _mihomo_exception(
                "Не удалось сохранить конфиг Mihomo.",
                code="save_failed",
                hint="Проверьте входные данные и попробуйте снова.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/restart")
    def api_mihomo_restart():
        # Optional async mode: schedule restart as command_job to avoid long-running HTTP.
        # Compatibility: default behavior remains synchronous (returns log inline).
        async_q = request.args.get("async")
        if async_q in ("1", "true", "yes"):
            try:
                state = _mihomo_get_state_from_request()
                template = _universal_template(state)
                warnings = []
                if template is not None:
                    cfg, warnings = _save_universal(state, template)
                else:
                    cfg = mihomo_svc.generate_config_from_state(state)
                    if not cfg.strip():
                        return _api_error("Empty config", 400, ok=False)
                    ensure_mihomo_layout()
                    cfg = _save_generated(cfg.rstrip("\n"))
                    _sync_mihomo_managed_subscriptions(state, cfg)
                active_profile = get_active_profile_name()
                running_core = resolve_running_core_for_status(core_runtime().running)

                job = create_command_job(flag="-restart", stdin_data=None, cmd=None, use_pty=True)
                return (
                    jsonify(
                        {
                            "ok": True,
                            "active_profile": active_profile,
                            "config_length": len(cfg),
                            "warnings": warnings,
                            "restart_queued": True,
                            "restart_job_id": job.id,
                            "core": running_core,
                        }
                    ),
                    202,
                )
            except SourceError as exc:
                return _source_error(exc)
            except Exception as e:
                return _mihomo_exception(
                    "Не удалось сохранить конфиг Mihomo и поставить перезапуск в очередь.",
                    code="restart_prepare_failed",
                    hint="Проверьте конфиг и повторите попытку.",
                    exc=e,
                    status=400,
                )
        try:
            state = _mihomo_get_state_from_request()
            template = _universal_template(state)
            if template is not None:
                cfg, warnings = _save_universal(state, template)
                log = restart_mihomo_and_get_log()
            else:
                cfg, log, warnings = mihomo_svc.generate_save_and_restart(state, save_callback=_save_generated)
                _sync_mihomo_managed_subscriptions(state, cfg)
            return (
                jsonify({"ok": True, "config_length": len(cfg), "log": log, "warnings": warnings}),
                200,
            )
        except SourceError as exc:
            return _source_error(exc)
        except Exception as e:
            return _mihomo_exception(
                "Не удалось сохранить и перезапустить конфиг Mihomo.",
                code="restart_failed",
                hint="Проверьте входные данные и попробуйте снова.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/generate_apply")
    def api_mihomo_generate_apply():
        """Generate+save mihomo config and restart xkeen via background job.

        Why background job?
          - xkeen restart may take ~60s on routers;
          - the web UI can hang and the browser may abort the request.

        Response includes a job_id that can be polled via /api/run-command/<job_id>.
        """
        data = request.get_json(silent=True) or {}
        try:
            # If there is a raw YAML override from the editor – validate YAML syntax early.
            cfg_override = (data.get("configOverride") or "")
            if cfg_override.strip():
                ok_yaml, yaml_err = validate_yaml_syntax(cfg_override)
                if not ok_yaml:
                    return _mihomo_yaml_invalid()

            state = _mihomo_parse_state(data)
            template = _universal_template(state)
            if template is not None:
                cfg_to_save, warnings = _save_universal(state, template, override=cfg_override)
            else:
                cfg_generated, warnings = mihomo_svc.generate_preview(data)
                cfg_to_save = cfg_override.rstrip("\n") if cfg_override.strip() else (cfg_generated or "")
                if not cfg_to_save.strip():
                    return _api_error("Empty config", 400, ok=False)

                ensure_mihomo_layout()
                from_generator = _same_config_text(cfg_to_save, cfg_generated)
                cfg_to_save = _save_generated(cfg_to_save)
                if from_generator:
                    _sync_mihomo_managed_subscriptions(state, cfg_to_save)
            active_profile = get_active_profile_name()

            # Snapshot current running core (best-effort) so UI can warn when it's not mihomo.
            running_core = resolve_running_core_for_status(core_runtime().running)

            # Schedule xkeen restart in background.
            job = create_command_job(flag="-restart", stdin_data=None, cmd=None, use_pty=True)

            return (
                jsonify(
                    {
                        "ok": True,
                        "active_profile": active_profile,
                        "config_length": len(cfg_to_save),
                        "warnings": warnings,
                        "restart_queued": True,
                        "restart_job_id": job.id,
                        "core": running_core,
                    }
                ),
                202,
            )
        except SourceError as exc:
            return _source_error(exc)
        except FileNotFoundError as e:
            return _mihomo_exception(
                "Не найден требуемый файл Mihomo.",
                code="file_not_found",
                hint="Проверьте профиль и шаблоны Mihomo.",
                exc=e,
                status=404,
            )
        except ValueError as e:
            return _mihomo_exception(
                "Некорректные параметры генерации конфигурации.",
                code="invalid_config_params",
                hint="Проверьте параметры и попробуйте снова.",
                exc=e,
                status=400,
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось сгенерировать, сохранить и поставить перезапуск в очередь.",
                code="generate_apply_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=500,
            )

    @bp.post("/api/mihomo/save_raw")
    def api_mihomo_save_raw():
        """Save arbitrary YAML as active profile mihomo (with backup)."""
        data = request.get_json(silent=True) or {}
        cfg = (data.get("config") or "").rstrip()
        if not cfg:
            return _api_error("config is required", 400, ok=False)

        ok_yaml, yaml_err = validate_yaml_syntax(cfg)
        if not ok_yaml:
            return _mihomo_yaml_invalid()

        try:
            ensure_mihomo_layout()
            save_config(cfg)
            active = get_active_profile_name()
            return (
                jsonify({"ok": True, "active_profile": active, "config_length": len(cfg)}),
                200,
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось сохранить raw config.yaml.",
                code="save_raw_failed",
                hint="Проверьте конфиг и повторите попытку.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/restart_raw")
    def api_mihomo_restart_raw():
        """Save arbitrary YAML and restart mihomo (xkeen -restart)."""
        data = request.get_json(silent=True) or {}
        cfg = (data.get("config") or "").rstrip()
        if not cfg:
            return _api_error("config is required", 400, ok=False)

        ok_yaml, yaml_err = validate_yaml_syntax(cfg)
        if not ok_yaml:
            return _mihomo_yaml_invalid()

        try:
            ensure_mihomo_layout()
            log = restart_mihomo_and_get_log(cfg)
            return (
                jsonify({"ok": True, "config_length": len(cfg), "log": log}),
                200,
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось сохранить raw config.yaml и перезапустить Mihomo.",
                code="restart_raw_failed",
                hint="Проверьте конфиг и повторите попытку.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/validate_raw")
    def api_mihomo_validate_raw():
        """Validate YAML config with external Mihomo core (mihomo -t), without restart."""
        data = request.get_json(silent=True) or {}
        cfg = (data.get("config") or "").rstrip()

        try:
            ensure_mihomo_layout()

            # Если конфиг не прислали – читаем активный config.yaml
            if not cfg:
                try:
                    with open(MIHOMO_CONFIG_FILE, "r", encoding="utf-8") as f:
                        cfg = f.read()
                except FileNotFoundError:
                    return _api_error("active config.yaml not found", 404, ok=False)

            # Проверяем конфиг только через внешнее ядро Mihomo (mihomo -t)
            log_lines = []
            rc = 0

            try:
                mh_log = validate_config(new_content=cfg)
            except Exception as e:
                current_app.logger.exception("mihomo.validate_raw.runner_failed")
                mh_log = "Не удалось запустить проверку конфигурации Mihomo. Подробности смотрите в server logs."

            if mh_log:
                log_lines.append(mh_log)
                m = re.search(r"\[exit code:\s*(\d+)\]", mh_log)
                if m:
                    rc = int(m.group(1))

            log = "\n".join(log_lines)
            return jsonify({"ok": rc == 0, "log": log})
        except Exception as e:
            return _mihomo_exception(
                "Не удалось проверить конфигурацию Mihomo.",
                code="validate_failed",
                hint="Проверьте конфиг и повторите попытку.",
                exc=e,
                status=400,
            )


    # ---------- API: Mihomo YAML patch helpers (pure text) ----------

    _PATCH_MAX_BYTES = 512 * 1024  # 512KB

    def _patch_guard():
        cl = request.content_length
        if cl is not None and cl > _PATCH_MAX_BYTES:
            return _api_error("payload too large", 413, ok=False)
        return None

    def _norm_text(s: Any) -> str:
        if not isinstance(s, str):
            s = str(s or "")
        return s.replace("\r\n", "\n").replace("\r", "\n")

    def _norm_groups(v: Any):
        if v is None:
            return []
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        if isinstance(v, (list, tuple)):
            out = []
            for x in v:
                xs = str(x or "").strip()
                if xs:
                    out.append(xs)
            return out
        return []

    def _proxy_group_names(content: str):
        names = []
        in_groups = False
        for line in _norm_text(content).splitlines():
            stripped = line.lstrip()
            indent = len(line) - len(stripped)
            if indent == 0 and stripped.startswith("proxy-groups:"):
                in_groups = True
                continue
            if in_groups and indent == 0 and stripped and not stripped.startswith("#"):
                in_groups = False
            if in_groups and stripped.startswith("- name:"):
                raw = stripped.split(":", 1)[1].strip()
                if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
                    raw = raw[1:-1]
                if raw and raw not in names:
                    names.append(raw)
        return names

    def _infer_proxy_name_from_yaml(proxy_yaml: str) -> str:
        # best-effort: read first "- name:" line
        m = re.search(r"^\s*-\s*name:\s*(.+?)\s*$", proxy_yaml, flags=re.M)
        if not m:
            return ""
        raw = m.group(1).strip()
        # remove trailing comment (best-effort)
        if raw and raw[0] not in ("'", '"'):
            raw = re.sub(r"\s+#.*$", "", raw).strip()
        return raw.strip("'\"")

    def _batch_proxy_names_without_yaml(content: str):
        """Read the plain block-style proxies section on routers without PyYAML."""
        lines = content.splitlines()
        if any(re.match(r"^['\"]proxies['\"]\s*:", line) for line in lines):
            raise ValueError("Quoted proxies key requires a YAML parser.")
        headers = [idx for idx, line in enumerate(lines) if re.match(r"^proxies\s*:", line)]
        if len(headers) > 1:
            raise ValueError("Repeated proxies section.")
        if not headers:
            return [], []
        start = headers[0]
        header_value = re.sub(r"^proxies\s*:\s*", "", lines[start]).split("#", 1)[0].strip()
        if header_value not in ("", "[]", "null", "~"):
            raise ValueError("Unsupported proxies section.")
        end = len(lines)
        for idx in range(start + 1, len(lines)):
            line = lines[idx]
            if line.strip() and not line.lstrip().startswith("#") and not line.startswith((" ", "\t")):
                if line.startswith("-"):
                    raise ValueError("Unsupported proxy indentation.")
                end = idx
                break
        body = lines[start + 1:end]
        names = []
        for line in body:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if line.startswith("\t") or re.match(r"^  -\s", line) and not re.match(r"^  - name:\s*\S", line):
                raise ValueError("Unsupported proxy item.")
            match = re.match(r"^  - name:\s*(.+?)\s*$", line)
            if match:
                raw = match.group(1).strip()
                if raw.startswith('"'):
                    name = json.loads(raw)
                elif raw.startswith("'") and raw.endswith("'"):
                    name = raw[1:-1].replace("''", "'")
                else:
                    name = raw.split(" #", 1)[0].strip()
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("Invalid proxy name.")
                names.append(name)
            elif not line.startswith("    "):
                raise ValueError("Unsupported proxy indentation.")
        if header_value and any(line.strip() and not line.lstrip().startswith("#") for line in body):
            raise ValueError("Invalid proxies section.")
        if len(names) != len(set(names)):
            raise ValueError("Repeated proxy name.")
        return names, [line for line in body if line.strip()]

    def _batch_patch_without_yaml(content: str, items: list, selected: list, position: str = "end", replace_name: str = ""):
        if selected and re.search(r"(?m)^[ \t]+(?:['\"]proxies['\"]\s*:|proxies\s*:\s*[*&])", content):
            raise ValueError("Unsupported group proxy list without a YAML parser.")
        original_names, original_lines = _batch_proxy_names_without_yaml(content)
        names = set(original_names)
        normalized = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Invalid proxy item.")
            fragment = _norm_text(item.get("proxy_yaml") or "")
            name = str(item.get("proxy_name") or "").strip()
            lines = [line for line in fragment.splitlines() if line.strip()]
            if not lines or not re.match(r"^- name:\s*\S", lines[0]):
                raise ValueError("Invalid proxy fragment.")
            if any(not line.startswith(("  ", "#")) for line in lines[1:]):
                raise ValueError("Proxy fragment contains another top-level item.")
            parsed_names, _ = _batch_proxy_names_without_yaml("proxies:\n" + "\n".join("  " + line for line in lines))
            if len(parsed_names) != 1 or parsed_names[0] != name or (name in names and name != replace_name):
                raise ValueError("Invalid or repeated proxy name.")
            names.add(name)
            normalized.append((fragment, name))
        if position == "replace":
            if len(normalized) != 1 or replace_name not in original_names:
                raise ValueError("Replacement requires one existing proxy.")
            fragment, name = normalized[0]
            patched, changed = replace_proxy_in_config(content, replace_name, fragment)
            if not changed:
                raise ValueError("Proxy to replace was not found.")
            if name != replace_name:
                patched = rename_proxy_in_config(patched, replace_name, name)
            patched = insert_proxy_into_groups(patched, name, selected)
        else:
            patched = content
            ordered = reversed(normalized) if position == "start" else normalized
            for fragment, name in ordered:
                patched = apply_proxy_insert(patched, fragment, name, [] if position == "start" else selected, position=position)
            if position == "start":
                for _, name in normalized:
                    patched = insert_proxy_into_groups(patched, name, selected)
        patched_names, patched_lines = _batch_proxy_names_without_yaml(patched)
        expected_names = (original_names[:original_names.index(replace_name)] + [normalized[0][1]]
                          + original_names[original_names.index(replace_name) + 1:] if position == "replace"
                          else ([name for _, name in normalized] + original_names if position == "start"
                                else original_names + [name for _, name in normalized]))
        if patched_names != expected_names:
            raise ValueError("Proxy insertion changed existing items.")
        if position != "replace":
            old_lines = iter(patched_lines)
            if any(not any(line == current for current in old_lines) for line in original_lines):
                raise ValueError("Proxy insertion changed existing content.")
        return patched

    @bp.post("/api/mihomo/patch/apply_insert")
    def api_mihomo_patch_apply_insert():
        """Insert proxy YAML under `proxies:` and register it in target proxy-groups."""
        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        content = _norm_text(data.get("content") or "")
        proxy_yaml = _norm_text(data.get("proxy_yaml") or data.get("proxyYaml") or "")
        proxy_name = (data.get("proxy_name") or data.get("proxyName") or "").strip()
        groups = _norm_groups(data.get("groups") or data.get("target_groups"))

        # Extra safety when Content-Length is missing: avoid large payloads.
        if request.content_length is None:
            total = len(content) + len(proxy_yaml) + len(proxy_name) + sum(len(g) for g in groups)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        if not proxy_yaml.strip():
            return _api_error("proxy_yaml is required", 400, ok=False)

        if not proxy_name:
            proxy_name = _infer_proxy_name_from_yaml(proxy_yaml)
        if not proxy_name:
            return _api_error("proxy_name is required", 400, ok=False)

        try:
            known_groups = _norm_groups(_proxy_group_names(content))
            missing_groups = [group for group in groups if group not in known_groups]
            selected_groups = [group for group in groups if group in known_groups]
            patched = apply_proxy_insert(content, proxy_yaml, proxy_name, selected_groups)
            return jsonify(
                {
                    "ok": True,
                    "content": patched,
                    "attached_groups": selected_groups,
                    "missing_groups": missing_groups,
                }
            ), 200
        except Exception as e:
            return _mihomo_exception(
                "Не удалось вставить прокси в конфиг Mihomo.",
                code="apply_insert_failed",
                hint="Проверьте YAML прокси и список целевых групп.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/patch/apply_batch")
    def api_mihomo_patch_apply_batch():
        """Patch already parsed proxies atomically; never fetch or issue keys."""
        guard = _patch_guard()
        if guard is not None:
            return guard
        data = request.get_json(silent=True) or {}
        content = _norm_text(data.get("content") or "")
        items = data.get("proxies")
        groups = _norm_groups(data.get("groups"))
        position = str(data.get("position") or "end").strip().lower()
        replace_name = str(data.get("replace_name") or "").strip()
        if not isinstance(items, list) or not items or len(items) > 512:
            return _api_error("Ожидается от 1 до 512 узлов.", 400, ok=False)
        if position not in ("start", "end", "replace") or (position == "replace" and (len(items) != 1 or not replace_name)):
            return _api_error("Выберите место вставки или один узел для замены.", 400, ok=False)
        if position != "replace":
            replace_name = ""
        if re.search(r"(?m)^proxies\s*:\s*\[(?!\s*\])", content):
            return _api_error("Непустая flow-style секция proxies не поддерживается. Используйте блочный YAML.", 400, ok=False)
        known = _norm_groups(_proxy_group_names(content))
        selected = [group for group in groups if group in known]
        try:
            # Validate every item before producing any result. No file writes.
            try:
                import yaml
            except ImportError:
                yaml = None

            if yaml is None:
                patched = _batch_patch_without_yaml(content, items, selected, position, replace_name)
                return jsonify({"ok": True, "content": patched, "attached_groups": selected,
                                "missing_groups": [group for group in groups if group not in known]}), 200

            def checked_proxy_section(document):
                tree = yaml.compose(document)
                if tree is None:
                    return []
                if not isinstance(tree, yaml.MappingNode):
                    raise ValueError("Ожидается YAML-конфиг с разделами.")
                if sum(1 for key, _ in tree.value if key.value == "proxies") > 1:
                    raise ValueError("Повторяющийся раздел proxies.")
                parsed_document = yaml.safe_load(document)
                proxies = parsed_document.get("proxies")
                if proxies is None:
                    return []
                if not isinstance(proxies, list):
                    raise ValueError("Раздел proxies должен быть списком.")
                return proxies

            original_proxies = checked_proxy_section(content)
            normalized = []
            names = {str(proxy.get("name") or "").strip() for proxy in original_proxies if isinstance(proxy, dict)}
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("Некорректный элемент списка узлов.")
                fragment = _norm_text(item.get("proxy_yaml") or "")
                name = str(item.get("proxy_name") or "").strip()
                parsed = yaml.safe_load(fragment)
                if not isinstance(parsed, list) or len(parsed) != 1 or not isinstance(parsed[0], dict):
                    raise ValueError("Каждый элемент должен содержать один узел YAML.")
                if not name or parsed[0].get("name") != name or (name in names and name != replace_name):
                    raise ValueError("Проверьте имена импортируемых узлов.")
                names.add(name)
                normalized.append((fragment, name, parsed[0]))
            if position == "replace":
                if not isinstance(original_proxies, list) or replace_name not in [str(proxy.get("name") or "").strip() for proxy in original_proxies if isinstance(proxy, dict)]:
                    raise ValueError("Узел для замены не найден.")
                fragment, name, _parsed = normalized[0]
                patched, changed = replace_proxy_in_config(content, replace_name, fragment)
                if not changed:
                    raise ValueError("Узел для замены не найден.")
                if name != replace_name:
                    patched = rename_proxy_in_config(patched, replace_name, name)
                patched = insert_proxy_into_groups(patched, name, selected)
            else:
                patched = content
                ordered = reversed(normalized) if position == "start" else normalized
                for fragment, name, _parsed in ordered:
                    patched = apply_proxy_insert(patched, fragment, name, [] if position == "start" else selected, position=position)
                if position == "start":
                    for _, name, _parsed in normalized:
                        patched = insert_proxy_into_groups(patched, name, selected)
            patched_proxies = checked_proxy_section(patched)
            imported_proxies = [parsed for _fragment, _name, parsed in normalized]
            if position == "replace":
                replace_index = next(i for i, proxy in enumerate(original_proxies)
                                     if isinstance(proxy, dict) and proxy.get("name") == replace_name)
                expected_proxies = original_proxies[:replace_index] + imported_proxies + original_proxies[replace_index + 1:]
            elif position == "start":
                expected_proxies = imported_proxies + original_proxies
            else:
                expected_proxies = original_proxies + imported_proxies
            if patched_proxies != expected_proxies:
                raise ValueError("Не удалось сохранить существующие узлы.")
            ok_yaml, _ = validate_yaml_syntax(patched)
            if not ok_yaml:
                raise ValueError("Результат вставки содержит некорректный YAML.")
            return jsonify({"ok": True, "content": patched, "attached_groups": selected,
                            "missing_groups": [group for group in groups if group not in known]}), 200
        except Exception:
            return _api_error("Не удалось подготовить список узлов. Проверьте YAML и имена.", 400, ok=False)

    @bp.post("/api/mihomo/patch/attach_providers")
    def api_mihomo_patch_attach_providers():
        """Attach proxy-provider names to selected proxy-groups via `use:`."""
        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        content = _norm_text(data.get("content") or "")
        providers = _norm_groups(data.get("providers") or data.get("provider_names"))
        groups = _norm_groups(data.get("groups") or data.get("target_groups"))
        known_groups = _norm_groups(_proxy_group_names(content))
        missing_groups = [group for group in groups if group not in known_groups]
        selected_groups = [group for group in groups if group in known_groups]

        if not providers:
            return _api_error("providers are required", 400, ok=False)

        try:
            import yaml

            before = yaml.safe_load(content) or {}
            if not isinstance(before, dict):
                raise ValueError("Ожидается YAML-конфиг с разделами.")
            patched = content
            for provider_name in providers:
                patched = insert_provider_into_groups(patched, provider_name, selected_groups)
            after = yaml.safe_load(patched) or {}
            if not isinstance(after, dict):
                raise ValueError("Получен некорректный YAML-конфиг.")
            tree = yaml.compose(patched)
            if isinstance(tree, yaml.MappingNode):
                for key, value in tree.value:
                    if key.value != "proxy-groups" or not isinstance(value, yaml.SequenceNode):
                        continue
                    for group in value.value:
                        if isinstance(group, yaml.MappingNode) and sum(1 for field, _ in group.value if field.value == "use") > 1:
                            raise ValueError("Повторяющийся ключ use в группе.")
            if any(before.get(key) != after.get(key) for key in (before.keys() | after.keys()) - {"proxy-groups"}):
                raise ValueError("Изменились посторонние разделы конфига.")
            old_groups = before.get("proxy-groups") or []
            new_groups = after.get("proxy-groups") or []
            if not isinstance(old_groups, list) or not isinstance(new_groups, list) or len(old_groups) != len(new_groups):
                raise ValueError("Не удалось сохранить группы.")
            for old_group, new_group in zip(old_groups, new_groups):
                if not isinstance(old_group, dict) or not isinstance(new_group, dict):
                    raise ValueError("Некорректная группа.")
                name = old_group.get("name")
                if name not in selected_groups:
                    if old_group != new_group:
                        raise ValueError("Изменилась невыбранная группа.")
                    continue
                if {k: v for k, v in old_group.items() if k != "use"} != {k: v for k, v in new_group.items() if k != "use"}:
                    raise ValueError("Изменились настройки группы.")
                old_use = old_group.get("use") or []
                expected_use = list(old_use) if isinstance(old_use, list) else None
                if expected_use is None:
                    raise ValueError("Неподдерживаемый список provider.")
                for provider_name in providers:
                    if provider_name not in expected_use:
                        expected_use.append(provider_name)
                if new_group.get("use") != expected_use:
                    raise ValueError("Не удалось подключить provider к группе.")
            return jsonify(
                {
                    "ok": True,
                    "content": patched,
                    "attached_groups": selected_groups,
                    "missing_groups": missing_groups,
                }
            ), 200
        except yaml.YAMLError:
            return _mihomo_error(
                "Не удалось подключить provider к группам Mihomo.",
                400,
                code="attach_provider_failed",
                hint="Проверьте YAML и список групп.",
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось подключить provider к группам Mihomo.",
                code="attach_provider_failed",
                hint="Проверьте список групп и секцию proxy-groups.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/patch/rename_proxy")
    def api_mihomo_patch_rename_proxy():
        """Rename proxy and update its usages in proxy-groups."""
        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        content = _norm_text(data.get("content") or "")
        old_name = (data.get("old_name") or data.get("oldName") or "").strip()
        new_name = (data.get("new_name") or data.get("newName") or "").strip()

        if request.content_length is None:
            total = len(content) + len(old_name) + len(new_name)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        if not old_name or not new_name:
            return _api_error("old_name and new_name are required", 400, ok=False)

        try:
            patched = rename_proxy_in_config(content, old_name, new_name)
            return jsonify({"ok": True, "content": patched}), 200
        except Exception as e:
            return _mihomo_exception(
                "Не удалось переименовать прокси в конфиге Mihomo.",
                code="rename_proxy_failed",
                hint="Проверьте имена прокси и попробуйте снова.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/patch/replace_proxy")
    def api_mihomo_patch_replace_proxy():
        """Replace one proxy block inside `proxies:` section by name."""
        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        content = _norm_text(data.get("content") or "")
        proxy_name = (data.get("proxy_name") or data.get("proxyName") or "").strip()
        proxy_yaml = _norm_text(data.get("proxy_yaml") or data.get("proxyYaml") or "")

        if request.content_length is None:
            total = len(content) + len(proxy_name) + len(proxy_yaml)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        if not proxy_name or not proxy_yaml.strip():
            return _api_error("proxy_name and proxy_yaml are required", 400, ok=False)

        try:
            patched, changed = replace_proxy_in_config(content, proxy_name, proxy_yaml)
            return jsonify({"ok": True, "content": patched, "changed": bool(changed)}), 200
        except Exception as e:
            return _mihomo_exception(
                "Не удалось заменить прокси в конфиге Mihomo.",
                code="replace_proxy_failed",
                hint="Проверьте YAML прокси и попробуйте снова.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/parse/wireguard")
    def api_mihomo_parse_wireguard():
        """Parse WireGuard/AmneziaWG config text and return Mihomo proxy YAML block."""
        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        text = _norm_text(data.get("text") or "")
        name = (data.get("name") or "").strip() or None

        if request.content_length is None:
            total = len(text) + (len(name) if name else 0)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        if not text.strip():
            return _api_error("text is required", 400, ok=False)

        try:
            r = parse_wireguard(text, custom_name=name)
            return jsonify({"ok": True, "proxy_name": r.name, "proxy_yaml": r.yaml}), 200
        except Exception as e:
            return _mihomo_exception(
                "Не удалось преобразовать WireGuard-конфиг в формат Mihomo.",
                code="parse_wireguard_failed",
                hint="Проверьте содержимое конфигурации и попробуйте снова.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/parse/amnezia-premium")
    def api_mihomo_parse_amnezia_premium():
        """Resolve one or more Amnezia Premium locations to Mihomo proxies."""
        from services.amnezia_premium import import_connection_key as _amnezia_import_connection_key

        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        text = _norm_text(data.get("text") or "")
        name = (data.get("name") or "").strip() or None
        raw_requested_codes = data.get("server_country_codes") or []
        if not isinstance(raw_requested_codes, list):
            raw_requested_codes = []
        requested_codes = []
        for raw_code in raw_requested_codes:
            code = str(raw_code or "").strip().upper()
            if code and code not in requested_codes:
                requested_codes.append(code)

        if request.content_length is None:
            total = len(text) + (len(name) if name else 0) + sum(len(code) for code in requested_codes)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        if not text.strip():
            return _api_error("text is required", 400, ok=False)

        try:
            if requested_codes:
                location_names = {
                    str(item.get("code") or "").strip().upper(): str(item.get("name") or "").strip()
                    for item in (data.get("locations") or [])
                    if isinstance(item, dict) and str(item.get("code") or "").strip()
                }
                existing_names = {
                    str(item or "").strip()
                    for item in (data.get("existing_names") or [])
                    if str(item or "").strip()
                }
                proxies = []
                failed_locations = []
                for code in requested_codes:
                    label = location_names.get(code) or f"Amnezia Premium {code}"
                    try:
                        wireguard_config = _amnezia_import_connection_key(
                            text,
                            server_country_code=code,
                            display_name=label,
                        )
                        parsed = parse_wireguard(
                            wireguard_config,
                            custom_name=name or f"{code} {label}",
                        )
                        proxy_name = parsed.name
                        duplicate_names = {proxy_name, label}
                        if name:
                            duplicate_names.add(name)
                        suffix = 2
                        while proxy_name in existing_names or bool(duplicate_names & existing_names):
                            proxy_name = f"{parsed.name}_{suffix}"
                            suffix += 1
                            duplicate_names = {proxy_name}
                        if proxy_name != parsed.name:
                            parsed = parse_wireguard(wireguard_config, custom_name=proxy_name)
                        existing_names.add(proxy_name)
                        proxies.append(
                            {"proxy_name": parsed.name, "proxy_yaml": parsed.yaml}
                        )
                    except ValueError as exc:
                        failed_locations.append({"code": code, "name": label, "error": str(exc)})
                if not proxies:
                    message = (
                        failed_locations[0]["error"]
                        if failed_locations
                        else "Не удалось получить выбранные локации Amnezia Premium."
                    )
                    raise ValueError(message)
                return jsonify(
                    {
                        "ok": True,
                        "proxies": proxies,
                        "failed_locations": failed_locations,
                    }
                ), 200

            wireguard_config = _amnezia_import_connection_key(text)
            parsed = parse_wireguard(wireguard_config, custom_name=name)
            return jsonify({"ok": True, "proxy_name": parsed.name, "proxy_yaml": parsed.yaml}), 200
        except ValueError as e:
            return _mihomo_exception(
                str(e) or "Не удалось получить конфигурацию Amnezia Premium.",
                code="parse_amnezia_premium_failed",
                hint=(
                    "Вставьте ключ vpn:// целиком. При импорте он однократно запрашивает "
                    "AmneziaWG-конфигурацию у Amnezia; ключ не сохраняется в Xkeen."
                ),
                exc=e,
                status=400,
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось получить конфигурацию Amnezia Premium.",
                code="parse_amnezia_premium_failed",
                hint="Проверьте ключ, состояние подписки и подключение к интернету.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/amnezia-premium/locations")
    def api_mihomo_amnezia_premium_locations():
        """Return locations available to an Amnezia Premium connection key."""
        from services.amnezia_premium import list_available_locations as _amnezia_list_available_locations

        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        text = _norm_text(data.get("text") or "")
        if request.content_length is None and len(text) > _PATCH_MAX_BYTES:
            return _api_error("payload too large", 413, ok=False)
        if not text.strip():
            return _api_error("text is required", 400, ok=False)

        try:
            locations = _amnezia_list_available_locations(text)
            return jsonify({"ok": True, "locations": locations}), 200
        except ValueError as e:
            return _mihomo_exception(
                str(e) or "Не удалось получить список локаций Amnezia Premium.",
                code="amnezia_premium_locations_failed",
                hint="Проверьте ключ и состояние подписки.",
                exc=e,
                status=400,
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось получить список локаций Amnezia Premium.",
                code="amnezia_premium_locations_failed",
                hint="Проверьте ключ, подписку и подключение к интернету.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/parse/openvpn")
    def api_mihomo_parse_openvpn():
        """Parse OpenVPN .ovpn config text and return Mihomo proxy YAML block."""
        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        text = _norm_text(data.get("text") or "")
        name = (data.get("name") or "").strip() or None

        if request.content_length is None:
            total = len(text) + (len(name) if name else 0)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        if not text.strip():
            return _api_error("text is required", 400, ok=False)

        try:
            r = parse_openvpn(text, custom_name=name)
            return jsonify({"ok": True, "proxy_name": r.name, "proxy_yaml": r.yaml}), 200
        except Exception as e:
            return _mihomo_exception(
                "Не удалось преобразовать OpenVPN-конфиг в формат Mihomo.",
                code="parse_openvpn_failed",
                hint="Проверьте .ovpn: нужны remote, <ca>, <tls-crypt> и cert/key либо auth-user-pass.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/parse/tailscale")
    def api_mihomo_parse_tailscale():
        """Parse Tailscale outbound settings and return Mihomo proxy YAML block."""
        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        text = _norm_text(data.get("text") or "")
        name = (data.get("name") or "").strip() or None

        if request.content_length is None:
            total = len(text) + (len(name) if name else 0)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        if not text.strip():
            return _api_error("text is required", 400, ok=False)

        try:
            r = parse_tailscale(text, custom_name=name)
            return jsonify({"ok": True, "proxy_name": r.name, "proxy_yaml": r.yaml}), 200
        except Exception as e:
            return _mihomo_exception(
                "Не удалось преобразовать Tailscale-параметры в формат Mihomo.",
                code="parse_tailscale_failed",
                hint="Укажите auth-key/hostname/state-dir или tailscale:// URL с параметрами.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/node/import-draft")
    def api_mihomo_node_import_draft():
        """Parse node material and return a patched config draft without saving it."""
        from services.mihomo_node_import import build_mihomo_node_draft
        from services.amnezia_premium import (
            import_connection_key as _amnezia_import_connection_key,
            is_amnezia_premium_connection_key as _is_amnezia_premium_connection_key,
        )
        from services.subscription_source import SourceError, describe_source

        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        content = _norm_text(data.get("content") or data.get("config") or "")
        source = _norm_text(data.get("source") or data.get("input") or data.get("text") or "")
        mode = str(data.get("mode") or "auto").strip().lower()
        groups = _norm_groups(data.get("groups") or [])
        auto_update_subscriptions = bool(data.get("auto_update_subscriptions", False))
        try:
            interval_hours = max(1, min(int(data.get("interval_hours", 24)), 168))
        except Exception:
            interval_hours = 24
        parsed_xray_sources = []

        if mode == "amnezia-premium" or (
            mode == "auto" and _is_amnezia_premium_connection_key(source)
        ):
            try:
                source = _amnezia_import_connection_key(source)
                mode = "wireguard"
            except ValueError as exc:
                return _mihomo_error(
                    str(exc) or "Не удалось получить конфигурацию Amnezia Premium.",
                    status=400,
                    code="mihomo_node_import_invalid",
                )

        if request.content_length is None:
            total = len(content) + len(source) + sum(len(group) for group in groups)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        def parse_xray_subscription(url: str, existing_names):
            from services.mihomo_xray_json import (
                STRUCTURED_PROFILE_MESSAGE,
                STRUCTURED_PROFILE_REASON,
                SubscriptionPlaceholderError as _XraySubscriptionPlaceholderError,
                convert_subscription_source_text as _xray_convert_subscription_source_text,
            )
            body, headers = _xray_fetch_subscription_body(url)
            source_info = describe_source(body, url=url, headers=headers, max_bytes=4 * 1024 * 1024)
            if source_info.format in {"html", "age", "routing-json", "routing-link"}:
                raise source_info.error(field="source")
            try:
                proxies, skipped, _source_format = _xray_convert_subscription_source_text(
                    source_info.content,
                    existing_names=list(existing_names),
                )
            except _XraySubscriptionPlaceholderError as exc:
                raise ValueError(
                    "Провайдер не принял клиент или HWID и вернул служебную заглушку вместо реальных узлов."
                    if str(getattr(exc, "kind", "") or "") == "unsupported-client"
                    else "Провайдер вернул HWID-заглушку вместо реальных узлов."
                ) from exc
            except ValueError as exc:
                if str(exc or "") == "not_xray_json":
                    return None
                raise
            if not proxies:
                if any(item["reason"] == STRUCTURED_PROFILE_REASON for item in skipped):
                    raise ValueError(STRUCTURED_PROFILE_MESSAGE)
                raise ValueError("В подписке не найдено поддерживаемых узлов.")
            parsed_xray_sources.append((url, list(proxies)))
            return proxies, len(skipped or [])

        def provider_target(url: str):
            policy = _mihomo_provider_url_policy()
            reason = _mihomo_provider_policy_block_reason(url, policy)
            if reason:
                raise ValueError(f"URL подписки заблокирован: {reason}")

            ordinary_adapter = _mihomo_provider_adapter_url(url, insecure=False)
            try:
                probe = _mh_hwid_probe_subscription_safe(
                    url,
                    headers={},
                    insecure=False,
                    timeout=8.0,
                    prefer="head_then_range_get",
                    policy=policy,
                )
            except Exception:
                return ordinary_adapter
            if not isinstance(probe, dict) or probe.get("ok") is not True:
                return ordinary_adapter

            current_summary: Dict[str, Any] | None = None
            direct_headers = _mihomo_provider_direct_headers()
            if direct_headers:
                try:
                    payload, meta = _mh_hwid_fetch_provider_payload(
                        url,
                        headers=direct_headers,
                        insecure=False,
                        timeout=8.0,
                        policy=policy,
                    )
                    current_summary = _mihomo_provider_payload_summary(payload, meta)
                    if current_summary.get("has_nodes"):
                        if current_summary.get("converted"):
                            return _mihomo_provider_adapter_url(url, insecure=False, direct_profile=True)
                        return url, direct_headers
                except Exception:
                    current_summary = None

            markers = dict(probe.get("hwid_response_headers") or {})
            if current_summary:
                markers.update(current_summary.get("hwid_response_headers") or {})
            needs_hwid = _mihomo_hwid_headers_suggest_required(markers) or bool(
                current_summary and current_summary.get("hwid_placeholder_provider")
            )
            if needs_hwid:
                try:
                    device = _mh_hwid_get_device_info()
                    payload, meta = _mh_hwid_fetch_provider_payload(
                        url,
                        headers=device.get("headers") or {},
                        insecure=False,
                        timeout=8.0,
                        policy=_mihomo_hwid_url_policy(),
                    )
                    hwid_summary = _mihomo_provider_payload_summary(payload, meta)
                    current_count = int((current_summary or {}).get("node_count") or 0)
                    if hwid_summary.get("has_nodes") and int(hwid_summary.get("node_count") or 0) > current_count:
                        return (
                            f"http://127.0.0.1:{_ui_loopback_port()}/mihomo/hwid/provider.yaml?"
                            + urllib.parse.urlencode({"url": url, "insecure": "0"})
                        )
                except Exception:
                    pass
            return ordinary_adapter

        try:
            result = build_mihomo_node_draft(
                content=content,
                source=source,
                mode=mode,
                groups=groups,
                xray_subscription_parser=parse_xray_subscription,
                provider_url_factory=provider_target,
            )
        except SourceError as exc:
            return _mihomo_error(str(exc), status=exc.status, code=exc.code, hint=exc.hint, field=exc.field or "source")
        except ValueError as exc:
            return _mihomo_error(
                str(exc) or "Не удалось добавить узел Mihomo.",
                status=400,
                code="mihomo_node_import_invalid",
            )
        except Exception as exc:
            return _mihomo_exception(
                "Не удалось разобрать или добавить узел Mihomo.",
                code="mihomo_node_import_failed",
                hint="Проверьте ссылку, тип импорта и доступность подписки.",
                exc=exc,
                status=400,
            )

        registered_subscriptions = 0
        subscription_warning = ""
        if auto_update_subscriptions and parsed_xray_sources:
            for url, proxies in parsed_xray_sources:
                try:
                    _mh_sub_sync_imported_xray_subscription(
                        ui_state_dir,
                        url=url,
                        config_text=result.content,
                        proxy_yamls=[proxy.yaml for proxy in proxies],
                        groups=groups,
                        interval_hours=interval_hours,
                        refresh_parser="xray-json",
                    )
                    registered_subscriptions += 1
                except Exception as exc:
                    subscription_warning = str(exc or "Не удалось сохранить автообновление подписки.")
                    current_app.logger.warning(
                        "mihomo.node_import.subscription_register_failed: %s",
                        subscription_warning,
                    )

        return jsonify(
            {
                "ok": True,
                "content": result.content,
                "inserted_names": list(result.inserted_names),
                "inserted_kind": result.inserted_kind,
                "skipped_count": result.skipped_count,
                "registered_subscriptions": registered_subscriptions,
                "subscription_warning": subscription_warning,
                "highlight": {
                    "start": result.highlight_start,
                    "end": result.highlight_end,
                },
            }
        ), 200

    @bp.get("/api/mihomo/subscriptions")
    def api_mihomo_subscriptions_list():
        """List Xray-JSON subscriptions managed through the Mihomo generator."""
        try:
            private = {"node_template", "migration_url", "previous_url", "previous_request"}
            return (
                jsonify(
                    {
                        "ok": True,
                        "subscriptions": [{k: v for k, v in entry.items() if k not in private}
                                          for entry in _mh_sub_list_subscriptions(ui_state_dir)],
                    }
                ),
                200,
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось прочитать подписки Mihomo.",
                code="mihomo_subscription_list_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=500,
            )

    @bp.post("/api/mihomo/subscriptions/<string:sub_id>/refresh")
    def api_mihomo_subscription_refresh(sub_id: str):
        """Refresh one managed Mihomo Xray-JSON subscription now."""
        try:
            result = _mh_sub_refresh_subscription(
                ui_state_dir,
                sub_id,
                mihomo_config_file=MIHOMO_CONFIG_FILE,
                restart_xkeen=restart_xkeen,
                restart=_bool_arg("restart", True),
                force=_bool_arg("force", False),
                save_callback=save_config,
            )
        except KeyError:
            return _mihomo_error("Подписка не найдена.", status=404, ok=False, code="subscription_not_found")
        except Exception as e:
            return _mihomo_exception(
                "Не удалось обновить подписку Mihomo.",
                code="mihomo_subscription_refresh_failed",
                hint="Проверьте URL подписки и server logs.",
                exc=e,
                status=500,
            )
        status = 200 if result.get("ok") else (409 if result.get("error") == "active_config_changed" else 400)
        return jsonify(result), status

    @bp.post("/api/mihomo/subscriptions/<string:sub_id>")
    def api_mihomo_subscription_update(sub_id: str):
        """Update settings for one managed Mihomo Xray-JSON subscription."""
        payload = request.get_json(silent=True) or {}
        try:
            subscription = _mh_sub_update_subscription_settings(ui_state_dir, sub_id, payload)
        except KeyError:
            return _mihomo_error("Подписка не найдена.", status=404, ok=False, code="subscription_not_found")
        except Exception as e:
            return _mihomo_exception(
                "Не удалось сохранить настройки подписки Mihomo.",
                code="mihomo_subscription_update_failed",
                hint="Интервал должен быть от 1 до 168 часов.",
                exc=e,
                status=400,
            )
        return jsonify({"ok": True, "subscription": subscription}), 200

    @bp.delete("/api/mihomo/subscriptions/<string:sub_id>")
    def api_mihomo_subscription_delete(sub_id: str):
        """Delete one managed Mihomo Xray-JSON subscription entry."""
        guard = _patch_guard()
        if guard is not None:
            return guard

        payload = request.get_json(silent=True) or {}
        remove_blocks = _bool_arg("remove_blocks", False) or bool(
            payload.get("remove_blocks") or payload.get("removeConfigBlocks")
        )
        raw_content = payload.get("content", payload.get("config", payload.get("config_text")))
        config_text = _norm_text(raw_content) if isinstance(raw_content, str) else None

        if request.content_length is None and config_text is not None:
            total = len(config_text) + len(sub_id)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        try:
            result = _mh_sub_delete_subscription(
                ui_state_dir,
                sub_id,
                mihomo_config_file=MIHOMO_CONFIG_FILE,
                remove_config_blocks=remove_blocks,
                config_text=config_text,
                save_callback=save_config,
            )
        except KeyError:
            return _mihomo_error("Подписка не найдена.", status=404, ok=False, code="subscription_not_found")
        except RuntimeError as e:
            code = str(e) or "mihomo_subscription_delete_refused"
            return _mihomo_error(
                "Не удалось удалить подписку Mihomo.",
                status=400,
                ok=False,
                code=code,
                hint="Проверьте, что запись относится к Xray-JSON блоку proxies.",
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось удалить подписку Mihomo.",
                code="mihomo_subscription_delete_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=500,
            )
        return jsonify(result), 200

    @bp.post("/api/mihomo/subscriptions/refresh-due")
    def api_mihomo_subscriptions_refresh_due():
        """Refresh every due managed Mihomo Xray-JSON subscription."""
        try:
            results = _mh_sub_refresh_due_subscriptions(
                ui_state_dir,
                mihomo_config_file=MIHOMO_CONFIG_FILE,
                restart_xkeen=restart_xkeen,
                restart=_bool_arg("restart", True),
                save_callback=save_config,
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось обновить подписки Mihomo.",
                code="mihomo_subscription_refresh_due_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=500,
            )
        ok_count = sum(1 for item in results if item.get("ok"))
        return jsonify({"ok": True, "updated": len(results), "ok_count": ok_count, "results": results}), 200

    @bp.post("/api/mihomo/subscriptions/align-schedule")
    def api_mihomo_subscriptions_align_schedule():
        """Свести сроки обновления подписок Mihomo к одному моменту."""
        dry = _bool_arg("dry", False)
        try:
            plan = (
                _mh_sub_plan_schedule_alignment(ui_state_dir)
                if dry
                else _mh_sub_apply_schedule_alignment(ui_state_dir)
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось выровнять расписание подписок Mihomo.",
                code="mihomo_subscription_align_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=500,
            )
        return jsonify({"ok": True, "dry": dry, **plan}), 200

    @bp.post("/api/mihomo/subscriptions/imported-xray")
    def api_mihomo_subscription_register_imported_xray():
        """Register an Xray-JSON subscription inserted via the raw Mihomo import modal."""
        guard = _patch_guard()
        if guard is not None:
            return guard

        payload = request.get_json(silent=True) or {}
        config_text = _norm_text(payload.get("config") or payload.get("config_text") or payload.get("content") or "")
        url = (payload.get("url") or "").strip()
        proxies_raw = payload.get("proxies") or payload.get("proxy_yamls") or []
        if not isinstance(proxies_raw, list):
            proxies_raw = []

        proxy_yamls = []
        for item in proxies_raw:
            if isinstance(item, dict):
                value = item.get("proxy_yaml") or item.get("proxyYaml") or item.get("content") or ""
            else:
                value = item
            if str(value or "").strip():
                proxy_yamls.append(str(value))

        if request.content_length is None:
            total = len(config_text) + len(url) + sum(len(item) for item in proxy_yamls)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        if not url or not config_text.strip() or not proxy_yamls:
            return _api_error("url, config and proxies are required", 400, ok=False)

        try:
            subscription = _mh_sub_sync_imported_xray_subscription(
                ui_state_dir,
                url=url,
                config_text=config_text,
                proxy_yamls=proxy_yamls,
                groups=_norm_groups(payload.get("groups") or []),
                interval_hours=payload.get("interval_hours", payload.get("intervalHours")),
                tag=(payload.get("tag") or "").strip() or None,
                refresh_parser=payload.get("refresh_parser", payload.get("refreshParser")),
                connection_options=payload.get("connection_options", payload.get("connectionOptions")),
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось сохранить настройки автообновления Xray-JSON.",
                code="mihomo_subscription_import_register_failed",
                hint="Проверьте URL подписки, YAML preview и попробуйте снова.",
                exc=e,
                status=400,
            )
        return jsonify({"ok": True, "subscription": subscription}), 200

    @bp.post("/api/mihomo/parse/xray-json")
    def api_mihomo_parse_xray_json():
        """Detect/parse an Xray JSON or share-link subscription into Mihomo proxies.

        Accepts ``{"url": ...}`` (server fetches via the SSRF-safe subscription
        fetcher) or ``{"text": ...}`` (caller-supplied body).  Optional
        ``existing_names`` is a list of proxy names already present in the target
        config — used to keep generated names unique without a second roundtrip.

        Response on success::

            {"ok": true, "count": N,
             "proxies": [{"proxy_name": "...", "proxy_yaml": "- name: ...\\n..."}],
             "proxies_yaml": "proxies:\\n  - name: ...",
             "skipped": [{"name": "...", "reason": "..."}]}

        Distinct error codes the frontend can branch on:
          - ``not_xray_json`` (422): body parses but isn't recognizable as Xray JSON.
          - ``no_supported_proxies`` (422): JSON parsed but every outbound was skipped.
          - ``url_blocked`` (400): URL policy rejected the destination.
          - ``size_limit`` (413): subscription body exceeded ``XKEEN_SUBSCRIPTION_MAX_BYTES``.
          - ``fetch_failed`` (502): network/HTTP error talking to upstream.
        """
        from services.mihomo_xray_json import (
            STRUCTURED_PROFILE_MESSAGE,
            STRUCTURED_PROFILE_REASON,
            SubscriptionPlaceholderError as _XraySubscriptionPlaceholderError,
            convert_subscription_source_text as _xray_convert_subscription_source_text,
            format_proxies_section as _xray_format_proxies_section,
        )
        from services.xray_subscriptions import (
            SubscriptionPlaceholderError as _XrayFetchPlaceholderError,
            _happ_helper_error_message,
        )
        from services.subscription_source import SourceError, describe_source

        guard = _patch_guard()
        if guard is not None:
            return guard

        data = request.get_json(silent=True) or {}
        url = (data.get("url") or "").strip()
        text = _norm_text(data.get("text") or "")
        existing_names_raw = data.get("existing_names") or []
        existing_names = [str(n) for n in existing_names_raw if str(n or "").strip()] if isinstance(existing_names_raw, list) else []

        if request.content_length is None:
            total = len(url) + len(text) + sum(len(n) for n in existing_names)
            if total > _PATCH_MAX_BYTES:
                return _api_error("payload too large", 413, ok=False)

        if not url and not text:
            return _api_error("url or text is required", 400, ok=False)

        _headers = {}
        if url and not text:
            try:
                text, _headers = _xray_fetch_subscription_body(url)
            except _XrayFetchPlaceholderError as e:
                return _mihomo_error(
                    str(e),
                    status=422,
                    code="subscription_placeholder",
                    hint="Проверьте данные устройства/HWID и повторите импорт исходной ссылки.",
                )
            except RuntimeError as e:
                reason = str(e or "")
                if reason.startswith("url_blocked:"):
                    return _mihomo_error(
                        "URL заблокирован политикой подписок: " + reason.split(":", 1)[1],
                        status=400,
                        code="url_blocked",
                    )
                if reason == "size_limit":
                    return _mihomo_error(
                        "Подписка превышает разрешённый размер.",
                        status=413,
                        code="size_limit",
                    )
                if reason.startswith("happ_helper_") or reason.startswith("happ_decryptor_"):
                    if happ_links.decryptor_failure_message(reason):
                        hint = "Затем повторите попытку."
                    else:
                        hint = (
                            f"Проверьте {happ_links.HAPP_HELPER_CMD_ENV} "
                            f"и {happ_links.HAPP_DECRYPTOR_CMD_ENV}. "
                            f"Для сетевого fallback можно задать {happ_links.HAPP_DECRYPTOR_REMOTE_URL_ENV}, "
                            "затем повторите попытку."
                        )
                    return _mihomo_error(
                        _happ_helper_error_message(reason),
                        status=422,
                        code="happ_helper_failed",
                        hint=hint,
                    )
                return _mihomo_fetch_failed_response(reason)
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                return _mihomo_fetch_failed_response(_subscription_fetch_failure_reason(e))
            except Exception as e:
                return _mihomo_exception(
                    "Не удалось скачать подписку.",
                    code="fetch_failed",
                    hint="Проверьте URL и сетевую доступность.",
                    exc=e,
                    status=502,
                )
            if happ_links.looks_like_html_landing(
                text,
                content_type=(_headers or {}).get("content-type"),
            ) and happ_links.extract_happ_links(text):
                helper_error = str((_headers or {}).get(happ_links.HAPP_ERROR_HEADER) or "").strip()
                hint = (
                    "Эта ссылка ведет на страницу установки приложения, а не на прямой Xray JSON URL. "
                    "Для такого формата панели нужна настроенная утилита ссылок подписок."
                )
                decryptor_message = happ_links.decryptor_failure_message(helper_error)
                if decryptor_message:
                    hint += " " + decryptor_message
                elif helper_error == "happ_helper_not_configured":
                    hint += f" Настройте {happ_links.HAPP_HELPER_CMD_ENV}."
                elif helper_error.startswith("happ_helper_"):
                    hint += " Утилита ссылок подписок не смогла расшифровать ссылку."
                return _mihomo_error(
                    "URL возвращает страницу установки приложения, а не прямую Xray-JSON подписку.",
                    status=422,
                    code="happ_landing_page",
                    hint=hint,
                )

        try:
            source = describe_source(text, url=url, headers=_headers, max_bytes=4 * 1024 * 1024)
            if source.format in {"html", "age", "routing-json", "routing-link"}:
                raise source.error(field="url" if url else "text")
            proxies, skipped, source_format = _xray_convert_subscription_source_text(
                source.content, existing_names=existing_names
            )
        except SourceError as exc:
            return _source_error(exc, default_field="url" if url else "text")
        except _XraySubscriptionPlaceholderError as e:
            kind = str(getattr(e, "kind", "") or "")
            return _mihomo_error(
                (
                    "Провайдер не принял клиент или HWID и вернул служебную заглушку вместо реальных узлов."
                    if kind == "unsupported-client"
                    else "Провайдер вернул HWID-заглушку вместо реальных узлов."
                ),
                status=422,
                code="subscription_placeholder",
                hint="Проверьте данные устройства/HWID и повторите импорт исходной ссылки.",
            )
        except ValueError:
            return _mihomo_error(
                "Не похоже на Xray JSON или URI-подписку.",
                status=422,
                code="not_xray_json",
                hint="Если это обычная Mihomo/Clash YAML-подписка — добавьте её как proxy-provider.",
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось разобрать Xray-подписку.",
                code="parse_xray_json_failed",
                hint="Проверьте содержимое подписки и попробуйте снова.",
                exc=e,
                status=400,
            )

        structured_profiles = sum(item["reason"] == STRUCTURED_PROFILE_REASON for item in skipped)
        if not proxies:
            if structured_profiles:
                return _mihomo_error(
                    STRUCTURED_PROFILE_MESSAGE,
                    status=422,
                    code=STRUCTURED_PROFILE_REASON,
                    skipped=skipped,
                )
            return _mihomo_error(
                "В подписке не нашлось поддерживаемых прокси.",
                status=422,
                code="no_supported_proxies",
                hint="Поддерживаются VLESS-узлы (TCP/WS/gRPC/xhttp/HTTPUpgrade, TLS/Reality).",
                skipped=skipped,
            )

        warnings = list(source.warnings)
        if structured_profiles:
            warnings.append(
                "Доступные узлы можно добавить в текущий конфиг. "
                "Отдельные профили с балансировкой, резервированием или цепочками прокси пропущены."
            )
        return jsonify({
            "ok": True,
            "count": len(proxies),
            "proxies": [{"proxy_name": p.name, "proxy_yaml": p.yaml} for p in proxies],
            "proxies_yaml": _xray_format_proxies_section(proxies),
            "skipped": skipped,
            "source_format": source_format,
            "source": source.public(),
            "warnings": warnings,
        }), 200


    # ---------- Same-origin proxy: Mihomo external UI (Zashboard) ----------

    _MIHOMO_UI_DEFAULT_PORT = 9090
    _MIHOMO_UI_ALLOWED_PORTS_ENV = "XKEEN_MIHOMO_UI_ALLOWED_PORTS"
    _MIHOMO_UI_PUBLIC_SCHEME_ENV = "XKEEN_MIHOMO_UI_PUBLIC_SCHEME"
    _MIHOMO_UI_ALLOW_PROXY_FALLBACK_ENV = "XKEEN_MIHOMO_UI_ALLOW_PROXY_FALLBACK"
    _MIHOMO_UI_SENSITIVE_REQUEST_HEADERS = {
        'cookie',
        'authorization',
        'x-csrf-token',
    }
    _MIHOMO_UI_BLOCKED_RESPONSE_HEADERS = {
        'set-cookie',
        'server',
        'date',
        'access-control-allow-origin',
        'access-control-allow-credentials',
        'access-control-allow-headers',
        'access-control-allow-methods',
    }

    def _parse_allowed_mihomo_ui_ports() -> set[int]:
        raw = str(os.environ.get(_MIHOMO_UI_ALLOWED_PORTS_ENV) or "").strip()
        out: set[int] = set()
        if raw:
            for part in raw.split(","):
                token = str(part or "").strip()
                if not token:
                    continue
                try:
                    port = int(token)
                except Exception:
                    continue
                if 1 <= port <= 65535:
                    out.add(port)
        if not out:
            out.add(_MIHOMO_UI_DEFAULT_PORT)
        return out

    def _get_mihomo_ui_binding() -> tuple[str, int]:
        '''Parse external-controller host/port from the active config.yaml (best-effort).'''
        try:
            cfg = load_text(MIHOMO_CONFIG_FILE, default='') or ''
        except Exception:
            cfg = ''
        m = re.search(
            r"external-controller:\s*(?:['\"]?)((?:\[[^\]]+\])|(?:[^:\s'\"]+)):(\d+)(?:['\"]?)",
            cfg,
        )
        if m:
            try:
                host = str(m.group(1) or '').strip() or '0.0.0.0'
            except Exception:
                host = '0.0.0.0'
            try:
                port = int(m.group(2))
                if 1 <= port <= 65535:
                    return host, port
            except Exception:
                pass
        return '0.0.0.0', _MIHOMO_UI_DEFAULT_PORT

    def _get_mihomo_ui_port() -> int:
        '''Parse external-controller port from the active config.yaml (best-effort).

        We keep it strictly local (127.0.0.1) and use only this single port.
        '''
        return _get_mihomo_ui_binding()[1]

    def _mihomo_ui_port_allowed(port: int) -> bool:
        try:
            return int(port) in _parse_allowed_mihomo_ui_ports()
        except Exception:
            return False

    def _mihomo_ui_proxy_fallback_enabled() -> bool:
        return str(os.environ.get(_MIHOMO_UI_ALLOW_PROXY_FALLBACK_ENV) or "0").strip() == "1"

    def _mihomo_ui_bind_host_is_loopback(bind_host: str) -> bool:
        host = str(bind_host or "").strip().lower()
        host = host.strip("[]")
        return host in ("", "127.0.0.1", "localhost", "::1")

    def _get_mihomo_ui_public_scheme() -> str:
        raw = str(os.environ.get(_MIHOMO_UI_PUBLIC_SCHEME_ENV) or "").strip().lower()
        if raw in ("http", "https"):
            return raw
        return "http"

    def _get_request_host_name() -> str:
        try:
            parsed = urllib.parse.urlsplit(request.host_url or "")
            return str(parsed.hostname or "").strip()
        except Exception:
            return ""

    def _build_mihomo_ui_direct_base(port: int) -> str | None:
        host = _get_request_host_name()
        if not host:
            return None
        host_text = f'[{host}]' if ':' in host and not host.startswith('[') else host
        scheme = _get_mihomo_ui_public_scheme()
        return f"{scheme}://{host_text}:{int(port)}"

    _HOP_BY_HOP_HEADERS = {
        'connection',
        'keep-alive',
        'proxy-authenticate',
        'proxy-authorization',
        'te',
        'trailers',
        'transfer-encoding',
        'upgrade',
    }

    @bp.route('/mihomo_panel/', defaults={'path': ''}, methods=['GET', 'HEAD'])
    @bp.route('/mihomo_panel/<path:path>', methods=['GET', 'HEAD'])
    def mihomo_panel_proxy(path: str):
        '''Open Mihomo UI with a direct origin when possible.

        Default security posture:
        - prefer direct-origin redirect to Mihomo UI (`http://<router-host>:<port>/...`)
          so Zashboard does not inherit panel origin/cookies;
        - keep same-origin proxy only as an explicit loopback-only fallback.
        '''
        # Basic path hardening: disallow backslashes and parent traversal.
        sp = str(path or '')
        if '\\' in sp or any(seg == '..' for seg in sp.split('/')):
            return _api_error('bad path', 400, ok=False)

        bind_host, port = _get_mihomo_ui_binding()
        if not _mihomo_ui_port_allowed(port):
            return _api_error(
                f'Порт Mihomo UI {port} не разрешён политикой безопасности. '
                f'Разрешите его через {_MIHOMO_UI_ALLOWED_PORTS_ENV} или верните external-controller к {_MIHOMO_UI_DEFAULT_PORT}.',
                409,
                ok=False,
            )

        rel = sp.lstrip('/')
        qs = request.query_string.decode('utf-8', errors='ignore')

        if not _mihomo_ui_bind_host_is_loopback(bind_host):
            direct_base = _build_mihomo_ui_direct_base(port)
            if direct_base:
                direct_url = f"{direct_base}/{rel}" if rel else f"{direct_base}/"
                if qs:
                    direct_url = direct_url + '?' + qs
                resp = redirect(direct_url, code=302)
                resp.headers.setdefault('Cache-Control', 'no-store, no-cache, must-revalidate')
                resp.headers.setdefault('Pragma', 'no-cache')
                resp.headers.setdefault('Referrer-Policy', 'no-referrer')
                return resp

        if not _mihomo_ui_proxy_fallback_enabled():
            return _api_error(
                'Same-origin proxy для loopback-only Mihomo UI отключён по умолчанию. '
                f'Используйте browser-reachable external-controller (например 0.0.0.0:{_MIHOMO_UI_DEFAULT_PORT}) '
                f'или явно включите {_MIHOMO_UI_ALLOW_PROXY_FALLBACK_ENV}=1.',
                409,
                ok=False,
            )

        base = f'http://127.0.0.1:{port}'
        target_url = f"{base}/{rel}" if rel else f"{base}/"
        if qs:
            target_url = target_url + '?' + qs

        method = request.method.upper()
        req = urllib.request.Request(target_url, data=None, method=method)

        # Proxy fallback is intentionally narrow: do not bridge panel credentials into Mihomo UI.
        for k, v in request.headers.items():
            kl = k.lower()
            if kl in ('host', 'origin', 'referer', 'content-length'):
                continue
            if kl in _HOP_BY_HOP_HEADERS:
                continue
            if kl in _MIHOMO_UI_SENSITIVE_REQUEST_HEADERS:
                continue
            try:
                req.add_header(k, v)
            except Exception:
                pass

        # Important: set Host for the upstream.
        try:
            req.add_header('Host', f'127.0.0.1:{port}')
        except Exception:
            pass

        status = 502
        body = b''
        resp_headers = {}

        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                status = int(getattr(resp, 'status', 200) or 200)
                resp_headers = dict(resp.headers.items())
                if method != 'HEAD':
                    body = resp.read() or b''
        except urllib.error.HTTPError as e:
            status = int(getattr(e, 'code', 502) or 502)
            resp_headers = dict(getattr(e, 'headers', {}).items()) if getattr(e, 'headers', None) else {}
            if method != 'HEAD':
                try:
                    body = e.read() or b''
                except Exception:
                    body = b''
        except Exception as e:
            # Do not expose internal errors; this is an upstream availability issue.
            return _mihomo_exception(
                "Не удалось открыть Mihomo UI через proxy fallback.",
                code="mihomo_ui_unavailable",
                hint="Проверьте доступность Mihomo UI и server logs.",
                exc=e,
                status=502,
            )

        r = current_app.response_class(body if method != 'HEAD' else b'', status=status)

        # Copy headers (filter server/date/cors/cookies and hop-by-hop).
        # Rewrite Location to keep requests inside the narrow /mihomo_panel/ fallback path.
        for k, v in (resp_headers or {}).items():
            kl = str(k).lower()
            if kl in _HOP_BY_HOP_HEADERS:
                continue
            if kl in _MIHOMO_UI_BLOCKED_RESPONSE_HEADERS:
                continue
            if kl == 'location' and isinstance(v, str):
                # Rewrite absolute redirects back to /mihomo_panel/...
                if v.startswith(base + '/'):
                    v = '/mihomo_panel/' + v[len(base) + 1:]
                elif v == base or v.startswith(base + '?'):
                    v = '/mihomo_panel/'
            try:
                r.headers[k] = v
            except Exception:
                pass

        # Prevent aggressive caching of UI assets (helps when Mihomo UI updates).
        r.headers.setdefault('Cache-Control', 'no-store, no-cache, must-revalidate')
        r.headers.setdefault('Pragma', 'no-cache')
        r.headers.setdefault('Referrer-Policy', 'no-referrer')
        r.headers.setdefault('X-Content-Type-Options', 'nosniff')
        r.headers.setdefault('Content-Security-Policy', "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return r


    # ---------- Profiles ----------

    @bp.get("/api/mihomo/subscription/catalog")
    def api_mihomo_subscription_catalog():
        from services.mihomo_subscription_wizard import catalog

        return jsonify(ok=True, items=catalog(MIHOMO_TEMPLATES_DIR, DEVEL_TEMPLATES_DIR))

    @bp.post("/api/mihomo/subscription/catalog/<name>/schedule")
    def api_mihomo_template_schedule(name):
        from services.mihomo_template_updates import update_catalog

        data = request.get_json(silent=True)
        hours = data.get("interval_hours") if isinstance(data, dict) else None
        if type(hours) is not int or not 0 <= hours <= 8760:
            return _api_error("Укажите интервал шаблона от 0 до 8760 часов.", 422)
        try:
            return jsonify(ok=True, **update_catalog(MIHOMO_TEMPLATES_DIR, name, settings=hours))
        except (KeyError, ValueError):
            return _api_error("У записи нет внешнего источника.", 404)

    @bp.post("/api/mihomo/subscription/wizard/<action>")
    def api_mihomo_subscription_wizard(action):
        from services import mihomo_subscription_wizard as wizard

        if request.content_length and request.content_length > 12 * 1024 * 1024 + 4096:
            return _mihomo_error("Источник превышает разрешённый размер.", status=413, field="text")
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _mihomo_error("Проверьте данные мастера.", code="source_invalid", field="url")
        owner = session.get("csrf", "")
        try:
            if action == "read":
                return jsonify(ok=True, source=wizard.read(owner, data))
            if action == "discard":
                wizard.discard(owner, data.get("token"))
                return jsonify(ok=True)
            if action == "prepare":
                base = load_text(MIHOMO_CONFIG_FILE, default="") or ""
                response = jsonify(ok=True, **wizard.prepare(
                    owner, data, base, templates_dir=MIHOMO_TEMPLATES_DIR,
                    universal=_universal_template({"template": UNIVERSAL_TEMPLATE}),
                ))
                response.headers["Cache-Control"] = "no-store"
                return response
            if action == "validate":
                return jsonify(ok=True, candidate=wizard.validate(owner, data.get("candidate")))
            if action == "validate-draft":
                return jsonify(ok=True, **wizard.validate_draft(owner, data.get("candidate"), data.get("yaml")))
            if action == "save":
                base = load_text(MIHOMO_CONFIG_FILE, default="") or ""
                return jsonify(ok=True, **wizard.save(
                    owner, data.get("candidate"), ui_state_dir, MIHOMO_TEMPLATES_DIR, MIHOMO_CONFIG_FILE, base,
                    universal=_universal_template({"template": UNIVERSAL_TEMPLATE}),
                ))
        except SourceError as exc:
            return _source_error(exc)
        except FileExistsError:
            return _mihomo_error("Это имя уже используется.", status=409, code="profile_exists", field="name")
        except (ValueError, TypeError, KeyError):
            return _mihomo_error("Проверьте источник и параметры профиля.", status=422, code="source_invalid", field="url")
        return _api_error("unknown wizard action", 404)

    @bp.post("/api/mihomo/subscription/inspect")
    def api_mihomo_subscription_inspect():
        """Describe a source without creating or scheduling a profile."""
        from services.mihomo_profile_subscriptions import inspect_source
        from services.subscription_source import SourceError

        guard = _patch_guard()
        if guard is not None:
            return guard
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _mihomo_error("Укажите ссылку или содержимое подписки.", code="source_invalid", field="url")
        try:
            source = inspect_source(data)
        except SourceError as exc:
            return _mihomo_error(str(exc), status=exc.status, code=exc.code, hint=exc.hint, field=exc.field)
        except ValueError:
            return _mihomo_error("Проверьте параметры источника подписки.", code="source_invalid", field="url")
        return jsonify({"ok": True, "source": source})

    @bp.get("/api/mihomo/profiles")
    def api_mihomo_profiles_list():
        """List Mihomo profiles (name + is_active) via service layer."""
        try:
            from services import mihomo_runtime
            from services.mihomo_profile_subscriptions import list_metadata
            from urllib.parse import urlsplit

            infos = _mh_list_profiles_for_api()
            metadata = list_metadata(ui_state_dir)
            managed_nodes = {entry["universal_profile_path"]: entry for entry in _mh_sub_list_subscriptions(ui_state_dir)
                             if entry.get("universal_profile_path")}
            for info in infos:
                if info["name"] in metadata:
                    info["subscription"] = metadata[info["name"]]
                entry = managed_nodes.get(str((mihomo_runtime.PROFILES_DIR / info["name"]).resolve()), {})
                if entry.get("subscription_usage"):
                    info["subscription_usage"] = entry["subscription_usage"]
                if entry.get("routing_notice"):
                    info["routing_notice"] = entry["routing_notice"]
                if entry.get("migration_url") or entry.get("previous_url"):
                    info["subscription_address"] = {
                        "migration_host": urlsplit(entry.get("migration_url") or "").hostname,
                        "can_restore_url": bool(entry.get("previous_url")),
                    }
            return jsonify(infos)
        except Exception as e:
            return _mihomo_exception(
                "Не удалось получить список профилей Mihomo.",
                code="profiles_list_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=400,
            )

    @bp.get("/api/mihomo/profiles/<name>")
    def api_mihomo_profiles_get(name: str):
        """Return raw YAML content of the given Mihomo profile."""
        try:
            content = _mh_get_profile_content_for_api(name)
            from services import mihomo_own_rules as rules, mihomo_runtime as runtime

            if request.args.get("download") == "1":
                from services.mihomo_subscription_providers import freeze_for_backup

                content = freeze_for_backup(rules.export_profile(runtime.PROFILES_DIR / name, content), runtime.MIHOMO_ROOT)
                return send_file(BytesIO(content.encode("utf-8")), mimetype="application/x-yaml",
                                 as_attachment=True, download_name=name)
            return current_app.response_class(rules.without_marker(content), mimetype="text/plain; charset=utf-8")
        except FileNotFoundError:
            return _api_error("profile not found", 404, ok=False)
        except Exception as e:
            return _mihomo_exception(
                "Не удалось прочитать профиль Mihomo.",
                code="profile_read_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=400,
            )

    @bp.route("/api/mihomo/profiles/<name>/own-rules", methods=["GET", "PUT"])
    def api_mihomo_profile_own_rules(name):
        from services.mihomo_profile_subscriptions import own_rules

        guard = _patch_guard()
        if guard is not None:
            return guard
        data = request.get_json(silent=True) if request.method == "PUT" else None
        if request.method == "PUT" and not isinstance(data, dict):
            return _mihomo_error("Укажите правила профиля.", field="rules")
        try:
            return jsonify(ok=True, **own_rules(ui_state_dir, name, data, config_file=MIHOMO_CONFIG_FILE))
        except SourceError as exc:
            return _source_error(exc)
        except FileNotFoundError:
            return _api_error("profile not found", 404)
        except ValueError as exc:
            return _mihomo_error(str(exc), status=409, field="rules")

    @bp.post("/api/mihomo/profiles/<name>/local-copy")
    def api_mihomo_profile_local_copy(name):
        from services.mihomo_profile_subscriptions import copy_as_local

        data = request.get_json(silent=True) or {}
        try:
            copy_as_local(name, data.get("name") if isinstance(data, dict) else None)
            return jsonify(ok=True)
        except FileExistsError:
            return _mihomo_error("Профиль с таким именем уже существует.", status=409, field="name")
        except FileNotFoundError:
            return _api_error("profile not found", 404)
        except SourceError as exc:
            return _source_error(exc)
        except ValueError as exc:
            return _mihomo_error(str(exc), status=400, field="name")

    @bp.put("/api/mihomo/profiles/<name>")
    def api_mihomo_profiles_put(name: str):
        """Create an inactive profile from editor YAML or a native subscription."""
        if name in {".", ".."} or any(char in name for char in ("/", "\\", ":")):
            return _mihomo_error("Имя профиля содержит недопустимые символы.", status=400, field="name")
        if request.is_json:
            guard = _patch_guard()
            if guard is not None:
                return guard
            from services.mihomo_hwid_sub import fetch_mihomo_profile
            from services.mihomo_profile_subscriptions import ProfileImportError, create as create_subscription_profile
            from services.mihomo_xray_profile import ApproximateProfileRequired

            data = request.get_json(silent=True)
            if isinstance(data, dict) and any(key != "url" for key in data):
                try:
                    subscription = create_subscription_profile(
                        ui_state_dir, name, data, base=load_text(MIHOMO_CONFIG_FILE, default="") or "",
                    )
                    return jsonify({"ok": True, "subscription": subscription})
                except FileExistsError:
                    return _mihomo_error("Профиль с таким именем уже существует.", status=409,
                                         code="profile_exists", field="name", hint="Введите другое имя.")
                except ApproximateProfileRequired as exc:
                    return _mihomo_error(
                        str(exc), status=422, code="profile_approximation_required", field="approximate",
                        hint="Разрешите приближённый перенос или выберите нативный Mihomo YAML.",
                    )
                except ProfileImportError as exc:
                    return _mihomo_error(str(exc), status=exc.status, code=exc.code, hint=exc.hint, field=exc.field)
                except ValueError as exc:
                    reason = str(exc)
                    if reason == "not_mihomo_profile":
                        reason = "По этой ссылке отсутствует полный профиль Mihomo или Xray."
                    elif reason == "subscription_too_large":
                        return _mihomo_error("Подписка превышает разрешённый размер.", status=413, code=reason)
                    return _mihomo_error(reason, status=422, code="profile_import_failed")
                except Exception:
                    return _mihomo_error(
                        "Не удалось скачать, проверить или сохранить профиль.",
                        status=502, code="profile_import_failed",
                    )
            url = data.get("url") if isinstance(data, dict) else None
            if not isinstance(url, str) or not url.strip():
                return _api_error("Требуется URL подписки.", 400, ok=False)
            try:
                content = fetch_mihomo_profile(url.strip(), policy=_mihomo_provider_url_policy())
            except ProfileImportError as exc:
                return _mihomo_error(str(exc), status=exc.status, code=exc.code, hint=exc.hint, field=exc.field or "url")
            except Exception as exc:
                reason = _subscription_fetch_failure_reason(exc)
                if reason == "not_mihomo_profile":
                    return _mihomo_error(
                        "По этой ссылке провайдер не отдаёт полный YAML-профиль Mihomo.",
                        status=422,
                        code=reason,
                        field="url",
                        hint="Проверьте формат у провайдера или откройте ссылку в мастере «Новый профиль Mihomo».",
                    )
                if reason.startswith("url_blocked:"):
                    return _mihomo_error(
                        "URL подписки заблокирован: " + reason.split(":", 1)[1],
                        status=400,
                        code="url_blocked",
                    )
                if reason == "subscription_too_large":
                    return _mihomo_error("Подписка превышает разрешённый размер.", status=413, code=reason)
                return _mihomo_fetch_failed_response(reason)
        else:
            content = request.data.decode("utf-8", errors="ignore")
        if not content.strip():
            return _api_error("empty content", 400, ok=False)
        try:
            _mh_create_profile_from_content(name, content)
            return jsonify({"ok": True})
        except FileExistsError:
            return _mihomo_error("Профиль с таким именем уже существует.", status=409,
                                 code="profile_exists", field="name", hint="Введите другое имя.")
        except Exception as e:
            return _mihomo_exception(
                "Не удалось сохранить профиль Mihomo.",
                code="profile_write_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=400,
            )

    @bp.delete("/api/mihomo/profiles/<name>")
    def api_mihomo_profiles_delete(name: str):
        """Delete Mihomo profile."""
        try:
            from services.mihomo_profile_subscriptions import delete

            delete(ui_state_dir, name)
            return jsonify({"ok": True})
        except RuntimeError:
            return _mihomo_error(
                "Нельзя удалить активный профиль Mihomo.",
                400,
                code="profile_delete_blocked",
            )
        except Exception as e:
            return _mihomo_exception(
                "Не удалось удалить профиль Mihomo.",
                code="profile_delete_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/profiles/<name>/activate")
    def api_mihomo_profiles_activate(name: str):
        "Activate given Mihomo profile and restart xkeen."
        from services.io.atomic import _atomic_write_text
        from services import mihomo_own_rules as rules, mihomo_profile_subscriptions as profiles
        from services.mihomo_update_resources import geodata_candidate, install_geodata, prepare_rules, validation_home

        data = request.get_json(silent=True)
        use_dns = isinstance(data, dict) and data.get("use_profile_dns") is True
        try:
            profile_name = profiles.file_name(name)
            managed_state = profiles._read(ui_state_dir).get(profile_name, {})
            managed = managed_state.get("graph_template") or managed_state.get("nodes_template")
            if managed:
                checked = profiles.refresh(ui_state_dir, profile_name, config_file=MIHOMO_CONFIG_FILE,
                                           templates_dir=MIHOMO_TEMPLATES_DIR, template_only=True)
                if checked and not checked["ok"]:
                    return _mihomo_error(checked["last_error"], 409, code="profile_template_preflight")
            node_managed = any(entry.get("node_template") and
                os.path.basename(entry.get("universal_profile_path") or "") == profile_name
                for entry in _mh_sub_list_subscriptions(ui_state_dir))
            with profiles._LOCK, config_commit_lock, ExitStack() as backup:
                config_path = Path(MIHOMO_CONFIG_FILE)
                candidate_path = profiles.runtime.PROFILES_DIR / profile_name
                if not candidate_path.is_file():
                    raise FileNotFoundError(profile_name)
                switching = config_path.resolve() != candidate_path.resolve()
                assets = {}
                candidate = None
                previous = None
                previous_rows = []
                previous_config = None
                if switching:
                    if mihomo_dns_is_enabled(config_file=MIHOMO_CONFIG_FILE, ui_state_dir=ui_state_dir):
                        return _mihomo_error("Перед сменой профиля верните DNS прошивке Keenetic в разделе DNS.",
                                             409, code="profile_dns_in_use")
                    if managed or node_managed:
                        previous = candidate_path.read_text(encoding="utf-8")
                        previous_rows = rules.load_records(candidate_path)
                        candidate = prepare_rules(previous, rows=previous_rows)
                        original = load_text(MIHOMO_CONFIG_FILE, default="") or ""
                        assets = geodata_candidate(candidate, original)
                        if assets:
                            with validation_home(profiles.runtime.MIHOMO_ROOT, assets) as home:
                                profiles._validate(candidate, home=home)
                        elif candidate != previous:
                            profiles._validate(candidate)
                    if config_path.is_symlink() or config_path.exists():
                        directory = backup.enter_context(TemporaryDirectory(prefix=".activate-", dir=config_path.parent))
                        previous_config = Path(directory) / config_path.name
                        shutil.copy2(config_path, previous_config, follow_symlinks=False)
                candidate_written = switch_started = False
                try:
                    with install_geodata(assets):
                        if candidate is not None and candidate != previous:
                            rules.write_profile(candidate_path, candidate)
                            candidate_written = True
                        if switching:
                            switch_started = True
                            _mh_activate_profile(profile_name)
                        restarted = restart_xkeen(source="mihomo-profile-activate")
                        if not restarted:
                            raise ValueError("Ядро не запустилось с выбранным профилем.")
                        if managed and candidate_written:
                            state = profiles._read(ui_state_dir)
                            state[profile_name]["revision"] = profiles._hash(rules.without_marker(candidate))
                            profiles._write(ui_state_dir, state)
                except Exception as exc:
                    if not switch_started:
                        raise
                    try:
                        if previous_config is None:
                            config_path.unlink(missing_ok=True)
                        else:
                            os.replace(previous_config, config_path)
                        if candidate_written:
                            _atomic_write_text(str(candidate_path), previous)
                            rules.save_records(candidate_path, previous_rows)
                    except OSError as rollback_error:
                        return _mihomo_exception(
                            "Не удалось восстановить конфигурацию Mihomo после ошибки активации.",
                            code="profile_activation_rollback_failed", hint="Проверьте config.yaml и журнал ядра.",
                            exc=rollback_error,
                        )
                    if previous_config is None:
                        raise
                    try:
                        if not restart_xkeen(source="mihomo-profile-activate-rollback"):
                            raise ValueError("Ядро не запустилось с предыдущим профилем.")
                    except Exception as recovery_error:
                        return _mihomo_exception(
                            "Предыдущая конфигурация восстановлена, но запуск Mihomo не подтверждён.",
                            code="profile_activation_recovery_failed", hint="Проверьте журнал ядра.", exc=recovery_error,
                            status=503,
                        )
                    return _mihomo_exception(
                        "Профиль не активирован. Предыдущая конфигурация восстановлена, Mihomo перезапущен.",
                        code="profile_activate_failed", hint="Проверьте журнал ядра.", exc=exc, status=400,
                    )
        except FileNotFoundError:
            return _api_error("profile not found", 404, ok=False)
        except Exception as e:
            return _mihomo_exception(
                "Не удалось активировать профиль Mihomo.",
                code="profile_activate_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=400,
            )
        reply = {"ok": True, "restarted": restarted}
        if restarted and use_dns:
            try:
                conflict = _dns_conflicting_protection(
                    want="mihomo-dns", ui_state_dir=ui_state_dir, mihomo_config_file=MIHOMO_CONFIG_FILE,
                )
                if conflict:
                    raise MihomoDnsError(f"Сначала выключите {conflict}.", code="dns_protection_conflict")
                dns = apply_mihomo_dns_action(
                    "use-config", config_file=MIHOMO_CONFIG_FILE,
                    ui_state_dir=ui_state_dir, validate_config=validate_config, save_config=save_config,
                    restart_xkeen=restart_xkeen, expected_profile=profile_name,
                )
                reply["dns"] = {key: dns[key] for key in ("enabled", "mode", "mode_fallback") if key in dns}
            except MihomoDnsError as exc:
                reply["dns"] = {"enabled": False, "error": str(exc), "code": exc.code}
            except Exception:
                reply["dns"] = {"enabled": False, "error": "Не удалось применить DNS профиля. Проверьте состояние в разделе DNS."}
        return jsonify(reply)

    @bp.post("/api/mihomo/profiles/<name>/subscription")
    def api_mihomo_profile_subscription_schedule(name: str):
        from services.mihomo_profile_subscriptions import set_schedule

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _api_error("Ожидаются настройки расписания.", 400, ok=False)
        try:
            return jsonify(set_schedule(ui_state_dir, name, data))
        except KeyError:
            return _api_error("У профиля нет подписки.", 404, ok=False)
        except ValueError as exc:
            return _api_error(str(exc), 400, ok=False)

    @bp.post("/api/mihomo/profiles/<name>/subscription/refresh")
    def api_mihomo_profile_subscription_refresh(name: str):
        from services.mihomo_profile_subscriptions import refresh

        try:
            result = refresh(ui_state_dir, name, config_file=MIHOMO_CONFIG_FILE, templates_dir=MIHOMO_TEMPLATES_DIR)
            if result is None:
                return _api_error("У профиля нет доступного обновления.", 409, ok=False)
            return jsonify(result), 200 if result["ok"] else 409
        except KeyError:
            return _api_error("У профиля нет подписки.", 404, ok=False)
        except ValueError as exc:
            return _api_error(str(exc), 400, ok=False)

    @bp.post("/api/mihomo/profiles/<name>/subscription/address")
    def api_mihomo_profile_subscription_address(name: str):
        from services.mihomo_profile_subscriptions import refresh

        data = request.get_json(silent=True)
        action = data.get("action") if isinstance(data, dict) else None
        if action not in ("accept", "restore"):
            return _api_error("Выберите действие для адреса подписки.", 422, ok=False)
        try:
            try:
                result = refresh(ui_state_dir, name, config_file=MIHOMO_CONFIG_FILE, migration=action)
            except KeyError:
                active_path = _active_config_identity(MIHOMO_CONFIG_FILE)
                matches = [entry for entry in _mh_sub_list_subscriptions(ui_state_dir)
                           if entry.get("universal_profile_path") == active_path and os.path.basename(active_path) == name]
                if len(matches) != 1:
                    return _api_error("Для проверки адреса активируйте профиль подписки.", 409, ok=False)
                result = _mh_sub_refresh_subscription(ui_state_dir, matches[0]["id"], mihomo_config_file=MIHOMO_CONFIG_FILE,
                    restart_xkeen=restart_xkeen, save_callback=save_config, address_action=action)
            return jsonify(result), 200 if result and result["ok"] else 409
        except (KeyError, ValueError):
            return _api_error("Адрес для перехода отсутствует.", 409, ok=False)

    # ---------- Backups ----------

    @bp.post("/api/mihomo/backups/clean")
    def api_mihomo_backups_clean():
        """Remove old Mihomo config backups, keeping at most `limit` newest ones."""
        data = request.get_json(silent=True) or {}
        limit = data.get("limit", 5)
        profile = (data.get("profile") or "").strip() or None

        try:
            limit = int(limit)
        except Exception:
            return _api_error("limit must be an integer", 400, ok=False)
        if limit < 0:
            return _api_error("limit must be >= 0", 400, ok=False)

        try:
            result = _mh_clean_backups_for_api(limit, profile)
            return jsonify(result)
        except Exception as e:
            return _mihomo_exception(
                "Не удалось очистить бэкапы Mihomo.",
                code="backups_clean_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=400,
            )

    @bp.get("/api/mihomo/backups")
    def api_mihomo_backups_list():
        profile = request.args.get("profile") or None
        infos = _mh_list_backups_for_profile(profile)
        return jsonify(infos)

    @bp.get("/api/mihomo/backups/<filename>")
    def api_mihomo_backup_get(filename: str):
        try:
            content = _mh_get_backup_content(filename)
            return current_app.response_class(content, mimetype="text/plain; charset=utf-8")
        except FileNotFoundError:
            return _api_error("backup not found", 404, ok=False)

    @bp.delete("/api/mihomo/backups/<filename>")
    def api_mihomo_backup_delete(filename: str):
        try:
            _mh_delete_backup_file(filename)
            return jsonify({"ok": True})
        except Exception as e:
            return _mihomo_exception(
                "Не удалось удалить бэкап Mihomo.",
                code="backup_delete_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=400,
            )

    @bp.post("/api/mihomo/backups/<filename>/restore")
    def api_mihomo_backup_restore(filename: str):
        try:
            from services.mihomo_profile_subscriptions import restore_backup

            restore_backup(ui_state_dir, filename, config_file=MIHOMO_CONFIG_FILE)
            # Перезапуск после восстановления бэкапа, чтобы конфиг применился
            restarted = restart_xkeen(source="mihomo-backup-restore")
            return jsonify({"ok": True, "restarted": restarted})
        except FileNotFoundError:
            return _api_error("backup not found", 404, ok=False)
        except Exception as e:
            return _mihomo_exception(
                "Не удалось восстановить бэкап Mihomo.",
                code="backup_restore_failed",
                hint="Подробности смотрите в server logs.",
                exc=e,
                status=400,
            )

    return bp
