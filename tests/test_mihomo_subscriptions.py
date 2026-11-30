"""Tests for managed Mihomo Xray-JSON subscription refreshes."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
import yaml

from mihomo_config_generator import build_full_config
from services.mihomo_xray_json import convert_subscription_text
from services import mihomo_xray_json, xray_subscriptions
from services import mihomo_subscriptions as svc


def test_remnawave_mihomo_provider_keeps_mapper_fields():
    payload = """proxies:
  - name: mapped
    type: vless
    server: example.com
    port: 443
    udp-443: reject
    reality-opts:
      mldsa65-verify: verify-key
    mux.cool:
      enabled: true
"""
    blocks = svc._provider_proxy_blocks_from_payload(payload)
    assert len(blocks) == 1
    mapped = yaml.safe_load(blocks[0])[0]
    assert mapped["udp-443"] == "reject"
    assert mapped["reality-opts"]["mldsa65-verify"] == "verify-key"
    assert mapped["mux.cool"]["enabled"] is True


def _outbound(address: str, uuid: str):
    return {
        "tag": "proxy",
        "protocol": "vless",
        "settings": {
            "vnext": [
                {
                    "address": address,
                    "port": 443,
                    "users": [{"id": uuid, "encryption": "none"}],
                }
            ]
        },
        "streamSettings": {
            "network": "tcp",
            "security": "tls",
            "tlsSettings": {"serverName": "edge.example.com", "fingerprint": "chrome"},
        },
    }


def _subscription_body(remarks: str, address: str, uuid: str) -> str:
    return json.dumps(
        [
            {
                "remarks": remarks,
                "outbounds": [
                    _outbound(address, uuid),
                    {"protocol": "freedom", "tag": "direct"},
                ],
            }
        ]
    )


def _state_with_managed_yaml(yaml_text: str):
    return {
        "profile": "router_custom",
        "subscriptions": [],
        "defaultGroups": ["Заблок. сервисы"],
        "enabledRuleGroups": ["Blocked"],
        "proxies": [
            {
                "kind": "yaml",
                "yaml": yaml_text,
                "tags": ["xray-sub:example.test"],
                "xray_json_subscription": {
                    "id": "xray-example",
                    "url": "https://example.test/xray.json",
                    "tag": "xray-sub:example.test",
                    "enabled": True,
                    "interval_hours": 24,
                },
            }
        ],
    }


def test_sync_from_generator_state_stores_managed_subscription(tmp_path):
    state = _state_with_managed_yaml("- name: Old\n  type: vless\n")
    saved = svc.sync_from_generator_state(str(tmp_path), state, config_text="config")

    subs = saved["subscriptions"]
    assert len(subs) == 1
    assert subs[0]["id"] == "xray-example"
    assert subs[0]["url"] == "https://example.test/xray.json"
    assert subs[0]["next_update_ts"]
    proxy = saved["generator_state"]["proxies"][0]
    assert proxy["xray_json_subscription"]["id"] == "xray-example"
    assert "xray-sub:example.test" in proxy["tags"]


def test_refresh_subscription_replaces_managed_yaml_and_restarts(tmp_path, monkeypatch):
    old_body = _subscription_body("Old Node", "1.1.1.1", "11111111-1111-1111-1111-111111111111")
    old_proxies, _ = convert_subscription_text(old_body)
    old_yaml = "\n\n".join(p.yaml.strip() for p in old_proxies)
    state = _state_with_managed_yaml(old_yaml)
    current_config = build_full_config(state)

    config_path = tmp_path / "config.yaml"
    config_path.write_text(current_config, encoding="utf-8")
    svc.sync_from_generator_state(str(tmp_path), state, config_text=current_config)

    new_body = _subscription_body("New Node", "2.2.2.2", "22222222-2222-2222-2222-222222222222")
    monkeypatch.setattr(
        xray_subscriptions,
        "fetch_subscription_body_for_xray",
        lambda url: (new_body, {}, {"fetch_mode": "happ_ua"}),
    )

    restarts: list[str] = []

    def _restart(*, source="api"):
        restarts.append(source)

    def _save(text: str):
        config_path.write_text(text, encoding="utf-8")

    result = svc.refresh_subscription(
        str(tmp_path),
        "xray-example",
        mihomo_config_file=str(config_path),
        restart_xkeen=_restart,
        save_callback=_save,
    )

    assert result["ok"] is True
    assert result["changed"] is True
    assert result["count"] == 1
    assert restarts == ["mihomo-subscription-refresh"]
    written = config_path.read_text(encoding="utf-8")
    assert "New Node" in written
    assert "2.2.2.2" in written
    saved = svc.load_subscription_state(str(tmp_path))
    assert saved["subscriptions"][0]["last_ok"] is True
    assert saved["subscriptions"][0]["last_count"] == 1
    assert "New Node" in saved["generator_state"]["proxies"][0]["yaml"]


def test_refresh_subscription_refuses_to_clobber_manual_active_config(tmp_path, monkeypatch):
    old_body = _subscription_body("Old Node", "1.1.1.1", "11111111-1111-1111-1111-111111111111")
    old_proxies, _ = convert_subscription_text(old_body)
    old_yaml = "\n\n".join(p.yaml.strip() for p in old_proxies)
    state = _state_with_managed_yaml(old_yaml)
    current_config = build_full_config(state)

    config_path = tmp_path / "config.yaml"
    config_path.write_text(current_config, encoding="utf-8")
    svc.sync_from_generator_state(str(tmp_path), state, config_text=current_config)
    config_path.write_text("manual edit\n", encoding="utf-8")

    def _fail_fetch(url):
        raise AssertionError("refresh should stop before fetching")

    monkeypatch.setattr(xray_subscriptions, "fetch_subscription_body_for_xray", _fail_fetch)

    result = svc.refresh_subscription(
        str(tmp_path),
        "xray-example",
        mihomo_config_file=str(config_path),
    )

    assert result["ok"] is False
    assert result["error"] == "active_config_changed"
    assert config_path.read_text(encoding="utf-8") == "manual edit\n"


def test_update_subscription_settings_clamps_interval_and_updates_generator_meta(tmp_path):
    state = _state_with_managed_yaml("- name: Old\n  type: vless\n")
    saved = svc.sync_from_generator_state(str(tmp_path), state, config_text="config")
    old_next = saved["subscriptions"][0]["next_update_ts"]

    updated = svc.update_subscription_settings(
        str(tmp_path),
        "xray-example",
        {"interval_hours": 999},
    )

    assert updated["interval_hours"] == 168
    assert updated["next_update_ts"] != old_next

    saved = svc.load_subscription_state(str(tmp_path))
    assert saved["subscriptions"][0]["interval_hours"] == 168
    proxy_meta = saved["generator_state"]["proxies"][0]["xray_json_subscription"]
    assert proxy_meta["interval_hours"] == 168


def test_delete_generator_subscription_clears_generator_meta(tmp_path):
    state = _state_with_managed_yaml("- name: Old\n  type: vless\n")
    svc.sync_from_generator_state(str(tmp_path), state, config_text="config")

    result = svc.delete_subscription(str(tmp_path), "xray-example")

    assert result["ok"] is True
    assert result["removed_config_blocks"] is False
    saved = svc.load_subscription_state(str(tmp_path))
    assert saved["subscriptions"] == []
    proxy = saved["generator_state"]["proxies"][0]
    assert "xray_json_subscription" not in proxy
    assert "xrayJsonSubscription" not in proxy
    assert "xraySubscription" not in proxy


def test_sync_imported_xray_subscription_stores_config_source(tmp_path):
    proxy_yaml = "- name: Old Node\n  type: vless\n  server: 1.1.1.1\n  port: 443\n"
    config = (
        "proxies:\n"
        "  - name: Old Node\n"
        "    type: vless\n"
        "    server: 1.1.1.1\n"
        "    port: 443\n"
        "proxy-groups:\n"
        "  - name: Заблок. сервисы\n"
        "    type: select\n"
        "    proxies:\n"
        "      - \"Old Node\"\n"
    )

    saved = svc.sync_imported_xray_subscription(
        str(tmp_path),
        url="https://example.test/xray.json",
        config_text=config,
        proxy_yamls=[proxy_yaml],
        groups=["Заблок. сервисы"],
        interval_hours=999,
    )

    assert saved["source"] == "config"
    assert saved["interval_hours"] == 168
    assert saved["proxy_names"] == ["Old Node"]
    assert saved["groups"] == ["Заблок. сервисы"]
    state = svc.load_subscription_state(str(tmp_path))
    assert state["subscriptions"][0]["id"] == saved["id"]
    assert state["last_config_hash"] == svc._hash_text(config)


def test_imported_subscription_connection_options_survive_refresh(tmp_path, monkeypatch):
    old_block = (
        "- name: Old Node\n  type: vless\n  server: old.example\n  port: 443\n"
        "  tls: true\n  client-fingerprint: chrome\n  reality-opts:\n"
        "    public-key: old-key\n    short-id: '1234'\n"
    )
    current = "proxies:\n" + "\n".join("  " + line for line in old_block.splitlines()) + "\n"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(current, encoding="utf-8")
    saved = svc.sync_imported_xray_subscription(
        str(tmp_path),
        url="https://example.test/reality",
        config_text=current,
        proxy_yamls=[old_block],
        connection_options={"fingerprint": "firefox", "x25519": "disable"},
    )
    assert saved["connection_options"] == {"fingerprint": "firefox", "x25519": "disable"}

    new_block = (
        "- name: New Node\n  type: vless\n  server: new.example\n  port: 443\n"
        "  tls: true\n  client-fingerprint: chrome\n  reality-opts:\n"
        "    public-key: new-key\n    short-id: '5678'\n"
    )
    monkeypatch.setattr(xray_subscriptions, "fetch_subscription_body_for_xray", lambda url: ("ignored", {}, {}))
    monkeypatch.setattr(mihomo_xray_json, "convert_subscription_source_text", lambda body, **kwargs: (
        [type("Proxy", (), {"yaml": new_block})()], [], "xray-json",
    ))
    result = svc.refresh_subscription(
        str(tmp_path), saved["id"], mihomo_config_file=str(config_path),
        save_callback=lambda text: config_path.write_text(text, encoding="utf-8"),
    )
    assert result["ok"] is True
    written = config_path.read_text(encoding="utf-8")
    assert "New Node" in written and "Old Node" not in written
    assert "client-fingerprint: firefox" in written
    assert "support-x25519mlkem768: false" in written
    assert "short-id: '5678'" in written


def test_connection_options_leave_non_tls_and_non_reality_nodes_alone():
    options = {"fingerprint": "safari", "x25519": "enable"}
    direct = "- name: Direct\n  type: direct\n"
    tls = "- name: TLS\n  type: trojan\n  tls: true\n"
    assert svc._apply_connection_options_to_proxy_block(direct, options) == direct.strip()
    updated_tls = svc._apply_connection_options_to_proxy_block(tls, options)
    assert "client-fingerprint: safari" in updated_tls
    assert "support-x25519mlkem768" not in updated_tls


def test_connection_options_default_mlkem_only_when_absent():
    block = "- name: Node\n  type: vless\n  tls: true\n  reality-opts:\n    public-key: key\n"
    inherited = {"fingerprint": "", "x25519": "inherit"}
    assert "support-x25519mlkem768: true" in svc._apply_connection_options_to_proxy_block(block, inherited)
    disabled = block + "    support-x25519mlkem768: false\n"
    assert "support-x25519mlkem768: false" in svc._apply_connection_options_to_proxy_block(disabled, inherited)
    assert "support-x25519mlkem768: false" in svc._apply_connection_options_to_proxy_block(block, {"x25519": "disable"})


@pytest.mark.parametrize("protocol", ["trojan", "vmess"])
def test_connection_options_default_mlkem_for_other_reality_protocols(protocol):
    block = f"- name: Node\n  type: {protocol}\n  tls: true\n  reality-opts:\n    public-key: key\n"
    assert "support-x25519mlkem768: true" in svc._apply_connection_options_to_proxy_block(block, {})


@pytest.mark.parametrize("protocol", ['\"vless\"', "'vless'", "vless # comment"])
@pytest.mark.parametrize("reality,mode,expected", [
    ("{public-key: key}", "inherit", True),
    ("{public-key: key, support-x25519mlkem768: false}", "enable", True),
    ("{public-key: key, support-x25519mlkem768: true}", "disable", False),
    ("{public-key: key, support-x25519mlkem768: false}", "inherit", False),
    ("{public-key: 'a,b', short-id: '42'} # comment", "inherit", True),
])
def test_connection_options_apply_to_flow_reality_and_quoted_types(protocol, reality, mode, expected):
    import yaml
    block = f"- name: Node\n  type: {protocol}\n  tls: true\n  reality-opts: {reality}\n"
    result = svc._apply_connection_options_to_proxy_block(block, {"x25519": mode})
    assert yaml.safe_load(result)[0]["reality-opts"]["support-x25519mlkem768"] is expected


def test_connection_options_support_commented_mapping_and_custom_indent():
    import yaml
    block = "- name: Node\n  type: vless # comment\n  reality-opts: # comment\n      public-key: key\n      support-x25519mlkem768: false\n"
    result = svc._apply_connection_options_to_proxy_block(block, {"x25519": "enable"})
    assert yaml.safe_load(result)[0]["reality-opts"]["support-x25519mlkem768"] is True


@pytest.mark.parametrize("reality", [
    'reality-opts:\n    "support-x25519mlkem768": false\n    public-key: key',
    'reality-opts: {public-key: key,}',
    'reality-opts: {\n    public-key: key,\n    short-id: "1234"\n  }',
])
def test_connection_options_accept_yaml_mapping_variants(reality):
    import yaml
    block = f"- name: Node\n  type: vless\n  {reality}\n"
    result = svc._apply_connection_options_to_proxy_block(block, {"x25519": "inherit"})
    value = yaml.safe_load(result)[0]["reality-opts"]["support-x25519mlkem768"]
    assert value is ('false' not in reality)


def test_refresh_mihomo_provider_static_subscription_uses_provider_parser(tmp_path, monkeypatch):
    old_yaml = "- name: Old Node\n  type: vless\n  server: 1.1.1.1\n  port: 443\n"
    config = (
        "proxies:\n"
        "  - name: Old Node\n"
        "    type: vless\n"
        "    server: 1.1.1.1\n"
        "    port: 443\n"
        "proxy-groups:\n"
        "  - name: Auto\n"
        "    type: select\n"
        "    proxies:\n"
        "      - \"Old Node\"\n"
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(config, encoding="utf-8")

    saved = svc.sync_imported_xray_subscription(
        str(tmp_path),
        url="https://provider.example/sub",
        config_text=config,
        proxy_yamls=[old_yaml],
        groups=["Auto"],
        refresh_parser="mihomo-provider",
        tag="mihomo-provider:provider.example",
    )
    assert saved["refresh_parser"] == "mihomo-provider"

    def fake_provider_blocks(url, **kwargs):
        assert url == "https://provider.example/sub"
        return (
            ["- name: New Node\n  type: vless\n  server: 2.2.2.2\n  port: 443\n"],
            [],
        )

    monkeypatch.setattr(svc, "_fetch_mihomo_provider_proxy_blocks", fake_provider_blocks)

    restarts: list[str] = []

    def _restart(*, source="api"):
        restarts.append(source)

    def _save(text: str):
        config_path.write_text(text, encoding="utf-8")

    result = svc.refresh_subscription(
        str(tmp_path),
        saved["id"],
        mihomo_config_file=str(config_path),
        restart_xkeen=_restart,
        save_callback=_save,
    )

    assert result["ok"] is True
    assert result["changed"] is True
    assert restarts == ["mihomo-subscription-refresh"]
    written = config_path.read_text(encoding="utf-8")
    assert "Old Node" not in written
    assert "New Node" in written
    assert "2.2.2.2" in written
    assert '      - "New Node"' in written
    state = svc.load_subscription_state(str(tmp_path))
    sub = state["subscriptions"][0]
    assert sub["refresh_parser"] == "mihomo-provider"
    assert sub["proxy_names"] == ["New Node"]


def test_refresh_config_subscription_supports_share_link_source(tmp_path, monkeypatch):
    old_yaml = "- name: Old Node\n  type: vless\n  server: 1.1.1.1\n  port: 443\n"
    config = (
        "proxies:\n"
        "  - name: Old Node\n"
        "    type: vless\n"
        "    server: 1.1.1.1\n"
        "    port: 443\n"
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(config, encoding="utf-8")
    saved = svc.sync_imported_xray_subscription(
        str(tmp_path),
        url="happ://crypt5/demo-token",
        config_text=config,
        proxy_yamls=[old_yaml],
        groups=[],
        refresh_parser="xray-json",
    )

    link = (
        "vless://22222222-2222-2222-2222-222222222222@new.example:443"
        "?encryption=none&security=tls&type=tcp#New%20Node"
    )
    encoded = base64.b64encode(link.encode("utf-8")).decode("ascii")
    monkeypatch.setattr(
        xray_subscriptions,
        "fetch_subscription_body_for_xray",
        lambda url: (encoded, {}, {"fetch_mode": "happ_hwid"}),
    )

    result = svc.refresh_subscription(
        str(tmp_path),
        saved["id"],
        mihomo_config_file=str(config_path),
        save_callback=lambda text: config_path.write_text(text, encoding="utf-8"),
    )

    assert result["ok"] is True
    assert result["count"] == 1
    written = config_path.read_text(encoding="utf-8")
    assert "Old Node" not in written
    assert "New Node" in written
    assert "new.example" in written


def test_delete_config_subscription_can_detach_without_touching_config(tmp_path):
    proxy_yaml = "- name: Old Node\n  type: vless\n  server: 1.1.1.1\n  port: 443\n"
    config = (
        "proxies:\n"
        "  - name: Old Node\n"
        "    type: vless\n"
        "    server: 1.1.1.1\n"
        "    port: 443\n"
        "proxy-groups:\n"
        "  - name: Заблок. сервисы\n"
        "    type: select\n"
        "    proxies:\n"
        "      - \"Old Node\"\n"
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(config, encoding="utf-8")
    saved = svc.sync_imported_xray_subscription(
        str(tmp_path),
        url="https://example.test/xray.json",
        config_text=config,
        proxy_yamls=[proxy_yaml],
        groups=["Заблок. сервисы"],
        interval_hours=24,
    )

    result = svc.delete_subscription(
        str(tmp_path),
        saved["id"],
        mihomo_config_file=str(config_path),
        remove_config_blocks=False,
    )

    assert result["ok"] is True
    assert result["removed_config_blocks"] is False
    assert config_path.read_text(encoding="utf-8") == config
    assert svc.load_subscription_state(str(tmp_path))["subscriptions"] == []


def test_delete_config_subscription_can_remove_proxy_blocks_from_editor_text(tmp_path):
    proxy_yaml = "- name: Old Node\n  type: vless\n  server: 1.1.1.1\n  port: 443\n"
    config = (
        "proxies:\n"
        "  - name: Old Node\n"
        "    type: vless\n"
        "    server: 1.1.1.1\n"
        "    port: 443\n"
        "\n"
        "  - name: Keep Node\n"
        "    type: vless\n"
        "    server: 2.2.2.2\n"
        "    port: 443\n"
        "proxy-groups:\n"
        "  - name: Заблок. сервисы\n"
        "    type: select\n"
        "    proxies:\n"
        "      - \"Old Node\"\n"
        "      - \"Keep Node\"\n"
    )
    saved = svc.sync_imported_xray_subscription(
        str(tmp_path),
        url="https://example.test/xray.json",
        config_text=config,
        proxy_yamls=[proxy_yaml],
        groups=["Заблок. сервисы"],
        interval_hours=24,
    )

    result = svc.delete_subscription(
        str(tmp_path),
        saved["id"],
        remove_config_blocks=True,
        config_text=config,
    )

    assert result["ok"] is True
    assert result["removed_config_blocks"] is True
    assert result["changed"] is True
    assert "Old Node" not in result["content"]
    assert "Keep Node" in result["content"]
    assert '      - "Keep Node"' in result["content"]
    state = svc.load_subscription_state(str(tmp_path))
    assert state["subscriptions"] == []
    assert state["last_config_hash"] == svc._hash_text(result["content"])


def test_refresh_config_subscription_replaces_imported_proxy_blocks(tmp_path, monkeypatch):
    old_body = _subscription_body("Old Node", "1.1.1.1", "11111111-1111-1111-1111-111111111111")
    old_proxies, _ = convert_subscription_text(old_body)
    old_yaml = "\n\n".join(p.yaml.strip() for p in old_proxies)
    old_name = old_proxies[0].name
    current_config = (
        "proxies:\n"
        + "\n".join("  " + line for line in old_yaml.splitlines())
        + "\nproxy-groups:\n"
        + "  - name: Заблок. сервисы\n"
        + "    type: select\n"
        + "    proxies:\n"
        + f"      - \"{old_name}\"\n"
    )

    config_path = tmp_path / "config.yaml"
    config_path.write_text(current_config, encoding="utf-8")
    saved = svc.sync_imported_xray_subscription(
        str(tmp_path),
        url="https://example.test/xray.json",
        config_text=current_config,
        proxy_yamls=[old_yaml],
        groups=["Заблок. сервисы"],
        interval_hours=24,
    )

    new_body = _subscription_body("New Node", "2.2.2.2", "22222222-2222-2222-2222-222222222222")
    monkeypatch.setattr(
        xray_subscriptions,
        "fetch_subscription_body_for_xray",
        lambda url: (new_body, {}, {"fetch_mode": "happ_ua"}),
    )

    restarts: list[str] = []

    def _restart(*, source="api"):
        restarts.append(source)

    def _save(text: str):
        config_path.write_text(text, encoding="utf-8")

    result = svc.refresh_subscription(
        str(tmp_path),
        saved["id"],
        mihomo_config_file=str(config_path),
        restart_xkeen=_restart,
        save_callback=_save,
    )

    assert result["ok"] is True
    assert result["changed"] is True
    assert restarts == ["mihomo-subscription-refresh"]
    written = config_path.read_text(encoding="utf-8")
    assert "Old Node" not in written
    assert "New Node" in written
    assert "2.2.2.2" in written
    assert '      - "New Node"' in written
    state = svc.load_subscription_state(str(tmp_path))
    sub = state["subscriptions"][0]
    assert sub["source"] == "config"
    assert sub["proxy_names"] == ["New Node"]
    assert "New Node" in sub["managed_yaml"]


@pytest.mark.parametrize('before,after', [([], ['Keep']), (['Before'], ['After']), (['Keep'], [])])
@pytest.mark.parametrize('section_header', ['proxies:', 'proxies: # custom nodes'])
def test_config_subscription_refresh_keeps_its_position(tmp_path, monkeypatch, before, after, section_header):
    old_block = '- name: Old\n  type: direct'
    blocks = [f'- name: {name}\n  type: direct' for name in before] + [old_block] + [
        f'- name: {name}\n  type: direct' for name in after
    ]
    content = ('mixed-port: 7890\nproxy-groups:\n  - name: Main\n    type: select\n'
               '    proxies: [DIRECT, Old]\nrules: []\n# Keep section here\n' + section_header + '\n'
               + '\n'.join('  ' + line for line in '\n'.join(blocks).splitlines()) + '\n')
    config_path = tmp_path / 'config.yaml'
    config_path.write_text(content, encoding='utf-8')
    entry = svc.sync_imported_xray_subscription(
        str(tmp_path), url='https://example.test/xray.json', config_text=content,
        proxy_yamls=[old_block], groups=['Main'],
    )
    body = json.dumps([
        json.loads(_subscription_body(name, 'edge.example.com', '11111111-1111-1111-1111-111111111111'))[0]
        for name in ['New One', 'New Two']
    ])
    monkeypatch.setattr(svc, '_fetch_xray_subscription_body', lambda _url: (body, {}, {}))
    for _ in range(2):
        result = svc.refresh_subscription(str(tmp_path), entry['id'], mihomo_config_file=str(config_path), restart=False)
        assert result['ok'] is True
        written = config_path.read_text(encoding='utf-8')
        parsed = yaml.safe_load(written)
        assert [proxy['name'] for proxy in parsed['proxies']] == before + ['New One', 'New Two'] + after
        assert parsed['proxy-groups'][0]['proxies'] == ['DIRECT', 'New One', 'New Two']
        assert written.index('rules:') < written.index('\nproxies:')
        assert '# Keep section here' in written


def _state_with_two_managed_subscriptions(first_yaml: str, second_yaml: str):
    return {
        "profile": "router_custom",
        "subscriptions": [],
        "defaultGroups": ["Заблок. сервисы"],
        "enabledRuleGroups": ["Blocked"],
        "proxies": [
            {
                "kind": "yaml",
                "yaml": first_yaml,
                "tags": ["xray-sub:one.test"],
                "xray_json_subscription": {
                    "id": "sub-one",
                    "url": "https://one.test/xray.json",
                    "tag": "xray-sub:one.test",
                    "enabled": True,
                    "interval_hours": 24,
                },
            },
            {
                "kind": "yaml",
                "yaml": second_yaml,
                "tags": ["xray-sub:two.test"],
                "xray_json_subscription": {
                    "id": "sub-two",
                    "url": "https://two.test/xray.json",
                    "tag": "xray-sub:two.test",
                    "enabled": True,
                    "interval_hours": 24,
                },
            },
        ],
    }


def _prepare_two_subscriptions(tmp_path, monkeypatch):
    """Two managed subscriptions with a provider that always returns fresh nodes."""

    def _yaml_for(remarks: str, address: str, uuid: str) -> str:
        proxies, _ = convert_subscription_text(_subscription_body(remarks, address, uuid))
        return "\n\n".join(p.yaml.strip() for p in proxies)

    state = _state_with_two_managed_subscriptions(
        _yaml_for("Old One", "1.1.1.1", "11111111-1111-1111-1111-111111111111"),
        _yaml_for("Old Two", "3.3.3.3", "33333333-3333-3333-3333-333333333333"),
    )
    current_config = build_full_config(state)

    config_path = tmp_path / "config.yaml"
    config_path.write_text(current_config, encoding="utf-8")
    svc.sync_from_generator_state(str(tmp_path), state, config_text=current_config)

    bodies = {
        "https://one.test/xray.json": _subscription_body(
            "New One", "2.2.2.2", "22222222-2222-2222-2222-222222222222"
        ),
        "https://two.test/xray.json": _subscription_body(
            "New Two", "4.4.4.4", "44444444-4444-4444-4444-444444444444"
        ),
    }
    monkeypatch.setattr(
        xray_subscriptions,
        "fetch_subscription_body_for_xray",
        lambda url: (bodies[url], {}, {"fetch_mode": "happ_ua"}),
    )

    def _save(text: str):
        config_path.write_text(text, encoding="utf-8")

    return config_path, _save


def _set_due_offsets(tmp_path, offsets):
    import time

    now_ts = time.time()
    state = svc.load_subscription_state(str(tmp_path))
    for item in state["subscriptions"]:
        item["next_update_ts"] = now_ts + offsets[item["id"]]
    svc._write_state(str(tmp_path), state)


@pytest.mark.parametrize("source", ["config", "generator"])
@pytest.mark.parametrize("outcome", ["reload", "rejected", "unreachable", "restart-failed"])
def test_refresh_hot_apply_and_failure_recovery(tmp_path, monkeypatch, source, outcome):
    from services.mihomo_clash_client import MihomoClashClient, MihomoClashClientError

    old = convert_subscription_text(_subscription_body("Old", "old.example", "11111111-1111-1111-1111-111111111111"))[0][0]
    state = _state_with_managed_yaml(old.yaml)
    if source == "generator":
        content = build_full_config(state)
        svc.sync_from_generator_state(str(tmp_path), state, config_text=content)
        sub_id = "xray-example"
    else:
        content = "external-controller: 127.0.0.1:9090\nproxies:\n" + "\n".join("  " + line for line in old.yaml.splitlines()) + "\n"
        sub_id = svc.sync_imported_xray_subscription(
            str(tmp_path), url="https://example.test/xray.json", config_text=content,
            proxy_yamls=[old.yaml], groups=[],
        )["id"]
    path = tmp_path / "config.yaml"
    path.write_text(content, encoding="utf-8")
    # Exercise the same API path for generated and imported configs.
    from types import SimpleNamespace
    from services import mihomo_clash_target
    from services.mihomo_clash_target import MihomoClashTarget
    monkeypatch.setattr(mihomo_clash_target, "discover_mihomo_clash_target", lambda *args: SimpleNamespace(
        target=MihomoClashTarget(transport="tcp", port=9090, loopback_host="127.0.0.1"),
    ))
    body = _subscription_body("New", "new.example", "22222222-2222-2222-2222-222222222222")
    monkeypatch.setattr(xray_subscriptions, "fetch_subscription_body_for_xray", lambda url: (body, {}, {}))
    reloads, restarts = [], []

    def reload(_self, text):
        reloads.append(text)
        if outcome != "reload":
            raise MihomoClashClientError("upstream_http_error" if outcome == "rejected" else "upstream_unreachable",
                                         "safe error", upstream_status=400 if outcome == "rejected" else None)

    def restart(**kwargs):
        restarts.append(kwargs)
        return outcome != "restart-failed"

    monkeypatch.setattr(MihomoClashClient, "reload_config", reload)
    monkeypatch.setattr(MihomoClashClient, "reload_config_file", lambda self, path: reload(self, Path(path).read_text(encoding="utf-8")))
    result = svc.refresh_subscription(str(tmp_path), sub_id, mihomo_config_file=str(path), restart_xkeen=restart)
    assert len(reloads) == 1 and "new.example" in reloads[0]
    if outcome in {"rejected", "restart-failed"}:
        assert result["ok"] is False
        assert path.read_text(encoding="utf-8") == content
        saved = svc.load_subscription_state(str(tmp_path))
        assert saved["subscriptions"][0]["last_ok"] is False
        assert saved["last_config_hash"] == svc._hash_text(content)
    else:
        assert result["ok"] is True
        assert result["hot_applied"] is (outcome == "reload")
        assert result["restarted"] is (outcome == "unreachable")
    assert len(restarts) == int(outcome in {"unreachable", "restart-failed"})


@pytest.mark.parametrize("rejected", [False, True])
def test_batch_reloads_once_or_restores_all_subscriptions(tmp_path, monkeypatch, rejected):
    config_path, save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": -10, "sub-two": -10})
    original = config_path.read_text(encoding="utf-8")
    reloads = []

    def apply(path, restart, **kwargs):
        reloads.append(config_path.read_text(encoding="utf-8"))
        if rejected:
            raise RuntimeError("mihomo_config_rejected")
        return {"restarted": False, "hot_applied": True, "apply_method": "mihomo-api"}

    monkeypatch.setattr(svc, "_apply_or_restart", apply)
    results = svc.refresh_due_subscriptions(
        str(tmp_path), mihomo_config_file=str(config_path), save_callback=save,
        restart_xkeen=lambda **kwargs: pytest.fail("must not restart"),
    )
    assert len(reloads) == 1
    assert "New One" in reloads[0] and "New Two" in reloads[0]
    assert all(item["ok"] is not rejected for item in results)
    assert all(item.get("hot_applied", False) is not rejected for item in results)
    if rejected:
        assert config_path.read_text(encoding="utf-8") == original
        restored = svc.load_subscription_state(str(tmp_path))
        assert restored["last_config_hash"] == svc._hash_text(original)
        assert all(not item["last_ok"] for item in restored["subscriptions"])


def test_refresh_due_subscriptions_restarts_once_for_whole_batch(tmp_path, monkeypatch):
    config_path, save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": -10, "sub-two": -10})

    restarts: list[str] = []

    def _restart(*, source="api"):
        restarts.append(source)

    results = svc.refresh_due_subscriptions(
        str(tmp_path),
        mihomo_config_file=str(config_path),
        restart_xkeen=_restart,
        restart=True,
        save_callback=save,
    )

    assert sorted(item["id"] for item in results) == ["sub-one", "sub-two"]
    assert all(item["ok"] for item in results)
    assert all(item["changed"] for item in results)
    assert all(item["restarted"] for item in results)
    assert restarts == ["mihomo-subscriptions-batch"]

    written = config_path.read_text(encoding="utf-8")
    assert "New One" in written
    assert "New Two" in written


def test_refresh_due_subscriptions_pulls_almost_due_into_same_batch(tmp_path, monkeypatch):
    config_path, save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": -10, "sub-two": 180})

    restarts: list[str] = []

    def _restart(*, source="api"):
        restarts.append(source)

    results = svc.refresh_due_subscriptions(
        str(tmp_path),
        mihomo_config_file=str(config_path),
        restart_xkeen=_restart,
        restart=True,
        save_callback=save,
    )

    assert sorted(item["id"] for item in results) == ["sub-one", "sub-two"]
    assert len(restarts) == 1

    # Both schedules are now anchored to the same refresh, so the next tick
    # keeps them in one batch without any look-ahead.
    saved = svc.load_subscription_state(str(tmp_path))
    next_ts = [item["next_update_ts"] for item in saved["subscriptions"]]
    assert max(next_ts) - min(next_ts) < 5


def test_refresh_due_subscriptions_skips_when_only_future_subscriptions_exist(tmp_path, monkeypatch):
    config_path, save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": 120, "sub-two": 180})
    before = config_path.read_text(encoding="utf-8")

    restarts: list[str] = []

    results = svc.refresh_due_subscriptions(
        str(tmp_path),
        mihomo_config_file=str(config_path),
        restart_xkeen=lambda **kwargs: restarts.append(kwargs),
        restart=True,
        save_callback=save,
    )

    assert results == []
    assert restarts == []
    assert config_path.read_text(encoding="utf-8") == before


def test_refresh_due_subscriptions_does_not_restart_when_nothing_changed(tmp_path, monkeypatch):
    config_path, save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": -10, "sub-two": -10})

    restarts: list[str] = []

    def _restart(*, source="api"):
        restarts.append(source)

    svc.refresh_due_subscriptions(
        str(tmp_path),
        mihomo_config_file=str(config_path),
        restart_xkeen=_restart,
        restart=True,
        save_callback=save,
    )
    assert len(restarts) == 1

    restarts.clear()
    _set_due_offsets(tmp_path, {"sub-one": -10, "sub-two": -10})
    results = svc.refresh_due_subscriptions(
        str(tmp_path),
        mihomo_config_file=str(config_path),
        restart_xkeen=_restart,
        restart=True,
        save_callback=save,
    )

    assert all(item["ok"] for item in results)
    assert not any(item["changed"] for item in results)
    assert restarts == []


def test_refresh_due_subscriptions_batch_can_be_disabled(tmp_path, monkeypatch):
    config_path, save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": -10, "sub-two": -10})
    monkeypatch.setenv("XKEEN_MIHOMO_SUBSCRIPTIONS_RESTART_BATCH", "0")

    restarts: list[str] = []

    def _restart(*, source="api"):
        restarts.append(source)

    results = svc.refresh_due_subscriptions(
        str(tmp_path),
        mihomo_config_file=str(config_path),
        restart_xkeen=_restart,
        restart=True,
        save_callback=save,
    )

    assert all(item["restarted"] for item in results)
    assert restarts == ["mihomo-subscription-refresh"] * 2


def test_refresh_due_subscriptions_lookahead_can_be_disabled(tmp_path, monkeypatch):
    config_path, save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": -10, "sub-two": 180})
    monkeypatch.setenv("XKEEN_MIHOMO_SUBSCRIPTIONS_LOOKAHEAD_SEC", "0")

    results = svc.refresh_due_subscriptions(
        str(tmp_path),
        mihomo_config_file=str(config_path),
        restart_xkeen=lambda **_kwargs: None,
        restart=True,
        save_callback=save,
    )

    assert [item["id"] for item in results] == ["sub-one"]


def _due_moments(tmp_path):
    state = svc.load_subscription_state(str(tmp_path))
    return {item["id"]: item["next_update_ts"] for item in state["subscriptions"]}


def test_align_schedule_brings_every_subscription_to_one_moment(tmp_path, monkeypatch):
    """Выравнивание правит только расписание: ни сети, ни перезаписи конфига."""
    config_path, _save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": 1800, "sub-two": 20000})
    config_before = config_path.read_text(encoding="utf-8")

    def _no_network(*_args, **_kwargs):
        raise AssertionError("выравнивание не должно скачивать подписки")

    monkeypatch.setattr(xray_subscriptions, "fetch_subscription_body_for_xray", _no_network)

    plan = svc.apply_schedule_alignment(str(tmp_path))

    assert plan["total"] == 2
    assert plan["moved"] == 1
    assert set(_due_moments(tmp_path).values()) == {plan["anchor_ts"]}
    assert config_path.read_text(encoding="utf-8") == config_before


def test_align_schedule_keeps_the_generator_snapshot(tmp_path, monkeypatch):
    """Состояние Mihomo хранит не только список — потерять остальное нельзя."""
    _config_path, _save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": 1800, "sub-two": 20000})
    before = svc.load_subscription_state(str(tmp_path))

    svc.apply_schedule_alignment(str(tmp_path))
    after = svc.load_subscription_state(str(tmp_path))

    assert after["generator_state"] == before["generator_state"]
    assert after["last_config_hash"] == before["last_config_hash"]
    assert after["last_synced_ts"] == before["last_synced_ts"]


def test_align_schedule_dry_run_leaves_the_state_alone(tmp_path, monkeypatch):
    _config_path, _save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": 1800, "sub-two": 20000})
    before = _due_moments(tmp_path)

    plan = svc.plan_schedule_alignment(str(tmp_path))

    assert plan["moved"] == 1
    assert _due_moments(tmp_path) == before


def test_aligned_subscriptions_refresh_as_a_single_batch(tmp_path, monkeypatch):
    """Ради этого всё и затевалось: одна пачка и один перезапуск ядра."""
    config_path, save = _prepare_two_subscriptions(tmp_path, monkeypatch)
    _set_due_offsets(tmp_path, {"sub-one": 1800, "sub-two": 20000})

    plan = svc.apply_schedule_alignment(str(tmp_path))
    monkeypatch.setattr(svc, "_now", lambda: plan["anchor_ts"] + 1)

    restarts: list[str] = []

    def _restart(*, source="api"):
        restarts.append(source)

    results = svc.refresh_due_subscriptions(
        str(tmp_path),
        mihomo_config_file=str(config_path),
        restart_xkeen=_restart,
        restart=True,
        save_callback=save,
    )

    assert sorted(item["id"] for item in results) == ["sub-one", "sub-two"]
    assert restarts == ["mihomo-subscriptions-batch"]
