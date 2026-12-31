from __future__ import annotations

import json
from pathlib import Path

import pytest
from flask import Flask

from routes.mihomo_clash import create_mihomo_clash_blueprint
from routes.mihomo_clash import _load_proxy_transport_index
import routes.mihomo_clash as mihomo_clash_routes
from services.mihomo_clash_client import MihomoClashClientError, MihomoClashJSONResponse
from services.mihomo_clash_guard import MihomoClashActionRejected
from services.mihomo_clash_target import (
    MihomoClashDiagnostic,
    MihomoClashDiscovery,
    MihomoClashTarget,
)


class StubClient:
    def __init__(self, responses=None, error: MihomoClashClientError | None = None):
        self.responses = responses or {}
        self.error = error
        self.operations: list[str] = []
        self.selections: list[tuple[str, str]] = []
        self.unfixed: list[str] = []
        self.delays: list[tuple[str, str, str]] = []
        self.provider_delays: list[tuple[str, str, str]] = []
        self.delay_timeouts: list[int | None] = []
        self.disconnected: list[str] = []
        self.disconnected_all = 0
        self.provider_updates: list[tuple[str, str]] = []
        self.provider_healthchecks: list[str] = []
        self.runtime_modes: list[str] = []
        self.smart_flushes = 0
        self.smart_blocked: list[str] = []

    def request_json(self, operation: str):
        self.operations.append(operation)
        if self.error:
            raise self.error
        return self.responses[operation]

    def request_memory(self):
        if self.error:
            raise self.error
        return self.responses.get(
            "memory",
            MihomoClashJSONResponse({"inuse": 200}, 200, 1, 16),
        )

    def query_dns(self, name: str, qtype: str = "A"):
        self.operations.append(f"dns:{name}:{qtype}")
        if self.error:
            raise self.error
        return self.responses["dns_query"]

    def select_proxy(self, group_name: str, proxy_name: str):
        self.selections.append((group_name, proxy_name))
        if self.error:
            raise self.error
        return MihomoClashJSONResponse(None, 204, 1, 0)

    def unfix_proxy(self, group_name: str):
        self.unfixed.append(group_name)
        if self.error:
            raise self.error
        return MihomoClashJSONResponse(None, 204, 1, 0)

    def request_delay(self, scope: str, name: str, *, preset: str, timeout_ms: int | None = None):
        self.delays.append((scope, name, preset))
        self.delay_timeouts.append(timeout_ms)
        if self.error:
            raise self.error
        return self.responses["delay"]

    def request_provider_proxy_delay(
        self,
        provider: str,
        name: str,
        *,
        preset: str,
        timeout_ms: int | None = None,
    ):
        self.provider_delays.append((provider, name, preset))
        self.delay_timeouts.append(timeout_ms)
        if self.error:
            raise self.error
        return self.responses["delay"]

    def disconnect_connection(self, connection_id: str):
        self.disconnected.append(connection_id)
        if self.error:
            raise self.error
        return MihomoClashJSONResponse(None, 204, 1, 0)

    def disconnect_all_connections(self):
        self.disconnected_all += 1
        if self.error:
            raise self.error
        return MihomoClashJSONResponse(None, 204, 1, 0)

    def update_provider(self, kind: str, name: str):
        self.provider_updates.append((kind, name))
        if self.error:
            raise self.error
        return MihomoClashJSONResponse(None, 204, 1, 0)

    def healthcheck_provider(self, name: str):
        self.provider_healthchecks.append(name)
        if self.error:
            raise self.error
        return MihomoClashJSONResponse(None, 204, 1, 0)


    def set_runtime_mode(self, mode: str):
        self.runtime_modes.append(mode)
        if self.error:
            raise self.error
        current = self.responses.get("configs")
        if current and isinstance(current.payload, dict):
            current.payload["mode"] = mode
        return MihomoClashJSONResponse(None, 204, 1, 0)

    def flush_smart_cache(self):
        self.smart_flushes += 1
        if self.error:
            raise self.error
        return MihomoClashJSONResponse(None, 204, 1, 0)

    def block_smart_connection(self, connection_id: str):
        self.smart_blocked.append(connection_id)
        if self.error:
            raise self.error
        return MihomoClashJSONResponse(None, 204, 1, 0)


def make_app(
    discovery,
    client: StubClient,
    *,
    audit_logger=None,
    device_map_factory=None,
    mihomo_config_file="/safe/mihomo/config.yaml",
    mihomo_root="/safe/mihomo",
    egress_info_factory=None,
    traffic_analytics=None,
) -> Flask:
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(
        create_mihomo_clash_blueprint(
            mihomo_config_file=mihomo_config_file,
            mihomo_root=mihomo_root,
            discovery_factory=lambda _config, _root: discovery,
            client_factory=lambda _target: client,
            audit_logger=audit_logger,
            traffic_analytics=traffic_analytics,
            **({"egress_info_factory": egress_info_factory} if egress_info_factory else {}),
            **({"device_map_factory": device_map_factory} if device_map_factory else {}),
        )
    )
    return app


def ready_discovery(*, secret: str = "fixture-secret") -> MihomoClashDiscovery:
    target = MihomoClashTarget(
        transport="tcp",
        port=9090,
        loopback_host="127.0.0.1",
        secret=secret,
    )
    return MihomoClashDiscovery(
        configured=True,
        target=target,
        secret_configured=bool(secret),
    )


def test_status_route_returns_versioned_redacted_dto():
    client = StubClient(
        responses={
            "version": MihomoClashJSONResponse(
                payload={"version": "alpha-test", "secret": "upstream-leak"},
                status=200,
                elapsed_ms=1.5,
                size_bytes=40,
            ),
            "configs": MihomoClashJSONResponse(
                payload={"mode": "rule", "secret": "upstream-leak", "tun": {"enable": True}},
                status=200,
                elapsed_ms=2.5,
                size_bytes=100,
            ),
        }
    )
    response = make_app(ready_discovery(), client).test_client().get("/api/mihomo/clash/status")

    body = response.get_json()
    serialized = json.dumps(body).lower()
    assert response.status_code == 200
    assert body["ok"] is True
    assert body["state"] == "ready"
    assert body["schema_version"] == 1
    assert body["core"]["version"] == "alpha-test"
    assert body["runtime"]["mode"] == "rule"
    assert body["api"]["transport"] == "tcp"
    assert body["api"]["secret_configured"] is True
    assert body["capabilities"]["status"] is True
    assert body["capabilities"]["runtime_mode_switch"] is True
    assert body["capabilities"]["proxy_groups"] is None
    assert body["capabilities"]["rules"] is True
    assert body["capabilities"]["providers"] is True
    assert body["capabilities"]["provider_update"] is True
    assert body["capabilities"]["provider_healthcheck"] is True
    assert body["capabilities"]["logs"] is True
    assert body["security"] == {
        "mode": "tcp_authenticated",
        "recommended_transport": "tcp-loopback",
        "recommended_value": "external-controller: 127.0.0.1:9090 + secret",
        "panel_password_reuse": False,
        "migration_required": False,
        "setup_required": False,
    }
    assert body["telemetry"]["version"]["size_bytes"] == 40
    assert "fixture-secret" not in serialized
    assert "upstream-leak" not in serialized
    assert client.operations == ["version", "configs"]


def test_egress_info_route_uses_mihomo_mixed_port_and_safe_dto():
    client = StubClient(responses={
        "configs": MihomoClashJSONResponse(
            payload={"mixed-port": 7890, "secret": "drop"},
            status=200,
            elapsed_ms=1,
            size_bytes=32,
        ),
    })
    calls = []

    def lookup(port, *, force_refresh=False):
        calls.append((port, force_refresh))
        return {
            "ip": "203.0.113.8",
            "ip_version": "IPv4",
            "city": "Helsinki",
            "region": "Uusimaa",
            "country": "Finland",
            "country_code": "FI",
            "asn": "AS64500",
            "organization": "Example Network",
            "timezone": "Europe/Helsinki",
            "cached": False,
            "cache_age_seconds": 0,
            "checked_at": 1786610000,
        }

    response = make_app(
        ready_discovery(), client, egress_info_factory=lookup,
    ).test_client().get("/api/mihomo/clash/egress-info?refresh=1")
    body = response.get_json()

    assert response.status_code == 200
    assert body["ok"] is True
    assert body["route_scope"] == "mihomo_proxy"
    assert body["lookup_host"] == "ipapi.co"
    assert body["ip"] == "203.0.113.8"
    assert body["organization"] == "Example Network"
    assert body["timezone"] == "Europe/Helsinki"
    assert calls == [(7890, True)]
    assert client.operations == ["configs"]


def test_egress_info_route_finds_private_listener_in_active_config(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "listeners:\n  - name: xkeen-ui-egress-check\n    type: mixed\n    port: 17890\n    listen: 127.0.0.1\n    udp: false\n    users: []\n",
        encoding="utf-8",
    )
    client = StubClient(responses={
        "configs": MihomoClashJSONResponse(
            payload={"mode": "rule"}, status=200, elapsed_ms=1, size_bytes=16,
        ),
    })
    calls = []

    def lookup(port, *, force_refresh=False):
        calls.append((port, force_refresh))
        return {"ip": "203.0.113.8", "ip_version": "IPv4"}

    response = make_app(
        ready_discovery(), client,
        mihomo_config_file=str(config), mihomo_root=str(tmp_path),
        egress_info_factory=lookup,
    ).test_client().get("/api/mihomo/clash/egress-info")
    assert response.status_code == 200
    assert calls == [(17890, False)]


def test_egress_info_missing_port_offers_safe_automatic_setup(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("mode: rule\n", encoding="utf-8")
    client = StubClient(responses={
        "configs": MihomoClashJSONResponse(
            payload={"mode": "rule"}, status=200, elapsed_ms=1, size_bytes=16,
        ),
    })

    response = make_app(
        ready_discovery(), client,
        mihomo_config_file=str(config), mihomo_root=str(tmp_path),
    ).test_client().get("/api/mihomo/clash/egress-info")
    body = response.get_json()
    assert response.status_code == 409
    assert body["code"] == "mihomo_proxy_port_unavailable"
    assert body["setup_available"] is True
    assert body["setup_endpoint"] == "/api/mihomo/security/egress-listener-preview"


def test_runtime_mode_route_switches_only_allowlisted_mode_and_reconciles():
    client = StubClient(
        responses={
            "configs": MihomoClashJSONResponse(
                payload={"mode": "rule", "secret": "must-not-leak"},
                status=200,
                elapsed_ms=1,
                size_bytes=32,
            ),
        }
    )
    response = make_app(ready_discovery(), client).test_client().put(
        "/api/mihomo/clash/runtime-mode",
        json={"mode": "GLOBAL"},
    )

    body = response.get_json()
    assert response.status_code == 200
    assert body == {
        "ok": True,
        "schema_version": 1,
        "mode": "global",
        "previous_mode": "rule",
        "changed": True,
        "reconciled": True,
        "persistent": False,
    }
    assert client.runtime_modes == ["global"]
    assert client.operations == ["configs", "configs"]
    assert "must-not-leak" not in json.dumps(body)


def test_runtime_mode_route_rejects_arbitrary_config_patch_before_upstream():
    client = StubClient()
    response = make_app(ready_discovery(), client).test_client().put(
        "/api/mihomo/clash/runtime-mode",
        json={"mode": "rule", "allow-lan": True},
    )
    assert response.status_code == 400
    assert response.get_json()["code"] == "invalid_runtime_mode_payload"
    assert client.runtime_modes == []

    invalid = make_app(ready_discovery(), client).test_client().put(
        "/api/mihomo/clash/runtime-mode",
        json={"mode": "script"},
    )
    assert invalid.status_code == 400
    assert invalid.get_json()["code"] == "invalid_runtime_mode"
    assert client.operations == []


def test_status_route_reports_missing_controller_as_operational_state():
    discovery = MihomoClashDiscovery(
        configured=False,
        diagnostics=(MihomoClashDiagnostic("controller_missing"),),
    )
    response = make_app(discovery, StubClient()).test_client().get("/api/mihomo/clash/status")
    body = response.get_json()
    assert response.status_code == 200
    assert body["ok"] is False
    assert body["state"] == "controller_missing"
    assert body["capabilities"]["status"] is False
    assert body["security"] == {
        "mode": "not_ready",
        "recommended_transport": "tcp-loopback",
        "recommended_value": "external-controller: 127.0.0.1:9090 + secret",
        "panel_password_reuse": False,
        "migration_required": False,
        "setup_required": True,
    }


def test_status_route_reports_lan_controller_without_forcing_migration():
    """Открытый в LAN controller без secret описывается, но не чинится сам.

    Пользователь мог открыть Clash API намеренно — например, чтобы ходить в
    Zashboard с другого устройства. Поэтому статус остаётся диагностическим:
    ``mode`` называет вещи своими именами, а ``migration_required`` не
    поднимается, чтобы панель не предлагала «защитить» одним кликом и не
    оборвала пользователю доступ.
    """
    discovery = MihomoClashDiscovery(
        configured=True,
        target=MihomoClashTarget(
            transport="tcp",
            port=9090,
            loopback_host="127.0.0.1",
        ),
        diagnostics=(MihomoClashDiagnostic("secret_missing_on_lan_bind", "warning"),),
    )
    client = StubClient(
        responses={
            "version": MihomoClashJSONResponse({}, 200, 1, 2),
            "configs": MihomoClashJSONResponse({}, 200, 1, 2),
        }
    )
    body = make_app(discovery, client).test_client().get("/api/mihomo/clash/status").get_json()
    assert body["security"] == {
        "mode": "tcp_lan_unprotected",
        "recommended_transport": "tcp-loopback",
        "recommended_value": "external-controller: 127.0.0.1:9090 + secret",
        "panel_password_reuse": False,
        "migration_required": False,
        "setup_required": False,
    }


def test_status_route_maps_upstream_auth_failure_without_exception_details():
    error = MihomoClashClientError(
        "api_unauthorized",
        "must-not-leak-secret-value",
        upstream_status=401,
    )
    response = make_app(ready_discovery(), StubClient(error=error)).test_client().get(
        "/api/mihomo/clash/status"
    )
    body = response.get_json()
    assert response.status_code == 200
    assert body["state"] == "unauthorized"
    assert body["error"] == {"code": "api_unauthorized", "retryable": False}
    assert "must-not-leak" not in json.dumps(body)


def test_status_route_maps_unreachable_core_without_disclosing_target():
    error = MihomoClashClientError(
        "upstream_unreachable",
        "socket path /private/mihomo.sock failed",
        retryable=True,
    )
    response = make_app(ready_discovery(secret=""), StubClient(error=error)).test_client().get(
        "/api/mihomo/clash/status"
    )
    serialized = json.dumps(response.get_json())
    assert response.status_code == 200
    assert response.get_json()["state"] == "core_stopped"
    assert "/private/mihomo.sock" not in serialized


def test_status_route_rejects_a_sing_box_controller_on_the_mihomo_port():
    client = StubClient(
        responses={
            "version": MihomoClashJSONResponse(
                payload={"meta": True, "premium": True, "version": "sing-box 1.13.3"},
                status=200,
                elapsed_ms=1,
                size_bytes=64,
            ),
            "configs": MihomoClashJSONResponse(
                payload={"mode": "rule"},
                status=200,
                elapsed_ms=1,
                size_bytes=32,
            ),
        }
    )

    response = make_app(ready_discovery(), client).test_client().get("/api/mihomo/clash/status")
    body = response.get_json()

    assert response.status_code == 200
    assert body["ok"] is False
    assert body["state"] == "controller_conflict"
    assert body["error"] == {
        "code": "mihomo_controller_identity_mismatch",
        "retryable": False,
    }
    assert body["capabilities"]["status"] is False
    assert client.operations == ["version", "configs"]


@pytest.mark.parametrize("dns_status", [200, 404, 500])
def test_diagnostics_trace_is_read_only_and_bounded(dns_status):
    class TraceClient(StubClient):
        def query_dns(self, name, qtype="A"):
            if dns_status == 200:
                return super().query_dns(name, qtype)
            self.operations.append(f"dns:{name}:{qtype}")
            raise MihomoClashClientError(
                "endpoint_not_supported" if dns_status == 404 else "upstream_http_error",
                "DNS unavailable",
                upstream_status=dns_status,
            )

    client = TraceClient(
        responses={
            "dns_query": MihomoClashJSONResponse(
                {"Answer": [{"type": 1, "data": "140.82.121.5"}]},
                200,
                2,
                80,
            ),
            "rules": MihomoClashJSONResponse(
                {
                    "rules": [
                        {"type": "DomainSuffix", "payload": "github.com", "proxy": "AUTO"},
                        {"type": "Match", "payload": "", "proxy": "DIRECT"},
                    ]
                },
                200,
                2,
                120,
            ),
            "proxies": MihomoClashJSONResponse(
                {
                    "proxies": {
                        "AUTO": {"type": "Selector", "now": "node-a", "all": ["node-a"]},
                        "node-a": {"type": "VLESS"},
                    }
                },
                200,
                2,
                120,
            ),
        }
    )
    response = make_app(ready_discovery(), client).test_client().get(
        "/api/mihomo/clash/diagnostics/trace?domain=https%3A%2F%2Fgithub.com%2Fopenai"
    )
    body = response.get_json()
    assert response.status_code == 200
    assert body["domain"] == "github.com"
    assert body["dns"]["ok"] is (dns_status == 200)
    assert body["matched_rule"]["type"] == "DOMAIN-SUFFIX"
    assert body["route"]["chain"] == ["AUTO", "node-a"]
    assert client.operations == ["dns:github.com:A", "rules", "proxies"]


def test_diagnostics_trace_rejects_invalid_domain_before_upstream_calls():
    client = StubClient()
    response = make_app(ready_discovery(), client).test_client().get(
        "/api/mihomo/clash/diagnostics/trace?domain=bad%20host"
    )
    assert response.status_code == 400
    assert response.get_json()["code"] == "mihomo_trace_domain_invalid"
    assert client.operations == []


def test_diagnostics_traffic_returns_local_aggregate_without_upstream_calls():
    class Analytics:
        def summary(self, *, range_seconds):
            assert range_seconds == 24 * 3600
            return {
                "schema_version": 1,
                "range_seconds": range_seconds,
                "summary": {
                    "mihomo_bytes": 300,
                    "outside_bytes": 100,
                    "total_bytes": 400,
                    "device_count": 1,
                    "route_count": 1,
                    "resource_count": 1,
                },
                "series": [],
                "devices": [],
                "routes": [],
                "resources": [],
                "coverage": {
                    "mihomo": True,
                    "keenetic_client_counters": True,
                    "outside_estimated": True,
                },
                "collection": {"state": "collecting"},
            }

    client = StubClient()
    response = make_app(
        ready_discovery(),
        client,
        traffic_analytics=Analytics(),
    ).test_client().get("/api/mihomo/clash/diagnostics/traffic?range=24h")

    assert response.status_code == 200
    assert response.get_json()["summary"]["total_bytes"] == 400
    assert response.headers["Cache-Control"] == "no-store"
    assert client.operations == []


@pytest.mark.parametrize("compacted", [True, False])
def test_diagnostics_traffic_clear_requires_confirmation_and_stays_local(compacted):
    class Analytics:
        calls = 0

        def clear_history(self):
            self.calls += 1
            return compacted

    analytics = Analytics()
    upstream = StubClient()
    client = make_app(ready_discovery(), upstream, traffic_analytics=analytics).test_client()
    for body in ({}, {"confirmed": False}, {"confirmed": 1}, {"confirmed": True, "path": "other"}):
        response = client.delete("/api/mihomo/clash/diagnostics/traffic", json=body)
        assert response.status_code == 400
        assert response.get_json()["code"] == "confirmation_required"
    assert analytics.calls == 0
    response = client.delete("/api/mihomo/clash/diagnostics/traffic", json={"confirmed": True})
    assert response.status_code == 200
    assert response.get_json() == {"ok": True, "cleared": True, "compacted": compacted}
    assert analytics.calls == 1
    assert upstream.operations == []


def test_diagnostics_traffic_clear_reports_storage_failure_and_releases_guard():
    class Analytics:
        def clear_history(self):
            raise OSError("fixture disk failure")

    client = make_app(ready_discovery(), StubClient(), traffic_analytics=Analytics()).test_client()
    for _ in range(2):
        response = client.delete("/api/mihomo/clash/diagnostics/traffic", json={"confirmed": True})
        assert response.status_code == 503
        assert response.get_json()["code"] == "mihomo_traffic_clear_failed"


@pytest.mark.parametrize("demo", ["0", "1"])
def test_diagnostics_traffic_clear_is_unavailable_without_real_analytics(monkeypatch, demo):
    monkeypatch.setenv("XKEEN_MIHOMO_TRAFFIC_DEMO", demo)
    client = make_app(ready_discovery(), StubClient()).test_client()
    response = client.delete("/api/mihomo/clash/diagnostics/traffic", json={"confirmed": True})
    assert response.status_code == 503
    assert response.get_json()["code"] == "mihomo_traffic_analytics_unavailable"


def test_diagnostics_traffic_rejects_unknown_range():
    class Analytics:
        def summary(self, *, range_seconds):
            raise AssertionError(range_seconds)

    response = make_app(
        ready_discovery(),
        StubClient(),
        traffic_analytics=Analytics(),
    ).test_client().get("/api/mihomo/clash/diagnostics/traffic?range=31d")

    assert response.status_code == 400
    assert response.get_json()["code"] == "mihomo_traffic_range_invalid"


def test_diagnostics_traffic_accepts_fourteen_days():
    class Analytics:
        def __init__(self):
            self.calls = []

        def summary(self, *, range_seconds):
            self.calls.append(range_seconds)
            return {
                "schema_version": 1,
                "range_seconds": range_seconds,
                "summary": {},
            }

    analytics = Analytics()
    response = make_app(
        ready_discovery(),
        StubClient(),
        traffic_analytics=analytics,
    ).test_client().get("/api/mihomo/clash/diagnostics/traffic?range=14d")

    assert response.status_code == 200
    assert analytics.calls == [14 * 24 * 3600]


def test_diagnostics_traffic_accepts_month():
    class Analytics:
        def summary(self, *, range_seconds):
            return {"range_seconds": range_seconds, "summary": {}}

    response = make_app(
        ready_discovery(),
        StubClient(),
        traffic_analytics=Analytics(),
    ).test_client().get("/api/mihomo/clash/diagnostics/traffic?range=30d")

    assert response.status_code == 200
    assert response.get_json()["range_seconds"] == 30 * 24 * 3600


def test_diagnostics_traffic_demo_mode_needs_no_router_or_database(monkeypatch):
    monkeypatch.setenv("XKEEN_MIHOMO_TRAFFIC_DEMO", "1")
    client = StubClient()
    response = make_app(
        ready_discovery(),
        client,
    ).test_client().get("/api/mihomo/clash/diagnostics/traffic?range=24h")
    body = response.get_json()

    assert response.status_code == 200
    assert body["demo"] is True
    assert body["collection"]["state"] == "demo"
    assert body["summary"]["device_count"] == 3
    assert client.operations == []


def groups_payload(now: str = "node-a", *, group_type: str = "Selector", fixed: str = ""):
    return {
        "proxies": {
            "GLOBAL": {"type": "Selector", "all": ["AUTO"], "now": "AUTO"},
            "AUTO": {
                "type": group_type,
                "all": ["node-a", "node-b"],
                "now": now,
                "fixed": fixed,
            },
            "node-a": {"name": "node-a", "type": "VLESS", "alive": True},
            "node-b": {"name": "node-b", "type": "Trojan", "alive": True},
        }
    }


def test_proxy_transport_index_reads_local_and_provider_cards(tmp_path: Path):
    provider_dir = tmp_path / "providers"
    provider_dir.mkdir()
    (provider_dir / "demo.yaml").write_text(
        "proxies:\n"
        "  - name: provider-node\n"
        "    type: vless\n"
        "    server: 203.0.113.20\n"
        "    port: 443\n"
        "    network: xhttp\n"
        "    tls: true\n"
        "    servername: cdn.example.test\n"
        "    xhttp-opts:\n"
        "      path: /api/v2/\n"
        "      host: cdn.example.test\n",
        encoding="utf-8",
    )
    config = tmp_path / "config.yaml"
    config.write_text(
        "proxies:\n"
        "  - name: local-node\n"
        "    type: trojan\n"
        "    server: 198.51.100.10\n"
        "    port: 8443\n"
        "    network: ws\n"
        "    ws-opts: {path: /ws}\n"
        "proxy-providers:\n"
        "  demo: {type: file, path: providers/demo.yaml}\n",
        encoding="utf-8",
    )

    details = _load_proxy_transport_index(str(config), str(tmp_path))
    assert details["local"]["local-node"]["server"] == "198.51.100.10"
    assert details["local"]["local-node"]["path"] == "/ws"
    assert details["providers"]["demo"]["provider-node"]["network"] == "xhttp"
    assert details["providers"]["demo"]["provider-node"]["security"] == "tls"
    assert details["providers"]["demo"]["provider-node"]["host"] == "cdn.example.test"


def test_proxy_transport_index_has_router_fallback_without_pyyaml(tmp_path: Path, monkeypatch):
    provider_dir = tmp_path / "proxy_providers"
    provider_dir.mkdir()
    (provider_dir / "shared.yaml").write_text(
        "proxies:\n"
        "  - name: shared-node\n"
        "    type: vless\n"
        "    server: 203.0.113.30\n"
        "    port: 443\n"
        "    network: ws\n"
        "    tls: true\n"
        "    ws-opts:\n"
        "      path: /socket\n"
        "      headers:\n"
        "        Host: cdn.router.test\n",
        encoding="utf-8",
    )
    config = tmp_path / "config.yaml"
    config.write_text(
        "proxies: []\n"
        "proxy-providers:\n"
        "  shared:\n"
        "    type: file\n"
        "    path: ./proxy_providers/shared.yaml\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mihomo_clash_routes, "_yaml", None)

    details = _load_proxy_transport_index(str(config), str(tmp_path))
    node = details["providers"]["shared"]["shared-node"]
    assert node["server"] == "203.0.113.30"
    assert node["port"] == "443"
    assert node["network"] == "ws"
    assert node["security"] == "tls"
    assert node["path"] == "/socket"
    assert node["host"] == "cdn.router.test"


def test_proxy_transport_index_reads_filtered_inline_provider(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "proxy-providers:\n"
        "  restored:\n"
        "    type: inline\n"
        "    exclude-filter: '^FREE WhatsApp & Telegram$'\n"
        "    path: ./stale.yaml\n"
        "    payload:\n"
        "      - {name: Madrid, type: vless, server: example.test, port: 443, network: xhttp, tls: true, uuid: secret}\n",
        encoding="utf-8",
    )
    (tmp_path / "stale.yaml").write_text("proxies: [{name: Madrid, server: stale.test}]\n", encoding="utf-8")

    node = _load_proxy_transport_index(str(config), str(tmp_path))["providers"]["restored"]["Madrid"]
    assert (node["server"], node["port"], node["network"], node["security"]) == ("example.test", 443, "xhttp", "tls")
    assert "uuid" not in node


def test_proxy_groups_route_returns_versioned_normalized_payload():
    client = StubClient(
        responses={
            "proxies": MihomoClashJSONResponse(groups_payload(), 200, 2, 200),
            "providers_proxies": MihomoClashJSONResponse(
                {"providers": {}}, 200, 3, 100
            ),
        }
    )
    response = make_app(ready_discovery(), client).test_client().get(
        "/api/mihomo/clash/proxy-groups"
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body["ok"] is True
    assert body["schema_version"] == 1
    assert body["groups"][0]["name"] == "AUTO"
    assert all(group["name"] != "GLOBAL" for group in body["groups"])
    assert body["global_group"]["name"] == "GLOBAL"
    assert body["global_group"]["now"] == "AUTO"
    assert [node["name"] for node in body["global_group"]["nodes"]] == ["AUTO"]
    assert body["capabilities"]["proxy_groups"] is True
    assert body["capabilities"]["proxy_select"] is True
    assert body["telemetry"]["providers"]["size_bytes"] == 100
    assert sorted(client.operations) == ["providers_proxies", "proxies"]


def test_cached_proxy_groups_discover_target_only_once_per_request():
    client = StubClient(responses={
        "proxies": MihomoClashJSONResponse(groups_payload(), 200, 2, 200),
        "providers_proxies": MihomoClashJSONResponse({"providers": {}}, 200, 3, 100),
    })
    discoveries = []

    def discover(config, root):
        discoveries.append((config, root))
        return ready_discovery()

    app = Flask(__name__)
    app.register_blueprint(create_mihomo_clash_blueprint(
        mihomo_config_file="/safe/mihomo/config.yaml",
        discovery_factory=discover,
        client_factory=lambda _: client,
    ))
    with app.test_client() as browser:
        for _ in range(2):
            assert browser.get("/api/mihomo/clash/proxy-groups").status_code == 200
    assert len(discoveries) == 2
    assert sorted(client.operations) == ["providers_proxies", "proxies"]


def test_smart_weights_route_normalizes_optional_fork_payload():
    client = StubClient(
        responses={
            "smart_weights": MihomoClashJSONResponse(
                {
                    "weights": {
                        "Smart": [
                            {"Name": "node-a", "Rank": "MostUsed", "Weight": 82.3456},
                            {"Name": "node-b", "Rank": "RarelyUsed", "Weight": "bad"},
                        ],
                    },
                },
                200,
                2,
                120,
            ),
        }
    )

    response = make_app(ready_discovery(), client).test_client().get(
        "/api/mihomo/clash/smart/weights"
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body["weights"]["Smart"][0] == {
        "name": "node-a",
        "rank": "MostUsed",
        "weight": 82.346,
        "order": 0,
    }
    assert body["weights"]["Smart"][1]["weight"] == 0.0
    assert client.operations == ["smart_weights"]


def test_smart_flush_route_is_guarded_and_audited():
    client = StubClient()
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/smart/flush",
        json={},
    )

    assert response.status_code == 200
    assert response.get_json()["flushed"] is True
    assert client.smart_flushes == 1


def test_smart_block_route_requires_smart_capability_and_forwards_connection_id():
    client = StubClient(
        responses={
            "connections_snapshot": MihomoClashJSONResponse(
                {
                    "connections": [
                        {
                            "id": "conn-smart",
                            "metadata": {"smartBlock": "normal"},
                        },
                    ],
                },
                200,
                1,
                80,
            ),
        }
    )
    response = make_app(ready_discovery(), client).test_client().delete(
        "/api/mihomo/clash/connections/smart/conn-smart"
    )

    assert response.status_code == 200
    assert response.get_json()["blocked"] is True
    assert client.smart_blocked == ["conn-smart"]


def test_smart_block_route_rejects_connection_without_smart_mark():
    audit_events = []
    client = StubClient(
        responses={
            "connections_snapshot": MihomoClashJSONResponse(
                {
                    "connections": [
                        {"id": "conn-plain", "metadata": {}},
                        {"id": "conn-blocked", "metadata": {"smartBlock": "blocked"}},
                    ],
                },
                200,
                1,
                80,
            ),
        }
    )
    app_client = make_app(
        ready_discovery(),
        client,
        audit_logger=lambda ok, **metadata: audit_events.append((ok, metadata)),
    ).test_client()

    for connection_id in ("conn-plain", "conn-blocked"):
        response = app_client.delete(f"/api/mihomo/clash/connections/smart/{connection_id}")
        assert response.status_code == 409
        assert response.get_json()["code"] == "smart_block_not_available"
    missing = app_client.delete("/api/mihomo/clash/connections/smart/conn-gone")

    assert missing.status_code == 409
    assert missing.get_json()["code"] == "connection_not_found"
    assert client.smart_blocked == []
    assert [event[1].get("error_code") for event in audit_events] == [
        "smart_block_not_available",
        "smart_block_not_available",
        "connection_not_found",
    ]
    assert all(event[0] is False for event in audit_events)


def test_proxy_groups_reads_independent_upstreams_concurrently():
    import threading
    import time

    client = StubClient(
        responses={
            "proxies": MihomoClashJSONResponse(groups_payload(), 200, 2, 200),
            "providers_proxies": MihomoClashJSONResponse({"providers": {}}, 200, 3, 100),
        }
    )
    barrier = threading.Barrier(2)

    def request_json(operation):
        client.operations.append(operation)
        barrier.wait(timeout=0.5)
        time.sleep(0.01)
        return client.responses[operation]

    client.request_json = request_json
    response = make_app(ready_discovery(), client).test_client().get(
        "/api/mihomo/clash/proxy-groups"
    )
    assert response.status_code == 200
    assert sorted(client.operations) == ["providers_proxies", "proxies"]


def test_proxy_groups_remain_available_when_provider_enrichment_fails():
    client = StubClient(
        responses={
            "proxies": MihomoClashJSONResponse(groups_payload(), 200, 2, 200),
        }
    )

    def request_json(operation):
        client.operations.append(operation)
        if operation == "providers_proxies":
            raise MihomoClashClientError(
                "upstream_timeout",
                "provider endpoint timed out",
                retryable=True,
            )
        return client.responses[operation]

    client.request_json = request_json
    response = make_app(ready_discovery(), client).test_client().get(
        "/api/mihomo/clash/proxy-groups"
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body["groups"][0]["name"] == "AUTO"
    assert body["providers"] == []
    assert body["telemetry"]["providers"] == {
        "degraded": True,
        "error": "upstream_timeout",
    }


def test_managed_quota_matches_only_managed_file_proxy(monkeypatch, tmp_path):
    name = "xk-managed-" + "a" * 16
    entry = {
        "provider_name": name, "last_success_ts": 1780000000,
        "subscription_usage": {"upload": 10, "download": 30, "total": 100, "private": "secret"},
    }
    monkeypatch.setattr("services.mihomo_subscriptions.list_subscriptions", lambda state: [entry])
    file = {"name": name, "vehicle_type": "File", "kind": "proxy"}
    others = [{**file, "kind": "rule"}, {**file, "vehicle_type": "HTTP"}, {**file, "name": name + "b"}]
    mihomo_clash_routes._attach_managed_quotas([file, *others], str(tmp_path))
    assert file["subscription"] == {"used": 40, "total": 100, "expires_at": 0}
    assert file["subscription_updated_at"] == 1780000000
    assert all("subscription" not in row for row in others)


def test_rules_and_providers_routes_return_safe_versioned_dtos():
    client = StubClient(
        responses={
            "rules": MihomoClashJSONResponse(
                {"rules": [{"type": "DomainSuffix", "payload": "example.test", "proxy": "AUTO", "secret": "drop"}]},
                200, 2, 120,
            ),
            "providers_proxies": MihomoClashJSONResponse(
                {"providers": {"proxy-one": {"name": "proxy-one", "healthCheck": {"enable": True}, "proxies": [{"name": "node", "alive": True}], "url": "https://secret.invalid", "headers": {"X-Token": "secret"}, "subscriptionInfo": {"Upload": 10, "Download": 20, "Total": 1000, "Expire": 1780000000}}}},
                200, 3, 220,
            ),
            "providers_rules": MihomoClashJSONResponse(
                {"providers": {"rules-one": {"name": "rules-one", "ruleCount": 9, "behavior": "domain", "path": "/private/rules"}}},
                200, 4, 180,
            ),
        }
    )
    http = make_app(ready_discovery(), client).test_client()

    rules = http.get("/api/mihomo/clash/rules")
    providers = http.get("/api/mihomo/clash/providers")
    serialized = json.dumps([rules.get_json(), providers.get_json()])

    assert rules.status_code == 200
    assert rules.get_json()["rules"][0]["target"] == "AUTO"
    assert rules.get_json()["capabilities"]["rules"] is True
    assert providers.status_code == 200
    assert [item["kind"] for item in providers.get_json()["providers"]] == ["proxy", "rule"]
    assert providers.get_json()["capabilities"]["provider_update"] is True
    assert providers.get_json()["providers"][0]["subscription"] == {
        "used": 30,
        "total": 1000,
        "expires_at": 1780000000,
    }
    assert "secret.invalid" not in serialized
    assert "X-Token" not in serialized
    assert "/private/rules" not in serialized



def test_rule_provider_content_route_is_bounded_searchable_and_redacted(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "rule-providers:\n"
        "  local/rules:\n"
        "    type: inline\n"
        "    behavior: domain\n"
        "    payload: [example.test, +.filtered.test]\n",
        encoding="utf-8",
    )
    http = make_app(
        ready_discovery(),
        StubClient(),
        mihomo_config_file=str(config),
        mihomo_root=str(tmp_path),
    ).test_client()

    response = http.get(
        "/api/mihomo/clash/providers/rule/local%2Frules/content?q=FILTER&limit=1&offset=0"
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body["rules"] == ["+.filtered.test"]
    assert body["provider"]["name"] == "local/rules"
    assert body["limit"] == 1
    assert "path" not in json.dumps(body).lower()

    missing = http.get("/api/mihomo/clash/providers/rule/missing/content")
    assert missing.status_code == 404
    assert missing.get_json()["code"] == "provider_not_found"
    assert str(tmp_path) not in json.dumps(missing.get_json())

def test_provider_actions_revalidate_kind_name_and_healthcheck():
    proxy_payload = {
        "providers": {
            "proxy/one": {
                "name": "proxy/one",
                "healthCheck": {"enable": True},
                "proxies": [{"name": "node", "alive": True}],
            }
        }
    }
    rule_payload = {"providers": {"rules-one": {"name": "rules-one", "ruleCount": 2}}}
    client = StubClient(
        responses={
            "providers_proxies": MihomoClashJSONResponse(proxy_payload, 200, 1, 100),
            "providers_rules": MihomoClashJSONResponse(rule_payload, 200, 1, 100),
        }
    )
    http = make_app(ready_discovery(), client).test_client()

    updated_proxy = http.post("/api/mihomo/clash/providers/proxy/proxy%2Fone/update")
    updated_rule = http.post("/api/mihomo/clash/providers/rule/rules-one/update")
    checked = http.post("/api/mihomo/clash/providers/proxy/proxy%2Fone/healthcheck")
    stale = http.post("/api/mihomo/clash/providers/rule/missing/update")

    assert updated_proxy.status_code == 200
    assert updated_rule.status_code == 200
    assert checked.status_code == 200
    assert stale.status_code == 409
    assert client.provider_updates == [("proxy", "proxy/one"), ("rule", "rules-one")]
    assert client.provider_healthchecks == ["proxy/one"]


@pytest.mark.parametrize("kind,now,path", [
    ("URLTest", "node-a", ["node-b"]),
    ("Selector", "node-b", ["node-b"]),
    ("Selector", "node-a", ["node-b", "node-a"]),
    ("Selector", "node-a", ["node-a"]),
])
def test_server_set_rejects_changed_or_non_manual_selection(kind, now, path):
    client = StubClient(responses={
        "proxies": MihomoClashJSONResponse(groups_payload(now, group_type=kind), 200, 1, 200),
    })
    response = make_app(ready_discovery(), client).test_client().put(
        "/api/mihomo/clash/proxy-groups/AUTO",
        json={"name": "node-b", "expected_now": "node-a", "expected_path": path},
    )
    assert response.status_code == 409
    assert response.get_json()["code"] == "proxy_selection_changed"
    assert client.selections == []


@pytest.mark.parametrize("child,path,accepted", [
    ("node-b", ["nested", "node-b"], True),
    ("AUTO", ["nested", "AUTO"], False),
    ("node-a", ["nested", "node-b"], False),
    ("node-b", ["nested"], False),
])
def test_server_set_rechecks_nested_path_before_selection(child, path, accepted):
    payload = groups_payload()
    payload["proxies"]["AUTO"]["all"].append("nested")
    payload["proxies"]["nested"] = {"type": "Selector", "now": child, "all": ["AUTO", "node-a", "node-b"]}
    client = StubClient(responses={
        "proxies": MihomoClashJSONResponse(payload, 200, 1, 200),
        "providers_proxies": MihomoClashJSONResponse({"providers": {}}, 200, 1, 50),
    })
    response = make_app(ready_discovery(), client).test_client().put(
        "/api/mihomo/clash/proxy-groups/AUTO",
        json={"name": "nested", "expected_now": "node-a", "expected_path": path},
    )
    assert response.status_code == (200 if accepted else 409)
    assert client.selections == ([("AUTO", "nested")] if accepted else [])


def test_proxy_select_is_reconciled_against_fresh_snapshot():
    audit_events = []
    client = StubClient(
        responses={
            "proxies": MihomoClashJSONResponse(groups_payload(now="node-b"), 200, 2, 200),
            "providers_proxies": MihomoClashJSONResponse(
                {
                    "providers": {
                        "demo-provider": {
                            "name": "demo-provider",
                            "proxies": [{"name": "node-b", "type": "VLESS", "alive": True}],
                        }
                    }
                },
                200,
                2,
                100,
            ),
        }
    )
    response = make_app(
        ready_discovery(),
        client,
        audit_logger=lambda ok, **metadata: audit_events.append((ok, metadata)),
    ).test_client().put(
        "/api/mihomo/clash/proxy-groups/AUTO",
        json={"name": "node-b"},
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body["ok"] is True
    assert body["group"]["now"] == "node-b"
    node = next(item for item in body["group"]["nodes"] if item["name"] == "node-b")
    assert node["provider"] == "demo-provider"
    assert body["reconciled"] is True
    assert client.selections == [("AUTO", "node-b")]
    assert client.operations == ["proxies", "proxies", "providers_proxies"]
    assert audit_events == [
        (
            True,
            {"source": "mihomo-clash", "action": "proxy-select", "group": "AUTO"},
        )
    ]


def test_global_proxy_select_is_reconciled_against_fresh_snapshot():
    client = StubClient(
        responses={
            "proxies": MihomoClashJSONResponse(groups_payload(), 200, 2, 200),
            "providers_proxies": MihomoClashJSONResponse(
                {"providers": {}}, 200, 2, 100
            ),
        }
    )
    response = make_app(ready_discovery(), client).test_client().put(
        "/api/mihomo/clash/proxy-groups/GLOBAL",
        json={"name": "AUTO"},
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body["ok"] is True
    assert body["group"]["name"] == "GLOBAL"
    assert body["group"]["now"] == "AUTO"
    assert body["reconciled"] is True
    assert client.selections == [("GLOBAL", "AUTO")]
    assert client.operations == ["proxies", "proxies", "providers_proxies"]


def test_global_proxy_select_rejects_stale_choice_or_missing_selector_before_mutation():
    missing_global = groups_payload()
    missing_global["proxies"].pop("GLOBAL")

    for payload, selection in (
        (groups_payload(), "removed-group"),
        (missing_global, "AUTO"),
    ):
        client = StubClient(
            responses={
                "proxies": MihomoClashJSONResponse(payload, 200, 2, 200),
            }
        )
        response = make_app(ready_discovery(), client).test_client().put(
            "/api/mihomo/clash/proxy-groups/GLOBAL",
            json={"name": selection},
        )

        assert response.status_code == 409
        assert response.get_json()["code"] == "proxy_selection_not_available"
        assert client.selections == []
        assert client.operations == ["proxies"]


def test_proxy_select_rejects_stale_or_unknown_choice_before_mutation():
    client = StubClient(
        responses={
            "proxies": MihomoClashJSONResponse(groups_payload(), 200, 2, 200),
        }
    )
    response = make_app(ready_discovery(), client).test_client().put(
        "/api/mihomo/clash/proxy-groups/AUTO",
        json={"name": "removed-node"},
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "proxy_selection_not_available"
    assert client.selections == []
    assert client.operations == ["proxies"]


def test_proxy_select_rejects_timeout_for_automatic_group_before_mutation():
    payload = groups_payload(group_type="URLTest")
    payload["proxies"]["node-b"]["history"] = [
        {"time": "2026-08-17T00:00:00Z", "delay": 0}
    ]
    client = StubClient(responses={
        "proxies": MihomoClashJSONResponse(payload, 200, 2, 200),
    })

    response = make_app(ready_discovery(), client).test_client().put(
        "/api/mihomo/clash/proxy-groups/AUTO",
        json={"name": "node-b"},
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "proxy_selection_timed_out"
    assert client.selections == []


def test_loadbalance_selection_is_locked_but_fixed_state_can_be_removed():
    locked = groups_payload(now="node-a", group_type="LoadBalance", fixed="node-a")
    unlocked = groups_payload(now="node-b", group_type="LoadBalance", fixed="")
    snapshots = iter([
        MihomoClashJSONResponse(locked, 200, 1, 100),
        MihomoClashJSONResponse(locked, 200, 1, 100),
        MihomoClashJSONResponse(unlocked, 200, 1, 100),
    ])
    client = StubClient(responses={
        "version": MihomoClashJSONResponse({"version": "Mihomo Meta v1.19.29"}, 200, 1, 40),
        "providers_proxies": MihomoClashJSONResponse({"providers": {}}, 200, 1, 100),
    })
    original_request = client.request_json

    def request_json(operation):
        if operation == "proxies":
            client.operations.append(operation)
            return next(snapshots)
        return original_request(operation)

    client.request_json = request_json
    http = make_app(ready_discovery(), client).test_client()
    selected = http.put("/api/mihomo/clash/proxy-groups/AUTO", json={"name": "node-b"})
    assert selected.status_code == 409
    assert selected.get_json()["code"] == "proxy_selection_locked"
    assert client.selections == []

    removed = http.delete("/api/mihomo/clash/proxy-groups/AUTO/fixed", json={})
    assert removed.status_code == 200
    assert removed.get_json()["reconciled"] is True
    assert client.unfixed == ["AUTO"]


def test_proxy_select_rejects_non_json_and_does_not_touch_upstream():
    client = StubClient()
    response = make_app(ready_discovery(), client).test_client().put(
        "/api/mihomo/clash/proxy-groups/AUTO",
        data="name=node-b",
        content_type="application/x-www-form-urlencoded",
    )

    assert response.status_code == 400
    assert response.get_json()["code"] == "invalid_proxy_selection"
    assert client.selections == []


def test_proxy_unfix_is_version_gated_reconciled_and_disconnects_only_affected_connections():
    before = groups_payload(now="node-b", group_type="URLTest", fixed="node-b")
    after = groups_payload(now="node-a", group_type="URLTest", fixed="")
    connection_payload = {
        "connections": [
            {"id": "affected", "chains": ["node-b", "AUTO"], "metadata": {}},
            {"id": "other", "chains": ["DIRECT"], "metadata": {}},
        ]
    }
    snapshots = iter([
        MihomoClashJSONResponse(before, 200, 1, 100),
        MihomoClashJSONResponse(after, 200, 1, 100),
    ])
    client = StubClient(responses={
        "version": MihomoClashJSONResponse({"version": "Mihomo Meta v1.19.29"}, 200, 1, 40),
        "connections_snapshot": MihomoClashJSONResponse(connection_payload, 200, 1, 100),
        "providers_proxies": MihomoClashJSONResponse({"providers": {}}, 200, 1, 100),
    })
    original_request = client.request_json

    def request_json(operation):
        if operation == "proxies":
            client.operations.append(operation)
            return next(snapshots)
        return original_request(operation)

    client.request_json = request_json
    response = make_app(ready_discovery(), client).test_client().delete(
        "/api/mihomo/clash/proxy-groups/AUTO/fixed",
        json={"disconnect_affected": True},
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body["reconciled"] is True
    assert body["group"]["fixed"] == ""
    assert body["connections"] == {
        "requested": True,
        "matched": 1,
        "disconnected": 1,
        "failed": 0,
        "truncated": False,
    }
    assert client.unfixed == ["AUTO"]
    assert client.disconnected == ["affected"]


def test_proxy_unfix_rejects_old_mihomo_before_mutation():
    client = StubClient(responses={
        "version": MihomoClashJSONResponse({"version": "v1.18.8"}, 200, 1, 40),
    })
    response = make_app(ready_discovery(), client).test_client().delete(
        "/api/mihomo/clash/proxy-groups/AUTO/fixed",
        json={},
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "proxy_unfix_not_supported"
    assert client.unfixed == []


def test_delay_route_forwards_only_scope_name_and_preset_id():
    client = StubClient(
        responses={
            "delay": MihomoClashJSONResponse({"delay": 87, "raw": "dropped"}, 200, 3, 20)
        }
    )
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={
            "scope": "proxy",
            "name": "node-a",
            "preset": "google",
            "url": "http://127.0.0.1/private",
        },
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body == {
        "ok": True,
        "schema_version": 1,
        "scope": "proxy",
        "name": "node-a",
        "preset": "google",
        "effective_preset": "google",
        "fallback_used": False,
        "effective_timeout_ms": 5000,
        "results": [{"name": "node-a", "delay_ms": 87}],
        "truncated": False,
    }
    assert client.delays == [("proxy", "node-a", "google")]
    # An omitted ``timeout_ms`` must keep the preset default measurable.
    assert client.delay_timeouts == [5000]


def test_delay_route_retries_transient_auto_failure_with_allowlisted_cloudflare():
    class FallbackClient(StubClient):
        def request_delay(
            self,
            scope: str,
            name: str,
            *,
            preset: str,
            timeout_ms: int | None = None,
        ):
            self.delays.append((scope, name, preset))
            self.delay_timeouts.append(timeout_ms)
            if preset == "auto":
                raise MihomoClashClientError(
                    "upstream_timeout",
                    "private target timed out",
                    status=504,
                    retryable=True,
                )
            return MihomoClashJSONResponse({"delay": 91}, 200, 3, 20)

    client = FallbackClient()
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "auto"},
    )

    assert response.status_code == 200
    assert response.get_json()["results"] == [{"name": "node-a", "delay_ms": 91}]
    assert response.get_json()["probes"] == {"google": "timeout", "cloudflare": {"node-a": 91}}
    assert response.get_json()["effective_preset"] == "cloudflare"
    assert response.get_json()["fallback_used"] is True
    assert client.delays == [
        ("proxy", "node-a", "auto"),
        ("proxy", "node-a", "cloudflare"),
    ]


def test_delay_route_retries_zero_delay_across_all_auto_targets():
    class ZeroFallbackClient(StubClient):
        def request_delay(
            self,
            scope: str,
            name: str,
            *,
            preset: str,
            timeout_ms: int | None = None,
        ):
            self.delays.append((scope, name, preset))
            self.delay_timeouts.append(timeout_ms)
            delay = 68 if preset == "yandex" else 0
            return MihomoClashJSONResponse({"delay": delay}, 200, 3, 12)

    client = ZeroFallbackClient()
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "auto"},
    )

    assert response.status_code == 200
    assert response.get_json()["results"] == [{"name": "node-a", "delay_ms": 68}]
    assert response.get_json()["effective_preset"] == "yandex"
    assert response.get_json()["fallback_used"] is True
    assert client.delays == [
        ("proxy", "node-a", "auto"),
        ("proxy", "node-a", "cloudflare"),
        ("proxy", "node-a", "yandex"),
    ]


def test_delay_route_all_preset_uses_fastest_positive_result():
    class AllTargetsClient(StubClient):
        def request_delay(
            self,
            scope: str,
            name: str,
            *,
            preset: str,
            timeout_ms: int | None = None,
        ):
            self.delays.append((scope, name, preset))
            self.delay_timeouts.append(timeout_ms)
            delays = {"google": 0, "cloudflare": 92, "yandex": 57}
            return MihomoClashJSONResponse({"delay": delays[preset]}, 200, 3, 12)

    client = AllTargetsClient()
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "all"},
    )

    assert response.status_code == 200
    assert response.get_json()["results"] == [{"name": "node-a", "delay_ms": 57}]
    assert response.get_json()["probes"] == {
        "google": {"node-a": 0}, "cloudflare": {"node-a": 92}, "yandex": {"node-a": 57},
    }
    assert response.get_json()["effective_preset"] == "all"
    assert response.get_json()["fallback_used"] is False
    assert client.delays == [
        ("proxy", "node-a", "google"),
        ("proxy", "node-a", "cloudflare"),
        ("proxy", "node-a", "yandex"),
    ]


def test_auto_group_delay_fills_zero_results_from_fallback_targets():
    class PartialGroupClient(StubClient):
        def request_delay(
            self,
            scope: str,
            name: str,
            *,
            preset: str,
            timeout_ms: int | None = None,
        ):
            self.delays.append((scope, name, preset))
            self.delay_timeouts.append(timeout_ms)
            payloads = {
                "auto": {"node-a": 45, "node-b": 0},
                "cloudflare": {"node-a": 51, "node-b": 73},
            }
            return MihomoClashJSONResponse(payloads[preset], 200, 3, 20)

    client = PartialGroupClient()
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "group", "name": "AUTO", "preset": "auto"},
    )

    assert response.status_code == 200
    assert response.get_json()["results"] == [
        {"name": "node-a", "delay_ms": 45},
        {"name": "node-b", "delay_ms": 73},
    ]
    assert response.get_json()["effective_preset"] == "cloudflare"
    assert client.delays == [
        ("group", "AUTO", "auto"),
        ("group", "AUTO", "cloudflare"),
    ]


def test_delay_route_forwards_and_clamps_the_requested_probe_timeout():
    client = StubClient(
        responses={"delay": MihomoClashJSONResponse({"delay": 64}, 200, 3, 12)}
    )
    app = make_app(ready_discovery(), client)

    within = app.test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "google", "timeout_ms": 3000},
    )
    too_large = app.test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "google", "timeout_ms": 60000},
    )
    too_small = app.test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "google", "timeout_ms": 5},
    )
    # A malformed hint must not fail the probe: measuring with the preset
    # default is more useful to the operator than a validation error.
    malformed = app.test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "google", "timeout_ms": "fast"},
    )

    assert [
        within.status_code,
        too_large.status_code,
        too_small.status_code,
        malformed.status_code,
    ] == [200, 200, 200, 200]
    assert within.get_json()["effective_timeout_ms"] == 3000
    assert too_large.get_json()["effective_timeout_ms"] == 10000
    assert too_small.get_json()["effective_timeout_ms"] == 1000
    assert malformed.get_json()["effective_timeout_ms"] == 5000
    assert client.delay_timeouts == [3000, 10000, 1000, 5000]


def test_delay_route_keeps_the_requested_timeout_on_the_cloudflare_fallback():
    class FallbackClient(StubClient):
        def request_delay(
            self,
            scope: str,
            name: str,
            *,
            preset: str,
            timeout_ms: int | None = None,
        ):
            self.delays.append((scope, name, preset))
            self.delay_timeouts.append(timeout_ms)
            if preset == "auto":
                raise MihomoClashClientError(
                    "upstream_unreachable",
                    "probe target unreachable",
                    status=502,
                    retryable=True,
                )
            return MihomoClashJSONResponse({"delay": 77}, 200, 3, 20)

    client = FallbackClient()
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "auto", "timeout_ms": 2500},
    )

    assert response.status_code == 200
    assert response.get_json()["effective_timeout_ms"] == 2500
    assert client.delay_timeouts == [2500, 2500]


def test_provider_scoped_delay_route_forwards_the_requested_timeout():
    client = StubClient(
        responses={"delay": MihomoClashJSONResponse({"delay": 33}, 200, 2, 18)}
    )
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={
            "scope": "provider-proxy",
            "provider": "provider-a",
            "name": "node-a",
            "preset": "google",
            "timeout_ms": 4000,
        },
    )

    assert response.status_code == 200
    assert response.get_json()["effective_timeout_ms"] == 4000
    assert client.delay_timeouts == [4000]


def test_explicit_google_preset_does_not_switch_targets_on_transient_failure():
    client = StubClient(error=MihomoClashClientError(
        "upstream_timeout",
        "google timed out",
        status=504,
        retryable=True,
    ))
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "google"},
    )

    assert response.status_code == 504
    assert response.get_json()["code"] == "upstream_timeout"
    assert response.get_json()["probes"] == {"google": "timeout"}
    assert client.delays == [("proxy", "node-a", "google")]


def test_delay_all_timeouts_preserve_error_status_and_each_attempt():
    client = StubClient(error=MihomoClashClientError(
        "upstream_timeout", "private upstream detail", status=504, retryable=True,
    ))
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "all"},
    )
    assert response.status_code == 504
    assert response.get_json()["probes"] == dict.fromkeys(("google", "cloudflare", "yandex"), "timeout")
    assert "private upstream detail" not in response.get_data(as_text=True)


def test_delay_route_does_not_retry_semantic_google_failure():
    client = StubClient(
        error=MihomoClashClientError(
            "endpoint_not_supported",
            "private upstream path",
            status=502,
            upstream_status=404,
        )
    )
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "google"},
    )

    assert response.status_code == 502
    assert response.get_json()["code"] == "endpoint_not_supported"
    assert client.delays == [("proxy", "node-a", "google")]


def test_group_delay_route_returns_bounded_named_results():
    client = StubClient(
        responses={
            "delay": MihomoClashJSONResponse(
                {"node-a": 87, "node-b": 0, "invalid": "timeout"},
                200,
                3,
                40,
            )
        }
    )
    response = make_app(ready_discovery(), client).test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "group", "name": "AUTO", "preset": "cloudflare"},
    )

    assert response.status_code == 200
    assert response.get_json()["results"] == [
        {"name": "node-a", "delay_ms": 87},
        {"name": "node-b", "delay_ms": 0},
    ]
    assert client.delays == [("group", "AUTO", "cloudflare")]


def test_provider_scoped_delay_route_forwards_provider_and_node_only():
    client = StubClient(
        responses={"delay": MihomoClashJSONResponse({"delay": 41}, 200, 2, 18)}
    )
    app = make_app(ready_discovery(), client)

    response = app.test_client().post(
        "/api/mihomo/clash/delay",
        json={
            "scope": "provider-proxy",
            "provider": "provider-a",
            "name": "same-name-node",
            "preset": "google",
        },
    )

    assert response.status_code == 200
    assert response.get_json()["results"] == [{"name": "same-name-node", "delay_ms": 41}]
    assert client.provider_delays == [("provider-a", "same-name-node", "google")]


def test_delay_route_returns_retry_after_when_action_guard_rejects():
    class RejectingGuard:
        def try_acquire(self, action: str, subject: str):
            assert action == "delay"
            assert subject == "authenticated"
            return None, MihomoClashActionRejected("action_busy", 3)

    client = StubClient()
    app = Flask(__name__)
    app.secret_key = "test-secret"
    app.config["TESTING"] = True
    app.register_blueprint(
        create_mihomo_clash_blueprint(
            mihomo_config_file="/safe/mihomo/config.yaml",
            mihomo_root="/safe/mihomo",
            discovery_factory=lambda _config, _root: ready_discovery(),
            client_factory=lambda _target: client,
            action_guard=RejectingGuard(),
        )
    )

    response = app.test_client().post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "google"},
    )

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "3"
    assert response.get_json()["code"] == "action_busy"
    assert client.delays == []


def test_connections_route_returns_bounded_normalized_snapshot():
    client = StubClient(
        responses={
            "connections_snapshot": MihomoClashJSONResponse(
                {
                    "downloadTotal": 100,
                    "uploadTotal": 50,
                    "memory": 200,
                    "connections": [
                        {
                            "id": "connection-1",
                            "metadata": {"host": "example.test", "sourceIP": "192.0.2.1"},
                            "chains": ["AUTO", "node-a"],
                        }
                    ],
                },
                200,
                4,
                300,
            )
        }
    )
    response = make_app(
        ready_discovery(),
        client,
        device_map_factory=lambda: {"192.0.2.1": {"name": "Laptop"}},
    ).test_client().get(
        "/api/mihomo/clash/connections"
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body["ok"] is True
    assert body["schema_version"] == 1
    assert body["connections"][0]["id"] == "connection-1"
    assert body["connections"][0]["metadata"]["source_name"] == "Laptop"
    assert body["memory"] == 200
    assert body["capabilities"]["connections_snapshot"] is True
    assert body["capabilities"]["connections_stream"] is False
    assert body["capabilities"]["connection_disconnect"] is True
    assert body["fallback"] == {"transport": "http-snapshot", "poll_interval_ms": 2000}
    assert body["telemetry"]["size_bytes"] == 300


def _connection_snapshot(*ids: str):
    return MihomoClashJSONResponse(
        {
            "connections": [
                {"id": connection_id, "metadata": {"host": "example.test"}}
                for connection_id in ids
            ]
        },
        200,
        1,
        100,
    )


def test_connections_snapshot_survives_an_optional_memory_timeout():
    client = StubClient(responses={"connections_snapshot": _connection_snapshot("still-active")})

    def unavailable_memory():
        raise MihomoClashClientError("upstream_timeout", "memory timeout", status=504)

    client.request_memory = unavailable_memory
    response = make_app(ready_discovery(), client).test_client().get("/api/mihomo/clash/connections")
    assert response.status_code == 200
    assert response.get_json()["connections"][0]["id"] == "still-active"


def test_disconnect_one_revalidates_id_before_allowlisted_mutation():
    client = StubClient(responses={"connections_snapshot": _connection_snapshot("active/one")})
    response = make_app(ready_discovery(), client).test_client().delete(
        "/api/mihomo/clash/connections/active%2Fone"
    )

    assert response.status_code == 200
    assert response.get_json()["disconnected"] is True
    assert client.disconnected == ["active/one"]
    assert client.operations == ["connections_snapshot"]


def test_disconnect_one_rejects_stale_id_without_mutation():
    client = StubClient(responses={"connections_snapshot": _connection_snapshot("active")})
    response = make_app(ready_discovery(), client).test_client().delete(
        "/api/mihomo/clash/connections/stale"
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "connection_not_found"
    assert client.disconnected == []


@pytest.mark.parametrize("body", [
    {}, {"confirm": False, "ids": ["one"]}, {"confirm": True, "ids": []},
    {"confirm": True, "ids": ["one", "one"]},
    {"confirm": True, "ids": [None]}, {"confirm": True, "ids": [" one"]},
    {"confirm": True, "ids": ["a\nb"]},
    {"confirm": True, "ids": [str(i) for i in range(25)]},
])
def test_disconnect_matched_requires_bounded_unique_confirmed_ids(body):
    client = StubClient(responses={"connections_snapshot": _connection_snapshot("one")})
    http = make_app(ready_discovery(), client).test_client()
    response = http.post("/api/mihomo/clash/connections/disconnect-matched", json=body)
    assert response.status_code == 400
    assert response.get_json()["code"] == "invalid_connection_ids"
    assert not client.operations and not client.disconnected


def test_disconnect_matched_rechecks_only_captured_ids_and_reports_partial_failure():
    client = StubClient(responses={"connections_snapshot": _connection_snapshot("one", "two", "new")})
    original = client.disconnect_connection

    def disconnect(connection_id):
        if connection_id == "two":
            raise RuntimeError("private upstream error")
        return original(connection_id)

    client.disconnect_connection = disconnect
    http = make_app(ready_discovery(), client).test_client()
    response = http.post(
        "/api/mihomo/clash/connections/disconnect-matched",
        json={"confirm": True, "ids": ["one", "two", "gone"]},
    )
    assert response.status_code == 200
    assert response.get_json() == {
        "ok": True, "schema_version": 1, "disconnected": 1, "failed": 1, "missing": 1,
    }
    assert client.operations == ["connections_snapshot"]
    assert client.disconnected == ["one"]
    assert client.disconnected_all == 0


def test_disconnect_matched_rejects_malformed_snapshot():
    client = StubClient(responses={"connections_snapshot": MihomoClashJSONResponse({}, 200, 1, 0)})
    http = make_app(ready_discovery(), client).test_client()
    response = http.post(
        "/api/mihomo/clash/connections/disconnect-matched", json={"confirm": True, "ids": ["one"]},
    )
    assert response.status_code == 502
    assert not client.disconnected


def test_disconnect_matched_does_not_limit_fresh_snapshot_to_ui_rows():
    ids = [f"connection-{i}" for i in range(1100)]
    client = StubClient(responses={"connections_snapshot": _connection_snapshot(*ids)})
    http = make_app(ready_discovery(), client).test_client()
    response = http.post(
        "/api/mihomo/clash/connections/disconnect-matched", json={"confirm": True, "ids": [ids[-1]]},
    )
    assert response.status_code == 200
    assert client.disconnected == [ids[-1]]


def test_disconnect_all_requires_confirmed_matching_count():
    client = StubClient(responses={"connections_snapshot": _connection_snapshot("one", "two")})
    http = make_app(ready_discovery(), client).test_client()

    missing = http.delete("/api/mihomo/clash/connections", json={"count": 2})
    changed = http.delete(
        "/api/mihomo/clash/connections", json={"confirm": True, "count": 1}
    )
    accepted = http.delete(
        "/api/mihomo/clash/connections", json={"confirm": True, "count": 2}
    )

    assert missing.status_code == 400
    assert missing.get_json()["code"] == "disconnect_all_confirmation_required"
    assert changed.status_code == 409
    assert changed.get_json()["current_count"] == 2
    assert accepted.status_code == 200
    assert accepted.get_json()["count"] == 2
    assert client.disconnected_all == 1


def test_facade_maps_client_error_without_leaking_exception_message():
    client = StubClient(
        error=MihomoClashClientError(
            "upstream_unreachable",
            "private socket /opt/etc/mihomo/controller.sock",
            retryable=True,
        )
    )
    response = make_app(ready_discovery(), client).test_client().get(
        "/api/mihomo/clash/proxy-groups"
    )
    serialized = json.dumps(response.get_json())

    assert response.status_code == 502
    assert response.get_json()["code"] == "upstream_unreachable"
    assert response.get_json()["retryable"] is True
    assert "/opt/etc/mihomo" not in serialized


def test_mutating_facade_uses_global_session_and_csrf_guard(monkeypatch, tmp_path):
    from services import auth_setup

    auth_setup.AUTH_DIR = str(tmp_path)
    auth_setup.AUTH_FILE = str(tmp_path / "auth.json")
    auth_setup.SECRET_KEY_FILE = str(tmp_path / "secret.key")
    (tmp_path / "auth.json").write_text(
        json.dumps({"username": "admin", "password_hash": "configured"}),
        encoding="utf-8",
    )

    client_stub = StubClient(
        responses={
            "delay": MihomoClashJSONResponse({"delay": 42}, 200, 1, 12),
        }
    )
    app = make_app(ready_discovery(), client_stub)
    auth_setup.init_auth(app)
    client = app.test_client()

    unauthorized = client.post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "google"},
    )
    assert unauthorized.status_code == 401

    clear_unauthorized = client.delete(
        "/api/mihomo/clash/diagnostics/traffic", json={"confirmed": True},
    )
    assert clear_unauthorized.status_code == 401

    with client.session_transaction() as session:
        session["auth"] = True
        session["user"] = "admin"
        session["csrf"] = "csrf-fixture"

    csrf_missing = client.post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "google"},
    )
    assert csrf_missing.status_code == 403
    assert csrf_missing.get_json()["error"] == "csrf_failed"

    clear_csrf_missing = client.delete(
        "/api/mihomo/clash/diagnostics/traffic", json={"confirmed": True},
    )
    assert clear_csrf_missing.status_code == 403
    assert clear_csrf_missing.get_json()["error"] == "csrf_failed"

    allowed = client.post(
        "/api/mihomo/clash/delay",
        json={"scope": "proxy", "name": "node-a", "preset": "google"},
        headers={"X-CSRF-Token": "csrf-fixture"},
    )
    assert allowed.status_code == 200
    assert allowed.get_json()["results"] == [{"name": "node-a", "delay_ms": 42}]


def test_routes_registry_registers_mihomo_clash_facade(monkeypatch):
    import routes
    from core.context import AppContext
    from core.settings import Settings
    from services.module_registry import ModuleRegistry

    app = Flask(__name__)
    app.config["TESTING"] = True
    monkeypatch.setattr("routes.mihomo_clash.discover_mihomo_clash_target", lambda *_args: None)

    # Register only enough of the real registry to assert the route contract:
    # replacing Flask.register_blueprint keeps unrelated optional services out
    # of this focused test while preserving factory construction.
    registered: list[str] = []
    original_register = app.register_blueprint

    def capture(blueprint, *args, **kwargs):
        registered.append(blueprint.name)
        if blueprint.name == "mihomo_clash":
            return original_register(blueprint, *args, **kwargs)
        return None

    monkeypatch.setattr(app, "register_blueprint", capture)
    context = AppContext(
        settings=Settings(
            ui_state_dir="/tmp/state",
            base_etc_dir="/tmp/etc",
            base_var_dir="/tmp/var",
        ),
        logger=app.logger,
        module_registry=ModuleRegistry("/tmp/state"),
        module_activation={
            "active_module_ids": [
                "core",
                "engine.xray",
                "engine.mihomo",
                "tool.editor",
                "tool.terminal",
                "tool.files",
                "tool.backups",
                "integration.happ",
                "tool.advanced-diagnostics",
            ]
        },
        ui_state_dir="/tmp/state",
        mihomo_config_file="/tmp/mihomo/config.yaml",
        mihomo_templates_dir="/tmp/mihomo/templates",
        mihomo_default_template="/tmp/mihomo/templates/custom.yaml",
        xray_configs_dir="/tmp/xray",
        xray_configs_dir_real="/tmp/xray",
        routing_file="/tmp/xray/05.json",
        routing_file_raw="/tmp/xray/05.jsonc",
        inbounds_file="/tmp/xray/03.json",
        outbounds_file="/tmp/xray/04.json",
        backup_dir="/tmp/backup",
        backup_dir_real="/tmp/backup",
        xray_error_log="/tmp/error.log",
        load_json=lambda *_a, **_k: {},
        save_json=lambda *_a, **_k: None,
        strip_json_comments_text=lambda value: value,
        snapshot_xray_config_before_overwrite=lambda *_a, **_k: None,
        list_backups=lambda *_a, **_k: [],
        detect_backup_target_file=lambda *_a, **_k: None,
        find_latest_auto_backup_for=lambda *_a, **_k: None,
        restart_xkeen=lambda *_a, **_k: None,
        append_restart_log=lambda *_a, **_k: None,
    )

    routes.register_blueprints(app, context)

    assert "mihomo_clash" in registered
    assert "modules" in registered
    rules: dict[str, set[str]] = {}
    for rule in app.url_map.iter_rules():
        rules.setdefault(rule.rule, set()).update(rule.methods or ())
    assert "GET" in rules["/api/mihomo/clash/status"]
    assert "GET" in rules["/api/mihomo/clash/egress-info"]
    assert "PUT" in rules["/api/mihomo/clash/runtime-mode"]
    assert "GET" in rules["/api/mihomo/clash/proxy-groups"]
    assert "GET" in rules["/api/mihomo/clash/smart/weights"]
    assert "POST" in rules["/api/mihomo/clash/smart/flush"]
    assert "GET" in rules["/api/mihomo/clash/rules"]
    assert "GET" in rules["/api/mihomo/clash/providers"]
    assert "POST" in rules[
        "/api/mihomo/clash/providers/<kind>/<path:provider_name>/update"
    ]
    assert "POST" in rules[
        "/api/mihomo/clash/providers/proxy/<path:provider_name>/healthcheck"
    ]
    assert "PUT" in rules["/api/mihomo/clash/proxy-groups/<path:group_name>"]
    assert "POST" in rules["/api/mihomo/clash/delay"]
    assert "GET" in rules["/api/mihomo/clash/connections"]
    assert "DELETE" in rules["/api/mihomo/clash/connections"]
    assert "DELETE" in rules["/api/mihomo/clash/connections/<path:connection_id>"]
    assert "DELETE" in rules["/api/mihomo/clash/connections/smart/<path:connection_id>"]

def test_background_analytics_uses_compact_connection_projection(tmp_path, monkeypatch):
    from services import mihomo_clash_dto
    captured = {}
    class Analytics:
        def __init__(self, **kwargs):
            captured.update(kwargs)
        def start(self):
            pass
    def unexpected(*args, **kwargs):
        raise AssertionError("background analytics built a browser explanation")
    monkeypatch.setenv("XKEEN_MIHOMO_TRAFFIC_ANALYTICS_ENABLE", "1")
    monkeypatch.setenv("XKEEN_MIHOMO_TRAFFIC_DEMO", "0")
    monkeypatch.setattr(mihomo_clash_routes, "MihomoTrafficAnalyticsCollector", Analytics)
    monkeypatch.setattr(mihomo_clash_dto, "build_mihomo_clash_routing_explanation", unexpected)
    client = StubClient({"connections_snapshot": MihomoClashJSONResponse({"connections": [
        {"id": "one", "download": 25, "metadata": {"sourceIP": "192.0.2.1"}},
    ]}, 200, 1, 10)})
    create_mihomo_clash_blueprint(
        mihomo_config_file="/safe/config.yaml", mihomo_root="/safe", ui_state_dir=str(tmp_path),
        discovery_factory=lambda *_: ready_discovery(), client_factory=lambda _: client,
        device_map_factory=lambda: {},
    )
    snapshot = captured["connections_factory"]()
    assert snapshot["connections"][0]["download"] == 25
    assert "routing_explanation" not in snapshot["connections"][0]
