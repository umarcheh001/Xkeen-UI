"""Versioned Xkeen facade for allow-listed local Mihomo Clash operations."""

from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Callable, Mapping

from flask import Blueprint, jsonify, request, session

from routes.common.errors import error_response
from services.mihomo_clash_client import (
    MIHOMO_CLASH_DELAY_PRESETS,
    MIHOMO_CLASH_DELAY_TIMEOUT_BOUNDS,
    MihomoClashClient,
    MihomoClashClientError,
)
from services.mihomo_clash_dto import (
    build_mihomo_clash_connections_dto,
    build_mihomo_clash_delay_dto,
    build_mihomo_clash_providers_dto,
    provider_subscription_dto,
    build_mihomo_clash_proxy_groups_dto,
    build_mihomo_clash_smart_weights_dto,
    build_mihomo_clash_rules_dto,
    build_mihomo_clash_status_dto,
    build_mihomo_clash_snapshot_envelope,
)
from services.mihomo_clash_capabilities import (
    build_capability_state,
    capability_matrix_payload,
    mihomo_feature_flags,
    probe_non_mutating_capabilities,
)
from services.mihomo_clash_guard import MihomoClashActionGuard, MihomoClashActionRejected
from services.mihomo_clash_cache import (
    MihomoClashCache,
    MihomoClashCacheWaitTimeout,
    build_cache_key,
)
from services.mihomo_clash_dns import (
    DNS_TYPES,
    dns_error_payload,
    normalize_dns_query,
    probe_dns_listener,
)
from services.mihomo_rule_provider_inspector import (
    RuleProviderInspectorError,
    inspect_rule_provider,
    match_rule_provider,
)
from services.mihomo_clash_devices import get_mihomo_clash_device_map
from services.mihomo_egress_info import MihomoEgressInfoError, get_mihomo_egress_info
from services.mihomo_egress_setup import configured_egress_proxy_port
from services.mihomo_clash_diagnostics import (
    build_trace_result,
    normalize_trace_domain,
)
from services.mihomo_traffic_analytics import MihomoTrafficAnalyticsCollector
from services.mihomo_traffic_simulator import build_demo_traffic_analytics
from services.router_diagnostics import sample_router_clients
from services.request_limits import PayloadTooLargeError, read_request_json_limited
from services.mihomo_clash_target import (
    MihomoClashDiscovery,
    discover_mihomo_clash_target,
)

try:
    import yaml as _yaml
except Exception:  # pragma: no cover - optional on very small router builds
    _yaml = None


DiscoveryFactory = Callable[[str, str], MihomoClashDiscovery]
ClientFactory = Callable[[Any], MihomoClashClient]
DeviceMapFactory = Callable[[], Mapping[str, Any]]
EgressInfoFactory = Callable[..., Mapping[str, Any]]
MAX_ACTION_BODY_BYTES = 8 * 1024
MAX_ACTION_NAME_CHARS = 256
MAX_AFFECTED_DISCONNECTS = 24
MIHOMO_PROXY_UNFIX_MIN_VERSION = (1, 18, 9)
AUTOMATIC_GROUP_TYPES = {"urltest", "fallback", "smart", "loadbalance", "load-balance"}
MAX_PROXY_DETAIL_CONFIG_BYTES = 4 * 1024 * 1024
AuditLogger = Callable[..., Any]
ActionGuard = MihomoClashActionGuard
Cache = MihomoClashCache
DNS_QUERY_CACHE_TTL_SECONDS = 1.0
# The status endpoint is also the controller health probe. Version is
# single-flight only while the redacted config fragment uses the short
# status/config TTL. This preserves fast failure detection without making
# concurrent status requests duplicate the two upstream calls.
STATUS_CACHE_TTL_SECONDS = 1.5
# Building the provider-enriched DTO is expensive on small routers and can
# approach a megabyte of JSON. Keep the normalized result warm long enough to
# absorb duplicate lifecycle requests without making group changes feel stale.
GROUPS_CACHE_TTL_SECONDS = 5.0
GROUPS_CACHE_WAIT_SECONDS = 9.0
PROVIDERS_CACHE_TTL_SECONDS = 10.0
RULES_CACHE_TTL_SECONDS = 10.0
MAX_DNS_QUERY_NAME_CHARS = 253
MAX_CONFIG_FILE_BYTES = 512 * 1024
MIHOMO_CLASH_AUTO_DELAY_PRESETS = ("auto", "cloudflare", "yandex")
MIHOMO_CLASH_ALL_DELAY_PRESETS = ("google", "cloudflare", "yandex")


def _capabilities(
    *,
    status: bool | None,
    runtime_mode_switch: bool | None = None,
    proxy_groups: bool | None = None,
    proxy_select: bool | None = None,
    proxy_unfix: bool | None = None,
    proxy_delay: bool | None = None,
    connections_snapshot: bool | None = None,
    connections_stream: bool | None = None,
    connection_disconnect: bool | None = None,
    rules: bool | None = None,
    providers: bool | None = None,
    provider_update: bool | None = None,
    provider_healthcheck: bool | None = None,
    logs: bool | None = None,
    logs_stream: bool | None = None,
    version_payload: Any = None,
    runtime_probe: Mapping[str, bool] | None = None,
    status_ready: bool | None = None,
    include_details: bool = False,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": status,
        "runtime_mode_switch": runtime_mode_switch,
        "proxy_groups": proxy_groups,
        "proxy_select": proxy_select,
        "proxy_unfix": proxy_unfix,
        "proxy_delay": proxy_delay,
        "connections_snapshot": connections_snapshot,
        "connections_stream": connections_stream,
        "connection_disconnect": connection_disconnect,
        "rules": rules,
        "providers": providers,
        "provider_update": provider_update,
        "provider_healthcheck": provider_healthcheck,
        "logs": logs,
        "logs_stream": logs_stream,
    }
    # New optional capabilities are computed independently so all legacy
    # keys retain their historical values and consumers can roll back to the
    # existing connections WS/HTTP fallback without a schema change.
    optional, details = build_capability_state(
        version_payload,
        status_ready=bool(status_ready if status_ready is not None else status),
        ws_runtime=_ws_runtime_available(),
        env=os.environ,
        runtime_probe=runtime_probe,
    )
    result.update(optional)
    if include_details:
        result["capability_details"] = details
    return result


def _ws_runtime_available() -> bool:
    return str(os.environ.get("XKEEN_WS_RUNTIME") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _mihomo_version_tuple(version_payload: Any) -> tuple[int, int, int] | None:
    value = str((version_payload or {}).get("version") if isinstance(version_payload, Mapping) else version_payload or "")
    match = re.search(r"(?<!\d)v?(\d+)\.(\d+)\.(\d+)(?!\d)", value, re.IGNORECASE)
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def _supports_proxy_unfix(version_payload: Any) -> bool:
    version = _mihomo_version_tuple(version_payload)
    return bool(version and version >= MIHOMO_PROXY_UNFIX_MIN_VERSION)


def _affected_connection_ids(payload: Any, group: str) -> tuple[list[str], bool]:
    snapshot = build_mihomo_clash_connections_dto(payload, max_rows=1000)
    matches = [
        str(item.get("id"))
        for item in snapshot.get("connections", [])
        if group in item.get("chains", []) and item.get("id")
    ]
    # If Mihomo returned more than our DTO ceiling, the omitted tail may also
    # contain affected connections. Surface that explicitly instead of
    # implying the optional disconnect was exhaustive.
    truncated = (
        snapshot.get("truncated") is True
        or snapshot.get("total_connections", 0) > 1000
        or len(matches) > MAX_AFFECTED_DISCONNECTS
    )
    return matches[:MAX_AFFECTED_DISCONNECTS], truncated


def _disconnect_captured_connections(client: MihomoClashClient, ids: list[str]) -> tuple[int, int]:
    disconnected = 0
    failed = 0
    for connection_id in ids:
        try:
            client.disconnect_connection(connection_id)
            disconnected += 1
        except Exception:
            failed += 1
    return disconnected, failed


def _attach_managed_quotas(providers: list[dict[str, Any]], ui_state_dir: str | None) -> None:
    # File providers have no HTTP response headers. Join by the unique
    # panel-managed provider ID, never by display name, host or list order.
    if not ui_state_dir:
        return
    files = {
        row["name"]: row for row in providers
        if row["kind"] == "proxy" and row["vehicle_type"].lower() == "file"
        and re.fullmatch(r"xk-managed-[0-9a-f]{16,64}", row["name"])
        and not row.get("subscription")
    }
    if not files:
        return
    from services.mihomo_subscriptions import list_subscriptions

    try:
        entries = list_subscriptions(ui_state_dir)
    except (OSError, ValueError, TypeError, AttributeError):
        return
    for entry in entries:
        provider = files.get(str(entry.get("provider_name") or ""))
        if provider is None:
            continue
        usage = provider_subscription_dto({"subscriptionInfo": entry.get("subscription_usage")})
        if usage:
            provider["subscription"] = usage
            timestamp = entry.get("last_success_ts")
            provider["subscription_updated_at"] = timestamp if isinstance(timestamp, (int, float)) else 0


def _selector_path_matches(payload: Mapping[str, Any], group: str, selected: str, path: Any) -> bool:
    """Recheck the previewed route after any nested selectors have been changed."""
    if not isinstance(path, list) or not path or path[0] != selected:
        return False
    proxies = payload.get("proxies")
    if not isinstance(proxies, Mapping):
        return False
    seen = {group}
    for index, name in enumerate(path):
        if not isinstance(name, str) or not name or name in seen:
            return False
        seen.add(name)
        node = proxies.get(name)
        if not isinstance(node, Mapping):
            return False
        if node.get("all") is None:
            return index == len(path) - 1
        if index + 1 == len(path) or node.get("now") != path[index + 1]:
            return False
        if not isinstance(node["all"], list) or node["now"] not in node["all"]:
            return False
    return False


def _proxy_group_from_dto(payload: Mapping[str, Any], name: str) -> Mapping[str, Any] | None:
    """Find a regular policy group or the separate runtime GLOBAL selector."""

    if name == "GLOBAL":
        candidate = payload.get("global_group")
        return candidate if isinstance(candidate, Mapping) else None
    groups = payload.get("groups")
    if not isinstance(groups, list):
        return None
    return next(
        (item for item in groups if isinstance(item, Mapping) and item.get("name") == name),
        None,
    )


def _security_posture(discovery: MihomoClashDiscovery) -> dict[str, Any]:
    diagnostic_codes = {item.code for item in discovery.diagnostics}
    transport = discovery.target.transport if discovery.target else None
    lan_without_secret = "secret_missing_on_lan_bind" in diagnostic_codes
    setup_required = (
        not discovery.configured
        or "controller_missing" in diagnostic_codes
        or "unix_socket_missing" in diagnostic_codes
    )

    if transport == "unix":
        mode = "unix_socket"
    elif lan_without_secret:
        mode = "tcp_lan_unprotected"
    elif transport == "tcp" and discovery.secret_configured:
        mode = "tcp_authenticated"
    elif transport == "tcp":
        mode = "tcp_loopback"
    else:
        mode = "not_ready"

    return {
        "mode": mode,
        "recommended_transport": "tcp-loopback",
        "recommended_value": "external-controller: 127.0.0.1:9090 + secret",
        "panel_password_reuse": False,
        # Do not force an automatic "protect" migration for LAN controllers.
        # Users may intentionally expose the Clash API (for example to use
        # Zashboard from another device) and can manage the secret/bind address
        # themselves.  Keeping this flag false prevents the frontend from
        # showing a one-click protection warning while retaining the diagnostic
        # mode above for informational purposes.
        "migration_required": False,
        "setup_required": setup_required,
    }


def _status_payload(
    discovery: MihomoClashDiscovery,
    *,
    state: str,
    version_payload: Any = None,
    config_payload: Any = None,
    status_capability: bool | None,
    telemetry: dict[str, Any] | None = None,
    runtime_probe: Mapping[str, bool] | None = None,
) -> dict[str, Any]:
    payload = build_mihomo_clash_status_dto(
        discovery,
        version_payload=version_payload,
        config_payload=config_payload,
        capabilities=_capabilities(
            status=status_capability,
            runtime_mode_switch=status_capability,
            proxy_unfix=_supports_proxy_unfix(version_payload) if status_capability else False,
            connections_snapshot=status_capability,
            connections_stream=_ws_runtime_available() if status_capability else False,
            connection_disconnect=status_capability,
            rules=status_capability,
            providers=status_capability,
            provider_update=status_capability,
            provider_healthcheck=status_capability,
            logs=status_capability,
            logs_stream=_ws_runtime_available() if status_capability else False,
            version_payload=version_payload,
            runtime_probe=runtime_probe,
            status_ready=state == "ready",
            include_details=True,
        ),
    )
    payload["ok"] = state == "ready"
    payload["state"] = state
    payload["security"] = _security_posture(discovery)
    if telemetry:
        payload["telemetry"] = telemetry
    return payload


def _safe_client_error(exc: MihomoClashClientError, message: str = "Mihomo API не выполнил запрос."):
    return error_response(
        message,
        exc.status,
        ok=False,
        **exc.public_dict(),
    )


def _safe_version_payload(payload: Any) -> dict[str, Any]:
    """Keep only version fields needed by capability/status decisions."""

    if not isinstance(payload, Mapping):
        return {}
    result: dict[str, Any] = {}
    version = payload.get("version")
    if isinstance(version, (str, int, float)) and not isinstance(version, bool):
        result["version"] = str(version)[:96]
    if isinstance(payload.get("meta"), bool):
        result["meta"] = payload["meta"]
    return result


def _controller_identity_conflict(version_payload: Any) -> bool:
    """Return whether a known non-Mihomo Clash-compatible API answered.

    Mihomo and sing-box can both expose a Clash-compatible controller, so a
    TCP connection plus a successful ``/version`` is not sufficient proof that
    the active config belongs to the Mihomo process. A pre-existing sing-box
    controller on the same port prevents Mihomo from binding it; without this
    check the operator view would combine unrelated sing-box data with the
    user's Mihomo config.

    Only reject an explicit, stable non-Mihomo identity. Unknown vendor
    version strings remain supported because some Mihomo builds return just a
    semver value.
    """

    if not isinstance(version_payload, Mapping):
        return False
    version = version_payload.get("version")
    if not isinstance(version, (str, int, float)) or isinstance(version, bool):
        return False
    return "sing-box" in str(version).casefold()


def _safe_config_payload(payload: Any) -> dict[str, Any]:
    """Redact controller config before it can enter the process cache."""

    if not isinstance(payload, Mapping):
        return {}
    result: dict[str, Any] = {}
    for key in ("mode", "log-level", "allow-lan", "ipv6"):
        value = payload.get(key)
        if isinstance(value, (str, int, float, bool)):
            result[key] = value[:96] if isinstance(value, str) else value
    tun = payload.get("tun")
    if isinstance(tun, Mapping) and isinstance(tun.get("enable"), bool):
        result["tun"] = {"enable": tun["enable"]}
    dns = payload.get("dns")
    if isinstance(dns, Mapping):
        # Only the mode switch is useful to the diagnostics DTO. Resolver
        # addresses, nameserver URLs and secrets never enter the cache.
        safe_dns: dict[str, Any] = {}
        for key in (
            "enable",
            "enhanced-mode",
            "enhanced_mode",
            "listen",
            # These values are useful for explaining Fake-IP diagnostics and
            # are not credentials or resolver addresses.
            "fake-ip-range",
            "fake-ip-range6",
            "fake-ip-filter-mode",
        ):
            value = dns.get(key)
            if isinstance(value, (str, bool)):
                safe_dns[key] = value[:96] if isinstance(value, str) else value
        if safe_dns:
            result["dns"] = safe_dns
    return result


def _safe_config_file_payload(config_path: str) -> dict[str, Any]:
    """Read only the bounded, redacted DNS fragment from active config.yaml.

    Some Mihomo vendor builds omit the ``dns`` object from ``GET /configs``
    even though the resolver is fully configured and working.  The local
    active config is the authoritative fallback for diagnostics. It is parsed
    with ``safe_load`` when available and immediately reduced by
    ``_safe_config_payload`` so secrets and resolver URLs never enter the API
    response or cache. Router builds deliberately may not include PyYAML, so
    the small DNS fragment also has a strict line-oriented fallback.
    """

    if not config_path:
        return {}
    try:
        path = Path(config_path)
        if path.stat().st_size > MAX_CONFIG_FILE_BYTES:
            return {}
        content = path.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 - optional diagnostic fallback only
        return {}
    if _yaml is not None:
        try:
            return _safe_config_payload(_yaml.safe_load(content))
        except Exception:  # noqa: BLE001 - optional diagnostic fallback only
            return {}

    # Keep this deliberately narrower than a YAML parser: diagnostics need
    # only direct scalar keys in a conventional, block-style ``dns:`` mapping.
    # Do not read nameservers, filters or arbitrary YAML values.
    match = re.search(r"(?m)^dns:[ \t]*(?:#.*)?(?:\r?\n|$)", content)
    if not match:
        return {}
    dns: dict[str, Any] = {}
    direct_indent: str | None = None
    allowed = {
        "enable",
        "enhanced-mode",
        "enhanced_mode",
        "listen",
        "fake-ip-range",
        "fake-ip-range6",
        "fake-ip-filter-mode",
    }
    for line in content[match.end() :].splitlines():
        if line and not line[0].isspace():
            break
        candidate = re.match(r"^[ \t]+([a-zA-Z0-9_-]+)[ \t]*:[ \t]*([^#\r\n]+)", line)
        if not candidate:
            continue
        indentation = line[: len(line) - len(line.lstrip(" \t"))]
        if direct_indent is None:
            direct_indent = indentation
        if indentation != direct_indent:
            continue
        key, value = candidate.groups()
        if key not in allowed:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1].strip()
        if key == "enable":
            if value.lower() in {"true", "yes", "on", "1"}:
                dns[key] = True
            elif value.lower() in {"false", "no", "off", "0"}:
                dns[key] = False
        elif value:
            dns[key] = value[:96]
    return {"dns": dns} if dns else {}


def _merge_dns_config_fallback(config_payload: Any, config_path: str) -> dict[str, Any]:
    """Fill a missing runtime DNS fragment from config.yaml without overwrite."""

    safe_runtime = _safe_config_payload(config_payload)
    safe_file = _safe_config_file_payload(config_path)
    file_dns = safe_file.get("dns")
    if not isinstance(file_dns, Mapping):
        return safe_runtime
    merged = dict(safe_runtime)
    merged_dns = dict(file_dns)
    runtime_dns = safe_runtime.get("dns")
    if isinstance(runtime_dns, Mapping):
        # Runtime values take precedence; config.yaml fills only fields which
        # this Mihomo build omitted from GET /configs.
        merged_dns.update(runtime_dns)
    merged["dns"] = merged_dns
    return merged


def _safe_response_payload(operation: str, response: Any) -> dict[str, Any]:
    payload = getattr(response, "payload", None)
    if operation == "version":
        return _safe_version_payload(payload)
    if operation == "configs":
        return _safe_config_payload(payload)
    return payload if isinstance(payload, Mapping) else {}


def _safe_response_snapshot(operation: str, response: Any) -> dict[str, Any]:
    """Cache a redacted payload together with non-sensitive request metrics."""

    return {
        "payload": _safe_response_payload(operation, response),
        "telemetry": {
            "elapsed_ms": float(getattr(response, "elapsed_ms", 0.0) or 0.0),
            "size_bytes": int(getattr(response, "size_bytes", 0) or 0),
        },
    }


def _dns_request_values() -> tuple[str, str, Any]:
    """Read a diagnostic query without accepting arbitrary upstream inputs."""

    source: Mapping[str, Any]
    if request.method == "POST":
        source = request.get_json(silent=True) or {}
        if not isinstance(source, Mapping):
            source = {}
    else:
        source = request.args
    raw_name = source.get("name")
    raw_type = source.get("type", "A")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise MihomoClashClientError(
            "dns_name_invalid",
            "The DNS query name is invalid.",
            status=400,
        )
    if len(raw_name.strip().rstrip(".")) > MAX_DNS_QUERY_NAME_CHARS:
        raise MihomoClashClientError(
            "dns_name_invalid",
            "The DNS query name is invalid.",
            status=400,
        )
    if not isinstance(raw_type, str) or raw_type.strip().upper() not in DNS_TYPES:
        raise MihomoClashClientError(
            "dns_type_invalid",
            "Only A, AAAA, CNAME and TXT DNS queries are supported.",
            status=400,
        )
    # Validate at the facade boundary as well as in the low-level client so
    # test doubles and future adapters cannot turn this route into a generic
    # resolver primitive.
    normalized_name = MihomoClashClient._dns_name(raw_name)
    return normalized_name, raw_type.strip().upper(), source


def _dns_capability_state(client: Any, capability: str) -> tuple[bool, Any]:
    """Resolve one optional DNS capability without executing mutations."""

    version_response = client.request_json("version")
    version_payload = getattr(version_response, "payload", None)
    values, details = build_capability_state(
        version_payload,
        status_ready=True,
        ws_runtime=_ws_runtime_available(),
        env=os.environ,
        runtime_probe={},
    )
    item = details.get(capability, {})
    # An explicit DNS query is itself the bounded runtime check. Avoid sending
    # a second synthetic query for ``example.invalid`` immediately before the
    # user's query. Cache flushes are never probed automatically; an unknown
    # hash build becomes actionable only after the user's confirmation and the
    # real allow-listed POST then determines endpoint support.
    if capability == "dns_query":
        supported = bool(
            item.get("enabled") is True
            and item.get("static_supported") is not False
        )
    elif (
        item.get("actionable") is True
    ):
        # Vendor/nightly builds commonly report a git hash (for example
        # ``alpha-65287f0``) instead of semver.  The endpoint is still
        # allow-listed and the user has explicitly confirmed the action, so
        # let the real request determine support instead of disabling the
        # button forever. A genuine 404/501 remains a truthful failure.
        supported = True
    else:
        supported = values.get(capability) is True
    return supported, item


def _dns_not_supported(capability: str, details: Mapping[str, Any] | None = None):
    return error_response(
        "Эта возможность DNS не поддерживается или отключена для текущего Mihomo.",
        501,
        ok=False,
        code="not_supported",
        capability=str(capability),
        reason=str((details or {}).get("reason") or "capability_unavailable")[:64],
        retryable=False,
    )


def _proxy_transport_details(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    network = str(raw.get("network") or "").strip()
    security = str(raw.get("security") or "").strip()
    tls = raw.get("tls")
    if not security and isinstance(tls, bool) and tls:
        security = "tls"
    if not security and str(tls or "").strip().lower() in {"tls", "true"}:
        security = "tls"
    option_keys = [f"{network}-opts"] if network else []
    option_keys.extend(("ws-opts", "http-opts", "h2-opts", "grpc-opts", "xhttp-opts"))
    options: Mapping[str, Any] = {}
    for key in option_keys:
        candidate = raw.get(key)
        if isinstance(candidate, Mapping):
            options = candidate
            break
    headers = options.get("headers") if isinstance(options.get("headers"), Mapping) else {}
    return {
        "server": raw.get("server"),
        "port": raw.get("port"),
        "network": network,
        "security": security,
        "sni": raw.get("servername") or raw.get("sni") or raw.get("server-name"),
        "host": raw.get("host") or options.get("host") or headers.get("Host") or headers.get("host"),
        "path": raw.get("path") or options.get("path") or options.get("service-name"),
        "flow": raw.get("flow"),
    }


def _proxy_rows_details(rows: Any) -> dict[str, Any]:
    if not isinstance(rows, list):
        return {}
    return {
        str(raw["name"]).strip(): _proxy_transport_details(raw)
        for raw in rows
        if isinstance(raw, Mapping) and str(raw.get("name") or "").strip()
    }


def _yaml_display_scalar(value: Any) -> str:
    text = str(value or "").strip()
    if " #" in text:
        text = text.split(" #", 1)[0].rstrip()
    if len(text) >= 2 and text[:1] == text[-1:] and text[:1] in {"'", '"'}:
        text = text[1:-1]
        if value and str(value).strip().startswith("'"):
            text = text.replace("''", "'")
    return text.strip()


def _fallback_proxy_rows(text: str) -> dict[str, dict[str, Any]]:
    """Extract card-safe scalar fields without requiring PyYAML on routers."""
    rows: dict[str, dict[str, Any]] = {}
    in_proxies = False
    section_indent = -1
    current: dict[str, Any] | None = None
    current_indent = -1
    nested_key = ""
    for raw_line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if not in_proxies:
            if re.match(r"^\s*proxies\s*:\s*(?:#.*)?$", raw_line):
                in_proxies = True
                section_indent = indent
            continue
        if indent <= section_indent and not stripped.startswith("-"):
            break
        item = re.match(r"^-\s*name\s*:\s*(.+?)\s*$", stripped)
        if item:
            current = {"name": _yaml_display_scalar(item.group(1))}
            current_indent = indent
            nested_key = ""
            if current["name"]:
                rows[current["name"]] = current
            continue
        if current is None or indent <= current_indent:
            continue
        pair = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*?)\s*$", stripped)
        if not pair:
            continue
        key = pair.group(1).lower()
        value = _yaml_display_scalar(pair.group(2))
        if not value:
            if key.endswith("-opts"):
                nested_key = key
            elif key == "headers" and nested_key.endswith("-opts"):
                nested_key = f"{nested_key}/headers"
            continue
        if key in {"server", "port", "network", "security", "tls", "servername", "sni", "server-name", "flow"}:
            current[key] = value
        elif key in {"path", "service-name"} and "-opts" in nested_key:
            current["path"] = value
        elif key == "host" and "-opts" in nested_key:
            current["host"] = value
    return {name: _proxy_transport_details(row) for name, row in rows.items()}


def _fallback_provider_specs(text: str) -> dict[str, str]:
    specs: dict[str, str] = {}
    in_section = False
    section_indent = -1
    current = ""
    current_indent = -1
    for raw_line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if not in_section:
            if re.match(r"^\s*proxy-providers\s*:\s*(?:#.*)?$", raw_line):
                in_section = True
                section_indent = indent
            continue
        if indent <= section_indent:
            break
        provider = re.match(r"^([^:#][^:]*)\s*:\s*(?:#.*)?$", stripped)
        if provider and indent > section_indent:
            current = _yaml_display_scalar(provider.group(1))
            current_indent = indent
            specs.setdefault(current, "")
            continue
        path_match = re.match(r"^path\s*:\s*(.+?)\s*$", stripped, re.IGNORECASE)
        if current and indent > current_indent and path_match:
            specs[current] = _yaml_display_scalar(path_match.group(1))
    return specs


def _duration_seconds(value: Any) -> int | None:
    """Normalize Mihomo duration scalars without exposing config text."""

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        seconds = int(value)
    else:
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)?\s*", str(value), re.IGNORECASE)
        if not match:
            return None
        multiplier = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}.get(
            str(match.group(2) or "s").lower(), 1
        )
        seconds = int(float(match.group(1)) * multiplier)
    return max(1, min(86_400, seconds)) if seconds > 0 else None


def _healthcheck_interval(spec: Any) -> int | None:
    if not isinstance(spec, Mapping):
        return None
    health = spec.get("health-check")
    if not isinstance(health, Mapping):
        health = spec.get("healthCheck")
    if isinstance(health, Mapping):
        interval = _duration_seconds(health.get("interval"))
        if interval:
            return interval
    return _duration_seconds(spec.get("interval"))


def _load_proxy_transport_index(config_file: str, mihomo_root: str) -> dict[str, Any]:
    """Read only display-safe proxy fields from the active config/provider cache."""
    try:
        root_path = Path(mihomo_root).expanduser().resolve(strict=True)
        config_path = Path(config_file).expanduser().resolve(strict=True)
        config_path.relative_to(root_path)
        if config_path.stat().st_size > MAX_PROXY_DETAIL_CONFIG_BYTES:
            return {}
        config_text = config_path.read_text(encoding="utf-8")
        config = _yaml.safe_load(config_text) if _yaml is not None else None
        config = config or {}
    except Exception:
        return {}
    if config and not isinstance(config, Mapping):
        return {}

    local = _fallback_proxy_rows(config_text)
    local.update(_proxy_rows_details(config.get("proxies")))

    providers: dict[str, Any] = {}
    provider_intervals: dict[str, int] = {}
    configured: Mapping[str, Any] = config.get("proxy-providers") if isinstance(config, Mapping) else {}
    if not isinstance(configured, Mapping):
        configured = {}
    fallback_specs = _fallback_provider_specs(config_text)
    provider_names = list(dict.fromkeys([*configured.keys(), *fallback_specs.keys()]))
    if provider_names:
        for provider_name in provider_names:
            spec = configured.get(provider_name, {})
            if not isinstance(spec, Mapping):
                spec = {}
            provider_name_text = str(provider_name)
            interval = _healthcheck_interval(spec)
            if interval:
                provider_intervals[provider_name_text] = interval
            if spec.get("type") == "inline":
                # Backups and local copies can embed a formerly file-backed provider.
                providers[provider_name_text] = _proxy_rows_details(spec.get("payload"))
                continue
            configured_path = str(spec.get("path") or fallback_specs.get(provider_name_text) or "").strip()
            path_candidates = [configured_path] if configured_path else []
            # Mihomo's default HTTP-provider cache location. It is also the
            # path generated by Xkeen, but older/custom configs may omit path.
            path_candidates.extend((
                f"proxy_providers/{provider_name_text}.yaml",
                f"providers/{provider_name_text}.yaml",
            ))
            try:
                provider_path = None
                for raw_path in path_candidates:
                    candidate_path = Path(raw_path).expanduser()
                    if not candidate_path.is_absolute():
                        candidate_path = root_path / candidate_path
                    try:
                        candidate_path = candidate_path.resolve(strict=True)
                        candidate_path.relative_to(root_path)
                        provider_path = candidate_path
                        break
                    except (OSError, ValueError):
                        continue
                if provider_path is None:
                    continue
                provider_path.relative_to(root_path)
                if provider_path.stat().st_size > MAX_PROXY_DETAIL_CONFIG_BYTES:
                    continue
                provider_text = provider_path.read_text(encoding="utf-8")
                provider_rows = _fallback_proxy_rows(provider_text)
                if _yaml is not None:
                    content = _yaml.safe_load(provider_text) or {}
                    if isinstance(content, Mapping):
                        provider_rows.update(_proxy_rows_details(content.get("proxies")))
                if provider_rows:
                    providers[provider_name_text] = provider_rows
            except Exception:
                continue
    group_intervals: dict[str, int] = {}
    if isinstance(config, Mapping):
        raw_groups = config.get("proxy-groups")
        if isinstance(raw_groups, list):
            for raw_group in raw_groups:
                if not isinstance(raw_group, Mapping):
                    continue
                group_name = str(raw_group.get("name") or "").strip()
                interval = _healthcheck_interval(raw_group)
                if group_name and interval:
                    group_intervals[group_name] = interval
    return {
        "local": local,
        "providers": providers,
        "provider_intervals": provider_intervals,
        "group_intervals": group_intervals,
    }


def _read_action_body() -> Mapping[str, Any] | None:
    if not request.is_json:
        return None
    try:
        body = read_request_json_limited(
            request,
            max_bytes=MAX_ACTION_BODY_BYTES,
            default=None,
        )
    except PayloadTooLargeError:
        raise
    return body if isinstance(body, Mapping) else None


def _action_name(body: Mapping[str, Any], field: str) -> str | None:
    value = body.get(field)
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or len(name) > MAX_ACTION_NAME_CHARS or any(ord(char) < 32 for char in name):
        return None
    return name


def _delay_timeout_ms(body: Mapping[str, Any], preset: str) -> int:
    """Resolve the probe timeout the panel will be told about.

    A missing or non-numeric field means "use the preset default" rather than a
    request error: the probe is a diagnostic, and refusing to measure because a
    hint was malformed would be worse than measuring with the default. Values
    outside the supported range are clamped for the same reason.
    """

    fallback = MIHOMO_CLASH_DELAY_PRESETS.get(str(preset))
    default_ms = int(fallback.timeout_ms) if fallback is not None else 5000
    raw = body.get("timeout_ms")
    if isinstance(raw, bool) or not isinstance(raw, int):
        return default_ms
    low, high = MIHOMO_CLASH_DELAY_TIMEOUT_BOUNDS
    return max(low, min(high, raw))


def _guard_rejected(rejected: MihomoClashActionRejected):
    response = error_response(
        "Операция Mihomo временно ограничена.",
        429,
        ok=False,
        code=rejected.code,
        retryable=True,
        retry_after_seconds=rejected.retry_after_seconds,
    )
    try:
        response[0].headers["Retry-After"] = str(rejected.retry_after_seconds)
    except Exception:
        pass
    return response


def create_mihomo_clash_blueprint(
    *,
    mihomo_config_file: str,
    mihomo_root: str | None = None,
    ui_state_dir: str | None = None,
    discovery_factory: DiscoveryFactory = discover_mihomo_clash_target,
    client_factory: ClientFactory = MihomoClashClient,
    audit_logger: AuditLogger | None = None,
    action_guard: ActionGuard | None = None,
    cache: Cache | None = None,
    device_map_factory: DeviceMapFactory = get_mihomo_clash_device_map,
    egress_info_factory: EgressInfoFactory = get_mihomo_egress_info,
    traffic_analytics: MihomoTrafficAnalyticsCollector | None = None,
) -> Blueprint:
    bp = Blueprint("mihomo_clash", __name__)
    root = str(mihomo_root or Path(mihomo_config_file).parent)
    guard = action_guard or MihomoClashActionGuard()
    # A standalone blueprint (including unit-test fixtures) gets an isolated
    # cache. The production app passes the process-wide shared instance below
    # so config/runtime mutations can invalidate every Mihomo facade route.
    snapshot_cache = cache or MihomoClashCache()
    analytics = traffic_analytics

    def _analytics_connections() -> Mapping[str, Any]:
        discovery = discovery_factory(mihomo_config_file, root)
        if discovery.target is None:
            raise RuntimeError("mihomo_target_unavailable")
        response = client_factory(discovery.target).request_json("connections_snapshot")
        return build_mihomo_clash_connections_dto(
            response.payload,
            device_map=device_map_factory(),
            max_rows=1000,
            include_details=False,
        )

    analytics_demo = str(
        os.environ.get("XKEEN_MIHOMO_TRAFFIC_DEMO", "0")
    ).strip().lower() in {"1", "true", "yes", "on"}
    analytics_enabled = str(
        os.environ.get("XKEEN_MIHOMO_TRAFFIC_ANALYTICS_ENABLE", "1")
    ).strip().lower() not in {"0", "false", "no", "off"}
    if analytics is None and ui_state_dir and analytics_enabled and not analytics_demo:
        try:
            sample_interval = float(
                os.environ.get("XKEEN_MIHOMO_TRAFFIC_SAMPLE_SECONDS", "10") or 10
            )
            client_interval = float(
                os.environ.get("XKEEN_MIHOMO_TRAFFIC_CLIENT_SECONDS", "30") or 30
            )
            retention_days = int(
                os.environ.get("XKEEN_MIHOMO_TRAFFIC_RETENTION_DAYS", "30") or 30
            )
            analytics = MihomoTrafficAnalyticsCollector(
                db_path=str(Path(ui_state_dir) / "mihomo-traffic.sqlite3"),
                connections_factory=_analytics_connections,
                clients_factory=sample_router_clients,
                sample_interval_seconds=sample_interval,
                client_interval_seconds=client_interval,
                retention_seconds=retention_days * 24 * 60 * 60,
            )
            analytics.start()
        except Exception:
            analytics = None

    def _client_or_response(discovery: MihomoClashDiscovery | None = None):
        if discovery is None:
            discovery = discovery_factory(mihomo_config_file, root)
        if discovery.target is None:
            return None, error_response(
                "Mihomo controller не настроен или заблокирован.",
                503,
                ok=False,
                code="mihomo_clash_target_unavailable",
                retryable=False,
            )
        return client_factory(discovery.target), None

    def _cache_key(namespace: str, discovery: MihomoClashDiscovery, variant: str = ""):
        return build_cache_key(
            namespace,
            target=discovery.target,
            config_path=mihomo_config_file,
            variant=variant,
        )

    def _cached_yaml_transport_index(discovery: MihomoClashDiscovery) -> dict[str, Any]:
        key = _cache_key("yaml", discovery, "proxy-transport")
        return snapshot_cache.get_or_set(
            key,
            lambda: _load_proxy_transport_index(mihomo_config_file, root),
            ttl_seconds=None,
        )

    def _invalidate_snapshots(*namespaces: str) -> None:
        snapshot_cache.invalidate(
            namespaces=set(namespaces) if namespaces else None,
        )

    def _audit_action(action: str, ok: bool, **metadata: Any) -> None:
        if audit_logger is None:
            return
        safe_metadata = {
            key: value
            for key, value in metadata.items()
            if key in {
                "group",
                "scope",
                "preset",
                "provider_kind",
                "error_code",
                "mode",
                "previous_mode",
                "timeout_ms",
                "qtype",
                "dns_name",
                "cache_kind",
            }
            and isinstance(value, (str, int, bool))
        }
        try:
            audit_logger(
                bool(ok),
                source="mihomo-clash",
                action=str(action or "unknown")[:48],
                **safe_metadata,
            )
        except TypeError:
            try:
                audit_logger(bool(ok), source="mihomo-clash")
            except Exception:
                pass
        except Exception:
            pass

    def _acquire_action(action: str):
        subject = str(session.get("user") or "authenticated")
        lease, rejected = guard.try_acquire(action, subject)
        if rejected is not None:
            return None, _guard_rejected(rejected)
        return lease, None

    @bp.get("/api/mihomo/clash/capabilities")
    def api_mihomo_clash_capabilities():
        """Return the Stage 0 matrix and current runtime readiness.

        This is a read-only diagnostic endpoint.  It performs only the
        version probe by default; optional endpoint probing is enabled with
        ``XKEEN_MIHOMO_CAPABILITY_PROBE=1`` and remains bounded/read-only.
        """

        discovery = discovery_factory(mihomo_config_file, root)
        version_payload: Any = None
        state = "target_unavailable"
        runtime_probe: Mapping[str, bool] = {}
        if discovery.target is not None:
            try:
                client = client_factory(discovery.target)
                version_payload = client.request_json("version").payload
                state = "ready"
                if str(os.environ.get("XKEEN_MIHOMO_CAPABILITY_PROBE") or "").strip().lower() in {
                    "1", "true", "yes", "on",
                }:
                    runtime_probe = probe_non_mutating_capabilities(client)
            except MihomoClashClientError as exc:
                state = exc.code
            except Exception:
                state = "probe_failed"

        values, details = build_capability_state(
            version_payload,
            status_ready=state == "ready",
            ws_runtime=_ws_runtime_available(),
            env=os.environ,
            runtime_probe=runtime_probe,
        )
        matrix = capability_matrix_payload()
        return jsonify(
            {
                "ok": state == "ready",
                "schema_version": 1,
                "state": state,
                "matrix_version": matrix["version"],
                "matrix": matrix["capabilities"],
                "flags": mihomo_feature_flags(os.environ),
                "capabilities": values,
                "capability_details": details,
            }
        ), 200

    @bp.route(
        "/api/mihomo/clash/dns/query",
        methods=("GET", "POST"),
    )
    def api_mihomo_clash_dns_query():
        """Run one bounded, allow-listed DNS diagnostic query."""

        try:
            name, qtype, _source = _dns_request_values()
        except MihomoClashClientError as exc:
            return error_response(
                "Некорректный DNS-запрос.",
                exc.status,
                ok=False,
                code=exc.code,
                retryable=False,
            )

        lease, rejected_response = _acquire_action("dns-query")
        if rejected_response:
            return rejected_response
        discovery = discovery_factory(mihomo_config_file, root)
        if discovery.target is None:
            lease.release()
            return error_response(
                "Mihomo controller не настроен или заблокирован.",
                503,
                ok=False,
                code="mihomo_clash_target_unavailable",
                retryable=False,
            )
        client = client_factory(discovery.target)
        try:
            supported, details = _dns_capability_state(client, "dns_query")
            if not supported:
                return _dns_not_supported("dns_query", details)

            cache_key = _cache_key(
                "dns",
                discovery,
                f"{name.strip().rstrip('.').casefold()}|{qtype}",
            )

            def load_query() -> dict[str, Any]:
                result = client.query_dns(name, qtype)
                config_payload: Mapping[str, Any] = {}
                try:
                    config_result = client.request_json("configs")
                    config_payload = _merge_dns_config_fallback(
                        getattr(config_result, "payload", None),
                        mihomo_config_file,
                    )
                except Exception:
                    # DNS remains useful when a compatible core exposes
                    # /dns/query but not the optional /configs shape.
                    config_payload = _safe_config_file_payload(mihomo_config_file)
                return normalize_dns_query(
                    getattr(result, "payload", None),
                    name=name.strip().rstrip("."),
                    qtype=qtype,
                    latency_ms=float(getattr(result, "elapsed_ms", 0.0) or 0.0),
                    config_payload=config_payload,
                )

            lookup = snapshot_cache.fetch(
                cache_key,
                load_query,
                ttl_seconds=DNS_QUERY_CACHE_TTL_SECONDS,
            )
            payload = dict(lookup.value or {})
            payload["cached"] = bool(lookup.hit)
            payload["cache"] = {
                "hit": bool(lookup.hit),
                "waited": bool(lookup.waited),
            }
            return jsonify(payload), 200
        except MihomoClashClientError as exc:
            if exc.code == "endpoint_not_supported":
                return _dns_not_supported("dns_query", {"reason": "upstream_unsupported"})
            return jsonify(
                dns_error_payload(
                    name=name,
                    qtype=qtype,
                    reason=exc.code,
                )
            ), exc.status
        except Exception:
            return jsonify(
                dns_error_payload(
                    name=name,
                    qtype=qtype,
                    reason="upstream_error",
                )
            ), 502
        finally:
            lease.release()

    @bp.route(
        "/api/mihomo/clash/dns/route-check",
        methods=("GET",),
    )
    def api_mihomo_clash_dns_route_check():
        """Probe the local UDP/53 listener, separately from controller DNS API."""

        try:
            name, qtype, _source = _dns_request_values()
        except MihomoClashClientError as exc:
            return error_response(
                "Некорректный DNS-запрос.",
                exc.status,
                ok=False,
                code=exc.code,
                retryable=False,
            )
        if qtype not in {"A", "AAAA"}:
            return error_response(
                "Проверка listener поддерживает только записи A и AAAA.",
                400,
                ok=False,
                code="dns_route_type_invalid",
                retryable=False,
            )
        lease, rejected_response = _acquire_action("dns-route-check")
        if rejected_response:
            return rejected_response
        discovery = discovery_factory(mihomo_config_file, root)
        if discovery.target is None:
            lease.release()
            return error_response(
                "Mihomo controller не настроен или заблокирован.",
                503,
                ok=False,
                code="mihomo_clash_target_unavailable",
                retryable=False,
            )
        client = client_factory(discovery.target)
        try:
            config_payload: Mapping[str, Any] = {}
            try:
                config_result = client.request_json("configs")
                config_payload = _merge_dns_config_fallback(
                    getattr(config_result, "payload", None),
                    mihomo_config_file,
                )
            except Exception:
                config_payload = _safe_config_file_payload(mihomo_config_file)
            return jsonify(
                probe_dns_listener(
                    name,
                    qtype=qtype,
                    config_payload=config_payload,
                )
            ), 200
        except ValueError as exc:
            return error_response(
                "Проверка DNS listener недоступна для этого запроса.",
                400,
                ok=False,
                code="dns_route_probe_invalid",
                retryable=False,
                detail=str(exc)[:128],
            )
        except Exception:
            return error_response(
                "Не удалось проверить DNS listener роутера.",
                502,
                ok=False,
                code="dns_route_probe_failed",
                retryable=True,
            )
        finally:
            lease.release()

    def _flush_dns_cache(kind: str):
        """Confirm, guard, execute and audit one cache maintenance action."""

        capability = "dns_flush" if kind == "dns" else "fake_ip_flush"
        action = "dns-flush" if kind == "dns" else "fake-ip-flush"
        try:
            body = _read_action_body() or {}
        except PayloadTooLargeError:
            _audit_action(action, False, error_code="payload_too_large", cache_kind=kind)
            return error_response(
                "Тело запроса слишком большое.",
                413,
                ok=False,
                code="payload_too_large",
            )
        if body.get("confirmed") is not True:
            _audit_action(action, False, error_code="confirmation_required", cache_kind=kind)
            return error_response(
                "Для очистки кэша требуется явное подтверждение.",
                400,
                ok=False,
                code="confirmation_required",
            )

        lease, rejected_response = _acquire_action(action)
        if rejected_response:
            _audit_action(action, False, error_code="guard_rejected", cache_kind=kind)
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            _audit_action(action, False, error_code="target_unavailable", cache_kind=kind)
            return unavailable
        try:
            supported, details = _dns_capability_state(client, capability)
            if not supported:
                _audit_action(action, False, error_code="not_supported", cache_kind=kind)
                return _dns_not_supported(capability, details)
            if kind == "dns":
                result = client.flush_dns_cache()
            else:
                result = client.flush_fake_ip_cache()
        except MihomoClashClientError as exc:
            _audit_action(action, False, error_code=exc.code, cache_kind=kind)
            if exc.code == "endpoint_not_supported":
                return _dns_not_supported(capability, {"reason": "upstream_unsupported"})
            return _safe_client_error(exc)
        except Exception:
            _audit_action(action, False, error_code="internal_error", cache_kind=kind)
            return error_response(
                "Не удалось очистить кэш Mihomo.",
                502,
                ok=False,
                code="mihomo_dns_flush_failed",
                retryable=True,
            )
        finally:
            lease.release()

        snapshot_cache.invalidate(namespaces={"dns"})
        _audit_action(action, True, cache_kind=kind)
        return jsonify(
            {
                "ok": True,
                "schema_version": 1,
                "cache": kind,
                "flushed": True,
                "upstream_status": int(getattr(result, "status", 204) or 204),
            }
        ), 200

    @bp.post("/api/mihomo/clash/dns/flush")
    def api_mihomo_clash_dns_flush():
        return _flush_dns_cache("dns")

    @bp.post("/api/mihomo/clash/fake-ip/flush")
    def api_mihomo_clash_fake_ip_flush():
        return _flush_dns_cache("fake-ip")

    @bp.get("/api/mihomo/clash/dns/cache")
    def api_mihomo_clash_dns_cache_search():
        """Expose cache search only when an explicit client adapter exists."""

        client, unavailable = _client_or_response()
        if unavailable:
            return unavailable
        query = str(request.args.get("q") or "").strip()
        search = getattr(client, "search_dns_cache", None)
        if not callable(search):
            return _dns_not_supported("dns_cache_search", {"reason": "api_unavailable"})
        try:
            result = search(query)
        except MihomoClashClientError as exc:
            return _safe_client_error(exc)
        except Exception:
            return error_response(
                "Не удалось прочитать DNS cache Mihomo.",
                502,
                ok=False,
                code="mihomo_dns_cache_failed",
                retryable=True,
            )
        return jsonify(
            {
                "ok": True,
                "schema_version": 1,
                "cache": "dns",
                "query": query[:128],
                "entries": list(getattr(result, "payload", []) or [])[:256],
            }
        ), 200

    @bp.get("/api/mihomo/clash/fake-ip/cache")
    def api_mihomo_clash_fake_ip_cache_search():
        client, unavailable = _client_or_response()
        if unavailable:
            return unavailable
        query = str(request.args.get("q") or "").strip()
        search = getattr(client, "search_fake_ip_cache", None)
        if not callable(search):
            return _dns_not_supported("fake_ip_cache_search", {"reason": "api_unavailable"})
        try:
            result = search(query)
        except MihomoClashClientError as exc:
            return _safe_client_error(exc)
        except Exception:
            return error_response(
                "Не удалось прочитать Fake-IP cache Mihomo.",
                502,
                ok=False,
                code="mihomo_fake_ip_cache_failed",
                retryable=True,
            )
        return jsonify(
            {
                "ok": True,
                "schema_version": 1,
                "cache": "fake-ip",
                "query": query[:128],
                "entries": list(getattr(result, "payload", []) or [])[:256],
            }
        ), 200

    @bp.get("/api/mihomo/clash/cache")
    def api_mihomo_clash_cache_stats():
        return jsonify(
            {
                "ok": True,
                "schema_version": 1,
                "cache": snapshot_cache.stats(),
            }
        ), 200

    @bp.get("/api/mihomo/clash/status")
    def api_mihomo_clash_status():
        discovery = discovery_factory(mihomo_config_file, root)
        if discovery.target is None:
            state = "controller_missing"
            codes = {item.code for item in discovery.diagnostics}
            if codes & {"config_missing", "mihomo_root_missing"}:
                state = "not_configured"
            elif "port_not_allowed" in codes:
                state = "blocked"
            status_payload = _status_payload(
                discovery,
                state=state,
                status_capability=False,
            )
            return jsonify(
                build_mihomo_clash_snapshot_envelope(
                    status_payload,
                    stream_type="mihomo-clash-status",
                    sequence=0,
                    state=state,
                )
            ), 200

        client = client_factory(discovery.target)
        try:
            version_lookup = snapshot_cache.fetch(
                _cache_key("status", discovery, "version"),
                lambda: _safe_response_snapshot(
                    "version", client.request_json("version")
                ),
                ttl_seconds=0.0,
            )
            config_lookup = snapshot_cache.fetch(
                _cache_key("config", discovery, "runtime"),
                lambda: _safe_response_snapshot(
                    "configs", client.request_json("configs")
                ),
                ttl_seconds=STATUS_CACHE_TTL_SECONDS,
            )
            status_inputs = {
                "version": (version_lookup.value or {}).get("payload", {}),
                "configs": (config_lookup.value or {}).get("payload", {}),
                "telemetry": {
                    "version": (version_lookup.value or {}).get("telemetry", {}),
                    "configs": (config_lookup.value or {}).get("telemetry", {}),
                    "cache": {
                        "version_hit": bool(version_lookup.hit),
                        "version_waited": bool(version_lookup.waited),
                        "config_hit": bool(config_lookup.hit),
                        "config_waited": bool(config_lookup.waited),
                    },
                },
            }
            version_payload = status_inputs.get("version", {})
            config_payload = status_inputs.get("configs", {})
        except MihomoClashClientError as exc:
            state = "error"
            if exc.code == "api_unauthorized":
                state = "unauthorized"
            elif exc.code in {"upstream_timeout", "upstream_unreachable"}:
                state = "core_stopped"
            payload = _status_payload(
                discovery,
                state=state,
                status_capability=False,
            )
            payload["error"] = {
                "code": exc.code,
                "retryable": exc.retryable,
            }
            return jsonify(
                build_mihomo_clash_snapshot_envelope(
                    payload,
                    stream_type="mihomo-clash-status",
                    sequence=0,
                    state=state,
                )
            ), 200
        except Exception:
            return error_response(
                "Не удалось получить состояние Mihomo API.",
                500,
                ok=False,
                code="mihomo_clash_status_failed",
            )

        # A Clash-compatible API can belong to another core. Do not expose its
        # groups/rules as if they were driven by the active Mihomo config: the
        # next worker request may mutate the wrong process.
        if _controller_identity_conflict(version_payload):
            payload = _status_payload(
                discovery,
                state="controller_conflict",
                status_capability=False,
            )
            payload["error"] = {
                "code": "mihomo_controller_identity_mismatch",
                "retryable": False,
            }
            return jsonify(
                build_mihomo_clash_snapshot_envelope(
                    payload,
                    stream_type="mihomo-clash-status",
                    sequence=0,
                    state="controller_conflict",
                )
            ), 200

        # Runtime probing is opt-in because even a read-only /traffic or DNS
        # request consumes resources on a weak router.  Static version gates
        # and the detailed ``capability_details`` contract are still returned
        # on every status call.
        runtime_probe: Mapping[str, bool] = {}
        if str(os.environ.get("XKEEN_MIHOMO_CAPABILITY_PROBE") or "").strip().lower() in {
            "1", "true", "yes", "on",
        }:
            runtime_probe = probe_non_mutating_capabilities(client)

        status_payload = _status_payload(
            discovery,
            state="ready",
            version_payload=version_payload,
            config_payload=config_payload,
            status_capability=True,
            runtime_probe=runtime_probe,
            telemetry={
                "version": status_inputs.get("telemetry", {}).get("version", {}),
                "configs": status_inputs.get("telemetry", {}).get("configs", {}),
                "cache": snapshot_cache.stats(),
            },
        )
        return jsonify(
            build_mihomo_clash_snapshot_envelope(
                status_payload,
                stream_type="mihomo-clash-status",
                sequence=1,
                state="ready",
            )
        ), 200

    @bp.get("/api/mihomo/clash/egress-info")
    def api_mihomo_clash_egress_info():
        client, unavailable = _client_or_response()
        if unavailable:
            return unavailable
        try:
            configs = client.request_json("configs")
            config = configs.payload if isinstance(configs.payload, Mapping) else {}
            try:
                config_text = Path(mihomo_config_file).read_text(encoding="utf-8")
            except OSError:
                config_text = ""
            proxy_port = configured_egress_proxy_port(config_text, config)
            force_refresh = str(request.args.get("refresh") or "").strip().lower() in {
                "1", "true", "yes", "on",
            }
            info = dict(egress_info_factory(proxy_port, force_refresh=force_refresh))
        except MihomoEgressInfoError as exc:
            setup_available = exc.code == "mihomo_proxy_port_unavailable"
            extra = {
                "setup_available": setup_available,
                "setup_endpoint": (
                    "/api/mihomo/security/egress-listener-preview"
                    if setup_available else None
                ),
            }
            if exc.upstream_status is not None:
                extra["upstream_status"] = exc.upstream_status
            if exc.retry_after_seconds is not None:
                extra["retry_after_seconds"] = exc.retry_after_seconds
            response = error_response(
                str(exc),
                exc.status,
                ok=False,
                code=exc.code,
                retryable=exc.status >= 500,
                **extra,
            )
            if exc.retry_after_seconds:
                response[0].headers["Retry-After"] = str(exc.retry_after_seconds)
            return response
        except MihomoClashClientError as exc:
            return _safe_client_error(exc)
        except Exception:
            return error_response(
                "Не удалось определить IP выхода Mihomo.",
                502,
                ok=False,
                code="mihomo_egress_info_failed",
                retryable=True,
            )

        return jsonify({
            "ok": True,
            "schema_version": 1,
            "route_scope": "mihomo_proxy",
            "lookup_host": "ipapi.co",
            **info,
        }), 200

    @bp.get("/api/mihomo/clash/diagnostics/trace")
    def api_mihomo_clash_diagnostics_trace():
        """Explain one domain's DNS answer and first safely-evaluable rule."""

        try:
            domain = normalize_trace_domain(request.args.get("domain"))
        except ValueError:
            return error_response(
                "Укажите корректное доменное имя.",
                400,
                ok=False,
                code="mihomo_trace_domain_invalid",
                retryable=False,
            )

        client, unavailable = _client_or_response()
        if unavailable:
            return unavailable
        upstream_error = "Mihomo API не выполнил DNS-запрос."
        try:
            # Keep the trace read-only and use only named, allow-listed client
            # operations. No raw paths or user-supplied upstream URLs cross
            # the facade boundary.
            dns_payload = None
            try:
                dns_payload = client.query_dns(domain, "A").payload
            except MihomoClashClientError as exc:
                # A core without an enabled resolver can still provide rules and proxies.
                if exc.code != "endpoint_not_supported" and exc.upstream_status != 500:
                    raise
            upstream_error = "Mihomo API не вернул правила маршрутизации."
            rules_response = client.request_json("rules")
            upstream_error = "Mihomo API не вернул список прокси."
            proxies_response = client.request_json("proxies")
            def match_rule_set(provider_name: str, trace_domain: str, addresses: Sequence[str]) -> tuple[str, str]:
                try:
                    return match_rule_provider(
                        config_file=mihomo_config_file,
                        mihomo_root=root,
                        provider_name=provider_name,
                        domain=trace_domain,
                        addresses=addresses,
                        network="tcp",
                        destination_port=443,
                    )
                except RuleProviderInspectorError as exc:
                    return "unknown", exc.message
            payload = build_trace_result(
                domain=domain,
                dns_payload=dns_payload,
                rules_payload=rules_response.payload,
                proxies_payload=proxies_response.payload,
                rule_set_matcher=match_rule_set,
            )
        except MihomoClashClientError as exc:
            return _safe_client_error(exc, upstream_error)
        except Exception:
            return error_response(
                "Не удалось построить трассировку маршрута.",
                502,
                ok=False,
                code="mihomo_trace_failed",
                retryable=True,
            )
        return jsonify({"ok": True, **payload}), 200

    @bp.get("/api/mihomo/clash/diagnostics/traffic")
    def api_mihomo_clash_diagnostics_traffic():
        raw_range = str(request.args.get("range") or "24h").strip().lower()
        range_seconds = {
            "1h": 3600,
            "6h": 6 * 3600,
            "24h": 24 * 3600,
            "7d": 7 * 24 * 3600,
            "14d": 14 * 24 * 3600,
            "30d": 30 * 24 * 3600,
        }.get(raw_range)
        if range_seconds is None:
            return error_response(
                "Допустимые диапазоны: 1h, 6h, 24h, 7d, 14d или 30d.",
                400,
                ok=False,
                code="mihomo_traffic_range_invalid",
                retryable=False,
            )
        if analytics_demo:
            payload = build_demo_traffic_analytics(range_seconds=range_seconds)
            response = jsonify({"ok": True, **payload})
            response.headers["Cache-Control"] = "no-store"
            return response, 200
        if analytics is None:
            return error_response(
                "Сбор статистики трафика недоступен в текущем окружении.",
                503,
                ok=False,
                code="mihomo_traffic_analytics_unavailable",
                retryable=True,
            )
        try:
            payload = analytics.summary(range_seconds=range_seconds)
        except Exception:
            return error_response(
                "Не удалось прочитать локальную статистику трафика.",
                503,
                ok=False,
                code="mihomo_traffic_analytics_failed",
                retryable=True,
            )
        response = jsonify({"ok": True, **payload})
        response.headers["Cache-Control"] = "no-store"
        return response, 200

    @bp.delete("/api/mihomo/clash/diagnostics/traffic")
    def api_mihomo_clash_diagnostics_traffic_clear():
        try:
            body = _read_action_body()
        except PayloadTooLargeError:
            return error_response("Тело запроса слишком большое.", 413, ok=False, code="payload_too_large")
        if not isinstance(body, Mapping) or set(body) != {"confirmed"} or body.get("confirmed") is not True:
            return error_response(
                "Подтвердите удаление всей локальной истории трафика.",
                400, ok=False, code="confirmation_required", retryable=False,
            )
        if analytics_demo or analytics is None:
            return error_response(
                "Очистка локальной истории трафика недоступна в текущем окружении.",
                503, ok=False, code="mihomo_traffic_analytics_unavailable", retryable=False,
            )
        lease, rejected_response = _acquire_action("traffic-clear")
        if rejected_response:
            return rejected_response
        try:
            compacted = analytics.clear_history()
        except Exception:
            _audit_action("traffic-clear", False, error_code="mihomo_traffic_clear_failed")
            return error_response(
                "Не удалось очистить локальную историю трафика.",
                503, ok=False, code="mihomo_traffic_clear_failed", retryable=True,
            )
        finally:
            lease.release()
        _audit_action("traffic-clear", True)
        return jsonify({"ok": True, "cleared": True, "compacted": compacted}), 200

    @bp.put("/api/mihomo/clash/runtime-mode")
    def api_mihomo_clash_runtime_mode():
        try:
            body = _read_action_body()
        except PayloadTooLargeError:
            return error_response(
                "Тело запроса слишком большое.",
                413,
                ok=False,
                code="payload_too_large",
            )
        if not isinstance(body, Mapping) or set(body) != {"mode"}:
            return error_response(
                "Ожидается только поле mode.",
                400,
                ok=False,
                code="invalid_runtime_mode_payload",
            )
        mode = body.get("mode")
        if not isinstance(mode, str) or mode.strip().lower() not in {"rule", "global", "direct"}:
            return error_response(
                "Допустимые режимы Mihomo: rule, global или direct.",
                400,
                ok=False,
                code="invalid_runtime_mode",
            )
        mode = mode.strip().lower()

        lease, rejected_response = _acquire_action("runtime-mode")
        if rejected_response:
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        previous_mode = ""
        try:
            before = client.request_json("configs")
            if isinstance(before.payload, Mapping):
                previous_mode = str(before.payload.get("mode") or "").strip().lower()
            if previous_mode != mode:
                client.set_runtime_mode(mode)
            after = client.request_json("configs")
            current_mode = (
                str(after.payload.get("mode") or "").strip().lower()
                if isinstance(after.payload, Mapping)
                else ""
            )
        except MihomoClashClientError as exc:
            _audit_action(
                "runtime-mode",
                False,
                mode=mode,
                previous_mode=previous_mode,
                error_code=exc.code,
            )
            return _safe_client_error(exc)
        except Exception:
            _audit_action(
                "runtime-mode",
                False,
                mode=mode,
                previous_mode=previous_mode,
                error_code="internal_error",
            )
            return error_response(
                "Не удалось переключить режим Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_runtime_mode_failed",
            )
        finally:
            lease.release()

        if previous_mode != current_mode:
            _invalidate_snapshots("status", "config", "groups", "providers", "rules")
        reconciled = current_mode == mode
        _audit_action(
            "runtime-mode",
            reconciled,
            mode=mode,
            previous_mode=previous_mode,
            **({} if reconciled else {"error_code": "runtime_mode_not_applied"}),
        )
        return jsonify(
            {
                "ok": reconciled,
                "schema_version": 1,
                "mode": current_mode,
                "previous_mode": previous_mode,
                "changed": previous_mode != current_mode,
                "reconciled": reconciled,
                "persistent": False,
            }
        ), (200 if reconciled else 409)

    @bp.get("/api/mihomo/clash/proxy-groups")
    def api_mihomo_clash_proxy_groups():
        discovery = discovery_factory(mihomo_config_file, root)
        client, unavailable = _client_or_response(discovery)
        if unavailable:
            return unavailable
        try:
            def load_groups() -> dict[str, Any]:
                # These are independent read-only snapshots. Use separate
                # clients so TCP/Unix connections are never shared across
                # worker threads.
                with ThreadPoolExecutor(
                    max_workers=2, thread_name_prefix="mihomo-groups"
                ) as executor:
                    proxies_future = executor.submit(client.request_json, "proxies")
                    providers_client = client_factory(discovery.target)
                    providers_future = executor.submit(
                        providers_client.request_json, "providers_proxies"
                    )
                    proxies = proxies_future.result()
                    provider_error = ""
                    try:
                        providers = providers_future.result()
                    except MihomoClashClientError as exc:
                        providers = None
                        provider_error = exc.code
                    except Exception:
                        providers = None
                        provider_error = "provider_enrichment_failed"
                payload = build_mihomo_clash_proxy_groups_dto(
                    proxies.payload,
                    providers.payload if providers is not None else None,
                    _cached_yaml_transport_index(discovery),
                )
                payload["telemetry"] = {
                    "proxies": {
                        "elapsed_ms": proxies.elapsed_ms,
                        "size_bytes": proxies.size_bytes,
                    },
                    "providers": (
                        {
                            "elapsed_ms": providers.elapsed_ms,
                            "size_bytes": providers.size_bytes,
                        }
                        if providers is not None
                        else {
                            "degraded": True,
                            "error": provider_error,
                        }
                    ),
                }
                return payload

            lookup = snapshot_cache.fetch(
                _cache_key("groups", discovery, "proxy-groups"),
                load_groups,
                ttl_seconds=GROUPS_CACHE_TTL_SECONDS,
                wait_timeout_seconds=GROUPS_CACHE_WAIT_SECONDS,
            )
        except MihomoClashCacheWaitTimeout:
            return error_response(
                "Предыдущая загрузка групп Mihomo зависла. Повторите запрос.",
                503,
                ok=False,
                code="mihomo_clash_groups_wait_timeout",
                retryable=True,
            )
        except MihomoClashClientError as exc:
            return _safe_client_error(exc)
        except Exception:
            return error_response(
                "Не удалось получить группы Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_proxy_groups_failed",
            )

        payload = dict(lookup.value or {})
        payload["ok"] = True
        payload["capabilities"] = _capabilities(
            status=True,
            proxy_groups=True,
            proxy_select=True,
            proxy_delay=True,
        )
        payload["telemetry"]["cache"] = {
            "hit": bool(lookup.hit),
            "waited": bool(lookup.waited),
        }
        return jsonify(
            build_mihomo_clash_snapshot_envelope(
                payload,
                stream_type="mihomo-clash-proxy-groups",
                sequence=1,
                state="live",
            )
        ), 200

    @bp.get("/api/mihomo/clash/smart/weights")
    def api_mihomo_clash_smart_weights():
        client, unavailable = _client_or_response()
        if unavailable:
            return unavailable
        try:
            response = client.request_json("smart_weights")
            payload = build_mihomo_clash_smart_weights_dto(response.payload)
        except MihomoClashClientError as exc:
            return _safe_client_error(exc)
        except Exception:
            return error_response(
                "Не удалось получить Smart-веса Mihomo.",
                502,
                ok=False,
                code="mihomo_clash_smart_weights_failed",
                retryable=True,
            )
        payload["ok"] = True
        payload["telemetry"] = {
            "elapsed_ms": response.elapsed_ms,
            "size_bytes": response.size_bytes,
        }
        return jsonify(payload), 200

    @bp.post("/api/mihomo/clash/smart/flush")
    def api_mihomo_clash_smart_flush():
        lease, rejected_response = _acquire_action("smart-flush")
        if rejected_response:
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        try:
            response = client.flush_smart_cache()
        except MihomoClashClientError as exc:
            _audit_action("smart-flush", False, error_code=exc.code)
            return _safe_client_error(exc)
        except Exception:
            _audit_action("smart-flush", False, error_code="internal_error")
            return error_response(
                "Не удалось сбросить Smart-веса Mihomo.",
                502,
                ok=False,
                code="mihomo_clash_smart_flush_failed",
                retryable=True,
            )
        finally:
            lease.release()
        _invalidate_snapshots("groups")
        _audit_action("smart-flush", True)
        return jsonify({
            "ok": True,
            "schema_version": 1,
            "flushed": True,
            "elapsed_ms": response.elapsed_ms,
        }), 200

    @bp.get("/api/mihomo/clash/rules")
    def api_mihomo_clash_rules():
        discovery = discovery_factory(mihomo_config_file, root)
        client, unavailable = _client_or_response(discovery)
        if unavailable:
            return unavailable
        try:
            def load_rules() -> dict[str, Any]:
                result = client.request_json("rules")
                payload = build_mihomo_clash_rules_dto(result.payload)
                payload["telemetry"] = {
                    "elapsed_ms": result.elapsed_ms,
                    "size_bytes": result.size_bytes,
                }
                return payload

            lookup = snapshot_cache.fetch(
                _cache_key("rules", discovery, "rules"),
                load_rules,
                ttl_seconds=RULES_CACHE_TTL_SECONDS,
            )
        except MihomoClashClientError as exc:
            return _safe_client_error(exc)
        except Exception:
            return error_response(
                "Не удалось получить правила Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_rules_failed",
            )
        payload = dict(lookup.value or {})
        counter_flag = bool(mihomo_feature_flags(os.environ).get("rule_counters"))
        if not counter_flag:
            payload["rules"] = [
                {
                    key: value
                    for key, value in item.items()
                    if key not in {"hitCount", "hitAt", "missCount", "missAt"}
                }
                for item in payload.get("rules", [])
                if isinstance(item, Mapping)
            ]
            payload["rule_counters"] = {
                "available": False,
                "fields": [],
                "reason": "disabled",
            }
        payload["ok"] = True
        payload["capabilities"] = _capabilities(status=True, rules=True)
        # Reading /rules is the actual bounded runtime proof. Avoid another
        # version/probe request and report the flag plus observed fields.
        payload["capabilities"]["rule_counters"] = bool(
            counter_flag
            and isinstance(payload.get("rule_counters"), Mapping)
            and payload["rule_counters"].get("available") is True
        )
        payload["telemetry"]["cache"] = {
            "hit": bool(lookup.hit),
            "waited": bool(lookup.waited),
        }
        return jsonify(
            build_mihomo_clash_snapshot_envelope(
                payload,
                stream_type="mihomo-clash-rules",
                sequence=1,
                state="live",
            )
        ), 200

    @bp.get("/api/mihomo/clash/providers")
    def api_mihomo_clash_providers():
        discovery = discovery_factory(mihomo_config_file, root)
        client, unavailable = _client_or_response(discovery)
        if unavailable:
            return unavailable
        try:
            def load_providers() -> dict[str, Any]:
                proxy_result = client.request_json("providers_proxies")
                rule_result = client.request_json("providers_rules")
                payload = build_mihomo_clash_providers_dto(
                    proxy_result.payload,
                    rule_result.payload,
                )
                _attach_managed_quotas(payload["providers"], ui_state_dir)
                payload["telemetry"] = {
                    "proxy": {
                        "elapsed_ms": proxy_result.elapsed_ms,
                        "size_bytes": proxy_result.size_bytes,
                    },
                    "rule": {
                        "elapsed_ms": rule_result.elapsed_ms,
                        "size_bytes": rule_result.size_bytes,
                    },
                }
                return payload

            lookup = snapshot_cache.fetch(
                _cache_key("providers", discovery, "providers"),
                load_providers,
                ttl_seconds=PROVIDERS_CACHE_TTL_SECONDS,
            )
        except MihomoClashClientError as exc:
            return _safe_client_error(exc)
        except Exception:
            return error_response(
                "Не удалось получить providers Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_providers_failed",
            )
        payload = dict(lookup.value or {})
        payload["ok"] = True
        payload["capabilities"] = _capabilities(
            status=True,
            providers=True,
            provider_update=True,
            provider_healthcheck=True,
        )
        payload["telemetry"]["cache"] = {
            "hit": bool(lookup.hit),
            "waited": bool(lookup.waited),
        }
        return jsonify(
            build_mihomo_clash_snapshot_envelope(
                payload,
                stream_type="mihomo-clash-providers",
                sequence=1,
                state="live",
            )
        ), 200

    @bp.get("/api/mihomo/clash/providers/rule/<path:provider_name>/content")
    def api_mihomo_clash_rule_provider_content(provider_name: str):
        try:
            payload = inspect_rule_provider(
                config_file=mihomo_config_file,
                mihomo_root=root,
                provider_name=provider_name,
                query=request.args.get("q", ""),
                limit=request.args.get("limit", 200),
                offset=request.args.get("offset", 0),
            )
        except RuleProviderInspectorError as exc:
            return error_response(
                exc.message,
                exc.status,
                ok=False,
                code=exc.code,
                retryable=False,
            )
        except Exception:
            return error_response(
                "Не удалось прочитать rule-provider Mihomo.",
                500,
                ok=False,
                code="mihomo_rule_provider_inspection_failed",
                retryable=False,
            )
        return jsonify(payload), 200

    @bp.post("/api/mihomo/clash/providers/<kind>/<path:provider_name>/update")
    def api_mihomo_clash_provider_update(kind: str, provider_name: str):
        provider_kind = str(kind or "").strip().lower()
        provider = str(provider_name or "").strip()
        if (
            provider_kind not in {"proxy", "rule"}
            or not provider
            or len(provider) > MAX_ACTION_NAME_CHARS
            or any(ord(char) < 32 for char in provider)
        ):
            return error_response(
                "Некорректный provider Mihomo.",
                400,
                ok=False,
                code="invalid_provider",
            )
        lease, rejected_response = _acquire_action("provider-update")
        if rejected_response:
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        try:
            current_proxy = client.request_json("providers_proxies")
            current_rule = client.request_json("providers_rules")
            current = build_mihomo_clash_providers_dto(
                current_proxy.payload,
                current_rule.payload,
            )["providers"]
            if not any(item["kind"] == provider_kind and item["name"] == provider for item in current):
                return error_response(
                    "Provider больше не доступен.",
                    409,
                    ok=False,
                    code="provider_not_found",
                )
            client.update_provider(provider_kind, provider)
        except MihomoClashClientError as exc:
            _audit_action(
                "provider-update",
                False,
                provider_kind=provider_kind,
                error_code=exc.code,
            )
            return _safe_client_error(exc)
        except Exception:
            _audit_action(
                "provider-update",
                False,
                provider_kind=provider_kind,
                error_code="internal_error",
            )
            return error_response(
                "Не удалось обновить provider Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_provider_update_failed",
            )
        finally:
            lease.release()
        _invalidate_snapshots("providers", "groups", "rules")
        _audit_action("provider-update", True, provider_kind=provider_kind)
        return jsonify(
            {"ok": True, "schema_version": 1, "updated": True, "kind": provider_kind}
        ), 200

    @bp.post("/api/mihomo/clash/providers/proxy/<path:provider_name>/healthcheck")
    def api_mihomo_clash_provider_healthcheck(provider_name: str):
        provider = str(provider_name or "").strip()
        if (
            not provider
            or len(provider) > MAX_ACTION_NAME_CHARS
            or any(ord(char) < 32 for char in provider)
        ):
            return error_response(
                "Некорректный proxy provider Mihomo.",
                400,
                ok=False,
                code="invalid_provider",
            )
        lease, rejected_response = _acquire_action("provider-healthcheck")
        if rejected_response:
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        try:
            current_proxy = client.request_json("providers_proxies")
            current = build_mihomo_clash_providers_dto(current_proxy.payload, {})["providers"]
            candidate = next(
                (item for item in current if item["kind"] == "proxy" and item["name"] == provider),
                None,
            )
            if not candidate or not candidate["healthcheck"]:
                return error_response(
                    "Healthcheck для provider недоступен.",
                    409,
                    ok=False,
                    code="provider_healthcheck_not_available",
                )
            client.healthcheck_provider(provider)
        except MihomoClashClientError as exc:
            _audit_action("provider-healthcheck", False, error_code=exc.code)
            return _safe_client_error(exc)
        except Exception:
            _audit_action("provider-healthcheck", False, error_code="internal_error")
            return error_response(
                "Не удалось запустить healthcheck provider Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_provider_healthcheck_failed",
            )
        finally:
            lease.release()
        _invalidate_snapshots("providers", "groups", "rules")
        _audit_action("provider-healthcheck", True)
        return jsonify(
            {"ok": True, "schema_version": 1, "healthcheck_started": True}
        ), 200

    @bp.put("/api/mihomo/clash/proxy-groups/<path:group_name>")
    def api_mihomo_clash_proxy_select(group_name: str):
        try:
            body = _read_action_body()
        except PayloadTooLargeError:
            return error_response(
                "Тело запроса слишком большое.",
                413,
                ok=False,
                code="payload_too_large",
            )
        selected = _action_name(body or {}, "name")
        disconnect_affected = (body or {}).get("disconnect_affected") is True
        group = str(group_name or "").strip()
        if not selected or not group or len(group) > MAX_ACTION_NAME_CHARS:
            return error_response(
                "Некорректная группа или узел Mihomo.",
                400,
                ok=False,
                code="invalid_proxy_selection",
            )

        lease, rejected_response = _acquire_action("proxy-select")
        if rejected_response:
            return rejected_response

        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        try:
            before = client.request_json("proxies")
            before_payload = build_mihomo_clash_proxy_groups_dto(before.payload)
            candidate_group = _proxy_group_from_dto(before_payload, group)
            candidate_names = {
                item.get("name")
                for item in (candidate_group or {}).get("nodes", [])
                if isinstance(item, Mapping)
            }
            if (
                not candidate_group
                or selected not in candidate_names
            ):
                _audit_action(
                    "proxy-select",
                    False,
                    group=group,
                    error_code="selection_not_available",
                )
                return error_response(
                    "Группа или узел больше не доступны для выбора.",
                    409,
                    ok=False,
                    code="proxy_selection_not_available",
                )
            candidate_type = str(candidate_group.get("type") or "").lower()
            if "expected_now" in body or "expected_path" in body:
                if (
                    candidate_type not in {"selector", "select"}
                    or body.get("expected_now") != candidate_group.get("now")
                    or not _selector_path_matches(before.payload, group, selected, body.get("expected_path"))
                ):
                    _audit_action("proxy-select", False, group=group, error_code="proxy_selection_changed")
                    return error_response(
                        "Группа или цепочка изменились. Проверьте набор повторно.",
                        409, ok=False, code="proxy_selection_changed",
                    )
            if candidate_group.get("selection_locked") or candidate_type in {"loadbalance", "load-balance"}:
                _audit_action(
                    "proxy-select",
                    False,
                    group=group,
                    error_code="selection_locked",
                )
                return error_response(
                    "LoadBalance управляется автоматически и не поддерживает ручной выбор.",
                    409,
                    ok=False,
                    code="proxy_selection_locked",
                )
            if not candidate_group.get("selectable"):
                _audit_action(
                    "proxy-select",
                    False,
                    group=group,
                    error_code="selection_not_available",
                )
                return error_response(
                    "Группа не поддерживает ручной выбор.",
                    409,
                    ok=False,
                    code="proxy_selection_not_available",
                )
            if candidate_type in AUTOMATIC_GROUP_TYPES:
                selected_node = next(
                    (
                        item
                        for item in candidate_group.get("nodes", [])
                        if isinstance(item, Mapping) and item.get("name") == selected
                    ),
                    None,
                )
                history = (selected_node or {}).get("delay_history")
                latest = history[-1] if isinstance(history, list) and history else {}
                if isinstance(latest, Mapping) and latest.get("delay_ms") == 0:
                    _audit_action(
                        "proxy-select",
                        False,
                        group=group,
                        error_code="selection_timed_out",
                    )
                    return error_response(
                        "Нельзя зафиксировать таймаутный узел в автоматической группе.",
                        409,
                        ok=False,
                        code="proxy_selection_timed_out",
                    )
            affected_ids: list[str] = []
            affected_truncated = False
            if disconnect_affected:
                connections = client.request_json("connections_snapshot")
                affected_ids, affected_truncated = _affected_connection_ids(connections.payload, group)
            client.select_proxy(group, selected)
            refreshed = client.request_json("proxies")
            refreshed_providers = client.request_json("providers_proxies")
            disconnected, disconnect_failed = _disconnect_captured_connections(client, affected_ids)
        except MihomoClashClientError as exc:
            _audit_action("proxy-select", False, group=group, error_code=exc.code)
            return _safe_client_error(exc)
        except Exception:
            _audit_action("proxy-select", False, group=group, error_code="internal_error")
            return error_response(
                "Не удалось переключить группу Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_proxy_select_failed",
            )
        finally:
            lease.release()

        groups_payload = build_mihomo_clash_proxy_groups_dto(
            refreshed.payload,
            refreshed_providers.payload,
            _cached_yaml_transport_index(discovery_factory(mihomo_config_file, root)),
        )
        current = _proxy_group_from_dto(groups_payload, group)
        _invalidate_snapshots("groups", "providers")
        _audit_action("proxy-select", True, group=group)
        return jsonify(
            {
                "ok": True,
                "schema_version": 1,
                "group": current,
                "reconciled": bool(current and current.get("now") == selected),
                "connections": {
                    "requested": disconnect_affected,
                    "matched": len(affected_ids),
                    "disconnected": disconnected,
                    "failed": disconnect_failed,
                    "truncated": affected_truncated,
                },
            }
        ), 200

    @bp.delete("/api/mihomo/clash/proxy-groups/<path:group_name>/fixed")
    def api_mihomo_clash_proxy_unfix(group_name: str):
        try:
            body = _read_action_body() or {}
        except PayloadTooLargeError:
            return error_response("Тело запроса слишком большое.", 413, ok=False, code="payload_too_large")
        group = str(group_name or "").strip()
        disconnect_affected = body.get("disconnect_affected") is True
        if not group or len(group) > MAX_ACTION_NAME_CHARS or any(ord(char) < 32 for char in group):
            return error_response("Некорректная группа Mihomo.", 400, ok=False, code="invalid_proxy_group")

        lease, rejected_response = _acquire_action("proxy-unfix")
        if rejected_response:
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        try:
            version = client.request_json("version")
            if not _supports_proxy_unfix(version.payload):
                return error_response(
                    "Установленная версия Mihomo не поддерживает возврат автоматического выбора.",
                    409,
                    ok=False,
                    code="proxy_unfix_not_supported",
                )
            before = client.request_json("proxies")
            groups_before = build_mihomo_clash_proxy_groups_dto(before.payload).get("groups", [])
            candidate = next((item for item in groups_before if item.get("name") == group), None)
            if (
                not candidate
                or str(candidate.get("type") or "").lower() not in AUTOMATIC_GROUP_TYPES
                or not candidate.get("fixed")
            ):
                return error_response(
                    "Группа больше не зафиксирована или не поддерживает автоматический выбор.",
                    409,
                    ok=False,
                    code="proxy_unfix_not_available",
                )
            affected_ids: list[str] = []
            affected_truncated = False
            if disconnect_affected:
                connections = client.request_json("connections_snapshot")
                affected_ids, affected_truncated = _affected_connection_ids(connections.payload, group)
            client.unfix_proxy(group)
            refreshed = client.request_json("proxies")
            refreshed_providers = client.request_json("providers_proxies")
            disconnected, disconnect_failed = _disconnect_captured_connections(client, affected_ids)
        except MihomoClashClientError as exc:
            _audit_action("proxy-unfix", False, group=group, error_code=exc.code)
            return _safe_client_error(exc)
        except Exception:
            _audit_action("proxy-unfix", False, group=group, error_code="internal_error")
            return error_response(
                "Не удалось вернуть автоматический выбор Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_proxy_unfix_failed",
            )
        finally:
            lease.release()

        groups_after = build_mihomo_clash_proxy_groups_dto(
            refreshed.payload,
            refreshed_providers.payload,
            _cached_yaml_transport_index(discovery_factory(mihomo_config_file, root)),
        ).get("groups", [])
        current = next((item for item in groups_after if item.get("name") == group), None)
        _invalidate_snapshots("groups", "providers")
        _audit_action("proxy-unfix", True, group=group)
        return jsonify({
            "ok": True,
            "schema_version": 1,
            "group": current,
            "reconciled": bool(current and not current.get("fixed")),
            "connections": {
                "requested": disconnect_affected,
                "matched": len(affected_ids),
                "disconnected": disconnected,
                "failed": disconnect_failed,
                "truncated": affected_truncated,
            },
        }), 200

    @bp.post("/api/mihomo/clash/delay")
    def api_mihomo_clash_delay():
        try:
            body = _read_action_body()
        except PayloadTooLargeError:
            return error_response(
                "Тело запроса слишком большое.",
                413,
                ok=False,
                code="payload_too_large",
            )
        body = body or {}
        scope = body.get("scope") if isinstance(body.get("scope"), str) else ""
        name = _action_name(body, "name")
        preset = body.get("preset", "auto")
        provider = _action_name(body, "provider") if scope == "provider-proxy" else None
        if (
            not name
            or scope not in {"proxy", "group", "provider-proxy"}
            or not isinstance(preset, str)
            or preset not in {*MIHOMO_CLASH_DELAY_PRESETS, "all"}
            or (scope == "provider-proxy" and not provider)
        ):
            return error_response(
                "Некорректные параметры проверки задержки.",
                400,
                ok=False,
                code="invalid_delay_request",
            )

        # A caller-supplied timeout only narrows or widens the probe window;
        # the target URL still comes from the backend preset allow-list.
        timeout_ms = _delay_timeout_ms(body, preset)

        lease, rejected_response = _acquire_action("delay")
        if rejected_response:
            return rejected_response

        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        effective_preset = preset
        fallback_used = False
        attempted_presets: list[str] = []
        merged_results: dict[str, int] = {}
        # Preserve the compact legacy result while exposing only attempted
        # targets. Group probes can return different sets of names per URL.
        probes: dict[str, dict[str, int] | str] = {}
        result_truncated = False
        last_retryable_error: MihomoClashClientError | None = None

        def _request_delay(delay_preset: str):
            if scope == "provider-proxy":
                return client.request_provider_proxy_delay(
                    provider,
                    name,
                    preset=delay_preset,
                    timeout_ms=timeout_ms,
                )
            return client.request_delay(
                scope,
                name,
                preset=delay_preset,
                timeout_ms=timeout_ms,
            )

        if preset == "auto":
            probe_presets = MIHOMO_CLASH_AUTO_DELAY_PRESETS
        elif preset == "all":
            probe_presets = MIHOMO_CLASH_ALL_DELAY_PRESETS
        else:
            probe_presets = (preset,)

        try:
            for delay_preset in probe_presets:
                attempted_presets.append(delay_preset)
                target = "google" if delay_preset == "auto" else delay_preset
                try:
                    result = _request_delay(delay_preset)
                except MihomoClashClientError as probe_error:
                    retryable = (
                        probe_error.code in {"upstream_timeout", "upstream_unreachable"}
                        or (
                            probe_error.code == "upstream_http_error"
                            and probe_error.retryable
                        )
                    )
                    if not retryable:
                        raise
                    probes[target] = "timeout" if probe_error.code == "upstream_timeout" else "error"
                    last_retryable_error = probe_error
                    continue

                probe_payload = build_mihomo_clash_delay_dto(
                    result.payload,
                    scope=scope,
                    name=name,
                    preset=preset,
                )
                result_truncated = result_truncated or bool(probe_payload["truncated"])
                if len(probe_presets) > 1:
                    probes[target] = {row["name"]: row["delay_ms"] for row in probe_payload["results"]}
                for item in probe_payload["results"]:
                    result_name = item["name"]
                    delay_ms = item["delay_ms"]
                    previous = merged_results.get(result_name)
                    if previous is None or (previous == 0 and delay_ms > 0):
                        merged_results[result_name] = delay_ms
                    elif preset == "all" and delay_ms > 0 and previous > 0:
                        merged_results[result_name] = min(previous, delay_ms)

                if preset == "auto" and merged_results and all(
                    delay_ms > 0 for delay_ms in merged_results.values()
                ):
                    effective_preset = delay_preset
                    break

            if not merged_results and last_retryable_error is not None:
                raise last_retryable_error
        except MihomoClashClientError as exc:
            _audit_action(
                "delay",
                False,
                scope=scope,
                preset=preset,
                timeout_ms=timeout_ms,
                error_code=exc.code,
            )
            if exc is last_retryable_error and not merged_results:
                # All attempted probes failed. Keep the upstream status and
                # public error contract, and report only attempted targets.
                return error_response(
                    "Mihomo API не выполнил запрос.", exc.status, ok=False,
                    probes=probes, **exc.public_dict(),
                )
            return _safe_client_error(exc)
        except Exception:
            _audit_action(
                "delay",
                False,
                scope=scope,
                preset=preset,
                timeout_ms=timeout_ms,
                error_code="internal_error",
            )
            return error_response(
                "Не удалось проверить задержку Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_delay_failed",
            )
        finally:
            lease.release()
        fallback_used = preset == "auto" and len(attempted_presets) > 1
        if preset == "all":
            effective_preset = "all"
        payload = {
            "schema_version": 1,
            "scope": scope,
            "name": name,
            "preset": preset,
            "results": [
                {"name": result_name, "delay_ms": delay_ms}
                for result_name, delay_ms in merged_results.items()
            ],
            "truncated": result_truncated,
        }
        if not payload["results"]:
            _audit_action(
                "delay",
                False,
                scope=scope,
                preset=preset,
                timeout_ms=timeout_ms,
                error_code="upstream_delay_invalid",
            )
            return error_response(
                "Mihomo вернул некорректный результат задержки.",
                502,
                ok=False,
                code="upstream_delay_invalid",
            )
        payload["ok"] = True
        payload["effective_preset"] = effective_preset
        payload["fallback_used"] = fallback_used
        payload["effective_timeout_ms"] = timeout_ms
        if probes:
            payload["probes"] = probes
        _audit_action(
            "delay",
            True,
            scope=scope,
            preset=effective_preset,
            timeout_ms=timeout_ms,
        )
        return jsonify(payload), 200

    @bp.get("/api/mihomo/clash/connections")
    def api_mihomo_clash_connections():
        lease, rejected_response = _acquire_action("connections-snapshot")
        if rejected_response:
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        try:
            snapshot = client.request_json("connections_snapshot")
            # A failed optional memory sample must not discard confirmed connections.
            try:
                memory = client.request_memory()
                memory_inuse = memory.payload.get("inuse") if isinstance(memory.payload, dict) else 0
            except MihomoClashClientError:
                memory_inuse = 0
        except MihomoClashClientError as exc:
            return _safe_client_error(exc)
        except Exception:
            return error_response(
                "Не удалось получить соединения Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_connections_failed",
            )
        finally:
            lease.release()
        payload = build_mihomo_clash_connections_dto(
            snapshot.payload,
            device_map=device_map_factory(),
            memory=memory_inuse,
        )
        payload["ok"] = True
        payload["capabilities"] = _capabilities(
            status=True,
            connections_snapshot=True,
            connections_stream=_ws_runtime_available(),
            connection_disconnect=True,
        )
        payload["fallback"] = {"transport": "http-snapshot", "poll_interval_ms": 2000}
        payload["telemetry"] = {
            "elapsed_ms": snapshot.elapsed_ms,
            "size_bytes": snapshot.size_bytes,
        }
        envelope = build_mihomo_clash_snapshot_envelope(
            payload,
            stream_type="mihomo-clash-connections",
            sequence=1,
            state="live",
        )
        # The v1 envelope intentionally keeps legacy top-level fields. A
        # routing explanation is a comparatively large optional object and
        # duplicating it for every row can break the existing 512 KiB response
        # budget on a 250-row snapshot. Preserve the evidence for normal small
        # snapshots (so old clients can inspect it), and compact only when the
        # encoded response would exceed the established budget; the complete
        # evidence always remains in the versioned ``payload``.
        if len(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) >= 512 * 1024:
            legacy_rows = []
            for row in payload.get("connections", []):
                if isinstance(row, Mapping):
                    compact = dict(row)
                    compact.pop("routing_explanation", None)
                    legacy_rows.append(compact)
            envelope["connections"] = legacy_rows
        return jsonify(envelope), 200

    @bp.post("/api/mihomo/clash/connections/disconnect-matched")
    def api_mihomo_clash_disconnect_matched():
        """Close only the explicitly confirmed IDs present in a fresh snapshot."""
        try:
            body = _read_action_body() or {}
        except PayloadTooLargeError:
            return error_response(
                "Тело запроса слишком большое.", 413, ok=False, code="payload_too_large",
            )
        ids = body.get("ids")
        if (
            body.get("confirm") is not True
            or not isinstance(ids, list)
            or not 1 <= len(ids) <= MAX_AFFECTED_DISCONNECTS
            or any(
                not isinstance(item, str)
                or not item
                or item != item.strip()
                or len(item) > 160
                or any(ord(char) < 32 or ord(char) == 127 for char in item)
                for item in ids
            )
            or len(set(ids)) != len(ids)
        ):
            return error_response(
                "Подтвердите список уникальных идентификаторов соединений.",
                400, ok=False, code="invalid_connection_ids",
            )

        lease, rejected_response = _acquire_action("connections-disconnect-matched")
        if rejected_response:
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        disconnected = failed = missing = 0
        try:
            snapshot = client.request_json("connections_snapshot").payload
            if not isinstance(snapshot, Mapping) or not isinstance(snapshot.get("connections"), list):
                raise MihomoClashClientError(
                    "upstream_response_invalid", "Mihomo returned an invalid connections snapshot.",
                )
            # Inspect the original snapshot, including records beyond the UI
            # display limit. Never derive new IDs from the current snapshot.
            active_ids = {
                row["id"] for row in snapshot["connections"]
                if isinstance(row, Mapping) and isinstance(row.get("id"), str)
            }
            present = [connection for connection in ids if connection in active_ids]
            missing = len(ids) - len(present)
            disconnected, failed = _disconnect_captured_connections(client, present)
        except MihomoClashClientError as exc:
            _audit_action("connections-disconnect-matched", False, error_code=exc.code)
            return _safe_client_error(exc)
        except Exception:
            _audit_action("connections-disconnect-matched", False, error_code="internal_error")
            return error_response(
                "Не удалось проверить соединения Mihomo.", 500, ok=False,
                code="mihomo_clash_disconnect_failed",
            )
        finally:
            lease.release()
        _audit_action(
            "connections-disconnect-matched", failed == 0,
            **({"error_code": "connection_disconnect_partial"} if failed else {}),
        )
        return jsonify({
            "ok": True, "schema_version": 1, "disconnected": disconnected,
            "failed": failed, "missing": missing,
        }), 200

    @bp.delete("/api/mihomo/clash/connections/<path:connection_id>")
    def api_mihomo_clash_disconnect_connection(connection_id: str):
        connection = str(connection_id or "").strip()
        if not connection or len(connection) > MAX_ACTION_NAME_CHARS:
            return error_response(
                "Некорректный идентификатор соединения Mihomo.",
                400,
                ok=False,
                code="invalid_connection_id",
            )

        lease, rejected_response = _acquire_action("connection-disconnect")
        if rejected_response:
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        try:
            snapshot = client.request_json("connections_snapshot")
            current = build_mihomo_clash_connections_dto(snapshot.payload)
            ids = {row.get("id") for row in current.get("connections", [])}
            if connection not in ids:
                _audit_action(
                    "connection-disconnect",
                    False,
                    error_code="connection_not_found",
                )
                return error_response(
                    "Соединение уже завершено или больше недоступно.",
                    409,
                    ok=False,
                    code="connection_not_found",
                )
            client.disconnect_connection(connection)
        except MihomoClashClientError as exc:
            _audit_action("connection-disconnect", False, error_code=exc.code)
            return _safe_client_error(exc)
        except Exception:
            _audit_action("connection-disconnect", False, error_code="internal_error")
            return error_response(
                "Не удалось завершить соединение Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_disconnect_failed",
            )
        finally:
            lease.release()

        _audit_action("connection-disconnect", True)
        return jsonify({"ok": True, "schema_version": 1, "disconnected": True}), 200

    @bp.delete("/api/mihomo/clash/connections/smart/<path:connection_id>")
    def api_mihomo_clash_smart_block_connection(connection_id: str):
        connection = str(connection_id or "").strip()
        if not connection or len(connection) > MAX_ACTION_NAME_CHARS:
            return error_response(
                "Некорректный идентификатор соединения Mihomo.",
                400,
                ok=False,
                code="invalid_connection_id",
            )
        lease, rejected_response = _acquire_action("connection-smart-block")
        if rejected_response:
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        try:
            snapshot = client.request_json("connections_snapshot")
            current = build_mihomo_clash_connections_dto(snapshot.payload)
            row = next(
                (item for item in current.get("connections", []) if item.get("id") == connection),
                None,
            )
            if not row:
                _audit_action(
                    "connection-smart-block",
                    False,
                    error_code="connection_not_found",
                )
                return error_response(
                    "Соединение уже завершено или больше недоступно.",
                    409,
                    ok=False,
                    code="connection_not_found",
                )
            if row.get("metadata", {}).get("smart_block") != "normal":
                _audit_action(
                    "connection-smart-block",
                    False,
                    error_code="smart_block_not_available",
                )
                return error_response(
                    "Smart-блокировка для этого соединения недоступна.",
                    409,
                    ok=False,
                    code="smart_block_not_available",
                )
            client.block_smart_connection(connection)
        except MihomoClashClientError as exc:
            _audit_action("connection-smart-block", False, error_code=exc.code)
            return _safe_client_error(exc)
        except Exception:
            _audit_action("connection-smart-block", False, error_code="internal_error")
            return error_response(
                "Не удалось применить Smart-блокировку.",
                502,
                ok=False,
                code="mihomo_clash_smart_block_failed",
                retryable=True,
            )
        finally:
            lease.release()
        _audit_action("connection-smart-block", True)
        return jsonify({"ok": True, "schema_version": 1, "blocked": True}), 200

    @bp.delete("/api/mihomo/clash/connections")
    def api_mihomo_clash_disconnect_all():
        try:
            body = _read_action_body()
        except PayloadTooLargeError:
            return error_response(
                "Тело запроса слишком большое.",
                413,
                ok=False,
                code="payload_too_large",
            )
        expected_count = (body or {}).get("count")
        if (
            (body or {}).get("confirm") is not True
            or isinstance(expected_count, bool)
            or not isinstance(expected_count, int)
            or expected_count < 0
            or expected_count > 1_000_000
        ):
            return error_response(
                "Для завершения всех соединений требуется явное подтверждение и их количество.",
                400,
                ok=False,
                code="disconnect_all_confirmation_required",
            )

        lease, rejected_response = _acquire_action("connections-disconnect-all")
        if rejected_response:
            return rejected_response
        client, unavailable = _client_or_response()
        if unavailable:
            lease.release()
            return unavailable
        try:
            snapshot = client.request_json("connections_snapshot")
            actual_count = build_mihomo_clash_connections_dto(snapshot.payload)["total_connections"]
            if actual_count != expected_count:
                _audit_action(
                    "connections-disconnect-all",
                    False,
                    error_code="connection_count_changed",
                )
                return error_response(
                    "Количество соединений изменилось. Обновите список и подтвердите действие снова.",
                    409,
                    ok=False,
                    code="connection_count_changed",
                    current_count=actual_count,
                )
            client.disconnect_all_connections()
        except MihomoClashClientError as exc:
            _audit_action("connections-disconnect-all", False, error_code=exc.code)
            return _safe_client_error(exc)
        except Exception:
            _audit_action("connections-disconnect-all", False, error_code="internal_error")
            return error_response(
                "Не удалось завершить все соединения Mihomo.",
                500,
                ok=False,
                code="mihomo_clash_disconnect_all_failed",
            )
        finally:
            lease.release()

        _audit_action("connections-disconnect-all", True)
        return jsonify(
            {
                "ok": True,
                "schema_version": 1,
                "disconnected": True,
                "count": actual_count,
            }
        ), 200

    return bp


__all__ = ["create_mihomo_clash_blueprint"]
