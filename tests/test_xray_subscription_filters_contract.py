from __future__ import annotations

from pathlib import Path

from scripts.panel_template_source import compose_panel_template


ROOT = Path(__file__).resolve().parents[1]


def _read(rel_path: str) -> str:
    if rel_path == "xkeen-ui/templates/panel.html":
        return compose_panel_template(ROOT)
    return (ROOT / rel_path).read_text(encoding="utf-8")


def test_xray_subscription_form_exposes_regex_filters_and_payload_fields():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    operator_styles_src = _read("xkeen-ui/static/panel-operator.css")

    assert "nameFilter: 'outbounds-subscriptions-name-filter'" in outbounds_src
    assert "typeFilter: 'outbounds-subscriptions-type-filter'" in outbounds_src
    assert "routingMode: 'outbounds-subscriptions-routing-mode'" in outbounds_src
    assert "routingAutoRule: 'outbounds-subscriptions-routing-auto-rule'" in outbounds_src
    assert "sockoptMark: 'outbounds-subscriptions-entware-mark-btn'" in outbounds_src
    assert "routingBalancers: 'outbounds-subscriptions-routing-balancers'" in outbounds_src
    assert '<span class="xk-pool-fieldlabel">Фильтр по имени</span>' in outbounds_src
    assert '<span class="xk-pool-fieldlabel">Фильтр по типу</span>' in outbounds_src
    assert '<span class="xk-pool-fieldlabel">Фильтр по транспорту</span>' in outbounds_src
    assert '<span class="xk-pool-fieldlabel">Найденные балансировщики</span>' in outbounds_src
    assert '<span class="xk-pool-fieldlabel">Интервал обновления</span>' in outbounds_src
    assert '<option value="subscription-only">Только подписка</option>' in outbounds_src
    assert "const SUB_ROUTING_MODE_SUBSCRIPTION_ONLY = 'subscription-only';" in outbounds_src
    assert "function subsRoutingModeTooltip(autoRuleEnabled) {" in outbounds_src
    assert "routingModeLabel.removeAttribute('data-tooltip')" in outbounds_src
    assert "routingModeLabel.removeAttribute('data-tooltip-multiline')" in outbounds_src
    assert "routingModeLabel.removeAttribute('data-tooltip-placement')" in outbounds_src
    assert "select.setAttribute('data-tooltip', tooltip)" in outbounds_src
    assert "const SUB_DEFAULT_INTERVAL_HOURS = 24;" in outbounds_src
    assert "xk-sub-interval-note" in outbounds_src
    assert "function subsIntervalSummary(sub) {" in outbounds_src
    assert "profile_update_interval_hours" in outbounds_src
    assert 'xk-sub-filter-field xk-sub-span-4' in outbounds_src
    assert outbounds_src.count('class="xk-sub-span-6"') == 2
    assert 'id="outbounds-subscriptions-interval-field" class="xk-sub-interval-field"' in outbounds_src
    assert "name_filter: String(($(SUB_IDS.nameFilter) && $(SUB_IDS.nameFilter).value) || '').trim()," in outbounds_src
    assert "type_filter: String(($(SUB_IDS.typeFilter) && $(SUB_IDS.typeFilter).value) || '').trim()," in outbounds_src
    assert "routing_mode: String(($(SUB_IDS.routingMode) && $(SUB_IDS.routingMode).value) || 'safe-fallback').trim() || 'safe-fallback'," in outbounds_src
    assert "routing_auto_rule: !!($(SUB_IDS.routingAutoRule) && $(SUB_IDS.routingAutoRule).checked)," in outbounds_src
    assert "sockopt_mark_255: isEntwareMarkEnabled(SUB_IDS.sockoptMark)," in outbounds_src
    assert "sockopt_mark_255: !!state.sockopt_mark_255," in outbounds_src
    assert "routing_balancer_tags: subsSelectedBalancerTags()," in outbounds_src
    assert "function subsApplySubscriptionCopy(formState) {" in outbounds_src
    assert "function subsFilterSummary(sub) {" in outbounds_src
    assert "data.filtered_out_count" in outbounds_src
    assert '.dt-switch.xk-sub-check > input[type="checkbox"]' in operator_styles_src
    assert '.xk-sub-balancer-check > input[type="checkbox"]' in operator_styles_src
    assert '.xk-sub-balancer-check:has(> input[type="checkbox"]:checked)' in operator_styles_src
    assert 'opacity: 1;' in operator_styles_src.split(
        '.xk-sub-balancer-check > input[type="checkbox"] {', 1
    )[1].split('}', 1)[0]


def test_xray_subscription_modal_exposes_request_profile_controls():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    operator_styles_src = _read("xkeen-ui/static/panel-operator.css")

    assert "requestProfileMode: 'outbounds-subscriptions-request-profile-mode'" in outbounds_src
    assert "requestHwid: 'outbounds-subscriptions-request-hwid'" in outbounds_src
    assert "requestUserAgent: 'outbounds-subscriptions-request-user-agent'" in outbounds_src
    assert "requestDeviceOs: 'outbounds-subscriptions-request-device-os'" in outbounds_src
    assert "requestOsVersion: 'outbounds-subscriptions-request-os-version'" in outbounds_src
    assert "requestDeviceModel: 'outbounds-subscriptions-request-device-model'" in outbounds_src
    assert "requestProfileReset: 'outbounds-subscriptions-request-profile-reset'" in outbounds_src
    assert "function subsReadRequestProfile()" in outbounds_src
    assert "function subsSyncRequestProfileControls(" in outbounds_src
    assert "button.dataset.xkSubRequestModeBound" in outbounds_src
    assert "modeRoot.dataset.requestProfileMode" in outbounds_src
    assert "subsSelectRequestProfileMode(nextMode);" in outbounds_src
    assert "request_profile: subsReadRequestProfile()," in outbounds_src
    assert "request_profile: state.request_profile," in outbounds_src
    assert "/api/xray/subscriptions/request-profile" in outbounds_src
    assert "xk-sub-request-profile" in operator_styles_src


def test_xray_request_profile_is_collapsed_and_compact():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    operator_styles_src = _read("xkeen-ui/static/panel-operator.css")

    assert '<details class="xk-sub-request-profile xk-sub-wide"' in outbounds_src
    assert '<summary class="xk-sub-request-profile-head">' in outbounds_src
    assert 'class="xk-sub-request-profile-body"' in outbounds_src
    assert '<details class="xk-sub-request-profile xk-sub-wide" open' not in outbounds_src
    assert "grid-template-columns: repeat(6, minmax(0, 1fr));" in operator_styles_src
    assert ".xk-sub-request-fields label:nth-child(1)" in operator_styles_src
    assert ".xk-sub-request-fields label:nth-child(3)" in operator_styles_src


def test_xray_request_profile_has_field_help_drawer():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    operator_styles_src = _read("xkeen-ui/static/panel-operator.css")

    assert "requestProfileHelp: 'outbounds-subscriptions-request-profile-help'" in outbounds_src
    assert "requestProfileHelpModal: 'outbounds-subscriptions-request-profile-help-modal'" in outbounds_src
    assert 'data-operator-modal-family="drawer-help"' in outbounds_src
    assert 'aria-label="Справка по профилю запроса подписки"' in outbounds_src
    assert "Обязательных полей профиля нет." in outbounds_src
    assert "Пустые значения не отправляются провайдеру." in outbounds_src
    assert "Happ/3.18.3/Android/17771400994551771562" in outbounds_src
    assert "Happ/3.18.3/iOS/&lt;идентификатор-устройства&gt;" in outbounds_src
    assert "Формат User-Agent зависит от провайдера" in outbounds_src
    assert "function subsShowHelp(show, kind = 'requestProfile')" in outbounds_src
    assert "xk-sub-request-profile-help-body" in operator_styles_src


def test_xray_request_profile_help_opens_as_centered_wide_dialog():
    operator_styles_src = _read("xkeen-ui/static/panel-operator.css")

    assert "#outbounds-subscriptions-request-profile-help-modal {" in operator_styles_src
    assert "justify-content: center;" in operator_styles_src
    assert "#outbounds-subscriptions-request-profile-help-modal .xk-sub-request-profile-help {" in operator_styles_src
    assert "width: min(1200px, calc(100vw - 72px));" in operator_styles_src
    assert "height: min(80dvh, 1050px);" in operator_styles_src
    assert "#outbounds-subscriptions-request-profile-help-modal {\n    padding: 0;" in operator_styles_src
    assert "#outbounds-subscriptions-request-profile-help-modal .xk-sub-request-profile-help {\n    width: 100vw;" in operator_styles_src


def test_outbounds_entware_mark_controls_are_wired_to_payloads():
    template_src = _read("xkeen-ui/templates/panel.html")
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    styles_src = _read("xkeen-ui/static/styles.css")

    assert 'id="outbounds-entware-mark-btn"' in template_src
    assert 'id="outbounds-pool-entware-mark-btn"' in template_src
    assert 'id="outbounds-subscriptions-entware-mark-btn"' in outbounds_src
    assert "const ENTWARE_MARK_IDS = {" in outbounds_src
    assert "function wireEntwareMarkButton(id, onChange) {" in outbounds_src
    assert "sockopt_mark_255: isEntwareMarkEnabled(ENTWARE_MARK_IDS.single)," in outbounds_src
    assert "sockopt_mark_255: isEntwareMarkEnabled(POOL_IDS.entwareMark)," in outbounds_src
    assert ".xk-entware-mark-toggle" in styles_src


def test_outbounds_single_link_tag_control_is_wired_to_payload():
    template_src = _read("xkeen-ui/templates/panel.html")
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    styles_src = _read("xkeen-ui/static/styles.css")
    routes_src = _read("xkeen-ui/routes/xray_configs.py")

    assert 'id="outbounds-tag"' in template_src
    assert "Tag outbound" in template_src
    assert "outbound_tag: outboundTag" in outbounds_src
    assert "_savedOutboundTag" in outbounds_src
    assert "data.outbound_tag" in outbounds_src
    assert '"outbound_tag": outbound_tag' in routes_src
    assert 'payload.get("outbound_tag", payload.get("tag"))' in routes_src
    assert 'id="outbounds-tag-trigger"' in template_src
    assert ".outbounds-tag-menu" in styles_src
    assert ".outbounds-tag-panel" in styles_src


def test_outbounds_proxy_pool_uses_node_cards_without_hiding_pool_button():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    styles_src = _read("xkeen-ui/static/styles.css")
    operator_styles_src = _read("xkeen-ui/static/panel-operator.css")

    assert "function setOutboundsSummaryFragmentMode(mode, fileName, summary) {" in outbounds_src
    assert "body.classList.toggle('xk-outbounds-pool-fragment', normalizedMode === 'pool');" in outbounds_src
    assert "function isSubscriptionGeneratedText(text) {" in outbounds_src
    assert "function isPoolGeneratedText(text) {" in outbounds_src
    assert "function outboundsPoolSignatureValue(value) {" in outbounds_src
    assert "function outboundsProxySignature(ob) {" in outbounds_src
    assert "function outboundsDistinctProxySignatureCount(cfg) {" in outbounds_src
    assert "isSubscriptionGeneratedText(data && data.text) || await isSubscriptionOutputFragment(fileName)" in outbounds_src
    assert "isPoolGeneratedText(data && data.text)" in outbounds_src
    assert "outboundsDistinctProxySignatureCount(data && data.config) > 1" in outbounds_src
    assert "outbounds-load-pool-fragment" in outbounds_src
    assert "Пул прокси загружен:" in outbounds_src
    assert "if (normalizedMode === 'subscription' || normalizedMode === 'pool')" in outbounds_src
    assert "const countryText = value.replace(/[_.\\/-]+/g, ' ');" in outbounds_src
    assert "if (rule[0].test(countryText)) return rule[1];" in outbounds_src
    assert "#outbounds-body.xk-outbounds-summary-fragment #outbounds-save-btn" in styles_src
    assert "#outbounds-body.xk-outbounds-subscription-fragment #outbounds-pool-btn" in styles_src
    assert "#outbounds-body.xk-outbounds-summary-fragment #outbounds-pool-btn" not in styles_src
    assert "#outbounds-body.xk-outbounds-summary-fragment .outbounds-hints {" in operator_styles_src
    assert "display: none !important;" in operator_styles_src.split(
        "#outbounds-body.xk-outbounds-summary-fragment .outbounds-hints {", 1
    )[1].split("}", 1)[0]


def test_outbounds_fragment_selector_keeps_create_single_option_when_pool_is_active():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")

    assert "const DEFAULT_SINGLE_OUTBOUNDS_FRAGMENT = '04_outbounds.json';" in outbounds_src
    assert "const CREATE_SINGLE_OUTBOUNDS_LABEL = DEFAULT_SINGLE_OUTBOUNDS_FRAGMENT + ' (" in outbounds_src
    assert "appendFragmentOption(sel, DEFAULT_SINGLE_OUTBOUNDS_FRAGMENT, CREATE_SINGLE_OUTBOUNDS_LABEL" in outbounds_src
    assert "const optionNames = names.slice();" in outbounds_src
    assert "const finalChoice = optionNames.indexOf(preferred) !== -1 ? preferred : (currentDefault || (optionNames[0] || ''));" in outbounds_src
    assert "await refreshFragmentsList({ notify: false });" in outbounds_src


def test_outbounds_card_exposes_current_proxy_nodes_and_ping_controls():
    template_src = _read("xkeen-ui/templates/panel.html")
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    styles_src = _read("xkeen-ui/static/styles.css")
    routes_src = _read("xkeen-ui/routes/xray_configs.py")
    settings_src = _read("xkeen-ui/static/js/ui/settings.js")
    settings_panel_src = _read("xkeen-ui/static/js/ui/settings_panel.js")

    assert 'id="outbounds-nodes-panel"' in template_src
    assert 'id="outbounds-nodes-probe-mode"' in template_src
    assert 'xk-outbounds-probe-toolbar' in template_src
    assert 'data-probe-mode="tcp"' in template_src
    assert 'data-probe-mode="proxy"' in template_src
    assert 'id="outbounds-nodes-pingall"' in template_src
    assert "op_icon('ping', 'xk-sub-icon-glyph xk-sub-pingall-glyph')" in template_src
    assert '<span class="xk-sub-pingall-spinner" aria-hidden="true"></span>' in template_src
    assert '<span class="xk-visually-hidden">Проверить задержку всех proxy-узлов</span>' in template_src
    assert 'id="outbounds-nodes-list"' in template_src
    assert "OUTBOUND_NODE_IDS" in outbounds_src
    assert "function refreshOutboundsNodes(visible, opts) {" in outbounds_src
    assert "if (isSubscriptionFragmentMode()) {\n        outboundsSetNodes([], {});" not in outbounds_src
    assert "const isSubscription = isSubscriptionFragmentMode();" in outbounds_src
    assert "activeStatus: 'outbounds-active-node-status'" in outbounds_src
    assert "function refreshOutboundsActive(visible, opts) {" in outbounds_src
    assert "/api/xray/outbounds/active" in outbounds_src
    assert "xk-sub-node-state is-enabled ${isActiveRoute ? 'is-active-route' : ''}" in outbounds_src
    assert "is-active-route" in outbounds_src
    assert "const renderedNodes = nodes" in outbounds_src
    assert "if (a.active !== b.active) return a.active ? -1 : 1;" in outbounds_src
    assert "el.classList.add('hidden');" in outbounds_src
    assert "statusEl.style.display = 'none';" in outbounds_src
    assert "summaryEl.innerHTML = '';" in outbounds_src
    assert "summaryEl.classList.add('hidden');" in outbounds_src
    assert "const stateLabel = isSubscription ? '\\u0432\\u043a\\u043b\\u044e\\u0447\\u0451\\u043d' : (tag || 'proxy');" in outbounds_src
    assert "\\u041f\\u043e\\u0434\\u043f\\u0438\\u0441\\u043e\\u0447\\u043d\\u044b\\u0439 generated-\\u0444\\u0440\\u0430\\u0433\\u043c\\u0435\\u043d\\u0442" in outbounds_src
    assert "function outboundsProbeNode(nodeKey) {" in outbounds_src
    assert "function outboundsProbeAllNodes() {" in outbounds_src
    assert "let _outboundsProbeMode = 'tcp';" in outbounds_src
    assert "function outboundsSetProbeMode(mode) {" in outbounds_src
    assert "node_tcp_latency" in outbounds_src
    assert "body: JSON.stringify({ node_key: key, mode })" in outbounds_src
    assert "const busy = !!_outboundsPingAllBusy;" in outbounds_src
    assert "btn.classList.toggle('is-busy', busy);" in outbounds_src
    assert "if (busy) btn.setAttribute('aria-busy', 'true');" in outbounds_src
    assert "else btn.removeAttribute('aria-busy');" in outbounds_src
    assert "/api/xray/outbounds/nodes" in outbounds_src
    assert "/api/xray/outbounds/active" in routes_src
    assert "/api/xray/outbounds/nodes/ping" in routes_src
    assert "/api/xray/outbounds/nodes/ping-bulk" in routes_src
    assert "def _outbounds_probe_mode(payload: dict[str, Any]) -> str:" in routes_src
    assert "probe_xray_outbounds_node_tcp_latency" in routes_src
    assert "probe_xray_outbounds_nodes_tcp_latency" in routes_src
    assert "subscription_node_name" in routes_src
    assert "list_subscriptions(ui_state_dir)" in routes_src
    assert "function nodeCountryFlagInfo(node) {" in outbounds_src
    assert "function nodeDisplayNameWithCountry(node, fallback) {" in outbounds_src
    assert "return info ? (stripLeadingFlagTokens(raw) || info.label || raw) : raw;" in outbounds_src
    assert "'subscription_node_name'," in outbounds_src
    country_candidates_src = outbounds_src.split("function nodeCountryTextCandidates(node) {", 1)[1].split("];", 1)[0]
    assert "'sni'," not in country_candidates_src
    assert "'detail'," not in country_candidates_src
    assert "function poolCountryNode(ent) {" in outbounds_src
    assert "xk-pool-tag-country-slot" in outbounds_src
    flags_src = (ROOT / "xkeen-ui" / "static" / "js" / "ui" / "country_flags.js").read_text(encoding="utf-8")
    assert "from 'xk-core/js/ui/country_flags.js'" in outbounds_src
    assert "SH: 'CH'" in flags_src
    assert "CZECHIA|CZECH\\s*REPUBLIC|PRAGUE|PRAHA" in flags_src
    assert "SWITZERLAND|SWISS|ZURICH|ZÜRICH|GENEVA" in flags_src
    assert "CH: '<svg" in flags_src
    assert "CZ: '<svg" in flags_src
    assert "xk-sub-node-country-svg" in flags_src
    assert "countryFlagBadgeHtml(nodeCountryFlagInfo(node))" in outbounds_src
    assert "xk-sub-node-country" in outbounds_src
    assert 'id="outbounds-active-node-status"' in template_src
    assert 'class="xk-outbounds-active-status is-unknown hidden"' in template_src
    assert "showActiveOutbound: false" in settings_src
    assert "routing.showActiveOutbound" in settings_panel_src
    assert "Показывать активный сервер в Прокси" in settings_panel_src
    assert "function outboundsActiveDisplayEnabled(settingsSnapshot) {" in outbounds_src
    assert "void outboundsEnsureSettingsLoaded();" in outbounds_src
    assert ".xk-outbounds-active-status" in styles_src
    assert ".xk-outbounds-node-item.is-active-route" in styles_src
    assert ".xk-outbounds-node-panel {" in styles_src
    assert ".xk-outbounds-node-list" in styles_src
    assert ".xk-outbounds-node-panel {\n  flex: 1 1 auto;" in styles_src
    assert ".xk-outbounds-node-panel {\n  flex: 1 1 auto;\n  margin: 10px 0 12px;\n  overflow: hidden;" in styles_src
    assert ".xk-outbounds-node-panel .xk-sub-nodes-head-actions" in styles_src
    assert ".xk-sub-probe-mode" in styles_src
    assert "box-sizing: border-box;" in styles_src.split(".xk-sub-probe-mode {", 1)[1].split("}", 1)[0]
    assert "min-height: 0 !important;" in styles_src.split(".xk-sub-probe-mode-btn {", 1)[1].split("}", 1)[0]
    assert "flex: 0 0 auto;" in styles_src
    assert ".xk-pool-tag-cell" in styles_src
    assert ".xk-outbounds-node-panel .xk-outbounds-active-status" in styles_src
    assert "display: none !important;" in styles_src
    assert ".xk-outbounds-node-list {\n  grid-template-columns: 1fr;\n  gap: 8px;\n  min-height: 0;\n  max-height: min(36vh, 320px);\n  overflow: auto;" in styles_src
    assert "#outbounds-body.xk-outbounds-subscription-fragment .xk-outbounds-node-item {" in styles_src
    assert "-webkit-line-clamp: 2;" in styles_src
    # Flags are drawn only by the shared dictionary of country_flags.js.
    assert "[data-country=" not in styles_src
    assert ".xk-sub-node-country-svg" in styles_src
    assert ".xk-sub-node-country.is-globe" in styles_src
    assert "#outbounds-body.xk-outbounds-subscription-fragment .xk-outbounds-node-item .xk-sub-node-side {\n  min-width: 54px;" in styles_src


def test_outbounds_pool_nodes_relayout_after_card_open_and_async_load():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    config_shell_src = _read("xkeen-ui/static/js/pages/config_shell.shared.js")
    panel_runtime_src = _read("xkeen-ui/static/js/pages/panel.view_runtime.js")

    assert "let _outboundsNodeLayoutSeq = 0;" in outbounds_src
    assert "function outboundsCanRelayoutNodeList() {" in outbounds_src
    assert "function scheduleOutboundsNodeListLayout() {" in outbounds_src
    assert "function onShow(opts) {" in outbounds_src
    assert "try { requestAnimationFrame(run); } catch (e) { setTimeout(run, 0); }" in outbounds_src
    assert "setTimeout(run, 60);" in outbounds_src
    assert "setTimeout(run, 180);" in outbounds_src
    assert "if (visible !== false && hasNodes) {\n          scheduleOutboundsNodeListLayout();" in outbounds_src
    assert "refreshOutboundsActive(true, { fragment: requestFragment });" in outbounds_src
    # The card may be opened before the module arrives (the lazy-click guard
    # toggles it at once), so the relayout hangs on the state, not on the click.
    assert "if (body.style.display !== 'none') {\n        scheduleOutboundsNodeListLayout();" in outbounds_src
    assert "applyCollapseState(willOpen);\n      syncCardState();" in outbounds_src
    assert "setTimeout(rerunLayout, 120);" in outbounds_src
    assert "setTimeout(rerunLayout, 260);" in outbounds_src
    assert "onShow," in outbounds_src
    assert "export function onShowOutbounds(...args) {" in outbounds_src
    assert "if (typeof api.onShow === 'function') {" in config_shell_src
    assert "safe(() => configShell.activateOutboundsView({ reason: 'tab' }));" in panel_runtime_src


def test_outbounds_fragment_switch_ignores_stale_load_and_nodes_responses():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")

    assert "let _outboundsLoadSeq = 0;" in outbounds_src
    assert "let _outboundsNodesLoadSeq = 0;" in outbounds_src
    assert "function isCurrentOutboundsFragmentRequest(fragment, seq, kind) {" in outbounds_src
    assert "const requestSeq = ++_outboundsNodesLoadSeq;" in outbounds_src
    assert "const requestFragment = String((opts && opts.fragment) != null ? opts.fragment : getActiveFragment() || '').trim();" in outbounds_src
    assert "if (!isCurrentOutboundsFragmentRequest(requestFragment, requestSeq, 'nodes')) return false;" in outbounds_src
    assert "const loadSeq = ++_outboundsLoadSeq;" in outbounds_src
    assert "if (!isCurrentOutboundsFragmentRequest(requestFragment, loadSeq, 'load')) return;" in outbounds_src
    assert "await refreshOutboundsNodes(true, { fragment: requestFragment });" in outbounds_src
    assert "await refreshOutboundsNodes(false, { fragment: requestFragment });" in outbounds_src


def test_outbounds_initial_load_is_not_blocked_by_subscription_modal_wiring():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")

    assert "const safeInitStep = (label, fn) => {" in outbounds_src
    assert "const initialFragmentsReady = safeInitStep('fragments', () => refreshFragmentsList());" in outbounds_src
    assert "Promise.resolve(initialFragmentsReady)" in outbounds_src
    assert outbounds_src.index("Promise.resolve(initialFragmentsReady)") < outbounds_src.index("safeInitStep('subscriptions-modal'")
    assert "function wireSubscriptionsModalControls(modalEl) {" in outbounds_src
    assert "function wireSubscriptionsModal() {" in outbounds_src
    wire_block = outbounds_src.split("function wireSubscriptionsModal() {", 1)[1].split("function init() {", 1)[0]
    assert "subsEnsureModal()" not in wire_block
    assert "void subsOpen();" in wire_block


def test_xray_subscription_delete_refreshes_main_fragment_selectors():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    routing_src = _read("xkeen-ui/static/js/features/routing.js")

    assert "function collectFragmentBasenames(values) {" in outbounds_src
    assert "function forgetRememberedFragmentIfRemoved(removedFiles) {" in outbounds_src
    assert "forgetRememberedFragmentIfRemoved(removedFiles);" in outbounds_src
    assert "data.items.filter((it) => !isRemovedFragmentName(it && it.name, removedFiles))" in outbounds_src
    assert "removedFiles: [data && data.deleted && data.deleted.output_file]," in outbounds_src
    assert "await refreshFragmentsList({\n          notify: false,\n          removedFiles: Array.from(removedFiles),\n        });" in outbounds_src
    assert "await routingApi.refreshFragments({\n            notify: false,\n            removedFiles: Array.from(removedFiles),\n          });" in outbounds_src

    assert "function fragmentBaseName(value) {" in routing_src
    assert "function forgetRememberedFragmentIfRemoved(removedFiles) {" in routing_src
    assert "data.items.filter((it) => !isRemovedFragmentName(it && it.name, removedFiles))" in routing_src
    assert "refreshFragments: refreshFragmentsList," in routing_src


def test_xray_subscription_modal_exposes_transport_preview_and_manual_exclusions():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    styles_src = _read("xkeen-ui/static/styles.css")

    assert 'delete modal.dataset.modalRemember;' in outbounds_src
    assert 'delete modal.dataset.modalNopos;' in outbounds_src
    assert 'delete modal.dataset.modalNodrag;' in outbounds_src
    assert "transportFilter: 'outbounds-subscriptions-transport-filter'" in outbounds_src
    assert "routingMode: 'outbounds-subscriptions-routing-mode'" in outbounds_src
    assert "routingAutoRule: 'outbounds-subscriptions-routing-auto-rule'" in outbounds_src
    assert "routingBalancers: 'outbounds-subscriptions-routing-balancers'" in outbounds_src
    assert "excludedKeys: 'outbounds-subscriptions-excluded-keys'" in outbounds_src
    assert "nodesPanel: 'outbounds-subscriptions-nodes-panel'" in outbounds_src
    assert "nodesList: 'outbounds-subscriptions-nodes-list'" in outbounds_src
    assert "nodesSummary: 'outbounds-subscriptions-nodes-summary'" in outbounds_src
    assert "transport_filter: String(($(SUB_IDS.transportFilter) && $(SUB_IDS.transportFilter).value) || '').trim()," in outbounds_src
    assert "routing_mode: String(($(SUB_IDS.routingMode) && $(SUB_IDS.routingMode).value) || 'safe-fallback').trim() || 'safe-fallback'," in outbounds_src
    assert "routing_auto_rule: !!state.routing_auto_rule," in outbounds_src
    assert "Только подписка: твой сервер больше не нужен" in outbounds_src
    assert "routing_balancer_tags: state.routing_balancer_tags.slice()," in outbounds_src
    assert "excluded_node_keys: state.excluded_node_keys.slice()," in outbounds_src
    assert "function subsRenderNodeList() {" in outbounds_src
    assert "function subsSyncModalLayout() {" in outbounds_src
    assert "function subsDecorateActionButtons(modal) {" in outbounds_src
    assert "function subsRenderRoutingBalancers(selectedTags) {" in outbounds_src
    assert "subsSuggestedAutoRuleDefault()" in outbounds_src
    assert "function subsBackendFilters(nodes, draft) {" in outbounds_src
    assert "'/api/xray/subscriptions/validate-filters'" in outbounds_src
    assert "xk-sub-update-note" in outbounds_src
    assert "Автообновление" in outbounds_src
    assert "Как работают подписки" in outbounds_src
    assert "nodesProbeMode: 'outbounds-subscriptions-nodes-probe-mode'" in outbounds_src
    assert 'data-probe-mode="tcp"' in outbounds_src
    assert 'data-probe-mode="proxy"' in outbounds_src
    assert "let _subscriptionProbeMode = 'tcp';" in outbounds_src
    assert "function subsNodeLatencyEntry(sub, nodeKey, mode) {" in outbounds_src
    assert "'node_tcp_latency' : 'node_latency'" in outbounds_src
    assert "function subsProbeNode(subId, nodeKey) {" in outbounds_src
    assert "body: JSON.stringify({ node_key: key, mode })" in outbounds_src
    assert "function subsProbeFailureInfo(value) {" in outbounds_src
    assert "function subsProbeFailureTooltip(value) {" in outbounds_src
    assert "Её сбой не обязательно означает, что сам узел не работает." in outbounds_src
    assert "if (status === 'error') return 'нет ответа';" in outbounds_src
    assert "Технические детали:" not in outbounds_src
    assert ".xk-sub-node-latency.is-check-failed" in styles_src
    assert ".xk-sub-probe-mode" in styles_src
    assert "subsSetStatus(msg, false, false, { warning: true });" in outbounds_src
    assert ".xk-sub-status.is-warning" in styles_src
    assert "function subsPingAllTooltipText(sub, hasPingable) {" in outbounds_src
    assert "class=\"xk-sub-file-badge\">JSON</span>" in outbounds_src
    assert "xk-sub-list-action xk-sub-list-action-refresh xk-sub-refresh" in outbounds_src
    assert "xk-sub-list-action xk-sub-list-action-duplicate xk-sub-duplicate" in outbounds_src
    assert "function subsDuplicate(id) {" in outbounds_src
    assert "xk-sub-list-action xk-sub-list-action-delete xk-sub-delete" in outbounds_src
    assert "Array.from(tbody.querySelectorAll('.xk-sub-file-link')).forEach((btn) => {" in outbounds_src
    assert "Array.from(tbody.querySelectorAll('.xk-sub-duplicate')).forEach((btn) => {" in outbounds_src
    assert "restoreFragmentSelection($(IDS.fragmentSelect), name, _fragmentDir, _fragmentItems);" in outbounds_src
    assert 'class="xk-sub-main xk-sub-open-nodes"' in outbounds_src
    assert "button:not(.xk-sub-open-nodes)" in outbounds_src
    assert "xk-sub-edit" not in outbounds_src
    assert "/nodes/ping" in outbounds_src
    assert "/nodes/ping-bulk" in outbounds_src
    assert "function waitForLatencyJob(jobId, options) {" in outbounds_src
    assert "return waitForLatencyJob(jobId, opts);" in outbounds_src
    assert "body: JSON.stringify(Object.assign({}, payload || {}, { async: true }))" in outbounds_src
    assert "/api/xray/latency-jobs/" in outbounds_src
    assert "xk-sub-node-ping" in outbounds_src
    assert "xk-sub-node-latency" in outbounds_src
    assert "function xrayNodeProbeHtml(options) {" in outbounds_src
    assert 'data-probe-tone="${escapeHtml(tone)}"' in outbounds_src
    assert "if (delay <= 250) return 'is-good';" in outbounds_src
    assert "if (delay <= 650) return 'is-warning';" in outbounds_src
    assert "return 'is-bad';" in outbounds_src
    assert "if (xrayDelayEntryIsStale(entry)) return 'is-stale';" in outbounds_src
    assert "Последняя задержка: ${Math.round(delay)} мс${age} (устарела)." in outbounds_src
    assert "const XRAY_DELAY_FRESHNESS_TTL_MS = 5 * 60 * 1000;" in outbounds_src
    assert "tone === 'check-failed' || tone === 'error'" in outbounds_src
    assert "xk-sub-pingall-spinner" in outbounds_src
    assert "xk-sub-pingall-glyph" in outbounds_src
    assert "const connectionSummary = [endpoint, detail].filter(Boolean).join(' · ');" not in outbounds_src
    assert "data-tooltip=\"${connectionSummaryHtml}\"" not in outbounds_src
    assert "btn.setAttribute('data-tooltip', tooltip);" in outbounds_src
    assert "btn.setAttribute('aria-busy', 'true');" in outbounds_src
    assert "btn.removeAttribute('aria-busy');" in outbounds_src
    assert "btn.disabled = !hasPingable;" in outbounds_src
    assert "В файле узлов нет активных узлов." in outbounds_src
    assert '<span class="xk-pool-fieldlabel">Префикс тегов</span>' in outbounds_src
    assert "По нему балансировщики и замер находят узлы подписки." in outbounds_src
    assert "Фоновая проверка скорости узлов" in outbounds_src
    assert "Пускать трафик через самый быстрый узел" in outbounds_src
    assert "имя будет сгенерировано автоматически при сохранении" in outbounds_src
    assert "при сохранении панель придумает префикс сама" in outbounds_src
    assert "xk-sub-node-toggle" in outbounds_src
    assert "resetBtn.classList.add('xk-sub-head-chip');" in outbounds_src
    assert "saveBtn.classList.add('xk-sub-head-chip', 'is-primary');" in outbounds_src
    assert "xk-sub-head-chip-glyph" in outbounds_src
    # Метла, а не кольцо со стрелкой: кольцо читалось как «обновить» и спорило
    # с кнопкой обновления в том же ряду.
    assert "resetBtn.innerHTML = iconHtml('broom'" in outbounds_src
    assert "saveBtn.innerHTML = iconHtml('save'" in outbounds_src
    assert '<div class="xk-sub-url-actions">' in outbounds_src
    assert 'title="Очистить форму"' in outbounds_src
    assert 'title="Сохранить настройки"' in outbounds_src
    assert "previewBtn.classList.add('xk-sub-head-chip');" in outbounds_src
    assert "previewBtn.classList.toggle('is-armed', armed);" in outbounds_src
    assert "btn-danger btn-compact xk-sub-node-toggle" in outbounds_src
    assert "xk-sub-node-toggle-restore" in outbounds_src
    assert "outbounds-subscriptions-routing-mode" in outbounds_src
    assert '<option value="migrate-vless-rules">Мои правила — через пул</option>' in outbounds_src
    assert '<option value="safe-fallback">Рядом с моим сервером</option>' in outbounds_src
    assert ".xk-sub-node-list" in styles_src
    assert ".xk-sub-modal {" in styles_src
    assert ".xk-sub-modal.xk-sub-modal-compact .xk-sub-grid" in styles_src
    assert "#outbounds-subscriptions-modal .modal-body {" in styles_src
    assert "const isUserSized = !!(content.dataset && content.dataset.xkDragged === '1');" in outbounds_src
    assert "const maxReadableWidth = viewportWidth > 0" in outbounds_src
    assert "const maxViewportWidth = viewportWidth > 0" in outbounds_src
    assert "const clampWidth = isUserSized ? maxViewportWidth : maxReadableWidth;" in outbounds_src
    assert "content.style.maxWidth = `${Math.round(clampWidth)}px`;" in outbounds_src
    assert ".xk-sub-brief,\n.xk-sub-grid,\n.xk-sub-node-panel,\n#outbounds-subscriptions-modal .modal-actions {" not in styles_src
    assert ".xk-sub-grid {" in styles_src
    assert "min-height: 220px;" in styles_src
    assert ".xk-sub-icon-btn.btn-compact {" in styles_src
    assert ".xk-sub-pingall-spinner {" in styles_src
    assert ".xk-sub-icon-btn.btn-compact.is-busy {" in styles_src
    assert "@keyframes xk-sub-pingall-spin" in styles_src
    assert ".xk-sub-routing-mode {" in styles_src
    assert ".xk-sub-inline-label {" in styles_src
    assert "flex-wrap: nowrap;" in styles_src
    assert "min-height: 0;" in styles_src
    assert ".xk-sub-list-panel {" in styles_src
    assert ".xk-sub-node-panel {\n  flex: 1 1 auto;" in styles_src
    assert ".xk-sub-node-panel {\n  flex: 1 1 auto;\n  margin-top: 0;\n  min-height: 0;\n  overflow: hidden;" in styles_src
    assert ".xk-sub-node-list {\n  display: grid;\n  grid-template-columns: repeat(2, minmax(0, 1fr));" in styles_src
    assert "#outbounds-subscriptions-modal .xk-sub-node-panel {\n  flex: 0 0 auto;\n  overflow: visible;" in styles_src
    assert ".xk-sub-file-badge {" in styles_src
    assert ".xk-sub-list-action {" in styles_src
    assert ".xk-sub-file-link {" in styles_src
    assert "#outbounds-subscriptions-nodes-list {" in styles_src
    assert ".xk-sub-node-latency {" in styles_src
    assert ".xk-sub-node-ping.btn-compact" in styles_src
    assert "@keyframes xk-sub-node-ping-pulse" in styles_src
    assert "display: inline-flex;" in styles_src
    assert ".xk-sub-node-main {" in styles_src
    assert "gap: 6px;" in styles_src
    assert "#outbounds-subscriptions-nodes-list {\n  grid-template-columns: repeat(auto-fit, minmax(min(100%, 272px), 1fr));\n  gap: 10px;\n  padding: 8px;\n  flex: 0 0 auto;\n  max-height: none;\n  overflow: visible;" in styles_src
    assert "width: min(96vw, 1080px) !important;" not in styles_src
    assert "max-width: 1080px !important;" not in styles_src
    assert "grid-template-columns: repeat(12, minmax(0, 1fr));" in styles_src
    assert "white-space: nowrap;" in styles_src
    assert "text-overflow: ellipsis;" in styles_src
    assert ".xk-sub-span-5" in styles_src


def test_subscription_control_tooltips_can_prefer_bottom_placement():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    tooltips_src = _read("xkeen-ui/static/js/ui/tooltips_auto.js")
    styles_src = _read("xkeen-ui/static/styles.css")

    assert "const PLACEMENT_ATTR = 'data-tooltip-placement';" in tooltips_src
    assert "function tooltipPlacementPreference(el) {" in tooltips_src
    assert "const preferredPos = tooltipPlacementPreference(el);" in tooltips_src
    assert "setTooltipPlacement(SUB_IDS.enabled, 'bottom');" in outbounds_src
    assert "setTooltipPlacement(SUB_IDS.ping, 'bottom');" in outbounds_src
    assert "setTooltipPlacement(SUB_IDS.refreshNow, 'bottom');" in outbounds_src
    assert "setTooltipPlacement(SUB_IDS.routingAutoRule, 'bottom');" in outbounds_src
    assert "setTooltipPlacement(SUB_IDS.routingMode, 'bottom');" in outbounds_src
    assert ".xk-sub-filter-field .xk-pool-fieldlabel" in styles_src
    assert ".xk-sub-interval-note {" in styles_src
    assert ".xk-sub-update-note {" in styles_src
    assert ".xk-sub-update-title {" in styles_src
    assert ".xk-sub-node-pill-transport" in styles_src
    assert ".xk-sub-table tbody tr.is-selected" in styles_src


def test_xray_subscription_modal_protects_drafts_and_explains_autofill():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    styles_src = _read("xkeen-ui/static/styles.css")
    modal_src = _read("xkeen-ui/static/js/ui/modal.js")

    assert "nameNote: 'outbounds-subscriptions-name-note'" in outbounds_src
    assert "tagNote: 'outbounds-subscriptions-tag-note'" in outbounds_src
    assert "const SUB_TAG_PREFIX_MAX_LEN = 64;" in outbounds_src
    assert "raw.slice(0, SUB_TAG_PREFIX_MAX_LEN)" in outbounds_src
    assert "raw.slice(0, 32)" not in outbounds_src
    assert "urlNote: 'outbounds-subscriptions-url-note'" in outbounds_src
    assert "intervalNote: 'outbounds-subscriptions-interval-note'" in outbounds_src
    assert "intervalApply: 'outbounds-subscriptions-interval-apply-btn'" in outbounds_src
    assert "nameFilterNote: 'outbounds-subscriptions-name-filter-note'" in outbounds_src
    assert "typeFilterNote: 'outbounds-subscriptions-type-filter-note'" in outbounds_src
    assert "transportFilterNote: 'outbounds-subscriptions-transport-filter-note'" in outbounds_src
    assert "function subsResolveDraftDefaults(formState) {" in outbounds_src
    assert "function subsValidateFormState(formState) {" in outbounds_src
    assert "function subsProviderIntervalHours(formState) {" in outbounds_src
    assert "function subsSyncIntervalRecommendation(formState, validation) {" in outbounds_src
    assert "function subsSyncSubscriptionFormState() {" in outbounds_src
    assert "function subsConfirmDiscardDraft(opts) {" in outbounds_src
    assert "function subsHasProtectedDirtyDraft(formState) {" in outbounds_src
    assert "return changedKeys.some((key) => key !== 'url');" in outbounds_src
    assert "if (!subsHasProtectedDirtyDraft(formState)) return true;" in outbounds_src
    assert "function subsRestoreBaseline(options) {" in outbounds_src
    assert "async function subsRefresh(id, options) {" in outbounds_src
    assert "confirmXkeenAction(confirmOptions, confirmOptions.message)" in outbounds_src
    assert "Удалить подписку?" in outbounds_src
    assert "window.confirm(" not in outbounds_src
    assert "if (opts.skipDraftConfirm !== true) {" in outbounds_src
    assert 'class="xk-sub-url-action"' in outbounds_src
    assert 'class="xk-pool-fieldlabel xk-sub-url-action-label"' in outbounds_src
    assert 'id="outbounds-subscriptions-interval-apply-btn"' in outbounds_src
    assert 'id="outbounds-subscriptions-interval-field" class="xk-sub-interval-field"' in outbounds_src
    assert 'class="xk-sub-interval-inline"' in outbounds_src
    assert "saveBtn.disabled = !validation.valid || _subscriptionSaveBusy;" in outbounds_src
    assert "previewBtn.disabled = !validation.valid || _subscriptionPreviewBusy;" in outbounds_src
    assert "badge.textContent = _subscriptionPreview" in outbounds_src
    assert "Есть правки · нажми «Сохранить»" in outbounds_src
    assert "Пустое поле сохранит текущее имя:" in outbounds_src
    assert "Пустое поле сохранит текущий префикс:" in outbounds_src
    assert "Оставь поле пустым, и имя появится после ввода URL." in outbounds_src
    assert "После сохранения будет использован префикс:" in outbounds_src
    assert "applyBtn.textContent = canApply ? `${providerHours} ч` : '';" in outbounds_src
    assert "Рекомендовано: ${providerHours} ч" in outbounds_src
    assert "Принять рекомендацию провайдера: обновлять подписку каждые ${providerHours} ч." in outbounds_src
    assert "applyBtn.classList.add('is-provider');" in outbounds_src
    assert "profileUpdateIntervalHours: Number(data.profile_update_interval_hours || 0)," in outbounds_src
    assert "Интервал обновления установлен по рекомендации провайдера:" in outbounds_src
    assert "const rawId = String(sub.id || payload.id || '').trim();" in outbounds_src
    assert "const id = rawId ? subsCleanId(rawId) : '';" in outbounds_src
    assert "_subscriptionEditId = id;" in outbounds_src
    assert "try { $(SUB_IDS.id).value = id; } catch (e2) {}" in outbounds_src
    assert "await subsRefresh(id, { skipDraftConfirm: true });" in outbounds_src
    assert "Закрыть окно подписок и потерять текущий черновик?" in outbounds_src
    assert "Очистить форму подписки и потерять текущий черновик?" in outbounds_src
    assert "Обновить просроченные подписки и потерять текущий черновик формы?" in outbounds_src
    assert "Удалить подписку и потерять текущий черновик формы?" in outbounds_src
    assert "Некорректный regex для" in outbounds_src
    assert ".xk-sub-field-note {" in styles_src
    assert ".xk-sub-field-note.is-error {" in styles_src
    assert ".xk-sub-interval-apply {" in styles_src
    assert ".xk-sub-interval-apply.is-provider {" in styles_src
    assert ".xk-sub-interval-inline {" in styles_src
    assert ".xk-sub-interval-field .xk-sub-interval-inline .xray-log-filter {" in styles_src
    assert ".xk-sub-interval-note-inline {" in styles_src
    assert ".xk-sub-icon-btn.btn-compact.is-dirty {" in styles_src
    assert ".xk-sub-head-chip.is-dirty {" in styles_src
    assert ".xk-sub-form .xk-sub-url-action {" in styles_src
    assert ".xk-sub-form .xk-sub-url-action-label {" in styles_src
    assert ".xk-sub-form .xk-sub-url-row {\n  display: grid;\n  grid-template-columns: minmax(0, 520px) minmax(120px, 1fr);" in styles_src
    assert "const Z_CONFIRM_FLOOR = 130;" in modal_src
    assert "visibleModalZCeiling(modalEl, { includeConfirm: true })" in modal_src
    assert "visibleModalZCeiling(modalEl, { includeConfirm: false })" in modal_src


def test_xray_subscription_list_surfaces_operational_status_badges():
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    styles_src = _read("xkeen-ui/static/styles.css")

    assert "function subsIsDue(sub, nowTs) {" in outbounds_src
    assert "function subsRelativeUpdateLabel(ts, nowTs) {" in outbounds_src
    assert "function subsOperationalRank(sub, nowTs) {" in outbounds_src
    assert "function subsCompareSubscriptions(a, b, nowTs) {" in outbounds_src
    assert "function subsSortSubscriptions(items) {" in outbounds_src
    assert "function subsBuildStatusBadges(sub, nowTs) {" in outbounds_src
    assert "const items = subsSortSubscriptions(_subscriptions);" in outbounds_src
    assert "if (hasError && due) return 0;" in outbounds_src
    assert "if (hasError) return 1;" in outbounds_src
    assert "if (due) return 2;" in outbounds_src
    assert "if (delta < 45) return 'обновлено только что';" in outbounds_src
    assert "return `обновлено ${Math.max(1, Math.floor(delta / 60))} мин назад`;" in outbounds_src
    assert "return `обновлено ${Math.max(1, Math.floor(delta / 3600))} ч назад`;" in outbounds_src
    # Беда, наступивший срок и время обновления стоят словами в колонке
    # состояния, а не отдельными бейджами рядом.
    assert "label: 'ошибка'," not in outbounds_src
    assert "label: 'due'," not in outbounds_src
    assert "label: `скрыто ${filteredOutCount}`," in outbounds_src
    assert "title: `Фильтрами скрыто ${filteredOutCount} узл.`," in outbounds_src
    assert '<div class="xk-sub-badges">${badgesHtml}</div>' in outbounds_src
    assert 'return `<span class="xk-sub-badge is-${tone}" title="${tooltip}" data-tooltip="${tooltip}">${label}</span>`;' in outbounds_src
    assert ".xk-sub-badges {" in styles_src
    assert ".xk-sub-badge {" in styles_src
    assert ".xk-sub-badge.is-filtered {" in styles_src
    assert "html[data-theme=\"light\"] .xk-sub-badge {" in styles_src
    # Снятые тона не должны остаться мёртвым грузом в таблице стилей.
    assert ".xk-sub-badge.is-error {" not in styles_src
    assert ".xk-sub-badge.is-due {" not in styles_src
    assert ".xk-sub-badge.is-updated {" not in styles_src

    # Новый язык колонки: точка тоном, слово рядом, подробности и срок.
    assert "function subsStateOf(sub, nowTs) {" in outbounds_src
    assert "function subsNextUpdateSummary(sub, nowTs) {" in outbounds_src
    assert '<div class="xk-sub-state" data-state="${state.tone}">' in outbounds_src
    assert ".xk-sub-state {" in styles_src


def test_xray_subscription_modal_has_no_diagnostics_block():
    """Блок «Диагностика» убран из модалки подписок вместе со всеми хвостами."""
    outbounds_src = _read("xkeen-ui/static/js/features/outbounds.js")
    styles_src = _read("xkeen-ui/static/styles.css")
    operator_src = _read("xkeen-ui/static/panel-operator.css")

    marker = "xk-sub-" + "diag"
    assert "outbounds-subscriptions-diagnostics" not in outbounds_src
    assert "subsRenderDiagnostics" not in outbounds_src
    assert "subsDiagnosticsSnapshot" not in outbounds_src
    assert "subsActiveDiagnosticsTarget" not in outbounds_src
    assert "subsBuildDraftIntegrationPlan" not in outbounds_src
    assert marker not in outbounds_src
    assert marker not in styles_src
    assert marker not in operator_src

    # HWID-диагностика остаётся: её показывают бейджи списка и тосты предпросмотра.
    assert "function subsHwidDiagnostics(sub) {" in outbounds_src
    assert "function subsIsHwidWarning(line) {" in outbounds_src
    assert "hwid.reached ? 'HWID лимит' : 'HWID'" in outbounds_src

    # Чип ссылки переехал под свою настоящую роль — статус-строку модалки.
    assert "'xk-sub-link'" in outbounds_src
    assert ".xk-sub-link {" in styles_src
