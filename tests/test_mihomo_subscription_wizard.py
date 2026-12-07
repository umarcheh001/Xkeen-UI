import base64
import json

import pytest
import yaml
from flask import Flask

from routes.mihomo import create_mihomo_blueprint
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
    post, app, _, config, _, validated = wizard
    seen = []

    def fetch(url, **kwargs):
        seen.append((url, kwargs["user_agent"]))
        return "proxies: [{name: Test, type: socks5, server: node.example, port: 1080}]", {"user_agent": "Selected/1"}

    url = "https://feed.example/path?token=hidden"
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
    source = post("read", url=url, user_agent="Selected/1").get_json()["source"]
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
    assert post("save", candidate=token).status_code == 409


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
