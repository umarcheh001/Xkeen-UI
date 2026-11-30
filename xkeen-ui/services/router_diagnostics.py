"""Read-only router diagnostics used by the compact panel dashboard.

The frequently refreshed snapshot intentionally avoids the very large RCI
branches (NAT and processes).  ``show/processes`` is exposed separately and is
only requested after an explicit user action.
"""

from __future__ import annotations

import json
import copy
import math
import re
import shutil
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable

from services.keenetic_rci import build_rci_request
from utils.firmware import firmware_env


RCI_ROOT = "http://127.0.0.1:79/rci"
PROC_CONNTRACK_COUNT = Path("/proc/sys/net/netfilter/nf_conntrack_count")
PROC_CONNTRACK_MAX = Path("/proc/sys/net/netfilter/nf_conntrack_max")

_interface_lock = threading.Lock()
_previous_interfaces: tuple[float, dict[str, tuple[int, int]]] | None = None
_snapshot_lock = threading.Lock()
_cached_snapshot: tuple[float, dict[str, Any]] | None = None
_system_lock = threading.Lock()
_cached_system: tuple[float, dict[str, Any]] | None = None
_capability_lock = threading.Lock()
_cached_capabilities: tuple[float, dict[str, Any]] | None = None
_incident_log: list[dict[str, Any]] = []
_previous_health: str | None = None


class RciUnavailable(RuntimeError):
    """A sanitized RCI failure safe to handle at the route boundary."""

    def __init__(self, state: str = "unavailable") -> None:
        super().__init__(state)
        self.state = state


def _read_limited(response: Any, limit: int) -> bytes:
    data = response.read(limit + 1)
    if len(data) > limit:
        raise RciUnavailable("response_too_large")
    return data


def _contains_rci_error(value: Any) -> bool:
    if isinstance(value, dict):
        if str(value.get("status") or "").strip().lower() == "error":
            return True
        return any(_contains_rci_error(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_rci_error(item) for item in value)
    return False


def fetch_rci_json(
    path: str,
    *,
    timeout: float = 2.0,
    limit: int = 512 * 1024,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> Any:
    """Fetch one local RCI branch with bounded time and response size."""

    endpoint = str(path or "").strip().strip("/")
    if not endpoint or ".." in endpoint:
        raise ValueError("invalid RCI path")
    request = build_rci_request(f"{RCI_ROOT}/{endpoint}")
    try:
        with opener(request, timeout=timeout) as response:  # noqa: S310 - fixed local RCI root
            raw = _read_limited(response, limit)
        payload = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if int(getattr(exc, "code", 0) or 0) in (401, 403):
            raise RciUnavailable("unauthorized") from None
        raise RciUnavailable("http_error") from None
    except RciUnavailable:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        raise RciUnavailable("unavailable") from None
    if _contains_rci_error(payload):
        raise RciUnavailable("rci_error")
    return payload


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    normalized = str(value or "").strip().lower()
    if normalized in {"yes", "true", "up", "on", "online", "connected", "1"}:
        return True
    if normalized in {"no", "false", "down", "off", "offline", "disconnected", "0"}:
        return False
    return None


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, result) if math.isfinite(result) else None


def _signed_number(value: Any) -> float | None:
    """Parse a finite metric without clamping signal values below zero."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _integer(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _kib(value: Any) -> int:
    """Parse Keenetic process memory fields (for example ``"2048 kB"``)."""
    if isinstance(value, str):
        value = value.strip().split()[0] if value.strip() else ""
    return _integer(value) or 0


def _rci_memory_pair(value: Any) -> tuple[int, int] | None:
    """Parse Keenetic ``used/total`` memory values in KiB or bytes."""
    match = re.search(r"(\d+)\s*/\s*(\d+)", str(value or ""))
    if not match:
        return None
    used = int(match.group(1))
    total = int(match.group(2))
    if total <= 0 or used < 0:
        return None
    # KeeneticOS 5.x returns KiB (for example 463120/1048576).  Accept
    # byte-count responses from older or alternative firmware as well.
    if total >= 100_000_000:
        used //= 1024
        total //= 1024
    return min(used, total), total


def _first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def normalize_router_system(payload: Any, *, sampled_at: int) -> dict[str, Any]:
    """Normalize the system metrics used by the Keenetic web interface."""

    source = payload if isinstance(payload, dict) else {}
    cpu_load = _number(_first(source, "cpuload", "cpu-load", "cpu_load"))
    memory_pair = _rci_memory_pair(source.get("memory"))
    total_kib = memory_pair[1] if memory_pair else _kib(_first(source, "memtotal", "mem-total"))
    used_kib = memory_pair[0] if memory_pair else 0
    if total_kib and not memory_pair:
        used_kib = max(
            0,
            total_kib
            - _kib(_first(source, "memfree", "mem-free"))
            - _kib(_first(source, "membuffers", "mem-buffers", "buffers"))
            - _kib(_first(source, "memcache", "mem-cache", "cached")),
        )

    swap_pair = _rci_memory_pair(source.get("swap"))
    swap_total_kib = swap_pair[1] if swap_pair else _kib(_first(source, "swaptotal", "swap-total"))
    swap_used_kib = swap_pair[0] if swap_pair else max(
        0,
        swap_total_kib - min(swap_total_kib, _kib(_first(source, "swapfree", "swap-free"))),
    )
    total_bytes = max(0, total_kib) * 1024
    used_bytes = max(0, min(total_kib, used_kib)) * 1024
    result: dict[str, Any] = {
        "available": cpu_load is not None or bool(total_bytes),
        "sampled_at": int(sampled_at),
        "source": "keenetic_rci",
        "cpu": {"percent": round(min(100.0, cpu_load), 1)} if cpu_load is not None else {},
        "memory": {
            "total_bytes": total_bytes,
            "used_bytes": used_bytes,
            "available_bytes": max(0, total_bytes - used_bytes),
            "percent": round(used_bytes * 100.0 / total_bytes, 1) if total_bytes else 0.0,
            "swap_total_bytes": max(0, swap_total_kib) * 1024,
            "swap_used_bytes": max(0, min(swap_total_kib, swap_used_kib)) * 1024,
        } if total_bytes else {},
    }
    uptime = _integer(_first(source, "uptime", "up-time"))
    if uptime is not None:
        result["uptime_seconds"] = uptime
    return result


def _walk_dicts(payload: Any) -> Iterable[dict[str, Any]]:
    """Yield nested RCI records without assuming one firmware response shape."""
    if isinstance(payload, dict):
        yield payload
        for value in payload.values():
            yield from _walk_dicts(value)
    elif isinstance(payload, list):
        for value in payload:
            yield from _walk_dicts(value)


def normalize_capabilities(payload: Any, *, sampled_at: int) -> dict[str, Any]:
    """Reduce ``show/version`` to safe feature flags used by optional panels."""
    source = payload if isinstance(payload, dict) else {}
    text = json.dumps(source, ensure_ascii=False).lower()
    components: list[str] = []
    features: list[str] = []
    def extend_names(value: Any, target: list[str]) -> None:
        if isinstance(value, (list, tuple)):
            target.extend(str(item).strip()[:64] for item in value if str(item).strip())
        elif isinstance(value, dict):
            target.extend(str(item).strip()[:64] for item in value.keys() if str(item).strip())
        elif isinstance(value, str):
            target.extend(item.strip()[:64] for item in value.split(",") if item.strip())

    for branch in _walk_dicts(source):
        extend_names(branch.get("components"), components)
        extend_names(branch.get("features"), features)
    components.extend(re.findall(r"\b(?:wifi|wireless|lte|modem|mesh|usb)[a-z0-9_-]*", text))
    all_names = {item.lower() for item in components + features}
    return {
        "available": bool(source),
        "sampled_at": sampled_at,
        "model": str(_first(source, "model", "product", "hw-id", "hardware") or "")[:96],
        "firmware": str(_first(source, "version", "release", "firmware") or "")[:96],
        "wifi": any("wifi" in item or "wireless" in item for item in all_names) or "wifi" in text or "wifimaster" in text,
        "lte": any("lte" in item or "modem" in item or "qmi" in item for item in all_names) or "lte" in text or "modem" in text or "usbqmi" in text,
        "mesh": "mesh" in text,
        "components": sorted(set(components))[:64],
        "features": sorted(set(features))[:64],
    }


def _counter(record: dict[str, Any], *keys: str) -> int:
    return _integer(_first(record, *keys)) or 0


def _client_nested_value(record: dict[str, Any], key: str) -> Any:
    """Read a client metric from the host row or its Keenetic ``mws`` block."""

    direct = record.get(key)
    if direct not in (None, ""):
        return direct
    mws = record.get("mws")
    return mws.get(key) if isinstance(mws, dict) else None


def _client_interface(record: dict[str, Any]) -> str:
    mws = record.get("mws")
    if isinstance(mws, dict):
        access_point = _first(mws, "ap", "access-point", "interface")
        if access_point is not None:
            return str(access_point)[:64]
    # KeeneticOS 5.x hotspot rows keep the Wi-Fi access point flat next to
    # the bridge (``interface`` is then Bridge0/Bridge1, not the radio).
    if record.get("ap") not in (None, ""):
        return str(record["ap"])[:64]
    interface = record.get("interface")
    if isinstance(interface, dict):
        return str(_first(interface, "id", "name", "description") or "")[:64]
    return str(_first(record, "interface", "access-point", "ap") or "")[:64]


def _client_link_rate(value: Any) -> int | None:
    """Return RCI Wi-Fi link rate in bit/s (Keenetic reports it in Mbit/s)."""

    parsed = _number(value)
    if parsed is None:
        return None
    # Keenetic ``show associations``/hotspot mws values are small Mbit/s
    # numbers (for example 192 or 2401). Preserve already-normalized bps
    # values used by alternative firmware response shapes.
    return round(parsed * 1_000_000) if parsed <= 10_000 else round(parsed)


def _client_link_rates(record: dict[str, Any]) -> tuple[int | None, int | None]:
    """Return receive/send PHY rates from the client's point of view.

    Keenetic's nested ``mws`` object describes traffic relative to the access
    point: ``txrate`` is AP → client (client receive), while ``rxrate`` is
    client → AP (client send).  Alternative flat response shapes already use
    client-oriented receive/send names and are kept as fallbacks.
    """

    mws = record.get("mws")
    if isinstance(mws, dict):
        receive = _first(mws, "txrate", "tx-rate", "transmit-rate")
        send = _first(mws, "rxrate", "rx-rate", "receive-rate")
    elif record.get("ap") not in (None, ""):
        # KeeneticOS 5.x: the same AP-side fields, flat in the host row.
        return (
            _client_link_rate(_first(record, "txrate", "tx-rate")),
            _client_link_rate(_first(record, "rxrate", "rx-rate")),
        )
    else:
        receive = None
        send = None
    if receive is None:
        receive = _first(record, "rxrate", "rx-rate", "receive-rate")
    if send is None:
        send = _first(record, "txrate", "tx-rate", "send-rate")
    return _client_link_rate(receive), _client_link_rate(send)


def normalize_clients(payload: Any, *, sampled_at: int) -> dict[str, Any]:
    """Normalize hotspot/device-list entries for Top-5 and Wi-Fi client views."""
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in _walk_dicts(payload):
        address = str(_first(raw, "mac", "mac-address", "mac_address") or "").strip()[:48]
        ip = str(_first(raw, "ip", "address", "ipv4") or "").strip()[:64]
        # Nested RCI metadata contains interface/AP dictionaries with an IP or
        # a MAC-like identifier of their own.  Only hotspot host rows have a
        # stable client address *and* one of the host/device fields below.
        if not address and not ip:
            continue
        if not address and not any(key in raw for key in ("hostname", "host", "active", "registered", "mws", "rxbytes", "txbytes")):
            continue
        # The user-visible Keenetic ``name`` can contain a long registration
        # suffix (and, on older migrations, invalidly decoded text).  Prefer
        # the compact DHCP hostname when it is present.
        name = str(_first(raw, "hostname", "name", "host", "description", "id") or address or ip)[:96]
        key = (address.lower(), ip.lower())
        if key in seen:
            continue
        seen.add(key)
        rx = _counter(raw, "rxbytes", "rx-bytes", "received-bytes", "download", "rx")
        tx = _counter(raw, "txbytes", "tx-bytes", "sent-bytes", "upload", "tx")
        rssi_value = _signed_number(_client_nested_value(raw, "rssi"))
        receive_rate, send_rate = _client_link_rates(raw)
        # Wired hosts: the switch port and its negotiated speed (Mbit/s).
        port = str(raw.get("port") or "")[:16]
        port_speed = _integer(raw.get("speed")) if port else None
        items.append({
            "name": name,
            "mac": address,
            "ip": ip,
            "interface": _client_interface(raw),
            "rssi": int(rssi_value) if rssi_value is not None else None,
            "rx_rate": receive_rate,
            "tx_rate": send_rate,
            "port": port,
            "port_speed": port_speed * 1_000_000 if port_speed else None,
            "received_bytes": rx,
            "sent_bytes": tx,
            "traffic_bytes": rx + tx,
            "online": _bool(_first(raw, "active", "online", "connected", "link", "state")),
        })
    items.sort(key=lambda item: (-item["traffic_bytes"], item["name"].lower()))
    wifi = [item for item in items if item.get("rssi") is not None or "wifi" in item.get("interface", "").lower() or "wifimaster" in item.get("interface", "").lower()]
    return {"available": bool(items), "sampled_at": sampled_at, "count": len(items), "items": items[:100], "top": items[:5], "wifi": wifi[:64], "truncated": len(items) > 100}


def normalize_lte(payload: Any, *, sampled_at: int) -> dict[str, Any]:
    """Normalize every modem exposed by a Keenetic RCI branch.

    ``show/interface`` contains one top-level record per UsbQmi/UsbLte modem,
    but it also contains nested carrier records.  The previous implementation
    returned the first dictionary with a radio metric and therefore silently
    discarded every modem after the first one.  Keep a compact compatibility
    view at the top level while exposing the complete list in ``items``.
    """

    def modem_record(raw: dict[str, Any], *, top_level: bool) -> bool:
        identity = " ".join(
            str(value or "")
            for value in (
                _first(raw, "id", "interface-name", "type"),
                raw.get("description"),
                " ".join(str(item) for item in raw.get("traits", []) if item) if isinstance(raw.get("traits"), list) else "",
            )
        ).lower()
        has_modem_identity = any(token in identity for token in ("usbqmi", "usblte", "usbmbim", "modem", "mobile"))
        has_network_identity = any(key in raw for key in ("operator", "provider", "imei", "apn", "sim", "ati", "connection-state"))
        has_radio_data = any(key in raw for key in ("rsrp", "rsrq", "cinr", "sinr", "rssi", "signal", "band", "mobile"))
        return has_radio_data and (has_modem_identity or has_network_identity or top_level)

    def active_carriers(raw: dict[str, Any]) -> list[dict[str, Any]]:
        carriers = raw.get("carrier")
        source = carriers.values() if isinstance(carriers, dict) else carriers if isinstance(carriers, list) else []
        result: list[dict[str, Any]] = []
        for carrier in source:
            if not isinstance(carrier, dict) or _bool(carrier.get("active")) is False:
                continue
            result.append({
                "technology": str(_first(carrier, "technology", "mobile", "mode", "rat") or "")[:32],
                "band": str(_first(carrier, "band") or "")[:32],
                "bandwidth": _signed_number(_first(carrier, "bandwidth")),
                "earfcn": _integer(_first(carrier, "earfcn")),
                "phy_cell_id": str(_first(carrier, "phy-cell-id", "phy_cell_id") or "")[:32],
                "downlink_frequency": _integer(_first(carrier, "dl-freq", "downlink-frequency")),
                "uplink_frequency": _integer(_first(carrier, "ul-freq", "uplink-frequency")),
            })
        return result[:8]

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in _walk_dicts(payload):
        if not modem_record(raw, top_level=raw is payload):
            continue
        modem_id = str(_first(raw, "id", "interface-name") or "").strip()[:64]
        dedupe_key = modem_id.lower() or f"{_first(raw, 'imei', 'operator', 'provider')}:{len(items)}"
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        ati = raw.get("ati") if isinstance(raw.get("ati"), dict) else {}
        firmware = str(_first(raw, "fw", "firmware", "revision") or "")[:256]
        item = {
            "id": modem_id,
            "name": str(_first(raw, "description", "name") or modem_id or "LTE-модем")[:96],
            "operator": str(_first(raw, "operator", "provider", "network") or "")[:96],
            "technology": str(_first(raw, "technology", "mobile", "mode", "rat") or "")[:32],
            "connection_state": str(_first(raw, "connection-state", "state", "link") or "")[:32],
            "connected": _bool(_first(raw, "connected", "link")),
            "default_route": _bool(_first(raw, "defaultgw", "default-gateway")),
            "address": str(_first(raw, "address", "ip", "ipv4") or "")[:64],
            "mask": str(_first(raw, "mask", "netmask") or "")[:64],
            "priority": _integer(_first(raw, "priority")),
            "uptime": _integer(_first(raw, "uptime")),
            "band": str(_first(raw, "band", "cell", "earfcn") or "")[:32],
            "bandwidth": _signed_number(_first(raw, "bandwidth")),
            "rsrp": _signed_number(_first(raw, "rsrp", "signal-rsrp")),
            "rsrq": _signed_number(_first(raw, "rsrq", "signal-rsrq")),
            "cinr": _signed_number(_first(raw, "cinr", "sinr", "signal-cinr")),
            "rssi": _signed_number(_first(raw, "rssi", "signal")),
            "signal_level": _integer(_first(raw, "signal-level", "signal_level")),
            "imei": str(_first(raw, "imei") or "")[:32],
            "sim": str(_first(raw, "sim", "sim-state") or "")[:32],
            "apn": str(_first(raw, "apn") or "")[:96],
            "roaming": _bool(_first(raw, "roaming")),
            "base_station": str(_first(raw, "bssid", "base-station") or "")[:64],
            "enb_id": str(_first(raw, "enb-id", "enb_id") or "")[:32],
            "sector_id": str(_first(raw, "sector-id", "sector_id") or "")[:32],
            "tac": str(_first(raw, "tac") or "")[:32],
            "phy_cell_id": str(_first(raw, "phy-cell-id", "phy_cell_id") or "")[:32],
            "earfcn": _integer(_first(raw, "earfcn")),
            "distance": _integer(_first(raw, "distance")),
            "model": str(_first(ati, "model") or _first(raw, "product", "model-name") or "")[:128],
            "manufacturer": str(_first(ati, "manufacturer") or _first(raw, "manufacturer") or "")[:96],
            "firmware": firmware,
            "carriers": active_carriers(raw),
            "interface_type": str(raw.get("type") or "")[:32],
            "web_address": str(raw.get("web-address") or "")[:64],
            "wan_address": str(raw.get("wwan-address") or "")[:64],
            "details": {key: str(value)[:256] for key, value in {
                "hardware": ati.get("hardware"),
                "software": ati.get("revision"),
                "manufacturer": _first(ati, "manufacturer") or raw.get("manufacturer"),
                "usb_vendor": raw.get("vendor"),
                "usb_product": raw.get("model"),
                "serial": ("•••• " + str(raw["serial"])[-4:]) if raw.get("serial") else None,
                "iccid": ("•••• " + str(raw["uiccid"])[-4:]) if raw.get("uiccid") else None,
                "imsi": ("•••• " + str(raw["imsi"])[-4:]) if raw.get("imsi") else None,
            }.items() if value is not None and str(value).strip()},
        }
        items.append(item)

    items.sort(key=lambda item: (not bool(item.get("default_route")), str(item.get("id") or item.get("name") or "").lower()))
    result: dict[str, Any] = {
        "available": bool(items),
        "sampled_at": sampled_at,
        "count": len(items),
        "items": items,
    }
    if items:
        # Preserve the original single-modem contract for older frontends.
        result.update({key: value for key, value in items[0].items() if key not in {"id", "name", "carriers"}})
        result["signal"] = items[0].get("rssi")
    return result


def sample_router_clients(
    *,
    rci_fetcher: Callable[[str], Any] = fetch_rci_json,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Fetch the rich client list only after the user opens the section."""
    sampled_at = int(clock())
    errors: list[str] = []
    for path in ("show/ip/hotspot", "show/device-list"):
        try:
            payload = rci_fetcher(path)
            result = normalize_clients(payload, sampled_at=sampled_at)
            result["source"] = path
            return result
        except RciUnavailable as exc:
            errors.append(exc.state)
    return {"available": False, "sampled_at": sampled_at, "count": 0, "items": [], "top": [], "wifi": [], "state": errors[0] if errors else "unavailable"}


def cached_router_capabilities(*, cache_ttl: float = 3600.0, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    global _cached_capabilities
    now = clock()
    with _capability_lock:
        cached = _cached_capabilities
        if cached is None or now - cached[0] >= max(60.0, cache_ttl):
            try:
                payload = normalize_capabilities(fetch_rci_json("show/version"), sampled_at=int(now))
            except RciUnavailable as exc:
                payload = {"available": False, "sampled_at": int(now), "state": exc.state, "wifi": False, "lte": False, "mesh": False, "components": [], "features": []}
            _cached_capabilities = (now, payload)
        return copy.deepcopy(_cached_capabilities[1])


def sample_router_lte(
    *,
    rci_fetcher: Callable[[str], Any] = fetch_rci_json,
    clock: Callable[[], float] = time.time,
    include_web: bool = True,
) -> dict[str, Any]:
    """Probe optional modem branches on demand; LTE absence is not an error."""
    sampled_at = int(clock())
    successful_fetch = False
    # Current KeeneticOS exposes UsbQmi/UsbLte radio metrics directly inside
    # show/interface.  Older releases may still have one of the dedicated
    # branches below.
    for path in ("show/interface", "show/lte", "show/modem", "show/usb/modem"):
        try:
            result = normalize_lte(rci_fetcher(path), sampled_at=sampled_at)
            successful_fetch = True
            result["source"] = path
            result["rci_available"] = True
            if result.get("available") and include_web:
                from services.router_modem_web import enrich_modem

                deadline = time.monotonic() + 8
                for item in result["items"]:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    enrich_modem(item, budget=remaining)
                result.update({key: value for key, value in result["items"][0].items() if key not in {"id", "name", "carriers"}})
            if result.get("available"):
                return result
        except RciUnavailable:
            continue
    return {
        "available": False,
        "rci_available": successful_fetch,
        "sampled_at": sampled_at,
        "items": [],
    }


def _ping_numbers(output: str) -> list[float]:
    samples: list[float] = []
    for value in re.findall(r"(?:time|время)[=<]\s*([0-9]+(?:[.,][0-9]+)?)\s*ms", output, re.I):
        try:
            samples.append(float(value.replace(",", ".")))
        except ValueError:
            continue
    return samples


def _trace_hops(output: str) -> list[dict[str, Any]]:
    """Convert BusyBox traceroute rows into a small presentation-safe DTO."""
    hops: list[dict[str, Any]] = []
    for line in str(output or "").splitlines():
        match = re.match(r"^\s*(\d+)\s+(.+?)\s*$", line)
        if not match:
            continue
        response = match.group(2).strip()
        address_match = re.search(r"((?:\d{1,3}\.){3}\d{1,3}|[0-9A-Fa-f]*:[0-9A-Fa-f:]+)", response)
        latency_match = re.search(r"([0-9]+(?:[.,][0-9]+)?)\s*ms\b", response, re.I)
        hops.append({
            "number": int(match.group(1)),
            "responded": response.replace("*", "").strip() != "",
            "address": address_match.group(1) if address_match else "",
            "latency_ms": float(latency_match.group(1).replace(",", ".")) if latency_match else None,
        })
    return hops


def _describe_trace(result: dict[str, Any], output: str) -> None:
    hops = _trace_hops(output)
    answered = sum(1 for hop in hops if hop["responded"])
    total = len(hops)
    result["trace_hops"] = hops
    result["trace_responded"] = answered
    result["trace_total_hops"] = total
    if total and answered == 0:
        result["trace_state"] = "filtered"
        result["trace_summary"] = "Маршрут скрыт сетью"
        ping_note = " Интернет при этом работает: Ping до адреса прошёл." if result.get("available") else ""
        result["trace_note"] = f"Ни один из {total} промежуточных узлов не ответил. Оператор или роутеры по пути могут блокировать трассировку.{ping_note}"
    elif total and answered < total:
        result["trace_state"] = "partial"
        result["trace_summary"] = "Маршрут получен частично"
        result["trace_note"] = f"Ответили {answered} из {total} узлов. Пропуски обычно означают, что часть оборудования не отвечает на служебные запросы."
    elif total:
        result["trace_state"] = "complete"
        result["trace_summary"] = "Маршрут построен"
        result["trace_note"] = f"Получены ответы от всех {total} показанных узлов."
    else:
        result["trace_state"] = "unavailable"
        result["trace_summary"] = "Трассировка не выполнена"
        result["trace_note"] = "Команда не вернула сведения о маршруте. Технический ответ можно посмотреть ниже."


def _trace_command(target: str, *, which: Callable[[str], str | None] = shutil.which) -> tuple[list[str], str, int]:
    """Prefer KeeneticOS' TCP traceroute; fall back to portable BusyBox."""
    keenetic_trace = "/usr/sbin/traceroute"
    if Path(keenetic_trace).is_file():
        return ([keenetic_trace, "-c", "3", "-w", "1", "-s", "52", "-t", "8", "-T", "tcp", target], "keenetic-tcp", 15)
    # Keep the portable invocation symbolic.  BusyBox installations commonly
    # expose the command through PATH, and using an absolute host-specific
    # result from ``shutil.which`` makes the payload and tests environment
    # dependent while offering no runtime benefit.
    _ = which
    return (["traceroute", "-n", "-m", "8", "-q", "1", "-w", "1", target], "traceroute", 12)


def channel_check(
    target: str = "1.1.1.1",
    *,
    count: int = 4,
    include_trace: bool = False,
    runner: Callable[..., Any] = subprocess.run,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Run a bounded ping and optional trace only from an explicit user action."""
    target = str(target or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,253}", target):
        raise ValueError("invalid target")
    count = max(1, min(8, int(count or 4)))
    started = int(clock())
    try:
        ping = runner(["ping", "-c", str(count), "-W", "1", target], capture_output=True, text=True, timeout=12, check=False)
        output = f"{getattr(ping, 'stdout', '')}\n{getattr(ping, 'stderr', '')}"[:16_384]
    except (OSError, subprocess.SubprocessError) as exc:
        return {"available": False, "target": target, "sampled_at": started, "state": "unavailable", "error": str(exc)[:160]}
    samples = _ping_numbers(output)
    loss_match = re.search(r"([0-9]+(?:[.,][0-9]+)?)%\s*(?:packet\s+)?loss", output, re.I)
    loss = float(loss_match.group(1).replace(",", ".")) if loss_match else (0.0 if samples else 100.0)
    average = round(statistics.fmean(samples), 1) if samples else None
    jitter = round(statistics.pstdev(samples), 1) if len(samples) > 1 else 0.0 if samples else None
    result: dict[str, Any] = {"available": bool(samples) or loss < 100, "target": target, "sampled_at": started, "sent": count, "received": len(samples), "loss_percent": round(loss, 1), "latency_ms": average, "jitter_ms": jitter, "state": "good" if loss == 0 and (average is None or average < 120) else "warning" if loss < 25 else "bad"}
    if include_trace:
        try:
            trace_command, trace_kind, trace_timeout = _trace_command(target)
            trace = runner(
                trace_command,
                capture_output=True,
                text=True,
                timeout=trace_timeout,
                check=False,
            )
            result["trace"] = f"{getattr(trace, 'stdout', '')}\n{getattr(trace, 'stderr', '')}"[:16_384]
            _describe_trace(result, result["trace"])
            result["trace_command"] = trace_kind
        except (OSError, subprocess.SubprocessError) as exc:
            result["trace"] = f"traceroute недоступен: {exc}"[:512]
            result["trace_state"] = "unavailable"
            result["trace_summary"] = "Трассировка недоступна"
            result["trace_note"] = "Не удалось запустить системную команду traceroute."
            result["trace_hops"] = []
            result["trace_responded"] = 0
            result["trace_total_hops"] = 0
            result["trace_command"] = "traceroute"
    return result


def _record_incident(snapshot: dict[str, Any], *, now: int) -> None:
    global _previous_health
    internet = snapshot.get("internet") or {}
    conntrack = snapshot.get("conntrack") or {}
    state = (
        "offline"
        if internet.get("available") is False or internet.get("internet") is False
        else "degraded"
        if conntrack.get("tone") in {"warning", "danger"}
        else "normal"
    )
    if state != _previous_health:
        if _previous_health is not None:
            _incident_log.insert(
                0,
                {
                    "at": now,
                    "state": state,
                    "previous": _previous_health,
                    "message": {
                        "offline": "Связь с интернетом потеряна",
                        "degraded": "Таблица соединений работает с повышенной нагрузкой",
                        "normal": "Состояние восстановлено",
                    }[state],
                },
            )
            del _incident_log[30:]
        _previous_health = state
    snapshot["incidents"] = copy.deepcopy(_incident_log)


def normalize_internet_status(payload: Any) -> dict[str, Any]:
    source = payload if isinstance(payload, dict) else {}
    gateway_value = _first(source, "gateway-accessible", "gateway_accessible")
    dns_value = _first(source, "dns-accessible", "dns_accessible")
    captive_value = _first(source, "captive-accessible", "captive_accessible")
    host_value = _first(source, "host-accessible", "host_accessible")
    gateway = source.get("gateway")
    if isinstance(gateway, list):
        gateway = gateway[0] if gateway else {}
    if isinstance(gateway, dict):
        gateway_value = gateway_value if gateway_value is not None else gateway.get("accessible")
    else:
        gateway = {}
    internet = _bool(source.get("internet"))
    return {
        "available": True,
        "internet": internet,
        "gateway": _bool(gateway_value),
        "dns": _bool(dns_value),
        "captive": _bool(captive_value),
        "host": _bool(host_value),
        "reliable": _bool(source.get("reliable")),
        "checking": _bool(source.get("checking")),
        "checked": str(source.get("checked") or "")[:96],
        "interface": str(_first(source, "interface") or gateway.get("interface") or "")[:64],
        "address": "",
    }


def normalize_dns_diagnostics(log_text: Any, *, sampled_at: int) -> dict[str, Any]:
    """Reduce recent router log lines to a safe encrypted-DNS health DTO.

    Keenetic's ``dns-accessible`` flag only proves that *some* DNS lookup
    succeeded.  It does not tell us that configured DoH/DoT upstreams are
    healthy.  The log parser therefore looks for transport-specific failures
    while deliberately returning short, non-sensitive explanations instead of
    forwarding raw log lines to the browser.
    """

    text = str(log_text or "")
    if not text.strip():
        return {
            "available": False,
            "state": "unavailable",
            "sampled_at": int(sampled_at),
            "source": "",
            "failure_count": 0,
            "failures": [],
            "summary": "Журнал DNS недоступен",
        }

    # ``ndmc`` wraps long records onto indented continuation lines.  Join
    # those records before matching, otherwise the error marker can be split
    # away from the process name.
    logical_lines: list[str] = []
    for raw_line in text.splitlines():
        if raw_line[:1].isspace() and logical_lines:
            logical_lines[-1] = f"{logical_lines[-1]} {raw_line.strip()}"
        elif raw_line.strip():
            logical_lines.append(raw_line.strip())

    def extract_target(line: str, transport: str) -> str:
        """Extract only a safe upstream label from a diagnostic record."""

        quoted = re.findall(r"[\"']([^\"']+)[\"']", line)
        for candidate in quoted:
            value = candidate.strip()
            if transport == "DoH" and value.lower().startswith(("https://", "http://")):
                try:
                    parsed = urllib.parse.urlsplit(value)
                    if parsed.hostname:
                        hostname = parsed.hostname
                        if ":" in hostname and not hostname.startswith("["):
                            hostname = f"[{hostname}]"
                        try:
                            port = f":{parsed.port}" if parsed.port else ""
                        except ValueError:
                            port = ""
                        path = parsed.path or "/"
                        return urllib.parse.urlunsplit((parsed.scheme.lower(), f"{hostname}{port}", path, "", ""))[:160]
                except ValueError:
                    continue
            if transport == "DoT" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]{1,127}", value):
                if value.lower() not in {"system", "proxy", "stubby"}:
                    return value[:128]
        return ""

    failures: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw_line in logical_lines[-200:]:
        line = raw_line.strip()
        lower = line.lower()
        if not line:
            continue

        transport = ""
        reason = ""
        if "https-dns-proxy" in lower and (
            "curlinfo_ssl_verifyresult" in lower
            or "curl error" in lower
            or "timed out" in lower
            or "timeout" in lower
            or "failed" in lower
        ):
            transport = "DoH"
            reason = (
                "TLS-соединение не установлено"
                if "ssl_verifyresult" in lower
                else "слишком много неудачных запросов"
                if "too many failed requests" in lower
                else "тайм-аут соединения"
                if "timed out" in lower or "timeout" in lower
                else "ошибка запроса"
            )
        elif "stubby" in lower and (
            "too many failed requests" in lower
            or "failed" in lower
            or "timeout" in lower
        ):
            transport = "DoT"
            reason = (
                "слишком много неудачных запросов"
                if "too many failed requests" in lower
                else "тайм-аут соединения"
                if "timeout" in lower
                else "ошибка запроса"
            )
        elif "unexpectedly stopped" in lower and ("doh" in lower or "dot" in lower):
            transport = "DoH" if "doh" in lower else "DoT"
            reason = "прокси неожиданно остановился"

        if not transport:
            continue
        target = extract_target(line, transport)
        key = (transport, target, reason)
        if key in seen:
            continue
        seen.add(key)
        failure = {"transport": transport, "reason": reason}
        if target:
            failure["target"] = target
        failures.append(failure)

    transports = sorted({item["transport"] for item in failures})
    if failures:
        joined = "/".join(transports)
        summary = f"Ошибки зашифрованного DNS ({joined})"
        state = "error"
    else:
        summary = "Ошибок зашифрованного DNS не обнаружено"
        state = "ok"
    return {
        "available": True,
        "state": state,
        "sampled_at": int(sampled_at),
        "source": "log",
        "failure_count": len(failures),
        "failures": failures[:8],
        "summary": summary,
    }


def sample_dns_diagnostics(
    *,
    runner: Callable[..., Any] = subprocess.run,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Read a bounded recent log window without making network requests."""

    sampled_at = int(clock())
    output = ""
    for command in (("logread", "-l", "160"), ("ndmc", "-c", "show log"), ("dmesg",)):
        try:
            completed = runner(
                list(command),
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
                **({"env": firmware_env()} if command[0] == "ndmc" else {}),
            )
        except (OSError, UnicodeError, subprocess.SubprocessError):
            continue
        output = str(getattr(completed, "stdout", "") or "")[:65_536]
        if output.strip():
            break
    return normalize_dns_diagnostics(output, sampled_at=sampled_at)


def _read_nonnegative_int(path: Path, reader: Callable[[Path], str]) -> int | None:
    try:
        return max(0, int(reader(path).strip()))
    except (OSError, ValueError, TypeError):
        return None


def sample_conntrack(*, reader: Callable[[Path], str]) -> dict[str, Any]:
    count = _read_nonnegative_int(PROC_CONNTRACK_COUNT, reader)
    maximum = _read_nonnegative_int(PROC_CONNTRACK_MAX, reader)
    if count is None or maximum is None or maximum <= 0:
        return {"available": False}
    percent = round(min(999.9, count * 100.0 / maximum), 1)
    return {
        "available": True,
        "count": count,
        "max": maximum,
        "available_entries": max(0, maximum - count),
        "percent": percent,
        "tone": "danger" if percent >= 90 else "warning" if percent >= 75 else "normal",
    }


def _interface_records(payload: Any) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if isinstance(payload, list):
        records.extend(item for item in payload if isinstance(item, dict))
    elif isinstance(payload, dict):
        direct = payload.get("interface")
        if isinstance(direct, list):
            records.extend(item for item in direct if isinstance(item, dict))
        elif isinstance(direct, dict):
            records.append(direct)
        elif _first(payload, "id", "name", "interface-name") is not None:
            records.append(payload)
        else:
            for key, value in payload.items():
                if not isinstance(value, dict):
                    continue
                item = dict(value)
                item.setdefault("id", key)
                records.append(item)
    return records


def _interface_kind(item: dict[str, Any], name: str) -> str:
    combined = f"{name} {item.get('type', '')} {item.get('description', '')}".lower()
    if _bool(item.get("defaultgw")) is True or any(token in combined for token in ("isp", "pppoe", "usbqmi", "usblte")):
        return "wan"
    if any(token in combined for token in ("wireguard", "openvpn", "sstp", "l2tp", "pptp", "ipsec", "vpn")):
        return "vpn"
    if any(token in combined for token in ("wifi", "accesspoint", "radio")):
        return "wifi"
    return "lan"


def _interface_online(item: dict[str, Any]) -> bool | None:
    values = [_bool(item.get(key)) for key in ("state", "link", "connected")]
    known = [value for value in values if value is not None]
    if not known:
        return None
    return all(known)


_INTERFACE_COUNTER_KEYS = (
    "rxbytes", "received-bytes", "received_bytes", "txbytes", "sent-bytes", "sent_bytes",
    "rxspeed", "receive-speed", "txspeed", "send-speed", "rxerrors", "rx-errors",
    "receive-errors", "txerrors", "tx-errors", "send-errors", "rxdropped", "rx-dropped",
    "receive-dropped", "txdropped", "tx-dropped", "send-dropped",
)


def _has_interface_metrics(record: dict[str, Any]) -> bool:
    return any(key in record and record[key] not in (None, "") for key in _INTERFACE_COUNTER_KEYS)


def _interface_stat_targets(payload: Any) -> list[str]:
    """Select active rows which need the cheap per-interface stat request."""

    candidates: list[tuple[int, str]] = []
    for raw in _interface_records(payload):
        name = str(_first(raw, "id", "name", "interface-name") or "").strip()
        if not name or _interface_online(raw) is not True or _has_interface_metrics(raw):
            continue
        kind = _interface_kind(raw, name)
        # Master radio rows duplicate their active access-point counters on
        # current KeeneticOS and do not expose a meaningful instantaneous
        # bitrate of their own.  Query AP rows instead.
        item_type = str(raw.get("type") or "").strip().lower()
        if item_type == "wifimaster" or ("/" not in name and name.lower().startswith("wifimaster")):
            continue
        priority = 0 if _bool(raw.get("defaultgw")) is True else {"wan": 1, "vpn": 2, "wifi": 3, "lan": 4}.get(kind, 5)
        candidates.append((priority, name))
    targets: list[str] = []
    for _priority, name in sorted(candidates, key=lambda item: (item[0], item[1].lower())):
        if name not in targets:
            targets.append(name)
        if len(targets) >= 16:
            break
    return targets


def normalize_interfaces(
    payload: Any,
    *,
    now: float,
    interface_stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    global _previous_interfaces
    normalized: list[dict[str, Any]] = []
    counters: dict[str, tuple[int, int]] = {}
    for raw in _interface_records(payload):
        name = str(_first(raw, "id", "name", "interface-name") or "").strip()[:64]
        if not name:
            continue
        stat = (interface_stats or {}).get(name)
        metrics = stat if isinstance(stat, dict) and _has_interface_metrics(stat) else raw
        metrics_available = _has_interface_metrics(metrics)
        received = _integer(_first(metrics, "rxbytes", "received-bytes", "received_bytes"))
        sent = _integer(_first(metrics, "txbytes", "sent-bytes", "sent_bytes"))
        if received is not None and sent is not None:
            counters[name] = (received, sent)
        normalized.append({
            "name": name,
            "description": str(raw.get("description") or "")[:96],
            "kind": _interface_kind(raw, name),
            "online": _interface_online(raw),
            "state": str(raw.get("state") or "")[:24],
            "link": str(raw.get("link") or "")[:24],
            "connected": str(raw.get("connected") or "")[:24],
            "address": str(raw.get("address") or "")[:64],
            "default_gateway": _bool(raw.get("defaultgw")) is True,
            "metrics_available": metrics_available,
            "received_bytes": received,
            "sent_bytes": sent,
            "receive_bits_per_second": _integer(_first(metrics, "rxspeed", "receive-speed")),
            "send_bits_per_second": _integer(_first(metrics, "txspeed", "send-speed")),
            "receive_errors": _integer(_first(metrics, "rxerrors", "rx-errors", "receive-errors")),
            "send_errors": _integer(_first(metrics, "txerrors", "tx-errors", "send-errors")),
            "receive_dropped": _integer(_first(metrics, "rxdropped", "rx-dropped", "receive-dropped")),
            "send_dropped": _integer(_first(metrics, "txdropped", "tx-dropped", "send-dropped")),
        })

    with _interface_lock:
        previous = _previous_interfaces
        _previous_interfaces = (now, counters)
    elapsed = max(0.0, now - previous[0]) if previous else 0.0
    old = previous[1] if previous else {}
    for item in normalized:
        if item["receive_bits_per_second"] is not None or item["send_bits_per_second"] is not None or not elapsed:
            continue
        current = counters.get(item["name"])
        previous_counter = old.get(item["name"])
        if current is None or previous_counter is None:
            continue
        old_rx, old_tx = previous_counter
        if item["received_bytes"] is not None and item["received_bytes"] >= old_rx:
            item["receive_bits_per_second"] = round((item["received_bytes"] - old_rx) * 8 / elapsed)
        if item["sent_bytes"] is not None and item["sent_bytes"] >= old_tx:
            item["send_bits_per_second"] = round((item["sent_bytes"] - old_tx) * 8 / elapsed)

    priority = {"wan": 0, "vpn": 1, "wifi": 2, "lan": 3}
    normalized.sort(key=lambda item: (priority.get(item["kind"], 4), not bool(item["online"]), item["name"].lower()))
    return {"available": bool(normalized), "count": len(normalized), "items": normalized[:64], "truncated": len(normalized) > 64}


def sample_router_diagnostics(
    *,
    reader: Callable[[Path], str] = lambda path: path.read_text(encoding="utf-8", errors="ignore"),
    rci_fetcher: Callable[[str], Any] = fetch_rci_json,
    command_runner: Callable[..., Any] = subprocess.run,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Return the lightweight diagnostics snapshot; individual branches may fail.

    ``command_runner`` remains in the signature for callers which used to
    inject the system-log reader.  Reading that log is deliberately kept out
    of this periodic snapshot; use :func:`sample_dns_diagnostics` through the
    explicit on-demand route instead.
    """

    now = clock()
    del command_runner
    result: dict[str, Any] = {
        "schema_version": 1,
        "sampled_at": int(now),
        "freshness": {"state": "fresh", "age_seconds": 0, "stale_after_seconds": 15},
        "conntrack": sample_conntrack(reader=reader),
    }
    rci_states: list[str] = []
    try:
        result["internet"] = normalize_internet_status(rci_fetcher("show/internet/status"))
    except RciUnavailable as exc:
        rci_states.append(exc.state)
        result["internet"] = {"available": False}
    try:
        interface_payload = rci_fetcher("show/interface")
        interface_stats: dict[str, Any] = {}
        for name in _interface_stat_targets(interface_payload):
            try:
                encoded = urllib.parse.quote(name, safe="")
                interface_stats[name] = rci_fetcher(f"show/interface/stat?name={encoded}")
            except RciUnavailable:
                continue
        result["interfaces"] = normalize_interfaces(interface_payload, now=now, interface_stats=interface_stats)
        internet = result["internet"]
        interface_name = internet.get("interface", "")
        interfaces = result["interfaces"]["items"]
        candidates = ([item for item in interfaces if item["name"] == interface_name]
                      if interface_name else [item for item in interfaces if item["default_gateway"]])
        if len(candidates) == 1 and candidates[0]["online"] is not False:
            internet["address"] = candidates[0]["address"]
    except RciUnavailable as exc:
        rci_states.append(exc.state)
        result["interfaces"] = {"available": False, "count": 0, "items": [], "truncated": False}
    result["rci"] = {
        "available": bool(result["internet"].get("available") or result["interfaces"].get("available")),
        "state": "available" if not rci_states else rci_states[0],
    }
    _record_incident(result, now=int(now))
    return result


def sample_router_system(
    *,
    rci_fetcher: Callable[[str], Any] = fetch_rci_json,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Read the lightweight RCI branch used by Keenetic's system gauges."""

    sampled_at = int(clock())
    try:
        payload = rci_fetcher("show/system")
    except RciUnavailable as exc:
        return {
            "available": False,
            "sampled_at": sampled_at,
            "source": "keenetic_rci",
            "state": exc.state,
            "cpu": {},
            "memory": {},
        }
    result = normalize_router_system(payload, sampled_at=sampled_at)
    result["state"] = "available" if result["available"] else "invalid"
    return result


def cached_router_system(
    *,
    cache_ttl: float = 4.0,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Return a short-lived RCI system snapshot for the resource endpoint."""

    global _cached_system
    now = clock()
    with _system_lock:
        cached = _cached_system
        if cached is None or now - cached[0] >= max(1.0, cache_ttl):
            snapshot = sample_router_system(clock=clock)
            _cached_system = (now, snapshot)
        else:
            snapshot = cached[1]
        result = copy.deepcopy(snapshot)
    age = max(0, int(now - float(result.get("sampled_at") or now)))
    result["age_seconds"] = age
    result["stale"] = age > int(cache_ttl)
    return result


def apply_router_resource_telemetry(
    payload: dict[str, Any],
    *,
    system_reader: Callable[[], dict[str, Any]] | None = None,
) -> None:
    """Prefer Keenetic's own CPU/RAM figures over procfs, in place.

    Both ``/api/system/resources`` handlers (the core DevTools one and the
    optional diagnostics module one) call this, so the dashboard shows the
    same numbers as the router web interface whichever handler is active.
    """

    reader = system_reader or cached_router_system
    try:
        keenetic = reader()
    except Exception:  # noqa: BLE001 - vendor-compatible metrics are optional
        keenetic = {
            "available": False,
            "source": "keenetic_rci",
            "state": "unavailable",
            "cpu": {},
            "memory": {},
        }
    procfs_cpu = payload.get("cpu", {}).get("percent")
    procfs_memory = payload.get("memory", {}).get("percent")
    # "Without cache" memory comes from /proc/meminfo; the firmware counts it
    # differently (and by its nominal 1 GB), so it is only the fallback.
    procfs_has_memory = bool(payload.get("memory", {}).get("total_bytes"))
    if keenetic.get("available"):
        if keenetic.get("cpu", {}).get("percent") is not None:
            payload.setdefault("cpu", {})["percent"] = keenetic["cpu"]["percent"]
        if keenetic.get("memory") and not procfs_has_memory:
            payload["memory"] = dict(keenetic["memory"])
        if keenetic.get("uptime_seconds") is not None:
            payload["uptime_seconds"] = keenetic["uptime_seconds"]
    payload["resource_telemetry"] = {
        "source": "keenetic_rci" if keenetic.get("available") else "linux_procfs",
        "source_label": "KeeneticOS RCI" if keenetic.get("available") else "Linux procfs",
        "state": keenetic.get("state", "unavailable"),
        "comparison": {
            "keenetic_rci": {
                "cpu_percent": keenetic.get("cpu", {}).get("percent"),
                "memory_percent": keenetic.get("memory", {}).get("percent"),
            },
            "linux_procfs": {
                "cpu_percent": procfs_cpu,
                "memory_percent": procfs_memory,
            },
        },
    }


def cached_router_diagnostics(
    *,
    cache_ttl: float = 10.0,
    stale_after: int = 15,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Return a short-lived copy so 5 s UI polling does not hammer RCI."""

    global _cached_snapshot
    now = clock()
    with _snapshot_lock:
        cached = _cached_snapshot
        if cached is None or now - cached[0] >= max(1.0, cache_ttl):
            snapshot = sample_router_diagnostics(clock=clock)
            _cached_snapshot = (now, snapshot)
        else:
            snapshot = cached[1]
        result = copy.deepcopy(snapshot)
    age = max(0, int(now - float(result.get("sampled_at") or now)))
    result["freshness"] = {
        "state": "fresh" if age <= stale_after else "stale",
        "age_seconds": age,
        "stale_after_seconds": stale_after,
    }
    return result


def _walk_processes(payload: Any) -> Iterable[dict[str, Any]]:
    if isinstance(payload, dict):
        if _first(payload, "pid", "name", "id") is not None and any(
            key in payload for key in ("pid", "vm-size", "statistics", "service")
        ):
            yield payload
        for value in payload.values():
            yield from _walk_processes(value)
    elif isinstance(payload, list):
        for value in payload:
            yield from _walk_processes(value)


def _nested_cpu(item: dict[str, Any]) -> float:
    statistics = item.get("statistics")
    cpu = statistics.get("cpu") if isinstance(statistics, dict) else None
    if not isinstance(cpu, dict):
        cpu = item.get("cpu")
    if isinstance(cpu, dict):
        return round(_number(_first(cpu, "cur", "current", "avg")) or 0.0, 1)
    return round(_number(cpu) or 0.0, 1)


def normalize_processes(payload: Any, *, sampled_at: int) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for raw in _walk_processes(payload):
        pid = _integer(raw.get("pid")) or 0
        object_info = raw.get("object") if isinstance(raw.get("object"), dict) else {}
        name = str(raw.get("comm") or raw.get("name") or raw.get("id") or "process").strip()[:96]
        # KeeneticOS 5.x reports the nginx master as comm "null": name it after its service.
        if name == "null" and object_info.get("id"):
            name = str(object_info["id"]).strip().lower()[:96]
        identity = (pid, name)
        if identity in seen:
            continue
        seen.add(identity)
        rss = _first(raw, "vm-rss", "vm_rss", "rss")
        virtual = _first(raw, "vm-size", "vm_size")
        memory_source = "rss" if rss is not None else "virtual" if virtual is not None else "unknown"
        memory = rss if rss is not None else virtual if virtual is not None else raw.get("memory")
        service = raw.get("service") if isinstance(raw.get("service"), dict) else {}
        items.append({
            "pid": pid,
            "name": name,
            "service": str(object_info.get("id") or raw.get("id") or "")[:128],
            "state": str(raw.get("state") or service.get("state") or "")[:48],
            "cpu_percent": _nested_cpu(raw),
            "memory_bytes": max(0, _kib(memory)) * 1024 if memory is not None else None,
            "memory_source": memory_source,
            "threads": _integer(raw.get("threads")) or 0,
        })
    items.sort(key=lambda item: (-item["cpu_percent"], -(item["memory_bytes"] or 0), item["name"].lower()))
    return {
        "schema_version": 1,
        "sampled_at": sampled_at,
        "source": "rci",
        "count": len(items),
        "items": items[:80],
        "truncated": len(items) > 80,
    }


def sample_router_processes(
    *,
    rci_fetcher: Callable[[str], Any] = fetch_rci_json,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Fetch the heavy RCI process list. This function must only run on demand."""

    return normalize_processes(rci_fetcher("show/processes"), sampled_at=int(clock()))


def reset_router_diagnostic_sampler() -> None:
    global _previous_interfaces, _cached_snapshot, _cached_system, _cached_capabilities, _incident_log, _previous_health
    with _interface_lock:
        _previous_interfaces = None
    with _snapshot_lock:
        _cached_snapshot = None
    with _system_lock:
        _cached_system = None
    with _capability_lock:
        _cached_capabilities = None
    _incident_log = []
    _previous_health = None
