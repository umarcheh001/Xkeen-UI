from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from core.memory import MIB, cache_budget_bytes
from services.cache_size import cache_value_size
from services.geodat import cache as geodat
from services import mihomo_rule_provider_inspector as inspector


@pytest.mark.parametrize("ram_mib, budget_mib", [(128, 5.125), (256, 5.125), (512, 10.25), (1024, 41), (0, 10.25)])
def test_combined_cache_budget_fits_small_routers(ram_mib, budget_mib):
    budgets = [cache_budget_bytes(size * MIB, total_bytes=ram_mib * MIB) for size in (16, 8, 8, 8, 1)]
    assert sum(budgets) == budget_mib * MIB


def test_provider_pruning_keeps_recently_used_rules_and_releases_trace_results(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(inspector, "time", SimpleNamespace(monotonic=lambda: now[0]))
    inspector.clear_rule_provider_inspector_cache()
    rules = inspector._CachedRules(("example.org",), 1, False, 11, None)
    try:
        inspector._cache_put(("rules",), rules)
        inspector._trace_match_cache_put(("trace",), ("match", "reason"))
        now[0] = 100
        assert inspector._cache_get(("rules",)) is rules
        now[0] = 121
        assert inspector.prune_rule_provider_inspector_cache() == 1
        assert inspector._trace_match_cache_bytes == 0
        assert inspector._cache_bytes > 0
        now[0] = 221
        assert inspector.prune_rule_provider_inspector_cache() == 1
        assert inspector._cache_bytes == 0
    finally:
        inspector.clear_rule_provider_inspector_cache()


def test_geodat_prunes_expired_and_idle_data_without_another_request(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(geodat, "time", SimpleNamespace(time=lambda: now[0]))
    geodat.clear_geodat_cache()
    try:
        geodat._geodat_cache_set(("expired",), {"ok": True}, 1)
        geodat._geodat_cache_set(("idle",), {"ok": True}, 600)
        geodat._geodat_cache_set(("hot",), {"ok": True}, 600)
        now[0] = 200
        assert geodat._geodat_cache_get(("hot",), 600) == {"ok": True}
        now[0] = 221
        assert geodat.prune_geodat_cache() == 2
        assert list(geodat._GEODAT_CACHE) == [("hot",)]
        now[0] = 321
        assert geodat.prune_geodat_cache() == 1
        assert geodat._GEODAT_CACHE_BYTES == 0
    finally:
        geodat.clear_geodat_cache()


def test_size_estimator_counts_nested_data_and_rejects_unknown_objects():
    value = {"items": ["a" * 100, "b" * 100]}
    assert cache_value_size(value, 10_000) > sys.getsizeof(value)
    assert cache_value_size(value, 1) > 1
    assert cache_value_size(object(), 10_000) > 10_000


def test_geodat_budget_evicts_least_recently_used_entry(monkeypatch):
    geodat.clear_geodat_cache()
    payload = {"items": ["x" * 100]}
    sizes = [cache_value_size(((key,), payload), 10_000) for key in "abc"]
    limit = sum(sorted(sizes, reverse=True)[:2])
    monkeypatch.setattr(geodat, "MAX_GEODAT_CACHE_BYTES", limit)
    try:
        geodat._geodat_cache_set(("a",), payload, 60)
        geodat._geodat_cache_set(("b",), payload, 60)
        assert geodat._geodat_cache_get(("a",), 60) is payload
        geodat._geodat_cache_set(("c",), payload, 60)
        assert geodat._geodat_cache_get(("b",), 60) is None
        assert geodat._geodat_cache_get(("a",), 60) is payload
        assert geodat._GEODAT_CACHE_BYTES <= limit
    finally:
        geodat.clear_geodat_cache()


def test_geodat_expiry_uses_each_entrys_own_ttl(monkeypatch):
    geodat.clear_geodat_cache()
    now = [100.0]
    monkeypatch.setattr(geodat.time, "time", lambda: now[0])
    try:
        geodat._geodat_cache_set(("long",), {"ok": True}, 60)
        geodat._geodat_cache_set(("short",), {"ok": True}, 1)
        now[0] += 2
        geodat._geodat_cache_set(("new",), {"ok": True}, 1)
        assert geodat._geodat_cache_get(("long",), 60) == {"ok": True}
        assert geodat._geodat_cache_get(("short",), 60) is None
        assert len(geodat._GEODAT_CACHE) == 2
    finally:
        geodat.clear_geodat_cache()


def test_geodat_oversize_payload_is_returned_but_not_cached(monkeypatch):
    geodat.clear_geodat_cache()
    monkeypatch.setattr(geodat, "MAX_GEODAT_CACHE_BYTES", 1)
    payload = {"items": ["large"]}
    geodat._geodat_cache_set(("large",), payload, 60)
    assert geodat._geodat_cache_get(("large",), 60) is None
    assert geodat._GEODAT_CACHE_BYTES == 0


def test_rule_provider_budget_preserves_recent_entry(monkeypatch):
    inspector.clear_rule_provider_inspector_cache()
    rules = inspector._CachedRules(("rule" * 50,), 1, False, 200, None)
    per_entry = sys.getsizeof(rules) + cache_value_size((("a",), rules.rules), 10_000)
    monkeypatch.setattr(inspector, "MAX_CACHE_BYTES", per_entry * 2)
    try:
        inspector._cache_put(("a",), rules)
        inspector._cache_put(("b",), rules)
        assert inspector._cache_get(("a",)) is rules
        inspector._cache_put(("c",), rules)
        assert inspector._cache_get(("b",)) is None
        assert inspector._cache_get(("a",)) is rules
        assert inspector._cache_bytes <= inspector.MAX_CACHE_BYTES
        monkeypatch.setattr(inspector, "MAX_CACHE_BYTES", 1)
        inspector._cache_put(("large",), rules)
        assert inspector._cache_get(("large",)) is None
    finally:
        inspector.clear_rule_provider_inspector_cache()


def test_trace_cache_also_has_byte_budget(monkeypatch):
    inspector.clear_rule_provider_inspector_cache()
    monkeypatch.setattr(inspector, "MAX_TRACE_MATCH_CACHE_BYTES", 1)
    inspector._trace_match_cache_put(("domain",), ("match", "reason"))
    assert inspector._trace_match_cache_get(("domain",)) is None
    assert inspector._trace_match_cache_bytes == 0
