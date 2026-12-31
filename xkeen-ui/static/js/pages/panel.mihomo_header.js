import { MOBILE_LAYOUT_QUERY, trackMobileOverlayPosition } from '../ui/responsive.js';
import { animateMenuEnter, cancelAnimation } from './screen_motion.js';
// Presentation only: move existing controls without cloning IDs or handlers.
import { iconHtml, recoverToolbarIcons, setIcon } from '../ui/operator_icons.js';
import { syncModulesUpdateBadges } from '../features/module_manager/badge.js';
let initialized = false;
const LIQUID_GLASS_KEY = 'xkeen-liquid-glass';

function releaseHeaderPaintGuard() {
  document.body?.classList.remove('xk-operator-header-pending');
}

function initLiquidGlassSwitch(header) {
  const toggle = header.querySelector('#xk-liquid-glass-toggle');
  if (!toggle) return;

  const root = document.documentElement;
  const storage = window.XKeen.core.storage;
  function apply(enabled) {
    root.toggleAttribute('data-xk-liquid-glass', enabled);
    toggle.checked = enabled;
  }
  function restore() {
    const fallback = root.hasAttribute('data-xk-liquid-glass') ? '1' : '0';
    apply(storage.get(LIQUID_GLASS_KEY, fallback) === '1');
  }

  restore();
  toggle.addEventListener('change', () => {
    apply(toggle.checked);
    storage.set(LIQUID_GLASS_KEY, toggle.checked ? '1' : '0');
  });
  window.addEventListener('storage', (event) => {
    if (event.storageArea !== window.localStorage) return;
    if (event.key === LIQUID_GLASS_KEY) apply(event.newValue === '1');
    else if (event.key === null) apply(false);
  });
  window.addEventListener('pageshow', restore);
}

export function initPanelOperatorHeader() {
  if (initialized) {
    releaseHeaderPaintGuard();
    return;
  }
  const header = document.querySelector('.panel-header-shell');
  const compactViews = new Set(['routing', 'mihomo', 'xkeen', 'xray-logs', 'commands', 'files']);
  const mihomoView = document.getElementById('view-mihomo');
  if (!header || ![...compactViews].some((name) => document.getElementById(`view-${name}`))) {
    releaseHeaderPaintGuard();
    return;
  }
  initialized = true;
  initLiquidGlassSwitch(header);
  const byId = (id) => document.getElementById(id);
  const create = (tag, className, text) => {
    const el = document.createElement(tag);
    el.className = className;
    if (text) el.textContent = text;
    return el;
  };
  const menus = [];
  const mobileHeader = window.matchMedia(MOBILE_LAYOUT_QUERY);
  const discreteTransitions = CSS.supports('transition-behavior: allow-discrete');
  const positionMobileMenu = trackMobileOverlayPosition(header, mobileHeader);
  document.addEventListener('toggle', (event) => {
    if (event.target.open && event.target.matches('details.xk-mihomo-menu, details.xk-xlog-menu')) {
      positionMobileMenu();
      const content = event.target.querySelector('.xk-mihomo-menu-panel, .xk-xlog-menu-panel');
      const scrollArea = content?.querySelector('.xk-xlog-menu-scroll') || content;
      if (scrollArea) scrollArea.scrollTop = 0;
    }
  }, true);
  document.addEventListener('click', (event) => {
    const close = event.target.closest('[data-xk-menu-close]');
    const details = close?.closest('details');
    if (details) {
      details.open = false;
      details.querySelector('summary')?.focus({ preventScroll: true });
    }
  });
  function setMenuOpen({ content, trigger }, open) {
    content.inert = !open;
    content.hidden = !open;
    trigger.setAttribute('aria-expanded', String(open));
    if (!open) cancelAnimation(content);
  }
  function closeMenus(focus = false, except = null) {
    for (const menu of menus) {
      if (menu === except || menu.content.hidden) continue;
      if (focus) menu.trigger.focus({ preventScroll: true });
      setMenuOpen(menu, false);
    }
  }
  function disclosure(label, id, className = '') {
    const container = create('div', `xk-header-disclosure ${className}`);
    const trigger = create('button', 'btn-secondary xk-header-disclosure-trigger', label);
    trigger.type = 'button';
    trigger.setAttribute('aria-expanded', 'false');
    trigger.setAttribute('aria-controls', id);
    const content = create('div', 'xk-header-popover');
    content.id = id;
    content.hidden = true;
    content.inert = true;
    const heading = create('div', 'xk-header-popover-heading');
    const title = {
      'xk-mihomo-sections-menu': 'Разделы',
      'xk-mihomo-panel-menu': 'Настройки панели',
      'xk-mihomo-service-menu': 'Управление сервисом',
      'xk-mihomo-parameters-menu': 'Параметры Mihomo',
    }[id] || label;
    const close = create('button', 'btn-secondary btn-icon');
    close.type = 'button';
    close.setAttribute('data-xk-menu-close', '');
    close.setAttribute('aria-label', `Закрыть: ${title}`);
    setIcon(close, 'close');
    close.addEventListener('click', () => closeMenus(true));
    heading.append(create('strong', '', title), close);
    content.append(heading);
    container.append(trigger, content);
    const menu = { container, trigger, content };
    menus.push(menu);
    trigger.addEventListener('click', () => {
      const opening = content.hidden;
      closeMenus(false, menu);
      setMenuOpen(menu, opening);
      if (opening) {
        content.scrollTop = 0;
        positionMobileMenu();
        content.style.translate = '';
        if (!mobileHeader.matches) {
          const rect = content.getBoundingClientRect();
          const shift = Math.max(12 - rect.left, Math.min(0, document.documentElement.clientWidth - 12 - rect.right));
          content.style.translate = `${shift}px 0`;
        }
        if (!(mobileHeader.matches && discreteTransitions)) animateMenuEnter(content);
      }
    });
    content.addEventListener('click', (event) => {
      if (event.target.closest('a, button:not([aria-expanded])')) closeMenus();
    });
    return menu;
  }
  document.addEventListener('click', (event) => {
    if (!menus.some((menu) => menu.container.contains(event.target))) closeMenus();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && menus.some((menu) => !menu.content.hidden)) {
      event.preventDefault();
      closeMenus(true);
    }
  });
  mobileHeader.addEventListener('change', () => closeMenus());
  window.addEventListener('resize', () => {
    if (!mobileHeader.matches) closeMenus();
  });

  const sections = disclosure('Разделы', 'xk-mihomo-sections-menu', 'xk-operator-shell-only xk-mihomo-shell-only');
  const panel = disclosure('Панель', 'xk-mihomo-panel-menu', 'xk-operator-shell-only xk-mihomo-shell-only');
  setIcon(sections.trigger, 'list-details', { label: 'Разделы' });
  sections.trigger.classList.add('xk-header-sections-trigger');
  setIcon(panel.trigger, 'settings');
  panel.trigger.classList.add('xk-header-panel-trigger');
  panel.trigger.setAttribute('aria-label', 'Настройки панели');
  // A known update is marked on the menu item; the gear itself stays plain
  // because the notification bell beside it already counts that update.
  syncModulesUpdateBadges(panel.container);
  const service = disclosure('', 'xk-mihomo-service-menu', 'xk-operator-service-menu xk-mihomo-service-menu');
  service.trigger.className = 'xk-brand-service-trigger';
  service.trigger.setAttribute('aria-describedby', 'xkeen-service-text');
  const branding = header.querySelector('.panel-shell-branding');
  branding.append(service.container);
  header.querySelector('.header-main').prepend(sections.container);
  header.querySelector('.header-right').append(panel.container);

  // Compact shell is shared by the panel workspaces without cloning controls.
  // Anchors remain as a safe fallback for integrations that add a legacy view.
  const moves = [];
  function shellMove(node, target) {
    if (!node) return;
    const anchor = document.createComment('operator header: original location');
    node.before(anchor);
    moves.push({ node, target, anchor });
  }
  shellMove(header.querySelector('.header-tabs'), sections.content);
  shellMove(header.querySelector('.header-actions'), panel.content);
  shellMove(header.querySelector('.header-center'), service.content);
  shellMove(header.querySelector('.xkeen-ctrl-group-main'), service.content);
  shellMove(header.querySelector('.global-toggle-right'), service.content);
  shellMove(byId('last-load'), panel.content);
  byId('last-load')?.append(create('span', 'xk-last-activity-menu-label', 'Последняя операция'));

  const resources = header.querySelector('.xk-resource-monitor');
  const resourcesAnchor = document.createComment('desktop resource summary');
  resources?.before(resourcesAnchor);
  function syncHeaderResources() {
    if (!resources) return;
    const focused = document.activeElement === resources;
    const inline = mobileHeader.matches && document.body.classList.contains('xk-operator-header-active');
    const identity = header.querySelector('.panel-shell-identity');
    if (inline && resources.parentElement !== identity) identity.append(resources);
    else if (!inline && resources.parentElement !== resourcesAnchor.parentElement) resourcesAnchor.after(resources);
    if (focused && document.activeElement !== resources) resources.focus({ preventScroll: true });
  }
  mobileHeader.addEventListener('change', syncHeaderResources);

  if (mihomoView) {
    const titleActions = create('div', 'xk-mihomo-operator-actions');
    for (const id of ['mihomo-clash-egress-toggle', 'mihomo-clash-dns-toggle']) {
      if (byId(id)) titleActions.append(byId(id));
    }
    const config = byId('mihomo-clash-tab-config');
    const tabs = mihomoView.querySelector('.xk-mihomo-workspace-tabs');
    const workspaceHead = mihomoView.querySelector('.xk-mihomo-workspace-head');
    const diagnosticsTabs = byId('mihomo-clash-diagnostics-tabs');
    tabs?.after(titleActions);
    const configHome = document.createComment('desktop configuration tab');
    config?.before(configHome);
    const toolbar = mihomoView.querySelector('.xk-mihomo-groups-toolbar');
    const controlContent = byId('mihomo-clash-control-content');
    const mode = byId('mihomo-clash-mode-switch');
    const strip = byId('mihomo-clash-status-strip');
    const params = disclosure('Параметры', 'xk-mihomo-parameters-menu');
    params.container.classList.add('xk-mihomo-parameters', 'xk-mihomo-groups-menu');
    setIcon(params.trigger, 'more');
    params.trigger.classList.add('btn-icon', 'xk-mihomo-groups-menu-trigger');
    params.trigger.setAttribute('aria-label', 'Настройки групп Mihomo');
    params.trigger.setAttribute('data-tooltip', 'Настройки групп Mihomo');
    const summary = byId('mihomo-clash-connections-summary');
    const mobile = window.matchMedia(MOBILE_LAYOUT_QUERY);
    const summaryToggle = create('button', 'btn-secondary');
    summaryToggle.id = 'mihomo-clash-connections-summary-toggle';
    summaryToggle.type = 'button';
    summaryToggle.hidden = true;
    summaryToggle.setAttribute('aria-controls', 'mihomo-clash-connections-summary');
    summaryToggle.setAttribute('aria-label', 'Сводка соединений');
    const summaryStorageKey = 'xkeen:mihomo-clash-connections-summary-visible';
    let summaryPreference = null;
    try { summaryPreference = localStorage.getItem(summaryStorageKey); } catch (_) {}
    let summaryCustomized = summaryPreference !== null;
    let summaryVisible = summaryCustomized ? summaryPreference !== '0' : !mobile.matches;
    function syncSummary() {
      if (summary) summary.hidden = !summaryVisible;
      summaryToggle.setAttribute('aria-expanded', String(summaryVisible));
      summaryToggle.setAttribute('aria-pressed', String(summaryVisible));
      summaryToggle.setAttribute('data-tooltip', summaryVisible ? 'Скрыть сводку соединений' : 'Показать сводку соединений');
    }
    summaryToggle.addEventListener('click', () => {
      summaryCustomized = true;
      summaryVisible = !summaryVisible;
      syncSummary();
      try { localStorage.setItem(summaryStorageKey, summaryVisible ? '1' : '0'); } catch (_) {}
    });
    mobile.addEventListener('change', () => {
      if (!summaryCustomized) { summaryVisible = !mobile.matches; syncSummary(); }
    });
    syncSummary();
    function wrapSelect(select) {
      if (!select) return;
      const field = create('div', 'xk-mihomo-select-field');
      select.before(field);
      field.append(select);
      field.insertAdjacentHTML('beforeend', iconHtml('chevron-down', 'xk-disclosure-chevron'));
    }
    if (toolbar) {
      // Keep the frequent actions in the same compact row as the workspace tabs.
      workspaceHead?.append(toolbar);
      const sort = byId('mihomo-clash-groups-sort');
      const configOrder = sort?.querySelector('option[value="config"]');
      if (configOrder) configOrder.textContent = 'Из конфигурации';
      const order = create('label', 'xk-mihomo-toolbar-field');
      order.append(create('span', '', 'Порядок'));
      if (sort) order.append(sort);
      const modeField = create('div', 'xk-mihomo-toolbar-field xk-mihomo-mode-field');
      modeField.append(create('span', '', 'Режим'));
      if (mode) modeField.append(mode);
      wrapSelect(sort);
      const search = toolbar.querySelector('.xk-mihomo-groups-search');
      if (search) {
        search.classList.add('xk-mihomo-menu-control-only');
        params.content.append(search);
      }
      const latencyPreset = byId('mihomo-clash-latency-preset');
      const hiddenToggle = toolbar.querySelector('.xk-mihomo-groups-hidden-toggle');
      const disconnectToggle = toolbar.querySelector('.xk-mihomo-groups-disconnect-toggle');
      order.classList.add('xk-mihomo-menu-control-only');
      params.content.append(modeField, order);
      if (latencyPreset) {
        const latency = create('label', 'xk-mihomo-toolbar-field xk-mihomo-menu-control-only');
        latency.append(create('span', '', 'Задержка'), latencyPreset);
        wrapSelect(latencyPreset);
        params.content.append(latency);
      }
      for (const toggle of [hiddenToggle, disconnectToggle]) {
        if (!toggle) continue;
        toggle.classList.add('xk-mihomo-menu-control-only');
        params.content.append(toggle);
      }
      const sets = create('button', 'xk-mihomo-menu-action xk-mihomo-menu-control-only');
      sets.type = 'button';
      sets.id = 'mihomo-clash-server-sets';
      sets.setAttribute('aria-haspopup', 'dialog');
      setIcon(sets, 'list-details', { label: 'Наборы серверов' });
      params.content.append(sets);
      const menuConfig = create('button', 'xk-mihomo-menu-action');
      menuConfig.type = 'button';
      menuConfig.setAttribute('aria-controls', 'mihomo-clash-panel-config');
      setIcon(menuConfig, 'settings', { label: 'Конфигурация' });
      menuConfig.addEventListener('click', () => config?.click());
      params.content.append(menuConfig);
      if (strip) params.content.append(strip);
      const searchInput = byId('mihomo-clash-groups-filter');
      if (searchInput) searchInput.placeholder = 'Группа, узел или IP';
      if (diagnosticsTabs) {
        diagnosticsTabs.classList.add('xk-mihomo-diagnostics-toolbar-tabs');
      }
      const collapse = byId('mihomo-clash-groups-collapse');
      if (collapse) collapse.before(params.container);
      else toolbar.append(params.container);
      if (diagnosticsTabs) params.container.after(diagnosticsTabs);
      params.container.after(summaryToggle);
      const count = byId('mihomo-clash-groups-count');
      if (count) count.remove();
      const searchAnchor = document.createComment('desktop group search');
      search?.before(searchAnchor);
      const actionsAnchor = document.createComment('desktop IP and DNS actions');
      titleActions.before(actionsAnchor);
      let activeSubview = '';
      function syncSubview() {
        // A runtime-state mutation is also observed below. Do not close the
        // global service menu while the Mihomo facade changes state: the core
        // management button lives there, and closing it makes the underlying
        // workspace intercept the next click. Only the local parameters menu
        // needs to reset when the active Mihomo subview changes.
        const subview = mihomoView.querySelector('[data-mihomo-clash-subview][aria-selected="true"]')?.id || '';
        const subviewChanged = subview !== activeSubview;
        if (subview !== activeSubview && !params.content.hidden) {
          setMenuOpen(params, false);
        }
        activeSubview = subview;
        const control = byId('mihomo-clash-tab-control')?.getAttribute('aria-selected') === 'true';
        const configuration = config?.getAttribute('aria-selected') === 'true';
        const diagnostics = byId('mihomo-clash-tab-diagnostics')?.getAttribute('aria-selected') === 'true';
        const connections = byId('mihomo-clash-tab-connections')?.getAttribute('aria-selected') === 'true';
        const rules = byId('mihomo-clash-tab-rules')?.getAttribute('aria-selected') === 'true';
        const logs = byId('mihomo-clash-tab-logs')?.getAttribute('aria-selected') === 'true';
        if (config && tabs) {
          config.hidden = configuration;
          if (mobile.matches && config.parentElement !== params.content) menuConfig.after(config);
          else if (!mobile.matches && config.parentElement !== tabs) configHome.after(config);
          config.classList.toggle('xk-mihomo-menu-action', mobile.matches);
          if (mobile.matches) tabs.setAttribute('aria-owns', config.id);
          else tabs.removeAttribute('aria-owns');
        }
        menuConfig.hidden = mobile.matches || configuration;
        sets.hidden = !control || !!controlContent?.hidden;
        summaryToggle.hidden = !summary || !connections;
        let toolbarHost = workspaceHead;
        if (mobile.matches && connections) toolbarHost = byId('mihomo-clash-connections')?.querySelector('.xk-mihomo-connections-view-tabs');
        if (mobile.matches && rules) toolbarHost = byId('mihomo-clash-rules')?.querySelector('.xk-mihomo-rules-views');
        if (mobile.matches && logs) toolbarHost = byId('mihomo-clash-logs')?.querySelector('.xk-xlog-head');
        const toolbarMoved = toolbarHost && toolbar.parentElement !== toolbarHost;
        if (toolbarMoved) toolbarHost.append(toolbar);
        if (connections && (subviewChanged || toolbarMoved)) {
          setIcon(summaryToggle, 'statistics', { label: 'Сводка' });
        }
        if (subviewChanged) {
          setIcon(params.trigger, logs ? 'settings' : 'more');
          params.trigger.setAttribute('aria-label', logs ? 'Параметры Mihomo' : 'Настройки групп Mihomo');
          params.trigger.setAttribute('data-tooltip', logs ? 'Параметры Mihomo' : 'Настройки групп Mihomo');
        }
        titleActions.hidden = configuration;
        toolbar.hidden = configuration;
        if (!configuration && (subviewChanged || toolbarMoved)) recoverToolbarIcons(toolbar);
        if (diagnosticsTabs) diagnosticsTabs.hidden = !diagnostics;
        toolbar.dataset.controlReady = String(control && !controlContent?.hidden);
        const inlineSearch = mobile.matches && control;
        if (inlineSearch && search?.parentElement !== toolbar) toolbar.prepend(search);
        else if (!inlineSearch && search && search.parentElement !== params.content) searchAnchor.after(search);
        if (mobile.matches && titleActions.parentElement !== params.content) params.content.append(titleActions);
        else if (!mobile.matches && titleActions.parentElement !== workspaceHead) actionsAnchor.after(titleActions);
        if (configuration) {
          byId('mihomo-clash-tab-control').tabIndex = 0;
          if (subviewChanged) mihomoView.querySelector('[data-xk-toggle="mihomo-card"]')?.focus({ preventScroll: true });
        }
        if (subviewChanged && mobile.matches) window.scrollTo(0, 0);
      }
      if (tabs) new MutationObserver(syncSubview).observe(tabs, { attributes: true, attributeFilter: ['aria-selected'], subtree: true });
      if (config) new MutationObserver(syncSubview).observe(config, { attributes: true, attributeFilter: ['aria-selected'] });
      if (controlContent) new MutationObserver(syncSubview).observe(controlContent, { attributes: true, attributeFilter: ['hidden'] });
      mobile.addEventListener('change', syncSubview);
      syncSubview();
    }
  }
  function syncService() {
    const state = byId('xkeen-service-lamp')?.dataset.state || 'pending';
    const text = byId('xkeen-service-text')?.textContent.trim() || 'Проверка статуса';
    branding.dataset.serviceState = state;
    service.trigger.setAttribute('aria-label', `Xkeen UI: ${text}. Управление сервисом`);
    service.trigger.setAttribute('data-tooltip', `${text}. Управление сервисом`);
  }
  const lamp = byId('xkeen-service-lamp');
  if (lamp) new MutationObserver(syncService).observe(lamp, { attributes: true });
  const status = byId('xkeen-service-text');
  if (status) new MutationObserver(syncService).observe(status, { childList: true, characterData: true, subtree: true });
  syncService();
  function syncView(name) {
    const focused = (document.activeElement && document.activeElement !== document.body
      && document.activeElement !== document.documentElement) ? document.activeElement : null;
    const active = compactViews.has(name);
    const focusedMove = focused && active
      ? moves.find(({ node }) => node === focused || node.contains(focused))
      : null;
    const focusedMenu = focusedMove
      ? menus.find((menu) => menu.content === focusedMove.target)
      : null;
    closeMenus(false, focusedMenu);
    // A focused legacy control may be moved into a compact-header popover
    // during startup. Keep its destination visible so the browser can retain
    // and restore focus instead of silently falling back to <body>.
    if (focusedMenu) setMenuOpen(focusedMenu, true);
    document.body.classList.toggle('xk-operator-header-active', active);
    document.body.classList.toggle('xk-routing-header-active', name === 'routing');
    document.body.classList.toggle('xk-mihomo-header-active', name === 'mihomo');
    if (name === 'mihomo') {
      const toolbar = mihomoView?.querySelector('.xk-mihomo-groups-toolbar:not([hidden])');
      if (toolbar) recoverToolbarIcons(toolbar);
    }
    document.body.classList.toggle('xk-xray-logs-header-active', name === 'xray-logs');
    document.body.classList.toggle('xk-files-header-active', name === 'files');
    for (const { node, target, anchor } of moves) {
      if (active && node.parentNode !== target) target.append(node);
      else if (!active && anchor.nextSibling !== node) anchor.after(node);
    }
    syncHeaderResources();
    positionMobileMenu();
    if (focused && focused.isConnected && document.activeElement !== focused
      && typeof focused.focus === 'function') {
      try { focused.focus({ preventScroll: true }); } catch (_) {}
    }
    service.trigger.tabIndex = active ? 0 : -1;
    // Controls moved between the header and its menus: the notification bell
    // finds its place again.
    document.dispatchEvent(new CustomEvent('xkeen:header-shell-changed'));
  }
  document.addEventListener('xkeen:panel-view-changed', (event) => syncView(event.detail?.view));
  syncView(document.querySelector('.top-tab-btn.active[data-view]')?.dataset.view);
  releaseHeaderPaintGuard();
}

// Kept for integrations that imported the first, Mihomo-specific name.
export const initMihomoOperatorHeader = initPanelOperatorHeader;
