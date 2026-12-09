import { decodeSchedule, encodeSchedule, describeSchedule, subscriptionErrorSummary } from './xray_subscription_schedule.js';
import { loadBackupsFeatureApi } from 'xk-core/js/features/backup_actions_loader.js';
import { getRestartLogApi } from 'xk-core/js/features/restart_log.js';
import { getRoutingApi } from './routing.js';
import {
  confirmXkeenAction,
  getXkeenConfigDirtyApi,
  getXkeenFilePath,
  getXkeenSettingsApi,
  getXkeenUiConfigShellApi,
  openXkeenJsonEditor,
  syncXkeenBodyScrollLock,
  toastXkeen,
} from 'xk-core/js/features/xkeen_runtime.js';
import { iconHtml, setIcon } from 'xk-core/js/ui/operator_icons.js';
import {
  COUNTRY_CODE_ALIASES,
  COUNTRY_NAMES,
  COUNTRY_TEXT_RULES,
  countryFlag,
  nodeCountryCode,
  normalizeCountryCode,
} from 'xk-core/js/ui/country_flags.js';
import { appendHappDecryptorCardLink } from 'xk-core/js/ui/happ_decryptor_link.js';
import { appendProviderDiagnosticsHint } from 'xk-core/js/features/provider_diagnostics_hint.js';
import { formatSubscriptionUsage, formatSubscriptionUsageParts } from 'xk-core/js/features/subscription_usage.js';
import { MOBILE_LAYOUT_QUERY } from 'xk-core/js/ui/responsive.js';
import { loadModulePart } from 'xk-core/js/features/module_parts.js';

let outboundsModuleApi = null;

(() => {
  // Outbounds editor for 04_outbounds.json (VLESS URL helper)
  // API:
  //  - GET  /api/outbounds  -> { url: "vless://..." } or {}
  //  - POST /api/outbounds  -> { ok:true, restarted?:bool }
  //
  // This module owns:
  //  - wiring of UI buttons + collapse state
  //  - load/save calls
  //  - backup button call (/api/backup-outbounds)

  outboundsModuleApi = (() => {
    let inited = false;
    let _savedUrl = '';
    let _savedOutboundTag = 'proxy';

    // Active outbounds fragment file (basename or absolute). Controlled by dropdown.
    let _activeFragment = null;
    let _fragmentItems = [];
    let _fragmentDir = '';
    let _featureLifecycle = null;
    let _subscriptionOutputFiles = null;
    let _subscriptionOutputFilesTs = 0;
    let _outboundsNodes = [];
    let _outboundsNodeLatency = Object.create(null);
    let _outboundsNodeTcpLatency = Object.create(null);
    let _outboundsNodePingState = Object.create(null);
    let _outboundsActiveRuntime = null;
    let _outboundsActivePollTimer = null;
    let _outboundsSettingsUnsubscribe = null;
    let _outboundsPingAllBusy = false;
    let _outboundsProbeMode = 'tcp';
    let _outboundsNodeLayoutSeq = 0;
    let _outboundsLoadSeq = 0;
    let _outboundsNodesLoadSeq = 0;
    let _outboundsActiveLoadSeq = 0;
    let _xrayDelayHistoryPopover = null;
    let _xrayDelayHistoryOwner = null;
    let _xrayDelayHistoryTimer = 0;
    let _xrayDelayHistoryBound = false;
    let _xrayDelayFreshnessTimer = 0;

    const XRAY_DELAY_HISTORY_HOVER_MS = 350;
    const XRAY_DELAY_HISTORY_LIMIT = 10;
    const XRAY_DELAY_FRESHNESS_TTL_MS = 5 * 60 * 1000;

    const IDS = {
      fragmentSelect: 'outbounds-fragment-select',
      fragmentRefresh: 'outbounds-fragment-refresh-btn',
      fileCode: 'outbounds-file-code',
    };
    const DEFAULT_SINGLE_OUTBOUNDS_FRAGMENT = '04_outbounds.json';
    const CREATE_SINGLE_OUTBOUNDS_LABEL = DEFAULT_SINGLE_OUTBOUNDS_FRAGMENT + ' (\u0441\u043e\u0437\u0434\u0430\u0442\u044c \u043e\u0434\u0438\u043d\u043e\u0447\u043d\u044b\u0439)';

    const OUTBOUND_NODE_IDS = {
      panel: 'outbounds-nodes-panel',
      caption: 'outbounds-nodes-caption',
      activeStatus: 'outbounds-active-node-status',
      summary: 'outbounds-nodes-summary',
      probeMode: 'outbounds-nodes-probe-mode',
      pingAll: 'outbounds-nodes-pingall',
      list: 'outbounds-nodes-list',
      empty: 'outbounds-nodes-empty',
    };

    const ENTWARE_MARK_IDS = {
      single: 'outbounds-entware-mark-btn',
      pool: 'outbounds-pool-entware-mark-btn',
      subscription: 'outbounds-subscriptions-entware-mark-btn',
    };

    function $(id) {
      return document.getElementById(id);
    }

    function setOutboundsStatus(statusEl, message, tone) {
      if (!statusEl) return;
      const kind = String(tone || 'info').trim().toLowerCase();
      const state = kind === 'success' ? 'ok' : (kind === 'loading' ? 'loading' : (kind === 'warning' || kind === 'error' ? kind : ''));
      try { statusEl.textContent = String(message || ''); } catch (e) {}
      if (kind === 'error') appendProviderDiagnosticsHint(statusEl, message, 'xray', 'outbounds-url');
      try {
        statusEl.classList.toggle('success', kind === 'success');
        statusEl.classList.toggle('warning', kind === 'warning');
        statusEl.classList.toggle('error', kind === 'error');
        if (state) statusEl.dataset.state = state;
        else delete statusEl.dataset.state;
        statusEl.setAttribute('aria-busy', kind === 'loading' ? 'true' : 'false');
      } catch (e2) {}
    }

    function latencyJobSleep(ms) {
      return new Promise((resolve) => {
        try { setTimeout(resolve, Math.max(0, Number(ms) || 0)); } catch (e) { resolve(); }
      });
    }

    async function waitForLatencyJob(jobId, options) {
      const id = String(jobId || '').trim();
      const opts = (options && typeof options === 'object') ? options : {};
      const label = String(opts.label || 'проверка задержки');
      const onPoll = typeof opts.onPoll === 'function' ? opts.onPoll : null;
      if (!id) throw new Error('latency job_id missing');
      const started = Date.now();
      const timeoutMs = Math.max(15000, Number(opts.timeoutMs || 300000));
      let delayMs = 600;
      while ((Date.now() - started) < timeoutMs) {
        const res = await fetch(`/api/xray/latency-jobs/${encodeURIComponent(id)}`, {
          cache: 'no-store',
          credentials: 'same-origin',
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data) {
          throw new Error(String((data && (data.error || data.message)) || ('HTTP ' + res.status)));
        }
        const status = String(data.status || '').trim().toLowerCase();
        if (onPoll) {
          try { onPoll(data); } catch (e) {}
        }
        if (status === 'finished') {
          return (data.result && typeof data.result === 'object') ? data.result : {};
        }
        if (status === 'error') {
          throw new Error(String(data.error || `${label}: background job failed`));
        }
        await latencyJobSleep(delayMs);
        delayMs = Math.min(1600, Math.round(delayMs * 1.25));
      }
      throw new Error(`${label}: timeout while waiting for background job`);
    }

    async function postLatencyProbe(url, payload, options) {
      const opts = (options && typeof options === 'object') ? options : {};
      const res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(Object.assign({}, payload || {}, { async: true })),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data) {
        throw new Error(String((data && (data.error || data.message)) || ('HTTP ' + res.status)));
      }
      const jobId = String(data.job_id || data.jobId || '').trim();
      if (jobId) {
        return waitForLatencyJob(jobId, opts);
      }
      return data;
    }

    function setEntwareMarkButton(id, enabled) {
      const btn = $(id);
      if (!btn) return;
      const on = !!enabled;
      try { if (btn.type === 'checkbox') btn.checked = on; } catch (e) {}
      try { btn.classList.toggle('is-active', on); } catch (e) {}
      try { btn.setAttribute('aria-pressed', on ? 'true' : 'false'); } catch (e) {}
    }

    function isEntwareMarkEnabled(id) {
      const btn = $(id);
      if (!btn) return false;
      try {
        return !!btn.checked
          || String(btn.getAttribute('aria-pressed') || '').toLowerCase() === 'true'
          || btn.classList.contains('is-active');
      } catch (e) {}
      return false;
    }

    function wireEntwareMarkButton(id, onChange) {
      const btn = $(id);
      if (!btn) return;
      if (btn.dataset && btn.dataset.xkEntwareMarkWired === '1') return;
      const eventName = btn.type === 'checkbox' ? 'change' : 'click';
      btn.addEventListener(eventName, () => {
        const next = !!btn.checked;
        setEntwareMarkButton(id, next);
        try {
          if (typeof onChange === 'function') onChange(next);
        } catch (e) {}
      });
      if (btn.dataset) btn.dataset.xkEntwareMarkWired = '1';
      setEntwareMarkButton(id, isEntwareMarkEnabled(id));
    }

    function getConfigShellApi() {
      return getXkeenUiConfigShellApi();
    }

    function refreshRestartLog() {
      try {
        const api = getRestartLogApi();
        if (api && typeof api.load === 'function') return api.load();
      } catch (e) {}
      return null;
    }

    async function streamRestartJob(jobId, intro) {
      const api = getRestartLogApi();
      if (!api || !jobId || typeof api.streamJob !== 'function') return null;
      return api.streamJob(String(jobId), {
        clear: true,
        reveal: true,
        intro: String(intro || ''),
        maxWaitMs: 5 * 60 * 1000,
      });
    }

    function getFeatureLifecycle() {
      if (_featureLifecycle) return _featureLifecycle;
      const shell = getConfigShellApi();
      if (!shell) return null;
      const factory = (typeof shell.getFeatureLifecycle === 'function')
        ? shell.getFeatureLifecycle
        : shell.createFeatureLifecycle;
      if (typeof factory !== 'function') return null;
      try {
        _featureLifecycle = factory.call(shell, 'outbounds', {
          label: 'Outbounds',
          fileCodeId: IDS.fileCode,
          dirtySourceName: 'form',
        });
      } catch (e) {
        _featureLifecycle = null;
      }
      return _featureLifecycle;
    }

    function publishLifecycleState(patch, reason) {
      const lifecycle = getFeatureLifecycle();
      if (!lifecycle || typeof lifecycle.publish !== 'function') return null;
      try {
        return lifecycle.publish(patch || {}, reason || 'outbounds-state');
      } catch (e) {}
      return null;
    }

    function syncShellState(dir, items) {
      if (dir != null) _fragmentDir = String(dir || '');
      if (Array.isArray(items)) _fragmentItems = items.slice();

      const lifecycle = getFeatureLifecycle();
      if (!lifecycle || typeof lifecycle.syncTab !== 'function') return null;

      try {
        return lifecycle.syncTab({
          label: 'Outbounds',
          fileCodeId: IDS.fileCode,
          dir: _fragmentDir,
          items: _fragmentItems,
          activeFragment: getActiveFragment(),
        });
      } catch (e) {}
      return null;
    }

    function decorateFragmentName(name) {
      const value = String(name || '');
      if (!value) return '';
      if (/_hys2\.json$/i.test(value)) return value + ' (Hysteria2)';
      return value;
    }

    function appendFragmentOption(selectEl, value, label, opts) {
      if (!selectEl || !value) return null;
      const opt = document.createElement('option');
      opt.value = String(value);
      opt.textContent = String(label || decorateFragmentName(value));
      if (opts && opts.createSingle && opt.dataset) opt.dataset.createSingleOutbounds = '1';
      selectEl.appendChild(opt);
      return opt;
    }

    function applyActiveFragment(name, dir, items) {
      _activeFragment = name ? String(name) : null;
      if (_activeFragment) rememberActiveFragment(_activeFragment);
      const nextDir = (dir != null) ? String(dir || '') : _fragmentDir;
      const cleanDir = nextDir ? String(nextDir).replace(/\/+$/, '') : '';
      try {
        updateActiveFileLabel((cleanDir ? cleanDir + '/' : '') + (_activeFragment || ''), cleanDir);
      } catch (e) {}
      try { syncShellState(cleanDir, Array.isArray(items) ? items : null); } catch (e2) {}
      return _activeFragment;
    }

    function restoreFragmentSelection(sel, fragment, dir, items) {
      const selectEl = sel || $(IDS.fragmentSelect);
      const value = String(fragment || '').trim();
      if (!selectEl || !value) return;

      let opt = null;
      try {
        opt = Array.from(selectEl.options || []).find((item) => String(item.value || '') === value) || null;
      } catch (e) {}

      if (!opt) {
        try {
          opt = document.createElement('option');
          opt.value = value;
          opt.textContent = decorateFragmentName(value) + ' (текущий)';
          selectEl.appendChild(opt);
        } catch (e2) {}
      }

      try { selectEl.value = value; } catch (e3) {}
      applyActiveFragment(value, dir, items);
    }

    async function guardFragmentSwitch(next, prev, opts) {
      const config = (opts && typeof opts === 'object') ? opts : {};
      const lifecycle = getFeatureLifecycle();
      if (!lifecycle || typeof lifecycle.guardSwitch !== 'function') {
        if (typeof config.commit === 'function') {
          await Promise.resolve(config.commit());
        }
        return true;
      }
      return lifecycle.guardSwitch(Object.assign({
        currentValue: String(prev || ''),
        nextValue: String(next || ''),
        title: 'Несохранённые изменения',
        message: 'Во вкладке outbounds есть несохранённые изменения. Переключить файл и потерять их?',
        okText: 'Переключить',
        cancelText: 'Остаться',
      }, config));
    }

    function getCurrentUrl() {
      try {
        const input = $('outbounds-url');
        return input ? String(input.value || '').trim() : '';
      } catch (e) {}
      return '';
    }

    function cleanOutboundTag(value) {
      let tag = String(value || '').trim();
      tag = tag.replace(/\s+/g, '_').replace(/[^A-Za-z0-9_.:-]+/g, '_');
      tag = tag.replace(/^[_:.-]+|[_:.-]+$/g, '');
      return tag || 'proxy';
    }

    function getCurrentOutboundTag() {
      try {
        const input = $('outbounds-tag');
        return cleanOutboundTag(input ? input.value : 'proxy');
      } catch (e) {}
      return 'proxy';
    }

    function setOutboundTag(value) {
      try {
        const input = $('outbounds-tag');
        if (input) input.value = cleanOutboundTag(value || 'proxy');
        const trigger = $('outbounds-tag-trigger');
        if (trigger) trigger.title = `Tag outbound: ${cleanOutboundTag(value || 'proxy')}`;
      } catch (e) {}
    }

    function getOutboundsFormState() {
      return JSON.stringify({
        url: String(getCurrentUrl() || ''),
        tag: String(getCurrentOutboundTag() || 'proxy'),
      });
    }

    function syncDirtyUi(dirty) {
      try {
        const saveBtn = $('outbounds-save-btn');
        if (saveBtn) saveBtn.classList.toggle('dirty', !!dirty);
      } catch (e) {}
    }

    function syncDirtyState(forceDirty) {
      const currentValue = getOutboundsFormState();
      const savedValue = JSON.stringify({
        url: String(_savedUrl || ''),
        tag: String(_savedOutboundTag || 'proxy'),
      });
      const dirty = (typeof forceDirty === 'boolean')
        ? !!forceDirty
        : (currentValue !== savedValue);

      syncDirtyUi(dirty);

      const dirtyOpts = {
        sourceName: 'form',
        scopeLabel: 'Outbounds',
        confirmTitle: 'Несохранённые изменения',
        confirmMessage: 'Во вкладке outbounds есть несохранённые изменения. Переключить файл и потерять их?',
        okText: 'Переключить',
        cancelText: 'Остаться',
        label: 'Ссылка outbounds',
        summary: dirty ? 'Текущая ссылка отличается от последней сохранённой версии.' : '',
        currentValue: String(getCurrentUrl() || ''),
        savedValue: String(_savedUrl || ''),
      };

      const lifecycle = getFeatureLifecycle();
      if (lifecycle && typeof lifecycle.setDirty === 'function') {
        try {
          lifecycle.setDirty(dirty, dirtyOpts);
        } catch (e) {}
      }

      return dirty;
    }

    function getSelectedFragmentFromUI() {
      try {
        const sel = $(IDS.fragmentSelect);
        if (sel && sel.value) return String(sel.value);
      } catch (e) {}
      return null;
    }

    function rememberActiveFragment(name) {
      try {
        if (name) localStorage.setItem('xkeen.outbounds.fragment', String(name));
      } catch (e) {}
    }

    function restoreRememberedFragment() {
      try {
        const v = localStorage.getItem('xkeen.outbounds.fragment');
        if (v) return String(v);
      } catch (e) {}
      return null;
    }

    function getActiveFragment() {
      return getSelectedFragmentFromUI() || _activeFragment || restoreRememberedFragment() || null;
    }

    function updateActiveFileLabel(fullPathOrName, configsDir) {
      const codeEl = $(IDS.fileCode);
      if (!codeEl) return;
      const v = String(fullPathOrName || '');
      if (v) {
        codeEl.textContent = v;
        return;
      }
      try {
        const f = getActiveFragment();
        if (f && configsDir) {
          codeEl.textContent = String(configsDir).replace(/\/+$/, '') + '/' + f;
        } else if (f) {
          codeEl.textContent = f;
        }
      } catch (e) {}
    }

    function baseName(value) {
      try {
        const parts = String(value || '').split(/[\\/]+/);
        return String(parts[parts.length - 1] || '').trim();
      } catch (e) {}
      return String(value || '').trim();
    }

    function collectFragmentBasenames(values) {
      const list = Array.isArray(values) ? values : [values];
      return new Set(list.map((value) => baseName(value)).filter(Boolean));
    }

    function isRemovedFragmentName(value, removedFiles) {
      const name = baseName(value);
      return !!(name && removedFiles && removedFiles.has(name));
    }

    function forgetRememberedFragmentIfRemoved(removedFiles) {
      if (!removedFiles || !removedFiles.size) return;
      try {
        const remembered = restoreRememberedFragment();
        if (isRemovedFragmentName(remembered, removedFiles)) {
          localStorage.removeItem('xkeen.outbounds.fragment');
        }
      } catch (e) {}
    }

    async function refreshSubscriptionOutputFiles(force) {
      const now = Date.now();
      if (!force && _subscriptionOutputFiles && (now - _subscriptionOutputFilesTs) < 15000) {
        return _subscriptionOutputFiles;
      }
      const files = new Set();
      try {
        const res = await fetch('/api/xray/subscriptions', { cache: 'no-store', headers: { 'X-Subscriptions-Compact': '1' } });
        const data = await res.json().catch(() => ({}));
        const items = Array.isArray(data && data.subscriptions) ? data.subscriptions : [];
        items.forEach((sub) => {
          const name = baseName(sub && sub.output_file);
          if (name) files.add(name);
        });
      } catch (e) {}
      _subscriptionOutputFiles = files;
      _subscriptionOutputFilesTs = now;
      return files;
    }

    function getConfigOutbounds(cfg) {
      if (Array.isArray(cfg)) return cfg;
      if (cfg && typeof cfg === 'object' && Array.isArray(cfg.outbounds)) return cfg.outbounds;
      return [];
    }

    function isProxyOutbound(ob) {
      if (!ob || typeof ob !== 'object') return false;
      const protocol = String(ob.protocol || '').trim().toLowerCase();
      if (!protocol) return false;
      return !['freedom', 'blackhole', 'dns', 'loopback'].includes(protocol);
    }

    function summarizeOutboundsConfig(cfg) {
      const outbounds = getConfigOutbounds(cfg);
      const proxies = outbounds.filter(isProxyOutbound);
      const protocolCounts = {};
      const tags = [];
      proxies.forEach((ob) => {
        const protocol = String(ob.protocol || '').trim() || 'proxy';
        protocolCounts[protocol] = (protocolCounts[protocol] || 0) + 1;
        const tag = String(ob.tag || '').trim();
        if (tag) tags.push(tag);
      });
      return { outbounds, proxies, protocolCounts, tags };
    }

    function outboundsPoolSignatureValue(value) {
      if (Array.isArray(value)) return value.map(outboundsPoolSignatureValue);
      if (!value || typeof value !== 'object') return value;
      const out = {};
      Object.keys(value)
        .sort()
        .forEach((key) => {
          if (key === 'tag') return;
          out[key] = outboundsPoolSignatureValue(value[key]);
        });
      return out;
    }

    function outboundsProxySignature(ob) {
      if (!isProxyOutbound(ob)) return '';
      try {
        return JSON.stringify(outboundsPoolSignatureValue(ob));
      } catch (e) {}
      return '';
    }

    function outboundsDistinctProxySignatureCount(cfg) {
      const proxies = summarizeOutboundsConfig(cfg).proxies || [];
      const seen = new Set();
      proxies.forEach((ob) => {
        const signature = outboundsProxySignature(ob);
        if (signature) seen.add(signature);
      });
      return seen.size;
    }

    function renderOutboundsFragmentSummary(fileName, summary, opts) {
      const el = $('outbounds-fragment-summary');
      if (!el) return;
      const options = (opts && typeof opts === 'object') ? opts : {};
      const s = summary || summarizeOutboundsConfig(null);
      const title = String(options.title || 'Сгенерированный фрагмент подписки');
      const emptyMeta = String(options.emptyMeta || 'outbounds подписки');
      const protocols = Object.keys(s.protocolCounts || {})
        .sort()
        .map((key) => `${escapeHtml(key)} × ${Number(s.protocolCounts[key] || 0)}`)
        .join(' · ');
      const tags = (s.tags || []).map((tag) => `<code>${escapeHtml(tag)}</code>`).join('')
        || '<span class="outbounds-fragment-empty">Теги не найдены</span>';
      el.innerHTML = `
        <div class="outbounds-fragment-summary-head">
          <div>
            <div class="outbounds-fragment-summary-title">${escapeHtml(title)}</div>
            <div class="outbounds-fragment-summary-file"><code>${escapeHtml(fileName || '04_outbounds.*.json')}</code></div>
          </div>
          <div class="outbounds-fragment-count">${Number((s.proxies || []).length)} прокси</div>
        </div>
        <div class="outbounds-fragment-summary-meta">${protocols || escapeHtml(emptyMeta)}</div>
        <div class="outbounds-fragment-tags">${tags}</div>
      `;
    }

    function setOutboundsSummaryFragmentMode(mode, fileName, summary) {
      const body = $('outbounds-body');
      const input = $('outbounds-url');
      const summaryEl = $('outbounds-fragment-summary');
      const normalizedMode = String(mode || '').trim().toLowerCase();
      const enabled = !!normalizedMode;
      try {
        if (body) {
          body.classList.toggle('xk-outbounds-summary-fragment', enabled);
          body.classList.toggle('xk-outbounds-subscription-fragment', normalizedMode === 'subscription');
          body.classList.toggle('xk-outbounds-pool-fragment', normalizedMode === 'pool');
        }
      } catch (e) {}

      if (enabled) {
        if (input) {
          input.value = '';
          input.classList.remove('xk-invalid');
        }
        try { setOutboundTag('proxy'); } catch (e) {}
        try { renderParsePreview({ ok: false, scheme: '', fields: {}, errors: [], warnings: [] }); } catch (e) {}
        // The node-card panel is the single source of truth for both generated
        // subscriptions and manually assembled pools.  Do not repeat the same
        // proxy tags in a separate fragment summary above it.
        if (normalizedMode === 'subscription' || normalizedMode === 'pool') {
          try {
            if (summaryEl) {
              summaryEl.innerHTML = '';
              summaryEl.classList.add('hidden');
            }
          } catch (e2) {}
          return;
        }
        renderOutboundsFragmentSummary(fileName, summary, {
          title: 'Сгенерированный фрагмент подписки',
          emptyMeta: 'outbounds подписки',
        });
        try { if (summaryEl) summaryEl.classList.remove('hidden'); } catch (e2) {}
      } else {
        try { if (summaryEl) summaryEl.classList.add('hidden'); } catch (e) {}
      }
    }

    function setSubscriptionFragmentMode(enabled, fileName, summary) {
      setOutboundsSummaryFragmentMode(enabled ? 'subscription' : '', fileName, summary);
    }

    function setPoolFragmentMode(enabled, fileName, summary) {
      setOutboundsSummaryFragmentMode(enabled ? 'pool' : '', fileName, summary);
    }

    function isSubscriptionFragmentMode() {
      const body = $('outbounds-body');
      try { return !!(body && body.classList.contains('xk-outbounds-subscription-fragment')); } catch (e) {}
      return false;
    }

    function isOutboundsSummaryFragmentMode() {
      const body = $('outbounds-body');
      try { return !!(body && body.classList.contains('xk-outbounds-summary-fragment')); } catch (e) {}
      return false;
    }

    function isPoolGeneratedText(text) {
      return /Generated\s+by\s+XKeen\s+UI\s+\(outbounds\s+pool\)/i.test(String(text || ''));
    }

    function isSubscriptionGeneratedText(text) {
      return /Generated\s+by\s+XKeen\s+UI\s+subscription\b/i.test(String(text || ''));
    }

    function shouldUsePoolFragmentSummary(data, summary) {
      const s = summary || summarizeOutboundsConfig(null);
      const proxyCount = Array.isArray(s.proxies) ? s.proxies.length : 0;
      if (proxyCount <= 0) return false;
      if (isPoolGeneratedText(data && data.text)) return true;
      if (outboundsDistinctProxySignatureCount(data && data.config) > 1) return true;
      return !((data && data.url) || '') && proxyCount > 0;
    }

    function outboundsNodesApiUrl(suffix, fragment) {
      let url = '/api/xray/outbounds/nodes' + String(suffix || '');
      const f = (fragment != null) ? fragment : getActiveFragment();
      if (f) url += '?file=' + encodeURIComponent(String(f));
      return url;
    }

    function outboundsActiveApiUrl(fragment) {
      let url = '/api/xray/outbounds/active?all=1';
      const f = (fragment != null) ? fragment : getActiveFragment();
      if (f) url += '&file=' + encodeURIComponent(String(f));
      return url;
    }

    function outboundsNodePingStateKey(nodeKey, mode) {
      return [String(getActiveFragment() || ''), String(mode || _outboundsProbeMode), String(nodeKey || '')].join('::');
    }

    function outboundsNodeLatencyMap(mode) {
      return String(mode || _outboundsProbeMode) === 'tcp' ? _outboundsNodeTcpLatency : _outboundsNodeLatency;
    }

    function outboundsNodeLatencyEntry(nodeKey, mode) {
      const key = String(nodeKey || '').trim();
      const source = outboundsNodeLatencyMap(mode);
      const map = (source && typeof source === 'object') ? source : {};
      const item = key ? map[key] : null;
      return (item && typeof item === 'object') ? item : null;
    }

    function outboundsSetNodes(nodes, latency, tcpLatency) {
      _outboundsNodes = Array.isArray(nodes) ? nodes : [];
      _outboundsNodeLatency = (latency && typeof latency === 'object') ? latency : Object.create(null);
      _outboundsNodeTcpLatency = (tcpLatency && typeof tcpLatency === 'object') ? tcpLatency : Object.create(null);
      outboundsRenderNodeList();
    }

    function outboundsNodeSupportsTcpProbe(node) {
      const transport = String(node && node.transport || '').trim().toLowerCase();
      const protocol = String(node && node.protocol || '').trim().toLowerCase();
      const unsupported = new Set(['hysteria', 'hysteria2', 'hy2', 'kcp', 'mkcp', 'quic', 'tuic', 'wireguard']);
      return !!(node && node.host && node.port && !unsupported.has(transport) && !unsupported.has(protocol));
    }

    function outboundsProbeModeLabel() {
      return _outboundsProbeMode === 'tcp' ? 'TCP' : 'Proxy';
    }

    function outboundsProbeModeDescription() {
      return _outboundsProbeMode === 'tcp'
        ? 'TCP-проверка показывает доступность порта, как HAPP; она не подтверждает работу прокси.'
        : 'Proxy-проверка выполняет HTTPS-запрос через Xray и подтверждает реальный трафик.';
    }

    function outboundsSyncProbeModeControl() {
      const root = $(OUTBOUND_NODE_IDS.probeMode);
      if (!root || !root.querySelectorAll) return;
      root.querySelectorAll('[data-probe-mode]').forEach((button) => {
        const active = String(button.getAttribute('data-probe-mode') || '') === _outboundsProbeMode;
        button.classList.toggle('is-active', active);
        button.setAttribute('aria-pressed', active ? 'true' : 'false');
        button.disabled = !!_outboundsPingAllBusy;
      });
    }

    function outboundsSetProbeMode(mode) {
      const next = String(mode || '').trim().toLowerCase();
      if (!['tcp', 'proxy'].includes(next) || next === _outboundsProbeMode || _outboundsPingAllBusy) return;
      _outboundsProbeMode = next;
      xrayHideDelayHistory();
      outboundsSyncProbeModeControl();
      outboundsUpdatePingAllBtnState();
      try { outboundsRenderNodeList(); } catch (e) {}
      const statusEl = $('outbounds-status');
      if (statusEl) setOutboundsStatus(statusEl, outboundsProbeModeDescription(), 'info');
    }

    function outboundsActiveDisplayEnabled(settingsSnapshot) {
      try {
        let snapshot = settingsSnapshot;
        if (!snapshot) {
          const api = getXkeenSettingsApi();
          snapshot = api && typeof api.get === 'function' ? api.get() : null;
        }
        return !!(snapshot && snapshot.routing && snapshot.routing.showActiveOutbound === true);
      } catch (e) {}
      return false;
    }

    function outboundsApplyActiveDisplaySetting(settingsSnapshot, opts) {
      const enabled = outboundsActiveDisplayEnabled(settingsSnapshot);
      const statusEl = $(OUTBOUND_NODE_IDS.activeStatus);
      if (statusEl) {
        statusEl.hidden = true;
        statusEl.style.display = 'none';
        statusEl.classList.add('hidden');
        if (!enabled) {
          statusEl.textContent = '';
          statusEl.classList.remove('is-active');
          statusEl.classList.add('is-unknown');
        }
      }
      if (!enabled) {
        _outboundsActiveLoadSeq += 1;
        _outboundsActiveRuntime = null;
        outboundsClearActivePoll();
        if (!(opts && opts.render === false)) {
          try { outboundsRenderNodeList(); } catch (e) {}
        }
      } else {
        if (statusEl) statusEl.classList.add('hidden');
        outboundsRenderActiveStatus();
      }
      return enabled;
    }

    async function outboundsEnsureSettingsLoaded() {
      const api = getXkeenSettingsApi();
      if (!api || typeof api.fetchOnce !== 'function') {
        outboundsApplyActiveDisplaySetting(null, { render: false });
        return null;
      }
      try {
        const snapshot = await api.fetchOnce();
        outboundsApplyActiveDisplaySetting(snapshot);
        return snapshot;
      } catch (e) {
        outboundsApplyActiveDisplaySetting(null, { render: false });
        return null;
      }
    }

    function wireOutboundsSettings() {
      if (_outboundsSettingsUnsubscribe) return _outboundsSettingsUnsubscribe;
      const api = getXkeenSettingsApi();
      if (api && typeof api.subscribe === 'function') {
        _outboundsSettingsUnsubscribe = api.subscribe((snapshot, prevSnapshot) => {
          const wasEnabled = outboundsActiveDisplayEnabled(prevSnapshot);
          const enabled = outboundsApplyActiveDisplaySetting(snapshot);
          if (enabled && !wasEnabled && Array.isArray(_outboundsNodes) && _outboundsNodes.length && outboundsBodyIsVisible()) {
            try { refreshOutboundsActive(true, { fragment: getActiveFragment() || '' }); } catch (e) {}
          }
        }, { immediate: false });
        return _outboundsSettingsUnsubscribe;
      }
      const onChanged = (event) => {
        const snapshot = event && event.detail && event.detail.settings ? event.detail.settings : null;
        const enabled = outboundsApplyActiveDisplaySetting(snapshot);
        if (enabled && Array.isArray(_outboundsNodes) && _outboundsNodes.length && outboundsBodyIsVisible()) {
          try { refreshOutboundsActive(true, { fragment: getActiveFragment() || '' }); } catch (e) {}
        }
      };
      try { document.addEventListener('xkeen:ui-settings-changed', onChanged); } catch (e) {}
      _outboundsSettingsUnsubscribe = () => {
        try { document.removeEventListener('xkeen:ui-settings-changed', onChanged); } catch (e) {}
      };
      return _outboundsSettingsUnsubscribe;
    }

    function outboundsActiveNodeKey() {
      const active = _outboundsActiveRuntime && typeof _outboundsActiveRuntime === 'object'
        ? _outboundsActiveRuntime.active
        : null;
      return active && typeof active === 'object' ? String(active.key || '').trim() : '';
    }

    function outboundsActiveNodeTag() {
      const active = _outboundsActiveRuntime && typeof _outboundsActiveRuntime === 'object'
        ? _outboundsActiveRuntime.active
        : null;
      return active && typeof active === 'object' ? String(active.tag || '').trim() : '';
    }

    function outboundsNodeIsActive(node) {
      if (!node || typeof node !== 'object') return false;
      if (!outboundsActiveDisplayEnabled()) return false;
      const activeKey = outboundsActiveNodeKey();
      const activeTag = outboundsActiveNodeTag();
      const nodeKey = String(node.key || '').trim();
      const nodeTag = String(node.tag || '').trim();
      return !!((activeKey && nodeKey && activeKey === nodeKey) || (activeTag && nodeTag && activeTag === nodeTag));
    }

    function outboundsSetActiveRuntime(runtime, opts) {
      _outboundsActiveRuntime = (runtime && typeof runtime === 'object') ? runtime : null;
      outboundsRenderActiveStatus();
      if (!(opts && opts.render === false)) outboundsRenderNodeList();
    }

    function outboundsClearActivePoll() {
      if (!_outboundsActivePollTimer) return;
      try { clearTimeout(_outboundsActivePollTimer); } catch (e) {}
      _outboundsActivePollTimer = null;
    }

    function outboundsBodyIsVisible() {
      const body = $('outbounds-body');
      if (!body) return false;
      try {
        if (body.style && body.style.display === 'none') return false;
      } catch (e) {}
      try {
        const bodyStyle = (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function')
          ? window.getComputedStyle(body)
          : null;
        if (bodyStyle && bodyStyle.display === 'none') return false;
      } catch (e2) {}
      return true;
    }

    function outboundsScheduleActivePoll(fragment) {
      outboundsClearActivePoll();
      if (!outboundsActiveDisplayEnabled()) return;
      const nodes = Array.isArray(_outboundsNodes) ? _outboundsNodes : [];
      if (!nodes.length || !outboundsBodyIsVisible()) return;
      const targetFragment = String(fragment != null ? fragment : getActiveFragment() || '').trim();
      _outboundsActivePollTimer = setTimeout(() => {
        _outboundsActivePollTimer = null;
        try { refreshOutboundsActive(true, { fragment: targetFragment, poll: true }); } catch (e) {}
      }, 12000);
    }

    function outboundsActiveRuntimeText() {
      const runtime = _outboundsActiveRuntime && typeof _outboundsActiveRuntime === 'object' ? _outboundsActiveRuntime : {};
      const active = runtime.active && typeof runtime.active === 'object' ? runtime.active : null;
      if (active && (active.name || active.tag)) {
        const label = String(active.name || active.tag || '').trim();
        const tag = String(active.tag || '').trim();
        const lastSeen = String(active.last_seen || '').trim();
        const source = String(active.source || '').trim();
        const tail = [
          active.file ? `файл ${active.file}` : '',
          lastSeen ? `лог ${lastSeen}` : '',
          source ? source : '',
        ].filter(Boolean).join(' · ');
        return `Сейчас/последний выбор: ${label}${tag && tag !== label ? ` (${tag})` : ''}${tail ? ` · ${tail}` : ''}`;
      }
      const reason = String(runtime.reason || '').trim();
      if (reason === 'logs_unavailable') return 'Активный узел: логи Xray недоступны.';
      if (reason === 'no_match') return 'Активный узел: пока не найден в последних логах.';
      if (reason === 'no_nodes') return 'Активный узел: в фрагменте нет proxy-узлов.';
      if (reason === 'runtime_error') return 'Активный узел: не удалось прочитать runtime-статус.';
      return 'Активный узел: ожидаю данных Xray.';
    }

    function outboundsRenderActiveStatus() {
      const el = $(OUTBOUND_NODE_IDS.activeStatus);
      if (!el) return;
      if (!outboundsActiveDisplayEnabled()) {
        el.textContent = '';
        el.hidden = true;
        el.style.display = 'none';
        el.classList.add('hidden');
        el.classList.remove('is-active');
        el.classList.add('is-unknown');
        return;
      }
      const runtime = _outboundsActiveRuntime && typeof _outboundsActiveRuntime === 'object' ? _outboundsActiveRuntime : {};
      const hasActive = !!(runtime.active && typeof runtime.active === 'object');
      el.textContent = outboundsActiveRuntimeText();
      el.hidden = false;
      el.style.display = '';
      el.classList.remove('hidden');
      el.classList.toggle('is-active', hasActive);
      el.classList.toggle('is-unknown', !hasActive);
    }

    function outboundsSetNodesVisible(visible) {
      const panel = $(OUTBOUND_NODE_IDS.panel);
      if (!panel) return;
      try { panel.classList.toggle('hidden', !visible); } catch (e) {}
    }

    function isCurrentOutboundsFragmentRequest(fragment, seq, kind) {
      const active = String(getActiveFragment() || '').trim();
      const expected = String(fragment || '').trim();
      const currentSeq = kind === 'active'
        ? _outboundsActiveLoadSeq
        : (kind === 'nodes' ? _outboundsNodesLoadSeq : _outboundsLoadSeq);
      return seq === currentSeq && active === expected;
    }

    function outboundsCanRelayoutNodeList() {
      const body = $('outbounds-body');
      const panel = $(OUTBOUND_NODE_IDS.panel);
      const listEl = $(OUTBOUND_NODE_IDS.list);
      if (!body || !panel || !listEl) return false;
      try {
        if (body.style && body.style.display === 'none') return false;
      } catch (e) {}
      try {
        if (panel.classList && panel.classList.contains('hidden')) return false;
      } catch (e2) {}
      try {
        const bodyStyle = (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function')
          ? window.getComputedStyle(body)
          : null;
        if (bodyStyle && bodyStyle.display === 'none') return false;
      } catch (e3) {}
      try {
        const panelStyle = (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function')
          ? window.getComputedStyle(panel)
          : null;
        if (panelStyle && panelStyle.display === 'none') return false;
      } catch (e4) {}
      const width = Number(listEl.clientWidth || panel.clientWidth || body.clientWidth || 0);
      return width > 0;
    }

    function scheduleOutboundsNodeListLayout() {
      const nodes = Array.isArray(_outboundsNodes) ? _outboundsNodes : [];
      if (!nodes.length) return;
      const seq = ++_outboundsNodeLayoutSeq;
      const run = () => {
        if (seq !== _outboundsNodeLayoutSeq) return;
        if (!outboundsCanRelayoutNodeList()) return;
        const listEl = $(OUTBOUND_NODE_IDS.list);
        if (!listEl) return;
        try { void listEl.offsetHeight; } catch (e) {}
        try { outboundsRenderNodeList(); } catch (e2) {}
      };

      run();
      try { requestAnimationFrame(run); } catch (e) { setTimeout(run, 0); }
      setTimeout(run, 0);
      setTimeout(run, 60);
      setTimeout(run, 180);
    }

    function onShow(opts) {
      const reason = String((opts && opts.reason) || 'show');
      const rerunLayout = () => {
        try {
          const body = $('outbounds-body');
          if (!body || body.style.display === 'none') return;
        } catch (e) {}
        try { scheduleOutboundsNodeListLayout(); } catch (e2) {}
        try { refreshOutboundsActive(true, { fragment: getActiveFragment() || '' }); } catch (e3) {}
      };

      try {
        requestAnimationFrame(() => {
          rerunLayout();
          try { setTimeout(rerunLayout, 0); } catch (e) {}
          try { setTimeout(rerunLayout, 120); } catch (e2) {}
          try { setTimeout(rerunLayout, 260); } catch (e3) {}
        });
      } catch (e) {
        rerunLayout();
      }

      return reason;
    }

    async function refreshOutboundsNodes(visible, opts) {
      const requestSeq = ++_outboundsNodesLoadSeq;
      const requestFragment = String((opts && opts.fragment) != null ? opts.fragment : getActiveFragment() || '').trim();
      try {
        const res = await fetch(outboundsNodesApiUrl('', requestFragment), { cache: 'no-store' });
        const data = await res.json().catch(() => ({}));
        if (!isCurrentOutboundsFragmentRequest(requestFragment, requestSeq, 'nodes')) return false;
        if (!res.ok || !data || data.ok === false) {
          outboundsSetNodes([], {}, {});
          outboundsSetNodesVisible(false);
          return false;
        }
        outboundsSetNodes(
          Array.isArray(data.nodes) ? data.nodes : [],
          (data.node_latency && typeof data.node_latency === 'object') ? data.node_latency : {},
          (data.node_tcp_latency && typeof data.node_tcp_latency === 'object') ? data.node_tcp_latency : {},
        );
        const hasNodes = Array.isArray(data.nodes) && data.nodes.length > 0;
        outboundsSetNodesVisible(visible !== false && hasNodes);
        if (visible !== false && hasNodes) {
          scheduleOutboundsNodeListLayout();
          try { refreshOutboundsActive(true, { fragment: requestFragment }); } catch (e) {}
        } else {
          outboundsSetActiveRuntime({ available: false, active: null, reason: hasNodes ? 'hidden' : 'no_nodes' }, { render: false });
          outboundsClearActivePoll();
        }
        return hasNodes;
      } catch (e) {
        if (!isCurrentOutboundsFragmentRequest(requestFragment, requestSeq, 'nodes')) return false;
        outboundsSetNodes([], {}, {});
        outboundsSetActiveRuntime({ available: false, active: null, reason: 'no_nodes' });
        outboundsSetNodesVisible(false);
        outboundsClearActivePoll();
        return false;
      }
    }

    async function refreshOutboundsActive(visible, opts) {
      const requestSeq = ++_outboundsActiveLoadSeq;
      const requestFragment = String((opts && opts.fragment) != null ? opts.fragment : getActiveFragment() || '').trim();
      const shouldPoll = !(opts && opts.poll === false);
      try {
        if (!outboundsActiveDisplayEnabled()) {
          _outboundsActiveRuntime = null;
          outboundsRenderActiveStatus();
          outboundsClearActivePoll();
          if (visible !== false) {
            try { outboundsRenderNodeList(); } catch (e) {}
          }
          return false;
        }
        const nodes = Array.isArray(_outboundsNodes) ? _outboundsNodes : [];
        if (visible === false || !nodes.length) {
          outboundsSetActiveRuntime(
            { available: false, active: null, reason: nodes.length ? 'hidden' : 'no_nodes' },
            { render: visible !== false },
          );
          outboundsClearActivePoll();
          return false;
        }
        const res = await fetch(outboundsActiveApiUrl(requestFragment), { cache: 'no-store' });
        const data = await res.json().catch(() => ({}));
        if (!isCurrentOutboundsFragmentRequest(requestFragment, requestSeq, 'active')) return false;
        if (!res.ok || !data || data.ok === false) {
          outboundsSetActiveRuntime({ available: false, active: null, reason: 'runtime_error' });
          return false;
        }
        outboundsSetActiveRuntime(data);
        if (shouldPoll) outboundsScheduleActivePoll(requestFragment);
        return !!(data && data.active);
      } catch (e) {
        if (!isCurrentOutboundsFragmentRequest(requestFragment, requestSeq, 'active')) return false;
        outboundsSetActiveRuntime({ available: false, active: null, reason: 'runtime_error' });
        if (shouldPoll) outboundsScheduleActivePoll(requestFragment);
        return false;
      }
    }

    function outboundsUpdatePingAllBtnState() {
      const btn = $(OUTBOUND_NODE_IDS.pingAll);
      if (!btn) return;
      const nodes = Array.isArray(_outboundsNodes) ? _outboundsNodes : [];
      outboundsSyncProbeModeControl();
      const hasPingable = nodes.some((node) => node && node.key && node.tag
        && (_outboundsProbeMode !== 'tcp' || outboundsNodeSupportsTcpProbe(node)));
      const busy = !!_outboundsPingAllBusy;
      const tooltip = busy
        ? `Идёт ${outboundsProbeModeLabel()}-проверка всех proxy-узлов.`
        : (hasPingable
          ? `${outboundsProbeModeDescription()} Проверить поддерживаемые узлы в текущем 04_outbounds-фрагменте.`
          : (_outboundsProbeMode === 'tcp'
            ? 'В текущем outbounds-фрагменте нет узлов с TCP-транспортом для проверки.'
            : 'В текущем outbounds-фрагменте нет proxy-узлов для проверки.'));
      btn.setAttribute('data-tooltip', tooltip);
      btn.setAttribute('title', tooltip);
      btn.setAttribute('aria-label', busy
        ? `Идёт ${outboundsProbeModeLabel()}-проверка proxy-узлов`
        : (hasPingable ? `Пинг proxy-узлов (${outboundsProbeModeLabel()})` : 'Пинг proxy-узлов недоступен'));
      btn.disabled = busy || !hasPingable;
      btn.classList.toggle('is-busy', busy);
      if (busy) btn.setAttribute('aria-busy', 'true');
      else btn.removeAttribute('aria-busy');
    }

    function outboundsRenderNodeList() {
      xrayHideDelayHistory();
      const panel = $(OUTBOUND_NODE_IDS.panel);
      const caption = $(OUTBOUND_NODE_IDS.caption);
      const summary = $(OUTBOUND_NODE_IDS.summary);
      const listEl = $(OUTBOUND_NODE_IDS.list);
      const empty = $(OUTBOUND_NODE_IDS.empty);
      if (!panel || !caption || !summary || !listEl || !empty) return;

      const nodes = Array.isArray(_outboundsNodes) ? _outboundsNodes : [];
      const renderedNodes = nodes
        .map((node, index) => ({ node, index, active: outboundsNodeIsActive(node) }))
        .sort((a, b) => {
          if (a.active !== b.active) return a.active ? -1 : 1;
          return a.index - b.index;
        });
      const isSubscription = isSubscriptionFragmentMode();
      const rows = [];
      renderedNodes.forEach((entry) => {
        const node = entry.node;
        const keyText = String(node && node.key ? node.key : '').trim();
        const tagText = String(node && node.tag ? node.tag : '').trim();
        const key = escapeHtml(keyText);
        const countryBadge = countryFlagBadgeHtml(nodeCountryFlagInfo(node));
        const name = escapeHtml(nodeDisplayNameWithCountry(node, tagText || 'proxy'));
        const tag = escapeHtml(tagText);
        const stateLabel = isSubscription ? '\u0432\u043a\u043b\u044e\u0447\u0451\u043d' : (tag || 'proxy');
        const protocol = escapeHtml(String(node && node.protocol ? node.protocol : ''));
        const transport = escapeHtml(String(node && node.transport ? node.transport : ''));
        const security = escapeHtml(String(node && node.security ? node.security : ''));
        const protocolSummary = [protocol, transport, security].filter(Boolean).join(' · ') || '—';
        const host = escapeHtml(String(node && node.host ? node.host : ''));
        const port = escapeHtml(String(node && (node.port || node.port === 0) ? node.port : ''));
        const detail = escapeHtml(String(node && node.detail ? node.detail : ''));
        const endpoint = [host, port].filter(Boolean).join(':');
        const canPing = !!(keyText && tagText && (_outboundsProbeMode !== 'tcp' || outboundsNodeSupportsTcpProbe(node)));
        const pingBusy = !!_outboundsNodePingState[outboundsNodePingStateKey(keyText, _outboundsProbeMode)];
        const isActiveRoute = !!entry.active;
        const latencyEntry = outboundsNodeLatencyEntry(keyText, _outboundsProbeMode);
        const latencyHasDelay = !!(latencyEntry && latencyEntry.delay_ms != null && latencyEntry.delay_ms !== '' && Number.isFinite(Number(latencyEntry.delay_ms)) && Number(latencyEntry.delay_ms) >= 0);
        const latencyStatus = String(latencyEntry && latencyEntry.status || '').trim().toLowerCase();
        const showRuntimeActiveInsteadOfFail = isActiveRoute && !pingBusy && canPing && !latencyHasDelay && latencyStatus === 'error';
        const latencyLabel = showRuntimeActiveInsteadOfFail ? 'активен' : subsNodeLatencyLabel(latencyEntry, pingBusy, canPing);
        const latencyTooltip = showRuntimeActiveInsteadOfFail
          ? `${outboundsActiveRuntimeText()}. Последний ping этого узла завершился ошибкой, но Xray сейчас выбирает его по логам.`
          : (canPing
            ? `${subsNodeLatencyTooltip(latencyEntry, pingBusy, canPing)}\n${outboundsProbeModeDescription()}`
            : (_outboundsProbeMode === 'tcp' && keyText && tagText
              ? 'TCP-проверка недоступна для UDP/QUIC-транспорта.'
              : subsNodeLatencyTooltip(latencyEntry, pingBusy, canPing)));
        const latencyClass = showRuntimeActiveInsteadOfFail ? 'is-active-route' : subsNodeLatencyTone(latencyEntry, pingBusy, canPing);
        const activeTooltip = isActiveRoute ? escapeHtml(outboundsActiveRuntimeText()) : '';
        const finalStateLabel = isActiveRoute ? 'сейчас' : stateLabel;
        const probeHtml = xrayNodeProbeHtml({
          nodeKey: keyText,
          label: latencyLabel,
          tone: latencyClass,
          tooltip: latencyTooltip,
          pending: pingBusy,
          canPing,
          entry: latencyEntry,
          scope: 'outbounds',
          probeMode: _outboundsProbeMode,
          extraClass: 'xk-outbounds-node-ping',
        });
        rows.push(`
          <div class="xk-sub-node-item xk-outbounds-node-item is-enabled ${isActiveRoute ? 'is-active-route' : ''}" data-node-key="${key}" ${activeTooltip ? `title="${activeTooltip}"` : ''}>
            <div class="xk-sub-node-main">
              <div class="xk-sub-node-name">${countryBadge}<span class="xk-sub-node-title-text">${name}</span></div>
              <div class="xk-sub-node-meta xk-sub-node-protocol" aria-label="Технические параметры">
                <span class="xk-sub-node-protocol-text">${protocolSummary}</span>
              </div>
              <div class="xk-sub-node-endpoint-cell" aria-label="Endpoint">
                ${endpoint ? `<span class="xk-sub-node-endpoint">${endpoint}</span>` : '<span class="xk-sub-node-endpoint">—</span>'}
                ${detail ? `<span class="xk-sub-node-detail">${detail}</span>` : ''}
              </div>
            </div>
            <div class="xk-sub-node-side">
              <div class="xk-sub-node-health-cell">
                ${probeHtml}
                <div class="xk-sub-node-state is-enabled ${isActiveRoute ? 'is-active-route' : ''}">${finalStateLabel}</div>
              </div>
            </div>
          </div>
        `);
      });

      summary.textContent = String(nodes.length || 0);
      caption.textContent = nodes.length === 1
        ? 'Одиночный proxy-узел из текущего outbounds-фрагмента.'
        : (nodes.length > 1 ? `Пул proxy-узлов: ${nodes.length}.` : 'Proxy-узлы не найдены.');
      listEl.innerHTML = rows.join('');
      empty.style.display = rows.length ? 'none' : 'block';
      empty.textContent = 'Proxy-узлы не найдены.';
      outboundsSetNodesVisible(nodes.length > 0);
      if (isSubscription) {
        caption.textContent = nodes.length === 1
          ? '\u041e\u0434\u0438\u043d proxy-\u0443\u0437\u0435\u043b \u0438\u0437 \u043f\u043e\u0434\u043f\u0438\u0441\u043e\u0447\u043d\u043e\u0433\u043e generated-\u0444\u0440\u0430\u0433\u043c\u0435\u043d\u0442\u0430.'
          : (nodes.length > 1 ? `\u041f\u043e\u0434\u043f\u0438\u0441\u043e\u0447\u043d\u044b\u0439 generated-\u0444\u0440\u0430\u0433\u043c\u0435\u043d\u0442: ${nodes.length} proxy-\u0443\u0437\u043b\u043e\u0432.` : 'Proxy-\u0443\u0437\u043b\u044b \u043f\u043e\u0434\u043f\u0438\u0441\u043a\u0438 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u044b.');
        empty.textContent = 'Proxy-\u0443\u0437\u043b\u044b \u043f\u043e\u0434\u043f\u0438\u0441\u043a\u0438 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u044b.';
      }
      outboundsUpdatePingAllBtnState();
      scheduleXrayDelayFreshnessRender();

      Array.from(listEl.querySelectorAll('.xk-outbounds-node-ping')).forEach((btn) => {
        btn.addEventListener('click', async (e) => {
          e.preventDefault();
          e.stopPropagation();
          if (btn.disabled) return;
          const nodeKey = String(btn.getAttribute('data-node-key') || '').trim();
          if (!nodeKey) return;
          await outboundsProbeNode(nodeKey);
        });
      });
    }

    async function outboundsProbeNode(nodeKey) {
      const key = String(nodeKey || '').trim();
      if (!key) return false;
      const mode = _outboundsProbeMode;
      const pendingKey = outboundsNodePingStateKey(key, mode);
      if (_outboundsNodePingState[pendingKey]) return false;
      _outboundsNodePingState[pendingKey] = true;
      try { outboundsRenderNodeList(); } catch (e) {}
      const statusEl = $('outbounds-status');
      if (statusEl) setOutboundsStatus(statusEl, `Проверяю ${mode === 'tcp' ? 'TCP-доступность' : 'реальный трафик'} proxy-узла…`, 'loading');
      try {
        const res = await fetch(outboundsNodesApiUrl('/ping'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ node_key: key, mode }),
        });
        const data = await res.json().catch(() => ({}));
        if (data && data.entry) outboundsNodeLatencyMap(mode)[key] = data.entry;
        if (!res.ok || !data || data.ok === false) {
          const rawError = String((data && (data.error || data.message)) || '');
          const msg = rawError
            ? subsProbeFailureMessage(rawError, mode === 'tcp' ? 'TCP-порт узла' : 'proxy-узел')
            : 'Не удалось начать проверку подключения через proxy-узел. Повторите попытку позже.';
          if (statusEl) setOutboundsStatus(statusEl, msg, 'warning');
          return false;
        }
        const delay = Number(data.delay_ms || (data.entry && data.entry.delay_ms));
        if (statusEl) {
          setOutboundsStatus(statusEl, Number.isFinite(delay) && delay >= 0
            ? `${mode === 'tcp' ? 'TCP-задержка' : 'Задержка proxy-узла'}: ${Math.round(delay)} мс.`
            : 'Проверка proxy-узла завершена.', 'success');
        }
        return true;
      } catch (e) {
        const msg = subsProbeFailureMessage(e && e.message ? e.message : e, 'proxy-узел');
        if (statusEl) setOutboundsStatus(statusEl, msg, 'warning');
        return false;
      } finally {
        delete _outboundsNodePingState[pendingKey];
        try { outboundsRenderNodeList(); } catch (e3) {}
      }
    }

    async function outboundsProbeAllNodes() {
      if (_outboundsPingAllBusy) return false;
      const mode = _outboundsProbeMode;
      const nodes = (Array.isArray(_outboundsNodes) ? _outboundsNodes : [])
        .filter((node) => node && node.key && node.tag && (mode !== 'tcp' || outboundsNodeSupportsTcpProbe(node)));
      const statusEl = $('outbounds-status');
      if (!nodes.length) {
        if (statusEl) setOutboundsStatus(statusEl, 'В текущем outbounds-фрагменте нет proxy-узлов для проверки.', 'warning');
        return false;
      }

      _outboundsPingAllBusy = true;
      const pendingKeys = nodes.map((node) => outboundsNodePingStateKey(String(node.key || ''), mode)).filter(Boolean);
      pendingKeys.forEach((key) => { _outboundsNodePingState[key] = true; });
      outboundsUpdatePingAllBtnState();
      try { outboundsRenderNodeList(); } catch (e) {}
      if (statusEl) setOutboundsStatus(statusEl, `Проверяю ${mode === 'tcp' ? 'TCP-порты' : 'реальный трафик'}: ${nodes.length} proxy-узлов…`, 'loading');

      try {
        const data = await postLatencyProbe(outboundsNodesApiUrl('/ping-bulk'), {
          node_keys: nodes.map((node) => String(node.key || '')).filter(Boolean),
          mode,
        }, {
          label: 'bulk outbounds latency probe',
          onPoll: (job) => {
            const status = String(job && job.status || '').trim();
            if (statusEl && (status === 'queued' || status === 'running')) {
              setOutboundsStatus(statusEl, `Проверяю ${mode === 'tcp' ? 'TCP-порты' : 'реальный трафик'} в фоне: ${nodes.length} proxy-узлов…`, 'loading');
            }
          },
        });
        const latencyField = mode === 'tcp' ? 'node_tcp_latency' : 'node_latency';
        if (data[latencyField] && typeof data[latencyField] === 'object') {
          outboundsNodeLatencyMap(mode) && Object.assign(outboundsNodeLatencyMap(mode), data[latencyField]);
        } else if (Array.isArray(data.results)) {
          data.results.forEach((item) => {
            const key = String(item && item.node_key || '').trim();
            if (!key || !item || !item.entry) return;
            outboundsNodeLatencyMap(mode)[key] = item.entry;
          });
        }
        const ok = Number(data.ok_count || 0);
        const failed = Number(data.failed_count || 0);
        const total = Number(data.requested || nodes.length);
        if (statusEl) {
          setOutboundsStatus(statusEl, failed <= 0
            ? `Проверено proxy-узлов: ${ok}.`
            : `Проверено ${ok} из ${total}: ${subsProbeFailureCountText(failed)}.`, failed <= 0 ? 'success' : 'warning');
        }
        return failed <= 0;
      } catch (e) {
        const msg = subsProbeBatchFailureMessage(e && e.message ? e.message : e, 'узлов');
        if (statusEl) setOutboundsStatus(statusEl, msg, 'warning');
        return false;
      } finally {
        pendingKeys.forEach((key) => { delete _outboundsNodePingState[key]; });
        _outboundsPingAllBusy = false;
        outboundsUpdatePingAllBtnState();
        try { outboundsRenderNodeList(); } catch (e) {}
      }
    }

    async function isSubscriptionOutputFragment(fileName) {
      const name = baseName(fileName);
      if (!name) return false;
      const files = await refreshSubscriptionOutputFiles(false);
      return !!(files && files.has(name));
    }

    async function refreshFragmentsList(opts) {
      const sel = $(IDS.fragmentSelect);
      if (!sel) return;

      const notify = !!(opts && opts.notify);
      const removedFiles = collectFragmentBasenames(opts && (opts.removedFiles || opts.removedFile));
      forgetRememberedFragmentIfRemoved(removedFiles);

      let data = null;
      try {
        const res = await fetch('/api/outbounds/fragments', { cache: 'no-store' });
        data = await res.json().catch(() => null);
      } catch (e) {
        data = null;
      }
      if (!data || !data.ok || !Array.isArray(data.items)) {
        try { if (notify) toastXkeen('Не удалось обновить список outbounds', 'error'); } catch (e) {}
        return;
      }

      const items = removedFiles.size
        ? data.items.filter((it) => !isRemovedFragmentName(it && it.name, removedFiles))
        : data.items.slice();
      const rawCurrentDefault = (data.current || sel.dataset.current || '').toString();
      const currentDefault = isRemovedFragmentName(rawCurrentDefault, removedFiles) ? '' : rawCurrentDefault;
      const rememberedRaw = restoreRememberedFragment();
      const remembered = isRemovedFragmentName(rememberedRaw, removedFiles) ? '' : rememberedRaw;
      const activeRaw = getActiveFragment();
      const activePreferred = isRemovedFragmentName(activeRaw, removedFiles) ? '' : activeRaw;
      const preferred = (activePreferred || remembered || currentDefault || (items[0] ? items[0].name : '')).toString();

      try { if (sel.dataset) sel.dataset.dir = String(data.dir || ''); } catch (e) {}
      sel.innerHTML = '';

      const names = items.map((it) => String(it.name || '')).filter(Boolean);
      const optionNames = names.slice();
      if (currentDefault && names.indexOf(currentDefault) === -1) {
        const opt = document.createElement('option');
        opt.value = currentDefault;
        opt.textContent = decorateFragmentName(currentDefault) + ' (текущий)';
        sel.appendChild(opt);
      }

      if (currentDefault && optionNames.indexOf(currentDefault) === -1) optionNames.push(currentDefault);
      if (optionNames.indexOf(DEFAULT_SINGLE_OUTBOUNDS_FRAGMENT) === -1) {
        appendFragmentOption(sel, DEFAULT_SINGLE_OUTBOUNDS_FRAGMENT, CREATE_SINGLE_OUTBOUNDS_LABEL, { createSingle: true });
        optionNames.push(DEFAULT_SINGLE_OUTBOUNDS_FRAGMENT);
      }

      items.forEach((it) => {
        const name = String(it.name || '');
        if (!name) return;
        const opt = document.createElement('option');
        opt.value = name;
        opt.textContent = decorateFragmentName(name);
        sel.appendChild(opt);
      });

      try {
        const finalChoice = optionNames.indexOf(preferred) !== -1 ? preferred : (currentDefault || (optionNames[0] || ''));
        if (finalChoice) sel.value = finalChoice;
        const dir = data.dir ? String(data.dir).replace(/\/+$/, '') : '';
        applyActiveFragment(sel.value || finalChoice || null, dir, items);
      } catch (e) {}

      // Wire refresh button
      try {
        const btn = $(IDS.fragmentRefresh);
        if (btn && !btn.dataset.xkWired) {
          btn.addEventListener('click', async (e) => {
            e.preventDefault();
            const prev = getActiveFragment();
            const prevDir = _fragmentDir;
            await refreshFragmentsList({ notify: true });
            const next = getActiveFragment();
            if (!next || next === prev) return;
            await guardFragmentSwitch(next, prev, {
              onCancel: () => restoreFragmentSelection(sel, prev, prevDir, _fragmentItems),
              commit: async () => { await load(); },
            });
          });
          btn.dataset.xkWired = '1';
        }
      } catch (e) {}

      // Success toast (only when explicitly requested)
      try { if (notify) toastXkeen('Список outbounds обновлён', 'success'); } catch (e) {}

      // Wire select change
      try {
        if (!sel.dataset.xkWired) {
          sel.addEventListener('change', async () => {
            const next = String(sel.value || '');
            if (!next) return;
            const prev = _activeFragment || String(sel.dataset.current || '');
            const dir = sel.dataset && sel.dataset.dir ? String(sel.dataset.dir) : _fragmentDir;
            await guardFragmentSwitch(next, prev, {
              onCancel: () => restoreFragmentSelection(sel, prev, dir, _fragmentItems),
              commit: async () => {
                applyActiveFragment(next, dir);
                await load();
              },
            });
          });
          sel.dataset.xkWired = '1';
        }
      } catch (e) {}
    }

    function wireButton(btnId, handler) {
      const btn = $(btnId);
      if (!btn) return;
      if (btn.dataset && btn.dataset.xkeenWired === '1') return;

      btn.addEventListener('click', (e) => {
        e.preventDefault();
        handler();
      });

      if (btn.dataset) btn.dataset.xkeenWired = '1';
    }

    function bindConfigAction(btnId, handler, opts) {
      const lifecycle = getFeatureLifecycle();
      if (!lifecycle || typeof lifecycle.bindAction !== 'function') return false;
      try {
        return !!lifecycle.bindAction(btnId, handler, opts || {});
      } catch (e) {}
      return false;
    }

    function wireHeader(headerId, handler) {
      const header = $(headerId);
      if (!header) return;
      if (header.dataset && header.dataset.xkeenWiredHeader === '1') return;

      const activate = (e) => {
        const target = e.target;
        if (target && (target.closest && target.closest('button, a, input, label, select, textarea'))) return;
        e.preventDefault();
        handler();
      };

      header.addEventListener('click', activate);
      header.addEventListener('keydown', (e) => {
        const key = String(e && e.key || '');
        if (key !== 'Enter' && key !== ' ') return;
        activate(e);
      });

      if (header.dataset) header.dataset.xkeenWiredHeader = '1';
    }

    function shouldRestartAfterSave() {
      // Global toggle on panel.html; absent on dedicated pages => default true
      const cb = $('global-autorestart-xkeen');
      if (!cb) return true;
      return !!cb.checked;
    }

    /* Outbounds: URL hints (dropdown protocol/type/security)
     * These dropdowns do NOT replace the generator, they only help avoid mistakes when pasting links.
     * We auto-detect current scheme and update dropdowns; and if user changes type/security for vless/trojan,
     * we gently apply params back to the URL (only type/security).
     */

    function detectScheme(url) {
      const s = String(url || '').trim();
      const m = s.match(/^([a-zA-Z][a-zA-Z0-9+.-]*):\/\//);
      return m ? m[1].toLowerCase() : '';
    }

    function safeB64Decode(str) {
      // Decode URL-safe base64 into a UTF-8 string.
      // Works better for vmess:// with non-ascii tags.
      try {
        let s = String(str || '').trim().replace(/-/g, '+').replace(/_/g, '/');
        s = s.padEnd(s.length + ((4 - (s.length % 4)) % 4), '=');
        const bin = atob(s);
        // If TextDecoder exists, treat as UTF-8 bytes.
        if (typeof TextDecoder !== 'undefined') {
          const bytes = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
          return new TextDecoder('utf-8', { fatal: false }).decode(bytes);
        }
        return bin;
      } catch (e) {
        return '';
      }
    }

    function safeB64Encode(str) {
      // Encode UTF-8 string into URL-safe base64 without padding.
      try {
        let bin = '';
        if (typeof TextEncoder !== 'undefined') {
          const bytes = new TextEncoder().encode(String(str || ''));
          // bytes length is small (vmess json), safe to concat
          for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
        } else {
          bin = String(str || '');
        }
        return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
      } catch (e) {
        return '';
      }
    }

    function escapeHtml(s) {
      return String(s || '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }

    function countryCodeFromRegionalIndicators(text) {
      const value = String(text || '');
      return /[\u{1F1E6}-\u{1F1FF}]{2}|[\u{1F3F3}\u{1F3F4}]/u.test(value) ? nodeCountryCode(value) : '';
    }

    function countryCodeFromTokens(text) {
      const clean = String(text || '')
        .replace(/[\u{1F1E6}-\u{1F1FF}\u{1F3F3}\u{1F3F4}\uFE0F\u200D]/gu, ' ')
        .replace(/--+/g, ' ');
      const tokens = clean.split(/[\s._/\\|()[\]{}:,;+"'<>-]+/).filter(Boolean);
      for (let i = 0; i < Math.min(tokens.length, 8); i += 1) {
        const rawToken = String(tokens[i] || '').trim();
        if (!/^[A-Z]{2,3}$/.test(rawToken)) continue;
        const token = rawToken.toUpperCase();
        const code = normalizeCountryCode(token);
        if (code) return code;
      }
      return '';
    }

    function countryCodeFromText(text) {
      const value = String(text || '');
      if (!value.trim()) return '';
      const emojiCode = countryCodeFromRegionalIndicators(value);
      if (emojiCode) return emojiCode;
      const tokenCode = countryCodeFromTokens(value);
      if (tokenCode) return tokenCode;
      // Pool tags commonly use underscores and dots (for example,
      // `YYY_Netherlands.0005`). Those characters are word characters for
      // regex `\b`, so normalize them before matching country-name rules.
      const countryText = value.replace(/[_.\/-]+/g, ' ');
      for (const rule of COUNTRY_TEXT_RULES) {
        try {
          if (rule[0].test(countryText)) return rule[1];
        } catch (e) {}
      }
      return '';
    }

    function nodeCountryTextCandidates(node) {
      if (!node || typeof node !== 'object') return [];
      const keys = [
        'country_code',
        'countryCode',
        'country',
        'geo',
        'region',
        'subscription_node_name',
        'source_name',
        'original_name',
        'display_name',
        'remarks',
        'name',
        'tag',
        'host',
      ];
      const out = [];
      const seen = new Set();
      keys.forEach((key) => {
        const value = String(node[key] || '').trim();
        if (!value || seen.has(value)) return;
        seen.add(value);
        out.push(value);
      });
      return out;
    }

    function hasGenericRegionIcon(text) {
      const value = String(text || '');
      if (!value.trim()) return false;
      if (/[\u{1F3F3}\u{1F3F4}\u{1F30D}-\u{1F30F}]/u.test(value)) return true;
      return /\bFREE\s+WhatsApp\b/i.test(value);
    }

    function nodeCountryFlagInfo(node) {
      const candidates = nodeCountryTextCandidates(node);
      for (const value of candidates) {
        const code = countryCodeFromText(value);
        if (code) {
          return {
            code,
            label: countryFlag(code).label,
            globe: !COUNTRY_NAMES[code],
          };
        }
      }
      if (candidates.some(hasGenericRegionIcon)) {
        return { code: '', label: 'Global', globe: true };
      }
      return null;
    }

    function stripLeadingFlagTokens(value) {
      return String(value || '')
        .replace(/^(?:(?:[\u{1F1E6}-\u{1F1FF}]{2})|\u{1F3F4}[\u{E0020}-\u{E007E}]+\u{E007F}|[\u{1F3F3}\u{1F3F4}\u{1F30D}-\u{1F30F}]|\uFE0F|\u200D|\s)+/gu, '')
        .trim();
    }

    function stripLeadingCountryCode(value, code) {
      const normalized = normalizeCountryCode(code);
      if (!normalized) return String(value || '').trim();
      const aliases = Object.keys(COUNTRY_CODE_ALIASES)
        .filter((alias) => COUNTRY_CODE_ALIASES[alias] === normalized)
        .concat(normalized);
      const pattern = aliases
        .map((alias) => alias.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
        .join('|');
      try {
        return String(value || '')
          .replace(new RegExp(`^(?:${pattern})(?=$|[\\s._:-])(?:[\\s._:-]+)?`, 'i'), '')
          .trim();
      } catch (e) {
        return String(value || '').trim();
      }
    }

    function nodeDisplayNameWithCountry(node, fallback) {
      const raw = String((node && (node.name || node.tag)) || fallback || 'node').trim() || String(fallback || 'node');
      // The card already renders a dedicated rectangular flag badge. Remove
      // only a leading flag emoji from the provider name so the country is not
      // shown twice; keep textual codes and the rest of the name untouched.
      const info = nodeCountryFlagInfo(node);
      return info ? (stripLeadingFlagTokens(raw) || info.label || raw) : raw;
    }

    function countryFlagBadgeHtml(info) {
      if (!info) return '';
      const label = escapeHtml(info.label || info.code || 'Region');
      const code = normalizeCountryCode(info.code);
      const countryAttr = code ? ` data-country="${escapeHtml(code)}"` : '';
      const kindClass = code ? '' : ' is-globe';
      const svg = info.code ? countryFlag(info.code).svg : '';
      return `<span class="xk-sub-node-country${kindClass}"${countryAttr} role="img" aria-label="${label}" title="${label}" data-tooltip="${label}">${svg}</span>`;
    }

    function isValidPort(p) {
      const n = Number(p);
      return Number.isFinite(n) && n > 0 && n <= 65535;
    }

    function looksLikeUuid(s) {
      const v = String(s || '').trim();
      if (!v) return false;
      const re1 = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
      const re2 = /^[0-9a-fA-F]{32}$/;
      return re1.test(v) || re2.test(v);
    }

    function maskSecret(s) {
      const v = String(s || '');
      if (!v) return '';
      if (v.length <= 6) return '***';
      return v.slice(0, 3) + '***' + v.slice(-3);
    }

    // ---------- Client-side parse/validation + preview ----------

    function parseSS(url) {
      const out = {
        ok: false,
        scheme: 'ss',
        fields: {},
        errors: [],
        warnings: [],
        type: 'tcp',
        security: 'none'
      };

      let s = String(url || '').trim();
      if (!s.toLowerCase().startsWith('ss://')) {
        out.errors.push('Ожидается ссылка ss://');
        return out;
      }

      // Split fragment/tag
      let tag = '';
      const hashIdx = s.indexOf('#');
      if (hashIdx >= 0) {
        tag = s.slice(hashIdx + 1);
        s = s.slice(0, hashIdx);
        try { tag = decodeURIComponent(tag); } catch (e) {}
      }

      // Split query
      let query = '';
      const qIdx = s.indexOf('?');
      if (qIdx >= 0) {
        query = s.slice(qIdx + 1);
        s = s.slice(0, qIdx);
      }

      const plugin = (() => {
        if (!query) return '';
        try {
          const qs = new URLSearchParams(query);
          return qs.get('plugin') || '';
        } catch (e) {
          return '';
        }
      })();

      let rest = s.slice(5); // after ss://
      if (!rest) {
        out.errors.push('Пустая ссылка ss://');
        return out;
      }

      // Try to obtain "userinfo@host:port"
      let userinfo = '';
      let hostport = '';

      if (rest.includes('@')) {
        const parts = rest.split('@');
        userinfo = parts[0] || '';
        hostport = parts.slice(1).join('@');
      } else {
        const decoded = safeB64Decode(rest);
        if (decoded && decoded.includes('@')) {
          const parts = decoded.split('@');
          userinfo = parts[0] || '';
          hostport = parts.slice(1).join('@');
        } else if (decoded && decoded.includes(':') && decoded.match(/:\d+$/)) {
          // Sometimes the whole payload decodes to method:pass@host:port or method:pass:host:port (rare)
          // Keep as-is and fall-through
          rest = decoded;
        }
      }

      // If still no hostport, maybe the decoded payload already contains both parts
      if (!hostport && rest.includes('@')) {
        const parts = rest.split('@');
        userinfo = parts[0] || '';
        hostport = parts.slice(1).join('@');
      }

      // Decode userinfo if needed
      let creds = String(userinfo || '');
      if (creds && !creds.includes(':')) {
        const dec = safeB64Decode(creds);
        if (dec && dec.includes(':')) creds = dec;
      }

      // If creds still contain host:port inside (full base64 form)
      if (creds && creds.includes('@') && !hostport) {
        const parts = creds.split('@');
        creds = parts[0] || '';
        hostport = parts.slice(1).join('@');
      }

      let method = '';
      let password = '';
      if (creds && creds.includes(':')) {
        const idx = creds.indexOf(':');
        method = creds.slice(0, idx);
        password = creds.slice(idx + 1);
      }

      // Parse host:port (IPv6-friendly)
      let host = '';
      let port = '';
      const hp = String(hostport || '').trim();
      if (hp.startsWith('[')) {
        const m = hp.match(/^\[([^\]]+)\]:(\d+)$/);
        if (m) {
          host = m[1];
          port = m[2];
        }
      } else {
        const idx = hp.lastIndexOf(':');
        if (idx > 0) {
          host = hp.slice(0, idx);
          port = hp.slice(idx + 1);
        }
      }

      if (!method) out.errors.push('Не удалось распознать метод (cipher) для ss://');
      if (!password) out.errors.push('Не удалось распознать пароль для ss://');
      if (!host) out.errors.push('Не удалось распознать host для ss://');
      if (!port || !isValidPort(port)) out.errors.push('Не удалось распознать корректный порт для ss://');

      out.fields['Protocol'] = 'ss';
      if (tag) out.fields['Tag'] = tag;
      if (host) out.fields['Server'] = host;
      if (port) out.fields['Port'] = port;
      if (method) out.fields['Cipher'] = method;
      if (plugin) out.fields['Plugin'] = plugin;

      out.ok = out.errors.length === 0;
      return out;
    }

    function parseHY2(url) {
      const out = {
        ok: false,
        scheme: 'hy2',
        fields: {},
        errors: [],
        warnings: [],
        type: 'hysteria',
        security: 'tls'
      };

      const s0 = String(url || '').trim();
      const scheme = detectScheme(s0);
      if (!(scheme === 'hy2' || scheme === 'hysteria2' || scheme === 'hysteria')) {
        out.errors.push('Ожидается ссылка hy2://');
        return out;
      }

      let u;
      try {
        u = new URL(s0);
      } catch (e) {
        out.errors.push('Некорректная ссылка HY2: не удалось распарсить URL');
        return out;
      }

      const host = (u.hostname || '').trim();
      const port = String(u.port || '').trim();
      const user = (u.username || '').trim();
      const pass = (u.password || '').trim();
      const auth = (user || pass) ? (user + (pass ? ':' + pass : '')) : '';

      if (!host) out.errors.push('Не указан host');
      if (port && !isValidPort(port)) out.errors.push('Некорректный port');
      if (!auth) out.errors.push('Не указан auth (username/password)');

      // basic params
      const qs = u.searchParams;
      const sni = (qs.get('sni') || '').trim();
      const insecure = (qs.get('insecure') || qs.get('allowInsecure') || '').trim();
      const obfs = (qs.get('obfs') || '').trim();
      const obfsPwd = (qs.get('obfs-password') || qs.get('obfs_password') || '').trim();
      const pin = (qs.get('pinSHA256') || '').trim();

      out.fields['Host'] = host;
      if (port) out.fields['Port'] = port;
      if (auth) out.fields['Auth'] = maskSecret(auth);
      if (sni) out.fields['SNI'] = sni;
      if (insecure) out.fields['Insecure'] = insecure;
      if (obfs) out.fields['Obfs'] = obfs;
      if (obfsPwd) out.fields['Obfs Password'] = maskSecret(obfsPwd);
      if (pin) out.fields['PinSHA256'] = pin;

      if (obfs && obfs.toLowerCase() !== 'salamander') {
        out.warnings.push('Obfs кроме salamander сейчас может не поддерживаться ядром Xray');
      }

      // pinSHA256 поддерживается: будет добавлен в Xray-конфиг как
      // tlsSettings.pinnedPeerCertificateChainSha256

      out.ok = out.errors.length === 0;
      return out;
    }

    function parseVMess(url) {
      const out = {
        ok: false,
        scheme: 'vmess',
        fields: {},
        errors: [],
        warnings: [],
        type: 'tcp',
        security: 'none'
      };

      const s = String(url || '').trim();
      if (!s.toLowerCase().startsWith('vmess://')) {
        out.errors.push('Ожидается ссылка vmess://');
        return out;
      }

      const payload = s.slice(8);
      if (!payload) {
        out.errors.push('Пустая ссылка vmess://');
        return out;
      }

      const decoded = safeB64Decode(payload);
      if (!decoded) {
        out.errors.push('Не удалось декодировать base64 для vmess://');
        return out;
      }

      let data = null;
      try {
        data = JSON.parse(decoded);
      } catch (e) {
        out.errors.push('vmess:// не похож на JSON (base64)');
        return out;
      }

      const host = (data.add || '').toString();
      const port = (data.port || '').toString();
      const uuid = (data.id || '').toString();
      const ps = (data.ps || '').toString();
      const net = (data.net || 'tcp').toString().toLowerCase();
      const tls = (data.tls || '').toString().toLowerCase();
      const sni = (data.sni || data.host || '').toString();

      out.type = net || 'tcp';
      out.security = (tls === 'tls') ? 'tls' : 'none';

      if (!host) out.errors.push('vmess://: отсутствует add (host)');
      if (!port || !isValidPort(port)) out.errors.push('vmess://: некорректный port');
      if (!uuid) out.errors.push('vmess://: отсутствует id (UUID)');
      if (uuid && !looksLikeUuid(uuid)) out.warnings.push('vmess://: id не похож на UUID');

      out.fields['Protocol'] = 'vmess';
      if (ps) out.fields['Tag'] = ps;
      if (host) out.fields['Server'] = host;
      if (port) out.fields['Port'] = port;
      if (uuid) out.fields['UUID'] = uuid;
      out.fields['Transport'] = out.type;
      out.fields['Security'] = out.security;
      if (sni) out.fields['SNI/Host'] = sni;
      if (data.path) out.fields['Path'] = data.path;
      if (data.host && net === 'ws') out.fields['WS Host'] = data.host;
      if (data.scy) out.fields['Cipher'] = data.scy;
      if (data.alpn) out.fields['ALPN'] = data.alpn;
      if (data.fp) out.fields['FP'] = data.fp;

      out.ok = out.errors.length === 0;
      return out;
    }

    function parseVlessOrTrojan(url, scheme) {
      const out = {
        ok: false,
        scheme,
        fields: {},
        errors: [],
        warnings: [],
        type: 'tcp',
        security: 'auto'
      };

      let u;
      try {
        u = new URL(url);
      } catch (e) {
        out.errors.push('Ссылка не похожа на корректный URL');
        return out;
      }

      const user = (u.username || '').toString();
      const host = (u.hostname || '').toString();
      const port = (u.port || '').toString();
      const tag = (u.hash || '').replace(/^#/, '');

      const type = (u.searchParams.get('type') || u.searchParams.get('net') || 'tcp').toLowerCase();
      const secRaw = (u.searchParams.get('security') || '').toLowerCase();
      // For UI we treat VLESS as reality by default, Trojan as TLS by default
      const security = secRaw || (scheme === 'trojan' ? 'tls' : 'reality');

      const sni = (u.searchParams.get('sni') || u.searchParams.get('serverName') || '').toString();
      const fp = (u.searchParams.get('fp') || '').toString();
      const alpn = (u.searchParams.get('alpn') || '').toString();
      const flow = (u.searchParams.get('flow') || '').toString();
      const pbk = (u.searchParams.get('pbk') || u.searchParams.get('publicKey') || '').toString();
      const sid = (u.searchParams.get('sid') || u.searchParams.get('shortId') || '').toString();

      const path = (u.searchParams.get('path') || '').toString();
      const wsHost = (u.searchParams.get('host') || '').toString();
      const serviceName = (u.searchParams.get('serviceName') || '').toString();
      const authority = (u.searchParams.get('authority') || '').toString();
      const mode = (u.searchParams.get('mode') || '').toString();

      out.type = type || 'tcp';
      out.security = security || 'auto';

      if (!host) out.errors.push('Отсутствует host');
      if (!port || !isValidPort(port)) out.errors.push('Некорректный порт');

      if (!user) out.errors.push(scheme === 'vless' ? 'Отсутствует UUID' : 'Отсутствует пароль');

      if (scheme === 'vless' && user && !looksLikeUuid(user)) {
        out.warnings.push('UUID не похож на UUID (проверь ссылку)');
      }

      if (out.security === 'reality') {
        if (!pbk) out.errors.push('Reality: отсутствует pbk (publicKey)');
        if (!sid) out.warnings.push('Reality: желательно указать sid (shortId)');
        if (!sni) out.warnings.push('Reality: желательно указать sni/serverName');
      }

      if (out.type === 'ws' || out.type === 'httpupgrade') {
        if (!path) out.warnings.push('Для WS/HTTP Upgrade обычно нужен параметр path');
      }

      if (out.type === 'grpc') {
        if (!serviceName) out.warnings.push('Для gRPC обычно нужен serviceName');
      }

      out.fields['Protocol'] = scheme;
      if (tag) out.fields['Tag'] = (() => { try { return decodeURIComponent(tag); } catch (e) { return tag; } })();
      if (host) out.fields['Server'] = host;
      if (port) out.fields['Port'] = port;
      if (scheme === 'vless' && user) out.fields['UUID'] = user;
      if (scheme === 'trojan' && user) out.fields['Password'] = maskSecret(user);
      out.fields['Transport'] = out.type;
      out.fields['Security'] = out.security;
      if (sni) out.fields['SNI'] = sni;
      if (flow) out.fields['Flow'] = flow;
      if (alpn) out.fields['ALPN'] = alpn;
      if (fp) out.fields['FP'] = fp;
      if (pbk) out.fields['PBK'] = pbk;
      if (sid) out.fields['SID'] = sid;
      if (path) out.fields['Path'] = path;
      if (wsHost) out.fields[(out.type === 'ws' ? 'WS Host' : 'Host')] = wsHost;
      if (serviceName) out.fields['ServiceName'] = serviceName;
      if (authority) out.fields['Authority'] = authority;
      if (mode) out.fields['Mode'] = mode;

      out.ok = out.errors.length === 0;
      return out;
    }

    function parseProxyUrl(url) {
      const s = String(url || '').trim();
      const scheme = detectScheme(s);
      if (!s) {
        return { ok: false, scheme: '', fields: {}, errors: [], warnings: [] };
      }
      if (scheme === 'vless') return parseVlessOrTrojan(s, 'vless');
      if (scheme === 'trojan') return parseVlessOrTrojan(s, 'trojan');
      if (scheme === 'vmess') return parseVMess(s);
      if (scheme === 'ss') return parseSS(s);
      if (scheme === 'hy2' || scheme === 'hysteria2' || scheme === 'hysteria') return parseHY2(s);
      return {
        ok: false,
        scheme: scheme || '',
        fields: {},
        errors: ['Поддерживаются только vless://, trojan://, vmess://, ss:// или hy2://'],
        warnings: []
      };
    }

    function renderParsePreview(parsed) {
      const box = $('outbounds-parse-box');
      const kv = $('outbounds-parse-kv');
      const err = $('outbounds-parse-error');
      const warn = $('outbounds-parse-warn');

      const badgeProto = $('outbounds-badge-proto');
      const badgeType = $('outbounds-badge-type');
      const badgeSec = $('outbounds-badge-sec');
      const badgeOk = $('outbounds-badge-state');
      const badgeBad = $('outbounds-badge-state-bad');

      if (!box || !kv || !err || !warn || !badgeProto || !badgeType || !badgeSec || !badgeOk || !badgeBad) return;

      const hasAny = parsed && (parsed.scheme || (parsed.fields && Object.keys(parsed.fields).length) || (parsed.errors && parsed.errors.length) || (parsed.warnings && parsed.warnings.length));
      box.style.display = hasAny ? 'block' : 'none';

      badgeProto.textContent = parsed.scheme ? parsed.scheme.toUpperCase() : '—';
      badgeType.textContent = parsed.type ? String(parsed.type).toUpperCase() : '—';
      badgeSec.textContent = parsed.security ? String(parsed.security).toUpperCase() : '—';

      badgeOk.style.display = parsed.ok ? 'inline-flex' : 'none';
      badgeBad.style.display = parsed.ok ? 'none' : 'inline-flex';

      // errors / warnings
      if (parsed.errors && parsed.errors.length) {
        err.style.display = 'block';
        err.innerHTML = '❌ ' + parsed.errors.map(escapeHtml).join('<br>');
      } else {
        err.style.display = 'none';
        err.textContent = '';
      }

      if (parsed.warnings && parsed.warnings.length) {
        warn.style.display = 'block';
        warn.innerHTML = '⚠️ ' + parsed.warnings.map(escapeHtml).join('<br>');
      } else {
        warn.style.display = 'none';
        warn.textContent = '';
      }

      // KV preview
      const rows = [];
      const fields = parsed.fields || {};
      for (const k of Object.keys(fields)) {
        const v = fields[k];
        if (v === undefined || v === null || String(v).trim() === '') continue;
        rows.push(
          `<div class="outbounds-kv-row"><div class="k">${escapeHtml(k)}</div><div class="v">${escapeHtml(v)}</div></div>`
        );
      }
      kv.innerHTML = rows.join('');
    }

    function validateAndUpdateUI() {
      const input = $('outbounds-url');
      const saveBtn = $('outbounds-save-btn');
      if (!input) return;

      const url = String(input.value || '').trim();
      if (!url) {
        if (saveBtn) saveBtn.disabled = false;
        input.classList.remove('xk-invalid');
        renderParsePreview({ ok: false, scheme: '', fields: {}, errors: [], warnings: [] });
        try { syncDirtyState(); } catch (e) {}
        return;
      }

      const parsed = parseProxyUrl(url);

      renderParsePreview(parsed);

      if (parsed.ok) {
        input.classList.remove('xk-invalid');
        if (saveBtn) saveBtn.disabled = false;
      } else {
        input.classList.add('xk-invalid');
        if (saveBtn) saveBtn.disabled = true;
      }
      try { syncDirtyState(); } catch (e) {}
    }

    function setSelectValue(el, value) {
      if (!el) return;
      const opts = Array.from(el.options || []);
      const exists = opts.some(o => String(o.value) === String(value));
      if (exists) el.value = value;
    }

    function setHintsEnabled(scheme) {
      const typeSel = $('outbounds-type');
      const secSel = $('outbounds-security');
      // Для vmess/ss мы не переписываем URL, но подсказки оставляем как readonly.
      const readonly = (scheme === 'vmess' || scheme === 'ss' || scheme === 'hy2' || scheme === 'hysteria2' || scheme === 'hysteria' || scheme === '');
      if (typeSel) typeSel.disabled = readonly;
      if (secSel) secSel.disabled = readonly;
    }

    function updateHintsFromUrl(url) {
      const input = $('outbounds-url');
      const tagInput = $('outbounds-tag');
      const protoSel = $('outbounds-proto');
      const typeSel = $('outbounds-type');
      const secSel = $('outbounds-security');
      if (!input || !protoSel || !typeSel || !secSel) return;

      const s = String(url || '').trim();
      if (!s) {
        setSelectValue(protoSel, 'auto');
        setSelectValue(typeSel, 'auto');
        setSelectValue(secSel, 'auto');
        setHintsEnabled('');
        return;
      }

      const scheme = detectScheme(s);
      setHintsEnabled(scheme);

      if (protoSel && protoSel.value === 'auto') {
        if (['vless', 'trojan', 'vmess', 'ss', 'hy2', 'hysteria2', 'hysteria'].includes(scheme)) {
          // для удобства приводим hysteria2/hysteria к hy2
          const v = (scheme === 'hysteria2' || scheme === 'hysteria') ? 'hy2' : scheme;
          setSelectValue(protoSel, v);
        }
      }

      if (scheme === 'vless' || scheme === 'trojan') {
        try {
          const u = new URL(s);
          const type = (u.searchParams.get('type') || u.searchParams.get('net') || 'tcp').toLowerCase();
          const security = (u.searchParams.get('security') || (scheme === 'vless' ? 'reality' : 'tls')).toLowerCase();
          if (typeSel.value === 'auto') setSelectValue(typeSel, type);
          if (secSel.value === 'auto') setSelectValue(secSel, security);
          return;
        } catch (e) {}
      }

      if (scheme === 'vmess') {
        try {
          const raw = safeB64Decode(s.slice(8));
          const data = JSON.parse(raw || '{}');
          const type = (data.net || 'tcp').toLowerCase();
          const security = (data.tls === 'tls') ? 'tls' : ((data.security || 'none') + '').toLowerCase();
          if (typeSel.value === 'auto') setSelectValue(typeSel, type);
          if (secSel.value === 'auto') setSelectValue(secSel, security);
        } catch (e) {}
      }
    }

    function applyHintsToUrl() {
      const input = $('outbounds-url');
      const typeSel = $('outbounds-type');
      const secSel = $('outbounds-security');
      if (!input || !typeSel || !secSel) return;

      const url = String(input.value || '').trim();
      const scheme = detectScheme(url);
      if (!url || !(scheme === 'vless' || scheme === 'trojan')) return;

      try {
        const u = new URL(url);
        const typeVal = String(typeSel.value || 'auto').toLowerCase();
        const secVal = String(secSel.value || 'auto').toLowerCase();

        if (typeVal !== 'auto') {
          if (typeVal === 'tcp') u.searchParams.delete('type');
          else u.searchParams.set('type', typeVal);
        }

        if (secVal !== 'auto') {
          if (secVal === 'none') u.searchParams.delete('security');
          else u.searchParams.set('security', secVal);
        }

        const t = (u.searchParams.get('type') || 'tcp').toLowerCase();
        if (t === 'ws' && !u.searchParams.get('path')) u.searchParams.set('path', '/');
        if (t === 'httpupgrade' && !u.searchParams.get('path')) u.searchParams.set('path', '/');

        input.value = u.toString();
      } catch (e) {}
    }

    // ---------- Normalization helpers (make the pasted link neat + add safe defaults) ----------

    function reorderSearchParams(u, preferredKeys) {
      try {
        const cur = u.searchParams;
        const all = [];
        for (const [k, v] of cur.entries()) all.push([k, v]);

        const taken = new Set();
        const next = new URLSearchParams();

        // 1) preferred keys in order
        for (const k of (preferredKeys || [])) {
          for (const [kk, vv] of all) {
            if (kk === k && !taken.has(kk + '\u0000' + vv)) {
              next.append(kk, vv);
              taken.add(kk + '\u0000' + vv);
            }
          }
        }

        // 2) remaining keys alphabetically
        const rest = all.filter(([kk, vv]) => !taken.has(kk + '\u0000' + vv));
        rest.sort((a, b) => (a[0] === b[0] ? (a[1] > b[1] ? 1 : -1) : (a[0] > b[0] ? 1 : -1)));
        for (const [kk, vv] of rest) next.append(kk, vv);

        u.search = next.toString();
      } catch (e) {}
    }

    function normalizePath(p) {
      let v = String(p || '').trim();
      if (!v) return '/';
      if (!v.startsWith('/')) v = '/' + v;
      return v;
    }

    function normalizeVlessTrojan(url, scheme, typeHint, secHint) {
      let u;
      try {
        u = new URL(String(url || '').trim());
      } catch (e) {
        return '';
      }

      // Port default
      if (!u.port) u.port = '443';

      // Type/security
      const typeRaw = (u.searchParams.get('type') || u.searchParams.get('net') || typeHint || 'tcp').toLowerCase();
      const secRaw = (u.searchParams.get('security') || secHint || (scheme === 'trojan' ? 'tls' : 'reality')).toLowerCase();
      const type = (!typeRaw || typeRaw === 'auto') ? 'tcp' : typeRaw;
      const security = (!secRaw || secRaw === 'auto') ? (scheme === 'trojan' ? 'tls' : 'reality') : secRaw;

      // Prefer canonical keys
      if (!u.searchParams.get('pbk') && u.searchParams.get('publicKey')) u.searchParams.set('pbk', u.searchParams.get('publicKey') || '');
      if (!u.searchParams.get('sid') && u.searchParams.get('shortId')) u.searchParams.set('sid', u.searchParams.get('shortId') || '');
      if (!u.searchParams.get('sni') && u.searchParams.get('serverName')) u.searchParams.set('sni', u.searchParams.get('serverName') || '');

      u.searchParams.delete('publicKey');
      u.searchParams.delete('shortId');
      u.searchParams.delete('serverName');
      u.searchParams.delete('net');

      // Write type/security
      if (type === 'tcp') u.searchParams.delete('type');
      else u.searchParams.set('type', type);

      if (security === 'none') u.searchParams.delete('security');
      else u.searchParams.set('security', security);

      // Safe defaults for paths
      if (type === 'ws' || type === 'httpupgrade') {
        u.searchParams.set('path', normalizePath(u.searchParams.get('path')));
      }

      // Remove empty params
      for (const k of Array.from(u.searchParams.keys())) {
        const v = u.searchParams.get(k);
        if (v === null || v === undefined || String(v).trim() === '') u.searchParams.delete(k);
      }

      // Normalize fragment encoding
      if (u.hash) {
        let tag = u.hash.replace(/^#/, '');
        try { tag = decodeURIComponent(tag); } catch (e) {}
        u.hash = tag ? '#' + encodeURIComponent(tag) : '';
      }

      reorderSearchParams(u, [
        'type', 'security',
        'encryption', 'flow',
        'sni', 'fp', 'alpn',
        'pbk', 'sid', 'spx', 'pqv',
        'path', 'host',
        'serviceName', 'authority', 'mode',
        'allowInsecure', 'insecure'
      ]);

      return u.toString();
    }

    function normalizeVMess(url, typeHint, secHint) {
      const s = String(url || '').trim();
      if (!s.toLowerCase().startsWith('vmess://')) return '';
      const payload = s.slice(8);
      const decoded = safeB64Decode(payload);
      if (!decoded) return '';

      let data;
      try { data = JSON.parse(decoded); } catch (e) { return ''; }

      // Defaults
      if (!data.v) data.v = '2';
      if (data.aid === undefined || data.aid === null || data.aid === '') data.aid = '0';

      const net = String(data.net || typeHint || 'tcp').toLowerCase();
      data.net = net || 'tcp';

      // Security normalization: prefer tls key
      const sec = String((data.tls || data.security || secHint || '')).toLowerCase();
      if (sec === 'tls') {
        data.tls = 'tls';
        data.sni = data.sni || data.host || '';
      } else {
        // Keep tls empty if not used
        if (data.tls) data.tls = '';
      }

      // Port default (keep as string for compatibility)
      if (!data.port) data.port = '443';

      // WS default path
      if (data.net === 'ws') {
        data.path = normalizePath(data.path || '/');
      }
      if (data.net === 'httpupgrade') {
        data.path = normalizePath(data.path || '/');
      }

      // Remove empty keys (but keep required ones)
      const keep = new Set(['v', 'ps', 'add', 'port', 'id', 'aid', 'net', 'type', 'host', 'path', 'tls', 'sni', 'alpn', 'fp', 'scy']);
      for (const k of Object.keys(data)) {
        if (!keep.has(k)) continue;
        const v = data[k];
        if (v === null || v === undefined || String(v).trim() === '') {
          // Do not delete required keys
          if (['v', 'add', 'port', 'id', 'net'].includes(k)) continue;
          delete data[k];
        }
      }

      const json = JSON.stringify(data);
      const b64 = safeB64Encode(json);
      if (!b64) return '';
      return 'vmess://' + b64;
    }

    function normalizeSS(url) {
      let u;
      try { u = new URL(String(url || '').trim()); } catch (e) { return ''; }
      if (u.protocol.toLowerCase() !== 'ss:') return '';

      // Extract method/password
      let method = '';
      let password = '';
      if (u.username && u.password) {
        method = u.username;
        password = u.password;
      } else if (u.username && !u.password) {
        const decoded = safeB64Decode(u.username);
        if (decoded && decoded.includes(':')) {
          const idx = decoded.indexOf(':');
          method = decoded.slice(0, idx);
          password = decoded.slice(idx + 1);
        }
      }

      const host = u.hostname;
      const port = u.port || '';
      if (!host || !port) return '';

      const creds = safeB64Encode(String(method || '') + ':' + String(password || ''));
      if (!creds) return '';

      // Preserve plugin if present
      const plugin = (() => {
        try {
          const v = u.searchParams.get('plugin') || '';
          return v ? 'plugin=' + encodeURIComponent(v) : '';
        } catch (e) {
          return '';
        }
      })();

      let tag = '';
      if (u.hash) {
        tag = u.hash.replace(/^#/, '');
        try { tag = decodeURIComponent(tag); } catch (e) {}
      }

      const out = 'ss://' + creds + '@' + host + ':' + port + (plugin ? '?' + plugin : '') + (tag ? '#' + encodeURIComponent(tag) : '');
      return out;
    }

    function normalizeCurrentUrl() {
      const statusEl = $('outbounds-status');
      const input = $('outbounds-url');
      const typeSel = $('outbounds-type');
      const secSel = $('outbounds-security');
      if (!input) return;
      if (isOutboundsSummaryFragmentMode()) {
        if (statusEl) setOutboundsStatus(statusEl, 'Фрагмент со списком прокси нельзя нормализовать как одну ссылку. Откройте JSON-редактор, «Пул прокси» или «Подписки».', 'warning');
        return;
      }

      const raw = String(input.value || '').trim();
      if (!raw) {
        if (statusEl) setOutboundsStatus(statusEl, 'Вставь ссылку, чтобы нормализовать.', 'warning');
        try { if (typeof showToast === 'function') showToast('Ссылка пустая.', true); } catch (e) {}
        return;
      }

      const scheme = detectScheme(raw);
      const typeHint = typeSel ? String(typeSel.value || 'auto').toLowerCase() : 'auto';
      const secHint = secSel ? String(secSel.value || 'auto').toLowerCase() : 'auto';

      let normalized = '';
      if (scheme === 'vless' || scheme === 'trojan') normalized = normalizeVlessTrojan(raw, scheme, typeHint, secHint);
      else if (scheme === 'vmess') normalized = normalizeVMess(raw, typeHint, secHint);
      else if (scheme === 'ss') normalized = normalizeSS(raw);
      else if (scheme === 'hy2' || scheme === 'hysteria2' || scheme === 'hysteria') normalized = raw;

      if (!normalized) {
        const msg = 'Не удалось нормализовать ссылку (проверь формат).';
        if (statusEl) setOutboundsStatus(statusEl, msg, 'error');
        try { if (typeof showToast === 'function') showToast(msg, true); } catch (e) {}
        return;
      }

      input.value = normalized;
      try { updateHintsFromUrl(normalized); } catch (e) {}
      try { validateAndUpdateUI(); } catch (e) {}
      const msg = 'Ссылка нормализована.';
      if (statusEl) setOutboundsStatus(statusEl, msg, 'success');
      try { if (typeof showToast === 'function') showToast(msg, false); } catch (e) {}
    }

    function wireHints() {
      const input = $('outbounds-url');
      const protoSel = $('outbounds-proto');
      const typeSel = $('outbounds-type');
      const secSel = $('outbounds-security');
      if (!input || !protoSel || !typeSel || !secSel) return;

      if (input.dataset && input.dataset.xkeenHintsWired === '1') return;

      input.addEventListener('input', () => {
        try { updateHintsFromUrl(input.value); } catch (e) {}
        try { validateAndUpdateUI(); } catch (e) {}
      });
      if (tagInput) {
        const tagMenu = document.querySelector('.outbounds-tag-menu');
        if (tagMenu) {
          tagMenu.addEventListener('toggle', () => {
            if (tagMenu.open) {
              setTimeout(() => {
                try {
                  tagInput.focus();
                  tagInput.select();
                } catch (e) {}
              }, 0);
            }
          });
        }
        tagInput.addEventListener('input', () => {
          try { syncDirtyState(); } catch (e) {}
        });
        tagInput.addEventListener('blur', () => {
          try { setOutboundTag(tagInput.value); } catch (e) {}
          try { syncDirtyState(); } catch (e) {}
        });
      }

      protoSel.addEventListener('change', () => {
        try {
          const cur = String(input.value || '').trim();
          const v = String(protoSel.value || 'auto');
          if (!cur && v !== 'auto') input.value = v + '://';
          updateHintsFromUrl(input.value);
          validateAndUpdateUI();
        } catch (e) {}
      });

      const onPick = () => {
        try { applyHintsToUrl(); } catch (e) {}
        try { validateAndUpdateUI(); } catch (e) {}
      };

      typeSel.addEventListener('change', onPick);
      secSel.addEventListener('change', onPick);

      if (input.dataset) input.dataset.xkeenHintsWired = '1';
    }


    // ---------- URL hint helpers (protocol/type/security) ----------

    function setCollapsedFromStorage() {
      const body = $('outbounds-body');
      const arrow = $('outbounds-arrow');
      if (!body || !arrow) return;

      let open = false;
      try {
        if (window.localStorage) {
          const stored = localStorage.getItem('xkeen_outbounds_open');
          if (stored === '1') open = true;
          else if (stored === '0') open = false;
        }
      } catch (e) {
        // ignore
      }

      applyCollapseState(open);
    }

    function applyCollapseState(open) {
      const header = $('outbounds-header');
      const body = $('outbounds-body');
      const arrow = $('outbounds-arrow');
      if (!body || !arrow) return;

      const expanded = !!open;
      body.style.display = expanded ? 'block' : 'none';
      arrow.textContent = expanded ? '▲' : '▼';
      try {
        if (header) {
          header.setAttribute('aria-expanded', expanded ? 'true' : 'false');
          if (header.dataset) header.dataset.xkCollapseOpen = expanded ? '1' : '0';
        }
      } catch (e) {}
    }

    // What an open or a closed card needs besides its looks. The card may have
    // been opened before this module arrived: the lazy-click guard toggles it
    // at once and asks for this by event when the module is ready.
    function syncCardState() {
      const body = $('outbounds-body');
      if (!body) return;
      if (body.style.display !== 'none') {
        scheduleOutboundsNodeListLayout();
        try { refreshOutboundsActive(true, { fragment: getActiveFragment() || '' }); } catch (e) {}
      } else {
        outboundsClearActivePoll();
      }
    }

    function wireCardStateSync() {
      const header = $('outbounds-header');
      if (!header || (header.dataset && header.dataset.xkeenCardSyncWired === '1')) return;
      header.addEventListener('xkeen:outbounds-card-sync', () => {
        try { syncCardState(); } catch (e) {}
      });
      if (header.dataset) header.dataset.xkeenCardSyncWired = '1';
    }

    function toggleCard() {
      const body = $('outbounds-body');
      const arrow = $('outbounds-arrow');
      if (!body || !arrow) return;

      const willOpen = body.style.display === 'none';
      applyCollapseState(willOpen);
      syncCardState();
      try {
        if (window.localStorage) {
          localStorage.setItem('xkeen_outbounds_open', willOpen ? '1' : '0');
        }
      } catch (e) {
        // ignore
      }
    }

    async function load() {
      const statusEl = $('outbounds-status');
      const input = $('outbounds-url');
      if (!input) return;
      const loadSeq = ++_outboundsLoadSeq;
      const requestFragment = String(getActiveFragment() || '').trim();

      publishLifecycleState({ loading: true, initialized: false }, 'outbounds-load-start');
      try {
        const file = requestFragment;
        const url = file ? ('/api/outbounds?file=' + encodeURIComponent(file)) : '/api/outbounds';
        const res = await fetch(url, { cache: 'no-store' });
        if (!isCurrentOutboundsFragmentRequest(requestFragment, loadSeq, 'load')) return;
        if (!res.ok) {
          if (statusEl) setOutboundsStatus(statusEl, 'Не удалось загрузить outbounds.', 'error');
          return;
        }
        const data = await res.json().catch(() => ({}));
        if (!isCurrentOutboundsFragmentRequest(requestFragment, loadSeq, 'load')) return;
        const fileName = baseName((data && data.file) || file || '');
        const summary = summarizeOutboundsConfig(data && data.config);
        const isSubscriptionFragment = isSubscriptionGeneratedText(data && data.text) || await isSubscriptionOutputFragment(fileName);
        if (!isCurrentOutboundsFragmentRequest(requestFragment, loadSeq, 'load')) return;

        if (isSubscriptionFragment) {
          _savedUrl = '';
          setSubscriptionFragmentMode(true, fileName, summary);
          try { await refreshOutboundsNodes(true, { fragment: requestFragment }); } catch (e) {}
          try { syncDirtyState(false); } catch (e) {}
          publishLifecycleState({
            savedValue: '',
            currentValue: '',
            initialized: true,
          }, 'outbounds-load-subscription-fragment');
          if (statusEl) {
            setOutboundsStatus(statusEl, `Подписочный фрагмент загружен: ${summary.proxies.length} прокси. Для правок используйте «Подписки» или JSON-редактор.`, 'success');
          }
          try {
            if (typeof updateLastActivity === 'function') {
              const fp = getXkeenFilePath('outbounds', '');
              updateLastActivity('loaded', 'outbounds', fp);
            }
          } catch (e) {}
          return;
        }

        if (shouldUsePoolFragmentSummary(data, summary)) {
          _savedUrl = '';
          setPoolFragmentMode(true, fileName, summary);
          try { await refreshOutboundsNodes(true, { fragment: requestFragment }); } catch (e) {}
          try { syncDirtyState(false); } catch (e) {}
          publishLifecycleState({
            savedValue: '',
            currentValue: '',
            initialized: true,
          }, 'outbounds-load-pool-fragment');
          if (statusEl) {
            setOutboundsStatus(statusEl, `Пул прокси загружен: ${summary.proxies.length} прокси. Для правок используйте «Пул прокси» или JSON-редактор.`, 'success');
          }
          try {
            if (typeof updateLastActivity === 'function') {
              const fp = getXkeenFilePath('outbounds', '');
              updateLastActivity('loaded', 'outbounds', fp);
            }
          } catch (e) {}
          return;
        }

        setSubscriptionFragmentMode(false, fileName, summary);
        if (data && data.url) {
          _savedUrl = String(data.url || '');
          _savedOutboundTag = cleanOutboundTag(data.outbound_tag || 'proxy');
          input.value = _savedUrl;
          setOutboundTag(_savedOutboundTag);
          updateHintsFromUrl(_savedUrl);
          validateAndUpdateUI();
          try { await refreshOutboundsNodes(true, { fragment: requestFragment }); } catch (e) {}
          publishLifecycleState({
            savedValue: String(_savedUrl || ''),
            currentValue: String(getCurrentUrl() || _savedUrl || ''),
            initialized: true,
          }, 'outbounds-load-success');
          if (statusEl) setOutboundsStatus(statusEl, 'Текущая ссылка загружена.', 'success');
          try {
            if (typeof updateLastActivity === 'function') {
              const fp = getXkeenFilePath('outbounds', '');
              updateLastActivity('loaded', 'outbounds', fp);
            }
          } catch (e) {}
        } else {
          _savedUrl = '';
          _savedOutboundTag = 'proxy';
          input.value = '';
          setOutboundTag('proxy');
          try { await refreshOutboundsNodes(false, { fragment: requestFragment }); } catch (e) {}
          if (statusEl) setOutboundsStatus(statusEl, 'Файл outbounds отсутствует или не содержит прокси-конфиг.', 'warning');
          updateHintsFromUrl('');
          validateAndUpdateUI();
          publishLifecycleState({
            savedValue: '',
            currentValue: String(getCurrentUrl() || ''),
            initialized: true,
          }, 'outbounds-load-empty');
          try {
            if (typeof updateLastActivity === 'function') {
              const fp = getXkeenFilePath('outbounds', '');
              updateLastActivity('loaded', 'outbounds', fp);
            }
          } catch (e) {}
        }
      } catch (e) {
        console.error(e);
        if (isCurrentOutboundsFragmentRequest(requestFragment, loadSeq, 'load') && statusEl) setOutboundsStatus(statusEl, 'Ошибка загрузки outbounds.', 'error');
      } finally {
        if (isCurrentOutboundsFragmentRequest(requestFragment, loadSeq, 'load')) {
          publishLifecycleState({ loading: false, initialized: true }, 'outbounds-load-finished');
        }
      }
    }

    async function save() {
      const statusEl = $('outbounds-status');
      const input = $('outbounds-url');
      if (!input) return;
      if (isOutboundsSummaryFragmentMode()) {
        if (statusEl) setOutboundsStatus(statusEl, 'Фрагмент со списком прокси не сохраняется через single-link форму. Используйте «Пул прокси», «Подписки» или JSON-редактор.', 'warning');
        return;
      }

      publishLifecycleState({ saving: true, initialized: true }, 'outbounds-save-start');
      let streamedRestart = false;
      try {
        const url = String(input.value || '').trim();
        const outboundTag = getCurrentOutboundTag();
        if (!url) {
          if (statusEl) setOutboundsStatus(statusEl, 'Введи ссылку прокси (vless / trojan / vmess / ss).', 'warning');
          return;
        }

        // Client-side validation guard
        try {
          const parsed = parseProxyUrl(url);
          renderParsePreview(parsed);
          if (!parsed.ok) {
            if (statusEl) setOutboundsStatus(statusEl, 'Ссылка содержит ошибки — исправь и попробуй снова.', 'error');
            input.classList.add('xk-invalid');
            return;
          }
        } catch (e) {}

        try {
          const file = getActiveFragment();
          const restart = shouldRestartAfterSave();
          const params = new URLSearchParams();
          if (file) params.set('file', file);
          if (restart) params.set('async', '1');
          const apiUrl = '/api/outbounds' + (params.toString() ? ('?' + params.toString()) : '');
          const res = await fetch(apiUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              url,
              outbound_tag: outboundTag,
              restart,
              sockopt_mark_255: isEntwareMarkEnabled(ENTWARE_MARK_IDS.single),
            }),
          });
          const data = await res.json().catch(() => ({}));

          if (res.ok && data && data.ok) {
            let msg = 'Outbounds сохранены.';
            if (statusEl) setOutboundsStatus(statusEl, msg, 'success');
            _savedUrl = url;
            _savedOutboundTag = outboundTag;
            try { await refreshFragmentsList({ notify: false }); } catch (e) {}
            try { syncDirtyState(false); } catch (e) {}
            publishLifecycleState({
              savedValue: String(_savedUrl || ''),
              currentValue: String(getCurrentUrl() || _savedUrl || ''),
            }, 'outbounds-save-success');
            try {
              if (typeof updateLastActivity === 'function') {
                const fp = getXkeenFilePath('outbounds', '');
                updateLastActivity('saved', 'outbounds', fp);
              }
            } catch (e) {}

            const jobId = (data && (data.restart_job_id || data.job_id || data.restartJobId))
              ? String(data.restart_job_id || data.job_id || data.restartJobId)
              : '';

            if (restart && jobId) {
              streamedRestart = true;
              if (statusEl) setOutboundsStatus(statusEl, 'Outbounds сохранены. Перезапуск xkeen...', 'loading');
              const result = await streamRestartJob(jobId, 'xkeen -restart (job)...\n');
              const ok = !!(result && result.ok);
              if (ok) {
                msg = 'Outbounds сохранены и xkeen перезапущен.';
                if (statusEl) setOutboundsStatus(statusEl, msg, 'success');
                try { toastXkeen(msg, 'success'); } catch (e) {}
              } else {
                const err = (result && (result.error || result.message)) ? String(result.error || result.message) : '';
                const exitCode = (result && typeof result.exit_code === 'number') ? result.exit_code : null;
                const detail = err
                  ? ('Ошибка: ' + err)
                  : (exitCode !== null ? ('Ошибка (exit_code=' + exitCode + ')') : '');
                const restartLog = getRestartLogApi();
                if (detail && restartLog && typeof restartLog.append === 'function') {
                  try { restartLog.append('\n' + detail + '\n'); } catch (e) {}
                }
                msg = 'Outbounds сохранены, но перезапуск xkeen завершился с ошибкой.';
                if (statusEl) setOutboundsStatus(statusEl, msg, 'warning');
                try { toastXkeen(msg, 'error'); } catch (e2) {}
              }
            } else {
              try { if (!data || !data.restarted) { if (typeof showToast === 'function') showToast(msg, false); } } catch (e) {}
            }
          } else {
            const msg = 'Save error: ' + ((data && data.error) || res.status);
            if (statusEl) setOutboundsStatus(statusEl, msg, 'error');
            try { if (typeof showToast === 'function') showToast(msg, true); } catch (e) {}
          }
        } catch (e) {
          console.error(e);
          const msg = 'Failed to save outbounds.';
          if (statusEl) setOutboundsStatus(statusEl, msg, 'error');
          try { if (typeof showToast === 'function') showToast(msg, true); } catch (e2) {}
        } finally {
          if (!streamedRestart) {
            try { refreshRestartLog(); } catch (e) {}
          }
        }
      } finally {
        publishLifecycleState({ saving: false, initialized: true }, 'outbounds-save-finished');
      }
    }

    async function backup() {
      const statusEl = $('outbounds-status');
      const backupsStatusEl = $('backups-status');

      function _baseName(p, fallback) {
        try {
          if (!p) return fallback;
          const parts = String(p).split(/\//);
          const b = parts[parts.length - 1];
          return b || fallback;
        } catch (e) {
          return fallback;
        }
      }

      const fileLabel = _baseName(getXkeenFilePath('outbounds', ''), '04_outbounds.json');

      try {
        const file = getActiveFragment();
        const url = file ? ('/api/backup-outbounds?file=' + encodeURIComponent(file)) : '/api/backup-outbounds';
        const res = await fetch(url, { method: 'POST' });
        const data = await res.json().catch(() => ({}));

        if (res.ok && data && data.ok) {
          const msg = 'Бэкап ' + fileLabel + ' создан: ' + (data.filename || '');
          if (statusEl) setOutboundsStatus(statusEl, msg, 'success');
          if (backupsStatusEl) backupsStatusEl.textContent = '';
          try { if (typeof showToast === 'function') showToast(msg, false); } catch (e) {}
          try {
            const backupsApi = await loadBackupsFeatureApi();
            if (backupsApi) {
              if (typeof backupsApi.refresh === 'function') await backupsApi.refresh();
              else if (typeof backupsApi.load === 'function') await backupsApi.load();
            }
          } catch (e) {}
        } else {
          const msg = 'Ошибка создания бэкапа ' + fileLabel + ': ' + ((data && data.error) || 'неизвестная ошибка');
          if (statusEl) setOutboundsStatus(statusEl, msg, 'error');
          try { if (typeof showToast === 'function') showToast(msg, true); } catch (e) {}
        }
      } catch (e) {
        console.error(e);
        const msg = 'Ошибка создания бэкапа ' + fileLabel + '.';
        if (statusEl) setOutboundsStatus(statusEl, msg, 'error');
        try { if (typeof showToast === 'function') showToast(msg, true); } catch (e2) {}
      }
    }


    // ---------- Mini generator modal (build proxy link from hints) ----------

    function safeDecodeURIComponent(s) {
      try { return decodeURIComponent(String(s || '')); } catch (e) { return String(s || ''); }
    }

    function setElValue(id, value) {
      const el = $(id);
      if (!el) return;
      try { el.value = (value === undefined || value === null) ? '' : String(value); } catch (e) {}
    }

    function setSelectIfExists(id, value) {
      const el = $(id);
      if (!el) return;
      const raw = (value === undefined || value === null) ? '' : String(value).trim();
      const v = raw.toLowerCase();
      try {
        // Only set if option exists. Empty value is allowed when select has an explicit blank option.
        const ok = Array.from(el.options || []).some(o => String(o.value || '').trim().toLowerCase() === v);
        if (ok) el.value = raw;
      } catch (e) {}
    }

    function parseSSRaw(url) {
      // Returns sensitive fields too (method/password) for generator prefill.
      const out = { ok: false, host: '', port: '', method: '', password: '', plugin: '', tag: '' };
      let s = String(url || '').trim();
      if (!s.toLowerCase().startsWith('ss://')) return out;

      // Tag
      const hashIdx = s.indexOf('#');
      if (hashIdx >= 0) {
        out.tag = safeDecodeURIComponent(s.slice(hashIdx + 1));
        s = s.slice(0, hashIdx);
      }

      // Query/plugin
      const qIdx = s.indexOf('?');
      if (qIdx >= 0) {
        const query = s.slice(qIdx + 1);
        s = s.slice(0, qIdx);
        try {
          const qs = new URLSearchParams(query);
          out.plugin = qs.get('plugin') || '';
        } catch (e) {}
      }

      let rest = s.slice(5); // after ss://
      if (!rest) return out;

      // userinfo@host:port
      let userinfo = '';
      let hostport = '';

      if (rest.includes('@')) {
        const parts = rest.split('@');
        userinfo = parts[0] || '';
        hostport = parts.slice(1).join('@');
      } else {
        const decoded = safeB64Decode(rest);
        if (decoded && decoded.includes('@')) {
          const parts = decoded.split('@');
          userinfo = parts[0] || '';
          hostport = parts.slice(1).join('@');
        } else {
          // Some variants encode only creds in base64 without @ in outer form
          hostport = rest;
        }
      }

      // Decode userinfo to method:pass
      let creds = String(userinfo || '').trim();
      if (creds && !creds.includes(':')) {
        const dec = safeB64Decode(creds);
        if (dec && dec.includes(':')) creds = dec;
      }
      if (creds.includes(':')) {
        const idx = creds.indexOf(':');
        out.method = creds.slice(0, idx);
        out.password = creds.slice(idx + 1);
      }

      // Host/port
      const hp = String(hostport || '').trim();
      if (hp.startsWith('[')) {
        const m = hp.match(/^\[([^\]]+)\]:(\d+)$/);
        if (m) {
          out.host = m[1];
          out.port = m[2];
        }
      } else {
        const idx = hp.lastIndexOf(':');
        if (idx > 0) {
          out.host = hp.slice(0, idx);
          out.port = hp.slice(idx + 1);
        }
      }

      out.ok = !!(out.host && out.port && out.method && out.password && isValidPort(out.port));
      return out;
    }

    function prefillGeneratorFromUrl(url) {
      const s = String(url || '').trim();
      if (!s) return false;
      const schemeRaw = detectScheme(s);
      if (!['vless', 'trojan', 'vmess', 'ss', 'hy2', 'hysteria2', 'hysteria'].includes(schemeRaw)) return false;
      // normalize hysteria/hysteria2 to hy2
      const scheme = (schemeRaw === 'hysteria2' || schemeRaw === 'hysteria') ? 'hy2' : schemeRaw;

      // Reset basic fields (do not clear preview/status here)
      setElValue('outbounds-gen-host', '');
      setElValue('outbounds-gen-port', '443');
      setElValue('outbounds-gen-tag', '');

      // Reset creds
      setElValue('outbounds-gen-uuid', '');
      setElValue('outbounds-gen-pass', '');
      setElValue('outbounds-gen-vmess-uuid', '');
      // HY2
      setElValue('outbounds-gen-hy2-auth', '');
      // SS
      setElValue('outbounds-gen-ss-pass', '');
      setElValue('outbounds-gen-ss-plugin', '');

      // Reset advanced
      ['outbounds-gen-sni','outbounds-gen-fp','outbounds-gen-alpn','outbounds-gen-path','outbounds-gen-hosthdr',
       'outbounds-gen-service','outbounds-gen-authority','outbounds-gen-pbk','outbounds-gen-sid','outbounds-gen-spx',
       'outbounds-gen-hy2-obfspwd','outbounds-gen-hy2-pinsha256'].forEach((id) => setElValue(id, ''));
      setElValue('outbounds-gen-spx', '/');
      setSelectIfExists('outbounds-gen-flow', '');
      setSelectIfExists('outbounds-gen-grpc-mode', '');
      setSelectIfExists('outbounds-gen-allowinsecure', '0');
      setSelectIfExists('outbounds-gen-hy2-insecure', '0');
      setSelectIfExists('outbounds-gen-hy2-obfs', '');

      // defaults
      setSelectIfExists('outbounds-gen-proto', scheme);

      // Close advanced by default, open it only when we found advanced params
      try {
        const adv = $('outbounds-gen-advanced');
        if (adv) adv.open = false;
      } catch (e) {}

      let filledAnyAdvanced = false;

      if (scheme === 'vless' || scheme === 'trojan') {
        let u;
        try { u = new URL(s); } catch (e) { return false; }

        const host = (u.hostname || '').toString();
        const port = (u.port || '').toString() || '443';
        const user = (u.username || '').toString();
        const tag = safeDecodeURIComponent((u.hash || '').replace(/^#/, ''));

        const type = (u.searchParams.get('type') || u.searchParams.get('net') || 'tcp').toLowerCase();
        const secRaw = (u.searchParams.get('security') || '').toLowerCase();
        const security = secRaw || (scheme === 'trojan' ? 'tls' : 'reality');

        setElValue('outbounds-gen-host', host);
        setElValue('outbounds-gen-port', port);
        setElValue('outbounds-gen-tag', tag);
        setSelectIfExists('outbounds-gen-type', type);
        setSelectIfExists('outbounds-gen-security', security);

        if (scheme === 'vless') setElValue('outbounds-gen-uuid', user);
        else setElValue('outbounds-gen-pass', user);

        const sni = (u.searchParams.get('sni') || u.searchParams.get('serverName') || '').toString();
        const fp = (u.searchParams.get('fp') || '').toString();
        const alpn = (u.searchParams.get('alpn') || '').toString();
        const flow = (u.searchParams.get('flow') || '').toString();
        const allowInsecure = (u.searchParams.get('allowInsecure') || '').toString();

        const pbk = (u.searchParams.get('pbk') || u.searchParams.get('publicKey') || '').toString();
        const sid = (u.searchParams.get('sid') || u.searchParams.get('shortId') || '').toString();
        const spx = (u.searchParams.get('spx') || '').toString();

        const path = (u.searchParams.get('path') || '').toString();
        const hostHdr = (u.searchParams.get('host') || '').toString();
        const serviceName = (u.searchParams.get('serviceName') || '').toString();
        const authority = (u.searchParams.get('authority') || '').toString();
        const mode = (u.searchParams.get('mode') || '').toString();

        if (sni) { setElValue('outbounds-gen-sni', sni); filledAnyAdvanced = true; }
        if (fp) { setElValue('outbounds-gen-fp', fp); filledAnyAdvanced = true; }
        if (alpn) { setElValue('outbounds-gen-alpn', alpn); filledAnyAdvanced = true; }
        if (flow && scheme === 'vless') { setSelectIfExists('outbounds-gen-flow', flow); filledAnyAdvanced = true; }
        if (allowInsecure === '1' || allowInsecure.toLowerCase() === 'true') { setSelectIfExists('outbounds-gen-allowinsecure', '1'); filledAnyAdvanced = true; }

        if (path) { setElValue('outbounds-gen-path', path); filledAnyAdvanced = true; }
        if (hostHdr) { setElValue('outbounds-gen-hosthdr', hostHdr); filledAnyAdvanced = true; }
        if (serviceName) { setElValue('outbounds-gen-service', serviceName); filledAnyAdvanced = true; }
        if (authority) { setElValue('outbounds-gen-authority', authority); filledAnyAdvanced = true; }
        if (mode) { setSelectIfExists('outbounds-gen-grpc-mode', mode); filledAnyAdvanced = true; }

        if (pbk) { setElValue('outbounds-gen-pbk', pbk); filledAnyAdvanced = true; }
        if (sid) { setElValue('outbounds-gen-sid', sid); filledAnyAdvanced = true; }
        if (spx) { setElValue('outbounds-gen-spx', spx); filledAnyAdvanced = true; }

        try {
          const adv = $('outbounds-gen-advanced');
          if (adv) adv.open = !!filledAnyAdvanced;
        } catch (e) {}

        return true;
      }

      if (scheme === 'vmess') {
        const payload = s.slice(8);
        const decoded = safeB64Decode(payload);
        if (!decoded) return false;
        let data = null;
        try { data = JSON.parse(decoded); } catch (e) { return false; }

        const host = (data.add || '').toString();
        const port = (data.port || '').toString() || '443';
        const uuid = (data.id || '').toString();
        const tag = (data.ps || '').toString();
        const net = (data.net || 'tcp').toString().toLowerCase();
        const tls = (data.tls || '').toString().toLowerCase();

        setElValue('outbounds-gen-host', host);
        setElValue('outbounds-gen-port', port);
        setElValue('outbounds-gen-tag', tag);
        setElValue('outbounds-gen-vmess-uuid', uuid);

        setSelectIfExists('outbounds-gen-type', net);
        setSelectIfExists('outbounds-gen-security', (tls === 'tls') ? 'tls' : 'none');

        // Advanced
        if (data.sni) { setElValue('outbounds-gen-sni', data.sni); filledAnyAdvanced = true; }
        if (data.fp) { setElValue('outbounds-gen-fp', data.fp); filledAnyAdvanced = true; }
        if (data.alpn) { setElValue('outbounds-gen-alpn', data.alpn); filledAnyAdvanced = true; }
        if (data.allowInsecure) { setSelectIfExists('outbounds-gen-allowinsecure', '1'); filledAnyAdvanced = true; }

        if (net === 'ws' || net === 'httpupgrade') {
          if (data.path) { setElValue('outbounds-gen-path', data.path); filledAnyAdvanced = true; }
          if (data.host) { setElValue('outbounds-gen-hosthdr', data.host); filledAnyAdvanced = true; }
        }
        if (net === 'grpc') {
          if (data.path) { setElValue('outbounds-gen-service', data.path); filledAnyAdvanced = true; }
          if (data.host) { setElValue('outbounds-gen-authority', data.host); filledAnyAdvanced = true; }
        }

        try {
          const adv = $('outbounds-gen-advanced');
          if (adv) adv.open = !!filledAnyAdvanced;
        } catch (e) {}

        return true;
      }

      if (scheme === 'ss') {
        const ss = parseSSRaw(s);
        if (!ss.ok && !(ss.host && ss.port)) {
          return false;
        }
        setElValue('outbounds-gen-host', ss.host);
        setElValue('outbounds-gen-port', ss.port || '8388');
        setElValue('outbounds-gen-tag', ss.tag);

        if (ss.method) setSelectIfExists('outbounds-gen-ss-method', ss.method);
        setElValue('outbounds-gen-ss-pass', ss.password);
        setElValue('outbounds-gen-ss-plugin', ss.plugin);

        // Force selects
        setSelectIfExists('outbounds-gen-type', 'tcp');
        setSelectIfExists('outbounds-gen-security', 'none');

        try {
          const adv = $('outbounds-gen-advanced');
          if (adv) adv.open = !!(ss.plugin);
        } catch (e) {}
        try {
          if (filledAnyAdvanced) {
            const adv = $('outbounds-gen-advanced');
            if (adv) adv.open = true;
          }
        } catch (e) {}
        return true;
      }

      if (scheme === 'hy2') {
        let u;
        try { u = new URL(s); } catch (e) { return false; }

        const host = (u.hostname || '').toString();
        const port = (u.port || '').toString() || '443';
        const tag = safeDecodeURIComponent((u.hash || '').replace(/^#/, ''));

        const user = (u.username || '').toString();
        const pass = (u.password || '').toString();
        const auth = (user || pass) ? (user + (pass ? (':' + pass) : '')) : '';

        setElValue('outbounds-gen-host', host);
        setElValue('outbounds-gen-port', port);
        setElValue('outbounds-gen-tag', tag);
        setElValue('outbounds-gen-hy2-auth', auth);

        // HY2 does not use these in our generator, keep them neutral
        setSelectIfExists('outbounds-gen-type', 'auto');
        setSelectIfExists('outbounds-gen-security', 'auto');

        const sni = (u.searchParams.get('sni') || '').toString();
        const insecure = (u.searchParams.get('insecure') || u.searchParams.get('allowInsecure') || '').toString();
        const obfs = (u.searchParams.get('obfs') || '').toString();
        const obfsPwd = (u.searchParams.get('obfs-password') || u.searchParams.get('obfs_password') || '').toString();
        const pin = (u.searchParams.get('pinSHA256') || '').toString();

        if (sni) { setElValue('outbounds-gen-sni', sni); filledAnyAdvanced = true; }
        if (insecure === '1' || insecure.toLowerCase() === 'true') { setSelectIfExists('outbounds-gen-hy2-insecure', '1'); filledAnyAdvanced = true; }
        if (obfs) { setSelectIfExists('outbounds-gen-hy2-obfs', obfs); filledAnyAdvanced = true; }
        if (obfsPwd) { setElValue('outbounds-gen-hy2-obfspwd', obfsPwd); filledAnyAdvanced = true; }
        if (pin) { setElValue('outbounds-gen-hy2-pinsha256', pin); filledAnyAdvanced = true; }

        try {
          const adv = $('outbounds-gen-advanced');
          if (adv) adv.open = !!filledAnyAdvanced;
        } catch (e) {}

        return true;
      }

      return false;
    }

    function showGeneratorModal(show) {
      const modal = $('outbounds-generator-modal');
      if (!modal) return;
      try {
        if (show) modal.classList.remove('hidden');
        else modal.classList.add('hidden');
      } catch (e) {}
      try { syncXkeenBodyScrollLock(!!show); } catch (e) {}
    }

    function getResolvedGenProto() {
      const genProto = ($('outbounds-gen-proto') && $('outbounds-gen-proto').value) || 'auto';
      const p = String(genProto || 'auto').trim().toLowerCase();
      if (p && p !== 'auto') return p;

      // If proto is auto: try detect from current input, otherwise default to vless.
      const input = $('outbounds-url');
      const scheme = input ? detectScheme(String(input.value || '').trim()) : '';
      if (scheme === 'vless' || scheme === 'trojan' || scheme === 'vmess' || scheme === 'ss') return scheme;
      if (scheme === 'hy2' || scheme === 'hysteria2' || scheme === 'hysteria') return 'hy2';
      return 'vless';
    }

    function defaultSecurityForProto(proto) {
      if (proto === 'hy2') return 'tls';
      if (proto === 'trojan') return 'tls';
      if (proto === 'vmess') return 'tls';
      if (proto === 'ss') return 'none';
      // vless
      return 'reality';
    }

    function resolveGenType() {
      const typeEl = $('outbounds-gen-type');
      let t = typeEl ? String(typeEl.value || 'auto').trim().toLowerCase() : 'auto';
      if (!t || t === 'auto') t = 'tcp';
      return t;
    }

    function resolveGenSecurity(proto) {
      const secEl = $('outbounds-gen-security');
      let s = secEl ? String(secEl.value || 'auto').trim().toLowerCase() : 'auto';
      if (!s || s === 'auto') s = defaultSecurityForProto(proto);

      // HY2 always uses TLS, ignore other values
      if (proto === 'hy2') return 'tls';

      // VMess does not support Reality in our backend parser (tlsSettings only)
      if (proto === 'vmess' && s === 'reality') s = 'tls';
      // Shadowsocks does not use this
      if (proto === 'ss') s = 'none';
      return s;
    }

    function updateGeneratorSummary() {
      const el = $('outbounds-gen-summary');
      if (!el) return;
      const proto = getResolvedGenProto();
      const type = (proto === 'hy2') ? 'HY2' : resolveGenType().toUpperCase();
      const sec = (proto === 'hy2') ? 'TLS' : resolveGenSecurity(proto);
      const protoLabelMap = { vless: 'VLESS', trojan: 'Trojan', vmess: 'VMess', ss: 'SS', hy2: 'HY2' };
      const secLabelMap = { none: 'None', tls: 'TLS', reality: 'Reality' };
      const protoLabel = protoLabelMap[proto] || String(proto || 'auto').toUpperCase();
      const secLabel = secLabelMap[String(sec || '').toLowerCase()] || String(sec || '').toUpperCase() || 'Auto';
      el.textContent = proto === 'hy2' ? `${protoLabel} · QUIC · ${secLabel}` : `${protoLabel} · ${type} · ${secLabel}`;
    }

    function markGeneratorDirty() {
      const previewEl = $('outbounds-gen-preview');
      const insertBtn = $('outbounds-gen-insert-btn');
      const statusEl = $('outbounds-gen-status');
      const modal = $('outbounds-generator-modal');
      if (!modal || modal.classList.contains('hidden')) return;
      updateGeneratorSummary();
      if (previewEl && String(previewEl.value || '').trim()) {
        previewEl.value = '';
        if (insertBtn) insertBtn.disabled = true;
        if (statusEl) statusEl.textContent = 'Изменены поля — нажмите «Собрать», чтобы обновить ссылку.';
      }
    }

    function updateGeneratorVisibility() {
      const proto = getResolvedGenProto();
      // HY2 does not use classic transport/security selectors here
      const type = (proto === 'hy2') ? 'hysteria' : resolveGenType();
      const sec = (proto === 'hy2') ? 'tls' : resolveGenSecurity(proto);

      const vlessCred = $('outbounds-gen-cred-vless');
      const trojanCred = $('outbounds-gen-cred-trojan');
      const vmessCred = $('outbounds-gen-cred-vmess');
      const ssCred = $('outbounds-gen-cred-ss');
      const ssPass = $('outbounds-gen-cred-ss-pass');
      const hy2Cred = $('outbounds-gen-cred-hy2');

      function show(el, on) {
        if (!el) return;
        el.style.display = on ? '' : 'none';
      }

      show(vlessCred, proto === 'vless');
      show(trojanCred, proto === 'trojan');
      show(vmessCred, proto === 'vmess');
      show(ssCred, proto === 'ss');
      show(ssPass, proto === 'ss');
      show(hy2Cred, proto === 'hy2');

      // Transport dependent fields
      const isWS = type === 'ws' || type === 'httpupgrade';
      const isGRPC = type === 'grpc';

      show($('outbounds-gen-field-path'), isWS);
      show($('outbounds-gen-field-hosthdr'), isWS);
      show($('outbounds-gen-field-grpc-service'), isGRPC);
      show($('outbounds-gen-field-grpc-authority'), isGRPC);
      show($('outbounds-gen-field-grpc-mode'), isGRPC);

      // Security dependent fields
      show($('outbounds-gen-field-sni'), proto !== 'ss' && sec !== 'none');
      // HY2 does not use fp/alpn/allowInsecure params
      show($('outbounds-gen-field-fp'), proto !== 'ss' && proto !== 'hy2' && sec !== 'none');
      show($('outbounds-gen-field-alpn'), proto !== 'ss' && proto !== 'hy2' && sec === 'tls');
      show($('outbounds-gen-field-allowinsecure'), proto !== 'ss' && proto !== 'hy2' && sec === 'tls');
      show($('outbounds-gen-field-reality-pbk'), proto !== 'ss' && sec === 'reality');
      show($('outbounds-gen-field-reality-sid'), proto !== 'ss' && sec === 'reality');
      show($('outbounds-gen-field-reality-spx'), proto !== 'ss' && sec === 'reality');

      // HY2 extra fields
      show($('outbounds-gen-field-hy2-insecure'), proto === 'hy2');
      show($('outbounds-gen-field-hy2-obfs'), proto === 'hy2');
      show($('outbounds-gen-field-hy2-obfspwd'), proto === 'hy2');
      show($('outbounds-gen-field-hy2-pinsha256'), proto === 'hy2');

      // VLESS only
      show($('outbounds-gen-field-flow'), proto === 'vless');

      // SS only
      show($('outbounds-gen-field-ss-plugin'), proto === 'ss');

      // Disable irrelevant selects for SS (keep visible, but no confusion)
      try {
        const secEl = $('outbounds-gen-security');
        const typeEl = $('outbounds-gen-type');
        if (secEl) secEl.disabled = (proto === 'ss' || proto === 'hy2');
        if (typeEl) typeEl.disabled = (proto === 'ss' || proto === 'hy2');
      } catch (e) {}

      // Small hint if VMess+Reality auto-converted
      try {
        const statusEl = $('outbounds-gen-status');
        if (statusEl && proto === 'vmess') {
          const rawSec = ($('outbounds-gen-security') && $('outbounds-gen-security').value) || 'auto';
          if (String(rawSec).toLowerCase() == 'reality') {
            statusEl.textContent = 'VMess не поддерживает Reality — будет использован TLS.';
          } else if (statusEl.textContent && statusEl.textContent.indexOf('VMess не поддерживает') === 0) {
            statusEl.textContent = '';
          }
        }
      } catch (e) {}
    }

    function buildLinkFromGenerator() {
      const proto = getResolvedGenProto();
      // HY2 does not use classic transport/security selectors here
      const type = (proto === 'hy2') ? 'hysteria' : resolveGenType();
      const sec = (proto === 'hy2') ? 'tls' : resolveGenSecurity(proto);

      const host = String(($('outbounds-gen-host') && $('outbounds-gen-host').value) || '').trim();
      const portStr = String(($('outbounds-gen-port') && $('outbounds-gen-port').value) || '').trim();
      const port = portStr ? parseInt(portStr, 10) : 443;
      const tag = String(($('outbounds-gen-tag') && $('outbounds-gen-tag').value) || '').trim();

      const sni = String(($('outbounds-gen-sni') && $('outbounds-gen-sni').value) || '').trim();
      const fp = String(($('outbounds-gen-fp') && $('outbounds-gen-fp').value) || '').trim() || 'chrome';
      const alpn = String(($('outbounds-gen-alpn') && $('outbounds-gen-alpn').value) || '').trim();
      const flow = String(($('outbounds-gen-flow') && $('outbounds-gen-flow').value) || '').trim();

      const path = String(($('outbounds-gen-path') && $('outbounds-gen-path').value) || '').trim();
      const hostHdr = String(($('outbounds-gen-hosthdr') && $('outbounds-gen-hosthdr').value) || '').trim();
      const serviceName = String(($('outbounds-gen-service') && $('outbounds-gen-service').value) || '').trim();
      const authority = String(($('outbounds-gen-authority') && $('outbounds-gen-authority').value) || '').trim();
      const grpcMode = String(($('outbounds-gen-grpc-mode') && $('outbounds-gen-grpc-mode').value) || '').trim();

      const pbk = String(($('outbounds-gen-pbk') && $('outbounds-gen-pbk').value) || '').trim();
      const sid = String(($('outbounds-gen-sid') && $('outbounds-gen-sid').value) || '').trim();
      const spx = String(($('outbounds-gen-spx') && $('outbounds-gen-spx').value) || '').trim() || '/';

      const allowInsecure = String(($('outbounds-gen-allowinsecure') && $('outbounds-gen-allowinsecure').value) || '0') === '1';

      const errors = [];
      const warnings = [];

      if (!host) errors.push('Не указан host');
      if (!port || !isValidPort(String(port))) errors.push('Некорректный port');

      if (proto === 'hy2') {
        const authRaw = String(($('outbounds-gen-hy2-auth') && $('outbounds-gen-hy2-auth').value) || '').trim();
        if (!authRaw) errors.push('Для HY2 нужен auth');

        // Split auth into username/password (optional)
        let hyUser = authRaw;
        let hyPass = '';
        const idx = authRaw.indexOf(':');
        if (idx >= 0) {
          hyUser = authRaw.slice(0, idx);
          hyPass = authRaw.slice(idx + 1);
        }

        const insecureVal = String(($('outbounds-gen-hy2-insecure') && $('outbounds-gen-hy2-insecure').value) || '0').trim();
        const obfs = String(($('outbounds-gen-hy2-obfs') && $('outbounds-gen-hy2-obfs').value) || '').trim();
        const obfsPwd = String(($('outbounds-gen-hy2-obfspwd') && $('outbounds-gen-hy2-obfspwd').value) || '').trim();
        const pin = String(($('outbounds-gen-hy2-pinsha256') && $('outbounds-gen-hy2-pinsha256').value) || '').trim();

        const params = new URLSearchParams();
        if (sni) params.set('sni', sni);
        if (insecureVal === '1') params.set('insecure', '1');
        if (obfs) params.set('obfs', obfs);
        if (obfsPwd && obfs) params.set('obfs-password', obfsPwd);
        if (obfsPwd && !obfs) warnings.push('HY2: указан obfs-password без obfs');
        if (pin) params.set('pinSHA256', pin);

        if (insecureVal === '1' && !pin) {
          warnings.push('HY2: insecure=1 снижает безопасность (лучше использовать pinSHA256)');
        }

        const userInfo = encodeURIComponent(hyUser) + (hyPass ? (':' + encodeURIComponent(hyPass)) : '');
        const q = params.toString();
        const hash = tag ? ('#' + encodeURIComponent(tag)) : '';
        const url = `hy2://${userInfo}@${host}:${port}${q ? ('?' + q) : ''}${hash}`;
        return { ok: errors.length === 0, url, errors, warnings };
      }

      if (proto === 'vless') {
        const uuid = String(($('outbounds-gen-uuid') && $('outbounds-gen-uuid').value) || '').trim();
        if (!uuid) errors.push('Для VLESS нужен UUID');
        else if (!looksLikeUuid(uuid)) warnings.push('UUID не похож на UUID (проверь)');

        if (sec === 'reality' && !pbk) errors.push('Reality: нужен pbk (publicKey)');

        const params = new URLSearchParams();
        params.set('type', type);
        params.set('security', sec);
        params.set('encryption', 'none');
        if (flow) params.set('flow', flow);

        if (sec !== 'none') {
          if (fp) params.set('fp', fp);
          if (sni) params.set('sni', sni);
        }
        if (sec === 'tls') {
          if (alpn) params.set('alpn', alpn);
          if (allowInsecure) params.set('allowInsecure', '1');
        }
        if (sec === 'reality') {
          if (fp) params.set('fp', fp);
          if (sni) params.set('sni', sni);
          if (pbk) params.set('pbk', pbk);
          if (sid) params.set('sid', sid);
          if (spx) params.set('spx', spx);
        }

        if (type === 'ws' || type === 'httpupgrade') {
          params.set('path', path || '/');
          if (hostHdr) params.set('host', hostHdr);
        }
        if (type === 'grpc') {
          if (serviceName) params.set('serviceName', serviceName);
          else warnings.push('gRPC: желательно указать serviceName');
          if (authority) params.set('authority', authority);
          if (grpcMode) params.set('mode', grpcMode);
        }

        const userEnc = encodeURIComponent(uuid);
        const hostEnc = host;
        const q = params.toString();
        const hash = tag ? ('#' + encodeURIComponent(tag)) : '';
        const url = `vless://${userEnc}@${hostEnc}:${port}?${q}${hash}`;
        return { ok: errors.length === 0, url, errors, warnings };
      }

      if (proto === 'trojan') {
        const pass = String(($('outbounds-gen-pass') && $('outbounds-gen-pass').value) || '').trim();
        if (!pass) errors.push('Для Trojan нужен пароль');

        if (sec === 'reality' && !pbk) errors.push('Reality: нужен pbk (publicKey)');

        const params = new URLSearchParams();
        params.set('type', type);
        params.set('security', sec);

        if (sec !== 'none') {
          if (fp) params.set('fp', fp);
          if (sni) params.set('sni', sni);
        }
        if (sec === 'tls') {
          if (alpn) params.set('alpn', alpn);
          if (allowInsecure) params.set('allowInsecure', '1');
        }
        if (sec === 'reality') {
          if (fp) params.set('fp', fp);
          if (sni) params.set('sni', sni);
          if (pbk) params.set('pbk', pbk);
          if (sid) params.set('sid', sid);
          if (spx) params.set('spx', spx);
        }

        if (type === 'ws' || type === 'httpupgrade') {
          params.set('path', path || '/');
          if (hostHdr) params.set('host', hostHdr);
        }
        if (type === 'grpc') {
          if (serviceName) params.set('serviceName', serviceName);
          else warnings.push('gRPC: желательно указать serviceName');
          if (authority) params.set('authority', authority);
          if (grpcMode) params.set('mode', grpcMode);
        }

        const userEnc = encodeURIComponent(pass);
        const q = params.toString();
        const hash = tag ? ('#' + encodeURIComponent(tag)) : '';
        const url = `trojan://${userEnc}@${host}:${port}?${q}${hash}`;
        return { ok: errors.length === 0, url, errors, warnings };
      }


      if (proto === 'vmess') {
        const uuid = String(($('outbounds-gen-vmess-uuid') && $('outbounds-gen-vmess-uuid').value) || '').trim();
        if (!uuid) errors.push('Для VMess нужен UUID');
        else if (!looksLikeUuid(uuid)) warnings.push('UUID не похож на UUID (проверь)');

        // VMess supports TLS/None (Reality is auto-converted to TLS)
        const tlsOn = (sec === 'tls');

        const net = type; // tcp/ws/grpc/httpupgrade
        if (!['tcp', 'ws', 'grpc', 'httpupgrade'].includes(net)) {
          warnings.push('VMess: транспорт "' + net + '" может не поддерживаться, лучше TCP/WS/gRPC');
        }

        const data = {
          v: '2',
          ps: tag || 'vmess',
          add: host,
          port: String(port),
          id: uuid,
          aid: '0',
          scy: 'auto',
          net: net,
          type: 'none',
          tls: tlsOn ? 'tls' : '',
        };

        if (tlsOn) {
          data.fp = fp || 'chrome';
          data.sni = sni || host;
          if (alpn) data.alpn = alpn;
          if (allowInsecure) data.allowInsecure = true;
        }

        if (net === 'ws' || net === 'httpupgrade') {
          data.path = path || '/';
          if (hostHdr) data.host = hostHdr;
        } else if (net === 'grpc') {
          data.path = serviceName || '';
          if (!serviceName) warnings.push('gRPC: желательно указать serviceName');
          // In many generators "host" is used as authority for gRPC
          if (authority) data.host = authority;
        }

        let b64 = '';
        try {
          b64 = safeB64Encode(JSON.stringify(data));
        } catch (e) {
          errors.push('VMess: не удалось сериализовать JSON');
        }
        const url = 'vmess://' + b64;
        return { ok: errors.length === 0, url, errors, warnings };
      }

      if (proto === 'ss') {
        const method = String(($('outbounds-gen-ss-method') && $('outbounds-gen-ss-method').value) || '').trim();
        const pass = String(($('outbounds-gen-ss-pass') && $('outbounds-gen-ss-pass').value) || '').trim();
        const plugin = String(($('outbounds-gen-ss-plugin') && $('outbounds-gen-ss-plugin').value) || '').trim();

        if (!method) errors.push('Для SS нужен method');
        if (!pass) errors.push('Для SS нужен password');

        let b64 = '';
        try {
          b64 = safeB64Encode(method + ':' + pass);
        } catch (e) {
          errors.push('SS: не удалось закодировать данные');
        }

        let url = `ss://${b64}@${host}:${port}`;
        if (plugin) url += `?plugin=${encodeURIComponent(plugin)}`;
        if (tag) url += `#${encodeURIComponent(tag)}`;

        return { ok: errors.length === 0, url, errors, warnings };
      }

      return { ok: false, url: '', errors: ['Неизвестный протокол'], warnings: [] };
    }

    function openGeneratorModal() {
      if (isOutboundsSummaryFragmentMode()) {
        try { toastXkeen('Мини-генератор работает только с одиночной proxy-ссылкой, не со списком прокси.', 'error'); } catch (e) {}
        return;
      }
      updateGeneratorSummary();
      // Sync selects from main hints for convenience
      try {
        const mainProto = $('outbounds-proto');
        const mainType = $('outbounds-type');
        const mainSec = $('outbounds-security');

        const gp = $('outbounds-gen-proto');
        const gt = $('outbounds-gen-type');
        const gs = $('outbounds-gen-security');

        if (gp && mainProto && mainProto.value) {
          const v = String(mainProto.value || '').toLowerCase();
          // Normalize hysteria/hysteria2 to hy2
          gp.value = (v === 'hysteria2' || v === 'hysteria') ? 'hy2' : v;
        }
        if (gt && mainType && mainType.value) gt.value = mainType.value;
        if (gs && mainSec && mainSec.value) gs.value = mainSec.value;

        // defaults
        const portEl = $('outbounds-gen-port');
        if (portEl && !String(portEl.value || '').trim()) portEl.value = '443';
      } catch (e) {}

      try {
        const preview = $('outbounds-gen-preview');
        if (preview) preview.value = '';
        const insertBtn = $('outbounds-gen-insert-btn');
        if (insertBtn) insertBtn.disabled = true;
        const statusEl = $('outbounds-gen-status');
        if (statusEl) statusEl.textContent = '';
      } catch (e) {}

      // Auto-prefill from current input (if it is a supported link)
      try {
        const input = $('outbounds-url');
        const current = input ? String(input.value || '').trim() : '';
        const prefillBtn = $('outbounds-gen-prefill-btn');
        if (prefillBtn) prefillBtn.disabled = !current;
        const prefillHint = $('outbounds-gen-prefill-hint');
        if (prefillHint) prefillHint.textContent = current ? 'Можно взять данные из текущего поля' : 'Основное поле сейчас пустое';
        if (current) {
          const ok = prefillGeneratorFromUrl(current);
          if (ok) {
            // Immediately build a preview link (canonical form) so user can insert right away.
            try { generatorGenerate(); } catch (e) {}

            // If generator did not output anything (rare), show a small hint.
            const statusEl = $('outbounds-gen-status');
            const previewEl = $('outbounds-gen-preview');
            if (statusEl && previewEl && !String(previewEl.value || '').trim() && !String(statusEl.textContent || '').trim()) {
              statusEl.textContent = '↩️ Поля заполнены из текущей ссылки.';
            }
          }
        }
      } catch (e) {}

      updateGeneratorVisibility();
      updateGeneratorSummary();
      showGeneratorModal(true);

      try {
        const hostEl = $('outbounds-gen-host');
        if (hostEl) hostEl.focus();
      } catch (e) {}
    }

    function closeGeneratorModal() {
      showGeneratorModal(false);
    }

    function renderGeneratorResult(result) {
      const statusEl = $('outbounds-gen-status');
      const previewEl = $('outbounds-gen-preview');
      const insertBtn = $('outbounds-gen-insert-btn');

      if (previewEl) previewEl.value = result && result.url ? result.url : '';

      if (insertBtn) insertBtn.disabled = !(result && result.ok && result.url);

      if (!statusEl) return;

      const errs = (result && result.errors) || [];
      const warns = (result && result.warnings) || [];

      if (errs.length) {
        statusEl.textContent = '❌ ' + errs.join(' · ');
        return;
      }
      if (warns.length) {
        statusEl.textContent = '⚠️ ' + warns.join(' · ');
        return;
      }
      statusEl.textContent = (result && result.ok) ? '✅ Ссылка собрана.' : '';
    }

    function generatorGenerate() {
      try {
        updateGeneratorVisibility();
        updateGeneratorSummary();
      } catch (e) {}
      const res = buildLinkFromGenerator();
      renderGeneratorResult(res);
    }

    function generatorInsert() {
      const previewEl = $('outbounds-gen-preview');
      const input = $('outbounds-url');
      if (!previewEl || !input) return;

      const url = String(previewEl.value || '').trim();
      if (!url) return;

      input.value = url;
      try { updateHintsFromUrl(url); } catch (e) {}
      try { validateAndUpdateUI(); } catch (e) {}

      try {
        input.dispatchEvent(new Event('input', { bubbles: true }));
      } catch (e) {}

      try {
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
      } catch (e) {}

      closeGeneratorModal();
      try { if (typeof showToast === 'function') showToast('Ссылка вставлена в поле.', false); } catch (e) {}
    }

    function wireGeneratorModal() {
      const modal = $('outbounds-generator-modal');
      if (!modal) return;
      if (modal.dataset && modal.dataset.xkeenGenWired === '1') return;

      // Open button
      wireButton('outbounds-build-btn', openGeneratorModal);

      // Modal buttons
      wireButton('outbounds-generator-close-btn', closeGeneratorModal);
      wireButton('outbounds-gen-cancel-btn', closeGeneratorModal);
      wireButton('outbounds-gen-prefill-btn', () => {
        try {
          const input = $('outbounds-url');
          const current = input ? String(input.value || '').trim() : '';
          if (!current) {
            const statusEl = $('outbounds-gen-status');
            if (statusEl) statusEl.textContent = 'Поле ссылки на странице пустое.';
            return;
          }
          const ok = prefillGeneratorFromUrl(current);
          updateGeneratorVisibility();
          if (ok) {
            // Immediately rebuild preview so user can insert right away.
            try { generatorGenerate(); } catch (e) {}
            const statusEl = $('outbounds-gen-status');
            if (statusEl) {
              const prev = String(statusEl.textContent || '').trim();
              if (!prev) statusEl.textContent = '↩️ Заполнено из поля.';
              else if (!prev.includes('Заполнено из поля')) statusEl.textContent = prev + '  ↩️ Заполнено из поля.';
            }
          } else {
            const statusEl = $('outbounds-gen-status');
            if (statusEl) statusEl.textContent = '⚠️ Не удалось распознать ссылку из поля.';
          }
        } catch (e) {}
      });
      wireButton('outbounds-gen-generate-btn', generatorGenerate);
      wireButton('outbounds-gen-insert-btn', generatorInsert);

      const onChange = () => {
        try {
          updateGeneratorVisibility();
          markGeneratorDirty();
        } catch (e) {}
      };

      ['outbounds-gen-proto','outbounds-gen-type','outbounds-gen-security'].forEach((id) => {
        const el = $(id);
        if (el) el.addEventListener('change', onChange);
      });

      Array.from(modal.querySelectorAll('input, select, textarea')).forEach((el) => {
        if (!el || el.id === 'outbounds-gen-preview') return;
        const evt = (el.tagName === 'SELECT') ? 'change' : 'input';
        el.addEventListener(evt, () => {
          try { markGeneratorDirty(); } catch (e) {}
        });
      });

      // Esc closes modal
      document.addEventListener('keydown', (e) => {
        if (!e) return;
        if (e.key !== 'Escape') return;
        try {
          const m = $('outbounds-generator-modal');
          if (m && !m.classList.contains('hidden')) closeGeneratorModal();
        } catch (e2) {}
      });

      if (modal.dataset) modal.dataset.xkeenGenWired = '1';
    }


    // --- Proxy pool (multiple links) ---

    const POOL_IDS = {
      modal: 'outbounds-pool-modal',
      open: 'outbounds-pool-btn',
      close: 'outbounds-pool-close-btn',
      cancel: 'outbounds-pool-cancel-btn',
      input: 'outbounds-pool-input',
      add: 'outbounds-pool-add-btn',
      clear: 'outbounds-pool-clear-btn',
      entwareMark: 'outbounds-pool-entware-mark-btn',
      tbody: 'outbounds-pool-tbody',
      save: 'outbounds-pool-save-btn',
      replace: 'outbounds-pool-replace',
      status: 'outbounds-pool-status',
      existing: 'outbounds-pool-existing',
      summary: 'outbounds-pool-summary',
      empty: 'outbounds-pool-empty',
    };

    let _poolEntries = [];
    let _poolContentResizeObserver = null;
    let _poolLastContentHeight = 0;

    const POOL_RESERVED = new Set([
      'direct','block','dns',
      'freedom','blackhole','reject','bypass',
      'api','xray-api','metrics',
    ]);

    function poolShow(show) {
      const modal = $(POOL_IDS.modal);
      if (!modal) return;
      try {
        if (show) modal.classList.remove('hidden');
        else modal.classList.add('hidden');
      } catch (e) {}
      try { syncXkeenBodyScrollLock(!!show); } catch (e) {}
      if (show) {
        try {
          requestAnimationFrame(() => {
            try { poolFitInputToPanel(); } catch (e2) {}
          });
        } catch (e3) {}
      }
    }

    function poolFitInputToPanel() {
      const modal = $(POOL_IDS.modal);
      const input = $(POOL_IDS.input);
      if (!modal || !input || modal.classList.contains('hidden')) return;

      const panel = input.closest ? input.closest('.xk-pool-input-panel') : null;
      const tail = panel && panel.querySelector ? panel.querySelector('.xk-pool-note') : null;
      const content = modal.querySelector ? modal.querySelector('.modal-content') : null;
      if (!panel || !tail || !content) return;

      const panelRect = panel.getBoundingClientRect();
      const inputRect = input.getBoundingClientRect();
      const tailRect = tail.getBoundingClientRect();
      const panelStyle = getComputedStyle(panel);
      const contentRect = content.getBoundingClientRect();
      const paddingBottom = Number.parseFloat(panelStyle.paddingBottom) || 0;
      const slack = (panelRect.bottom - paddingBottom) - tailRect.bottom;
      const nextHeight = Math.max(168, Math.round(inputRect.height + slack));

      if (Math.abs(nextHeight - inputRect.height) > 1) {
        input.style.height = `${nextHeight}px`;
      }
      _poolLastContentHeight = contentRect.height;
    }

    function poolWireInputLayout(modal) {
      if (!modal || (modal.dataset && modal.dataset.xkPoolInputLayoutBound === '1')) return;
      const content = modal.querySelector ? modal.querySelector('.modal-content') : null;
      if (!content) return;

      try {
        if (typeof ResizeObserver !== 'undefined') {
          _poolContentResizeObserver = new ResizeObserver(() => {
            if (modal.classList.contains('hidden')) return;
            const height = content.getBoundingClientRect().height;
            if (_poolLastContentHeight && Math.abs(height - _poolLastContentHeight) < 1) return;
            try { poolFitInputToPanel(); } catch (e) {}
          });
          _poolContentResizeObserver.observe(content);
        }
      } catch (e) {}

      try {
        window.addEventListener('resize', () => {
          if (modal.classList.contains('hidden')) return;
          try { poolFitInputToPanel(); } catch (e) {}
        });
      } catch (e) {}

      if (modal.dataset) modal.dataset.xkPoolInputLayoutBound = '1';
    }

    function poolSetStatus(msg, isErr) {
      const el = $(POOL_IDS.status);
      if (!el) return;
      try {
        el.textContent = String(msg || '');
        if (isErr) appendProviderDiagnosticsHint(el, msg, 'xray', POOL_IDS.input);
        el.style.color = isErr ? 'var(--danger, #ef4444)' : '';
      } catch (e) {}
    }


    function poolResetDraft() {
      _poolEntries = [];
      try {
        const input = $(POOL_IDS.input);
        if (input) input.value = '';
      } catch (e) {}
      try {
        const replace = $(POOL_IDS.replace);
        if (replace) replace.checked = false;
      } catch (e) {}
      poolSetStatus('', false);
      try { poolRenderTable(); } catch (e) {}
    }

    function poolSyncUiState() {
      const summary = $(POOL_IDS.summary);
      const empty = $(POOL_IDS.empty);
      const saveBtn = $(POOL_IDS.save);
      let ready = 0;
      let total = 0;
      try {
        total = Array.isArray(_poolEntries) ? _poolEntries.length : 0;
        ready = _poolEntries.filter((e) => String((e && e.url) || '').trim()).length;
      } catch (e) {}
      try {
        if (summary) {
          summary.textContent = `${total} строк · ${ready} tag`;
        }
      } catch (e) {}
      try {
        if (empty) empty.style.display = total ? 'none' : 'block';
      } catch (e) {}
      try {
        if (saveBtn) saveBtn.disabled = !ready;
      } catch (e) {}
    }

    function poolSanitizeTag(tag) {
      let t = String(tag || '').trim();
      // Remove whitespace and unsafe chars (keep a-zA-Z0-9._:-)
      t = t.replace(/\s+/g, '_').replace(/[^A-Za-z0-9._:-]+/g, '_');
      t = t.replace(/^_+/, '').replace(/_+$/, '');
      return t;
    }

    function poolSuggestTagFromUrl(url, fallbackIdx) {
      const raw = String(url || '').trim();
      if (!raw) return 'p' + String(fallbackIdx || 1);

      // 1) Prefer #fragment
      try {
        const hashIdx = raw.indexOf('#');
        if (hashIdx >= 0 && hashIdx < raw.length - 1) {
          const frag = safeDecodeURIComponent(raw.slice(hashIdx + 1));
          const t1 = poolSanitizeTag(frag);
          if (t1) return t1;
        }
      } catch (e) {}

      // 2) Try host
      try {
        const u = new URL(raw);
        const host = (u.hostname || '').toString();
        const port = (u.port || '').toString();
        const base = host + (port ? ('_' + port) : '');
        const t2 = poolSanitizeTag(base);
        if (t2) return t2;
      } catch (e) {}

      return 'p' + String(fallbackIdx || 1);
    }

    function poolCountryNode(ent) {
      const tag = String((ent && ent.tag) || '').trim();
      const url = String((ent && ent.url) || '').trim();
      const node = {
        tag,
        name: tag,
        detail: url,
      };
      if (!url) return node;
      try {
        const u = new URL(url);
        node.host = String(u.hostname || '').trim();
        node.sni = String(
          u.searchParams.get('sni') ||
          u.searchParams.get('serverName') ||
          u.searchParams.get('servername') ||
          u.searchParams.get('host') ||
          ''
        ).trim();
        if (u.hash) node.remarks = safeDecodeURIComponent(u.hash.slice(1));
      } catch (e) {}
      return node;
    }

    function poolEnsureUniqueTag(tag, existingSet) {
      let t = String(tag || '').trim();
      if (!t) t = 'p1';
      if (!existingSet) existingSet = new Set();
      const base = t;
      let k = 2;
      while (existingSet.has(t) || POOL_RESERVED.has(String(t).toLowerCase())) {
        t = base + '-' + String(k++);
      }
      return t;
    }

    function poolParseLines(text) {
      const lines = String(text || '').split(/\r?\n/).map((s) => String(s || '').trim()).filter(Boolean);
      const parsed = [];

      lines.forEach((line, idx) => {
        let tag = '';
        let url = '';

        // Formats:
        //  - tag | url
        //  - tag = url
        //  - url
        // Important: raw vmess/vless links may contain '=' inside the URL,
        // so treat '=' as a tag separator only when it appears before the scheme.
        const pipeIdx = line.indexOf('|');
        const eqIdx = line.indexOf('=');
        const schemeIdx = line.indexOf('://');

        if (pipeIdx > 0 && (schemeIdx === -1 || pipeIdx < schemeIdx)) {
          tag = line.slice(0, pipeIdx).trim();
          url = line.slice(pipeIdx + 1).trim();
        } else if (eqIdx > 0 && (schemeIdx === -1 || eqIdx < schemeIdx)) {
          const left = line.slice(0, eqIdx).trim();
          const right = line.slice(eqIdx + 1).trim();
          if (right.includes('://')) {
            tag = left;
            url = right;
          } else {
            url = line;
          }
        } else {
          url = line;
        }

        if (!url) return;

        const explicitTag = !!poolSanitizeTag(tag);
        tag = poolSanitizeTag(tag);
        if (!tag) tag = poolSuggestTagFromUrl(url, idx + 1);

        parsed.push({ tag, url, explicitTag });
      });

      return parsed;
    }

    function poolRenderTable() {
      const tbody = $(POOL_IDS.tbody);
      if (!tbody) return;
      tbody.innerHTML = '';

      _poolEntries.forEach((ent, idx) => {
        const tr = document.createElement('tr');
        tr.dataset.idx = String(idx);

        const tdTag = document.createElement('td');
        tdTag.style.padding = '8px';
        const inTag = document.createElement('input');
        inTag.type = 'text';
        inTag.value = String(ent.tag || '');
        inTag.className = 'xray-log-filter';
        inTag.style.width = '100%';

        const tdUrl = document.createElement('td');
        tdUrl.style.padding = '8px';
        const inUrl = document.createElement('input');
        inUrl.type = 'text';
        inUrl.value = String(ent.url || '');
        inUrl.className = 'xray-log-filter';
        inUrl.style.width = '100%';

        const tagWrap = document.createElement('div');
        tagWrap.className = 'xk-pool-tag-cell';
        const countrySlot = document.createElement('span');
        countrySlot.className = 'xk-pool-tag-country-slot';
        const refreshCountrySlot = () => {
          countrySlot.innerHTML = countryFlagBadgeHtml(nodeCountryFlagInfo(poolCountryNode({
            tag: inTag.value,
            url: inUrl.value,
          }))) || '';
        };
        inTag.addEventListener('change', () => {
          const v = poolSanitizeTag(inTag.value);
          _poolEntries[idx].tag = v;
          inTag.value = v;
          refreshCountrySlot();
          poolSyncUiState();
        });
        inUrl.addEventListener('change', () => {
          _poolEntries[idx].url = String(inUrl.value || '').trim();
          refreshCountrySlot();
          poolSyncUiState();
        });
        refreshCountrySlot();
        tagWrap.appendChild(countrySlot);
        tagWrap.appendChild(inTag);
        tdTag.appendChild(tagWrap);
        tdUrl.appendChild(inUrl);

        const tdAct = document.createElement('td');
        tdAct.style.padding = '8px';
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'btn-secondary xk-pool-delete-btn';
        del.innerHTML = iconHtml('close');
        del.title = 'Удалить';
        del.setAttribute('aria-label', 'Удалить строку');
        del.addEventListener('click', () => {
          _poolEntries.splice(idx, 1);
          poolRenderTable();
        });
        tdAct.appendChild(del);

        tr.appendChild(tdTag);
        tr.appendChild(tdUrl);
        tr.appendChild(tdAct);
        tbody.appendChild(tr);
      });

      poolSyncUiState();
    }

    function poolCollectEntries() {
      // Ensure clean + unique tags
      const out = [];
      const used = new Set();
      for (let i = 0; i < _poolEntries.length; i++) {
        const e = _poolEntries[i] || {};
        const url = String(e.url || '').trim();
        if (!url) continue;
        let tag = poolSanitizeTag(e.tag || '');
        if (!tag) tag = poolSuggestTagFromUrl(url, i + 1);
        tag = poolEnsureUniqueTag(tag, used);
        used.add(tag);
        if (POOL_RESERVED.has(String(tag).toLowerCase())) continue;
        out.push({ tag, url });
      }
      return out;
    }

    async function poolRefreshExistingTagsHint() {
      const hint = $(POOL_IDS.existing);
      if (!hint) return;
      hint.textContent = '';
      let url = '/api/xray/outbound-tags';
      const f = getActiveFragment();
      if (f) url += '?file=' + encodeURIComponent(String(f));
      try {
        const res = await fetch(url, { cache: 'no-store' });
        const data = await res.json().catch(() => null);
        if (!res.ok || !data || !data.ok || !Array.isArray(data.tags)) return;
        const tags = data.tags.map((t) => String(t || '').trim()).filter(Boolean);
        if (!tags.length) return;
        const show = tags.slice(0, 10).join(', ') + (tags.length > 10 ? ` … (+${tags.length - 10})` : '');
        hint.textContent = 'Существующие теги: ' + show;
      } catch (e) {}
    }

    async function poolSave() {
      poolSetStatus('', false);
      const entries = poolCollectEntries();
      if (!entries.length) {
        poolSetStatus('Список пустой.', true);
        return;
      }

      // Final validation (reserved + duplicates)
      const seen = new Set();
      for (const e of entries) {
        const t = String(e.tag || '').trim();
        if (!t) {
          poolSetStatus('У одной из строк пустой tag.', true);
          return;
        }
        if (POOL_RESERVED.has(t.toLowerCase())) {
          poolSetStatus('Tag зарезервирован: ' + t, true);
          return;
        }
        if (seen.has(t)) {
          poolSetStatus('Дубликат tag: ' + t, true);
          return;
        }
        seen.add(t);
      }

      const replaceCb = $(POOL_IDS.replace);
      const replacePool = !!(replaceCb && replaceCb.checked);

      let apiUrl = '/api/xray/outbounds/proxies';
      const f = getActiveFragment();
      if (f) apiUrl += '?file=' + encodeURIComponent(String(f));

      poolSetStatus('Сохраняю…', false);
      const restart = shouldRestartAfterSave();

      try {
        const requestUrl = apiUrl + (restart ? (apiUrl.indexOf('?') === -1 ? '?async=1' : '&async=1') : '');
        const res = await fetch(requestUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            entries,
            restart,
            replace_pool: replacePool,
            write_raw: true,
            sockopt_mark_255: isEntwareMarkEnabled(POOL_IDS.entwareMark),
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data || data.ok === false) {
          const err = (data && (data.error || data.message)) ? String(data.error || data.message) : 'Ошибка сохранения.';
          poolSetStatus(err, true);
          try { toastXkeen(err, 'error'); } catch (e) {}
          return;
        }

        const jobId = (data && (data.restart_job_id || data.job_id || data.restartJobId))
          ? String(data.restart_job_id || data.job_id || data.restartJobId)
          : '';

        let msg = 'Пул прокси сохранён' + (data.restarted ? ' и перезапущен.' : '.');

        if (restart && jobId) {
          poolSetStatus('Пул прокси сохранён. Перезапуск xkeen...', false);
          const result = await streamRestartJob(jobId, 'xkeen -restart (job)...\n');
          const ok = !!(result && result.ok);
          if (ok) {
            msg = 'Пул прокси сохранён и xkeen перезапущен.';
            poolSetStatus('✅ ' + msg, false);
            try { toastXkeen(msg, 'success'); } catch (e) {}
          } else {
            const err = (result && (result.error || result.message)) ? String(result.error || result.message) : '';
            const exitCode = (result && typeof result.exit_code === 'number') ? result.exit_code : null;
            const detail = err
              ? ('Ошибка: ' + err)
              : (exitCode !== null ? ('Ошибка (exit_code=' + exitCode + ')') : '');
            const restartLog = getRestartLogApi();
            if (detail && restartLog && typeof restartLog.append === 'function') {
              try { restartLog.append('\n' + detail + '\n'); } catch (e) {}
            }
            msg = 'Пул прокси сохранён, но перезапуск xkeen завершился с ошибкой.';
            poolSetStatus(msg, true);
            try { toastXkeen(msg, 'error'); } catch (e2) {}
          }
        } else {
          poolSetStatus('✅ ' + msg, false);
          try { toastXkeen(msg, 'success'); } catch (e) {}
        }

        // Refresh outbounds state on page
        try { await load(); } catch (e) {}
        poolShow(false);
      } catch (e) {
        poolSetStatus('Ошибка сети: ' + String(e || ''), true);
      }
    }

    function poolOpen() {
      poolResetDraft();
      poolShow(true);
      try { poolRefreshExistingTagsHint(); } catch (e) {}
      try { poolRenderTable(); } catch (e) {}
      try {
        const input = $(POOL_IDS.input);
        if (input) input.focus();
      } catch (e) {}
    }

    function poolClose() {
      poolShow(false);
    }

    function wirePoolModal() {
      const modal = $(POOL_IDS.modal);
      if (!modal) return;
      if (modal.dataset && modal.dataset.xkWired === '1') return;

      poolWireInputLayout(modal);

      wireButton(POOL_IDS.open, poolOpen);
      wireButton(POOL_IDS.close, poolClose);
      wireButton(POOL_IDS.cancel, poolClose);

      wireButton(POOL_IDS.clear, () => {
        poolResetDraft();
      });
      wireEntwareMarkButton(POOL_IDS.entwareMark);

      wireButton(POOL_IDS.add, () => {
        const input = $(POOL_IDS.input);
        const text = input ? String(input.value || '') : '';
        const add = poolParseLines(text);
        if (!add.length) {
          poolSetStatus('Не нашёл строк со ссылками.', true);
          return;
        }
        // Merge into state (explicit tag -> update existing, auto tag -> keep unique)
        const byTag = new Map();
        _poolEntries.forEach((e) => {
          const t = String((e && e.tag) || '').trim();
          if (t) byTag.set(t, { tag: t, url: String((e && e.url) || '') });
        });

        const used = new Set(Array.from(byTag.keys()));
        add.forEach((e, idx) => {
          let t = poolSanitizeTag(e && e.tag);
          const url = String((e && e.url) || '').trim();
          const explicitTag = !!(e && e.explicitTag);
          if (!t) t = poolSuggestTagFromUrl(url, idx + 1);

          if (!explicitTag && used.has(t)) {
            t = poolEnsureUniqueTag(t, used);
          }

          used.add(t);
          byTag.set(t, { tag: t, url });
        });

        _poolEntries = Array.from(byTag.values());
        poolRenderTable();
        poolSetStatus(`Добавлено/обновлено: ${add.length}. Итог строк: ${_poolEntries.length}.`, false);

        try {
          if (input) {
            input.focus();
            input.setSelectionRange(input.value.length, input.value.length);
          }
        } catch (e) {}
      });

      wireButton(POOL_IDS.save, poolSave);
      try { poolSyncUiState(); } catch (e) {}

      // Esc closes modal
      document.addEventListener('keydown', (e) => {
        if (!e) return;
        if (e.key !== 'Escape') return;
        try {
          const m = $(POOL_IDS.modal);
          if (m && !m.classList.contains('hidden')) poolClose();
        } catch (e2) {}
      });

      if (modal.dataset) modal.dataset.xkWired = '1';
    }

    // --- Xray subscriptions (auto-updated generated outbounds) ---

    const SUB_IDS = {
      open: 'outbounds-subscriptions-btn',
      modal: 'outbounds-subscriptions-modal',
      close: 'outbounds-subscriptions-close-btn',
      form: 'outbounds-subscriptions-form',
      id: 'outbounds-subscriptions-id',
      name: 'outbounds-subscriptions-name',
      nameNote: 'outbounds-subscriptions-name-note',
      tag: 'outbounds-subscriptions-tag',
      tagNote: 'outbounds-subscriptions-tag-note',
      url: 'outbounds-subscriptions-url',
      urlNote: 'outbounds-subscriptions-url-note',
      nameFilter: 'outbounds-subscriptions-name-filter',
      nameFilterNote: 'outbounds-subscriptions-name-filter-note',
      typeFilter: 'outbounds-subscriptions-type-filter',
      typeFilterNote: 'outbounds-subscriptions-type-filter-note',
      transportFilter: 'outbounds-subscriptions-transport-filter',
      transportFilterNote: 'outbounds-subscriptions-transport-filter-note',
      requestProfileMode: 'outbounds-subscriptions-request-profile-mode',
      requestHwid: 'outbounds-subscriptions-request-hwid',
      requestUserAgent: 'outbounds-subscriptions-request-user-agent',
      requestDeviceOs: 'outbounds-subscriptions-request-device-os',
      requestOsVersion: 'outbounds-subscriptions-request-os-version',
      requestDeviceModel: 'outbounds-subscriptions-request-device-model',
      requestProfileReset: 'outbounds-subscriptions-request-profile-reset',
      requestProfileHelp: 'outbounds-subscriptions-request-profile-help',
      requestProfileHelpModal: 'outbounds-subscriptions-request-profile-help-modal',
      requestProfileHelpClose: 'outbounds-subscriptions-request-profile-help-close',
      requestProfileHelpDone: 'outbounds-subscriptions-request-profile-help-done',
      requestProfileStatus: 'outbounds-subscriptions-request-profile-status',
      hotApply: 'outbounds-subscriptions-hot-apply',
      hotApplyStatus: 'outbounds-subscriptions-hot-apply-status',
      hotApplyHelp: 'outbounds-subscriptions-hot-apply-help',
      hotApplyHelpModal: 'outbounds-subscriptions-hot-apply-help-modal',
      hotApplyHelpClose: 'outbounds-subscriptions-hot-apply-help-close',
      hotApplyHelpDone: 'outbounds-subscriptions-hot-apply-help-done',
      routingMode: 'outbounds-subscriptions-routing-mode',
      routingAutoRule: 'outbounds-subscriptions-routing-auto-rule',
      poolWarning: 'outbounds-subscriptions-pool-warning',
      sockoptMark: 'outbounds-subscriptions-entware-mark-btn',
      routingBalancers: 'outbounds-subscriptions-routing-balancers',
      routingBalancersNote: 'outbounds-subscriptions-routing-balancers-note',
      excludedKeys: 'outbounds-subscriptions-excluded-keys',
      interval: 'outbounds-subscriptions-interval',
      intervalNote: 'outbounds-subscriptions-interval-note',
      intervalApply: 'outbounds-subscriptions-interval-apply-btn',
      enabled: 'outbounds-subscriptions-enabled',
      ping: 'outbounds-subscriptions-ping',
      refreshNow: 'outbounds-subscriptions-refresh-now',
      save: 'outbounds-subscriptions-save-btn',
      reset: 'outbounds-subscriptions-reset-btn',
      preview: 'outbounds-subscriptions-preview-btn',
      importRouting: 'outbounds-subscriptions-import-routing',
      refreshDue: 'outbounds-subscriptions-refresh-due-btn',
      refreshDueCount: 'outbounds-subscriptions-refresh-due-count',
      mode: 'outbounds-subscriptions-mode',
      align: 'outbounds-subscriptions-align-btn',
      master: 'outbounds-subscriptions-master',
      masterWrap: 'outbounds-subscriptions-master-wrap',
      masterLabel: 'outbounds-subscriptions-master-label',
      pausedBanner: 'outbounds-subscriptions-paused-banner',
      deleteAll: 'outbounds-subscriptions-delete-all-btn',
      tbody: 'outbounds-subscriptions-tbody',
      empty: 'outbounds-subscriptions-empty',
      status: 'outbounds-subscriptions-status',
      summary: 'outbounds-subscriptions-summary',
      nodesPanel: 'outbounds-subscriptions-nodes-panel',
      nodesCaption: 'outbounds-subscriptions-nodes-caption',
      nodesTitle: 'outbounds-subscriptions-nodes-title',
      nodesAll: 'outbounds-subscriptions-nodes-all',
      nodesSummary: 'outbounds-subscriptions-nodes-summary',
      nodesProbeMode: 'outbounds-subscriptions-nodes-probe-mode',
      nodesPingAll: 'outbounds-subscriptions-nodes-pingall',
      nodesShowHidden: 'outbounds-subscriptions-nodes-show-hidden',
      nodesList: 'outbounds-subscriptions-nodes-list',
      nodesEmpty: 'outbounds-subscriptions-nodes-empty',
    };

    let _subscriptions = [];
    let _subscriptionsPaused = false;
    let _subscriptionsPausedTs = 0;
    let _subscriptionsSwitchBusy = false;
    let _subscriptionHotApplyEnabled = false;
    let _subscriptionHotApplyBusy = false;
    let _subscriptionRoutingBalancers = [];
    let _subscriptionEditId = '';
    let _subscriptionNodePingState = Object.create(null);
    let _subscriptionPingAllBusy = false;
    let _subscriptionProbeMode = 'tcp';
    let _subscriptionPreview = null;
    let _subscriptionShowHidden = false;
    let _subscriptionBaseline = null;
    // Настройки окна, перенесённые с только что сохранённой подписки на
    // следующую: живут до закрытия окна или кнопки «Очистить форму».
    let _subscriptionCarriedSettings = false;
    let _subscriptionPreviewBusy = false;
    let _subscriptionSaveBusy = false;
    let _subscriptionSuspended = false;
    let _subscriptionDetectedProfile = {
      mode: 'auto', hwid: '', user_agent: '', device_os: '', os_version: '', device_model: '',
    };
    const SUB_DEFAULT_INTERVAL_HOURS = 24;
    const SUB_TAG_PREFIX_MAX_LEN = 64;
    const SUB_RESERVED_TAGS = new Set([
      'direct',
      'block',
      'dns',
      'freedom',
      'blackhole',
      'reject',
      'bypass',
      'api',
      'xray-api',
      'metrics',
    ]);

    function subsFindById(subId) {
      const target = subsCleanId(subId);
      if (!target) return null;
      return _subscriptions.find((item) => subsCleanId(item && item.id) === target) || null;
    }

    function subsCleanId(value) {
      let raw = String(value || '').trim().toLowerCase();
      raw = raw.replace(/[^a-z0-9_.-]+/g, '-');
      raw = raw.replace(/-{2,}/g, '-').replace(/^[-._]+|[-._]+$/g, '');
      if (!raw) raw = 'sub';
      if (/^\d/.test(raw)) raw = 'sub-' + raw;
      return raw.slice(0, 40).replace(/^[-._]+|[-._]+$/g, '') || 'sub';
    }

    function subsUniqueId(base, existing) {
      const used = new Set((Array.isArray(existing) ? existing : []).map((item) => String(item || '')));
      const candidate = subsCleanId(base);
      if (!used.has(candidate)) return candidate;
      const root = candidate.slice(0, 34).replace(/^[-._]+|[-._]+$/g, '') || 'sub';
      let idx = 2;
      while (true) {
        const nextId = `${root}-${idx}`;
        if (!used.has(nextId)) return nextId;
        idx += 1;
      }
    }

    function subsDefaultIdFromUrl(url) {
      try {
        const parsed = new URL(String(url || '').trim());
        return subsCleanId(parsed.hostname || 'subscription');
      } catch (e) {}
      return subsCleanId('subscription');
    }

    function subsCleanTagPrefix(value, fallback) {
      let raw = String(value || '').trim();
      if (!raw) raw = String(fallback || '').trim();
      raw = raw.replace(/\s+/g, '_');
      raw = raw.replace(/[^A-Za-z0-9_.:-]+/g, '_');
      raw = raw.replace(/^[_.:-]+|[_.:-]+$/g, '');
      if (!raw) raw = String(fallback || 'sub').trim() || 'sub';
      if (SUB_RESERVED_TAGS.has(raw.toLowerCase())) raw += '_sub';
      return raw.slice(0, SUB_TAG_PREFIX_MAX_LEN).replace(/^[_.:-]+|[_.:-]+$/g, '') || 'sub';
    }

    function subsUniqueTagPrefix(base) {
      const used = new Set(
        (_subscriptions || [])
          .map((item) => String((item && (item.tag || item.id)) || '').trim())
          .filter(Boolean)
      );
      const candidate = subsCleanTagPrefix(base || 'sub-copy', 'sub-copy');
      if (!used.has(candidate)) return candidate;
      const root = candidate.slice(0, Math.max(1, SUB_TAG_PREFIX_MAX_LEN - 4)).replace(/^[_.:-]+|[_.:-]+$/g, '') || 'sub';
      let idx = 2;
      while (idx < 1000) {
        const next = subsCleanTagPrefix(`${root}-${idx}`, root);
        if (!used.has(next)) return next;
        idx += 1;
      }
      return subsCleanTagPrefix(`${root}-${Date.now()}`, root);
    }

    function subsNormalizeBalancerTags(value) {
      const items = Array.isArray(value) ? value : [];
      const known = new Set((_subscriptionRoutingBalancers || []).map((item) => String(item && item.tag || '').trim()).filter(Boolean));
      const seen = new Set();
      return items
        .map((item) => String(item || '').trim())
        .filter((tag) => !!tag && known.has(tag) && !seen.has(tag) && seen.add(tag));
    }

    function subsHasManualStrategyBalancers() {
      return (_subscriptionRoutingBalancers || []).some((item) => {
        if (!item || item.auto_managed) return false;
        const strategy = String(item.strategy_type || '').trim().toLowerCase();
        return strategy === 'leastping' || strategy === 'leastload';
      });
    }

    function subsSuggestedAutoRuleDefault() {
      return !subsHasManualStrategyBalancers();
    }

    const SUB_ROUTING_MODE_SUBSCRIPTION_ONLY = 'subscription-only';

    function subsRoutingModeTooltip(autoRuleEnabled) {
      if (!autoRuleEnabled) {
        return '«Применение» настраивает только служебный пул. Включи «Пул», чтобы выбрать режим.';
      }
      return 'Как подписка уживается с твоим основным сервером\nРядом с моим сервером: ничего твоего не трогаем. Остальной трафик идёт через самый быстрый узел, и твой сервер vless-reality тоже участвует в выборе. Сайты, которые ты сам направил на свой сервер, так и ходят через него. Выбирай, если сомневаешься.\nМои правила — через пул: правила «сайт → мой сервер» тоже переводятся на самый быстрый узел. Правила со своим ruleTag не трогаются. Вернёшь «Рядом с моим сервером» — правила вернутся как были.\nТолько подписка: твой сервер больше не нужен — весь проксируемый трафик, в том числе по твоим правилам, идёт только через узлы подписки. Правила на direct, block и dns остаются. Выйдешь из режима — убранные серверы и правила вернутся на место; то, что ты за это время поправил сам, панель не затрёт и скажет об этом.';
    }

    // «Пул» — это leastPing-балансировщик: без замера ему не по чему выбирать,
    // и Xray уводит трафик в fallbackTag (direct). Поэтому при включённом
    // «Пуле» «Замер» держится включённым. Старую сохранённую пару
    // «Пул без замера» не чиним молча — показываем предупреждение.
    function subsPingLocked(formState) {
      return !!(formState && formState.routing_auto_rule && formState.ping_enabled);
    }

    function subsPoolWithoutPing(formState) {
      return !!(formState && formState.routing_auto_rule && !formState.ping_enabled);
    }

    function subsSelectedBalancerTags() {
      const root = $(SUB_IDS.routingBalancers);
      if (!root || !root.querySelectorAll) return [];
      const values = Array.from(root.querySelectorAll('input[type="checkbox"][data-balancer-tag]:checked'))
        .map((input) => String(input && input.getAttribute('data-balancer-tag') || '').trim());
      return subsNormalizeBalancerTags(values);
    }

    function subsSetSelectedBalancerTags(value) {
      const selected = new Set(subsNormalizeBalancerTags(value));
      const root = $(SUB_IDS.routingBalancers);
      if (!root || !root.querySelectorAll) return;
      Array.from(root.querySelectorAll('input[type="checkbox"][data-balancer-tag]')).forEach((input) => {
        const tag = String(input && input.getAttribute('data-balancer-tag') || '').trim();
        try { input.checked = selected.has(tag); } catch (e) {}
      });
    }

    function subsRenderRoutingBalancersLegacy__unused(selectedTags) {
      const root = $(SUB_IDS.routingBalancers);
      const note = $(SUB_IDS.routingBalancersNote);
      if (!root) return;
      const selected = new Set(subsNormalizeBalancerTags(selectedTags));
      const items = Array.isArray(_subscriptionRoutingBalancers) ? _subscriptionRoutingBalancers.slice() : [];
      if (!items.length) {
        root.innerHTML = '<div class="xk-sub-balancers-empty">В routing.balancers пока нет готовых selector-пулов. Можно оставить только общий leastPing pool.</div>';
        if (note) {
          note.textContent = 'Чекбоксы появятся, когда в 05_routing.json будут настроены balancers[].tag.';
          note.hidden = false;
        }
        return;
      }
      root.innerHTML = items.map((item) => {
        const tag = String(item && item.tag || '').trim();
        const strategy = String(item && item.strategy_type || '').trim();
        const fallback = String(item && item.fallback_tag || '').trim();
        const selectorCount = Number(item && item.selector_count || 0);
        const autoManaged = !!(item && item.auto_managed);
        const title = [
          strategy ? `strategy: ${strategy}` : '',
          fallback ? `fallback: ${fallback}` : '',
          selectorCount > 0 ? `selector: ${selectorCount}` : 'selector пуст',
        ].filter(Boolean).join(' · ');
        const meta = [
          strategy || 'balancer',
          fallback ? `fallback ${fallback}` : '',
          selectorCount > 0 ? `${selectorCount} selector` : '',
          autoManaged ? 'auto pool' : '',
        ].filter(Boolean).join(' · ');
        return `
          <label class="xk-sub-check xk-sub-balancer-check" title="${escapeHtml(title)}" data-tooltip="${escapeHtml(title)}">
            <input type="checkbox" data-balancer-tag="${escapeHtml(tag)}" ${selected.has(tag) ? 'checked' : ''}>
            <span class="xk-sub-balancer-copy">
              <span class="xk-sub-balancer-tag">${escapeHtml(tag)}</span>
              <span class="xk-sub-balancer-meta">${escapeHtml(meta)}</span>
            </span>
          </label>
        `;
      }).join('');
      if (note) {
        note.textContent = 'Отметь balancer-ы, в чьи selector-ы нужно автоматически добавлять tag prefix этой подписки. Xray читает selector по префиксу: "sub" найдёт generated tags вида "sub--node".';
        note.hidden = false;
      }
    }

    function subsApplySubscriptionCopy(formState) {
      const state = (formState && typeof formState === 'object') ? formState : subsReadFormState();
      const setCheckCopy = (id, text, labelTooltip, multiline) => {
        const input = $(id);
        const label = input && input.closest ? input.closest('label') : null;
        if (label) {
          try { label.setAttribute('data-tooltip', labelTooltip); } catch (e) {}
          if (multiline) label.setAttribute('data-tooltip-multiline', '');
          else label.removeAttribute('data-tooltip-multiline');
          try { label.setAttribute('aria-label', text); } catch (e1) {}
        }
        if (input) {
          try { input.setAttribute('aria-label', text); } catch (e2a) {}
          input.removeAttribute('title');
          input.removeAttribute('data-tooltip');
          input.removeAttribute('data-tooltip-multiline');
        }
      };
      const setTooltipPlacement = (id, placement) => {
        const input = $(id);
        if (input) {
          if (input.hasAttribute('data-tooltip')) input.setAttribute('data-tooltip-placement', placement);
          else input.removeAttribute('data-tooltip-placement');
          const label = input.closest ? input.closest('label') : null;
          if (label) {
            if (label.hasAttribute('data-tooltip')) label.setAttribute('data-tooltip-placement', placement);
            else label.removeAttribute('data-tooltip-placement');
          }
        }
      };
      setCheckCopy(
        SUB_IDS.enabled,
        '\u0410\u0432\u0442\u043e',
        '\u0412\u043a\u043b\u044e\u0447\u0438\u0442\u044c \u043f\u043b\u0430\u043d\u043e\u0432\u043e\u0435 \u0430\u0432\u0442\u043e\u043e\u0431\u043d\u043e\u0432\u043b\u0435\u043d\u0438\u0435 \u044d\u0442\u043e\u0439 \u043f\u043e\u0434\u043f\u0438\u0441\u043a\u0438.'
      );

      const pingTooltip = subsPingLocked(state)
        ? 'Фоновая проверка скорости узлов\nXray сам, раз в заданный интервал, проверяет задержку каждого узла этой подписки.\nНужно, чтобы балансировщики (служебный пул и отмеченные ниже) выбирали самый быстрый узел. Без замеров им не по чему выбирать.\nВыключить можно, если узлы подписки используются только напрямую по тегу. На кнопку «Пинг всех узлов» это не влияет.\nСейчас включён «Пул» — без замера он не работает, поэтому «Замер» выключить нельзя.'
        : 'Фоновая проверка скорости узлов\nXray сам, раз в заданный интервал, проверяет задержку каждого узла этой подписки.\nНужно, чтобы балансировщики (служебный пул и отмеченные ниже) выбирали самый быстрый узел. Без замеров им не по чему выбирать.\nВыключить можно, если узлы подписки используются только напрямую по тегу. На кнопку «Пинг всех узлов» это не влияет.';
      setCheckCopy(SUB_IDS.ping, 'Замер', pingTooltip, true);
      setCheckCopy(
        SUB_IDS.refreshNow,
        '\u041e\u0431\u043d\u043e\u0432\u0438\u0442\u044c',
        '\u041f\u043e\u0441\u043b\u0435 \u0441\u043e\u0445\u0440\u0430\u043d\u0435\u043d\u0438\u044f \u0441\u0440\u0430\u0437\u0443 \u0441\u043a\u0430\u0447\u0430\u0442\u044c \u043f\u043e\u0434\u043f\u0438\u0441\u043a\u0443 \u0438 \u0441\u043e\u0437\u0434\u0430\u0442\u044c \u0444\u0440\u0430\u0433\u043c\u0435\u043d\u0442.'
      );
      setCheckCopy(SUB_IDS.routingAutoRule, 'Пул', 'Пускать трафик через самый быстрый узел\nУзлы подписки попадают в общий служебный балансировщик proxy, а панель держит правило, по которому трафик клиентов роутера (redirect/tproxy) идёт через этот балансировщик.\nXray сам выбирает узел с наименьшей задержкой, а если живых узлов нет, пускает трафик напрямую.\nВыключи, если подписка нужна только в других балансировщиках, отмеченных ниже.\nРаботает только вместе с «Замером»: при включении «Пула» он включается сам.', true);
      setTooltipPlacement(SUB_IDS.enabled, 'bottom');
      setTooltipPlacement(SUB_IDS.ping, 'bottom');
      setTooltipPlacement(SUB_IDS.refreshNow, 'bottom');
      setTooltipPlacement(SUB_IDS.routingAutoRule, 'bottom');
      setTooltipPlacement(SUB_IDS.routingMode, 'bottom');

      const routingModeLabel = document.querySelector(`label[for="${SUB_IDS.routingMode}"]`);
      if (routingModeLabel) {
        const caption = routingModeLabel.querySelector ? routingModeLabel.querySelector('.xk-sub-inline-label') : null;
        if (caption) caption.textContent = '\u041f\u0440\u0438\u043c\u0435\u043d\u0435\u043d\u0438\u0435';
        const tooltip = subsRoutingModeTooltip(state.routing_auto_rule);
        // Keep the explanation attached only to the select.  Attaching it to
        // the wrapping label makes the same tooltip appear while hovering the
        // whole row, not just the control it describes.
        try { routingModeLabel.removeAttribute('data-tooltip'); } catch (e4) {}
        try { routingModeLabel.removeAttribute('data-tooltip-multiline'); } catch (e4b) {}
        try { routingModeLabel.removeAttribute('data-tooltip-placement'); } catch (e4a) {}
        const select = $(SUB_IDS.routingMode);
        if (select) {
          try { select.setAttribute('data-tooltip', tooltip); } catch (e5) {}
          try { select.setAttribute('title', tooltip); } catch (e6) {}
        }
      }

      const balancersHead = document.querySelector('.xk-sub-balancers-head .xk-pool-fieldlabel');
      if (balancersHead) balancersHead.textContent = 'Найденные балансировщики';

      const balancersRoot = $(SUB_IDS.routingBalancers);
      if (balancersRoot && balancersRoot.querySelectorAll) {
        Array.from(balancersRoot.querySelectorAll('.xk-sub-balancer-meta')).forEach((node) => {
          const text = String(node && node.textContent ? node.textContent : '').trim();
          if (text && text.indexOf('auto pool') >= 0) {
            node.textContent = text.replace('auto pool', 'служебный пул');
          }
        });
        const empty = balancersRoot.querySelector('.xk-sub-balancers-empty');
        if (empty) {
          empty.textContent = 'В 05_routing.json балансировщиков пока нет. Можно обойтись служебным пулом — переключатель «Пул» выше.';
        }
      }
    }

    function subsRenderRoutingBalancers(selectedTags) {
      const root = $(SUB_IDS.routingBalancers);
      const note = $(SUB_IDS.routingBalancersNote);
      if (!root) return;
      const selected = new Set(subsNormalizeBalancerTags(selectedTags));
      const items = Array.isArray(_subscriptionRoutingBalancers) ? _subscriptionRoutingBalancers.slice() : [];
      if (!items.length) {
        root.innerHTML = '<div class="xk-sub-balancers-empty">В 05_routing.json балансировщиков пока нет. Можно обойтись служебным пулом — переключатель «Пул» выше.</div>';
        if (note) {
          note.textContent = 'Здесь появятся балансировщики из 05_routing.json, когда они будут настроены.';
          note.hidden = false;
        }
        try { subsApplySubscriptionCopy(); } catch (e0) {}
        return;
      }
      root.innerHTML = items.map((item) => {
        const tag = String(item && item.tag || '').trim();
        const strategy = String(item && item.strategy_type || '').trim();
        const fallback = String(item && item.fallback_tag || '').trim();
        const selectorCount = Number(item && item.selector_count || 0);
        const autoManaged = !!(item && item.auto_managed);
        const title = [
          strategy ? `Стратегия: ${strategy}` : '',
          fallback ? `запасной выход: ${fallback}` : '',
          selectorCount > 0 ? `префиксов в selector: ${selectorCount}` : 'selector пуст',
        ].filter(Boolean).join(' · ');
        const meta = [
          strategy || 'балансировщик',
          fallback ? `запасной ${fallback}` : '',
          selectorCount > 0 ? `префиксов: ${selectorCount}` : '',
          autoManaged ? 'служебный пул' : '',
        ].filter(Boolean).join(' · ');
        return `
          <label class="xk-sub-check xk-sub-balancer-check" title="${escapeHtml(title)}" data-tooltip="${escapeHtml(title)}">
            <input type="checkbox" data-balancer-tag="${escapeHtml(tag)}" ${selected.has(tag) ? 'checked' : ''}>
            <span class="xk-sub-balancer-copy">
              <span class="xk-sub-balancer-tag">${escapeHtml(tag)}</span>
              <span class="xk-sub-balancer-meta">${escapeHtml(meta)}</span>
            </span>
          </label>
        `;
      }).join('');
      if (note) {
        note.textContent = 'Отметь балансировщики, в которые нужно добавить узлы этой подписки. Панель только допишет её префикс в их selector — узлы, которые там уже есть, останутся.';
        note.hidden = false;
      }
      try { subsApplySubscriptionCopy(); } catch (e1) {}
    }

    function subsReadFormState() {
      return {
        id: String(($(SUB_IDS.id) && $(SUB_IDS.id).value) || _subscriptionEditId || '').trim(),
        name: String(($(SUB_IDS.name) && $(SUB_IDS.name).value) || '').trim(),
        tag: String(($(SUB_IDS.tag) && $(SUB_IDS.tag).value) || '').trim(),
        url: normalizeHappDeepLink(String(($(SUB_IDS.url) && $(SUB_IDS.url).value) || '').trim()),
        name_filter: String(($(SUB_IDS.nameFilter) && $(SUB_IDS.nameFilter).value) || '').trim(),
        type_filter: String(($(SUB_IDS.typeFilter) && $(SUB_IDS.typeFilter).value) || '').trim(),
        transport_filter: String(($(SUB_IDS.transportFilter) && $(SUB_IDS.transportFilter).value) || '').trim(),
        request_profile: subsReadRequestProfile(),
        routing_mode: String(($(SUB_IDS.routingMode) && $(SUB_IDS.routingMode).value) || 'safe-fallback').trim() || 'safe-fallback',
        routing_auto_rule: !!($(SUB_IDS.routingAutoRule) && $(SUB_IDS.routingAutoRule).checked),
        sockopt_mark_255: isEntwareMarkEnabled(SUB_IDS.sockoptMark),
        routing_balancer_tags: subsSelectedBalancerTags(),
        excluded_node_keys: subsGetExcludedKeysValue().slice().sort(),
        schedule_mode: String(document.getElementById('outbounds-subscriptions-schedule-mode')?.value || 'interval'),
        cron_expression: String(document.getElementById('outbounds-subscriptions-cron')?.value || '').trim(),
        interval_raw: String(($(SUB_IDS.interval) && $(SUB_IDS.interval).value) || '').trim(),
        enabled: !!($(SUB_IDS.enabled) && $(SUB_IDS.enabled).checked),
        ping_enabled: !!($(SUB_IDS.ping) && $(SUB_IDS.ping).checked),
      };
    }

    function subsNormalizeRequestProfile(raw) {
      const source = raw && typeof raw === 'object' ? raw : {};
      const rawMode = String(source.mode || 'auto').trim().toLowerCase();
      const mode = ['auto', 'custom', 'disabled'].includes(rawMode) ? rawMode : 'auto';
      return {
        mode,
        hwid: String(source.hwid || '').trim(),
        user_agent: String(source.user_agent || '').trim(),
        device_os: String(source.device_os || '').trim(),
        os_version: String(source.os_version || '').trim(),
        device_model: String(source.device_model || '').trim(),
      };
    }

    function subsReadRequestProfile() {
      const modeInput = $(SUB_IDS.requestProfileMode);
      const modeRoot = modeInput && modeInput.parentElement;
      const mode = String((modeRoot && modeRoot.dataset.requestProfileMode) || (modeInput && modeInput.value) || 'auto');
      if (mode !== 'custom') return subsNormalizeRequestProfile({ mode });
      return subsNormalizeRequestProfile({
        mode,
        hwid: String(($(SUB_IDS.requestHwid) && $(SUB_IDS.requestHwid).value) || ''),
        user_agent: String(($(SUB_IDS.requestUserAgent) && $(SUB_IDS.requestUserAgent).value) || ''),
        device_os: String(($(SUB_IDS.requestDeviceOs) && $(SUB_IDS.requestDeviceOs).value) || ''),
        os_version: String(($(SUB_IDS.requestOsVersion) && $(SUB_IDS.requestOsVersion).value) || ''),
        device_model: String(($(SUB_IDS.requestDeviceModel) && $(SUB_IDS.requestDeviceModel).value) || ''),
      });
    }

    function subsWriteRequestProfile(raw) {
      const profile = subsNormalizeRequestProfile(raw);
      const display = profile.mode === 'auto'
        ? subsNormalizeRequestProfile(Object.assign({}, _subscriptionDetectedProfile, { mode: 'auto' }))
        : profile;
      try {
        const modeInput = $(SUB_IDS.requestProfileMode);
        const modeRoot = modeInput && modeInput.parentElement;
        if (modeRoot) modeRoot.dataset.requestProfileMode = profile.mode;
        if (modeInput) modeInput.value = profile.mode;
      } catch (e) {}
      const values = {
        [SUB_IDS.requestHwid]: display.hwid,
        [SUB_IDS.requestUserAgent]: display.user_agent,
        [SUB_IDS.requestDeviceOs]: display.device_os,
        [SUB_IDS.requestOsVersion]: display.os_version,
        [SUB_IDS.requestDeviceModel]: display.device_model,
      };
      Object.keys(values).forEach((id) => {
        try { $(id).value = values[id]; } catch (e) {}
      });
      subsSyncRequestProfileControls(profile);
    }

    function subsSelectRequestProfileMode(rawMode) {
      const nextMode = subsNormalizeRequestProfile({ mode: rawMode }).mode;
      const current = subsReadRequestProfile();
      if (nextMode === 'custom' && current.mode !== 'custom') {
        subsWriteRequestProfile(Object.assign({}, _subscriptionDetectedProfile, { mode: 'custom' }));
      } else {
        try {
          const modeInput = $(SUB_IDS.requestProfileMode);
          const modeRoot = modeInput && modeInput.parentElement;
          if (modeRoot) modeRoot.dataset.requestProfileMode = nextMode;
          if (modeInput) modeInput.value = nextMode;
        } catch (e) {}
      }
      subsClearPreview(true);
      subsSyncSubscriptionFormState();
    }

    function subsSyncRequestProfileControls(profileValue) {
      const profile = subsNormalizeRequestProfile(profileValue || subsReadRequestProfile());
      const custom = profile.mode === 'custom';
      const fields = [
        SUB_IDS.requestHwid, SUB_IDS.requestUserAgent, SUB_IDS.requestDeviceOs,
        SUB_IDS.requestOsVersion, SUB_IDS.requestDeviceModel,
      ];
      fields.forEach((id) => {
        const el = $(id);
        if (!el) return;
        el.disabled = !custom;
        el.readOnly = !custom;
      });
      const reset = $(SUB_IDS.requestProfileReset);
      if (reset) reset.disabled = !custom;
      const status = $(SUB_IDS.requestProfileStatus);
      if (status) {
        const saved = subsFindById(String(_subscriptionEditId || ''));
        const previewMode = String((_subscriptionPreview && _subscriptionPreview.fetchMode) || '').trim();
        const lastMode = previewMode || String((saved && saved.last_fetch_mode) || '').trim();
        let text = profile.mode === 'auto'
          ? 'Сначала обычный запрос; профиль роутера отправится только при HWID-блокировке.'
          : (profile.mode === 'custom'
            ? 'Эти значения отправляются при каждом скачивании подписки.'
            : 'Заголовки устройства и автоматический HWID fallback отключены.');
        if (lastMode) text += ` Последний запрос: ${lastMode}.`;
        status.textContent = text;
      }
      const modeRoot = $(SUB_IDS.requestProfileMode) && $(SUB_IDS.requestProfileMode).parentElement;
      if (modeRoot && modeRoot.querySelectorAll) {
        Array.from(modeRoot.querySelectorAll('[data-request-profile-mode]')).forEach((button) => {
          const active = String(button.getAttribute('data-request-profile-mode') || '') === profile.mode;
          button.classList.toggle('is-active', active);
          button.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
      }
    }

    async function subsLoadDetectedRequestProfile() {
      try {
        const res = await fetch('/api/xray/subscriptions/request-profile', { cache: 'no-store' });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data || data.ok === false) return false;
        _subscriptionDetectedProfile = subsNormalizeRequestProfile(data.profile);
        const current = subsReadRequestProfile();
        if (current.mode === 'auto') subsWriteRequestProfile(Object.assign({}, _subscriptionDetectedProfile, { mode: 'auto' }));
        return true;
      } catch (e) {
        return false;
      }
    }

    function normalizeHappDeepLink(value) {
      const text = String(value || '').trim();
      return text.replace(/^happ\\*:(?:\\?\/){2}/i, 'happ://');
    }

    function subsResolveDraftDefaults(formState) {
      const state = (formState && typeof formState === 'object') ? formState : subsReadFormState();
      const rawId = String(state.id || '').trim();
      let subId = '';
      let existing = null;
      if (rawId) {
        subId = subsCleanId(rawId);
        existing = subsFindById(subId);
      } else {
        const existingIds = _subscriptions.map((item) => String(item && item.id || '')).filter(Boolean);
        subId = subsUniqueId(state.tag || state.name || subsDefaultIdFromUrl(state.url), existingIds);
      }
      const base = existing && typeof existing === 'object' ? existing : {};
      const tag = subsCleanTagPrefix(state.tag || base.tag || subId, subId);
      const name = String(state.name || base.name || tag).trim() || tag;
      return {
        subId,
        tag,
        name,
        base,
        existing,
        keepsSavedName: !state.name && !!String(base.name || '').trim(),
        keepsSavedTag: !state.tag && !!String(base.tag || '').trim(),
        normalizesTag: !!state.tag && String(state.tag || '').trim() !== tag,
      };
    }

    function subsDraftSnapshot(formState) {
      const state = (formState && typeof formState === 'object') ? formState : subsReadFormState();
      return {
        id: String(state.id || '').trim(),
        name: String(state.name || '').trim(),
        tag: String(state.tag || '').trim(),
        url: String(state.url || '').trim(),
        name_filter: String(state.name_filter || '').trim(),
        type_filter: String(state.type_filter || '').trim(),
        transport_filter: String(state.transport_filter || '').trim(),
        request_profile: subsNormalizeRequestProfile(state.request_profile),
        routing_mode: String(state.routing_mode || 'safe-fallback').trim() || 'safe-fallback',
        routing_auto_rule: !!state.routing_auto_rule,
        sockopt_mark_255: !!state.sockopt_mark_255,
        routing_balancer_tags: subsNormalizeBalancerTags(state.routing_balancer_tags),
        excluded_node_keys: (Array.isArray(state.excluded_node_keys) ? state.excluded_node_keys : []).map((item) => String(item || '').trim()).filter(Boolean).sort(),
        schedule_mode: String(state.schedule_mode || 'interval'),
        cron_expression: String(state.cron_expression || '').trim(),
        interval_raw: String(state.interval_raw || '').trim(),
        enabled: !!state.enabled,
        ping_enabled: !!state.ping_enabled,
        preview_active: !!_subscriptionPreview,
      };
    }

    function subsCaptureBaseline(formState) {
      _subscriptionBaseline = subsDraftSnapshot(formState);
      return _subscriptionBaseline;
    }

    function subsHasDirtyDraft(formState) {
      if (!_subscriptionBaseline) return false;
      return JSON.stringify(subsDraftSnapshot(formState)) !== JSON.stringify(_subscriptionBaseline);
    }

    function subsHasProtectedDirtyDraft(formState) {
      if (!_subscriptionBaseline) return false;
      const current = subsDraftSnapshot(formState);
      if (JSON.stringify(current) === JSON.stringify(_subscriptionBaseline)) return false;
      if (current.preview_active) return true;
      if (String(current.id || _subscriptionBaseline.id || '').trim()) return true;

      const changedKeys = Object.keys(current).filter((key) => {
        return JSON.stringify(current[key]) !== JSON.stringify(_subscriptionBaseline[key]);
      });
      return changedKeys.some((key) => key !== 'url');
    }

    function subsSetFieldInvalid(inputId, invalid) {
      const el = $(inputId);
      if (!el) return;
      try { el.classList.toggle('is-invalid', !!invalid); } catch (e) {}
      try { el.setAttribute('aria-invalid', invalid ? 'true' : 'false'); } catch (e2) {}
      try {
        const noteId = {
          [SUB_IDS.url]: SUB_IDS.urlNote,
          [SUB_IDS.interval]: SUB_IDS.intervalNote,
          [SUB_IDS.nameFilter]: SUB_IDS.nameFilterNote,
          [SUB_IDS.typeFilter]: SUB_IDS.typeFilterNote,
          [SUB_IDS.transportFilter]: SUB_IDS.transportFilterNote,
        }[inputId];
        if (noteId) $(noteId).setAttribute('role', invalid ? 'alert' : 'status');
      } catch (e3) {}
    }

    function subsSetFieldNote(noteId, message, kind) {
      const el = $(noteId);
      if (!el) return;
      const text = String(message || '').trim();
      const tone = String(kind || '').trim().toLowerCase();
      try { el.textContent = text; } catch (e) {}
      try { el.hidden = !text; } catch (e2) {}
      try {
        el.classList.toggle('is-error', tone === 'error');
        el.classList.toggle('is-auto', tone === 'auto');
        el.classList.toggle('is-info', tone === 'info');
      } catch (e3) {}
    }

    let _subscriptionFilterResult = null;
    let _subscriptionFilterTimer = null;
    let _subscriptionFilterController = null;
    let _subscriptionFilterGeneration = 0;
    let _subscriptionScheduleTimer = null;
    let _subscriptionScheduleGeneration = 0;
    let _subscriptionScheduleError = '';
    let _subscriptionCustomCron = '';
    let _subscriptionLastScheduleKind = 'daily';
    let _subscriptionRouterTimezone = '';
    let _subscriptionLoadGeneration = 0;

    function subsValidateRegex(raw, label) {
      // Python re is authoritative. JavaScript rejects valid Python constructs
      // such as inline flags and named groups, and differs on Unicode boundaries.
      const text = String(raw || '').trim();
      if (!text) return '';
      const result = _subscriptionFilterResult;
      return result && result.error && result.filters.includes(text) && (!result.error.includes('Некорректный regex для') || result.error.includes(label))
        ? result.error : '';
    }

    function subsWriteSchedule(sub) {
      const mode = document.getElementById('outbounds-subscriptions-schedule-mode');
      const cron = document.getElementById('outbounds-subscriptions-cron');
      if (mode) mode.value = sub.schedule_mode || 'interval';
      if (cron) cron.value = sub.cron_expression || '';
      const decoded = decodeSchedule(cron?.value || '0 4 * * *');
      const repeat = document.getElementById('outbounds-subscriptions-repeat');
      const time = document.getElementById('outbounds-subscriptions-time');
      const day = document.getElementById('outbounds-subscriptions-month-day');
      if (repeat) repeat.value = decoded.kind;
      _subscriptionCustomCron = decoded.kind === 'custom' ? cron.value : '';
      _subscriptionLastScheduleKind = decoded.kind;
      if (time) time.value = decoded.time || '04:00';
      if (day) day.value = String(decoded.day || 1);
      document.querySelectorAll('#outbounds-subscriptions-weekdays input').forEach(el => {
        el.checked = (decoded.weekdays || []).includes(Number(el.value));
      });
      subsSyncSchedule();
    }

    function subsSyncSchedule() {
      const mode = document.getElementById('outbounds-subscriptions-schedule-mode');
      const cron = document.getElementById('outbounds-subscriptions-cron');
      const field = document.getElementById('outbounds-subscriptions-cron-field');
      if (!mode || !cron || !field) return;
      const calendar = mode.value === 'cron';
      mode.closest('.xk-sub-schedule').classList.toggle('is-calendar', calendar);
      const repeat = document.getElementById('outbounds-subscriptions-repeat');
      const kind = repeat?.value || 'daily';
      if (kind !== _subscriptionLastScheduleKind) {
        if (_subscriptionLastScheduleKind === 'custom') _subscriptionCustomCron = cron.value;
        if (kind === 'custom' && _subscriptionCustomCron) cron.value = _subscriptionCustomCron;
        _subscriptionLastScheduleKind = kind;
      }
      if (kind === 'custom') _subscriptionCustomCron = cron.value;
      const presets = document.getElementById('outbounds-subscriptions-presets');
      const time = document.getElementById('outbounds-subscriptions-time');
      const day = document.getElementById('outbounds-subscriptions-month-day');
      const weekdays = document.getElementById('outbounds-subscriptions-weekdays');
      if (presets) presets.hidden = !calendar;
      field.hidden = !calendar || kind !== 'custom';
      if (time) time.closest('label').hidden = !calendar || kind === 'custom';
      if (day) day.closest('label').hidden = !calendar || kind !== 'monthly';
      if (weekdays) weekdays.hidden = !calendar || kind !== 'weekly';
      if (calendar && kind !== 'custom') {
        cron.value = encodeSchedule({ kind, time: time?.value, day: day?.value,
          weekdays: [...(weekdays?.querySelectorAll('input:checked') || [])].map(el => Number(el.value)) });
      }
      const interval = $(SUB_IDS.interval);
      if (interval) interval.disabled = calendar;
      const intervalField = document.getElementById('outbounds-subscriptions-interval-field');
      if (intervalField) intervalField.hidden = calendar;
      clearTimeout(_subscriptionScheduleTimer);
      const generation = ++_subscriptionScheduleGeneration;
      _subscriptionScheduleError = '';
      if (!calendar) return;
      _subscriptionScheduleError = 'Проверяем расписание cron…';
      _subscriptionScheduleTimer = setTimeout(async () => {
        const note = document.getElementById('outbounds-subscriptions-cron-note');
        try {
          const response = await fetch('/api/xray/subscriptions/schedule-preview', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ cron_expression: cron.value.trim() }),
          });
          const data = await response.json();
          if (generation !== _subscriptionScheduleGeneration) return;
          if (!response.ok || !data.ok) throw new Error(data.error || 'Некорректное расписание cron.');
          _subscriptionRouterTimezone = data.router_timezone || '';
          _subscriptionScheduleError = '';
          if (note) note.textContent = `Время роутера: ${_subscriptionRouterTimezone}. Следующий запуск: ${data.next_update_local}.`;
          cron.removeAttribute('aria-invalid');
        } catch (error) {
          if (generation !== _subscriptionScheduleGeneration) return;
          _subscriptionScheduleError = String(error.message || error);
          if (note) note.textContent = _subscriptionScheduleError;
          cron.setAttribute('aria-invalid', 'true');
        }
        subsSyncSubscriptionFormState();
      }, 250);
    }

    function subsBackendFilters(nodes, draft) {
      const filters = [draft.nameFilter, draft.typeFilter, draft.transportFilter];
      if (!filters.some(Boolean)) {
        clearTimeout(_subscriptionFilterTimer);
        _subscriptionFilterController?.abort();
        _subscriptionFilterController = null;
        ++_subscriptionFilterGeneration;
        _subscriptionFilterResult = null;
        return { reasons: {} };
      }
      const payload = {
        name_filter: filters[0], type_filter: filters[1], transport_filter: filters[2],
        nodes: nodes.map(({ key, name, protocol, transport }) => ({ key, name, protocol, transport })),
      };
      const key = JSON.stringify(payload);
      if (_subscriptionFilterResult?.key === key) return _subscriptionFilterResult;
      if (_subscriptionFilterController?.key === key) return null;
      clearTimeout(_subscriptionFilterTimer);
      if (_subscriptionFilterController) _subscriptionFilterController.abort();
      const controller = new AbortController();
      controller.key = key;
      _subscriptionFilterController = controller;
      const generation = ++_subscriptionFilterGeneration;
      _subscriptionFilterTimer = setTimeout(async () => {
        try {
          const response = await fetch('/api/xray/subscriptions/validate-filters', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: key, signal: controller.signal,
          });
          const data = await response.json();
          if (generation !== _subscriptionFilterGeneration) return;
          _subscriptionFilterResult = { key, filters, reasons: data.reasons || {}, error: response.ok && data.ok ? '' : (data.error || 'Некорректный regex для фильтров.') };
        } catch (error) {
          if (controller.signal.aborted || generation !== _subscriptionFilterGeneration) return;
          _subscriptionFilterResult = { key, filters, reasons: {}, error: String(error.message || error) };
        }
        if (generation !== _subscriptionFilterGeneration) return;
        _subscriptionFilterController = null;
        subsSyncSubscriptionFormState();
        subsRenderNodeList();
      }, 180);
      return null;
    }

    function subsValidateFormState(formState) {
      const state = (formState && typeof formState === 'object') ? formState : subsReadFormState();
      if (!_subscriptionEditId && !_subscriptionPreview) {
        subsBackendFilters([], { nameFilter: state.name_filter, typeFilter: state.type_filter, transportFilter: state.transport_filter });
      }
      const errors = {
        name: '',
        tag: '',
        url: '',
        interval: '',
        nameFilter: subsValidateRegex(state.name_filter, 'фильтра имени'),
        typeFilter: subsValidateRegex(state.type_filter, 'фильтра типа'),
        transportFilter: subsValidateRegex(state.transport_filter, 'фильтра транспорта'),
      };

      if (!state.url) {
        errors.url = 'URL обязателен.';
      } else {
        try {
          const parsed = new URL(state.url);
          const protocol = String(parsed.protocol || '').toLowerCase();
          const isHttpSubscription = /^https?:$/i.test(protocol) && String(parsed.hostname || '').trim();
          const isHappDeepLink = protocol === 'happ:' && /^happ:\/\/crypt[0-9]*\//i.test(state.url);
          if (!isHttpSubscription && !isHappDeepLink) {
            throw new Error('bad-protocol');
          }
        } catch (e) {
          errors.url = 'Укажи корректный HTTP(S)-адрес или зашифрованную ссылку (happ://crypt...).';
        }
      }

      if (state.schedule_mode === 'cron' && _subscriptionScheduleError) errors.interval = _subscriptionScheduleError;
      const intervalRaw = state.schedule_mode === 'cron' ? '' : String(state.interval_raw || '').trim();
      if (intervalRaw) {
        const intervalValue = Number(intervalRaw);
        if (!Number.isFinite(intervalValue) || !Number.isInteger(intervalValue) || intervalValue < 1 || intervalValue > 168) {
          errors.interval = 'Укажи целое число от 1 до 168 часов.';
        }
      }

      const fields = ['url', 'interval', 'nameFilter', 'typeFilter', 'transportFilter'];
      return {
        errors,
        valid: fields.every((key) => !errors[key]),
      };
    }

    function subsFirstValidationError(validation) {
      const errors = validation && validation.errors ? validation.errors : {};
      return String(
        errors.url
        || errors.interval
        || errors.nameFilter
        || errors.typeFilter
        || errors.transportFilter
        || ''
      ).trim();
    }

    function subsCurrentIntervalHours(formState) {
      const state = (formState && typeof formState === 'object') ? formState : subsReadFormState();
      const raw = String(state.interval_raw || '').trim();
      if (!raw) return SUB_DEFAULT_INTERVAL_HOURS;
      const value = Number(raw);
      if (!Number.isFinite(value) || !Number.isInteger(value) || value < 1 || value > 168) return null;
      return value;
    }

    function subsProviderIntervalHours(formState) {
      const state = (formState && typeof formState === 'object') ? formState : subsReadFormState();
      const currentUrl = String(state.url || '').trim();
      const previewUrl = String((_subscriptionPreview && _subscriptionPreview.url) || '').trim();
      if (_subscriptionPreview && currentUrl && currentUrl === previewUrl) {
        const previewHours = Number(_subscriptionPreview.profileUpdateIntervalHours || 0);
        if (Number.isFinite(previewHours) && previewHours > 0) return previewHours;
      }
      const currentId = String(state.id || _subscriptionEditId || '').trim();
      if (!currentId) return 0;
      const saved = subsFindById(currentId);
      if (!saved) return 0;
      const savedUrl = String(saved.url || '').trim();
      if (currentUrl && savedUrl && currentUrl !== savedUrl) return 0;
      const savedHours = Number(saved.profile_update_interval_hours || 0);
      return Number.isFinite(savedHours) && savedHours > 0 ? savedHours : 0;
    }

    function subsSyncIntervalRecommendation(formState, validation) {
      const state = (formState && typeof formState === 'object') ? formState : subsReadFormState();
      const currentInterval = subsCurrentIntervalHours(state);
      const providerHours = subsProviderIntervalHours(state);
      const applyBtn = $(SUB_IDS.intervalApply);
      const canApply = providerHours > 0 && (!Number.isFinite(currentInterval) || currentInterval !== providerHours);

      if (applyBtn) {
        applyBtn.hidden = !canApply;
        applyBtn.disabled = !canApply;
        applyBtn.textContent = canApply ? `${providerHours} ч` : '';
        try {
          if (canApply) {
            applyBtn.setAttribute('data-hours', String(providerHours));
            const tooltip = `Принять рекомендацию провайдера: обновлять подписку каждые ${providerHours} ч.`;
            applyBtn.setAttribute('title', tooltip);
            applyBtn.setAttribute('data-tooltip', tooltip);
            applyBtn.setAttribute('aria-label', tooltip);
            applyBtn.classList.add('is-provider');
          } else {
            applyBtn.removeAttribute('data-hours');
            applyBtn.removeAttribute('title');
            applyBtn.removeAttribute('data-tooltip');
            applyBtn.removeAttribute('aria-label');
            applyBtn.classList.remove('is-provider');
          }
        } catch (e) {}
      }

      let noteText = '';
      let noteKind = '';
      if (validation && validation.errors && validation.errors.interval) {
        noteText = validation.errors.interval;
        noteKind = 'error';
      } else if (providerHours > 0) {
        if (Number.isFinite(currentInterval) && currentInterval === providerHours) {
          noteText = `Рекомендовано: ${providerHours} ч`;
          noteKind = 'info';
        }
      } else if (!state.interval_raw) {
        noteText = `По умолчанию: ${SUB_DEFAULT_INTERVAL_HOURS} ч`;
        noteKind = 'info';
      }

      subsSetFieldNote(SUB_IDS.intervalNote, noteText, noteKind);
    }

    function subsNameNote(formState, resolved) {
      const state = formState || subsReadFormState();
      const info = resolved || subsResolveDraftDefaults(state);
      if (state.name) return { text: '', kind: '' };
      if (info.keepsSavedName) {
        return { text: `Пустое поле сохранит текущее имя: ${info.name}.`, kind: 'info' };
      }
      if (!state.url && !state.tag) {
        return { text: 'Оставь поле пустым, и имя появится после ввода URL.', kind: 'auto' };
      }
      return { text: `Авто: ${info.name}.`, kind: 'auto' };
    }

    function subsTagNote(formState, resolved) {
      const state = formState || subsReadFormState();
      const info = resolved || subsResolveDraftDefaults(state);
      if (!state.tag) {
        if (info.keepsSavedTag) {
          return { text: `Пустое поле сохранит текущий префикс: ${info.tag}.`, kind: 'info' };
        }
        if (!state.url && !state.name) {
          return { text: 'Оставь поле пустым, и префикс появится после ввода URL.', kind: 'auto' };
        }
        return { text: `Авто: ${info.tag}.`, kind: 'auto' };
      }
      if (info.normalizesTag) {
        return { text: `После сохранения будет использован префикс: ${info.tag}.`, kind: 'info' };
      }
      return { text: '', kind: '' };
    }

    function subsSyncSubscriptionFormStateLegacy__unused() {
      const formState = subsReadFormState();
      const resolved = subsResolveDraftDefaults(formState);
      const validation = subsValidateFormState(formState);
      const dirty = subsHasDirtyDraft(formState);

      subsSetFieldInvalid(SUB_IDS.url, !!validation.errors.url);
      subsSetFieldInvalid(SUB_IDS.interval, !!validation.errors.interval);
      subsSetFieldInvalid(SUB_IDS.nameFilter, !!validation.errors.nameFilter);
      subsSetFieldInvalid(SUB_IDS.typeFilter, !!validation.errors.typeFilter);
      subsSetFieldInvalid(SUB_IDS.transportFilter, !!validation.errors.transportFilter);

      const nameNote = subsNameNote(formState, resolved);
      const tagNote = subsTagNote(formState, resolved);
      subsSetFieldNote(SUB_IDS.nameNote, nameNote.text, nameNote.kind);
      subsSetFieldNote(SUB_IDS.tagNote, tagNote.text, tagNote.kind);
      subsSetFieldNote(SUB_IDS.urlNote, validation.errors.url, validation.errors.url ? 'error' : '');
      subsSyncIntervalRecommendation(formState, validation);
      subsSetFieldNote(SUB_IDS.nameFilterNote, validation.errors.nameFilter, validation.errors.nameFilter ? 'error' : '');
      subsSetFieldNote(SUB_IDS.typeFilterNote, validation.errors.typeFilter, validation.errors.typeFilter ? 'error' : '');
      subsSetFieldNote(SUB_IDS.transportFilterNote, validation.errors.transportFilter, validation.errors.transportFilter ? 'error' : '');
      const routingModeEl = $(SUB_IDS.routingMode);
      if (routingModeEl) {
        routingModeEl.disabled = !formState.routing_auto_rule;
        try {
          routingModeEl.setAttribute(
            'data-tooltip',
            subsRoutingModeTooltip(formState.routing_auto_rule)
          );
        } catch (e4) {}
      }

      const saveBtn = $(SUB_IDS.save);
      if (saveBtn) {
        saveBtn.disabled = !validation.valid || _subscriptionSaveBusy;
        saveBtn.classList.toggle('is-dirty', !!dirty && !saveBtn.disabled);
      }
      const previewBtn = $(SUB_IDS.preview);
      if (previewBtn) {
        previewBtn.disabled = !validation.valid || _subscriptionPreviewBusy;
        const urlValue = String(formState.url || '').trim();
        const previewMatches = !!_subscriptionPreview && String(_subscriptionPreview.url || '') === urlValue;
        const armed = !previewBtn.disabled && urlValue.length > 0 && !previewMatches;
        previewBtn.classList.toggle('is-armed', armed);
      }
      try { subsUpdateDraftBadge(formState, dirty); } catch (e) {}

      return { formState, resolved, validation, dirty };
    }

    // Плашка у заголовка формы: что сделает «Сохранить» — добавит подписку
    // или изменит открытую.
    function subsRenderFormMode() {
      const el = $(SUB_IDS.mode);
      if (!el) return;
      const saved = _subscriptionEditId ? subsFindById(_subscriptionEditId) : null;
      const label = saved ? String(saved.tag || saved.name || saved.id || '').trim() : '';
      el.textContent = saved ? `изменение · ${label}` : 'новая';
      el.classList.toggle('is-edit', !!saved);
    }

    function subsSyncSubscriptionFormState() {
      try { subsRenderFormMode(); } catch (eMode) {}
      const formState = subsReadFormState();
      const resolved = subsResolveDraftDefaults(formState);
      const validation = subsValidateFormState(formState);
      const dirty = subsHasDirtyDraft(formState);

      subsSetFieldInvalid(SUB_IDS.url, !!validation.errors.url);
      subsSetFieldInvalid(SUB_IDS.interval, !!validation.errors.interval);
      subsSetFieldInvalid(SUB_IDS.nameFilter, !!validation.errors.nameFilter);
      subsSetFieldInvalid(SUB_IDS.typeFilter, !!validation.errors.typeFilter);
      subsSetFieldInvalid(SUB_IDS.transportFilter, !!validation.errors.transportFilter);

      const nameNote = subsNameNote(formState, resolved);
      const tagNote = subsTagNote(formState, resolved);
      subsSetFieldNote(SUB_IDS.nameNote, nameNote.text, nameNote.kind);
      subsSetFieldNote(SUB_IDS.tagNote, tagNote.text, tagNote.kind);
      subsSetFieldNote(SUB_IDS.urlNote, validation.errors.url, validation.errors.url ? 'error' : '');
      subsSyncIntervalRecommendation(formState, validation);
      subsSetFieldNote(SUB_IDS.nameFilterNote, validation.errors.nameFilter, validation.errors.nameFilter ? 'error' : '');
      subsSetFieldNote(SUB_IDS.typeFilterNote, validation.errors.typeFilter, validation.errors.typeFilter ? 'error' : '');
      subsSetFieldNote(SUB_IDS.transportFilterNote, validation.errors.transportFilter, validation.errors.transportFilter ? 'error' : '');

      const routingModeEl = $(SUB_IDS.routingMode);
      if (routingModeEl) {
        routingModeEl.disabled = !formState.routing_auto_rule;
        const tooltip = subsRoutingModeTooltip(formState.routing_auto_rule);
        try { routingModeEl.setAttribute('data-tooltip', tooltip); } catch (e4) {}
        try { routingModeEl.setAttribute('title', tooltip); } catch (e5) {}
        try { routingModeEl.setAttribute('data-tooltip-multiline', ''); } catch (e5a) {}
      }

      const pingEl = $(SUB_IDS.ping);
      if (pingEl) pingEl.disabled = subsPingLocked(formState);
      try { subsSyncRequestProfileControls(formState.request_profile); } catch (eProfile) {}
      subsSetFieldNote(
        SUB_IDS.poolWarning,
        subsPoolWithoutPing(formState)
          ? 'Пул без замера не сможет выбрать узел и пустит трафик напрямую. Включи «Замер» или выключи «Пул».'
          : '',
        'error'
      );

      try { subsApplySubscriptionCopy(formState); } catch (e6) {}

      const advanced = $(SUB_IDS.form) && $(SUB_IDS.form).querySelector('.xk-sub-advanced');
      if (advanced) {
        const activeAdvanced = [
          formState.name_filter,
          formState.type_filter,
          formState.transport_filter,
          formState.request_profile && formState.request_profile.mode !== 'auto' ? formState.request_profile.mode : '',
          ...(Array.isArray(formState.routing_balancer_tags) ? formState.routing_balancer_tags : []),
        ].filter((value) => String(value || '').trim()).length;
        const summary = advanced.querySelector('.xk-sub-advanced-summary');
        if (summary) {
          summary.textContent = activeAdvanced
            ? `Изменено настроек: ${activeAdvanced}`
            : 'Фильтры, маршрутизация и служебные параметры';
        }
        if (validation.errors.nameFilter || validation.errors.typeFilter || validation.errors.transportFilter) {
          advanced.open = true;
        }
      }

      const saveBtn = $(SUB_IDS.save);
      if (saveBtn) {
        saveBtn.disabled = !validation.valid || _subscriptionSaveBusy;
        saveBtn.classList.toggle('is-dirty', !!dirty && !saveBtn.disabled);
      }
      const previewBtn = $(SUB_IDS.preview);
      if (previewBtn) {
        previewBtn.disabled = !validation.valid || _subscriptionPreviewBusy;
        const urlValue = String(formState.url || '').trim();
        const previewMatches = !!_subscriptionPreview && String(_subscriptionPreview.url || '') === urlValue;
        const armed = !previewBtn.disabled && urlValue.length > 0 && !previewMatches;
        previewBtn.classList.toggle('is-armed', armed);
      }
      try { subsUpdateDraftBadge(formState, dirty); } catch (e) {}

      return { formState, resolved, validation, dirty };
    }

    async function subsConfirmDiscardDraft(opts) {
      const options = (opts && typeof opts === 'object') ? opts : {};
      const formState = subsReadFormState();
      if (!subsHasProtectedDirtyDraft(formState)) return true;
      const confirmOptions = Object.assign({}, options, {
        title: 'Несохранённые изменения',
        message: String(options.message || 'В форме подписки есть несохранённые изменения. Продолжить и потерять их?'),
        details: options.details || [
          _subscriptionPreview
            ? 'Черновик предпросмотра и ручные исключения узлов не будут сохранены.'
            : 'Текущие правки формы не будут сохранены.',
        ],
      });
      let ok = false;
      try {
        ok = !!(await confirmXkeenAction(confirmOptions, confirmOptions.message));
      } catch (e) {
        ok = false;
      }
      if (ok && options.restore !== false) {
        try { subsRestoreBaseline({ focus: false }); } catch (e) {}
      }
      return ok;
    }

    function subsRestoreBaseline(options) {
      const opts = (options && typeof options === 'object') ? options : {};
      const baseline = _subscriptionBaseline && typeof _subscriptionBaseline === 'object'
        ? _subscriptionBaseline
        : null;
      const refreshNow = !!($(SUB_IDS.refreshNow) && $(SUB_IDS.refreshNow).checked);

      if (baseline && baseline.id) {
        const saved = subsFindById(baseline.id);
        if (saved) {
          subsFillForm(saved, { focus: opts.focus !== false, keepRefreshNow: true });
          try { $(SUB_IDS.refreshNow).checked = refreshNow; } catch (e) {}
          return true;
        }
      }

      _subscriptionEditId = String((baseline && baseline.id) || '').trim();
      _subscriptionPreview = null;
      _subscriptionShowHidden = false;
      try { $(SUB_IDS.id).value = _subscriptionEditId; } catch (e) {}
      try { $(SUB_IDS.name).value = String((baseline && baseline.name) || ''); } catch (e) {}
      try { $(SUB_IDS.tag).value = String((baseline && baseline.tag) || ''); } catch (e) {}
      try { $(SUB_IDS.url).value = String((baseline && baseline.url) || ''); } catch (e) {}
      try { $(SUB_IDS.nameFilter).value = String((baseline && baseline.name_filter) || ''); } catch (e) {}
      try { $(SUB_IDS.typeFilter).value = String((baseline && baseline.type_filter) || ''); } catch (e) {}
      try { $(SUB_IDS.transportFilter).value = String((baseline && baseline.transport_filter) || ''); } catch (e) {}
      try { subsWriteRequestProfile(baseline && baseline.request_profile); } catch (e) {}
      subsSetExcludedKeysValue(Array.isArray(baseline && baseline.excluded_node_keys) ? baseline.excluded_node_keys : []);
      subsWriteSchedule(baseline || {});
      try { $(SUB_IDS.interval).value = String((baseline && baseline.interval_raw) || SUB_DEFAULT_INTERVAL_HOURS); } catch (e) {}
      try { $(SUB_IDS.enabled).checked = baseline ? !!baseline.enabled : true; } catch (e) {}
      try { $(SUB_IDS.ping).checked = baseline ? !!baseline.ping_enabled : true; } catch (e) {}
      try { $(SUB_IDS.routingMode).value = String((baseline && baseline.routing_mode) || 'safe-fallback') || 'safe-fallback'; } catch (e) {}
      try { $(SUB_IDS.routingAutoRule).checked = baseline ? baseline.routing_auto_rule !== false : subsSuggestedAutoRuleDefault(); } catch (e) {}
      try { setEntwareMarkButton(SUB_IDS.sockoptMark, baseline ? !!baseline.sockopt_mark_255 : false); } catch (e) {}
      try { subsRenderRoutingBalancers(baseline && baseline.routing_balancer_tags); } catch (e) {}
      try { subsSetSelectedBalancerTags(baseline && baseline.routing_balancer_tags); } catch (e) {}
      try { $(SUB_IDS.refreshNow).checked = refreshNow; } catch (e) {}
      try { if (opts.focus !== false) $(SUB_IDS.url).focus(); } catch (e) {}
      try { subsSyncSelection(); } catch (e) {}
      try { subsRenderNodeList(); } catch (e) {}
      try { subsSyncSubscriptionFormState(); } catch (e3) {}
      return true;
    }

    function subsDiscardUnprotectedDraftOnClose() {
      const formState = subsReadFormState();
      if (!subsHasDirtyDraft(formState)) return false;
      if (subsHasProtectedDirtyDraft(formState)) return false;
      return subsRestoreBaseline({ focus: false });
    }

    function subsBuildPayload(formState) {
      const state = (formState && typeof formState === 'object') ? formState : subsReadFormState();
      return {
        id: state.id,
        name: state.name,
        tag: state.tag,
        url: state.url,
        schedule_mode: state.schedule_mode,
        cron_expression: state.cron_expression,
        name_filter: state.name_filter,
        type_filter: state.type_filter,
        transport_filter: state.transport_filter,
        request_profile: state.request_profile,
        routing_mode: state.routing_mode,
        routing_auto_rule: !!state.routing_auto_rule,
        sockopt_mark_255: !!state.sockopt_mark_255,
        routing_balancer_tags: state.routing_balancer_tags.slice(),
        excluded_node_keys: state.excluded_node_keys.slice(),
        interval_hours: Number(state.interval_raw || SUB_DEFAULT_INTERVAL_HOURS),
        enabled: !!state.enabled,
        ping_enabled: !!state.ping_enabled,
      };
    }

    function subsDecorateActionButtons(modal) {
      const root = modal || $(SUB_IDS.modal);
      if (!root || !root.querySelector) return;
      try {
        const resetBtn = root.querySelector(`#${SUB_IDS.reset}`);
        if (resetBtn) {
          resetBtn.classList.add('xk-sub-head-chip');
          resetBtn.classList.add('xk-sub-form-action');
          resetBtn.setAttribute('aria-label', String(resetBtn.getAttribute('title') || 'Очистить форму'));
          // Метла, а не кольцо со стрелкой: кольцо читалось как «обновить» и
          // спорило с кнопкой обновления, стоящей в том же ряду.
          resetBtn.innerHTML = iconHtml('broom', 'xk-sub-head-chip-glyph xk-sub-form-action-icon') + '<span class="xk-sub-mobile-action-label">Очистить</span>';
        }
        const saveBtn = root.querySelector(`#${SUB_IDS.save}`);
        if (saveBtn) {
          saveBtn.classList.add('xk-sub-head-chip', 'is-primary');
          saveBtn.classList.add('xk-sub-form-action');
          saveBtn.setAttribute('aria-label', String(saveBtn.getAttribute('title') || 'Сохранить настройки'));
          saveBtn.innerHTML = iconHtml('save', 'xk-sub-head-chip-glyph xk-sub-form-action-icon') + '<span class="xk-sub-mobile-action-label">Сохранить</span>';
        }
        const previewBtn = root.querySelector(`#${SUB_IDS.preview}`);
        if (previewBtn) {
          previewBtn.classList.add('xk-sub-head-chip');
          previewBtn.classList.add('xk-sub-form-action');
          previewBtn.setAttribute('aria-label', String(previewBtn.getAttribute('title') || 'Скачать подписку'));
          previewBtn.innerHTML = iconHtml('download', 'xk-sub-head-chip-glyph xk-sub-form-action-icon') + '<span class="xk-sub-mobile-action-label">Скачать</span>';
        }
      } catch (e) {}
    }

    function subsPingAllTooltipText(sub, hasPingable) {
      if (_subscriptionPingAllBusy) {
        return `Идёт ${subsProbeModeLabel()}-проверка активных узлов этой подписки.`;
      }
      if (!sub) {
        return 'Сначала выбери подписку в списке справа, чтобы увидеть её узлы и запустить массовую проверку задержки.';
      }
      if (hasPingable) {
        return `${subsProbeModeDescription()} Запустить для всех поддерживаемых активных узлов.`;
      }
      return 'В файле узлов нет активных узлов. Сначала обнови подписку кнопкой ↻ в списке справа или сохрани её с флагом «Обновить сразу». Поле «Префикс тегов» задаёт только начало тегов, а сами теги узлы получают автоматически после обновления подписки.';
    }

    function subsEnsureModal() {
      let modal = $(SUB_IDS.modal);
      if (modal) {
        try { subsDecorateActionButtons(modal); } catch (e0) {}
        return modal;
      }
      if (!document.body) return null;

      document.body.insertAdjacentHTML('beforeend', `
        <div id="outbounds-subscriptions-modal" class="modal hidden" data-modal-key="outbounds-subscriptions-v1" data-modal-remember="0" data-modal-nopos="1" data-modal-nodrag="1" data-modal-backdrop-close="0" role="dialog" aria-modal="true" aria-label="Подписки Xray">
          <div class="modal-content xk-sub-modal" data-modal-key="outbounds-subscriptions-v1-content">
            <div class="modal-header xk-sub-header">
              <div class="xk-sub-titleblock">
                <span class="modal-title">Подписки Xray</span>
                <span class="xk-sub-subtitle">Узлы из подписок: автообновление, замер скорости и подключение к маршрутизации.</span>
                <span class="xk-sub-interval-note">Интервал: по умолчанию 24 ч; рекомендация провайдера не перезаписывает выбранное значение.</span>
              </div>
              <label id="outbounds-subscriptions-master-wrap" class="dt-switch xk-sub-master" data-tooltip-multiline data-tooltip="Все подписки разом&#10;Выключи, чтобы вернуться на свои серверы, не удаляя подписки: узлы и настройки сохранятся.&#10;Включи — и подписки вернутся в работу с теми же узлами, ничего не скачивая." hidden>
                <input id="outbounds-subscriptions-master" type="checkbox" checked aria-label="Подписки работают">
                <span class="dt-switch-slider" aria-hidden="true"></span>
                <span id="outbounds-subscriptions-master-label" class="xk-sub-switch-label">Подписки работают</span>
              </label>
              <button type="button" class="modal-close" id="outbounds-subscriptions-close-btn" title="Закрыть" aria-label="Закрыть" data-tooltip="Закрыть окно подписок.">${iconHtml('close')}</button>
            </div>
            <nav class="xk-sub-mobile-nav" aria-label="Разделы подписок">
              <button type="button" class="btn-secondary" data-sub-view="list" aria-pressed="true">Подписки</button>
              <button type="button" class="btn-secondary" data-sub-view="form" aria-pressed="false">Настройки</button>
              <button type="button" class="btn-secondary" data-sub-view="nodes" aria-pressed="false">Серверы</button>
            </nav>
            <div class="modal-body">
              <div id="outbounds-subscriptions-paused-banner" class="xk-sub-paused-banner" role="status" hidden></div>
              <details class="xk-sub-brief">
                <summary>
                  <span class="xk-sub-brief-title">Как работают подписки</span>
                  <span class="xk-sub-brief-summary">Отдельный файл узлов · поиск по префиксу · выбор быстрого узла</span>
                </summary>
                <div class="xk-sub-brief-content">
                  <div class="xk-sub-brief-main">
                    <div class="xk-sub-brief-text">Каждая подписка получает свой файл узлов <code>04_outbounds.&lt;tag&gt;.json</code>. Теги узлов начинаются с «Префикса тегов»: при префиксе <code>sub</code> узлы получат теги вида <code>sub--узел</code>, и по этому префиксу их находят балансировщики (<code>selector</code>) и замер (<code>subjectSelector</code> в <code>07_observatory.json</code>, когда включён «Замер»). Режим <b>Применение</b> решает, оставить ли одиночный <code>vless-reality</code> рядом с подпиской или пустить служебный пул только через узлы подписки; в режиме «Только подписка» одиночный outbound в <code>04_outbounds.json</code> не нужен.</div>
                  </div>
                  <div class="xk-sub-update-note">
                    <div class="xk-sub-update-title">Автообновление</div>
                    <div class="xk-sub-update-text">Интервал задаётся в форме ниже. <b>Обновить просроченные</b> запускает только те подписки, у которых срок уже наступил, <b>Выровнять расписание</b> сводит их сроки к одному моменту, а <b>Обновить сразу</b> скачивает узлы и создаёт файл узлов после сохранения.</div>
                  </div>
                </div>
              </details>
              <div class="xk-sub-hot-apply" aria-label="Обновление всех подписок">
                <div class="xk-sub-hot-apply-copy">
                  <strong>Обновление без перезапуска</strong>
                  <span id="outbounds-subscriptions-hot-apply-status" class="xk-sub-field-hint" role="status" aria-live="polite">Проверяю локальный API Xray…</span>
                </div>
                <label class="dt-switch xk-sub-check xk-sub-hot-apply-switch">
                  <input id="outbounds-subscriptions-hot-apply" type="checkbox" disabled aria-label="Обновление без перезапуска" aria-describedby="outbounds-subscriptions-hot-apply-status">
                  <span class="dt-switch-slider" aria-hidden="true"></span>
                  <span class="xk-sub-switch-label">Для всех</span>
                </label>
                <button type="button" id="outbounds-subscriptions-hot-apply-help" class="btn-secondary btn-compact xk-sub-icon-btn" title="Как работает обновление без перезапуска" aria-label="Справка об обновлении без перезапуска">${iconHtml('help')}</button>
              </div>
              <div class="xk-sub-grid">
                <section class="xk-sub-panel xk-sub-form-panel">
                  <div class="xk-sub-panelhead xk-sub-form-head">
                    <div>
                      <div class="xk-pool-kicker">Источник</div>
                      <div class="terminal-menu-title" style="margin:0;">Подписка по ссылке<span id="outbounds-subscriptions-mode" class="xk-sub-mode-pill">новая</span></div>
                    </div>
                  </div>
                  <form id="outbounds-subscriptions-form" class="xk-sub-form">
                    <input id="outbounds-subscriptions-id" type="hidden">
                    <input id="outbounds-subscriptions-excluded-keys" type="hidden">
                    <label class="xk-sub-span-6">
                      <span class="xk-pool-fieldlabel">Название</span>
                      <input id="outbounds-subscriptions-name" class="xray-log-filter" type="text" placeholder="Моя подписка" title="Название подписки" aria-describedby="outbounds-subscriptions-name-note" data-tooltip="Короткое имя подписки в списке. Если оставить поле пустым, имя будет сгенерировано автоматически при сохранении.">
                      <span id="outbounds-subscriptions-name-note" class="xk-sub-field-note" hidden></span>
                    </label>
                    <label class="xk-sub-span-6">
                      <span class="xk-pool-fieldlabel">Префикс тегов</span>
                      <input id="outbounds-subscriptions-tag" class="xray-log-filter" type="text" placeholder="sub" title="Префикс тегов" aria-describedby="outbounds-subscriptions-tag-note" data-tooltip="С этого префикса начинаются теги узлов: sub → sub--имя. По нему балансировщики и замер находят узлы подписки. Можно оставить пустым — при сохранении панель придумает префикс сама.">
                      <span id="outbounds-subscriptions-tag-note" class="xk-sub-field-note" hidden></span>
                    </label>
                    <div class="xk-sub-wide xk-sub-schedule">
                      <label><span class="xk-pool-fieldlabel">Режим обновления</span>
                        <select id="outbounds-subscriptions-schedule-mode" class="xray-log-filter" aria-label="Режим обновления" data-tooltip-multiline data-tooltip="Как панель будет обновлять подписку.&#10;Интервал: повторное обновление через выбранное число часов (по умолчанию 24).&#10;Cron по времени роутера: обновление по расписанию cron, например каждый день в 04:00.">
                          <option value="interval">Интервал</option><option value="cron">По расписанию</option>
                        </select>
                      </label>
                      <label id="outbounds-subscriptions-interval-field" class="xk-sub-interval-field">
                      <span class="xk-pool-fieldlabel">Интервал обновления</span>
                      <div class="xk-sub-interval-inline">
                        <span class="xk-sub-interval-value">
                          <input id="outbounds-subscriptions-interval" class="xray-log-filter" type="number" min="1" max="168" step="1" value="${SUB_DEFAULT_INTERVAL_HOURS}" title="Интервал обновления" aria-describedby="outbounds-subscriptions-interval-unit outbounds-subscriptions-interval-note" data-tooltip="Как часто панель обновляет подписку: от 1 до 168 часов (по умолчанию 24). Рекомендация провайдера показывается рядом и не меняет выбранное значение.">
                          <span id="outbounds-subscriptions-interval-unit" class="xk-op-unit">ч</span>
                        </span>
                        <button type="button" id="outbounds-subscriptions-interval-apply-btn" class="btn-secondary btn-compact xk-sub-interval-apply" hidden></button>
                      </div>
                      <div class="xk-sub-interval-meta">
                        <span id="outbounds-subscriptions-interval-note" class="xk-sub-field-note xk-sub-interval-note-inline" hidden></span>
                      </div>
                      </label>
                      <div id="outbounds-subscriptions-presets" class="xk-sub-calendar" hidden>
                        <label><span class="xk-pool-fieldlabel">Повторять</span><select id="outbounds-subscriptions-repeat" class="xray-log-filter"><option value="daily">Каждый день</option><option value="weekly">По дням недели</option><option value="monthly">Раз в месяц</option><option value="custom">Своё расписание (для опытных)</option></select></label>
                        <div id="outbounds-subscriptions-weekdays" class="xk-sub-weekdays" hidden>${[['Пн',1],['Вт',2],['Ср',3],['Чт',4],['Пт',5],['Сб',6],['Вс',0]].map(([name, value]) => `<label><input type="checkbox" value="${value}"><span>${name}</span></label>`).join('')}</div>
                        <label hidden><span class="xk-pool-fieldlabel">Число месяца</span><input id="outbounds-subscriptions-month-day" class="xray-log-filter" type="number" min="1" max="31" value="1"></label>
                        <label><span class="xk-pool-fieldlabel">Время</span><input id="outbounds-subscriptions-time" class="xray-log-filter" type="time" value="04:00"></label>
                        <label id="outbounds-subscriptions-cron-field" hidden><span class="xk-pool-fieldlabel">Расписание cron</span><input id="outbounds-subscriptions-cron" class="xray-log-filter" type="text" value="0 4 * * *" placeholder="0 4 * * *" aria-label="Расписание cron" aria-describedby="outbounds-subscriptions-cron-note" spellcheck="false"></label>
                        <span id="outbounds-subscriptions-cron-note" class="xk-sub-field-hint" role="status"></span>
                      </div>
                    </div>
                    <div class="xk-sub-wide xk-sub-url-row">
                      <label for="outbounds-subscriptions-url" class="xk-pool-fieldlabel">URL подписки <span class="xk-op-required" aria-hidden="true">*</span></label>
                      <div class="xk-sub-url-control">
                        <input id="outbounds-subscriptions-url" class="xray-log-filter" type="text" inputmode="url" autocomplete="off" autocapitalize="off" spellcheck="false" required aria-required="true" aria-describedby="outbounds-subscriptions-url-note" placeholder="https://… или happ://crypt…" title="URL подписки" data-tooltip="HTTP(S)-адрес подписки, адрес мобильного коннектора или зашифрованная ссылка (happ://crypt…). Поддерживаются share-ссылки, base64 и JSON-списки outbounds Xray; вложенную зашифрованную ссылку панель расшифрует сама.">
                        <div class="xk-sub-url-actions">
                          <button type="button" id="outbounds-subscriptions-preview-btn" class="btn-secondary btn-compact xk-sub-url-preview" title="Скачать подписку (предпросмотр)" data-tooltip="Скачать подписку и показать узлы в карточке справа без сохранения и без перезапуска xkeen. Используй фильтры и × у узла, чтобы исключить лишние, потом нажми «Сохранить».">Скачать подписку</button>
                          <button type="button" id="outbounds-subscriptions-reset-btn" class="btn-secondary btn-compact" title="Очистить форму" data-tooltip="Очистить форму и подготовить новую подписку.">Очистить</button>
                          <button type="submit" form="outbounds-subscriptions-form" id="outbounds-subscriptions-save-btn" class="btn-primary btn-compact" title="Сохранить настройки" data-tooltip="Сохранить настройки подписки. Если включено «Обновить сразу», фрагмент будет создан немедленно.">Сохранить</button>
                        </div>
                      </div>
                      <span id="outbounds-subscriptions-url-note" class="xk-sub-field-note" hidden></span>
                      <div class="xk-sub-import-routing">
                        <button type="button" id="outbounds-subscriptions-import-routing" class="btn-secondary btn-compact" aria-haspopup="dialog" aria-describedby="outbounds-subscriptions-import-optional"
                                data-tooltip="Открыть шаблоны роутинга и проверить ссылку маршрутизации или JSON Xray.">
                          <span class="xk-sub-import-caption">Импорт</span><span class="xk-sub-mobile-action-label">Импорт маршрутизации…</span>
                        </button>
                        <span id="outbounds-subscriptions-import-optional" class="xk-sub-import-caption xk-sub-import-optional">Опционально</span>
                      </div>
                    </div>
                    <details class="xk-sub-advanced xk-sub-wide">
                      <summary>
                        <span class="xk-sub-advanced-heading"><span class="xk-sub-advanced-caret" aria-hidden="true">${iconHtml('chevron-down')}</span><span>Дополнительные настройки</span></span>
                        <span class="xk-sub-advanced-summary">Фильтры, маршрутизация и служебные параметры</span>
                      </summary>
                      <div class="xk-sub-advanced-grid">
                    <label class="xk-sub-filter-field xk-sub-span-4">
                      <span class="xk-pool-fieldlabel">Фильтр по имени</span>
                      <input id="outbounds-subscriptions-name-filter" class="xray-log-filter" type="text" placeholder="Germany|Netherlands|SG" title="Фильтр имени" aria-describedby="outbounds-subscriptions-name-filter-note" data-tooltip="Оставить узлы, чьё имя подходит под регулярное выражение без учёта регистра. Например: Germany|Netherlands|SG, ^(?!.*ws).*$. Поддерживаются группы (?P&lt;region&gt;Germany). Пусто — без фильтра.">
                      <span class="xk-sub-field-hint">Python regex, без учёта регистра; пусто — все.</span>
                      <span id="outbounds-subscriptions-name-filter-note" class="xk-sub-field-note" hidden></span>
                    </label>
                    <label class="xk-sub-filter-field xk-sub-span-4">
                      <span class="xk-pool-fieldlabel">Фильтр по типу</span>
                      <input id="outbounds-subscriptions-type-filter" class="xray-log-filter" type="text" placeholder="vless|trojan|vmess" title="Фильтр типа" aria-describedby="outbounds-subscriptions-type-filter-note" data-tooltip="Оставить узлы с указанными протоколами. Например: vless|trojan|vmess|ss|hy2. Пусто — без фильтра.">
                      <span class="xk-sub-field-hint">Python regex, без учёта регистра; пусто — все.</span>
                      <span id="outbounds-subscriptions-type-filter-note" class="xk-sub-field-note" hidden></span>
                    </label>
                    <label class="xk-sub-filter-field xk-sub-span-4">
                      <span class="xk-pool-fieldlabel">Фильтр по транспорту</span>
                      <input id="outbounds-subscriptions-transport-filter" class="xray-log-filter" type="text" placeholder="ws|grpc|tcp|xhttp" title="Фильтр транспорта" aria-describedby="outbounds-subscriptions-transport-filter-note" data-tooltip="Оставить узлы с нужным транспортом. Например: ws|grpc|tcp|xhttp|quic. Пусто — без фильтра.">
                      <span class="xk-sub-field-hint">Python regex, без учёта регистра; пусто — все.</span>
                      <span id="outbounds-subscriptions-transport-filter-note" class="xk-sub-field-note" hidden></span>
                    </label>
                    <details class="xk-sub-request-profile xk-sub-wide">
                      <summary class="xk-sub-request-profile-head">
                        <span class="xk-sub-request-profile-copy">
                          <span id="outbounds-subscriptions-request-profile-title" class="xk-pool-fieldlabel">Профиль запроса</span>
                          <span class="xk-sub-field-hint">HWID и данные клиента отправляются провайдеру при скачивании подписки.</span>
                        </span>
                        <span class="xk-sub-request-profile-actions">
                          <button type="button" id="outbounds-subscriptions-request-profile-help" class="btn-secondary btn-compact xk-sub-icon-btn" title="Справка по полям" aria-label="Справка по профилю запроса подписки" data-tooltip="Какие поля нужны провайдеру и как указать Android или iPhone.">${iconHtml('help')}</button>
                          <button type="button" id="outbounds-subscriptions-request-profile-reset" class="btn-secondary btn-compact xk-sub-icon-btn" title="Подставить профиль роутера" data-tooltip="Заменить пользовательские значения текущим профилем роутера.">${iconHtml('refresh')}</button>
                        </span>
                      </summary>
                      <div class="xk-sub-request-profile-body">
                      <div class="xk-sub-request-mode-field">
                        <span class="xk-pool-fieldlabel">Режим</span>
                        <input id="outbounds-subscriptions-request-profile-mode" type="hidden" value="auto">
                        <div class="xk-sub-request-mode" role="group" aria-label="Режим профиля запроса">
                          <button type="button" data-request-profile-mode="auto">Авто</button>
                          <button type="button" data-request-profile-mode="custom">Свой профиль</button>
                          <button type="button" data-request-profile-mode="disabled">Не отправлять</button>
                        </div>
                      </div>
                      <div class="xk-sub-request-fields">
                        <label><span class="xk-pool-fieldlabel">HWID</span><input id="outbounds-subscriptions-request-hwid" class="xray-log-filter" type="text" autocomplete="off" maxlength="128"></label>
                        <label class="xk-sub-request-ua"><span class="xk-pool-fieldlabel">User-Agent</span><input id="outbounds-subscriptions-request-user-agent" class="xray-log-filter" type="text" autocomplete="off" maxlength="256"></label>
                        <label><span class="xk-pool-fieldlabel">Платформа</span><input id="outbounds-subscriptions-request-device-os" class="xray-log-filter" type="text" autocomplete="off" maxlength="256"></label>
                        <label><span class="xk-pool-fieldlabel">Версия OS</span><input id="outbounds-subscriptions-request-os-version" class="xray-log-filter" type="text" autocomplete="off" maxlength="256"></label>
                        <label><span class="xk-pool-fieldlabel">Модель</span><input id="outbounds-subscriptions-request-device-model" class="xray-log-filter" type="text" autocomplete="off" maxlength="256"></label>
                      </div>
                      <div id="outbounds-subscriptions-request-profile-status" class="xk-sub-request-profile-status" role="status"></div>
                      </div>
                    </details>
                    <div class="xk-sub-controls">
                      <label class="dt-switch xk-sub-check" aria-label="Автообновление" data-tooltip="Включить плановое автообновление этой подписки."><input id="outbounds-subscriptions-enabled" type="checkbox" checked aria-label="Автообновление"><span class="dt-switch-slider" aria-hidden="true"></span><span class="xk-sub-switch-label">Автообн.</span></label>
                      <label class="dt-switch xk-sub-check" aria-label="Замер" data-tooltip-multiline data-tooltip="Фоновая проверка скорости узлов&#10;Xray сам, раз в заданный интервал, проверяет задержку каждого узла этой подписки.&#10;Нужно, чтобы балансировщики (служебный пул и отмеченные ниже) выбирали самый быстрый узел. Без замеров им не по чему выбирать.&#10;Выключить можно, если узлы подписки используются только напрямую по тегу. На кнопку «Пинг всех узлов» это не влияет."><input id="outbounds-subscriptions-ping" type="checkbox" checked aria-label="Замер"><span class="dt-switch-slider" aria-hidden="true"></span><span class="xk-sub-switch-label">Замер</span></label>
                      <label class="dt-switch xk-sub-check" aria-label="Обновить сразу" data-tooltip-multiline data-tooltip="Скачать сразу после сохранения&#10;Подписка скачивается и сразу применяется в Xray.&#10;Сними, если добавляешь несколько подписок подряд: сохрани их все, а потом нажми «Обновить просроченные» — они скачаются одной пачкой."><input id="outbounds-subscriptions-refresh-now" type="checkbox" checked aria-label="Обновить сразу"><span class="dt-switch-slider" aria-hidden="true"></span><span class="xk-sub-switch-label">Сразу</span></label>
                      <label class="dt-switch xk-sub-check xk-sub-auto-rule-check" aria-label="Пул" data-tooltip-multiline data-tooltip="Пускать трафик через самый быстрый узел&#10;Узлы подписки попадают в общий служебный балансировщик proxy, а панель держит правило, по которому трафик клиентов роутера (redirect/tproxy) идёт через этот балансировщик.&#10;Xray сам выбирает узел с наименьшей задержкой, а если живых узлов нет, пускает трафик напрямую.&#10;Выключи, если подписка нужна только в других балансировщиках, отмеченных ниже.&#10;Работает только вместе с «Замером»: при включении «Пула» он включается сам.">
                        <input id="outbounds-subscriptions-routing-auto-rule" type="checkbox" checked aria-label="Пул">
                        <span class="dt-switch-slider" aria-hidden="true"></span><span class="xk-sub-switch-label">Пул</span>
                      </label>
                      <label class="dt-switch xk-sub-check xk-sub-mark-switch" aria-label="Entware mark 255" data-tooltip="Ставить sockopt.mark=255 на все узлы подписки — нужно для проксирования трафика Entware."><input id="outbounds-subscriptions-entware-mark-btn" type="checkbox" aria-label="Entware mark 255"><span class="dt-switch-slider" aria-hidden="true"></span><span class="xk-sub-switch-label">mark 255</span></label>
                      <label class="xk-sub-routing-mode" for="outbounds-subscriptions-routing-mode">
                        <span class="xk-sub-inline-label">Применение</span>
                        <select id="outbounds-subscriptions-routing-mode" class="xray-log-filter" title="Режим маршрутизации подписки" data-tooltip-multiline data-tooltip="Как подписка уживается с твоим основным сервером&#10;Рядом с моим сервером: ничего твоего не трогаем. Остальной трафик идёт через самый быстрый узел, и твой сервер vless-reality тоже участвует в выборе. Сайты, которые ты сам направил на свой сервер, так и ходят через него. Выбирай, если сомневаешься.&#10;Мои правила — через пул: правила «сайт → мой сервер» тоже переводятся на самый быстрый узел. Правила со своим ruleTag не трогаются. Вернёшь «Рядом с моим сервером» — правила вернутся как были.&#10;Только подписка: твой сервер больше не нужен — весь проксируемый трафик, в том числе по твоим правилам, идёт только через узлы подписки. Правила на direct, block и dns остаются. Выйдешь из режима — убранные серверы и правила вернутся на место; то, что ты за это время поправил сам, панель не затрёт и скажет об этом.">
                          <option value="safe-fallback">Рядом с моим сервером</option>
                          <option value="migrate-vless-rules">Мои правила — через пул</option>
                          <option value="subscription-only">Только подписка</option>
                        </select>
                      </label>
                    </div>
                    <span id="outbounds-subscriptions-pool-warning" class="xk-sub-field-note xk-sub-wide xk-sub-pool-warning" role="alert" hidden></span>
                    <div class="xk-sub-balancers">
                      <div class="xk-sub-balancers-head">
                        <span class="xk-pool-fieldlabel">Найденные балансировщики</span>
                        <span id="outbounds-subscriptions-routing-balancers-note" class="xk-sub-field-note xk-sub-balancers-note" hidden></span>
                      </div>
                      <div id="outbounds-subscriptions-routing-balancers" class="xk-sub-balancers-list"></div>
                    </div>
                      </div>
                    </details>
                  </form>
                </section>

                <section class="xk-sub-panel xk-sub-list-panel">
                  <div class="xk-sub-panelhead">
                    <div>
                      <div class="xk-pool-kicker">Список</div>
                      <div class="terminal-menu-title" style="margin:0;">Файлы узлов</div>
                    </div>
                    <button type="button" id="outbounds-subscriptions-new-btn" class="btn-primary btn-compact xk-sub-mobile-new">Новая подписка</button>
                    <div class="xk-sub-list-head-actions">
                      <div id="outbounds-subscriptions-summary" class="xk-pool-summary">0</div>
                      <button type="button" id="outbounds-subscriptions-refresh-due-btn" class="btn-secondary btn-compact" title="Обновить просроченные" data-tooltip-multiline data-tooltip="Обновить одной пачкой&#10;Скачивает подписки, у которых наступил срок, и те, что сохранены без «Сразу» и ещё ни разу не скачивались.&#10;Если нужен перезапуск Xray, он выполняется один раз на всю пачку.">${iconHtml('refresh')}<span class="xk-action-label">Обновить просроченные</span><span id="outbounds-subscriptions-refresh-due-count" class="xk-sub-due-count" hidden></span></button>
                      <button type="button" id="outbounds-subscriptions-align-btn" class="btn-secondary btn-compact" title="Выровнять расписание" data-tooltip="Свести время следующего обновления всех подписок к одному моменту, чтобы дальше они обновлялись одной пачкой.">${iconHtml('normalize')}<span class="xk-action-label">Выровнять расписание</span></button>
                      <button type="button" id="outbounds-subscriptions-delete-all-btn" class="btn-secondary btn-compact xk-sub-delete-all" aria-label="Удалить все подписки" data-tooltip-multiline data-tooltip="Удалить все подписки&#10;Стирает все подписки разом и возвращает конфигурацию к вашим серверам. Вернуть удалённое нельзя.&#10;Чтобы отключить подписки на время, используй переключатель «Подписки работают»." hidden>${iconHtml('trash')}</button>
                    </div>
                  </div>
                  <div class="xk-sub-tablewrap">
                    <table class="xk-pool-table xk-sub-table" role="table" aria-label="Файлы узлов">
                      <thead role="rowgroup">
                        <tr role="row">
                          <th scope="col" role="columnheader">Подписка</th>
                          <th scope="col" role="columnheader">Обновление</th>
                          <th scope="col" role="columnheader">Трафик</th>
                          <th scope="col" role="columnheader">Файл и действия</th>
                        </tr>
                      </thead>
                      <tbody id="outbounds-subscriptions-tbody" role="rowgroup"></tbody>
                    </table>
                    <div id="outbounds-subscriptions-empty" class="xk-pool-empty">Подписок пока нет.</div>
                  </div>
                  <div id="outbounds-subscriptions-status" class="modal-hint xk-sub-status" role="status"></div>
                  <div id="outbounds-subscriptions-usage" class="xk-sub-field-note xk-sub-usage" aria-live="polite" hidden></div>
                  <div id="outbounds-subscriptions-native-profiles" class="xk-sub-field-hint" hidden></div>
                </section>
              </div>
              <section id="outbounds-subscriptions-nodes-panel" class="xk-sub-panel xk-sub-node-panel">
                <div class="xk-sub-panelhead">
                  <div>
                    <div class="xk-pool-kicker">Узлы<span id="outbounds-subscriptions-nodes-draft" class="xk-sub-draft-badge" hidden>Черновик · нажми «Сохранить»</span></div>
                    <div id="outbounds-subscriptions-nodes-title" class="terminal-menu-title" style="margin:0;">Серверы подписки</div>
                    <div id="outbounds-subscriptions-nodes-caption" class="xk-sub-muted"></div>
                  </div>
                  <div class="xk-sub-nodes-head-actions">
                    <button type="button" id="outbounds-subscriptions-nodes-show-hidden" class="btn-secondary btn-compact xk-sub-show-hidden-btn" title="Показать скрытые узлы" data-tooltip="Показать узлы, которые сейчас скрыты фильтрами или исключены кнопкой ×. Нажми ещё раз, чтобы снова скрыть их." hidden>${iconHtml('preview')}<span class="xk-action-label">Показать скрытые</span></button>
                    <div id="outbounds-subscriptions-nodes-probe-mode" class="xk-sub-probe-mode" role="group" aria-label="Режим проверки задержки">
                      <button type="button" class="xk-sub-probe-mode-btn is-active" data-probe-mode="tcp" aria-pressed="true" data-tooltip="Проверить доступность TCP-порта, как HAPP. Это не подтверждает работу прокси.">TCP</button>
                      <button type="button" class="xk-sub-probe-mode-btn" data-probe-mode="proxy" aria-pressed="false" data-tooltip="Выполнить контрольный HTTPS-запрос через узел и Xray.">Прокси</button>
                    </div>
                    <button type="button" id="outbounds-subscriptions-nodes-pingall" class="btn-secondary btn-compact xk-sub-icon-btn" title="Пинг всех узлов" data-tooltip="Запустить проверку задержки для всех активных узлов из файла узлов подписки." aria-label="Пинг всех узлов" disabled>
                      ${iconHtml('ping', 'xk-sub-icon-glyph xk-sub-pingall-glyph')}
                      <span class="xk-sub-pingall-spinner" aria-hidden="true"></span>
                      <span class="xk-visually-hidden">Запустить проверку задержки для всех активных узлов</span>
                    </button>
                    <div id="outbounds-subscriptions-nodes-summary" class="xk-pool-summary">0</div>
                  </div>
                </div>
                <button type="button" id="outbounds-subscriptions-nodes-all" class="btn-secondary btn-compact xk-sub-mobile-all" hidden>Все серверы</button>
                <div id="outbounds-subscriptions-nodes-list" class="xk-sub-node-list"></div>
                <div id="outbounds-subscriptions-nodes-empty" class="xk-pool-empty">Список узлов появится после обновления подписки.</div>
              </section>
            </div>
          </div>
        </div>
        <div id="outbounds-subscriptions-request-profile-help-modal" class="modal hidden" data-operator-modal-family="drawer-help" role="dialog" aria-modal="true" aria-label="Справка по профилю запроса подписки">
          <div class="modal-content xk-sub-request-profile-help">
            <div class="modal-header">
              <div>
                <span class="modal-title">Профиль запроса подписки</span>
                <div class="xk-sub-field-hint">HWID, User-Agent и сведения об устройстве</div>
              </div>
              <button type="button" class="modal-close" id="outbounds-subscriptions-request-profile-help-close" title="Закрыть" aria-label="Закрыть справку">${iconHtml('close')}</button>
            </div>
            <div class="modal-body xk-sub-request-profile-help-body">
              <section>
                <h3>Что обязательно</h3>
                <p><strong>Обязательных полей профиля нет.</strong> Обычные подписки работают без него. Пустые значения не отправляются провайдеру.</p>
                <p>Если подписка защищена по HWID или типу приложения, точный набор значений сообщает её провайдер. Чаще всего достаточно HWID и User-Agent.</p>
              </section>
              <section>
                <h3>Режимы</h3>
                <dl>
                  <dt>Авто</dt><dd>Сначала выполняется обычный запрос. Профиль роутера используется только после ответа, похожего на HWID-блокировку.</dd>
                  <dt>Свой профиль</dt><dd>Заполненные значения отправляются сразу при каждом скачивании подписки.</dd>
                  <dt>Не отправлять</dt><dd>Профиль и HWID-заголовки не добавляются к запросу.</dd>
                </dl>
              </section>
              <section>
                <h3>Поля</h3>
                <dl>
                  <dt>HWID</dt><dd>Идентификатор устройства, выданный или ожидаемый провайдером.</dd>
                  <dt>User-Agent</dt><dd>Имя и версия приложения, от имени которого скачивается подписка.</dd>
                  <dt>Платформа</dt><dd>Операционная система: например, <code>Android</code> или <code>iOS</code>.</dd>
                  <dt>Версия OS</dt><dd>Версия системы: например, <code>14</code> или <code>17.6.1</code>.</dd>
                  <dt>Модель</dt><dd>Модель устройства: например, <code>Pixel 8</code> или <code>iPhone15,2</code>.</dd>
                </dl>
              </section>
              <section>
                <h3>Пример для Android</h3>
                <pre><code>User-Agent: Happ/3.18.3/Android/17771400994551771562
Платформа: Android
Версия OS: 14
Модель: Pixel 8</code></pre>
              </section>
              <section>
                <h3>Пример для iPhone</h3>
                <pre><code>User-Agent: Happ/3.18.3/iOS/&lt;идентификатор-устройства&gt;
Платформа: iOS
Версия OS: 17.6.1
Модель: iPhone15,2</code></pre>
                <p class="xk-sub-request-profile-help-note"><strong>Формат User-Agent зависит от провайдера.</strong> Примеры показывают один из возможных форматов мобильного клиента и не являются универсальными пресетами.</p>
              </section>
              <section>
                <h3>Как проверить</h3>
                <ol>
                  <li>Уточните у провайдера точные HWID, User-Agent и необходимые заголовки.</li>
                  <li>Выберите «Свой профиль» и заполните только выданные значения.</li>
                  <li>Нажмите «Скачать подписку» и проверьте ответ. Если доступ запрещён, сверьте значения с рабочим клиентом.</li>
                </ol>
              </section>
            </div>
            <div class="modal-actions">
              <button type="button" id="outbounds-subscriptions-request-profile-help-done" class="btn-primary">Закрыть</button>
            </div>
          </div>
        </div>
        <div id="outbounds-subscriptions-hot-apply-help-modal" class="modal hidden" data-operator-modal-family="drawer-help" role="dialog" aria-modal="true" aria-label="Обновление без перезапуска">
          <div class="modal-content xk-sub-hot-apply-help">
            <div class="modal-header">
              <span class="modal-title">Обновление без перезапуска</span>
              <button type="button" class="modal-close" id="outbounds-subscriptions-hot-apply-help-close" aria-label="Закрыть справку">${iconHtml('close')}</button>
            </div>
            <div class="modal-body xk-sub-hot-apply-help-body">
              <div class="xk-sub-hot-apply-help-intro">
                <span class="xk-sub-hot-apply-help-intro-mark" aria-hidden="true">↻</span>
                <div>
                  <span class="xk-sub-hot-apply-help-kicker">HandlerService · Xray</span>
                  <strong>Меняйте параметры REALITY без остановки активных соединений</strong>
                  <p>SNI и shortId применяются сразу через локальный API. Настройка действует на все подписки в этом окне.</p>
                </div>
              </div>
              <div class="xk-sub-hot-apply-help-grid">
                <section class="xk-sub-hot-apply-help-card is-positive">
                  <div class="xk-sub-hot-apply-help-card-head"><span>01</span><h3>Обновляется сразу</h3></div>
                  <p>SNI и shortId REALITY. Открытые соединения, пулы, leastPing, замер и DNS продолжают работать.</p>
                </section>
                <section class="xk-sub-hot-apply-help-card is-accent">
                  <div class="xk-sub-hot-apply-help-card-head"><span>02</span><h3>Первое включение</h3></div>
                  <p>Панель проверит конфигурацию, настроит локальный API и один раз перезапустит Xray. Официальное ядро и форк Jolymmiles поддерживаются.</p>
                </section>
                <section class="xk-sub-hot-apply-help-card is-warning">
                  <div class="xk-sub-hot-apply-help-card-head"><span>03</span><h3>Когда нужен перезапуск</h3></div>
                  <p>Новые узлы, адреса, ключи, маршруты и узлы с Mux применяются обычным способом.</p>
                </section>
                <section class="xk-sub-hot-apply-help-card is-neutral">
                  <div class="xk-sub-hot-apply-help-card-head"><span>04</span><h3>Что делает переключатель</h3></div>
                  <p>Включает режим для всех подписок. Расписание и загрузку подписок он не меняет. Локальный API остаётся доступен другим функциям.</p>
                </section>
              </div>
              <div class="xk-sub-hot-apply-help-callout">
                <span class="xk-sub-hot-apply-help-callout-label">Важно</span>
                <p>Замена узла в API не атомарна: новое соединение в этот короткий момент может уйти на резервный узел или потребовать повтора. При ошибке панель проверяет откат и возвращает прежнюю конфигурацию.</p>
              </div>
            </div>
            <div class="modal-actions"><button type="button" id="outbounds-subscriptions-hot-apply-help-done" class="btn-primary">Понятно</button></div>
          </div>
        </div>
      `);

      modal = $(SUB_IDS.modal);
      try {
        if (modal && modal.dataset) {
          delete modal.dataset.modalRemember;
          delete modal.dataset.modalNopos;
          delete modal.dataset.modalNodrag;
        }
      } catch (e) {}
      try { subsDecorateActionButtons(modal); } catch (e2) {}
      try { subsRenderRoutingBalancers([]); } catch (e3) {}
      return modal;
    }

    function subsSyncModalLayout() {
      const modal = $(SUB_IDS.modal);
      const content = modal && modal.querySelector ? modal.querySelector('.modal-content') : null;
      if (!modal || !content) return;

      let viewportWidth = 0;
      try {
        viewportWidth = Math.max(
          Number(window.innerWidth || 0),
          Number(document.documentElement && document.documentElement.clientWidth ? document.documentElement.clientWidth : 0)
        );
      } catch (e0) {}

      let width = 0;
      try {
        width = Number(content.getBoundingClientRect ? content.getBoundingClientRect().width : 0);
      } catch (e) {}
      if (!Number.isFinite(width) || width <= 0) {
        try { width = Number(content.offsetWidth || 0); } catch (e2) {}
      }
      const isUserSized = !!(content.dataset && content.dataset.xkDragged === '1');
      const maxReadableWidth = viewportWidth > 0
        ? Math.max(760, Math.min(1560, viewportWidth - 36))
        : 1560;
      const maxViewportWidth = viewportWidth > 0
        ? Math.max(760, viewportWidth - 20)
        : maxReadableWidth;
      const clampWidth = isUserSized ? maxViewportWidth : maxReadableWidth;
      if (width > clampWidth + 1) {
        try {
          content.style.width = `${Math.round(clampWidth)}px`;
          content.style.maxWidth = `${Math.round(clampWidth)}px`;
        } catch (e3) {}
        if (viewportWidth > 0) {
          try {
            const currentLeft = Number.parseFloat(content.style.left || '');
            if (Number.isFinite(currentLeft)) {
              const maxLeft = Math.max(10, viewportWidth - clampWidth - 10);
              if (currentLeft > maxLeft) content.style.left = `${Math.round(maxLeft)}px`;
            }
          } catch (e4) {}
        }
        width = clampWidth;
      }
      if (!isUserSized && width < clampWidth - 1) {
        try {
          content.style.width = `${Math.round(clampWidth)}px`;
          content.style.maxWidth = `${Math.round(clampWidth)}px`;
        } catch (e5) {}
        width = clampWidth;
      }
      const compact = width > 0 ? width < 900 : false;
      const narrow = width > 0 ? width < 720 : false;
      try {
        content.classList.toggle('xk-sub-modal-compact', compact);
        content.classList.toggle('xk-sub-modal-narrow', narrow);
      } catch (e6) {}
    }

    // Remember whether the operator keeps the advanced block expanded. It stays
    // collapsed on a first visit so an empty modal opens compact, and the
    // choice sticks from then on.
    const SUBS_ADVANCED_KEY = 'xkeen_subs_advanced_open';

    function subsAdvancedNode() {
      const form = $(SUB_IDS.form);
      return form && form.querySelector ? form.querySelector('.xk-sub-advanced') : null;
    }

    function subsRestoreAdvancedState() {
      const advanced = subsAdvancedNode();
      if (!advanced) return;
      try {
        if (!window.localStorage) return;
        advanced.open = localStorage.getItem(SUBS_ADVANCED_KEY) === '1';
      } catch (e) {}
    }

    function subsStoreAdvancedState(open) {
      try {
        if (window.localStorage) localStorage.setItem(SUBS_ADVANCED_KEY, open ? '1' : '0');
      } catch (e) {}
    }

    function subsShowMobileView(view, focus = false) {
      const modal = $(SUB_IDS.modal);
      subsCloseRowActions(subsActiveRowActions(modal), false);
      modal.dataset.subView = view;
      for (const button of modal.querySelectorAll('.xk-sub-mobile-nav button')) {
        const selected = button.dataset.subView === view;
        button.setAttribute('aria-pressed', String(selected));
        if (selected && focus) button.focus({ preventScroll: true });
      }
      modal.querySelector('.modal-body').scrollTop = 0;
      if (view === 'nodes' && !_subscriptionEditId && !_subscriptionPreview) subsRenderNodeList();
    }

    function subsShow(show) {
      const modal = subsEnsureModal();
      if (!modal) return;
      if (!show) {
        xrayHideDelayHistory();
        subsCloseRowActions(subsActiveRowActions(modal), false);
      }
      try {
        if (show) modal.classList.remove('hidden');
        else modal.classList.add('hidden');
      } catch (e) {}
      if (show) {
        try { subsRestoreAdvancedState(); } catch (e4) {}
        const apply = () => {
          try { subsSyncModalLayout(); } catch (e2) {}
        };
        try {
          requestAnimationFrame(() => requestAnimationFrame(apply));
        } catch (e3) {
          apply();
        }
      }
      try { syncXkeenBodyScrollLock(!!show); } catch (e2) {}
    }

    function subsShowHelp(show, kind = 'requestProfile') {
      const helpModal = $(SUB_IDS[kind + 'HelpModal']);
      if (!helpModal) return;
      try {
        if (show) helpModal.classList.remove('hidden');
        else helpModal.classList.add('hidden');
      } catch (e) {}
      const subscriptionsModal = $(SUB_IDS.modal);
      const subscriptionsOpen = !!(subscriptionsModal && !subscriptionsModal.classList.contains('hidden'));
      try { syncXkeenBodyScrollLock(!!show || subscriptionsOpen); } catch (e2) {}
      if (show) {
        try { $(SUB_IDS[kind + 'HelpClose']).focus(); } catch (e3) {}
      } else {
        try { $(SUB_IDS[kind + 'Help']).focus(); } catch (e4) {}
      }
    }

    function subsSetStatusContent(el, msg, opts) {
      if (!el) return;
      const text = String(msg || '');
      const hasMsg = !!text.trim();
      const busy = !!(opts && opts.busy);
      el.innerHTML = '';
      if (!hasMsg) return;
      if (busy) {
        const wrap = document.createElement('span');
        wrap.className = 'xk-status-inline is-busy';
        const spinner = document.createElement('span');
        spinner.className = 'xk-inline-spinner';
        spinner.setAttribute('aria-hidden', 'true');
        const content = document.createElement('span');
        content.className = 'xk-status-message';
        content.textContent = text;
        wrap.appendChild(spinner);
        wrap.appendChild(content);
        el.appendChild(wrap);
        return;
      }
      el.innerHTML = subsRenderStatusLine(text);
      appendHappDecryptorCardLink(el, text);
    }

    function subsSetStatus(msg, isErr, isOk, opts) {
      const el = $(SUB_IDS.status);
      if (!el) return;
      try {
        subsSetStatusContent(el, String(msg || ''), opts);
        if (isErr) appendProviderDiagnosticsHint(el, msg, 'xray', SUB_IDS.url);
        const warning = !isErr && !!(opts && opts.warning);
        el.classList.toggle('is-error', !!isErr);
        el.classList.toggle('is-warning', warning);
        el.classList.toggle('is-success', !isErr && !warning && !!isOk);
        el.classList.toggle('is-busy', !!(msg && String(msg).trim()) && !!(opts && opts.busy));
        if (msg && String(msg).trim() && opts && opts.busy) el.setAttribute('aria-busy', 'true');
        else el.removeAttribute('aria-busy');
      } catch (e) {}
    }

    function subsFormatTime(ts) {
      const n = Number(ts || 0);
      if (!Number.isFinite(n) || n <= 0) return '—';
      try {
        return new Date(n * 1000).toLocaleString();
      } catch (e) {
        return String(Math.round(n));
      }
    }

    function subsFormatClockTime(ts) {
      const n = Number(ts || 0);
      if (!Number.isFinite(n) || n <= 0) return '—';
      try {
        return new Date(n * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
      } catch (e) {
        return subsFormatTime(ts);
      }
    }

    function subsNodePingStateKey(subId, nodeKey, mode) {
      return String(subId || '') + '::' + String(mode || _subscriptionProbeMode) + '::' + String(nodeKey || '');
    }

    function subsNodeLatencyMap(sub, mode) {
      const field = String(mode || _subscriptionProbeMode) === 'tcp' ? 'node_tcp_latency' : 'node_latency';
      const raw = sub && typeof sub === 'object' ? sub[field] : null;
      return raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
    }

    function subsNodeLatencyEntry(sub, nodeKey, mode) {
      const key = String(nodeKey || '').trim();
      if (!key) return null;
      const map = subsNodeLatencyMap(sub, mode);
      const entry = map[key];
      return entry && typeof entry === 'object' ? entry : null;
    }

    function subsNodeSupportsTcpProbe(node) {
      const transport = String(node && node.transport || '').trim().toLowerCase();
      const protocol = String(node && node.protocol || '').trim().toLowerCase();
      const unsupported = new Set(['hysteria', 'hysteria2', 'hy2', 'kcp', 'mkcp', 'quic', 'tuic', 'wireguard']);
      return !!(node && node.host && node.port && !unsupported.has(transport) && !unsupported.has(protocol));
    }

    function subsProbeModeLabel() {
      return _subscriptionProbeMode === 'tcp' ? 'TCP' : 'Proxy';
    }

    function subsProbeModeDescription() {
      return _subscriptionProbeMode === 'tcp'
        ? 'TCP-проверка показывает доступность порта, как HAPP; она не подтверждает работу прокси.'
        : 'Proxy-проверка выполняет HTTPS-запрос через Xray и подтверждает реальный трафик.';
    }

    function subsSyncProbeModeControl() {
      const root = $(SUB_IDS.nodesProbeMode);
      if (!root || !root.querySelectorAll) return;
      root.querySelectorAll('[data-probe-mode]').forEach((button) => {
        const active = String(button.getAttribute('data-probe-mode') || '') === _subscriptionProbeMode;
        button.classList.toggle('is-active', active);
        button.setAttribute('aria-pressed', active ? 'true' : 'false');
        button.disabled = !!_subscriptionPingAllBusy;
      });
    }

    function subsSetProbeMode(mode) {
      const next = String(mode || '').trim().toLowerCase();
      if (!['tcp', 'proxy'].includes(next) || next === _subscriptionProbeMode || _subscriptionPingAllBusy) return;
      _subscriptionProbeMode = next;
      xrayHideDelayHistory();
      subsSyncProbeModeControl();
      subsUpdatePingAllBtnState();
      try { subsRenderNodeList(); } catch (e) {}
      subsSetStatus(subsProbeModeDescription(), false, false);
    }

    // Latency checks are HTTPS requests sent *through* the selected node,
    // not ICMP pings. Browser/Python/Xray error strings are implementation
    // details, so the operator sees the outcome and a next action instead.
    function subsProbeFailureInfo(value) {
      const normalized = String(value || '').trim().toLowerCase();
      if (/unexpected_eof|eof occurred in violation|tlsv1_alert|certificate verify|ssl.*handshake|tls.*handshake/.test(normalized)) {
        return {
          summary: 'не получен ответ при защищённом подключении',
          hint: 'Повторите проверку позже или выберите другой узел.',
        };
      }
      if (/connection reset by peer|errno 104|econnreset|connection reset/.test(normalized)) {
        return {
          summary: 'удалённый сервер прервал подключение',
          hint: 'Это может быть временной проблемой узла или его сети. Повторите проверку позже.',
        };
      }
      if (/timed out|timeout|time out/.test(normalized)) {
        return {
          summary: 'узел не ответил за отведённое время',
          hint: 'Проверьте его позднее или используйте другой узел.',
        };
      }
      if (/connection refused|econnrefused/.test(normalized)) {
        return {
          summary: 'сервер отклонил контрольное подключение',
          hint: 'Вероятно, узел временно недоступен. Выберите другой или обновите подписку.',
        };
      }
      if (/network is unreachable|no route to host|name or service not known|temporary failure in name resolution/.test(normalized)) {
        return {
          summary: 'роутер не смог подключиться к контрольному адресу',
          hint: 'Проверьте подключение роутера к интернету и повторите проверку.',
        };
      }
      return {
        summary: 'тестовое подключение через узел не установлено',
        hint: 'Повторите проверку позже или попробуйте другой узел.',
      };
    }

    function subsProbeFailureMessage(value, subject) {
      const info = subsProbeFailureInfo(value);
      const target = String(subject || 'узел').trim();
      return `Проверка через ${target} не завершена: ${info.summary}. ${info.hint}`;
    }

    function subsProbeBatchFailureMessage(value, subject) {
      const info = subsProbeFailureInfo(value);
      const target = String(subject || 'узлов').trim();
      return `Проверка ${target} не завершена: ${info.summary}. ${info.hint}`;
    }

    function subsProbeFailureTooltip(value) {
      const info = subsProbeFailureInfo(value);
      return [
        `Проверка подключения не завершена: ${info.summary}.`,
        info.hint,
        'Проверка идёт через узел к контрольному HTTPS-адресу. Её сбой не обязательно означает, что сам узел не работает.',
      ].join('\n');
    }

    function subsProbeFailureCountText(count) {
      const value = Math.max(0, Math.floor(Number(count) || 0));
      const mod100 = value % 100;
      const mod10 = value % 10;
      const noun = mod100 >= 11 && mod100 <= 14
        ? 'узлов'
        : (mod10 === 1 ? 'узел' : (mod10 >= 2 && mod10 <= 4 ? 'узла' : 'узлов'));
      return `${value} ${noun} не прошли проверку подключения`;
    }

    function subsNodeLatencyTone(entry, pending, canPing) {
      if (pending) return 'is-pending';
      if (!canPing) return 'is-unavailable';
      const hasDelay = !!(entry && entry.delay_ms != null && entry.delay_ms !== '');
      const delay = hasDelay ? Number(entry.delay_ms) : NaN;
      const status = String(entry && entry.status || '').trim().toLowerCase();
      if (status === 'error') return 'is-check-failed';
      if (Number.isFinite(delay) && delay >= 0) {
        if (xrayDelayEntryIsStale(entry)) return 'is-stale';
        // Keep Xray latency semantics identical to Mihomo cards.
        if (delay <= 250) return 'is-good';
        if (delay <= 650) return 'is-warning';
        return 'is-bad';
      }
      return 'is-idle';
    }

    function subsNodeLatencyLabel(entry, pending, canPing) {
      if (pending) return '…';
      if (!canPing) return 'n/a';
      const hasDelay = !!(entry && entry.delay_ms != null && entry.delay_ms !== '');
      const delay = hasDelay ? Number(entry.delay_ms) : NaN;
      if (Number.isFinite(delay) && delay >= 0) return `${Math.round(delay)} мс`;
      const status = String(entry && entry.status || '').trim().toLowerCase();
      if (status === 'error') return 'нет ответа';
      return '—';
    }

    function subsNodeLatencyTooltip(entry, pending, canPing) {
      if (pending) return 'Проверяем задержку…';
      if (!canPing) return 'Проверка задержки недоступна.';
      const hasDelay = !!(entry && entry.delay_ms != null && entry.delay_ms !== '');
      const delay = hasDelay ? Number(entry.delay_ms) : NaN;
      const status = String(entry && entry.status || '').trim().toLowerCase();
      if (Number.isFinite(delay) && delay >= 0) {
        if (xrayDelayEntryIsStale(entry)) {
          const checkedAt = xrayDelayCheckedAtMs(entry);
          const age = checkedAt > 0 ? ` · ${xrayDelayAgeLabel(checkedAt)} назад` : '';
          return `Последняя задержка: ${Math.round(delay)} мс${age} (устарела). Нажмите, чтобы проверить снова.`;
        }
        return `${Math.round(delay)} мс · нажмите, чтобы проверить снова.`;
      }
      if (status === 'error') return 'Нет ответа. Нажмите, чтобы повторить.';
      return 'Задержка не измерена. Нажмите, чтобы проверить.';
    }

    function xrayDelayCheckedAtMs(entry) {
      const raw = Number(entry && (entry.checked_at != null ? entry.checked_at : entry.checkedAt));
      if (!Number.isFinite(raw) || raw <= 0) return 0;
      return raw >= 1e12 ? raw : raw * 1000;
    }

    function xrayDelayEntryIsStale(entry, now = Date.now()) {
      const checkedAt = xrayDelayCheckedAtMs(entry);
      return checkedAt > 0 && Number(now) >= checkedAt + XRAY_DELAY_FRESHNESS_TTL_MS;
    }

    function xrayDelayAgeLabel(timestamp) {
      const elapsed = Math.max(0, Date.now() - Number(timestamp || 0));
      if (elapsed < 60 * 1000) return '<1м';
      if (elapsed < 60 * 60 * 1000) return `${Math.floor(elapsed / (60 * 1000))}м`;
      if (elapsed < 24 * 60 * 60 * 1000) return `${Math.floor(elapsed / (60 * 60 * 1000))}ч`;
      return `${Math.floor(elapsed / (24 * 60 * 60 * 1000))}д`;
    }

    function xrayLatencyEntries() {
      const entries = [];
      const collect = (latency) => {
        if (!latency || typeof latency !== 'object' || Array.isArray(latency)) return;
        Object.values(latency).forEach((entry) => {
          if (entry && typeof entry === 'object') entries.push(entry);
        });
      };
      collect(_outboundsNodeLatency);
      collect(_outboundsNodeTcpLatency);
      _subscriptions.forEach((sub) => {
        collect(subsNodeLatencyMap(sub, 'proxy'));
        collect(subsNodeLatencyMap(sub, 'tcp'));
      });
      return entries;
    }

    function scheduleXrayDelayFreshnessRender() {
      if (_xrayDelayFreshnessTimer) window.clearTimeout(_xrayDelayFreshnessTimer);
      _xrayDelayFreshnessTimer = 0;
      const now = Date.now();
      let nextExpiry = Number.POSITIVE_INFINITY;
      xrayLatencyEntries().forEach((entry) => {
        const delay = Number(entry && entry.delay_ms);
        const checkedAt = xrayDelayCheckedAtMs(entry);
        const expiry = checkedAt + XRAY_DELAY_FRESHNESS_TTL_MS;
        if (Number.isFinite(delay) && delay >= 0 && checkedAt > 0 && expiry > now && expiry < nextExpiry) {
          nextExpiry = expiry;
        }
      });
      if (!Number.isFinite(nextExpiry)) return;
      _xrayDelayFreshnessTimer = window.setTimeout(() => {
        _xrayDelayFreshnessTimer = 0;
        try { outboundsRenderNodeList(); } catch (e) {}
        const modal = $(SUB_IDS.modal);
        if (modal && !modal.classList.contains('hidden')) {
          try { subsRenderNodeList(); } catch (e2) {}
        }
      }, Math.max(1, nextExpiry - now + 25));
    }

    function xrayDelayTone(delay) {
      const value = Number(delay);
      if (!Number.isFinite(value) || value < 0) return 'failed';
      if (value <= 250) return 'good';
      if (value <= 650) return 'warning';
      return 'bad';
    }

    function xrayDelayHistoryEntries(entry) {
      if (!entry || typeof entry !== 'object') return [];
      const rawHistory = Array.isArray(entry.history) && entry.history.length
        ? entry.history
        : [entry];
      return rawHistory.reduce((rows, item) => {
        if (!item || typeof item !== 'object') return rows;
        const delay = Number(item.delay_ms);
        const status = String(item.status || '').trim().toLowerCase();
        const checkedAt = Number(item.checked_at);
        if (!(Number.isFinite(delay) && delay >= 0) && !status && !(Number.isFinite(checkedAt) && checkedAt > 0)) return rows;
        rows.push({
          delay: Number.isFinite(delay) && delay >= 0 ? Math.round(delay) : null,
          status: status || (Number.isFinite(delay) && delay >= 0 ? 'ok' : 'unknown'),
          checkedAt: Number.isFinite(checkedAt) && checkedAt > 0 ? checkedAt : 0,
        });
        return rows;
      }, []).slice(0, XRAY_DELAY_HISTORY_LIMIT);
    }

    function xrayFormatDelayHistoryTime(value) {
      const seconds = Number(value);
      if (!Number.isFinite(seconds) || seconds <= 0) return 'время неизвестно';
      const date = new Date(seconds * 1000);
      if (Number.isNaN(date.getTime())) return 'время неизвестно';
      const pad = (number) => String(number).padStart(2, '0');
      return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
        + ` ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
    }

    function xrayDelayEntryForOwner(owner) {
      const scope = String(owner?.dataset?.xrayDelayScope || '');
      const nodeKey = String(owner?.dataset?.nodeKey || '');
      if (!nodeKey) return null;
      if (scope === 'outbounds') return outboundsNodeLatencyEntry(nodeKey, owner?.dataset?.probeMode || 'proxy');
      if (scope === 'subscription') {
        const sub = subsFindById(owner?.dataset?.subId || '');
        return subsNodeLatencyEntry(sub, nodeKey, owner?.dataset?.probeMode || 'proxy');
      }
      return null;
    }

    function xrayEnsureDelayHistoryPopover() {
      if (_xrayDelayHistoryPopover?.isConnected) return _xrayDelayHistoryPopover;
      _xrayDelayHistoryPopover = document.createElement('div');
      _xrayDelayHistoryPopover.id = 'xray-delay-history-popover';
      _xrayDelayHistoryPopover.className = 'xk-xray-delay-history-popover';
      _xrayDelayHistoryPopover.setAttribute('role', 'tooltip');
      _xrayDelayHistoryPopover.hidden = true;
      document.body.appendChild(_xrayDelayHistoryPopover);
      return _xrayDelayHistoryPopover;
    }

    function xrayHideDelayHistory() {
      if (_xrayDelayHistoryTimer) window.clearTimeout(_xrayDelayHistoryTimer);
      _xrayDelayHistoryTimer = 0;
      _xrayDelayHistoryOwner?.removeAttribute?.('aria-describedby');
      _xrayDelayHistoryOwner = null;
      if (_xrayDelayHistoryPopover) _xrayDelayHistoryPopover.hidden = true;
    }

    function xrayPositionDelayHistory(owner, popover) {
      const rect = owner.getBoundingClientRect();
      const box = popover.getBoundingClientRect();
      const margin = 10;
      const gap = 8;
      const viewportWidth = Math.max(1, window.innerWidth || document.documentElement.clientWidth || 1);
      const viewportHeight = Math.max(1, window.innerHeight || document.documentElement.clientHeight || 1);
      const position = rect.top >= box.height + gap + margin ? 'top' : 'bottom';
      let left = rect.right - box.width;
      left = Math.max(margin, Math.min(left, viewportWidth - box.width - margin));
      let top = position === 'top' ? rect.top - box.height - gap : rect.bottom + gap;
      top = Math.max(margin, Math.min(top, viewportHeight - box.height - margin));
      popover.dataset.position = position;
      popover.style.left = `${Math.round(left)}px`;
      popover.style.top = `${Math.round(top)}px`;
    }

    function xrayShowDelayHistory(owner) {
      if (!owner?.isConnected) return;
      const history = xrayDelayHistoryEntries(xrayDelayEntryForOwner(owner));
      if (!history.length) return;
      const popover = xrayEnsureDelayHistoryPopover();
      const rows = history.map((entry) => {
        const hasDelay = Number.isFinite(entry.delay);
        const label = hasDelay ? `${entry.delay} мс` : 'нет ответа';
        const tone = hasDelay ? xrayDelayTone(entry.delay) : 'failed';
        return `<div class="xk-xray-delay-history-row">
          <time>${escapeHtml(xrayFormatDelayHistoryTime(entry.checkedAt))}</time>
          <strong data-delay-tone="${escapeHtml(tone)}">${escapeHtml(label)}</strong>
        </div>`;
      }).join('');
      popover.innerHTML = `<div class="xk-xray-delay-history-title">История задержки</div>
        <div class="xk-xray-delay-history-list">${rows}</div>
        <div class="xk-xray-delay-history-hint">Нажмите на значение, чтобы проверить снова.</div>`;
      popover.hidden = false;
      owner.setAttribute('aria-describedby', popover.id);
      xrayPositionDelayHistory(owner, popover);
    }

    function xrayScheduleDelayHistory(owner, immediate) {
      xrayHideDelayHistory();
      _xrayDelayHistoryOwner = owner;
      _xrayDelayHistoryTimer = window.setTimeout(() => {
        _xrayDelayHistoryTimer = 0;
        if (_xrayDelayHistoryOwner === owner) xrayShowDelayHistory(owner);
      }, immediate ? 0 : XRAY_DELAY_HISTORY_HOVER_MS);
    }

    function wireXrayDelayHistory() {
      if (_xrayDelayHistoryBound) return;
      _xrayDelayHistoryBound = true;
      document.addEventListener('pointerover', (event) => {
        if (event.pointerType && event.pointerType !== 'mouse') return;
        const owner = event.target?.closest?.('[data-xray-delay-history]');
        if (!owner || owner === _xrayDelayHistoryOwner) return;
        xrayScheduleDelayHistory(owner, false);
      });
      document.addEventListener('pointerout', (event) => {
        const owner = event.target?.closest?.('[data-xray-delay-history]');
        if (!owner || owner !== _xrayDelayHistoryOwner) return;
        if (event.relatedTarget && owner.contains(event.relatedTarget)) return;
        xrayHideDelayHistory();
      });
      document.addEventListener('focusin', (event) => {
        const owner = event.target?.closest?.('[data-xray-delay-history]');
        if (owner) xrayScheduleDelayHistory(owner, true);
      });
      document.addEventListener('focusout', (event) => {
        if (event.target?.closest?.('[data-xray-delay-history]')) xrayHideDelayHistory();
      });
      window.addEventListener('scroll', xrayHideDelayHistory, true);
      window.addEventListener('resize', xrayHideDelayHistory, true);
    }

    function xrayNodeProbeHtml(options) {
      const opts = options && typeof options === 'object' ? options : {};
      const nodeKey = escapeHtml(String(opts.nodeKey || ''));
      const nodeTag = escapeHtml(String(opts.nodeTag || ''));
      const label = String(opts.label || '—');
      const tone = String(opts.tone || 'is-idle').replace(/^is-/, '') || 'idle';
      const tooltip = escapeHtml(String(opts.tooltip || 'Проверить задержку узла.'));
      const pending = !!opts.pending;
      const canPing = !!opts.canPing;
      const extraClass = escapeHtml(String(opts.extraClass || ''));
      const scope = escapeHtml(String(opts.scope || ''));
      const subId = escapeHtml(String(opts.subId || ''));
      const probeMode = escapeHtml(String(opts.probeMode || 'proxy'));
      const hasHistory = xrayDelayHistoryEntries(opts.entry).length > 0;
      const statusIcon = pending
        ? 'loading'
        : (tone === 'check-failed' || tone === 'error'
          ? 'alert'
          : (tone === 'unavailable' ? 'server-off' : (tone === 'idle' ? 'bolt' : '')));
      const content = statusIcon
        ? `<span class="xk-visually-hidden">${escapeHtml(label)}</span>${iconHtml(statusIcon)}`
        : escapeHtml(label);
      const disabled = pending || !canPing;
      const historyData = hasHistory
        ? `data-xray-delay-history="1" data-xray-delay-scope="${scope}" data-tooltip-silent="1"`
        : `data-tooltip="${tooltip}"`;
      return `<button type="button" class="xk-xray-node-probe xk-sub-node-latency xk-sub-node-ping ${extraClass}${pending ? ' is-busy' : ''}"
        data-node-key="${nodeKey}" data-probe-mode="${probeMode}" ${nodeTag ? `data-node-tag="${nodeTag}"` : ''} ${subId ? `data-sub-id="${subId}"` : ''}
        data-probe-tone="${escapeHtml(tone)}" ${historyData}
        aria-label="${escapeHtml(pending ? 'Проверяется задержка узла' : `Проверить задержку узла: ${label}`)}"
        ${pending ? 'aria-busy="true"' : ''} ${disabled ? 'disabled' : ''}>${content}</button>`;
    }

    function subsShortUrl(url) {
      const raw = String(url || '');
      if (!raw) return '';
      try {
        const u = new URL(raw);
        const path = String(u.pathname || '').replace(/\/+$/g, '');
        const parts = path.split('/').filter(Boolean);
        if (!parts.length) return u.hostname;
        // Две подписки одного провайдера различает хвост пути, а не его начало:
        // середину сворачиваем, последний сегмент оставляем целиком.
        const tail = parts[parts.length - 1];
        const short = tail.length > 18 ? tail.slice(0, 17) + '…' : tail;
        return u.hostname + (parts.length > 1 ? '/…/' : '/') + short;
      } catch (e) {}
      return raw.length > 42 ? raw.slice(0, 39) + '…' : raw;
    }

    function subsTrimUrlToken(token) {
      let url = String(token || '');
      let trailing = '';
      while (url && /[),.;!?]$/.test(url)) {
        trailing = url.slice(-1) + trailing;
        url = url.slice(0, -1);
      }
      return { url, trailing };
    }

    function subsRenderUrlToken(url, opts) {
      const full = String(url || '');
      if (!full) return '';
      const short = subsShortUrl(full) || full;
      const className = String(opts && opts.className || 'xk-sub-link').trim() || 'xk-sub-link';
      const shortEscaped = escapeHtml(short);
      return `<span class="${escapeHtml(className)}"><code>${shortEscaped}</code></span>`;
    }

    function subsRenderUrlLine(line, opts) {
      const renderUrl = opts && typeof opts.renderUrl === 'function'
        ? opts.renderUrl
        : subsRenderUrlToken;
      const raw = String(line || '');
      if (!raw) return '';
      const urlRe = /\b(?:[a-z][a-z0-9+.-]*):\/\/[^\s<>"']+/gi;
      let html = '';
      let lastIndex = 0;
      let matched = false;
      raw.replace(urlRe, (match, offset) => {
        const index = Number(offset);
        if (!Number.isFinite(index)) return match;
        matched = true;
        html += escapeHtml(raw.slice(lastIndex, index));
        const token = subsTrimUrlToken(match);
        html += token.url ? renderUrl(token.url) : escapeHtml(match);
        html += escapeHtml(token.trailing);
        lastIndex = index + match.length;
        return match;
      });
      if (!matched) return escapeHtml(raw);
      html += escapeHtml(raw.slice(lastIndex));
      return html;
    }

    function subsRenderStatusUrl(url) {
      return subsRenderUrlToken(url);
    }

    function subsRenderStatusLine(line) {
      return subsRenderUrlLine(line, { renderUrl: subsRenderStatusUrl });
    }

    function subsGeneratedFilePath(file) {
      const name = String(file || '').trim();
      if (!name) return '';
      const dir = String(_fragmentDir || '/opt/etc/xray/configs').replace(/\/+$/g, '');
      return dir + '/' + name;
    }

    function subsParseExcludedKeys(raw) {
      const text = String(raw || '').trim();
      if (!text) return [];
      try {
        const parsed = JSON.parse(text);
        return Array.isArray(parsed)
          ? Array.from(new Set(parsed.map((item) => String(item || '').trim()).filter(Boolean)))
          : [];
      } catch (e) {
        return [];
      }
    }

    function subsGetExcludedKeysValue() {
      try {
        return subsParseExcludedKeys($(SUB_IDS.excludedKeys).value);
      } catch (e) {
        return [];
      }
    }

    function subsSetExcludedKeysValue(items) {
      const values = Array.from(new Set((Array.isArray(items) ? items : []).map((item) => String(item || '').trim()).filter(Boolean)));
      try { $(SUB_IDS.excludedKeys).value = JSON.stringify(values); } catch (e) {}
      return values;
    }

    function subsCurrentDraftFor(sub) {
      const s = sub && typeof sub === 'object' ? sub : {};
      const currentId = String(_subscriptionEditId || '');
      const subId = String(s.id || '');
      // Match by id when both are non-empty. Also treat the preview/draft case
      // (both ids empty + an active preview) as "current" so the form's live
      // filters and the hidden excluded-keys input drive what's rendered.
      const isCurrent = currentId === subId && (currentId !== '' || !!_subscriptionPreview);
      return {
        nameFilter: isCurrent ? String(($(SUB_IDS.nameFilter) && $(SUB_IDS.nameFilter).value) || '').trim() : String(s.name_filter || '').trim(),
        typeFilter: isCurrent ? String(($(SUB_IDS.typeFilter) && $(SUB_IDS.typeFilter).value) || '').trim() : String(s.type_filter || '').trim(),
        transportFilter: isCurrent ? String(($(SUB_IDS.transportFilter) && $(SUB_IDS.transportFilter).value) || '').trim() : String(s.transport_filter || '').trim(),
        excludedKeys: isCurrent ? subsGetExcludedKeysValue() : (Array.isArray(s.excluded_node_keys) ? s.excluded_node_keys.map((item) => String(item || '').trim()).filter(Boolean) : []),
      };
    }

    function subsDeprecatedTransportNote(transport, enabled) {
      const value = String(transport || '').trim().toLowerCase();
      if (value !== 'grpc') return '';
      if (enabled) {
        return 'Xray считает транспорт gRPC устаревшим и рекомендует XHTTP (stream-up H2).';
      }
      return 'Если этот узел попадёт в файл узлов, Xray предупредит, что транспорт gRPC устарел, и порекомендует XHTTP.';
    }

    function subsSyncSelection() {
      const tbody = $(SUB_IDS.tbody);
      if (!tbody) return;
      Array.from(tbody.querySelectorAll('tr[data-sub-id]')).forEach((row) => {
        row.classList.toggle('is-selected', String(row.getAttribute('data-sub-id') || '') === String(_subscriptionEditId || ''));
      });
    }

    function subsNodeReasonCodes(node, draft, compiled) {
      const reasons = [];
      const excluded = compiled.excluded;
      const key = String(node && node.key ? node.key : '').trim();
      const name = String(node && node.name ? node.name : '').trim();
      const protocol = String(node && node.protocol ? node.protocol : '').trim().toLowerCase();
      const transport = String(node && node.transport ? node.transport : '').trim().toLowerCase();
      if (key && excluded.has(key)) reasons.push('manual');
      reasons.push(...(compiled.reasons[key] || []));
      return reasons;
    }

    function subsNodeReasonLabel(reasons) {
      const list = Array.isArray(reasons) ? reasons : [];
      if (!list.length) return 'включён';
      if (list.includes('manual')) return 'исключён вручную';
      if (list.includes('unavailable')) return 'не добавлен в файл узлов';
      if (list.includes('transport')) return 'скрыт фильтром транспорта';
      if (list.includes('type')) return 'скрыт фильтром протокола';
      if (list.includes('name')) return 'скрыт фильтром имени';
      return 'скрыт фильтром';
    }

    function subsFilterSummary(sub) {
      const s = sub && typeof sub === 'object' ? sub : {};
      const parts = [];
      const nameFilter = String(s.name_filter || '').trim();
      const typeFilter = String(s.type_filter || '').trim();
      const transportFilter = String(s.transport_filter || '').trim();
      if (nameFilter) parts.push('имя~' + nameFilter);
      if (typeFilter) parts.push('тип~' + typeFilter);
      if (transportFilter) parts.push('transport~' + transportFilter);
      return parts.join(' · ');
    }

    function subsIntervalSummary(sub) {
      const s = sub && typeof sub === 'object' ? sub : {};
      if (s.schedule_mode === 'cron') return describeSchedule(s.cron_expression);
      const interval = Number(s.interval_hours || SUB_DEFAULT_INTERVAL_HOURS);
      const profileInterval = Number(s.profile_update_interval_hours || 0);
      const safeInterval = Number.isFinite(interval) && interval > 0 ? interval : SUB_DEFAULT_INTERVAL_HOURS;
      const parts = [`Каждые ${safeInterval} ч`];
      if (Number.isFinite(profileInterval) && profileInterval > 0 && profileInterval !== safeInterval) {
        parts.push(`провайдер советует ${profileInterval} ч`);
      }
      return parts.join(' · ');
    }

    function subsTimestamp(value) {
      const ts = Number(value || 0);
      return Number.isFinite(ts) && ts > 0 ? ts : 0;
    }

    function subsLastUpdateTs(sub) {
      const s = sub && typeof sub === 'object' ? sub : {};
      return subsTimestamp(s.last_update_ts || s.updated_ts);
    }

    // Время сохранения записи — не скачивание: по нему подписка без единого
    // узла выглядела бы работающей. Признак тот же, что у сервера в
    // «Обновить просроченные».
    function subsDownloadTs(sub) {
      const s = sub && typeof sub === 'object' ? sub : {};
      return subsTimestamp(s.last_update_ts);
    }

    function subsNowTs() {
      return Math.floor(Date.now() / 1000);
    }

    function subsIsDue(sub, nowTs) {
      const s = sub && typeof sub === 'object' ? sub : {};
      if (s.enabled === false) return false;
      const nextTs = subsTimestamp(s.next_update_ts);
      const currentTs = subsTimestamp(nowTs) || subsNowTs();
      return nextTs > 0 && nextTs <= currentTs;
    }

    function subsTruthyHeader(value) {
      const text = String(value == null ? '' : value).trim().toLowerCase();
      return !!text && !['0', 'false', 'no', 'off', 'none', 'null'].includes(text);
    }

    function subsPlainObject(value) {
      return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    }

    function subsHwidLimitSummary(info) {
      const data = subsPlainObject(info);
      const summary = String(data.summary || '').trim();
      if (summary) return summary;
      const used = Number(data.used);
      const limit = Number(data.limit);
      if (Number.isFinite(used) && Number.isFinite(limit) && limit > 0) return `${used}/${limit}`;
      if (Number.isFinite(limit) && limit > 0) return `limit ${limit}`;
      const remaining = Number(data.remaining);
      if (Number.isFinite(remaining)) return `remaining ${remaining}`;
      return '';
    }

    function subsHwidDiagnostics(sub) {
      const s = subsPlainObject(sub);
      const headers = subsPlainObject(s.last_hwid_response_headers || s.hwid_response_headers);
      const info = subsPlainObject(s.last_hwid_limit_info || s.hwid_limit_info);
      const mode = String(s.last_fetch_mode || s.fetch_mode || '').trim();
      const sourceFormat = String(s.last_source_format || s.source_format || '').trim();
      const lines = [];
      const summary = subsHwidLimitSummary(info);
      const statusParts = [];

      if (subsTruthyHeader(headers['x-hwid-active'])) statusParts.push('HWID-лимит активен');
      if (subsTruthyHeader(headers['x-hwid-not-supported'])) statusParts.push('HWID не принят или не поддержан');
      if (subsTruthyHeader(headers['x-hwid-max-devices-reached']) || subsTruthyHeader(headers['x-hwid-limit'])) {
        statusParts.push('лимит устройств исчерпан');
      }
      if (statusParts.length) lines.push(`Провайдер сообщил: ${Array.from(new Set(statusParts)).join('; ')}.`);
      if (summary) lines.push(`Устройства: ${summary}.`);
      if (mode && mode !== 'direct') lines.push(`Загрузка выполнена в режиме ${mode}.`);
      if (sourceFormat === 'hwid-placeholder') {
        lines.push('Вместо реальных Xray-узлов пришла HWID-заглушка; узлы не созданы.');
      }

      const reached = !!(
        info.reached
        || subsTruthyHeader(headers['x-hwid-limit'])
        || subsTruthyHeader(headers['x-hwid-max-devices-reached'])
      );
      const hasHeaders = Object.keys(headers).some((key) => key.indexOf('x-hwid-') === 0);
      return {
        active: lines.length > 0 || hasHeaders || mode === 'hwid' || mode === 'happ_hwid',
        reached,
        summary,
        lines,
      };
    }

    function subsIsHwidWarning(line) {
      const text = String(line || '').trim();
      const low = text.toLowerCase();
      return low.includes('hwid') || text.includes('заглуш');
    }

    function subsRelativeUpdateLabel(ts, nowTs) {
      const stamp = subsTimestamp(ts);
      const currentTs = subsTimestamp(nowTs) || subsNowTs();
      if (!stamp || !currentTs) return '';
      const delta = Math.max(0, currentTs - stamp);
      if (delta < 45) return 'обновлено только что';
      if (delta < 3600) return `обновлено ${Math.max(1, Math.floor(delta / 60))} мин назад`;
      if (delta < 86400) return `обновлено ${Math.max(1, Math.floor(delta / 3600))} ч назад`;
      return `обновлено ${Math.max(1, Math.floor(delta / 86400))} д назад`;
    }

    function subsOperationalRank(sub, nowTs) {
      const s = sub && typeof sub === 'object' ? sub : {};
      const hasError = s.last_ok === false;
      const due = subsIsDue(s, nowTs);
      if (hasError && due) return 0;
      if (hasError) return 1;
      if (due) return 2;
      if (subsDownloadTs(s) <= 0) return 3;
      return 4;
    }

    function subsCompareSubscriptions(a, b, nowTs) {
      const rankDiff = subsOperationalRank(a, nowTs) - subsOperationalRank(b, nowTs);
      if (rankDiff) return rankDiff;

      const aDue = subsIsDue(a, nowTs);
      const bDue = subsIsDue(b, nowTs);
      if (aDue || bDue) {
        const aNext = subsTimestamp(a && a.next_update_ts) || Number.MAX_SAFE_INTEGER;
        const bNext = subsTimestamp(b && b.next_update_ts) || Number.MAX_SAFE_INTEGER;
        if (aNext !== bNext) return aNext - bNext;
      }

      const updatedDiff = subsLastUpdateTs(b) - subsLastUpdateTs(a);
      if (updatedDiff) return updatedDiff;

      const aLabel = String((a && (a.tag || a.name || a.id)) || '').trim();
      const bLabel = String((b && (b.tag || b.name || b.id)) || '').trim();
      return aLabel.localeCompare(bLabel, 'ru');
    }

    function subsSortSubscriptions(items) {
      const list = Array.isArray(items) ? items.slice() : [];
      const nowTs = subsNowTs();
      return list.sort((a, b) => subsCompareSubscriptions(a, b, nowTs));
    }

    function subsNodeWord(count) {
      const n = Math.abs(Number(count) || 0);
      const tail = n % 100;
      if (tail >= 11 && tail <= 14) return 'узлов';
      switch (n % 10) {
        case 1: return 'узел';
        case 2:
        case 3:
        case 4: return 'узла';
        default: return 'узлов';
      }
    }

    // Состояние подписки словом: «OK · 2» не говорило ни что такое OK, ни что
    // за число рядом. Беда, просроченный срок и время обновления жили
    // отдельными бейджами и повторяли друг друга -- теперь всё здесь.
    function subsStateOf(sub, nowTs) {
      const s = sub && typeof sub === 'object' ? sub : {};
      const currentTs = subsTimestamp(nowTs) || subsNowTs();
      const failed = s.last_ok === false;
      const lastUpdateTs = failed ? subsTimestamp(s.last_success_ts) : subsLastUpdateTs(s);
      const count = Number(s.last_count || 0);
      const rawSource = Number(s.last_source_count || 0);
      const sourceCount = Number.isFinite(rawSource) && rawSource > 0 ? rawSource : count;
      const relative = lastUpdateTs > 0 ? subsRelativeUpdateLabel(lastUpdateTs, currentTs) : '';
      const nodes = sourceCount > count
        ? `${count} ${subsNodeWord(count)} из ${sourceCount}`
        : `${count} ${subsNodeWord(count)}`;
      const downloaded = failed ? lastUpdateTs > 0 || count > 0 : subsDownloadTs(s) > 0;
      const meta = { nodes: downloaded ? nodes : '', updated: relative };

      if (s.paused) {
        return {
          ...meta,
          tone: 'idle',
          word: 'Приостановлена',
          detail: downloaded ? '' : 'узлы появятся после первого обновления',
        };
      }
      if (failed) {
        return {
          ...meta,
          tone: 'bad',
          word: 'Ошибка обновления',
          detail: subscriptionErrorSummary(s.last_error),
        };
      }
      if (!downloaded) {
        return {
          ...meta,
          tone: 'due',
          word: 'Не скачана',
          detail: 'узлов пока нет',
          hint: 'Подписка сохранена, но ещё не скачана. Нажмите ↻ в этой строке или «Обновить просроченные» над списком.',
        };
      }
      if (subsIsDue(s, currentTs)) {
        return { ...meta, tone: 'due', word: 'Пора обновить' };
      }
      return { ...meta, tone: 'ok', word: 'Работает' };
    }

    // «next: 23.09.2026, 21:02:46» обещало точность, которой неоткуда взяться:
    // обновление случится при ближайшей проверке планировщика. Показываем день
    // и время, а полную дату оставляем в подсказке.
    function subsNextUpdateSummary(sub, nowTs) {
      const s = sub && typeof sub === 'object' ? sub : {};
      const currentTs = subsTimestamp(nowTs) || subsNowTs();
      const nextTs = subsTimestamp(s.next_update_ts);
      if (s.paused) return { text: 'Автообновление на паузе', title: '' };
      if (subsIsDue(s, currentTs)) {
        return {
          text: 'При следующей проверке',
          title: nextTs > 0 ? `Срок наступил: ${subsFormatTime(nextTs)}.` : '',
        };
      }
      if (nextTs <= 0) return { text: '—', title: '' };
      if (s.schedule_mode === 'cron' && s.next_update_local) {
        return {
          text: String(s.next_update_local).replace(/^\d{4}-(\d{2})-(\d{2}) (\d{2}:\d{2})$/, '$2.$1 в $3'),
          title: `По часовому поясу роутера: ${_subscriptionRouterTimezone}`,
        };
      }
      let day = '';
      let clock = '';
      try {
        const when = new Date(nextTs * 1000);
        const now = new Date(currentTs * 1000);
        const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate());
        const days = Math.round((new Date(when.getFullYear(), when.getMonth(), when.getDate()) - midnight) / 86400000);
        const dd = String(when.getDate()).padStart(2, '0');
        const mm = String(when.getMonth() + 1).padStart(2, '0');
        day = days === 0 ? 'Сегодня' : (days === 1 ? 'Завтра' : `${dd}.${mm}`);
        // Панель везде показывает время сутками по 24 часа; локаль браузера
        // иначе выдала бы «03:11 PM» там, где рядом стоит «каждые 24 ч».
        clock = when.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
      } catch (e) {
        return { text: '—', title: '' };
      }
      const lead = subsDownloadTs(s) > 0 ? 'Следующее обновление' : 'Первое автообновление';
      return {
        text: `${day} в ${clock}`,
        title: `${lead}. Точное время: ${subsFormatTime(nextTs)}.`,
      };
    }

    function subsBuildStatusBadges(sub, nowTs) {
      const s = sub && typeof sub === 'object' ? sub : {};
      const currentTs = subsTimestamp(nowTs) || subsNowTs();
      const badges = [];
      const lastUpdateTs = subsLastUpdateTs(s);
      const filteredOutCount = Number(s.last_filtered_out_count || 0);
      const hwid = subsHwidDiagnostics(s);

      // Беда, наступивший срок и время последнего обновления теперь стоят
      // словами в колонке состояния: бейджами их дублировать незачем.
      if (hwid.active) {
        badges.push({
          label: hwid.reached ? 'Лимит устройств (HWID)' : 'HWID',
          tone: hwid.reached ? 'warning' : 'info',
          title: (hwid.lines && hwid.lines[0]) || (hwid.summary ? `Устройства: ${hwid.summary}` : 'HWID-данные из ответа провайдера.'),
        });
      }
      if (Number.isFinite(filteredOutCount) && filteredOutCount > 0) {
        badges.push({
          label: `скрыто ${filteredOutCount}`,
          tone: 'filtered',
          title: `Фильтрами скрыто ${filteredOutCount} узл.`,
        });
      }
      return badges;
    }

    function subsReadWindowSettings() {
      return {
        interval: String(($(SUB_IDS.interval) && $(SUB_IDS.interval).value) || '').trim(),
        enabled: !!($(SUB_IDS.enabled) && $(SUB_IDS.enabled).checked),
        ping: !!($(SUB_IDS.ping) && $(SUB_IDS.ping).checked),
        routingMode: String(($(SUB_IDS.routingMode) && $(SUB_IDS.routingMode).value) || '').trim(),
        routingAutoRule: !!($(SUB_IDS.routingAutoRule) && $(SUB_IDS.routingAutoRule).checked),
        sockoptMark: isEntwareMarkEnabled(SUB_IDS.sockoptMark),
        balancerTags: subsSelectedBalancerTags(),
        refreshNow: !!($(SUB_IDS.refreshNow) && $(SUB_IDS.refreshNow).checked),
      };
    }

    // Форма под следующую подписку: своё у подписки (адрес, название, префикс,
    // фильтры, исключённые узлы) стирается, настройки окна остаются.
    function subsPrepareNextSubscription() {
      const keep = subsReadWindowSettings();
      subsResetForm();
      _subscriptionCarriedSettings = true;
      try { if (keep.interval) $(SUB_IDS.interval).value = keep.interval; } catch (e) {}
      try { $(SUB_IDS.enabled).checked = keep.enabled; } catch (e) {}
      try { $(SUB_IDS.ping).checked = keep.ping; } catch (e) {}
      try { if (keep.routingMode) $(SUB_IDS.routingMode).value = keep.routingMode; } catch (e) {}
      try { $(SUB_IDS.routingAutoRule).checked = keep.routingAutoRule; } catch (e) {}
      try { setEntwareMarkButton(SUB_IDS.sockoptMark, keep.sockoptMark); } catch (e) {}
      try { subsRenderRoutingBalancers(keep.balancerTags); } catch (e) {}
      try { subsSetSelectedBalancerTags(keep.balancerTags); } catch (e) {}
      try { $(SUB_IDS.refreshNow).checked = keep.refreshNow; } catch (e) {}
      // Перенесённое — отправная точка, а не черновик: иначе крестик спрашивал
      // бы про несохранённые правки на пустой форме.
      try { subsCaptureBaseline(); } catch (e) {}
      try { subsSyncSubscriptionFormState(); } catch (e) {}
      try { $(SUB_IDS.url).focus(); } catch (e) {}
    }

    function subsResetForm() {
      _subscriptionEditId = '';
      _subscriptionPreview = null;
      _subscriptionShowHidden = false;
      _subscriptionCarriedSettings = false;
      try {
        const requestProfile = $(SUB_IDS.requestProfileReset) && $(SUB_IDS.requestProfileReset).closest('details');
        if (requestProfile) requestProfile.open = false;
      } catch (e) {}
      try { $(SUB_IDS.id).value = ''; } catch (e) {}
      try { $(SUB_IDS.name).value = ''; } catch (e) {}
      try { $(SUB_IDS.tag).value = ''; } catch (e) {}
      try { $(SUB_IDS.url).value = ''; } catch (e) {}
      try { $(SUB_IDS.nameFilter).value = ''; } catch (e) {}
      try { $(SUB_IDS.typeFilter).value = ''; } catch (e) {}
      try { $(SUB_IDS.transportFilter).value = ''; } catch (e) {}
      try { subsWriteRequestProfile(Object.assign({}, _subscriptionDetectedProfile, { mode: 'auto' })); } catch (e) {}
      subsSetExcludedKeysValue([]);
      subsWriteSchedule({});
      try { $(SUB_IDS.interval).value = String(SUB_DEFAULT_INTERVAL_HOURS); } catch (e) {}
      try { $(SUB_IDS.enabled).checked = true; } catch (e) {}
      try { $(SUB_IDS.ping).checked = true; } catch (e) {}
      try { $(SUB_IDS.routingMode).value = 'safe-fallback'; } catch (e) {}
      try { $(SUB_IDS.routingAutoRule).checked = subsSuggestedAutoRuleDefault(); } catch (e) {}
      try { setEntwareMarkButton(SUB_IDS.sockoptMark, false); } catch (e) {}
      try { subsRenderRoutingBalancers([]); } catch (e) {}
      try { subsSetSelectedBalancerTags([]); } catch (e) {}
      try { $(SUB_IDS.refreshNow).checked = true; } catch (e) {}
      try { subsSyncSelection(); } catch (e2) {}
      try { subsRenderNodeList(); } catch (e2) {}
      try { subsCaptureBaseline(); } catch (e4) {}
      try { subsSyncSubscriptionFormState(); } catch (e5) {}
    }

    function subsFillForm(sub, options) {
      const s = sub && typeof sub === 'object' ? sub : {};
      const opts = options && typeof options === 'object' ? options : {};
      const nextId = String(s.id || '');
      if (opts.keepPreview !== true) {
        _subscriptionPreview = null;
      }
      if (nextId !== String(_subscriptionEditId || '') || opts.keepPreview !== true) {
        _subscriptionShowHidden = false;
      }
      _subscriptionCarriedSettings = false;
      try {
        const requestProfile = $(SUB_IDS.requestProfileReset) && $(SUB_IDS.requestProfileReset).closest('details');
        if (requestProfile) requestProfile.open = false;
      } catch (e) {}
      _subscriptionEditId = nextId;
      try { $(SUB_IDS.id).value = _subscriptionEditId; } catch (e) {}
      try { $(SUB_IDS.name).value = String(s.name || ''); } catch (e) {}
      try { $(SUB_IDS.tag).value = String(s.tag || ''); } catch (e) {}
      try { $(SUB_IDS.url).value = String(s.url || ''); } catch (e) {}
      try { $(SUB_IDS.nameFilter).value = String(s.name_filter || ''); } catch (e) {}
      try { $(SUB_IDS.typeFilter).value = String(s.type_filter || ''); } catch (e) {}
      try { $(SUB_IDS.transportFilter).value = String(s.transport_filter || ''); } catch (e) {}
      try { subsWriteRequestProfile(s.request_profile || { mode: 'auto' }); } catch (e) {}
      subsSetExcludedKeysValue(Array.isArray(s.excluded_node_keys) ? s.excluded_node_keys : []);
      subsWriteSchedule(s);
      try { $(SUB_IDS.interval).value = String(s.interval_hours || SUB_DEFAULT_INTERVAL_HOURS); } catch (e) {}
      try { $(SUB_IDS.enabled).checked = s.enabled !== false; } catch (e) {}
      try { $(SUB_IDS.ping).checked = s.ping_enabled !== false; } catch (e) {}
      try { $(SUB_IDS.routingMode).value = String(s.routing_mode || 'safe-fallback') || 'safe-fallback'; } catch (e) {}
      try { $(SUB_IDS.routingAutoRule).checked = s.routing_auto_rule !== false; } catch (e) {}
      try { setEntwareMarkButton(SUB_IDS.sockoptMark, !!s.sockopt_mark_255); } catch (e) {}
      try { subsRenderRoutingBalancers(s.routing_balancer_tags); } catch (e) {}
      try { subsSetSelectedBalancerTags(s.routing_balancer_tags); } catch (e) {}
      try { $(SUB_IDS.refreshNow).checked = opts.keepRefreshNow === true ? !!($(SUB_IDS.refreshNow) && $(SUB_IDS.refreshNow).checked) : false; } catch (e) {}
      try { if (opts.focus !== false) $(SUB_IDS.url).focus(); } catch (e) {}
      try { subsSyncSelection(); } catch (e2) {}
      try { subsRenderNodeList(); } catch (e2) {}
      try { subsCaptureBaseline(); } catch (e4) {}
      try { subsSyncSubscriptionFormState(); } catch (e5) {}
    }

    function subsRender() {
      const tbody = $(SUB_IDS.tbody);
      const empty = $(SUB_IDS.empty);
      const summary = $(SUB_IDS.summary);
      if (!tbody) return;
      const items = subsSortSubscriptions(_subscriptions);
      const nowTs = subsNowTs();
      tbody.innerHTML = '';

      items.forEach((item, index) => {
        const sub = subsPlainObject(item);
        const tr = document.createElement('tr');
        try {
          tr.setAttribute('role', 'row');
          tr.setAttribute('data-sub-id', String(sub && sub.id ? sub.id : ''));
          tr.classList.toggle('is-selected', String(sub && sub.id ? sub.id : '') === String(_subscriptionEditId || ''));
          tr.classList.toggle('is-paused', !!(sub && sub.paused));
        } catch (e0) {}
        const pausedAttr = sub && sub.paused ? 'disabled' : '';
        const state = subsStateOf(sub, nowTs);
        const schedule = subsNextUpdateSummary(sub, nowTs);
        const cadence = subsIntervalSummary(sub);
        const failureSince = subsTimestamp(sub && sub.first_scheduled_failure_ts);
        const lastSuccess = subsTimestamp(sub && sub.last_success_ts);
        const failureAge = failureSince ? Math.max(0, Math.floor((nowTs - failureSince) / 86400)) : null;
        const failureDetail = sub && sub.last_ok === false ? [
          failureAge !== null ? (failureAge ? `Не удаётся обновить ${failureAge} д` : 'Не удаётся обновить меньше дня') : '',
          failureSince ? `Первый сбой: ${subsFormatTime(failureSince)}` : '',
          lastSuccess ? `Последняя успешная загрузка: ${subsFormatTime(lastSuccess)}` : '',
        ].filter(Boolean) : [];
        const titleRaw = String(sub.name || sub.tag || sub.id || '');
        const title = escapeHtml(titleRaw);
        const tag = sub.tag && sub.tag !== titleRaw ? escapeHtml(sub.tag) : '';
        const sourceDetails = [titleRaw, subsShortUrl(sub.url), subsFilterSummary(sub)].filter(Boolean);
        const source = escapeHtml(sourceDetails.join('\n'));
        const usage = formatSubscriptionUsageParts(sub.subscription_usage, { compactUnits: true });
        const traffic = escapeHtml(usage.traffic).replace(/^(Осталось|Использовано|Лимит) (.+)$/, '$1 <strong>$2</strong>');
        const expiry = usage.expiry.replace(/^Действует до /, 'До ');
        const fileRaw = String(sub && sub.output_file ? sub.output_file : '');
        const file = escapeHtml(fileRaw);
        const shortFile = escapeHtml(fileRaw.replace(/^04_outbounds\.(.+)\.json$/i, '$1'));
        const filePath = escapeHtml(subsGeneratedFilePath(fileRaw));
        const id = escapeHtml(String(sub && sub.id ? sub.id : ''));
        const menuId = `outbounds-sub-actions-${index}`;
        const details = [...sourceDetails, state.updated, ...failureDetail].filter(Boolean);
        const badges = subsBuildStatusBadges(sub, nowTs);
        const badgesHtml = badges.map((badge) => {
          const label = escapeHtml(String(badge && badge.label ? badge.label : ''));
          const tone = escapeHtml(String(badge && badge.tone ? badge.tone : 'muted'));
          const tooltip = escapeHtml(String(badge && badge.title ? badge.title : label));
          return `<span class="xk-sub-badge is-${tone}" title="${tooltip}" data-tooltip="${tooltip}">${label}</span>`;
        }).join('');
        tr.innerHTML = `
          <td class="xk-sub-name-cell" role="cell">
            <button type="button" class="xk-sub-main xk-sub-open-nodes" aria-label="Серверы подписки ${title}" data-tooltip="${source}" data-tooltip-multiline>
              <span class="xk-sub-display-title">${title}</span>
            </button>
            <div class="xk-sub-state-row"${state.hint ? ` data-tooltip="${escapeHtml(state.hint)}"` : ''}>
              <div class="xk-sub-state" data-state="${state.tone}"><i aria-hidden="true"></i><b>${escapeHtml(state.word)}</b></div>
              ${state.nodes ? `<span class="xk-sub-count xk-sub-list-secondary"${state.updated ? ` data-tooltip="${escapeHtml(state.updated)}"` : ''}>${escapeHtml(state.nodes)}</span>` : ''}
            </div>
            ${tag || badgesHtml || state.detail ? `<div class="xk-sub-row-details xk-sub-list-secondary">
              ${tag ? `<code class="xk-sub-prefix" data-tooltip="Префикс тегов">${tag}</code>` : ''}
              ${state.detail ? `<span class="xk-sub-state-detail"${failureDetail.length ? ` data-tooltip-multiline data-tooltip="${escapeHtml(failureDetail.join('\n'))}"` : ''}>${escapeHtml(state.detail)}</span>` : ''}
              ${badgesHtml}
            </div>` : ''}
          </td>
          <td class="xk-sub-status-cell" role="cell">
            <div class="xk-sub-next"${schedule.title ? ` data-tooltip="${escapeHtml(schedule.title)}"` : ''}>${escapeHtml(schedule.text)}</div>
            <div class="xk-sub-cadence xk-sub-list-secondary">${escapeHtml(cadence)}</div>
          </td>
          <td class="xk-sub-traffic-cell" role="cell"${usage.traffic || expiry ? '' : ' data-empty'}>
            <div class="xk-sub-traffic">${traffic || (expiry ? '' : '—')}</div>
            ${expiry ? `<div class="xk-sub-expiry xk-sub-list-secondary">${escapeHtml(expiry)}</div>` : ''}
            ${usage.percent === null ? '' : `<progress class="xk-sub-traffic-meter${usage.percent >= 85 ? ' is-low' : ''}" aria-label="Израсходовано трафика" max="100" value="${usage.percent}"></progress>`}
          </td>
          <td class="xk-sub-file-cell xk-sub-row-actions" role="cell">
            <div class="xk-sub-row-actions-inner">
              <button
                type="button"
                class="btn-secondary btn-compact xk-sub-list-action xk-sub-list-action-refresh xk-sub-refresh"
                data-id="${id}"
                ${pausedAttr}
                title="Обновить"
                data-tooltip="Скачать подписку сейчас и пересобрать файл узлов."
                aria-label="Обновить подписку"
              >
                <span class="xk-sub-icon-glyph" aria-hidden="true">&#8635;</span>
                <span class="xk-sub-card-action-label">Обновить</span>
              </button>
              <button type="button" class="btn-secondary btn-compact xk-sub-list-action xk-sub-file-link"
                data-file="${file}" ${file ? '' : 'disabled'} data-tooltip="${filePath || file}" aria-label="Открыть файл узлов">
                <span class="xk-sub-file-action-label">JSON</span><span class="xk-sub-card-action-label">Открыть JSON</span>
              </button>
              <button type="button" class="btn-secondary btn-compact xk-sub-list-action xk-sub-more" aria-label="Другие действия" popovertarget="${menuId}">⋯</button>
            </div>
            ${shortFile ? `<code class="xk-sub-short-file xk-sub-list-secondary" data-tooltip="${filePath || file}">${shortFile}</code>` : ''}
            <div class="xk-sub-action-menu" id="${menuId}" popover="auto">
              <button
                type="button"
                class="btn-secondary btn-compact xk-sub-duplicate"
                data-id="${id}"
                title="Дублировать"
                data-tooltip="Создать новый черновик с тем же URL и фильтрами, но с отдельным префиксом тегов."
                aria-label="Дублировать подписку"
              >
                Дублировать
              </button>
              <button
                type="button"
                class="btn-danger btn-compact xk-sub-delete"
                data-id="${id}"
                title="Удалить"
                data-tooltip="Удалить подписку и её файл узлов."
                aria-label="Удалить подписку"
              >
                Удалить
              </button>
              ${details.length ? `<details class="xk-sub-action-details">
                <summary>Подробности</summary>
                ${details.map(line => `<div>${escapeHtml(line)}</div>`).join('')}
              </details>` : ''}
            </div>
          </td>
        `;
        tbody.appendChild(tr);
      });

      try { if (empty) empty.style.display = items.length ? 'none' : 'block'; } catch (e) {}
      try { if (summary) summary.textContent = String(items.length) + ' шт.'; } catch (e) {}
      try {
        const alignBtn = $(SUB_IDS.align);
        if (alignBtn) {
          const moments = items
            .filter((item) => item && item.enabled !== false)
            .map((item) => subsTimestamp(item && item.next_update_ts))
            .filter((ts) => ts > 0);
          alignBtn.disabled = moments.length < 2 || new Set(moments).size < 2;
        }
      } catch (e) {}
      try {
        // Тот же отбор, что у сервера в «Обновить просроченные»: нескачанные
        // и те, у которых наступил срок; выключенные и приостановленные — нет.
        const dueCountEl = $(SUB_IDS.refreshDueCount);
        if (dueCountEl) {
          const waiting = items.filter((item) => {
            if (!item || item.enabled === false || item.paused) return false;
            return subsDownloadTs(item) <= 0 || subsIsDue(item, nowTs);
          }).length;
          dueCountEl.textContent = waiting ? String(waiting) : '';
          dueCountEl.hidden = !waiting;
        }
      } catch (eCount) {}
      try { subsRenderPauseState(); } catch (ePause) {}

      tbody.querySelectorAll('.xk-sub-more').forEach((button) => {
        const menu = $(button.getAttribute('popovertarget'));
        button.addEventListener('click', () => {
          const rect = button.getBoundingClientRect();
          const openAbove = window.innerHeight - rect.bottom < 150 && rect.top > window.innerHeight - rect.bottom;
          const space = openAbove ? rect.top : window.innerHeight - rect.bottom;
          menu.style.right = `${Math.max(8, window.innerWidth - rect.right)}px`;
          menu.style.top = openAbove ? 'auto' : `${rect.bottom + 4}px`;
          menu.style.bottom = openAbove ? `${window.innerHeight - rect.top + 4}px` : 'auto';
          menu.style.maxHeight = `${Math.max(0, space - 12)}px`;
          if (!menu.showPopover) {
            const active = menu.classList.contains('is-open');
            subsCloseRowActions(tbody.querySelector('.xk-sub-action-menu.is-open'), false);
            menu.classList.toggle('is-open', !active);
            button.setAttribute('aria-expanded', String(!active));
          }
        });
      });
      Array.from(tbody.querySelectorAll('.xk-sub-file-link')).forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          subsOpenGeneratedFragment(btn.getAttribute('data-file') || '');
        });
      });
      Array.from(tbody.querySelectorAll('.xk-sub-refresh')).forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          subsRefresh(btn.getAttribute('data-id') || '');
        });
      });
      Array.from(tbody.querySelectorAll('.xk-sub-duplicate')).forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          subsCloseRowActions(btn.closest('.xk-sub-action-menu'));
          subsDuplicate(btn.getAttribute('data-id') || '');
        });
      });
      Array.from(tbody.querySelectorAll('.xk-sub-delete')).forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          subsCloseRowActions(btn.closest('.xk-sub-action-menu'));
          subsDelete(btn.getAttribute('data-id') || '');
        });
      });

      Array.from(tbody.querySelectorAll('tr[data-sub-id]')).forEach((row) => {
        row.addEventListener('click', async (e) => {
          const target = e && e.target ? e.target : null;
          if (target?.closest('button:not(.xk-sub-open-nodes), .xk-sub-action-menu')) return;
          const id = row.getAttribute('data-sub-id') || '';
          const sub = _subscriptions.find((item) => String(item && item.id || '') === id);
          const isCurrent = id === String(_subscriptionEditId || '');
          const ok = await subsConfirmDiscardDraft({
            message: isCurrent
              ? 'Вернуть сохранённую версию этой подписки и потерять текущий черновик?'
              : 'Открыть другую подписку и потерять текущий черновик?',
            okText: isCurrent ? 'Вернуть' : 'Открыть',
            cancelText: 'Остаться',
            restore: false,
          });
          if (!ok) return;
          if (!sub) return;
          subsFillForm(sub, { focus: false, keepRefreshNow: true });
          // Ждём раскладку после рендера узлов, иначе замеры берутся от старого списка.
          try {
            requestAnimationFrame(() => {
              try { subsScrollNodesIntoView(); } catch (e2) {}
            });
          } catch (e3) {
            try { subsScrollNodesIntoView(); } catch (e4) {}
          }
        });
      });

      try { subsRenderNodeList(); } catch (e) {}
    }

    function subsActiveRowActions(modal) {
      return modal.querySelector(HTMLElement.prototype.hidePopover
        ? '.xk-sub-action-menu:popover-open'
        : '.xk-sub-action-menu.is-open');
    }

    function subsCloseRowActions(menu, restoreFocus = true) {
      if (!menu) return;
      menu.hidePopover?.();
      menu.classList.remove('is-open');
      const button = menu.parentElement.querySelector('.xk-sub-more');
      if (!menu.hidePopover) button?.setAttribute('aria-expanded', 'false');
      if (restoreFocus) button?.focus({ preventScroll: true });
    }

    function subsScrollNodesIntoView() {
      if (window.matchMedia(MOBILE_LAYOUT_QUERY).matches) {
        subsShowMobileView('nodes', true);
        return true;
      }
      const panel = $(SUB_IDS.nodesPanel);
      const modal = $(SUB_IDS.modal);
      const body = modal && modal.querySelector ? modal.querySelector('.modal-body') : null;
      if (!panel || !body) return false;

      const listEl = $(SUB_IDS.nodesList);
      const hasNodes = !!(listEl && listEl.querySelector && listEl.querySelector('.xk-sub-node-item'));
      if (!hasNodes) return false;

      let bodyRect = null;
      let panelRect = null;
      try {
        bodyRect = body.getBoundingClientRect();
        panelRect = panel.getBoundingClientRect();
      } catch (e) {}
      if (!bodyRect || !panelRect) return false;

      // Панель уже видна целиком — прокрутка только дёргала бы окно.
      if (panelRect.top >= bodyRect.top - 1 && panelRect.bottom <= bodyRect.bottom + 1) return false;

      const delta = panelRect.top - bodyRect.top;
      if (Math.abs(delta) < 2) return false;

      let smooth = true;
      try { smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e2) {}
      try {
        body.scrollTo({ top: body.scrollTop + delta, behavior: smooth ? 'smooth' : 'auto' });
      } catch (e3) {
        try { body.scrollTop = body.scrollTop + delta; } catch (e4) {}
      }
      return true;
    }

    async function subsDuplicate(id) {
      const sub = subsFindById(id);
      if (!sub) {
        subsSetStatus('Подписка не найдена. Обнови список и попробуй снова.', true);
        return false;
      }
      const ok = await subsConfirmDiscardDraft({
        message: 'Создать черновик копии и потерять текущие несохранённые правки?',
        okText: 'Дублировать',
        cancelText: 'Остаться',
        restore: false,
      });
      if (!ok) return false;

      const sourceTag = String(sub.tag || sub.id || 'sub').trim();
      const copyTag = subsUniqueTagPrefix(`${sourceTag}-copy`);
      const sourceName = String(sub.name || sub.tag || sub.id || 'Подписка').trim();
      const copyName = `${sourceName} · копия`;
      const draft = {
        id: '',
        name: copyName,
        tag: copyTag,
        url: String(sub.url || '').trim(),
        name_filter: String(sub.name_filter || '').trim(),
        type_filter: String(sub.type_filter || '').trim(),
        transport_filter: String(sub.transport_filter || '').trim(),
        excluded_node_keys: Array.isArray(sub.excluded_node_keys) ? sub.excluded_node_keys.slice() : [],
        schedule_mode: sub.schedule_mode || "interval",
        cron_expression: sub.cron_expression || "",
        interval_hours: sub.interval_hours || SUB_DEFAULT_INTERVAL_HOURS,
        enabled: sub.enabled !== false,
        ping_enabled: sub.ping_enabled !== false,
        routing_mode: String(sub.routing_mode || 'safe-fallback') || 'safe-fallback',
        routing_auto_rule: sub.routing_auto_rule !== false,
        routing_balancer_tags: Array.isArray(sub.routing_balancer_tags) ? sub.routing_balancer_tags.slice() : [],
      };
      subsFillForm(draft, { focus: false, keepRefreshNow: true });
      if (window.matchMedia(MOBILE_LAYOUT_QUERY).matches) subsShowMobileView('form', true);
      try { $(SUB_IDS.refreshNow).checked = true; } catch (e) {}
      try { $(SUB_IDS.nameFilter).focus(); } catch (e2) {}
      subsSetStatus('Черновик копии создан. Измени фильтр или префикс тегов и нажми «Сохранить».', false, true);
      try { toastXkeen('Черновик копии подписки создан.', 'info'); } catch (e3) {}
      return true;
    }

    async function subsOpenRoutingTemplates(source, trigger) {
      const module = await loadModulePart('engine.xray', 'routing_templates');
      const api = module?.getRoutingTemplatesApi?.();
      if (!api?.openExternal) throw new Error('Не удалось открыть шаблоны роутинга.');
      if (!trigger.isConnected || $(SUB_IDS.modal).classList.contains('hidden')) return;
      api.openExternal(source, (imported, subscriptionSource) => {
        if (subscriptionSource) {
          void subsOpen(subscriptionSource);
          return;
        }
        if (imported) {
          if (window.matchMedia(MOBILE_LAYOUT_QUERY).matches) {
            document.querySelector('#view-routing [data-routing-mobile-tab="config"]')?.click();
          }
          return;
        }
        _subscriptionSuspended = false;
        subsShow(true);
        requestAnimationFrame(() => (trigger.isConnected ? trigger : $(SUB_IDS.importRouting)).focus({ preventScroll: true }));
      });
      _subscriptionSuspended = true;
      subsShow(false);
    }

    function subsRenderNativeProfiles() {
      const root = document.getElementById('outbounds-subscriptions-native-profiles');
      if (!root) return;
      root.replaceChildren();
      const preview = _subscriptionPreview;
      root.hidden = !preview?.nativeToken || !preview.nativeProfiles.length;
      if (root.hidden) return;
      const label = document.createElement('label');
      label.textContent = 'Полная конфигурация Xray ';
      const select = document.createElement('select');
      select.className = 'xkeen-input';
      for (const profile of preview.nativeProfiles) {
        const details = [profile.name, `выходов ${profile.outbounds}`, `балансировщиков ${profile.balancers}`,
          ...profile.observatory, profile.dns && 'DNS'].filter(Boolean);
        select.append(new Option(details.join(' · '), profile.index));
      }
      label.append(select);
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn-secondary';
      button.textContent = 'Скачать JSON Xray';
      const importButton = document.createElement('button');
      importButton.type = 'button';
      importButton.className = 'btn-secondary';
      importButton.textContent = 'Открыть профиль Xray…';
      importButton.setAttribute('aria-haspopup', 'dialog');
      async function readProfile(action) {
        select.disabled = button.disabled = importButton.disabled = true;
        try {
          const index = Number(select.value);
          const response = await fetch('/api/xray/subscriptions/native-profile', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token: preview.nativeToken, index }),
          });
          if (!response.ok) {
            const data = await response.json().catch(() => ({}));
            throw new Error(data.error || 'Не удалось скачать профиль.');
          }
          await action(response, index);
        } catch (error) {
          subsSetStatus(error.message, true);
        } finally {
          select.disabled = button.disabled = importButton.disabled = false;
        }
      }
      button.addEventListener('click', () => readProfile(async (response, index) => {
        const blobUrl = URL.createObjectURL(await response.blob());
        const link = document.createElement('a');
        link.href = blobUrl;
        link.download = 'xray-profile-' + (index + 1) + '.json';
        link.click();
        setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
      }));
      importButton.addEventListener('click', () => readProfile(async (response) => {
        const profile = await response.json();
        if (_subscriptionPreview !== preview) return;
        await subsOpenRoutingTemplates(JSON.stringify(profile, null, 2), importButton);
      }));
      root.append(label, button, importButton);
    }

    function subsRenderNodeRows(sub, nodes, getReasons, { isPreview = false, showHidden = false, grouped = false } = {}) {
      const subId = String(sub.id || '').trim();
      const rows = [];
      let enabledCount = 0;
      let hiddenCount = 0;
      nodes.forEach((node) => {
        const reasons = getReasons(node);
        const enabled = reasons.length === 0;
        if (enabled) enabledCount += 1;
        else hiddenCount += 1;
        if (!enabled && !showHidden) return;
        const key = escapeHtml(String(node && node.key ? node.key : ''));
        const countryBadge = countryFlagBadgeHtml(nodeCountryFlagInfo(node));
        const name = escapeHtml(nodeDisplayNameWithCountry(node, 'node'));
        const protocol = escapeHtml(String(node && node.protocol ? node.protocol : ''));
        const transport = escapeHtml(String(node && node.transport ? node.transport : ''));
        const security = escapeHtml(String(node && node.security ? node.security : ''));
        const host = escapeHtml(String(node && node.host ? node.host : ''));
        const port = escapeHtml(String(node && (node.port || node.port === 0) ? node.port : ''));
        const detail = escapeHtml(String(node && node.detail ? node.detail : ''));
        const deprecatedTransportNote = subsDeprecatedTransportNote(node && node.transport, enabled);
        const protocolSummary = [protocol, transport, security, deprecatedTransportNote ? 'устарел' : '']
          .filter(Boolean)
          .join(' · ') || '—';
        const endpoint = [host, port].filter(Boolean).join(':');
        const reasonLabel = escapeHtml(subsNodeReasonLabel(reasons));
        const manualExcluded = reasons.includes('manual');
        const nodeTag = String(node && node.tag ? node.tag : '').trim();
        const canPing = enabled && !!nodeTag && !isPreview
          && (_subscriptionProbeMode !== 'tcp' || subsNodeSupportsTcpProbe(node));
        const pingStateKey = subsNodePingStateKey(subId, String(node && node.key ? node.key : ''), _subscriptionProbeMode);
        const pingBusy = !!_subscriptionNodePingState[pingStateKey];
        const latencyEntry = subsNodeLatencyEntry(sub, String(node && node.key ? node.key : ''), _subscriptionProbeMode);
        const latencyLabel = subsNodeLatencyLabel(latencyEntry, pingBusy, canPing);
        const latencyTooltip = canPing
          ? `${subsNodeLatencyTooltip(latencyEntry, pingBusy, canPing)}\n${subsProbeModeDescription()}`
          : (_subscriptionProbeMode === 'tcp' && enabled && nodeTag && !isPreview
            ? 'TCP-проверка недоступна для UDP/QUIC-транспорта.'
            : subsNodeLatencyTooltip(latencyEntry, pingBusy, canPing));
        const latencyClass = subsNodeLatencyTone(latencyEntry, pingBusy, canPing);
        const toggleTitle = manualExcluded ? 'Вернуть узел' : 'Исключить узел';
        const toggleTooltip = manualExcluded
          ? 'Вернуть этот узел в файл узлов. Изменение применится после сохранения подписки.'
          : 'Исключить этот узел из файла узлов. Изменение применится после сохранения подписки.';
        const toggleClass = manualExcluded
          ? 'btn-secondary btn-compact xk-sub-node-toggle xk-sub-node-toggle-restore'
          : 'btn-danger btn-compact xk-sub-node-toggle';
        const toggleIcon = manualExcluded ? iconHtml('restore') : iconHtml('x');
        const probeHtml = xrayNodeProbeHtml({
          nodeKey: String(node && node.key ? node.key : ''),
          nodeTag,
          label: latencyLabel,
          tone: latencyClass,
          tooltip: latencyTooltip,
          pending: pingBusy,
          canPing,
          entry: latencyEntry,
          scope: 'subscription',
          subId,
          probeMode: _subscriptionProbeMode,
        });
        rows.push(`
          <div class="xk-sub-node-item ${enabled ? 'is-enabled' : 'is-disabled'}" data-node-key="${key}">
            <div class="xk-sub-node-main">
              <div class="xk-sub-node-name">${countryBadge}<span class="xk-sub-node-title-text" tabindex="0">${name}</span></div>
              <div class="xk-sub-node-meta xk-sub-node-protocol" aria-label="Протокол">
                <span class="xk-sub-node-protocol-text ${deprecatedTransportNote ? 'is-warning' : ''}">${protocolSummary}</span>
              </div>
              <div class="xk-sub-node-endpoint-cell" aria-label="Endpoint">
                ${endpoint ? `<span class="xk-sub-node-endpoint">${endpoint}</span>` : '<span class="xk-sub-node-endpoint">—</span>'}
                ${detail ? `<span class="xk-sub-node-detail">${detail}</span>` : ''}
              </div>
            </div>
            <div class="xk-sub-node-side">
              <div class="xk-sub-node-health-cell">
                ${probeHtml}
                <div class="xk-sub-node-state ${enabled ? 'is-enabled' : 'is-disabled'}">${reasonLabel}</div>
              </div>
              ${grouped ? '' : `<div class="xk-sub-node-actions">
                <button type="button" class="${toggleClass}" data-node-key="${key}" data-node-action="${manualExcluded ? 'include' : 'exclude'}" title="${escapeHtml(toggleTitle)}" data-tooltip="${escapeHtml(toggleTooltip)}" aria-label="${escapeHtml(toggleTitle)}">
                  ${toggleIcon}
                </button>
              </div>`}
            </div>
          </div>
        `);
      });
      return { rows, enabledCount, hiddenCount };
    }

    function subsRenderSavedNodeGroups() {
      let total = 0;
      const groups = _subscriptions.map((sub) => {
        const nodes = Array.isArray(sub.last_nodes) ? sub.last_nodes : [];
        const excluded = new Set(sub.excluded_node_keys || []);
        const getReasons = (node) => {
          if (excluded.has(node.key)) return ['manual'];
          // Only nodes written to the saved subscription's output have a tag.
          return node.tag ? [] : ['unavailable'];
        };
        const { rows } = subsRenderNodeRows(sub, nodes, getReasons, { showHidden: true, grouped: true });
        total += rows.length;
        const name = escapeHtml(String(sub.name || sub.tag || sub.id || 'Подписка'));
        return `<section class="xk-sub-node-group" aria-label="${name}">
          <h3>${name} <span class="xk-sub-muted">${rows.length}</span></h3>
          ${rows.length ? `<div class="xk-sub-node-list">${rows.join('')}</div>` :
            '<div class="xk-sub-muted">Серверы появятся после обновления подписки.</div>'}
        </section>`;
      });
      return { groups, total };
    }

    function subsRenderNodeList() {
      subsRenderNativeProfiles();
      const usage = document.getElementById('outbounds-subscriptions-usage');
      if (usage) {
        usage.textContent = formatSubscriptionUsage(_subscriptionPreview?.usage);
        usage.hidden = !usage.textContent;
      }
      xrayHideDelayHistory();
      const modal = $(SUB_IDS.modal);
      const listEl = $(SUB_IDS.nodesList);
      if (!modal || !listEl) return;
      const caption = $(SUB_IDS.nodesCaption);
      const summary = $(SUB_IDS.nodesSummary);
      const empty = $(SUB_IDS.nodesEmpty);
      const showHiddenBtn = $(SUB_IDS.nodesShowHidden);

      const preview = _subscriptionPreview;
      const isPreview = !!preview;
      const sub = subsFindById(_subscriptionEditId)
        || (isPreview ? { id: '', name: 'Черновик', tag: String(preview.tagPrefix || '') } : null);
      const grouped = !sub && modal.dataset.subView === 'nodes' && window.matchMedia(MOBILE_LAYOUT_QUERY).matches;
      listEl.classList.toggle('is-grouped', grouped);
      $(SUB_IDS.nodesTitle).textContent = grouped ? 'Все серверы' : 'Серверы подписки';
      $(SUB_IDS.nodesAll).hidden = !sub || !_subscriptions.length;
      $(SUB_IDS.nodesPingAll).hidden = grouped;
      if (!sub) {
        const { groups, total } = grouped ? subsRenderSavedNodeGroups() : { groups: [], total: 0 };
        listEl.innerHTML = groups.join('');
        empty.textContent = grouped ? 'Добавьте подписку и скачайте серверы в её настройках.'
          : 'Выберите сохранённую подписку или скачайте узлы в настройках.';
        empty.style.display = groups.length ? 'none' : 'block';
        summary.textContent = String(total);
        caption.textContent = '';
        showHiddenBtn.hidden = true;
        subsUpdatePingAllBtnState();
        if (total) scheduleXrayDelayFreshnessRender();
        return;
      }

      const nodes = isPreview ? preview.nodes : (Array.isArray(sub.last_nodes) ? sub.last_nodes : []);
      const draft = subsCurrentDraftFor(sub);
      const compiled = subsBackendFilters(nodes, draft);
      if (!compiled || compiled.error) {
        listEl.innerHTML = '';
        empty.textContent = compiled?.error || 'Проверяем фильтры…';
        empty.style.display = 'block';
        summary.textContent = '…';
        return;
      }
      const showHidden = !!_subscriptionShowHidden;
      compiled.excluded = new Set(Array.isArray(draft.excludedKeys) ? draft.excludedKeys : []);
      const { rows, enabledCount, hiddenCount } = subsRenderNodeRows(
        sub, nodes, (node) => subsNodeReasonCodes(node, draft, compiled), { isPreview, showHidden }
      );

      summary.textContent = `${enabledCount}/${nodes.length}`;
      const captionHidden = hiddenCount
        ? (showHidden ? ` · показано скрытых ${hiddenCount}` : ` · скрыто ${hiddenCount}`)
        : '';
      caption.textContent = isPreview
        ? `Черновик · включено ${enabledCount}${captionHidden} · нажми «Сохранить», чтобы применить.`
        : `${String(sub.name || sub.tag || sub.id || 'Подписка')} · включено ${enabledCount}${captionHidden}`;

      if (showHiddenBtn) {
        if (hiddenCount > 0) {
          showHiddenBtn.hidden = false;
          setIcon(showHiddenBtn, 'preview', {
            label: showHidden
              ? `Скрыть исключённые (${hiddenCount})`
              : `Показать скрытые (${hiddenCount})`,
          });
          showHiddenBtn.classList.toggle('is-active', showHidden);
          showHiddenBtn.setAttribute(
            'aria-pressed',
            showHidden ? 'true' : 'false'
          );
        } else {
          showHiddenBtn.hidden = true;
          showHiddenBtn.classList.remove('is-active');
          showHiddenBtn.removeAttribute('aria-pressed');
        }
      }

      listEl.innerHTML = rows.join('');
      if (!nodes.length) {
        empty.textContent = 'Список узлов появится после обновления этой подписки.';
      } else if (enabledCount === 0 && hiddenCount > 0 && !showHidden) {
        empty.textContent = `Все ${hiddenCount} узлов скрыты фильтрами или исключены вручную. Нажми «Показать скрытые», чтобы вернуть их.`;
      } else {
        empty.textContent = 'Нет совпадений по текущим фильтрам.';
      }
      empty.style.display = rows.length ? 'none' : 'block';
      scheduleXrayDelayFreshnessRender();

      try { subsUpdatePingAllBtnState(); } catch (e) {}

      Array.from(listEl.querySelectorAll('.xk-sub-node-toggle')).forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          const nodeKey = String(btn.getAttribute('data-node-key') || '').trim();
          if (!nodeKey) return;
          const next = new Set(subsGetExcludedKeysValue());
          if (next.has(nodeKey)) next.delete(nodeKey);
          else next.add(nodeKey);
          subsSetExcludedKeysValue(Array.from(next));
          subsRenderNodeList();
          try { subsSyncSubscriptionFormState(); } catch (e2) {}
          subsSetStatus('Список узлов обновлён. Сохрани подписку, чтобы применить изменения к файлу узлов.', false, true);
        });
      });
    }

    async function subsProbeNode(subId, nodeKey) {
      const sid = String(subId || '').trim();
      const key = String(nodeKey || '').trim();
      if (!sid || !key) return false;
      const mode = _subscriptionProbeMode;
      const pendingKey = subsNodePingStateKey(sid, key, mode);
      if (_subscriptionNodePingState[pendingKey]) return false;
      _subscriptionNodePingState[pendingKey] = true;
      try { subsRenderNodeList(); } catch (e) {}
      subsSetStatus(`Проверяю ${mode === 'tcp' ? 'TCP-доступность' : 'реальный трафик'} узла…`, false, false, { busy: true });
      try {
        const res = await fetch(`/api/xray/subscriptions/${encodeURIComponent(sid)}/nodes/ping`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ node_key: key, mode }),
        });
        const data = await res.json().catch(() => ({}));
        const sub = _subscriptions.find((item) => String(item && item.id || '') === sid);
        if (sub && data && data.entry) {
          const map = subsNodeLatencyMap(sub, mode);
          map[key] = data.entry;
          sub[mode === 'tcp' ? 'node_tcp_latency' : 'node_latency'] = map;
        }
        if (!res.ok || !data || data.ok === false) {
          const rawError = String((data && (data.error || data.message)) || '');
          const msg = rawError
            ? (mode === 'tcp' ? `TCP-порт узла недоступен: ${rawError}` : subsProbeFailureMessage(rawError, 'узел'))
            : 'Не удалось начать проверку подключения через узел. Повторите попытку позже.';
          subsSetStatus(msg, false, false, { warning: true });
          return false;
        }
        const delay = Number(data.delay_ms || (data.entry && data.entry.delay_ms));
        const msg = Number.isFinite(delay) && delay >= 0
          ? `${mode === 'tcp' ? 'TCP-задержка' : 'Задержка через proxy'}: ${Math.round(delay)} мс.`
          : 'Проверка узла завершена.';
        subsSetStatus(msg, false, true);
        return true;
      } catch (e) {
        const msg = subsProbeFailureMessage(e && e.message ? e.message : e, 'узел');
        subsSetStatus(msg, false, false, { warning: true });
        return false;
      } finally {
        delete _subscriptionNodePingState[pendingKey];
        try { subsRenderNodeList(); } catch (e3) {}
      }
    }

    function subsUpdatePingAllBtnState() {
      const btn = $(SUB_IDS.nodesPingAll);
      if (!btn) return;
      subsSyncProbeModeControl();
      const subId = String(_subscriptionEditId || '').trim();
      const sub = subId
        ? _subscriptions.find((item) => String(item && item.id || '') === subId) || null
        : null;
      let hasPingable = false;
      if (sub && Array.isArray(sub.last_nodes)) {
        const draft = subsCurrentDraftFor(sub);
        const compiled = subsBackendFilters(sub.last_nodes, draft);
        if (!compiled || compiled.error) { btn.disabled = true; return; }
        compiled.excluded = new Set(draft.excludedKeys);
        hasPingable = sub.last_nodes.some((node) => (
          node && node.tag
          && (_subscriptionProbeMode !== 'tcp' || subsNodeSupportsTcpProbe(node))
          && subsNodeReasonCodes(node, draft, compiled).length === 0
        ));
      }
      const tooltip = subsPingAllTooltipText(sub, hasPingable);
      const busyTooltip = `Идёт ${subsProbeModeLabel()}-проверка активных узлов этой подписки.`;
      btn.setAttribute('data-tooltip', tooltip);
      btn.setAttribute('title', tooltip);
      btn.setAttribute('aria-label', hasPingable ? 'Пинг всех узлов' : 'Пинг всех узлов: нужна подготовка подписки');
      if (_subscriptionPingAllBusy) {
        btn.classList.add('is-busy');
        btn.setAttribute('data-tooltip', busyTooltip);
        btn.setAttribute('title', busyTooltip);
        btn.setAttribute('aria-label', 'Идёт проверка задержки для всех активных узлов');
        btn.setAttribute('aria-busy', 'true');
        btn.disabled = true;
        return;
      }
      btn.classList.remove('is-busy');
      btn.removeAttribute('aria-busy');
      btn.disabled = !hasPingable;
    }

    async function subsProbeAllNodes() {
      if (_subscriptionPingAllBusy) return false;
      const mode = _subscriptionProbeMode;
      const subId = String(_subscriptionEditId || '').trim();
      if (!subId) {
        subsSetStatus('Сначала выбери подписку в списке справа, чтобы запустить массовую проверку задержки.', false);
        return false;
      }
      const sub = _subscriptions.find((item) => String(item && item.id || '') === subId) || null;
      if (!sub) {
        subsSetStatus('Подписка не найдена. Обнови список подписок и попробуй снова.', true);
        return false;
      }

      const nodes = Array.isArray(sub.last_nodes) ? sub.last_nodes : [];
      const draft = subsCurrentDraftFor(sub);
      const compiled = subsBackendFilters(nodes, draft);
      if (!compiled || compiled.error) return false;
      compiled.excluded = new Set(draft.excludedKeys);
      const hasPingableNodes = nodes.some((node) => node && node.tag);
      const targets = nodes.filter((node) => {
        if (!node || !node.key || !node.tag) return false;
        if (mode === 'tcp' && !subsNodeSupportsTcpProbe(node)) return false;
        return subsNodeReasonCodes(node, draft, compiled).length === 0;
      });
      if (targets.length === 0) {
        const msg = hasPingableNodes
          ? 'Нет активных узлов для проверки задержки по текущим фильтрам. Сними фильтры по имени, типу или транспорту, либо верни исключённые узлы.'
          : subsPingAllTooltipText(sub, false);
        subsSetStatus(msg, false);
        return false;
      }

      _subscriptionPingAllBusy = true;
      const pendingStateKeys = targets
        .map((node) => subsNodePingStateKey(subId, String(node && node.key ? node.key : ''), mode))
        .filter(Boolean);
      pendingStateKeys.forEach((key) => {
        _subscriptionNodePingState[key] = true;
      });
      subsUpdatePingAllBtnState();
      try { subsRenderNodeList(); } catch (e) {}
      subsSetStatus(`${mode === 'tcp' ? 'Проверяю TCP-порты' : 'Проверяю реальный трафик'}: ${targets.length} узлов…`, false, false, { busy: true });

      try {
        const data = await postLatencyProbe(`/api/xray/subscriptions/${encodeURIComponent(subId)}/nodes/ping-bulk`, {
          node_keys: targets.map((node) => String(node && node.key ? node.key : '')).filter(Boolean),
          mode,
        }, {
          label: 'bulk subscription latency probe',
          onPoll: (job) => {
            const status = String(job && job.status || '').trim();
            if (status === 'queued' || status === 'running') {
              subsSetStatus(`${mode === 'tcp' ? 'Проверяю TCP-порты' : 'Проверяю реальный трафик'} в фоне: ${targets.length} узлов…`, false, false, { busy: true });
            }
          },
        });

        const sub2 = _subscriptions.find((item) => String(item && item.id || '') === subId);
        if (sub2 && Array.isArray(data.results)) {
          const map = subsNodeLatencyMap(sub2, mode);
          data.results.forEach((item) => {
            const key = String(item && item.node_key || '').trim();
            if (!key || !item || !item.entry) return;
            map[key] = item.entry;
          });
          sub2[mode === 'tcp' ? 'node_tcp_latency' : 'node_latency'] = map;
        }

        const ok = Number(data.ok_count || 0);
        const failed = Number(data.failed_count || 0);
        const total = Number(data.requested || targets.length);
        if (failed <= 0) {
          subsSetStatus(`Проверено узлов: ${ok}.`, false, true);
        } else {
          subsSetStatus(`Проверено ${ok} из ${total}: ${subsProbeFailureCountText(failed)}.`, false, false, { warning: true });
        }
        return failed <= 0;
      } catch (e) {
        const msg = subsProbeBatchFailureMessage(e && e.message ? e.message : e, 'узлов');
        subsSetStatus(msg, false, false, { warning: true });
        return false;
      } finally {
        pendingStateKeys.forEach((key) => {
          delete _subscriptionNodePingState[key];
        });
        _subscriptionPingAllBusy = false;
        subsUpdatePingAllBtnState();
        try { subsRenderNodeList(); } catch (e) {}
      }
    }

    async function subsOpenGeneratedFragment(file) {
      const name = String(file || '').trim();
      if (!name) return false;

      async function commitOpen() {
        restoreFragmentSelection($(IDS.fragmentSelect), name, _fragmentDir, _fragmentItems);
        try { await load(); } catch (e) {}
        subsShow(false);
        const opened = openXkeenJsonEditor('outbounds');
        if (opened == null) {
          try { toastXkeen('JSON-редактор не загружен.', 'error'); } catch (e) {}
          return false;
        }
        return true;
      }

      subsSetStatus('Открываю фрагмент: ' + name, false);
      try { await refreshFragmentsList({ notify: false }); } catch (e) {}

      const prev = getActiveFragment();
      if (prev && prev !== name) {
        return guardFragmentSwitch(name, prev, {
          onCancel: () => restoreFragmentSelection($(IDS.fragmentSelect), prev, _fragmentDir, _fragmentItems),
          commit: commitOpen,
        });
      }
      return commitOpen();
    }

    async function subsSyncOutboundsViewAfterMutation(options) {
      const opts = (options && typeof options === 'object') ? options : {};
      const prevActive = baseName(opts.prevActive || getActiveFragment() || '');
      const touchedFiles = new Set(
        (Array.isArray(opts.touchedFiles) ? opts.touchedFiles : [opts.touchedFile])
          .map((value) => baseName(value))
          .filter(Boolean)
      );
      const removedFiles = collectFragmentBasenames(opts.removedFiles || opts.removedFile);
      if (touchedFiles.size || removedFiles.size) {
        _subscriptionOutputFiles = null;
        _subscriptionOutputFilesTs = 0;
      }

      try {
        await refreshFragmentsList({
          notify: false,
          removedFiles: Array.from(removedFiles),
        });
      } catch (e) {}

      const nextActive = baseName(getActiveFragment() || '');
      const selectionChanged = !!(prevActive && prevActive !== nextActive);
      const activeTouched = !!(nextActive && touchedFiles.has(nextActive));
      const removedActive = !!(prevActive && (touchedFiles.has(prevActive) || removedFiles.has(prevActive)) && prevActive !== nextActive);

      if (!selectionChanged && !activeTouched && !removedActive) return false;

      try {
        await load();
        return true;
      } catch (e) {}
      return false;
    }

    function getActiveRoutingFragmentName() {
      try {
        const sel = document.getElementById('routing-fragment-select');
        if (sel && sel.value) return baseName(sel.value);
      } catch (e) {}
      try {
        const code = document.getElementById('routing-file-code');
        if (code && code.textContent) return baseName(code.textContent);
      } catch (e2) {}
      return '';
    }

    async function subsSyncRoutingViewAfterMutation(options) {
      document.dispatchEvent(new CustomEvent('xkeen-routing-fragment-saved', { detail: { reason: 'xray-subscriptions' } }));
      const opts = (options && typeof options === 'object') ? options : {};
      const routingChanged = !!opts.routingChanged;
      const observatoryChanged = !!opts.observatoryChanged;
      const removedFiles = collectFragmentBasenames(opts.removedFiles || opts.removedFile);
      if (!routingChanged && !observatoryChanged && !removedFiles.size) return false;

      const routingApi = getRoutingApi();
      if (!routingApi || typeof routingApi.load !== 'function') return false;

      const previousRoutingFile = baseName(getActiveRoutingFragmentName() || '');
      let routingSelectionChanged = false;
      if (typeof routingApi.refreshFragments === 'function') {
        try {
          await routingApi.refreshFragments({
            notify: false,
            removedFiles: Array.from(removedFiles),
          });
        } catch (e) {}
        const refreshedRoutingFile = baseName(getActiveRoutingFragmentName() || '');
        routingSelectionChanged = !!(previousRoutingFile && refreshedRoutingFile && previousRoutingFile !== refreshedRoutingFile);
      }

      const activeRoutingFile = baseName(getActiveRoutingFragmentName() || '');
      const touchedRoutingFile = baseName(opts.routingFile || '');
      const observatoryFile = baseName(opts.observatoryFile || '07_observatory.json');
      const routingTouched = !!(routingSelectionChanged || (routingChanged && (!touchedRoutingFile || !activeRoutingFile || touchedRoutingFile === activeRoutingFile)));
      const observatoryTouched = !!(observatoryChanged && observatoryFile && activeRoutingFile === observatoryFile);
      if (!routingTouched && !observatoryTouched) {
        return false;
      }

      let routingDirty = false;
      try {
        const dirtyApi = getXkeenConfigDirtyApi();
        routingDirty = !!(dirtyApi && typeof dirtyApi.isDirty === 'function' && dirtyApi.isDirty('routing'));
      } catch (e) {}

      if (routingDirty) {
        try {
          toastXkeen('Routing обновлён на диске после изменения подписки, но редактор не перезагружен из-за несохранённых правок.', 'warning');
        } catch (e) {}
        return false;
      }

      try {
        await routingApi.load();
        return true;
      } catch (e) {}
      return false;
    }

    async function subsLoad() {
      const generation = ++_subscriptionLoadGeneration;
      try {
        const res = await fetch('/api/xray/subscriptions', { cache: 'no-store', headers: { 'X-Subscriptions-Compact': '1' } });
        const data = await res.json().catch(() => ({}));
        if (generation !== _subscriptionLoadGeneration) return false;
        if (!res.ok || !data || data.ok === false) {
          throw new Error(String((data && (data.error || data.message)) || ('HTTP ' + res.status)));
        }
        _subscriptions = Array.isArray(data.subscriptions) ? data.subscriptions : [];
        _subscriptionRouterTimezone = String(data.router_timezone || '');
        _subscriptionsPaused = !!data.paused;
        _subscriptionsPausedTs = Number(data.paused_ts || 0) || 0;
        _subscriptionRoutingBalancers = Array.isArray(data.routing_balancers) ? data.routing_balancers : [];
        try {
          _subscriptionOutputFiles = new Set(_subscriptions.map((sub) => baseName(sub && sub.output_file)).filter(Boolean));
          _subscriptionOutputFilesTs = Date.now();
        } catch (e2) {}
        const active = _subscriptions.find((sub) => String(sub && sub.id || '') === String(_subscriptionEditId || '')) || null;
        if (active) subsFillForm(active, { focus: false, keepRefreshNow: true });
        else if (_subscriptionEditId) subsResetForm();
        else {
          let cleanBlankDraft = false;
          try {
            cleanBlankDraft = !_subscriptionBaseline || !subsHasDirtyDraft();
          } catch (e4) {}
          try {
            // Перенесённое положение «Пула» выбрал человек — не подменяем его
            // рекомендацией при каждой перезагрузке списка.
            if (cleanBlankDraft) {
              if (!_subscriptionCarriedSettings) $(SUB_IDS.routingAutoRule).checked = subsSuggestedAutoRuleDefault();
            }
          } catch (e5) {}
          try { subsRenderRoutingBalancers(subsSelectedBalancerTags()); } catch (e6) {}
          if (cleanBlankDraft) {
            try { subsCaptureBaseline(); } catch (e7) {}
          }
        }
        subsRender();
        try { subsSyncSubscriptionFormState(); } catch (e3) {}
        return true;
      } catch (e) {
        if (generation !== _subscriptionLoadGeneration) return false;
        subsSetStatus('Ошибка загрузки: ' + String(e && e.message ? e.message : e), true);
        return false;
      }
    }

    function subsRenderHotApply(data, error = false) {
      const input = $(SUB_IDS.hotApply);
      const status = $(SUB_IDS.hotApplyStatus);
      if (!input || !status) return;
      _subscriptionHotApplyEnabled = !!data.enabled;
      input.checked = _subscriptionHotApplyEnabled;
      input.disabled = _subscriptionHotApplyBusy;
      status.textContent = String(data.message || '');
      status.classList.toggle('is-error', error);
      status.setAttribute('aria-busy', String(_subscriptionHotApplyBusy));
    }

    async function subsLoadHotApply() {
      if (_subscriptionHotApplyBusy) return;
      try {
        const res = await fetch('/api/xray/subscriptions/hot-apply', { cache: 'no-store' });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || 'Не удалось проверить настройку.');
        subsRenderHotApply(data);
      } catch (error) {
        subsRenderHotApply({ enabled: _subscriptionHotApplyEnabled, message: String(error.message || error) }, true);
        $(SUB_IDS.hotApply).disabled = true;
      }
    }

    async function subsToggleHotApply() {
      if (_subscriptionHotApplyBusy) return;
      const enabled = $(SUB_IDS.hotApply).checked;
      _subscriptionHotApplyBusy = true;
      subsRenderHotApply({ enabled, message: enabled ? 'Настраиваю и проверяю локальный API Xray…' : 'Выключаю обновление без перезапуска…' });
      let outcome = { enabled: !enabled };
      let failed = false;
      try {
        let res;
        try {
          res = await fetch('/api/xray/subscriptions/hot-apply', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled }),
          });
        } catch (linkError) {
          // A core restart can interrupt the response: read the saved outcome
          // without sending the setup operation a second time.
          for (let attempt = 0; attempt < 15; attempt += 1) {
            await latencyJobSleep(2000);
            try {
              const check = await fetch('/api/xray/subscriptions/hot-apply', { cache: 'no-store' });
              const data = await check.json();
              if (check.ok && data.ok && data.enabled === enabled && (!enabled || data.ready)) {
                outcome = data;
                return;
              }
            } catch (eCheck) {}
          }
          throw linkError;
        }
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || 'Не удалось изменить настройку.');
        outcome = data;
      } catch (error) {
        failed = true;
        outcome.message = String(error.message || error);
      } finally {
        _subscriptionHotApplyBusy = false;
        subsRenderHotApply(outcome, failed);
      }
    }

    function subsClearPreview(silent) {
      if (!_subscriptionPreview) {
        try { subsSyncSubscriptionFormState(); } catch (e) {}
        return;
      }
      _subscriptionPreview = null;
      try { subsRenderNodeList(); } catch (e) {}
      try { subsSyncSubscriptionFormState(); } catch (e3) {}
      if (!silent) {
        try { subsSetStatus('', false); } catch (e) {}
      }
    }

    function subsUpdateDraftBadge(formState, dirty) {
      const badge = document.getElementById('outbounds-subscriptions-nodes-draft');
      if (!badge) return;
      const state = (formState && typeof formState === 'object') ? formState : subsReadFormState();
      const active = typeof dirty === 'boolean' ? dirty : subsHasDirtyDraft(state);
      badge.hidden = !active;
      badge.textContent = _subscriptionPreview
        ? 'Черновик · нажми «Сохранить»'
        : 'Есть правки · нажми «Сохранить»';
    }

    async function subsPreview() {
      const sync = subsSyncSubscriptionFormState();
      const validationMsg = subsFirstValidationError(sync.validation);
      if (!sync.validation.valid) {
        subsSetStatus(validationMsg || 'Проверь форму подписки.', true);
        return false;
      }
      const formState = sync.formState;
      const payload = {
        url: formState.url,
        tag: formState.tag,
        name: formState.name,
        schedule_mode: formState.schedule_mode,
        cron_expression: formState.cron_expression,
        name_filter: formState.name_filter,
        type_filter: formState.type_filter,
        transport_filter: formState.transport_filter,
        request_profile: formState.request_profile,
        excluded_node_keys: formState.excluded_node_keys.slice(),
        include_native: true,
      };
      _subscriptionPreviewBusy = true;
      subsSyncSubscriptionFormState();
      try {
        subsSetStatus('Скачиваю предпросмотр…', false, false, { busy: true });
        const res = await fetch('/api/xray/subscriptions/preview', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        const data = await res.json().catch(() => ({}));
        const current = subsReadFormState();
        if (formState.url !== current.url || JSON.stringify(formState.request_profile) !== JSON.stringify(current.request_profile)) {
          subsSetStatus('', false);
          return false;
        }
        if (!res.ok || !data || data.ok === false) {
          throw new Error(String((data && (data.error || data.message)) || ('HTTP ' + res.status)));
        }
        _subscriptionPreview = {
          url: formState.url,
          nodes: Array.isArray(data.nodes) ? data.nodes : [],
          sourceCount: Number(data.source_count || 0),
          filteredOutCount: Number(data.filtered_out_count || 0),
          warnings: Array.isArray(data.warnings) ? data.warnings : [],
          errors: Array.isArray(data.errors) ? data.errors : [],
          sourceFormat: String(data.source_format || ''),
          fetchMode: String(data.fetch_mode || ''),
          hwidResponseHeaders: subsPlainObject(data.hwid_response_headers),
          hwidLimitInfo: subsPlainObject(data.hwid_limit_info),
          profileUpdateIntervalHours: Number(data.profile_update_interval_hours || 0),
          usage: data.subscription_usage,
          nativeToken: typeof data.native_token === 'string' ? data.native_token : '',
          nativeProfiles: Array.isArray(data.native_profiles) ? data.native_profiles : [],
          tagPrefix: String(data.tag_prefix || payload.tag || ''),
          ts: Date.now(),
        };
        subsRenderNodeList();
        subsSyncSubscriptionFormState();
        const nodeCount = Number(_subscriptionPreview.sourceCount || _subscriptionPreview.nodes.length || 0);
        const okCount = Number(data.count || 0);
        const filteredNote = _subscriptionPreview.filteredOutCount > 0
          ? ` · скрыто фильтрами ${_subscriptionPreview.filteredOutCount}`
          : '';
        subsSetStatus(`Черновик: ${okCount} из ${nodeCount} узлов${filteredNote}. Подписка не сохранена — нажми «Сохранить», чтобы применить.`, false, true);
        if (window.matchMedia(MOBILE_LAYOUT_QUERY).matches && $(SUB_IDS.modal).dataset.subView === 'form' && !$(SUB_IDS.modal).classList.contains('hidden')) {
          subsShowMobileView('nodes', true);
        }
        if (_subscriptionPreview.warnings.length) {
          const hwidToast = subsHwidDiagnostics({
            last_source_format: _subscriptionPreview.sourceFormat,
            last_fetch_mode: _subscriptionPreview.fetchMode,
            last_hwid_response_headers: _subscriptionPreview.hwidResponseHeaders,
            last_hwid_limit_info: _subscriptionPreview.hwidLimitInfo,
          });
          const nonHwidWarnings = _subscriptionPreview.warnings.filter((line) => !subsIsHwidWarning(line));
          const toastText = hwidToast.active
            ? ((hwidToast.lines && hwidToast.lines[0]) || _subscriptionPreview.warnings[0])
            : (nonHwidWarnings[0] || _subscriptionPreview.warnings[0]);
          try { toastXkeen(String(toastText || ''), 'warning'); } catch (e) {}
        }
        return true;
      } catch (err) {
        const msg = 'Ошибка предпросмотра: ' + String(err && err.message ? err.message : err);
        subsSetStatus(msg, true);
        try { toastXkeen(msg, 'error'); } catch (e) {}
        return false;
      } finally {
        _subscriptionPreviewBusy = false;
        try { subsSyncSubscriptionFormState(); } catch (e) {}
      }
    }

    function subsUpdateStamps() {
      const stamps = {};
      _subscriptions.forEach((item) => {
        if (item && item.id) stamps[subsCleanId(item.id)] = Number(item.last_update_ts || 0);
      });
      return stamps;
    }

    // Ответ на обновление потерян вместе с соединением, но итог панель пишет в
    // запись подписки: кто обновился, видно по сдвинувшемуся времени обновления.
    // Запись появляется уже после перезапуска, поэтому первому ответу не верим.
    async function subsRefreshOutcomeAfterLinkLoss(stamps, onlyId) {
      subsSetStatus('Связь с роутером прервалась на время перезапуска Xray. Жду итог…', false, false, { busy: true });
      const only = onlyId ? subsCleanId(onlyId) : '';
      const updatedIn = (list) => (Array.isArray(list.subscriptions) ? list.subscriptions : []).filter((item) => {
        const key = subsCleanId(item && item.id);
        if (only && key !== only) return false;
        return Number((item && item.last_update_ts) || 0) > Number(stamps[key] || 0);
      });
      const settled = await subsAwaitOutcome((list) => updatedIn(list).length > 0, 15000);
      if (settled === null) {
        throw new Error('связь с роутером не восстановилась. Обновление могло завершиться — обновите страницу.');
      }
      if (!settled) {
        throw new Error(only
          ? 'после восстановления связи подписка осталась в прежнем состоянии.'
          : 'после восстановления связи подписки остались в прежнем состоянии.');
      }
      return updatedIn(settled).map((item) => ({
        id: item.id,
        ok: item.last_ok !== false,
        error: String(item.last_error || ''),
        // Связь рвёт только перезапуск, а он бывает лишь после изменений.
        changed: item.last_changed !== false,
        observatory_changed: item.last_observatory_changed !== false,
        routing_changed: item.last_routing_changed !== false,
        restarted: true,
        count: Number(item.last_count || 0),
        source_count: Number(item.last_source_count || 0),
        filtered_out_count: Number(item.last_filtered_out_count || 0),
        warnings: Array.isArray(item.last_warnings) ? item.last_warnings : [],
        output_file: String(item.output_file || ''),
        routing_mode: item.last_routing_mode || item.routing_mode,
      }));
    }

    async function subsRefresh(id, options) {
      const subId = String(id || '').trim();
      if (!subId) return false;
      const opts = (options && typeof options === 'object') ? options : {};
      if (opts.skipDraftConfirm !== true) {
        const ok = await subsConfirmDiscardDraft({
          message: 'Обновить подписку и потерять текущий черновик формы?',
          okText: 'Обновить',
          cancelText: 'Остаться',
        });
        if (!ok) return false;
      }
      const prevActive = getActiveFragment();
      subsSetStatus('Обновляю подписку…', false, false, { busy: true });
      const restart = shouldRestartAfterSave();
      const stamps = subsUpdateStamps();
      try {
        let res = null;
        let data = null;
        let routeMappings;
        const title = 'Перейти в режим «Только подписка»?';
        for (let attempt = 0; attempt < 3; attempt += 1) {
          try {
            const applyNow = restart || routeMappings?.some((item) => item.node_key);
            res = await fetch('/api/xray/subscriptions/' + encodeURIComponent(subId) + '/refresh?offer_route_mappings=1&restart=' + (applyNow ? '1' : '0'), {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(routeMappings ? { route_mappings: routeMappings } : {}),
            });
            data = await res.json().catch(() => ({}));
          } catch (eLink) {
            res = null;
            data = (await subsRefreshOutcomeAfterLinkLoss(stamps, subId))[0];
          }
          if (data?.code !== 'route_mapping_choice_required' || attempt === 2) break;
          if (!data.route_mappings?.length) break;
          routeMappings = await subsConfirmRouteMappings(data.route_mappings, title);
          if (!routeMappings) {
            subsSetStatus('', false);
            return false;
          }
        }
        if ((res && !res.ok) || !data || data.ok === false) {
          const err = String((data && (data.error || data.message)) || ('HTTP ' + (res ? res.status : 0)));
          throw new Error(err);
        }
        if (opts.batch) return data;
        const fileChanged = !!data.changed;
        const observatoryChanged = !!data.observatory_changed;
        const routingChanged = !!data.routing_changed;
        const changed = !!(fileChanged || observatoryChanged || routingChanged);
        data.changed = changed;
        const sourceCount = Number(data.source_count || data.count || 0);
        const filteredOutCount = Number(data.filtered_out_count || 0);
        const warningList = Array.isArray(data.warnings) ? data.warnings.map((item) => String(item || '').trim()).filter(Boolean) : [];
        const filterNote = filteredOutCount > 0 && sourceCount > 0
          ? ` · по фильтру ${Number(data.count || 0)} из ${sourceCount}`
          : '';
        const manualBalancers = Array.isArray(data.routing_manual_balancer_tags)
          ? data.routing_manual_balancer_tags.map((item) => String(item || '').trim()).filter(Boolean)
          : [];
        const routingParts = routingChanged
          ? [
              data.routing_balancer_tag
                ? `пул ${String(data.routing_balancer_tag || 'proxy')}: префиксов ${Number(data.routing_selector_count || 0)}`
                : '',
              manualBalancers.length ? `балансировщики: ${manualBalancers.join(', ')}` : '',
            ].filter(Boolean)
          : [];
        const routingNote = routingParts.length ? (' · ' + routingParts.join(' · ')) : '';
        const migratedCount = Number(data.routing_migrated_rules || 0);
        const revertedCount = Number(data.routing_reverted_rules || 0);
        const skippedCount = Number(data.routing_skipped_rules || 0);
        const migratedExclusions = Number(data.manual_exclusions_migrated || 0);
        const routingModeNote = data.routing_mode === SUB_ROUTING_MODE_SUBSCRIPTION_ONLY
          ? (migratedCount > 0
            ? ` · только подписка: перенесено в пул ${migratedCount}`
            : ' · только подписка')
          : data.routing_mode === 'migrate-vless-rules'
            ? (migratedCount > 0
              ? ` · мои правила через пул: перенесено ${migratedCount}`
              : ' · мои правила через пул')
            : (revertedCount > 0
              ? ` · возвращено правил на vless-reality: ${revertedCount}`
              : '');
        const routingSkippedNote = skippedCount > 0 ? ` · пропущено ручных vless-правил: ${skippedCount}` : '';
        const migratedExclusionsNote = migratedExclusions > 0
          ? ` · перенесено ручных исключений: ${migratedExclusions}`
          : '';
        const changeParts = [
          fileChanged ? 'файл обновлён' : '',
          observatoryChanged ? 'замер обновлён' : '',
          routingChanged ? 'маршрутизация обновлена' : '',
        ].filter(Boolean);
        const msg = `Готово: узлов ${Number(data.count || 0)}` + filterNote + (changeParts.length ? (' · ' + changeParts.join(' · ')) : ' · без изменений') + migratedExclusionsNote;
        const fileNote = data.output_file ? (' · ' + String(data.output_file)) : '';
        const warningStatusNote = warningList.length ? ` · предупреждение: ${warningList[0]}` : '';
        subsSetStatus(msg + fileNote + routingNote + routingModeNote + routingSkippedNote + warningStatusNote, false, true);
        if (warningList.length) {
          try { toastXkeen(warningList.join(' '), 'warning'); } catch (eWarn) {}
        }
        if (skippedCount > 0) {
          try { toastXkeen(`Пропущено ручных vless-правил: ${skippedCount}. Они остались на vless-reality.`, 'warning'); } catch (eSkip) {}
        }
        if (!changed) {
          try { toastXkeen('Подписка проверена: изменений нет.', 'info'); } catch (e4) {}
        } else if (data.hot_applied) {
          try { toastXkeen('Подписка Xray применена без перезапуска ядра.', 'success'); } catch (eHot) {}
        } else if (!data.restarted) {
          const restartNote = restart ? ' Перезапуск xkeen не выполнялся.' : ' Авто-перезапуск xkeen выключен.';
          const routeToast = routingChanged ? ' Пул и маршрутизация тоже обновлены.' : '';
          const modeToast = data.routing_mode === SUB_ROUTING_MODE_SUBSCRIPTION_ONLY
            ? ' Включён режим «Только подписка».'
            : data.routing_mode === 'migrate-vless-rules'
              ? ' Включён режим «Мои правила — через пул».'
              : '';
          try { toastXkeen('Подписка Xray обновлена.' + routeToast + modeToast + restartNote, 'success'); } catch (e5) {}
        }
        await subsSyncOutboundsViewAfterMutation({
          prevActive,
          touchedFiles: fileChanged && data.output_file ? [data.output_file] : [],
        });
        await subsSyncRoutingViewAfterMutation({
          routingChanged: !!data.routing_changed,
          routingFile: data.routing_file,
          observatoryChanged: !!data.observatory_changed,
          observatoryFile: '07_observatory.json',
        });
        try { await refreshRestartLog(); } catch (e3) {}
        await subsLoad();
        return true;
      } catch (e) {
        const msg = 'Ошибка обновления: ' + String(e && e.message ? e.message : e);
        subsSetStatus(msg, true);
        try { toastXkeen(msg, 'error'); } catch (e2) {}
        await subsLoad();
        return false;
      }
    }

    function subsPluralWord(count) {
      const n = Math.abs(Number(count) || 0);
      const tail = n % 100;
      if (tail >= 11 && tail <= 14) return 'подписок';
      if (n % 10 === 1) return 'подписка';
      if (n % 10 >= 2 && n % 10 <= 4) return 'подписки';
      return 'подписок';
    }

    // «ваш сервер «имя»»: протокол не называем, имя берём из конфига как есть.
    function subsRouteName(item, own) {
      const tag = String(item && item.tag ? item.tag : '').trim();
      if (!tag) return '';
      const kind = item && item.kind === 'balancer' ? 'балансировщик' : 'сервер';
      return `${own ? 'ваш ' : ''}${kind} «${tag}»`;
    }

    function subsRenderPauseState() {
      const paused = !!_subscriptionsPaused;
      const wrap = $(SUB_IDS.masterWrap);
      const input = $(SUB_IDS.master);
      const label = $(SUB_IDS.masterLabel);
      const banner = $(SUB_IDS.pausedBanner);
      const text = paused ? 'Подписки приостановлены' : 'Подписки работают';
      try { if (wrap) wrap.hidden = !_subscriptions.length; } catch (e) {}
      try {
        if (input) {
          input.checked = !paused;
          input.disabled = !!_subscriptionsSwitchBusy;
          input.setAttribute('aria-label', text);
        }
      } catch (e2) {}
      try { if (label) label.textContent = text; } catch (e3) {}
      try {
        const removeAll = $(SUB_IDS.deleteAll);
        if (removeAll) {
          removeAll.hidden = !_subscriptions.length;
          removeAll.disabled = !!_subscriptionsSwitchBusy;
        }
      } catch (eRemove) {}
      try {
        if (banner) {
          banner.hidden = !paused;
          banner.textContent = '';
          if (paused) {
            const title = document.createElement('b');
            title.textContent = 'Подписки приостановлены';
            const note = document.createElement('span');
            let since = '';
            try {
              // hour12: false — иначе локаль браузера даёт «10:55 PM».
              since = _subscriptionsPausedTs > 0
                ? new Date(_subscriptionsPausedTs * 1000).toLocaleString('ru-RU', {
                  day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit', hour12: false,
                })
                : '';
            } catch (eSince) {}
            note.textContent = (since ? `с ${since}. ` : '')
              + 'Трафик идёт через ваши серверы, узлы и настройки подписок сохранены.';
            banner.append(title, note);
          }
        }
      } catch (e4) {}
      if (paused) {
        // На паузе скачивать нечего: фрагменты отложены и в конфиг не попадут.
        [SUB_IDS.refreshDue, SUB_IDS.align].forEach((id) => {
          try { const btn = $(id); if (btn) btn.disabled = true; } catch (e5) {}
        });
      } else {
        try { const due = $(SUB_IDS.refreshDue); if (due) due.disabled = false; } catch (e6) {}
      }
    }

    // Что пауза сделает с DNS-over-VLESS: одни и те же слова для паузы и для
    // удаления всех подписок, потому что удаление — это пауза плюс стирание.
    function subsPauseDnsDetails(dns) {
      const from = Array.isArray(dns.from) ? dns.from[0] : null;
      if (dns.outcome === 'keep') {
        return [`DNS-over-VLESS продолжит работать через ${subsRouteName(from, true)}.`];
      }
      if (dns.outcome === 'resync') {
        return [`DNS-over-VLESS останется на прежнем маршруте (${subsRouteName(from, true)}) и будет перенастроен под новый состав узлов.`];
      }
      if (dns.outcome === 'retarget') {
        return [`DNS-over-VLESS сейчас идёт через подписки — он будет переведён на ${subsRouteName(dns.to, true)}.`];
      }
      if (dns.outcome === 'choose') {
        return ['DNS-over-VLESS сейчас идёт через подписки. Выберите, через какой ваш сервер пустить DNS:'];
      }
      if (dns.outcome === 'disable') {
        return ['DNS-over-VLESS будет выключен, DNS вернётся роутеру.'];
      }
      return [];
    }

    function subsSwitchConfirmOptions(planData, mode) {
      const total = Number(planData && planData.total) || 0;
      const dns = (planData && planData.dns) || {};
      const one = total === 1;
      const all = one ? 'Подписка' : `Все ${total} ${subsPluralWord(total)}`;
      const offOwn = dns.outcome === 'disable'
        ? 'Своих серверов в настройках нет — прокси не останется, трафик пойдёт напрямую.'
        : '';
      const details = [];
      let message = '';
      let touchesCore = true;

      if (mode === 'delete') {
        const gone = one
          ? 'будет удалена вместе с адресом, фильтрами и скачанными узлами — вернуть её будет нельзя.'
          : 'будут удалены вместе с адресами, фильтрами и скачанными узлами — вернуть их будет нельзя.';
        if (planData && planData.paused) {
          touchesCore = false;
          message = `${all} ${gone}`;
          details.push('Подписки уже приостановлены, роутер работает на ваших серверах — Xray перезапускаться не будет.');
        } else {
          message = `${all} ${gone} `
            + (offOwn || 'Трафик пойдёт через ваши серверы, конфигурация вернётся к виду до подписок.');
          details.push('Если подписки нужно отключить на время, используйте переключатель «Подписки работают»: он ничего не стирает.');
          details.push(...subsPauseDnsDetails(dns));
        }
      } else if (mode === 'pause') {
        const stop = one ? 'перестанет работать' : 'перестанут работать';
        const keep = 'Узлы и настройки подписок сохранятся — возобновить можно в любой момент.';
        message = offOwn
          ? `${all} ${stop}. ${offOwn} ${keep}`
          : `${all} ${stop}, трафик пойдёт через ваши серверы. ${keep}`;
        details.push(...subsPauseDnsDetails(dns));
        if (planData.returned_outbounds?.length) {
          details.push('Затронутые правила вернутся на ваши серверы — ' + planData.returned_outbounds.join(', ') + '.');
        }
      } else {
        const back = one
          ? 'вернётся в работу с теми узлами, с которыми была приостановлена'
          : 'вернутся в работу с теми узлами, с которыми были приостановлены';
        message = `${all} ${back}. Подписки, у которых за это время наступил срок, обновятся при ближайшей проверке.`;
        if (dns.outcome === 'restore') {
          details.push(`DNS-over-VLESS будет возвращён на ${subsRouteName(dns.to, false)}, как было до паузы.`);
        } else if (dns.outcome === 'keep') {
          details.push('DNS-over-VLESS продолжит работать как сейчас.');
        } else if (dns.outcome === 'recheck') {
          details.push('DNS-over-VLESS будет перенастроен: в режиме «Только подписка» ваши серверы убираются из конфига.');
        }
      }

      const candidates = touchesCore && mode !== 'resume' && dns.outcome === 'choose' && Array.isArray(dns.candidates)
        ? dns.candidates
        : [];
      const restartLine = Number(dns.restarts) > 1
        ? 'Xray будет перезапущен дважды: это займёт около 20 секунд.'
        : 'Xray будет перезапущен.';
      if (touchesCore && !candidates.length) details.push(restartLine);
      const texts = {
        pause: { title: 'Приостановить подписки?', okText: 'Приостановить' },
        resume: { title: 'Возобновить подписки?', okText: 'Возобновить' },
        delete: { title: 'Удалить все подписки?', okText: 'Удалить все' },
      }[mode];
      return {
        confirm: {
          title: texts.title,
          message,
          details,
          okText: texts.okText,
          // Удаление необратимо: красная кнопка и фокус на отмене.
          danger: mode === 'delete',
          focus: mode === 'delete' ? 'cancel' : 'ok',
        },
        candidates,
        restartLine,
      };
    }

    // Штатное окно подтверждения пишет текст через textContent, поэтому список
    // выбора подставляется следом и живёт до следующего открытия окна.
    async function subsConfirmPause(options) {
      const candidates = options.candidates || [];
      const ui = window.XKeen && XKeen.ui;
      if (!ui || typeof ui.confirm !== 'function') {
        // Без штатного окна переключать нечем: молчаливое «да» здесь недопустимо.
        return { ok: false, target: '' };
      }
      const pending = ui.confirm(options.confirm);
      let select = null;
      if (candidates.length) {
        const host = document.getElementById('confirm-modal-message');
        if (host) {
          const box = document.createElement('span');
          box.className = 'xk-sub-pause-choice';
          select = document.createElement('select');
          select.id = 'outbounds-subscriptions-pause-dns-target';
          select.className = 'xray-log-filter';
          select.setAttribute('aria-label', 'Маршрут для DNS-over-VLESS');
          candidates.forEach((item) => {
            const option = document.createElement('option');
            option.value = String(item && item.tag ? item.tag : '');
            option.textContent = subsRouteName(item, false);
            select.appendChild(option);
          });
          const note = document.createElement('span');
          note.className = 'xk-sub-pause-choice-note';
          note.textContent = options.restartLine;
          box.append(select, note);
          host.appendChild(box);
        }
      }
      const ok = await pending;
      return { ok: !!ok, target: select ? String(select.value || '') : '' };
    }

    function subsTransportPicker(group, select) {
      const subscriptions = new Map();
      group.candidates.forEach((node) => {
        const entry = subscriptions.get(node.subscription_id) || [];
        entry.push(node);
        subscriptions.set(node.subscription_id, entry);
      });
      if (![...subscriptions.values()].some((nodes) => nodes.length > 1) && !group.missing_nodes?.length) return null;
      const selected = group.selected_nodes || (group.selected ? [group.selected] : []);
      const checked = new Set(selected.map((node) => node.tag));
      select.setAttribute('aria-label', 'Подписка вместо ' + group.outbound_tag);
      select.add(new Option(group.required === false ? 'Продолжить без замены' : 'Выберите подписку', ''));
      for (const [id, nodes] of subscriptions) select.add(new Option(nodes[0].subscription_name || id, id));
      select.value = selected[0]?.subscription_id || (subscriptions.size === 1 ? subscriptions.keys().next().value : '');
      const fieldset = document.createElement('fieldset');
      fieldset.className = 'xk-sub-transport-options';
      const legend = document.createElement('legend');
      const list = document.createElement('div');
      const unknownCountry = countryFlag('ZZ');
      const help = document.createElement('span');
      help.className = 'modal-hint';
      help.textContent = 'Xray выберет доступный транспорт для DNS и трафика сайтов. Отмечайте узлы одного VPS.';
      fieldset.append(legend, list, help);
      if (group.missing_nodes?.length) {
        const missing = document.createElement('p');
        missing.className = 'modal-hint';
        missing.textContent = 'Недоступны: ' + group.missing_nodes.join(', ');
        fieldset.append(missing);
      }
      const getNodes = () => (subscriptions.get(select.value) || []).filter((node) => checked.has(node.tag));
      const updateLegend = () => { legend.textContent = 'Транспорты · выбрано ' + getNodes().length; };
      const render = () => {
        list.replaceChildren();
        fieldset.hidden = !select.value;
        for (const node of subscriptions.get(select.value) || []) {
          const option = document.createElement('label');
          const input = document.createElement('input');
          input.type = 'checkbox';
          input.checked = checked.has(node.tag);
          input.addEventListener('change', () => {
            if (input.checked) checked.add(node.tag);
            else checked.delete(node.tag);
            updateLegend();
          });
          const transport = { name: node.node_name };
          const country = nodeCountryFlagInfo(transport);
          option.append(input);
          option.insertAdjacentHTML('beforeend', countryFlagBadgeHtml(country?.code ? country : unknownCountry));
          option.append(nodeDisplayNameWithCountry(transport, node.label));
          list.append(option);
        }
        updateLegend();
      };
      select.addEventListener('change', render);
      render();
      return { fieldset, getNodes };
    }

    async function subsConfirmRouteMappings(groups, title, okText = 'Переключить') {
      const ui = window.XKeen && XKeen.ui;
      const host = document.getElementById('confirm-modal-message');
      const button = document.getElementById('confirm-modal-ok-btn');
      if (!ui?.confirm || !host || !button || !Array.isArray(groups) || !groups.length) return null;
      const pending = ui.confirm({
        title,
        message: groups.some((group) => group.required === false)
          ? 'Здесь можно закрепить узлы подписки за вашим правилом. Если для него уже настроен DNS, выберите хотя бы один узел.'
          : groups.some((group) => group.rules.length)
          ? 'Выберите узлы одного VPS для затронутых правил.'
          : 'Выберите узлы подписки вместо ваших серверов.',
        okText,
        danger: false,
        focus: 'cancel',
      });
      const fields = groups.map((group, i) => {
        const card = document.createElement('span');
        card.className = 'xk-sub-pause-choice xk-sub-route-mapping';
        const label = document.createElement('label');
        label.htmlFor = 'xk-sub-route-mapping-' + i;
        label.textContent = 'Узлы подписки вместо сервера ' + group.outbound_tag;
        const select = document.createElement('select');
        select.id = label.htmlFor;
        select.className = 'xray-log-filter';
        const picker = subsTransportPicker(group, select);
        if (!picker) {
          const placeholder = group.required === false ? 'Продолжить без замены' : 'Выберите узел подписки';
          select.add(new Option(group.candidates.length ? placeholder : 'Нет доступных узлов подписки', ''));
          group.candidates.forEach((node, index) => {
            const selected = group.selected?.subscription_id === node.subscription_id && group.selected?.node_key === node.node_key;
            select.add(new Option(node.label, String(index), false, selected));
          });
        }
        card.append(label);
        const ruleNames = group.rules.map((rule) => rule.ruleTag || 'Правило без названия');
        if (ruleNames.length) {
          const affectedRules = document.createElement('span');
          affectedRules.id = select.id + '-rules';
          affectedRules.textContent = (ruleNames.length === 1 ? 'Правило · ' : 'Правила · ') + ruleNames.join(', ');
          select.setAttribute('aria-describedby', affectedRules.id);
          card.append(affectedRules);
        }
        card.append(select);
        if (picker) card.append(picker.fieldset);
        if (group.rules.length) {
          const details = document.createElement('details');
          details.className = 'xk-hint-more';
          const summary = document.createElement('summary');
          summary.textContent = 'Какие сайты затронет выбор';
          details.append(summary);
          group.rules.forEach((rule, index) => {
            const row = document.createElement('p');
            const name = document.createElement('b');
            name.textContent = ruleNames[index];
            const domains = (Array.isArray(rule.domain) ? rule.domain : []).filter((domain) => typeof domain === 'string').map((domain) => {
              if (domain.startsWith('domain:')) return domain.slice(7) + ' и поддомены';
              if (/^ext:[^:]+:/.test(domain)) return 'Список GeoSite · ' + domain.split(':').slice(2).join(':');
              if (domain.startsWith('geosite:')) return 'Список GeoSite · ' + domain.slice(8);
              return domain.replace(/^full:/, '');
            });
            const conditions = Object.entries(rule)
              .filter(([key]) => key !== 'ruleTag' && key !== 'domain')
              .map(([key, value]) => key + ' ' + (Array.isArray(value) ? value.join(', ') : String(value)));
            row.append(name, document.createElement('br'), [...domains, ...conditions].join(', ') || 'Все сайты');
            details.append(row);
          });
          card.append(details);
        }
        host.append(card);
        const getNodes = picker?.getNodes || (() => group.candidates[select.value] ? [group.candidates[select.value]] : []);
        return { group, card, getNodes };
      });
      const note = document.createElement('span');
      note.className = 'xk-sub-pause-choice';
      const pauseNote = groups.some((group) => group.rules.length)
        ? 'При паузе подписок эти сайты снова будут открываться через ваши серверы. '
        : 'При паузе подписок панель вернёт ваши серверы. ';
      note.textContent = pauseNote + 'Если проверка не пройдёт, панель вернёт прежние настройки.';
      host.append(note);
      const update = () => {
        button.disabled = fields.some(({ group, getNodes }) => group.required !== false && !getNodes().length);
      };
      fields.forEach(({ card }) => card.addEventListener('change', update));
      update();
      try {
        if (!(await pending) || button.disabled) return null;
        return fields.flatMap(({ group, getNodes }) => {
          const nodes = getNodes();
          if (group.missing_nodes?.length && nodes.length === group.selected_nodes.length
              && nodes.every((node) => group.selected_nodes.some((saved) => saved.tag === node.tag))) return [];
          const choice = { outbound_tag: group.outbound_tag, subscription_id: nodes[0]?.subscription_id ?? null,
            revision: group.revision };
          return [{ ...choice, ...(nodes.length > 1
            ? { node_keys: nodes.map((node) => node.node_key) }
            : { node_key: nodes[0]?.node_key ?? null }) }];
        });
      } finally {
        button.disabled = false;
      }
    }

    // Чем кончилась операция, видно по списку подписок.
    function subsSwitchReached(mode, data) {
      if (mode === 'delete') return !(Array.isArray(data.subscriptions) && data.subscriptions.length);
      return !!data.paused === (mode === 'pause');
    }

    // Перезапуск ядра может оборвать и само соединение с панелью. Операция на
    // роутере при этом доходит до конца, поэтому итог берём из списка подписок.
    // settleMs — сколько ещё ждать после первого ответа роутера: ноль, когда список
    // меняется раньше перезапуска и первый же ответ окончателен.
    async function subsAwaitOutcome(reached, settleMs) {
      const deadline = Date.now() + 90000;
      let answered = false;
      let answeredAt = 0;
      while (Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 3000));
        try {
          const ctrl = new AbortController();
          const timer = setTimeout(() => ctrl.abort(), 5000);
          const res = await fetch('/api/xray/subscriptions', {
            cache: 'no-store', signal: ctrl.signal, headers: { 'X-Subscriptions-Wait-Switch': '1' },
          });
          clearTimeout(timer);
          const data = await res.json().catch(() => null);
          if (res.ok && data && data.ok !== false) {
            answered = true;
            if (reached(data)) return data;
            if (!answeredAt) answeredAt = Date.now();
            if (settleMs != null && Date.now() - answeredAt >= settleMs) return false;
          }
        } catch (e) {}
      }
      return answered ? false : null;
    }

    async function subsSendSwitch(mode, dnsTarget, routeMappings) {
      const endpoint = { pause: 'pause', resume: 'resume', delete: 'delete-all' }[mode];
      let res = null;
      let data = null;
      try {
        res = await fetch('/api/xray/subscriptions/' + endpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ dns_target: dnsTarget || '', route_mappings: routeMappings }),
        });
        data = await res.json().catch(() => ({}));
      } catch (e) {
        subsSetStatus('Связь с роутером прервалась на время перезапуска Xray. Жду итог…', false, false, { busy: true });
        const settled = await subsAwaitOutcome((list) => subsSwitchReached(mode, list));
        if (settled) {
          // Ответ потерян вместе с соединением; что панель не вернула на место,
          // она запомнила и отдаёт со списком.
          const notice = settled.switch_notice || {};
          const ours = String(notice.action || '').replace('_', '-') === endpoint;
          return { ok: true, dns: {}, warning: ours ? String(notice.warning || '') : '' };
        }
        if (settled === null) {
          throw new Error('связь с роутером не восстановилась. Операция могла завершиться — обновите страницу.');
        }
        throw new Error('после восстановления связи подписки остались в прежнем состоянии.');
      }
      if (res.status === 409 && data && data.code === 'dns_target_choice_required') {
        return { choice: Array.isArray(data.candidates) ? data.candidates : [] };
      }
      if (res.status === 409 && data?.code === 'route_mapping_choice_required') return { routeMappings: data.route_mappings };
      if (!res.ok || !data || data.ok === false) {
        throw new Error(String((data && (data.error || data.message)) || ('HTTP ' + res.status)));
      }
      return data;
    }

    function subsSwitchSummary(data, mode) {
      const dns = (data && data.dns) || {};
      const to = Array.isArray(dns.to) ? dns.to.filter(Boolean).join(', ') : '';
      let tail = '';
      if (dns.action === 'moved') tail = dns.restored ? ` DNS-over-VLESS возвращён на «${to}».` : ` DNS-over-VLESS переведён на «${to}».`;
      else if (dns.action === 'disabled') tail = ' DNS-over-VLESS выключен, DNS вернулся роутеру.';
      else if (dns.action === 'enabled') tail = ` DNS-over-VLESS снова включён через «${to}».`;
      else if (dns.action === 'resynced') tail = ' DNS-over-VLESS перенастроен на прежнем маршруте.';
      const head = {
        pause: 'Подписки приостановлены.',
        resume: 'Подписки возобновлены.',
        delete: 'Все подписки удалены. Конфигурация возвращена к вашим серверам.',
      }[mode];
      return head + tail;
    }

    const SUBS_SWITCH_TEXTS = {
      pause: {
        draft: 'Приостановить подписки и потерять текущий черновик формы?',
        ok: 'Приостановить',
        busy: 'Приостанавливаю подписки и перезапускаю Xray…',
        failed: 'Подписки не приостановлены: ',
      },
      resume: {
        draft: 'Возобновить подписки и потерять текущий черновик формы?',
        ok: 'Возобновить',
        busy: 'Возобновляю подписки и перезапускаю Xray…',
        failed: 'Подписки не возобновлены: ',
      },
      delete: {
        draft: 'Удалить все подписки и потерять текущий черновик формы?',
        ok: 'Удалить все',
        busy: 'Удаляю подписки…',
        failed: 'Подписки не удалены: ',
      },
    };

    // Пауза, возобновление и удаление всех подписок — одна и та же последовательность:
    // прогноз, подтверждение, запрос, перечитать список.
    async function subsRunSwitch(mode) {
      if (_subscriptionsSwitchBusy) return false;
      const texts = SUBS_SWITCH_TEXTS[mode];
      const draftOk = await subsConfirmDiscardDraft({
        message: texts.draft,
        okText: texts.ok,
        cancelText: 'Остаться',
      });
      if (!draftOk) return false;

      let planData = null;
      try {
        const res = await fetch('/api/xray/subscriptions/pause-plan', { cache: 'no-store' });
        planData = await res.json().catch(() => ({}));
        if (!res.ok || !planData || planData.ok === false) {
          throw new Error(String((planData && (planData.error || planData.message)) || ('HTTP ' + res.status)));
        }
      } catch (e) {
        const msg = 'Не удалось проверить, что изменит это действие: ' + String(e && e.message ? e.message : e);
        subsSetStatus(msg, true);
        try { toastXkeen(msg, 'error'); } catch (e2) {}
        return false;
      }

      let options = subsSwitchConfirmOptions(planData, mode);
      const groups = mode === 'resume' ? planData.route_mappings : null;
      let answer = groups?.length
        ? { routeMappings: await subsConfirmRouteMappings(groups, options.confirm.title) }
        : await subsConfirmPause(options);
      if (groups?.length) answer.ok = !!answer.routeMappings;
      if (!answer.ok) return false;

      const prevActive = getActiveFragment();
      _subscriptionsSwitchBusy = true;
      subsRenderPauseState();
      try {
        let data = null;
        for (let attempt = 0; attempt < 3; attempt += 1) {
          subsSetStatus(texts.busy, false, false, { busy: true });
          data = await subsSendSwitch(mode, answer.target, answer.routeMappings);
          if (data?.routeMappings) {
            if (attempt === 2) throw new Error('Список узлов или правил меняется. Повторите переключение.');
            answer = { ...answer, routeMappings: await subsConfirmRouteMappings(data.routeMappings, options.confirm.title) };
            if (!answer.routeMappings) {
              subsSetStatus('', false);
              return false;
            }
            data = null;
            continue;
          }
          if (!data || !data.choice) break;
          // Прогноз не угадал: маршрутов для DNS оказалось несколько. Ничего не изменено.
          options = subsSwitchConfirmOptions(
            { total: planData.total, dns: { outcome: 'choose', candidates: data.choice, restarts: 2 } },
            mode,
          );
          answer = { ...answer, ...await subsConfirmPause(options) };
          if (!answer.ok) {
            subsSetStatus('', false);
            return false;
          }
          data = null;
        }
        if (!data) throw new Error('не удалось выбрать маршрут для DNS-over-VLESS.');
        // Своё уведомление: журнал операций про это сам ничего не всплывает.
        const summary = subsSwitchSummary(data, mode);
        if (mode === 'delete') {
          try { subsResetForm(); } catch (eReset) {}
        }
        await subsLoad();
        // Что панель не вернула на место, остаётся в строке статуса: уведомление гаснет само.
        const warning = String((data && data.warning) || '').trim();
        subsSetStatus(warning ? summary + ' ' + warning : summary, false, !warning, { warning: !!warning });
        try { toastXkeen(summary, 'success'); } catch (e3) {}
        if (warning) {
          try { toastXkeen(warning, 'warning'); } catch (eWarn) {}
        }
        await subsSyncOutboundsViewAfterMutation({ prevActive, touchedFiles: [] });
        await subsSyncRoutingViewAfterMutation({
          routingChanged: true,
          routingFile: '05_routing.json',
          observatoryChanged: true,
          observatoryFile: '07_observatory.json',
        });
        try { await refreshRestartLog(); } catch (e4) {}
        return true;
      } catch (e) {
        const msg = texts.failed + String(e && e.message ? e.message : e);
        try { await subsLoad(); } catch (e5) {}
        subsSetStatus(msg, true);
        try { toastXkeen(msg, 'error'); } catch (e6) {}
        return false;
      } finally {
        _subscriptionsSwitchBusy = false;
        subsRenderPauseState();
      }
    }

    function subsToggleAll() {
      return subsRunSwitch(_subscriptionsPaused ? 'resume' : 'pause');
    }

    function subsDeleteAll() {
      return subsRunSwitch('delete');
    }

    async function subsRefreshDue() {
      const ok = await subsConfirmDiscardDraft({
        message: 'Обновить просроченные подписки и потерять текущий черновик формы?',
        okText: 'Обновить просроченные',
        cancelText: 'Остаться',
      });
      if (!ok) return false;
      subsSetStatus('Проверяю просроченные подписки…', false, false, { busy: true });
      const prevActive = getActiveFragment();
      const restart = shouldRestartAfterSave();
      const stamps = subsUpdateStamps();
      try {
        let res = null;
        let data = null;
        try {
          res = await fetch('/api/xray/subscriptions/refresh-due?offer_route_mappings=1&restart=' + (restart ? '1' : '0'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: '{}',
          });
        } catch (eLink) {
          const results = await subsRefreshOutcomeAfterLinkLoss(stamps, '');
          data = { ok: true, updated: results.length, ok_count: results.filter((item) => item.ok).length, results };
        }
        if (res) {
          data = await res.json().catch(() => ({}));
          if (!res.ok || !data || data.ok === false) {
            throw new Error(String((data && (data.error || data.message)) || ('HTTP ' + res.status)));
          }
        }
        const results = Array.isArray(data.results) ? data.results : [];
        let resolved = 0;
        for (const [index, item] of results.entries()) {
          if (item?.code !== 'route_mapping_choice_required') continue;
          const result = await subsRefresh(item.id, { skipDraftConfirm: true, batch: true });
          if (!result) break;
          results[index] = result;
          resolved += 1;
        }
        const updatedCount = Number(data.updated || 0);
        const okCount = Number(data.ok_count || 0) + resolved;
        const failedItems = results.filter((item) => item && item.ok === false);
        const failedCount = failedItems.length;
        const firstError = String((failedItems[0] && (failedItems[0].error || failedItems[0].message)) || '').trim();
        const msg = `Просроченные обновлены: ${okCount} / ${updatedCount}` + (failedCount ? ` · ошибок ${failedCount}` : '');
        subsSetStatus(msg, !!failedCount, !failedCount);
        await subsSyncOutboundsViewAfterMutation({
          prevActive,
          touchedFiles: results
            .filter((item) => !!(item && item.changed && item.output_file))
            .map((item) => item.output_file),
        });
        await subsSyncRoutingViewAfterMutation({
          routingChanged: results.some((item) => !!(item && item.routing_changed)),
          routingFile: results
            .map((item) => item && item.routing_file)
            .find((value) => !!String(value || '').trim()),
          observatoryChanged: results.some((item) => !!(item && item.observatory_changed)),
          observatoryFile: '07_observatory.json',
        });
        try { await refreshRestartLog(); } catch (e2) {}
        const changedCount = results.filter((item) => !!(item && (item.changed || item.observatory_changed || item.routing_changed))).length;
        const restartedCount = results.filter((item) => !!(item && item.restarted)).length;
        if (failedCount) {
          const errorNote = firstError ? ` Последняя ошибка: ${firstError}` : '';
          const failureMsg = okCount > 0
            ? `Просроченные подписки: успешно ${okCount}, ошибок ${failedCount}.${errorNote}`
            : `Просроченные подписки не обновились: ошибок ${failedCount}.${errorNote}`;
          try { toastXkeen(failureMsg, okCount > 0 ? 'warning' : 'error'); } catch (eFail) {}
        } else if (!changedCount) {
          const idleMsg = updatedCount > 0
            ? 'Просроченные подписки проверены: изменений нет.'
            : 'Обновлять пока нечего: просроченных подписок нет.';
          try { toastXkeen(idleMsg, 'info'); } catch (e3) {}
        } else if (results.some((item) => item && item.hot_applied)) {
          try { toastXkeen(`Подписки Xray применены без перезапуска: ${changedCount}.`, 'success'); } catch (eHot) {}
        } else if (!restartedCount) {
          const restartNote = restart ? ' Перезапуск xkeen не выполнялся.' : ' Авто-перезапуск xkeen выключен.';
          try { toastXkeen(`Подписки Xray обновлены: ${changedCount}.` + restartNote, 'success'); } catch (e4) {}
        }
        await subsLoad();
        return true;
      } catch (e) {
        const errText = String(e && e.message ? e.message : e);
        subsSetStatus('Ошибка: ' + errText, true);
        try { toastXkeen('Ошибка обновления просроченных: ' + errText, 'error'); } catch (e2) {}
        await subsLoad();
        return false;
      }
    }

    function subsPluralSubscriptions(count) {
      const n = Math.abs(Number(count) || 0);
      const tail = n % 100;
      if (tail >= 11 && tail <= 14) return 'подписок';
      switch (n % 10) {
        case 1: return 'подписку';
        case 2:
        case 3:
        case 4: return 'подписки';
        default: return 'подписок';
      }
    }

    function subsOverduePhrase(count) {
      const n = Math.abs(Number(count) || 0);
      const tail = n % 100;
      const last = n % 10;
      if (tail < 11 || tail > 14) {
        if (last === 1) return `${n} подписка просрочена`;
        if (last >= 2 && last <= 4) return `${n} подписки просрочены`;
      }
      return `${n} подписок просрочены`;
    }

    function subsFormatShift(seconds) {
      const total = Math.abs(Math.round(Number(seconds) || 0));
      const hours = Math.floor(total / 3600);
      const minutes = Math.round((total % 3600) / 60);
      if (hours && minutes) return `${hours} ч ${minutes} мин`;
      if (hours) return `${hours} ч`;
      return `${minutes} мин`;
    }

    async function subsFetchAlignmentPlan(dry) {
      const res = await fetch('/api/xray/subscriptions/align-schedule' + (dry ? '?dry=1' : ''), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data || data.ok === false) {
        throw new Error(String((data && (data.error || data.message)) || ('HTTP ' + res.status)));
      }
      return data;
    }

    async function subsAlignSchedule() {
      const allowed = await subsConfirmDiscardDraft({
        message: 'Выровнять расписание подписок и потерять текущий черновик формы?',
        okText: 'Выровнять',
        cancelText: 'Остаться',
      });
      if (!allowed) return false;

      subsSetStatus('Считаю общий срок обновления…', false, false, { busy: true });
      let plan;
      try {
        plan = await subsFetchAlignmentPlan(true);
      } catch (e) {
        const errText = String(e && e.message ? e.message : e);
        subsSetStatus('Ошибка: ' + errText, true);
        try { toastXkeen('Не удалось посчитать выравнивание: ' + errText, 'error'); } catch (e2) {}
        return false;
      }

      if (String(plan.reason || '') === 'nothing_to_align') {
        subsSetStatus('Выравнивать нечего: расписание есть меньше чем у двух подписок.', false, true);
        try { toastXkeen('Выравнивать нечего: расписание есть меньше чем у двух подписок.', 'info'); } catch (e) {}
        return false;
      }
      if (String(plan.reason || '') === 'already_aligned') {
        subsSetStatus('Сроки уже сведены к одному моменту.', false, true);
        try { toastXkeen('Сроки уже сведены к одному моменту.', 'info'); } catch (e) {}
        return false;
      }

      const total = Number(plan.total || 0);
      const anchorLabel = subsFormatTime(plan.anchor_ts);
      const deferred = !!plan.anchor_deferred;
      const overdue = Number(plan.overdue_count || 0);
      const moves = Array.isArray(plan.moves) ? plan.moves : [];
      const widest = moves.reduce((acc, item) => {
        const shift = Math.abs(Number(item && item.shift_sec) || 0);
        return shift > Math.abs(Number(acc && acc.shift_sec) || 0) ? item : acc;
      }, null);

      const details = [];
      if (widest) {
        const who = String((widest.tag || widest.id) || '').trim();
        details.push(`Самый большой сдвиг — ${subsFormatShift(widest.shift_sec)}` + (who ? ` (${who}).` : '.'));
      }
      if (deferred) {
        details.push(
          `${subsOverduePhrase(overdue)}: выравнивание запустит ${overdue === 1 ? 'её' : 'их'} обновление `
          + 'в ближайшую минуту, одним перезапуском ядра.'
        );
      } else {
        details.push('Подписки не скачиваются, ядро не перезапускается.');
      }

      const confirmed = await confirmXkeenAction({
        title: 'Выровнять расписание',
        message: `Сведу ${total} ${subsPluralSubscriptions(total)} на ${anchorLabel}` + (deferred ? ' — через минуту.' : '.'),
        details,
        okText: 'Выровнять',
        cancelText: 'Остаться',
        danger: false,
      });
      if (!confirmed) {
        subsSetStatus('Выравнивание отменено.', false, true);
        return false;
      }

      subsSetStatus('Выравниваю расписание…', false, false, { busy: true });
      try {
        const applied = await subsFetchAlignmentPlan(false);
        const appliedTotal = Number(applied.total || total);
        const msg = `Расписание выровнено: ${appliedTotal} ${subsPluralSubscriptions(appliedTotal)} на ${subsFormatTime(applied.anchor_ts)}`;
        subsSetStatus(msg, false, true);
        try { toastXkeen(msg, 'success'); } catch (e) {}
        await subsLoad();
        return true;
      } catch (e) {
        const errText = String(e && e.message ? e.message : e);
        subsSetStatus('Ошибка: ' + errText, true);
        try { toastXkeen('Ошибка выравнивания: ' + errText, 'error'); } catch (e2) {}
        await subsLoad();
        return false;
      }
    }

    // Адрес без того, что не отличает одну подписку от другой.
    function subsAddressKey(url) {
      const text = String(url || '').trim();
      try {
        const parsed = new URL(text);
        if (parsed.host) return (parsed.host + parsed.pathname).replace(/\/+$/, '').toLowerCase();
      } catch (e) {}
      return text;
    }

    // Другой адрес у сохранённой подписки чаще значит «хотел добавить ещё
    // одну», чем «провайдер выдал новую ссылку»: спрашиваем, пока не поздно.
    async function subsConfirmAddressChange(payload) {
      const id = String(payload && payload.id || '').trim();
      const saved = id ? subsFindById(subsCleanId(id)) : null;
      if (!saved) return true;
      const before = String(saved.url || '').trim();
      const after = String(payload.url || '').trim();
      if (!before || subsAddressKey(before) === subsAddressKey(after)) return true;
      const label = String(saved.tag || saved.name || saved.id || '').trim();
      try {
        return !!(await confirmXkeenAction({
          title: 'Адрес подписки изменился',
          message: `Изменить адрес подписки «${label}»?`,
          details: [
            `Было: ${subsShortUrl(before)}`,
            `Станет: ${subsShortUrl(after)}`,
            'Файл узлов и префикс тегов останутся прежними, старые узлы заменятся новыми.',
            'Если это другая подписка — закройте это окно, нажмите «Очистить форму» и добавьте её как новую.',
          ],
          okText: 'Изменить адрес',
          cancelText: 'Отмена',
        }));
      } catch (e) {
        return false;
      }
    }

    async function subsSave(e) {
      if (e && typeof e.preventDefault === 'function') e.preventDefault();
      const sync = subsSyncSubscriptionFormState();
      const validationMsg = subsFirstValidationError(sync.validation);
      if (!sync.validation.valid) {
        subsSetStatus(validationMsg || 'Проверь форму подписки.', true);
        return false;
      }
      const payload = subsBuildPayload(sync.formState);
      const savingNew = !String(payload.id || '').trim();
      if (!(await subsConfirmAddressChange(payload))) return false;

      _subscriptionSaveBusy = true;
      subsSyncSubscriptionFormState();
      subsSetStatus('Сохраняю…', false, false, { busy: true });
      try {
        const res = await fetch('/api/xray/subscriptions', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data || data.ok === false) {
          throw new Error(String((data && (data.error || data.message)) || ('HTTP ' + res.status)));
        }
        const sub = data.subscription || {};
        const rawId = String(sub.id || payload.id || '').trim();
        const id = rawId ? subsCleanId(rawId) : '';
        _subscriptionPreview = null;
        if (id) {
          _subscriptionEditId = id;
          try { $(SUB_IDS.id).value = id; } catch (e2) {}
        }
        subsSetStatus('Сохранено.', false, true);
        await subsLoad();
        if ($(SUB_IDS.refreshNow) && $(SUB_IDS.refreshNow).checked && id && !_subscriptionsPaused) {
          await subsRefresh(id, { skipDraftConfirm: true });
        } else {
          try { toastXkeen('Подписка сохранена', 'success'); } catch (e3) {}
          // Иначе следующая подписка, набранная поверх, сохранилась бы под
          // id предыдущей и заменила её.
          if (savingNew) subsPrepareNextSubscription();
        }
        return true;
      } catch (err) {
        const msg = 'Ошибка сохранения: ' + String(err && err.message ? err.message : err);
        subsSetStatus(msg, true);
        try { toastXkeen(msg, 'error'); } catch (e4) {}
        return false;
      } finally {
        _subscriptionSaveBusy = false;
        try { subsSyncSubscriptionFormState(); } catch (e5) {}
      }
    }

    // Ответ на удаление потерян вместе с соединением: запись из списка панель
    // убирает ещё до перезапуска, а что не вернула на место — отдаёт со списком.
    async function subsDeleteOutcomeAfterLinkLoss(subId, known) {
      subsSetStatus('Связь с роутером прервалась на время перезапуска Xray. Жду итог…', false, false, { busy: true });
      const target = subsCleanId(subId);
      const settled = await subsAwaitOutcome((list) => {
        const items = Array.isArray(list.subscriptions) ? list.subscriptions : [];
        return !items.some((item) => subsCleanId(item && item.id) === target);
      }, 0);
      if (settled === null) {
        throw new Error('связь с роутером не восстановилась. Удаление могло завершиться — обновите страницу.');
      }
      if (!settled) {
        throw new Error('после восстановления связи подписка осталась на месте.');
      }
      const notice = settled.switch_notice || {};
      const ours = String(notice.action || '') === 'delete' && subsCleanId(notice.subject) === target;
      const outputFile = String((known && known.output_file) || '');
      return {
        ok: true,
        warning: ours ? String(notice.warning || '') : '',
        deleted: outputFile ? { output_file: outputFile } : null,
        // Что именно задето, знал только потерянный ответ: перечитываем всё.
        routing_changed: true,
        observatory_changed: true,
      };
    }

    async function subsDelete(id) {
      const subId = String(id || '').trim();
      if (!subId) return false;
      const prevActive = getActiveFragment();
      const deletingActiveSubscription = String(_subscriptionEditId || '') === subId;
      try {
        const deleteOk = await confirmXkeenAction({
          title: 'Удалить подписку?',
          message: 'Удалить подписку и её файл узлов?',
          okText: 'Удалить',
          cancelText: 'Отмена',
          danger: true,
        });
        if (!deleteOk) return false;
      } catch (e) {
        return false;
      }
      const ok = await subsConfirmDiscardDraft({
        message: 'Удалить подписку и потерять текущий черновик формы?',
        okText: 'Продолжить',
        cancelText: 'Остаться',
      });
      if (!ok) return false;
      const restart = shouldRestartAfterSave();
      const known = subsFindById(subId);
      subsSetStatus('Удаляю…', false, false, { busy: true });
      try {
        let res = null;
        let data = null;
        let routeMappings;
        for (let attempt = 0; attempt < 3; attempt += 1) {
          try {
            const options = { method: 'DELETE' };
            if (routeMappings) {
              options.headers = { 'Content-Type': 'application/json' };
              options.body = JSON.stringify({ route_mappings: routeMappings });
            }
            res = await fetch('/api/xray/subscriptions/' + encodeURIComponent(subId) + '?restart=' + (restart ? '1' : '0'), options);
          } catch (eLink) {
            res = null;
            data = await subsDeleteOutcomeAfterLinkLoss(subId, known);
            break;
          }
          data = await res.json().catch(() => ({}));
          if (res.status !== 409 || data?.code !== 'route_mapping_choice_required' || attempt === 2) break;
          routeMappings = await subsConfirmRouteMappings(data.route_mappings, 'Выберите замену перед удалением', 'Удалить и применить');
          if (!routeMappings) {
            subsSetStatus('Удаление отменено.', false);
            return false;
          }
        }
        if (res) {
          if (!res.ok || !data || data.ok === false) {
            throw new Error(String((data && (data.error || data.message)) || ('HTTP ' + res.status)));
          }
        }
        const warning = String((data && data.warning) || '').trim();
        subsSetStatus(warning ? 'Удалено. ' + warning : 'Удалено.', false, !warning, { warning: !!warning });
        if (warning) {
          try { toastXkeen(warning, 'warning'); } catch (eWarn) {}
        }
        if (deletingActiveSubscription) subsResetForm();
        await subsSyncOutboundsViewAfterMutation({
          prevActive,
          touchedFiles: [data && data.deleted && data.deleted.output_file],
          removedFiles: [data && data.deleted && data.deleted.output_file],
        });
        await subsSyncRoutingViewAfterMutation({
          routingChanged: !!(data && data.routing_changed),
          routingFile: data && data.routing_file,
          observatoryChanged: !!(data && data.observatory_changed),
          observatoryFile: '07_observatory.json',
          removedFiles: [data && data.deleted && data.deleted.output_file],
        });
        await subsLoad();
        return true;
      } catch (err) {
        subsSetStatus('Ошибка удаления: ' + String(err && err.message ? err.message : err), true);
        await subsLoad();
        return false;
      }
    }

    async function subsOpen(source = '') {
      let modal = null;
      try {
        modal = subsEnsureModal();
      } catch (err) {
        const msg = 'Не удалось открыть окно подписок: ' + String(err && err.message ? err.message : err);
        try { toastXkeen(msg, 'error'); } catch (e) {}
        const statusEl = $('outbounds-status');
        if (statusEl) statusEl.textContent = msg;
        return;
      }
      if (!modal) return;
      if (_subscriptionSuspended) {
        _subscriptionSuspended = false;
        subsShow(true);
        if (source) {
          if ($(SUB_IDS.url).value.trim() !== source) {
            const keepGoing = await subsConfirmDiscardDraft({
              message: 'Заменить текущий черновик ссылкой из шаблонов?',
              okText: 'Перенести ссылку',
              cancelText: 'Оставить черновик',
              restore: false,
            });
            if (!keepGoing) return;
            subsResetForm();
          }
          subsOpenImportedSource(source);
        }
        return;
      }
      try { wireSubscriptionsModalControls(modal); } catch (e) {}
      try { subsResetForm(); } catch (e) {}
      subsShow(true);
      if (source) {
        subsOpenImportedSource(source);
      } else {
        subsShowMobileView('list', window.matchMedia(MOBILE_LAYOUT_QUERY).matches);
        subsSetStatus('', false);
      }
      await Promise.all([subsLoadDetectedRequestProfile(), subsLoad(), subsLoadHotApply()]);
      try { subsSyncSubscriptionFormState(); } catch (e) {}
      if (!window.matchMedia(MOBILE_LAYOUT_QUERY).matches) $(SUB_IDS.url).focus();
    }

    function subsOpenImportedSource(source) {
      $(SUB_IDS.url).value = source;
      subsSyncSubscriptionFormState();
      subsShowMobileView('form');
      subsSetStatus('Ссылка перенесена из шаблонов. Нажмите «Предпросмотр», чтобы увидеть узлы.', false);
      $(SUB_IDS.preview).focus();
    }

    async function subsClose() {
      const ok = await subsConfirmDiscardDraft({
        message: 'Закрыть окно подписок и потерять текущий черновик?',
        okText: 'Закрыть',
        cancelText: 'Остаться',
      });
      if (!ok) return false;
      try { subsDiscardUnprotectedDraftOnClose(); } catch (e) {}
      try { subsShowHelp(false); } catch (e0) {}
      try { subsShowHelp(false, 'hotApply'); } catch (eHot) {}
      clearTimeout(_subscriptionFilterTimer);
      clearTimeout(_subscriptionScheduleTimer);
      ++_subscriptionFilterGeneration;
      ++_subscriptionScheduleGeneration;
      _subscriptionFilterController?.abort();
      _subscriptionFilterController = null;
      subsShow(false);
      try { subsResetForm(); } catch (e) {}
      return true;
    }

    function wireSubscriptionsModalControls(modalEl) {
      const modal = modalEl || $(SUB_IDS.modal);
      if (!modal || (modal.dataset && modal.dataset.xkWired === '1')) return;

      modal.addEventListener('scroll', (event) => {
        const menu = subsActiveRowActions(modal);
        if (menu && !menu.contains(event.target)) subsCloseRowActions(menu, false);
      }, true);
      if (!HTMLElement.prototype.showPopover) {
        modal.addEventListener('pointerdown', (event) => {
          if (!event.target.closest('.xk-sub-action-menu, .xk-sub-more')) {
            subsCloseRowActions(subsActiveRowActions(modal), false);
          }
        });
      }
      modal.querySelector('.xk-sub-mobile-nav').addEventListener('click', (event) => {
        const button = event.target.closest('button[data-sub-view]');
        if (button && modal.dataset.subView !== button.dataset.subView) subsShowMobileView(button.dataset.subView);
      });
      window.matchMedia(MOBILE_LAYOUT_QUERY).addEventListener('change', () => {
        if (!modal.classList.contains('hidden') && modal.dataset.subView === 'nodes' && !_subscriptionEditId && !_subscriptionPreview) {
          subsRenderNodeList();
        }
      });
      $(SUB_IDS.nodesList).addEventListener('click', (event) => {
        const button = event.target.closest('.xk-sub-node-ping[data-sub-id]');
        if (!button || button.disabled) return;
        event.stopPropagation();
        void subsProbeNode(button.dataset.subId, button.dataset.nodeKey);
      });

      wireButton(SUB_IDS.close, () => { void subsClose(); });
      const resetForm = async (showForm = false) => {
        const ok = await subsConfirmDiscardDraft({
          message: 'Очистить форму подписки и потерять текущий черновик?',
          okText: 'Очистить',
          cancelText: 'Остаться',
          restore: false,
        });
        if (!ok) return;
        subsResetForm();
        subsSetStatus('', false);
        if (showForm) subsShowMobileView('form', true);
      };
      wireButton(SUB_IDS.reset, () => resetForm());
      wireButton('outbounds-subscriptions-new-btn', () => resetForm(true));
      wireButton(SUB_IDS.nodesAll, async () => {
        const ok = await subsConfirmDiscardDraft({
          message: 'Показать все сохранённые серверы и сбросить изменения в черновике?',
          okText: 'Показать все серверы',
          cancelText: 'Остаться',
          restore: false,
        });
        if (!ok) return;
        subsResetForm();
        subsSetStatus('', false);
        modal.querySelector('.xk-sub-mobile-nav [data-sub-view="nodes"]').focus({ preventScroll: true });
        modal.querySelector('.modal-body').scrollTop = 0;
      });
      wireButton(SUB_IDS.refreshDue, () => { void subsRefreshDue(); });
      wireButton(SUB_IDS.deleteAll, () => { void subsDeleteAll(); });
      try {
        const master = $(SUB_IDS.master);
        if (master && master.dataset.xkWired !== '1') {
          master.dataset.xkWired = '1';
          // Положение рубильника меняет только ответ сервера, не сам щелчок.
          master.addEventListener('click', (event) => {
            event.preventDefault();
            void subsToggleAll();
          });
        }
      } catch (eMaster) {}
      wireButton(SUB_IDS.align, () => { void subsAlignSchedule(); });
      wireButton(SUB_IDS.preview, () => { void subsPreview(); });
      wireButton(SUB_IDS.importRouting, async () => {
        const trigger = $(SUB_IDS.importRouting);
        trigger.disabled = true;
        try {
          await subsOpenRoutingTemplates($(SUB_IDS.url).value.trim(), trigger);
        } catch (error) {
          subsSetStatus(error.message, true);
        } finally {
          trigger.disabled = false;
        }
      });
      wireButton(SUB_IDS.nodesPingAll, () => {
        void subsProbeAllNodes();
      });
      const probeModeRoot = $(SUB_IDS.nodesProbeMode);
      if (probeModeRoot && (!probeModeRoot.dataset || probeModeRoot.dataset.xkProbeModeBound !== '1')) {
        probeModeRoot.addEventListener('click', (event) => {
          const button = event && event.target && event.target.closest
            ? event.target.closest('[data-probe-mode]')
            : null;
          if (!button || button.disabled) return;
          subsSetProbeMode(button.getAttribute('data-probe-mode'));
        });
        if (probeModeRoot.dataset) probeModeRoot.dataset.xkProbeModeBound = '1';
      }
      subsSyncProbeModeControl();
      wireButton(SUB_IDS.nodesShowHidden, () => {
        _subscriptionShowHidden = !_subscriptionShowHidden;
        try { subsRenderNodeList(); } catch (e) {}
      });
      wireEntwareMarkButton(SUB_IDS.sockoptMark, () => {
        try { subsSyncSubscriptionFormState(); } catch (e) {}
      });
      const requestModeRoot = $(SUB_IDS.requestProfileMode) && $(SUB_IDS.requestProfileMode).parentElement;
      if (requestModeRoot && requestModeRoot.querySelectorAll) {
        Array.from(requestModeRoot.querySelectorAll('[data-request-profile-mode]')).forEach((button) => {
          if (button.dataset.xkSubRequestModeBound === '1') return;
          button.dataset.xkSubRequestModeBound = '1';
          button.addEventListener('click', () => {
            const nextMode = String(button.getAttribute('data-request-profile-mode') || 'auto');
            subsSelectRequestProfileMode(nextMode);
          });
        });
      }
      wireButton(SUB_IDS.requestProfileReset, () => {
        subsWriteRequestProfile(Object.assign({}, _subscriptionDetectedProfile, { mode: 'custom' }));
        subsClearPreview(true);
        subsSyncSubscriptionFormState();
      });
      for (const kind of ['requestProfile', 'hotApply']) {
        wireButton(SUB_IDS[kind + 'Help'], () => subsShowHelp(true, kind));
        wireButton(SUB_IDS[kind + 'HelpClose'], () => subsShowHelp(false, kind));
        wireButton(SUB_IDS[kind + 'HelpDone'], () => subsShowHelp(false, kind));
        const help = $(SUB_IDS[kind + 'HelpModal']);
        if (help && help.dataset.xkSubHelpBound !== '1') {
          help.addEventListener('click', (event) => {
            if (event.target === help) subsShowHelp(false, kind);
          });
          help.dataset.xkSubHelpBound = '1';
        }
      }
      $(SUB_IDS.hotApply).addEventListener('change', () => void subsToggleHotApply());

      const form = $(SUB_IDS.form);
      if (form) {
        form.addEventListener('submit', subsSave);
      }
      [
        {
          id: SUB_IDS.url,
          event: 'input',
          clearPreview: (el) => _subscriptionPreview && String(el.value || '').trim() !== String(_subscriptionPreview.url || ''),
        },
        {
          id: SUB_IDS.name,
          event: 'input',
          clearPreview: () => !!_subscriptionPreview,
        },
        {
          id: SUB_IDS.tag,
          event: 'input',
          clearPreview: () => !!_subscriptionPreview,
        },
        {
          id: SUB_IDS.interval,
          event: 'input',
        },
        {
          id: SUB_IDS.enabled,
          event: 'change',
        },
        {
          id: SUB_IDS.ping,
          event: 'change',
        },
        {
          id: SUB_IDS.routingMode,
          event: 'change',
        },
        {
          id: SUB_IDS.routingAutoRule,
          event: 'change',
          // Пул без замера бесполезен — включаем замер вместе с ним.
          onChange: (el) => {
            const ping = $(SUB_IDS.ping);
            if (el.checked && ping) ping.checked = true;
          },
        },
      ].forEach((binding) => {
        const el = $(binding.id);
        if (!el || (el.dataset && el.dataset.xkSubFieldBound === '1')) return;
        el.addEventListener(binding.event, () => {
          if (binding.clearPreview && binding.clearPreview(el)) {
            subsClearPreview(true);
          }
          if (binding.onChange) {
            try { binding.onChange(el); } catch (e0) {}
          }
          try { subsSyncSubscriptionFormState(); } catch (e) {}
        });
        if (el.dataset) el.dataset.xkSubFieldBound = '1';
      });
      const balancersRoot = $(SUB_IDS.routingBalancers);
      if (balancersRoot && (!balancersRoot.dataset || balancersRoot.dataset.xkSubBalancersBound !== '1')) {
        balancersRoot.addEventListener('change', (event) => {
          const target = event && event.target ? event.target : null;
          if (!target || String(target.type || '').toLowerCase() !== 'checkbox') return;
          try { subsSyncSubscriptionFormState(); } catch (e) {}
        });
        if (balancersRoot.dataset) balancersRoot.dataset.xkSubBalancersBound = '1';
      }
      ['outbounds-subscriptions-schedule-mode', 'outbounds-subscriptions-cron', 'outbounds-subscriptions-repeat', 'outbounds-subscriptions-time', 'outbounds-subscriptions-month-day', 'outbounds-subscriptions-weekdays'].forEach((id) => {
        const el = document.getElementById(id);
        if (!el || el.dataset.scheduleBound) return;
        el.addEventListener('input', () => { subsSyncSchedule(); subsSyncSubscriptionFormState(); });
        el.dataset.scheduleBound = '1';
      });
      if (!modal.dataset.nodeTitleBound) {
        const showTitle = (event) => {
          const title = event.target.closest?.('.xk-sub-node-title-text');
          if (!title) return;
          if (title.scrollWidth > title.clientWidth + 1) {
            title.setAttribute('title', title.textContent);
            title.setAttribute('data-tooltip', title.textContent);
          } else {
            title.removeAttribute('title'); title.removeAttribute('data-tooltip');
          }
        };
        modal.addEventListener('mouseover', showTitle);
        modal.addEventListener('focusin', showTitle);
        modal.dataset.nodeTitleBound = '1';
      }
      [SUB_IDS.nameFilter, SUB_IDS.typeFilter, SUB_IDS.transportFilter].forEach((id) => {
        const el = $(id);
        if (!el || (el.dataset && el.dataset.xkSubFilterBound === '1')) return;
        el.addEventListener('input', () => {
          try { subsSyncSubscriptionFormState(); } catch (e) {}
          try { subsRenderNodeList(); } catch (e) {}
        });
        if (el.dataset) el.dataset.xkSubFilterBound = '1';
      });
      [
        SUB_IDS.requestHwid, SUB_IDS.requestUserAgent, SUB_IDS.requestDeviceOs,
        SUB_IDS.requestOsVersion, SUB_IDS.requestDeviceModel,
      ].forEach((id) => {
        const el = $(id);
        if (!el || (el.dataset && el.dataset.xkSubRequestFieldBound === '1')) return;
        el.addEventListener('input', () => {
          subsClearPreview(true);
          subsSyncSubscriptionFormState();
        });
        if (el.dataset) el.dataset.xkSubRequestFieldBound = '1';
      });
      const intervalApplyBtn = $(SUB_IDS.intervalApply);
      if (intervalApplyBtn && !(intervalApplyBtn.dataset && intervalApplyBtn.dataset.xkSubApplyBound === '1')) {
        intervalApplyBtn.addEventListener('click', (e) => {
          e.preventDefault();
          const hours = Number(intervalApplyBtn.getAttribute('data-hours') || 0);
          if (!Number.isFinite(hours) || hours <= 0) return;
          try { $(SUB_IDS.interval).value = String(hours); } catch (e2) {}
          try { subsSyncSubscriptionFormState(); } catch (e3) {}
          subsSetStatus(`Интервал обновления установлен по рекомендации провайдера: ${hours} ч.`, false, true);
        });
        if (intervalApplyBtn.dataset) intervalApplyBtn.dataset.xkSubApplyBound = '1';
      }
      const advancedEl = modal.querySelector ? modal.querySelector('.xk-sub-advanced') : null;
      if (advancedEl && !(advancedEl.dataset && advancedEl.dataset.xkSubAdvancedBound === '1')) {
        advancedEl.addEventListener('toggle', () => {
          try { subsStoreAdvancedState(!!advancedEl.open); } catch (e) {}
        });
        if (advancedEl.dataset) advancedEl.dataset.xkSubAdvancedBound = '1';
      }

      if (!(modal.dataset && modal.dataset.xkSubResizeBound === '1')) {
        window.addEventListener('resize', () => {
          const m = $(SUB_IDS.modal);
          if (!m || m.classList.contains('hidden')) return;
          try { subsSyncModalLayout(); } catch (e) {}
        });
        try {
          const content = modal.querySelector ? modal.querySelector('.modal-content') : null;
          if (content && typeof ResizeObserver !== 'undefined') {
            const ro = new ResizeObserver(() => {
              try { subsSyncModalLayout(); } catch (e) {}
            });
            ro.observe(content);
          }
        } catch (e2) {}
        if (modal.dataset) modal.dataset.xkSubResizeBound = '1';
      }

      document.addEventListener('keydown', (e) => {
        if (!e || e.key !== 'Escape') return;
        const hotHelp = $(SUB_IDS.hotApplyHelpModal);
        if (hotHelp && !hotHelp.classList.contains('hidden')) {
          e.stopImmediatePropagation();
          subsShowHelp(false, 'hotApply');
          return;
        }
        const helpModal = $(SUB_IDS.requestProfileHelpModal);
        if (helpModal && !helpModal.classList.contains('hidden')) {
          subsShowHelp(false);
          return;
        }
        const m = $(SUB_IDS.modal);
        if (!m || m.classList.contains('hidden')) return;
        const menu = subsActiveRowActions(m);
        if (menu) {
          e.preventDefault();
          subsCloseRowActions(menu);
          return;
        }
        void subsClose();
      });

      if (modal.dataset) modal.dataset.xkWired = '1';
    }

    function wireSubscriptionsModal() {
      const openBtn = $(SUB_IDS.open);
      if (!openBtn) return;
      if (openBtn.dataset && openBtn.dataset.xkSubWired === '1') return;

      openBtn.addEventListener('click', (e) => {
        e.preventDefault();
        void subsOpen();
      });
      if (openBtn.dataset) openBtn.dataset.xkSubWired = '1';

      try { wireSubscriptionsModalControls($(SUB_IDS.modal)); } catch (e) {}
    }


    function init() {
      const hasAny =
        $('outbounds-body') ||
        $('outbounds-save-btn') ||
        $('outbounds-url');

      if (!hasAny) return;
      if (inited) return;
      inited = true;

      try { syncShellState(_fragmentDir, _fragmentItems); } catch (e) {}
      try {
        publishLifecycleState({
          currentValue: String(getCurrentUrl() || ''),
          savedValue: String(_savedUrl || ''),
          initialized: false,
          loading: false,
          saving: false,
        }, 'outbounds-init');
      } catch (e) {}

      const safeInitStep = (label, fn) => {
        try { return fn(); } catch (err) {
          try { console.warn('[outbounds:init]', label, err); } catch (e) {}
          return null;
        }
      };

      safeInitStep('settings', () => wireOutboundsSettings());
      safeInitStep('delay-history', () => wireXrayDelayHistory());
      safeInitStep('active-display', () => outboundsApplyActiveDisplaySetting(null, { render: false }));
      void outboundsEnsureSettingsLoaded();

      safeInitStep('collapse-state', () => setCollapsedFromStorage());
      safeInitStep('header', () => wireHeader('outbounds-header', toggleCard));
      safeInitStep('card-state-sync', () => wireCardStateSync());

      // Fragment selector
      const initialFragmentsReady = safeInitStep('fragments', () => refreshFragmentsList());

      Promise.resolve(initialFragmentsReady)
        .catch(() => null)
        .then(() => load());

      // Buttons
      safeInitStep('save-button', () => bindConfigAction('outbounds-save-btn', save));
      safeInitStep('normalize-button', () => bindConfigAction('outbounds-normalize-btn', normalizeCurrentUrl));
      safeInitStep('backup-button', () => bindConfigAction('outbounds-backup-btn', backup, { kind: 'backup' }));
      safeInitStep('restore-button', () => bindConfigAction('outbounds-restore-auto-btn', () => {
        loadBackupsFeatureApi().then((backupsApi) => {
          try {
            if (backupsApi && typeof backupsApi.restoreAuto === 'function') {
              backupsApi.restoreAuto('outbounds', { confirmed: true });
            } else {
              if (typeof showToast === 'function') showToast('Модуль бэкапов не загружен.', true);
            }
          } catch (e) {}
        });
      }, { kind: 'restoreAuto' }));
      safeInitStep('editor-button', () => bindConfigAction('outbounds-open-editor-btn', () => {
        try {
          if (openXkeenJsonEditor('outbounds') != null) {
            return;
          } else {
            if (typeof showToast === 'function') showToast('Модуль JSON-редактора не загружен.', true);
          }
        } catch (e) {}
      }, { kind: 'openEditor' }));

      // Initial load
      safeInitStep('hints', () => wireHints());
      safeInitStep('entware-mark', () => wireEntwareMarkButton(ENTWARE_MARK_IDS.single, () => {
        try { syncDirtyState(); } catch (e) {}
      }));
      safeInitStep('generator-modal', () => wireGeneratorModal());
      safeInitStep('pool-modal', () => wirePoolModal());
      safeInitStep('subscriptions-modal', () => wireSubscriptionsModal());
      safeInitStep('nodes-probe-mode', () => {
        const root = $(OUTBOUND_NODE_IDS.probeMode);
        if (!root || root.dataset.xkProbeModeBound === '1') return;
        root.addEventListener('click', (event) => {
          const button = event && event.target && event.target.closest
            ? event.target.closest('[data-probe-mode]')
            : null;
          if (!button || button.disabled) return;
          outboundsSetProbeMode(button.getAttribute('data-probe-mode'));
        });
        root.dataset.xkProbeModeBound = '1';
        outboundsSyncProbeModeControl();
      });
      safeInitStep('nodes-pingall', () => wireButton(OUTBOUND_NODE_IDS.pingAll, () => {
        outboundsProbeAllNodes();
      }));
    }

    return {
      init,
      onShow,
      load,
      save,
      backup,
      toggleCard,
      openSubscriptions: subsOpen,
    };
  })();
})();
export function getOutboundsApi() {
  try {
    if (outboundsModuleApi && typeof outboundsModuleApi.init === 'function') return outboundsModuleApi;
  } catch (error) {
    return null;
  }
  return null;
}

function callOutboundsApi(method, ...args) {
  const api = getOutboundsApi();
  if (!api || typeof api[method] !== 'function') return null;
  return api[method](...args);
}

export function initOutbounds(...args) {
  return callOutboundsApi('init', ...args);
}

export function loadOutbounds(...args) {
  return callOutboundsApi('load', ...args);
}

export function onShowOutbounds(...args) {
  return callOutboundsApi('onShow', ...args);
}

export function saveOutbounds(...args) {
  return callOutboundsApi('save', ...args);
}

export function backupOutbounds(...args) {
  return callOutboundsApi('backup', ...args);
}

export function toggleOutboundsCard(...args) {
  return callOutboundsApi('toggleCard', ...args);
}

export const outboundsApi = Object.freeze({
  get: getOutboundsApi,
  init: initOutbounds,
  load: loadOutbounds,
  onShow: onShowOutbounds,
  save: saveOutbounds,
  backup: backupOutbounds,
  toggleCard: toggleOutboundsCard,
});
