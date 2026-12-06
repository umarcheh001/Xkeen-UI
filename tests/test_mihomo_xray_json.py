"""Tests for the Xray-JSON → Mihomo proxy converter."""

from __future__ import annotations

import json

import pytest
import yaml

from services.mihomo_xray_json import (
    SubscriptionPlaceholderError,
    convert_outbound_to_mihomo,
    convert_subscription_source_text,
    convert_subscription_text,
    format_proxies_section,
)
from services.xray_subscriptions import build_subscription_json_outbounds


def _outbound_vless_xhttp_tls():
    return {
        "tag": "proxy",
        "protocol": "vless",
        "settings": {
            "vnext": [
                {
                    "address": "1.2.3.4",
                    "port": 443,
                    "users": [{"id": "11111111-1111-1111-1111-111111111111", "encryption": "none"}],
                }
            ]
        },
        "streamSettings": {
            "network": "xhttp",
            "security": "tls",
            "tlsSettings": {
                "serverName": "edge.example.com",
                "fingerprint": "random",
                "alpn": ["h2", "http/1.1"],
                "allowInsecure": False,
            },
            "xhttpSettings": {"path": "/api/v2/", "mode": "auto", "host": ""},
        },
    }


def _outbound_vless_tcp_reality_vision(short_id="ab12cd34"):
    return {
        "tag": "proxy",
        "protocol": "vless",
        "settings": {
            "vnext": [
                {
                    "address": "5.6.7.8",
                    "port": 443,
                    "users": [
                        {
                            "id": "22222222-2222-2222-2222-222222222222",
                            "encryption": "none",
                            "flow": "xtls-rprx-vision",
                        }
                    ],
                }
            ]
        },
        "streamSettings": {
            "network": "tcp",
            "security": "reality",
            "realitySettings": {
                "serverName": "www.microsoft.com",
                "fingerprint": "chrome",
                "publicKey": "z7ObaBEwG9lXYX2JPQsFNWIXcH25ywpLIf4_g9LgSX4",
                "shortId": short_id,
            },
        },
    }


def _outbound_vless_grpc_without_service():
    return {
        "tag": "proxy",
        "protocol": "vless",
        "settings": {
            "vnext": [
                {
                    "address": "9.9.9.9",
                    "port": 443,
                    "users": [{"id": "33333333-3333-3333-3333-333333333333", "encryption": "none"}],
                }
            ]
        },
        "streamSettings": {
            "network": "grpc",
            "security": "tls",
            "tlsSettings": {"serverName": "grpc.example.com", "fingerprint": "qq"},
            "grpcSettings": {},
        },
    }


def _outbound_hysteria2():
    return {
        "tag": "proxy",
        "protocol": "hysteria",
        "settings": {
            "address": "hy.example.com",
            "port": 443,
            "version": 2,
        },
        "streamSettings": {
            "network": "hysteria",
            "hysteriaSettings": {
                "version": 2,
                "auth": "hy-secret",
            },
            "security": "tls",
            "tlsSettings": {
                "serverName": "hy.example.com",
                "fingerprint": "chrome",
                "alpn": ["h3"],
            },
            "finalmask": {
                "udpmasks": [
                    {"type": "salamander", "settings": {"password": "obfs-secret"}}
                ],
                "quicParams": {
                    "brutalUp": "110 mbps",
                    "brutalDown": "110 mbps",
                },
            },
        },
    }


def _full_xray_config(remarks, outbound):
    """Wrap an outbound in a full Xray config (matching real subscription format)."""
    return {
        "remarks": remarks,
        "log": {"loglevel": "warning"},
        "dns": {"servers": ["8.8.8.8"]},
        "routing": {"domainStrategy": "AsIs", "rules": []},
        "inbounds": [],
        "outbounds": [
            outbound,
            {"protocol": "freedom", "tag": "direct"},
            {"protocol": "blackhole", "tag": "block"},
        ],
    }


def test_convert_vless_xhttp_tls_emits_expected_yaml():
    result = convert_outbound_to_mihomo(_outbound_vless_xhttp_tls(), "Germany")
    assert result is not None
    parsed = yaml.safe_load(result.yaml)
    assert isinstance(parsed, list) and len(parsed) == 1
    p = parsed[0]
    assert p["name"] == "Germany"
    assert p["type"] == "vless"
    assert p["server"] == "1.2.3.4"
    assert p["port"] == 443
    assert p["uuid"] == "11111111-1111-1111-1111-111111111111"
    assert p["network"] == "xhttp"
    assert p["tls"] is True
    assert p["servername"] == "edge.example.com"
    assert p["alpn"] == ["h2", "http/1.1"]
    assert p["xhttp-opts"]["path"] == "/api/v2/"
    assert p["xhttp-opts"]["mode"] == "auto"
    # encryption: "" must remain a string, not get parsed as null
    assert p["encryption"] == ""
    assert "tfo" not in p


@pytest.mark.parametrize("enabled", [False, True])
def test_convert_vless_preserves_explicit_tcp_fast_open(enabled):
    outbound = _outbound_vless_xhttp_tls()
    outbound["streamSettings"]["sockopt"] = {"tcpFastOpen": enabled}
    parsed = yaml.safe_load(convert_outbound_to_mihomo(outbound, "Node").yaml)[0]
    assert parsed["tfo"] is enabled


def test_convert_xhttp_reality_zero_padding_uses_xray_default():
    outbound = _outbound_vless_xhttp_tls()
    outbound["streamSettings"]["security"] = "reality"
    outbound["streamSettings"]["realitySettings"] = {"publicKey": "test-key", "shortId": "abcd"}
    outbound["streamSettings"]["xhttpSettings"]["extra"] = {"xPaddingBytes": "0-0"}
    parsed = yaml.safe_load(convert_outbound_to_mihomo(outbound, "Reality").yaml)[0]
    assert parsed["xhttp-opts"]["x-padding-bytes"] == "100-1000"


def test_convert_xhttp_keeps_nested_extra_wire_settings_and_xmux():
    outbound = _outbound_vless_xhttp_tls()
    outbound["streamSettings"]["xhttpSettings"] = {
        "path": "/vod/cid/", "host": "edge.example.com", "mode": "packet-up",
        "extra": {
            "noGRPCHeader": False, "xPaddingObfsMode": True, "xPaddingBytes": "50-800",
            "xPaddingKey": "trl", "xPaddingPlacement": "query", "xPaddingMethod": "tokenish",
            "sessionIDKey": "cid", "sessionIDPlacement": "query", "sessionIDLength": "40-52",
            "sessionIDTable": "0123456789abcdef", "seqKey": "storage", "seqPlacement": "query",
            "uplinkChunkSize": "16384-131072", "uplinkDataPlacement": "body", "uplinkHTTPMethod": "GET",
            "scMaxEachPostBytes": "65536-262144", "scMinPostsIntervalMs": "20-250",
            "xmux": {"cMaxReuseTimes": 0, "hKeepAlivePeriod": 30, "maxConnections": 1},
        },
    }
    p = yaml.safe_load(convert_outbound_to_mihomo(outbound, "Node").yaml)[0]
    assert p["xhttp-opts"] == {
        "path": "/vod/cid/", "host": "edge.example.com", "mode": "packet-up",
        "no-grpc-header": False, "x-padding-obfs-mode": True, "x-padding-bytes": "50-800",
        "x-padding-key": "trl", "x-padding-placement": "query", "x-padding-method": "tokenish",
        "session-key": "cid", "session-placement": "query", "session-length": "40-52",
        "session-table": "0123456789abcdef", "seq-key": "storage", "seq-placement": "query",
        "uplink-chunk-size": "16384-131072", "uplink-data-placement": "body", "uplink-http-method": "GET",
        "sc-max-each-post-bytes": "65536-262144", "sc-min-posts-interval-ms": "20-250",
        "reuse-settings": {"c-max-reuse-times": 0, "h-keep-alive-period": 30, "max-connections": 1},
    }


def test_convert_vless_tcp_reality_vision_emits_expected_yaml():
    result = convert_outbound_to_mihomo(_outbound_vless_tcp_reality_vision(), "Reality-Node")
    assert result is not None
    parsed = yaml.safe_load(result.yaml)[0]
    assert parsed["name"] == "Reality-Node"
    assert parsed["network"] == "tcp"
    assert parsed["tls"] is True
    assert parsed["flow"] == "xtls-rprx-vision"
    assert parsed["servername"] == "www.microsoft.com"
    ro = parsed["reality-opts"]
    assert ro["public-key"] == "z7ObaBEwG9lXYX2JPQsFNWIXcH25ywpLIf4_g9LgSX4"
    # short-id roundtrip preserves string type even for hex-with-letters values
    assert ro["short-id"] == "ab12cd34"
    assert isinstance(ro["short-id"], str)
    assert ro["support-x25519mlkem768"] is True


@pytest.mark.parametrize("enabled", [True, False])
def test_convert_vless_reality_preserves_explicit_mlkem_support(enabled):
    outbound = _outbound_vless_tcp_reality_vision()
    outbound["streamSettings"]["realitySettings"]["support-x25519mlkem768"] = enabled

    result = convert_outbound_to_mihomo(outbound, "Reality-PQ")
    assert result is not None
    parsed = yaml.safe_load(result.yaml)[0]

    assert parsed["reality-opts"]["support-x25519mlkem768"] is enabled


def test_prizrak_xray_json_preserves_finalmask_mux_and_reality_signature():
    outbound = _outbound_vless_tcp_reality_vision()
    outbound["udp-443"] = "reject"
    outbound["mux"] = {"cool": {"enabled": True, "maxConcurrency": 8}}
    outbound["streamSettings"]["realitySettings"]["mldsa65Verify"] = "verify-key"
    outbound["streamSettings"]["finalmask"] = {
        "tcpmasks": [{"type": "fragment", "settings": {"maxSplit": "2-4"}}],
        "udpmasks": [{"type": "noise", "settings": {"randRange": "4-8"}}],
    }
    parsed = yaml.safe_load(convert_outbound_to_mihomo(outbound, "Prizrak").yaml)[0]
    assert parsed["udp-443"] == "reject"
    assert parsed["reality-opts"]["mldsa65-verify"] == "verify-key"
    assert parsed["finalmask"] == {
        "tcp": [{"type": "fragment", "settings": {"max-split": "2-4"}}],
        "udp": [{"type": "noise", "settings": {"rand-range": "4-8"}}],
    }
    assert parsed["mux.cool"] == {"enabled": True, "max-concurrency": 8}


def test_prizrak_header_custom_mask_keeps_nested_packets_and_crlf():
    outbound = _outbound_vless_tcp_reality_vision()
    outbound["streamSettings"]["finalmask"] = {
        "tcpmasks": [{
            "type": "header-custom",
            "settings": {"clients": [[{"packet": "GET / HTTP/1.1\r\n", "type": "str"}, {"rand": 4}]]},
        }],
    }
    parsed = yaml.safe_load(convert_outbound_to_mihomo(outbound, "Masked").yaml)[0]
    clients = parsed["finalmask"]["tcp"][0]["settings"]["clients"]
    assert clients == [[{"packet": "GET / HTTP/1.1\r\n", "type": "str"}, {"rand": 4}]]


def test_prizrak_mkcp_finalmask_keeps_transport_options():
    outbound = _outbound_vless_tcp_reality_vision()
    outbound["streamSettings"]["network"] = "mkcp"
    outbound["streamSettings"]["security"] = "none"
    outbound["streamSettings"]["kcpSettings"] = {"clientMtu": 77, "clientTti": 100, "congestion": False}
    outbound["streamSettings"]["finalmask"] = {
        "udp": [{"type": "xdns", "resolvers": ["t.example.com:aaaa+udp://77.88.8.8:53"]}],
    }
    parsed = yaml.safe_load(convert_outbound_to_mihomo(outbound, "DNS").yaml)[0]
    assert parsed["network"] == "mkcp"
    assert parsed["mkcp-opts"] == {"mtu": 77, "tti": 100, "congestion": False}
    assert parsed["finalmask"]["udp"][0]["resolvers"] == ["t.example.com:aaaa+udp://77.88.8.8:53"]


def test_convert_vless_grpc_without_service_omits_empty_grpc_opts():
    result = convert_outbound_to_mihomo(_outbound_vless_grpc_without_service(), "Grpc-Node")
    assert result is not None
    parsed = yaml.safe_load(result.yaml)[0]

    assert parsed["network"] == "grpc"
    assert "grpc-opts" not in parsed
    assert "grpc-opts:" not in result.yaml


def test_convert_hysteria_v2_emits_hysteria2_yaml():
    result = convert_outbound_to_mihomo(_outbound_hysteria2(), "Hy2-Node")
    assert result is not None
    parsed = yaml.safe_load(result.yaml)[0]

    assert parsed["name"] == "Hy2-Node"
    assert parsed["type"] == "hysteria2"
    assert parsed["server"] == "hy.example.com"
    assert parsed["port"] == 443
    assert parsed["password"] == "hy-secret"
    assert parsed["udp"] is True
    assert parsed["fast-open"] is True
    assert parsed["sni"] == "hy.example.com"
    assert parsed["alpn"] == ["h3"]
    assert parsed["obfs"] == "salamander"
    assert parsed["obfs-password"] == "obfs-secret"
    assert parsed["up"] == "110 mbps"
    assert parsed["down"] == "110 mbps"

@pytest.mark.parametrize("short_id", ["28000000", "12345", "0"])
def test_numeric_looking_short_ids_stay_strings(short_id):
    """Reality short-id values that look numeric must round-trip as strings."""
    outbound = _outbound_vless_tcp_reality_vision(short_id=short_id)
    result = convert_outbound_to_mihomo(outbound, "n")
    assert result is not None
    parsed = yaml.safe_load(result.yaml)[0]
    sid = parsed["reality-opts"]["short-id"]
    assert isinstance(sid, str), f"expected str, got {type(sid).__name__}: {sid!r}"
    assert sid == short_id


def test_convert_outbound_returns_none_for_unsupported_protocol():
    outbound = {"protocol": "shadowsocks", "settings": {}, "streamSettings": {}}
    assert convert_outbound_to_mihomo(outbound, "x") is None


def test_convert_subscription_text_parses_real_world_array_shape():
    body = json.dumps(
        [
            _full_xray_config("Germany", _outbound_vless_xhttp_tls()),
            _full_xray_config("Reality-Node", _outbound_vless_tcp_reality_vision()),
            _full_xray_config("Hy2-Node", _outbound_hysteria2()),
        ]
    )
    proxies, skipped = convert_subscription_text(body)
    assert len(proxies) == 3
    assert skipped == []
    assert proxies[0].name == "Germany"
    assert proxies[1].name == "Reality-Node"
    assert proxies[2].name == "Hy2-Node"


def test_convert_subscription_text_dedupes_against_existing_names():
    body = json.dumps(
        [
            _full_xray_config("Germany", _outbound_vless_xhttp_tls()),
            _full_xray_config("Germany", _outbound_vless_tcp_reality_vision()),
        ]
    )
    proxies, _ = convert_subscription_text(body, existing_names=["Germany"])
    # First duplicates against the existing name → "_2", second against the
    # newly-added "Germany_2" → "_3" (because "Germany" is already taken).
    assert proxies[0].name == "Germany_2"
    assert proxies[1].name == "Germany_3"


def test_convert_subscription_text_keeps_one_outbound_per_happ_profile():
    """A selector profile with many fallbacks must not inflate the node list."""

    finland = _outbound_vless_tcp_reality_vision()
    finland["settings"]["vnext"][0]["address"] = "finland.example"
    italy = _outbound_vless_tcp_reality_vision()
    italy["settings"]["vnext"][0]["address"] = "italy.example"
    selector_italy = json.loads(json.dumps(italy))
    selector_italy["tag"] = "proxy-2"

    body = json.dumps(
        [
            {
                "remarks": "Автовыбор | Обычный VPN",
                "outbounds": [finland, selector_italy],
            },
            _full_xray_config("Финляндия", finland),
            _full_xray_config("Италия", italy),
        ]
    )

    proxies, skipped = convert_subscription_text(body)

    assert skipped == []
    assert [proxy.name for proxy in proxies] == [
        "Автовыбор | Обычный VPN",
        "Финляндия",
        "Италия",
    ]
    assert len(proxies) == 3


def test_convert_subscription_text_profile_fallback_does_not_consume_name():
    unsupported = {
        "tag": "proxy",
        "protocol": "shadowsocks",
        "settings": {"servers": [{"address": "ss.example", "port": 443}]},
    }
    supported = _outbound_vless_tcp_reality_vision()
    body = json.dumps(
        [{"remarks": "Fallback profile", "outbounds": [unsupported, supported]}]
    )

    proxies, skipped = convert_subscription_text(body)

    assert skipped == []
    assert [proxy.name for proxy in proxies] == ["Fallback profile"]


@pytest.mark.parametrize("dependency", ["balancer", "dialerProxy", "proxySettings"])
def test_convert_subscription_does_not_flatten_structured_profiles(dependency):
    first = _outbound_vless_tcp_reality_vision()
    first["tag"] = "primary"
    second = _outbound_vless_xhttp_tls()
    second["tag"] = "reserve"
    profile = _full_xray_config("Managed route", first)
    profile["outbounds"].append(second)
    if dependency == "balancer":
        profile["routing"] = {
            "balancers": [{"tag": "auto", "selector": ["primary"], "fallbackTag": "reserve"}],
            "rules": [{"type": "field", "network": "tcp,udp", "balancerTag": "auto"}],
        }
    elif dependency == "dialerProxy":
        first["streamSettings"]["sockopt"] = {"dialerProxy": "reserve"}
    else:
        first["proxySettings"] = {"tag": "reserve"}

    plain = _full_xray_config("Standalone", _outbound_vless_xhttp_tls())
    proxies, skipped = convert_subscription_text(json.dumps([profile, plain]))

    assert [proxy.name for proxy in proxies] == ["Standalone"]
    assert skipped == [{"name": "Managed route", "reason": "requires_full_profile"}]
    xray_outbounds, errors, stats = build_subscription_json_outbounds(json.dumps([profile, plain]), tag_prefix="test")
    assert len(xray_outbounds) == 1
    assert errors[0]["tag"] == "Managed route"
    assert stats["warnings"] == [errors[0]["error"]]


def test_convert_subscription_text_raises_for_non_json_body():
    with pytest.raises(ValueError, match="not_xray_json"):
        convert_subscription_text("<html>not json</html>")


def test_convert_subscription_text_raises_for_share_link_body():
    with pytest.raises(ValueError, match="not_xray_json"):
        convert_subscription_text("vless://abc@1.2.3.4:443\nvless://def@5.6.7.8:443\n")


def test_convert_subscription_source_text_parses_base64_share_links():
    links = (
        "vless://11111111-1111-1111-1111-111111111111@one.example:443"
        "?encryption=none&security=tls&type=tcp#One\n"
        "trojan://secret@two.example:443?security=tls&type=tcp#Two"
    )
    import base64

    body = base64.b64encode(links.encode("utf-8")).decode("ascii")
    proxies, skipped, source_format = convert_subscription_source_text(body)

    assert source_format == "share-links"
    assert skipped == []
    assert [proxy.name for proxy in proxies] == ["One", "Two"]
    assert "server: one.example" in proxies[0].yaml


def test_convert_subscription_source_text_rejects_provider_placeholder():
    blocked = (
        "vless://00000000-0000-0000-0000-000000000000@subscription.blocked:443"
        "?security=tls&type=tcp#unsupported%20client"
    )

    with pytest.raises(SubscriptionPlaceholderError) as exc_info:
        convert_subscription_source_text(blocked)

    assert exc_info.value.kind == "unsupported-client"


def test_convert_subscription_text_skips_unsupported_outbounds():
    body = json.dumps(
        [
            _full_xray_config("ok", _outbound_vless_xhttp_tls()),
            _full_xray_config(
                "ss",
                {
                    "tag": "proxy",
                    "protocol": "shadowsocks",
                    "settings": {"servers": [{"address": "x", "port": 443}]},
                },
            ),
        ]
    )
    proxies, skipped = convert_subscription_text(body)
    assert len(proxies) == 1
    assert proxies[0].name == "ok"
    assert len(skipped) == 1
    assert "shadowsocks" in skipped[0]["reason"]


def test_format_proxies_section_indents_each_block():
    body = json.dumps(
        [
            _full_xray_config("A", _outbound_vless_xhttp_tls()),
            _full_xray_config("B", _outbound_vless_tcp_reality_vision()),
        ]
    )
    proxies, _ = convert_subscription_text(body)
    text = format_proxies_section(proxies)
    parsed = yaml.safe_load(text)
    assert "proxies" in parsed
    assert len(parsed["proxies"]) == 2
    assert {p["name"] for p in parsed["proxies"]} == {"A", "B"}
    assert "mode: auto\n\n  - name: B" in text


@pytest.mark.parametrize(
    ("protocol", "outbound", "expected"),
    [
        (
            "vless",
            {
                "type": "vless",
                "tag": "proxy",
                "server": "vless.example.com",
                "server_port": 443,
                "uuid": "11111111-1111-1111-1111-111111111111",
                "tls": {"enabled": True, "server_name": "edge.example.com"},
                "transport": {"type": "ws", "path": "/vless-ws"},
            },
            {
                "type": "vless",
                "server": "vless.example.com",
                "uuid": "11111111-1111-1111-1111-111111111111",
                "servername": "edge.example.com",
                "path": "/vless-ws",
            },
        ),
        (
            "trojan",
            {
                "type": "trojan",
                "tag": "proxy",
                "server": "trojan.example.com",
                "server_port": 443,
                "password": "test-password",
                "tls": {"enabled": True, "server_name": "edge.example.com"},
                "transport": {"type": "ws", "path": "/trojan-ws"},
            },
            {
                "type": "trojan",
                "server": "trojan.example.com",
                "password": "test-password",
                "sni": "edge.example.com",
                "path": "/trojan-ws",
            },
        ),
    ],
)
def test_convert_subscription_source_text_converts_sing_box_client_configs(protocol, outbound, expected):
    body = json.dumps(
        {
            "inbounds": [{"type": "tun", "tag": "tun-in"}],
            "dns": {"servers": [{"tag": "remote", "address": "1.1.1.1"}]},
            "route": {"rules": [{"inbound": "tun-in", "outbound": "proxy"}]},
            "outbounds": [{"type": "direct", "tag": "direct"}, outbound],
        }
    )

    proxies, skipped, source_format = convert_subscription_source_text(body)

    assert source_format == "xray-json"
    assert skipped == []
    assert [proxy.name for proxy in proxies] == ["proxy"]
    parsed = yaml.safe_load(proxies[0].yaml)[0]
    assert parsed["type"] == expected["type"]
    assert parsed["server"] == expected["server"]
    assert parsed["port"] == 443
    assert parsed["network"] == "ws"
    assert parsed["tls"] is True
    assert parsed["ws-opts"]["path"] == expected["path"]
    if protocol == "vless":
        assert parsed["uuid"] == expected["uuid"]
        assert parsed["servername"] == expected["servername"]
    else:
        assert parsed["password"] == expected["password"]
        assert parsed["sni"] == expected["sni"]
