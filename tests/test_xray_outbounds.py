from __future__ import annotations

from urllib.parse import parse_qs, quote, urlparse


def test_build_outbounds_config_from_vless_uses_flat_settings_format():
    from services import xray_outbounds as outbounds

    cfg = outbounds.build_outbounds_config_from_vless(
        "vless://11111111-1111-1111-1111-111111111111@example.com:443"
        "?type=tcp&security=reality&pbk=pubkey&sni=edge.example.com&sid=abcd"
        "&encryption=none&flow=xtls-rprx-vision#demo"
    )

    proxy = cfg["outbounds"][0]
    assert proxy["protocol"] == "vless"
    assert proxy["settings"] == {
        "address": "example.com", "port": 443,
        "id": "11111111-1111-1111-1111-111111111111",
        "encryption": "none", "flow": "xtls-rprx-vision", "level": 0,
    }


def test_vless_tls_share_fields_round_trip():
    from services import xray_outbounds as outbounds

    cfg = outbounds.build_outbounds_config_from_vless(
        "vless://11111111-1111-1111-1111-111111111111@example.com:443"
        "?type=grpc&security=tls&sni=edge.example.com&serviceName=grpc"
        "&ech=ZWNoLWNvbmZpZw%3D%3D&pcs=sha256-a%2Csha256-b&vcn=verify.example.com"
        "&encryption=none#demo"
    )

    tls = cfg["outbounds"][0]["streamSettings"]["tlsSettings"]
    assert tls["echConfigList"] == "ZWNoLWNvbmZpZw=="
    assert tls["pinnedPeerCertSha256"] == "sha256-a,sha256-b"
    assert tls["verifyPeerCertByName"] == "verify.example.com"

    rebuilt = outbounds.build_vless_url_from_config(cfg)
    query = parse_qs(urlparse(rebuilt or "").query)
    assert query["ech"] == ["ZWNoLWNvbmZpZw=="]
    assert query["pcs"] == ["sha256-a,sha256-b"]
    assert query["vcn"] == ["verify.example.com"]


def test_build_vless_url_from_config_accepts_compact_settings_format():
    from services import xray_outbounds as outbounds

    cfg = {
        "outbounds": [
            {
                "tag": "proxy",
                "protocol": "vless",
                "settings": {
                    "address": "example.com",
                    "port": 443,
                    "id": "11111111-1111-1111-1111-111111111111",
                    "encryption": "none",
                    "flow": "xtls-rprx-vision",
                    "level": 0,
                },
                "streamSettings": {
                    "network": "tcp",
                    "security": "reality",
                    "realitySettings": {
                        "publicKey": "pubkey",
                        "fingerprint": "chrome",
                        "serverName": "edge.example.com",
                        "shortId": "abcd",
                        "spiderX": "/",
                    },
                },
            }
        ]
    }

    url = outbounds.build_vless_url_from_config(cfg)
    parsed = urlparse(url or "")
    qs = parse_qs(parsed.query)

    assert parsed.scheme == "vless"
    assert parsed.username == "11111111-1111-1111-1111-111111111111"
    assert parsed.hostname == "example.com"
    assert parsed.port == 443
    assert qs["encryption"] == ["none"]
    assert qs["flow"] == ["xtls-rprx-vision"]
    assert qs["security"] == ["reality"]
    assert qs["sni"] == ["edge.example.com"]
    assert qs["pbk"] == ["pubkey"]
    assert qs["sid"] == ["abcd"]


def test_build_vless_url_from_config_keeps_legacy_vnext_compatibility():
    from services import xray_outbounds as outbounds

    cfg = {
        "outbounds": [
            {
                "tag": "proxy",
                "protocol": "vless",
                "settings": {
                    "vnext": [
                        {
                            "address": "legacy.example.com",
                            "port": 443,
                            "users": [
                                {
                                    "id": "22222222-2222-2222-2222-222222222222",
                                    "encryption": "none",
                                }
                            ],
                        }
                    ]
                },
                "streamSettings": {
                    "network": "ws",
                    "security": "tls",
                    "tlsSettings": {
                        "serverName": "legacy.example.com",
                    },
                    "wsSettings": {
                        "path": "/ws",
                        "headers": {"Host": "cdn.example.com"},
                    },
                },
            }
        ]
    }

    url = outbounds.build_vless_url_from_config(cfg)
    parsed = urlparse(url or "")
    qs = parse_qs(parsed.query)

    assert parsed.scheme == "vless"
    assert parsed.username == "22222222-2222-2222-2222-222222222222"
    assert parsed.hostname == "legacy.example.com"
    assert parsed.port == 443
    assert qs["security"] == ["tls"]
    assert qs["host"] == ["cdn.example.com"]
    assert qs["path"] == ["/ws"]


def test_build_hysteria2_from_link_preserves_tls_fingerprint_and_finalmask():
    from services import xray_outbounds as outbounds

    fm = quote('{"udp":[{"type":"salamander","settings":{"password":"mask-secret"}}]}', safe="")
    cfg = outbounds.build_outbounds_config_from_hysteria2(
        "hysteria2://auth-token@94.159.111.238:1935"
        f"?sni=nosfer-nle.mooo.com&fp=chrome&alpn=h3,h2&fm={fm}"
        "#Hy2"
    )

    proxy = cfg["outbounds"][0]
    stream = proxy["streamSettings"]

    assert proxy["protocol"] == "hysteria"
    assert proxy["settings"]["address"] == "94.159.111.238"
    assert proxy["settings"]["port"] == 1935
    assert stream["hysteriaSettings"]["auth"] == "auth-token"
    assert stream["tlsSettings"]["serverName"] == "nosfer-nle.mooo.com"
    assert stream["tlsSettings"]["fingerprint"] == "chrome"
    assert stream["tlsSettings"]["alpn"] == ["h3", "h2"]
    assert stream["tlsSettings"]["allowInsecure"] is False
    assert stream["tlsSettings"]["show"] is False
    assert stream["finalmask"] == {
        "udp": [
            {"type": "salamander", "settings": {"password": "mask-secret"}}
        ]
    }


def test_build_hysteria2_url_from_config_preserves_tls_fingerprint_and_alpn():
    from services import xray_outbounds as outbounds

    cfg = {
        "outbounds": [
            {
                "tag": "proxy",
                "protocol": "hysteria",
                "settings": {
                    "version": 2,
                    "address": "94.159.111.238",
                    "port": 1935,
                },
                "streamSettings": {
                    "network": "hysteria",
                    "hysteriaSettings": {"version": 2, "auth": "auth-token"},
                    "security": "tls",
                    "tlsSettings": {
                        "serverName": "nosfer-nle.mooo.com",
                        "fingerprint": "chrome",
                        "alpn": ["h3"],
                        "allowInsecure": False,
                        "show": False,
                    },
                    "finalmask": {
                        "udp": [
                            {"type": "salamander", "settings": {"password": "mask-secret"}}
                        ]
                    },
                },
            }
        ]
    }

    url = outbounds.build_hy2_url_from_config(cfg)
    parsed = urlparse(url or "")
    qs = parse_qs(parsed.query)

    assert parsed.scheme == "hy2"
    assert parsed.username == "auth-token"
    assert parsed.hostname == "94.159.111.238"
    assert parsed.port == 1935
    assert qs["sni"] == ["nosfer-nle.mooo.com"]
    assert qs["fp"] == ["chrome"]
    assert qs["alpn"] == ["h3"]
    assert qs["obfs"] == ["salamander"]
    assert qs["obfs-password"] == ["mask-secret"]
def test_convert_nested_proxy_settings_without_dropping_credentials():
    import pytest

    from services.xray_outbounds import flatten_proxy_outbound

    for protocol, collection, account in (
        ("vless", "vnext", {"id": "user", "encryption": "none"}),
        ("vmess", "vnext", {"id": "user", "security": "auto"}),
        ("trojan", "servers", {"password": "example"}),
        ("shadowsocks", "servers", {"method": "aes-128-gcm", "password": "example"}),
        ("http", "servers", {"user": "example", "pass": "secret"}),
        ("socks", "servers", {"user": "example", "pass": "secret"}),
    ):
        endpoint = {"address": "example.com", "port": 443}
        remote = {**endpoint, **({"users": [account]} if collection == "vnext" or protocol in {"http", "socks"} else account)}
        original = {"protocol": protocol, "settings": {collection: [remote]}}
        assert flatten_proxy_outbound(original)["settings"] == {**endpoint, **account}
        assert original["settings"] == {collection: [remote]}
        with pytest.raises(ValueError):
            flatten_proxy_outbound({"protocol": protocol, "settings": {collection: [remote, remote]}})


def test_websocket_links_write_host_and_export_both_forms():
    from services import xray_outbounds as outbounds

    link = (
        "vless://11111111-1111-1111-1111-111111111111@example.com:443"
        "?security=tls&type=ws&host=edge.example.com&path=%2Fws"
    )
    config = outbounds.build_outbounds_config_from_link(link)
    stream = config["outbounds"][0]["streamSettings"]
    assert stream["wsSettings"] == {"path": "/ws", "host": "edge.example.com"}
    assert "host=edge.example.com" in outbounds.build_proxy_url_from_config(config)

    stream["wsSettings"] = {"path": "/ws", "headers": {"Host": "edge.example.com", "X-Test": "1"}}
    assert "host=edge.example.com" in outbounds.build_proxy_url_from_config(config)
    normalized = outbounds.normalize_websocket_host(config["outbounds"][0])
    assert normalized["streamSettings"]["wsSettings"] == {
        "path": "/ws", "host": "edge.example.com", "headers": {"X-Test": "1"},
    }
    assert stream["wsSettings"]["headers"]["Host"] == "edge.example.com"


def test_block_outbound_selects_format_and_preserves_http_reply(monkeypatch):
    from services import xray_outbounds as outbounds

    monkeypatch.setattr(outbounds, "supports_freedom_firewall", lambda: False)
    assert outbounds.build_block_outbound(reply_http=True) == {
        "tag": "block", "protocol": "blackhole", "settings": {"response": {"type": "http"}},
    }
    monkeypatch.setattr(outbounds, "supports_freedom_firewall", lambda: True)
    assert outbounds.build_block_outbound(reply_http=True) == {
        "tag": "block", "protocol": "freedom",
        "settings": {"firewall": [{"action": "block", "logLevel": "none", "reply": {"type": "http"}}]},
    }


def test_firewall_version_check_follows_binary_replacement(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from services import xray_outbounds as outbounds, xray_transactions

    binary = tmp_path / "xray"
    monkeypatch.setattr(xray_transactions, "xray_binary", lambda: str(binary))
    monkeypatch.setattr(
        outbounds.subprocess, "run",
        lambda *_args, **_kwargs: SimpleNamespace(stdout=binary.read_text(encoding="utf-8")),
    )
    assert not outbounds.supports_freedom_firewall()
    for banner, expected in (
        ("Xray 26.12.21 (Xray)", False),
        ("Xray 26.12.22 (Xray, Windows)", True),
        ("Xray 27.1.1 (Xray)", True),
        ("Xray 26.12.22-rc.1", False),
        ("Unexpected 29.1.1", False),
    ):
        replacement = tmp_path / "xray.next"
        replacement.write_text(banner, encoding="utf-8")
        replacement.replace(binary)
        assert outbounds.supports_freedom_firewall() is expected
