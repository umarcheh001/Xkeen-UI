import { confirmMihomoAction } from './mihomo_runtime.js';
import { getXkeenCoreHttpApi, toastXkeen } from 'xk-core/js/features/xkeen_runtime.js';
import { getMihomoPanelApi } from './mihomo_panel.js';
import { GUARD_RELEASED_BADGE, guardNotice, guardRelease, guardReleaseText } from 'xk-core/js/features/dns_guard_text.js';
import { awaitDnsOperation, createDnsOperationNotice, newDnsOperationId } from 'xk-core/js/features/dns_operation_recovery.js';

/* Guarded, one-click protected DNS assistant for Mihomo. */
(() => {
  'use strict';

  const IDS = Object.freeze({
    button: 'mihomo-dns-btn',
    dot: 'mihomo-dns-dot',
    modal: 'mihomo-dns-modal',
    close: 'mihomo-dns-close',
    cancel: 'mihomo-dns-cancel',
    apply: 'mihomo-dns-apply',
    update: 'mihomo-dns-update',
    clear: 'mihomo-dns-clear',
    replace: 'mihomo-dns-replace',
    updateLabel: 'mihomo-dns-update-label',
    badge: 'mihomo-dns-badge',
    status: 'mihomo-dns-status',
    listenerState: 'mihomo-dns-listener-state',
    overrideState: 'mihomo-dns-override-state',
    details: 'mihomo-dns-details',
    mode: 'mihomo-dns-mode',
    modeHint: 'mihomo-dns-mode-hint',
    fakeOptions: 'mihomo-dns-fake-options',
    geodataHint: 'mihomo-dns-geodata-hint',
    geodataEnable: 'mihomo-dns-geodata-enable',
    ruleProviders: 'mihomo-dns-rule-providers',
    ruleProvidersHint: 'mihomo-dns-rule-providers-hint',
    providerCategoryRu: 'mihomo-dns-provider-category-ru',
    providerPrivate: 'mihomo-dns-provider-private',
    providerCategoryAi: 'mihomo-dns-provider-category-ai',
    providerGithub: 'mihomo-dns-provider-github',
    fakeRange: 'mihomo-dns-fake-range',
    fakeFilterMode: 'mihomo-dns-fake-filter-mode',
    fakeFilters: 'mihomo-dns-fake-filters',
    proxyGroup: 'mihomo-dns-proxy-group',
    dnsSelectorEnable: 'mihomo-dns-selector-enable',
    dnsSelectorHint: 'mihomo-dns-selector-hint',
    mobileBsEnable: 'mihomo-dns-mobile-bs-enable',
    mobileBsHint: 'mihomo-dns-mobile-bs-hint',
    tunnelServers: 'mihomo-dns-tunnel-servers',
    localServers: 'mihomo-dns-local-servers',
    localDomains: 'mihomo-dns-local-domains',
    directServers: 'mihomo-dns-direct-servers',
    directDomains: 'mihomo-dns-direct-domains',
    preferH3: 'mihomo-dns-prefer-h3',
    upstreamDiagnostics: 'mihomo-dns-upstream-diagnostics',
    upstreamResults: 'mihomo-dns-upstream-results',
    routerBypassState: 'mihomo-dns-router-bypass-state',
  });

  const $ = (id) => document.getElementById(id);
  let current = null;
  let busy = false;
  let providerSelectionTouched = false;
  let tunnelServersTouched = false;
  const DEFAULT_REDIR_TUNNEL_SERVERS = ['https://8.8.8.8/dns-query', 'https://1.1.1.1/dns-query'];
  const DEFAULT_FAKE_IP_TUNNEL_SERVERS = [
    'https://cloudflare-dns.com/dns-query',
    'https://dns.google/dns-query',
    'tls://8.8.8.8',
    'tls://1.1.1.1',
  ];
  const LOCAL_FAKE_IP_FILTERS = ['*.lan', '*.local'];
  const DEFAULT_FAKE_IP_FILTERS = [
    'rule-set:category_ru@domain',
    'rule-set:geosite_private@domain',
    'rule-set:category-ai@domain',
    'rule-set:github@domain',
    '+.tsarea.tv',
  ];
  const GEO_FAKE_IP_FILTERS = ['geosite:private', 'geosite:category-ru', 'rule-set:github@domain'];
  const DOMAIN_RULE_PROVIDER_FILTERS = [
    ['category_ru@domain', 'rule-set:category_ru@domain', IDS.providerCategoryRu],
    ['geosite_private@domain', 'rule-set:geosite_private@domain', IDS.providerPrivate],
    ['category-ai@domain', 'rule-set:category-ai@domain', IDS.providerCategoryAi],
    ['github@domain', 'rule-set:github@domain', IDS.providerGithub],
  ];
  const RULE_PROVIDER_LABELS = Object.freeze({
    'category_ru@domain': 'RU',
    'geosite_private@domain': 'Private',
    'category-ai@domain': 'AI',
    'github@domain': 'GitHub',
  });

  function fakeIpRouteHint(data) {
    const route = data?.fake_ip_route;
    const message = String(route?.message || '').trim();
    if (message) return `${message} Диапазон не должен пересекаться с LAN/VPN.`;
    return `${data?.fake_ip_available === true
      ? 'Маршрут Fake-IP подтверждён.'
      : 'Маршрут Fake-IP через TUN/TProxy не подтверждён.'} Диапазон не должен пересекаться с LAN/VPN.`;
  }

  function selectedRuleProviders() {
    return DOMAIN_RULE_PROVIDER_FILTERS
      .filter(([, , id]) => $(id)?.getAttribute('aria-pressed') === 'true')
      .map(([name]) => name);
  }

  function buildFakeIpFilters(filters, useGeodata, ruleProviders = selectedRuleProviders()) {
    const clean = [];
    const seen = new Set();
    const providerFilters = DOMAIN_RULE_PROVIDER_FILTERS.map(([, filter]) => filter.toLowerCase());
    const remove = new Set(
      [...LOCAL_FAKE_IP_FILTERS, ...DEFAULT_FAKE_IP_FILTERS, ...GEO_FAKE_IP_FILTERS, ...providerFilters].map((item) => item.toLowerCase()),
    );
    const selected = new Set((ruleProviders || []).map((item) => String(item || '').toLowerCase()));
    const preferred = useGeodata
      ? GEO_FAKE_IP_FILTERS
      : DOMAIN_RULE_PROVIDER_FILTERS.filter(([name]) => selected.has(name.toLowerCase())).map(([, filter]) => filter);
    const privateProviderSelected = selected.has('geosite_private@domain');
    const defaults = preferred.length
      ? [...preferred, ...(!useGeodata && !privateProviderSelected ? LOCAL_FAKE_IP_FILTERS : []), '+.tsarea.tv']
      : LOCAL_FAKE_IP_FILTERS;
    for (const item of filters) {
      const text = String(item || '').trim();
      if (!text) continue;
      const lower = text.toLowerCase();
      if (remove.has(lower)) continue;
      if (seen.has(lower)) continue;
      seen.add(lower);
      clean.push(text);
    }
    for (const item of defaults) {
      const lower = item.toLowerCase();
      if (seen.has(lower)) continue;
      seen.add(lower);
      clean.push(item);
    }
    return clean;
  }

  function syncFakeIpFilters(useGeodata) {
    const textarea = $(IDS.fakeFilters);
    if (!textarea) return;
    const current = String(textarea.value || '')
      .split(/\r?\n/)
      .map((item) => item.trim())
      .filter(Boolean);
    const next = buildFakeIpFilters(current, useGeodata, selectedRuleProviders());
    const nextText = next.join('\n');
    if (textarea.value !== nextText) textarea.value = nextText;
  }

  function showModal(open) {
    const modal = $(IDS.modal);
    if (!modal) return;
    modal.classList.toggle('hidden', !open);
    document.body.classList.toggle('modal-open', !!open);
    if (open) setTimeout(() => { try { $(IDS.cancel)?.focus(); } catch (error) {} }, 0);
  }

  function setDefaultTunnelServers(mode) {
    const field = $(IDS.tunnelServers);
    if (!field || tunnelServersTouched) return;
    const defaults = mode === 'fake-ip' ? DEFAULT_FAKE_IP_TUNNEL_SERVERS : DEFAULT_REDIR_TUNNEL_SERVERS;
    field.value = defaults.join(', ');
  }

  async function requestStatus() {
    const client = getXkeenCoreHttpApi();
    if (client && typeof client.fetchJSON === 'function') {
      return client.fetchJSON('/api/mihomo/dns', { cache: 'no-store', timeoutMs: 15000 });
    }
    const response = await fetch('/api/mihomo/dns', { cache: 'no-store' });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.ok === false) throw Object.assign(new Error(data.error || `HTTP ${response.status}`), { data });
    return data;
  }

  function selectedOptions() {
    const mode = $(IDS.mode)?.value || 'redir-host';
    const payload = {
      mode,
      proxy_group: $(IDS.proxyGroup)?.value || current?.proxy_group || undefined,
      dns_selector: !!$(IDS.dnsSelectorEnable)?.checked,
      mobile_bs: !!$(IDS.mobileBsEnable)?.checked,
      prefer_h3: !!$(IDS.preferH3)?.checked,
      dns_options: {
        tunnel: String($(IDS.tunnelServers)?.value || '').split(/[,\r\n]+/).map((item) => item.trim()).filter(Boolean),
        local_resolvers: String($(IDS.localServers)?.value || '').split(/[,\r\n]+/).map((item) => item.trim()).filter(Boolean),
        local_domains: String($(IDS.localDomains)?.value || '').split(/[,\r\n]+/).map((item) => item.trim()).filter(Boolean),
        direct_resolvers: String($(IDS.directServers)?.value || '').split(/[,\r\n]+/).map((item) => item.trim()).filter(Boolean),
        direct_domains: String($(IDS.directDomains)?.value || '').split(/[,\r\n]+/).map((item) => item.trim()).filter(Boolean),
      },
    };
    if (mode === 'fake-ip') {
      const useGeodata = !!$(IDS.geodataEnable)?.checked;
      const filters = String($(IDS.fakeFilters)?.value || '').split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
      payload.fake_ip = {
        range: $(IDS.fakeRange)?.value || '198.18.0.1/16',
        filter_mode: $(IDS.fakeFilterMode)?.value || 'blacklist',
        filters: buildFakeIpFilters(filters, useGeodata, selectedRuleProviders()),
      };
      payload.geodata = useGeodata;
      payload.rule_providers = useGeodata ? [] : selectedRuleProviders();
      const repair = current?.fake_ip_repair;
      if (repair?.needed === true && repair?.can_repair === true) {
        payload.repair_legacy_exclusion = true;
      }
    }
    return payload;
  }

  // Плашка ожидания живёт, пока операция не закончится; «итог неизвестен»
  // остаётся до следующей операции или повторного открытия окна.
  let operationNotice = null;

  function paintOperationNotice() {
    if (operationNotice) operationNotice.paint();
  }

  function dropOperationNotice() {
    if (operationNotice) operationNotice.clear();
    operationNotice = null;
  }

  function trackOperation(buttonId, run, labelId) {
    dropOperationNotice();
    const notice = createDnsOperationNotice({ labelId, statusId: IDS.status, buttonId });
    operationNotice = notice;
    return run((startedAt) => notice.waiting(startedAt)).then(
      (data) => {
        if (operationNotice === notice) dropOperationNotice();
        return data;
      },
      (error) => {
        if (operationNotice === notice) {
          if (error && error.unknown) notice.unknown();
          else dropOperationNotice();
        }
        throw error;
      },
    );
  }

  async function postAction(action) {
    const payload = { action, confirmed: true, ...selectedOptions() };
    const client = getXkeenCoreHttpApi();
    if (client && typeof client.postJSON === 'function') {
      // Ответ может потеряться вместе с соединением, которое рвёт перезапуск
      // ядра: тогда итог достаётся из статуса по номеру операции.
      payload.operation_id = newDnsOperationId();
      // «Применить настройки» — своя кнопка; счётчик идёт на той, что нажали.
      const actionButton = action === 'reconfigure' ? IDS.update : (action === 'clear' ? IDS.clear : (action === 'replace' ? IDS.replace : IDS.apply));
      return trackOperation(actionButton, (onWaiting) => awaitDnsOperation({
        operationId: payload.operation_id,
        send: () => client.postJSON('/api/mihomo/dns', payload, { timeoutMs: 120000, retry: 0 }),
        readStatus: (timeoutMs) => client.fetchJSON('/api/mihomo/dns', { cache: 'no-store', timeoutMs, retry: 0 }),
        onWaiting,
      }), action === 'reconfigure' ? IDS.updateLabel : '');
    }
    const token = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
    const response = await fetch('/api/mihomo/dns', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.ok === false) throw Object.assign(new Error(data.error || `HTTP ${response.status}`), { data });
    return data;
  }

  async function runDiagnostics() {
    const button = $(IDS.upstreamDiagnostics);
    const results = $(IDS.upstreamResults);
    if (busy || !button) return;
    button.disabled = true;
    button.textContent = 'Проверяем…';
    if (results) results.textContent = '';
    try {
      const client = getXkeenCoreHttpApi();
      let data;
      if (client && typeof client.postJSON === 'function') {
        data = await client.postJSON('/api/mihomo/dns/diagnostics', { confirmed: true }, { timeoutMs: 15000, retry: 0 });
      } else {
        const token = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
        const response = await fetch('/api/mihomo/dns/diagnostics', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token },
          body: JSON.stringify({ confirmed: true }),
        });
        data = await response.json().catch(() => ({}));
        if (!response.ok || data.ok === false) throw new Error(data.error || `HTTP ${response.status}`);
      }
      renderDiagnostics(data);
      toastXkeen('Проверка DNS завершена', 'success');
    } catch (error) {
      if (results) {
        const item = document.createElement('li');
        item.className = 'is-warning';
        item.textContent = String(error?.message || error || 'Проверка не выполнена.');
        results.appendChild(item);
      }
    } finally {
      button.disabled = busy;
      button.textContent = 'Проверить upstream';
    }
  }

  function addDetail(text, kind) {
    const list = $(IDS.details);
    if (!list || !text) return;
    const item = document.createElement('li');
    item.textContent = String(text);
    if (kind) item.className = `is-${kind}`;
    list.appendChild(item);
  }

  function setRuleProviderButton(id, selected, disabled) {
    const button = $(id);
    if (!button) return;
    button.setAttribute('aria-pressed', selected ? 'true' : 'false');
    button.disabled = !!disabled;
  }

  function syncRuleProviderHighlights() {
    const textarea = $(IDS.fakeFilters);
    if (!textarea) return;
    const filters = new Set(String(textarea.value || '')
      .split(/\r?\n/)
      .map((item) => item.trim().toLowerCase())
      .filter(Boolean));
    DOMAIN_RULE_PROVIDER_FILTERS.forEach(([, filter, id]) => {
      setRuleProviderButton(id, filters.has(filter.toLowerCase()), $(id)?.disabled);
    });
  }

  function syncRuleProviderUi(data) {
    const container = $(IDS.ruleProviders);
    const geodataEnabled = !!$(IDS.geodataEnable)?.checked;
    const isConfigured = !!data?.enabled || !!data?.can_disable || !!data?.tampered;
    const locked = busy || (isConfigured && !data?.can_reconfigure && !data?.can_replace_dns);
    if (container) container.classList.toggle('hidden', geodataEnabled);

    if (!providerSelectionTouched && !busy && data) {
      const providerConfig = data?.geodata?.domain_providers || data?.geodata?.rule_providers || {};
      const selected = new Set();
      if (isConfigured) {
        DOMAIN_RULE_PROVIDER_FILTERS
          .filter(([name]) => providerConfig?.[name]?.configured)
          .forEach(([name]) => selected.add(name));
      } else {
        DOMAIN_RULE_PROVIDER_FILTERS.forEach(([name]) => selected.add(name));
      }
      DOMAIN_RULE_PROVIDER_FILTERS.forEach(([name, , id]) => setRuleProviderButton(id, selected.has(name), false));
    }
    if (!geodataEnabled) syncRuleProviderHighlights();
    DOMAIN_RULE_PROVIDER_FILTERS.forEach(([, , id]) => setRuleProviderButton(
      id,
      $(id)?.getAttribute('aria-pressed') === 'true',
      locked || geodataEnabled,
    ));

    const selected = selectedRuleProviders();
    const hint = $(IDS.ruleProvidersHint);
    if (hint) {
      if (geodataEnabled) {
        hint.textContent = 'MRS отключены.';
      } else if (selected.length) {
        hint.textContent = `Выбрано: ${selected.map((name) => RULE_PROVIDER_LABELS[name] || name).join(', ')}.`;
      } else {
        hint.textContent = 'Списки не выбраны.';
      }
    }
  }

  function syncApplyControl(data) {
    const apply = $(IDS.apply);
    const update = $(IDS.update);
    const updateLabel = $(IDS.updateLabel);
    if (!apply) return;
    const enabled = !!data?.enabled;
    const canDisable = !!data?.can_disable;
    const canRecover = !!data?.can_recover;
    const canRelease = !!data?.can_release;
    const canReenable = !!data?.can_reenable;
    const canUseConfig = !!data?.can_use_config_dns;
    const blocked = !enabled && !canDisable && !canRecover && !canRelease && !canReenable && !data?.can_enable;
    const repair = ($(IDS.mode)?.value || data?.mode) === 'fake-ip' ? data?.fake_ip_repair : null;
    const repairNeeded = repair?.needed === true;
    const repairUnavailable = repairNeeded && repair?.can_repair !== true;
    apply.disabled = busy || (!canUseConfig && (repairUnavailable || blocked));
    apply.textContent = busy
      ? 'Выполняется…'
      : (canUseConfig
        ? 'Включить DNS из профиля'
        : canReenable
        ? 'Включить сохранённый DNS'
        : (canRelease
          ? 'Вернуть DNS Keenetic'
          : (canRecover
            ? 'Сохранить текущий конфиг'
            : ((enabled || canDisable)
              ? 'Отключить и восстановить'
              : (repairNeeded
                ? (repairUnavailable ? 'Автоисправление недоступно' : 'Исправить и включить Fake-IP')
                : 'Включить защищённый DNS')))));
    apply.classList.toggle('btn-danger', enabled || canDisable || canRelease);
    apply.classList.toggle('btn-primary', !enabled && !canDisable && !canRelease);
    if (update) {
      const canReconfigure = !!data?.can_reconfigure;
      update.hidden = !canReconfigure;
      update.disabled = busy || !canReconfigure;
      if (updateLabel) updateLabel.textContent = busy ? 'Применяется…' : 'Применить изменения';
    }
    const clear = $(IDS.clear);
    if (clear) {
      clear.hidden = !data?.can_clear_dns;
      clear.disabled = busy || !data?.can_clear_dns;
    }
    const replace = $(IDS.replace);
    if (replace) {
      replace.hidden = !data?.can_replace_dns;
      replace.disabled = busy || !data?.can_replace_dns || repairUnavailable;
    }
  }

  function setRuntimeState(id, value, enabledText, disabledText) {
    const element = $(id);
    if (!element) return;
    const known = value === true || value === false;
    element.dataset.state = known ? (value ? 'enabled' : 'off') : 'unknown';
    element.textContent = known ? (value ? enabledText : disabledText) : `${enabledText.split(' · ')[0]} · неизвестно`;
  }

  function renderDiagnostics(data) {
    const diagnostics = data?.dns_diagnostics || data || {};
    const bypass = diagnostics.bypass || {};
    const routerBypassState = $(IDS.routerBypassState);
    const results = $(IDS.upstreamResults);
    const setBadge = (element, state, text, tooltip) => {
      if (!element) return;
      element.dataset.state = state;
      element.textContent = text;
      element.dataset.tooltip = tooltip;
      element.title = tooltip;
    };
    if (routerBypassState) {
      const state = String(bypass.router_state || bypass.state || 'unknown');
      const clientState = String(bypass.client_state || 'unknown');
      const clientNote = (clientState === 'unknown'
        ? (bypass.client_reason || 'Клиентские DNS нельзя подтвердить из панели.')
        : 'Клиентский путь DNS проверен.').replace(/[.!?。]+$/, '');
      setBadge(
        routerBypassState,
        state,
        state === 'safe'
          ? 'DNS роутера: защищён'
          : (state === 'inactive'
            ? 'DNS роутера: защита выключена'
            : (state === 'warning' ? 'DNS роутера: требует внимания' : 'DNS роутера: не подтверждён')),
        state === 'safe'
          ? `Пути DNS на роутере проверены. ${clientNote}.`
          : (state === 'inactive'
            ? 'Защищённый DNS Mihomo выключен. Устройства используют DNS Keenetic. После включения панель проверит защищённый DNS.'
            : (bypass.reasons || []).join(' · ') || clientNote),
      );
    }
    if (!results) return;
    results.textContent = '';
    const items = diagnostics.upstreams?.items || [];
    if (!items.length) {
      const empty = document.createElement('li');
      empty.className = 'is-warning';
      empty.textContent = 'Upstream DNS в конфигурации не найден.';
      results.appendChild(empty);
    } else {
      items.forEach((item) => {
        const row = document.createElement('li');
        row.dataset.state = item.state || 'configured';
        const address = item.address || item.server || 'endpoint';
        const route = item.route === 'proxy' ? `через ${item.route_name || 'proxy-группу'}` : (item.route === 'rules' ? 'по правилам Mihomo' : 'DIRECT');
        row.textContent = `${String(item.scheme || 'DNS').toUpperCase()} · ${address} · ${route} · настроен`;
        results.appendChild(row);
      });
    }
    if (diagnostics.listener_probe) {
      const probe = document.createElement('li');
      probe.className = diagnostics.listener_probe.ok ? 'is-ok' : 'is-warning';
      probe.textContent = diagnostics.listener_probe.ok
        ? `Порт 53: ответ получен за ${diagnostics.listener_probe.latency_ms ?? '?'} мс.`
        : `Порт 53: ${diagnostics.listener_probe.error || 'ответ не получен'}.`;
      results.appendChild(probe);
    }
  }

  function render(data) {
    current = data || null;
    const badge = $(IDS.badge);
    const status = $(IDS.status);
    const list = $(IDS.details);
    const dot = $(IDS.dot);
    const routerNote = document.querySelector('#mihomo-dns-modal .routing-dns-over-vless-links');
    const mode = $(IDS.mode);
    const fakeOptions = $(IDS.fakeOptions);
    const modeHint = $(IDS.modeHint);
    const proxyGroup = $(IDS.proxyGroup);
    const dnsSelectorEnable = $(IDS.dnsSelectorEnable);
    const mobileBsEnable = $(IDS.mobileBsEnable);
    const mobileBsHint = $(IDS.mobileBsHint);
    const dnsSelectorHint = $(IDS.dnsSelectorHint);
    const dnsOptions = data?.dns_options || {};
    const optionFields = [
      [IDS.tunnelServers, dnsOptions.tunnel],
      [IDS.localServers, dnsOptions.local_resolvers],
      [IDS.localDomains, dnsOptions.local_domains],
      [IDS.directServers, dnsOptions.direct_resolvers],
      [IDS.directDomains, dnsOptions.direct_domains],
    ];
    if (!busy) optionFields.forEach(([id, value]) => {
      const field = $(id);
      if (!field || !Array.isArray(value)) return;
      field.value = value.join(', ');
    });
    const geodata = data?.geodata || null;
    const geodataEnable = $(IDS.geodataEnable);
    if (list) list.textContent = '';

    const enabled = !!data?.enabled;
    const canDisable = !!data?.can_disable;
    const canReconfigure = !!data?.can_reconfigure;
    const canRecover = !!data?.can_recover;
    const canRelease = !!data?.can_release;
    const canReenable = !!data?.can_reenable;
    const canUseConfig = !!data?.can_use_config_dns;
    const canReplace = !!data?.can_replace_dns;
    const blocked = !enabled && !canDisable && !canRecover && !canRelease && !canReenable && !canUseConfig && !data?.can_enable;
    const altered = !!data?.tampered;
    const settingsLocked = busy || ((enabled || canDisable || altered) && !canReconfigure && !canReplace);
    const releaseRecord = guardRelease(data);
    const released = !enabled && !!releaseRecord;
    const releasedByUser = released && releaseRecord?.source === 'user';
    // Apply the server-reported mode before deriving any mode-specific state.
    // On a fresh open the select still has the HTML default (redir-host), so
    // calculating Fake-IP health before this assignment hides a broken route
    // until the user changes the select manually.
    if (mode && data?.mode && !busy) mode.value = data.mode;
    const activeMode = mode?.value || data?.mode;
    const fakeRouteUnready = activeMode === 'fake-ip'
      && (data?.fake_ip_available === false || data?.fake_ip_route?.available === false);
    const fakeRouteBlocked = fakeRouteUnready && data?.fake_ip_route?.confidence === 'blocked';
    if (proxyGroup && data?.proxy_groups && !busy) {
      const selected = data.proxy_group || '';
      proxyGroup.textContent = '';
      data.proxy_groups.forEach((name) => {
        const option = document.createElement('option'); option.value = name; option.textContent = name; proxyGroup.appendChild(option);
      });
      if (selected && data.proxy_groups.includes(selected)) proxyGroup.value = selected;
    }
    const selectorInfo = data?.dns_selector || {};
    if (dnsSelectorEnable && !busy) dnsSelectorEnable.checked = !!selectorInfo.enabled;
    if (mobileBsEnable && !busy) mobileBsEnable.checked = data?.mobile_bs === true;
    const preferH3 = $(IDS.preferH3);
    if (preferH3 && !busy) preferH3.checked = data?.prefer_h3 === true;
    if (!busy && !Array.isArray(dnsOptions.tunnel) && !tunnelServersTouched) {
      setDefaultTunnelServers(mode?.value || data?.mode || 'redir-host');
    }
    if (dnsSelectorEnable) {
      dnsSelectorEnable.disabled = settingsLocked || selectorInfo.conflict === true;
    }
    if (mobileBsEnable) mobileBsEnable.disabled = settingsLocked;
    if (mobileBsHint) mobileBsHint.textContent = 'БС получают Yandex Safe DoT и реальные IP; остальные запросы — DoT Cloudflare/Google. Добавляется whitelist-yota и исключение Fake-IP.';
    if (dnsSelectorHint) {
      const upstream = selectorInfo.upstream || proxyGroup?.value || 'выбранный маршрут';
      if (selectorInfo.enabled) {
        dnsSelectorHint.textContent = `Создана группа ${selectorInfo.name || 'DNS Proxy'}: ${upstream} ↔ DIRECT.`;
      } else if (selectorInfo.missing) {
        dnsSelectorHint.textContent = `Группа ${selectorInfo.name || 'DNS Proxy'} удалена из config.yaml вручную. Автоматическое восстановление остановлено.`;
      } else if (selectorInfo.conflict) {
        dnsSelectorHint.textContent = `Группа ${selectorInfo.name || 'DNS Proxy'} уже существует. Панель не станет её перезаписывать; при необходимости выберите её в списке выше.`;
      } else {
        dnsSelectorHint.textContent = `Добавит группу DNS Proxy: ${upstream} ↔ DIRECT. Переключать её можно будет в панели Mihomo.`;
      }
    }
    if (fakeOptions) fakeOptions.classList.toggle('hidden', (mode?.value || data?.mode) !== 'fake-ip');
    if (geodataEnable && !busy && geodata) geodataEnable.checked = !!(geodata.enabled || geodata.geosite_configured);
    const fakeIp = data?.fake_ip || null;
    if (!busy && fakeIp) {
      if ($(IDS.fakeRange) && fakeIp.range) $(IDS.fakeRange).value = fakeIp.range;
      if ($(IDS.fakeFilterMode) && fakeIp.filter_mode) $(IDS.fakeFilterMode).value = fakeIp.filter_mode;
      if ($(IDS.fakeFilters) && Array.isArray(fakeIp.filters)) $(IDS.fakeFilters).value = fakeIp.filters.join('\n');
    }
    syncRuleProviderUi(data);
    if ((mode?.value || data?.mode) === 'fake-ip') syncFakeIpFilters(!!geodataEnable?.checked);
    if (modeHint) modeHint.textContent = (mode?.value || data?.mode) === 'fake-ip'
      ? fakeIpRouteHint(data)
      : 'Совместимо с TProxy и большинством устройств LAN.';
    const geodataHint = $(IDS.geodataHint);
    if (geodataHint) {
      const useGeodata = !!geodataEnable?.checked;
      geodataHint.textContent = useGeodata ? 'Фильтры: geosite:private и geosite:category-ru.' : '';
      geodataHint.classList.toggle('hidden', !useGeodata);
      geodataHint.classList.remove('is-warning', 'is-ok');
    }
    if (mode) mode.disabled = settingsLocked;
    if (preferH3) preferH3.disabled = settingsLocked;
    if (geodataEnable) geodataEnable.disabled = settingsLocked;
    if (proxyGroup) proxyGroup.disabled = settingsLocked;
    [
      IDS.tunnelServers,
      IDS.localServers,
      IDS.localDomains,
      IDS.directServers,
      IDS.directDomains,
      IDS.fakeRange,
      IDS.fakeFilterMode,
      IDS.fakeFilters,
    ].forEach((id) => {
      const field = $(id);
      if (field) field.disabled = settingsLocked;
    });
    setRuntimeState(
      IDS.listenerState,
      data?.dns_listener_configured,
      'Mihomo :53 · включён',
      'Mihomo :53 · выключен',
    );
    setRuntimeState(
      IDS.overrideState,
      data?.dns_override,
      'Keenetic override · включён',
      'Keenetic override · выключен',
    );
    const state = enabled && !fakeRouteUnready ? 'enabled' : ((canDisable || canRecover || canRelease || canReenable || blocked || altered || released || fakeRouteUnready) ? 'blocked' : 'ready');
    if (badge) {
      badge.dataset.state = state;
      badge.textContent = enabled
        ? (fakeRouteBlocked
          ? 'Включено · Fake-IP заблокирован'
          : (fakeRouteUnready ? 'Включено · маршрут не подтверждён' : (altered ? (data?.dns_block_changed === false ? 'Включено · конфиг обновлён' : 'Включено · изменено вручную') : 'Включено')))
        : (canReenable
          ? 'Готово к повторному включению'
          : (released ? (releasedByUser ? 'DNS у Keenetic' : GUARD_RELEASED_BADGE) : (canRecover ? 'DNS-блок удалён' : (canRelease ? 'Можно вернуть Keenetic DNS' : (altered ? 'Изменено вручную' : (canDisable ? 'Готово к восстановлению' : ((blocked || fakeRouteUnready) ? 'Требует внимания' : 'Готово')))))));
    }
    if (dot) dot.dataset.state = enabled && !fakeRouteUnready ? 'enabled' : ((blocked || altered || canRecover || canRelease || released || fakeRouteUnready) ? 'blocked' : 'off');
    if (status) {
      if (enabled && fakeRouteUnready) status.textContent = data?.fake_ip_route?.message || 'DNS отвечает, но маршрут Fake-IP через firewall не подтверждён: соединения по виртуальным IP могут не работать.';
      else if (enabled && canRelease) status.textContent = data?.dns_block_changed === false
        ? 'DNS-блок работает без изменений. После его включения изменились другие части config.yaml, поэтому старый полный снимок нельзя восстановить поверх новых правок. Можно вернуть DNS Keenetic, затем применить пресет панели.'
        : 'Работает пользовательский или изменённый DNS Mihomo. Можно сохранить весь блок, выключить в нём только enable и вернуть DNS прошивке Keenetic.';
      else if (enabled && altered) status.textContent = 'Защищённый DNS активен, но config.yaml был изменён вручную. Панель видит сохранённый DNS-блок и не станет автоматически откатывать ваши правки.';
      else if (enabled) status.textContent = 'Защищённый DNS активен: Mihomo отвечает на порту 53, а DNS override Keenetic включён.';
      else if (canReenable && canReplace) status.textContent = 'DNS Keenetic активен. Можно включить сохранённый DNS-блок, очистить его или применить выбранные настройки панели. При применении пресета исходный файл сохранится для восстановления.';
      else if (canUseConfig) status.textContent = 'DNS-серверы профиля найдены. Их можно включить для устройств, которые используют DNS роутера.';
      else if (canReenable) status.textContent = 'Сохранённый DNS-блок отключён. Можно включить его обратно одной кнопкой — комментарии и пользовательские правки останутся на месте.';
      else if (canReplace) status.textContent = 'В файле есть отключённый DNS-блок. Можно удалить его или применить выбранные настройки панели; исходный файл сохранится для восстановления.';
      else if (released) status.textContent = guardReleaseText(data);
      else if (canRecover) status.textContent = 'DNS-блок уже удалён вручную, а Keenetic DNS override выключен. Можно сохранить текущий config.yaml и завершить отключение без возврата старого снимка.';
      else if (canRelease) status.textContent = 'DNS override Keenetic включён для пользовательской или изменённой конфигурации. Панель может сохранить DNS-блок, выключить в нём только enable и вернуть DNS роутеру.';
      else if (altered) status.textContent = 'После включения config.yaml был изменён. Панель не станет автоматически перезаписывать эти правки.';
      else if (canDisable) status.textContent = 'DNS-конфигурация подготовлена. Можно безопасно вернуть полный исходный снимок.';
      else if (blocked) status.textContent = 'Автоматическая настройка остановлена, чтобы не затронуть существующий DNS или маршрутизацию.';
      else status.textContent = `После подтверждения панель применит режим ${(mode?.value || 'redir-host')}, проверит YAML, сохранит снимок, запустит Mihomo и протестирует DNS.`;
    }
    if (routerNote) {
      routerNote.textContent = enabled
        ? 'Устройства по‑прежнему используют DNS роутера — Keenetic автоматически направляет запросы в Mihomo.'
        : (canRecover
          ? 'DNS override Keenetic уже выключен — устройства используют системный DNS роутера.'
          : 'Пока защищённый DNS не активен, устройства используют системный DNS Keenetic.');
    }

    if (data) {
      renderDiagnostics(data.dns_diagnostics || {});
      const bypass = data.dns_diagnostics?.bypass;
      if (bypass?.state === 'warning') {
        (bypass.reasons || []).forEach((reason) => addDetail(`DNS bypass: ${reason}`, 'warn'));
      }
      addDetail(`Активное ядро: ${data.active_core || 'не определено'}`, data.active_core === 'mihomo' ? 'ok' : 'warn');
      if (data.dns_uses_profile) addDetail('Используются DNS-серверы и политики профиля.', 'ok');
      else if (data.proxy_group) addDetail(`Защищённый маршрут: ${data.proxy_group}`, 'ok');
      if (data?.dns_selector?.enabled) {
        addDetail(`Переключатель DNS: ${data.dns_selector.name || 'DNS Proxy'} · ${data.dns_selector.upstream || data.proxy_group} ↔ DIRECT`, 'ok');
      } else if (data?.dns_selector?.missing) {
        addDetail(`Переключатель DNS удалён вручную: группа ${data.dns_selector.name || 'DNS Proxy'} не найдена.`, 'warn');
      } else if (data?.dns_selector?.conflict) {
        addDetail(`Переключатель DNS не создаётся: группа ${data.dns_selector.name || 'DNS Proxy'} уже существует.`, 'warn');
      }
      const listenerConfigured = !!(data.dns_listener_configured || data.enabled || data.prepared || data.can_disable);
      const dnsPresent = !!(data.dns_present || listenerConfigured);
      addDetail(
        listenerConfigured
          ? `DNS-слушатель: ${data.listen || '0.0.0.0:53'} · ${data.mode || 'redir-host'}${altered && data?.dns_block_changed !== false ? ' · блок сохранён после ручной правки' : ''}`
          : (dnsPresent
            ? 'Раздел dns присутствует, но слушатель на порту 53 в нём не включён'
            : 'DNS-слушатель Mihomo: не активен (раздел dns отсутствует)'),
        listenerConfigured ? 'ok' : 'warn',
      );
      if (canReenable) addDetail('Сохранённый DNS-блок готов к повторному включению; ручные комментарии и настройки не будут перезаписаны.', 'ok');
      addDetail(`Keenetic DNS override: ${data.dns_override === true ? 'включён' : (data.dns_override === false ? 'выключен' : 'не определён')}`, data.dns_override == null ? 'warn' : 'ok');
      const keeneticPolicy = data.keenetic_dns_policy || null;
      if (keeneticPolicy) {
        addDetail(
          `Транзит запросов: ${keeneticPolicy.transit_intercept === true ? 'включён' : 'выключен'} · мастер при включении отключает перехват`,
          keeneticPolicy.transit_intercept === true ? 'warn' : 'ok',
        );
        addDetail(
          `DNS провайдера: ${keeneticPolicy.provider_ignored === true ? 'игнорируется' : (keeneticPolicy.provider_ignored === false ? 'используется' : 'не определён')} · мастер при включении отключает его на WAN`,
          keeneticPolicy.provider_ignored === true ? 'ok' : 'warn',
        );
      }
      const guard = guardNotice(data, enabled);
      addDetail(guard.text, guard.kind);
      if ((mode?.value || data?.mode) === 'fake-ip' && data?.fake_ip_route?.message) {
        addDetail(
          `Маршрут Fake-IP: ${data.fake_ip_route.message}`,
          data.fake_ip_route.available ? 'ok' : 'warn',
        );
      }
      if ((mode?.value || data?.mode) === 'fake-ip' && data?.fake_ip_repair?.needed) {
        addDetail(
          `Автоисправление XKeen: ${data.fake_ip_repair.message || 'неизвестный формат стартового скрипта'}`,
          'warn',
        );
      }
      if ((mode?.value || data?.mode) === 'fake-ip' && geodataEnable?.checked && geodata?.notice) {
        addDetail(`GeoSite: ${geodata.notice}`, geodata.private_available ? 'ok' : 'warn');
      }
      (data.blockers || []).forEach((message) => addDetail(message, 'warn'));
    }

    syncApplyControl(data);
    paintOperationNotice();
  }

  function renderError(error) {
    current = null;
    const badge = $(IDS.badge);
    const status = $(IDS.status);
    const apply = $(IDS.apply);
    const update = $(IDS.update);
    const clear = $(IDS.clear);
    const replace = $(IDS.replace);
    if (badge) {
      badge.dataset.state = 'blocked';
      badge.textContent = 'Ошибка проверки';
    }
    if (status) status.textContent = String(error?.message || error || 'Не удалось проверить конфигурацию.');
    if (apply) {
      apply.disabled = true;
      apply.textContent = 'Недоступно';
    }
    if (update) {
      update.hidden = true;
      update.disabled = true;
    }
    for (const button of [clear, replace]) {
      if (button) { button.hidden = true; button.disabled = true; }
    }
    renderDiagnostics({});
    setRuntimeState(IDS.listenerState, null, 'Mihomo :53 · включён', 'Mihomo :53 · выключен');
    setRuntimeState(IDS.overrideState, null, 'Keenetic override · включён', 'Keenetic override · выключен');
    paintOperationNotice();
  }

  async function refresh() {
    try {
      const data = await requestStatus();
      render(data);
      return data;
    } catch (error) {
      renderError(error);
      return null;
    }
  }

  async function syncMihomoPanelConfig() {
    const panel = getMihomoPanelApi();
    if (!panel) return null;
    const sync = typeof panel.markConfigChanged === 'function'
      ? panel.markConfigChanged.bind(panel)
      : (typeof panel.reloadFromDiskIfClean === 'function'
        ? panel.reloadFromDiskIfClean.bind(panel)
        : null);
    if (!sync) return null;
    const result = await sync();
    if (result?.skipped === 'dirty') {
      toastXkeen('config.yaml обновлён на роутере. Редактор не перезаписан: в нём есть несохранённые изменения.', 'warning');
    }
    return result;
  }

  async function open() {
    if (!busy) dropOperationNotice();
    providerSelectionTouched = false;
    tunnelServersTouched = false;
    showModal(true);
    if ($(IDS.status)) $(IDS.status).textContent = 'Проверяем текущую конфигурацию…';
    if ($(IDS.badge)) $(IDS.badge).textContent = 'Проверка…';
    if ($(IDS.apply)) $(IDS.apply).disabled = true;
    if ($(IDS.update)) $(IDS.update).disabled = true;
    await refresh();
  }

  async function reconfigure() {
    if (busy || !current?.can_reconfigure) return;
    const message = 'Панель соберёт новый DNS-блок из исходного снимка, проверит временный YAML, перезапустит Mihomo и выполнит DNS-пробу. При ошибке будет возвращена предыдущая рабочая конфигурация.';
    const confirmed = await confirmMihomoAction({
      title: 'Применить настройки DNS?',
      message,
      okText: 'Применить',
      cancelText: 'Отмена',
      danger: false,
    }, message);
    if (!confirmed) return;

    busy = true;
    render(current);
    try {
      const result = await postAction('reconfigure');
      toastXkeen(`Настройки защищённого DNS применены${result?.probe?.latency_ms != null ? ` · ${result.probe.latency_ms} мс` : ''}`, 'success');
      await syncMihomoPanelConfig();
      await refresh();
    } catch (error) {
      const data = error?.data || null;
      const messageText = String(data?.error || error?.message || 'Настройки не применены.');
      // «Итог неизвестен» уже сказан оранжевой плашкой; красное уведомление
      // с тем же текстом только пугало бы.
      if (!error?.unknown) toastXkeen(`${messageText}${data?.rolled_back ? ' Предыдущая конфигурация восстановлена.' : ''}`, 'error');
      await refresh();
    } finally {
      busy = false;
      render(current || {});
    }
  }

  async function manageDnsBlock(action) {
    const replacing = action === 'replace';
    if (busy || !current?.[replacing ? 'can_replace_dns' : 'can_clear_dns']) return;
    const message = replacing
      ? 'Панель сохранит текущий config.yaml с отключённым DNS-блоком, заменит только этот блок выбранным пресетом, проверит YAML, перезапустит Mihomo и проверит DNS. При ошибке текущий файл будет восстановлен; при штатном отключении пресета сохранённый блок вернётся.'
      : 'Панель удалит только раздел dns из текущего config.yaml, проверит YAML и перезапустит Mihomo. Остальные разделы и комментарии сохранятся; перед записью будет создана резервная копия.';
    const confirmed = await confirmMihomoAction({
      title: replacing ? 'Применить пресет панели?' : 'Очистить DNS-блок?',
      message,
      okText: replacing ? 'Применить пресет' : 'Очистить блок',
      cancelText: 'Отмена',
      danger: !replacing,
    }, message);
    if (!confirmed) return;

    busy = true;
    render(current);
    try {
      const result = await postAction(action);
      toastXkeen(replacing
        ? `Пресет DNS применён${result?.probe?.latency_ms != null ? ` · ${result.probe.latency_ms} мс` : ''}`
        : 'Пользовательский DNS-блок удалён. Теперь можно применить настройки панели.', 'success');
      await syncMihomoPanelConfig();
      await refresh();
    } catch (error) {
      const data = error?.data || null;
      if (!error?.unknown) toastXkeen(`${String(data?.error || error?.message || 'Операция не выполнена.')}${data?.rolled_back ? ' Предыдущая конфигурация восстановлена.' : ''}`, 'error');
      await refresh();
    } finally {
      busy = false;
      render(current || {});
    }
  }

  async function apply() {
    if (busy || !current) return;
    const recovery = !!current.can_recover;
    const softRelease = !!current.can_release;
    const useConfig = !!current.can_use_config_dns;
    const reenable = !!current.can_reenable;
    const action = softRelease ? 'release' : ((current.enabled || current.can_disable || recovery) ? 'disable' : (useConfig ? 'use-config' : (reenable ? 'resume' : 'enable')));
    const repair = action === 'enable' && ($(IDS.mode)?.value || current?.mode) === 'fake-ip'
      ? current?.fake_ip_repair
      : null;
    const repairsLegacyExclusion = repair?.needed === true && repair?.can_repair === true;
    const createsDnsSelector = action === 'enable' && !!$(IDS.dnsSelectorEnable)?.checked;
    const message = softRelease
      ? 'Панель сохранит текущий config.yaml и весь раздел dns, изменит только dns.enable на false, перезапустит Mihomo для освобождения порта 53 и вернёт DNS прошивке Keenetic. Старый снимок поверх ваших правок восстановлен не будет.'
      : recovery
      ? 'DNS-блок уже отсутствует в config.yaml, а DNS override Keenetic выключен. Панель проверит текущий YAML и очистит только устаревшее состояние мастера; ваши ручные правки не будут заменены старым снимком.'
      : useConfig
      ? 'Панель проверит DNS-серверы из профиля и передаст Mihomo порт 53. Если маршрут Fake-IP не подтверждён, будет использован режим реальных IP. При сбое DNS вернётся Keenetic.'
      : reenable
      ? 'Панель включит сохранённый DNS-блок, изменив только dns.enable на true. Комментарии и пользовательские правки внутри блока останутся без изменений. Затем панель включит DNS override Keenetic, перезапустит Mihomo и проверит DNS.'
      : action === 'enable'
      ? `${repairsLegacyExclusion ? 'Панель сохранит резервную копию стартового скрипта XKeen, удалит из ipv4_exclude только 198.18.0.0/15, перезапустит XKeen и повторно проверит маршрут. Затем ' : 'Панель '}добавит отдельный DNS-блок, направит DoH через выбранную proxy-группу${createsDnsSelector ? ', создаст переключатель DNS Proxy с выходами через эту группу и DIRECT' : ''}, включит DNS override Keenetic, перезапустит Mihomo и проверит реальный DNS-ответ. При ошибке всё будет восстановлено.`
      : 'Панель вернёт точный снимок config.yaml и исходное состояние DNS Keenetic. Изменяются только объекты однокнопочной настройки.';
    const confirmed = await confirmMihomoAction({
      title: useConfig ? 'Включить DNS из профиля?' : (action === 'enable' || reenable ? 'Включить защищённый DNS?' : (softRelease ? 'Вернуть DNS прошивке Keenetic?' : 'Отключить защищённый DNS?')),
      message,
      okText: useConfig ? 'Включить DNS из профиля' : (action === 'enable' ? (repairsLegacyExclusion ? 'Исправить и включить' : 'Включить') : (reenable ? 'Включить сохранённый DNS' : (softRelease ? 'Вернуть DNS Keenetic' : (recovery ? 'Сохранить текущий конфиг' : 'Восстановить')))),
      cancelText: 'Отмена',
      danger: action !== 'enable' && !reenable && !useConfig,
    }, message);
    if (!confirmed) return;

    busy = true;
    render(current);
    try {
      const result = await postAction(action);
      toastXkeen(useConfig
        ? (result?.mode_fallback ? 'DNS профиля включён в режиме реальных IP. Маршрут Fake-IP не подтверждён.' : 'DNS профиля включён.')
        : action === 'enable' || reenable
        ? `Защищённый DNS включён${result?.probe?.latency_ms != null ? ` · ${result.probe.latency_ms} мс` : ''}`
        : (result?.released
          ? 'DNS возвращён прошивке Keenetic; пользовательский блок Mihomo сохранён и отключён.'
          : result?.recovered
          ? 'Старое состояние DNS очищено, текущий config.yaml сохранён.'
          : 'DNS Mihomo отключён, исходная конфигурация восстановлена.'), 'success');
      await syncMihomoPanelConfig();
      await refresh();
    } catch (error) {
      const data = error?.data || null;
      const messageText = String(data?.error || error?.message || 'Операция не выполнена.');
      // «Итог неизвестен» уже сказан оранжевой плашкой; красное уведомление
      // с тем же текстом только пугало бы.
      if (!error?.unknown) toastXkeen(`${messageText}${data?.rolled_back ? ' Предыдущая конфигурация восстановлена.' : ''}`, 'error');
      await refresh();
    } finally {
      busy = false;
      render(current || {});
    }
  }

  function init() {
    const button = $(IDS.button);
    if (!button || button.dataset.wired === '1') return;
    button.dataset.wired = '1';
    button.addEventListener('click', (event) => { event.preventDefault(); void open(); });
    [IDS.close, IDS.cancel].forEach((id) => $(id)?.addEventListener('click', (event) => {
      event.preventDefault();
      if (!busy) showModal(false);
    }));
    $(IDS.apply)?.addEventListener('click', (event) => { event.preventDefault(); void apply(); });
    $(IDS.update)?.addEventListener('click', (event) => { event.preventDefault(); void reconfigure(); });
    $(IDS.clear)?.addEventListener('click', (event) => { event.preventDefault(); void manageDnsBlock('clear'); });
    $(IDS.replace)?.addEventListener('click', (event) => { event.preventDefault(); void manageDnsBlock('replace'); });
    $(IDS.upstreamDiagnostics)?.addEventListener('click', (event) => { event.preventDefault(); void runDiagnostics(); });
    $(IDS.proxyGroup)?.addEventListener('change', () => {
      const hint = $(IDS.dnsSelectorHint);
      if (!hint || current?.dns_selector?.enabled || current?.dns_selector?.conflict) return;
      hint.textContent = `Добавит группу DNS Proxy: ${$(IDS.proxyGroup)?.value || 'выбранный маршрут'} ↔ DIRECT. Переключать её можно будет в панели Mihomo.`;
    });
    $(IDS.mode)?.addEventListener('change', () => {
      const fakeOptions = $(IDS.fakeOptions);
      const fake = $(IDS.mode)?.value === 'fake-ip';
      // Keep the built-in resolver profile in sync with the selected mode until
      // the operator edits the field.  Without this, switching to Fake-IP from
      // the default redir-host view silently sent only the two redir-host
      // resolvers and bypassed Mihomo's recommended fallback profile.
      setDefaultTunnelServers(fake ? 'fake-ip' : 'redir-host');
      fakeOptions?.classList.toggle('hidden', !fake);
      if (fake) syncFakeIpFilters(!!$(IDS.geodataEnable)?.checked);
      const hint = $(IDS.modeHint);
      if (hint) hint.textContent = fake
        ? fakeIpRouteHint(current)
        : 'Совместимо с TProxy и большинством устройств LAN.';
      syncApplyControl(current || {});
    });
    $(IDS.geodataEnable)?.addEventListener('change', () => {
      if ($(IDS.mode)?.value === 'fake-ip') syncFakeIpFilters(!!$(IDS.geodataEnable)?.checked);
      syncRuleProviderUi(current || {});
      const hint = $(IDS.geodataHint);
      const enabled = !!$(IDS.geodataEnable)?.checked;
      if (hint) {
        hint.textContent = enabled ? 'Фильтры: geosite:private и geosite:category-ru.' : '';
        hint.classList.toggle('hidden', !enabled);
      }
    });
    DOMAIN_RULE_PROVIDER_FILTERS.forEach(([, , id]) => $(id)?.addEventListener('click', (event) => {
      event.preventDefault();
      if (busy || $(id)?.disabled || $(IDS.geodataEnable)?.checked) return;
      const button = $(id);
      const next = button?.getAttribute('aria-pressed') !== 'true';
      button?.setAttribute('aria-pressed', next ? 'true' : 'false');
      providerSelectionTouched = true;
      if ($(IDS.mode)?.value === 'fake-ip') syncFakeIpFilters(false);
      syncRuleProviderUi(current || {});
    }));
    $(IDS.fakeFilters)?.addEventListener('input', () => {
      providerSelectionTouched = true;
      syncRuleProviderHighlights();
      syncRuleProviderUi(current || {});
    });
    $(IDS.tunnelServers)?.addEventListener('input', () => { tunnelServersTouched = true; });
    $(IDS.tunnelServers)?.addEventListener('change', () => { tunnelServersTouched = true; });
    $(IDS.modal)?.addEventListener('click', (event) => {
      if (event.target === $(IDS.modal) && !busy) showModal(false);
    });
    if (document.getElementById('mihomo-clash-panel-config')?.hidden) {
      document.addEventListener('xkeen:mihomo-config-subview-shown', refresh, { once: true });
    } else {
      void refresh();
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
