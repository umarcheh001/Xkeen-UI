from __future__ import annotations

import gc
import sqlite3
import threading
import tracemalloc
from pathlib import Path

import pytest

from services.mihomo_traffic_analytics import (
    BUCKET_SECONDS,
    DEFAULT_RETENTION_SECONDS,
    MAX_RESOURCE_ROWS_PER_BUCKET,
    MAX_PENDING_BUCKETS,
    MAX_ROUTE_ROWS_PER_BUCKET,
    MAX_CONNECTIONS,
    MihomoTrafficAnalyticsCollector,
    _bucket,
)
from services.mihomo_traffic_simulator import MihomoTrafficScenario


def test_storage_failure_retries_without_losing_or_duplicating_traffic(tmp_path, monkeypatch):
    clock = Clock()
    collector, calls = _ticking_collector(tmp_path, lambda: connection_snapshot(download=0, upload=0), clock)
    collector._tick(clock())
    bucket = _bucket(clock())
    route = (bucket, "192.0.2.10", "Laptop", "VPN", "node")
    resource = (bucket, "192.0.2.10", "Laptop", "example.test", "VPN")
    total = (bucket, "192.0.2.10", "Laptop")
    collector._pending_routes[route] = [50, 0]
    collector._pending_resources[resource] = [50, 0]
    collector._pending_totals[total] = [0, 0, 0, 0, 0, 50, 0]
    connect = collector._connect
    with monkeypatch.context() as fault:
        fault.setattr(collector, "_connect", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
        clock.value += 60
        collector._tick(clock())
    assert collector._pending_routes[route] == [50, 0]
    assert collector._storage_error == "database is locked"
    assert collector._connection_samples == 2
    collector._pending_routes[route][0] += 20
    collector._pending_resources[resource][0] += 20
    collector._pending_totals[total][5] += 20
    clock.value += 60
    collector._tick(clock())
    collector._flush_pending()
    connection = connect()
    try:
        assert connection.execute("SELECT SUM(download) FROM traffic_route").fetchone()[0] == 70
        assert connection.execute("SELECT SUM(download) FROM traffic_resource").fetchone()[0] == 70
        assert connection.execute("SELECT SUM(mihomo_download) FROM traffic_total").fetchone()[0] == 70
    finally:
        connection.close()
    assert not collector._storage_error


@pytest.mark.parametrize("failure_stage", ["resource", "commit"])
def test_partial_transaction_rolls_back_and_merges_concurrent_samples(tmp_path, monkeypatch, failure_stage):
    collector, _ = _ticking_collector(tmp_path, lambda: {}, Clock())
    key = (1_800_000_000, "ip", "Device", "VPN", "node")
    collector._pending_routes[key] = [50, 0]
    connect = collector._connect

    class FailingConnection:
        def __init__(self):
            self.connection = connect()

        def executemany(self, sql, rows):
            if failure_stage == "resource" and "traffic_resource" in sql:
                collector._pending_routes[key][0] += 20
                raise sqlite3.OperationalError("disk full")
            return self.connection.executemany(sql, rows)

        def execute(self, *args):
            return self.connection.execute(*args)

        def commit(self):
            collector._pending_routes[key][0] += 20
            raise sqlite3.OperationalError("disk full")

        def close(self):
            self.connection.close()

    with monkeypatch.context() as fault:
        fault.setattr(collector, "_connect", FailingConnection)
        with pytest.raises(sqlite3.OperationalError, match="disk full"):
            collector._flush_pending()
    assert collector._pending_routes[key] == [70, 0]
    collector._flush_pending()
    connection = connect()
    try:
        assert connection.execute("SELECT SUM(download) FROM traffic_route").fetchone()[0] == 70
    finally:
        connection.close()


def test_long_storage_outage_keeps_bounded_retry_data(tmp_path, monkeypatch):
    collector, _ = _ticking_collector(tmp_path, lambda: {}, Clock())
    monkeypatch.setattr(collector, "_connect", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("disk full")))
    for bucket in range(10):
        for index in range(MAX_CONNECTIONS + 5):
            collector._pending_totals[(bucket * BUCKET_SECONDS, str(index), "Device")] = [0, 0, 0, 0, 0, index, 0]
        for index in range(100):
            collector._pending_routes[(bucket * BUCKET_SECONDS, "ip", "Device", str(index), "node")] = [index, 0]
            collector._pending_resources[(bucket * BUCKET_SECONDS, "ip", "Device", str(index), "VPN")] = [index, 0]
        with pytest.raises(sqlite3.OperationalError):
            collector._flush_pending()
        assert len(collector._pending_totals) <= MAX_PENDING_BUCKETS * MAX_CONNECTIONS
        assert len(collector._pending_routes) <= MAX_PENDING_BUCKETS * MAX_ROUTE_ROWS_PER_BUCKET
        assert len(collector._pending_resources) <= MAX_PENDING_BUCKETS * MAX_RESOURCE_ROWS_PER_BUCKET
    assert collector._storage_dropped_rows > 0
    assert min(key[0] for key in collector._pending_totals) == 7 * BUCKET_SECONDS


def test_reconciliation_retains_only_clients_with_a_baseline(tmp_path):
    clock = Clock()
    snapshot = {"connections": []}
    collector, _ = _ticking_collector(tmp_path, lambda: snapshot, clock)
    collector._sample_connections(clock())
    collector._sample_clients(clock())
    for batch in range(10):
        snapshot["connections"] = [
            {"id": f"{batch}-{index}", "metadata": {"source_ip": f"2001:db8::{batch * 20 + index}"},
             "download": 10} for index in range(20)
        ]
        collector._sample_connections(clock())
        collector._sample_clients(clock())
        clock.value += 30
    assert not collector._mihomo_since_clients
    assert sum(row[5] for row in collector._pending_totals.values()) == 2000


def test_upstream_truncation_is_reported_after_dto_normalization(tmp_path):
    collector, _ = _ticking_collector(tmp_path, lambda: {
        "connections": [], "total_connections": 1010, "truncated": True,
    }, Clock())
    collector._sample_connections(1_800_000_000)
    assert collector.summary(range_seconds=3600)["quality"]["connections"]["truncated_samples"] == 1


def test_internal_connections_are_grouped_separately_without_losing_traffic(tmp_path):
    clock = Clock()
    rows = [
        {"id": "dns", "metadata": {"type": "Inner", "source_ip": ""}, "download": 0},
        {"id": "missing", "metadata": {"type": "TProxy", "source_ip": ""}, "download": 0},
    ]
    collector, _ = _ticking_collector(tmp_path, lambda: {"connections": rows}, clock)
    collector._sample_connections(clock())
    rows[0]["download"] = 50
    rows[1]["download"] = 30
    clock.value += 10
    collector._sample_connections(clock())
    for flush in (False, True):
        if flush:
            collector._flush_pending()
        payload = collector.summary(range_seconds=3600)
        sources = {device["ip"]: device for device in payload["devices"]}
        assert sources["mihomo-internal"]["name"] == "Служебный трафик Mihomo"
        assert sources["mihomo-internal"]["mihomo_bytes"] == 50
        assert sources["unknown"]["name"] == "Трафик без адреса источника"
        assert sources["unknown"]["mihomo_bytes"] == 30
        assert payload["summary"]["mihomo_bytes"] == 80


def test_legacy_unknown_history_gets_a_clear_label_without_reclassifying_bytes(tmp_path):
    clock = Clock()
    collector, _ = _ticking_collector(tmp_path, lambda: {}, clock)
    bucket = _bucket(clock())
    connection = collector._connect()
    try:
        connection.execute("INSERT INTO traffic_route VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (bucket, "unknown", "Неизвестное устройство", "VPN", "node", 50, 10))
        connection.execute("INSERT INTO traffic_resource VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (bucket, "unknown", "Неизвестное устройство", "example.test", "VPN", 50, 10))
        connection.commit()
    finally:
        connection.close()
    payload = collector.summary(range_seconds=3600)
    assert payload["devices"][0]["ip"] == "unknown"
    assert payload["devices"][0]["name"] == "Трафик без адреса источника"
    assert payload["routes"][0]["breakdown"][0]["name"] == "Трафик без адреса источника"
    assert payload["resources"][0]["devices"] == ["Трафик без адреса источника"]
    assert payload["summary"]["mihomo_bytes"] == 60


class Clock:
    def __init__(self, value: float = 1_800_000_000.0):
        self.value = value

    def __call__(self) -> float:
        return self.value


def connection_snapshot(*, download: int, upload: int):
    return {
        "connections": [
            {
                "id": "connection-a",
                "metadata": {
                    "source_ip": "192.0.2.10",
                    "source_name": "Ноутбук",
                    "sniff_host": "github.com",
                },
                "download": download,
                "upload": upload,
                "chains": ["AUTO", "vpn-a"],
            }
        ]
    }


def client_snapshot(*, received: int, sent: int):
    return {
        "available": True,
        "items": [
            {
                "ip": "192.0.2.10",
                "name": "Ноутбук",
                "received_bytes": received,
                "sent_bytes": sent,
            }
        ],
    }


def test_clear_history_removes_saved_and_pending_rows_compacts_and_rebaselines(tmp_path):
    clock = Clock()
    state = {"download": 1000, "received": 5000}
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: connection_snapshot(download=state["download"], upload=0),
        clients_factory=lambda: client_snapshot(received=state["received"], sent=0),
        clock=clock,
    )
    collector._tick(clock())
    connection = collector._connect()
    try:
        connection.executemany(
            "INSERT INTO traffic_resource VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(_bucket(clock()), "192.0.2.10", "Ноутбук", f"{index}.example.test", "VPN", 100, 0)
             for index in range(5000)],
        )
        connection.commit()
    finally:
        connection.close()
    before_size = Path(collector.db_path).stat().st_size
    state.update(download=1300, received=5600)
    clock.value += 30
    collector._tick(clock())
    assert collector._pending_totals
    collector._storage_dropped_rows = 10

    assert collector.clear_history() is True
    cleared = collector.summary(range_seconds=3600)
    assert cleared["summary"]["total_bytes"] == 0
    assert cleared["devices"] == cleared["routes"] == cleared["resources"] == []
    assert not any(cleared["quality"]["storage"]["rows"].values())
    assert cleared["quality"]["storage"]["dropped_pending_rows"] == 0
    assert 0 < Path(collector.db_path).stat().st_size < before_size
    assert not collector._pending_routes and not collector._pending_resources and not collector._pending_totals

    state.update(download=1_000_000, received=2_000_000)
    clock.value += 30
    collector._tick(clock())  # Fresh baselines exclude counters from before the clear.
    assert collector.summary(range_seconds=3600)["summary"]["total_bytes"] == 0
    state.update(download=1_000_050, received=2_000_080)
    clock.value += 30
    collector._tick(clock())
    collector._flush_pending()
    summary = collector.summary(range_seconds=3600)["summary"]
    assert summary["mihomo_bytes"] == 50
    assert summary["total_bytes"] == 80


@pytest.mark.parametrize("failure_stage", ["delete", "vacuum"])
def test_clear_history_distinguishes_delete_and_compaction_failures(tmp_path, monkeypatch, failure_stage):
    collector, _ = _ticking_collector(tmp_path, lambda: {}, Clock())
    key = (_bucket(collector.clock()), "192.0.2.10", "Ноутбук")
    collector._pending_totals[key][5] = 50
    collector._flush_pending()
    collector._pending_totals[key][5] = 20
    connect = collector._connect

    class FailingConnection:
        def __init__(self):
            self.connection = connect()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.connection.__exit__(*args)

        def execute(self, sql):
            if (failure_stage == "delete" and "traffic_total" in sql) or sql == "VACUUM":
                raise sqlite3.OperationalError("fixture storage failure")
            return self.connection.execute(sql)

        def close(self):
            self.connection.close()

    with monkeypatch.context() as fault:
        fault.setattr(collector, "_connect", FailingConnection)
        if failure_stage == "delete":
            with pytest.raises(sqlite3.OperationalError):
                collector.clear_history()
        else:
            assert collector.clear_history() is False
    summary = collector.summary(range_seconds=3600)
    assert summary["summary"]["mihomo_bytes"] == (70 if failure_stage == "delete" else 0)


def test_clear_history_waits_for_an_inflight_sample(tmp_path):
    clock = Clock()
    collector, _ = _ticking_collector(tmp_path, lambda: connection_snapshot(download=100, upload=0), clock)
    collector._tick(clock())
    sample_started = threading.Event()
    release_sample = threading.Event()
    clear_finished = threading.Event()
    outcomes = []

    def slow_snapshot():
        sample_started.set()
        assert release_sample.wait(5)
        return connection_snapshot(download=200, upload=0)

    def clear():
        try:
            outcomes.append(collector.clear_history())
        finally:
            clear_finished.set()

    collector.connections_factory = slow_snapshot
    clock.value += 30
    collector.start()
    clearing = threading.Thread(target=clear)
    try:
        assert sample_started.wait(5)
        clearing.start()
        assert not clear_finished.wait(0.05)
    finally:
        collector._stop.set()
        release_sample.set()
        collector.stop()
        if clearing.ident is not None:
            clearing.join(timeout=5)
    assert clear_finished.is_set() and outcomes == [True]
    assert collector.summary(range_seconds=3600)["summary"]["total_bytes"] == 0


def test_retention_prunes_only_history_older_than_the_window(tmp_path):
    clock = Clock()
    collector, _ = _ticking_collector(tmp_path, lambda: {}, clock)
    cutoff = _bucket(clock() - DEFAULT_RETENTION_SECONDS)
    for bucket in (cutoff - BUCKET_SECONDS, cutoff, _bucket(clock())):
        collector._pending_routes[(bucket, "192.0.2.10", "Ноутбук", "VPN", "node")][0] = 10
        collector._pending_resources[(bucket, "192.0.2.10", "Ноутбук", "example.test", "VPN")][0] = 10
        collector._pending_totals[(bucket, "192.0.2.10", "Ноутбук")][5] = 10
    collector._flush_pending()
    collector._tick(clock())
    connection = collector._connect()
    try:
        for table in ("traffic_route", "traffic_resource", "traffic_total"):
            assert connection.execute(f"SELECT MIN(bucket), COUNT(*) FROM {table}").fetchone() == (cutoff, 2)
    finally:
        connection.close()


def test_month_range_includes_older_retained_buckets(tmp_path: Path):
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: {},
        clients_factory=lambda: {},
        clock=clock,
    )
    old_bucket = _bucket(clock() - 8 * 24 * 3600)
    collector._pending_totals[(old_bucket, "192.0.2.10", "Ноутбук")][0] = 100

    assert collector.retention_seconds == DEFAULT_RETENTION_SECONDS == 30 * 24 * 3600
    assert collector.summary(range_seconds=30 * 24 * 3600)["summary"]["total_bytes"] == 100
    assert collector.summary(range_seconds=7 * 24 * 3600)["summary"]["total_bytes"] == 0


def test_collector_attributes_deltas_to_device_route_and_resource(tmp_path: Path):
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: {},
        clients_factory=lambda: {},
        clock=clock,
    )

    collector.connections_factory = lambda: connection_snapshot(download=1000, upload=200)
    collector.clients_factory = lambda: client_snapshot(received=5000, sent=1000)
    collector._sample_connections(clock())
    collector._sample_clients(clock())

    clock.value += 30
    collector.connections_factory = lambda: connection_snapshot(download=1300, upload=300)
    collector.clients_factory = lambda: client_snapshot(received=5600, sent=1200)
    collector._sample_connections(clock())
    collector._sample_clients(clock())

    payload = collector.summary(range_seconds=3600)

    assert payload["summary"]["mihomo_bytes"] == 400
    assert payload["summary"]["outside_bytes"] == 400
    assert payload["devices"][0]["name"] == "Ноутбук"
    assert payload["devices"][0]["routes"][0] == {
        "route": "AUTO",
        "node": "vpn-a",
        "download": 300,
        "upload": 100,
    }
    assert payload["resources"][0]["resource"] == "github.com"
    assert payload["coverage"]["keenetic_client_counters"] is True
    assert payload["summary"]["download_bytes"] == 600
    assert payload["summary"]["upload_bytes"] == 200
    assert payload["quality"]["classification_percent"] == 50
    assert payload["quality"]["connections"]["state"] == "live"
    assert payload["quality"]["clients"]["state"] == "live"
    assert payload["quality"]["storage"]["database_size_bytes"] > 0


def test_collector_marks_mihomo_bytes_without_matching_client_identity(tmp_path: Path):
    scenario = MihomoTrafficScenario()
    scenario.add_device("192.0.2.10", "Ноутбук")
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=scenario.connections_snapshot,
        clients_factory=scenario.clients_snapshot,
        clock=scenario.clock,
    )
    collector._sample_connections(scenario.clock())
    collector._sample_clients(scenario.clock())
    connection_id = scenario.transfer(
        "192.0.2.10",
        download=100 * 1024 * 1024,
        route="AUTO",
        node="VPN-A",
        resource="mismatch.example",
    )
    scenario.connections[connection_id].device_ip = "unknown"
    scenario.clock.advance(30)
    collector._sample_connections(scenario.clock())
    collector._sample_clients(scenario.clock())

    payload = collector.summary(range_seconds=3600)

    assert payload["summary"]["mihomo_bytes"] == 100 * 1024 * 1024
    assert payload["summary"]["outside_bytes"] == 0
    assert payload["summary"]["total_bytes"] == 100 * 1024 * 1024
    assert payload["coverage"]["unmatched_mihomo_bytes"] == 100 * 1024 * 1024
    assert payload["coverage"]["matched_mihomo_bytes"] == 0
    assert payload["coverage"]["unmatched_device_count"] == 1


def test_collector_does_not_count_existing_connections_on_first_snapshot(tmp_path: Path):
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: connection_snapshot(download=50_000, upload=10_000),
        clients_factory=lambda: {"available": False, "items": []},
        clock=clock,
    )

    collector._sample_connections(clock())
    payload = collector.summary(range_seconds=3600)

    assert payload["summary"]["mihomo_bytes"] == 0
    assert payload["devices"] == []


def test_collector_store_is_bounded_to_requested_range(tmp_path: Path):
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: {},
        clients_factory=lambda: {},
        clock=clock,
    )
    old_bucket = int(clock()) - 7200
    current_bucket = int(clock()) - BUCKET_SECONDS
    with collector._connect() as connection:
        connection.execute(
            """
            INSERT INTO traffic_route
                (bucket, device_ip, device_name, route, node, download, upload)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                old_bucket - old_bucket % BUCKET_SECONDS,
                "192.0.2.1",
                "Старое",
                "OLD",
                "old",
                999,
                0,
            ),
        )
        connection.execute(
            """
            INSERT INTO traffic_route
                (bucket, device_ip, device_name, route, node, download, upload)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                current_bucket - current_bucket % BUCKET_SECONDS,
                "192.0.2.2",
                "Новое",
                "AUTO",
                "vpn",
                100,
                0,
            ),
        )

    payload = collector.summary(range_seconds=3600)

    assert payload["summary"]["mihomo_bytes"] == 100
    assert [item["name"] for item in payload["devices"]] == ["Новое"]


def test_collector_limits_persisted_resources_per_bucket(tmp_path: Path):
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: {},
        clients_factory=lambda: {},
        clock=clock,
    )
    bucket = int(clock()) - int(clock()) % BUCKET_SECONDS
    for index in range(MAX_RESOURCE_ROWS_PER_BUCKET + 10):
        collector._pending_resources[
            (bucket, "192.0.2.10", "Ноутбук", f"host-{index}.example", "AUTO")
        ] = [index + 1, 0]

    collector._flush_pending()

    with collector._connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM traffic_resource WHERE bucket = ?",
            (bucket,),
        ).fetchone()[0]
    assert count == MAX_RESOURCE_ROWS_PER_BUCKET


def test_summary_combines_live_and_saved_counters_without_double_counting(tmp_path):
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: {}, clients_factory=lambda: {}, clock=clock,
    )
    bucket = _bucket(clock())
    connection = collector._connect()
    try:
        connection.executemany("INSERT INTO traffic_route VALUES (?, ?, ?, ?, ?, ?, ?)", [
            (bucket, "a", "A", "VPN", "node", 200, 0),
            (bucket, "b", "B", "VPN", "node", 70, 0),
            (bucket, "d", "D", "VPN", "node", 30, 0),
        ])
        connection.executemany("INSERT INTO traffic_total VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            (bucket, "a", "A", 400, 0, 0, 0, 1, 200, 0),
            (bucket, "c", "C", 150, 0, 0, 0, 1, 0, 0),
        ])
        connection.commit()
    finally:
        connection.close()
    collector._pending_routes[(bucket, "a", "A", "VPN", "node")] = [40, 0]
    collector._pending_routes[(bucket, "c", "C", "VPN", "node")] = [50, 0]
    collector._pending_totals[(bucket, "a", "A")] = [80, 0, 0, 0, 1, 40, 0]
    collector._pending_totals[(bucket, "b", "B")] = [100, 0, 0, 0, 1, 0, 0]
    payload = collector.summary(range_seconds=3600)
    assert payload["summary"]["mihomo_bytes"] == 390
    assert payload["summary"]["total_bytes"] == 730
    assert payload["coverage"]["unmatched_mihomo_bytes"] == 30
    assert payload["coverage"]["client_device_count"] == 3
    assert payload["routes"][0]["bytes"] == 390


def test_summary_snapshot_survives_a_flush_between_capture_and_iteration(tmp_path):
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: {}, clients_factory=lambda: {}, clock=clock,
    )
    bucket = _bucket(clock())
    key = (bucket, "192.0.2.10", "Laptop")
    for download in (50, 100):
        collector._pending_routes[(*key, "VPN", "node")] = [download, 0]
        collector._pending_resources[(*key, "example.test", "VPN")] = [download, 0]
        collector._pending_totals[key] = [download, 0, 0, 0, 1, download, 0]
        if download == 50:
            collector._flush_pending()
    with collector._summary_rows(bucket) as (routes, resources, totals, count):
        collector._flush_pending()
        assert sum(row[5] for row in routes) == 150
        assert sum(row[5] for row in resources) == 150
        assert sum(row[8] for row in totals) == 150
        assert count == 1
    assert collector.summary(range_seconds=3600)["summary"]["mihomo_bytes"] == 150


def test_summary_selects_top_resources_including_live_data_and_counts_all_names(tmp_path):
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: {}, clients_factory=lambda: {}, clock=clock,
    )
    bucket = _bucket(clock())
    connection = collector._connect()
    try:
        connection.executemany("INSERT INTO traffic_resource VALUES (?, ?, ?, ?, ?, ?, ?)", (
            (bucket - (index // 32 + 1) * 300, "a", "A", f"site-{index}.test", "VPN", index + 1, 0)
            for index in range(1000)
        ))
        connection.commit()
    finally:
        connection.close()
    collector._pending_resources[(bucket, "a", "A", "live.test", "VPN")] = [2000, 0]
    payload = collector.summary(range_seconds=24 * 3600)
    assert payload["summary"]["resource_count"] == 1001
    assert len(payload["resources"]) == 64
    assert payload["resources"][0]["resource"] == "live.test"
    assert payload["resources"][-1]["resource"] == "site-937.test"


def test_resource_grouping_keeps_historical_names_before_live_rows_after_clock_reset(tmp_path):
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: {}, clients_factory=lambda: {}, clock=clock,
    )
    bucket = _bucket(clock())
    connection = collector._connect()
    try:
        connection.executemany("INSERT INTO traffic_resource VALUES (?, ?, ?, ?, ?, ?, ?)", [
            (bucket - 600, "a", "Old name", "example.test", "VPN", 100, 0),
            (bucket - 300, "a", "New name", "example.test", "VPN", 200, 0),
        ])
        connection.commit()
    finally:
        connection.close()
    collector._pending_resources[(bucket - 900, "a", "New name", "example.test", "VPN")] = [50, 0]
    resource = collector.summary(range_seconds=3600)["resources"][0]
    assert resource["bytes"] == 350
    assert resource["devices"] == ["New name", "Old name"]
    assert resource["breakdown"] == [
        {"ip": "a", "name": "Old name", "route": "VPN", "download": 350, "upload": 0},
    ]


def test_week_summary_memory_does_not_expand_with_every_database_row(tmp_path):
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: {}, clients_factory=lambda: {}, clock=clock,
    )
    start = _bucket(clock() - 7 * 86400)
    connection = collector._connect()
    try:
        connection.executemany("INSERT INTO traffic_route VALUES (?, ?, ?, ?, ?, ?, ?)", (
            (start + step * 300, f"192.0.2.{device}", f"Device {device}", "VPN", "node", 100, 0)
            for step in range(7 * 288) for device in range(16)
        ))
        connection.executemany("INSERT INTO traffic_total VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            (start + step * 300, f"192.0.2.{device}", f"Device {device}", 200, 0, 0, 0, 1, 100, 0)
            for step in range(7 * 288) for device in range(16)
        ))
        connection.commit()
    finally:
        connection.close()
    gc.collect()
    tracemalloc.start()
    try:
        payload = collector.summary(range_seconds=7 * 86400)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert payload["summary"]["mihomo_bytes"] == 7 * 288 * 16 * 100
    assert peak < 8 * 1024 * 1024


def test_short_mihomo_connection_is_not_misreported_as_observed(tmp_path: Path):
    scenario = MihomoTrafficScenario()
    scenario.add_device("192.0.2.10", "Ноутбук")
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=scenario.connections_snapshot,
        clients_factory=scenario.clients_snapshot,
        clock=scenario.clock,
    )
    collector._sample_connections(scenario.clock())
    collector._sample_clients(scenario.clock())
    scenario.transfer(
        "192.0.2.10",
        download=10 * 1024 * 1024,
        route="AUTO",
        node="VPN-A",
        resource="short.example",
    )
    connection_id = next(iter(scenario.connections))
    scenario.close_connection(connection_id)
    scenario.clock.advance(30)
    collector._sample_connections(scenario.clock())
    collector._sample_clients(scenario.clock())

    payload = collector.summary(range_seconds=3600)

    assert payload["summary"]["mihomo_bytes"] == 0
    assert payload["summary"]["outside_bytes"] == 10 * 1024 * 1024
    assert payload["quality"]["classification_percent"] == 0


def test_unavailable_client_counters_keep_mihomo_observation_for_later_recovery(tmp_path: Path):
    scenario = MihomoTrafficScenario()
    scenario.add_device("192.0.2.10", "Ноутбук")
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=scenario.connections_snapshot,
        clients_factory=scenario.clients_snapshot,
        clock=scenario.clock,
    )
    collector._sample_connections(scenario.clock())
    collector._sample_clients(scenario.clock())
    scenario.transfer(
        "192.0.2.10",
        download=20 * 1024 * 1024,
        route="AUTO",
        node="VPN-A",
        resource="recovery.example",
    )
    scenario.clock.advance(30)
    collector._sample_connections(scenario.clock())
    collector.clients_factory = lambda: {"available": False, "items": []}
    collector._sample_clients(scenario.clock())
    partial = collector.summary(range_seconds=3600)
    assert partial["quality"]["state"] == "partial"
    assert partial["quality"]["clients"]["state"] == "unavailable"
    collector.clients_factory = scenario.clients_snapshot
    collector._sample_clients(scenario.clock())

    payload = collector.summary(range_seconds=3600)

    assert payload["summary"]["mihomo_bytes"] == 20 * 1024 * 1024
    assert payload["summary"]["outside_bytes"] == 0


def test_counter_reset_route_switch_and_ipv6_remain_nonnegative(tmp_path: Path):
    scenario = MihomoTrafficScenario()
    scenario.add_device("2001:db8::10", "Телефон IPv6")
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=scenario.connections_snapshot,
        clients_factory=scenario.clients_snapshot,
        clock=scenario.clock,
    )
    collector._sample_connections(scenario.clock())
    collector._sample_clients(scenario.clock())
    first = scenario.transfer(
        "2001:db8::10",
        download=12 * 1024 * 1024,
        route="AUTO",
        node="VPN-A",
        resource="ipv6.example",
    )
    scenario.clock.advance(30)
    collector._sample_connections(scenario.clock())
    collector._sample_clients(scenario.clock())
    assert first

    scenario.reset_connection_counters(first)
    scenario.reset_client_counters("2001:db8::10")
    scenario.transfer(
        "2001:db8::10",
        download=8 * 1024 * 1024,
        route="WORK",
        node="VPN-B",
        resource="switch.example",
    )
    scenario.clock.advance(30)
    collector._sample_connections(scenario.clock())
    collector._sample_clients(scenario.clock())

    payload = collector.summary(range_seconds=3600)

    assert payload["summary"]["mihomo_bytes"] >= 20 * 1024 * 1024
    assert {item["route"] for item in payload["devices"][0]["routes"]} == {"AUTO", "WORK"}
    assert payload["devices"][0]["ip"] == "2001:db8::10"
    assert payload["summary"]["outside_bytes"] >= 0


def test_quality_reports_source_errors_and_truncated_snapshots(tmp_path: Path):
    connections = [
        {
            "id": f"connection-{index}",
            "metadata": {"source_ip": "192.0.2.10", "source_name": "Ноутбук"},
            "download": 0,
            "upload": 0,
            "chains": ["AUTO", "VPN-A"],
        }
        for index in range(1001)
    ]
    clock = Clock()
    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=lambda: {"connections": connections},
        clients_factory=lambda: {"available": False, "items": []},
        clock=clock,
    )
    collector._sample_connections(clock())
    collector._record_source_error("connections", RuntimeError("fixture outage"))

    payload = collector.summary(range_seconds=3600)

    assert payload["quality"]["state"] == "degraded"
    assert payload["quality"]["connections"]["errors"] == 1
    assert payload["quality"]["connections"]["truncated_samples"] == 1
    assert payload["quality"]["connections"]["last_error"] == "fixture outage"


def _ticking_collector(tmp_path: Path, connections_factory, clock: Clock):
    calls = {"clients": 0, "received": 1000}

    def clients():
        calls["clients"] += 1
        return client_snapshot(received=calls["received"], sent=0)

    collector = MihomoTrafficAnalyticsCollector(
        db_path=str(tmp_path / "traffic.sqlite3"),
        connections_factory=connections_factory,
        clients_factory=clients,
        clock=clock,
    )
    return collector, calls


def test_router_is_not_polled_and_nothing_is_written_while_mihomo_is_absent(tmp_path: Path):
    """A router that runs only Xray must not pay for Mihomo's traffic chart."""

    def no_mihomo():
        raise RuntimeError("mihomo_target_unavailable")

    clock = Clock()
    collector, calls = _ticking_collector(tmp_path, no_mihomo, clock)
    database = tmp_path / "traffic.sqlite3"
    written = database.stat().st_mtime_ns
    # Creating the store leaves SQLite side files behind; only new activity counts.
    side_files = {path.name: path.stat().st_mtime_ns for path in tmp_path.glob("traffic.sqlite3-*")}

    for _minute in range(130):
        collector._tick(clock())
        calls["received"] += 5000
        clock.value += 60

    assert calls["clients"] == 0
    assert not collector._pending_totals
    assert database.stat().st_mtime_ns == written
    assert side_files == {
        path.name: path.stat().st_mtime_ns for path in tmp_path.glob("traffic.sqlite3-*")
    }


def test_client_counters_restart_from_a_fresh_baseline_after_a_long_mihomo_outage(tmp_path: Path):
    """Traffic that passed while Mihomo was down must not land in one minute."""
    state = {"live": True}

    def connections():
        if not state["live"]:
            raise RuntimeError("mihomo_target_unavailable")
        return {"connections": []}

    clock = Clock()
    collector, calls = _ticking_collector(tmp_path, connections, clock)

    collector._tick(clock())  # baseline
    calls["received"] += 100
    clock.value += 30
    collector._tick(clock())
    assert sum(value[0] for value in collector._pending_totals.values()) == 100

    state["live"] = False
    for _step in range(20):
        clock.value += 30
        calls["received"] += 1_000_000
        collector._tick(clock())
    polled_during_outage = calls["clients"]

    state["live"] = True
    clock.value += 30
    collector._tick(clock())  # fresh baseline, the outage is not counted
    calls["received"] += 200
    clock.value += 30
    collector._tick(clock())

    assert polled_during_outage == 2
    assert sum(value[0] for value in collector._pending_totals.values()) + _stored_download(collector) == 300


def test_short_mihomo_hiccup_keeps_the_client_baseline(tmp_path: Path):
    state = {"live": True}

    def connections():
        if not state["live"]:
            raise RuntimeError("timeout")
        return {"connections": []}

    clock = Clock()
    collector, calls = _ticking_collector(tmp_path, connections, clock)
    collector._tick(clock())  # baseline

    state["live"] = False
    clock.value += 30
    calls["received"] += 700
    collector._tick(clock())
    state["live"] = True
    clock.value += 10
    collector._tick(clock())

    assert sum(value[0] for value in collector._pending_totals.values()) + _stored_download(collector) == 700


def _stored_download(collector: MihomoTrafficAnalyticsCollector) -> int:
    with collector._connect() as connection:
        row = connection.execute("SELECT COALESCE(SUM(download), 0) FROM traffic_total").fetchone()
    return int(row[0])
