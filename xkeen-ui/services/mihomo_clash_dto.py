"""Versioned, allow-list based DTO normalizers for the Mihomo Clash API.

Raw Mihomo responses must not become the public Xkeen UI contract.  These
helpers keep only the fields needed by the operator workspace and tolerate
optional fields across Mihomo versions.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from services.mihomo_clash_target import MihomoClashDiscovery
from services.xray_device_names import normalize_ip


MIHOMO_CLASH_SCHEMA_VERSION = 1
MAX_GROUPS = 256
MAX_GROUP_NODES = 1024
MAX_CONNECTION_ROWS = 250
MAX_DELAY_RESULTS = 1024
MAX_DELAY_HISTORY = 10
MAX_RULES = 4096
MAX_RULE_EXTRA_FIELDS = 16
MAX_PROVIDERS = 512
MAX_SMART_GROUPS = 256
MAX_SMART_NODES = 1024
MAX_LOG_FIELDS = 32
MAX_LOG_DEVICES = 8
MIHOMO_CLASH_CAPABILITY_KEYS = (
    "status",
    "runtime_mode_switch",
    "proxy_groups",
    "proxy_select",
    "proxy_unfix",
    "proxy_delay",
    "connections_snapshot",
    "connections_stream",
    "connection_disconnect",
    "rules",
    "providers",
    "provider_update",
    "provider_healthcheck",
    "logs",
    "logs_stream",
    # Stage 0 capability/contract baseline.  Keep the existing keys above
    # unchanged; these optional surfaces are tri-state until runtime readiness
    # is known and are never treated as enabled by the frontend unless true.
    "traffic",
    "telemetry_stream",
    "dns_query",
    "dns_flush",
    "fake_ip_flush",
    "cache_etag",
    "rule_counters",
    "rules_disable",
)

_SENSITIVE_LOG_KEY = re.compile(
    r"(?:authorization|cookie|password|passwd|secret|token|credential|api[-_]?key)",
    re.IGNORECASE,
)
_SENSITIVE_LOG_VALUE = re.compile(
    r"(?i)\b(Bearer\s+)[^\s,;]+|\b(secret|token|password|authorization|cookie)\s*([=:])\s*[^\s,;]+"
)
_LOG_IPV4_CANDIDATE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?")
_LOG_BRACKETED_IPV6_CANDIDATE = re.compile(r"\[[0-9a-fA-F:%]+\](?::\d{1,5})?")
_LOG_BARE_IPV6_CANDIDATE = re.compile(r"(?<![\w:])[0-9a-fA-F]*:[0-9a-fA-F:]+(?:%[\w.-]+)?(?![\w:])")
_LOG_TIME_ONLY = re.compile(
    r"^(?P<hour>\d{2}):(?P<minute>\d{2})"
    r"(?::(?P<second>\d{2})(?P<fraction>\.\d+)?)?$"
)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any, limit: int = 512) -> str:
    if value is None:
        return ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    text = str(value).replace("\x00", "").strip()
    return text[: max(0, int(limit))]


def _adjust_log_timestamp(value: str, offset_hours: int) -> str:
    """Render a Mihomo RFC3339 timestamp in the panel's configured timezone.

    Mihomo's structured log API emits timestamps in UTC (usually with a
    trailing ``Z``).  The legacy Xray log pipeline already applies
    ``XKEEN_XRAY_LOG_TZ_OFFSET``; the Clash/Mihomo pipeline must apply the
    same setting before the DTO reaches the browser.
    """

    if not value or not offset_hours:
        return value
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        # Some Mihomo releases emit the structured log timestamp as
        # ``HH:MM:SS`` without a timezone marker. It is still UTC, so the
        # RFC3339-only path would leave the panel behind the configured offset.
        match = _LOG_TIME_ONLY.fullmatch(value)
        if not match:
            return value
        try:
            fraction_text = match.group("fraction") or ""
            microsecond = int((fraction_text[1:] + "000000")[:6]) if fraction_text else 0
            base = datetime.datetime(
                2000,
                1,
                1,
                int(match.group("hour")),
                int(match.group("minute")),
                int(match.group("second") or 0),
                microsecond,
            )
        except (TypeError, ValueError):
            return value
        shifted = base + datetime.timedelta(hours=int(offset_hours))
        if match.group("second") is None:
            return shifted.strftime("%H:%M")
        fraction = match.group("fraction") or ""
        if fraction:
            fraction = f".{shifted.microsecond:06d}"[: len(fraction)]
        return shifted.strftime("%H:%M:%S") + fraction
    if parsed.tzinfo is None:
        return value

    shifted = parsed + datetime.timedelta(hours=int(offset_hours))
    rendered = shifted.isoformat()
    if value.endswith("Z"):
        rendered = rendered.replace("+00:00", "Z")
    return rendered


def _optional_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _nonnegative_int(value: Any, default: int = 0) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)
    return max(0, number)


def _optional_nonnegative_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0, number)


def _group_icon_url(value: Any) -> str:
    """Keep only a bounded HTTPS icon URL supplied by a proxy group.

    Mihomo returns the configured ``icon`` field verbatim through ``/proxies``.
    It is rendered by the browser, so do not turn arbitrary config strings into
    an external request (or an executable ``data:``/``javascript:`` URL).
    """

    url = _text(value, 2048)
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return ""
    return url


def _mapping_value_casefold(mapping: Mapping[str, Any], *keys: str) -> Any:
    """Read one allow-listed key while tolerating Mihomo's casing changes."""

    wanted = {str(key).casefold() for key in keys}
    for key, value in mapping.items():
        if str(key).casefold() in wanted:
            return value
    return None


def provider_subscription_dto(raw: Mapping[str, Any]) -> dict[str, int] | None:
    """Normalize quota metadata without forwarding provider source details."""

    info = _mapping(_mapping_value_casefold(raw, "subscriptionInfo", "subscription-info", "subscription_info"))
    if not info:
        return None

    explicit_used = _optional_nonnegative_int(
        _mapping_value_casefold(info, "used")
    )
    upload = _optional_nonnegative_int(_mapping_value_casefold(info, "upload"))
    download = _optional_nonnegative_int(_mapping_value_casefold(info, "download"))
    total = _optional_nonnegative_int(_mapping_value_casefold(info, "total"))
    expires_at = _optional_nonnegative_int(
        _mapping_value_casefold(info, "expire", "expires", "expires_at")
    )
    if all(value is None for value in (explicit_used, upload, download, total, expires_at)):
        return None

    # Mihomo normally returns Unix seconds. Tolerate millisecond timestamps
    # from compatible cores while keeping one numeric browser contract.
    normalized_expiry = expires_at or 0
    if normalized_expiry >= 100_000_000_000:
        normalized_expiry //= 1000
    used = explicit_used if explicit_used is not None else (upload or 0) + (download or 0)
    return {
        "used": used,
        **({"usage_known": False} if explicit_used is None and upload is None and download is None else {}),
        "total": total or 0,
        "expires_at": normalized_expiry,
    }


def _string_list(value: Any, *, limit: int = 256, item_limit: int = 256) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    result: list[str] = []
    for item in value[: max(0, int(limit))]:
        text = _text(item, item_limit)
        if text:
            result.append(text)
    return result


def build_mihomo_clash_smart_weights_dto(payload: Any) -> dict[str, Any]:
    """Normalize optional fork-specific Smart weights for the browser."""

    source = _mapping(payload).get("weights")
    if not isinstance(source, Mapping):
        return {"schema_version": MIHOMO_CLASH_SCHEMA_VERSION, "weights": {}, "truncated": False}
    weights: dict[str, list[dict[str, Any]]] = {}
    truncated = False
    for raw_group, raw_items in list(source.items())[: MAX_SMART_GROUPS + 1]:
        group = _text(raw_group, 256)
        if not group:
            continue
        if len(weights) >= MAX_SMART_GROUPS:
            truncated = True
            break
        if not isinstance(raw_items, Sequence) or isinstance(raw_items, (str, bytes, bytearray)):
            continue
        rows: list[dict[str, Any]] = []
        for raw_item in list(raw_items)[: MAX_SMART_NODES + 1]:
            item = _mapping(raw_item)
            name = _text(item.get("Name") or item.get("name"), 256)
            if not name:
                continue
            if len(rows) >= MAX_SMART_NODES:
                truncated = True
                break
            weight = item.get("Weight", item.get("weight"))
            try:
                numeric_weight = float(weight)
            except (TypeError, ValueError, OverflowError):
                numeric_weight = 0.0
            if numeric_weight != numeric_weight or numeric_weight in (float("inf"), float("-inf")):
                numeric_weight = 0.0
            rows.append({
                "name": name,
                "rank": _text(item.get("Rank") or item.get("rank"), 64),
                "weight": round(max(0.0, numeric_weight), 3),
                "order": len(rows),
            })
        if rows:
            weights[group] = rows
    return {
        "schema_version": MIHOMO_CLASH_SCHEMA_VERSION,
        "weights": weights,
        "truncated": truncated,
    }


def _delay_history(proxy: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return a small, display-safe tail of Mihomo's latency history.

    Mihomo keeps timestamped health-check results on each proxy.  The panel only
    needs the recent tail for its hover card, so do not forward the unbounded raw
    array or any unknown fields an API-compatible core may add to its entries.
    """

    history = proxy.get("history")
    if not isinstance(history, Sequence) or isinstance(history, (str, bytes, bytearray)):
        return []
    result: list[dict[str, Any]] = []
    for entry in reversed(history):
        item = _mapping(entry)
        if "delay" not in item:
            continue
        try:
            delay = int(item.get("delay"))
        except (TypeError, ValueError, OverflowError):
            continue
        normalized: dict[str, Any] = {"delay_ms": max(0, delay)}
        measured_at = _text(item.get("time"), 96)
        if measured_at:
            normalized["measured_at"] = measured_at
        result.append(normalized)
        if len(result) >= MAX_DELAY_HISTORY:
            break
    result.reverse()
    return result


def build_mihomo_clash_status_dto(
    discovery: MihomoClashDiscovery,
    *,
    version_payload: Any = None,
    config_payload: Any = None,
    capabilities: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the safe status DTO; config secrets and unknown fields are dropped."""

    version = _mapping(version_payload)
    config = _mapping(config_payload)
    tun = _mapping(config.get("tun"))
    capability_values = _mapping(capabilities)
    result = {
        "schema_version": MIHOMO_CLASH_SCHEMA_VERSION,
        "api": discovery.public_dict(),
        "core": {
            "version": _text(version.get("version"), 96),
            "meta": _optional_bool(version.get("meta")),
        },
        "runtime": {
            "mode": _text(config.get("mode"), 32).lower(),
            "log_level": _text(config.get("log-level"), 32).lower(),
            "allow_lan": _optional_bool(config.get("allow-lan")),
            "ipv6": _optional_bool(config.get("ipv6")),
            "tun_enabled": _optional_bool(tun.get("enable")),
        },
        "capabilities": {
            key: _optional_bool(capability_values.get(key))
            for key in MIHOMO_CLASH_CAPABILITY_KEYS
        },
    }
    # Detailed matrix information is optional and server-generated.  Preserve
    # only bounded scalar fields so a future probe cannot accidentally expose
    # controller paths, secrets, or arbitrary upstream payloads.
    details = capability_values.get("capability_details")
    if isinstance(details, Mapping):
        safe_details: dict[str, dict[str, Any]] = {}
        for raw_name, raw_item in list(details.items())[:32]:
            if str(raw_name) not in MIHOMO_CLASH_CAPABILITY_KEYS or not isinstance(raw_item, Mapping):
                continue
            item: dict[str, Any] = {}
            for key in (
                "endpoint",
                "method",
                "min_version",
                "version",
                "reason",
            ):
                value = raw_item.get(key)
                if value is None or isinstance(value, (str, int, bool)):
                    item[key] = value
            for key in ("static_supported", "runtime_ready", "enabled", "mutating", "actionable"):
                value = raw_item.get(key)
                if value is None or isinstance(value, bool):
                    item[key] = value
            safe_details[str(raw_name)] = item
        result["capability_details"] = safe_details
    return result


def build_mihomo_clash_snapshot_envelope(
    payload: Mapping[str, Any] | None,
    *,
    stream_type: str = "mihomo-clash-snapshot",
    sequence: int = 1,
    state: str = "live",
    error: Mapping[str, Any] | None = None,
    stale_since: int | None = None,
    source_age_ms: int | None = None,
) -> dict[str, Any]:
    """Build the common v1 snapshot envelope while retaining legacy fields.

    Existing HTTP consumers read DTO keys directly.  The envelope therefore
    contains a bounded ``payload`` copy *and* exposes those same keys at the
    top level for backwards compatibility with schema version 1 clients.
    """

    safe_payload = dict(payload) if isinstance(payload, Mapping) else {}
    envelope: dict[str, Any] = {
        "type": str(stream_type or "mihomo-clash-snapshot")[:64],
        "schema_version": MIHOMO_CLASH_SCHEMA_VERSION,
        "sequence": max(0, int(sequence)),
        "received_at_ms": __import__("time").time_ns() // 1_000_000,
        "state": str(state or "live")[:24],
        "payload": safe_payload,
    }
    if stale_since is not None:
        try:
            envelope["stale_since"] = max(0, int(stale_since))
        except (TypeError, ValueError, OverflowError):
            pass
    if source_age_ms is not None:
        try:
            envelope["source_age_ms"] = max(0, int(source_age_ms))
        except (TypeError, ValueError, OverflowError):
            pass
    if isinstance(error, Mapping):
        safe_error = {
            str(key)[:32]: value
            for key, value in list(error.items())[:8]
            if isinstance(value, (str, int, bool)) or value is None
        }
        if safe_error:
            envelope["error"] = safe_error
    # Legacy fields win over no envelope fields, but never overwrite the
    # sequence/state metadata above if a DTO happens to contain those names.
    for key, value in safe_payload.items():
        if key not in envelope:
            envelope[key] = value
    return envelope


def build_mihomo_clash_telemetry_envelope(
    payload: Mapping[str, Any] | None,
    *,
    sequence: int = 1,
    state: str = "live",
    error: Mapping[str, Any] | None = None,
    stale_since: int | None = None,
    source_age_ms: int | None = None,
    received_at_ms: int | None = None,
) -> dict[str, Any]:
    """Build the bounded v1 envelope used by the shared telemetry stream."""

    source = payload if isinstance(payload, Mapping) else {}
    safe_payload: dict[str, Any] = {"schema_version": MIHOMO_CLASH_SCHEMA_VERSION}
    for key in ("traffic", "connections", "memory", "rates", "sources"):
        value = source.get(key)
        if isinstance(value, Mapping):
            safe_payload[key] = dict(value)
    envelope = build_mihomo_clash_snapshot_envelope(
        safe_payload,
        stream_type="mihomo-clash-telemetry",
        sequence=sequence,
        state=state,
        error=error,
        stale_since=stale_since,
        source_age_ms=source_age_ms,
    )
    # Fan-out keeps the upstream receipt time; do not replace it with the time
    # at which an individual browser subscriber happened to dequeue the frame.
    if received_at_ms is not None:
        try:
            envelope["received_at_ms"] = max(0, int(received_at_ms))
        except (TypeError, ValueError, OverflowError):
            pass
    return envelope


def _provider_index(
    providers_payload: Any,
) -> tuple[list[dict[str, Any]], dict[str, list[str]], dict[str, Mapping[str, Any]]]:
    providers_raw = _mapping(_mapping(providers_payload).get("providers"))
    summaries: list[dict[str, Any]] = []
    membership: dict[str, list[str]] = {}
    provider_nodes: dict[str, Mapping[str, Any]] = {}

    for raw_name, raw_provider in list(providers_raw.items())[:MAX_GROUPS]:
        provider = _mapping(raw_provider)
        name = _text(provider.get("name") or raw_name, 256)
        if not name:
            continue
        proxies = provider.get("proxies")
        proxy_items = (
            list(proxies[:MAX_GROUP_NODES])
            if isinstance(proxies, Sequence) and not isinstance(proxies, (str, bytes, bytearray))
            else []
        )
        for raw_proxy in proxy_items:
            proxy = _mapping(raw_proxy)
            proxy_name = _text(proxy.get("name"), 256)
            if proxy_name:
                provider_names = membership.setdefault(proxy_name, [])
                if name not in provider_names:
                    provider_names.append(name)
                provider_nodes.setdefault(proxy_name, proxy)
        summaries.append(
            {
                "name": name,
                "type": _text(provider.get("type"), 64),
                "vehicle_type": _text(provider.get("vehicleType"), 64),
                "updated_at": _text(provider.get("updatedAt"), 96),
                "node_count": len(proxy_items),
            }
        )
    return summaries, membership, provider_nodes


def _node_dto(
    name: str,
    raw: Mapping[str, Any],
    provider_hints: Sequence[str] = (),
    proxy_details: Mapping[str, Any] | None = None,
    healthcheck_interval_seconds: int | None = None,
) -> dict[str, Any]:
    explicit_provider = _text(raw.get("provider-name"), 256)
    providers = _string_list(provider_hints, limit=32, item_limit=256)
    if explicit_provider and explicit_provider not in providers:
        providers.insert(0, explicit_provider)
    provider = explicit_provider or (providers[0] if len(providers) == 1 else "")
    details = _mapping(proxy_details)
    # Some Mihomo builds expose these harmless connection fields directly in
    # /proxies or /providers/proxies. Prefer the config-derived copy, but use
    # the runtime value when the provider cache path is unavailable.
    def detail_value(key: str, *raw_keys: str) -> Any:
        value = details.get(key)
        if value not in (None, ""):
            return value
        for raw_key in raw_keys or (key,):
            value = raw.get(raw_key)
            if value not in (None, ""):
                return value
        return None

    alive = _optional_bool(raw.get("alive"))
    availability = "available" if alive is True else ("unavailable" if alive is False else "unknown")
    delay_history = _delay_history(raw)
    return {
        "name": _text(raw.get("name") or name, 256),
        "type": _text(raw.get("type"), 64),
        "alive": alive,
        "availability": availability,
        "udp": _optional_bool(raw.get("udp")),
        "xudp": _optional_bool(raw.get("xudp")),
        "provider": provider,
        "provider_candidates": providers,
        "provider_ambiguous": not explicit_provider and len(providers) > 1,
        "delay_ms": delay_history[-1]["delay_ms"] if delay_history else None,
        "delay_history": delay_history,
        "healthcheck_interval_seconds": _optional_nonnegative_int(healthcheck_interval_seconds),
        "server": _text(detail_value("server"), 256),
        "port": _optional_nonnegative_int(detail_value("port")),
        "network": _text(detail_value("network"), 64),
        "security": _text(detail_value("security", "security", "tls"), 64),
        "sni": _text(detail_value("sni", "sni", "servername", "server-name"), 256),
        "host": _text(detail_value("host"), 256),
        "path": _text(detail_value("path"), 512),
        "flow": _text(detail_value("flow"), 128),
    }


def build_mihomo_clash_proxy_groups_dto(
    proxies_payload: Any,
    providers_payload: Any = None,
    proxy_details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize groups and provider summaries while retaining operator order."""

    proxies = _mapping(_mapping(proxies_payload).get("proxies"))
    providers, membership, provider_nodes = _provider_index(providers_payload)
    global_entry = _mapping(proxies.get("GLOBAL"))
    preferred = _string_list(global_entry.get("all"), limit=MAX_GROUPS + 1)

    def build_group(name: str) -> dict[str, Any]:
        group = _mapping(proxies.get(name))
        candidate_node_names = _string_list(group.get("all"), limit=MAX_GROUP_NODES + 1)
        nodes_truncated = len(candidate_node_names) > MAX_GROUP_NODES
        node_names = candidate_node_names[:MAX_GROUP_NODES]
        nodes: list[dict[str, Any]] = []
        provider_intervals = _mapping(_mapping(proxy_details).get("provider_intervals"))
        for node_name in node_names:
            raw_node = _mapping(proxies.get(node_name)) or provider_nodes.get(node_name, {})
            provider_hints = membership.get(node_name, [])
            explicit_provider = _text(raw_node.get("provider-name"), 256)
            provider_details = _mapping(_mapping(proxy_details).get("providers"))
            detail_keys = [explicit_provider] if explicit_provider else list(provider_hints)
            candidates = [
                _mapping(_mapping(provider_details.get(detail_key)).get(node_name))
                for detail_key in detail_keys
                if detail_key
            ]
            candidates = [candidate for candidate in candidates if candidate]
            # A node can appear in several proxy providers. In that case the
            # old code discarded details completely. Provider templates often
            # repeat the same endpoint, so collapse identical candidates and
            # retain their shared technical data.
            unique_candidates: list[dict[str, Any]] = []
            for candidate in candidates:
                if candidate not in unique_candidates:
                    unique_candidates.append(candidate)
            detail = unique_candidates[0] if len(unique_candidates) == 1 else {}
            if not detail:
                detail = _mapping(_mapping(proxy_details).get("local")).get(node_name, {})
            interval_candidates = [
                _optional_nonnegative_int(provider_intervals.get(provider_name))
                for provider_name in detail_keys
            ]
            interval_candidates = [value for value in interval_candidates if value]
            healthcheck_interval = (
                interval_candidates[0]
                if interval_candidates and len(set(interval_candidates)) == 1
                else None
            )
            nodes.append(_node_dto(
                node_name,
                raw_node,
                provider_hints,
                _mapping(detail),
                healthcheck_interval_seconds=healthcheck_interval,
            ))

        group_type = _text(group.get("type"), 64)
        normalized_group_type = group_type.lower()
        selection_locked = normalized_group_type in {"loadbalance", "load-balance"}
        selectable = normalized_group_type in {
            "selector",
            "select",
            "urltest",
            "fallback",
            "smart",
        }
        return {
            "name": name,
            "type": group_type,
            "now": _text(group.get("now"), 256),
            "fixed": _text(group.get("fixed"), 256),
            "icon": _group_icon_url(group.get("icon")),
            "alive": _optional_bool(group.get("alive")),
            "hidden": bool(group.get("hidden")) if isinstance(group.get("hidden"), bool) else False,
            "selectable": selectable,
            "selection_locked": selection_locked,
            "node_count": len(node_names),
            "nodes_truncated": nodes_truncated,
            "healthcheck_interval_seconds": _optional_nonnegative_int(
                _mapping(_mapping(proxy_details).get("group_intervals")).get(name)
            ),
            "nodes": nodes,
        }

    candidate_names: list[str] = []
    for name in preferred:
        item = _mapping(proxies.get(name))
        if item.get("all") is not None and name not in candidate_names:
            candidate_names.append(name)
    for raw_name, raw_proxy in proxies.items():
        name = _text(raw_name, 256)
        item = _mapping(raw_proxy)
        if name != "GLOBAL" and item.get("all") is not None and name not in candidate_names:
            candidate_names.append(name)
        if len(candidate_names) > MAX_GROUPS:
            break
    groups_truncated = len(candidate_names) > MAX_GROUPS
    group_names = candidate_names[:MAX_GROUPS]

    groups = [build_group(name) for name in group_names[:MAX_GROUPS]]
    global_group = build_group("GLOBAL") if global_entry.get("all") is not None else None

    return {
        "schema_version": MIHOMO_CLASH_SCHEMA_VERSION,
        "groups": groups,
        # GLOBAL is a runtime-mode selector, not a regular policy group. Keep
        # it separate so clients can expose it only while mode=global without
        # changing the long-standing ordering/count contract of ``groups``.
        "global_group": global_group,
        "providers": providers,
        "truncated": groups_truncated,
    }


def build_mihomo_clash_rules_dto(payload: Any) -> dict[str, Any]:
    """Normalize the ordered read-only rule list without exposing raw fields."""

    raw_rules = _mapping(payload).get("rules")
    candidates = (
        list(raw_rules[: MAX_RULES + 1])
        if isinstance(raw_rules, Sequence) and not isinstance(raw_rules, (str, bytes, bytearray))
        else []
    )
    rules: list[dict[str, Any]] = []
    counters_available = False
    for index, raw_rule in enumerate(candidates[:MAX_RULES]):
        rule = _mapping(raw_rule)
        extra = _mapping(rule.get("extra"))
        normalized: dict[str, Any] = {
            "index": _optional_nonnegative_int(rule.get("index"))
            if rule.get("index") is not None
            else index,
            "type": _text(rule.get("type"), 96),
            "payload": _text(rule.get("payload"), 1024),
            "target": _text(rule.get("proxy") or rule.get("target"), 256),
            "disabled": _optional_bool(
                extra.get("disabled")
                if extra.get("disabled") is not None
                else rule.get("disabled")
            ),
            "size": _optional_nonnegative_int(rule.get("size")),
        }

        # Rule counters are optional in Mihomo and are nested in ``extra`` on
        # some releases.  Keep the public names stable and only add fields
        # when the core actually supplied them so old DTO snapshots remain
        # byte-for-byte compatible.  Timestamps are intentionally retained as
        # bounded scalar values: compatible cores use either RFC3339 text or a
        # Unix timestamp.
        counter_specs = (
            ("hitCount", ("hitCount", "hit_count"), False),
            ("hitAt", ("hitAt", "hit_at"), True),
            ("missCount", ("missCount", "miss_count"), False),
            ("missAt", ("missAt", "miss_at"), True),
        )
        for field, aliases, timestamp in counter_specs:
            raw_value = _mapping_value_casefold(extra, *aliases)
            if raw_value is None:
                raw_value = _mapping_value_casefold(rule, *aliases)
            if raw_value is None:
                continue
            value: Any
            if timestamp:
                if isinstance(raw_value, bool):
                    continue
                if isinstance(raw_value, (int, float)):
                    value = max(0, int(raw_value))
                else:
                    value = _text(raw_value, 96)
                    if not value:
                        continue
            else:
                value = _optional_nonnegative_int(raw_value)
                if value is None:
                    continue
            normalized[field] = value
            counters_available = True

        # Preserve a small, redacted subset of future optional ``extra``
        # fields.  This lets newer Mihomo builds add harmless metadata without
        # silently throwing it away while keeping the DTO bounded and free of
        # nested objects, URLs or credentials.
        safe_extra: dict[str, Any] = {}
        raw_extra_items = [*list(extra.items()), *list(rule.items())]
        known_rule_keys = {"index", "type", "payload", "proxy", "target", "disabled", "size", "extra"}
        for raw_key, raw_value in raw_extra_items[:MAX_RULE_EXTRA_FIELDS * 2]:
            key = _text(raw_key, 64)
            if not key or _SENSITIVE_LOG_KEY.search(key) or key.casefold() in known_rule_keys or key.casefold() in {
                "disabled", "hitcount", "hitat", "misscount", "missat",
                "hit_count", "hit_at", "miss_count", "miss_at",
            }:
                continue
            if isinstance(raw_value, bool):
                safe_extra[key] = raw_value
            elif isinstance(raw_value, (int, float)):
                safe_extra[key] = raw_value
            elif isinstance(raw_value, str):
                text_value = _text(raw_value, 256)
                # Unknown rule metadata is not a reason to expose config
                # URLs, filesystem paths or credential-shaped values.
                if (
                    text_value
                    and "://" not in text_value
                    and not text_value.startswith(("/", "\\"))
                    and not _SENSITIVE_LOG_VALUE.search(text_value)
                ):
                    safe_extra[key] = text_value
        if safe_extra:
            normalized["extra"] = safe_extra
        rules.append(normalized)
    return {
        "schema_version": MIHOMO_CLASH_SCHEMA_VERSION,
        "rules": rules,
        "total_rules": len(raw_rules) if isinstance(raw_rules, Sequence) and not isinstance(raw_rules, (str, bytes, bytearray)) else 0,
        "truncated": len(candidates) > MAX_RULES,
        "rule_counters": {
            "available": counters_available,
            "fields": [
                field
                for field in ("hitCount", "hitAt", "missCount", "missAt")
                if any(field in item for item in rules)
            ],
        },
    }


def _provider_dto(name: str, raw: Mapping[str, Any], *, kind: str) -> dict[str, Any]:
    proxies = raw.get("proxies")
    proxy_items = (
        list(proxies[:MAX_GROUP_NODES])
        if isinstance(proxies, Sequence) and not isinstance(proxies, (str, bytes, bytearray))
        else []
    )
    alive_values = [
        item.get("alive")
        for item in (_mapping(candidate) for candidate in proxy_items)
        if isinstance(item.get("alive"), bool)
    ]
    count = len(proxy_items) if kind == "proxy" else _optional_nonnegative_int(
        raw.get("ruleCount") if raw.get("ruleCount") is not None else raw.get("size")
    )
    health = _mapping(raw.get("healthCheck"))
    health_enabled = _optional_bool(health.get("enable"))
    return {
        "name": _text(raw.get("name") or name, 256),
        "kind": kind,
        "type": _text(raw.get("type"), 64),
        "vehicle_type": _text(raw.get("vehicleType"), 64),
        "updated_at": "" if str(raw.get("updatedAt")).startswith("0001-01-01") else _text(raw.get("updatedAt"), 96),
        "count": count if count is not None else 0,
        "alive": sum(value is True for value in alive_values) if kind == "proxy" else None,
        "failed": sum(value is False for value in alive_values) if kind == "proxy" else None,
        "behavior": _text(raw.get("behavior"), 64),
        "format": _text(raw.get("format"), 32),
        "healthcheck": health_enabled is True if kind == "proxy" else False,
        "subscription": provider_subscription_dto(raw) if kind == "proxy" else None,
    }


def build_mihomo_clash_providers_dto(
    proxy_payload: Any,
    rule_payload: Any,
) -> dict[str, Any]:
    """Combine proxy and rule provider state into one bounded product DTO."""

    proxy_raw = _mapping(_mapping(proxy_payload).get("providers"))
    rule_raw = _mapping(_mapping(rule_payload).get("providers"))
    candidates: list[tuple[str, str, Mapping[str, Any]]] = []
    candidates.extend(("proxy", str(name), _mapping(value)) for name, value in proxy_raw.items())
    candidates.extend(("rule", str(name), _mapping(value)) for name, value in rule_raw.items())
    providers = [
        _provider_dto(name, value, kind=kind)
        for kind, name, value in candidates[:MAX_PROVIDERS]
        if _text(value.get("name") or name, 256)
    ]
    return {
        "schema_version": MIHOMO_CLASH_SCHEMA_VERSION,
        "providers": providers,
        "total_providers": len(candidates),
        "truncated": len(candidates) > MAX_PROVIDERS,
    }


def _redact_log_text(value: Any, *, secret: str = "", limit: int = 2048) -> str:
    text = _text(value, limit * 2)
    if secret:
        text = text.replace(str(secret), "[redacted]")

    def replace_sensitive(match: re.Match[str]) -> str:
        if match.group(1):
            return f"{match.group(1)}[redacted]"
        return f"{match.group(2)}{match.group(3)}[redacted]"

    return _SENSITIVE_LOG_VALUE.sub(replace_sensitive, text)[:limit]


def _log_device_aliases(values: Sequence[str], device_map: Mapping[str, Any]) -> list[dict[str, str]]:
    """Return only router-known IPs actually present in this normalized frame."""

    aliases: list[dict[str, str]] = []
    seen: set[str] = set()
    for value in values:
        for pattern in (_LOG_IPV4_CANDIDATE, _LOG_BRACKETED_IPV6_CANDIDATE, _LOG_BARE_IPV6_CANDIDATE):
            for match in pattern.finditer(value):
                ip = normalize_ip(match.group(0))
                if not ip or ip in seen:
                    continue
                name = _device_name(device_map, ip)
                if not name or name == ip:
                    continue
                aliases.append({"ip": ip, "name": name})
                seen.add(ip)
                if len(aliases) >= MAX_LOG_DEVICES:
                    return aliases
    return aliases


def build_mihomo_clash_log_entry_dto(
    payload: Any,
    *,
    sequence: int = 0,
    secret: str = "",
    device_map: Mapping[str, Any] | None = None,
    timezone_offset_hours: int = 0,
) -> dict[str, Any]:
    """Normalize one structured log frame and redact credential-shaped data."""

    raw = _mapping(payload)
    raw_fields_value = raw.get("fields")
    if isinstance(raw_fields_value, Mapping):
        field_candidates = list(raw_fields_value.items())
    elif isinstance(raw_fields_value, Sequence) and not isinstance(
        raw_fields_value, (str, bytes, bytearray)
    ):
        field_candidates = []
        for candidate in raw_fields_value:
            item = _mapping(candidate)
            key = item.get("key") if item.get("key") is not None else item.get("name")
            if key is not None:
                field_candidates.append((key, item.get("value")))
    else:
        field_candidates = []
    fields: dict[str, str] = {}
    for raw_key, raw_value in field_candidates[:MAX_LOG_FIELDS]:
        key = _text(raw_key, 96)
        if not key or _SENSITIVE_LOG_KEY.search(key):
            continue
        if isinstance(raw_value, (str, int, float)) and not isinstance(raw_value, bool):
            fields[key] = _redact_log_text(raw_value, secret=secret, limit=512)
    level = _text(raw.get("level"), 16).lower()
    if level not in {"debug", "info", "warning", "error"}:
        level = "info"
    message = _redact_log_text(raw.get("message"), secret=secret)
    devices = device_map if isinstance(device_map, Mapping) else {}
    return {
        "sequence": max(0, int(sequence)),
        "time": _adjust_log_timestamp(
            _text(raw.get("time"), 96),
            int(timezone_offset_hours or 0),
        ),
        "level": level,
        "message": message,
        "fields": fields,
        "devices": _log_device_aliases([message, *fields.values()], devices),
    }


def build_mihomo_clash_delay_dto(
    delay_payload: Any,
    *,
    scope: str,
    name: str,
    preset: str,
) -> dict[str, Any]:
    """Normalize single-proxy and group delay responses into one bounded shape."""

    payload = _mapping(delay_payload)
    normalized_scope = _text(scope, 16).lower()
    results: list[dict[str, Any]] = []
    truncated = False

    if normalized_scope in {"proxy", "provider-proxy"}:
        raw_items = [(name, payload.get("delay"))]
    else:
        # Mihomo's group endpoint is version-dependent: some versions return a
        # mapping of ``node -> delay``, while newer builds wrap the values in
        # ``{"proxies": [{"name": ..., "delay": ...}]}``. Normalize both
        # shapes before validating bounded named results.
        group_proxies = payload.get("proxies")
        if isinstance(group_proxies, Sequence) and not isinstance(group_proxies, (str, bytes, bytearray)):
            candidates = [
                (item.get("name"), item.get("delay"))
                for raw_item in group_proxies
                if isinstance(raw_item, Mapping)
                for item in [_mapping(raw_item)]
            ]
        else:
            candidates = list(payload.items())
        truncated = len(candidates) > MAX_DELAY_RESULTS
        raw_items = candidates[:MAX_DELAY_RESULTS]

    for raw_name, raw_delay in raw_items:
        result_name = _text(raw_name, 256)
        if not result_name or isinstance(raw_delay, bool):
            continue
        try:
            delay_ms = int(raw_delay)
        except (TypeError, ValueError, OverflowError):
            continue
        if delay_ms < 0:
            continue
        results.append({"name": result_name, "delay_ms": delay_ms})

    return {
        "schema_version": MIHOMO_CLASH_SCHEMA_VERSION,
        "scope": normalized_scope,
        "name": _text(name, 256),
        "preset": _text(preset, 32),
        "results": results,
        "truncated": truncated,
    }


def _device_name(device_map: Mapping[str, Any], source_ip: str) -> str:
    raw = device_map.get(source_ip)
    if isinstance(raw, Mapping):
        return _text(raw.get("name"), 96)
    return _text(raw, 96)


def _connection_asn(value: Any) -> str:
    """Normalize Mihomo's optional ASN metadata without inventing a lookup."""

    asn = _text(value, 96).upper()
    if asn.isdigit():
        return f"AS{asn}"
    return asn


def _routing_link(
    kind: str,
    value: Any,
    *,
    source: str,
    timestamp: Any = None,
    reason: str = "",
) -> dict[str, Any]:
    """Build one bounded evidence link for the routing explanation chain."""

    item: dict[str, Any] = {
        "kind": str(kind or "unknown")[:32],
        "value": _text(value, 512) or None,
        "source": str(source or "inferred")[:32],
        "timestamp": _text(timestamp, 96) or None,
    }
    if reason:
        item["reason"] = str(reason)[:128]
    return item


def build_mihomo_clash_routing_explanation(
    connection: Any,
    *,
    device_map: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Explain a connection route as evidence, never as an invented route.

    Mihomo does not expose a single portable "why this route" endpoint.  The
    connection snapshot does, however, carry the evaluated host, rule and
    chain.  We present those observations as a five-link chain and mark it
    ``confirmed`` only when every required link is present.  Missing links are
    explicit, which prevents a partial chain from being rendered as a proof.
    """

    raw = _mapping(connection)
    metadata = _mapping(raw.get("metadata"))
    devices = device_map if isinstance(device_map, Mapping) else {}
    source_ip = _text(metadata.get("sourceIP"), 64)
    source_name = _device_name(devices, source_ip)
    device_entry = _mapping(devices.get(source_ip)) if source_ip else {}
    device_timestamp = device_entry.get("updated_at") or device_entry.get("updatedAt")
    connection_timestamp = _text(raw.get("start"), 96) or None

    sniff_host = _text(metadata.get("sniffHost"), 512)
    host = _text(metadata.get("host"), 512)
    host_value = sniff_host or host
    # Both ``sniffHost`` and the original ``host`` are observations returned
    # by Mihomo. The latter is only a fallback choice between two observations
    # and must not be mislabeled as a different source.
    host_source = "mihomo" if host_value else "inferred"
    host_reason = "" if host_value else "mihomo_host_not_reported"

    raw_rule = _text(raw.get("rule"), 256)
    raw_rule_payload = _text(raw.get("rulePayload"), 1024)
    rule_value = raw_rule or raw_rule_payload
    rule_source = "mihomo" if rule_value else "inferred"
    rule_reason = "" if rule_value else "mihomo_rule_not_reported"

    chains = _string_list(raw.get("chains"), limit=32, item_limit=256)
    group_value = chains[0] if len(chains) >= 2 else ""
    selected_value = chains[-1] if chains else ""
    # A one-hop DIRECT/REJECT route has no policy group.  Keep the explicit
    # target as the selected endpoint but explain why the group link is absent.
    terminal_targets = {"DIRECT", "REJECT", "PASS", "COMPATIBLE", "dns"}
    if not group_value and selected_value and selected_value.upper() in terminal_targets:
        group_reason = "direct_route_without_group"
    else:
        group_reason = "mihomo_group_not_reported" if not group_value else ""
    selected_reason = "mihomo_selected_node_not_reported" if not selected_value else ""

    links = [
        _routing_link(
            "device",
            source_name,
            source="keenetic-map" if source_name else "inferred",
            timestamp=device_timestamp or connection_timestamp,
            reason="device_not_in_keenetic_map" if not source_name else "",
        ),
        _routing_link(
            "host",
            host_value,
            source=host_source,
            timestamp=connection_timestamp,
            reason=host_reason,
        ),
        _routing_link(
            "rule",
            rule_value,
            source=rule_source,
            timestamp=connection_timestamp,
            reason=rule_reason,
        ),
        _routing_link(
            "group",
            group_value,
            source="mihomo" if group_value else "inferred",
            timestamp=connection_timestamp,
            reason=group_reason,
        ),
        _routing_link(
            "selected_node",
            selected_value,
            source="mihomo" if selected_value else "inferred",
            timestamp=connection_timestamp,
            reason=selected_reason,
        ),
    ]
    missing = [item["kind"] for item in links if not item.get("value")]
    complete = not missing
    return {
        "schema_version": MIHOMO_CLASH_SCHEMA_VERSION,
        "status": "confirmed" if complete else "partial",
        "confirmed": complete,
        "complete": complete,
        "chain": links,
        "missing": missing,
        # Keep the reason machine-readable and short; the frontend supplies
        # the localized explanation. This matters for a 250-row bounded
        # snapshot where the envelope retains legacy top-level fields too.
        "reason": "" if complete else "incomplete_chain",
    }


def _connection_dto(raw_connection: Any, device_map: Mapping[str, Any], *, include_details: bool = True) -> dict[str, Any] | None:
    connection = _mapping(raw_connection)
    connection_id = _text(connection.get("id"), 160)
    if not connection_id:
        return None
    metadata = _mapping(connection.get("metadata"))
    source_ip = _text(metadata.get("sourceIP"), 64)
    if not include_details:
        return {
            "id": connection_id,
            "metadata": {
                "type": _text(metadata.get("type"), 48),
                "source_ip": source_ip,
                "source_name": _device_name(device_map, source_ip),
                "destination_ip": _text(metadata.get("destinationIP"), 64),
                "host": _text(metadata.get("host"), 512),
                "sniff_host": _text(metadata.get("sniffHost"), 512),
            },
            "upload": _nonnegative_int(connection.get("upload")),
            "download": _nonnegative_int(connection.get("download")),
            "chains": _string_list(connection.get("chains"), limit=32, item_limit=256),
        }
    result = {
        "id": connection_id,
        "metadata": {
            "network": _text(metadata.get("network"), 24).lower(),
            "type": _text(metadata.get("type"), 48),
            "source_ip": source_ip,
            "source_geoip": _string_list(metadata.get("sourceGeoIP"), limit=8, item_limit=32),
            "source_ip_asn": _connection_asn(metadata.get("sourceIPASN")),
            "source_port": _text(metadata.get("sourcePort"), 16),
            "source_name": _device_name(device_map, source_ip),
            "destination_ip": _text(metadata.get("destinationIP"), 64),
            "destination_geoip": _string_list(metadata.get("destinationGeoIP"), limit=8, item_limit=32),
            "destination_ip_asn": _connection_asn(metadata.get("destinationIPASN")),
            "destination_port": _text(metadata.get("destinationPort"), 16),
            "host": _text(metadata.get("host"), 512),
            "sniff_host": _text(metadata.get("sniffHost"), 512),
            "remote_destination": _text(metadata.get("remoteDestination"), 512),
            "dns_mode": _text(metadata.get("dnsMode"), 64),
            "inbound_ip": _text(metadata.get("inboundIP"), 64),
            "inbound_port": _text(metadata.get("inboundPort"), 16),
            "inbound_name": _text(metadata.get("inboundName"), 128),
            "inbound_user": _text(metadata.get("inboundUser"), 128),
            "process": _text(metadata.get("process"), 256),
            "process_path": _text(metadata.get("processPath"), 1024),
            "uid": _optional_nonnegative_int(metadata.get("uid")),
            "smart_block": _text(metadata.get("smartBlock"), 24).lower(),
        },
        "upload": _nonnegative_int(connection.get("upload")),
        "download": _nonnegative_int(connection.get("download")),
        "start": _text(connection.get("start"), 96),
        "chains": _string_list(connection.get("chains"), limit=32, item_limit=256),
        "provider_chains": _string_list(connection.get("providerChains"), limit=32, item_limit=256),
        "rule": _text(connection.get("rule"), 96),
        "rule_payload": _text(connection.get("rulePayload"), 1024),
    }
    # Keep explainability adjacent to the existing connection fields so old
    # consumers can ignore it while the inspector can render evidence links.
    result["routing_explanation"] = build_mihomo_clash_routing_explanation(
        connection,
        device_map=device_map,
    )
    return result


def build_mihomo_clash_connections_dto(
    connections_payload: Any,
    *,
    device_map: Mapping[str, Any] | None = None,
    memory: Any | None = None,
    max_rows: int = MAX_CONNECTION_ROWS,
    include_details: bool = True,
) -> dict[str, Any]:
    """Normalize a bounded connection snapshot for browser consumption."""

    payload = _mapping(connections_payload)
    raw_connections = payload.get("connections")
    source = (
        raw_connections
        if isinstance(raw_connections, Sequence) and not isinstance(raw_connections, (str, bytes, bytearray))
        else []
    )
    limit = max(1, min(1000, int(max_rows)))
    devices = device_map if isinstance(device_map, Mapping) else {}
    rows: list[dict[str, Any]] = []
    for raw in source[:limit]:
        item = _connection_dto(raw, devices, include_details=include_details)
        if item is not None:
            rows.append(item)

    return {
        "schema_version": MIHOMO_CLASH_SCHEMA_VERSION,
        "download_total": _nonnegative_int(payload.get("downloadTotal")),
        "upload_total": _nonnegative_int(payload.get("uploadTotal")),
        # Memory is supplied by Mihomo's dedicated /memory stream.  Keep the
        # legacy payload field as a compatibility fallback for older fixtures
        # and alternative Clash-compatible cores.
        "memory": _nonnegative_int(payload.get("memory") if memory is None else memory),
        "total_connections": len(source),
        "truncated": len(source) > limit,
        "connections": rows,
    }


__all__ = [
    "MAX_CONNECTION_ROWS",
    "MAX_DELAY_RESULTS",
    "MAX_GROUPS",
    "MAX_GROUP_NODES",
    "MIHOMO_CLASH_CAPABILITY_KEYS",
    "MIHOMO_CLASH_SCHEMA_VERSION",
    "build_mihomo_clash_connections_dto",
    "build_mihomo_clash_delay_dto",
    "build_mihomo_clash_routing_explanation",
    "build_mihomo_clash_proxy_groups_dto",
    "build_mihomo_clash_smart_weights_dto",
    "build_mihomo_clash_snapshot_envelope",
    "build_mihomo_clash_status_dto",
    "build_mihomo_clash_telemetry_envelope",
]
