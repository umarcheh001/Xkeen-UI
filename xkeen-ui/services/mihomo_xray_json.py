"""Convert Xray- and sing-box-style JSON subscriptions to Mihomo proxy YAML blocks.

Subscription formats handled (auto-detected via `_load_subscription_json`):
  - bare JSON array of full Xray configs (each with its own `outbounds[]`)
  - single Xray config object with `outbounds[]`
  - container objects like `{configs: [...]}` / `{nodes: [...]}` / etc.
  - sing-box client configs with VLESS or Trojan endpoint outbounds
  - any of the above wrapped in base64

For sing-box documents, mobile-only inbounds, DNS, and route settings are not
imported: only the supported endpoint outbound becomes a router proxy.

Transports/security supported for VLESS:
  - network: tcp / ws / grpc / xhttp / httpupgrade
  - security: none / tls / reality
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .mihomo_proxy_parsers import (
    ProxyParseResult,
    _build_xhttp_opts,
    _mapping_bool,
    _prizrak_udp443,
    parse_proxy_uri,
    _yaml_append_key,
    _yaml_list,
    _yaml_str,
)
from .subscription_source import _json_name_hint, _load_subscription_json
from .xray_subscriptions import (
    SubscriptionPlaceholderError,
    _is_sing_box_subscription_config,
    _is_proxy_outbound,
    _iter_sing_box_proxy_outbounds,
    _subscription_body_source_probe,
    _xray_json_requires_full_profile,
    parse_subscription_links,
)


SUPPORTED_PROTOCOLS = {"trojan", "vless", "hysteria", "hysteria2", "hy2"}
STRUCTURED_PROFILE_REASON = "requires_full_profile"
STRUCTURED_PROFILE_MESSAGE = (
    "Xray-профиль использует балансировку, резервирование или цепочку прокси. "
    "Для переноса маршрутизации импортируйте ссылку как полный профиль в разделе «Профили Mihomo»."
)


def convert_outbound_to_mihomo(
    outbound: Dict[str, Any], name: str
) -> Optional[ProxyParseResult]:
    """Convert one Xray outbound dict to a Mihomo proxy YAML block.

    Returns None if the protocol is unsupported or required fields are missing.
    The caller is responsible for ensuring `name` is unique within the target config.
    """
    if not isinstance(outbound, dict):
        return None
    proto = str(outbound.get("protocol") or "").strip().lower()
    if proto not in SUPPORTED_PROTOCOLS:
        return None

    settings = outbound.get("settings") or {}
    stream = outbound.get("streamSettings") or {}

    if proto == "vless":
        return _convert_vless(settings, stream, name, outbound)
    if proto == "trojan":
        return _convert_trojan(settings, stream, name, outbound)
    if proto in {"hysteria", "hysteria2", "hy2"}:
        return _convert_hysteria2(settings, stream, name, proto)
    return None


def _convert_vless(
    settings: Dict[str, Any], stream: Dict[str, Any], name: str, outbound: Dict[str, Any]
) -> Optional[ProxyParseResult]:
    vnext_list = settings.get("vnext") if isinstance(settings, dict) else None
    if not isinstance(vnext_list, list) or not vnext_list:
        return None
    vnext = vnext_list[0] if isinstance(vnext_list[0], dict) else {}
    users = vnext.get("users") if isinstance(vnext, dict) else None
    user = users[0] if isinstance(users, list) and users and isinstance(users[0], dict) else {}

    server = str(vnext.get("address") or "").strip()
    raw_port = vnext.get("port")
    uuid = str(user.get("id") or "").strip()
    if not server or not uuid or raw_port in (None, ""):
        return None
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        return None
    if port <= 0 or port > 65535:
        return None

    flow = str(user.get("flow") or "").strip()
    encryption = str(user.get("encryption") or "").strip().lower()

    network = str(stream.get("network") or "tcp").strip().lower()
    security = str(stream.get("security") or "none").strip().lower()

    sni = ""
    if security == "reality":
        rs = stream.get("realitySettings") or {}
        sni = str(rs.get("serverName") or "").strip()
    elif security == "tls":
        ts = stream.get("tlsSettings") or {}
        sni = str(ts.get("serverName") or "").strip()

    yaml_lines: List[str] = []
    yaml_lines.append(f"- name: {_yaml_str(name)}")
    yaml_lines.append("  type: vless")
    yaml_lines.append(f"  server: {_yaml_str(server)}")
    yaml_lines.append(f"  port: {port}")
    yaml_lines.append(f"  uuid: {_yaml_str(uuid)}")

    if flow:
        yaml_lines.append(f"  flow: {_yaml_str(flow)}")

    if not encryption or encryption == "none":
        yaml_lines.append('  encryption: ""')
    else:
        yaml_lines.append(f"  encryption: {_yaml_str(encryption)}")

    yaml_lines.append(f"  network: {_yaml_str(network)}")
    yaml_lines.append("  udp: true")
    yaml_lines.append("  packet-encoding: xudp")
    # Fast Open is an opt-in socket setting, not implied by TLS. Enabling it
    # unconditionally can stall otherwise healthy XHTTP endpoints on routers.
    tfo = _mapping_bool(stream.get("sockopt"), "tcpFastOpen", "tcp-fast-open")
    if tfo is not None:
        yaml_lines.append(f"  tfo: {'true' if tfo else 'false'}")

    if security == "reality":
        rs = stream.get("realitySettings") or {}
        fp = str(rs.get("fingerprint") or "").strip()
        public_key = str(rs.get("publicKey") or "").strip()
        short_id = rs.get("shortId")
        spider_x = str(rs.get("spiderX") or "").strip()
        mldsa = _first_text(rs.get("mldsa65Verify"), rs.get("mldsa65-verify"))

        yaml_lines.append("  tls: true")
        if sni:
            yaml_lines.append(f"  servername: {_yaml_str(sni)}")
        yaml_lines.append("  reality-opts:")
        if public_key:
            yaml_lines.append(f"    public-key: {_yaml_str(public_key)}")
        if short_id is not None:
            yaml_lines.append(f"    short-id: {_yaml_str(short_id)}")
        if mldsa:
            yaml_lines.append(f"    mldsa65-verify: {_yaml_str(mldsa)}")
        support = _mapping_bool(
            rs,
            "support-x25519mlkem768",
            "supportX25519MLKEM768",
            "support_x25519mlkem768",
        )
        yaml_lines.append(f"    support-x25519mlkem768: {'false' if support is False else 'true'}")
        if spider_x:
            yaml_lines.append(f"    spider-x: {_yaml_str(spider_x)}")
        yaml_lines.append(f"  client-fingerprint: {_yaml_str(fp or 'chrome')}")
    elif security == "tls":
        ts = stream.get("tlsSettings") or {}
        fp = str(ts.get("fingerprint") or "").strip()
        alpn = ts.get("alpn")
        allow_insecure = bool(ts.get("allowInsecure"))

        yaml_lines.append("  tls: true")
        if sni:
            yaml_lines.append(f"  servername: {_yaml_str(sni)}")
        yaml_lines.append(f"  client-fingerprint: {_yaml_str(fp or 'chrome')}")
        if isinstance(alpn, list):
            alpn_items = [str(x).strip() for x in alpn if str(x or "").strip()]
            if alpn_items:
                yaml_lines.append(f"  alpn: {_yaml_list(alpn_items)}")
        if allow_insecure:
            yaml_lines.append("  skip-cert-verify: true")

    if network == "xhttp":
        xs = stream.get("xhttpSettings") or {}
        path = str(xs.get("path") or "/")
        host = str(xs.get("host") or sni or "")
        mode = str(xs.get("mode") or "")
        opts = _build_xhttp_opts(path, host, mode, xs)
        yaml_lines.append("  xhttp-opts:")
        for key, value in opts.items():
            _yaml_append_key(yaml_lines, 4, key, value)
    elif network == "ws":
        ws = stream.get("wsSettings") or {}
        path = str(ws.get("path") or "/")
        headers = ws.get("headers") or {}
        host = ""
        if isinstance(headers, dict):
            host = str(headers.get("Host") or headers.get("host") or "").strip()
        if not host:
            host = sni
        yaml_lines.append("  ws-opts:")
        yaml_lines.append(f"    path: {_yaml_str(path)}")
        if host:
            yaml_lines.append("    headers:")
            yaml_lines.append(f"      Host: {_yaml_str(host)}")
    elif network == "grpc":
        gs = stream.get("grpcSettings") or {}
        service_name = str(gs.get("serviceName") or "").strip()
        if service_name:
            yaml_lines.append("  grpc-opts:")
            yaml_lines.append(f"    grpc-service-name: {_yaml_str(service_name)}")
    elif network == "httpupgrade":
        hu = stream.get("httpupgradeSettings") or {}
        path = str(hu.get("path") or "/")
        host = str(hu.get("host") or "").strip() or sni
        yaml_lines.append("  http-upgrade-opts:")
        yaml_lines.append(f"    path: {_yaml_str(path)}")
        if host:
            yaml_lines.append("    headers:")
            yaml_lines.append(f"      Host: {_yaml_str(host)}")
    elif network in {"mkcp", "kcp"}:
        kcp = _as_mapping(stream.get("kcpSettings") or stream.get("mkcpSettings"))
        opts: Dict[str, Any] = {}
        for key, aliases in {
            "mtu": ("mtu", "clientMtu"),
            "tti": ("tti", "clientTti"),
            "congestion": ("congestion",),
        }.items():
            value = _first_value(*(kcp.get(alias) for alias in aliases))
            if isinstance(value, (bool, int)):
                opts[key] = value
        if opts:
            _yaml_append_key(yaml_lines, 2, "mkcp-opts", opts)
    # network == "tcp" — bare, no transport opts (typical for reality+vision)

    _append_prizrak_proxy_options(yaml_lines, stream, outbound)

    yaml = "\n".join(yaml_lines) + "\n"
    return ProxyParseResult(name=name, yaml=yaml)


def _first_text(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _first_value(*values: Any) -> Any:
    for value in values:
        if value not in (None, ""):
            return value
    return None


def _as_mapping(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _prizrak_key(key: Any) -> str:
    text = str(key)
    return re.sub(r"(?<=[a-z0-9])([A-Z])", r"-\1", text).lower()


def _normalize_prizrak_tree(value: Any) -> Any:
    if isinstance(value, dict):
        return {_prizrak_key(key): _normalize_prizrak_tree(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize_prizrak_tree(item) for item in value]
    return value


def _append_prizrak_proxy_options(lines: List[str], stream: Dict[str, Any], outbound: Dict[str, Any]) -> None:
    udp443 = _prizrak_udp443(outbound.get("udp-443") or outbound.get("quic"))
    if udp443:
        lines.append(f"  udp-443: {udp443}")

    finalmask = _as_mapping(stream.get("finalmask") or outbound.get("finalmask"))
    masks: Dict[str, Any] = {}
    for target, aliases in {
        "tcp": ("tcp", "tcpmasks", "tcpMasks"),
        "udp": ("udp", "udpmasks", "udpMasks"),
    }.items():
        source = next((finalmask[key] for key in aliases if isinstance(finalmask.get(key), list)), None)
        if source:
            masks[target] = _normalize_prizrak_tree(source)
    if masks:
        _yaml_append_key(lines, 2, "finalmask", masks)

    mux = _as_mapping(outbound.get("mux"))
    cool = _as_mapping(outbound.get("mux.cool") or mux.get("cool"))
    if cool:
        _yaml_append_key(lines, 2, "mux.cool", _normalize_prizrak_tree(cool))


def _convert_trojan(
    settings: Dict[str, Any], stream: Dict[str, Any], name: str, outbound: Dict[str, Any]
) -> Optional[ProxyParseResult]:
    servers = settings.get("servers") if isinstance(settings, dict) else None
    server_config = servers[0] if isinstance(servers, list) and servers and isinstance(servers[0], dict) else {}
    server = str(server_config.get("address") or "").strip()
    password = str(server_config.get("password") or "").strip()
    port = _int_port(server_config.get("port"))
    if not server or not password or port is None:
        return None

    stream = _as_mapping(stream)
    network = str(stream.get("network") or "tcp").strip().lower() or "tcp"
    security = str(stream.get("security") or "tls").strip().lower()
    tls_settings = _as_mapping(stream.get("tlsSettings"))
    sni = _first_text(tls_settings.get("serverName"), tls_settings.get("server_name"))
    alpn = _string_list(tls_settings.get("alpn"))
    fingerprint = _first_text(tls_settings.get("fingerprint"))
    allow_insecure = _mapping_bool(tls_settings, "allowInsecure", "allow_insecure") is True

    yaml_lines: List[str] = []
    yaml_lines.append(f"- name: {_yaml_str(name)}")
    yaml_lines.append("  type: trojan")
    yaml_lines.append(f"  server: {_yaml_str(server)}")
    yaml_lines.append(f"  port: {port}")
    yaml_lines.append(f"  password: {_yaml_str(password)}")
    yaml_lines.append("  udp: true")

    if security == "tls":
        yaml_lines.append("  tls: true")
        yaml_lines.append("  tfo: true")
        if sni:
            yaml_lines.append(f"  sni: {_yaml_str(sni)}")
        if alpn:
            yaml_lines.append(f"  alpn: {_yaml_list(alpn)}")
        if fingerprint:
            yaml_lines.append(f"  client-fingerprint: {_yaml_str(fingerprint)}")
        if allow_insecure:
            yaml_lines.append("  skip-cert-verify: true")

    yaml_lines.append(f"  network: {_yaml_str(network)}")
    if network == "ws":
        ws_settings = _as_mapping(stream.get("wsSettings"))
        path = _first_text(ws_settings.get("path")) or "/"
        headers = _as_mapping(ws_settings.get("headers"))
        host = _first_text(headers.get("Host"), headers.get("host"))
        yaml_lines.append("  ws-opts:")
        yaml_lines.append(f"    path: {_yaml_str(path)}")
        if host:
            yaml_lines.append("    headers:")
            yaml_lines.append(f"      Host: {_yaml_str(host)}")
    elif network == "grpc":
        grpc_settings = _as_mapping(stream.get("grpcSettings"))
        service_name = _first_text(grpc_settings.get("serviceName"), grpc_settings.get("service_name"))
        if service_name:
            yaml_lines.append("  grpc-opts:")
            yaml_lines.append(f"    grpc-service-name: {_yaml_str(service_name)}")
    elif network == "httpupgrade":
        httpupgrade_settings = _as_mapping(stream.get("httpupgradeSettings"))
        path = _first_text(httpupgrade_settings.get("path")) or "/"
        host = _first_text(httpupgrade_settings.get("host"))
        yaml_lines.append("  http-upgrade-opts:")
        yaml_lines.append(f"    path: {_yaml_str(path)}")
        if host:
            yaml_lines.append("    headers:")
            yaml_lines.append(f"      Host: {_yaml_str(host)}")
    elif network not in {"tcp"}:
        return None

    _append_prizrak_proxy_options(yaml_lines, stream, outbound)
    return ProxyParseResult(name=name, yaml="\n".join(yaml_lines) + "\n")


def _int_port(value: Any) -> Optional[int]:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return None
    if port <= 0 or port > 65535:
        return None
    return port


def _int_or_none(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _string_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item or "").strip()]
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return []


def _hysteria_finalmask_obfs(finalmask: Dict[str, Any]) -> Tuple[str, str]:
    if not isinstance(finalmask, dict):
        return "", ""
    masks = finalmask.get("udpmasks")
    if not isinstance(masks, list):
        masks = finalmask.get("udp")
    if not isinstance(masks, list):
        return "", ""
    for item in masks:
        if not isinstance(item, dict):
            continue
        obfs_type = str(item.get("type") or "").strip()
        settings = _as_mapping(item.get("settings"))
        password = _first_text(
            settings.get("password"),
            settings.get("obfs-password"),
            settings.get("obfsPassword"),
            settings.get("obfs_password"),
        )
        if obfs_type or password:
            return obfs_type, password
    return "", ""


def _convert_hysteria2(
    settings: Dict[str, Any],
    stream: Dict[str, Any],
    name: str,
    proto: str,
) -> Optional[ProxyParseResult]:
    settings = _as_mapping(settings)
    stream = _as_mapping(stream)
    hysteria_settings = _as_mapping(stream.get("hysteriaSettings"))
    tls_settings = _as_mapping(stream.get("tlsSettings"))
    finalmask = _as_mapping(stream.get("finalmask"))
    quic_params = _as_mapping(finalmask.get("quicParams"))

    version = _int_or_none(_first_value(settings.get("version"), hysteria_settings.get("version")))
    if version not in (None, 2) and proto == "hysteria":
        return None

    server = _first_text(
        settings.get("address"),
        settings.get("server"),
        hysteria_settings.get("address"),
        hysteria_settings.get("server"),
    )
    port = _int_port(_first_value(settings.get("port"), hysteria_settings.get("port")))
    password = _first_text(
        hysteria_settings.get("auth"),
        hysteria_settings.get("auth_str"),
        hysteria_settings.get("authStr"),
        settings.get("auth"),
        settings.get("password"),
    )
    if not server or port is None or not password:
        return None

    sni = _first_text(
        tls_settings.get("serverName"),
        tls_settings.get("servername"),
        hysteria_settings.get("sni"),
        settings.get("sni"),
    )
    alpn = _string_list(_first_value(tls_settings.get("alpn"), hysteria_settings.get("alpn")))
    if not alpn:
        alpn = ["h3"]

    allow_insecure = bool(
        _mapping_bool(tls_settings, "allowInsecure", "allow_insecure", "skip-cert-verify", "skipCertVerify")
        or _mapping_bool(settings, "allowInsecure", "insecure", "skip-cert-verify", "skipCertVerify")
    )

    up = _first_text(
        hysteria_settings.get("up"),
        settings.get("up"),
        quic_params.get("brutalUp"),
        quic_params.get("up"),
    )
    down = _first_text(
        hysteria_settings.get("down"),
        settings.get("down"),
        quic_params.get("brutalDown"),
        quic_params.get("down"),
    )

    obfs = _first_text(
        hysteria_settings.get("obfs"),
        settings.get("obfs"),
        hysteria_settings.get("obfsType"),
    )
    obfs_password = _first_text(
        hysteria_settings.get("obfs-password"),
        hysteria_settings.get("obfs_password"),
        hysteria_settings.get("obfsPassword"),
        settings.get("obfs-password"),
        settings.get("obfs_password"),
        settings.get("obfsPassword"),
    )
    fm_obfs, fm_obfs_password = _hysteria_finalmask_obfs(finalmask)
    if not obfs:
        obfs = fm_obfs
    if not obfs_password:
        obfs_password = fm_obfs_password

    yaml_lines: List[str] = []
    yaml_lines.append(f"- name: {_yaml_str(name)}")
    yaml_lines.append("  type: hysteria2")
    yaml_lines.append(f"  server: {_yaml_str(server)}")
    yaml_lines.append(f"  port: {port}")
    yaml_lines.append(f"  password: {_yaml_str(password)}")
    yaml_lines.append("  udp: true")
    yaml_lines.append("  fast-open: true")
    if alpn:
        yaml_lines.append(f"  alpn: {_yaml_list(alpn)}")
    if up:
        yaml_lines.append(f"  up: {_yaml_str(up)}")
    if down:
        yaml_lines.append(f"  down: {_yaml_str(down)}")
    if sni:
        yaml_lines.append(f"  sni: {_yaml_str(sni)}")
    if allow_insecure:
        yaml_lines.append("  skip-cert-verify: true")
    if obfs:
        yaml_lines.append(f"  obfs: {_yaml_str(obfs)}")
    if obfs_password:
        yaml_lines.append(f"  obfs-password: {_yaml_str(obfs_password)}")

    yaml = "\n".join(yaml_lines) + "\n"
    return ProxyParseResult(name=name, yaml=yaml)


def _fallback_name(outbound: Dict[str, Any], idx: int) -> str:
    proto = str(outbound.get("protocol") or "proxy").strip()
    settings = outbound.get("settings") or {}
    if isinstance(settings, dict):
        for key in ("vnext", "servers"):
            arr = settings.get(key)
            if isinstance(arr, list) and arr and isinstance(arr[0], dict):
                addr = str(arr[0].get("address") or "").strip()
                if addr:
                    return f"{proto}-{addr}"
    return f"{proto}-{idx + 1}"


def _unique_name(base: str, used: Dict[str, int]) -> str:
    name = base or "proxy"
    count = used.get(name, 0)
    if count == 0:
        used[name] = 1
        return name
    suffix = count + 1
    while True:
        candidate = f"{name}_{suffix}"
        if used.get(candidate, 0) == 0:
            used[name] = suffix
            used[candidate] = 1
            return candidate
        suffix += 1


SubscriptionResult = Tuple[List[ProxyParseResult], List[Dict[str, str]]]


def _iter_json_proxy_profiles(
    obj: Any,
    parent_name: str = "",
) -> Iterable[Tuple[List[Tuple[Dict[str, Any], str]], bool]]:
    """Yield the proxy outbounds belonging to each JSON profile wrapper."""

    if isinstance(obj, list):
        for item in obj:
            yield from _iter_json_proxy_profiles(item, parent_name)
        return
    if not isinstance(obj, dict):
        return

    if _is_sing_box_subscription_config(obj):
        for outbound, name_hint in _iter_sing_box_proxy_outbounds(obj):
            yield [(outbound, name_hint)], False
        return

    name_hint = _json_name_hint(obj) or parent_name
    if _is_proxy_outbound(obj):
        yield [(obj, name_hint)], _xray_json_requires_full_profile(obj)
        return

    outbounds = obj.get("outbounds")
    if isinstance(outbounds, list):
        profile = [
            (outbound, name_hint)
            for outbound in outbounds
            if _is_proxy_outbound(outbound)
        ]
        if profile:
            yield profile, _xray_json_requires_full_profile(obj)
        return

    for key in ("configs", "items", "nodes", "profiles", "servers", "subscriptions"):
        child = obj.get(key)
        if isinstance(child, (dict, list)):
            yield from _iter_json_proxy_profiles(child, name_hint)


def convert_subscription_text(
    body: str,
    *,
    existing_names: Optional[Iterable[str]] = None,
) -> SubscriptionResult:
    """Parse Xray/sing-box JSON subscription text and convert each outbound to Mihomo YAML.

    Returns (proxies, skipped). `proxies` are ProxyParseResult with unique names.
    `existing_names` lets the caller seed the name registry to avoid collisions
    with proxies already present in the target config.
    Raises ValueError if the body does not look like a supported JSON subscription.
    """
    parsed = _load_subscription_json(body)
    if parsed is None:
        raise ValueError("not_xray_json")

    profiles = list(_iter_json_proxy_profiles(parsed))
    if not profiles:
        return [], []

    used: Dict[str, int] = {}
    if existing_names:
        for n in existing_names:
            n_str = str(n or "").strip()
            if n_str:
                used[n_str] = 1

    proxies: List[ProxyParseResult] = []
    skipped: List[Dict[str, str]] = []
    # HAPP-style JSON may contain a synthetic selector profile whose
    # ``outbounds`` are the same endpoints that are also published as
    # individual named profiles.  Xray deliberately treats one JSON wrapper
    # as one selectable node; Mihomo previously flattened every outbound and
    # therefore imported the selector's 15 fallbacks plus the 16 real
    # profiles (31 entries for the morinsq feed).  Prefer one convertible
    # outbound per logical profile so both cores expose the same catalog.
    item_idx = 0
    for profile, structured in profiles:
        if structured:
            outbound, name_hint = profile[0]
            skipped.append({"name": name_hint or _fallback_name(outbound, 0), "reason": STRUCTURED_PROFILE_REASON})
            continue
        profile_errors: List[Dict[str, str]] = []
        converted = False
        for outbound, name_hint in profile:
            base_name = (name_hint or "").strip() or _fallback_name(outbound, item_idx)
            item_idx += 1
            proto = str(outbound.get("protocol") or "").strip().lower()
            trial_used = dict(used)
            unique = _unique_name(base_name, trial_used)
            try:
                result = convert_outbound_to_mihomo(outbound, unique)
            except Exception as exc:
                profile_errors.append(
                    {"name": base_name, "reason": f"convert_error: {type(exc).__name__}: {exc}"}
                )
                continue
            if result is None:
                profile_errors.append(
                    {"name": base_name, "reason": f"unsupported_protocol: {proto or '?'}"}
                )
                continue
            proxies.append(result)
            used = trial_used
            converted = True
            break
        if not converted:
            skipped.extend(profile_errors)
    return proxies, skipped


def convert_subscription_source_text(
    body: str,
    *,
    existing_names: Optional[Iterable[str]] = None,
) -> Tuple[List[ProxyParseResult], List[Dict[str, str]], str]:
    """Convert an Xray subscription body to Mihomo proxies.

    Happ and ordinary Xray subscriptions are not limited to full Xray JSON:
    they may contain plain/base64 share-URI lists.  The import UI uses this
    broader entry point so both formats take the same static ``proxies`` path
    and remain refreshable by the managed-subscription service.
    """

    try:
        proxies, skipped = convert_subscription_text(
            body,
            existing_names=existing_names,
        )
        return proxies, skipped, "xray-json"
    except ValueError as exc:
        if str(exc or "") != "not_xray_json":
            raise

    links = parse_subscription_links(body)
    if not links:
        raise ValueError("not_xray_json")

    probe = _subscription_body_source_probe(body)
    if bool(probe.get("placeholder")):
        raise SubscriptionPlaceholderError(str(probe.get("placeholder_kind") or ""))

    used: Dict[str, int] = {}
    for raw_name in existing_names or ():
        name = str(raw_name or "").strip()
        if name:
            used[name] = 1

    proxies: List[ProxyParseResult] = []
    skipped: List[Dict[str, str]] = []
    for link in links:
        try:
            parsed = parse_proxy_uri(link)
            unique = _unique_name(str(parsed.name or "PROXY").strip() or "PROXY", used)
            if unique != parsed.name:
                parsed = parse_proxy_uri(link, custom_name=unique)
            proxies.append(parsed)
        except Exception as exc:
            skipped.append({"name": str(link or "")[:180], "reason": str(exc or "parse_failed")})

    return proxies, skipped, "share-links"


def format_proxies_section(proxies: Iterable[ProxyParseResult]) -> str:
    """Combine individual proxy YAML blocks into a single `proxies:` section.

    Each block already starts with `- name: ...` at column 0; we prepend a
    `proxies:` header and indent each block by two spaces.
    """
    blocks: List[str] = []
    for p in proxies:
        text = str(p.yaml or "").rstrip("\n")
        if not text:
            continue
        indented = "\n".join(("  " + line) if line else line for line in text.split("\n"))
        blocks.append(indented)
    if not blocks:
        return "proxies: []\n"
    return "proxies:\n" + "\n\n".join(blocks) + "\n"
