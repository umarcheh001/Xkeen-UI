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
    assert config["dns"]["nameserver"] == ["https://8.8.4.4/dns-query"]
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
