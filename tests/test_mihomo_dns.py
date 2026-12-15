from __future__ import annotations

import json
import stat
from pathlib import Path

from scripts.panel_template_source import compose_panel_template

import pytest
from flask import Flask

from services.cores import CoreRuntime
from services import mihomo_dns as dns


BASE = """log-level: silent
allow-lan: true
redir-port: 5000
tproxy-port: 5001
profile: { store-selected: true, store-fake-ip: true }

proxy-groups:
  - name: Заблок. сервисы
    type: select
    include-all: true

rules:
  - MATCH,DIRECT
"""

XKEEN_MANGLE_OK = """-P PREROUTING ACCEPT
-N xkeen
-A PREROUTING -p udp -m connmark --mark 0xffffaaa -j xkeen
-A xkeen -p udp -m comment --comment xkeen_rule -j TPROXY --on-ip 127.0.0.1 --on-port 5001 --tproxy-mark 0x111
"""

XKEEN_NAT_OK = """-P PREROUTING ACCEPT
-N xkeen
-A PREROUTING -p tcp -m connmark --mark 0xffffaaa -j xkeen
-A xkeen -p tcp -m comment --comment xkeen_rule -j REDIRECT --to-ports 5000
"""

XKEEN_INIT_LEGACY = """#!/bin/sh
name_app="XKeen"
name_chain="xkeen"
ipv4_exclude="255.255.255.255/32 10.0.0.0/8 198.18.0.0/15 224.0.0.0/4"
proxy_dns="off"
"""


def _fake_ip_firewall(monkeypatch, *, mangle=XKEEN_MANGLE_OK, nat=XKEEN_NAT_OK):
    monkeypatch.setattr(
        dns,
        "_iptables_table_rules",
        lambda table: ((mangle if table == "mangle" else nat), ""),
    )


def _live_fake_ip_firewall(monkeypatch, init_script: Path):
    def read_rules(table):
        mangle = XKEEN_MANGLE_OK
        if dns.LEGACY_FAKE_IP_EXCLUSION in init_script.read_text(encoding="utf-8"):
            mangle = mangle.replace(
                "-A xkeen -p udp",
                "-A xkeen -d 198.18.0.0/15 -m comment --comment xkeen_rule -j RETURN\n-A xkeen -p udp",
            )
        return (mangle if table == "mangle" else XKEEN_NAT_OK), ""

    monkeypatch.setattr(dns, "_iptables_table_rules", read_rules)
    monkeypatch.setattr(dns, "resolve_xkeen_init_script", lambda: str(init_script))


def test_enabling_override_also_disables_keenetic_internet_filter(monkeypatch):
    calls = []
    monkeypatch.setattr(dns, "_ndmc", lambda command, **_kwargs: calls.append(command) or "")

    dns._set_dns_override(True)

    assert calls == [
        "opkg dns-override",
        "dns-proxy no filter engine",
        "system configuration save",
    ]


def test_disabling_override_does_not_change_internet_filter(monkeypatch):
    calls = []
    monkeypatch.setattr(dns, "_ndmc", lambda command, **_kwargs: calls.append(command) or "")

    dns._set_dns_override(False)

    assert calls == ["no opkg dns-override", "system configuration save"]


def test_filter_reconcile_repairs_runtime_without_saving(monkeypatch):
    calls = []
    monkeypatch.setattr(dns, "_ndmc", lambda command, **_kwargs: calls.append(command) or "")

    result = dns.reconcile_keenetic_dns_filter()

    assert result == {"ok": True, "filter_engine": "disabled"}
    assert calls == ["dns-proxy no filter engine"]


_NO_FILTER_COMMAND = "Command::Base error[7405600]: no such command: filter."


def _refuse_filter_command(calls):
    def run(command, **_kwargs):
        calls.append(command)
        if command == "dns-proxy no filter engine":
            raise dns.MihomoDnsError(
                "Keenetic отклонил настройку DNS.", code="ndmc_failed", details=_NO_FILTER_COMMAND
            )
        return ""

    return run


def test_filter_reconcile_accepts_firmware_without_internet_filter(monkeypatch):
    """Без компонента интернет-фильтра выключать нечего: сторож не должен
    повторять отвергнутую команду на каждом тике и сорить в журнал роутера."""
    calls = []
    monkeypatch.setattr(dns, "_ndmc", _refuse_filter_command(calls))

    first = dns.reconcile_keenetic_dns_filter()
    second = dns.reconcile_keenetic_dns_filter()

    assert first == {"ok": True, "filter_engine": "absent"}
    assert second == {"ok": True, "filter_engine": "recent"}
    assert calls == ["dns-proxy no filter engine"]


def test_firmware_without_internet_filter_is_not_asked_again(monkeypatch):
    """ndm пишет «no such command: filter» в журнал при каждом вопросе, как бы
    панель ни поняла ответ, — поэтому после первого отказа команду больше не
    шлём: ни по истечении интервала сторожа, ни при включении dns-override."""
    calls = []
    monkeypatch.setattr(dns, "_ndmc", _refuse_filter_command(calls))

    assert dns.reconcile_keenetic_dns_filter()["filter_engine"] == "absent"
    for _ in range(3):
        dns._FILTER_RECONCILE_STATE["at"] -= dns.FILTER_RECONCILE_INTERVAL + 1
        assert dns.reconcile_keenetic_dns_filter()["filter_engine"] == "absent"
    dns._set_dns_override(True)

    assert calls.count("dns-proxy no filter engine") == 1


_REAL_FINGERPRINT = dns._firmware_fingerprint


def test_absent_filter_is_not_asked_after_a_panel_restart(monkeypatch):
    """Даже одна строка при запуске панели лишняя: вердикт хранится на диске
    вместе с отпечатком прошивки, и перезапуск панели его не теряет."""
    calls = []
    monkeypatch.setattr(dns, "_ndmc", _refuse_filter_command(calls))

    assert dns.reconcile_keenetic_dns_filter()["filter_engine"] == "absent"
    dns._FILTER_RECONCILE_STATE.clear()  # перезапуск панели
    assert dns.reconcile_keenetic_dns_filter()["filter_engine"] == "absent"
    dns._FILTER_RECONCILE_STATE.clear()
    dns._set_dns_override(True)

    assert calls.count("dns-proxy no filter engine") == 1


def test_changed_firmware_is_asked_again(monkeypatch):
    calls = []
    monkeypatch.setattr(dns, "_ndmc", _refuse_filter_command(calls))
    dns.reconcile_keenetic_dns_filter()

    dns._FILTER_RECONCILE_STATE.clear()
    monkeypatch.setattr(dns, "_firmware_fingerprint", lambda: "fw-2")
    dns.reconcile_keenetic_dns_filter()

    assert calls.count("dns-proxy no filter engine") == 2


def test_without_rci_the_verdict_is_not_stored(monkeypatch):
    calls = []
    monkeypatch.setattr(dns, "_ndmc", _refuse_filter_command(calls))
    monkeypatch.setattr(dns, "_firmware_fingerprint", lambda: "")

    dns.reconcile_keenetic_dns_filter()

    assert not Path(dns._FILTER_ABSENT_FILE).exists()


def test_firmware_with_the_filter_keeps_the_scheduled_command(monkeypatch):
    """Прошивка с фильтром отвечает на команду штатно: вердикта нет, команда
    уходит по расписанию, как раньше."""
    calls = []
    monkeypatch.setattr(dns, "_ndmc", lambda command, **_k: calls.append(command) or "")

    assert dns.reconcile_keenetic_dns_filter()["filter_engine"] == "disabled"
    assert not Path(dns._FILTER_ABSENT_FILE).exists()


def test_fingerprint_reads_release_and_components(monkeypatch):
    payloads = iter([
        {"release": "4.3.6", "ndw": {"components": "wireguard,base"}},
        {"release": "4.3.6", "ndw": {"components": "base,wireguard"}},
        {"release": "4.3.6", "ndw": {"components": "base,wireguard,skydns"}},
        {"release": "4.3.7", "ndw": {"components": "base,wireguard"}},
    ])
    monkeypatch.setattr(dns, "fetch_rci_json", lambda _path: next(payloads))

    first, same, more, newer = (_REAL_FINGERPRINT() for _ in range(4))

    assert first and first == same
    assert more != first and newer != first


def test_fingerprint_is_empty_without_rci(monkeypatch):

    def refuse(_path):
        raise OSError("no rci")

    monkeypatch.setattr(dns, "fetch_rci_json", refuse)
    assert _REAL_FINGERPRINT() == ""


def test_enabling_override_saves_on_firmware_without_internet_filter(monkeypatch):
    calls = []
    monkeypatch.setattr(dns, "_ndmc", _refuse_filter_command(calls))

    dns._set_dns_override(True)

    assert calls == [
        "opkg dns-override",
        "dns-proxy no filter engine",
        "system configuration save",
    ]


def test_filter_reconcile_still_reports_other_firmware_errors(monkeypatch):
    def refuse(command, **_kwargs):
        raise dns.MihomoDnsError("Keenetic отклонил настройку DNS.", code="ndmc_failed", details="% Error: busy")

    monkeypatch.setattr(dns, "_ndmc", refuse)

    with pytest.raises(dns.MihomoDnsError):
        dns.reconcile_keenetic_dns_filter()
    assert "at" not in dns._FILTER_RECONCILE_STATE


def test_running_config_reports_transit_and_provider_dns_policy():
    running = """interface GigabitEthernet1
    rename ISP
    ip address dhcp
    ip dhcp client dns-routes
!
interface UsbQmi0
    security-level public
    ip no name-servers
    ipv6 no name-servers
!
dns-proxy
    intercept enable
!
"""

    result = dns._dns_policy_from_running_config(running)

    assert result["transit_intercept"] is True
    assert result["provider_ignored"] is False
    assert result["provider_interfaces"] == [
        {
            "name": "GigabitEthernet1",
            "ignored": False,
            "ipv4_ignored": False,
            "ipv6_ignored": False,
        },
        {
            "name": "UsbQmi0",
            "ignored": True,
            "ipv4_ignored": True,
            "ipv6_ignored": True,
        },
    ]


def test_running_config_includes_wireless_isp_but_not_guest_or_lan_interfaces():
    running = """interface WifiMaster0/AccessPoint1
    security-level public
    ip dhcp client dns-routes
!
interface WifiMaster0/WifiStation0
    security-level public
    ip dhcp client dns-routes
    ip no name-servers
    ipv6 no name-servers
!
interface Bridge0
    security-level private
    ip address 192.168.1.1 255.255.255.0
    ip dhcp client dns-routes
!
"""

    result = dns._dns_policy_from_running_config(running)

    assert result["provider_interfaces"] == [{
        "name": "WifiMaster0/WifiStation0",
        "ignored": True,
        "ipv4_ignored": True,
        "ipv6_ignored": True,
    }]
    assert result["provider_ignored"] is True


def test_running_config_ignores_disconnected_wireless_isp_profiles():
    running = """interface GigabitEthernet1
    security-level public
    ip no name-servers
    ipv6 no name-servers
!
interface WifiMaster0/WifiStation0
    security-level public
    ip dhcp client dns-routes
    down
!
interface WifiMaster1/WifiStation0
    security-level public
    ip dhcp client dns-routes
    down
!
"""

    result = dns._dns_policy_from_running_config(running)

    assert result["provider_interfaces"] == [{
        "name": "GigabitEthernet1",
        "ignored": True,
        "ipv4_ignored": True,
        "ipv6_ignored": True,
    }]
    assert result["provider_ignored"] is True


def test_running_config_without_wan_interfaces_reports_unknown_provider_policy():
    result = dns._dns_policy_from_running_config("dns-proxy\n    intercept enable\n!\n")

    assert result["transit_intercept"] is True
    assert result["provider_interfaces"] == []
    assert result["provider_ignored"] is None


def test_configure_keenetic_dns_disables_transit_and_each_wan(monkeypatch):
    calls = []
    monkeypatch.setattr(dns, "_ndmc", lambda command, **_kwargs: calls.append(command) or "")

    dns._configure_keenetic_dns_for_mihomo({
        "provider_interfaces": [
            {"name": "GigabitEthernet1", "ignored": False},
            {"name": "UsbQmi0", "ignored": True},
        ]
    })

    assert calls == [
        "dns-proxy no intercept enable",
        "interface GigabitEthernet1 ip no name-servers",
        "interface GigabitEthernet1 ipv6 no name-servers",
        "interface UsbQmi0 ip no name-servers",
        "interface UsbQmi0 ipv6 no name-servers",
        "system configuration save",
    ]


def test_restore_keenetic_dns_policy_replays_previous_values(monkeypatch):
    calls = []
    monkeypatch.setattr(dns, "_ndmc", lambda command, **_kwargs: calls.append(command) or "")

    dns._restore_keenetic_dns_policy({
        "transit_intercept": True,
        "provider_interfaces": [
            {"name": "GigabitEthernet1", "ignored": False},
            {"name": "UsbQmi0", "ignored": True},
        ],
    })

    assert calls == [
        "dns-proxy intercept enable",
        "interface GigabitEthernet1 ip name-servers",
        "interface GigabitEthernet1 ipv6 name-servers",
        "interface UsbQmi0 ip no name-servers",
        "interface UsbQmi0 ipv6 no name-servers",
        "system configuration save",
    ]


def test_iptables_dump_uses_wait_syntax_supported_by_keenetic(monkeypatch):
    calls = []

    class Proc:
        returncode = 0
        stdout = XKEEN_MANGLE_OK
        stderr = ""

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return Proc()

    monkeypatch.setattr(dns.subprocess, "run", run)

    rules, error = dns._iptables_table_rules("mangle")

    assert error == ""
    assert rules == XKEEN_MANGLE_OK
    assert calls == [
        (
            ["/opt/sbin/iptables", "-w", "-t", "mangle", "-S"],
            {"capture_output": True, "text": True, "timeout": 4},
        )
    ]


def test_mihomo_capture_uses_lan_bridges_only(monkeypatch):
    class Proc:
        returncode = 0
        stdout = """9: ezcfg0    inet 78.47.125.180/32 scope global ezcfg0
35: qmi_br1   inet 26.161.20.24/28 scope global qmi_br1
36: br0       inet 192.168.1.1/24 scope global br0
37: br1       inet 192.168.10.1/24 scope global br1
"""
        stderr = ""

    monkeypatch.setattr(dns.subprocess, "run", lambda *args, **kwargs: Proc())

    assert dns._router_lan_addresses() == ["192.168.1.1", "192.168.10.1"]


def test_mihomo_capture_rule_matches_router_dns_on_each_lan_bridge():
    rules = dns._mihomo_dns_capture_rules(["192.168.1.1", "192.168.10.1"])

    assert len(rules) == 4
    assert rules[0] == [
        "-d", "192.168.1.1/32", "-i", "br+", "-p", "udp", "-m", "udp",
        "--dport", "53", "-j", "REDIRECT", "--to-ports", "53",
    ]
    assert rules[-1][0:4] == ["-d", "192.168.10.1/32", "-i", "br+"]
    assert rules[-1][-2:] == ["--to-ports", "53"]


def test_mihomo_capture_removal_is_noop_without_keenetic(monkeypatch):
    monkeypatch.setattr(
        dns,
        "_iptables_nat",
        lambda _args: (1, "", "iptables: permission denied"),
    )
    monkeypatch.setattr(dns, "_resolve_ndmc", lambda: "")

    assert dns._remove_mihomo_dns_capture() is False


def test_build_enabled_config_is_additive_routed_and_router_safe():
    content, group = dns.build_enabled_config(BASE)

    assert group == "Заблок. сервисы"
    assert "allow-lan: true" in content
    assert "redir-port: 5000" in content
    assert "tproxy-port: 5001" in content
    assert content.count("dns:") == 1
    assert "listen: 0.0.0.0:53" in content
    assert "enhanced-mode: redir-host" in content
    assert "prefer-h3: false" in content
    assert "store-fake-ip" not in content
    assert "profile: { store-selected: true }" in content
    assert "https://8.8.8.8/dns-query#Заблок. сервисы&name-cert-verify=dns.google" in content
    assert "https://1.1.1.1/dns-query#Заблок. сервисы&name-cert-verify=cloudflare-dns.com" in content
    # The managed block is kept with the top-level runtime settings rather
    # than appended after providers/groups/rules.
    assert content.index("profile:") < content.index(dns.MANAGED_BEGIN) < content.index("proxy-groups:")


def test_build_enabled_config_adds_geosite_ru_filters_for_fake_ip_geodata():
    content, _ = dns.build_enabled_config(BASE, mode="fake-ip", geodata=True)

    lines = content.splitlines()
    start = lines.index("  fake-ip-filter:")
    assert lines[start + 1] == "    - 'geosite:private'"
    assert lines[start + 2] == "    - 'geosite:category-ru'"
    assert lines[start + 3] == "    - 'rule-set:github@domain'  # GitHub и GitHub Releases"
    assert lines[start + 4] == "    - '+.tsarea.tv'  # TorrServer"
    assert "*.lan" not in content
    assert "*.local" not in content
    assert "github@domain" in content


def test_build_enabled_config_adds_domain_rule_providers_without_geodata():
    content, _ = dns.build_enabled_config(
        BASE,
        mode="fake-ip",
        fake_ip={"range": "198.18.0.1/16", "filter_mode": "blacklist"},
        geodata=False,
        rule_providers=["category-ru", "private"],
    )

    assert "geodata-mode: true" not in content
    assert "rule-providers:" in content
    assert "category_ru@domain" in content
    assert "geosite_private@domain" in content
    assert "rule-set:category_ru@domain" in content
    assert "rule-set:geosite_private@domain" in content
    assert "rule-set:github@domain" in content
    assert "geosite:private" not in content


def test_fake_ip_filters_follow_legacy_rule_provider_aliases():
    source = BASE + """
rule-providers:
  category-ru@domain:
    type: http
    behavior: domain
    format: mrs
    url: https://example.invalid/category-ru.mrs
  geosite-private@domain:
    type: http
    behavior: domain
    format: mrs
    url: https://example.invalid/private.mrs
"""

    content, _ = dns.build_enabled_config(
        source,
        mode="fake-ip",
        fake_ip={
            "range": "198.18.0.1/16",
            "filter_mode": "blacklist",
            "filters": [
                "rule-set:category_ru@domain",
                "rule-set:geosite_private@domain",
            ],
        },
    )

    assert "    - 'rule-set:category-ru@domain'" in content
    assert "    - 'rule-set:geosite-private@domain'" in content
    assert "    - 'rule-set:category_ru@domain'" not in content


def test_build_enabled_config_can_add_a_dns_route_selector():
    content, group = dns.build_enabled_config(BASE, dns_selector=True)

    assert group == "Заблок. сервисы"
    assert content.count("proxy-groups:") == 1
    assert "  - name: 'DNS Proxy'\n" in content
    assert "    type: select\n" in content
    assert "    icon: 'https://img.icons8.com/fluency/96/dns.png'\n" in content
    assert "    proxies:\n      - 'Заблок. сервисы'\n      - DIRECT\n" in content
    assert "https://8.8.8.8/dns-query#DNS Proxy&name-cert-verify=dns.google" in content


def test_dns_route_selector_never_overwrites_an_existing_group():
    source = BASE.replace("proxy-groups:\n", "proxy-groups:\n  - name: DNS Proxy\n    type: select\n    proxies: [DIRECT]\n")

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.build_enabled_config(source, group="Заблок. сервисы", dns_selector=True)

    assert captured.value.code == "dns_selector_conflict"
    assert "не будет её перезаписывать" in str(captured.value)


def test_dns_route_selector_is_opt_in():
    content, _ = dns.build_enabled_config(BASE)

    assert "name: 'DNS Proxy'" not in content
    assert "#DNS Proxy&" not in content


def test_an_existing_dns_proxy_group_can_be_selected_without_recreating_it():
    source = BASE.replace("proxy-groups:\n", "proxy-groups:\n  - name: DNS Proxy\n    type: select\n    proxies: [DIRECT]\n")

    content, group = dns.build_enabled_config(source, group="DNS Proxy")

    assert group == "DNS Proxy"
    assert content.count("name: DNS Proxy") == 1
    assert "#DNS Proxy&name-cert-verify=dns.google" in content


def test_build_enabled_config_adds_recommended_fake_ip_profile_by_default():
    content, _ = dns.build_enabled_config(BASE, mode="fake-ip")

    expected_filters = (
        "    - 'rule-set:category_ru@domain'  # Российские сайты\n"
        "    - 'rule-set:geosite_private@domain'  # Локальные устройства и приватные доменные зоны\n"
        "    - 'rule-set:category-ai@domain'  # Список доменов AI-сервисов\n"
        "    - 'rule-set:github@domain'  # GitHub и GitHub Releases\n"
        "    - '+.tsarea.tv'  # TorrServer\n"
    )
    assert expected_filters in content
    assert "category-ai-chat-!cn.mrs" in content
    assert "geosite/github.mrs" in content
    assert "    - 77.88.8.8\n    - 77.88.8.1" in content
    for nameserver in (
        "https://geohide.ru/dns-query",
        "quic://dns.comss.one",
        "https://dns.alidns.com/dns-query",
        "https://cloudflare-dns.com/dns-query#Заблок. сервисы&name-cert-verify=cloudflare-dns.com",
        "https://dns.google/dns-query#Заблок. сервисы&name-cert-verify=dns.google",
        "tls://8.8.8.8#Заблок. сервисы&name-cert-verify=dns.google",
        "tls://1.1.1.1#Заблок. сервисы&name-cert-verify=cloudflare-dns.com",
    ):
        assert nameserver in content
    assert "  nameserver-policy:\n" in content
    assert (
        "    'rule-set:category_ru@domain':\n"
        "      - 77.88.8.8\n"
        "      - 77.88.8.1\n"
        "    'rule-set:category-ai@domain':\n"
        "      - 'https://dns.comss.one/dns-query'\n"
    ) in content


def test_fake_ip_status_defaults_match_the_generated_resolver_profile():
    options = dns._normalize_dns_options(mode="fake-ip")

    assert options["tunnel"] == [item[0] for item in dns.DEFAULT_FAKE_IP_ROUTED_NAMESERVERS]
    assert options["tunnel"] != list(dns.DEFAULT_DNS_OPTIONS["tunnel"])


def test_mobile_bs_preset_adds_provider_policy_and_fake_ip_exception():
    content, _ = dns.build_enabled_config(BASE, mode="fake-ip", mobile_bs=True)

    assert "whitelist-yota:" in content
    assert "url: https://raw.githubusercontent.com/tobedeclared/mihomo/main/domains/whitelist.yaml" in content
    assert "format: yaml" in content
    assert "- 'rule-set:whitelist-yota'" in content
    assert "'rule-set:whitelist-yota':" in content
    assert "tls://77.88.8.88#DIRECT&name-cert-verify=safe.dot.dns.yandex.net" in content
    assert "tls://77.88.8.2#DIRECT&name-cert-verify=safe.dot.dns.yandex.net" in content
    assert "    - 'tls://8.8.8.8#Заблок. сервисы&name-cert-verify=dns.google'" in content
    assert "https://geohide.ru/dns-query" not in content


def test_mobile_bs_preset_rejects_fake_ip_whitelist_mode():
    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.build_enabled_config(
            BASE,
            mode="fake-ip",
            mobile_bs=True,
            fake_ip={"filter_mode": "whitelist", "filters": ["rule-set:whitelist-yota"]},
        )
    assert captured.value.code == "mobile_bs_filter_mode_invalid"


def test_fake_ip_route_rejects_legacy_xkeen_rfc2544_return(monkeypatch):
    legacy = XKEEN_MANGLE_OK.replace(
        "-A xkeen -p udp",
        "-A xkeen -d 198.18.0.0/15 -m comment --comment xkeen_rule -j RETURN\n-A xkeen -p udp",
    )
    _fake_ip_firewall(monkeypatch, mangle=legacy)

    route = dns._fake_ip_route_info(BASE, "198.18.0.1/16")

    assert route["available"] is False
    assert route["confidence"] == "blocked"
    assert route["firewall"] == {
        "table": "mangle",
        "chain": "xkeen",
        "protocol": "udp",
        "exclusion": "198.18.0.0/15",
    }
    assert "чистую установку актуальной версии" in route["message"]


def test_fake_ip_route_rejects_a_return_that_overlaps_part_of_the_range(monkeypatch):
    legacy = XKEEN_MANGLE_OK.replace(
        "-A xkeen -p udp",
        "-A xkeen -d 198.18.0.0/15 -m comment --comment xkeen_rule -j RETURN\n-A xkeen -p udp",
    )
    _fake_ip_firewall(monkeypatch, mangle=legacy)

    route = dns._fake_ip_route_info(BASE, "198.16.0.1/14")

    assert route["available"] is False
    assert route["confidence"] == "blocked"
    assert route["firewall"]["exclusion"] == "198.18.0.0/15"


def test_fake_ip_route_confirms_complete_hybrid_firewall_path(monkeypatch):
    _fake_ip_firewall(monkeypatch)

    route = dns._fake_ip_route_info(BASE, "198.18.0.1/16")

    assert route["available"] is True
    assert route["confidence"] == "confirmed"
    assert route["mode"] == "hybrid"
    assert "TCP → REDIRECT 5000" in route["message"]
    assert "UDP → TProxy 5001" in route["message"]


def test_fake_ip_route_does_not_accept_listener_without_firewall_path(monkeypatch):
    _fake_ip_firewall(monkeypatch, mangle="", nat="")

    route = dns._fake_ip_route_info(BASE, "198.18.0.1/16")

    assert route["available"] is False
    assert route["confidence"] == "unverified"
    assert route["missing_paths"] == ["UDP (mangle)", "TCP (nat)"]
    assert "TProxy-порт 5001 указан" in route["message"]


def test_fake_ip_route_reports_unreadable_firewall_without_claiming_success(monkeypatch):
    monkeypatch.setattr(dns, "_iptables_table_rules", lambda _table: ("", "iptables не найден"))

    route = dns._fake_ip_route_info(BASE, "198.18.0.1/16")

    assert route["available"] is False
    assert route["confidence"] == "unknown"
    assert route["firewall_error"] == "iptables не найден"


def test_legacy_xkeen_repair_plan_removes_only_exact_exclusion(tmp_path: Path):
    script = tmp_path / "S05xkeen"
    script.write_text(XKEEN_INIT_LEGACY, encoding="utf-8", newline="\n")
    script.chmod(0o751)
    original_mode = stat.S_IMODE(script.stat().st_mode)

    plan = dns._legacy_xkeen_repair_plan(str(script))

    patched = plan["patched"].decode("utf-8")
    assert dns.LEGACY_FAKE_IP_EXCLUSION not in patched
    assert 'ipv4_exclude="255.255.255.255/32 10.0.0.0/8 224.0.0.0/4"' in patched
    assert patched.replace(" 224.0.0.0/4", " 198.18.0.0/15 224.0.0.0/4") == XKEEN_INIT_LEGACY
    assert plan["mode"] == original_mode
    assert script.read_text(encoding="utf-8") == XKEEN_INIT_LEGACY


@pytest.mark.parametrize(
    "source",
    [
        XKEEN_INIT_LEGACY.replace('ipv4_exclude="', 'ipv4_exclude="$custom '),
        XKEEN_INIT_LEGACY + 'ipv4_exclude="198.18.0.0/15"\n',
        XKEEN_INIT_LEGACY.replace('name_chain="xkeen"\n', ""),
    ],
)
def test_legacy_xkeen_repair_refuses_unknown_script_format(tmp_path: Path, source: str):
    script = tmp_path / "S05xkeen"
    script.write_text(source, encoding="utf-8", newline="\n")
    before = script.read_bytes()

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns._legacy_xkeen_repair_plan(str(script))

    assert captured.value.code == "fake_ip_repair_script_unsupported"
    assert script.read_bytes() == before


def test_redir_host_keeps_the_existing_resolver_profile():
    content, _ = dns.build_enabled_config(BASE, mode="redir-host")

    assert "    - 77.88.8.8\n    - 1.1.1.1" in content
    assert "https://8.8.8.8/dns-query#Заблок. сервисы&name-cert-verify=dns.google" in content
    assert "https://1.1.1.1/dns-query#Заблок. сервисы&name-cert-verify=cloudflare-dns.com" in content
    assert "geohide.ru" not in content
    assert "nameserver-policy" not in content


def test_mihomo_dns_can_carry_xray_local_and_direct_resolver_zones():
    content, _ = dns.build_enabled_config(
        BASE,
        dns_options={
            "tunnel": ["https://8.8.8.8/dns-query", "https://1.1.1.1/dns-query"],
            "local_resolvers": ["192.168.1.1"],
            "local_domains": ["lan", "home.arpa"],
            "direct_resolvers": ["https://9.9.9.9/dns-query"],
            "direct_domains": ["cdn.example.org"],
        },
    )

    assert "https://8.8.8.8/dns-query#Заблок. сервисы&name-cert-verify=dns.google" in content
    assert "'+.lan':" in content
    assert "'+.home.arpa':" in content
    assert "- '192.168.1.1'" in content
    assert "'+.cdn.example.org':" in content
    assert "- 'https://9.9.9.9/dns-query#DIRECT'" in content


@pytest.mark.parametrize(
    "dns_options",
    [
        {"tunnel": ["https://9.9.9.9/dns-query#DIRECT"]},
        {
            "local_resolvers": ["192.168.1.1#DIRECT"],
            "local_domains": ["lan"],
        },
        {
            "direct_resolvers": ["https://9.9.9.9/dns-query#Заблок. сервисы"],
            "direct_domains": ["example.org"],
        },
    ],
)
def test_mihomo_dns_portable_resolvers_cannot_override_the_selected_route(dns_options):
    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.build_enabled_config(BASE, dns_options=dns_options)

    assert captured.value.code == "dns_servers_invalid"


def test_mihomo_dns_rejects_incomplete_local_policy():
    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.build_enabled_config(
            BASE,
            dns_options={"local_resolvers": ["192.168.1.1"]},
        )
    assert captured.value.code == "dns_policy_incomplete"


@pytest.mark.parametrize("resolver", ["127.0.0.1", "127.0.0.1:53", "[::1]:53", "localhost"])
def test_mihomo_dns_rejects_policy_resolver_loop_into_its_port_53(resolver):
    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.build_enabled_config(
            BASE,
            dns_options={
                "local_resolvers": [resolver],
                "local_domains": ["lan"],
            },
        )
    assert captured.value.code == "dns_resolver_loop"


def test_mihomo_dns_allows_loopback_resolver_on_an_explicit_non_dns_port():
    content, _ = dns.build_enabled_config(
        BASE,
        dns_options={
            "local_resolvers": ["127.0.0.1:41100"],
            "local_domains": ["lan"],
        },
    )
    assert "- '127.0.0.1:41100'" in content


def test_mihomo_dns_rejects_the_router_lan_address_on_port_53(monkeypatch):
    monkeypatch.setattr(dns, "_address_is_ours", lambda _address: True)

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.build_enabled_config(
            BASE,
            dns_options={
                "local_resolvers": ["192.168.1.1"],
                "local_domains": ["lan"],
            },
        )

    assert captured.value.code == "dns_resolver_loop"


def test_mihomo_dns_custom_policy_replaces_duplicate_fake_ip_policy_key():
    content, _ = dns.build_enabled_config(
        BASE,
        mode="fake-ip",
        dns_options={
            "direct_resolvers": ["https://9.9.9.9/dns-query"],
            "direct_domains": ["rule-set:category_ru@domain"],
        },
    )
    assert content.count("'rule-set:category_ru@domain':") == 1
    assert "- 'https://9.9.9.9/dns-query#DIRECT'" in content


def test_build_refuses_existing_user_dns_without_rewriting_it():
    source = BASE + "\ndns:\n  enable: true\n  nameserver: [system]\n"

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.build_enabled_config(source)

    assert captured.value.code == "dns_conflict"


def test_soft_release_disables_only_the_dns_switch():
    source = BASE + """
dns:
  enable: true # chosen by user
  listen: 0.0.0.0:53
  nameserver:
    - https://resolver.example/dns-query
"""

    parked, changed = dns._with_dns_disabled(source)

    assert changed is True
    assert "  enable: false # chosen by user" in parked
    assert "  listen: 0.0.0.0:53" in parked
    assert "https://resolver.example/dns-query" in parked
    assert parked.replace("enable: false", "enable: true") == source


def test_proxy_group_selection_uses_first_real_group_as_fallback():
    source = BASE.replace("Заблок. сервисы", "Мой маршрут")
    content, group = dns.build_enabled_config(source)

    assert group == "Мой маршрут"
    assert "#Мой маршрут&name-cert-verify=dns.google" in content


def test_geodata_status_warns_when_private_source_is_missing():
    result = dns._geodata_runtime_config(BASE)

    assert result["private_available"] is False
    assert "geosite:private" in result["notice"]
    assert "v2fly/domain-list-community" in result["notice"]


def test_geodata_status_detects_domain_private_provider():
    source = BASE + """
rule-providers:
  geosite-private:
    type: http
    behavior: domain
    format: mrs
    url: https://example.invalid/private.mrs
"""

    result = dns._geodata_runtime_config(source)

    assert result["private_provider"] == "geosite-private"
    assert result["private_filter"] == "rule-set:geosite-private"
    assert result["private_available"] is True


def test_geodata_status_detects_v2fly_geox_url():
    source = BASE + """
geodata-mode: true
geox-url:
  geosite: https://github.com/v2fly/domain-list-community/releases/latest/download/dlc.dat
"""

    result = dns._geodata_runtime_config(source)

    assert result["enabled"] is True
    assert result["geosite_url"].endswith("/dlc.dat")
    assert result["private_filter"] == "geosite:private"


def test_geodata_status_requires_explicit_mode_with_geox_url():
    source = BASE + """
geox-url:
  geosite: https://example.invalid/geosite.dat
"""

    result = dns._geodata_runtime_config(source)

    assert result["private_available"] is False
    assert "geodata-mode: true" in result["notice"]


def _status_ready(tmp_path: Path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text(BASE, encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("mihomo",)))
    monkeypatch.setattr(dns, "_mihomo_selected_for_restart", lambda: True)
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    return config, state


def test_status_exposes_safe_one_click_plan(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)

    result = dns.get_status(config_file=str(config), ui_state_dir=str(state))

    assert result["can_enable"] is True
    assert result["proxy_group"] == "Заблок. сервисы"
    assert result["dns_selector"] == {
        "enabled": False,
        "name": "DNS Proxy",
        "icon": "https://img.icons8.com/fluency/96/dns.png",
        "upstream": "Заблок. сервисы",
        "can_create": True,
        "conflict": False,
        "missing": False,
    }
    assert result["listen"] == "0.0.0.0:53"
    assert result["mode"] == "redir-host"
    assert result["safety"] == {
        "preflight": True,
        "backup": True,
        "rollback": True,
        "dns_probe": True,
        "routed_doh": True,
    }


def test_status_exposes_the_live_xkeen_fake_ip_exclusion(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    init_script = tmp_path / "S05xkeen"
    init_script.write_text(XKEEN_INIT_LEGACY, encoding="utf-8", newline="\n")
    init_script.chmod(0o755)
    monkeypatch.setattr(dns, "resolve_xkeen_init_script", lambda: str(init_script))
    legacy = XKEEN_MANGLE_OK.replace(
        "-A xkeen -p udp",
        "-A xkeen -d 198.18.0.0/15 -m comment --comment xkeen_rule -j RETURN\n-A xkeen -p udp",
    )
    _fake_ip_firewall(monkeypatch, mangle=legacy)

    result = dns.get_status(config_file=str(config), ui_state_dir=str(state))

    assert result["fake_ip_available"] is False
    assert result["fake_ip_route"]["confidence"] == "blocked"
    assert result["fake_ip_route"]["network"] == "198.18.0.0/16"
    assert "правило RETURN для 198.18.0.0/15" in result["fake_ip_route"]["message"]
    assert result["fake_ip_repair"]["needed"] is True
    assert result["fake_ip_repair"]["can_repair"] is True
    assert result["fake_ip_repair"]["requires_confirmation"] is True


def test_existing_user_dns_can_be_returned_to_keenetic_without_a_snapshot(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    config.write_text(BASE + "\ndns:\n  enable: true\n  listen: 0.0.0.0:53\n", encoding="utf-8")
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(config_file=str(config), ui_state_dir=str(state))

    assert result["enabled"] is True
    assert result["dns_listener_configured"] is True
    assert result["can_enable"] is False
    assert result["can_release"] is True
    assert any("пользовательский DNS Mihomo" in message for message in result["blockers"])


def test_parked_user_dns_can_be_cleared_without_losing_other_sections(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    original = BASE.replace("rules:\n", "# routing note\nrules:\n") + "\n# user DNS\ndns:\n  enable: false\n  nameserver:\n    - 9.9.9.9\n  # DNS-only note\n# keep this note\n"
    config.write_text(original, encoding="utf-8")
    calls = []
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    monkeypatch.setattr(dns, "_remove_mihomo_dns_capture", lambda: None)

    def save(content):
        config.write_text(content, encoding="utf-8")
        calls.append(("save", content))
        return type("Backup", (), {"filename": "before.yaml"})()

    status = dns.get_status(config_file=str(config), ui_state_dir=str(state))
    assert status["can_clear_dns"] is True
    assert status["can_replace_dns"] is True
    result = dns.apply_action(
        "clear", config_file=str(config), ui_state_dir=str(state),
        validate_config=lambda **kwargs: calls.append(("validate", kwargs["new_content"])) or "[exit code: 0]",
        save_config=save,
        restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
    )

    content = config.read_text(encoding="utf-8")
    assert result["dns_cleared"] is True
    assert "dns:" not in content
    assert "# routing note" in content
    assert "# keep this note" in content
    assert "# DNS-only note" not in content
    assert calls[0][0] == "validate"
    assert dns.get_status(config_file=str(config), ui_state_dir=str(state))["can_enable"] is True


def test_clear_dns_rolls_back_when_restart_fails(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    original = BASE + "\ndns:\n  enable: false\n  nameserver: [9.9.9.9]\n"
    config.write_text(original, encoding="utf-8")
    restarts = []

    def save(content):
        config.write_text(content, encoding="utf-8")
        return None

    with pytest.raises(dns.MihomoDnsError) as error:
        dns.apply_action(
            "clear", config_file=str(config), ui_state_dir=str(state),
            validate_config=lambda **_kwargs: "[exit code: 0]",
            save_config=save,
            restart_xkeen=lambda **kwargs: restarts.append(kwargs["source"]) or len(restarts) > 1,
        )
    assert error.value.code == "dns_clear_restart_failed"
    assert error.value.rolled_back is True
    assert config.read_text(encoding="utf-8") == original
    assert restarts == ["mihomo-dns-clear", "mihomo-dns-clear-rollback"]


def test_replace_dns_preset_restores_parked_user_block_on_disable(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    original = BASE + "\n# user DNS\ndns:\n  enable: false\n  nameserver: [9.9.9.9]\n"
    config.write_text(original, encoding="utf-8")
    override = {"value": False}
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (override["value"], "test"))
    monkeypatch.setattr(dns, "_set_dns_override", lambda value: override.update(value=value))
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": True, "latency_ms": 2})
    monkeypatch.setattr(dns, "_remove_mihomo_dns_capture", lambda: None)

    def save(content):
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "before.yaml"})()

    applied = dns.apply_action(
        "replace", config_file=str(config), ui_state_dir=str(state),
        validate_config=lambda **_kwargs: "[exit code: 0]",
        save_config=save, restart_xkeen=lambda **_kwargs: True,
    )
    assert applied["enabled"] is True
    assert dns.MANAGED_BEGIN in config.read_text(encoding="utf-8")
    saved_state = dns._load_state(str(state), str(config))
    assert Path(saved_state["original_config"]).read_text(encoding="utf-8") == original

    restored = dns.apply_action(
        "disable", config_file=str(config), ui_state_dir=str(state),
        validate_config=lambda **_kwargs: "[exit code: 0]",
        save_config=save, restart_xkeen=lambda **_kwargs: True,
    )
    assert restored["restored"] is True
    assert config.read_text(encoding="utf-8") == original
    assert override["value"] is False


def test_released_managed_dns_can_be_replaced_by_panel_preset(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, _group = dns.build_enabled_config(BASE)
    parked, changed = dns._with_dns_disabled(prepared)
    assert changed is True
    config.write_text(parked, encoding="utf-8")
    dns._record_release(str(state), str(config), {"source": "user", "dns_block_preserved": True})

    status = dns.get_status(config_file=str(config), ui_state_dir=str(state))
    assert status["can_reenable"] is True
    assert status["can_replace_dns"] is True
    cleared = dns._without_dns_section(parked)
    assert "dns:" not in cleared
    assert dns.MANAGED_BEGIN not in cleared
    assert dns.MANAGED_END not in cleared
    assert "proxy-groups:" in cleared


def test_replace_dns_probe_failure_preserves_user_block(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    original = BASE + "\ndns:\n  enable: false\n  nameserver: [9.9.9.9]\n"
    config.write_text(original, encoding="utf-8")
    override = {"value": False}
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (override["value"], "test"))
    monkeypatch.setattr(dns, "_set_dns_override", lambda value: override.update(value=value))
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": False, "error": "timeout"})

    def save(content):
        config.write_text(content, encoding="utf-8")
        return None

    with pytest.raises(dns.MihomoDnsError) as error:
        dns.apply_action(
            "replace", config_file=str(config), ui_state_dir=str(state),
            validate_config=lambda **_kwargs: "[exit code: 0]",
            save_config=save, restart_xkeen=lambda **_kwargs: True,
        )
    assert error.value.code == "dns_probe_failed"
    assert error.value.rolled_back is True
    assert config.read_text(encoding="utf-8") == original
    assert override["value"] is False
    assert not dns._load_state(str(state), str(config))


def test_status_distinguishes_other_config_edits_from_dns_edits(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, group = dns.build_enabled_config(BASE)
    config.write_text(prepared + "\n# new proxy imported\n", encoding="utf-8")
    dns._save_state(str(state), str(config), {
        "applied_sha256": dns._sha256(prepared),
        "applied_dns_sha256": dns._sha256(dns._top_level_section(prepared, "dns")[2]),
        "proxy_group": group,
    })
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    status = dns.get_status(config_file=str(config), ui_state_dir=str(state))
    assert status["tampered"] is True
    assert status["dns_block_changed"] is False
    assert status["can_release"] is True


def test_enable_validates_saves_switches_restarts_and_probes(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    calls: list[object] = []
    override = {"value": False}

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (override["value"], "test"))
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: (calls.append(("override", enabled)), override.update(value=enabled)))
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **kwargs: calls.append(("port", kwargs["should_be_free"])) or True)
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": True, "latency_ms": 42})

    def validate_config(*, new_content):
        calls.append(("validate", new_content))
        return "[exit code: 0]"

    def save_config(content):
        calls.append(("save", content))
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "before.yaml"})()

    result = dns.apply_action(
        "enable",
        config_file=str(config),
        ui_state_dir=str(state),
        validate_config=validate_config,
        save_config=save_config,
        restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
    )

    assert result["ok"] is True
    assert result["enabled"] is True
    assert dns.MANAGED_BEGIN in config.read_text(encoding="utf-8")
    assert calls[0][0] == "validate"
    assert [item[0] for item in calls] == ["validate", "save", "override", "port", "restart", "port"]
    assert calls[3] == ("port", True)
    assert calls[5] == ("port", False)
    saved_state = json.loads((state / "mihomo-dns" / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved_state["proxy_group"] == "Заблок. сервисы"
    assert Path(saved_state["original_config"]).read_text(encoding="utf-8") == BASE


def test_enable_persists_and_applies_keenetic_dns_policy_before_override(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    calls: list[object] = []
    override = {"value": False}
    running = """interface GigabitEthernet1
    security-level public
    ip address dhcp
    ip name-servers
    ipv6 name-servers
!
dns-proxy
    intercept enable
!
"""

    def read_override(**_kwargs):
        dns._RUNNING_CONFIG_CACHE["output"] = running
        return override["value"], "test"

    monkeypatch.setattr(dns, "_dns_override_status", read_override)
    monkeypatch.setattr(
        dns,
        "_set_dns_override",
        lambda enabled: (calls.append(("override", enabled)), override.update(value=enabled)),
    )
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **kwargs: calls.append(("port", kwargs["should_be_free"])) or True)
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": True, "latency_ms": 1})
    monkeypatch.setattr(dns, "_ndmc", lambda command, **_kwargs: calls.append(("ndmc", command)) or "")

    def save_config(content):
        calls.append(("save", content))
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "before.yaml"})()

    result = dns.apply_action(
        "enable",
        config_file=str(config),
        ui_state_dir=str(state),
        validate_config=lambda **_kwargs: "[exit code: 0]",
        save_config=save_config,
        restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
    )

    assert result["ok"] is True
    ndmc = [item[1] for item in calls if item[0] == "ndmc"]
    assert ndmc == [
        "dns-proxy no intercept enable",
        "interface GigabitEthernet1 ip no name-servers",
        "interface GigabitEthernet1 ipv6 no name-servers",
        "system configuration save",
    ]
    assert calls.index(("override", True)) > calls.index(("ndmc", "system configuration save"))
    saved_state = json.loads((state / "mihomo-dns" / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved_state["original_dns_policy"]["transit_intercept"] is True
    assert saved_state["original_dns_policy"]["provider_interfaces"][0]["ipv6_ignored"] is False


def test_reconfigure_updates_exact_managed_dns_and_keeps_original_snapshot(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, group = dns.build_enabled_config(BASE)
    config.write_text(prepared, encoding="utf-8")
    snapshot = tmp_path / "before.yaml"
    snapshot.write_text(BASE, encoding="utf-8")
    dns._save_state(str(state), str(config), {
        "enabled": True,
        "original_config": str(snapshot),
        "original_sha256": dns._sha256(BASE),
        "applied_sha256": dns._sha256(prepared),
        "original_dns_override": False,
        "proxy_group": group,
        "dns_capture": True,
    })
    calls: list[object] = []
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": True, "latency_ms": 7})
    monkeypatch.setattr(dns, "_ensure_mihomo_dns_capture", lambda: {"ok": True})

    def save_config(content):
        calls.append(("save", content))
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "managed.yaml"})()

    result = dns.apply_action(
        "reconfigure",
        config_file=str(config),
        ui_state_dir=str(state),
        validate_config=lambda **kwargs: calls.append(("validate", kwargs["new_content"])) or "[exit code: 0]",
        save_config=save_config,
        restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
        dns_selector=True,
        dns_options={"tunnel": ["https://9.9.9.9/dns-query"]},
    )

    updated = config.read_text(encoding="utf-8")
    saved_state = json.loads((state / "mihomo-dns" / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert result["reconfigured"] is True
    assert "https://9.9.9.9/dns-query#DNS Proxy" in updated
    assert "name: 'DNS Proxy'" in updated
    assert snapshot.read_text(encoding="utf-8") == BASE
    assert saved_state["original_sha256"] == dns._sha256(BASE)
    assert saved_state["applied_sha256"] == dns._sha256(updated)
    assert saved_state["dns_selector"]["enabled"] is True
    assert ("restart", "mihomo-dns-reconfigure") in calls


def test_reconfigure_probe_failure_restores_previous_managed_config(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, group = dns.build_enabled_config(BASE)
    config.write_text(prepared, encoding="utf-8")
    snapshot = tmp_path / "before.yaml"
    snapshot.write_text(BASE, encoding="utf-8")
    dns._save_state(str(state), str(config), {
        "enabled": True,
        "original_config": str(snapshot),
        "original_sha256": dns._sha256(BASE),
        "applied_sha256": dns._sha256(prepared),
        "original_dns_override": False,
        "proxy_group": group,
        "dns_capture": True,
    })
    calls: list[object] = []
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": False, "error": "timeout"})
    monkeypatch.setattr(dns, "_ensure_mihomo_dns_capture", lambda: {"ok": True})

    def save_config(content):
        calls.append(("save", content))
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "managed.yaml"})()

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.apply_action(
            "reconfigure",
            config_file=str(config),
            ui_state_dir=str(state),
            validate_config=lambda **_kwargs: "[exit code: 0]",
            save_config=save_config,
            restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
            dns_options={"tunnel": ["https://9.9.9.9/dns-query"]},
        )

    saved_state = json.loads((state / "mihomo-dns" / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert captured.value.code == "dns_probe_failed"
    assert captured.value.rolled_back is True
    assert config.read_text(encoding="utf-8") == prepared
    assert saved_state["applied_sha256"] == dns._sha256(prepared)
    assert calls[-2:] == [
        ("save", prepared),
        ("restart", "mihomo-dns-reconfigure-rollback"),
    ]


def test_enable_probe_failure_rolls_back_config_and_dns_override(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    calls: list[object] = []
    override = {"value": False}

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (override["value"], "test"))
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: (calls.append(("override", enabled)), override.update(value=enabled)))
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": False, "error": "timeout"})

    def save_config(content):
        calls.append(("save", content))
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "before.yaml"})()

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.apply_action(
            "enable",
            config_file=str(config),
            ui_state_dir=str(state),
            validate_config=lambda **_kwargs: "[exit code: 0]",
            save_config=save_config,
            restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
        )

    assert captured.value.code == "dns_probe_failed"
    assert config.read_text(encoding="utf-8") == BASE
    assert override["value"] is False
    assert calls[-3:] == [("save", BASE), ("override", False), ("restart", "mihomo-dns-rollback")]


def test_enable_persists_the_optional_dns_selector_state(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    override = {"value": False}
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (override["value"], "test"))
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: override.update(value=enabled))
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": True, "latency_ms": 3})

    def save_config(content):
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "before.yaml"})()

    result = dns.apply_action(
        "enable",
        config_file=str(config),
        ui_state_dir=str(state),
        validate_config=lambda **_kwargs: "[exit code: 0]",
        save_config=save_config,
        restart_xkeen=lambda **_kwargs: True,
        dns_selector=True,
    )

    saved_state = json.loads((state / "mihomo-dns" / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved_state["dns_selector"] == {
        "enabled": True,
        "name": "DNS Proxy",
        "upstream": "Заблок. сервисы",
    }
    assert result["dns_selector"] == saved_state["dns_selector"]
    assert "name: 'DNS Proxy'" in config.read_text(encoding="utf-8")
    status = dns.get_status(config_file=str(config), ui_state_dir=str(state))
    assert status["dns_selector"]["enabled"] is True
    assert status["dns_selector"]["upstream"] == "Заблок. сервисы"


def test_fake_ip_enable_stops_before_writing_when_xkeen_excludes_range(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    legacy = XKEEN_MANGLE_OK.replace(
        "-A xkeen -p udp",
        "-A xkeen -d 198.18.0.0/15 -m comment --comment xkeen_rule -j RETURN\n-A xkeen -p udp",
    )
    _fake_ip_firewall(monkeypatch, mangle=legacy)
    calls: list[str] = []

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.apply_action(
            "enable",
            config_file=str(config),
            ui_state_dir=str(state),
            validate_config=lambda **_kwargs: calls.append("validate") or "[exit code: 0]",
            save_config=lambda _content: calls.append("save"),
            restart_xkeen=lambda **_kwargs: calls.append("restart") or True,
            mode="fake-ip",
            fake_ip={"range": "198.18.0.1/16", "filters": ["*.lan"]},
        )

    assert captured.value.code == "fake_ip_firewall_excluded"
    assert captured.value.details["firewall"]["exclusion"] == "198.18.0.0/15"
    assert calls == []
    assert config.read_text(encoding="utf-8") == BASE


def test_fake_ip_enable_requires_explicit_repair_confirmation(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    init_script = tmp_path / "S05xkeen"
    init_script.write_text(XKEEN_INIT_LEGACY, encoding="utf-8", newline="\n")
    init_script.chmod(0o755)
    _live_fake_ip_firewall(monkeypatch, init_script)
    calls: list[str] = []

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.apply_action(
            "enable",
            config_file=str(config),
            ui_state_dir=str(state),
            validate_config=lambda **_kwargs: calls.append("validate") or "[exit code: 0]",
            save_config=lambda _content: calls.append("save"),
            restart_xkeen=lambda **_kwargs: calls.append("restart") or True,
            mode="fake-ip",
            fake_ip={"range": "198.18.0.1/16", "filters": ["*.lan"]},
        )

    assert captured.value.code == "fake_ip_repair_confirmation_required"
    assert captured.value.details["repair"]["can_repair"] is True
    assert calls == []
    assert init_script.read_text(encoding="utf-8") == XKEEN_INIT_LEGACY
    assert config.read_text(encoding="utf-8") == BASE


def test_fake_ip_enable_repairs_legacy_exclusion_then_activates(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    init_script = tmp_path / "S05xkeen"
    init_script.write_text(XKEEN_INIT_LEGACY, encoding="utf-8", newline="\n")
    init_script.chmod(0o755)
    original_mode = stat.S_IMODE(init_script.stat().st_mode)
    _live_fake_ip_firewall(monkeypatch, init_script)
    override = {"value": False}
    calls: list[object] = []
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (override["value"], "test"))
    monkeypatch.setattr(dns, "_set_dns_override", lambda value: (calls.append(("override", value)), override.update(value=value)))
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **kwargs: calls.append(("port", kwargs["should_be_free"])) or True)
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": True, "latency_ms": 7})

    def save_config(content):
        calls.append(("save", content))
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "before.yaml"})()

    result = dns.apply_action(
        "enable",
        config_file=str(config),
        ui_state_dir=str(state),
        validate_config=lambda **_kwargs: "[exit code: 0]",
        save_config=save_config,
        restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
        mode="fake-ip",
        fake_ip={"range": "198.18.0.1/16", "filters": ["*.lan"]},
        repair_legacy_exclusion=True,
    )

    assert result["ok"] is True
    assert result["mode"] == "fake-ip"
    assert result["fake_ip_route"]["available"] is True
    assert result["xkeen_repair"]["applied"] is True
    assert Path(result["xkeen_repair"]["backup"]).read_text(encoding="utf-8") == XKEEN_INIT_LEGACY
    assert dns.LEGACY_FAKE_IP_EXCLUSION not in init_script.read_text(encoding="utf-8")
    assert stat.S_IMODE(init_script.stat().st_mode) == original_mode
    assert [item for item in calls if item[0] == "restart"] == [
        ("restart", "mihomo-dns-fake-ip-repair"),
        ("restart", "mihomo-dns"),
    ]
    saved_state = json.loads((state / "mihomo-dns" / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved_state["xkeen_repair"]["backup"] == result["xkeen_repair"]["backup"]


def test_fake_ip_enable_restores_xkeen_script_when_later_probe_fails(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    init_script = tmp_path / "S05xkeen"
    init_script.write_text(XKEEN_INIT_LEGACY, encoding="utf-8", newline="\n")
    init_script.chmod(0o755)
    _live_fake_ip_firewall(monkeypatch, init_script)
    override = {"value": False}
    calls: list[object] = []
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (override["value"], "test"))
    monkeypatch.setattr(dns, "_set_dns_override", lambda value: override.update(value=value))
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": False, "error": "timeout"})

    def save_config(content):
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "before.yaml"})()

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.apply_action(
            "enable",
            config_file=str(config),
            ui_state_dir=str(state),
            validate_config=lambda **_kwargs: "[exit code: 0]",
            save_config=save_config,
            restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
            mode="fake-ip",
            fake_ip={"range": "198.18.0.1/16", "filters": ["*.lan"]},
            repair_legacy_exclusion=True,
        )

    assert captured.value.code == "dns_probe_failed"
    assert config.read_text(encoding="utf-8") == BASE
    assert init_script.read_text(encoding="utf-8") == XKEEN_INIT_LEGACY
    assert override["value"] is False
    assert calls == [
        ("restart", "mihomo-dns-fake-ip-repair"),
        ("restart", "mihomo-dns"),
        ("restart", "mihomo-dns-rollback"),
    ]


def test_fake_ip_repair_restart_failure_restores_script_before_dns_write(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    init_script = tmp_path / "S05xkeen"
    init_script.write_text(XKEEN_INIT_LEGACY, encoding="utf-8", newline="\n")
    _live_fake_ip_firewall(monkeypatch, init_script)
    calls: list[object] = []

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.apply_action(
            "enable",
            config_file=str(config),
            ui_state_dir=str(state),
            validate_config=lambda **_kwargs: "[exit code: 0]",
            save_config=lambda _content: calls.append("save"),
            restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or kwargs["source"].endswith("rollback"),
            mode="fake-ip",
            fake_ip={"range": "198.18.0.1/16", "filters": ["*.lan"]},
            repair_legacy_exclusion=True,
        )

    assert captured.value.code == "fake_ip_repair_restart_failed"
    assert captured.value.rolled_back is True
    assert init_script.read_text(encoding="utf-8") == XKEEN_INIT_LEGACY
    assert config.read_text(encoding="utf-8") == BASE
    assert calls == [
        ("restart", "mihomo-dns-fake-ip-repair"),
        ("restart", "mihomo-dns-rollback"),
    ]


def test_disable_restores_exact_snapshot_then_firmware_dns(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, group = dns.build_enabled_config(BASE)
    config.write_text(prepared, encoding="utf-8")
    snapshot = tmp_path / "before.yaml"
    snapshot.write_text(BASE, encoding="utf-8")
    dns._save_state(str(state), str(config), {
        "original_config": str(snapshot),
        "original_sha256": dns._sha256(BASE),
        "applied_sha256": dns._sha256(prepared),
        "original_dns_override": False,
        "proxy_group": group,
    })
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    calls: list[object] = []
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: calls.append(("override", enabled)))

    def save_config(content):
        calls.append(("save", content))
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "managed.yaml"})()

    result = dns.apply_action(
        "disable",
        config_file=str(config),
        ui_state_dir=str(state),
        validate_config=lambda **_kwargs: "[exit code: 0]",
        save_config=save_config,
        restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
    )

    assert result["restored"] is True
    assert config.read_text(encoding="utf-8") == BASE
    assert calls == [("save", BASE), ("restart", "mihomo-dns"), ("override", False)]
    assert not (state / "mihomo-dns" / dns.STATE_FILENAME).exists()


def test_tampering_stops_automatic_disable(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, group = dns.build_enabled_config(BASE)
    config.write_text(prepared + "# user edit\n", encoding="utf-8")
    snapshot = tmp_path / "before.yaml"
    snapshot.write_text(BASE, encoding="utf-8")
    dns._save_state(str(state), str(config), {
        "original_config": str(snapshot),
        "original_sha256": dns._sha256(BASE),
        "applied_sha256": dns._sha256(prepared),
        "proxy_group": group,
    })
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    status = dns.get_status(config_file=str(config), ui_state_dir=str(state))

    assert status["tampered"] is True
    assert status["can_disable"] is False
    assert status["can_release"] is True


def test_soft_release_preserves_an_edited_dns_block_and_returns_firmware_dns(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, group = dns.build_enabled_config(BASE)
    edited = prepared.replace("prefer-h3: false", "prefer-h3: true") + "# user's routing edit\n"
    config.write_text(edited, encoding="utf-8")
    snapshot = tmp_path / "before.yaml"
    snapshot.write_text(BASE, encoding="utf-8")
    dns._save_state(str(state), str(config), {
        "enabled": True,
        "original_config": str(snapshot),
        "original_sha256": dns._sha256(BASE),
        "applied_sha256": dns._sha256(prepared),
        "original_dns_override": False,
        "proxy_group": group,
    })
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    calls: list[object] = []
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: calls.append(("override", enabled)))

    def save_config(content):
        calls.append(("save", content))
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "edited.yaml"})()

    result = dns.apply_action(
        "release",
        config_file=str(config),
        ui_state_dir=str(state),
        validate_config=lambda **kwargs: calls.append(("validate", kwargs["new_content"])) or "[exit code: 0]",
        save_config=save_config,
        restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
    )

    parked = config.read_text(encoding="utf-8")
    assert result["released"] is True
    assert result["dns_block_preserved"] is True
    assert "  enable: false" in parked
    assert "prefer-h3: true" in parked
    assert "# user's routing edit" in parked
    assert BASE != parked
    assert calls[-3][0] == "save"
    assert calls[-2] == ("restart", "mihomo-dns-soft-release")
    assert calls[-1] == ("override", False)
    assert not (state / "mihomo-dns" / dns.STATE_FILENAME).exists()
    trace = dns.read_release(config_file=str(config), ui_state_dir=str(state))
    assert trace and trace["source"] == "user"


def test_user_released_dns_can_be_reenabled_without_losing_edits(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, group = dns.build_enabled_config(BASE)
    edited = prepared + "# TEST\n"
    config.write_text(edited, encoding="utf-8")
    snapshot = tmp_path / "before.yaml"
    snapshot.write_text(BASE, encoding="utf-8")
    dns._save_state(str(state), str(config), {
        "enabled": True,
        "original_config": str(snapshot),
        "original_sha256": dns._sha256(BASE),
        "applied_sha256": dns._sha256(prepared),
        "original_dns_override": False,
        "proxy_group": group,
    })
    override = {"value": True}
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (override["value"], "test"))
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": True, "latency_ms": 3})
    monkeypatch.setattr(dns, "_capture_dns_policy", lambda: None)
    monkeypatch.setattr(dns, "_configure_keenetic_dns_for_mihomo", lambda _policy: None)
    monkeypatch.setattr(dns, "_ensure_mihomo_dns_capture", lambda: {"ok": True})
    monkeypatch.setattr(dns, "_remove_mihomo_dns_capture", lambda: None)
    monkeypatch.setattr(
        dns,
        "_set_dns_override",
        lambda enabled: override.update(value=bool(enabled)),
    )

    def save_config(content):
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "resume.yaml"})()

    released = dns.apply_action(
        "release",
        config_file=str(config),
        ui_state_dir=str(state),
        validate_config=lambda **_kwargs: "[exit code: 0]",
        save_config=save_config,
        restart_xkeen=lambda **_kwargs: True,
    )
    assert released["released"] is True
    assert "  enable: false" in config.read_text(encoding="utf-8")

    status = dns.get_status(config_file=str(config), ui_state_dir=str(state))
    assert status["can_reenable"] is True
    assert status["can_enable"] is False

    resumed = dns.apply_action(
        "resume",
        config_file=str(config),
        ui_state_dir=str(state),
        validate_config=lambda **_kwargs: "[exit code: 0]",
        save_config=save_config,
        restart_xkeen=lambda **_kwargs: True,
    )
    content = config.read_text(encoding="utf-8")
    assert resumed["reenabled"] is True
    assert "  enable: true" in content
    assert "# TEST" in content
    assert override["value"] is True
    assert dns.get_status(config_file=str(config), ui_state_dir=str(state))["enabled"] is True


@pytest.mark.parametrize("probe_ok", [True, False])
def test_apply_profile_dns_preserves_resolvers_and_recovers_on_probe_failure(tmp_path: Path, monkeypatch, probe_ok):
    config, state = _status_ready(tmp_path, monkeypatch)
    original = """proxy-groups:
- name: Profile VPN
  type: select
  proxies: [DIRECT]
dns:
  enable: false # previous watchdog release
  nameserver:
  - https://8.8.4.4/dns-query
  - https://9.9.9.9/dns-query
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
  nameserver-policy:
    '+.lan': 192.0.2.53
rules:
- MATCH,Profile VPN
"""
    config.write_text(original, encoding="utf-8")
    original_policy = {"provider_ignored": False}
    switches = []
    changes = []
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (switches[-1] if switches else False, "test"))
    monkeypatch.setattr(dns, "_capture_dns_policy", lambda: original_policy)
    monkeypatch.setattr(dns, "_configure_keenetic_dns_for_mihomo", lambda policy: changes.append(("configure", policy)))
    monkeypatch.setattr(dns, "_restore_keenetic_dns_policy", lambda policy: changes.append(("restore", policy)))
    monkeypatch.setattr(dns, "_set_dns_override", switches.append)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_mihomo", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_ensure_mihomo_dns_capture", lambda: {"ok": True})
    monkeypatch.setattr(dns, "_remove_mihomo_dns_capture", lambda: None)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": probe_ok})
    assert dns.get_status(config_file=str(config), ui_state_dir=str(state))["can_use_config_dns"] is True

    def apply(action):
        return dns.apply_action(
            action, config_file=str(config), ui_state_dir=str(state),
            validate_config=lambda **_kwargs: "[exit code: 0]",
            save_config=lambda value: config.write_text(value, encoding="utf-8"),
            restart_xkeen=lambda **_kwargs: True,
        )

    if probe_ok:
        result = apply("use-config")
        assert result["enabled"] and result["mode_fallback"]
        content = config.read_text(encoding="utf-8")
        assert content == original.replace("enable: false", "enable: true").replace(
            "dns:\n", "dns:\n  listen: 0.0.0.0:53\n",
        ).replace("enhanced-mode: fake-ip", "enhanced-mode: redir-host")
        status = dns.get_status(config_file=str(config), ui_state_dir=str(state))
        assert status["enabled"] and status["can_disable"] and status["dns_uses_profile"]
        assert status["proxy_groups"] == ["Profile VPN"]
        assert [item["server"] for item in status["dns_diagnostics"]["upstreams"]["items"]] == [
            "https://8.8.4.4/dns-query", "https://9.9.9.9/dns-query",
        ]
        assert apply("disable")["restored"]
    else:
        with pytest.raises(dns.MihomoDnsError) as failed:
            apply("use-config")
        assert failed.value.code == "dns_probe_failed"
        assert failed.value.rolled_back
    assert config.read_text(encoding="utf-8") == original
    assert switches == [True, False]
    assert changes == [("configure", original_policy), ("restore", original_policy)]


def test_soft_release_rolls_the_file_back_when_mihomo_cannot_restart(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, group = dns.build_enabled_config(BASE)
    edited = prepared + "# keep this user edit\n"
    config.write_text(edited, encoding="utf-8")
    snapshot = tmp_path / "before.yaml"
    snapshot.write_text(BASE, encoding="utf-8")
    dns._save_state(str(state), str(config), {
        "enabled": True,
        "original_config": str(snapshot),
        "original_sha256": dns._sha256(BASE),
        "applied_sha256": dns._sha256(prepared),
        "original_dns_override": False,
        "proxy_group": group,
    })
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    overrides: list[bool] = []
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: overrides.append(enabled))
    restarts: list[str] = []

    def save_config(content):
        config.write_text(content, encoding="utf-8")
        return type("Backup", (), {"filename": "edited.yaml"})()

    with pytest.raises(dns.MihomoDnsError) as captured:
        dns.apply_action(
            "release",
            config_file=str(config),
            ui_state_dir=str(state),
            validate_config=lambda **_kwargs: "[exit code: 0]",
            save_config=save_config,
            restart_xkeen=lambda **kwargs: restarts.append(kwargs["source"]) or kwargs["source"].endswith("rollback"),
        )

    assert captured.value.code == "dns_soft_release_restart_failed"
    assert config.read_text(encoding="utf-8") == edited
    assert overrides == []
    assert restarts == ["mihomo-dns-soft-release", "mihomo-dns-soft-release-rollback"]
    assert (state / "mihomo-dns" / dns.STATE_FILENAME).exists()


def test_manually_edited_config_keeps_runtime_dns_status_without_managed_comments(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, group = dns.build_enabled_config(BASE)
    # A formatter/manual save can remove comments and change unrelated YAML
    # while retaining the complete DNS mapping created by the assistant.
    edited = prepared.replace(dns.MANAGED_BEGIN + "\n", "").replace(dns.MANAGED_END + "\n", "")
    edited += "# user's later routing edit\n"
    config.write_text(edited, encoding="utf-8")
    snapshot = tmp_path / "before.yaml"
    snapshot.write_text(BASE, encoding="utf-8")
    dns._save_state(str(state), str(config), {
        "original_config": str(snapshot),
        "original_sha256": dns._sha256(BASE),
        "applied_sha256": dns._sha256(prepared),
        "original_dns_override": False,
        "proxy_group": group,
    })
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    status = dns.get_status(config_file=str(config), ui_state_dir=str(state))

    assert status["enabled"] is True
    assert status["dns_present"] is True
    assert status["dns_enabled"] is True
    assert status["dns_listener_configured"] is True
    assert status["listen"] == "0.0.0.0:53"
    assert status["tampered"] is True
    assert status["prepared"] is False
    assert status["can_disable"] is False


def test_removed_dns_block_can_clear_stale_state_without_restoring_snapshot(tmp_path: Path, monkeypatch):
    config, state = _status_ready(tmp_path, monkeypatch)
    prepared, group = dns.build_enabled_config(BASE)
    config.write_text(BASE, encoding="utf-8")
    snapshot = tmp_path / "before.yaml"
    snapshot.write_text(BASE + "# before enable\n", encoding="utf-8")
    dns._save_state(str(state), str(config), {
        "original_config": str(snapshot),
        "original_sha256": dns._sha256(snapshot.read_text(encoding="utf-8")),
        "applied_sha256": dns._sha256(prepared),
        "original_dns_override": False,
        "proxy_group": group,
    })
    calls: list[object] = []
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_wait_for_core", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_kwargs: True)

    status = dns.get_status(config_file=str(config), ui_state_dir=str(state))
    assert status["tampered"] is True
    assert status["can_disable"] is False
    assert status["can_recover"] is True

    result = dns.apply_action(
        "disable",
        config_file=str(config),
        ui_state_dir=str(state),
        validate_config=lambda **kwargs: calls.append(("validate", kwargs["new_content"])) or "[exit code: 0]",
        save_config=lambda content: calls.append(("save", content)) or type("Backup", (), {"filename": "current.yaml"})(),
        restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs["source"])) or True,
    )

    assert result["recovered"] is True
    assert result["preserved_current"] is True
    assert config.read_text(encoding="utf-8") == BASE
    assert calls == [("validate", BASE), ("save", BASE), ("restart", "mihomo-dns-recover")]
    assert not (state / "mihomo-dns" / dns.STATE_FILENAME).exists()


def test_http_contract_and_frontend(tmp_path: Path, monkeypatch):
    import routes.mihomo as mihomo_routes
    from routes.mihomo import create_mihomo_blueprint

    config, state = _status_ready(tmp_path, monkeypatch)
    monkeypatch.setattr(mihomo_routes, "get_mihomo_dns_status", dns.get_status)
    app = Flask("mihomo-dns")
    app.register_blueprint(create_mihomo_blueprint(
        MIHOMO_CONFIG_FILE=str(config),
        MIHOMO_TEMPLATES_DIR=str(tmp_path / "templates"),
        MIHOMO_DEFAULT_TEMPLATE=str(tmp_path / "templates" / "default.yaml"),
        restart_xkeen=lambda **_kwargs: True,
        ui_state_dir=str(state),
    ))

    response = app.test_client().get("/api/mihomo/dns")
    assert response.status_code == 200
    assert response.get_json()["can_enable"] is True
    assert response.get_json()["prefer_h3"] is False
    assert "dns_diagnostics" in response.get_json()

    root = Path(__file__).resolve().parents[1]
    template = compose_panel_template(root)
    script = (root / "xkeen-ui/static/js/features/mihomo_dns.js").read_text(encoding="utf-8")
    bundle = (root / "xkeen-ui/static/js/pages/mihomo.module.bundle.js").read_text(encoding="utf-8")
    assert 'id="mihomo-dns-btn"' in template
    assert 'id="mihomo-dns-modal"' in template
    assert 'id="mihomo-dns-selector-enable"' in template
    assert "Создать переключатель DNS Proxy" in template
    assert "Mihomo preflight" in template
    assert "Полный снимок" in template
    assert "Автооткат" in template
    assert "Его можно восстановить, удалить отдельно или заменить пресетом панели" in template
    assert "Keenetic автоматически направляет запросы в Mihomo" in template
    assert "192.168.1.1:1054" not in template
    assert "'/api/mihomo/dns'" in script
    assert "Включить защищённый DNS" in script
    assert "Вернуть DNS Keenetic" in script
    assert "const action = softRelease ? 'release'" in script
    assert "geosite:category-ru" in script
    assert "TUN/TProxy обнаружен" not in script
    assert "Маршрут Fake-IP через TUN/TProxy не подтверждён" in script
    assert "dns_selector: !!$(IDS.dnsSelectorEnable)?.checked" in script
    assert "repair_legacy_exclusion = true" in script
    assert "Исправить и включить Fake-IP" in script
    assert "mihomo_dns.js" in bundle


def test_http_contract_forwards_rule_providers(tmp_path: Path, monkeypatch):
    import routes.mihomo as mihomo_routes
    from routes.mihomo import create_mihomo_blueprint

    config, state = _status_ready(tmp_path, monkeypatch)
    monkeypatch.setattr(mihomo_routes, "get_mihomo_dns_status", dns.get_status)
    captured: dict[str, object] = {}

    def fake_apply(action, **kwargs):
        captured["action"] = action
        captured.update(kwargs)
        return {"ok": True, "enabled": True, "probe": {"ok": True, "latency_ms": 1}}

    monkeypatch.setattr(mihomo_routes, "apply_mihomo_dns_action", fake_apply)
    app = Flask("mihomo-dns")
    app.register_blueprint(create_mihomo_blueprint(
        MIHOMO_CONFIG_FILE=str(config),
        MIHOMO_TEMPLATES_DIR=str(tmp_path / "templates"),
        MIHOMO_DEFAULT_TEMPLATE=str(tmp_path / "templates" / "default.yaml"),
        restart_xkeen=lambda **_kwargs: True,
        ui_state_dir=str(state),
    ))

    response = app.test_client().post("/api/mihomo/dns", json={
        "confirmed": True,
        "action": "enable",
        "mode": "fake-ip",
        "geodata": False,
        "fake_ip": {"range": "198.18.0.1/16", "filter_mode": "blacklist", "filters": ["*.lan"]},
        "rule_providers": ["category_ru@domain", "private"],
        "dns_selector": True,
        "repair_legacy_exclusion": True,
    })

    assert response.status_code == 200
    assert captured["action"] == "enable"
    assert captured["rule_providers"] == ["category_ru@domain", "private"]
    assert captured["geodata"] is False
    assert captured["dns_selector"] is True
    assert captured["repair_legacy_exclusion"] is True


def test_http_contract_forwards_portable_dns_options(tmp_path: Path, monkeypatch):
    import routes.mihomo as mihomo_routes
    from routes.mihomo import create_mihomo_blueprint

    config, state = _status_ready(tmp_path, monkeypatch)
    monkeypatch.setattr(mihomo_routes, "get_mihomo_dns_status", dns.get_status)
    captured: dict[str, object] = {}

    def fake_apply(action, **kwargs):
        captured.update(kwargs)
        return {"ok": True, "enabled": True}

    monkeypatch.setattr(mihomo_routes, "apply_mihomo_dns_action", fake_apply)
    app = Flask("mihomo-dns-options")
    app.register_blueprint(create_mihomo_blueprint(
        MIHOMO_CONFIG_FILE=str(config),
        MIHOMO_TEMPLATES_DIR=str(tmp_path / "templates"),
        MIHOMO_DEFAULT_TEMPLATE=str(tmp_path / "templates" / "default.yaml"),
        restart_xkeen=lambda **_kwargs: True,
        ui_state_dir=str(state),
    ))

    response = app.test_client().post("/api/mihomo/dns", json={
        "confirmed": True,
        "action": "enable",
        "dns_options": {
            "tunnel": ["https://9.9.9.9/dns-query"],
            "local_resolvers": ["192.168.1.1"],
            "local_domains": ["lan"],
        },
    })

    assert response.status_code == 200
    assert captured["dns_options"]["tunnel"] == ["https://9.9.9.9/dns-query"]


def test_build_enabled_config_keeps_h3_off_by_default_and_supports_opt_in():
    content, _ = dns.build_enabled_config(BASE)
    assert "  prefer-h3: false\n" in content

    opted_in, _ = dns.build_enabled_config(BASE, prefer_h3=True)
    assert "  prefer-h3: true\n" in opted_in


def test_dns_runtime_diagnostics_warn_about_unignored_ipv6_provider_dns():
    content, _ = dns.build_enabled_config(BASE)
    diagnostics = dns.diagnose_dns_runtime(
        content,
        firmware_policy={
            "provider_ignored": False,
            "provider_interfaces": [
                {
                    "name": "GigabitEthernet0",
                    "ipv4_ignored": True,
                    "ipv6_ignored": False,
                },
            ],
            "transit_intercept": False,
        },
        dns_override=True,
        active_core="mihomo",
    )

    assert diagnostics["bypass"]["state"] == "warning"
    assert diagnostics["bypass"]["router_state"] == "warning"
    assert diagnostics["bypass"]["client_state"] == "unknown"
    assert diagnostics["bypass"]["ipv6_provider_dns"] == "risk"
    assert any("IPv6" in reason for reason in diagnostics["bypass"]["reasons"])


@pytest.mark.parametrize("provider_ignored", [True, False])
def test_dns_diagnostics_disabled_protection_is_inactive(provider_ignored):
    diagnostics = dns.diagnose_dns_runtime(
        BASE,
        firmware_policy={
            "provider_ignored": provider_ignored,
            "provider_interfaces": [{
                "ipv4_ignored": provider_ignored, "ipv6_ignored": provider_ignored,
            }],
            "transit_intercept": False,
        },
        dns_override=False,
        active_core="mihomo",
    )

    bypass = diagnostics["bypass"]
    assert bypass["router_state"] == "inactive"
    assert bypass["state"] == "inactive"
    assert not any("стенд" in reason or "Не удалось" in reason for reason in bypass["reasons"])
    # Still report the actual firmware switches, without pretending the
    # inactive protection has already secured the router.
    assert bypass["checks"]["provider_dns"] == ("safe" if provider_ignored else "risk")


def test_dns_diagnostics_enabled_router_is_safe_despite_unknown_client_dns():
    content, _ = dns.build_enabled_config(BASE)
    diagnostics = dns.diagnose_dns_runtime(
        content,
        firmware_policy={
            "provider_ignored": True,
            "provider_interfaces": [{"ipv4_ignored": True, "ipv6_ignored": True}],
            "transit_intercept": False,
        },
        dns_override=True,
        active_core="mihomo",
    )
    assert diagnostics["bypass"]["router_state"] == "safe"
    assert diagnostics["bypass"]["client_state"] == "unknown"
    assert diagnostics["bypass"]["reasons"] == []


@pytest.mark.parametrize(
    ("policy", "override", "core", "expected_reason"),
    [
        (None, True, "mihomo", "Не удалось определить настройки DNS провайдера"),
        ({"provider_ignored": True, "transit_intercept": False}, True, "mihomo",
         "Не удалось определить настройки IPv6 DNS провайдера"),
        (None, None, "mihomo", "Не удалось прочитать DNS override Keenetic"),
        (None, False, "mihomo", "DNS override Keenetic выключен"),
        (None, True, "xray", "Активное ядро — не Mihomo"),
    ],
)
def test_dns_diagnostics_reports_specific_missing_router_checks(policy, override, core, expected_reason):
    content, _ = dns.build_enabled_config(BASE)
    diagnostics = dns.diagnose_dns_runtime(
        content, firmware_policy=policy, dns_override=override, active_core=core,
    )
    assert diagnostics["bypass"]["router_state"] == "unknown"
    assert expected_reason in diagnostics["bypass"]["reasons"]
    assert not any("стенд" in reason for reason in diagnostics["bypass"]["reasons"])


def test_dns_runtime_diagnostics_exposes_upstream_routes_and_provider_freshness(tmp_path: Path):
    content, _ = dns.build_enabled_config(
        BASE,
        mode="fake-ip",
        rule_providers=["category_ru@domain"],
    )
    diagnostics = dns.diagnose_dns_runtime(
        content,
        firmware_policy={"provider_ignored": True, "transit_intercept": False},
        dns_override=True,
        active_core="mihomo",
        config_file=str(tmp_path / "config.yaml"),
    )

    assert diagnostics["upstreams"]["configured"] >= 1
    upstreams = diagnostics["upstreams"]["items"]
    assert {item["address"] for item in upstreams if item["route"] == "proxy"} >= {"8.8.8.8", "1.1.1.1"}
    assert any(item["route"] == "direct" for item in upstreams)
    assert diagnostics["provider_freshness"]["state"] == "unknown"
    assert diagnostics["provider_freshness"]["reason"] == "Mihomo не сообщает панели путь к кэшу rule-provider."


def test_http_contract_forwards_prefer_h3_and_exposes_read_only_diagnostics(tmp_path: Path, monkeypatch):
    import routes.mihomo as mihomo_routes
    from routes.mihomo import create_mihomo_blueprint

    config, state = _status_ready(tmp_path, monkeypatch)
    monkeypatch.setattr(mihomo_routes, "get_mihomo_dns_status", dns.get_status)
    monkeypatch.setattr(
        mihomo_routes,
        "diagnose_mihomo_dns",
        lambda **_kwargs: {"ok": True, "schema_version": 1, "bypass": {"state": "safe"}},
    )
    captured: dict[str, object] = {}

    def fake_apply(action, **kwargs):
        captured.update(kwargs)
        return {"ok": True, "enabled": True}

    monkeypatch.setattr(mihomo_routes, "apply_mihomo_dns_action", fake_apply)
    app = Flask("mihomo-dns-diagnostics")
    app.register_blueprint(create_mihomo_blueprint(
        MIHOMO_CONFIG_FILE=str(config),
        MIHOMO_TEMPLATES_DIR=str(tmp_path / "templates"),
        MIHOMO_DEFAULT_TEMPLATE=str(tmp_path / "templates" / "default.yaml"),
        restart_xkeen=lambda **_kwargs: True,
        ui_state_dir=str(state),
    ))
    client = app.test_client()

    response = client.post("/api/mihomo/dns", json={
        "confirmed": True,
        "action": "enable",
        "prefer_h3": True,
    })
    assert response.status_code == 200
    assert captured["prefer_h3"] is True

    diagnostics = client.post("/api/mihomo/dns/diagnostics", json={"confirmed": True})
    assert diagnostics.status_code == 200
    assert diagnostics.get_json()["bypass"]["state"] == "safe"


# --- Тишина в журнале роутера ---------------------------------------------
#
# Каждый запуск ``ndmc`` открывает сессию в ``/var/run/ndm.core.socket``, и
# прошивка пишет об этом две строки в системный журнал.  Сторож тикает раз в
# 30 секунд, поэтому любой лишний вызов оттуда -- 2880 пар записей в сутки.
# Тесты ниже считают команды поимённо: важно не «что ответили», а «сколько раз
# вообще спросили».


@pytest.fixture(autouse=True)
def _reset_firmware_call_caches(tmp_path, monkeypatch):
    dns._OVERRIDE_STATUS_CACHE.clear()
    dns._RUNNING_CONFIG_CACHE.clear()
    dns._FILTER_RECONCILE_STATE.clear()
    # Вердикт «фильтра нет» живёт на диске: в тестах — во временном каталоге,
    # а отпечаток прошивки подменён, RCI на машине разработчика нет.
    monkeypatch.setattr(dns, "_FILTER_ABSENT_FILE", str(tmp_path / dns.FILTER_ABSENT_FILENAME))
    monkeypatch.setattr(dns, "_firmware_fingerprint", lambda: "fw-1")
    yield
    dns._OVERRIDE_STATUS_CACHE.clear()
    dns._RUNNING_CONFIG_CACHE.clear()
    dns._FILTER_RECONCILE_STATE.clear()


def _count_ndmc(monkeypatch, *, running_config: str = "opkg dns-override\n") -> list[str]:
    calls: list[str] = []

    def record(command, **_kwargs):
        calls.append(command)
        return running_config if command == "show running-config" else ""

    monkeypatch.setattr(dns, "_ndmc", record)
    return calls


def test_the_firmware_is_not_asked_when_no_mihomo_dns_is_configured(tmp_path: Path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text(BASE, encoding="utf-8")
    calls = _count_ndmc(monkeypatch)

    assert dns.is_enabled(config_file=str(config), ui_state_dir=str(tmp_path)) is False
    assert calls == []


def test_a_configured_listener_is_still_checked_against_the_firmware(tmp_path: Path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text("dns:\n  enable: true\n  listen: 0.0.0.0:53\n", encoding="utf-8")
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("mihomo",)))
    calls = _count_ndmc(monkeypatch)

    assert dns.is_enabled(config_file=str(config), ui_state_dir=str(tmp_path)) is True
    assert calls == ["show running-config"]


@pytest.mark.parametrize(
    ("running", "watched"),
    [
        # No process at all may be Mihomo that has just crashed: keep watching.
        ((), True),
        (("mihomo",), True),
        # A hand-off with Mihomo among the live engines is still its port 53.
        (("xray", "mihomo"), True),
        (("xray",), False),
    ],
)
def test_only_a_running_xray_without_mihomo_rules_the_listener_out(tmp_path: Path, monkeypatch, running, watched):
    config = tmp_path / "config.yaml"
    config.write_text("dns:\n  enable: true\n  listen: 0.0.0.0:53\n", encoding="utf-8")
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(running))
    _count_ndmc(monkeypatch)

    assert dns.is_enabled(config_file=str(config), ui_state_dir=str(tmp_path)) is watched


def test_the_wait_for_mihomo_ends_when_it_shows_up_beside_the_old_engine(monkeypatch):
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray", "mihomo")))

    assert dns._wait_for_core("mihomo", timeout=0.2) is True
    assert dns._wait_for_core("xray", timeout=0.2) is True


def test_a_recent_override_answer_is_reused_within_the_cache_window(tmp_path: Path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text("dns:\n  enable: true\n  listen: 0.0.0.0:53\n", encoding="utf-8")
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("mihomo",)))
    calls = _count_ndmc(monkeypatch)

    answers = [
        dns.is_enabled(
            config_file=str(config),
            ui_state_dir=str(tmp_path),
            max_age=dns.OVERRIDE_STATUS_CACHE_TTL,
        )
        for _ in range(3)
    ]

    assert answers == [True, True, True]
    assert calls == ["show running-config"]


def test_a_stale_override_answer_is_read_from_the_firmware_again(tmp_path: Path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text("dns:\n  enable: true\n  listen: 0.0.0.0:53\n", encoding="utf-8")
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("mihomo",)))
    calls = _count_ndmc(monkeypatch)

    dns.is_enabled(
        config_file=str(config), ui_state_dir=str(tmp_path), max_age=dns.OVERRIDE_STATUS_CACHE_TTL
    )
    dns._OVERRIDE_STATUS_CACHE["at"] -= dns.OVERRIDE_STATUS_CACHE_TTL + 1
    dns.is_enabled(
        config_file=str(config), ui_state_dir=str(tmp_path), max_age=dns.OVERRIDE_STATUS_CACHE_TTL
    )

    assert calls == ["show running-config", "show running-config"]


def test_the_panel_itself_always_reads_the_live_override(tmp_path: Path, monkeypatch):
    """Окно панели показывает состояние сейчас, а не то, что видел сторож."""
    config = tmp_path / "config.yaml"
    config.write_text("dns:\n  enable: true\n  listen: 0.0.0.0:53\n", encoding="utf-8")
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("mihomo",)))
    calls = _count_ndmc(monkeypatch)

    dns.is_enabled(config_file=str(config), ui_state_dir=str(tmp_path))
    dns.is_enabled(config_file=str(config), ui_state_dir=str(tmp_path))

    assert calls == ["show running-config", "show running-config"]


def test_switching_the_override_refreshes_the_cached_answer(monkeypatch):
    calls = _count_ndmc(monkeypatch)

    dns._set_dns_override(False)

    assert dns._dns_override_status(max_age=dns.OVERRIDE_STATUS_CACHE_TTL) == (False, "panel")
    assert calls == ["no opkg dns-override", "system configuration save"]


def test_an_unreadable_firmware_answer_is_never_cached(tmp_path: Path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text("dns:\n  enable: true\n  listen: 0.0.0.0:53\n", encoding="utf-8")
    calls: list[str] = []

    def refuse(command, **_kwargs):
        calls.append(command)
        raise dns.MihomoDnsError("Не найден ndmc", code="ndmc_missing")

    monkeypatch.setattr(dns, "_ndmc", refuse)

    for _ in range(2):
        assert dns._dns_override_status(max_age=dns.OVERRIDE_STATUS_CACHE_TTL)[0] is None

    assert calls == ["show running-config", "show running-config"]


def test_filter_reconcile_is_not_repeated_on_every_guard_tick(monkeypatch):
    calls = _count_ndmc(monkeypatch)

    first = dns.reconcile_keenetic_dns_filter()
    second = dns.reconcile_keenetic_dns_filter()

    assert first == {"ok": True, "filter_engine": "disabled"}
    assert second == {"ok": True, "filter_engine": "recent"}
    assert calls == ["dns-proxy no filter engine"]


def test_filter_reconcile_runs_again_once_its_interval_has_passed(monkeypatch):
    calls = _count_ndmc(monkeypatch)

    dns.reconcile_keenetic_dns_filter()
    dns._FILTER_RECONCILE_STATE["at"] -= dns.FILTER_RECONCILE_INTERVAL + 1
    dns.reconcile_keenetic_dns_filter()

    assert calls == ["dns-proxy no filter engine", "dns-proxy no filter engine"]


def test_enabling_the_override_counts_as_a_fresh_filter_reconcile(monkeypatch):
    """Команда только что ушла: повторять её через 30 секунд незачем."""
    calls = _count_ndmc(monkeypatch)

    dns._set_dns_override(True)
    result = dns.reconcile_keenetic_dns_filter()

    assert result == {"ok": True, "filter_engine": "recent"}
    assert calls == [
        "opkg dns-override",
        "dns-proxy no filter engine",
        "system configuration save",
    ]
