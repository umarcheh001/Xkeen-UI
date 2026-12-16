"""Подписки, сохранённые без «Сразу», скачиваются одной пачкой по кнопке."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_xray_subscriptions_pause import Bench


@pytest.fixture
def bench(tmp_path: Path, monkeypatch) -> Bench:
    return Bench(tmp_path, monkeypatch)


def _save_only(bench: Bench, sub_id: str) -> None:
    bench.subs.upsert_subscription(
        str(bench.state), {"id": sub_id, "tag": sub_id, "url": f"https://example.com/{sub_id}"}
    )


def _refresh_due(bench: Bench, restarts: list, **extra):
    return bench.subs.refresh_due_subscriptions(
        str(bench.state),
        xray_configs_dir=str(bench.xray),
        snapshot=lambda _path: None,
        restart_xkeen=lambda **kwargs: restarts.append(kwargs.get("source")) or True,
        **extra,
    )


def test_button_downloads_saved_but_never_downloaded_subscriptions_in_one_batch(bench: Bench):
    _save_only(bench, "alpha")
    _save_only(bench, "beta")
    restarts: list = []

    results = _refresh_due(bench, restarts, include_new=True)

    assert sorted(item["id"] for item in results) == ["alpha", "beta"]
    assert all(item["ok"] for item in results)
    assert restarts == ["xray-subscriptions-batch"]
    assert (bench.xray / "04_outbounds.alpha.json").exists()
    assert (bench.xray / "04_outbounds.beta.json").exists()


def test_scheduler_still_leaves_them_until_their_term(bench: Bench):
    _save_only(bench, "alpha")
    restarts: list = []

    results = _refresh_due(bench, restarts)

    assert results == []
    assert bench.fetched == []
    assert restarts == []


def test_batch_button_offers_optional_mapping_before_first_download(bench: Bench):
    routing = bench.xray / "05_routing.json"
    routing.write_text(json.dumps({"routing": {"rules": [{
        "ruleTag": "ai", "domain": ["full:ai.example"], "outboundTag": "vless-reality",
    }]}}), encoding="utf-8", newline="\n")
    bench.subs.upsert_subscription(str(bench.state), {
        "id": "alpha", "tag": "alpha", "url": "https://example.com/alpha",
        "routing_mode": "subscription-only",
    })
    restarts: list = []
    before = bench.config_files()
    results = _refresh_due(bench, restarts, include_new=True, offer_route_mappings=True)
    assert len(results) == 1
    assert results[0]["code"] == "route_mapping_choice_required"
    assert results[0]["route_mappings"][0]["required"] is False
    assert bench.config_files() == before
    assert restarts == []


def test_button_does_not_redownload_what_is_already_there_and_not_due(bench: Bench):
    bench.add("alpha")
    _save_only(bench, "beta")
    bench.fetched.clear()
    restarts: list = []

    results = _refresh_due(bench, restarts, include_new=True)

    assert [item["id"] for item in results] == ["beta"]
    assert bench.fetched == ["https://example.com/beta"]


def test_first_refresh_builds_pool_from_empty_config_and_skips_unencrypted_public_ip(bench, monkeypatch):
    base = bench.xray / "04_outbounds.json"
    routing = bench.xray / "05_routing.json"
    base.write_text("{}", encoding="utf-8")
    routing.write_text("{}", encoding="utf-8")
    url = "https://example.com/alpha"
    body = (
        "vless://example@192.0.2.42:443?security=none#Provider%20notice\n"
        "vless://example@198.51.100.20:443?security=tls#Working%20TLS\n"
        "vless://example@192.168.1.2:443?security=none#LAN"
    )
    monkeypatch.setattr(bench.subs, "fetch_subscription_body_for_xray", lambda _url: (body, {}, {}))

    def check(configs_dir):
        assert Path(configs_dir) == bench.xray
        generated = json.loads((bench.xray / "04_outbounds.alpha.json").read_text(encoding="utf-8"))
        assert len(generated["outbounds"]) == 2
        return {"ok": True}

    monkeypatch.setattr(bench.subs, "_check_live_config", check)
    _save_only(bench, "alpha")
    preview = bench.subs.preview_subscription({"url": url, "tag": "alpha"})
    assert preview["count"] == 2
    assert len(preview["errors"]) == 1
    assert any("Пропущено несовместимых записей VLESS: 1" in warning for warning in preview["warnings"])
    update = bench.subs.refresh_subscription(
        str(bench.state), "alpha", xray_configs_dir=str(bench.xray), restart=False,
    )
    assert update["ok"] is True
    assert update["tags"] == [node["tag"] for node in preview["nodes"] if node.get("tag")]
    assert [node["tag"] for node in json.loads(base.read_text(encoding="utf-8"))["outbounds"]] == ["direct", "block"]
    assert json.loads(routing.read_text(encoding="utf-8"))["routing"]["balancers"][0]["tag"] == "proxy"


def test_template_pool_keeps_selective_routing_through_refresh_and_pause(bench):
    path = bench.xray / "05_routing.json"
    path.write_text("{}", encoding="utf-8")
    bench.add("alpha", routing_mode="subscription-only")
    template_rules = [
        {"type": "field", "ruleTag": "xk-template-pool-proxy-video", "domain": ["domain:example.net"], "balancerTag": "proxy"},
        {"type": "field", "ruleTag": "direct-fallback", "network": "tcp,udp", "outboundTag": "direct"},
    ]

    def routing():
        return json.loads(path.read_text(encoding="utf-8"))["routing"]

    setup = routing()
    setup["rules"] = template_rules
    path.write_text(json.dumps({"routing": setup}), encoding="utf-8")

    update = bench.subs.refresh_subscription(
        str(bench.state), "alpha", xray_configs_dir=str(bench.xray), restart=False,
    )
    assert update["ok"], update
    assert routing()["rules"] == template_rules
    assert routing()["balancers"][0]["selector"] == setup["balancers"][0]["selector"]

    bench.pause()
    assert routing()["rules"] == template_rules
    assert routing()["balancers"][0]["selector"] == ["direct"]
    bench.resume()
    assert routing()["rules"] == template_rules
    assert routing()["balancers"] == setup["balancers"]
