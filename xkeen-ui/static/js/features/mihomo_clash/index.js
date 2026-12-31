import {
  applyMihomoClashMigration,
  fetchMihomoClashStatus,
  fetchMihomoClashGroups,
  previewMihomoClashMigration,
  setMihomoClashRuntimeMode,
} from './client.js';
import { confirmMihomoAction } from '../mihomo_runtime.js';
import { animateScreenEnter, cancelAnimation, syncTabIndicator } from 'xk-core/js/pages/screen_motion.js';
import {
  activateMihomoClashGroups,
  deactivateMihomoClashGroups,
  initMihomoClashGroups,
  invalidateMihomoClashGroups,
  setMihomoClashGroupsRuntimeMode,
} from './groups.js';
import {
  activateMihomoClashEgress,
  deactivateMihomoClashEgress,
  initMihomoClashEgress,
} from './egress.js';
import {
  activateMihomoClashDns,
  deactivateMihomoClashDns,
  initMihomoClashDns,
} from './dns.js';
import {
  activateMihomoClashConnections,
  deactivateMihomoClashConnections,
  initMihomoClashConnections,
  setMihomoRuleFilter,
} from './connections.js';
import {
  activateMihomoClashRules,
  deactivateMihomoClashRules,
  focusMihomoClashRule,
  initMihomoClashRules,
} from './rules.js';
import {
  activateMihomoClashLogs,
  deactivateMihomoClashLogs,
  initMihomoClashLogs,
} from './logs.js';
import {
  activateMihomoClashDiagnostics,
  deactivateMihomoClashDiagnostics,
  initMihomoClashDiagnostics,
} from './diagnostics.js';
import {
  closeMihomoTelemetry,
  connectMihomoTelemetry,
  subscribeMihomoTelemetry,
} from './telemetry.js';
import {
  mihomoClashStateCopy,
  normalizeMihomoClashState,
  normalizeMihomoClashSubview,
} from './state.js';

let initialized = false;
let active = false;
let visible = true;
let currentSubview = 'control';
let statusPayload = null;
let statusLoadedAt = 0;
let statusRequest = null;
let requestSequence = 0;
let migrationBusy = false;
let migrationPreviewId = '';
let assistantKind = '';
let runtimeMode = '';
let runtimeModeBusy = false;
const RUNTIME_MODES = new Set(['rule', 'global', 'direct']);
const STATUS_FRESH_MS = 5000;
const RUNTIME_MODE_LABELS = Object.freeze({
  rule: 'По правилам',
  global: 'Через GLOBAL',
  direct: 'Напрямую',
});

function byId(id) {
  return document.getElementById(id);
}

function runtimeRoot() {
  return byId('mihomo-clash-runtime');
}

function configRoot() {
  return byId('mihomo-clash-panel-config');
}

function setText(id, value) {
  const element = byId(id);
  if (element) element.textContent = String(value ?? '');
}

function setHidden(element, hidden) {
  if (!element) return;
  element.hidden = !!hidden;
  element.setAttribute('aria-hidden', hidden ? 'true' : 'false');
}

function closeRuntimeModeMenu({ focus = false } = {}) {
  const menu = byId('mihomo-clash-mode-menu');
  const trigger = byId('mihomo-clash-status-mode');
  setHidden(menu, true);
  trigger?.setAttribute('aria-expanded', 'false');
  if (focus) trigger?.focus();
}

function renderRuntimeModeSwitch(payload = statusPayload) {
  const nextMode = String(payload?.runtime?.mode || runtimeMode || '').toLowerCase();
  runtimeMode = RUNTIME_MODES.has(nextMode) ? nextMode : '';
  const trigger = byId('mihomo-clash-status-mode');
  const supported = payload?.capabilities?.runtime_mode_switch === true;
  if (trigger) {
    trigger.disabled = runtimeModeBusy || !supported || !runtimeMode;
    trigger.setAttribute('aria-label', runtimeMode
      ? `Текущий режим Mihomo: ${RUNTIME_MODE_LABELS[runtimeMode]}. Изменить режим маршрутизации`
      : 'Режим Mihomo недоступен');
  }
  setText('mihomo-clash-status-mode-value', runtimeMode ? RUNTIME_MODE_LABELS[runtimeMode] : 'Режим —');
  document.querySelectorAll('[data-mihomo-runtime-mode]').forEach((button) => {
    const selected = button.dataset.mihomoRuntimeMode === runtimeMode;
    button.setAttribute('aria-checked', selected ? 'true' : 'false');
    button.classList.toggle('is-current', selected);
    button.disabled = runtimeModeBusy;
  });
  if (!supported) closeRuntimeModeMenu();
}

function toggleRuntimeModeMenu() {
  const menu = byId('mihomo-clash-mode-menu');
  const trigger = byId('mihomo-clash-status-mode');
  if (!menu || !trigger || trigger.disabled) return;
  const opening = menu.hidden;
  setHidden(menu, !opening);
  trigger.setAttribute('aria-expanded', opening ? 'true' : 'false');
  if (opening) menu.querySelector(`[data-mihomo-runtime-mode="${runtimeMode}"]`)?.focus();
}

async function changeRuntimeMode(nextMode) {
  const mode = String(nextMode || '').toLowerCase();
  if (runtimeModeBusy || !RUNTIME_MODES.has(mode) || mode === runtimeMode) {
    closeRuntimeModeMenu();
    return false;
  }
  const copy = {
    rule: ['По правилам', 'Новый трафик снова будет распределяться по правилам Mihomo.'],
    global: ['Через GLOBAL', 'Весь новый трафик устройств сети будет направлен через стратегию GLOBAL.'],
    direct: ['Напрямую', 'Весь новый трафик устройств сети обойдёт правила и прокси.'],
  }[mode];
  if (mode !== 'rule') {
    const accepted = await confirmMihomoAction({
      title: `Включить режим «${copy[0]}»?`,
      message: copy[1],
      details: 'Уже открытые соединения могут продолжить прежний маршрут. config.yaml не изменяется.',
      okText: 'Переключить',
      cancelText: 'Отменить',
      danger: mode === 'direct',
    }, `Переключить Mihomo в режим ${mode}?`);
    if (!accepted) return false;
  }
  closeRuntimeModeMenu();
  runtimeModeBusy = true;
  renderRuntimeModeSwitch();
  try {
    const result = await setMihomoClashRuntimeMode(mode);
    if (!result?.reconciled || result?.mode !== mode) throw new Error('Mihomo не подтвердил новый режим.');
    runtimeMode = mode;
    if (statusPayload?.runtime) statusPayload.runtime.mode = mode;
    setMihomoClashGroupsRuntimeMode(mode);
    renderRuntimeModeSwitch();
    try { window.toast(`Режим Mihomo: ${copy[0]}. config.yaml не изменён.`, 'success'); } catch (error) {}
    return true;
  } catch (error) {
    try { window.toast(error?.message || 'Не удалось переключить режим Mihomo.', 'error'); } catch (toastError) {}
    await refreshMihomoClashStatus({ reason: 'runtime-mode-error' });
    return false;
  } finally {
    runtimeModeBusy = false;
    renderRuntimeModeSwitch();
  }
}

function stateTone(state) {
  if (state === 'ready') return 'positive';
  if (state === 'loading' || state === 'idle' || state === 'paused') return 'neutral';
  if (state === 'controller_missing' || state === 'not_configured' || state === 'controller_conflict' || state === 'core_stopped') return 'warning';
  return 'danger';
}

function renderStatus(state, payload = null, initialGroups = null) {
  const root = runtimeRoot();
  if (!root) return;
  const copy = mihomoClashStateCopy(state);
  root.dataset.mihomoClashState = state;
  root.dataset.tone = stateTone(state);
  const statusStrip = byId('mihomo-clash-status-strip');
  if (statusStrip) statusStrip.dataset.tone = root.dataset.tone;
  root.setAttribute('aria-busy', state === 'loading' ? 'true' : 'false');
  setText('mihomo-clash-status-label', copy[0]);
  const statusLabel = byId('mihomo-clash-status-label');
  if (statusLabel) {
    const retrySuggested = !['ready', 'loading', 'idle', 'paused'].includes(state);
    statusLabel.classList.toggle('is-retry-suggested', retrySuggested);
    statusLabel.disabled = state === 'loading';
    statusLabel.setAttribute('aria-label', retrySuggested
      ? 'Проверить Mihomo API снова'
      : 'Проверить Mihomo API');
  }
  setText('mihomo-clash-control-title', copy[1]);
  setText('mihomo-clash-control-message', copy[2]);

  const version = payload && payload.core ? String(payload.core.version || '') : '';
  // `/version` already returns a branded value such as “Mihomo Meta v1.19.12”.
  // Prefixing it again made the compact status strip repeat “Mihomo”.
  setText('mihomo-clash-status-version', version || 'Версия —');
  renderRuntimeModeSwitch(payload);
  if (state === 'ready' && active && visible && currentSubview === 'connections'
      && payload?.capabilities?.telemetry_stream === true) {
    connectMihomoTelemetry({ enabled: true });
  } else if (state !== 'loading') {
    closeMihomoTelemetry(state === 'paused' ? 'paused' : 'fallback');
  }

  const stateBox = byId('mihomo-clash-control-state');
  const content = byId('mihomo-clash-control-content');
  // Keep the search and grid in place through both the status and groups requests.
  const showGrid = state === 'ready' || state === 'idle'
    || (state === 'loading' && (!payload || normalizeMihomoClashState(payload) === 'ready'));
  setHidden(stateBox, showGrid);
  setHidden(content, !showGrid);
  if (state === 'ready' && active && visible && currentSubview === 'control') {
    activateMihomoClashGroups(payload?.capabilities || {}, runtimeMode, version, initialGroups);
    activateMihomoClashEgress();
    activateMihomoClashDns({
      ...(payload?.capabilities || {}),
      capability_details: payload?.capability_details || {},
    });
  } else if (currentSubview !== 'control' || state !== 'loading') {
    deactivateMihomoClashGroups();
    deactivateMihomoClashEgress();
    deactivateMihomoClashDns();
  }
  if (state === 'ready' && active && visible && currentSubview === 'connections') {
    activateMihomoClashConnections(payload?.capabilities || {});
  } else if (currentSubview !== 'connections' || state !== 'loading') {
    deactivateMihomoClashConnections();
  }
  if (state === 'ready' && active && visible && currentSubview === 'rules') {
    activateMihomoClashRules(payload?.capabilities || {});
  } else if (currentSubview !== 'rules' || state !== 'loading') {
    deactivateMihomoClashRules();
  }
  if (state === 'ready' && active && visible && currentSubview === 'logs') {
    activateMihomoClashLogs(payload?.capabilities || {}, payload?.runtime || {});
  } else if (currentSubview !== 'logs' || state !== 'loading') {
    deactivateMihomoClashLogs();
  }
  if (state === 'ready' && active && visible && currentSubview === 'diagnostics') {
    activateMihomoClashDiagnostics();
  } else if (currentSubview !== 'diagnostics' || state !== 'loading') {
    deactivateMihomoClashDiagnostics();
  }

  const openConfig = document.querySelector('[data-mihomo-clash-action="open-config"]');
  if (openConfig) {
    openConfig.hidden = !['controller_missing', 'not_configured', 'blocked', 'unauthorized'].includes(state);
  }
  const setupUnix = document.querySelector('[data-mihomo-clash-action="setup-unix"]');
  if (setupUnix) {
    setupUnix.hidden = !['controller_missing', 'not_configured', 'blocked'].includes(state);
    setupUnix.disabled = state === 'loading' || migrationBusy;
  }
  const warning = byId('mihomo-clash-security-warning');
  // A security migration used to trigger a one-click "protect" assistant.
  // Keep the status payload for diagnostics, but do not offer or run that
  // migration automatically: controller access is intentionally left under
  // the user's control so Xkeen and Zashboard can coexist.
  // The legacy payload?.security?.migration_required field is ignored on
  // purpose; it remains available only for backwards-compatible diagnostics.
  const setupRequired = !!(payload?.security?.setup_required);
  const nextAssistantKind = setupRequired ? 'setup' : '';
  if (warning) warning.dataset.kind = nextAssistantKind;
  if (nextAssistantKind === 'setup') {
    setText('mihomo-clash-assistant-title', 'Нужно один раз включить Mihomo API');
    setText('mihomo-clash-assistant-message', 'Панель сама создаст backup, добавит локальный API, проверит конфиг, перезапустит Mihomo и проверит подключение.');
    setText('mihomo-clash-assistant-button', 'Включить API');
  }
  setText('mihomo-clash-assistant-value', setupRequired
    ? 'Настройка API выполняется только после вашего подтверждения.'
    : 'Настройки controller и доступ из LAN не изменяются. Совместимо с Zashboard.');
  assistantKind = nextAssistantKind;
  setHidden(warning, !nextAssistantKind);
}

function migrationTransport() {
  if (assistantKind === 'repair-unix') return 'unix-repair';
  return String(byId('mihomo-clash-migration-transport')?.value || 'tcp-loopback');
}

function setMigrationStatus(message, error = false) {
  const target = byId('mihomo-clash-migration-status');
  if (!target) return;
  target.textContent = String(message || '');
  target.dataset.tone = error ? 'danger' : 'neutral';
}

async function refreshMigrationPreview() {
  if (migrationBusy) return false;
  migrationBusy = true;
  setMigrationBusy(true);
  setMigrationStatus('Проверяем активную конфигурацию…');
  try {
    const payload = await previewMihomoClashMigration(migrationTransport());
    const preview = payload?.preview || {};
    migrationPreviewId = String(preview.preview_id || '');
    const list = byId('mihomo-clash-migration-changes');
    if (list) {
      list.replaceChildren(...(Array.isArray(preview.changes) ? preview.changes : []).map((change) => {
        const item = document.createElement('li');
        item.textContent = String(change || '');
        return item;
      }));
    }
    setMigrationStatus('Готово к настройке. До нажатия кнопки config.yaml не меняется.');
    return true;
  } catch (error) {
    migrationPreviewId = '';
    setMigrationStatus(error?.message || 'Не удалось проверить конфигурацию.', true);
    return false;
  } finally {
    migrationBusy = false;
    setMigrationBusy(false);
  }
}

function setMigrationBusy(busy) {
  const apply = byId('mihomo-clash-migration-apply');
  const close = document.querySelector('[data-mihomo-clash-action="migration-close"]');
  if (apply) apply.disabled = !!busy || !migrationPreviewId;
  if (close) close.disabled = !!busy;
}

function renderMigrationAssistantCopy() {
  const setup = assistantKind === 'setup';
  const unixRepair = assistantKind === 'repair-unix';
  setText('mihomo-clash-migration-title', unixRepair ? 'Добавить Unix socket Mihomo API' : 'Включить Mihomo API');
  setText('mihomo-clash-migration-description', unixRepair
    ? 'Панель добавит external-controller-unix: ./mihomo-api.sock, создаст backup, проверит конфиг и перезапустит Mihomo.'
    : (setup
      ? 'Одна кнопка — backup, проверка, сохранение, перезапуск и контроль подключения.'
      : 'Автоматическая защита отключена. Настройте controller вручную в конфигурации.'));
  setText('mihomo-clash-migration-apply', unixRepair ? 'Добавить Unix socket' : 'Настроить и включить API');
}

async function openMigrationPreview(kind = 'setup') {
  // The migration endpoint can still be used for initial API setup, but the
  // former security-migration path is intentionally unavailable in the UI.
  if (kind !== 'setup' && kind !== 'repair-unix') return false;
  assistantKind = kind;
  const transport = byId('mihomo-clash-migration-transport');
  if (transport && kind === 'repair-unix') transport.value = 'unix';
  renderMigrationAssistantCopy();
  setHidden(byId('mihomo-clash-migration'), false);
  const ready = await refreshMigrationPreview();
  if (ready) return applyMigration();
  return false;
}

async function applyMigration() {
  if (migrationBusy || !migrationPreviewId) return false;
  const setup = assistantKind === 'setup';
  const unixRepair = assistantKind === 'repair-unix';
  if (!setup && !unixRepair) return false;
  const confirmed = window.confirm(unixRepair
    ? 'Добавить Unix socket в config.yaml, создать backup и перезапустить Mihomo?'
    : 'Панель создаст backup, настроит локальный Mihomo API и перезапустит Mihomo. Продолжить?');
  if (!confirmed) return false;
  migrationBusy = true;
  setMigrationBusy(true);
  setMigrationStatus('Создаём backup, проверяем конфиг и перезапускаем Mihomo…');
  try {
    const payload = await applyMihomoClashMigration(migrationTransport(), migrationPreviewId);
    try {
      document.dispatchEvent(new CustomEvent('xkeen:mihomo-config-changed', {
        detail: { reason: 'security-migration' },
      }));
    } catch (error) {}
    setMigrationStatus(payload?.api_ready
      ? 'Готово. Mihomo API подключён и защищён.'
      : 'Настройка сохранена. Проверяем подключение Mihomo API…');
    statusPayload = null;
    window.setTimeout(async () => {
      const ready = await refreshMihomoClashStatus({ reason: 'migration' });
      if (ready && statusPayload?.state === 'ready') {
        setHidden(byId('mihomo-clash-migration'), true);
      }
    }, payload?.api_ready ? 300 : 1500);
    return true;
  } catch (error) {
    const saved = error?.data?.saved === true;
    setMigrationStatus(saved
      ? 'Настройка сохранена, но Mihomo не запустился. Попробуйте обычный перезапуск; backup уже создан.'
      : (error?.message || 'Настройка не применена.'), true);
    return false;
  } finally {
    migrationBusy = false;
    setMigrationBusy(false);
  }
}

function abortStatusRequest() {
  requestSequence += 1;
  const request = statusRequest;
  statusRequest = null;
  if (request && request.controller) {
    try { request.controller.abort(); } catch (error) {}
  }
}

export async function refreshMihomoClashStatus(options = {}) {
  if (!active || currentSubview === 'config' || !visible) return false;
  if (options.reuseFresh && currentSubview === 'control'
      && normalizeMihomoClashState(statusPayload) === 'ready'
      && Date.now() - statusLoadedAt < STATUS_FRESH_MS) {
    renderStatus('ready', statusPayload);
    return true;
  }
  abortStatusRequest();
  const sequence = ++requestSequence;
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  statusRequest = { controller, sequence };
  renderStatus('loading', statusPayload);

  try {
    const status = fetchMihomoClashStatus({
      signal: controller ? controller.signal : undefined,
      reason: options.reason || 'manual',
    });
    // Both endpoints validate the controller independently. Buffer the first
    // groups response until the status confirms that the workspace is ready.
    let initialGroups = null;
    if (currentSubview === 'control' && !statusPayload) {
      const result = fetchMihomoClashGroups({ signal: controller?.signal }).then(
        data => ({ data }),
        error => ({ error }),
      );
      initialGroups = { controller, result };
    }
    const payload = await status;
    if (!active || !visible || currentSubview === 'config' || sequence !== requestSequence) return false;
    statusPayload = payload && typeof payload === 'object' ? payload : null;
    statusLoadedAt = Date.now();
    const state = normalizeMihomoClashState(statusPayload);
    if (state !== 'ready') controller?.abort();
    renderStatus(state, statusPayload, initialGroups);
    return true;
  } catch (error) {
    if (controller && controller.signal.aborted) return false;
    if (sequence !== requestSequence) return false;
    controller?.abort();
    statusLoadedAt = 0;
    renderStatus('error', statusPayload);
    return false;
  } finally {
    if (statusRequest && statusRequest.sequence === sequence) statusRequest = null;
  }
}

function applySubview(name, options = {}) {
  const next = normalizeMihomoClashSubview(name);
  if (next === currentSubview && options.reason !== 'init') return next;
  const tabs = [...document.querySelectorAll('[data-mihomo-clash-subview]')];
  const direction = tabs.findIndex(button => button.dataset.mihomoClashSubview === next)
    - tabs.findIndex(button => button.dataset.mihomoClashSubview === currentSubview);
  if (currentSubview === 'config') {
    statusLoadedAt = 0;
    invalidateMihomoClashGroups();
  }
  currentSubview = next;
  document.querySelectorAll('[data-mihomo-clash-subview]').forEach((button) => {
    const selected = button.dataset.mihomoClashSubview === next;
    button.classList.toggle('is-active', selected);
    button.setAttribute('aria-selected', selected ? 'true' : 'false');
    button.tabIndex = selected ? 0 : -1;
  });
  syncTabIndicator(document.querySelector('.xk-mihomo-workspace-tabs'));

  document.querySelectorAll('[data-mihomo-clash-panel]').forEach((panel) => {
    setHidden(panel, panel.dataset.mihomoClashPanel !== next);
    if (panel.hidden) cancelAnimation(panel);
    else if (options.reason !== 'init') animateScreenEnter(panel, direction);
  });
  setHidden(runtimeRoot(), next === 'config');
  if (next === 'config') {
    closeMihomoTelemetry('paused');
    abortStatusRequest();
    deactivateMihomoClashGroups();
    deactivateMihomoClashEgress();
    deactivateMihomoClashDns();
    deactivateMihomoClashConnections();
    deactivateMihomoClashRules();
    deactivateMihomoClashLogs();
    deactivateMihomoClashDiagnostics();
    try {
      document.dispatchEvent(new CustomEvent('xkeen:mihomo-config-subview-shown', {
        detail: { reason: options.reason || 'subview' },
      }));
    } catch (error) {}
  } else if (active && visible) {
    if (next !== 'connections') closeMihomoTelemetry('paused');
    if (next !== 'control') deactivateMihomoClashGroups();
    if (next !== 'control') deactivateMihomoClashEgress();
    if (next !== 'control') deactivateMihomoClashDns();
    if (next !== 'connections') deactivateMihomoClashConnections();
    if (next !== 'rules') deactivateMihomoClashRules();
    if (next !== 'logs') deactivateMihomoClashLogs();
    if (next !== 'diagnostics') deactivateMihomoClashDiagnostics();
    void refreshMihomoClashStatus({ reason: options.reason || 'subview' });
  }
  return next;
}

function focusSiblingTab(current, direction) {
  const tabs = Array.from(document.querySelectorAll('[data-mihomo-clash-subview]:not([aria-disabled="true"])'))
    .filter((tab) => tab.getClientRects().length > 0);
  const index = tabs.indexOf(current);
  if (index < 0 || !tabs.length) return;
  const nextIndex = (index + direction + tabs.length) % tabs.length;
  const next = tabs[nextIndex];
  if (next && typeof next.focus === 'function') next.focus();
}

function bindWorkspace() {
  const root = byId('view-mihomo');
  if (!root || root.dataset.mihomoClashWorkspaceBound === '1') return;
  root.dataset.mihomoClashWorkspaceBound = '1';
  root.addEventListener('click', (event) => {
    const target = event.target && event.target.closest ? event.target.closest('[data-mihomo-clash-subview], [data-mihomo-clash-action], [data-mihomo-runtime-mode]') : null;
    if (!target) return;
    if (target.getAttribute('aria-disabled') === 'true') return;
    const subview = target.dataset.mihomoClashSubview;
    const action = target.dataset.mihomoClashAction;
    if (subview) applySubview(subview, { reason: 'click' });
    if (action === 'retry') void refreshMihomoClashStatus({ reason: 'retry' });
    if (action === 'setup-unix') void openMigrationPreview('repair-unix');
    if (action === 'open-config') applySubview('config', { reason: 'diagnostic' });
    if (action === 'migration-preview') void openMigrationPreview();
    if (action === 'migration-refresh') void refreshMigrationPreview();
    if (action === 'migration-apply') void applyMigration();
    if (action === 'migration-close') setHidden(byId('mihomo-clash-migration'), true);
    if (action === 'mode-menu') toggleRuntimeModeMenu();
    const mode = target.dataset.mihomoRuntimeMode;
    if (mode) void changeRuntimeMode(mode);
  });
  root.addEventListener('change', (event) => {
    if (event.target?.id === 'mihomo-clash-migration-transport') {
      migrationPreviewId = '';
      void refreshMigrationPreview();
    }
  });
  root.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !byId('mihomo-clash-mode-menu')?.hidden) {
      event.preventDefault();
      closeRuntimeModeMenu({ focus: true });
      return;
    }
    const modeItem = event.target?.closest?.('[data-mihomo-runtime-mode]');
    if (modeItem && ['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      const items = Array.from(byId('mihomo-clash-mode-menu')?.querySelectorAll('[data-mihomo-runtime-mode]:not(:disabled)') || []);
      if (!items.length) return;
      const index = items.indexOf(modeItem);
      const nextIndex = event.key === 'Home' ? 0
        : event.key === 'End' ? items.length - 1
          : (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
      items[nextIndex]?.focus();
      return;
    }
    const tab = event.target && event.target.closest ? event.target.closest('[data-mihomo-clash-subview]') : null;
    if (!tab) return;
    if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
      event.preventDefault();
      focusSiblingTab(tab, event.key === 'ArrowRight' ? 1 : -1);
    } else if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      if (tab.getAttribute('aria-disabled') !== 'true') applySubview(tab.dataset.mihomoClashSubview, { reason: 'keyboard' });
    }
  });
  document.addEventListener('click', (event) => {
    if (!event.target?.closest?.('#mihomo-clash-mode-switch')) closeRuntimeModeMenu();
  });
  root.addEventListener('xkeen:mihomo-clash-open-rule', (event) => {
    applySubview('rules', { reason: 'connection-rule' });
    focusMihomoClashRule(event.detail?.rule, event.detail?.payload);
  });
  root.addEventListener('xkeen:mihomo-clash-open-rule-connections', (event) => {
    applySubview('connections', { reason: 'rule-connections' });
    setMihomoRuleFilter(event.detail?.type, event.detail?.payload);
  });
}

function bindVisibility() {
  if (document.documentElement.dataset.mihomoClashVisibilityBound === '1') return;
  document.documentElement.dataset.mihomoClashVisibilityBound = '1';
  document.addEventListener('xkeen:mihomo-config-changed', () => {
    statusLoadedAt = 0;
    invalidateMihomoClashGroups();
  });
  document.addEventListener('visibilitychange', () => {
    visible = document.visibilityState !== 'hidden';
    if (!visible) {
      closeMihomoTelemetry('paused');
      abortStatusRequest();
      deactivateMihomoClashGroups();
      deactivateMihomoClashEgress();
      deactivateMihomoClashDns();
      deactivateMihomoClashConnections();
      deactivateMihomoClashRules();
      deactivateMihomoClashLogs();
      deactivateMihomoClashDiagnostics();
      if (active && currentSubview !== 'config') renderStatus('paused', statusPayload);
    } else if (active && currentSubview !== 'config') {
      void refreshMihomoClashStatus({ reason: 'visibility', reuseFresh: true });
    }
  });
}

export function initMihomoClashWorkspace() {
  if (initialized) return true;
  if (!runtimeRoot() || !configRoot()) return false;
  initialized = true;
  visible = document.visibilityState !== 'hidden';
  bindWorkspace();
  bindVisibility();
  initMihomoClashGroups();
  initMihomoClashEgress();
  initMihomoClashDns();
  initMihomoClashConnections();
  initMihomoClashRules();
  initMihomoClashLogs();
  initMihomoClashDiagnostics();
  subscribeMihomoTelemetry(({ state, frame }) => {
    const target = byId('mihomo-clash-telemetry-state');
    if (!target) return;
    const labels = {
      live: 'Telemetry · live', connecting: 'Telemetry · подключение',
      reconnecting: 'Telemetry · reconnecting', stale: 'Telemetry · stale',
      paused: 'Telemetry · paused', fallback: 'Telemetry · fallback', error: 'Telemetry · error',
    };
    target.textContent = labels[state] || `Telemetry · ${state}`;
    target.dataset.state = state;
    const receivedAt = Number(frame?.received_at_ms) || 0;
    const tooltip = receivedAt
      ? `Последний успешный кадр: ${new Date(receivedAt).toLocaleString('ru-RU')}`
      : 'Последний успешный кадр ещё не получен';
    // The global tooltip runtime migrates `title` into `data-tooltip` only
    // once. Update its canonical attribute directly so an initial paused
    // replay cannot leave a stale "not received" message after live frames.
    target.setAttribute('data-tooltip', tooltip);
    target.removeAttribute('title');
  });
  renderStatus('idle', null);
  applySubview(currentSubview, { reason: 'init' });
  return true;
}

export function activateMihomoClashWorkspace(options = {}) {
  if (!initMihomoClashWorkspace()) return false;
  // Restoring the active tab and the shell can both activate this workspace.
  // Let the first status request finish instead of aborting and restarting it.
  if (active && statusRequest) return true;
  active = true;
  if (currentSubview === 'config') return true;
  if (!visible) {
    renderStatus('paused', statusPayload);
    return true;
  }
  void refreshMihomoClashStatus({ reason: options.reason || 'activate', reuseFresh: true });
  return true;
}

export function deactivateMihomoClashWorkspace() {
  active = false;
  closeRuntimeModeMenu();
  abortStatusRequest();
  deactivateMihomoClashGroups();
  deactivateMihomoClashEgress();
  deactivateMihomoClashDns();
  deactivateMihomoClashConnections();
  deactivateMihomoClashRules();
  deactivateMihomoClashLogs();
  deactivateMihomoClashDiagnostics();
  closeMihomoTelemetry('paused');
  return true;
}

export function activateMihomoClashSubview(name, options = {}) {
  if (!initMihomoClashWorkspace()) return null;
  return applySubview(name, options);
}

export function getMihomoClashApi() {
  return mihomoClashApi;
}

export const mihomoClashApi = Object.freeze({
  init: initMihomoClashWorkspace,
  activate: activateMihomoClashWorkspace,
  deactivate: deactivateMihomoClashWorkspace,
  activateSubview: activateMihomoClashSubview,
  refreshStatus: refreshMihomoClashStatus,
  getState() {
    return Object.freeze({
      active,
      visible,
      subview: currentSubview,
      status: statusPayload,
    });
  },
});
