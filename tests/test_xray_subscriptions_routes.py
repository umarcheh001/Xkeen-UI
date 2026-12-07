from __future__ import annotations

import json
from pathlib import Path

from flask import Flask
import pytest


def _client(monkeypatch, probe):
    from routes import xray_subscriptions as routes

    monkeypatch.setattr(routes, "probe_subscription_node_latency", probe)
    app = Flask(__name__)
    app.secret_key = "native-preview-test"
    app.config["TESTING"] = True
    app.register_blueprint(
        routes.create_xray_subscriptions_blueprint(
            ui_state_dir="/tmp/xkeen-test-state",
            xray_configs_dir="/tmp/xkeen-test-configs",
            restart_xkeen=lambda **_kwargs: True,
            snapshot_xray_config_before_overwrite=lambda _path: None,
        )
    )
    return app.test_client()


def test_native_subscription_download_round_trips_profiles_and_is_scoped_to_the_preview_session(monkeypatch):
    from services import xray_subscriptions as subscriptions

    directory = Path(__file__).parent / "fixtures/subscription-baseline"
    original = [json.loads((directory / name).read_text(encoding="utf8"))
                for name in ("xray-balancer-loopback.json", "xray-leastload.json")]
    original[0]["dns"] = {"servers": ["1.1.1.1"], "hosts": {"source.example": "192.0.2.4"}}
    original[0]["outbounds"][0]["streamSettings"]["xhttpSettings"] = {"extra": {"xPaddingBytes": "100-200"}}
    fetched = []

    def fetch(url):
        fetched.append(url)
        return json.dumps(original), {}, {}

    monkeypatch.setattr(subscriptions, "fetch_subscription_body_for_xray", fetch)
    client = _client(monkeypatch, lambda *_args, **_kwargs: {})
    preview = client.post("/api/xray/subscriptions/preview", json={
        "url": "https://provider.example/sub", "include_native": True,
    }).get_json()
    assert preview["count"] == 0
    assert [item["observatory"] for item in preview["native_profiles"]] == [["observatory"], ["burstObservatory"]]
    assert preview["native_profiles"][0]["dns"]
    assert "11111111-1111" not in str(preview)
    for index, source in enumerate(original):
        endpoint = "/api/xray/subscriptions/native-profile"
        payload = {"token": preview["native_token"], "index": index}
        foreign = client.application.test_client().post(endpoint, json=payload)
        assert foreign.status_code == 409
        exported = client.post(endpoint, json=payload)
        assert exported.status_code == 200
        assert exported.headers["Cache-Control"] == "no-store"
        assert exported.get_json() == source
    assert fetched == ["https://provider.example/sub"]


def test_single_node_ping_connectivity_failure_is_completed_http_200(monkeypatch):
    client = _client(
        monkeypatch,
        lambda *_args, **_kwargs: {
            "ok": False,
            "id": "demo",
            "node_key": "node-1",
            "error": "connection timed out",
        },
    )

    response = client.post(
        "/api/xray/subscriptions/demo/nodes/ping",
        json={"node_key": "node-1"},
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "ok": False,
        "id": "demo",
        "node_key": "node-1",
        "error": "connection timed out",
    }


@pytest.mark.parametrize(
    ("failure", "expected_status"),
    [
        (ValueError("node_key is required"), 400),
        (KeyError("subscription not found"), 404),
        (KeyError("node not found"), 404),
    ],
)
def test_single_node_ping_keeps_request_failures_as_4xx(monkeypatch, failure, expected_status):
    def _probe(*_args, **_kwargs):
        raise failure

    client = _client(monkeypatch, _probe)

    response = client.post(
        "/api/xray/subscriptions/demo/nodes/ping",
        json={"node_key": "node-1"},
    )

    assert response.status_code == expected_status
    assert response.get_json()["ok"] is False


def test_preview_reports_provider_placeholder_instead_of_internal_error(monkeypatch):
    from routes import xray_subscriptions as routes
    from services.xray_subscriptions import SubscriptionPlaceholderError

    def _preview(_payload):
        raise SubscriptionPlaceholderError("unsupported-client")

    monkeypatch.setattr(routes, "preview_subscription", _preview)
    client = _client(monkeypatch, lambda *_args, **_kwargs: {})

    response = client.post("/api/xray/subscriptions/preview", json={"url": "happ://crypt5/demo-token"})

    assert response.status_code == 422
    payload = response.get_json()
    assert payload["ok"] is False
    assert payload["code"] == "subscription_placeholder"
    assert payload["error"] == str(SubscriptionPlaceholderError("unsupported-client"))


def test_detected_request_profile_endpoint_returns_editable_fields(monkeypatch):
    from routes import xray_subscriptions as routes

    monkeypatch.setattr(
        routes,
        "detected_xray_request_profile",
        lambda: {
            "mode": "auto",
            "hwid": "ROUTER",
            "user_agent": "Xray/26.3.27",
            "device_os": "Keenetic OS",
            "os_version": "5.0",
            "device_model": "KN",
        },
    )
    client = _client(monkeypatch, lambda *_args, **_kwargs: {})

    response = client.get("/api/xray/subscriptions/request-profile")

    assert response.status_code == 200
    assert response.get_json()["profile"]["hwid"] == "ROUTER"
    assert response.get_json()["profile"]["user_agent"] == "Xray/26.3.27"


def test_preview_rejects_invalid_request_profile_without_echoing_value(monkeypatch):
    client = _client(monkeypatch, lambda *_args, **_kwargs: {})

    response = client.post(
        "/api/xray/subscriptions/preview",
        json={
            "url": "https://example.test/sub",
            "request_profile": {"mode": "custom", "hwid": "secret\nInjected"},
        },
    )

    assert response.status_code == 400
    text = response.get_data(as_text=True)
    assert "request_profile.hwid" in text
    assert "secret" not in text
