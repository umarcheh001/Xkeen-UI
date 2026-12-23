"""Xray subscription management for XKeen UI.

The service stores subscription definitions in UI state, fetches V2Ray-style
subscription bodies, converts share links into Xray outbound fragments, and can
keep Xray observatory subjects in sync for leastPing/probing.
"""

from __future__ import annotations

import base64
import concurrent.futures
import contextlib
import copy
from collections import Counter
from functools import wraps
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import weakref
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterable, List, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from services import happ_links, happ_payloads
from services import xray_subscription_displacement as displacement
from services import xray_transactions
from services.io.atomic import _atomic_write_json, _atomic_write_text
from services.subscription_cron import next_cron, next_update
from services.subscription_schedule import plan_alignment
from services.subscription_request_profile import (
    conditional_request_headers as _conditional_subscription_headers,
    normalize_request_profile,
    request_headers_for_profile,
    request_headers_key as _subscription_request_key,
)
from services.subscription_http import SubscriptionRedirect as _SafeRedirect, read_subscription, without_validators
from services.subscription_source import (
    SUPPORTED_SCHEMES, _decode_subscription_base64_text, _json_name_hint,
    _load_subscription_json, describe_source, load_subscription_json, parse_subscription_userinfo, update_subscription_usage,
)
from services.url_policy import URLPolicy, env_flag, is_url_allowed
from services.xray_config_files import OUTBOUNDS_FILE, ROUTING_FILE, ensure_xray_jsonc_dir, jsonc_path_for
from services import xray_transport_groups as transport_groups
from services.xray_outbounds import (
    LEGACY_VLESS_TAG,
    apply_sockopt_mark_profile,
    build_block_outbound,
    build_proxy_outbound_from_link,
    collect_sockopt_mark_profile,
    flatten_proxy_outbound,
    is_generated_firewall_block,
    normalize_websocket_host,
    read_websocket_host,
    set_sockopt_mark,
)
from services.xray_observatory import (
    DEFAULT_PROBE_URL,
    KIND_BURST,
    KIND_PLAIN,
    KINDS,
    OBSERVATORY_FILE,
    burst_from_plain,
    clean_selectors,
    collect_catalog,
    covers,
    effective_section,
    locate_section,
    new_burst_section,
    read_fragment,
    replace_section,
)
from utils.fs import load_text

STATE_VERSION = 1
STATE_FILENAME = "xray_subscriptions.json"
PAUSED_STORE_DIRNAME = os.path.join("xray-subscriptions", "paused")
MANAGED_BASELINES_KEY = "managed_baselines"
DISPLACED_KEY = "displaced"
ROUTE_MAPPINGS_KEY = "route_mappings"
MANAGED_BASELINE_ROUTING_KEY = "routing"
MANAGED_BASELINE_OBSERVATORY_KEY = "observatory"
MANAGED_BASELINE_OUTBOUNDS_KEY = "outbounds"
MANAGED_BASELINE_TARGETS = {
    MANAGED_BASELINE_ROUTING_KEY: ROUTING_FILE,
    MANAGED_BASELINE_OBSERVATORY_KEY: "07_observatory.json",
    MANAGED_BASELINE_OUTBOUNDS_KEY: OUTBOUNDS_FILE,
}

DEFAULT_INTERVAL_HOURS = 24
MIN_INTERVAL_HOURS = 1
MAX_INTERVAL_HOURS = 168
DEFAULT_FETCH_TIMEOUT_SECONDS = 20
DEFAULT_MAX_BODY_BYTES = 1024 * 1024
DEFAULT_MIHOMO_EGRESS_CONFIG_PATH = "/opt/etc/mihomo/config.yaml"
SUBSCRIPTION_FETCH_VIA_HEADER = "x-xkeen-subscription-fetch-via"
SUBSCRIPTION_FETCH_VIA_MIHOMO = "mihomo-proxy"
DEFAULT_ERROR_RETRY_SECONDS = 15 * 60
MIN_ERROR_RETRY_SECONDS = 60
MAX_ERROR_RETRY_SECONDS = 6 * 3600
DEFAULT_REFRESH_LOOKAHEAD_SECONDS = 5 * 60
MAX_REFRESH_LOOKAHEAD_SECONDS = 3600

IGNORED_OUTBOUND_PROTOCOLS = {
    "blackhole",
    "block",
    "dns",
    "direct",
    "freedom",
    "loopback",
}

SING_BOX_PROXY_OUTBOUND_TYPES = {
    "trojan",
    "vless",
}

SING_BOX_TRANSPORT_TYPES = {
    "grpc",
    "httpupgrade",
    "tcp",
    "ws",
}

RESERVED_TAGS = {
    "direct",
    "block",
    "dns",
    "freedom",
    "blackhole",
    "reject",
    "bypass",
    "api",
    "xray-api",
    "metrics",
}

_SUPPORTED_LINK_RE = re.compile(
    r"(?i)\b(?:vless|trojan|vmess|ss|shadowsocks|hy2|hysteria2|hysteria)://[^\s\"'<>]+"
)

_STATE_LOCK = threading.RLock()
_CONFIG_LOCK = threading.RLock()


def _serialize_config_update(func):
    @wraps(func)
    def run(*args, **kwargs):
        with _CONFIG_LOCK:
            return func(*args, **kwargs)
    return run
_REFRESH_LOCKS: weakref.WeakValueDictionary = weakref.WeakValueDictionary()
_BATCH_FETCH_CACHE: ContextVar[dict | None] = ContextVar("subscription_batch_fetch", default=None)
_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_STARTED = False
_MISSING = object()

NAME_FILTER_KEYS = ("name_filter", "nameFilter", "name_regex", "nameRegex")
TYPE_FILTER_KEYS = ("type_filter", "typeFilter", "type_regex", "typeRegex")
TRANSPORT_FILTER_KEYS = ("transport_filter", "transportFilter", "transport_regex", "transportRegex")
EXCLUDED_NODE_KEYS_KEYS = ("excluded_node_keys", "excludedNodeKeys", "exclude_node_keys", "excludeNodeKeys")
ROUTING_BALANCER_TAGS_KEYS = ("routing_balancer_tags", "routingBalancerTags")
ROUTING_AUTO_RULE_KEYS = ("routing_auto_rule", "routingAutoRule")
SOCKOPT_MARK_255_KEYS = ("sockopt_mark_255", "sockoptMark255", "entware_mark", "entwareMark")
LAST_NODES_KEYS = ("last_nodes", "lastNodes")
NODE_LATENCY_KEYS = ("node_latency", "nodeLatency")
NODE_TCP_LATENCY_KEYS = ("node_tcp_latency", "nodeTcpLatency")
LAST_WARNINGS_KEYS = ("last_warnings", "lastWarnings")
LAST_SELECTOR_TERMS_KEYS = ("last_selector_terms", "lastSelectorTerms")
LAST_GENERATED_OUTBOUNDS_KEYS = ("last_generated_outbounds", "lastGeneratedOutbounds")
LAST_RUNTIME_BALANCER_TAGS_KEYS = ("last_routing_balancer_tags", "lastRoutingBalancerTags")
LAST_RUNTIME_AUTO_RULE_KEYS = ("last_routing_auto_rule", "lastRoutingAutoRule")
LAST_RUNTIME_ROUTING_MODE_KEYS = ("last_routing_mode", "lastRoutingMode")
LAST_RUNTIME_ACTIVE_KEYS = ("last_runtime_active", "lastRuntimeActive")

DEFAULT_PROBE_FALLBACK_URLS = ("https://cp.cloudflare.com/generate_204",)
DEFAULT_PROBE_TIMEOUT_SECONDS = 8.0
DEFAULT_TCP_PROBE_TIMEOUT_SECONDS = 3.0
PROBE_REQUEST_ATTEMPTS = 1
PROBE_PROCESS_START_TIMEOUT_SECONDS = 4.0
PROBE_PROCESS_START_ATTEMPTS = 3
PROBE_BATCH_CONCURRENCY = 6
TCP_PROBE_BATCH_CONCURRENCY = 16
PROBE_ERROR_SUMMARY_LIMIT = 240
PROBE_ERROR_DETAIL_LIMIT = 700
NODE_LATENCY_HISTORY_LIMIT = 5
AUTO_BALANCER_RULE_TAG = "xk_auto_leastPing"
TEMPLATE_POOL_RULE_PREFIX = "xk-template-pool-"
AUTO_BALANCER_TAG = "proxy"
AUTO_BALANCER_ALT_TAG = "xk-subscriptions-proxy"
AUTO_BALANCER_FALLBACK_TAG = "direct"
AUTO_BALANCER_PRESERVE_TAGS = ("vless-reality",)
AUTO_MIGRATED_RULE_TAG_PREFIX = "xk_auto_vless_pool_"
ROUTING_SCENARIO_RULE_PREFIX = "xk_scenario_mobile_whitelist_"
# Фиксированный тег копии маршрута DNS-over-VLESS, `dns_over_vless.BALANCER_TAG`.
PANEL_OWNED_BALANCER_TAGS = frozenset({"xk-dns-over-vless"})
ROUTING_SCENARIO_MAIN_BALANCER_TAG = "balancer_main"
ROUTING_SCENARIO_RESERVE_BALANCER_TAG = "balancer_reserv"
ROUTING_SCENARIO_WHITE_LIST_BALANCER_TAG = "balancer_white_list"
ROUTING_SCENARIO_MAIN_SELECTOR = "my_proxy"
ROUTING_SCENARIO_RESERVE_SELECTOR = "reserve_proxy"
ROUTING_SCENARIO_WHITE_LIST_SELECTOR = "white_list"
ROUTING_SCENARIO_LOOPBACK_TO_RESERVE = "loopback_to_reserv"
ROUTING_SCENARIO_LOOPBACK_TO_WHITE = "loopback_to_white"
ROUTING_SCENARIO_SELECTOR_TERMS = (
    ROUTING_SCENARIO_MAIN_SELECTOR,
    ROUTING_SCENARIO_RESERVE_SELECTOR,
    ROUTING_SCENARIO_WHITE_LIST_SELECTOR,
)
ROUTING_MODE_SAFE = "safe-fallback"
ROUTING_MODE_STRICT = "migrate-vless-rules"
ROUTING_MODE_SUBSCRIPTION_ONLY = "subscription-only"
ROUTING_ROOT_KEYS = ("domainStrategy", "domainMatcher", "rules", "balancers")
_TAG_PREFIX_MAX_LEN = 64
_NODE_NAME_MAX_LEN = 36
_TAG_MAX_LEN = 128
_TAG_SEPARATOR = "--"


SnapshotCallback = Callable[[str], None]
RestartCallback = Callable[..., Any]


def subscription_state_path(ui_state_dir: str) -> str:
    return os.path.join(str(ui_state_dir or "/opt/etc/xkeen-ui"), STATE_FILENAME)


def _now() -> float:
    return time.time()


def _read_json_file(path: str, default: Any) -> Any:
    try:
        text = load_text(path, default=None)
        if text is None:
            return default
    except Exception:
        return default
    try:
        return json.loads(text)
    except Exception:
        pass
    try:
        parsed = _load_jsonc_text(text)
    except Exception:
        parsed = None
    return default if parsed is None else parsed


def _read_managed_json_file(path: str, default: Any) -> Any:
    try:
        text = load_text(path, default=None)
    except Exception as exc:
        raise RuntimeError(f"{os.path.basename(path) or path} is not readable") from exc
    if text is None:
        return default
    try:
        return json.loads(text)
    except Exception:
        pass
    try:
        parsed = _load_jsonc_text(text)
    except Exception:
        parsed = None
    if parsed is None:
        raise ValueError(f"{os.path.basename(path) or path} is not valid JSON/JSONC")
    return parsed


def _read_routing_file_for_update(path: str) -> Dict[str, Any]:
    obj = _read_managed_json_file(path, {})
    if not isinstance(obj, dict):
        raise ValueError(f"{os.path.basename(path) or path} must be a JSON object")
    return obj


def _write_state(ui_state_dir: str, state: Dict[str, Any]) -> None:
    path = subscription_state_path(ui_state_dir)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    _atomic_write_json(path, state)


def _clamp_interval(value: Any) -> int:
    try:
        hours = int(float(str(value).strip()))
    except Exception:
        hours = DEFAULT_INTERVAL_HOURS
    return max(MIN_INTERVAL_HOURS, min(MAX_INTERVAL_HOURS, hours))


def _refresh_error_retry_seconds(interval_hours: Any) -> int:
    """Return a short, bounded retry delay after a failed subscription refresh."""
    try:
        retry = int(float(str(os.environ.get("XKEEN_SUBSCRIPTION_ERROR_RETRY_SECONDS", DEFAULT_ERROR_RETRY_SECONDS))))
    except Exception:
        retry = DEFAULT_ERROR_RETRY_SECONDS
    retry = max(MIN_ERROR_RETRY_SECONDS, min(MAX_ERROR_RETRY_SECONDS, retry))
    interval_seconds = _clamp_interval(interval_hours or DEFAULT_INTERVAL_HOURS) * 3600
    return int(max(MIN_ERROR_RETRY_SECONDS, min(interval_seconds, retry)))


def _clean_id(value: Any) -> str:
    raw = str(value or "").strip().lower()
    raw = re.sub(r"[^a-z0-9_.-]+", "-", raw)
    raw = re.sub(r"-{2,}", "-", raw).strip("-._")
    if not raw:
        raw = "sub"
    if raw[0].isdigit():
        raw = "sub-" + raw
    return raw[:40].strip("-._") or "sub"


def _clean_tag_prefix(value: Any, fallback: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        raw = fallback
    raw = re.sub(r"\s+", "_", raw)
    raw = re.sub(r"[^A-Za-z0-9_.:-]+", "_", raw)
    raw = raw.strip("_.:-")
    if not raw:
        raw = fallback or "sub"
    if raw.lower() in RESERVED_TAGS:
        raw = raw + "_sub"
    return raw[:_TAG_PREFIX_MAX_LEN].strip("_.:-") or "sub"


def _clean_regex_filter(value: Any) -> str:
    return str(value or "").strip()


def _clean_routing_mode(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in {
        ROUTING_MODE_SUBSCRIPTION_ONLY,
        "subscription_only",
        "subscriptions-only",
        "subscriptions_only",
        "only-subscription",
        "only-subscriptions",
        "sub-only",
        "subs-only",
        "generated-only",
    }:
        return ROUTING_MODE_SUBSCRIPTION_ONLY
    if raw in {
        ROUTING_MODE_STRICT,
        "migrate_vless_rules",
        "strict",
        "pool",
        "prefer-subscription-pool",
    }:
        return ROUTING_MODE_STRICT
    return ROUTING_MODE_SAFE


def _routing_mode_migrates_vless(value: Any) -> bool:
    return _clean_routing_mode(value) in {ROUTING_MODE_STRICT, ROUTING_MODE_SUBSCRIPTION_ONLY}


def _runtime_routing_mode(*, subscription_only: bool, strict: bool, has_auto_terms: bool) -> str:
    if subscription_only and has_auto_terms:
        return ROUTING_MODE_SUBSCRIPTION_ONLY
    if strict and has_auto_terms:
        return ROUTING_MODE_STRICT
    return ROUTING_MODE_SAFE


def _read_filter_value(data: Any, keys: tuple[str, ...]) -> Any:
    if not isinstance(data, dict):
        return _MISSING
    for key in keys:
        if key in data:
            return _clean_regex_filter(data.get(key))
    return _MISSING


def _stored_filter_value(data: Any, keys: tuple[str, ...]) -> str:
    value = _read_filter_value(data, keys)
    return "" if value is _MISSING else str(value)


def _clean_string_list(value: Any) -> List[str]:
    items = value if isinstance(value, list) else []
    out: List[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _expand_json_profile_exclusions(
    excluded_node_keys: Iterable[Any],
    nodes: Iterable[Any],
) -> List[str]:
    """Apply an exclusion to every legacy fallback of one JSON profile.

    Before profile-level JSON de-duplication was introduced, ``last_nodes``
    could contain several fallback outbounds with the same ``remarks`` and
    different keys.  If the user excluded just one of those rows, the other
    rows stayed visible until the next refresh.  Preserve that intent while
    old state is still around; link subscriptions deliberately remain
    endpoint-specific.
    """
    excluded = _clean_string_list(excluded_node_keys)
    if not excluded:
        return excluded
    node_list = [item for item in nodes if isinstance(item, dict)]
    by_key = {
        str(item.get("key") or "").strip(): item
        for item in node_list
        if str(item.get("key") or "").strip()
    }
    profile_names = {
        _logical_json_node_name(item.get("name"))
        for key in excluded
        for item in [by_key.get(key)]
        if item and str(item.get("source_format") or "").strip().lower() == "xray-json"
        and _logical_json_node_name(item.get("name"))
    }
    if not profile_names:
        return excluded
    out = list(excluded)
    seen = set(out)
    for item in node_list:
        if str(item.get("source_format") or "").strip().lower() != "xray-json":
            continue
        if _logical_json_node_name(item.get("name")) not in profile_names:
            continue
        key = str(item.get("key") or "").strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _read_string_list_value(data: Any, keys: tuple[str, ...]) -> List[str]:
    if not isinstance(data, dict):
        return []
    for key in keys:
        if key in data:
            return _clean_string_list(data.get(key))
    return []


def _is_panel_owned_balancer_tag(tag: str) -> bool:
    return tag in PANEL_OWNED_BALANCER_TAGS or transport_groups.is_group(tag)


def _read_user_balancer_tags(data: Any, keys: tuple[str, ...] = ROUTING_BALANCER_TAGS_KEYS) -> List[str]:
    return [tag for tag in _read_string_list_value(data, keys) if not _is_panel_owned_balancer_tag(tag)]


def _has_any_key(data: Any, keys: tuple[str, ...]) -> bool:
    if not isinstance(data, dict):
        return False
    return any(key in data for key in keys)


def _read_bool_value(data: Any, keys: tuple[str, ...], default: bool) -> bool:
    if not isinstance(data, dict):
        return bool(default)
    for key in keys:
        if key in data:
            return bool(data.get(key))
    return bool(default)


def _derive_selector_terms_from_tags(tags: Any) -> List[str]:
    values = _clean_string_list(tags)
    if not values:
        return []
    prefixes: List[str] = []
    for tag in values:
        if "--" not in tag:
            return values
        prefix = str(tag.split("--", 1)[0] or "").strip()
        if not prefix:
            return values
        prefixes.append(prefix)
    if prefixes and all(prefix == prefixes[0] for prefix in prefixes[1:]):
        return [prefixes[0]]
    return values


def _subscription_observatory_enabled(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    return bool(item.get("ping_enabled", item.get("pingEnabled", True)))


def _subscription_auto_rule_enabled(item: Any) -> bool:
    if not isinstance(item, dict):
        return True
    return _read_bool_value(
        item,
        LAST_RUNTIME_AUTO_RULE_KEYS,
        _read_bool_value(item, ROUTING_AUTO_RULE_KEYS, True),
    )


def _subscription_runtime_balancer_tags(item: Any) -> List[str]:
    if not isinstance(item, dict):
        return []
    tags = _read_string_list_value(item, LAST_RUNTIME_BALANCER_TAGS_KEYS)
    if tags:
        return tags
    return _read_string_list_value(item, ROUTING_BALANCER_TAGS_KEYS)


def _subscription_runtime_targets_requested(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    return bool(
        _subscription_observatory_enabled(item)
        or _subscription_auto_rule_enabled(item)
        or _subscription_runtime_balancer_tags(item)
    )


def _ensure_runtime_snapshot_defaults(item: Any) -> Dict[str, Any]:
    data = dict(item) if isinstance(item, dict) else {}
    last_tags = _clean_string_list(data.get("last_tags"))
    if not last_tags:
        data.setdefault("last_selector_terms", [])
        data.setdefault("last_routing_balancer_tags", [])
        data.setdefault("last_routing_auto_rule", True)
        data.setdefault("last_routing_mode", _clean_routing_mode(data.get("routing_mode")))
        data.setdefault("last_runtime_active", False)
        return data
    if not _has_any_key(data, LAST_SELECTOR_TERMS_KEYS):
        data["last_selector_terms"] = _derive_selector_terms_from_tags(last_tags)
    if not _has_any_key(data, LAST_RUNTIME_BALANCER_TAGS_KEYS):
        data["last_routing_balancer_tags"] = []
    if not _has_any_key(data, LAST_RUNTIME_AUTO_RULE_KEYS):
        data["last_routing_auto_rule"] = True
    if not _has_any_key(data, LAST_RUNTIME_ROUTING_MODE_KEYS):
        data["last_routing_mode"] = _clean_routing_mode(data.get("routing_mode"))
    if not _has_any_key(data, LAST_RUNTIME_ACTIVE_KEYS):
        data["last_runtime_active"] = _subscription_runtime_targets_requested(data)
    return data


def _normalize_last_nodes(value: Any) -> List[Dict[str, Any]]:
    allowed_fields = {
        "key",
        "tag",
        "name",
        "protocol",
        "transport",
        "security",
        "host",
        "port",
        "sni",
        "detail",
        "source_format",
    }
    out: List[Dict[str, Any]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        clean: Dict[str, Any] = {}
        for field in allowed_fields:
            if field == "port":
                port = item.get("port")
                try:
                    clean["port"] = int(port)
                except Exception:
                    text = str(port or "").strip()
                    if text:
                        clean["port"] = text
                continue
            text = str(item.get(field) or "").strip()
            if text:
                clean[field] = text
        if clean.get("key") and clean.get("name"):
            out.append(clean)
    return out


def _normalize_generated_outbound_baselines(value: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        outbound = item.get("outbound")
        if not key or key in seen or not isinstance(outbound, dict):
            continue
        seen.add(key)
        out.append({"key": key, "outbound": copy.deepcopy(outbound)})
    return out


def _deprecated_transport_message(transport: str) -> str:
    value = str(transport or "").strip().lower()
    if value == "grpc":
        return "Транспорт gRPC устарел в актуальных версиях Xray; по возможности используйте XHTTP (stream-up H2)."
    return ""


def _normalize_xhttp_mode_value(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or text.lower() == "auto":
        return None
    lowered = text.lower()
    if lowered in {"stream-one", "stream-up", "packet-up"}:
        return lowered
    return text


def _subscription_result_warnings(nodes: Iterable[Dict[str, Any]]) -> List[str]:
    grpc_nodes: List[str] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if str(node.get("transport") or "").strip().lower() != "grpc":
            continue
        if not str(node.get("tag") or "").strip():
            continue
        name = str(node.get("name") or node.get("tag") or "node").strip() or "node"
        grpc_nodes.append(name)

    if not grpc_nodes:
        return []

    if len(grpc_nodes) == 1:
        name = grpc_nodes[0]
        return [
            f'Узел "{name}" использует устаревший транспорт gRPC. {_deprecated_transport_message("grpc")}'
        ]

    preview = ", ".join(grpc_nodes[:3])
    if len(grpc_nodes) > 3:
        preview += f" и ещё {len(grpc_nodes) - 3}"
    return [
        f"Узлов с устаревшим транспортом gRPC: {len(grpc_nodes)} ({preview}). {_deprecated_transport_message('grpc')}"
    ]


def _safe_float(value: Any) -> float | None:
    try:
        return float(value)
    except Exception:
        return None


def _safe_positive_int(value: Any) -> int | None:
    try:
        out = int(float(value))
    except Exception:
        return None
    return out if out >= 0 else None


def _normalize_latency_history(value: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        checked_at = _safe_float(item.get("checked_at") if "checked_at" in item else item.get("checkedAt"))
        status = str(item.get("status") or "").strip().lower() or "unknown"
        delay_ms = _safe_positive_int(item.get("delay_ms") if "delay_ms" in item else item.get("delayMs"))
        error = str(item.get("error") or "").strip()
        clean: Dict[str, Any] = {"status": status}
        if checked_at is not None:
            clean["checked_at"] = checked_at
        if delay_ms is not None:
            clean["delay_ms"] = delay_ms
        if error:
            clean["error"] = error[:240]
        out.append(clean)
        if len(out) >= NODE_LATENCY_HISTORY_LIMIT:
            break
    return out


def _normalize_node_latency_map(value: Any) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(value, dict):
        return out
    for raw_key, item in value.items():
        key = str(raw_key or "").strip()
        if not key or not isinstance(item, dict):
            continue
        checked_at = _safe_float(item.get("checked_at") if "checked_at" in item else item.get("checkedAt"))
        delay_ms = _safe_positive_int(item.get("delay_ms") if "delay_ms" in item else item.get("delayMs"))
        status = str(item.get("status") or ("ok" if delay_ms is not None else "unknown")).strip().lower() or "unknown"
        error = str(item.get("error") or "").strip()
        probe_url = str(item.get("probe_url") if "probe_url" in item else item.get("probeUrl") or "").strip()
        history = _normalize_latency_history(item.get("history"))
        clean: Dict[str, Any] = {
            "status": status,
            "history": history,
        }
        if checked_at is not None:
            clean["checked_at"] = checked_at
        if delay_ms is not None:
            clean["delay_ms"] = delay_ms
        if error:
            clean["error"] = error[:240]
        if probe_url:
            clean["probe_url"] = probe_url
        out[key] = clean
    return out


def _prune_node_latency_map(value: Any, nodes: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    raw = _normalize_node_latency_map(value)
    allowed = {
        str(item.get("key") or "").strip()
        for item in (nodes or [])
        if isinstance(item, dict) and str(item.get("key") or "").strip()
    }
    if not allowed:
        return {}
    return {key: entry for key, entry in raw.items() if key in allowed}


def _compile_regex_filter(value: Any, label: str) -> re.Pattern[str] | None:
    raw = _clean_regex_filter(value)
    if not raw:
        return None
    try:
        return re.compile(raw, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"Некорректный regex для {label}: {exc}") from exc


def _unique_id(base: str, existing: Iterable[str]) -> str:
    used = {str(x or "") for x in existing}
    cand = _clean_id(base)
    if cand not in used:
        return cand
    root = cand[:34].strip("-._") or "sub"
    idx = 2
    while True:
        next_id = f"{root}-{idx}"
        if next_id not in used:
            return next_id
        idx += 1


def _default_id_from_url(url: str) -> str:
    try:
        host = urlparse(str(url or "")).hostname or ""
    except Exception:
        host = ""
    return _clean_id(host or "subscription")


def _subscription_output_file(sub_id: str) -> str:
    return f"04_outbounds.{_clean_id(sub_id)}.json"


def _subscription_output_path(xray_configs_dir: str, sub: Dict[str, Any]) -> str:
    name = str(sub.get("output_file") or "").strip()
    if not name:
        name = _subscription_output_file(sub.get("id") or "sub")
    name = os.path.basename(name)
    if not name.lower().endswith(".json"):
        name += ".json"
    return os.path.join(str(xray_configs_dir or ""), name)


def _normalize_managed_file_baseline(value: Any) -> Dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    path = os.path.basename(str(value.get("path") or "").strip())
    if not path:
        return None
    exists = bool(value.get("exists"))
    jsonc_exists = bool(value.get("jsonc_exists", value.get("jsoncExists")))
    clean: Dict[str, Any] = {
        "path": path,
        "exists": exists,
        "jsonc_exists": jsonc_exists,
    }
    if exists:
        clean["text"] = str(value.get("text") or "")
    if jsonc_exists:
        clean["jsonc_text"] = str(value.get("jsonc_text", value.get("jsoncText")) or "")
    return clean


def _normalize_managed_baselines(value: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(value, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for key in MANAGED_BASELINE_TARGETS:
        clean = _normalize_managed_file_baseline(value.get(key))
        if clean is not None:
            out[key] = clean
    return out


def _normalize_state(obj: Any) -> Dict[str, Any]:
    if not isinstance(obj, dict):
        obj = {}
    subs = obj.get("subscriptions")
    if not isinstance(subs, list):
        subs = []
    clean_subs: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in subs:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        sub_id = _clean_id(item.get("id") or item.get("tag") or item.get("name") or _default_id_from_url(url))
        if sub_id in seen:
            sub_id = _unique_id(sub_id, seen)
        seen.add(sub_id)
        tag = _clean_tag_prefix(item.get("tag") or sub_id, sub_id)
        interval = _clamp_interval(item.get("interval_hours") or item.get("intervalHours") or DEFAULT_INTERVAL_HOURS)
        output_file = str(item.get("output_file") or item.get("outputFile") or _subscription_output_file(sub_id)).strip()
        output_file = os.path.basename(output_file) or _subscription_output_file(sub_id)
        if not output_file.lower().endswith(".json"):
            output_file += ".json"
        name_filter = _stored_filter_value(item, NAME_FILTER_KEYS)
        type_filter = _stored_filter_value(item, TYPE_FILTER_KEYS)
        transport_filter = _stored_filter_value(item, TRANSPORT_FILTER_KEYS)
        request_profile = normalize_request_profile(item.get("request_profile"))
        excluded_node_keys = _read_string_list_value(item, EXCLUDED_NODE_KEYS_KEYS)
        last_warnings = _read_string_list_value(item, LAST_WARNINGS_KEYS)
        ping_enabled = bool(item.get("ping_enabled", item.get("pingEnabled", True)))
        routing_balancer_tags = _read_user_balancer_tags(item)
        routing_auto_rule = _read_bool_value(item, ROUTING_AUTO_RULE_KEYS, True)
        sockopt_mark_255 = _read_bool_value(item, SOCKOPT_MARK_255_KEYS, False)
        runtime_active_default = bool(ping_enabled or routing_auto_rule or routing_balancer_tags)
        last_nodes = _normalize_last_nodes(
            item.get("last_nodes") if "last_nodes" in item else item.get("lastNodes")
        )
        excluded_node_keys = _expand_json_profile_exclusions(excluded_node_keys, last_nodes)
        last_generated_outbounds = _normalize_generated_outbound_baselines(
            item.get("last_generated_outbounds")
            if "last_generated_outbounds" in item
            else item.get("lastGeneratedOutbounds")
        )
        node_latency = _normalize_node_latency_map(
            item.get("node_latency") if "node_latency" in item else item.get("nodeLatency")
        )
        node_tcp_latency = _normalize_node_latency_map(
            item.get("node_tcp_latency") if "node_tcp_latency" in item else item.get("nodeTcpLatency")
        )

        clean = dict(item)
        for alias in (
            NAME_FILTER_KEYS[1:]
            + TYPE_FILTER_KEYS[1:]
            + TRANSPORT_FILTER_KEYS[1:]
            + EXCLUDED_NODE_KEYS_KEYS[1:]
            + ROUTING_BALANCER_TAGS_KEYS[1:]
            + ROUTING_AUTO_RULE_KEYS[1:]
            + SOCKOPT_MARK_255_KEYS[1:]
            + LAST_WARNINGS_KEYS[1:]
            + LAST_NODES_KEYS[1:]
            + NODE_LATENCY_KEYS[1:]
            + NODE_TCP_LATENCY_KEYS[1:]
            + LAST_SELECTOR_TERMS_KEYS[1:]
            + LAST_GENERATED_OUTBOUNDS_KEYS[1:]
            + LAST_RUNTIME_BALANCER_TAGS_KEYS[1:]
            + LAST_RUNTIME_AUTO_RULE_KEYS[1:]
            + LAST_RUNTIME_ROUTING_MODE_KEYS[1:]
            + LAST_RUNTIME_ACTIVE_KEYS[1:]
        ):
            clean.pop(alias, None)
        clean.update(
            {
                "id": sub_id,
                "name": str(item.get("name") or tag).strip() or tag,
                "tag": tag,
                "url": url,
                "name_filter": name_filter,
                "type_filter": type_filter,
                "transport_filter": transport_filter,
                "request_profile": request_profile,
                "excluded_node_keys": excluded_node_keys,
                "enabled": bool(item.get("enabled", True)),
                "paused": bool(item.get("paused", False)),
                "ping_enabled": ping_enabled,
                "routing_mode": _clean_routing_mode(item.get("routing_mode", item.get("routingMode"))),
                "routing_balancer_tags": routing_balancer_tags,
                "routing_auto_rule": routing_auto_rule,
                "sockopt_mark_255": sockopt_mark_255,
                "interval_hours": interval,
                "output_file": output_file,
                "last_warnings": last_warnings,
                "last_nodes": last_nodes,
                "last_generated_outbounds": last_generated_outbounds,
                "node_latency": _prune_node_latency_map(node_latency, last_nodes),
                "node_tcp_latency": _prune_node_latency_map(node_tcp_latency, last_nodes),
                "last_tags": [str(x) for x in item.get("last_tags", []) if str(x or "").strip()]
                if isinstance(item.get("last_tags"), list)
                else [],
                "last_selector_terms": _read_string_list_value(item, LAST_SELECTOR_TERMS_KEYS),
                "last_routing_balancer_tags": _read_user_balancer_tags(item, LAST_RUNTIME_BALANCER_TAGS_KEYS),
                "last_routing_auto_rule": _read_bool_value(item, LAST_RUNTIME_AUTO_RULE_KEYS, True),
                "last_routing_mode": _clean_routing_mode(
                    item.get("last_routing_mode", item.get("lastRoutingMode", item.get("routing_mode")))
                ),
                "last_runtime_active": _read_bool_value(item, LAST_RUNTIME_ACTIVE_KEYS, runtime_active_default),
            }
        )
        clean_subs.append(_ensure_runtime_snapshot_defaults(clean))
    state = {"version": STATE_VERSION, "subscriptions": clean_subs}
    baselines = _normalize_managed_baselines(obj.get(MANAGED_BASELINES_KEY))
    if baselines:
        state[MANAGED_BASELINES_KEY] = baselines
    displaced = displacement.normalize(obj.get(DISPLACED_KEY))
    if displaced:
        state[DISPLACED_KEY] = displaced
    pairs = obj.get(ROUTE_MAPPINGS_KEY)
    if isinstance(pairs, dict):
        state[ROUTE_MAPPINGS_KEY] = {
            tag: pair for tag, pair in pairs.items() if _route_mapping_keys(pair)
        }
    return state


def load_subscription_state(ui_state_dir: str) -> Dict[str, Any]:
    with _STATE_LOCK:
        return _normalize_state(_read_json_file(subscription_state_path(ui_state_dir), {"subscriptions": []}))


def list_subscriptions(ui_state_dir: str) -> List[Dict[str, Any]]:
    return list(load_subscription_state(ui_state_dir).get("subscriptions") or [])


def _find_subscription(state: Dict[str, Any], sub_id: str) -> Tuple[int, Dict[str, Any] | None]:
    target = _clean_id(sub_id)
    subs = state.get("subscriptions") if isinstance(state, dict) else []
    if not isinstance(subs, list):
        return -1, None
    for idx, sub in enumerate(subs):
        if isinstance(sub, dict) and _clean_id(sub.get("id")) == target:
            return idx, sub
    return -1, None


@_serialize_config_update
def upsert_subscription(ui_state_dir: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    url = str(data.get("url") or "").strip()
    if not url:
        raise ValueError("url is required")

    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        subs = state.get("subscriptions")
        if not isinstance(subs, list):
            subs = []
            state["subscriptions"] = subs

        raw_id = str(data.get("id") or "").strip()
        if raw_id:
            sub_id = _clean_id(raw_id)
            idx, existing = _find_subscription(state, sub_id)
        else:
            existing_ids = [str(s.get("id") or "") for s in subs if isinstance(s, dict)]
            sub_id = _unique_id(data.get("tag") or data.get("name") or _default_id_from_url(url), existing_ids)
            idx, existing = -1, None

        base = _ensure_runtime_snapshot_defaults(dict(existing or {}))
        tag = _clean_tag_prefix(data.get("tag") or base.get("tag") or sub_id, sub_id)
        interval = _clamp_interval(data.get("interval_hours") or data.get("intervalHours") or base.get("interval_hours") or DEFAULT_INTERVAL_HOURS)
        schedule_mode = str(data.get("schedule_mode", base.get("schedule_mode", "interval")))
        if schedule_mode not in {"interval", "cron"}:
            raise ValueError("Режим расписания: interval или cron.")
        cron_expression = " ".join(str(data.get("cron_expression", base.get("cron_expression", ""))).split())
        if schedule_mode == "cron":
            next_cron(cron_expression, _now())
        output_file = str(base.get("output_file") or _subscription_output_file(sub_id)).strip()
        output_file = os.path.basename(output_file) or _subscription_output_file(sub_id)
        if not output_file.lower().endswith(".json"):
            output_file += ".json"
        name_filter_raw = _read_filter_value(data, NAME_FILTER_KEYS)
        type_filter_raw = _read_filter_value(data, TYPE_FILTER_KEYS)
        transport_filter_raw = _read_filter_value(data, TRANSPORT_FILTER_KEYS)
        request_profile = normalize_request_profile(
            data.get("request_profile", base.get("request_profile"))
        )
        excluded_node_keys = (
            _read_string_list_value(data, EXCLUDED_NODE_KEYS_KEYS)
            if _has_any_key(data, EXCLUDED_NODE_KEYS_KEYS)
            else _read_string_list_value(base, EXCLUDED_NODE_KEYS_KEYS)
        )
        name_filter = _clean_regex_filter(
            _stored_filter_value(base, NAME_FILTER_KEYS) if name_filter_raw is _MISSING else name_filter_raw
        )
        type_filter = _clean_regex_filter(
            _stored_filter_value(base, TYPE_FILTER_KEYS) if type_filter_raw is _MISSING else type_filter_raw
        )
        transport_filter = _clean_regex_filter(
            _stored_filter_value(base, TRANSPORT_FILTER_KEYS) if transport_filter_raw is _MISSING else transport_filter_raw
        )
        routing_mode = _clean_routing_mode(data.get("routing_mode", data.get("routingMode", base.get("routing_mode"))))
        routing_balancer_tags = _read_user_balancer_tags(
            data if _has_any_key(data, ROUTING_BALANCER_TAGS_KEYS) else base
        )
        routing_auto_rule = _read_bool_value(
            data,
            ROUTING_AUTO_RULE_KEYS,
            _read_bool_value(base, ROUTING_AUTO_RULE_KEYS, True),
        )
        sockopt_mark_255 = _read_bool_value(
            data,
            SOCKOPT_MARK_255_KEYS,
            _read_bool_value(base, SOCKOPT_MARK_255_KEYS, False),
        )
        _compile_regex_filter(name_filter, "фильтра имени")
        _compile_regex_filter(type_filter, "фильтра типа")
        _compile_regex_filter(transport_filter, "фильтра транспорта")

        now_ts = _now()
        sub = dict(base)
        if base.get("url") != url or base.get("request_profile") != request_profile:
            sub.pop("subscription_usage", None)
        for alias in (
            NAME_FILTER_KEYS[1:]
            + TYPE_FILTER_KEYS[1:]
            + TRANSPORT_FILTER_KEYS[1:]
            + EXCLUDED_NODE_KEYS_KEYS[1:]
            + ROUTING_BALANCER_TAGS_KEYS[1:]
            + ROUTING_AUTO_RULE_KEYS[1:]
            + SOCKOPT_MARK_255_KEYS[1:]
            + LAST_WARNINGS_KEYS[1:]
            + LAST_NODES_KEYS[1:]
            + NODE_LATENCY_KEYS[1:]
            + NODE_TCP_LATENCY_KEYS[1:]
            + LAST_SELECTOR_TERMS_KEYS[1:]
            + LAST_GENERATED_OUTBOUNDS_KEYS[1:]
            + LAST_RUNTIME_BALANCER_TAGS_KEYS[1:]
            + LAST_RUNTIME_AUTO_RULE_KEYS[1:]
            + LAST_RUNTIME_ROUTING_MODE_KEYS[1:]
            + LAST_RUNTIME_ACTIVE_KEYS[1:]
        ):
            sub.pop(alias, None)
        sub.update(
            {
                "id": sub_id,
                "name": str(data.get("name") or base.get("name") or tag).strip() or tag,
                "tag": tag,
                "url": url,
                "name_filter": name_filter,
                "type_filter": type_filter,
                "transport_filter": transport_filter,
                "request_profile": request_profile,
                "excluded_node_keys": excluded_node_keys,
                "enabled": bool(data.get("enabled", base.get("enabled", True))),
                # The pause is one switch for all of them: a subscription added
                # while the others wait must not start working on its own.
                "paused": (
                    bool(base.get("paused"))
                    if existing is not None
                    else any(isinstance(s, dict) and s.get("paused") for s in subs)
                ),
                "ping_enabled": bool(data.get("ping_enabled", data.get("pingEnabled", base.get("ping_enabled", True)))),
                "routing_mode": routing_mode,
                "routing_balancer_tags": routing_balancer_tags,
                "routing_auto_rule": routing_auto_rule,
                "sockopt_mark_255": sockopt_mark_255,
                "interval_hours": interval,
                "output_file": output_file,
                "node_latency": _prune_node_latency_map(base.get("node_latency"), _normalize_last_nodes(base.get("last_nodes"))),
                "updated_ts": now_ts,
                "schedule_mode": schedule_mode,
                "cron_expression": cron_expression,
            }
        )
        if not sub.get("created_ts"):
            sub["created_ts"] = now_ts
        if (
            not sub.get("next_update_ts")
            or schedule_mode != base.get("schedule_mode", "interval")
            or cron_expression != base.get("cron_expression", "")
            or interval != base.get("interval_hours", interval)
            or sub["enabled"] != base.get("enabled", True)
        ):
            # Schedule the first auto-refresh one full interval out instead of
            # marking the subscription due immediately. The UI provides an
            # explicit "Обновить сразу" path that does the immediate fetch+
            # restart; without this guard the background scheduler would pick
            # up a freshly-saved sub within ~60s and restart Xray even when
            # the user unchecked that option.
            sub["next_update_ts"] = next_update(sub, now_ts)
            sub["scheduled_update_ts"] = sub["next_update_ts"]

        if idx >= 0:
            subs[idx] = sub
        else:
            subs.append(sub)
        _write_state(ui_state_dir, _normalize_state(state))

    return sub


@_serialize_config_update
def delete_subscription(
    ui_state_dir: str,
    sub_id: str,
    *,
    xray_configs_dir: str,
    snapshot: SnapshotCallback | None = None,
    remove_file: bool = True,
    restart_xkeen: RestartCallback | None = None,
    route_mappings: Any = None,
) -> Dict[str, Any]:
    guard = _operation_guard(ui_state_dir, xray_configs_dir)
    try:
        return _delete_subscription_guarded(
            ui_state_dir,
            sub_id,
            guard=guard,
            xray_configs_dir=xray_configs_dir,
            snapshot=snapshot,
            remove_file=remove_file,
            restart_xkeen=restart_xkeen,
            route_mappings=route_mappings,
        )
    except KeyError:
        raise
    except Exception:
        # Половина удаления хуже неудавшегося: запись без файла или файл без
        # записи.  Возвращаем всё, включая состояние.
        try:
            guard.restore()
        except Exception:
            pass
        raise


def _delete_subscription_guarded(
    ui_state_dir: str,
    sub_id: str,
    *,
    guard: xray_transactions.MemoryGuard,
    xray_configs_dir: str,
    snapshot: SnapshotCallback | None,
    remove_file: bool,
    restart_xkeen: RestartCallback | None,
    route_mappings: Any = None,
) -> Dict[str, Any]:
    removed: Dict[str, Any] | None = None
    remaining_state: Dict[str, Any] = {"subscriptions": []}
    previous_state: Dict[str, Any] = {"subscriptions": []}
    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        previous_state = _normalize_state(copy.deepcopy(state))
        idx, sub = _find_subscription(state, sub_id)
        if idx < 0 or sub is None:
            raise KeyError("subscription not found")
        removed = dict(sub)
        subs = state.get("subscriptions")
        if isinstance(subs, list):
            subs.pop(idx)
        remaining_state = _normalize_state(state)
        _write_state(ui_state_dir, remaining_state)

    output_removed = False
    snapshot_cleanup_paths: List[str] = []
    if remove_file and removed:
        output_path = _subscription_output_path(xray_configs_dir, removed)
        output_removed = bool(_remove_file_if_exists(output_path, snapshot=snapshot) or output_removed)
        # A paused subscription keeps its nodes set aside; they go with it.
        _remove_file_if_exists(_paused_store_path(ui_state_dir, output_path))
        _remove_file_if_exists(_legacy_paused_config_path(output_path))
        snapshot_cleanup_paths.append(output_path)
        try:
            raw_path = jsonc_path_for(output_path)
        except Exception:
            raw_path = ""
        if raw_path:
            output_removed = bool(_remove_file_if_exists(raw_path, snapshot=snapshot) or output_removed)
            snapshot_cleanup_paths.append(raw_path)

    observatory_changed = False
    routing_changed = False
    outbounds_changed = False
    routing_sync: Dict[str, Any] = {}
    restored_baseline = False
    rebuild_stats = _rebuild_subscription_runtime(
        ui_state_dir,
        xray_configs_dir=xray_configs_dir,
        snapshot=snapshot,
        previous_state=previous_state,
        state_override=remaining_state,
        rebuild_from_baseline=True,
        route_mappings=route_mappings,
    )
    restored_baseline = bool(rebuild_stats.get("baseline_restored"))
    observatory_changed = bool(rebuild_stats.get("observatory_changed"))
    routing_changed = bool(rebuild_stats.get("routing_changed"))
    outbounds_changed = bool(rebuild_stats.get("outbounds_changed"))
    routing_sync = rebuild_stats.get("routing_sync") if isinstance(rebuild_stats.get("routing_sync"), dict) else {}
    if not rebuild_stats.get("has_runtime_targets"):
        _clear_subscription_managed_baselines(ui_state_dir)

    if observatory_changed:
        observatory_path = _config_fragment_path(xray_configs_dir, "07_observatory.json")
        snapshot_cleanup_paths.append(observatory_path)
        try:
            observatory_jsonc_path = jsonc_path_for(observatory_path)
        except Exception:
            observatory_jsonc_path = ""
        if observatory_jsonc_path:
            snapshot_cleanup_paths.append(observatory_jsonc_path)
    if routing_changed:
        routing_file = str(routing_sync.get("routing_file") or ROUTING_FILE)
        routing_path = _config_fragment_path(xray_configs_dir, routing_file)
        snapshot_cleanup_paths.append(routing_path)
        try:
            routing_jsonc_path = jsonc_path_for(routing_path)
        except Exception:
            routing_jsonc_path = ""
        if routing_jsonc_path:
            snapshot_cleanup_paths.append(routing_jsonc_path)

    dns_route_note = ""
    if output_removed or routing_changed:
        dns_route_note, dns_route_rewritten = _follow_dns_route(
            ui_state_dir, xray_configs_dir, str(routing_sync.get("routing_file") or ""), guard=guard,
            mapped_target=rebuild_stats.get("mapped_dns_target"),
        )
        routing_changed = bool(routing_changed or dns_route_rewritten)

    preflight_warning = ""
    mapped = bool(rebuild_stats.get("dns_route_mapped"))
    if output_removed or observatory_changed or routing_changed or outbounds_changed:
        if mapped:
            _confirm_mapped_dns(ui_state_dir, xray_configs_dir)
        else:
            preflight_warning = _confirm_live_config(guard, xray_configs_dir)

    skipped = list(rebuild_stats.get("skipped") or [])
    warning = " ".join(part for part in (
        displaced_skipped_warning(skipped), dns_route_note, preflight_warning,
        *rebuild_stats.get("transport_warnings", []),
    ) if part)
    # До перезапуска: он может оборвать связь с окном раньше, чем уйдёт ответ.
    store_operation_notice(ui_state_dir, "delete", warning, skipped, subject=str(removed.get("id") or ""))

    restarted = False
    if restart_xkeen and (output_removed or observatory_changed or routing_changed or outbounds_changed):
        try:
            restarted = bool(restart_xkeen(source="xray-subscription-delete"))
        except TypeError:
            restarted = bool(restart_xkeen())
        except Exception:
            restarted = False
        if mapped and not (restarted and _mapped_dns_healthy(ui_state_dir)):
            _rollback_mapped_dns(guard, restart_xkeen, "xray-subscription-delete")
            raise SubscriptionConfigRejected("Не удалось проверить Xray и DNS после удаления подписки.")

    snapshots_removed = _remove_config_snapshots_for_paths(xray_configs_dir, snapshot_cleanup_paths)

    return {
        "deleted": removed,
        "output_removed": output_removed,
        "observatory_changed": observatory_changed,
        "routing_changed": routing_changed,
        "outbounds_changed": outbounds_changed,
        "routing_file": str(routing_sync.get("routing_file") or ""),
        "routing_balancer_tag": str(routing_sync.get("balancer_tag") or ""),
        "routing_manual_balancer_tags": list(routing_sync.get("manual_balancer_tags") or []),
        "baseline_restored": restored_baseline,
        "snapshots_removed": snapshots_removed,
        "restarted": restarted,
        "warning": warning,
        "skipped": skipped,
    }


def _subscription_policy() -> URLPolicy:
    return URLPolicy(
        allow_hosts=(),
        # Subscription providers still commonly publish public feeds over HTTP.
        # This exception is scoped to ordinary Xray subscriptions: private and
        # local hosts remain blocked, including when reached through redirects.
        # Set XKEEN_SUBSCRIPTION_ALLOW_HTTP=0 to enforce HTTPS-only feeds.
        allow_http=env_flag("XKEEN_SUBSCRIPTION_ALLOW_HTTP", True),
        allow_private_hosts=env_flag("XKEEN_SUBSCRIPTION_ALLOW_PRIVATE_HOSTS", False),
        allow_custom_urls=True,
    )


def _subscription_mihomo_proxy_port() -> int | None:
    """Return the configured loopback-only Mihomo proxy, when available.

    Mihomo fake-IP mode intentionally maps regular domain answers into its
    synthetic subnet. A local Python process is not necessarily redirected
    through Mihomo, so a subscription fetch to that synthetic address hangs.
    The UI's optional loopback listener is the safe escape hatch: it resolves
    the original host inside Mihomo and never exposes a proxy on the LAN.
    """
    if not env_flag("XKEEN_SUBSCRIPTION_MIHOMO_PROXY_FALLBACK", True):
        return None

    raw_port = str(os.environ.get("XKEEN_SUBSCRIPTION_MIHOMO_PROXY_PORT") or "").strip()
    if raw_port:
        try:
            port = int(raw_port)
        except (TypeError, ValueError):
            return None
        return port if 1 <= port <= 65535 else None

    config_path = str(
        os.environ.get("XKEEN_MIHOMO_CONFIG_FILE") or DEFAULT_MIHOMO_EGRESS_CONFIG_PATH
    ).strip()
    if not config_path:
        return None
    try:
        from services.mihomo_egress_setup import configured_egress_proxy_port

        config_text = load_text(config_path, default="") or ""
        return configured_egress_proxy_port(config_text)
    except Exception:
        return None


def _read_subscription_response(
    url: str,
    *,
    policy: URLPolicy,
    timeout: int,
    max_bytes: int,
    request_headers: Dict[str, str] | None = None,
    proxy_port: int | None = None,
) -> Tuple[str, Dict[str, str]]:
    headers = {"User-Agent": "XKeen-UI Subscription Fetcher"}
    headers.update({str(k): str(v) for k, v in (request_headers or {}).items() if str(k or "").strip()})
    try:
        body, response_headers, status = read_subscription(
            url, policy=policy, headers=headers, timeout=timeout, max_bytes=max_bytes, proxy_port=proxy_port,
        )
    except ValueError as exc:
        if str(exc) == "subscription_too_large":
            raise RuntimeError("size_limit") from exc
        if str(exc).startswith("url_blocked:"):
            raise RuntimeError(str(exc)) from exc
        raise
    response_headers["x-xkeen-request-key"] = _subscription_request_key(headers)
    if status == 304:
        response_headers["x-xkeen-not-modified"] = "1"
    if proxy_port is not None:
        response_headers[SUBSCRIPTION_FETCH_VIA_HEADER] = SUBSCRIPTION_FETCH_VIA_MIHOMO
    return body.decode("utf-8", errors="replace"), response_headers


def _subscription_host_uses_mihomo_fake_ip(url: str) -> bool:
    """Return whether the system resolver answered only from Mihomo's fake-IP space."""
    try:
        host = str(urlparse(str(url or "")).hostname or "").strip()
    except Exception:
        return False
    if not host:
        return False
    try:
        records = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False

    addresses = set()
    for record in records:
        try:
            address = str(record[4][0] or "").strip()
            addresses.add(ipaddress.ip_address(address))
        except (IndexError, TypeError, ValueError):
            continue
    if not addresses:
        return False
    fake_range = ipaddress.ip_network("198.18.0.0/15")
    return all(address.version == 4 and address in fake_range for address in addresses)


def _read_subscription_via_mihomo_proxy(
    url: str,
    *,
    policy: URLPolicy,
    timeout: int,
    max_bytes: int,
    request_headers: Dict[str, str] | None,
    proxy_port: int,
) -> Tuple[str, Dict[str, str]]:
    body, headers = _read_subscription_response(
        url,
        policy=policy,
        timeout=timeout,
        max_bytes=max_bytes,
        request_headers=request_headers,
        proxy_port=proxy_port,
    )
    tagged_headers = {str(key).lower(): str(value) for key, value in (headers or {}).items()}
    tagged_headers[SUBSCRIPTION_FETCH_VIA_HEADER] = SUBSCRIPTION_FETCH_VIA_MIHOMO
    return body, tagged_headers


def _can_retry_subscription_via_mihomo_proxy(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if isinstance(exc, urllib.error.URLError):
        reason = str(getattr(exc, "reason", "") or "").strip()
        return not reason.startswith("url_blocked:")
    return isinstance(exc, (TimeoutError, OSError))


def _subscription_body_limit() -> int:
    try:
        return max(64 * 1024, int(os.environ.get("XKEEN_SUBSCRIPTION_MAX_BYTES", str(DEFAULT_MAX_BODY_BYTES))))
    except ValueError:
        return DEFAULT_MAX_BODY_BYTES


def _fetch_subscription_body_once(
    url: str,
    request_headers: Dict[str, str] | None = None,
    *,
    timeout_seconds: int | None = None,
) -> Tuple[str, Dict[str, str]]:
    url_s = str(url or "").strip()
    policy = _subscription_policy()
    ok, reason = is_url_allowed(url_s, policy)
    if not ok:
        raise RuntimeError("url_blocked:" + reason)

    timeout = DEFAULT_FETCH_TIMEOUT_SECONDS
    try:
        timeout = max(3, min(120, int(os.environ.get("XKEEN_SUBSCRIPTION_FETCH_TIMEOUT", str(timeout)))))
    except Exception:
        timeout = DEFAULT_FETCH_TIMEOUT_SECONDS
    if timeout_seconds is not None:
        timeout = max(3, min(timeout, int(timeout_seconds)))

    max_bytes = _subscription_body_limit()

    # Avoid spending the full subscription timeout on a synthetic fake-IP
    # destination. The loopback proxy has the original hostname in CONNECT and
    # resolves it in Mihomo, so it is both quicker and semantically correct.
    proxy_tried_first = False
    if _subscription_host_uses_mihomo_fake_ip(url_s):
        proxy_port = _subscription_mihomo_proxy_port()
        if proxy_port is not None:
            proxy_tried_first = True
            try:
                return _read_subscription_via_mihomo_proxy(
                    url_s,
                    policy=policy,
                    timeout=min(timeout, 12),
                    max_bytes=max_bytes,
                    request_headers=request_headers,
                    proxy_port=proxy_port,
                )
            except Exception:
                # A stale config can name a listener from a stopped Mihomo core.
                # Preserve the ordinary direct path in that case.
                pass

    try:
        return _read_subscription_response(
            url_s,
            policy=policy,
            timeout=timeout,
            max_bytes=max_bytes,
            request_headers=request_headers,
        )
    except Exception as direct_error:
        if proxy_tried_first or not _can_retry_subscription_via_mihomo_proxy(direct_error):
            raise
        proxy_port = _subscription_mihomo_proxy_port()
        if proxy_port is None:
            raise
        try:
            return _read_subscription_via_mihomo_proxy(
                url_s,
                policy=policy,
                timeout=min(timeout, 12),
                max_bytes=max_bytes,
                request_headers=request_headers,
                proxy_port=proxy_port,
            )
        except Exception:
            raise direct_error


def _mark_happ_resolution_headers(
    headers: Dict[str, str] | None,
    resolved: Dict[str, Any] | None,
) -> Dict[str, str]:
    out = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    if not isinstance(resolved, dict):
        return out
    via = str(resolved.get("via") or "helper").strip() or "helper"
    candidate = str(resolved.get("candidate") or "").strip()
    if via:
        out[happ_links.HAPP_RESOLVED_HEADER] = via
    if candidate:
        out[happ_links.HAPP_LINK_HEADER] = candidate
    return out


def _mark_happ_error_headers(
    headers: Dict[str, str] | None,
    error_code: str,
) -> Dict[str, str]:
    out = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    if str(error_code or "").strip():
        out[happ_links.HAPP_ERROR_HEADER] = str(error_code).strip()
    return out


def _resolve_happ_subscription_source(
    url: str,
    *,
    body: str | None = None,
    headers: Dict[str, str] | None = None,
    request_headers: Dict[str, str] | None = None,
    profile_headers: bool = False,
    timeout_seconds: int | None = None,
    depth: int = 0,
) -> Dict[str, Any] | None:
    content_type = (headers or {}).get("content-type") if isinstance(headers, dict) else None
    body_text = str(body or "")
    url_s = str(url or "").strip()
    if not happ_links.is_happ_deep_link(url_s):
        if not happ_links.looks_like_html_landing(body_text, content_type=content_type):
            return None
        if not (
            happ_links.extract_happ_links(body_text)
            or happ_links.extract_happ_links_from_url(url_s)
        ):
            return None
    resolved = happ_links.resolve_source(
        url_s,
        body=body_text,
        content_type=content_type,
        # A subscription's own HWID and User-Agent go to the helper too: it
        # downloads the landing page by itself.
        helper_headers=without_validators(request_headers) if profile_headers else None,
    )
    if not resolved:
        return None
    kind = str(resolved.get("kind") or "").strip().lower()
    if kind == "url":
        target = str(resolved.get("value") or "").strip()
        if not target:
            raise RuntimeError("happ_helper_empty")
        merged_headers = without_validators(request_headers)
        for key, value in (resolved.get("headers") or {}).items():
            if not str(key or "").strip():
                continue
            merged_headers[str(key)] = str(value)
        if target == url:
            raise RuntimeError("happ_helper_resolution_loop")
        fetched_body, fetched_headers = fetch_subscription_body(
            target,
            request_headers=without_validators(merged_headers),
            profile_headers=profile_headers,
            _happ_depth=depth + 1,
            timeout_seconds=timeout_seconds,
        )
        return {
            "body": fetched_body,
            "headers": _mark_happ_resolution_headers(fetched_headers, resolved),
        }
    if kind == "text":
        return {
            "body": str(resolved.get("value") or ""),
            "headers": _mark_happ_resolution_headers({"content-type": "text/plain; charset=utf-8"}, resolved),
        }
    return None


def fetch_subscription_body(
    url: str,
    request_headers: Dict[str, str] | None = None,
    *,
    profile_headers: bool = False,
    _happ_depth: int = 0,
    timeout_seconds: int | None = None,
) -> Tuple[str, Dict[str, str]]:
    """Download a subscription; ``profile_headers`` marks headers the owner set."""
    url_s = happ_links.normalize_happ_deep_link(url)
    if _happ_depth > 2:
        raise RuntimeError("happ_helper_resolution_loop")
    if happ_links.is_happ_deep_link(url_s):
        resolved = _resolve_happ_subscription_source(
            url_s, request_headers=request_headers, profile_headers=profile_headers,
            timeout_seconds=timeout_seconds, depth=_happ_depth,
        )
        if resolved:
            return str(resolved.get("body") or ""), dict(resolved.get("headers") or {})
        raise RuntimeError("happ_helper_empty")

    try:
        fetch_kwargs = {"timeout_seconds": timeout_seconds} if timeout_seconds is not None else {}
        body, headers = _fetch_subscription_body_once(
            url_s, request_headers=request_headers, **fetch_kwargs
        )
    except urllib.error.HTTPError as exc:
        # A number of Happ subscription endpoints intentionally answer with an
        # HTTP redirect whose Location is a ``happ://crypt*`` deep-link.  The
        # standard urllib redirect handler cannot follow a non-HTTP scheme and
        # raises the original 3xx response instead.  Treat that Location as the
        # subscription source and pass it through the same local decryptor path
        # used for explicit Happ links.  Falling back to a guessed URL with the
        # ``/happ`` suffix removed is not equivalent: providers may expose a
        # smaller, legacy Xray profile there.
        location = ""
        if int(getattr(exc, "code", 0) or 0) in {301, 302, 303, 307, 308}:
            try:
                location = str((exc.headers or {}).get("Location") or "").strip()
            except Exception:
                location = ""
        if happ_links.is_happ_deep_link(location):
            resolved = _resolve_happ_subscription_source(
                location,
                request_headers=request_headers,
                profile_headers=profile_headers,
                timeout_seconds=timeout_seconds, depth=_happ_depth,
            )
            if resolved:
                return str(resolved.get("body") or ""), dict(resolved.get("headers") or {})
        raise
    if headers.get("x-xkeen-not-modified") == "1":
        return body, headers
    try:
        decrypted_body = happ_payloads.decrypt_subscription_body(url_s, body, headers)
    except happ_payloads.HappPayloadError as exc:
        raise RuntimeError("happ_payload_decrypt_failed") from exc
    if decrypted_body is not None:
        body = decrypted_body
        headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        headers[happ_payloads.HAPP_PAYLOAD_DECRYPTED_HEADER] = "1"
    try:
        resolved = _resolve_happ_subscription_source(
            url_s,
            body=body,
            headers=headers,
            request_headers=request_headers,
            profile_headers=profile_headers,
            timeout_seconds=timeout_seconds, depth=_happ_depth,
        )
    except RuntimeError as exc:
        if happ_links.extract_happ_links(body):
            return body, _mark_happ_error_headers(headers, str(exc))
        raise
    if resolved:
        return str(resolved.get("body") or ""), dict(resolved.get("headers") or {})
    return body, headers


def _subscription_header_truthy(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return bool(text) and text not in {"0", "false", "no", "off", "none", "null"}


def _subscription_hwid_response_headers(headers: Dict[str, str] | None) -> Dict[str, str]:
    src = {str(k or "").strip().lower(): str(v or "").strip() for k, v in (headers or {}).items()}
    return {k: v for k, v in src.items() if k.startswith("x-hwid-") and v}


def _subscription_hwid_headers_suggest_required(headers: Dict[str, str] | None) -> bool:
    h = _subscription_hwid_response_headers(headers)
    return any(
        _subscription_header_truthy(h.get(key))
        for key in ("x-hwid-not-supported", "x-hwid-max-devices-reached", "x-hwid-limit")
    )


def _subscription_hwid_limit_info(headers: Dict[str, str] | None) -> Dict[str, Any]:
    try:
        from services.mihomo_hwid_sub import extract_hwid_limit_info

        info = extract_hwid_limit_info(headers or {})
        return info if isinstance(info, dict) else {}
    except Exception:
        return {}


def _subscription_hwid_warning_messages(headers: Dict[str, str] | None) -> List[str]:
    h = _subscription_hwid_response_headers(headers)
    out: List[str] = []
    if _subscription_header_truthy(h.get("x-hwid-not-supported")):
        out.append("Провайдер сообщил: HWID не поддержан или не принят этим запросом.")
    if _subscription_header_truthy(h.get("x-hwid-max-devices-reached")):
        out.append("Провайдер сообщил: достигнут лимит устройств для этой подписки.")
    if _subscription_header_truthy(h.get("x-hwid-limit")):
        out.append("Провайдер сообщил: HWID-лимит устройств исчерпан.")
    return out


def _subscription_happ_resolution_warnings(headers: Dict[str, str] | None) -> List[str]:
    h = {str(k or "").strip().lower(): str(v or "").strip() for k, v in (headers or {}).items()}
    via = str(h.get(happ_links.HAPP_RESOLVED_HEADER) or "").strip().lower()
    if not via:
        return []
    # The resolved address is what the Happ link hides, so it is never repeated in warnings.
    if via == "decryptor-remote":
        return [f"Ссылка подписки расшифрована внешним сервисом из {happ_links.HAPP_DECRYPTOR_REMOTE_URL_ENV}."]
    if via == "decryptor":
        return ["Подписка получена по зашифрованной ссылке."]
    return ["Подписка получена через утилиту ссылок подписок."]


_HWID_PLACEHOLDER_LINK_RE = re.compile(r"://[^\s#]*@?0\.0\.0\.0:1(?=$|[/?#])", re.IGNORECASE)
_UNSUPPORTED_CLIENT_PLACEHOLDER_HOSTS = frozenset({"subscription.blocked"})
_UNSUPPORTED_CLIENT_PLACEHOLDER_NAMES = frozenset(
    {
        "program is not supported",
        "unsupported client",
        "unsupported program",
        "программа не поддерживается",
    }
)
_SUBSCRIPTION_CLIENT_INSTALL_RE = re.compile(r"(?i)\b(?:happ|incy)://")


class SubscriptionConfigRejected(RuntimeError):
    """Ядро отклонило конфиг, который получился после операции; она отменена."""


class RouteMappingRequired(SubscriptionConfigRejected):
    def __init__(self, groups: List[Dict[str, Any]]):
        super().__init__("Выберите узлы подписки вместо ваших серверов.")
        self.groups = groups


def _operation_guard(ui_state_dir: str, xray_configs_dir: str) -> xray_transactions.MemoryGuard:
    """Слепок всего, что может переписать одна операция над подписками."""
    try:
        jsonc_dir = os.path.dirname(jsonc_path_for(_config_fragment_path(xray_configs_dir, ROUTING_FILE)))
    except Exception:
        jsonc_dir = ""
    from services.dns_over_vless import _state_path as dns_state_path
    return xray_transactions.MemoryGuard(
        dirs=[xray_configs_dir, jsonc_dir, ensure_paused_store_dir(ui_state_dir)],
        paths=[subscription_state_path(ui_state_dir), dns_state_path(ui_state_dir)],
    )


def _check_live_config(xray_configs_dir: str) -> Dict[str, Any]:
    if not env_flag("XKEEN_SUBSCRIPTIONS_PREFLIGHT", True):
        return {"ok": None, "reason": "disabled", "details": ""}
    return xray_transactions.check_confdir(xray_configs_dir)


def _xkeen_runtime_stopped() -> bool:
    """Return the observed stopped state, without making restart decisions on probe errors."""
    try:
        from services.xkeen import get_xkeen_runtime_status

        status = get_xkeen_runtime_status()
    except Exception:
        return False
    return (
        isinstance(status, dict)
        and status.get("runtime_status") == "stopped"
        and str(status.get("runtime_core") or "none") == "none"
    )


def _restart_subscription_update(
    restart_xkeen: RestartCallback,
    guard: xray_transactions.MemoryGuard,
    xray_configs_dir: str,
    source: str,
) -> Dict[str, Any]:
    from services import xray_handler_service

    force_recovery = False
    hot_result = None
    try:
        hot_result = xray_handler_service.try_apply(xray_configs_dir, guard.directory_files(xray_configs_dir))
    except xray_handler_service.HotApplyUncertain:
        force_recovery = True
        hot_result = {"hot_apply_fallback": True}
    if hot_result and hot_result.get("hot_applied"):
        return hot_result

    def attempt(restart_source: str) -> bool:
        try:
            try:
                return bool(restart_xkeen(source=restart_source))
            except TypeError:
                return bool(restart_xkeen())
        except Exception:
            return False

    if attempt(source):
        return {"restarted": True, "apply_method": "restart", **(hot_result or {})}
    result: Dict[str, Any] = {
        "restarted": False,
        "recovered": False,
        "code": "restart_failed",
        "error": "Не удалось применить обновление Xray; возвращена предыдущая конфигурация.",
    }
    try:
        guard.restore()
    except Exception:
        result.update(code="rollback_failed", error="Не удалось восстановить конфигурацию Xray после ошибки перезапуска. Проверьте файлы и состояние ядра.")
        return result
    if force_recovery or _xkeen_runtime_stopped():
        # Recovery must never start a partially restored or unvalidated tree.
        try:
            valid = xray_transactions.check_confdir(xray_configs_dir).get("ok") is True
        except Exception:
            valid = False
        if not valid:
            result.update(code="recovery_config_invalid", error="Предыдущая конфигурация Xray не прошла проверку; восстановительный запуск отменён.")
        elif attempt("xray-subscriptions-recovery"):
            result.update(recovered=True, error="Обновление Xray не применено; восстановлена предыдущая конфигурация и работа ядра.")
        else:
            result.update(code="recovery_failed", error="Предыдущая конфигурация Xray восстановлена, но запустить ядро не удалось.")
    return result


PREFLIGHT_ALREADY_BROKEN_WARNING = (
    "Xray отклонял конфигурацию ещё до этой операции: изменения сохранены, "
    "но ядро с такими файлами не запустится. Проверьте свои файлы конфигурации."
)


def _follow_dns_route(
    ui_state_dir: str, xray_configs_dir: str, routing_file: str = "",
    *, guard: xray_transactions.MemoryGuard | None = None, mapped_target=None,
) -> Tuple[str, bool]:
    """Let DNS-over-VLESS rebuild its copy of a balancer this operation changed.

    The copy is a snapshot of the owner's balancer.  Adding or removing a
    subscription rewrites that balancer, and without this step DNS would keep
    the old list until the feature is switched off and on.  Called after the
    operation wrote its files and before the core is asked about them, so the
    check and the way back cover both changes at once.

    Returns what the owner should be told (or an empty string) and whether
    the routing file was rewritten.
    """
    from services import dns_over_vless

    try:
        outcome = dns_over_vless.follow_source_route(
            configs_dir=xray_configs_dir,
            routing_file=_config_fragment_path(xray_configs_dir, routing_file or ROUTING_FILE),
            ui_state_dir=ui_state_dir,
            mapped_target=mapped_target,
        )
    except dns_over_vless.DnsOverVlessError as exc:
        if guard is None or exc.code != "rule_dns_invalid":
            raise
        guard.restore()
        raise SubscriptionConfigRejected(str(exc)) from exc
    except Exception:
        return (
            "Не удалось обновить маршрут DNS-over-VLESS. Откройте окно DNS-over-VLESS "
            "и проверьте, что маршрут применён.",
            False,
        )
    outcome = outcome if isinstance(outcome, dict) else {}
    return str(outcome.get("message") or ""), outcome.get("status") == "updated"


def _confirm_live_config(guard: xray_transactions.MemoryGuard, xray_configs_dir: str) -> str:
    """Спросить ядро о том, что операция оставила на диске.

    Отказ отменяет операцию -- но только если виновата она.  Каталог, который
    ядро не принимало и до неё (владелец сам сломал свой файл), не повод
    запрещать обновлять и удалять подписки: тогда изменения остаются, а
    вызывающий получает предупреждение.  Ядро, которое спросить не удалось,
    ничего не отменяет: медленный роутер не должен откатывать работу.
    """
    verdict = _check_live_config(xray_configs_dir)
    if verdict.get("ok") is not False:
        return ""
    after = guard.retake()
    guard.restore()
    if _check_live_config(xray_configs_dir).get("ok") is False:
        after.restore()
        return PREFLIGHT_ALREADY_BROKEN_WARNING
    lines = [line.strip() for line in str(verdict.get("details") or "").splitlines() if line.strip()]
    reason = " ".join(lines[-2:])[-400:]
    raise SubscriptionConfigRejected(
        "Xray отклонил новую конфигурацию, изменения отменены." + (f" Причина: {reason}" if reason else "")
    )


def _confirm_mapped_dns(ui_state_dir: str, configs_dir: str) -> None:
    from services import dns_over_vless as dov

    view = dov._read_route_view(ui_state_dir, configs_dir, _config_fragment_path(configs_dir, ROUTING_FILE))
    if view["enabled"] and not dov._route_view_intact(view):
        raise SubscriptionConfigRejected("Не удалось сохранить рабочий маршрут DNS.")
    dov._stage_and_test(configs_dir, {})


def _mapped_dns_healthy(ui_state_dir: str) -> bool:
    from services import dns_over_vless as dov

    return (not dov._load_state(ui_state_dir).get("enabled")
            or (dov._wait_for_xray() and bool(dov._dns_probe().get("ok"))))


def _restart_xkeen_once(restart_xkeen: Callable[..., Any], source: str) -> bool:
    try:
        return bool(restart_xkeen(source=source))
    except TypeError:
        return bool(restart_xkeen())
    except Exception:
        return False


def _rollback_mapped_dns(guard: xray_transactions.MemoryGuard, restart_xkeen, source: str) -> bool:
    guard.restore()
    return _restart_xkeen_once(restart_xkeen, source + "-rollback")


class SubscriptionPlaceholderError(RuntimeError):
    """The upstream returned an explicit rejection/HWID placeholder."""

    def __init__(self, kind: str = "") -> None:
        self.kind = str(kind or "").strip()
        message = (
            "Провайдер не принял клиент или HWID и вернул служебную заглушку вместо реальных узлов."
            if self.kind == "unsupported-client"
            else "Провайдер вернул HWID-заглушку вместо реальных узлов."
        )
        super().__init__(message)


def _subscription_links_are_hwid_placeholders(links: List[str]) -> bool:
    items = [str(item or "").strip() for item in (links or []) if str(item or "").strip()]
    if not items:
        return False
    return all(_HWID_PLACEHOLDER_LINK_RE.search(item) for item in items)


def _subscription_link_is_unsupported_client_placeholder(link: Any) -> bool:
    raw = str(link or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
        host = str(parsed.hostname or "").strip().lower().rstrip(".")
        name = unquote(str(parsed.fragment or "")).strip().lower()
    except Exception:
        return False
    return (
        host in _UNSUPPORTED_CLIENT_PLACEHOLDER_HOSTS
        or name in _UNSUPPORTED_CLIENT_PLACEHOLDER_NAMES
    )


def _subscription_links_are_unsupported_client_placeholders(links: List[str]) -> bool:
    items = [str(item or "").strip() for item in (links or []) if str(item or "").strip()]
    if not items:
        return False
    return all(_subscription_link_is_unsupported_client_placeholder(item) for item in items)


def _subscription_body_source_probe(body: str) -> Dict[str, Any]:
    links = parse_subscription_links(body)
    if links:
        hwid_placeholder = _subscription_links_are_hwid_placeholders(links)
        unsupported_client_placeholder = _subscription_links_are_unsupported_client_placeholders(links)
        placeholder = hwid_placeholder or unsupported_client_placeholder
        return {
            "has_source": not placeholder,
            "source_count": len(links),
            "placeholder": placeholder,
            "placeholder_count": len(links) if placeholder else 0,
            "placeholder_kind": (
                "unsupported-client"
                if unsupported_client_placeholder
                else "hwid"
                if hwid_placeholder
                else ""
            ),
            "source_format": "links",
        }
    _outbounds, _errors, stats = build_subscription_json_outbounds(body, tag_prefix="sub")
    source_count = int(stats.get("source_count") or 0)
    return {
        "has_source": source_count > 0,
        "source_count": source_count,
        "placeholder": False,
        "placeholder_count": 0,
        "source_format": "xray-json" if source_count > 0 else "",
    }


def _subscription_html_landing_message(body: str, headers: Dict[str, str] | None = None) -> str:
    text = str(body or "")
    helper_error = str((headers or {}).get(happ_links.HAPP_ERROR_HEADER) or "").strip()
    helper_hint = ""
    decryptor_message = happ_links.decryptor_failure_message(helper_error)
    if decryptor_message:
        helper_hint = " " + decryptor_message
    elif helper_error == "happ_helper_not_configured":
        helper_hint = f" Настройте {happ_links.HAPP_HELPER_CMD_ENV}, чтобы панель могла обработать страницу установки приложения."
    elif helper_error.startswith("happ_helper_"):
        helper_hint = " Утилита ссылок подписок не смогла расшифровать ссылку этой подписки."
    if _SUBSCRIPTION_CLIENT_INSTALL_RE.search(text):
        return (
            "URL возвращает HTML-страницу установки приложения, а не прямую подписку "
            "Xray/Mihomo."
            + helper_hint
        )
    return "URL возвращает HTML-страницу, а не прямую подписку Xray/Mihomo." + helper_hint


def _describe_xray_source(body, headers, url):
    source = describe_source(body, url=url, headers=headers, max_bytes=_subscription_body_limit())
    if source.format == "html":
        raise ValueError(_subscription_html_landing_message(source.content, headers))
    if source.format in {"age", "routing-json", "routing-link"}:
        raise source.error()
    return source


def _happ_helper_error_message(reason: Any) -> str:
    code = str(reason or "").strip()
    decryptor_message = happ_links.decryptor_failure_message(code)
    if decryptor_message:
        return decryptor_message
    if code == "happ_helper_not_configured":
        return (
            "Для страницы установки приложения нужна настроенная утилита ссылок подписок. "
            f"Укажите {happ_links.HAPP_HELPER_CMD_ENV}."
        )
    if code == "happ_helper_timeout":
        return "Утилита ссылок подписок не ответила вовремя."
    if code == "happ_payload_decrypt_failed":
        return (
            "Сервер подписки вернул зашифрованную подписку, но панель не смогла проверить её AES-GCM тег. "
            "Проверьте, что URL содержит актуальный параметр key и что ответ не был изменён по пути."
        )
    if code.startswith("happ_helper_missing:"):
        return "Не найден исполняемый файл утилиты ссылок подписок."
    if code.startswith("happ_helper_failed:"):
        detail = _compact_happ_error_detail(code, "happ_helper_failed:")
        return "Утилита ссылок подписок завершилась с ошибкой." + (f" Детали: {detail}" if detail else "")
    if code == "happ_helper_empty":
        return "Утилита ссылок подписок не вернула расшифрованный результат."
    if code == "happ_helper_unparsed_output":
        return "Панель не смогла разобрать вывод утилиты ссылок подписок."
    return "Не удалось обработать зашифрованную ссылку."


def _compact_happ_error_detail(code: str, prefix: str) -> str:
    detail = str(code or "")[len(prefix) :].strip()
    detail = re.sub(r"\s+", " ", detail)
    return detail[:360]


def _happ_subscription_headers(headers: Dict[str, str] | None) -> Dict[str, str] | None:
    if not env_flag("XKEEN_SUBSCRIPTION_HAPP_FALLBACK", True):
        return None
    ua = ""
    for key, value in (headers or {}).items():
        key_l = str(key or "").strip().lower()
        if key_l == "user-agent":
            ua = str(value or "").strip()
    if "happ" in ua.lower():
        return None
    fallback_ua = str(
        os.environ.get("XKEEN_SUBSCRIPTION_HAPP_USER_AGENT")
        or "Happ/3.18.3/Android/17771400994551771562"
    ).strip()
    if not fallback_ua:
        return None
    out = dict(headers or {})
    out["User-Agent"] = fallback_ua
    return out


def _subscription_request_variants() -> List[Tuple[str, Dict[str, str], str]]:
    try:
        from services.mihomo_hwid_sub import get_device_info

        device_info = get_device_info()
    except Exception:
        device_info = {}
    from services.subscription_request_profile import detected_xray_request_profile

    normalized_headers = request_headers_for_profile(
        detected_xray_request_profile(device_info if isinstance(device_info, dict) else {})
    )
    has_hwid = any(
        str(key or "").strip().lower() == "x-hwid" and str(value or "").strip()
        for key, value in normalized_headers.items()
    )

    variants: List[Tuple[str, Dict[str, str], str]] = []
    if has_hwid:
        variants.append(
            (
                "hwid",
                normalized_headers,
                "Подписка была скачана с HWID-заголовками устройства.",
            )
        )

    happ_headers = _happ_subscription_headers(normalized_headers)
    if happ_headers:
        if has_hwid:
            variants.append(
                (
                    "happ_hwid",
                    {str(k): str(v) for k, v in happ_headers.items() if str(k or "").strip()},
                    "Подписка была скачана с HWID-заголовками устройства и User-Agent мобильного клиента.",
                )
            )
        else:
            variants.append(
                (
                    "happ_ua",
                    {str(k): str(v) for k, v in happ_headers.items() if str(k or "").strip()},
                    "Подписка была скачана с User-Agent мобильного клиента.",
                )
            )
    return variants


def _try_subscription_request_variants(
    url: str,
    variants: List[Tuple[str, Dict[str, str], str]],
    *,
    timeout_seconds: int | None = None,
    validators: Dict[str, str] | None = None,
) -> Tuple[Tuple[str, Dict[str, str], Dict[str, Any]] | None, List[str]]:
    errors: List[str] = []
    for fetch_mode, request_headers, success_message in variants:
        try:
            fetch_kwargs = {"timeout_seconds": timeout_seconds} if timeout_seconds is not None else {}
            body, headers = fetch_subscription_body(
                url, request_headers=_conditional_subscription_headers(request_headers, validators), **fetch_kwargs
            )
        except Exception as exc:
            errors.append(f"{fetch_mode}:{exc}")
            continue
        if headers.get("x-xkeen-not-modified") == "1":
            return (body, headers, {"fetch_mode": fetch_mode, "not_modified": True}), errors
        probe = _subscription_body_source_probe(body)
        hwid_headers = _subscription_hwid_response_headers(headers)
        if bool(probe.get("has_source")) and not bool(probe.get("placeholder")):
            warnings = (
                _subscription_happ_resolution_warnings(headers)
                + _subscription_hwid_warning_messages(hwid_headers)
                + [success_message]
            )
            if (
                str(headers.get(SUBSCRIPTION_FETCH_VIA_HEADER) or "").strip()
                == SUBSCRIPTION_FETCH_VIA_MIHOMO
            ):
                warnings.append(
                    "Подписка скачана через локальный прокси Mihomo: в режиме fake-IP напрямую до её адреса панель бы не достучалась."
                )
            meta = {
                "fetch_mode": fetch_mode,
                "hwid_response_headers": hwid_headers,
                "hwid_limit_info": _subscription_hwid_limit_info(hwid_headers),
                "warnings": warnings,
            }
            return (body, headers, meta), errors
        if bool(probe.get("placeholder")):
            errors.append(f"{fetch_mode}:placeholder")
        else:
            errors.append(f"{fetch_mode}:no_source")
    return None, errors


def fetch_subscription_body_for_xray(
    url: str,
    *,
    request_profile: Dict[str, Any] | None = None,
    timeout_seconds: int | None = None,
    max_request_variants: int | None = None,
    validators: Dict[str, str] | None = None,
) -> Tuple[str, Dict[str, str], Dict[str, Any]]:
    """Fetch subscription text, retrying with HWID headers when needed.

    Some Remnawave/Happ providers return an empty provider, loopback placeholder
    nodes, or explicit x-hwid-* response markers unless the request includes the
    same device headers Mihomo uses. Keep the normal request as the fast path and
    only retry when the response looks unusable or HWID-gated.
    """

    url = happ_links.normalize_happ_deep_link(url)
    profile = normalize_request_profile(request_profile)
    profile_mode = profile["mode"]
    fetch_kwargs = {"timeout_seconds": timeout_seconds} if timeout_seconds is not None else {}
    variant_kwargs = {"validators": validators} if validators else {}

    def request_variants():
        if max_request_variants == 0:
            return []
        items = _subscription_request_variants()
        return items[:max_request_variants] if max_request_variants is not None else items

    if profile_mode in {"custom", "disabled"}:
        selected_headers = (
            request_headers_for_profile(profile) if profile_mode == "custom" else {}
        )
        selected_headers = _conditional_subscription_headers(selected_headers, validators)
        body, headers = fetch_subscription_body(
            url, request_headers=selected_headers, profile_headers=profile_mode == "custom", **fetch_kwargs
        )
        hwid_headers = _subscription_hwid_response_headers(headers)
        warnings = _subscription_happ_resolution_warnings(headers)
        warnings.extend(_subscription_hwid_warning_messages(hwid_headers))
        return body, headers, {
            "fetch_mode": profile_mode,
            "hwid_response_headers": hwid_headers,
            "hwid_limit_info": _subscription_hwid_limit_info(hwid_headers),
            "warnings": warnings,
        }

    direct_fetch_error: Exception | None = None
    body = ""
    headers: Dict[str, str] = {}
    try:
        direct_headers = _conditional_subscription_headers({}, validators)
        if direct_headers:
            fetch_kwargs["request_headers"] = direct_headers
        body, headers = fetch_subscription_body(url, **fetch_kwargs)
    except RuntimeError as exc:
        reason = str(exc or "").strip()
        if (
            reason.startswith("happ_helper_")
            or reason.startswith("happ_decryptor_")
            or reason.startswith("happ_payload_")
        ):
            raise ValueError(_happ_helper_error_message(reason)) from exc
        direct_fetch_error = exc
    except Exception as exc:
        direct_fetch_error = exc

    if direct_fetch_error is not None:
        result, _errors = _try_subscription_request_variants(
            url, request_variants(), timeout_seconds=timeout_seconds, **variant_kwargs
        )
        if result is not None:
            return result
        raise direct_fetch_error

    if headers.get("x-xkeen-not-modified") == "1":
        return body, headers, {"not_modified": True}
    probe = _subscription_body_source_probe(body)
    hwid_headers = _subscription_hwid_response_headers(headers)
    needs_hwid = (
        _subscription_hwid_headers_suggest_required(headers)
        or not bool(probe.get("has_source"))
        or bool(probe.get("placeholder"))
    )
    happ_warnings = _subscription_happ_resolution_warnings(headers)
    fetched_via_mihomo_proxy = (
        str(headers.get(SUBSCRIPTION_FETCH_VIA_HEADER) or "").strip()
        == SUBSCRIPTION_FETCH_VIA_MIHOMO
    )
    fetch_warnings = list(happ_warnings)
    if fetched_via_mihomo_proxy:
        fetch_warnings.append(
            "Подписка скачана через локальный прокси Mihomo: в режиме fake-IP напрямую до её адреса панель бы не достучалась."
        )
    meta: Dict[str, Any] = {
        "fetch_mode": "mihomo-proxy" if fetched_via_mihomo_proxy else "direct",
        "hwid_response_headers": hwid_headers,
        "hwid_limit_info": _subscription_hwid_limit_info(hwid_headers),
        "warnings": fetch_warnings,
    }
    if happ_warnings:
        meta["fetch_mode"] = "happ-helper"
    if not needs_hwid:
        return body, headers, meta

    result, retry_errors = _try_subscription_request_variants(
        url, request_variants(), timeout_seconds=timeout_seconds, **variant_kwargs
    )
    if result is not None:
        return result
    if retry_errors:
        meta["hwid_fetch_error"] = "; ".join(retry_errors)[:700]

    if bool(probe.get("placeholder")):
        kind = str(probe.get("placeholder_kind") or "")
        # Raw Happ imports use the managed static-proxy path in Mihomo.  Do
        # not hand the rejected base64 body to a proxy-provider: fail early so
        # the UI can explain that this is a client/HWID gate, not an empty
        # Clash subscription.  Ordinary HTTP subscriptions keep their legacy
        # warning result for the Xray subscription workbench.
        if happ_links.is_happ_deep_link(url):
            raise SubscriptionPlaceholderError(kind)
        warnings = list(happ_warnings) + _subscription_hwid_warning_messages(hwid_headers)
        warnings.append(str(SubscriptionPlaceholderError(kind)))
        meta["warnings"] = warnings
        return body, headers, meta
    warnings = list(happ_warnings) + _subscription_hwid_warning_messages(hwid_headers)
    meta["warnings"] = warnings
    return body, headers, meta


def _looks_like_proxy_list(text: str) -> bool:
    low = str(text or "").lower()
    return any(s in low for s in SUPPORTED_SCHEMES)


def _decode_subscription_base64(text: str) -> str | None:
    decoded = _decode_subscription_base64_text(text)
    if decoded and _looks_like_proxy_list(decoded):
        return decoded
    return None


def parse_subscription_links(body: str) -> List[str]:
    text = str(body or "").strip().lstrip("\ufeff")
    if not text:
        return []

    decoded = _decode_subscription_base64(text)
    if decoded:
        text = decoded

    search_text = text.replace("\\/", "/")
    links: List[str] = []
    seen: set[str] = set()

    def add_link(value: str) -> None:
        value = str(value or "").strip()
        if not value:
            return
        value_l = value.lower()
        if not any(value_l.startswith(s) for s in SUPPORTED_SCHEMES):
            return
        if value in seen:
            return
        seen.add(value)
        links.append(value)

    for line in search_text.replace("\r", "\n").split("\n"):
        add_link(line)

    for match in _SUPPORTED_LINK_RE.finditer(search_text):
        value = match.group(0).strip().rstrip("]})")
        if any(value and value in existing for existing in seen):
            continue
        add_link(value)
    return links


def _is_proxy_outbound(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    protocol = str(obj.get("protocol") or "").strip().lower()
    if not protocol or protocol in IGNORED_OUTBOUND_PROTOCOLS:
        return False
    if not isinstance(obj.get("settings"), dict):
        return False
    return True


def _xray_outbound_has_dialer(outbound: Dict[str, Any]) -> bool:
    proxy = outbound.get("proxySettings")
    stream = outbound.get("streamSettings")
    sockopt = stream.get("sockopt") if isinstance(stream, dict) else None
    return bool(
        (isinstance(proxy, dict) and proxy.get("tag"))
        or (isinstance(sockopt, dict) and sockopt.get("dialerProxy"))
    )


def _xray_json_requires_full_profile(obj: Dict[str, Any]) -> bool:
    if _is_proxy_outbound(obj):
        return _xray_outbound_has_dialer(obj)
    outbounds = obj.get("outbounds")
    if not isinstance(outbounds, list):
        return False
    proxies = [outbound for outbound in outbounds if _is_proxy_outbound(outbound)]
    routing = obj.get("routing")
    routing = routing if isinstance(routing, dict) else {}
    rules = routing.get("rules")
    routed_tags = {
        str(rule.get("outboundTag") or "")
        for rule in rules if isinstance(rule, dict)
    } if isinstance(rules, list) else set()
    proxy_tags = {str(outbound.get("tag") or "") for outbound in proxies} - {""}
    return bool(
        routing.get("balancers")
        or obj.get("observatory")
        or obj.get("burstObservatory")
        or any(isinstance(item, dict) and item.get("protocol") == "loopback" for item in outbounds)
        or len(routed_tags & proxy_tags) > 1
        or any(_xray_outbound_has_dialer(outbound) for outbound in proxies)
    )


_STRUCTURED_XRAY_MESSAGE = (
    "Профили с балансировкой, резервированием или цепочками прокси пропущены. "
    "Выберите полную конфигурацию Xray в предпросмотре подписки."
)


def _iter_json_proxy_outbounds(
    obj: Any, parent_name: str = "", *, structured_profiles: List[str] | None = None
) -> Iterable[Tuple[Dict[str, Any], str]]:
    if isinstance(obj, list):
        for item in obj:
            yield from _iter_json_proxy_outbounds(item, parent_name, structured_profiles=structured_profiles)
        return

    if not isinstance(obj, dict):
        return

    name_hint = _json_name_hint(obj) or parent_name
    if structured_profiles is not None and _xray_json_requires_full_profile(obj):
        structured_profiles.append(name_hint or "Xray")
        return
    if _is_proxy_outbound(obj):
        yield obj, name_hint
        return

    outbounds = obj.get("outbounds")
    if isinstance(outbounds, list):
        for outbound in outbounds:
            if _is_proxy_outbound(outbound):
                yield outbound, name_hint
        return

    for key in ("configs", "items", "nodes", "profiles", "servers", "subscriptions"):
        child = obj.get(key)
        if isinstance(child, (dict, list)):
            yield from _iter_json_proxy_outbounds(child, name_hint, structured_profiles=structured_profiles)


def _sing_box_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _sing_box_port(value: Any) -> int | None:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def _is_sing_box_proxy_outbound(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    outbound_type = str(obj.get("type") or "").strip().lower()
    if outbound_type not in SING_BOX_PROXY_OUTBOUND_TYPES:
        return False
    return bool(str(obj.get("server") or "").strip()) and _sing_box_port(obj.get("server_port")) is not None


def _is_sing_box_subscription_config(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    outbounds = obj.get("outbounds")
    if not isinstance(outbounds, list):
        return False
    return any(
        isinstance(item, dict) and str(item.get("type") or "").strip()
        for item in outbounds
    )


def _sing_box_tls_settings(source: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    tls = source.get("tls") if isinstance(source.get("tls"), dict) else {}
    if not _sing_box_bool(tls.get("enabled")):
        return "", {}

    server_name = str(tls.get("server_name") or tls.get("serverName") or "").strip()
    insecure = _sing_box_bool(tls.get("insecure")) or _sing_box_bool(tls.get("allow_insecure"))
    alpn_raw = tls.get("alpn")
    alpn = [str(item).strip() for item in alpn_raw if str(item or "").strip()] if isinstance(alpn_raw, list) else []

    reality = tls.get("reality") if isinstance(tls.get("reality"), dict) else {}
    if _sing_box_bool(reality.get("enabled")):
        settings: Dict[str, Any] = {}
        if server_name:
            settings["serverName"] = server_name
        public_key = str(reality.get("public_key") or reality.get("publicKey") or "").strip()
        if public_key:
            settings["publicKey"] = public_key
        short_id = str(reality.get("short_id") or reality.get("shortId") or "").strip()
        if short_id:
            settings["shortId"] = short_id
        spider_x = str(reality.get("spider_x") or reality.get("spiderX") or "").strip()
        if spider_x:
            settings["spiderX"] = spider_x
        utls = tls.get("utls") if isinstance(tls.get("utls"), dict) else {}
        fingerprint = str(utls.get("fingerprint") or tls.get("fingerprint") or "").strip()
        if fingerprint:
            settings["fingerprint"] = fingerprint
        return "reality", settings

    settings = {}
    if server_name:
        settings["serverName"] = server_name
    if insecure:
        settings["allowInsecure"] = True
    if alpn:
        settings["alpn"] = alpn
    utls = tls.get("utls") if isinstance(tls.get("utls"), dict) else {}
    fingerprint = str(utls.get("fingerprint") or tls.get("fingerprint") or "").strip()
    if fingerprint:
        settings["fingerprint"] = fingerprint
    return "tls", settings


def _sing_box_stream_settings(source: Dict[str, Any]) -> Dict[str, Any] | None:
    transport = source.get("transport") if isinstance(source.get("transport"), dict) else {}
    network = str(transport.get("type") or "tcp").strip().lower() or "tcp"
    if network not in SING_BOX_TRANSPORT_TYPES:
        return None

    security, tls_settings = _sing_box_tls_settings(source)
    stream: Dict[str, Any] = {"network": network}
    if security:
        stream["security"] = security
        stream["realitySettings" if security == "reality" else "tlsSettings"] = tls_settings

    if network == "ws":
        ws: Dict[str, Any] = {}
        path = str(transport.get("path") or "").strip()
        if path:
            ws["path"] = path
        headers = transport.get("headers") if isinstance(transport.get("headers"), dict) else {}
        if headers:
            ws["headers"] = {
                str(key): str(value)
                for key, value in headers.items()
                if str(key or "").strip() and str(value or "").strip()
            }
        if ws:
            stream["wsSettings"] = ws
    elif network == "grpc":
        service_name = str(transport.get("service_name") or transport.get("serviceName") or "").strip()
        if service_name:
            stream["grpcSettings"] = {"serviceName": service_name}
    elif network == "httpupgrade":
        httpupgrade: Dict[str, Any] = {}
        path = str(transport.get("path") or "").strip()
        host = str(transport.get("host") or "").strip()
        if path:
            httpupgrade["path"] = path
        if host:
            httpupgrade["host"] = host
        if httpupgrade:
            stream["httpupgradeSettings"] = httpupgrade
    return stream


def _sing_box_outbound_to_xray(source: Dict[str, Any]) -> Dict[str, Any] | None:
    """Convert one supported sing-box outbound into an Xray outbound fragment.

    A sing-box client document also contains mobile-only inbounds, DNS and
    route configuration. Only its endpoint outbound belongs in the router's
    subscription model.
    """
    if not _is_sing_box_proxy_outbound(source):
        return None

    protocol = str(source.get("type") or "").strip().lower()
    server = str(source.get("server") or "").strip()
    port = _sing_box_port(source.get("server_port"))
    stream = _sing_box_stream_settings(source)
    if port is None or stream is None:
        return None

    tag = str(source.get("tag") or "").strip()
    outbound: Dict[str, Any] = {
        "protocol": protocol,
        "settings": {},
        "streamSettings": stream,
    }
    if tag:
        outbound["tag"] = tag

    if protocol == "vless":
        uuid = str(source.get("uuid") or "").strip()
        if not uuid:
            return None
        user: Dict[str, Any] = {
            "id": uuid,
            "encryption": str(source.get("encryption") or "none").strip() or "none",
        }
        flow = str(source.get("flow") or "").strip()
        if flow:
            user["flow"] = flow
        outbound["settings"] = {
            "vnext": [{"address": server, "port": port, "users": [user]}],
        }
        return outbound

    if protocol == "trojan":
        password = str(source.get("password") or "").strip()
        if not password:
            return None
        outbound["settings"] = {
            "servers": [{"address": server, "port": port, "password": password}],
        }
        return outbound
    return None


def _iter_sing_box_proxy_outbounds(obj: Any) -> Iterable[Tuple[Dict[str, Any], str]]:
    if not _is_sing_box_subscription_config(obj):
        return
    outbounds = obj.get("outbounds")
    if not isinstance(outbounds, list):
        return
    for source in outbounds:
        if not isinstance(source, dict):
            continue
        outbound = _sing_box_outbound_to_xray(source)
        if outbound is None:
            continue
        yield outbound, _json_name_hint(source)


def _iter_subscription_json_proxy_outbounds(
    obj: Any, *, structured_profiles: List[str] | None = None
) -> Iterable[Tuple[Dict[str, Any], str]]:
    if _is_sing_box_subscription_config(obj):
        yield from _iter_sing_box_proxy_outbounds(obj)
        return
    yield from _iter_json_proxy_outbounds(obj, structured_profiles=structured_profiles)


def _parse_profile_interval_hours(headers: Dict[str, str]) -> int | None:
    for key in ("profile-update-interval", "profile_update_interval", "x-profile-update-interval"):
        value = headers.get(key)
        if value is None:
            continue
        try:
            n = int(float(str(value).strip()))
        except Exception:
            continue
        if n > 0:
            return _clamp_interval(n)
    return None


def _node_name_from_link(link: str) -> str:
    raw = str(link or "")
    try:
        if "#" in raw:
            frag = raw.rsplit("#", 1)[1]
            frag = unquote(frag).strip()
            if frag:
                return frag
    except Exception:
        pass

    try:
        if raw.lower().startswith("vmess://"):
            payload = raw[8:].strip()
            payload = payload.replace("-", "+").replace("_", "/")
            payload += "=" * (-len(payload) % 4)
            data = json.loads(base64.b64decode(payload.encode("utf-8")).decode("utf-8", errors="replace"))
            ps = str(data.get("ps") or data.get("name") or "").strip()
            if ps:
                return ps
    except Exception:
        pass

    try:
        parsed = urlparse(raw)
        return parsed.hostname or ""
    except Exception:
        return ""


def _first_qs_value(qs: Dict[str, List[str]], *keys: str) -> str:
    for key in keys:
        values = qs.get(key)
        if not values:
            continue
        value = str(values[0] or "").strip()
        if value:
            return value
    return ""


def _default_transport_for_protocol(protocol: str) -> str:
    value = str(protocol or "").strip().lower()
    if value in {"vless", "trojan", "vmess"}:
        return "tcp"
    if value in {"ss", "shadowsocks"}:
        return "tcp+udp"
    if value in {"hy2", "hysteria2", "hysteria"}:
        return "quic"
    return ""


def _default_security_for_protocol(protocol: str) -> str:
    value = str(protocol or "").strip().lower()
    if value == "trojan":
        return "tls"
    if value in {"hy2", "hysteria2", "hysteria"}:
        return "tls"
    return ""


def _transport_filter_text(transport: str, protocol: str = "") -> str:
    parts = [str(transport or "").strip().lower()]
    proto = str(protocol or "").strip().lower()
    if proto in {"hy2", "hysteria2", "hysteria"}:
        parts.extend(["quic", "udp"])
    unique: List[str] = []
    seen: set[str] = set()
    for item in parts:
        if not item or item in seen:
            continue
        seen.add(item)
        unique.append(item)
    return " ".join(unique)


def _node_fingerprint(value: Any) -> str:
    raw = str(value or "").strip().encode("utf-8", errors="replace")
    return hashlib.sha1(raw).hexdigest()[:16]


def _logical_json_node_name(value: Any) -> str:
    """Return the provider-facing identity used for JSON node de-duplication.

    HAPP-style JSON subscriptions identify profiles by ``remarks``.  Some
    providers nevertheless emit several generated outbounds with the same
    remarks (usually alternate endpoints of one profile).  Treating every
    generated outbound as a separate UI node makes a manually excluded profile
    return under a new key on the next refresh.
    """

    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _json_profile_identity_name(source: Dict[str, Any], name: Any) -> str:
    """Return a profile name only when it came from a JSON profile wrapper.

    A bare Xray outbound uses its own ``tag`` as the name.  Such arrays may
    legitimately contain several ``proxy`` outbounds, so they must retain the
    detailed endpoint fingerprint instead of being mistaken for one profile.
    Nested provider profiles have a parent ``remarks``/``name`` and normally a
    generated outbound tag (``proxy-1``), which gives us a reliable distinction
    without changing the existing iterator contract.
    """

    logical_name = _logical_json_node_name(name)
    if not logical_name:
        return ""
    source_tag = _logical_json_node_name(source.get("tag"))
    return "" if source_tag and source_tag == logical_name else logical_name


# Subscription providers commonly rotate per-device credentials and Reality
# camouflage values without changing the user-facing node.  They must remain
# in the generated outbound, but should not invalidate a manual exclusion.
VOLATILE_LINK_QUERY_KEYS = {"sid", "spx"}


def _stable_link_fingerprint_payload(raw: str, protocol: str, name: str) -> str:
    source = str(raw or "").strip()
    proto = str(protocol or "").strip().lower()
    node_name = str(name or "").strip()

    if proto == "vmess":
        try:
            payload = source[8:].strip().replace("-", "+").replace("_", "/")
            payload += "=" * (-len(payload) % 4)
            data = json.loads(base64.b64decode(payload.encode("utf-8")).decode("utf-8", errors="replace"))
            return json.dumps(
                {
                    "protocol": proto,
                    "name": node_name,
                    "data": data,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        except Exception:
            return source

    try:
        parsed = urlparse(source)
        query = parse_qs(parsed.query)
        normalized_query: Dict[str, List[str]] = {}
        for raw_key, values in sorted(query.items()):
            key = str(raw_key or "").strip().lower()
            if not key or key in VOLATILE_LINK_QUERY_KEYS:
                continue
            clean_values = [unquote(str(item or "").strip()) for item in values if str(item or "").strip()]
            if clean_values:
                normalized_query[key] = clean_values
        return json.dumps(
            {
                "protocol": proto,
                "name": node_name,
                "username": unquote(str(parsed.username or "").strip()),
                "password": unquote(str(parsed.password or "").strip()),
                "host": str(parsed.hostname or "").strip(),
                "port": parsed.port or "",
                "query": normalized_query,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except Exception:
        return source


def _build_node_detail(parts: Iterable[str]) -> str:
    out: List[str] = []
    for part in parts:
        text = str(part or "").strip()
        if text:
            out.append(text)
    return " · ".join(out[:4])


def _link_node_meta(link: str, index: int) -> Dict[str, Any]:
    raw = str(link or "").strip()
    protocol = _protocol_from_link(raw)
    name = str(_node_name_from_link(raw) or f"node{index + 1}").strip() or f"node{index + 1}"
    host = ""
    port: int | str = ""
    transport = _default_transport_for_protocol(protocol)
    security = _default_security_for_protocol(protocol)
    detail = ""

    if protocol == "vmess":
        try:
            payload = raw[8:].strip().replace("-", "+").replace("_", "/")
            payload += "=" * (-len(payload) % 4)
            data = json.loads(base64.b64decode(payload.encode("utf-8")).decode("utf-8", errors="replace"))
            host = str(data.get("add") or "").strip()
            port = str(data.get("port") or "").strip()
            name = str(data.get("ps") or name).strip() or name
            transport = str(data.get("net") or transport or "").strip().lower() or transport
            security = str(data.get("security") or data.get("tls") or security or "").strip().lower() or security
            path = str(data.get("path") or "").strip()
            host_header = str(data.get("host") or "").strip()
            detail = _build_node_detail(
                [
                    f"path={path}" if path else "",
                    f"host={host_header}" if host_header and host_header != host else "",
                ]
            )
        except Exception:
            pass
    else:
        try:
            parsed = urlparse(raw)
            host = str(parsed.hostname or "").strip()
            try:
                port = parsed.port or ""
            except Exception:
                port = ""
            qs = parse_qs(parsed.query)
            transport = _first_qs_value(qs, "type", "network") or transport
            security = _first_qs_value(qs, "security", "tls") or security
            path = _first_qs_value(qs, "path")
            service = _first_qs_value(qs, "serviceName")
            host_header = _first_qs_value(qs, "host")
            mode = _first_qs_value(qs, "mode")
            sni = _first_qs_value(qs, "sni")
            detail = _build_node_detail(
                [
                    f"path={unquote(path)}" if path else "",
                    f"service={service}" if service else "",
                    f"host={unquote(host_header)}" if host_header and unquote(host_header) != host else "",
                    f"sni={sni}" if sni and sni != host else "",
                    f"mode={mode}" if mode else "",
                ]
            )
        except Exception:
            pass

    return {
        "key": _node_fingerprint(_stable_link_fingerprint_payload(raw, protocol, name)),
        "name": name,
        "protocol": protocol,
        "transport": str(transport or "").strip().lower(),
        "security": str(security or "").strip().lower(),
        "host": host,
        "port": port,
        "detail": detail,
        "source_format": "links",
    }


def _extract_outbound_endpoint(source: Dict[str, Any]) -> Tuple[str, int | str]:
    settings = source.get("settings") if isinstance(source.get("settings"), dict) else {}
    if isinstance(settings.get("vnext"), list) and settings["vnext"]:
        first = settings["vnext"][0] if isinstance(settings["vnext"][0], dict) else {}
        return str(first.get("address") or "").strip(), first.get("port") or ""
    if isinstance(settings.get("servers"), list) and settings["servers"]:
        first = settings["servers"][0] if isinstance(settings["servers"][0], dict) else {}
        return str(first.get("address") or "").strip(), first.get("port") or ""
    host = str(source.get("server") or source.get("address") or settings.get("address") or "").strip()
    port = source.get("server_port") or source.get("port") or settings.get("port") or ""
    return host, port


def _extract_outbound_sni(stream: Dict[str, Any]) -> str:
    for settings_key in ("realitySettings", "tlsSettings", "xtlsSettings"):
        settings = stream.get(settings_key) if isinstance(stream.get(settings_key), dict) else {}
        value = settings.get("serverName") or settings.get("server_name") or settings.get("sni")
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _json_outbound_node_meta(source: Dict[str, Any], name_hint: str, index: int) -> Dict[str, Any]:
    protocol = str(source.get("protocol") or "").strip().lower()
    stream = source.get("streamSettings") if isinstance(source.get("streamSettings"), dict) else {}
    transport = str(stream.get("network") or _default_transport_for_protocol(protocol) or "").strip().lower()
    security = str(stream.get("security") or _default_security_for_protocol(protocol) or "").strip().lower()
    host, port = _extract_outbound_endpoint(source)
    sni = _extract_outbound_sni(stream)
    name = str(name_hint or source.get("tag") or host or protocol or f"node{index + 1}").strip() or f"node{index + 1}"

    path = ""
    service = ""
    host_header = ""
    if transport == "ws" and isinstance(stream.get("wsSettings"), dict):
        ws = stream["wsSettings"]
        path = str(ws.get("path") or "").strip()
        host_header = read_websocket_host(ws)
    elif transport == "grpc" and isinstance(stream.get("grpcSettings"), dict):
        grpc = stream["grpcSettings"]
        service = str(grpc.get("serviceName") or "").strip()
        host_header = str(grpc.get("authority") or "").strip()
    elif transport == "httpupgrade" and isinstance(stream.get("httpupgradeSettings"), dict):
        httpup = stream["httpupgradeSettings"]
        path = str(httpup.get("path") or "").strip()
        host_header = str(httpup.get("host") or "").strip()
    elif transport == "xhttp" and isinstance(stream.get("xhttpSettings"), dict):
        xhttp = stream["xhttpSettings"]
        path = str(xhttp.get("path") or "").strip()
        host_header = str(xhttp.get("host") or "").strip()

    detail = _build_node_detail(
        [
            f"path={path}" if path else "",
            f"service={service}" if service else "",
            f"host={host_header}" if host_header and host_header != host else "",
            f"sni={sni}" if sni and sni not in {host, host_header} else "",
        ]
    )

    # Provider JSON often changes the generated outbound tag on every request
    # (and some providers rotate Xray's client fingerprint as well).  Neither
    # value identifies the server the user is curating, so including them in
    # the node key makes a saved manual exclusion stop matching after refresh.
    # Keep the full outbound in the generated file, but derive the UI key from
    # a copy with those volatile fields removed.
    try:
        identity_source = copy.deepcopy(source)
        identity_source.pop("tag", None)
        identity_reality = (
            identity_source.get("streamSettings", {}).get("realitySettings")
            if isinstance(identity_source.get("streamSettings"), dict)
            else None
        )
        if isinstance(identity_reality, dict):
            for volatile_key in ("fingerprint", "serverName", "server_name", "publicKey", "public_key", "shortId", "short_id", "spiderX", "spider_x"):
                identity_reality.pop(volatile_key, None)
        for tls_key in ("tlsSettings", "tls_settings"):
            identity_tls = (
                identity_source.get("streamSettings", {}).get(tls_key)
                if isinstance(identity_source.get("streamSettings"), dict)
                else None
            )
            if isinstance(identity_tls, dict):
                identity_tls.pop("serverName", None)
                identity_tls.pop("server_name", None)
        identity_settings = identity_source.get("settings")
        if isinstance(identity_settings, dict):
            # Per-device subscriptions may rotate UUID/password credentials
            # while keeping the same endpoint and profile.  Credentials are
            # needed in the generated outbound, but are not useful as the
            # identity of a node the user manually excluded.
            for collection_name in ("vnext", "servers"):
                collection = identity_settings.get(collection_name)
                if not isinstance(collection, list):
                    continue
                for server in collection:
                    if not isinstance(server, dict):
                        continue
                    users = server.get("users")
                    if isinstance(users, list):
                        for user in users:
                            if isinstance(user, dict):
                                user.pop("id", None)
                                user.pop("email", None)
                    server.pop("password", None)
                    server.pop("email", None)
        fingerprint_payload = json.dumps(
            {
                "name": name,
                "source": identity_source,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except Exception:
        # Keep malformed/custom dict-like objects usable.  The endpoint fields
        # are already normalized above and are a safer fallback than the
        # provider's volatile tag.
        fingerprint_payload = f"{protocol}|{name}|{host}|{port}|{transport}|{security}|{sni}|{detail}"

    # A JSON profile may contain several fallback outbounds.  HAPP exposes the
    # profile once, so its exclusion/latency key must not depend on whichever
    # fallback happened to be first (or on a rotated endpoint).  Keep the
    # detailed source fingerprint as a fallback for nameless custom objects.
    logical_name = _json_profile_identity_name(source, name)
    node_key = (
        _node_fingerprint("xray-json-profile|" + logical_name)
        if logical_name
        else _node_fingerprint(fingerprint_payload)
    )

    return {
        "key": node_key,
        "name": name,
        "protocol": protocol,
        "transport": transport,
        "security": security,
        "host": host,
        "port": port,
        "sni": sni,
        "detail": detail,
        "source_format": "xray-json",
    }


def _protocol_from_link(link: str) -> str:
    match = re.match(r"^([a-z0-9+.-]+)://", str(link or "").strip(), re.IGNORECASE)
    return str(match.group(1) or "").strip().lower() if match else ""


def _protocol_filter_text(protocol: Any) -> str:
    value = str(protocol or "").strip().lower()
    if value in {"ss", "shadowsocks"}:
        return "ss shadowsocks"
    if value in {"hy2", "hysteria2", "hysteria"}:
        return "hy2 hysteria2 hysteria"
    return value


def _subscription_filter_reasons(
    *,
    key: str,
    node_name: str,
    protocol: str,
    transport: str,
    name_filter: re.Pattern[str] | None,
    type_filter: re.Pattern[str] | None,
    transport_filter: re.Pattern[str] | None,
    excluded_node_keys: set[str] | None = None,
) -> List[str]:
    reasons: List[str] = []
    excluded = excluded_node_keys or set()
    if key and key in excluded:
        reasons.append("manual")
    if name_filter and not name_filter.search(str(node_name or "")):
        reasons.append("name")
    if type_filter and not type_filter.search(_protocol_filter_text(protocol)):
        reasons.append("type")
    if transport_filter and not transport_filter.search(_transport_filter_text(transport, protocol)):
        reasons.append("transport")
    return reasons


def _node_selection_name(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    return str(node.get("name") or "").strip()


def _extend_manual_selection_exclusions_for_new_nodes(
    sub: Dict[str, Any],
    excluded_node_keys: List[str],
    nodes: List[Dict[str, Any]],
) -> Tuple[List[str], int]:
    """Keep a heavily curated manual selection from silently widening.

    Manual exclusions can represent two different intentions: hiding a few bad
    nodes from a broad subscription, or keeping only a small allow-list from a
    large provider catalog. When the saved state looks like the latter, new
    provider nodes that pass regex filters should stay excluded until the user
    explicitly restores them in the modal.
    """
    excluded = _clean_string_list(excluded_node_keys)
    if not excluded:
        return excluded, 0

    previous_nodes = _normalize_last_nodes(sub.get("last_nodes"))
    previous_enabled = [node for node in previous_nodes if str(node.get("tag") or "").strip()]
    if not previous_enabled:
        return excluded, 0

    if len(excluded) < len(previous_enabled):
        return excluded, 0

    known_keys = {str(node.get("key") or "").strip() for node in previous_nodes if str(node.get("key") or "").strip()}
    previous_enabled_names = {_node_selection_name(node) for node in previous_enabled if _node_selection_name(node)}
    excluded_set = set(excluded)
    additions: List[str] = []

    for node in _normalize_last_nodes(nodes):
        key = str(node.get("key") or "").strip()
        if not key or key in excluded_set or key in known_keys:
            continue
        if not str(node.get("tag") or "").strip():
            continue
        if _node_selection_name(node) in previous_enabled_names:
            continue
        additions.append(key)
        excluded_set.add(key)

    if not additions:
        return excluded, 0
    return _clean_string_list(excluded + additions), len(additions)


def _clean_node_name(name: str, fallback: str) -> str:
    out: List[str] = []
    for ch in str(name or ""):
        if ch.isalnum() or ch in {" ", "_", "-", ".", ":"}:
            out.append(ch)
    value = "".join(out)
    value = re.sub(r"\s+", " ", value).strip()
    value = value.replace(" ", "_")
    value = re.sub(r"[_-]{2,}", "_", value)
    value = value.strip("_.:-")
    if not value:
        value = fallback
    return value[:_NODE_NAME_MAX_LEN].strip("_.:-") or fallback


def _unique_tag(prefix: str, node: str, used: set[str]) -> str:
    prefix_part = str(prefix or "").strip("_.:-") or "sub"
    node_part = str(node or "").strip("_.:-") or "sub"

    overflow = len(prefix_part) + len(_TAG_SEPARATOR) + len(node_part) - _TAG_MAX_LEN
    if overflow > 0:
        budget = max(1, len(prefix_part) - overflow)
        prefix_part = prefix_part[:budget].strip("_.:-") or "sub"

    tag = f"{prefix_part}{_TAG_SEPARATOR}{node_part}"[:_TAG_MAX_LEN].strip("_.:-") or "sub"
    if tag.lower() in RESERVED_TAGS:
        tag = tag + "_sub"
    if tag not in used:
        used.add(tag)
        return tag

    root = tag[: _TAG_MAX_LEN - 6].strip("_.:-") or "sub"
    idx = 2
    while True:
        cand = f"{root}-{idx}"[:_TAG_MAX_LEN].strip("_.:-")
        if cand not in used:
            used.add(cand)
            return cand
        idx += 1


_VLESS_LOCAL_NETWORKS = tuple(map(ipaddress.ip_network, (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
)))
_VLESS_CLEAR_IP_ERROR = "VLESS без TLS, REALITY или шифрования разрешён Xray только для локальных IP-адресов."


def _validate_subscription_transport(outbound: Dict[str, Any]) -> None:
    if outbound.get("protocol") != "vless":
        return
    if (outbound.get("streamSettings") or {}).get("security") not in (None, "", "none"):
        return
    settings = outbound.get("settings") or {}
    if settings.get("encryption") not in (None, "", "none"):
        return
    try:
        address = ipaddress.ip_address(str(settings.get("address") or "").strip("[]"))
    except ValueError:
        # Xray classifies domain names using its installed geodata.
        return
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if not (address.is_loopback or address.is_link_local or any(address in network for network in _VLESS_LOCAL_NETWORKS)):
        raise ValueError(_VLESS_CLEAR_IP_ERROR)


def _subscription_transport_warnings(errors: List[Dict[str, Any]]) -> List[str]:
    rejected = sum(item["error"] == _VLESS_CLEAR_IP_ERROR for item in errors)
    return [f"Пропущено несовместимых записей VLESS: {rejected}. {_VLESS_CLEAR_IP_ERROR}"] if rejected else []


def build_subscription_outbounds(
    links: List[str],
    *,
    tag_prefix: str,
    name_filter: str = "",
    type_filter: str = "",
    transport_filter: str = "",
    excluded_node_keys: List[str] | None = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    prefix = _clean_tag_prefix(tag_prefix, "sub")
    name_pattern = _compile_regex_filter(name_filter, "фильтра имени")
    type_pattern = _compile_regex_filter(type_filter, "фильтра типа")
    transport_pattern = _compile_regex_filter(transport_filter, "фильтра транспорта")
    excluded_keys = {str(item or "").strip() for item in (excluded_node_keys or []) if str(item or "").strip()}
    # Short IDs and spider paths commonly rotate for the same named node, so
    # keep their stable-key collapse for exclusion continuity. SNI, public keys
    # and fingerprints remain part of the key because they change behaviour.
    # A second pass below removes only byte-equivalent generated outbounds.
    candidates: List[Tuple[str, Dict[str, Any]]] = []
    seen_node_keys: set[str] = set()
    for idx, link in enumerate(links or []):
        meta = _link_node_meta(link, idx)
        key = str(meta.get("key") or "").strip()
        if key and key in seen_node_keys:
            continue
        if key:
            seen_node_keys.add(key)
        candidates.append((link, meta))
    source_count = len(candidates)
    filtered_links: List[Tuple[str, Dict[str, Any], int]] = []
    preview_nodes: List[Dict[str, Any]] = []
    for link, meta in candidates:
        reasons = _subscription_filter_reasons(
            key=str(meta.get("key") or ""),
            node_name=str(meta.get("name") or ""),
            protocol=str(meta.get("protocol") or ""),
            transport=str(meta.get("transport") or ""),
            name_filter=name_pattern,
            type_filter=type_pattern,
            transport_filter=transport_pattern,
            excluded_node_keys=excluded_keys,
        )
        preview_idx = len(preview_nodes)
        preview_nodes.append(dict(meta))
        if reasons:
            continue
        filtered_links.append((link, meta, preview_idx))

    outbounds: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    used: set[str] = set()
    runtime_identities: set[str] = set()
    duplicate_preview_indices: set[int] = set()

    for idx, (link, meta, preview_idx) in enumerate(filtered_links):
        node = _clean_node_name(str(meta.get("name") or ""), f"node{idx + 1}")
        tag = _unique_tag(prefix, node, used)
        try:
            outbound = build_proxy_outbound_from_link(link, tag)
            _validate_subscription_transport(outbound)
            runtime_identity = _outbound_identity_without_tag(outbound)
            if runtime_identity in runtime_identities:
                duplicate_preview_indices.add(preview_idx)
                continue
            runtime_identities.add(runtime_identity)
            outbounds.append(outbound)
            preview_nodes[preview_idx]["tag"] = tag
        except Exception as exc:
            errors.append({"idx": idx, "tag": tag, "error": str(exc)})

    return outbounds, errors, {
        "source_count": source_count,
        "filtered_out_count": max(0, source_count - len(filtered_links)),
        "deduplicated_count": len(duplicate_preview_indices),
        "warnings": _subscription_transport_warnings(errors),
        "nodes": [item for index, item in enumerate(preview_nodes) if index not in duplicate_preview_indices],
    }


def build_subscription_json_outbounds(
    body: str,
    *,
    tag_prefix: str,
    name_filter: str = "",
    type_filter: str = "",
    transport_filter: str = "",
    excluded_node_keys: List[str] | None = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    obj = _load_subscription_json(body)
    if obj is None:
        return [], [], {"source_count": 0, "filtered_out_count": 0, "nodes": []}

    prefix = _clean_tag_prefix(tag_prefix, "sub")
    name_pattern = _compile_regex_filter(name_filter, "фильтра имени")
    type_pattern = _compile_regex_filter(type_filter, "фильтра типа")
    transport_pattern = _compile_regex_filter(transport_filter, "фильтра транспорта")
    excluded_keys = {str(item or "").strip() for item in (excluded_node_keys or []) if str(item or "").strip()}
    candidates: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    seen_logical_names: set[str] = set()
    structured_profiles: List[str] = []
    for idx, (source, name_hint) in enumerate(
        _iter_subscription_json_proxy_outbounds(obj, structured_profiles=structured_profiles)
    ):
        meta = _json_outbound_node_meta(source, name_hint, idx)
        logical_name = _json_profile_identity_name(source, meta.get("name"))
        if logical_name and logical_name in seen_logical_names:
            continue
        if logical_name:
            seen_logical_names.add(logical_name)
        candidates.append((source, meta))
    source_count = len(candidates) + len(structured_profiles)
    filtered_candidates: List[Tuple[Dict[str, Any], Dict[str, Any], int]] = []
    preview_nodes: List[Dict[str, Any]] = []
    for source, meta in candidates:
        reasons = _subscription_filter_reasons(
            key=str(meta.get("key") or ""),
            node_name=str(meta.get("name") or ""),
            protocol=str(meta.get("protocol") or ""),
            transport=str(meta.get("transport") or ""),
            name_filter=name_pattern,
            type_filter=type_pattern,
            transport_filter=transport_pattern,
            excluded_node_keys=excluded_keys,
        )
        preview_idx = len(preview_nodes)
        preview_nodes.append(dict(meta))
        if reasons:
            continue
        filtered_candidates.append((source, meta, preview_idx))

    outbounds: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = [
        {"tag": name, "error": _STRUCTURED_XRAY_MESSAGE} for name in structured_profiles
    ]
    used: set[str] = set()

    for idx, (source, meta, preview_idx) in enumerate(filtered_candidates):
        protocol = str(source.get("protocol") or "node").strip() or "node"
        fallback = f"node{idx + 1}"
        node = _clean_node_name(str(meta.get("name") or protocol), fallback)
        tag = _unique_tag(prefix, node, used)
        try:
            outbound = copy.deepcopy(source)
            outbound = normalize_websocket_host(flatten_proxy_outbound(outbound))
            _validate_subscription_transport(outbound)
            stream_settings = outbound.get("streamSettings") if isinstance(outbound.get("streamSettings"), dict) else None
            xhttp_settings = stream_settings.get("xhttpSettings") if isinstance(stream_settings, dict) and isinstance(stream_settings.get("xhttpSettings"), dict) else None
            if isinstance(xhttp_settings, dict):
                normalized_mode = _normalize_xhttp_mode_value(xhttp_settings.get("mode"))
                if normalized_mode is None:
                    xhttp_settings.pop("mode", None)
                else:
                    xhttp_settings["mode"] = normalized_mode
            outbound["tag"] = tag
            outbounds.append(outbound)
            preview_nodes[preview_idx]["tag"] = tag
        except Exception as exc:
            errors.append({"idx": idx, "tag": tag, "error": str(exc)})

    return outbounds, errors, {
        "source_count": source_count,
        "filtered_out_count": max(0, len(candidates) - len(filtered_candidates)),
        "warnings": ([_STRUCTURED_XRAY_MESSAGE] if structured_profiles else []) + _subscription_transport_warnings(errors),
        "nodes": preview_nodes,
    }


def _placeholder_subscription_stats(links: List[str]) -> Dict[str, Any]:
    count = len([item for item in (links or []) if str(item or "").strip()])
    return {"source_count": count, "filtered_out_count": count, "nodes": []}


def _content_hash(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _subscription_outbound_compare_key(item: Any) -> Tuple[str, str]:
    tag = str(item.get("tag") or "").strip() if isinstance(item, dict) else ""
    try:
        payload = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except Exception:
        payload = str(item)
    return tag, payload


def _canonical_subscription_output_for_compare(obj: Any) -> Any:
    data = copy.deepcopy(obj)
    if isinstance(data, dict) and isinstance(data.get("outbounds"), list):
        data["outbounds"] = sorted(data["outbounds"], key=_subscription_outbound_compare_key)
    return data


def _subscription_output_hash(obj: Any) -> str:
    return _content_hash(_canonical_subscription_output_for_compare(obj))


def _subscription_outbounds_from_obj(obj: Any) -> List[Dict[str, Any]]:
    raw = obj.get("outbounds") if isinstance(obj, dict) else obj if isinstance(obj, list) else []
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _load_subscription_output_obj(path: str) -> Dict[str, Any] | None:
    obj = _read_json_file(path, None)
    if isinstance(obj, dict) and isinstance(obj.get("outbounds"), list):
        return obj
    if isinstance(obj, list):
        return {"outbounds": obj}
    return None


def _outbound_hash_without_tag(obj: Any) -> str:
    data = copy.deepcopy(obj) if isinstance(obj, dict) else obj
    if isinstance(data, dict):
        data.pop("tag", None)
    return _content_hash(data)


def _subscription_node_key_by_tag(nodes: Iterable[Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for item in nodes:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        tag = str(item.get("tag") or "").strip()
        if key and tag and tag not in out:
            out[tag] = key
    return out


def _subscription_node_identity(node: Any) -> Tuple[str, ...]:
    """Return the stable, user-visible identity used to migrate old keys.

    Older releases hashed the complete JSON outbound, including provider tags
    and volatile Reality fingerprints.  The current key deliberately omits
    those fields, but existing state can still contain the old hash.  The
    normalized metadata retained in ``last_nodes`` is enough to carry such an
    exclusion forward when the endpoint itself did not change.
    """

    item = node if isinstance(node, dict) else {}
    detail_parts = [
        part.strip()
        for part in str(item.get("detail") or "").split(" · ")
        if part.strip() and not part.strip().lower().startswith("sni=")
    ]
    return tuple(
        (
            " · ".join(detail_parts).lower()
            if field == "detail"
            else str(item.get(field) or "").strip().lower()
            if field not in {"port", "sni"}
            else str(item.get(field) or "").strip()
        )
        for field in (
            "name",
            "protocol",
            "transport",
            "security",
            "host",
            "port",
            "detail",
        )
    )


def _remap_subscription_excluded_keys(
    previous_nodes: Iterable[Any],
    excluded_node_keys: Iterable[Any],
    current_nodes: Iterable[Any],
) -> Tuple[List[str], int]:
    """Migrate exclusions written by the pre-stable JSON node key algorithm."""

    previous_by_key = {
        str(node.get("key") or "").strip(): _subscription_node_identity(node)
        for node in previous_nodes
        if isinstance(node, dict) and str(node.get("key") or "").strip()
    }
    current_by_identity: Dict[Tuple[str, ...], List[str]] = {}
    current_by_logical_name: Dict[str, List[str]] = {}
    current_keys: set[str] = set()
    for node in current_nodes:
        if not isinstance(node, dict):
            continue
        key = str(node.get("key") or "").strip()
        if not key:
            continue
        current_keys.add(key)
        current_by_identity.setdefault(_subscription_node_identity(node), []).append(key)
        logical_name = _logical_json_node_name(node.get("name"))
        if logical_name:
            current_by_logical_name.setdefault(logical_name, []).append(key)

    previous_by_key_node = {
        str(node.get("key") or "").strip(): node
        for node in previous_nodes
        if isinstance(node, dict) and str(node.get("key") or "").strip()
    }

    migrated = 0
    result: List[str] = []
    seen: set[str] = set()
    for raw_key in excluded_node_keys:
        key = str(raw_key or "").strip()
        if not key:
            continue
        replacement = key
        if key not in current_keys:
            candidates = current_by_identity.get(previous_by_key.get(key, ()), [])
            if not candidates:
                # JSON profiles can expose several fallback outbounds under
                # one ``remarks`` value.  Older state may have stored a key
                # for any of those fallbacks, while the current parser keeps
                # only one logical profile.  The name match is intentionally
                # accepted only when it resolves to one current node; link
                # subscriptions with genuinely distinct same-name nodes stay
                # ambiguous and retain their old exclusion key.
                previous_node = previous_by_key_node.get(key) or {}
                previous_name = _logical_json_node_name(previous_node.get("name"))
                name_candidates = current_by_logical_name.get(previous_name, [])
                if len(name_candidates) == 1:
                    candidates = name_candidates
            # Ambiguous duplicate outbounds are intentionally left untouched;
            # silently excluding the wrong duplicate is worse than asking the
            # user to select it once again.
            if len(candidates) == 1:
                replacement = candidates[0]
                migrated += 1
        if replacement not in seen:
            seen.add(replacement)
            result.append(replacement)
    return result, migrated


def _subscription_generated_baselines(outbounds: List[Dict[str, Any]], nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    key_by_tag = _subscription_node_key_by_tag(nodes)
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for outbound in outbounds:
        tag = str(outbound.get("tag") or "").strip()
        key = key_by_tag.get(tag, "")
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"key": key, "outbound": copy.deepcopy(outbound)})
    return out


def _unique_outbound_hash_to_key(baselines_by_key: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    buckets: Dict[str, List[str]] = {}
    for key, outbound in baselines_by_key.items():
        buckets.setdefault(_outbound_hash_without_tag(outbound), []).append(key)
    return {hash_value: keys[0] for hash_value, keys in buckets.items() if len(keys) == 1}


def _merge_user_json_value(baseline: Any, current: Any, generated: Any) -> Any:
    if current == baseline:
        return copy.deepcopy(generated)
    if generated == baseline or current == generated:
        return copy.deepcopy(current)
    if isinstance(baseline, dict) and isinstance(current, dict) and isinstance(generated, dict):
        result: Dict[str, Any] = {}
        keys = list(generated.keys()) + [key for key in current.keys() if key not in generated]
        for key in keys:
            has_baseline = key in baseline
            has_current = key in current
            has_generated = key in generated
            if not has_current:
                if has_baseline:
                    continue
                if has_generated:
                    result[key] = copy.deepcopy(generated[key])
                continue
            if not has_baseline:
                result[key] = copy.deepcopy(current[key])
                continue
            if not has_generated:
                if current[key] != baseline[key]:
                    result[key] = copy.deepcopy(current[key])
                continue
            result[key] = _merge_user_json_value(baseline[key], current[key], generated[key])
        return result
    return copy.deepcopy(current)


def _collect_subscription_manual_overrides(
    sub: Dict[str, Any],
    output_path: str,
    generated_outbounds: List[Dict[str, Any]],
    preview_nodes: List[Dict[str, Any]],
) -> Dict[str, Any]:
    current_obj = _load_subscription_output_obj(output_path)
    if current_obj is None:
        return {"current_by_key": {}, "deleted_node_keys": [], "baseline_by_key": {}, "current_hash": ""}

    current_hash = _subscription_output_hash(current_obj)
    stored_baselines = _normalize_generated_outbound_baselines(sub.get("last_generated_outbounds"))
    if not stored_baselines:
        last_hash = str(sub.get("last_hash") or "").strip()
        if last_hash and current_hash == last_hash:
            return {"current_by_key": {}, "deleted_node_keys": [], "baseline_by_key": {}, "current_hash": current_hash}
        stored_baselines = _subscription_generated_baselines(generated_outbounds, preview_nodes)

    baseline_by_key = {
        str(item.get("key") or "").strip(): copy.deepcopy(item.get("outbound"))
        for item in stored_baselines
        if str(item.get("key") or "").strip() and isinstance(item.get("outbound"), dict)
    }
    if not baseline_by_key:
        return {"current_by_key": {}, "deleted_node_keys": [], "baseline_by_key": {}, "current_hash": current_hash}

    key_by_tag = _subscription_node_key_by_tag(sub.get("last_nodes") or [])
    for key, outbound in baseline_by_key.items():
        tag = str(outbound.get("tag") or "").strip()
        if tag and tag not in key_by_tag:
            key_by_tag[tag] = key

    key_by_hash_without_tag = _unique_outbound_hash_to_key(baseline_by_key)
    current_by_key: Dict[str, Dict[str, Any]] = {}
    used_keys: set[str] = set()
    for outbound in _subscription_outbounds_from_obj(current_obj):
        tag = str(outbound.get("tag") or "").strip()
        key = key_by_tag.get(tag, "")
        if not key:
            key = key_by_hash_without_tag.get(_outbound_hash_without_tag(outbound), "")
        if not key or key in used_keys or key not in baseline_by_key:
            continue
        used_keys.add(key)
        current_by_key[key] = copy.deepcopy(outbound)

    current_source_keys = {
        str(item.get("key") or "").strip()
        for item in preview_nodes
        if isinstance(item, dict) and str(item.get("key") or "").strip()
    }
    previous_active_keys = {
        str(item.get("key") or "").strip()
        for item in _normalize_last_nodes(sub.get("last_nodes"))
        if str(item.get("key") or "").strip() and str(item.get("tag") or "").strip()
    }
    deleted_node_keys = [
        key
        for key in previous_active_keys
        if key in current_source_keys and key in baseline_by_key and key not in current_by_key
    ]

    return {
        "current_by_key": current_by_key,
        "deleted_node_keys": deleted_node_keys,
        "baseline_by_key": baseline_by_key,
        "current_hash": current_hash,
    }


def _apply_subscription_manual_overrides(
    generated_outbounds: List[Dict[str, Any]],
    preview_nodes: List[Dict[str, Any]],
    overrides: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], int]:
    current_by_key = overrides.get("current_by_key") if isinstance(overrides, dict) else {}
    baseline_by_key = overrides.get("baseline_by_key") if isinstance(overrides, dict) else {}
    if not isinstance(current_by_key, dict) or not isinstance(baseline_by_key, dict) or not current_by_key:
        return generated_outbounds, 0

    key_by_tag = _subscription_node_key_by_tag(preview_nodes)
    final_tag_by_key: Dict[str, str] = {}
    merged_count = 0
    out: List[Dict[str, Any]] = []
    for outbound in generated_outbounds:
        tag = str(outbound.get("tag") or "").strip()
        key = key_by_tag.get(tag, "")
        current = current_by_key.get(key)
        baseline = baseline_by_key.get(key)
        if isinstance(current, dict) and isinstance(baseline, dict):
            merged = _merge_user_json_value(
                normalize_websocket_host(flatten_proxy_outbound(baseline)),
                normalize_websocket_host(flatten_proxy_outbound(current)),
                outbound,
            )
            if merged != outbound:
                merged_count += 1
        else:
            merged = copy.deepcopy(outbound)
        final_tag = str(merged.get("tag") or "").strip() if isinstance(merged, dict) else ""
        if key and final_tag:
            final_tag_by_key[key] = final_tag
        out.append(merged)

    if final_tag_by_key:
        for node in preview_nodes:
            if not isinstance(node, dict):
                continue
            key = str(node.get("key") or "").strip()
            if key in final_tag_by_key:
                node["tag"] = final_tag_by_key[key]
    return out, merged_count


def _jsonc_semantically_matches_subscription_output(text: str, obj: Any) -> bool:
    parsed = _load_jsonc_text(text)
    if parsed is None:
        return False
    return _subscription_output_hash(parsed) == _subscription_output_hash(obj)


def _subscription_output_snapshot(snapshot: SnapshotCallback | None) -> SnapshotCallback | None:
    """Copies in ``configs/backups`` are not made by subscription operations.

    That catalogue keeps the previous version of a file the owner edited by
    hand.  A subscription operation has its own way back: the operation guard
    restores every touched file when the result does not pass ``xray -test``
    or the restart fails, and the displacement journal returns what the panel
    took out of the owner's files.  A copy per operation only piled up next to
    the owner's own restore points and rewrote router flash on every change.

    ``XKEEN_SUBSCRIPTIONS_SNAPSHOT=1`` brings the copies back.
    """
    if snapshot is None:
        return None
    if not env_flag("XKEEN_SUBSCRIPTIONS_SNAPSHOT", False):
        return None
    return snapshot


def _write_subscription_output_if_changed(path: str, obj: Any, *, snapshot: SnapshotCallback | None = None) -> bool:
    snapshot = _subscription_output_snapshot(snapshot)
    new_text = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    try:
        old_text = load_text(path, default=None)
        if old_text == new_text:
            return False
        if isinstance(old_text, str):
            try:
                old_obj = json.loads(old_text)
            except Exception:
                old_obj = None
            if old_obj is not None and _subscription_output_hash(old_obj) == _subscription_output_hash(obj):
                return False
    except Exception:
        pass
    if snapshot and os.path.exists(path):
        snapshot(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    _atomic_write_text(path, new_text)
    return True


def _write_json_if_changed(path: str, obj: Any, *, snapshot: SnapshotCallback | None = None) -> bool:
    snapshot = _subscription_output_snapshot(snapshot)
    new_text = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    try:
        if load_text(path, default=None) == new_text:
            return False
    except Exception:
        pass
    if snapshot and os.path.exists(path):
        snapshot(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    _atomic_write_text(path, new_text)
    return True


def _write_text_if_changed(path: str, text: str, *, snapshot: SnapshotCallback | None = None) -> bool:
    snapshot = _subscription_output_snapshot(snapshot)
    next_text = str(text or "")
    try:
        if load_text(path, default=None) == next_text:
            return False
    except Exception:
        pass
    if snapshot and os.path.exists(path):
        snapshot(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    _atomic_write_text(path, next_text)
    return True


def _remove_file_if_exists(path: str, *, snapshot: SnapshotCallback | None = None) -> bool:
    snapshot = _subscription_output_snapshot(snapshot)
    try:
        if not os.path.isfile(path):
            return False
    except Exception:
        return False
    try:
        if snapshot:
            snapshot(path)
    except Exception:
        pass
    try:
        os.remove(path)
        return True
    except Exception:
        return False


def _disabled_config_path(path: str) -> str:
    return str(path or "") + ".disable"


def paused_store_dir(ui_state_dir: str) -> str:
    """Где лежат узлы приостановленных подписок.

    В каталоге состояния панели, а не рядом с конфигами: там их не видит ядро
    и не сотрёшь вместе с конфигами из файлового менеджера.
    """
    return os.path.join(str(ui_state_dir or "/opt/etc/xkeen-ui"), PAUSED_STORE_DIRNAME)


def protected_state_paths(ui_state_dir: str) -> List[Tuple[str, bool]]:
    """Что файловому менеджеру панели нельзя удалять: путь и «вместе с содержимым»."""
    root = str(ui_state_dir or "/opt/etc/xkeen-ui")
    return [
        (root, False),
        (subscription_state_path(root), False),
        (os.path.dirname(paused_store_dir(root)), True),
    ]


def ensure_paused_store_dir(ui_state_dir: str) -> str:
    # Слепок операции запоминает каталог целиком, поэтому каталог должен быть
    # на месте ещё до первой паузы -- иначе откат не уберёт отложенное.
    path = paused_store_dir(ui_state_dir)
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return ""
    return path


def _paused_store_path(ui_state_dir: str, output_path: str) -> str:
    return os.path.join(paused_store_dir(ui_state_dir), os.path.basename(str(output_path or "")))


def _legacy_paused_config_path(path: str) -> str:
    # Прежние версии откладывали узлы рядом с конфигами, меняя окончание.
    return str(path or "") + ".paused"


def adopt_legacy_paused_files(ui_state_dir: str, xray_configs_dir: str) -> int:
    """Перенести узлы, которые пауза прежней версии оставила рядом с конфигами."""
    moved = 0
    for sub in list_subscriptions(ui_state_dir):
        output_path = _subscription_output_path(xray_configs_dir, sub)
        legacy = _legacy_paused_config_path(output_path)
        if not os.path.isfile(legacy):
            continue
        target = _paused_store_path(ui_state_dir, output_path)
        try:
            if os.path.isfile(target):
                os.remove(legacy)
                continue
            if _move_config_file(legacy, target):
                moved += 1
        except Exception as exc:
            _log("warning", "xray subscriptions: paused nodes not moved", file=os.path.basename(legacy), error=str(exc))
    return moved


def _remove_config_snapshot_for_path(xray_configs_dir: str, path: str) -> bool:
    """Remove the rollback snapshot for a config path from configs/backups."""
    try:
        basename = os.path.basename(str(path or ""))
    except Exception:
        basename = ""
    if not basename or "/" in basename or "\\" in basename:
        return False
    backup_dir = os.path.join(str(xray_configs_dir or ""), "backups")
    try:
        backup_dir_real = os.path.realpath(backup_dir)
        candidate = os.path.realpath(os.path.join(backup_dir_real, basename))
        if candidate == backup_dir_real or not candidate.startswith(backup_dir_real + os.sep):
            return False
        if not os.path.isfile(candidate):
            return False
        os.remove(candidate)
        return True
    except Exception:
        return False


def _remove_config_snapshots_for_paths(xray_configs_dir: str, paths: Iterable[str]) -> List[str]:
    removed: List[str] = []
    seen: set[str] = set()
    for path in paths:
        try:
            basename = os.path.basename(str(path or ""))
        except Exception:
            basename = ""
        if not basename or basename in seen:
            continue
        seen.add(basename)
        if _remove_config_snapshot_for_path(xray_configs_dir, path):
            removed.append(basename)
    return removed


def _restore_managed_file_baseline(
    xray_configs_dir: str,
    baseline: Dict[str, Any],
    *,
    default_name: str,
    snapshot: SnapshotCallback | None = None,
) -> bool:
    path = _config_fragment_path(xray_configs_dir, baseline.get("path") or default_name)
    changed = False
    if baseline.get("exists"):
        changed = bool(_write_text_if_changed(path, str(baseline.get("text") or ""), snapshot=snapshot) or changed)
    else:
        changed = bool(_remove_file_if_exists(path, snapshot=snapshot) or changed)

    try:
        jsonc = jsonc_path_for(path)
    except Exception:
        jsonc = ""
    if jsonc:
        if baseline.get("jsonc_exists"):
            changed = bool(
                _write_text_if_changed(jsonc, str(baseline.get("jsonc_text") or ""), snapshot=snapshot) or changed
            )
        else:
            changed = bool(_remove_file_if_exists(jsonc, snapshot=snapshot) or changed)
    changed = bool(_remove_file_if_exists(_disabled_config_path(path), snapshot=snapshot) or changed)
    return changed


def _managed_file_snapshot(path: str) -> Tuple[str | None, str | None]:
    try:
        main_text = load_text(path, default=None)
    except Exception:
        main_text = None
    try:
        jsonc = jsonc_path_for(path)
    except Exception:
        jsonc = ""
    if jsonc:
        try:
            jsonc_text = load_text(jsonc, default=None)
        except Exception:
            jsonc_text = None
    else:
        jsonc_text = None
    return main_text, jsonc_text


def _restore_subscription_managed_baselines(
    ui_state_dir: str,
    *,
    xray_configs_dir: str,
    snapshot: SnapshotCallback | None = None,
) -> Dict[str, bool]:
    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        baselines = _normalize_managed_baselines(state.get(MANAGED_BASELINES_KEY))

    if not baselines:
        return {"restored": False, "routing_changed": False, "observatory_changed": False}

    routing_changed = False
    observatory_changed = False
    routing_baseline = baselines.get(MANAGED_BASELINE_ROUTING_KEY)
    if routing_baseline is not None:
        routing_changed = _restore_managed_file_baseline(
            xray_configs_dir,
            routing_baseline,
            default_name=ROUTING_FILE,
            snapshot=snapshot,
        )
    observatory_baseline = baselines.get(MANAGED_BASELINE_OBSERVATORY_KEY)
    if observatory_baseline is not None:
        observatory_changed = _restore_managed_file_baseline(
            xray_configs_dir,
            observatory_baseline,
            default_name="07_observatory.json",
            snapshot=snapshot,
        )
    outbounds_changed = False
    outbounds_baseline = baselines.get(MANAGED_BASELINE_OUTBOUNDS_KEY)
    if outbounds_baseline is not None:
        outbounds_changed = _restore_managed_file_baseline(
            xray_configs_dir,
            outbounds_baseline,
            default_name=OUTBOUNDS_FILE,
            snapshot=snapshot,
        )
    return {
        "restored": True,
        "routing_changed": bool(routing_changed),
        "observatory_changed": bool(observatory_changed),
        "outbounds_changed": bool(outbounds_changed),
    }


def _observatory_kind_of(obj: Any) -> str:
    if isinstance(obj, dict):
        for kind in (KIND_PLAIN, KIND_BURST):
            if isinstance(obj.get(kind), dict):
                return kind
    return ""


def _undo_observatory_conversion(
    xray_configs_dir: str,
    journal: Dict[str, Any],
    *,
    snapshot: SnapshotCallback | None = None,
) -> bool:
    """Give the owner's observatory section back once no subscription needs it.

    While a subscription is active the panel may turn the owner's plain section
    into a burst one to match the balancer strategies.  Removing tags cannot
    undo that, so the section is remembered in the journal when it is converted
    and put back when the last subscription leaves -- but only over a conversion
    the panel made itself.  It is recognised by its ``pingConfig``: exactly what
    the panel writes when it converts that remembered section.  Anything else is
    the owner's: a burst they uploaded meanwhile, a file of the same kind, a
    section that now lives in another file -- all of it stays as it is.

    Only the kind goes back.  The selectors stay as they are now: by this point
    the panel's own tags are already subtracted, and what the owner added to
    the list meanwhile is theirs to keep.
    """
    remembered = displacement.plain_observatory(journal)
    if remembered is None:
        return False
    displacement.forget_plain_observatory(journal)
    path = _config_fragment_path(xray_configs_dir, remembered["file"] or OBSERVATORY_FILE)
    current = read_fragment(path)
    if not isinstance(current, dict) or KIND_PLAIN in current:
        return False
    section = current.get(KIND_BURST)
    if not isinstance(section, dict):
        return False
    if section.get("pingConfig") != burst_from_plain(remembered["section"], DEFAULT_PROBE_URL)["pingConfig"]:
        return False
    plain = copy.deepcopy(remembered["section"])
    if "subjectSelector" in section:
        plain["subjectSelector"] = copy.deepcopy(section["subjectSelector"])
    else:
        plain.pop("subjectSelector", None)
    target_obj = replace_section(current, KIND_PLAIN, plain)
    target_obj.pop(KIND_BURST, None)
    changed = bool(
        _write_jsonc_sidecar_if_changed(path, target_obj, header="", snapshot=snapshot, preserve_existing_comments=True)
    )
    return bool(_write_json_if_changed(path, target_obj, snapshot=snapshot) or changed)


def _load_displaced(ui_state_dir: str) -> Dict[str, Any]:
    return displacement.normalize(load_subscription_state(ui_state_dir).get(DISPLACED_KEY))


def _store_displaced(ui_state_dir: str, journal: Dict[str, Any]) -> None:
    clean = displacement.normalize(journal)
    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        if displacement.normalize(state.get(DISPLACED_KEY)) == clean:
            return
        if clean:
            state[DISPLACED_KEY] = clean
        else:
            state.pop(DISPLACED_KEY, None)
        _write_state(ui_state_dir, state)


def _seed_journal_from_legacy_baselines(journal: Dict[str, Any], baselines: Dict[str, Dict[str, Any]]) -> None:
    """Перенести из копий старой версии единственное, что из них ещё нужно.

    Вне «Только подписка» старая версия брала из запомненного текста только
    одно: обычную секцию обсерватории, которую сама перевела в burst.
    """
    baseline = baselines.get(MANAGED_BASELINE_OBSERVATORY_KEY)
    if not isinstance(baseline, dict) or not baseline.get("exists"):
        return
    try:
        before = _load_jsonc_text(str(baseline.get("text") or ""))
    except Exception:
        return
    if _observatory_kind_of(before) != KIND_PLAIN or KIND_BURST in before:
        return
    displacement.remember_plain_observatory(
        journal, os.path.basename(str(baseline.get("path") or "")) or OBSERVATORY_FILE, before[KIND_PLAIN]
    )


def displaced_skipped_warning(skipped: Any) -> str:
    """Одной строкой для окна: что не вернули, потому что владелец менял сам."""
    kinds = {"rule": "правило", "balancer": "балансировщик", "outbound": "сервер", "selector": "селектор"}
    names: List[str] = []
    for item in skipped if isinstance(skipped, list) else []:
        if not isinstance(item, dict):
            continue
        label = f"{kinds.get(str(item.get('kind') or ''), 'объект')} «{item.get('name') or ''}»"
        if label not in names:
            names.append(label)
    if not names:
        return ""
    return "Не возвращено на прежнее место, потому что изменено вручную: " + ", ".join(names) + "."


NOTICE_FILENAME = "xray_subscriptions_notice.json"


def store_operation_notice(
    ui_state_dir: str, action: str, warning: str, skipped: Any, *, subject: str = ""
) -> None:
    """Запомнить, что операция не вернула на место, для окна, потерявшего ответ.

    Перезапуск ядра нередко рвёт и соединение с панелью: ответ до окна не
    доходит, и итог оно берёт из списка подписок.  Сказанное в ответе должно
    пережить этот обрыв.  Каждая операция пишет своё или стирает чужое.
    """
    path = os.path.join(str(ui_state_dir or ""), NOTICE_FILENAME)
    try:
        if warning or skipped:
            notice: Dict[str, Any] = {
                "action": action,
                "ts": int(time.time()),
                "warning": warning,
                "skipped": list(skipped or []),
            }
            if subject:
                notice["subject"] = subject
            _atomic_write_json(path, notice)
        else:
            os.remove(path)
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001 - сообщение не повод ронять выполненную операцию
        pass


def _clear_subscription_managed_baselines(ui_state_dir: str) -> bool:
    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        if MANAGED_BASELINES_KEY not in state:
            return False
        state.pop(MANAGED_BASELINES_KEY, None)
        _write_state(ui_state_dir, state)
        return True


def _strip_jsonc_comments(text: str) -> str:
    src = str(text or "")
    out: List[str] = []
    i = 0
    in_string = False
    quote = ""
    escaped = False
    while i < len(src):
        ch = src[i]
        nxt = src[i + 1] if i + 1 < len(src) else ""
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                in_string = False
                quote = ""
            i += 1
            continue
        if ch in ("\"", "'"):
            in_string = True
            quote = ch
            escaped = False
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "/":
            while i < len(src) and src[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < len(src) and not (src[i] == "*" and src[i + 1] == "/"):
                if src[i] in "\r\n":
                    out.append(src[i])
                i += 1
            i += 2 if i + 1 < len(src) else 0
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _load_jsonc_text(text: str) -> Any:
    try:
        return json.loads(_strip_jsonc_comments(text))
    except Exception:
        return None


def _json_pointer_join(path: str, part: str) -> str:
    token = str(part).replace("~", "~0").replace("/", "~1")
    return (str(path or "") + "/" + token) if path else "/" + token


def _json_pointer_parts(path: str) -> List[str]:
    raw = str(path or "")
    if not raw:
        return []
    return [item.replace("~1", "/").replace("~0", "~") for item in raw.strip("/").split("/") if item != ""]


def _read_json_string_token(src: str, start: int) -> Tuple[str, int]:
    quote = src[start]
    i = start + 1
    escaped = False
    while i < len(src):
        ch = src[i]
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == quote:
            raw = src[start : i + 1]
            try:
                return str(json.loads(raw)), i + 1
            except Exception:
                return raw[1:-1], i + 1
        i += 1
    return src[start + 1 :], len(src)


def _is_generated_jsonc_comment(text: str, header: str = "") -> bool:
    raw = str(text or "")
    if "Generated by XKeen UI subscription" in raw or "Generated by XKeen UI subscriptions" in raw:
        return True
    # The header we are about to write again is ours, not the user's. Without this the
    # previous header survives as an ordinary comment and a fresh one lands above it,
    # so the file grows by one line on every write.
    head = str(header or "").strip()
    return bool(head) and raw.strip() == head


def _routing_rule_comment_key(rule: Any) -> str:
    if not isinstance(rule, dict):
        return ""
    explicit = str(rule.get("ruleTag") or "").strip()
    if explicit and not explicit.startswith((AUTO_MIGRATED_RULE_TAG_PREFIX, "xk_auto_")):
        return "ruleTag:" + explicit
    identity: Dict[str, Any] = {}
    for key in ("type", "inboundTag", "domain", "ip", "port", "network", "source", "user", "protocol", "attrs"):
        if key in rule:
            identity[key] = rule.get(key)
    if not identity:
        for key in ("outboundTag", "balancerTag", "ruleTag"):
            if key in rule:
                identity[key] = rule.get(key)
    try:
        return "rule:" + json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except Exception:
        return "rule:" + str(identity)


def _routing_balancer_comment_key(balancer: Any) -> str:
    if not isinstance(balancer, dict):
        return ""
    tag = str(balancer.get("tag") or "").strip()
    if tag:
        return "balancer:" + tag
    try:
        return "balancer:" + json.dumps(balancer, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except Exception:
        return "balancer:" + str(balancer)


def _semantic_comment_key(path: str, root_obj: Any) -> str:
    parts = _json_pointer_parts(path)
    if len(parts) >= 3 and parts[0] == "routing" and parts[1] == "rules":
        try:
            idx = int(parts[2])
        except Exception:
            idx = -1
        rules = ((root_obj or {}).get("routing") or {}).get("rules") if isinstance(root_obj, dict) else []
        rule = rules[idx] if isinstance(rules, list) and 0 <= idx < len(rules) else None
        rule_key = _routing_rule_comment_key(rule)
        if rule_key:
            suffix = "/" + "/".join(parts[3:]) if len(parts) > 3 else ""
            return "/routing/rules/" + rule_key + suffix
    if len(parts) >= 3 and parts[0] == "routing" and parts[1] == "balancers":
        try:
            idx = int(parts[2])
        except Exception:
            idx = -1
        balancers = ((root_obj or {}).get("routing") or {}).get("balancers") if isinstance(root_obj, dict) else []
        balancer = balancers[idx] if isinstance(balancers, list) and 0 <= idx < len(balancers) else None
        balancer_key = _routing_balancer_comment_key(balancer)
        if balancer_key:
            suffix = "/" + "/".join(parts[3:]) if len(parts) > 3 else ""
            return "/routing/balancers/" + balancer_key + suffix
    if len(parts) >= 2 and parts[0] == "outbounds":
        # A comment belongs to the server it is written above, not to its place
        # in the list: taking the first server out must not hand its comment to
        # the next one.
        try:
            idx = int(parts[1])
        except Exception:
            idx = -1
        outbounds = (root_obj or {}).get("outbounds") if isinstance(root_obj, dict) else []
        outbound = outbounds[idx] if isinstance(outbounds, list) and 0 <= idx < len(outbounds) else None
        tag = str(outbound.get("tag") or "").strip() if isinstance(outbound, dict) else ""
        if tag:
            suffix = "/" + "/".join(parts[2:]) if len(parts) > 2 else ""
            return "/outbounds/outbound:" + tag + suffix
    return str(path or "")


_DISPLACEABLE_COMMENT_PREFIXES = ("/outbounds/outbound:", "/routing/rules/", "/routing/balancers/")


def _comment_keys_of(obj: Any) -> set[str]:
    """Every place in ``obj`` a comment could be attached to."""
    keys: set[str] = set()

    def walk(value: Any, path: str) -> None:
        keys.add(_semantic_comment_key(path, obj))
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, _json_pointer_join(path, str(key)))
        elif isinstance(value, list):
            for idx, child in enumerate(value):
                walk(child, _json_pointer_join(path, str(idx)))

    walk(obj, "")
    return keys


def _collect_jsonc_comments_by_semantic_key(text: str, root_obj: Any, *, header: str = "") -> Dict[str, List[str]]:
    src = str(text or "")
    comments_by_key: Dict[str, List[str]] = {}
    pending: List[str] = []
    stack: List[Dict[str, Any]] = []
    last_path = ""
    i = 0

    def add_comment(path: str, comment: str) -> None:
        raw = str(comment or "")
        if not raw.strip() or _is_generated_jsonc_comment(raw, header):
            return
        key = _semantic_comment_key(path, root_obj)
        bucket = comments_by_key.setdefault(key, [])
        if raw not in bucket:
            bucket.append(raw)

    def current_value_path() -> str:
        if not stack:
            return ""
        top = stack[-1]
        if top.get("type") == "object":
            return _json_pointer_join(str(top.get("path") or ""), str(top.get("pending_key") or ""))
        return _json_pointer_join(str(top.get("path") or ""), str(int(top.get("index") or 0)))

    def attach_pending(path: str) -> None:
        nonlocal pending
        if not pending:
            return
        for comment in pending:
            add_comment(path, comment)
        pending = []

    def complete_value() -> None:
        if not stack:
            return
        top = stack[-1]
        if top.get("type") == "object":
            top["pending_key"] = ""
            top["expect"] = "comma_or_end"
        elif top.get("type") == "array":
            top["index"] = int(top.get("index") or 0) + 1
            top["expect"] = "comma_or_end"

    while i < len(src):
        ch = src[i]
        nxt = src[i + 1] if i + 1 < len(src) else ""
        if ch.isspace():
            i += 1
            continue
        if ch == "/" and nxt in ("/", "*"):
            line_start = src.rfind("\n", 0, i) + 1
            inline = bool(src[line_start:i].strip())
            if nxt == "/":
                end = i + 2
                while end < len(src) and src[end] not in "\r\n":
                    end += 1
            else:
                end = i + 2
                while end + 1 < len(src) and not (src[end] == "*" and src[end + 1] == "/"):
                    end += 1
                end = min(len(src), end + 2)
            raw_comment = src[i:end]
            if inline and last_path:
                add_comment(last_path, raw_comment)
            else:
                pending.append(raw_comment)
            i = end
            continue
        if ch in ("\"", "'"):
            value, end = _read_json_string_token(src, i)
            top = stack[-1] if stack else None
            if top and top.get("type") == "object" and top.get("expect") in ("key", "value_or_end"):
                path = _json_pointer_join(str(top.get("path") or ""), value)
                attach_pending(path)
                top["pending_key"] = value
                top["expect"] = "colon"
                last_path = path
            else:
                path = current_value_path()
                attach_pending(path)
                last_path = path
                complete_value()
            i = end
            continue
        if ch in "{[":
            path = current_value_path()
            attach_pending(path)
            last_path = path
            if ch == "{":
                stack.append({"type": "object", "path": path, "expect": "key", "pending_key": ""})
            else:
                stack.append({"type": "array", "path": path, "expect": "value_or_end", "index": 0})
            i += 1
            continue
        if ch in "}]":
            if pending and stack:
                attach_pending(str(stack[-1].get("path") or ""))
            if stack:
                stack.pop()
                complete_value()
            i += 1
            continue
        if ch == ":":
            if stack and stack[-1].get("type") == "object":
                stack[-1]["expect"] = "value"
            i += 1
            continue
        if ch == ",":
            if stack:
                top = stack[-1]
                top["expect"] = "key" if top.get("type") == "object" else "value_or_end"
            i += 1
            continue
        # number / true / false / null
        path = current_value_path()
        attach_pending(path)
        last_path = path
        while i < len(src) and src[i] not in ",]} \t\r\n":
            i += 1
        complete_value()

    if pending:
        for comment in pending:
            add_comment("", comment)
    return comments_by_key


def _format_preserved_comment(comment: str, indent: str) -> List[str]:
    lines: List[str] = []
    for raw in str(comment or "").splitlines() or [str(comment or "")]:
        stripped = raw.strip()
        if not stripped:
            continue
        lines.append(indent + stripped)
    return lines


def _render_jsonc_with_comments(obj: Any, comments_by_key: Dict[str, List[str]], *, header: str) -> str:
    consumed: set[str] = set()

    def comments_for(path: str, value: Any, level: int) -> List[str]:
        key = _semantic_comment_key(path, obj)
        if key in consumed:
            return []
        consumed.add(key)
        out: List[str] = []
        for comment in comments_by_key.get(key, []):
            out.extend(_format_preserved_comment(comment, "  " * level))
        return out

    def add_comma(lines: List[str]) -> List[str]:
        if lines:
            lines[-1] = lines[-1] + ","
        return lines

    def render_value(value: Any, path: str, level: int) -> List[str]:
        indent = "  " * level
        if isinstance(value, dict):
            if not value:
                return [indent + "{}"]
            lines = [indent + "{"]
            items = list(value.items())
            for idx, (key, child) in enumerate(items):
                child_path = _json_pointer_join(path, str(key))
                child_indent = "  " * (level + 1)
                lines.extend(comments_for(child_path, child, level + 1))
                key_text = json.dumps(str(key), ensure_ascii=False)
                if isinstance(child, (dict, list)):
                    child_lines = render_value(child, child_path, level + 1)
                    child_lines[0] = child_indent + key_text + ": " + child_lines[0].lstrip()
                    if idx < len(items) - 1:
                        child_lines = add_comma(child_lines)
                    lines.extend(child_lines)
                else:
                    suffix = "," if idx < len(items) - 1 else ""
                    lines.append(child_indent + key_text + ": " + json.dumps(child, ensure_ascii=False) + suffix)
            lines.append(indent + "}")
            return lines
        if isinstance(value, list):
            if not value:
                return [indent + "[]"]
            lines = [indent + "["]
            for idx, child in enumerate(value):
                child_path = _json_pointer_join(path, str(idx))
                lines.extend(comments_for(child_path, child, level + 1))
                if isinstance(child, (dict, list)):
                    child_lines = render_value(child, child_path, level + 1)
                    if idx < len(value) - 1:
                        child_lines = add_comma(child_lines)
                    lines.extend(child_lines)
                else:
                    suffix = "," if idx < len(value) - 1 else ""
                    lines.append("  " * (level + 1) + json.dumps(child, ensure_ascii=False) + suffix)
            lines.append(indent + "]")
            return lines
        return [indent + json.dumps(value, ensure_ascii=False)]

    output: List[str] = []
    header_text = str(header or "")
    if header_text:
        output.append(header_text.rstrip("\n"))
    output.extend(comments_for("", obj, 0))
    output.extend(render_value(obj, "", 0))

    remaining: List[str] = []
    for key, comments in comments_by_key.items():
        if key in consumed:
            continue
        for comment in comments:
            remaining.extend(_format_preserved_comment(comment, ""))
    if remaining:
        output.insert(1 if header_text else 0, "// Preserved comments from previous routing JSONC:")
        output[2:2] = remaining if header_text else []
        if not header_text:
            output[1:1] = remaining
    return "\n".join(output).rstrip() + "\n"


def _write_jsonc_sidecar_if_changed(
    main_path: str,
    obj: Any,
    *,
    header: str,
    snapshot: SnapshotCallback | None = None,
    preserve_existing_comments: bool = False,
    drop_header: str = "",
    stash_comments: Dict[str, List[str]] | None = None,
    extra_comments: Dict[str, List[str]] | None = None,
) -> bool:
    ensure_xray_jsonc_dir()
    jsonc = jsonc_path_for(main_path)
    try:
        old = ""
        try:
            with open(jsonc, "r", encoding="utf-8") as f:
                old = f.read()
        except Exception:
            old = ""
        comment_source = old
        if preserve_existing_comments and not comment_source:
            try:
                comment_source = load_text(main_path, default="") or ""
            except Exception:
                comment_source = ""
        if preserve_existing_comments and comment_source:
            old_obj = _load_jsonc_text(comment_source)
            # What gets written and what counts as ours are not the same thing.
            # A caller switching its feature off writes no header any more, but
            # the header it wrote earlier still has to be dropped -- otherwise it
            # survives as an ordinary user comment and outlives the feature.
            comments = _collect_jsonc_comments_by_semantic_key(
                comment_source,
                old_obj if old_obj is not None else obj,
                header=header or drop_header,
            )
            for key, lines in (extra_comments or {}).items():
                # Coming back with the object they were written above.  What
                # the file says now wins: the owner may have commented it anew.
                if key not in comments:
                    comments[key] = list(lines)
            if stash_comments is not None:
                # The object a comment was written above has just been taken
                # out.  Left alone, the comment would be dumped at the top of
                # the file and stay there after the object returns.
                live = _comment_keys_of(obj)
                for key in [key for key in comments if key.startswith(_DISPLACEABLE_COMMENT_PREFIXES)]:
                    if key in live:
                        continue
                    bucket = stash_comments.setdefault(key, [])
                    bucket.extend(line for line in comments.pop(key) if line not in bucket)
            text = _render_jsonc_with_comments(obj, comments, header=header)
        else:
            text = str(header or "")
            if text and not text.endswith("\n"):
                text += "\n"
            text += json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
        if old == text:
            return False
        snapshot = _subscription_output_snapshot(snapshot)
        if snapshot and os.path.exists(jsonc):
            snapshot(jsonc)
        _atomic_write_text(jsonc, text)
        return True
    except Exception:
        return False


def _load_observatory(path: str, *, strict_existing: bool = False) -> Dict[str, Any]:
    obj = _read_managed_json_file(path, {}) if strict_existing else _read_json_file(path, {})
    if strict_existing and not isinstance(obj, dict):
        raise ValueError(f"{os.path.basename(path) or path} must be a JSON object")
    return obj if isinstance(obj, dict) else {}


def _config_fragment_path(xray_configs_dir: str, default_path: str) -> str:
    name = os.path.basename(str(default_path or "").strip())
    if not name:
        return str(default_path or "")
    base = str(xray_configs_dir or "").strip()
    return os.path.join(base, name) if base else name


def _clean_tags_list(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    seen: set[str] = set()
    for item in values:
        tag = str(item or "").strip()
        if not tag or tag in seen:
            continue
        seen.add(tag)
        out.append(tag)
    return out


def _load_outbound_tags(path: str) -> List[str]:
    obj = _read_json_file(path, {})
    outbounds = obj if isinstance(obj, list) else obj.get("outbounds") if isinstance(obj, dict) else []
    if not isinstance(outbounds, list):
        return []
    tags: List[str] = []
    seen: set[str] = set()
    for item in outbounds:
        if not isinstance(item, dict):
            continue
        tag = str(item.get("tag") or "").strip()
        if not tag or tag in seen:
            continue
        seen.add(tag)
        tags.append(tag)
    return tags


def _load_proxy_outbound_tags(path: str) -> List[str]:
    obj = _read_json_file(path, {})
    outbounds = obj if isinstance(obj, list) else obj.get("outbounds") if isinstance(obj, dict) else []
    if not isinstance(outbounds, list):
        return []
    tags: List[str] = []
    seen: set[str] = set()
    for item in outbounds:
        if not isinstance(item, dict):
            continue
        tag = str(item.get("tag") or "").strip()
        protocol = str(item.get("protocol") or "").strip().lower()
        if (
            not tag
            or tag in seen
            or tag.lower() in RESERVED_TAGS
            or (protocol and protocol in IGNORED_OUTBOUND_PROTOCOLS)
        ):
            continue
        seen.add(tag)
        tags.append(tag)
    return tags


def _load_outbounds_sockopt_mark_profile(xray_configs_dir: str) -> Dict[str, Any]:
    path = _config_fragment_path(xray_configs_dir, OUTBOUNDS_FILE)
    return collect_sockopt_mark_profile(_read_json_file(path, {}))


def _ensure_initial_outbounds(xray_configs_dir: str, snapshot: SnapshotCallback | None, subscription_outbounds) -> bool:
    from services.dns_over_vless import _iter_json_fragments

    path = _config_fragment_path(xray_configs_dir, OUTBOUNDS_FILE)
    obj = _read_json_file(path, None) if os.path.exists(path) else {}
    if obj not in ({}, {"outbounds": []}):
        return False
    existing = [
        outbound
        for _, fragment in _iter_json_fragments(xray_configs_dir)
        for outbound in _subscription_outbounds_from_obj(fragment)
    ]
    if any(_is_proxy_outbound(outbound) for outbound in existing):
        return False
    tags = {outbound.get("tag") for outbound in existing if isinstance(outbound.get("tag"), str)}
    defaults = []
    if "direct" not in tags:
        defaults.append({"tag": "direct", "protocol": "freedom"})
    if "block" not in tags:
        defaults.append(build_block_outbound())
    if not defaults:
        return False
    config = {"outbounds": defaults}
    apply_sockopt_mark_profile(config, collect_sockopt_mark_profile([*existing, *subscription_outbounds]))
    changed = _write_json_if_changed(path, config, snapshot=snapshot)
    if os.path.isfile(jsonc_path_for(path)):
        _write_jsonc_sidecar_if_changed(
            path, config, header="", snapshot=snapshot, preserve_existing_comments=True,
        )
    return changed


def _preserved_balancer_tags(xray_configs_dir: str) -> List[str]:
    path = _config_fragment_path(xray_configs_dir, OUTBOUNDS_FILE)
    available = set(_load_outbound_tags(path))
    return [tag for tag in AUTO_BALANCER_PRESERVE_TAGS if tag in available]


def _subscription_only_excluded_runtime_tags(
    xray_configs_dir: str,
    active_terms: Iterable[Any] | None = None,
) -> List[str]:
    active = _clean_tags_list(active_terms or [])
    tags: List[str] = []
    seen: set[str] = set()
    paths: List[str] = []
    base_path = _config_fragment_path(xray_configs_dir, OUTBOUNDS_FILE)
    paths.append(base_path)
    try:
        for name in os.listdir(xray_configs_dir):
            if not str(name or "").startswith("04_outbounds") or not str(name or "").endswith(".json"):
                continue
            path = os.path.join(xray_configs_dir, name)
            if path not in paths:
                paths.append(path)
    except Exception:
        pass
    for path in paths:
        for tag in _load_proxy_outbound_tags(path):
            if active and any(_selector_term_matches_any_tag(term, [tag]) for term in active):
                continue
            if tag in seen:
                continue
            seen.add(tag)
            tags.append(tag)
    return tags


def _routing_field_missing(routing: Dict[str, Any], key: str) -> bool:
    if key in {"rules", "balancers"}:
        return not isinstance(routing.get(key), list)
    return not str(routing.get(key) or "").strip()


def _ensure_routing_model(cfg: Any) -> Tuple[Dict[str, Any], Dict[str, Any], bool]:
    obj = cfg if isinstance(cfg, dict) else {}
    normalized = False
    routing = obj.get("routing")
    if not isinstance(routing, dict):
        routing = {}
        obj["routing"] = routing
        normalized = True
    for key in ROUTING_ROOT_KEYS:
        if key not in obj:
            continue
        if _routing_field_missing(routing, key):
            routing[key] = copy.deepcopy(obj.get(key))
        del obj[key]
        normalized = True
    if not isinstance(routing.get("balancers"), list):
        routing["balancers"] = []
        normalized = True
    if not isinstance(routing.get("rules"), list):
        routing["rules"] = []
        normalized = True
    return obj, routing, normalized


def _prune_empty_routing_collections(routing: Dict[str, Any]) -> bool:
    if not isinstance(routing, dict):
        return False
    changed = False
    if isinstance(routing.get("balancers"), list) and not routing.get("balancers"):
        routing.pop("balancers", None)
        changed = True
    return changed


def _find_balancer_by_tag(balancers: List[Any], tag: str) -> Dict[str, Any] | None:
    target = str(tag or "").strip()
    if not target:
        return None
    for item in balancers if isinstance(balancers, list) else []:
        if isinstance(item, dict) and str(item.get("tag") or "").strip() == target:
            return item
    return None


def _balancer_strategy_type(balancer: Any) -> str:
    if not isinstance(balancer, dict):
        return ""
    strategy = balancer.get("strategy")
    if not isinstance(strategy, dict):
        return ""
    return str(strategy.get("type") or "").strip().lower()


def _balancer_selector_contains(balancer: Any, selector: str) -> bool:
    if not isinstance(balancer, dict):
        return False
    raw = balancer.get("selector")
    return str(selector or "").strip() in _clean_tags_list(raw if isinstance(raw, list) else [])


def _routing_has_mobile_whitelist_scenario(routing: Dict[str, Any]) -> bool:
    if not isinstance(routing, dict):
        return False
    rules = routing.get("rules")
    if isinstance(rules, list):
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            rule_tag = str(rule.get("ruleTag") or "").strip()
            if rule_tag.startswith(ROUTING_SCENARIO_RULE_PREFIX):
                return True

    balancers = routing.get("balancers")
    if not isinstance(balancers, list):
        return False
    main = _find_balancer_by_tag(balancers, ROUTING_SCENARIO_MAIN_BALANCER_TAG)
    reserve = _find_balancer_by_tag(balancers, ROUTING_SCENARIO_RESERVE_BALANCER_TAG)
    white_list = _find_balancer_by_tag(balancers, ROUTING_SCENARIO_WHITE_LIST_BALANCER_TAG)
    return bool(
        main
        and reserve
        and white_list
        and _balancer_strategy_type(main) == "leastping"
        and _balancer_strategy_type(reserve) == "leastping"
        and _balancer_strategy_type(white_list) == "leastping"
        and _balancer_selector_contains(main, ROUTING_SCENARIO_MAIN_SELECTOR)
        and _balancer_selector_contains(reserve, ROUTING_SCENARIO_RESERVE_SELECTOR)
        and _balancer_selector_contains(white_list, ROUTING_SCENARIO_WHITE_LIST_SELECTOR)
        and str(main.get("fallbackTag") or "").strip() == ROUTING_SCENARIO_LOOPBACK_TO_RESERVE
        and str(reserve.get("fallbackTag") or "").strip() == ROUTING_SCENARIO_LOOPBACK_TO_WHITE
    )


def _selector_term_matches_scenario_selector(term: str, selector: str) -> bool:
    value = str(term or "").strip()
    token = str(selector or "").strip()
    return bool(value and token and (value == token or value.startswith(token)))


def _scenario_owned_auto_terms(routing: Dict[str, Any], terms: Iterable[Any]) -> List[str]:
    clean_terms = _clean_tags_list(terms)
    if not clean_terms or not _routing_has_mobile_whitelist_scenario(routing):
        return []
    return [
        term
        for term in clean_terms
        if any(
            _selector_term_matches_scenario_selector(term, selector)
            for selector in ROUTING_SCENARIO_SELECTOR_TERMS
        )
    ]


def _find_least_ping_balancer(routing: Dict[str, Any]) -> Dict[str, Any] | None:
    balancers = routing.get("balancers") if isinstance(routing, dict) else []
    if not isinstance(balancers, list):
        return None
    for balancer in balancers:
        if _balancer_strategy_type(balancer) == "leastping":
            return balancer if isinstance(balancer, dict) else None
    return None


def _existing_auto_balancer_tag(routing: Dict[str, Any]) -> str:
    rules = routing.get("rules") if isinstance(routing, dict) else []
    idx = _find_auto_rule_idx(rules if isinstance(rules, list) else [])
    if idx >= 0 and isinstance(rules[idx], dict):
        return str(rules[idx].get("balancerTag") or "").strip()
    for rule in rules if isinstance(rules, list) else []:
        if isinstance(rule, dict) and str(rule.get("ruleTag") or "").startswith(TEMPLATE_POOL_RULE_PREFIX):
            tag = str(rule.get("balancerTag") or "").strip()
            if tag:
                return tag
    return ""


def list_subscription_routing_balancers(xray_configs_dir: str) -> List[Dict[str, Any]]:
    routing_path = _config_fragment_path(xray_configs_dir, ROUTING_FILE)
    _cfg, routing, _normalized = _ensure_routing_model(_read_json_file(routing_path, {}))
    auto_tag = _existing_auto_balancer_tag(routing)
    items: List[Dict[str, Any]] = []
    for balancer in routing.get("balancers") if isinstance(routing, dict) else []:
        if not isinstance(balancer, dict):
            continue
        tag = str(balancer.get("tag") or "").strip()
        if not tag or _is_panel_owned_balancer_tag(tag):
            continue
        strategy = str(((balancer.get("strategy") or {}).get("type") if isinstance(balancer.get("strategy"), dict) else "") or "").strip()
        selector = _clean_tags_list(balancer.get("selector") if isinstance(balancer.get("selector"), list) else [])
        items.append(
            {
                "tag": tag,
                "selector": selector,
                "selector_count": len(selector),
                "strategy_type": strategy,
                "fallback_tag": str(balancer.get("fallbackTag") or "").strip(),
                "auto_managed": tag == auto_tag,
            }
        )
    return items


def _rule_target_summary(rule: Any) -> Dict[str, str]:
    if not isinstance(rule, dict):
        return {"kind": "", "tag": "", "label": ""}
    balancer_tag = str(rule.get("balancerTag") or "").strip()
    if balancer_tag:
        return {"kind": "balancer", "tag": balancer_tag, "label": f'balancer "{balancer_tag}"'}
    outbound_tag = str(rule.get("outboundTag") or "").strip()
    if outbound_tag:
        return {"kind": "outbound", "tag": outbound_tag, "label": f'outbound "{outbound_tag}"'}
    return {"kind": "", "tag": "", "label": ""}


def _rule_string_terms(rule: Any, key: str) -> List[str]:
    if not isinstance(rule, dict):
        return []
    raw = rule.get(key)
    if isinstance(raw, list):
        return [str(item or "").strip() for item in raw if str(item or "").strip()]
    term = str(raw or "").strip()
    return [term] if term else []


def _rule_targets_direct(rule: Any) -> bool:
    return isinstance(rule, dict) and str(rule.get("outboundTag") or "").strip().lower() == "direct"


def _looks_like_ru_direct_term(value: Any) -> bool:
    raw = str(value or "").strip().lower()
    if not raw:
        return False
    if ":!ru" in raw:
        return False
    if any(token in raw for token in ("geosite:ru", "geoip:ru", "category-ru")):
        return True
    if any(token in raw for token in ("domain:ru", "domain:рф", "domain:рус", "domain:москва")):
        return True
    if any(token in raw for token in ("xn--p1ai", "xn--p1acf", "xn--80adx1ks")):
        return True
    return False


def _routing_direct_rule_summary(routing: Dict[str, Any]) -> Dict[str, int]:
    direct_rule_count = 0
    ru_direct_rule_count = 0
    for rule in routing.get("rules") if isinstance(routing, dict) else []:
        if not _rule_targets_direct(rule):
            continue
        direct_rule_count += 1
        terms = _rule_string_terms(rule, "domain") + _rule_string_terms(rule, "ip")
        if any(_looks_like_ru_direct_term(term) for term in terms):
            ru_direct_rule_count += 1
    return {
        "direct_rule_count": int(direct_rule_count),
        "ru_direct_rule_count": int(ru_direct_rule_count),
    }


def _is_proxy_inbound_catchall_rule(rule: Any) -> bool:
    if not isinstance(rule, dict) or not _rule_touches_proxy_inbound(rule):
        return False
    if str(rule.get("ruleTag") or "").strip() == AUTO_BALANCER_RULE_TAG:
        return False
    target = _rule_target_summary(rule)
    if not target.get("tag"):
        return False
    for key in ("domain", "ip", "source", "sourcePort", "user", "protocol", "attrs", "app", "apps"):
        if key in rule:
            return False
    if "port" in rule and str(rule.get("port") or "").strip():
        return False
    network = str(rule.get("network") or "").strip().lower().replace(" ", "")
    if network and network not in {"tcp", "udp", "tcp,udp", "udp,tcp"}:
        return False
    return True


def _subscription_auto_rule_shadow_info(routing: Dict[str, Any]) -> Dict[str, Any]:
    rules = routing.get("rules") if isinstance(routing, dict) else []
    if not isinstance(rules, list) or not rules:
        return {"rule_tag": "", "target_kind": "", "target_tag": "", "target_label": ""}

    insert_at = _choose_insert_index(rules)
    candidate: Dict[str, Any] | None = None
    for idx, rule in enumerate(rules):
        if idx >= insert_at:
            break
        if not _is_proxy_inbound_catchall_rule(rule):
            continue
        candidate = rule if isinstance(rule, dict) else None

    if not isinstance(candidate, dict):
        return {"rule_tag": "", "target_kind": "", "target_tag": "", "target_label": ""}

    target = _rule_target_summary(candidate)
    return {
        "rule_tag": str(candidate.get("ruleTag") or "").strip(),
        "target_kind": str(target.get("kind") or "").strip(),
        "target_tag": str(target.get("tag") or "").strip(),
        "target_label": str(target.get("label") or "").strip(),
    }


def get_subscription_routing_meta(xray_configs_dir: str) -> Dict[str, Any]:
    routing_path = _config_fragment_path(xray_configs_dir, ROUTING_FILE)
    _cfg, routing, _normalized = _ensure_routing_model(_read_json_file(routing_path, {}))
    shadow = _subscription_auto_rule_shadow_info(routing)
    direct_summary = _routing_direct_rule_summary(routing)
    return {
        "existing_auto_balancer_tag": _existing_auto_balancer_tag(routing),
        "auto_balancer_candidate_tag": _choose_auto_balancer_tag(routing),
        "auto_rule_shadowing_rule_tag": str(shadow.get("rule_tag") or ""),
        "auto_rule_shadowing_target_kind": str(shadow.get("target_kind") or ""),
        "auto_rule_shadowing_target_tag": str(shadow.get("target_tag") or ""),
        "auto_rule_shadowing_target_label": str(shadow.get("target_label") or ""),
        "direct_rule_count": int(direct_summary.get("direct_rule_count") or 0),
        "ru_direct_rule_count": int(direct_summary.get("ru_direct_rule_count") or 0),
    }


def _rule_inbound_tags(rule: Any) -> List[str]:
    if not isinstance(rule, dict):
        return []
    raw = rule.get("inboundTag")
    if isinstance(raw, list):
        return [str(item or "").strip() for item in raw if str(item or "").strip()]
    tag = str(raw or "").strip()
    return [tag] if tag else []


def _is_default_balancer_rule(rule: Any, balancer_tag: str) -> bool:
    target = str(balancer_tag or "").strip()
    if not target or not isinstance(rule, dict):
        return False
    if str(rule.get("balancerTag") or "").strip() != target:
        return False
    allowed = {"type", "balancerTag", "ruleTag", "inboundTag"}
    if any(key not in allowed for key in rule.keys()):
        return False
    inbound = set(_rule_inbound_tags(rule))
    return not inbound or "redirect" in inbound or "tproxy" in inbound


def _is_unconditional_rule(rule: Any) -> bool:
    if not isinstance(rule, dict):
        return False
    allowed = {"type", "outboundTag", "balancerTag", "ruleTag"}
    return all(key in allowed for key in rule.keys())


def _find_auto_rule_idx(rules: List[Any], auto_tag: str = AUTO_BALANCER_RULE_TAG) -> int:
    target = str(auto_tag or "").strip()
    if not target or not isinstance(rules, list):
        return -1
    for idx, rule in enumerate(rules):
        if isinstance(rule, dict) and str(rule.get("ruleTag") or "").strip() == target:
            return idx
    return -1


def _find_subscription_only_catch_all_rule_idx(rules: List[Any], mapped_rules=()) -> int:
    if not isinstance(rules, list):
        return -1
    candidate_idx = -1
    for idx, rule in enumerate(rules):
        if not isinstance(rule, dict):
            continue
        if str(rule.get("ruleTag") or "").strip() == AUTO_BALANCER_RULE_TAG or rule.get("ruleTag") in mapped_rules:
            continue
        if _is_proxy_inbound_catchall_rule(rule):
            candidate_idx = idx
    return candidate_idx


def _choose_insert_index(rules: List[Any]) -> int:
    if not isinstance(rules, list) or not rules:
        return 0
    for idx in range(len(rules) - 1, -1, -1):
        rule = rules[idx]
        if not isinstance(rule, dict):
            return len(rules)
        tail_tag = str(rule.get("outboundTag") or rule.get("balancerTag") or "").strip().lower()
        if tail_tag not in {"direct", "block", "blackhole", "reject"}:
            if not _is_unconditional_rule(rule):
                return len(rules)
            continue
        allowed = {"type", "outboundTag", "balancerTag", "ruleTag", "inboundTag"}
        if any(key not in allowed for key in rule.keys()):
            return len(rules)
        inbound = set(_rule_inbound_tags(rule))
        if inbound and not inbound.issubset({"redirect", "tproxy"}):
            return len(rules)
        return idx
    return len(rules)


def _choose_subscription_only_insert_index(rules: List[Any]) -> int:
    fallback = _choose_insert_index(rules)
    if not isinstance(rules, list) or not rules:
        return fallback
    for idx, rule in enumerate(rules):
        if idx >= fallback:
            break
        if _is_proxy_inbound_catchall_rule(rule):
            return idx
    return fallback


def _unique_balancer_tag(balancers: List[Any], preferred: str) -> str:
    used = {
        str(item.get("tag") or "").strip()
        for item in balancers if isinstance(item, dict)
        if str(item.get("tag") or "").strip()
    }
    base = str(preferred or "xk-subscriptions-proxy").strip() or "xk-subscriptions-proxy"
    if base not in used:
        return base
    idx = 2
    while True:
        candidate = f"{base}-{idx}"
        if candidate not in used:
            return candidate
        idx += 1


def _choose_auto_balancer_tag(routing: Dict[str, Any]) -> str:
    tag = _existing_auto_balancer_tag(routing)
    if tag:
        return tag

    balancers = routing.get("balancers") if isinstance(routing, dict) else []
    if not isinstance(balancers, list):
        balancers = []

    preferred = _find_balancer_by_tag(balancers, AUTO_BALANCER_TAG)
    if preferred is None:
        return AUTO_BALANCER_TAG

    alt = _find_balancer_by_tag(balancers, AUTO_BALANCER_ALT_TAG)
    if alt is None:
        return AUTO_BALANCER_ALT_TAG
    if _balancer_strategy_type(alt) in {"", "leastping"}:
        return AUTO_BALANCER_ALT_TAG
    return _unique_balancer_tag(balancers, AUTO_BALANCER_ALT_TAG)


def _auto_migrated_rule_tag(rule: Any) -> str:
    if not isinstance(rule, dict):
        return ""
    return str(rule.get("ruleTag") or "").strip()


def _is_auto_migrated_vless_rule(rule: Any) -> bool:
    return _auto_migrated_rule_tag(rule).startswith(AUTO_MIGRATED_RULE_TAG_PREFIX)


def _rule_targets_vless_reality(rule: Any) -> bool:
    return isinstance(rule, dict) and str(rule.get("outboundTag") or "").strip() == "vless-reality"


def _rule_touches_proxy_inbound(rule: Any) -> bool:
    inbound = set(_rule_inbound_tags(rule))
    return not inbound or bool(inbound.intersection({"redirect", "tproxy"}))


def _next_auto_migrated_rule_tag(rules: List[Any]) -> str:
    max_idx = 0
    for rule in rules if isinstance(rules, list) else []:
        tag = _auto_migrated_rule_tag(rule)
        if not tag.startswith(AUTO_MIGRATED_RULE_TAG_PREFIX):
            continue
        suffix = tag[len(AUTO_MIGRATED_RULE_TAG_PREFIX) :]
        try:
            max_idx = max(max_idx, int(suffix))
        except Exception:
            continue
    return f"{AUTO_MIGRATED_RULE_TAG_PREFIX}{max_idx + 1:03d}"


def _sync_vless_reality_rules_to_balancer(
    routing: Dict[str, Any],
    *,
    balancer_tag: str,
    enabled: bool,
) -> Dict[str, int | bool]:
    rules = routing.get("rules")
    if not isinstance(rules, list):
        return {"changed": False, "migrated": 0, "reverted": 0, "skipped": 0}

    changed = False
    migrated = 0
    reverted = 0
    skipped = 0
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        if enabled:
            if _is_auto_migrated_vless_rule(rule):
                before = copy.deepcopy(rule)
                rule.pop("outboundTag", None)
                rule["balancerTag"] = str(balancer_tag or AUTO_BALANCER_TAG).strip() or AUTO_BALANCER_TAG
                if before != rule:
                    changed = True
                continue
            if not _rule_targets_vless_reality(rule) or not _rule_touches_proxy_inbound(rule):
                continue
            if str(rule.get("ruleTag") or "").strip():
                skipped += 1
                continue
            rule["balancerTag"] = str(balancer_tag or AUTO_BALANCER_TAG).strip() or AUTO_BALANCER_TAG
            rule.pop("outboundTag", None)
            rule["ruleTag"] = _next_auto_migrated_rule_tag(rules)
            migrated += 1
            changed = True
            continue
        if not _is_auto_migrated_vless_rule(rule):
            continue
        rule.pop("balancerTag", None)
        rule["outboundTag"] = "vless-reality"
        rule.pop("ruleTag", None)
        reverted += 1
        changed = True
    return {"changed": changed, "migrated": migrated, "reverted": reverted, "skipped": skipped}


def _subscription_only_retarget_proxy_rules(
    routing: Dict[str, Any],
    *,
    balancer_tag: str,
    journal: Dict[str, Any] | None = None,
) -> Dict[str, int | bool]:
    from services.dns_over_vless import _owned_rule

    rules = routing.get("rules")
    if not isinstance(rules, list):
        return {"changed": False, "retargeted": 0}

    journal = journal if journal is not None else {}
    target_balancer = str(balancer_tag or AUTO_BALANCER_TAG).strip() or AUTO_BALANCER_TAG
    terminal_targets = {"direct", "block", "blackhole", "reject", "dns"}
    mapped_rules = {AUTO_BALANCER_RULE_TAG}
    mapped_rules.update(entry["tag"] for entry in journal.get("rules", []) if entry.get("to_kind") == "outboundTag")
    changed = False
    retargeted = 0
    for rule in rules:
        if not isinstance(rule, dict) or _owned_rule(rule) or not _rule_touches_proxy_inbound(rule):
            continue
        if str(rule.get("ruleTag") or "").strip() in mapped_rules:
            continue
        outbound_tag = str(rule.get("outboundTag") or "").strip()
        balancer = str(rule.get("balancerTag") or "").strip()
        if outbound_tag:
            if outbound_tag.lower() in terminal_targets:
                continue
        elif not balancer or balancer == target_balancer:
            continue
        # Куда правило вело, записывается в журнал: при выходе из режима оно
        # вернётся туда же, а не к тексту файла многомесячной давности.
        if displacement.retarget_rule(journal, rules, rule, target_balancer):
            changed = True
            retargeted += 1
    return {"changed": changed, "retargeted": retargeted}


def _selector_term_matches_any_tag(selector: str, tags: Iterable[Any]) -> bool:
    term = str(selector or "").strip()
    if not term:
        return False
    for value in tags:
        tag = str(value or "").strip()
        if tag and (tag == term or tag.startswith(term)):
            return True
    return False


def _subscription_only_remove_unused_manual_balancers(
    routing: Dict[str, Any],
    *,
    balancer_tag: str,
    manual_tags: Iterable[Any],
    journal: Dict[str, Any] | None = None,
) -> Dict[str, int | bool]:
    balancers = routing.get("balancers")
    rules = routing.get("rules")
    if not isinstance(balancers, list) or not isinstance(rules, list):
        return {"changed": False, "removed": 0}

    journal = journal if journal is not None else {}
    target_balancer = str(balancer_tag or AUTO_BALANCER_TAG).strip() or AUTO_BALANCER_TAG
    manual = _clean_tags_list(manual_tags)

    referenced = {
        str(rule.get("balancerTag") or "").strip()
        for rule in rules
        if isinstance(rule, dict) and str(rule.get("balancerTag") or "").strip()
    }
    doomed: List[int] = []
    for index, balancer in enumerate(balancers):
        if not isinstance(balancer, dict):
            continue
        tag = str(balancer.get("tag") or "").strip()
        selector = _clean_tags_list(balancer.get("selector") if isinstance(balancer.get("selector"), list) else [])
        if (
            tag
            and tag != target_balancer
            and tag not in referenced
            and (not manual or any(_selector_term_matches_any_tag(term, manual) for term in selector))
        ):
            doomed.append(index)

    # С конца, чтобы запомненные места остались местами в исходном списке.
    for index in reversed(doomed):
        displacement.remove_balancer(journal, balancers, index)
    return {"changed": bool(doomed), "removed": len(doomed)}


def _sync_subscription_only_base_outbounds(
    *,
    xray_configs_dir: str,
    enabled: bool,
    snapshot: SnapshotCallback | None = None,
    journal: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Убрать серверы владельца на время «Только подписка» и вернуть после.

    Убранные объекты уходят в журнал вместе со своими местами.  Обратно
    возвращаются только они: всё, что владелец поправил в файле за это
    время, остаётся как есть.
    """
    path = _config_fragment_path(xray_configs_dir, OUTBOUNDS_FILE)
    idle: Dict[str, Any] = {"changed": False, "removed": 0, "returned": 0, "skipped": []}
    if not os.path.exists(path):
        return idle
    obj = _read_json_file(path, None)
    if not isinstance(obj, dict) or not isinstance(obj.get("outbounds"), list):
        return idle

    journal = journal if journal is not None else {}
    next_obj = copy.deepcopy(obj)
    outbounds = next_obj["outbounds"]
    removed = 0
    returned = 0
    skipped: List[Dict[str, str]] = []
    if enabled:
        doomed: List[int] = []
        for index, item in enumerate(outbounds):
            if not isinstance(item, dict):
                continue
            protocol = str(item.get("protocol") or "").strip().lower()
            tag = str(item.get("tag") or "").strip()
            if (
                tag
                and tag.lower() not in RESERVED_TAGS
                and (not protocol or protocol not in IGNORED_OUTBOUND_PROTOCOLS)
            ):
                doomed.append(index)
        for index in reversed(doomed):
            displacement.remove_outbound(journal, outbounds, index)
        removed = len(doomed)
    elif displacement.has_outbounds(journal):
        before = len(outbounds)
        skipped = displacement.return_outbounds(journal, outbounds)
        returned = len(outbounds) - before

    if next_obj == obj:
        return {"changed": False, "removed": 0, "returned": 0, "skipped": skipped}

    file_name = os.path.basename(path)
    raw_changed = _write_jsonc_sidecar_if_changed(
        path,
        next_obj,
        header="// Generated by XKeen UI subscriptions (subscription-only base outbounds)" if enabled else "",
        drop_header="// Generated by XKeen UI subscriptions (subscription-only base outbounds)",
        snapshot=snapshot,
        preserve_existing_comments=True,
        stash_comments=displacement.comment_stash(journal, file_name) if enabled else None,
        extra_comments=None if enabled else displacement.take_comments(journal, file_name),
    )
    main_changed = _write_json_if_changed(path, next_obj, snapshot=snapshot)
    return {
        "changed": bool(main_changed or raw_changed),
        "removed": removed,
        "returned": returned,
        "skipped": skipped,
    }


def _effective_subscription_routing_mode(ui_state_dir: str) -> str:
    state = load_subscription_state(ui_state_dir)
    strict_enabled = False
    for item in state.get("subscriptions") if isinstance(state, dict) else []:
        if not isinstance(item, dict):
            continue
        if item.get("enabled", True) is False or item.get("paused"):
            continue
        mode = _clean_routing_mode(item.get("routing_mode"))
        if mode == ROUTING_MODE_SUBSCRIPTION_ONLY:
            return ROUTING_MODE_SUBSCRIPTION_ONLY
        if mode == ROUTING_MODE_STRICT:
            strict_enabled = True
    return ROUTING_MODE_STRICT if strict_enabled else ROUTING_MODE_SAFE


def _subscription_runtime_selector_terms(item: Any) -> List[str]:
    if not isinstance(item, dict):
        return []
    explicit = _read_string_list_value(item, LAST_SELECTOR_TERMS_KEYS)
    if explicit:
        return explicit
    return _derive_selector_terms_from_tags(item.get("last_tags"))


def _subscription_runtime_active(item: Any) -> bool:
    if not isinstance(item, dict) or item.get("paused"):
        return False
    terms = _subscription_runtime_selector_terms(item)
    if not terms:
        return False
    if _read_bool_value(item, LAST_RUNTIME_ACTIVE_KEYS, False):
        return True
    return _subscription_runtime_targets_requested(item)


def _build_runtime_sync_plan(state: Any) -> Dict[str, Any]:
    observatory_terms: List[str] = []
    auto_terms: List[str] = []
    manual_balancers: Dict[str, List[str]] = {}
    seen_observatory: set[str] = set()
    seen_auto: set[str] = set()
    strict_enabled = False
    subscription_only_enabled = False

    for raw_item in state.get("subscriptions") if isinstance(state, dict) else []:
        item = _ensure_runtime_snapshot_defaults(raw_item)
        if not _subscription_runtime_active(item):
            continue
        terms = _subscription_runtime_selector_terms(item)
        if not terms:
            continue
        if _subscription_observatory_enabled(item):
            for term in terms:
                if term not in seen_observatory:
                    seen_observatory.add(term)
                    observatory_terms.append(term)

        if _subscription_auto_rule_enabled(item):
            for term in terms:
                if term not in seen_auto:
                    seen_auto.add(term)
                    auto_terms.append(term)
            mode = _clean_routing_mode(item.get("last_routing_mode"))
            if mode == ROUTING_MODE_SUBSCRIPTION_ONLY:
                subscription_only_enabled = True
            elif mode == ROUTING_MODE_STRICT:
                strict_enabled = True

        for balancer_tag in _subscription_runtime_balancer_tags(item):
            bucket = manual_balancers.setdefault(balancer_tag, [])
            seen_bucket = set(bucket)
            for term in terms:
                if term in seen_bucket:
                    continue
                seen_bucket.add(term)
                bucket.append(term)

    return {
        "observatory_terms": observatory_terms,
        "auto_terms": auto_terms,
        "manual_balancers": manual_balancers,
        "routing_mode": _runtime_routing_mode(
            subscription_only=subscription_only_enabled,
            strict=strict_enabled,
            has_auto_terms=bool(auto_terms),
        ),
        "subscription_only": bool(subscription_only_enabled and auto_terms),
        "has_runtime_targets": bool(observatory_terms or auto_terms or manual_balancers),
    }


def _collect_runtime_subscription_tags(state: Any) -> List[str]:
    tags: List[str] = []
    seen: set[str] = set()
    for item in state.get("subscriptions") if isinstance(state, dict) else []:
        if not isinstance(item, dict):
            continue
        if not _subscription_runtime_targets_requested(item):
            continue
        raw = item.get("last_tags")
        if not isinstance(raw, list):
            continue
        for value in raw:
            tag = str(value or "").strip()
            if not tag or tag in seen:
                continue
            seen.add(tag)
            tags.append(tag)
    return tags


def _effective_runtime_routing_mode_from_state(state: Any) -> str:
    strict_enabled = False
    for item in state.get("subscriptions") if isinstance(state, dict) else []:
        if not isinstance(item, dict):
            continue
        if not _subscription_auto_rule_enabled(item):
            continue
        raw_tags = item.get("last_tags")
        if not isinstance(raw_tags, list):
            continue
        if not any(str(tag or "").strip() for tag in raw_tags):
            continue
        mode = _clean_routing_mode(item.get("routing_mode"))
        if mode == ROUTING_MODE_SUBSCRIPTION_ONLY:
            return ROUTING_MODE_SUBSCRIPTION_ONLY
        if mode == ROUTING_MODE_STRICT:
            strict_enabled = True
    return ROUTING_MODE_STRICT if strict_enabled else ROUTING_MODE_SAFE


def _ensure_least_ping_balancer(
    routing: Dict[str, Any],
    *,
    balancer_tag: str,
    selector_tags: List[str],
) -> bool:
    balancers = routing.get("balancers")
    if not isinstance(balancers, list):
        balancers = []
        routing["balancers"] = balancers
    balancer = _find_balancer_by_tag(balancers, balancer_tag)
    if balancer is None:
        balancer = {"tag": balancer_tag}
        balancers.append(balancer)
    before = copy.deepcopy(balancer)
    balancer["tag"] = str(balancer_tag or AUTO_BALANCER_TAG).strip() or AUTO_BALANCER_TAG
    balancer["selector"] = list(selector_tags)
    balancer["strategy"] = {"type": "leastPing"}
    fallback = str(balancer.get("fallbackTag") or AUTO_BALANCER_FALLBACK_TAG).strip() or AUTO_BALANCER_FALLBACK_TAG
    balancer["fallbackTag"] = fallback
    return before != balancer


def _ensure_default_balancer_rule(
    routing: Dict[str, Any],
    *,
    balancer_tag: str,
    subscription_only: bool = False,
    journal: Dict[str, Any] | None = None,
) -> bool:
    rules = routing.get("rules")
    if not isinstance(rules, list):
        rules = []
        routing["rules"] = rules

    candidate_idx = _find_auto_rule_idx(rules)
    if subscription_only:
        mapped = {entry["tag"] for entry in (journal or {}).get("rules", []) if entry.get("to_kind") == "outboundTag"}
        catch_all_idx = _find_subscription_only_catch_all_rule_idx(rules, mapped)
        if catch_all_idx >= 0:
            if journal is not None:
                # Правило владельца сейчас станет служебным: запомнить, каким было.
                displacement.take_over_rule(journal, rules[catch_all_idx], catch_all_idx, AUTO_BALANCER_RULE_TAG)
            if candidate_idx >= 0 and candidate_idx != catch_all_idx:
                rules.pop(candidate_idx)
                if candidate_idx < catch_all_idx:
                    catch_all_idx -= 1
            candidate_idx = catch_all_idx
    if candidate_idx < 0 and not subscription_only:
        for idx, rule in enumerate(rules):
            if _is_default_balancer_rule(rule, balancer_tag):
                candidate_idx = idx
                break

    before_idx = candidate_idx
    if candidate_idx >= 0:
        rule = rules.pop(candidate_idx)
        if not isinstance(rule, dict):
            rule = {}
    else:
        rule = {}
    before_rule = copy.deepcopy(rule)
    allowed = (
        {"type", "balancerTag", "ruleTag", "network"}
        if subscription_only
        else {"type", "balancerTag", "ruleTag", "inboundTag"}
    )
    for key in tuple(rule.keys()):
        if key not in allowed:
            rule.pop(key, None)
    rule["type"] = "field"
    rule["balancerTag"] = str(balancer_tag or AUTO_BALANCER_TAG).strip() or AUTO_BALANCER_TAG
    rule["ruleTag"] = AUTO_BALANCER_RULE_TAG
    if subscription_only:
        rule["network"] = "tcp,udp"
        rule.pop("inboundTag", None)
    else:
        rule["inboundTag"] = ["redirect", "tproxy"]
        rule.pop("network", None)
    insert_at = before_idx if subscription_only and before_idx >= 0 else (
        _choose_subscription_only_insert_index(rules) if subscription_only else _choose_insert_index(rules)
    )
    rules.insert(insert_at, rule)
    return before_idx != insert_at or before_rule != rule


def _remove_auto_balancer_rule(routing: Dict[str, Any]) -> bool:
    rules = routing.get("rules")
    if not isinstance(rules, list):
        return False
    idx = _find_auto_rule_idx(rules)
    if idx < 0:
        return False
    rules.pop(idx)
    return True


def _remove_auto_least_ping_balancer(
    routing: Dict[str, Any],
    *,
    balancer_tag: str,
    removed_tags: set[str],
    previous_selector: List[str],
) -> bool:
    balancers = routing.get("balancers")
    if not isinstance(balancers, list):
        return False

    tag = str(balancer_tag or AUTO_BALANCER_TAG).strip() or AUTO_BALANCER_TAG
    selector_before = _clean_tags_list(previous_selector)
    if selector_before and not all(item in removed_tags for item in selector_before):
        return False

    for idx, item in enumerate(balancers):
        if not isinstance(item, dict):
            continue
        if str(item.get("tag") or "").strip() != tag:
            continue
        if _balancer_strategy_type(item) != "leastping":
            return False
        balancers.pop(idx)
        return True
    return False


def sync_subscription_routing(
    *,
    xray_configs_dir: str,
    add_tags: Iterable[str],
    remove_tags: Iterable[str] | None = None,
    routing_mode: str = ROUTING_MODE_SAFE,
    snapshot: SnapshotCallback | None = None,
) -> Dict[str, Any]:
    add = _clean_tags_list(add_tags)
    remove = set(_clean_tags_list(remove_tags or []))
    if not add and not remove:
        return {"changed": False, "selector": [], "balancer_tag": "", "routing_file": ""}
    mode = _clean_routing_mode(routing_mode)
    subscription_only = mode == ROUTING_MODE_SUBSCRIPTION_ONLY

    routing_path = _config_fragment_path(xray_configs_dir, ROUTING_FILE)
    cfg, routing, normalized_model = _ensure_routing_model(_read_routing_file_for_update(routing_path))
    balancer_tag = _choose_auto_balancer_tag(routing)
    subscription_only_excluded_tags = _subscription_only_excluded_runtime_tags(xray_configs_dir, add) if subscription_only else []
    balancer = _find_balancer_by_tag(routing.get("balancers", []), balancer_tag)
    current_selector = _clean_tags_list(
        balancer.get("selector") if isinstance(balancer, dict) and isinstance(balancer.get("selector"), list) else []
    )

    if subscription_only:
        selector = _clean_tags_list(add)
    else:
        selector = []
        seen: set[str] = set()
        for tag in current_selector:
            if tag in remove or tag in seen:
                continue
            seen.add(tag)
            selector.append(tag)
        for tag in add:
            if tag in seen:
                continue
            seen.add(tag)
            selector.append(tag)

    if selector and not subscription_only:
        for tag in _preserved_balancer_tags(xray_configs_dir):
            if tag in selector:
                continue
            selector.append(tag)

    changed = bool(normalized_model)
    strict_enabled = (
        _routing_mode_migrates_vless(mode)
        and any(tag not in AUTO_BALANCER_PRESERVE_TAGS for tag in selector)
    )
    effective_mode = _runtime_routing_mode(
        subscription_only=subscription_only,
        strict=strict_enabled,
        has_auto_terms=bool(selector),
    )
    if selector:
        balancer_changed = _ensure_least_ping_balancer(
            routing,
            balancer_tag=balancer_tag,
            selector_tags=selector,
        )
        rule_changed = _ensure_default_balancer_rule(
            routing,
            balancer_tag=balancer_tag,
            subscription_only=subscription_only,
        )
        migrate_stats = _sync_vless_reality_rules_to_balancer(
            routing,
            balancer_tag=balancer_tag,
            enabled=strict_enabled,
        )
        changed = bool(changed or balancer_changed or rule_changed or migrate_stats.get("changed"))
    else:
        migrate_stats = _sync_vless_reality_rules_to_balancer(
            routing,
            balancer_tag=balancer_tag,
            enabled=False,
        )
        rule_changed = _remove_auto_balancer_rule(routing)
        removed_for_balancer = set(remove)
        if subscription_only:
            removed_for_balancer.update(subscription_only_excluded_tags)
        balancer_changed = _remove_auto_least_ping_balancer(
            routing,
            balancer_tag=balancer_tag,
            removed_tags=removed_for_balancer,
            previous_selector=current_selector,
        )
        changed = bool(changed or rule_changed or balancer_changed or migrate_stats.get("changed"))

    if not changed:
        return {
            "changed": False,
            "selector": selector,
            "balancer_tag": balancer_tag,
            "routing_file": os.path.basename(routing_path),
            "routing_mode": effective_mode,
            "migrated_rules": 0,
            "reverted_rules": 0,
            "skipped_rules": 0,
        }

    _prune_empty_routing_collections(routing)
    raw_changed = _write_jsonc_sidecar_if_changed(
        routing_path,
        cfg,
        header="// Generated by XKeen UI subscriptions (routing sync)",
        snapshot=snapshot,
        preserve_existing_comments=True,
    )
    main_changed = _write_json_if_changed(routing_path, cfg, snapshot=snapshot)
    return {
        "changed": bool(main_changed or raw_changed),
        "selector": selector,
        "balancer_tag": balancer_tag,
        "routing_file": os.path.basename(routing_path),
        "routing_mode": effective_mode,
        "migrated_rules": int(migrate_stats.get("migrated") or 0),
        "reverted_rules": int(migrate_stats.get("reverted") or 0),
        "skipped_rules": int(migrate_stats.get("skipped") or 0),
    }


def _merge_selector_terms(current: Any, extra: Iterable[str]) -> List[str]:
    selector: List[str] = []
    seen: set[str] = set()
    for tag in _clean_tags_list(current if isinstance(current, list) else []):
        if tag in seen:
            continue
        seen.add(tag)
        selector.append(tag)
    for tag in _clean_tags_list(extra):
        if tag in seen:
            continue
        seen.add(tag)
        selector.append(tag)
    return selector


def _subtract_selector_terms(current: Any, removed: Iterable[str]) -> List[str]:
    remove = set(_clean_tags_list(removed))
    if not remove:
        return _clean_tags_list(current if isinstance(current, list) else [])
    return [
        tag
        for tag in _clean_tags_list(current if isinstance(current, list) else [])
        if tag not in remove
    ]


def _replace_existing_balancer_selector_terms(
    routing: Dict[str, Any],
    *,
    balancer_tag: str,
    remove_terms: Iterable[str],
    add_terms: Iterable[str],
) -> bool:
    balancers = routing.get("balancers")
    if not isinstance(balancers, list):
        return False
    balancer = _find_balancer_by_tag(balancers, balancer_tag)
    if balancer is None:
        return False
    before = copy.deepcopy(balancer)
    selector = _subtract_selector_terms(balancer.get("selector"), remove_terms)
    balancer["selector"] = _merge_selector_terms(selector, add_terms)
    return before != balancer


def _update_existing_balancer_selector(
    routing: Dict[str, Any],
    *,
    balancer_tag: str,
    selector_terms: Iterable[str],
) -> bool:
    balancers = routing.get("balancers")
    if not isinstance(balancers, list):
        return False
    balancer = _find_balancer_by_tag(balancers, balancer_tag)
    if balancer is None:
        return False
    before = copy.deepcopy(balancer)
    balancer["selector"] = _merge_selector_terms(balancer.get("selector"), selector_terms)
    return before != balancer


def _replace_existing_balancer_selector(
    routing: Dict[str, Any],
    *,
    balancer_tag: str,
    selector_terms: Iterable[str],
) -> bool:
    balancers = routing.get("balancers")
    if not isinstance(balancers, list):
        return False
    balancer = _find_balancer_by_tag(balancers, balancer_tag)
    if balancer is None:
        return False
    before = copy.deepcopy(balancer)
    balancer["selector"] = _clean_tags_list(selector_terms)
    return before != balancer


def _remove_balancer_by_tag_if_leastping(
    routing: Dict[str, Any],
    *,
    balancer_tag: str,
) -> bool:
    balancers = routing.get("balancers")
    if not isinstance(balancers, list):
        return False
    tag = str(balancer_tag or AUTO_BALANCER_TAG).strip() or AUTO_BALANCER_TAG
    for idx, item in enumerate(balancers):
        if not isinstance(item, dict):
            continue
        if str(item.get("tag") or "").strip() != tag:
            continue
        if _balancer_strategy_type(item) != "leastping":
            return False
        balancers.pop(idx)
        return True
    return False


def _normalize_runtime_manual_balancers(plan: Any) -> Dict[str, List[str]]:
    raw = plan.get("manual_balancers") if isinstance(plan, dict) else {}
    out: Dict[str, List[str]] = {}
    for tag, values in raw.items() if isinstance(raw, dict) else []:
        clean_tag = str(tag or "").strip()
        clean_values = _clean_tags_list(values if isinstance(values, list) else [])
        if not clean_tag:
            continue
        out[clean_tag] = clean_values
    return out


def _route_mapping_keys(choice):
    if not isinstance(choice, dict) or not isinstance(choice.get("subscription_id"), str) or not choice["subscription_id"]:
        return []
    keys = choice.get("node_keys", [choice.get("node_key")])
    if not isinstance(keys, list) or not all(isinstance(key, str) and key for key in keys):
        return []
    return keys if len(set(keys)) == len(keys) else []


def _route_mapping_groups(ui_state_dir, configs_dir, routing, state, journal, *, resume=False, include_optional=False):
    from services import dns_over_vless as dov

    dns = dov._load_state(ui_state_dir)
    required_rules = {row["rule_tag"] for row in dns.get("rule_dns") or []}
    if dns.get("enabled"):
        required_rules.add(dov.PROXY_RULE_TAG)
    base = _read_json_file(_config_fragment_path(configs_dir, OUTBOUNDS_FILE), {})
    own = _subscription_outbounds_from_obj(base)
    own += [row["outbound"] for row in journal.get("outbounds", []) if isinstance(row.get("outbound"), dict)]
    own_tags = {row["tag"] for row in own if _is_proxy_outbound(row) and row.get("tag")}
    managed = {row["tag"]: row for row in journal.get("rules", []) if row.get("to_kind") == "outboundTag"}
    optional = {
        row["outbound_tag"]
        for row in dov._rule_dns_candidates(
            {"outbounds": [outbound for outbound in own if isinstance(outbound.get("tag"), str)]},
            {"routing": routing},
        )
        if row["outbound_tag"] in own_tags
    } if include_optional else set()
    if not required_rules and not managed and not optional:
        return []
    affected: Dict[str, List[Dict[str, Any]]] = {}
    required = set()
    for rule in routing.get("rules") or []:
        if not isinstance(rule, dict):
            continue
        tag = rule.get("ruleTag")
        if dov._owned_rule(rule) and tag != dov.PROXY_RULE_TAG:
            continue
        outbound = rule.get("outboundTag")
        entry = managed.get(tag)
        if entry and outbound == entry["to"]:
            outbound = entry["target"]["outboundTag"]
        else:
            entry = None
        if outbound not in own_tags:
            continue
        if tag in required_rules or entry:
            required.add(outbound)
        if tag != dov.PROXY_RULE_TAG:
            affected.setdefault(outbound, []).append({
                key: value for key, value in rule.items() if key not in {"balancerTag", "outboundTag", "type"}
            })
    if not (required or optional):
        return []

    candidates: list[Dict[str, str]] = []
    for sub in state["subscriptions"]:
        if sub.get("paused") and not resume:
            continue
        path = _subscription_output_path(configs_dir, sub)
        if sub.get("paused"):
            paused_path = _paused_store_path(ui_state_dir, path)
            path = paused_path if os.path.isfile(paused_path) else _legacy_paused_config_path(path)
        tags = {item.get("tag") for item in _subscription_outbounds_from_obj(_read_json_file(path, {}))
                if _is_proxy_outbound(item)}
        candidates.extend(
            {"subscription_id": sub["id"], "subscription_name": sub["name"], "node_key": node["key"],
             "node_name": node["name"], "tag": node["tag"], "label": f"{sub['name']} · {node['name']}"}
            for node in sub.get("last_nodes", []) if node.get("tag") in tags
        )
    counts = Counter(candidate["tag"] for candidate in candidates)
    candidates = [candidate for candidate in candidates if counts[candidate["tag"]] == 1]
    saved = state.get(ROUTE_MAPPINGS_KEY) or {}
    groups = []
    for tag in sorted(required | (optional if candidates else set())):
        rules = affected.get(tag, [])
        mandatory = tag in required
        revision = hashlib.sha256(json.dumps([rules, candidates, mandatory], sort_keys=True).encode()).hexdigest()
        choice = saved.get(tag, {})
        keys = _route_mapping_keys(choice)
        selected = [node for node in candidates
                    if node["subscription_id"] == choice.get("subscription_id") and node["node_key"] in keys]
        missing = set(keys) - {node["node_key"] for node in selected}
        names = choice.get("node_names")
        names = names if isinstance(names, dict) else {}
        groups.append({"outbound_tag": tag, "rules": rules, "candidates": candidates,
                       "selected": selected[0] if len(keys) == 1 and selected else None,
                       "selected_nodes": selected,
                       "missing_nodes": [str(names.get(key) or key) for key in keys if key in missing],
                       "revision": revision, "required": mandatory})
    return groups


def _resolve_route_mappings(groups, saved, requested):
    choices = dict(saved)
    if requested is not None:
        if not isinstance(requested, list):
            raise RouteMappingRequired(groups)
        by_tag = {group["outbound_tag"]: group for group in groups}
        submitted = set()
        for row in requested:
            if not isinstance(row, dict) or not isinstance(row.get("outbound_tag"), str):
                raise RouteMappingRequired(groups)
            tag = row["outbound_tag"]
            group = by_tag.get(tag)
            if not group or tag in submitted or row.get("revision") != group["revision"]:
                raise RouteMappingRequired(groups)
            submitted.add(tag)
            if not group["required"] and row.get("subscription_id") is None and row.get("node_key") is None and not row.get("node_keys"):
                choices.pop(tag, None)
                continue
            keys = _route_mapping_keys(row)
            subscription_id = row.get("subscription_id")
            available = {node["node_key"]: node["node_name"] for node in group["candidates"]
                         if node["subscription_id"] == subscription_id}
            if not keys or not set(keys) <= available.keys():
                raise RouteMappingRequired(groups)
            choices[tag] = {"subscription_id": subscription_id, **(
                {"node_key": keys[0]} if len(keys) == 1 else
                {"node_keys": keys, "node_names": {key: available[key] for key in keys}}
            )}
    resolved = {}
    transports = {}
    warnings = []
    for group in groups:
        tag = group["outbound_tag"]
        pair = choices.get(tag, {})
        keys = _route_mapping_keys(pair)
        matches = [node["tag"] for node in group["candidates"]
                   if node["subscription_id"] == pair.get("subscription_id") and node["node_key"] in keys]
        if not matches:
            if group["required"]:
                raise RouteMappingRequired(groups)
            continue
        target = matches[0] if len(keys) == 1 else transport_groups.tag_for(tag)
        if transport_groups.is_group(target):
            transports[target] = matches
            if len(keys) > len(matches):
                warnings.append(f"В группе «{tag}» недоступны: {', '.join(group['missing_nodes'])}.")
        resolved[tag] = target
    return resolved, choices, transports, warnings


def _sync_transport_outbounds(configs_dir, transports, snapshot):
    # Xray appends outbounds from a tail fragment so the default exit stays put.
    path = os.path.join(configs_dir, transport_groups.OUTBOUNDS_FILE)
    legacy_block = build_block_outbound(transport_groups.BLOCK, firewall=False)
    if os.path.isfile(path):
        cfg = _read_json_file(path, None)
        if (not isinstance(cfg, dict) or set(cfg) != {"outbounds"} or not isinstance(cfg["outbounds"], list)
                or not all(isinstance(item, dict) and (
                    item == legacy_block
                    or (item.get("tag") == transport_groups.BLOCK and is_generated_firewall_block(item))
                    or (transport_groups.is_group(item.get("tag")) and item == transport_groups.outbound(item["tag"]))
                ) for item in cfg["outbounds"])):
            raise SubscriptionConfigRejected("Служебный файл выходов группы транспортов был изменён вручную.")
    if transports:
        block = build_block_outbound(transport_groups.BLOCK)
        if block["protocol"] == "freedom" and not apply_sockopt_mark_profile(
            [block], _load_outbounds_sockopt_mark_profile(configs_dir)
        ):
            from services.dns_over_vless import _iter_json_fragments

            members = {node for nodes in transports.values() for node in nodes}
            member_outbounds = [
                item for _, fragment in _iter_json_fragments(configs_dir)
                for item in _subscription_outbounds_from_obj(fragment)
                if item.get("tag") in members
            ]
            apply_sockopt_mark_profile([block], collect_sockopt_mark_profile(member_outbounds))
        outbounds = [transport_groups.outbound(tag) for tag in sorted(transports)] + [block]
        return _write_json_if_changed(path, {"outbounds": outbounds}, snapshot=snapshot)
    if not os.path.isfile(path):
        return False
    if snapshot is not None:
        snapshot(path)
    os.unlink(path)
    return True


def _sync_transport_routes(configs_dir, routing, transports):
    from services import dns_over_vless as dov

    path = os.path.join(configs_dir, transport_groups.OUTBOUNDS_FILE)
    if not transports and not os.path.isfile(path):
        return False
    runtime = dov._collect_runtime(configs_dir, {"routing": routing})
    previous_tags = {row["tag"] for row in runtime["outbounds"] if row["file"] == transport_groups.OUTBOUNDS_FILE
                     and row["protocol"] == "loopback" and transport_groups.is_group(row["tag"])}
    rules = [rule for rule in routing["rules"] if not isinstance(rule, dict)
             or rule.get("ruleTag") not in previous_tags or rule != transport_groups.dispatch_rule(rule["ruleTag"])]
    previous = routing.get("balancers", [])
    balancers = [row for row in previous if not isinstance(row, dict) or row.get("tag") not in previous_tags]
    if any(isinstance(rule, dict) and rule.get("ruleTag") in previous_tags for rule in rules):
        raise SubscriptionConfigRejected("Служебное правило группы транспортов было изменено вручную.")
    if transports:
        owned_tags = set(transports) | {transport_groups.BLOCK}
        if any(row["tag"] in owned_tags and row["file"] != transport_groups.OUTBOUNDS_FILE for row in runtime["outbounds"]):
            raise SubscriptionConfigRejected("Служебный тег группы транспортов уже использован в конфигурации Xray.")
        if (set(transports) & runtime["inbound_tags"]
                or any(inbound in transports and source not in previous_tags for source, inbound in runtime["loopback_targets"].items())
                or any(isinstance(rule, dict) and rule.get("ruleTag") in transports for rule in rules)
                or any(isinstance(pool, dict) and pool.get("tag") in transports for pool in balancers)):
            raise SubscriptionConfigRejected("Служебный тег группы транспортов уже используется в маршрутизации Xray.")
        main_routing = os.path.basename(_config_fragment_path(configs_dir, ROUTING_FILE))
        other_balancers = list(balancers)
        for filename, fragment in dov._iter_json_fragments(configs_dir):
            if filename != main_routing and isinstance(fragment.get("routing"), dict):
                extra = fragment["routing"].get("balancers")
                if isinstance(extra, list):
                    other_balancers.extend(extra)
        if any(
            _selector_term_matches_any_tag(prefix, owned_tags)
            for pool in other_balancers if isinstance(pool, dict) and isinstance(pool.get("selector"), list)
            for prefix in pool["selector"]
        ):
            raise SubscriptionConfigRejected("Селектор существующего балансировщика захватывает выходы группы транспортов.")
        all_tags = [row["tag"] for row in runtime["outbounds"]]
        for tag, nodes in sorted(transports.items()):
            matching = [candidate for candidate in all_tags if candidate.startswith(tuple(nodes))]
            if sorted(matching) != sorted(nodes):
                raise SubscriptionConfigRejected("Теги выбранных транспортов пересекаются с другими выходами Xray.")
            balancers.append({"tag": tag, "selector": nodes, "fallbackTag": transport_groups.BLOCK,
                              "strategy": {"type": "leastLoad", "settings": {"expected": 2, "tolerance": 0.5}}})
        # The loopback must claim resolver traffic before the generic port-53 rule.
        index = next((i for i, rule in enumerate(rules)
                      if not isinstance(rule, dict) or not dov._is_rule_dns_tag(rule.get("ruleTag"))), len(rules))
        rules[index:index] = [transport_groups.dispatch_rule(tag) for tag in sorted(transports)]
    if rules == routing["rules"] and balancers == previous:
        return False
    routing["rules"] = rules
    routing["balancers"] = balancers
    return True


def _prune_route_mappings(choices, routing, journal):
    """Drop saved node choices for outputs that no longer exist anywhere.

    The key of a choice is the owner's original outbound: a rule still points at
    it, or the journal remembers replacing it.  A key seen in neither belongs to
    a rule that was deleted, and keeping it grows the state file for good.
    """
    live = {
        str(rule.get("outboundTag") or "").strip()
        for rule in routing.get("rules") or [] if isinstance(rule, dict)
    }
    live.update(
        str(row.get("target", {}).get("outboundTag") or "").strip()
        for row in journal.get("rules", [])
        if isinstance(row, dict) and row.get("to_kind") == "outboundTag"
    )
    live.discard("")
    return {tag: pair for tag, pair in choices.items() if tag in live}


def sync_subscription_runtime_plan_delta(
    *,
    xray_configs_dir: str,
    previous_plan: Dict[str, Any] | None = None,
    next_plan: Dict[str, Any] | None = None,
    snapshot: SnapshotCallback | None = None,
    journal: Dict[str, Any] | None = None,
    route_targets: Dict[str, str] | None = None,
    transports: Dict[str, List[str]] | None = None,
) -> Dict[str, Any]:
    prev = previous_plan if isinstance(previous_plan, dict) else {}
    nxt = next_plan if isinstance(next_plan, dict) else {}
    journal = journal if journal is not None else {}
    not_returned: List[Dict[str, str]] = []
    returned_subjects: List[str] = []
    early_outbounds_stats: Dict[str, Any] = {}

    prev_observatory_terms = _clean_tags_list(prev.get("observatory_terms") or [])
    next_observatory_terms = _clean_tags_list(nxt.get("observatory_terms") or [])
    prev_auto_terms = _clean_tags_list(prev.get("auto_terms") or [])
    next_auto_terms = _clean_tags_list(nxt.get("auto_terms") or [])
    prev_manual_targets = _normalize_runtime_manual_balancers(prev)
    next_manual_targets = _normalize_runtime_manual_balancers(nxt)
    next_has_runtime_targets = bool(nxt.get("has_runtime_targets"))
    preserved_tags = _preserved_balancer_tags(xray_configs_dir)

    routing_path = _config_fragment_path(xray_configs_dir, ROUTING_FILE)
    cfg, routing, normalized_model = _ensure_routing_model(_read_routing_file_for_update(routing_path))
    changed = bool(normalized_model)

    scenario_skipped_auto_terms = _scenario_owned_auto_terms(routing, next_auto_terms)
    if scenario_skipped_auto_terms:
        skipped = set(scenario_skipped_auto_terms)
        next_auto_terms = [term for term in next_auto_terms if term not in skipped]
        next_has_runtime_targets = bool(next_observatory_terms or next_auto_terms or next_manual_targets)

    next_subscription_only = bool(nxt.get("subscription_only")) and bool(next_auto_terms)
    entering_subscription_only = next_subscription_only and not bool(prev.get("subscription_only"))
    if next_subscription_only and route_targets:
        changed = displacement.retarget_outbounds(journal, routing["rules"], route_targets) or changed

    subscription_only_excluded_tags = (
        _subscription_only_excluded_runtime_tags(xray_configs_dir, next_auto_terms)
        if next_subscription_only
        else []
    )
    observatory_remove_tags = [tag for tag in prev_observatory_terms if tag not in set(next_observatory_terms)]
    if next_subscription_only:
        observatory_remove_tags = _clean_tags_list(observatory_remove_tags + subscription_only_excluded_tags)

    selector: List[str] = []
    balancer_tag = _choose_auto_balancer_tag(routing)
    template_uses_pool = any(
        isinstance(rule, dict)
        and str(rule.get("ruleTag") or "").startswith(TEMPLATE_POOL_RULE_PREFIX)
        and rule.get("balancerTag") == balancer_tag
        for rule in routing["rules"]
    )
    applied_manual_tags: List[str] = []

    # Тег пула выбран выше, пока служебное правило ещё на месте и по нему
    # пул можно узнать: возврат ниже может поставить на его место правило
    # владельца.
    if not next_subscription_only and not displacement.is_empty(journal):
        # Режим «Только подписка» кончился: всё, что он вытеснил у владельца,
        # возвращается на место раньше, чем обычный проход начнёт считать
        # селекторы и правила -- он должен увидеть файл уже со своим хозяином.
        if not isinstance(routing.get("rules"), list):
            routing["rules"] = []
        if not isinstance(routing.get("balancers"), list):
            routing["balancers"] = []
        before_return = copy.deepcopy(routing)
        not_returned += displacement.return_taken_rules(journal, routing["rules"], AUTO_BALANCER_RULE_TAG)
        not_returned += displacement.return_rules(journal, routing["rules"])
        not_returned += displacement.return_balancers(journal, routing["balancers"])
        not_returned += displacement.return_selectors(journal, routing["balancers"])
        changed = bool(changed or before_return != routing)
        returned_subjects = displacement.take_subjects(journal)
        # Серверы владельца -- тоже сейчас: от того, есть ли они в конфиге,
        # зависит, какие теги проход ниже оставит в селекторе пула.
        early_outbounds_stats = _sync_subscription_only_base_outbounds(
            xray_configs_dir=xray_configs_dir,
            enabled=False,
            snapshot=snapshot,
            journal=journal,
        )
        preserved_tags = _preserved_balancer_tags(xray_configs_dir)

    balancer = _find_balancer_by_tag(routing.get("balancers", []), balancer_tag)
    current_selector = _clean_tags_list(
        balancer.get("selector") if isinstance(balancer, dict) and isinstance(balancer.get("selector"), list) else []
    )
    scenario_owned_selector_terms = _scenario_owned_auto_terms(routing, current_selector)

    selected_manual_subscription_only = bool(next_subscription_only and next_manual_targets)
    auto_terms_for_pool = [] if selected_manual_subscription_only else next_auto_terms

    if auto_terms_for_pool:
        remove_terms = (
            prev_auto_terms
            + scenario_skipped_auto_terms
            + scenario_owned_selector_terms
            + (subscription_only_excluded_tags if next_subscription_only else [])
        )
        if next_subscription_only and isinstance(balancer, dict):
            panel_terms = set(
                prev_auto_terms + scenario_skipped_auto_terms + scenario_owned_selector_terms + auto_terms_for_pool
            )
            displacement.displace_selector_terms(
                journal, balancer_tag, [term for term in current_selector if term not in panel_terms]
            )
        selector = [] if next_subscription_only else _subtract_selector_terms(current_selector, remove_terms)
        if template_uses_pool and _balancer_strategy_type(balancer) == "random":
            selector = _subtract_selector_terms(selector, [balancer.get("fallbackTag") or AUTO_BALANCER_FALLBACK_TAG])
        selector = _merge_selector_terms(selector, auto_terms_for_pool)
        if not next_subscription_only:
            selector = _merge_selector_terms(selector, preserved_tags)
        changed = bool(
            _ensure_least_ping_balancer(
                routing,
                balancer_tag=balancer_tag,
                selector_tags=selector,
            )
            or changed
        )
        if template_uses_pool:
            changed = _remove_auto_balancer_rule(routing) or changed
        else:
            changed = _ensure_default_balancer_rule(
                routing,
                balancer_tag=balancer_tag,
                subscription_only=next_subscription_only,
                journal=journal,
            ) or changed
    else:
        changed = bool(_remove_auto_balancer_rule(routing) or changed)
        if isinstance(balancer, dict):
            selector = _subtract_selector_terms(
                current_selector,
                prev_auto_terms + scenario_skipped_auto_terms + scenario_owned_selector_terms,
            )
            non_preserved_selector = [tag for tag in selector if tag not in preserved_tags]
            if template_uses_pool and not non_preserved_selector:
                before_balancer = copy.deepcopy(balancer)
                fallback = balancer.get("fallbackTag") or AUTO_BALANCER_FALLBACK_TAG
                balancer.update(selector=[fallback], strategy={"type": "random"})
                changed = changed or before_balancer != balancer
                selector = []
            elif non_preserved_selector:
                before_balancer = copy.deepcopy(balancer)
                balancer["selector"] = selector
                changed = bool(before_balancer != balancer or changed)
            else:
                changed = bool(_remove_balancer_by_tag_if_leastping(routing, balancer_tag=balancer_tag) or changed)
                selector = []

    manual_tags = sorted(set(prev_manual_targets) | set(next_manual_targets))
    for tag in manual_tags:
        if selected_manual_subscription_only and (next_manual_targets.get(tag) or []):
            manual_balancer = _find_balancer_by_tag(routing.get("balancers", []), tag)
            if isinstance(manual_balancer, dict):
                panel_terms = set(prev_manual_targets.get(tag) or []) | set(next_manual_targets.get(tag) or [])
                own_terms = _clean_tags_list(
                    manual_balancer.get("selector") if isinstance(manual_balancer.get("selector"), list) else []
                )
                displacement.displace_selector_terms(
                    journal, tag, [term for term in own_terms if term not in panel_terms]
                )
            manual_changed = _replace_existing_balancer_selector(
                routing,
                balancer_tag=tag,
                selector_terms=next_manual_targets.get(tag) or [],
            )
        else:
            manual_changed = _replace_existing_balancer_selector_terms(
                routing,
                balancer_tag=tag,
                remove_terms=prev_manual_targets.get(tag) or [],
                add_terms=next_manual_targets.get(tag) or [],
            )
        if manual_changed:
            changed = True
        if (next_manual_targets.get(tag) or []) and _find_balancer_by_tag(routing.get("balancers", []), tag) is not None:
            applied_manual_tags.append(tag)

    strict_enabled = (
        _routing_mode_migrates_vless(nxt.get("routing_mode"))
        and any(tag not in AUTO_BALANCER_PRESERVE_TAGS for tag in auto_terms_for_pool)
    )
    effective_mode = (
        ROUTING_MODE_SUBSCRIPTION_ONLY
        if next_subscription_only
        else _runtime_routing_mode(
            subscription_only=False,
            strict=strict_enabled,
            has_auto_terms=bool(auto_terms_for_pool),
        )
    )
    migrate_stats = _sync_vless_reality_rules_to_balancer(
        routing,
        balancer_tag=balancer_tag,
        enabled=bool(auto_terms_for_pool) and strict_enabled,
    )
    retarget_stats = (
        _subscription_only_retarget_proxy_rules(routing, balancer_tag=balancer_tag, journal=journal)
        if next_subscription_only and not selected_manual_subscription_only
        else {"changed": False, "retargeted": 0}
    )
    prune_stats = (
        _subscription_only_remove_unused_manual_balancers(
            routing,
            balancer_tag=balancer_tag,
            manual_tags=subscription_only_excluded_tags,
            journal=journal,
        )
        if next_subscription_only and not selected_manual_subscription_only
        else {"changed": False, "removed": 0}
    )
    outbounds_stats = _sync_subscription_only_base_outbounds(
        xray_configs_dir=xray_configs_dir,
        enabled=next_subscription_only,
        snapshot=snapshot,
        journal=journal,
    )
    if early_outbounds_stats.get("changed") or early_outbounds_stats.get("skipped"):
        outbounds_stats = early_outbounds_stats
    not_returned += list(outbounds_stats.get("skipped") or [])
    changed = bool(changed or retarget_stats.get("changed"))
    changed = bool(changed or prune_stats.get("changed"))
    changed = bool(changed or migrate_stats.get("changed"))
    transports = transports or {}
    changed = _sync_transport_routes(xray_configs_dir, routing, transports) or changed
    transport_outbounds_changed = _sync_transport_outbounds(xray_configs_dir, transports, snapshot)

    routing_changed = False
    if changed:
        routing_header = (
            "// Generated by XKeen UI subscriptions (routing sync)"
            if next_has_runtime_targets
            else ""
        )
        _prune_empty_routing_collections(routing)
        routing_name = os.path.basename(routing_path)
        raw_changed = _write_jsonc_sidecar_if_changed(
            routing_path,
            cfg,
            header=routing_header,
            snapshot=snapshot,
            preserve_existing_comments=True,
            stash_comments=displacement.comment_stash(journal, routing_name) if next_subscription_only else None,
            extra_comments=None if next_subscription_only else displacement.take_comments(journal, routing_name),
        )
        main_changed = _write_json_if_changed(routing_path, cfg, snapshot=snapshot)
        routing_changed = bool(main_changed or raw_changed)

    if next_subscription_only:
        # The same goes for the outbounds this mode excludes: the manual ones
        # have just been moved out of the config, so they no longer make an
        # owner's prefix selector "reach outside the subscription".
        observatory_remove_tags = _clean_tags_list(
            [tag for tag in prev_observatory_terms if tag not in set(next_observatory_terms)]
            + _subscription_only_excluded_runtime_tags(xray_configs_dir, next_auto_terms)
        )

    # Only now: the observatory kind follows the balancer strategies, and the
    # ones that count are those this pass leaves on disk, not those it found.
    observatory_changed = sync_observatory_subjects(
        xray_configs_dir=xray_configs_dir,
        add_tags=next_observatory_terms + (preserved_tags if next_has_runtime_targets and not next_subscription_only else []),
        remove_tags=observatory_remove_tags,
        managed_active=next_has_runtime_targets,
        snapshot=snapshot,
        replace_subjects=entering_subscription_only and bool(next_observatory_terms),
        journal=journal,
        restore_subjects=returned_subjects,
    )
    if transports:
        from services import dns_over_vless as dov

        runtime = dov._collect_runtime(xray_configs_dir, cfg)
        if not set(transports) <= runtime["transport_groups"]:
            raise SubscriptionConfigRejected("Для группы транспортов включите проверку выбранных узлов в подписке.")

    return {
        "skipped": not_returned,
        "baseline_restored": False,
        "observatory_changed": bool(observatory_changed),
        "routing_changed": bool(routing_changed),
        "outbounds_changed": bool(outbounds_stats.get("changed") or transport_outbounds_changed),
        "routing_sync": {
            "changed": bool(routing_changed),
            "selector": selector,
            "balancer_tag": balancer_tag if auto_terms_for_pool else "",
            "routing_file": os.path.basename(routing_path),
            "routing_mode": effective_mode,
            "migrated_rules": (
                int(migrate_stats.get("migrated") or 0)
                + int(retarget_stats.get("retargeted") or 0)
            ),
            "reverted_rules": int(migrate_stats.get("reverted") or 0),
            "skipped_rules": int(migrate_stats.get("skipped") or 0),
            "manual_balancer_tags": applied_manual_tags,
            "scenario_skipped_auto_terms": scenario_skipped_auto_terms,
            "removed_manual_balancers": int(prune_stats.get("removed") or 0),
            "disabled_manual_outbounds": int(outbounds_stats.get("removed") or 0),
        },
        "has_runtime_targets": next_has_runtime_targets,
    }


def sync_subscription_routing_plan(
    *,
    xray_configs_dir: str,
    auto_selector_terms: Iterable[str],
    manual_balancers: Dict[str, List[str]] | None = None,
    routing_mode: str = ROUTING_MODE_SAFE,
    snapshot: SnapshotCallback | None = None,
) -> Dict[str, Any]:
    auto_terms = _clean_tags_list(auto_selector_terms)
    mode = _clean_routing_mode(routing_mode)
    subscription_only = mode == ROUTING_MODE_SUBSCRIPTION_ONLY
    manual_targets = {
        str(tag or "").strip(): _clean_tags_list(values)
        for tag, values in (manual_balancers or {}).items()
        if str(tag or "").strip() and _clean_tags_list(values)
    }
    if not auto_terms and not manual_targets:
        return {
            "changed": False,
            "selector": [],
            "balancer_tag": "",
            "routing_file": "",
            "routing_mode": ROUTING_MODE_SAFE,
            "migrated_rules": 0,
            "reverted_rules": 0,
            "skipped_rules": 0,
            "manual_balancer_tags": [],
        }

    routing_path = _config_fragment_path(xray_configs_dir, ROUTING_FILE)
    cfg, routing, normalized_model = _ensure_routing_model(_read_routing_file_for_update(routing_path))
    changed = bool(normalized_model)
    selector: List[str] = []
    balancer_tag = ""
    migrated_rules = 0
    reverted_rules = 0
    skipped_rules = 0
    applied_manual_tags: List[str] = []

    selected_manual_subscription_only = bool(subscription_only and manual_targets)
    auto_terms_for_pool = [] if selected_manual_subscription_only else auto_terms

    if auto_terms_for_pool:
        balancer_tag = _choose_auto_balancer_tag(routing)
        balancer = _find_balancer_by_tag(routing.get("balancers", []), balancer_tag)
        current_selector = _clean_tags_list(
            balancer.get("selector") if isinstance(balancer, dict) and isinstance(balancer.get("selector"), list) else []
        )
        if subscription_only:
            selector = _merge_selector_terms([], auto_terms_for_pool)
        else:
            selector = _merge_selector_terms(current_selector, auto_terms_for_pool)
            for tag in _preserved_balancer_tags(xray_configs_dir):
                if tag not in selector:
                    selector.append(tag)
        changed = bool(
            _ensure_least_ping_balancer(
                routing,
                balancer_tag=balancer_tag,
                selector_tags=selector,
            )
            or changed
        )
        changed = bool(
            _ensure_default_balancer_rule(
                routing,
                balancer_tag=balancer_tag,
                subscription_only=subscription_only,
            )
            or changed
        )
        strict_enabled = (
            _routing_mode_migrates_vless(mode)
            and any(tag not in AUTO_BALANCER_PRESERVE_TAGS for tag in selector)
        )
        migrate_stats = _sync_vless_reality_rules_to_balancer(
            routing,
            balancer_tag=balancer_tag,
            enabled=strict_enabled,
        )
        changed = bool(changed or migrate_stats.get("changed"))
        migrated_rules = int(migrate_stats.get("migrated") or 0)
        reverted_rules = int(migrate_stats.get("reverted") or 0)
        skipped_rules = int(migrate_stats.get("skipped") or 0)
    else:
        strict_enabled = False
    effective_mode = (
        ROUTING_MODE_SUBSCRIPTION_ONLY
        if subscription_only
        else _runtime_routing_mode(
            subscription_only=False,
            strict=strict_enabled,
            has_auto_terms=bool(auto_terms_for_pool),
        )
    )

    for tag in sorted(manual_targets):
        if selected_manual_subscription_only:
            manual_changed = _replace_existing_balancer_selector(
                routing,
                balancer_tag=tag,
                selector_terms=manual_targets.get(tag) or [],
            )
        else:
            manual_changed = _update_existing_balancer_selector(
                routing,
                balancer_tag=tag,
                selector_terms=manual_targets.get(tag) or [],
            )
        if manual_changed:
            changed = True
        if _find_balancer_by_tag(routing.get("balancers", []), tag) is not None:
            applied_manual_tags.append(tag)

    if not changed:
        return {
            "changed": False,
            "selector": selector,
            "balancer_tag": balancer_tag,
            "routing_file": os.path.basename(routing_path),
            "routing_mode": effective_mode,
            "migrated_rules": migrated_rules,
            "reverted_rules": reverted_rules,
            "skipped_rules": skipped_rules,
            "manual_balancer_tags": applied_manual_tags,
        }

    _prune_empty_routing_collections(routing)
    raw_changed = _write_jsonc_sidecar_if_changed(
        routing_path,
        cfg,
        header="// Generated by XKeen UI subscriptions (routing sync)",
        snapshot=snapshot,
        preserve_existing_comments=True,
    )
    main_changed = _write_json_if_changed(routing_path, cfg, snapshot=snapshot)
    return {
        "changed": bool(main_changed or raw_changed),
        "selector": selector,
        "balancer_tag": balancer_tag,
        "routing_file": os.path.basename(routing_path),
        "routing_mode": effective_mode,
        "migrated_rules": migrated_rules,
        "reverted_rules": reverted_rules,
        "skipped_rules": skipped_rules,
        "manual_balancer_tags": applied_manual_tags,
    }


def _runtime_file_state(configs_dir: str) -> Dict[str, Any]:
    """Compare effective JSON, ignoring whitespace and comments, but preserving list order."""
    result = {}
    for name in sorted(os.listdir(configs_dir)) if os.path.isdir(configs_dir) else []:
        if name.endswith(".json") and os.path.isfile(os.path.join(configs_dir, name)):
            text = load_text(os.path.join(configs_dir, name), default="")
            parsed = _load_jsonc_text(text)
            result[name] = text if parsed is None else parsed
    return result


def _rebuild_subscription_runtime(ui_state_dir: str, *, xray_configs_dir: str, **kwargs) -> Dict[str, Any]:
    before = _runtime_file_state(xray_configs_dir)
    result = _rebuild_subscription_runtime_impl(ui_state_dir, xray_configs_dir=xray_configs_dir, **kwargs)
    after = _runtime_file_state(xray_configs_dir)
    # Restore/reapply can report edits even when the final file equals the original.
    if before == after:
        for flag in ("routing_changed", "observatory_changed", "outbounds_changed"):
            result[flag] = False
    if result.get("dns_route_mapped"):
        from services.dns_over_vless import PROXY_RULE_TAG

        def target(files):
            routing = files.get(os.path.basename(ROUTING_FILE)) or {}
            rules = routing.get("routing", {}).get("rules", []) if isinstance(routing, dict) else []
            return next((row.get("outboundTag") for row in rules
                         if isinstance(row, dict) and row.get("ruleTag") == PROXY_RULE_TAG), None)

        old, new = target(before), target(after)
        if old and new and old != new:
            result["mapped_dns_target"] = (old, new)
    return result


def _rebuild_subscription_runtime_impl(
    ui_state_dir: str,
    *,
    xray_configs_dir: str,
    snapshot: SnapshotCallback | None = None,
    previous_state: Dict[str, Any] | None = None,
    state_override: Dict[str, Any] | None = None,
    rebuild_from_baseline: bool = False,
    route_mappings: Any = None,
    offer_route_mappings: bool = False,
) -> Dict[str, Any]:
    prev_state = _normalize_state(previous_state) if isinstance(previous_state, dict) else load_subscription_state(ui_state_dir)
    next_state = _normalize_state(state_override) if isinstance(state_override, dict) else load_subscription_state(ui_state_dir)
    prev_plan = _build_runtime_sync_plan(prev_state)
    next_plan = _build_runtime_sync_plan(next_state)
    prev_subscription_only = bool(prev_plan.get("subscription_only"))
    next_subscription_only = bool(next_plan.get("subscription_only"))
    # Копии файлов целиком остались только у тех, кто вошёл в «Только
    # подписка» на старой версии: журнала у них нет, и выйти из режима они
    # могут лишь старым путём.  Всем остальным копии больше не нужны.
    legacy_baselines = _normalize_managed_baselines(
        next_state.get(MANAGED_BASELINES_KEY) or load_subscription_state(ui_state_dir).get(MANAGED_BASELINES_KEY)
    )
    journal = _load_displaced(ui_state_dir)
    targets = {}
    transports = {}
    transport_warnings = []
    if next_subscription_only:
        routing_path = _config_fragment_path(xray_configs_dir, ROUTING_FILE)
        _, routing, _ = _ensure_routing_model(_read_routing_file_for_update(routing_path))
        first_application = not prev_subscription_only
        groups = _route_mapping_groups(
            ui_state_dir, xray_configs_dir, routing, next_state, journal,
            include_optional=first_application or route_mappings is not None,
        )
        if offer_route_mappings and first_application and route_mappings is None and any(
            not group["required"] and not group["selected_nodes"] for group in groups
        ):
            raise RouteMappingRequired(groups)
        targets, choices, transports, transport_warnings = _resolve_route_mappings(
            groups, next_state.get(ROUTE_MAPPINGS_KEY) or {}, route_mappings,
        )
        if groups:
            choices = _prune_route_mappings(choices, routing, journal)
            with _STATE_LOCK:
                stored = load_subscription_state(ui_state_dir)
                stored[ROUTE_MAPPINGS_KEY] = choices
                _write_state(ui_state_dir, stored)
    mapped_before = any(row.get("to_kind") == "outboundTag" for row in journal.get("rules", []))
    legacy_mode = bool(legacy_baselines and prev_subscription_only)
    if legacy_baselines and not legacy_mode:
        _seed_journal_from_legacy_baselines(journal, legacy_baselines)
        _clear_subscription_managed_baselines(ui_state_dir)
        _remove_file_if_exists(_disabled_config_path(_config_fragment_path(xray_configs_dir, OUTBOUNDS_FILE)))
    should_restore_baseline = bool(
        legacy_mode
        and rebuild_from_baseline
        and (prev_subscription_only != next_subscription_only)
    )
    if should_restore_baseline:
        restored = _restore_subscription_managed_baselines(
            ui_state_dir,
            xray_configs_dir=xray_configs_dir,
            snapshot=snapshot,
        )
        # Старый путь вернул файлы целиком; всё, что успел записать журнал,
        # относится к тексту, которого больше нет.
        _clear_subscription_managed_baselines(ui_state_dir)
        journal = {}
        _store_displaced(ui_state_dir, journal)
        if not next_plan.get("has_runtime_targets"):
            return {
                "skipped": [],
                "baseline_restored": bool(restored.get("restored")),
                "observatory_changed": bool(restored.get("observatory_changed")),
                "routing_changed": bool(restored.get("routing_changed")),
                "outbounds_changed": bool(restored.get("outbounds_changed")),
                "routing_sync": {
                    "changed": False,
                    "selector": [],
                    "balancer_tag": "",
                    "routing_file": ROUTING_FILE,
                },
                "has_runtime_targets": False,
            }
        empty_plan = _build_runtime_sync_plan({"subscriptions": []})
        rebuilt = sync_subscription_runtime_plan_delta(
            xray_configs_dir=xray_configs_dir,
            previous_plan=empty_plan,
            next_plan=next_plan,
            snapshot=snapshot,
            journal=journal,
            route_targets=targets,
            transports=transports,
        )
        _store_displaced(ui_state_dir, journal)
        rebuilt["baseline_restored"] = bool(restored.get("restored"))
        rebuilt["observatory_changed"] = bool(
            restored.get("observatory_changed") or rebuilt.get("observatory_changed")
        )
        rebuilt["routing_changed"] = bool(restored.get("routing_changed") or rebuilt.get("routing_changed"))
        rebuilt["outbounds_changed"] = bool(restored.get("outbounds_changed") or rebuilt.get("outbounds_changed"))
        return {**rebuilt, "dns_route_mapped": bool(targets or mapped_before), "transport_warnings": transport_warnings}
    result = sync_subscription_runtime_plan_delta(
        xray_configs_dir=xray_configs_dir,
        previous_plan=prev_plan,
        next_plan=next_plan,
        snapshot=snapshot,
        journal=journal,
        route_targets=targets,
        transports=transports,
    )
    if not result.get("has_runtime_targets"):
        undone = _undo_observatory_conversion(xray_configs_dir, journal, snapshot=snapshot)
        result["observatory_changed"] = bool(result.get("observatory_changed") or undone)
    _store_displaced(ui_state_dir, journal)
    result["dns_route_mapped"] = bool(targets or mapped_before)
    result["transport_warnings"] = transport_warnings
    return result


def _fill_plain_observatory_defaults(section: Dict[str, Any]) -> None:
    section.setdefault("probeUrl", DEFAULT_PROBE_URL)
    section.setdefault("probeInterval", "60s")
    section.setdefault("enableConcurrency", True)


def _apply_observatory_plan(
    xray_configs_dir: str,
    *,
    add: List[str],
    remove: set[str],
    replace_subjects: bool,
    managed_active: bool,
    convert_kind: bool,
    snapshot: SnapshotCallback | None,
    journal: Dict[str, Any] | None = None,
    restore: List[str] | None = None,
) -> bool:
    configs_dir = str(xray_configs_dir or "")
    # A broken 07_observatory.json must still stop the caller, as it did before.
    loaded = _load_observatory(os.path.join(configs_dir, OBSERVATORY_FILE), strict_existing=True)

    catalog = collect_catalog(configs_dir)
    want_burst = bool(catalog["has_least_load"])
    keep = locate_section(catalog)
    # The core merges the directory into one config with one section of a kind,
    # and reads the plain one when both kinds are there.  Whatever is not kept
    # -- the other kind, an earlier section of the same kind -- is folded in.
    drops = [item for item in catalog["sections"] if item is not keep]

    if keep is None:
        if not add:
            return False
        if any(kind in loaded for kind in KINDS):
            # The file has a section the catalog could not make out; writing a
            # fresh one would replace what the owner put there.
            return False

    kind = keep["kind"] if keep is not None else (KIND_BURST if want_burst else KIND_PLAIN)
    target_file = keep["file"] if keep is not None else OBSERVATORY_FILE
    section: Dict[str, Any] = copy.deepcopy(keep["section"]) if keep is not None else {}
    own_subjects = clean_selectors(section.get("subjectSelector"))

    subjects: List[str] = []
    if replace_subjects:
        # "Subscription only" narrows probing to the subscription's nodes.  A
        # selector that already means exactly that -- a prefix of our tags that
        # reaches none of the excluded outbounds -- stays as the owner wrote it.
        subjects = [
            item
            for item in own_subjects
            if any(tag.startswith(item) for tag in add) and not any(other.startswith(item) for other in remove)
        ]
        if journal is not None:
            # То, что режим убрал из проб владельца, вернётся при выходе из него.
            displacement.displace_subjects(journal, [item for item in own_subjects if item not in subjects])
    else:
        subjects = [item for item in own_subjects if item not in remove]
        for drop in drops:
            for item in clean_selectors(drop["section"].get("subjectSelector")):
                if item not in remove and item not in subjects:
                    subjects.append(item)
    for tag in add:
        # The core matches selectors by prefix, so a covered tag adds nothing.
        if covers(subjects, tag):
            continue
        subjects.append(tag)
    for item in restore or []:
        # Селекторы владельца, вытесненные режимом «Только подписка».
        if item in remove or covers(subjects, item):
            continue
        subjects.append(item)
    if subjects != own_subjects:
        # Otherwise the key stays as the owner wrote it: absent, or with repeats.
        section["subjectSelector"] = subjects

    if keep is None:
        if kind == KIND_BURST:
            section = new_burst_section(subjects, DEFAULT_PROBE_URL)
        else:
            _fill_plain_observatory_defaults(section)
    else:
        if kind == KIND_PLAIN and add and not keep["section"]:
            # An empty section is a placeholder, not a choice: finish it.
            _fill_plain_observatory_defaults(section)
        if kind == KIND_PLAIN and want_burst and convert_kind:
            if journal is not None:
                # Убрать теги мало, чтобы вернуть секцию владельца: запомнить её.
                displacement.remember_plain_observatory(journal, target_file, keep["section"])
            section = burst_from_plain(section, DEFAULT_PROBE_URL)
            kind = KIND_BURST

    if keep is not None and not drops and kind == keep["kind"] and section == keep["section"]:
        # Nothing to say: leave the owner's file, its comments and layout alone.
        return False

    header = "// Generated by XKeen UI subscriptions (observatory subjects)" if managed_active else ""
    changed = False

    target_path = os.path.join(configs_dir, target_file)
    target_obj = replace_section(read_fragment(target_path) or {}, kind, section)
    changed = bool(
        _write_jsonc_sidecar_if_changed(
            target_path, target_obj, header=header, snapshot=snapshot, preserve_existing_comments=True
        )
        or changed
    )
    changed = bool(_write_json_if_changed(target_path, target_obj, snapshot=snapshot) or changed)

    dropped_by_file: Dict[str, List[str]] = {}
    for drop in drops:
        # A twin in the kept file is already gone: replace_section left one key.
        if drop["file"] != target_file:
            dropped_by_file.setdefault(drop["file"], []).append(drop["kind"])
    for drop_file, drop_kinds in dropped_by_file.items():
        drop_path = os.path.join(configs_dir, drop_file)
        drop_obj = read_fragment(drop_path) or {}
        for drop_kind in drop_kinds:
            drop_obj.pop(drop_kind, None)
        changed = bool(
            _write_jsonc_sidecar_if_changed(
                drop_path, drop_obj, header="", snapshot=snapshot, preserve_existing_comments=True
            )
            or changed
        )
        changed = bool(_write_json_if_changed(drop_path, drop_obj, snapshot=snapshot) or changed)

    return changed


def sync_observatory_subjects(
    *,
    xray_configs_dir: str,
    add_tags: Iterable[str],
    remove_tags: Iterable[str] | None = None,
    managed_active: bool | None = None,
    snapshot: SnapshotCallback | None = None,
    replace_subjects: bool = False,
    journal: Dict[str, Any] | None = None,
    restore_subjects: Iterable[str] | None = None,
) -> bool:
    add = [str(t or "").strip() for t in add_tags if str(t or "").strip()]
    remove = {str(t or "").strip() for t in (remove_tags or []) if str(t or "").strip()}
    restore = [str(t or "").strip() for t in (restore_subjects or []) if str(t or "").strip()]
    if not add and not remove and not replace_subjects and not restore:
        return False
    return _apply_observatory_plan(
        xray_configs_dir,
        add=add,
        remove=remove,
        replace_subjects=replace_subjects,
        managed_active=bool(add) if managed_active is None else bool(managed_active),
        # Removing tags alone never switches the kind; going back to the
        # owner's original file is _undo_observatory_conversion's job.
        convert_kind=bool(add),
        snapshot=snapshot,
        journal=journal,
        restore=restore,
    )


def preview_subscription(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Fetch and parse a subscription URL without saving anything to disk.

    Mirrors the parse path of :func:`refresh_subscription` but performs no
    state mutation, no file writes, no observatory/routing sync, and no
    Xray restart. Used by the modal's "Предпросмотр" button so users can
    inspect, filter, and exclude nodes before committing the subscription.
    """
    data = payload if isinstance(payload, dict) else {}
    url = str(data.get("url") or "").strip()
    if not url:
        raise ValueError("url is required")

    tag_prefix = _clean_tag_prefix(data.get("tag") or data.get("name") or _default_id_from_url(url), "sub")
    name_filter = _stored_filter_value(data, NAME_FILTER_KEYS)
    type_filter = _stored_filter_value(data, TYPE_FILTER_KEYS)
    transport_filter = _stored_filter_value(data, TRANSPORT_FILTER_KEYS)
    excluded = _read_string_list_value(data, EXCLUDED_NODE_KEYS_KEYS)
    _compile_regex_filter(name_filter, "фильтра имени")
    _compile_regex_filter(type_filter, "фильтра типа")
    _compile_regex_filter(transport_filter, "фильтра транспорта")

    request_profile = normalize_request_profile(data.get("request_profile"))
    if request_profile["mode"] == "auto":
        body, headers, fetch_meta = fetch_subscription_body_for_xray(url)
    else:
        body, headers, fetch_meta = fetch_subscription_body_for_xray(
            url,
            request_profile=request_profile,
        )
    source = _describe_xray_source(body, headers, url)
    body = source.content
    links = parse_subscription_links(body)
    hwid_placeholder_links = _subscription_links_are_hwid_placeholders(links)
    unsupported_client_links = _subscription_links_are_unsupported_client_placeholders(links)
    placeholder_links = hwid_placeholder_links or unsupported_client_links
    if links and placeholder_links:
        source_format = "unsupported-client-placeholder" if unsupported_client_links else "hwid-placeholder"
        outbounds, errors, stats = [], [], _placeholder_subscription_stats(links)
    elif links:
        source_format = "links"
        outbounds, errors, stats = build_subscription_outbounds(
            links,
            tag_prefix=tag_prefix,
            name_filter=name_filter,
            type_filter=type_filter,
            transport_filter=transport_filter,
            excluded_node_keys=excluded,
        )
    else:
        source_format = "xray-json"
        outbounds, errors, stats = build_subscription_json_outbounds(
            body,
            tag_prefix=tag_prefix,
            name_filter=name_filter,
            type_filter=type_filter,
            transport_filter=transport_filter,
            excluded_node_keys=excluded,
        )

    nodes = _normalize_last_nodes(stats.get("nodes"))
    source_count = int(stats.get("source_count") or 0)
    filtered_out_count = int(stats.get("filtered_out_count") or 0)
    profile_interval = _parse_profile_interval_hours({**source.metadata, **headers})
    usage = parse_subscription_userinfo(source.metadata.get("subscription-userinfo"))

    fetch_warnings = [str(item) for item in fetch_meta.get("warnings", []) if str(item or "").strip()]
    warnings = fetch_warnings + source.warnings + list(stats.get("warnings", [])) + _subscription_result_warnings(nodes)

    native = {}
    if data.get("_native_owner") and source.format == "xray":
        from services.xray_native_subscription import remember

        native = remember(data["_native_owner"], body)

    return {
        "ok": True,
        "nodes": nodes,
        "count": len(outbounds),
        "source_count": source_count,
        "filtered_out_count": filtered_out_count,
        "warnings": warnings,
        "errors": errors,
        "source_format": source_format,
        "fetch_mode": str(fetch_meta.get("fetch_mode") or "direct"),
        "hwid_response_headers": fetch_meta.get("hwid_response_headers") or {},
        "hwid_limit_info": fetch_meta.get("hwid_limit_info") or {},
        "profile_update_interval_hours": profile_interval,
        "tag_prefix": tag_prefix,
        **({"subscription_usage": usage} if usage else {}),
        **native,
    }


@_serialize_config_update
def refresh_subscription(
    ui_state_dir: str,
    sub_id: str,
    *,
    xray_configs_dir: str,
    snapshot: SnapshotCallback | None = None,
    restart_xkeen: RestartCallback | None = None,
    restart: bool = True,
    route_mappings: Any = None,
    offer_route_mappings: bool = False,
) -> Dict[str, Any]:
    # A manual request can arrive while the scheduler is downloading this source.
    # Keep the lock alive locally; unused subscription IDs do not accumulate.
    key = (os.path.realpath(ui_state_dir), _clean_id(sub_id))
    with _STATE_LOCK:
        lock = _REFRESH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _REFRESH_LOCKS[key] = lock
    with lock:
        return _refresh_subscription_impl(
            ui_state_dir, sub_id, xray_configs_dir=xray_configs_dir,
            snapshot=snapshot, restart_xkeen=restart_xkeen, restart=restart,
            route_mappings=route_mappings,
            offer_route_mappings=offer_route_mappings,
        )


def _refresh_subscription_impl(
    ui_state_dir: str,
    sub_id: str,
    *,
    xray_configs_dir: str,
    snapshot: SnapshotCallback | None = None,
    restart_xkeen: RestartCallback | None = None,
    restart: bool = True,
    route_mappings: Any = None,
    offer_route_mappings: bool = False,
) -> Dict[str, Any]:
    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        idx, sub = _find_subscription(state, sub_id)
        if idx < 0 or sub is None:
            raise KeyError("subscription not found")
        sub = dict(sub)

    if sub.get("paused"):
        # Writing the fragment would put this one subscription back to work
        # behind the switch.  Not a failed download either, so the record of
        # the last real refresh stays as it is.
        return {
            "id": sub.get("id"),
            "ok": False,
            "code": "subscriptions_paused",
            "error": "Подписки приостановлены. Возобновите их, чтобы обновить.",
            "changed": False,
            "restarted": False,
        }

    result: Dict[str, Any] = {
        "id": sub.get("id"),
        "ok": False,
        "changed": False,
        "observatory_changed": False,
        "routing_changed": False,
        "outbounds_changed": False,
        "restarted": False,
        "count": 0,
        "source_count": 0,
        "filtered_out_count": 0,
        "warnings": [],
        "last_nodes": [],
        "tags": [],
        "errors": [],
        "source_format": "",
        "manual_edits_preserved": 0,
        "manual_exclusions_added": 0,
        "manual_exclusions_migrated": 0,
    }
    now_ts = _now()
    source_count = 0
    filtered_out_count = 0
    preview_nodes: List[Dict[str, Any]] = []
    guard: xray_transactions.MemoryGuard | None = None
    sub_before_writes: Dict[str, Any] = {}
    node_latency: Dict[str, Dict[str, Any]] = _prune_node_latency_map(sub.get("node_latency"), _normalize_last_nodes(sub.get("last_nodes")))
    node_tcp_latency: Dict[str, Dict[str, Any]] = _prune_node_latency_map(
        sub.get("node_tcp_latency"), _normalize_last_nodes(sub.get("last_nodes"))
    )
    fetch_meta: Dict[str, Any] = {}

    try:
        request_profile = normalize_request_profile(sub.get("request_profile"))
        fetch_cache = _BATCH_FETCH_CACHE.get()
        fetch_key = (str(sub.get("url") or ""), json.dumps(request_profile, sort_keys=True))
        cached = fetch_cache.get(fetch_key) if fetch_cache is not None else None
        if isinstance(cached, Exception):
            raise cached
        if cached is None:
            try:
                if request_profile["mode"] == "auto":
                    cached = fetch_subscription_body_for_xray(str(sub.get("url") or ""))
                else:
                    cached = fetch_subscription_body_for_xray(str(sub.get("url") or ""), request_profile=request_profile)
            except Exception as exc:
                if fetch_cache is not None:
                    fetch_cache[fetch_key] = exc
                raise
            if fetch_cache is not None:
                fetch_cache[fetch_key] = cached
        body, headers, fetch_meta = copy.deepcopy(cached)
        source = _describe_xray_source(body, headers, str(sub.get("url") or ""))
        body = source.content
        headers = {**source.metadata, **headers}
        fetch_meta["warnings"] = [*fetch_meta.get("warnings", []), *source.warnings]
        links = parse_subscription_links(body)
        placeholder_links = _subscription_links_are_hwid_placeholders(links)
        unsupported_client_links = _subscription_links_are_unsupported_client_placeholders(links)
        placeholder_links = placeholder_links or unsupported_client_links
        excluded_node_keys = _read_string_list_value(sub, EXCLUDED_NODE_KEYS_KEYS)

        def _build_with_exclusions(keys: List[str]):
            if links and placeholder_links:
                return "hwid-placeholder", [], [], _placeholder_subscription_stats(links)
            if links:
                built_outbounds, built_errors, built_stats = build_subscription_outbounds(
                    links,
                    tag_prefix=str(sub.get("tag") or sub.get("id") or "sub"),
                    name_filter=str(sub.get("name_filter") or ""),
                    type_filter=str(sub.get("type_filter") or ""),
                    transport_filter=str(sub.get("transport_filter") or ""),
                    excluded_node_keys=keys,
                )
                return "links", built_outbounds, built_errors, built_stats
            built_outbounds, built_errors, built_stats = build_subscription_json_outbounds(
                body,
                tag_prefix=str(sub.get("tag") or sub.get("id") or "sub"),
                name_filter=str(sub.get("name_filter") or ""),
                type_filter=str(sub.get("type_filter") or ""),
                transport_filter=str(sub.get("transport_filter") or ""),
                excluded_node_keys=keys,
            )
            return "xray-json", built_outbounds, built_errors, built_stats

        source_format, outbounds, errors, stats = _build_with_exclusions(excluded_node_keys)
        source_count = int(stats.get("source_count") or 0)
        filtered_out_count = int(stats.get("filtered_out_count") or 0)
        preview_nodes = _normalize_last_nodes(stats.get("nodes"))
        # State created before stable JSON node keys were introduced stores a
        # hash of the provider's complete outbound.  Carry those exclusions to
        # the new key when the normalized endpoint metadata still identifies
        # the same node, then rebuild once with the migrated keys applied.
        previous_nodes = _normalize_last_nodes(sub.get("last_nodes"))
        migrated_excluded_keys, migrated_count = _remap_subscription_excluded_keys(
            previous_nodes,
            excluded_node_keys,
            preview_nodes,
        )
        if migrated_count and migrated_excluded_keys != excluded_node_keys:
            excluded_node_keys = migrated_excluded_keys
            sub["excluded_node_keys"] = excluded_node_keys
            result["manual_exclusions_migrated"] = migrated_count
            source_format, outbounds, errors, stats = _build_with_exclusions(excluded_node_keys)
            source_count = int(stats.get("source_count") or 0)
            filtered_out_count = int(stats.get("filtered_out_count") or 0)
            preview_nodes = _normalize_last_nodes(stats.get("nodes"))
        node_latency = _prune_node_latency_map(node_latency, preview_nodes)
        node_tcp_latency = _prune_node_latency_map(node_tcp_latency, preview_nodes)
        if placeholder_links and not outbounds:
            raise RuntimeError(
                "Провайдер не принял клиент или HWID и вернул служебную заглушку вместо реальных узлов."
                if unsupported_client_links
                else "Провайдер вернул HWID-заглушку вместо реальных узлов."
            )
        manual_exclusions_added = 0
        locked_excluded_keys, locked_added = _extend_manual_selection_exclusions_for_new_nodes(
            sub,
            excluded_node_keys,
            preview_nodes,
        )
        if locked_added:
            excluded_node_keys = locked_excluded_keys
            sub["excluded_node_keys"] = excluded_node_keys
            manual_exclusions_added += locked_added
            source_format, outbounds, errors, stats = _build_with_exclusions(excluded_node_keys)
            source_count = int(stats.get("source_count") or 0)
            filtered_out_count = int(stats.get("filtered_out_count") or 0)
            preview_nodes = _normalize_last_nodes(stats.get("nodes"))
            node_latency = _prune_node_latency_map(node_latency, preview_nodes)
            node_tcp_latency = _prune_node_latency_map(node_tcp_latency, preview_nodes)
        if not links and not outbounds:
            raise RuntimeError(next(iter(stats.get("warnings", [])), "no_supported_proxies"))
        if source_count > 0 and not outbounds and filtered_out_count >= source_count:
            raise RuntimeError("Ни один узел не подошёл под фильтры подписки.")
        if not outbounds:
            raise RuntimeError(next(iter(stats.get("warnings", [])), "no_valid_outbounds"))

        output_path = _subscription_output_path(xray_configs_dir, sub)
        manual_overrides = _collect_subscription_manual_overrides(sub, output_path, outbounds, preview_nodes)
        manual_deleted_keys = _clean_string_list(manual_overrides.get("deleted_node_keys"))
        if manual_deleted_keys:
            merged_excluded = _clean_string_list(excluded_node_keys + manual_deleted_keys)
            deleted_exclusions_added = max(0, len(merged_excluded) - len(excluded_node_keys))
            if deleted_exclusions_added:
                excluded_node_keys = merged_excluded
                sub["excluded_node_keys"] = excluded_node_keys
                manual_exclusions_added += deleted_exclusions_added
                source_format, outbounds, errors, stats = _build_with_exclusions(excluded_node_keys)
                source_count = int(stats.get("source_count") or 0)
                filtered_out_count = int(stats.get("filtered_out_count") or 0)
                preview_nodes = _normalize_last_nodes(stats.get("nodes"))
                node_latency = _prune_node_latency_map(node_latency, preview_nodes)
                node_tcp_latency = _prune_node_latency_map(node_tcp_latency, preview_nodes)
                if source_count > 0 and not outbounds and filtered_out_count >= source_count:
                    raise RuntimeError("Ни один узел не подошёл под фильтры подписки.")
                if not outbounds:
                    raise RuntimeError("no_valid_outbounds")

        if bool(sub.get("sockopt_mark_255")):
            set_sockopt_mark(outbounds, 255)
        else:
            mark_profile = _load_outbounds_sockopt_mark_profile(xray_configs_dir)
            apply_sockopt_mark_profile(outbounds, mark_profile)
        generated_baselines = _subscription_generated_baselines(outbounds, preview_nodes)
        outbounds, manual_edits_preserved = _apply_subscription_manual_overrides(outbounds, preview_nodes, manual_overrides)
        if bool(sub.get("sockopt_mark_255")):
            set_sockopt_mark(outbounds, 255)
        tags = [str(ob.get("tag") or "").strip() for ob in outbounds if isinstance(ob, dict) and ob.get("tag")]
        output_obj = {"outbounds": outbounds}
        output_snapshot = _subscription_output_snapshot(snapshot)
        # Слепок -- перед первой записью, а не перед скачиванием: за время
        # сетевого запроса владелец мог сохранить свой файл в редакторе.
        guard = _operation_guard(ui_state_dir, xray_configs_dir)
        sub_before_writes = copy.deepcopy(sub)
        initialized_outbounds = _read_bool_value(sub, ROUTING_AUTO_RULE_KEYS, True) and _ensure_initial_outbounds(
            xray_configs_dir, snapshot, outbounds,
        )
        changed = _write_subscription_output_if_changed(output_path, output_obj, snapshot=output_snapshot)
        current_file_hash = str(manual_overrides.get("current_hash") or "").strip() if isinstance(manual_overrides, dict) else ""
        previous_output_hash = str(sub.get("last_hash") or "").strip()
        accepted_manual_file_change = bool(
            (manual_edits_preserved or manual_exclusions_added)
            and current_file_hash
            and current_file_hash != previous_output_hash
        )
        changed = bool(changed or accepted_manual_file_change)

        ensure_xray_jsonc_dir()
        raw_path = jsonc_path_for(output_path)
        raw_text = (
            f"// Generated by XKeen UI subscription: {sub.get('name') or sub.get('id')}\n"
            + json.dumps(output_obj, ensure_ascii=False, indent=2)
            + "\n"
        )
        try:
            if changed or not os.path.exists(raw_path):
                raw_old = ""
                try:
                    with open(raw_path, "r", encoding="utf-8") as f:
                        raw_old = f.read()
                except Exception:
                    raw_old = ""
                if raw_old != raw_text:
                    if output_snapshot and os.path.exists(raw_path):
                        output_snapshot(raw_path)
                    _atomic_write_text(raw_path, raw_text)
            else:
                raw_old = load_text(raw_path, default="")
                if isinstance(raw_old, str) and raw_old != raw_text and not _jsonc_semantically_matches_subscription_output(raw_old, output_obj):
                    if output_snapshot and os.path.exists(raw_path):
                        output_snapshot(raw_path)
                    _atomic_write_text(raw_path, raw_text)
        except Exception:
            pass

        interval = _clamp_interval(sub.get("interval_hours") or DEFAULT_INTERVAL_HOURS)
        update_subscription_usage(sub, parse_subscription_userinfo(source.metadata.get("subscription-userinfo")))
        profile_interval = _parse_profile_interval_hours(headers)
        if profile_interval is not None:
            sub["profile_update_interval_hours"] = profile_interval
        else:
            sub.pop("profile_update_interval_hours", None)

        fetch_warnings = [str(item) for item in fetch_meta.get("warnings", []) if str(item or "").strip()]
        warnings = fetch_warnings + list(stats.get("warnings", [])) + _subscription_result_warnings(preview_nodes)
        sub.pop("last_error_retry_seconds", None)
        sub.pop("first_scheduled_failure_ts", None)
        runtime_balancer_tags = _read_string_list_value(sub, ROUTING_BALANCER_TAGS_KEYS)
        runtime_auto_rule = _read_bool_value(sub, ROUTING_AUTO_RULE_KEYS, True)
        runtime_active = bool(tags) and bool(
            sub.get("ping_enabled", True)
            or runtime_auto_rule
            or runtime_balancer_tags
        )
        runtime_selector_terms = _derive_selector_terms_from_tags(tags) if runtime_active else []

        sub.update(
            {
                "last_ok": True,
                "last_error": "",
                "last_update_ts": now_ts,
                "last_success_ts": now_ts,
                "last_count": len(outbounds),
                "last_source_count": source_count,
                "last_filtered_out_count": filtered_out_count,
                "last_warnings": warnings,
                "last_nodes": preview_nodes,
                "node_latency": node_latency,
                "node_tcp_latency": node_tcp_latency,
                "last_tags": tags,
                "last_selector_terms": runtime_selector_terms,
                "last_routing_balancer_tags": runtime_balancer_tags,
                "last_routing_auto_rule": runtime_auto_rule,
                "last_routing_mode": _clean_routing_mode(sub.get("routing_mode")),
                "last_runtime_active": runtime_active,
                "last_hash": _subscription_output_hash(output_obj),
                "last_generated_outbounds": generated_baselines,
                "last_errors": errors,
                "last_source_format": source_format,
                "last_fetch_mode": str(fetch_meta.get("fetch_mode") or "direct"),
                "last_hwid_response_headers": fetch_meta.get("hwid_response_headers") or {},
                "last_hwid_limit_info": fetch_meta.get("hwid_limit_info") or {},
                "next_update_ts": next_update(sub, _now() if sub.get("schedule_mode") == "cron" else now_ts),
                "interval_hours": interval,
            }
        )

        sub["scheduled_update_ts"] = sub["next_update_ts"]

        state_for_runtime = load_subscription_state(ui_state_dir)
        previous_state_for_runtime = _normalize_state(copy.deepcopy(state_for_runtime))
        subs_for_runtime = state_for_runtime.get("subscriptions")
        if not isinstance(subs_for_runtime, list):
            subs_for_runtime = []
        replaced = False
        for pos, existing_sub in enumerate(subs_for_runtime):
            if not isinstance(existing_sub, dict):
                continue
            if _clean_id(existing_sub.get("id")) != _clean_id(sub.get("id")):
                continue
            subs_for_runtime[pos] = dict(sub)
            replaced = True
            break
        if not replaced:
            subs_for_runtime.append(dict(sub))
        state_for_runtime["subscriptions"] = subs_for_runtime
        rebuild_stats = _rebuild_subscription_runtime(
            ui_state_dir,
            xray_configs_dir=xray_configs_dir,
            snapshot=snapshot,
            previous_state=previous_state_for_runtime,
            state_override=state_for_runtime,
            rebuild_from_baseline=True,
            route_mappings=route_mappings,
            offer_route_mappings=offer_route_mappings,
        )
        observatory_changed = bool(rebuild_stats.get("observatory_changed"))
        routing_changed = bool(rebuild_stats.get("routing_changed"))
        outbounds_changed = bool(initialized_outbounds or rebuild_stats.get("outbounds_changed"))
        routing_sync = rebuild_stats.get("routing_sync") if isinstance(rebuild_stats.get("routing_sync"), dict) else {}
        if not rebuild_stats.get("has_runtime_targets"):
            _clear_subscription_managed_baselines(ui_state_dir)

        skipped_warning = displaced_skipped_warning(rebuild_stats.get("skipped"))
        rebuild_warnings = [warning for warning in (skipped_warning, *rebuild_stats.get("transport_warnings", [])) if warning]
        if rebuild_warnings:
            warnings = warnings + rebuild_warnings
            sub["last_warnings"] = warnings
        if changed or routing_changed:
            dns_route_note, dns_route_rewritten = _follow_dns_route(
                ui_state_dir, xray_configs_dir, str(routing_sync.get("routing_file") or ""), guard=guard,
                mapped_target=rebuild_stats.get("mapped_dns_target"),
            )
            routing_changed = bool(routing_changed or dns_route_rewritten)
            if dns_route_note:
                warnings = warnings + [dns_route_note]
                sub["last_warnings"] = warnings
        if changed or observatory_changed or routing_changed or outbounds_changed:
            mapped = rebuild_stats.get("dns_route_mapped")
            if mapped:
                _confirm_mapped_dns(ui_state_dir, xray_configs_dir)
                preflight_warning = ""
            else:
                preflight_warning = _confirm_live_config(guard, xray_configs_dir)
            if preflight_warning:
                warnings = warnings + [preflight_warning]
                sub["last_warnings"] = warnings

        sub.update(
            {
                "last_changed": bool(changed),
                "last_observatory_changed": bool(observatory_changed),
                "last_routing_changed": bool(routing_changed),
            }
        )

        restarted = False
        if restart and restart_xkeen and (changed or observatory_changed or routing_changed or outbounds_changed):
            applied = _restart_subscription_update(
                restart_xkeen, guard, xray_configs_dir, "xray-subscription-refresh"
            )
            result.update(applied)
            restarted = applied["restarted"]
            if not restarted and not applied.get("hot_applied"):
                raise RuntimeError(applied["error"])
            if mapped and not _mapped_dns_healthy(ui_state_dir):
                recovered = _rollback_mapped_dns(guard, restart_xkeen, "xray-subscription-refresh")
                result.update(restarted=False, recovered=recovered, code="dns_switch_failed")
                raise SubscriptionConfigRejected("Не удалось проверить Xray и DNS после обновления.")

        result.update(
            {
                "ok": True,
                "changed": bool(changed),
                "observatory_changed": bool(observatory_changed),
                "routing_changed": bool(routing_changed),
                "outbounds_changed": bool(outbounds_changed),
                "restarted": restarted,
                "count": len(outbounds),
                "source_count": source_count,
                "filtered_out_count": filtered_out_count,
                "warnings": warnings,
                "last_nodes": preview_nodes,
                "node_latency": node_latency,
                "tags": tags,
                "errors": errors,
                "source_format": source_format,
                "fetch_mode": str(fetch_meta.get("fetch_mode") or "direct"),
                "hwid_response_headers": fetch_meta.get("hwid_response_headers") or {},
                "hwid_limit_info": fetch_meta.get("hwid_limit_info") or {},
                "manual_edits_preserved": int(manual_edits_preserved),
                "manual_exclusions_added": int(manual_exclusions_added),
                "output_file": os.path.basename(output_path),
                "interval_hours": interval,
                "profile_update_interval_hours": sub.get("profile_update_interval_hours"),
                "routing_file": (routing_sync.get("routing_file") if "routing_sync" in locals() else ""),
                "routing_balancer_tag": (routing_sync.get("balancer_tag") if "routing_sync" in locals() else ""),
                "routing_manual_balancer_tags": list(routing_sync.get("manual_balancer_tags") or []) if "routing_sync" in locals() else [],
                "routing_selector_count": len(routing_sync.get("selector") or []) if "routing_sync" in locals() else 0,
                "routing_mode": (routing_sync.get("routing_mode") if "routing_sync" in locals() else _clean_routing_mode(sub.get("routing_mode"))),
                "routing_migrated_rules": int(routing_sync.get("migrated_rules") or 0) if "routing_sync" in locals() else 0,
                "routing_reverted_rules": int(routing_sync.get("reverted_rules") or 0) if "routing_sync" in locals() else 0,
                "routing_skipped_rules": int(routing_sync.get("skipped_rules") or 0) if "routing_sync" in locals() else 0,
                "routing_removed_manual_balancers": int(routing_sync.get("removed_manual_balancers") or 0) if "routing_sync" in locals() else 0,
                "disabled_manual_outbounds": int(routing_sync.get("disabled_manual_outbounds") or 0) if "routing_sync" in locals() else 0,
                "next_update_ts": sub.get("next_update_ts"),
                "dns_route_mapped": bool(rebuild_stats.get("dns_route_mapped")),
            }
        )
    except RouteMappingRequired as exc:
        if guard is not None:
            guard.restore()
        return {**result, "error": str(exc), "code": "route_mapping_choice_required",
                "route_mappings": exc.groups}
    except Exception as exc:
        if guard is not None:
            # Запись уже началась: на диске не должно остаться ни фрагмента без
            # маршрутизации, ни конфига, который отклонило ядро.  Запись о
            # подписке тоже возвращается -- иначе в ней остались бы теги узлов,
            # которых в конфиге больше нет.
            try:
                guard.restore()
            except Exception:
                pass
            sub.clear()
            sub.update(sub_before_writes)
        interval = _clamp_interval(sub.get("interval_hours") or DEFAULT_INTERVAL_HOURS)
        retry_seconds = _refresh_error_retry_seconds(interval)
        if sub.get("last_ok") is True and not sub.get("last_success_ts"):
            sub["last_success_ts"] = sub.get("last_update_ts")
        scheduled = sub.get("scheduled_update_ts")
        if not scheduled and sub.get("last_ok") is not False:
            scheduled = sub.get("next_update_ts")
        try:
            scheduled = float(scheduled) if scheduled else None
        except (TypeError, ValueError):
            scheduled = None
        if scheduled and not sub.get("scheduled_update_ts"):
            sub["scheduled_update_ts"] = scheduled
        if scheduled and scheduled <= now_ts and not sub.get("first_scheduled_failure_ts"):
            sub["first_scheduled_failure_ts"] = now_ts
        fetch_warnings = [str(item) for item in fetch_meta.get("warnings", []) if str(item or "").strip()]
        sub.update(
            {
                "last_ok": False,
                "last_error": str(exc),
                "last_update_ts": now_ts,
                "last_source_count": source_count,
                "last_filtered_out_count": filtered_out_count,
                "last_warnings": fetch_warnings,
                "last_nodes": preview_nodes or _normalize_last_nodes(sub.get("last_nodes")),
                "node_latency": _prune_node_latency_map(node_latency, preview_nodes or _normalize_last_nodes(sub.get("last_nodes"))),
                "last_fetch_mode": str(fetch_meta.get("fetch_mode") or sub.get("last_fetch_mode") or "direct"),
                "last_hwid_response_headers": fetch_meta.get("hwid_response_headers") or sub.get("last_hwid_response_headers") or {},
                "last_hwid_limit_info": fetch_meta.get("hwid_limit_info") or sub.get("last_hwid_limit_info") or {},
                "next_update_ts": now_ts + retry_seconds if bool(sub.get("enabled", True)) else None,
                "last_error_retry_seconds": retry_seconds,
            }
        )
        result.update(
            {
                "ok": False,
                "error": str(exc),
                "source_count": source_count,
                "filtered_out_count": filtered_out_count,
                "warnings": fetch_warnings,
                "fetch_mode": str(fetch_meta.get("fetch_mode") or "direct"),
                "hwid_response_headers": fetch_meta.get("hwid_response_headers") or {},
                "hwid_limit_info": fetch_meta.get("hwid_limit_info") or {},
                "last_nodes": preview_nodes,
                "node_latency": node_latency,
                "next_update_ts": sub.get("next_update_ts"),
                "retry_after_seconds": retry_seconds,
            }
        )

    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        idx, _old = _find_subscription(state, str(sub.get("id") or sub_id))
        if idx >= 0 and isinstance(state.get("subscriptions"), list):
            state["subscriptions"][idx] = sub
            _write_state(ui_state_dir, _normalize_state(state))

    return result


def subscriptions_paused(ui_state_dir: str) -> bool:
    return any(bool(sub.get("paused")) for sub in list_subscriptions(ui_state_dir))


def _move_config_file(source: str, target: str) -> bool:
    if not os.path.isfile(source):
        return False
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    try:
        os.replace(source, target)
    except OSError:
        # Каталог панели и конфиги ядра могут лежать на разных разделах:
        # переименование между ними не работает, только копия и удаление.
        temp = f"{target}.{uuid.uuid4().hex}.tmp"
        try:
            shutil.copyfile(source, temp)
            os.replace(temp, target)
        except Exception:
            _remove_file_if_exists(temp)
            raise
        os.remove(source)
    return True


def pause_subscriptions(
    ui_state_dir: str,
    *,
    xray_configs_dir: str,
    snapshot: SnapshotCallback | None = None,
) -> Dict[str, Any]:
    """Take every subscription out of the running config, keeping its record.

    The same thing deleting them all does to routing, observatory and the
    owner's outbounds, except that the nodes are set aside instead of removed
    and the settings stay in the list.  Nothing is restarted here.
    """
    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        previous_state = _normalize_state(copy.deepcopy(state))
        targets = [
            sub
            for sub in state.get("subscriptions") or []
            if isinstance(sub, dict) and not sub.get("paused")
        ]
        if not targets:
            return {"paused": [], "changed": False}
        now_ts = _now()
        for sub in targets:
            sub["paused"] = True
            sub["paused_ts"] = now_ts
        next_state = _normalize_state(state)
        _write_state(ui_state_dir, next_state)

    files_moved = False
    for sub in targets:
        output_path = _subscription_output_path(xray_configs_dir, sub)
        files_moved = bool(
            _move_config_file(output_path, _paused_store_path(ui_state_dir, output_path)) or files_moved
        )

    rebuild_stats = _rebuild_subscription_runtime(
        ui_state_dir,
        xray_configs_dir=xray_configs_dir,
        snapshot=snapshot,
        previous_state=previous_state,
        state_override=next_state,
        rebuild_from_baseline=True,
    )
    if not rebuild_stats.get("has_runtime_targets"):
        _clear_subscription_managed_baselines(ui_state_dir)

    observatory_changed = bool(rebuild_stats.get("observatory_changed"))
    routing_changed = bool(rebuild_stats.get("routing_changed"))
    outbounds_changed = bool(rebuild_stats.get("outbounds_changed"))
    return {
        "paused": [str(sub.get("id") or "") for sub in targets],
        "skipped": list(rebuild_stats.get("skipped") or []),
        "changed": bool(files_moved or observatory_changed or routing_changed or outbounds_changed),
        "observatory_changed": observatory_changed,
        "routing_changed": routing_changed,
        "outbounds_changed": outbounds_changed,
        "dns_route_mapped": rebuild_stats.get("dns_route_mapped", False),
        "mapped_dns_target": rebuild_stats.get("mapped_dns_target"),
        "transport_warnings": rebuild_stats.get("transport_warnings", []),
    }


def resume_subscriptions(
    ui_state_dir: str,
    *,
    xray_configs_dir: str,
    snapshot: SnapshotCallback | None = None,
    route_mappings: Any = None,
) -> Dict[str, Any]:
    """Put paused subscriptions back to work with the nodes they were paused with.

    Nothing is downloaded: a subscription whose term came up while it waited is
    picked up by the scheduler afterwards.  Nothing is restarted here.
    """
    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        previous_state = _normalize_state(copy.deepcopy(state))
        targets = [
            sub
            for sub in state.get("subscriptions") or []
            if isinstance(sub, dict) and sub.get("paused")
        ]
        if not targets:
            return {"resumed": [], "changed": False}
        for sub in targets:
            sub["paused"] = False
            sub.pop("paused_ts", None)
        _write_state(ui_state_dir, _normalize_state(state))

    adopt_legacy_paused_files(ui_state_dir, xray_configs_dir)
    files_moved = False
    for sub in targets:
        output_path = _subscription_output_path(xray_configs_dir, sub)
        files_moved = bool(
            _move_config_file(_paused_store_path(ui_state_dir, output_path), output_path) or files_moved
        )

    next_state = load_subscription_state(ui_state_dir)
    rebuild_stats = _rebuild_subscription_runtime(
        ui_state_dir,
        xray_configs_dir=xray_configs_dir,
        snapshot=snapshot,
        previous_state=previous_state,
        state_override=next_state,
        rebuild_from_baseline=True,
        route_mappings=route_mappings,
    )
    if not rebuild_stats.get("has_runtime_targets"):
        _clear_subscription_managed_baselines(ui_state_dir)

    observatory_changed = bool(rebuild_stats.get("observatory_changed"))
    routing_changed = bool(rebuild_stats.get("routing_changed"))
    outbounds_changed = bool(rebuild_stats.get("outbounds_changed"))
    return {
        "resumed": [str(sub.get("id") or "") for sub in targets],
        "skipped": list(rebuild_stats.get("skipped") or []),
        "changed": bool(files_moved or observatory_changed or routing_changed or outbounds_changed),
        "observatory_changed": observatory_changed,
        "routing_changed": routing_changed,
        "outbounds_changed": outbounds_changed,
        "dns_route_mapped": rebuild_stats.get("dns_route_mapped", False),
        "mapped_dns_target": rebuild_stats.get("mapped_dns_target"),
        "transport_warnings": rebuild_stats.get("transport_warnings", []),
    }


def plan_schedule_alignment(ui_state_dir: str) -> Dict[str, Any]:
    """Посчитать общий срок обновления, не трогая состояние."""
    return plan_alignment(list_subscriptions(ui_state_dir), now_ts=_now())


def apply_schedule_alignment(ui_state_dir: str) -> Dict[str, Any]:
    """Свести сроки обновления к одному моменту.

    Подписки не скачиваются и ядро не перезапускается: меняется только
    ``next_update_ts``. Дальше созревшие уходят одной пачкой, а её уже
    обслуживает ``refresh_due_subscriptions`` с единственным перезапуском.
    """
    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        subs = state.get("subscriptions")
        if not isinstance(subs, list):
            subs = []
        plan = plan_alignment(subs, now_ts=_now())
        if not plan["moves"]:
            return plan

        anchor = plan["anchor_ts"]
        targets = {str(move["id"]) for move in plan["moves"]}
        for sub in subs:
            if isinstance(sub, dict) and str(sub.get("id") or "") in targets:
                sub["next_update_ts"] = anchor
                sub["scheduled_update_ts"] = anchor
        _write_state(ui_state_dir, state)

    return plan


def _refresh_lookahead_seconds() -> int:
    """Window used to pull almost-due subscriptions into the current batch.

    Subscriptions added at slightly different moments drift apart and become
    due in different scheduler ticks, which used to cost one Xray restart
    each. Refreshing the ones that would fire within the window together
    realigns their ``next_update_ts`` from a single instant, so afterwards
    they keep landing in the same batch on their own.
    """

    try:
        raw = int(
            os.environ.get("XKEEN_SUBSCRIPTIONS_LOOKAHEAD_SEC", str(DEFAULT_REFRESH_LOOKAHEAD_SECONDS))
            or DEFAULT_REFRESH_LOOKAHEAD_SECONDS
        )
    except Exception:
        raw = DEFAULT_REFRESH_LOOKAHEAD_SECONDS
    return max(0, min(MAX_REFRESH_LOOKAHEAD_SECONDS, raw))


def _refresh_result_needs_restart(result: Any) -> bool:
    if not isinstance(result, dict) or not result.get("ok"):
        return False
    return bool(
        result.get("changed")
        or result.get("observatory_changed")
        or result.get("routing_changed")
        or result.get("outbounds_changed")
    )


@_serialize_config_update
def refresh_due_subscriptions(
    ui_state_dir: str,
    *,
    xray_configs_dir: str,
    snapshot: SnapshotCallback | None = None,
    restart_xkeen: RestartCallback | None = None,
    restart: bool = True,
    include_new: bool = False,
    offer_route_mappings: bool = False,
) -> List[Dict[str, Any]]:
    """Refresh what is due, as one batch with one restart.

    ``include_new`` is the button's reading of "due": a subscription saved
    without the immediate download has never been fetched, and its first term
    is a whole interval away.  The scheduler leaves those alone -- that is what
    saving without the download asked for -- but a person pressing the button
    after adding several means exactly them.
    """
    state = load_subscription_state(ui_state_dir)
    now_ts = _now()
    lookahead = _refresh_lookahead_seconds()

    due_subs: List[Dict[str, Any]] = []
    has_due = False
    for sub in list(state.get("subscriptions") or []):
        if not isinstance(sub, dict) or not bool(sub.get("enabled", True)) or sub.get("paused"):
            continue
        due = sub.get("next_update_ts")
        try:
            due_ts = float(due)
        except Exception:
            due_ts = 0.0
        if include_new and not sub.get("last_update_ts"):
            due_ts = 0.0
        if due_ts <= now_ts:
            has_due = True
        elif sub.get("schedule_mode") == "cron" or due_ts > now_ts + lookahead:
            continue
        due_subs.append(sub)

    # Never refresh early on its own: the look-ahead only widens a batch that
    # already has at least one genuinely due subscription. Without this guard
    # every tick would keep pulling schedules forward.
    if not has_due:
        return []

    batch_restart = bool(restart and restart_xkeen and env_flag("XKEEN_SUBSCRIPTIONS_RESTART_BATCH", True))
    item_restart = bool(restart and not batch_restart)
    batch_guard = _operation_guard(ui_state_dir, xray_configs_dir) if batch_restart else None

    cache_token = _BATCH_FETCH_CACHE.set({})
    try:
        results: List[Dict[str, Any]] = []
        for sub in due_subs:
            try:
                results.append(
                    refresh_subscription(
                        ui_state_dir,
                        str(sub.get("id") or ""),
                        xray_configs_dir=xray_configs_dir,
                        snapshot=snapshot,
                        restart_xkeen=restart_xkeen,
                        restart=item_restart,
                        offer_route_mappings=offer_route_mappings,
                    )
                )
            except Exception as exc:
                results.append({"id": sub.get("id"), "ok": False, "error": str(exc)})

    finally:
        _BATCH_FETCH_CACHE.reset(cache_token)

    needs_mapping = {item["id"]: item for item in results if item.get("code") == "route_mapping_choice_required"}
    if needs_mapping and not offer_route_mappings:
        with _STATE_LOCK:
            state = load_subscription_state(ui_state_dir)
            for sub in state["subscriptions"]:
                if sub["id"] in needs_mapping:
                    retry = _refresh_error_retry_seconds(sub["interval_hours"])
                    sub.update(last_ok=False, last_error=needs_mapping[sub["id"]]["error"],
                               next_update_ts=_now() + retry)
            _write_state(ui_state_dir, state)

    if batch_restart and any(_refresh_result_needs_restart(item) for item in results):
        applied = _restart_subscription_update(
            restart_xkeen, batch_guard, xray_configs_dir, "xray-subscriptions-batch"
        )
        apply_ok = applied["restarted"] or applied.get("hot_applied")
        if apply_ok and any(item.get("dns_route_mapped") and _refresh_result_needs_restart(item) for item in results):
            if not _mapped_dns_healthy(ui_state_dir):
                recovered = _rollback_mapped_dns(batch_guard, restart_xkeen, "xray-subscriptions-batch")
                apply_ok = False
                applied = {"restarted": False, "recovered": recovered, "code": "dns_switch_failed",
                           "error": "Не удалось проверить Xray и DNS после обновления подписок."}
        failed = [item for item in results if not item.get("ok")] if not apply_ok else []
        for item in results:
            if _refresh_result_needs_restart(item):
                item.update(applied)
                if not apply_ok:
                    item["ok"] = False
                    failed.append(item)
        if failed:
            with _STATE_LOCK:
                state = load_subscription_state(ui_state_dir)
                failed_by_id = {item["id"]: item for item in failed}
                for sub in state.get("subscriptions") or []:
                    item = failed_by_id.get(sub.get("id"))
                    if item is None:
                        continue
                    retry = _refresh_error_retry_seconds(_clamp_interval(sub.get("interval_hours")))
                    now = _now()
                    if sub.get("last_ok") is True and not sub.get("last_success_ts"):
                        sub["last_success_ts"] = sub.get("last_update_ts")
                    try:
                        scheduled = float(sub.get("scheduled_update_ts") or sub.get("next_update_ts") or 0)
                    except (TypeError, ValueError):
                        scheduled = 0
                    if scheduled and not sub.get("scheduled_update_ts"):
                        sub["scheduled_update_ts"] = scheduled
                    if scheduled and scheduled <= now and not sub.get("first_scheduled_failure_ts"):
                        sub["first_scheduled_failure_ts"] = now
                    sub.update(
                        last_ok=False,
                        last_error=item["error"],
                        last_update_ts=now,
                        next_update_ts=now + retry,
                        last_error_retry_seconds=retry,
                    )
                    item.update(next_update_ts=sub["next_update_ts"], retry_after_seconds=retry)
                _write_state(ui_state_dir, state)

    return results


def _find_xray_binary() -> str | None:
    for cand in (os.environ.get("XKEEN_XRAY_BINARY"), "/opt/sbin/xray", "/opt/bin/xray", "xray"):
        if not cand:
            continue
        try:
            resolved = shutil.which(cand) if os.path.basename(cand) == cand else cand
        except Exception:
            resolved = cand if os.path.isfile(cand) else None
        if resolved and os.path.isfile(resolved) and os.access(resolved, os.X_OK):
            return resolved
        if resolved and os.path.basename(cand) == cand:
            return resolved
    return None


def _reserve_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        return int(sock.getsockname()[1])


def _is_local_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", int(port))) == 0


def _wait_for_local_port(port: int, proc: subprocess.Popen[Any], timeout_s: float) -> bool:
    deadline = time.time() + max(0.5, float(timeout_s or 0))
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        if _is_local_port_open(port):
            return True
        time.sleep(0.08)
    return False


def _wait_for_local_ports(ports: Iterable[int], proc: subprocess.Popen[Any], timeout_s: float) -> bool:
    pending = {int(port) for port in ports if int(port) > 0}
    if not pending:
        return True
    deadline = time.time() + max(0.5, float(timeout_s or 0))
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        for port in tuple(pending):
            if _is_local_port_open(port):
                pending.discard(port)
        if not pending:
            return True
        time.sleep(0.08)
    return False


def _terminate_process(proc: subprocess.Popen[Any], timeout_s: float = 1.5) -> tuple[str, str]:
    if proc.poll() is None:
        with contextlib.suppress(Exception):
            proc.terminate()
        try:
            stdout, stderr = proc.communicate(timeout=max(0.2, float(timeout_s or 0)))
            return str(stdout or ""), str(stderr or "")
        except subprocess.TimeoutExpired:
            with contextlib.suppress(Exception):
                proc.kill()
    try:
        stdout, stderr = proc.communicate(timeout=0.4)
    except Exception:
        stdout, stderr = "", ""
    return str(stdout or ""), str(stderr or "")


def _history_entry(*, status: str, checked_at: float, delay_ms: int | None = None, error: str = "") -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "status": str(status or "unknown").strip().lower() or "unknown",
        "checked_at": float(checked_at),
    }
    if delay_ms is not None:
        item["delay_ms"] = int(delay_ms)
    if error:
        item["error"] = str(error)[:PROBE_ERROR_SUMMARY_LIMIT]
    return item


def _merge_latency_entry(existing: Any, *, checked_at: float, probe_url: str, delay_ms: int | None = None, error: str = "") -> Dict[str, Any]:
    base = _normalize_node_latency_map({"node": existing}).get("node", {})
    status = "ok" if delay_ms is not None else "error"
    latest = _history_entry(status=status, checked_at=checked_at, delay_ms=delay_ms, error=error)
    history = [latest]
    for item in base.get("history") if isinstance(base.get("history"), list) else []:
        if len(history) >= NODE_LATENCY_HISTORY_LIMIT:
            break
        history.append(item)
    out: Dict[str, Any] = {
        "status": status,
        "checked_at": float(checked_at),
        "probe_url": str(probe_url or "").strip(),
        "history": history[:NODE_LATENCY_HISTORY_LIMIT],
    }
    if delay_ms is not None:
        out["delay_ms"] = int(delay_ms)
    if error:
        out["error"] = str(error)[:PROBE_ERROR_SUMMARY_LIMIT]
    return out


TCP_UNSUPPORTED_TRANSPORTS = {
    "hysteria",
    "hysteria2",
    "hy2",
    "kcp",
    "mkcp",
    "quic",
    "tuic",
    "wireguard",
}


def _node_supports_tcp_probe(node: Dict[str, Any]) -> bool:
    transport = str(node.get("transport") or "").strip().lower()
    protocol = str(node.get("protocol") or "").strip().lower()
    return bool(transport not in TCP_UNSUPPORTED_TRANSPORTS and protocol not in {"hysteria", "hysteria2", "hy2", "tuic", "wireguard"})


def _tcp_probe_once(host: str, port: int, timeout_value: float) -> Tuple[int | None, str]:
    started = time.perf_counter()
    try:
        with socket.create_connection((host, int(port)), timeout=max(0.2, float(timeout_value))):
            pass
        return max(0, int(round((time.perf_counter() - started) * 1000.0))), ""
    except Exception as exc:
        return None, str(exc)


def _probe_tcp_targets_batch(
    targets: List[Dict[str, Any]],
    *,
    timeout_value: float,
    concurrency: int = TCP_PROBE_BATCH_CONCURRENCY,
) -> Dict[str, Dict[str, Any]]:
    endpoint_keys: Dict[Tuple[str, int], List[str]] = {}
    for item in targets:
        key = str(item.get("key") or "").strip()
        host = str(item.get("host") or "").strip()
        try:
            port = int(item.get("port") or 0)
        except Exception:
            port = 0
        if not key or not host or port <= 0 or port > 65535:
            continue
        endpoint_keys.setdefault((host, port), []).append(key)

    results: Dict[str, Dict[str, Any]] = {}
    if not endpoint_keys:
        return results
    max_workers = max(1, min(int(concurrency or 1), len(endpoint_keys)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(_tcp_probe_once, host, port, timeout_value): (host, port)
            for host, port in endpoint_keys
        }
        for future in concurrent.futures.as_completed(futures):
            endpoint = futures[future]
            try:
                delay_ms, error_text = future.result()
            except Exception as exc:
                delay_ms, error_text = None, str(exc)
            for key in endpoint_keys.get(endpoint, []):
                results[key] = {
                    "delay_ms": delay_ms,
                    "error": _trim_probe_text(error_text, limit=PROBE_ERROR_SUMMARY_LIMIT),
                }
    return results


def _config_outbounds_list(config: Any) -> List[Dict[str, Any]]:
    raw = config
    if isinstance(config, dict):
        raw = config.get("outbounds")
    out: List[Dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            out.append(item)
    return out


def _is_probeable_outbound(outbound: Dict[str, Any]) -> bool:
    protocol = str(outbound.get("protocol") or "").strip().lower()
    if not protocol:
        return False
    return protocol not in IGNORED_OUTBOUND_PROTOCOLS


def _outbound_identity_without_tag(outbound: Dict[str, Any]) -> str:
    try:
        clean = copy.deepcopy(outbound)
        if isinstance(clean, dict):
            clean.pop("tag", None)
        return json.dumps(clean, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except Exception:
        return str(outbound)


def build_xray_outbounds_nodes(config: Any) -> List[Dict[str, Any]]:
    """Return user-facing proxy nodes from an outbounds fragment.

    A single-link config generated by the panel usually contains a legacy
    vless-reality alias in addition to proxy. That alias points to the same
    outbound, so hide only that duplicate; real proxy-pool tags remain visible.
    """
    nodes: List[Dict[str, Any]] = []
    outbounds = _config_outbounds_list(config)
    non_legacy_identities = {
        _outbound_identity_without_tag(outbound)
        for outbound in outbounds
        if _is_probeable_outbound(outbound) and str(outbound.get("tag") or "").strip() != LEGACY_VLESS_TAG
    }
    for outbound in outbounds:
        if not _is_probeable_outbound(outbound):
            continue
        tag = str(outbound.get("tag") or "").strip()
        if not tag:
            continue
        identity = _outbound_identity_without_tag(outbound)
        if tag == LEGACY_VLESS_TAG and identity in non_legacy_identities:
            continue
        meta = _json_outbound_node_meta(outbound, tag, len(nodes))
        meta["tag"] = tag
        nodes.append(meta)
    return _normalize_last_nodes(nodes)


def normalize_xray_outbounds_node_latency(value: Any, nodes: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    return _prune_node_latency_map(value, _normalize_last_nodes(nodes))


def _outbounds_map_by_tag(config: Any) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for outbound in _config_outbounds_list(config):
        if not _is_probeable_outbound(outbound):
            continue
        tag = str(outbound.get("tag") or "").strip()
        if not tag or tag in out:
            continue
        out[tag] = copy.deepcopy(outbound)
    return out


def _probe_nodes_tcp_latency(
    nodes: List[Dict[str, Any]],
    node_keys: Iterable[Any],
    *,
    existing_latency: Any = None,
    timeout_s: float = DEFAULT_TCP_PROBE_TIMEOUT_SECONDS,
    strict: bool = False,
) -> Dict[str, Any]:
    target_keys = _normalize_probe_node_keys(list(node_keys) if not isinstance(node_keys, list) else node_keys)
    if not target_keys:
        raise ValueError("node_keys is required")

    normalized_nodes = _normalize_last_nodes(nodes)
    nodes_by_key = {
        str(item.get("key") or "").strip(): dict(item)
        for item in normalized_nodes
        if str(item.get("key") or "").strip()
    }
    latency_map = _prune_node_latency_map(existing_latency, normalized_nodes)
    timeout_value = max(0.2, min(30.0, float(timeout_s or DEFAULT_TCP_PROBE_TIMEOUT_SECONDS)))
    probe_targets: List[Dict[str, Any]] = []
    immediate_results: Dict[str, Dict[str, Any]] = {}

    for target_key in target_keys:
        node = nodes_by_key.get(target_key)
        if not node:
            if strict:
                raise KeyError("node not found")
            immediate_results[target_key] = {
                "ok": False,
                "node_key": target_key,
                "error": "node not found",
                "error_code": "node_not_found",
            }
            continue
        if not _node_supports_tcp_probe(node):
            immediate_results[target_key] = {
                "ok": False,
                "unavailable": True,
                "node_key": target_key,
                "tag": str(node.get("tag") or ""),
                "error": "TCP-проверка недоступна для UDP/QUIC-транспорта.",
                "error_code": "unsupported_transport",
            }
            continue
        host = str(node.get("host") or "").strip()
        try:
            port = int(node.get("port") or 0)
        except Exception:
            port = 0
        if not host or port <= 0 or port > 65535:
            immediate_results[target_key] = {
                "ok": False,
                "node_key": target_key,
                "tag": str(node.get("tag") or ""),
                "error": "node endpoint is missing",
                "error_code": "endpoint_missing",
            }
            continue
        probe_targets.append({"key": target_key, "host": host, "port": port})

    probe_results = _probe_tcp_targets_batch(
        probe_targets,
        timeout_value=timeout_value,
        concurrency=TCP_PROBE_BATCH_CONCURRENCY,
    )
    results: List[Dict[str, Any]] = []
    ok_count = 0
    failed_count = 0
    unavailable_count = 0

    for target_key in target_keys:
        if target_key in immediate_results:
            item = dict(immediate_results[target_key])
            if item.get("unavailable"):
                unavailable_count += 1
            else:
                failed_count += 1
            results.append(item)
            continue

        node = nodes_by_key.get(target_key) or {}
        host = str(node.get("host") or "").strip()
        port = int(node.get("port") or 0)
        probe_url = f"tcp://{host}:{port}"
        probe_item = probe_results.get(target_key, {})
        checked_at = _now()
        delay_ms = probe_item.get("delay_ms")
        error_text = _trim_probe_text(probe_item.get("error"), limit=PROBE_ERROR_SUMMARY_LIMIT)
        entry = _merge_latency_entry(
            latency_map.get(target_key),
            checked_at=checked_at,
            probe_url=probe_url,
            delay_ms=delay_ms,
            error=error_text,
        )
        latency_map[target_key] = entry
        item = {
            "ok": delay_ms is not None,
            "node_key": target_key,
            "tag": str(node.get("tag") or ""),
            "probe_url": probe_url,
            "checked_at": checked_at,
            "entry": entry,
        }
        if delay_ms is not None:
            item["delay_ms"] = delay_ms
            ok_count += 1
        else:
            item["error"] = error_text
            item["error_code"] = "tcp_unreachable"
            failed_count += 1
        results.append(item)

    return {
        "ok": failed_count == 0,
        "mode": "tcp",
        "requested": len(target_keys),
        "updated": sum(1 for item in results if item.get("entry")),
        "ok_count": ok_count,
        "failed_count": failed_count,
        "unavailable_count": unavailable_count,
        "nodes": normalized_nodes,
        "node_tcp_latency": _prune_node_latency_map(latency_map, normalized_nodes),
        "results": results,
    }


def probe_xray_outbounds_node_tcp_latency(
    config: Any,
    node_key: str,
    *,
    existing_latency: Any = None,
    timeout_s: float = DEFAULT_TCP_PROBE_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    target_key = str(node_key or "").strip()
    if not target_key:
        raise ValueError("node_key is required")
    batch = probe_xray_outbounds_nodes_tcp_latency(
        config,
        [target_key],
        existing_latency=existing_latency,
        timeout_s=timeout_s,
        strict=True,
    )
    return dict(batch["results"][0])


def probe_xray_outbounds_nodes_tcp_latency(
    config: Any,
    node_keys: Iterable[Any],
    *,
    existing_latency: Any = None,
    timeout_s: float = DEFAULT_TCP_PROBE_TIMEOUT_SECONDS,
    strict: bool = False,
) -> Dict[str, Any]:
    return _probe_nodes_tcp_latency(
        build_xray_outbounds_nodes(config),
        node_keys,
        existing_latency=existing_latency,
        timeout_s=timeout_s,
        strict=strict,
    )


def probe_xray_outbounds_node_latency(
    config: Any,
    node_key: str,
    *,
    xray_configs_dir: str,
    existing_latency: Any = None,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    target_key = str(node_key or "").strip()
    if not target_key:
        raise ValueError("node_key is required")
    batch = probe_xray_outbounds_nodes_latency(
        config,
        [target_key],
        xray_configs_dir=xray_configs_dir,
        existing_latency=existing_latency,
        timeout_s=timeout_s,
        strict=True,
    )
    items = batch.get("results") if isinstance(batch, dict) else None
    if not isinstance(items, list) or not items:
        raise RuntimeError("outbounds node latency probe returned no results")
    first = items[0]
    if not isinstance(first, dict):
        raise RuntimeError("outbounds node latency probe returned invalid result")
    return dict(first)


def probe_xray_outbounds_nodes_latency(
    config: Any,
    node_keys: Iterable[Any],
    *,
    xray_configs_dir: str,
    existing_latency: Any = None,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    strict: bool = False,
) -> Dict[str, Any]:
    target_keys = _normalize_probe_node_keys(list(node_keys) if not isinstance(node_keys, list) else node_keys)
    if not target_keys:
        raise ValueError("node_keys is required")

    nodes = build_xray_outbounds_nodes(config)
    nodes_by_key = {
        str(item.get("key") or "").strip(): dict(item)
        for item in nodes
        if str(item.get("key") or "").strip()
    }
    latency_map = normalize_xray_outbounds_node_latency(existing_latency, nodes)
    outbounds_by_tag = _outbounds_map_by_tag(config)
    timeout_value = max(2.0, float(timeout_s or DEFAULT_PROBE_TIMEOUT_SECONDS))
    probe_url = _probe_url_for_subscription(xray_configs_dir)

    probe_targets: List[Dict[str, Any]] = []
    immediate_results: Dict[str, Dict[str, Any]] = {}
    for target_key in target_keys:
        node = nodes_by_key.get(target_key)
        if not node:
            if strict:
                raise KeyError("node not found")
            immediate_results[target_key] = {
                "ok": False,
                "node_key": target_key,
                "probe_url": probe_url,
                "error": "node not found",
            }
            continue

        tag = str(node.get("tag") or "").strip()
        outbound = outbounds_by_tag.get(tag)
        if outbound is None:
            if strict:
                raise KeyError("node tag not found")
            immediate_results[target_key] = {
                "ok": False,
                "node_key": target_key,
                "tag": tag,
                "probe_url": probe_url,
                "error": "node tag not found",
            }
            continue

        probe_targets.append({"key": target_key, "tag": tag, "outbound": outbound})

    probe_results: Dict[str, Dict[str, Any]] = {}
    if probe_targets:
        xray_bin = _find_xray_binary()
        if not xray_bin:
            raise RuntimeError("xray binary not found")
        probe_results = _probe_outbounds_batch(
            xray_bin=xray_bin,
            targets=probe_targets,
            probe_url=probe_url,
            timeout_value=timeout_value,
            concurrency=_probe_batch_concurrency(),
        )

    results: List[Dict[str, Any]] = []
    entries_by_key: Dict[str, Dict[str, Any]] = {}
    ok_count = 0
    failed_count = 0
    for target_key in target_keys:
        if target_key in immediate_results:
            failed_count += 1
            results.append(dict(immediate_results[target_key]))
            continue

        node = nodes_by_key.get(target_key) or {}
        tag = str(node.get("tag") or "").strip()
        probe_item = probe_results.get(target_key, {})
        checked_at = _now()
        delay_ms = probe_item.get("delay_ms")
        error_text = _trim_probe_text(probe_item.get("error"), limit=PROBE_ERROR_SUMMARY_LIMIT)
        error_detail = _trim_probe_text(probe_item.get("error_detail"), limit=PROBE_ERROR_DETAIL_LIMIT)
        xray_log_tail = str(probe_item.get("xray_log_tail") or "").strip()
        error_code = str(probe_item.get("error_code") or "").strip()
        entry = _merge_latency_entry(
            latency_map.get(target_key),
            checked_at=checked_at,
            probe_url=probe_url,
            delay_ms=delay_ms,
            error=error_text,
        )
        entries_by_key[target_key] = entry
        latency_map[target_key] = entry

        item: Dict[str, Any] = {
            "ok": delay_ms is not None,
            "node_key": target_key,
            "tag": tag,
            "probe_url": probe_url,
            "checked_at": checked_at,
            "entry": entry,
        }
        if delay_ms is not None:
            item["delay_ms"] = delay_ms
            ok_count += 1
        else:
            item["error"] = error_text
            item["error_code"] = error_code or _probe_error_code(error_text, error_detail, xray_log_tail)
            if error_detail:
                item["error_detail"] = error_detail
            if xray_log_tail:
                item["xray_log_tail"] = xray_log_tail
            failed_count += 1
        results.append(item)

    return {
        "ok": failed_count == 0,
        "probe_url": probe_url,
        "requested": len(target_keys),
        "updated": len(entries_by_key),
        "ok_count": ok_count,
        "failed_count": failed_count,
        "nodes": nodes,
        "node_latency": normalize_xray_outbounds_node_latency(latency_map, nodes),
        "results": results,
    }


def _load_generated_outbounds_map(sub: Dict[str, Any], xray_configs_dir: str) -> Dict[str, Dict[str, Any]]:
    output_path = _subscription_output_path(xray_configs_dir, sub)
    obj = _read_json_file(output_path, {})
    outbounds = obj.get("outbounds") if isinstance(obj, dict) else []
    if not isinstance(outbounds, list):
        raise RuntimeError("generated_fragment_invalid")
    out: Dict[str, Dict[str, Any]] = {}
    for outbound in outbounds:
        if not isinstance(outbound, dict):
            continue
        tag = str(outbound.get("tag") or "").strip()
        if not tag or tag in out:
            continue
        out[tag] = copy.deepcopy(outbound)
    return out


def _reserve_local_ports(count: int) -> List[int]:
    ports: List[int] = []
    seen: set[int] = set()
    while len(ports) < max(0, int(count)):
        port = _reserve_local_port()
        if port in seen:
            continue
        seen.add(port)
        ports.append(port)
    return ports


def _build_batch_probe_config(targets: List[Dict[str, Any]]) -> Dict[str, Any]:
    inbounds: List[Dict[str, Any]] = []
    outbounds: List[Dict[str, Any]] = []
    rules: List[Dict[str, Any]] = []
    seen_tags: set[str] = set()
    for idx, item in enumerate(targets):
        outbound = copy.deepcopy(item.get("outbound") or {})
        outbound_tag = str(outbound.get("tag") or item.get("tag") or f"probe-out-{idx}").strip() or f"probe-out-{idx}"
        inbound_tag = f"probe-http-{idx}"
        listen_port = int(item.get("port"))
        inbounds.append(
            {
                "tag": inbound_tag,
                "listen": "127.0.0.1",
                "port": listen_port,
                "protocol": "http",
                "settings": {},
                "sniffing": {"enabled": False},
            }
        )
        if outbound_tag not in seen_tags:
            seen_tags.add(outbound_tag)
            outbound["tag"] = outbound_tag
            outbounds.append(outbound)
        rules.append({"type": "field", "inboundTag": [inbound_tag], "outboundTag": outbound_tag})
    outbounds.extend(
        [
            {"tag": "direct", "protocol": "freedom"},
            build_block_outbound(),
        ]
    )
    return {
        "log": {"loglevel": "warning"},
        "inbounds": inbounds,
        "outbounds": outbounds,
        "routing": {
            "domainStrategy": "AsIs",
            "rules": rules,
        },
    }


def _probe_candidate_urls(primary_url: str) -> List[str]:
    urls: List[str] = []
    for value in [primary_url, *DEFAULT_PROBE_FALLBACK_URLS]:
        text = str(value or "").strip()
        if text and text not in urls:
            urls.append(text)
    extra_raw = os.environ.get("XKEEN_PROBE_FALLBACK_URLS", "")
    for value in re.split(r"[\s,;]+", str(extra_raw or "")):
        text = str(value or "").strip()
        if text and text not in urls:
            urls.append(text)
    return urls or [DEFAULT_PROBE_URL]


def _probe_request_attempts() -> int:
    try:
        raw = int(os.environ.get("XKEEN_PROBE_REQUEST_ATTEMPTS", str(PROBE_REQUEST_ATTEMPTS)) or PROBE_REQUEST_ATTEMPTS)
    except Exception:
        raw = PROBE_REQUEST_ATTEMPTS
    return max(1, min(4, raw))


def _probe_batch_concurrency() -> int:
    try:
        raw = int(os.environ.get("XKEEN_PROBE_BATCH_CONCURRENCY", str(PROBE_BATCH_CONCURRENCY)) or PROBE_BATCH_CONCURRENCY)
    except Exception:
        raw = PROBE_BATCH_CONCURRENCY
    return max(1, min(16, raw))


def _probe_error_code(*values: Any) -> str:
    text = " ".join(str(value or "") for value in values).lower()
    if "access denied" in text or "tlsv1_alert" in text or "tls alert" in text:
        return "tls_access_denied"
    if "certificate" in text and ("verify" in text or "unknown" in text):
        return "tls_certificate_error"
    if "10054" in text or "connection reset" in text or "forcibly closed" in text:
        return "connection_reset"
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if "connection refused" in text or "econnrefused" in text:
        return "connection_refused"
    if "network is unreachable" in text or "no route to host" in text:
        return "network_unreachable"
    if "name or service not known" in text or "name resolution" in text or "getaddrinfo" in text:
        return "dns_error"
    return "probe_failed"


def _probe_once_via_local_proxy(port: int, probe_url: str, timeout_value: float) -> tuple[int | None, str]:
    error_text = ""
    delay_ms: int | None = None
    proxy_url = f"http://127.0.0.1:{int(port)}"
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    )
    try:
        started = time.perf_counter()
        req = urllib.request.Request(
            probe_url,
            headers={"User-Agent": "XKeen-UI Latency Probe"},
            method="GET",
        )
        with opener.open(req, timeout=timeout_value) as resp:
            with contextlib.suppress(Exception):
                resp.read(1)
        delay_ms = max(0, int(round((time.perf_counter() - started) * 1000.0)))
    except Exception as exc:
        error_text = str(exc)
    return delay_ms, error_text


def _probe_via_local_proxy(port: int, probe_url: str, timeout_value: float) -> tuple[int | None, str]:
    errors: List[str] = []
    candidates = _probe_candidate_urls(probe_url)
    attempts = _probe_request_attempts()
    for attempt_idx in range(attempts):
        for url in candidates:
            delay_ms, error_text = _probe_once_via_local_proxy(port, url, timeout_value)
            if delay_ms is not None:
                return delay_ms, ""
            error_text = str(error_text or "").strip()
            if error_text:
                errors.append(error_text)
            time.sleep(0.15)
        if attempt_idx + 1 < attempts:
            time.sleep(0.35)
    last_error = errors[-1] if errors else "probe failed"
    return None, last_error


def _start_probe_process(
    *,
    xray_bin: str,
    config_path: str,
    wait_ports: Iterable[int],
) -> tuple[subprocess.Popen[Any] | None, str]:
    cmd_options = (
        [xray_bin, "run", "-c", config_path],
        [xray_bin, "-c", config_path],
    )
    last_error = "xray probe start failed"
    ports = [int(port) for port in wait_ports if int(port) > 0]
    for cmd in cmd_options:
        candidate = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if _wait_for_local_ports(ports, candidate, PROBE_PROCESS_START_TIMEOUT_SECONDS):
            return candidate, ""
        stdout, stderr = _terminate_process(candidate)
        last_error = (stderr or stdout or "xray probe start failed").strip()
    return None, last_error


def _trim_probe_text(value: Any, *, limit: int) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text)
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _probe_process_log_tail(stdout: str, stderr: str, *, limit: int = PROBE_ERROR_DETAIL_LIMIT) -> str:
    text = "\n".join(part for part in (stdout, stderr) if str(part or "").strip())
    if not text:
        return ""
    lines = [line.strip() for line in text.replace("\r", "").splitlines() if line.strip()]
    if not lines:
        return ""
    compact = " | ".join(lines[-8:])
    if len(compact) > limit:
        compact = "..." + compact[-max(0, limit - 3):]
    return compact


def _probe_outbounds_batch(
    *,
    xray_bin: str,
    targets: List[Dict[str, Any]],
    probe_url: str,
    timeout_value: float,
    concurrency: int = 3,
) -> Dict[str, Dict[str, Any]]:
    if not targets:
        return {}
    last_error = "xray probe start failed"
    max_attempts = max(1, int(PROBE_PROCESS_START_ATTEMPTS or 1))
    for _attempt_idx in range(max_attempts):
        ports = _reserve_local_ports(len(targets))
        prepared: List[Dict[str, Any]] = []
        for item, port in zip(targets, ports):
            prepared.append({**item, "port": int(port)})

        with tempfile.TemporaryDirectory(prefix="xkeen-xray-probe-batch-") as tmpdir:
            config_path = os.path.join(tmpdir, "probe-batch.json")
            with open(config_path, "w", encoding="utf-8") as fh:
                json.dump(_build_batch_probe_config(prepared), fh, ensure_ascii=False, indent=2)
                fh.write("\n")

            proc, last_error = _start_probe_process(
                xray_bin=xray_bin,
                config_path=config_path,
                wait_ports=[int(item["port"]) for item in prepared],
            )
            if proc is None:
                continue

            results: Dict[str, Dict[str, Any]] = {}
            stdout_text = ""
            stderr_text = ""
            try:
                max_workers = max(1, min(int(concurrency or 1), len(prepared)))
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                    future_map = {
                        executor.submit(_probe_via_local_proxy, int(item["port"]), probe_url, timeout_value): str(item.get("key") or "")
                        for item in prepared
                        if str(item.get("key") or "")
                    }
                    for future in concurrent.futures.as_completed(future_map):
                        key = future_map[future]
                        try:
                            delay_ms, error_text = future.result()
                        except Exception as exc:
                            delay_ms, error_text = None, str(exc)
                        results[key] = {"delay_ms": delay_ms, "error": _trim_probe_text(error_text, limit=PROBE_ERROR_SUMMARY_LIMIT)}
            finally:
                if any(item.get("delay_ms") is None for item in results.values()):
                    time.sleep(0.2)
                stdout_text, stderr_text = _terminate_process(proc)
            log_tail = _probe_process_log_tail(stdout_text, stderr_text)
            if log_tail:
                for item in results.values():
                    if item.get("delay_ms") is not None:
                        continue
                    base_error = str(item.get("error") or "").strip()
                    item["error"] = base_error or "xray probe failed"
                    item["xray_log_tail"] = log_tail
                    item["error_detail"] = (base_error + " | " if base_error else "") + "xray: " + log_tail
            for item in results.values():
                if item.get("delay_ms") is None:
                    item["error_code"] = _probe_error_code(item.get("error"), item.get("error_detail"), item.get("xray_log_tail"))
            return results

    error_text = last_error or "xray probe start failed"
    return {
        str(item.get("key") or ""): {"delay_ms": None, "error": _trim_probe_text(error_text, limit=PROBE_ERROR_SUMMARY_LIMIT)}
        for item in targets
        if str(item.get("key") or "")
    }


def _probe_url_for_subscription(xray_configs_dir: str) -> str:
    try:
        catalog = collect_catalog(str(xray_configs_dir or ""))
        plain = effective_section(catalog, KIND_PLAIN)
        burst = effective_section(catalog, KIND_BURST)
        if plain is not None:
            probe_url = str(plain["section"].get("probeUrl") or "").strip()
        elif burst is not None:
            ping = burst["section"].get("pingConfig")
            probe_url = str(ping.get("destination") or "").strip() if isinstance(ping, dict) else ""
        else:
            probe_url = ""
        if probe_url:
            return probe_url
    except Exception:
        pass
    return DEFAULT_PROBE_URL


def _normalize_probe_node_keys(value: Any) -> List[str]:
    raw_items = value if isinstance(value, (list, tuple, set)) else [value]
    out: List[str] = []
    seen: set[str] = set()
    for item in raw_items:
        key = str(item or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def _save_subscription_latency_entries(
    ui_state_dir: str,
    sub_id: str,
    entries_by_key: Dict[str, Dict[str, Any]],
    *,
    field: str = "node_latency",
) -> int:
    if not entries_by_key:
        return 0
    if field not in {"node_latency", "node_tcp_latency"}:
        raise ValueError("unsupported latency field")
    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        idx, current = _find_subscription(state, sub_id)
        if idx < 0 or current is None or not isinstance(state.get("subscriptions"), list):
            raise KeyError("subscription not found")
        current = dict(current)
        current_nodes = _normalize_last_nodes(current.get("last_nodes"))
        allowed_keys = {
            str(item.get("key") or "").strip()
            for item in current_nodes
            if str(item.get("key") or "").strip()
        }
        node_latency = _prune_node_latency_map(current.get(field), current_nodes)
        saved = 0
        for key, entry in entries_by_key.items():
            key_text = str(key or "").strip()
            if not key_text or key_text not in allowed_keys:
                continue
            node_latency[key_text] = entry
            saved += 1
        current[field] = node_latency
        state["subscriptions"][idx] = current
        _write_state(ui_state_dir, _normalize_state(state))
    return saved


def probe_subscription_node_tcp_latency(
    ui_state_dir: str,
    sub_id: str,
    node_key: str,
    *,
    timeout_s: float = DEFAULT_TCP_PROBE_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    target_key = str(node_key or "").strip()
    if not target_key:
        raise ValueError("node_key is required")
    batch = probe_subscription_nodes_tcp_latency(
        ui_state_dir,
        sub_id,
        [target_key],
        timeout_s=timeout_s,
        strict=True,
    )
    return dict(batch["results"][0])


def probe_subscription_nodes_tcp_latency(
    ui_state_dir: str,
    sub_id: str,
    node_keys: Iterable[Any],
    *,
    timeout_s: float = DEFAULT_TCP_PROBE_TIMEOUT_SECONDS,
    strict: bool = False,
) -> Dict[str, Any]:
    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        idx, sub = _find_subscription(state, sub_id)
        if idx < 0 or sub is None:
            raise KeyError("subscription not found")
        sub = dict(sub)

    result = _probe_nodes_tcp_latency(
        _normalize_last_nodes(sub.get("last_nodes")),
        node_keys,
        existing_latency=sub.get("node_tcp_latency"),
        timeout_s=timeout_s,
        strict=strict,
    )
    entries_by_key = {
        str(item.get("node_key") or "").strip(): dict(item["entry"])
        for item in result.get("results", [])
        if isinstance(item, dict) and isinstance(item.get("entry"), dict) and str(item.get("node_key") or "").strip()
    }
    saved_count = _save_subscription_latency_entries(
        ui_state_dir,
        sub_id,
        entries_by_key,
        field="node_tcp_latency",
    )
    owner_id = str(sub.get("id") or sub_id)
    for item in result.get("results", []):
        if isinstance(item, dict):
            item["id"] = owner_id
    result["id"] = owner_id
    result["updated"] = saved_count
    return result


def probe_subscription_node_latency(
    ui_state_dir: str,
    sub_id: str,
    node_key: str,
    *,
    xray_configs_dir: str,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    target_key = str(node_key or "").strip()
    if not target_key:
        raise ValueError("node_key is required")
    batch_result = probe_subscription_nodes_latency(
        ui_state_dir,
        sub_id,
        [target_key],
        xray_configs_dir=xray_configs_dir,
        timeout_s=timeout_s,
        strict=True,
    )
    items = batch_result.get("results") if isinstance(batch_result, dict) else None
    if not isinstance(items, list) or not items:
        raise RuntimeError("node latency probe returned no results")
    first = items[0]
    if not isinstance(first, dict):
        raise RuntimeError("node latency probe returned invalid result")
    return dict(first)


def probe_subscription_nodes_latency(
    ui_state_dir: str,
    sub_id: str,
    node_keys: Iterable[Any],
    *,
    xray_configs_dir: str,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    strict: bool = False,
) -> Dict[str, Any]:
    target_keys = _normalize_probe_node_keys(list(node_keys) if not isinstance(node_keys, list) else node_keys)
    if not target_keys:
        raise ValueError("node_keys is required")

    with _STATE_LOCK:
        state = load_subscription_state(ui_state_dir)
        idx, sub = _find_subscription(state, sub_id)
        if idx < 0 or sub is None:
            raise KeyError("subscription not found")
        sub = dict(sub)

    nodes = _normalize_last_nodes(sub.get("last_nodes"))
    nodes_by_key = {
        str(item.get("key") or "").strip(): dict(item)
        for item in nodes
        if str(item.get("key") or "").strip()
    }
    existing_latency = _normalize_node_latency_map(sub.get("node_latency"))
    timeout_value = max(2.0, float(timeout_s or DEFAULT_PROBE_TIMEOUT_SECONDS))
    probe_url = _probe_url_for_subscription(xray_configs_dir)
    generated_outbounds: Dict[str, Dict[str, Any]] | None = None

    results: List[Dict[str, Any]] = []
    entries_by_key: Dict[str, Dict[str, Any]] = {}
    ok_count = 0
    failed_count = 0
    probe_targets: List[Dict[str, Any]] = []
    immediate_results: Dict[str, Dict[str, Any]] = {}

    for target_key in target_keys:
        node = nodes_by_key.get(target_key)
        if not node:
            if strict:
                raise KeyError("node not found")
            immediate_results[target_key] = {
                "ok": False,
                "id": str(sub.get("id") or sub_id),
                "node_key": target_key,
                "probe_url": probe_url,
                "error": "node not found",
            }
            continue

        tag = str(node.get("tag") or "").strip()
        if not tag:
            if strict:
                raise ValueError("Узел сейчас не входит в generated fragment.")
            immediate_results[target_key] = {
                "ok": False,
                "id": str(sub.get("id") or sub_id),
                "node_key": target_key,
                "probe_url": probe_url,
                "error": "Узел сейчас не входит в generated fragment.",
            }
            continue

        if generated_outbounds is None:
            generated_outbounds = _load_generated_outbounds_map(sub, xray_configs_dir)
        outbound = generated_outbounds.get(tag)
        if outbound is None:
            if strict:
                raise KeyError("node tag not found")
            immediate_results[target_key] = {
                "ok": False,
                "id": str(sub.get("id") or sub_id),
                "node_key": target_key,
                "tag": tag,
                "probe_url": probe_url,
                "error": "node tag not found",
            }
            continue

        probe_targets.append(
            {
                "key": target_key,
                "tag": tag,
                "outbound": outbound,
            }
        )

    probe_results: Dict[str, Dict[str, Any]] = {}
    if probe_targets:
        xray_bin = _find_xray_binary()
        if not xray_bin:
            raise RuntimeError("xray binary not found")
        probe_results = _probe_outbounds_batch(
            xray_bin=xray_bin,
            targets=probe_targets,
            probe_url=probe_url,
            timeout_value=timeout_value,
            concurrency=_probe_batch_concurrency(),
        )

    for target_key in target_keys:
        if target_key in immediate_results:
            item = dict(immediate_results[target_key])
            failed_count += 1
            results.append(item)
            continue

        node = nodes_by_key.get(target_key) or {}
        tag = str(node.get("tag") or "").strip()
        probe_item = probe_results.get(target_key, {})
        checked_at = _now()
        delay_ms = probe_item.get("delay_ms")
        error_text = _trim_probe_text(probe_item.get("error"), limit=PROBE_ERROR_SUMMARY_LIMIT)
        error_detail = _trim_probe_text(probe_item.get("error_detail"), limit=PROBE_ERROR_DETAIL_LIMIT)
        xray_log_tail = str(probe_item.get("xray_log_tail") or "").strip()
        error_code = str(probe_item.get("error_code") or "").strip()
        entry = _merge_latency_entry(
            existing_latency.get(target_key),
            checked_at=checked_at,
            probe_url=probe_url,
            delay_ms=delay_ms,
            error=error_text,
        )
        entries_by_key[target_key] = entry

        item: Dict[str, Any] = {
            "ok": delay_ms is not None,
            "id": str(sub.get("id") or sub_id),
            "node_key": target_key,
            "tag": tag,
            "probe_url": probe_url,
            "checked_at": checked_at,
            "entry": entry,
        }
        if delay_ms is not None:
            item["delay_ms"] = delay_ms
            ok_count += 1
        else:
            item["error"] = error_text
            item["error_code"] = error_code or _probe_error_code(error_text, error_detail, xray_log_tail)
            if error_detail:
                item["error_detail"] = error_detail
            if xray_log_tail:
                item["xray_log_tail"] = xray_log_tail
            failed_count += 1
        results.append(item)

    saved_count = _save_subscription_latency_entries(ui_state_dir, sub_id, entries_by_key)
    return {
        "ok": failed_count == 0,
        "id": str(sub.get("id") or sub_id),
        "probe_url": probe_url,
        "requested": len(target_keys),
        "updated": saved_count,
        "ok_count": ok_count,
        "failed_count": failed_count,
        "results": results,
    }


def _log(level: str, message: str, **extra: Any) -> None:
    try:
        from core.logging import core_log

        core_log(level, message, **extra)
    except Exception:
        pass


def start_subscription_scheduler(
    ui_state_dir: str,
    *,
    xray_configs_dir: str,
    snapshot: SnapshotCallback | None = None,
    restart_xkeen: RestartCallback | None = None,
) -> bool:
    global _SCHEDULER_STARTED

    if not env_flag("XKEEN_SUBSCRIPTIONS_SCHEDULER", True):
        return False

    with _SCHEDULER_LOCK:
        if _SCHEDULER_STARTED:
            return False
        _SCHEDULER_STARTED = True

    try:
        tick = int(os.environ.get("XKEEN_SUBSCRIPTIONS_SCHEDULER_TICK", "60") or "60")
    except Exception:
        tick = 60
    tick = max(15, min(3600, tick))

    def _loop() -> None:
        time.sleep(min(15, tick))
        try:
            adopt_legacy_paused_files(ui_state_dir, xray_configs_dir)
        except Exception as exc:
            _log("warning", "xray subscriptions: paused nodes not moved", error=str(exc))
        while True:
            try:
                results = refresh_due_subscriptions(
                    ui_state_dir,
                    xray_configs_dir=xray_configs_dir,
                    snapshot=snapshot,
                    restart_xkeen=restart_xkeen,
                    restart=True,
                )
                if results:
                    ok_count = sum(1 for r in results if r.get("ok"))
                    _log(
                        "info",
                        "xray subscriptions auto-refresh",
                        total=len(results),
                        ok=ok_count,
                        restarted=any(r.get("restarted") for r in results),
                        hot_applied=any(r.get("hot_applied") for r in results),
                    )
            except Exception as exc:
                _log("warning", "xray subscriptions scheduler failed", error=str(exc))
            time.sleep(tick)

    thread = threading.Thread(target=_loop, name="xkeen-xray-subscriptions", daemon=True)
    thread.start()
    return True
