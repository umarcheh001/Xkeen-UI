import base64
import json
from urllib.error import HTTPError

import pytest

from services.subscription_source import SourceError
from services import happ_links
from services.xray_external_routing import preview


TARGETS = {"block": "deny", "direct": "wan", "proxy": "exit"}


def test_native_xray_keeps_routing_and_its_tags_from_a_full_profile():
    routing = {"domainStrategy": "AsIs", "rules": [{"type": "field", "network": "tcp", "balancerTag": "pool"}],
               "balancers": [{"tag": "pool", "selector": ["provider-"]}]}
    profile = {"remarks": "Мой профиль", "routing": routing, "outbounds": [{"tag": "provider-1"}]}
    result = preview(json.dumps(profile), TARGETS)
    assert result["name"] == "Мой профиль"
    assert result["routing"] == routing
    assert "outbounds" not in result
    assert preview(json.dumps(routing), TARGETS)["routing"] == routing
    with pytest.raises(SourceError, match="списком объектов"):
        preview('{"routing":{"rules":["example"]}}', TARGETS)


def test_https_preview_strips_display_label_and_extracts_each_native_profile():
    source = "https://provider.example/xray?fmt=json"
    first = {"rules": [{"outboundTag": "direct"}]}
    second = {"rules": [{"balancerTag": "proxy"}], "balancers": [{"tag": "proxy", "selector": ["node"]}]}

    def fetch(url):
        assert url == source
        return json.dumps({"configs": [
            {"remarks": "Direct", "routing": first, "outbounds": [{"tag": "private"}]},
            {"remarks": "Invalid", "routing": {"rules": ["invalid"]}},
            {"remarks": "Balanced", "routing": second, "burstObservatory": {}},
        ]}), {}

    result = preview(source + "#Display%20name", TARGETS, fetch=fetch)
    assert result["routing"] == first
    assert [item["name"] for item in result["profiles"]] == ["Direct", "Balanced"]
    assert result["profiles"][1]["routing"] == second
    assert "burstObservatory" in result["profiles"][1]["warnings"][-1]
    assert "private" not in json.dumps(result)
    assert result["notice"]


def test_https_preview_distinguishes_provider_failure_and_subscription_with_nodes():
    url = "https://provider.example/sub#Name"
    with pytest.raises(SourceError, match="только узлы") as error:
        preview(url, TARGETS, fetch=lambda _: ("#profile-title: Example\nvless://demo@example.org:443", {}))
    assert error.value.code == "xray_routing_nodes_only"
    with pytest.raises(SourceError, match="HTML"):
        preview(url, TARGETS, fetch=lambda _: ("<html>login</html>", {"content-type": "text/html"}))

    def fetch(clean_url):
        raise HTTPError(clean_url, 403, "Forbidden", {}, None)

    with pytest.raises(SourceError, match="HTTP 403") as error:
        preview(url, TARGETS, fetch=fetch)
    assert "provider.example" not in str(error.value)


@pytest.mark.parametrize("redirect", [False, True])
def test_happ_crypt_uses_routing_preview_after_decryption(monkeypatch, redirect):
    link = r"happ:\/\/crypt4/opaque"
    endpoint = "https://provider.example/happ"
    target = "https://provider.example/profile?token=secret"
    monkeypatch.setattr(happ_links, "resolve_source", lambda *args, **kwargs: {
        "kind": "url", "value": target, "headers": {"User-Agent": "Happ"},
    })
    seen = []

    def fetch(url, *, request_headers=None):
        if url == endpoint:
            raise HTTPError(url, 308, "Redirect", {"Location": link}, None)
        seen.append((url, request_headers))
        return '{"routing":{"rules":[{"outboundTag":"from-decryptor"}]}}', {}

    monkeypatch.setattr("services.xray_external_routing._fetch", fetch)
    result = preview(endpoint if redirect else link, TARGETS)
    assert seen == [(target, {"User-Agent": "Happ"})]
    assert result["routing"]["rules"] == [{"outboundTag": "from-decryptor"}]
    assert target not in str(result)

    monkeypatch.setattr(happ_links, "resolve_source", lambda *args, **kwargs: {
        "kind": "url", "value": "vless://demo@node.example:443", "headers": {},
    })
    with pytest.raises(SourceError, match="только узлы"):
        preview(endpoint if redirect else link, TARGETS)
    assert len(seen) == 1


@pytest.mark.parametrize("scheme", ["happ", "incy", "prizrak-box"])
def test_external_xray_routing_uses_native_fields_and_keeps_dns_separate(scheme):
    data = {"DirectIp": ["192.0.2.0/24"], "BlockSites": ["keyword:ads"], "ProxySites": ["full:video.example"],
            "GlobalProxy": "false", "RouteOrder": "direct-proxy-block", "DomainStrategy": "IPOnDemand",
            "RemoteDns": "https://dns.example/dns-query", "UseChunkFiles": "false"}
    body = base64.urlsafe_b64encode(json.dumps(data).encode()).decode()
    result = preview(f"{scheme}://routing/add/{body}", TARGETS)
    assert result["origin"] == scheme and result["warnings"]
    assert "dns" not in result
    assert result["routing"] == {"domainStrategy": "IPOnDemand", "rules": [
        {"type": "field", "ip": ["192.0.2.0/24"], "outboundTag": "wan"},
        {"type": "field", "domain": ["full:video.example"], "outboundTag": "exit"},
        {"type": "field", "domain": ["ads"], "outboundTag": "deny"},
        {"type": "field", "network": "tcp,udp", "outboundTag": "wan"},
    ]}


def test_xray_rejects_mihomo_rules_and_follows_ordered_routing_fallback():
    with pytest.raises(SourceError) as error:
        preview('{"ProxyRules":["RULE-SET,example"]}', TARGETS)
    assert error.value.code == "xray_requires_mihomo"
    with pytest.raises(SourceError) as error:
        preview('{"UseChunkFiles":true}', TARGETS)
    assert error.value.code == "xray_geo_capability_required"
    seen = []

    def fetch(url):
        seen.append(url)
        return ('<html>unavailable</html>' if len(seen) == 1 else '{"ProxySites":["domain:example"]}'), {}

    result = preview("incy://autorouting/add/https://old.example/p#fallback=https://new.example/p", TARGETS, fetch=fetch)
    assert seen == ["https://old.example/p", "https://new.example/p"]
    assert result["routing"]["rules"][0]["domain"] == ["domain:example"]
