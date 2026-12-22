import json
from types import SimpleNamespace

import pytest
import yaml

from services import mihomo_profile_subscriptions as profiles
from services import mihomo_runtime as runtime
from services.mihomo_xray_profile import ApproximateProfileRequired, convert_xray_profile


def _vless(tag):
    return {
        "tag": tag, "protocol": "vless",
        "settings": {"vnext": [{
            "address": "example.net", "port": 443,
            "users": [{"id": "11111111-1111-1111-1111-111111111111", "encryption": "none"}],
        }]},
    }


def test_xray_profile_keeps_chain_fallback_and_rule_order():
    main, reserve, entry = (_vless(tag) for tag in ("main", "reserve", "entry"))
    main["streamSettings"] = {"sockopt": {"dialerProxy": "entry"}}
    source = {
        "remarks": "Full route", "outbounds": [main, reserve, entry, {"tag": "direct", "protocol": "freedom"}],
        "routing": {
            "rules": [
                {"type": "field", "ip": ["10.1.0.0/16"], "outboundTag": "direct"},
                {"type": "field", "network": "udp", "port": 53, "outboundTag": "direct"},
                {"type": "field", "domain": ["domain:example.net", "full:test.example"], "balancerTag": "auto"},
                {"type": "field", "network": "tcp,udp", "balancerTag": "auto"},
            ],
            "balancers": [{"tag": "auto", "selector": ["main"], "fallbackTag": "reserve",
                           "strategy": {"type": "roundRobin"}}],
        },
    }
    content, name, warnings = convert_xray_profile(json.dumps([source]), {"mixed-port": 1080})
    cfg = yaml.safe_load(content)

    assert name == "Full route"
    assert not warnings
    assert cfg["mixed-port"] == 1080
    assert next(proxy for proxy in cfg["proxies"] if proxy["name"] == "Xray main")["dialer-proxy"] == "Xray entry"
    assert [(g["type"], g["proxies"]) for g in cfg["proxy-groups"]] == [("fallback", ["Xray main", "Xray reserve"])]
    assert cfg["rules"] == [
        "IP-CIDR,10.1.0.0/16,DIRECT,no-resolve",
        "AND,((NETWORK,udp),(DST-PORT,53)),DIRECT",
        "OR,((DOMAIN-SUFFIX,example.net),(DOMAIN,test.example)),Xray auto",
        "MATCH,Xray auto",
    ]


def test_xray_profile_rejects_unmapped_rule_unless_approximation_is_enabled():
    source = {"outbounds": [_vless("a")], "routing": {"rules": [
        {"protocol": ["bittorrent"], "outboundTag": "a"},
    ]}}
    body = json.dumps(source)
    with pytest.raises(ApproximateProfileRequired, match="protocol"):
        convert_xray_profile(body, {})
    content, _, warnings = convert_xray_profile(body, {}, allow_approximate=True)
    assert yaml.safe_load(content)["rules"] == ["MATCH,Xray a"]
    assert "protocol" in warnings[0]


def test_profile_conversion_preserves_unquoted_mihomo_process_mode(monkeypatch):
    source = json.dumps({"outbounds": [_vless("main")]})
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", lambda *args, **kwargs: (source, {}))
    entry = {"url": "https://provider.example/sub", "format": "auto", "user_agent": "INCY"}
    converted, meta = profiles._prepare(entry, base="find-process-mode: off\ndns: {enable: false}\n")
    config = yaml.safe_load(converted)
    assert config["find-process-mode"] == "off"
    assert config["dns"]["enable"] is False
    assert meta["format"] == "xray"


def test_profile_import_distinguishes_a_format_mismatch_from_empty_source(monkeypatch):
    source = json.dumps({"outbounds": [_vless("main")]})
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", lambda *args, **kwargs: (source, {}))
    entry = {"url": "https://provider.example/sub", "format": "mihomo", "user_agent": "INCY"}
    with pytest.raises(profiles.ProfileImportError) as response:
        profiles._prepare(entry, base="")
    assert response.value.code == "profile_received_xray"
    assert response.value.field == "format"
    assert "User-Agent" in response.value.hint


def test_xray_profile_rejects_dialer_cycle():
    outbound = _vless("main")
    outbound["streamSettings"] = {"sockopt": {"dialerProxy": "main"}}
    with pytest.raises(ValueError, match="Циклическая"):
        convert_xray_profile(json.dumps({"outbounds": [outbound]}), {})


@pytest.fixture
def managed(tmp_path, monkeypatch):
    for attr, path in {
        "MIHOMO_ROOT": tmp_path, "CONFIG_PATH": tmp_path / "config.yaml",
        "PROFILES_DIR": tmp_path / "profiles", "BACKUP_DIR": tmp_path / "backup",
    }.items():
        monkeypatch.setattr(runtime, attr, path)
    monkeypatch.setattr(profiles, "_validate", lambda content: yaml.safe_load(content))
    data = {"url": "https://provider.example/sub", "format": "auto", "auto_update": True}
    original = "mixed-port: 1080\nproxies: [{name: A, type: direct}]\nrules: ['MATCH,A']\n"
    source = {"content": original, "meta": {"profile_update_interval": "12", "validators": {"etag": "v1"}}}
    requests = []

    def fetch(url, *, validators, **kwargs):
        requests.append(validators)
        return source["content"], source["meta"]

    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
    info = profiles.create(str(tmp_path), "remote", data, base="")
    assert info["interval_hours"] == 12
    assert "url" not in profiles.list_metadata(str(tmp_path))["remote.yaml"]
    return tmp_path, runtime.PROFILES_DIR / "remote.yaml", source, requests


def test_happ_user_agent_is_sent_for_import_and_refresh(managed, monkeypatch):
    from services import mihomo_hwid_sub

    root, _, source, _ = managed
    agent = "Happ/Test/Android"
    monkeypatch.setenv("XKEEN_MIHOMO_HWID_HAPP_USER_AGENT", agent)
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", mihomo_hwid_sub.fetch_mihomo_profile_source)
    sent = []

    def fetch(url, *, headers, **kwargs):
        sent.append(headers)
        return source["content"], source["meta"]

    monkeypatch.setattr(mihomo_hwid_sub, "_fetch_provider_subscription_text", fetch)
    profiles.create(str(root), "happ-test", {
        "url": "https://provider.example/sub",
        "user_agent_preset": "happ",
        "auto_update": True,
    }, base="")
    result = profiles.refresh(str(root), "happ-test.yaml", config_file=str(runtime.CONFIG_PATH))

    assert result["ok"]
    assert [headers["User-Agent"] for headers in sent] == [agent, agent]
    assert all("X-HWID" not in headers for headers in sent)


def test_due_update_preserves_ports_and_respects_local_edits(managed):
    root, path, source, requests = managed
    profiles.refresh_due(str(root), config_file=str(runtime.CONFIG_PATH))
    assert len(requests) == 1
    source["content"] = "mixed-port: 9999\nproxies: [{name: B, type: direct}]\nrules: ['MATCH,B']\n"
    result = profiles.refresh(str(root), path.name, config_file=str(runtime.CONFIG_PATH))
    assert result["ok"] and result["changed"] and not result["hot_applied"]
    assert requests[-1] == {"etag": "v1"}
    cfg = yaml.safe_load(path.read_text())
    assert cfg["mixed-port"] == 1080
    assert cfg["rules"] == ["MATCH,B"]
    assert len(list(runtime.BACKUP_DIR.glob("remote_*.yaml"))) == 1
    local = path.read_text() + "# local changes\n"
    path.write_text(local)
    result = profiles.refresh(str(root), path.name, config_file=str(runtime.CONFIG_PATH))
    assert not result["ok"]
    assert "вручную" in result["last_error"]
    assert path.read_text() == local


@pytest.mark.parametrize("dns_ok", [True, False])
def test_active_refresh_respects_profile_dns_transaction(managed, monkeypatch, dns_ok):
    from services import mihomo_clash_client, mihomo_clash_target, mihomo_dns

    root, _, source, _ = managed
    source["content"] += "dns:\n  enable: true\n  nameserver: [https://8.8.4.4/dns-query]\n"
    info = profiles.create(str(root), "provider-dns", {
        "url": "https://provider.example/sub", "auto_update": True,
    }, base="")
    assert info["has_dns"] is True
    path = runtime.PROFILES_DIR / "provider-dns.yaml"
    original = path.read_text(encoding="utf-8")
    activated = mihomo_dns._with_dns_listener(original, "redir-host")
    path.write_text(activated, encoding="utf-8")
    mihomo_dns.update_profile_dns_snapshot(original, activated, config_file=str(path), ui_state_dir=str(root))
    dns_state = mihomo_dns._load_state(str(root), str(path))
    dns_state.update(from_profile=True, enabled=True)
    mihomo_dns._save_state(str(root), str(path), dns_state)
    monkeypatch.setattr(mihomo_clash_target, "discover_mihomo_clash_target", lambda *args: SimpleNamespace(target="test"))
    reloaded = []
    monkeypatch.setattr(mihomo_clash_client, "MihomoClashClient", lambda _target: SimpleNamespace(
        reload_config_file=lambda config: reloaded.append(config)))
    monkeypatch.setattr(mihomo_dns, "_dns_probe", lambda **_kwargs: {"ok": dns_ok})

    source["content"] = original.replace("MATCH,A", "MATCH,DIRECT").replace("8.8.4.4", "9.9.9.9")
    result = profiles.refresh(str(root), path.name, config_file=str(path))

    applied = path.read_text(encoding="utf-8")
    if not dns_ok:
        assert not result["ok"] and not result["changed"]
        assert "DNS профиля не ответил" in result["last_error"]
        assert applied == activated
        assert reloaded == [str(path), str(path)]
        return
    assert result["ok"] and result["hot_applied"]
    config = yaml.safe_load(applied)
    assert config["dns"]["listen"] == "0.0.0.0:53"
    assert config["dns"]["nameserver"] == ["https://9.9.9.9/dns-query"]
    assert config["rules"] == ["MATCH,DIRECT"]
    assert reloaded == [str(path)]
    restored = mihomo_dns.profile_dns_original(applied, config_file=str(path), ui_state_dir=str(root))
    assert restored == source["content"]


def test_active_rejection_restores_disk_and_running_config(managed, monkeypatch):
    from services import mihomo_clash_client, mihomo_clash_target

    root, path, source, _ = managed
    original = path.read_text()
    source["content"] = original.replace("name: A", "name: B").replace("MATCH,A", "MATCH,B")
    monkeypatch.setattr(mihomo_clash_target, "discover_mihomo_clash_target", lambda *args: SimpleNamespace(target="test"))
    applied = []

    class Client:
        def __init__(self, target):
            pass

        def reload_config_file(self, config):
            applied.append(path.read_text())
            if len(applied) == 1:
                raise RuntimeError("core rejected")

    monkeypatch.setattr(mihomo_clash_client, "MihomoClashClient", Client)
    result = profiles.refresh(str(root), path.name, config_file=str(path))
    assert not result["ok"] and not result["changed"]
    assert "восстановлена" in result["last_error"]
    assert applied == [source["content"], original]
    assert path.read_text() == original


def test_own_rules_keep_order_and_block_update_until_rebound(managed):
    root, path, source, requests = managed
    options = {"config_file": str(runtime.CONFIG_PATH)}
    source["content"] = (
        "mixed-port: 1080\nfind-process-mode: off\n"
        "proxies: [{name: A, type: direct}]\n"
        "rules: ['DOMAIN-SUFFIX,lan,DIRECT', 'DOMAIN,provider.example,A', 'MATCH,DIRECT']\n"
    )
    assert profiles.refresh(root, path.name, **options)["ok"]
    initial = profiles.own_rules(root, path.name, **options)
    items = [
        {"type": "DOMAIN", "value": "one.example", "target": "REJECT"},
        {"type": "DOMAIN", "value": "two.example", "target": "A"},
        {"type": "DOMAIN", "value": "late.example", "target": "REJECT", "placement": "before-final"},
    ]
    saved = profiles.own_rules(root, path.name, {"revision": initial["revision"], "rules": items}, **options)
    active = path.read_text(encoding="utf-8")
    assert "find-process-mode: off\n" in active
    assert yaml.safe_load(active)["rules"] == [
        "DOMAIN-SUFFIX,lan,DIRECT", "DOMAIN,one.example,REJECT", "DOMAIN,two.example,A",
        "DOMAIN,provider.example,A", "DOMAIN,late.example,REJECT", "MATCH,DIRECT",
    ]
    source["content"] = source["content"].replace("name: A", "name: B").replace("provider.example,A", "provider.example,B")
    result = profiles.refresh(root, path.name, **options)
    assert not result["ok"] and not result["changed"]
    assert path.read_text(encoding="utf-8") == active
    loaded = profiles.own_rules(root, path.name, **options)
    assert loaded["rules"] == saved["rules"]
    assert loaded["conflict"]["id"] == saved["rules"][1]["id"]
    assert "B" in loaded["conflict"]["targets"]

    draft = {"revision": loaded["revision"], "rules": loaded["rules"], "retry_update": True}
    draft["rules"][1]["enabled"] = False
    with pytest.raises(profiles.SourceError) as error:
        profiles.own_rules(root, path.name, draft, **options)
    assert error.value.code == "own_rule_disable_confirmation"
    draft["rules"][1].update(enabled=True, target="B")
    rebound = profiles.own_rules(root, path.name, draft, **options)
    assert rebound["hot_applied"] is False and rebound["changed"]
    assert requests[-1] is None
    assert [item["id"] for item in rebound["rules"]] == [item["id"] for item in saved["rules"]]
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["rules"] == [
        "DOMAIN-SUFFIX,lan,DIRECT", "DOMAIN,one.example,REJECT", "DOMAIN,two.example,B",
        "DOMAIN,provider.example,B", "DOMAIN,late.example,REJECT", "MATCH,DIRECT",
    ]


def test_own_rules_restore_and_local_copy(managed, monkeypatch):
    root, path, _, _ = managed
    options = {"config_file": str(runtime.CONFIG_PATH)}
    initial = profiles.own_rules(root, path.name, **options)
    items = [{"type": "DOMAIN", "value": "test.example", "target": "REJECT", "override_local": True}]
    saved = profiles.own_rules(root, path.name, {"revision": initial["revision"], "rules": items}, **options)
    backup = runtime.create_backup_for_profile(path)
    original = path.read_text(encoding="utf-8")
    manual = original.replace('"MATCH,A"', '"DOMAIN,manual.example,DIRECT", "MATCH,A"') + "# manual change\n"
    path.write_text(manual, encoding="utf-8")
    view = profiles.own_rules(root, path.name, **options)
    assert view["rules"] == saved["rules"] and view["profile_changed"]
    view["rules"].append({"type": "DOMAIN", "value": "new.example", "target": "REJECT"})
    modified = profiles.own_rules(root, path.name, view, **options)
    assert modified["changed"]
    assert "DOMAIN,manual.example,DIRECT" in yaml.safe_load(path.read_text(encoding="utf-8"))["rules"]
    assert not profiles.refresh(root, path.name, **options)["ok"]
    profiles.copy_as_local(path.name, "copy")
    assert (path.parent / "copy.yaml").read_text(encoding="utf-8") == path.read_text(encoding="utf-8")
    assert profiles.own_rules(root, "copy", **options)["rules"] == modified["rules"]

    monkeypatch.setattr(runtime, "_active_profile_path", lambda: path)
    profiles.restore_backup(root, backup.filename, config_file=str(path))
    assert path.read_text(encoding="utf-8") == original
    assert profiles.own_rules(root, path.name, **options)["rules"] == saved["rules"]
    assert profiles.refresh(root, path.name, **options)["ok"]


def test_own_rules_survive_managed_dns_and_local_copy(managed, monkeypatch):
    from services import mihomo_clash_client, mihomo_clash_target, mihomo_dns, mihomo_own_rules

    root, path, source, _ = managed
    provider = "xk-managed-d2f94cbc77ac77d4"
    provider_path = root / "proxy_providers" / "xkeen" / f"{provider}.yaml"
    provider_path.parent.mkdir(parents=True)
    provider_path.write_text("proxies: [{name: B, type: direct}]\n", encoding="utf-8")
    source["content"] += (
        "proxy-groups: [{name: Services, type: select, proxies: [A]}]\n"
        f"proxy-providers: {{{provider}: {{type: file, path: ./proxy_providers/xkeen/{provider}.yaml}}}}\n"
    )
    inactive = {"config_file": str(runtime.CONFIG_PATH)}
    assert profiles.refresh(root, path.name, **inactive)["ok"]
    monkeypatch.setattr(mihomo_own_rules, "smart_supported", lambda _: True)
    before = profiles.own_rules(root, path.name, **inactive)
    saved = profiles.own_rules(root, path.name, {"revision": before["revision"], "rules": [
        {"type": "PROXY-GROUP", "value": "Smart VPN", "target": "Services", "nodes": ["A", "B"]},
        {"type": "PROXY-PROVIDER", "value": provider, "exclude-filter": "^(?:FREE WhatsApp & Telegram)$"},
    ]}, **inactive)
    original = path.read_text(encoding="utf-8")
    active = {"config_file": str(path)}
    applied, _ = mihomo_dns.build_enabled_config(original, "Services", dns_selector=True)
    path.write_text(applied, encoding="utf-8")
    mihomo_dns._save_state(str(root), str(path), {"enabled": True})
    mihomo_dns.update_profile_dns_snapshot(original, applied, ui_state_dir=str(root), **active)
    monkeypatch.setattr(mihomo_clash_target, "discover_mihomo_clash_target", lambda *args: SimpleNamespace(target="test"))
    monkeypatch.setattr(mihomo_clash_client, "MihomoClashClient", lambda _: SimpleNamespace(reload_config_file=lambda _: None))
    verified = []
    monkeypatch.setattr(mihomo_dns, "check_profile_dns_after_reload", verified.append)

    view = profiles.own_rules(root, path.name, **active)
    assert view["rules"] == saved["rules"]
    view["rules"][0]["interval"] = 450
    updated = profiles.own_rules(root, path.name, view, **active)
    current = path.read_text(encoding="utf-8")
    assert updated["hot_applied"] and verified
    assert yaml.safe_load(current)["dns"] == yaml.safe_load(applied)["dns"]
    assert mihomo_dns.MANAGED_BEGIN in current
    restored = mihomo_dns.profile_dns_original(current, ui_state_dir=str(root), include_managed=True, **active)
    config = yaml.safe_load(restored)
    assert "dns" not in config
    assert mihomo_dns.DNS_SELECTOR_NAME not in [group["name"] for group in config["proxy-groups"]]
    assert config["proxy-groups"][-1]["interval"] == 450
    assert mihomo_own_rules.read_profile(path, restored)[1] == updated["rules"]

    edited = current.replace("^(?:FREE WhatsApp & Telegram)$", "^(?:Other)$")
    path.write_text(edited, encoding="utf-8")
    assert profiles.own_rules(root, path.name, **active)["rules"][1]["exclude-filter"] == "^(?:Other)$"
    profiles.copy_as_local(path.name, "copy")
    copy_path = path.with_name("copy.yaml")
    copied = profiles.own_rules(root, "copy", **active)
    assert copied["rules"] == profiles.own_rules(root, path.name, **active)["rules"]
    assert yaml.safe_load(copy_path.read_text(encoding="utf-8"))["proxy-providers"][provider]["type"] == "inline"


def test_own_rules_accept_manual_smart_group_removal(managed, monkeypatch):
    from services import mihomo_own_rules

    root, path, source, _ = managed
    source["content"] = (
        "mode: rule\n"
        "proxies: [{name: A, type: direct}]\n"
        "proxy-groups: [{name: Services, type: select, proxies: [A]}]\n"
        "rules: ['MATCH,Services']\n"
    )
    options = {"config_file": str(runtime.CONFIG_PATH)}
    assert profiles.refresh(root, path.name, **options)["ok"]
    monkeypatch.setattr(mihomo_own_rules, "smart_supported", lambda _: True)
    initial = profiles.own_rules(root, path.name, **options)
    profiles.own_rules(root, path.name, {"revision": initial["revision"], "rules": [
        {"type": "PROXY-GROUP", "value": "Smart VPN", "target": "Services", "nodes": ["A"]},
    ]}, **options)
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    config["proxy-groups"] = [group for group in config["proxy-groups"] if group["name"] != "Smart VPN"]
    path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")

    view = profiles.own_rules(root, path.name, **options)
    assert view["rules"] == []
    assert not view["profile_changed"]
    assert all(group["name"] != "Smart VPN" for group in config.get("proxy-groups") or [])

    updated = profiles.own_rules(root, path.name, {
        "revision": view["revision"],
        "rules": [{"type": "DOMAIN", "value": "manual.example", "target": "REJECT"}],
    }, **options)
    assert updated["changed"]
    current = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "DOMAIN,manual.example,REJECT" in current["rules"]
    assert all(group["name"] != "Smart VPN" for group in current.get("proxy-groups") or [])
    assert all("Smart VPN" not in (group.get("proxies") or []) for group in current.get("proxy-groups") or [])
    assert profiles.refresh(root, path.name, **options)["ok"]


def test_template_conflict_saves_rebinding_until_template_is_applied(managed):
    root, path, _, _ = managed
    options = {"config_file": str(path)}
    initial = profiles.own_rules(root, path.name, **options)
    rules = [{"type": "DOMAIN", "value": "test.example", "target": "A"}]
    # Edit while the profile is inactive.
    profiles.own_rules(root, path.name, {"revision": initial["revision"], "rules": rules},
                       config_file=str(runtime.CONFIG_PATH))
    original = path.read_text(encoding="utf-8")
    candidate = "mixed-port: 1080\nproxies: [{name: B, type: direct}]\nrules: ['MATCH,DIRECT']\n"
    save = lambda text: path.write_text(text, encoding="utf-8")
    with pytest.raises(profiles.SourceError) as error:
        profiles.save_generated(root, str(path), candidate, save)
    assert error.value.code == "own_rule_conflict"
    assert path.read_text(encoding="utf-8") == original
    draft = profiles.own_rules(root, path.name, **options)
    assert draft["conflict"]["template"]
    draft["rules"][0]["target"] = "B"
    assert profiles.own_rules(root, path.name, draft, **options)["draft"]
    assert path.read_text(encoding="utf-8") == original

    profiles.save_generated(root, str(path), candidate, save)
    saved = profiles.own_rules(root, path.name, **options)
    assert saved["conflict"] is None
    assert saved["rules"] == draft["rules"]
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["rules"] == ["DOMAIN,test.example,B", "MATCH,DIRECT"]


def test_missing_rule_provider_keeps_active_protection_until_explicit_disable(managed, monkeypatch):
    from services import mihomo_clash_client, mihomo_clash_target

    root, path, source, _ = managed
    options = {"config_file": str(path)}
    original = source["content"]
    source["content"] += "rule-providers: {private-domains: {type: inline, behavior: domain, payload: ['+.lan']}}\n"
    assert profiles.refresh(root, path.name, config_file=str(runtime.CONFIG_PATH))["ok"]
    initial = profiles.own_rules(root, path.name, **options)
    reloads = []
    monkeypatch.setattr(mihomo_clash_target, "discover_mihomo_clash_target", lambda *args: SimpleNamespace(target="test"))
    monkeypatch.setattr(mihomo_clash_client, "MihomoClashClient", lambda _: SimpleNamespace(
        reload_config_file=lambda path: reloads.append(path),
    ))
    saved = profiles.own_rules(root, path.name, {"revision": initial["revision"], "rules": [
        {"type": "RULE-SET", "value": "private-domains", "target": "REJECT"},
    ]}, **options)
    active = path.read_text(encoding="utf-8")
    assert saved["hot_applied"] and len(reloads) == 1

    source["content"] = original
    assert not profiles.refresh(root, path.name, **options)["ok"]
    assert len(reloads) == 1 and path.read_text(encoding="utf-8") == active
    draft = profiles.own_rules(root, path.name, **options)
    assert draft["conflict"]["providers"] == []
    draft["rules"][0]["enabled"] = False
    draft.update(allow_disable=True, retry_update=True)
    assert profiles.own_rules(root, path.name, draft, **options)["hot_applied"]
    assert len(reloads) == 2
    assert profiles.own_rules(root, path.name, **options)["rules"] == draft["rules"]


def test_rules_yaml_export_can_be_imported_as_an_editable_profile(managed):
    from flask import Flask
    from routes.mihomo import create_mihomo_blueprint

    root, path, _, _ = managed
    app = Flask(__name__)
    app.register_blueprint(create_mihomo_blueprint(
        MIHOMO_CONFIG_FILE=str(runtime.CONFIG_PATH), MIHOMO_TEMPLATES_DIR=str(root),
        MIHOMO_DEFAULT_TEMPLATE=str(root / "custom.yaml"), restart_xkeen=lambda: None, ui_state_dir=str(root),
    ))
    client = app.test_client()
    url = "/api/mihomo/profiles/" + path.name
    initial = client.get(url + "/own-rules").get_json()
    saved = client.put(url + "/own-rules", json={"revision": initial["revision"], "rules": [
        {"type": "DOMAIN", "value": "example.net", "target": "REJECT"},
    ]})
    assert saved.status_code == 200, saved.get_json()
    exported = client.get(url + "?download=1")
    assert exported.status_code == 200
    assert exported.headers["Content-Disposition"] == "attachment; filename=remote.yaml"
    assert yaml.safe_load(exported.data)["rules"][0] == "DOMAIN,example.net,REJECT"
    imported_url = "/api/mihomo/profiles/imported.yaml"
    assert client.put(imported_url, data=exported.data).status_code == 200
    assert client.get(imported_url + "/own-rules").get_json()["rules"] == saved.get_json()["rules"]
    assert b"xkeen-own-rules-" not in client.get(imported_url).data


def test_own_rules_support_proxy_provider_filters_and_smart_groups(managed):
    root, path, source, _ = managed
    options = {"config_file": str(runtime.CONFIG_PATH)}
    source["content"] = (
        "mode: rule\n"
        "prizrak-box: {}\n"
        "proxies: [{name: A, type: direct}]\n"
        "proxy-groups: [{name: Smart, type: smart, proxies: [A]}]\n"
        "proxy-providers: {nodes: {type: inline, payload: [{name: A, type: direct}]}}\n"
        "rules: ['MATCH,Smart']\n"
    )
    assert profiles.refresh(root, path.name, **options)["ok"]
    initial = profiles.own_rules(root, path.name, **options)
    assert initial["target_types"]["Smart"] == "smart"
    assert initial["proxy_providers"][0]["name"] == "nodes"
    items = [
        {"type": "DOMAIN-REGEX", "value": "(?i)example,net", "target": "Smart"},
        {"type": "PROXY-PROVIDER", "value": "nodes", "filter": "(?i)ru|russia",
         "exclude-filter": "test", "exclude-type": "ss|http"},
    ]
    saved = profiles.own_rules(root, path.name, {"revision": initial["revision"], "rules": items}, **options)
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert config["rules"][0] == "DOMAIN-REGEX,(?i)example,net,Smart"
    assert config["proxy-providers"]["nodes"]["exclude-type"] == "ss|http"
    loaded = profiles.own_rules(root, path.name, **options)
    assert loaded["rules"] == saved["rules"]


def test_own_rules_save_provider_exclusion_with_an_empty_new_rule(managed, monkeypatch):
    from services import mihomo_own_rules

    root, path, source, _ = managed
    options = {"config_file": str(runtime.CONFIG_PATH)}
    provider = "xk-managed-demo"
    provider_file = root / "proxy_providers" / "xkeen" / "demo.yaml"
    provider_file.parent.mkdir(parents=True)
    provider_file.write_text(
        "proxies: [{name: 'FREE WhatsApp & Telegram', type: direct}, {name: Stockholm, type: direct}]\n",
        encoding="utf-8",
    )
    source["content"] += f"proxy-providers: {{{provider}: {{type: file, path: ./proxy_providers/xkeen/demo.yaml}}}}\n"
    assert profiles.refresh(root, path.name, **options)["ok"]
    initial = profiles.own_rules(root, path.name, **options)
    pattern = "^(?:FREE WhatsApp & Telegram)$"
    saved = profiles.own_rules(root, path.name, {
        "revision": initial["revision"],
        "rules": [
            {"type": "DOMAIN", "value": "", "target": "REJECT", "enabled": True},
            {"type": "PROXY-PROVIDER", "value": provider, "exclude-filter": pattern},
            {"type": "DOMAIN", "value": "example.org", "target": "REJECT"},
        ],
    }, **options)

    before = path.read_text(encoding="utf-8")
    config = yaml.safe_load(before)
    assert "xkeen-own-rules-" not in before
    assert before.count(pattern) == 1
    assert config["proxy-providers"][provider]["exclude-filter"] == pattern
    assert config["rules"][0] == "DOMAIN,example.org,REJECT"
    assert [item["type"] for item in saved["rules"]] == ["PROXY-PROVIDER", "DOMAIN"]
    assert profiles.own_rules(root, path.name, **options)["rules"] == saved["rules"]
    backup = runtime.create_backup_for_profile(path).path
    backup_text = backup.read_text(encoding="utf-8")
    assert "xkeen-own-rules-" not in backup_text
    clean_backup, backup_items = mihomo_own_rules.read_profile(backup, backup_text)
    assert backup_items == saved["rules"]
    assert yaml.safe_load(clean_backup)["proxy-providers"][provider]["type"] == "inline"

    with pytest.raises(profiles.SourceError, match="Заполните значение правила 2"):
        profiles.own_rules(root, path.name, {
            "revision": saved["revision"],
            "rules": [saved["rules"][0], {**saved["rules"][1], "value": " "}],
        }, **options)
    assert path.read_text(encoding="utf-8") == before
    monkeypatch.setattr(runtime, "_active_profile_path", lambda: path)
    profiles.restore_backup(root, backup.name, config_file=str(path))
    assert profiles.own_rules(root, path.name, **options)["rules"] == saved["rules"]
    assert "xkeen-own-rules-" not in path.read_text(encoding="utf-8")
    runtime.delete_backup(backup.name)
    assert not mihomo_own_rules.records_path(backup).exists()


def test_saving_legacy_provider_filter_replaces_header_without_changing_config(managed):
    import hashlib

    from services import mihomo_own_rules

    root, _, _, _ = managed
    provider = "xk-managed-0be019d510e308a6"
    pattern = "^(?:FREE WhatsApp & Telegram)$"
    item = mihomo_own_rules.normalize([{
        "id": "19ce9abc84a4485685082011f5b890b4", "type": "PROXY-PROVIDER", "value": provider,
        "exclude-filter": pattern,
    }])[0]
    original_provider = {"type": "inline", "payload": [{"name": "Stockholm", "type": "direct"}]}
    effective_provider = {**original_provider, "exclude-filter": pattern}
    routing = ["MATCH,DIRECT"]
    digest = hashlib.sha256(json.dumps(routing).encode()).hexdigest()
    legacy = {"items": [item], "insertions": [], "base": digest, "effective": digest,
              "provider_base": {provider: original_provider}, "provider_effective": {provider: effective_provider},
              "group_base": [], "group_effective": []}
    config = {"mode": "rule", "proxy-providers": {provider: effective_provider}, "rules": routing}
    content = "# xkeen-own-rules-v1 " + json.dumps(legacy) + "\n" + yaml.safe_dump(config, sort_keys=False)
    path = runtime.PROFILES_DIR / "legacy.yaml"
    path.write_text(content, encoding="utf-8")
    options = {"config_file": str(runtime.CONFIG_PATH)}
    view = profiles.own_rules(root, "legacy", **options)
    assert view["rules"] == [item]

    assert profiles.own_rules(root, "legacy", view, **options)["changed"]
    saved = path.read_text(encoding="utf-8")
    assert saved.startswith("mode: rule\n")
    assert saved.count(pattern) == 1
    assert yaml.safe_load(saved) == config
    rows_text = mihomo_own_rules.records_path(path).read_text(encoding="utf-8")
    assert all(value not in rows_text for value in ("Stockholm", "payload", pattern))
    assert profiles.own_rules(root, "legacy", **options)["rules"] == [item]
    with pytest.raises(profiles.SourceError, match="Профиль изменён вручную"):
        mihomo_own_rules.read_profile(path, saved.replace(pattern, ".*"))

    clean, items = mihomo_own_rules.read_profile(path, saved)
    assert yaml.safe_load(clean)["proxy-providers"][provider] == original_provider
    assert mihomo_own_rules.without_marker(mihomo_own_rules.apply(clean, items)) == saved


def test_own_rules_restore_original_provider_filters():
    from services import mihomo_own_rules

    original = {
        "proxy-providers": {
            "nodes": {"type": "inline", "payload": [{"name": "A", "type": "direct"}],
                      "filter": "allow", "exclude-type": "ss"},
        },
        "rules": ["MATCH,DIRECT"],
    }
    items = mihomo_own_rules.normalize([{"type": "PROXY-PROVIDER", "value": "nodes", "exclude-filter": "^A$"}])
    content = mihomo_own_rules.apply(yaml.safe_dump(original), items)
    assert yaml.safe_load(content)["proxy-providers"]["nodes"] == {
        "type": "inline", "payload": [{"name": "A", "type": "direct"}], "exclude-filter": "^A$",
    }
    clean, recovered = mihomo_own_rules.read(content)
    assert recovered == items
    assert yaml.safe_load(clean) == original


@pytest.mark.parametrize(("provider_body", "filter_text"), [
    (
        "\n    type: inline\n    payload: [{name: 'FREE WhatsApp & Telegram', type: direct}] # original nodes\n",
        "    exclude-filter: ^(?:FREE WhatsApp & Telegram)$\n",
    ),
    (
        " {type: inline, payload: [{name: 'FREE WhatsApp & Telegram', type: direct}]} # original nodes\n",
        ", exclude-filter: '^(?:FREE WhatsApp & Telegram)$'",
    ),
])
def test_own_rules_preserve_inline_payload_formatting(managed, provider_body, filter_text):
    root, path, source, _ = managed
    options = {"config_file": str(runtime.CONFIG_PATH)}
    source["content"] += "proxy-providers:\n  nodes:" + provider_body
    assert profiles.refresh(root, path.name, **options)["ok"]
    initial = profiles.own_rules(root, path.name, **options)
    original = path.read_text(encoding="utf-8")
    saved = profiles.own_rules(root, path.name, {
        "revision": initial["revision"], "rules": [
            {"type": "PROXY-PROVIDER", "value": "nodes", "exclude-filter": "^(?:FREE WhatsApp & Telegram)$"},
        ],
    }, **options)
    candidate = path.read_text(encoding="utf-8")
    assert candidate.replace(filter_text, "") == original
    profiles.own_rules(root, path.name, {"revision": saved["revision"], "rules": []}, **options)
    assert path.read_text(encoding="utf-8") == original


def test_empty_provider_filter_leaves_yaml_and_panel_state_unchanged(managed):
    from services import mihomo_own_rules

    root, path, source, _ = managed
    options = {"config_file": str(runtime.CONFIG_PATH)}
    source["content"] += (
        "# Provider comment\n"
        "proxy-providers:\n"
        "  nodes: {type: inline, payload: [{name: Example, type: direct}]}\n"
    )
    assert profiles.refresh(root, path.name, **options)["ok"]
    initial = profiles.own_rules(root, path.name, **options)
    original = path.read_text(encoding="utf-8")
    saved = profiles.own_rules(root, path.name, {
        "revision": initial["revision"], "rules": [{"type": "PROXY-PROVIDER", "value": "nodes"}],
    }, **options)
    assert path.read_text(encoding="utf-8") == original
    assert saved["rules"] == []
    assert not saved["changed"]
    assert saved["revision"] == initial["revision"]
    assert not mihomo_own_rules.records_path(path).exists()


def test_own_rules_revision_changes_without_yaml_edit(managed):
    root, path, _, _ = managed
    options = {"config_file": str(runtime.CONFIG_PATH)}
    initial = profiles.own_rules(root, path.name, **options)
    original = path.read_text(encoding="utf-8")
    saved = profiles.own_rules(root, path.name, {
        "revision": initial["revision"], "rules": [
            {"type": "DOMAIN", "value": "example.net", "target": "DIRECT", "enabled": False},
        ],
    }, **options)
    assert path.read_text(encoding="utf-8") == original
    assert saved["revision"] != initial["revision"]
    with pytest.raises(profiles.SourceError, match="Профиль изменился во время редактирования"):
        profiles.own_rules(root, path.name, initial, **options)


def test_own_rules_create_smart_group_from_selected_nodes(managed):
    from services.core_profile_state import CoreProfileStateStore

    root, path, source, _ = managed
    options = {"config_file": str(runtime.CONFIG_PATH)}
    source["content"] = (
        "mode: rule\n"
        "proxies: [{name: DirectNode, type: direct}]\n"
        "proxy-providers: {nodes: {type: inline, payload: [{name: RemoteNode, type: direct}]}}\n"
        "proxy-groups: []\n"
        "rules: ['MATCH,DIRECT']\n"
    )
    assert profiles.refresh(root, path.name, **options)["ok"]
    core_state = CoreProfileStateStore(str(root))
    core_state.set_installed("mihomo", profile_id="official", release_tag="v1.19.34", asset_name="mihomo")
    core_state.set_selected("mihomo", "prizrak-core")
    assert not profiles.own_rules(root, path.name, **options)["smart_supported"]
    core_state.set_installed("mihomo", profile_id="prizrak-core", release_tag="v1.19.34-r4", asset_name="prizrak-core")
    core_state.set_selected("mihomo", "official")
    initial = profiles.own_rules(root, path.name, **options)
    assert initial["smart_supported"]
    assert {node["name"] for node in initial["proxy_nodes"]} == {"DirectNode", "RemoteNode"}
    saved = profiles.own_rules(root, path.name, {
        "revision": initial["revision"],
        "rules": [
            {"type": "PROXY-GROUP", "value": "Smart VPN", "nodes": ["DirectNode", "RemoteNode"]},
            {"type": "DOMAIN", "value": "example.org", "target": "Smart VPN"},
        ],
    }, **options)
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert config["proxy-groups"] == [{
        "name": "Smart VPN", "type": "smart", "proxies": ["DirectNode"], "use": ["nodes"], "filter": "^(?:RemoteNode)$",
        "url": "https://www.gstatic.com/generate_204", "interval": 300,
    }]
    assert config["rules"][0] == "DOMAIN,example.org,Smart VPN"
    assert profiles.own_rules(root, path.name, **options)["rules"] == saved["rules"]
    assert "PROCESS-NAME" not in initial["types"]
    assert "PROCESS-PATH" not in initial["types"]


@pytest.mark.parametrize("members", [{}, {"proxies": None}, {"proxies": ["Fallback", "Fastest"]}])
def test_own_rules_link_and_remove_smart_group_in_selector(members):
    from services import mihomo_own_rules as rules

    original = {
        "proxies": [{"name": "Madrid", "type": "direct"}],
        "proxy-providers": {"nodes": {"type": "inline", "payload": [{"name": "Paris", "type": "direct"}]}},
        "proxy-groups": [
            {"name": "Services", "type": "select", "use": ["nodes"], **members},
            {"name": "Fallback", "type": "fallback", "use": ["nodes"]},
            {"name": "Fastest", "type": "url-test", "use": ["nodes"]},
        ],
        "rules": ["MATCH,Services"],
    }
    config = yaml.safe_dump(original, sort_keys=False)
    smart = {"type": "PROXY-GROUP", "value": "Smart VPN", "target": "Services", "nodes": ["Madrid", "Paris"]}
    items = rules.normalize([smart])
    exported = rules.apply(config, items)
    rendered = yaml.safe_load(rules.without_marker(exported))
    assert rendered["proxy-groups"][0]["proxies"] == [*(members.get("proxies") or []), "Smart VPN"]
    assert rendered["proxy-groups"][-1]["type"] == "smart"
    clean, recovered = rules.read(exported)
    assert recovered == items
    assert yaml.safe_load(rules.apply(clean, [])) == original
    assert rules.apply(clean, recovered) == exported
    with pytest.raises(rules.RuleConflict, match="Fastest"):
        rules.apply(config, rules.normalize([{**smart, "target": "Fastest"}]))
