import { getRestartLogApi as getRestartLogFeatureApi } from './restart_log.js';
import {
  closeXkeenModal,
  confirmXkeenAction,
  dismissXkeenToast,
  getXkeenCommandJobApi,
  getXkeenModalApi,
  getXkeenUiShellApi,
  openXkeenModal,
  toastXkeen,
} from './xkeen_runtime.js';

let serviceStatusModuleApi = null;

(() => {
  // XKeen service status lamp + core selection modal
  // Public API:
  //   serviceStatusApi.init({ intervalMs?: number })
  //   serviceStatusApi.refresh({ silent?: boolean })
  //
  let _inited = false;
  let _pollTimer = null;
  let _coreModalLoading = false;
  let _shellUnsubscribe = null;
  let _activeControlPromise = null;
  let _activeStopRequestPromise = null;
  let _controlRequestSeq = 0;

  function hasServiceStatusHost() {
    return !!(
      $('xkeen-service-lamp') ||
      $('core-modal') ||
      $('xkeen-start-btn') ||
      $('xkeen-stop-btn') ||
      $('xkeen-restart-btn')
    );
  }


  function $(id) {
    return document.getElementById(id);
  }

  function getUiShellApi() {
    return getXkeenUiShellApi();
  }

  function getCommandJobApi() {
    try {
      const api = getXkeenCommandJobApi();
      return api && typeof api.waitForCommandJob === 'function' ? api : null;
    } catch (e) {}
    return null;
  }

  function getRestartLogApi() {
    try {
      const api = getRestartLogFeatureApi();
      return api && typeof api.load === 'function' ? api : null;
    } catch (e) {}
    return null;
  }

  function showModal(modal, source) {
    if (!modal) return false;
    return openXkeenModal(modal, source || 'service_status', true);
  }

  function hideModal(modal, source) {
    if (!modal) return false;
    return closeXkeenModal(modal, source || 'service_status', false);
  }

  function normalizeCore(core) {
    const value = String(core || '').trim().toLowerCase();
    if (!value) return '';
    return value === 'mihomo' ? 'mihomo' : 'xray';
  }

  function coreModuleId(core) {
    return normalizeCore(core) === 'xray' ? 'engine.xray' : 'engine.mihomo';
  }

  function coreHasManagementModule(core) {
    try {
      const ids = window.XKeen?.pageConfig?.frontendModules?.activeModuleIds;
      return Array.isArray(ids) && ids.includes(coreModuleId(core));
    } catch (e) {
      return true;
    }
  }

  function coreModuleNotice(core) {
    return `Ядро ${normalizeCore(core)} доступно, но модуль ${coreModuleId(core)} не установлен. После переключения установите его для управления и настроек.`;
  }

  function getCoreModal() {
    return $('core-modal');
  }

  function getCoreModalButtons() {
    try {
      return Array.from(document.querySelectorAll('#core-modal .core-option'));
    } catch (e) {}
    return [];
  }

  function getCoreModalButtonRow(btn) {
    try {
      return btn && typeof btn.closest === 'function' ? btn.closest('.xk-core-engine-row') : null;
    } catch (e) {}
    return null;
  }

  function getCoreModalButtonState(btn) {
    const row = getCoreModalButtonRow(btn);
    try {
      return (row && row.querySelector('.xk-core-option-state')) || (btn && btn.querySelector('.xk-core-option-state')) || null;
    } catch (e) {}
    return null;
  }

  function setCoreModalButtonVisible(btn, visible) {
    if (!btn) return;
    const nextDisplay = visible ? '' : 'none';
    btn.style.display = nextDisplay;
    const row = getCoreModalButtonRow(btn);
    if (row) row.style.display = nextDisplay;
  }

  function isCoreModalButtonVisible(btn) {
    const row = getCoreModalButtonRow(btn);
    return !!btn && btn.style.display !== 'none' && (!row || row.style.display !== 'none');
  }

  function getCoreModalCurrentCore() {
    const modal = getCoreModal();
    try {
      return modal && modal.dataset ? normalizeCore(modal.dataset.currentCore) : '';
    } catch (e) {}
    return '';
  }

  function setCoreModalCurrentCore(core) {
    const modal = getCoreModal();
    if (!modal || !modal.dataset) return '';
    const value = normalizeCore(core);
    if (value) modal.dataset.currentCore = value;
    else delete modal.dataset.currentCore;
    return value;
  }

  function setCoreModalStatus(message, state) {
    const statusEl = $('core-modal-status');
    if (!statusEl) return;
    statusEl.textContent = String(message || '');
    if (!statusEl.dataset) return;
    const nextState = String(state || '').trim();
    if (nextState) statusEl.dataset.state = nextState;
    else delete statusEl.dataset.state;
  }

  const CORE_LABELS = { xray: 'Xray', mihomo: 'Mihomo' };

  function coreLabel(core) {
    return CORE_LABELS[normalizeCore(core)] || 'Ядро';
  }

  function resetCoreModalUi() {
    _coreModalLoading = false;
    setCoreModalCurrentCore('');
    setCoreModalStatus('', '');

    const confirmBtn = $('core-modal-confirm-btn');
    const coreButtons = getCoreModalButtons();
    if (confirmBtn) confirmBtn.disabled = true;

    coreButtons.forEach((btn) => {
      btn.disabled = false;
      setCoreModalButtonVisible(btn, true);
      btn.classList.remove('active', 'is-current');
      delete btn.dataset.installed;
      const row = getCoreModalButtonRow(btn);
      if (row) row.classList.remove('active', 'is-current', 'is-disabled', 'is-absent');
      try { btn.setAttribute('aria-selected', 'false'); } catch (e) {}
      const stateEl = getCoreModalButtonState(btn);
      if (stateEl) stateEl.textContent = '…';
    });
  }

  // Only the chosen engine's build is shown under the tabs. An engine the
  // panel has no controls for gets a note that leads to the modules page.
  function showCoreModalEngine(core, installed) {
    const modal = getCoreModal();
    if (!modal) return;
    const value = normalizeCore(core);
    let shown = 0;
    modal.querySelectorAll('[data-core-source], [data-core-source-unavailable]').forEach((el) => {
      const match = !!value && normalizeCore(el.getAttribute('data-core-engine')) === value;
      el.hidden = !match;
      if (!match) return;
      shown += 1;
      const firstHint = el.querySelector('[data-core-first-install-hint]');
      if (firstHint) {
        const running = getCoreModalCurrentCore();
        firstHint.textContent = running && running !== value
          ? `${coreLabel(running)} продолжит работать.`
          : 'Установка не перезапустит службу XKeen.';
      }
      if (installed === true || installed === false) {
        const previousInstalled = el.dataset.coreInstalled;
        el.dataset.coreInstalled = String(installed);
        if (previousInstalled !== String(installed) && (previousInstalled !== undefined || !installed)) {
          el.dispatchEvent(new CustomEvent('xkeen:core-installation-state', { detail: { installed } }));
        }
        // The binary's own answer stands in when the source state has none.
        if (_coreVersions[value]) el.dataset.coreVersion = _coreVersions[value];
        const version = el.querySelector('[data-core-source-version]');
        if (version && version.textContent === 'не определена') {
          if (!installed) version.textContent = 'не установлено';
          else if (_coreVersions[value]) version.textContent = _coreVersions[value];
        }
      }
    });
    const empty = modal.querySelector('.xk-core-source-empty');
    if (empty) empty.hidden = true;
    const absent = modal.querySelector('[data-core-absent]');
    if (!absent) return;
    absent.hidden = !value || shown > 0;
    const textEl = absent.querySelector('[data-core-absent-text]');
    if (textEl && value) {
      const label = coreLabel(value);
      const moduleState = absent.dataset[`${value}ModuleState`];
      if (moduleState === 'not_installed') {
        textEl.textContent = `Модуль ${label} не установлен. Установите его на странице модулей.`;
      } else if (moduleState === 'disabled') {
        textEl.textContent = `Модуль ${label} выключен. Включите его на странице модулей.`;
      } else {
        textEl.textContent = installed
          ? `Ядро ${label} есть на роутере, но панель им не управляет. Откройте страницу модулей.`
          : `${label} не установлено на роутере. Откройте страницу модулей, чтобы проверить состояние модуля ${label}.`;
      }
    }
  }

  // A stopped service (or a crashed core) has no running engine: the button
  // of the window then picks the engine of the open tab and starts xkeen.
  function coreModalServiceStopped() {
    return !getCoreModalCurrentCore() && String(readShellSnapshot().serviceStatus || '') === 'stopped';
  }

  function coreModalStatusText(selectedCore, stopped) {
    const label = coreLabel(selectedCore);
    if (!stopped) return `Активным станет ${label}. Служба xkeen перезапустится.`;
    const last = _lastCore ? `Последним работало ядро ${coreLabel(_lastCore)}. ` : '';
    const action = selectedCore === _lastCore
      ? `Кнопка запустит службу с ${label}.`
      : `Кнопка выберет ${label} и запустит службу.`;
    return `Служба xkeen остановлена. ${last}${action}`;
  }

  function syncCoreModalSelectionUi() {
    const statusEl = $('core-modal-status');
    const confirmBtn = $('core-modal-confirm-btn');
    const coreButtons = getCoreModalButtons();
    if (!statusEl || !confirmBtn || !coreButtons.length) return;

    const currentCore = getCoreModalCurrentCore();
    const stopped = coreModalServiceStopped();
    let selectedCore = '';
    let selectedInstalled = null;

    coreButtons.forEach((btn) => {
      const core = normalizeCore(btn.getAttribute('data-core'));
      const isSelected = isCoreModalButtonVisible(btn) && btn.classList.contains('active');
      const isCurrent = !!core && core === currentCore;
      const known = btn.dataset.installed === 'true' || btn.dataset.installed === 'false';
      const installed = btn.dataset.installed === 'true';
      const row = getCoreModalButtonRow(btn);

      if (isSelected) {
        selectedCore = core;
        selectedInstalled = known ? installed : null;
      }

      btn.classList.toggle('is-current', isCurrent);
      if (row) {
        row.classList.toggle('active', isSelected);
        row.classList.toggle('is-current', isCurrent);
        row.classList.toggle('is-absent', known && !installed);
        row.classList.remove('is-disabled');
      }
      try {
        btn.setAttribute('aria-selected', isSelected ? 'true' : 'false');
        btn.tabIndex = isSelected ? 0 : -1;
      } catch (e) {}

      const stateEl = getCoreModalButtonState(btn);
      const wasActive = stopped && installed && core === _lastCore;
      if (stateEl && known) stateEl.textContent = isCurrent ? 'Активно' : wasActive ? 'Было активным' : installed ? 'Установлено' : 'Не установлено';
      const versionEl = btn.querySelector('[data-core-option-version]');
      if (versionEl) versionEl.textContent = installed ? shortVersion(_coreVersions[core]) : '';
    });

    showCoreModalEngine(selectedCore, selectedInstalled);

    const canSwitch = !!selectedCore && selectedInstalled === true && selectedCore !== currentCore && !_coreModalLoading;
    confirmBtn.hidden = !canSwitch;
    confirmBtn.disabled = !canSwitch;
    if (canSwitch) {
      confirmBtn.textContent = stopped ? `Запустить xkeen с ${coreLabel(selectedCore)}` : `Сделать ${coreLabel(selectedCore)} активным`;
    }
    announceCoreModalMainAction(canSwitch);

    const state = statusEl.dataset ? String(statusEl.dataset.state || '') : '';
    if (state === 'loading' || state === 'busy' || state === 'error') return;
    if (canSwitch) {
      setCoreModalStatus(coreModalStatusText(selectedCore, stopped), 'hint');
      return;
    }
    setCoreModalStatus('', '');
  }

  // The footer button is the main action of the window: while it is shown,
  // the update in the card of the engine steps back (core_source.js).
  function announceCoreModalMainAction(offered) {
    const modal = getCoreModal();
    if (!modal || !modal.dataset) return;
    const next = offered ? '1' : '';
    if ((modal.dataset.mainAction || '') === next) return;
    if (offered) modal.dataset.mainAction = next;
    else delete modal.dataset.mainAction;
    try { document.dispatchEvent(new CustomEvent('xkeen:core-modal-main-action')); } catch (e) {}
  }

  function readShellSnapshot() {
    const api = getUiShellApi();
    if (api) return api.getState();
    return {
      serviceStatus: '',
      currentCore: '',
      control: { pending: false, action: '', requestId: 0 },
      loading: {
        serviceStatus: false,
        currentCore: true,
      },
    };
  }

  function patchShellSnapshot(patch, meta) {
    const api = getUiShellApi();
    if (!api) return readShellSnapshot();
    return api.patchState(patch, meta);
  }

  function normalizeAction(action) {
    const value = String(action || '').trim().toLowerCase();
    return value === 'start' || value === 'stop' || value === 'restart' ? value : '';
  }

  function readControlSnapshot(snapshot) {
    const shell = snapshot || readShellSnapshot();
    const control = shell && shell.control ? shell.control : {};
    const requestId = Number(control.requestId);

    return {
      pending: !!control.pending,
      action: normalizeAction(control.action),
      requestId: Number.isFinite(requestId) ? Math.max(0, Math.floor(requestId)) : 0,
    };
  }

  function isControlPending() {
    return !!readControlSnapshot().pending;
  }

  function isActiveControlRequest(requestId) {
    const current = readControlSnapshot();
    return !!requestId && current.pending && current.requestId === Number(requestId);
  }

  function nextControlRequestId() {
    _controlRequestSeq += 1;
    return _controlRequestSeq;
  }

  function expectedStateForAction(action) {
    const normalized = normalizeAction(action);
    return normalized === 'stop' ? 'stopped' : 'running';
  }

  function sleep(ms) {
    return new Promise((resolve) => {
      setTimeout(resolve, Math.max(0, Number(ms) || 0));
    });
  }

  function applyServiceShellPatch(status, core, controlPatch, meta) {
    const metaOptions = meta && typeof meta === 'object' ? Object.assign({}, meta) : {};
    const patch = {};

    if (typeof status !== 'undefined') {
      patch.serviceStatus = String(status || '');
    }
    if (typeof core !== 'undefined') {
      patch.currentCore = normalizeCore(core);
    }
    if (controlPatch && typeof controlPatch === 'object' && !Array.isArray(controlPatch)) {
      patch.control = controlPatch;
    }

    if (metaOptions.loading && typeof metaOptions.loading === 'object') {
      patch.loading = metaOptions.loading;
    }

    try { delete metaOptions.loading; } catch (e) {}

    const snapshot = patchShellSnapshot(patch, metaOptions);
    if (!_shellUnsubscribe) {
      applyXkeenServiceShell(snapshot);
    }
    return snapshot;
  }

  function beginControlLifecycle(action) {
    const normalizedAction = normalizeAction(action);
    if (!normalizedAction) return null;

    const current = readShellSnapshot();
    const control = readControlSnapshot(current);
    if (control.pending) return null;

    const requestId = nextControlRequestId();
    applyServiceShellPatch('pending', current.currentCore, {
      pending: true,
      action: normalizedAction,
      requestId,
    }, {
      source: 'service_status_control_pending',
      action: normalizedAction,
      requestId,
      loading: { currentCore: true },
    });

    return {
      action: normalizedAction,
      requestId,
    };
  }

  async function fetchServiceStatusSnapshot() {
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const timer = controller
      ? setTimeout(() => {
          try { controller.abort(); } catch (e) {}
        }, 2500)
      : null;

    let res;
    try {
      res = await fetch('/api/xkeen/status', {
        cache: 'no-store',
        signal: controller ? controller.signal : undefined,
      });
      if (!res.ok) throw new Error('status http error: ' + res.status);
      const data = await res.json();
      return {
        serviceStatus: data && data.running ? 'running' : 'stopped',
        currentCore: normalizeCore(data && data.core ? data.core : null),
      };
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  async function clearRestartLogUi() {
    const restartLog = getRestartLogApi();
    if (!restartLog) return;
    try {
      if (typeof restartLog.prepareLiveStream === 'function') {
        restartLog.prepareLiveStream({ clear: true, reveal: true });
        return;
      }
    } catch (e) {}
    try {
      if (typeof restartLog.reveal === 'function') restartLog.reveal();
    } catch (e) {}
    try {
      if (typeof restartLog.clear === 'function') {
        restartLog.clear();
        return;
      }
    } catch (e) {}
    try {
      if (typeof restartLog.setRaw === 'function') restartLog.setRaw('');
    } catch (e2) {}
  }

  async function appendRestartLogUi(chunk) {
    if (!chunk) return;
    const restartLog = getRestartLogApi();
    if (!restartLog) return;
    try {
      if (typeof restartLog.append === 'function') {
        restartLog.append(String(chunk));
        return;
      }
    } catch (e) {}
    try {
      if (typeof restartLog.load === 'function') restartLog.load();
    } catch (e2) {}
  }

  async function waitForRestartJob(jobId, onChunk) {
    const CJ = getCommandJobApi();
    if (CJ && typeof CJ.waitForCommandJob === 'function') {
      return CJ.waitForCommandJob(String(jobId), {
        maxWaitMs: 5 * 60 * 1000,
        onChunk: (chunk) => {
          if (!chunk) return;
          try { onChunk(chunk); } catch (e) {}
        }
      });
    }

    let lastLen = 0;
    while (true) {
      const res = await fetch(`/api/run-command/${encodeURIComponent(String(jobId))}`);
      const data = await res.json().catch(() => ({}));
      const out = (data && typeof data.output === 'string') ? data.output : '';
      if (out.length > lastLen) {
        const chunk = out.slice(lastLen);
        lastLen = out.length;
        if (chunk) {
          try { onChunk(chunk); } catch (e) {}
        }
      }
      if (!res.ok || data.ok === false || data.status === 'finished' || data.status === 'error') {
        return data;
      }
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }

  async function resolveFinalServiceStatus(action, requestId) {
    const normalizedAction = normalizeAction(action);
    const expected = expectedStateForAction(normalizedAction);
    const attempts = normalizedAction === 'restart' ? 24 : 8;
    const delayMs = normalizedAction === 'restart' ? 800 : 700;
    let lastSnapshot = null;

    for (let attempt = 0; attempt < attempts; attempt += 1) {
      if (!isActiveControlRequest(requestId)) return lastSnapshot;

      try {
        lastSnapshot = await fetchServiceStatusSnapshot();
        if (lastSnapshot && lastSnapshot.serviceStatus === expected) {
          return lastSnapshot;
        }
      } catch (e) {
        if (attempt === attempts - 1) throw e;
      }

      if (attempt < attempts - 1) {
        await sleep(delayMs);
      }
    }

    return lastSnapshot;
  }

  function toast(message, kindOrOptions) {
    return toastXkeen(message, kindOrOptions);
  }

  function notifyServiceActionPending(action) {
    const message = action === 'start'
      ? 'Запускаем xkeen...'
      : action === 'stop'
        ? 'Останавливаем xkeen...'
        : 'Перезапускаем xkeen...';

    return toast({
      id: 'xkeen-service-action',
      message,
      kind: 'info',
      sticky: false,
      durationMs: action === 'restart' ? 40000 : 20000,
      dedupeWindowMs: 0,
    });
  }

  function notifyServiceActionResult(message, ok) {
    try { dismissXkeenToast('xkeen-service-action'); } catch (e) {}

    return toast({
      id: 'xkeen-service-action',
      message: String(message || ''),
      kind: ok ? 'success' : 'error',
      sticky: false,
      durationMs: ok ? 3200 : 4200,
      dedupeWindowMs: 0,
    });
  }

  function isAbortLikeError(error) {
    try {
      return !!(error && String(error.name || '') === 'AbortError');
    } catch (e) {}
    return false;
  }

  function isTransientControlTransportError(error) {
    if (isAbortLikeError(error)) return true;

    const message = (() => {
      try {
        if (!error) return '';
        if (typeof error.message === 'string') return error.message;
        return String(error || '');
      } catch (e) {
        return '';
      }
    })();

    if (/fetch\s+is\s+aborted/i.test(message)) return true;
    if (/failed\s+to\s+fetch/i.test(message)) return true;
    if (/network\s*error/i.test(message)) return true;
    if (/network\s*request\s*failed/i.test(message)) return true;
    if (/load\s+failed/i.test(message)) return true;
    if (/the\s+network\s+connection\s+was\s+lost/i.test(message)) return true;
    if (/the\s+operation\s+could\s+not\s+be\s+completed/i.test(message)) return true;

    try {
      return typeof TypeError !== 'undefined' && error instanceof TypeError;
    } catch (e) {}
    return false;
  }

  function controlRequestTimeoutMs(action) {
    return normalizeAction(action) === 'restart' ? 25000 : 12000;
  }

  async function postControlRequest(url, action, payload) {
    const timeoutMs = controlRequestTimeoutMs(action);
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const timer = controller
      ? setTimeout(() => {
          try { controller.abort(); } catch (e) {}
        }, timeoutMs)
      : null;

    try {
      const hasPayload = payload && typeof payload === 'object';
      const csrf = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
      return await fetch(url, {
        method: 'POST',
        headers: hasPayload ? { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf } : undefined,
        body: hasPayload ? JSON.stringify(payload) : undefined,
        signal: controller ? controller.signal : undefined,
      });
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  async function readControlResponseData(res, action) {
    if (!res || typeof res.json !== 'function') return {};

    const timeoutMs = normalizeAction(action) === 'stop' ? 1200 : 1800;
    let timer = null;

    try {
      return await Promise.race([
        res.json().catch(() => ({})),
        new Promise((resolve) => {
          timer = setTimeout(() => resolve({ __xkTimedOut: true }), timeoutMs);
        }),
      ]);
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  function controlActionTimeoutMessage(action) {
    return action === 'start'
      ? 'Истекло время ожидания запуска xkeen.'
      : action === 'stop'
        ? 'Истекло время ожидания остановки xkeen.'
        : 'Истекло время ожидания перезапуска xkeen.';
  }

  // ---------- Xkeen control (start/stop/restart) ----------

  function shouldAutoRestartAfterSave() {
    const cb = $('global-autorestart-xkeen');
    return !!(cb && cb.checked);
  }

  function getStatusElForControl() {
    // Prefer routing-status on panel; fall back to xkeen-status on xkeen.html.
    return $('routing-status') || $('xkeen-status') || null;
  }

  function controlStatusTextForState(state, action) {
    const normalizedState = String(state || '').trim().toLowerCase();
    const normalizedAction = normalizeAction(action);

    if (normalizedState === 'pending') {
      return normalizedAction === 'start'
        ? 'xkeen: запускаем...'
        : normalizedAction === 'stop'
          ? 'xkeen: останавливаем...'
          : normalizedAction === 'restart'
            ? 'xkeen: перезапускаем...'
            : 'xkeen: ожидаем...';
    }
    if (normalizedState === 'running') return 'xkeen: работает';
    if (normalizedState === 'stopped') return 'xkeen: остановлен';
    if (normalizedState === 'error') return 'xkeen: ошибка';
    return '';
  }

  function controlActionSuccessMessage(action) {
    return action === 'start'
      ? 'xkeen запущен.'
      : action === 'stop'
        ? 'xkeen остановлен.'
        : 'xkeen перезапущен.';
  }

  function controlActionErrorMessage(action) {
    return action === 'start'
      ? 'Не удалось запустить xkeen.'
      : action === 'stop'
        ? 'Не удалось остановить xkeen.'
        : 'Не удалось перезапустить xkeen.';
  }

  function controlActionMismatchMessage(action, finalState) {
    const state = String(finalState || 'неизвестно');
    return action === 'start'
      ? `Запросили запуск xkeen, но сервис сейчас: ${state}.`
      : action === 'stop'
        ? `Запросили остановку xkeen, но сервис сейчас: ${state}.`
        : `Запросили перезапуск xkeen, но сервис сейчас: ${state}.`;
  }

  async function finalizeControlLifecycle(action, requestId, outcome) {
    const details = outcome && typeof outcome === 'object' ? outcome : {};
    const requestAccepted = !!details.requestAccepted;
    const transportLost = !!details.transportLost;
    const fallbackMessage = details.fallbackMessage || '';
    let finalSnapshot = null;

    try {
      finalSnapshot = (requestAccepted || transportLost)
        ? await resolveFinalServiceStatus(action, requestId)
        : await fetchServiceStatusSnapshot().catch(() => null);
    } catch (e) {
      finalSnapshot = null;
    }

    if (!isActiveControlRequest(requestId)) return false;

    if (finalSnapshot && finalSnapshot.serviceStatus) {
      applyServiceShellPatch(finalSnapshot.serviceStatus, finalSnapshot.currentCore, {
        pending: false,
        action: '',
        requestId: 0,
      }, {
        source: 'service_status_control_resolved',
        action,
        requestId,
        loading: { currentCore: false },
      });

      if (requestAccepted || transportLost) {
        const matches = finalSnapshot.serviceStatus === expectedStateForAction(action);
        const message = matches
          ? controlActionSuccessMessage(action)
          : (fallbackMessage || controlActionMismatchMessage(action, finalSnapshot.serviceStatus));
        try { notifyServiceActionResult(message, matches); } catch (e) {}
        return matches;
      }

      try { notifyServiceActionResult(fallbackMessage || controlActionErrorMessage(action), false); } catch (e2) {}
      return false;
    }

    applyServiceShellPatch('error', undefined, {
      pending: false,
      action: '',
      requestId: 0,
    }, {
      source: 'service_status_control_error',
      action,
      requestId,
      loading: { currentCore: false },
    });
    try { notifyServiceActionResult(fallbackMessage || 'Ошибка управления xkeen.', false); } catch (e3) {}
    return false;
  }

  async function prepareStopPayload() {
    try {
      const response = await fetch('/api/xkeen/stop-check', { cache: 'no-store' });
      const data = await response.json().catch(() => ({}));
      const protection = data && data.dns_protection;
      if (!response.ok || !protection || protection.active !== true) return {};
      const label = String(protection.label || 'защищённый DNS');
      const confirmed = await confirmXkeenAction({
        title: 'Вернуть DNS Keenetic и остановить?',
        message: `Сейчас активна ${label}. Простая остановка xkeen оставит устройства без DNS.`,
        details: 'Панель сначала безопасно отключит защиту, вернёт порт 53 прошивке Keenetic и только затем остановит сервис.',
        okText: 'Вернуть DNS и остановить',
        cancelText: 'Отмена',
        danger: true,
      });
      return confirmed ? { release_dns: true } : null;
    } catch (e) {
      // The POST endpoint repeats this check and fails closed if DNS is active.
      return {};
    }
  }

  function requestSafeStop() {
    if (_activeStopRequestPromise) return _activeStopRequestPromise;
    let requestPromise = null;
    requestPromise = (async () => {
      if (isControlPending()) return _activeControlPromise || false;
      const payload = await prepareStopPayload();
      if (payload === null) return false;
      return controlXkeen('stop', { payload });
    })().finally(() => {
      if (_activeStopRequestPromise === requestPromise) _activeStopRequestPromise = null;
    });
    _activeStopRequestPromise = requestPromise;
    return requestPromise;
  }

  function controlXkeen(action, options) {
    const normalizedAction = normalizeAction(action);
    const controlOptions = options && typeof options === 'object' ? options : {};
    const map = {
      start: '/api/xkeen/start',
      stop: '/api/xkeen/stop',
      restart: '/api/restart',
    };
    const url = map[normalizedAction];
    if (!url) return Promise.resolve(false);
    if (isControlPending()) return _activeControlPromise || Promise.resolve(false);

    const lifecycle = beginControlLifecycle(normalizedAction);
    if (!lifecycle) return _activeControlPromise || Promise.resolve(false);

    const statusEl = getStatusElForControl();
    if (statusEl) statusEl.textContent = controlStatusTextForState('pending', normalizedAction);
    try { notifyServiceActionPending(normalizedAction); } catch (e) {}

    const requestPromise = (async () => {
      try {
        if (normalizedAction === 'start' || normalizedAction === 'restart') {
          const isRestartAction = normalizedAction === 'restart';
          const controlIntro = isRestartAction
            ? '⏳ Запуск xkeen -restart (job)…\n'
            : '⏳ Запуск xkeen -start (job)…\n';
          const controlFailureText = isRestartAction
            ? 'Ошибка перезапуска xkeen'
            : 'Ошибка запуска xkeen';

          try { await clearRestartLogUi(); } catch (e) {}
          try { await appendRestartLogUi(controlIntro); } catch (e2) {}

          const res = isRestartAction
            ? await fetch('/api/run-command', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ flag: '-restart', pty: true }),
            })
            : await fetch('/api/run-command', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ flag: '-start', pty: true }),
            });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || data.ok === false || !data.job_id) {
            const failureMessage = data && data.error
              ? String(data.error)
              : controlActionErrorMessage(normalizedAction);
            const settled = await finalizeControlLifecycle(normalizedAction, lifecycle.requestId, {
              requestAccepted: false,
              fallbackMessage: failureMessage,
            });
            if (statusEl) {
              const finalShell = readShellSnapshot();
              statusEl.textContent = controlStatusTextForState(finalShell.serviceStatus, normalizedAction)
                || failureMessage;
            }
            return settled;
          }

          const jobId = String(data.job_id || '');
          const result = await waitForRestartJob(jobId, (chunk) => {
            try { void appendRestartLogUi(chunk); } catch (e) {}
          });
          const ok = !!(result && result.ok);
          const jobError = result && (result.error || result.message)
            ? String(result.error || result.message)
            : '';
          const exitCode = result && typeof result.exit_code === 'number'
            ? result.exit_code
            : null;
          const failureMessage = ok
            ? ''
            : (jobError || (exitCode !== null
              ? `${controlFailureText} (exit_code=${exitCode}).`
              : controlActionErrorMessage(normalizedAction)));

          const settled = await finalizeControlLifecycle(normalizedAction, lifecycle.requestId, {
            requestAccepted: true,
            fallbackMessage: failureMessage,
          });
          if (statusEl) {
            const finalShell = readShellSnapshot();
            statusEl.textContent = controlStatusTextForState(finalShell.serviceStatus, normalizedAction)
              || (settled
                ? controlActionSuccessMessage(normalizedAction)
                : (failureMessage || controlActionErrorMessage(normalizedAction)));
          }
          return settled;
        }

        const res = await postControlRequest(url, normalizedAction, controlOptions.payload);
        const data = await readControlResponseData(res, normalizedAction);
        const ok = !!res.ok && (!data || data.ok !== false);
        const failureMessage = ok
          ? ''
          : (data && data.error ? String(data.error) : controlActionErrorMessage(normalizedAction));


        const settled = await finalizeControlLifecycle(normalizedAction, lifecycle.requestId, {
          requestAccepted: ok,
          fallbackMessage: failureMessage,
        });
        if (statusEl) {
          const finalShell = readShellSnapshot();
          statusEl.textContent = controlStatusTextForState(finalShell.serviceStatus, normalizedAction)
            || (settled
              ? controlActionSuccessMessage(normalizedAction)
              : (failureMessage || controlActionErrorMessage(normalizedAction)));
        }
        return settled;
      } catch (e) {
        const abortLike = isAbortLikeError(e);
        const transportLost = isTransientControlTransportError(e);
        if (!transportLost) {
          console.error(e);
        }
        const message = abortLike
          ? controlActionTimeoutMessage(normalizedAction)
          : 'Ошибка управления xkeen.';
        const settled = await finalizeControlLifecycle(normalizedAction, lifecycle.requestId, {
          requestAccepted: false,
          transportLost,
          fallbackMessage: message,
        });
        if (statusEl) {
          const finalShell = readShellSnapshot();
          statusEl.textContent = controlStatusTextForState(finalShell.serviceStatus, normalizedAction) || message;
        }
        return settled;
      }
    })();

    const exposedPromise = requestPromise.finally(() => {
      if (_activeControlPromise === exposedPromise) {
        _activeControlPromise = null;
      }
    });

    _activeControlPromise = exposedPromise;
    return _activeControlPromise;
  }

  function bindControlButtons() {
    const startBtn = $('xkeen-start-btn');
    const stopBtn = $('xkeen-stop-btn');
    const restartBtn = $('xkeen-restart-btn');

    if (startBtn && (!startBtn.dataset || startBtn.dataset.xkeenBound !== '1')) {
      startBtn.addEventListener('click', (e) => {
        e.preventDefault();
        if (startBtn.disabled) return;
        void controlXkeen('start');
      });
      if (startBtn.dataset) startBtn.dataset.xkeenBound = '1';
    }

    if (stopBtn && (!stopBtn.dataset || stopBtn.dataset.xkeenBound !== '1')) {
      stopBtn.addEventListener('click', (e) => {
        e.preventDefault();
        if (stopBtn.disabled) return;
        void requestSafeStop();
      });
      if (stopBtn.dataset) stopBtn.dataset.xkeenBound = '1';
    }

    if (restartBtn && (!restartBtn.dataset || restartBtn.dataset.xkeenBound !== '1')) {
      restartBtn.addEventListener('click', (e) => {
        e.preventDefault();
        if (restartBtn.disabled) return;
        void controlXkeen('restart');
      });
      if (restartBtn.dataset) restartBtn.dataset.xkeenBound = '1';
    }
  }

  function bindGlobalAutorestartCheckbox() {
    const cb = $('global-autorestart-xkeen');
    if (!cb) return;

    try {
      if (window.localStorage) {
        const stored = localStorage.getItem('xkeen_global_autorestart');
        if (stored === '1') cb.checked = true;
        else if (stored === '0') cb.checked = false;
      }
    } catch (e) {
      // ignore
    }

    if (cb.dataset && cb.dataset.xkeenBound === '1') return;
    cb.addEventListener('change', () => {
      try {
        if (!window.localStorage) return;
        localStorage.setItem('xkeen_global_autorestart', cb.checked ? '1' : '0');
      } catch (e) {
        // ignore
      }
    });
    if (cb.dataset) cb.dataset.xkeenBound = '1';
  }

  function renderXkeenServiceStatus(state, core, controlState) {
    const lamp = $('xkeen-service-lamp');
    const textEl = $('xkeen-service-text');
    const coreEl = $('xkeen-core-text');
    const startBtn = $('xkeen-start-btn');
    const stopBtn = $('xkeen-stop-btn');
    const restartBtn = $('xkeen-restart-btn');
    const control = readControlSnapshot({ control: controlState || {} });
    const pendingAction = control.pending ? control.action : '';

    if (startBtn) {
      const showStart = String(state || '').toLowerCase() === 'stopped';
      startBtn.hidden = !showStart;
      startBtn.setAttribute('aria-hidden', showStart ? 'false' : 'true');
      startBtn.disabled = control.pending;
      startBtn.classList.toggle('loading', control.pending && pendingAction === 'start');
    }

    if (stopBtn) {
      stopBtn.disabled = control.pending || String(state || '') === 'stopped' || String(state || '') === 'pending' || String(state || '') === 'error' || !String(state || '');
      stopBtn.classList.toggle('loading', control.pending && pendingAction === 'stop');
    }

    if (restartBtn) {
      restartBtn.disabled = control.pending || String(state || '') === 'pending' || String(state || '') === 'error' || !String(state || '');
      restartBtn.classList.toggle('loading', control.pending && pendingAction === 'restart');
    }

    if (!lamp || !textEl || !coreEl) return;

    const st = String(state || '');
    lamp.dataset.state = st;

    let text;
    switch (st) {
      case 'running':
        text = 'Сервис запущен';
        break;
      case 'stopped':
        text = 'Сервис остановлен';
        break;
      case 'pending':
        text = 'Проверка статуса...';
        break;
      case 'error':
        text = 'Ошибка статуса';
        break;
      default:
        text = 'Статус неизвестен';
    }

    if (st === 'pending') {
      text = pendingAction === 'start'
        ? '\u0417\u0430\u043F\u0443\u0441\u043A\u0430\u0435\u043C \u0441\u0435\u0440\u0432\u0438\u0441...'
        : pendingAction === 'stop'
          ? '\u041E\u0441\u0442\u0430\u043D\u0430\u0432\u043B\u0438\u0432\u0430\u0435\u043C \u0441\u0435\u0440\u0432\u0438\u0441...'
          : pendingAction === 'restart'
            ? '\u041F\u0435\u0440\u0435\u0437\u0430\u043F\u0443\u0441\u043A\u0430\u0435\u043C \u0441\u0435\u0440\u0432\u0438\u0441...'
            : text;
    }

    textEl.textContent = text;
    renderServiceMenuCores(st, core);

    const hasCore = !!core;
    if (hasCore) {
      const label = normalizeCore(core);
      coreEl.textContent = `Ядро: ${label}`;
      coreEl.dataset.core = label;
      coreEl.classList.add('has-core');
      lamp.title = `${text} (ядро: ${label})`;
    } else {
      // Keep the core button visible/clickable even when core is unknown
      coreEl.textContent = 'Ядро';
      coreEl.dataset.core = '';
      coreEl.classList.remove('has-core');
      lamp.title = text;
    }
  }

  // An open core window follows the service: a stop or a crash turns its
  // switch into a start, a start turns it back, without reopening it.
  function followServiceInCoreModal(state, core) {
    const modal = getCoreModal();
    if (!modal || _coreModalLoading || modal.classList.contains('hidden') || !modal.getClientRects().length) return;
    const st = String(state || '').toLowerCase();
    if (st !== 'running' && st !== 'stopped') return;
    const running = st === 'running' ? normalizeCore(core) : '';
    // What runs now is what the window will name once the service stops.
    if (running) _lastCore = running;
    setCoreModalCurrentCore(running);
    syncCoreModalSelectionUi();
  }

  function applyXkeenServiceShell(snapshot) {
    const shell = snapshot || readShellSnapshot();
    if (!shell.serviceStatus && !shell.currentCore) return;
    renderXkeenServiceStatus(shell.serviceStatus, shell.currentCore, shell.control);
    followServiceInCoreModal(shell.serviceStatus, shell.currentCore);
  }

  function ensureShellBinding() {
    if (_shellUnsubscribe) return;

    const api = getUiShellApi();
    if (!api || typeof api.subscribe !== 'function') {
      applyXkeenServiceShell();
      return;
    }

    _shellUnsubscribe = api.subscribe((next) => {
      applyXkeenServiceShell(next);
    }, { immediate: true });
  }

  function setXkeenServiceStatus(state, core, options) {
    const o = options || {};
    const current = readShellSnapshot();
    const currentControl = readControlSnapshot(current);
    const preserveControl = !!o.keepControl || (
      currentControl.pending &&
      String(state || '') === 'pending' &&
      !Object.prototype.hasOwnProperty.call(o, 'pending') &&
      !Object.prototype.hasOwnProperty.call(o, 'action') &&
      !Object.prototype.hasOwnProperty.call(o, 'requestId')
    );

    let nextControl;
    if (preserveControl) {
      nextControl = currentControl;
    } else {
      const nextPending = !!o.pending;
      const nextAction = nextPending ? normalizeAction(o.action) : '';
      const rawRequestId = nextPending
        ? (Object.prototype.hasOwnProperty.call(o, 'requestId') ? o.requestId : currentControl.requestId)
        : 0;
      const parsedRequestId = Number(rawRequestId);

      nextControl = {
        pending: nextPending,
        action: nextAction,
        requestId: nextPending && Number.isFinite(parsedRequestId) ? Math.max(0, Math.floor(parsedRequestId)) : 0,
      };
    }

    return applyServiceShellPatch(
      String(state || ''),
      typeof core === 'undefined' ? undefined : core,
      nextControl,
      {
        source: o.source || 'service_status',
        action: nextControl.action,
        requestId: nextControl.requestId,
        loading: o.loading,
      }
    );
  }

  async function refreshXkeenServiceStatus(opts) {
    const o = opts || {};
    const lamp = $('xkeen-service-lamp');
    if (!lamp) return readShellSnapshot();

    const control = readControlSnapshot();
    if (control.pending && !o.allowPending) {
      return readShellSnapshot();
    }

    // Avoid flicker on periodic polling: show "pending" only on first run or when state is unknown.
    const curState = String(lamp.dataset.state || '');
    if (!o.silent && !control.pending && (!curState || curState === 'pending')) {
      setXkeenServiceStatus('pending', undefined, {
        keepControl: true,
        source: 'service_status_refresh_pending',
      });
    }

    // Проверка в начале функции устаревает за время запроса: пользователь
    // успевает нажать start/stop/restart, пока ответ в пути. Такой ответ
    // описывает состояние ДО операции, и записывать его нельзя — он снимает
    // признак «идёт операция», после чего операция теряет право показать свой
    // итог, а сообщение «Перезапускаем xkeen...» висит до конца своего таймера.
    const isStaleForActiveControl = () => {
      if (o.allowPending) return false;
      const now = readControlSnapshot();
      if (!now.pending) return false;
      return !(o.requestId && Number(o.requestId) === now.requestId);
    };

    try {
      const snapshot = await fetchServiceStatusSnapshot();
      if (o.requestId && !isActiveControlRequest(o.requestId)) {
        return readShellSnapshot();
      }
      if (isStaleForActiveControl()) {
        return readShellSnapshot();
      }

      return setXkeenServiceStatus(snapshot.serviceStatus, snapshot.currentCore, {
        pending: false,
        source: 'service_status_refresh',
        loading: { currentCore: false },
      });
    } catch (e) {
      console.error('xkeen status error', e);
      if (o.requestId && !isActiveControlRequest(o.requestId)) {
        return readShellSnapshot();
      }
      if (isStaleForActiveControl()) {
        return readShellSnapshot();
      }

      return setXkeenServiceStatus('error', undefined, {
        pending: false,
        source: 'service_status_refresh_error',
        loading: { currentCore: false },
      });
    }
  }

  // ---------- Core selection modal ----------

  function openXkeenCoreModal(preferredCore) {
    const modal = getCoreModal();
    const statusEl = $('core-modal-status');
    const confirmBtn = $('core-modal-confirm-btn');
    const coreButtons = getCoreModalButtons();

    if (!modal || !statusEl || !confirmBtn || !coreButtons.length) return;

    try {
      if (modal.dataset) {
        modal.dataset.modalRemember = '0';
        modal.dataset.modalNopos = '1';
      }
      const modalApi = getXkeenModalApi();
      if (modalApi && typeof modalApi.resetPosition === 'function') modalApi.resetPosition(modal);
    } catch (e) {}

    showModal(modal, 'service_status_core_open');
    void loadServiceMenuCores().then(() => syncCoreModalSelectionUi());
    setCoreModalCurrentCore('');
    setCoreModalStatus('Загрузка списка ядер...', 'loading');
    confirmBtn.disabled = true;

    confirmBtn.hidden = true;
    showCoreModalEngine('', null);
    coreButtons.forEach((btn) => {
      btn.disabled = true;
      setCoreModalButtonVisible(btn, true);
      btn.classList.remove('active', 'is-current');
      delete btn.dataset.installed;
      const row = getCoreModalButtonRow(btn);
      if (row) row.classList.remove('active', 'is-current', 'is-disabled', 'is-absent');
      try { btn.setAttribute('aria-selected', 'false'); } catch (e) {}
      const stateEl = getCoreModalButtonState(btn);
      if (stateEl) stateEl.textContent = '…';
    });

    _coreModalLoading = true;

    fetch('/api/xkeen/core')
      .then((res) => {
        if (!res.ok) throw new Error('http ' + res.status);
        return res.json().catch(() => ({}));
      })
      .then((data) => {
        _coreModalLoading = false;

        const ok = data && data.ok !== false;
        if (!ok) {
          setCoreModalStatus(data && data.error ? `Ошибка: ${data.error}` : 'Не удалось получить список ядер.', 'error');
          return;
        }

        const cores = Array.isArray(data.cores) ? data.cores.map((core) => normalizeCore(core)).filter(Boolean) : [];
        const current = normalizeCore(data.currentCore || readShellSnapshot().currentCore || '');
        _lastCore = normalizeCore(data.lastCore || '');
        setCoreModalCurrentCore(current);
        rememberInstalledCores(cores, current);

        // Every engine keeps its tab: an absent one explains how to get it.
        coreButtons.forEach((btn) => {
          btn.disabled = false;
          setCoreModalButtonVisible(btn, true);
          btn.dataset.installed = String(cores.includes(normalizeCore(btn.getAttribute('data-core'))));
          btn.classList.remove('active');
        });
        const wanted = [preferredCore ? normalizeCore(preferredCore) : '', current, cores[0], 'xray'].find(Boolean);
        const pick = coreButtons.find((btn) => normalizeCore(btn.getAttribute('data-core')) === wanted) || coreButtons[0];
        pick.classList.add('active');
        setCoreModalStatus('', '');

        syncCoreModalSelectionUi();
      })
      .catch((err) => {
        console.error('core list error', err);
        _coreModalLoading = false;
        setCoreModalStatus('Ошибка загрузки списка ядер.', 'error');
        confirmBtn.disabled = true;
      });
  }

  function closeXkeenCoreModal() {
    const modal = getCoreModal();
    if (!modal) return;
    _coreModalLoading = false;
    hideModal(modal, 'service_status_core_close');
    try { modal.classList.add('hidden'); } catch (e) {}
    resetCoreModalUi();
  }

  async function confirmXkeenCoreChange() {
    if (_coreModalLoading) return;

    const statusEl = $('core-modal-status');
    const confirmBtn = $('core-modal-confirm-btn');
    const coreButtons = getCoreModalButtons();

    if (!statusEl || !confirmBtn || !coreButtons.length) return;

    let selectedCore = null;
    coreButtons.forEach((btn) => {
      if (btn.classList.contains('active') && !btn.disabled && isCoreModalButtonVisible(btn)) {
        selectedCore = btn.getAttribute('data-core');
      }
    });

    if (!selectedCore) {
      setCoreModalStatus('Пожалуйста, выберите ядро.', 'hint');
      return;
    }

    const starting = coreModalServiceStopped();
    const busyText = starting ? `Запускаем xkeen с ${coreLabel(selectedCore)}…` : `Смена ядра на ${selectedCore}...`;
    setCoreModalStatus(busyText, 'busy');
    try {
      toast({
        id: 'xkeen-core-change',
        message: busyText,
        kind: 'info',
        sticky: true,
        dedupeWindowMs: 0,
      });
    } catch (e) {}
    confirmBtn.disabled = true;
    coreButtons.forEach((btn) => {
      btn.disabled = true;
    });
    _coreModalLoading = true;
    syncCoreModalSelectionUi();

    try {
      const res = await fetch('/api/xkeen/core', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ core: selectedCore }),
      });
      const data = await res.json().catch(() => ({}));
      const ok = data && data.ok !== false;

      if (!ok) {
        setCoreModalStatus(data && data.error ? `Ошибка: ${data.error}` : 'Не удалось сменить ядро.', 'error');
        _coreModalLoading = false;
        confirmBtn.disabled = false;
        coreButtons.forEach((btn) => {
          if (isCoreModalButtonVisible(btn)) btn.disabled = false;
        });
        syncCoreModalSelectionUi();
        toast({
          id: 'xkeen-core-change',
          message: 'Не удалось сменить ядро',
          kind: 'error',
          dedupeWindowMs: 0,
        });
        return;
      }

      setCoreModalCurrentCore(selectedCore);
      closeXkeenCoreModal();
      const doneText = starting ? `xkeen запущен с ${coreLabel(selectedCore)}` : `Ядро изменено на ${selectedCore}`;
      toast({
        id: 'xkeen-core-change',
        message: coreHasManagementModule(selectedCore)
          ? doneText
          : `${doneText}. ${coreModuleNotice(selectedCore)}`,
        kind: coreHasManagementModule(selectedCore) ? 'success' : 'warning',
        dedupeWindowMs: 0,
      });
      try {
        refreshXkeenServiceStatus({ silent: true });
      } catch (e) {}
    } catch (err) {
      console.error('core change error', err);
      setCoreModalStatus('Ошибка при смене ядра.', 'error');
      _coreModalLoading = false;
      confirmBtn.disabled = false;
      coreButtons.forEach((btn) => {
        if (isCoreModalButtonVisible(btn)) btn.disabled = false;
      });
      syncCoreModalSelectionUi();
      toast({
        id: 'xkeen-core-change',
        message: 'Не удалось сменить ядро (ошибка сети)',
        kind: 'error',
        dedupeWindowMs: 0,
      });
    }
  }

  function bindCoreModalUI() {
    const coreTextEl = $('xkeen-core-text');
    const closeBtn = $('core-modal-close-btn');
    const cancelBtn = $('core-modal-cancel-btn');
    const confirmBtn = $('core-modal-confirm-btn');
    const coreOptionButtons = getCoreModalButtons();

    if (coreTextEl) {
      coreTextEl.addEventListener('click', (e) => {
        e.preventDefault();
        // Пока грузится статус, кнопка помечена `aria-disabled`: мышь гасит
        // `pointer-events`, а клавиатура доходит сюда — отбой нужен здесь.
        if (coreTextEl.getAttribute('aria-disabled') === 'true') return;
        openXkeenCoreModal();
      });
    }

    if (closeBtn) {
      closeBtn.addEventListener('click', (e) => {
        e.preventDefault();
        closeXkeenCoreModal();
      });
    }
    if (cancelBtn) {
      cancelBtn.addEventListener('click', (e) => {
        e.preventDefault();
        closeXkeenCoreModal();
      });
    }
    if (confirmBtn) {
      confirmBtn.addEventListener('click', (e) => {
        e.preventDefault();
        confirmXkeenCoreChange();
      });
    }

    if (coreOptionButtons && coreOptionButtons.length) {
      coreOptionButtons.forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          if (btn.disabled) return;
          coreOptionButtons.forEach((b) => b.classList.remove('active'));
          btn.classList.add('active');
          setCoreModalStatus('', '');
          syncCoreModalSelectionUi();
        });
        btn.addEventListener('keydown', (e) => {
          if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
          e.preventDefault();
          const index = coreOptionButtons.indexOf(btn);
          const next = coreOptionButtons[(index + (e.key === 'ArrowRight' ? 1 : -1) + coreOptionButtons.length) % coreOptionButtons.length];
          if (!next || next.disabled) return;
          next.focus();
          next.click();
        });
      });
    }

    bindServiceMenuCores();

  }

  // ---------- Core switch of the service menu ----------

  const SERVICE_STATE_TEXT = {
    running: 'Работает',
    stopped: 'Остановлено',
    pending: 'Проверяем…',
    error: 'Нет связи со службой',
  };

  let _installedCores = null;
  let _coreVersions = {};
  // The engine the panel last saw running (server record): named while stopped.
  let _lastCore = '';
  let _menuCoresRequest = null;

  function rememberInstalledCores(cores, current) {
    _installedCores = Array.isArray(cores) ? cores.slice() : null;
    renderServiceMenuCores(undefined, current);
  }

  function shortVersion(value) {
    const text = String(value || '').trim();
    return text ? text.replace(/^v(?=\d)/i, '') : '';
  }

  // Engines and their versions are read when the menu opens: asking the
  // binaries for a version is too slow for every status poll.
  function loadServiceMenuCores() {
    if (_menuCoresRequest) return _menuCoresRequest;
    const readJson = (url) => fetch(url, { cache: 'no-store' })
      .then((res) => (res.ok ? res.json() : null))
      .catch(() => null);
    _menuCoresRequest = Promise.all([readJson('/api/xkeen/core'), readJson('/api/cores/versions')])
      .then(([coreData, versionData]) => {
        if (coreData && coreData.ok !== false && Array.isArray(coreData.cores)) {
          _installedCores = coreData.cores.map((core) => normalizeCore(core)).filter(Boolean);
          _lastCore = normalizeCore(coreData.lastCore || '');
        }
        const versions = {};
        const found = versionData && versionData.cores && typeof versionData.cores === 'object' ? versionData.cores : {};
        Object.keys(found).forEach((core) => {
          const entry = found[core] || {};
          if (entry.installed && entry.version) versions[normalizeCore(core)] = shortVersion(entry.display_version || entry.version);
        });
        _coreVersions = versions;
        renderServiceMenuCores();
      })
      .finally(() => {
        _menuCoresRequest = null;
      });
    return _menuCoresRequest;
  }

  function renderServiceMenuCores(state, core) {
    const block = document.querySelector('[data-xk-svc-cores]');
    if (!block) return;
    const shell = readShellSnapshot();
    const st = String(state === undefined ? shell.serviceStatus || '' : state || '').toLowerCase();
    const current = normalizeCore(core === undefined ? shell.currentCore : core);

    block.dataset.state = st || 'pending';
    const stateText = block.querySelector('[data-xk-svc-state-text]');
    if (stateText) stateText.textContent = SERVICE_STATE_TEXT[st] || SERVICE_STATE_TEXT.pending;

    block.querySelectorAll('[data-xk-svc-core]').forEach((btn) => {
      const value = normalizeCore(btn.getAttribute('data-core'));
      const isCurrent = !!current && value === current;
      const installed = _installedCores ? _installedCores.includes(value) : isCurrent;
      const version = _coreVersions[value] || '';
      // An engine without a binary and without its module is one the owner
      // does not use: the switch leaves it out instead of listing it absent.
      const awaitingCore = Boolean(document.querySelector(
        `#core-modal [data-core-source][data-core-engine="${value}"][data-first-install="true"]`,
      ));
      const unused = !isCurrent && !installed && _installedCores !== null && !coreHasManagementModule(value) && !awaitingCore;
      btn.hidden = unused;
      btn.setAttribute('aria-pressed', String(isCurrent));
      btn.classList.toggle('is-absent', !installed);
      const wasActive = st === 'stopped' && !current && installed && value === _lastCore;
      const last = btn.querySelector('[data-xk-svc-core-last]');
      if (last) last.hidden = !wasActive;
      const note = btn.querySelector('[data-xk-svc-core-note]');
      if (!note) return;
      if (isCurrent) note.textContent = version ? `${version} · активно` : 'активно';
      else if (installed) note.textContent = version || 'установлено';
      else note.textContent = _installedCores ? 'не установлено' : '…';
      const label = coreLabel(value);
      btn.setAttribute('aria-label', isCurrent
        ? `${label}: активное ядро. Открыть управление ядром`
        : wasActive ? `${label}: было активным до остановки. Открыть управление ядром`
          : installed ? `${label}: установлено. Открыть управление ядром` : `${label}: не установлено. Открыть управление ядром`);
    });
    block.dataset.cores = String(block.querySelectorAll('[data-xk-svc-core]:not([hidden])').length);
  }

  // Opening the menu reads engines and versions. It is bound as soon as the
  // header renders: the rest of this module may still be waiting for a click.
  let _menuOpenBound = false;
  function bindServiceMenuOpen() {
    if (_menuOpenBound) return;
    _menuOpenBound = true;
    document.addEventListener('click', (e) => {
      const trigger = e.target && typeof e.target.closest === 'function' ? e.target.closest('.xk-brand-service-trigger') : null;
      if (trigger) void loadServiceMenuCores();
    });
  }

  function renderServiceMenu(state, core) {
    bindServiceMenuOpen();
    renderServiceMenuCores(state, core);
  }

  function bindServiceMenuCores() {
    const block = document.querySelector('[data-xk-svc-cores]');
    if (!block || block.dataset.bound === '1') return;
    block.dataset.bound = '1';
    block.querySelectorAll('[data-xk-svc-core]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.preventDefault();
        // While the core is loading the button is only announced as
        // unavailable, so that it keeps keyboard focus.
        if (btn.getAttribute('aria-disabled') === 'true') return;
        openXkeenCoreModal(btn.getAttribute('data-core'));
      });
    });
    renderServiceMenu();
  }

  function startPolling(intervalMs) {
    const lamp = $('xkeen-service-lamp');
    if (!lamp) return;

    const ms = typeof intervalMs === 'number' && intervalMs > 1000 ? intervalMs : 15000;

    if (_pollTimer) return;

    // First refresh can show "pending" if state is unknown
    void refreshXkeenServiceStatus({ silent: false });

    _pollTimer = setInterval(() => {
      void refreshXkeenServiceStatus({ silent: true });
    }, ms);
  }

  function stopPolling() {
    if (_pollTimer) {
      try {
        clearInterval(_pollTimer);
      } catch (e) {}
      _pollTimer = null;
    }
  }

  function init(opts) {
    if (!hasServiceStatusHost()) return null;
    if (_inited) return;
    _inited = true;

    document.addEventListener('xkeen:core-detection-changed', async (event) => {
      const engine = normalizeCore(event.detail?.engine);
      if (!engine) return;
      try {
        const response = await fetch('/api/xkeen/core', { cache: 'no-store' });
        if (!response.ok) return;
        const data = await response.json();
        if (data.ok === false || !Array.isArray(data.cores)) return;
        const cores = data.cores.map(normalizeCore).filter(Boolean);
        if (!cores.includes(engine)) return;
        _coreVersions[engine] = shortVersion(event.detail?.version);
        rememberInstalledCores(cores, normalizeCore(data.currentCore || ''));
        getCoreModalButtons().forEach((button) => {
          button.dataset.installed = String(cores.includes(normalizeCore(button.getAttribute('data-core'))));
        });
        syncCoreModalSelectionUi();
      } catch (error) {
        // A failed refresh must not replace the last confirmed state.
      }
    });

    try { ensureShellBinding(); } catch (e) {}

    // Bind only if relevant elements exist; safe on pages without these blocks.
    try {
      bindCoreModalUI();
    } catch (e) {
      // ignore
    }

    try {
      const o = opts || {};
      startPolling(o.intervalMs);
    } catch (e) {
      // ignore
    }

    try { bindControlButtons(); } catch (e) {}
    try { bindGlobalAutorestartCheckbox(); } catch (e) {}
  }

  const api = {
    init,
    isInitialized() {
      return _inited;
    },
    isPolling() {
      return !!_pollTimer;
    },
    activate(opts) {
      if (!_inited) return null;
      try { startPolling(opts && typeof opts === 'object' ? opts.intervalMs : undefined); } catch (e) {}
      try { return refreshXkeenServiceStatus({ silent: true }); } catch (e2) {}
      return null;
    },
    deactivate() {
      stopPolling();
      return true;
    },
    serializeState() {
      return {
        polling: !!_pollTimer,
      };
    },
    restoreState(state) {
      const next = state && typeof state === 'object' ? state : null;
      if (!_inited || !next) return false;
      if (next.polling) {
        try { startPolling(); } catch (e) {}
      }
      return true;
    },
    refresh: refreshXkeenServiceStatus,
    set: setXkeenServiceStatus,
    startPolling,
    stopPolling,
    openCoreModal: openXkeenCoreModal,
    renderServiceMenu,
    closeCoreModal: closeXkeenCoreModal,
    confirmCoreChange: confirmXkeenCoreChange,
  };

  serviceStatusModuleApi = api;
})();

export function getServiceStatusApi() {
  try {
    return serviceStatusModuleApi && typeof serviceStatusModuleApi.init === 'function' ? serviceStatusModuleApi : null;
  } catch (error) {
    return null;
  }
}

export function initServiceStatus(...args) {
  const api = getServiceStatusApi();
  if (!api || typeof api.init !== 'function') return null;
  return api.init(...args);
}

export function refreshServiceStatus(...args) {
  const api = getServiceStatusApi();
  if (!api || typeof api.refresh !== 'function') return null;
  return api.refresh(...args);
}

export const serviceStatusApi = Object.freeze({
  get: getServiceStatusApi,
  init: initServiceStatus,
  refresh: refreshServiceStatus,
});
