import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from flask import Flask

from routes import mihomo as routes
from services import mihomo_own_rules as own_rules
from services import mihomo_profile_subscriptions as profiles
from services import mihomo_subscriptions as subscriptions
from services.mihomo_generator_meta import DEVEL_TEMPLATES_DIR, UNIVERSAL_TEMPLATE
from services.mihomo_router_universal import _provider_maps_match, build_universal, save_universal
from services.subscription_source import SourceError


SOURCE = "https://feed.example/secret-token"
BASE = """mixed-port: 7897
tproxy-port: 17890
routing-mark: 18
external-controller: 127.0.0.1:9191
secret: test-only
dns:
  enable: false
  nameserver: [https://dns.example/dns-query]
"""


def _node(name):
    return f"proxies: [{{type: socks5, name: '{name}', server: edge.example, port: 1080}}]"


def test_base_rules_and_sniffer_with_selected_packages():
    config, sources = build_universal({
        "enabledRuleGroups": ["CDN", "GitHub", "Google", "Steam"],
        "proxies": [{"kind": "yaml", "yaml": "- name: Router test\n  type: direct"}],
    }, BASE)
    result = yaml.safe_load(config)
    groups = {group["name"]: group for group in result["proxy-groups"]}
    assert not sources
    assert result["dns"] == yaml.safe_load(BASE)["dns"]
    assert {"redir-port", "external-controller-unix"}.isdisjoint(result)
    assert result["external-controller"] == "127.0.0.1:9191"
    assert result["secret"] == "test-only"
    assert result["mixed-port"] == 7897 and result["routing-mark"] == 18
    assert groups["Fallback"]["proxies"] == groups["Fastest"]["proxies"] == ["Router test"]
    assert groups["GitHub"]["proxies"][0] == groups["Google"]["proxies"][0] == "PASS"
    assert groups["Steam"]["proxies"][0] == "DIRECT"
    assert groups["Остальное"]["proxies"] == ["DIRECT", "Заблок. сервисы"]
    rules = result["rules"]
    assert rules.index("IP-CIDR,192.168.0.0/16,DIRECT,no-resolve") < rules.index("RULE-SET,steam@domain,Steam")
    assert rules.index("RULE-SET,steam@domain,Steam") < rules.index("RULE-SET,refilter@domain,Заблок. сервисы")
    assert rules.index("RULE-SET,refilter@domain,Заблок. сервисы") < rules.index("RULE-SET,github@domain,GitHub")
    assert rules[-1] == "MATCH,Остальное"
    assert {"telegram@ipcidr", "youtube@domain", "quic@inline", "adlist@domain"}.isdisjoint(result["rule-providers"])
    assert result["sniffer"]["sniff"]["QUIC"]["ports"] == [443, 8443]
    assert result["sniffer"]["skip-domain"] == ["+.vivox.com"]
    assert "skip-dst-address" not in result["sniffer"]


def test_empty_and_chained_sources_are_diagnosed(monkeypatch):
    with pytest.raises(SourceError, match="остались без узлов"):
        build_universal({}, BASE)
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", lambda *_a, **_kw: (
        "proxies: [{name: Exit, type: socks5, dialer-proxy: Entry}]", {},
    ))
    with pytest.raises(SourceError) as error:
        build_universal({"subscriptions": [SOURCE]}, BASE)
    assert error.value.code == "requires_full_profile"


def test_apply_accepts_rotating_reality_camouflage(tmp_path, monkeypatch):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(BASE, encoding="utf-8")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    source = "https://feed.example/rotating"
    calls = 0

    def fetch(_url, **_kwargs):
        nonlocal calls
        calls += 1
        sid = "1111aaaa" if calls == 1 else "2222bbbb"
        return ([{
            "name": "Reality node",
            "type": "vless",
            "server": "edge.example",
            "port": 443,
            "uuid": "11111111-1111-1111-1111-111111111111",
            "tls": True,
            "reality-opts": {"public-key": "public-key", "short-id": sid, "spider-x": "/"},
        }], {"warnings": [], "validators": {}, "profile_update_interval": "24"})

    monkeypatch.setattr("services.mihomo_router_universal.fetch_nodes", fetch)
    monkeypatch.setattr(profiles, "_validate", lambda content, **_kwargs: yaml.safe_load(content))

    saved = {}

    def save(content, *, provider_updates):
        saved["config"] = content
        for filename, payload in provider_updates.items():
            path = Path(filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(payload, encoding="utf-8")
            saved[filename] = payload

    state = {"profile": "router_universal", "subscriptions": [source], "enabledRuleGroups": []}
    template = DEVEL_TEMPLATES_DIR.joinpath(UNIVERSAL_TEMPLATE).read_text()
    preview, _ = build_universal(state, BASE, template_text=template)

    content, _warnings = save_universal(
        state,
        str(config_file),
        str(state_dir),
        template_text=template,
        save_config=save,
        override=preview,
    )

    assert yaml.safe_load(content)["proxy-providers"]
    provider = next(path for path in saved if path != "config")
    assert "2222bbbb" in saved[provider]


def test_provider_compare_still_rejects_connection_changes():
    def provider(server="edge.example", sid="first", spider_x="/"):
        return {"proxy-sub": {"type": "inline", "payload": [{
            "name": "Reality node", "type": "vless", "server": server,
            "port": 443, "reality-opts": {"short-id": sid, "spider-x": spider_x},
        }]}}

    assert _provider_maps_match(
        provider(sid="first", spider_x="/a"), provider(sid="second", spider_x="/b")
    )
    assert not _provider_maps_match(provider(), provider(server="other.example"))


def test_generator_preview_apply_and_hot_refresh(tmp_path, monkeypatch):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(BASE, encoding="utf-8")
    second = "https://second.example/sub"
    feeds = {SOURCE: _node("First"), second: _node("First")}
    core_calls = []

    def fetch(url, **_kwargs):
        return feeds[url], {}

    def save(content, *, provider_updates):
        for filename, payload in provider_updates.items():
            file = Path(filename)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(payload, encoding="utf-8")
        config_file.write_text(content, encoding="utf-8")

    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
    monkeypatch.setattr(profiles, "_validate", lambda text: core_calls.append(yaml.safe_load(text)))
    monkeypatch.setattr(routes, "save_config", save)
    monkeypatch.setattr(routes, "get_active_profile_name", lambda: "default")
    monkeypatch.setattr(routes, "resolve_running_core_for_status", lambda *_: "mihomo")
    monkeypatch.setattr(routes, "create_command_job", lambda **_kw: SimpleNamespace(id="test-job"))
    app = Flask(__name__)
    app.register_blueprint(routes.create_mihomo_blueprint(
        MIHOMO_CONFIG_FILE=str(config_file), MIHOMO_TEMPLATES_DIR=str(tmp_path),
        MIHOMO_DEFAULT_TEMPLATE=str(DEVEL_TEMPLATES_DIR / "custom.yaml"),
        restart_xkeen=lambda: None, ui_state_dir=str(tmp_path),
    ))
    client = app.test_client()
    empty = {"state": {"profile": "router_universal", "subscriptions": [], "proxies": []}}
    draft = client.post("/api/mihomo/preview", json=empty)
    assert draft.status_code == 200 and draft.get_json()["needs_sources"]
    assert {group["name"] for group in yaml.safe_load(draft.get_json()["content"])["proxy-groups"]} >= {"Fallback", "Fastest"}
    assert client.post("/api/mihomo/generate_apply", json=empty).get_json()["code"] == "empty_proxy_group"
    assert config_file.read_text(encoding="utf-8") == BASE
    assert client.get(f"/api/mihomo-template?name={UNIVERSAL_TEMPLATE}").status_code == 200
    assert client.get("/api/mihomo/profile_defaults?profile=router_universal").get_json()["enabledRuleGroups"] == [
        "YouTube", "Discord", "Telegram", "AI",
    ]
    state = {"profile": "router_universal", "subscriptions": list(feeds),
             "enabledRuleGroups": ["Telegram", "GitHub", "Ad-Filter"]}
    preview = client.post("/api/mihomo/preview", json={"state": state})
    assert preview.status_code == 200, preview.get_json()
    content = preview.get_json()["content"]
    assert SOURCE not in content and "example.com/subscription" not in content
    config = yaml.safe_load(content)
    expected_order = [
        "mode", "log-level", "mixed-port", "tproxy-port", "routing-mark", "find-process-mode", "unified-delay",
        "external-controller", "secret", "profile", "dns", "sniffer", "proxies", "proxy-providers",
        "proxy-groups", "rule-providers", "rules",
    ]
    assert list(config) == expected_order
    assert "\n\ndns:\n" in content
    assert content.endswith("\n  - MATCH,Остальное\n")
    assert config["sniffer"]["skip-dst-address"] == ["rule-set:telegram@ipcidr"]
    assert "adlist@domain" in config["rule-providers"]
    assert config_file.read_text(encoding="utf-8") == BASE
    assert not subscriptions.list_subscriptions(str(tmp_path))

    response = client.post("/api/mihomo/generate_apply", json={"state": state, "configOverride": content})
    assert response.status_code == 202, response.get_json()
    original = config_file.read_text(encoding="utf-8")
    saved = yaml.safe_load(original)
    assert list(saved) == expected_order
    assert original.endswith("\n  - MATCH,Остальное\n")
    assert len(core_calls) == 1 and core_calls[0] == config
    assert yaml.safe_load(BASE)["dns"] == saved["dns"]
    entries = subscriptions.list_subscriptions(str(tmp_path))
    assert len(entries) == 2
    assert len({p["override"]["additional-prefix"] for p in saved["proxy-providers"].values()}) == 2
    for entry in entries:
        provider = saved["proxy-providers"][entry["provider_name"]]
        assert provider["type"] == "file"
        assert (tmp_path / provider["path"]).is_file()

    updates = []
    monkeypatch.setattr("services.mihomo_clash_target.discover_mihomo_clash_target", lambda *_: SimpleNamespace(target="test"))
    monkeypatch.setattr("services.mihomo_clash_client.MihomoClashClient", lambda _: SimpleNamespace(
        request_json=lambda *_: {}, update_provider=lambda *args: updates.append(args),
    ))
    entry = next(entry for entry in entries if entry["url"] == SOURCE)
    feeds[SOURCE] = _node("Updated")
    result = subscriptions.refresh_subscription(
        str(tmp_path), entry["id"], mihomo_config_file=str(config_file), restart_xkeen=lambda: None,
    )
    assert result["ok"] and result["hot_applied"]
    assert updates == [("proxy", entry["provider_name"])]
    assert config_file.read_text(encoding="utf-8") == original
    path = tmp_path / saved["proxy-providers"][entry["provider_name"]]["path"]
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["proxies"][0]["name"] == "Updated"
    assert json.loads((tmp_path / subscriptions.STATE_FILENAME).read_text(encoding="utf-8"))["subscriptions"]

    items = own_rules.normalize([
        {"type": "DOMAIN", "value": "blocked.example", "target": "REJECT"},
        {"type": "DOMAIN", "value": "local.example", "target": "DIRECT", "placement": "before-final"},
    ])
    config_file.write_text(own_rules.apply(original, items), encoding="utf-8")
    new_preview = client.post("/api/mihomo/preview", json={"state": state}).get_json()["content"]
    assert "xkeen-own-rules-" not in new_preview
    response = client.post("/api/mihomo/generate_apply", json={"state": state, "configOverride": new_preview})
    assert response.status_code == 202, response.get_json()
    rebuilt = config_file.read_text(encoding="utf-8")
    assert "xkeen-own-rules-" not in rebuilt
    assert own_rules.read_profile(config_file, rebuilt)[1] == items
    rules = yaml.safe_load(rebuilt)["rules"]
    assert rules.index("RULE-SET,private@domain,DIRECT") < rules.index("DOMAIN,blocked.example,REJECT")
    assert rules[-2:] == ["DOMAIN,local.example,DIRECT", "MATCH,Остальное"]
