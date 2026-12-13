import base64
import json
from pathlib import Path

import pytest
import yaml
from flask import Flask

from routes.mihomo import create_mihomo_blueprint
from services import happ_links, mihomo_hwid_sub
from services import mihomo_profile_subscriptions as profiles, mihomo_runtime as runtime, mihomo_subscriptions as subscriptions


@pytest.fixture
def wizard(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    original = "mixed-port: 7899\ndns: {enable: false}\n"
    config.write_text(original, encoding="utf-8")
    templates = tmp_path / "templates"
    templates.mkdir()
    (tmp_path / "profiles").mkdir()
    monkeypatch.setattr(runtime, "PROFILES_DIR", tmp_path / "profiles")

    def create_profile(name, content):
        with (runtime.PROFILES_DIR / name).open("x", encoding="utf-8") as target:
            target.write(content)

    monkeypatch.setattr(runtime, "create_profile", create_profile)
    validated = []
    monkeypatch.setattr(profiles, "_validate", lambda text: validated.append(yaml.safe_load(text)))
    app = Flask(__name__)
    app.secret_key = "test-session"
    app.register_blueprint(create_mihomo_blueprint(
        MIHOMO_CONFIG_FILE=str(config), MIHOMO_TEMPLATES_DIR=str(templates), MIHOMO_DEFAULT_TEMPLATE="custom.yaml",
        restart_xkeen=None, ui_state_dir=str(tmp_path),
    ))
    client = app.test_client()
    with client.session_transaction() as session:
        session["csrf"] = "wizard-session"

    def post(action, **payload):
        return client.post("/api/mihomo/subscription/wizard/" + action, json=payload)

    return post, app, client, config, templates, validated


def test_node_subscription_uses_one_download_and_saves_an_inactive_profile(wizard, monkeypatch):
    post, app, client, config, _, validated = wizard
    seen = []

    def fetch(url, **kwargs):
        seen.append((url, kwargs["user_agent"]))
        return "proxies: [{name: Test, type: socks5, server: node.example, port: 1080}]", {
            "user_agent": "Selected/1", "source_headers": {"subscription-userinfo": "upload=100; download=400; total=900"},
        }

    url = "https://feed.example/path?token=hidden"
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
    source = post("read", url=url, user_agent="Selected/1").get_json()["source"]
    assert source["subscription_usage"] == {"upload": 100, "download": 400, "total": 900}
    assert source["format"] == "mihomo-nodes" and source["user_agent"] == "Selected/1"
    assert url not in str(source)
    foreign = app.test_client().post("/api/mihomo/subscription/wizard/prepare", json={"source_token": source["source_token"]})
    assert foreign.status_code == 409
    prepared = post("prepare", name="home", source_token=source["source_token"], auto_update=True)
    assert prepared.status_code == 200, prepared.get_json()
    raw = prepared.get_json()["candidate"]
    assert post("save", candidate=raw).status_code == 409
    token = post("validate", candidate=raw).get_json()["candidate"]
    assert not list(runtime.PROFILES_DIR.iterdir())
    assert not subscriptions.list_subscriptions(str(config.parent))
    response = post("save", candidate=token)
    assert response.status_code == 200, response.get_json()
    new_config = yaml.safe_load((runtime.PROFILES_DIR / "home.yaml").read_text(encoding="utf-8"))
    provider = next(iter(new_config["proxy-providers"].values()))
    assert provider["type"] == "file"
    assert (config.parent / provider["path"]).is_file()
    assert validated[0]["dns"] == new_config["dns"] == {"enable": False}
    assert config.read_text(encoding="utf-8") == "mixed-port: 7899\ndns: {enable: false}\n"
    assert seen == [(url, "Selected/1")]
    entry, = subscriptions.list_subscriptions(str(config.parent))
    assert entry["enabled"] and entry["source_options"]["user_agent"] == "Selected/1"
    assert entry["universal_profile_path"] == str((runtime.PROFILES_DIR / "home.yaml").resolve())
    assert entry["subscription_usage"] == source["subscription_usage"]
    monkeypatch.setattr("routes.mihomo._mh_list_profiles_for_api", lambda: [{"name": "home.yaml", "is_active": False}])
    profile, = client.get("/api/mihomo/profiles").get_json()
    assert profile["subscription_usage"] == source["subscription_usage"]
    assert post("save", candidate=token).status_code == 409


def test_wizard_resolves_happ_crypt_with_selected_user_agent(wizard, monkeypatch):
    post, _, _, _, _, _ = wizard
    target = "https://provider.example/feed?token=secret"

    def resolve(link, *, helper_headers):
        assert link == "happ://crypt4/opaque"
        assert helper_headers["User-Agent"] == "Selected/1"
        return {"kind": "url", "value": target, "headers": {}}

    def fetch(url, *, headers, **kwargs):
        assert url == target
        assert headers["User-Agent"] == "Selected/1"
        return "proxies: [{name: Test, type: socks5, server: node.example, port: 1080}]", {
            "source_headers": {}, "validators": {"url": url},
        }

    monkeypatch.setattr(happ_links, "resolve_source", resolve)
    monkeypatch.setattr(mihomo_hwid_sub, "_fetch_provider_subscription_text", fetch)
    response = post("read", url=r"happ:\/\/crypt4/opaque", user_agent="Selected/1")
    assert response.status_code == 200, response.get_json()
    source = response.get_json()["source"]
    assert source["format"] == "mihomo-nodes"
    assert source["user_agent"] == "Selected/1"
    assert target not in str(source)
    assert post("prepare", name="Happ", source_token=source["source_token"]).status_code == 200

    def unavailable(*args, **kwargs):
        raise RuntimeError("happ_decryptor_not_configured")

    monkeypatch.setattr(happ_links, "resolve_source", unavailable)
    response = post("read", url="happ://crypt4/opaque")
    assert response.status_code == 422
    assert response.get_json()["field"] == "url"
    assert "Расшифровка подписок" in response.get_json()["error"]


def test_wizard_resolves_happ_redirect_without_registering_the_decrypted_url(wizard, monkeypatch):
    from urllib.error import HTTPError

    post, _, _, _, _, _ = wizard
    url = "https://provider.example/happ"

    def fetch(target, **kwargs):
        assert target == url
        raise HTTPError(url, 308, "Redirect", {"Location": "happ://crypt4/example"}, None)

    def resolve(link, *, request_headers):
        assert link == "happ://crypt4/example"
        assert request_headers["User-Agent"] == "Selected/1"
        return {"kind": "text", "value": "proxies: [{name: Test, type: socks5, server: node.example, port: 1080}]"}

    monkeypatch.setattr(mihomo_hwid_sub, "_fetch_provider_subscription_text", fetch)
    monkeypatch.setattr(happ_links, "resolve_crypt_link", resolve)
    response = post("read", url=url, user_agent="Selected/1")
    assert response.status_code == 200, response.get_json()
    source = response.get_json()["source"]
    assert source["format"] == "mihomo-nodes"
    assert "happ://crypt" not in str(source)
    assert "расшифрована" in source["warnings"][0]


def test_editing_preview_rechecks_yaml_and_saves_an_independent_profile(wizard, monkeypatch):
    post, app, _, config, _, validated = wizard
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", lambda *args, **kwargs: (
        "proxies: [{name: FromFeed, type: direct}]\nrules: ['MATCH,FromFeed']\n", {},
    ))
    source = post("read", url="https://provider.example/managed").get_json()["source"]["source_token"]
    prepared = post("prepare", source_token=source, name="draft", auto_update=True)
    assert prepared.status_code == 200, prepared.get_json()
    assert prepared.headers["Cache-Control"] == "no-store"
    draft = prepared.get_json()
    assert draft["editable"] and "FromFeed" in draft["yaml"]
    assert post("save", candidate=draft["candidate"]).status_code == 409
    invalid = post("validate-draft", candidate=draft["candidate"], yaml="rules: [")
    assert invalid.status_code == 422
    assert invalid.get_json()["field"] == "draft"
    assert "Строка 1" in invalid.get_json()["hint"]
    changed = draft["yaml"].replace("MATCH,FromFeed", "MATCH,DIRECT")
    foreign = app.test_client().post("/api/mihomo/subscription/wizard/validate-draft",
                                     json={"candidate": draft["candidate"], "yaml": changed})
    assert foreign.status_code == 409
    check = post("validate-draft", candidate=draft["candidate"], yaml=changed)
    assert check.status_code == 200, check.get_json()
    assert check.get_json()["routing_preview"]["final"] == "MATCH,DIRECT"
    assert validated[-1]["rules"] == ["MATCH,DIRECT"]
    saved = post("save", candidate=check.get_json()["candidate"])
    assert saved.status_code == 200 and saved.get_json()["edited"]
    assert (runtime.PROFILES_DIR / "draft.yaml").read_text(encoding="utf-8") == changed
    assert "draft.yaml" not in profiles.list_metadata(str(config.parent))


def test_native_import_uses_router_listeners_and_preserves_provider_routing(wizard, monkeypatch):
    post, _, _, config, _, validated = wizard
    base = "tproxy-port: 5001\nexternal-controller-unix: ./mihomo-api.sock\nproxies: []\n"
    config.write_text(base, encoding="utf-8")
    provider = (
        "external-controller: 127.0.0.1:9090\nmixed-port: 7890\n"
        "proxies: [{name: VPN, type: direct}]\nrules: ['MATCH,VPN']\n"
        "dns: {enable: true, nameserver: [1.1.1.1]}\n"
    )
    responses = iter([
        (provider, {"source_headers": {"subscription-userinfo": "expire=1893456000"}}),
        ("", {"not_modified": True}),
        ("", {"not_modified": True, "subscription_usage": {"expire": 1900000000}}),
        (provider, {}),
    ])
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", lambda *args, **kwargs: next(responses))
    found = post("read", url="https://feed.example/profile").get_json()["source"]
    prepared = post("prepare", name="native", source_token=found["source_token"]).get_json()
    assert prepared["routing_preview"]["final"] == "MATCH,VPN"
    token = post("validate", candidate=prepared["candidate"]).get_json()["candidate"]
    saved = post("save", candidate=token).get_json()
    assert saved["subscription"]["has_dns"]
    assert saved["subscription"]["subscription_usage"] == {"expire": 1893456000}
    active_profile = validated[0]
    assert active_profile["tproxy-port"] == 5001
    assert active_profile["external-controller-unix"] == "./mihomo-api.sock"
    assert "external-controller" not in active_profile and "mixed-port" not in active_profile
    assert active_profile["dns"]["nameserver"] == ["1.1.1.1"]
    refreshed = profiles.refresh(str(config.parent), saved["profile"], config_file=str(config))
    assert refreshed["ok"] and not refreshed["changed"]
    assert refreshed["subscription_usage"] == {"expire": 1893456000}
    refreshed = profiles.refresh(str(config.parent), saved["profile"], config_file=str(config))
    assert refreshed["ok"] and not refreshed["changed"]
    assert refreshed["subscription_usage"] == {"expire": 1900000000}
    refreshed = profiles.refresh(str(config.parent), saved["profile"], config_file=str(config))
    assert refreshed["ok"] and not refreshed["changed"] and "subscription_usage" not in refreshed
    assert config.read_text(encoding="utf-8") == base


@pytest.mark.parametrize(("legacy_config", "recovered"), [(False, True), (False, False), (True, True)])
def test_native_import_activation_rolls_back_after_failed_restart(tmp_path, monkeypatch, legacy_config, recovered):
    try:
        (tmp_path / "probe-link").symlink_to(tmp_path)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable in this environment")
    config = tmp_path / "config.yaml"
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    for key, path in {"CONFIG_PATH": config, "PROFILES_DIR": profiles_dir,
                      "MIHOMO_ROOT": tmp_path, "BACKUP_DIR": tmp_path / "backup"}.items():
        monkeypatch.setattr(runtime, key, path)
    old_content = b"mixed-port: 17890\r\nrules: ['MATCH,DIRECT']\r\n"
    if legacy_config:
        config.write_bytes(old_content)
    else:
        (profiles_dir / "old.yaml").write_bytes(old_content)
        config.symlink_to("profiles/old.yaml")

    restarts = []

    def restart(*, source):
        restarts.append(source)
        if source == "mihomo-profile-activate":
            assert config.resolve() == profiles_dir / "provider.yaml"
            return False
        assert config.read_bytes() == old_content
        return recovered

    app = Flask(__name__)
    app.secret_key = "test-session"
    app.register_blueprint(create_mihomo_blueprint(
        MIHOMO_CONFIG_FILE=str(config), MIHOMO_TEMPLATES_DIR=str(tmp_path / "templates"),
        MIHOMO_DEFAULT_TEMPLATE="custom.yaml", restart_xkeen=restart, ui_state_dir=str(tmp_path),
    ))
    client = app.test_client()
    with client.session_transaction() as session:
        session["csrf"] = "wizard-session"
    monkeypatch.setattr(profiles, "_validate", lambda _: None)
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", lambda *args, **kwargs: (
        "proxies: [{name: VPN, type: direct}]\nrules: ['MATCH,VPN']\n", {},
    ))

    def wizard_step(action, **payload):
        response = client.post(f"/api/mihomo/subscription/wizard/{action}", json=payload)
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    source = wizard_step("read", url="https://feed.example/mihomo")["source"]
    prepared = wizard_step("prepare", name="provider", source_token=source["source_token"])
    validated = wizard_step("validate", candidate=prepared["candidate"])
    wizard_step("save", candidate=validated["candidate"])
    saved = (profiles_dir / "provider.yaml").read_bytes()
    if legacy_config:
        # The wizard initializes the layout. Exercise activation with a regular config file.
        config.unlink()
        config.write_bytes(old_content)

    result = client.post("/api/mihomo/profiles/provider.yaml/activate")
    assert result.status_code == (400 if recovered else 503), result.get_json()
    assert result.get_json()["code"] == ("profile_activate_failed" if recovered else "profile_activation_recovery_failed")
    assert restarts == ["mihomo-profile-activate", "mihomo-profile-activate-rollback"]
    assert config.read_bytes() == old_content
    assert config.is_symlink() is not legacy_config
    if not legacy_config:
        assert str(config.readlink()) == "profiles/old.yaml"
    assert (profiles_dir / "provider.yaml").read_bytes() == saved


def test_template_keeps_chain_and_rejects_a_lost_member_on_refresh(wizard, monkeypatch):
    post, _, _, config, templates, validated = wizard
    fixture = Path(__file__).parent / "fixtures/subscription-baseline/chain-provider.yaml"
    provider = yaml.safe_load(fixture.read_text(encoding="utf-8"))
    source_fallback = provider["proxy-groups"][1]
    source_fallback["proxies"] = ["Speed"]
    provider["proxy-groups"].append({"name": "Speed", "type": "url-test", "proxies": ["Chain"],
                                      "url": "https://probe.example/generate_204", "interval": 300})
    provider["proxies"].append({"name": "Chain", "type": "socks5", "server": "chain.example",
                                 "port": 1080, "dialer-proxy": "Entry"})
    provider["dns"]["nameserver"] = ["https://dns.example/dns-query#Entry"]
    provider["dns"]["nameserver-policy"] = {"rule-set:corp": "https://dns.example/dns-query#Entry"}
    provider["rule-providers"] = {"corp": {"type": "inline", "behavior": "domain", "payload": ["+.corp.example"]}}
    config.write_text("mixed-port: 7899\nlisteners: [{name: vpn, type: mixed, port: 17891, proxy: Entry}]\n",
                      encoding="utf-8")
    template = """proxy-groups:
  - {name: VPN, type: select, include-all: true}
  - {name: Entry, type: select, proxies: [REJECT]}
proxy-providers:
  exits: {type: inline, payload: [{name: Template, type: direct}]}
rule-providers:
  corp: {type: inline, behavior: domain, payload: ['+.template.example']}
rules: ['SUB-RULE,(NETWORK,tcp),TemplateRules', 'MATCH,VPN']
sub-rules:
  TemplateRules: ['RULE-SET,corp,Entry', 'DOMAIN,chain.example,Chain']
"""
    (templates / "external.yaml").write_text(template, encoding="utf-8")
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", lambda *args, **kwargs: (yaml.safe_dump(provider), {}))
    found = post("read", url="https://feed.example/chain").get_json()["source"]
    assert found["suggested_primary_group"] == "VPN"
    result = post("prepare", name="chain", source_token=found["source_token"], template="external.yaml")
    assert result.status_code == 200, result.get_json()
    assert result.get_json()["routing_preview"]["graph"]["attached"] == ["VPN"]
    token = post("validate", candidate=result.get_json()["candidate"]).get_json()["candidate"]
    saved = post("save", candidate=token)
    assert saved.status_code == 200, saved.get_json()
    cfg = validated[-1]
    groups = {group["name"]: group for group in cfg["proxy-groups"]}
    assert groups["VPN"]["proxies"] == ["VPN [подписка]"]
    assert groups["VPN"]["use"] == ["exits"]
    assert groups["VPN [подписка]"]["proxies"] == ["Exit fallback"]
    assert groups["Exit fallback"]["use"] == ["exits [подписка]"]
    assert groups["Exit fallback"]["proxies"] == ["Speed"] and groups["Exit fallback"]["type"] == "fallback"
    assert groups["Speed"]["type"] == "url-test" and groups["Speed"]["proxies"] == ["Chain"]
    assert cfg["proxies"][-1]["dialer-proxy"] == "Entry [подписка]"
    assert cfg["proxy-providers"]["exits [подписка]"]["override"]["dialer-proxy"] == "Entry [подписка]"
    assert cfg["sub-rules"]["TemplateRules"] == ["RULE-SET,corp,Entry", "DOMAIN,chain.example,Chain"]
    assert cfg["mixed-port"] == 7899 and cfg["listeners"][0]["proxy"] == "Entry [подписка]"
    assert cfg["dns"]["nameserver-policy"] == {
        "rule-set:corp [подписка]": "https://dns.example/dns-query#Entry%20%5B%D0%BF%D0%BE%D0%B4%D0%BF%D0%B8%D1%81%D0%BA%D0%B0%5D",
    }
    profile = runtime.PROFILES_DIR / "chain.yaml"
    local = profiles.own_rules(str(config.parent), profile.name, config_file=str(config))
    profiles.own_rules(str(config.parent), profile.name, {"revision": local["revision"], "rules": [
        {"type": "DOMAIN", "value": "local.example", "target": "REJECT"},
    ]}, config_file=str(config))
    (templates / "external.yaml").write_text("deleted template", encoding="utf-8")
    provider["proxies"][0]["port"] = 2080
    checked = profiles.refresh(str(config.parent), profile.name, config_file=str(config))
    assert checked["ok"] and checked["changed"] and "DOMAIN,local.example,REJECT" in profile.read_text(encoding="utf-8")
    previous = profile.read_bytes()
    source_fallback["proxies"].remove("Speed")
    failure = profiles.refresh(str(config.parent), profile.name, config_file=str(config))
    assert not failure["ok"] and "звено" in failure["last_error"] and profile.read_bytes() == previous


def test_template_requires_an_unambiguous_group_and_checks_dependencies(wizard):
    post, _, _, _, templates, _ = wizard
    (templates / "external.yaml").write_text(
        "proxy-groups: [{name: VPN, type: select, include-all: true}]\nrules: ['MATCH,VPN']\n", encoding="utf-8",
    )
    native = """proxies:
- {name: One, type: socks5, server: one.example, port: 1080}
proxy-groups:
- {name: Alpha, type: select, proxies: [One]}
- {name: Beta, type: select, proxies: [One]}
rules: ['MATCH,Beta']
"""

    def prepare(text, **data):
        found = post("read", text=text).get_json()["source"]
        return post("prepare", name="native", source_token=found["source_token"], template="external.yaml", **data)

    assert prepare(native).get_json()["code"] == "primary_group_required"
    assert prepare("# primary-group: Alpha\n" + native).get_json()["routing_preview"]["graph"]["primary"] == "Alpha"
    assert prepare("# primary-group: Alpha\n" + native, primary_group="Beta").get_json()["routing_preview"]["graph"]["primary"] == "Beta"
    cycle = native.replace("port: 1080", "port: 1080, dialer-proxy: Alpha")
    assert "Цикл" in prepare(cycle, primary_group="Alpha").get_json()["error"]
    assert "missing" in prepare(native.replace("proxies: [One]", "use: [missing]"), primary_group="Alpha").get_json()["error"]
    unknown = native.replace("port: 1080", "port: 1080, via-proxy: Alpha")
    assert "via-proxy" in prepare(unknown, primary_group="Alpha").get_json()["error"]


def test_http_provider_keeps_dialer_and_isolates_its_cache_and_headers(wizard, monkeypatch):
    post, _, _, config, templates, validated = wizard
    monkeypatch.setattr(runtime, "MIHOMO_ROOT", config.parent)
    (templates / "external.yaml").write_text(
        "proxy-groups: [{name: VPN, type: select, include-all: true}]\nrules: ['MATCH,VPN']\n", encoding="utf-8",
    )
    fixture = Path(__file__).parent / "fixtures/subscription-baseline/chain-provider.yaml"
    provider = yaml.safe_load(fixture.read_text(encoding="utf-8"))
    spec = provider["proxy-providers"]["exits"]
    spec.pop("payload")
    spec.update(type="http", url="https://feed.example/providers", path="../../private.yaml",
                proxy="Entry", header={"User-Agent": ["Subscriber/1"]})

    def prepare(name):
        found = post("read", text=yaml.safe_dump(provider)).get_json()["source"]
        return post("prepare", name=name, source_token=found["source_token"], template="external.yaml")

    paths = []
    for name in ("first", "second"):
        prepared = prepare(name)
        assert prepared.status_code == 200, prepared.get_json()
        validated_response = post("validate", candidate=prepared.get_json()["candidate"])
        assert validated_response.status_code == 200
        assert post("save", candidate=validated_response.get_json()["candidate"]).status_code == 200
        actual = validated[-1]["proxy-providers"]["exits"]
        assert actual["proxy"] == "Entry" and actual["override"]["dialer-proxy"] == "Entry"
        assert actual["header"] == {"User-Agent": ["Subscriber/1"]}
        assert actual["path"].startswith("./proxy_providers/xkeen/graph/")
        paths.append(actual["path"])
        assert validated[-1]["proxy-groups"][2]["empty-fallback"] == "REJECT"
    assert paths[0] != paths[1]
    assert (config.parent / Path(paths[0]).parent).is_dir()
    spec["header"]["X-Token"] = ["private"]
    result = prepare("third")
    assert result.status_code == 422 and "редиректе" in result.get_json()["error"]
    assert "private" not in result.get_data(as_text=True)


@pytest.mark.parametrize("template", ["custom.yaml", "template.yaml", "zkeen.yaml"])
def test_bundled_template_replaces_example_provider_with_full_subscription(wizard, monkeypatch, template):
    post, _, _, config, templates, validated = wizard
    monkeypatch.setattr(runtime, "MIHOMO_ROOT", config.parent)
    bundled = Path(__file__).resolve().parents[1] / "xkeen-ui/opt/etc/mihomo/templates"
    (templates / template).write_bytes((bundled / template).read_bytes())
    fixture = Path(__file__).parent / "fixtures/subscription-baseline/chain-provider.yaml"
    source = post("read", text=fixture.read_text(encoding="utf-8")).get_json()["source"]
    prepared = post("prepare", name="home", source_token=source["source_token"],
                    template=template, primary_group="VPN", template_dns=True)
    assert prepared.status_code == 200, prepared.get_json()
    review = prepared.get_json()
    assert review["routing_preview"]["graph"]["attached"]
    result = post("validate", candidate=review["candidate"])
    assert result.status_code == 200
    assert post("save", candidate=result.get_json()["candidate"]).status_code == 200
    imported = validated[-1]
    assert set(imported["proxy-providers"]) == {"exits"}
    assert imported["proxy-providers"]["exits"]["override"]["dialer-proxy"] == "Entry"
    assert any("Exit fallback" in group["proxies"] for group in imported["proxy-groups"])
    assert (runtime.PROFILES_DIR / "home.yaml").exists()


def test_invalid_configured_provider_identifies_its_section_without_exposing_url(wizard, monkeypatch):
    post, _, _, config, templates, _ = wizard
    monkeypatch.setattr(runtime, "MIHOMO_ROOT", config.parent)
    template = {
        "proxy-providers": {"proxy-sub": {"type": "http", "url": "https://token@feed.example/proxies"}},
        "proxy-groups": [{"name": "Combined", "type": "select", "include-all": True, "use": ["proxy-sub"]}],
        "rules": ["MATCH,Combined"],
    }
    path = templates / "local.yaml"
    path.write_text(yaml.safe_dump(template), encoding="utf-8")
    fixture = Path(__file__).parent / "fixtures/subscription-baseline/chain-provider.yaml"
    source = post("read", text=fixture.read_text(encoding="utf-8")).get_json()["source"]
    options = {"name": "home", "source_token": source["source_token"], "template": path.name}
    rejected = post("prepare", **options)
    assert rejected.status_code == 422
    assert "proxy-providers «proxy-sub»" in rejected.get_json()["error"]
    assert "token@" not in rejected.get_json()["error"]
    template["proxy-providers"]["proxy-sub"]["url"] = "https://feed.example/proxies"
    path.write_text(yaml.safe_dump(template), encoding="utf-8")
    prepared = post("prepare", **options)
    assert prepared.status_code == 200, prepared.get_json()
    imported = yaml.safe_load(prepared.get_json()["yaml"])
    assert set(imported["proxy-providers"]) == {"proxy-sub", "exits"}


def test_full_yaml_can_use_a_provider_proposal_without_changing_the_default(wizard, monkeypatch):
    from services import mihomo_external_routing as external

    post, _, _, _, _, validated = wizard
    native = (Path(__file__).parent / "fixtures/subscription-baseline/chain-provider.yaml").read_text(encoding="utf-8")
    proposal = "prizrak-box://autorouting/add/https://rules.example/profile.json"
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", lambda *args, **kwargs: (
        native, {"source_headers": {"prizrak-routing": proposal}},
    ))
    downloaded = []

    def fetch(url):
        downloaded.append(url)
        return '{"ProxySites":["full:video.example"],"GlobalProxy":true}', {}

    monkeypatch.setattr(external, "fetch_resource", fetch)
    found = post("read", url="https://feed.example/chain").get_json()["source"]
    assert len(found["routing_proposals"]) == 1
    belongs_to_provider = post("prepare", name="original", source_token=found["source_token"]).get_json()
    assert not downloaded and "graph" not in belongs_to_provider["routing_preview"]
    prepared = post("prepare", name="merged", source_token=found["source_token"], provider_routing=0).get_json()
    assert prepared["routing_preview"]["graph"]["attached"] == ["VPN"]
    assert post("validate", candidate=prepared["candidate"]).status_code == 200
    assert validated[-1]["rules"] == ["DOMAIN,video.example,VPN", "MATCH,VPN"]
    assert len(downloaded) == 1


def test_template_and_304_subscription_apply_together_and_bad_candidate_rolls_back(wizard, monkeypatch):
    from types import SimpleNamespace
    from services import mihomo_clash_client, mihomo_clash_target, mihomo_template_updates as updates

    post, _, client, config, templates, _ = wizard
    profile_source = (Path(__file__).parent / "fixtures/subscription-baseline/chain-provider.yaml").read_text(encoding="utf-8")
    main, backup, feed = "https://main.example/template", "https://mirror.example/template", "https://feed.example/sub"
    template = "proxy-groups: [{name: Route, type: select, include-all: true}]\nrules: ['MATCH,Route']\n"
    remote = {main: template, backup: template, feed: profile_source}
    calls = []

    def fetch(url, **kwargs):
        calls.append((url, kwargs.get("validators")))
        validators = {"url": url, "etag": "v1", "request_key": "settings"}
        headers = {"Template-Update-Interval": "3"}
        if remote[url] == "304":
            assert kwargs["validators"] == validators
            return "", {"not_modified": True, "validators": validators}
        return remote[url], {"source_headers": headers, "validators": validators}

    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
    monkeypatch.setattr(profiles.runtime, "BACKUP_DIR", config.parent / "backup")
    monkeypatch.setattr(mihomo_clash_target, "discover_mihomo_clash_target", lambda *_: SimpleNamespace(target="demo"))
    reloaded = []
    monkeypatch.setattr(mihomo_clash_client, "MihomoClashClient",
                        lambda _: SimpleNamespace(reload_config_file=reloaded.append))
    source = post("read", text=f"prizrak-box://template/add/{main}#update-interval=5&fallback={backup}").get_json()["source"]
    candidate = post("prepare", name="Remote", source_token=source["source_token"], template_interval="9").get_json()["candidate"]
    token = post("validate", candidate=candidate).get_json()["candidate"]
    assert post("save", candidate=token).status_code == 200
    row, = [item for item in client.get("/api/mihomo/subscription/catalog").get_json()["items"] if item["refreshable"]]
    assert row["update_interval"] == "9"
    found = post("read", url=feed).get_json()["source"]
    candidate = post("prepare", name="graph", source_token=found["source_token"], template=row["id"], auto_update=True).get_json()["candidate"]
    token = post("validate", candidate=candidate).get_json()["candidate"]
    assert post("save", candidate=token).status_code == 200
    original = runtime.PROFILES_DIR / "graph.yaml"
    assert not reloaded
    remote.update({main: "<html>bad</html>", backup: template.replace("MATCH,Route", "DOMAIN,blocked.example,REJECT', 'MATCH,Route"),
                   feed: "304"})
    state = updates.catalog_state(templates, {"file": row["name"], "id": row["id"]})
    finished = updates.update_catalog(templates, row["name"], now=state["next_update_ts"] + 1)
    assert finished["fallback"] == "mirror.example"
    assert [call[0] for call in calls[-2:]] == [main, backup]
    refreshed = profiles.refresh(str(config.parent), original.name, config_file=str(original), templates_dir=templates)
    assert refreshed["ok"] and refreshed["changed"] and reloaded == [str(original)]
    assert "blocked.example" in original.read_text(encoding="utf-8")
    assert not updates.update_catalog(templates, row["name"])["candidate_ready"]
    refreshed = profiles.refresh(str(config.parent), original.name, config_file=str(original), templates_dir=templates)
    assert refreshed["ok"] and not refreshed["changed"] and reloaded == [str(original)]

    remote[backup] = template.replace("MATCH,Route", "MATCH,Unknown")
    state = updates.catalog_state(templates, {"file": row["name"], "id": row["id"]})
    updates.update_catalog(templates, row["name"], now=state["next_update_ts"] + 1)
    content = original.read_bytes()
    rejected = profiles.refresh(str(config.parent), original.name, config_file=str(original), templates_dir=templates)
    assert not rejected["ok"] and original.read_bytes() == content and len(reloaded) == 1
    row_now = next(item for item in client.get("/api/mihomo/subscription/catalog").get_json()["items"] if item["id"] == row["id"])
    assert row_now["last_error"]


def test_subscription_address_migration_is_opt_in_and_restorable(wizard, monkeypatch):
    post, _, client, config, _, _ = wizard
    old, new = "https://feed.example/path?private=one", "https://next.example/path?private=one"
    calls = []

    def fetch(url, **kwargs):
        calls.append((url, kwargs))
        headers = {"New-Domain": "next.example"} if url == old else {}
        return "proxies: [{name: A, type: direct}]\nrules: ['MATCH,A']\n", {"source_headers": headers}

    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
    monkeypatch.setattr(profiles, "get_device_info", lambda: {"headers": {"X-HWID": "test-only"}})
    found = post("read", url=old, user_agent_preset="hwid").get_json()["source"]
    candidate = post("prepare", name="address", source_token=found["source_token"]).get_json()["candidate"]
    token = post("validate", candidate=candidate).get_json()["candidate"]
    saved = post("save", candidate=token).get_json()
    assert saved["subscription"]["migration_host"] == "next.example"
    assert "private=one" not in str(saved)
    assert len(calls) == 1 and calls[0][1]["request_headers"] == {"X-HWID": "test-only"}
    api = "/api/mihomo/profiles/address.yaml/subscription/address"
    accepted = client.post(api, json={"action": "accept"}).get_json()
    assert accepted["ok"] and accepted["can_restore_url"]
    assert calls[-1][0] == new and "request_headers" not in calls[-1][1]
    restored = client.post(api, json={"action": "restore"}).get_json()
    assert restored["ok"] and not restored["can_restore_url"]
    assert calls[-1][0] == old and calls[-1][1]["request_headers"] == {"X-HWID": "test-only"}


def test_advanced_node_template_refresh_uses_cached_nodes_in_the_existing_batch(wizard, monkeypatch):
    from services import mihomo_own_rules as rules
    from services import mihomo_template_updates as updates

    post, _, client, config, templates, _ = wizard
    monkeypatch.setattr(runtime, "MIHOMO_ROOT", config.parent)
    feed, template_url = "https://feed.example/nodes", "https://rules.example/template"
    template = "proxy-groups: [{name: VPN, type: select, include-all: true}]\nrules: ['MATCH,VPN']\n"
    bodies = {feed: "proxies: [{name: Node, type: direct}]\n", template_url: template}
    requested = []

    def fetch(url, **_):
        requested.append(url)
        return bodies[url], {}

    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
    found = post("read", url=template_url, catalog_intent=True).get_json()["source"]
    candidate = post("prepare", name="Template", source_token=found["source_token"]).get_json()["candidate"]
    token = post("validate", candidate=candidate).get_json()["candidate"]
    assert post("save", candidate=token).status_code == 200
    row, = [item for item in client.get("/api/mihomo/subscription/catalog").get_json()["items"] if item["refreshable"]]
    found = post("read", url=feed).get_json()["source"]
    prepared = post("prepare", name="nodes-track", source_token=found["source_token"], template=row["id"]).get_json()
    token = post("validate", candidate=prepared["candidate"]).get_json()["candidate"]
    assert post("save", candidate=token).status_code == 200
    path = runtime.PROFILES_DIR / "nodes-track.yaml"
    original = path.read_text(encoding="utf-8")
    local_rules = profiles.own_rules(str(config.parent), path.name, config_file=str(config))
    saved = profiles.own_rules(str(config.parent), path.name, {"revision": local_rules["revision"], "rules": [
        {"type": "DOMAIN", "value": "blocked.example", "target": "REJECT"},
    ]}, config_file=str(config))
    bodies[template_url] = template.replace("MATCH,VPN", "MATCH,REJECT")
    meta = updates.catalog_state(templates, {"file": row["name"], "id": row["id"]})
    updates.update_catalog(templates, row["name"], now=meta["next_update_ts"] + 1)
    calls = []
    monkeypatch.setattr(subscriptions, "_apply_or_restart", lambda *_, **__: calls.append("apply") or {"hot_applied": True})
    options = {"mihomo_config_file": str(path), "restart_xkeen": lambda: True, "templates_dir": templates}
    result, = subscriptions.refresh_due_subscriptions(str(config.parent), **options)
    assert result["ok"], result
    assert calls == ["apply"] and requested.count(feed) == 1
    content = path.read_text(encoding="utf-8")
    assert not rules.has_marker(content)
    assert profiles.own_rules(str(config.parent), path.name, config_file=str(config))["rules"] == saved["rules"]
    cfg = yaml.safe_load(content)
    assert cfg["rules"] == ["DOMAIN,blocked.example,REJECT", "MATCH,REJECT"]
    assert cfg["proxy-providers"] == yaml.safe_load(original)["proxy-providers"]
    assert subscriptions.refresh_due_subscriptions(str(config.parent), **options) == []


def test_prepared_rule_cache_keys_include_origin_and_leave_working_copy_on_failure(tmp_path, monkeypatch):
    from services import mihomo_update_resources as resources

    monkeypatch.setattr(runtime, "MIHOMO_ROOT", tmp_path)
    calls = []

    def download(url, *_):
        calls.append(url)
        return b"<html>error</html>" if "broken" in url else b"+.example.org\n"

    monkeypatch.setattr(resources, "_download", download)
    config = """rule-providers:
  region: {type: http, behavior: domain, format: text, url: 'https://first.example/rules'}
rules: ['RULE-SET,region,REJECT', 'MATCH,DIRECT']
"""
    first = resources.prepare_rules(config)
    assert resources.prepare_rules(config) == first and len(calls) == 1
    second = resources.prepare_rules(config.replace("first.example", "second.example"))
    path = lambda candidate: tmp_path / yaml.safe_load(candidate)["rule-providers"]["region"]["path"]
    assert path(first) != path(second) and path(first).read_bytes() == path(second).read_bytes()
    with pytest.raises(profiles.SourceError):
        resources.prepare_rules(config.replace("first.example", "broken.example"))
    assert path(first).is_file() and path(second).is_file()
    assert len(list(path(first).parent.glob("*.text"))) == 2


def test_routerless_template_is_saved_to_catalog_only_and_can_be_selected(wizard):
    post, _, client, _, templates, validated = wizard
    text = "find-process-mode: off\nproxy-groups: [{name: Choice, type: select, proxies: [DIRECT]}]\nrules: ['MATCH,Choice']\n"
    source = post("read", text=text).get_json()["source"]
    assert source["catalog_type"] == "template"
    prepared = post("prepare", name="local", source_token=source["source_token"]).get_json()["candidate"]
    token = post("validate", candidate=prepared).get_json()["candidate"]
    assert post("save", candidate=token).get_json()["item"] == "local.yaml"
    items = client.get("/api/mihomo/subscription/catalog").get_json()["items"]
    item = next(item for item in items if item["name"] == "local.yaml")
    assert item["type"] == "template" and item["usable"] and not item["builtin"]
    assert item["source"] == "Вставленный текст" and item["last_success_ts"] is None
    assert (templates / "local.yaml").read_text(encoding="utf-8") == text
    assert not validated and not list(runtime.PROFILES_DIR.iterdir())
    source = post("read", text="proxies: [{name: Test, type: direct}]").get_json()["source"]
    prepared = post("prepare", name="home", template="local.yaml", source_token=source["source_token"])
    assert prepared.status_code == 200, prepared.get_json()
    token = post("validate", candidate=prepared.get_json()["candidate"]).get_json()["candidate"]
    assert post("save", candidate=token).get_json()["profile"] == "home.yaml"
    assert validated[0]["rules"] == ["MATCH,Choice"]
    assert validated[0]["proxy-groups"][0]["use"] == ["proxy-sub"]
    assert validated[0]["find-process-mode"] == "off"


def test_discarding_source_prevents_preparation(wizard):
    post, *_ = wizard
    source = post("read", url="prizrak-box://template/add/placeholder").get_json()["source"]
    assert source["catalog_type"] == "template"
    token = source["source_token"]
    assert post("discard", token=token).status_code == 200
    assert post("prepare", name="discarded", source_token=token).status_code == 409


@pytest.mark.parametrize("scheme, operation, query", [
    ("happ", "routing", False), ("incy", "routing", True), ("prizrak-box", "routing", False),
    ("happ", "autorouting", False), ("incy", "autorouting", False), ("prizrak-box", "autorouting", False),
])
def test_routing_import_preserves_origin_and_can_be_used(wizard, monkeypatch, scheme, operation, query):
    post, _, client, config, templates, validated = wizard
    raw = {"Name": "Office", "gLoBaLpRoXy": "FALSE", "routeORDER": "PROXY-BLOCK-DIRECT", "DomainStrategy": "AsIs",
           "DirectSites": ["domain:lan"], "ProxyIp": ["2001:db8::/32"], "BlockSites": ["full:ads.example"],
           "RemoteDNSType": "DoH", "RemoteDNSDomain": "https://dns.example/dns-query", "RemoteDNSIP": "1.1.1.1",
           "DomesticDNSType": "DoU", "DomesticDNSIP": "8.8.8.8", "FakeDNS": False}
    payload = json.dumps(raw)
    if operation == "autorouting":
        def fetch(url, **options):
            assert url == "https://provider.example/routes.json"
            assert options["policy"].allow_http is False
            return payload, {}
        monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
        link = f"{scheme}://{operation}/onadd/https://provider.example/routes.json"
    else:
        encoded = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
        link = f"{scheme}://{operation}/onadd" + ("?data=" if query else "/") + encoded
    source = post("read", url=link).get_json()["source"]
    assert source["review_application"]
    prepared = post("prepare", name="Office", source_token=source["source_token"])
    assert prepared.status_code == 200, prepared.get_json()
    review = prepared.get_json()["routing_preview"]
    assert review["final"] == "MATCH,DIRECT" and review["dns_changed"]
    assert "dns.nameserver → https://dns.example через VPN" in review["dns_changes"]
    token = post("validate", candidate=prepared.get_json()["candidate"]).get_json()["candidate"]
    assert not list(templates.iterdir())
    item = post("save", candidate=token).get_json()["item"]
    assert not list(runtime.PROFILES_DIR.iterdir())
    assert config.read_text(encoding="utf-8") == "mixed-port: 7899\ndns: {enable: false}\n"
    record = next(row for row in client.get("/api/mihomo/subscription/catalog").get_json()["items"] if row["name"] == item)
    assert record["origin_format"] == scheme and record["usable"] and record["id"] != "Office"
    assert json.loads((templates / item).read_text(encoding="utf-8"))["source"] == raw

    nodes = post("read", text="proxies: [{name: Node, type: direct}]").get_json()["source"]
    prepared = post("prepare", name="profile", source_token=nodes["source_token"], template=record["id"], template_dns=True)
    assert prepared.status_code == 200, prepared.get_json()
    token = post("validate", candidate=prepared.get_json()["candidate"]).get_json()["candidate"]
    assert post("save", candidate=token).get_json()["profile"] == "profile.yaml"
    assert validated[0]["rules"] == ["IP-CIDR6,2001:db8::/32,VPN,no-resolve", "DOMAIN,ads.example,REJECT",
                                     "DOMAIN-SUFFIX,lan,DIRECT", "MATCH,DIRECT"]
    assert validated[0]["dns"]["direct-nameserver"] == ["tcp://8.8.8.8"]


def test_onadd_uses_ordered_fallback_and_catalog_names_do_not_replace(wizard, monkeypatch):
    post, _, _, config, templates, _ = wizard
    template = "proxy-groups: [{name: Egress, type: select}]\nrules: ['MATCH,Egress']\n"
    seen = []

    def fetch(url, **kwargs):
        seen.append(url)
        assert "request_headers" not in kwargs
        return (template if len(seen) % 3 == 0 else "<html>Not a template</html>", {})

    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
    primary = "https://main.example/t.yaml?x=1&key=test"
    mirror = "https://mirror.example/t.yaml?key=test"
    deep_link = f"prizrak-box://template/onadd/{primary}#name=Display&update-interval=0&fallback={mirror}&fallback={mirror}"
    names = []
    for _ in range(2):
        source = post("read", url=deep_link).get_json()["source"]
        assert source["suggested_name"] == "Display"
        assert "key=test" not in str(source)
        prepared = post("prepare", name="Display", source_token=source["source_token"]).get_json()
        assert prepared["routing_preview"]["fallback"] == "mirror.example"
        token = post("validate", candidate=prepared["candidate"]).get_json()["candidate"]
        names.append(post("save", candidate=token).get_json()["item"])
        assert post("save", candidate=token).status_code == 409
    assert seen == [primary, mirror, mirror] * 2
    metadata = [json.loads((templates / (name + ".meta.json")).read_text(encoding="utf-8")) for name in names]
    assert len(set(names)) == 2 and metadata[0]["id"] != metadata[1]["id"]
    assert all(meta["refs"] == [primary, mirror, mirror] and meta["update_interval"] == "0" for meta in metadata)
    assert "MATCH" not in config.read_text(encoding="utf-8")


def test_provider_routing_is_opt_in_and_uses_header_priority(wizard, monkeypatch):
    post, _, _, _, _, validated = wizard
    proposal = "prizrak-box://autorouting/add/https://rules.example/primary.json#name=Preferred"
    alternate = "happ://autorouting/add/https://rules.example/secondary.json"
    requested = []

    def fetch(url, **kwargs):
        requested.append(url)
        if url == "https://feed.example/":
            return "vless://11111111-1111-1111-1111-111111111111@node.example:443#Synthetic\n" + alternate, {
                "source_headers": {"Prizrak-Routing": proposal, "Routing": alternate,
                                   "Prizrak-Routing-Override": "keys=false;templates=false;rule=onlyadding"}}
        assert url == "https://rules.example/primary.json"
        return '{"GlobalProxy": false, "BlockSites": ["full:example.test"]}', {}

    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
    source = post("read", url="https://feed.example/").get_json()["source"]
    assert source["proposal_field"] == "prizrak-routing"
    assert source["routing_proposals"] == [{"name": "Preferred", "kind": "routing"}]
    assert source["provider_recommendations"] == {"keys": "false", "templates": "false", "rule": "onlyadding"}
    manual = post("prepare", name="manual", source_token=source["source_token"]).get_json()
    assert manual["routing_preview"]["final"] == "MATCH,Остальное"
    assert requested == ["https://feed.example/"]
    chosen = post("prepare", name="selected", source_token=source["source_token"], provider_routing=0).get_json()
    assert chosen["routing_preview"]["final"] == "MATCH,DIRECT"
    assert requested == ["https://feed.example/", "https://rules.example/primary.json"]
    token = post("validate", candidate=chosen["candidate"]).get_json()["candidate"]
    assert post("save", candidate=token).get_json()["profile"] == "selected.yaml"
    assert validated[0]["rules"][0] == "DOMAIN,example.test,REJECT"


def test_remnawave_anchors_filters_and_empty_policy(wizard):
    post, _, client, _, _, validated = wizard
    text = """x-anchors:
  base: &select {type: select, filter: '^North'}
proxy-groups:
  - {<<: *select, name: VPN, exclude-filter: Trial, exclude-type: direct}
  - {name: Local, type: select, remnawave: {include-proxies: false}, proxies: [DIRECT]}
  - {name: Optional, type: select, filter: '^Other', empty-fallback: REJECT}
rules: ['MATCH,VPN']
"""
    found = post("read", text=text).get_json()["source"]
    prepared = post("prepare", name="Anchored", source_token=found["source_token"]).get_json()
    token = post("validate", candidate=prepared["candidate"]).get_json()["candidate"]
    saved = post("save", candidate=token).get_json()["item"]
    record = next(row for row in client.get("/api/mihomo/subscription/catalog").get_json()["items"] if row["name"] == saved)
    nodes = post("read", text="proxies: [{name: North 1, type: socks5, server: edge.example, port: 1080}]").get_json()["source"]
    prepared = post("prepare", name="home", template=record["id"], source_token=nodes["source_token"]).get_json()
    post("validate", candidate=prepared["candidate"])
    vpn, local, optional = validated[0]["proxy-groups"]
    assert vpn["filter"] == "^North" and vpn["use"] == ["proxy-sub"]
    assert "use" not in local and local["proxies"] == ["DIRECT"]
    assert optional["empty-fallback"] == "REJECT"
    rejected = post("read", text="proxies: [{name: South 1, type: socks5, server: edge.example, port: 1080}]").get_json()["source"]
    response = post("prepare", name="empty", template=record["id"], source_token=rejected["source_token"])
    assert response.status_code == 422 and "пуста" in response.get_json()["error"]


def test_routing_reports_approximation_and_unknown_fields(wizard):
    post, *_ = wizard
    policy = {"DomainStrategy": "IPIfNonMatch", "BlockIp": ["203.0.113.0/24"], "ProxySites": ["full:video.example"]}
    source = post("read", text=json.dumps(policy)).get_json()["source"]
    result = post("prepare", name="routing", source_token=source["source_token"])
    assert result.get_json()["code"] == "routing_approximation_required"
    prepared = post("prepare", name="routing", source_token=source["source_token"], allow_approximate=True)
    assert prepared.status_code == 200 and "IPIfNonMatch" in prepared.get_json()["warnings"][0]
    source = post("read", text=json.dumps({**policy, "UnknownRouteSwitch": True})).get_json()["source"]
    result = post("prepare", name="routing", source_token=source["source_token"], allow_approximate=True)
    assert result.status_code == 422 and "unknownrouteswitch" in result.get_json()["error"]


def test_prizrak_rules_and_geodata_are_compiled_only_for_supported_origin():
    from services.mihomo_external_routing import compile_routing

    data = {"BlockRules": ["RULE-SET,ads"], "DirectRules": ["DOMAIN-SUFFIX,lan"], "ProxySites": ["geosite:video"],
            "RuleSetUrls": {"ads": {"url": "https://rules.example/ads.mrs", "behavior": "domain"}},
            "Geositeurl": "https://geo.example/geosite.dat"}
    serialized = json.dumps(data)
    with pytest.raises(profiles.SourceError, match="требуют формата Prizrak"):
        compile_routing(serialized, "VPN", origin="happ")
    compiled, warnings = compile_routing(serialized, "VPN", origin="prizrak-box")
    assert not warnings
    assert compiled["rules"] == ["RULE-SET,ads,REJECT", "DOMAIN-SUFFIX,lan,DIRECT", "GEOSITE,video,VPN", "MATCH,VPN"]
    assert compiled["geodata-mode"] and compiled["geox-url"] == {"geosite": data["Geositeurl"]}
    assert compiled["rule-providers"]["ads"]["format"] == "mrs"
