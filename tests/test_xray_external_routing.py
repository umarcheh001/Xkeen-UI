import base64
import json

import pytest

from services.subscription_source import SourceError
from services.xray_external_routing import preview


TARGETS = {"block": "deny", "direct": "wan", "proxy": "exit"}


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
