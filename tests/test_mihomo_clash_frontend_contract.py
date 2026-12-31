from __future__ import annotations

import json
import re
from pathlib import Path

from scripts.panel_template_source import compose_panel_template
from tests.support.template_blocks import element_markup
from tests.support.style_sources import read_style_source


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "xkeen-ui" / "templates" / "panel.html"
CSS = ROOT / "xkeen-ui" / "static" / "panel-operator.css"
FEATURE = ROOT / "xkeen-ui" / "static" / "js" / "features" / "mihomo_clash" / "index.js"
CLIENT = ROOT / "xkeen-ui" / "static" / "js" / "features" / "mihomo_clash" / "client.js"
STATE = ROOT / "xkeen-ui" / "static" / "js" / "features" / "mihomo_clash" / "state.js"
GROUPS = ROOT / "xkeen-ui" / "static" / "js" / "features" / "mihomo_clash" / "groups.js"
CONNECTIONS = ROOT / "xkeen-ui" / "static" / "js" / "features" / "mihomo_clash" / "connections.js"
RULES = ROOT / "xkeen-ui" / "static" / "js" / "features" / "mihomo_clash" / "rules.js"
LOGS = ROOT / "xkeen-ui" / "static" / "js" / "features" / "mihomo_clash" / "logs.js"
DIAGNOSTICS = ROOT / "xkeen-ui" / "static" / "js" / "features" / "mihomo_clash" / "diagnostics.js"
EGRESS = ROOT / "xkeen-ui" / "static" / "js" / "features" / "mihomo_clash" / "egress.js"
LAZY = ROOT / "xkeen-ui" / "static" / "js" / "pages" / "panel.lazy_bindings.runtime.js"
VIEW_RUNTIME = ROOT / "xkeen-ui" / "static" / "js" / "pages" / "panel.view_runtime.js"
INVENTORY = ROOT / "docs" / "panel-operator-icon-inventory.json"
OPERATOR_HEADER = ROOT / "xkeen-ui" / "static" / "js" / "pages" / "panel.mihomo_header.js"


def _text(path: Path) -> str:
    if path == TEMPLATE:
        return compose_panel_template(ROOT)
    return read_style_source(path) if path == CSS else path.read_text(encoding="utf-8")


def _mihomo_markup() -> str:
    panel = _text(TEMPLATE)
    return panel[panel.index('<div id="view-mihomo"') : panel.index('<div id="view-xkeen"')]


def test_workspace_shell_preserves_existing_mihomo_editor_ids_inside_config_subview():
    markup = _mihomo_markup()
    operator_header = _text(OPERATOR_HEADER)
    assert 'role="tablist" aria-label="Рабочая область Mihomo"' in markup
    for subview in ("control", "connections", "rules", "logs", "diagnostics", "config"):
        assert f'data-mihomo-clash-subview="{subview}"' in markup
    assert 'data-mihomo-clash-panel="config"' in markup

    for existing_id in (
        "mihomo-body",
        "mihomo-editor",
        "mihomo-editor-monaco",
        "mihomo-save-btn",
        "mihomo-save-restart-btn",
        "mihomo-profiles-link",
        "mihomo-profiles-panel",
    ):
        assert markup.count(f'id="{existing_id}"') == 1

    config_start = markup.index('id="mihomo-clash-panel-config"')
    assert markup.index('id="mihomo-body"') > config_start
    assert markup.index('xk-mihomo-log-card') > config_start
    assert "mihomo-clash-diagnostics-tabs" in operator_header
    assert "xk-mihomo-diagnostics-toolbar-tabs" in operator_header
    assert "diagnosticsTabs.hidden = !diagnostics" in operator_header


def test_workspace_uses_operator_sprite_and_has_no_raw_emoji():
    markup = _mihomo_markup()
    for icon in ("dashboard", "transfer", "list-details", "settings", "refresh", "loading"):
        assert f"op_icon('{icon}')" in markup
    assert not re.search(r"[\U0001F300-\U0001FAFF]", markup)

    inventory = json.loads(_text(INVENTORY))
    usage = [entry for item in inventory["items"] for entry in item.get("usage", [])]
    assert any(entry.get("location", "").startswith("xkeen-ui/templates/panel.html:") for entry in usage)


def test_mihomo_clash_feature_is_lazy_and_not_in_eager_feature_registry():
    lazy = _text(LAZY)
    runtime = _text(VIEW_RUNTIME)

    assert "mihomoClash: {" in lazy
    assert "loadModulePart('engine.mihomo', 'clash')" in lazy
    assert "import('../features/mihomo_clash/index.js')" in _text(ROOT / "xkeen-ui/static/js/pages/mihomo.module.entry.js")
    assert "ensurePanelLazyFeature('mihomoClash')" in runtime
    assert "getPanelLazyFeatureApi('mihomoClash')" in runtime
    assert "getMihomoClashFeatureApi()" in runtime
    assert not (ROOT / "xkeen-ui" / "static" / "js" / "features" / "index.js").exists()
    assert "const mihomoClashTrigger = raw.closest('[data-mihomo-clash-subview], [data-mihomo-clash-action]');" in lazy
    assert "fireDeferredClick(mihomoClashTrigger);" in lazy


def test_workspace_lifecycle_aborts_network_outside_runtime_subviews():
    feature = _text(FEATURE)
    client = _text(CLIENT)
    state = _text(ROOT / "xkeen-ui/static/js/features/mihomo_clash/state.js")

    for fragment in (
        "export function activateMihomoClashWorkspace",
        "export function deactivateMihomoClashWorkspace",
        "export function activateMihomoClashSubview",
        "document.addEventListener('visibilitychange'",
        "abortStatusRequest();",
        "currentSubview === 'config'",
        "if (!active || currentSubview === 'config' || !visible) return false;",
    ):
        assert fragment in feature
    assert "'/api/mihomo/clash/status'" in client
    assert "timeoutMs: 5000" in client
    assert "retry: 0" in client
    assert "controller_conflict:" in state
    assert "Controller занят другим ядром" in state
    assert "state === 'controller_conflict'" in feature


def test_dns_maintenance_exposes_hash_build_fallback_and_route_check():
    markup = _mihomo_markup()
    dns = _text(ROOT / "xkeen-ui/static/js/features/mihomo_clash/dns.js")
    dto = _text(ROOT / "xkeen-ui/services/mihomo_clash_dto.py")
    service = _text(ROOT / "xkeen-ui/services/mihomo_clash_dns.py")
    index = _text(FEATURE)

    assert 'id="mihomo-clash-dns-maintenance-hint"' in markup
    assert 'id="mihomo-clash-dns-route-check"' in markup
    assert 'id="mihomo-clash-dns-route-result"' in markup
    assert "capabilityDetails(name)" in dns
    assert "actionable === true" in dns
    assert "route_check" in dns
    assert "answer_observation" in dns
    assert "answer_observation" in service
    assert "probeMihomoClashDnsRoute" in dns
    assert "DNS_ROUTE_CHECK_ENDPOINT" in _text(ROOT / "xkeen-ui/static/js/features/mihomo_clash/client.js")
    assert '"actionable"' in dto
    assert "capability_details: payload?.capability_details || {}" in index


def test_telemetry_status_tooltip_updates_the_portal_tooltip_attribute():
    feature = _text(FEATURE)

    assert "const tooltip = receivedAt" in feature
    assert "target.setAttribute('data-tooltip', tooltip);" in feature
    assert "target.removeAttribute('title');" in feature


def test_workspace_status_matrix_and_accessibility_contract_are_explicit():
    state = _text(STATE)
    markup = _mihomo_markup()
    css = _text(CSS)

    for status in (
        "loading",
        "ready",
        "controller_missing",
        "not_configured",
        "blocked",
        "core_stopped",
        "unauthorized",
        "paused",
        "error",
    ):
        assert f"{status}:" in state
    for fragment in (
        'role="status" aria-live="polite" aria-atomic="true"',
        'role="tabpanel"',
        'aria-disabled',
        'aria-busy',
        '.xk-mihomo-runtime-panel[hidden]',
        '.xk-mihomo-config-subview[hidden]',
        'prefers-reduced-motion: reduce',
        '@media (max-width: 820px)',
        '@media (max-width: 480px)',
    ):
        assert fragment in markup or fragment in css or fragment in _text(FEATURE)


def test_security_warning_and_one_click_setup_contract_are_explicit():
    markup = _mihomo_markup()
    feature = _text(FEATURE)
    client = _text(CLIENT)
    css = _text(CSS)

    for fragment in (
        'id="mihomo-clash-security-warning"',
        'id="mihomo-clash-assistant-title"',
        'id="mihomo-clash-assistant-value"',
        'id="mihomo-clash-assistant-button"',
        'Включить API',
        'data-mihomo-clash-action="migration-preview"',
        'class="xk-mihomo-setup-steps"',
        'class="xk-mihomo-setup-advanced"',
        'data-mihomo-clash-action="migration-apply"',
        "payload?.security?.migration_required",
        "payload?.security?.setup_required",
        "previewMihomoClashMigration",
        "applyMihomoClashMigration",
        "confirmed: true",
        "if (ready) return applyMigration();",
        ".xk-mihomo-security-warning[hidden]",
    ):
        assert fragment in markup or fragment in feature or fragment in client or fragment in css

    assert "window.confirm(" in feature
    assert 'id="mihomo-clash-migration-preview"' not in markup
    assert 'id="mihomo-clash-migration-restart"' not in markup
    assert "body: JSON.stringify({ transport: String(transport || 'tcp-loopback') })" in client
    assert 'timeoutMs: 45000' in client


def test_groups_ui_has_compact_filter_select_and_complete_delay_queue_contract():
    markup = _mihomo_markup()
    client = _text(CLIENT)
    groups = _text(GROUPS)
    css = _text(CSS)

    for fragment in (
            'id="mihomo-clash-groups-filter"',
            'id="mihomo-clash-show-hidden"',
            'id="mihomo-clash-groups-sort"',
            'id="mihomo-clash-disconnect-after-select"',
            'id="mihomo-clash-show-timeout-hidden"',
            'class="dt-switch xk-mihomo-groups-hidden-toggle"',
            'dt-switch-slider',
            'data-mihomo-delay-visible',
            "fetchMihomoClashGroups",
        "data-mihomo-groups-retry",
        "selectMihomoClashProxy",
        "unfixMihomoClashProxy",
        "blockMihomoClashConnectionSmart",
        "fetchMihomoClashSmartWeights",
        "flushMihomoClashSmartCache",
        "testMihomoClashDelay",
        "MAX_DELAY_CONCURRENCY = 5",
        "providerCandidates[0]",
        "MAX_BUSY_RETRIES = 2",
        "MAX_RATE_LIMIT_RETRIES = 10",
        # A batch is a short bounded burst, not a paced drip: the extra pause
        # stretched a large group past its own freshness window.
        "DELAY_BATCH_CADENCE_MS = 0",
        "BATCH_PROBE_TIMEOUT_MS = 2000",
        # ``/group/{name}/delay`` is only for the group types the core tests
        # itself; a selector is probed node by node whatever the mode says.
        "CORE_BATCH_TYPES",
        "coreBatchApplies",
        "DEFAULT_DELAY_FRESHNESS_TTL_MS = 5 * 60 * 1000",
        "measurementFreshnessTtlMs",
        "latencyTestMode = 'safe'",
        "coreGroupQueue",
        "consecutiveTimeouts = 3",
        "data-mihomo-group-unfix",
        "data-mihomo-smart-flush",
        "smartWeightsAvailable",
        "SMART_WEIGHTS_REFRESH_MS = 30000",
        "weights[left.name]?.order",
        # Weight order is its own mode; "config" keeps the YAML order.
        "if (sortMode === 'config') return [...nodes];",
        "if (sortMode === 'smart') {",
        "'config', 'name', 'delay', 'availability', 'smart'",
        '<option value="smart">По весу Smart</option>',
        "xk-mihomo-node-smart",
        "disconnect_affected",
        "provider-proxy",
        "groupNodeQueue",
        "nodeQueueFromGroups",
        "buildDelaySummary",
        "showDelaySummary",
        "toastXkeen",
        "mihomo-clash-delay-result",
        "xk-mihomo-picker-delay-summary",
        "pendingGroupsRefresh = true",
        "renderDelayNodes([...finished.results.keys()])",
        "const pickerOpen = window.matchMedia(MOBILE_LAYOUT_QUERY).matches && !!openPickerElement();",
        "if (refreshAfterClose && active) void refreshMihomoClashGroups();",
        "scheduleDelayFreshnessRender",
        "payloadLoadedAt = Date.now()",
        "tooltip: `Последняя задержка:",
        "historyStore.latest(historyIdentity(candidate), latencyPreset)",
        "delayKey(groupName, name, provider = '')",
        "latestDelayKey(name, provider = '')",
        "function effectiveDelayNode(",
        "const nestedGroup = allGroups().find((candidate) => candidate.name === current.name)",
        "visited.has(current.name)",
        "latestDelays.get(effectiveIdentity)",
        "delayKey(group.name, node.name, node.provider)",
        "for (const group of groupItems || [])",
        "source.type === 'visible'",
        "source.type === 'group'",
        "mihomoDelayTesting",
        "setDelayActionTesting",
        "queueItems = [...items]",
        "delay <= 0",
        "await refreshMihomoClashGroups();",
        "`Проверка ${Math.min(progress.completed, progress.total)}/${progress.total}`",
        "xk-mihomo-delay-spinner",
        "matchingCards",
        "is-pending",
        "selection = { group, node",
        ".xk-mihomo-node-row.is-current",
        "background: var(--op-accent-soft);",
    ):
        assert fragment in markup or fragment in client or fragment in groups or fragment in css

    assert "optimistic" not in groups.lower()
    assert "MAX_DELAY_BATCH_ITEMS" not in groups
    assert ".slice(0," not in groups
    assert "encodeURIComponent" in client
    assert 'id="mihomo-clash-delay-summary"' not in markup
    assert ".xk-mihomo-delay-summary" not in css
    assert "body.panel-page #toast-container" in css
    assert "top: 16px" in css
    assert "bottom: auto" in css


def test_delay_queue_keeps_nested_group_targets_distinct_from_selected_children():
    groups = _text(GROUPS)

    # Zashboard probes Fallback/Fastest as nodes of the parent selector. The
    # panel must not resolve those names to their current child before building
    # the queue, otherwise a 21-node group is silently reduced to 19 requests.
    assert "const providerCandidates = Array.isArray(node?.provider_candidates)" in groups
    assert "name: String(node?.name || '')" in groups
    assert "identity: historyIdentity(node)" in groups
    assert "return latestDelayKey(node?.name, node?.provider || node?.provider_candidates?.[0]);" in groups
    assert "historyStore.remember(target.identity, preset, delay, samples);" in groups
    assert "const manual = historyStore.rows(historyIdentity(node), target);" in groups


def test_groups_start_collapsed_persist_lazy_picker_and_keep_actions_on_one_baseline():
    markup = _mihomo_markup()
    groups = _text(GROUPS)
    css = _text(CSS)

    for fragment in (
        "COLLAPSED_GROUPS_STORAGE_KEY = 'xkeen:mihomo-clash-collapsed-groups'",
        "readCollapsedGroupPreferences",
        "persistCollapsedGroups",
        "if (preferences[name] !== false) collapsedGroups.add(name);",
        "renderCollapsedPicker(group, panelId)",
        "collapsed ? renderCollapsedPicker(group, panelId) : ''",
        "data-mihomo-picker-search",
        "role=\"combobox\"",
        ".xk-mihomo-group-picker",
        ".xk-mihomo-picker-option",
    ):
        assert fragment in groups or fragment in css
    assert "nodes.map((node) => renderNode(group, node))" in groups
    assert "collapsed ? renderCollapsedPicker(group, panelId) : ''" in groups
    assert 'id="mihomo-clash-groups-collapse"' in markup
    assert ".xk-mihomo-groups-collapse" in css
    assert "display: inline-flex !important;" in css
    assert "> span:not(.xk-action-icon)" in css


def test_collapsed_group_fills_follow_the_card_corners():
    css = _text(CSS)

    assert (
        "body.panel-page .xk-mihomo-group-head {" in css
        and "border-radius: calc(var(--op-radius) - 1px) calc(var(--op-radius) - 1px) 0 0;" in css
    )
    assert (
        "body.panel-page .xk-mihomo-group-picker {" in css
        and "border-radius: 0 0 calc(var(--op-radius) - 1px) calc(var(--op-radius) - 1px);" in css
    )


def test_control_view_has_cached_mihomo_routed_egress_card():
    markup = _mihomo_markup()
    feature = _text(FEATURE)
    client = _text(CLIENT)
    egress = _text(EGRESS)
    css = _text(CSS)

    for fragment in (
        'id="mihomo-clash-egress"',
        'id="mihomo-clash-egress-toggle"',
        'data-mihomo-clash-action="egress-toggle"',
        'aria-controls="mihomo-clash-egress"',
        'aria-expanded="false"',
        'id="mihomo-clash-egress-ip"',
        'id="mihomo-clash-egress-country"',
        'id="mihomo-clash-egress-provider"',
        'id="mihomo-clash-egress-asn"',
        'id="mihomo-clash-egress-timezone"',
        'id="mihomo-clash-egress-setup"',
        'data-mihomo-clash-action="egress-setup"',
        'data-mihomo-clash-action="egress-refresh"',
        "fetchMihomoClashEgressInfo",
        "EGRESS_INFO_ENDPOINT",
        "forceRefresh === true ? '?refresh=1' : ''",
        "LOCAL_CACHE_MS = 5 * 60 * 1000",
        "mihomoCountryFlag",
        "renderCountry(info)",
        "VISIBILITY_STORAGE_KEY = 'xkeen:mihomo-clash-egress-visible'",
        "rate_limited_sources",
        "window.localStorage.setItem",
        "if (!active || !expanded) return false;",
        "previewMihomoEgressListener",
        "applyMihomoEgressListener",
        "error?.data?.setup_available === true",
        "proxy-listener только на 127.0.0.1",
        "egress-listener-preview",
        "egress-listener-apply",
        "xkeen:mihomo-egress-invalidated",
        "activateMihomoClashEgress();",
        "deactivateMihomoClashEgress();",
        '.xk-mihomo-egress-details',
    ):
        assert fragment in markup or fragment in feature or fragment in client or fragment in egress or fragment in css

    assert "http://ip-api.com" not in markup + feature + client + egress


def test_groups_toolbar_has_no_manual_refresh_action():
    markup = _mihomo_markup()
    groups = _text(GROUPS)

    assert 'data-mihomo-groups-refresh' not in markup
    assert 'data-mihomo-groups-refresh' not in groups


def test_runtime_status_strip_avoids_redundant_branding_and_ready_state_retry():
    markup = _mihomo_markup()
    index = _text(FEATURE.parent / "index.js")

    assert 'id="mihomo-clash-status-retry"' not in markup
    assert 'id="mihomo-clash-status-label" class="xk-mihomo-status-label" data-mihomo-clash-action="retry"' in markup
    assert 'Mihomo ${version}' not in index
    assert "version || 'Версия —'" in index
    assert "is-retry-suggested" in index


def test_runtime_status_mode_is_a_capability_gated_compact_switch():
    markup = _mihomo_markup()
    index = _text(FEATURE)
    client = _text(CLIENT)
    css = _text(CSS)

    for fragment in (
        'id="mihomo-clash-status-mode"',
        'class="btn-secondary xk-mihomo-mode-trigger"',
        'data-tooltip="Временно меняет режим маршрутизации Mihomo для новых соединений; config.yaml не изменяется"',
        'id="mihomo-clash-mode-menu"',
        'data-mihomo-runtime-mode="rule"',
        'data-mihomo-runtime-mode="global"',
        'data-mihomo-runtime-mode="direct"',
        'role="menuitemradio"',
        'config.yaml не изменяется',
        "runtime_mode_switch === true",
        "setMihomoClashRuntimeMode",
        "mode !== 'rule'",
        "confirmMihomoAction",
        "'/api/mihomo/clash/runtime-mode'",
        '.xk-mihomo-mode-menu[hidden]',
        'gap: 4px;',
        'margin-bottom: 2px;',
        'height: var(--op-control-h)',
    ):
        assert fragment in markup or fragment in index or fragment in client or fragment in css


def test_core_switch_modal_keeps_only_core_cards_without_redundant_status_chrome():
    markup = _text(ROOT / "xkeen-ui/templates/panel.html")
    modal = element_markup(markup, "core-modal")

    assert 'xk-core-engine-list' in modal
    # One tab per engine, each with its state badge (active, installed or not).
    assert 'data-core="xray"' in modal
    assert 'data-core="mihomo"' in modal
    assert 'role="tab"' in modal
    assert 'class="xk-core-option-state"' in modal
    assert 'Выберите активное ядро' not in modal
    assert 'class="xk-core-lead"' not in modal
    assert 'class="xk-core-option-indicator"' not in modal


def test_expanded_group_uses_dense_node_grid_without_duplicate_state_column():
    markup = _mihomo_markup()
    groups = _text(GROUPS)
    css = _text(CSS)

    assert 'class="xk-mihomo-node-head"' not in groups
    assert 'class="xk-mihomo-node-alive"' not in groups
    assert 'title="${escapeHtml(node.name)}"' not in groups
    assert 'title="${escapeHtml(meta)}"' not in groups
    assert 'data-tooltip="${escapeHtml(connectionSummary)}"' not in groups
    assert 'xk-mihomo-group-current' not in groups
    assert 'xk-mihomo-node-marker' not in groups
    assert 'class="xk-mihomo-node-probe' in groups
    assert "unavailable: 'server-off'" in groups
    assert "failed: 'alert'" in groups
    assert "unknown: 'bolt'" in groups
    assert "xk-mihomo-delay-age" not in groups
    assert 'data-tooltip="Проверить задержку"' not in groups
    assert 'data-mihomo-group-toggle' not in groups
    assert 'data-tooltip="Иконка группы' not in groups
    assert 'class="xk-mihomo-group-head${collapsed ?' in groups
    assert 'xk-mihomo-group-icon--default' in groups
    assert "iconHtml('dns', 'xk-mihomo-group-default-icon')" in groups
    assert 'data-tooltip-silent="1"' in groups
    assert 'MAX_DELAY_HISTORY = 10' in groups
    assert "delayHistoryPopover.id = 'mihomo-clash-delay-history-popover'" in groups
    assert 'class="xk-mihomo-delay-history-row"' in groups
    assert 'historyStore.remember(target.identity' in groups
    assert "${collapsed || !canTestGroup ? '' : `<button type=\"button\" class=\"btn-secondary xk-mihomo-group-test\"" in groups
    assert 'setMessage(' not in groups
    assert 'mihomo-clash-groups-message' not in markup
    assert 'aria-label="${escapeHtml(probeLabel)}: ${escapeHtml(status.label)}"' in groups
    assert "iconHtml('loading')" in groups
    assert "state: 'unavailable'" in groups
    assert "effectiveNode.availability === 'unavailable' || effectiveNode.alive === false" in groups
    assert "effectiveNode.alive === true" in groups
    assert 'grid-template-columns: repeat(auto-fill, minmax(min(100%, 220px), 1fr));' in css
    assert 'grid-auto-rows: minmax(82px, auto);' in css
    assert 'border-radius: var(--op-control-radius);' in css
    assert 'background: var(--op-editor);' in css
    assert 'width: 40px;' in css
    assert 'height: 40px;' in css
    assert 'border-radius: 12px;' in css
    assert 'box-shadow: inset 0 1px 0' in css
    assert '.xk-mihomo-group-default-icon' in css
    assert '.xk-mihomo-node-delay::before' not in css
    assert '.xk-mihomo-node-row.is-current::before' not in css
    assert 'background: var(--op-accent-soft);' in css
    assert '[data-delay-tone="unavailable"]' in css
    assert "groupDelayQueue" not in groups
    assert "scope: 'group'" in groups
    assert "fallbackItems" not in groups
    assert 'body.panel-page .xk-mihomo-node-probe:focus-visible' in css
    assert 'body.panel-page .xk-mihomo-delay-history-popover' in css
    assert 'body.panel-page .xk-mihomo-delay-history-row strong[data-delay-tone="good"]' in css
    assert 'xk-sub-pingall-spin' in css
    assert 'data-mihomo-delay-testing="true"' in css
    assert 'xk-mihomo-delay-action-pulse' not in css
    assert '@keyframes xk-mihomo-delay-spin' in css
    assert 'xk-mihomo-delay-spinner' in css
    assert 'animation: xk-mihomo-delay-spin .72s linear infinite !important;' in css
    assert 'cursor: progress;' in css


def test_groups_lifecycle_stops_load_and_delay_work_outside_control_view():
    feature = _text(FEATURE)
    groups = _text(GROUPS)
    for fragment in (
        "activateMihomoClashGroups();",
        "deactivateMihomoClashGroups();",
        "abortLoad();",
        "cancelDelayQueue();",
        "if (!active) return false;",
    ):
        assert fragment in feature or fragment in groups


def test_duplicate_group_activation_does_not_restart_a_healthy_load():
    groups = _text(GROUPS)

    assert "const ACTIVATION_REFRESH_GUARD_MS = 5000;" in groups
    assert "const wasActive = active;" in groups
    assert "(wasActive && request) || (payload && Date.now() - payloadLoadedAt" in groups


def test_telemetry_starts_only_for_connections_subview():
    feature = _text(FEATURE)

    assert "currentSubview === 'connections'" in feature
    assert "currentSubview !== 'config'\n      && payload?.capabilities?.telemetry_stream" not in feature


def test_connections_defer_group_visuals_until_a_snapshot_has_rows():
    connections = _text(CONNECTIONS)

    assert "function ensureRouteVisuals(runGeneration)" in connections
    assert "if (!rows.length) return;" in connections
    assert "snapshot = next;\n  actionableSnapshot = actionable;\n  render();\n  ensureRouteVisuals(generation);" in connections
    assert connections.count("fetchMihomoClashGroups({ signal:") == 1


def test_connections_ui_has_live_fallback_overview_and_guarded_actions():
    markup = _mihomo_markup()
    client = _text(CLIENT)
    feature = _text(FEATURE)
    connections = _text(CONNECTIONS)
    css = _text(CSS)

    for fragment in (
        'id="mihomo-clash-connections-filter"',
        'id="mihomo-clash-connections-network"',
        'id="mihomo-clash-connections-active-tab"',
        'id="mihomo-clash-connections-closed-tab"',
        'id="mihomo-clash-closed-clear"',
        'id="mihomo-clash-disconnect-all"',
        'id="mihomo-clash-connection-inspector"',
        'Память Mihomo',
        "requestMihomoClashWsToken",
        "scope: 'mihomo-clash'",
        "HTTP_FALLBACK_INTERVAL_MS = 2000",
        "MAX_RECONNECT_DELAY_MS = 15000",
        "PAGE_SIZE = 100",
        "MAX_CLOSED_CONNECTIONS = 300",
        "rememberClosedConnections",
        "next.truncated !== true",
        "data-mihomo-connection-sort",
        "data-mihomo-connection-filter",
        "data-mihomo-connection-copy",
        "fetchMihomoClashGroups",
        "rebuildRouteVisuals",
        "routeHopMarkup",
        'class="xk-mihomo-connection-route-icon"',
        'class="xk-mihomo-connection-flag"',
        "navigator.clipboard.writeText",
        "disconnectMihomoClashConnection",
        "disconnectAllMihomoClashConnections",
        "blockMihomoClashConnectionSmart",
        "data-mihomo-connection-smart-block",
        "mihomo-clash-connection-inspector-smart-block",
        "confirmMihomoAction",
        'title="Завершить соединение"',
        "activateMihomoClashConnections",
        "deactivateMihomoClashConnections",
        '.xk-mihomo-connections-table',
        'class="xk-mihomo-device-name"',
        '.xk-mihomo-connection-close:hover:not(:disabled)',
        '.xk-mihomo-connection-route-hop',
        '.xk-mihomo-connection-flag .xk-sub-node-country-svg',
        'background: var(--op-danger-soft) !important;',
        'content: attr(data-label);',
        "snapshot?.memory == null ? '—' : formatBytes(snapshot.memory)",
    ):
        assert fragment in markup or fragment in client or fragment in feature or fragment in connections or fragment in css

    assert "snapshot.connections =" not in connections
    assert "Строка исчезнет после подтверждённого snapshot" in connections


def test_connections_lifecycle_stops_socket_polling_and_requests_when_hidden():
    feature = _text(FEATURE)
    connections = _text(CONNECTIONS)
    for fragment in (
        "deactivateMihomoClashConnections();",
        "clearScheduled(); abortRequest(); abortVisualRequest(); closeSocket();",
        "if (!active || runGeneration !== generation)",
        "document.addEventListener('visibilitychange'",
    ):
        assert fragment in feature or fragment in connections


def test_rules_providers_and_logs_have_bounded_on_demand_contract():
    markup = _mihomo_markup()
    client = _text(CLIENT)
    feature = _text(FEATURE)
    rules = _text(RULES)
    logs = _text(LOGS)
    state = _text(STATE)
    css = _text(CSS)

    for fragment in (
        'id="mihomo-clash-panel-rules"',
        'id="mihomo-clash-rules-filter"',
        'id="mihomo-clash-provider-kind"',
        'id="mihomo-clash-providers-update-http"',
        'id="mihomo-clash-tab-logs"',
        'data-mihomo-clash-subview="logs"',
        'id="mihomo-clash-panel-logs"',
        'id="mihomo-clash-logs"',
        "fetchMihomoClashRules",
        "fetchMihomoClashProviders",
        "updateMihomoClashProvider",
        "healthcheckMihomoClashProvider",
        "invalidateMihomoClashGroups",
        "mihomoClashLogsWsUrl",
        "MAX_RULE_ROWS = 300",
        "PROVIDER_UPDATE_CONCURRENCY = 2",
        "formatRelativeTime",
        "providerSubscriptionHtml",
        "updateHttpProviders",
        "createMihomoLogModel",
        "createMihomoLogView",
        "requestMihomoClashWsToken",
        "deactivateMihomoClashRules();",
        "deactivateMihomoClashLogs();",
        ".xk-mihomo-rules-layout",
        ".xk-mihomo-logs-workspace",
        ".xk-mihomo-device-name",
    ):
        assert fragment in markup or fragment in client or fragment in feature or fragment in rules or fragment in logs or fragment in css

    assert re.search(r"scope:\s*['\"]mihomo-clash-logs['\"]", logs)

    assert "if (value === 'rules') return 'control';" not in state
    assert "if (value === 'logs') return 'control';" not in state
    assert 'id="mihomo-clash-logs-open"' not in markup
    assert 'id="mihomo-clash-logs-drawer"' not in markup
    assert 'aria-disabled="true" title="Просмотр правил' not in markup
    assert "PATCH /rules" not in client
    assert "PATCH /configs" not in client


def test_connection_inspector_cross_links_to_rules_without_persistent_mutation():
    markup = _mihomo_markup()
    connections = _text(CONNECTIONS)
    feature = _text(FEATURE)

    assert 'id="mihomo-clash-connection-rule-link"' in markup
    assert "xkeen:mihomo-clash-open-rule" in connections
    assert "focusMihomoClashRule" in feature


def test_diagnostics_trace_is_manual_read_only_and_copyable():
    markup = _mihomo_markup()
    client = _text(CLIENT)
    diagnostics = _text(DIAGNOSTICS)
    state = _text(STATE)
    css = _text(CSS)

    for fragment in (
        'id="mihomo-clash-tab-diagnostics"',
        'data-mihomo-clash-subview="diagnostics"',
        'id="mihomo-clash-panel-diagnostics"',
        'id="mihomo-clash-diagnostics-domain"',
        'id="mihomo-clash-diagnostics-run"',
        'id="mihomo-clash-diagnostics-copy"',
        "traceMihomoClashDomain",
        "navigator.clipboard.writeText",
        "Диагностика запускается только вручную",
        ".xk-mihomo-diagnostic-summary",
        ".xk-mihomo-diagnostic-step",
    ):
        assert fragment in markup or fragment in client or fragment in diagnostics or fragment in css

    assert "'diagnostics'," in state
    assert "method: 'GET'" in client
    assert "POST" not in diagnostics


def test_diagnostics_traffic_analytics_exposes_devices_routes_and_history():
    markup = _mihomo_markup()
    client = _text(CLIENT)
    diagnostics = _text(DIAGNOSTICS)
    css = _text(CSS)

    for fragment in (
        'id="mihomo-clash-diagnostics-tab-traffic"',
        'id="mihomo-clash-diagnostics-tabs"',
        'data-mihomo-diagnostics-view="traffic"',
        'id="mihomo-clash-traffic-range"',
        '<option value="7d">Неделя</option>',
        '<option value="14d">14 дней</option>',
        '<option value="30d">Месяц</option>',
        'xk-mihomo-traffic-title-tooltip',
        'Локальная история по устройствам, маршрутам/VPN и запрошенным доменам.',
        'id="mihomo-clash-traffic-chart"',
        'id="mihomo-clash-traffic-devices"',
        'id="mihomo-clash-traffic-routes"',
        'id="mihomo-clash-traffic-device"',
        'id="mihomo-clash-traffic-route"',
        'id="mihomo-clash-traffic-export-csv"',
        'id="mihomo-clash-traffic-export-json"',
        'id="mihomo-clash-traffic-quality"',
        "fetchMihomoClashTrafficAnalytics",
        "renderTrafficChart",
        "renderTrafficDevices",
        "filteredTrafficView",
        "exportTraffic",
        "classification_percent",
        "Оценочный остаток",
        "Демо-режим: показаны синтетические устройства",
        ".xk-mihomo-traffic-svg",
        ".xk-mihomo-traffic-device",
        ".xk-mihomo-traffic-table",
        ".xk-mihomo-traffic-filters",
        ".xk-mihomo-traffic-quality-grid",
        "grid-template-columns: repeat(7, minmax(0, 1fr));",
        "#mihomo-clash-traffic-summary",
        "grid-template-columns: repeat(6, minmax(0, 1fr))",
        ".xk-mihomo-traffic-chart.is-empty",
        "#mihomo-clash-traffic-quality",
    ):
        assert fragment in markup or fragment in client or fragment in diagnostics or fragment in css

    assert "DIAGNOSTICS_TRAFFIC_ENDPOINT" in client
    assert "window.setInterval" in diagnostics
    assert "trafficRequest?.abort()" in diagnostics


def test_rule_provider_inspector_is_read_only_bounded_and_searchable():
    markup = _mihomo_markup()
    client = _text(CLIENT)
    rules = _text(RULES)
    css = _text(CSS)

    for fragment in (
        'id="mihomo-clash-provider-inspector"',
        'id="mihomo-clash-provider-filter"',
        'id="mihomo-clash-provider-rules"',
        'id="mihomo-clash-provider-previous"',
        'id="mihomo-clash-provider-next"',
        'data-mihomo-provider-inspect',
        'Открыть содержимое rule-provider',
        'fetchMihomoRuleProviderContent',
        "/rule/${encodeURIComponent(String(name || ''))}/content",
        'PROVIDER_PAGE_SIZE = 200',
        'Поиск по всему файлу · read-only · до 500 строк',
        '.xk-mihomo-provider-inspector[hidden]',
    ):
        assert fragment in markup or fragment in client or fragment in rules or fragment in css

    assert "params.set('limit'" in client
    assert "params.set('offset'" in client
    assert "method: 'GET'" in client


def test_blocked_controller_offers_one_click_unix_socket_repair():
    markup = _mihomo_markup()
    feature = _text(FEATURE)

    assert 'data-mihomo-clash-action="setup-unix"' in markup
    assert "'blocked'" in feature
    assert "external-controller-unix: ./mihomo-api.sock" in feature
    assert "openMigrationPreview('repair-unix')" in feature
    assert "assistantKind === 'repair-unix'" in feature
    assert "return 'unix-repair'" in feature
