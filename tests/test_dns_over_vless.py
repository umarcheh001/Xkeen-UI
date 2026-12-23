from __future__ import annotations

import json
import re
import time
from pathlib import Path

from scripts.panel_template_source import compose_panel_template
from typing import Any, Dict

import pytest
from flask import Flask

from services.cores import CoreRuntime
from services import dns_over_vless as dns


@pytest.fixture(autouse=True)
def _isolate_jsonc_sidecars(monkeypatch):
    monkeypatch.setattr(dns, "jsonc_path_for", lambda path: str(path) + "c")


def _write(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _base_config(tmp_path: Path) -> tuple[Path, Path, Path]:
    configs = tmp_path / "configs"
    state = tmp_path / "state"
    configs.mkdir()
    state.mkdir()
    _write(
        configs / "03_inbounds.json",
        {"inbounds": [{"tag": "tproxy", "port": 61219, "protocol": "dokodemo-door"}]},
    )
    _write(
        configs / "04_outbounds.json",
        {
            "outbounds": [
                {"tag": "direct", "protocol": "freedom"},
                {"tag": "proxy-a", "protocol": "vless"},
                {"tag": "proxy-b", "protocol": "vless"},
            ]
        },
    )
    routing = configs / "05_routing.json"
    _write(
        routing,
        {
            "routing": {
                "rules": [{"type": "field", "outboundTag": "direct", "network": "tcp,udp"}],
                "balancers": [
                    {
                        "tag": "proxy",
                        "selector": ["proxy-a", "proxy-b"],
                        "strategy": {"type": "leastPing"},
                        "fallbackTag": "direct",
                    }
                ],
            }
        },
    )
    return configs, routing, state


def test_enable_plan_is_additive_and_dns_balancer_is_fail_closed(tmp_path: Path):
    configs, routing_path, _state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)
    target = dns._select_target(runtime, "proxy")
    planned = dns._build_enabled_routing(routing, target)

    assert target["kind"] == "balancer"
    assert target["tag"] == dns.BALANCER_TAG
    # Fail-closed: the spare route is one of the balancer's own proxies, never direct.
    assert target["managed_balancer"]["fallbackTag"] == "proxy-a"
    assert planned["routing"]["rules"][0] == {
        "type": "field",
        "inboundTag": [dns.DNS_IN_TAG],
        "ruleTag": dns.PROXY_RULE_TAG,
        "balancerTag": dns.BALANCER_TAG,
    }
    assert planned["routing"]["rules"][1]["port"] == "53"
    assert planned["routing"]["rules"][2] == routing["routing"]["rules"][0]
    assert planned["routing"]["balancers"][0] == routing["routing"]["balancers"][0]


def test_disable_removes_only_managed_objects(tmp_path: Path):
    configs, routing_path, _state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "proxy")
    enabled = dns._build_enabled_routing(routing, target)
    restored = dns._build_disabled_routing(enabled)

    assert restored == routing


def test_conflict_detection_refuses_existing_dns_configuration(tmp_path: Path):
    configs, routing_path, _state = _base_config(tmp_path)
    _write(configs / "02_dns.json", {"dns": {"servers": ["1.1.1.1"]}})
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    routing["routing"]["rules"].insert(0, {"port": 53, "outboundTag": "direct"})
    runtime = dns._collect_runtime(str(configs), routing)

    conflicts = dns._conflicts(runtime, routing)

    assert any("DNS-блок" in item for item in conflicts)
    assert any("port 53" in item for item in conflicts)


def test_runtime_routing_json_wins_over_stale_jsonc_sidecar(tmp_path: Path):
    configs, routing_path, _state = _base_config(tmp_path)
    stale = {
        "routing": {
            "balancers": [{"tag": "proxy", "selector": ["missing-prefix"]}],
            "rules": [],
        }
    }
    _write(Path(str(routing_path) + "c"), stale)

    routing, _raw = dns._read_routing_with_raw(str(routing_path))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "proxy")

    assert target["source"] == "proxy"


def test_status_requires_xray_and_exposes_safety_guards(tmp_path: Path, monkeypatch):
    configs, routing, state = _base_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("mihomo",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    result = dns.get_status(configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state))

    assert result["enabled"] is False
    assert result["can_enable"] is False
    assert any("активное ядро" in item for item in result["blockers"])
    assert result["safety"] == {
        "preflight": True,
        "backup": True,
        "rollback": True,
        "dns_probe": True,
        "fail_closed": True,
    }


def test_status_distinguishes_installed_but_stopped_xray_from_another_core(
    tmp_path: Path, monkeypatch
):
    configs, routing, state = _base_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime())
    monkeypatch.setattr(dns, "detect_available_cores", lambda: ["xray"])
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state)
    )

    assert result["active_core"] == "unknown"
    assert result["available_cores"] == ["xray"]
    assert result["can_enable"] is False
    assert any(
        "Xray установлен, но его работающий процесс не обнаружен" in item
        for item in result["blockers"]
    )
    assert not any("переключите активное ядро" in item for item in result["blockers"])


def test_apply_rolls_back_files_and_router_setting_after_probe_failure(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _base_config(tmp_path)
    before = routing_path.read_bytes()
    calls: list[object] = []
    override = {"value": False}

    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (override["value"], "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_args, **_kwargs: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_args, **_kwargs: {"ok": False, "error": "timeout"})
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))

    def set_override(enabled: bool) -> None:
        calls.append(enabled)
        override["value"] = enabled

    monkeypatch.setattr(dns, "_set_dns_override", set_override)

    try:
        dns.apply_action(
            "enable",
            configs_dir=str(configs),
            routing_file=str(routing_path),
            ui_state_dir=str(state),
            restart_xkeen=lambda **kwargs: calls.append(kwargs.get("source")) or True,
            target_tag="proxy",
        )
        raise AssertionError("expected probe failure")
    except dns.DnsOverVlessError as exc:
        assert exc.code == "dns_probe_failed"
        assert exc.rollback == {
            "attempted": True,
            "configuration_restored": True,
            "router_restored": True,
            "restart_requested": True,
            "restart_ok": True,
            "active_core": "xray",
            "restored": True,
            "error": "",
        }

    assert routing_path.read_bytes() == before
    assert not (configs / dns.MANAGED_FRAGMENT).exists()
    assert override["value"] is False
    assert calls == [True, "dns-over-vless", False, "dns-over-vless-rollback"]


def test_disable_restores_firmware_dns_only_after_xray_restart(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _base_config(tmp_path)
    target = dns._select_target(
        dns._collect_runtime(str(configs), json.loads(routing_path.read_text(encoding="utf-8"))),
        "proxy",
    )
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, dns._build_enabled_routing(json.loads(routing_path.read_text(encoding="utf-8")), target))
    _write(state / dns.STATE_FILENAME, {"enabled": True, "original_dns_override": False})
    calls: list[object] = []

    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_args, **_kwargs: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **kwargs: calls.append(("port", kwargs["should_be_free"])) or True)
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: calls.append(("override", enabled)))
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))

    result = dns.apply_action(
        "disable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **kwargs: calls.append(("restart", kwargs.get("source"))) or True,
    )

    assert result["ok"] is True
    assert calls == [
        ("restart", "dns-over-vless"),
        ("override", False),
        ("port", False),
    ]


def test_partial_managed_config_can_be_disabled_from_status(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _base_config(tmp_path)
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state))

    assert result["enabled"] is False
    assert result["partial"] is True
    assert result["can_enable"] is False
    assert result["can_disable"] is True


def test_tampered_managed_rule_is_not_automatically_removed(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    routing["routing"]["rules"].insert(
        0,
        {"type": "field", "ruleTag": dns.PROXY_RULE_TAG, "outboundTag": "direct"},
    )
    _write(routing_path, routing)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    result = dns.get_status(configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state))

    assert result["tampered"] is True
    assert result["can_disable"] is False
    assert any("изменены вручную" in item for item in result["blockers"])


def test_managed_rules_rewritten_without_rule_type_are_still_recognized(tmp_path: Path, monkeypatch):
    """Xray has a single rule type, so configs tidied for newer cores drop the key.

    Such a rewrite left the panel's own rules looking hand-edited, and a
    working setup turned into one that could be neither enabled nor disabled.
    """
    configs, routing_path, state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = {
        "kind": "balancer",
        "tag": dns.BALANCER_TAG,
        "source": "proxy",
        "label": "балансировщик proxy",
        "managed_balancer": {
            "tag": dns.BALANCER_TAG,
            "selector": ["proxy-a", "proxy-b"],
            "strategy": {"type": "leastPing"},
        },
    }
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    enabled = dns._build_enabled_routing(routing, target)
    owned = [rule for rule in enabled["routing"]["rules"] if dns._owned_rule(rule)]
    assert owned and all(rule.get("type") == "field" for rule in owned)
    for rule in enabled["routing"]["rules"]:
        rule.pop("type", None)
    _write(routing_path, enabled)
    _write(
        state / dns.STATE_FILENAME,
        {"version": 1, "enabled": True, "original_dns_override": False, "target": {
            "kind": "balancer", "tag": dns.BALANCER_TAG, "source": "proxy", "label": "балансировщик proxy",
        }},
    )
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["tampered"] is False
    assert result["partial"] is False
    assert result["enabled"] is True
    assert result["can_disable"] is True


def test_http_contract_returns_guarded_status(tmp_path: Path, monkeypatch):
    from routes.routing import dns_over_vless as dns_routes

    configs, routing, state = _base_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns_routes, "get_status", dns.get_status)
    app = Flask(__name__)
    dns_routes.register_dns_over_vless_routes(
        app,
        xray_configs_dir=str(configs),
        routing_file=str(routing),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_kwargs: True,
    )

    result = app.test_client().get("/api/routing/dns-over-vless")

    assert result.status_code == 200
    payload = result.get_json()
    assert payload["ok"] is True
    assert payload["can_enable"] is True
    assert payload["target"]["source"] == "proxy"


def test_frontend_has_dns_button_modal_and_guard_copy():
    root = Path(__file__).resolve().parents[1]
    template = compose_panel_template(root)
    script = (root / "xkeen-ui/static/js/features/routing_cards/rules/dns_over_vless.js").read_text(encoding="utf-8")

    assert 'id="routing-dns-over-vless-btn"' in template
    assert '<span class="xk-action-label">DNS</span>' in template
    assert 'id="routing-dns-over-vless-modal"' in template
    assert "Xray preflight" in template
    assert "Полный снимок" in template
    assert "Автооткат" in template
    assert "'/api/routing/dns-over-vless'" in script
    assert "Включить безопасно" in script
    assert 'id="routing-dns-over-vless-target"' in template
    assert "Маршрут для DNS-запросов" in template
    assert "renderRoute" in script
    assert 'id="routing-dns-over-vless-route-fallback"' in template
    # The bypass group needs both halves in the markup, plus the button that
    # copies the domains from the routing rules instead of retyping them.
    assert 'id="routing-dns-over-vless-direct"' in template
    assert 'id="routing-dns-over-vless-direct-zones"' in template
    assert 'id="routing-dns-over-vless-direct-from-rules"' in template
    assert "direct_rule_domains" in script
    # The card prints the server's sentence as is: no wrapper written in
    # config language ("Резервирование не переносится: ...") around it.
    assert "plan.reason" in script
    assert "Резервирование сохранено" not in script
    # Про сторожа оба окна говорят одними словами, поэтому тексты — общий модуль.
    guard_copy = (root / "xkeen-ui/static/js/features/dns_guard_text.js").read_text(encoding="utf-8")
    mihomo = (root / "xkeen-ui/static/js/features/mihomo_dns.js").read_text(encoding="utf-8")
    assert "dns_guard_text.js" in script
    assert "dns_guard_text.js" in mihomo
    # Окно Xray судит о стороже по guard_watching: после ручной правки защита
    # уже не «включена», а сторож всё ещё следит.
    assert "guardNotice(data, enabled || data.guard_watching === true)" in script
    assert "guardNotice(data, enabled)" in mihomo
    assert "Сторож вернул DNS роутеру" in guard_copy
    assert "Сторож следит: проверяет разрешение имён каждые" in guard_copy
    # Ни одна фраза сторожа не называет ядро: механизм у обеих защит один.
    # Комментарии объясняют, откуда взялся модуль, поэтому проверяется код без них.
    guard_code = re.sub(r"/\*.*?\*/", "", guard_copy, flags=re.S)
    guard_code = re.sub(r"//.*", "", guard_code)
    assert "Xray" not in guard_code and "Mihomo" not in guard_code
    # Карточка объясняет состояние словами, а не только цветной меткой.
    assert "describeState" in script
    # API uses ``unknown`` when pidof sees no process.  It is an unavailable
    # runtime, not the name of another core: the card must not tell the user to
    # install/switch to the Xray binary that is already present.
    assert "function coreUnavailable(core)" in script
    assert "function xrayInstalled(data)" in script
    assert "const otherCore = !unavailable && core !== 'xray'" in script
    assert "badge: installed ? 'Xray не запущен' : 'Нужно ядро Xray'" in script
    assert "xrayInstalled(data) ? 'Xray не запущен' : 'Нужно ядро Xray'" in script
    # A rollback is a known transition, not a generic stopped-core state. The
    # card follows it live and only asks for logs after the grace period.
    assert "function followRollback(rollback, reason)" in script
    assert "ROLLBACK_POLL_INTERVAL_MS = 1000" in script
    assert "ROLLBACK_POLL_TIMEOUT_MS = 15000" in script
    assert "Откат выполнен — проверяем запуск Xray" in script
    assert "Конфигурация восстановлена, но Xray не запустился" in script
    assert "Настройка применяется при работающем ядре Xray." in template
    rollback_block = script[script.index("async function followRollback("):script.index("async function open()")]
    assert "await getStatus()" in rollback_block
    assert "coreOf(current) === 'xray'" in rollback_block
    # This flow is exclusively about the Xray restart the panel just launched.
    assert "Mihomo" not in rollback_block
    assert "конфигурация совместима, можно включать" in script
    assert "служебная конфигурация и настройка роутера согласованы" in script
    assert "осталась неполная настройка от прерванной операции" in script
    assert "GUARD_RELEASED_BADGE" in script
    assert 'id="routing-dns-over-vless-multi"' in template
    assert "Балансировать между несколькими прокси" in template
    assert 'id="routing-dns-over-vless-upstreams"' in template
    assert 'id="routing-dns-over-vless-local"' in template
    assert "local_resolver" in script
    assert 'id="routing-dns-over-vless-zones"' in template
    assert "Зоны, которые остаются в локальной сети" in template
    assert 'id="routing-dns-over-vless-zone-presets"' in template
    assert "togglePreset" in script


def _scenario_config(tmp_path: Path):
    """The panel's own mobile-whitelist scenario: three balancers, no ``proxy`` tag."""
    configs = tmp_path / "configs-scenario"
    state = tmp_path / "state-scenario"
    configs.mkdir()
    state.mkdir()
    _write(
        configs / "04_outbounds.json",
        {
            "outbounds": [
                {"tag": "direct", "protocol": "freedom"},
                {
                    "tag": "loopback_to_reserv",
                    "protocol": "loopback",
                    "settings": {"inboundTag": "loopback_to_reserv"},
                },
                {
                    "tag": "loopback_to_white",
                    "protocol": "loopback",
                    "settings": {"inboundTag": "loopback_to_white"},
                },
                {"tag": "my_proxy_1", "protocol": "vless"},
                {"tag": "my_proxy_2", "protocol": "vless"},
                {"tag": "reserve_proxy_1", "protocol": "vless"},
                {"tag": "white_list_1", "protocol": "vless"},
            ]
        },
    )
    routing = configs / "05_routing.json"
    _write(
        routing,
        {
            "routing": {
                "rules": [
                    {
                        "type": "field",
                        "inboundTag": ["loopback_to_reserv"],
                        "balancerTag": "balancer_reserv",
                    },
                    {
                        "type": "field",
                        "inboundTag": ["loopback_to_white"],
                        "balancerTag": "balancer_white_list",
                    },
                    {"type": "field", "outboundTag": "direct", "network": "tcp,udp"},
                ],
                "balancers": [
                    {
                        "tag": "balancer_main",
                        "selector": ["my_proxy"],
                        "strategy": {"type": "leastPing"},
                        "fallbackTag": "loopback_to_reserv",
                    },
                    {
                        "tag": "balancer_reserv",
                        "selector": ["reserve_proxy"],
                        "strategy": {"type": "leastPing"},
                        "fallbackTag": "loopback_to_white",
                    },
                    {
                        "tag": "balancer_white_list",
                        "selector": ["white_list"],
                        "strategy": {"type": "leastPing"},
                    },
                ],
            }
        },
    )
    return configs, routing, state


def test_several_balancers_refuse_to_pick_by_file_order(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    try:
        dns._select_target(runtime)
        raise AssertionError("expected an explicit choice to be required")
    except dns.DnsOverVlessError as exc:
        assert exc.code == "target_choice_required"
        tags = [item["tag"] for item in exc.details["candidates"]]
        assert tags[:3] == ["balancer_main", "balancer_reserv", "balancer_white_list"]
        # Loopback and freedom outbounds are never offered as a DNS route.
        assert "direct" not in tags and "loopback_to_reserv" not in tags


def test_chosen_balancer_is_cloned_verbatim(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    target = dns._select_target(runtime, "balancer_reserv", routing)

    assert target["source"] == "balancer_reserv"
    assert target["managed_balancer"]["selector"] == ["reserve_proxy"]
    assert target["managed_balancer"]["strategy"] == {"type": "leastPing"}
    # The chain reserve -> loopback -> white list never leaves the proxies, so
    # the user's redundancy is preserved instead of being dropped.
    assert target["managed_balancer"]["fallbackTag"] == "loopback_to_white"
    assert target["fallback"]["kept"] is True
    assert target["fallback"]["verdict"] == "safe"


def test_dead_selector_is_unusable_and_never_swapped_for_an_outbound(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    routing["routing"]["balancers"][0]["selector"] = ["gone_prefix"]
    runtime = dns._collect_runtime(str(configs), routing)

    candidates = dns.list_candidates(runtime)
    broken = next(item for item in candidates if item["tag"] == "balancer_main")
    assert broken["usable"] is False
    assert broken["reason"]

    try:
        dns._select_target(runtime, "balancer_main")
        raise AssertionError("expected the dead balancer to be refused")
    except dns.DnsOverVlessError as exc:
        assert exc.code == "target_unavailable"


def test_status_lists_candidates_and_marks_choice_required(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    result = dns.get_status(configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state))

    assert result["choice_required"] is True
    assert result["selected_target"] == ""
    assert result["default_target"] == "balancer_main"
    assert [item["tag"] for item in result["candidates"]][:3] == [
        "balancer_main",
        "balancer_reserv",
        "balancer_white_list",
    ]
    # A pending choice must not read as a reason the feature cannot be enabled.
    assert result["can_enable"] is True


def test_choice_saved_in_state_is_reused_when_request_omits_it(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    _write(state / dns.STATE_FILENAME, {"target": {"source": "balancer_white_list"}})

    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))

    result = dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_kwargs: True,
    )

    assert result["target"]["source"] == "balancer_white_list"
    saved = json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved["target"]["source"] == "balancer_white_list"
    written = json.loads(routing_path.read_text(encoding="utf-8"))
    managed = next(
        item for item in written["routing"]["balancers"] if item["tag"] == dns.BALANCER_TAG
    )
    assert managed["selector"] == ["white_list"]


def test_status_reports_a_clone_that_drifted_from_its_source(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main", routing)
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(state / dns.STATE_FILENAME, {"enabled": True, "target": {"source": "balancer_main"}})
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    unchanged = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )
    assert unchanged["enabled"] is True
    assert unchanged["route_drift"] is None

    # The user later widens the source balancer; the clone keeps the old snapshot.
    drifted = json.loads(routing_path.read_text(encoding="utf-8"))
    source = next(
        item for item in drifted["routing"]["balancers"] if item["tag"] == "balancer_main"
    )
    source["selector"] = ["my_proxy", "reserve_proxy"]
    _write(routing_path, drifted)

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["route_drift"] == {
        "source": "balancer_main",
        "managed": ["my_proxy"],
        "current": ["my_proxy", "reserve_proxy"],
        "managed_fallback": "loopback_to_reserv",
        "current_fallback": "loopback_to_reserv",
    }


def _enabled_on_balancer_main(tmp_path: Path):
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main", routing)
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(state / dns.STATE_FILENAME, {"enabled": True, "target": {"source": "balancer_main"}})
    return configs, routing_path, state


def _set_source_selector(routing_path: Path, selector: list[str]) -> None:
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    source = next(item for item in routing["routing"]["balancers"] if item["tag"] == "balancer_main")
    source["selector"] = selector
    _write(routing_path, routing)


def _clone(routing_path: Path) -> dict:
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    return next(item for item in routing["routing"]["balancers"] if item["tag"] == dns.BALANCER_TAG)


def test_follow_rebuilds_the_clone_after_its_source_changed(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _enabled_on_balancer_main(tmp_path)
    _set_source_selector(routing_path, ["my_proxy", "reserve_proxy"])

    result = dns.follow_source_route(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["status"] == "updated"
    assert "balancer_main" in result["message"]
    assert _clone(routing_path)["selector"] == ["my_proxy", "reserve_proxy"]
    # The clone stays where it was among the balancers and the rules are untouched.
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    status = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )
    assert status["enabled"] is True
    assert status["route_drift"] is None


def test_follow_leaves_a_matching_clone_alone(tmp_path: Path):
    configs, routing_path, state = _enabled_on_balancer_main(tmp_path)
    before = routing_path.read_bytes()

    result = dns.follow_source_route(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result == {"status": "idle", "message": ""}
    assert routing_path.read_bytes() == before


def _missing_pass_node(tmp_path):
    configs, routing, state = _enabled_on_balancer_main(tmp_path)
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment(pass_node="my_proxy_1"))
    _write(state / dns.STATE_FILENAME, {"enabled": True, "target": {"source": "balancer_main"},
                                      "pass_non_ip": True, "pass_non_ip_node": "my_proxy_1"})
    outbounds = json.loads((configs / "04_outbounds.json").read_text(encoding="utf-8"))
    outbounds["outbounds"] = [item for item in outbounds["outbounds"] if item["tag"] != "my_proxy_1"]
    _write(configs / "04_outbounds.json", outbounds)
    return configs, routing, state


def test_follow_replaces_a_missing_pass_node_even_when_prefix_selector_did_not_change(tmp_path):
    configs, routing, state = _missing_pass_node(tmp_path)
    before = _clone(routing)
    result = dns.follow_source_route(configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state))
    assert result["status"] == "updated"
    assert _clone(routing)["selector"] == before["selector"]
    saved = json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved["pass_non_ip_node"] == "my_proxy_2"


def test_follow_preserves_hand_edits_instead_of_rebuilding_the_fragment(tmp_path):
    configs, routing, state = _missing_pass_node(tmp_path)
    fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    fragment["dns"]["queryStrategy"] = "UseIPv4"
    _write(configs / dns.MANAGED_FRAGMENT, fragment)
    before = {p: p.read_bytes() for p in [routing, configs / dns.MANAGED_FRAGMENT, state / dns.STATE_FILENAME]}
    result = dns.follow_source_route(configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state))
    assert result["status"] == "manual"
    assert all(p.read_bytes() == data for p, data in before.items())


def test_replacing_a_deleted_pass_node_keeps_the_existing_safe_fallback(tmp_path):
    configs, routing, state = _missing_pass_node(tmp_path)
    model = json.loads(routing.read_text(encoding="utf-8"))
    next(item for item in model["routing"]["balancers"] if item["tag"] == dns.BALANCER_TAG)["fallbackTag"] = "reserve_proxy_1"
    _write(routing, model)

    result = dns.follow_source_route(configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state))

    assert result["status"] == "updated"
    assert _clone(routing)["fallbackTag"] == "reserve_proxy_1"


def test_follow_restores_the_sources_safe_fallback_when_membership_changes(tmp_path):
    configs, routing, state = _enabled_on_balancer_main(tmp_path)
    model = json.loads(routing.read_text(encoding="utf-8"))
    source = next(item for item in model["routing"]["balancers"] if item["tag"] == "balancer_main")
    source["selector"] = ["my_proxy", "reserve_proxy"]
    source["fallbackTag"] = "my_proxy_2"
    _write(routing, model)

    result = dns.follow_source_route(configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state))

    assert result["status"] == "updated"
    assert _clone(routing)["fallbackTag"] == "my_proxy_2"
    updated = json.loads(routing.read_text(encoding="utf-8"))
    assert dns._route_drift(dns._collect_runtime(str(configs), updated), updated, "balancer_main") is None


def test_follow_keeps_the_strategy_when_subscription_probe_coverage_changes(tmp_path):
    configs, routing, state = _scenario_config(tmp_path)
    _write(configs / "07_observatory.json", {"burstObservatory": {"subjectSelector": ["my_proxy"]}})
    model = json.loads(routing.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), model), "balancer_main", model)
    assert target["managed_balancer"]["strategy"]["type"] == "leastLoad"
    _write(routing, dns._build_enabled_routing(model, target))
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(state / dns.STATE_FILENAME, {"enabled": True, "target": {"source": "balancer_main"}})
    _set_source_selector(routing, ["reserve_proxy"])

    result = dns.follow_source_route(configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state))

    assert result["status"] == "updated"
    assert _clone(routing)["selector"] == ["reserve_proxy"]
    assert _clone(routing)["strategy"] == target["managed_balancer"]["strategy"]


def test_follow_restores_all_files_when_a_state_write_fails(tmp_path, monkeypatch):
    configs, routing, state = _missing_pass_node(tmp_path)
    sidecar = Path(str(routing) + "c")
    sidecar.write_bytes(b"// keep comments\n" + routing.read_bytes())
    before = {p: p.read_bytes() for p in [routing, sidecar, configs / dns.MANAGED_FRAGMENT, state / dns.STATE_FILENAME]}
    def fail(*args):
        raise OSError("state disk failure")
    monkeypatch.setattr(dns, "_save_state", fail)
    with pytest.raises(OSError, match="state disk failure"):
        dns.follow_source_route(configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state))
    assert all(p.read_bytes() == data for p, data in before.items())


def _resync_runtime(monkeypatch):
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    monkeypatch.setattr(dns, "_wait_for_xray", lambda: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": True})
    monkeypatch.setattr(dns.firmware_resolvers, "discover", lambda: [])


def test_status_offers_safe_resync_instead_of_calling_a_missing_node_a_hand_edit(tmp_path, monkeypatch):
    configs, routing, state = _missing_pass_node(tmp_path)
    _resync_runtime(monkeypatch)
    result = dns.get_status(configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state))
    assert result["can_resync"] is True
    assert result["tampered"] is False
    assert result["pass_non_ip_missing"] is True


@pytest.mark.parametrize("running,override", [(False, True), (True, False)])
def test_a_stale_route_can_be_disabled_when_resync_is_unavailable(tmp_path, monkeypatch, running, override):
    configs, routing, state = _missing_pass_node(tmp_path)
    _resync_runtime(monkeypatch)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",) if running else ()))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (override, "test"))
    monkeypatch.setattr(dns, "_xray_binary", lambda: "/opt/sbin/xray")
    monkeypatch.setattr(dns, "_stage_and_test", lambda *args: {"ok": True})
    monkeypatch.setattr(dns, "_set_dns_override", lambda value: None)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **kw: True)
    monkeypatch.setattr(dns.dns_client_capture, "remove", lambda: False)
    status = dns.get_status(configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state))
    assert status["can_resync"] is False
    assert status["can_disable"] is True

    result = dns.apply_action("disable", configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state),
                              restart_xkeen=lambda **kw: True)
    assert result["enabled"] is False
    assert not (configs / dns.MANAGED_FRAGMENT).exists()


@pytest.mark.parametrize("failure", [None, "preflight", "probe", "hand_edit"])
def test_resync_uses_preflight_probe_and_rollback_without_flipping_firmware_dns(tmp_path, monkeypatch, failure):
    configs, routing, state = _missing_pass_node(tmp_path)
    _resync_runtime(monkeypatch)
    if failure == "hand_edit":
        fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
        fragment["dns"]["queryStrategy"] = "UseIPv4"
        _write(configs / dns.MANAGED_FRAGMENT, fragment)
    before = {p: p.read_bytes() for p in [routing, configs / dns.MANAGED_FRAGMENT, state / dns.STATE_FILENAME]}
    checks, restarts, switches = [], [], []
    def preflight(*args):
        checks.append(args)
        if failure == "preflight":
            raise dns.DnsOverVlessError("rejected", code="xray_preflight_failed")
        return {"ok": True}
    monkeypatch.setattr(dns, "_stage_and_test", preflight)
    monkeypatch.setattr(dns, "_set_dns_override", lambda value: switches.append(value))
    if failure == "probe":
        monkeypatch.setattr(dns, "_dns_probe", lambda: {"ok": False})
    def run():
        return dns.apply_action("resync", configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state),
                                restart_xkeen=lambda **kw: restarts.append(kw) or True)
    if failure:
        with pytest.raises(dns.DnsOverVlessError) as raised:
            run()
        assert raised.value.code == {"preflight": "xray_preflight_failed", "probe": "dns_probe_failed",
                                     "hand_edit": "route_resync_unavailable"}[failure]
        assert all(p.read_bytes() == data for p, data in before.items())
        assert len(restarts) == (2 if failure == "probe" else 0)
    else:
        result = run()
        assert result["action"] == "resync" and result["enabled"] is True
        assert json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))["pass_non_ip_node"] == "my_proxy_2"
        assert len(restarts) == 1 and len(checks) == 1
    assert switches == []


def test_resync_post_uses_the_existing_operation_response_and_audit(tmp_path, monkeypatch):
    from routes.routing import dns_over_vless as routes
    configs, routing, state = _missing_pass_node(tmp_path)
    _resync_runtime(monkeypatch)
    monkeypatch.setattr(dns, "_stage_and_test", lambda *args: {"ok": True})
    audit = []
    app = Flask(__name__)
    routes.register_dns_over_vless_routes(app, xray_configs_dir=str(configs), routing_file=str(routing),
                                          ui_state_dir=str(state), restart_xkeen=lambda **kw: True,
                                          append_restart_log=lambda ok, **kw: audit.append((ok, kw)))
    result = app.test_client().post('/api/routing/dns-over-vless', json={"action": "resync"})
    assert result.status_code == 200, result.get_json()
    assert result.get_json()["action"] == "resync"
    assert result.get_json()["enabled"] is True
    assert audit[0][0] is True
    assert "восстановлен" in audit[0][1]["summary"]


def test_follow_does_nothing_while_the_feature_is_off(tmp_path: Path):
    configs, routing_path, state = _enabled_on_balancer_main(tmp_path)
    _write(state / dns.STATE_FILENAME, {"enabled": False, "target": {"source": "balancer_main"}})
    _set_source_selector(routing_path, ["my_proxy", "reserve_proxy"])
    before = routing_path.read_bytes()

    result = dns.follow_source_route(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["status"] == "idle"
    assert routing_path.read_bytes() == before


def test_follow_asks_for_the_owner_when_the_source_has_no_nodes_left(tmp_path: Path):
    configs, routing_path, state = _enabled_on_balancer_main(tmp_path)
    _set_source_selector(routing_path, ["gone_subscription_"])
    before = routing_path.read_bytes()

    result = dns.follow_source_route(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    # Nothing is written: a clone without nodes would leave the network without names.
    assert result["status"] == "manual"
    assert "DNS-over-VLESS" in result["message"]
    assert routing_path.read_bytes() == before


def test_fallback_into_direct_is_still_dropped(tmp_path: Path):
    configs, routing_path, _state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    target = dns._select_target(runtime, "proxy", routing)

    # The subscription auto-balancer falls back to a freedom outbound; keeping
    # it would leak DNS to the provider.  A member of the selector stands in:
    # with no fallback at all the core would use the default outbound instead.
    assert target["managed_balancer"]["fallbackTag"] == "proxy-a"
    assert target["fallback"]["kept"] is False
    assert target["fallback"]["verdict"] == "leak"

    # The user never asked for this decision, so the card has to explain it in
    # plain words: what happens, and why the spare path was not taken.
    reason = target["fallback"]["reason"]
    assert reason.startswith("Если все выбранные прокси разом откажут")
    assert "провайдер" in reason
    assert "fallback" not in reason.lower()

    # ...и чем это кончится: молчащий DNS не оставит сеть без имён навсегда,
    # сторож вернёт порт прошивке. Цену возврата тоже называем -- иначе выйдет
    # обещание, что после отказа всё останется защищённым.
    assert "сторож заметит молчание и вернёт DNS роутеру" in reason
    assert "имена снова видит провайдер" in reason
    assert "включить функцию обратно нужно вручную" in reason


def test_capture_failure_is_remembered_for_the_window(tmp_path: Path, monkeypatch):
    # Сторож ловит эту ошибку и кладёт себе в счётчики, где она и остаётся.
    # Окно показывало «правило не действует», не умея сказать почему.
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "dns_over_vless.json").write_text(
        json.dumps({"enabled": True, "capture_clients": True, "capture_macs": ["aa:bb:cc:dd:ee:01"]}),
        encoding="utf-8",
    )

    def _boom(_macs):
        raise RuntimeError("не удалось определить адреса роутера")

    monkeypatch.setattr(dns.dns_client_capture, "ensure", _boom)
    with pytest.raises(RuntimeError):
        dns.reapply_client_capture(ui_state_dir=str(state_dir))
    assert "не удалось определить адреса роутера" in dns.last_capture_error()

    # Удачная попытка снимает жалобу: держать протухшую причину хуже, чем
    # не показывать никакой.
    monkeypatch.setattr(dns.dns_client_capture, "ensure", lambda macs: {"ok": True, "changed": False})
    dns.reapply_client_capture(ui_state_dir=str(state_dir))
    assert dns.last_capture_error() == ""


# Журнал прошивки 4.03 (стенд 4, 12.09.2026) как его отдаёт ``ndmc -c 'show log'``:
# длинные записи переносятся на строки с отступом, последней идёт запись о
# сессии самого читателя, в хвосте -- управляющая последовательность терминала.
_FIRMWARE_LOG = "\n".join(
    [
        'I [Sep 12 23:30:00] ndm: Hotspot::Manager: policy "Policy0" applied to',
        '                    interface "Bridge0". ',
        "I [Sep 12 23:58:37] ndm: Core::Server: started Session",
        "                    /var/run/ndm.core.socket. ",
        'I [Sep 12 23:58:37] ndm: Hotspot::Manager: policy "Policy1" applied to',
        '                    interface "Bridge1". ',
        "I [Sep 12 23:58:37] ndm: Netfilter::Util::Conntrack: flushed 61 IPv4",
        "                    connections. ",
        "I [Sep 12 23:59:00] dropbear[13672]: Child connection from 192.168.21.18:61723",
        "I [Sep 12 23:59:00] ndm: Core::Server: started Session",
        "                    /var/run/ndm.core.socket. ",
        "\x1b[K",
    ]
)


class _LogRun:
    rc = 0
    stdout = _FIRMWARE_LOG
    stderr = ""


def test_a_rule_the_guard_puts_back_leaves_a_line_in_the_journal(tmp_path: Path, monkeypatch):
    # Стенд 4, 12.09.2026: прошивка перестроила цепочки после смены политики
    # сегмента, сторож за секунды вернул правило наверх -- и в core.log не
    # осталось ни следа. Разбирать такую гонку потом было бы не по чему.
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "dns_over_vless.json").write_text(
        json.dumps({"enabled": True, "capture_clients": True, "capture_macs": ["aa:bb:cc:dd:ee:01"]}),
        encoding="utf-8",
    )
    journal: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(dns, "_core_log", lambda level, msg, **extra: journal.append((level, msg, extra)))

    monkeypatch.setattr(
        dns.dns_client_capture,
        "ensure",
        lambda macs: {
            "ok": True,
            "changed": True,
            "macs": list(macs),
            "repairs": ["jump"],
            "jump_was": 2,
            "above": "-A PREROUTING -m set --match-set xkeen_deny_mac src -j RETURN",
        },
    )
    monkeypatch.setattr(dns, "run_ndmc", lambda *_a, **_k: _LogRun())
    dns.reapply_client_capture(ui_state_dir=str(state_dir))

    # Строку читает пользователь, присылая журнал: сначала человеческая фраза
    # -- что случилось и что перед этим сделала прошивка, -- а поля в хвосте.
    # Наверху при этом стояло правило XKeen: его хук переставляет свои правила
    # после каждой перестройки firewall, так что по верхнему правилу причину
    # не узнать -- только по журналу прошивки.
    assert len(journal) == 1
    level, msg, extra = journal[0]
    assert level == "info"
    assert msg.startswith("DNS-over-VLESS: правило устройств восстановлено")
    assert "было на месте 2" in msg
    assert 'policy "Policy1" applied to interface "Bridge1" (23:58:37)' in msg
    assert extra == {
        "event": "dns_over_vless.capture_restored",
        "repairs": "jump",
        "jump_was": 2,
        "above": "-A PREROUTING -m set --match-set xkeen_deny_mac src -j RETURN",
        "macs": 1,
    }

    # Тик, которому чинить нечего, журнал не засоряет и журнал прошивки не
    # читает: сторож ходит часто.
    journal.clear()
    monkeypatch.setattr(dns.dns_client_capture, "ensure", lambda macs: {"ok": True, "changed": False, "repairs": []})
    monkeypatch.setattr(dns, "run_ndmc", lambda *_a, **_k: pytest.fail("читать журнал прошивки незачем"))
    dns.reapply_client_capture(ui_state_dir=str(state_dir))
    assert journal == []


def test_the_firmware_log_names_the_policy_change_just_before_the_repair():
    events, rebuilt = dns.parse_firmware_events(_FIRMWARE_LOG)

    # Окно отсчитывается от записи о сессии самого читателя -- это часы
    # прошивки, и пояс Python панели тут ни на что не влияет. Смена политики
    # получасовой давности к этой починке отношения не имеет.
    assert events == ['policy "Policy1" applied to interface "Bridge1" (23:58:37)']
    assert rebuilt is True


def test_the_firmware_log_is_read_across_the_new_year():
    # Года в журнале нет, а однозначные дни прошивка выравнивает пробелом.
    text = "\n".join(
        [
            'I [Dec 31 23:59:50] ndm: Hotspot::Manager: policy "permit" applied to interface',
            '                    "Bridge1". ',
            "I [Jan  1 00:00:20] ndm: Core::Server: started Session",
        ]
    )

    events, rebuilt = dns.parse_firmware_events(text)

    assert events == ['policy "permit" applied to interface "Bridge1" (23:59:50)']
    assert rebuilt is False


_JUMP = {"repairs": ["jump"], "jump_was": 2, "above": "-A PREROUTING -m set --match-set xkeen_deny_mac src -j RETURN"}


def test_the_journal_line_quotes_what_the_firmware_did():
    msg = dns._describe_capture_repair(
        _JUMP, firmware=(['policy "Policy1" applied to interface "Bridge1" (23:58:37)'], True)
    )
    # Ровно случай стенда 4: пользователь узнаёт в строке свою смену политики.
    assert 'Перед этим прошивка применила: policy "Policy1" applied to interface "Bridge1" (23:58:37).' in msg
    # А не вывод по верхнему правилу -- на стенде он оказался ложным.
    assert "ни при чём" not in msg


def test_a_rebuild_without_a_policy_change_is_said_as_such():
    msg = dns._describe_capture_repair(_JUMP, firmware=([], True))
    assert "Прошивка перестроила firewall, но смены политики доступа в её журнале нет" in msg


def test_with_a_quiet_firmware_the_line_points_at_xkeen():
    msg = dns._describe_capture_repair(_JUMP, firmware=([], False))
    assert "Событий прошивки за последние полторы минуты нет" in msg
    assert "вероятно, правила переставил сам XKeen" in msg


def test_an_unreadable_firmware_log_is_said_rather_than_guessed():
    msg = dns._describe_capture_repair(_JUMP, firmware=None)
    assert "Журнал прошивки прочитать не удалось" in msg
    assert "XKeen" not in msg


def test_a_chain_wiped_whole_is_not_put_on_xkeen():
    msg = dns._describe_capture_repair(
        {"repairs": ["chain", "rules", "jump"], "jump_was": 0, "above": "-A PREROUTING -j _NDM_DNS_REDIRECT"},
        firmware=([], False),
    )
    assert "цепочка правил панели пропала и создана заново" in msg
    assert "перезагрузки роутера" in msg
    assert "переставил сам XKeen" not in msg


def test_a_device_ticked_by_hand_is_not_logged_as_a_restoration(tmp_path: Path, monkeypatch):
    # Строка в журнале -- про вмешательство прошивки. Выбор пользователя
    # восстановлением не является.
    state_dir = _capture_state(tmp_path, ["10:f6:0a:a5:e7:9a"])
    journal: list[str] = []
    monkeypatch.setattr(dns, "_core_log", lambda level, msg, **extra: journal.append(msg))
    monkeypatch.setattr(
        dns.dns_client_capture, "ensure", lambda macs: {"ok": True, "changed": True, "repairs": ["rules"]}
    )

    dns.apply_client_capture(
        ui_state_dir=str(state_dir),
        capture_clients=True,
        capture_macs=["10:f6:0a:a5:e7:9a", "3c:38:24:5f:86:c4"],
    )

    assert journal == []


def test_fallback_reason_says_nothing_about_the_guard_when_it_is_off(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_WATCHDOG", "0")
    configs, routing_path, _state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    reason = dns._select_target(runtime, "proxy", routing)["fallback"]["reason"]

    # Обещать возврат DNS роутеру некому: сторож выключен настройкой, и об
    # этом надо сказать прямо, а не промолчать.
    assert "сторож заметит молчание" not in reason
    assert "Сторож отключён настройкой" in reason


def test_unresolvable_fallback_is_dropped_rather_than_assumed_safe(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    source = next(
        item for item in routing["routing"]["balancers"] if item["tag"] == "balancer_main"
    )
    source["fallbackTag"] = "nothing_points_here"
    runtime = dns._collect_runtime(str(configs), routing)

    target = dns._select_target(runtime, "balancer_main", routing)

    assert target["managed_balancer"]["fallbackTag"] != "nothing_points_here"
    assert target["managed_balancer"]["fallbackTag"] in dns._selector_members(
        runtime, target["managed_balancer"]["selector"]
    )
    assert target["fallback"]["verdict"] == "unknown"


def test_a_fallback_loop_terminates_and_stays_safe(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    # white list falls back into the loopback that leads back to reserve.
    white = next(
        item for item in routing["routing"]["balancers"] if item["tag"] == "balancer_white_list"
    )
    white["fallbackTag"] = "loopback_to_reserv"
    runtime = dns._collect_runtime(str(configs), routing)

    verdict = dns._fallback_verdict(runtime, routing, "loopback_to_reserv")

    assert verdict == "safe"


def test_clone_keeping_a_safe_fallback_is_not_treated_as_tampered(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main", routing)
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(state / dns.STATE_FILENAME, {"enabled": True, "target": {"source": "balancer_main"}})
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["tampered"] is False
    assert result["enabled"] is True
    assert result["can_disable"] is True


def test_clone_pointed_at_direct_by_hand_is_treated_as_tampered(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main", routing)
    enabled = dns._build_enabled_routing(routing, target)
    clone = next(
        item for item in enabled["routing"]["balancers"] if item["tag"] == dns.BALANCER_TAG
    )
    clone["fallbackTag"] = "direct"
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, enabled)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["tampered"] is True
    assert result["enabled"] is False
def test_status_reports_an_automatic_release(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    _write(
        state / dns.STATE_FILENAME,
        {"enabled": False, "watchdog": {"released_at": 1, "reason": "Xray не поднялся", "steps": []}},
    )
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["watchdog"]["reason"] == "Xray не поднялся"
    assert result["enabled"] is False
def test_status_exposes_the_effective_watchdog_settings(tmp_path: Path, monkeypatch):
    configs, routing, state = _base_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_WATCHDOG_INTERVAL", "45")

    result = dns.get_status(configs_dir=str(configs), routing_file=str(routing), ui_state_dir=str(state))

    # Карточка объясняет пользователю условия сторожа, поэтому берёт их из статуса.
    assert result["watchdog_settings"]["enabled"] is True
    assert result["watchdog_settings"]["interval"] == 45.0
    assert result["watchdog_settings"]["fail_threshold"] == dns.WATCHDOG_FAIL_THRESHOLD
    assert result["watchdog_settings"]["restart_attempts"] == dns.WATCHDOG_RESTART_ATTEMPTS


def test_watchdog_settings_follow_the_environment(monkeypatch):
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_WATCHDOG_INTERVAL", "120")
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_WATCHDOG_FAILS", "5")
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_WATCHDOG_RESTARTS", "0")

    settings = dns.watchdog_settings()

    assert settings["enabled"] is True
    assert settings["interval"] == 120.0
    assert settings["fail_threshold"] == 5
    assert settings["restart_attempts"] == 0


def test_watchdog_settings_clamp_and_ignore_junk(monkeypatch):
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_WATCHDOG_INTERVAL", "1")
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_WATCHDOG_FAILS", "не число")
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_WATCHDOG_RESTARTS", "999")

    settings = dns.watchdog_settings()

    # Слишком частая проверка прижата к нижней границе, мусор игнорируется.
    assert settings["interval"] == dns.WATCHDOG_INTERVAL_BOUNDS[0]
    assert settings["fail_threshold"] == dns.WATCHDOG_FAIL_THRESHOLD
    assert settings["restart_attempts"] == dns.WATCHDOG_RESTART_ATTEMPTS_BOUNDS[1]
def test_several_proxies_are_combined_into_an_own_balancer(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    target = dns._select_target(runtime, ["my_proxy_1", "reserve_proxy_1"], routing)

    assert target["kind"] == "balancer"
    assert target["sources"] == ["my_proxy_1", "reserve_proxy_1"]
    assert target["managed_balancer"]["selector"] == ["my_proxy_1", "reserve_proxy_1"]
    # No observatory in this fixture, so leastPing would never pick a node.
    assert target["managed_balancer"]["strategy"] == {"type": "random"}
    # Nothing to inherit, but an empty pick must not reach the default outbound.
    assert target["managed_balancer"]["fallbackTag"] == "my_proxy_1"


def test_least_ping_is_used_only_when_observatory_probes_the_chosen_proxies(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    _write(configs / "07_observatory.json", {"observatory": {"subjectSelector": ["my_proxy"]}})
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    covered = dns._select_target(runtime, ["my_proxy_1", "my_proxy_2"], routing)
    partly = dns._select_target(runtime, ["my_proxy_1", "reserve_proxy_1"], routing)

    assert covered["managed_balancer"]["strategy"] == {"type": "leastPing"}
    # reserve_proxy_1 is not probed, so the whole set falls back to random.
    assert partly["managed_balancer"]["strategy"] == {"type": "random"}


LEAST_LOAD_WITH_TOLERANCE = {"type": "leastLoad", "settings": {"expected": 2, "tolerance": 0.5}}


def test_burst_observatory_switches_own_balancer_to_least_load(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    _write(configs / "07_observatory.json", {"burstObservatory": {"subjectSelector": ["my_proxy"]}})
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    covered = dns._select_target(runtime, ["my_proxy_1", "my_proxy_2"], routing)
    partly = dns._select_target(runtime, ["my_proxy_1", "reserve_proxy_1"], routing)

    assert runtime["observatory_kind"] == "burstObservatory"
    assert covered["managed_balancer"]["strategy"] == LEAST_LOAD_WITH_TOLERANCE
    assert partly["managed_balancer"]["strategy"] == {"type": "random"}


def test_plain_observatory_wins_when_both_sections_exist(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    _write(configs / "07_observatory.json", {"observatory": {"subjectSelector": ["reserve_proxy"]}})
    _write(configs / "09_burst.json", {"burstObservatory": {"subjectSelector": ["my_proxy"]}})
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    # The core reads the plain section, so my_proxy_* are in fact not probed.
    assert runtime["observatory_kind"] == "observatory"
    assert runtime["observatory_selectors"] == ["reserve_proxy"]
    target = dns._select_target(runtime, ["my_proxy_1", "my_proxy_2"], routing)
    assert target["managed_balancer"]["strategy"] == {"type": "random"}


def test_cloned_least_ping_balancer_becomes_least_load_under_burst(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    source = next(
        item for item in routing["routing"]["balancers"]
        if (item.get("strategy") or {}).get("type") == "leastPing"
    )
    probed = [str(value) for value in source["selector"]]

    _write(configs / "07_observatory.json", {"burstObservatory": {"subjectSelector": probed}})
    burst_runtime = dns._collect_runtime(str(configs), routing)
    under_burst = dns._select_target(burst_runtime, source["tag"], routing)

    _write(configs / "07_observatory.json", {"observatory": {"subjectSelector": probed}})
    plain_runtime = dns._collect_runtime(str(configs), routing)
    under_plain = dns._select_target(plain_runtime, source["tag"], routing)

    assert under_burst["managed_balancer"]["strategy"] == LEAST_LOAD_WITH_TOLERANCE
    assert under_plain["managed_balancer"]["strategy"] == {"type": "leastPing"}


def test_a_balancer_cannot_be_combined_with_other_routes(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    try:
        dns._select_target(runtime, ["balancer_main", "my_proxy_1"], routing)
        raise AssertionError("expected mixing to be refused")
    except dns.DnsOverVlessError as exc:
        assert exc.code == "mixed_target_selection"
        assert exc.details["balancers"] == ["balancer_main"]


def test_a_single_element_list_behaves_like_a_plain_choice(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    listed = dns._select_target(runtime, ["balancer_main"], routing)
    plain = dns._select_target(runtime, "balancer_main", routing)

    assert listed == plain


def test_combined_choice_is_saved_and_reused(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))

    result = dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag=["my_proxy_1", "my_proxy_2"],
    )

    assert result["target"]["sources"] == ["my_proxy_1", "my_proxy_2"]
    saved = json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved["target"]["sources"] == ["my_proxy_1", "my_proxy_2"]
    written = json.loads(routing_path.read_text(encoding="utf-8"))
    managed = next(
        item for item in written["routing"]["balancers"] if item["tag"] == dns.BALANCER_TAG
    )
    assert managed["selector"] == ["my_proxy_1", "my_proxy_2"]


def test_status_reports_drift_when_a_combined_proxy_disappears(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(
        dns._collect_runtime(str(configs), routing), ["my_proxy_1", "my_proxy_2"], routing
    )
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(
        state / dns.STATE_FILENAME,
        {"enabled": True, "target": {"sources": ["my_proxy_1", "my_proxy_2"]}},
    )
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    steady = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )
    assert steady["route_drift"] is None
    # A balancer built here must pass the same integrity checks as a clone.
    assert steady["enabled"] is True
    assert steady["tampered"] is False

    outbounds = json.loads((configs / "04_outbounds.json").read_text(encoding="utf-8"))
    outbounds["outbounds"] = [
        item for item in outbounds["outbounds"] if item["tag"] != "my_proxy_2"
    ]
    _write(configs / "04_outbounds.json", outbounds)

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["route_drift"]["managed"] == ["my_proxy_1", "my_proxy_2"]
    assert result["route_drift"]["current"] == ["my_proxy_1"]


def test_http_contract_accepts_a_list_of_targets(tmp_path: Path, monkeypatch):
    from routes.routing import dns_over_vless as dns_routes

    configs, routing_path, state = _scenario_config(tmp_path)
    seen: dict[str, Any] = {}

    def fake_apply(action, **kwargs):
        seen["action"] = action
        seen["target_tag"] = kwargs.get("target_tag")
        return {"ok": True, "action": action}

    monkeypatch.setattr(dns_routes, "apply_action", fake_apply)
    app = Flask(__name__)
    app.config["WTF_CSRF_ENABLED"] = False
    dns_routes.register_dns_over_vless_routes(
        app,
        xray_configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_kwargs: True,
    )

    response = app.test_client().post(
        "/api/routing/dns-over-vless",
        json={"action": "enable", "targets": ["my_proxy_1", "my_proxy_2"]},
    )

    assert response.status_code == 200
    assert seen["target_tag"] == ["my_proxy_1", "my_proxy_2"]


def test_http_contract_reports_only_a_rollback_that_really_happened(
    tmp_path: Path, monkeypatch
):
    from routes.routing import dns_over_vless as dns_routes

    configs, routing_path, state = _base_config(tmp_path)

    def fake_apply(action, **_kwargs):
        error = dns.DnsOverVlessError("test failure", code="test_failure")
        if action == "enable":
            error.rollback = {
                "attempted": True,
                "restored": True,
                "restart_requested": True,
                "restart_ok": False,
                "active_core": "unknown",
            }
        raise error

    monkeypatch.setattr(dns_routes, "apply_action", fake_apply)
    app = Flask(__name__)
    app.config["WTF_CSRF_ENABLED"] = False
    dns_routes.register_dns_over_vless_routes(
        app,
        xray_configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_kwargs: True,
    )

    rolled_back = app.test_client().post(
        "/api/routing/dns-over-vless", json={"action": "enable"}
    )
    early_failure = app.test_client().post(
        "/api/routing/dns-over-vless", json={"action": "disable"}
    )

    assert rolled_back.status_code == 409
    assert rolled_back.get_json()["rolled_back"] is True
    assert rolled_back.get_json()["rollback"]["active_core"] == "unknown"
    assert early_failure.status_code == 409
    assert early_failure.get_json()["rolled_back"] is False
    assert early_failure.get_json()["rollback"] is None


def test_install_enabled_before_the_picker_keeps_working(tmp_path: Path, monkeypatch):
    """An upgrade must not disturb a configuration enabled by the old code."""
    configs, routing_path, state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    # The old builder always dropped fallbackTag and never stored `sources`.
    legacy_target = {
        "kind": "balancer",
        "tag": dns.BALANCER_TAG,
        "source": "proxy",
        "label": "балансировщик proxy",
        "managed_balancer": {
            "tag": dns.BALANCER_TAG,
            "selector": ["proxy-a", "proxy-b"],
            "strategy": {"type": "leastPing"},
        },
    }
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, dns._build_enabled_routing(routing, legacy_target))
    _write(
        state / dns.STATE_FILENAME,
        {"version": 1, "enabled": True, "original_dns_override": False, "target": {
            "kind": "balancer", "tag": dns.BALANCER_TAG, "source": "proxy", "label": "балансировщик proxy",
        }},
    )
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["enabled"] is True
    assert result["tampered"] is False
    assert result["selected_targets"] == ["proxy"]
    # The source balancer falls back to direct, so the old clone without a
    # fallback already matches what this version would build: no drift.
    assert result["route_drift"] is None


def test_upstreams_are_validated_against_loops_and_leaks():
    assert dns.validate_upstreams("") == ["8.8.8.8"]
    assert dns.validate_upstreams("1.1.1.1, 9.9.9.9") == ["1.1.1.1", "9.9.9.9"]
    assert dns.validate_upstreams(["https://8.8.8.8/dns-query"]) == ["https://8.8.8.8/dns-query"]

    too_many = " ".join(f"9.9.9.{n}" for n in range(dns.MAX_UPSTREAMS + 1))
    for bad in ("127.0.0.53", "192.168.1.1", "169.254.1.1", "dns.google", too_many):
        try:
            dns.validate_upstreams(bad)
            raise AssertionError(f"expected {bad!r} to be refused")
        except dns.DnsOverVlessError as exc:
            assert exc.code == "upstreams_invalid"


def test_schemes_the_core_cannot_use_are_refused():
    """``tls://`` and ``quic://`` start fine and then answer nothing.

    Checked on the router with Xray 26.7.28: for both schemes the core builds a
    plain UDP client aimed at the literal string, ``xray -test`` still prints
    "Configuration OK", and every lookup fails with "too many colons in
    address".  Accepting them would take DNS away from the whole LAN, so they
    are refused here rather than on the router.
    """
    for scheme in ("tls://1.1.1.1", "tls://1.1.1.1:853", "quic://9.9.9.9"):
        try:
            dns.validate_upstreams(scheme)
            raise AssertionError(f"expected {scheme!r} to be refused")
        except dns.DnsOverVlessError as exc:
            assert exc.code == "upstreams_invalid"
            assert "ядро Xray не понимает" in str(exc)

    # The two the core does implement stay untouched, port and path included.
    assert dns.validate_upstreams("https://1.1.1.1:443/dns-query") == [
        "https://1.1.1.1:443/dns-query"
    ]
    assert dns.validate_upstreams("tcp://9.9.9.9") == ["tcp://9.9.9.9"]


def test_several_upstreams_enable_fallback_between_them():
    single = dns._managed_fragment(["8.8.8.8"])
    several = dns._managed_fragment(["8.8.8.8", "1.1.1.1"])

    # One server has nothing to fall back to; several are listed precisely so
    # the next one is tried.
    assert single["dns"]["disableFallback"] is True
    assert several["dns"]["disableFallback"] is False
    assert several["dns"]["servers"] == ["8.8.8.8", "1.1.1.1"]


def test_rule_dns_leaves_the_only_common_upstream_available_for_other_domains():
    binding = {"rule_tag": "work", "upstream": "1.1.1.1", "domains": ["domain:example.com"],
               "outbound_tag": "my_proxy_1"}
    section = dns._managed_fragment(["8.8.8.8"], rule_dns=[binding])["dns"]

    assert section["disableFallback"] is False
    assert section["servers"][0]["skipFallback"] is True
    assert section["servers"][0]["finalQuery"] is True
    assert section["servers"][1] == "8.8.8.8"


def test_local_resolver_takes_the_home_zones_out_of_the_tunnel(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)
    resolvers = dns._parse_local_resolvers("192.168.1.1:5353")

    fragment = dns._managed_fragment(["1.1.1.1"], resolvers)
    home = fragment["dns"]["servers"][0]

    assert home["address"] == "192.168.1.1"
    assert home["port"] == 5353
    assert "domain:lan" in home["domains"]
    # Reverse lookups for private ranges must not reach a public resolver...
    assert "domain:10.in-addr.arpa" in home["domains"]
    assert "domain:168.192.in-addr.arpa" in home["domains"]
    # ...but a blanket in-addr.arpa would also grab PTR for public addresses.
    assert "domain:in-addr.arpa" not in home["domains"]
    # The router's own zones ride the same server: they are listed because the
    # box resolves them for itself.
    assert "domain:keenetic.net" in home["domains"]
    assert "domain:netcraze.net" in home["domains"]
    # And this resolver answers its own zones only.  ``skipFallback: false``
    # would let Xray use it for every other name too -- it sits ahead of the
    # public upstreams and answers direct, so it would win every query and
    # quietly take the whole of DNS out of the tunnel.
    assert home["skipFallback"] is True

    # A public upstream still follows for everything else.
    assert fragment["dns"]["servers"][1] == "1.1.1.1"

    rule = dns._local_rule(resolvers, dns._direct_outbound_tag(runtime))
    assert rule["outboundTag"] == "direct"
    assert rule["ip"] == ["192.168.1.1/32"]
    assert rule["inboundTag"] == [dns.DNS_IN_TAG]


def test_local_rule_is_matched_before_the_proxy_rule(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)
    target = dns._select_target(runtime, "balancer_main", routing)
    rule = dns._local_rule(dns._parse_local_resolvers("192.168.1.1"), "direct")

    planned = dns._build_enabled_routing(routing, target, rule)
    tags = [item.get("ruleTag") for item in planned["routing"]["rules"][:3]]

    # Otherwise a home name would already be travelling through the tunnel.
    assert tags == [dns.LOCAL_RULE_TAG, dns.PROXY_RULE_TAG, dns.CAPTURE_RULE_TAG]
    assert dns._build_disabled_routing(planned) == routing


def test_local_resolver_input_is_checked(tmp_path: Path):
    assert dns._parse_local_resolver("") is None
    assert dns._parse_local_resolver("10.0.0.1") == {"address": "10.0.0.1", "port": 53}

    for bad in ("router.lan", "192.168.1.1:port", "0.0.0.0"):
        try:
            dns._parse_local_resolver(bad)
            raise AssertionError(f"expected {bad!r} to be refused")
        except dns.DnsOverVlessError as exc:
            assert exc.code == "local_resolver_invalid"


def test_enable_stores_dns_settings_and_status_reports_them(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        upstreams=["1.1.1.1", "9.9.9.9"],
        local_resolver="192.168.1.1:5353",
    )

    fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    # One server for the resolver, then the public upstreams.
    assert fragment["dns"]["servers"][0]["address"] == "192.168.1.1"
    assert fragment["dns"]["servers"][1:] == ["1.1.1.1", "9.9.9.9"]

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["enabled"] is True
    assert result["tampered"] is False
    assert result["upstreams"] == ["1.1.1.1", "9.9.9.9"]
    assert result["local_resolvers"] == ["192.168.1.1:5353"]


def test_bare_zone_entries_are_qualified_before_use():
    # A bare string is a substring match in Xray: "lan" would also catch
    # atlantic.com and send it to the LAN resolver.
    assert dns._local_domains("lan, home.arpa") == ["domain:lan", "domain:home.arpa"]
    assert dns._local_domains(["full:my.keenetic.net", "GEOSITE:private"]) == [
        "full:my.keenetic.net",
        "geosite:private",
    ]
    assert dns._local_domains("") == dns.DEFAULT_LOCAL_DOMAINS
    assert dns._local_domains(", ,") == dns.DEFAULT_LOCAL_DOMAINS


def test_custom_zones_reach_the_fragment(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        local_resolver="10.0.0.1",
        local_domains="lan, office.internal",
    )

    fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    # Both zones ride one server, and it answers nothing else.
    assert fragment["dns"]["servers"][0]["domains"] == [
        "domain:lan",
        "domain:office.internal",
    ]
    assert fragment["dns"]["servers"][0]["skipFallback"] is True
    # ``office.internal`` is a name the user added, so it is a real delegated
    # domain: a silent resolver must not be the end of the story for it.
    assert fragment["dns"]["disableFallback"] is False

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["local_domains"] == ["domain:lan", "domain:office.internal"]
    assert result["default_local_domains"] == dns.DEFAULT_LOCAL_DOMAINS
    assert result["tampered"] is False


def test_only_strict_zones_keep_the_single_server_and_no_fallback(tmp_path: Path):
    """Nothing changes for a zone list that is local through and through."""

    resolvers = dns._parse_local_resolvers("192.168.1.1")
    fragment = dns._managed_fragment(["1.1.1.1"], resolvers, ["domain:lan", "domain:home"])
    servers = fragment["dns"]["servers"]

    assert len(servers) == 2
    assert servers[0]["domains"] == ["domain:lan", "domain:home"]
    assert servers[0]["skipFallback"] is True
    assert servers[1] == "1.1.1.1"
    # No delegated zone means nothing needs the global fallback.
    assert fragment["dns"]["disableFallback"] is True


def test_declared_fragment_with_split_zones_is_not_read_back_as_drift(tmp_path: Path):
    """Two entries per resolver must fold back into the resolver they came from.

    Otherwise the panel rebuilds a four-server fragment from its own three-server
    file and reports a config nobody touched as tampered.
    """

    resolvers = dns._parse_local_resolvers("192.168.1.1:5353")
    fragment = dns._managed_fragment(["1.1.1.1"], resolvers)
    raw_servers = fragment["dns"]["servers"]

    folded: list[dict] = []
    zones: dict[tuple, list[str]] = {}
    for item in [entry for entry in raw_servers if isinstance(entry, dict)]:
        key = (item["address"], item["port"])
        if key not in zones:
            zones[key] = []
            folded.append({"address": key[0], "port": key[1]})
        zones[key].extend(item["domains"])

    assert folded == [{"address": "192.168.1.1", "port": 5353}]
    assert dns._managed_fragment(["1.1.1.1"], folded, zones[("192.168.1.1", 5353)]) == fragment


def test_direct_domains_are_resolved_past_the_tunnel(tmp_path: Path):
    """A domain routed directly should be resolved directly, or its address is
    the one near the exit point while the traffic goes straight out."""

    local = dns._parse_local_resolvers("192.168.1.1")
    bypass = dns._parse_direct_resolvers("77.88.8.8, 77.88.8.1")
    fragment = dns._managed_fragment(
        ["8.8.8.8"], local, ["domain:lan"], bypass, ["geosite:category-ru"]
    )
    servers = fragment["dns"]["servers"]

    # Home zones first, then the bypass group, then the public upstream.
    assert servers[0]["address"] == "192.168.1.1"
    assert [item["address"] for item in servers[1:3]] == ["77.88.8.8", "77.88.8.1"]
    assert all(item["domains"] == ["geosite:category-ru"] for item in servers[1:3])
    # These resolvers answer their own list and nothing else.  Written with
    # ``skipFallback: false`` they would also answer every other name, and
    # being direct they beat the tunnelled upstream every time -- measured on
    # a router, a domain outside the list came back from them.  What lets a
    # silent one fall through is the global flag below.
    assert all(item["skipFallback"] is True for item in servers[1:3])
    assert servers[3:] == ["8.8.8.8"]
    assert fragment["dns"]["disableFallback"] is False


def test_direct_rule_keeps_those_queries_out_of_the_tunnel(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)
    target = dns._select_target(runtime, "balancer_main", routing)
    bypass = dns._parse_direct_resolvers("77.88.8.8")

    rule = dns._direct_rule(bypass, "direct")
    assert rule["ip"] == ["77.88.8.8/32"]
    assert rule["outboundTag"] == "direct"

    planned = dns._build_enabled_routing(
        routing, target, dns._local_rule(dns._parse_local_resolvers("192.168.1.1"), "direct"), rule
    )
    tags = [item.get("ruleTag") for item in planned["routing"]["rules"][:4]]

    # Both bypass rules must win over the proxy rule, or the query is already
    # inside the tunnel by the time they are checked.
    assert tags == [dns.LOCAL_RULE_TAG, dns.DIRECT_RULE_TAG, dns.PROXY_RULE_TAG, dns.CAPTURE_RULE_TAG]


def test_half_a_bypass_setting_is_refused(tmp_path: Path, monkeypatch):
    """Resolvers without domains are never asked; domains without resolvers
    have nowhere to go.  Either half alone is a silent no-op."""

    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    with pytest.raises(dns.DnsOverVlessError) as excinfo:
        dns.apply_action(
            "enable",
            configs_dir=str(configs),
            routing_file=str(routing_path),
            ui_state_dir=str(state),
            restart_xkeen=lambda **_k: True,
            target_tag="balancer_main",
            direct_resolver="77.88.8.8",
        )

    assert excinfo.value.code == "direct_incomplete"


def test_clearing_both_bypass_fields_switches_the_group_off(tmp_path: Path, monkeypatch):
    """Пустая пара «резолверы + домены» — это «область не используется».

    Контракт, на который опирается окно: очистка обоих полей должна проходить
    без `direct_incomplete` и стирать прежнюю группу, а не воскрешать её из
    сохранённого состояния.
    """

    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj)
    )

    common = dict(
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
    )

    dns.apply_action(
        "enable",
        direct_resolver="77.88.8.8",
        direct_domains="domain:ok.ru",
        **common,
    )

    # Обе половины стёрты — ровно то, что теперь отправляет окно.
    dns.apply_action("enable", direct_resolver="", direct_domains="", **common)

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["direct_resolvers"] == []
    assert result["direct_domains"] == []


def test_bypass_group_survives_read_back_without_looking_tampered(tmp_path: Path, monkeypatch):
    """Both groups are objects in the same list; telling them apart is what the
    drift check gets wrong if it guesses instead of reading the bypass rule."""

    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        local_resolver="192.168.1.1:5353",
        direct_resolver="77.88.8.8",
        direct_domains="geosite:category-ru, domain:ok.ru",
    )

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["enabled"] is True
    assert result["tampered"] is False
    assert result["local_resolvers"] == ["192.168.1.1:5353"]
    assert result["direct_resolvers"] == ["77.88.8.8:53"]
    assert result["direct_domains"] == ["geosite:category-ru", "domain:ok.ru"]

    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    tags = [item.get("ruleTag") for item in routing["routing"]["rules"][:2]]
    assert tags == [dns.LOCAL_RULE_TAG, dns.DIRECT_RULE_TAG]


def test_disable_removes_the_bypass_rule_too(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)
    target = dns._select_target(runtime, "balancer_main", routing)
    planned = dns._build_enabled_routing(
        routing, target, None, dns._direct_rule(dns._parse_direct_resolvers("77.88.8.8"), "direct")
    )

    cleaned = dns._build_disabled_routing(planned)
    tags = {item.get("ruleTag") for item in cleaned["routing"]["rules"]}

    assert dns.DIRECT_RULE_TAG not in tags
    assert dns.PROXY_RULE_TAG not in tags


def test_emergency_release_drops_the_bypass_rules_too(tmp_path: Path, monkeypatch):
    """The watchdog gives port 53 back by clearing our rules; a rule it does not
    know about would stay behind and keep sending DNS to a dead listener."""

    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)
    target = dns._select_target(runtime, "balancer_main", routing)
    planned = dns._build_enabled_routing(
        routing,
        target,
        dns._local_rule(dns._parse_local_resolvers("192.168.1.1"), "direct"),
        dns._direct_rule(dns._parse_direct_resolvers("77.88.8.8"), "direct"),
    )
    _write(routing_path, planned)
    _write(
        configs / dns.MANAGED_FRAGMENT,
        dns._managed_fragment(
            ["8.8.8.8"],
            dns._parse_local_resolvers("192.168.1.1"),
            None,
            dns._parse_direct_resolvers("77.88.8.8"),
            ["geosite:category-ru"],
        ),
    )
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)

    released = dns._emergency_release(
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        reason="test",
    )

    assert "routing_cleared" in released["steps"]
    assert "fragment_removed" in released["steps"]
    after = json.loads(routing_path.read_text(encoding="utf-8"))
    tags = {item.get("ruleTag") for item in after["routing"]["rules"]}
    assert dns.LOCAL_RULE_TAG not in tags
    assert dns.DIRECT_RULE_TAG not in tags
    assert dns.PROXY_RULE_TAG not in tags
    assert dns.CAPTURE_RULE_TAG not in tags


def test_domains_already_routed_direct_are_offered_as_a_starting_list(tmp_path: Path):
    """Keeping the two lists in sync by hand is what makes them drift apart."""

    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    routing["routing"]["rules"].insert(
        0,
        {"type": "field", "outboundTag": "direct", "domain": ["geosite:category-ru", "ok.ru"]},
    )
    runtime = dns._collect_runtime(str(configs), routing)

    offered = dns._domains_routed_direct(runtime, routing)

    # Bare names are qualified the same way the zone list qualifies them.
    assert offered == ["geosite:category-ru", "domain:ok.ru"]


def test_several_network_segments_each_get_their_own_resolver(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)
    resolvers = dns._parse_local_resolvers("192.168.1.1, 192.168.2.1:5353, 10.8.0.1")

    fragment = dns._managed_fragment(["1.1.1.1"], resolvers)
    servers = fragment["dns"]["servers"]

    # Every segment gets one server, in the order given, each answering the
    # whole zone list and nothing else.
    assert [item["address"] for item in servers[:3]] == ["192.168.1.1", "192.168.2.1", "10.8.0.1"]
    assert [item["port"] for item in servers[:3]] == [53, 5353, 53]
    assert all(item["domains"] == dns.DEFAULT_LOCAL_DOMAINS for item in servers[:3])
    assert all(item["skipFallback"] is True for item in servers[:3])
    assert servers[3:] == ["1.1.1.1"]
    # The default list carries the vendor zones, which are real delegated
    # domains: after every segment stays silent the query still has to reach
    # the public upstream, and only the global flag can let it.
    assert fragment["dns"]["disableFallback"] is False

    rule = dns._local_rule(resolvers, dns._direct_outbound_tag(runtime))
    assert rule["ip"] == ["192.168.1.1/32", "192.168.2.1/32", "10.8.0.1/32"]


def test_too_many_local_resolvers_are_refused(monkeypatch):
    # The cap only guards against an accidental paste; a real home network
    # with a handful of segments stays well below it.
    # A CI runner may own one of these addresses (10.1.1.1 on GitHub's), and
    # the loop check would answer first: the count is what is tested here.
    monkeypatch.setattr(dns, "_address_is_ours", lambda parsed: False)
    fine = ", ".join(f"10.0.{n}.1" for n in range(dns.MAX_LOCAL_RESOLVERS))
    assert len(dns._parse_local_resolvers(fine)) == dns.MAX_LOCAL_RESOLVERS

    try:
        dns._parse_local_resolvers(", ".join(f"10.1.{n}.1" for n in range(dns.MAX_LOCAL_RESOLVERS + 1)))
        raise AssertionError("expected the list to be refused")
    except dns.DnsOverVlessError as exc:
        assert exc.code == "local_resolver_invalid"


def test_zone_list_is_free_form_within_a_sane_cap():
    # Any private zone is allowed — only the count is capped.
    custom = dns._local_domains("corp.local, mynet, office.internal")
    assert custom == ["domain:corp.local", "domain:mynet", "domain:office.internal"]

    try:
        dns._local_domains(", ".join(f"zone{n}.lan" for n in range(dns.MAX_LOCAL_DOMAINS + 1)))
        raise AssertionError("expected the zone list to be refused")
    except dns.DnsOverVlessError as exc:
        assert exc.code == "local_domains_invalid"


def test_default_zones_are_local_by_definition_plus_vendor_zones():
    defaults = dns.DEFAULT_LOCAL_DOMAINS

    # Nothing in the default list is a delegated public zone except the vendor
    # domains, which the router resolves for itself.
    assert set(dns.LOCAL_ZONES) <= set(defaults)
    assert set(dns.PRIVATE_PTR_ZONES) <= set(defaults)
    assert set(dns.KEENETIC_ZONES) <= set(defaults)
    assert set(dns.NETCRAZE_ZONES) <= set(defaults)

    # 172.16/12 is rare at home and costs sixteen entries, so it is a preset.
    assert dns.PTR_172_ZONES[0] == "domain:16.172.in-addr.arpa"
    assert dns.PTR_172_ZONES[-1] == "domain:31.172.in-addr.arpa"
    assert not set(dns.PTR_172_ZONES) & set(defaults)
    assert dns.ZONE_PRESETS["ptr172"] == dns.PTR_172_ZONES


def test_vendor_presets_carry_every_booking_zone():
    # Checked by delegation, not by guesswork: a booking zone is the one whose
    # NS records point at the vendor's KeenDNS servers -- ndns*.knt9.xyz on the
    # Keenetic side, ndns*.omni.ru on the Netcraze one.  keenetic.io publishes
    # no NS of its own, but its SOA carries the same KeenDNS shape as the rest
    # (ns.<zone> / admin.ns.<zone>, timers 90 60 8640 60).
    for zone in ("keenetic.pro", "keenetic.name", "keenetic.link", "keenetic.io"):
        assert f"domain:{zone}" in dns.KEENETIC_ZONES
    for zone in ("netcraze.pro", "netcraze.io", "netcraze.link", "netcraze.club", "crazedns.ru"):
        assert f"domain:{zone}" in dns.NETCRAZE_ZONES

    # Brand domains parked at nic.ru or ClouDNS are not KeenDNS and have no
    # business being answered by the firmware resolver.
    for zone in ("keenetic.ru", "keenetic.com", "netcraze.ru", "netcraze.com", "netcraze.name"):
        assert f"domain:{zone}" not in dns.DEFAULT_LOCAL_DOMAINS


def test_status_offers_the_zone_presets(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert set(result["zone_presets"]) == {"local", "ptr", "ptr172", "keenetic", "netcraze"}
    assert result["zone_presets"]["keenetic"] == dns.KEENETIC_ZONES


def test_resolver_pointed_at_our_own_listener_is_refused():
    # 127.0.0.1:53 is this very service: the query would come straight back.
    for bad in ("127.0.0.1", "127.0.0.1:53"):
        with pytest.raises(dns.DnsOverVlessError) as excinfo:
            dns._parse_local_resolver(bad)
        assert excinfo.value.code == "local_resolver_loop"
        assert "зациклил" in str(excinfo.value)

    # ::1 never reaches the new rule: Python counts ::/8 as reserved, so the
    # older check refuses it first. Same outcome for the user, other sentence.
    with pytest.raises(dns.DnsOverVlessError):
        dns._parse_local_resolver("[::1]:53")

    # The firmware resolver sits on the same host but a different port, which is
    # exactly the address the hint tells people to use.
    assert dns._parse_local_resolver("127.0.0.1:41100") == {"address": "127.0.0.1", "port": 41100}
    # A resolver elsewhere in the network keeps working on port 53.
    assert dns._parse_local_resolver("192.168.1.1") == {"address": "192.168.1.1", "port": 53}


def test_own_address_probe_stays_permissive_when_it_cannot_run(monkeypatch):
    # Refusing a legitimate resolver would be worse than missing a loop.
    import socket as socket_module

    def _explode(*_args, **_kwargs):
        raise OSError("no sockets here")

    monkeypatch.setattr(socket_module, "socket", _explode)
    assert dns._parse_local_resolver("192.168.1.1") == {"address": "192.168.1.1", "port": 53}


def test_one_address_in_both_resolver_groups_is_refused(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    with pytest.raises(dns.DnsOverVlessError) as excinfo:
        dns.apply_action(
            "enable",
            configs_dir=str(configs),
            routing_file=str(routing_path),
            ui_state_dir=str(state),
            restart_xkeen=lambda *a, **k: None,
            local_resolver="192.168.1.1",
            local_domains="domain:lan",
            direct_resolver="192.168.1.1:5353",
            direct_domains="domain:example.com",
        )

    assert excinfo.value.code == "resolver_group_overlap"
    # The port differs, but read-back splits the groups by address alone.
    assert "192.168.1.1" in str(excinfo.value)


def test_field_hint_names_the_firmware_resolver_ports():
    # Адреса не угадываются, и подставляет их сама панель, но подсказка
    # обязана объяснять, что именно она нашла и чего стоит отказ.
    markup = compose_panel_template(Path("."))
    hint_start = markup.index('id="routing-dns-over-vless-firmware"')
    hint = markup[hint_start : hint_start + 1600]
    assert "127.0.0.1:41100" in hint
    assert "41101" in hint and "41102" in hint
    assert "router.lan" in hint

    # У собственного поля — своя подсказка про формат и граблю с портом 53.
    field_start = markup.index('for="routing-dns-over-vless-local"')
    field_hint = markup[field_start : field_start + 1600]
    assert "зациклил" in field_hint


def test_managed_jsonc_header_is_not_duplicated_on_rewrite(tmp_path: Path, monkeypatch):
    # On the router the header line had piled up: it is written on every enable, and the
    # previous one survived as an ordinary user comment.
    from services import xray_subscriptions as subs

    monkeypatch.setattr(subs, "jsonc_path_for", lambda path: str(path) + "c")
    monkeypatch.setattr(subs, "ensure_xray_jsonc_dir", lambda: None)

    _configs, routing_path, _state = _scenario_config(tmp_path)
    sidecar = Path(str(routing_path) + "c")
    routing = json.loads(routing_path.read_text(encoding="utf-8"))

    dns._write_routing_preserving_comments(str(routing_path), routing)
    header = "// DNS-over-VLESS managed by XKeen UI"
    assert sidecar.read_text(encoding="utf-8").count(header) == 1

    # A comment the user typed sits in the same slot as the header and must survive.
    sidecar.write_text(
        sidecar.read_text(encoding="utf-8").replace("{", "// не трогать этот блок\n{", 1),
        encoding="utf-8",
    )
    for _ in range(3):
        dns._write_routing_preserving_comments(str(routing_path), routing)

    text = sidecar.read_text(encoding="utf-8")
    assert text.count(header) == 1
    assert "// не трогать этот блок" in text


def test_managed_jsonc_header_already_duplicated_is_healed(tmp_path: Path, monkeypatch):
    from services import xray_subscriptions as subs

    monkeypatch.setattr(subs, "jsonc_path_for", lambda path: str(path) + "c")
    monkeypatch.setattr(subs, "ensure_xray_jsonc_dir", lambda: None)

    _configs, routing_path, _state = _scenario_config(tmp_path)
    sidecar = Path(str(routing_path) + "c")
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    header = "// DNS-over-VLESS managed by XKeen UI"

    # The state a router that ran the old code is already in.
    sidecar.write_text(
        header + "\n" + header + "\n" + json.dumps(routing, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    dns._write_routing_preserving_comments(str(routing_path), routing)

    assert sidecar.read_text(encoding="utf-8").count(header) == 1


def test_dns_outbound_stays_bare_until_the_other_record_types_are_let_through():
    assert dns._dns_outbound() == {"tag": dns.DNS_OUT_TAG, "protocol": "dns"}
    assert dns._dns_outbound("my_proxy_1") == {
        "tag": dns.DNS_OUT_TAG,
        "protocol": "dns",
        # A and AAAA go to the built-in DNS, everything else is handed on to
        # the destination of the connection -- and a client asking the router
        # itself aims at a private address that means nothing on the other side
        # of the tunnel, so the outbound rewrites it to the first DNS server.
        "settings": {
            "rewriteAddress": "8.8.8.8",
            "rules": [
                {"action": "hijack", "qType": dns.QTYPE_A},
                {"action": "hijack", "qType": dns.QTYPE_AAAA},
                {"action": "direct"},
            ],
        },
        # Without a route of their own those queries would leave the router in
        # the clear, so the pass-through always names one.
        "streamSettings": {"sockopt": {"dialerProxy": "my_proxy_1"}},
    }
    # A server on a port of its own carries that port into the rewrite.
    assert dns._dns_outbound("my_proxy_1", ["127.0.0.53:5353"])["settings"]["rewritePort"] == 5353


def test_pass_node_options_spell_out_the_selector_prefixes(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    # ``balancer_main`` selects by the prefix ``my_proxy``; a node has to be a
    # real outbound, so the prefix is expanded rather than offered as is.
    assert dns._pass_node_options(runtime, routing, ["balancer_main"]) == [
        "my_proxy_1",
        "my_proxy_2",
    ]
    assert dns._pass_node_options(runtime, routing, ["white_list_1"]) == ["white_list_1"]
    # No usable route to go on: every live proxy is offered instead of nothing.
    assert dns._pass_node_options(runtime, routing, []) == [
        "my_proxy_1",
        "my_proxy_2",
        "reserve_proxy_1",
        "white_list_1",
    ]


def test_pass_node_is_remembered_rather_than_recomputed(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    # First run has nothing stored: the first node of the route is taken.
    assert dns._pick_pass_node(None, None, runtime, routing, ["balancer_main"]) == "my_proxy_1"
    # A stored node keeps its place even though it is not the first one -- the
    # user reordering their own selector must not silently move the traffic.
    assert (
        dns._pick_pass_node(None, "my_proxy_2", runtime, routing, ["balancer_main"])
        == "my_proxy_2"
    )
    # A stored node that no longer exists falls back to the route.
    assert (
        dns._pick_pass_node(None, "gone_proxy", runtime, routing, ["balancer_main"])
        == "my_proxy_1"
    )
    # An explicit request wins, but only for a node the route can reach.
    assert (
        dns._pick_pass_node("my_proxy_2", "my_proxy_1", runtime, routing, ["balancer_main"])
        == "my_proxy_2"
    )
    try:
        dns._pick_pass_node("balancer_main", None, runtime, routing, ["balancer_main"])
        raise AssertionError("expected a balancer to be refused as a node")
    except dns.DnsOverVlessError as exc:
        assert exc.code == "pass_node_unavailable"


def test_enable_can_let_the_other_record_types_through(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        pass_non_ip=True,
        pass_non_ip_node="my_proxy_2",
    )

    fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    assert fragment["outbounds"] == [
        {
            "tag": dns.DNS_OUT_TAG,
            "protocol": "dns",
            "settings": {"nonIPQuery": "skip", "address": "8.8.8.8"},
            "streamSettings": {"sockopt": {"dialerProxy": "my_proxy_2"}},
        }
    ]
    # The listener stays plain: rewriting there would move the destination port
    # as well, and the capture rule below matches by port.
    assert fragment["inbounds"][0]["settings"] == {"network": "tcp,udp"}

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["pass_non_ip"] is True
    assert result["pass_non_ip_node"] == "my_proxy_2"
    assert result["pass_non_ip_options"] == ["my_proxy_1", "my_proxy_2"]
    # The pass-through is part of the config the panel wrote, so it must not
    # read back as somebody having edited the fragment by hand.
    assert result["tampered"] is False
    assert result["presence"]["fragment"] is True


def test_a_half_written_pass_through_reads_back_as_drift(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main")
    _write(routing_path, dns._build_enabled_routing(routing, target))
    fragment = dns._managed_fragment(pass_node="my_proxy_1")
    # ``nonIPQuery`` without a route of its own is not something this panel
    # writes: the skipped queries would leave in the clear.
    del fragment["outbounds"][0]["streamSettings"]
    _write(configs / dns.MANAGED_FRAGMENT, fragment)
    _write(state / dns.STATE_FILENAME, {"enabled": True, "pass_non_ip": True})
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["presence"]["fragment"] is False


def test_the_outbound_names_a_destination_only_with_the_pass_through():
    # An installation that never turned the pass-through on keeps exactly the
    # fragment it already has, so its config must not read back as edited.
    bare = dns._managed_fragment()
    assert "settings" not in bare["outbounds"][0]
    # The listener never rewrites: the destination port would move with it and
    # the capture rule matches by port.
    assert bare["inbounds"][0]["settings"] == {"network": "tcp,udp"}
    # The destination follows the DNS servers the user chose, not a constant.
    named = dns._managed_fragment(["1.1.1.1", "9.9.9.9"], pass_node="my_proxy_1")
    assert named["outbounds"][0]["settings"]["rewriteAddress"] == "1.1.1.1"
    assert named["inbounds"][0]["settings"] == {"network": "tcp,udp"}
    # A server written as a URL still yields a plain address to aim at.
    via_url = dns._managed_fragment(["https://1.1.1.1/dns-query"], pass_node="my_proxy_1")
    assert via_url["outbounds"][0]["settings"]["rewriteAddress"] == "1.1.1.1"


def test_the_pass_through_listener_reads_back_without_drift(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main")
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(
        configs / dns.MANAGED_FRAGMENT,
        dns._managed_fragment(["9.9.9.9"], pass_node="my_proxy_1"),
    )
    _write(state / dns.STATE_FILENAME, {"enabled": True, "pass_non_ip": True})
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["presence"]["fragment"] is True


def test_the_service_line_goes_on_with_the_feature_and_comes_off_with_it(
    tmp_path: Path, monkeypatch
):
    from services import xray_subscriptions as subs

    monkeypatch.setattr(subs, "jsonc_path_for", lambda path: str(path) + "c")
    monkeypatch.setattr(subs, "ensure_xray_jsonc_dir", lambda: None)

    _configs, routing_path, _state = _scenario_config(tmp_path)
    sidecar = Path(str(routing_path) + "c")
    routing = json.loads(routing_path.read_text(encoding="utf-8"))

    dns._write_routing_preserving_comments(str(routing_path), routing)
    assert sidecar.read_text(encoding="utf-8").count(dns.MANAGED_JSONC_HEADER) == 1

    sidecar.write_text(
        sidecar.read_text(encoding="utf-8").replace("{", "// правило для дома" + chr(10) + "{", 1),
        encoding="utf-8",
    )
    # Switching the feature off must take the line with it: left behind, the file
    # goes on claiming something that is no longer true.
    dns._write_routing_preserving_comments(str(routing_path), routing, managed=False)

    text = sidecar.read_text(encoding="utf-8")
    assert dns.MANAGED_JSONC_HEADER not in text
    # The user's own comment is not ours to remove.
    assert "// правило для дома" in text


def test_disable_writes_the_routing_without_the_service_line(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "proxy")
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(state / dns.STATE_FILENAME, {"enabled": True, "original_dns_override": False})

    seen: list[bool] = []
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_k: True)
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns,
        "_write_routing_preserving_comments",
        lambda path, obj, managed=True: seen.append(managed) or _write(Path(path), obj),
    )

    dns.apply_action(
        "disable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
    )

    assert seen == [False]


def test_the_guard_release_also_writes_without_the_service_line(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "proxy")
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(state / dns.STATE_FILENAME, {"enabled": True, "original_dns_override": False})

    seen: list[bool] = []
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns,
        "_write_routing_preserving_comments",
        lambda path, obj, managed=True: seen.append(managed) or _write(Path(path), obj),
    )

    dns._emergency_release(
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        reason="тест",
    )

    # The guard letting go is a switch-off like any other.
    assert seen == [False]


def test_an_exit_node_resolver_is_refused_until_it_is_declared_as_one():
    # The address people type here by mistake is their own home resolver, and
    # that belongs in the local-resolvers field instead.
    for address in ("127.0.0.53", "192.168.1.53"):
        try:
            dns.validate_upstreams([address])
            raise AssertionError(f"expected {address!r} to be refused")
        except dns.DnsOverVlessError as exc:
            assert exc.code == "upstreams_invalid"
        # Declared as living on the far side of the tunnel, the same address is
        # exactly what the user meant.
        assert dns.validate_upstreams([address], True) == [address]


def test_reading_back_an_exit_node_resolver_is_not_drift(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main")
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment([dns.DEFAULT_REMOTE_UPSTREAM]))
    _write(
        state / dns.STATE_FILENAME,
        {"enabled": True, "upstreams": [dns.DEFAULT_REMOTE_UPSTREAM], "upstreams_remote": True},
    )
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    # The panel wrote this address itself; refusing to read it back would
    # report its own config as edited by somebody else.
    assert result["presence"]["fragment"] is True
    assert result["upstreams"] == [dns.DEFAULT_REMOTE_UPSTREAM]
    assert result["upstreams_remote"] is True


def test_enable_keeps_the_exit_node_resolver_and_aims_the_pass_through_at_it(
    tmp_path: Path, monkeypatch
):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_k: _write(Path(path), obj))

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        upstreams=["127.0.0.53"],
        upstreams_remote=True,
        pass_non_ip=True,
    )

    fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    assert fragment["dns"]["servers"] == ["127.0.0.53"]
    # The skipped record types follow the same resolver rather than a public one.
    assert fragment["outbounds"][0]["settings"]["address"] == "127.0.0.53"


def test_the_switch_alone_does_not_smuggle_a_home_resolver_in(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    try:
        dns.apply_action(
            "enable",
            configs_dir=str(configs),
            routing_file=str(routing_path),
            ui_state_dir=str(state),
            restart_xkeen=lambda **_k: True,
            target_tag="balancer_main",
            upstreams=["192.168.1.53"],
            upstreams_remote=False,
        )
        raise AssertionError("expected a private address to be refused")
    except dns.DnsOverVlessError as exc:
        assert exc.code == "upstreams_invalid"


def test_a_dns_server_may_name_its_own_port():
    # A server on the default port stays a plain string, exactly as it has
    # always been written: an install configured earlier keeps its config
    # byte-identical instead of reading back as edited.
    assert dns._managed_fragment(["8.8.8.8"])["dns"]["servers"] == ["8.8.8.8"]
    # The default port said out loud is still the default: one written form
    # per server, so the read-back matches what was written.
    assert dns._managed_fragment(["8.8.8.8:53"])["dns"]["servers"] == ["8.8.8.8"]
    # A URL keeps its own transport's port and is not taken apart.
    assert dns._managed_fragment(["https://1.1.1.1/dns-query"])["dns"]["servers"] == [
        "https://1.1.1.1/dns-query"
    ]
    # A port can only be said in the object form.
    ported = dns._managed_fragment(["127.0.0.53:5353"], pass_node="my_proxy_1")
    assert ported["dns"]["servers"] == [{"address": "127.0.0.53", "port": 5353}]
    # And the pass-through aims at the same place, port included.
    settings = ported["outbounds"][0]["settings"]
    assert settings["rewriteAddress"] == "127.0.0.53"
    assert settings["rewritePort"] == 5353


def test_a_port_is_told_apart_from_the_colons_of_an_ipv6_address():
    assert dns._split_upstream("1.1.1.1") == ("1.1.1.1", 0)
    assert dns._split_upstream("127.0.0.53:5353") == ("127.0.0.53", 5353)
    assert dns._split_upstream("[::1]:5353") == ("::1", 5353)
    # An address full of colons and no brackets names no port.
    assert dns._split_upstream("2001:4860:4860::8888") == ("2001:4860:4860::8888", 0)
    assert dns.validate_upstreams(["[::1]:5353"], True) == ["[::1]:5353"]


def test_a_colon_without_a_number_after_it_is_reported_as_a_typo():
    for value, expected in (("1.1.1.1:", "после двоеточия"), ("1.1.1.1:99999", "недопустимый порт")):
        try:
            dns.validate_upstreams([value], True)
            raise AssertionError(f"expected {value!r} to be refused")
        except dns.DnsOverVlessError as exc:
            assert exc.code == "upstreams_invalid"
            assert expected in str(exc)


def test_the_capture_rule_never_widens_beyond_port_53(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main")

    def _capture_of(planned):
        rules = planned["routing"]["rules"]
        return next(item for item in rules if item.get("ruleTag") == dns.CAPTURE_RULE_TAG)

    # The rule matches by destination port and nothing else, so any port added
    # to it would drag every connection to that port into the DNS outbound --
    # a resolver on 443 would take the whole web with it.  The destination is
    # rewritten in the DNS outbound instead, after routing.
    assert _capture_of(dns._build_enabled_routing(routing, target))["port"] == "53"
    fragment = dns._managed_fragment(["127.0.0.53:5353"], pass_node="my_proxy_1")
    assert fragment["outbounds"][0]["settings"]["rewritePort"] == 5353
    assert _capture_of(dns._build_enabled_routing(routing, target))["port"] == "53"


def test_a_dns_server_with_a_port_reads_back_without_drift(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main")
    fragment = dns._managed_fragment(["127.0.0.53:5353"], pass_node="my_proxy_1")
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(configs / dns.MANAGED_FRAGMENT, fragment)
    _write(
        state / dns.STATE_FILENAME,
        {
            "enabled": True,
            "upstreams": ["127.0.0.53:5353"],
            "upstreams_remote": True,
            "pass_non_ip": True,
        },
    )
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["presence"]["fragment"] is True
    assert result["presence"]["capture_rule"] is True
    assert result["upstreams"] == ["127.0.0.53:5353"]


def test_changing_the_port_moves_the_rewrite_with_it(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns, "_write_routing_preserving_comments", lambda path, obj, **_k: _write(Path(path), obj)
    )

    def _enable(upstream):
        dns.apply_action(
            "enable",
            configs_dir=str(configs),
            routing_file=str(routing_path),
            ui_state_dir=str(state),
            restart_xkeen=lambda **_k: True,
            target_tag="balancer_main",
            upstreams=[upstream],
            upstreams_remote=True,
            pass_non_ip=True,
        )

    def _settings():
        fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
        return fragment["outbounds"][0]["settings"]

    _enable("127.0.0.53")
    assert _settings() == {"nonIPQuery": "skip", "address": "127.0.0.53"}

    # The same route, a new port: the rewrite has to follow, or the skipped
    # queries would keep going to the port the resolver has left.
    _enable("127.0.0.53:5353")
    assert _settings() == {"nonIPQuery": "skip", "address": "127.0.0.53", "port": 5353}

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )
    assert result["presence"]["fragment"] is True
    assert result["presence"]["capture_rule"] is True
    assert result["upstreams"] == ["127.0.0.53:5353"]


def test_no_resolver_with_a_domain_list_may_answer_anything_else():
    """The leak this pins was found on a live router.

    ``skipFallback`` reads backwards: ``false`` does not mean "let the query
    fall through when I stay silent", it means "Xray may also use me for names
    I do not match".  Such a server sits ahead of the public upstreams and
    answers direct, so it wins every query -- ``whoami.akamai.net``, a domain
    on nobody's list, came back from the bypass resolver's upstream, and every
    DNS leak test showed it instead of the tunnel.
    """
    local = dns._parse_local_resolvers("192.168.1.1")
    bypass = dns._parse_direct_resolvers("77.88.8.8, 77.88.8.1")
    fragment = dns._managed_fragment(
        ["8.8.8.8"],
        local,
        ["domain:lan", "domain:office.internal"],
        bypass,
        ["geosite:category-ru"],
    )
    scoped = [item for item in fragment["dns"]["servers"] if isinstance(item, dict)]

    assert scoped, "the fragment must still carry the resolvers themselves"
    assert all(item["skipFallback"] is True for item in scoped)
    # The public upstream has no domain list, so it stays the one server that
    # answers everything else -- and it is the only way out of the tunnel.
    assert fragment["dns"]["servers"][-1] == "8.8.8.8"
    # A silent resolver still has somewhere to fall through to; that is the
    # global flag, not the per-server one.
    assert fragment["dns"]["disableFallback"] is False


def test_turning_the_feature_off_keeps_what_it_was_set_to(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns, "_write_routing_preserving_comments", lambda path, obj, **_k: _write(Path(path), obj)
    )

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        upstreams=["9.9.9.9"],
        local_resolver="192.168.1.1",
        capture_clients=True,
        capture_macs=["10:f6:0a:a5:e7:9a"],
    )

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    dns.apply_action(
        "disable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
    )

    saved = json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    # Off means off -- and the guard reads exactly this flag.
    assert saved["enabled"] is False
    # ...but the next enable should offer what was set up, not a blank window.
    assert saved["upstreams"] == ["9.9.9.9"]
    assert saved["local_resolvers"] == ["192.168.1.1:53"]
    assert saved["capture_clients"] is True
    assert saved["capture_macs"] == ["10:f6:0a:a5:e7:9a"]
    assert saved["target"]["tag"]

    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    # Nothing of it is applied: the config is gone and the card says so.
    assert result["enabled"] is False
    assert result["can_disable"] is False
    assert result["capture_rule_state"] is None
    # The window still shows the remembered draft.
    assert result["upstreams"] == ["9.9.9.9"]
    assert result["capture_macs"] == ["10:f6:0a:a5:e7:9a"]


def test_the_probe_asks_for_the_record_type_it_was_given():
    """A probe that only ever asks for A cannot see the other types fail.

    The built-in DNS answers A and AAAA itself, so an A query says nothing
    about the node that carries MX, TXT and the rest.
    """
    packet = dns._dns_query_packet("example.com", dns.QTYPE_TXT, 0x1234)

    assert packet[:2] == b"\x12\x34"
    assert b"\x07example\x03com\x00" in packet
    # qtype TXT (16), class IN
    assert packet.endswith(b"\x00\x10\x00\x01")

    assert dns._dns_query_packet("example.com", dns.QTYPE_A, 0x1234).endswith(
        b"\x00\x01\x00\x01"
    )


def _moment(round_no: int = 1) -> float:
    """Now, plus that many guard rounds.

    Enabling the feature already stamps a check of its own, so a probe only
    happens again once the interval since it has passed.
    """
    return time.time() + round_no * (dns.PASS_PROBE_INTERVAL + 1)


def _pass_through_install(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    """A live install whose other record types ride ``my_proxy_1``."""
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns,
        "_write_routing_preserving_comments",
        lambda path, obj, **_kwargs: _write(Path(path), obj),
    )
    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        pass_non_ip=True,
        pass_non_ip_node="my_proxy_1",
    )
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    return configs, routing_path, state


def _quiet_other_types(monkeypatch) -> None:
    """A and AAAA still answer; everything else comes back empty."""

    def probe(
        domain: str = dns.PROBE_DOMAIN,
        timeout: float = 7.0,
        qtype: int = dns.QTYPE_A,
        accept_truncated: bool = False,
    ):
        if qtype == dns.QTYPE_A:
            return {"ok": True, "answers": 1}
        return {"ok": False, "error": "некорректный DNS-ответ (rcode=0, answers=0)", "answers": 0}

    monkeypatch.setattr(dns, "_dns_probe", probe)


def test_one_quiet_answer_is_watched_rather_than_acted_on(tmp_path: Path, monkeypatch):
    """A single empty answer must not restart the core.

    Switching nodes costs a restart of Xray, which drops every connection on
    the router; one missed probe is not worth that.
    """
    configs, routing_path, state = _pass_through_install(tmp_path, monkeypatch)
    _quiet_other_types(monkeypatch)
    restarts: list[str] = []

    result = dns.check_pass_non_ip(
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **kwargs: restarts.append(str(kwargs.get("source"))) or True,
        now=_moment(),
    )

    assert result["action"] == "watching"
    assert restarts == []
    fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    assert fragment["outbounds"][0]["streamSettings"]["sockopt"]["dialerProxy"] == "my_proxy_1"
    health = json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))["pass_non_ip_health"]
    assert health["ok"] is False
    assert health["fails"] == 1
    assert health["node"] == "my_proxy_1"


def test_the_other_record_types_move_to_the_next_node_when_theirs_stays_quiet(
    tmp_path: Path, monkeypatch
):
    """The whole point of the reserve: a dead node must not take MX and TXT with it."""
    configs, routing_path, state = _pass_through_install(tmp_path, monkeypatch)
    _quiet_other_types(monkeypatch)
    restarts: list[str] = []
    guard = {
        "configs_dir": str(configs),
        "routing_file": str(routing_path),
        "ui_state_dir": str(state),
        "restart_xkeen": lambda **kwargs: restarts.append(str(kwargs.get("source"))) or True,
    }

    dns.check_pass_non_ip(now=_moment(), **guard)
    result = dns.check_pass_non_ip(now=_moment(2), **guard)

    assert result["action"] == "switched"
    assert result["node"] == "my_proxy_2"
    assert restarts, "switching nodes has to reach the core"
    fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    assert fragment["outbounds"][0]["streamSettings"]["sockopt"]["dialerProxy"] == "my_proxy_2"
    saved = json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved["pass_non_ip_node"] == "my_proxy_2"
    health = saved["pass_non_ip_health"]
    assert health["node"] == "my_proxy_2"
    assert health["switched_from"] == "my_proxy_1"
    assert health["tried"] == ["my_proxy_1"]


def test_the_core_is_left_alone_once_every_node_has_had_its_turn(tmp_path: Path, monkeypatch):
    """When no node answers, the fault is not the node -- stop restarting."""
    configs, routing_path, state = _pass_through_install(tmp_path, monkeypatch)
    _quiet_other_types(monkeypatch)
    restarts: list[str] = []
    guard = {
        "configs_dir": str(configs),
        "routing_file": str(routing_path),
        "ui_state_dir": str(state),
        "restart_xkeen": lambda **kwargs: restarts.append(str(kwargs.get("source"))) or True,
    }

    actions = []
    for step in range(8):
        actions.append(
            dns.check_pass_non_ip(now=_moment(step + 1), **guard)["action"]
        )

    # my_proxy_1 and my_proxy_2 are the only nodes of the route, so exactly one
    # switch is possible; after that the guard only watches.
    assert actions.count("switched") == 1
    assert len(restarts) == 1
    assert actions[-1] == "exhausted"
    health = json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))["pass_non_ip_health"]
    assert health["exhausted"] is True
    assert health["tried"] == ["my_proxy_1", "my_proxy_2"]


def test_a_flapping_node_cannot_restart_the_core_over_and_over(tmp_path: Path, monkeypatch):
    """One switch per hour at most: each one drops every connection on the router."""
    configs, routing_path, state = _pass_through_install(tmp_path, monkeypatch)
    outbounds = json.loads((configs / "04_outbounds.json").read_text(encoding="utf-8"))
    outbounds["outbounds"].append({"tag": "my_proxy_3", "protocol": "vless"})
    _write(configs / "04_outbounds.json", outbounds)
    _quiet_other_types(monkeypatch)
    restarts: list[str] = []
    guard = {
        "configs_dir": str(configs),
        "routing_file": str(routing_path),
        "ui_state_dir": str(state),
        "restart_xkeen": lambda **kwargs: restarts.append(str(kwargs.get("source"))) or True,
    }

    dns.check_pass_non_ip(now=_moment(), **guard)
    dns.check_pass_non_ip(now=_moment(2), **guard)
    dns.check_pass_non_ip(now=_moment(3), **guard)
    result = dns.check_pass_non_ip(now=_moment(4), **guard)

    # my_proxy_3 is free and untried, but the hour since the last switch is not up.
    assert result["action"] == "waiting"
    assert len(restarts) == 1
    saved = json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved["pass_non_ip_node"] == "my_proxy_2"


def test_the_window_is_told_how_the_pass_through_is_doing(tmp_path: Path, monkeypatch):
    """A partial failure the user cannot see is a partial failure nobody fixes."""
    configs, routing_path, state = _pass_through_install(tmp_path, monkeypatch)
    _quiet_other_types(monkeypatch)
    guard = {
        "configs_dir": str(configs),
        "routing_file": str(routing_path),
        "ui_state_dir": str(state),
        "restart_xkeen": lambda **_k: True,
    }
    dns.check_pass_non_ip(now=_moment(), **guard)
    dns.check_pass_non_ip(now=_moment(2), **guard)

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    health = result["pass_non_ip_health"]
    assert health["ok"] is False
    assert health["node"] == "my_proxy_2"
    assert health["switched_from"] == "my_proxy_1"
    assert health["exhausted"] is False


def test_enabling_the_pass_through_checks_it_at_once(tmp_path: Path, monkeypatch):
    """Waiting ten minutes for the first verdict would leave the window mute.

    The user has just switched the pass-through on; whether it carries the
    other record types is exactly what they are looking at the window for.
    """
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns,
        "_write_routing_preserving_comments",
        lambda path, obj, **_kwargs: _write(Path(path), obj),
    )
    asked: list[int] = []

    def probe(
        domain: str = dns.PROBE_DOMAIN,
        timeout: float = 7.0,
        qtype: int = dns.QTYPE_A,
        accept_truncated: bool = False,
    ):
        asked.append(qtype)
        return {"ok": True, "answers": 1}

    monkeypatch.setattr(dns, "_dns_probe", probe)

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        pass_non_ip=True,
        pass_non_ip_node="my_proxy_1",
    )

    assert dns.QTYPE_TXT in asked
    health = json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))["pass_non_ip_health"]
    assert health["ok"] is True
    assert health["node"] == "my_proxy_1"


def test_a_clock_that_jumps_backwards_does_not_silence_the_check(tmp_path: Path, monkeypatch):
    """Keenetic boots without a real-time clock and NTP can be late.

    A stamp from the future would otherwise hold the check off for as long as
    the router's clock stayed behind it.
    """
    configs, routing_path, state = _pass_through_install(tmp_path, monkeypatch)
    _quiet_other_types(monkeypatch)

    result = dns.check_pass_non_ip(
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        now=time.time() - 7 * 24 * 3600,
    )

    assert result["action"] == "watching"


def test_a_truncated_answer_still_proves_the_pass_through_carries_the_query():
    """`TC=1` means the answer did not fit in one UDP packet, not that it failed.

    Measured on a live router: `TXT google.com` comes back truncated with no
    records, while the query itself plainly reached the far side.  Counting
    that as a failure would make the guard walk the whole route, restarting
    the core at every step, while nothing is broken.
    """
    truncated = {"rcode": 0, "answers": 0, "truncated": True}
    empty = {"rcode": 0, "answers": 0, "truncated": False}
    answered = {"rcode": 0, "answers": 2, "truncated": False}
    refused = {"rcode": 5, "answers": 0, "truncated": False}

    assert dns._probe_verdict(answered, accept_truncated=False) is True
    assert dns._probe_verdict(truncated, accept_truncated=True) is True
    # An empty answer is exactly the failure the pass-through probe looks for.
    assert dns._probe_verdict(empty, accept_truncated=True) is False
    assert dns._probe_verdict(refused, accept_truncated=True) is False
    # The plain A probe has no reason to accept a truncated answer.
    assert dns._probe_verdict(truncated, accept_truncated=False) is False


def test_the_pass_through_probe_asks_a_domain_whose_txt_fits_in_one_packet(monkeypatch):
    """Measured on the router: TXT of google.com and cloudflare.com is truncated.

    The probe forgives truncation anyway, but asking a domain whose answer fits
    keeps the check honest instead of resting on that leniency.
    """
    seen: Dict[str, Any] = {}

    def probe(domain=dns.PROBE_DOMAIN, timeout=7.0, qtype=dns.QTYPE_A, accept_truncated=False):
        seen.update(domain=domain, qtype=qtype, accept_truncated=accept_truncated)
        return {"ok": True, "answers": 2}

    monkeypatch.setattr(dns, "_dns_probe", probe)

    dns._pass_probe()

    assert seen["qtype"] == dns.QTYPE_TXT
    assert seen["accept_truncated"] is True
    assert seen["domain"] == "example.com"


def _proc_net(tmp_path: Path, **files: str) -> Path:
    """A stand-in ``/proc/net`` with the tables this check reads."""
    net = tmp_path / "proc" / "net"
    net.mkdir(parents=True)
    header_udp = (
        "   sl  local_address rem_address   st tx_queue rx_queue tr tm->when "
        "retrnsmt   uid  timeout inode ref pointer drops\n"
    )
    for name in ("udp", "udp6", "tcp", "tcp6"):
        (net / name).write_text(header_udp + files.get(name, ""), encoding="utf-8")
    return net.parent


def test_a_transparent_socket_does_not_count_as_the_port_being_held(tmp_path: Path):
    """Measured on a live router: Xray listens on ``::`` and keeps tproxy
    sockets bound to ``<external DNS>:53`` at the same time.  Those sockets
    belong to traffic passing through, not to anyone holding port 53, and the
    old ``bind(0.0.0.0, 53)`` check refused to start the feature because of them.
    """
    # 8.8.8.8:53, little-endian hex, as /proc/net/udp writes it
    proc = _proc_net(tmp_path, udp="  1: 08080808:0035 00000000:0000 07 0 0 0\n")

    assert dns._port_53_is_held(proc_dir=str(proc)) is False


def test_the_firmware_resolver_on_a_wildcard_address_counts_as_held(tmp_path: Path):
    """ndnproxy sits on 0.0.0.0:53 and :::53 -- that is the port being held."""
    proc = _proc_net(tmp_path, udp="  1: 00000000:0035 00000000:0000 07 0 0 0\n")
    assert dns._port_53_is_held(proc_dir=str(proc)) is True

    proc6 = _proc_net(
        tmp_path / "six",
        udp6="  1: 00000000000000000000000000000000:0035 00000000000000000000000000000000:0000 07 0 0 0\n",
    )
    assert dns._port_53_is_held(proc_dir=str(proc6)) is True


def test_the_wait_for_the_port_reads_the_tables_rather_than_binding(tmp_path: Path):
    """The wait must agree with reality: a pass-through socket is not a squatter."""
    passing = _proc_net(tmp_path, udp="  1: 08080808:0035 00000000:0000 07 0 0 0\n")
    assert dns._wait_for_port_53(should_be_free=True, timeout=0.3, proc_dir=str(passing)) is True

    firmware = _proc_net(tmp_path / "held", udp="  1: 00000000:0035 00000000:0000 07 0 0 0\n")
    # The firmware resolver really is on the port: the wait has to fail here.
    assert dns._wait_for_port_53(should_be_free=True, timeout=0.3, proc_dir=str(firmware)) is False
    # ...and the opposite wait is satisfied by exactly the same reading.
    assert dns._wait_for_port_53(should_be_free=False, timeout=0.3, proc_dir=str(firmware)) is True


def _runtime_with_marks(tmp_path: Path, marks: list[Any]) -> Dict[str, Any]:
    """A config whose proxies carry the given ``sockopt.mark`` values."""
    configs = tmp_path / "marks"
    configs.mkdir(parents=True)
    outbounds: list[Dict[str, Any]] = [{"tag": "block", "protocol": "blackhole"}]
    for index, mark in enumerate(marks, start=1):
        item: Dict[str, Any] = {"tag": f"proxy-{index}", "protocol": "vless"}
        if mark is not None:
            item["streamSettings"] = {"sockopt": {"mark": mark}}
        outbounds.append(item)
    _write(configs / "04_outbounds.json", {"outbounds": outbounds})
    return dns._collect_runtime(str(configs), {})


def test_the_dns_outbound_takes_the_mark_the_rest_of_the_config_uses(tmp_path: Path):
    """XKeen refuses to proxy Entware when any outbound lacks the mark.

    It checks every outbound of every config file, sparing only ``blackhole``
    and ``loopback`` -- so the DNS outbound has to carry the same mark as the
    rest, or Entware proxying is switched off for safety.
    """
    assert dns._service_mark(_runtime_with_marks(tmp_path, [255, 255, 255])) == 255


def test_a_config_without_marks_leaves_the_dns_outbound_as_it_was(tmp_path: Path):
    """Where nobody marks anything, adding a mark would route DNS somewhere new."""
    assert dns._service_mark(_runtime_with_marks(tmp_path / "none", [None, None])) is None


def test_marks_that_disagree_are_not_guessed_between(tmp_path: Path):
    """A wrong mark sends the service traffic into somebody else's policy --
    quieter and worse than the warning it would silence."""
    assert dns._service_mark(_runtime_with_marks(tmp_path / "mixed", [255, 1234])) is None
    # A proxy that simply lacks the mark does not veto the value the others agree on.
    assert dns._service_mark(_runtime_with_marks(tmp_path / "partial", [255, None, 255])) == 255


def test_the_written_fragment_carries_the_mark_of_the_install(tmp_path: Path, monkeypatch):
    """End to end: enabling on a marked config must not leave the odd one out."""
    configs, routing_path, state = _scenario_config(tmp_path)
    outbounds = json.loads((configs / "04_outbounds.json").read_text(encoding="utf-8"))
    for item in outbounds["outbounds"]:
        if item.get("protocol") in {"vless", "freedom"}:
            item["streamSettings"] = {"sockopt": {"mark": 255}}
    _write(configs / "04_outbounds.json", outbounds)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns,
        "_write_routing_preserving_comments",
        lambda path, obj, **_kwargs: _write(Path(path), obj),
    )

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
    )

    fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    assert fragment["outbounds"][0]["streamSettings"] == {"sockopt": {"mark": 255}}

    # ...and the panel still recognises its own work rather than crying drift.
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )
    assert result["tampered"] is False
    assert result["presence"]["fragment"] is True


def test_an_unmarked_install_still_gets_a_plain_dns_outbound(tmp_path: Path):
    """Nothing to copy means nothing to write: the fragment stays as before."""
    assert "streamSettings" not in dns._managed_fragment()["outbounds"][0]
    assert dns._managed_fragment(mark=255)["outbounds"][0]["streamSettings"] == {
        "sockopt": {"mark": 255}
    }


def _core_is_down(monkeypatch) -> None:
    """No core process at all -- what a config the core refuses looks like."""
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime())
    monkeypatch.setattr(dns, "_xray_binary", lambda: "/opt/sbin/xray")
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda **_k: True)
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns,
        "_write_routing_preserving_comments",
        lambda path, obj, **_kwargs: _write(Path(path), obj),
    )


def test_the_feature_can_be_switched_off_while_the_core_is_down(tmp_path: Path, monkeypatch):
    """A core that refuses to start must not lock the owner out.

    Any bad config brings Xray down, and the panel keyed every action to a
    running process -- so the one setting that could clear the bad config was
    refused precisely when it was needed.  Switching off is safe with the core
    down: it is what the guard does by itself once its restarts run out.
    """
    configs, routing_path, state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "proxy")
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(state / dns.STATE_FILENAME, {"enabled": True, "original_dns_override": False})
    _core_is_down(monkeypatch)

    dns.apply_action(
        "disable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
    )

    assert not (configs / dns.MANAGED_FRAGMENT).exists()
    assert json.loads((state / dns.STATE_FILENAME).read_text(encoding="utf-8"))["enabled"] is False


def test_switching_on_still_needs_a_core_that_runs(tmp_path: Path, monkeypatch):
    """Turning the feature on with no core is writing a config nobody reads."""
    configs, routing_path, state = _base_config(tmp_path)
    _core_is_down(monkeypatch)

    with pytest.raises(dns.DnsOverVlessError) as exc:
        dns.apply_action(
            "enable",
            configs_dir=str(configs),
            routing_file=str(routing_path),
            ui_state_dir=str(state),
            restart_xkeen=lambda **_k: True,
            target_tag="proxy",
        )

    assert exc.value.code == "xray_not_active"


def test_another_core_at_the_wheel_still_blocks_both_actions(tmp_path: Path, monkeypatch):
    """Mihomo running is a deliberate switch, not an outage.

    Its own DNS protection may hold port 53, and undoing the Xray setting from
    here would reach into it.  The guard releases that case by itself.
    """
    configs, routing_path, state = _base_config(tmp_path)
    _write(state / dns.STATE_FILENAME, {"enabled": True, "original_dns_override": False})
    _core_is_down(monkeypatch)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("mihomo",)))

    with pytest.raises(dns.DnsOverVlessError) as exc:
        dns.apply_action(
            "disable",
            configs_dir=str(configs),
            routing_file=str(routing_path),
            ui_state_dir=str(state),
            restart_xkeen=lambda **_k: True,
        )

    assert exc.value.code == "xray_not_active"


def test_both_engines_up_is_neither_xray_nor_no_core(tmp_path: Path, monkeypatch):
    """During a hand-off the panel neither guesses Xray nor unlocks "no core".

    XKeen is asked once the wait is over; silent, the action is refused with
    its own code instead of the "switch to Xray" or "Xray is down" texts.
    """
    from services import cores

    configs, routing_path, state = _base_config(tmp_path)
    _write(state / dns.STATE_FILENAME, {"enabled": True, "original_dns_override": False})
    _core_is_down(monkeypatch)
    monkeypatch.setenv("XKEEN_CORE_SETTLE_TIMEOUT_MS", "0")
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray", "mihomo")))

    def disable():
        return dns.apply_action(
            "disable",
            configs_dir=str(configs),
            routing_file=str(routing_path),
            ui_state_dir=str(state),
            restart_xkeen=lambda **_k: True,
        )

    monkeypatch.setattr(cores, "_xkeen_status_running_core", lambda: None)
    with pytest.raises(dns.DnsOverVlessError) as exc:
        disable()
    assert exc.value.code == "core_switching"

    monkeypatch.setattr(cores, "_xkeen_status_running_core", lambda: "mihomo")
    with pytest.raises(dns.DnsOverVlessError) as exc:
        disable()
    assert exc.value.code == "xray_not_active"


def test_the_repair_is_wired_into_startup_ahead_of_the_guard():
    """Where the repair is called from decides whether it helps at all.

    The owner who needs it is exactly the one who never opens the window, so
    the call cannot live in the status path.  It also has to run before the
    guard: with the fragment already corrected, the restart the guard attempts
    brings the core back up instead of ending in the release that switches the
    feature off.
    """
    text = Path("xkeen-ui/app_factory.py").read_text(encoding="utf-8")

    assert "migrate_managed_fragment(" in text
    assert text.index("migrate_managed_fragment(") < text.index("start_dns_guard(")


def test_the_fragment_on_disk_is_brought_to_the_new_form_without_the_core(tmp_path: Path):
    """The panel repairs its own fragment at startup, with the core down.

    A core updated to 26.9 refuses the old spelling and does not start at all,
    and with no running Xray the panel refuses every action -- so the owner can
    neither switch the feature off nor on.  The repair therefore has to happen
    on its own, without the core and without asking.
    """
    configs = tmp_path / "configs"
    configs.mkdir()
    fragment = dns._managed_fragment(pass_node="my_proxy_1", mark=255)
    outbound = fragment["outbounds"][0]
    outbound["proxySettings"] = {"tag": outbound["streamSettings"]["sockopt"].pop("dialerProxy")}
    _write(configs / dns.MANAGED_FRAGMENT, fragment)

    result = dns.migrate_managed_fragment(configs_dir=str(configs))

    assert result["action"] == "migrated"
    saved = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    assert saved == dns._managed_fragment(pass_node="my_proxy_1", mark=255)
    # The mark has to survive: an unmarked DNS outbound turns Entware proxying
    # off for the whole install.
    assert saved["outbounds"][0]["streamSettings"]["sockopt"]["mark"] == 255


def test_a_fragment_already_in_the_new_form_is_left_alone(tmp_path: Path):
    """Nothing to repair means nothing written: the file keeps its timestamp."""
    configs = tmp_path / "configs"
    configs.mkdir()
    path = configs / dns.MANAGED_FRAGMENT
    _write(path, dns._managed_fragment(pass_node="my_proxy_1", mark=255))
    before = path.stat().st_mtime_ns

    result = dns.migrate_managed_fragment(configs_dir=str(configs))

    assert result["action"] == "idle"
    assert path.stat().st_mtime_ns == before


def test_the_repair_keeps_the_only_common_dns_reachable_with_rule_dns(tmp_path: Path):
    path = tmp_path / dns.MANAGED_FRAGMENT
    binding = {"rule_tag": "work", "upstream": "1.1.1.1", "domains": ["domain:example.com"],
               "outbound_tag": "my_proxy_1"}
    fragment = dns._managed_fragment(["8.8.8.8"], rule_dns=[binding])
    fragment["dns"]["disableFallback"] = True
    _write(path, fragment)

    assert dns.migrate_managed_fragment(configs_dir=str(tmp_path))["action"] == "migrated"
    assert _fragment(tmp_path) == dns._managed_fragment(["8.8.8.8"], rule_dns=[binding])
    assert dns.migrate_managed_fragment(configs_dir=str(tmp_path))["action"] == "idle"


def test_the_repair_keeps_its_hands_off_somebody_elses_outbound(tmp_path: Path):
    """``proxySettings`` elsewhere is not this panel's to rewrite."""
    configs = tmp_path / "configs"
    configs.mkdir()
    path = configs / dns.MANAGED_FRAGMENT
    alien = {
        "outbounds": [
            {
                "tag": "someone-elses",
                "protocol": "vless",
                "proxySettings": {"tag": "my_proxy_1"},
            }
        ]
    }
    _write(path, alien)

    result = dns.migrate_managed_fragment(configs_dir=str(configs))

    assert result["action"] == "idle"
    assert json.loads(path.read_text(encoding="utf-8")) == alien


def test_a_missing_fragment_is_not_an_error(tmp_path: Path):
    """Most installs have no fragment at all -- the repair stays quiet."""
    configs = tmp_path / "configs"
    configs.mkdir()

    assert dns.migrate_managed_fragment(configs_dir=str(configs))["action"] == "absent"


def test_the_pass_through_route_is_written_as_a_dialer_proxy():
    """`proxySettings` is gone from the core; `dialerProxy` takes its place.

    Xray 26.9.9 refuses to build this outbound at all -- "the feature outbound
    `proxySettings` has been removed and migrated to
    `streamSettings.sockopt.dialerProxy`" -- while 26.6.27 and 26.7.28 already
    understand the new spelling.  So only the new one is written, and the mark
    keeps its place beside it instead of being replaced by the route.
    """
    outbound = dns._dns_outbound("my_proxy_1", ["8.8.8.8"], mark=255)

    assert "proxySettings" not in outbound
    assert outbound["streamSettings"]["sockopt"] == {
        "mark": 255,
        "dialerProxy": "my_proxy_1",
    }


def test_a_pass_through_without_a_mark_still_gets_its_route():
    """The route lives in ``sockopt`` now, so an unmarked install grows one."""
    outbound = dns._dns_outbound("my_proxy_1", ["8.8.8.8"])

    assert outbound["streamSettings"]["sockopt"] == {"dialerProxy": "my_proxy_1"}


def test_an_install_that_still_says_proxy_settings_reads_back_as_ours(
    tmp_path: Path, monkeypatch
):
    """A fragment written before the move must not read as somebody's edit.

    The panel refuses to touch a fragment it does not recognise, so misreading
    the old spelling would leave exactly the installs that need the fix unable
    to receive it.
    """
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main")
    _write(routing_path, dns._build_enabled_routing(routing, target))
    fragment = dns._managed_fragment(pass_node="my_proxy_1", mark=255)
    outbound = fragment["outbounds"][0]
    sockopt = outbound["streamSettings"]["sockopt"]
    outbound["proxySettings"] = {"tag": sockopt.pop("dialerProxy")}
    _write(configs / dns.MANAGED_FRAGMENT, fragment)
    _write(state / dns.STATE_FILENAME, {"enabled": True, "pass_non_ip": True})
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["presence"]["fragment"] is True
    assert result["tampered"] is False
    assert result["can_disable"] is True


def test_the_pass_through_is_written_in_the_form_the_core_understands():
    """`nonIPQuery` is deprecated: the core warns it "will be removed soon".

    The replacement is a rules list -- `hijack` sends A and AAAA to the built-in
    DNS, `direct` hands everything else on -- and it was measured to behave
    identically on Xray 26.7.28, the pass-through route included.
    """
    modern = dns._dns_outbound("my_proxy_1", ["8.8.8.8"], modern=True)["settings"]

    assert modern["rules"] == [
        {"action": "hijack", "qType": dns.QTYPE_A},
        {"action": "hijack", "qType": dns.QTYPE_AAAA},
        {"action": "direct"},
    ]
    assert modern["rewriteAddress"] == "8.8.8.8"
    # Nothing deprecated left in this form -- that is the whole point.
    assert "nonIPQuery" not in modern and "address" not in modern

    # A core that does not know the rules keeps the form it does know.
    legacy = dns._dns_outbound("my_proxy_1", ["8.8.8.8"], modern=False)["settings"]
    assert legacy == {"nonIPQuery": "skip", "address": "8.8.8.8"}


def test_a_resolver_on_another_port_keeps_its_port_in_both_forms():
    modern = dns._dns_outbound("my_proxy_1", ["127.0.0.53:5353"], modern=True)["settings"]
    assert modern["rewriteAddress"] == "127.0.0.53"
    assert modern["rewritePort"] == 5353

    legacy = dns._dns_outbound("my_proxy_1", ["127.0.0.53:5353"], modern=False)["settings"]
    assert legacy["address"] == "127.0.0.53"
    assert legacy["port"] == 5353


@pytest.mark.parametrize("modern", [True, False])
def test_both_forms_of_the_pass_through_read_back_as_ours(tmp_path: Path, monkeypatch, modern: bool):
    """An install written by an older panel keeps working after an update.

    The deprecated form stays readable: re-reading it as somebody's hand edit
    would make the panel refuse to disable its own configuration.
    """
    configs, routing_path, state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    target = dns._select_target(dns._collect_runtime(str(configs), routing), "balancer_main")
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(
        configs / dns.MANAGED_FRAGMENT,
        dns._managed_fragment(pass_node="my_proxy_1", modern=modern),
    )
    _write(state / dns.STATE_FILENAME, {"enabled": True, "pass_non_ip": True})
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["presence"]["fragment"] is True
    assert result["tampered"] is False
    # The point of recognising it: the panel can still switch its own work off.
    assert result["can_disable"] is True


def test_a_core_that_does_not_know_the_rules_gets_the_form_it_understands(
    tmp_path: Path, monkeypatch
):
    """Older XKeen builds ship older cores; the panel must not lock them out."""
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns,
        "_write_routing_preserving_comments",
        lambda path, obj, **_kwargs: _write(Path(path), obj),
    )
    monkeypatch.setattr(dns, "_core_supports_dns_rules", lambda: False)

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        pass_non_ip=True,
        pass_non_ip_node="my_proxy_1",
    )

    settings = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    settings = settings["outbounds"][0]["settings"]
    assert settings["nonIPQuery"] == "skip"
    assert "rules" not in settings


def _capture_state(tmp_path: Path, macs: list[str], **extra: Any) -> Path:
    state_dir = tmp_path / "state"
    state_dir.mkdir(exist_ok=True)
    (state_dir / "dns_over_vless.json").write_text(
        json.dumps(
            {"enabled": True, "capture_clients": True, "capture_macs": macs, **extra},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return state_dir


def _capture_report(*clients: Dict[str, Any]) -> Dict[str, Any]:
    macs = [item["mac"] for item in clients if item.get("captured")]
    return {
        "ok": True,
        "available": True,
        "clients": [dict(item) for item in clients],
        "capture": {"available": True, "present": True, "first": True, "macs": macs, "error": ""},
    }


def _laptop(**over: Any) -> Dict[str, Any]:
    # Устройство в политике доступа: правило панели для него и заводили.
    base = {"mac": "10:f6:0a:a5:e7:9a", "title": "Galaxy Book 3 Pro (мой)", "can_capture": True, "captured": True}
    return {**base, **over}


def _phone(**over: Any) -> Dict[str, Any]:
    # Из политики его вывели, и правило панели ему больше ничего не даёт.
    base = {"mac": "3c:38:24:5f:86:c4", "title": "Xiaomi-MIX-Flip", "can_capture": False, "captured": True}
    return {**base, **over}


def test_a_rule_left_over_from_a_policy_is_taken_away(tmp_path: Path, monkeypatch):
    state_dir = _capture_state(tmp_path, ["10:f6:0a:a5:e7:9a", "3c:38:24:5f:86:c4"])
    asked: list[list[str]] = []
    monkeypatch.setattr(
        dns.dns_client_capture, "ensure", lambda macs: asked.append(list(macs)) or {"ok": True, "changed": True}
    )
    report = _capture_report(_laptop(), _phone())

    dropped = dns.drop_stale_capture_macs(report, ui_state_dir=str(state_dir))

    assert [item["title"] for item in dropped] == ["Xiaomi-MIX-Flip"]
    # Firewall приводится к тому же, что записано: иначе окно снова покажет
    # одно, а роутер будет держать другое.
    assert asked == [["10:f6:0a:a5:e7:9a"]]
    saved = json.loads((state_dir / "dns_over_vless.json").read_text(encoding="utf-8"))
    assert saved["capture_macs"] == ["10:f6:0a:a5:e7:9a"]
    assert saved["capture_clients"] is True
    # И сам отчёт больше не говорит, что правило на устройстве есть.
    assert report["clients"][1]["captured"] is False
    assert report["capture"]["macs"] == ["10:f6:0a:a5:e7:9a"]


def test_the_last_rule_taken_away_turns_the_switch_off(tmp_path: Path, monkeypatch):
    state_dir = _capture_state(tmp_path, ["3c:38:24:5f:86:c4"])
    monkeypatch.setattr(dns.dns_client_capture, "ensure", lambda macs: {"ok": True, "changed": True})

    dropped = dns.drop_stale_capture_macs(_capture_report(_phone()), ui_state_dir=str(state_dir))

    assert len(dropped) == 1
    saved = json.loads((state_dir / "dns_over_vless.json").read_text(encoding="utf-8"))
    # Переключатель без единого устройства -- обещание, которого никто не
    # исполняет: цепочки в firewall при пустом списке не существует.
    assert saved["capture_macs"] == []
    assert saved["capture_clients"] is False


def test_a_device_the_report_says_nothing_about_keeps_its_rule(tmp_path: Path, monkeypatch):
    state_dir = _capture_state(tmp_path, ["aa:bb:cc:dd:ee:01"])
    monkeypatch.setattr(dns.dns_client_capture, "ensure", lambda macs: pytest.fail("трогать нечего"))

    # Прошивка про это устройство сейчас молчит -- о политике его мы ничего не
    # знаем, а снимать правило по незнанию хуже, чем оставить лишнее.
    assert dns.drop_stale_capture_macs(_capture_report(_laptop()), ui_state_dir=str(state_dir)) == []
    saved = json.loads((state_dir / "dns_over_vless.json").read_text(encoding="utf-8"))
    assert saved["capture_macs"] == ["aa:bb:cc:dd:ee:01"]


def test_an_unreadable_report_changes_nothing(tmp_path: Path, monkeypatch):
    state_dir = _capture_state(tmp_path, ["3c:38:24:5f:86:c4"])
    monkeypatch.setattr(dns.dns_client_capture, "ensure", lambda macs: pytest.fail("трогать нечего"))
    report = {"ok": False, "available": False, "clients": [], "error": "ndmc не найден"}

    assert dns.drop_stale_capture_macs(report, ui_state_dir=str(state_dir)) == []
    saved = json.loads((state_dir / "dns_over_vless.json").read_text(encoding="utf-8"))
    assert saved["capture_macs"] == ["3c:38:24:5f:86:c4"]


def test_a_firewall_that_refuses_leaves_the_choice_alone(tmp_path: Path, monkeypatch):
    state_dir = _capture_state(tmp_path, ["3c:38:24:5f:86:c4"])

    def _boom(_macs):
        raise dns.dns_client_capture.CaptureError("не удалось определить адреса роутера")

    monkeypatch.setattr(dns.dns_client_capture, "ensure", _boom)
    report = _capture_report(_phone())

    # Записать одно, а в firewall оставить другое -- ровно тот разъезд, ради
    # которого всё это и затевалось.
    assert dns.drop_stale_capture_macs(report, ui_state_dir=str(state_dir)) == []
    saved = json.loads((state_dir / "dns_over_vless.json").read_text(encoding="utf-8"))
    assert saved["capture_macs"] == ["3c:38:24:5f:86:c4"]
    assert report["clients"][0]["captured"] is True


def test_a_switched_off_capture_is_not_pruned(tmp_path: Path, monkeypatch):
    state_dir = _capture_state(tmp_path, ["3c:38:24:5f:86:c4"], capture_clients=False)
    monkeypatch.setattr(dns.dns_client_capture, "ensure", lambda macs: pytest.fail("трогать нечего"))

    # Переключатель выключен -- цепочки нет, снимать нечего, а список ждёт
    # своего часа: включат обратно, тогда и разберёмся.
    assert dns.drop_stale_capture_macs(_capture_report(_phone()), ui_state_dir=str(state_dir)) == []


def test_http_clients_report_names_the_rules_it_took_away(tmp_path: Path, monkeypatch):
    from routes.routing import dns_over_vless as dns_routes

    state_dir = _capture_state(tmp_path, ["10:f6:0a:a5:e7:9a", "3c:38:24:5f:86:c4"])
    monkeypatch.setattr(dns_routes, "client_report", lambda: _capture_report(_laptop(), _phone()))
    monkeypatch.setattr(dns.dns_client_capture, "ensure", lambda macs: {"ok": True, "changed": True})
    app = Flask(__name__)
    dns_routes.register_dns_over_vless_routes(
        app,
        xray_configs_dir=str(tmp_path / "configs"),
        routing_file=str(tmp_path / "routing.json"),
        ui_state_dir=str(state_dir),
        restart_xkeen=lambda **_kwargs: True,
    )

    client = app.test_client()
    background = client.get("/api/routing/dns-over-vless/clients?read_only=1").get_json()
    assert "capture_dropped" not in background
    assert background["clients"][1]["captured"] is True
    saved = json.loads((state_dir / "dns_over_vless.json").read_text(encoding="utf-8"))
    assert "3c:38:24:5f:86:c4" in saved["capture_macs"]

    payload = client.get("/api/routing/dns-over-vless/clients").get_json()

    # Окно узнаёт о снятом правиле из того же ответа, которым рисует список:
    # иначе оно вернуло бы правило обратно ближайшим применением.
    assert [item["title"] for item in payload["capture_dropped"]] == ["Xiaomi-MIX-Flip"]
    assert payload["clients"][1]["captured"] is False


def test_a_ticked_device_gets_its_rule_without_touching_the_protection(tmp_path: Path, monkeypatch):
    # Выбор устройств применяется сам по себе: включение защиты для этого
    # передёргивать не нужно -- меняются только правила firewall.
    state_dir = _capture_state(tmp_path, ["10:f6:0a:a5:e7:9a"])
    asked: list[list[str]] = []
    monkeypatch.setattr(
        dns.dns_client_capture, "ensure", lambda macs: asked.append(list(macs)) or {"ok": True, "changed": True}
    )

    result = dns.apply_client_capture(
        ui_state_dir=str(state_dir),
        capture_clients=True,
        capture_macs=["10:f6:0a:a5:e7:9a", "3c:38:24:5f:86:c4"],
    )

    assert result["ok"] is True
    assert result["applied"] is True
    assert result["added"] == ["3c:38:24:5f:86:c4"]
    assert result["removed"] == []
    assert asked == [["10:f6:0a:a5:e7:9a", "3c:38:24:5f:86:c4"]]
    saved = json.loads((state_dir / "dns_over_vless.json").read_text(encoding="utf-8"))
    assert saved["capture_macs"] == ["10:f6:0a:a5:e7:9a", "3c:38:24:5f:86:c4"]
    # Сама защита остаётся включённой -- её никто не трогал.
    assert saved["enabled"] is True


def test_a_firewall_that_refused_leaves_the_choice_alone(tmp_path: Path, monkeypatch):
    # Сохранённый выбор, которому не соответствует цепочка, -- ровно тот
    # разрыв, ради которого firewall правится первым.
    state_dir = _capture_state(tmp_path, ["10:f6:0a:a5:e7:9a"])

    def refuse(macs):
        raise dns.dns_client_capture.CaptureError("iptables не отвечает")

    monkeypatch.setattr(dns.dns_client_capture, "ensure", refuse)

    with pytest.raises(dns.DnsOverVlessError) as caught:
        dns.apply_client_capture(
            ui_state_dir=str(state_dir),
            capture_clients=True,
            capture_macs=["10:f6:0a:a5:e7:9a", "3c:38:24:5f:86:c4"],
        )

    assert caught.value.code == "capture_failed"
    saved = json.loads((state_dir / "dns_over_vless.json").read_text(encoding="utf-8"))
    assert saved["capture_macs"] == ["10:f6:0a:a5:e7:9a"]


def test_with_the_protection_off_the_choice_is_only_remembered(tmp_path: Path, monkeypatch):
    # Цепочки нет, ставить правила некуда -- выбор ждёт включения.
    state_dir = _capture_state(tmp_path, ["10:f6:0a:a5:e7:9a"], enabled=False)
    asked: list[list[str]] = []
    monkeypatch.setattr(dns.dns_client_capture, "ensure", lambda macs: asked.append(list(macs)))

    result = dns.apply_client_capture(
        ui_state_dir=str(state_dir),
        capture_clients=True,
        capture_macs=["10:f6:0a:a5:e7:9a", "3c:38:24:5f:86:c4"],
    )

    assert result["applied"] is False
    assert asked == []
    saved = json.loads((state_dir / "dns_over_vless.json").read_text(encoding="utf-8"))
    assert saved["capture_macs"] == ["10:f6:0a:a5:e7:9a", "3c:38:24:5f:86:c4"]


def test_an_unticked_device_loses_its_rule(tmp_path: Path, monkeypatch):
    state_dir = _capture_state(tmp_path, ["10:f6:0a:a5:e7:9a", "3c:38:24:5f:86:c4"])
    asked: list[list[str]] = []
    monkeypatch.setattr(
        dns.dns_client_capture, "ensure", lambda macs: asked.append(list(macs)) or {"ok": True, "changed": True}
    )

    result = dns.apply_client_capture(
        ui_state_dir=str(state_dir),
        capture_clients=True,
        capture_macs=["10:f6:0a:a5:e7:9a"],
    )

    assert result["removed"] == ["3c:38:24:5f:86:c4"]
    assert result["added"] == []
    assert asked == [["10:f6:0a:a5:e7:9a"]]


def test_the_last_device_unticked_turns_the_switch_off(tmp_path: Path, monkeypatch):
    # Переключатель без единого устройства обещает то, чего в firewall нет.
    state_dir = _capture_state(tmp_path, ["10:f6:0a:a5:e7:9a"])
    monkeypatch.setattr(dns.dns_client_capture, "ensure", lambda macs: {"ok": True, "changed": True})

    result = dns.apply_client_capture(ui_state_dir=str(state_dir), capture_clients=True, capture_macs=[])

    assert result["capture_clients"] is False
    saved = json.loads((state_dir / "dns_over_vless.json").read_text(encoding="utf-8"))
    assert saved["capture_clients"] is False
    assert saved["capture_macs"] == []


def test_status_names_the_firmware_resolvers(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    # Прошивки под тестами нет: подменяем поиск, а не файловую систему.
    monkeypatch.setattr(
        dns.firmware_resolvers, "discover", lambda *a, **kw: ["127.0.0.1:41100", "127.0.0.1:41101"]
    )

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["firmware_resolvers"] == ["127.0.0.1:41100", "127.0.0.1:41101"]


def test_status_survives_a_router_without_the_firmware_configs(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    # На машине разработчика /var/ndnproxy_*.conf нет — это не ошибка.
    assert result["firmware_resolvers"] == []


def test_enable_without_a_resolver_takes_the_firmware_one(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))
    monkeypatch.setattr(dns.firmware_resolvers, "discover", lambda *a, **kw: ["127.0.0.1:41100"])

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
    )

    saved = dns._load_state(str(state))
    assert saved["use_firmware_resolver"] is True
    assert saved["firmware_resolvers_applied"] == ["127.0.0.1:41100"]
    assert saved["local_resolvers"] == []


def test_enable_without_a_resolver_also_gets_a_non_empty_zone_list(tmp_path: Path, monkeypatch):
    """Критерий 2 спеки: включение без явного адреса должно и подставить
    резолвер прошивки, и создать правило ``xk_dns_over_vless_local`` с
    непустым списком зон. Карточка шлёт ``local_domains`` только в паре с
    ``local_resolver`` (dns_over_vless.js, ``dnsSettings()``), так что при
    автоподстановке зоны с карточки не приезжают вовсе — они обязаны
    взяться сами, из сохранённого состояния или из значения по умолчанию."""
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))
    monkeypatch.setattr(dns.firmware_resolvers, "discover", lambda *a, **kw: ["127.0.0.1:41100"])

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        # Ни local_resolver, ни local_domains не переданы — ровно то, что
        # шлёт карточка, когда поле резолвера пустое и его не трогали.
    )

    saved = dns._load_state(str(state))
    assert saved["firmware_resolvers_applied"] == ["127.0.0.1:41100"]
    assert saved["local_domains"] == dns.DEFAULT_LOCAL_DOMAINS

    fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    home = fragment["dns"]["servers"][0]
    assert home["address"] == "127.0.0.1"
    # Не только адрес резолвера — реальный, непустой список зон.
    assert home["domains"] == dns.DEFAULT_LOCAL_DOMAINS

    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    rules = routing["routing"]["rules"]
    local_rule = next((r for r in rules if r.get("ruleTag") == dns.LOCAL_RULE_TAG), None)
    assert local_rule is not None
    assert local_rule["ip"] == ["127.0.0.1/32"]


def test_enable_with_an_empty_field_keeps_no_resolver(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))
    monkeypatch.setattr(dns.firmware_resolvers, "discover", lambda *a, **kw: ["127.0.0.1:41100"])

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        # Пустая строка — это осознанный выбор пользователя, а не «не задано».
        local_resolver="",
    )

    saved = dns._load_state(str(state))
    assert saved["local_resolvers"] == []


def test_old_state_with_an_empty_list_still_gets_the_firmware_resolver(tmp_path: Path, monkeypatch):
    """Разовый переход для установок, настроенных прежней версией панели.

    До ``STATE_VERSION = 2`` окно отправляло поле локального резолвера всегда,
    даже пустым, поэтому пустой список в таком состоянии означает не отказ, а
    отсутствие выбора — и на живых роутерах он есть у каждой установки, где
    функцию хоть раз включали. Такой установке резолвер прошивки подставляется
    один раз, а версия состояния поднимается, чтобы больше это не повторялось.
    """
    configs, routing_path, state = _scenario_config(tmp_path)
    _write(state / dns.STATE_FILENAME, {"version": 1, "enabled": False, "local_resolvers": []})
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))
    monkeypatch.setattr(dns.firmware_resolvers, "discover", lambda *a, **kw: ["127.0.0.1:41100"])

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
    )

    saved = dns._load_state(str(state))
    assert saved["use_firmware_resolver"] is True
    assert saved["firmware_resolvers_applied"] == ["127.0.0.1:41100"]
    # Версия поднята — дальше решает записанная галочка, а не догадка о прошлом.
    assert saved["version"] == dns.STATE_VERSION

    fragment = json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))
    assert fragment["dns"]["servers"][0]["address"] == "127.0.0.1"


def test_reapply_does_not_wait_for_a_port_the_core_itself_holds(tmp_path: Path, monkeypatch):
    """Переприменение на уже работающей функции не ждёт освобождения порта 53.

    Переключатель прошивки к этому моменту давно выключен, а порт держит наш
    собственный Xray — ожидание «прошивка отдала порт» здесь не выполнится
    никогда. На живом роутере на этом молча ломались и самопочинка локального
    резолвера, и переключение узла для нестандартных записей: обе зовут
    ``apply_action("enable")`` поверх включённой функции.
    """
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    # Переключатель прошивки уже выключен: DNS у нас, а не у роутера.
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    # Порт занят — нашим же ядром.
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: False)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))
    monkeypatch.setattr(dns.firmware_resolvers, "discover", lambda *a, **kw: ["127.0.0.1:41100"])

    result = dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        local_resolver="127.0.0.1:41101",
    )

    assert result["ok"] is True
    assert dns._load_state(str(state))["local_resolvers"] == ["127.0.0.1:41101"]


def test_first_enable_still_fails_when_the_router_keeps_port_53(tmp_path: Path, monkeypatch):
    """А вот при первом включении ожидание остаётся: порт держит прошивка.

    Сторожевой тест к правке выше — она не должна превратиться в «никогда не
    проверять»: если роутер не отдал порт после выключения своего DNS, ядро
    не поднимется, и человек обязан увидеть отказ, а не тихую поломку.
    """
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    # Переключатель прошивки включён: порт 53 сейчас у роутера.
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: False)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))
    monkeypatch.setattr(dns.firmware_resolvers, "discover", lambda *a, **kw: ["127.0.0.1:41100"])

    with pytest.raises(dns.DnsOverVlessError) as excinfo:
        dns.apply_action(
            "enable",
            configs_dir=str(configs),
            routing_file=str(routing_path),
            ui_state_dir=str(state),
            restart_xkeen=lambda **_k: True,
            target_tag="balancer_main",
        )
    assert excinfo.value.code == "dns_port_busy"


def test_turning_the_feature_off_and_on_again_still_migrates(tmp_path: Path, monkeypatch):
    """Самый обычный путь: человек выключает функцию и включает снова.

    Выключение ничего не говорит о локальном резолвере, поэтому версию
    состояния оно поднимать не должно — иначе разовый переход пропал бы
    ровно у тех, кто пойдёт этим путём (а через него проходит каждый, кто
    хочет поменять настройки: при включённой функции поля заблокированы).
    """
    configs, routing_path, state = _scenario_config(tmp_path)
    _write(
        state / dns.STATE_FILENAME,
        {"version": 1, "enabled": True, "local_resolvers": [], "upstreams": ["8.8.8.8"]},
    )
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))
    monkeypatch.setattr(dns.firmware_resolvers, "discover", lambda *a, **kw: ["127.0.0.1:41100"])

    dns.apply_action(
        "disable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
    )
    after_off = dns._load_state(str(state))
    # Выключение версию не трогает: решения о резолвере в нём нет.
    assert after_off["version"] == 1

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
    )

    saved = dns._load_state(str(state))
    assert saved["use_firmware_resolver"] is True
    assert saved["firmware_resolvers_applied"] == ["127.0.0.1:41100"]
    assert saved["version"] == dns.STATE_VERSION


def test_an_empty_own_field_does_not_cancel_the_firmware_resolver(tmp_path: Path, monkeypatch):
    """Пустое поле своих резолверов — это «своих нет», а не отказ.

    Раньше оба решения жили в одном поле, и пустая строка выключала домашние
    имена целиком. Отказ переехал в галочку, и поле больше ничего не решает за прошивку.
    """
    configs, routing_path, state = _scenario_config(tmp_path)
    _write(state / dns.STATE_FILENAME, {"version": 1, "enabled": False, "local_resolvers": []})
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))
    monkeypatch.setattr(dns.firmware_resolvers, "discover", lambda *a, **kw: ["127.0.0.1:41100"])

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        local_resolver="",
    )

    saved = dns._load_state(str(state))
    assert saved["local_resolvers"] == []
    assert saved["use_firmware_resolver"] is True
    assert saved["firmware_resolvers_applied"] == ["127.0.0.1:41100"]
    assert saved["version"] == dns.STATE_VERSION


def test_enable_keeps_a_previously_cleared_resolver_empty(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    # Своих резолверов у человека нет, а от резолвера прошивки он отказался
    # галочкой. Ни то, ни другое не должно ожить само при следующем включении.
    _write(
        state / dns.STATE_FILENAME,
        {
            "version": dns.STATE_VERSION,
            "enabled": False,
            "use_firmware_resolver": False,
            "local_resolvers": [],
        },
    )
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj))
    monkeypatch.setattr(dns.firmware_resolvers, "discover", lambda *a, **kw: ["127.0.0.1:41100"])

    dns.apply_action(
        "enable",
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
        # Аргумент не передан вовсе — вызывающая сторона просто ничего не просила менять.
    )

    saved = dns._load_state(str(state))
    assert saved["local_resolvers"] == []
    assert saved["use_firmware_resolver"] is False
    assert saved["firmware_resolvers_applied"] == []


def _hosts_env(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _scenario_config(tmp_path)
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))
    monkeypatch.setattr(dns, "_stage_and_test", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(dns, "_wait_for_xray", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_wait_for_port_53", lambda *_a, **_k: True)
    monkeypatch.setattr(dns, "_dns_probe", lambda *_a, **_k: {"ok": True, "answers": 1})
    monkeypatch.setattr(dns, "_set_dns_override", lambda enabled: None)
    monkeypatch.setattr(
        dns, "_write_routing_preserving_comments", lambda path, obj, **_kwargs: _write(Path(path), obj)
    )
    common = dict(
        configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_k: True,
        target_tag="balancer_main",
    )
    return configs, routing_path, state, common


def _fragment(configs: Path) -> Dict[str, Any]:
    return json.loads((configs / dns.MANAGED_FRAGMENT).read_text(encoding="utf-8"))


def _status(configs: Path, routing_path: Path, state: Path, monkeypatch) -> Dict[str, Any]:
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    return dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )


M_YOUTUBE = {"full:m.youtube.com": "www.youtube.com"}


def _rule_dns_env(tmp_path, monkeypatch):
    configs, routing_path, state, common = _hosts_env(tmp_path, monkeypatch)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    routing["routing"]["rules"][:0] = [
        {"ruleTag": "stream", "domain": ["domain:kino.example"], "outboundTag": "my_proxy_1"},
        {"ruleTag": "work", "domain": ["full:portal.example"], "outboundTag": "my_proxy_2"},
    ]
    _write(routing_path, routing)
    monkeypatch.setattr(dns, "_core_supports_rule_dns", lambda: True, raising=False)
    return configs, routing_path, state, common, routing


def test_rule_dns_uses_external_and_builtin_geosite_lists(tmp_path, monkeypatch):
    configs, routing_path, state, common, routing = _rule_dns_env(tmp_path, monkeypatch)
    rule = routing["routing"]["rules"][0]
    domains = ["ext:geosite_v2fly.dat:anthropic", "geosite:google@cn", "full:kino.example"]
    rule["domain"] = domains
    _write(routing_path, routing)
    status = _status(configs, routing_path, state, monkeypatch)
    assert {"rule_tag": "stream", "domains": domains, "outbound_tag": "my_proxy_1"} in status["rule_dns_candidates"]
    dns.apply_action("enable", rule_dns=[{"rule_tag": "stream", "upstream": "1.1.1.1"}], **common)
    assert any(server.get("domains") == domains for server in _fragment(configs)["dns"]["servers"]
               if isinstance(server, dict))


def test_rule_dns_uses_the_outbound_of_each_rule_and_survives_disable(tmp_path, monkeypatch):
    configs, routing_path, state, common, original = _rule_dns_env(tmp_path, monkeypatch)
    outbound_path = configs / "04_outbounds.json"
    marked = json.loads(outbound_path.read_text(encoding="utf-8"))
    for outbound in marked["outbounds"]:
        if outbound["protocol"] != "loopback":
            outbound["streamSettings"] = {"sockopt": {"mark": 255}}
    _write(outbound_path, marked)
    bindings = [
        {"rule_tag": "work", "upstream": "https://1.1.1.1/dns-query"},
        {"rule_tag": "stream", "upstream": "10.66.0.53:5353, 127.0.0.53, 8.8.8.8"},
    ]
    dns.apply_action("enable", rule_dns=bindings, **common)

    servers = [server for server in _fragment(configs)["dns"]["servers"] if isinstance(server, dict) and server.get("tag")]
    assert [server["address"] for server in servers] == [
        "10.66.0.53", "127.0.0.53", "8.8.8.8", "https://1.1.1.1/dns-query",
    ]
    assert servers[0]["port"] == 5353
    assert [server["domains"] for server in servers] == [["domain:kino.example"]] * 3 + [["full:portal.example"]]
    assert all(server["skipFallback"] for server in servers)
    assert [server.get("finalQuery", False) for server in servers] == [False, False, True, True]
    assert len({server["tag"] for server in servers[:3]}) == 1
    rules = json.loads(routing_path.read_text(encoding="utf-8"))["routing"]["rules"]
    tags = {server["tag"] for server in servers}
    dns_targets = [rule["outboundTag"] for rule in rules if tags.intersection(rule.get("inboundTag", []))]
    outbounds = {outbound["tag"]: outbound for outbound in _fragment(configs)["outbounds"]}
    assert [outbounds[tag]["streamSettings"]["sockopt"]["dialerProxy"] for tag in dns_targets] == [
        "my_proxy_1", "my_proxy_2",
    ]
    assert all(outbounds[tag]["streamSettings"]["sockopt"]["mark"] == 255 for tag in dns_targets)
    status = _status(configs, routing_path, state, monkeypatch)
    assert status["enabled"] and not status["tampered"]
    assert {item["rule_tag"] for item in status["rule_dns_candidates"]} == {"work", "stream"}
    dns.apply_action("disable", **common)
    assert json.loads(routing_path.read_text(encoding="utf-8")) == original
    assert _status(configs, routing_path, state, monkeypatch)["rule_dns"] == bindings[::-1]
    dns.apply_action("enable", **common)
    assert [server["tag"] for server in _fragment(configs)["dns"]["servers"] if isinstance(server, dict) and server.get("tag")] == [s["tag"] for s in servers]


def test_rule_dns_rejects_a_rule_with_other_conditions_before_writing(tmp_path, monkeypatch):
    configs, routing_path, _state, common, routing = _rule_dns_env(tmp_path, monkeypatch)
    routing["routing"]["rules"][0]["port"] = "443"
    _write(routing_path, routing)
    with pytest.raises(dns.DnsOverVlessError) as error:
        dns.apply_action("enable", rule_dns=[{"rule_tag": "stream", "upstream": "1.1.1.1"}], **common)
    assert error.value.code == "rule_dns_invalid"
    assert json.loads(routing_path.read_text(encoding="utf-8")) == routing
    assert not (configs / dns.MANAGED_FRAGMENT).exists()


def test_rule_dns_keeps_a_saved_single_doh_url_with_a_comma(tmp_path, monkeypatch):
    configs, routing_path, state, common, routing = _rule_dns_env(tmp_path, monkeypatch)
    binding = {"rule_tag": "stream", "upstream": "https://1.1.1.1/dns-query?tags=a,b"}
    runtime = dns._collect_runtime(str(configs), routing)
    source = next(row for row in dns._rule_dns_candidates(runtime, routing) if row["rule_tag"] == "stream")
    dns._save_state(str(state), {"rule_dns": [{**source, **binding}]})

    dns.apply_action("enable", rule_dns=[binding], **common)

    servers = _fragment(configs)["dns"]["servers"]
    special = [server for server in servers if isinstance(server, dict) and server.get("tag")]
    assert [server["address"] for server in special] == [binding["upstream"]]
    status = _status(configs, routing_path, state, monkeypatch)
    assert status["enabled"] and not status["rule_dns_drift"]
    assert status["rule_dns"] == [binding]


def test_rule_dns_routing_save_updates_the_generated_pair_and_keeps_jsonc(tmp_path, monkeypatch):
    from routes.routing import config

    configs, routing_path, state, common, _routing = _rule_dns_env(tmp_path, monkeypatch)
    dns.apply_action("enable", rule_dns=[{"rule_tag": "stream", "upstream": "127.0.0.53, 1.1.1.1"}], **common)
    raw = routing_path.with_suffix(".jsonc")
    monkeypatch.setattr(config, "_paths_for_routing", lambda *_args: (str(routing_path), str(raw), ""))
    checked = []
    monkeypatch.setattr(config, "_run_xray_preflight", lambda **kwargs: checked.append(kwargs) or {"ok": True})
    monkeypatch.setattr("services.xray_subscriptions.jsonc_path_for", lambda path: str(path) + "c")
    monkeypatch.setattr("services.xray_subscriptions.ensure_xray_jsonc_dir", lambda: None)
    app = Flask(__name__)
    config.register_config_routes(
        app,
        routing_file=str(routing_path),
        routing_file_raw=str(raw),
        xray_configs_dir=str(configs),
        xray_configs_dir_real=str(configs),
        backup_dir="",
        backup_dir_real="",
        load_json=lambda *_args, **_kwargs: None,
        strip_json_comments_text=dns.strip_json_comments_text,
        restart_xkeen=lambda **_kwargs: True,
        ui_state_dir=str(state),
    )
    proposed = json.loads(routing_path.read_text(encoding="utf-8"))
    source = next(rule for rule in proposed["routing"]["rules"] if rule.get("ruleTag") == "stream")
    source["outboundTag"] = "my_proxy_2"
    source["domain"] = ["full:cdn.kino.example"]
    proposed["routing"]["rules"].insert(0, {"ruleTag": "dns-ip", "ip": ["1.1.1.1"], "outboundTag": "direct"})
    client = app.test_client()
    response = client.post("/api/routing?restart=0", data="// Комментарий владельца\n" + json.dumps(proposed))
    assert response.status_code == 200
    assert checked[0]["extra_fragments"][dns.MANAGED_FRAGMENT] == _fragment(configs)
    applied = json.loads(routing_path.read_text(encoding="utf-8"))
    tag = next(server["tag"] for server in _fragment(configs)["dns"]["servers"] if isinstance(server, dict) and server.get("tag"))
    servers = _fragment(configs)["dns"]["servers"]
    bound_servers = [server for server in servers if isinstance(server, dict) and server.get("tag") == tag]
    assert [server["address"] for server in bound_servers] == ["127.0.0.53", "1.1.1.1"]
    assert all(server["domains"] == ["full:cdn.kino.example"] for server in bound_servers)
    assert _status(configs, routing_path, state, monkeypatch)["enabled"]
    assert applied["routing"]["rules"][0]["ruleTag"] == tag
    target = next(rule for rule in applied["routing"]["rules"] if rule.get("ruleTag") == tag)["outboundTag"]
    bound = next(outbound for outbound in _fragment(configs)["outbounds"] if outbound["tag"] == target)
    assert bound["streamSettings"]["sockopt"]["dialerProxy"] == "my_proxy_2"
    assert "Комментарий владельца" in raw.read_text(encoding="utf-8-sig")
    assert dns._load_state(str(state))["rule_dns"][0]["domains"] == ["full:cdn.kino.example"]

    applied["routing"]["rules"] = [rule for rule in applied["routing"]["rules"] if rule.get("ruleTag") != "stream"]
    response = client.post("/api/routing?restart=0", data=json.dumps(applied))
    assert response.status_code == 409
    assert response.get_json()["code"] == "rule_dns_invalid"
    assert len(checked) == 1

    changed = json.loads(routing_path.read_text(encoding="utf-8"))
    next(rule for rule in changed["routing"]["rules"] if rule.get("ruleTag") == "stream")["outboundTag"] = "my_proxy_1"
    paths = [routing_path, raw, configs / dns.MANAGED_FRAGMENT, Path(dns._state_path(str(state)))]
    before = [path.read_bytes() for path in paths]
    monkeypatch.setattr(dns, "_save_state", lambda *_args: (_ for _ in ()).throw(OSError("test write failure")))
    response = client.post("/api/routing?restart=0", data=json.dumps(changed))
    assert response.status_code == 500
    assert [path.read_bytes() for path in paths] == before


def test_rule_dns_rejects_subscription_change_that_removes_the_pinned_outbound(tmp_path, monkeypatch):
    from services import xray_subscriptions as subscriptions

    configs, routing_path, state, common, _routing = _rule_dns_env(tmp_path, monkeypatch)
    dns.apply_action("enable", rule_dns=[{"rule_tag": "stream", "upstream": "1.1.1.1"}], **common)
    outbounds = configs / "04_outbounds.json"
    guard = dns.xray_transactions.MemoryGuard(paths=[str(outbounds)])
    original = json.loads(outbounds.read_text(encoding="utf-8"))
    changed = {"outbounds": [item for item in original["outbounds"] if item["tag"] != "my_proxy_1"]}
    _write(outbounds, changed)
    with pytest.raises(subscriptions.SubscriptionConfigRejected, match="stream"):
        subscriptions._follow_dns_route(str(state), str(configs), routing_path.name, guard=guard)
    assert json.loads(outbounds.read_text(encoding="utf-8")) == original


def test_rule_dns_rejects_replacing_the_pinned_proxy_with_freedom(tmp_path, monkeypatch):
    configs, _routing, state, common, _original = _rule_dns_env(tmp_path, monkeypatch)
    dns.apply_action("enable", rule_dns=[{"rule_tag": "stream", "upstream": "1.1.1.1"}], **common)
    path = configs / "04_outbounds.json"
    changed = json.loads(path.read_text(encoding="utf-8"))
    next(item for item in changed["outbounds"] if item["tag"] == "my_proxy_1")["protocol"] = "freedom"
    with pytest.raises(dns.DnsOverVlessError, match="my_proxy_1"):
        dns.validate_rule_dns_outbound_save(str(configs), str(state), str(path), changed)


def test_rule_dns_snapshot_restore_updates_the_binding_with_its_source(tmp_path, monkeypatch):
    from routes.backups import create_backups_blueprint

    configs, routing_path, state, common, _original = _rule_dns_env(tmp_path, monkeypatch)
    rows = [{"rule_tag": "stream", "upstream": "1.1.1.1"}]
    dns.apply_action("enable", rule_dns=rows, **common)
    backups = tmp_path / "backups"
    backups.mkdir()
    raw_path = routing_path.with_suffix(".jsonc")
    monkeypatch.setattr("routes.backups.jsonc_path_for", lambda _path: str(raw_path))
    (backups / routing_path.name).write_bytes(routing_path.read_bytes())
    changed = json.loads(routing_path.read_text(encoding="utf-8"))
    next(rule for rule in changed["routing"]["rules"] if rule.get("ruleTag") == "stream")["outboundTag"] = "my_proxy_2"
    plan = dns.plan_rule_dns_routing_save(str(configs), str(routing_path), str(state), changed)
    dns.write_rule_dns_routing_save(plan, str(configs), str(routing_path), str(raw_path), str(state), json.dumps(changed))
    app = Flask(__name__)
    app.register_blueprint(create_backups_blueprint(
        str(backups), str(routing_path), str(raw_path), str(configs / "03_inbounds.json"),
        str(configs / "04_outbounds.json"), dns._read_json, dns._atomic_write_json,
        lambda: [], lambda _filename: "", lambda _path: (None, None),
        dns.strip_json_comments_text, lambda **_kwargs: True, ui_state_dir=str(state),
    ))
    response = app.test_client().post("/api/xray/snapshots/restore", json={"name": routing_path.name, "restart": False})
    assert response.status_code == 200
    assert dns._load_state(str(state))["rule_dns"][0]["outbound_tag"] == "my_proxy_1"
    assert _fragment(configs)["outbounds"][-1]["streamSettings"]["sockopt"]["dialerProxy"] == "my_proxy_1"


def test_static_hosts_reach_the_fragment_and_are_not_drift(tmp_path: Path, monkeypatch):
    """m.youtube.com отдаётся адресами www, а SNI остаётся своим: секция dns
    из разных файлов не сливается, так что hosts живут в нашем фрагменте."""

    configs, routing_path, state, common = _hosts_env(tmp_path, monkeypatch)
    dns.apply_action("enable", hosts=M_YOUTUBE, **common)

    assert _fragment(configs)["dns"]["hosts"] == M_YOUTUBE
    result = _status(configs, routing_path, state, monkeypatch)
    assert result["enabled"] is True
    assert result["tampered"] is False
    assert result["hosts"] == M_YOUTUBE


def test_static_hosts_survive_a_rebuild_that_does_not_mention_them(tmp_path: Path, monkeypatch):
    configs, _routing_path, _state, common = _hosts_env(tmp_path, monkeypatch)
    dns.apply_action("enable", hosts=M_YOUTUBE, **common)
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    dns.apply_action("enable", upstreams=["1.1.1.1", "9.9.9.9"], **common)

    fragment = _fragment(configs)
    assert fragment["dns"]["hosts"] == M_YOUTUBE
    assert fragment["dns"]["servers"][-2:] == ["1.1.1.1", "9.9.9.9"]


def test_hosts_added_to_the_file_by_hand_are_kept_and_the_feature_stays_manageable(
    tmp_path: Path, monkeypatch
):
    configs, routing_path, state, common = _hosts_env(tmp_path, monkeypatch)
    dns.apply_action("enable", **common)
    fragment = _fragment(configs)
    assert "hosts" not in fragment["dns"]
    fragment["dns"]["hosts"] = {"full:m.youtube.com": ["www.youtube.com"]}
    _write(configs / dns.MANAGED_FRAGMENT, fragment)

    result = _status(configs, routing_path, state, monkeypatch)
    assert result["tampered"] is False
    assert result["hosts"] == {"full:m.youtube.com": ["www.youtube.com"]}

    dns.apply_action("enable", upstreams=["1.1.1.1"], **common)
    assert _fragment(configs)["dns"]["hosts"] == {"full:m.youtube.com": ["www.youtube.com"]}

    dns.apply_action("disable", **common)
    assert not (configs / dns.MANAGED_FRAGMENT).exists()


def test_static_hosts_come_back_after_disable_and_enable(tmp_path: Path, monkeypatch):
    configs, routing_path, state, common = _hosts_env(tmp_path, monkeypatch)
    dns.apply_action("enable", hosts=M_YOUTUBE, **common)
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))
    dns.apply_action("disable", **common)
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (False, "test"))

    dns.apply_action("enable", **common)
    assert _fragment(configs)["dns"]["hosts"] == M_YOUTUBE


def test_an_empty_hosts_request_removes_them(tmp_path: Path, monkeypatch):
    configs, _routing_path, _state, common = _hosts_env(tmp_path, monkeypatch)
    dns.apply_action("enable", hosts=M_YOUTUBE, **common)
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    dns.apply_action("enable", hosts={}, **common)
    assert "hosts" not in _fragment(configs)["dns"]


def test_a_fragment_without_hosts_is_unchanged():
    assert "hosts" not in dns._managed_fragment(["8.8.8.8"])["dns"]
    assert "hosts" not in dns._managed_fragment(["8.8.8.8"], hosts={})["dns"]


@pytest.mark.parametrize(
    "value",
    [
        ["full:m.youtube.com"],
        {"": "www.youtube.com"},
        {"full:m.youtube.com": ""},
        {"full:m.youtube.com": []},
        {"full:m.youtube.com": "www youtube.com"},
        {"full:m.youtube.com": 42},
        {f"full:h{i}.example": "1.2.3.4" for i in range(dns.MAX_HOSTS + 1)},
    ],
)
def test_malformed_hosts_are_refused(value):
    with pytest.raises(dns.DnsOverVlessError) as exc:
        dns._hosts(value)
    assert exc.value.code == "hosts_invalid"


def test_hosts_the_panel_could_not_write_read_as_drift(tmp_path: Path, monkeypatch):
    configs, routing_path, state, common = _hosts_env(tmp_path, monkeypatch)
    dns.apply_action("enable", **common)
    fragment = _fragment(configs)
    fragment["dns"]["hosts"] = {"full:m.youtube.com": 42}
    _write(configs / dns.MANAGED_FRAGMENT, fragment)

    assert _status(configs, routing_path, state, monkeypatch)["tampered"] is True


def test_http_contract_forwards_hosts(tmp_path: Path, monkeypatch):
    from routes.routing import dns_over_vless as dns_routes

    configs, routing_path, state = _scenario_config(tmp_path)
    seen: Dict[str, Any] = {}

    def fake_apply(action, **kwargs):
        seen.update(kwargs)
        return {"ok": True, "action": action}

    monkeypatch.setattr(dns_routes, "apply_action", fake_apply)
    app = Flask(__name__)
    app.config["WTF_CSRF_ENABLED"] = False
    dns_routes.register_dns_over_vless_routes(
        app,
        xray_configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_kwargs: True,
    )

    client = app.test_client()
    response = client.post("/api/routing/dns-over-vless", json={"action": "enable", "hosts": M_YOUTUBE})
    assert response.status_code == 200
    assert seen["hosts"] == M_YOUTUBE

    # Omitted means "keep what is there", not "wipe".
    client.post("/api/routing/dns-over-vless", json={"action": "enable"})
    assert seen["hosts"] is None


def test_window_text_form_of_hosts_is_parsed_line_by_line():
    text = (
        "m.youtube.com = www.youtube.com\n"
        "\n"
        "# комментарий\n"
        "domain:example.org = 1.2.3.4, 5.6.7.8\n"
    )
    assert dns._hosts(text) == {
        "m.youtube.com": "www.youtube.com",
        "domain:example.org": ["1.2.3.4", "5.6.7.8"],
    }
    assert dns._hosts("  \n# пусто\n") == {}


@pytest.mark.parametrize(
    "text, line",
    [
        ("m.youtube.com www.youtube.com", 1),
        ("a.example = 1.1.1.1\n = 2.2.2.2", 2),
        ("a.example = 1.1.1.1\nb.example =", 2),
        ("a.example = 1.1.1.1\na.example = 2.2.2.2", 2),
    ],
)
def test_bad_lines_of_hosts_name_their_number(text, line):
    with pytest.raises(dns.DnsOverVlessError) as exc:
        dns._hosts(text)
    assert exc.value.code == "hosts_invalid"
    assert f"Строка {line}" in str(exc.value)


def test_window_text_reaches_the_fragment(tmp_path: Path, monkeypatch):
    configs, _routing_path, _state, common = _hosts_env(tmp_path, monkeypatch)
    dns.apply_action("enable", hosts="m.youtube.com = www.youtube.com", **common)
    assert _fragment(configs)["dns"]["hosts"] == {"m.youtube.com": "www.youtube.com"}


def test_window_has_the_optional_hosts_zone():
    template = compose_panel_template(Path(__file__).resolve().parents[1])
    zone = template.split('data-zone="hosts"', 1)[1].split("</details>\n            <details", 1)[0]
    assert 'id="routing-dns-over-vless-hosts"' in zone
    # Переключатель в заголовке, как у прочих типов записей; кнопки,
    # стирающей список, больше нет.
    head = zone.split("</summary>", 1)[0]
    assert 'id="routing-dns-over-vless-hosts-on"' in head
    assert "routing-dns-over-vless-hosts-clear" not in template
    # Необязательная секция: без плашки «обязательно».
    assert 'data-required' not in template.split('data-zone="hosts"', 1)[0].rsplit("<details", 1)[1]
    assert "xk-dns-zone-req" not in zone.split("</summary>", 1)[0]


def test_switching_hosts_off_keeps_the_list_out_of_the_config(tmp_path: Path, monkeypatch):
    configs, routing_path, state, common = _hosts_env(tmp_path, monkeypatch)
    dns.apply_action("enable", hosts=M_YOUTUBE, hosts_enabled=True, **common)
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    # Окно шлёт и список, и выключенный переключатель.
    dns.apply_action("enable", hosts="full:m.youtube.com = www.youtube.com", hosts_enabled=False, **common)

    assert "hosts" not in _fragment(configs)["dns"]
    result = _status(configs, routing_path, state, monkeypatch)
    assert result["tampered"] is False
    assert result["hosts_enabled"] is False
    assert result["hosts"] == M_YOUTUBE


def test_hosts_set_aside_survive_a_rebuild_and_come_back(tmp_path: Path, monkeypatch):
    configs, routing_path, state, common = _hosts_env(tmp_path, monkeypatch)
    dns.apply_action("enable", hosts=M_YOUTUBE, hosts_enabled=False, **common)
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    # Пересборка без упоминания подмены не теряет отложенный список.
    dns.apply_action("enable", upstreams=["1.1.1.1"], **common)
    assert "hosts" not in _fragment(configs)["dns"]
    assert _status(configs, routing_path, state, monkeypatch)["hosts"] == M_YOUTUBE

    dns.apply_action("enable", hosts_enabled=True, **common)
    assert _fragment(configs)["dns"]["hosts"] == M_YOUTUBE


def test_state_from_before_the_switch_keeps_hosts_in_force(tmp_path: Path, monkeypatch):
    configs, routing_path, state, common = _hosts_env(tmp_path, monkeypatch)
    dns._save_state(str(state), {"version": dns.STATE_VERSION, "hosts": M_YOUTUBE})

    dns.apply_action("enable", **common)

    assert _fragment(configs)["dns"]["hosts"] == M_YOUTUBE
    assert _status(configs, routing_path, state, monkeypatch)["hosts_enabled"] is True


def test_hosts_written_into_the_file_by_hand_read_as_switched_on(tmp_path: Path, monkeypatch):
    configs, routing_path, state, common = _hosts_env(tmp_path, monkeypatch)
    dns.apply_action("enable", hosts=M_YOUTUBE, hosts_enabled=False, **common)
    fragment = _fragment(configs)
    fragment["dns"]["hosts"] = {"m.youtube.com": "www.youtube.com"}
    _write(configs / dns.MANAGED_FRAGMENT, fragment)

    result = _status(configs, routing_path, state, monkeypatch)
    assert result["tampered"] is False
    assert result["hosts_enabled"] is True
    assert result["hosts"] == {"m.youtube.com": "www.youtube.com"}


def test_http_contract_forwards_the_hosts_switch(tmp_path: Path, monkeypatch):
    from routes.routing import dns_over_vless as dns_routes

    configs, routing_path, state = _scenario_config(tmp_path)
    seen: Dict[str, Any] = {}

    def fake_apply(action, **kwargs):
        seen.update(kwargs)
        return {"ok": True, "action": action}

    monkeypatch.setattr(dns_routes, "apply_action", fake_apply)
    app = Flask(__name__)
    dns_routes.register_dns_over_vless_routes(
        app,
        xray_configs_dir=str(configs),
        routing_file=str(routing_path),
        ui_state_dir=str(state),
        restart_xkeen=lambda **_kwargs: True,
    )
    client = app.test_client()
    client.post("/api/routing/dns-over-vless", json={"action": "enable", "hosts_enabled": False})
    assert seen["hosts_enabled"] is False
    client.post("/api/routing/dns-over-vless", json={"action": "enable"})
    assert seen["hosts_enabled"] is None


def test_the_last_section_of_a_kind_wins_as_in_the_core(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    _write(configs / "07_observatory.json", {"burstObservatory": {"subjectSelector": ["my_proxy"]}})
    _write(configs / "09_x.json", {"burstObservatory": {"subjectSelector": ["reserve_proxy"]}})
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    # The merged config keeps only the later section, so my_proxy_* are not probed.
    assert runtime["observatory_kind"] == "burstObservatory"
    assert runtime["observatory_selectors"] == ["reserve_proxy"]
    target = dns._select_target(runtime, ["my_proxy_1", "my_proxy_2"], routing)
    assert target["managed_balancer"]["strategy"] == {"type": "random"}


def test_a_non_object_owner_strategy_does_not_break_the_clone(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    source = next(
        item for item in routing["routing"]["balancers"]
        if (item.get("strategy") or {}).get("type") == "leastPing"
    )
    source["strategy"] = "leastPing"
    runtime = dns._collect_runtime(str(configs), routing)

    target = dns._select_target(runtime, source["tag"], routing)

    assert target["managed_balancer"]["strategy"] == "leastPing"


def test_guard_fallback_is_a_live_member_and_counts_as_safe(tmp_path: Path):
    configs, routing_path, _state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)

    assert dns._guard_fallback_tag(runtime, ["proxy"]) == "proxy-a"
    assert dns._guard_fallback_tag(runtime, ["direct"]) == ""
    assert dns._guard_fallback_tag(runtime, ["no_such_prefix"]) == ""
    assert dns._fallback_verdict(runtime, routing, "proxy-a") == "safe"


def test_clone_with_the_guard_fallback_is_neither_drift_nor_tampering(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)
    target = dns._select_target(runtime, "proxy", routing)
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, dns._build_enabled_routing(routing, target))
    _write(state / dns.STATE_FILENAME, {"enabled": True, "target": {"source": "proxy"}})
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["enabled"] is True
    assert result["tampered"] is False
    assert result["route_drift"] is None


def test_a_guard_fallback_that_left_the_selector_is_reported_as_drift(tmp_path: Path, monkeypatch):
    configs, routing_path, state = _base_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)
    target = dns._select_target(runtime, "proxy", routing)
    enabled = dns._build_enabled_routing(routing, target)
    clone = next(item for item in enabled["routing"]["balancers"] if item["tag"] == dns.BALANCER_TAG)
    clone["fallbackTag"] = "proxy-gone"
    _write(configs / dns.MANAGED_FRAGMENT, dns._managed_fragment())
    _write(routing_path, enabled)
    _write(state / dns.STATE_FILENAME, {"enabled": True, "target": {"source": "proxy"}})
    monkeypatch.setattr(dns, "core_runtime", lambda: CoreRuntime(("xray",)))
    monkeypatch.setattr(dns, "_dns_override_status", lambda: (True, "test"))

    result = dns.get_status(
        configs_dir=str(configs), routing_file=str(routing_path), ui_state_dir=str(state)
    )

    assert result["route_drift"]["managed_fallback"] == "proxy-gone"
    assert result["route_drift"]["current_fallback"] == "proxy-a"


def _burst_scenario(tmp_path: Path):
    configs, routing_path, _state = _scenario_config(tmp_path)
    _write(configs / "07_observatory.json", {"burstObservatory": {"subjectSelector": ["my_proxy"]}})
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    return dns._collect_runtime(str(configs), routing), routing


def test_max_rtt_setting_is_written_into_the_dns_balancer(tmp_path: Path, monkeypatch):
    runtime, routing = _burst_scenario(tmp_path)
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_MAX_RTT", "450")

    target = dns._select_target(runtime, ["my_proxy_1", "my_proxy_2"], routing)

    assert target["managed_balancer"]["strategy"] == {
        "type": "leastLoad",
        "settings": {"expected": 2, "tolerance": 0.5, "maxRTT": "450ms"},
    }


@pytest.mark.parametrize("raw", [None, "", "0", "-200", "не число", "450ms"])
def test_max_rtt_is_off_unless_a_positive_number_of_milliseconds_is_given(tmp_path: Path, monkeypatch, raw):
    runtime, routing = _burst_scenario(tmp_path)
    if raw is None:
        monkeypatch.delenv("XKEEN_DNS_OVER_VLESS_MAX_RTT", raising=False)
    else:
        monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_MAX_RTT", raw)

    target = dns._select_target(runtime, ["my_proxy_1", "my_proxy_2"], routing)

    assert target["managed_balancer"]["strategy"] == LEAST_LOAD_WITH_TOLERANCE


def test_max_rtt_is_capped_so_a_typo_cannot_write_nonsense(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_MAX_RTT", "999999999")

    assert dns.max_rtt_ms() == dns.MAX_RTT_BOUNDS[1]


def test_max_rtt_only_applies_where_least_load_is_used(tmp_path: Path, monkeypatch):
    configs, routing_path, _state = _scenario_config(tmp_path)
    _write(configs / "07_observatory.json", {"observatory": {"subjectSelector": ["my_proxy"]}})
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    runtime = dns._collect_runtime(str(configs), routing)
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_MAX_RTT", "450")

    covered = dns._select_target(runtime, ["my_proxy_1", "my_proxy_2"], routing)
    uncovered = dns._select_target(runtime, ["my_proxy_1", "reserve_proxy_1"], routing)

    # leastPing and random have no such setting; the core would ignore it at best.
    assert covered["managed_balancer"]["strategy"] == {"type": "leastPing"}
    assert uncovered["managed_balancer"]["strategy"] == {"type": "random"}


def test_prefer_fast_keeps_least_ping_under_burst_and_still_guards_the_empty_pick(tmp_path: Path, monkeypatch):
    runtime, routing = _burst_scenario(tmp_path)
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_PREFER", "fast")
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_MAX_RTT", "450")

    target = dns._select_target(runtime, ["my_proxy_1", "my_proxy_2"], routing)

    # The fastest node, as before burst; maxRTT belongs to leastLoad only.
    assert target["managed_balancer"]["strategy"] == {"type": "leastPing"}
    assert target["managed_balancer"]["fallbackTag"] == "my_proxy_1"


@pytest.mark.parametrize("raw", [None, "", "stable", "STABLE", "что-то ещё"])
def test_prefer_defaults_to_the_steady_choice(tmp_path: Path, monkeypatch, raw):
    runtime, routing = _burst_scenario(tmp_path)
    monkeypatch.delenv("XKEEN_DNS_OVER_VLESS_MAX_RTT", raising=False)
    if raw is None:
        monkeypatch.delenv("XKEEN_DNS_OVER_VLESS_PREFER", raising=False)
    else:
        monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_PREFER", raw)

    target = dns._select_target(runtime, ["my_proxy_1", "my_proxy_2"], routing)

    assert target["managed_balancer"]["strategy"] == LEAST_LOAD_WITH_TOLERANCE


def test_prefer_fast_leaves_a_cloned_least_ping_balancer_as_it_is(tmp_path: Path, monkeypatch):
    configs, routing_path, _state = _scenario_config(tmp_path)
    routing = json.loads(routing_path.read_text(encoding="utf-8"))
    source = next(
        item for item in routing["routing"]["balancers"]
        if (item.get("strategy") or {}).get("type") == "leastPing"
    )
    _write(configs / "07_observatory.json", {"burstObservatory": {"subjectSelector": [str(v) for v in source["selector"]]}})
    runtime = dns._collect_runtime(str(configs), routing)
    monkeypatch.setenv("XKEEN_DNS_OVER_VLESS_PREFER", " Fast ")

    target = dns._select_target(runtime, source["tag"], routing)

    assert target["managed_balancer"]["strategy"] == {"type": "leastPing"}
def test_fallback_classifies_xray_direct_and_block_protocol_aliases():
    from services import dns_over_vless as dns

    runtime = {"outbounds": [
        {"tag": "exit", "protocol": "direct"},
        {"tag": "drop", "protocol": "block"},
    ]}
    assert dns._fallback_verdict(runtime, {}, "exit") == "leak"
    assert dns._fallback_verdict(runtime, {}, "drop") == "safe"
