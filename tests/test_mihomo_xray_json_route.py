"""Route-level tests for ``POST /api/mihomo/parse/xray-json``."""

from __future__ import annotations

import json
import urllib.error
from unittest.mock import patch

import pytest
from flask import Flask

from routes.mihomo import create_mihomo_blueprint
from services.xray_subscriptions import SubscriptionPlaceholderError


@pytest.fixture()
def client(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("proxies: []\n", encoding="utf-8")
    bp = create_mihomo_blueprint(
        MIHOMO_CONFIG_FILE=str(cfg),
        MIHOMO_TEMPLATES_DIR=str(tmp_path),
        MIHOMO_DEFAULT_TEMPLATE=str(tmp_path / "default.yaml"),
        restart_xkeen=lambda: None,
    )
    app = Flask(__name__)
    app.register_blueprint(bp)
    return app.test_client()


_SAMPLE_XRAY_SUBSCRIPTION = json.dumps(
    [
        {
            "remarks": "🇩🇪-Germany",
            "outbounds": [
                {
                    "tag": "proxy",
                    "protocol": "vless",
                    "settings": {
                        "vnext": [
                            {
                                "address": "1.2.3.4",
                                "port": 443,
                                "users": [
                                    {
                                        "id": "11111111-1111-1111-1111-111111111111",
                                        "encryption": "none",
                                    }
                                ],
                            }
                        ]
                    },
                    "streamSettings": {
                        "network": "xhttp",
                        "security": "tls",
                        "tlsSettings": {
                            "serverName": "edge.example.com",
                            "alpn": ["h2"],
                        },
                        "xhttpSettings": {"path": "/api/v2/", "mode": "auto"},
                    },
                },
                {"protocol": "freedom", "tag": "direct"},
            ],
        },
    ]
)


def test_profile_from_subscription_preserves_native_yaml(client):
    content = (
        "# Provider configuration\n"
        "proxies:\n"
        "  - {name: entry, type: socks5, server: entry.example, port: 1080}\n"
        "  - {name: exit, type: socks5, server: exit.example, port: 1080, dialer-proxy: entry}\n"
        "proxy-groups:\n"
        "  - {name: Route, type: fallback, proxies: [exit, entry]}\n"
        "rules: ['MATCH,Route']\n"
    )
    source = "https://provider.example/sub"
    with (
        patch("services.mihomo_hwid_sub._fetch_provider_subscription_text", return_value=(content, {})) as fetch,
        patch("routes.mihomo._mh_create_profile_from_content") as save,
    ):
        response = client.put("/api/mihomo/profiles/provider", json={"url": source})

    assert response.status_code == 200
    save.assert_called_once_with("provider", content)
    assert fetch.call_args.args == (source,)
    assert "mihomo/" in fetch.call_args.kwargs["headers"]["User-Agent"]


def test_profile_from_subscription_rejects_node_list(client):
    with (
        patch("services.mihomo_hwid_sub._fetch_provider_subscription_text", return_value=("proxies: [{name: node}]", {})),
        patch("routes.mihomo._mh_create_profile_from_content") as save,
    ):
        response = client.put("/api/mihomo/profiles/provider", json={"url": "https://provider.example/sub"})

    assert response.status_code == 422
    assert response.get_json()["code"] == "not_mihomo_profile"
    save.assert_not_called()


def test_inspect_source_reports_age_without_creating_a_profile(client):
    with (
        patch("services.mihomo_profile_subscriptions._validate") as validate,
        patch("services.mihomo_profile_subscriptions._write") as write,
        patch("services.mihomo_profile_subscriptions.fetch_mihomo_profile_source") as fetch,
    ):
        fetch.return_value = (
            "# profile-update-interval: 12\n-----BEGIN AGE ENCRYPTED FILE-----\n"
            "-----END AGE ENCRYPTED FILE-----",
            {"source_headers": {"profile-update-interval": "24", "set-cookie": "secret"}},
        )
        response = client.post("/api/mihomo/subscription/inspect", json={
            "url": "https://example.test/private?token=hidden",
            "user_agent": "Selected/1.0",
            "auto_update": True,
        })

    assert response.status_code == 200
    source = response.get_json()["source"]
    assert source["format"] == "age"
    assert source["origin"] == "example.test"
    assert source["profile_update_interval"] == "24"
    assert source["issue"]["code"] == "source_age"
    assert source["issue"]["field"] == "url"
    assert "private" not in response.get_data(as_text=True)
    assert "secret" not in response.get_data(as_text=True)
    assert fetch.call_count == 1
    assert fetch.call_args.kwargs["user_agent"] == "Selected/1.0"
    validate.assert_not_called()
    write.assert_not_called()


def test_parse_xray_json_reports_structured_profile(client):
    profile = json.loads(_SAMPLE_XRAY_SUBSCRIPTION)[0]
    profile["routing"] = {"balancers": [{"tag": "auto", "selector": ["proxy"]}]}
    response = client.post("/api/mihomo/parse/xray-json", json={"text": json.dumps([profile])})

    assert response.status_code == 422
    assert response.get_json()["code"] == "requires_full_profile"


def test_parse_xray_json_returns_standalone_nodes_alongside_structured_profile(client):
    standalone = json.loads(_SAMPLE_XRAY_SUBSCRIPTION)[0]
    balanced = {**standalone, "remarks": "Auto", "routing": {"balancers": [{"selector": ["proxy"]}]}}
    response = client.post("/api/mihomo/parse/xray-json", json={"text": json.dumps([balanced, standalone])})

    assert response.status_code == 200
    result = response.get_json()
    assert [proxy["proxy_name"] for proxy in result["proxies"]] == [standalone["remarks"]]
    assert result["skipped"] == [{"name": "Auto", "reason": "requires_full_profile"}]
    assert "Доступные узлы можно добавить в текущий конфиг" in result["warnings"][-1]


def test_parse_xray_json_with_inline_text(client):
    r = client.post(
        "/api/mihomo/parse/xray-json", json={"text": _SAMPLE_XRAY_SUBSCRIPTION}
    )
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True
    assert data["count"] == 1
    assert data["proxies"][0]["proxy_name"].endswith("Germany")
    assert "type: vless" in data["proxies"][0]["proxy_yaml"]
    assert data["skipped"] == []
    assert data["proxies_yaml"].startswith("proxies:")


def test_parse_xray_json_url_fetched_through_fetcher(client):
    with patch(
        "services.xray_subscriptions.fetch_subscription_body_for_xray",
        return_value=(
            _SAMPLE_XRAY_SUBSCRIPTION,
            {"content-type": "application/json"},
            {"fetch_mode": "happ_ua", "warnings": ["Used Happ User-Agent fallback."]},
        ),
    ) as mock:
        r = client.post(
            "/api/mihomo/parse/xray-json",
            json={"url": "https://example.com/sub"},
        )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    mock.assert_called_once_with("https://example.com/sub", max_request_variants=0)


def test_parse_xray_json_url_converts_base64_share_link_subscription(client):
    link = (
        "vless://11111111-1111-1111-1111-111111111111@one.example:443"
        "?encryption=none&security=tls&type=tcp#Happ%20One"
    )
    import base64

    body = base64.b64encode(link.encode("utf-8")).decode("ascii")
    with patch(
        "services.xray_subscriptions.fetch_subscription_body_for_xray",
        return_value=(body, {"content-type": "text/plain"}, {"fetch_mode": "happ_hwid"}),
    ):
        response = client.post(
            "/api/mihomo/parse/xray-json",
            json={"url": "happ://crypt5/demo-token"},
        )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["source_format"] == "share-links"
    assert payload["count"] == 1
    assert payload["proxies"][0]["proxy_name"] == "Happ One"
    assert "server: one.example" in payload["proxies"][0]["proxy_yaml"]


def test_parse_xray_json_url_rejects_unsupported_client_placeholder(client):
    blocked = (
        "vless://00000000-0000-0000-0000-000000000000@subscription.blocked:443"
        "?security=tls&type=tcp#unsupported%20client"
    )
    with patch(
        "services.xray_subscriptions.fetch_subscription_body_for_xray",
        return_value=(blocked, {"content-type": "text/plain"}, {}),
    ):
        response = client.post(
            "/api/mihomo/parse/xray-json",
            json={"url": "happ://crypt5/demo-token"},
        )

    assert response.status_code == 422
    payload = response.get_json()
    assert payload["code"] == "subscription_placeholder"
    assert "служебную заглушку" in payload["error"]


def test_parse_xray_json_surfaces_placeholder_from_fetch_retry_pipeline(client):
    with patch(
        "services.xray_subscriptions.fetch_subscription_body_for_xray",
        side_effect=SubscriptionPlaceholderError("unsupported-client"),
    ):
        response = client.post(
            "/api/mihomo/parse/xray-json",
            json={"url": "happ://crypt5/demo-token"},
        )

    assert response.status_code == 422
    payload = response.get_json()
    assert payload["code"] == "subscription_placeholder"
    assert "служебную заглушку" in payload["error"]


def test_parse_xray_json_follows_happ_redirect_and_keeps_full_profile(client):
    """Mihomo must use the same full Happ source as the Xray subscriptions UI."""

    source = "https://provider.example/subscription/happ"
    deep_link = "happ://crypt4/full-profile-token"
    profiles = []
    for index, (name, address) in enumerate(
        [
            ("Main node", "1.2.3.4"),
            ("Анти «Белые списки» 90.63fc", "5.6.7.8"),
            ("Анти «Белые списки» 97.9917", "9.10.11.12"),
        ],
        1,
    ):
        profile = json.loads(_SAMPLE_XRAY_SUBSCRIPTION)[0]
        profile["remarks"] = name
        outbound = profile["outbounds"][0]
        outbound["settings"]["vnext"][0]["address"] = address
        outbound["settings"]["vnext"][0]["users"][0]["id"] = (
            f"00000000-0000-0000-0000-{index:012d}"
        )
        profiles.append(profile)
    full_body = json.dumps(profiles, ensure_ascii=False)

    redirect = urllib.error.HTTPError(
        source,
        308,
        "Permanent Redirect",
        {"Location": deep_link},
        None,
    )
    with patch(
        "services.xray_subscriptions._fetch_subscription_body_once",
        side_effect=redirect,
    ), patch(
        "services.xray_subscriptions.happ_links.resolve_source",
        return_value={
            "kind": "text",
            "value": full_body,
            "via": "decryptor",
            "candidate": deep_link,
        },
    ):
        response = client.post("/api/mihomo/parse/xray-json", json={"url": source})

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["count"] == 3
    assert [item["proxy_name"] for item in payload["proxies"]] == [
        "Main node",
        "Анти «Белые списки» 90.63fc",
        "Анти «Белые списки» 97.9917",
    ]
    assert payload["skipped"] == []


def test_parse_xray_json_returns_specific_error_for_html(client):
    r = client.post("/api/mihomo/parse/xray-json", json={"text": "<html>nope</html>"})
    assert r.status_code == 422
    body = r.get_json()
    assert body["code"] == "source_html"
    assert body["field"] == "text"


def test_parse_xray_json_surfaces_happ_landing_page_hint(client):
    body = (
        "<!DOCTYPE html><html><body>"
        '<a href="happ://crypt5/demo-token">Happ</a>'
        "</body></html>"
    )
    with patch(
        "routes.mihomo._xray_fetch_subscription_body",
        return_value=(
            body,
            {
                "content-type": "text/html; charset=utf-8",
                "x-xkeen-happ-error": "happ_helper_not_configured",
            },
        ),
    ):
        r = client.post(
            "/api/mihomo/parse/xray-json",
            json={"url": "https://landing.example/sub"},
        )

    assert r.status_code == 422
    payload = r.get_json()
    assert payload["code"] == "happ_landing_page"
    assert "XKEEN_HAPP_HELPER_CMD" in payload["hint"]
    assert payload["ok"] is False


def test_parse_xray_json_surfaces_happ_decryptor_hint(client):
    body = (
        "<!DOCTYPE html><html><body>"
        '<a href="happ://crypt5/demo-token">Happ</a>'
        "</body></html>"
    )
    with patch(
        "routes.mihomo._xray_fetch_subscription_body",
        return_value=(
            body,
            {
                "content-type": "text/html; charset=utf-8",
                "x-xkeen-happ-error": "happ_decryptor_not_configured",
            },
        ),
    ):
        r = client.post(
            "/api/mihomo/parse/xray-json",
            json={"url": "https://landing.example/sub"},
        )

    assert r.status_code == 422
    payload = r.get_json()
    assert payload["code"] == "happ_landing_page"
    assert "«Расшифровка подписок»" in payload["hint"]
    assert payload["ok"] is False


def test_parse_xray_json_returns_400_when_neither_url_nor_text(client):
    r = client.post("/api/mihomo/parse/xray-json", json={})
    assert r.status_code == 400


def test_parse_xray_json_propagates_url_blocked(client):
    with patch(
        "routes.mihomo._xray_fetch_subscription_body",
        side_effect=RuntimeError("url_blocked:loopback"),
    ):
        r = client.post(
            "/api/mihomo/parse/xray-json", json={"url": "http://127.0.0.1/x"}
        )
    assert r.status_code == 400
    body = r.get_json()
    assert body["code"] == "url_blocked"


def test_parse_xray_json_propagates_size_limit(client):
    with patch(
        "routes.mihomo._xray_fetch_subscription_body",
        side_effect=RuntimeError("size_limit"),
    ):
        r = client.post(
            "/api/mihomo/parse/xray-json", json={"url": "https://example.com/big"}
        )
    assert r.status_code == 413
    assert r.get_json()["code"] == "size_limit"


def test_parse_xray_json_fetch_failed_returns_user_hint(client):
    with patch(
        "routes.mihomo._xray_fetch_subscription_body",
        side_effect=RuntimeError("connection timeout"),
    ):
        r = client.post(
            "/api/mihomo/parse/xray-json", json={"url": "https://example.com/sub"}
        )
    assert r.status_code == 502
    body = r.get_json()
    assert body["code"] == "fetch_failed"
    assert "DNS" in body["hint"]


def test_parse_xray_json_urlopen_failure_returns_user_hint_without_exception_log(client):
    with patch(
        "routes.mihomo._xray_fetch_subscription_body",
        side_effect=urllib.error.URLError("certificate verify failed"),
    ), patch("routes.common.errors.log_route_exception") as log_exception:
        r = client.post(
            "/api/mihomo/parse/xray-json", json={"url": "https://example.com/sub"}
        )
    assert r.status_code == 502
    body = r.get_json()
    assert body["code"] == "fetch_failed"
    assert "certificate verify failed" in body["error"]
    log_exception.assert_not_called()


def test_parse_xray_json_returns_422_when_no_supported_proxies(client):
    body = json.dumps(
        [
            {
                "remarks": "ss-only",
                "outbounds": [
                    {
                        "tag": "proxy",
                        "protocol": "shadowsocks",
                        "settings": {"servers": [{"address": "x", "port": 1}]},
                    }
                ],
            }
        ]
    )
    r = client.post("/api/mihomo/parse/xray-json", json={"text": body})
    assert r.status_code == 422
    out = r.get_json()
    assert out["code"] == "no_supported_proxies"
    assert len(out.get("skipped") or []) == 1


def test_parse_xray_json_dedupes_against_existing_names(client):
    body = json.dumps(
        [
            {
                "remarks": "Germany",
                "outbounds": [
                    {
                        "tag": "proxy",
                        "protocol": "vless",
                        "settings": {
                            "vnext": [
                                {
                                    "address": "1.2.3.4",
                                    "port": 443,
                                    "users": [
                                        {
                                            "id": "11111111-1111-1111-1111-111111111111",
                                            "encryption": "none",
                                        }
                                    ],
                                }
                            ]
                        },
                        "streamSettings": {
                            "network": "tcp",
                            "security": "none",
                        },
                    }
                ],
            }
        ]
    )
    r = client.post(
        "/api/mihomo/parse/xray-json",
        json={"text": body, "existing_names": ["Germany"]},
    )
    assert r.status_code == 200
    data = r.get_json()
    assert data["proxies"][0]["proxy_name"] == "Germany_2"
