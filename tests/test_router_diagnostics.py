from __future__ import annotations

import json
from types import SimpleNamespace
from pathlib import Path

from services.router_diagnostics import (
    RciUnavailable,
    channel_check,
    fetch_rci_json,
    normalize_internet_status,
    normalize_interfaces,
    normalize_capabilities,
    normalize_clients,
    normalize_dns_diagnostics,
    normalize_lte,
    normalize_router_system,
    normalize_processes,
    reset_router_diagnostic_sampler,
    sample_conntrack,
    sample_dns_diagnostics,
    sample_router_clients,
    sample_router_diagnostics,
    sample_router_lte,
)


def test_normalize_dns_diagnostics_detects_doh_dot_transport_failures_without_raw_logs():
    payload = normalize_dns_diagnostics(
        '\n'.join(
            [
                'https-dns-proxy: "https://dns.google/dns-query": CURLINFO_SSL_VERIFYRESULT: Error (unable to establish TLS connection)',
                'stubby: "8.8.8.8": too many failed requests, try to reload process',
                'ndm: Service: "DoT "System" proxy #1": unexpectedly stopped.',
            ]
        ),
        sampled_at=42,
    )

    assert payload["available"] is True
    assert payload["state"] == "error"
    assert payload["failure_count"] == 3
    assert {item["transport"] for item in payload["failures"]} == {"DoH", "DoT"}
    assert "https://dns.google/dns-query" in {item.get("target") for item in payload["failures"]}
    assert "8.8.8.8" in {item.get("target") for item in payload["failures"]}
    assert "dns.google" not in payload["summary"]


def test_sample_dns_diagnostics_uses_logread_then_dmesg_fallback():
    commands = []

    def runner(command, **_kwargs):
        commands.append(command)
        if command[0] == "logread":
            return SimpleNamespace(stdout="", stderr="")
        return SimpleNamespace(stdout='stubby: "8.8.8.8": too many failed\n requests', stderr="")

    payload = sample_dns_diagnostics(runner=runner, clock=lambda: 42)

    assert commands == [["logread", "-l", "160"], ["ndmc", "-c", "show log"]]
    assert payload["state"] == "error"
    assert payload["failures"][0]["transport"] == "DoT"


def test_light_snapshot_does_not_read_router_log():
    proc = {
        "/proc/sys/net/netfilter/nf_conntrack_count": "1",
        "/proc/sys/net/netfilter/nf_conntrack_max": "10",
    }

    def fetch(path):
        if path == "show/internet/status":
            return {"internet": True, "gateway-accessible": True, "dns-accessible": True}
        if path == "show/interface":
            return []
        raise AssertionError(path)

    def runner(_command, **_kwargs):
        raise AssertionError("periodic snapshot must not read router logs")

    payload = sample_router_diagnostics(
        reader=lambda path: proc[path.as_posix()],
        rci_fetcher=fetch,
        command_runner=runner,
        clock=lambda: 100,
    )

    assert payload["internet"]["dns"] is True
    assert "dns_diagnostics" not in payload["internet"]


def test_normalize_router_system_matches_keenetic_web_gauges():
    payload = normalize_router_system(
        {
            "cpuload": 3,
            "memory": "463120/1048576",
            "swap": "0/1313788",
            "uptime": "254212",
        },
        sampled_at=42,
    )

    assert payload["source"] == "keenetic_rci"
    assert payload["cpu"] == {"percent": 3.0}
    assert payload["memory"]["total_bytes"] == 1_048_576 * 1024
    assert payload["memory"]["used_bytes"] == 463_120 * 1024
    assert payload["memory"]["percent"] == 44.2
    assert payload["memory"]["swap_total_bytes"] == 1_313_788 * 1024
    assert payload["memory"]["swap_used_bytes"] == 0
    assert payload["uptime_seconds"] == 254_212


def test_normalize_internet_status_handles_keenetic_accessibility_flags():
    payload = normalize_internet_status(
        {
            "internet": True,
            "gateway-accessible": "yes",
            "dns-accessible": "yes",
            "captive-accessible": False,
            "gateway": [{"interface": "ISP", "address": "192.0.2.2"}],
        }
    )

    assert payload["internet"] is True
    assert payload["gateway"] is True
    assert payload["dns"] is True
    assert payload["captive"] is False
    assert payload["interface"] == "ISP"
    assert payload["address"] == ""


def test_snapshot_uses_active_interface_address_not_gateway():
    def fetch(path):
        if path == "show/internet/status":
            return {"internet": True, "gateway": [{"interface": "ISP", "address": "192.0.2.1"}]}
        if path == "show/interface":
            return [{"id": "ISP", "address": "192.0.2.20", "defaultgw": True},
                    {"id": "Backup", "address": "192.0.2.30"}]
        raise AssertionError(path)

    payload = sample_router_diagnostics(reader=lambda path: "1", rci_fetcher=fetch, clock=lambda: 100)
    assert payload["internet"]["address"] == "192.0.2.20"


def test_snapshot_does_not_use_unrelated_interface_address():
    def fetch(path):
        if path == "show/internet/status":
            return {"gateway": [{"interface": "ISP", "address": "192.0.2.1"}]}
        return [{"id": "Backup", "address": "192.0.2.30", "defaultgw": True}]

    payload = sample_router_diagnostics(reader=lambda path: "1", rci_fetcher=fetch, clock=lambda: 100)
    assert payload["internet"]["address"] == ""


def test_conntrack_reads_count_and_limit_from_procfs():
    values = {
        "/proc/sys/net/netfilter/nf_conntrack_count": "2048\n",
        "/proc/sys/net/netfilter/nf_conntrack_max": "8192\n",
    }

    payload = sample_conntrack(reader=lambda path: values[path.as_posix()])

    assert payload == {
        "available": True,
        "count": 2048,
        "max": 8192,
        "available_entries": 6144,
        "percent": 25.0,
        "tone": "normal",
    }


def test_interfaces_compute_rates_and_prioritize_default_wan():
    first = [
        {"id": "Bridge0", "type": "Bridge", "state": "up", "link": "up", "rxbytes": 100, "txbytes": 200},
        {"id": "ISP", "type": "PPPoE", "state": "up", "connected": "yes", "defaultgw": True, "rxbytes": 1000, "txbytes": 2000},
    ]
    second = [dict(item) for item in first]
    second[1]["rxbytes"] = 2000
    second[1]["txbytes"] = 2500

    reset_router_diagnostic_sampler()
    normalize_interfaces(first, now=10)
    payload = normalize_interfaces(second, now=12)

    assert payload["items"][0]["name"] == "ISP"
    assert payload["items"][0]["kind"] == "wan"
    assert payload["items"][0]["receive_bits_per_second"] == 4000
    assert payload["items"][0]["send_bits_per_second"] == 2000


def test_interfaces_merge_per_interface_stats_and_do_not_invent_zero_metrics():
    payload = [
        {"id": "UsbQmi0", "type": "UsbQmi", "state": "up", "link": "up", "connected": "yes", "defaultgw": True},
        {"id": "WifiMaster0", "type": "WifiMaster", "state": "up", "link": "up"},
    ]

    normalized = normalize_interfaces(
        payload,
        now=10,
        interface_stats={
            "UsbQmi0": {"rxbytes": 1234, "txbytes": 456, "rxspeed": 7_500_000, "txspeed": 250_000, "rxdropped": 2},
        },
    )

    wan, wifi = normalized["items"]
    assert wan["receive_bits_per_second"] == 7_500_000
    assert wan["send_bits_per_second"] == 250_000
    assert wan["receive_dropped"] == 2
    assert wan["metrics_available"] is True
    assert wifi["receive_bits_per_second"] is None
    assert wifi["received_bytes"] is None
    assert wifi["metrics_available"] is False


def test_process_normalizer_keeps_bounded_top_cpu_and_memory_fields():
    payload = normalize_processes(
        {
            "process": [
                {"id": "DNS", "name": "ndnproxy", "pid": 12, "vm-size": 2048, "statistics": {"cpu": {"cur": 3}}},
                {"id": "HTTP", "name": "ndm", "pid": 2, "vm-size": 4096, "statistics": {"cpu": {"cur": 9}}},
            ]
        },
        sampled_at=42,
    )

    assert payload["items"][0]["name"] == "ndm"
    assert payload["items"][0]["cpu_percent"] == 9.0
    assert payload["items"][0]["memory_bytes"] == 4 * 1024 * 1024
    assert payload["items"][0]["memory_source"] == "virtual"


def test_process_normalizer_understands_real_keenetic_comm_and_kb_fields():
    payload = normalize_processes(
        {
            "process": [
                {
                    "comm": "ndm",
                    "pid": "415",
                    "vm-size": "87592 kB",
                    "vm-rss": "48156 kB",
                    "object": {"id": "KeeneticOS core"},
                    "statistics": {"cpu": {"cur": 2}},
                }
            ]
        },
        sampled_at=42,
    )

    assert payload["items"][0]["name"] == "ndm"
    assert payload["items"][0]["memory_bytes"] == 48156 * 1024
    assert payload["items"][0]["memory_source"] == "rss"
    assert payload["items"][0]["service"] == "KeeneticOS core"


def test_process_memory_distinguishes_zero_rss_unknown_source_and_missing_data():
    result = normalize_processes({"process": [
        {"name": "zero", "pid": 1, "rss": 0, "vm-size": 2048},
        {"name": "generic", "pid": 2, "memory": 2048},
        {"name": "missing", "pid": 3},
    ]}, sampled_at=42)
    by_name = {item["name"]: item for item in result["items"]}
    assert by_name["zero"]["memory_bytes"] == 0
    assert by_name["zero"]["memory_source"] == "rss"
    assert by_name["generic"]["memory_bytes"] == 2048 * 1024
    assert by_name["generic"]["memory_source"] == "unknown"
    assert by_name["missing"]["memory_bytes"] is None
    assert by_name["missing"]["memory_source"] == "unknown"


def test_process_normalizer_names_a_null_comm_after_its_service():
    # KeeneticOS 5.1.8 reports the nginx master as comm "null" (/proc/<pid>/comm says nginx)
    payload = normalize_processes(
        {"process": [{"comm": "null", "pid": "773", "vm-rss": "10356 kB", "object": {"id": "Nginx", "state": "RUNNING"}}]},
        sampled_at=42,
    )

    assert payload["items"][0]["name"] == "nginx"
    assert payload["items"][0]["service"] == "Nginx"


def test_client_normalizer_sorts_top_traffic_and_keeps_negative_rssi():
    payload = normalize_clients(
        {
            "clients": [
                {"hostname": "tablet", "mac": "AA:02", "ip": "192.0.2.2", "rssi": -61, "rxbytes": 500, "txbytes": 100, "rxrate": 24000},
                {"hostname": "laptop", "mac": "AA:01", "ip": "192.0.2.1", "rssi": -48, "rxbytes": 900, "txbytes": 300, "interface": "WifiMaster0"},
            ]
        },
        sampled_at=42,
    )

    assert payload["top"][0]["name"] == "laptop"
    assert payload["top"][0]["traffic_bytes"] == 1200
    assert payload["top"][0]["rssi"] == -48
    assert payload["wifi"][0]["interface"] == "WifiMaster0"


def test_client_normalizer_reads_real_hotspot_mws_shape():
    payload = normalize_clients(
        {
            "host": [
                {
                    "hostname": "phone",
                    "mac": "AA:01",
                    "ip": "192.0.2.10",
                    "active": True,
                    "interface": {"id": "Bridge0", "name": "Home"},
                    "mws": {"ap": "WifiMaster1/AccessPoint0", "rssi": -54, "txrate": 433, "rxrate": 96},
                    "rxbytes": 900,
                    "txbytes": 300,
                }
            ]
        },
        sampled_at=42,
    )

    item = payload["items"][0]
    assert item["interface"] == "WifiMaster1/AccessPoint0"
    assert item["rssi"] == -54
    assert item["rx_rate"] == 433_000_000
    assert item["tx_rate"] == 96_000_000
    assert item["online"] is True
    assert payload["wifi"][0]["name"] == "phone"


def test_client_normalizer_maps_keenetic_mws_txrate_to_client_receive():
    payload = normalize_clients(
        {
            "host": [{
                "hostname": "tv",
                "mac": "AA:01",
                "ip": "192.0.2.10",
                "mws": {"ap": "WifiMaster0/AccessPoint0", "txrate": 270},
            }]
        },
        sampled_at=42,
    )

    item = payload["items"][0]
    assert item["rx_rate"] == 270_000_000
    assert item["tx_rate"] is None


def test_client_normalizer_reads_flat_keenetic_518_hotspot_rows():
    # KeeneticOS 5.1.8 (NC-1812, KN-1811): Wi-Fi fields sit flat in the host
    # row next to ``ap``; wired hosts carry their switch port and its speed.
    payload = normalize_clients(
        {
            "host": [
                {
                    "hostname": "phone",
                    "mac": "AA:01",
                    "ip": "192.0.2.10",
                    "active": True,
                    "link": "up",
                    "interface": {"id": "Bridge1", "name": "Guest"},
                    "ssid": "Guest",
                    "ap": "WifiMaster1/AccessPoint1",
                    "txrate": 867,
                    "rssi": -63,
                    "rxbytes": 900,
                    "txbytes": 300,
                },
                {
                    "hostname": "nas",
                    "mac": "AA:02",
                    "ip": "192.0.2.11",
                    "active": True,
                    "link": "up",
                    "interface": {"id": "Bridge0", "name": "Home"},
                    "auto-negotiation": True,
                    "speed": 100,
                    "duplex": True,
                    "port": "4",
                    "rxbytes": 100,
                    "txbytes": 50,
                },
            ]
        },
        sampled_at=42,
    )

    phone, nas = payload["items"]
    assert phone["interface"] == "WifiMaster1/AccessPoint1"
    assert phone["rx_rate"] == 867_000_000
    assert phone["tx_rate"] is None
    assert phone["port"] == ""
    assert phone["port_speed"] is None
    assert nas["interface"] == "Bridge0"
    assert nas["rx_rate"] is None
    assert nas["port"] == "4"
    assert nas["port_speed"] == 100_000_000
    assert [item["name"] for item in payload["wifi"]] == ["phone"]


def test_client_normalizer_prefers_compact_hostname_over_registration_name():
    payload = normalize_clients(
        {
            "host": [
                {
                    "hostname": "MiTV",
                    "name": "MiTV - Home network - 2025-10-21 05:00",
                    "mac": "AA:01",
                    "ip": "192.0.2.10",
                }
            ]
        },
        sampled_at=42,
    )

    assert payload["items"][0]["name"] == "MiTV"


def test_client_normalizer_does_not_treat_nested_interface_address_as_client():
    payload = normalize_clients(
        {
            "host": [
                {
                    "hostname": "phone",
                    "mac": "AA:01",
                    "ip": "192.0.2.10",
                    "interface": {"id": "Bridge0", "name": "Home", "address": "192.0.2.1"},
                }
            ]
        },
        sampled_at=42,
    )

    assert payload["count"] == 1
    assert payload["items"][0]["name"] == "phone"


def test_client_and_lte_samplers_use_current_keenetic_branches():
    requested = []

    def fetch(path):
        requested.append(path)
        if path == "show/ip/hotspot":
            return {"host": [{"hostname": "phone", "mac": "AA:01", "active": True}]}
        if path == "show/interface":
            return {
                "UsbQmi0": {"id": "UsbQmi0", "type": "UsbQmi", "mobile": "4G+", "operator": "Test", "rsrp": -101, "band": "3", "defaultgw": True},
                "UsbQmi1": {"id": "UsbQmi1", "type": "UsbQmi", "mobile": "4G", "operator": "Backup", "rsrp": -87, "band": "7", "defaultgw": False},
            }
        raise AssertionError(path)

    clients = sample_router_clients(rci_fetcher=fetch, clock=lambda: 42)
    lte = sample_router_lte(rci_fetcher=fetch, clock=lambda: 42)

    assert clients["available"] is True
    assert clients["source"] == "show/ip/hotspot"
    assert lte["available"] is True
    assert lte["count"] == 2
    assert [item["id"] for item in lte["items"]] == ["UsbQmi0", "UsbQmi1"]
    assert lte["technology"] == "4G+"
    assert requested == ["show/ip/hotspot", "show/interface"]


def test_lte_sampler_marks_successful_empty_inventory_distinct_from_rci_failure():
    def fetch(path):
        if path == "show/interface":
            return {}
        raise RciUnavailable("unavailable")

    result = sample_router_lte(rci_fetcher=fetch, clock=lambda: 42)

    assert result["available"] is False
    assert result["rci_available"] is True
    assert result["items"] == []


def test_lte_inventory_keeps_exact_modem_ids_and_identity_fields_for_control_plane():
    payload = normalize_lte(
        {
            "UsbQmi0": {"id": "UsbQmi0", "type": "UsbQmi", "description": "BEELINE", "imei": "111111111111111", "operator": "Beeline", "rsrp": -111},
            "UsbQmi1": {"id": "UsbQmi1", "type": "UsbQmi", "description": "T2_STATIC", "imei": "222222222222222", "operator": "Tele2", "rsrp": -73},
        },
        sampled_at=42,
    )

    assert [item["id"] for item in payload["items"]] == ["UsbQmi0", "UsbQmi1"]
    assert payload["items"][1]["name"] == "T2_STATIC"
    assert payload["items"][1]["imei"] == "222222222222222"


def test_optional_metrics_normalizers_keep_signal_values():
    capabilities = normalize_capabilities({"model": "Hero", "version": "4.2", "components": ["WifiMaster0", "lte"]}, sampled_at=42)
    lte = normalize_lte({"modem": {"operator": "Test", "rsrp": -97, "rsrq": -11, "cinr": 18, "band": "B3"}}, sampled_at=42)

    assert capabilities["wifi"] is True
    assert capabilities["lte"] is True
    assert capabilities["model"] == "Hero"
    assert lte["rsrp"] == -97
    assert lte["rsrq"] == -11
    assert lte["band"] == "B3"


def test_lte_normalizer_keeps_rich_modem_details_and_ignores_nested_carriers():
    payload = normalize_lte(
        {
            "UsbQmi0": {
                "id": "UsbQmi0",
                "type": "UsbQmi",
                "description": "MAIN",
                "operator": "Test",
                "mobile": "4G+",
                "connected": "yes",
                "defaultgw": True,
                "address": "192.0.2.2",
                "mask": "255.255.255.252",
                "rssi": "-70",
                "rsrp": "-101",
                "rsrq": "-11",
                "cinr": "18",
                "band": "3",
                "bandwidth": "20",
                "imei": "123456789012345",
                "sim": "READY",
                "ati": {"manufacturer": "Acme", "model": "Fast Modem"},
                "carrier": {
                    "1": {"active": True, "mobile": "4G", "band": "3", "bandwidth": "20"},
                    "2": {"active": False, "mobile": "4G", "band": "7", "bandwidth": "10"},
                },
            }
        },
        sampled_at=42,
    )

    assert payload["count"] == 1
    modem = payload["items"][0]
    assert modem["name"] == "MAIN"
    assert modem["model"] == "Fast Modem"
    assert modem["connected"] is True
    assert modem["address"] == "192.0.2.2"
    assert modem["rssi"] == -70
    assert modem["imei"] == "123456789012345"
    assert modem["carriers"] == [{
        "technology": "4G",
        "band": "3",
        "bandwidth": 20.0,
        "earfcn": None,
        "phy_cell_id": "",
        "downlink_frequency": None,
        "uplink_frequency": None,
    }]


def test_capabilities_read_nested_keenetic_comma_separated_components():
    payload = normalize_capabilities(
        {"ndw": {"features": "wifi6,dual_image", "components": "usbqmi,wireguard"}},
        sampled_at=42,
    )

    assert "wifi6" in payload["features"]
    assert "usbqmi" in payload["components"]
    assert payload["wifi"] is True
    assert payload["lte"] is True


def test_channel_check_calculates_loss_latency_jitter_and_trace(monkeypatch):
    calls = []
    monkeypatch.setattr("services.router_diagnostics.Path.is_file", lambda path: False)

    def runner(command, **_kwargs):
        calls.append((command, _kwargs))
        if command[0] == "ping":
            return SimpleNamespace(stdout="64 bytes from 1.1.1.1: time=10.0 ms\n64 bytes from 1.1.1.1: time=14.0 ms\n0% packet loss", stderr="")
        return SimpleNamespace(stdout="1  gateway  1 ms\n2  target  12 ms", stderr="")

    payload = channel_check("1.1.1.1", include_trace=True, runner=runner, clock=lambda: 77)

    assert [command[0] for command, _kwargs in calls] == ["ping", "traceroute"]
    trace_command, trace_kwargs = calls[1]
    assert trace_command == ["traceroute", "-n", "-m", "8", "-q", "1", "-w", "1", "1.1.1.1"]
    assert trace_kwargs["timeout"] == 12
    assert payload["received"] == 2
    assert payload["latency_ms"] == 12.0
    assert payload["jitter_ms"] == 2.0
    assert payload["loss_percent"] == 0.0
    assert "gateway" in payload["trace"]
    assert payload["trace_state"] == "complete"
    assert payload["trace_summary"] == "Маршрут построен"
    assert payload["trace_responded"] == 2
    assert payload["trace_hops"] == [
        {"number": 1, "responded": True, "address": "", "latency_ms": 1.0},
        {"number": 2, "responded": True, "address": "", "latency_ms": 12.0},
    ]


def test_channel_check_prefers_keenetic_tcp_traceroute(monkeypatch):
    calls = []
    monkeypatch.setattr("services.router_diagnostics.Path.is_file", lambda path: path.as_posix() == "/usr/sbin/traceroute")

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        if command[0] == "ping":
            return SimpleNamespace(stdout="64 bytes from 1.1.1.1: time=20.0 ms\n0% packet loss", stderr="")
        return SimpleNamespace(stdout="traceroute to yandex.ru (5.255.255.77), 8 hops maximum, 52 byte packets.\n 1  yandex.ru (5.255.255.77)  56.077 ms  56.286 ms  56.859 ms", stderr="")

    payload = channel_check("yandex.ru", include_trace=True, runner=runner, clock=lambda: 77)

    command, kwargs = calls[1]
    assert command == ["/usr/sbin/traceroute", "-c", "3", "-w", "1", "-s", "52", "-t", "8", "-T", "tcp", "yandex.ru"]
    assert kwargs["timeout"] == 15
    assert payload["trace_command"] == "keenetic-tcp"
    assert payload["trace_state"] == "complete"
    assert payload["trace_hops"][0]["address"] == "5.255.255.77"


def test_channel_check_explains_filtered_traceroute_for_non_technical_users():
    def runner(command, **_kwargs):
        if command[0] == "ping":
            return SimpleNamespace(stdout="64 bytes from 1.1.1.1: time=20.0 ms\n0% packet loss", stderr="")
        return SimpleNamespace(stdout="traceroute to 1.1.1.1, 3 hops max\n 1  *\n 2  *\n 3  *\n", stderr="")

    payload = channel_check("1.1.1.1", include_trace=True, runner=runner, clock=lambda: 77)

    assert payload["trace_state"] == "filtered"
    assert payload["trace_summary"] == "Маршрут скрыт сетью"
    assert payload["trace_responded"] == 0
    assert payload["trace_total_hops"] == 3
    assert "Ping до адреса прошёл" in payload["trace_note"]


def test_channel_check_parses_busybox_packet_loss_wording():
    def runner(_command, **_kwargs):
        return SimpleNamespace(stdout="4 packets transmitted, 0 packets received, 100% packet loss", stderr="")

    payload = channel_check("1.1.1.1", runner=runner, clock=lambda: 77)

    assert payload["loss_percent"] == 100.0
    assert payload["state"] == "bad"


def test_light_snapshot_never_requests_processes():
    requested = []
    proc = {
        "/proc/sys/net/netfilter/nf_conntrack_count": "1",
        "/proc/sys/net/netfilter/nf_conntrack_max": "10",
    }

    def fetch(path):
        requested.append(path)
        if path == "show/internet/status":
            return {"internet": True, "gateway-accessible": True, "dns-accessible": True}
        if path == "show/interface":
            return [{"id": "ISP", "defaultgw": True, "state": "up", "link": "up"}]
        return {"rxbytes": 100, "txbytes": 200, "rxspeed": 10, "txspeed": 20}

    payload = sample_router_diagnostics(
        reader=lambda path: proc[path.as_posix()],
        rci_fetcher=fetch,
        clock=lambda: 100,
    )

    assert requested == ["show/internet/status", "show/interface", "show/interface/stat?name=ISP"]
    assert payload["interfaces"]["items"][0]["receive_bits_per_second"] == 10
    assert payload["conntrack"]["percent"] == 10.0


def test_light_snapshot_skips_duplicate_wifi_master_stats():
    requested = []
    proc = {
        "/proc/sys/net/netfilter/nf_conntrack_count": "1",
        "/proc/sys/net/netfilter/nf_conntrack_max": "10",
    }

    def fetch(path):
        requested.append(path)
        if path == "show/internet/status":
            return {"internet": True}
        if path == "show/interface":
            return {
                "WifiMaster0": {"id": "WifiMaster0", "type": "WifiMaster", "state": "up", "link": "up"},
                "WifiMaster0/AccessPoint0": {"id": "WifiMaster0/AccessPoint0", "type": "AccessPoint", "state": "up", "link": "up"},
            }
        return {"rxbytes": 1, "txbytes": 2, "rxspeed": 3, "txspeed": 4}

    sample_router_diagnostics(reader=lambda path: proc[path.as_posix()], rci_fetcher=fetch, clock=lambda: 100)

    assert requested == [
        "show/internet/status",
        "show/interface",
        "show/interface/stat?name=WifiMaster0%2FAccessPoint0",
    ]


def test_rci_fetcher_uses_tokenized_request_and_decodes_json():
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return json.dumps({"internet": True}).encode()

    captured = {}

    def opener(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        return Response()

    assert fetch_rci_json("show/internet/status", opener=opener) == {"internet": True}
    assert captured["url"].endswith("/rci/show/internet/status")
    assert captured["timeout"] == 2.0


def test_memory_not_overridden_by_firmware_when_procfs_present():
    from services.router_diagnostics import apply_router_resource_telemetry

    firmware = {
        "available": True,
        "state": "available",
        "cpu": {"percent": 3.0},
        "memory": {"percent": 44.9, "used_bytes": 460, "total_bytes": 1024},
    }
    procfs = {"cpu": {"percent": 56.0}, "memory": {"percent": 46.6, "total_bytes": 991, "programs_bytes": 462}}

    apply_router_resource_telemetry(procfs, system_reader=lambda: firmware)

    assert procfs["memory"] == {"percent": 46.6, "total_bytes": 991, "programs_bytes": 462}
    assert procfs["cpu"]["percent"] == 3.0  # the processor figure still comes from the firmware
    assert procfs["resource_telemetry"]["comparison"]["keenetic_rci"]["memory_percent"] == 44.9
    assert procfs["resource_telemetry"]["comparison"]["linux_procfs"]["memory_percent"] == 46.6


def test_memory_falls_back_to_firmware_without_procfs_data():
    from services.router_diagnostics import apply_router_resource_telemetry

    firmware = {"available": True, "state": "available", "cpu": {}, "memory": {"percent": 44.9, "total_bytes": 1024}}
    for broken in ({}, {"total_bytes": 0, "percent": 0.0}):
        payload = {"cpu": {"percent": 1.0}, "memory": dict(broken)}
        apply_router_resource_telemetry(payload, system_reader=lambda: firmware)
        assert payload["memory"] == {"percent": 44.9, "total_bytes": 1024}
