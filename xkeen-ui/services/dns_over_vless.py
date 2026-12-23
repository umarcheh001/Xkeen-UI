"""Transactional DNS-over-VLESS setup for Xray on Keenetic.

The feature deliberately owns as little configuration as possible:

* one dedicated Xray fragment (``02_dns_over_vless.json``);
* two tagged routing rules and, when an existing balancer is reused, one
  dedicated fail-closed balancer without a ``direct`` fallback;
* the Keenetic ``opkg dns-override`` switch.

Every mutating operation is staged in a temporary Xray confdir, validated by
``xray -test``, snapshotted, and rolled back on a restart/DNS health failure.
It never rewrites proxy outbounds or unrelated routing rules.
"""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import os
import random
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import uuid
import re
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional

from services.cores import (
    core_runtime,
    detect_available_cores,
    resolve_running_core_for_status,
    settled_core_owner,
)
from services.xray_observatory import KIND_BURST, KIND_PLAIN, LEAST_LOAD_EXPECTED, LEAST_LOAD_TOLERANCE
from services.io.atomic import _atomic_write_json, _atomic_write_text
from services.xray_config_files import ROUTING_FILE, jsonc_path_for
from services.xray_outbounds import is_generated_firewall_block, supports_freedom_firewall
from services import dns_client_capture
from services import firmware_resolvers
from services import xray_subscription_displacement
from services import xray_transport_groups as transport_groups
from services import xray_transactions
from utils.firmware import ndmc_path as _resolve_ndmc, run_ndmc
from utils.jsonc import strip_json_comments_text
from services.keenetic_rci import fetch_rci_json
from utils.jsonio import read_jsonc_text


MANAGED_FRAGMENT = "02_dns_over_vless.json"
# Written above the routing while the feature is on, and taken back off it
# when the feature is switched off.
MANAGED_JSONC_HEADER = "// DNS-over-VLESS managed by XKeen UI"
STATE_FILENAME = "dns_over_vless.json"
LISTENER_TAG = "xk-dns-listener"
DNS_IN_TAG = "dns-in"
DNS_OUT_TAG = "dns-out"
# The port the managed listener takes over.  A resolver pointed back at it
# would ask this very service for the name it is trying to resolve, so the
# parser refuses such an address instead of building a loop.
LISTENER_PORT = 53
PROXY_RULE_TAG = "xk_dns_over_vless_proxy"
CAPTURE_RULE_TAG = "xk_dns_over_vless_capture"
BALANCER_TAG = "xk-dns-over-vless"
DEFAULT_UPSTREAMS = ["8.8.8.8"]
# The stub resolver systemd ships with: on a Debian or Ubuntu VPS it is
# already listening, which makes it the address to suggest first.
DEFAULT_REMOTE_UPSTREAM = "127.0.0.53"
LOCAL_RULE_TAG = "xk_dns_over_vless_local"
# Domains the user already routes past the tunnel: their names are resolved by
# a resolver of the user's choosing, not through VLESS, so the address they get
# is the near one instead of one next to the exit point.
DIRECT_RULE_TAG = "xk_dns_over_vless_direct"
RULE_DNS_PREFIX = "xk-dns-rule-"
# Zones that must never be answered from the other side of the tunnel: the
# router's own names, home network names, and reverse lookups for private
# ranges (a PTR for 192.168.x.x tells a public resolver about your LAN).
# Zones that are local by definition: none of them is delegated on the public
# internet, so a query for them has no business leaving the house.
LOCAL_ZONES = [
    "domain:lan",
    "domain:local",
    "domain:home",
    "domain:home.arpa",
    "domain:internal",
    "domain:localdomain",
]

# Reverse zones for private ranges only.  A blanket ``in-addr.arpa`` would also
# capture PTR lookups for public addresses, which are not local at all.
PRIVATE_PTR_ZONES = [
    "domain:10.in-addr.arpa",
    "domain:168.192.in-addr.arpa",
    "domain:254.169.in-addr.arpa",
    "domain:d.f.ip6.arpa",
    "domain:8.e.f.ip6.arpa",
]

# 172.16.0.0/12 spans sixteen reverse zones and is rare in home networks, so it
# is offered as a preset instead of sitting in the default list.
PTR_172_ZONES = [f"domain:{octet}.172.in-addr.arpa" for octet in range(16, 32)]

# Router vendor zones.  These are real public domains, listed because the
# router resolves them for itself: the local web interface, the DDNS name the
# box registers, and the redirect target used when opening it from the LAN.
#
# A KeenDNS name inside the LAN must come from the firmware, not from the far
# end of the tunnel.  Measured on a router whose booked name is in
# ``netcraze.pro``: ndnproxy answers 198.51.100.11 -- the TEST-NET-3 marker the
# firmware DNATs to its own web interface -- while the same query through VLESS
# comes back with the public cloud addresses, sending the client to its own
# router the long way round.
#
# Which zones are KeenDNS was checked by delegation, not by guesswork: the
# booking zones are the ones whose NS records point at the vendor's NDNS
# servers (``ndns*.omni.ru`` for the Russian side, ``ndns*.knt9.xyz`` for the
# global one).  Vendor sites that merely carry the brand -- keenetic.ru,
# netcraze.net and friends on nic.ru -- are not in that set.
KEENETIC_ZONES = [
    # Booking zones, delegated to ndns110eu1/ndns11feu1.knt9.xyz.
    "domain:keenetic.pro",
    "domain:keenetic.name",
    "domain:keenetic.link",
    # Same KeenDNS servers, but the zone publishes no NS of its own: what it
    # does answer is a SOA in the KeenDNS shape the booking zones share
    # (``ns.<zone>`` / ``admin.ns.<zone>``, timers 90 60 8640 60).
    "domain:keenetic.io",
    "domain:mykeenetic.com",
    "domain:mykeenetic.net",
    # Not a booking zone: my.keenetic.net is the name the box redirects to
    # when its web interface is opened from the LAN.
    "domain:keenetic.net",
]
NETCRAZE_ZONES = [
    # Booking zones, delegated to ndns112-116.omni.ru.
    "domain:netcraze.pro",
    "domain:netcraze.io",
    "domain:netcraze.link",
    "domain:netcraze.club",
    "domain:crazedns.ru",
    "domain:mykeenetic.ru",
    # The vendor's own site: kept because the router talks to it for firmware
    # updates and component downloads.
    "domain:netcraze.net",
]

DEFAULT_LOCAL_DOMAINS = [
    *LOCAL_ZONES,
    *PRIVATE_PTR_ZONES,
    *KEENETIC_ZONES,
    *NETCRAZE_ZONES,
]

# Zones that do not exist on the public internet: asking a public resolver
# about them returns NXDOMAIN anyway and hands it the names of the machines in
# your house.  Everything else on the local list — the vendor zones below, and
# whatever the user adds — is a real delegated domain, so a silent LAN resolver
# must not be the end of the story for it.
STRICT_LOCAL_ZONES = frozenset([*LOCAL_ZONES, *PRIVATE_PTR_ZONES, *PTR_172_ZONES])

ZONE_PRESETS = {
    "local": LOCAL_ZONES,
    "ptr": PRIVATE_PTR_ZONES,
    "ptr172": PTR_172_ZONES,
    "keenetic": KEENETIC_ZONES,
    "netcraze": NETCRAZE_ZONES,
}
# These caps are not Xray limits — it handles far longer lists.  They only
# stop an accidental paste from bloating the config into something nobody can
# read back, so they sit well above any realistic home setup.  They bound what
# the panel writes, never what it reads back: eight servers turned out to be
# too few, and a fragment someone extended by hand past the cap must still be
# recognised as the panel's own, or no button in the window works any more.
# Not unlimited either: with the tunnel down Xray works through the list in
# turn, and every extra server stretches the wait for an answer.
MAX_UPSTREAMS = 16
MAX_LOCAL_RESOLVERS = 16
MAX_LOCAL_DOMAINS = 64
# Same caps for the bypass group: different numbers here would only be a
# question the user has to answer twice.
MAX_DIRECT_RESOLVERS = 16
MAX_DIRECT_DOMAINS = 64
# Static answers of the DNS module (``dns.hosts``).  A handful is the real use:
# handing one name the addresses of another while the TLS name stays as is.
MAX_HOSTS = 64
MAX_HOST_ADDRESSES = 16
# Schemes the core actually implements for a DNS server.  Checked on Xray
# 26.7.28: ``https://`` builds a DoH client and ``tcp://`` a TCP one, while
# ``tls://`` and ``quic://`` are not recognised at all -- the core silently
# falls back to a plain UDP client aimed at the literal string and every
# lookup then dies on "too many colons in address".  ``xray -test`` says
# "Configuration OK" for those, so the config starts and the whole LAN is
# left without DNS; they have to be refused here.
UPSTREAM_SCHEMES = ("https://", "tcp://")
UNSUPPORTED_SCHEMES = ("tls://", "quic://")
PROBE_DOMAIN = "example.com"
DNS_PROBE_ATTEMPTS = 3
# Record types as they travel on the wire.  Xray answers A and AAAA out of its
# built-in DNS, so only a query of another type says anything about the node
# that carries the rest.
QTYPE_A = 1
QTYPE_AAAA = 28
QTYPE_TXT = 16
# The pass-through probe: a domain whose TXT answer fits in a single UDP packet,
# asked no more often than this, and acted upon only after this many failures in
# a row.  Measured on a live router: TXT of google.com and cloudflare.com comes
# back truncated with no records at all, which a probe counting records would
# read as a dead node.
PASS_PROBE_DOMAIN = PROBE_DOMAIN
PASS_PROBE_INTERVAL = 600.0
PASS_PROBE_FAILS = 2
# A switch rewrites the fragment and restarts the core, which drops every
# connection on the router; a flapping node must not be able to do that in a
# loop, so one switch an hour is the ceiling.
PASS_SWITCH_INTERVAL = 3600.0
# The firmware numbers its resolver ports by policy index, so deleting a policy
# can take our address away.  Repairing that means rewriting the fragment and
# restarting the core, which is far too heavy to do on every healthy tick.
LOCAL_RESOLVER_RESYNC_INTERVAL = 3600.0
# Проба живости резолвера прошивки: спрашивается имя, на которое он отвечает
# из кеша или апстрима, и ждать долго незачем — на роутере живой резолвер
# отвечает за доли секунды, а молчащий не ответит и за десять.
FIRMWARE_PROBE_DOMAIN = PROBE_DOMAIN
FIRMWARE_PROBE_TIMEOUT = 2.0
# Запрос уходит одной датаграммой, а апстримы у резолвера прошивки зашифрованы
# и ведут наружу: просевший на секунду канал съедает её целиком. Делим прежний
# срок на несколько попыток — потерянный пакет перестаёт быть приговором, а
# длиннее проба не становится: выбор адреса при включении опрашивает резолверы
# по очереди, и растянутая проба растянула бы включение.
FIRMWARE_PROBE_ATTEMPTS = 2

# Версия файла состояния. Единица — записи панели, которая всегда сохраняла
# поле локального резолвера, даже когда человек его не заполнял: пустой список
# там означает не отказ, а отсутствие выбора. Двойка ставится с того момента,
# как поле стало сохраняться только по решению человека. Тройка — с того, как
# резолвер прошивки переехал в собственную настройку (``use_firmware_resolver``)
# и перестал делить список с резолверами, которые человек вписал сам: до неё
# отказ выглядел как пустое необязательное поле, и по окну нельзя было понять,
# работают домашние имена или нет.
STATE_VERSION = 3

_LOCK = threading.RLock()


@contextmanager
def config_update_lock():
    """Take both configuration locks in the one order that cannot deadlock.

    Saving routing or outbounds through the API and switching subscriptions
    write the same files, so each path needs the subscription lock and this
    module's lock.  The server runs gevent with monkey-patched locks, so a
    crossed order hangs the panel for good instead of timing out: actions
    first, DNS second, everywhere.
    """
    from services import xray_subscriptions

    with xray_subscriptions._CONFIG_LOCK:
        with _LOCK:
            yield

# Watchdog: while the feature is on, the firmware resolver is disabled and Xray
# owns port 53.  If the core dies, nothing else answers DNS for the whole LAN,
# so a background check restarts the core and, if that keeps failing, hands
# port 53 back to KeeneticOS instead of leaving the network without DNS.
WATCHDOG_INTERVAL = 30.0
WATCHDOG_FAIL_THRESHOLD = 3
WATCHDOG_RESTART_ATTEMPTS = 2
# Setups differ: a slow router needs a longer restart window, an always-on link
# tolerates a tighter check.  The defaults above stay, the environment tunes them
# within bounds that keep the guard a guard: it must still check, still retry a
# little, and still be able to give DNS back.
WATCHDOG_INTERVAL_BOUNDS = (5.0, 3600.0)
WATCHDOG_FAIL_THRESHOLD_BOUNDS = (1, 100)
WATCHDOG_RESTART_ATTEMPTS_BOUNDS = (0, 20)
_WATCHDOG_LOCK = threading.Lock()
_WATCHDOG_STARTED = False


def _env_number(name: str, default, bounds, cast):
    raw = str(os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except Exception:
        return default
    low, high = bounds
    return max(low, min(high, value))


def watchdog_enabled() -> bool:
    """``XKEEN_DNS_OVER_VLESS_WATCHDOG=0`` turns the background check off."""
    raw = str(os.environ.get("XKEEN_DNS_OVER_VLESS_WATCHDOG") or "").strip().lower()
    if not raw:
        return True
    return raw in {"1", "true", "yes", "on"}


MAX_RTT_BOUNDS = (0, 60000)


def max_rtt_ms() -> int:
    """Upper bound on a node's average probe delay for the DNS balancer, 0 = no bound.

    ``leastLoad`` prefers the steadiest node, and a far-away server is often
    very steady: DNS then rides a node several times slower than the nearest
    one.  The bound is the owner's call -- it depends on which servers they
    have -- so it comes from the environment and is read on every apply.
    The value is compared with the observatory's probe delay (a full request
    through the tunnel, handshake included), not with the DNS answer time.
    """
    return _env_number("XKEEN_DNS_OVER_VLESS_MAX_RTT", 0, MAX_RTT_BOUNDS, int)


def prefers_fast_node() -> bool:
    """Whether the DNS balancer should take the fastest node instead of the steadiest.

    Under ``burstObservatory`` the panel uses ``leastLoad``: it drops a dead or
    flapping node within a probe cycle, but picks by steadiness, so DNS may run
    several times slower than through the nearest server.  ``fast`` keeps
    ``leastPing``: the quickest node, at the price of a dead one staying in use
    until its whole sample has failed and a flapping one never being dropped.
    Anything but ``fast`` means the steady choice.
    """
    return str(os.environ.get("XKEEN_DNS_OVER_VLESS_PREFER") or "").strip().lower() == "fast"


def watchdog_settings() -> Dict[str, Any]:
    """Effective watchdog knobs: defaults unless the environment overrides them."""
    return {
        "enabled": watchdog_enabled(),
        "interval": _env_number(
            "XKEEN_DNS_OVER_VLESS_WATCHDOG_INTERVAL",
            WATCHDOG_INTERVAL,
            WATCHDOG_INTERVAL_BOUNDS,
            float,
        ),
        "fail_threshold": _env_number(
            "XKEEN_DNS_OVER_VLESS_WATCHDOG_FAILS",
            WATCHDOG_FAIL_THRESHOLD,
            WATCHDOG_FAIL_THRESHOLD_BOUNDS,
            int,
        ),
        "restart_attempts": _env_number(
            "XKEEN_DNS_OVER_VLESS_WATCHDOG_RESTARTS",
            WATCHDOG_RESTART_ATTEMPTS,
            WATCHDOG_RESTART_ATTEMPTS_BOUNDS,
            int,
        ),
    }


class DnsOverVlessError(RuntimeError):
    def __init__(self, message: str, *, code: str = "dns_over_vless_failed", details: Any = None):
        super().__init__(message)
        self.code = code
        self.details = details
        # Filled only when apply_action reached its transactional section and
        # actually attempted to restore the saved snapshot.  The HTTP layer
        # can then distinguish a real rollback from an early validation error.
        self.rollback: Optional[Dict[str, Any]] = None


def _read_json(path: str, default: Any = None) -> Any:
    try:
        return json.loads(read_jsonc_text(path))
    except Exception:
        return copy.deepcopy(default)


def _read_routing_with_raw(path: str) -> tuple[Dict[str, Any], str]:
    raw_path = jsonc_path_for(path)
    raw = ""
    try:
        # The runtime JSON is authoritative.  The JSONC sidecar exists only to
        # preserve comments for the editor and may briefly lag behind after a
        # save performed outside that editor.
        raw = Path(path).read_text(encoding="utf-8")
    except Exception:
        try:
            raw = Path(raw_path).read_text(encoding="utf-8")
        except Exception:
            raw = ""
    try:
        obj = json.loads(strip_json_comments_text(raw))
    except Exception:
        obj = _read_json(path, {})
    return (obj if isinstance(obj, dict) else {}), raw


def _state_path(ui_state_dir: str) -> str:
    return os.path.join(ui_state_dir, STATE_FILENAME)


def _load_state(ui_state_dir: str) -> Dict[str, Any]:
    value = _read_json(_state_path(ui_state_dir), {})
    return value if isinstance(value, dict) else {}


def _save_state(ui_state_dir: str, value: Dict[str, Any]) -> None:
    os.makedirs(ui_state_dir, exist_ok=True)
    _atomic_write_json(_state_path(ui_state_dir), value)


def _clean_tag(value: Any) -> str:
    return str(value or "").strip()


def _iter_json_fragments(configs_dir: str) -> Iterable[tuple[str, Dict[str, Any]]]:
    try:
        names = sorted(os.listdir(configs_dir))
    except Exception:
        return []
    result: list[tuple[str, Dict[str, Any]]] = []
    for name in names:
        if not name.lower().endswith(".json") or name == MANAGED_FRAGMENT:
            continue
        path = os.path.join(configs_dir, name)
        if not os.path.isfile(path):
            continue
        obj = _read_json(path, None)
        if isinstance(obj, dict):
            result.append((name, obj))
    return result


def _collect_runtime(
    configs_dir: str, routing: Dict[str, Any], *, replacement: Optional[tuple[str, Dict[str, Any]]] = None
) -> Dict[str, Any]:
    outbounds: list[Dict[str, str]] = []
    inbound_tags: set[str] = set()
    inbound_ports: list[Dict[str, Any]] = []
    dns_fragments: list[str] = []
    # tag -> inboundTag a loopback outbound re-injects traffic with, so a
    # fallback chain can be followed across the loopback hop.
    loopback_targets: Dict[str, str] = {}
    # subjectSelector entries per observatory kind.  With both sections present
    # the core reads the plain one, so only its selectors count as "probed".
    # Two sections of one kind do not add up either: the merged config keeps
    # the later file's section, so that one replaces what an earlier file gave.
    observatory_by_kind: Dict[str, list[str]] = {KIND_PLAIN: [], KIND_BURST: []}
    observatory_present: set[str] = set()

    fragments = dict(_iter_json_fragments(configs_dir))
    if replacement:
        path, obj = replacement
        resolved = os.path.realpath(path)
        names = [name for name in fragments if os.path.realpath(os.path.join(configs_dir, name)) == resolved]
        for name in names or [os.path.basename(path)]:
            fragments[name] = obj
    for name, obj in fragments.items():
        dns = obj.get("dns")
        if isinstance(dns, dict) and dns:
            dns_fragments.append(name)
        for key in (KIND_PLAIN, KIND_BURST):
            section = obj.get(key)
            if not isinstance(section, dict):
                continue
            observatory_present.add(key)
            raw = section.get("subjectSelector")
            observatory_by_kind[key] = [
                str(value).strip() for value in (raw if isinstance(raw, list) else []) if str(value).strip()
            ]
        for item in obj.get("outbounds") if isinstance(obj.get("outbounds"), list) else []:
            if not isinstance(item, dict):
                continue
            tag = _clean_tag(item.get("tag"))
            protocol = _clean_tag(item.get("protocol")).lower()
            if protocol == "freedom" and (
                is_generated_firewall_block(item) or is_generated_firewall_block(item, reply_http=True)
            ) and supports_freedom_firewall():
                protocol = "blackhole"
            if tag:
                stream = item.get("streamSettings") if isinstance(item.get("streamSettings"), dict) else {}
                sockopt = stream.get("sockopt")
                mark = sockopt.get("mark") if isinstance(sockopt, dict) else None
                outbounds.append(
                    {"tag": tag, "protocol": protocol, "file": name, "mark": mark,
                     "network": _clean_tag(stream.get("network")).lower(),
                     "security": _clean_tag(stream.get("security")).lower()}
                )
            if tag and protocol == "loopback":
                settings = item.get("settings") if isinstance(item.get("settings"), dict) else {}
                loopback_targets[tag] = _clean_tag(settings.get("inboundTag"))
        for item in obj.get("inbounds") if isinstance(obj.get("inbounds"), list) else []:
            if not isinstance(item, dict):
                continue
            tag = _clean_tag(item.get("tag"))
            if tag:
                inbound_tags.add(tag)
            try:
                port = int(item.get("port"))
            except Exception:
                port = 0
            if port:
                inbound_ports.append({"port": port, "tag": tag, "file": name})

    routing_obj = routing.get("routing") if isinstance(routing.get("routing"), dict) else {}
    balancers = [item for item in routing_obj.get("balancers", []) if isinstance(item, dict)]
    observatory_kind = (
        KIND_PLAIN if KIND_PLAIN in observatory_present
        else KIND_BURST if KIND_BURST in observatory_present
        else ""
    )
    runtime = {
        "outbounds": outbounds,
        "inbound_tags": inbound_tags,
        "inbound_ports": inbound_ports,
        "dns_fragments": dns_fragments,
        "balancers": balancers,
        "loopback_targets": loopback_targets,
        "observatory_selectors": observatory_by_kind.get(observatory_kind, []),
        "observatory_kind": observatory_kind,
    }
    runtime["transport_groups"] = _runtime_transport_groups(runtime, routing_obj.get("rules", []))
    return runtime


def _runtime_transport_groups(runtime, rules):
    outbounds = runtime["outbounds"]
    counts = Counter(item["tag"] for item in outbounds)
    owned = {item["tag"]: item["protocol"] for item in outbounds if item["file"] == transport_groups.OUTBOUNDS_FILE}
    if counts[transport_groups.BLOCK] != 1 or owned.get(transport_groups.BLOCK) not in {"blackhole", "block"}:
        return set()
    dispatch = set()
    for rule in rules if isinstance(rules, list) else ():
        tag = rule.get("ruleTag") if isinstance(rule, dict) else None
        if _is_rule_dns_tag(tag) or tag in (LOCAL_RULE_TAG, DIRECT_RULE_TAG, PROXY_RULE_TAG):
            continue
        if not transport_groups.is_group(tag) or rule != transport_groups.dispatch_rule(tag):
            break
        dispatch.add(tag)
    valid = set()
    proxies = {item["tag"] for item in _proxy_outbounds(runtime)}
    for balancer in runtime["balancers"]:
        tag = balancer.get("tag")
        if (tag not in dispatch or owned.get(tag) != "loopback" or tag in runtime["inbound_tags"] or counts[tag] != 1
                or runtime["loopback_targets"].get(tag) != tag):
            continue
        if balancer.get("fallbackTag") != transport_groups.BLOCK:
            continue
        strategy = balancer.get("strategy")
        if not isinstance(strategy, dict) or strategy.get("type") != "leastLoad":
            continue
        selector = balancer.get("selector")
        if not isinstance(selector, list) or not selector or not all(isinstance(node, str) for node in selector):
            continue
        matched = [node for node in counts if node.startswith(tuple(selector))]
        if (set(matched) != set(selector) or not set(selector) <= proxies
                or any(counts[node] != 1 for node in selector) or not _observatory_covers(runtime, selector)):
            continue
        valid.add(tag)
    return valid


def _service_mark(runtime: Dict[str, Any]) -> Optional[int]:
    """The firewall mark this installation puts on Xray's own connections.

    XKeen proxies Entware traffic by marking what Xray sends, so that its own
    connections are not caught by the rules that redirect everything else.  Its
    check (``validate_client_routing_mark`` in ``S05xkeen``) walks every
    outbound of every config file, sparing only ``blackhole`` and ``loopback``:
    one unmarked outbound and Entware proxying is switched off for safety.  The
    DNS outbound is one of those, so it has to carry the same mark.

    The value is copied, never invented.  Where the config marks nothing, or
    marks disagree, ``None`` says so: a wrong mark would push service traffic
    into somebody else's policy, which is quieter and worse than the warning it
    would silence.
    """
    found: set[int] = set()
    for item in runtime.get("outbounds", []):
        if _clean_tag(item.get("protocol")).lower() in {"blackhole", "block", "loopback"}:
            continue
        tag = _clean_tag(item.get("tag"))
        if tag == DNS_OUT_TAG or _is_rule_dns_tag(tag.removesuffix("-via")):
            continue
        mark = item.get("mark")
        if mark is None or isinstance(mark, bool):
            continue
        try:
            found.add(int(mark))
        except (TypeError, ValueError):
            # A mark this panel cannot read is a mark it must not copy.
            return None
    return found.pop() if len(found) == 1 else None


def _proxy_outbounds(runtime: Dict[str, Any]) -> list[Dict[str, str]]:
    ignored = {"blackhole", "block", "dns", "freedom", "direct", "loopback"}
    reserved = {"direct", "block", DNS_OUT_TAG, "dns", "api", "xray-api", "metrics"}
    result: list[Dict[str, str]] = []
    seen: set[str] = set()
    for item in runtime.get("outbounds", []):
        tag = _clean_tag(item.get("tag"))
        protocol = _clean_tag(item.get("protocol")).lower()
        if not tag or tag in seen or tag.lower() in reserved:
            continue
        if protocol in ignored and tag not in runtime.get("transport_groups", ()):
            continue
        seen.add(tag)
        result.append(item)
    return result


def _find_balancer(runtime: Dict[str, Any], tag: str) -> Optional[Dict[str, Any]]:
    wanted = _clean_tag(tag)
    for item in runtime.get("balancers", []):
        if isinstance(item, dict) and _clean_tag(item.get("tag")) == wanted:
            return item
    return None


def _usable_selector(balancer: Dict[str, Any], proxy_tags: Iterable[str]) -> list[str]:
    """Selector prefixes of ``balancer`` that still resolve to a live proxy."""
    reserved_exact = {"direct", "block", DNS_OUT_TAG, "dns", "api", "xray-api", "metrics"}
    tags = list(proxy_tags)
    raw = balancer.get("selector") if isinstance(balancer.get("selector"), list) else []
    selector: list[str] = []
    for value in raw:
        prefix = str(value).strip()
        if not prefix or prefix.lower() in reserved_exact:
            continue
        if any(tag.startswith(prefix) for tag in tags):
            selector.append(prefix)
    return selector


def list_candidates(
    runtime: Dict[str, Any], routing: Optional[Dict[str, Any]] = None
) -> list[Dict[str, Any]]:
    """Every route DNS can be sent through, balancers first.

    The previous implementation guessed this list away: it looked for a
    balancer literally tagged ``proxy``, otherwise took whichever balancer came
    first in the file and, when that one's selector matched nothing, silently
    pinned DNS to the first proxy outbound.  With several balancers -- the
    panel's own mobile-whitelist scenario ships three -- the DNS route depended
    on JSON ordering.  Enumerate the options instead and let the caller pick.
    """
    proxies = _proxy_outbounds(runtime)
    proxy_tags = [item["tag"] for item in proxies]
    candidates: list[Dict[str, Any]] = []

    for item in runtime.get("balancers", []):
        tag = _clean_tag(item.get("tag"))
        if not tag or tag == BALANCER_TAG or tag in runtime.get("transport_groups", ()):
            continue
        selector = _usable_selector(item, proxy_tags)
        strategy = item.get("strategy") if isinstance(item.get("strategy"), dict) else {}
        candidates.append(
            {
                "kind": "balancer",
                "tag": tag,
                "label": f"балансировщик {tag}",
                "selector": selector,
                "selector_count": len(selector),
                "strategy_type": _clean_tag(strategy.get("type")),
                "fallback_tag": _clean_tag(item.get("fallbackTag")),
                "fallback": _fallback_plan(runtime, routing if isinstance(routing, dict) else {}, item),
                "usable": bool(selector),
                "reason": "" if selector else "ни один outbound не соответствует selector",
            }
        )

    for item in proxies:
        tag = item["tag"]
        candidates.append(
            {
                "kind": "outbound",
                "tag": tag,
                "label": f"прокси {tag}",
                "selector": [],
                "selector_count": 0,
                "strategy_type": "",
                "fallback_tag": "",
                "fallback": {"tag": "", "kept": False, "verdict": "none", "reason": "одиночный прокси, резерва нет"},
                "usable": True,
                "reason": "",
            }
        )
    return candidates


def _usable_candidates(candidates: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
    return [item for item in candidates if item.get("usable")]


def default_candidate_tag(candidates: list[Dict[str, Any]]) -> str:
    """Tag the UI preselects.  Only ever a suggestion, never applied silently."""
    usable = _usable_candidates(candidates)
    if not usable:
        return ""
    named = next(
        (item for item in usable if item["kind"] == "balancer" and item["tag"] == "proxy"),
        None,
    )
    if named:
        return named["tag"]
    balancer = next((item for item in usable if item["kind"] == "balancer"), None)
    return (balancer or usable[0])["tag"]


LEAK_PROTOCOLS = {"freedom", "direct"}
DEAD_END_PROTOCOLS = {"blackhole", "block"}


def _resolve_outbound_refs(runtime: Dict[str, Any], ref: str) -> list[Dict[str, str]]:
    """Outbounds a fallback reference points at: exact tag, else tag prefix."""
    wanted = _clean_tag(ref)
    if not wanted:
        return []
    items = [item for item in runtime.get("outbounds", []) if isinstance(item, dict)]
    exact = [item for item in items if _clean_tag(item.get("tag")) == wanted]
    if exact:
        return exact
    return [item for item in items if _clean_tag(item.get("tag")).startswith(wanted)]


def _combine_verdicts(verdicts: set[str]) -> str:
    if not verdicts:
        return "unknown"
    if "leak" in verdicts:
        return "leak"
    if "unknown" in verdicts:
        return "unknown"
    return "safe"


def _fallback_verdict(
    runtime: Dict[str, Any],
    routing: Dict[str, Any],
    ref: str,
    seen: Optional[set[str]] = None,
) -> str:
    """Follow a fallback reference until it terminates.

    ``safe``    stays inside proxies, or dead-ends in blackhole/nothing;
    ``leak``    reaches a freedom outbound, i.e. DNS would go to the provider;
    ``unknown`` cannot be resolved from the config alone.

    The original code assumed every fallbackTag meant ``direct`` and dropped it
    outright.  That holds for the subscription auto-balancer, but the panel's
    own scenario chains balancers through loopback outbounds, where discarding
    the fallback silently removes the user's DNS redundancy for no safety gain.
    """
    seen = set() if seen is None else seen
    key = _clean_tag(ref)
    if not key:
        return "safe"
    if key in seen:
        # A cycle cannot introduce a new exit; whoever opened it decides.
        return "safe"
    seen.add(key)

    matches = _resolve_outbound_refs(runtime, key)
    if not matches:
        return "unknown"
    verdicts: set[str] = set()
    for item in matches:
        protocol = _clean_tag(item.get("protocol")).lower()
        if protocol in LEAK_PROTOCOLS:
            verdicts.add("leak")
        elif protocol in DEAD_END_PROTOCOLS:
            verdicts.add("safe")
        elif protocol == "loopback":
            verdicts.add(_loopback_verdict(runtime, routing, _clean_tag(item.get("tag")), seen))
        else:
            verdicts.add("safe")
    return _combine_verdicts(verdicts)


def _loopback_verdict(
    runtime: Dict[str, Any], routing: Dict[str, Any], loopback_tag: str, seen: set[str]
) -> str:
    """Where routing sends traffic that a loopback outbound re-injects."""
    inbound = _clean_tag(runtime.get("loopback_targets", {}).get(loopback_tag))
    if not inbound:
        return "unknown"
    model = routing.get("routing") if isinstance(routing.get("routing"), dict) else {}
    rules = model.get("rules") if isinstance(model.get("rules"), list) else []
    verdicts: set[str] = set()
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        raw = rule.get("inboundTag")
        tags = raw if isinstance(raw, list) else ([raw] if raw else [])
        if inbound not in [_clean_tag(value) for value in tags]:
            continue
        outbound_tag = _clean_tag(rule.get("outboundTag"))
        balancer_tag = _clean_tag(rule.get("balancerTag"))
        if outbound_tag:
            verdicts.add(_fallback_verdict(runtime, routing, outbound_tag, seen))
        elif balancer_tag:
            verdicts.add(_balancer_verdict(runtime, routing, balancer_tag, seen))
    return _combine_verdicts(verdicts)


def _balancer_verdict(
    runtime: Dict[str, Any], routing: Dict[str, Any], balancer_tag: str, seen: set[str]
) -> str:
    balancer = _find_balancer(runtime, balancer_tag)
    if not balancer:
        return "unknown"
    raw = balancer.get("selector") if isinstance(balancer.get("selector"), list) else []
    verdicts = {_fallback_verdict(runtime, routing, value, seen) for value in raw}
    fallback = _clean_tag(balancer.get("fallbackTag"))
    if fallback:
        verdicts.add(_fallback_verdict(runtime, routing, fallback, seen))
    return _combine_verdicts(verdicts)


def _fallback_plan(
    runtime: Dict[str, Any], routing: Dict[str, Any], balancer: Dict[str, Any]
) -> Dict[str, Any]:
    """Decide whether the source balancer's fallback may be carried over."""
    tag = _clean_tag(balancer.get("fallbackTag"))
    if not tag:
        return {"tag": "", "kept": False, "verdict": "none", "reason": "у балансировщика нет резервного маршрута"}
    verdict = _fallback_verdict(runtime, routing, tag)
    # The reason is shown to the user as a whole sentence: nobody outside the
    # config knows what a fallbackTag is, or that we clone their balancer, so
    # the text says what happens when every proxy is down instead.
    if verdict == "safe":
        return {
            "tag": tag,
            "kept": True,
            "verdict": verdict,
            "reason": (
                f"Если все выбранные прокси разом откажут, DNS уйдёт на запасной прокси «{tag}» — "
                "мимо провайдера, так что защита сохранится."
            ),
        }
    if verdict == "leak":
        reason = (
            "Если все выбранные прокси разом откажут, DNS просто перестанет отвечать. "
            "В вашем балансировщике на такой случай стоит запасной путь в обход VPN, но для DNS "
            "панель его не использует: запросы пошли бы к провайдеру, и он снова видел бы, "
            "какие сайты вы открываете."
        )
    else:
        reason = (
            "Если все выбранные прокси разом откажут, DNS просто перестанет отвечать. "
            "Куда ведёт запасной путь вашего балансировщика, панель проследить не смогла, "
            "а вслепую пускать по нему DNS нельзя: он может выйти мимо VPN, к провайдеру."
        )
    return {"tag": tag, "kept": False, "verdict": verdict, "reason": f"{reason} {guard_rescue_note()}"}


def guard_rescue_note() -> str:
    """What saves the network when DNS goes quiet -- said next to the warning.

    Without it the sentence above ends on "DNS перестанет отвечать" and reads
    as a dead end.  The rescue is real (the guard hands port 53 back to the
    firmware), but it is not free: from that moment the provider sees the names
    again, and the protection stays off until someone turns it back on.  Both
    halves have to be said, and neither of them at all when the guard is off.
    """

    if not watchdog_enabled():
        return "Сторож отключён настройкой — вернуть DNS роутеру автоматически будет некому."
    return (
        "Без имён сеть не останется: сторож заметит молчание и вернёт DNS роутеру, выключив "
        "защиту, — с этого момента имена снова видит провайдер, а включить функцию обратно "
        "нужно вручную."
    )


def _build_target(
    candidate: Dict[str, Any], runtime: Dict[str, Any], routing: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    tag = candidate["tag"]
    if candidate["kind"] == "outbound":
        return {
            "kind": "outbound",
            "tag": tag,
            "source": tag,
            "sources": [tag],
            "label": candidate["label"],
            "fallback": {"tag": "", "kept": False, "verdict": "none", "reason": "одиночный прокси, резерва нет"},
            "managed_balancer": None,
        }
    source = _find_balancer(runtime, tag) or {}
    managed = {
        "tag": BALANCER_TAG,
        "selector": list(candidate["selector"]),
        "strategy": copy.deepcopy(source.get("strategy") or {"type": "random"}),
    }
    strategy = managed["strategy"]
    if isinstance(strategy, dict) and _clean_tag(strategy.get("type")).lower() == "leastping":
        live = [
            item["tag"]
            for item in _proxy_outbounds(runtime)
            if any(item["tag"].startswith(prefix) for prefix in managed["selector"])
        ]
        upgraded = _probed_strategy(runtime, live)
        # Only ever upgrade: an uncovered leastPing clone stays what the owner wrote.
        if upgraded["type"] == "leastLoad":
            managed["strategy"] = upgraded
    # Carry the fallback over only when the whole chain stays inside proxies.
    # A fallback that ends at a freedom outbound would send 127.0.0.53 back to
    # the router and can create a DNS loop/leak, so that one is still dropped.
    plan = _fallback_plan(runtime, routing if isinstance(routing, dict) else {}, source)
    if plan["kept"]:
        managed["fallbackTag"] = plan["tag"]
    else:
        guard = _guard_fallback_tag(runtime, managed["selector"])
        if guard:
            managed["fallbackTag"] = guard
    return {
        "kind": "balancer",
        "tag": BALANCER_TAG,
        "source": tag,
        "sources": [tag],
        "label": candidate["label"],
        "fallback": plan,
        "managed_balancer": managed,
    }


def _selector_members(runtime: Dict[str, Any], selector: Iterable[Any]) -> list[str]:
    """Live proxy tags a balancer selector resolves to, in config order."""
    prefixes = [_clean_tag(value) for value in selector if _clean_tag(value)]
    return [
        item["tag"]
        for item in _proxy_outbounds(runtime)
        if any(item["tag"].startswith(prefix) for prefix in prefixes)
    ]


def _guard_fallback_tag(runtime: Dict[str, Any], selector: Iterable[Any]) -> str:
    """One of the balancer's own proxies, to stand in when the strategy picks nobody.

    A balancer that returns no node and has no ``fallbackTag`` does not stop the
    request: the core hands it to the default outbound, the first one of the
    merged config.  Where that is a freedom outbound, DNS would leave past the
    tunnel -- with every node cut by ``tolerance`` or simply dead.  Naming a
    member keeps the request inside the proxies; if that node is down too, DNS
    goes quiet, which is what the guard watches for.
    """
    members = _selector_members(runtime, selector)
    return members[0] if members else ""


def _stored_selection(state: Dict[str, Any]) -> list[str]:
    stored = state.get("target") if isinstance(state.get("target"), dict) else {}
    return normalize_target_request(stored.get("sources") or stored.get("source") or "")


def _combined_drift(
    runtime: Dict[str, Any], routing: Dict[str, Any], tags: list[str]
) -> Optional[Dict[str, Any]]:
    """A balancer built here drifts when one of its chosen proxies disappears."""
    managed = _find_managed_clone(routing)
    if not managed:
        return None
    live = {item["tag"] for item in _proxy_outbounds(runtime)}
    current = [tag for tag in tags if tag in live]
    snapshot = [str(value).strip() for value in managed.get("selector", []) if str(value).strip()]
    if current == snapshot:
        return None
    return {
        "source": ", ".join(tags),
        "managed": snapshot,
        "current": current,
        "managed_fallback": _clean_tag(managed.get("fallbackTag")),
        "current_fallback": "",
    }


def _find_managed_clone(routing: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    model = routing.get("routing") if isinstance(routing.get("routing"), dict) else {}
    balancers = model.get("balancers") if isinstance(model.get("balancers"), list) else []
    return next(
        (
            item
            for item in balancers
            if isinstance(item, dict) and _clean_tag(item.get("tag")) == BALANCER_TAG
        ),
        None,
    )


def _route_drift(runtime: Dict[str, Any], routing: Dict[str, Any], source_tag: str) -> Optional[Dict[str, Any]]:
    """Report a managed clone that no longer matches the balancer it came from.

    The clone is a snapshot taken at enable time.  Editing the original
    balancer afterwards leaves DNS on the stale selector, and an enable/disable
    round-trip is currently the only way to resync -- so at least say so.
    """
    source = _find_balancer(runtime, source_tag)
    if not source:
        return None
    managed = _find_managed_clone(routing)
    if not managed:
        return None
    current = _usable_selector(source, [item["tag"] for item in _proxy_outbounds(runtime)])
    snapshot = [str(value).strip() for value in managed.get("selector", []) if str(value).strip()]
    managed_fallback = _clean_tag(managed.get("fallbackTag"))
    plan = _fallback_plan(runtime, routing, source)
    if plan["kept"]:
        current_fallback = plan["tag"]
    elif not managed_fallback or managed_fallback in _selector_members(runtime, current):
        # Either a clone made before the guard fallback existed, or the guard
        # itself: any live member of the selector is as good as another.
        current_fallback = managed_fallback
    else:
        current_fallback = _guard_fallback_tag(runtime, current)
    if current == snapshot and current_fallback == managed_fallback:
        return None
    return {
        "source": source_tag,
        "managed": snapshot,
        "current": current,
        "managed_fallback": managed_fallback,
        "current_fallback": current_fallback,
    }


def normalize_target_request(requested: Any) -> list[str]:
    """Accept a single tag or a list of them, keeping order and dropping dupes."""
    values = requested if isinstance(requested, (list, tuple, set)) else [requested]
    result: list[str] = []
    for value in values:
        tag = _clean_tag(value)
        if tag and tag not in result:
            result.append(tag)
    return result


def _observatory_covers(runtime: Dict[str, Any], tags: Iterable[str]) -> bool:
    prefixes = [
        _clean_tag(value) for value in runtime.get("observatory_selectors", []) if _clean_tag(value)
    ]
    if not prefixes:
        return False
    return all(any(str(tag).startswith(prefix) for prefix in prefixes) for tag in tags)


def _probed_strategy(runtime: Dict[str, Any], tags: Iterable[str]) -> Dict[str, Any]:
    """Health-aware strategy for outbounds an observatory actually probes.

    Under ``burstObservatory`` a node counts as alive while any probe of its
    sample succeeded, and failed probes never enter its average delay -- so
    ``leastPing`` keeps choosing a dead or flapping node.  ``leastLoad`` can cut
    a node by its share of failed probes, which is what DNS needs.
    """
    if not _observatory_covers(runtime, list(tags)):
        return {"type": "random"}
    if runtime.get("observatory_kind") == KIND_BURST and not prefers_fast_node():
        settings: Dict[str, Any] = {"expected": LEAST_LOAD_EXPECTED, "tolerance": LEAST_LOAD_TOLERANCE}
        limit = max_rtt_ms()
        if limit > 0:
            # Nodes over the bound are skipped; if that leaves nobody, the
            # request goes to the fallbackTag, which stays inside the proxies.
            settings["maxRTT"] = "%dms" % limit
        return {"type": "leastLoad", "settings": settings}
    return {"type": "leastPing"}


def _build_combined_target(
    chosen: list[Dict[str, Any]], runtime: Dict[str, Any]
) -> Dict[str, Any]:
    """Balance DNS across several plain outbounds the user picked.

    Xray routes a rule to exactly one outbound or one balancer, so several
    proxies can only be combined by creating a balancer -- one the user does
    not otherwise have.  ``leastPing`` needs an observatory that actually
    probes these outbounds; without that coverage it would never pick a node,
    so fall back to ``random``.  Under ``burstObservatory`` the covered set
    gets ``leastLoad`` instead, which can drop a node by its failed probes.
    """
    tags = [item["tag"] for item in chosen]
    strategy = _probed_strategy(runtime, tags)
    return {
        "kind": "balancer",
        "tag": BALANCER_TAG,
        "source": "",
        "sources": tags,
        "label": "прокси: " + ", ".join(tags),
        # Nothing to inherit: this balancer is created here, not cloned.
        "fallback": {"tag": "", "kept": False, "verdict": "none", "reason": "собственный балансировщик, резерва нет"},
        "managed_balancer": {
            "tag": BALANCER_TAG,
            "selector": list(tags),
            "strategy": strategy,
            # See _guard_fallback_tag: without it an empty pick goes to the default outbound.
            "fallbackTag": tags[0],
        },
    }


def _select_target(
    runtime: Dict[str, Any],
    requested_tag: Any = "",
    routing: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    candidates = list_candidates(runtime, routing)
    usable = _usable_candidates(candidates)
    if not usable:
        raise DnsOverVlessError(
            "Не найден рабочий proxy-outbound или балансировщик Xray.",
            code="proxy_target_missing",
        )
    wanted = normalize_target_request(requested_tag)

    if not wanted:
        if len(usable) == 1:
            return _build_target(usable[0], runtime, routing)
        # Ambiguous: refuse rather than resurrect the old file-order guess.
        raise DnsOverVlessError(
            "Выберите маршрут для DNS: доступно несколько балансировщиков или прокси.",
            code="target_choice_required",
            details={"candidates": candidates, "default": default_candidate_tag(candidates)},
        )

    chosen: list[Dict[str, Any]] = []
    for tag in wanted:
        match = next((item for item in usable if item["tag"] == tag), None)
        if match is None:
            raise DnsOverVlessError(
                f"Маршрут «{tag}» недоступен для DNS-over-VLESS.",
                code="target_unavailable",
                details={"candidates": candidates},
            )
        chosen.append(match)

    if len(chosen) == 1:
        return _build_target(chosen[0], runtime, routing)

    balancers = [item["tag"] for item in chosen if item["kind"] == "balancer"]
    if balancers:
        raise DnsOverVlessError(
            "Балансировщик нельзя объединять с другими маршрутами — выберите либо один "
            "балансировщик, либо несколько прокси.",
            code="mixed_target_selection",
            details={"balancers": balancers, "candidates": candidates},
        )
    return _build_combined_target(chosen, runtime)


def _pass_node_options(
    runtime: Dict[str, Any], routing: Optional[Dict[str, Any]], selection: list[str]
) -> list[str]:
    """Plain outbounds that may carry the other record types, in route order.

    ``sockopt.dialerProxy`` names one outbound handler, so a balancer is
    spelled out into the outbounds it selects.  With no usable route to go on, every live
    proxy is offered rather than nothing: the caller still has to pick one.
    """
    candidates = list_candidates(runtime, routing if isinstance(routing, dict) else {})
    by_tag = {item["tag"]: item for item in candidates}
    live = [item["tag"] for item in candidates if item["kind"] == "outbound"]
    picked: list[str] = []

    def _add(tag: str) -> None:
        if tag in live and tag not in picked:
            picked.append(tag)

    for tag in selection:
        item = by_tag.get(_clean_tag(tag))
        if item is None:
            continue
        if item["kind"] == "outbound":
            _add(item["tag"])
            continue
        # A selector holds prefixes, not finished tags; spell them out into the
        # proxies they actually match, keeping the order the outbounds have.
        for prefix in item["selector"]:
            for node in live:
                if node.startswith(prefix):
                    _add(node)
    return picked or live


def _pick_pass_node(
    requested: Any,
    stored: Any,
    runtime: Dict[str, Any],
    routing: Optional[Dict[str, Any]],
    selection: list[str],
) -> str:
    """Which node carries the record types the built-in DNS cannot answer.

    The choice is remembered rather than recomputed on every write: the first
    node of a balancer changes whenever the user reorders their own selector,
    and a fragment that quietly followed along would read back as drift against
    a config this panel had itself written.
    """
    options = _pass_node_options(runtime, routing, selection)
    wanted = _clean_tag(requested)
    if wanted:
        if wanted not in options:
            raise DnsOverVlessError(
                f"Узел «{wanted}» не подходит для прочих типов записей: нужен прокси из выбранного маршрута.",
                code="pass_node_unavailable",
                details={"options": options},
            )
        return wanted
    kept = _clean_tag(stored)
    if kept and kept in options:
        return kept
    if not options:
        raise DnsOverVlessError(
            "Для прочих типов записей нужен хотя бы один прокси-outbound; балансировщик здесь указать нельзя.",
            code="pass_node_missing",
        )
    return options[0]


def _split_upstream(value: str) -> tuple[str, int]:
    """Address and port of an upstream; port is 0 when it is not spelled out.

    An IPv6 literal is full of colons, so a port only counts when it is either
    bracketed (``[::1]:5353``) or the single colon of an IPv4 address.
    """
    text = str(value or "").strip()
    for scheme in UPSTREAM_SCHEMES:
        if text.lower().startswith(scheme):
            # Inside a URL the port belongs to the scheme's own transport; the
            # panel keeps such upstreams as written and does not take it apart.
            rest = text[len(scheme):].split("/", 1)[0]
            if rest.startswith("["):
                return rest[1:].split("]", 1)[0], 0
            if rest.count(":") == 1:
                rest = rest.split(":", 1)[0]
            return rest, 0
    if text.startswith("["):
        host, _, tail = text[1:].partition("]")
        port = tail[1:] if tail.startswith(":") else ""
        return host, int(port) if port.isdigit() else 0
    if text.count(":") == 1:
        host, _, port = text.partition(":")
        return host, int(port) if port.isdigit() else 0
    return text, 0


def _upstream_host(value: str) -> str:
    """Host part of an upstream: bare address, or the host inside a URL."""
    return _split_upstream(value)[0]


def _upstream_port(value: str) -> int:
    """Port an upstream names, or 0 when it uses the default one."""
    return _split_upstream(value)[1]


def _upstream_text(item: Any) -> str:
    """A server entry as the user writes it, whatever form it has in the file."""
    if isinstance(item, dict):
        port = item.get("port")
        address = str(item.get("address") or "")
        return f"{address}:{int(port)}" if port and int(port) != LISTENER_PORT else address
    return str(item or "")


def _upstream_problem(value: str, allow_remote: bool = False) -> str:
    """Reason this upstream is unusable, or an empty string when it is fine.

    Only literal addresses are accepted: a hostname would itself need to be
    resolved before the resolver works.

    A loopback or private address is refused by default, because the address
    people type there by mistake is their own home resolver -- which belongs in
    the local-resolvers field instead.  ``allow_remote`` is the user saying
    they meant the other end: every server in this list is asked *through* the
    tunnel, so ``127.0.0.53`` is the exit node's own resolver, not ours.
    """
    text = str(value or "").strip()
    if not text:
        return "пустой адрес"
    if len(text) > 200:
        return "слишком длинный адрес"
    for scheme in UNSUPPORTED_SCHEMES:
        if text.lower().startswith(scheme):
            return (
                f"«{text}»: схему {scheme} ядро Xray не понимает — конфигурация запустится, "
                "а DNS перестанет отвечать. Шифрованный резолвер указывайте как "
                "https://<адрес>/dns-query"
            )
    host, port = _split_upstream(text)
    if not host:
        return f"«{text}»: не удалось разобрать адрес"
    if ":" in text and not text.lower().startswith(UPSTREAM_SCHEMES) and not text.startswith("["):
        # One colon and no digits after it is a typo, not an IPv6 literal.
        if text.count(":") == 1 and not port:
            return f"«{text}»: после двоеточия нужен номер порта"
    if port and not (1 <= port <= 65535):
        return f"«{text}»: недопустимый порт"
    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        return f"«{text}»: нужен IP-адрес, имя хоста пришлось бы резолвить до запуска DNS"
    if parsed.is_loopback and not allow_remote:
        return (
            f"«{text}»: адрес петли. Если это резолвер на выходном узле, "
            "отметьте «DNS-сервер на стороне выходного узла»"
        )
    if (parsed.is_private or parsed.is_link_local) and not allow_remote:
        return (
            f"«{text}»: локальный адрес. Домашний резолвер укажите в поле "
            "локальных DNS; резолвер на выходном узле — отметьте галочкой"
        )
    # ``::1`` counts as reserved as well as loopback; the loopback answer
    # above is the one that fits it, so it must not be condemned here.
    if parsed.is_multicast or parsed.is_unspecified or (parsed.is_reserved and not parsed.is_loopback):
        return f"«{text}»: адрес нельзя использовать как DNS-сервер"
    return ""


def normalize_upstreams(value: Any) -> list[str]:
    """Accept a list or a comma/space separated string, keeping order.

    A list read back from a fragment may hold server objects rather than
    strings -- that is how a port is written -- so those are folded back into
    the text form the user typed.
    """
    if isinstance(value, (list, tuple, set)):
        parts = [_upstream_text(item) for item in value]
    else:
        parts = re.split(r"[,;\s]+", str(value or ""))
    result: list[str] = []
    for part in parts:
        text = part.strip()
        if text and text not in result:
            result.append(text)
    return result


def validate_upstreams(value: Any, allow_remote: bool = False) -> list[str]:
    """Normalize and check upstreams, falling back to the default when empty."""
    upstreams = normalize_upstreams(value)
    if not upstreams:
        return list(DEFAULT_UPSTREAMS)
    if len(upstreams) > MAX_UPSTREAMS:
        raise DnsOverVlessError(
            f"Слишком много DNS-серверов: не больше {MAX_UPSTREAMS}.",
            code="upstreams_invalid",
        )
    problems = [
        problem
        for problem in (_upstream_problem(item, allow_remote) for item in upstreams)
        if problem
    ]
    if problems:
        raise DnsOverVlessError(
            "Проверьте список DNS-серверов: " + "; ".join(problems) + ".",
            code="upstreams_invalid",
            details={"problems": problems},
        )
    return upstreams


def _safe_upstreams(value: Any, allow_remote: bool = True) -> Optional[list[str]]:
    """Same check without raising: ``None`` when the list is not usable.

    Reading is permissive on purpose.  This is used to read back what is
    already written -- in the fragment or in this install's own notes -- and
    that was checked when it was written; refusing it now would report a
    config the panel wrote itself as edited by somebody else.  The length cap
    is not checked here for the same reason: it limits writing only.
    """
    try:
        upstreams = normalize_upstreams(value)
        if not upstreams:
            return None
        if any(_upstream_problem(item, allow_remote) for item in upstreams):
            return None
        return upstreams
    except Exception:
        return None


def _address_is_ours(parsed: Any) -> bool:
    """Does this address belong to the machine the panel runs on?

    The listener binds every interface, so a resolver at the router's own LAN
    address loops just as surely as one at 127.0.0.1.  Binding a throwaway
    socket is the cheapest honest answer: it succeeds only for an address that
    is actually assigned here.  When the probe cannot run we stay permissive —
    refusing a legitimate resolver would be worse than missing a loop.
    """
    if parsed.is_loopback:
        return True
    family = socket.AF_INET6 if parsed.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((str(parsed), 0))
        return True
    except OSError:
        return False
    except Exception:
        return False


def _parse_local_resolver(value: Any) -> Optional[Dict[str, Any]]:
    """Parse ``address`` or ``address:port`` for the LAN-side resolver.

    Unlike an upstream this one is *meant* to be a private address: it points
    at whatever still answers local names on the router or in the network.
    """
    text = str(value or "").strip()
    if not text:
        return None
    host, port = text, 53
    if text.startswith("["):
        host, _, tail = text[1:].partition("]")
        if tail.startswith(":"):
            port = int(tail[1:] or 53)
    elif text.count(":") == 1:
        host, _, raw_port = text.partition(":")
        try:
            port = int(raw_port)
        except ValueError:
            raise DnsOverVlessError(
                f"«{text}»: порт локального DNS должен быть числом.",
                code="local_resolver_invalid",
            )
    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        raise DnsOverVlessError(
            f"«{text}»: укажите IP-адрес локального DNS, имя хоста здесь не подойдёт.",
            code="local_resolver_invalid",
        )
    if not (1 <= port <= 65535):
        raise DnsOverVlessError(f"«{text}»: недопустимый порт.", code="local_resolver_invalid")
    if parsed.is_multicast or parsed.is_unspecified or parsed.is_reserved:
        raise DnsOverVlessError(
            f"«{text}»: адрес нельзя использовать как DNS-сервер.",
            code="local_resolver_invalid",
        )
    if port == LISTENER_PORT and _address_is_ours(parsed):
        raise DnsOverVlessError(
            f"«{text}»: по этому адресу отвечает сам DNS-over-VLESS — запрос вернулся бы к нему же "
            "и зациклился. Домашние имена знает резолвер прошивки, он слушает на другом порту: "
            "127.0.0.1:41100, и дальше по одному порту на политику доступа.",
            code="local_resolver_loop",
        )
    return {"address": str(parsed), "port": port}


LOCAL_DOMAIN_PREFIXES = ("domain:", "full:", "keyword:", "regexp:", "geosite:", "ext:")


def _normalize_local_domain(value: str) -> str:
    """Make a zone entry explicit.

    A bare string is a *substring* match for Xray: ``lan`` would also catch
    ``atlantic.com`` and quietly send it to the LAN resolver.  Prefix anything
    unqualified with ``domain:`` so it matches the zone and its subdomains.
    """
    text = str(value or "").strip().lower().strip(".")
    if not text:
        return ""
    if text.startswith(LOCAL_DOMAIN_PREFIXES):
        head, _, tail = text.partition(":")
        return f"{head}:{tail.strip()}" if tail.strip() else ""
    return "domain:" + text


def _parse_resolver_list(value: Any, *, limit: int, noun: str, code: str) -> list[Dict[str, Any]]:
    """Parse one or several resolvers — a network can have segments, each with
    its own server, and they are asked in the order given."""
    if value is None or value == "":
        return []
    result: list[Dict[str, Any]] = []
    for item in normalize_upstreams(value):
        parsed = _parse_local_resolver(item)
        if parsed and parsed not in result:
            result.append(parsed)
    if len(result) > limit:
        raise DnsOverVlessError(f"Слишком много {noun}: не больше {limit}.", code=code)
    return result


def _resolver_answers(label: str, timeout: float = FIRMWARE_PROBE_TIMEOUT) -> bool:
    """Отвечает ли резолвер по этому адресу вообще.

    Живость, а не правильность: годится любой ответ с нашим идентификатором,
    включая NXDOMAIN, — вопрос лишь в том, есть ли на том конце кто-то живой.
    Порт может слушаться, пока сам ``ndnproxy`` уже не отвечает, и такое
    молчание отличимо от уехавшего порта только запросом.

    Спрашивается несколько раз внутри одного срока: потерянная датаграмма —
    не молчание резолвера, а обычная для UDP потеря, и принимать её за отказ
    дорого. Каждая попытка идёт со своим идентификатором, поэтому запоздалый
    ответ на прошлый запрос не засчитывается за ответ на текущий.
    """
    try:
        parsed = _parse_local_resolver(label)
    except DnsOverVlessError:
        return False
    if not parsed:
        return False
    address = parsed["address"]
    port = int(parsed.get("port") or 53)
    budget = max(0.2, float(timeout or 0))
    attempts = max(1, FIRMWARE_PROBE_ATTEMPTS)
    deadline = time.monotonic() + budget
    per_attempt = max(0.2, budget / attempts)
    # Попытки считаются, а не отмеряются одним сроком: закрытый порт отвечает
    # отказом мгновенно, и цикл «пока не вышло время» превратился бы в штурм
    # этого порта датаграммами вместо двух вежливых запросов.
    for _attempt in range(attempts):
        left = deadline - time.monotonic()
        if left <= 0:
            break
        txid = random.randint(0, 65535)
        packet = _dns_query_packet(FIRMWARE_PROBE_DOMAIN, QTYPE_A, txid)
        data = b""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(min(per_attempt, left))
                sock.sendto(packet, (address, port))
                data, _peer = sock.recvfrom(4096)
        except Exception:  # noqa: BLE001 - молчание и есть ответ на наш вопрос
            data = b""
        if len(data) >= 12 and struct.unpack("!H", data[:2])[0] == txid:
            return True
    return False


def _pick_firmware_resolver(found: list[str]) -> list[str]:
    """Один адрес прошивки из найденных — первый, который отвечает.

    Записывать все три бессмысленно: список серверов в Xray — очередь, а не
    маршрутизация по клиенту, поэтому устройству из другой политики всё равно
    отвечает первый в списке.  Зато каждый молчащий сервер добавляет свой
    таймаут к промаху по домашнему имени: на живом роутере несуществующее имя
    в зоне ``lan`` отвечало 10 секунд против 3 с одним резолвером.

    Если не отвечает никто, берём первый: проба короткая и может прийтись на
    перезапуск ``ndnproxy``, а остаться вовсе без локального резолвера хуже —
    сторож перепроверит адрес через час.
    """
    for item in found:
        if _resolver_answers(item):
            return [item]
    return found[:1]


def _firmware_resolvers_applied(state: Dict[str, Any]) -> list[str]:
    """Адреса прошивки, записанные в конфигурацию прямо сейчас.

    Снимок пишет включение: сторожу нужно знать не намерение, а факт — что
    именно стоит во фрагменте, с чем сравнивать найденное. У состояния старше
    третьей версии снимка нет, там адреса прошивки лежат вперемешку со своими
    и узнаются так же, как при переходе.
    """
    value = state.get("firmware_resolvers_applied")
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    saved = [str(item) for item in (state.get("local_resolvers") or []) if str(item).strip()]
    return [item for item in saved if firmware_resolvers.looks_like_ours(item)]


def _own_local_resolvers(state: Dict[str, Any]) -> list[str]:
    """Резолверы, которые человек вписал сам, без адресов прошивки.

    До третьей версии оба вида лежали в одном списке: панель дописывала туда
    найденный адрес прошивки, и отличить его от домашнего резолвера можно было
    только по виду. Отличаем так же, как это уже делает часовой сторож, —
    ``firmware_resolvers.looks_like_ours``: адрес на петле в диапазоне портов
    прошивки её и есть, всё прочее человек указал сам.
    """
    saved = [str(item) for item in (state.get("local_resolvers") or []) if str(item).strip()]
    try:
        version = int(state.get("version") or 1)
    except (TypeError, ValueError):
        version = 1
    if version >= STATE_VERSION:
        return saved
    return [item for item in saved if not firmware_resolvers.looks_like_ours(item)]


def _parse_local_resolvers(value: Any) -> list[Dict[str, Any]]:
    return _parse_resolver_list(
        value, limit=MAX_LOCAL_RESOLVERS, noun="локальных DNS", code="local_resolver_invalid"
    )


def _parse_direct_resolvers(value: Any) -> list[Dict[str, Any]]:
    return _parse_resolver_list(
        value, limit=MAX_DIRECT_RESOLVERS, noun="прямых DNS", code="direct_resolver_invalid"
    )


def _direct_domains(value: Any) -> list[str]:
    """Domains resolved past the tunnel.  Empty means the feature is off: there
    is no sensible default list, it mirrors the user's own routing rules."""
    if value is None or value == "":
        return []
    result: list[str] = []
    for item in normalize_upstreams(value):
        normalized = _normalize_local_domain(item)
        if normalized and normalized not in result:
            result.append(normalized)
    if len(result) > MAX_DIRECT_DOMAINS:
        raise DnsOverVlessError(
            f"Слишком много доменов мимо туннеля: не больше {MAX_DIRECT_DOMAINS}.",
            code="direct_domains_invalid",
        )
    return result


def _host_text(value: Any, max_len: int = 300) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > max_len or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return ""
    return text


def _hosts_from_text(text: str) -> Dict[str, Any]:
    """The window's form: one ``name = address[, address]`` per line."""
    result: Dict[str, Any] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, answer = line.partition("=")
        name = name.strip()
        addresses = [item for item in re.split(r"[,;\s]+", answer) if item]
        if not sep or not name or not addresses:
            raise DnsOverVlessError(
                f"Строка {number} подмены адресов: нужно «имя = адрес», например "
                "«m.youtube.com = www.youtube.com».",
                code="hosts_invalid",
            )
        if name in result:
            raise DnsOverVlessError(
                f"Строка {number} подмены адресов: имя {name} уже указано выше.",
                code="hosts_invalid",
            )
        result[name] = addresses[0] if len(addresses) == 1 else addresses
    return result


def _hosts(value: Any) -> Dict[str, Any]:
    """User entries for ``dns.hosts``, in the form the core reads them.

    A key is any domain matcher Xray accepts (``full:``, ``domain:``,
    ``regexp:``...), a value is an address or a name -- one string or a list of
    them.  Nothing is lowercased: a ``regexp:`` key is case-sensitive, and the
    panel must write back exactly what it read, or its own file reads as drift.
    Empty means none.
    """
    if value is None or value == "" or value == {}:
        return {}
    if isinstance(value, str):
        value = _hosts_from_text(value)
        if not value:
            return {}
    if not isinstance(value, dict):
        raise DnsOverVlessError(
            "Статические записи DNS (hosts) должны быть объектом «имя → адрес».",
            code="hosts_invalid",
        )
    if len(value) > MAX_HOSTS:
        raise DnsOverVlessError(
            f"Слишком много статических записей DNS: не больше {MAX_HOSTS}.",
            code="hosts_invalid",
        )
    result: Dict[str, Any] = {}
    for raw_key, raw_value in value.items():
        key = _host_text(raw_key)
        if not key or key in result:
            raise DnsOverVlessError(
                f"Неверное имя в статических записях DNS: {raw_key!r}.",
                code="hosts_invalid",
            )
        if isinstance(raw_value, list):
            addresses = [_host_text(item, 253) for item in raw_value]
            ok = bool(addresses) and len(addresses) <= MAX_HOST_ADDRESSES and all(addresses)
            answer: Any = addresses
        else:
            answer = _host_text(raw_value, 253)
            ok = bool(answer)
        if not ok:
            raise DnsOverVlessError(
                f"Неверный адрес для {key} в статических записях DNS: "
                "нужен адрес или имя, либо список из них "
                f"(не больше {MAX_HOST_ADDRESSES}).",
                code="hosts_invalid",
            )
        result[key] = answer
    return result


def _declared_hosts(fragment: Any) -> Optional[Dict[str, Any]]:
    """``dns.hosts`` as the fragment on disk declares it, or None when the
    entry is not one this panel would write back unchanged."""
    dns_section = fragment.get("dns") if isinstance(fragment, dict) else None
    raw = dns_section.get("hosts") if isinstance(dns_section, dict) else None
    if raw is None:
        return {}
    try:
        hosts = _hosts(raw)
    except DnsOverVlessError:
        return None
    # An empty object is not written by the panel either: it drops the key.
    return hosts if hosts and hosts == raw else None


def _resolver_label(resolver: Dict[str, Any]) -> str:
    return "%s:%s" % (resolver["address"], resolver.get("port") or 53)


def _local_domains(value: Any) -> list[str]:
    """Zone list for the LAN resolvers: defaults when empty, otherwise yours.

    The list itself is free-form — a home network may use any private zone —
    so nothing here restricts *which* zones you add, only how many.
    """
    if value is None or value == "":
        return list(DEFAULT_LOCAL_DOMAINS)
    result: list[str] = []
    for item in normalize_upstreams(value):
        normalized = _normalize_local_domain(item)
        if normalized and normalized not in result:
            result.append(normalized)
    if len(result) > MAX_LOCAL_DOMAINS:
        raise DnsOverVlessError(
            f"Слишком много локальных зон: не больше {MAX_LOCAL_DOMAINS}.",
            code="local_domains_invalid",
        )
    return result or list(DEFAULT_LOCAL_DOMAINS)


def _split_local_zones(zones: list[str]) -> tuple[list[str], list[str]]:
    """Zones that must stay home, and zones a public resolver may answer.

    Only the global fallback is decided by this split now: the zones ride one
    server per resolver, and which of them may be retried elsewhere is not
    something Xray can be told per zone.
    """
    strict = [zone for zone in zones if zone in STRICT_LOCAL_ZONES]
    delegated = [zone for zone in zones if zone not in STRICT_LOCAL_ZONES]
    return strict, delegated


def _local_server(resolver: Dict[str, Any], domains: list[str]) -> Dict[str, Any]:
    """A resolver that answers its own zones and nothing else.

    ``skipFallback`` reads backwards: ``false`` does not mean "let the query
    fall through when I stay silent", it means "Xray may also use me for names
    I do not match".  A resolver like that sits ahead of the public upstreams
    and answers direct, so it wins every query -- and the whole of DNS quietly
    stops going through the tunnel.  Measured on a router: with ``false`` a
    domain outside the list came back from the local resolver's upstream, with
    ``true`` it did not.

    What keeps a silent resolver from killing its own zones is the global
    ``disableFallback``, not this flag: with the fallback on, a zone whose
    resolver does not answer still reaches a public upstream.  That was
    measured too, against a resolver address that answers nothing.
    """
    return {
        "address": resolver["address"],
        "port": int(resolver.get("port") or 53),
        "domains": domains,
        "skipFallback": True,
    }


def _dns_listener() -> Dict[str, Any]:
    """The listener that takes over port 53.

    Nothing is rewritten here.  The pass-through does need the destination
    replaced -- a client that asks the router itself aims at a private address,
    which means nothing on the far side of the tunnel -- but doing it in the
    listener would move the destination *port* too, and the capture rule below
    matches by port.  A resolver on 443 or 853 would then drag every connection
    to that port into the DNS outbound.  The DNS outbound rewrites the
    destination itself, after routing, where no such collision is possible.
    """
    return {
        "tag": LISTENER_TAG,
        "protocol": "dokodemo-door",
        "port": LISTENER_PORT,
        "settings": {"network": "tcp,udp"},
    }


def _dns_outbound(
    pass_node: str = "",
    upstreams: Optional[list[str]] = None,
    mark: Optional[int] = None,
    modern: bool = True,
    legacy_route: bool = False,
) -> Dict[str, Any]:
    """The DNS outbound, optionally letting the other record types through.

    Xray's built-in DNS answers A and AAAA and nothing else: MX, TXT, SRV,
    HTTPS, NS and SOA come back as ``NOERROR`` with no records, which a client
    reads as "no such record" and does not retry.  The pass-through hands those
    queries on instead, and ``sockopt.dialerProxy`` decides where they go --
    without it they would leave in the clear.  A balancer cannot be named there
    (Xray looks for an outbound handler and fails to start), so these types
    ride exactly one node.  ``legacy_route`` spells the same route the way the
    core wanted it before 26.9 (``proxySettings``); it is there to recognise a
    fragment written back then, never to write one.

    Two forms say this.  ``rules`` is the current one: ``hijack`` sends A and
    AAAA into the built-in DNS, ``direct`` hands the rest to the destination.
    ``nonIPQuery`` is what older cores understand; the core itself warns that
    it "will be removed soon", so it is written only where ``rules`` is not
    understood -- see ``_core_supports_dns_rules``.
    """
    outbound: Dict[str, Any] = {"tag": DNS_OUT_TAG, "protocol": "dns"}
    if pass_node:
        # Where a handed-on query goes: the address the client aimed at is
        # useless once it leaves the tunnel, so the first DNS server of the
        # list takes its place, port included.
        chosen = list(upstreams or DEFAULT_UPSTREAMS)[0]
        host, port = _split_upstream(chosen)
        address = host or DEFAULT_UPSTREAMS[0]
        settings: Dict[str, Any] = {}
        if modern:
            settings["rewriteAddress"] = address
            if port and port != LISTENER_PORT:
                settings["rewritePort"] = port
            # Query types are numbers here: the parser reads a string as a port
            # range and refuses names like "A".
            settings["rules"] = [
                {"action": "hijack", "qType": QTYPE_A},
                {"action": "hijack", "qType": QTYPE_AAAA},
                {"action": "direct"},
            ]
        else:
            settings["nonIPQuery"] = "skip"
            settings["address"] = address
            if port and port != LISTENER_PORT:
                settings["port"] = port
        outbound["settings"] = settings
        if legacy_route:
            outbound["proxySettings"] = {"tag": pass_node}
    sockopt: Dict[str, Any] = {}
    if mark is not None:
        # XKeen marks what Xray sends so its own traffic escapes the rules that
        # redirect everything else; an unmarked outbound here turns Entware
        # proxying off for the whole install.  See ``_service_mark``.
        sockopt["mark"] = int(mark)
    if pass_node and not legacy_route:
        # 26.9 dropped ``proxySettings`` outright -- the core refuses to build
        # this outbound and names the replacement in the error.  Every core the
        # panel meets understands ``dialerProxy``, so only it is written.
        sockopt["dialerProxy"] = pass_node
    if sockopt:
        outbound["streamSettings"] = {"sockopt": sockopt}
    return outbound


def _rule_dns_tag(rule_tag: str) -> str:
    return RULE_DNS_PREFIX + hashlib.sha256(rule_tag.encode("utf-8")).hexdigest()[:24]


def _is_rule_dns_tag(tag: Any) -> bool:
    return isinstance(tag, str) and re.fullmatch(RULE_DNS_PREFIX + r"[0-9a-f]{24}", tag) is not None


def _rule_dns_proxy_tags(runtime: Dict[str, Any]) -> set[str]:
    counts = Counter(item["tag"] for item in runtime["outbounds"])
    return {item["tag"] for item in _proxy_outbounds(runtime) if counts[item["tag"]] == 1}


_RULE_DNS_DOMAIN = re.compile(
    r"(?:full|domain):[\w.-]+|(?:geosite:|ext:[\w.-]+:)[\w-]+(?:@[\w-]+)*",
    re.ASCII,
)


def _rule_dns_candidates(runtime: Dict[str, Any], routing: Dict[str, Any]) -> list[Dict[str, Any]]:
    model = routing.get("routing")
    if not isinstance(model, dict) or not isinstance(model.get("rules"), list):
        return []
    rules = [rule for rule in model["rules"] if isinstance(rule, dict)]
    proxy_tags = _rule_dns_proxy_tags(runtime)
    tags = [_clean_tag(rule.get("ruleTag")) for rule in rules]
    counts = Counter(tags)
    candidates = []
    for rule, tag in zip(rules, tags):
        domains = rule.get("domain")
        outbound = _clean_tag(rule.get("outboundTag"))
        if (
            not tag or counts[tag] != 1 or _owned_rule(rule)
            or tag.startswith(xray_subscription_displacement.RULE_STAMP_PREFIX)
            or outbound not in proxy_tags or rule.get("type", "field") != "field"
            or set(rule) - {"ruleTag", "type", "domain", "outboundTag"}
            or not isinstance(domains, list) or not domains
            or not all(isinstance(domain, str) and _RULE_DNS_DOMAIN.fullmatch(domain) for domain in domains)
        ):
            continue
        candidates.append({"rule_tag": tag, "domains": domains, "outbound_tag": outbound})
    return candidates


def _rule_dns_transport_groups(runtime, candidates, ui_state_dir):
    tags = {row["outbound_tag"] for row in candidates} & runtime["transport_groups"]
    if not tags:
        return {}

    from services import xray_subscriptions

    state = xray_subscriptions.load_subscription_state(ui_state_dir)
    subscriptions = {row["id"]: row["name"] for row in state["subscriptions"]}
    names = {
        transport_groups.tag_for(tag): subscriptions.get(choice.get("subscription_id")) or tag
        for tag, choice in state.get(xray_subscriptions.ROUTE_MAPPINGS_KEY, {}).items()
    }
    outbounds = {row["tag"]: row for row in runtime["outbounds"]}
    labels = {"raw": "TCP", "ws": "WebSocket", "grpc": "gRPC", "splithttp": "XHTTP"}
    groups = {}
    for balancer in runtime["balancers"]:
        tag = balancer.get("tag")
        if tag not in tags:
            continue
        transports = {}
        for node_tag in balancer["selector"]:
            node = outbounds[node_tag]
            network = node["network"] or xray_subscriptions._default_transport_for_protocol(node["protocol"])
            if network in ("tcp", "raw") and node["security"] == "reality":
                label = "Reality"
            else:
                label = labels.get(network, network.upper())
            if label:
                transports[label] = None
        groups[tag] = {"name": names.get(tag, ""), "transports": list(transports)}
    return groups


def _resolve_rule_dns(
    value: Any, candidates: list[Dict[str, Any]], *, saved: Iterable[Dict[str, Any]] = ()
) -> list[Dict[str, Any]]:
    if not isinstance(value, list):
        raise DnsOverVlessError("Укажите список привязок DNS к правилам.", code="rule_dns_invalid")
    available = {item["rule_tag"]: item for item in candidates}
    saved_upstreams = {row["rule_tag"]: row["upstream"] for row in saved}
    rows = []
    seen = set()
    for item in value:
        tag = _clean_tag(item.get("rule_tag")) if isinstance(item, dict) else ""
        upstream = _clean_tag(item.get("upstream")) if isinstance(item, dict) else ""
        if tag not in available or tag in seen:
            raise DnsOverVlessError(f"Правило «{tag}» отсутствует, повторяется или больше не подходит для привязки DNS.", code="rule_dns_invalid")
        # Saved lists use ", " so a comma inside a legacy single DoH URL stays intact.
        upstreams = upstream.split(", ") if upstream and saved_upstreams.get(tag) == upstream else normalize_upstreams(upstream)
        if not upstreams:
            raise DnsOverVlessError(f"Укажите DNS-серверы для правила «{tag}».", code="rule_dns_invalid")
        try:
            upstreams = validate_upstreams(upstreams, allow_remote=True)
        except DnsOverVlessError as exc:
            raise DnsOverVlessError(f"DNS-серверы для правила «{tag}». {exc}", code="rule_dns_invalid") from exc
        rows.append({**available[tag], "upstream": ", ".join(upstreams)})
        seen.add(tag)
    return rows


def _ordered_rule_dns(rows: list[Dict[str, Any]], routing: Dict[str, Any]) -> list[Dict[str, Any]]:
    by_tag = {row["rule_tag"]: row for row in rows}
    return [
        by_tag[tag] for rule in (routing.get("routing") or {}).get("rules", [])
        if isinstance(rule, dict) and (tag := _clean_tag(rule.get("ruleTag"))) in by_tag
    ]


def _rule_dns_servers(rows: Iterable[Dict[str, Any]]) -> list[Dict[str, Any]]:
    servers = []
    for row in rows:
        upstreams = row["upstream"].split(", ")
        tag = _rule_dns_tag(row["rule_tag"])
        for index, upstream in enumerate(upstreams, 1):
            host, port = _split_upstream(upstream)
            servers.append({
                "address": upstream if upstream.lower().startswith(UPSTREAM_SCHEMES) else host,
                **({"port": port} if port and port != LISTENER_PORT else {}),
                "domains": row["domains"],
                "tag": tag,
                "skipFallback": True,
                # End the candidate list only after all resolvers of this rule.
                **({"finalQuery": True} if index == len(upstreams) else {}),
            })
    return servers


def _rule_dns_route(row: Dict[str, Any]) -> Dict[str, Any]:
    tag = _rule_dns_tag(row["rule_tag"])
    return {"type": "field", "inboundTag": [tag], "ruleTag": tag, "outboundTag": tag + "-via"}


def _rule_dns_outbound(row: Dict[str, Any], mark: Optional[int]) -> Dict[str, Any]:
    # A missing routing target would fall back to Xray's first outbound.
    # A missing dialerProxy fails the query instead.
    return {
        "tag": _rule_dns_tag(row["rule_tag"]) + "-via",
        "protocol": "freedom",
        "streamSettings": {"sockopt": {
            "dialerProxy": row["outbound_tag"],
            **({"mark": mark} if mark is not None else {}),
        }},
    }


def _rule_dns_drift(rows: list[Dict[str, Any]], candidates: list[Dict[str, Any]], routing: Dict[str, Any]) -> str:
    if not rows:
        return ""
    try:
        current = _ordered_rule_dns(_resolve_rule_dns(rows, candidates, saved=rows), routing)
    except DnsOverVlessError as exc:
        return str(exc)
    if current != rows:
        return "Домены или выходы связанных правил изменились. Сохраните основной routing в панели, чтобы обновить DNS."
    return ""


def _managed_fragment(
    upstreams: Optional[list[str]] = None,
    local_resolvers: Optional[list[Dict[str, Any]]] = None,
    local_domains: Optional[list[str]] = None,
    direct_resolvers: Optional[list[Dict[str, Any]]] = None,
    direct_domains: Optional[list[str]] = None,
    pass_node: str = "",
    mark: Optional[int] = None,
    modern: bool = True,
    legacy_route: bool = False,
    hosts: Optional[Dict[str, Any]] = None,
    rule_dns: Iterable[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    rule_dns = list(rule_dns)
    servers: list[Any] = []
    resolvers = list(local_resolvers or [])
    zones = list(local_domains or DEFAULT_LOCAL_DOMAINS)
    public_upstreams = list(upstreams or DEFAULT_UPSTREAMS)
    _strict_zones, delegated_zones = _split_local_zones(zones)
    # Listed before the public upstreams so the named zones are matched first;
    # with several segments Xray still tries the next local server.
    for resolver in resolvers:
        if zones:
            servers.append(_local_server(resolver, zones))
    # Domains routed past the tunnel: asked of the resolvers the user picked,
    # in order, and a miss still reaches a public upstream through VLESS rather
    # than leaving the name unresolved.
    bypass = list(direct_resolvers or [])
    bypass_zones = list(direct_domains or [])
    for resolver in bypass:
        if bypass_zones:
            servers.append(_local_server(resolver, bypass_zones))
    servers.extend(_rule_dns_servers(rule_dns))
    # A server without a port stays a plain string, exactly as it has always
    # been written: an installation configured earlier must keep byte-identical
    # config.  A port can only be said in the object form.
    for item in public_upstreams:
        host, port = _split_upstream(item)
        if port and port != LISTENER_PORT:
            servers.append({"address": host, "port": port})
        else:
            # A spelled-out ``:53`` is the default said out loud; dropping it
            # keeps one written form per server, so the read-back matches.
            servers.append(host if port else item)
    public_count = len(public_upstreams)
    # Every resolver above answers only its own zones, so a silent one can only
    # fall through by the global flag.  Zones that exist nowhere on the public
    # internet are the exception: retrying them abroad returns NXDOMAIN anyway
    # and hands over the names of the machines at home.
    needs_fallback = bool(resolvers and delegated_zones) or bool(bypass and bypass_zones)
    dns_section: Dict[str, Any] = {}
    # The user's static answers.  They have to live in this very file: the
    # core does not merge ``dns`` across fragments, a later file replaces the
    # whole section.  Written only when there are any, so an install without
    # them keeps a byte-identical fragment.
    if hosts:
        dns_section["hosts"] = dict(hosts)
    dns_section.update(
        {
            # Explicit public upstreams; the DNS outbound carries these UDP
            # requests through the selected VLESS route.
            "servers": servers,
            "queryStrategy": "UseIP",
            # A single upstream has nothing to fall back to, and forbidding the
            # fallback keeps Xray from trying anything else.  With several,
            # falling back to the next one is the reason they were listed.
            # The flag is global, so it also decides whether a delegated zone
            # may leave a silent local resolver for a public one: when such a
            # server exists, the fallback has to stay on even with one upstream.
            # For unmatched domains Xray must be able to skip dedicated resolvers.
            # Matched domains stop at the dedicated server with finalQuery.
            "disableFallback": public_count < 2 and not (needs_fallback or rule_dns),
            "tag": DNS_IN_TAG,
        }
    )
    return {
        "dns": dns_section,
        "inbounds": [_dns_listener()],
        "outbounds": [
            _dns_outbound(pass_node, public_upstreams, mark, modern, legacy_route),
            *(_rule_dns_outbound(row, mark) for row in rule_dns),
        ],
    }


def migrate_managed_fragment(*, configs_dir: str) -> Dict[str, Any]:
    """Bring the fragment on disk to the form the current cores accept.

    The panel used to write the route of the pass-through as ``proxySettings``.
    A core updated to 26.9 refuses that outright and does not start at all --
    and with no running Xray :func:`apply_action` refuses every request, so the
    owner can neither switch the feature off nor on.  Waiting for the guard to
    hand DNS back works, but it costs minutes of dead resolution and leaves the
    feature off.  So the repair happens here: at startup, without the core, and
    without asking.

    The running core is not restarted.  It keeps serving from the configuration
    it already loaded, and the corrected file is what it reads next time --
    including the restart the guard is about to attempt when the core is down.

    Repair the fallback flag on older fragments with a dedicated rule and one
    common resolver so unmatched domains can reach that resolver.
    """
    managed_path = os.path.join(configs_dir, MANAGED_FRAGMENT)
    if not os.path.isfile(managed_path):
        return {"action": "absent"}
    fragment = _read_json(managed_path, None)
    outbounds = (fragment or {}).get("outbounds") if isinstance(fragment, dict) else None
    first = next(iter(outbounds or []), None)
    # Require the panel's own DNS outbound before changing the fragment.
    if not isinstance(first, dict) or _clean_tag(first.get("tag")) != DNS_OUT_TAG:
        return {"action": "idle"}
    if first.get("protocol") != "dns":
        return {"action": "idle"}

    section = fragment.get("dns")
    servers = section.get("servers") if isinstance(section, dict) else None
    repair_fallback = (
        isinstance(servers, list) and section.get("tag") == DNS_IN_TAG and section.get("disableFallback") is True
        and any(isinstance(server, dict) and _is_rule_dns_tag(server.get("tag")) for server in servers)
        and sum(not isinstance(server, dict) or not server.get("domains") for server in servers) == 1
    )
    legacy_proxy = first.get("proxySettings")
    if not repair_fallback and not isinstance(legacy_proxy, dict):
        return {"action": "idle"}
    if repair_fallback:
        section["disableFallback"] = False
    node = ""
    if isinstance(legacy_proxy, dict):
        node = _clean_tag(legacy_proxy.get("tag"))
        first.pop("proxySettings")
        stream = first.get("streamSettings")
        stream = stream if isinstance(stream, dict) else {}
        sockopt = stream.get("sockopt")
        sockopt = sockopt if isinstance(sockopt, dict) else {}
        # A fragment carrying both spellings keeps the one the core still reads.
        if node and not _clean_tag(sockopt.get("dialerProxy")):
            sockopt["dialerProxy"] = node
        if sockopt:
            stream["sockopt"] = sockopt
        if stream:
            first["streamSettings"] = stream
    _atomic_write_json(managed_path, fragment)
    return {"action": "migrated", "node": node}


def _owned_rule(rule: Any) -> bool:
    if not isinstance(rule, dict):
        return False
    tag = _clean_tag(rule.get("ruleTag"))
    return _is_rule_dns_tag(tag) or tag in {
        PROXY_RULE_TAG,
        CAPTURE_RULE_TAG,
        LOCAL_RULE_TAG,
        DIRECT_RULE_TAG,
    }


def _rule_as_written(rule: Any) -> Any:
    """The rule in the spelling the panel writes, for comparing with its own.

    Xray has a single rule type, so ``"type": "field"`` says nothing and
    configs tidied for newer cores drop it.  A managed rule that lost only
    this key is still the panel's rule, not a hand-edited one.
    """
    if isinstance(rule, dict) and "type" not in rule:
        return {"type": "field", **rule}
    return rule


def _direct_outbound_tag(runtime: Dict[str, Any]) -> str:
    """Tag of a freedom outbound, i.e. the one that leaves the tunnel."""
    for item in runtime.get("outbounds", []):
        tag = _clean_tag(item.get("tag"))
        if _clean_tag(item.get("protocol")).lower() == "freedom" and not _is_rule_dns_tag(tag.removesuffix("-via")):
            return tag
    return ""


def _bypass_rule(
    resolvers: Optional[list[Dict[str, Any]]], direct_tag: str, rule_tag: str
) -> Optional[Dict[str, Any]]:
    """Send queries aimed at these resolvers straight out, never via VLESS."""
    items = list(resolvers or [])
    if not items or not direct_tag:
        return None
    addresses = []
    for resolver in items:
        address = str(resolver["address"])
        addresses.append(address + ("/128" if ":" in address else "/32"))
    return {
        "type": "field",
        "inboundTag": [DNS_IN_TAG],
        "ip": addresses,
        "outboundTag": direct_tag,
        "ruleTag": rule_tag,
    }


def _domains_routed_direct(runtime: Dict[str, Any], routing: Dict[str, Any]) -> list[str]:
    """Domains the user's own rules already send past the tunnel.

    Offered to the card as a starting list: the whole point of resolving them
    directly is that they are routed directly, so keeping a second copy of the
    list by hand would only let the two drift apart.
    """
    direct_tag = _direct_outbound_tag(runtime)
    if not direct_tag:
        return []
    model = routing.get("routing") if isinstance(routing.get("routing"), dict) else {}
    rules = model.get("rules") if isinstance(model.get("rules"), list) else []
    result: list[str] = []
    for rule in rules:
        if not isinstance(rule, dict) or _owned_rule(rule):
            continue
        if _clean_tag(rule.get("outboundTag")) != direct_tag:
            continue
        for item in rule.get("domain") or []:
            value = _normalize_local_domain(item)
            if value and value not in result and len(result) < MAX_DIRECT_DOMAINS:
                result.append(value)
    return result


def _local_rule(
    resolvers: Optional[list[Dict[str, Any]]], direct_tag: str
) -> Optional[Dict[str, Any]]:
    return _bypass_rule(resolvers, direct_tag, LOCAL_RULE_TAG)


def _direct_rule(
    resolvers: Optional[list[Dict[str, Any]]], direct_tag: str
) -> Optional[Dict[str, Any]]:
    return _bypass_rule(resolvers, direct_tag, DIRECT_RULE_TAG)


def _capture_rule() -> Dict[str, Any]:
    """The rule that hands the intercepted queries to the built-in DNS.

    It catches port 53 wherever it is aimed, which is what pulls in the devices
    carrying a hard-wired public resolver of their own.  Nothing else may be
    added to that port list: every connection to the added port would be
    swallowed by the DNS outbound along with the queries.
    """
    return {
        "type": "field",
        "network": "tcp,udp",
        "port": "53",
        "outboundTag": DNS_OUT_TAG,
        "ruleTag": CAPTURE_RULE_TAG,
    }


def _build_enabled_routing(
    routing: Dict[str, Any],
    target: Dict[str, Any],
    local_rule: Optional[Dict[str, Any]] = None,
    direct_rule: Optional[Dict[str, Any]] = None,
    rule_dns: Iterable[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    result = copy.deepcopy(routing if isinstance(routing, dict) else {})
    model = result.get("routing")
    if not isinstance(model, dict):
        model = {}
        result["routing"] = model
    rules = [item for item in model.get("rules", []) if not _owned_rule(item)]
    proxy_rule: Dict[str, Any] = {
        "type": "field",
        "inboundTag": [DNS_IN_TAG],
        "ruleTag": PROXY_RULE_TAG,
    }
    proxy_rule["balancerTag" if target["kind"] == "balancer" else "outboundTag"] = target["tag"]
    capture_rule = _capture_rule()
    # The bypass rules must be matched before the proxy rule, otherwise the
    # query for a home name would already be on its way through the tunnel.
    group_rules = [item for item in rules if isinstance(item, dict) and transport_groups.is_group(item.get("ruleTag"))]
    rules = [item for item in rules if item not in group_rules]
    model["rules"] = [
        *(_rule_dns_route(row) for row in rule_dns),
        *group_rules,
        *(item for item in (local_rule, direct_rule) if item),
        proxy_rule, capture_rule, *rules,
    ]

    balancers = [
        item
        for item in model.get("balancers", [])
        if not (isinstance(item, dict) and _clean_tag(item.get("tag")) == BALANCER_TAG)
    ]
    if target.get("managed_balancer"):
        balancers.append(copy.deepcopy(target["managed_balancer"]))
    if balancers or "balancers" in model:
        model["balancers"] = balancers
    return result


def _rebuild_local_rule(
    routing: Dict[str, Any],
    local_rule: Optional[Dict[str, Any]],
    direct_rule: Optional[Dict[str, Any]] = None,
    rule_dns: Iterable[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    """Replace our bypass rules in place, leaving the other managed rules alone."""
    result = copy.deepcopy(routing if isinstance(routing, dict) else {})
    model = result.get("routing")
    if not isinstance(model, dict):
        return result
    rules = [
        item
        for item in (model.get("rules") if isinstance(model.get("rules"), list) else [])
        if not (
            isinstance(item, dict)
            and (_clean_tag(item.get("ruleTag")) in {LOCAL_RULE_TAG, DIRECT_RULE_TAG}
                 or _is_rule_dns_tag(item.get("ruleTag")))
        )
    ]
    model["rules"] = [_rule_dns_route(row) for row in rule_dns] + [item for item in (local_rule, direct_rule) if item] + rules
    return result


def _build_disabled_routing(routing: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(routing if isinstance(routing, dict) else {})
    model = result.get("routing")
    if not isinstance(model, dict):
        return result
    if isinstance(model.get("rules"), list):
        model["rules"] = [item for item in model["rules"] if not _owned_rule(item)]
    if isinstance(model.get("balancers"), list):
        model["balancers"] = [
            item
            for item in model["balancers"]
            if not (isinstance(item, dict) and _clean_tag(item.get("tag")) == BALANCER_TAG)
        ]
    return result


def _conflicts(runtime: Dict[str, Any], routing: Dict[str, Any]) -> list[str]:
    conflicts: list[str] = []
    for item in runtime.get("inbound_ports", []):
        if int(item.get("port") or 0) == 53:
            conflicts.append(f"Порт 53 уже занят inbound {item.get('tag') or 'без тега'} ({item.get('file')}).")
    if DNS_IN_TAG in runtime.get("inbound_tags", set()) or LISTENER_TAG in runtime.get("inbound_tags", set()):
        conflicts.append("Теги DNS inbound уже используются в другом фрагменте.")
    outbound_tags = {_clean_tag(item.get("tag")) for item in runtime.get("outbounds", [])}
    if DNS_OUT_TAG in outbound_tags:
        conflicts.append(f"Outbound {DNS_OUT_TAG} уже существует в другом фрагменте.")
    if runtime.get("dns_fragments"):
        conflicts.append("В Xray уже настроен DNS-блок: " + ", ".join(runtime["dns_fragments"]) + ".")

    model = routing.get("routing") if isinstance(routing.get("routing"), dict) else {}
    for rule in model.get("rules", []) if isinstance(model.get("rules"), list) else []:
        if _owned_rule(rule) or not isinstance(rule, dict):
            continue
        if str(rule.get("port") or "").replace(" ", "") == "53" or DNS_IN_TAG in (
            rule.get("inboundTag") if isinstance(rule.get("inboundTag"), list) else []
        ):
            conflicts.append("В routing уже есть пользовательское правило DNS/port 53.")
            break
    return conflicts


def _presence_report(
    configs_dir: str, routing: Dict[str, Any], rule_dns: Iterable[Dict[str, Any]] = ()
) -> tuple[Dict[str, bool], Dict[str, Any]]:
    """Which managed objects are in place and intact, plus what was compared.

    The second half is what the verdicts were reached from -- the objects as
    found and as the panel would write them.  The window needs it to say what
    exactly was edited by hand, rather than only that something was.
    """
    managed_path = os.path.join(configs_dir, MANAGED_FRAGMENT)
    fragment = _read_json(managed_path, None)
    # The upstream list is user-configurable, so compare against a fragment
    # rebuilt from the servers this file declares: anything else that differs
    # (extra inbound, changed queryStrategy, wrong disableFallback) is caught.
    raw_servers = ((fragment or {}).get("dns") or {}).get("servers")
    raw_servers = raw_servers if isinstance(raw_servers, list) else []
    # The optional local resolvers are objects and always come first; the
    # public upstreams are plain strings after them.  One resolver may take two
    # entries — strict zones and delegated ones are declared separately — so
    # fold them back by address before rebuilding.
    # Objects in this list mean two different things: a local or bypass
    # resolver always names the zones it answers for, a public server with a
    # port names none.  That is the only difference, and it is enough.
    local_objs = [
        item
        for item in raw_servers
        if isinstance(item, dict) and item.get("address") and item.get("domains") and not _is_rule_dns_tag(item.get("tag"))
    ]
    declared = _safe_upstreams(
        [
            _upstream_text(item)
            for item in raw_servers
            if not (isinstance(item, dict) and (item.get("domains") or _is_rule_dns_tag(item.get("tag"))))
        ]
    )
    declared_resolvers: list[Dict[str, Any]] = []
    declared_zones: Dict[tuple[str, int], list[str]] = {}
    for item in local_objs:
        key = (str(item.get("address") or ""), int(item.get("port") or 53))
        if key not in declared_zones:
            declared_zones[key] = []
            declared_resolvers.append({"address": key[0], "port": key[1]})
        for zone in item.get("domains") or []:
            if zone not in declared_zones[key]:
                declared_zones[key].append(zone)
    model = routing.get("routing") if isinstance(routing.get("routing"), dict) else {}
    rules = model.get("rules") if isinstance(model.get("rules"), list) else []
    rules = [_rule_as_written(item) for item in rules]
    proxy_rule_obj = next((item for item in rules if _clean_tag(item.get("ruleTag")) == PROXY_RULE_TAG), None)
    local_rule_obj = next((item for item in rules if _clean_tag(item.get("ruleTag")) == LOCAL_RULE_TAG), None)
    direct_rule_obj = next((item for item in rules if _clean_tag(item.get("ruleTag")) == DIRECT_RULE_TAG), None)
    # Both groups are objects in the same ``servers`` list, and their zones may
    # legitimately look alike.  What tells them apart is the rule that sends
    # their traffic out: the bypass rule names exactly the addresses of its own
    # group, so the split comes from there rather than from guesswork.
    bypass_addresses = {
        str(value).split("/")[0].strip()
        for value in ((direct_rule_obj or {}).get("ip") or [])
        if str(value).strip()
    }
    local_declared = [item for item in declared_resolvers if item["address"] not in bypass_addresses]
    direct_declared = [item for item in declared_resolvers if item["address"] in bypass_addresses]

    def _zones_of(items: list[Dict[str, Any]]) -> Optional[list[str]]:
        for item in items:
            zones = declared_zones.get((item["address"], int(item["port"] or 53)))
            if zones:
                return zones
        return None

    # Whether the other record types are let through is written in the DNS
    # outbound itself, so read it back from there rather than from the panel's
    # own notes: a config the user edited by hand then reads as drift, which is
    # what it is.  Half of the pair (one key without the other) is not a
    # fragment this panel would write, so it reads back as no pass-through and
    # the comparison below reports the difference.
    declared_pass = ""
    # Which form the pass-through is written in: an install set up before the
    # move to ``rules`` keeps the deprecated one, and reading it as somebody's
    # hand edit would leave the panel unable to disable its own configuration.
    declared_modern = True
    # Where the route of the pass-through is written: ``sockopt.dialerProxy``
    # is the current spelling, ``proxySettings`` the one the core dropped in
    # 26.9.  Both are read back -- an install written before the move would
    # otherwise look hand-edited, and the panel refuses to touch those, which
    # is exactly the install that needs the new spelling.
    declared_legacy_route = False
    first_outbound = next(iter((fragment or {}).get("outbounds") or []), None)
    if isinstance(first_outbound, dict):
        settings = first_outbound.get("settings")
        stream = first_outbound.get("streamSettings")
        sockopt = stream.get("sockopt") if isinstance(stream, dict) else None
        route = _clean_tag(sockopt.get("dialerProxy")) if isinstance(sockopt, dict) else ""
        proxy_settings = first_outbound.get("proxySettings")
        if not route and isinstance(proxy_settings, dict):
            route = _clean_tag(proxy_settings.get("tag"))
            declared_legacy_route = bool(route)
        if isinstance(settings, dict) and route:
            if settings.get("nonIPQuery") == "skip":
                declared_pass = route
                declared_modern = False
            elif isinstance(settings.get("rules"), list) and settings.get("rules"):
                declared_pass = route
    declared_legacy_route = declared_legacy_route and bool(declared_pass)
    # The mark is read back from the fragment rather than from the config as it
    # stands now: a proxy added since then may carry a different one, and that
    # is not the panel's writing having drifted.
    declared_mark = None
    if isinstance(first_outbound, dict):
        stream = first_outbound.get("streamSettings")
        sockopt = stream.get("sockopt") if isinstance(stream, dict) else None
        raw_mark = sockopt.get("mark") if isinstance(sockopt, dict) else None
        if raw_mark is not None and not isinstance(raw_mark, bool):
            try:
                declared_mark = int(raw_mark)
            except (TypeError, ValueError):
                declared_mark = None
    # Static answers are the user's own and are written back as they stand;
    # only a form the panel could not write itself reads as drift.
    declared_hosts = _declared_hosts(fragment)
    expected_fragment = (
        _managed_fragment(
            declared,
            local_declared,
            _zones_of(local_declared),
            direct_declared,
            _zones_of(direct_declared),
            declared_pass,
            declared_mark,
            declared_modern,
            declared_legacy_route,
            declared_hosts,
            rule_dns,
        )
        if declared and declared_hosts is not None
        else None
    )
    exact_fragment = expected_fragment is not None and fragment == expected_fragment
    capture_rule_obj = next((item for item in rules if _clean_tag(item.get("ruleTag")) == CAPTURE_RULE_TAG), None)
    balancer_obj = next(
        (
            item
            for item in model.get("balancers", []) if isinstance(model.get("balancers"), list)
            if isinstance(item, dict) and _clean_tag(item.get("tag")) == BALANCER_TAG
        ),
        None,
    )
    runtime = _collect_runtime(configs_dir, routing)
    proxies = _proxy_outbounds(runtime)
    proxy_tags = {item["tag"] for item in proxies}
    selector = [str(value).strip() for value in (balancer_obj or {}).get("selector", []) if str(value).strip()]
    # The clone may keep a fallback, but only one that cannot reach ``direct``.
    managed_fallback = _clean_tag((balancer_obj or {}).get("fallbackTag"))
    safe_fallback = (not managed_fallback) or _fallback_verdict(runtime, routing, managed_fallback) == "safe"
    safe_balancer = bool(
        balancer_obj
        and selector
        and safe_fallback
        and all(any(tag.startswith(prefix) for tag in proxy_tags) for prefix in selector)
        and not any(prefix.lower() in {"direct", "block", DNS_OUT_TAG, "dns"} for prefix in selector)
    )
    safe_proxy_rule = bool(
        isinstance(proxy_rule_obj, dict)
        and proxy_rule_obj.get("type") == "field"
        and proxy_rule_obj.get("inboundTag") == [DNS_IN_TAG]
        and (
            (_clean_tag(proxy_rule_obj.get("balancerTag")) == BALANCER_TAG and safe_balancer and not proxy_rule_obj.get("outboundTag"))
            or (_clean_tag(proxy_rule_obj.get("outboundTag")) in proxy_tags and not proxy_rule_obj.get("balancerTag"))
        )
    )
    # The local rule is optional; when present it must be exactly the one we
    # would build for the resolver this fragment declares.
    expected_local = (
        _local_rule(local_declared, _direct_outbound_tag(runtime)) if local_declared else None
    )
    safe_local_rule = (local_rule_obj is None) or (
        expected_local is not None and local_rule_obj == expected_local
    )
    expected_direct = (
        _direct_rule(direct_declared, _direct_outbound_tag(runtime)) if direct_declared else None
    )
    safe_direct_rule = (direct_rule_obj is None) or (
        expected_direct is not None and direct_rule_obj == expected_direct
    )
    safe_capture_rule = capture_rule_obj == _capture_rule()
    found_rule_dns = [rule for rule in rules if isinstance(rule, dict) and _is_rule_dns_tag(rule.get("ruleTag"))]
    expected_rule_dns = [_rule_dns_route(row) for row in rule_dns]
    safe_rule_dns = found_rule_dns == expected_rule_dns == rules[:len(expected_rule_dns)]
    facts = {
        "fragment": fragment,
        "fragment_exists": os.path.isfile(managed_path),
        "raw_servers": raw_servers,
        "declared": declared,
        "declared_hosts": declared_hosts,
        "expected_fragment": expected_fragment,
        "service_mark": declared_mark,
        "proxy_rule": proxy_rule_obj,
        "capture_rule": capture_rule_obj,
        "local_rule": local_rule_obj,
        "expected_local": expected_local,
        "direct_rule": direct_rule_obj,
        "expected_direct": expected_direct,
        "balancer": balancer_obj,
        "selector": selector,
        "proxy_tags": proxy_tags,
        "managed_fallback": managed_fallback,
        "safe_fallback": safe_fallback,
        "safe_balancer": safe_balancer,
    }
    return {
        "fragment": exact_fragment,
        "fragment_owned": os.path.isfile(managed_path),
        "proxy_rule": safe_proxy_rule,
        "proxy_rule_owned": proxy_rule_obj is not None,
        "capture_rule": safe_capture_rule,
        "capture_rule_owned": capture_rule_obj is not None,
        "local_rule": safe_local_rule,
        "local_rule_owned": local_rule_obj is not None,
        "direct_rule": safe_direct_rule,
        "direct_rule_owned": direct_rule_obj is not None,
        "rule_dns": safe_rule_dns,
        "rule_dns_owned": bool(found_rule_dns or expected_rule_dns),
        "balancer": safe_balancer,
        "balancer_owned": balancer_obj is not None,
    }, facts


def _read_route_view(ui_state_dir: str, xray_configs_dir: str, routing_file: str) -> Dict[str, Any]:
    state = _load_state(ui_state_dir)
    routing, _raw = _read_routing_with_raw(routing_file)
    enabled = bool(state.get("enabled"))
    return {
        "enabled": enabled,
        "selection": _stored_selection(state) if enabled else [],
        "state": state,
        "routing": routing,
        "runtime": _collect_runtime(xray_configs_dir, routing),
        "presence": _presence_report(xray_configs_dir, routing, (state.get("rule_dns") or []) if enabled else [])[0],
    }


def _selection_drift(runtime: Dict[str, Any], routing: Dict[str, Any], selection: list[str]) -> Any:
    if not selection or not _find_managed_clone(routing):
        return None
    if len(selection) == 1:
        return _route_drift(runtime, routing, selection[0])
    return _combined_drift(runtime, routing, selection)


def _selection_survives(
    selection: list[str],
    state: Dict[str, Any],
    runtime: Dict[str, Any],
    routing: Dict[str, Any],
) -> bool:
    """Whether DNS can stay exactly as it is on the given configuration."""
    tags = {item["tag"] for item in _usable_candidates(list_candidates(runtime, routing))}
    if not selection or any(tag not in tags for tag in selection):
        return False
    if _selection_drift(runtime, routing, selection):
        return False
    if state.get("pass_non_ip"):
        live = {item["tag"] for item in _proxy_outbounds(runtime)}
        if _clean_tag(state.get("pass_non_ip_node")) not in live:
            return False
    return True


def _route_view_intact(view: Dict[str, Any]) -> bool:
    presence = view["presence"]
    if not _managed_config_complete(presence) or _managed_config_tampered(presence):
        return False
    return _selection_survives(view["selection"], view["state"], view["runtime"], view["routing"])


def _managed_config_complete(presence: Dict[str, bool]) -> bool:
    if not (presence.get("fragment") and presence.get("proxy_rule") and presence.get("capture_rule") and presence.get("rule_dns", True)):
        return False
    # BALANCER_TAG is optional when the assistant could route straight to one
    # proxy outbound.
    return True


def _managed_config_present(presence: Dict[str, bool]) -> bool:
    return any(
        presence.get(key)
        for key in (
            "fragment_owned",
            "proxy_rule_owned",
            "capture_rule_owned",
            "local_rule_owned",
            "direct_rule_owned",
            "rule_dns_owned",
            "balancer_owned",
        )
    )


def _managed_config_recognized(presence: Dict[str, bool]) -> bool:
    return any(presence.get(key) for key in ("fragment", "proxy_rule", "capture_rule", "balancer"))


def _managed_config_tampered(presence: Dict[str, bool]) -> bool:
    return any(
        presence.get(owned) and not presence.get(valid)
        for owned, valid in (
            ("fragment_owned", "fragment"),
            ("proxy_rule_owned", "proxy_rule"),
            ("capture_rule_owned", "capture_rule"),
            ("local_rule_owned", "local_rule"),
            ("direct_rule_owned", "direct_rule"),
            ("rule_dns_owned", "rule_dns"),
            ("balancer_owned", "balancer"),
        )
    )


# The window lists what was edited by hand; past this many lines a list stops
# being read, and the first few are enough to know where to look.
MAX_TAMPER_DETAILS = 8
# Which zone of the window a hand edit inside the fragment belongs to, by the
# start of its path.  Anything else is reported without a zone.
_FRAGMENT_ZONES = (("dns.servers", "servers"), ("dns.hosts", "hosts"), ("outbounds", "records"))


def _shown(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 60 else text[:57] + "…"


def _json_diff(actual: Any, expected: Any, path: str = "") -> list[tuple[str, str, Any, Any]]:
    """Where ``actual`` departs from ``expected``: (kind, path, found, wanted).

    Objects are compared key by key so the report names the field that was
    edited rather than the whole block; lists and plain values are compared
    as a whole.  ``kind`` is ``changed``, ``missing`` or ``extra``.
    """
    if isinstance(actual, dict) and isinstance(expected, dict):
        result: list[tuple[str, str, Any, Any]] = []
        for key in expected:
            sub = f"{path}.{key}" if path else str(key)
            if key not in actual:
                result.append(("missing", sub, None, expected[key]))
            else:
                result.extend(_json_diff(actual[key], expected[key], sub))
        for key in actual:
            if key not in expected:
                result.append(("extra", f"{path}.{key}" if path else str(key), actual[key], None))
        return result
    if actual == expected:
        return []
    return [("changed", path, actual, expected)]


def _diff_phrases(actual: Any, expected: Any, limit: int = 3) -> list[tuple[str, str]]:
    phrases: list[tuple[str, str]] = []
    for kind, path, found, wanted in _json_diff(actual, expected)[:limit]:
        where = path or "объект целиком"
        if kind == "missing":
            phrases.append((path, f"нет поля {where} (панель пишет {_shown(wanted)})"))
        elif kind == "extra":
            phrases.append((path, f"лишнее поле {where} = {_shown(found)}"))
        else:
            phrases.append((path, f"{where}: {_shown(found)} вместо {_shown(wanted)}"))
    return phrases


def _fragment_zone(path: str) -> str:
    for prefix, zone in _FRAGMENT_ZONES:
        if path == prefix or path.startswith(prefix + ".") or path.startswith(prefix + "["):
            return zone
    return ""


def _tamper_details(
    presence: Dict[str, bool], facts: Dict[str, Any], routing_file: str
) -> list[Dict[str, str]]:
    """What exactly was edited by hand in the panel's own objects.

    Only objects that are the panel's and fail the check are reported -- the
    same pairs ``_managed_config_tampered`` looks at -- each as one line saying
    where the object lives, what is there and what the panel expected.  The
    ``zone`` names the part of the window the line belongs to, so the window
    can mark it.
    """
    routing_name = os.path.basename(routing_file)
    lines: list[Dict[str, str]] = []

    def add(zone: str, text: str) -> None:
        lines.append({"zone": zone, "text": text})

    if presence.get("fragment_owned") and not presence.get("fragment"):
        fragment = facts.get("fragment")
        where = f"Файл {MANAGED_FRAGMENT}"
        if not isinstance(fragment, dict):
            add("", f"{where} не читается как JSON — Xray с ним не запустится.")
        elif facts.get("declared") is None:
            servers = [
                _upstream_text(item)
                for item in facts.get("raw_servers") or []
                if not (isinstance(item, dict) and item.get("domains"))
            ]
            problems = [p for p in (_upstream_problem(s, True) for s in normalize_upstreams(servers)) if p]
            if not servers:
                add("servers", f"{where}: в dns.servers нет ни одного DNS-сервера туннеля.")
            for problem in problems:
                add("servers", f"{where}, dns.servers: {problem}.")
        elif facts.get("declared_hosts") is None:
            add("hosts", f"{where}, dns.hosts: записано в виде, которого панель не пишет — ожидаются пары «имя: адрес».")
        else:
            for path, phrase in _diff_phrases(fragment, facts.get("expected_fragment")):
                add(_fragment_zone(path), f"{where}: {phrase}.")

    if presence.get("proxy_rule_owned") and not presence.get("proxy_rule"):
        rule = facts.get("proxy_rule") or {}
        reasons: list[str] = []
        if rule.get("type") != "field":
            reasons.append(f"type: {_shown(rule.get('type'))} вместо \"field\"")
        if rule.get("inboundTag") != [DNS_IN_TAG]:
            reasons.append(f"inboundTag: {_shown(rule.get('inboundTag'))} вместо {_shown([DNS_IN_TAG])}")
        balancer_tag = _clean_tag(rule.get("balancerTag"))
        outbound_tag = _clean_tag(rule.get("outboundTag"))
        if balancer_tag and outbound_tag:
            reasons.append("указаны и balancerTag, и outboundTag — должно быть что-то одно")
        elif balancer_tag and balancer_tag != BALANCER_TAG:
            reasons.append(f"balancerTag «{balancer_tag}» вместо «{BALANCER_TAG}»")
        elif balancer_tag and not facts.get("safe_balancer"):
            reasons.append(f"ведёт на балансировщик {BALANCER_TAG}, а он изменён вручную")
        elif outbound_tag and outbound_tag not in (facts.get("proxy_tags") or set()):
            reasons.append(f"outboundTag «{outbound_tag}» — не прокси-подключение, DNS-запросы ушли бы мимо туннеля")
        elif not balancer_tag and not outbound_tag:
            reasons.append("не указано, куда отправлять DNS-запросы: нет ни balancerTag, ни outboundTag")
        add("route", f"Правило {PROXY_RULE_TAG} в {routing_name}: " + "; ".join(reasons or ["изменено вручную"]) + ".")

    if presence.get("rule_dns_owned") and not presence.get("rule_dns"):
        add("rule-dns", f"Служебные правила отдельных DNS-привязок в {routing_name} не совпадают с настройкой панели.")

    def rule_lines(key: str, tag: str, wanted: Any, zone: str, missing: str) -> None:
        if not presence.get(key + "_owned") or presence.get(key):
            return
        if wanted is None:
            add(zone, f"Правило {tag} в {routing_name}: {missing}.")
            return
        phrases = [phrase for _path, phrase in _diff_phrases(facts.get(key), wanted)]
        add(zone, f"Правило {tag} в {routing_name}: " + "; ".join(phrases or ["изменено вручную"]) + ".")

    rule_lines("capture_rule", CAPTURE_RULE_TAG, _capture_rule(), "route", "")
    rule_lines(
        "local_rule", LOCAL_RULE_TAG, facts.get("expected_local"), "home",
        f"правило есть, а своих локальных DNS в файле {MANAGED_FRAGMENT} нет",
    )
    rule_lines(
        "direct_rule", DIRECT_RULE_TAG, facts.get("expected_direct"), "direct",
        f"правило есть, а DNS для доменов мимо туннеля в файле {MANAGED_FRAGMENT} нет",
    )

    if presence.get("balancer_owned") and not presence.get("balancer"):
        selector = facts.get("selector") or []
        proxy_tags = facts.get("proxy_tags") or set()
        reasons = []
        if not selector:
            reasons.append("selector пуст")
        for prefix in selector:
            if prefix.lower() in {"direct", "block", DNS_OUT_TAG, "dns"}:
                reasons.append(f"«{prefix}» в selector уводит запросы мимо туннеля")
            elif not any(tag.startswith(prefix) for tag in proxy_tags):
                reasons.append(f"«{prefix}» в selector не совпадает ни с одним прокси")
        if not facts.get("safe_fallback"):
            reasons.append(f"fallbackTag «{facts.get('managed_fallback')}» ведёт мимо туннеля")
        add("route", f"Балансировщик {BALANCER_TAG} в {routing_name}: " + "; ".join(reasons or ["изменён вручную"]) + ".")

    return lines[:MAX_TAMPER_DETAILS]


def _ndmc_path() -> str:
    return _resolve_ndmc()


# Ветка настроек opkg в RCI и потолок ожидания для неё.
#
# Замер на роутере 23.09.2026: `ndmc show running-config` отдаёт тот же факт за
# 145 мс, потому что печатает все 16,8 КБ конфига целиком, а сокращённых форм
# команды прошивка не принимает. Локальный RCI отвечает за 5 мс. Ждать дольше
# секунды смысла нет: запасной путь всё равно дешевле долгого ожидания.
_RCI_OPKG_PATH = "/rci/opkg"
_RCI_OPKG_TIMEOUT = 1.5


def _dns_override_from_rci() -> Optional[tuple[bool, str]]:
    """Спросить прошивку через RCI; None означает «спрашивай по-старому».

    RCI зеркалит включённые флаги (`ntp master` приходит как
    `{"master": true}`), а выключенные по умолчанию команды не показывает —
    ровно как и running-config. Поэтому отсутствие ключа читается так же, как
    сейчас читается отсутствие строки.
    """

    try:
        branch = fetch_rci_json(_RCI_OPKG_PATH, timeout=_RCI_OPKG_TIMEOUT)
    except Exception:  # noqa: BLE001 -- нет RCI, нет токена, не тот ответ
        return None
    if not isinstance(branch, dict):
        return None
    if "dns-override" not in branch:
        return False, "rci (команда отсутствует)"
    value = branch.get("dns-override")
    # Только явное «да» или «нет». Всё остальное — повод переспросить ndmc,
    # а не гадать: на этом ответе держится вывод «защита включена».
    if isinstance(value, bool):
        return value, "rci"
    return None


def _dns_override_status() -> tuple[Optional[bool], str]:
    from_rci = _dns_override_from_rci()
    if from_rci is not None:
        return from_rci
    if not _ndmc_path():
        return None, "ndmc не найден"
    try:
        run = run_ndmc("show running-config", timeout=10)
    except Exception as exc:
        return None, str(exc)
    if run.rc != 0:
        return None, (run.output or "ndmc error").strip()
    # ndmc emits terminal erase-prefixes (``\x1b[K``) even when stdout is not
    # a TTY.  Normalize those control sequences before inspecting the config.
    clean = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(run.stdout or ""))
    lines = [line.strip().lower() for line in clean.splitlines()]
    if any(line == "no opkg dns-override" or line.startswith("no opkg dns-override ") for line in lines):
        return False, "running-config"
    if any(line == "opkg dns-override" or line.startswith("opkg dns-override ") for line in lines):
        return True, "running-config"
    # Keenetic normally omits default/disabled commands from running-config.
    return False, "running-config (команда отсутствует)"


def _set_dns_override(enabled: bool) -> None:
    if not _ndmc_path():
        raise DnsOverVlessError("Не найден ndmc; настройка Keenetic недоступна.", code="ndmc_missing")
    command = "opkg dns-override" if enabled else "no opkg dns-override"

    # ``ndmc -c`` accepts exactly one command.  Passing a newline-separated
    # command stream (as the first implementation did) is parsed as a single
    # malformed argument on KeeneticOS 5.x and returns error 7405602.  Apply
    # the setting and persist it as two independent invocations instead.
    try:
        run = run_ndmc(command, timeout=15)
    except Exception as exc:
        raise DnsOverVlessError("Не удалось изменить DNS override Keenetic.", code="ndmc_failed", details=str(exc)) from exc
    output = run.output
    if run.rc != 0 or "% error" in output.lower() or "error:" in output.lower() or "command::base error" in output.lower():
        raise DnsOverVlessError("Keenetic отклонил команду DNS override.", code="ndmc_failed", details=output)

    try:
        save_run = run_ndmc("system configuration save", timeout=15)
    except Exception as exc:
        raise DnsOverVlessError(
            "Не удалось сохранить настройку DNS override Keenetic.",
            code="ndmc_failed",
            details=str(exc),
        ) from exc
    save_output = save_run.output
    if (
        save_run.rc != 0
        or "% error" in save_output.lower()
        or "error:" in save_output.lower()
        or "command::base error" in save_output.lower()
    ):
        raise DnsOverVlessError(
            "Не удалось сохранить настройку DNS override Keenetic.",
            code="ndmc_failed",
            details=save_output,
        )


def _port_53_is_held(proc_dir: str = "/proc") -> Optional[bool]:
    """Is port 53 held by a resolver, as opposed to merely used?

    ``bind()`` cannot answer this.  With UDP tproxy in force, Xray keeps
    sockets bound to ``<the address the client aimed at>:53`` so it can answer
    from the right source, and such a socket blocks ``bind(0.0.0.0, 53)`` while
    blocking nothing else: Xray itself listens on ``::`` and the two live side
    by side.  Measured on a live router, the panel refused to enable a feature
    that was perfectly able to run.

    A resolver owning the port is one bound to a wildcard address, so that is
    what is looked for here.  ``None`` means the tables could not be read --
    the caller falls back to the old probe rather than guessing.
    """
    wildcards = {"00000000", "0" * 32}
    seen_any = False
    for name in ("udp", "udp6", "tcp", "tcp6"):
        try:
            with open(os.path.join(proc_dir, "net", name), "r", encoding="utf-8") as handle:
                rows = handle.read().splitlines()[1:]
        except OSError:
            continue
        seen_any = True
        for row in rows:
            fields = row.split()
            if len(fields) < 4:
                continue
            local, state = fields[1], fields[3]
            address, _, port = local.partition(":")
            if port.lower() != "0035":
                continue
            # A TCP socket that is not listening is a conversation, not an owner.
            if name.startswith("tcp") and state.upper() != "0A":
                continue
            if address.lower().lstrip("0") == "" and address.lower() in wildcards:
                return True
    return False if seen_any else None


def _wait_for_port_53(
    *, should_be_free: bool, timeout: float = 8.0, proc_dir: str = "/proc"
) -> bool:
    """Wait until the firmware resolver releases (or reclaims) port 53.

    ``opkg dns-override`` is applied asynchronously by KeeneticOS.  Starting
    Xray before ndnproxy has released the socket would make the restart fail,
    while restoring the firmware resolver before Xray stops would race in the
    opposite direction.

    Who holds the port is read from the kernel's tables, not attempted with a
    ``bind``: see ``_port_53_is_held``.  Only where those tables cannot be read
    does the old bind probe stand in.
    """
    deadline = time.monotonic() + max(0.2, float(timeout or 0))
    while True:
        held = _port_53_is_held(proc_dir=proc_dir)
        if held is None:
            held = _port_53_bind_probe()
        if held == (not should_be_free):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)


def _port_53_bind_probe() -> bool:
    """Fallback for systems without ``/proc``: is the port refusing a bind?"""
    for sock_type in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        with socket.socket(socket.AF_INET, sock_type) as sock:
            try:
                sock.bind(("0.0.0.0", 53))
            except OSError:
                return True
    return False


def _xray_binary() -> str:
    return xray_transactions.xray_binary()


def _core_supports_rule_dns() -> bool:
    binary = _xray_binary()
    if not binary:
        return False
    try:
        result = subprocess.run([binary, "version"], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    match = re.search(r"(?m)^Xray\s+(\d+)\.(\d+)\.(\d+)\b", result.stdout)
    return bool(result.returncode == 0 and match and tuple(map(int, match.groups())) >= (26, 11, 9))


def _core_supports_dns_rules() -> bool:
    """Does this core understand the DNS outbound ``rules`` list?

    ``nonIPQuery`` is what older cores understand, and the current one warns it
    "will be removed soon"; both forms therefore have to be available.  The core
    itself is the only honest answer to which one it takes, so a throwaway config
    with a single rule is put to ``xray -test``.  A core that cannot be found or
    cannot be asked keeps the older form: writing a config the core refuses is
    worse than writing a deprecated one it accepts.
    """
    xray = _xray_binary()
    if not xray:
        return False
    probe = {
        "outbounds": [
            {
                "tag": DNS_OUT_TAG,
                "protocol": "dns",
                "settings": {"rules": [{"action": "hijack", "qType": QTYPE_A}]},
            }
        ]
    }
    try:
        with tempfile.TemporaryDirectory(prefix="xkeen-dns-rules-") as tmpdir:
            path = os.path.join(tmpdir, "probe.json")
            _atomic_write_json(path, probe)
            proc = subprocess.run(
                [xray, "-test", "-c", path],
                capture_output=True,
                text=True,
                timeout=max(5, int(os.environ.get("XKEEN_XRAY_TEST_TIMEOUT", "30"))),
                check=False,
            )
            return proc.returncode == 0
    except Exception:  # noqa: BLE001 - an unaskable core keeps the older form
        return False


def _stage_and_test(configs_dir: str, replacements: Dict[str, Optional[Dict[str, Any]]]) -> Dict[str, Any]:
    xray = _xray_binary()
    if not xray:
        raise DnsOverVlessError("Не найден бинарник Xray для обязательной проверки.", code="xray_missing")
    try:
        verdict = xray_transactions.check_staged(configs_dir, replacements, xray=xray, prefix="xkeen-dns-vless-")
    except Exception as exc:
        raise DnsOverVlessError("Не удалось проверить подготовленную конфигурацию Xray.", code="xray_preflight_failed", details=str(exc)) from exc
    if verdict.get("ok") is True:
        return {"ok": True, "stdout": str(verdict.get("stdout") or "")}
    if verdict.get("ok") is False:
        raise DnsOverVlessError(
            "Xray отклонил подготовленную конфигурацию; ничего не изменено.",
            code="xray_preflight_failed",
            details=str(verdict.get("details") or ""),
        )
    # Здесь, в отличие от подписок, непроверенное не пишется: функция забирает
    # у прошивки порт 53, и ошибка в конфиге оставила бы сеть без DNS.
    if verdict.get("reason") == "timeout":
        raise DnsOverVlessError("Проверка Xray превысила таймаут; ничего не изменено.", code="xray_preflight_timeout")
    raise DnsOverVlessError(
        "Не удалось проверить подготовленную конфигурацию Xray.",
        code="xray_preflight_failed",
        details=str(verdict.get("details") or ""),
    )


def _write_routing_preserving_comments(
    path: str, obj: Dict[str, Any], *, managed: bool = True
) -> None:
    """Write routing, keeping the user's own JSONC comments attached to rules.

    ``managed`` says whether this write leaves the feature switched on.  On the
    way out the header must not be written again -- it used to be, and the line
    then stayed in the file as if the user had put it there, outliving the
    feature it described.  It is still named as ours so the old one is dropped
    rather than kept as somebody's comment.
    """
    # Reuse the same semantic JSONC comment preservation path as subscription
    # routing sync. This keeps user comments attached to their rules.
    from services.xray_subscriptions import _write_jsonc_sidecar_if_changed

    _write_jsonc_sidecar_if_changed(
        path,
        obj,
        header=MANAGED_JSONC_HEADER if managed else "",
        drop_header=MANAGED_JSONC_HEADER,
        preserve_existing_comments=True,
    )
    _atomic_write_json(path, obj)


def plan_rule_dns_routing_save(configs_dir: str, routing_file: str, ui_state_dir: str, proposed: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Prepare the derived DNS config for the same preflight as its source."""
    state = _load_state(ui_state_dir)
    rows = state.get("rule_dns") or []
    if not (state.get("enabled") and rows):
        return None
    current, _raw = _read_routing_with_raw(routing_file)
    presence, facts = _presence_report(configs_dir, current, rows)
    if not (presence["fragment"] and presence["rule_dns"]):
        raise DnsOverVlessError("Служебные объекты привязок DNS были изменены вручную.", code="rule_dns_invalid")
    runtime = _collect_runtime(configs_dir, proposed, replacement=(routing_file, proposed))
    next_rows = _ordered_rule_dns(_resolve_rule_dns(rows, _rule_dns_candidates(runtime, proposed), saved=rows), proposed)
    result = copy.deepcopy(proposed)
    rules = result["routing"]["rules"]
    existing = [rule for rule in rules if isinstance(rule, dict) and _is_rule_dns_tag(rule.get("ruleTag"))]
    capture = next((rule for rule in rules if isinstance(rule, dict) and rule.get("ruleTag") == CAPTURE_RULE_TAG), None)
    if capture is None:
        raise DnsOverVlessError("В основном routing отсутствует служебное правило перехвата DNS.", code="rule_dns_invalid")
    expected = [_rule_dns_route(row) for row in next_rows]
    if next_rows == rows and [_rule_as_written(rule) for rule in existing] == expected == [_rule_as_written(rule) for rule in rules[:len(expected)]]:
        return None
    rules = [rule for rule in rules if rule not in existing]
    result["routing"]["rules"] = expected + rules

    fragment = facts["fragment"]
    servers = fragment["dns"]["servers"]
    first = next(index for index, server in enumerate(servers) if isinstance(server, dict) and _is_rule_dns_tag(server.get("tag")))
    count = sum(isinstance(server, dict) and _is_rule_dns_tag(server.get("tag")) for server in servers)
    servers[first:first + count] = _rule_dns_servers(next_rows)
    fragment["outbounds"][1:] = [_rule_dns_outbound(row, facts["service_mark"]) for row in next_rows]
    return {"routing": result, "fragment": fragment, "state": {**state, "rule_dns": next_rows}}


def validate_rule_dns_outbound_save(configs_dir: str, ui_state_dir: str, path: str, obj: Dict[str, Any]) -> None:
    if not ui_state_dir:
        return
    state = _load_state(ui_state_dir)
    rows = state.get("rule_dns") or []
    if not (state.get("enabled") and rows):
        return
    if os.path.realpath(path) == os.path.realpath(os.path.join(configs_dir, MANAGED_FRAGMENT)):
        if obj != _read_json(path, None):
            raise DnsOverVlessError("Служебный DNS-фрагмент изменяется через окно DNS-over-VLESS.", code="rule_dns_invalid")
        return
    # A transport group is recognised only together with its routing rule and
    # balancer, so the current routing has to be part of the runtime here.
    routing_file = os.path.join(configs_dir, os.path.basename(ROUTING_FILE))
    routing, _raw = _read_routing_with_raw(routing_file)
    live = _rule_dns_proxy_tags(_collect_runtime(configs_dir, routing, replacement=(path, obj)))
    for row in rows:
        if row["outbound_tag"] not in live:
            raise DnsOverVlessError(
                f"Выход «{row['outbound_tag']}» используется в DNS-привязке «{row['rule_tag']}». "
                "Сначала измените или снимите привязку.",
                code="rule_dns_invalid",
            )


def write_rule_dns_routing_save(plan: Dict[str, Any], configs_dir: str, routing_file: str, raw_path: str, ui_state_dir: str, raw: str) -> None:
    from services.xray_subscriptions import _collect_jsonc_comments_by_semantic_key, _render_jsonc_with_comments

    fragment_path = os.path.join(configs_dir, MANAGED_FRAGMENT)
    guard = xray_transactions.MemoryGuard(paths=[routing_file, raw_path, fragment_path, _state_path(ui_state_dir)])
    original = json.loads(strip_json_comments_text(raw))
    comments = _collect_jsonc_comments_by_semantic_key(raw, original, header=MANAGED_JSONC_HEADER)
    try:
        _atomic_write_json(routing_file, plan["routing"])
        _atomic_write_text(raw_path, _render_jsonc_with_comments(plan["routing"], comments, header=MANAGED_JSONC_HEADER))
        _atomic_write_json(fragment_path, plan["fragment"])
        _save_state(ui_state_dir, plan["state"])
    except Exception:
        guard.restore()
        raise


# Снимок нужен только для отката внутри операции, которая его сделала; после
# неё его никто не читает.  Без чистки каталоги копились с каждым включением.
# Снимок нужен только для отката внутри операции: интерфейс их не показывает,
# откатиться по ним нельзя.  Снимок удачной операции удаляется сразу, неудачной
# остаётся для разбора — не больше стольких последних.
FAILED_TRANSACTIONS_KEEP = 3


def _transactions_dir(ui_state_dir: str) -> str:
    return os.path.join(ui_state_dir, "dns-over-vless", "transactions")


def _prune_transactions(ui_state_dir: str, keep: int = FAILED_TRANSACTIONS_KEEP) -> None:
    xray_transactions.prune_transactions(_transactions_dir(ui_state_dir), keep)


def _snapshot(paths: Iterable[str], ui_state_dir: str) -> tuple[str, Dict[str, Any]]:
    return xray_transactions.snapshot(paths, _transactions_dir(ui_state_dir), keep=FAILED_TRANSACTIONS_KEEP)


def _drop_snapshot(snapshot_dir: str) -> None:
    shutil.rmtree(snapshot_dir, ignore_errors=True)


def _restore_snapshot(manifest: Dict[str, Any]) -> None:
    xray_transactions.restore_snapshot(manifest)


def _wait_for_xray(timeout: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if core_runtime().has("xray"):
            return True
        time.sleep(0.35)
    return core_runtime().has("xray")


def _dns_query_packet(domain: str, qtype: int, txid: int) -> bytes:
    """One standard recursive query, ready to send."""
    labels = [label.encode("ascii") for label in domain.strip(".").split(".") if label]
    qname = b"".join(bytes([len(label)]) + label for label in labels) + b"\x00"
    header = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0)
    return header + qname + struct.pack("!HH", int(qtype), 1)


def _probe_verdict(response: Dict[str, Any], *, accept_truncated: bool) -> bool:
    """Does this answer prove what the probe set out to prove?

    Records in the answer always do.  A truncated answer (``TC=1``) carries
    none, yet proves the query reached a server and came back -- which is the
    whole question for the pass-through probe, where an empty answer is the
    failure being looked for.  The plain health probe wants records.
    """
    if int(response.get("rcode") or 0) != 0:
        return False
    if int(response.get("answers") or 0) > 0:
        return True
    return bool(accept_truncated and response.get("truncated"))


def _dns_probe(
    domain: str = PROBE_DOMAIN,
    timeout: float = 7.0,
    qtype: int = QTYPE_A,
    accept_truncated: bool = False,
) -> Dict[str, Any]:
    """Probe the new listener with short retries while Xray warms up.

    Large configs with observatory/balancers can take several seconds after
    the service process appears before their inbounds accept packets.  A
    single query sent immediately after ``_wait_for_xray`` was therefore
    dropped on real routers even though the listener became healthy moments
    later.  Keep the operation fail-closed, but retry the exact same local DNS
    health check within the existing seven-second budget.
    """

    started = time.monotonic()
    deadline = started + max(1.0, float(timeout or 0))
    attempts = 0
    last_error = "timeout"
    last_response: Dict[str, Any] = {}

    # Keenetic's Xray listener may bind the LAN address (and IPv6 wildcard)
    # rather than loopback.  Discover the local source address without sending
    # traffic so the health check works on both variants.
    probe_hosts: list[str] = []
    configured_host = str(os.environ.get("XKEEN_DNS_PROBE_HOST") or "").strip()
    if configured_host:
        probe_hosts.append(configured_host)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route_sock:
            route_sock.connect(("8.8.8.8", 53))
            local_host = str(route_sock.getsockname()[0] or "").strip()
            if local_host:
                probe_hosts.append(local_host)
    except Exception:
        pass
    probe_hosts.extend(("127.0.0.1", "127.0.0.53"))
    probe_hosts = list(dict.fromkeys(host for host in probe_hosts if host))

    while attempts < DNS_PROBE_ATTEMPTS and time.monotonic() < deadline:
        attempts += 1
        txid = random.randint(0, 65535)
        packet = _dns_query_packet(domain, qtype, txid)
        remaining = max(0.2, deadline - time.monotonic())
        attempt_timeout = min(2.25, remaining)
        data = b""
        for host in probe_hosts:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(min(0.8, attempt_timeout))
                    sock.sendto(packet, (host, 53))
                    data, _peer = sock.recvfrom(4096)
                break
            except Exception as exc:
                last_error = str(exc)
                continue
        if not data:
            if attempts < DNS_PROBE_ATTEMPTS:
                time.sleep(min(0.35, max(0.0, deadline - time.monotonic())))
            continue
        if len(data) < 12:
            last_error = "короткий DNS-ответ"
            continue
        rid, flags, _qd, answers, _ns, _ar = struct.unpack("!HHHHHH", data[:12])
        rcode = flags & 0x000F
        truncated = bool(flags & 0x0200)
        last_response = {"answers": answers, "rcode": rcode, "truncated": truncated}
        if rid == txid and _probe_verdict(last_response, accept_truncated=accept_truncated):
            return {
                "ok": True,
                "answers": answers,
                "rcode": rcode,
                "truncated": truncated,
                "attempts": attempts,
                "latency_ms": round((time.monotonic() - started) * 1000),
            }
        last_error = f"некорректный DNS-ответ (rcode={rcode}, answers={answers})"

    return {
        "ok": False,
        "error": last_error,
        "attempts": attempts,
        "latency_ms": round((time.monotonic() - started) * 1000),
        **last_response,
    }


def _emergency_release(
    *, configs_dir: str, routing_file: str, ui_state_dir: str, restart_xkeen: Callable[..., Any], reason: str
) -> Dict[str, Any]:
    """Give port 53 back to KeeneticOS after the core stayed down.

    Unlike :func:`apply_action` this path never rolls back.  Its whole purpose
    is to restore name resolution for the LAN, so a partial failure must not
    put the DNS override back on.  Order matters: drop the managed config
    first, because a core that recovers while ndnproxy already holds port 53
    would fail to bind and stay down.
    """
    steps: list[str] = []
    routing, _raw = _read_routing_with_raw(routing_file)
    managed_path = os.path.join(configs_dir, MANAGED_FRAGMENT)

    # The captured devices come back to the firmware first.  A rule that sends
    # them to a port Xray no longer holds leaves them without DNS at all --
    # worse than the interception this feature undoes.
    try:
        steps.append("capture_removed" if dns_client_capture.remove() else "capture_absent")
    except Exception as exc:  # noqa: BLE001
        steps.append(f"capture_failed:{exc}")

    try:
        _write_routing_preserving_comments(
            routing_file, _build_disabled_routing(routing), managed=False
        )
        steps.append("routing_cleared")
    except Exception as exc:  # noqa: BLE001
        steps.append(f"routing_failed:{exc}")
    try:
        os.remove(managed_path)
        steps.append("fragment_removed")
    except FileNotFoundError:
        steps.append("fragment_absent")
    except Exception as exc:  # noqa: BLE001
        steps.append(f"fragment_failed:{exc}")

    state = _load_state(ui_state_dir)
    desired = bool(state.get("original_dns_override", False))
    try:
        _set_dns_override(desired)
        steps.append("dns_override_restored")
    except Exception as exc:  # noqa: BLE001
        steps.append(f"dns_override_failed:{exc}")

    try:
        restart_xkeen(source="dns-over-vless-watchdog-release")
        steps.append("core_restart_requested")
    except Exception as exc:  # noqa: BLE001
        steps.append(f"core_restart_failed:{exc}")

    released = {
        "released_at": int(time.time()),
        "reason": reason,
        "steps": steps,
    }
    state["enabled"] = False
    state["watchdog"] = released
    try:
        _save_state(ui_state_dir, state)
    except Exception:
        pass
    return released


# The health check, the restart budget and the release live in
# ``services.dns_guard`` now: both DNS assistants take port 53 the same way,
# so one guard watches whichever of them is on instead of this module
# assuming Xray is the only core that can answer.  ``_emergency_release``
# above stays here because only this module knows how to undo its own
# fragment and routing.


# Почему восстановление правила захвата не удалось в последний раз. Сторож
# ловит исключение и пишет его себе в счётчики, где оно и остаётся: окно
# показывало «правило не действует», не умея сказать почему. Запоминаем здесь,
# в том же процессе, где сторож и живёт.
_LAST_CAPTURE_NOTE: Dict[str, Any] = {}


def last_capture_error() -> str:
    return str(_LAST_CAPTURE_NOTE.get("error") or "")


def drop_stale_capture_macs(
    report: Dict[str, Any],
    *,
    ui_state_dir: str,
) -> List[Dict[str, str]]:
    """Take away the rules that have nothing left to bring back.

    A device is ticked because its policy was taking its DNS away.  Once it
    leaves that policy it arrives on its own, the tick is no longer drawn for
    it -- and the rule stayed anyway, held by a list of macs that outlives the
    device's stay in a policy.  What the window showed and what the router held
    were then two different things, with no way to tell from the window.

    Runs on the report the window has already collected, so it costs nothing
    extra to ask, and it moves only what the report is certain about: a device
    the firmware did not mention this time keeps its rule.  The firewall is
    brought in line first -- a saved choice the chain does not match is the
    very split this is here to close.
    """
    clients = report.get("clients") if isinstance(report, dict) else None
    if not report.get("ok") or report.get("available") is False or not clients:
        return []
    state = _load_state(ui_state_dir)
    if not state.get("enabled") or not state.get("capture_clients"):
        # No chain exists, so there is nothing to take away; the list waits for
        # the switch to come back on.
        return []
    wanted = _safe_capture_macs(state.get("capture_macs"))
    known = {str(item.get("mac") or ""): item for item in clients if item.get("mac")}
    stale = [mac for mac in wanted if mac in known and not known[mac].get("can_capture")]
    if not stale:
        return []
    kept = [mac for mac in wanted if mac not in stale]
    try:
        dns_client_capture.ensure(kept)
    except Exception:  # noqa: BLE001 - the choice stays as it was
        return []
    _save_state(ui_state_dir, {**state, "capture_macs": kept, "capture_clients": bool(kept)})
    for mac in stale:
        known[mac]["captured"] = False
    capture = report.get("capture")
    if isinstance(capture, dict):
        capture["macs"] = [mac for mac in capture.get("macs") or [] if mac not in stale]
    return [{"mac": mac, "title": str(known[mac].get("title") or mac)} for mac in stale]


def apply_client_capture(
    *,
    ui_state_dir: str,
    capture_clients: Any,
    capture_macs: Any,
) -> Dict[str, Any]:
    """Put the chosen devices' rules in place without touching the protection.

    Ticking a device is a change to the firewall, not to DNS-over-VLESS
    itself: the chain is already there and only its rules move.  Sending the
    choice with ``enable`` -- the only way there used to be -- meant switching
    the protection off and on again to add one phone, which hands names back
    to the provider for the length of the round trip.

    The firewall is brought in line first and the choice is saved only if that
    worked, the same order ``drop_stale_capture_macs`` already keeps: a saved
    list the chain does not match is exactly the split both are here to close.
    """
    state = _load_state(ui_state_dir)
    before = _safe_capture_macs(state.get("capture_macs"))
    wanted_on = bool(capture_clients) if capture_clients is not None else bool(state.get("capture_clients"))
    wanted = _safe_capture_macs(capture_macs) if capture_macs is not None else before
    if not wanted_on:
        wanted = []
    added = [mac for mac in wanted if mac not in before]
    removed = [mac for mac in before if mac not in wanted]
    # A chain exists only while the protection runs; with it off there is
    # nothing to put the rules into, and the choice simply waits for the
    # switch, exactly as it does today.
    applied = bool(state.get("enabled"))
    if applied:
        try:
            dns_client_capture.ensure(wanted)
        except Exception as exc:  # noqa: BLE001 -- окно показывает причину
            _LAST_CAPTURE_NOTE["error"] = str(exc)
            raise DnsOverVlessError(
                "Не удалось изменить правила устройств в firewall; выбор остался прежним.",
                code="capture_failed",
                details=str(exc),
            ) from exc
        _LAST_CAPTURE_NOTE.pop("error", None)
    _save_state(
        ui_state_dir,
        {**state, "capture_macs": wanted, "capture_clients": bool(wanted) and wanted_on},
    )
    return {
        "ok": True,
        "applied": applied,
        "added": added,
        "removed": removed,
        "capture_macs": wanted,
        "capture_clients": bool(wanted) and wanted_on,
    }


def _core_log(level: str, msg: str, **extra: Any) -> None:
    """core.log when the panel has one; never raises, never required."""
    try:
        from core.logging import core_log
    except Exception:  # noqa: BLE001 - a module run on its own has no journal
        return
    core_log(level, msg, **extra)


FIRMWARE_EVENT_WINDOW = 90.0
_FIRMWARE_RECORD_RE = re.compile(
    r"^[A-Z] \[([A-Z][a-z]{2})\s+(\d{1,2}) (\d{2}):(\d{2}):(\d{2})\] ([^:]+): (.*)$"
)
_FIRMWARE_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_TERMINAL_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def parse_firmware_events(text: str, window: float = FIRMWARE_EVENT_WINDOW) -> Any:
    """What the firmware did in the last ``window`` seconds of ``show log``.

    Returns ``(events, rebuilt)``: the ``Hotspot::Manager`` records -- policy
    and access changes, quoted as the firmware wrote them -- and whether a
    ``Netfilter`` record says the firewall was rebuilt.  ``None`` when the text
    holds no record at all.

    The window is measured from the last record, not from the panel's clock:
    reading the log leaves a session record of its own, so the last one is
    "now" on the firmware's clock, and a Python without the router's time zone
    cannot shift it.  The log carries no year either -- a record later than
    "now" belongs to the year before.

    Why the log and not the firewall: after any rebuild XKeen's netfilter hook
    puts its own rule back on top, so the rule found above ours looks the same
    whether a policy was changed or XKeen restarted (measured on the bench,
    12.09.2026).
    """
    from datetime import datetime, timedelta

    records: List[List[Any]] = []
    for raw in str(text or "").splitlines():
        line = _TERMINAL_ESCAPE_RE.sub("", raw).rstrip()
        match = _FIRMWARE_RECORD_RE.match(line)
        if match:
            month, day, hour, minute, second, ident, message = match.groups()
            try:
                stamp = datetime(
                    2000, _FIRMWARE_MONTHS.index(month) + 1, int(day), int(hour), int(minute), int(second)
                )
            except ValueError:
                stamp = None
            records.append([stamp, ident.strip(), message.strip(), f"{hour}:{minute}:{second}"])
        elif records and line.strip() and raw[:1].isspace():
            # A long record goes on over indented lines.
            records[-1][2] = f"{records[-1][2]} {line.strip()}"
    dated = [record for record in records if record[0] is not None]
    if not dated:
        return None
    now = dated[-1][0]
    events: List[str] = []
    rebuilt = False
    for stamp, ident, message, clock in dated:
        if stamp > now:
            try:
                stamp = stamp.replace(year=1999)
            except ValueError:
                continue
        if ident != "ndm" or now - stamp > timedelta(seconds=window):
            continue
        if message.startswith("Hotspot::Manager:"):
            item = f"{message[len('Hotspot::Manager:'):].strip().rstrip(' .')} ({clock})"
            if item not in events:
                events.append(item)
        elif message.startswith("Netfilter::"):
            rebuilt = True
    # A reboot applies a rule per host; the last few are the ones to show.
    return events[-3:], rebuilt


def _firmware_events() -> Any:
    """Recent firmware events for the journal line; ``None`` when unreadable."""
    try:
        run = run_ndmc("show log", timeout=10)
    except Exception:  # noqa: BLE001 - the line says the log was not read
        return None
    if run.rc != 0 and not run.stdout:
        return None
    return parse_firmware_events(run.stdout or "")


def _describe_capture_repair(result: Dict[str, Any], firmware: Any = None) -> str:
    """One sentence a user can read in core.log: what was mended and why.

    ``firmware`` is what ``parse_firmware_events`` found, ``None`` when the log
    could not be read.  The firmware's own words answer the question a user's
    report is sent for -- was a policy changed just before -- and nothing is
    guessed from the rule that happened to be on top.
    """
    repairs = list(result.get("repairs") or [])
    jump_was = int(result.get("jump_was") or 0)
    events, rebuilt = firmware if firmware is not None else ([], False)
    applied = f" Перед этим прошивка применила: {'; '.join(events)}." if events else ""
    head = "DNS-over-VLESS: правило устройств восстановлено — "
    if "removed" in repairs:
        return "DNS-over-VLESS: лишнее правило устройств снято — выбранных устройств больше нет."
    if "chain" in repairs:
        return (
            head
            + "цепочка правил панели пропала и создана заново. "
            + "Обычно так бывает после перезагрузки роутера или полного сброса firewall."
            + applied
        )
    parts: List[str] = []
    if "rules" in repairs:
        parts.append("правила устройств не совпадали с выбором или адресами роутера и переписаны")
    if "jump" in repairs:
        if jump_was:
            parts.append(f"оно снова стоит первым, а было на месте {jump_was}")
        else:
            parts.append("переход в правила панели пропал и поставлен заново")
    text = head + "; ".join(parts) + "."
    if firmware is None:
        return text + " Журнал прошивки прочитать не удалось."
    if events or "jump" not in repairs:
        return text + applied
    if rebuilt:
        return text + " Прошивка перестроила firewall, но смены политики доступа в её журнале нет."
    return text + " Событий прошивки за последние полторы минуты нет — вероятно, правила переставил сам XKeen."


def reapply_client_capture(*, ui_state_dir: str) -> Dict[str, Any]:
    """Put the capture chain back the way this install asked for it.

    The firmware rebuilds its own firewall chains whenever policies or
    interfaces change, and our jump can end up below the redirect it is meant
    to precede -- where it is decoration.  The guard calls this on every
    healthy tick, so it has to be cheap when there is nothing to do.

    Every repair leaves one line in core.log.  Without it a user's report shows
    a chain in order and nothing else: whether a policy was changed, and who
    pushed the rule down -- the firmware or XKeen -- would be lost.
    """
    state = _load_state(ui_state_dir)
    if not state.get("enabled"):
        _LAST_CAPTURE_NOTE.pop("error", None)
        return {"ok": True, "changed": False, "macs": []}
    wanted = _safe_capture_macs(state.get("capture_macs")) if state.get("capture_clients") else []
    try:
        result = dns_client_capture.ensure(wanted)
    except Exception as exc:  # noqa: BLE001 -- причину показывает окно
        _LAST_CAPTURE_NOTE["error"] = str(exc)
        raise
    _LAST_CAPTURE_NOTE.pop("error", None)
    if isinstance(result, dict) and result.get("changed"):
        _core_log(
            "info",
            _describe_capture_repair(result, firmware=_firmware_events()),
            event="dns_over_vless.capture_restored",
            repairs=",".join(result.get("repairs") or []),
            jump_was=result.get("jump_was", 0),
            above=result.get("above") or "",
            macs=len(wanted),
        )
    return result


def recheck_local_resolvers(
    *,
    configs_dir: str,
    routing_file: str,
    ui_state_dir: str,
    restart_xkeen: Callable[..., Any],
) -> str:
    """Put the firmware resolver back when the firmware has moved its port.

    Only for a feature that is on and whose configuration actually holds a
    firmware address: an install that said no to it is left alone.  A set that
    still overlaps what the firmware offers is good enough -- the zones ride
    every resolver, so one live address answers them all.

    Addresses the user pointed at themselves -- a Pi-hole, an AdGuard box, a
    domain controller -- are never part of this comparison: they live in their
    own setting, and ``apply_action`` carries them over untouched while only
    the firmware half is looked up afresh.

    The timestamp is stamped twice.  *Before* ``apply_action`` runs, under
    ``_LOCK``, it marks that a resync was attempted, not that it succeeded --
    that covers the path where ``apply_action`` raises: without it, a
    persistently failing resync would re-enter on every healthy tick and try
    to restart the core every 30 seconds.  A failure from ``apply_action`` is
    not caught here -- it propagates out to the guard's own
    ``Protection.reconcile``, which already turns it into the tick's visible
    ``reconcile_error``.  *After* a successful call, ``_stamp_local_resolvers_synced``
    puts the same key back: the enable branch of ``apply_action`` saves a
    freshly built state dict that does not carry it, so without this second
    stamp a healthy resync would erase its own mark and the next tick would
    read ``last`` as unset and resync again immediately.
    """
    with _LOCK:
        state = _load_state(ui_state_dir)
        if not state.get("enabled"):
            return ""
        applied = _firmware_resolvers_applied(state)
        if not applied:
            # Прошивку эта установка не спрашивает -- ни по галочке, ни по
            # старому списку адресов. Чинить нечего, и включать самим нельзя.
            return ""
        found = firmware_resolvers.discover()
        if not found:
            # The firmware's configs are unreadable right now.  Rewriting the
            # setting on that basis would throw away a working address.
            return ""
        still_there = set(applied) & set(found)
        if still_there and all(_resolver_answers(item) for item in applied):
            return ""
        # Уехавший порт (пересечения нет) переписывается без разговоров: адреса
        # в конфигурации больше не существует. А вот молчание адреса, который
        # никуда не делся, — ещё не повод переписывать конфигурацию: проба
        # короткая, а резолвер прошивки ходит наружу через зашифрованные
        # апстримы, и просевший на секунду канал её промахивает. Переписывать
        # тут имеет смысл, только если выбор действительно даёт другой адрес;
        # иначе ``apply_action`` запишет ровно то, что уже записано, и
        # перезапустит ядро впустую, оборвав все соединения в сети.
        if still_there and _pick_firmware_resolver(found) == applied:
            return ""
        last = state.get("local_resolvers_synced_at")
        now = time.time()
        try:
            # A stamp from the future means the router's clock moved, not
            # that a resync just ran: Keenetic boots without a real-time
            # clock, and waiting it out would mute this resync for as long as
            # the clock stayed behind.
            if last is not None and 0 <= (now - float(last)) < LOCAL_RESOLVER_RESYNC_INTERVAL:
                return ""
        except (TypeError, ValueError):
            pass
        state["local_resolvers_synced_at"] = now
        _save_state(ui_state_dir, state)

    # Свои резолверы ``apply_action`` возьмёт из состояния сам и не тронет;
    # адрес прошивки он ищет заново, поэтому передавать его сюда не нужно.
    apply_action(
        "enable",
        configs_dir=configs_dir,
        routing_file=routing_file,
        ui_state_dir=ui_state_dir,
        restart_xkeen=restart_xkeen,
        use_firmware_resolver=True,
    )
    _stamp_local_resolvers_synced(ui_state_dir, now)
    # Записан ровно один адрес — тот, который ``apply_action`` выбрал из
    # найденных. Перечислять здесь весь ``found`` значит обещать в журнале
    # переключение сразу на все порты прошивки, чего не произошло.
    with _LOCK:
        written = _firmware_resolvers_applied(_load_state(ui_state_dir)) or found[:1]
    return "резолвер прошивки переключён на " + ", ".join(written)


def _stamp_local_resolvers_synced(ui_state_dir: str, moment: float) -> None:
    """Keep the resync mark next to the settings it describes.

    ``apply_action``'s enable branch saves a freshly built state dict that
    does not carry ``local_resolvers_synced_at`` at all, which would erase
    the mark set just before the call.  Re-read and merge one key under
    ``_LOCK``, by the same pattern as ``_store_pass_health``.
    """
    with _LOCK:
        state = _load_state(ui_state_dir)
        state["local_resolvers_synced_at"] = moment
        _save_state(ui_state_dir, state)


def _pass_health_for_window(state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The pass-through record the window can rely on, or nothing to say yet."""
    if not state.get("pass_non_ip"):
        return None
    health = state.get("pass_non_ip_health")
    if not isinstance(health, dict) or not health.get("checked_at"):
        return None
    return {
        "ok": bool(health.get("ok")),
        "checked_at": int(float(health.get("checked_at") or 0)),
        "node": _clean_tag(health.get("node")),
        "switched_from": _clean_tag(health.get("switched_from")),
        "switched_at": int(float(health.get("switched_at") or 0)),
        "exhausted": bool(health.get("exhausted")),
        "error": str(health.get("error") or ""),
    }


def _pass_probe() -> Dict[str, Any]:
    """Does the pass-through actually carry the other record types?

    A TXT query cannot be answered by the built-in DNS at all, so an answer to
    it proves the whole chain: ``nonIPQuery: "skip"`` is in force and the node
    named in ``dialerProxy`` is carrying the query.  A truncated answer proves
    it just as well -- it came back from the far side -- while an empty one is
    exactly the failure being looked for.
    """
    return _dns_probe(PASS_PROBE_DOMAIN, qtype=QTYPE_TXT, accept_truncated=True)


def check_pass_non_ip(
    *,
    configs_dir: str,
    routing_file: str,
    ui_state_dir: str,
    restart_xkeen: Callable[..., Any],
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Watch the one node that carries MX, TXT, SRV and the rest.

    ``dialerProxy`` names a single outbound -- Xray refuses a balancer there
    -- so that node is a single point of failure the main guard cannot see: its
    probe asks for ``A``, which the built-in DNS answers by itself no matter
    what happened to the pass-through.
    """
    state = _load_state(ui_state_dir)
    if not state.get("enabled") or not state.get("pass_non_ip"):
        return {"action": "idle"}
    moment = float(now if now is not None else time.time())
    health = state.get("pass_non_ip_health")
    health = dict(health) if isinstance(health, dict) else {}
    last = float(health.get("checked_at") or 0)
    # The guard ticks every half minute; asking the far side of the tunnel that
    # often would be traffic spent on nothing.  A stamp from the future means
    # the router's clock moved, not that the check just ran: Keenetic boots
    # without a real-time clock, and waiting it out would mute the check for
    # as long as the clock stayed behind.
    if last and 0 <= moment - last < PASS_PROBE_INTERVAL:
        return {"action": "skipped"}

    node = _clean_tag(state.get("pass_non_ip_node"))
    probe = _pass_probe()
    if probe.get("ok"):
        _store_pass_health(
            ui_state_dir,
            {"ok": True, "checked_at": moment, "node": node, "fails": 0, "tried": []},
        )
        return {"action": "ok", "node": node}

    fails = int(health.get("fails") or 0) + 1
    health.update({"ok": False, "checked_at": moment, "node": node, "fails": fails})
    health["error"] = str(probe.get("error") or "")
    if fails < PASS_PROBE_FAILS:
        _store_pass_health(ui_state_dir, health)
        return {"action": "watching", "node": node, "fails": fails}

    routing, _raw = _read_routing_with_raw(routing_file)
    runtime = _collect_runtime(configs_dir, routing)
    options = _pass_node_options(runtime, routing, _stored_selection(state))
    tried = [tag for tag in (health.get("tried") or []) if isinstance(tag, str)]
    if node and node not in tried:
        tried.append(node)
    health["tried"] = tried
    following = next((tag for tag in options if tag not in tried), "")
    if not following:
        # Every node of the route has had its turn and none of them answered:
        # the fault is not with the node.  Stop restarting the core over it and
        # let the window say so instead.
        health["exhausted"] = True
        _store_pass_health(ui_state_dir, health)
        return {"action": "exhausted", "node": node, "tried": tried}

    switched_at = float(health.get("switched_at") or 0)
    if switched_at and moment - switched_at < PASS_SWITCH_INTERVAL:
        _store_pass_health(ui_state_dir, health)
        return {"action": "waiting", "node": node, "next": following}

    try:
        apply_action(
            "enable",
            configs_dir=configs_dir,
            routing_file=routing_file,
            ui_state_dir=ui_state_dir,
            restart_xkeen=restart_xkeen,
            pass_non_ip=True,
            pass_non_ip_node=following,
        )
    except Exception as exc:  # noqa: BLE001 - reported to the window, never fatal
        health["error"] = str(exc)
        _store_pass_health(ui_state_dir, health)
        return {"action": "switch-failed", "node": node, "error": str(exc)}

    _store_pass_health(
        ui_state_dir,
        {
            "ok": False,
            "checked_at": moment,
            "node": following,
            "fails": 0,
            "tried": tried,
            "switched_from": node,
            "switched_at": moment,
        },
    )
    return {"action": "switched", "node": following, "from": node}


def _store_pass_health(ui_state_dir: str, health: Dict[str, Any]) -> None:
    """Keep the record next to the settings it describes."""
    with _LOCK:
        state = _load_state(ui_state_dir)
        state["pass_non_ip_health"] = health
        _save_state(ui_state_dir, state)


def _safe_capture_macs(value: Any) -> list[str]:
    """Read back the chosen devices without raising on a hand-edited file."""
    try:
        return dns_client_capture.normalize_macs(value)
    except dns_client_capture.CaptureError:
        return []


def _resolve_hosts(
    managed_path: str,
    state: Dict[str, Any],
    hosts: Any = None,
    hosts_enabled: Any = None,
) -> tuple[Dict[str, Any], bool]:
    """The list of static answers and whether it is written into the config.

    The switch lets the list be set aside without losing it, so the list and
    the switch are kept apart.  While the fragment exists it is the truth
    about the switch -- entries added to it by hand are in force -- and a
    list that is on disk wins over the remembered one.  A list set aside is
    not in the file, so it comes from the state.  A request overrides both.
    """

    on_disk: Optional[Dict[str, Any]] = None
    if os.path.isfile(managed_path):
        on_disk = _declared_hosts(_read_json(managed_path, None))
    try:
        remembered = _hosts(state.get("hosts"))
    except DnsOverVlessError:
        remembered = {}
    if hosts is not None:
        wanted = _hosts(hosts)
    elif on_disk:
        wanted = on_disk
    else:
        wanted = remembered
    if hosts_enabled is not None:
        enabled = bool(hosts_enabled)
    elif hosts is not None:
        # A list sent without the switch -- the API before the switch existed
        # -- means the list is wanted in force.
        enabled = bool(wanted)
    elif on_disk is not None:
        enabled = bool(on_disk)
    elif "hosts_enabled" in state:
        enabled = bool(state.get("hosts_enabled"))
    else:
        # A state written before the switch existed: the list was in force.
        enabled = bool(remembered)
    return wanted, enabled


def _status_hosts(configs_dir: str, state: Dict[str, Any]) -> tuple[Dict[str, Any], bool]:
    try:
        return _resolve_hosts(os.path.join(configs_dir, MANAGED_FRAGMENT), state)
    except DnsOverVlessError:
        return {}, False


def _followed_clone(
    runtime: Dict[str, Any],
    routing: Dict[str, Any],
    state: Dict[str, Any],
    selection: list[str],
) -> Optional[Dict[str, Any]]:
    """The managed clone rebuilt from its source balancer, or None where that is unsafe.

    Reads only, so a forecast can ask the same question about configs that
    do not exist yet.
    """
    if len(selection) != 1 or not _find_managed_clone(routing):
        return None
    try:
        target = _select_target(runtime, selection, routing)
    except DnsOverVlessError:
        return None
    clone = target.get("managed_balancer")
    if target.get("kind") != "balancer" or not isinstance(clone, dict) or not clone.get("selector"):
        return None
    if state.get("pass_non_ip"):
        try:
            _pick_pass_node(None, state.get("pass_non_ip_node"), runtime, routing, selection)
        except DnsOverVlessError:
            return None
    return clone


def _source_route_changes(
    runtime: Dict[str, Any], routing: Dict[str, Any], state: Dict[str, Any],
    presence: Dict[str, bool], facts: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Prepare only the derived route and a vanished pass-through node; preserve hand edits."""
    if not state.get("enabled"):
        return None
    selection = _stored_selection(state)
    clone = _followed_clone(runtime, routing, state, selection)
    if clone is None or not all(presence.get(key) for key in ("fragment", "capture_rule", "local_rule", "direct_rule", "rule_dns")):
        return None
    expected_rule = {"type": "field", "inboundTag": [DNS_IN_TAG], "ruleTag": PROXY_RULE_TAG, "balancerTag": BALANCER_TAG}
    if facts.get("proxy_rule") != expected_rule:
        return None
    previous = _find_managed_clone(routing)
    # Changing membership must not reinterpret the strategy when probe coverage changes.
    if "strategy" in previous:
        clone["strategy"] = copy.deepcopy(previous["strategy"])
    else:
        clone.pop("strategy", None)
    # Subscription edits change membership, not the owner's strategy or other fields.
    shape = lambda value: {key: item for key, item in value.items() if key not in {"selector", "fallbackTag"}}
    if shape(previous) != shape(clone):
        return None
    fallback = facts.get("managed_fallback")
    if not facts.get("safe_fallback") and any(_clean_tag(item.get("tag")) == fallback for item in runtime.get("outbounds", [])):
        return None
    if fallback and facts.get("safe_fallback"):
        source = _find_balancer(runtime, selection[0]) or {}
        uses_source_fallback = clone.get("fallbackTag") == _clean_tag(source.get("fallbackTag"))
        if clone["selector"] == previous["selector"] or (
            not uses_source_fallback and fallback in _selector_members(runtime, clone["selector"])
        ):
            clone["fallbackTag"] = fallback
    next_routing = copy.deepcopy(routing)
    balancers = next_routing["routing"]["balancers"]
    for index, item in enumerate(balancers):
        if isinstance(item, dict) and _clean_tag(item.get("tag")) == BALANCER_TAG:
            balancers[index] = clone
    fragment = copy.deepcopy(facts["fragment"])
    next_state = copy.deepcopy(state)
    if state.get("pass_non_ip"):
        node = _pick_pass_node(None, state.get("pass_non_ip_node"), runtime, routing, selection)
        if node != state.get("pass_non_ip_node"):
            outbound = fragment["outbounds"][0]
            if isinstance(outbound.get("proxySettings"), dict):
                route = outbound["proxySettings"]
                key = "tag"
            else:
                route = outbound.get("streamSettings", {}).get("sockopt", {})
                key = "dialerProxy"
            if route.get(key) != state.get("pass_non_ip_node"):
                return None
            route[key] = node
            next_state["pass_non_ip_node"] = node
            next_state.pop("pass_non_ip_health", None)
    if next_routing == routing and fragment == facts["fragment"] and next_state == state:
        return None
    remaining = [prefix for prefix in facts["selector"] if any(tag.startswith(prefix) for tag in facts["proxy_tags"])]
    dead_reference = (len(remaining) != len(facts["selector"])
                      or (state.get("pass_non_ip") and state.get("pass_non_ip_node") not in facts["proxy_tags"])
                      or (fallback and not any(_clean_tag(item.get("tag")) == fallback for item in runtime.get("outbounds", []))))
    # shortcut: legacy state has no clone history; resync only dead refs until snapshots exist.
    return {"routing": next_routing, "fragment": fragment, "state": next_state,
            "resync_safe": bool(dead_reference and clone["selector"] == remaining)}


def follow_source_route(*, configs_dir: str, routing_file: str, ui_state_dir: str,
                        mapped_target: tuple[str, str] | None = None) -> Dict[str, Any]:
    """Bring the managed clone in line with the balancer it was copied from.

    The clone is a snapshot taken when the feature was switched on.  A
    subscription that is added or removed rewrites the owner's balancer, and
    the clone then keeps the old list: DNS ignores the new nodes or, worse,
    is left pointing at nodes that are gone.  The caller is a subscription
    operation that has just written its own changes and is about to ask the
    core whether the result is sound -- so the clone is rebuilt here, inside
    the same operation, and costs no restart of its own.

    A pass-through node removed with the subscription moves to a remaining
    proxy of this route. The caller's transaction covers its fragment and state.
    Where the route cannot be rebuilt safely nothing is written.
    """
    idle = {"status": "idle", "message": ""}
    with _LOCK:
        state = _load_state(ui_state_dir)
        if not state.get("enabled"):
            return idle
        routing, raw = _read_routing_with_raw(routing_file)
        binding_plan = plan_rule_dns_routing_save(configs_dir, routing_file, ui_state_dir, routing) if state.get("rule_dns") else None
        if binding_plan:
            raw_path = jsonc_path_for(routing_file)
            try:
                raw = Path(raw_path).read_text(encoding="utf-8-sig")
            except OSError:
                pass
            write_rule_dns_routing_save(
                binding_plan, configs_dir, routing_file, raw_path, ui_state_dir,
                raw or json.dumps(routing, ensure_ascii=False),
            )
            routing, state = binding_plan["routing"], binding_plan["state"]
            idle = {"status": "updated", "message": "Обновлены DNS-привязки к правилам Xray."}
        if mapped_target:
            old, new = mapped_target
            runtime = _collect_runtime(configs_dir, routing)
            presence, facts = _presence_report(configs_dir, routing, state.get("rule_dns") or [])
            if (_stored_selection(state) != [old] or facts.get("proxy_rule", {}).get("outboundTag") != new
                    or new not in _rule_dns_proxy_tags(runtime)):
                raise DnsOverVlessError("Не удалось заменить действующий маршрут DNS.", code="rule_dns_invalid")
            state["target"] = _select_target(runtime, new, routing)
            if state.get("pass_non_ip") and state.get("pass_non_ip_node") == old:
                fragment = facts["fragment"]
                if not presence.get("fragment"):
                    raise DnsOverVlessError("Служебный фрагмент DNS был изменён.", code="rule_dns_invalid")
                outbound = fragment["outbounds"][0]
                if "proxySettings" in outbound:
                    outbound["proxySettings"]["tag"] = new
                else:
                    outbound["streamSettings"]["sockopt"]["dialerProxy"] = new
                state["pass_non_ip_node"] = new
                _atomic_write_json(os.path.join(configs_dir, MANAGED_FRAGMENT), fragment)
            _save_state(ui_state_dir, state)
            idle = {"status": "updated", "message": "Обновлён маршрут DNS-over-VLESS."}
        selection = _stored_selection(state)
        if len(selection) != 1 or not _find_managed_clone(routing):
            # A route built from hand-picked proxies is not a copy of anything.
            return idle
        source_tag = selection[0]
        runtime = _collect_runtime(configs_dir, routing)
        needs_pass = bool(state.get("pass_non_ip") and _clean_tag(state.get("pass_non_ip_node")) not in _pass_node_options(runtime, routing, selection))
        if _find_balancer(runtime, source_tag) and not _route_drift(runtime, routing, source_tag) and not needs_pass:
            return idle

        presence, facts = _presence_report(configs_dir, routing, state.get("rule_dns") or [])
        changes = _source_route_changes(runtime, routing, state, presence, facts)
        if changes is None:
            return {
                "status": "updated" if binding_plan else "manual",
                "message": (
                    f"DNS-over-VLESS остался на прежнем маршруте: балансировщик «{source_tag}» "
                    "больше не подходит для DNS. Откройте окно DNS-over-VLESS и выберите маршрут заново."
                ),
            }

        managed_path = os.path.join(configs_dir, MANAGED_FRAGMENT)
        guard = xray_transactions.MemoryGuard(paths=[routing_file, jsonc_path_for(routing_file), managed_path, _state_path(ui_state_dir)])
        try:
            _write_routing_preserving_comments(routing_file, changes["routing"])
            if changes["fragment"] != facts["fragment"]:
                _atomic_write_json(managed_path, changes["fragment"])
            if changes["state"] != state:
                _save_state(ui_state_dir, changes["state"])
        except Exception:
            guard.restore()
            raise
        return {
            "status": "updated",
            "message": f"Маршрут DNS-over-VLESS обновлён вслед за балансировщиком «{source_tag}».",
        }


def get_status(*, configs_dir: str, routing_file: str, ui_state_dir: str) -> Dict[str, Any]:
    routing, _raw = _read_routing_with_raw(routing_file)
    runtime = _collect_runtime(configs_dir, routing)
    state = _load_state(ui_state_dir)
    saved_rule_dns = state.get("rule_dns") or []
    rule_dns_candidates = _rule_dns_candidates(runtime, routing)
    rule_dns_groups = _rule_dns_transport_groups(runtime, rule_dns_candidates, ui_state_dir)
    presence, facts = _presence_report(configs_dir, routing, saved_rule_dns if state.get("enabled") else [])
    override, override_detail = _dns_override_status()
    running_cores = core_runtime().running
    core = resolve_running_core_for_status(running_cores) or ""
    available_cores = detect_available_cores()
    hosts_list, hosts_on = _status_hosts(configs_dir, state)
    route_changes = _source_route_changes(runtime, routing, state, presence, facts)
    needs_resync = bool(route_changes and route_changes["resync_safe"])
    complete_config = _managed_config_complete(presence)
    tampered = _managed_config_tampered(presence) and not needs_resync
    enabled = bool(complete_config and override is True)
    partial = bool(_managed_config_present(presence) and not complete_config)
    blockers: list[str] = []
    target: Optional[Dict[str, Any]] = None
    candidates = list_candidates(runtime, routing)
    default_tag = default_candidate_tag(candidates)
    # A choice made earlier survives in the state file, so an install that
    # predates the picker keeps its route instead of being re-guessed.
    upstreams = _safe_upstreams(state.get("upstreams")) or list(DEFAULT_UPSTREAMS)
    # While the feature is on, the window shows the servers in force: the ones
    # the fragment declares, even when they were added there by hand.
    if enabled and facts.get("declared"):
        upstreams = list(facts["declared"])
    state_tags = _stored_selection(state)
    # The picker may only preselect routes that are still usable; drift
    # detection deliberately works off the raw stored tags, because a source
    # that went unusable is exactly what needs reporting.
    selected_tags = [
        tag
        for tag in state_tags
        if any(item["tag"] == tag and item.get("usable") for item in candidates)
    ]
    selected_tag = selected_tags[0] if len(selected_tags) == 1 else ""
    if not enabled:
        blockers.extend(_conflicts(runtime, routing))
        try:
            target = _select_target(runtime, selected_tags or default_tag, routing)
        except DnsOverVlessError as exc:
            blockers.append(str(exc))
        if not core and len(running_cores) > 1:
            blockers.append("Сейчас запущены оба ядра — идёт смена ядра. Повторите проверку через несколько секунд.")
        elif not core:
            # Installation and runtime are different facts: available cores
            # come from binaries on disk, while ``core`` comes from pidof.
            # Telling this user to "switch to Xray" suggests that another core
            # is active, even though no core process was detected at all.
            if "xray" in available_cores:
                blockers.append(
                    "Xray установлен, но его работающий процесс не обнаружен. "
                    "Запустите или перезапустите XKeen и повторите проверку."
                )
            else:
                blockers.append(
                    "Xray не установлен или его файл недоступен. "
                    "Установите Xray и повторите проверку."
                )
        elif core != "xray":
            blockers.append("Для активации переключите активное ядро на Xray.")
        if override is None:
            blockers.append("Не удалось прочитать настройку DNS override Keenetic: " + override_detail)
    drift = None
    # Do not gate this on ``enabled``: a proxy that vanished from the selector
    # is exactly what makes the managed config look incomplete, and the drift
    # message explains that far better than "неполная настройка".
    if state_tags and _find_managed_clone(routing):
        drift = (
            _route_drift(runtime, routing, state_tags[0])
            if len(state_tags) == 1
            else _combined_drift(runtime, routing, state_tags)
        )
    # A hand edit also leaves the config incomplete in the panel's eyes, but
    # "an interrupted operation" would then be the wrong story: the window
    # lists what was edited instead.
    if needs_resync:
        blockers.append("Маршрут DNS-over-VLESS изменился после удаления узлов; нажмите «Проверить снова».")
    elif partial and not tampered:
        blockers.append("Обнаружена неполная предыдущая настройка DNS-over-VLESS; сначала выполните восстановление/отключение.")
    if tampered:
        blockers.append("Служебные объекты DNS-over-VLESS изменены вручную; автоматическое удаление отключено.")
    return {
        "ok": True,
        "enabled": enabled,
        "prepared": bool(complete_config and not enabled),
        "partial": partial,
        "tampered": tampered,
        "can_resync": needs_resync and core == "xray" and override is True,
        "pass_non_ip_missing": bool(state.get("pass_non_ip") and state.get("pass_non_ip_node")
                                    and state["pass_non_ip_node"] not in _pass_node_options(runtime, routing, _stored_selection(state))),
        "presence": presence,
        "dns_override": override,
        "dns_override_detail": override_detail,
        "active_core": core or "unknown",
        "available_cores": available_cores,
        "can_enable": not blockers,
        "can_disable": not tampered and (_managed_config_present(presence) or bool(state.get("enabled"))),
        # The way out of a hand edit the panel will not touch on its own:
        # switching off with the edits thrown away, after the owner confirms.
        "can_discard_edits": tampered,
        # Whether the shared guard watches this protection.  It goes by the
        # state file, not by the objects being intact: after a hand edit the
        # window no longer calls the feature enabled, yet the guard still
        # probes DNS and would hand it back to the router on failure.
        "guard_watching": bool(state.get("enabled")),
        "tamper_details": _tamper_details(presence, facts, routing_file) if tampered else [],
        "blockers": blockers,
        "target": ({k: v for k, v in target.items() if k != "managed_balancer"} if target else None),
        "candidates": candidates,
        "rule_dns": [{"rule_tag": row["rule_tag"], "upstream": row["upstream"]} for row in saved_rule_dns],
        "rule_dns_candidates": [
            {**row, "transport_group": rule_dns_groups[row["outbound_tag"]]}
            if row["outbound_tag"] in rule_dns_groups else row
            for row in rule_dns_candidates
        ],
        "rule_dns_drift": _rule_dns_drift(saved_rule_dns, rule_dns_candidates, routing) if state.get("enabled") else "",
        "upstreams": upstreams,
        "default_upstreams": list(DEFAULT_UPSTREAMS),
        # Whether the DNS servers above live on the far side of the tunnel.
        "upstreams_remote": bool(state.get("upstreams_remote")),
        # Devices brought back with a rule of our own, and what the firewall
        # actually holds -- the two can differ after the firmware rebuilds its
        # chains, and the window has to say so rather than repeat the setting.
        "capture_clients": bool(state.get("capture_clients")),
        "capture_macs": _safe_capture_macs(state.get("capture_macs")),
        "capture_rule_state": dns_client_capture.status() if enabled else None,
        "max_capture_clients": dns_client_capture.MAX_CAPTURE_CLIENTS,
        "default_remote_upstream": DEFAULT_REMOTE_UPSTREAM,
        "max_upstreams": MAX_UPSTREAMS,
        # Только свои резолверы: адрес прошивки живёт в настройке рядом, и
        # показывать его как пользовательский ввод нельзя — человек его не
        # писал и стирать его руками не должен.
        "local_resolvers": _own_local_resolvers(state),
        "max_local_resolvers": MAX_LOCAL_RESOLVERS,
        # Домашние имена отдаём резолверу прошивки, пока человек не отказался:
        # у состояния старше третьей версии решения нет, и умолчание общее.
        "use_firmware_resolver": (
            bool(state.get("use_firmware_resolver"))
            if "use_firmware_resolver" in state
            else True
        ),
        # What the firmware itself still answers on: the card offers these
        # instead of asking the user to know the port by heart.
        "firmware_resolvers": firmware_resolvers.discover(),
        # Что из найденного записано в конфигурацию прямо сейчас: по
        # расхождению видно, что прошивка переставила порт.
        "firmware_resolvers_applied": _firmware_resolvers_applied(state),
        "local_domains": (
            state.get("local_domains")
            if isinstance(state.get("local_domains"), list)
            else list(DEFAULT_LOCAL_DOMAINS)
        ),
        "default_local_domains": list(DEFAULT_LOCAL_DOMAINS),
        "zone_presets": {name: list(zones) for name, zones in ZONE_PRESETS.items()},
        "max_local_domains": MAX_LOCAL_DOMAINS,
        "direct_resolvers": (
            state.get("direct_resolvers") if isinstance(state.get("direct_resolvers"), list) else []
        ),
        "max_direct_resolvers": MAX_DIRECT_RESOLVERS,
        "direct_domains": (
            state.get("direct_domains") if isinstance(state.get("direct_domains"), list) else []
        ),
        "max_direct_domains": MAX_DIRECT_DOMAINS,
        # Static answers and whether they are in force; a list set aside by
        # the switch is still shown, so switching it back loses nothing.
        "hosts": hosts_list,
        "hosts_enabled": hosts_on,
        "max_hosts": MAX_HOSTS,
        # Domains the user already sends past the tunnel: the card offers them
        # as a starting list so nobody keeps two copies of it in sync by hand.
        "direct_rule_domains": _domains_routed_direct(runtime, routing),
        "direct_outbound": _direct_outbound_tag(runtime),
        # The other record types: whether they are let through, on which node,
        # and which nodes the chosen route could hand them to.
        "pass_non_ip": bool(state.get("pass_non_ip")),
        "pass_non_ip_node": _clean_tag(state.get("pass_non_ip_node")),
        "pass_non_ip_options": _pass_node_options(
            runtime, routing, _stored_selection(state)
        ),
        # How that single node is actually doing: the shared guard probe asks
        # for A, which the built-in DNS answers on its own, so nothing else in
        # this status would show the other record types failing.
        "pass_non_ip_health": _pass_health_for_window(state) if enabled else None,
        "route_drift": drift,
        # Почему правило захвата не встало на место: сторож ловит эту ошибку
        # молча, а окну есть что о ней сказать.
        "capture_error": last_capture_error(),
        "watchdog": state.get("watchdog") if isinstance(state.get("watchdog"), dict) else None,
        # The card explains what guards the feature, so it needs the values that
        # are actually in force — defaults or environment overrides alike.
        "watchdog_settings": watchdog_settings(),
        "selected_target": selected_tag,
        "selected_targets": selected_tags,
        "default_target": default_tag,
        "choice_required": bool(len(_usable_candidates(candidates)) > 1 and not selected_tags),
        "managed_fragment": MANAGED_FRAGMENT,
        # The confirmation before throwing hand edits away names the files.
        "routing_file_name": os.path.basename(routing_file),
        "articles": ["https://jameszero.net/4773.htm", "https://jameszero.net/3398.htm"],
        "safety": {
            "preflight": True,
            "backup": True,
            "rollback": True,
            "dns_probe": True,
            "fail_closed": True,
        },
    }


def apply_action(
    action: str,
    *,
    configs_dir: str,
    routing_file: str,
    ui_state_dir: str,
    restart_xkeen: Callable[..., Any],
    target_tag: Any = "",
    upstreams: Any = None,
    local_resolver: Any = None,
    use_firmware_resolver: Any = None,
    local_domains: Any = None,
    direct_resolver: Any = None,
    direct_domains: Any = None,
    pass_non_ip: Any = None,
    pass_non_ip_node: Any = None,
    upstreams_remote: Any = None,
    capture_clients: Any = None,
    capture_macs: Any = None,
    hosts: Any = None,
    hosts_enabled: Any = None,
    rule_dns: Any = None,
    discard_edits: Any = False,
) -> Dict[str, Any]:
    normalized = str(action or "").strip().lower()
    if normalized not in {"enable", "disable", "resync"}:
        raise DnsOverVlessError("Неизвестное действие DNS-over-VLESS.", code="invalid_action")
    # Only switching off may throw hand edits away, and only when asked to:
    # the window sends it after the owner confirmed exactly that.
    discard = normalized == "disable" and discard_edits is True

    with _LOCK:
        before_override, detail = _dns_override_status()
        if before_override is None:
            raise DnsOverVlessError(
                "Не удалось определить текущую настройку DNS override; изменения отменены.",
                code="dns_override_unknown",
                details=detail,
            )
        runtime, running = settled_core_owner(core_runtime)
        if runtime.switching and not running:
            # Both engines still up and XKeen did not say which one it runs:
            # whether Xray is the active core is anybody's guess.
            raise DnsOverVlessError(
                "Сейчас запущены оба ядра — идёт смена ядра. Повторите через несколько секунд.",
                code="core_switching",
            )
        if running != "xray":
            # Switching off is allowed with no core running at all.  Any bad
            # config brings Xray down, and clearing this setting is the one
            # action able to remove the config keeping it down -- refusing it
            # here locked the owner out exactly when it mattered, until the
            # guard ran out of restarts and released DNS on its own.  Another
            # core actually running is a different matter: its own protection
            # may hold port 53, and the guard releases that case by itself.
            unlocked = normalized == "disable" and not running and bool(_xray_binary())
            if not unlocked:
                if running:
                    message = "DNS-over-VLESS можно менять только при активном ядре Xray."
                elif normalized == "enable":
                    message = (
                        "Xray сейчас не запущен, включать DNS-over-VLESS нечем. "
                        "Выключить настройку можно и без запущенного ядра."
                    )
                else:
                    message = "Ядро Xray не найдено, снимать настройку нечем."
                raise DnsOverVlessError(message, code="xray_not_active")

        routing, _raw = _read_routing_with_raw(routing_file)
        runtime = _collect_runtime(configs_dir, routing)
        managed_path = os.path.join(configs_dir, MANAGED_FRAGMENT)
        stored_state = _load_state(ui_state_dir)
        saved_rule_dns = stored_state.get("rule_dns") or []
        applied_rule_dns = saved_rule_dns if stored_state.get("enabled") else []
        wanted_rule_dns = []
        if normalized == "enable":
            incoming = saved_rule_dns if rule_dns is None else rule_dns
            if incoming != []:
                wanted_rule_dns = _ordered_rule_dns(
                    _resolve_rule_dns(incoming, _rule_dns_candidates(runtime, routing), saved=saved_rule_dns), routing
                )
                if not _core_supports_rule_dns():
                    raise DnsOverVlessError("Для DNS по правилам нужен Xray 26.11.9 или новее.", code="rule_dns_core_unsupported")
        # An explicit request wins; otherwise keep what this install chose.
        # An address on the far side of the tunnel is only allowed when the
        # user says that is what they meant.
        wanted_remote = (
            bool(upstreams_remote)
            if upstreams_remote is not None
            else bool(stored_state.get("upstreams_remote"))
        )
        wanted_upstreams = (
            validate_upstreams(upstreams, wanted_remote)
            if upstreams is not None
            else (_safe_upstreams(stored_state.get("upstreams")) or list(DEFAULT_UPSTREAMS))
        )
        # A resolver the user typed wins; then whatever this install already
        # chose.  An explicitly emptied field is a decision, not a blank: it
        # arrives as "" rather than None and stops right here.
        #
        # Резолвер прошивки в это поле не попадает: адрес человеку неоткуда
        # знать, он уезжает вместе с политиками доступа, и держит его панель
        # сама — отдельной настройкой, включённой по умолчанию.  Без неё
        # домашние имена молча уходят в тоннель и возвращаются NXDOMAIN, а
        # осознанно этого почти никто не хочет.
        if use_firmware_resolver is not None:
            wanted_firmware = bool(use_firmware_resolver)
        elif "use_firmware_resolver" in stored_state:
            wanted_firmware = bool(stored_state.get("use_firmware_resolver"))
        else:
            # Состояние старше третьей версии об этом выборе ничего не говорит:
            # прежний отказ выглядел как пустое необязательное поле, и по окну
            # нельзя было понять, работают домашние имена или нет.  Один раз
            # включаем всем; дальше решение человека записано явно и живёт.
            wanted_firmware = True
        wanted_own = (
            _parse_local_resolvers(local_resolver)
            if local_resolver is not None
            else _parse_local_resolvers(_own_local_resolvers(stored_state))
        )
        firmware_found = firmware_resolvers.discover() if wanted_firmware else []
        # Собирается ниже, когда станут известны адреса группы «мимо туннеля»:
        # с ними резолвер прошивки может не ужиться.
        wanted_local: list[Dict[str, Any]] = []
        wanted_local_domains = (
            _local_domains(local_domains)
            if local_domains is not None
            else _local_domains(stored_state.get("local_domains"))
        )
        wanted_direct = (
            _parse_direct_resolvers(direct_resolver)
            if direct_resolver is not None
            else _parse_direct_resolvers(stored_state.get("direct_resolvers"))
        )
        wanted_direct_domains = (
            _direct_domains(direct_domains)
            if direct_domains is not None
            else _direct_domains(stored_state.get("direct_domains"))
        )
        # Static answers: the list survives the switch being off, only the
        # fragment goes without it.  Entries added to the file by hand are the
        # ones in force and survive the rebuild.
        wanted_hosts, wanted_hosts_on = _resolve_hosts(
            managed_path, stored_state, hosts, hosts_enabled
        )
        # Devices whose DNS the firmware takes away can be brought back with a
        # rule of our own.  The switch and the list are separate on purpose:
        # with the switch off no chain is created at all, so a checkbox left
        # ticked by accident changes nothing in the firewall.
        wanted_capture = (
            bool(capture_clients)
            if capture_clients is not None
            else bool(stored_state.get("capture_clients"))
        )
        try:
            wanted_capture_macs = dns_client_capture.normalize_macs(
                capture_macs if capture_macs is not None else stored_state.get("capture_macs")
            )
        except dns_client_capture.CaptureError as exc:
            raise DnsOverVlessError(str(exc), code="capture_clients_invalid")
        if wanted_capture and not wanted_capture_macs:
            raise DnsOverVlessError(
                "Отметьте устройства, DNS которых нужно завести в туннель, "
                "или выключите переключатель.",
                code="capture_clients_empty",
            )

        # An omitted switch keeps what this install already chose.
        wanted_pass = (
            bool(pass_non_ip)
            if pass_non_ip is not None
            else bool(stored_state.get("pass_non_ip"))
        )
        wanted_pass_node = ""
        if wanted_pass:
            wanted_pass_node = _pick_pass_node(
                pass_non_ip_node,
                stored_state.get("pass_non_ip_node"),
                runtime,
                routing,
                normalize_target_request(target_tag) or _stored_selection(stored_state),
            )
        # Half a setting resolves nothing: without domains the resolvers are
        # never consulted, without resolvers the domains have nowhere to go.
        if bool(wanted_direct) != bool(wanted_direct_domains):
            raise DnsOverVlessError(
                "Для доменов мимо туннеля укажите и адреса DNS, и список доменов.",
                code="direct_incomplete",
            )
        # Адрес прошивки панель добавляет сама, и на петле у человека может уже
        # что-то жить: AdGuard Home на роутере занимает тот же 127.0.0.1.
        # Группы различаются по адресу и вместе на одном не уживаются — значит
        # уступает автоматика, а не явная настройка: иначе включение упиралось
        # бы в ошибку у того, кто ничего не менял.  Что записать не удалось,
        # видно по пустому снимку в состоянии.
        direct_addresses = {item["address"] for item in wanted_direct}
        firmware_found = _pick_firmware_resolver([
            item
            for item in firmware_found
            if (_parse_local_resolver(item) or {}).get("address") not in direct_addresses
        ])
        # Свои впереди: человек указал их осознанно, а Xray на пустой ответ
        # всё равно спросит следующий сервер из списка.
        wanted_local = list(wanted_own)
        for item in _parse_local_resolvers(firmware_found):
            if item not in wanted_local:
                wanted_local.append(item)
        # Both groups live in one ``servers`` list and are told apart on read-back
        # by the addresses named in the bypass rule — by address alone, port and
        # zones do not enter into it.  An address in both groups therefore reads
        # back as one group only, and the panel would report drift against a
        # config that is in fact exactly what it wrote.
        shared_resolvers = sorted(
            {item["address"] for item in wanted_local} & {item["address"] for item in wanted_direct}
        )
        if shared_resolvers:
            raise DnsOverVlessError(
                "Адрес " + ", ".join(shared_resolvers) + " указан и для домашних имён, и для доменов "
                "мимо туннеля. Панель различает эти группы по адресам, поэтому один и тот же адрес "
                "в обеих сделал бы настройку нечитаемой — оставьте его в одной.",
                code="resolver_group_overlap",
            )
        direct_tag = _direct_outbound_tag(runtime)
        if (wanted_local or wanted_direct) and not direct_tag:
            raise DnsOverVlessError(
                "Не найден outbound прямого подключения (freedom) — локальные зоны некуда направить.",
                code="direct_outbound_missing",
            )
        route_changes = None
        if normalized == "resync":
            presence, facts = _presence_report(configs_dir, routing, applied_rule_dns)
            route_changes = _source_route_changes(runtime, routing, stored_state, presence, facts)
            if before_override is not True or not route_changes or not route_changes["resync_safe"]:
                raise DnsOverVlessError(
                    "Безопасное восстановление маршрута недоступно; служебные файлы не изменены.",
                    code="route_resync_unavailable",
                )
            _stage_and_test(configs_dir, {os.path.basename(routing_file): route_changes["routing"],
                                        MANAGED_FRAGMENT: route_changes["fragment"]})
        routing_raw_path = jsonc_path_for(routing_file)
        state_path = _state_path(ui_state_dir)
        snapshot_dir, manifest = _snapshot(
            [managed_path, routing_file, routing_raw_path, state_path],
            ui_state_dir,
        )
        previous_state = _load_state(ui_state_dir)
        original_override_for_state = (
            bool(previous_state.get("original_dns_override"))
            if previous_state.get("enabled")
            else bool(before_override)
        )
        desired_override = before_override
        router_changed = False
        capture_result: Dict[str, Any] = {
            "enabled": wanted_capture,
            "clients": len(wanted_capture_macs) if wanted_capture else 0,
            "changed": False,
            "error": "",
        }

        try:
            if normalized == "resync":
                target = None
                next_routing = route_changes["routing"]
                next_fragment = route_changes["fragment"]
            elif normalized == "enable":
                presence, _facts = _presence_report(configs_dir, routing, applied_rule_dns)
                current_fragment = _read_json(managed_path, None)
                current_upstreams = _safe_upstreams(
                    ((current_fragment or {}).get("dns") or {}).get("servers")
                )
                expected_fragment = _managed_fragment(
                    wanted_upstreams,
                    wanted_local,
                    wanted_local_domains,
                    wanted_direct,
                    wanted_direct_domains,
                    wanted_pass_node,
                    _service_mark(runtime),
                    _core_supports_dns_rules() if wanted_pass_node else True,
                    hosts=wanted_hosts if wanted_hosts_on else None,
                    rule_dns=wanted_rule_dns,
                )
                if _managed_config_complete(presence) and current_fragment == expected_fragment and applied_rule_dns == wanted_rule_dns:
                    # Idempotent recovery path: configuration is already
                    # prepared, so only revalidate it and claim DNS override.
                    target = None
                    next_routing = routing
                    next_fragment = current_fragment
                elif _managed_config_complete(presence):
                    # Same route, new DNS settings: rewrite the fragment and
                    # re-lay our own rules so the local rule matches it.
                    target = None
                    next_routing = _rebuild_local_rule(
                        routing,
                        _local_rule(wanted_local, direct_tag),
                        _direct_rule(wanted_direct, direct_tag),
                        wanted_rule_dns,
                    )
                    next_fragment = expected_fragment
                else:
                    if _managed_config_present(presence):
                        raise DnsOverVlessError(
                            "Обнаружена неполная предыдущая настройка DNS-over-VLESS; безопаснее сначала отключить её.",
                            code="partial_managed_config",
                        )
                    conflicts = _conflicts(runtime, routing)
                    if conflicts:
                        raise DnsOverVlessError("Безопасная активация остановлена: " + " ".join(conflicts), code="config_conflict")
                    # An explicit request wins; otherwise reuse the route this
                    # install already chose.  With neither, _select_target
                    # refuses instead of guessing by file order.
                    requested = normalize_target_request(target_tag) or _stored_selection(
                        previous_state
                    )
                    target = _select_target(runtime, requested, routing)
                    next_routing = _build_enabled_routing(
                        routing,
                        target,
                        _local_rule(wanted_local, direct_tag),
                        _direct_rule(wanted_direct, direct_tag),
                        wanted_rule_dns,
                    )
                    next_fragment = expected_fragment
                desired_override = True
            else:
                presence, facts = _presence_report(configs_dir, routing, applied_rule_dns)
                if not _managed_config_present(presence) and not previous_state.get("enabled"):
                    _drop_snapshot(snapshot_dir)
                    return {
                        "ok": True,
                        "action": normalized,
                        "enabled": False,
                        "restarted": False,
                        "probe": {"ok": True, "skipped": True},
                        "target": None,
                    }
                stale = _source_route_changes(runtime, routing, previous_state, presence, facts)
                if not discard and (
                    (_managed_config_tampered(presence) and not (stale and stale["resync_safe"]))
                    or (_managed_config_present(presence) and not _managed_config_recognized(presence))
                ):
                    raise DnsOverVlessError(
                        "Служебные объекты DNS-over-VLESS были изменены вручную; автоматическое удаление остановлено.",
                        code="managed_config_modified",
                    )
                # Servers someone added to the fragment by hand were in force:
                # keep them for the next enable instead of quietly going back
                # to the list the panel last wrote.  The cap is checked then,
                # when the window sends the list again.
                declared_upstreams = facts.get("declared")
                target = None
                next_routing = _build_disabled_routing(routing)
                next_fragment = None
                # Preserve a setting that existed before this feature claimed it.
                desired_override = bool(previous_state.get("original_dns_override", False))

            if normalized != "resync":
                _stage_and_test(
                    configs_dir,
                    {os.path.basename(routing_file): next_routing, MANAGED_FRAGMENT: next_fragment},
                )

            if normalized != "disable":
                _atomic_write_json(managed_path, next_fragment)
                _write_routing_preserving_comments(routing_file, next_routing)
                if before_override is not True:
                    _set_dns_override(True)
                    router_changed = True
                    # Ждать освобождения порта имеет смысл только там, где мы
                    # сами его сейчас отобрали у прошивки.  При переприменении
                    # на уже работающей функции переключатель прошивки давно
                    # выключен, а порт 53 держит наш собственный Xray -- и
                    # ожидание превращается в вечный отказ: именно на нём
                    # молча ломались самопочинка локального резолвера и
                    # переключение узла для нестандартных записей.
                    if not _wait_for_port_53(should_be_free=True):
                        raise DnsOverVlessError(
                            "Keenetic не освободил порт 53 после включения DNS override.",
                            code="dns_port_busy",
                        )
            else:
                # The captured devices go back to the firmware before the port
                # changes hands: a rule pointing at a port Xray has left would
                # leave them without DNS at all.
                try:
                    capture_result["changed"] = dns_client_capture.remove()
                except Exception as exc:  # noqa: BLE001 - reported, never fatal
                    capture_result["error"] = str(exc)
                try:
                    os.remove(managed_path)
                except FileNotFoundError:
                    pass
                _write_routing_preserving_comments(routing_file, next_routing, managed=False)

            restarted = bool(restart_xkeen(source="dns-over-vless"))
            if not restarted or not _wait_for_xray():
                raise DnsOverVlessError("Xray не запустился с новой конфигурацией.", code="restart_failed")

            # On disable, stop listening on 53 before asking KeeneticOS to
            # reclaim it.  Reversing this order creates an ndnproxy/Xray race.
            if normalized == "disable" and before_override != desired_override:
                _set_dns_override(desired_override)
                router_changed = True
                if desired_override is False and not _wait_for_port_53(should_be_free=False):
                    raise DnsOverVlessError(
                        "Keenetic не восстановил штатный DNS-сервер на порту 53.",
                        code="dns_port_restore_failed",
                    )

            probe: Dict[str, Any] = {"ok": True, "skipped": True}
            if normalized != "disable":
                probe = _dns_probe()
                if not probe.get("ok"):
                    raise DnsOverVlessError(
                        "Тестовый DNS-запрос через VLESS не получил ответ.",
                        code="dns_probe_failed",
                        details=probe,
                    )
            if normalized == "enable":
                # Only now, with Xray answering, may devices be pointed at it.
                # A failure here is reported rather than rolled back: the
                # feature itself is already working for everyone else, and the
                # window shows the state of the rule separately.
                try:
                    result = dns_client_capture.ensure(
                        wanted_capture_macs if wanted_capture else []
                    )
                    capture_result["changed"] = bool(result.get("changed"))
                except Exception as exc:  # noqa: BLE001 - reported to the window
                    capture_result["error"] = str(exc)
                    try:
                        dns_client_capture.remove()
                    except Exception:  # noqa: BLE001 - nothing more to try
                        pass

            if normalized == "enable":
                _save_state(
                    ui_state_dir,
                    {
                        "version": STATE_VERSION,
                        "enabled": True,
                        "enabled_at": int(time.time()),
                        "original_dns_override": original_override_for_state,
                        "upstreams": wanted_upstreams,
                        "use_firmware_resolver": wanted_firmware,
                        "local_resolvers": [_resolver_label(item) for item in wanted_own],
                        "firmware_resolvers_applied": list(firmware_found),
                        "local_domains": wanted_local_domains if wanted_local else None,
                        "direct_resolvers": [_resolver_label(item) for item in wanted_direct],
                        "direct_domains": wanted_direct_domains if wanted_direct else None,
                        "upstreams_remote": wanted_remote,
                        "pass_non_ip": wanted_pass,
                        "pass_non_ip_node": wanted_pass_node,
                        "capture_clients": wanted_capture,
                        "capture_macs": wanted_capture_macs,
                        "hosts": wanted_hosts,
                        "hosts_enabled": wanted_hosts_on,
                        "rule_dns": wanted_rule_dns,
                        "target": ({k: v for k, v in target.items() if k != "managed_balancer"} if target else previous_state.get("target")),
                    },
                )
                if wanted_pass:
                    # The window asks about the pass-through the moment it is
                    # switched on; waiting for the guard's first round would
                    # leave it with nothing to say for ten minutes.  A failure
                    # here is a fact to report, never a reason to roll back:
                    # A and AAAA are already answering.
                    pass_probe = _pass_probe()
                    _store_pass_health(
                        ui_state_dir,
                        {
                            "ok": bool(pass_probe.get("ok")),
                            "checked_at": time.time(),
                            "node": wanted_pass_node,
                            "fails": 0 if pass_probe.get("ok") else 1,
                            "tried": [],
                            "error": str(pass_probe.get("error") or ""),
                        },
                    )
            elif normalized == "resync":
                _save_state(ui_state_dir, route_changes["state"])
            else:
                # Turning the feature off is not the same as forgetting how it
                # was set up.  Nothing here is applied while it is off -- there
                # is no fragment, no routing rules and no firewall chain -- but
                # the next enable then offers the same servers, zones, devices
                # and route instead of a blank window, which is what the card
                # already promises about the route.
                kept = {
                    key: value
                    for key, value in previous_state.items()
                    # last_transaction — прежняя ссылка на снимок, который
                    # теперь удаляется сразу; читать её было некому.
                    if key not in {"enabled_at", "original_dns_override", "watchdog", "last_transaction"}
                }
                kept.update(
                    {
                        # Версию поднимает только запись, где поле локального
                        # резолвера действительно решал человек, то есть
                        # включение.  Выключение о нём ничего не говорит, и
                        # поднять версию здесь значило бы отменить разовый
                        # переход для тех, кто просто выключил функцию и
                        # включил снова, -- а это самый обычный путь.
                        "version": int(previous_state.get("version") or STATE_VERSION),
                        "enabled": False,
                        "disabled_at": int(time.time()),
                    }
                )
                if declared_upstreams:
                    kept["upstreams"] = list(declared_upstreams)
                _save_state(ui_state_dir, kept)

            _drop_snapshot(snapshot_dir)
            return {
                "ok": True,
                "action": normalized,
                "enabled": normalized != "disable",
                "discarded_edits": discard,
                "capture": capture_result,
                "restarted": True,
                "probe": probe,
                "target": ({k: v for k, v in target.items() if k != "managed_balancer"} if target else None),
            }
        except Exception as exc:
            rollback_error = ""
            rollback: Dict[str, Any] = {
                "attempted": True,
                "configuration_restored": False,
                "router_restored": not router_changed,
                "restart_requested": False,
                "restart_ok": False,
                "active_core": "unknown",
            }
            try:
                _restore_snapshot(manifest)
                rollback["configuration_restored"] = True
                if router_changed:
                    _set_dns_override(bool(before_override))
                    rollback["router_restored"] = True
                rollback["restart_requested"] = True
                rollback["restart_ok"] = bool(
                    restart_xkeen(source="dns-over-vless-rollback")
                )
            except Exception as rollback_exc:  # noqa: BLE001
                rollback_error = str(rollback_exc)
            try:
                rollback["active_core"] = resolve_running_core_for_status(core_runtime().running) or "unknown"
            except Exception:
                pass
            rollback["restored"] = bool(
                rollback["configuration_restored"] and rollback["router_restored"]
            )
            rollback["error"] = rollback_error
            if isinstance(exc, DnsOverVlessError):
                exc.rollback = rollback
                if rollback_error:
                    exc.details = {"cause": exc.details, "rollback_error": rollback_error}
                raise
            wrapped = DnsOverVlessError(
                "Не удалось применить DNS-over-VLESS; предыдущая конфигурация восстановлена.",
                details={"cause": str(exc), "rollback_error": rollback_error},
            )
            wrapped.rollback = rollback
            raise wrapped from exc
