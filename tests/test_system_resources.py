from __future__ import annotations

from pathlib import Path

import pytest
from flask import Flask

import routes.system_resources as resource_routes
from routes.system_resources import create_system_resources_blueprint
from services.system_resources import reset_system_resource_sampler, sample_system_resources
from services.system_resources_history import checks


@pytest.mark.parametrize("disk,partition", [
    ("/dev/sdp", "/dev/sdp1"), ("/dev/mmcblk0", "/dev/mmcblk0p2"), ("/dev/nvme0n1", "/dev/nvme0n1p3"),
])
def test_router_storage_groups_partitions_under_their_disk(monkeypatch, disk, partition):
    rows = f"device\t{disk}\t4096\t-\t0\t\ndevice\t{partition}\t1024\text4\t0\tData\nmount\t/opt\n"
    monkeypatch.setattr(checks, "_run", lambda *args: rows)
    root, child = checks.storage()["devices"]
    assert "parent" not in root
    assert child["parent"] == disk
    assert child["mounts"] == ["/opt"]


def test_router_checks_reuse_utility_records_and_limit_fields(monkeypatch):
    results = {
        "storage_dashboard.sh": "device\t/dev/sda1\t1024\text4\t0\tМой диск\nmount\t/opt\n",
        "device_lock_detector.sh": "holder\t12\tpython3\nstatus\t0\t1\n",
        "sysmon_keenetic.sh": '{"xray_config":"error","mihomo_config":"ok","secret":"private"}',
        "version_check.sh": "version\tmihomo\t1.2.3\t\tunknown\nprofile\tmihomo\tcustom\n",
    }
    calls = []

    def run(script, *args, **kwargs):
        calls.append((script, args))
        return results[script]

    monkeypatch.setattr(checks, "_run", run)
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())
    client = app.test_client()
    root = "/api/system/router/"
    storage = client.get(root + "storage")
    assert storage.headers["Cache-Control"] == "no-store"
    assert storage.json["devices"][0]["label"] == "Мой диск"
    assert storage.json["devices"][0]["size_bytes"] == 1024 * 1024
    assert len(calls) == 1
    for bad in ("/dev/sda1;id", "/dev/../etc", "--choose", "/dev/sda1\n"):
        assert client.get(root + "storage/holders", query_string={"device": bad}).status_code == 400
    assert len(calls) == 1
    holders = client.get(root + "storage/holders?device=/dev/sda1").json
    assert holders["partial"] and holders["processes"] == [{"pid": 12, "name": "python3"}]
    assert client.post(root + "config-check").json == {"ok": True, "configs": {"xray": "error", "mihomo": "ok"}}
    assert client.get(root + "versions").json["versions"]["mihomo"]["profile"] == "custom"
    assert calls[-1][1] == ("--records", "--offline")
    assert client.post(root + "versions").status_code == 200
    assert calls[-1][1] == ("--records",)
    results["version_check.sh"] = "python3\t3.11\n"
    assert client.get(root + "packages").json["packages"] == [{"name": "python3", "version": "3.11"}]


def test_resource_sampler_returns_cpu_memory_load_and_uptime():
    samples = {
        "/proc/stat": "cpu  100 0 50 850 0 0 0 0 0 0\n",
        "/proc/meminfo": "MemTotal: 1000 kB\nMemAvailable: 400 kB\nSwapTotal: 200 kB\nSwapFree: 150 kB\n",
        "/proc/loadavg": "0.25 0.50 0.75 1/10 42\n",
        "/proc/uptime": "1234.56 999.00\n",
    }

    reset_system_resource_sampler()
    payload = sample_system_resources(reader=lambda path: samples[path.as_posix()], clock=lambda: 77.9)

    assert payload["sampled_at"] == 77
    assert payload["cpu"]["percent"] == 15.0
    assert payload["cpu"]["load_1m"] == 0.25
    assert payload["memory"] == {
        "total_bytes": 1_024_000,
        "used_bytes": 614_400,
        "available_bytes": 409_600,
        "percent": 60.0,
        "swap_total_bytes": 204_800,
        "swap_used_bytes": 51_200,
        "programs_bytes": 614_400,
        "cache_bytes": 409_600,  # no MemFree line: everything available counts as cache
        "free_bytes": 0,
    }
    assert payload["uptime_seconds"] == 1234


def test_resource_sampler_cpu_is_delta_based_after_first_sample():
    current = {"stat": "cpu 100 0 0 900\n"}
    fixed = {
        "/proc/meminfo": "MemTotal: 100 kB\nMemAvailable: 50 kB\n",
        "/proc/loadavg": "0 0 0\n",
        "/proc/uptime": "1 0\n",
    }

    def reader(path: Path) -> str:
        key = path.as_posix()
        return current["stat"] if key == "/proc/stat" else fixed[key]

    reset_system_resource_sampler()
    sample_system_resources(reader=reader)
    current["stat"] = "cpu 180 0 0 920\n"
    payload = sample_system_resources(reader=reader)
    assert payload["cpu"]["percent"] == 80.0


def test_resource_sampler_adds_optional_dashboard_telemetry(monkeypatch):
    samples = {
        "/proc/stat": "cpu 100 0 0 900\n",
        "/proc/meminfo": "MemTotal: 100 kB\nMemAvailable: 50 kB\nSwapTotal: 200 kB\nSwapFree: 150 kB\n",
        "/proc/loadavg": "0.25 0.50 0.75 3/42 42\n",
        "/proc/uptime": "1234 0\n",
        "/proc/net/dev": "Inter-| Receive | Transmit\n eth0: 100 0 0 0 0 0 0 0 200 0 0 0 0 0 0 0\n",
        "/sys/class/thermal/thermal_zone0/temp": "48250\n",
    }

    class Usage:
        total = 1000
        used = 250
        free = 750

    reset_system_resource_sampler()
    monkeypatch.setattr("services.system_resources.os.path.isdir", lambda path: path == "/opt")
    payload = sample_system_resources(
        reader=lambda path: samples[path.as_posix()],
        clock=lambda: 77.9,
        disk_usage=lambda path: Usage(),
    )

    assert payload["schema_version"] == 1
    assert payload["cpu"]["runnable_tasks"] == 3
    assert payload["cpu"]["total_tasks"] == 42
    assert payload["network"]["interfaces"][0]["name"] == "eth0"
    assert payload["storage"]["percent"] == 25.0
    assert payload["storage"]["path"] == "/opt"
    assert payload["temperature_celsius"] == 48.2


def test_system_resources_route_is_no_store(monkeypatch):
    monkeypatch.setattr(resource_routes, "sample_system_resources", lambda: {"schema_version": 1, "cpu": {}, "memory": {}})
    monkeypatch.setattr(resource_routes, "cached_router_diagnostics", lambda: {"internet": {"available": False}})
    monkeypatch.setattr(resource_routes, "cached_router_system", lambda: {"available": False, "state": "unavailable", "cpu": {}, "memory": {}})
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    response = app.test_client().get("/api/system/resources")

    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    assert response.get_json()["router"]["internet"]["available"] is False
    assert response.headers["Cache-Control"] == "no-store"


def test_system_resources_route_has_safe_unavailable_error(monkeypatch):
    def fail():
        raise OSError("procfs details must not leak")

    monkeypatch.setattr(resource_routes, "sample_system_resources", fail)
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    response = app.test_client().get("/api/system/resources")

    assert response.status_code == 503
    assert response.get_json()["code"] == "system_resources_unavailable"
    assert "procfs" not in response.get_data(as_text=True)


def test_optional_router_diagnostics_failure_keeps_resource_endpoint_available(monkeypatch):
    monkeypatch.setattr(resource_routes, "sample_system_resources", lambda: {"schema_version": 1, "sampled_at": 7, "cpu": {}, "memory": {}})
    monkeypatch.setattr(resource_routes, "cached_router_diagnostics", lambda: (_ for _ in ()).throw(RuntimeError("secret")))
    monkeypatch.setattr(resource_routes, "cached_router_system", lambda: {"available": False, "state": "unavailable", "cpu": {}, "memory": {}})
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    response = app.test_client().get("/api/system/resources")

    assert response.status_code == 200
    assert response.get_json()["router"]["rci"]["state"] == "unavailable"
    assert "secret" not in response.get_data(as_text=True)


def test_system_resources_prefers_keenetic_metrics_when_the_rci_branch_is_available(monkeypatch):
    monkeypatch.setattr(
        resource_routes,
        "sample_system_resources",
        lambda: {
            "schema_version": 1,
            "sampled_at": 7,
            "cpu": {"percent": 56.0},
            "memory": {"percent": 56.0, "used_bytes": 568_000, "total_bytes": 1_015_000},
        },
    )
    monkeypatch.setattr(resource_routes, "cached_router_diagnostics", lambda: {"internet": {"available": False}})
    monkeypatch.setattr(
        resource_routes,
        "cached_router_system",
        lambda: {
            "available": True,
            "state": "available",
            "cpu": {"percent": 3.0},
            "memory": {"percent": 44.2, "used_bytes": 463_120 * 1024, "total_bytes": 1_048_576 * 1024},
        },
    )
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    payload = app.test_client().get("/api/system/resources").get_json()

    assert payload["cpu"]["percent"] == 3.0
    assert payload["memory"]["percent"] == 56.0  # /proc/meminfo wins: the firmware counts the cache differently
    assert payload["resource_telemetry"]["source"] == "keenetic_rci"
    assert payload["resource_telemetry"]["comparison"]["linux_procfs"]["memory_percent"] == 56.0


def test_process_route_is_separate_and_no_store(monkeypatch):
    monkeypatch.setattr(
        resource_routes,
        "sample_router_processes",
        lambda: {"schema_version": 1, "sampled_at": 10, "items": [], "count": 0},
    )
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    response = app.test_client().get("/api/system/processes")

    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    assert response.headers["Cache-Control"] == "no-store"


def test_dns_diagnostics_route_reads_log_only_on_request(monkeypatch):
    calls = []

    def sample():
        calls.append(True)
        return {"available": True, "state": "ok", "failure_count": 0}

    monkeypatch.setattr(resource_routes, "sample_dns_diagnostics", sample)
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    response = app.test_client().get("/api/system/router/dns-diagnostics")

    assert response.status_code == 200
    assert calls == [True]
    assert response.get_json()["state"] == "ok"
    assert response.get_json()["ok"] is True
    assert response.headers["Cache-Control"] == "no-store"


def test_dns_diagnostics_route_hides_sampler_failure(monkeypatch):
    monkeypatch.setattr(
        resource_routes,
        "sample_dns_diagnostics",
        lambda: (_ for _ in ()).throw(RuntimeError("secret log command")),
    )
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    response = app.test_client().get("/api/system/router/dns-diagnostics")

    assert response.status_code == 503
    assert response.get_json()["code"] == "router_dns_diagnostics_unavailable"
    assert "secret log command" not in response.get_data(as_text=True)


def test_on_demand_router_routes_keep_rci_branches_separate(monkeypatch):
    monkeypatch.setattr(resource_routes, "sample_router_clients", lambda: {"available": True, "top": [{"name": "laptop"}]})
    monkeypatch.setattr(resource_routes, "sample_router_lte", lambda: {"available": False})
    monkeypatch.setattr(resource_routes, "cached_router_capabilities", lambda: {"available": True, "lte": False})
    monkeypatch.setattr(resource_routes, "channel_check", lambda target, include_trace=False: {"available": True, "target": target, "include_trace": include_trace})
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())
    client = app.test_client()

    clients = client.get("/api/system/router/clients")
    lte = client.get("/api/system/router/lte")
    capabilities = client.get("/api/system/router/capabilities")
    channel = client.get("/api/system/router/channel-check?target=example.com&trace=1")

    assert clients.status_code == 200
    assert clients.get_json()["top"][0]["name"] == "laptop"
    assert lte.get_json()["available"] is False
    assert capabilities.get_json()["lte"] is False
    assert channel.get_json()["include_trace"] is True
    assert channel.headers["Cache-Control"] == "no-store"


def test_modem_probe_route_is_scoped(monkeypatch):
    class FakeModemControl:
        def probe(self, modem_id):
            assert modem_id == "UsbQmi1"
            return {"modem": {"id": modem_id}, "transports": [], "preferred_transport": None}

    monkeypatch.setattr(resource_routes, "MODEM_CONTROL_SERVICE", FakeModemControl())
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())
    client = app.test_client()

    probe = client.post("/api/system/router/lte/UsbQmi1/probe")

    assert probe.status_code == 200
    assert probe.get_json()["modem"]["id"] == "UsbQmi1"
    assert probe.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("post", "/api/system/router/lte/UsbQmi1/reset", {"confirmation": "UsbQmi1"}),
        ("get", "/api/system/router/lte/operations/legacy-operation", None),
    ],
)
def test_removed_modem_operation_routes_return_not_found(monkeypatch, method, path, payload):
    class FakeModemControl:
        def probe(self, _modem_id):
            return {"modem": {"id": _modem_id}, "transports": [], "preferred_transport": None}

    monkeypatch.setattr(resource_routes, "MODEM_CONTROL_SERVICE", FakeModemControl())
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    client = app.test_client()
    response = getattr(client, method)(path, json=payload) if payload is not None else getattr(client, method)(path)

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "payload", "code", "status"),
    [
        ("post", "/api/system/router/lte/Usb%3Bbad/probe", None, "invalid_modem_id", 400),
        ("post", "/api/system/router/lte/UsbQmi9/probe", None, "modem_not_found", 404),
    ],
)
def test_modem_probe_route_maps_safe_service_errors(monkeypatch, method, path, payload, code, status):
    from services.router_modem_control import ModemControlError

    class FakeModemControl:
        def probe(self, modem_id):
            if "bad" in modem_id:
                raise AssertionError("invalid route id must not reach service")
            raise ModemControlError("modem_not_found")

    monkeypatch.setattr(resource_routes, "MODEM_CONTROL_SERVICE", FakeModemControl())
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    client = app.test_client()
    response = getattr(client, method)(path, json=payload) if payload is not None else getattr(client, method)(path)

    assert response.status_code == status
    assert response.get_json()["code"] == code
    assert response.headers["Cache-Control"] == "no-store"


def test_modem_route_does_not_expose_service_exception_text(monkeypatch):
    from services.router_modem_control import ModemControlError

    class FakeModemControl:
        def probe(self, _modem_id):
            raise ModemControlError("private_device_path", "/dev/ttyUSB1 secret IMEI")

    monkeypatch.setattr(resource_routes, "MODEM_CONTROL_SERVICE", FakeModemControl())
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    response = app.test_client().post("/api/system/router/lte/UsbQmi1/probe")

    assert response.status_code == 502
    assert response.get_json()["code"] == "modem_probe_failed"
    assert "/dev/" not in response.get_data(as_text=True)
    assert "IMEI" not in response.get_data(as_text=True)
    assert response.headers["Cache-Control"] == "no-store"


def test_channel_route_rejects_invalid_target(monkeypatch):
    monkeypatch.setattr(resource_routes, "channel_check", lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("invalid target")))
    app = Flask(__name__)
    app.register_blueprint(create_system_resources_blueprint())

    response = app.test_client().get("/api/system/router/channel-check?target=bad%20target")

    assert response.status_code == 400
    assert response.get_json()["code"] == "invalid_channel_target"


def test_queue_from_procs_running():
    samples = {
        "/proc/stat": "cpu 100 0 0 900\nprocs_running 4\n",
        "/proc/meminfo": "MemTotal: 100 kB\nMemAvailable: 50 kB\n",
        "/proc/loadavg": "0 0 0\n",
        "/proc/uptime": "1 0\n",
    }
    reset_system_resource_sampler()

    payload = sample_system_resources(reader=lambda path: samples[path.as_posix()])

    assert payload["cpu"]["queue"] == 3  # the sampler itself is not a waiting task
    samples["/proc/stat"] = "cpu 100 0 0 900\nprocs_running 1\n"
    assert sample_system_resources(reader=lambda path: samples[path.as_posix()])["cpu"]["queue"] == 0
    samples["/proc/stat"] = "cpu 100 0 0 900\n"
    assert sample_system_resources(reader=lambda path: samples[path.as_posix()])["cpu"]["queue"] == 0


def test_memory_is_split_into_programs_cache_and_free():
    samples = {
        "/proc/stat": "cpu 100 0 0 900\n",
        "/proc/meminfo": "MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 400 kB\n",
        "/proc/loadavg": "0 0 0\n",
        "/proc/uptime": "1 0\n",
    }
    reset_system_resource_sampler()

    memory = sample_system_resources(reader=lambda path: samples[path.as_posix()])["memory"]

    assert memory["percent"] == 60.0  # (MemTotal - MemAvailable) / MemTotal, cache not counted
    assert memory["programs_bytes"] == 600 * 1024
    assert memory["cache_bytes"] == 300 * 1024
    assert memory["free_bytes"] == 100 * 1024
    assert memory["used_bytes"] == 600 * 1024  # the old fields stay for the header monitor
