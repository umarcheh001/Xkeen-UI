from __future__ import annotations

import threading
import time
import gc
import weakref

from services.mihomo_clash_client import MihomoClashJSONResponse
from services.mihomo_clash_target import MihomoClashTarget
from services.mihomo_clash_telemetry import (
    TelemetryHub,
    TelemetrySubscriptionClosed,
    get_telemetry_hub,
    mihomo_target_fingerprint,
    stop_all_telemetry_hubs,
)


class StubClient:
    instances = 0
    connections = 0
    memories = 0

    def __init__(self, _target):
        type(self).instances += 1

    def request_json(self, operation):
        assert operation == "connections_snapshot"
        type(self).connections += 1
        return MihomoClashJSONResponse(
            {"downloadTotal": 100 + self.connections, "uploadTotal": 40, "connections": []},
            200,
            0,
            32,
        )

    def request_memory(self):
        type(self).memories += 1
        return MihomoClashJSONResponse({"inuse": 2048}, 200, 0, 16)


class TrafficClient(StubClient):
    traffic = 0

    def request_json(self, operation):
        if operation == "version":
            return MihomoClashJSONResponse({"version": "Mihomo Meta v1.19.12"}, 200, 0, 32)
        return super().request_json(operation)

    def request_traffic(self):
        type(self).traffic += 1
        return MihomoClashJSONResponse({"down": 50, "up": 20}, 200, 0, 16)


def target():
    return MihomoClashTarget(transport="tcp", port=9090, loopback_host="127.0.0.1")


def test_target_fingerprint_rotates_with_secret_without_exposing_it():
    first = MihomoClashTarget(transport="tcp", port=9090, loopback_host="127.0.0.1", secret="one")
    second = MihomoClashTarget(transport="tcp", port=9090, loopback_host="127.0.0.1", secret="two")
    fingerprints = (mihomo_target_fingerprint(first), mihomo_target_fingerprint(second))
    assert fingerprints[0] != fingerprints[1]
    assert "one" not in fingerprints and "two" not in fingerprints


def test_ten_subscribers_share_one_reader_per_source_and_fanout():
    StubClient.instances = StubClient.connections = StubClient.memories = 0
    hub = TelemetryHub(
        target(),
        client_factory=StubClient,
        cadences={"connections": 0.5, "memory": 0.5, "traffic": 1},
        stop_grace_seconds=0,
    )
    subscriptions = [hub.subscribe() for _ in range(10)]
    assert all(subscription is not None for subscription in subscriptions)
    deadline = time.time() + 1
    frames = []
    for subscription in subscriptions:
        frame = None
        while time.time() < deadline and frame is None:
            try:
                frame = subscription.get(timeout=0.05)
            except Exception:
                pass
        frames.append(frame)
    assert all(frames)
    assert all(frame["type"] == "mihomo-clash-telemetry" for frame in frames)
    assert all(frame["payload"].get("connections") or frame["payload"].get("memory") for frame in frames)
    assert StubClient.instances == 2  # one client object per source reader
    for subscription in subscriptions:
        subscription.close()
    assert hub.subscriber_count == 0
    assert hub.running is False


def test_source_failure_is_stale_and_does_not_stop_sibling_reader():
    class FailingClient(StubClient):
        def request_json(self, operation):
            raise RuntimeError("connections down")

    hub = TelemetryHub(
        target(),
        client_factory=FailingClient,
        cadences={"connections": 0.03, "memory": 0.03, "traffic": 1},
        stop_grace_seconds=0,
    )
    subscription = hub.subscribe()
    assert subscription is not None
    frames = []
    deadline = time.time() + 1
    while time.time() < deadline and len(frames) < 4:
        try:
            frames.append(subscription.get(timeout=0.1))
        except Exception:
            pass
    assert frames
    assert any(frame["payload"].get("memory", {}).get("inuse") == 2048 for frame in frames)
    assert any(frame["payload"]["sources"]["connections"]["state"] == "error" for frame in frames)
    subscription.close()


def test_optional_traffic_reader_is_version_gated_and_independent():
    TrafficClient.traffic = 0
    hub = TelemetryHub(
        target(),
        client_factory=TrafficClient,
        traffic_enabled=True,
        cadences={"connections": 0.1, "memory": 0.1, "traffic": 0.02},
        stop_grace_seconds=0,
    )
    subscription = hub.subscribe()
    deadline = time.time() + 1
    observed = None
    while time.time() < deadline:
        try:
            frame = subscription.get(timeout=0.1)
        except Exception:
            continue
        if frame["payload"].get("traffic"):
            observed = frame["payload"]["traffic"]
            break
    assert observed == {"download": 50, "upload": 20}
    assert TrafficClient.traffic >= 1
    subscription.close()


def test_slow_consumer_is_disconnected_without_blocking_registry():
    hub = TelemetryHub(
        target(),
        client_factory=StubClient,
        cadences={"connections": 0.01, "memory": 0.01, "traffic": 1},
        queue_size=1,
        stop_grace_seconds=0,
    )
    subscription = hub.subscribe()
    assert subscription is not None
    deadline = time.time() + 1
    while time.time() < deadline and not subscription.closed.is_set():
        time.sleep(0.02)
    assert subscription.closed.is_set()
    assert subscription.closed_reason == "slow_consumer"


def test_published_frames_are_isolated_without_mutating_source_payloads():
    hub = TelemetryHub(target(), client_factory=StubClient, stop_grace_seconds=0)
    connections = {
        "schema_version": 1,
        "connections": [{"id": "one", "metadata": {"host": "example.test"}}],
        "download_total": 100,
        "upload_total": 40,
    }

    hub._publish_success("connections", connections)
    hub._publish_success("memory", {"inuse": 2048})

    latest = hub._latest_frame_locked()
    assert latest["payload"]["connections"]["memory"] == 2048
    assert "memory" not in connections

    latest["payload"]["connections"]["connections"][0]["id"] = "mutated"
    assert hub._latest_frame_locked()["payload"]["connections"]["connections"][0]["id"] == "one"


def test_only_latest_snapshot_is_retained_and_stop_releases_payloads():
    class Payload(dict):
        pass

    hub = TelemetryHub(target())
    references = []
    for index in range(60):
        payload = Payload({
            "connections": [{"id": str(index), "metadata": {"host": "example.test"}}],
            "download_total": index, "upload_total": 0,
        })
        references.append(weakref.ref(payload))
        hub._publish_success("connections", payload)
    del payload
    gc.collect()
    assert all(reference() is None for reference in references[:-1])
    assert references[-1]() is not None
    assert hub._latest_frame_locked()["payload"]["connections"]["connections"][0]["id"] == "59"
    hub.stop()
    gc.collect()
    assert references[-1]() is None
    assert hub._latest_frame_locked() is None
    assert all(source.payload is None for source in hub._sources.values())
    assert hub._previous_totals is None
    assert hub._last_rates is None


def test_idle_stop_drops_data_and_late_reader_cannot_repopulate_restarted_hub():
    started = threading.Event()
    release = threading.Event()

    class HeldClient(StubClient):
        def request_json(self, operation):
            started.set()
            assert release.wait(2)
            return MihomoClashJSONResponse({"connections": [{"id": "old"}]}, 200, 0, 32)

    hub = TelemetryHub(
        target(), client_factory=HeldClient, device_map_factory=dict, stop_grace_seconds=0,
    )
    first = hub.subscribe()
    try:
        assert started.wait(1)
        old_stop = hub._stop_event
        first.close()
        assert hub._latest_frame_locked() is None
        hub.client_factory = StubClient
        second = hub.subscribe()
        assert hub._stop_event is not old_stop
        release.set()
        hub._publish_success("connections", {"connections": [{"id": "late"}]}, reader_stop=old_stop)
        hub._publish_error("memory", RuntimeError("late"), reader_stop=old_stop)
        deadline = time.time() + 1
        while time.time() < deadline:
            frame = second.get(timeout=0.5)
            if "connections" in frame["payload"]:
                assert frame["payload"]["connections"]["connections"] == []
                break
        else:
            raise AssertionError("new reader did not publish")
        hub.stop()
        assert second.queue.qsize() == 1
        assert second.queue.get_nowait() is None
        assert hub._latest_frame_locked() is None
    finally:
        release.set()
        hub.stop()


def test_registry_deduplicates_target_and_idle_hub_can_be_recreated():
    stop_all_telemetry_hubs()
    first = get_telemetry_hub(target(), client_factory=StubClient, stop_grace_seconds=0)
    second = get_telemetry_hub(target(), client_factory=StubClient, stop_grace_seconds=0)
    assert first is second
    subscription = first.subscribe()
    assert subscription is not None
    subscription.close()
    replacement = get_telemetry_hub(target(), client_factory=StubClient, stop_grace_seconds=0)
    assert replacement is not first
    stop_all_telemetry_hubs()


def test_idle_timeout_releases_the_last_frame_and_source_payloads():
    hub = TelemetryHub(
        target(), client_factory=StubClient,
        cadences={"connections": 0.5, "memory": 0.5}, stop_grace_seconds=0.02,
    )
    try:
        subscription = hub.subscribe()
        assert subscription.get(timeout=1)["payload"]
        subscription.close()
        deadline = time.time() + 1
        while hub.running and time.time() < deadline:
            time.sleep(0.01)
        assert not hub.running
        assert hub._latest_frame_locked() is None
        assert all(state.payload is None for state in hub._sources.values())
    finally:
        hub.stop()
