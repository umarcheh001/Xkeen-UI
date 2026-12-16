"""Transactional, one-click DNS protection for Mihomo on Keenetic.

The assistant deliberately owns only one top-level ``dns`` block and the
Keenetic ``opkg dns-override`` switch.  Public DoH queries are addressed by IP
and explicitly sent through an existing Mihomo proxy group, so resolving the
resolver itself cannot create a bootstrap loop.

Every change is validated before it is written, backed up, restarted and
tested with a real DNS query.  The exact previous config is kept outside the
active profile and is restored on disable or on any failed enable.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import random
import re
import shlex
import shutil
import socket
import stat
import struct
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from services.cores import core_runtime, resolve_running_core_for_status, settled_core_owner
from core.paths import UI_STATE_DIR
from services.io.atomic import _atomic_write_json, _atomic_write_text
from services.keenetic_rci import fetch_rci_json
from services.xkeen_commands_catalog import resolve_xkeen_init_script
from utils.firmware import ndmc_path as _resolve_ndmc, run_ndmc


STATE_FILENAME = "mihomo_dns.json"
# The guard's own trace.  It lives beside the assistant state instead of inside
# it because a release *clears* that state, and every "is this assistant
# configured?" check keys off the state file being there.
RELEASE_FILENAME = "mihomo_dns_watchdog.json"
MANAGED_BEGIN = "# BEGIN XKeen UI Mihomo DNS (managed)"
MANAGED_END = "# END XKeen UI Mihomo DNS (managed)"
DNS_LISTEN = "0.0.0.0:53"
PROBE_DOMAIN = "example.com"
# How long the guard may reuse the firmware's answer about ``opkg
# dns-override``.  Only the panel and a person at the CLI ever flip that
# switch: the panel refreshes this cache itself, and a hand-made change is
# noticed on the next read.  Ten minutes turns 20 router-log sessions into one.
OVERRIDE_STATUS_CACHE_TTL = 600.0
_OVERRIDE_STATUS_CACHE: dict[str, Any] = {}
# ``show running-config`` is already needed to determine dns-override.  Keep
# the same output around so the DNS assistant can inspect the two adjacent
# Keenetic DNS switches without opening another ndm session (and without
# making the watchdog noisier on low-power routers).
_RUNNING_CONFIG_CACHE: dict[str, Any] = {}
# The same idea for ``dns-proxy no filter engine``: it repairs drift that only
# appears when the router boots, so repeating it every guard tick buys nothing.
FILTER_RECONCILE_INTERVAL = 600.0
_FILTER_RECONCILE_STATE: dict[str, float] = {}
# Firmware without the Internet-filter component answers the command with an
# error ndm writes to the router log.  The answer is kept on disk together with
# what the firmware is -- its release and its component list -- so a panel
# restart does not ask again; an update or a new component asks once more.
FILTER_ABSENT_FILENAME = "keenetic_dns_filter.json"
_FILTER_ABSENT_FILE = os.path.join(UI_STATE_DIR, FILTER_ABSENT_FILENAME)
DEFAULT_FAKE_IP_RANGE = "198.18.0.1/16"
DEFAULT_FAKE_IP_FILTER_MODE = "blacklist"
DEFAULT_FAKE_IP_FILTERS = ("*.lan", "*.local")
DEFAULT_FAKE_IP_EXTRA_FILTERS = ("+.tsarea.tv",)
DEFAULT_GEOSITE_URL = "https://github.com/v2fly/domain-list-community/releases/latest/download/dlc.dat"
# Domain rule-sets are a GeoSite-free alternative for Fake-IP filters.  Keep
# the names stable: they are referenced by ``rule-set:...`` values in the
# generated DNS block and can also be reused by the user's routing rules.
DEFAULT_DOMAIN_RULE_PROVIDERS = {
    "category_ru@domain": "https://github.com/MetaCubeX/meta-rules-dat/raw/refs/heads/meta/geo/geosite/category-ru.mrs",
    "geosite_private@domain": "https://github.com/MetaCubeX/meta-rules-dat/raw/refs/heads/meta/geo/geosite/private.mrs",
    # MetaCubeX does not publish a category-ai.mrs file.  Keep the provider
    # name requested by the UI profile, but point it at the maintained
    # non-China AI/chat category which covers ChatGPT, Claude, Gemini, etc.
    "category-ai@domain": "https://github.com/MetaCubeX/meta-rules-dat/raw/refs/heads/meta/geo/geosite/category-ai-chat-!cn.mrs",
    # Keep GitHub, Releases and GitHub-hosted panel updates on real addresses.
    "github@domain": "https://github.com/MetaCubeX/meta-rules-dat/raw/refs/heads/meta/geo/geosite/github.mrs",
    # Mobile operator whitelist used by the optional protected-DNS preset.
    # Keep this on the author's current YAML source: the published MRS
    # snapshot can lag behind the main domains/whitelist.yaml list.
    "whitelist-yota": "https://raw.githubusercontent.com/tobedeclared/mihomo/main/domains/whitelist.yaml",
}
DOMAIN_RULE_PROVIDER_ALIASES = {
    "category_ru@domain": ("category-ru@domain",),
    "geosite_private@domain": ("geosite-private@domain",),
    "category-ai@domain": ("category_ai@domain",),
}
MOBILE_BS_PROVIDER = "whitelist-yota"
MOBILE_BS_BOOTSTRAP = ("77.88.8.88", "77.88.8.2")
MOBILE_BS_TUNNEL = (
    ("tls://8.8.8.8", "dns.google"),
    ("tls://1.1.1.1", "cloudflare-dns.com"),
)
MOBILE_BS_YANDEX = (
    "tls://77.88.8.88#DIRECT&name-cert-verify=safe.dot.dns.yandex.net",
    "tls://77.88.8.2#DIRECT&name-cert-verify=safe.dot.dns.yandex.net",
)
DEFAULT_REDIR_BOOTSTRAP = ("77.88.8.8", "1.1.1.1")
DEFAULT_REDIR_ROUTED_NAMESERVERS = (
    ("https://8.8.8.8/dns-query", "dns.google"),
    ("https://1.1.1.1/dns-query", "cloudflare-dns.com"),
)
DEFAULT_FAKE_IP_BOOTSTRAP = ("77.88.8.8", "77.88.8.1")
DEFAULT_FAKE_IP_NAMESERVERS = (
    "https://geohide.ru/dns-query",
    "quic://dns.comss.one",
    "https://dns.alidns.com/dns-query",
)
DEFAULT_FAKE_IP_ROUTED_NAMESERVERS = (
    ("https://cloudflare-dns.com/dns-query", "cloudflare-dns.com"),
    ("https://dns.google/dns-query", "dns.google"),
    ("tls://8.8.8.8", "dns.google"),
    ("tls://1.1.1.1", "cloudflare-dns.com"),
)
DEFAULT_FAKE_IP_DNS_POLICY = {
    "rule-set:category_ru@domain": DEFAULT_FAKE_IP_BOOTSTRAP,
    "rule-set:category-ai@domain": ("https://dns.comss.one/dns-query",),
}
# The Xray assistant lets the operator choose public, local and direct DNS
# servers.  Mihomo has the same primitives, but expresses them as
# ``nameserver`` and ``nameserver-policy`` entries.  Keep the defaults in one
# place so the UI can show an honest preview and the generated YAML remains
# deterministic.
MAX_DNS_SERVERS = 8
MAX_DNS_DOMAINS = 64
DNS_SERVER_SCHEMES = ("http", "https", "quic", "tls", "tcp", "udp")
DEFAULT_DNS_OPTIONS = {
    "tunnel": tuple(item[0] for item in DEFAULT_REDIR_ROUTED_NAMESERVERS),
    "local_resolvers": (),
    "local_domains": (),
    "direct_resolvers": (),
    "direct_domains": (),
}
DNS_SELECTOR_NAME = "DNS Proxy"
DNS_SELECTOR_ICON = "https://img.icons8.com/fluency/96/dns.png"
DNS_MODES = ("redir-host", "fake-ip")
FAKE_IP_FILTER_MODES = ("blacklist", "whitelist", "rule")
IPTABLES_BINARIES = ("/opt/sbin/iptables", "iptables")
IP_BINARIES = ("/opt/sbin/ip", "ip")
XKEEN_FIREWALL_CHAIN = "xkeen"
XKEEN_INIT_SCRIPT = "/opt/etc/init.d/S05xkeen"
# Keenetic creates a separate DNS redirect for every access policy.  The
# system-profile switch and ``opkg dns-override`` do not remove those rules,
# so Mihomo needs its own first-in-PREROUTING chain to bring LAN queries back
# to the listener on port 53.  The firmware chains remain untouched.
MIHOMO_DNS_CAPTURE_CHAIN = "XKEEN_UI_MIHOMO_DNS"
MIHOMO_DNS_CAPTURE_INTERVAL = 30.0
_MIHOMO_DNS_CAPTURE_STATE: dict[str, Any] = {"active": False, "at": 0.0}
LEGACY_FAKE_IP_EXCLUSION = "198.18.0.0/15"
_LOCK = threading.RLock()
DNS_TYPE_MX = 15


class MihomoDnsError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "mihomo_dns_failed",
        details: Any = None,
        rolled_back: bool = False,
    ):
        super().__init__(message)
        self.code = code
        self.details = details
        self.rolled_back = bool(rolled_back)


def _sha256(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _read_text(path: str, default: Optional[str] = None) -> Optional[str]:
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return default


def _state_dir(ui_state_dir: str, config_file: str) -> str:
    root = str(ui_state_dir or "").strip()
    if root:
        return os.path.join(root, "mihomo-dns")
    return os.path.join(os.path.dirname(os.path.abspath(config_file)), ".xkeen-ui-state", "mihomo-dns")


def _state_path(ui_state_dir: str, config_file: str) -> str:
    return os.path.join(_state_dir(ui_state_dir, config_file), STATE_FILENAME)


def _load_state(ui_state_dir: str, config_file: str) -> dict[str, Any]:
    path = _state_path(ui_state_dir, config_file)
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _save_state(ui_state_dir: str, config_file: str, state: dict[str, Any]) -> None:
    path = _state_path(ui_state_dir, config_file)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _atomic_write_json(path, state)


def _clear_state(ui_state_dir: str, config_file: str) -> None:
    try:
        os.remove(_state_path(ui_state_dir, config_file))
    except FileNotFoundError:
        pass


def _release_path(ui_state_dir: str, config_file: str) -> str:
    return os.path.join(_state_dir(ui_state_dir, config_file), RELEASE_FILENAME)


def read_release(*, config_file: str, ui_state_dir: str) -> Optional[dict[str, Any]]:
    """The last time the shared guard handed DNS back, if it has not been read away.

    The panel shows this instead of a plain "off": protection that switched
    itself off is not the same thing as protection nobody turned on.
    """

    try:
        value = json.loads(Path(_release_path(ui_state_dir, config_file)).read_text(encoding="utf-8"))
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def _record_release(ui_state_dir: str, config_file: str, released: dict[str, Any]) -> None:
    path = _release_path(ui_state_dir, config_file)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _atomic_write_json(path, released)
    except Exception:
        pass


def _clear_release(ui_state_dir: str, config_file: str) -> None:
    """Forget the guard's trace once the operator acts on the protection again."""

    try:
        os.remove(_release_path(ui_state_dir, config_file))
    except FileNotFoundError:
        pass
    except Exception:
        pass


_TOP_LEVEL_KEY_RE = re.compile(r"^(?P<key>[A-Za-z0-9_.-]+)[ \t]*:(?P<tail>[^\r\n]*)$", re.MULTILINE)


def _top_level_section(text: str, key: str) -> Optional[tuple[int, int, str]]:
    """Return the complete top-level YAML section without parsing user YAML."""

    matches = list(_TOP_LEVEL_KEY_RE.finditer(str(text or "")))
    for index, match in enumerate(matches):
        if match.group("key") != key:
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        # Include at most the blank lines immediately preceding the next key in
        # the replacement.  This avoids joining the following section to the
        # managed END marker when a user config has no trailing newline.
        return match.start(), end, text[match.start():end]
    return None


def _without_dns_section(text: str) -> str:
    """Remove one top-level DNS mapping, retaining unrelated trailing comments."""

    source = str(text or "")
    sections = [match for match in _TOP_LEVEL_KEY_RE.finditer(source) if match.group("key") == "dns"]
    if len(sections) != 1:
        raise MihomoDnsError("Ожидался один раздел dns в config.yaml.", code="dns_clear_ambiguous")
    section = _top_level_section(source, "dns")
    if section is None:
        raise MihomoDnsError("Раздел dns не найден в config.yaml.", code="dns_clear_ambiguous")
    start, end, body = section
    prefix = source[:start]
    marker = MANAGED_BEGIN + "\n"
    if prefix.endswith(marker):
        prefix = prefix[:-len(marker)]
    lines = body.splitlines(keepends=True)
    trailing: list[str] = []
    while lines and (not lines[-1].strip() or lines[-1].startswith("#")):
        line = lines.pop()
        if line.strip() == MANAGED_END:
            break
        trailing.insert(0, line)
    return prefix + "".join(trailing) + source[end:]


def _strip_yaml_scalar(value: str) -> str:
    raw = str(value or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {"'", '"'}:
        raw = raw[1:-1]
    return raw.replace("''", "'").strip()


def _yaml_section(text: str, key: str) -> Any:
    import yaml

    section = _top_level_section(text, key)
    if section is None:
        return None
    try:
        parsed = yaml.safe_load(section[2])
    except yaml.YAMLError:
        # Aliases can refer to anchors defined outside this section.
        try:
            parsed = yaml.safe_load(text)
        except yaml.YAMLError:
            return None
    return parsed.get(key) if isinstance(parsed, dict) else None


def _dns_runtime_config(text: str) -> dict[str, Any]:
    """Inspect the user-visible DNS section without claiming ownership of it.

    The managed comments are intentionally not required here.  YAML formatters
    and manual edits may remove comments while leaving the complete, working
    ``dns`` mapping in place.  Ownership/rollback still uses the transaction
    hash below, but runtime status must be based on the actual configuration.
    """

    parsed = _yaml_section(text, "dns")
    config = parsed if isinstance(parsed, dict) else {}
    dns_enabled = config.get("enable") is True
    listen = str(config.get("listen") or "")
    normalized_listen = listen.rsplit("/", 1)[0].strip().lower()
    listener_configured = bool(
        dns_enabled
        and re.search(r"(?:^|:)(?:53)$", normalized_listen)
    )
    return {
        "present": _top_level_section(text, "dns") is not None,
        "enabled": dns_enabled,
        "listen": listen,
        "listener_configured": listener_configured,
        "mode": str(config.get("enhanced-mode") or "").lower(),
        "fake_ip_range": str(config.get("fake-ip-range") or ""),
        "fake_ip_range6": str(config.get("fake-ip-range6") or ""),
        "prefer_h3": config.get("prefer-h3") is True,
    }


def _with_dns_disabled(text: str) -> tuple[str, bool]:
    """Disable Mihomo DNS without deleting the user's ``dns`` mapping.

    ``no opkg dns-override`` only asks KeeneticOS to start its own resolver; it
    does not make Mihomo ignore a listener that is still configured on port 53.
    A restart with that listener intact leaves the two processes racing for the
    same socket.  For a config edited after the assistant ran (or a completely
    user-owned config), preserve the mapping and change only its direct
    ``enable`` key instead of restoring an old whole-file snapshot.

    The assistant already inspects this small part of YAML textually so that it
    never reformats the rest of a profile.  Use the least-indented ``enable``
    key in the section: nested mappings may legally contain keys with the same
    name, but the direct DNS switch is the shallow one.
    """

    source = str(text or "")
    section = _top_level_section(source, "dns")
    if section is None:
        return source, False
    start, _end, body = section
    first_line, separator, tail = body.partition("\n")
    # Flow-style mappings cannot be patched byte-for-byte with this narrow
    # helper.  Refuse to guess; the emergency path will still restore the
    # firmware switch and record that the listener could not be parked.
    if first_line.partition(":")[2].strip():
        return source, False

    matches = list(re.finditer(
        r"(?m)^(?P<indent>[ \t]+)enable(?P<colon>[ \t]*:[ \t]*)"
        r"(?P<value>[^#\r\n]*?)(?P<comment>[ \t]*(?:#.*)?)$",
        body,
    ))
    if matches:
        match = min(matches, key=lambda item: len(item.group("indent").expandtabs(8)))
        value = _strip_yaml_scalar(match.group("value")).lower()
        if value in {"false", "no", "off", "0"}:
            return source, False
        replacement = (
            f'{match.group("indent")}enable{match.group("colon")}false'
            f'{match.group("comment")}'
        )
        patched_body = body[:match.start()] + replacement + body[match.end():]
    else:
        # A missing enable key means Mihomo's DNS is not active, but inserting
        # an explicit false makes the parked state unambiguous on later edits.
        indent_match = re.search(r"(?m)^([ \t]+)[A-Za-z0-9_.-]+[ \t]*:", tail)
        indent = indent_match.group(1) if indent_match else "  "
        patched_body = first_line + "\n" + indent + "enable: false"
        if separator:
            patched_body += "\n" + tail

    return source[:start] + patched_body + source[start + len(body):], True


def _with_dns_enabled(text: str) -> tuple[str, bool]:
    """Re-enable a preserved DNS mapping without rewriting its contents."""

    source = str(text or "")
    section = _top_level_section(source, "dns")
    if section is None:
        return source, False
    start, _end, body = section
    first_line, separator, tail = body.partition("\n")
    if first_line.partition(":")[2].strip():
        return source, False

    matches = list(re.finditer(
        r"(?m)^(?P<indent>[ \t]+)enable(?P<colon>[ \t]*:[ \t]*)"
        r"(?P<value>[^#\r\n]*?)(?P<comment>[ \t]*(?:#.*)?)$",
        body,
    ))
    if matches:
        match = min(matches, key=lambda item: len(item.group("indent").expandtabs(8)))
        value = _strip_yaml_scalar(match.group("value")).lower()
        if value in {"true", "yes", "on", "1"}:
            return source, False
        replacement = (
            f'{match.group("indent")}enable{match.group("colon")}true'
            f'{match.group("comment")}'
        )
        patched_body = body[:match.start()] + replacement + body[match.end():]
    else:
        indent_match = re.search(r"(?m)^([ \t]+)[A-Za-z0-9_.-]+[ \t]*:", tail)
        indent = indent_match.group(1) if indent_match else "  "
        patched_body = first_line + "\n" + indent + "enable: true"
        if separator:
            patched_body += "\n" + tail

    return source[:start] + patched_body + source[start + len(body):], True


def _with_dns_listener(text: str, mode: str) -> str:
    """Patch just the listener fields of a user's DNS mapping."""
    import yaml

    section = _top_level_section(text, "dns")
    if section is None:
        raise MihomoDnsError("В профиле нет раздела DNS.", code="dns_mapping_missing")
    start, end, body = section
    fields = {"enable": "true", "listen": DNS_LISTEN, "enhanced-mode": mode}
    try:
        tree = yaml.compose(body)
        mapping = tree.value[0][1] if isinstance(tree, yaml.MappingNode) else None
    except yaml.YAMLError as exc:
        raise MihomoDnsError("DNS-блок с внешними YAML-ссылками нельзя применить автоматически.",
                             code="dns_mapping_unsupported") from exc
    if not isinstance(mapping, yaml.MappingNode):
        raise MihomoDnsError("В профиле нет настроек DNS.", code="dns_mapping_missing")
    if mapping.flow_style:
        dns = _yaml_section(text, "dns")
        dns.update({"enable": True, "listen": DNS_LISTEN, "enhanced-mode": mode})
        rendered = yaml.safe_dump({"dns": dns}, allow_unicode=True, sort_keys=False)
        return text[:start] + rendered + "\n" + text[end:]
    edits = []
    for key, value in mapping.value:
        if key.value in fields:
            if not isinstance(value, yaml.ScalarNode) or value.start_mark.line != key.start_mark.line:
                raise MihomoDnsError("Не удалось обновить поля DNS-блока.", code="dns_mapping_unsupported")
            edits.append((value.start_mark.index, value.end_mark.index, fields.pop(key.value)))
    for left, right, replacement in sorted(edits, reverse=True):
        body = body[:left] + replacement + body[right:]
    head, _, tail = body.partition("\n")
    indent = " " * mapping.value[0][0].start_mark.column
    return text[:start] + head + "\n" + "".join(
        f"{indent}{key}: {value}\n" for key, value in fields.items()
    ) + tail + text[end:]


def has_config_nameservers(text: str) -> bool:
    mapping = _yaml_section(text, "dns")
    upstreams = mapping.get("nameserver") if isinstance(mapping, dict) else None
    return isinstance(upstreams, list) and any(isinstance(server, str) and server.strip() for server in upstreams)


def profile_dns_original(content: str, *, config_file: str, ui_state_dir: str, include_managed: bool = False) -> str | None:
    state = _load_state(ui_state_dir, config_file)
    managed = include_managed and state.get("enabled") and MANAGED_BEGIN in content and MANAGED_END in content
    if not (state.get("from_profile") or managed) or _sha256(content) != state.get("applied_sha256"):
        return None
    snapshot = state.get("original_config")
    original = _read_text(snapshot) if snapshot else None
    return original if original is not None and _sha256(original) == state.get("original_sha256") else None


def preserve_profile_dns(original: str, updated: str) -> str:
    active = _top_level_section(original, "dns")
    incoming = _top_level_section(updated, "dns")
    if active is None:
        return updated
    import yaml

    router = _yaml_section(original, "dns")
    provider = _yaml_section(updated, "dns")
    if not has_config_nameservers(updated):
        raise MihomoDnsError("В обновлённом профиле отсутствуют DNS-серверы.", code="profile_dns_missing")
    provider.update({key: router[key] for key in ("listen", "enable", "enhanced-mode", "listen-routing-mark") if key in router})
    _check_profile_dns_upstreams(provider)
    active_dns = yaml.safe_dump({"dns": provider}, allow_unicode=True, sort_keys=False)
    if incoming is None:
        return updated.rstrip("\n") + "\n\n" + active_dns
    start, end, _ = incoming
    return updated[:start] + active_dns + updated[end:]


def update_profile_dns_snapshot(original: str, applied: str, *, config_file: str, ui_state_dir: str) -> None:
    state = _load_state(ui_state_dir, config_file)
    section = _top_level_section(applied, "dns")
    previous_snapshot = Path(state["original_config"]) if state.get("original_config") else None
    snapshot = _snapshot_original(ui_state_dir, config_file, original)
    state.update(original_config=snapshot, original_sha256=_sha256(original), applied_sha256=_sha256(applied),
                 applied_dns_sha256=_sha256(section[2]) if section else "")
    _save_state(ui_state_dir, config_file, state)
    transaction_dir = Path(_state_dir(ui_state_dir, config_file), "transactions").resolve()
    if (
        previous_snapshot is not None and previous_snapshot.name == "config.before.yaml"
        and previous_snapshot.parent.parent.resolve() == transaction_dir
    ):
        try:
            previous_snapshot.unlink()
            previous_snapshot.parent.rmdir()
        except OSError:
            pass


def check_profile_dns_after_reload(content: str) -> None:
    runtime = _dns_runtime_config(content)
    fake_ip = runtime["mode"] == "fake-ip"
    if fake_ip:
        _normalize_fake_ip_options({"range": runtime["fake_ip_range"], "range6": runtime.get("fake_ip_range6")})
    if fake_ip and not _fake_ip_route_available(content, runtime["fake_ip_range"] or DEFAULT_FAKE_IP_RANGE):
        raise MihomoDnsError("Маршрут Fake-IP не подтверждён после обновления профиля.",
                             code="fake_ip_route_unverified")
    dns = _yaml_section(content, "dns")
    _check_profile_dns_upstreams(dns)
    hosts = _router_lan_addresses() or _local_probe_hosts()
    qtype = DNS_TYPE_MX if fake_ip else 1
    if not all(_dns_probe(timeout=4, qtype=qtype, hosts=hosts, tcp=tcp).get("ok") for tcp in (False, True)):
        raise MihomoDnsError("DNS профиля не ответил после обновления.", code="dns_probe_failed")


def _check_profile_dns_upstreams(dns):
    upstreams = []
    for key in ("nameserver", "default-nameserver", "proxy-server-nameserver", "direct-nameserver", "fallback"):
        values = dns.get(key)
        if isinstance(values, list):
            upstreams.extend(values)
    for key in ("nameserver-policy", "proxy-server-nameserver-policy"):
        policy = dns.get(key)
        for values in policy.values() if isinstance(policy, dict) else ():
            upstreams.extend(values if isinstance(values, list) else [values])
    if any(_dns_server_loops_into_listener(server) for server in upstreams):
        raise MihomoDnsError("Один из DNS-серверов профиля указывает на порт 53 этого роутера.",
                             code="dns_upstream_loop")
    bootstrap = dns.get("default-nameserver")
    if bootstrap and any(isinstance(server, str) and (
        server.strip().lower() in {"system", "system://", "dhcp://system"} or
        _dns_server_loops_into_listener(server)
    ) for server in bootstrap):
        if any(isinstance(upstream, str) and upstream.startswith(("https://", "tls://", "quic://")) for upstream in upstreams):
            raise MihomoDnsError("Bootstrap DNS не должен обращаться к системному DNS при включённом override.",
                                 code="dns_bootstrap_loop")


def _proxy_groups(text: str) -> list[str]:
    groups = _yaml_section(text, "proxy-groups")
    return list(dict.fromkeys(
        group["name"] for group in groups
        if isinstance(group, dict) and isinstance(group.get("name"), str) and group["name"]
    )) if isinstance(groups, list) else []


def _select_proxy_group(text: str) -> Optional[str]:
    names = _proxy_groups(text)
    if not names:
        return None
    preferred = (
        "Заблок. сервисы",
        "PROXY",
        "Proxy",
        "Прокси",
        "GLOBAL",
        "Global",
        "Auto",
        "Авто",
    )
    for candidate in preferred:
        if candidate in names:
            return candidate
    ignored = {"direct", "reject", "pass", "compatible"}
    return next((name for name in names if name.strip().lower() not in ignored), None)


def _yaml_single_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _split_dns_values(value: Any) -> list[str]:
    """Turn a text/list field from the DNS form into clean scalar values."""

    if value is None:
        return []
    if isinstance(value, str):
        raw = re.split(r"[,\r\n]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item or "").strip()
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        result.append(text)
    return result


def _validate_dns_server(value: str, *, allow_system: bool = False) -> bool:
    """Accept a raw Mihomo DNS server scalar without accepting YAML text.

    The portable controls deliberately accept resolver addresses, not complete
    Mihomo routing expressions.  In particular, ``#GROUP`` is appended by the
    assistant after validation: accepting it from the form would let a tunnel
    resolver silently choose ``DIRECT`` (or a different group) despite the
    route selected immediately above it.
    """

    text = str(value or "").strip()
    if not text or len(text) > 255 or any(char in text for char in "\r\n'\"#"):
        return False
    if allow_system and text.lower() == "system":
        return True
    base = text
    if not base:
        return False
    if "://" in base:
        try:
            parsed = urlsplit(base)
            if parsed.scheme.lower() not in DNS_SERVER_SCHEMES or not parsed.netloc:
                return False
            if parsed.username is not None or parsed.password is not None:
                return False
            # Accessing ``port`` performs the range check and also rejects
            # malformed values such as ``host:abc``.
            port = parsed.port
            if port is not None and not (1 <= port <= 65535):
                return False
            if not parsed.hostname or any(ch.isspace() for ch in parsed.hostname):
                return False
        except (TypeError, ValueError):
            return False
        return True
    # Plain IP/host[:port] values are useful for local resolvers and are also
    # accepted by Mihomo as a nameserver policy value.  Parse an optional port
    # instead of accepting arbitrary colons, otherwise a typo such as
    # ``resolver:abc`` would only fail much later in Mihomo's startup log.
    if any(ch.isspace() for ch in base) or "/" in base:
        return False
    host = base
    port: Optional[int] = None
    if base.startswith("["):
        closing = base.find("]")
        if closing <= 1:
            return False
        host = base[1:closing]
        tail = base[closing + 1:]
        if tail:
            if not tail.startswith(":") or not tail[1:].isdigit():
                return False
            port = int(tail[1:])
    elif base.count(":") == 1:
        host, raw_port = base.rsplit(":", 1)
        if not raw_port.isdigit():
            return False
        port = int(raw_port)
    elif base.count(":") > 1:
        # An unbracketed IPv6 literal has multiple colons and no unambiguous
        # port.  Validate it as an address below.
        host = base
    if not host or (port is not None and not (1 <= port <= 65535)):
        return False
    try:
        parsed_ip = ipaddress.ip_address(host)
    except ValueError:
        if not re.match(r"^[A-Za-z0-9._-]+$", host):
            return False
    else:
        # Unspecified/multicast addresses are never useful as an upstream;
        # private and loopback addresses remain valid because they can refer
        # to a resolver on the far side of the selected proxy route.
        if parsed_ip.is_unspecified or parsed_ip.is_multicast:
            return False
    return True


def _dns_server_loops_into_listener(value: str) -> bool:
    """Return whether a policy resolver would call Mihomo's own port 53.

    The managed listener binds ``0.0.0.0:53``.  Sending a local or DIRECT
    policy back to any address owned by this router on the default DNS port
    therefore forms a resolver loop (and eventually exhausts Mihomo's DNS
    workers).  This includes the router's LAN address: it is tempting to put
    ``192.168.1.1`` in the "local DNS" field, but after dns-override that is
    Mihomo itself, not Keenetic's resolver.  DoH/DoT URLs normally use another
    port, so only an explicitly/default DNS-port plain address is rejected
    here; the general scalar validator still owns syntax checking.
    """

    text = str(value or "").strip()
    if not text or text.lower() == "system":
        return False
    base = text.split("#", 1)[0].strip()
    if "://" in base:
        try:
            parsed = urlsplit(base)
            host = parsed.hostname or ""
            port = parsed.port
            # HTTP(S) is not a DNS-port endpoint by default.  For the
            # datagram/stream DNS schemes, omitted port means 53 for the
            # purpose of this safety check.
            if parsed.scheme.lower() in {"udp", "tcp"} and port is None:
                port = 53
            if port != 53:
                return False
        except (TypeError, ValueError):
            return False
    else:
        host = base
        port = None
        if base.startswith("[") and "]" in base:
            host = base[1:base.find("]")]
            tail = base[base.find("]") + 1:]
            if tail.startswith(":") and tail[1:].isdigit():
                port = int(tail[1:])
        elif base.count(":") == 1:
            host, raw_port = base.rsplit(":", 1)
            if raw_port.isdigit():
                port = int(raw_port)
        # A plain Mihomo nameserver without a port means DNS/53.
        if port is not None and port != 53:
            return False
    try:
        return _address_is_ours(ipaddress.ip_address(host))
    except ValueError:
        return host.lower() in {"localhost", "localhost."}


def _address_is_ours(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether ``address`` is assigned to this router.

    Binding a throwaway UDP socket is a portable, dependency-free check on
    Entware and catches both loopback and every LAN/VPN address.  A failed
    probe means the address can belong to another local resolver, so remain
    permissive rather than reject a legitimate split-DNS setup.
    """

    if address.is_loopback:
        return True
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((str(address), 0))
        return True
    except OSError:
        return False
    except Exception:
        return False


def _normalize_dns_domains(value: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in _split_dns_values(value):
        text = item.strip()
        if len(text) > 255 or any(char in text for char in "\r\n'\""):
            raise MihomoDnsError("Список DNS-доменов содержит недопустимое значение.", code="dns_domains_invalid")
        # Mihomo accepts domain:, geosite:, rule-set: and +.domain forms.  A
        # bare domain is made a suffix match so ``lan`` also covers hosts below
        # it, matching the way the Xray assistant treats local zones.  The
        # common ``*.lan`` spelling is accepted as the equivalent ``+.lan``.
        if not text or text.startswith("#"):
            continue
        lower = text.lower()
        known_prefixes = ("domain:", "full:", "keyword:", "regexp:", "geosite:", "rule-set:", "ext:")
        if text.startswith("*."):
            tail = text[2:].strip().lower()
            if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", tail) or tail.endswith((".", "-")):
                raise MihomoDnsError("Список DNS-доменов содержит недопустимое значение.", code="dns_domains_invalid")
            normalized = "+." + tail
        elif text.startswith("."):
            tail = text[1:].strip().lower()
            if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", tail) or tail.endswith((".", "-")):
                raise MihomoDnsError("Список DNS-доменов содержит недопустимое значение.", code="dns_domains_invalid")
            normalized = "+." + tail
        elif text.startswith("+"):
            tail = text[2:].strip().lower() if text.startswith("+.") else ""
            if not tail or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", tail) or tail.endswith((".", "-")):
                raise MihomoDnsError("Список DNS-доменов содержит недопустимое значение.", code="dns_domains_invalid")
            normalized = "+." + tail
        elif lower.startswith(known_prefixes):
            prefix = text.split(":", 1)[0].lower()
            tail = text.split(":", 1)[1].strip()
            if not tail:
                raise MihomoDnsError("Список DNS-доменов содержит пустое правило.", code="dns_domains_invalid")
            if prefix != "regexp" and any(ch.isspace() for ch in tail):
                raise MihomoDnsError("Список DNS-доменов содержит недопустимое значение.", code="dns_domains_invalid")
            normalized = f"{prefix}:{tail.lower() if prefix != 'regexp' else tail}"
        else:
            if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", text) or text.endswith((".", "-")):
                raise MihomoDnsError("Список DNS-доменов содержит недопустимое значение.", code="dns_domains_invalid")
            normalized = f"+.{text.lower()}"
        if normalized in {"+.", "+.*"}:
            raise MihomoDnsError("Список DNS-доменов содержит недопустимое значение.", code="dns_domains_invalid")
        key = normalized.lower()
        if key not in seen:
            seen.add(key)
            result.append(normalized)
    if len(result) > MAX_DNS_DOMAINS:
        raise MihomoDnsError(
            f"Список DNS-доменов слишком длинный (максимум {MAX_DNS_DOMAINS}).",
            code="dns_domains_invalid",
        )
    return result


def _normalize_dns_options(value: Any = None, *, mode: str = "redir-host") -> dict[str, list[str]]:
    """Validate the portable DNS controls shared with the Xray assistant."""

    raw = value if isinstance(value, dict) else {}
    aliases = {
        "tunnel": ("tunnel", "upstreams", "nameservers"),
        "local_resolvers": ("local_resolvers", "local_resolver", "local"),
        "local_domains": ("local_domains", "local_zones"),
        "direct_resolvers": ("direct_resolvers", "direct_resolver", "outside_resolvers", "direct"),
        "direct_domains": ("direct_domains", "outside_domains", "direct_zones"),
    }

    def read(name: str) -> Any:
        for alias in aliases[name]:
            if alias in raw:
                return raw.get(alias)
        return None

    tunnel = _split_dns_values(read("tunnel"))
    if not tunnel:
        # Fake-IP has a larger built-in public resolver profile.  Use the
        # same defaults for the generated YAML and the status payload when
        # the operator did not provide a portable DNS profile explicitly.
        normalized_mode = _normalize_mode(mode) if str(mode or "").strip() else "redir-host"
        defaults = (
            tuple(item[0] for item in DEFAULT_FAKE_IP_ROUTED_NAMESERVERS)
            if normalized_mode == "fake-ip"
            else DEFAULT_DNS_OPTIONS["tunnel"]
        )
        tunnel = list(defaults)
    local_resolvers = _split_dns_values(read("local_resolvers"))
    direct_resolvers = _split_dns_values(read("direct_resolvers"))
    for name, servers, allow_system in (
        ("tunnel", tunnel, False),
        ("local_resolvers", local_resolvers, True),
        ("direct_resolvers", direct_resolvers, True),
    ):
        if len(servers) > MAX_DNS_SERVERS or any(not _validate_dns_server(item, allow_system=allow_system) for item in servers):
            raise MihomoDnsError(
                f"Список DNS-серверов «{name}» имеет неверный формат (максимум {MAX_DNS_SERVERS}).",
                code="dns_servers_invalid",
            )
        if name != "tunnel" and any(_dns_server_loops_into_listener(item) for item in servers):
            raise MihomoDnsError(
                "Локальный DNS не может указывать на loopback-порт 53: это зациклит запросы на Mihomo.",
                code="dns_resolver_loop",
            )
    local_domains = _normalize_dns_domains(read("local_domains"))
    direct_domains = _normalize_dns_domains(read("direct_domains"))
    if bool(local_resolvers) != bool(local_domains):
        raise MihomoDnsError(
            "Для локального DNS укажите и серверы, и доменные зоны.",
            code="dns_policy_incomplete",
        )
    if bool(direct_resolvers) != bool(direct_domains):
        raise MihomoDnsError(
            "Для DNS мимо туннеля укажите и серверы, и доменные зоны.",
            code="dns_policy_incomplete",
        )
    overlap = sorted({item.lower() for item in local_domains} & {item.lower() for item in direct_domains})
    if overlap:
        raise MihomoDnsError(
            "Одна и та же DNS-зона указана и для локального, и для прямого резолвера: "
            + ", ".join(overlap[:8])
            + ". Выберите только один маршрут.",
            code="dns_policy_overlap",
            details=overlap,
        )
    return {
        "tunnel": tunnel,
        "local_resolvers": local_resolvers,
        "local_domains": local_domains,
        "direct_resolvers": direct_resolvers,
        "direct_domains": direct_domains,
    }


def _routed_dns_server(server: str, group: str) -> str:
    """Attach a Mihomo proxy-group fragment to an upstream DNS scalar."""

    value = str(server or "").strip()
    if not value:
        return value
    if "#" in value:
        return value
    return f"{value}#{group}"


def _policy_server(server: str, *, route: str = "") -> str:
    value = str(server or "").strip()
    if route and "#" not in value:
        return f"{value}#{route}"
    return value


def _with_dns_selector(text: str, upstream: str) -> str:
    """Append the optional DNS route switch without replacing user groups."""

    source = str(text or "")
    target = str(upstream or "").strip()
    if not target:
        raise MihomoDnsError("Не выбран основной маршрут DNS.", code="proxy_group_missing")
    names = _proxy_groups(source)
    if DNS_SELECTOR_NAME in names:
        raise MihomoDnsError(
            f"Proxy-группа «{DNS_SELECTOR_NAME}» уже существует; панель не будет её перезаписывать.",
            code="dns_selector_conflict",
        )
    if target not in names:
        raise MihomoDnsError("Выбранная proxy-группа отсутствует в config.yaml.", code="proxy_group_invalid")
    section = _top_level_section(source, "proxy-groups")
    if not section:
        raise MihomoDnsError("В config.yaml отсутствует раздел proxy-groups.", code="proxy_group_missing")
    start, _end, body = section
    rendered = (
        f"  - name: {_yaml_single_quote(DNS_SELECTOR_NAME)}\n"
        "    type: select\n"
        f"    icon: {_yaml_single_quote(DNS_SELECTOR_ICON)}\n"
        "    proxies:\n"
        f"      - {_yaml_single_quote(target)}\n"
        "      - DIRECT\n"
    )
    replacement = body.rstrip("\r\n") + "\n" + rendered
    return source[:start] + replacement + source[start + len(body):]


def _top_level_scalar(text: str, key: str) -> str:
    """Read a simple top-level scalar without parsing/rewriting the YAML."""

    match = re.search(rf"(?im)^{re.escape(key)}[ \t]*:[ \t]*([^#\r\n]+)", str(text or ""))
    return _strip_yaml_scalar(match.group(1)) if match else ""


def _section_scalar(section: Optional[tuple[int, int, str]], key: str) -> str:
    """Read a nested scalar from a top-level mapping section."""

    if not section:
        return ""
    body = section[2]
    match = re.search(rf"^[ \t]+{re.escape(key)}[ \t]*:[ \t]*([^#\r\n]+)", body, re.MULTILINE)
    if match:
        return _strip_yaml_scalar(match.group(1))
    # Also accept the compact form: ``geox-url: { geosite: ... }``.
    first_line = body.splitlines()[0] if body else ""
    compact = re.search(rf"[{{,][ \t]*{re.escape(key)}[ \t]*:[ \t]*([^,}}#\r\n]+)", first_line)
    return _strip_yaml_scalar(compact.group(1)) if compact else ""


def _yaml_bool(value: str) -> Optional[bool]:
    normalized = str(value or "").strip().lower()
    if normalized in {"true", "yes", "on", "1"}:
        return True
    if normalized in {"false", "no", "off", "0"}:
        return False
    return None


def _geodata_runtime_config(config_text: str) -> dict[str, Any]:
    """Describe GeoSite availability without assuming a DAT is installed.

    Mihomo supports two different kinds of private-domain sources:

    * a ``rule-providers`` entry (usually ``geosite-private``) with
      ``behavior: domain``/``classical``; and
    * a GeoSite DAT selected through ``geodata-mode`` + ``geox-url.geosite``,
      referenced from Fake-IP filters as ``geosite:private``.

    These are deliberately kept separate.  An ``ipcidr`` provider such as
    ``private@ip`` is useful for routing but cannot filter DNS names.
    """

    mode_raw = _top_level_scalar(config_text, "geodata-mode")
    mode = _yaml_bool(mode_raw)
    geosite_url = _section_scalar(_top_level_section(config_text, "geox-url"), "geosite")
    domain_provider_names = _domain_rule_provider_names(config_text)
    domain_providers = _domain_rule_provider_status(config_text)
    private_provider = next(
        (name for name in domain_provider_names if "private" in name.lower()),
        "",
    )
    category_ru_provider = next(
        (name for name in domain_provider_names if name.lower() in {"category_ru@domain", "category-ru@domain"}),
        "",
    )
    # An explicit false always wins.  If geodata-mode is omitted, a geosite
    # source is still useful in Mihomo's normal geodata loader; the preflight
    # remains the final authority for the concrete binary/version.
    # ``geodata-mode: true`` and an explicit geox-url are both required before
    # the UI calls ``geosite:private`` available.  A URL without the mode may
    # be ignored by Mihomo, while the mode without a URL may refer to a missing
    # local geosite.dat.  Keep the warning actionable in both cases.
    geodata_enabled = mode is True and bool(geosite_url)
    geosite_configured = bool(geosite_url)
    if private_provider:
        private_filter = f"rule-set:{private_provider}"
        private_source = "rule-provider"
    elif geodata_enabled:
        private_filter = "geosite:private"
        private_source = "geodata"
    else:
        private_filter = ""
        private_source = ""

    if private_provider:
        notice = (
            f"Найден доменный rule-provider «{private_provider}». Для Fake-IP можно "
            f"использовать фильтр {private_filter}; provider с behavior: ipcidr для этого не подходит."
        )
        if category_ru_provider:
            notice += f" Также доступен {category_ru_provider} для российских доменов."
    elif category_ru_provider:
        notice = (
            f"Найден доменный rule-provider «{category_ru_provider}», но provider private не найден. "
            "Для локальных зон добавьте geosite_private@domain или используйте только category-ru."
        )
    elif geodata_enabled:
        source = geosite_url
        notice = (
            f"GeoSite настроен ({source}). Для Fake-IP можно использовать geosite:private, "
            "если выбранная база содержит тег private; это не проверяется до запуска Mihomo."
        )
    elif mode is True and not geosite_url:
        notice = (
            "geodata-mode включён, но источник GeoSite не указан. "
            "Добавьте geox-url.geosite, например URL V2Fly из подсказки ниже, "
            "и перезапустите Mihomo."
        )
    elif geosite_url and mode is not True:
        notice = (
            "Источник GeoSite указан, но geodata-mode не включён явно. Добавьте "
            "geodata-mode: true и перезапустите Mihomo, иначе geosite:private "
            "может быть недоступен."
        )
    elif geosite_configured and mode is False:
        notice = (
            "В config.yaml указана GeoSite-база, но geodata-mode отключён. "
            "Включите geodata-mode: true или используйте доменный rule-provider."
        )
    else:
        notice = (
            "GeoSite или доменный provider private не настроен — фильтр geosite:private "
            "работать не будет. Для V2Fly добавьте в config.yaml geodata-mode: true и "
            "geox-url.geosite: https://github.com/v2fly/domain-list-community/releases/latest/download/dlc.dat."
        )

    return {
        "mode": mode,
        "enabled": geodata_enabled,
        "geosite_url": geosite_url or None,
        "geosite_configured": geosite_configured,
        "private_provider": private_provider or None,
        "category_ru_provider": category_ru_provider or None,
        "private_filter": private_filter or None,
        "private_source": private_source or None,
        "private_available": bool(private_filter),
        "domain_providers": domain_providers,
        # Alias kept in the status payload for callers that group all
        # GeoSite-free sources under ``rule_providers``.
        "rule_providers": domain_providers,
        "notice": notice,
    }


def _domain_rule_provider_names(config_text: str) -> list[str]:
    """Return configured domain/classical rule-provider names.

    A ``rule-set:...`` fake-IP filter can only refer to a provider that is
    actually declared in this config.  In particular, ``private@ip`` is not
    a domain provider and must not be used for DNS name filtering.
    """

    section = _top_level_section(config_text, "rule-providers")
    if not section:
        return []
    body = section[2]
    entries: list[tuple[str, list[str]]] = []
    current_name = ""
    current: list[str] = []
    for line in body.splitlines()[1:]:
        match = re.match(r"^  ([^\s:#][^:]*):(?:\s*(.*))?$", line)
        if match:
            if current_name:
                entries.append((current_name.strip(), current))
            current_name = _strip_yaml_scalar(match.group(1))
            current = [str(match.group(2) or "")]
        elif current_name:
            current.append(line)
    if current_name:
        entries.append((current_name, current))
    names: list[str] = []
    for name, lines in entries:
        joined = "\n".join(lines).lower()
        # The stock templates use ``name@domain: { <<: *domain, ... }``.  In
        # that compact form the behavior lives in the YAML anchor, outside
        # this entry, so the key suffix is the reliable signal.  For ordinary
        # expanded entries retain the behavior check as well.
        if re.search(r"(?:^|[\s,{])behavior\s*:\s*ipcidr\b", joined):
            continue
        if name.lower().endswith("@domain") or re.search(r"(?:^|[\s,{])behavior\s*:\s*(?:domain|classical)\b", joined):
            names.append(name)
    return names


def _rule_provider_entry_names(config_text: str) -> list[str]:
    """Return every top-level provider key, including compact YAML entries."""

    section = _top_level_section(config_text, "rule-providers")
    if not section:
        return []
    names: list[str] = []
    # Provider keys are indented exactly one level below rule-providers.  This
    # deliberately does not parse nested fields, so arbitrary user YAML is
    # preserved byte-for-byte by the assistant.
    for line in section[2].splitlines()[1:]:
        match = re.match(r"^  ([^\s:#][^:]*):", line)
        if match:
            name = _strip_yaml_scalar(match.group(1))
            if name and name not in names:
                names.append(name)
    return names


def _normalize_domain_rule_providers(value: Any) -> list[str]:
    """Normalize the UI's provider selection to known, safe provider IDs."""

    if value is True or value is None:
        raw: list[Any] = [name for name in DEFAULT_DOMAIN_RULE_PROVIDERS if name != MOBILE_BS_PROVIDER]
    elif value is False:
        raw = []
    elif isinstance(value, str):
        raw = [item.strip() for item in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    elif isinstance(value, dict):
        raw = [key for key, enabled in value.items() if enabled]
    else:
        raw = []

    aliases = {
        "category-ru": "category_ru@domain",
        "category_ru": "category_ru@domain",
        "private": "geosite_private@domain",
        "geosite-private": "geosite_private@domain",
        "geosite_private": "geosite_private@domain",
        "category_ai": "category-ai@domain",
        "category-ai": "category-ai@domain",
        "github": "github@domain",
    }
    known = {name.lower(): name for name in DEFAULT_DOMAIN_RULE_PROVIDERS}
    selected: list[str] = []
    for item in raw:
        key = str(item or "").strip()
        canonical = known.get(key.lower()) or aliases.get(key.lower())
        if canonical and canonical not in selected:
            selected.append(canonical)
    # Keep output stable for snapshots and generated YAML.  The category list
    # precedes private, matching the recommended fake-ip-filter order.
    return [name for name in DEFAULT_DOMAIN_RULE_PROVIDERS if name in selected]


def _domain_rule_provider_status(config_text: str) -> dict[str, dict[str, Any]]:
    domain_names = {name.lower(): name for name in _domain_rule_provider_names(config_text)}
    status = {}
    for name, url in DEFAULT_DOMAIN_RULE_PROVIDERS.items():
        candidates = (name, *DOMAIN_RULE_PROVIDER_ALIASES.get(name, ()))
        actual = next((domain_names[key] for key in candidates if key in domain_names), None)
        status[name] = {
            "configured": actual is not None,
            "filter": f"rule-set:{actual or name}",
            "url": url,
        }
    return status


def _dns_upstream_items(config_text: str) -> list[dict[str, Any]]:
    """Describe direct ``dns.nameserver`` entries without contacting them.

    The protected DNS assistant deliberately sends public resolvers through
    Mihomo.  A Python-side socket probe would bypass that route and give a
    misleading result, so this helper only exposes the configured route and
    transport.  The read-only diagnostic endpoint adds the local listener
    probe separately.
    """

    dns = _yaml_section(config_text, "dns")
    values = dns.get("nameserver") if isinstance(dns, dict) else None
    items: list[dict[str, Any]] = []
    for item in values if isinstance(values, list) else []:
        value = str(item or "").strip()
        if not value or value in {"[]", "{}"}:
            continue
        base, _, fragment = value.partition("#")
        route_name = fragment.split("&", 1)[0].strip()
        # A fragment consisting only of parameters does not select a proxy.
        if "=" in route_name:
            route_name = ""
        route = (
            "direct" if route_name.upper() == "DIRECT"
            else "rules" if route_name == "RULES" or (not route_name and dns.get("respect-rules") is True)
            else "proxy" if route_name
            else "direct"
        )
        try:
            parsed = urlsplit(base)
        except ValueError:
            continue
        scheme = parsed.scheme.lower() if parsed.scheme else "plain"
        address = parsed.hostname or base.split("/", 1)[0]
        # Keep fragments useful to operators without exposing arbitrary long
        # YAML values in the panel.
        items.append({
            "server": value[:512],
            "address": str(address)[:256],
            "scheme": scheme,
            "route": route,
            "route_name": route_name[:128] or None,
            "state": "configured",
        })
    return items[:MAX_DNS_SERVERS]


def _dns_provider_freshness(config_text: str, config_file: str = "") -> dict[str, Any]:
    """Return informational provider freshness without triggering downloads.

    Mihomo may keep provider files in its own cache when no explicit ``path``
    is present.  In that case age is intentionally reported as ``unknown``;
    silently treating an absent mtime as fresh would hide stale lists.
    """

    section = _top_level_section(config_text, "rule-providers")
    providers: list[dict[str, Any]] = []
    if section:
        current_name = ""
        current: list[str] = []
        for line in section[2].splitlines()[1:]:
            match = re.match(r"^  ([^\s:#][^:]*):(?:\s*(.*))?$", line)
            if match:
                if current_name:
                    providers.append({"name": current_name, "lines": current})
                current_name = match.group(1).strip()
                current = [str(match.group(2) or "")]
            elif current_name:
                current.append(line)
        if current_name:
            providers.append({"name": current_name, "lines": current})

    items: list[dict[str, Any]] = []
    for entry in providers[:32]:
        joined = "\n".join(entry["lines"])
        interval_match = re.search(r"(?m)^\s+interval\s*:\s*(\d+)", joined)
        path_match = re.search(r"(?m)^\s+path\s*:\s*['\"]?([^\s'\"]+)", joined)
        interval = int(interval_match.group(1)) if interval_match else None
        path_value = path_match.group(1) if path_match else ""
        resolved = ""
        age_seconds = None
        if path_value:
            candidate = Path(path_value)
            if not candidate.is_absolute() and config_file:
                candidate = Path(config_file).parent / candidate
            resolved = str(candidate)
            try:
                age_seconds = max(0, int(time.time() - candidate.stat().st_mtime))
            except OSError:
                age_seconds = None
        items.append({
            "name": str(entry["name"])[:128],
            "interval_s": interval,
            "path": resolved or None,
            "age_s": age_seconds,
            "state": "fresh" if age_seconds is not None and interval and age_seconds <= interval else "unknown",
        })
    return {
        "state": "fresh" if items and all(item["state"] == "fresh" for item in items) else "unknown",
        "configured": len(items),
        "items": items,
        "reason": "Mihomo не сообщает панели путь к кэшу rule-provider." if any(item["age_s"] is None for item in items) else None,
    }


def diagnose_dns_runtime(
    config_text: str | None = None,
    *,
    config_file: str = "",
    ui_state_dir: str = "",
    firmware_policy: Optional[dict[str, Any]] = None,
    dns_override: Optional[bool] = None,
    active_core: str = "",
    status: Optional[dict[str, Any]] = None,
    probe: bool = False,
) -> dict[str, Any]:
    """Build a read-only protected-DNS hardening report.

    The report never changes Keenetic or Mihomo state.  ``bypass`` concerns
    paths that can avoid the port-53 listener; ``upstreams`` is deliberately a
    configuration matrix, while ``listener_probe`` is the only live probe and
    tests the route actually used by LAN clients.
    """

    if config_text is None:
        config_text = _read_text(config_file, "") or ""
    supplied_status = status if isinstance(status, dict) else {}
    policy = firmware_policy if isinstance(firmware_policy, dict) else supplied_status.get("keenetic_dns_policy")
    runtime = _dns_runtime_config(str(config_text or ""))
    if dns_override is None:
        dns_override = supplied_status.get("dns_override")
    if active_core == "":
        active_core = str(supplied_status.get("active_core") or "")

    reasons: list[str] = []
    bypass_checks: dict[str, str] = {
        "provider_dns": "unknown",
        "ipv6_provider_dns": "unknown",
        "transit_dns": "unknown",
        "dhcp_direct_dns": "unknown",
    }
    risks = False
    if isinstance(policy, dict):
        provider_ignored = policy.get("provider_ignored")
        bypass_checks["provider_dns"] = "safe" if provider_ignored is True else ("risk" if provider_ignored is False else "unknown")
        if provider_ignored is False:
            risks = True
            reasons.append("DNS провайдера на WAN-интерфейсе не игнорируется")
        interfaces = [item for item in policy.get("provider_interfaces") or [] if isinstance(item, dict)]
        if interfaces:
            ipv6_safe = all(item.get("ipv6_ignored") is True for item in interfaces)
            ipv6_risk = any(item.get("ipv6_ignored") is False for item in interfaces)
            bypass_checks["ipv6_provider_dns"] = "risk" if ipv6_risk else ("safe" if ipv6_safe else "unknown")
            if ipv6_risk:
                risks = True
                reasons.append("IPv6 DNS провайдера на WAN-интерфейсе не игнорируется")
        transit = policy.get("transit_intercept")
        bypass_checks["transit_dns"] = "risk" if transit is True else ("safe" if transit is False else "unknown")
        if transit is True:
            risks = True
            reasons.append("Keenetic перехватывает транзитные DNS-запросы")
    inactive = dns_override is False and not runtime.get("listener_configured")
    if inactive:
        # No listener and no firmware override is the normal pre-activation
        # state, not a failed check of an enabled protection.
        router_state = "inactive"
    elif risks:
        router_state = "warning"
    else:
        missing = []
        if not runtime.get("listener_configured"):
            missing.append("DNS-слушатель Mihomo на порту 53 не включён")
        if dns_override is not True:
            missing.append(
                "DNS override Keenetic выключен" if dns_override is False
                else "Не удалось прочитать DNS override Keenetic"
            )
        if active_core not in {"", "mihomo"}:
            missing.append("Активное ядро — не Mihomo")
        for key, message in (
            ("provider_dns", "Не удалось определить настройки DNS провайдера"),
            ("ipv6_provider_dns", "Не удалось определить настройки IPv6 DNS провайдера"),
            ("transit_dns", "Не удалось определить настройку транзита DNS"),
        ):
            if bypass_checks[key] == "unknown":
                missing.append(message)
        router_state = "unknown" if missing else "safe"
        reasons.extend(missing)

    # DHCP/client-side DoH is intentionally outside the router's observable
    # state. Keep this separate so a healthy router path is not presented as
    # a router failure merely because individual clients are opaque.
    client_state = "unknown"
    client_reason = "DNS, DoH и DoT, заданные внутри клиентов, панель не видит"
    bypass_state = router_state if router_state in {"warning", "inactive"} else (
        "safe" if router_state == "safe" and bypass_checks["dhcp_direct_dns"] == "safe" else "unknown"
    )

    upstream_items = _dns_upstream_items(str(config_text or ""))
    result: dict[str, Any] = {
        "schema_version": 1,
        "bypass": {
            "state": bypass_state,
            "router_state": router_state,
            "client_state": client_state,
            "client_reason": client_reason,
            "checks": bypass_checks,
            "provider_dns": bypass_checks["provider_dns"],
            "ipv6_provider_dns": bypass_checks["ipv6_provider_dns"],
            "reasons": reasons,
        },
        "upstreams": {
            "configured": len(upstream_items),
            "items": upstream_items,
            "state": "configured" if upstream_items else "empty",
        },
        "provider_freshness": _dns_provider_freshness(str(config_text or ""), config_file),
        "prefer_h3": bool(runtime.get("prefer_h3")),
        "listener": {
            "configured": bool(runtime.get("listener_configured")),
            "listen": runtime.get("listen") or None,
            "mode": runtime.get("mode") or None,
        },
    }
    if probe and runtime.get("listener_configured"):
        result["listener_probe"] = _dns_probe(timeout=4.0)
    return result


def _render_domain_rule_provider(name: str, url: str, *, use_anchor: bool) -> str:
    provider_format = "yaml" if name == MOBILE_BS_PROVIDER else "mrs"
    if use_anchor:
        if name == MOBILE_BS_PROVIDER:
            return f"  {name}: {{ <<: *domain, format: yaml, url: {url} }}"
        return f"  {name}: {{ <<: *domain, url: {url} }}"
    return (
        f"  {name}:\n"
        "    type: http\n"
        "    behavior: domain\n"
        f"    format: {provider_format}\n"
        "    interval: 86400\n"
        f"    url: {url}"
    )


def _with_domain_rule_provider_defaults(text: str, providers: Any = None) -> str:
    """Add selected GeoSite-free MRS providers without replacing user entries."""

    selected = _normalize_domain_rule_providers(providers)
    if not selected:
        return str(text or "")
    source = str(text or "")
    existing = {name.lower() for name in _rule_provider_entry_names(source)}
    missing = [
        name for name in selected
        if name not in existing and not existing.intersection(DOMAIN_RULE_PROVIDER_ALIASES.get(name, ()))
    ]
    if not missing:
        return source
    use_anchor = bool(re.search(r"(?m)&domain\b", source))
    rendered = "\n".join(_render_domain_rule_provider(name, DEFAULT_DOMAIN_RULE_PROVIDERS[name], use_anchor=use_anchor) for name in missing)
    section = _top_level_section(source, "rule-providers")
    if section:
        start, _end, body = section
        body_without_trailing = body.rstrip("\r\n")
        insertion = "\n" + rendered + "\n"
        return source[:start] + body_without_trailing + insertion + source[start + len(body):]

    # Put a newly created provider map alongside the other top-level runtime
    # sections.  This keeps the generated config readable and leaves scalar
    # settings at the top untouched.
    insertion_at = len(source)
    for match in _TOP_LEVEL_KEY_RE.finditer(source):
        if match.group("key") in _DNS_INSERT_BEFORE_SECTIONS:
            insertion_at = match.start()
            break
    before = source[:insertion_at].rstrip("\r\n")
    after = source[insertion_at:].lstrip("\r\n")
    block = "rule-providers:\n" + rendered
    return f"{before}\n\n{block}\n\n{after}" if after else f"{before}\n\n{block}\n"


def _fake_ip_default_filters(config_text: str = "") -> list[str]:
    """Build safe defaults, adding private-domain source only when available."""

    geodata = _geodata_runtime_config(config_text)
    providers = _domain_rule_provider_status(config_text)
    provider_filters = [
        details["filter"]
        for details in providers.values()
        if details["configured"]
    ]
    if geodata["private_source"] == "geodata" and geodata["private_filter"]:
        filters = [str(geodata["private_filter"])]
        filters.append("geosite:category-ru")
        # GeoSite is the source for broad domain categories. GitHub remains a
        # deliberately small MRS exception so releases receive real IPs.
        github = providers.get("github@domain") or {}
        if github.get("configured") and github.get("filter"):
            filters.append(str(github["filter"]))
        return filters + list(DEFAULT_FAKE_IP_EXTRA_FILTERS)
    if provider_filters:
        # The MRS profile keeps local/private names real and also preserves
        # the user's TorrServer hostname outside the downloaded lists.
        if not providers["geosite_private@domain"]["configured"]:
            provider_filters.extend(DEFAULT_FAKE_IP_FILTERS)
        return provider_filters + list(DEFAULT_FAKE_IP_EXTRA_FILTERS)
    if geodata["private_filter"]:
        return [str(geodata["private_filter"])] + list(DEFAULT_FAKE_IP_EXTRA_FILTERS)
    return list(DEFAULT_FAKE_IP_FILTERS)


def _normalize_fake_ip_options(fake_ip: Any = None, *, config_text: str = "") -> dict[str, Any]:
    """Validate the user-controlled Fake-IP options before rendering YAML."""

    raw = fake_ip if isinstance(fake_ip, dict) else {}
    value = str(raw.get("range") or DEFAULT_FAKE_IP_RANGE).strip()
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise MihomoDnsError("Некорректный диапазон Fake-IP.", code="fake_ip_range_invalid") from exc
    if network.version != 4 or network.prefixlen > 24 or network.prefixlen < 8:
        raise MihomoDnsError("Диапазон Fake-IP должен быть IPv4-сетью от /8 до /24.", code="fake_ip_range_invalid")
    # Never allow the synthetic range to overlap common LAN/VPN/reserved
    # networks.  Deployments can add their own networks through an env var.
    reserved = ["10.0.0.0/8", "127.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"]
    reserved.extend(str(item).strip() for item in str(os.environ.get("XKEEN_FAKE_IP_RESERVED_NETWORKS") or "").split(",") if str(item).strip())
    reserved.extend(_connected_dns_networks(network))
    for item in reserved:
        try:
            if network.overlaps(ipaddress.ip_network(item, strict=False)):
                raise MihomoDnsError("Диапазон Fake-IP пересекается с локальной сетью.", code="fake_ip_range_overlap", details=item)
        except ValueError:
            continue
    if value6 := raw.get("range6"):
        try:
            network6 = ipaddress.IPv6Network(value6, strict=False)
        except ValueError as exc:
            raise MihomoDnsError("Некорректный IPv6-диапазон Fake-IP.", code="fake_ip_range_invalid") from exc
        for item in ["::1/128", "fe80::/10", "ff00::/8", *_connected_dns_networks(network6)]:
            if network6.overlaps(ipaddress.ip_network(item)):
                raise MihomoDnsError("IPv6-диапазон Fake-IP пересекается с локальной сетью.",
                                     code="fake_ip_range_overlap", details=item)
    filter_mode = str(raw.get("filter_mode") or DEFAULT_FAKE_IP_FILTER_MODE).strip().lower()
    if filter_mode not in FAKE_IP_FILTER_MODES:
        raise MihomoDnsError("Неизвестный режим фильтра Fake-IP.", code="fake_ip_filter_mode_invalid")
    filters = raw.get("filters") if "filters" in raw else _fake_ip_default_filters(config_text)
    if isinstance(filters, str):
        filters = [line.strip() for line in filters.splitlines() if line.strip()]
    if not isinstance(filters, (list, tuple)):
        raise MihomoDnsError("Список фильтров Fake-IP имеет неверный формат.", code="fake_ip_filters_invalid")
    clean_filters = []
    for item in filters:
        text = str(item or "").strip()
        if text and len(text) <= 255 and "\n" not in text and "\r" not in text:
            clean_filters.append(text)
    if config_text and any(item.startswith("rule-set:") for item in clean_filters):
        # The UI and older saved settings may use a different spelling from
        # the provider declared in YAML. Preserve explicit existing targets.
        existing = {f"rule-set:{name}" for name in _domain_rule_provider_names(config_text)}
        replacements = {
            f"rule-set:{name}": details["filter"]
            for canonical, details in _domain_rule_provider_status(config_text).items()
            if details["configured"]
            for name in (canonical, *DOMAIN_RULE_PROVIDER_ALIASES.get(canonical, ()))
        }
        clean_filters = list(dict.fromkeys(
            item if item in existing else replacements.get(item.lower(), item)
            for item in clean_filters
        ))
    if not clean_filters:
        raise MihomoDnsError("Для Fake-IP укажите хотя бы один фильтр.", code="fake_ip_filters_invalid")
    if filter_mode == "rule":
        invalid = [item for item in clean_filters if not re.search(r",(?:fake-ip|real-ip)\s*$", item, re.IGNORECASE)]
        if invalid:
            raise MihomoDnsError(
                "В режиме rule фильтры должны быть правилами с действием fake-ip или real-ip.",
                code="fake_ip_rules_invalid",
                details=invalid[:8],
            )
    return {"range": value, "filter_mode": filter_mode, "filters": clean_filters, "network": network}


def _connected_dns_networks(fake_network):
    for binary in IP_BINARIES:
        try:
            result = subprocess.run([binary, "-o", f"-{fake_network.version}", "route", "show", "table", "all"],
                                    capture_output=True, text=True, timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode:
            continue
        networks = []
        for line in result.stdout.splitlines():
            fields = line.split()
            if not fields or "/" not in fields[0] or "dev" not in fields:
                continue
            device_at = fields.index("dev") + 1
            if device_at == len(fields):
                continue
            device = fields[device_at]
            if device in {"lo", "Mihomo", "utun"} or device.lower().startswith(("mihomo", "xkeen")):
                continue
            try:
                network = ipaddress.ip_network(fields[0], strict=False)
            except ValueError:
                continue
            if network.prefixlen and fake_network.overlaps(network):
                networks.append(str(network))
        return networks
    return []


def _normalize_mode(mode: Any = None) -> str:
    value = str(mode or "redir-host").strip().lower()
    if value not in DNS_MODES:
        raise MihomoDnsError("Неизвестный режим DNS Mihomo.", code="dns_mode_invalid")
    return value


def _transparent_ports(text: str) -> tuple[int, int]:
    """Return the configured TProxy and Redirect listeners, if any."""

    source = str(text or "")
    tproxy = re.search(r"(?im)^tproxy-port\s*:\s*([1-9]\d*)\s*$", source)
    redirect = re.search(r"(?im)^redir-port\s*:\s*([1-9]\d*)\s*$", source)
    return (int(tproxy.group(1)) if tproxy else 0, int(redirect.group(1)) if redirect else 0)


def _fake_ip_route_configured(text: str) -> bool:
    """Whether YAML contains a possible transparent entry point."""

    tun = _top_level_section(text, "tun")
    if tun and re.search(r"(?im)^\s+enable\s*:\s*(?:true|yes|on|1)\b", tun[2]):
        return True
    return bool(_transparent_ports(text)[0])


def _iptables_table_rules(table: str) -> tuple[str, str]:
    """Read one live IPv4 firewall table without changing it."""

    last_error = ""
    for binary in IPTABLES_BINARIES:
        try:
            proc = subprocess.run(
                # Keenetic currently ships iptables 1.4.21.  It supports
                # ``-w`` but not the optional seconds argument added later,
                # so ``-w 2`` is parsed as a stray rule argument.  The Python
                # timeout still bounds an indefinitely held xtables lock.
                [binary, "-w", "-t", table, "-S"],
                capture_output=True,
                text=True,
                timeout=4,
            )
        except FileNotFoundError:
            last_error = "iptables не найден"
            continue
        except Exception as exc:  # noqa: BLE001 - status reports the failure
            last_error = str(exc)
            continue
        if proc.returncode == 0:
            return proc.stdout or "", ""
        detail = (proc.stderr or proc.stdout or "").strip()
        last_error = detail[-300:] if detail else f"iptables вернул код {proc.returncode}"
    return "", last_error or "не удалось прочитать iptables"


def _iptables_nat(args: list[str]) -> tuple[int, str, str]:
    """Run one IPv4 nat-table command with the Keenetic-compatible lock wait."""

    last_error = "iptables не найден"
    for binary in IPTABLES_BINARIES:
        try:
            proc = subprocess.run(
                [binary, "-w", "-t", "nat", *args],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except FileNotFoundError:
            continue
        except Exception as exc:  # noqa: BLE001 - reported to the caller
            last_error = str(exc)
            continue
        return proc.returncode, proc.stdout or "", (proc.stderr or "").strip()
    return 127, "", last_error


def _iptables_nat_must(args: list[str]) -> None:
    rc, output, error = _iptables_nat(args)
    if rc != 0:
        detail = error or output or f"iptables вернул код {rc}"
        raise MihomoDnsError(
            f"Не удалось настроить DNS-перехват Mihomo: {detail}",
            code="mihomo_dns_capture_failed",
            details={"command": args, "error": detail},
        )


def _router_lan_addresses() -> list[str]:
    """Return IPv4 addresses on Keenetic LAN bridges (never WAN addresses)."""

    last_error = "ip не найден"
    for binary in IP_BINARIES:
        try:
            proc = subprocess.run(
                [binary, "-4", "-o", "addr", "show", "scope", "global"],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except FileNotFoundError:
            continue
        except Exception as exc:  # noqa: BLE001 - reported by the caller
            last_error = str(exc)
            continue
        if proc.returncode != 0:
            last_error = (proc.stderr or "").strip() or f"ip вернул код {proc.returncode}"
            continue
        found: list[str] = []
        for raw in (proc.stdout or "").splitlines():
            match = re.match(r"^\s*\d+:\s*(\S+)\s+inet\s+([0-9.]+)/", raw)
            if not match:
                continue
            interface, address = match.groups()
            # Keenetic exposes home/guest segments as Linux bridges (br0,
            # br1, ...).  qmi_br*, ezcfg* and physical WAN interfaces must not
            # be caught: only clients arriving from a LAN bridge should be
            # returned to Mihomo.
            if not interface.lower().startswith("br") or address.startswith("127."):
                continue
            if address not in found:
                found.append(address)
        return found
    return []


def _nat_chain_rules(text: str, chain: str) -> list[list[str]]:
    """Parse ``iptables -S`` output for one chain, preserving rule order."""

    found: list[list[str]] = []
    for raw in str(text or "").splitlines():
        try:
            tokens = shlex.split(raw, comments=False, posix=True)
        except ValueError:
            continue
        if len(tokens) >= 3 and tokens[0] in {"-A", "--append"} and tokens[1] == chain:
            found.append(tokens[2:])
    return found


def _nat_chain_jumps(text: str, chain: str) -> list[int]:
    """Return zero-based positions of jumps to ``chain`` in a nat chain."""

    positions: list[int] = []
    index = 0
    for raw in str(text or "").splitlines():
        try:
            tokens = shlex.split(raw, comments=False, posix=True)
        except ValueError:
            continue
        if len(tokens) < 3 or tokens[0] not in {"-A", "--append"}:
            continue
        if tokens[1] != "PREROUTING":
            continue
        if "-j" in tokens:
            jump_index = tokens.index("-j")
            if jump_index + 1 < len(tokens) and tokens[jump_index + 1] == chain:
                positions.append(index)
        index += 1
    return positions


def _mihomo_dns_capture_rules(addresses: list[str]) -> list[list[str]]:
    """Rules that return LAN DNS requests to Mihomo's local port 53."""

    rules: list[list[str]] = []
    for address in addresses:
        for protocol in ("udp", "tcp"):
            rules.append([
                "-d", f"{address}/32",
                "-i", "br+",
                "-p", protocol,
                "-m", protocol,
                "--dport", "53",
                "-j", "REDIRECT",
                "--to-ports", "53",
            ])
    return rules


def _ensure_mihomo_dns_capture() -> dict[str, Any]:
    """Put the panel-owned DNS return chain before Keenetic's policy chain."""

    addresses = _router_lan_addresses()
    if not addresses:
        # Development installs and older non-Keenetic targets may not ship
        # ``ip``.  The ordinary port-53 path still works there; leave the
        # policy-capture part explicitly unconfigured instead of turning an
        # otherwise valid Mihomo activation into a false rollback.  On a real
        # Keenetic, however, missing LAN addresses mean the policy clients
        # cannot be protected safely and activation must fail closed.
        if _resolve_ndmc():
            raise MihomoDnsError(
                "Не удалось определить IPv4-адреса LAN для DNS Mihomo.",
                code="mihomo_dns_capture_unavailable",
            )
        return {
            "ok": False,
            "changed": False,
            "chain": MIHOMO_DNS_CAPTURE_CHAIN,
            "addresses": [],
            "error": "LAN-адреса не определены",
        }
    desired = _mihomo_dns_capture_rules(addresses)
    changed = False

    rc, chain_text, error = _iptables_nat(["-S", MIHOMO_DNS_CAPTURE_CHAIN])
    if rc != 0:
        if not ("No chain" in error or "does not exist" in error):
            raise MihomoDnsError(
                "Не удалось прочитать цепочку DNS Mihomo.",
                code="mihomo_dns_capture_failed",
                details=error,
            )
        _iptables_nat_must(["-N", MIHOMO_DNS_CAPTURE_CHAIN])
        chain_text = ""
        changed = True

    if _nat_chain_rules(chain_text, MIHOMO_DNS_CAPTURE_CHAIN) != desired:
        if _nat_chain_rules(chain_text, MIHOMO_DNS_CAPTURE_CHAIN):
            _iptables_nat_must(["-F", MIHOMO_DNS_CAPTURE_CHAIN])
        for rule in desired:
            _iptables_nat_must(["-A", MIHOMO_DNS_CAPTURE_CHAIN, *rule])
        changed = True

    rc, parent_text, error = _iptables_nat(["-S", "PREROUTING"])
    if rc != 0:
        raise MihomoDnsError(
            "Не удалось прочитать PREROUTING для DNS Mihomo.",
            code="mihomo_dns_capture_failed",
            details=error,
        )
    positions = _nat_chain_jumps(parent_text, MIHOMO_DNS_CAPTURE_CHAIN)
    if positions != [0]:
        for _ in positions:
            _iptables_nat_must(["-D", "PREROUTING", "-j", MIHOMO_DNS_CAPTURE_CHAIN])
        _iptables_nat_must(["-I", "PREROUTING", "1", "-j", MIHOMO_DNS_CAPTURE_CHAIN])
        changed = True

    _MIHOMO_DNS_CAPTURE_STATE["at"] = time.monotonic()
    return {
        "ok": True,
        "changed": changed,
        "chain": MIHOMO_DNS_CAPTURE_CHAIN,
        "addresses": addresses,
    }


def _remove_mihomo_dns_capture() -> bool:
    """Remove only the panel-owned chain and leave Keenetic chains intact."""

    changed = False
    rc, parent_text, error = _iptables_nat(["-S", "PREROUTING"])
    if rc != 0:
        # The file-only assistant is also exercised on desktop/CI installs
        # where neither Keenetic's ``ndmc`` nor a usable netfilter namespace
        # exists.  There is no panel-owned chain to remove there; do not turn
        # an otherwise successful config restore into a false rollback.  A
        # real Keenetic still has ndmc, so command errors remain fatal and are
        # surfaced to the operator.
        if not _resolve_ndmc():
            _MIHOMO_DNS_CAPTURE_STATE.update({"active": False, "at": 0.0})
            return False
        if error and error != "iptables не найден" and "No chain" not in error and "does not exist" not in error:
            raise MihomoDnsError(
                "Не удалось прочитать PREROUTING для DNS Mihomo.",
                code="mihomo_dns_capture_failed",
                details=error,
            )
        parent_text = ""
    for _ in _nat_chain_jumps(parent_text, MIHOMO_DNS_CAPTURE_CHAIN):
        _iptables_nat_must(["-D", "PREROUTING", "-j", MIHOMO_DNS_CAPTURE_CHAIN])
        changed = True

    rc, _chain_text, error = _iptables_nat(["-S", MIHOMO_DNS_CAPTURE_CHAIN])
    if rc == 0:
        _iptables_nat_must(["-F", MIHOMO_DNS_CAPTURE_CHAIN])
        _iptables_nat_must(["-X", MIHOMO_DNS_CAPTURE_CHAIN])
        changed = True
    elif not _resolve_ndmc():
        _MIHOMO_DNS_CAPTURE_STATE.update({"active": False, "at": 0.0})
        return changed
    elif error and error != "iptables не найден" and "No chain" not in error and "does not exist" not in error:
        raise MihomoDnsError(
            "Не удалось прочитать цепочку DNS Mihomo.",
            code="mihomo_dns_capture_failed",
            details=error,
        )
    _MIHOMO_DNS_CAPTURE_STATE.update({"active": False, "at": 0.0})
    return changed


def _remove_mihomo_dns_capture_best_effort(steps: list[str]) -> None:
    try:
        if _remove_mihomo_dns_capture():
            steps.append("dns_capture_removed")
    except Exception as exc:  # noqa: BLE001 - DNS recovery remains primary
        steps.append(f"dns_capture_remove_failed:{exc}")


def _iptables_rules(text: str) -> dict[str, list[list[str]]]:
    """Parse ``iptables -S`` into ordered rules grouped by chain."""

    result: dict[str, list[list[str]]] = {}
    for raw in str(text or "").splitlines():
        try:
            tokens = shlex.split(raw, comments=False, posix=True)
        except ValueError:
            continue
        if len(tokens) < 3 or tokens[0] not in {"-A", "--append"}:
            continue
        result.setdefault(tokens[1], []).append(tokens[2:])
    return result


def _rule_value(tokens: list[str], *names: str) -> str:
    for index, token in enumerate(tokens[:-1]):
        if token in names:
            return tokens[index + 1]
    return ""


def _rule_protocol_matches(tokens: list[str], protocol: str) -> bool:
    value = _rule_value(tokens, "-p", "--protocol").lower()
    if not value or value == "all":
        return True
    index = next((i for i, token in enumerate(tokens) if token in {"-p", "--protocol"}), -1)
    inverted = index > 0 and tokens[index - 1] == "!"
    return (value != protocol) if inverted else (value == protocol)


def _rule_covers_network(tokens: list[str], network: ipaddress.IPv4Network) -> bool:
    """Whether a destination selector matches every address in ``network``."""

    index = next((i for i, token in enumerate(tokens[:-1]) if token in {"-d", "--destination"}), -1)
    if index < 0:
        return True
    try:
        destination = ipaddress.ip_network(tokens[index + 1], strict=False)
    except ValueError:
        return False
    if destination.version != 4:
        return False
    inverted = index > 0 and tokens[index - 1] == "!"
    return not network.overlaps(destination) if inverted else network.subnet_of(destination)


def _network_return(tokens: list[str], network: ipaddress.IPv4Network, protocol: str) -> str:
    """Return the CIDR of an unconditional range exclusion, or nothing."""

    target = _rule_value(tokens, "-j", "--jump").upper()
    destination = _rule_value(tokens, "-d", "--destination")
    if target != "RETURN" or not destination:
        return ""
    # A policy/port/state-specific RETURN is not proof that the whole Fake-IP
    # range is excluded. XKeen's inherited RFC 2544 rule has only a
    # destination, comment and RETURN target, which is the case of interest.
    conditional = {
        "--dport", "--dports", "--sport", "--sports", "--mark", "--ctstate",
        "--dscp", "--match-set", "--mac-source", "-i", "--in-interface",
    }
    if any(token in conditional for token in tokens):
        return ""
    if not _rule_protocol_matches(tokens, protocol):
        return ""
    try:
        excluded = ipaddress.ip_network(destination, strict=False)
    except ValueError:
        return ""
    index = next((i for i, token in enumerate(tokens[:-1]) if token in {"-d", "--destination"}), -1)
    inverted = index > 0 and tokens[index - 1] == "!"
    if inverted or excluded.version != 4 or not network.overlaps(excluded):
        return ""
    return str(excluded)


def _firewall_path(
    rules_text: str,
    *,
    network: ipaddress.IPv4Network,
    protocol: str,
    target: str,
    port: int,
) -> dict[str, Any]:
    """Inspect XKeen's PREROUTING -> xkeen -> transparent-target path."""

    rules = _iptables_rules(rules_text)
    jump_present = any(
        _rule_value(rule, "-j", "--jump") == XKEEN_FIREWALL_CHAIN
        and _rule_protocol_matches(rule, protocol)
        and _rule_covers_network(rule, network)
        for rule in rules.get("PREROUTING", [])
    )
    expected_port_option = ("--on-port",) if target == "TPROXY" else ("--to-port", "--to-ports")
    for rule in rules.get(XKEEN_FIREWALL_CHAIN, []):
        exclusion = _network_return(rule, network, protocol)
        if exclusion:
            return {
                "captured": False,
                "blocked": True,
                "exclusion": exclusion,
                "chain": XKEEN_FIREWALL_CHAIN,
            }
        if (
            _rule_value(rule, "-j", "--jump").upper() == target
            and _rule_protocol_matches(rule, protocol)
            and _rule_covers_network(rule, network)
            and _rule_value(rule, *expected_port_option) == str(port)
        ):
            return {
                "captured": bool(jump_present),
                "blocked": False,
                "chain": XKEEN_FIREWALL_CHAIN,
                "jump_present": bool(jump_present),
            }
    return {
        "captured": False,
        "blocked": False,
        "chain": XKEEN_FIREWALL_CHAIN,
        "jump_present": bool(jump_present),
    }


def _fake_ip_route_available(text: str, fake_ip_range: str = DEFAULT_FAKE_IP_RANGE) -> bool:
    """Whether a live transparent route handles the selected synthetic CIDR."""

    return bool(_fake_ip_route_info(text, fake_ip_range)["available"])


def _fake_ip_route_info(text: str, fake_ip_range: str = DEFAULT_FAKE_IP_RANGE) -> dict[str, Any]:
    """Describe and verify the transparent route used by Fake-IP.

    A ``tproxy-port`` only proves that Mihomo can listen there. For TProxy we
    additionally require the active XKeen firewall path and reject the legacy
    ``RETURN ... 198.18.0.0/15`` rule old installations can retain on upgrade.
    """

    requested_range = str(fake_ip_range or DEFAULT_FAKE_IP_RANGE).strip()
    try:
        network = ipaddress.ip_network(requested_range, strict=False)
    except ValueError:
        network = ipaddress.ip_network(DEFAULT_FAKE_IP_RANGE, strict=False)
        requested_range = DEFAULT_FAKE_IP_RANGE
    route_base = {"range": requested_range, "network": str(network)}

    tun = _top_level_section(text, "tun")
    if tun and re.search(r"(?im)^\s+enable\s*:\s*(?:true|yes|on|1)\b", tun[2]):
        return {
            **route_base,
            "kind": "tun",
            "available": True,
            "confidence": "confirmed",
            "message": f"TUN включён для маршрутизации Fake-IP {network}.",
        }

    tproxy_port, redirect_port = _transparent_ports(text)
    if not tproxy_port:
        return {
            **route_base,
            "kind": "none",
            "available": False,
            "confidence": "missing",
            "message": "Нужен включённый TUN или подтверждённый TProxy-маршрут для Fake-IP.",
        }

    mangle_text, mangle_error = _iptables_table_rules("mangle")
    nat_text, nat_error = _iptables_table_rules("nat") if redirect_port else ("", "")
    if mangle_error or nat_error:
        detail = mangle_error or nat_error
        return {
            **route_base,
            "kind": "tproxy",
            "mode": "hybrid" if redirect_port else "tproxy",
            "port": tproxy_port,
            "redirect_port": redirect_port or None,
            "available": False,
            "confidence": "unknown",
            "firewall_error": detail,
            "message": f"TProxy-порт {tproxy_port} указан, но firewall XKeen не удалось проверить: {detail}.",
        }

    required = [
        (
            "mangle",
            "udp",
            _firewall_path(
                mangle_text,
                network=network,
                protocol="udp",
                target="TPROXY",
                port=tproxy_port,
            ),
        )
    ]
    if redirect_port:
        required.append(
            (
                "nat",
                "tcp",
                _firewall_path(
                    nat_text,
                    network=network,
                    protocol="tcp",
                    target="REDIRECT",
                    port=redirect_port,
                ),
            )
        )
    else:
        required.append(
            (
                "mangle",
                "tcp",
                _firewall_path(
                    mangle_text,
                    network=network,
                    protocol="tcp",
                    target="TPROXY",
                    port=tproxy_port,
                ),
            )
        )

    blocked = next(((table, protocol, path) for table, protocol, path in required if path.get("blocked")), None)
    if blocked:
        table, protocol, path = blocked
        exclusion = str(path.get("exclusion") or "")
        return {
            **route_base,
            "kind": "tproxy",
            "mode": "hybrid" if redirect_port else "tproxy",
            "port": tproxy_port,
            "redirect_port": redirect_port or None,
            "available": False,
            "confidence": "blocked",
            "firewall": {
                "table": table,
                "chain": path.get("chain") or XKEEN_FIREWALL_CHAIN,
                "protocol": protocol,
                "exclusion": exclusion,
            },
            "message": (
                f"Firewall XKeen исключает Fake-IP {network}: правило RETURN для {exclusion} "
                f"в цепочке {XKEEN_FIREWALL_CHAIN}. Уберите старое исключение из настроек XKeen "
                "или выполните чистую установку актуальной версии, затем перезапустите XKeen."
            ),
        }

    missing = [f"{protocol.upper()} ({table})" for table, protocol, path in required if not path.get("captured")]
    if missing:
        return {
            **route_base,
            "kind": "tproxy",
            "mode": "hybrid" if redirect_port else "tproxy",
            "port": tproxy_port,
            "redirect_port": redirect_port or None,
            "available": False,
            "confidence": "unverified",
            "missing_paths": missing,
            "message": (
                f"TProxy-порт {tproxy_port} указан, но firewall XKeen не подтвердил перехват "
                f"Fake-IP {network}: не найден путь {', '.join(missing)}."
            ),
        }

    route_label = (
        f"TCP → REDIRECT {redirect_port}, UDP → TProxy {tproxy_port}"
        if redirect_port
        else f"TCP/UDP → TProxy {tproxy_port}"
    )
    return {
        **route_base,
        "kind": "tproxy",
        "mode": "hybrid" if redirect_port else "tproxy",
        "port": tproxy_port,
        "redirect_port": redirect_port or None,
        "available": True,
        "confidence": "confirmed",
        "message": f"Firewall XKeen перехватывает Fake-IP {network}: {route_label}.",
    }


def _wait_for_fake_ip_route(
    text: str,
    fake_ip_range: str,
    timeout: float = 6.0,
) -> dict[str, Any]:
    """Allow XKeen's netfilter hook to restore chains after a restart."""

    deadline = time.monotonic() + max(0.2, float(timeout or 0))
    result = _fake_ip_route_info(text, fake_ip_range)
    while not result.get("available") and result.get("confidence") != "blocked" and time.monotonic() < deadline:
        time.sleep(0.2)
        result = _fake_ip_route_info(text, fake_ip_range)
    return result


def _xkeen_init_script_path(path: str = "") -> str:
    return os.path.abspath(str(path or resolve_xkeen_init_script() or XKEEN_INIT_SCRIPT))


def _legacy_xkeen_repair_plan(path: str = "") -> dict[str, Any]:
    """Prepare an exact, side-effect-free repair for an old XKeen script.

    This intentionally understands only the known static ``ipv4_exclude``
    assignment.  Shell expressions, duplicate assignments and non-CIDR values
    are refused instead of trying to rewrite an unfamiliar init script.
    """

    script_path = _xkeen_init_script_path(path)
    try:
        metadata = os.lstat(script_path)
    except OSError as exc:
        raise MihomoDnsError(
            f"Стартовый скрипт XKeen не найден: {script_path}.",
            code="fake_ip_repair_script_missing",
            details=str(exc),
        ) from exc
    if not stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise MihomoDnsError(
            "Автоисправление доступно только для обычного файла стартового скрипта XKeen.",
            code="fake_ip_repair_script_unsupported",
        )
    try:
        original = Path(script_path).read_bytes()
        source = original.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise MihomoDnsError(
            "Не удалось безопасно прочитать стартовый скрипт XKeen как UTF-8.",
            code="fake_ip_repair_script_unreadable",
            details=str(exc),
        ) from exc
    if len(original) > 2 * 1024 * 1024:
        raise MihomoDnsError(
            "Стартовый скрипт XKeen имеет неожиданный размер; автоисправление остановлено.",
            code="fake_ip_repair_script_unsupported",
        )
    if not re.search(r"(?m)^name_app=(?:\"XKeen\"|'XKeen')\s*$", source) or not re.search(
        r"(?m)^name_chain=(?:\"xkeen\"|'xkeen')\s*$", source
    ):
        raise MihomoDnsError(
            "Формат стартового скрипта XKeen не распознан; файл не изменён.",
            code="fake_ip_repair_script_unsupported",
        )

    assignment = re.compile(
        r"(?m)^(?P<prefix>ipv4_exclude[ \t]*=[ \t]*)(?P<quote>[\"'])(?P<value>[^\"'\r\n]*)(?P=quote)(?P<suffix>[ \t]*(?:#[^\r\n]*)?)(?P<eol>\r?)$"
    )
    matches = list(assignment.finditer(source))
    if len(matches) != 1:
        raise MihomoDnsError(
            "Переменная ipv4_exclude в стартовом скрипте имеет неизвестный формат; файл не изменён.",
            code="fake_ip_repair_script_unsupported",
        )
    match = matches[0]
    value = match.group("value")
    tokens = value.split()
    if tokens.count(LEGACY_FAKE_IP_EXCLUSION) != 1:
        raise MihomoDnsError(
            f"Стартовый скрипт не содержит единственного исключения {LEGACY_FAKE_IP_EXCLUSION}; файл не изменён.",
            code="fake_ip_repair_exclusion_not_found",
        )
    try:
        parsed = [ipaddress.ip_network(token, strict=False) for token in tokens]
    except ValueError as exc:
        raise MihomoDnsError(
            "ipv4_exclude содержит не только статические CIDR; автоисправление остановлено.",
            code="fake_ip_repair_script_unsupported",
            details=str(exc),
        ) from exc
    if any(network.version != 4 for network in parsed):
        raise MihomoDnsError(
            "ipv4_exclude имеет неожиданный состав; автоисправление остановлено.",
            code="fake_ip_repair_script_unsupported",
        )

    next_tokens = [token for token in tokens if token != LEGACY_FAKE_IP_EXCLUSION]
    patched_value = " ".join(next_tokens)
    patched_source = (
        source[: match.start()]
        + match.group("prefix")
        + match.group("quote")
        + patched_value
        + match.group("quote")
        + match.group("suffix")
        + match.group("eol")
        + source[match.end() :]
    )
    patched = patched_source.encode("utf-8")
    if patched == original or LEGACY_FAKE_IP_EXCLUSION in patched_value.split():
        raise MihomoDnsError(
            "Не удалось подготовить однозначное исправление ipv4_exclude; файл не изменён.",
            code="fake_ip_repair_script_unsupported",
        )
    return {
        "path": script_path,
        "original": original,
        "patched": patched,
        "mode": stat.S_IMODE(metadata.st_mode),
        "uid": metadata.st_uid,
        "gid": metadata.st_gid,
    }


def _fake_ip_repair_status(route: dict[str, Any], path: str = "") -> dict[str, Any]:
    firewall = route.get("firewall") if isinstance(route.get("firewall"), dict) else {}
    needed = bool(
        route.get("confidence") == "blocked"
        and firewall.get("exclusion") == LEGACY_FAKE_IP_EXCLUSION
    )
    base = {
        "needed": needed,
        "can_repair": False,
        "requires_confirmation": needed,
        "script": _xkeen_init_script_path(path),
        "exclusion": LEGACY_FAKE_IP_EXCLUSION,
    }
    if not needed:
        return base
    try:
        _legacy_xkeen_repair_plan(path)
    except MihomoDnsError as exc:
        return {
            **base,
            "code": exc.code,
            "message": str(exc),
        }
    return {
        **base,
        "can_repair": True,
        "message": (
            f"Панель может сохранить резервную копию {_xkeen_init_script_path(path)}, удалить только "
            f"{LEGACY_FAKE_IP_EXCLUSION}, перезапустить XKeen и повторно проверить маршрут."
        ),
    }


def _atomic_replace_bytes(path: str, content: bytes, *, mode: int, uid: int, gid: int) -> None:
    """Replace a regular file without ever exposing partially written data."""

    tmp = f"{path}.xkeen-ui-{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        try:
            os.chown(tmp, uid, gid)
        except (AttributeError, PermissionError):
            # Desktop tests and non-root development runs cannot chown.  The
            # production panel runs as root and preserves the original owner.
            pass
        os.replace(tmp, path)
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


def _snapshot_xkeen_init_script(ui_state_dir: str, config_file: str, plan: dict[str, Any]) -> str:
    txid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    directory = os.path.join(_state_dir(ui_state_dir, config_file), "xkeen-init-repairs", txid)
    os.makedirs(directory, mode=0o700, exist_ok=False)
    backup = os.path.join(directory, os.path.basename(str(plan["path"])) + ".before")
    _atomic_replace_bytes(
        backup,
        bytes(plan["original"]),
        mode=0o600,
        uid=int(plan["uid"]),
        gid=int(plan["gid"]),
    )
    return backup


def _apply_legacy_xkeen_repair(
    plan: dict[str, Any],
    *,
    ui_state_dir: str,
    config_file: str,
) -> dict[str, Any]:
    backup = _snapshot_xkeen_init_script(ui_state_dir, config_file, plan)
    path = str(plan["path"])
    try:
        _atomic_replace_bytes(
            path,
            bytes(plan["patched"]),
            mode=int(plan["mode"]),
            uid=int(plan["uid"]),
            gid=int(plan["gid"]),
        )
        if Path(path).read_bytes() != bytes(plan["patched"]):
            raise OSError("проверка записанного файла не совпала")
    except Exception as exc:
        restore_error = ""
        try:
            _atomic_replace_bytes(
                path,
                bytes(plan["original"]),
                mode=int(plan["mode"]),
                uid=int(plan["uid"]),
                gid=int(plan["gid"]),
            )
        except Exception as rollback_exc:  # noqa: BLE001 - preserve both causes
            restore_error = str(rollback_exc)
        raise MihomoDnsError(
            "Не удалось безопасно исправить стартовый скрипт XKeen.",
            code="fake_ip_repair_write_failed",
            details={"cause": str(exc), "backup": backup, "restore": restore_error},
        ) from exc
    return {
        "applied": True,
        "script": path,
        "backup": backup,
        "exclusion": LEGACY_FAKE_IP_EXCLUSION,
    }


def _restore_legacy_xkeen_repair(plan: dict[str, Any]) -> None:
    _atomic_replace_bytes(
        str(plan["path"]),
        bytes(plan["original"]),
        mode=int(plan["mode"]),
        uid=int(plan["uid"]),
        gid=int(plan["gid"]),
    )


def _with_geodata_defaults(text: str) -> str:
    """Add optional V2Fly GeoSite settings without touching existing values."""
    source = str(text or "")
    additions: list[str] = []
    if _top_level_section(source, "geodata-mode") is None and not re.search(r"(?im)^geodata-mode\s*:", source):
        additions.append("geodata-mode: true")
    geox = _top_level_section(source, "geox-url")
    if geox is None:
        additions.extend(["geox-url:", f"  geosite: {_yaml_single_quote(DEFAULT_GEOSITE_URL)}"])
    elif not _section_scalar(geox, "geosite"):
        # Preserve existing geox-url keys while adding the missing geosite
        # sibling at the end of that top-level mapping.
        start, end, body = geox
        insertion = body.rstrip("\r\n") + f"\n  geosite: {_yaml_single_quote(DEFAULT_GEOSITE_URL)}\n"
        source = source[:start] + insertion + source[end:]
        geox = _top_level_section(source, "geox-url")
    if not additions:
        return source
    prefix = "\n".join(additions) + "\n\n"
    return prefix + source.lstrip("\r\n")


def _managed_dns_block(
    group: str,
    *,
    mode: str = "redir-host",
    fake_ip: Any = None,
    dns_options: Any = None,
    mobile_bs: bool = False,
    prefer_h3: bool = False,
) -> str:
    target = str(group or "").strip()
    if not target:
        raise MihomoDnsError("Не найдена proxy-группа для защищённого DNS.", code="proxy_group_missing")
    normalized_mode = _normalize_mode(mode)
    fake = _normalize_fake_ip_options(fake_ip) if normalized_mode == "fake-ip" else None
    fake_block = ""
    # Keep policy entries in a mapping while composing the block.  YAML
    # duplicate keys are accepted by some parsers and rejected by others;
    # using one entry per domain also lets an explicitly configured local or
    # DIRECT zone intentionally override the built-in Fake-IP exceptions.
    policy_entries: dict[str, list[str]] = {}
    builtin_policy_keys: set[str] = set()
    if fake:
        filter_comments = {
            "rule-set:category_ru@domain": "Российские сайты",
            "rule-set:geosite_private@domain": "Локальные устройства и приватные доменные зоны",
            "rule-set:category-ai@domain": "Список доменов AI-сервисов",
            "rule-set:github@domain": "GitHub и GitHub Releases",
            "+.tsarea.tv": "TorrServer",
        }
        fake_block = (
            f"  fake-ip-range: {fake['range']}\n"
            f"  fake-ip-filter-mode: {fake['filter_mode']}\n"
            "  fake-ip-filter:\n"
            + "".join(
                f"    - {_yaml_single_quote(item)}"
                f"  # {filter_comments[item]}\n" if item in filter_comments
                else f"    - {_yaml_single_quote(item)}\n"
                for item in fake["filters"]
            )
        )
        fake_filters = {str(item).strip() for item in fake["filters"]}
        for policy_name, servers in DEFAULT_FAKE_IP_DNS_POLICY.items():
            aliases = DOMAIN_RULE_PROVIDER_ALIASES.get(policy_name.removeprefix("rule-set:"), ())
            for key in (policy_name, *(f"rule-set:{alias}" for alias in aliases)):
                if key in fake_filters:
                    policy_entries[key] = [str(server) for server in servers]
                    builtin_policy_keys.add(key)
    options = _normalize_dns_options(dns_options, mode=normalized_mode)
    bootstrap = MOBILE_BS_BOOTSTRAP if mobile_bs else (DEFAULT_FAKE_IP_BOOTSTRAP if fake else DEFAULT_REDIR_BOOTSTRAP)
    plain_nameservers = () if mobile_bs else (DEFAULT_FAKE_IP_NAMESERVERS if fake else ())
    default_routed = MOBILE_BS_TUNNEL if mobile_bs else (DEFAULT_FAKE_IP_ROUTED_NAMESERVERS if fake else DEFAULT_REDIR_ROUTED_NAMESERVERS)
    if dns_options is None:
        tunnel_servers = [item[0] for item in default_routed]
    else:
        tunnel_servers = [item[0] for item in MOBILE_BS_TUNNEL] if mobile_bs else options["tunnel"]
    # Keep the verification name from the built-in IP-literal defaults.  For
    # custom URLs Mihomo performs its normal TLS verification against the URL
    # host; the user may also provide an explicit fragment in the value.
    default_verify = {item[0]: item[1] for item in default_routed}
    routed_nameservers = [
        (_routed_dns_server(server, target), default_verify.get(server, ""))
        for server in tunnel_servers
    ]
    if options["local_domains"] and options["local_resolvers"]:
        for domain in options["local_domains"]:
            policy_entries[domain] = [
                _policy_server(server) for server in options["local_resolvers"]
            ]
            builtin_policy_keys.discard(domain)
    if options["direct_domains"] and options["direct_resolvers"]:
        for domain in options["direct_domains"]:
            policy_entries[domain] = [
                _policy_server(server, route="DIRECT")
                for server in options["direct_resolvers"]
            ]
            builtin_policy_keys.discard(domain)
    if mobile_bs:
        # Keep the provider's answers real in Fake-IP and resolve it through
        # Yandex Safe DNS directly.  The same policy is useful in redir-host.
        policy_entries[f"rule-set:{MOBILE_BS_PROVIDER}"] = list(MOBILE_BS_YANDEX)
        builtin_policy_keys.add(f"rule-set:{MOBILE_BS_PROVIDER}")
    policy_block = ""
    if policy_entries:
        policy_block = "  nameserver-policy:\n"
        for domain, servers in policy_entries.items():
            policy_block += f"    {_yaml_single_quote(domain)}:\n"
            policy_block += "".join(
                f"      - {_yaml_single_quote(server) if (domain not in builtin_policy_keys or str(server).startswith(('http://', 'https://', 'quic://', 'tls://'))) else server}\n"
                for server in servers
            )
    return (
        f"{MANAGED_BEGIN}\n"
        "dns:\n"
        "  enable: true\n"
        f"  listen: {DNS_LISTEN}\n"
        "  ipv6: false\n"
        f"  enhanced-mode: {normalized_mode}\n"
        "  cache-algorithm: arc\n"
        f"  prefer-h3: {'true' if prefer_h3 is True else 'false'}\n"
        f"{fake_block}"
        "  use-hosts: true\n"
        "  use-system-hosts: true\n"
        "  default-nameserver:\n"
        + "".join(f"    - {server}\n" for server in bootstrap)
        + "  proxy-server-nameserver:\n"
        + "".join(f"    - {server}\n" for server in bootstrap)
        + "  nameserver:\n"
        + "".join(f"    - {_yaml_single_quote(server)}\n" for server in plain_nameservers)
        + "".join(
            f"    - {_yaml_single_quote(url + ('&name-cert-verify=' + _verify if _verify else ''))}\n"
            for url, _verify in routed_nameservers
        )
        + policy_block
        + f"{MANAGED_END}\n"
    )


def _remove_store_fake_ip(text: str) -> str:
    """Drop only ``profile.store-fake-ip`` while preserving the surrounding YAML."""

    section = _top_level_section(text, "profile")
    if not section:
        return text
    start, end, body = section
    first_line, separator, remainder = body.partition("\n")
    tail = first_line.split(":", 1)[1].strip()
    if tail.startswith("{") and "}" in tail:
        inner, suffix = tail[1:].split("}", 1)
        items = [item.strip() for item in inner.split(",") if item.strip()]
        kept = [item for item in items if item.split(":", 1)[0].strip() != "store-fake-ip"]
        replacement = "profile: { " + ", ".join(kept) + " }" + suffix
        if separator:
            replacement += "\n" + remainder
        return text[:start] + replacement + text[end:]

    lines = body.splitlines(keepends=True)
    kept_lines = [
        line for line in lines
        if not re.match(r"^[ \t]+store-fake-ip[ \t]*:", line)
    ]
    return text[:start] + "".join(kept_lines) + text[end:]


_DNS_INSERT_BEFORE_SECTIONS = (
    # These are the large, data-oriented sections that normally follow the
    # scalar/runtime settings in a Mihomo config.  If ``profile`` is absent,
    # placing DNS immediately before the first one keeps it in the same upper
    # part of the document as the user-facing examples instead of appending it
    # after providers and rules.
    "sniffer",
    "tun",
    "hosts",
    "proxies",
    "proxy-providers",
    "proxy-groups",
    "listeners",
    "rule-providers",
    "rules",
)


def _insert_managed_dns_block(text: str, block: str) -> str:
    """Insert the managed DNS section near the config's top-level settings.

    Mihomo accepts top-level keys in any order, but keeping ``dns`` beside
    ``profile``/``sniffer`` makes generated configs readable and matches the
    conventional examples.  The previous implementation always appended the
    block, which put it below proxy providers, groups and rules (often hundreds
    of lines down).  Existing text is otherwise left untouched.
    """

    source = str(text or "")
    managed = str(block or "").strip("\r\n")

    # ``profile`` is the conventional anchor and is present in XKeen's stock
    # templates.  ``_top_level_section`` gives us the start of the next
    # top-level key, so inserting at its end preserves the whole profile block.
    anchor = _top_level_section(source, "profile")
    if anchor is None:
        # Custom configs are allowed to omit profile.  Use the first structural
        # section as a fallback; this still keeps DNS near the top while
        # retaining the user's scalar settings above it.
        sections = list(_TOP_LEVEL_KEY_RE.finditer(source))
        for match in sections:
            if match.group("key") in _DNS_INSERT_BEFORE_SECTIONS:
                insertion_at = match.start()
                break
        else:
            # A config containing only scalar settings has no better semantic
            # anchor; append in that uncommon case.
            insertion_at = len(source)
    else:
        insertion_at = anchor[1]

    before = source[:insertion_at].rstrip("\r\n")
    after = source[insertion_at:].lstrip("\r\n")
    if after:
        return f"{before}\n\n{managed}\n\n{after}"
    return f"{before}\n\n{managed}\n"


def build_enabled_config(
    text: str,
    group: Optional[str] = None,
    *,
    mode: str = "redir-host",
    fake_ip: Any = None,
    geodata: bool = False,
    rule_providers: Any = None,
    dns_selector: bool = False,
    dns_options: Any = None,
    upstreams: Any = None,
    local_resolvers: Any = None,
    local_resolver: Any = None,
    local_domains: Any = None,
    direct_resolvers: Any = None,
    direct_resolver: Any = None,
    direct_domains: Any = None,
    mobile_bs: bool = False,
    prefer_h3: bool = False,
) -> tuple[str, str]:
    original = str(text or "")
    if not original.strip():
        raise MihomoDnsError("Активный config.yaml пуст.", code="config_empty")
    if MANAGED_BEGIN in original or MANAGED_END in original:
        raise MihomoDnsError("Обнаружен неполный служебный DNS-блок.", code="managed_block_partial")
    if _top_level_section(original, "dns") is not None:
        raise MihomoDnsError(
            "В config.yaml уже есть раздел dns. Панель не будет его перезаписывать.",
            code="dns_conflict",
        )
    normalized_mode = _normalize_mode(mode)
    if normalized_mode == "fake-ip" and not _fake_ip_route_configured(original):
        raise MihomoDnsError("Fake-IP требует включённый TUN или TProxy-маршрут.", code="fake_ip_route_missing")
    source = _with_geodata_defaults(original) if (geodata and normalized_mode == "fake-ip") else original
    # GeoSite DAT and domain MRS providers are alternative sources.  Never add
    # both for one activation: the selected source determines the generated
    # fake-ip filters and avoids duplicate downloads at runtime.
    if normalized_mode == "fake-ip":
        # GeoSite replaces the broad RU/private MRS lists, but GitHub remains
        # a small independent rule-set: releases and UI updates must receive
        # real addresses in either Fake-IP profile.
        source = _with_domain_rule_provider_defaults(
            source,
            [*(_normalize_domain_rule_providers(rule_providers) if not geodata else []), "github@domain"],
        )
    if mobile_bs:
        source = _with_domain_rule_provider_defaults(source, [MOBILE_BS_PROVIDER])
    fake_options = _normalize_fake_ip_options(fake_ip, config_text=source) if normalized_mode == "fake-ip" else None
    if mobile_bs and fake_options is not None:
        if fake_options["filter_mode"] != "blacklist":
            raise MihomoDnsError("Пресет мобильных БС для Fake-IP требует режим blacklist.", code="mobile_bs_filter_mode_invalid")
        if f"rule-set:{MOBILE_BS_PROVIDER}" not in fake_options["filters"]:
            fake_options["filters"].append(f"rule-set:{MOBILE_BS_PROVIDER}")
    selected = str(group or _select_proxy_group(original) or "").strip()
    if not selected:
        raise MihomoDnsError(
            "Не найдена proxy-группа Mihomo. Сначала добавьте узел и группу.",
            code="proxy_group_missing",
        )
    if group and selected not in _proxy_groups(original):
        raise MihomoDnsError("Выбранная proxy-группа отсутствует в config.yaml.", code="proxy_group_invalid")
    dns_target = selected
    if dns_selector:
        source = _with_dns_selector(source, selected)
        dns_target = DNS_SELECTOR_NAME
    # Keep the managed block near the top-level runtime settings (normally
    # immediately after ``profile``), rather than at EOF after all providers,
    # groups and rules.
    portable_dns = dns_options if isinstance(dns_options, dict) else {}
    # Singular names mirror the Xray form and are accepted for callers that
    # share one payload builder between the two engines.
    if local_resolvers is None and local_resolver is not None:
        local_resolvers = local_resolver
    if direct_resolvers is None and direct_resolver is not None:
        direct_resolvers = direct_resolver
    explicit_dns = {
        "tunnel": upstreams,
        "local_resolvers": local_resolvers,
        "local_domains": local_domains,
        "direct_resolvers": direct_resolvers,
        "direct_domains": direct_domains,
    }
    if any(value is not None for value in explicit_dns.values()):
        portable_dns = {**portable_dns, **{key: value for key, value in explicit_dns.items() if value is not None}}
    patched = _insert_managed_dns_block(
        _remove_store_fake_ip(source),
        _managed_dns_block(
            dns_target,
            mode=normalized_mode,
            fake_ip=fake_options,
            dns_options=portable_dns if (dns_options is not None or any(value is not None for value in explicit_dns.values())) else None,
            mobile_bs=mobile_bs,
            prefer_h3=prefer_h3 is True,
        ),
    )
    return patched, selected


def _ndmc_path() -> str:
    return _resolve_ndmc()


def _ndmc(command: str, *, timeout: int = 15) -> str:
    if not _ndmc_path():
        raise MihomoDnsError("Не найден ndmc; настройка Keenetic недоступна.", code="ndmc_missing")
    try:
        run = run_ndmc(command, timeout=timeout)
    except Exception as exc:
        raise MihomoDnsError("Не удалось выполнить команду Keenetic.", code="ndmc_failed", details=str(exc)) from exc
    output = run.output
    lowered = output.lower()
    if run.rc != 0 or "% error" in lowered or "command::base error" in lowered:
        raise MihomoDnsError("Keenetic отклонил настройку DNS.", code="ndmc_failed", details=output)
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output)


def _dns_override_status(*, max_age: Optional[float] = None) -> tuple[Optional[bool], str]:
    """Is ``opkg dns-override`` on, per the firmware itself.

    ``show running-config`` is the only place that answer lives, and reading it
    starts a session on ``/var/run/ndm.core.socket`` -- two lines in the router
    log every time.  Callers that ask on a timer (the guard, every 30 seconds)
    pass ``max_age`` and get the previous answer back while it is that fresh;
    the panel asks without it and always sees the live state.

    Only a definite answer is remembered.  An unreadable ndmc is a temporary
    condition, and caching it would keep the guard blind for the whole window.
    """

    if max_age:
        stamp = _OVERRIDE_STATUS_CACHE.get("at")
        cached = _OVERRIDE_STATUS_CACHE.get("value")
        if cached is not None and stamp is not None and 0 <= time.monotonic() - stamp < float(max_age):
            return cached

    try:
        output = _ndmc("show running-config", timeout=10)
    except MihomoDnsError as exc:
        _RUNNING_CONFIG_CACHE.clear()
        return None, str(exc.details or exc)
    _RUNNING_CONFIG_CACHE["output"] = output
    _RUNNING_CONFIG_CACHE["at"] = time.monotonic()
    lines = [line.strip().lower() for line in output.splitlines()]
    if any(line == "no opkg dns-override" or line.startswith("no opkg dns-override ") for line in lines):
        result = (False, "running-config")
    elif any(line == "opkg dns-override" or line.startswith("opkg dns-override ") for line in lines):
        result = (True, "running-config")
    else:
        result = (False, "running-config (команда отсутствует)")
    _remember_dns_override(result)
    return result


def _remember_dns_override(result: tuple[Optional[bool], str]) -> None:
    _OVERRIDE_STATUS_CACHE["value"] = result
    _OVERRIDE_STATUS_CACHE["at"] = time.monotonic()


def _dns_policy_from_running_config(output: str) -> dict[str, Any]:
    """Read the Keenetic switches used by the protected-DNS wizard.

    ``dns-proxy intercept enable`` is the system-profile "Transit requests"
    switch.  ``ip no name-servers`` is the firmware spelling of "Ignore DNS
    from ISP".  The latter is attached to a WAN interface, so keep the
    interface list in the result: it lets a later disable restore exactly the
    interfaces that were changed instead of guessing that every interface is
    named ``ISP``.

    This parser intentionally understands the exported running-config rather
    than the localized web UI.  Unknown/custom interfaces are left alone
    unless they are clearly WAN-like; LAN bridge and access-point interfaces
    must never be treated as provider links.
    """

    source = str(output or "")
    lines = [re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line).rstrip() for line in source.splitlines()]
    transit = False
    in_dns_proxy = False
    blocks: list[tuple[str, list[str]]] = []
    current_name: Optional[str] = None
    current: list[str] = []
    for line in lines:
        stripped = line.strip()
        if re.match(r"^interface\s+\S", stripped) and not line.startswith((" ", "\t")):
            if current_name is not None:
                blocks.append((current_name, current))
            current_name = stripped.split(None, 1)[1].strip()
            current = []
            continue
        if current_name is not None:
            if line and not line.startswith((" ", "\t")) and stripped == "!":
                blocks.append((current_name, current))
                current_name = None
                current = []
            else:
                current.append(stripped)
        if stripped == "dns-proxy":
            in_dns_proxy = True
            continue
        if in_dns_proxy and stripped == "intercept enable":
            transit = True
        elif in_dns_proxy and line and not line.startswith((" ", "\t")) and stripped not in {"dns-proxy", "!"}:
            in_dns_proxy = False
    if current_name is not None:
        blocks.append((current_name, current))

    def is_wan(name: str, body: list[str]) -> bool:
        lowered = name.lower()
        # A disconnected Wireless ISP profile keeps its public security level
        # and DHCP DNS defaults in running-config. It is not a live provider
        # path, so including it makes the wizard report a false DNS-bypass
        # warning after the active WAN has already been secured.
        if any(item == "down" for item in body):
            return False
        # LAN/guest objects can contain DHCP-related lines too.  Exclude those
        # before using Keenetic's public security level as the authoritative
        # signal; WifiStation is intentionally not excluded because it is the
        # interface behind Wireless ISP.
        if any(token in lowered for token in ("bridge", "accesspoint", "vlan")):
            return False
        if lowered.startswith("wifimaster") and "/wifistation" not in lowered:
            return False
        # The canonical aliases cover builds that omit a security-level line
        # on the primary ISP block.  Other VPN/custom connections are changed
        # only when the firmware itself marks them public.
        known = (
            lowered == "isp",
            lowered.startswith("usbqmi"),
            lowered == "gigabitethernet1",
            lowered == "ethernet1",
            "wan" in lowered,
        )
        if any(known):
            return True
        return "security-level public" in body

    provider_interfaces: list[dict[str, Any]] = []
    for name, body in blocks:
        if not is_wan(name, body):
            continue
        ipv4_ignored = any(
            item in {"ip no name-servers", "ip dhcp client no name-servers", "ipcp no name-servers"}
            for item in body
        )
        ipv6_ignored = any(
            item in {"ipv6 no name-servers", "ipv6 dhcp client no name-servers"}
            for item in body
        )
        provider_interfaces.append({
            "name": name,
            "ignored": ipv4_ignored and ipv6_ignored,
            "ipv4_ignored": ipv4_ignored,
            "ipv6_ignored": ipv6_ignored,
        })

    return {
        "transit_intercept": transit,
        "provider_ignored": (
            all(item["ignored"] for item in provider_interfaces)
            if provider_interfaces
            else None
        ),
        "provider_interfaces": provider_interfaces,
    }


def _cached_dns_policy() -> Optional[dict[str, Any]]:
    output = _RUNNING_CONFIG_CACHE.get("output")
    if not isinstance(output, str) or not output.strip():
        return None
    return _dns_policy_from_running_config(output)


def _capture_dns_policy() -> Optional[dict[str, Any]]:
    """Return firmware DNS policy before changing it, if running-config is known."""

    policy = _cached_dns_policy()
    if policy is not None:
        return policy
    # Unit tests and installations where ndmc is unavailable can still use
    # the file-only part of the assistant.  Do not turn that into a hard
    # dependency merely to collect rollback metadata.
    return None


def _provider_targets(policy: Optional[dict[str, Any]]) -> list[str]:
    if not isinstance(policy, dict):
        return []
    targets: list[str] = []
    for item in policy.get("provider_interfaces") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name and name not in targets:
            targets.append(name)
    return targets


def _configure_keenetic_dns_for_mihomo(policy: Optional[dict[str, Any]]) -> None:
    """Disable transit interception and provider DNS before Mihomo owns :53."""

    if not isinstance(policy, dict):
        return
    # Both commands are idempotent.  Keep the explicit filter-engine command
    # in ``_set_dns_override`` for backwards compatibility, while these two
    # switches are part of the Mihomo assistant transaction itself.
    _ndmc("dns-proxy no intercept enable")
    for name in _provider_targets(policy):
        _ndmc(f"interface {name} ip no name-servers")
        _ndmc(f"interface {name} ipv6 no name-servers")
    _ndmc("system configuration save")


def _restore_keenetic_dns_policy(policy: Any) -> None:
    """Restore the pre-assistant transit/provider settings when available."""

    if not isinstance(policy, dict):
        return
    transit = bool(policy.get("transit_intercept"))
    _ndmc("dns-proxy intercept enable" if transit else "dns-proxy no intercept enable")
    for item in policy.get("provider_interfaces") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        # ``ignored`` is retained as a compatibility fallback for state files
        # written by the first implementation, which tracked IPv4 only.
        legacy = bool(item.get("ignored"))
        ipv4_ignored = bool(item.get("ipv4_ignored", legacy))
        ipv6_ignored = bool(item.get("ipv6_ignored", legacy))
        _ndmc(f"interface {name} ip {'no ' if ipv4_ignored else ''}name-servers")
        _ndmc(f"interface {name} ipv6 {'no ' if ipv6_ignored else ''}name-servers")
    _ndmc("system configuration save")


def _restore_keenetic_dns_policy_best_effort(
    policy: Any,
    steps: list[str],
    *,
    success_step: str = "dns_policy_restored",
    failure_step: str = "dns_policy_restore_failed",
) -> None:
    """Restore firmware DNS switches without making a release fail closed.

    The emergency watchdog must always hand port 53 back to Keenetic, even if
    one of the policy commands is rejected by a particular firmware build.
    Keep the failure in the release trace so the operator can see that the
    switches need a manual review.
    """

    if not isinstance(policy, dict):
        return
    try:
        _restore_keenetic_dns_policy(policy)
        steps.append(success_step)
    except Exception as exc:  # noqa: BLE001
        steps.append(f"{failure_step}:{exc}")


def _set_dns_override(enabled: bool) -> None:
    _ndmc("opkg dns-override" if enabled else "no opkg dns-override")
    if enabled:
        # KeeneticOS 5.0 can restore the DNS filter interceptor during boot
        # even though no ``dns-proxy filter engine`` line is stored in the
        # configuration.  Per-policy DNS requests are then redirected to an
        # ndnproxy port before they can reach Mihomo on :53.  Re-applying the
        # explicit "disabled" choice fixes the live state; keeping it in the
        # same saved transaction also mirrors what the web configurator does
        # when the operator selects "Выключен" under Internet filters.
        _disable_keenetic_dns_filter()
    _ndmc("system configuration save")
    # The switch was just written, so nobody has to read it back to learn what
    # it says: the guard's next tick can use this instead of another session.
    _remember_dns_override((bool(enabled), "panel"))


def _disable_keenetic_dns_filter() -> str:
    """Keep Internet filters from intercepting DNS owned by Mihomo.

    The command is idempotent and deliberately does not save by itself.  The
    activation transaction saves immediately afterwards, while the watchdog
    uses this helper only to repair boot-time runtime drift without writing to
    flash every polling interval.

    Firmware built without the Internet-filter component has no
    ``dns-proxy filter`` branch at all and answers ``no such command:
    filter``.  There is nothing to intercept DNS then, so that answer counts
    as done: raising would abort the activation before its save, and leaving
    the stamp unset made the guard retry -- and log an ndm error -- on every
    30-second tick.

    ndm writes that error to the router log no matter how the answer is taken
    here, so asking again every interval still logged it every ten minutes.
    The answer is remembered instead: the component only arrives with a
    firmware update or a component install, both of which reboot the router
    and restart the panel with it.
    """

    if _FILTER_RECONCILE_STATE.get("absent") or _filter_known_absent():
        _FILTER_RECONCILE_STATE["absent"] = 1.0
        _FILTER_RECONCILE_STATE["at"] = time.monotonic()
        return "absent"
    try:
        _ndmc("dns-proxy no filter engine")
        state = "disabled"
    except MihomoDnsError as exc:
        if "no such command: filter" not in str(exc.details or "").lower():
            raise
        state = "absent"
        _FILTER_RECONCILE_STATE["absent"] = 1.0
        _remember_filter_absent()
    _FILTER_RECONCILE_STATE["at"] = time.monotonic()
    return state


def _firmware_fingerprint() -> str:
    """Release and component list of the firmware, read over RCI.

    RCI is a plain HTTP read and leaves nothing in the router log, unlike the
    command it stands in for.  Empty when RCI does not answer: then nothing
    is remembered or trusted, and the command is simply asked as before.
    """

    try:
        payload = fetch_rci_json("/rci/show/version")
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    ndw = payload.get("ndw") if isinstance(payload.get("ndw"), dict) else {}
    release = str(payload.get("release") or payload.get("title") or "").strip()
    components = ndw.get("components")
    if isinstance(components, list):
        components = ",".join(str(item) for item in components)
    components = ",".join(sorted(item.strip() for item in str(components or "").split(",") if item.strip()))
    if not release or not components:
        return ""
    return hashlib.sha256(f"{release}\n{components}".encode("utf-8")).hexdigest()


def _filter_known_absent() -> bool:
    try:
        with open(_FILTER_ABSENT_FILE, "r", encoding="utf-8") as handle:
            saved = json.load(handle)
    except (OSError, ValueError):
        return False
    stored = str((saved or {}).get("fingerprint") or "") if isinstance(saved, dict) else ""
    if not stored:
        return False
    return _firmware_fingerprint() == stored


def _remember_filter_absent() -> None:
    fingerprint = _firmware_fingerprint()
    if not fingerprint:
        return
    try:
        os.makedirs(os.path.dirname(_FILTER_ABSENT_FILE), exist_ok=True)
        _atomic_write_json(_FILTER_ABSENT_FILE, {"absent": True, "fingerprint": fingerprint})
    except OSError:
        # Only a quieter log is lost: the next start asks once more.
        pass


def reconcile_keenetic_dns_filter() -> dict[str, Any]:
    """Re-apply the runtime state KeeneticOS may undo during router boot.

    The drift this repairs appears once, when the router boots and restores its
    Internet-filter interceptor -- so the command belongs at the start of the
    panel's life, not on every guard tick 30 seconds apart, where it only fills
    the router log with ndm sessions.  The panel is started by the same boot
    that causes the drift, so an interval kept in memory is enough: a reboot
    resets it and the first tick after it repairs the filter again.
    """

    stamp = _FILTER_RECONCILE_STATE.get("at")
    if stamp is not None and 0 <= time.monotonic() - stamp < FILTER_RECONCILE_INTERVAL:
        filter_state = "recent"
    else:
        filter_state = _disable_keenetic_dns_filter()

    # Keenetic can rebuild _NDM_HOTSPOT_DNSREDIR when a policy or interface
    # changes.  Re-install our first PREROUTING jump while Mihomo owns :53;
    # otherwise only clients in the default policy would see Fake-IP.
    if _MIHOMO_DNS_CAPTURE_STATE.get("active"):
        capture_stamp = _MIHOMO_DNS_CAPTURE_STATE.get("at")
        if capture_stamp is None or time.monotonic() - float(capture_stamp) >= MIHOMO_DNS_CAPTURE_INTERVAL:
            try:
                _ensure_mihomo_dns_capture()
            except Exception:
                # The DNS health probe remains authoritative.  A capture
                # repair failure is deliberately non-fatal here; the next
                # interval retries it and the panel can report the live chain.
                pass
    # Preserve the long-standing response shape consumed by the watchdog and
    # older panel bundles.
    return {"ok": True, "filter_engine": filter_state}


def _port_53_in_use() -> bool:
    for sock_type in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        with socket.socket(socket.AF_INET, sock_type) as sock:
            try:
                sock.bind(("0.0.0.0", 53))
            except OSError:
                return True
    return False


def _wait_for_port_53(*, should_be_free: bool, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + max(0.2, float(timeout or 0))
    while time.monotonic() < deadline:
        if _port_53_in_use() == (not should_be_free):
            return True
        time.sleep(0.2)
    return _port_53_in_use() == (not should_be_free)


def _wait_for_mihomo(timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + max(0.2, float(timeout or 0))
    while time.monotonic() < deadline:
        if core_runtime().has("mihomo"):
            return True
        time.sleep(0.3)
    return core_runtime().has("mihomo")


def _wait_for_core(core: str, timeout: float = 15.0) -> bool:
    expected = str(core or "").strip().lower()
    if expected == "mihomo":
        return _wait_for_mihomo(timeout)
    deadline = time.monotonic() + max(0.2, float(timeout or 0))
    while time.monotonic() < deadline:
        if core_runtime().has(expected):
            return True
        time.sleep(0.3)
    return core_runtime().has(expected)


def _configured_xkeen_core() -> str:
    """Read the core selected by XKeen without requiring it to be running."""

    candidates = (
        str(os.environ.get("XKEEN_CONFIG_FILE") or "").strip(),
        "/opt/etc/xkeen/config.json",
        "/opt/etc/xkeen/config.yaml",
        "/opt/etc/xkeen/config.yml",
        "/opt/etc/xkeen/xkeen.json",
    )
    for path in candidates:
        if not path or not os.path.isfile(path):
            continue
        raw = _read_text(path, "") or ""
        match = re.search(r'(?im)["\']?(?:core|engine)["\']?\s*[:=]\s*["\']?(xray|mihomo)\b', raw)
        if match:
            return match.group(1).lower()
    return ""


def _mihomo_selected_for_restart() -> bool:
    """Fail closed when another core is active or explicitly selected."""

    runtime, running = settled_core_owner(core_runtime)
    if running:
        return running == "mihomo"
    configured = _configured_xkeen_core()
    if runtime.switching:
        # Both engines still up and XKeen did not name one: only its saved
        # choice can tell, and without one the answer is no.
        return configured == "mihomo"
    return not configured or configured == "mihomo"


def _local_probe_hosts() -> list[str]:
    hosts: list[str] = []
    configured = str(os.environ.get("XKEEN_MIHOMO_DNS_PROBE_HOST") or "").strip()
    if configured:
        hosts.append(configured)
    try:
        output = _ndmc("show interface Home", timeout=10)
        match = re.search(r"^[ \t]*address:[ \t]*(\d+(?:\.\d+){3})[ \t]*$", output, re.MULTILINE)
        if match:
            hosts.append(match.group(1))
    except Exception:
        pass
    hosts.extend(("127.0.0.1", "192.168.1.1"))
    return list(dict.fromkeys(host for host in hosts if host))


def _dns_probe(domain: str = PROBE_DOMAIN, timeout: float = 12.0, *, qtype: int = 1, hosts=None, tcp=False) -> dict[str, Any]:
    started = time.monotonic()
    deadline = started + max(1.0, float(timeout or 0))
    labels = [label.encode("ascii") for label in domain.strip(".").split(".") if label]
    qname = b"".join(bytes([len(label)]) + label for label in labels) + b"\0"
    attempts = 0
    last_error = "timeout"
    while attempts < 4 and time.monotonic() < deadline:
        attempts += 1
        txid = random.randint(0, 65535)
        packet = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0) + qname + struct.pack("!HH", qtype, 1)
        for host in hosts or _local_probe_hosts():
            if time.monotonic() >= deadline:
                break
            try:
                remaining = min(1.4, max(0.2, deadline - time.monotonic()))
                if tcp:
                    with socket.create_connection((host, 53), timeout=remaining) as sock, sock.makefile("rb") as stream:
                        sock.sendall(struct.pack("!H", len(packet)) + packet)
                        prefix = stream.read(2)
                        data = stream.read(struct.unpack("!H", prefix)[0]) if len(prefix) == 2 else b""
                else:
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                        sock.settimeout(remaining)
                        sock.sendto(packet, (host, 53))
                        data, _peer = sock.recvfrom(4096)
                if len(data) < 12:
                    last_error = "короткий DNS-ответ"
                    continue
                rid, flags, _qd, answers, _ns, _ar = struct.unpack("!HHHHHH", data[:12])
                rcode = flags & 0x000F
                if rid == txid and rcode == 0 and answers > 0:
                    return {
                        "ok": True,
                        "answers": answers,
                        "rcode": rcode,
                        "attempts": attempts,
                        "latency_ms": round((time.monotonic() - started) * 1000),
                    }
                last_error = f"некорректный DNS-ответ (rcode={rcode}, answers={answers})"
            except Exception as exc:
                last_error = str(exc)
        if attempts < 4:
            time.sleep(min(0.45, max(0.0, deadline - time.monotonic())))
    return {
        "ok": False,
        "error": last_error,
        "attempts": attempts,
        "latency_ms": round((time.monotonic() - started) * 1000),
    }


def _validation_ok(log: str) -> bool:
    match = re.search(r"\[exit code:\s*(-?\d+)\]", str(log or ""))
    return bool(match and int(match.group(1)) == 0)


def _snapshot_original(ui_state_dir: str, config_file: str, text: str) -> str:
    txid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    directory = os.path.join(_state_dir(ui_state_dir, config_file), "transactions", txid)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, "config.before.yaml")
    _atomic_write_text(path, text)
    return path


def get_status(*, config_file: str, ui_state_dir: str = "") -> dict[str, Any]:
    text = _read_text(config_file, "") or ""
    state = _load_state(ui_state_dir, config_file)
    override, override_detail = _dns_override_status()
    firmware_dns_policy = _cached_dns_policy()
    core = resolve_running_core_for_status(core_runtime().running) or ""
    has_begin = MANAGED_BEGIN in text
    has_end = MANAGED_END in text
    dns_runtime = _dns_runtime_config(text)
    geodata = _geodata_runtime_config(text)
    has_dns = bool(dns_runtime["present"])
    managed = bool(has_begin and has_end and has_dns)
    applied_hash = str(state.get("applied_sha256") or "")
    exact = bool(managed and applied_hash and _sha256(text) == applied_hash)
    applied_dns_hash = str(state.get("applied_dns_sha256") or "")
    dns_section = _top_level_section(text, "dns")
    dns_block_changed = (
        _sha256(dns_section[2]) != applied_dns_hash if applied_dns_hash and dns_section else None
    )
    # ``exact`` answers whether an automatic rollback is safe.  It must not be
    # used to decide whether DNS is actually configured: a manual save or YAML
    # formatter can remove the managed comments while preserving a working DNS
    # block.  Keep those two concepts separate.
    # Runtime ownership is a property of the live DNS listener and Keenetic's
    # switch, not of our transaction marker.  This also lets the panel and the
    # shared guard help with a fully user-authored Mihomo DNS section.
    enabled = bool(
        core == "mihomo"
        and dns_runtime["listener_configured"]
        and override is True
    )
    state_matches = bool(exact or (state.get("from_profile") and applied_hash and _sha256(text) == applied_hash))
    tampered = bool(state and not state_matches)
    partial = bool(has_begin != has_end or (state and (has_begin or has_end) and not exact))
    group = str(state.get("proxy_group") or "") if exact else str(_select_proxy_group(text) or "")
    mode = str(state.get("mode") or dns_runtime.get("mode") or "redir-host").strip().lower()
    state_fake_ip = state.get("fake_ip") if isinstance(state.get("fake_ip"), dict) else {}
    try:
        dns_options = _normalize_dns_options(
            state.get("dns_options") if isinstance(state.get("dns_options"), dict) else None,
            mode=mode,
        )
    except MihomoDnsError:
        # A stale state file must not make the status endpoint unusable.  The
        # next enable starts from the safe defaults and writes a fresh state.
        dns_options = _normalize_dns_options(mode=mode)
    state_dns_selector = state.get("dns_selector") if isinstance(state.get("dns_selector"), dict) else {}
    dns_selector_requested = bool(state_dns_selector.get("enabled"))
    dns_selector_present = DNS_SELECTOR_NAME in _proxy_groups(text)
    dns_selector_enabled = bool(dns_selector_requested and dns_selector_present)
    dns_selector_conflict = bool(dns_selector_present and not dns_selector_requested)
    release_record = read_release(config_file=config_file, ui_state_dir=ui_state_dir)
    fake_ip_range = str(
        state_fake_ip.get("range")
        or dns_runtime.get("fake_ip_range")
        or DEFAULT_FAKE_IP_RANGE
    )
    fake_ip_route = _fake_ip_route_info(text, fake_ip_range)
    fake_ip_repair = _fake_ip_repair_status(fake_ip_route)
    # A user may remove the complete managed block manually.  If Keenetic's
    # DNS override is already off, never restore the old snapshot over those
    # unrelated edits; offer a metadata-only recovery instead.
    can_recover = bool(
        state
        and tampered
        and not has_dns
        and not has_begin
        and not has_end
        and override is False
    )
    # Once the current file differs from our applied hash, restoring the old
    # full snapshot could erase legitimate user work.  Offer a soft release
    # instead: retain the DNS mapping, park it with ``enable: false`` and hand
    # port 53 back to KeeneticOS.  The same escape hatch is useful for a DNS
    # mapping that was authored without the assistant and has no state file.
    can_release = bool(
        override is True
        and not state_matches
        and (
            bool(state)
            or (core in {"", "mihomo"} and bool(dns_runtime["listener_configured"]))
        )
    )
    # A user-initiated soft release deliberately keeps the DNS mapping in the
    # file with only ``enable: false``.  It is safe to bring that same mapping
    # back without rebuilding a preset or deleting the user's comments/edits.
    can_reenable = bool(
        release_record
        and release_record.get("source") == "user"
        and has_dns
        and not dns_runtime["listener_configured"]
        and override is False
        and core == "mihomo"
    )
    can_use_config_dns = bool(
        not state and not has_begin and not has_end and core == "mihomo"
        and override is False and not dns_runtime["listener_configured"] and has_config_nameservers(text)
    )
    blockers: list[str] = []
    if not enabled and not state and not can_reenable and not can_use_config_dns:
        if core != "mihomo":
            blockers.append("Однокнопочная настройка доступна только при активном ядре Mihomo.")
        if has_dns:
            blockers.append(
                "В config.yaml уже есть раздел dns. Его можно сохранить как снимок и заменить пресетом панели."
                if override is False and not dns_runtime["listener_configured"]
                else "В config.yaml уже есть раздел dns; сначала верните DNS Keenetic, затем выберите пресет панели."
            )
        if not group:
            blockers.append("Не найдена proxy-группа для защищённых DNS-запросов.")
        if override is None:
            blockers.append("Не удалось прочитать DNS override Keenetic: " + override_detail)
    if tampered and can_release:
        changed_part = (
            "Раздел dns изменён" if dns_block_changed is True
            else "config.yaml изменён, раздел dns не менялся" if dns_block_changed is False
            else "config.yaml изменён"
        )
        blockers.append(
            f"{changed_part} после включения DNS; полный снимок не будет восстановлен, "
            "чтобы сохранить новые правки. Можно вернуть DNS прошивке Keenetic, затем применить пресет панели."
        )
    elif tampered and not can_recover and not can_reenable:
        blockers.append("Конфигурация изменена после включения DNS; автоматическое восстановление остановлено.")
    elif can_recover:
        blockers.append("DNS-блок уже удалён вручную, а DNS override Keenetic выключен; текущий config.yaml можно сохранить без возврата старого снимка.")
    if can_reenable:
        blockers.append(
            "Сохранённый пользовательский DNS-блок отключён. Его можно включить обратно без удаления "
            "комментариев и ручных правок."
        )
    if enabled and not state:
        blockers.append(
            "Обнаружен пользовательский DNS Mihomo на порту 53. Полного снимка нет; "
            "панель может сохранить блок и вернуть DNS прошивке Keenetic."
        )
    if partial and not state and not can_reenable:
        blockers.append("Обнаружен неполный служебный DNS-блок.")
    can_disable = bool(state and state_matches)
    can_reconfigure = bool(enabled and exact and state and not state.get("preserved_user_config"))
    can_enable = bool(
        not can_reenable
        and not state
        and not has_dns
        and not has_begin
        and not has_end
        and core == "mihomo"
        and group
        and override is not None
    )
    can_clear_dns = bool(
        has_dns
        and sum(match.group("key") == "dns" for match in _TOP_LEVEL_KEY_RE.finditer(text)) == 1
        and has_begin == has_end
        and override is False
        and not dns_runtime["listener_configured"]
        and core == "mihomo"
    )
    can_replace_dns = bool(can_clear_dns and not state and not partial and group)
    dns_diagnostics = diagnose_dns_runtime(
        text,
        config_file=config_file,
        ui_state_dir=ui_state_dir,
        firmware_policy=firmware_dns_policy,
        dns_override=override,
        active_core=core,
    )
    return {
        "ok": True,
        "enabled": enabled,
        "prepared": exact,
        "partial": partial,
        "tampered": tampered,
        "dns_block_changed": dns_block_changed,
        "can_recover": can_recover,
        "can_release": can_release,
        "can_reenable": can_reenable,
        "can_use_config_dns": can_use_config_dns,
        "can_enable": can_enable,
        "can_clear_dns": can_clear_dns,
        "can_replace_dns": can_replace_dns,
        "can_disable": can_disable,
        "can_reconfigure": can_reconfigure,
        "active_core": core,
        "proxy_group": group or None,
        "proxy_groups": _proxy_groups(text),
        "dns_override": override,
        "keenetic_dns_policy": firmware_dns_policy,
        "dns_present": has_dns,
        "dns_enabled": bool(dns_runtime["enabled"]),
        "dns_uses_profile": bool(state.get("from_profile")),
        "dns_listener_configured": bool(dns_runtime["listener_configured"]),
        "listen": str(dns_runtime["listen"] or DNS_LISTEN),
        "mode": mode if mode in DNS_MODES else "redir-host",
        "fake_ip": state_fake_ip or None,
        "rule_providers": state.get("rule_providers") if isinstance(state.get("rule_providers"), list) else [],
        "mobile_bs": bool(state.get("mobile_bs")),
        "dns_options": dns_options,
        "prefer_h3": bool(dns_diagnostics.get("prefer_h3")),
        "dns_diagnostics": dns_diagnostics,
        # Keep the boolean for API compatibility. Unlike the old value it is
        # true for TProxy only after the selected CIDR reaches the live target.
        "fake_ip_available": bool(fake_ip_route["available"]),
        "fake_ip_route": fake_ip_route,
        "fake_ip_repair": fake_ip_repair,
        "dns_selector": {
            "enabled": dns_selector_enabled,
            "name": DNS_SELECTOR_NAME,
            "icon": DNS_SELECTOR_ICON,
            "upstream": str(state_dns_selector.get("upstream") or group or ""),
            "can_create": not dns_selector_present,
            "conflict": dns_selector_conflict,
            "missing": bool(dns_selector_requested and not dns_selector_present),
        },
        "geodata": geodata,
        "blockers": blockers,
        # The port-53 guard is shared with DNS-over-VLESS, so this window says
        # the same things about it that the Xray one does.
        "watchdog": read_release(config_file=config_file, ui_state_dir=ui_state_dir),
        "safety": {
            "preflight": True,
            "backup": True,
            "rollback": True,
            "dns_probe": True,
            "routed_doh": True,
        },
    }


def _release_current_dns(
    *,
    config_file: str,
    ui_state_dir: str,
    validate_config: Callable[..., str],
    save_config: Callable[[str], Any],
    restart_xkeen: Callable[..., Any],
) -> dict[str, Any]:
    """Park the current DNS mapping and return port 53 to KeeneticOS.

    This is deliberately different from restoring the assistant's snapshot.
    It is used only when the file is user-owned or was edited after activation,
    so every setting except the top-level ``dns.enable`` value is retained.
    """

    current = _read_text(config_file, "") or ""
    state = _load_state(ui_state_dir, config_file)
    runtime = _dns_runtime_config(current)
    parked, changed = _with_dns_disabled(current)
    if runtime.get("listener_configured") and not changed:
        raise MihomoDnsError(
            "Пользовательский DNS-блок нельзя безопасно отключить автоматически; "
            "задайте dns.enable: false и повторите возврат DNS Keenetic.",
            code="dns_soft_release_unsupported",
        )
    if changed:
        validation = validate_config(new_content=parked) or ""
        if not _validation_ok(validation):
            raise MihomoDnsError(
                "Mihomo не подтвердил конфигурацию с отключённым DNS; текущий файл не изменён.",
                code="dns_soft_release_preflight_failed",
                details=validation[-4000:],
            )

    backup = None
    saved = False
    override_changed = False
    dns_policy = state.get("original_dns_policy")
    restart_ok = True
    try:
        if changed:
            backup = save_config(parked)
            saved = True
            # Mihomo must reread ``enable: false`` and let go of the socket;
            # toggling dns-override alone cannot disable its listener.
            try:
                restart_ok = bool(restart_xkeen(source="mihomo-dns-soft-release"))
            except Exception:
                restart_ok = False
            if not restart_ok:
                raise MihomoDnsError(
                    "Mihomo не перезапустился с отключённым DNS; возврат прошивке отменён.",
                    code="dns_soft_release_restart_failed",
                )
        _set_dns_override(False)
        override_changed = True
        if not _wait_for_port_53(should_be_free=False):
            raise MihomoDnsError(
                "Системный DNS Keenetic не занял порт 53.",
                code="firmware_dns_failed",
            )
        _remove_mihomo_dns_capture()
        # The assistant also changes Keenetic's transit/provider DNS policy.
        # Restore those switches after the firmware has reclaimed :53 so a
        # soft release does not leave the router ignoring all WAN resolvers.
        if isinstance(dns_policy, dict):
            _restore_keenetic_dns_policy(dns_policy)
    except Exception as exc:
        # An explicit button remains transactional.  If the firmware cannot
        # take over, put the active user config and override back as they were.
        rollback_errors: list[str] = []
        if saved:
            try:
                save_config(current)
            except Exception as rollback_exc:  # noqa: BLE001
                rollback_errors.append(str(rollback_exc))
        if isinstance(dns_policy, dict):
            try:
                _configure_keenetic_dns_for_mihomo(dns_policy)
            except Exception as rollback_exc:  # noqa: BLE001
                rollback_errors.append(str(rollback_exc))
        if override_changed:
            try:
                _set_dns_override(True)
            except Exception as rollback_exc:  # noqa: BLE001
                rollback_errors.append(str(rollback_exc))
        if saved:
            try:
                restart_xkeen(source="mihomo-dns-soft-release-rollback")
            except Exception as rollback_exc:  # noqa: BLE001
                rollback_errors.append(str(rollback_exc))
        try:
            _MIHOMO_DNS_CAPTURE_STATE["active"] = True
            _ensure_mihomo_dns_capture()
        except Exception as rollback_exc:  # noqa: BLE001
            rollback_errors.append(str(rollback_exc))
        if isinstance(exc, MihomoDnsError):
            if rollback_errors:
                exc.details = {"cause": exc.details, "rollback": rollback_errors}
            raise
        raise MihomoDnsError(
            "Не удалось вернуть DNS прошивке; текущая конфигурация восстановлена.",
            code="dns_soft_release_failed",
            details={"cause": str(exc), "rollback": rollback_errors},
        ) from exc

    _clear_state(ui_state_dir, config_file)
    _MIHOMO_DNS_CAPTURE_STATE.update({"active": False, "at": 0.0})
    released = {
        "released_at": int(time.time()),
        "source": "user",
        "reason": "DNS возвращён прошивке Keenetic без восстановления старого снимка.",
        "dns_block_preserved": bool(runtime.get("present")),
        "proxy_group": str(state.get("proxy_group") or _select_proxy_group(current) or "") or None,
        "mode": str(runtime.get("mode") or state.get("mode") or "redir-host"),
        "steps": [
            "dns_disabled_in_place" if changed else "dns_listener_absent",
            "core_restarted" if restart_ok else "core_restart_failed",
            "dns_override_disabled",
            *(["dns_policy_restored"] if isinstance(dns_policy, dict) else []),
        ],
    }
    _record_release(ui_state_dir, config_file, released)
    return {
        "ok": True,
        "enabled": False,
        "released": True,
        "preserved_current": True,
        "dns_block_preserved": bool(runtime.get("present")),
        "dns_disabled": changed,
        "dns_override": False,
        "core_restarted": restart_ok,
        "backup": str(getattr(backup, "filename", "") or "") or None,
    }


def _resume_preserved_dns(
    *,
    current: str,
    config_file: str,
    ui_state_dir: str,
    validate_config: Callable[..., str],
    save_config: Callable[[str], Any],
    restart_xkeen: Callable[..., Any],
    from_config: bool = False,
) -> dict[str, Any]:
    """Bring back a DNS mapping parked by the user without rebuilding it."""

    runtime = _dns_runtime_config(current)
    mode_fallback = False
    if from_config:
        _check_profile_dns_upstreams(_yaml_section(current, "dns"))
        mode = runtime["mode"] if runtime["mode"] in DNS_MODES else "redir-host"
        if mode == "fake-ip":
            ip_range = runtime["fake_ip_range"] or DEFAULT_FAKE_IP_RANGE
            try:
                _normalize_fake_ip_options({"range": ip_range})
                route_available = _fake_ip_route_available(current, ip_range)
            except MihomoDnsError:
                route_available = False
            if not route_available:
                mode = "redir-host"
                mode_fallback = True
        prepared = _with_dns_listener(current, mode)
        runtime = _dns_runtime_config(prepared)
    else:
        prepared, changed = _with_dns_enabled(current)
        if not runtime.get("present") or not changed:
            raise MihomoDnsError(
                "Сохранённый DNS-блок уже включён или отсутствует.",
                code="dns_reenable_unavailable",
            )
        runtime = _dns_runtime_config(prepared)
    validation = validate_config(new_content=prepared) or ""
    if not _validation_ok(validation):
        raise MihomoDnsError(
            "Mihomo не подтвердил сохранённый DNS-блок; файл не изменён.",
            code="dns_reenable_preflight_failed",
            details=validation[-4000:],
        )
    if not _mihomo_selected_for_restart():
        raise MihomoDnsError(
            "XKeen сейчас настроен на другое ядро; DNS Mihomo не включён.",
            code="active_core_changed",
        )

    original_override, override_detail = _dns_override_status()
    if original_override is not False:
        raise MihomoDnsError(
            "DNS override Keenetic уже изменился; сначала проверьте состояние DNS роутера.",
            code="dns_reenable_override_changed",
            details=override_detail,
        )
    original_dns_policy = _capture_dns_policy()
    snapshot = _snapshot_original(ui_state_dir, config_file, current)
    backup = None
    saved = False
    override_changed = False
    dns_policy_changed = False
    capture_attempted = False
    try:
        backup = save_config(prepared)
        saved = True
        dns_policy_changed = original_dns_policy is not None
        _configure_keenetic_dns_for_mihomo(original_dns_policy)
        override_changed = True
        _set_dns_override(True)
        if not _wait_for_port_53(should_be_free=True):
            raise MihomoDnsError(
                "Keenetic не освободил порт 53 для сохранённого DNS.",
                code="dns_port_busy",
            )
        if not bool(restart_xkeen(source="mihomo-dns-reenable")):
            raise MihomoDnsError(
                "Mihomo не запустился с сохранённым DNS-блоком.",
                code="mihomo_restart_failed",
            )
        if not _wait_for_mihomo() or not _wait_for_port_53(should_be_free=False):
            raise MihomoDnsError(
                "Сохранённый DNS-слушатель Mihomo не запустился на порту 53.",
                code="dns_listener_failed",
            )
        if from_config and runtime["mode"] == "fake-ip":
            route = _wait_for_fake_ip_route(prepared, runtime["fake_ip_range"] or DEFAULT_FAKE_IP_RANGE)
            if not route["available"]:
                raise MihomoDnsError("После запуска Mihomo маршрут Fake-IP не подтверждён.",
                                     code="fake_ip_route_unverified", details=route)
        capture_attempted = True
        capture_result = _ensure_mihomo_dns_capture()
        _MIHOMO_DNS_CAPTURE_STATE["active"] = bool(capture_result.get("ok"))
        # Fake-IP can synthesize an A answer without reaching the provider.
        probe = _dns_probe(qtype=DNS_TYPE_MX) if from_config and runtime["mode"] == "fake-ip" else _dns_probe()
        if not probe.get("ok"):
            raise MihomoDnsError(
                "Mihomo запущен, но сохранённый защищённый DNS не ответил.",
                code="dns_probe_failed",
                details=probe,
            )

        group = None if from_config else str(_select_proxy_group(current) or "").strip() or None
        normalized_mode = str(runtime.get("mode") or "redir-host").strip().lower()
        next_state = {
            "enabled": True,
            "created_at": int(time.time()),
            "config_file": os.path.abspath(config_file),
            "original_config": snapshot,
            "original_sha256": _sha256(current),
            "applied_sha256": _sha256(prepared),
            "applied_dns_sha256": _sha256(_top_level_section(prepared, "dns")[2]),
            "from_profile": from_config,
            "original_dns_override": original_override,
            "original_dns_policy": original_dns_policy,
            "dns_capture": bool(capture_result.get("ok")),
            "proxy_group": group,
            "listen": str(runtime.get("listen") or DNS_LISTEN),
            "mode": normalized_mode if normalized_mode in DNS_MODES else "redir-host",
            "fake_ip": None,
            "prefer_h3": bool(runtime.get("prefer_h3")),
            "dns_options": _normalize_dns_options(mode=normalized_mode),
            "preserved_user_config": True,
        }
        _save_state(ui_state_dir, config_file, next_state)
        _clear_release(ui_state_dir, config_file)
        return {
            "ok": True,
            "enabled": True,
            "reenabled": True,
            "preserved_current": True,
            "mode_fallback": mode_fallback,
            "proxy_group": group,
            "listen": str(runtime.get("listen") or DNS_LISTEN),
            "mode": normalized_mode if normalized_mode in DNS_MODES else "redir-host",
            "dns_override": True,
            "probe": probe,
            "backup": str(getattr(backup, "filename", "") or "") or None,
        }
    except Exception as exc:
        rollback_errors: list[str] = []
        if capture_attempted:
            try:
                _remove_mihomo_dns_capture()
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        if saved:
            try:
                save_config(current)
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        if dns_policy_changed:
            try:
                _restore_keenetic_dns_policy(original_dns_policy)
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        if override_changed:
            try:
                _set_dns_override(False)
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        if saved:
            try:
                restart_xkeen(source="mihomo-dns-reenable-rollback")
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        _clear_state(ui_state_dir, config_file)
        _MIHOMO_DNS_CAPTURE_STATE.update({"active": False, "at": 0.0})
        if isinstance(exc, MihomoDnsError):
            if rollback_errors:
                exc.details = {"cause": exc.details, "rollback": rollback_errors}
            exc.rolled_back = bool(saved or override_changed)
            raise
        raise MihomoDnsError(
            "Не удалось снова включить сохранённый DNS; прежний конфиг восстановлен.",
            code="dns_reenable_failed",
            details={"cause": str(exc), "rollback": rollback_errors},
            rolled_back=bool(saved or override_changed),
        ) from exc


def _reconfigure_managed_dns(
    *,
    current: str,
    state: dict[str, Any],
    status: dict[str, Any],
    config_file: str,
    ui_state_dir: str,
    validate_config: Callable[..., str],
    save_config: Callable[[str], Any],
    restart_xkeen: Callable[..., Any],
    mode: str,
    fake_ip: Any,
    geodata: bool,
    rule_providers: Any,
    proxy_group: Optional[str],
    dns_selector: bool,
    dns_options: Any,
    upstreams: Any,
    local_resolvers: Any,
    local_resolver: Any,
    local_domains: Any,
    direct_resolvers: Any,
    direct_resolver: Any,
    direct_domains: Any,
    mobile_bs: bool,
    prefer_h3: Optional[bool],
    repair_legacy_exclusion: bool,
) -> dict[str, Any]:
    """Rebuild an exact managed profile without losing its original snapshot."""

    if not status.get("can_reconfigure") or not state:
        raise MihomoDnsError(
            "Активный DNS-профиль нельзя безопасно перенастроить.",
            code="reconfigure_blocked",
            details=status.get("blockers"),
        )
    original_path = str(state.get("original_config") or "")
    original = _read_text(original_path, None)
    if original is None or _sha256(original) != str(state.get("original_sha256") or ""):
        raise MihomoDnsError(
            "Снимок исходной конфигурации повреждён; перенастройка остановлена.",
            code="snapshot_invalid",
        )

    normalized_mode = _normalize_mode(mode)
    fake_options = (
        _normalize_fake_ip_options(fake_ip, config_text=current)
        if normalized_mode == "fake-ip"
        else None
    )
    repair_plan = None
    repair_result = None
    if fake_options is not None:
        route = _fake_ip_route_info(current, fake_options["range"])
        if not route.get("available"):
            repair = _fake_ip_repair_status(route)
            if repair.get("needed") and repair_legacy_exclusion is True:
                if not repair.get("can_repair"):
                    raise MihomoDnsError(
                        str(repair.get("message") or "Стартовый скрипт XKeen нельзя исправить автоматически."),
                        code=str(repair.get("code") or "fake_ip_repair_unavailable"),
                        details=repair,
                    )
                repair_plan = _legacy_xkeen_repair_plan(str(repair.get("script") or ""))
            else:
                code = (
                    "fake_ip_repair_confirmation_required"
                    if repair.get("needed") and repair.get("can_repair")
                    else (
                        "fake_ip_firewall_excluded"
                        if route.get("confidence") == "blocked"
                        else "fake_ip_route_unverified"
                    )
                )
                raise MihomoDnsError(
                    (
                        "Подтвердите исправление устаревшего исключения XKeen и включение Fake-IP."
                        if code == "fake_ip_repair_confirmation_required"
                        else str(route.get("message") or "Маршрут Fake-IP не подтверждён.")
                    ),
                    code=code,
                    details={"route": route, "repair": repair} if code == "fake_ip_repair_confirmation_required" else route,
                )

    effective_prefer_h3 = (
        bool(_dns_runtime_config(current).get("prefer_h3"))
        if prefer_h3 is None
        else bool(prefer_h3)
    )
    prepared, group = build_enabled_config(
        original,
        str(proxy_group or status.get("proxy_group") or ""),
        mode=normalized_mode,
        fake_ip=fake_ip,
        geodata=geodata,
        rule_providers=rule_providers,
        dns_selector=dns_selector is True,
        dns_options=dns_options,
        upstreams=upstreams,
        local_resolvers=local_resolvers,
        local_resolver=local_resolver,
        local_domains=local_domains,
        direct_resolvers=direct_resolvers,
        direct_resolver=direct_resolver,
        direct_domains=direct_domains,
        mobile_bs=mobile_bs,
        prefer_h3=effective_prefer_h3,
    )
    validation = validate_config(new_content=prepared) or ""
    if not _validation_ok(validation):
        raise MihomoDnsError(
            "Mihomo не подтвердил обновлённую конфигурацию; ничего не изменено.",
            code="mihomo_preflight_failed",
            details=validation[-4000:],
        )
    if not _mihomo_selected_for_restart():
        raise MihomoDnsError(
            "XKeen сейчас настроен на другое ядро; DNS Mihomo не изменён.",
            code="active_core_changed",
        )

    backup = None
    saved = False
    repair_applied = False
    try:
        if repair_plan is not None:
            repair_result = _apply_legacy_xkeen_repair(
                repair_plan,
                ui_state_dir=ui_state_dir,
                config_file=config_file,
            )
            repair_applied = True
            if not bool(restart_xkeen(source="mihomo-dns-fake-ip-repair")):
                raise MihomoDnsError(
                    "XKeen не перезапустился после исправления исключения Fake-IP.",
                    code="fake_ip_repair_restart_failed",
                    details=repair_result,
                )
            repaired_route = _wait_for_fake_ip_route(current, fake_options["range"])
            if not repaired_route.get("available"):
                raise MihomoDnsError(
                    str(repaired_route.get("message") or "После исправления маршрут Fake-IP не появился."),
                    code="fake_ip_repair_route_failed",
                    details={"repair": repair_result, "route": repaired_route},
                )

        backup = save_config(prepared)
        saved = True
        if not bool(restart_xkeen(source="mihomo-dns-reconfigure")):
            raise MihomoDnsError(
                "Mihomo не запустился с обновлённой DNS-конфигурацией.",
                code="mihomo_restart_failed",
            )
        if not _wait_for_mihomo() or not _wait_for_port_53(should_be_free=False):
            raise MihomoDnsError(
                "Обновлённый DNS-слушатель Mihomo не запустился на порту 53.",
                code="dns_listener_failed",
            )
        applied_route = None
        if fake_options is not None:
            applied_route = _wait_for_fake_ip_route(prepared, fake_options["range"])
            if not applied_route.get("available"):
                raise MihomoDnsError(
                    str(applied_route.get("message") or "После перезапуска маршрут Fake-IP не подтверждён."),
                    code=(
                        "fake_ip_firewall_excluded"
                        if applied_route.get("confidence") == "blocked"
                        else "fake_ip_route_unverified"
                    ),
                    details=applied_route,
                )
        capture_result = _ensure_mihomo_dns_capture()
        capture_applied = bool(capture_result.get("ok"))
        _MIHOMO_DNS_CAPTURE_STATE["active"] = capture_applied
        probe = _dns_probe()
        if not probe.get("ok"):
            raise MihomoDnsError(
                "Mihomo запущен, но обновлённый защищённый DNS не ответил.",
                code="dns_probe_failed",
                details=probe,
            )

        normalized_options = _normalize_dns_options({
            "tunnel": upstreams,
            "local_resolvers": local_resolvers if local_resolvers is not None else local_resolver,
            "local_domains": local_domains,
            "direct_resolvers": direct_resolvers if direct_resolvers is not None else direct_resolver,
            "direct_domains": direct_domains,
        } if any(value is not None for value in (
            upstreams,
            local_resolvers,
            local_resolver,
            local_domains,
            direct_resolvers,
            direct_resolver,
            direct_domains,
        )) else dns_options, mode=normalized_mode)
        next_state = dict(state)
        next_state.update({
            "enabled": True,
            "updated_at": int(time.time()),
            "applied_sha256": _sha256(prepared),
            "applied_dns_sha256": _sha256(_top_level_section(prepared, "dns")[2]),
            "dns_capture": capture_applied,
            "proxy_group": group,
            "listen": DNS_LISTEN,
            "mode": normalized_mode,
            "fake_ip": ({k: v for k, v in fake_options.items() if k != "network"} if fake_options else None),
            "dns_selector": {
                "enabled": True,
                "name": DNS_SELECTOR_NAME,
                "upstream": group,
            } if dns_selector is True else None,
            "rule_providers": _normalize_domain_rule_providers(rule_providers) if normalized_mode == "fake-ip" and not geodata else [],
            "mobile_bs": bool(mobile_bs),
            "dns_options": normalized_options,
            "xkeen_repair": repair_result or state.get("xkeen_repair"),
        })
        _save_state(ui_state_dir, config_file, next_state)
        _clear_release(ui_state_dir, config_file)
        return {
            "ok": True,
            "enabled": True,
            "reconfigured": True,
            "proxy_group": group,
            "listen": DNS_LISTEN,
            "mode": normalized_mode,
            "fake_ip": next_state["fake_ip"],
            "fake_ip_route": applied_route,
            "dns_selector": next_state["dns_selector"],
            "rule_providers": next_state["rule_providers"],
            "mobile_bs": bool(mobile_bs),
            "dns_options": normalized_options,
            "backup": str(getattr(backup, "filename", "") or "") or None,
            "probe": probe,
        }
    except Exception as exc:
        rollback_errors: list[str] = []
        if saved:
            try:
                save_config(current)
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        if repair_applied and repair_plan is not None:
            try:
                _restore_legacy_xkeen_repair(repair_plan)
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        if saved or repair_applied:
            try:
                restart_xkeen(source="mihomo-dns-reconfigure-rollback")
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        if state.get("dns_capture"):
            try:
                _MIHOMO_DNS_CAPTURE_STATE["active"] = True
                _ensure_mihomo_dns_capture()
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        if isinstance(exc, MihomoDnsError):
            exc.rolled_back = bool(saved or repair_applied)
            if rollback_errors:
                exc.details = {"cause": exc.details, "rollback": rollback_errors}
            raise
        raise MihomoDnsError(
            "Не удалось обновить DNS Mihomo; предыдущая конфигурация восстановлена.",
            code="reconfigure_failed",
            details={"cause": str(exc), "rollback": rollback_errors},
            rolled_back=bool(saved or repair_applied),
        ) from exc


def apply_action(
    action: str,
    *,
    config_file: str,
    ui_state_dir: str,
    validate_config: Callable[..., str],
    save_config: Callable[[str], Any],
    restart_xkeen: Callable[..., Any],
    mode: str = "redir-host",
    fake_ip: Any = None,
    geodata: bool = False,
    rule_providers: Any = None,
    proxy_group: Optional[str] = None,
    dns_selector: bool = False,
    dns_options: Any = None,
    upstreams: Any = None,
    local_resolvers: Any = None,
    local_resolver: Any = None,
    local_domains: Any = None,
    direct_resolvers: Any = None,
    direct_resolver: Any = None,
    direct_domains: Any = None,
    mobile_bs: bool = False,
    prefer_h3: Optional[bool] = None,
    repair_legacy_exclusion: bool = False,
    expected_profile: str = "",
) -> dict[str, Any]:
    normalized = str(action or "").strip().lower()
    if normalized not in {"enable", "replace", "clear", "disable", "release", "resume", "reconfigure", "use-config"}:
        raise MihomoDnsError("Неизвестное действие DNS Mihomo.", code="invalid_action")

    from services.mihomo_runtime import CONFIG_LOCK

    with _LOCK, CONFIG_LOCK:
        if expected_profile and Path(config_file).resolve().name != expected_profile:
            raise MihomoDnsError("Активный профиль изменился. DNS профиля не применён.",
                                 code="dns_profile_changed")
        status = get_status(config_file=config_file, ui_state_dir=ui_state_dir)
        current = _read_text(config_file, "") or ""
        state = _load_state(ui_state_dir, config_file)
        # ``get_status`` above may have used an older running-config snapshot;
        # the transaction must capture the firmware state from this operation,
        # not reuse data left by a previous panel request.
        _RUNNING_CONFIG_CACHE.clear()
        original_override, _detail = _dns_override_status()

        if normalized == "clear":
            if not status.get("can_clear_dns") or original_override is not False:
                raise MihomoDnsError("Раздел dns нельзя безопасно очистить в текущем состоянии.", code="dns_clear_blocked")
            prepared = _without_dns_section(current)
            validation = validate_config(new_content=prepared) or ""
            if not _validation_ok(validation):
                raise MihomoDnsError(
                    "Mihomo не подтвердил конфигурацию без DNS; текущий файл не изменён.",
                    code="dns_clear_preflight_failed",
                    details=validation[-4000:],
                )
            backup = save_config(prepared)
            try:
                if not bool(restart_xkeen(source="mihomo-dns-clear")) or not _wait_for_mihomo():
                    raise MihomoDnsError("Mihomo не запустился после очистки DNS.", code="dns_clear_restart_failed")
                if not _wait_for_port_53(should_be_free=False):
                    raise MihomoDnsError("DNS Keenetic не отвечает на порту 53 после очистки.", code="dns_clear_firmware_failed")
                _remove_mihomo_dns_capture()
            except Exception as exc:
                rollback_errors: list[str] = []
                try:
                    save_config(current)
                    restart_xkeen(source="mihomo-dns-clear-rollback")
                except Exception as rollback_exc:  # noqa: BLE001
                    rollback_errors.append(str(rollback_exc))
                if isinstance(exc, MihomoDnsError):
                    exc.rolled_back = True
                    if rollback_errors:
                        exc.details = {"rollback": rollback_errors}
                    raise
                raise MihomoDnsError(
                    "Не удалось очистить DNS; прежний config.yaml восстановлен.",
                    code="dns_clear_failed",
                    details={"cause": str(exc), "rollback": rollback_errors},
                    rolled_back=True,
                ) from exc
            _clear_state(ui_state_dir, config_file)
            _clear_release(ui_state_dir, config_file)
            return {"ok": True, "enabled": False, "dns_cleared": True, "backup": str(getattr(backup, "filename", "") or "") or None}

        if normalized == "reconfigure":
            return _reconfigure_managed_dns(
                current=current,
                state=state,
                status=status,
                config_file=config_file,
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
                upstreams=upstreams,
                local_resolvers=local_resolvers,
                local_resolver=local_resolver,
                local_domains=local_domains,
                direct_resolvers=direct_resolvers,
                direct_resolver=direct_resolver,
                direct_domains=direct_domains,
                mobile_bs=mobile_bs,
                prefer_h3=prefer_h3,
                repair_legacy_exclusion=repair_legacy_exclusion,
            )

        if normalized == "use-config" and status.get("enabled") and state.get("from_profile"):
            return {"ok": True, "enabled": True, "mode": status["mode"]}

        if normalized in {"resume", "use-config"}:
            from_config = normalized == "use-config"
            if not status.get("can_use_config_dns" if from_config else "can_reenable"):
                raise MihomoDnsError(
                    "Сохранённый DNS-блок нельзя включить в текущей конфигурации.",
                    code="dns_reenable_blocked",
                    details=status.get("blockers"),
                )
            return _resume_preserved_dns(
                current=current,
                config_file=config_file,
                ui_state_dir=ui_state_dir,
                validate_config=validate_config,
                save_config=save_config,
                restart_xkeen=restart_xkeen,
                from_config=from_config,
            )

        if normalized in {"enable", "replace"}:
            if not status.get("can_replace_dns" if normalized == "replace" else "can_enable"):
                raise MihomoDnsError(
                    "Защищённый DNS нельзя включить в текущей конфигурации.",
                    code="enable_blocked",
                    details=status.get("blockers"),
                )
            if normalized == "replace" and original_override is not False:
                raise MihomoDnsError("DNS Keenetic уже переключён; сначала обновите состояние.", code="dns_replace_override_changed")
            source_config = _without_dns_section(current) if normalized == "replace" else current
            normalized_mode = _normalize_mode(mode)
            fake_options = (
                _normalize_fake_ip_options(fake_ip, config_text=source_config)
                if normalized_mode == "fake-ip"
                else None
            )
            repair_plan = None
            repair_result = None
            if fake_options is not None:
                route = _fake_ip_route_info(current, fake_options["range"])
                if not route.get("available"):
                    repair = _fake_ip_repair_status(route)
                    if repair.get("needed") and repair_legacy_exclusion is True:
                        if not repair.get("can_repair"):
                            raise MihomoDnsError(
                                str(repair.get("message") or "Стартовый скрипт XKeen нельзя исправить автоматически."),
                                code=str(repair.get("code") or "fake_ip_repair_unavailable"),
                                details=repair,
                            )
                        repair_plan = _legacy_xkeen_repair_plan(str(repair.get("script") or ""))
                    else:
                        code = (
                            "fake_ip_repair_confirmation_required"
                            if repair.get("needed") and repair.get("can_repair")
                            else (
                                "fake_ip_firewall_excluded"
                                if route.get("confidence") == "blocked"
                                else "fake_ip_route_unverified"
                            )
                        )
                        message = (
                            "Подтвердите исправление устаревшего исключения XKeen и включение Fake-IP."
                            if code == "fake_ip_repair_confirmation_required"
                            else str(route.get("message") or "Маршрут Fake-IP не подтверждён.")
                        )
                        raise MihomoDnsError(
                            message,
                            code=code,
                            details={"route": route, "repair": repair} if code == "fake_ip_repair_confirmation_required" else route,
                        )
            prepared, group = build_enabled_config(
                source_config,
                str(proxy_group or status.get("proxy_group") or ""),
                mode=mode,
                fake_ip=fake_ip,
                geodata=geodata,
                rule_providers=rule_providers,
                dns_selector=dns_selector is True,
                dns_options=dns_options,
                upstreams=upstreams,
                local_resolvers=local_resolvers,
                local_resolver=local_resolver,
                local_domains=local_domains,
                direct_resolvers=direct_resolvers,
                direct_resolver=direct_resolver,
                direct_domains=direct_domains,
                mobile_bs=mobile_bs,
                prefer_h3=prefer_h3,
            )
            validation = validate_config(new_content=prepared) or ""
            if not _validation_ok(validation):
                raise MihomoDnsError(
                    "Mihomo не подтвердил подготовленную конфигурацию; ничего не изменено.",
                    code="mihomo_preflight_failed",
                    details=validation[-4000:],
                )
            snapshot = _snapshot_original(ui_state_dir, config_file, current)
            original_dns_policy = _capture_dns_policy()
            saved = False
            override_changed = False
            dns_policy_changed = False
            dns_capture_attempted = False
            dns_capture_applied = False
            repair_applied = False
            try:
                if repair_plan is not None:
                    repair_result = _apply_legacy_xkeen_repair(
                        repair_plan,
                        ui_state_dir=ui_state_dir,
                        config_file=config_file,
                    )
                    repair_applied = True
                    if not bool(restart_xkeen(source="mihomo-dns-fake-ip-repair")):
                        raise MihomoDnsError(
                            "XKeen не перезапустился после исправления исключения Fake-IP.",
                            code="fake_ip_repair_restart_failed",
                            details=repair_result,
                        )
                    repaired_route = _wait_for_fake_ip_route(current, fake_options["range"])
                    if not repaired_route.get("available"):
                        raise MihomoDnsError(
                            str(repaired_route.get("message") or "После исправления маршрут Fake-IP не появился."),
                            code="fake_ip_repair_route_failed",
                            details={"repair": repair_result, "route": repaired_route},
                        )
                backup = save_config(prepared)
                saved = True
                if not _mihomo_selected_for_restart():
                    raise MihomoDnsError(
                        "XKeen сейчас настроен на другое ядро; DNS Mihomo не применён.",
                        code="active_core_changed",
                    )
                dns_policy_changed = original_dns_policy is not None
                _configure_keenetic_dns_for_mihomo(original_dns_policy)
                # Release the firmware resolver only after its transit and
                # provider-DNS switches are in the desired state.  This
                # avoids a brief window where dns-override can redirect a
                # query into the still-enabled Keenetic interceptor.
                override_changed = original_override is not True
                _set_dns_override(True)
                if not _wait_for_port_53(should_be_free=True):
                    raise MihomoDnsError(
                        "Keenetic не освободил порт 53 для Mihomo.",
                        code="dns_port_busy",
                    )
                if not bool(restart_xkeen(source="mihomo-dns")):
                    raise MihomoDnsError("Mihomo не запустился с новой конфигурацией.", code="mihomo_restart_failed")
                if not _wait_for_mihomo() or not _wait_for_port_53(should_be_free=False):
                    raise MihomoDnsError("DNS-слушатель Mihomo не запустился на порту 53.", code="dns_listener_failed")
                applied_route = None
                if fake_options is not None:
                    applied_route = _wait_for_fake_ip_route(prepared, fake_options["range"])
                    if not applied_route.get("available"):
                        raise MihomoDnsError(
                            str(applied_route.get("message") or "После перезапуска маршрут Fake-IP не подтверждён."),
                            code=(
                                "fake_ip_firewall_excluded"
                                if applied_route.get("confidence") == "blocked"
                                else "fake_ip_route_unverified"
                            ),
                            details=applied_route,
                        )
                # Policy-marked LAN clients are redirected by Keenetic's
                # _NDM_HOTSPOT_DNSREDIR before they can reach port 53.  Put
                # the panel chain first only after Mihomo is listening, so a
                # failed install never leaves a redirect to an empty socket.
                dns_capture_attempted = True
                capture_result = _ensure_mihomo_dns_capture()
                dns_capture_applied = bool(capture_result.get("ok"))
                _MIHOMO_DNS_CAPTURE_STATE["active"] = dns_capture_applied
                probe = _dns_probe()
                if not probe.get("ok"):
                    raise MihomoDnsError(
                        "Mihomo запущен, но защищённый DNS не ответил.",
                        code="dns_probe_failed",
                        details=probe,
                    )
                next_state = {
                    "enabled": True,
                    "created_at": int(time.time()),
                    "config_file": os.path.abspath(config_file),
                    "original_config": snapshot,
                    "original_sha256": _sha256(current),
                    "applied_sha256": _sha256(prepared),
                    "applied_dns_sha256": _sha256(_top_level_section(prepared, "dns")[2]),
                    "original_dns_override": original_override,
                    "original_dns_policy": original_dns_policy,
                    "dns_capture": dns_capture_applied,
                    "proxy_group": group,
                    "listen": DNS_LISTEN,
                    "mode": normalized_mode,
                    "fake_ip": ({k: v for k, v in fake_options.items() if k != "network"} if fake_options else None),
                    "dns_selector": {
                        "enabled": True,
                        "name": DNS_SELECTOR_NAME,
                        "upstream": group,
                    } if dns_selector is True else None,
                    "rule_providers": _normalize_domain_rule_providers(rule_providers) if normalized_mode == "fake-ip" and not geodata else [],
                    "mobile_bs": bool(mobile_bs),
                    "dns_options": _normalize_dns_options({
                        "tunnel": upstreams,
                        "local_resolvers": local_resolvers if local_resolvers is not None else local_resolver,
                        "local_domains": local_domains,
                        "direct_resolvers": direct_resolvers if direct_resolvers is not None else direct_resolver,
                        "direct_domains": direct_domains,
                    } if any(value is not None for value in (upstreams, local_resolvers, local_resolver, local_domains, direct_resolvers, direct_resolver, direct_domains)) else dns_options, mode=normalized_mode),
                    "xkeen_repair": repair_result,
                }
                _save_state(ui_state_dir, config_file, next_state)
                _clear_release(ui_state_dir, config_file)
                return {
                    "ok": True,
                    "enabled": True,
                    "proxy_group": group,
                    "listen": DNS_LISTEN,
                    "mode": normalized_mode,
                    "fake_ip": ({k: v for k, v in fake_options.items() if k != "network"} if fake_options else None),
                    "fake_ip_route": applied_route,
                    "dns_selector": {
                        "enabled": True,
                        "name": DNS_SELECTOR_NAME,
                        "upstream": group,
                    } if dns_selector is True else None,
                    "rule_providers": _normalize_domain_rule_providers(rule_providers) if normalized_mode == "fake-ip" and not geodata else [],
                    "mobile_bs": bool(mobile_bs),
                    "dns_options": _normalize_dns_options({
                        "tunnel": upstreams,
                        "local_resolvers": local_resolvers if local_resolvers is not None else local_resolver,
                        "local_domains": local_domains,
                        "direct_resolvers": direct_resolvers if direct_resolvers is not None else direct_resolver,
                        "direct_domains": direct_domains,
                    } if any(value is not None for value in (upstreams, local_resolvers, local_resolver, local_domains, direct_resolvers, direct_resolver, direct_domains)) else dns_options, mode=normalized_mode),
                    "xkeen_repair": repair_result,
                    "backup": str(getattr(backup, "filename", "") or "") or None,
                    "probe": probe,
                }
            except Exception as exc:
                rollback_errors: list[str] = []
                if dns_capture_attempted:
                    try:
                        _remove_mihomo_dns_capture()
                    except Exception as rollback_exc:
                        rollback_errors.append(str(rollback_exc))
                if saved:
                    try:
                        save_config(current)
                    except Exception as rollback_exc:
                        rollback_errors.append(str(rollback_exc))
                if original_override is not None and (override_changed or original_override is not True):
                    try:
                        _set_dns_override(bool(original_override))
                    except Exception as rollback_exc:
                        rollback_errors.append(str(rollback_exc))
                if dns_policy_changed and original_dns_policy is not None:
                    try:
                        _restore_keenetic_dns_policy(original_dns_policy)
                    except Exception as rollback_exc:
                        rollback_errors.append(str(rollback_exc))
                if repair_applied and repair_plan is not None:
                    try:
                        _restore_legacy_xkeen_repair(repair_plan)
                    except Exception as rollback_exc:
                        rollback_errors.append(str(rollback_exc))
                if saved or repair_applied:
                    try:
                        restart_xkeen(source="mihomo-dns-rollback")
                    except Exception as rollback_exc:
                        rollback_errors.append(str(rollback_exc))
                _clear_state(ui_state_dir, config_file)
                if isinstance(exc, MihomoDnsError):
                    exc.rolled_back = bool(saved or override_changed or repair_applied)
                    if rollback_errors:
                        exc.details = {"cause": exc.details, "rollback": rollback_errors}
                    raise
                raise MihomoDnsError(
                    "Не удалось включить DNS Mihomo; предыдущая конфигурация восстановлена.",
                    code="apply_failed",
                    details={"cause": str(exc), "rollback": rollback_errors},
                    rolled_back=bool(saved or override_changed or repair_applied),
                ) from exc

        if normalized == "release":
            if not status.get("can_release"):
                raise MihomoDnsError(
                    "Возврат DNS прошивке недоступен в текущей конфигурации.",
                    code="dns_soft_release_blocked",
                    details=status.get("blockers"),
                )
            return _release_current_dns(
                config_file=config_file,
                ui_state_dir=ui_state_dir,
                validate_config=validate_config,
                save_config=save_config,
                restart_xkeen=restart_xkeen,
            )

        if status.get("can_recover"):
            # The managed DNS block is already gone.  Do not restore the
            # pre-enable snapshot because that would discard the user's
            # unrelated edits.  A preflight still protects against clearing
            # the transaction marker while the current YAML is broken.
            validation = validate_config(new_content=current) or ""
            if not _validation_ok(validation):
                raise MihomoDnsError(
                    "Mihomo не подтвердил текущую конфигурацию; состояние DNS не очищено.",
                    code="recover_preflight_failed",
                    details=validation[-4000:],
                )
            current_override, override_detail = _dns_override_status()
            if current_override is not False:
                raise MihomoDnsError(
                    "Состояние DNS override Keenetic изменилось; сначала верните системный DNS роутера.",
                    code="recover_override_changed",
                    details=override_detail,
                )
            previous_core = settled_core_owner(core_runtime)[1] or ""
            backup = save_config(current)
            if not bool(restart_xkeen(source="mihomo-dns-recover")):
                raise MihomoDnsError(
                    "Mihomo не запустился с текущей конфигурацией; состояние DNS не очищено.",
                    code="recover_restart_failed",
                )
            expected_core = previous_core if previous_core in {"xray", "mihomo"} else ""
            if expected_core and not _wait_for_core(expected_core):
                raise MihomoDnsError(
                    "Сервис не запустился с текущей конфигурацией; состояние DNS не очищено.",
                    code="recover_restart_failed",
                )
            if not _wait_for_port_53(should_be_free=False):
                raise MihomoDnsError(
                    "Системный DNS Keenetic не вернул порт 53 после перезапуска Mihomo.",
                    code="recover_firmware_dns_failed",
                )
            _remove_mihomo_dns_capture()
            _clear_state(ui_state_dir, config_file)
            _MIHOMO_DNS_CAPTURE_STATE.update({"active": False, "at": 0.0})
            _clear_release(ui_state_dir, config_file)
            return {
                "ok": True,
                "enabled": False,
                "recovered": True,
                "preserved_current": True,
                "dns_override": False,
                "backup": str(getattr(backup, "filename", "") or "") or None,
            }

        if not status.get("can_disable") or not state:
            raise MihomoDnsError(
                "Автоматическое восстановление недоступно: конфигурация изменена или снимок отсутствует.",
                code="disable_blocked",
                details=status.get("blockers"),
            )
        original_path = str(state.get("original_config") or "")
        original = _read_text(original_path, None)
        if original is None or _sha256(original) != str(state.get("original_sha256") or ""):
            raise MihomoDnsError("Снимок исходной конфигурации повреждён.", code="snapshot_invalid")
        validation = validate_config(new_content=original) or ""
        if not _validation_ok(validation):
            raise MihomoDnsError(
                "Mihomo не подтвердил исходную конфигурацию; восстановление остановлено.",
                code="restore_preflight_failed",
                details=validation[-4000:],
            )

        previous_core = settled_core_owner(core_runtime)[1] or ""
        try:
            backup = save_config(original)
            if not bool(restart_xkeen(source="mihomo-dns")):
                raise MihomoDnsError("Сервис не запустился после восстановления.", code="restore_restart_failed")
            expected_core = previous_core if previous_core in {"xray", "mihomo"} else ""
            if expected_core and not _wait_for_core(expected_core):
                raise MihomoDnsError("Сервис не запустился после восстановления.", code="restore_restart_failed")
            restore_override = bool(state.get("original_dns_override"))
            _set_dns_override(restore_override)
            _restore_keenetic_dns_policy(state.get("original_dns_policy"))
            # A restored config without a port-53 listener must never leave the
            # LAN without DNS merely because an earlier, unrelated assistant
            # had already enabled dns-override.
            override_adjusted = False
            if restore_override and not _wait_for_port_53(should_be_free=False, timeout=2.0):
                _set_dns_override(False)
                restore_override = False
                override_adjusted = True
            if not restore_override and not _wait_for_port_53(should_be_free=False):
                raise MihomoDnsError("Системный DNS Keenetic не вернул порт 53.", code="firmware_dns_failed")
            _remove_mihomo_dns_capture()
            _clear_state(ui_state_dir, config_file)
            _MIHOMO_DNS_CAPTURE_STATE.update({"active": False, "at": 0.0})
            _clear_release(ui_state_dir, config_file)
            return {
                "ok": True,
                "enabled": False,
                "restored": True,
                "dns_override": restore_override,
                "override_adjusted": override_adjusted,
                "backup": str(getattr(backup, "filename", "") or "") or None,
            }
        except Exception as exc:
            # Put the known-good managed config back if disable could not
            # complete; this mirrors the enable transaction in reverse.
            try:
                save_config(current)
                _configure_keenetic_dns_for_mihomo(state.get("original_dns_policy"))
                _set_dns_override(True)
                restart_xkeen(source="mihomo-dns-rollback")
                _MIHOMO_DNS_CAPTURE_STATE["active"] = True
                _ensure_mihomo_dns_capture()
            except Exception:
                pass
            if isinstance(exc, MihomoDnsError):
                raise
            raise MihomoDnsError(
                "Не удалось отключить DNS Mihomo; включённая конфигурация восстановлена.",
                code="restore_failed",
                details=str(exc),
            ) from exc


def is_enabled(*, config_file: str, ui_state_dir: str, max_age: Optional[float] = None) -> bool:
    """Does Mihomo currently own router DNS, including user-authored setups?

    ``max_age`` is passed on to ``_dns_override_status``: the guard asks on a
    timer and may reuse a recent answer, the panel asks about now.
    """

    try:
        state = _load_state(ui_state_dir, config_file)
    except Exception:
        state = {}
    text = _read_text(config_file, "") or ""
    listener_configured = bool(_dns_runtime_config(text).get("listener_configured"))
    # Neither this panel nor the profile claims port 53, and no answer the
    # firmware could give changes that -- every branch below returns False.
    # Asking anyway would start an ndm session (two lines in the router log)
    # every 30 seconds on installs that do not use Mihomo DNS at all.
    if not state.get("enabled") and not listener_configured:
        _MIHOMO_DNS_CAPTURE_STATE["active"] = False
        return False
    override, _detail = _dns_override_status(max_age=max_age)
    # A confirmed disabled switch means Keenetic already owns DNS; stale panel
    # state must not keep the guard active forever.  If ndmc is temporarily
    # unreadable, retain the transaction marker as the conservative fallback.
    if override is False:
        _MIHOMO_DNS_CAPTURE_STATE["active"] = False
        return False
    if state.get("enabled"):
        _MIHOMO_DNS_CAPTURE_STATE["active"] = True
        return True
    if override is not True:
        _MIHOMO_DNS_CAPTURE_STATE["active"] = False
        return False
    # Without our transaction marker, a running Xray proves that this inactive
    # profile does not own port 53.  No process at all can instead mean Mihomo
    # has just crashed -- exactly when the guard must keep watching and give
    # DNS back -- so it remains eligible together with a running Mihomo.
    runtime = core_runtime()
    if not runtime.idle and not runtime.has("mihomo"):
        _MIHOMO_DNS_CAPTURE_STATE["active"] = False
        return False
    # A user-authored Mihomo config is watched for port-53 safety, but the
    # assistant must not install a firewall chain unless it owns the
    # transaction (or an earlier assistant state explicitly requested it).
    _MIHOMO_DNS_CAPTURE_STATE["active"] = bool(state.get("dns_capture"))
    return listener_configured


def emergency_release(
    *,
    config_file: str,
    ui_state_dir: str,
    save_config: Callable[[str], Any],
    restart_xkeen: Callable[..., Any],
    reason: str,
) -> dict[str, Any]:
    from services.mihomo_runtime import CONFIG_LOCK

    with _LOCK, CONFIG_LOCK:
        return _emergency_release(config_file=config_file, ui_state_dir=ui_state_dir, save_config=save_config,
                                  restart_xkeen=restart_xkeen, reason=reason)


def _emergency_release(
    *,
    config_file: str,
    ui_state_dir: str,
    save_config: Callable[[str], Any],
    restart_xkeen: Callable[..., Any],
    reason: str,
) -> dict[str, Any]:
    """Give port 53 back to KeeneticOS after the guarded core stopped serving.

    The counterpart of :func:`apply_action` for the unattended path.  Unlike a
    user-driven disable this never rolls back and never fails closed: its only
    job is to make the LAN resolve names again.  A corrupted snapshot therefore
    skips the config restore but still hands the port back, because leaving
    ``dns-override`` on would keep every client without DNS.
    """

    steps: list[str] = []
    state = _load_state(ui_state_dir, config_file)

    current = _read_text(config_file, "") or ""
    applied_sha = str(state.get("applied_sha256") or "")
    current_is_exact = bool(applied_sha and _sha256(current) == applied_sha)
    snapshot_path = str(state.get("original_config") or "")
    original = _read_text(snapshot_path, None) if snapshot_path else None
    expected_sha = str(state.get("original_sha256") or "")
    if original is None:
        steps.append("snapshot_missing")
    elif expected_sha and _sha256(original) != expected_sha:
        # A damaged snapshot must not overwrite a working config.
        steps.append("snapshot_corrupt")
        original = None

    # A whole-file snapshot is safe only while the current file is still the
    # exact output we applied.  Once a user edits or replaces its DNS mapping,
    # keep those changes and park only the listener instead of overwriting the
    # profile with an older snapshot.
    restore_snapshot = bool(current_is_exact and original is not None)
    config_releases_port = False
    if restore_snapshot:
        try:
            save_config(original)
            steps.append("config_restored")
            config_releases_port = True
        except Exception as exc:  # noqa: BLE001
            steps.append(f"config_failed:{exc}")
    else:
        if original is not None and not current_is_exact:
            steps.append("snapshot_skipped_current_modified")
        parked, changed = _with_dns_disabled(current)
        if changed:
            try:
                save_config(parked)
                steps.extend(("current_config_preserved", "dns_disabled_in_place"))
                config_releases_port = True
            except Exception as exc:  # noqa: BLE001
                steps.append(f"config_failed:{exc}")
        elif not _dns_runtime_config(current).get("listener_configured"):
            steps.extend(("current_config_preserved", "dns_listener_absent"))
            config_releases_port = True
        else:
            steps.append("dns_disable_unsupported")

    # Make Mihomo reread the restored/parked config before asking the firmware
    # resolver to bind port 53.  Otherwise a recovered Mihomo can race ndnproxy
    # while both still believe they own the same socket.
    try:
        restart_xkeen(source="mihomo-dns-guard-release")
        steps.append("core_restart_requested")
    except Exception as exc:  # noqa: BLE001
        steps.append(f"core_restart_failed:{exc}")

    # A modified/user-owned config has no trustworthy previous ownership state:
    # the purpose of this fallback is explicitly to restore Keenetic DNS.  For
    # an exact transaction retain the original switch value as before.
    desired = bool(state.get("original_dns_override", False)) if restore_snapshot else False
    try:
        _set_dns_override(desired)
        steps.append("dns_override_restored" if desired else "dns_override_disabled")
    except Exception as exc:  # noqa: BLE001
        steps.append(f"dns_override_failed:{exc}")

    if not _wait_for_port_53(should_be_free=False):
        steps.append("port_53_still_free")

    # A guarded release must also undo the policy changes made by the wizard.
    # Keep this best-effort: returning port 53 to the firmware is the primary
    # safety property, while a failed policy replay is visible in the trace.
    _remove_mihomo_dns_capture_best_effort(steps)
    _restore_keenetic_dns_policy_best_effort(state.get("original_dns_policy"), steps)

    released = {
        "released_at": int(time.time()),
        "source": "guard",
        "reason": reason,
        "steps": steps,
        "preserved_current": not restore_snapshot,
        "dns_config_parked": bool(config_releases_port and not restore_snapshot),
    }
    try:
        _clear_state(ui_state_dir, config_file)
    except Exception:
        pass
    _MIHOMO_DNS_CAPTURE_STATE.update({"active": False, "at": 0.0})
    # Clearing the state is what makes the assistant look untouched again, so
    # the trace has to be written afterwards and separately: without it the
    # panel would show a plain "ready" and never tell the operator that the
    # protection stood down on its own.
    _record_release(ui_state_dir, config_file, released)
    return released


__all__ = [
    "DNS_LISTEN",
    "MANAGED_BEGIN",
    "MANAGED_END",
    "MihomoDnsError",
    "apply_action",
    "build_enabled_config",
    "diagnose_dns_runtime",
    "emergency_release",
    "get_status",
    "is_enabled",
    "read_release",
]
